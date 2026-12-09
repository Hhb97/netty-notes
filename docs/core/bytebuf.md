---
level: 进阶
tags: [ByteBuf, 引用计数, 派生缓冲, 内存泄漏, leakDetection]
summary: 两个指针切出四个区、派生缓冲共享的到底是什么、release 责任归谁，以及泄漏检测的四个级别怎么选、报告怎么读。
---

# ByteBuf 深入：引用计数与内存视图

> [!ABSTRACT] 一句话版本
> - 两个指针把缓冲切成四段：已读、可读、可写、可扩容；所有读写都只是**移动指针**，不拷贝数据。
> - `slice()` / `duplicate()` 与原 buffer **共享同一块内存和同一个引用计数**，只是指针独立——这是最常见的泄漏与崩溃来源。
> - inbound 消息由**最后一个消费它的人** release；outbound 消息写进 Netty 后由 Netty 负责。自己 `retain()` 过的必须配对 `release()`。
> - 忘记 release 会让堆外内存只涨不降，重复 release 会抛 `IllegalReferenceCountException`——两种症状完全不同。
> - 泄漏检测分四级，`PARANOID` 开销大只适合压测窗口，生产用 `SIMPLE` 做抽样。

> [!NOTE] 分工
> 本页讲**单个 ByteBuf 的语义**：指针、派生、引用计数、泄漏定位。
> 池化分配器的内部结构（Arena / Chunk / Page）、直接内存参数与碎片问题，见 [内存池、泄漏检测与直接内存](#/perf/memory)；跨 Handler 传递时的所有权约定，见 [Handler 生命周期](#/core/handler-lifecycle)。

## 一、两个指针，四个区

```text
0 ────── readerIndex ────── writerIndex ────── capacity ────── maxCapacity
   已读区        可读区            可写区           可扩容区
```

不变式是 `0 ≤ readerIndex ≤ writerIndex ≤ capacity ≤ maxCapacity`。`readInt()` 推进 readerIndex，`writeInt()` 推进 writerIndex，越界直接抛 `IndexOutOfBoundsException`——这比裸 `byte[]` 容易定位得多。

带 `get` / `set` 前缀的方法**不移动指针**，带 `read` / `write` 前缀的才移动。排查"数据读了两遍"或"少读一段"时，先确认用的是哪一组。

<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 1：ByteBuf 的三段式结构，所有读写操作都是指针移动">
<text class="ts" x="380" y="24" text-anchor="middle">ByteBuf 不是 byte[] 的简单封装</text>
<rect class="b1" x="25" y="70" width="180" height="50" rx="9"/>
<rect class="b2" x="225" y="70" width="180" height="50" rx="9"/>
<rect class="b3" x="425" y="70" width="180" height="50" rx="9"/>
<rect class="b5" x="625" y="70" width="110" height="50" rx="9"/>
<line class="l" x1="205" y1="95" x2="225" y2="95" marker-end="url(#arr)"/>
<line class="l" x1="405" y1="95" x2="425" y2="95" marker-end="url(#arr)"/>
<line class="l" x1="605" y1="95" x2="625" y2="95" marker-end="url(#arr)"/>
<text class="ts" x="115" y="86" text-anchor="middle" dominant-baseline="middle">0 → readerIndex</text>
<text class="ts" x="115" y="105" text-anchor="middle" dominant-baseline="middle">已读区</text>
<text class="ts" x="315" y="86" text-anchor="middle" dominant-baseline="middle">reader → writer</text>
<text class="ts" x="315" y="105" text-anchor="middle" dominant-baseline="middle">可读区</text>
<text class="ts" x="515" y="86" text-anchor="middle" dominant-baseline="middle">writer → capacity</text>
<text class="ts" x="515" y="105" text-anchor="middle" dominant-baseline="middle">可写区</text>
<text class="ts" x="680" y="86" text-anchor="middle" dominant-baseline="middle">扩容区</text>
<text class="ts" x="680" y="105" text-anchor="middle" dominant-baseline="middle">必要时扩容</text>
<rect class="bg" x="20" y="178" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="190" text-anchor="middle" dominant-baseline="middle">派生缓冲区共享引用计数 · release 责任必须明确</text>
</svg>
<figcaption>图 1：ByteBuf 的三段式结构，所有读写操作都是指针移动</figcaption>
</figure>

## 二、派生缓冲共享的到底是什么

| 方法 | 内存 | 指针 | 引用计数 |
| --- | --- | --- | --- |
| `slice()` | **共享** | 独立 | **共享**，不加 |
| `duplicate()` | **共享** | 独立 | **共享**，不加 |
| `retainedSlice()` | **共享** | 独立 | **+1** |
| `retainedDuplicate()` | **共享** | 独立 | **+1** |
| `copy()` | 新分配 | 独立 | 新的，独立 |

<figure class="fig">
<svg viewBox="0 0 760 260" class="dg" role="img" aria-label="图 2：三种派生方式在内存与引用计数上的区别">
<rect class="b1" x="60" y="56" width="640" height="48" rx="9"/>
<text class="tb" x="380" y="72" text-anchor="middle" dominant-baseline="middle">原 ByteBuf</text>
<text class="ts" x="380" y="92" text-anchor="middle" dominant-baseline="middle">一块内存 · refCnt = 1</text>
<line class="l" x1="160" y1="104" x2="160" y2="138" marker-end="url(#arr)"/>
<line class="l" x1="380" y1="104" x2="380" y2="138" marker-end="url(#arr)"/>
<line class="l" x1="600" y1="104" x2="600" y2="138" marker-end="url(#arr)"/>
<rect class="b2" x="60" y="140" width="200" height="50" rx="9"/>
<text class="tm" x="160" y="157" text-anchor="middle" dominant-baseline="middle">slice()</text>
<text class="ts" x="160" y="177" text-anchor="middle" dominant-baseline="middle">共享内存 · refCnt 不变</text>
<rect class="b3" x="280" y="140" width="200" height="50" rx="9"/>
<text class="tm" x="380" y="157" text-anchor="middle" dominant-baseline="middle">retainedSlice()</text>
<text class="ts" x="380" y="177" text-anchor="middle" dominant-baseline="middle">共享内存 · refCnt+1</text>
<rect class="b5" x="500" y="140" width="200" height="50" rx="9"/>
<text class="tm" x="600" y="157" text-anchor="middle" dominant-baseline="middle">copy()</text>
<text class="ts" x="600" y="177" text-anchor="middle" dominant-baseline="middle">新内存 · 独立 refCnt</text>
<rect class="bg" x="60" y="206" width="640" height="36" rx="9"/>
<text class="ts" x="380" y="224" text-anchor="middle" dominant-baseline="middle">原 buffer 被 release，slice 就跟着失效；retainedSlice 不会</text>
</svg>
<figcaption>图 2：slice 省的是内存，retainedSlice 换的是安全——跨线程传递只能用后者</figcaption>
</figure>

"共享引用计数"的含义要说透：原 buffer 上调一次 `release()`，计数归零，**内存立刻还给分配器**。此时手里的 slice 还指着那块内存，再读就是读已回收的区域——池化场景下那块内存可能已经分给了别的连接，于是你会读到**别人的数据**。这类 bug 不会立刻崩，只会在高并发下偶发地解出乱码。

## 三、release 责任归谁

三条规则覆盖绝大多数情况：

1. **inbound 消息**：由最后一个消费它的 Handler 负责 release。继承 `SimpleChannelInboundHandler` 时框架会在 `channelRead` 的 finally 里自动释放，所以**不要在里面再 release 一次**。
2. **outbound 消息**：`write()` 进 Netty 之后由 Netty 释放，你不用管。
3. **自己 `retain()` 过的**：无论什么场景，必须配对 `release()`，而且要写在 `finally` 里。

不确定某条消息该不该释放时，用 `ReferenceCountUtil.release(msg)`——它对非引用计数对象是空操作，不会误伤。

两种错误的症状完全不同，别搞混：

| 错误 | 症状 | 定位手段 |
| --- | --- | --- |
| 忘记 release | 堆外内存只涨不降，最终 `OutOfDirectMemoryError` | 开泄漏检测看 `LEAK:` 报告 |
| 重复 release | 立刻抛 `IllegalReferenceCountException: refCnt: 0` | 看异常栈，通常是框架和业务都释放了 |

## 四、泄漏检测：四个级别怎么选

```bash
-Dio.netty.leakDetection.level=paranoid
-Dio.netty.leakDetection.targetRecords=16
```

| 级别 | 行为 | 适用 |
| --- | --- | --- |
| `DISABLED` | 完全关闭 | 不建议 |
| `SIMPLE`（默认） | 抽样检测，只报告"发生了泄漏" | 生产常开 |
| `ADVANCED` | 抽样检测，附带访问轨迹 | 预发复现 |
| `PARANOID` | **每个** buffer 都检测，带完整轨迹 | 压测窗口 |

`SIMPLE` 和 `ADVANCED` 是**抽样**的，意味着偶发泄漏可能跑很久都报不出来。真要定位就得在压测环境开 `PARANOID`——它对每次分配都记录栈，开销很大，不要带到生产。

报告长这样，关键是最后几行的 `Created at:`：

```text
LEAK: ByteBuf.release() was not called before it's garbage-collected.
Recent access records: 2
#2: io.netty.buffer.AdvancedLeakAwareByteBuf.readBytes(...)
#1: io.netty.buffer.AdvancedLeakAwareByteBuf.retain(...)
Created at: com.example.MyDecoder.decode(MyDecoder.java:42)
```

读的顺序是**从 `Created at` 往回看**：先确认是哪行代码分配的，再看访问记录里最后一次操作发生在哪，中间缺的那次 release 就是要补的。`targetRecords` 调大能保留更多访问记录，默认只留 4 条，对长链路往往不够。

> [!TIP] 泄漏检测依赖 GC 才会报
> 报告是在 buffer 被垃圾回收时才打出来的。压测跑完如果一条都没有，先手动触发一次 Full GC 再看，别急着下结论。

## 五、堆内还是堆外，池化还是非池化

默认组合是**池化 + 直接内存**（`PooledByteBufAllocator.DEFAULT`），对网络 I/O 这是正确的默认值：直接内存省掉了一次从堆到内核的拷贝，池化省掉了反复分配的开销。

什么时候偏离默认：

- **数据马上要进 JDK 的堆内 API**（比如交给一个只接受 `byte[]` 的老库），用堆内 buffer 反而少一次拷贝；
- **buffer 要长期持有**（缓存、跨请求复用），不要用池化的——池化 buffer 不归还会长期占住 Arena；
- **排查内存问题时**临时切非池化，能把"泄漏"和"池化缓存占用"区分开。

> [!WARNING] 直接内存不受 `-Xmx` 约束
> 堆外内存由引用计数管理，GC 不直接回收。`-Xmx` 调小不会让它变小，要看 `-XX:MaxDirectMemorySize`。容器里内存超限被 OOMKill，但堆看起来很空，十有八九是这里。

## 例子：一次典型的异步 slice 错误

```java
// 错误：frame 是 slice，与 buf 共享计数
ByteBuf frame = extractFrame(buf);       // 内部 slice()
executor.submit(() -> decode(frame));    // 异步消费
return;                                  // 方法返回，buf 被框架 release
```

时序是这样的：

```text
t0  decode 任务入队
t1  channelRead 返回，框架 release(buf) → refCnt = 0 → 内存归还 Arena
t2  Arena 把这块内存分配给另一条连接
t3  业务线程执行 decode(frame) → 读到的是另一条连接的数据
```

表现为偶发的解码乱码，而且**压力越大越容易出现**——因为 t1 到 t3 之间内存被重新分配的概率更高。

修复是把所有权显式地交出去：

```java
ByteBuf frame = extractFrame(buf).retain();   // refCnt + 1
executor.submit(() -> {
    try {
        decode(frame);
    } finally {
        frame.release();                      // 配对释放
    }
});
```

或者在跨线程这件事上干脆别省那次拷贝，直接 `copy()`——数据量小的时候，一次拷贝比一个随机出现的内存 bug 便宜得多。

## 深化：把所有权写进方法签名

引用计数的全部难点不在 API，而在**责任没有写下来**。一个接收 `ByteBuf` 的方法，调用方根本看不出来它会不会 release。同一个项目里两个人的理解不同，就是一次泄漏或一次 double free。

可执行的做法是建立一条命名约定，并且在 code review 时强制执行：

- 方法名以 `consume` / `write` 开头的，**接管所有权**，内部负责 release，调用方不许再碰；
- 其它方法一律**不接管**，内部要用就自己 `retain()` / `release()` 配对；
- 任何跨线程、跨队列的传递，一律视为所有权转移，必须 `retain()`。

配套两条：Javadoc 上明确写一行"调用后 buf 不再可用"；跨线程传递的那次 `retain()` 和对应的 `release()` 写在同一个 `try/finally` 里，不要分散到两个方法。

> [!TIP] `prettyHexDump` 比 `toString()` 有用得多
> `ByteBuf.toString()` 只给你索引和容量。`ByteBufUtil.prettyHexDump(buf)` 会打出带偏移量的十六进制和 ASCII 两栏，排协议问题时直接能跟抓包结果逐字节对照。

## 常见坑

1. **忘记 release**
   现象：堆外内存持续上涨，最终 `OutOfDirectMemoryError`，而堆看起来很空。
   原因：引用计数不归零，内存不会还给分配器，GC 也管不着。
   修复：开 `PARANOID` 压测，按 `Created at` 定位分配点。

2. **重复 release**
   现象：`IllegalReferenceCountException: refCnt: 0`。
   原因：最常见的是继承了 `SimpleChannelInboundHandler` 又手动释放了一次。
   修复：确认框架是否已自动释放，二选一。

3. **把 slice 传给异步任务却没 retain**
   现象：偶发解码乱码，压力越大越频繁。
   原因：原 buffer 释放后内存被重新分配，slice 读到了别人的数据。
   修复：`retainedSlice()` 或先 `copy()`。

4. **`copy()` 大 buffer 造成内存尖刺**
   现象：GC 频率和堆外占用同时跳高。
   原因：每次 copy 都是一次完整分配。
   修复：只在小数据或确实需要隔离时用 copy。

5. **在业务线程改 EventLoop 持有的 ByteBuf 指针**
   现象：`IndexOutOfBoundsException` 或读到半截数据。
   原因：两条线程并发推进同一组读写指针。
   修复：跨线程只传 `retainedSlice()` 或副本。

6. **以为 `-Xmx` 能限制堆外内存**
   现象：容器被 OOMKill，但 JVM 堆内存指标正常。
   原因：直接内存不在堆里。
   修复：显式设 `-XX:MaxDirectMemorySize` 并纳入容量规划。

## 自测题

> [!QUESTION] ByteBuf 的两个指针把缓冲分成了哪几段？不变式是什么？
> readerIndex 和 writerIndex 把缓冲分成已读、可读、可写、可扩容四段，不变式是 `0 ≤ readerIndex ≤ writerIndex ≤ capacity ≤ maxCapacity`。

> [!QUESTION] `slice()` 与 `retainedSlice()` 的区别是什么？跨线程该用哪个？
> 两者都共享内存、指针独立，区别是 `retainedSlice()` 会把引用计数加 1。跨线程或延迟消费必须用 `retainedSlice()`，否则原 buffer 释放后会读到已被重新分配的内存。

> [!QUESTION] 忘记 release 和重复 release 的症状有什么不同？
> 忘记 release 表现为堆外内存只涨不降、最终 `OutOfDirectMemoryError`，要靠泄漏检测定位；重复 release 会立刻抛 `IllegalReferenceCountException: refCnt: 0`，看异常栈即可。

> [!QUESTION] 泄漏检测的四个级别怎么选？为什么生产不开 PARANOID？
> DISABLED / SIMPLE / ADVANCED / PARANOID。SIMPLE 和 ADVANCED 是抽样的，适合生产；PARANOID 对每个 buffer 都记录分配栈，开销很大，只适合压测窗口。

> [!QUESTION] 泄漏报告该从哪一行开始读？
> 从 `Created at:` 开始——先确认是哪行代码分配的，再往回看访问记录里最后一次操作，中间缺的那次 release 就是要补的。默认只保留 4 条记录，可用 `targetRecords` 调大。

> [!QUESTION] 为什么 `-Xmx` 调小解决不了堆外内存问题？
> 直接内存不在 JVM 堆里，由引用计数而非 GC 管理。要限制它得用 `-XX:MaxDirectMemorySize`；容器被 OOMKill 但堆指标正常，通常就是这里。
