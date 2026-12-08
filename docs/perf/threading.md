---
level: 进阶
tags: [EventLoop, 业务线程池, 虚拟线程, 阻塞检测]
summary: 为什么一次 50 ms 的阻塞会拖慢整条 EventLoop 上的所有连接，以及 EventExecutorGroup、独立线程池、虚拟线程三种隔离方式的取舍、回写规则与线程数估算。
---

# 业务线程池隔离：别阻塞 EventLoop

> [!ABSTRACT] 一句话版本
> - 一个 EventLoop 线程串行服务成百上千个 Channel；任何阻塞调用的耗时，会原样加到这条 loop 上**所有**连接的每个事件上。
> - 隔离有三种做法：`pipeline.addLast(EventExecutorGroup, handler)`、独立 `ThreadPoolExecutor` + 回写、JDK 21 虚拟线程；无论哪种，队列都要有界，满了要能立刻回「忙」。
> - 从业务线程回写只用 `ctx.writeAndFlush` / `channel.writeAndFlush`（线程安全，会自动投递回 EventLoop）；Handler 的可变状态只在 EventLoop 上改。

## 一、阻塞 EventLoop 到底会发生什么

Channel 注册时绑定到一个 EventLoop，终身不换。这个线程循环做三件事：`select` 等就绪事件 → 处理 IO（读、解码、调 Handler）→ 执行任务队列（含定时任务）。**它是单线程的**：某个 Handler 里一次 `jdbcTemplate.query()` 卡 50 ms，该 loop 上其他 Channel 这 50 ms 里既读不到也写不出，连 `IdleStateHandler` 的定时检查都要往后排。

用数字算一下：一个 EventLoop 负责 2 000 个连接，每个连接每秒 1 个请求，每个请求在 Handler 里同步查一次 DB（50 ms）。

```text
需要的线程时间 = 2 000 req/s × 50 ms = 100 s / s     （1 个线程每秒只有 1 s）
这条 loop 的上限 = 1 s ÷ 50 ms = 20 req/s
积压增长速度   = 2 000 − 20 = 1 980 req/s，10 s 后积压约 2 万个事件
```

现象不是「慢一点」，而是**排队无限增长**：延迟线性上涨，超时重试又加剧积压；loop 不读 socket，对端看到 TCP 零窗口；心跳 ACK 发不出去，对端开始重连。其他 EventLoop 上的连接却一切正常——所以典型症状是「**一部分用户**全部超时，CPU 却不高」。

<figure class="fig">
<svg viewBox="0 0 760 250" class="dg" role="img" aria-label="图 1：同一个 EventLoop 上两次 50 ms 阻塞，让其他连接的请求与心跳都排队约 90 ms">
<text class="ts" x="380" y="22" text-anchor="middle">EventLoop 是单线程的：任何一次阻塞，都由它负责的所有 Channel 一起买单</text>
<text class="tb" x="20" y="62" dominant-baseline="middle">EventLoop-1</text>
<rect class="b2" x="120" y="47" width="30" height="30" rx="5"/>
<text class="ts" x="135" y="62" text-anchor="middle" dominant-baseline="middle">解码</text>
<rect class="b2" x="150" y="47" width="30" height="30" rx="5"/>
<text class="ts" x="165" y="62" text-anchor="middle" dominant-baseline="middle">编码</text>
<rect class="b4" x="180" y="47" width="150" height="30" rx="5"/>
<text class="ts" x="255" y="62" text-anchor="middle" dominant-baseline="middle">ch-7 同步查 DB 50 ms</text>
<rect class="b4" x="330" y="47" width="150" height="30" rx="5"/>
<text class="ts" x="405" y="62" text-anchor="middle" dominant-baseline="middle">ch-9 同步查 DB 50 ms</text>
<rect class="b2" x="480" y="47" width="240" height="30" rx="5"/>
<text class="ts" x="600" y="62" text-anchor="middle" dominant-baseline="middle">积压任务集中执行（延迟已经发生）</text>
<text class="ts" x="20" y="105" dominant-baseline="middle">ch-1 业务请求</text>
<circle class="b3" cx="195" cy="105" r="5"/>
<rect class="bg" x="200" y="94" width="280" height="22" rx="5"/>
<text class="ts" x="340" y="105" text-anchor="middle" dominant-baseline="middle">排队等待约 95 ms</text>
<rect class="b2" x="480" y="94" width="36" height="22" rx="5"/>
<text class="ts" x="498" y="105" text-anchor="middle" dominant-baseline="middle">处理</text>
<text class="ts" x="20" y="145" dominant-baseline="middle">ch-2 心跳 Ping</text>
<circle class="b3" cx="210" cy="145" r="5"/>
<rect class="bg" x="215" y="134" width="265" height="22" rx="5"/>
<text class="ts" x="347" y="145" text-anchor="middle" dominant-baseline="middle">等待约 90 ms，对端可能判定超时</text>
<rect class="b2" x="480" y="134" width="36" height="22" rx="5"/>
<text class="ts" x="498" y="145" text-anchor="middle" dominant-baseline="middle">ACK</text>
<text class="tb" x="20" y="187" dominant-baseline="middle">EventLoop-2</text>
<rect class="b1" x="120" y="174" width="600" height="26" rx="5"/>
<text class="ts" x="420" y="187" text-anchor="middle" dominant-baseline="middle">其他 EventLoop 不受影响：每个任务都在 1 ms 内完成</text>
<line class="l" x1="120" y1="218" x2="720" y2="218"/>
<line class="l" x1="120" y1="214" x2="120" y2="222"/>
<line class="l" x1="270" y1="214" x2="270" y2="222"/>
<line class="l" x1="420" y1="214" x2="420" y2="222"/>
<line class="l" x1="570" y1="214" x2="570" y2="222"/>
<line class="l" x1="720" y1="214" x2="720" y2="222"/>
<text class="ts" x="120" y="236" text-anchor="middle">0 ms</text>
<text class="ts" x="270" y="236" text-anchor="middle">50 ms</text>
<text class="ts" x="420" y="236" text-anchor="middle">100 ms</text>
<text class="ts" x="570" y="236" text-anchor="middle">150 ms</text>
<text class="ts" x="720" y="236" text-anchor="middle">200 ms</text>
</svg>
<figcaption>图 1：阻塞的时间线——两次 50 ms 的同步查询，让同一 loop 上其他连接的请求和心跳都排队约 90 ms，而隔壁 loop 毫无感觉</figcaption>
</figure>

常见的「隐形阻塞」远不止 JDBC：

| 调用 | 典型耗时 | 替代方案 |
| --- | --- | --- |
| JDBC / 同步 HTTP 客户端 / 同步 Redis | 1～100 ms，抖动时秒级 | 业务线程池，或换异步客户端 |
| `InetAddress.getByName` 等 DNS 解析 | 1 ms～5 s（超时） | Netty `DnsNameResolver` 或提前解析 |
| 同步日志写盘（磁盘慢、日志洪峰） | 偶发 10～500 ms | 异步 Appender，且队列满时丢弃 |
| 大 JSON 序列化、bcrypt、压缩 | CPU 型，1～50 ms | 移到业务线程池，限制并发 |

## 二、方案一：`addLast(EventExecutorGroup, handler)`

最省事的隔离是在添加 Handler 时指定一个 `EventExecutorGroup`，这个 Handler 的所有回调就不再跑在 IO 线程上：

```java
static final EventExecutorGroup BIZ = new DefaultEventExecutorGroup(32);

@Override
protected void initChannel(SocketChannel ch) {
    ChannelPipeline p = ch.pipeline();
    p.addLast(new LengthFieldBasedFrameDecoder(1 << 20, 0, 4, 0, 4));  // IO 线程
    p.addLast(new RequestDecoder());                                    // IO 线程
    p.addLast(new ResponseEncoder());                                   // IO 线程
    p.addLast(BIZ, "biz", new BizHandler());   // 回调全部在 BIZ 的某个线程执行
}
```

机制要点：

- 每个 `ChannelHandlerContext` 从 group 里选一个 `EventExecutor` 并**固定下来**（`ChannelOption.SINGLE_EVENTEXECUTOR_PER_GROUP` 默认 true），所以**同一连接的事件严格按序**，Handler 内不用加锁。
- 代价是「粘性」：32 个线程分给 2 万个连接，每个线程背 600 多个。一个请求在 BIZ 线程卡 2 s，同线程的 600 个连接一起排队——爆炸半径缩小了，但没有消除。
- 任务队列默认几乎无界（`io.netty.eventexecutor.maxPendingTasks`，默认 `Integer.MAX_VALUE`）。构造器可以限长，但 pipeline 内被拒绝时消息如何释放以所用版本源码为准——**不要拿它做过载保护**。
- 另有 `UnorderedThreadPoolEventExecutor`（不保序）和 `NonStickyEventExecutorGroup`（保序但不粘线程），场景较窄。

适用于阻塞调用少、耗时稳定、强依赖「同连接有序」的老协议。

## 三、方案二：独立线程池 + 回写 EventLoop

更常用、更可控的做法：IO 线程只做解码与分发，把**已经解码成 POJO 的请求**交给一个有界的 `ThreadPoolExecutor`，结果再写回。

<figure class="fig">
<svg viewBox="0 0 760 300" class="dg" role="img" aria-label="图 2：IO 线程解码后把 POJO 投递到有界队列，业务线程执行阻塞调用后通过 ctx.writeAndFlush 回到 EventLoop">
<text class="ts" x="380" y="22" text-anchor="middle">IO 线程只做编解码与分发，阻塞调用交给业务线程池，结果再回到 EventLoop 写出</text>
<rect class="bg" x="20" y="38" width="250" height="212" rx="10"/>
<text class="tb" x="145" y="56" text-anchor="middle" dominant-baseline="middle">EventLoop（IO 线程）</text>
<rect class="b1" x="40" y="72" width="210" height="38" rx="8"/>
<text class="ts" x="145" y="91" text-anchor="middle" dominant-baseline="middle">read + 解码（ByteBuf → POJO）</text>
<rect class="b1" x="40" y="124" width="210" height="38" rx="8"/>
<text class="ts" x="145" y="143" text-anchor="middle" dominant-baseline="middle">分发 Handler：校验、限流、投递</text>
<rect class="b2" x="40" y="195" width="210" height="38" rx="8"/>
<text class="ts" x="145" y="214" text-anchor="middle" dominant-baseline="middle">编码 → write → flush</text>
<line class="l" x1="145" y1="110" x2="145" y2="124" marker-end="url(#arr)"/>
<rect class="b4" x="310" y="50" width="140" height="40" rx="8"/>
<text class="ts" x="380" y="70" text-anchor="middle" dominant-baseline="middle">满 → 立即回 BUSY</text>
<rect class="b3" x="310" y="110" width="140" height="60" rx="8"/>
<text class="tb" x="380" y="130" text-anchor="middle" dominant-baseline="middle">有界队列</text>
<text class="ts" x="380" y="151" text-anchor="middle" dominant-baseline="middle">容量 200，满则拒绝</text>
<line class="l" x1="250" y1="143" x2="310" y2="140" marker-end="url(#arr)"/>
<text class="ts" x="280" y="128" text-anchor="middle">submit</text>
<line class="ld" x1="380" y1="110" x2="380" y2="90" marker-end="url(#arr)"/>
<rect class="bg" x="490" y="38" width="250" height="212" rx="10"/>
<text class="tb" x="615" y="56" text-anchor="middle" dominant-baseline="middle">业务线程池（64 线程）</text>
<rect class="b5" x="510" y="72" width="210" height="34" rx="8"/>
<text class="ts" x="615" y="89" text-anchor="middle" dominant-baseline="middle">biz-1：查 DB 20 ms</text>
<rect class="b5" x="510" y="114" width="210" height="34" rx="8"/>
<text class="ts" x="615" y="131" text-anchor="middle" dominant-baseline="middle">biz-2：调下游 RPC</text>
<rect class="b5" x="510" y="156" width="210" height="34" rx="8"/>
<text class="ts" x="615" y="173" text-anchor="middle" dominant-baseline="middle">biz-N：可以放心阻塞</text>
<line class="l" x1="450" y1="130" x2="510" y2="89" marker-end="url(#arr)"/>
<line class="l" x1="450" y1="140" x2="510" y2="131" marker-end="url(#arr)"/>
<line class="l" x1="450" y1="150" x2="510" y2="173" marker-end="url(#arr)"/>
<line class="la" x1="615" y1="190" x2="615" y2="214"/>
<line class="la" x1="615" y1="214" x2="250" y2="214" marker-end="url(#arr-a)"/>
<text class="ts" x="400" y="230" text-anchor="middle">回写 ctx.writeAndFlush(resp)</text>
<rect class="bg" x="20" y="262" width="720" height="28" rx="7"/>
<text class="ts" x="380" y="276" text-anchor="middle" dominant-baseline="middle">IO 线程不碰阻塞调用 · 队列有界、满了就拒 · 回写由 Netty 自动切回 EventLoop</text>
</svg>
<figcaption>图 2：IO 线程与业务线程池的交接——投递的是 POJO 而不是 ByteBuf，回写由 Netty 自动封装成任务交回 EventLoop</figcaption>
</figure>

```java
@ChannelHandler.Sharable                       // 无连接级状态，可共享
public final class BizDispatcher extends SimpleChannelInboundHandler<Request> {
    private final ThreadPoolExecutor pool;     // 全局共享，绝不能每个连接 new 一个
    private final BizService service;

    public BizDispatcher(ThreadPoolExecutor pool, BizService service) {
        this.pool = pool;
        this.service = service;
    }

    @Override
    protected void channelRead0(ChannelHandlerContext ctx, Request req) {
        // req 是 POJO，不持有 ByteBuf；原始消息由 SimpleChannelInboundHandler 负责释放
        try {
            pool.execute(() -> {
                Response resp = service.handle(req);   // 阻塞调用发生在业务线程
                ctx.writeAndFlush(resp);               // 线程安全：内部投递回 EventLoop
            });
        } catch (RejectedExecutionException e) {
            ctx.writeAndFlush(Response.busy(req.id())); // 过载：立刻回 BUSY，不排队
        }
    }
}

// 线程池：固定大小、有界队列、拒绝即抛
ThreadPoolExecutor pool = new ThreadPoolExecutor(64, 64, 0L, TimeUnit.MILLISECONDS,
        new ArrayBlockingQueue<>(200), new DefaultThreadFactory("biz"),
        new ThreadPoolExecutor.AbortPolicy());
```

跨线程时哪些能直接调、哪些不能：

| 在业务线程里做的事 | 能否直接调用 | 说明 |
| --- | --- | --- |
| `ctx.writeAndFlush` / `channel.writeAndFlush` / `close()` | 可以 | 内部判断 `inEventLoop()`，不在则封装成任务提交给该 Channel 的 EventLoop |
| 读写 Handler 字段（待响应 Map、序号、状态机） | 不可以 | 用 `ctx.executor().execute(...)` 切回 IO 线程再改 |
| 访问 `channelRead` 收到的 `ByteBuf` | 不建议 | 跨线程要 `retain()` 并在业务侧 `release()`，归属极易出错；先解码成 POJO |
| `ChannelFuture` 的 listener | 回调在 EventLoop 上执行 | listener 里同样不能阻塞 |

另外，`ctx.writeAndFlush` 只经过当前 Handler 靠 head 一侧的出站 Handler，编码器要在它前面；每次跨线程写都会创建一个任务并可能唤醒 selector，一次要写多条时用 `ctx.executor().execute(() -> { ctx.write(a); ctx.write(b); ctx.flush(); })` 合并投递。

## 四、方案三：虚拟线程（JDK 21）

虚拟线程让「每个请求一个线程」重新变得便宜，非常适合包装阻塞的 JDBC / HTTP 调用。但它**只能替代业务线程池，不能替代 EventLoop**——不要把虚拟线程的 `ThreadFactory` 传给 `NioEventLoopGroup`。

```java
ExecutorService vexec = Executors.newVirtualThreadPerTaskExecutor();
Semaphore dbPermits = new Semaphore(64);        // 与 DB 连接池大小一致

@Override
protected void channelRead0(ChannelHandlerContext ctx, Request req) {
    if (!dbPermits.tryAcquire()) {               // 在 IO 线程上非阻塞地判断容量
        ctx.writeAndFlush(Response.busy(req.id()));
        return;
    }
    vexec.execute(() -> {
        try {
            ctx.writeAndFlush(service.handle(req));
        } finally {
            dbPermits.release();
        }
    });
}
```

要知道的坑：

1. **虚拟线程不是限流器。** 去掉 `Semaphore`，1 万个并发请求就是 1 万个虚拟线程同时等 HikariCP，最终集体 `connectionTimeout`。
2. **Pinning（钉住载体线程）。** JDK 21～23 中在 `synchronized` 块内或 native 帧里阻塞，虚拟线程无法卸载，占住载体线程（默认≈CPU 核数）；8 核机器 8 个被钉住的调用就能让所有虚拟线程停摆。用 `-Djdk.tracePinnedThreads=full` 或 JFR 事件 `jdk.VirtualThreadPinned` 排查；JDK 24 的 JEP 491 解决了 `synchronized` 钉住。驱动内部是否用 `synchronized` 以驱动版本为准。
3. **ThreadLocal 缓存失效。** 「每任务一个线程」下 ThreadLocal 缓存每次重建，`PooledByteBufAllocator` 的线程缓存也一样——让 ByteBuf 分配与编码留在 EventLoop 上，业务线程只产出 POJO。

| 维度 | `addLast(group, h)` | 独立线程池 | 虚拟线程 |
| --- | --- | --- | --- |
| 同连接顺序 | 天然保证 | 不保证（按完成顺序回写） | 不保证 |
| 阻塞影响面 | 同一 executor 上的所有连接 | 只占一个线程 | 几乎无（钉住时除外） |
| 队列 / 容量控制 | 默认无界，难做拒绝 | `ArrayBlockingQueue` + 拒绝策略 | 必须自己加 `Semaphore` |
| 线程成本 | 固定 N 个平台线程 | 固定 N 个平台线程 | 每请求一个，极低 |
| 推荐场景 | 老协议、强顺序 | 通用首选 | JDK 21+、大量 IO 等待型调用 |

## 五、有界队列、拒绝策略与上下文传递

**队列长度按「可接受的排队时间」反推。** 64 线程、每请求 20 ms，吞吐上限 64 ÷ 0.02 = 3 200 req/s；留 60 ms 排队预算，队列 ≈ 3 200 × 0.06 ≈ 200。设成 10 000 则最坏排队约 3.1 s，客户端早已超时，服务端还在处理没人要的请求。

拒绝策略：`AbortPolicy` + 捕获异常回 BUSY / 503 是**推荐**做法；`CallerRunsPolicy` **禁止**（调用者就是 EventLoop，过载时阻塞调用回到 IO 线程）；`DiscardPolicy` 让请求静默消失，客户端只能等超时。出队时再查一次截止时间，过期请求直接丢弃。

**ThreadLocal 上下文不会自动跨线程。** MDC、trace 在 IO 线程设置，到业务线程就没了；EventLoop 同时服务很多 Channel，MDC 不清理还会「串号」。投递时包一层：

```java
static Runnable withMdc(Runnable task) {
    Map<String, String> captured = MDC.getCopyOfContextMap();   // 在 IO 线程上捕获
    return () -> {
        Map<String, String> previous = MDC.getCopyOfContextMap();
        if (captured != null) MDC.setContextMap(captured); else MDC.clear();
        try {
            task.run();
        } finally {                                              // 线程池线程会被复用
            if (previous != null) MDC.setContextMap(previous); else MDC.clear();
        }
    };
}
```

连接级的上下文（用户、租户、认证结果）更适合放在 `Channel.attr(AttributeKey)` 里，它跟着 Channel 走，与线程无关。

## 六、怎么发现有人阻塞了 EventLoop

1. **Netty 自带的死锁检查。** 在 EventLoop 上对**绑定到同一 loop** 的 `DefaultPromise` 调 `sync()` / `await()` 会抛 `BlockingOperationException`；等待属于**其他** loop 的 future 则不报错，只会静默阻塞。
2. **BlockHound。** `BlockHound.install()` 在「非阻塞线程」里拦截 `Thread.sleep`、socket 读写等调用并抛 `BlockingOperationError`；Netty 自带 BlockHound 集成，把 EventLoop 线程标为非阻塞线程（规则以所用版本源码为准）。适合集成测试 / 预发，生产不建议常开。
3. **EventLoop 延迟探针。** 外部线程每 100 ms 向每个 loop `execute()` 一个空任务，记录它多久后被执行：健康时 &lt; 1 ms，50 ms 以上说明有人阻塞或 CPU 饱和。配合 `pendingTasks()` 看，详见 [指标与可观测：连接、内存与 EventLoop 延迟](#/reliability/metrics)。
4. **jstack。** EventLoop 线程默认名形如 `nioEventLoopGroup-3-6`。空闲时栈顶在 `EPoll.wait` / `select`；被阻塞时是 `socketRead0`、`HikariPool.getConnection`、`LockSupport.park`。间隔 2 s 连拍 3 次，同一个 loop 三次都停在业务代码里即可定位。

## 例子：2 万长连接的网关怎么算线程数

条件：8 核机器，`workerGroup` 16 个 EventLoop，2 万长连接（每 loop 约 1 250 个），峰值 2 000 req/s；每个请求 IO 线程上的 CPU 约 0.15 ms（解码 + 编码），DB 查询平均 20 ms。

1. **如果 DB 放在 EventLoop 上：** 每个 loop 125 req/s × 20 ms = 2.5 s / s &gt; 1 s，必然积压；整体容量只有 16 × (1 ÷ 0.02) = 800 req/s。
2. **隔离后 EventLoop 的负载：** 2 000 × 0.15 ms = 0.3 s / s，平摊到 16 个 loop，每个约 1.9%，非常健康。
3. **业务线程数（Little 定律）：** 平均并发 = 2 000 × 0.02 = 40。给 1.5 倍余量应对抖动，取 64 线程；DB 连接池 `maximumPoolSize` 也设 64——线程比连接多只会在连接池上排队，比连接少则连接用不满。
4. **队列：** 留 60 ms 排队预算，3 200 × 0.06 ≈ 200，`ArrayBlockingQueue(200)`。
5. **下游变慢时：** DB 平均延迟涨到 60 ms，容量降为 64 ÷ 0.06 ≈ 1 067 req/s。队列在 200 ÷ (2 000 − 1 067) ≈ 0.21 s 内填满，之后每秒约 933 个请求立刻收到 BUSY；成功请求的延迟被限制在 60 ms + 200 ÷ 1 067 ≈ 247 ms，而不是无限上涨。客户端收到 BUSY 后退避重试，系统在 DB 恢复后自动回到正常。

> [!TIP] CPU 型任务另算
> 重 CPU 的业务（压缩、加解密、复杂计算）线程数取「CPU 核数 − EventLoop 实际占用核数」左右，多开线程只会增加切换。IO 等待型才按 Little 定律放大。

## 深化：隔离之后，同一连接内的顺序怎么保证

交给线程池后，同一连接上先到的慢请求 A 与后到的快请求 B，响应顺序会变成 B、A。带请求 ID 的多路复用协议（自研 RPC、HTTP/2）按 ID 匹配，乱序无所谓，这是首选设计。严格按序的协议（HTTP/1.1 pipelining、部分老协议）有三种办法：

1. 用 `addLast(EventExecutorGroup, handler)`，靠 executor 粘性保序；
2. 一次只处理一个请求：收到后 `setAutoRead(false)`，响应写完再恢复。一次 read 可能已解出多个帧、连续触发多次 `channelRead`，要配合 `FlowControlHandler`（`io.netty.handler.flow`）暂存多余消息，每次 `read()` 只放行一条；
3. 给请求编号，结果回到 EventLoop 后进重排缓冲区，序号连续的部分才写出。

```java
// 办法 2 的骨架：处理期间暂停读取，天然形成单连接背压
ctx.channel().config().setAutoRead(false);
pool.execute(() -> {
    Response r = service.handle(req);
    ctx.writeAndFlush(r).addListener(f -> ctx.channel().config().setAutoRead(true));
});
```

还要注意 IO 线程上直接写的消息（如心跳 ACK）会「插队」到业务响应前面：它立即执行，而业务线程的写要先进任务队列。要求严格顺序时，心跳也要走同一个排序点。

## 常见坑

1. **在 EventLoop 上同步等待。** 典型的错误与正确写法：

```java
// 错误：IO 线程同步等下游，下游慢 1 s，这个 loop 上 1 000 多个连接全部卡 1 s
Response r = rpcClient.call(req).sync().getNow();
ctx.writeAndFlush(r);

// 正确：注册回调；listener 在 future 所属的 EventLoop 上执行，同样不能阻塞
rpcClient.call(req).addListener((Future<Response> f) ->
        ctx.writeAndFlush(f.isSuccess() ? f.getNow() : Response.error(req.id(), f.cause())));
```

2. **每个连接 new 一个线程池。** 分发 Handler 每连接一个实例、里面 `new ThreadPoolExecutor`，2 万连接就是 2 万个线程池。
3. **把 ByteBuf 丢给业务线程。** 没 `retain()` 会读到已释放内存（`IllegalReferenceCountException`）；`retain()` 了忘记 `release()` 就是泄漏。
4. **用 `DefaultEventExecutorGroup`「加速」微秒级 Handler。** 只多了一次线程切换与入队，延迟反而上升。
5. **MDC 只 put 不 remove。** 线程被复用，日志里出现别的连接的 traceId。

## 自测题

> [!QUESTION] 一个 EventLoop 负责 2 000 个连接，每连接每秒 1 个请求，Handler 里同步调用耗时 50 ms，会发生什么？
> 需要 2 000 × 50 ms = 100 s / s 的线程时间，而 loop 只有 1 s / s，上限约 20 req/s；积压以约 1 980 个 / s 的速度增长，延迟线性上涨，心跳 ACK 被延迟，对端开始超时重连。同进程其他 loop 上的连接不受影响，表现为「部分用户全部超时、CPU 不高」。

> [!QUESTION] `pipeline.addLast(group, handler)` 为什么能保证同一连接内有序？它的主要缺点是什么？
> 每个 context 从 group 中选定一个 EventExecutor 并固定（`SINGLE_EVENTEXECUTOR_PER_GROUP` 默认 true），同一 Channel 的回调都在这一个线程上串行执行。缺点是粘性带来的队头阻塞：一个慢请求会拖住同一 executor 上的所有连接；且任务队列默认几乎无界，难以做拒绝。

> [!QUESTION] 业务线程里能直接调用 `ctx.writeAndFlush(resp)` 吗？能直接修改 Handler 里的 `pendingRequests` 字段吗？
> 写可以：Netty 发现当前线程不是该 Channel 的 EventLoop，会把写封装成任务投递回去执行，线程安全。改字段不行：Handler 状态默认只被 IO 线程访问，没有同步；要用 `ctx.executor().execute(...)` 切回 EventLoop 再改。

> [!QUESTION] 线程池 64 线程、请求耗时 20 ms，队列设 10 000 有什么问题？应该设多少？
> 吞吐上限 64 ÷ 0.02 = 3 200 req/s，满队列的排队时间 ≈ 10 000 ÷ 3 200 ≈ 3.1 s，远超客户端超时，服务端在处理没人要的请求。按排队预算反推：若允许 60 ms 排队，队列约 3 200 × 0.06 ≈ 200。

> [!QUESTION] 用虚拟线程包装 JDBC 调用，还需要限制并发吗？还有什么坑？
> 需要。虚拟线程不提供容量控制，必须用 `Semaphore` 等按 DB 连接池大小限流，否则大量请求同时等连接池而集体超时。另外 JDK 21～23 在 `synchronized` 内阻塞会钉住载体线程（JEP 491 在 JDK 24 解决），可用 `jdk.VirtualThreadPinned` JFR 事件排查；EventLoop 本身仍应使用平台线程。
