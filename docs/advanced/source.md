---
level: 进阶
tags: [源码阅读, Unsafe, ChannelOutboundBuffer, 断点, 调用栈, 任务队列]
summary: 六步主路径的具体入口方法、write 与 flush 为什么分成两条路径、Unsafe 这层抽象解决了什么，以及怎么用断点和调用栈笔记代替通读。
---

# 源码阅读路线：从 accept 到 write

> [!ABSTRACT] 一句话版本
> - **先画骨架再填细节**：`accept → register → read → decode → write → flush` 六步，别从类图开始。
> - `write()` 只是**入队到 `ChannelOutboundBuffer`**，`flush()` 才真正发起系统调用——这是最值得先读懂的一条分界。
> - `Unsafe` 是 Channel 的**内部传输接口**（和 `sun.misc.Unsafe` 无关），不同传输的差异几乎都在它的实现里。
> - 所有跨线程的操作最终都变成 EventLoop 的**队列任务**，这是单线程语义的实现方式。
> - **带着具体问题读**，并把调用栈记进笔记、标上版本号——否则读完就忘。

> [!NOTE] 分工
> 本页讲**怎么读**。
> `NioEventLoop.run()` 那个循环本身的细节见 [NioEventLoop 内部](#/core/eventloop)；线程归属与 chooser 见 [Reactor 线程模型](#/core/reactor)；池化分配器的内部结构见 [内存池、泄漏检测与直接内存](#/perf/memory)。

## 一、先画骨架

<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 1：源码阅读的六步主路径，先有骨架再看细节">
<text class="ts" x="380" y="24" text-anchor="middle">源码不是从第一行读到最后一行</text>
<rect class="b1" x="25" y="66" width="130" height="44" rx="9"/>
<rect class="b2" x="175" y="66" width="130" height="44" rx="9"/>
<rect class="b3" x="325" y="66" width="130" height="44" rx="9"/>
<rect class="b5" x="475" y="66" width="130" height="44" rx="9"/>
<rect class="b1" x="625" y="66" width="110" height="44" rx="9"/>
<line class="l" x1="155" y1="88" x2="175" y2="88" marker-end="url(#arr)"/>
<line class="l" x1="305" y1="88" x2="325" y2="88" marker-end="url(#arr)"/>
<line class="l" x1="455" y1="88" x2="475" y2="88" marker-end="url(#arr)"/>
<line class="l" x1="605" y1="88" x2="625" y2="88" marker-end="url(#arr)"/>
<text class="ts" x="90" y="79" text-anchor="middle" dominant-baseline="middle">accept</text>
<text class="ts" x="90" y="98" text-anchor="middle" dominant-baseline="middle">新连接</text>
<text class="ts" x="240" y="79" text-anchor="middle" dominant-baseline="middle">register</text>
<text class="ts" x="240" y="98" text-anchor="middle" dominant-baseline="middle">绑定 EventLoop</text>
<text class="ts" x="390" y="79" text-anchor="middle" dominant-baseline="middle">read</text>
<text class="ts" x="390" y="98" text-anchor="middle" dominant-baseline="middle">分配 ByteBuf</text>
<text class="ts" x="540" y="79" text-anchor="middle" dominant-baseline="middle">decode</text>
<text class="ts" x="540" y="98" text-anchor="middle" dominant-baseline="middle">Pipeline 传播</text>
<text class="ts" x="680" y="79" text-anchor="middle" dominant-baseline="middle">write/flush</text>
<text class="ts" x="680" y="98" text-anchor="middle" dominant-baseline="middle">写缓冲→socket</text>
<rect class="bg" x="20" y="178" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="190" text-anchor="middle" dominant-baseline="middle">问题驱动 · 断点验证 · 先主路径后支线</text>
</svg>
<figcaption>图 1：源码阅读的六步主路径，先有骨架再看细节</figcaption>
</figure>

每一步的入口方法：

| 步骤 | 入口 | 看什么 |
| --- | --- | --- |
| 事件循环 | `NioEventLoop.run()` | select → processSelectedKeys → runAllTasks 三段 |
| accept | `NioServerSocketChannel.doReadMessages()` | 接受连接并创建子 Channel |
| register | `AbstractChannel.AbstractUnsafe.register()` | 为什么一个 Channel 只绑一个 EventLoop |
| read | `AbstractNioByteChannel.NioByteUnsafe.read()` | `allocHandle` 怎么决定每次读多少 |
| decode | `AbstractChannelHandlerContext.invokeChannelRead()` | 事件怎么沿 Pipeline 传播 |
| write | `AbstractChannel.AbstractUnsafe.write()` | 入队，**不发送** |
| flush | `NioSocketChannel.doWrite()` | 真正的 syscall 在这里 |

**建议的阅读顺序就是这张表的顺序**。先把 `run()` 那个循环看明白，后面所有东西都挂在它上面；跳着读很容易迷失在类继承体系里。

## 二、`write` 只入队，`flush` 才发送

这是整个源码里最值得先读懂的一条分界，也是最常被误解的地方。

<figure class="fig">
<svg viewBox="0 0 760 260" class="dg" role="img" aria-label="图 2：write 把消息放进 ChannelOutboundBuffer，flush 才调用 doWrite 发出">
<text class="th" x="380" y="36" text-anchor="middle">write 只入队，flush 才写 socket</text>
<rect class="b1" x="40" y="60" width="280" height="34" rx="8"/>
<text class="tm" x="180" y="77" text-anchor="middle" dominant-baseline="middle">ctx.write(msg)</text>
<line class="l" x1="180" y1="94" x2="180" y2="106" marker-end="url(#arr)"/>
<rect class="b1" x="40" y="106" width="280" height="34" rx="8"/>
<text class="tm" x="180" y="123" text-anchor="middle" dominant-baseline="middle">HeadContext.write</text>
<line class="l" x1="180" y1="140" x2="180" y2="152" marker-end="url(#arr)"/>
<rect class="b1" x="40" y="152" width="280" height="34" rx="8"/>
<text class="tm" x="180" y="169" text-anchor="middle" dominant-baseline="middle">ChannelOutboundBuffer</text>
<text class="ts" x="180" y="200" text-anchor="middle">只是入队，没发出去</text>
<rect class="b2" x="440" y="60" width="280" height="34" rx="8"/>
<text class="tm" x="580" y="77" text-anchor="middle" dominant-baseline="middle">ctx.flush()</text>
<line class="la" x1="580" y1="94" x2="580" y2="106" marker-end="url(#arr-a)"/>
<rect class="b2" x="440" y="106" width="280" height="34" rx="8"/>
<text class="tm" x="580" y="123" text-anchor="middle" dominant-baseline="middle">AbstractUnsafe.flush</text>
<line class="la" x1="580" y1="140" x2="580" y2="152" marker-end="url(#arr-a)"/>
<rect class="b2" x="440" y="152" width="280" height="34" rx="8"/>
<text class="tm" x="580" y="169" text-anchor="middle" dominant-baseline="middle">NioSocketChannel.doWrite</text>
<text class="ts" x="580" y="200" text-anchor="middle">这里才真的 syscall</text>
<rect class="bg" x="40" y="214" width="680" height="32" rx="9"/>
<text class="ts" x="380" y="230" text-anchor="middle" dominant-baseline="middle">排查「消息没发出去」时，先确认是不是漏了 flush</text>
</svg>
<figcaption>图 2：两条路径分开，是批量写和水位线能成立的前提</figcaption>
</figure>

读懂这条分界能同时解释三件事：

1. **为什么会有 `writeAndFlush`**——因为单独的 `write` 真的不发送；
2. **水位线统计的是什么**——`ChannelOutboundBuffer` 里累积的字节数，所以 `write` 不 `flush` 也会让 `isWritable()` 变 false（见 [写缓冲、水位线与背压](#/perf/backpressure)）；
3. **批量写为什么有效**——多次 `write` 一次 `flush`，N 次入队只换来一次系统调用（见 [长连接网关设计](#/practice/gateway)）。

线上"消息没发出去但也没报错"的问题，十次有八次是漏了 `flush`。

## 三、两个关键抽象

**① `Unsafe`：Channel 的内部传输接口。**

它和 `sun.misc.Unsafe` 完全没有关系，名字只是在表达"这些方法不该被业务代码直接调"。它把**注册、读、写、关闭、绑定**这些底层动作从 Channel 的公共 API 里隔离出来。

理解这层之后再去对比 `NioSocketChannel` 和 `EpollSocketChannel`，你会发现**上层流程几乎一模一样，差异全在 Unsafe 和 `doRead` / `doWrite` 的实现里**。这正是 Netty 能用同一套 Pipeline 支持 NIO、Epoll、KQueue、本地传输的原因。

**② 任务队列：单线程语义的实现方式。**

所有跨线程的操作——注册、写出、修改 Pipeline、定时任务——最终都变成往 EventLoop 的队列里投一个任务。源码里反复出现的模式是：

```java
if (eventLoop.inEventLoop()) {
    doSomething();                      // 已经在目标线程，直接做
} else {
    eventLoop.execute(this::doSomething);   // 否则包装成任务投过去
}
```

这个 `if` 是理解 Netty 并发模型的钥匙。看到它就知道：**这个操作保证在 Channel 自己的 EventLoop 上串行执行**，所以内部不需要加锁。

## 四、带着问题读

没有具体问题时读源码，几乎一定会陷进类爆炸里然后放弃。几个好的切入问题：

| 问题 | 从哪进去 |
| --- | --- |
| 为什么一个 Channel 只绑一个 EventLoop？ | `AbstractUnsafe.register()` |
| 每次 read 到底读多少字节？ | `allocHandle` / `AdaptiveRecvByteBufAllocator` |
| 写缓冲什么时候真的发出去？ | `flush()` → `doWrite()` |
| 跨线程调用为什么不用加锁？ | 任意一处 `inEventLoop()` 判断 |
| 定时任务怎么执行？ | `runAllTasks()` 与调度队列 |
| 为什么 outbound 异常不走 exceptionCaught？ | `AbstractChannelHandlerContext.invokeWrite` 的异常处理 |

每个问题都能在一两个小时内读出答案，而且读完会留下**可复用的结论**——这比"我读过 Netty 源码"有用得多。

## 例子：一条断点清单

在本地起一个最小 demo，按这个顺序打条件断点，一次请求就能把主路径走完：

```text
NioEventLoop.processSelectedKey              // 这次是什么事件（ACCEPT/READ/WRITE）
NioServerSocketChannel.doReadMessages        // accept 出来的子 Channel
AbstractUnsafe.register0                     // 绑定到了哪条 EventLoop 线程
NioByteUnsafe.read                           // allocHandle 这次要读多少
AbstractChannelHandlerContext.invokeChannelRead  // Handler 的实际顺序
AbstractUnsafe.write                         // 进了 ChannelOutboundBuffer
NioSocketChannel.doWrite                     // 实际写出了几个 ByteBuffer
```

两个让断点更好用的技巧：

- **用条件断点过滤**。加上 `msg.toString().contains("your-marker")` 之类的条件，否则心跳和其他连接的事件会让你不停地按继续。
- **看调用栈而不只是当前行**。IDE 的调用栈面板能直接告诉你"是谁调到这里的"，这比顺着代码往上找快得多。

## 深化：记调用栈，并标上版本

读源码最大的浪费是**读完就忘**。两个月后遇到同类问题，又得从头来一遍。

有效的笔记只需要记三样：

**① 问题 → 结论 → 关键调用栈。**

```text
Q: 为什么 ctx.write 之后消息没发出去？
A: write 只把消息加进 ChannelOutboundBuffer，要 flush 才调 doWrite。
   AbstractChannelHandlerContext.write
   → HeadContext.write
   → AbstractUnsafe.write
   → ChannelOutboundBuffer.addMessage     ← 停在这里，不往下走
   （flush 路径才有 NioSocketChannel.doWrite）
   Netty 4.1.x
```

**② 标注源码版本。** Netty 4.1 的小版本之间实现差异不小（内存池参数、累积器策略、native 传输都变过）。不标版本的笔记过两年就不知道还对不对了。

**③ 关注接口，而不是实现类的细节。** `Channel`、`EventLoop`、`ByteBuf`、`ChannelHandlerContext` 这几个抽象十年没怎么变，而 `PooledByteBufAllocator` 的内部结构改过好几轮。**记抽象的职责边界，比记某个类的字段布局保值得多。**

> [!TIP] 不要一次读完所有分支
> 主路径之外还有大量分支：半关闭、OOB 数据、各种 native 优化、异常路径。第一遍全部跳过——它们存在的理由，往往要等你踩到对应的坑之后才能理解。

## 常见坑

1. **从类图开始逐类阅读**
   现象：读了两天还没搞清一次请求怎么走的。
   原因：Netty 的类很多，但主路径只有一条。
   修复：先画六步骨架，再按顺序填。

2. **笔记不标源码版本**
   现象：按笔记去找某个方法，发现根本不存在。
   原因：4.1 的小版本之间实现有差异。
   修复：每条笔记标上版本号。

3. **只看实现不看抽象**
   现象：换个传输类型就又不认识了。
   原因：差异都在 Unsafe 实现里，上层流程其实一样。
   修复：先理解 `Channel` / `Unsafe` 的职责划分。

4. **不跑 demo 只读代码**
   现象：以为读懂了，一问细节说不清。
   原因：缺少执行时的实际数值。
   修复：本地最小 demo + 条件断点。

5. **没有问题就开始读**
   现象：读完记不住任何东西。
   原因：没有锚点。
   修复：带一个具体问题进去，读到答案就停。

6. **把心跳和其他连接的事件也调进断点**
   现象：按继续按到崩溃。
   原因：断点没加条件。
   修复：用消息内容或 channel id 做条件过滤。

## 自测题

> [!QUESTION] 源码阅读该从哪里开始？为什么不从类图开始？
> 从 `NioEventLoop.run()` 的 select → processSelectedKeys → runAllTasks 三段开始，再按 accept → register → read → decode → write → flush 的顺序走。Netty 类很多但主路径只有一条，从类图开始会迷失在继承体系里。

> [!QUESTION] `write` 和 `flush` 在源码里分别走到哪里？
> `write` 沿 Pipeline 走到 `HeadContext.write` → `AbstractUnsafe.write`，最终只是把消息加进 `ChannelOutboundBuffer`；`flush` 才走到 `NioSocketChannel.doWrite` 发起真正的系统调用。

> [!QUESTION] Netty 的 `Unsafe` 是什么？理解它有什么用？
> 它是 Channel 的内部传输接口，和 `sun.misc.Unsafe` 无关，封装了注册、读、写、关闭等底层动作。理解之后会发现不同传输（NIO/Epoll/KQueue）的上层流程几乎一致，差异都在 Unsafe 与 `doRead`/`doWrite` 的实现里。

> [!QUESTION] 源码里反复出现的 `inEventLoop()` 判断意味着什么？
> 当前线程就是目标 EventLoop 则直接执行，否则包装成任务投递过去。它是单线程语义的实现方式——看到它就知道这个操作会在 Channel 自己的线程上串行执行，内部不需要加锁。

> [!QUESTION] 源码笔记该记什么？
> 问题、结论、关键调用栈三样，并标注源码版本。关注接口抽象（Channel / EventLoop / ByteBuf）而不是某个实现类的字段布局——前者十年没怎么变，后者改过好几轮。
