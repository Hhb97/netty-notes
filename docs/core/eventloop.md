---
level: 深入
tags: [NioEventLoop, Selector, ioRatio, 任务队列, 空轮询]
summary: 拆开 NioEventLoop.run()：select 策略、就绪 key 处理、ioRatio 时间配比、三种任务队列、wakeup 与 Selector 重建，以及阻塞一次会拖垮多少连接。
---

# NioEventLoop 内部：select、IO 与任务队列

> [!ABSTRACT] 一句话版本
> - `NioEventLoop` 是「一个线程 + 一个 Selector + 三个任务队列」，`run()` 里无限循环：选策略 → select → 处理就绪 key → 按 `ioRatio` 跑任务。
> - 跨线程调用 `channel.write()` 不会加锁，而是被包装成任务投进 MPSC 队列，由 EventLoop 线程串行执行——这是 Netty 无锁化的根基。
> - 一个 EventLoop 上挂着成百上千个 Channel，handler 里阻塞 1 ms，同线程所有连接都多等 1 ms；连续 select 提前返回 512 次会触发 Selector 重建。

## 一、NioEventLoop 由什么组成

继承链：`NioEventLoop → SingleThreadEventLoop → SingleThreadEventExecutor → AbstractScheduledEventExecutor`。拆开看它持有的东西：

| 组件 | 类型 / 实现 | 谁写入 | 谁读取 |
| --- | --- | --- | --- |
| 线程 | 由 `ThreadPerTaskExecutor` + `DefaultThreadFactory` 创建的 `FastThreadLocalThread`，**首次 `execute()` 时懒启动** | — | — |
| `selector` | JDK Selector，默认被包装成 `SelectedSelectionKeySetSelector` | 注册 Channel 时 | 本线程 |
| `taskQueue` | `PlatformDependent.newMpscQueue()`（JCTools 多生产者单消费者队列） | 任意线程 | 本线程 |
| `scheduledTaskQueue` | `DefaultPriorityQueue<ScheduledFutureTask<?>>`，按截止时间排序，**非线程安全** | 只有本线程 | 本线程 |
| `tailTasks` | 同样是 MPSC 队列，每轮任务跑完后执行 | 任意线程 | 本线程 |

几个默认值：`NioEventLoopGroup()` 不传参时线程数为 `io.netty.eventLoopThreads`，缺省 `CPU 核数 × 2`；taskQueue 容量由 `io.netty.eventLoop.maxPendingTasks` 决定，缺省近似无界（`Integer.MAX_VALUE`），满了走 `RejectedExecutionHandler`（默认直接抛 `RejectedExecutionException`）。新 Channel 注册时由 `EventExecutorChooser` 轮询挑一个 EventLoop，**之后终身绑定**。

`scheduledTaskQueue` 不是线程安全的，那业务线程调用 `channel.eventLoop().schedule(...)` 怎么办？答案是：非本线程调用时，`schedule` 会把「把这个定时任务加进优先队列」本身包装成一个普通任务丢进 taskQueue，由 EventLoop 线程自己去加。**所有对 EventLoop 内部状态的修改最终都由 EventLoop 线程完成**，这条规则贯穿整个设计。

> [!NOTE] 4.2 的变化
> Netty 4.2 把 IO 部分抽象为 `IoHandler`（如 `NioIoHandler`），推荐用 `MultiThreadIoEventLoopGroup` 组装，`NioEventLoopGroup` 被标记为过时，`ioRatio` 也不再生效。本文以 4.1 为准，4.2 的细节以所用版本源码为准。

## 二、run() 循环：四步走

<figure class="fig">
<svg viewBox="0 0 760 310" class="dg" role="img" aria-label="图 1：NioEventLoop.run() 的一轮循环：选策略、select、处理就绪 key、跑任务">
<text class="ts" x="380" y="22" text-anchor="middle">NioEventLoop.run() 的一轮：所有步骤都在同一个线程里串行执行</text>
<rect class="b1" x="20" y="44" width="160" height="56" rx="9"/>
<rect class="b2" x="205" y="44" width="160" height="56" rx="9"/>
<rect class="b3" x="390" y="44" width="160" height="56" rx="9"/>
<rect class="b5" x="575" y="44" width="160" height="56" rx="9"/>
<text class="tb" x="100" y="62" text-anchor="middle" dominant-baseline="middle">① 选择策略</text>
<text class="ts" x="100" y="84" text-anchor="middle" dominant-baseline="middle">calculateStrategy</text>
<text class="tb" x="285" y="62" text-anchor="middle" dominant-baseline="middle">② select</text>
<text class="ts" x="285" y="84" text-anchor="middle" dominant-baseline="middle">等 IO 或定时任务到期</text>
<text class="ts" x="470" y="62" text-anchor="middle" dominant-baseline="middle">③ processSelectedKeys</text>
<text class="ts" x="470" y="84" text-anchor="middle" dominant-baseline="middle">处理就绪 Channel</text>
<text class="tb" x="655" y="62" text-anchor="middle" dominant-baseline="middle">④ runAllTasks</text>
<text class="ts" x="655" y="84" text-anchor="middle" dominant-baseline="middle">按 ioRatio 给预算</text>
<line class="l" x1="180" y1="72" x2="205" y2="72" marker-end="url(#arr)"/>
<line class="l" x1="365" y1="72" x2="390" y2="72" marker-end="url(#arr)"/>
<line class="l" x1="550" y1="72" x2="575" y2="72" marker-end="url(#arr)"/>
<line class="la" x1="655" y1="100" x2="655" y2="132"/>
<line class="la" x1="655" y1="132" x2="100" y2="132"/>
<line class="la" x1="100" y1="132" x2="100" y2="102" marker-end="url(#arr-a)"/>
<text class="ts" x="380" y="150" text-anchor="middle" dominant-baseline="middle">for (;;) 循环，直到 shutdown 并确认所有任务执行完</text>
<rect class="b" x="20" y="174" width="160" height="78" rx="9"/>
<rect class="b" x="205" y="174" width="160" height="78" rx="9"/>
<rect class="b" x="390" y="174" width="160" height="78" rx="9"/>
<rect class="b" x="575" y="174" width="160" height="78" rx="9"/>
<text class="ts" x="100" y="193" text-anchor="middle" dominant-baseline="middle">hasTasks() 为真：</text>
<text class="ts" x="100" y="213" text-anchor="middle" dominant-baseline="middle">selectNow() 不阻塞</text>
<text class="ts" x="100" y="233" text-anchor="middle" dominant-baseline="middle">否则返回 SELECT</text>
<text class="ts" x="285" y="193" text-anchor="middle" dominant-baseline="middle">无 key 也无任务</text>
<text class="ts" x="285" y="213" text-anchor="middle" dominant-baseline="middle">selectCnt++，≥ 512</text>
<text class="ts" x="285" y="233" text-anchor="middle" dominant-baseline="middle">rebuildSelector()</text>
<text class="ts" x="470" y="193" text-anchor="middle" dominant-baseline="middle">数组代替 HashSet</text>
<text class="ts" x="470" y="213" text-anchor="middle" dominant-baseline="middle">SelectedSelectionKeySet</text>
<text class="ts" x="470" y="233" text-anchor="middle" dominant-baseline="middle">遍历时 keys[i] = null</text>
<text class="ts" x="655" y="193" text-anchor="middle" dominant-baseline="middle">到期定时任务入队</text>
<text class="ts" x="655" y="213" text-anchor="middle" dominant-baseline="middle">执行 taskQueue</text>
<text class="ts" x="655" y="233" text-anchor="middle" dominant-baseline="middle">最后执行 tailTasks</text>
<rect class="bg" x="20" y="272" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="284" text-anchor="middle" dominant-baseline="middle">IO 与任务共用一个线程：任何一步变慢，这个 EventLoop 上的所有 Channel 一起变慢</text>
</svg>
<figcaption>图 1：NioEventLoop.run() 的一轮循环，下方是每一步的关键细节</figcaption>
</figure>

**① 选择策略。** `selectStrategy.calculateStrategy(selectNowSupplier, hasTasks())`，默认实现 `DefaultSelectStrategy` 的逻辑只有一行：有任务就 `selectNow()`（非阻塞，返回就绪数 ≥ 0），没任务就返回 `SelectStrategy.SELECT`（-1）表示可以阻塞。另外两个常量 `CONTINUE`（-2）、`BUSY_WAIT`（-3）NIO 下基本不用。为什么有任务时不能阻塞？因为任务已经在排队，阻塞 select 会让它们等到下一个 IO 事件才执行。

**② select。** 阻塞时长由最近的定时任务决定：`nextScheduledTaskDeadlineNanos()` 为 -1（没有定时任务）就 `selector.select()` 无限期等待；否则超时 = `(deadline + 995000ns) / 1ms` 向上取整到毫秒。例如最近的定时任务 2.3 ms 后到期：`2.3 + 0.995 = 3.295`，取 3 ms；算出来 ≤ 0 则改用 `selectNow()`。进入阻塞前把 `nextWakeupNanos` 设为这个截止时间，醒来后置回 `AWAKE`，这个原子变量是下文 wakeup 优化的关键。

**③ processSelectedKeys。** 处理本轮就绪的 key，见第三节。

**④ runAllTasks。** 按 `ioRatio` 计算的时间预算跑任务，见第四、五节。

一轮结束后：如果本轮既没有就绪 key 也没有执行任何任务，`selectCnt` 累加；否则清零。累计到阈值就重建 Selector（见「深化」）。

**wakeup 怎么做的。** 业务线程 `execute(task)` 入队后，EventLoop 可能正阻塞在 `select()` 里，需要叫醒。`NioEventLoop.wakeup(inEventLoop)` 的逻辑是：只有**非本线程**调用、且 `nextWakeupNanos.getAndSet(AWAKE) != AWAKE`（说明它确实在睡）时，才调用 `selector.wakeup()`。`selector.wakeup()` 底层要写一次 eventfd / pipe，是系统调用；1 万个线程同时投递任务，最多只有第一个付出这次系统调用，其余被 CAS 挡掉。

## 三、processSelectedKeys：反射替换的 SelectedSelectionKeySet

JDK `SelectorImpl` 用 `HashSet` 保存就绪 key，每轮 `add` 要算 hash，遍历要创建 `Iterator`，高频下全是小对象和 cache miss。Netty 在 `openSelector()` 里通过反射（JDK 9+ 优先用 `Unsafe` 改字段）把 `sun.nio.ch.SelectorImpl` 的 `selectedKeys` 与 `publicSelectedKeys` 两个字段替换成自己的 `SelectedSelectionKeySet`：

- 底层是 `SelectionKey[]` 数组 + `size`，`add()` 就是 `keys[size++] = k`，满了翻倍；
- 遍历时按下标取，并立即 `keys[i] = null`，让已关闭 Channel 的 key 尽快可被 GC；
- 替换失败（安全管理器、模块限制）会自动回退到普通路径；也可用 `-Dio.netty.noKeySetOptimization=true` 主动关闭。

每个 key 的 attachment 就是 `AbstractNioChannel`，`processSelectedKey(k, ch)` 按固定顺序分派：

1. `OP_CONNECT`：先摘掉 `OP_CONNECT` 兴趣，再 `finishConnect()`，否则 Selector 会一直报告这个事件；
2. `OP_WRITE`：调用 `forceFlush()` 把 `ChannelOutboundBuffer` 里积压的数据继续写；
3. `OP_READ` / `OP_ACCEPT`（或 readyOps 为 0 的兜底）：`unsafe.read()`。

读也有上限：单次 `read()` 事件最多循环读 `MAX_MESSAGES_PER_READ`（默认 16）次，写最多自旋 `WRITE_SPIN_COUNT`（默认 16）次。这两个上限是 EventLoop 层面的**公平性保证**：一个疯狂发数据的连接不能独占线程，读满 16 次就让出，下一轮再来。另外，当一轮里取消的 key 累计达到 256 个（`CLEANUP_INTERVAL`）时，会立即再 `selectNow()` 一次清理失效 key。

## 四、三种任务队列与 runAllTasks

| 队列 | 投递方式 | 执行时机 | 典型用途 |
| --- | --- | --- | --- |
| `taskQueue` | `execute()`、`submit()`，跨线程 `ctx.write()` | `runAllTasks` 主体 | 跨线程写、注册、关闭 |
| `scheduledTaskQueue` | `schedule()`、`scheduleAtFixedRate()` | 到期后先被搬进 `taskQueue` | `IdleStateHandler`、连接超时、重连延迟 |
| `tailTasks` | `SingleThreadEventLoop.executeAfterEventLoopIteration()` | 每轮 `runAllTasks` 末尾 | 批量 flush、统计类收尾工作 |

`runAllTasks(timeoutNanos)` 的执行过程：

1. `fetchFromScheduledTaskQueue()`：把所有已到期的定时任务从优先队列搬进 `taskQueue`；
2. 循环 `pollTask()` 并执行，**每执行 64 个任务才检查一次时间**（`(runTasks & 0x3F) == 0`），因为 `System.nanoTime()` 本身也有开销；
3. 超过预算就退出，剩下的留到下一轮；
4. `afterRunningAllTasks()` 执行 `tailTasks`。

注意第 2 点的推论：**预算不是抢占式的**。一个任务跑 200 ms，预算 1 ms 也拦不住；ioRatio 只能控制「跑多少个任务」，控制不了「单个任务多长」。

## 五、ioRatio：IO 与任务的时间配比

`ioRatio` 默认 50，合法范围 1～100（`setIoRatio` 会校验）。它的语义是「IO 时间占一轮总时间的百分比」，任务预算由本轮实际 IO 耗时反推：

```text
taskBudget = ioTime × (100 − ioRatio) / ioRatio

ioRatio = 50，本轮 IO 耗时 10 ms → 任务预算 10 × 50/50 = 10 ms
ioRatio = 80，本轮 IO 耗时 10 ms → 任务预算 10 × 20/80 = 2.5 ms
ioRatio = 20，本轮 IO 耗时 10 ms → 任务预算 10 × 80/20 = 40 ms
ioRatio = 100                    → runAllTasks() 不限时，队列清空为止
```

还有一个容易忽略的分支：本轮**没有就绪 IO**（strategy == 0）时，调用 `runAllTasks(0)`——预算为 0，但因为 64 个任务才检查一次时间，实际效果是「最多跑一小批（64 个）就回去 select」。所以任务很多、IO 很少时，不会被饿死，只是每轮跑一批。

<figure class="fig">
<svg viewBox="0 0 760 284" class="dg" role="img" aria-label="图 2：本轮 IO 耗时 10 ms 时，不同 ioRatio 给任务的时间预算">
<text class="ts" x="380" y="22" text-anchor="middle">同一轮 IO 耗时 10 ms，ioRatio 决定紧随其后的任务能跑多久</text>
<text class="ts" x="20" y="63" dominant-baseline="middle">ioRatio = 50（默认）</text>
<text class="ts" x="20" y="121" dominant-baseline="middle">ioRatio = 80</text>
<text class="ts" x="20" y="179" dominant-baseline="middle">ioRatio = 100</text>
<rect class="b2" x="180" y="46" width="140" height="34" rx="6"/>
<rect class="b5" x="320" y="46" width="140" height="34" rx="6"/>
<text class="ts" x="250" y="63" text-anchor="middle" dominant-baseline="middle">IO 10 ms</text>
<text class="ts" x="390" y="63" text-anchor="middle" dominant-baseline="middle">任务 ≤ 10 ms</text>
<text class="ts" x="472" y="63" dominant-baseline="middle">预算 = 10 × 50/50 = 10 ms</text>
<rect class="b2" x="180" y="104" width="140" height="34" rx="6"/>
<rect class="b5" x="320" y="104" width="35" height="34" rx="6"/>
<text class="ts" x="250" y="121" text-anchor="middle" dominant-baseline="middle">IO 10 ms</text>
<text class="ts" x="337" y="121" text-anchor="middle" dominant-baseline="middle">2.5</text>
<text class="ts" x="368" y="121" dominant-baseline="middle">预算 = 10 × 20/80 = 2.5 ms，任务更容易积压</text>
<rect class="b2" x="180" y="162" width="140" height="34" rx="6"/>
<rect class="b4" x="320" y="162" width="350" height="34" rx="6"/>
<text class="ts" x="250" y="179" text-anchor="middle" dominant-baseline="middle">IO 10 ms</text>
<text class="ts" x="495" y="179" text-anchor="middle" dominant-baseline="middle">runAllTasks() 不限时：队列有多少跑多少</text>
<line class="l" x1="180" y1="214" x2="690" y2="214"/>
<line class="l" x1="180" y1="209" x2="180" y2="219"/>
<line class="l" x1="320" y1="209" x2="320" y2="219"/>
<line class="l" x1="460" y1="209" x2="460" y2="219"/>
<line class="l" x1="600" y1="209" x2="600" y2="219"/>
<text class="tm" x="180" y="234" text-anchor="middle">0</text>
<text class="tm" x="320" y="234" text-anchor="middle">10 ms</text>
<text class="tm" x="460" y="234" text-anchor="middle">20 ms</text>
<text class="tm" x="600" y="234" text-anchor="middle">30 ms</text>
<rect class="bg" x="20" y="250" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="262" text-anchor="middle" dominant-baseline="middle">无 IO 就绪时 runAllTasks(0)：每 64 个任务检查一次时间，等于只跑一小批</text>
</svg>
<figcaption>图 2：本轮 IO 耗时 10 ms 时，不同 ioRatio 给任务的时间预算</figcaption>
</figure>

怎么调？绝大多数场景保持 50 不动。两种例外：

- **任务极多、IO 很轻**（例如大量业务线程跨线程写回包）：任务被预算截断会在 taskQueue 里积压，`pendingTasks()` 持续上涨，可适当调低 ioRatio（给任务更多时间）；更好的办法是减少任务数，比如批量写一次 flush。
- **IO 极重、任务是低优先级的统计**：可调高 ioRatio。设成 100 意味着任务不受限，一旦有人投递了大量任务，IO 会被饿住，慎用。

## 六、inEventLoop()：跨线程写为什么变成任务

Netty 不给 Channel 加锁，靠的是一条不变量：**pipeline 上的事件只在所属 EventLoop 线程执行**。所以几乎每个出站操作入口都长这样（`AbstractChannelHandlerContext.write` 的骨架）：

```java
EventExecutor executor = next.executor();
if (executor.inEventLoop()) {
    next.invokeWrite(msg, promise);          // 本线程：直接调用
} else {
    // 外部线程：包装成 WriteTask（对象经 Recycler 复用），投递到 taskQueue
    safeExecute(executor, WriteTask.newInstance(next, msg, promise, flush), promise, msg, !flush);
}
```

`inEventLoop()` 就是 `Thread.currentThread() == this.thread`，一次引用比较。带来的工程结论：

- **顺序**：同一个业务线程连续调用两次 `write`，两个 WriteTask 按入队顺序执行，顺序有保证；两个不同业务线程同时写同一 Channel，交错顺序不确定。
- **成本**：每次跨线程写 = 一次 MPSC 入队 + 可能一次 wakeup 系统调用 + 一个任务对象。较新版本还会在提交时预估消息大小计入待写字节（`io.netty.transport.estimateSizeOnSubmit`，以所用版本源码为准），所以积压的 WriteTask 也会影响 `isWritable()`。
- **批量化**：要连写 100 条消息，与其从业务线程调 100 次 `writeAndFlush`（100 个任务 + 100 次 flush 系统调用），不如投递一个任务在 EventLoop 内循环 `write`，最后 `flush` 一次。

```java
// 不推荐：业务线程里逐条 writeAndFlush，每条都是一个任务和一次 flush
for (Msg m : batch) ch.writeAndFlush(m);

// 推荐：一个任务、一次 flush
ch.eventLoop().execute(() -> {
    for (Msg m : batch) ch.write(m, ch.voidPromise());
    ch.flush();
});
```

还有一个保护机制：在 EventLoop 线程里调用 `future.sync()` / `await()`，`DefaultPromise.checkDeadLock()` 会抛 `BlockingOperationException`——因为等待的结果需要本线程去完成，同步等待必然死锁。

## 例子：handler 里阻塞 1 ms 的账单

设定：8 个 Worker EventLoop，16,000 条长连接，平均每个 EventLoop 2,000 条；每条连接每秒 5 个请求，handler 纯计算耗时 20 µs。

```text
每个 EventLoop 的请求量：2,000 × 5 = 10,000 req/s
正常负载：10,000 × 20 µs = 0.2 s/s → 线程利用率 20%
```

某次需求在 `channelRead0` 里加了一次同步 Redis 查询，平均 1 ms：

```text
需要的时间：10,000 × (1 ms + 20 µs) ≈ 10.2 s/s → 超过 1 秒 / 秒的物理上限
单 EventLoop 理论上限：1 s / 1.02 ms ≈ 980 req/s，只有需求量的 1/10
```

现象：taskQueue 与内核接收缓冲区一起积压，p99 从毫秒级升到秒级，客户端超时重试又放大流量。更隐蔽的是偶发阻塞：即使只有 1% 的请求触发一次 200 ms 的同步调用，同一 EventLoop 上那 2,000 个连接都会周期性地多等 200 ms，p99 被直接抬到 200 ms 以上。

jstack 现场的对比：

```text
# 健康：空闲的 EventLoop 停在 epoll 上（JDK 8 为 EPollArrayWrapper.epollWait）
"nioEventLoopGroup-3-2" #21 RUNNABLE
    at sun.nio.ch.EPoll.wait(Native Method)
    at sun.nio.ch.EPollSelectorImpl.doSelect(...)

# 病态：EventLoop 停在业务代码里
"nioEventLoopGroup-3-5" #24 WAITING (parking)
    at java.util.concurrent.CompletableFuture.get(...)
    at com.example.order.OrderHandler.channelRead0(OrderHandler.java:42)
```

修复方向：耗时调用移到业务线程池（或在 `addLast(EventExecutorGroup, handler)` 时指定独立执行器），结果用 `ctx.channel().eventLoop().execute()` 或直接 `ctx.writeAndFlush()`（内部会自动切回）写回。

## 深化：空轮询检测与 Selector 重建

JDK 在部分 Linux 环境下存在 epoll 空轮询问题：`select()` 本应阻塞，却在没有就绪 key 的情况下立即返回 0，循环空转把 CPU 打满。背景见 [从 BIO 到 NIO：Selector、Channel 与 Buffer](#/overview/nio-basics)。难点在于「返回 0」本身是合法的——wakeup、超时、中断都会造成提前返回，不能一次就判死刑。

Netty 4.1 的判断逻辑：

1. 每轮循环 `selectCnt++`；本轮处理了 IO（strategy > 0）或执行了任务（ranTasks），就把 `selectCnt` 清零；
2. 否则进入 `unexpectedSelectorWakeup(selectCnt)`：如果是线程被中断导致的，记一条 debug 日志并清零（避免因中断空转）；
3. 如果 `SELECTOR_AUTO_REBUILD_THRESHOLD > 0` 且 `selectCnt >= SELECTOR_AUTO_REBUILD_THRESHOLD`（`-Dio.netty.selectorAutoRebuildThreshold`，默认 512；小于 `MIN_PREMATURE_SELECTOR_RETURNS`=3 时视为关闭），打 warn 日志并调用 `rebuildSelector()`。

`rebuildSelector0()` 做的事：`openSelector()` 新建 Selector → 遍历旧 Selector 的 `keys()`，对每个有效 key 用**相同的 interestOps 和 attachment** 注册到新 Selector，并把新 key 回写到 Channel 的 `selectionKey` 字段 → 关闭旧 Selector。整个过程在 EventLoop 线程内完成，对上层 handler 透明。另外 `run()` 捕获到 `IOException` 时也会走一次重建。

线上判断要点：

- 日志关键字 `Selector.select() returned prematurely 512 times in a row; rebuilding Selector`。偶发一两次可以接受；**频繁出现**说明环境有问题（内核、容器网络插件、JDK 版本），应考虑升级 JDK 或切到 native epoll 传输。
- 如果某个 EventLoop 线程 CPU 100% 而又没有这条日志，先怀疑业务：死循环任务、反复 `execute` 自己、`OP_WRITE` 处理不当，而不是空轮询。
- 阈值设为 0 可关闭重建，只用于排查对比，不建议生产使用。

## 常见坑

1. **在 handler 里做同步 IO / `Future.get()`**：同一 EventLoop 上所有连接一起变慢；在 EventLoop 里 `sync()` 自己的 future 会直接 `BlockingOperationException`。
2. **一个任务跑很久**：`ioRatio` 不是抢占式的，每 64 个任务才检查一次时间，长任务会直接吃掉 IO 时间。
3. **把 `ioRatio` 设成 100 当作「性能优化」**：任务不限时，大批量投递时 IO 被饿住，读写延迟抖动。
4. **业务线程逐条 `writeAndFlush`**：每条一个任务 + 一次 flush 系统调用，EventLoop 被任务淹没；应批量 write 后 flush 一次。
5. **假设多个业务线程写同一 Channel 有序**：只有同一线程的写入顺序有保证。
6. **定时任务海量堆积**：`scheduledTaskQueue` 是优先队列，插入 / 删除 O(log n)；几十万级超时任务用 `HashedWheelTimer` 更合适。
7. **看到 CPU 100% 就加 EventLoop 线程**：先 `top -H` + jstack 定位是哪个线程、停在什么栈，再看是否有 rebuild 日志。

## 自测题

> [!QUESTION] 本轮 IO 耗时 8 ms、ioRatio = 75，任务预算是多少？ioRatio = 100 时呢？
> 8 × (100 − 75) / 75 ≈ 2.67 ms；ioRatio = 100 时调用无参 `runAllTasks()`，不限时，直到队列清空。

> [!QUESTION] 为什么有待执行任务时 NioEventLoop 用 selectNow() 而不是阻塞 select()？
> 阻塞 select 要等到下一个 IO 事件或定时任务截止才返回，已排队的任务会被无谓延迟。`DefaultSelectStrategy` 在 `hasTasks()` 为真时调用 `selectNow()`，非阻塞地顺便收集就绪 IO，然后立即执行任务。

> [!QUESTION] 业务线程调用 ctx.write(msg) 时发生了什么？顺序如何保证？
> `inEventLoop()` 为 false，消息被包装成 `WriteTask` 投递到 EventLoop 的 MPSC taskQueue，必要时 wakeup Selector；EventLoop 线程按入队顺序执行。同一线程的多次写保持顺序，不同线程之间的写入交错顺序不确定。

> [!QUESTION] Netty 如何判断发生了 epoll 空轮询？阈值多少？重建时做了什么？
> 统计连续「没有就绪 key 也没有执行任务」的循环次数，排除中断造成的提前返回；达到 `io.netty.selectorAutoRebuildThreshold`（默认 512）时新建 Selector，把旧 Selector 上所有有效 key 以相同 interestOps 与 attachment 重新注册，再关闭旧 Selector。

> [!QUESTION] SelectedSelectionKeySet 优化了什么？如何关闭？
> 通过反射 / Unsafe 把 JDK `SelectorImpl` 中基于 HashSet 的 `selectedKeys`、`publicSelectedKeys` 换成数组实现，add 为 O(1) 无 hash，遍历无 Iterator 分配并及时置 null 帮助 GC；用 `-Dio.netty.noKeySetOptimization=true` 关闭。

> [!QUESTION] 2,000 条连接共享一个 EventLoop，每连接 5 req/s，handler 中加入 1 ms 同步调用后单 EventLoop 能撑多少 QPS？
> 每请求约 1.02 ms，单线程上限约 1 / 1.02 ms ≈ 980 req/s，而需求是 2,000 × 5 = 10,000 req/s，只能满足约十分之一，请求积压、延迟飙升。
