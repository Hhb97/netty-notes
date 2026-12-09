---
level: 进阶
tags: [直接内存, PooledByteBufAllocator, Arena, 容器, OOMKilled, 碎片]
summary: 池化分配器的分层与线程本地缓存、为什么高峰后直接内存不回落、容器里堆加堆外为什么会悄悄超限，以及 DirectMemory 上涨的排查顺序。
---

# 内存池、泄漏检测与直接内存

> [!ABSTRACT] 一句话版本
> - 池化分配器分层是 **Arena → Chunk → Page → Subpage**，线程首次分配时绑定一个 Arena，**之后不再改变**。
> - 高峰过后直接内存不回落、泄漏检测又没报告，多半是**线程本地缓存**还攥着，不是泄漏。
> - 容器里最常见的事故是 **OOMKilled 但 JVM 毫无错误日志**：`MaxDirectMemorySize` 不设时默认跟着 `-Xmx` 走，堆 + 堆外就已经顶满了。
> - Netty 自己记直接内存账，超了抛的是 `OutOfDirectMemoryError`，这个类名是定位的第一个线索。
> - 排查顺序是**先泄漏、再缓存、最后才是参数**；调大上限只会推迟事故。

> [!NOTE] 分工
> 本页讲**进程级的内存与排查**。
> 引用计数语义、派生缓冲、泄漏检测的四个级别与报告怎么读，见 [ByteBuf 深入](#/core/bytebuf)；写缓冲积压这一类"不是泄漏但在涨"的情况见 [写缓冲与背压](#/perf/backpressure)。

## 一、池化分配器的分层

```text
PoolArena  ──  PoolChunk  ──  Page  ──  Subpage
  按线程绑定      一大块连续内存    细分单位    小对象再细分
```

默认 `pageSize` 是 8 KB，`chunkSize` 由 `pageSize << maxOrder` 推出（4.1 的不同小版本调整过 `maxOrder` 的默认值，具体数值以所用版本源码为准）。Arena 的个数与 CPU 核数相关，同时受可用直接内存限制。

<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 1：池化内存的闭环，引用计数不归零就不会回到 Arena">
<text class="ts" x="380" y="24" text-anchor="middle">直接内存问题通常不是「内存不够」而是「没还回来」</text>
<rect class="b1" x="25" y="68" width="130" height="46" rx="9"/>
<rect class="b2" x="180" y="68" width="130" height="46" rx="9"/>
<rect class="b3" x="335" y="68" width="130" height="46" rx="9"/>
<rect class="b5" x="490" y="68" width="100" height="46" rx="9"/>
<rect class="b1" x="615" y="68" width="120" height="46" rx="9"/>
<line class="l" x1="155" y1="91" x2="180" y2="91" marker-end="url(#arr)"/>
<line class="l" x1="310" y1="91" x2="335" y2="91" marker-end="url(#arr)"/>
<line class="l" x1="465" y1="91" x2="490" y2="91" marker-end="url(#arr)"/>
<line class="l" x1="590" y1="91" x2="615" y2="91" marker-end="url(#arr)"/>
<text class="ts" x="90" y="82" text-anchor="middle" dominant-baseline="middle">请求到达</text>
<text class="ts" x="90" y="101" text-anchor="middle" dominant-baseline="middle">分配 ByteBuf</text>
<text class="ts" x="245" y="82" text-anchor="middle" dominant-baseline="middle">PooledAllocator</text>
<text class="ts" x="245" y="101" text-anchor="middle" dominant-baseline="middle">Arena/Chunk</text>
<text class="ts" x="400" y="82" text-anchor="middle" dominant-baseline="middle">业务处理</text>
<text class="ts" x="400" y="101" text-anchor="middle" dominant-baseline="middle">retain/release</text>
<text class="ts" x="540" y="82" text-anchor="middle" dominant-baseline="middle">引用计数=0</text>
<text class="ts" x="540" y="101" text-anchor="middle" dominant-baseline="middle">归还池</text>
<text class="ts" x="675" y="82" text-anchor="middle" dominant-baseline="middle">泄漏</text>
<text class="ts" x="675" y="101" text-anchor="middle" dominant-baseline="middle">计数&gt;0</text>
<rect class="bg" x="20" y="178" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="190" text-anchor="middle" dominant-baseline="middle">先查泄漏报告 · 再看 MaxDirectMemorySize · 最后看容器限制</text>
</svg>
<figcaption>图 1：池化内存的闭环，引用计数不归零就不会回到 Arena</figcaption>
</figure>

## 二、线程本地缓存：高峰后不回落的常见原因

分配器前面还有一层**线程本地缓存**：buffer 被 release 之后，不是立刻还给 Arena，而是先进当前线程的缓存，下次同线程分配同 size class 时直接复用——这样能避开 Arena 上的锁竞争。

两个要记住的性质：

1. **线程首次分配时绑定一个 Arena，之后不再改变。** 绑定的依据是"当前使用者最少的那个"，但这是**一次性**决策，线程生命周期内不会重新平衡。
2. **线程本地缓存要等线程退出才整体归还。**

于是一个很典型的现象出现了：

> 流量高峰过去了，QPS 掉回来了，但 `DirectMemory` 使用量一直停在高位；同时泄漏检测一条报告都没有。

这**不是泄漏**，是缓存。常见诱因是用了一个会伸缩的业务线程池——高峰时创建的线程各自绑定 Arena、各自攒了一堆缓存，高峰过后线程还在池子里挂着没退出，缓存也就一直留着。

对策不是调参数，是**改线程模型**：业务线程池用固定大小而不是弹性伸缩，让线程数量稳定下来。这样缓存总量有上界、可预测，比调 `maxCachedBufferCapacity` 这类参数有效得多。

## 三、直接内存的上限在哪

```bash
-XX:MaxDirectMemorySize=1g
```

**不设的话，它默认约等于 `-Xmx`。** 这个默认值是绝大多数容器内存事故的起点。

<figure class="fig">
<svg viewBox="0 0 760 250" class="dg" role="img" aria-label="图 2：容器限额里堆与直接内存各占一块，默认配置下两者之和就能顶满">
<text class="th" x="380" y="52" text-anchor="middle">容器限额 2 GB</text>
<rect class="bg" x="40" y="70" width="680" height="80" rx="10"/>
<rect class="b1" x="56" y="86" width="220" height="48" rx="8"/>
<text class="ts" x="166" y="110" text-anchor="middle" dominant-baseline="middle">堆 -Xmx 1g</text>
<rect class="b3" x="284" y="86" width="220" height="48" rx="8"/>
<text class="ts" x="394" y="110" text-anchor="middle" dominant-baseline="middle">直接内存 默认≈1g</text>
<rect class="b2" x="512" y="86" width="90" height="48" rx="8"/>
<text class="ts" x="557" y="110" text-anchor="middle" dominant-baseline="middle">元空间</text>
<rect class="b5" x="610" y="86" width="94" height="48" rx="8"/>
<text class="ts" x="657" y="110" text-anchor="middle" dominant-baseline="middle">线程栈等</text>
<line class="la" x1="394" y1="134" x2="394" y2="160" marker-end="url(#arr-a)"/>
<text class="ta" x="394" y="176" text-anchor="middle">没显式设上限时默认跟 -Xmx 走</text>
<rect class="bg" x="40" y="196" width="680" height="36" rx="9"/>
<text class="ts" x="380" y="214" text-anchor="middle" dominant-baseline="middle">堆 + 直接内存就可能已经顶满，再加元空间和线程栈必然超限</text>
</svg>
<figcaption>图 2：JVM 按容器限额算了堆，却没人替直接内存留位置</figcaption>
</figure>

Netty 自己维护一个直接内存计数器，超过上限时抛 **`OutOfDirectMemoryError`**。看到这个类名就能确定两件事：问题出在堆外，而且是 Netty 这条路径上的——比笼统的 `OutOfMemoryError` 信息量大得多。

## 四、容器里的 OOMKilled

现代 JVM 默认开启容器感知，会按 cgroup 限额去算**堆**的大小。但它**不会**替直接内存留位置。于是在一个 2 GB 限额的容器里：

```text
JVM 按比例算出 -Xmx ≈ 1 GB
MaxDirectMemorySize 没设 → 默认 ≈ 1 GB
堆(1G) + 堆外(1G) + 元空间 + 线程栈 + code cache  >  2 GB
```

结果是进程被内核 OOM Killer 杀掉，**JVM 侧一条日志都没有**——没有 `OutOfMemoryError`，没有堆转储，只有一个退出码 137。这类故障最难受的地方就是"什么线索都没留下"。

容器里的三条配置纪律：

- **`-XX:MaxDirectMemorySize` 必须显式设**，不要依赖默认值；
- **堆 + 堆外 + 元空间 + 线程栈之和，要留出 20% 以上余量**给 JVM 自身和 native 分配；
- **把直接内存用量做成指标**，和 QPS、连接数放在同一张图上看——三条线的关系能直接告诉你是泄漏还是正常增长。

> [!TIP] 退出码 137 就是被 OOM Killer 杀了
> `kubectl describe pod` 里的 `Reason: OOMKilled` 和退出码 137 是同一件事。看到它就别再翻 GC 日志了，直接去算内存账。

## 五、排查顺序

顺序错了会浪费很多时间。按这个来：

| 步骤 | 看什么 | 结论 |
| --- | --- | --- |
| 1 | 泄漏检测报告 | 有 `LEAK:` → 代码漏了 release，按 `Created at` 定位 |
| 2 | 高峰后是否回落 | 不回落但无泄漏 → 线程本地缓存，查线程模型 |
| 3 | `isWritable()` / 写缓冲指标 | 持续不可写 → 是积压不是泄漏，见[背压](#/perf/backpressure) |
| 4 | `MaxDirectMemorySize` 与容器限额 | 算总账，确认有没有超配 |

**调大 `MaxDirectMemorySize` 永远不在第一步。** 如果真是泄漏，调大只是把 OOM 从周二推到周四；更糟的是，它可能让进程从"有 `OutOfDirectMemoryError` 可查"变成"被 OOMKilled 什么都查不到"。

## 六、把内存用量变成指标

上面的排查顺序全建立在"你能看到数"的前提上。Netty 自带的 metric 就够用，不需要额外 agent：

```java
PooledByteBufAllocatorMetric m = PooledByteBufAllocator.DEFAULT.metric();
gauge("netty.direct.used",  m::usedDirectMemory);     // Netty 这条路径的实际占用
gauge("netty.heap.used",    m::usedHeapMemory);
gauge("netty.threadcaches", m::numThreadLocalCaches); // 线程本地缓存的数量
```

第三个指标常被忽略，但它正是第二节那类问题的**直接证据**：`numThreadLocalCaches` 跟着线程数一起涨、高峰后不回落，就说明内存被缓存攥着而不是漏了。

想看得更细，每个 Arena 都能单独取数：

```java
for (PoolArenaMetric a : m.directArenas()) {
    // numActiveBytes() 当前活跃字节
    // numAllocations() / numDeallocations() 分配与归还次数
}
```

两个计数的**差值持续扩大**，是泄漏的早期信号——比等到 `OutOfDirectMemoryError` 早得多。各 Arena 之间 `numActiveBytes()` 差距悬殊，则指向线程与 Arena 的绑定不均。

还有一种情况是上面这些数都正常，但容器看到的 RSS 还在涨。这时候要把视野拉到整个进程：

```bash
# 启动加上
-XX:NativeMemoryTracking=summary
# 运行时查看
jcmd <pid> VM.native_memory summary
```

NMT 能把元空间、线程栈、code cache、GC 结构这些**非堆非 Netty** 的部分分开列出来。它对 Netty 直接内存的归类不一定准确（Netty 走的是 `Unsafe` 分配），所以分工是：**Netty buffer 的账以 allocator metric 为准，其余部分看 NMT**。两边加起来还对不上容器 RSS，剩下的通常是 glibc 的 malloc arena——那是另一个话题了。

> [!TIP] 先埋点，再出事
> 这些指标要在平时就埋好。等到线上告警了才临时加代码、重新发版，一次重启内存就归零了，现场也就没了。

## 例子：一次 DirectMemory 上涨的定位

```text
现象：DirectMemory 每天涨 200 MB，重启归零，一周后触发告警
```

按顺序走一遍：

```text
① 开 paranoid 压测 2 小时 → 0 条 LEAK 报告        → 排除代码泄漏
② 压测停止后观察 10 分钟   → 内存不回落            → 怀疑缓存或积压
③ 看写缓冲指标             → isWritable 常年 true  → 排除积压
④ 看线程数                 → 业务线程池从 8 涨到 120 → 命中

根因：业务线程池用了弹性配置（core=8, max=200, 队列很小），
      高峰期创建的线程长期不退出，每条线程都攥着一份本地缓存。

修复：线程池改成固定 32，直接内存稳定在 400 MB 不再增长。
```

这个过程里最关键的一步是 **②**：压测停止后内存不回落，但泄漏检测又干净——这个组合几乎只指向缓存一种可能。如果一上来就去调 `MaxDirectMemorySize`，会在错误的方向上耗掉好几天。

## 深化：碎片——空闲很多却分配失败

还有一类现象更隐蔽：统计显示 Arena 里有大量空闲，但分配一个较大的 buffer 却失败了。

原因是**分配粒度**。池化分配器按 size class 分桶，一块 Chunk 被切成很多 Page 用掉之后，剩下的空闲可能全是零散的小块，拼不出一段连续的大空间。此时"总空闲 500 MB"和"能否分配 1 MB 连续内存"完全是两回事。

容易触发的两种使用模式：

- **buffer 大小分布极不均匀**。绝大多数是 100 字节，偶尔来一个 2 MB，后者几乎总要新开 Chunk；
- **长生命周期 buffer 混在短生命周期里**。一个长期不释放的 buffer 会把它所在的整个 Chunk 钉住，哪怕这块 Chunk 上其它部分早就空了。

对应的做法：

1. **先看大小分布，再谈参数。** 把实际分配的 buffer 大小打成直方图，这一步往往直接指出问题——比如发现有一批本不该存在的超大 buffer。
2. **把长生命周期的 buffer 从池里拿出来。** 需要跨请求缓存的数据，用非池化 buffer 或干脆复制到堆内，别让它钉住 Chunk。
3. **`maxOrder` / `pageSize` 这类参数放到最后。** 它们能改变分配粒度，但代价是全局的；在使用模式本身有问题时调参数，只是换一种方式失败。

> [!TIP] 用 `-Dio.netty.noPreferDirect=true` 做一次对照
> 怀疑问题出在堆外时，临时强制用堆内 buffer 跑一轮。如果现象消失，说明确实在直接内存这条路径上；如果照样涨，那问题在别处。这个开关只用于排查，不要带到生产。

## 常见坑

1. **泄漏检测长期开 `paranoid`**
   现象：吞吐明显低于预期，CPU 偏高。
   原因：它对每次分配都记录栈。
   修复：生产用 `simple`，定位时才临时提级。

2. **只调大 `MaxDirectMemorySize` 不查泄漏**
   现象：OOM 从每周一次变成每两周一次。
   原因：未释放的 buffer 仍然不会归还。
   修复：按排查顺序先确认是不是泄漏。

3. **容器里不设堆外上限**
   现象：Pod 被 OOMKilled，退出码 137，JVM 无任何日志。
   原因：默认值约等于 `-Xmx`，堆加堆外就超了容器限额。
   修复：显式设 `-XX:MaxDirectMemorySize` 并留 20% 余量。

4. **把线程本地缓存当成泄漏查**
   现象：查了很久找不到漏 release 的代码。
   原因：高峰后不回落是缓存行为，不是泄漏。
   修复：先看线程数曲线，固定业务线程池大小。

5. **长生命周期 buffer 用池化分配**
   现象：空闲统计很高但大 buffer 分配失败。
   原因：它把整个 Chunk 钉住了。
   修复：跨请求缓存的数据用非池化 buffer 或复制到堆内。

6. **跨线程传递 buffer 不 retain**
   现象：偶发乱码或引用计数异常。
   原因：原线程释放后内存被重新分配。
   修复：见 [ByteBuf 深入](#/core/bytebuf)。

## 自测题

> [!QUESTION] 池化分配器的分层是什么？线程和 Arena 怎么绑定？
> Arena → Chunk → Page → Subpage。线程首次分配时绑定一个当时使用者最少的 Arena，这是一次性决策，线程生命周期内不会重新平衡。

> [!QUESTION] 高峰过后直接内存不回落，但泄漏检测没报告，最可能是什么？
> 线程本地缓存。buffer 被 release 后先进线程缓存而不是直接还给 Arena，而缓存要等线程退出才整体归还。常见诱因是弹性伸缩的业务线程池。

> [!QUESTION] 容器里为什么会 OOMKilled 却没有任何 JVM 日志？
> JVM 按 cgroup 限额算堆，但不替直接内存留位置；`MaxDirectMemorySize` 不设时默认约等于 `-Xmx`，堆加堆外就顶满了限额，进程被内核杀掉，退出码 137，JVM 侧来不及产生任何错误。

> [!QUESTION] `OutOfDirectMemoryError` 这个类名说明了什么？
> 问题出在堆外，且是 Netty 这条分配路径上的——Netty 自己维护直接内存计数器并在超限时抛出它。比笼统的 `OutOfMemoryError` 信息量大得多。

> [!QUESTION] 直接内存上涨的排查顺序是什么？
> 先看泄漏报告，再看高峰后是否回落（不回落无泄漏 → 缓存），再看写缓冲指标排除积压，最后才算参数与容器限额的总账。调大上限永远不是第一步。

> [!QUESTION] "空闲很多却分配失败"是怎么回事？
> 碎片。分配按 size class 分桶，空闲可能全是零散小块，拼不出连续的大空间。常见诱因是 buffer 大小分布极不均匀，或长生命周期 buffer 钉住了整块 Chunk。
