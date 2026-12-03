---
level: 进阶
tags: [背压, 水位线, 写缓冲, AUTO_READ]
summary: 写缓冲、高低水位线与 AUTO_READ：如何防止慢消费者把内存打满，以及为什么「停止读取」比「无限排队」更安全。
---

# 写缓冲、水位线与背压

> [!ABSTRACT] 一句话版本
> - Netty 为每个 Channel 维护写缓冲队列；写速度快于网络发送时会积压。
> - 高低水位线通过 `channelWritabilityChanged()` 通知业务，而不是自动阻塞写入。
> - AUTO_READ=false 可在读侧限流，但恢复读取要显式调用 `read()`。

## 一、写缓冲的堆积

```java
ch.config().setWriteBufferHighWaterMark(64 * 1024);
ch.config().setWriteBufferLowWaterMark(32 * 1024);
```

超过高水位时 `channel.isWritable()` 变 false；低于低水位时恢复。中间留差值是为了避免状态反复抖动。

<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 1：写缓冲达到高水位后，业务必须主动降速">
<text class="ts" x="380" y="24" text-anchor="middle">背压的核心是把「慢」传递到生产者</text>
<rect class="b1" x="25" y="70" width="135" height="46" rx="9"/>
<rect class="b2" x="185" y="70" width="135" height="46" rx="9"/>
<rect class="b3" x="345" y="70" width="140" height="46" rx="9"/>
<rect class="b5" x="510" y="70" width="110" height="46" rx="9"/>
<rect class="b1" x="645" y="70" width="90" height="46" rx="9"/>
<line class="l" x1="160" y1="93" x2="185" y2="93" marker-end="url(#arr)"/>
<line class="l" x1="320" y1="93" x2="345" y2="93" marker-end="url(#arr)"/>
<line class="l" x1="485" y1="93" x2="510" y2="93" marker-end="url(#arr)"/>
<text class="ts" x="92" y="84" text-anchor="middle" dominant-baseline="middle">生产者</text>
<text class="ts" x="92" y="103" text-anchor="middle" dominant-baseline="middle">业务写消息</text>
<text class="ts" x="252" y="84" text-anchor="middle" dominant-baseline="middle">写缓冲</text>
<text class="ts" x="252" y="103" text-anchor="middle" dominant-baseline="middle">队列积压</text>
<text class="ts" x="415" y="84" text-anchor="middle" dominant-baseline="middle">高水位</text>
<text class="ts" x="415" y="103" text-anchor="middle" dominant-baseline="middle">isWritable=false</text>
<text class="ts" x="565" y="84" text-anchor="middle" dominant-baseline="middle">业务暂停</text>
<text class="ts" x="565" y="103" text-anchor="middle" dominant-baseline="middle">等待恢复</text>
<text class="ts" x="690" y="84" text-anchor="middle" dominant-baseline="middle">Socket</text>
<text class="ts" x="690" y="103" text-anchor="middle" dominant-baseline="middle">实际发送</text>
<rect class="bg" x="20" y="178" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="190" text-anchor="middle" dominant-baseline="middle">高低水位留差值 · AUTO_READ 要显式恢复 · 指标要监控</text>
</svg>
<figcaption>图 1：写缓冲达到高水位后，业务必须主动降速</figcaption>
</figure>

## 二、业务要自己响应

```java
@Override
public void channelWritabilityChanged(ChannelHandlerContext ctx) {
    if (ctx.channel().isWritable()) flushPending();
    else pauseProducing();
}
```

Netty 不会替你停止生产。忽略 writable 状态，队列会一直涨到 OOM。

## 三、读侧限流

```java
ch.config().setAutoRead(false);
// 处理完一批后 ch.read();
```

适合消费速度不稳定的场景。要注意：关闭 AUTO_READ 后必须确保有地方重新调用 read()，否则连接会「假死」。

## 四、评测指标

关注三个指标：写缓冲字节数、writable=false 持续时间、事件循环任务队列长度。

> [!NOTE] 背压不是限流
> 背压保护自身内存；限流保护下游服务。两者都要做，但位置不同。

## 例子：暂停与恢复生产

```java
private final Queue<ByteBuf> pending = new ArrayDeque<>();

@Override
public void channelWritabilityChanged(ChannelHandlerContext ctx) {
    if (ctx.channel().isWritable()) {
        while (!pending.isEmpty() && ctx.channel().isWritable()) {
            ctx.write(pending.poll());
        }
        ctx.flush();
    }
}
```

## 深化：水位线的取值

- 高水位太低会频繁 false，导致生产反复停顿；太高则内存峰值大。
- 按「单次突发量 × 可接受时长」估算，再用压测校准。
- 多 Channel 共享的 EventLoop 也要看整体任务队列，不能只看单连接。

> [!TIP] 区分写失败与背压
> 写失败是连接问题；writable=false 是速度问题。处理路径不同。

## 进阶：跨 Channel 的全局背压

单 Channel 水位线只能保护该连接。若一个慢消费者占用大量 EventLoop 时间，同线程其他连接也会受影响。

更完整的方案：

- 在事件循环维度统计任务队列长度；
- 对慢连接做分级：暂停读 → 丢弃低优先级消息 → 断开；
- 关键业务使用独立 EventLoopGroup 隔离。

背压策略要可观测：记录触发次数、持续时间和恢复时间，便于复盘。

## 常见坑

1. 忽略 channelWritabilityChanged
2. 高水位与低水位设成相同值
3. 关闭 AUTO_READ 后忘记 read()
4. 用 Thread.sleep 做背压
5. 把背压当成限流用

## 自测题

> [!QUESTION] 高低水位线的作用是什么？
> 超过高水位时 isWritable 变 false，低于低水位恢复；通知业务调整生产速度，差值避免震荡。

> [!QUESTION] Netty 会自动阻塞写入吗？
> 不会。它只改变 Channel 的可写状态，业务必须监听 channelWritabilityChanged 并主动降速。

> [!QUESTION] AUTO_READ=false 后要注意什么？
> 必须确保有逻辑重新调用 read()，否则连接不再读取事件，表现为假死。

> [!QUESTION] 背压与限流的区别是什么？
> 背压保护自身内存与队列；限流保护下游服务容量，两者作用位置不同。
