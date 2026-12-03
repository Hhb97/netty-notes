---
level: 进阶
tags: [内存池, 泄漏检测, 直接内存, MaxDirectMemorySize]
summary: ByteBuf 内存池与泄漏检测：PooledByteBufAllocator 的结构、泄漏级别选择、直接内存与 JVM 参数的关系。
---

# 内存池、泄漏检测与直接内存

> [!ABSTRACT] 一句话版本
> - 直接内存不受 GC 直接管理，引用计数归零才会归还分配器。
> - `MaxDirectMemorySize` 限制的是 JVM 直接内存总量，池化后仍可能因为泄漏而耗尽。
> - 泄漏检测级别越高越准，开销也越大；生产建议 simple/sampling，压测用 paranoid。

## 一、池化分配器

Netty 默认使用 `PooledByteBufAllocator`：Arena → Chunk → Page → Subpage 分层，按 size class 复用 buffer。

收益：减少分配与 GC 压力；代价：未释放的 buffer 会长期占用 Arena。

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
<text class="ts" x="675" y="101" text-anchor="middle" dominant-baseline="middle">计数>0</text>
<rect class="bg" x="20" y="178" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="190" text-anchor="middle" dominant-baseline="middle">先查泄漏报告 · 再看 MaxDirectMemorySize · 最后看容器限制</text>
</svg>
<figcaption>图 1：池化内存的闭环，引用计数不归零就不会回到 Arena</figcaption>
</figure>

## 二、泄漏检测

```bash
-Dio.netty.leakDetection.level=paranoid
```

| 级别 | 用途 |
| --- | --- |
| disabled | 关闭 |
| simple | 生产抽样，开销低 |
| advanced | 定位阶段 |
| paranoid | 压测，开销最高 |

报告会给出泄漏 buffer 的分配栈，通常能直接定位到忘记 release 的分支。

## 三、直接内存参数

```bash
-XX:MaxDirectMemorySize=2g
```

如果不设置，默认与堆最大值相关。容器环境还要考虑 cgroup 限制：JVM 看到的内存可能大于容器限额，导致被 OOM Killer 杀掉。

## 四、堆内还是堆外

| 场景 | 建议 |
| --- | --- |
| 高频短生命周期 | 池化堆外 |
| 小对象且生命周期短 | 堆内 Unpooled 也可 |
| 需要直接传给 native/sendfile | 堆外 |

> [!CAUTION] 不要混用分配器
> 不同分配器创建的 buffer 释放路径不同；跨组件传递时约定清楚。

## 例子：定位一个泄漏分支

泄漏报告类似：

```text
LEAK: ByteBuf.release() was not called before it's garbage-collected.
Recent access records:
  at io.netty.buffer.PooledByteBufAllocator.newDirectBuffer(...)
  at com.example.codec.FrameDecoder.decode(FrameDecoder.java:42)
```

打开 `FrameDecoder.java:42`，检查是否有一个 `return` 分支在 `retain()` 之后没有 release。

## 深化：排查顺序别反了

- RSS 持续上涨时，先看 Netty 泄漏日志，再怀疑 JVM 参数。
- 增加 -XX:MaxDirectMemorySize 只能延后 OOM，不能修复泄漏。
- 把 DirectMemory 使用量做成指标，与 QPS 和连接数一起看。

> [!TIP] 池化参数通常不用调
> 先修正使用模式，再考虑 maxOrder/pageSize 等参数。

## 进阶：Arena 与碎片

PooledByteBufAllocator 按线程本地 Arena 分配，减少锁竞争。但线程频繁创建销毁时，Arena 可能随线程退出才释放。

两个现象：

- 流量高峰后 DirectMemory 不回落，但泄漏检测无报告：可能是 Arena 缓存；
- 分配失败但统计显示空闲很多：size class 不匹配导致碎片。

处理方式是调整线程模型与 buffer 大小分布，而不是盲目扩容。

## 常见坑

1. 把泄漏检测长期设成 paranoid
2. 只调大 MaxDirectMemorySize 不查泄漏
3. 容器里不设堆外内存上限
4. 混用 Unpooled 与 Pooled buffer 且释放路径不清
5. 跨线程传递 buffer 不 retain

## 自测题

> [!QUESTION] 直接内存为什么需要引用计数？
> 它不受 GC 直接管理；ByteBuf 引用计数归零才归还分配器，否则会持续占用直到进程结束。

> [!QUESTION] 泄漏检测各级别怎么选？
> 生产可用 simple/sampling，定位用 advanced，压测用 paranoid；级别越高开销越大。

> [!QUESTION] 为什么调大 MaxDirectMemorySize 不能解决泄漏？
> 它只扩大可用上限，未释放的 buffer 仍不会归还，最终还是会耗尽。

> [!QUESTION] 容器环境要注意什么？
> 检查 cgroup 内存限制与 JVM 感知值；堆内、堆外、线程栈和元空间之和不能超限额。
