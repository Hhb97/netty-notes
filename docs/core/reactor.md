---
level: 进阶
tags: [Reactor, EventLoop, 线程模型, chooser, 线程归属]
summary: Channel 如何绑定到 EventLoop、Boss 为什么只要一个线程、Worker 线程数的起点怎么定，以及连接数均匀为什么不等于负载均匀。
---

# Reactor 线程模型与 EventLoopGroup

> [!ABSTRACT] 一句话版本
> - Netty 是**多 Reactor 多线程**模型：Boss 组负责 accept，Worker 组负责已建立连接的读写。
> - 一个 Channel 在 `register()` 时选定一个 EventLoop，**此后终身不变**，所以连接内部天然没有并发。
> - Worker 默认线程数是 `CPU 核数 × 2`，但这只是起点，真正的依据是压测出来的 p99 与任务积压。
> - 单端口监听时 **Boss 组再多线程也用不上**：`NioServerSocketChannel` 只有一个，只会绑定一个 EventLoop。
> - 跨线程操作 Channel 会被包装成任务入队并唤醒 selector；同线程调用则直接执行，没有这笔开销。

> [!NOTE] 分工
> 本页讲**线程归属**：谁绑谁、线程数怎么定、跨线程调用会发生什么。
> EventLoop 内部那个 `run()` 循环怎么跑（select、ioRatio、任务队列）见 [NioEventLoop 内部](#/core/eventloop)；业务逻辑怎么从 EventLoop 里挪出去见 [业务线程隔离](#/perf/threading)。

## 一、三种 Reactor 模型，Netty 落在哪一种

| 模型 | 结构 | 问题 |
| --- | --- | --- |
| 单 Reactor 单线程 | accept 和读写都在一个线程 | 一个慢连接拖垮全部 |
| 单 Reactor 多线程 | 一个线程 accept，线程池处理读写 | accept 成为单点，且读写要加锁 |
| **多 Reactor 多线程** | Boss 组 accept，Worker 组各自管一批连接 | Netty 的默认形态 |

关键差别不在"线程多少"，而在**一个连接的读写是否永远落在同一个线程上**。Netty 选的是后者：连接内部串行，连接之间并行。这一个决定带来了两个直接好处——Handler 里的字段不用加锁，`ByteBuf` 的读写指针也不会被并发修改。

```java
EventLoopGroup boss = new NioEventLoopGroup(1);
EventLoopGroup worker = new NioEventLoopGroup();      // 默认 CPU 核数 × 2
ServerBootstrap b = new ServerBootstrap();
b.group(boss, worker).channel(NioServerSocketChannel.class);
```

<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 1：Boss / Worker 与 Channel 的线程归属，业务应尽快离开 EventLoop">
<text class="ts" x="380" y="24" text-anchor="middle">一个 Channel 只属于一个 EventLoop</text>
<rect class="b1" x="25" y="62" width="145" height="46" rx="9"/>
<rect class="b2" x="200" y="62" width="145" height="46" rx="9"/>
<rect class="b3" x="375" y="40" width="140" height="42" rx="9"/>
<rect class="b3" x="375" y="98" width="140" height="42" rx="9"/>
<rect class="b5" x="550" y="62" width="185" height="46" rx="9"/>
<line class="l" x1="170" y1="85" x2="200" y2="85" marker-end="url(#arr)"/>
<line class="l" x1="345" y1="76" x2="375" y2="61" marker-end="url(#arr)"/>
<line class="l" x1="345" y1="94" x2="375" y2="119" marker-end="url(#arr)"/>
<line class="l" x1="515" y1="61" x2="550" y2="76" marker-end="url(#arr)"/>
<line class="l" x1="515" y1="119" x2="550" y2="94" marker-end="url(#arr)"/>
<text class="ts" x="97" y="76" text-anchor="middle" dominant-baseline="middle">Boss EventLoop</text>
<text class="ts" x="97" y="95" text-anchor="middle" dominant-baseline="middle">accept 注册</text>
<text class="ts" x="272" y="76" text-anchor="middle" dominant-baseline="middle">Worker 组</text>
<text class="ts" x="272" y="95" text-anchor="middle" dominant-baseline="middle">多个 EventLoop</text>
<text class="ts" x="445" y="52" text-anchor="middle" dominant-baseline="middle">Channel A</text>
<text class="ts" x="445" y="71" text-anchor="middle" dominant-baseline="middle">绑定 EL-1</text>
<text class="ts" x="445" y="110" text-anchor="middle" dominant-baseline="middle">Channel B</text>
<text class="ts" x="445" y="129" text-anchor="middle" dominant-baseline="middle">绑定 EL-2</text>
<text class="ts" x="642" y="76" text-anchor="middle" dominant-baseline="middle">业务线程池</text>
<text class="ts" x="642" y="95" text-anchor="middle" dominant-baseline="middle">耗时逻辑</text>
<rect class="bg" x="20" y="178" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="190" text-anchor="middle" dominant-baseline="middle">IO 线程不跑业务 · 线程数看 p99 · 定时任务用时间轮</text>
</svg>
<figcaption>图 1：Boss / Worker 与 Channel 的线程归属，业务应尽快离开 EventLoop</figcaption>
</figure>

## 二、绑定：Channel 怎么选到 EventLoop

Boss 线程 accept 出一个 `SocketChannel` 后，会把它注册到 Worker 组。选哪个 EventLoop 由 **chooser** 决定，策略非常简单——一个自增下标取模：

- Worker 线程数是 **2 的幂**时，走 `idx++ & (n - 1)`，一次位与；
- 不是 2 的幂时，走 `idx++ % n`，一次取余。

两者都是**纯轮询**，不看各 EventLoop 当前负载。这是理解后面"为什么会不均衡"的关键。

<figure class="fig">
<svg viewBox="0 0 760 230" class="dg" role="img" aria-label="图 2：chooser 按自增下标轮询把新连接摊到各个 Worker EventLoop 上">
<rect class="b1" x="25" y="86" width="160" height="56" rx="9"/>
<text class="tb" x="105" y="106" text-anchor="middle" dominant-baseline="middle">新连接</text>
<text class="ts" x="105" y="126" text-anchor="middle" dominant-baseline="middle">Boss accept</text>
<line class="l" x1="185" y1="114" x2="225" y2="114" marker-end="url(#arr)"/>
<rect class="b3" x="225" y="86" width="180" height="56" rx="9"/>
<text class="tm" x="315" y="106" text-anchor="middle" dominant-baseline="middle">chooser.next()</text>
<text class="ts" x="315" y="126" text-anchor="middle" dominant-baseline="middle">自增下标轮询</text>
<line class="la" x1="405" y1="114" x2="445" y2="114" marker-end="url(#arr-a)"/>
<rect class="bg" x="445" y="24" width="290" height="182" rx="10"/>
<text class="th" x="590" y="42" text-anchor="middle">Worker 组（n = 4）</text>
<rect class="b2" x="460" y="58" width="260" height="28" rx="7"/>
<text class="ts" x="590" y="72" text-anchor="middle" dominant-baseline="middle">EL-0 ← ch0 ch4 ch8</text>
<rect class="b2" x="460" y="92" width="260" height="28" rx="7"/>
<text class="ts" x="590" y="106" text-anchor="middle" dominant-baseline="middle">EL-1 ← ch1 ch5 ch9</text>
<rect class="b2" x="460" y="126" width="260" height="28" rx="7"/>
<text class="ts" x="590" y="140" text-anchor="middle" dominant-baseline="middle">EL-2 ← ch2 ch6</text>
<rect class="b2" x="460" y="160" width="260" height="28" rx="7"/>
<text class="ts" x="590" y="174" text-anchor="middle" dominant-baseline="middle">EL-3 ← ch3 ch7</text>
<text class="ts" x="380" y="222" text-anchor="middle">只按到达顺序轮询，不看谁更闲</text>
</svg>
<figcaption>图 2：chooser 只按到达顺序轮询，连接数均匀不等于负载均匀</figcaption>
</figure>

注册动作本身也遵守线程归属：如果当前线程**不是**目标 EventLoop，注册会被包装成任务投递过去执行，而不是就地完成。

## 三、Boss 组为什么通常只要一个线程

很多人把 Boss 设成 `new NioEventLoopGroup(CPU)`，然后发现多出来的线程永远是空闲的。原因不是调优问题，是结构问题：

**Boss 组管理的是 `NioServerSocketChannel`，一个监听端口只有一个这样的 Channel**。它注册时同样走 chooser 选一个 EventLoop，选中之后其余 Boss 线程就再也拿不到活儿了。

所以：

- 监听 1 个端口 → Boss 实际只用到 1 个线程，写 `new NioEventLoopGroup(1)` 是如实表达；
- 监听 N 个端口（多次 `bind()`）→ 这 N 个 ServerSocketChannel 会被轮询分到不同 EventLoop，此时 Boss 配到 N 才有意义。

> [!TIP] accept 慢不是 Boss 线程数的问题
> accept 本身只是从内核全连接队列里取一个 fd，开销极小。连接建立慢通常是 `so_backlog` 太小、或 Worker 在忙导致 register 任务排队，加 Boss 线程解决不了。

## 四、Worker 线程数的起点与调整依据

默认值是 `CPU 核数 × 2`（可用系统属性 `io.netty.eventLoopThreads` 覆盖）。按场景微调：

| 场景 | 建议起点 | 理由 |
| --- | --- | --- |
| 纯 IO 转发，几乎不做计算 | CPU × 2 | 用超额线程盖住 syscall 的等待 |
| 编解码较重（加解密、压缩） | ≈ CPU | 线程已是 CPU-bound，再多只增加切换 |
| 连接数极多但各自很闲 | ≈ CPU | 瓶颈在 selector 遍历，不在线程数 |

判断该不该调，看三个量，而不是看 CPU 利用率：

1. **p99 / p999 延迟** —— 平均值会被大量快请求稀释，尾部才反映排队；
2. **`pendingTasks()`** —— 每个 EventLoop 的待执行任务数，持续 > 0 说明这条线程已经追不上；
3. **各 EventLoop 之间的偏差** —— 如果只有一两条线程忙，加线程没用，要查的是分布（见下一节）。

> [!WARNING] 线程数不是越大越好
> EventLoop 线程多了之后，单条线程上的连接变少，`select()` 返回的就绪事件也变少，**一次循环摊到的系统调用成本反而上升**。同时上下文切换和 cache 失效都在变差。

## 五、连接数均匀，不等于负载均匀

chooser 是纯轮询，它保证的是**连接数**大致均分，但线上真正的负载取决于每条连接的流量和存活时间。两种典型的不均衡：

- **长连接场景的存量倾斜**：连接会断会重连。断开不归还下标，重连按当前下标继续轮询，跑一段时间后各 EventLoop 上的存活连接数就不再相等。
- **大象流**：10000 条连接里有 3 条占了 70% 的流量，它们恰好落在同一个 EventLoop 上，那条线程就是热点。

怎么确认：

```java
for (EventExecutor e : worker) {
    SingleThreadEventExecutor s = (SingleThreadEventExecutor) e;
    log.info("{} pending={}", s.threadProperties().name(), s.pendingTasks());
}
```

配合 `jstack` 看各 `nioEventLoopGroup-*` 线程的栈：健康的空闲 EventLoop 应该停在 epoll/select 等待上；如果停在业务代码里，那是另一类问题（见[业务线程隔离](#/perf/threading)）。

对策按顺序试：先把重连分散开（客户端加随机退避，避免同时重连造成批量倾斜），再考虑按连接权重自定义 `EventExecutorChooserFactory`。**自定义 chooser 是最后手段**，它会让容量规划变得难以推演。

## 例子：从线程名读出一次归属错误

在 Handler 里打印线程名，是定位归属问题最省事的办法：

```java
@Override
public void channelRead(ChannelHandlerContext ctx, Object msg) {
    log.info("ch={} thread={}", ctx.channel().id().asShortText(),
             Thread.currentThread().getName());
    ctx.fireChannelRead(msg);
}
```

健康的输出，同一个 Channel 永远是同一条线程：

```text
ch=0a1b2c3d thread=nioEventLoopGroup-3-2
ch=0a1b2c3d thread=nioEventLoopGroup-3-2
ch=0a1b2c3d thread=nioEventLoopGroup-3-2
```

出问题时会变成这样：

```text
ch=0a1b2c3d thread=nioEventLoopGroup-3-2
ch=0a1b2c3d thread=biz-pool-7          ← 业务线程直接调了 pipeline
ch=0a1b2c3d thread=nioEventLoopGroup-3-2
```

第二行说明有人在业务线程里直接调了 `ctx.fireChannelRead()` 或 `pipeline.fireXxx()`。这类代码平时看不出问题，压测到一定并发才会表现为偶发的解码错乱或 `ByteBuf` 索引异常——因为两条线程同时推进了同一个 buffer 的指针。

修复是把调用投递回去：

```java
// 错误：业务线程直接推 pipeline
ctx.fireChannelRead(result);

// 正确：回到 Channel 自己的 EventLoop
ctx.executor().execute(() -> ctx.fireChannelRead(result));
```

> [!NOTE] 为什么 `ctx.writeAndFlush()` 不用手动投递
> 写路径内部会先判断 `inEventLoop()`，不在就自己包装成任务。读方向的 `fireXxx()` 没有这层保护，必须自己处理。

## 深化：绑定之后换不了 EventLoop

`Channel` 和 `EventLoop` 的绑定是**单向且终身**的——注册完成后没有公开 API 能把一个活着的 Channel 迁到另一条线程上。这不是 Netty 偷懒，而是迁移的代价根本付不起：要迁就得同时搬走 selector 注册、未发送完的 outbound 缓冲、`ChannelHandler` 里的全部状态，并且在搬的过程中阻塞这条连接的所有事件。

两个直接的工程后果：

**① 热点一旦形成，只能靠断连重置。** 发现某条 EventLoop 被大象流压住，唯一可行的办法是把那几条连接断掉，让它们重连时重新参与轮询。所以长连接服务值得预留一个"主动踢连接"的运维开关，而不是等到出事才想办法。

**② 容量规划要按最坏情况算，不能按平均。** 既然不能动态搬运，单条 EventLoop 就必须扛得住它可能分到的最重的那批连接。按平均流量除以线程数来估算容量，在流量分布不均时一定会低估。

> [!TIP] 把 EventLoop 维度的指标也埋上
> 大多数服务只埋了全局 QPS 和延迟。加一个"按 EventLoop 线程名分组"的维度，热点问题会从"偶发毛刺"变成一眼能看出来的一条高线。

## 常见坑

1. **把数据库调用写进 `channelRead0`**
   现象：QPS 不高但 p99 几百毫秒，且同一批连接一起变慢。
   原因：EventLoop 是单线程，一次阻塞会连累这条线程上所有连接。
   修复：挪到业务线程池，见 [业务线程隔离](#/perf/threading)。

2. **Boss 组设成 CPU 核数**
   现象：Boss 线程除一条外全程空闲。
   原因：单端口只有一个 `NioServerSocketChannel`，只会绑定一个 EventLoop。
   修复：监听几个端口就配几个，通常写 1。

3. **业务线程直接调 `pipeline.fireXxx()`**
   现象：压测到一定并发才出现的解码错乱、`IndexOutOfBoundsException`。
   原因：两条线程并发推进同一个 `ByteBuf` 的读写指针。
   修复：用 `ctx.executor().execute()` 投递回去。

4. **靠加 Worker 线程解决热点**
   现象：加了线程，热点那条依然满载。
   原因：绑定终身不变，新线程拿不到已存在的连接。
   修复：先查分布，再考虑断连重置。

5. **在 EventLoop 的定时任务里做聚合计算**
   现象：固定周期出现延迟尖刺。
   原因：`schedule()` 的任务和 IO 事件抢同一条线程。
   修复：定时任务只负责触发，计算丢给业务线程池。

## 自测题

> [!QUESTION] Netty 中 Channel 与 EventLoop 的关系是什么？绑定会变吗？
> 一个 Channel 在 register 时选定一个 EventLoop，此后终身不变，所有 I/O 事件都由这条线程处理。没有公开 API 能迁移，因为要同时搬走 selector 注册、outbound 缓冲和 Handler 状态，代价过高。

> [!QUESTION] chooser 是怎么把连接分到各个 EventLoop 的？
> 一个自增下标取模：线程数是 2 的幂时用 `idx++ & (n-1)`，否则用 `idx++ % n`。纯轮询，不看各 EventLoop 的当前负载。

> [!QUESTION] 为什么 Boss 组通常只配 1 个线程？什么时候该配多个？
> 一个监听端口只有一个 `NioServerSocketChannel`，注册后只占用一个 EventLoop，多出来的 Boss 线程拿不到活儿。监听 N 个端口时配 N 才有意义。

> [!QUESTION] 判断 Worker 线程数要不要调，该看哪些指标？
> 看 p99/p999 延迟、每个 EventLoop 的 `pendingTasks()`、以及各 EventLoop 之间的偏差；不要看 CPU 利用率。只有一两条线程忙时，问题是分布不是线程数。

> [!QUESTION] 连接数均匀为什么不等于负载均匀？
> 轮询只保证连接数大致均分。断线重连会让存量逐渐倾斜，而少数大象流可能恰好落在同一条 EventLoop 上，形成热点；由于绑定不可迁移，只能靠断连重置。
