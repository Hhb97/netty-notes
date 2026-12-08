---
level: 进阶
tags: [可观测, 指标, Micrometer, Prometheus, EventLoop 延迟, 直接内存]
summary: Netty 服务该埋哪些指标：连接、流量、可写性、池化内存、泄漏、EventLoop 调度延迟与 Handler 耗时，以及线程归属、导出与告警阈值。
---

# 指标与可观测：连接、内存与 EventLoop 延迟

> [!ABSTRACT] 一句话版本
> - 至少看六层：连接数、流量、写缓冲 / 可写性、直接内存、EventLoop 调度延迟、Handler 耗时；**调度延迟**最能提前暴露「IO 线程被阻塞」。
> - 指标由多个 EventLoop 线程并发写、由抓取线程读：写侧用 `LongAdder` / `AtomicLong` / `Timer` 这类无锁结构，Gauge 函数**绝不能**同步回调 EventLoop。
> - 标签要低基数（loop 编号、结果），不按远端 IP / channelId 打；`LoggingHandler` 只做临时诊断。

## 一、为什么通用 JVM 指标不够

Netty 最典型的几类故障，在堆、GC、CPU 上几乎没有信号：

| 故障 | JVM 指标 | Netty 指标 |
| --- | --- | --- |
| Handler 在 IO 线程上同步查库 | CPU 不高、堆正常 | 某个 loop 调度延迟 p99 从 0.3 ms 跳到 120 ms，`pendingTasks` 上千 |
| 慢消费者，业务无视 `isWritable()` | 堆正常（数据在直接内存） | 不可写 Channel 数上升，直接内存单调上涨 |
| ByteBuf 泄漏 | 最后 `OutOfDirectMemoryError` | 直接内存只涨不跌，日志出现 `LEAK:` |
| 关闭路径遗漏 | fd 缓慢增长 | 活跃连接数不随低峰回落 |

直接内存、单个 EventLoop 的排队、单个 Channel 的写缓冲，不埋点就是盲区。下面由外到内逐层讲。

## 二、连接、流量与可写性：一个 @Sharable 计数 Handler

这些计数可以放进同一个 `@Sharable` 的 `ChannelDuplexHandler`。它被所有连接共享、被所有 EventLoop 线程并发调用：

- **只增的计数**（新建连接、字节数、翻转次数）用 `LongAdder`：各线程累加自己的 cell，读时 `sum()`，每秒百万次累加也几乎无竞争。
- **要增减、要读当前值的**（活跃连接）用 `AtomicLong`，每秒几千次建连 / 断连，CAS 竞争可忽略。

```java
@ChannelHandler.Sharable
public final class NettyMetricsHandler extends ChannelDuplexHandler {
    final AtomicLong active = new AtomicLong();        // 当前值 → Gauge
    final LongAdder accepted = new LongAdder();        // 只增 → Counter
    final LongAdder bytesIn = new LongAdder();
    final LongAdder bytesOut = new LongAdder();
    final LongAdder unwritable = new LongAdder();      // 变为不可写的次数

    @Override public void channelActive(ChannelHandlerContext ctx) {
        active.incrementAndGet(); accepted.increment();
        ctx.fireChannelActive();
    }
    @Override public void channelInactive(ChannelHandlerContext ctx) {
        active.decrementAndGet();
        ctx.fireChannelInactive();
    }
    @Override public void channelRead(ChannelHandlerContext ctx, Object msg) {
        if (msg instanceof ByteBuf) bytesIn.add(((ByteBuf) msg).readableBytes()); // 先计数再传：下游可能 release
        ctx.fireChannelRead(msg);
    }
    @Override public void write(ChannelHandlerContext ctx, Object msg, ChannelPromise p) {
        if (msg instanceof ByteBuf) bytesOut.add(((ByteBuf) msg).readableBytes()); // 交给 Netty 的，不是已发出的
        ctx.write(msg, p);
    }
    @Override public void channelWritabilityChanged(ChannelHandlerContext ctx) {
        if (!ctx.channel().isWritable()) unwritable.increment();
        ctx.fireChannelWritabilityChanged();
    }
}
```

位置细节：

1. **`addFirst` 放最前面**才能看到原始 `ByteBuf`。在 `SslHandler` 之前统计的是线上密文字节，之后是明文，指标描述里写清楚。
2. **消息数 / 秒**要在解码器之后统计，通常在业务 Handler 入口 `increment()`。
3. 被连接限流器拒绝的连接可能「只有 inactive 没有 active」，计数 Handler 若在限流器之后，`active` 会减成负数；放到限流器前面，或像 [流量整形、限流与过载保护](#/reliability/traffic) 那样用 attribute 标记「计过数」。
4. 只要字节吞吐的话，限额为 0 的 `GlobalTrafficShapingHandler` 就是纯计数器，`trafficCounter().cumulativeReadBytes()` 可直接用。

**当前有多少 Channel 不可写**不必在翻转时维护，抓取时遍历一个 `ChannelGroup`（`new DefaultChannelGroup(GlobalEventExecutor.INSTANCE)`，关闭自动移除）数 `!ch.isWritable()` 即可。`isWritable()` 和 `bytesBeforeUnwritable()` 读的是 outbound buffer 的 volatile 状态，跨线程读安全，结果是「近似当前」；后者不可写时为 0，「高水位 − bytesBeforeUnwritable」可近似单连接待写字节。精确的 `totalPendingWriteBytes()` 在 `ch.unsafe().outboundBuffer()` 上，属内部接口、关闭后为 null，以所用 Netty 版本为准。4 万连接遍历一次是毫秒级，15 s 一次没问题。水位线怎么设见 [写缓冲、水位线与背压](#/perf/backpressure)。

## 三、内存：池化分配器、直接内存总量与泄漏

内存池结构与泄漏级别的原理见 [内存池、泄漏检测与直接内存](#/perf/memory)，这里只讲导出哪几个数：

| 指标 | 来源 | 注意 |
| --- | --- | --- |
| 池化 direct / heap 占用 | `PooledByteBufAllocator.DEFAULT.metric().usedDirectMemory()` / `usedHeapMemory()` | 分配器持有的 Chunk 总量，**不是**业务在用的字节 |
| Arena 数、Chunk 大小 | `metric().numDirectArenas()`、`metric().chunkSize()` | 估算基线用 |
| Netty 跟踪的直接内存 | `PlatformDependent.usedDirectMemory()` | 仅 no-cleaner 模式有效，否则返回 -1 |
| JDK 直接内存 | `BufferPoolMXBean`（name = `direct`） | 不含 Netty no-cleaner 分配 |

两个易读错的点：

- **基线不是泄漏。** 较新 4.1 默认 `pageSize` 8 KiB、`maxOrder` 9，Chunk = 8 KiB × 2⁹ = 4 MiB（早期 `maxOrder` 11，16 MiB；以所用 Netty 版本为准）。8 核默认 16 个 direct Arena，各分配过一次就至少 16 × 4 MiB = 64 MiB。判断泄漏看**低峰能否回落**。
- **两个总量要搭配看。** `PlatformDependent.usedDirectMemory()` 为 -1 时看 `BufferPoolMXBean`；反之 MXBean 会严重低估。阈值按实际生效的上限算（`-Dio.netty.maxDirectMemory` 或 `-XX:MaxDirectMemorySize`）。

**泄漏**用 `-Dio.netty.leakDetection.level=simple|advanced|paranoid` 控制：默认 `SIMPLE` 约 1/128 采样、无访问轨迹；`ADVANCED` 同样采样但附最近访问点；`PARANOID` 每个 buffer 都跟踪，只用于测试。变成指标最省事的是**日志告警**：对 logger `io.netty.util.ResourceLeakDetector` 中含 `LEAK:` 的 ERROR 日志计数，大于 0 就开工单。代码内计数可通过 `ResourceLeakDetectorFactory` 换自定义 detector，或用较新 4.1 的泄漏监听接口，签名以所用 Netty 版本为准。

> [!NOTE] 泄漏报告是滞后的
> 要等泄漏对象被 GC、之后又有分配触发检查才报告。堆大、GC 少的服务可能几小时后才见第一条 `LEAK:`，所以直接内存曲线是第一道防线。

## 四、EventLoop 健康：pendingTasks 与调度延迟

一个 loop 挂着几千个连接，任何一次阻塞都让它们的读写、心跳、定时任务一起排队（原理与隔离见 [业务线程池隔离：别阻塞 EventLoop](#/perf/threading)）。两个指标：

**1. 待处理任务数** `SingleThreadEventExecutor.pendingTasks()`。`EventLoopGroup` 可直接迭代出每个 `EventExecutor`，NIO / Epoll 的 loop 都是它的子类。Javadoc 提醒该调用可能有开销，只在抓取时调用。

**2. 调度延迟**：任务从提交到开始执行的时间。`pendingTasks` 说队列多长，调度延迟说**每个任务等多久**，后者才是用户感知的延迟。测法：独立线程每秒向每个 loop 提交一个探针（图 1）。

```java
public void start(EventLoopGroup group, MeterRegistry reg, ScheduledExecutorService ticker) {
    int i = 0;
    for (EventExecutor loop : group) {
        String id = String.valueOf(i++);
        Timer delay = Timer.builder("netty.eventloop.schedule.delay")
                .tag("loop", id).publishPercentileHistogram().register(reg);
        AtomicLong lastRun = new AtomicLong(System.nanoTime());
        Gauge.builder("netty.eventloop.probe.stale", lastRun,
                t -> (System.nanoTime() - t.get()) / 1e9)          // 多久没跑过探针（秒）
             .tag("loop", id).strongReference(true).register(reg);
        ticker.scheduleAtFixedRate(() -> {
            long t0 = System.nanoTime();
            try {
                loop.execute(() -> {                               // 和业务任务一起排队
                    long now = System.nanoTime();
                    delay.record(now - t0, TimeUnit.NANOSECONDS);
                    lastRun.set(now);
                });
            } catch (RejectedExecutionException closing) {
                // loop 正在关闭；吞掉，否则周期任务会被终止
            }
        }, 1, 1, TimeUnit.SECONDS);
    }
}
```

`Gauge.builder` 默认对被观测对象持**弱引用**，对象只被 Gauge 引用时 GC 后指标静默变 NaN，所以这里显式 `strongReference(true)`。

<figure class="fig">
<svg viewBox="0 0 760 260" class="dg" role="img" aria-label="图 1：探针在 20 ms 提交，EventLoop 被同步查库阻塞到 150 ms，探针记录的调度延迟为 130 ms；彻底卡死时没有样本，只能看停更秒数">
<text class="ts" x="380" y="22" text-anchor="middle">调度延迟 = 探针开始执行时刻 − 提交时刻；它测的是「下一个任务要等多久」</text>
<text class="tb" x="20" y="58" dominant-baseline="middle">探针线程</text>
<circle class="b3" cx="180" cy="58" r="6"/>
<text class="ts" x="194" y="58" dominant-baseline="middle">t0 = 20 ms：loop.execute(probe)</text>
<text class="tb" x="20" y="104" dominant-baseline="middle">EventLoop-3</text>
<rect class="b2" x="120" y="89" width="90" height="30" rx="5"/>
<text class="ts" x="165" y="104" text-anchor="middle" dominant-baseline="middle">IO + 任务</text>
<rect class="b4" x="210" y="89" width="360" height="30" rx="5"/>
<text class="ts" x="390" y="104" text-anchor="middle" dominant-baseline="middle">某 Handler 同步查库 120 ms（30 → 150 ms）</text>
<rect class="b1" x="570" y="89" width="60" height="30" rx="5"/>
<text class="ts" x="600" y="104" text-anchor="middle" dominant-baseline="middle">probe</text>
<rect class="b2" x="630" y="89" width="90" height="30" rx="5"/>
<text class="ts" x="675" y="104" text-anchor="middle" dominant-baseline="middle">积压任务</text>
<line class="ld" x1="180" y1="64" x2="180" y2="146"/>
<line class="ld" x1="570" y1="119" x2="570" y2="146"/>
<line class="la" x1="180" y1="146" x2="570" y2="146" marker-end="url(#arr-a)"/>
<text class="ta" x="375" y="164" text-anchor="middle" dominant-baseline="middle">delay.record(150 − 20 = 130 ms)</text>
<rect class="bg" x="120" y="180" width="600" height="28" rx="6"/>
<text class="ts" x="420" y="194" text-anchor="middle" dominant-baseline="middle">若卡死 10 s：探针一次都不执行 → 没有样本，只有 probe.stale 涨到 10</text>
<line class="l" x1="120" y1="226" x2="720" y2="226"/>
<line class="l" x1="120" y1="222" x2="120" y2="230"/>
<line class="l" x1="270" y1="222" x2="270" y2="230"/>
<line class="l" x1="420" y1="222" x2="420" y2="230"/>
<line class="l" x1="570" y1="222" x2="570" y2="230"/>
<line class="l" x1="720" y1="222" x2="720" y2="230"/>
<text class="ts" x="120" y="246" text-anchor="middle">0 ms</text>
<text class="ts" x="270" y="246" text-anchor="middle">50 ms</text>
<text class="ts" x="420" y="246" text-anchor="middle">100 ms</text>
<text class="ts" x="570" y="246" text-anchor="middle">150 ms</text>
<text class="ts" x="720" y="246" text-anchor="middle">200 ms</text>
</svg>
<figcaption>图 1：调度延迟探针——阻塞期间提交的探针要等阻塞结束才执行，等待时长就是这一刻所有任务的排队时间</figcaption>
</figure>

健康 loop 上探针延迟 p99 通常在 1 ms 以内；空闲 loop 在 `select` 里，`execute` 会唤醒它，延迟只有几十微秒。

## 五、Handler 耗时、导出、日志与追踪

### Handler 端到端耗时

最有价值的是「收到请求 → 响应真正写出」。终点放在 `writeAndFlush` 的 listener 里，因为返回时数据可能还在写缓冲排队：

```java
@Override
protected void channelRead0(ChannelHandlerContext ctx, Request req) {    // EventLoop 线程
    long start = System.nanoTime();
    bizPool.execute(() -> {                                               // 业务线程
        queueWait.record(System.nanoTime() - start, TimeUnit.NANOSECONDS);
        Response resp = service.handle(req);
        ctx.writeAndFlush(resp).addListener(f ->                          // 回调在 EventLoop 上
            (f.isSuccess() ? okTimer : failTimer)                         // 两个 Timer 启动时建好
                .record(System.nanoTime() - start, TimeUnit.NANOSECONDS));
    });
}
```

代码横跨两个线程，`Timer.record` 线程安全且不阻塞。单独拆出「业务池排队」，就能分清是池满还是逻辑慢。

### 导出到 Micrometer / Prometheus

| 类型 | 用于 | 例子 | PromQL |
| --- | --- | --- | --- |
| `Gauge` | 当前值，抓取时现算 | 活跃连接、池化 direct、pendingTasks | 直接看值 |
| `FunctionCounter` | 包装已有的累计值 | 字节数、新建连接、翻转次数 | `rate(...[1m])` |
| `Timer` | 耗时分布 | 调度延迟、请求耗时 | `histogram_quantile(0.99, ...)` |

```java
Gauge.builder("netty.connections.active", h.active, AtomicLong::get).register(reg);
FunctionCounter.builder("netty.bytes.in", h.bytesIn, LongAdder::sum).baseUnit("bytes").register(reg);
FunctionCounter.builder("netty.writability.lost", h.unwritable, LongAdder::sum).register(reg);
PooledByteBufAllocatorMetric m = PooledByteBufAllocator.DEFAULT.metric();
Gauge.builder("netty.allocator.used.direct", m, PooledByteBufAllocatorMetric::usedDirectMemory)
     .baseUnit("bytes").register(reg);
Gauge.builder("netty.direct.used.total", PlatformDependent::usedDirectMemory).register(reg); // -1 = 未跟踪
```

不想手写时：Micrometer 较新版本在 `io.micrometer.core.instrument.binder.netty4` 提供分配器与 EventExecutor 的 binder；**Reactor Netty** 内置 Micrometer 指标，`HttpServer.create().metrics(true, uriTagValue)` 开启后导出连接、收发字节、分配器内存、待处理任务等 `reactor.netty.*` 指标，第二个参数把 `/user/123` 归一成 `/user/{id}`，否则基数爆炸。类名与指标名以所用版本为准。

### 线程归属：谁写、谁读

<figure class="fig">
<svg viewBox="0 0 760 270" class="dg" role="img" aria-label="图 2：16 个 EventLoop 线程无锁写入计数器与 Timer，抓取线程每 15 秒读取一次；Gauge 函数不得回调 EventLoop">
<text class="ts" x="380" y="22" text-anchor="middle">写在 EventLoop 线程上（每秒百万次），读在抓取线程上（每 15 s 一次）</text>
<rect class="bg" x="20" y="38" width="250" height="168" rx="10"/>
<text class="tb" x="145" y="56" text-anchor="middle" dominant-baseline="middle">EventLoop 线程 × 16</text>
<rect class="b1" x="38" y="72" width="214" height="36" rx="8"/>
<text class="ts" x="145" y="90" text-anchor="middle" dominant-baseline="middle">active / inactive → AtomicLong</text>
<rect class="b1" x="38" y="116" width="214" height="36" rx="8"/>
<text class="ts" x="145" y="134" text-anchor="middle" dominant-baseline="middle">read / write 字节 → LongAdder</text>
<rect class="b1" x="38" y="160" width="214" height="36" rx="8"/>
<text class="ts" x="145" y="178" text-anchor="middle" dominant-baseline="middle">探针 / 请求耗时 → Timer</text>
<rect class="b5" x="320" y="96" width="140" height="56" rx="10"/>
<text class="tb" x="390" y="114" text-anchor="middle" dominant-baseline="middle">MeterRegistry</text>
<text class="ts" x="390" y="135" text-anchor="middle" dominant-baseline="middle">无锁累加 · 读时求和</text>
<line class="l" x1="252" y1="90" x2="320" y2="112" marker-end="url(#arr)"/>
<line class="l" x1="252" y1="134" x2="320" y2="124" marker-end="url(#arr)"/>
<line class="l" x1="252" y1="178" x2="320" y2="138" marker-end="url(#arr)"/>
<rect class="b2" x="510" y="56" width="230" height="40" rx="8"/>
<text class="ts" x="625" y="76" text-anchor="middle" dominant-baseline="middle">抓取线程：GET /metrics</text>
<rect class="b2" x="510" y="110" width="230" height="40" rx="8"/>
<text class="ts" x="625" y="130" text-anchor="middle" dominant-baseline="middle">Prometheus 每 15 s 拉取</text>
<rect class="b2" x="510" y="164" width="230" height="40" rx="8"/>
<text class="ts" x="625" y="184" text-anchor="middle" dominant-baseline="middle">告警规则：for 5m 持续触发</text>
<line class="l" x1="460" y1="118" x2="510" y2="80" marker-end="url(#arr)"/>
<line class="l" x1="625" y1="96" x2="625" y2="110" marker-end="url(#arr)"/>
<line class="l" x1="625" y1="150" x2="625" y2="164" marker-end="url(#arr)"/>
<rect class="b4" x="20" y="222" width="720" height="34" rx="8"/>
<text class="ts" x="380" y="239" text-anchor="middle" dominant-baseline="middle">禁止：Gauge 里 loop.submit(...).get() 回 EventLoop 取值——loop 卡住时抓取也跟着超时，指标恰好在最需要时缺失</text>
</svg>
<figcaption>图 2：指标的线程归属——热路径只做无锁累加，昂贵的求和与遍历放到低频的抓取线程上</figcaption>
</figure>

三条规则：**热路径不查找不分配**（`registry.counter(name, tags)` 每次都拼 tag、查 map，Meter 启动时建好存字段）；**EventLoop 上不做阻塞导出**（推模式用 registry 自带的异步发送）；**Gauge 函数只读原子 / volatile 状态**，要的是近似当前，不值得跨线程同步。

### LoggingHandler 与追踪上下文

`LoggingHandler` 记录每个事件，ByteBuf 默认 hex dump，每 16 字节约 80 字符：1 KB 消息约 5 KB 日志，30 000 msg/s 双向就是每秒约 300 MB 字符串拼接，全在 IO 线程上。只对可疑连接临时挂载：

```java
ch.pipeline().addFirst("wire", new LoggingHandler("netty.wire", LogLevel.INFO));
ch.eventLoop().schedule(() -> {
    if (ch.pipeline().get("wire") != null) ch.pipeline().remove("wire");   // 60 s 后摘掉
}, 60, TimeUnit.SECONDS);
```

较新 4.1 的 `LoggingHandler(LogLevel, ByteBufFormat)` 用 `ByteBufFormat.SIMPLE` 只记长度，引入版本以所用 Netty 版本为准。

Channel attribute 的生命周期是**连接**，适合存 connId、租户、对端真实 IP。请求级 traceId 不要放进去：HTTP/1.1 pipelining 或多路复用协议里同一连接并发多个请求，后到的会覆盖先到的。traceId 跟着消息对象走，换到业务线程时显式带过去并设置 MDC、在 finally 里清掉（EventLoop 线程被几千连接共享，详见 [异常传播与线上故障定位](#/reliability/troubleshoot)）；用 OpenTelemetry 时提交任务用 `Context.current().wrap(runnable)`。HTTP/2 的 `Http2StreamChannel` 是例外，它的 attribute 天然是 stream 级的。

## 例子：一台 8 核网关的基线与告警阈值

设定：8 核、16 个 worker EventLoop，40 000 长连接，峰值 60 000 msg/s、平均 2 KB，`-XX:MaxDirectMemorySize=4g`，默认水位 32 KB / 64 KB，Prometheus 15 s 抓取。

**1. 基线。** 每个 loop 2 500 连接、3 750 msg/s；入流量 60 000 × 2 KB ≈ 120 MB/s ≈ 0.94 Gbps。压测测得 IO 线程上单消息处理 25 μs，loop 利用率 ≈ 3 750 × 25 μs = 94 ms/s ≈ 9.4%，探针延迟 p99 实测 0.4 ms。池化 direct 起步 64 MiB，峰值约 600 MB。

**2. 最坏情况。** 业务即使遵守水位线，每连接写缓冲也能合法涨到约 64 KB：40 000 × 64 KB ≈ 2.5 GB，超过 4 GB 的 60%。所以「不可写 Channel 占比」要和直接内存放在同一面板上。

**3. 阈值（示例，按压测校准）：**

| 指标 | 警告 | 严重 | 依据 |
| --- | --- | --- | --- |
| 调度延迟 p99（任一 loop） | > 10 ms 持续 5 min | > 100 ms 持续 1 min | 基线 0.4 ms 的 25 / 250 倍 |
| `probe.stale` | > 3 s | > 10 s | 每秒一次探针，3 s 无样本即卡住 |
| `pendingTasks`（任一 loop） | > 1 000 持续 1 min | > 10 000 | 3 750 msg/s 下 1 000 个 ≈ 0.27 s 积压 |
| 活跃连接 | > 设计上限 80% | > 95% | 留重连风暴余量 |
| 1 分钟内连接下降 | > 20% | > 50% | 网络、LB 或长 GC |
| 直接内存 / 生效上限 | > 70%（2.8 GB） | > 85%（3.4 GB） | 再往上即 `OutOfDirectMemoryError` |
| 不可写 Channel 占比 | > 1% 持续 5 min | > 5% | 1% 即 400 个慢消费者 |
| `LEAK:` 日志 | > 0（开工单） | 1 h 内 > 10 | 一条就是 bug |

**4. 一次告警。** 14:02，`loop=3` 调度延迟 p99 从 0.4 ms 升到 130 ms，其余 15 个正常，`pendingTasks{loop="3"}` = 1 800；连接、流量、内存平稳。全局请求 p50 不变，p99 从 8 ms 升到 140 ms——loop 3 承载 1/16 ≈ 6.25% 的请求，超过 1% 分位点。「p50 不动、p99 暴涨、只有一个 loop 异常」几乎就是某连接的 Handler 在 IO 线程上阻塞的指纹，下一步 jstack 看该 EventLoop 线程停在哪个调用。

**5. 序列数。** 按 `loop` 打标签约 16 × 6 = 96 条序列，加直方图桶几千条，毫无压力；若按远端 IP 打标签就是 40 000 × 6 = 24 万条，再乘几十个直方图桶到数百万条，抓取本身就会拖垮服务。

## 深化：调度延迟探针测到了什么，漏掉了什么

探针测的是**普通任务队列**的排队时间：`execute()` 的任务和业务线程发起的 `writeAndFlush`（非 IO 线程调用会封装成任务）、`close()` 排在一起。它对三类问题敏感：Handler 同步阻塞（图 1）、跨线程写造成的任务洪水、IO 事件过多挤压任务时间（NIO 默认 `ioRatio` 50）。

盲区与对策：

1. **永久卡死没有样本。** loop 卡住 10 s 后恢复，积压的探针会如实记下 10 s、9 s……；但若一直卡死，Timer 一个新样本都没有，p99 停在正常值。所以必须配在抓取线程上计算的 `probe.stale`。
2. **采样太稀。** 每秒一次探针，一个每秒发生 10 次的 5 ms 阻塞，命中概率约 5%，p99 能看到、p50 看不到。可把间隔缩到 100 ms（16 个 loop 每秒 160 个探针，开销可忽略），或用 async-profiler wall-clock 模式事后分析，见 [性能瓶颈定位与基准测试](#/perf/benchmark)。
3. **定时任务另有队列。** `schedule()` 的任务到期才搬进普通队列。想看心跳、超时检测是否准时，就在 loop 内 `scheduleAtFixedRate`，记录实际执行时刻与理论时刻的漂移。前者测排队，后者测定时精度。
4. **探针不能成为负担。** 只做一次 `nanoTime` 和一次 `record`，不要顺手调 `pendingTasks()` 或遍历 Channel。

一句话：**调度延迟 p99 看「慢不慢」，`probe.stale` 看「死没死」，`pendingTasks` 看「堆了多少」**。

## 常见坑

1. **Gauge 里 `loop.submit(...).get()` 取数。** loop 卡住时抓取超时，监控在故障时整段缺失。
2. **热路径上 `registry.counter(name, tags)`。** 每条消息一次 map 查找与分配；启动时建好 Meter。
3. **远端 IP、channelId、原始 URI 当标签。** 序列数随连接数线性膨胀。
4. **Gauge 观测对象只被 Gauge 引用。** 默认弱引用，GC 后静默变 NaN；用 `strongReference(true)`。
5. **把 `usedDirectMemory()` 当成业务在用的字节。** 它是 Chunk 总量，64 MiB 级基线正常。
6. **只看 `BufferPoolMXBean`。** Netty no-cleaner 分配不在其中，曲线平稳而 RSS 上涨。
7. **`channelRead` 里先 `fireChannelRead` 再读 `readableBytes()`。** 下游可能已 release，读到 0 或抛 `IllegalReferenceCountException`。
8. **生产常开 `LoggingHandler` hex dump。** 每条消息几 KB 字符串，全在 IO 线程。
9. **只有调度延迟 Timer，没有停更 Gauge。** loop 卡死时告警永远不触发。

## 自测题

> [!QUESTION] `@Sharable` 统计 Handler 里，活跃连接数和累计字节数各用什么类型？为什么不用 `synchronized`？
> 活跃连接要增减、读精确值，用 `AtomicLong`（每秒几千次，CAS 竞争可忽略）；字节数每秒可达百万次累加，用 `LongAdder`，各线程写自己的 cell、读时 `sum()`。`synchronized` 让 16 个 EventLoop 线程排队抢一把锁，统计代码变成全局串行点，直接抬高调度延迟。

> [!QUESTION] 8 核默认 16 个 direct Arena、Chunk 4 MiB，刚启动、流量很少时 `usedDirectMemory()` 为 64 MiB，是泄漏吗？
> 不是。它统计分配器持有的 Chunk，16 个 Arena 各分配一次就至少 16 × 4 MiB = 64 MiB。判断泄漏看低峰能否回落、是否单调上涨，以及有无 `LEAK:` 日志。

> [!QUESTION] 某个 loop 永久卡死，调度延迟 Timer 的 p99 会怎样？怎么补？
> 探针一次都不执行，Timer 没有新样本，p99 停在卡死前的正常值（如 0.4 ms）或变为无数据，告警不触发。要加在抓取线程上计算的「距上次探针执行秒数」Gauge，如 > 3 s 警告、> 10 s 严重。

> [!QUESTION] 16 个 loop 中只有 loop 3 的调度延迟 p99 升到 130 ms，全局 p50 不变、p99 从 8 ms 升到 140 ms，最可能是什么？p99 为什么被拉高？
> 最可能是 loop 3 上某连接的 Handler 在 IO 线程同步阻塞（查库、RPC、大对象序列化）。loop 3 承载约 1/16 ≈ 6.25% 的请求，超过 1%，所以全局 p99 落进这批慢请求，p50 不受影响。下一步 jstack 看该线程栈。

> [!QUESTION] 40 000 连接、高水位 64 KB，业务严格遵守 `isWritable()`，写缓冲最坏占多少直接内存？对 4 GB 上限意味着什么？
> 约 40 000 × 64 KB ≈ 2.5 GB（水位线只是信号，还可能略超）。这超过 4 GB 的 60%，加上读缓冲和池化基线逼近 70% 警告线，所以要同时监控不可写占比与直接内存，并考虑调低水位线或限制单连接在途消息数。

> [!QUESTION] 为什么不能在生产常开 `LoggingHandler(LogLevel.DEBUG)`？需要报文级日志怎么办？
> 每个事件都记录，ByteBuf 默认 hex dump：1 KB 消息约 5 KB 字符串，30 000 msg/s 双向约 300 MB/s 拼接，全在 EventLoop 上。应只对可疑连接 `addFirst` 挂载，用 `eventLoop().schedule` 60 s 后移除，或用 `ByteBufFormat.SIMPLE` 只记长度。

> [!QUESTION] 把 traceId 放进 `channel.attr(TRACE_ID)` 有什么问题？什么适合放在 Channel attribute？
> attribute 是连接级的，pipelining 或多路复用时同一连接并发多个请求，后到的覆盖先到的，日志串号。traceId 应跟着消息走、换线程时显式传递。attribute 适合 connId、租户、对端真实 IP 等连接内不变的信息；HTTP/2 的 `Http2StreamChannel` 例外，它的 attribute 是 stream 级的。
