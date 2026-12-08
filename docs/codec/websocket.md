---
level: 进阶
tags: [WebSocket, WebSocketServerProtocolHandler, ChannelGroup, 推送, 背压]
summary: WebSocket 握手与帧、WebSocketServerProtocolHandler 的职责、握手鉴权、心跳，以及广播时的内存共享与慢客户端处理。
---

# WebSocket：握手、帧与消息推送

> [!ABSTRACT] 一句话版本
> - WebSocket 从一次 HTTP `Upgrade` 开始，握手成功后同一条 TCP 连接改说帧协议；鉴权必须在握手**之前**做完。
> - `WebSocketServerProtocolHandler` 负责握手、Ping/Pong、Close 和帧大小检查，业务只处理 Text/Binary 帧。
> - 广播的成本不在「写 N 次」，而在「慢客户端把共享的 ByteBuf 钉在内存里」：按 `isWritable()` 降级或断开。

## 一、握手：一次 HTTP Upgrade

客户端发一个普通的 HTTP/1.1 GET，带上 `Upgrade: websocket`、`Connection: Upgrade`、`Sec-WebSocket-Version: 13` 和一个随机的 `Sec-WebSocket-Key`（16 字节随机数的 Base64）。服务端回 `101 Switching Protocols`，并证明自己「看懂了」这个握手：

```text
Sec-WebSocket-Accept = Base64( SHA-1( Sec-WebSocket-Key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11" ) )

RFC 6455 的样例：Key = dGhlIHNhbXBsZSBub25jZQ==  →  Accept = s3pPLMBiTxaQ9kYGzzhZRbK+xOo=
```

这个算法不是安全机制，只是防止普通 HTTP 服务或缓存代理被误当成 WebSocket 服务端。握手完成后，Netty 会把 Pipeline 里的 HTTP 编解码器换成 WebSocket 帧编解码器（`WebSocketServerHandshaker.handshake` 中完成），同一个 Channel 从此不再说 HTTP。

<figure class="fig">
<svg viewBox="0 0 760 400" class="dg" role="img" aria-label="图 1：WebSocket 握手时序，鉴权在 Upgrade 之前完成">
<rect class="b" x="30" y="36" width="160" height="34" rx="8"/>
<rect class="b3" x="290" y="36" width="180" height="34" rx="8"/>
<rect class="b1" x="530" y="36" width="210" height="34" rx="8"/>
<text class="tb" x="110" y="53" text-anchor="middle" dominant-baseline="middle">浏览器</text>
<text class="tb" x="380" y="53" text-anchor="middle" dominant-baseline="middle">WsAuthHandler</text>
<text class="ts" x="635" y="53" text-anchor="middle" dominant-baseline="middle">WebSocketServerProtocolHandler</text>
<line class="ld" x1="110" y1="70" x2="110" y2="392"/>
<line class="ld" x1="380" y1="70" x2="380" y2="392"/>
<line class="ld" x1="635" y1="70" x2="635" y2="392"/>
<text class="ts" x="245" y="100" text-anchor="middle">GET /ws?ticket=t1（Upgrade: websocket）</text>
<line class="l" x1="110" y1="110" x2="380" y2="110" marker-end="url(#arr)"/>
<text class="ts" x="245" y="126" text-anchor="middle">Sec-WebSocket-Key: dGhl…ZQ==</text>
<text class="ts" x="245" y="160" text-anchor="middle">校验失败：401 + close</text>
<line class="ld" x1="380" y1="170" x2="110" y2="170" marker-end="url(#arr)"/>
<text class="ts" x="507" y="200" text-anchor="middle">通过：attr 记 userId，fireChannelRead</text>
<line class="l" x1="380" y1="210" x2="635" y2="210" marker-end="url(#arr)"/>
<text class="ts" x="372" y="252" text-anchor="middle">101 Switching Protocols</text>
<line class="la" x1="635" y1="262" x2="110" y2="262" marker-end="url(#arr-a)"/>
<text class="ts" x="372" y="278" text-anchor="middle">Sec-WebSocket-Accept: s3pPLMBiTxaQ9kYGzzhZRbK+xOo=</text>
<rect class="b2" x="530" y="290" width="210" height="44" rx="8"/>
<text class="ts" x="635" y="304" text-anchor="middle" dominant-baseline="middle">移除 Aggregator，换上 ws 编解码</text>
<text class="ts" x="635" y="322" text-anchor="middle" dominant-baseline="middle">触发 HandshakeComplete 事件</text>
<text class="ts" x="372" y="346" text-anchor="middle">PingWebSocketFrame / TextWebSocketFrame（客户端帧必须掩码）</text>
<line class="l" x1="110" y1="356" x2="635" y2="356" marker-end="url(#arr)"/>
<text class="ts" x="372" y="376" text-anchor="middle">PongWebSocketFrame 自动回复 · Close 回显后关闭</text>
<line class="la" x1="635" y1="386" x2="110" y2="386" marker-end="url(#arr-a)"/>
</svg>
<figcaption>图 1：鉴权 Handler 挡在协议 Handler 前面，失败直接 401；成功后 101 响应切换协议，Ping/Close 由协议 Handler 自动应答</figcaption>
</figure>

## 二、WebSocketServerProtocolHandler 替你做了什么

| 职责 | 行为 | 可调项 |
| --- | --- | --- |
| 握手 | 匹配 `websocketPath` 的请求走握手，其余请求原样往后传；完成后触发 `HandshakeComplete` 用户事件 | `checkStartsWith`、`subprotocols`、`handshakeTimeoutMillis`（默认 10 s） |
| Ping | 收到 Ping 自动回 Pong（复用 payload） | — |
| Pong | 默认直接丢弃，业务收不到 | `dropPongFrames` |
| Close | 回显 Close 帧并关闭连接 | `handleCloseFrames` |
| 帧检查 | 单帧 payload 超过 `maxFramePayloadLength`（默认 65536）或违反协议时，发 Close（1009 / 1002）并关闭 | `decoderConfig` |

它要求前面已经有 `HttpServerCodec` 和 `HttpObjectAggregator`（握手请求按 `FullHttpRequest` 处理）。握手成功后，`HttpObjectAggregator`、`HttpContentCompressor` 会被移除，`HttpServerCodec` 被替换成帧编解码器，所以聚合器的上限给 8 KB 足够——握手请求没有 body。

```java
ChannelPipeline p = ch.pipeline();
p.addLast(new IdleStateHandler(60, 25, 0));              // 放最前：所有读写都算活动
p.addLast(new HttpServerCodec());
p.addLast(new HttpObjectAggregator(8 * 1024));
p.addLast(new HeartbeatHandler());                       // 读空闲关连接，写空闲发 Ping
p.addLast(new WsAuthHandler(ticketService));             // 握手前鉴权，成功后移除自己
p.addLast(new WebSocketServerCompressionHandler());      // permessage-deflate，按需
p.addLast(new WebSocketServerProtocolHandler(WebSocketServerProtocolConfig.newBuilder()
        .websocketPath("/ws")
        .checkStartsWith(true)                           // 允许 /ws?ticket=...
        .maxFramePayloadLength(64 * 1024)
        .allowExtensions(true)                           // 启用压缩扩展必须打开
        .build()));
p.addLast(new WebSocketFrameAggregator(1024 * 1024));    // 把分片拼成完整消息，上限 1 MB
p.addLast(bizGroup, new PushFrameHandler(sessions));
```

## 三、帧类型、帧大小与分片

| opcode | Netty 类 | 说明 |
| --- | --- | --- |
| 0x1 | `TextWebSocketFrame` | UTF-8 文本，协议 Handler 默认校验编码 |
| 0x2 | `BinaryWebSocketFrame` | 二进制，适合 Protobuf |
| 0x0 | `ContinuationWebSocketFrame` | 分片消息的后续片段 |
| 0x8 / 0x9 / 0xA | `CloseWebSocketFrame` / `PingWebSocketFrame` / `PongWebSocketFrame` | 控制帧：payload ≤ 125 字节，不能分片 |

帧头只有 2～14 字节：2 字节基础头；payload ≤ 125 时长度直接放在第 2 字节，126～65535 再加 2 字节，更大加 8 字节；**客户端发往服务端的帧必须带 4 字节掩码**，服务端发的不带。所以推送一条 200 字节的消息，线路开销只有 2 字节，比 HTTP 轮询每次几百字节的头省得多。

一条消息可以拆成多帧：第一帧 `TextWebSocketFrame(finalFragment=false)`，后续 `ContinuationWebSocketFrame`，最后一片 `finalFragment=true`。浏览器一般整条发送，但某些客户端库和代理会分片。不装 `WebSocketFrameAggregator` 时，业务 Handler 只拿到第一片，JSON 解析失败；而且 UTF-8 多字节字符可能被劈在两片之间。

两个上限要分清：`maxFramePayloadLength` 管**单帧**，超了以 1009（`WebSocketCloseStatus.MESSAGE_TOO_BIG`）关闭；`WebSocketFrameAggregator(maxContentLength)` 管**整条消息**，超了抛 `TooLongFrameException`。设成同一个量级，并在 `exceptionCaught` 里关连接。

## 四、握手阶段鉴权

浏览器的 `new WebSocket(url)` **不能自定义请求头**，所以 token 只能放在 query、Cookie 或 `Sec-WebSocket-Protocol` 里。放 query 会进访问日志，推荐先用 HTTPS 接口换一个**一次性、30 秒有效**的 ticket，再拿 ticket 建连。鉴权必须在 101 之前：升级之后再踢人，连接、内存和一次握手的 CPU 都已经花掉了。

```java
public class WsAuthHandler extends SimpleChannelInboundHandler<FullHttpRequest> {
    public static final AttributeKey<String> USER = AttributeKey.valueOf("user");
    private final TicketService tickets;

    public WsAuthHandler(TicketService tickets) {
        super(false);                 // 不自动释放：成功时要把 req 继续传给协议 Handler
        this.tickets = tickets;
    }

    @Override
    protected void channelRead0(ChannelHandlerContext ctx, FullHttpRequest req) {
        List<String> t = new QueryStringDecoder(req.uri()).parameters().get("ticket");
        String user = t == null ? null : tickets.consumeLocal(t.get(0)); // 本地校验，不阻塞
        if (user == null) {
            req.release();
            FullHttpResponse resp = new DefaultFullHttpResponse(
                    HttpVersion.HTTP_1_1, HttpResponseStatus.UNAUTHORIZED);
            HttpUtil.setContentLength(resp, 0);
            ctx.writeAndFlush(resp).addListener(ChannelFutureListener.CLOSE);
            return;
        }
        ctx.channel().attr(USER).set(user);
        ctx.pipeline().remove(this);  // 只鉴权一次
        ctx.fireChannelRead(req);     // 引用交给下一个 Handler
    }
}
```

ticket 校验如果要查 Redis，不能在 EventLoop 上同步等：先 `config().setAutoRead(false)`，异步回调里切回 `ctx.executor()` 再继续传递请求。`websocketPath` 带 query 时的匹配规则在不同小版本有差异，用 `checkStartsWith(true)` 最稳（以所用版本源码为准）。

## 五、心跳与空闲检测

WebSocket 连接常被 NAT、负载均衡器在 60 秒左右的空闲后静默回收，两端都不知道。做法：

- **服务端写空闲 25 s 发 `PingWebSocketFrame`**：浏览器会自动回 Pong，JS 层无感知；
- **读空闲 60 s 关闭**：包含 Pong 在内什么都没收到，说明对端已死；
- `IdleStateHandler` 要放在协议 Handler **之前**：Pong 帧默认被协议 Handler 丢弃，放在它后面就永远看不到 Pong，健康连接也会被误杀。

浏览器 JS 不能主动发 Ping 帧，所以客户端发起的心跳通常是应用层文本消息（如 `{"t":"hb"}`），服务端照常当读事件处理即可。更多重连与退避策略见 [心跳、重连与连接管理](#/reliability/heartbeat)。

## 六、广播：ChannelGroup 与慢客户端

```java
static final ChannelGroup ROOM = new DefaultChannelGroup(GlobalEventExecutor.INSTANCE);

// PushFrameHandler：握手完成才加入，连接关闭时 ChannelGroup 会自动移除
public void userEventTriggered(ChannelHandlerContext ctx, Object evt) throws Exception {
    if (evt instanceof WebSocketServerProtocolHandler.HandshakeComplete) {
        ROOM.add(ctx.channel());
    }
    super.userEventTriggered(ctx, evt);
}

// MQ 消费线程：一份 ByteBuf，只发给可写的连接
TextWebSocketFrame frame = new TextWebSocketFrame(Unpooled.copiedBuffer(json, CharsetUtil.UTF_8));
ROOM.writeAndFlush(frame, ch -> ch.isWritable());   // 无需手动 release(frame)
```

`DefaultChannelGroup.writeAndFlush` 对每个 Channel 写的是消息的 `retainedDuplicate()`：共享同一块内存、各自独立读写指针、引用计数 +1，全部写完后再释放原消息。所以 10 万个连接广播 2 KB 只占一份 2 KB 的 body，而不是 200 MB。

<figure class="fig">
<svg viewBox="0 0 760 300" class="dg" role="img" aria-label="图 2：ChannelGroup 广播共享一份 ByteBuf，按可写性对慢客户端降级或断开">
<rect class="b" x="20" y="116" width="150" height="64" rx="9"/>
<text class="ts" x="95" y="132" text-anchor="middle" dominant-baseline="middle">推送服务</text>
<text class="ts" x="95" y="148" text-anchor="middle" dominant-baseline="middle">MQ 消费线程</text>
<text class="ts" x="95" y="164" text-anchor="middle" dominant-baseline="middle">1 条 2 KB 消息</text>
<line class="l" x1="170" y1="148" x2="200" y2="148" marker-end="url(#arr)"/>
<rect class="b1" x="200" y="104" width="200" height="88" rx="9"/>
<text class="ts" x="300" y="124" text-anchor="middle" dominant-baseline="middle">ChannelGroup</text>
<text class="ts" x="300" y="142" text-anchor="middle" dominant-baseline="middle">writeAndFlush(frame, 可写)</text>
<text class="ts" x="300" y="160" text-anchor="middle" dominant-baseline="middle">每个连接 retainedDuplicate</text>
<text class="ts" x="300" y="178" text-anchor="middle" dominant-baseline="middle">共享 1 份 ByteBuf</text>
<line class="l" x1="400" y1="148" x2="450" y2="50" marker-end="url(#arr)"/>
<line class="l" x1="400" y1="148" x2="450" y2="110" marker-end="url(#arr)"/>
<line class="l" x1="400" y1="148" x2="450" y2="170" marker-end="url(#arr)"/>
<line class="la" x1="400" y1="148" x2="450" y2="230" marker-end="url(#arr-a)"/>
<rect class="b2" x="450" y="30" width="290" height="40" rx="8"/>
<rect class="b2" x="450" y="90" width="290" height="40" rx="8"/>
<rect class="b3" x="450" y="150" width="290" height="40" rx="8"/>
<rect class="b4" x="450" y="210" width="290" height="40" rx="8"/>
<text class="ts" x="595" y="50" text-anchor="middle" dominant-baseline="middle">ch-1 可写：进入 ChannelOutboundBuffer</text>
<text class="ts" x="595" y="110" text-anchor="middle" dominant-baseline="middle">ch-2 可写：flush 后释放自己那份引用</text>
<text class="ts" x="595" y="170" text-anchor="middle" dominant-baseline="middle">ch-3 不可写（> 64 KB）：丢弃行情类消息</text>
<text class="ts" x="595" y="230" text-anchor="middle" dominant-baseline="middle">ch-4 连续 30 s 不可写：close 回收</text>
<rect class="bg" x="20" y="262" width="720" height="28" rx="7"/>
<text class="ts" x="380" y="276" text-anchor="middle" dominant-baseline="middle">共享只到 SslHandler / 压缩为止：之后每个连接各自一份密文</text>
</svg>
<figcaption>图 2：一份 ByteBuf 被 N 个连接共享；只要还有一个连接没写完，这块内存就不能回收，慢连接必须被降级或断开</figcaption>
</figure>

共享带来一个反直觉的后果：**内存释放取决于最慢的那个连接**。一个 4G 弱网客户端的 `ChannelOutboundBuffer` 里排着 1 000 条消息，这 1 000 块共享 ByteBuf 就都回收不了。而且水位线按每个连接各自的待写字节计算——共享的 2 KB 在 10 万个连接上各算 2 KB。

| 慢客户端策略 | 适用消息 | 实现 |
| --- | --- | --- |
| 跳过 | 行情、在线人数等「只要最新值」 | `ChannelMatcher` 里判 `isWritable()` |
| 合并 | 状态类，可覆盖 | 每连接一个「最新值」槽位，可写时再发 |
| 断开 | 不可写持续 N 秒 | `channelWritabilityChanged` 记时间，定时检查后 `close()` |
| 保证送达 | 聊天、订单通知 | 不靠写缓冲兜底：持久化 + ACK + 重连后补发 |

默认水位线是低 32 KB / 高 64 KB（`WriteBufferWaterMark`），推送场景可以保持默认甚至更低，让「慢」尽早暴露。原理见 [写缓冲、水位线与背压](#/perf/backpressure)。

## 例子：10 万连接广播一次的账

单节点 10 万 WebSocket 连接，每秒广播 5 条 2 KB 的行情消息：

```text
不共享（每连接 copiedBuffer）：2 KB × 100 000 = 195 MB / 条，每秒 ≈ 1 GB 分配
retainedDuplicate 共享：     2 KB + 100 000 × 约 150 B（duplicate 对象 + 出站 Entry）≈ 15 MB / 条
写出流量：                   2 KB × 100 000 × 5 = 1 GB/s ≈ 8 Gbps   ← 网卡先成为瓶颈
开 TLS：                     加密后每连接一份密文，在途内存按 每连接待写字节 × 连接数 计算
开 permessage-deflate：      每条消息要压缩 10 万次，按单核约 50～100 MB/s 计，≈ 2～4 核·秒 / 条
```

结论：8 Gbps 说明这个推送量对单节点不现实，要么降频、合并（只推增量），要么分摊到更多节点。

压缩扩展（`permessage-deflate`，`WebSocketServerCompressionHandler`）的取舍：

| 维度 | 开启压缩 | 不压缩 |
| --- | --- | --- |
| 流量 | JSON 通常降到 20%～40% | 原样 |
| 每连接内存 | 带上下文接管时要常驻 zlib 窗口，压缩侧约 256 KB 量级，10 万连接即数十 GB | 0 |
| 广播 CPU | 每连接独立压缩，无法复用结果 | 只编码一次 |
| 适合 | 连接少、单条消息大、带宽贵（移动端） | 海量连接广播、小消息 |

协商时可用 `server_no_context_takeover` 让每条消息独立压缩，内存压力小，压缩率下降（具体参数以所用版本源码为准）。小于几百字节的消息基本不值得压缩。

## 深化：跨节点推送——会话路由 + MQ 扇出

单节点 `ChannelGroup` 只认识本机连接。扩到多节点后，推送服务不知道用户 u42 连在哪台机器上，需要两样东西：

1. **会话路由表**：握手成功时写 Redis `ws:route:u42 → node-B`，TTL 90 s，随心跳续期；`channelInactive` 时删除（带 node 条件，避免把用户新连接的路由误删）。
2. **按节点扇出**：点对点消息查路由后发到 MQ 的 `push.node-B` 主题；房间广播发到所有节点都订阅的广播主题，每个节点只写本机的 `ChannelGroup`。

工程上的几个现场：节点重启时 10 万客户端同时重连，必须让客户端带指数退避和随机抖动，并在 LB 上限速建连；路由有短暂不一致（用户刚切到新节点），所以「保证送达」的消息必须有 ACK 与离线补发，不能只靠一次推送；MQ 消费线程只做 `writeAndFlush`，任何慢操作都会让本节点所有用户的推送一起延迟。完整的长连接网关与 IM 设计见 [长连接网关设计](#/practice/gateway) 和 [IM 推送服务：在线状态、消息投递与 ACK](#/practice/im)。

## 常见坑

1. **升级后才鉴权**：每个恶意连接都完成了握手、进了 `ChannelGroup`，再踢已经晚了。
2. **`IdleStateHandler` 放在协议 Handler 后面**：Pong 被丢弃看不到，健康连接被误判为读空闲。
3. **不装 `WebSocketFrameAggregator`**：分片消息只收到第一片，偶发 JSON 解析失败。
4. **广播时每个连接 `copiedBuffer` 一份**：10 万连接 × 2 KB = 195 MB / 条，GC 和直接内存都扛不住。
5. **广播不看 `isWritable()`**：慢客户端钉住共享内存，`ChannelOutboundBuffer` 无限增长直至 OOM。
6. **在 `ChannelGroup.writeAndFlush` 之后又 `release(frame)`**：重复释放，报 `IllegalReferenceCountException`。
7. **海量连接开压缩**：每连接 zlib 上下文吃掉几十 GB 内存，广播 CPU 翻 N 倍。
8. **token 明文放 query 且长期有效**：进入 Nginx 访问日志即泄露，应改用一次性短时 ticket。

## 自测题

> [!QUESTION] 服务端如何计算 `Sec-WebSocket-Accept`？它能防止什么？
> 把 `Sec-WebSocket-Key` 与固定 GUID `258EAFA5-E914-47DA-95CA-C5AB0DC85B11` 拼接，做 SHA-1 后 Base64。它不是鉴权，只证明对端确实是理解 WebSocket 的服务端，防止普通 HTTP 服务或缓存被误用。

> [!QUESTION] `WebSocketServerProtocolHandler` 默认处理了哪些事？业务 Handler 还要处理什么？
> 握手（含超时 10 s 和 `HandshakeComplete` 事件）、Ping 自动回 Pong、丢弃 Pong、Close 回显并关连接、单帧超过 65536 字节以 1009 关闭。业务只需处理 Text/Binary（以及聚合后的完整消息）和握手完成事件。

> [!QUESTION] 为什么握手鉴权 Handler 要用 `super(false)` 并且最后 `ctx.fireChannelRead(req)`？
> 鉴权成功时请求还要传给协议 Handler 完成握手，若自动释放，下游拿到的是 refCnt=0 的请求。失败分支则必须自己 `req.release()` 再回 401 并关闭。

> [!QUESTION] 10 万连接广播一条 2 KB 消息，用 `ChannelGroup.writeAndFlush` 时内存大约多少？什么情况下内存会持续上涨？
> body 只有一份 2 KB，外加每连接约 150 B 的 duplicate 对象与出站 Entry，约 15 MB。若有慢客户端不可写仍持续写入，它们的出站缓冲会钉住大量共享 ByteBuf，内存持续上涨，需要按 `isWritable()` 跳过、合并或断开。

> [!QUESTION] 浏览器客户端如何保活？服务端读空闲阈值怎么设？
> 浏览器无法主动发 Ping 帧，可以由服务端写空闲 25 s 发 Ping（浏览器自动回 Pong），或客户端发应用层心跳消息。服务端读空闲设为心跳间隔的 2～3 倍（如 60 s），且 `IdleStateHandler` 要在协议 Handler 之前才能看到 Pong。
