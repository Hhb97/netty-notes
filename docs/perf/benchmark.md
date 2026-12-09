---
level: 进阶
tags: [压测, 基准测试, 火焰图, 协调遗漏, p99, async-profiler]
summary: 压测的三条纪律、从指标到火焰图的定位链路、Netty 特有的几个观察点，以及闭环压测为什么会让你的 p99 严重失真。
---

# 性能瓶颈定位与基准测试

> [!ABSTRACT] 一句话版本
> - 没有基线的优化是猜测：机器、JDK、参数、连接数、消息大小分布都要固定并记录。
> - **闭环压测会严重低估 p99**——服务端卡顿期间客户端压根没发请求，最慢的那批样本从未存在过。
> - 定位链路是固定的：指标 → `top -H` 找热点线程 → async-profiler 抓栈 → 火焰图 → 单点改动。
> - Netty 服务要额外看三件事：各 EventLoop 的 CPU 是否均衡、`pendingTasks()`、`isWritable()` 的翻转频率。
> - 每次只改一个变量，否则结果无法归因。

> [!NOTE] 分工
> 本页讲**怎么测、怎么定位**。
> 测出来是内存问题往下看 [内存池、泄漏检测与直接内存](#/perf/memory)；是积压问题看 [写缓冲与背压](#/perf/backpressure)；是线程问题看 [业务线程隔离](#/perf/threading)。

## 一、三条纪律

**① 预热到稳定态再取数。** JIT 编译、内存池预热、连接池建立都需要时间。至少跑够 1～2 分钟、或等到吞吐和延迟曲线都平了再开始记录。冷启动前 30 秒的数据直接丢掉。

**② 施压端和服务端分开部署。** 同机压测时两者抢 CPU，测出来的是"两个进程打架"的结果。如果条件所限必须同机，至少用 `taskset` 把它们绑到不同的核上，并在报告里注明这个限制。

**③ 记录完整的配置快照。** 包括 JDK 版本与厂商、JVM 参数、Netty 版本、连接数、消息大小分布、是否开 TLS。一次测试如果同事复现不出来，这个数字就没有价值。

> [!CAUTION] 施压端自己先成为瓶颈
> 单机施压端很容易在几万 QPS 上撞到自己的上限——线程不够、连接数受端口限制、GC 卡顿。**每次压测都要同时观察施压端的 CPU 和延迟**，它的 CPU 打满时，测的就是施压端而不是服务端了。

## 二、先看哪些指标

<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 1：从指标到火焰图再到单点改动的定位闭环">
<text class="ts" x="380" y="24" text-anchor="middle">没有基线的优化就是猜测</text>
<rect class="b1" x="25" y="70" width="140" height="46" rx="9"/>
<rect class="b2" x="190" y="70" width="140" height="46" rx="9"/>
<rect class="b3" x="355" y="70" width="140" height="46" rx="9"/>
<rect class="b5" x="520" y="70" width="100" height="46" rx="9"/>
<rect class="b1" x="645" y="70" width="90" height="46" rx="9"/>
<line class="l" x1="165" y1="93" x2="190" y2="93" marker-end="url(#arr)"/>
<line class="l" x1="330" y1="93" x2="355" y2="93" marker-end="url(#arr)"/>
<line class="l" x1="495" y1="93" x2="520" y2="93" marker-end="url(#arr)"/>
<line class="l" x1="620" y1="93" x2="645" y2="93" marker-end="url(#arr)"/>
<text class="ts" x="95" y="84" text-anchor="middle" dominant-baseline="middle">压测设计</text>
<text class="ts" x="95" y="103" text-anchor="middle" dominant-baseline="middle">预热 / 固定配置</text>
<text class="ts" x="260" y="84" text-anchor="middle" dominant-baseline="middle">指标采集</text>
<text class="ts" x="260" y="103" text-anchor="middle" dominant-baseline="middle">CPU / p99 / 队列</text>
<text class="ts" x="425" y="84" text-anchor="middle" dominant-baseline="middle">线程定位</text>
<text class="ts" x="425" y="103" text-anchor="middle" dominant-baseline="middle">top -H</text>
<text class="ts" x="570" y="84" text-anchor="middle" dominant-baseline="middle">火焰图</text>
<text class="ts" x="570" y="103" text-anchor="middle" dominant-baseline="middle">async-profiler</text>
<text class="ts" x="690" y="84" text-anchor="middle" dominant-baseline="middle">单点改动</text>
<text class="ts" x="690" y="103" text-anchor="middle" dominant-baseline="middle">逐项验证</text>
<rect class="bg" x="20" y="178" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="190" text-anchor="middle" dominant-baseline="middle">CPU 用户态 vs 内核态 · p99 · DirectMemory · 每次只改一项</text>
</svg>
<figcaption>图 1：从指标到火焰图再到单点改动的定位闭环</figcaption>
</figure>

| 现象 | 通常说明 | 下一步 |
| --- | --- | --- |
| CPU 用户态高 | 编解码、序列化或业务逻辑重 | 抓火焰图看具体方法 |
| CPU 内核态高 | syscall 多、上下文切换频繁 | 看写出批量、`writev` 次数 |
| p99 高但 CPU 低 | 锁竞争、下游阻塞或 GC 停顿 | 看 GC 日志、`jstack` 抓阻塞点 |
| DirectMemory 持续涨 | 泄漏或写缓冲积压 | 见[内存排查](#/perf/memory) |
| 吞吐上不去但资源都不满 | 多半是队列或水位线卡住了 | 看 `pendingTasks` 与 `isWritable` |

最后一行是 Netty 服务特有的情况，也最容易被忽略——CPU、内存、网络看起来都很闲，但吞吐就是上不去，原因往往在某个队列或开关上。

## 三、Netty 特有的三个观察点

通用的 CPU / 延迟指标之外，这三个只在 Netty 服务上有意义：

**① 各 EventLoop 线程的 CPU 是否均衡。** `top -H` 看 `nioEventLoopGroup-*` 这些线程。如果只有一两条满载、其余空闲，问题是**连接分布**不是线程数——加线程完全无效，原因见 [Reactor 线程模型](#/core/reactor)。

**② `pendingTasks()`。** 每个 EventLoop 的待执行任务数。持续大于 0 说明这条线程已经追不上投递速度，通常意味着有人在 EventLoop 上做了不该做的事。

**③ `isWritable()` 的翻转频率。** 频繁翻转说明写缓冲常年贴着高水位，此时提升吞吐的办法是查下游或调水位线，而不是加线程（见 [写缓冲与背压](#/perf/backpressure)）。

> [!TIP] 健康的 EventLoop 栈长什么样
> `jstack` 里空闲的 EventLoop 应该停在 epoll/select 等待上。停在业务代码里就是阻塞，停在 `Unsafe.park` 多半是锁等待或 Future 阻塞——两者都不该出现在 EventLoop 线程上。

## 四、火焰图：`cpu` 和 `wall` 抓的不是一回事

```bash
# CPU 采样：谁在烧 CPU
./profiler.sh -d 60 -e cpu -f cpu.html <pid>

# 墙钟采样：谁在耗时间（包括阻塞、等锁、等 IO）
./profiler.sh -d 60 -e wall -t -f wall.html <pid>
```

这两个选项对应两类完全不同的问题，选错了会什么都看不到：

| 现象 | 该用 | 原因 |
| --- | --- | --- |
| CPU 高 | `-e cpu` | 要找的就是在消耗 CPU 的方法 |
| **p99 高但 CPU 低** | **`-e wall`** | 线程阻塞时**不消耗 CPU**，CPU 采样里根本不出现 |
| 不确定 | 两个都抓 | 对比着看最快 |

第二行是 Netty 服务最常见的情况，也是最容易卡住的一步：某个 Handler 里调了一次同步 HTTP，EventLoop 线程阻塞 50 ms——这段时间它一点 CPU 都不占，`-e cpu` 的火焰图上**完全看不见**。只有墙钟采样才会把它显示成一根又宽又高的柱子。

加 `-t` 按线程拆分同样重要。Netty 进程里 EventLoop 线程和业务线程池混在一起，不拆分的话两者的栈会叠加成一团，看不出到底是谁慢。拆开之后直接看 `nioEventLoopGroup-*` 那几根：

- 栈停在 `epollWait` / `select` → 健康，线程在等事件；
- 栈停在业务方法、`Unsafe.park`、`SocketInputStream.read` → 有人阻塞了 EventLoop，这就是答案。

> [!TIP] 火焰图要在稳定态抓
> 预热没完就开始采样，会抓到一大片 JIT 编译和类加载的栈，把真正的热点淹掉。等吞吐曲线平了再抓，采样时长 30～60 秒。

## 五、每次只改一个变量

吞吐和延迟经常是矛盾的：批量写能提高吞吐，但会增加单条消息的延迟。所以**先明确 SLO 再优化**，否则你不知道自己该往哪边调。

同时改线程数、缓冲大小和批大小，结果就无法归因——提升了不知道是哪一项的功劳，退化了也不知道该回滚哪个。固定基线，逐项对比，每项都记录。

## 例子：一次定位记录

```text
基线：1000 长连接，64B 消息，QPS 5 万，p99 8 ms，CPU 40%
现象：QPS 加到 8 万后 p99 升到 80 ms，CPU 70% 且以用户态为主

① top -H        → 8 条 EventLoop 线程 CPU 均衡，各约 60%
                  （排除连接分布不均）
② pendingTasks  → 持续为 0
                  （排除任务积压）
③ async-profiler → 35% JSON 序列化，20% ByteBuf.writeBytes，
                   12% GC
④ GC 日志        → Young GC 频率从 2/s 升到 15/s

结论：瓶颈在序列化本身——它同时贡献了 CPU 占用和 GC 压力。
措施：换 Protobuf，复用输出缓冲。线程数不动。
复测：QPS 8 万时 p99 回到 11 ms，CPU 52%
```

这份记录的价值在于**它排除了什么**。①②两步各花不到五分钟，却直接排掉了"加线程"和"调队列"这两个最容易误入的方向。没有这两步，很可能第一反应就是把 Worker 线程从 8 调到 16，然后发现毫无变化。

## 深化：协调遗漏——你的 p99 可能是假的

这是压测里最隐蔽、也最常见的错误。

大多数压测工具默认是**闭环**的：每个压测线程发一个请求，**等响应回来**，再发下一个。听起来很自然，但它有一个致命后果——**服务端卡顿的时候，客户端也跟着停了**。

<figure class="fig">
<svg viewBox="0 0 760 240" class="dg" role="img" aria-label="图 2：闭环压测在服务端卡顿期间停止发送，慢样本因此从未被记录">
<text class="ts" x="40" y="48">① 闭环：等响应才发下一个</text>
<rect class="b2" x="40" y="60" width="100" height="34" rx="8"/>
<text class="ts" x="90" y="77" text-anchor="middle" dominant-baseline="middle">正常</text>
<rect class="b4" x="150" y="60" width="240" height="34" rx="8"/>
<text class="ts" x="270" y="77" text-anchor="middle" dominant-baseline="middle">服务端卡顿 100ms</text>
<rect class="b2" x="400" y="60" width="100" height="34" rx="8"/>
<text class="ts" x="450" y="77" text-anchor="middle" dominant-baseline="middle">正常</text>
<rect class="b" x="510" y="60" width="210" height="34" rx="8"/>
<text class="tb" x="615" y="77" text-anchor="middle" dominant-baseline="middle">只记到 3 个样本</text>
<text class="ts" x="40" y="138">② 开环：按固定速率发</text>
<rect class="b2" x="40" y="150" width="100" height="34" rx="8"/>
<text class="ts" x="90" y="167" text-anchor="middle" dominant-baseline="middle">正常</text>
<rect class="b3" x="150" y="150" width="240" height="34" rx="8"/>
<text class="ts" x="270" y="167" text-anchor="middle" dominant-baseline="middle">持续发送 → 全部排队</text>
<rect class="b2" x="400" y="150" width="100" height="34" rx="8"/>
<text class="ts" x="450" y="167" text-anchor="middle" dominant-baseline="middle">正常</text>
<rect class="b" x="510" y="150" width="210" height="34" rx="8"/>
<text class="tb" x="615" y="167" text-anchor="middle" dominant-baseline="middle">记到上百个慢样本</text>
<rect class="bg" x="40" y="196" width="680" height="32" rx="9"/>
<text class="ts" x="380" y="212" text-anchor="middle" dominant-baseline="middle">闭环压测会把卡顿期的慢请求整段漏掉，p99 因此被严重低估</text>
</svg>
<figcaption>图 2：没发出去的请求不会被统计，于是最该被看见的那批延迟消失了</figcaption>
</figure>

算一笔账就很清楚。假设服务端每秒卡顿 100 ms（一次 Full GC），其余时间每个请求 1 ms：

- **闭环**：卡顿期间这条线程只有 1 个请求在等，它记录到一个 100 ms 的样本；其余 900 ms 里记录了 900 个 1 ms 的样本。于是 p99 算出来大约是 **1 ms**——因为 100 ms 那个样本只占 1/901，连 p99 都进不去。
- **真实情况**：如果请求按固定速率到达，卡顿期间会堆积 100 个请求，它们的延迟从 1 ms 一直分布到 100 ms。真实的 p99 应该在 **几十毫秒**。

**两个数字差了一个数量级，而闭环压测给出的是乐观的那个。** 这就是协调遗漏（coordinated omission）：压测客户端"配合"了服务端的卡顿，于是最该被记录的那批慢请求从来没有发生过。

怎么避免：

1. **用开环压测工具**，或开启工具的固定速率模式（很多工具里叫 `--rate` / constant throughput）；
2. **按"请求本该发出的时间"算延迟**，而不是"实际发出的时间"。支持这个修正的工具通常会明确提到 coordinated omission；
3. **和生产现象对账**。压出来 p99 = 2 ms 而线上实测 50 ms，别急着怀疑线上，先回头检查压测模型。

> [!NOTE] 长连接推送服务更要注意
> 推送是天然开环的——消息该发就发，不等对端确认。用闭环模型压一个开环服务，测出来的数字和线上几乎没有关系。

## 常见坑

1. **施压端和服务端同机**
   现象：QPS 上不去，两边 CPU 都不满。
   原因：互相抢 CPU 和中断。
   修复：分机部署，或至少 `taskset` 绑不同核并注明限制。

2. **没预热直接取数**
   现象：同样的配置，两次测试结果差一倍。
   原因：JIT 未编译完、内存池未预热。
   修复：跑够 1～2 分钟，曲线平了再记录。

3. **用闭环压测得出 p99**
   现象：压测 p99 很漂亮，上线后延迟告警不断。
   原因：协调遗漏，卡顿期的慢样本从未产生。
   修复：改用固定速率模式，或用能修正协调遗漏的工具。

4. **同时改多个参数**
   现象：性能变了，但说不清是哪一项的作用。
   原因：没有控制变量。
   修复：固定基线，逐项改、逐项记录。

5. **只看平均延迟**
   现象：平均 3 ms，用户却在抱怨慢。
   原因：平均值被大量快请求稀释了。
   修复：看 p99 / p999，并和超时阈值对照。

6. **忘了观察施压端自身**
   现象：吞吐曲线在某个点之后平掉。
   原因：施压端先到了瓶颈。
   修复：每次压测都同时看施压端的 CPU 与延迟。

## 自测题

> [!QUESTION] 压测前要固定并记录哪些条件？
> 机器与部署方式、JDK 版本与厂商、JVM 参数、Netty 版本、连接数、消息大小分布、是否开 TLS，并保证预热到稳定态。复现不出来的数字没有价值。

> [!QUESTION] 什么是协调遗漏？它会让 p99 偏高还是偏低？
> 闭环压测中客户端要等响应才发下一个请求，服务端卡顿时客户端也停了，那批最慢的请求根本没产生。p99 被严重**低估**，可能差一个数量级。

> [!QUESTION] CPU 内核态高和用户态高分别指向什么？
> 内核态高通常是 syscall 多、上下文切换频繁，查写出批量；用户态高更可能是编解码、序列化或业务逻辑重，抓火焰图看具体方法。

> [!QUESTION] Netty 服务要额外看哪三个指标？
> 各 EventLoop 线程的 CPU 是否均衡（不均衡是连接分布问题，加线程无效）、`pendingTasks()`（追不上投递速度）、`isWritable()` 的翻转频率（常年贴着高水位）。

> [!QUESTION] 为什么延迟要看 p99 而不是平均值？
> 平均值会被大量快请求稀释。尾部延迟才决定超时率和用户体验，而且它通常是 GC、锁竞争、队列积压这些真实问题的唯一外在表现。

> [!QUESTION] 一份好的定位记录，价值主要在哪？
> 在于它记录了**排除了什么**。先用几分钟排掉"加线程""调队列"这类容易误入的方向，剩下的火焰图结论才可信。
