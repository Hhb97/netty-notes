---
level: 进阶
tags: [源码阅读, Netty 源码, accept, write, EventLoop]
summary: Netty 源码阅读路线：从 accept 到 read、从 write 到 flush，沿着调用链理解结构，而不是从类图开始。
---

# 源码阅读路线：从 accept 到 write

> [!ABSTRACT] 一句话版本
> - 读源码要先有一条具体问题链，例如「一个连接如何被注册到 EventLoop」。
> - 从 `NioEventLoop.run()` 看事件循环骨架，再看 `processSelectedKey()` 分发到 Channel。
> - 写路径关注写缓冲、任务队列与 flush 时机；读路径关注 ByteBuf 分配与 handler 传播。

## 一、读源码的顺序

1. `NioEventLoop.run()`：select → processSelectedKeys → runAllTasks；
2. `NioServerSocketChannel.doAccept()`：接受连接并创建子 Channel；
3. `AbstractNioChannel.AbstractNioUnsafe.read()`：分配 ByteBuf 并 fireChannelRead；
4. `AbstractChannel.AbstractUnsafe.write()`：写入缓冲队列；
5. `flush()`：把队列中的数据交给 `doWrite()`。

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

## 二、两个关键设计

- **Unsafe 接口**：封装传输层细节，把「做什么」与「怎么做」分离；
- **任务队列**：所有 Channel 上的操作最终落到 EventLoop 的任务队列，保证单线程语义。

## 三、带着问题读

| 问题 | 入口 |
| --- | --- |
| 为什么 Channel 只绑定一个 EventLoop？ | `register()` |
| inbound buffer 从哪来？ | `allocHandle.allocate()` |
| 写缓冲何时 flush？ | `flush()` / `doWrite()` |
| 定时任务如何执行？ | `runAllTasks()` 的时间轮 |

> [!TIP] 打断点比读一百行更有用
> 在本地最小 demo 上打条件断点，观察调用栈与变量值。

## 四、不要一上来读全量

Netty 类很多，但一次请求的主路径很长。先画出「accept → register → read → decode → write → flush」六步图，再逐步填充细节。

## 例子：条件断点清单

```text
NioEventLoop.processSelectedKey        // 看事件类型
AbstractNioChannel.doReadBytes         // 看每次读多少
AbstractChannelHandlerContext.invokeChannelRead // 看 handler 顺序
AbstractChannel.AbstractUnsafe.write   // 看写缓冲队列
NioSocketChannel.doWrite               // 看实际写出的 ByteBuf 数量
```

## 深化：记录调用栈

- 每读一个关键类，把调用栈贴进笔记；下次遇到同类问题能直接定位。
- 关注接口（Channel、EventLoop、ByteBuf）而不是实现类枪细节，抽象更稳定。
- 版本差异大，笔记要标注源码版本。

> [!TIP] 源码服务于问题
> 没有具体问题时读源码，很容易陷入类爆炸而记不住。

## 进阶：Unsafe 与分层

Netty 的 `Unsafe` 不是 Java 安全里的 Unsafe，而是 Channel 的内部传输接口。它把「注册、读、写、关闭」这些底层动作从 Channel 的公共 API 中隔离出来。

理解这层抽象后，读 `NioSocketChannel`、`EpollSocketChannel` 时你会发现：上层流程几乎一样，差异都在 Unsafe 实现里。这正是 Netty 能支持多种传输的原因。

## 常见坑

1. 从类图开始逐类阅读
2. 不标注源码版本
3. 只看实现不看接口抽象
4. 不在本地跑 demo 打断点
5. 把所有分支一次读完

## 自测题

> [!QUESTION] 源码阅读建议从哪个入口开始？
> 从 NioEventLoop.run() 与 accept/register 路径开始，建立事件循环骨架。

> [!QUESTION] inbound ByteBuf 从哪里分配？
> 在 AbstractNioChannel 的 read 路径中通过 allocHandle 从 Channel 的 allocator 分配。

> [!QUESTION] write 与 flush 的关系是什么？
> write 把数据放入写缓冲队列，flush 才把队列交给 doWrite 发送到 socket。

> [!QUESTION] 为什么不建议一开始读全量源码？
> Netty 类很多且主路径很长；先画六步骨架再填充细节，效率更高。
