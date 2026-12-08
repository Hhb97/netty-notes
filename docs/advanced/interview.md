---
level: 进阶
tags: [面试, 线程模型, ByteBuf, 零拷贝, 背压, 源码]
summary: 按主题整理 30 道 Netty 高频面试题：每题给出要点、关键数字与类名、可能的追问，并讲清「结论—机制—数字—现场—取舍」的答题结构。
---

# Netty 面试高频题与答题思路

> [!ABSTRACT] 一句话版本
> - 面试官想听的不是定义，而是「你在线上用过、踩过、量过」：每个答案至少带一个**默认值或数字**、一个**真实类名**、一个**踩坑现象**。
> - 高频题集中在七块：线程模型、Pipeline、ByteBuf 与内存、编解码、背压与心跳、性能排障、源码路径；系统设计题则考你能否把它们串起来。
> - 答题结构：一句话结论 → 机制 → 数字与类名 → 线上案例 → 取舍边界；追问时沿同一条链往下挖，不要换话题。

## 一、答题结构：结构比背诵重要

<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 1：五步答题结构，追问时沿同一条链往下挖">
<text class="ts" x="380" y="30" text-anchor="middle">好答案 = 结论先行 + 机制 + 数字 + 现场 + 取舍</text>
<rect class="b1" x="20" y="60" width="125" height="48" rx="9"/>
<rect class="b2" x="167" y="60" width="125" height="48" rx="9"/>
<rect class="b3" x="314" y="60" width="125" height="48" rx="9"/>
<rect class="b4" x="461" y="60" width="125" height="48" rx="9"/>
<rect class="b5" x="608" y="60" width="125" height="48" rx="9"/>
<text class="tb" x="82" y="76" text-anchor="middle" dominant-baseline="middle">① 一句话结论</text>
<text class="ts" x="82" y="94" text-anchor="middle" dominant-baseline="middle">先给答案</text>
<text class="tb" x="229" y="76" text-anchor="middle" dominant-baseline="middle">② 机制原理</text>
<text class="ts" x="229" y="94" text-anchor="middle" dominant-baseline="middle">画出线程与数据流</text>
<text class="tb" x="376" y="76" text-anchor="middle" dominant-baseline="middle">③ 数字与类名</text>
<text class="ts" x="376" y="94" text-anchor="middle" dominant-baseline="middle">默认值 · 源码入口</text>
<text class="tb" x="523" y="76" text-anchor="middle" dominant-baseline="middle">④ 线上案例</text>
<text class="ts" x="523" y="94" text-anchor="middle" dominant-baseline="middle">现象 · 排查 · 修复</text>
<text class="tb" x="670" y="76" text-anchor="middle" dominant-baseline="middle">⑤ 取舍边界</text>
<text class="ts" x="670" y="94" text-anchor="middle" dominant-baseline="middle">什么时候不这么做</text>
<line class="l" x1="145" y1="84" x2="167" y2="84" marker-end="url(#arr)"/>
<line class="l" x1="292" y1="84" x2="314" y2="84" marker-end="url(#arr)"/>
<line class="l" x1="439" y1="84" x2="461" y2="84" marker-end="url(#arr)"/>
<line class="l" x1="586" y1="84" x2="608" y2="84" marker-end="url(#arr)"/>
<line class="ld" x1="670" y1="108" x2="670" y2="150"/>
<line class="ld" x1="670" y1="150" x2="229" y2="150"/>
<line class="la" x1="229" y1="150" x2="229" y2="108" marker-end="url(#arr-a)"/>
<text class="ts" x="450" y="142" text-anchor="middle">追问：沿同一条链再往下挖一层</text>
<rect class="bg" x="20" y="176" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="188" text-anchor="middle" dominant-baseline="middle">30 秒给结论，2 分钟展开；每题至少一个数字、一个类名、一个踩坑经历</text>
</svg>
<figcaption>图 1：五步答题结构，追问不是换题，而是回到「机制」和「数字」两步继续加深</figcaption>
</figure>

同一道「Netty 为什么快」，两种答法的差别：

| 维度 | 弱答案 | 强答案 |
| --- | --- | --- |
| 结论 | 「因为用了 NIO 和零拷贝」 | 「快在三处：少线程切换、少内存拷贝与分配、少系统调用」 |
| 机制 | 罗列名词 | 一个 Channel 终身绑定一个 EventLoop，无锁串行；池化直接内存；批量 flush |
| 数字 | 无 | worker 默认 2 × CPU；水位线 32 KB / 64 KB；chunk 4 MiB（较新 4.1.x） |
| 现场 | 无 | 「我们把业务逻辑移出 EventLoop 后 p99 从 200 ms 降到 8 ms」 |
| 取舍 | 无 | 「代价是 ByteBuf 要手动管理引用计数，泄漏只能靠 `LEAK:` 日志和压测发现」 |

下图是题目与本站笔记的对应关系，点方块可以跳到对应页面复习。

<figure class="fig">
<svg viewBox="0 0 760 300" class="dg" role="img" aria-label="图 2：Netty 面试知识地图，每个方块链接到对应笔记">
<line class="ld" x1="380" y1="127" x2="76" y2="76"/>
<line class="ld" x1="380" y1="127" x2="197" y2="76"/>
<line class="ld" x1="380" y1="127" x2="318" y2="76"/>
<line class="ld" x1="380" y1="127" x2="439" y2="76"/>
<line class="ld" x1="380" y1="127" x2="560" y2="76"/>
<line class="ld" x1="380" y1="127" x2="681" y2="76"/>
<line class="ld" x1="380" y1="173" x2="76" y2="224"/>
<line class="ld" x1="380" y1="173" x2="197" y2="224"/>
<line class="ld" x1="380" y1="173" x2="318" y2="224"/>
<line class="ld" x1="380" y1="173" x2="439" y2="224"/>
<line class="ld" x1="380" y1="173" x2="560" y2="224"/>
<line class="ld" x1="380" y1="173" x2="681" y2="224"/>
<a href="#/core/reactor"><rect class="b1" x="20" y="30" width="112" height="46" rx="9"/><text class="tb" x="76" y="46" text-anchor="middle" dominant-baseline="middle">线程模型</text><text class="ts" x="76" y="64" text-anchor="middle" dominant-baseline="middle">主从 Reactor</text></a>
<a href="#/core/eventloop"><rect class="b1" x="141" y="30" width="112" height="46" rx="9"/><text class="tb" x="197" y="46" text-anchor="middle" dominant-baseline="middle">EventLoop</text><text class="ts" x="197" y="64" text-anchor="middle" dominant-baseline="middle">select · 任务队列</text></a>
<a href="#/core/pipeline"><rect class="b2" x="262" y="30" width="112" height="46" rx="9"/><text class="tb" x="318" y="46" text-anchor="middle" dominant-baseline="middle">Pipeline</text><text class="ts" x="318" y="64" text-anchor="middle" dominant-baseline="middle">事件传播方向</text></a>
<a href="#/core/bytebuf"><rect class="b2" x="383" y="30" width="112" height="46" rx="9"/><text class="tb" x="439" y="46" text-anchor="middle" dominant-baseline="middle">ByteBuf</text><text class="ts" x="439" y="64" text-anchor="middle" dominant-baseline="middle">引用计数</text></a>
<a href="#/perf/zero-copy"><rect class="b3" x="504" y="30" width="112" height="46" rx="9"/><text class="tb" x="560" y="46" text-anchor="middle" dominant-baseline="middle">零拷贝</text><text class="ts" x="560" y="64" text-anchor="middle" dominant-baseline="middle">FileRegion</text></a>
<a href="#/perf/memory"><rect class="b3" x="625" y="30" width="112" height="46" rx="9"/><text class="tb" x="681" y="46" text-anchor="middle" dominant-baseline="middle">内存池</text><text class="ts" x="681" y="64" text-anchor="middle" dominant-baseline="middle">泄漏检测</text></a>
<a href="#/core/reactor"><rect class="bf" x="280" y="127" width="200" height="46" rx="10"/><text class="tw" x="380" y="150" text-anchor="middle" dominant-baseline="middle">Netty 面试地图</text></a>
<a href="#/codec/framing"><rect class="b5" x="20" y="224" width="112" height="46" rx="9"/><text class="tb" x="76" y="240" text-anchor="middle" dominant-baseline="middle">粘包拆包</text><text class="ts" x="76" y="258" text-anchor="middle" dominant-baseline="middle">LengthField</text></a>
<a href="#/perf/backpressure"><rect class="b5" x="141" y="224" width="112" height="46" rx="9"/><text class="tb" x="197" y="240" text-anchor="middle" dominant-baseline="middle">背压</text><text class="ts" x="197" y="258" text-anchor="middle" dominant-baseline="middle">水位 · autoRead</text></a>
<a href="#/reliability/heartbeat"><rect class="b4" x="262" y="224" width="112" height="46" rx="9"/><text class="tb" x="318" y="240" text-anchor="middle" dominant-baseline="middle">心跳</text><text class="ts" x="318" y="258" text-anchor="middle" dominant-baseline="middle">IdleStateHandler</text></a>
<a href="#/reliability/shutdown"><rect class="b4" x="383" y="224" width="112" height="46" rx="9"/><text class="tb" x="439" y="240" text-anchor="middle" dominant-baseline="middle">优雅关闭</text><text class="ts" x="439" y="258" text-anchor="middle" dominant-baseline="middle">两阶段关闭</text></a>
<a href="#/perf/benchmark"><rect class="b" x="504" y="224" width="112" height="46" rx="9"/><text class="tb" x="560" y="240" text-anchor="middle" dominant-baseline="middle">性能调优</text><text class="ts" x="560" y="258" text-anchor="middle" dominant-baseline="middle">压测 · 参数</text></a>
<a href="#/practice/gateway"><rect class="b" x="625" y="224" width="112" height="46" rx="9"/><text class="tb" x="681" y="240" text-anchor="middle" dominant-baseline="middle">系统设计</text><text class="ts" x="681" y="258" text-anchor="middle" dominant-baseline="middle">网关 · IM · RPC</text></a>
<text class="ts" x="380" y="290" text-anchor="middle">点击方块跳到对应笔记；下文每个主题列出 3～5 道高频题</text>
</svg>
<figcaption>图 2：面试知识地图，十二个高频主题分别对应一篇笔记，可直接点击跳转</figcaption>
</figure>

## 二、线程模型与 EventLoop

> [!QUESTION] Netty 的线程模型是什么？boss 和 worker 各需要几个线程？
> 主从 Reactor：boss 组只负责 accept，把新连接注册到 worker 组；worker 组负责连接上的读写与 Pipeline 执行。一个 Channel 终身绑定一个 EventLoop，一个 EventLoop 服务成百上千个 Channel。worker 默认线程数是 `2 × CPU`（可用 `io.netty.eventLoopThreads` 改）；boss 监听一个端口只需 1 个线程，因为一个 ServerChannel 只会注册到一个 EventLoop 上，多给也闲着。
>
> 追问：什么情况下 boss 需要多线程？——绑定多个端口，或在 Epoll 下用 `SO_REUSEPORT` 让多个 ServerChannel 监听同一端口。详见 [Reactor 线程模型与 EventLoopGroup](#/core/reactor)。

> [!QUESTION] NioEventLoop 的 run 循环做了哪几件事？ioRatio 是什么？
> 三步循环：`select`（带超时，等待 IO 事件或被任务唤醒）→ `processSelectedKeys`（处理就绪的读写与 accept）→ `runAllTasks`（执行普通任务和到期的定时任务）。`ioRatio` 默认 50，表示 IO 处理与任务执行的时间大致对半，任务执行有时间上限，防止任务饿死 IO。
>
> 追问：外部线程 `channel.write()` 是怎么进到这个循环的？——被包装成任务放进 MPSC 任务队列，必要时唤醒 selector。见 [NioEventLoop 内部：select、IO 与任务队列](#/core/eventloop)。

> [!QUESTION] Netty 如何规避 JDK 的 epoll 空轮询 bug？
> JDK 的 `Selector.select()` 在某些 Linux 内核下会无事件地立刻返回，导致 CPU 100%。Netty 统计「select 提前返回且没有就绪 key」的连续次数，超过阈值 512（`io.netty.selectorAutoRebuildThreshold`）就新建一个 Selector，把所有 Channel 重新注册过去，日志里会看到 `Selector.select() returned prematurely ... times in a row; rebuilding Selector`。
>
> 追问：Epoll native 传输有这个问题吗？——没有，它不走 JDK Selector，而是 JNI 直接调用 epoll。

> [!QUESTION] Channel 的操作是线程安全的，Netty 为什么不用加锁？
> 每个操作先判断 `eventLoop().inEventLoop()`：在本线程就直接执行，否则封装成任务提交到该 Channel 的 EventLoop。于是同一 Channel 的所有状态变更都串行在一个线程上，「无锁串行化」。
>
> 追问：两个业务线程同时写同一个 Channel，顺序有保证吗？——每个线程自己的写有序，线程之间按入队先后交错；需要严格全局顺序，就把写操作集中到一个线程。

> [!QUESTION] 在 Handler 里执行耗时操作会发生什么？怎么处理？
> 会阻塞整个 EventLoop：同一线程上的所有连接（可能上万个）读写全部停顿，表现为 p99 飙升、心跳超时、对端大量断连。处理：业务逻辑投递到独立业务线程池，结果用 `ctx.writeAndFlush` 写回（会自动切回 EventLoop）；或 `pipeline.addLast(new DefaultEventExecutorGroup(16), handler)` 让该 handler 在指定执行器上执行。
>
> 追问：怎么发现 EventLoop 被阻塞？——jstack 里 `nioEventLoopGroup-x-y` 线程栈停在业务代码；定期向每个 EventLoop 投递探针任务测排队延迟。见 [业务线程池隔离：别阻塞 EventLoop](#/perf/threading)。

## 三、Pipeline 与 Handler

> [!QUESTION] inbound 和 outbound 事件分别怎么传播？`ctx.write` 和 `channel.write` 有什么区别？
> inbound 事件从 head 流向 tail，outbound 事件从 tail 流向 head。`channel.write()` 从 tail 开始经过全部 outbound handler；`ctx.write()` 从当前 handler 位置开始向 head 方向传播，跳过它后面（更靠近 tail）的 outbound handler。
>
> 追问：为什么我在 inbound handler 里 `ctx.writeAndFlush(pojo)`，后面加的 Encoder 没生效？——Encoder 加在了这个 handler 之后，`ctx.write` 根本经过不了它；要么把 Encoder 放前面，要么用 `ctx.channel().writeAndFlush`。见 [ChannelPipeline 与 Handler 责任链](#/core/pipeline)。

> [!QUESTION] `@Sharable` 是什么？为什么 `ByteToMessageDecoder` 不能共享？
> `@Sharable` 声明一个 handler 实例可以被加到多个 Pipeline。`ByteToMessageDecoder` 内部有半包累积缓冲区（每连接状态），共享会串数据，所以它的构造器会检查并拒绝 `@Sharable` 子类；非共享 handler 被加到第二个 Pipeline 时抛 `ChannelPipelineException`（提示 is not a @Sharable handler）。
>
> 追问：怎样的 handler 可以共享？——无状态，或状态线程安全（如计数用 `LongAdder`）。

> [!QUESTION] Handler 生命周期回调的顺序是什么？资源应该在哪里初始化和释放？
> `handlerAdded → channelRegistered → channelActive → channelRead* / channelReadComplete → channelInactive → channelUnregistered → handlerRemoved`。每连接资源在 `handlerAdded` 或 `channelActive` 中创建，在 `handlerRemoved` 中释放——它在 handler 被移除或 Channel 关闭时都一定会被调用，比 `channelInactive` 更可靠（连接可能从未 active）。见 [ChannelHandler 生命周期与上下文](#/core/handler-lifecycle)。

> [!QUESTION] 异常是怎么传播的？没人处理会怎样？
> inbound 处理中抛出的异常通过 `exceptionCaught` 沿 inbound 方向向 tail 传播；传到 tail 还没人处理，会打印 WARN：`An exceptionCaught() event was fired, and it reached at the tail of the pipeline`。outbound 操作（write、connect）的失败不走 `exceptionCaught`，而是设置在返回的 `ChannelFuture` 上。
>
> 追问：为什么 write 失败了日志里什么也没有？——没人监听 future。加 `addListener(ChannelFutureListener.FIRE_EXCEPTION_ON_FAILURE)` 或自己打日志。见 [异常传播与线上故障定位](#/reliability/troubleshoot)。

## 四、ByteBuf、内存与零拷贝

> [!QUESTION] ByteBuf 比 JDK ByteBuffer 好在哪？
> 读写双指针（`readerIndex` / `writerIndex`），不需要 `flip()`；容量自动扩展到 `maxCapacity`；支持池化与引用计数；`slice`、`duplicate`、`CompositeByteBuf` 等视图避免拷贝；堆内与直接内存统一 API。
>
> 追问：`discardReadBytes()` 有什么代价？——要把未读数据搬到开头，是一次内存拷贝，频繁调用反而更慢。

> [!QUESTION] ByteBuf 的引用计数由谁负责释放？
> 原则：最后一个使用者释放。inbound：消费掉消息且不再往后传的 handler 释放，`SimpleChannelInboundHandler` 会在 `channelRead0` 后自动 release；传到 tail 的未处理消息由 TailContext 释放。outbound：交给 `write` 之后归 Netty，写出到 socket 后或写失败时由 `ChannelOutboundBuffer` 释放。`slice()` / `duplicate()` 与原 buf 共享引用计数，需要独立生命周期时用 `retainedSlice()`。见 [ByteBuf 深入：引用计数与内存视图](#/core/bytebuf)。

> [!QUESTION] 怎么发现和定位 ByteBuf 泄漏？
> `ResourceLeakDetector` 有 DISABLED / SIMPLE / ADVANCED / PARANOID 四级，默认 SIMPLE，约每 128 次分配采样一次（`io.netty.leakDetection.samplingInterval`）。泄漏的 buf 被 GC 时打印 `LEAK: ByteBuf.release() was not called before it's garbage-collected`。压测或测试用 PARANOID（每个 buf 都跟踪，并记录最近访问点）定位到具体调用栈；生产同时监控 `PlatformDependent.usedDirectMemory()` 的趋势。
>
> 追问：为什么生产不开 PARANOID？——每次分配都要创建跟踪对象并记录访问栈，吞吐会明显下降。见 [内存池、泄漏检测与直接内存](#/perf/memory)。

> [!QUESTION] Netty 的内存池是怎么组织的？
> 借鉴 jemalloc：多个 `PoolArena`（默认数量与 CPU 核数相关，用于减少线程竞争）；每个 arena 向系统申请大块 `PoolChunk`（较新 4.1.x 默认 4 MiB，早期 16 MiB），chunk 按 8 KiB 的 page 切分，小对象再按 size class 细分；每个线程有 `PoolThreadCache` 缓存最近释放的块，分配大多不需要加锁。
>
> 追问：直接内存不够时报什么？——`io.netty.util.internal.OutOfDirectMemoryError: failed to allocate N byte(s) of direct memory (used: ..., max: ...)`，上限由 `-XX:MaxDirectMemorySize` 或 `io.netty.maxDirectMemory` 决定。

> [!QUESTION] Netty 的「零拷贝」体现在哪几个层面？
> 三层：① 使用直接内存，socket 读写时省掉 JVM 堆到本地内存的那次拷贝；② 用户态零拷贝：`CompositeByteBuf`、`Unpooled.wrappedBuffer`、`slice` 把多块数据逻辑上拼成一个 buf，不做合并拷贝；③ 内核态零拷贝：`DefaultFileRegion` 调用 `FileChannel.transferTo`，在 Linux 上走 `sendfile`，文件数据不进用户态。
>
> 追问：HTTPS 下还能用 `FileRegion` 吗？——不能，`SslHandler` 必须在用户态加密，改用 `ChunkedFile` + `ChunkedWriteHandler`。见 [零拷贝与 CompositeByteBuf](#/perf/zero-copy)。

## 五、编解码与粘包

> [!QUESTION] 什么是粘包拆包？Netty 提供了哪些解决方案？
> TCP 是字节流，没有消息边界：发送端的合并（Nagle）、MSS 切分和接收端缓冲都会让一次 read 拿到半条或多条消息。Netty 提供四种帧解码器：`FixedLengthFrameDecoder`（定长）、`LineBasedFrameDecoder`（换行）、`DelimiterBasedFrameDecoder`（分隔符）、`LengthFieldBasedFrameDecoder`（长度字段，最常用）。
>
> 追问：`LengthFieldBasedFrameDecoder` 的五个参数？——`maxFrameLength`、`lengthFieldOffset`、`lengthFieldLength`、`lengthAdjustment`、`initialBytesToStrip`。例如「2 字节魔数 + 4 字节长度（只含 body）+ body」并剥掉头部：`(1 << 20, 2, 4, 0, 6)`。见 [粘包拆包：LengthFieldBasedFrameDecoder 实战](#/codec/framing)。

> [!QUESTION] `ByteToMessageDecoder` 如何累积半包？写自定义解码器要注意什么？
> 它把每次读到的数据追加到累积缓冲区（默认 `MERGE_CUMULATOR` 内存拷贝合并，可选 `COMPOSITE_CUMULATOR` 避免拷贝），然后循环调用 `decode()` 直到不再产出消息。注意：数据不够时直接 return，不要移动读指针；产出了消息却没消费任何字节会抛 `DecoderException`（decode() did not read anything but decoded a message）；必须限制最大帧长，否则恶意的超大长度字段会让累积缓冲区无限增长。
>
> 追问：超长帧怎么处理？——抛 `TooLongFrameException` 并关闭连接，见 [安全防护：超大帧、慢连接与连接洪泛](#/reliability/defense)。

## 六、背压、心跳与关闭

> [!QUESTION] 什么是写缓冲水位线？Netty 会自动帮你限流吗？
> 未写出的数据积压在每个 Channel 的 `ChannelOutboundBuffer` 中；超过高水位（`WriteBufferWaterMark` 默认 64 KB）时 `isWritable()` 变 false 并触发 `channelWritabilityChanged`，回落到低水位（默认 32 KB）以下再变回 true。Netty **不会**自动停止写入，只是通知；业务必须响应，否则慢客户端会把直接内存撑爆。读侧限流用 `setAutoRead(false)` 加手动 `read()`。见 [写缓冲、水位线与背压](#/perf/backpressure)。

> [!QUESTION] 心跳怎么实现？为什么不直接用 TCP keepalive？
> 用 `IdleStateHandler(readerIdle, writerIdle, allIdle)`，空闲时在 `userEventTriggered` 收到 `IdleStateEvent`：客户端写空闲就发 PING，服务端读空闲就关连接。TCP keepalive 默认 `tcp_keepalive_time` 7200 秒，太长且是系统级参数；它只证明对端内核活着，证明不了应用没卡死；也不一定能及时刷新中间 NAT 设备。
>
> 追问：服务端读空闲设多少？——客户端心跳间隔的 2～3 倍，容忍一次丢包。见 [心跳、重连与连接管理](#/reliability/heartbeat)。

> [!QUESTION] 客户端断线重连怎么写？
> 在 `channelInactive` 里用 `ctx.channel().eventLoop().schedule(...)` 延迟重连，退避时间指数增长并加随机抖动（如 1、2、4 … 上限 60 秒，±20%），复用同一个 `Bootstrap`；连接成功后重置退避。不能在 EventLoop 里 `while + sleep` 重试，会阻塞同线程的其他连接；不加抖动会在服务端重启后形成同步重连风暴。

> [!QUESTION] 怎么做优雅关闭？`shutdownGracefully` 的两个参数是什么意思？
> 顺序：从注册中心 / 负载均衡摘除 → 关闭 ServerChannel 停止 accept → 通知客户端（如 HTTP/2 GOAWAY、自定义下线帧）并等待在途请求完成 → 关闭子连接 → `workerGroup.shutdownGracefully()`、`bossGroup.shutdownGracefully()`、关闭业务线程池。`shutdownGracefully()` 默认静默期 2 秒、超时 15 秒：静默期内没有新任务提交才真正关闭，有新任务就重新计时，但总时长不超过超时。见 [优雅关闭与资源回收](#/reliability/shutdown)。

## 七、性能调优与排障

> [!QUESTION] 你会从哪些方面调优一个 Netty 服务？
> 按收益排序：① 业务逻辑移出 EventLoop；② Linux 上用 Epoll native 传输（更少的对象分配、更多 socket 选项，见 [Native 传输：Epoll、KQueue 与 io_uring](#/transport/native)）；③ 使用池化直接内存，确认没有泄漏；④ 减少系统调用：合并 flush（`FlushConsolidationHandler`）、批量写，热路径用 `voidPromise()` 减少对象分配；⑤ 合理的 `SO_BACKLOG`、水位线与超时，见 [TCP 参数与内核交互](#/transport/tcp-tuning)。Netty 在 socket 上默认开启 `TCP_NODELAY`。
>
> 追问：怎么证明调优有效？——固定负载压测对比 QPS 与 p99，用 async-profiler 火焰图看热点。见 [性能瓶颈定位与基准测试](#/perf/benchmark)。

> [!QUESTION] 线上 Netty 进程 CPU 100%，怎么排查？
> `top -H -p <pid>` 找最忙的线程 → 把线程 ID 转十六进制 → 在 `jstack` 输出里按 `nid` 找到线程栈。常见三类：EventLoop 线程在业务代码里（计算或序列化太重）；EventLoop 线程反复在 `select` 返回（空轮询，伴随 rebuilding Selector 日志）；大量小包 `writeAndFlush` 导致系统调用过多（火焰图里 `writev` 占比高）。
>
> 追问：延迟很高但 CPU 很低呢？——EventLoop 在等锁或同步 IO，jstack 里 EventLoop 线程处于 `BLOCKED` / `WAITING` 状态。

> [!QUESTION] `FlushConsolidationHandler` 解决什么问题？
> 每次 `flush` 都可能是一次 `write` / `writev` 系统调用。它把短时间内的多次 flush 合并：读循环进行中时推迟到 `channelReadComplete` 再统一 flush，否则每 `explicitFlushAfterFlushes`（默认 256）次才真正 flush 一次。高 QPS 小包场景能显著降低系统调用次数，代价是单个响应可能多等一个读循环。

## 八、源码级问题

> [!QUESTION] 一个新连接从 accept 到可读，经过了哪些源码路径？
> boss EventLoop 监听到 `OP_ACCEPT` → `NioServerSocketChannel.doReadMessages()` 调用 accept 并创建 `NioSocketChannel` → 在 ServerChannel 的 Pipeline 上 `fireChannelRead(child)` → `ServerBootstrap.ServerBootstrapAcceptor.channelRead()` 添加 childHandler、设置 childOption → `childGroup.register(child)` 由 chooser 轮询选出一个 worker EventLoop → 注册完成后触发 `channelRegistered`、`channelActive`，autoRead 为 true 时注册 `OP_READ`。见 [源码阅读路线：从 accept 到 write](#/advanced/source) 与 [Bootstrap 与连接建立](#/transport/bootstrap)。

> [!QUESTION] `write` 和 `flush` 在源码里分别做了什么？
> `write` 沿 outbound 方向到 HeadContext，调用 `unsafe.write()`：堆内 buf 会被转换成直接内存，消息加入 `ChannelOutboundBuffer` 的未刷新链表，并累加待写字节数（超过高水位就置为不可写）。`flush` 把未刷新的消息标记为待刷新，再调用 `doWrite()`：`NioSocketChannel` 把多个 buf 用 gather `writev` 一次写出，最多循环 `writeSpinCount`（默认 16）次；socket 缓冲区写满时注册 `OP_WRITE`，等可写再继续。

> [!QUESTION] `FastThreadLocal` 为什么比 `ThreadLocal` 快？
> JDK `ThreadLocal` 用 `ThreadLocalMap` 的开放地址哈希，有冲突探测；`FastThreadLocal` 在创建时分配一个全局唯一的下标，值存在线程的 `InternalThreadLocalMap` 数组里，读取就是一次数组下标访问。前提是线程是 `FastThreadLocalThread`（Netty 的 `DefaultThreadFactory` 创建的就是），普通线程会退化到借助 JDK ThreadLocal 存放这个 map 的慢路径。见 [FastThreadLocal、Recycler 与时间轮](#/core/utilities)。

> [!QUESTION] `HashedWheelTimer` 的原理和适用场景？
> 一个环形数组（默认 512 个槽），指针每个 tick（默认 100 ms）前进一格；任务按到期时间放入对应槽，并记录还需转几圈。插入 O(1)，精度是一个 tick。适合海量、对精度不敏感的超时：RPC 超时、ACK 重试、空闲检测。单个 worker 线程执行所有到期任务，任务里不能做耗时操作；应全局共享少量实例，实例过多（超过 64 个）时 Netty 会打印 `You are creating too many HashedWheelTimer instances` 警告。

> [!QUESTION] Netty 的 Future / Promise 与 JDK Future 有什么区别？
> JDK `Future` 只能阻塞 `get()`；Netty 的 `Future` 支持 `addListener`，完成时回调（通常在 Channel 的 EventLoop 上执行）；`Promise` 是可写的 Future，由操作的执行方 `setSuccess` / `setFailure`。在 EventLoop 线程里调用 `sync()` / `await()` 等待本 EventLoop 上的操作会死锁，Netty 会检测并抛 `BlockingOperationException`。见 [Future、Promise 与异步结果传递](#/core/future-promise)。

## 九、系统设计题

> [!QUESTION] 设计一个支撑百万长连接的推送网关。
> 按「容量 → 分层 → 路由 → 可靠性 → 运维」答：单机 50 万连接，堆内每连接约 2 KB、内核每连接约 2～4 KB，两台起步加冗余；连接层（Netty 网关）与逻辑层分离；Redis 记录 userId → 网关节点，带 TTL；下行经 MQ / RPC 投递到目标网关；会话内 seq + ACK + 重试 + 离线拉取保证必达；心跳按 NAT 超时自适应；重连带随机退避、发版分批摘流量。见 [IM 推送服务：在线状态、消息投递与 ACK](#/practice/im) 与 [长连接网关设计](#/practice/gateway)。

> [!QUESTION] 用 Netty 实现一个 RPC 框架，关键模块有哪些？
> 协议帧（魔数、版本、序列化类型、消息类型、请求 ID、长度），用 `LengthFieldBasedFrameDecoder` 切帧；客户端「请求 ID → Promise」等待表，超时用 `HashedWheelTimer` 清理；服务端解码后投递业务线程池，绝不在 EventLoop 上执行业务方法；连接复用与心跳；只对幂等方法重试；优雅下线时先摘注册中心再等在途请求。见 [RPC 框架骨架：请求、路由与超时](#/practice/rpc) 与 [自定义协议：从帧设计到压测](#/advanced/protocol)。

## 例子：一道排障题的完整作答

题目：「一个 Netty 网关 p99 从 5 ms 涨到 800 ms，CPU 只有 30%，你怎么查？」按五步结构作答：

1. **结论**：「CPU 不高但延迟高，第一怀疑是 EventLoop 被阻塞或排队，其次是下游慢导致写缓冲积压。」
2. **机制**：「一个 EventLoop 串行服务几千个连接，任何一次同步等待都会让同线程上所有连接的请求排队。」
3. **数字与手段**：「jstack 连续抓 3 次，间隔 1 秒，看 `nioEventLoopGroup-3-*` 是否停在 `BLOCKED` / `WAITING` 或业务类里；EventLoop 的 `pendingTasks()` 是否持续上千；`isWritable()` 为 false 的连接数和直接内存用量是否在涨。」
4. **现场案例**：「我们遇到过 handler 里同步查 Redis，Redis 一次慢查询 200 ms，同线程 3000 个连接全部跟着排队。改为异步客户端、结果用 `ctx.executor()` 回写后，p99 回到 6 ms。」
5. **取舍**：「也可以用 `DefaultEventExecutorGroup` 把这个 handler 移出 IO 线程，但它把连接固定到一个执行器，一个慢请求仍会拖住同执行器上的其他连接，所以最终还是选择了全异步。」

整段回答约 2 分钟，五个数字（5 ms、800 ms、3 次 jstack、200 ms、3000 个连接）和三个类名 / 方法名让面试官相信你真的处理过。

## 深化：当面试官问「为什么不用虚拟线程」

JDK 21 正式发布虚拟线程（JEP 444）后，这是新的高频追问。好的回答不是站队，而是讲清边界：

| 维度 | 虚拟线程 + 阻塞式 IO | Netty 事件驱动 |
| --- | --- | --- |
| 编程模型 | 同步代码，易读易调试 | 回调 / Future，学习成本高 |
| 连接规模 | 每连接一个虚拟线程，几十万可行 | 每连接只有 Channel 对象，同样可行 |
| 协议控制 | 依赖上层库 | 帧、编解码、零拷贝、水位线完全可控 |
| 内存控制 | 缓冲区多由库管理 | 池化直接内存、引用计数，精细但易泄漏 |
| 已知限制 | JDK 21～23 中 `synchronized` 内阻塞会钉住载体线程（JDK 24 起由 JEP 491 改善） | 业务阻塞会卡住 EventLoop |

结论可以是：写「请求-响应式的业务服务」，虚拟线程让同步代码也能扛高并发，是很好的选择；写「协议网关、代理、推送、中间件客户端」这类需要精细控制字节、背压与连接生命周期的组件，Netty 仍然是主流底座——gRPC、Reactor Netty、Dubbo 都建立在它之上（见 [主流框架里的 Netty：gRPC、Dubbo 与 Reactor Netty](#/advanced/ecosystem)）。两者也可以结合：Netty 负责 IO，把业务回调派发到虚拟线程执行器上。

## 常见坑

1. **只背定义不给数字**：「水位线用来控制写缓冲」不如「默认 32 KB / 64 KB，超过高水位 `isWritable()` 变 false，但 Netty 不会替你停写」。
2. **把零拷贝只说成 sendfile**：漏掉直接内存和 `CompositeByteBuf` 这两层，面试官会认为理解不完整。
3. **混淆 `ctx.write` 与 `channel.write`**：这是「Encoder 不生效」类问题的根因，答错会暴露没真正调试过 Pipeline。
4. **说「boss 线程越多 accept 越快」**：一个监听端口只注册到一个 EventLoop，多给线程没有意义。
5. **编造参数和类名**：不确定的默认值就说「以版本源码为准，我记得大约是 X」，比说错更可信。
6. **系统设计题直接上组件清单**：先给容量估算和分层，再讲组件，否则显得没有工程判断。
7. **说 Kafka 也基于 Netty**：Kafka 用的是自研的基于 JDK NIO 的网络层。

## 自测题

> [!QUESTION] 模拟面试：请在 2 分钟内讲清 Netty 的线程模型，并说明为什么业务逻辑不能放在 EventLoop 里。
> 要点：主从 Reactor，boss 负责 accept（一个端口 1 个线程），worker 默认 2 × CPU 负责读写；Channel 终身绑定一个 EventLoop，操作无锁串行。业务阻塞会让同线程上的所有连接停顿，例如一次 200 ms 的同步调用让 3000 个连接一起排队；解决是投递业务线程池或全异步，结果经 `ctx.writeAndFlush` 回到 EventLoop。最后补一句取舍：`DefaultEventExecutorGroup` 能移出 IO 线程，但同执行器上的连接仍会互相影响。

> [!QUESTION] 模拟面试：线上出现 `LEAK: ByteBuf.release() was not called`，你如何定位到具体代码？
> 要点：先在测试或预发把 `io.netty.leakDetection.level` 调到 `paranoid` 复现，报告里的「Recent access records」会列出 buf 最后被访问的调用栈；重点检查不往后传递的分支（过滤、异常、提前 return）是否 release，以及 `retain` / `retainedSlice` 是否配对。生产侧观察 `PlatformDependent.usedDirectMemory()` 是否只涨不降，修复后用压测确认直接内存曲线走平。

> [!QUESTION] 模拟面试：客户端很慢、服务端一直在推数据，会发生什么？你怎么设计保护？
> 要点：数据堆积在 `ChannelOutboundBuffer`，超过高水位 64 KB 后 `isWritable()` 变 false，但 Netty 不会阻止继续写，最终 `OutOfDirectMemoryError`。设计：在 `channelWritabilityChanged` 中暂停 / 恢复生产；对单连接积压设置上限，超限就丢弃低优先级消息或断开；代理场景联动关闭上游的 autoRead；监控不可写连接数与持续时长。

> [!QUESTION] 模拟面试：设计一个基于 Netty 的 RPC 调用，如何保证超时后不会内存泄漏？
> 要点：发送前把「请求 ID → Promise」放入等待表，同时在共享 `HashedWheelTimer` 上注册超时任务；响应到达时从等待表 remove 并取消定时任务；超时任务触发时同样 remove 并 `setFailure(TimeoutException)`。两条路径都用 remove 的返回值判断谁先到，保证只完成一次；连接断开时批量失败该连接上的所有待响应请求，避免等待表残留。

> [!QUESTION] 模拟面试：Netty 4.1 的零拷贝有哪几层？HTTPS 文件下载应该怎么做？
> 要点：直接内存省去堆到本地内存的拷贝；`CompositeByteBuf`、`wrappedBuffer`、`slice` 避免用户态合并；`DefaultFileRegion` 通过 `FileChannel.transferTo` 走 `sendfile` 实现内核态零拷贝。HTTPS 下 `SslHandler` 必须在用户态加密，`FileRegion` 不适用，改用 `ChunkedFile` + `ChunkedWriteHandler` 分块读取并加密，同时依靠水位线控制内存占用。
