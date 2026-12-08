---
level: 深入
tags: [FastThreadLocal, Recycler, HashedWheelTimer, 对象池, 定时器]
summary: Netty 三件基础设施：数组下标版 ThreadLocal、线程本地对象池与时间轮，讲清原理、适用边界与反例，并手算一次 70 秒超时何时触发。
---

# FastThreadLocal、Recycler 与时间轮

> [!ABSTRACT] 一句话版本
> - `FastThreadLocal` 在构造时拿到一个全局唯一 index，`get()` 就是一次数组下标访问；但只有在 `FastThreadLocalThread` 里才快，index 也永不回收。
> - `Recycler` 是线程本地对象池，专为「高频创建、短生命周期、同线程回收」的小对象设计；跨线程回收和长持有会让它变成负担，必要时 `-Dio.netty.recycler.maxCapacityPerThread=0` 关掉。
> - `HashedWheelTimer` 用「槽 + 圈数」把添加定时任务降到 O(1)，代价是精度只有一个 tick，而且所有任务挤在一个 worker 线程上，绝不能阻塞。

## 一、JDK ThreadLocal 慢在哪里

`ThreadLocal.get()` 的路径：取 `Thread.threadLocals`（一个 `ThreadLocalMap`）→ 用 `threadLocalHashCode & (len − 1)` 算槽位 → 槽位 key 不是自己就**线性探测**下一个槽，直到命中或遇到空槽。

- 哈希码由全局计数器每次加 `0x61c88647`（黄金分割数）生成，分布不错，但冲突时仍要探测；
- `Entry` 的 key 是弱引用，`ThreadLocal` 对象被回收后留下 stale entry，要靠后续 `get/set/remove` 时顺带 `expungeStaleEntry` 清理；
- 表初始 16 个槽，元素数超过容量 2/3 时扩容 rehash。

单次开销其实只有几纳秒，但 Netty 的热点路径上（每次分配 `ByteBuf` 都要找线程缓存 `PoolThreadCache`，编解码时要拿线程本地的 `StringBuilder`、`CharsetEncoder`），一秒上千万次调用，探测与分支预测失败就变得可观。

## 二、FastThreadLocal：用下标代替哈希

<figure class="fig">
<svg viewBox="0 0 760 244" class="dg" role="img" aria-label="图 1：ThreadLocal 的哈希加线性探测，对比 FastThreadLocal 的数组下标直达">
<text class="ts" x="380" y="22" text-anchor="middle">同一次 get()：ThreadLocal 走哈希 + 探测，FastThreadLocal 走数组下标</text>
<rect class="bg" x="20" y="36" width="350" height="196" rx="9"/>
<text class="tb" x="195" y="54" text-anchor="middle" dominant-baseline="middle">JDK ThreadLocal</text>
<rect class="b1" x="40" y="70" width="130" height="44" rx="8"/>
<text class="ts" x="105" y="84" text-anchor="middle" dominant-baseline="middle">Thread</text>
<text class="ts" x="105" y="102" text-anchor="middle" dominant-baseline="middle">threadLocals</text>
<line class="l" x1="170" y1="92" x2="198" y2="92" marker-end="url(#arr)"/>
<rect class="b" x="200" y="70" width="150" height="44" rx="8"/>
<text class="ts" x="275" y="84" text-anchor="middle" dominant-baseline="middle">ThreadLocalMap</text>
<text class="ts" x="275" y="102" text-anchor="middle" dominant-baseline="middle">Entry[] 开放寻址</text>
<line class="l" x1="260" y1="114" x2="170" y2="138" marker-end="url(#arr)"/>
<rect class="b" x="40" y="140" width="50" height="32"/>
<rect class="b" x="90" y="140" width="50" height="32"/>
<rect class="b3" x="140" y="140" width="50" height="32"/>
<rect class="b3" x="190" y="140" width="50" height="32"/>
<rect class="b2" x="240" y="140" width="50" height="32"/>
<rect class="b" x="290" y="140" width="50" height="32"/>
<text class="ts" x="165" y="156" text-anchor="middle" dominant-baseline="middle">冲突</text>
<text class="ts" x="215" y="156" text-anchor="middle" dominant-baseline="middle">冲突</text>
<text class="ts" x="265" y="156" text-anchor="middle" dominant-baseline="middle">命中</text>
<text class="ts" x="195" y="194" text-anchor="middle" dominant-baseline="middle">hash &amp; (len−1) → 线性探测 → 比较 key</text>
<text class="ts" x="195" y="216" text-anchor="middle" dominant-baseline="middle">弱引用 key：stale entry 靠探测时顺带清理</text>
<rect class="bg" x="390" y="36" width="350" height="196" rx="9"/>
<text class="tb" x="565" y="54" text-anchor="middle" dominant-baseline="middle">Netty FastThreadLocal</text>
<rect class="b1" x="405" y="70" width="150" height="44" rx="8"/>
<text class="ts" x="480" y="84" text-anchor="middle" dominant-baseline="middle">FastThreadLocalThread</text>
<text class="ts" x="480" y="102" text-anchor="middle" dominant-baseline="middle">threadLocalMap 字段</text>
<line class="l" x1="555" y1="92" x2="573" y2="92" marker-end="url(#arr)"/>
<rect class="b" x="575" y="70" width="155" height="44" rx="8"/>
<text class="ts" x="652" y="84" text-anchor="middle" dominant-baseline="middle">InternalThreadLocalMap</text>
<text class="ts" x="652" y="102" text-anchor="middle" dominant-baseline="middle">indexedVariables 数组</text>
<line class="la" x1="652" y1="114" x2="590" y2="138" marker-end="url(#arr-a)"/>
<rect class="b" x="410" y="140" width="50" height="32"/>
<rect class="b" x="460" y="140" width="50" height="32"/>
<rect class="b" x="510" y="140" width="50" height="32"/>
<rect class="b2" x="560" y="140" width="50" height="32"/>
<rect class="b" x="610" y="140" width="50" height="32"/>
<rect class="b" x="660" y="140" width="50" height="32"/>
<text class="ts" x="435" y="156" text-anchor="middle" dominant-baseline="middle">删除表</text>
<text class="tm" x="485" y="156" text-anchor="middle" dominant-baseline="middle">v1</text>
<text class="tm" x="535" y="156" text-anchor="middle" dominant-baseline="middle">v2</text>
<text class="tm" x="585" y="156" text-anchor="middle" dominant-baseline="middle">v3</text>
<text class="ts" x="635" y="156" text-anchor="middle" dominant-baseline="middle">UNSET</text>
<text class="ts" x="685" y="156" text-anchor="middle" dominant-baseline="middle">…</text>
<text class="ts" x="565" y="194" text-anchor="middle" dominant-baseline="middle">构造时分配 index = 3 → indexedVariables[3]</text>
<text class="ts" x="565" y="216" text-anchor="middle" dominant-baseline="middle">一次数组下标访问；index 全局递增、永不回收</text>
</svg>
<figcaption>图 1：ThreadLocal 要哈希 + 线性探测，FastThreadLocal 凭构造时分到的 index 直接取数组元素</figcaption>
</figure>

机制拆开看：

1. **构造即分配 index。** `new FastThreadLocal<>()` 时调用 `InternalThreadLocalMap.nextVariableIndex()`，从一个全局 `AtomicInteger` 取号，终身不变。
2. **每个线程一个 `InternalThreadLocalMap`**，核心是 `Object[] indexedVariables`，初始 32 个槽，未赋值的槽是哨兵 `UNSET`；index 超过长度时按 2 的幂扩容。
3. **`get()` 路径**：`InternalThreadLocalMap.get()` → `indexedVariable(index)` → 不是 `UNSET` 就直接返回，否则调用 `initialValue()` 初始化。
4. **线程类型决定快慢。** 当前线程是 `FastThreadLocalThread` 时，map 就是线程对象上的一个字段（fastGet）；普通线程则退化为从一个 JDK `ThreadLocal<InternalThreadLocalMap>`（slowGet）里取——**先走一遍 JDK ThreadLocal 再查数组，反而比直接用 ThreadLocal 还慢一点**。Netty 的 `DefaultThreadFactory` 创建的就是 `FastThreadLocalThread`，所以 EventLoop 里是快路径。
5. **退出时清理。** 数组第 0 槽存放「本线程初始化过的 FastThreadLocal 集合」。`DefaultThreadFactory` 会用 `FastThreadLocalRunnable.wrap()` 包装任务，线程结束时在 finally 里调用 `FastThreadLocal.removeAll()`，逐个触发 `onRemoval(value)`——`PooledByteBufAllocator` 的 `PoolThreadLocalCache` 就靠这个钩子把线程缓存的内存归还给 Arena。

| 维度 | JDK `ThreadLocal` | Netty `FastThreadLocal` |
| --- | --- | --- |
| 定位方式 | 哈希 + 线性探测 | 构造时分配的 index，数组直达 |
| 在普通线程中 | 正常速度 | 多一层 JDK ThreadLocal 查找，略慢 |
| key 回收 | 弱引用，stale entry 延迟清理 | index 永不回收，数组只增不减 |
| 线程退出清理 | 无自动清理（线程池里易泄漏） | `FastThreadLocalRunnable` 包装后自动 `removeAll()` |
| 适用 | 通用 | 数量固定、`static final` 的热点线程变量 |

> [!WARNING] 不要按实例创建 FastThreadLocal
> index 全局递增且永不复用。如果每个连接 / 每个请求 `new` 一个 FastThreadLocal，100 万次之后 index 涨到 2^20，任何线程只要访问一次最新的变量，它的 `indexedVariables` 就要扩容到 1,048,576 个槽：开启压缩指针时约 4 MB / 线程，64 个线程就是 256 MB，而且永远不会缩回去。FastThreadLocal 只应声明为 `static final`。

## 三、Recycler：线程本地对象池

**解决什么问题。** Netty 内部有一批「每次 IO 都要创建、用完即弃」的小对象：`PooledByteBuf` 对象本身（内存来自 Arena，但包装对象也要分配）、`ChannelOutboundBuffer.Entry`、跨线程写时的 `WriteTask`。每秒几十万次分配会推高 Young GC 频率，Recycler 让它们在同一线程内反复使用。

用法（对外接口是 `ObjectPool`，`Recycler` 是其实现）：

```java
final class PooledMsg {
    private static final ObjectPool<PooledMsg> POOL = ObjectPool.newPool(PooledMsg::new);

    private final ObjectPool.Handle<PooledMsg> handle;
    long requestId;
    ByteBuf payload;

    private PooledMsg(ObjectPool.Handle<PooledMsg> handle) { this.handle = handle; }

    static PooledMsg newInstance(long id, ByteBuf payload) {
        PooledMsg m = POOL.get();          // 池里有就复用，没有就 new
        m.requestId = id;
        m.payload = payload;
        return m;
    }

    void recycle() {
        requestId = 0;
        payload = null;                    // 必须清空引用，否则池会帮你「持有」大对象
        handle.recycle(this);              // 回收后调用方不得再使用 this
    }
}
```

**结构（随版本变化，以所用版本源码为准）。** 较早的 4.1 版本用 `Stack` + `WeakOrderQueue`：本线程回收压栈，跨线程回收先放进按线程划分的 WeakOrderQueue，所属线程取对象时再「收割」。较新的 4.1.x 重写为每线程一个 `LocalPool`：

- 所属线程回收时先放进只有自己访问的 `batch`（`ArrayDeque`，容量为 `io.netty.recycler.chunkSize`，默认 32）；
- batch 满了或由其他线程回收时，放进所属线程的 MPSC 队列 `pooledHandles`，队列满了就直接丢弃；所属线程已结束则直接丢弃；
- `get()` 时 batch 为空就从 MPSC 队列批量 drain 一批过来。

关键参数：

| 参数 | 默认值 | 含义 |
| --- | --- | --- |
| `io.netty.recycler.maxCapacityPerThread` | 4096 | 每线程最多缓存的对象数；**设为 0 完全关闭池化**，`get()` 每次 `new` |
| `io.netty.recycler.ratio` | 8 | 新建对象中每 8 个只有 1 个带可回收 handle，防止池瞬间膨胀 |
| `io.netty.recycler.chunkSize` | 32 | 新实现中本线程 batch 的大小 |

**什么时候池化反而有害：**

1. **跨线程回收为主。** IO 线程分配、业务线程回收：每次回收都走 MPSC 队列（CAS），队列满了还会丢弃，命中率低、开销反而高于 TLAB 分配。现代 JVM 的 TLAB 分配一个小对象只是指针碰撞，几纳秒。
2. **持有时间长。** 池化对象晋升到老年代，被回收后仍被池引用，Old 区常驻；还会制造「老年代对象引用年轻代对象」的卡表开销。
3. **内存上限算一算**：32 个 EventLoop × 4096 个对象 × 每个连同其引用的数据约 1 KB = 128 MB，平时空闲也不释放。
4. **生命周期 bug 难查**：回收后继续使用（数据被下一个使用者改掉）或重复回收（新实现会抛 `IllegalStateException`，提示 recycled already），比 GC 下的 bug 隐蔽得多。

> [!TIP] 先测再决定
> 怀疑 Recycler 带来问题（老年代增长、MPSC 竞争热点）时，加 `-Dio.netty.recycler.maxCapacityPerThread=0` 对比一次压测：看 GC 日志里 Young GC 频率、Old 区增长与 p99。很多业务场景下关掉后吞吐几乎不变、内存更平稳。业务自定义对象**默认不要**接入 Recycler，除非 profiler 明确显示它是分配热点。

## 四、HashedWheelTimer：O(1) 的时间轮

**问题。** RPC 客户端每秒发 10 万请求，每个请求 3 秒超时，任一时刻有 30 万个待定超时；绝大多数会在到期前被取消（响应先到）。用 `ScheduledThreadPoolExecutor` 或 EventLoop 的优先队列，插入和取消都是 O(log n)，还伴随锁竞争；时间轮把插入降到 O(1)，取消也只是打标记。

**结构。** 一个长度为 `ticksPerWheel`（向上取整为 2 的幂）的桶数组，每个桶是一个双向链表；一个 worker 线程每 `tickDuration` 前进一格，处理当前桶。

- `newTimeout(task, delay, unit)`：计算截止时间 `deadline = nanoTime() + delay − startTime`，放进一个 MPSC 队列 `timeouts` 就返回——O(1)，不碰桶数组；
- worker 每个 tick：先处理被取消的任务，再把 `timeouts` 队列里的新任务（每 tick 最多 10 万个）分配进桶，然后处理当前桶；
- 分桶算法：`calculated = deadline / tickDuration`，`remainingRounds = (calculated − tick) / wheel.length`，桶下标 `= max(calculated, tick) & mask`；
- 处理桶时：`remainingRounds <= 0` 的到期执行，否则 `remainingRounds--` 留到下一圈。

| 构造参数 | 默认值 | 影响 |
| --- | --- | --- |
| `tickDuration` | 100 ms | 精度：最多晚约 1 个 tick；越小 worker 唤醒越频繁 |
| `ticksPerWheel` | 512 | 一圈 = 512 × 100 ms = 51.2 s；超过一圈的任务靠 rounds |
| `maxPendingTimeouts` | -1（不限） | 超过时 `newTimeout` 抛 `RejectedExecutionException` |

<figure class="fig">
<svg viewBox="0 0 760 300" class="dg" role="img" aria-label="图 2：时间轮上一个 70 秒超时的落桶与触发过程">
<text class="ts" x="380" y="22" text-anchor="middle">HashedWheelTimer：tickDuration = 100 ms，ticksPerWheel = 512，一圈 51.2 s</text>
<text class="ts" x="20" y="44">示意：16 格代表 512 个桶</text>
<circle class="b1" cx="190" cy="60" r="14"/>
<circle class="b" cx="232.1" cy="68.4" r="14"/>
<circle class="b" cx="267.8" cy="92.2" r="14"/>
<circle class="b" cx="291.6" cy="127.9" r="14"/>
<circle class="b" cx="300" cy="170" r="14"/>
<circle class="b" cx="291.6" cy="212.1" r="14"/>
<circle class="b3" cx="267.8" cy="247.8" r="14"/>
<circle class="b" cx="232.1" cy="271.6" r="14"/>
<circle class="b" cx="190" cy="280" r="14"/>
<circle class="b" cx="147.9" cy="271.6" r="14"/>
<circle class="b" cx="112.2" cy="247.8" r="14"/>
<circle class="b" cx="88.4" cy="212.1" r="14"/>
<circle class="b" cx="80" cy="170" r="14"/>
<circle class="b" cx="88.4" cy="127.9" r="14"/>
<circle class="b" cx="112.2" cy="92.2" r="14"/>
<circle class="b" cx="147.9" cy="68.4" r="14"/>
<text class="tm" x="190" y="60" text-anchor="middle" dominant-baseline="middle">0</text>
<text class="tm" x="300" y="170" text-anchor="middle" dominant-baseline="middle">128</text>
<text class="tm" x="267.8" y="247.8" text-anchor="middle" dominant-baseline="middle">188</text>
<text class="tm" x="190" y="280" text-anchor="middle" dominant-baseline="middle">256</text>
<text class="tm" x="80" y="170" text-anchor="middle" dominant-baseline="middle">384</text>
<line class="la" x1="190" y1="170" x2="190" y2="78" marker-end="url(#arr-a)"/>
<text class="ts" x="190" y="186" text-anchor="middle" dominant-baseline="middle">worker 线程</text>
<text class="ts" x="190" y="204" text-anchor="middle" dominant-baseline="middle">每 100 ms 走一格</text>
<text class="ta" x="290" y="266">槽 188（rounds=1）</text>
<rect class="b1" x="420" y="46" width="320" height="50" rx="8"/>
<text class="ts" x="580" y="62" text-anchor="middle" dominant-baseline="middle">newTimeout(task, 70, SECONDS)</text>
<text class="ts" x="580" y="82" text-anchor="middle" dominant-baseline="middle">先进 MPSC 队列 timeouts，O(1) 返回</text>
<line class="l" x1="580" y1="96" x2="580" y2="110" marker-end="url(#arr)"/>
<rect class="b2" x="420" y="112" width="320" height="50" rx="8"/>
<text class="ts" x="580" y="128" text-anchor="middle" dominant-baseline="middle">下一个 tick：搬进桶</text>
<text class="ts" x="580" y="148" text-anchor="middle" dominant-baseline="middle">槽 = 700 &amp; 511 = 188，rounds = (700 − 0) / 512 = 1</text>
<line class="l" x1="580" y1="162" x2="580" y2="176" marker-end="url(#arr)"/>
<rect class="b3" x="420" y="178" width="320" height="50" rx="8"/>
<text class="ts" x="580" y="194" text-anchor="middle" dominant-baseline="middle">tick 188（≈18.9 s）经过：rounds 1 → 0</text>
<text class="ts" x="580" y="214" text-anchor="middle" dominant-baseline="middle">tick 700（≈70.1 s）再经过：到期执行</text>
<line class="l" x1="580" y1="228" x2="580" y2="242" marker-end="url(#arr)"/>
<rect class="b5" x="420" y="244" width="320" height="44" rx="8"/>
<text class="ts" x="580" y="266" text-anchor="middle" dominant-baseline="middle">不会早到，最多晚约 1 个 tick（100 ms）</text>
</svg>
<figcaption>图 2：一个 70 秒超时在 512 槽时间轮上的落桶位置、圈数递减与最终触发时刻</figcaption>
</figure>

**单 worker 线程意味着什么。** 所有到期的 `TimerTask` 在同一个 worker 线程里**串行**执行。一个任务里做了 200 ms 的同步调用，后面所有到期任务都晚 200 ms；任务抛异常会被捕获并打 warn 日志，不会杀死 worker，但慢任务没有任何隔离。较新的 4.1.x 构造函数可以传入一个 `Executor` 用于执行任务（以所用版本源码为准），老版本只能在 TimerTask 里自己转交给线程池。

另外两个运维要点：

- **实例要共享。** 每个 `HashedWheelTimer` 一个线程和一个桶数组；同一 JVM 创建超过 64 个实例时 Netty 会打 ERROR 日志 `You are creating too many HashedWheelTimer instances`。按「每连接一个 timer」写就是典型反例。
- **`stop()` 返回未执行的 `Timeout` 集合**，停机时可以据此把挂起请求统一失败掉，而不是静默丢弃。

## 五、三种定时手段怎么选

| 维度 | `EventLoop.schedule()` | `HashedWheelTimer` | `IdleStateHandler` |
| --- | --- | --- | --- |
| 数据结构 | 优先队列（`DefaultPriorityQueue`） | 桶数组 + 链表 | 内部用 `ctx.executor().schedule()` |
| 插入 / 取消 | O(log n) / O(log n) | O(1) / O(1) 打标记 | 每个空闲周期一次 schedule |
| 执行线程 | Channel 所属 EventLoop | timer 的 worker 线程 | Channel 所属 EventLoop |
| 精度 | 较高（受 EventLoop 繁忙程度影响） | 一个 tick | 同 EventLoop |
| 典型用途 | 某个 Channel 的延迟动作、重连退避 | 海量请求级超时（RPC、会话过期） | 连接级读 / 写空闲检测 |

几条选型结论：

- **连接空闲检测用 `IdleStateHandler`**。它并不在每次读事件时取消再重建定时任务，而是记录 `lastReadTime`；定时任务到期时检查「距上次读已经过去多久」，没到就按剩余时间重新调度。所以 10 万连接、频繁读写的开销仍是每连接每个周期一次调度。详见 [心跳、重连与连接管理](#/reliability/heartbeat)。
- **请求级超时用共享的 `HashedWheelTimer`**。在途请求数十万级、绝大多数会被取消，O(1) 的优势最明显。
- **需要操作 Channel 的定时动作用 `EventLoop.schedule()`**。任务天然在 Channel 的线程里执行，不需要再切线程；而 timer 的回调要操作 Channel，最终还是会变成 EventLoop 的任务。

## 例子：70 秒超时到底什么时候触发

参数：`tickDuration = 100 ms`，`ticksPerWheel = 512`。worker 在第 `t` 个 tick 处理时的时刻为 `(t + 1) × 100 ms`（相对 timer 启动时刻）。

**场景 A：timer 刚启动（tick 0 之前）提交 70 s 超时。**

```text
deadline    = 70 s
calculated  = 70,000 ms / 100 ms = 700
rounds      = (700 − 0) / 512 = 1        （整数除法）
桶下标       = 700 & 511 = 188
tick 188 处理（≈ 18.9 s）：rounds 1 → 0，不执行
tick 700 处理（≈ 70.1 s）：rounds = 0 且 deadline ≤ 70.1 s → 执行
实际延迟 ≈ 70.1 s，比请求的 70 s 晚约 100 ms
```

**场景 B：timer 已运行，worker 处于 tick 300 时（≈ 30.05 s）提交 70 s 超时。**

```text
deadline    = 30.05 + 70 = 100.05 s
calculated  = floor(100,050 / 100) = 1000
rounds      = (1000 − 300) / 512 = 1
桶下标       = 1000 & 511 = 488
tick 488（≈ 48.9 s）：rounds 1 → 0
tick 1000（≈ 100.1 s）：执行 → 实际延迟 ≈ 70.05 s
```

规律：时间轮**不会提前触发**（桶的处理时刻总是 ≥ deadline），误差在 `[0, tickDuration]` 加上线程调度抖动之间。Windows 上 worker 的睡眠时间会按 10 ms 取整，误差还会略大。如果业务要求 ±10 ms 的超时精度，就把 tickDuration 调到 10 ms，代价是 worker 每秒唤醒 100 次。

## 深化：用一个共享时间轮管理 RPC 超时

```java
public final class PendingRequests {
    private static final HashedWheelTimer TIMER = new HashedWheelTimer(
            new DefaultThreadFactory("rpc-timeout", true), 10, TimeUnit.MILLISECONDS, 1024);

    private final ConcurrentMap<Long, CompletableFuture<Response>> pending = new ConcurrentHashMap<>();
    private final Executor bizExecutor;

    public PendingRequests(Executor bizExecutor) { this.bizExecutor = bizExecutor; }

    public CompletableFuture<Response> register(long id, long timeoutMs) {
        CompletableFuture<Response> f = new CompletableFuture<>();
        pending.put(id, f);
        Timeout t = TIMER.newTimeout(to -> {
            CompletableFuture<Response> p = pending.remove(id);
            if (p != null) {   // 只做最轻的事：摘掉并转交业务线程，绝不在 worker 里跑回调
                bizExecutor.execute(() -> p.completeExceptionally(new TimeoutException("rpc " + id)));
            }
        }, timeoutMs, TimeUnit.MILLISECONDS);
        f.whenComplete((r, e) -> t.cancel());     // 响应先到：O(1) 取消
        return f;
    }

    public void onResponse(long id, Response r) { // 在 EventLoop 线程调用
        CompletableFuture<Response> p = pending.remove(id);
        if (p != null) bizExecutor.execute(() -> p.complete(r));
    }
}
```

三个设计点：

1. **竞态由 `pending.remove(id)` 裁决**：超时任务和响应谁先 remove 成功谁生效，另一方拿到 null 直接返回，避免「既超时又成功」。
2. **回调不在 worker / EventLoop 线程里执行**：`CompletableFuture` 的依赖回调默认在完成它的线程执行，如果直接在 TimerTask 里 `completeExceptionally`，用户的 `thenApply` 就跑在 timer 线程上，一个慢回调拖慢全部超时。
3. **容量估算**：10 万 QPS × 3 s 超时 ≈ 30 万个在途 `Timeout`，每个对象连同链表指针约几十到一百字节，总计约 20～30 MB；tickDuration 10 ms、1024 槽，一圈 10.24 s，3 s 超时 rounds = 0，一次到位。

## 常见坑

1. **在普通线程池里用 FastThreadLocal 并期望更快**：非 `FastThreadLocalThread` 走 slowGet，比 JDK ThreadLocal 还多一跳；而且线程不会自动 `removeAll()`，和 ThreadLocal 一样会泄漏。
2. **非 static 的 FastThreadLocal**：index 永不回收，每个线程的数组只增不减。
3. **Recycler 对象回收后继续使用 / 重复回收**：数据被下一个使用者覆盖，或抛 `IllegalStateException`。
4. **回收前不清空字段**：池化对象长期持有 `ByteBuf`、大数组，变成隐性内存泄漏；`ByteBuf` 还可能因此不被 release。
5. **每个连接 new 一个 HashedWheelTimer**：线程数暴涨，超过 64 个实例时 Netty 打 ERROR 日志。
6. **TimerTask 里做阻塞 IO 或重计算**：单 worker 串行执行，后续所有超时一起推迟。
7. **期望时间轮毫秒级精确**：默认 100 ms 一个 tick，触发最多晚一个 tick。

## 自测题

> [!QUESTION] FastThreadLocal 为什么比 ThreadLocal 快？在什么情况下反而更慢？
> 它在构造时分配全局唯一 index，`get()` 在 `FastThreadLocalThread` 中直接按下标访问 `InternalThreadLocalMap.indexedVariables`，免去哈希与线性探测。在普通线程中它要先通过一个 JDK ThreadLocal 拿到 InternalThreadLocalMap，再查数组，多一跳，反而略慢。

> [!QUESTION] 为什么 FastThreadLocal 必须声明为 static final？
> index 由全局计数器递增分配且永不回收；按实例创建会让 index 无限增长，任何线程访问到大 index 时数组就要扩容到该长度，例如 2^20 个槽约 4 MB / 线程，且永不收缩。

> [!QUESTION] Recycler 在什么场景下有害？如何关闭？
> 跨线程回收为主（回收走 MPSC 队列、满了还丢弃）、对象持有时间长（晋升老年代并被池常驻）、对象大或数量多（每线程最多 4096 个常驻）时有害。用 `-Dio.netty.recycler.maxCapacityPerThread=0` 关闭，此时 `get()` 每次新建、`recycle()` 为空操作。

> [!QUESTION] tickDuration = 100 ms、512 槽的时间轮，在 tick 0 提交 70 s 超时，落在哪个桶、rounds 多少、何时触发？
> calculated = 700，rounds = 700 / 512 = 1，桶下标 = 700 & 511 = 188；tick 188（约 18.9 s）时 rounds 减为 0，tick 700（约 70.1 s）时触发，比 70 s 晚约 100 ms。

> [!QUESTION] 为什么 TimerTask 里不能做阻塞操作？
> HashedWheelTimer 只有一个 worker 线程，到期任务串行执行；一个任务阻塞 200 ms，后面所有到期任务都被推迟 200 ms，tick 推进也被拖住，超时整体失准。

> [!QUESTION] 10 万条长连接的空闲检测，用 IdleStateHandler 还是 HashedWheelTimer？为什么？
> 用 `IdleStateHandler`：它在 Channel 所属 EventLoop 上调度，触发后可直接操作 Channel；并且不在每次读写时取消重建任务，而是记录最近读写时间、到期时按剩余时间重新调度，开销是每连接每周期一次 schedule。HashedWheelTimer 更适合海量、大多会被取消的请求级超时。
