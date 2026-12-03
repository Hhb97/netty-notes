---
level: 进阶
tags: [Reactor, EventLoop, 线程模型, Netty]
summary: Reactor 线程模型与 EventLoopGroup：单线程与多线程 Reactor 的选择、线程数设置与任务投递的正确姿势。
---

# Reactor 线程模型与 EventLoopGroup

> [!ABSTRACT] 一句话版本
> - Netty 默认的 Reactor 模型是「一个 EventLoop 管多个 Channel，一个 Channel 只绑定一个 EventLoop」。
> - Boss 组负责 accept，Worker 组负责读写；把业务逻辑塞进 Worker 会拖垮整个事件循环。
> - 线程数不是越大越好：默认 `2 × CPU 核数` 是起点，最终要以压测的 p99 延迟为准。

## 一、模型结构

```java
EventLoopGroup boss = new NioEventLoopGroup(1);
EventLoopGroup worker = new NioEventLoopGroup(); // 默认 2*CPU
ServerBootstrap b = new ServerBootstrap();
b.group(boss, worker).channel(NioServerSocketChannel.class);
```

一个 Channel 注册到一个 EventLoop 后，它的所有 I/O 事件都由同一个线程处理，**天然避免连接内的并发竞争**。

<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 1：Boss / Worker 与 Channel 的线程归属，业务应尽快离开 EventLoop">
<text class="ts" x="380" y="24" text-anchor="middle">一个 Channel 只属于一个 EventLoop</text>
<rect class="b1" x="25" y="62" width="145" height="46" rx="9"/>
<rect class="b2" x="200" y="62" width="145" height="46" rx="9"/>
<rect class="b3" x="375" y="40" width="140" height="42" rx="9"/>
<rect class="b3" x="375" y="98" width="140" height="42" rx="9"/>
<rect class="b5" x="550" y="62" width="185" height="46" rx="9"/>
<line class="l" x1="170" y1="85" x2="200" y2="85" marker-end="url(#arr)"/>
<line class="l" x1="345" y1="76" x2="375" y2="61" marker-end="url(#arr)"/>
<line class="l" x1="345" y1="94" x2="375" y2="119" marker-end="url(#arr)"/>
<line class="l" x1="515" y1="61" x2="550" y2="76" marker-end="url(#arr)"/>
<line class="l" x1="515" y1="119" x2="550" y2="94" marker-end="url(#arr)"/>
<text class="ts" x="97" y="76" text-anchor="middle" dominant-baseline="middle">Boss EventLoop</text>
<text class="ts" x="97" y="95" text-anchor="middle" dominant-baseline="middle">accept 注册</text>
<text class="ts" x="272" y="76" text-anchor="middle" dominant-baseline="middle">Worker 组</text>
<text class="ts" x="272" y="95" text-anchor="middle" dominant-baseline="middle">多个 EventLoop</text>
<text class="ts" x="445" y="52" text-anchor="middle" dominant-baseline="middle">Channel A</text>
<text class="ts" x="445" y="71" text-anchor="middle" dominant-baseline="middle">绑定 EL-1</text>
<text class="ts" x="445" y="110" text-anchor="middle" dominant-baseline="middle">Channel B</text>
<text class="ts" x="445" y="129" text-anchor="middle" dominant-baseline="middle">绑定 EL-2</text>
<text class="ts" x="642" y="76" text-anchor="middle" dominant-baseline="middle">业务线程池</text>
<text class="ts" x="642" y="95" text-anchor="middle" dominant-baseline="middle">耗时逻辑</text>
<rect class="bg" x="20" y="178" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="190" text-anchor="middle" dominant-baseline="middle">IO 线程不跑业务 · 线程数看 p99 · 定时任务用时间轮</text>
</svg>
<figcaption>图 1：Boss / Worker 与 Channel 的线程归属，业务应尽快离开 EventLoop</figcaption>
</figure>

## 二、线程数怎么定

| 场景 | 建议起点 |
| --- | --- |
| 纯 IO 转发、CPU 轻 | CPU 核数 × 2 |
| 协议编解码较重 | 按 CPU 核数，避免上下文切换 |
| 混合业务处理 | IO 与业务线程池分离 |

判断标准不是线程利用率，而是**p99 延迟与任务队列长度**。线程太多会增加切换到错误的 EventLoop 的概率。

## 三、任务投递

```java
ctx.executor().execute(() -> {...});          // 在 Channel 所属 EventLoop
worker.submit(() -> {...});                    // 任意一个 Worker EventLoop
channel.eventLoop().execute(() -> {...});      // 指定 Channel 的 EventLoop
```

如果当前线程就是目标 EventLoop，Netty 会直接执行，不再入队。跨线程投递才需要队列。

## 四、时间轮任务

EventLoop 自带时间轮，适合大量短周期定时任务（心跳、超时）：

```java
ctx.executor().schedule(() -> ctx.close(), 30, TimeUnit.SECONDS);
```

它比 `ScheduledThreadPoolExecutor` 更轻，但精度受事件循环阻塞影响；不能在里面做重任务。

## 例子：验证线程归属

在 Handler 里打印线程名：

```java
@Override
public void channelRead(ChannelHandlerContext ctx, Object msg) {
    System.out.println(Thread.currentThread().getName());
    ctx.fireChannelRead(msg);
}
```

若同一个 Channel 的日志线程名不一致，说明有跨线程直接调用了 pipeline，应改为 `eventLoop().execute()`。

## 深化：线程归属错误是性能问题的第一嫌疑

- 在 EventLoop 里调用阻塞 API，会让所有共享该 EventLoop 的连接一起变慢。
- 跨线程操作 Channel 时，使用 `eventLoop().execute()` 而不是直接调用，避免并发修改 pipeline。
- 要统计每个 EventLoop 的任务积压，可在 `pendingTasks()` 上做采样。

> [!TIP] 用 p99 而不是平均值调线程数
> 平均值会被大量快速请求稀释，真正影响体验的是尾部延迟。

## 进阶：NIO 空轮询与 EventLoop 修复

JDK NIO Selector 曾存在空轮询导致 CPU 100% 的问题。Netty 的 `NioEventLoop` 通过统计 select 返回 0 的次数，超过阈值后重建 Selector。

理解这个修复有两个意义：

- 不要随意替换 `NioEventLoop` 的 select 逻辑；
- 若线上看到某 EventLoop 线程 CPU 长期 100%，先查是否命中了这个路径，而不是盲目加线程。

## 常见坑

1. 把业务 DB 调用写在 channelRead0
2. Boss 线程数设成 CPU 核数
3. 线程越多越好
4. 跨线程直接操作 pipeline
5. 在 EventLoop 定时任务里做聚合计算

## 自测题

> [!QUESTION] Netty Reactor 模型中 Channel 与 EventLoop 的关系是什么？
> 一个 Channel 注册后只绑定一个 EventLoop，其所有 I/O 事件由同一线程处理，避免连接内并发竞争。

> [!QUESTION] Boss 与 Worker 组分别负责什么？
> Boss 负责 accept 与注册，Worker 负责已建立连接的读写事件。

> [!QUESTION] 为什么不能把数据库调用放在 EventLoop？
> EventLoop 单线程管理多个 Channel，阻塞会拖慢同线程所有连接，造成尾部延迟与超时雪崩。

> [!QUESTION] 如何给指定 Channel 投递任务？
> 用 `channel.eventLoop().execute()` 或 `ctx.executor().execute()`；若当前线程已是目标 EventLoop，则直接执行。
