---
level: 深入
tags: [反向代理, 背压, autoRead, 连接池, HTTP, 半关闭]
summary: 用 Netty 写反向代理：前后端 Channel 配对、共享 EventLoop、双向 autoRead 背压、ByteBuf 释放与半关闭、HTTP 头改写、上游连接池、超时与安全重试。
---

# HTTP 反向代理：转发、背压与连接复用

> [!ABSTRACT] 一句话版本
> - 代理的本质是**一对 Channel**：frontend（客户端 ↔ 代理）与 backend（代理 ↔ 上游），让 backend 跑在 frontend 的同一个 EventLoop 上，整条链路无锁、无跨线程切换。
> - 背压靠 `autoRead` 双向联动：一侧不可写，就停读另一侧；否则慢客户端 + 快上游会把代理内存撑爆。
> - HTTP 层面：改写 Host、追加 `X-Forwarded-For`、剥离逐跳头、两侧 keep-alive 各自管理；上游用连接池，只对幂等请求、且仅在安全时机重试。

## 一、最小代理：HexDumpProxy 模式

Netty 自带的 `io.netty.example.proxy` 示例（HexDumpProxy）是理解代理的最佳起点，结构只有两个 handler：

```java
public class FrontendHandler extends ChannelInboundHandlerAdapter {
    private final String host; private final int port;
    private Channel outbound;

    @Override
    public void channelActive(ChannelHandlerContext ctx) {
        Channel inbound = ctx.channel();
        Bootstrap b = new Bootstrap()
            .group(inbound.eventLoop())          // 关键：复用 frontend 的 EventLoop
            .channel(inbound.getClass())          // NIO / Epoll 类型必须与 EventLoop 匹配
            .handler(new BackendHandler(inbound))
            .option(ChannelOption.AUTO_READ, false);
        ChannelFuture f = b.connect(host, port);
        outbound = f.channel();
        f.addListener((ChannelFutureListener) cf -> {
            if (cf.isSuccess()) inbound.read();   // 上游连上之后才开始读客户端
            else inbound.close();
        });
    }

    @Override
    public void channelRead(ChannelHandlerContext ctx, Object msg) {
        if (!outbound.isActive()) { ReferenceCountUtil.release(msg); return; } // 不转发就自己释放
        outbound.writeAndFlush(msg).addListener((ChannelFutureListener) f -> {
            if (f.isSuccess()) ctx.channel().read();  // 写完一块再读下一块
            else f.channel().close();
        });
    }

    @Override
    public void channelInactive(ChannelHandlerContext ctx) {
        if (outbound != null) closeOnFlush(outbound);
    }

    static void closeOnFlush(Channel ch) {        // 先把已排队的数据刷出去再关
        if (ch.isActive()) ch.writeAndFlush(Unpooled.EMPTY_BUFFER).addListener(ChannelFutureListener.CLOSE);
    }
}
```

`BackendHandler` 是镜像：`channelActive` 里 `ctx.read()`，`channelRead` 里写回 inbound 并在成功后 `ctx.channel().read()`，`channelInactive` 里 `closeOnFlush(inbound)`。服务端启动时用 `.childOption(ChannelOption.AUTO_READ, false)`，让每个客户端连接在上游连好之前一个字节都不读。

这个示例的背压是**停等式**：读一块 → 写出 → 写完成回调里再读下一块。`writeAndFlush` 的 future 完成表示数据已经进入本机 socket 发送缓冲区（不是对端确认），所以只要对端读得动，回调很快；对端读不动时，发送缓冲区满、写挂起、不再触发 read，压力自然传回源头。

## 二、为什么要共享 EventLoop

`b.group(inbound.channel().eventLoop())` 这一行常被忽略，却决定了代理的性能上限：

| 维度 | backend 用独立 EventLoopGroup | backend 复用 frontend 的 EventLoop |
| --- | --- | --- |
| 转发调用 | `outbound.writeAndFlush()` 在非本线程调用，变成任务入队 + 可能唤醒 selector | 直接在当前线程执行，无入队 |
| 线程安全 | 两个 Channel 的状态被两个线程访问，配对字段要考虑可见性 | 一对 Channel 的所有事件串行在一个线程上，天然无锁 |
| 延迟 | 每个方向多一次线程切换（微秒级），高 QPS 下累积成 p99 抖动 | 无额外切换 |
| 负载均衡 | 线程数可独立调 | 负载随客户端连接分布，通常已足够均匀 |

两个前提：`channel(...)` 的类型必须匹配 EventLoop 的类型（`EpollEventLoop` 只能注册 `EpollSocketChannel`，否则注册失败），所以直接用 `inbound.getClass()`；在 EventLoop 上做的任何事都不能阻塞——包括 DNS 解析，上游地址要么提前解析好，要么用 Netty 的异步 `DnsAddressResolverGroup`。

## 三、双向背压：autoRead 联动

停等式在大文件下载时吞吐受限（每块都要等一次回调），生产代理更常用**水位线驱动的 autoRead 联动**：两侧都开着读，一旦某侧写缓冲超过高水位变成不可写，就关闭另一侧的 autoRead；恢复可写时再打开。

<figure class="fig">
<svg viewBox="0 0 760 300" class="dg" role="img" aria-label="图 1：frontend 与 backend 两个 Channel 配对，共享 EventLoop，并通过 autoRead 双向传递背压">
<text class="ts" x="380" y="22" text-anchor="middle">一侧写不动，就让另一侧停止读</text>
<rect class="b1" x="20" y="60" width="100" height="110" rx="9"/>
<text class="tb" x="70" y="105" text-anchor="middle" dominant-baseline="middle">客户端</text>
<text class="ts" x="70" y="125" text-anchor="middle" dominant-baseline="middle">（可能很慢）</text>
<rect class="bg" x="145" y="38" width="470" height="210" rx="10"/>
<text class="ts" x="380" y="54" text-anchor="middle" dominant-baseline="middle">代理进程：一对 Channel 共享同一个 EventLoop</text>
<rect class="b2" x="165" y="70" width="160" height="100" rx="9"/>
<text class="tb" x="245" y="92" text-anchor="middle" dominant-baseline="middle">frontend</text>
<text class="ts" x="245" y="112" text-anchor="middle" dominant-baseline="middle">FrontendHandler</text>
<text class="ts" x="245" y="132" text-anchor="middle" dominant-baseline="middle">读客户端 → 写上游</text>
<rect class="b3" x="435" y="70" width="160" height="100" rx="9"/>
<text class="tb" x="515" y="92" text-anchor="middle" dominant-baseline="middle">backend</text>
<text class="ts" x="515" y="112" text-anchor="middle" dominant-baseline="middle">BackendHandler</text>
<text class="ts" x="515" y="132" text-anchor="middle" dominant-baseline="middle">读上游 → 写客户端</text>
<rect class="b5" x="640" y="60" width="100" height="110" rx="9"/>
<text class="tb" x="690" y="105" text-anchor="middle" dominant-baseline="middle">上游服务</text>
<text class="ts" x="690" y="125" text-anchor="middle" dominant-baseline="middle">（可能很快）</text>
<line class="l" x1="120" y1="88" x2="165" y2="88" marker-end="url(#arr)"/>
<line class="l" x1="325" y1="88" x2="435" y2="88" marker-end="url(#arr)"/>
<text class="ts" x="380" y="80" text-anchor="middle">请求字节</text>
<line class="l" x1="595" y1="88" x2="640" y2="88" marker-end="url(#arr)"/>
<line class="l" x1="640" y1="155" x2="595" y2="155" marker-end="url(#arr)"/>
<line class="l" x1="435" y1="155" x2="325" y2="155" marker-end="url(#arr)"/>
<text class="ts" x="380" y="147" text-anchor="middle">响应字节</text>
<line class="l" x1="165" y1="155" x2="120" y2="155" marker-end="url(#arr)"/>
<rect class="b4" x="165" y="188" width="210" height="48" rx="9"/>
<text class="ts" x="270" y="204" text-anchor="middle" dominant-baseline="middle">frontend 不可写（客户端慢）</text>
<text class="ts" x="270" y="222" text-anchor="middle" dominant-baseline="middle">backend.setAutoRead(false)</text>
<rect class="b2" x="390" y="188" width="210" height="48" rx="9"/>
<text class="ts" x="495" y="204" text-anchor="middle" dominant-baseline="middle">frontend 恢复可写</text>
<text class="ts" x="495" y="222" text-anchor="middle" dominant-baseline="middle">backend.setAutoRead(true)</text>
<line class="la" x1="245" y1="170" x2="245" y2="188" marker-end="url(#arr-a)"/>
<line class="la" x1="515" y1="188" x2="515" y2="170" marker-end="url(#arr-a)"/>
<rect class="bg" x="20" y="262" width="720" height="26" rx="7"/>
<text class="ts" x="380" y="275" text-anchor="middle" dominant-baseline="middle">反方向同理：backend 不可写 → frontend 停读 · 转发后 ByteBuf 归写出方释放 · 出错 closeOnFlush 两侧</text>
</svg>
<figcaption>图 1：前后端 Channel 配对与 autoRead 双向背压，压力沿着「不可写 → 停读」传回源头</figcaption>
</figure>

```java
// 挂在 frontend 上；backend 侧对称地操作 frontend
@Override
public void channelWritabilityChanged(ChannelHandlerContext ctx) {
    // frontend 写缓冲越过高水位 → 停止从上游读；回落到低水位以下 → 恢复
    backend.config().setAutoRead(ctx.channel().isWritable());
    ctx.fireChannelWritabilityChanged();
}
```

水位线默认是 `WriteBufferWaterMark(32 * 1024, 64 * 1024)`，即 32 KB 低水位、64 KB 高水位，可通过 `ChannelOption.WRITE_BUFFER_WATER_MARK` 调整。为什么必须做：客户端 2 MB/s、上游 100 MB/s，不做背压时代理每秒为这一条连接多攒约 98 MB，1000 条这样的下载 1 秒内就能把直接内存吃光，日志里出现 `OutOfDirectMemoryError`。做了背压后，代理停读上游 → 上游的 socket 接收缓冲填满 → TCP 窗口归零 → 上游自己的写变成不可写，压力一路传回数据源头。机制细节见 [写缓冲、水位线与背压](#/perf/backpressure)。

| 背压方式 | 吞吐 | 内存上界（每连接） | 适用 |
| --- | --- | --- | --- |
| 停等式（写完再 read） | 受每块回调节奏限制 | 约 1 个读缓冲 | 简单 TCP 代理、调试工具 |
| 水位线 + autoRead 联动 | 接近线速 | 高水位 + 一轮读循环的超量 | 生产 HTTP / TCP 代理 |

## 四、释放、半关闭与错误

**ByteBuf 归属**：`channelRead` 收到的 `msg` 交给 `outbound.writeAndFlush(msg)` 之后，所有权就转给了写出方，写成功后由 Netty 在刷到 socket 后释放，写失败时 `ChannelOutboundBuffer` 也会负责释放。所以转发路径上**不要**再 release；但凡**不转发**的分支（上游未连上、请求被拦截、解析失败），必须自己 `ReferenceCountUtil.release(msg)`，否则就是 `LEAK:` 报告的高发区。

**半关闭**：客户端 `shutdownOutput()`（发 FIN）后仍可能等着读响应，典型是一些 RPC 和 `nc` 类工具。默认情况下 Netty 读到 EOF 会直接关闭 Channel；打开 `ChannelOption.ALLOW_HALF_CLOSURE` 后，改为触发 `ChannelInputShutdownEvent` 用户事件，代理应把它翻译成对上游的半关闭：

```java
@Override
public void userEventTriggered(ChannelHandlerContext ctx, Object evt) {
    if (evt instanceof ChannelInputShutdownEvent && outbound instanceof DuplexChannel) {
        ((DuplexChannel) outbound).shutdownOutput(); // 把 FIN 转发给上游，但继续收它的响应
    }
    ctx.fireUserEventTriggered(evt);
}
```

**错误**：`exceptionCaught` 里记录日志后对**两侧**都 `closeOnFlush`；上游连接失败返回 502，上游超时返回 504，代理自身过载返回 503。永远不要只关一侧——另一侧会变成永远不会被读的僵尸连接。

## 五、HTTP 感知的代理

纯字节代理不懂 HTTP，无法做路由、改头、复用上游连接。HTTP 代理的 pipeline：frontend 用 `HttpServerCodec`，backend 用 `HttpClientCodec`，**不要**加 `HttpObjectAggregator`（除非要读 body 做路由），流式转发 `HttpRequest` + 若干 `HttpContent` + `LastHttpContent`。编解码细节见 [HTTP 编解码：HttpServerCodec、聚合与分块传输](#/codec/http)。

```java
static void rewrite(HttpRequest req, Channel client, String upstreamHost) {
    HttpHeaders h = req.headers();
    for (String hop : HOP_BY_HOP) h.remove(hop);          // Connection、Keep-Alive、TE、Upgrade 等
    h.set(HttpHeaderNames.HOST, upstreamHost);
    String ip = ((InetSocketAddress) client.remoteAddress()).getAddress().getHostAddress();
    String xff = h.get("X-Forwarded-For");
    h.set("X-Forwarded-For", xff == null ? ip : xff + ", " + ip); // 追加而不是覆盖
    h.set("X-Forwarded-Proto", "https");                     // 按实际入口协议填写
    HttpUtil.setKeepAlive(req, true);                        // 上游侧始终走连接池复用
}
static final String[] HOP_BY_HOP = {"Connection", "Keep-Alive", "Proxy-Connection",
        "TE", "Upgrade", "Proxy-Authorization"};   // Transfer-Encoding 见下文，不在此删除
```

几条规则：

- **逐跳头只在一跳内有效**（RFC 9110 的 Connection 语义），转发前要剥掉，包括 `Connection` 头里点名的其他头。
- `Transfer-Encoding` 也是逐跳语义，但 Netty 的 `HttpObjectEncoder` 正是根据消息上的这个头（或 `Content-Length`）决定如何编码后续 `HttpContent`；流式转发时要么保留它让编码器重新做 chunked 编码，要么换成明确的 `Content-Length`，不能两个都删。
- **两侧 keep-alive 各自独立**：客户端侧是否保持由 `HttpUtil.isKeepAlive(clientReq)` 决定；上游侧由连接池决定。客户端要求 `Connection: close` 不代表上游连接也要关。
- **一个 HTTP/1.1 上游连接同一时刻只承载一个请求**（不用 pipelining）：从池里借出 → 发请求 → 收到响应的 `LastHttpContent` → 归还。响应没读完就归还，下一个请求会读到上一个的残留字节。
- 只有响应完整读完、且上游响应没有 `Connection: close` 时才归还，否则关闭这条上游连接。

<figure class="fig">
<svg viewBox="0 0 760 380" class="dg" role="img" aria-label="图 2：一次 HTTP 请求穿过代理的时间线，包括改写、借连接、流式转发与归还连接">
<rect class="b1" x="25" y="40" width="130" height="34" rx="8"/>
<rect class="b2" x="225" y="40" width="130" height="34" rx="8"/>
<rect class="b3" x="405" y="40" width="130" height="34" rx="8"/>
<rect class="b5" x="605" y="40" width="130" height="34" rx="8"/>
<text class="ts" x="90" y="57" text-anchor="middle" dominant-baseline="middle">客户端</text>
<text class="ts" x="290" y="57" text-anchor="middle" dominant-baseline="middle">代理 · frontend</text>
<text class="ts" x="470" y="57" text-anchor="middle" dominant-baseline="middle">代理 · backend 池</text>
<text class="ts" x="670" y="57" text-anchor="middle" dominant-baseline="middle">上游实例</text>
<line class="ld" x1="90" y1="74" x2="90" y2="335"/>
<line class="ld" x1="290" y1="74" x2="290" y2="335"/>
<line class="ld" x1="470" y1="74" x2="470" y2="335"/>
<line class="ld" x1="670" y1="74" x2="670" y2="335"/>
<line class="l" x1="90" y1="100" x2="290" y2="100" marker-end="url(#arr)"/>
<text class="ts" x="190" y="93" text-anchor="middle">① GET /api（keep-alive）</text>
<rect class="b5" x="210" y="114" width="160" height="40" rx="8"/>
<text class="ts" x="290" y="127" text-anchor="middle" dominant-baseline="middle">② 改 Host · 加 XFF</text>
<text class="ts" x="290" y="143" text-anchor="middle" dominant-baseline="middle">剥逐跳头 · 选上游</text>
<line class="l" x1="290" y1="174" x2="470" y2="174" marker-end="url(#arr)"/>
<text class="ts" x="380" y="167" text-anchor="middle">③ 借连接（同 EventLoop）</text>
<line class="l" x1="470" y1="202" x2="670" y2="202" marker-end="url(#arr)"/>
<text class="ts" x="570" y="195" text-anchor="middle">④ 转发请求头与 body</text>
<line class="l" x1="670" y1="232" x2="470" y2="232" marker-end="url(#arr)"/>
<text class="ts" x="570" y="225" text-anchor="middle">⑤ 响应头 + 分块 body</text>
<line class="l" x1="470" y1="260" x2="290" y2="260" marker-end="url(#arr)"/>
<text class="ts" x="380" y="253" text-anchor="middle">⑥ 逐块转发</text>
<line class="l" x1="290" y1="288" x2="90" y2="288" marker-end="url(#arr)"/>
<text class="ts" x="190" y="281" text-anchor="middle">⑦ 写回（先看 isWritable）</text>
<rect class="b2" x="370" y="300" width="200" height="30" rx="8"/>
<text class="ts" x="470" y="315" text-anchor="middle" dominant-baseline="middle">⑧ LastHttpContent 后归还</text>
<rect class="bg" x="20" y="346" width="720" height="26" rx="7"/>
<text class="ts" x="380" y="359" text-anchor="middle" dominant-baseline="middle">超时分段：connect 1s · 等首字节 3s · 整体 10s · 池中空闲 50s 回收（短于上游 keep-alive 超时）</text>
</svg>
<figcaption>图 2：一次请求穿过代理的时间线，连接在响应读完后才归还，超时按阶段分别设置</figcaption>
</figure>

## 六、上游连接池、超时、负载均衡与重试

**连接池**：Netty 提供 `io.netty.channel.pool` 包：`SimpleChannelPool`、`FixedChannelPool`（限制最大连接数与等待队列）、`AbstractChannelPoolMap`（按上游地址分池），通过 `ChannelPoolHandler` 的 `channelCreated / channelAcquired / channelReleased` 回调装配 pipeline。代理场景有一个特殊要求：**池要按 EventLoop 分片**，即每个 EventLoop 一组池，借出的连接才和 frontend 在同一线程。更多设计见 [客户端连接池与连接复用](#/transport/pool)。

**超时**分阶段设，不要只有一个总超时：

| 阶段 | 典型值 | 实现 |
| --- | --- | --- |
| 建连 | 1 s | `ChannelOption.CONNECT_TIMEOUT_MILLIS`（默认 30000，太长） |
| 等响应首字节 | 3 s | 发完请求后 `eventLoop().schedule(...)`，收到响应头时取消 |
| 整体请求 | 10 s | 从 ① 开始计时，超时返回 504 并关闭上游连接 |
| 池中空闲 | 50 s | `IdleStateHandler`，必须**短于**上游 keep-alive 超时（如 60 s） |

最后一行很关键：如果代理的空闲回收比上游晚，上游先关了连接，代理再拿这条连接发请求，就会得到 `Connection reset by peer` 或读到 EOF，表现为偶发 502。

**负载均衡**：轮询最简单；上游实例性能不均时用最少连接或「两次随机选择」（P2C：随机挑两个实例，选在途请求少的那个），对热点和慢实例更友好。

**重试**：只在确定安全时重试：

| 失败点 | 可否重试 |
| --- | --- |
| 建连失败 / 借连接超时 | 可以，请求还没发出 |
| 复用连接写请求时立刻发现连接已关闭 | 幂等方法可以 |
| 请求已发出，等响应超时 | 只有 GET、HEAD、PUT、DELETE、OPTIONS 等幂等方法可以 |
| 已开始向客户端回写响应 | 不可以，响应头已发出 |
| POST / PATCH 已发出 | 不可以（除非业务带幂等键） |

再加一个**重试预算**：重试请求数不超过总请求的 10%，否则上游一抖动，代理就把流量放大成 2～3 倍，形成重试风暴。

**可观测**：按上游维度暴露在途请求数、借连接等待时间、上游延迟直方图、502 / 503 / 504 计数；按 frontend 维度暴露活跃连接、不可写时长、autoRead 关闭次数；访问日志记录上游地址、各阶段耗时与重试次数，并透传 `traceparent`。见 [指标与可观测：连接、内存与 EventLoop 延迟](#/reliability/metrics)。

## 例子：2000 个慢客户端同时下载 1 GB 文件

条件：上游 1 Gbps 内网，客户端平均 2 MB/s，并发 2000 条下载。

```text
不做背压：每连接每秒积压 (125 - 2) MB ≈ 123 MB
         2000 连接 → 1 秒内需要 240 GB 缓冲 → 立即 OutOfDirectMemoryError
做 autoRead 联动：每连接上界 ≈ 高水位 64 KB + 一轮读循环超量（最坏约 1 MB，见深化）
         2000 连接 → 典型 2000 × 128 KB ≈ 256 MB，最坏 ≈ 2 GB
代理吞吐：2000 × 2 MB/s = 4 GB/s 出口，需要 40 Gbps 网卡，瓶颈在网卡而不是代理
```

如果最坏情况的 2 GB 仍然太多，就把 backend 的单轮读取上限调小（见下一节），换来更多的读事件次数、略高的 CPU。

## 深化：为什么 setAutoRead(false) 之后还会多读一些

`setAutoRead(false)` 不是「立刻停」，而是「当前这轮读完后不再注册 OP_READ」。一轮读循环里，`RecvByteBufAllocator.Handle` 会连续读多次：`NioSocketChannel` 默认每轮最多读 16 次（`maxMessagesPerRead`），`AdaptiveRecvByteBufAllocator` 的单次缓冲最大 65536 字节，所以理论上一轮最多约 16 × 64 KB = 1 MB 会在 autoRead 关闭后仍被 `fireChannelRead` 出来。实际中自适应分配器在某次没读满缓冲时就提前结束本轮，通常远小于这个值，具体行为以所用版本源码为准。

这意味着：

1. 背压的内存上界 = 高水位 + 单轮最大读取量，而不是只有高水位。
2. 对内存敏感的代理可以给 backend 设置更小的单轮读取：

```java
b.option(ChannelOption.RCVBUF_ALLOCATOR,
        new AdaptiveRecvByteBufAllocator(512, 8192, 65536).maxMessagesPerRead(4)); // 一轮最多约 256 KB
```

3. 恢复读取不要靠「等下一次自然触发」：autoRead 关着时没有任何读事件会来，必须在 `channelWritabilityChanged` 里显式 `setAutoRead(true)`（它内部会触发一次 `read()`），否则连接会**假死**——这是代理里最难查的 bug 之一，现象是请求卡住直到总超时，jstack 里 EventLoop 线程却很空闲。

## 常见坑

1. **backend 用独立 EventLoopGroup**：每次转发跨线程入队，CPU 和 p99 都变差，配对状态还要额外考虑并发。
2. **不转发的分支忘记 release**：拦截、上游未就绪、解析失败时的 `msg` 泄漏，`LEAK:` 日志里的调用栈指向 `channelRead`。
3. **只关一侧连接**：另一侧成为僵尸连接，`ss -s` 里 `estab` 数持续上涨。两侧都要 `closeOnFlush`。
4. **响应没读完就归还上游连接**：下一个请求读到上一个响应的残留字节，表现为偶发的「响应串了」。
5. **池中空闲超时长于上游 keep-alive**：偶发 `Connection reset by peer` 和 502。
6. **对 POST 自动重试**：重复下单、重复扣款。只重试幂等方法，并设重试预算。
7. **`X-Forwarded-For` 直接覆盖**：丢失前面多级代理的链路信息；同时要防客户端伪造，只信任来自已知代理网段的 XFF。

## 自测题

> [!QUESTION] HexDumpProxy 里为什么 frontend 要设置 `AUTO_READ=false`，又在 connect 成功后才 `read()`？
> 上游连接建立前，读进来的客户端数据无处可写，只能在内存里排队或丢弃。关闭 autoRead 后连接只建不读，等 backend `connect` 的 future 成功再 `inbound.read()`，保证每个读出来的 ByteBuf 都能立即转发；连接失败则直接关闭 inbound，没有任何缓冲需要清理。

> [!QUESTION] 客户端 2 MB/s、上游 100 MB/s，不做背压会怎样？做了背压后每连接内存上界是多少？
> 不做背压，代理每秒为该连接积压约 98 MB，上千连接秒级耗尽直接内存，报 `OutOfDirectMemoryError`。用 frontend 的 `channelWritabilityChanged` 联动 `backend.setAutoRead(...)` 后，上界约为高水位 64 KB 加一轮读循环超量（默认最坏约 16 × 64 KB = 1 MB），可通过调小 `maxMessagesPerRead` 收紧。

> [!QUESTION] 代理的上游连接在池中空闲 60 秒后被回收，而上游的 keep-alive 超时是 30 秒，会出现什么现象？
> 上游在 30 秒时先关闭连接，代理不知道，30～60 秒之间借出这条连接发请求就会写失败或读到 EOF，表现为偶发 502 / `Connection reset by peer`。修正：池中空闲回收时间设为上游 keep-alive 的 80% 左右（如 25 秒），并对「复用连接立即失败」的幂等请求做一次透明重试。

> [!QUESTION] 哪些失败可以由代理透明重试？
> 建连失败、借连接超时、复用连接在写请求时即发现已关闭这几类请求尚未被上游处理，可以重试；请求已发出后的超时只允许幂等方法（GET、HEAD、PUT、DELETE、OPTIONS）重试；已开始回写响应或非幂等的 POST 一律不重试。另外设置重试预算（如不超过总量 10%），防止上游抖动时流量被放大。

> [!QUESTION] backend 为什么要写 `.channel(inbound.getClass())` 而不是固定写 `NioSocketChannel.class`？
> backend 注册到 frontend 的 EventLoop 上，Channel 类型必须与 EventLoop 类型匹配：服务端用 Epoll 时 EventLoop 是 `EpollEventLoop`，只能注册 `EpollSocketChannel`，硬编码 `NioSocketChannel` 会注册失败。用 `inbound.getClass()` 让两侧自动保持一致，切换传输实现时无需改代理代码。
