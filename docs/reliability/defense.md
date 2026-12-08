---
level: 深入
tags: [安全防护, 超大帧, Slowloris, 连接洪泛, 解压炸弹]
summary: 给每一层解码器设长度上限、用截止时间对付慢连接、在 accept 附近挡住连接洪泛，让一个恶意客户端只能伤到它自己的连接。
---

# 安全防护：超大帧、慢连接与连接洪泛

> [!ABSTRACT] 一句话版本
> - 每个「会攒字节」的组件都要有上限：`maxFrameLength`、HTTP 行 / 头 / 内容长度、WebSocket `maxFramePayloadLength`、解压 `maxAllocation`。没有上限，内存就由对端决定。
> - 空闲检测挡不住 Slowloris：每 9 秒发 1 字节就永远不「空闲」。要给「收齐一个请求」设截止时间，给 TLS / WebSocket 握手设超时。
> - 连接洪泛在离 accept 最近处拒绝最便宜；所有异常落到一个兜底 Handler 里计数并 `close()`，坏连接不拖累同一 EventLoop 上的其他连接。

## 一、攻击面与三个归属

Netty 不是一连接一线程，传统 Slowloris 打爆线程池那套在它身上不灵，但它照样会被耗尽别的资源：

| 攻击 | 消耗的资源 | 线上现象 | 防线 |
| --- | --- | --- | --- |
| 超大帧 / 超长头 | 直接内存（累积缓冲） | `OutOfDirectMemoryError` | 长度上限 |
| 解压炸弹 | 解压输出缓冲 | 1 MB 请求打出 1 GB 分配 | `maxAllocation`、聚合在解压后 |
| Slowloris / 慢 body | fd、连接名额、累积缓冲 | 连接数顶满，CPU 很闲 | 请求截止时间、握手超时 |
| 慢读（不读响应） | `ChannelOutboundBuffer` | 单连接写缓冲几百 MB | 水位线、`WriteTimeoutHandler` |
| 连接洪泛 | accept 队列、fd、握手 CPU | `ListenOverflows` 上涨 | backlog、IP 过滤、单 IP 上限 |
| 畸形输入 | 日志 IO、半死连接 | 日志刷屏、连接泄漏 | 兜底异常 Handler |

- **线程归属。** 防护 Handler 都跑在本 Channel 的 EventLoop 上，定时器用 `ctx.executor().schedule(...)`，回调仍在同一线程，Handler 字段无需加锁；单 IP 计数这类跨连接状态会被多个 EventLoop 并发访问，必须用并发容器。
- **内存归属。** 累积缓冲归 `ByteToMessageDecoder`，在 `handlerRemoved` 时释放；聚合中的缓冲归 `MessageAggregator`，超限时它自己释放；**被你拦下的消息归你释放**，拒绝分支忘了 `release` 就是攻击放大器。
- **异常归属。** 帧过长、读超时沿 inbound 流向 tail；HTTP 解码失败却**不抛异常**，而是写进消息的 `DecoderResult`。解码器只报告、不关连接，关不关由你的兜底 Handler 决定。

<figure class="fig">
<svg viewBox="0 0 760 260" class="dg" role="img" aria-label="图 1：防护 Handler 在 pipeline 中的顺序，越靠前拒绝越便宜">
<text class="ts" x="380" y="22" text-anchor="middle">inbound 方向：先挡连接，再挡握手和大小，再挡慢速；兜底 Handler 放在最末</text>
<rect class="b1" x="25" y="45" width="165" height="50" rx="9"/>
<text class="tb" x="107" y="62" text-anchor="middle" dominant-baseline="middle">① 连接准入</text>
<text class="ts" x="107" y="81" text-anchor="middle" dominant-baseline="middle">IP 过滤 · 单 IP 上限</text>
<rect class="b2" x="210" y="45" width="165" height="50" rx="9"/>
<text class="tb" x="292" y="62" text-anchor="middle" dominant-baseline="middle">② TLS 握手</text>
<text class="ts" x="292" y="81" text-anchor="middle" dominant-baseline="middle">握手超时 5 s</text>
<rect class="b3" x="395" y="45" width="165" height="50" rx="9"/>
<text class="tb" x="477" y="62" text-anchor="middle" dominant-baseline="middle">③ 帧 / 头上限</text>
<text class="ts" x="477" y="81" text-anchor="middle" dominant-baseline="middle">maxFrameLength 等</text>
<rect class="b5" x="580" y="45" width="155" height="50" rx="9"/>
<text class="tb" x="657" y="62" text-anchor="middle" dominant-baseline="middle">④ 截止时间</text>
<text class="ts" x="657" y="81" text-anchor="middle" dominant-baseline="middle">头 10 s · body 20 s</text>
<line class="l" x1="190" y1="70" x2="210" y2="70" marker-end="url(#arr)"/>
<line class="l" x1="375" y1="70" x2="395" y2="70" marker-end="url(#arr)"/>
<line class="l" x1="560" y1="70" x2="580" y2="70" marker-end="url(#arr)"/>
<line class="l" x1="657" y1="95" x2="657" y2="135" marker-end="url(#arr)"/>
<rect class="b3" x="580" y="135" width="155" height="50" rx="9"/>
<text class="tb" x="657" y="152" text-anchor="middle" dominant-baseline="middle">⑤ 解压上限</text>
<text class="ts" x="657" y="171" text-anchor="middle" dominant-baseline="middle">maxAllocation</text>
<rect class="b3" x="395" y="135" width="165" height="50" rx="9"/>
<text class="tb" x="477" y="152" text-anchor="middle" dominant-baseline="middle">⑥ 聚合上限</text>
<text class="ts" x="477" y="171" text-anchor="middle" dominant-baseline="middle">maxContentLength</text>
<rect class="b1" x="210" y="135" width="165" height="50" rx="9"/>
<text class="tb" x="292" y="152" text-anchor="middle" dominant-baseline="middle">⑦ 业务分发</text>
<text class="ts" x="292" y="171" text-anchor="middle" dominant-baseline="middle">单连接在途上限</text>
<rect class="bf" x="25" y="135" width="165" height="50" rx="9"/>
<text class="tw" x="107" y="152" text-anchor="middle" dominant-baseline="middle">⑧ 兜底异常</text>
<text class="tw" x="107" y="171" text-anchor="middle" dominant-baseline="middle">计数 + close</text>
<line class="l" x1="580" y1="160" x2="560" y2="160" marker-end="url(#arr)"/>
<line class="l" x1="395" y1="160" x2="375" y2="160" marker-end="url(#arr)"/>
<line class="la" x1="210" y1="160" x2="190" y2="160" marker-end="url(#arr-a)"/>
<rect class="bg" x="25" y="210" width="710" height="34" rx="8"/>
<text class="ts" x="380" y="227" text-anchor="middle" dominant-baseline="middle">被 ① 拒绝的连接不付 TLS 握手 CPU，也不会分配任何累积缓冲</text>
</svg>
<figcaption>图 1：防护 Handler 的顺序——连接准入最靠前，大小与时间限制夹在解码链中间，兜底异常处理放在最末</figcaption>
</figure>

## 二、超大帧：给每一层解码器设上限

`ByteToMessageDecoder` 的逻辑是「字节不够就攒着等」，攒多少由对端说了算：长度字段写 `0x7FFFFFFF`，解码器就一直扩容累积缓冲等 2 GB 到齐，几十个连接即可打满 `-XX:MaxDirectMemorySize`。

| 组件 | 上限参数 | 默认值 | 超限行为 |
| --- | --- | --- | --- |
| `LengthFieldBasedFrameDecoder` | `maxFrameLength` | 必填 | `TooLongFrameException`，`failFast` 默认 `true` |
| `LineBasedFrameDecoder` | `maxLength` | 必填 | 同上，`failFast` 默认 `false` |
| `HttpServerCodec` | `maxInitialLineLength` / `maxHeaderSize` | 4096 / 8192 | 不抛异常，`DecoderResult` 标为失败 |
| `HttpObjectAggregator` | `maxContentLength` | 必填 | 回 413，视情况保持或关闭连接 |
| WebSocket 帧解码 | `maxFramePayloadLength` | 65536 | 发 1009 关闭帧并关连接 |
| `WebSocketFrameAggregator` | `maxContentLength` | 必填 | `TooLongFrameException` |

- **`failFast` 决定何时抛，不决定抛不抛。** `true` 读到长度字段就抛；`false` 进入丢弃模式，把整帧剩余字节读完扔掉才抛——不占内存，但白收全部流量。
- **`maxChunkSize`（默认 8192）不是安全上限。** 超过它只是把 body 切成更小的 `HttpContent`。较新的 4.1 也可用 `HttpDecoderConfig` 统一配置，以所用 Netty 版本为准。
- **WebSocket 单帧上限不约束整条消息。** 1 万个 60 KB 的 continuation 帧能拼出 600 MB，`WebSocketFrameAggregator` 的上限才是消息上限；`WebSocketServerProtocolConfig` 的 builder 里同时设 `maxFramePayloadLength` 和 `handshakeTimeoutMillis`（默认 10 s）。
- **HTTP 失败要自己看 `DecoderResult`。** 行或头超长时 `HttpObjectDecoder` 进入 `BAD_MESSAGE` 状态，产出一个失败的消息继续往下传（较新版本原因为 `TooLongHttpLineException` / `TooLongHttpHeaderException`）。

```java
// 自定义协议：4 字节长度字段，单帧最大 1 MB，读到长度就失败
ch.pipeline().addLast("frame", new LengthFieldBasedFrameDecoder(
        1 << 20, 0, 4, 0, 4, true));   // maxFrameLength 含长度字段；最后一个参数 failFast

// HTTP：行 4 KB、头 8 KB、聚合后 body 1 MB
ch.pipeline().addLast(new HttpServerCodec(4096, 8192, 8192));
ch.pipeline().addLast(new HttpObjectAggregator(1 << 20));

// 业务入口：先看解码结果
if (req.decoderResult().isFailure()) {
    sendAndClose(ctx, HttpResponseStatus.BAD_REQUEST);   // 头过大也可回 431
    return;                                              // req 在 finally 里 release
}
```

<figure class="fig">
<svg viewBox="0 0 760 255" class="dg" role="img" aria-label="图 2：长度字段声明 2 GB 时，无上限、failFast=false、failFast=true 三种结局">
<text class="ts" x="380" y="22" text-anchor="middle">对端发来一个长度字段 = 2 GB 的帧，LengthFieldBasedFrameDecoder 的三种结局</text>
<rect class="b4" x="25" y="40" width="180" height="50" rx="9"/>
<text class="tb" x="115" y="57" text-anchor="middle" dominant-baseline="middle">不设上限</text>
<text class="ts" x="115" y="76" text-anchor="middle" dominant-baseline="middle">maxFrameLength 极大</text>
<rect class="b" x="235" y="40" width="500" height="50" rx="9"/>
<text class="t" x="485" y="57" text-anchor="middle" dominant-baseline="middle">累积缓冲不断扩容，等 2 GB 凑齐才出帧</text>
<text class="ts" x="485" y="76" text-anchor="middle" dominant-baseline="middle">几十个连接就打满直接内存 → OutOfDirectMemoryError</text>
<rect class="b3" x="25" y="105" width="180" height="50" rx="9"/>
<text class="tb" x="115" y="122" text-anchor="middle" dominant-baseline="middle">failFast = false</text>
<text class="ts" x="115" y="141" text-anchor="middle" dominant-baseline="middle">上限 1 MB</text>
<rect class="b" x="235" y="105" width="500" height="50" rx="9"/>
<text class="t" x="485" y="122" text-anchor="middle" dominant-baseline="middle">进入丢弃模式：边收边扔，几乎不占内存</text>
<text class="ts" x="485" y="141" text-anchor="middle" dominant-baseline="middle">丢满 2 GB 才抛 TooLongFrameException，带宽与 CPU 白耗</text>
<rect class="b2" x="25" y="170" width="180" height="50" rx="9"/>
<text class="tb" x="115" y="187" text-anchor="middle" dominant-baseline="middle">failFast = true</text>
<text class="ts" x="115" y="206" text-anchor="middle" dominant-baseline="middle">上限 1 MB（默认）</text>
<rect class="b" x="235" y="170" width="500" height="50" rx="9"/>
<text class="t" x="485" y="187" text-anchor="middle" dominant-baseline="middle">读到 4 字节长度字段就立即抛异常</text>
<text class="ts" x="485" y="206" text-anchor="middle" dominant-baseline="middle">兜底 Handler 里 close，代价只有几十字节</text>
<line class="l" x1="205" y1="65" x2="235" y2="65" marker-end="url(#arr)"/>
<line class="l" x1="205" y1="130" x2="235" y2="130" marker-end="url(#arr)"/>
<line class="la" x1="205" y1="195" x2="235" y2="195" marker-end="url(#arr-a)"/>
<text class="ts" x="380" y="243" text-anchor="middle">异常只是通知：解码器从不替你关连接</text>
</svg>
<figcaption>图 2：同一个恶意长度字段，三种配置的代价相差几个数量级；无论哪种，关连接都要你自己做</figcaption>
</figure>

## 三、解压炸弹：小输入，大输出

DEFLATE 压缩比上限约 1032:1，1 GB 全零压缩后约 1 MB。`maxContentLength(1 MB)` 看着安全，gzip 请求体解压后却是 1 GB。要守两处：

- **顺序：聚合器在解压器之后。** `HttpContentDecompressor` 在前、`HttpObjectAggregator` 在后，1 MB 才是解压后的上限；反过来放，约束的是压缩后字节。
- **单次输出要有上限。** 一个 64 KB 的读批次可能一次解出 64 MB，在聚合器检查之前就分配完了。较新的 4.1 给 `JdkZlibDecoder` 和 `ZlibCodecFactory.newZlibDecoder(ZlibWrapper, int maxAllocation)` 加了 `maxAllocation`：单次 decode 的输出超过它就抛 `DecompressionException`，默认 0 表示不限。它管的是「一次 decode」，流的总量仍要靠下游上限。

```java
ch.pipeline().addLast(new LengthFieldBasedFrameDecoder(256 * 1024, 0, 4, 0, 4)); // 压缩后上限
ch.pipeline().addLast(ZlibCodecFactory.newZlibDecoder(ZlibWrapper.GZIP, 4 << 20)); // 单次输出上限
```

`HttpContentDecompressor` 和 WebSocket permessage-deflate 在较新的 4.1 也有类似的分配上限参数，构造方法以所用 Netty 版本为准；版本较老时，对外接口干脆不接受压缩请求体最稳。

## 四、慢连接：Slowloris、慢 body 与慢读

Slowloris 建大量连接，每条发一个永不结束的请求头，隔一会补一个字节。它要的不是带宽，而是**占住连接名额**：上限 2 万，它就开 2 万条。

<figure class="fig">
<svg viewBox="0 0 760 250" class="dg" role="img" aria-label="图 3：每 9 秒发 1 字节的客户端永远不会触发 30 秒读空闲，但会在第 10 秒被请求截止时间关闭">
<text class="ts" x="380" y="22" text-anchor="middle">空闲检测看「多久没来数据」，截止时间看「多久没收齐一个请求」</text>
<text class="ts" x="20" y="64">客户端：每 9 s 1 字节</text>
<line class="ld" x1="160" y1="60" x2="700" y2="60"/>
<circle class="b4" cx="160" cy="60" r="5"/>
<circle class="b4" cx="241" cy="60" r="5"/>
<circle class="b4" cx="322" cy="60" r="5"/>
<circle class="b4" cx="403" cy="60" r="5"/>
<circle class="b4" cx="484" cy="60" r="5"/>
<circle class="b4" cx="565" cy="60" r="5"/>
<circle class="b4" cx="646" cy="60" r="5"/>
<text class="ts" x="20" y="110">读空闲 30 s</text>
<rect class="b" x="160" y="94" width="540" height="24" rx="4"/>
<text class="ts" x="430" y="106" text-anchor="middle" dominant-baseline="middle">每个字节都重置计时，最长空闲 9 s &lt; 30 s：永不触发</text>
<text class="ts" x="20" y="158">请求头截止 10 s</text>
<rect class="b2" x="160" y="142" width="90" height="24" rx="4"/>
<text class="ts" x="205" y="154" text-anchor="middle" dominant-baseline="middle">计时 10 s</text>
<rect class="b4" x="250" y="142" width="110" height="24" rx="4"/>
<text class="ts" x="305" y="154" text-anchor="middle" dominant-baseline="middle">超时 → close</text>
<line class="l" x1="160" y1="200" x2="700" y2="200"/>
<text class="ts" x="20" y="204">时间</text>
<text class="ts" x="160" y="220" text-anchor="middle">0</text>
<text class="ts" x="250" y="220" text-anchor="middle">10 s</text>
<text class="ts" x="340" y="220" text-anchor="middle">20 s</text>
<text class="ts" x="430" y="220" text-anchor="middle">30 s</text>
<text class="ts" x="520" y="220" text-anchor="middle">40 s</text>
<text class="ts" x="610" y="220" text-anchor="middle">50 s</text>
<text class="ts" x="700" y="220" text-anchor="middle">60 s</text>
</svg>
<figcaption>图 3：Slowloris 只要发送间隔小于空闲阈值就永远「活着」；按请求计的截止时间在第 10 s 关掉它</figcaption>
</figure>

`IdleStateHandler` 和 `ReadTimeoutHandler` 以最后一次读到数据为起点，适合发现死连接（见 [心跳、重连与连接管理](#/reliability/heartbeat)），对 Slowloris 无效。要给**协议进度**计时：头 10 s 内收齐，body 20 s 内收齐，之后转 keep-alive 空闲计时。

```java
// 放在 HttpServerCodec 之后、HttpObjectAggregator 之前；每个 Channel 一个实例
public final class RequestDeadlineHandler extends ChannelInboundHandlerAdapter {
    private final long headerMs, bodyMs, idleMs;
    private ScheduledFuture<?> deadline;   // 只在本 Channel 的 EventLoop 上读写，无需同步

    public RequestDeadlineHandler(long headerMs, long bodyMs, long idleMs) {
        this.headerMs = headerMs; this.bodyMs = bodyMs; this.idleMs = idleMs;
    }

    @Override public void channelActive(ChannelHandlerContext ctx) {
        arm(ctx, headerMs);                       // 连上后必须在 headerMs 内收齐请求头
        ctx.fireChannelActive();
    }

    @Override public void channelRead(ChannelHandlerContext ctx, Object msg) {
        if (msg instanceof LastHttpContent) arm(ctx, idleMs);   // 先判 Last：FullHttpRequest 两者都是
        else if (msg instanceof HttpRequest) arm(ctx, bodyMs);  // 头已收齐，body 另有总时限
        ctx.fireChannelRead(msg);
    }

    @Override public void channelInactive(ChannelHandlerContext ctx) {
        cancel();                                 // 否则定时任务持有 ctx 直到触发
        ctx.fireChannelInactive();
    }

    private void arm(ChannelHandlerContext ctx, long ms) {
        cancel();
        deadline = ctx.executor().schedule(() -> { ctx.close(); }, ms, TimeUnit.MILLISECONDS);
    }

    private void cancel() {
        if (deadline != null) { deadline.cancel(false); deadline = null; }
    }
}
```

如果业务处理可能超过 `idleMs`，空闲计时应在响应写完时再启动，否则会关掉正在处理的请求。自定义长连接协议同理：按「一个完整帧」计时，而不是按字节。

**慢读**是反方向：请求一个大响应，再以 1 KB/s 读或把接收窗口设为 0，写都堆进 `ChannelOutboundBuffer`。三道防线：写前看 `isWritable()`（见 [写缓冲、水位线与背压](#/perf/backpressure)）；`WriteTimeoutHandler(30)` 让 30 s 没完成的写抛 `WriteTimeoutException` 并关连接；推送类服务记录变为不可写的时间点，持续不可写超过阈值就主动关。

**TLS 握手**是服务端最贵的单步操作之一，只发 ClientHello 不往下走就能让连接停在握手态：

```java
SslContext sslCtx = SslContextBuilder.forServer(certChainFile, keyFile)
        .sslProvider(OpenSsl.isAvailable() ? SslProvider.OPENSSL : SslProvider.JDK)
        .protocols("TLSv1.3", "TLSv1.2")             // 不开 SSLv3 / TLSv1.0 / TLSv1.1
        .ciphers(allowedCiphers, SupportedCipherSuiteFilter.INSTANCE) // 只留 ECDHE + AEAD
        .build();
SslHandler ssl = sslCtx.newHandler(ch.alloc());
ssl.setHandshakeTimeoutMillis(5_000);        // 默认 10 s；超时关连接，握手 future 失败
ssl.setCloseNotifyFlushTimeoutMillis(1_000); // 默认 3 s
```

TLS 1.3 套件名的写法以所用 Netty 版本和 provider 为准；上线前用 `openssl s_client -tls1_1` 确认旧协议握不上。证书与 SNI 见 [TLS、SNI 与传输安全](#/transport/tls)。

## 五、连接洪泛：backlog、IP 过滤与单 IP 上限

**accept 队列。** `option(ChannelOption.SO_BACKLOG, 4096)` 的实际生效值是它与内核 `net.core.somaxconn` 的较小值；不设时 Netty 用 `NetUtil.SOMAXCONN`（Linux 上读自 `/proc/sys/net/core/somaxconn`）。队列满时客户端看到的是连接超时而不是拒绝。`ss -lnt` 中监听 socket 的 `Recv-Q` 是当前排队数、`Send-Q` 是上限；`nstat -az TcpExtListenOverflows` 持续上涨说明 accept 跟不上。纯 SYN 洪泛靠内核的 `tcp_syncookies`，Netty 看不到半连接。

**fd 耗尽。** accept 抛 `Too many open files` 时，`ServerBootstrapAcceptor.exceptionCaught` 把父 Channel 的 `autoRead` 关 1 秒再恢复，避免空转烧 CPU。日志里约每秒一次这个异常，要查 `ulimit -n` 和连接数，而不是查 Netty。

**IP 过滤。** `io.netty.handler.ipfilter` 包现成可用：`RuleBasedIpFilter`（`@Sharable`，按顺序第一个命中的规则生效；无规则命中时默认接受，较新版本有 `acceptIfNotFound` 参数）、`IpSubnetFilterRule`（CIDR 规则，IPv4 规则不匹配 IPv6 地址）、`UniqueIpFilter`（同一 IP 只允许一条连接，NAT 用户会互相挤掉，只适合内部协议）。

```java
RuleBasedIpFilter adminFilter = new RuleBasedIpFilter(          // 管理端口只放行办公网
        new IpSubnetFilterRule("10.20.0.0", 16, IpFilterRuleType.ACCEPT),
        new IpSubnetFilterRule("0.0.0.0", 0, IpFilterRuleType.REJECT),
        new IpSubnetFilterRule("::", 0, IpFilterRuleType.REJECT));
ch.pipeline().addFirst("ipfilter", adminFilter);                // 在 SslHandler 之前
```

它们继承 `AbstractRemoteAddressFilter`：在 `channelRegistered` / `channelActive` 时判定，判定后把自己移出 pipeline；拒绝时调用可覆写的 `channelRejected(ctx, remoteAddress)`，默认直接关闭。

**单 IP 连接上限。** 总连接数上限见 [流量整形、限流与过载保护](#/reliability/traffic)，这里补单 IP 版本。Map 被所有 EventLoop 并发访问，用 `compute` 保证「检查 + 递增」原子，计数归零即删键：

```java
@ChannelHandler.Sharable
public final class PerIpConnectionLimiter extends ChannelInboundHandlerAdapter {
    private static final AttributeKey<InetAddress> IP = AttributeKey.valueOf("perIp.ip");
    private final ConcurrentHashMap<InetAddress, Integer> counts = new ConcurrentHashMap<>();
    private final int maxPerIp;

    public PerIpConnectionLimiter(int maxPerIp) { this.maxPerIp = maxPerIp; }

    @Override public void channelActive(ChannelHandlerContext ctx) {
        InetAddress ip = ((InetSocketAddress) ctx.channel().remoteAddress()).getAddress();
        boolean[] ok = new boolean[1];
        counts.compute(ip, (k, v) -> {
            int n = v == null ? 0 : v;
            ok[0] = n < maxPerIp;
            return ok[0] ? n + 1 : v;               // 拒绝时保持原值（可能是 null）
        });
        if (!ok[0]) { ctx.close(); return; }        // 不往后传 active
        ctx.channel().attr(IP).set(ip);
        ctx.fireChannelActive();
    }

    @Override public void channelInactive(ChannelHandlerContext ctx) {
        InetAddress ip = ctx.channel().attr(IP).getAndSet(null);
        if (ip != null) counts.computeIfPresent(ip, (k, v) -> v <= 1 ? null : v - 1);
        ctx.fireChannelInactive();                  // 只给计过数的连接递减
    }
}
```

在 L4 负载均衡后面，`remoteAddress()` 是负载均衡器地址，全体客户端共享一个名额。开启 PROXY protocol，用 `HAProxyMessageDecoder` 解出 `HAProxyMessage.sourceAddress()` 再计数；该消息在较新的 4.1 是引用计数对象，用完要 `release()`，以所用 Netty 版本为准。

## 六、内存与异常兜底

**单连接在途上限。** HTTP pipelining 允许客户端不等响应连发 1 万个请求，若都丢进业务线程池的无界队列，一条连接就能堆出几百 MB。给每条连接计在途数：超过 16 就 `setAutoRead(false)`，降到 8 再恢复，压力经 TCP 窗口推回这个客户端。计数的增在 EventLoop、减在业务回调，要用原子类，或把递减 `ctx.executor().execute(...)` 回 EventLoop。

**兜底异常 Handler。** Netty 捕获 Handler 抛出的 `Throwable` 并转成 `exceptionCaught`，EventLoop 线程不会因一个坏请求退出。真正的风险是异常没人处理导致连接半死，以及攻击流量把堆栈日志刷爆磁盘：

```java
@ChannelHandler.Sharable
public final class LastResortHandler extends ChannelInboundHandlerAdapter {
    private static final Logger log = LoggerFactory.getLogger(LastResortHandler.class);
    private final LongAdder rejected = new LongAdder();       // 导出为指标

    @Override
    public void exceptionCaught(ChannelHandlerContext ctx, Throwable cause) {
        if (cause instanceof TooLongFrameException || cause instanceof ReadTimeoutException
                || cause instanceof WriteTimeoutException || cause instanceof DecompressionException) {
            rejected.increment();                             // 预期内的坏客户端：只计数
        } else if (cause instanceof IOException) {
            log.debug("io error {}", ctx.channel(), cause);   // Connection reset by peer 等
        } else {
            log.warn("unexpected error, closing {}", ctx.channel(), cause);
        }
        ctx.close();                                          // 不再 fire，tail 不会再打 WARN
    }
}
```

`ByteToMessageDecoder` 会把 decode 抛出的非 `DecoderException` 包一层，判断原因时必要时看 `getCause()`。出站失败不会自动进入 `exceptionCaught`，写操作要挂 `ChannelFutureListener.CLOSE_ON_FAILURE`；业务线程池里的异常不在 pipeline 里，必须在任务内 catch。完整方法见 [异常传播与线上故障定位](#/reliability/troubleshoot)。

## 例子：一个 HTTP API 网关的防护预算

条件：8 核，`-Xmx4g -XX:MaxDirectMemorySize=2g`，承载 2 万连接；body 平均 8 KB、最大 1 MB；峰值 10 000 QPS。

1. **不设上限。** 攻击者开 20 条连接，各声明 `Content-Length: 100 MB` 慢慢发：20 × 100 MB = 2 GB，直接内存打满，整个网关 `OutOfDirectMemoryError`。
2. **`maxContentLength = 1 MB`。** 超限请求在头部就被 413 拒掉。但最坏仍是 20 000 × 1 MB = 20 GB。正常负载由 Little 定律：10 000 QPS × 50 ms 接收时间 = 500 个在途 body，× 8 KB ≈ 4 MB。风险全部来自「慢 body」。
3. **body 截止 20 s。** 最低速率 1 048 576 ÷ 20 ≈ 52 KB/s。想占住 1 GB（直接内存一半）需要 1 024 条连接，合计 1 024 × 52 429 B/s ≈ 53.7 MB/s ≈ 430 Mbit/s 的真实上行带宽——攻击不再便宜。
4. **单 IP 上限 32。** 1 024 条连接至少需要 32 个 IP；企业 NAT 出口单独放宽。
5. **请求头。** 行 4 KB、头 8 KB、截止 10 s，每连接最多累积约 12 KB，2 万连接最坏 240 MB。

| 防线 | 参数 | 取值 | 推导 |
| --- | --- | --- | --- |
| 请求行 / 头 | `maxInitialLineLength` / `maxHeaderSize` | 4 KB / 8 KB | 2 万 × 12 KB = 240 MB |
| body | `maxContentLength` + 截止时间 | 1 MB / 20 s | 占 1 GB 需约 430 Mbit/s |
| 连接 | 单 IP 上限 / `SO_BACKLOG` | 32 / 4096 | somaxconn 同步调到 4096 |
| TLS | 握手超时 | 5 s | 默认 10 s 减半 |
| 解压 | 解压在聚合前 + `maxAllocation` | 4 MB | 解压后总量仍受 1 MB 约束 |

## 深化：TooLongFrameException 之后，连接还能用吗

取决于**帧边界是否还可信**：

- **`LengthFieldBasedFrameDecoder`：可信。** 它知道超长帧多长，丢弃模式精确跳过剩余字节，后续帧照常解出。对可信但偶尔超限的内部客户端，可以只回错误帧不关；对公网客户端，超限本身就是可疑信号，直接关。
- **`LineBasedFrameDecoder`：大致可信。** 超长行被丢到下一个换行符为止；对端若永远不发换行符，就是一条无限丢弃的连接，要配截止时间。
- **HTTP：不可信。** 进入 `BAD_MESSAGE` 后这条连接上的字节全部丢弃，但它不会自动关；回 400 / 431 后**必须关**，否则连接以「吞掉一切」的状态占着名额。
- **WebSocket：协议要求关。** 发 1009 关闭帧并关连接。

内存上，异常时累积缓冲里剩下的字节归解码器，连接关闭触发 `handlerRemoved` 时释放；你只负责自己拦截分支里的 `release`。用 `-Dio.netty.leakDetection.level=paranoid` 跑超限场景的单元测试，`LEAK:` 为空才算过关，写法见 [EmbeddedChannel 与 Handler 单元测试](#/reliability/testing)。

## 常见坑

1. **`maxFrameLength` 设成 `Integer.MAX_VALUE`「先跑起来」。**

```java
new LengthFieldBasedFrameDecoder(Integer.MAX_VALUE, 0, 4, 0, 4);  // 错误：长度字段写多大就攒多大
new LengthFieldBasedFrameDecoder(1 << 20, 0, 4, 0, 4, true);      // 正确：按协议最大消息定上限
```

2. **聚合器放在解压器前面**，1 MB gzip 能解出约 1 GB。
3. **只靠 `IdleStateHandler` 防 Slowloris**，每 9 s 一个字节永远不空闲。
4. **不检查 `decoderResult()`**，残缺请求进了业务逻辑。
5. **拒绝分支忘记 `release`**，攻击越猛泄漏越快。
6. **单 IP 计数无条件递减或归零不删键**：前者计数变负，后者 Map 随攻击 IP 数无限增长。
7. **兜底 Handler 对每个异常打 WARN 带堆栈**，先打满的是磁盘。
8. **IP 过滤只写 IPv4 规则**，双栈下 IPv6 客户端无规则命中、默认被接受。

## 自测题

> [!QUESTION] `LengthFieldBasedFrameDecoder(1 MB)` 收到长度字段为 2 GB 的帧，`failFast` 为 `true` 和 `false` 分别何时抛异常？
> `true`（默认）读到长度字段立即抛 `TooLongFrameException`；`false` 进入丢弃模式，把 2 GB 读完丢掉才抛。两者都不分配 2 GB 内存，差别是 `false` 白耗 2 GB 带宽；两者都不会自动关连接。

> [!QUESTION] 为什么 `HttpObjectAggregator` 必须放在 `HttpContentDecompressor` 之后？
> 聚合器累加它看到的字节。放在之后，`maxContentLength` 约束解压后大小；放在之前只约束压缩后大小，DEFLATE 压缩比最高约 1032:1，1 MB gzip 体可解出约 1 GB。

> [!QUESTION] 客户端每 9 s 发 1 字节请求头，服务端配置 30 s 读空闲和 10 s 头部截止时间，它何时被关？
> 第 10 s 被头部截止时间关闭。读空闲永远不触发，因为最长空闲只有 9 s。

> [!QUESTION] 请求行超过 `maxInitialLineLength` 时会调用 `exceptionCaught` 吗？
> 不会。失败写进消息的 `DecoderResult`，解码器进入 `BAD_MESSAGE` 状态丢弃后续字节。业务要检查 `decoderResult().isFailure()`，回 400 / 414 / 431 后关闭连接。

> [!QUESTION] 网关在 L4 负载均衡后面，按 `remoteAddress()` 做单 IP 上限 32，会怎样？
> 所有客户端的 `remoteAddress()` 都是负载均衡器地址，全体共享 32 个名额，第 33 个正常用户就被拒。应开 PROXY protocol，用 `HAProxyMessageDecoder` 解出 `sourceAddress()` 再计数。

> [!QUESTION] 直接内存 2 GB、`maxContentLength` 1 MB、body 截止 20 s，用慢 body 占满 1 GB 至少要多少上行带宽？
> 1 GB ÷ 1 MB = 1 024 条连接，每条至少 1 048 576 ÷ 20 ≈ 52 KB/s，合计约 53.7 MB/s，约 430 Mbit/s。

> [!QUESTION] 日志里约每秒出现一次 `Too many open files`，新连接间歇失败，Netty 做了什么？
> `ServerBootstrapAcceptor.exceptionCaught` 把父 Channel 的 `autoRead` 关 1 秒再恢复，避免 accept 空转烧 CPU，所以异常约 1 秒一次。应查 `ulimit -n`、连接数、连接泄漏或洪泛，并加总连接数与单 IP 上限。
