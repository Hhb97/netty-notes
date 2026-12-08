---
level: 进阶
tags: [流量整形, 限流, 令牌桶, 过载保护]
summary: TrafficShapingHandler 只延迟不丢弃；连接数、请求速率、在途并发、有界队列四层防护怎么叠加，过载时为什么要快速失败而不是排队。
---

# 流量整形、限流与过载保护

> [!ABSTRACT] 一句话版本
> - Netty 自带的 `*TrafficShapingHandler` 只做「整形」：读超额就暂停读、写超额就延后写，**不丢数据、不拒绝请求**，延后的写仍然占内存。
> - 过载保护按层叠加：连接数 → 请求速率 → 在途并发 → 有界队列，越靠外拒绝越便宜。
> - 过载时快速失败（503 / BUSY）优于排队：排队只是把超时从服务端挪到客户端，还白白消耗了算力。

## 一、整形、限流、过载保护、背压：四件不同的事

| 机制 | 保护对象 | 超额时的行为 | Netty 现成组件 |
| --- | --- | --- | --- |
| 流量整形 | 带宽公平、出口链路 | 变慢（延迟读 / 写），不丢 | `ChannelTrafficShapingHandler` 等三个类 |
| 请求限流 | 下游与租户配额 | 拒绝（429 / BUSY） | 无，自己写或用 Guava / Resilience4j / Bucket4j |
| 过载保护 | 自身延迟与吞吐 | 快速失败（503 / BUSY） | 无，靠并发上限 + 有界队列 |
| 背压 | 自身内存 | 停止读取、暂停生产 | 水位线、`AUTO_READ`，见 [写缓冲、水位线与背压](#/perf/backpressure) |

把它们混为一谈是线上事故的常见根源：用整形当限流，突发流量全被「延后」进内存；用限流当过载保护，下游变慢时固定 QPS 阈值根本挡不住在途请求堆积。

## 二、TrafficShapingHandler 实际做了什么

`io.netty.handler.traffic` 包里有三个实现：

| 类 | 作用范围 | 实例用法 |
| --- | --- | --- |
| `ChannelTrafficShapingHandler` | 单个连接 | 每个 Channel `new` 一个 |
| `GlobalTrafficShapingHandler` | 所有连接合计 | `@Sharable`，全局**只能一个实例**，关闭时调 `release()` |
| `GlobalChannelTrafficShapingHandler` | 全局 + 每连接两级 | `@Sharable`，同上 |

它们都基于 `TrafficCounter`，每个 `checkInterval`（默认 1 000 ms）结算一次吞吐。机制分两侧：

- **读侧：** 收到数据后计算「按限速本该等多久」，超过最小等待（10 ms 级）就 `setAutoRead(false)`，并调度一个定时任务在等待结束后恢复读。**当前这批数据照常往下传**，之后的数据留在内核接收缓冲区，TCP 窗口收缩，最终让发送方变慢。所以读限速是「事后结算」的，单次突发可以超过限额一个读批次。
- **写侧：** 写入时计算延迟，需要等待的消息被放进 Handler 内部的队列，由定时任务稍后真正写出。队列积压超过 `maxWriteSize`（默认 4 MB）或等待超过 `maxWriteDelay`（默认 4 s），Handler 用「用户自定义可写位」把 Channel 标成不可写，触发 `channelWritabilityChanged`。**数据并没有丢**，业务若无视 `isWritable()` 继续写，内存照样涨。单次等待还受 `maxTime`（默认 15 s）封顶。上述默认值以所用版本源码为准。

两点工程要求：

1. **放在 pipeline 最前面（`addFirst`）。** 它只认 `ByteBuf`、`ByteBufHolder`、`FileRegion` 的大小，放到解码器之后就统计不到 POJO；放在 `SslHandler` 前面统计的是线上真实的密文字节。
2. **全局类必须共享一个实例。** 每个连接 `new` 一个 `GlobalTrafficShapingHandler`，等于每连接各自一个「全局」限额，还多出成千上万个定时统计任务。

```java
// 全局出 80 MB/s、入 40 MB/s；每连接出入各 1 MB/s；1 s 结算一次
GlobalChannelTrafficShapingHandler shaping = new GlobalChannelTrafficShapingHandler(
        workerGroup,                 // EventLoopGroup 本身就是 ScheduledExecutorService
        80L << 20, 40L << 20,        // writeGlobalLimit, readGlobalLimit（字节/秒）
        1L << 20, 1L << 20,          // writeChannelLimit, readChannelLimit
        1000);                       // checkInterval（毫秒）

b.childHandler(new ChannelInitializer<SocketChannel>() {
    @Override
    protected void initChannel(SocketChannel ch) {
        ch.pipeline().addFirst("shaping", shaping);   // 所有连接共享同一个实例
        ch.pipeline().addLast(sslCtx.newHandler(ch.alloc()), new AppCodec(), new AppHandler());
    }
});
// 优雅关闭时：shaping.release();
```

结论：整形解决「带宽怎么分」，不解决「请求太多怎么办」。它让慢变得平滑，但不会让任何请求被拒绝。

## 三、连接数限制：在 channelActive 里拒绝

连接本身就是资源：文件描述符、内核 socket 缓冲、Netty 的 Channel 对象与 pipeline、TLS 会话。先给连接数一个硬上限：

```java
@ChannelHandler.Sharable
public final class ConnectionLimiter extends ChannelInboundHandlerAdapter {
    private static final AttributeKey<Boolean> COUNTED = AttributeKey.valueOf("connCounted");
    private final AtomicInteger active = new AtomicInteger();
    private final int max;

    public ConnectionLimiter(int max) { this.max = max; }

    @Override
    public void channelActive(ChannelHandlerContext ctx) {
        if (active.incrementAndGet() > max) {
            active.decrementAndGet();
            ctx.close();                 // 不往后传：后续 Handler 看不到这个连接
            return;
        }
        ctx.channel().attr(COUNTED).set(Boolean.TRUE);
        ctx.fireChannelActive();
    }

    @Override
    public void channelInactive(ChannelHandlerContext ctx) {
        if (ctx.channel().attr(COUNTED).getAndSet(null) != null) {
            active.decrementAndGet();    // 只对计过数的连接递减，避免变成负数
        }
        ctx.fireChannelInactive();
    }
}
```

要点：

- 把它放在 pipeline 第一个、`SslHandler` 之前，被拒的连接不付 TLS 握手的 CPU。更早还可以在 `ServerBootstrap.handler(...)` 上（父 Channel 的 pipeline）拦截：`channelRead` 收到的 `msg` 就是新 accept 的子 Channel，此时直接 `close()` 而不往后传，连子 pipeline 都不会初始化。
- 被拒连接仍会收到 `channelInactive`，后面的 Handler 可能「只见 inactive 不见 active」，统计类 Handler 要能容忍。
- 单 IP 上限同理，用 `ConcurrentHashMap<InetAddress, Integer>` 的 `compute` 原子增减；在负载均衡后面要先解出真实 IP（如 PROXY protocol），详见 [安全防护：超大帧、慢连接与连接洪泛](#/reliability/defense)。
- 直接断开会引发客户端立即重连，务必让客户端退避加抖动，参见 [心跳、重连与连接管理](#/reliability/heartbeat)。

## 四、请求速率限制：令牌桶

令牌桶有两个参数：速率 r（每秒补充多少令牌）和容量 b（最多攒多少）。请求来了取一个令牌，取不到就拒绝。它允许最多 b 个请求的突发，长期平均不超过 r。

<figure class="fig">
<svg viewBox="0 0 760 250" class="dg" role="img" aria-label="图 1：令牌桶以速率 r 补充令牌，容量 b 决定允许的突发，取不到令牌的请求立即拒绝">
<text class="ts" x="380" y="22" text-anchor="middle">令牌桶 = 平均速率 r + 突发容量 b；取不到令牌立即拒绝，不在 EventLoop 上等</text>
<rect class="b1" x="40" y="40" width="180" height="50" rx="9"/>
<text class="tb" x="130" y="57" text-anchor="middle" dominant-baseline="middle">令牌生成器</text>
<text class="ts" x="130" y="77" text-anchor="middle" dominant-baseline="middle">r = 100 个 / 秒</text>
<line class="l" x1="220" y1="65" x2="380" y2="65"/>
<line class="l" x1="380" y1="65" x2="380" y2="95" marker-end="url(#arr)"/>
<text class="ts" x="300" y="55" text-anchor="middle">按时间补充</text>
<rect class="b3" x="40" y="125" width="180" height="50" rx="9"/>
<text class="tb" x="130" y="142" text-anchor="middle" dominant-baseline="middle">请求到达</text>
<text class="ts" x="130" y="162" text-anchor="middle" dominant-baseline="middle">每个请求取 1 个令牌</text>
<line class="l" x1="220" y1="150" x2="300" y2="150" marker-end="url(#arr)"/>
<rect class="b2" x="300" y="95" width="160" height="110" rx="12"/>
<text class="tb" x="380" y="118" text-anchor="middle" dominant-baseline="middle">令牌桶</text>
<text class="ts" x="380" y="142" text-anchor="middle" dominant-baseline="middle">容量 b = 200</text>
<text class="ts" x="380" y="164" text-anchor="middle" dominant-baseline="middle">允许突发 200 个</text>
<text class="ts" x="380" y="186" text-anchor="middle" dominant-baseline="middle">长期平均 ≤ 100 / 秒</text>
<rect class="b2" x="540" y="95" width="190" height="48" rx="9"/>
<text class="tb" x="635" y="112" text-anchor="middle" dominant-baseline="middle">有令牌：放行</text>
<text class="ts" x="635" y="131" text-anchor="middle" dominant-baseline="middle">进入并发层与业务池</text>
<rect class="b4" x="540" y="158" width="190" height="48" rx="9"/>
<text class="tb" x="635" y="175" text-anchor="middle" dominant-baseline="middle">无令牌：立即拒绝</text>
<text class="ts" x="635" y="194" text-anchor="middle" dominant-baseline="middle">回 429 / BUSY，不排队</text>
<line class="l" x1="460" y1="119" x2="540" y2="119" marker-end="url(#arr)"/>
<line class="la" x1="460" y1="182" x2="540" y2="182" marker-end="url(#arr-a)"/>
<text class="tm" x="380" y="234" text-anchor="middle">tokens = min(b, tokens + r × Δt)</text>
</svg>
<figcaption>图 1：令牌桶——r 决定长期速率，b 决定能吸收多大的突发；拒绝路径必须是非阻塞的</figcaption>
</figure>

与其他算法比较：固定窗口在窗口边界会放过 2 倍突发；漏桶输出恒定但需要排队；令牌桶既允许合理突发又不需要排队，最适合放在 Netty 的分发 Handler 里。

手写一个足够用的版本（per-IP 的桶会被多个 EventLoop 同时访问，所以要同步；临界区只有几十纳秒）：

```java
public final class TokenBucket {
    private final double ratePerNano;
    private final double capacity;
    private double tokens;
    private long last = System.nanoTime();

    public TokenBucket(double perSecond, double burst) {
        this.ratePerNano = perSecond / 1_000_000_000d;
        this.capacity = burst;
        this.tokens = burst;
    }

    public synchronized boolean tryAcquire() {
        long now = System.nanoTime();
        tokens = Math.min(capacity, tokens + (now - last) * ratePerNano);
        last = now;
        if (tokens >= 1) { tokens -= 1; return true; }
        return false;
    }
}
```

工程细节：

- **桶的容器要有界。** 按 IP / 租户建桶，用 Caffeine 之类带 `maximumSize` 和 `expireAfterAccess` 的缓存，否则攻击者换 IP 就能把 Map 撑爆。
- **用库时只用非阻塞接口。** Guava `RateLimiter` 只调 `tryAcquire()`，**绝不在 EventLoop 上调 `acquire()`**（它会 sleep）；Resilience4j 的 `RateLimiter` 把 `timeoutDuration` 设为 `Duration.ZERO` 后再调 `acquirePermission()`。
- **位置：** 在解码出请求（拿到租户 / 接口名）之后、投递业务线程池之前。
- **拒绝路径要释放消息。** 继承 `ChannelInboundHandlerAdapter` 时丢弃请求要 `ReferenceCountUtil.release(msg)`；HTTP 回 429 并带 `Retry-After`，自定义协议回带重试间隔的 BUSY 帧。

## 五、过载时：停读、快速失败还是排队

<figure class="fig">
<svg viewBox="0 0 760 300" class="dg" role="img" aria-label="图 2：连接层、速率层、并发层、队列层逐层收窄，越靠外拒绝越便宜">
<text class="ts" x="380" y="22" text-anchor="middle">分层防护：越靠外的拒绝越便宜，越靠里的判断越精确</text>
<rect class="b1" x="40" y="38" width="680" height="44" rx="9"/>
<text class="tb" x="380" y="53" text-anchor="middle" dominant-baseline="middle">① 连接层：最大连接数 / 单 IP 连接数 / 新建连接速率</text>
<text class="ts" x="380" y="71" text-anchor="middle" dominant-baseline="middle">在 channelActive 或父 Channel 上 close，代价：一次 accept</text>
<rect class="b2" x="90" y="92" width="580" height="44" rx="9"/>
<text class="tb" x="380" y="107" text-anchor="middle" dominant-baseline="middle">② 速率层：令牌桶（按 IP / 租户 / 接口）</text>
<text class="ts" x="380" y="125" text-anchor="middle" dominant-baseline="middle">超额回 429，代价：一次解码</text>
<rect class="b3" x="140" y="146" width="480" height="44" rx="9"/>
<text class="tb" x="380" y="161" text-anchor="middle" dominant-baseline="middle">③ 并发层：在途请求上限（可自适应）</text>
<text class="ts" x="380" y="179" text-anchor="middle" dominant-baseline="middle">并发 = QPS × 延迟，下游变慢自动收紧</text>
<rect class="b5" x="190" y="200" width="380" height="44" rx="9"/>
<text class="tb" x="380" y="215" text-anchor="middle" dominant-baseline="middle">④ 队列层：有界队列 + 截止时间</text>
<text class="ts" x="380" y="233" text-anchor="middle" dominant-baseline="middle">满了回 BUSY，过期的出队即丢</text>
<rect class="bf" x="240" y="254" width="280" height="34" rx="9"/>
<text class="tw" x="380" y="271" text-anchor="middle" dominant-baseline="middle">业务线程池 / 下游服务</text>
</svg>
<figcaption>图 2：分层防护漏斗——连接、速率、并发、队列四层逐级收窄，每层都有明确的拒绝动作</figcaption>
</figure>

**停读（`autoRead=false`）** 是最粗粒度的手段：当 EventLoop 探针延迟或直接内存超过阈值时，对所有子 Channel（用 `ChannelGroup` 管理）`setAutoRead(false)`，数据留在内核，TCP 窗口把压力推回客户端；对父 Channel 停读则暂停 accept，新连接堆在 backlog 里直到超时。两个前提：一是**要有滞回**，例如 85% 停、60% 恢复，否则在阈值附近来回抖；二是**停的时间要短于心跳超时**，否则对端以为连接死了开始重连，雪上加霜。

**快速失败 vs 排队**，用数字看：服务容量 10 000 QPS，来了 12 000 QPS，客户端超时 1 s。

| 策略 | 10 s 后的状态 | 有效吞吐（goodput） |
| --- | --- | --- |
| 无界排队 | 队列积压 2 万，排队 2 s，所有请求都超过 1 s 超时 | 趋近 0：服务端忙着处理客户端已放弃的请求 |
| 有界队列 + 快速失败 | 队列封顶，每秒 2 000 个请求立刻收到 BUSY | 约 10 000 QPS，成功请求延迟正常 |

这就是「拥塞崩溃」：排队不增加任何容量，只增加延迟，延迟超过超时后所有工作都白做。快速失败的 BUSY 响应要足够便宜——预先编码好一个 BUSY 帧，用 `retainedDuplicate()` 发出，不走序列化。

还可以按优先级卸载：先拒绝新登录、批量查询这类可重试的低优先级请求，保住心跳和已建立会话的消息。

## 六、自适应并发限制

固定 QPS 阈值的问题：下游从 20 ms 变成 200 ms 时，同样的 QPS 意味着 10 倍的在途请求。更稳的是**限制在途并发**，并让上限随延迟自动调整。Little 定律给出基线：上限 ≈ 目标 QPS × 无负载延迟 × (1 + 余量)。

开源实现有 Netflix 的 concurrency-limits（`com.netflix.concurrency.limits`，提供 `VegasLimit`、`Gradient2Limit`、`AIMDLimit` 等算法）。思路用 AIMD 写出来就是几行：

```java
// 每个请求结束时调用；limit 为当前允许的在途上限，inflight 为当前在途数
void onSample(long rttNanos, boolean dropped) {
    if (dropped || rttNanos > targetRttNanos) {
        limit = Math.max(minLimit, (int) (limit * 0.9));   // 乘性减：变慢就迅速收紧
    } else if (inflight.get() >= limit / 2) {
        limit = Math.min(maxLimit, limit + 1);             // 加性增：用得上才慢慢放宽
    }
}

boolean tryAcquire() {                                     // 投递业务线程池前调用
    while (true) {
        int cur = inflight.get();
        if (cur >= limit) return false;                    // 超过上限：回 BUSY
        if (inflight.compareAndSet(cur, cur + 1)) return true;
    }
}
```

`limit` 在多个线程间读写，实际实现要用 `volatile` 或原子类。它与背压的分工：并发限制保护**延迟**，在请求入口处拒绝；水位线与 `autoRead` 保护**内存**，在连接层面减速。两者都要有。

## 例子：100 MB/s 出口、1 万客户端的推送服务

条件：千兆出口，扣除协议开销后约 100 MB/s 可用；1 万个长连接客户端；单机业务容量 20 000 req/s，平均处理 10 ms。

1. **带宽公平份额：** 100 MB/s ÷ 10 000 = 10 KB/s。实际同一时刻只有约 5%（500 个）在大量下载，每个可分到 200 KB/s。配置全局写 80 MB/s（给心跳、重传、运维流量留 20%），每连接写 256 KB/s。
2. **整形的内存风险：** 每连接写队列默认可积压到 4 MB，最坏 10 000 × 4 MB = 40 GB。所以推送逻辑必须看 `isWritable()`，并把每连接上限调小（如 `setMaxWriteSize(512 * 1024)`，以所用版本 API 为准）；全局类另有全局积压上限。
3. **速率层：** 每客户端 5 req/s、突发 20，理论峰值 50 000 req/s，超过单机容量 20 000，所以再加一个全局令牌桶 18 000 req/s（留 10% 余量）。
4. **并发层：** 在途上限 = 20 000 × 0.01 × 1.25 = 250。
5. **队列层：** 允许排队 10 ms，20 000 × 0.01 = 200，`ArrayBlockingQueue(200)`。
6. **连接层：** 最大连接 12 000（20% 余量）；单 IP 20（企业 NAT 出口单独放宽）；新建连接每秒 2 000 个。服务重启后 1 万客户端在 1 s 内同时重连，若每次 TLS 握手约 1 ms CPU（以实测为准），8 核需要约 1.25 s 才能消化完；限速 2 000/s 并让客户端抖动重连，就能在 5 s 内平稳恢复。

| 层 | 参数 | 取值 | 推导 |
| --- | --- | --- | --- |
| 整形 | 全局写 / 每连接写 | 80 MB/s / 256 KB/s | 100 MB/s × 80%；5% 活跃连接分摊 |
| 速率 | 全局令牌桶 | 18 000/s，突发 2 000 | 容量 20 000 × 90% |
| 并发 | 在途上限 | 250 | 20 000 × 10 ms × 1.25 |
| 队列 | 有界队列 | 200 | 20 000 × 10 ms 排队预算 |
| 连接 | 总数 / 单 IP / 新建速率 | 12 000 / 20 / 2 000 每秒 | 1 万 × 1.2；重连风暴 |

## 深化：整形的「不丢数据」把压力推到了哪里

整形从不丢数据，所以超额的数据一定待在某个缓冲区里：

- **读侧**的压力推给了内核。停读期间对端继续发送，直到填满接收缓冲（上限由 `tcp_rmem` 决定，常见最大 6 MB），然后对端看到零窗口。1 万个连接同时被停读，内核总内存受 `tcp_mem` 约束，触及压力阈值后整机 TCP 都会受影响。
- **写侧**的压力留在 JVM 里：延后的消息在 Handler 的队列中占着直接内存，直到定时任务写出。一个推送服务对 1 万个慢客户端持续生产，整形只会让积压更平滑地增长。

所以整形适合「在合法流量之间公平分配带宽」，而不适合「挡住过量流量」。后者要靠拒绝：连接层的 `close`、速率层的 429、并发层与队列层的 BUSY。实践中常把 `GlobalTrafficShapingHandler` 只当统计器用（限额传 0 表示不限），借它的 `TrafficCounter`（`lastReadThroughput()`、`cumulativeWrittenBytes()` 等）导出流量指标。

## 常见坑

1. **每个连接 new 一个全局整形 Handler。** 错误与正确写法：

```java
// 错误：每个连接一个「全局」实例，全局限额形同虚设，还多出 N 个统计定时任务
ch.pipeline().addFirst(new GlobalTrafficShapingHandler(ch.eventLoop(), 80L << 20, 0));

// 正确：启动时创建一次，所有连接共享；关闭时 release()
static final GlobalTrafficShapingHandler SHAPING =
        new GlobalTrafficShapingHandler(workerGroup, 80L << 20, 0);
ch.pipeline().addFirst("shaping", SHAPING);
```

2. **整形 Handler 放在解码器后面。** 收到的是 POJO，大小算不出来，限速不生效。
3. **在 EventLoop 上调用阻塞的 `RateLimiter.acquire()`。** 限流变成了让整条 loop 睡觉。
4. **拒绝请求时忘了释放消息**，限流越生效，泄漏越快。
5. **连接计数在 `channelInactive` 里无条件递减**，被拒连接也减一次，计数变负，上限形同虚设。
6. **无界队列 + 客户端超时**：请求「排队成功」，客户端早已放弃，服务端在做无用功。
7. **全局停读没有滞回或忘记恢复**：要么来回抖动，要么所有连接「假死」。

## 自测题

> [!QUESTION] `ChannelTrafficShapingHandler` 发现写超过限额时会丢弃消息吗？业务需要做什么？
> 不会丢。它把消息放入内部队列延后写出，积压超过 `maxWriteSize`（默认 4 MB）或延迟超过 `maxWriteDelay`（默认 4 s）时把 Channel 标为不可写。业务必须监听 `channelWritabilityChanged` / 检查 `isWritable()` 并暂停生产，否则内存持续增长。

> [!QUESTION] 为什么 `GlobalTrafficShapingHandler` 必须共享一个实例，并放在 pipeline 最前面？
> 它是 `@Sharable` 的全局计数器，每连接一个实例就变成每连接各自的限额，还会多出大量定时任务。它只能计算 `ByteBuf` / `ByteBufHolder` / `FileRegion` 的大小，放在解码器之后统计不到；放在 `SslHandler` 前面统计的是线上真实字节。

> [!QUESTION] 令牌桶 r = 100/s、b = 200，空闲 10 s 后瞬间来了 500 个请求，结果如何？
> 空闲期间令牌补满到容量 200（不会攒到 1 000）。瞬间 500 个请求中 200 个立即放行，300 个被拒；之后每秒约放行 100 个。

> [!QUESTION] 容量 10 000 QPS 的服务遇到 12 000 QPS，客户端超时 1 s，无界排队和快速失败各会怎样？
> 无界排队：每秒积压 2 000，10 s 后排队约 2 s，所有请求都超时，有效吞吐趋近 0（拥塞崩溃）。快速失败：每秒约 2 000 个请求立即收到 BUSY，其余 10 000 个以正常延迟完成，有效吞吐保持约 10 000 QPS。

> [!QUESTION] 下游延迟从 20 ms 涨到 200 ms，固定 QPS 限流为什么挡不住？应该怎么做？
> 由 Little 定律，在途请求数 = QPS × 延迟，同样的 QPS 下在途请求涨 10 倍，线程、连接池、内存随之耗尽。应限制在途并发，并用 AIMD / Vegas / Gradient 等算法根据延迟自适应调整上限，变慢时自动收紧。

> [!QUESTION] 过载时对所有连接 `setAutoRead(false)` 有什么风险？
> 停读期间心跳和响应也读不到，若停顿超过对端心跳超时，对端会判定连接失效并重连，引发重连风暴；没有滞回则在阈值附近频繁切换；忘记恢复则连接集体假死。停读要短、要有滞回（如 85% 停、60% 恢复）、要有确定的恢复路径。
