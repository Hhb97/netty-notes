---
level: 进阶
tags: [ByteBuf, 引用计数, 直接内存, 内存视图]
summary: ByteBuf 深入：readerIndex/writerIndex/capacity 三段式、派生缓冲区与引用计数，以及 release 责任的判定方法。
---

# ByteBuf 深入：引用计数与内存视图

> [!ABSTRACT] 一句话版本
> - ByteBuf 用两个指针把缓冲区分成三段：可读、可写、可扩容。
> - `slice()`/`duplicate()` 与原 buffer 共享内存但独立索引，**引用计数仍是同一个**。
> - Netty 4 用引用计数管理堆外内存：忘记 release 会泄漏，重复 release 会抛异常。

## 一、三段式结构

```text
0 ... readerIndex ... writerIndex ... capacity
  可读区      可写区       可扩容区
```

`readInt()` 会推进 readerIndex；`writeInt()` 会推进 writerIndex。越界访问会抛 `IndexOutOfBoundsException`，比直接操作 byte[] 更容易定位。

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

## 二、派生缓冲区

| 方法 | 索引 | 引用计数 |
| --- | --- | --- |
| `slice()` | 独立 | 共享 |
| `duplicate()` | 独立 | 共享 |
| `retainedSlice()` | 独立 | +1 |
| `copy()` | 独立 | 新 buffer |

把 slice 传给异步任务后原 buffer 被 release，异步任务会读到已回收内存——这是最常见的堆外泄漏/崩溃组合。

## 三、release 责任怎么判

Netty 的 inbound 消息：被消费后由**最后一个 handler** release；SimpleChannelInboundHandler 会自动 release。

outbound 消息：写入 Netty 后由 Netty 负责 release；自己 retain 过的必须配对 release。

> [!WARNING] 不确定时不要猜
> 打开 `-Dio.netty.leakDetection.level=paranoid` 跑压测，泄漏报告会指出分配位置。

## 四、池化与分配器

`PooledByteBufAllocator` 是默认选择：按 size class 分桶，减少分配与 GC 压力。

小对象频繁分配用池化；长期持有、跨线程传递的大 buffer 要谨慎，池化 buffer 未释放会长期占用 Arena。

## 例子：一次典型的异步 slice 错误

```java
ByteBuf frame = extractFrame(buf); // 内部 slice()
executor.submit(() -> decode(frame)); // 异步消费
return; // inbound handler 结束，原 buf 被 release
```

修复：

```java
ByteBuf frame = extractFrame(buf).retain();
executor.submit(() -> {
    try { decode(frame); } finally { frame.release(); }
});
```

## 深化：所有权要写进方法签名

- 接收 ByteBuf 的方法，要么约定「消费后 release」，要么约定「调用方仍持有」。
- 跨线程传递时 retain，接收线程处理完 release；否则原线程 release 后数据可能被回收。
- 用 `ByteBufUtil.prettyHexDump()` 打印内容，比 toString 更有用。

> [!TIP] 泄漏检测要分阶段跑
> paranoid 级别开销大，适合压测窗口；生产可用 simple 或 sampling。

## 进阶：池化内存与 Arena 碎片

PooledByteBufAllocator 把内存切成 Arena → Chunk → Page → Subpage。小 buffer 从 Subpage 分配，大 buffer 直接占 Page/Chunk。

两个工程结论：

- 长生命周期 buffer 会长期占用 Chunk，导致「总空闲很多但分配失败」；
- `maxOrder`、`pageSize`、`tinyCacheSize` 等参数很少需要改，先确认使用模式是否合理。

出现 Direct memory OOM 时，先看泄漏报告，再看 `-XX:MaxDirectMemorySize` 与池化统计，而不是盲目调大。

## 常见坑

1. 忘记 release 导致堆外内存持续上涨
2. 重复 release 导致 IllegalReferenceCountException
3. 把 slice 传给异步任务却没 retain
4. 用 copy() 复制大 buffer 造成瞬时内存峰值
5. 在业务线程修改 EventLoop 持有的 ByteBuf 索引

## 自测题

> [!QUESTION] ByteBuf 三个索引分别是什么？
> readerIndex、writerIndex 和 capacity；它们把缓冲区分为已读、可读、可写与可扩容区。

> [!QUESTION] slice() 与 retainedSlice() 的区别是什么？
> slice 与原 buffer 共享引用计数；retainedSlice 会增加引用计数，适合跨线程/延迟消费。

> [!QUESTION] 为什么忘记 release 会造成堆外内存泄漏？
> 直接内存由 ByteBuf 引用计数控制，不被 GC 直接管理；计数不归零就不会归还分配器。

> [!QUESTION] 如何定位 ByteBuf 泄漏？
> 开启 `-Dio.netty.leakDetection.level=paranoid` 压测，报告会给出泄漏 buffer 的分配栈。
