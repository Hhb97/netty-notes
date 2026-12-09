---
level: 进阶
tags: [背压, 水位线, 写缓冲, AUTO_READ, ChannelOutboundBuffer]
summary: 写出路径上的三段缓冲各归谁管、水位线只盯中间那段、业务不响应 writability 会把 OOM 从哪搬到哪，以及读侧 AUTO_READ 的恢复条件。
---

# 写缓冲、水位线与背压

> [!ABSTRACT] 一句话版本
> - 写出路径有三段缓冲：你的应用队列、Netty 的 `ChannelOutboundBuffer`、内核的 `SO_SNDBUF`。**水位线只管中间那段**。
> - 默认高低水位是 **64 KB / 32 KB**，留差值是为了避免状态在边界上反复抖动。
> - Netty **不会替你停止写入**，它只翻转 `isWritable()` 并触发 `channelWritabilityChanged()`；忽略它队列就一直涨。
> - 自己加一个无界的 `pending` 队列不叫背压，那只是把 OOM 从 Netty 的缓冲搬到你的缓冲。
> - `AUTO_READ=false` 之后必须有地方重新调 `read()`，否则连接表现为"假死"。

> [!NOTE] 分工
> 本页讲**单连接的流控**。
> 业务逻辑怎么从 EventLoop 挪走见 [业务线程隔离](#/perf/threading)；内存本身的排查见 [内存池、泄漏检测与直接内存](#/perf/memory)；连接级的限速与配额见 [流量控制](#/reliability/traffic)。

## 一、写出路径上有三段缓冲

搞混这三段，是背压做不对的根因。

<figure class="fig">
<svg viewBox="0 0 760 240" class="dg" role="img" aria-label="图 1：写出路径的三段缓冲，水位线只反映中间的 ChannelOutboundBuffer">
<text class="ts" x="380" y="30" text-anchor="middle">一条消息要穿过三段缓冲才真正发出去</text>
<rect class="b1" x="40" y="70" width="200" height="60" rx="10"/>
<text class="tb" x="140" y="90" text-anchor="middle" dominant-baseline="middle">应用层待发队列</text>
<text class="ts" x="140" y="112" text-anchor="middle" dominant-baseline="middle">你自己的 Queue</text>
<line class="l" x1="240" y1="100" x2="280" y2="100" marker-end="url(#arr)"/>
<rect class="b3" x="280" y="70" width="200" height="60" rx="10"/>
<text class="tb" x="380" y="90" text-anchor="middle" dominant-baseline="middle">ChannelOutboundBuffer</text>
<text class="ts" x="380" y="112" text-anchor="middle" dominant-baseline="middle">水位线管的是这里</text>
<line class="l" x1="480" y1="100" x2="520" y2="100" marker-end="url(#arr)"/>
<rect class="b2" x="520" y="70" width="200" height="60" rx="10"/>
<text class="tb" x="620" y="90" text-anchor="middle" dominant-baseline="middle">内核 SO_SNDBUF</text>
<text class="ts" x="620" y="112" text-anchor="middle" dominant-baseline="middle">由 TCP 窗口决定</text>
<line class="la" x1="380" y1="130" x2="380" y2="156" marker-end="url(#arr-a)"/>
<text class="ta" x="380" y="172" text-anchor="middle">isWritable() 只反映这一段</text>
<rect class="bg" x="40" y="192" width="680" height="34" rx="9"/>
<text class="ts" x="380" y="209" text-anchor="middle" dominant-baseline="middle">写了不 flush 数据停在应用层；只有进了 Outbound 缓冲才计入水位线</text>
</svg>
<figcaption>图 1：三段缓冲各归各管，只盯一段就会误判"到底是谁堵了"</figcaption>
</figure>

| 缓冲 | 归谁管 | 怎么观测 | 满了会怎样 |
| --- | --- | --- | --- |
| 应用层队列 | **你自己** | 自己打点 | 无界就 OOM |
| `ChannelOutboundBuffer` | Netty | `isWritable()`、`bytesBeforeWritable()` | `isWritable` 变 false |
| `SO_SNDBUF` | 内核 | `ss -tmi` | TCP 窗口收紧，写阻塞在内核 |

最常见的误判是：看到 `isWritable()` 一直是 true 就以为通路顺畅，实际消息全卡在自己的 `pending` 队列里还没交给 Netty。

## 二、水位线怎么工作

```java
bootstrap.childOption(ChannelOption.WRITE_BUFFER_WATER_MARK,
        new WriteBufferWaterMark(32 * 1024, 64 * 1024));   // low, high
```

默认就是 32 KB / 64 KB。规则很简单：

- `ChannelOutboundBuffer` 里累计字节 **超过高水位** → `isWritable()` 变 `false`，触发一次 `channelWritabilityChanged()`；
- **低于低水位** → 变回 `true`，再触发一次。

中间留 32 KB 的差值是**迟滞区间**：如果高低水位相等，缓冲在阈值上下抖动会导致事件频繁触发，业务在"暂停/恢复"之间反复横跳，CPU 全耗在状态切换上。

<figure class="fig">
<svg viewBox="0 0 760 230" class="dg" role="img" aria-label="图 2：缓冲越过高水位后进入不可写状态，要降到低水位以下才恢复">
<rect class="bg" x="270" y="44" width="350" height="120" rx="8"/>
<text class="ta" x="445" y="36" text-anchor="middle">isWritable = false</text>
<line class="ld" x1="60" y1="80" x2="700" y2="80"/>
<text class="ts" x="60" y="72">高水位 64 KB</text>
<line class="ld" x1="60" y1="130" x2="700" y2="130"/>
<text class="ts" x="60" y="146">低水位 32 KB</text>
<line class="la" x1="60" y1="172" x2="200" y2="112"/>
<line class="la" x1="200" y1="112" x2="320" y2="58"/>
<line class="la" x1="320" y1="58" x2="440" y2="66"/>
<line class="la" x1="440" y1="66" x2="560" y2="118"/>
<line class="la" x1="560" y1="118" x2="700" y2="168"/>
<text class="ts" x="150" y="196" text-anchor="middle">正常写出</text>
<text class="ts" x="445" y="196" text-anchor="middle">业务暂停生产 / 丢弃可丢消息</text>
<text class="ts" x="665" y="196" text-anchor="middle">恢复</text>
<text class="ts" x="380" y="220" text-anchor="middle">两条线之间的差值就是迟滞区间，没有它状态会在阈值上反复抖动</text>
</svg>
<figcaption>图 2：越过高水位才变不可写，降到低水位以下才恢复——中间那段是故意留的</figcaption>
</figure>

> [!NOTE] 水位线是软约束，不是硬限制
> `isWritable()` 变 false 之后，**`write()` 依然会成功**，缓冲会继续涨。Netty 只是在告诉你"该减速了"，不会拒绝你。所以真正的保护必须由业务实现。

## 三、Netty 不会替你停

```java
@Override
public void channelWritabilityChanged(ChannelHandlerContext ctx) {
    if (ctx.channel().isWritable()) {
        resumeProducing();
    } else {
        pauseProducing();
    }
    ctx.fireChannelWritabilityChanged();
}
```

不实现这个回调，后果是确定的：慢消费者（手机弱网、对端 GC 卡住、下游限速）会让 `ChannelOutboundBuffer` 一路涨，直到堆外内存耗尽。而且是**按连接数放大**的——1000 条慢连接各积压 10 MB 就是 10 GB。

对推送类服务，`pauseProducing()` 通常不是真的"暂停"，而是**丢弃**：

```java
if (!ctx.channel().isWritable()) {
    if (msg.isDroppable()) {          // 行情快照、位置上报这类可丢的
        dropped.increment();
        ReferenceCountUtil.release(msg);
        return;
    }
    // 不可丢的消息：要么入有界队列，要么直接断开这条慢连接
}
```

**先想清楚哪些消息可丢。** 实时行情、状态快照丢了下一帧就补上；订单回执丢了就是事故。这个分类做不出来，背压策略就无从谈起。

## 四、读侧限流：`AUTO_READ`

写侧控制的是"我发得太快"，读侧控制的是"对端发得太快、我处理不过来"：

```java
ctx.channel().config().setAutoRead(false);   // 停止自动读
// ... 处理完这一批 ...
ctx.channel().read();                        // 必须显式要下一批
```

两个必须注意的点：

1. **关掉之后一定要有地方重新 `read()`。** 漏了这一步，连接不再产生读事件，表现为彻底"假死"——TCP 连接还在，但再也收不到数据，排查时极难定位。
2. **关掉不是立即生效。** 当前这一轮读事件可能已经在路上，`setAutoRead(false)` 之后仍可能再收到一次 `channelRead`。业务要能容忍。

更稳妥的做法是把开关和处理进度绑定在一起，而不是散落在各处：

```java
@Override
public void channelRead(ChannelHandlerContext ctx, Object msg) {
    inflight++;
    if (inflight >= MAX_INFLIGHT) {
        ctx.channel().config().setAutoRead(false);
    }
    process(msg).addListener(f -> {           // 处理完成的回调里恢复
        if (--inflight < MAX_INFLIGHT / 2) {
            ctx.channel().config().setAutoRead(true);
        }
    });
}
```

注意恢复阈值取的是 `MAX_INFLIGHT / 2`——和水位线一样，**读侧也需要迟滞区间**。

## 五、该监控什么

三个指标，缺一个就会出现"知道慢但不知道卡在哪"：

| 指标 | 怎么取 | 说明 |
| --- | --- | --- |
| 距离不可写还剩多少 | `channel.bytesBeforeUnwritable()` | 持续接近 0 说明常年贴着高水位 |
| 不可写持续时长 | 自己在回调里计时 | 比触发次数更能反映严重程度 |
| 应用队列长度 | 自己打点 | 查第一段缓冲有没有在涨 |

`bytesBeforeUnwritable()` 和 `bytesBeforeWritable()` 这对方法比布尔值的 `isWritable()` 有用得多——它们给的是距离阈值还有多少字节，能看出趋势，而不只是"现在是不是已经满了"。

> [!TIP] 背压不是限流
> 背压保护的是**自己的内存**，手段是让生产者减速；限流保护的是**下游的容量**，手段是拒绝超额请求。两者位置不同、目标不同，都要做。详见 [流量控制](#/reliability/traffic)。

## 例子：带边界和清理的暂停—恢复

下面这个写法常见但有两个坑，先看错在哪：

```java
// 有问题的版本
private final Queue<Object> pending = new ArrayDeque<>();   // ① 无界

@Override
public void channelWritabilityChanged(ChannelHandlerContext ctx) {
    if (ctx.channel().isWritable()) {
        while (!pending.isEmpty() && ctx.channel().isWritable()) {
            ctx.write(pending.poll());
        }
        ctx.flush();
    }
}
// ② 连接断了，pending 里的 ByteBuf 没人释放
```

**① 无界队列把 OOM 换了个地方。** Netty 的缓冲有水位线提醒你，你自己的 `ArrayDeque` 什么提醒都没有。
**② 连接异常关闭时队列里的消息泄漏。** 对端突然断开，`channelWritabilityChanged` 再也不会触发，队列里持有引用计数的 `ByteBuf` 全都不会被释放。

修好之后：

```java
private static final int MAX_PENDING = 1000;
private final Deque<Object> pending = new ArrayDeque<>();

public void send(ChannelHandlerContext ctx, Object msg) {
    if (ctx.channel().isWritable() && pending.isEmpty()) {
        ctx.writeAndFlush(msg);                  // 通路顺畅就直接写
        return;
    }
    if (pending.size() >= MAX_PENDING) {
        ReferenceCountUtil.release(pending.poll());   // 丢最旧的，并释放
        dropped.increment();
    }
    pending.addLast(msg);
}

@Override
public void channelWritabilityChanged(ChannelHandlerContext ctx) {
    while (ctx.channel().isWritable() && !pending.isEmpty()) {
        ctx.write(pending.pollFirst());
    }
    ctx.flush();
    ctx.fireChannelWritabilityChanged();
}

@Override
public void handlerRemoved(ChannelHandlerContext ctx) {
    Object m;
    while ((m = pending.poll()) != null) {       // 兜底清理，防泄漏
        ReferenceCountUtil.release(m);
    }
}
```

四处改动对应四个问题：队列有上限、超限丢最旧的并**释放**、清理写在 `handlerRemoved`（它一定会执行，见 [Handler 生命周期](#/core/handler-lifecycle)）、丢弃有计数可观测。

## 深化：水位线只保护单连接，保护不了 EventLoop

`WriteBufferWaterMark` 是 **Channel 级**的。1000 条连接各配 64 KB 高水位，意味着最坏情况下 64 MB 的积压——这还只是算了 Netty 这一段缓冲。

更隐蔽的是**时间维度的互相影响**：一条慢连接本身不占多少内存，但如果它的写出逻辑在 EventLoop 上耗时（比如每次 writability 变化都触发一轮复杂的重算），同一条 EventLoop 上的其他连接都会跟着延迟。水位线对此一点保护都没有，因为它只管字节数，不管时间。

所以完整的方案要分三层：

1. **连接级**：水位线 + 可丢消息分类，解决单连接的内存；
2. **EventLoop 级**：监控 `pendingTasks()` 和各线程的处理延迟，发现热点（见 [Reactor 线程模型](#/core/reactor)）；
3. **进程级**：给慢连接定分级处置策略——先暂停读、再丢低优先级消息、最后主动断开。

第 3 层的"主动断开"经常被省略，但它往往是唯一有效的止损手段。一条持续 5 分钟不可写的连接，对端大概率已经没救了，继续为它保留缓冲只是在拖累其他人。给这个策略配一个开关和一条告警，比任何参数调优都管用。

> [!CAUTION] 关键业务用独立的 EventLoopGroup
> 如果一个服务同时承载"可丢的推送"和"不可丢的交易"，把它们放在不同的 `EventLoopGroup` 上。否则推送侧的积压会通过共享的 EventLoop 影响交易侧的延迟，而这种影响在监控上表现为"毫无道理的毛刺"。

## 常见坑

1. **不实现 `channelWritabilityChanged`**
   现象：堆外内存随慢连接数线性上涨，最终 OOM。
   原因：Netty 只翻转状态，不会拒绝写入。
   修复：实现回调，暂停生产或丢弃可丢消息。

2. **高低水位设成同一个值**
   现象：CPU 偏高，回调被高频触发。
   原因：没有迟滞区间，缓冲在阈值上下抖动。
   修复：保留差值，默认的 32 KB / 64 KB 就是个合理起点。

3. **用无界队列"实现背压"**
   现象：Netty 缓冲看着很正常，但堆内存持续上涨。
   原因：只是把积压换了个地方，还失去了水位线的提醒。
   修复：队列设上限 + 明确的丢弃策略。

4. **`pending` 队列在连接断开时不清理**
   现象：泄漏检测报告指向业务队列里的 `ByteBuf`。
   原因：连接异常关闭后 writability 回调不再触发。
   修复：在 `handlerRemoved` 里兜底 drain + release。

5. **关了 `AUTO_READ` 忘记 `read()`**
   现象：连接"假死"，TCP 还在但再无数据。
   原因：没有自动读，也没人手动要下一批。
   修复：把恢复逻辑和处理完成绑定，别散落在条件分支里。

6. **用 `Thread.sleep` 做背压**
   现象：整条 EventLoop 上的连接一起卡住。
   原因：sleep 阻塞的是 EventLoop 线程。
   修复：用 writability 回调驱动，任何情况下都不要在 EventLoop 上 sleep。

## 自测题

> [!QUESTION] 写出路径上有哪三段缓冲？水位线管的是哪一段？
> 应用层自己的待发队列、Netty 的 `ChannelOutboundBuffer`、内核的 `SO_SNDBUF`。水位线只反映中间那段，所以 `isWritable()` 为 true 不代表应用层队列没积压。

> [!QUESTION] `isWritable()` 变 false 之后，`write()` 还能成功吗？
> 能。水位线是软约束，Netty 只是通知你该减速，不会拒绝写入，缓冲会继续涨。真正的保护必须由业务实现。

> [!QUESTION] 高低水位为什么要留差值？
> 作为迟滞区间。相等的话缓冲在阈值上下抖动会高频触发回调，业务在暂停和恢复之间反复横跳，CPU 全耗在状态切换上。

> [!QUESTION] 自己加一个 `pending` 队列算不算背压？
> 无界队列不算，那只是把 OOM 从 Netty 的缓冲搬到自己的缓冲，还失去了水位线的提醒。要有上限、有丢弃策略、有丢弃计数，并在 `handlerRemoved` 里兜底释放。

> [!QUESTION] 关闭 `AUTO_READ` 要注意哪两点？
> 一是必须有地方重新调 `read()`，否则连接假死；二是关闭不立即生效，当前这轮读事件可能已在路上，业务要容忍再收到一次 `channelRead`。

> [!QUESTION] 为什么水位线保护不了 EventLoop？
> 它是 Channel 级的，只管字节数不管时间。一条慢连接若在 writability 回调里做了耗时计算，同一 EventLoop 上的其他连接都会被拖慢，而这在内存指标上完全看不出来。
