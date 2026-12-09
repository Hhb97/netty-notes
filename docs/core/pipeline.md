---
level: 进阶
tags: [Pipeline, Handler, 责任链, inbound, outbound, 异常传播]
summary: Pipeline 是带两个哨兵的双向链表：事件会跳过方向不匹配的 Handler，ctx.write 与 channel.write 起点不同，而 outbound 异常根本不走 exceptionCaught。
---

# ChannelPipeline 与 Handler 责任链

> [!ABSTRACT] 一句话版本
> - Pipeline 是一条双向链表，两端各有一个哨兵：`head` 负责真正的 socket 读写，`tail` 负责兜底（丢弃未处理的消息并记日志）。
> - 事件传播会**跳过方向不匹配的 Handler**：outbound 事件只经过 outbound Handler，inbound 事件只经过 inbound Handler。
> - `ctx.write()` 从当前 Handler 的**前一个** outbound 开始；`channel.write()` 从 **tail** 开始，在 encoder 里误用会绕回自己。
> - **outbound 异常不触发 `exceptionCaught`**，而是让对应的 `ChannelPromise` 失败；只盯 `exceptionCaught` 会漏掉一整类写失败。
> - 没加 `@Sharable` 的 Handler 实例被复用时会直接抛 `ChannelPipelineException`，这是框架替你拦下的。

> [!NOTE] 分工
> 本页讲**链表结构与事件传播规则**。
> 单个 Handler 的生命周期回调（`handlerAdded` / `channelActive` / 状态放哪）见 [Handler 生命周期](#/core/handler-lifecycle)；把业务从 EventLoop 挪走的几种做法见 [业务线程隔离](#/perf/threading)。

## 一、两个哨兵撑起整条链

```java
ch.pipeline()
   .addLast("ssl",   sslHandler)        // 双向
   .addLast("frame", frameDecoder)      // inbound
   .addLast("codec", msgCodec)          // 双向
   .addLast("biz",   bizHandler);       // inbound
```

实际的链表是 `head ⇄ ssl ⇄ frame ⇄ codec ⇄ biz ⇄ tail`，两个哨兵你没法删掉，它们各自兜一头：

| 哨兵 | 方向 | 职责 |
| --- | --- | --- |
| `head` | 既是 inbound 也是 outbound | 持有 `unsafe`，outbound 事件走到这里才真正写 socket；inbound 事件从这里起步 |
| `tail` | inbound | 消息走到这里还没被处理就**丢弃并记日志**；未捕获的 inbound 异常也在这里打 warn |

日志里见到 `Discarded inbound message ... that reached at the tail of the pipeline` 就是这个机制在说话：你的业务 Handler 要么没加，要么加错了位置，要么类型没匹配上。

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

## 二、传播会跳过方向不匹配的 Handler

这是最容易想当然的一点：**outbound 事件不会经过 inbound Handler**，反之亦然。链表是一条，但两个方向各自只认自己那一类。

<figure class="fig">
<svg viewBox="0 0 760 250" class="dg" role="img" aria-label="图 2：outbound 只经过 outbound Handler，inbound 只经过 inbound Handler">
<text class="ts" x="380" y="74" text-anchor="middle">outbound：tail → encoder → head，跳过 inbound Handler</text>
<line class="la" x1="660" y1="106" x2="660" y2="86"/>
<line class="la" x1="660" y1="86" x2="100" y2="86"/>
<line class="la" x1="380" y1="86" x2="380" y2="104" marker-end="url(#arr-a)"/>
<line class="la" x1="100" y1="86" x2="100" y2="104" marker-end="url(#arr-a)"/>
<rect class="b1" x="40" y="110" width="120" height="46" rx="9"/>
<text class="tb" x="100" y="126" text-anchor="middle" dominant-baseline="middle">head</text>
<text class="ts" x="100" y="144" text-anchor="middle" dominant-baseline="middle">双向</text>
<rect class="b2" x="180" y="110" width="120" height="46" rx="9"/>
<text class="tb" x="240" y="126" text-anchor="middle" dominant-baseline="middle">decoder</text>
<text class="ts" x="240" y="144" text-anchor="middle" dominant-baseline="middle">inbound</text>
<rect class="b3" x="320" y="110" width="120" height="46" rx="9"/>
<text class="tb" x="380" y="126" text-anchor="middle" dominant-baseline="middle">encoder</text>
<text class="ts" x="380" y="144" text-anchor="middle" dominant-baseline="middle">outbound</text>
<rect class="b5" x="460" y="110" width="120" height="46" rx="9"/>
<text class="tb" x="520" y="126" text-anchor="middle" dominant-baseline="middle">biz</text>
<text class="ts" x="520" y="144" text-anchor="middle" dominant-baseline="middle">inbound</text>
<rect class="b1" x="600" y="110" width="120" height="46" rx="9"/>
<text class="tb" x="660" y="126" text-anchor="middle" dominant-baseline="middle">tail</text>
<text class="ts" x="660" y="144" text-anchor="middle" dominant-baseline="middle">兜底</text>
<line class="l" x1="100" y1="160" x2="100" y2="180"/>
<line class="l" x1="100" y1="180" x2="660" y2="180"/>
<line class="l" x1="240" y1="180" x2="240" y2="162" marker-end="url(#arr)"/>
<line class="l" x1="520" y1="180" x2="520" y2="162" marker-end="url(#arr)"/>
<line class="l" x1="660" y1="180" x2="660" y2="162" marker-end="url(#arr)"/>
<text class="ts" x="380" y="200" text-anchor="middle">inbound：head → decoder → biz → tail，跳过 outbound Handler</text>
<rect class="bg" x="40" y="214" width="680" height="28" rx="8"/>
<text class="ts" x="380" y="228" text-anchor="middle" dominant-baseline="middle">所以「编码器放在业务 Handler 前面还是后面」，要按写出方向倒着想</text>
</svg>
<figcaption>图 2：一条链表，两套遍历规则——方向不对的 Handler 会被直接跳过</figcaption>
</figure>

这也解释了编解码器的摆放原则：**读的时候先解码，所以 decoder 要在业务前面；写的时候后编码，而 outbound 是倒着走的，所以 encoder 同样加在业务前面**。两个方向的要求在 `addLast` 的顺序上恰好一致，这是很多人背下来却说不清原因的一条规则。

## 三、`ctx.write` 与 `channel.write` 的起点不同

| 调用 | 起点 | 典型用途 |
| --- | --- | --- |
| `ctx.write(msg)` | 当前 Handler 的**前一个** outbound | 在 encoder / 拦截器里转换后继续往下写 |
| `ctx.channel().write(msg)` | Pipeline **尾部** | 从业务层发起一次完整的写出 |
| `ctx.pipeline().write(msg)` | 同上，等价写法 | —— |

差别在 encoder 内部会变成致命问题：encoder 调 `channel.write()`，消息从 tail 重新出发，又一次走到 encoder 自己，于是无限回环。正确写法是 `ctx.write(encoded, promise)`，把 promise 一并传下去。

> [!WARNING] 传 promise，别新建
> `ctx.write(msg)` 的无参版本会新建一个 promise，调用方拿到的那个将永远不会完成。在 encoder / 代理类 Handler 里必须用 `ctx.write(msg, promise)`。

## 四、`@Sharable` 与 Handler 状态

判断标准只有一条：**这个 Handler 的字段会不会随一次连接变化？** 会变就不能共享。

```java
@ChannelHandler.Sharable
public class MetricsHandler extends ChannelInboundHandlerAdapter {
    private final LongAdder total = new LongAdder();   // 全局计数，线程安全
}
```

漏加注解时框架会替你拦住：同一个实例第二次被 `addLast` 时，`checkMultiplicity` 直接抛 `ChannelPipelineException`，提示该 Handler 不是 `@Sharable` 却被重复添加。**反过来没人替你兜底**——错误地加上 `@Sharable` 却持有连接级状态，框架不会报错，而是在线上表现为串话：A 用户看到 B 用户的数据。

> [!CAUTION] `@Sharable` 加错了没有任何报错
> 漏加注解会立刻抛异常，错加注解则悄无声息。所以写 `@Sharable` 之前，把这个类的每个非 final 字段过一遍。

`ChannelInitializer` 本身是 `@Sharable` 的，它在 `initChannel` 执行完之后会把自己从 pipeline 里移除——所以你能放心地把同一个 initializer 实例交给所有连接。

## 五、异常传播：inbound 和 outbound 是两套机制

这是排查写失败时最常见的盲区。

**inbound 异常**沿 pipeline 向 tail 传播，逐个经过 `exceptionCaught()`。没人处理就走到 `tail`，打一条 warn 日志。

**outbound 异常不走这条路**。写操作都带一个 `ChannelPromise`，Handler 抛异常时框架会捕获并让这个 promise **失败**，而不是触发 `exceptionCaught()`。所以：

```java
// 只加这个，写失败你看不到
ctx.fireExceptionCaught(cause);

// 必须同时监听 promise
ctx.writeAndFlush(msg).addListener(f -> {
    if (!f.isSuccess()) {
        log.warn("write failed, ch={}", ctx.channel(), f.cause());
        ctx.close();
    }
});
```

线上的典型表现是：对端早已断开，服务端的 `exceptionCaught` 一条日志都没有，但消息全丢了——因为失败信息都在没人监听的 promise 里。

> [!TIP] 给所有写加一个统一的失败监听
> `ChannelFutureListener.FIRE_EXCEPTION_ON_FAILURE` 可以把写失败转成 `exceptionCaught` 事件，让两套机制汇到一处；`CLOSE_ON_FAILURE` 则直接关连接。

## 例子：一次错误的 write 回环

业务 Handler 调 `channel.write(msg)`，encoder 内部又调了一次 `channel.write(encoded)`：

```text
第 1 轮：tail → encoder（编码）→ head → socket
         同时 encoder 内部又发起一次 channel.write
第 2 轮：tail → encoder（又编码一次）→ head → socket
```

现象是每条消息被写出两遍、CPU 和出流量同时翻倍，而日志里看不到任何异常。确认方法很直接——在 encoder 的 `write()` 入口打一行日志，如果同一条消息 ID 出现两次就是回环。

```java
// 错误
@Override
public void write(ChannelHandlerContext ctx, Object msg, ChannelPromise promise) {
    ByteBuf encoded = encode(msg);
    ctx.channel().write(encoded);          // 从 tail 重新出发 → 回到自己
}

// 正确
@Override
public void write(ChannelHandlerContext ctx, Object msg, ChannelPromise promise) {
    ByteBuf encoded = encode(msg);
    ctx.write(encoded, promise);           // 从前一个 outbound 继续，promise 透传
}
```

## 深化：线程安全边界到 Handler 字段为止

`pipeline.addLast()` / `remove()` 本身是线程安全的：不在 EventLoop 上调用时，操作会被包装成任务投递过去执行。所以动态增删 Handler 不会把链表改坏。

**但这层保护只覆盖链表结构，不覆盖 Handler 里的业务字段。** 如果你在业务线程池里改某个 Handler 的字段，而 EventLoop 正在同一个 Handler 上处理读事件，两边就是裸的数据竞争——没有锁，也没有任何提示。

一条可执行的规则：

- Handler 的字段要么是 `final` / 不可变，要么**只在 EventLoop 内访问**；
- 需要跨线程共享的连接级状态，放 `Channel.attr(...)`；
- 需要跨连接共享的全局状态，放外部并发容器，并自己保证线程安全。

还有一个顺序问题值得单独记：动态增删 Handler 时，新加入的 Handler **不会收到此前已经发生的事件**。比如握手完成后才 `addLast` 一个业务 Handler，那么这条连接的 `channelActive` 它永远收不到——因为那个事件早就传播完了。需要补偿的话，在 `handlerAdded` 里自己检查 `ctx.channel().isActive()`。

> [!TIP] 把 Pipeline 打出来
> 排障时打印 `ctx.pipeline().toString()`，会列出所有 Handler 的名字和顺序。把它贴进工单，能省掉大半"到底装了哪些 Handler、顺序对不对"的扯皮。

## 常见坑

1. **在 encoder 里调用 `channel.write()`**
   现象：每条消息写两遍，出流量和 CPU 翻倍，无异常日志。
   原因：`channel.write` 从 tail 出发，又经过 encoder 自己。
   修复：改用 `ctx.write(msg, promise)`。

2. **有状态 Handler 标了 `@Sharable`**
   现象：并发下用户 A 看到用户 B 的数据。
   原因：多个 Channel 共用一个实例，连接级字段被互相覆盖。
   修复：去掉注解，每个 Channel `new` 一个。

3. **只监听 `exceptionCaught`，不监听写 promise**
   现象：消息丢失但服务端毫无错误日志。
   原因：outbound 异常只让 promise 失败，不触发 `exceptionCaught`。
   修复：给写操作加 listener，或挂 `FIRE_EXCEPTION_ON_FAILURE`。

4. **`ctx.write(msg)` 丢掉了原 promise**
   现象：调用方的 `ChannelFuture` 永远不完成，上游超时。
   原因：无参版本新建了一个 promise。
   修复：用 `ctx.write(msg, promise)` 透传。

5. **解码失败后不关连接**
   现象：日志里连续刷解码异常。
   原因：帧边界已错乱，继续读只会错上加错。
   修复：记录上下文后 `ctx.close()`，见 [粘包拆包](#/codec/framing)。

6. **在业务线程改 Handler 字段**
   现象：压测到一定并发才出现的状态错乱。
   原因：pipeline 的线程安全不覆盖 Handler 的业务字段。
   修复：状态放 `Channel.attr()`，或只在 EventLoop 内访问。

## 自测题

> [!QUESTION] `head` 和 `tail` 两个哨兵各自做什么？
> `head` 既是 inbound 也是 outbound，持有 `unsafe`，outbound 事件走到它才真正写 socket；`tail` 是 inbound，负责丢弃没人处理的消息并记日志，未捕获的 inbound 异常也在这里打 warn。

> [!QUESTION] outbound 事件会经过 inbound Handler 吗？
> 不会。链表是一条，但两个方向各自只遍历自己那一类 Handler，方向不匹配的会被跳过。

> [!QUESTION] `ctx.write` 与 `channel.write` 的区别是什么？在 encoder 里用错会怎样？
> `ctx.write` 从当前 Handler 的前一个 outbound 开始，`channel.write` 从 tail 开始。在 encoder 里用后者会绕回自己，形成回环，表现为每条消息写两遍。

> [!QUESTION] 写失败为什么在 `exceptionCaught` 里看不到？
> outbound 异常不走 inbound 的异常传播链，而是让对应的 `ChannelPromise` 失败。必须给写操作加 listener，或挂 `FIRE_EXCEPTION_ON_FAILURE` 把它转成异常事件。

> [!QUESTION] `@Sharable` 加错和漏加，后果有什么不同？
> 漏加会在实例第二次被添加时抛 `ChannelPipelineException`，立刻暴露；加错则没有任何报错，线上表现为连接之间串话。

> [!QUESTION] 动态加入的 Handler 为什么收不到 `channelActive`？
> 事件是即时传播的，加入之前已经发生的事件不会重放。需要的话在 `handlerAdded` 里检查 `ctx.channel().isActive()` 自己补偿。
