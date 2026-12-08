---
level: 深入
tags: [HTTP/2, 多路复用, 流控, HPACK, ALPN, Http2MultiplexHandler, gRPC]
summary: HTTP/2 的帧、流与 HPACK，两级流控窗口与 BDP 计算，ALPN/h2c 协商，以及 Netty 的 Http2FrameCodec + 子 Channel 模型与 gRPC 的用法。
---

# HTTP/2：多路复用、流控与 Netty 实现

> [!ABSTRACT] 一句话版本
> - HTTP/2 在一条 TCP 连接上用带 stream id 的帧交错传输多个请求，解决了 HTTP/1.1 的应用层队头阻塞和连接数膨胀，但 TCP 层的队头阻塞还在。
> - 流控有「流」和「连接」两级窗口，默认都是 65 535 字节；窗口小于带宽 × RTT 时，吞吐被窗口而不是带宽限制。
> - Netty 推荐 `Http2FrameCodec` + `Http2MultiplexHandler`：每个 stream 是一个子 Channel；gRPC-Java 则直接基于 `Http2ConnectionHandler` 自己管理流。

## 一、为什么需要 HTTP/2

HTTP/1.1 一条连接同一时刻只能有一个请求在途（pipelining 要求响应按序返回，一个慢响应堵住后面所有响应，实践中几乎没人开）。并发靠多开连接：

```text
Little 定律：所需连接数 ≈ QPS × 平均延迟
服务 A 调服务 B：2 000 QPS × 50 ms = 100 条连接（HTTP/1.1，每条连接串行）
              ×  200 个 A 实例   = B 侧 20 000 条连接，外加每条的 TLS 握手与内核缓冲
HTTP/2：每个 A 实例 1～2 条连接即可承载 100 个并发 stream
```

浏览器侧同理：HTTP/1.1 每个域名最多约 6 条连接，于是有了域名分片、雪碧图这些历史技巧。HTTP/2 的答案是：**一条连接、多路复用、头部压缩、二进制分帧**。

## 二、帧、流与 HPACK

所有内容都被切成帧，帧头固定 9 字节：长度 24 位、类型 8 位、标志 8 位、保留 1 位 + stream id 31 位。默认最大帧 payload `SETTINGS_MAX_FRAME_SIZE` = 16 384 字节。

| 帧类型 | 作用 | 备注 |
| --- | --- | --- |
| `HEADERS` / `CONTINUATION` | 请求 / 响应头（HPACK 编码） | `END_STREAM` 标志表示这一侧发完 |
| `DATA` | body | **唯一受流控约束**的帧 |
| `SETTINGS` | 连接参数协商 | 必须 ACK |
| `WINDOW_UPDATE` | 增加流或连接的窗口 | stream id = 0 表示连接级 |
| `RST_STREAM` | 取消单个流，不影响连接 | 客户端取消请求就发它 |
| `PING` / `GOAWAY` | 保活测 RTT / 优雅关闭 | GOAWAY 带 last-stream-id |

stream id：客户端发起的是奇数，服务端（推送）是偶数，0 代表连接本身；id 单调递增不复用，用到 2³¹−1 就必须换新连接。

<figure class="fig">
<svg viewBox="0 0 760 256" class="dg" role="img" aria-label="图 1：三个 stream 的帧在一条 TCP 连接上交错，服务端按 stream id 分发到子 Channel">
<text class="ts" x="80" y="34" text-anchor="middle">客户端请求</text>
<text class="ts" x="380" y="90" text-anchor="middle">一条 TCP 连接上交错的帧</text>
<text class="ts" x="680" y="34" text-anchor="middle">Http2StreamChannel</text>
<rect class="b1" x="20" y="50" width="120" height="36" rx="8"/>
<rect class="b2" x="20" y="110" width="120" height="36" rx="8"/>
<rect class="b3" x="20" y="170" width="120" height="36" rx="8"/>
<text class="ts" x="80" y="68" text-anchor="middle" dominant-baseline="middle">stream 1：GET /a</text>
<text class="ts" x="80" y="128" text-anchor="middle" dominant-baseline="middle">stream 3：POST /b</text>
<text class="ts" x="80" y="188" text-anchor="middle" dominant-baseline="middle">stream 5：GET /c</text>
<line class="l" x1="140" y1="68" x2="160" y2="128" marker-end="url(#arr)"/>
<line class="l" x1="140" y1="128" x2="160" y2="128" marker-end="url(#arr)"/>
<line class="l" x1="140" y1="188" x2="160" y2="128" marker-end="url(#arr)"/>
<rect class="bg" x="160" y="100" width="440" height="56" rx="8"/>
<rect class="b1" x="172" y="112" width="40" height="32" rx="6"/>
<rect class="b1" x="219" y="112" width="40" height="32" rx="6"/>
<rect class="b2" x="266" y="112" width="40" height="32" rx="6"/>
<rect class="b2" x="313" y="112" width="40" height="32" rx="6"/>
<rect class="b1" x="360" y="112" width="40" height="32" rx="6"/>
<rect class="b3" x="407" y="112" width="40" height="32" rx="6"/>
<rect class="b2" x="454" y="112" width="40" height="32" rx="6"/>
<rect class="b3" x="501" y="112" width="40" height="32" rx="6"/>
<rect class="b1" x="548" y="112" width="40" height="32" rx="6"/>
<text class="ts" x="192" y="128" text-anchor="middle" dominant-baseline="middle">H1</text>
<text class="ts" x="239" y="128" text-anchor="middle" dominant-baseline="middle">D1</text>
<text class="ts" x="286" y="128" text-anchor="middle" dominant-baseline="middle">H3</text>
<text class="ts" x="333" y="128" text-anchor="middle" dominant-baseline="middle">D3</text>
<text class="ts" x="380" y="128" text-anchor="middle" dominant-baseline="middle">D1</text>
<text class="ts" x="427" y="128" text-anchor="middle" dominant-baseline="middle">H5</text>
<text class="ts" x="474" y="128" text-anchor="middle" dominant-baseline="middle">D3</text>
<text class="ts" x="521" y="128" text-anchor="middle" dominant-baseline="middle">D5</text>
<text class="ts" x="568" y="128" text-anchor="middle" dominant-baseline="middle">D1</text>
<line class="l" x1="600" y1="128" x2="620" y2="68" marker-end="url(#arr)"/>
<line class="l" x1="600" y1="128" x2="620" y2="128" marker-end="url(#arr)"/>
<line class="l" x1="600" y1="128" x2="620" y2="188" marker-end="url(#arr)"/>
<rect class="b1" x="620" y="50" width="120" height="36" rx="8"/>
<rect class="b2" x="620" y="110" width="120" height="36" rx="8"/>
<rect class="b3" x="620" y="170" width="120" height="36" rx="8"/>
<text class="ts" x="680" y="68" text-anchor="middle" dominant-baseline="middle">子 Channel #1</text>
<text class="ts" x="680" y="128" text-anchor="middle" dominant-baseline="middle">子 Channel #3</text>
<text class="ts" x="680" y="188" text-anchor="middle" dominant-baseline="middle">子 Channel #5</text>
<rect class="bg" x="20" y="220" width="720" height="28" rx="7"/>
<text class="ts" x="380" y="234" text-anchor="middle" dominant-baseline="middle">H = HEADERS 帧，D = DATA 帧；每帧 9 字节头里的 31 位 stream id 决定它属于哪个请求</text>
</svg>
<figcaption>图 1：慢的 stream 3 不会堵住 stream 1 和 5——前提是 TCP 层没有丢包，丢包时所有 stream 一起等重传</figcaption>
</figure>

**HPACK** 解决的是「每个请求都重复发几百字节相同的头」。它有三个手段：61 项的静态表（`:method GET`、`:status 200` 这类常见头直接用一个索引表示）；连接级的动态表（默认 `SETTINGS_HEADER_TABLE_SIZE` = 4 096 字节，发过的头下次只发索引）；以及对字面量做 Huffman 编码。一个带 Cookie 和鉴权头、约 600 字节的请求头，在同一连接上第二次发送时往往只剩几十字节。代价是**动态表是连接级状态**，编解码必须严格按帧顺序进行——这也是 HTTP/2 无法在 TCP 之上「乱序处理」的原因之一。Netty 用 `maxHeaderListSize` 限制解压后的头总大小（默认 8 192，以所用版本源码为准），防止「HPACK 炸弹」。

## 三、流控：两级窗口与 BDP

HTTP/2 在 TCP 流控之上又做了一层：每个流、以及整条连接，各有一个**发送窗口**。发送 DATA 时两个窗口都要扣减，任一归零就必须停；接收方消费数据后用 `WINDOW_UPDATE` 归还额度。初始值都是 **65 535 字节**。

两个容易混淆的规则：

- `SETTINGS_INITIAL_WINDOW_SIZE` **只改流级窗口**，连接窗口只能靠 stream 0 上的 `WINDOW_UPDATE` 增大；
- 窗口上限是 2³¹−1，接收方决定什么时候归还。Netty 的 `DefaultHttp2LocalFlowController` 默认在消费达到窗口一半时（`windowUpdateRatio` = 0.5）才发 `WINDOW_UPDATE`，避免每帧一个更新。

<figure class="fig">
<svg viewBox="0 0 760 280" class="dg" role="img" aria-label="图 2：窗口耗尽后发送方停顿一个 RTT，等到 WINDOW_UPDATE 才继续">
<text class="ts" x="380" y="24" text-anchor="middle">单个流的发送窗口（初始 65 535 B，每帧 16 KB，接收方消费过半才回 WINDOW_UPDATE）</text>
<rect class="bg" x="392" y="60" width="146" height="150" rx="7"/>
<text class="ts" x="465" y="76" text-anchor="middle" dominant-baseline="middle">停顿 1 RTT</text>
<text class="ts" x="465" y="94" text-anchor="middle" dominant-baseline="middle">等 WINDOW_UPDATE</text>
<rect class="b1" x="80" y="90" width="50" height="120" rx="4"/>
<rect class="b1" x="160" y="120" width="50" height="90" rx="4"/>
<rect class="b1" x="240" y="150" width="50" height="60" rx="4"/>
<rect class="b1" x="320" y="180" width="50" height="30" rx="4"/>
<rect class="b4" x="400" y="206" width="50" height="4" rx="1"/>
<rect class="b4" x="480" y="206" width="50" height="4" rx="1"/>
<rect class="b2" x="560" y="150" width="50" height="60" rx="4"/>
<rect class="b2" x="640" y="90" width="50" height="120" rx="4"/>
<text class="ts" x="105" y="82" text-anchor="middle">64K</text>
<text class="ts" x="185" y="112" text-anchor="middle">48K</text>
<text class="ts" x="265" y="142" text-anchor="middle">32K</text>
<text class="ts" x="345" y="172" text-anchor="middle">16K</text>
<text class="ts" x="425" y="198" text-anchor="middle">0</text>
<text class="ts" x="505" y="198" text-anchor="middle">0</text>
<text class="ts" x="585" y="142" text-anchor="middle">32K</text>
<text class="ta" x="585" y="122" text-anchor="middle">WINDOW_UPDATE</text>
<text class="ts" x="665" y="82" text-anchor="middle">64K</text>
<line class="l" x1="60" y1="210" x2="720" y2="210"/>
<text class="ts" x="105" y="228" text-anchor="middle">t0</text>
<text class="ts" x="185" y="228" text-anchor="middle">t1</text>
<text class="ts" x="265" y="228" text-anchor="middle">t2</text>
<text class="ts" x="345" y="228" text-anchor="middle">t3</text>
<text class="ts" x="425" y="228" text-anchor="middle">t4</text>
<text class="ts" x="505" y="228" text-anchor="middle">t5</text>
<text class="ts" x="585" y="228" text-anchor="middle">t6</text>
<text class="ts" x="665" y="228" text-anchor="middle">t7</text>
<rect class="bg" x="20" y="242" width="720" height="28" rx="7"/>
<text class="ts" x="380" y="256" text-anchor="middle" dominant-baseline="middle">RTT = 100 ms 时，单流吞吐上限 ≈ 65 535 B / 0.1 s ≈ 640 KB/s ≈ 5.2 Mbps，与带宽无关</text>
</svg>
<figcaption>图 2：发送方 4 帧就耗尽默认窗口，之后整整一个 RTT 无事可做；窗口 ≥ BDP 时这段停顿才会消失</figcaption>
</figure>

要让一个流跑满链路，窗口至少要等于**带宽时延积**（BDP = 带宽 × RTT）：

```text
同机房：  10 Gbps × 0.5 ms = 1.25 GB/s × 0.0005 s ≈ 625 KB   → 默认 64 KB 只能跑到约 1 Gbps
跨地域：  1 Gbps  × 40 ms  = 125 MB/s × 0.04 s   = 5 MB      → 默认窗口只能跑 64 KB / 40 ms ≈ 1.6 MB/s
```

窗口也是接收方的内存承诺：流窗口设成 5 MB、并发 100 个流，最坏要缓冲 500 MB。所以常见配置是**流窗口适中（如 1 MB）、连接窗口更大但封顶（如 8～16 MB）**，用连接窗口限住总内存。

## 四、SETTINGS 与连接建立：ALPN、h2c 与 prior knowledge

连接建立后，客户端先发 24 字节的连接前言 `PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n`，双方各发一个 `SETTINGS` 帧。关键参数：

| SETTINGS | 默认 | 工程含义 |
| --- | --- | --- |
| `MAX_CONCURRENT_STREAMS` | 协议上不限 | 服务端的并发上限，超了对端会收到 `REFUSED_STREAM`；Netty 的 `Http2Settings.defaultSettings()` 不替你设，建议显式配置 100～1 000 |
| `INITIAL_WINDOW_SIZE` | 65 535 | 每个流的初始接收窗口 |
| `MAX_FRAME_SIZE` | 16 384 | 单帧 payload 上限 |
| `HEADER_TABLE_SIZE` | 4 096 | HPACK 动态表大小 |
| `MAX_HEADER_LIST_SIZE` | 协议上不限 | 解压后头总大小上限 |

怎么知道对端说 HTTP/2？三种方式：

| 方式 | 过程 | 用在哪 |
| --- | --- | --- |
| ALPN（h2） | TLS 握手里协商出 `h2`，零额外 RTT | 浏览器、公网服务，事实标准 |
| h2c Upgrade | 明文 HTTP/1.1 带 `Upgrade: h2c` 与 `HTTP2-Settings`，101 后切换 | 很少用，RFC 9113 已弃用 |
| prior knowledge | 明文直接发连接前言 | 内网 gRPC（`usePlaintext()`）、服务网格 sidecar 之间 |

Netty 里 ALPN 通过 `SslContextBuilder` 配置，`ApplicationProtocolNegotiationHandler` 在握手完成后回调：

```java
SslContext ssl = SslContextBuilder.forServer(certFile, keyFile)
        .ciphers(Http2SecurityUtil.CIPHERS, SupportedCipherSuiteFilter.INSTANCE)
        .applicationProtocolConfig(new ApplicationProtocolConfig(
                ApplicationProtocolConfig.Protocol.ALPN,
                ApplicationProtocolConfig.SelectorFailureBehavior.NO_ADVERTISE,
                ApplicationProtocolConfig.SelectedListenerFailureBehavior.ACCEPT,
                ApplicationProtocolNames.HTTP_2, ApplicationProtocolNames.HTTP_1_1))
        .build();

ch.pipeline().addLast(ssl.newHandler(ch.alloc()),
    new ApplicationProtocolNegotiationHandler(ApplicationProtocolNames.HTTP_1_1) {
        @Override
        protected void configurePipeline(ChannelHandlerContext ctx, String protocol) {
            if (ApplicationProtocolNames.HTTP_2.equals(protocol)) {
                ctx.pipeline().addLast(
                    Http2FrameCodecBuilder.forServer()
                        .initialSettings(Http2Settings.defaultSettings()
                            .maxConcurrentStreams(500)
                            .initialWindowSize(1024 * 1024))
                        .build(),
                    new Http2MultiplexHandler(new ChannelInitializer<Http2StreamChannel>() {
                        @Override
                        protected void initChannel(Http2StreamChannel sc) {
                            sc.pipeline().addLast(new HelloStreamHandler());
                        }
                    }));
            } else {   // 回退 HTTP/1.1
                ctx.pipeline().addLast(new HttpServerCodec(), new HttpObjectAggregator(1 << 20),
                        new Http1Handler());
            }
        }
    });
```

TLS 细节（证书、OpenSSL 与 JDK provider 的差异）见 [TLS、SNI 与传输安全](#/transport/tls)。明文场景下 `CleartextHttp2ServerUpgradeHandler` 可以同时接受 prior knowledge 和 h2c Upgrade。

## 五、Netty 的两套 API：子 Channel 模型 vs 连接级 Handler

| 维度 | `Http2FrameCodec` + `Http2MultiplexHandler` | `Http2ConnectionHandler` + `Http2FrameListener` |
| --- | --- | --- |
| 编程模型 | 每个 stream 一个 `Http2StreamChannel`，有自己的 Pipeline | 一个 Handler 收所有流的回调，自己按 streamId 分派 |
| 读写对象 | `Http2HeadersFrame`、`Http2DataFrame` 等帧对象 | `onHeadersRead` / `onDataRead` 回调 + `encoder().writeData(...)` |
| 流控归还 | 子 Channel 读取数据帧后自动归还 | `onDataRead` 的返回值，或稍后 `consumeBytes` |
| 复用 HTTP/1 Handler | 可以：子 Channel 加 `Http2StreamFrameToHttpObjectCodec` | 需要自己转换 |
| 开销 | 每流一个 Channel 对象和 Pipeline | 最低 |
| 谁在用 | 一般 HTTP/2 服务、Reactor Netty | gRPC-Java |

旧的 `Http2MultiplexCodec` 已被前者取代。子 Channel 里的 Handler 写起来像普通 Channel：

```java
public class HelloStreamHandler extends ChannelInboundHandlerAdapter {
    @Override
    public void channelRead(ChannelHandlerContext ctx, Object msg) {
        if (msg instanceof Http2HeadersFrame && ((Http2HeadersFrame) msg).isEndStream()) {
            reply(ctx);                                  // GET：只有头
        } else if (msg instanceof Http2DataFrame) {
            Http2DataFrame data = (Http2DataFrame) msg;
            try {
                consume(data.content());                 // 处理 body 片段
                if (data.isEndStream()) reply(ctx);
            } finally {
                data.release();                          // DataFrame 是引用计数对象
            }
        }
    }

    private void reply(ChannelHandlerContext ctx) {
        Http2Headers h = new DefaultHttp2Headers().status("200")
                .set(HttpHeaderNames.CONTENT_TYPE, "text/plain");
        ctx.write(new DefaultHttp2HeadersFrame(h));
        ctx.writeAndFlush(new DefaultHttp2DataFrame(
                Unpooled.copiedBuffer("hi", CharsetUtil.UTF_8), true)); // endStream
    }
}
```

线程归属：所有子 Channel 与父 Channel 共用同一个 EventLoop，一个流里阻塞就是整条连接、乃至这个 EventLoop 上所有连接阻塞。

## 六、gRPC-Java 如何用 Netty 的 HTTP/2

gRPC-Java 的 `grpc-netty`（及 shaded 版本）没有用子 Channel 模型，而是让 `NettyServerHandler` / `NettyClientHandler` 继承 `Http2ConnectionHandler`，自己维护 stream 到 call 的映射，以省掉每流一个 Channel 的开销。几个和本页直接相关的设计：

- **流控窗口**：默认 1 MiB（`NettyServerBuilder.flowControlWindow`），并可基于 PING 测量 BDP 自动放大窗口（是否默认开启以所用版本源码为准）；
- **keepalive**：客户端按 `keepAliveTime` 发 PING；服务端 `permitKeepAliveTime` 太严时会回 `GOAWAY(ENHANCE_YOUR_CALM, "too_many_pings")`；
- **连接寿命**：`maxConnectionAge` 定期发 GOAWAY 让客户端重连，用来在扩容后重新均衡连接。

更多框架层面的对比见 [主流框架里的 Netty：gRPC、Dubbo 与 Reactor Netty](#/advanced/ecosystem)。

## 例子：跨地域同步，窗口该设多大

上海到法兰克福，RTT 约 200 ms，专线 200 Mbps，用 gRPC 单流同步文件，实测只有 2.5 Mbps：

```text
BDP          = 200 Mbps × 0.2 s = 25 MB/s × 0.2 s = 5 MB
默认窗口上限 = 65 535 B / 0.2 s ≈ 320 KB/s ≈ 2.6 Mbps      ← 与实测吻合，瓶颈是窗口
窗口 1 MiB   = 1 MiB / 0.2 s = 5 MB/s = 40 Mbps
窗口 8 MiB   = 40 MB/s > 25 MB/s                           ← 能跑满带宽
```

调整方案：流窗口 8 MiB（或开启 BDP 自动调窗），连接窗口 ≥ 8 MiB × 并发流数，但封顶到接收方能承受的内存（例如 64 MiB）；同时确认 TCP 层的 `SO_RCVBUF` 和内核 `tcp_rmem` 上限也 ≥ 5 MB，否则瓶颈只是从 HTTP/2 窗口下移到 TCP 窗口（参考 [TCP 参数与内核交互](#/transport/tcp-tuning)）。

## 深化：子 Channel 的背压与 WINDOW_UPDATE

流控窗口本应是「接收方处理不过来就别再发」的背压信号。但在 `Http2MultiplexHandler` 下，**数据帧被子 Channel 读出、交给 Pipeline 后，额度就会归还**（读完成时发出 `WINDOW_UPDATE`，以所用版本源码为准），与业务是否处理完无关。如果子 Channel 的 Handler 把 `Http2DataFrame` 丢进业务线程池排队，窗口会一直被打开，客户端以全速上传，业务队列无限增长——HTTP/2 流控形同虚设。

正确做法和 HTTP/1.1 流式上传一样：对子 Channel 关闭 autoRead（`sc.config().setAutoRead(false)`），业务处理完一批后再 `sc.read()`。这样未读的数据帧堆积在子 Channel 的入站队列里，额度不归还，对端在一个窗口内就会停下，内存上限 = 流窗口 × 并发流数。用 `Http2ConnectionHandler` 时，对应的做法是 `onDataRead` 返回 0，处理完再调用 `connection().local().flowController().consumeBytes(stream, n)`。

反过来，**发送方向**也要看可写性：子 Channel 的 `isWritable()` 同时反映流窗口和父连接的写缓冲，大响应要按它分段写，否则数据堆在 Netty 的 `Http2RemoteFlowController` 里等窗口，同样是内存问题。

## 常见坑

1. **以为 HTTP/2 消灭了队头阻塞**：TCP 丢包时所有 stream 都等重传，2% 丢包下单连接 HTTP/2 可能不如 6 条 HTTP/1.1 连接；彻底解决要 HTTP/3（QUIC）。
2. **一条连接打到 L4 负载均衡**：L4 按连接均衡，长连接上的所有请求都落在同一后端，扩容后新实例没流量；用 L7 负载均衡、客户端负载均衡，或 `maxConnectionAge` 定期轮换。
3. **把 GOAWAY 当成致命错误**：GOAWAY 的 last-stream-id 之后的流服务端保证没处理，可以安全重试，之前的流会正常完成；客户端应停止在旧连接上开新流并建新连接。服务端发布时先发 GOAWAY，再等在途流结束（Netty 的 `gracefulShutdownTimeoutMillis` 默认 30 s）。
4. **只调了 `initialWindowSize`**：连接窗口仍是 65 535，所有流加起来也只有 64 KB 额度；要同时放大连接窗口。
5. **不设 `MAX_CONCURRENT_STREAMS`**：单个客户端能开成千上万个流压垮服务端；同时关注 Rapid Reset（CVE-2023-44487），升级到修复版本（4.1.100.Final 及以后）并配置 RST 帧速率限制。
6. **子 Channel 里不释放 `Http2DataFrame`**：每个流泄漏一点，最终 `LEAK:` 报告和直接内存 OOM。
7. **在子 Channel Handler 里阻塞**：子 Channel 共用父连接的 EventLoop，一个流阻塞全部流。

## 自测题

> [!QUESTION] HTTP/2 解决了 HTTP/1.1 的哪种队头阻塞？没解决哪种？
> 解决了应用层的：HTTP/1.1 一条连接上响应必须按序返回，慢请求堵住后面的请求；HTTP/2 的帧带 stream id 可以交错。没解决 TCP 层的：丢一个包时整个字节流都要等重传，所有 stream 一起停，这要靠 HTTP/3/QUIC。

> [!QUESTION] RTT 为 100 ms、默认窗口 65 535 字节时，单流吞吐上限是多少？想跑满 1 Gbps 窗口至少多大？
> 65 535 B / 0.1 s ≈ 640 KB/s ≈ 5.2 Mbps。BDP = 125 MB/s × 0.1 s = 12.5 MB，窗口至少 12.5 MB，连接窗口也要同步放大。

> [!QUESTION] `SETTINGS_INITIAL_WINDOW_SIZE` 设成 1 MB 后，连接窗口是多少？
> 仍是 65 535 字节。该设置只影响流级窗口，连接窗口只能通过 stream 0 上的 `WINDOW_UPDATE` 增大。

> [!QUESTION] `Http2MultiplexHandler` 下如何让 HTTP/2 流控真正起到背压作用？
> 对子 Channel 关闭 autoRead，业务处理完再调用 `read()`。因为子 Channel 读出数据帧后就会归还额度，若立刻把帧丢进业务队列，窗口会一直打开；控制读取节奏才能让未归还的额度挡住对端。

> [!QUESTION] gRPC 客户端连到 L4 负载均衡后的 3 个实例，扩容到 6 个后新实例几乎没有流量，为什么？怎么办？
> HTTP/2 长连接复用，L4 只在建连时做一次均衡，已有连接上的所有请求都留在老实例。可在服务端设 `maxConnectionAge` 定期 GOAWAY 促使重连，或改用 L7 / 客户端负载均衡。
