---
level: 进阶
tags: [Pipeline, Handler, 责任链, inbound, outbound]
summary: ChannelPipeline 与 Handler 责任链：inbound/outbound 传播方向、Handler 共享与线程约束，以及上下文参数选择的坑。
---

# ChannelPipeline 与 Handler 责任链

> [!ABSTRACT] 一句话版本
> - Pipeline 是 Handler 的有序链表：inbound 从头传播，outbound 从尾传播。
> - `@Sharable` 的 Handler 才能被多个 Channel 共用；有状态的 Handler 必须每个 Channel 一个实例。
> - 调用 `channel.write()` 从尾部开始 outbound，调用 `ctx.write()` 从当前 Handler 的前一个开始。

## 一、事件传播方向

```java
ch.pipeline()
   .addLast("ssl", sslHandler)
   .addLast("frame", frameDecoder)
   .addLast("codec", codec)
   .addLast("biz", bizHandler);
```

inbound（read）：head → ssl → frame → codec → biz → tail
outbound（write）：biz → codec → ssl → head → socket

这也解释了为什么编解码器要放在业务 Handler 前面：读的时候先解码，写的时候后编码。

<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 1：inbound 从头到尾；write 从尾到头，ssl 仍在最后一道">
<text class="ts" x="380" y="24" text-anchor="middle">Pipeline 的顺序就是协议层次</text>
<rect class="b1" x="25" y="62" width="130" height="44" rx="9"/>
<rect class="b2" x="180" y="62" width="130" height="44" rx="9"/>
<rect class="b3" x="335" y="62" width="130" height="44" rx="9"/>
<rect class="b5" x="490" y="62" width="130" height="44" rx="9"/>
<rect class="b1" x="645" y="62" width="90" height="44" rx="9"/>
<line class="l" x1="155" y1="84" x2="180" y2="84" marker-end="url(#arr)"/>
<line class="l" x1="310" y1="84" x2="335" y2="84" marker-end="url(#arr)"/>
<line class="l" x1="465" y1="84" x2="490" y2="84" marker-end="url(#arr)"/>
<line class="l" x1="620" y1="84" x2="645" y2="84" marker-end="url(#arr)"/>
<text class="ts" x="90" y="75" text-anchor="middle" dominant-baseline="middle">head</text>
<text class="ts" x="90" y="94" text-anchor="middle" dominant-baseline="middle">读起点</text>
<text class="ts" x="245" y="75" text-anchor="middle" dominant-baseline="middle">ssl</text>
<text class="ts" x="245" y="94" text-anchor="middle" dominant-baseline="middle">inbound</text>
<text class="ts" x="400" y="75" text-anchor="middle" dominant-baseline="middle">frame</text>
<text class="ts" x="400" y="94" text-anchor="middle" dominant-baseline="middle">拆包</text>
<text class="ts" x="555" y="75" text-anchor="middle" dominant-baseline="middle">codec</text>
<text class="ts" x="555" y="94" text-anchor="middle" dominant-baseline="middle">解码</text>
<text class="ts" x="690" y="75" text-anchor="middle" dominant-baseline="middle">biz</text>
<text class="ts" x="690" y="94" text-anchor="middle" dominant-baseline="middle">业务</text>
<rect class="bg" x="20" y="178" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="190" text-anchor="middle" dominant-baseline="middle">ctx.write 从当前往前 · channel.write 从尾部开始</text>
</svg>
<figcaption>图 1：inbound 从头到尾；write 从尾到头，ssl 仍在最后一道</figcaption>
</figure>

## 二、ctx.write 与 channel.write

| 调用 | 起点 | 典型用途 |
| --- | --- | --- |
| `ctx.write(msg)` | 当前 Handler 的前一个 | 转换后继续走后续编码 |
| `channel.write(msg)` | Pipeline 尾部 | 从业务层发起一次完整写出 |

在 encoder 里误用 `channel.write()` 会造成死循环：消息又从尾部走回自己。

## 三、Sharable 与状态

无状态 Handler 可加 `@Sharable` 复用；带 connection 级状态（如握手状态、计数器）的 Handler 不能共享。

判断标准：这个 Handler 的字段是否会随一次连接变化？会变就不能共享。

## 四、异常传播

`exceptionCaught()` 默认向 tail 传播并打印日志。若某个 Handler 吞掉异常但不关闭连接，调用方可能一直等到超时。

> [!CAUTION] 编解码失败必须关连接
> 帧边界错乱后继续读，通常只会错上加错。解码失败时记录上下文并 `ctx.close()`。

## 例子：一次错误的 write 回环

业务 Handler 调 `channel.write(decodedMsg)`，而 encoder 内部又调 `channel.write(encodedBuf)`：

```text
tail → encoder → head → socket   （业务写出）
tail → encoder → head → socket   （encoder 自己又发起一次）
```

结果每条消息写两遍、CPU 翻倍。正确做法是 encoder 用 `ctx.write(encodedBuf, promise)`。

## 深化：Handler 顺序决定语义

- TLS Handler 必须最先处理读、最后处理写，因此它通常放在 inbound 头部。
- 帧解码器必须在业务 Handler 之前；心跳响应一般放在业务之后，避免影响协议帧。
- 动态增删 Handler 必须发生在 EventLoop 线程，否则可能与事件传播并发。

> [!TIP] 把 Pipeline 画出来
> 线上出问题时，打印 `pipeline.toString()` 并贴在工单里，能省掉大量“到底装了哪些 Handler”的争论。

## 进阶：Pipeline 的线程安全边界

`Pipeline` 的修改方法（`addLast`/`remove`）会检查调用线程是否为 Channel 的 EventLoop；不是则把操作包装成任务投递。

但 Handler 内部的**业务字段**不受保护：如果你在业务线程池里改 Handler 的状态，仍然会与 EventLoop 上的读写竞争。

经验规则：Handler 的字段要么是 final/不可变，要么只在 EventLoop 内访问；需要跨线程共享的状态放到 Channel.attr() 或外部并发容器。

## 常见坑

1. 在 encoder 里调用 channel.write 造成回环
2. 有状态 Handler 标注 @Sharable
3. 编解码失败不关连接
4. 跨线程 addLast/remove
5. 心跳 Handler 放在帧解码器之前

## 自测题

> [!QUESTION] inbound 与 outbound 的传播方向分别是什么？
> inbound 从 head 到 tail，outbound 从 tail 到 head；因此解码器在前、编码器在后（从读的角度）。

> [!QUESTION] ctx.write 与 channel.write 的区别是什么？
> ctx.write 从当前 Handler 的前一个开始 outbound；channel.write 从 Pipeline 尾部开始，容易在 encoder 中造成回环。

> [!QUESTION] 什么样的 Handler 才能加 @Sharable？
> 无状态、字段不随连接变化的 Handler；有连接级状态的 Handler 必须每个 Channel 一个实例。

> [!QUESTION] 解码失败后为什么应该关闭连接？
> 帧边界已不可信，继续读只会产生更多错误帧；关连接并让客户端重连是更稳的恢复方式。
