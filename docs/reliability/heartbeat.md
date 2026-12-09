---
level: 进阶
tags: [心跳, IdleStateHandler, 重连, 退避抖动, 半开连接, NAT]
summary: IdleStateHandler 只报告不动作、两端空闲阈值为什么要配成倍数、心跳不等 ACK 为什么发现不了故障，以及半开连接下写成功为什么毫无意义。
---

# 心跳、重连与连接管理

> [!ABSTRACT] 一句话版本
> - `IdleStateHandler` **只负责报告**空闲，既不发心跳也不关连接——动作全是你写的。
> - 客户端用 **writerIdle** 定时发心跳，服务端用 **readerIdle** 判死，后者应是前者的 **2～3 倍**。
> - **只发不等 ACK 的心跳没有意义**：半开连接下 `write()` 照样成功，数据进了黑洞。
> - 重连必须**指数退避 + 随机抖动**，固定间隔会在服务恢复瞬间形成惊群。
> - 判死后要**主动 `close()`**，不要等 write 失败——那可能要等几十秒甚至更久。

> [!NOTE] 分工
> 本页讲**连接存活性与重连**。
> TCP keepalive 的时间尺度与 NAT 超时见 [TCP 参数与内核交互](#/transport/tcp-tuning)；重连管理器该放在哪一层见 [Bootstrap 与连接建立](#/transport/bootstrap)；关闭时的资源清理见 [优雅关闭与资源回收](#/reliability/shutdown)。

## 一、`IdleStateHandler` 只报告，不动作

```java
// 三个参数：readerIdle, writerIdle, allIdle，0 表示不启用
ch.pipeline().addLast(new IdleStateHandler(0, 30, 0, TimeUnit.SECONDS));   // 客户端
ch.pipeline().addLast(new IdleStateHandler(90, 0, 0, TimeUnit.SECONDS));   // 服务端
```

它做的唯一一件事是在空闲超时时触发一个 `IdleStateEvent`。**不会自动发心跳，也不会自动关连接**——很多人以为加上它就"有心跳了"，实际上什么都没发生。

和另外两个容易混淆的 Handler 对比一下：

| Handler | 超时后做什么 |
| --- | --- |
| `IdleStateHandler` | 触发 `IdleStateEvent`，**仅此而已** |
| `ReadTimeoutHandler` | 抛 `ReadTimeoutException` 并关闭连接 |
| `WriteTimeoutHandler` | 抛 `WriteTimeoutException` 并关闭连接 |

后两个适合"一次请求一次响应"的客户端场景；长连接服务几乎都用 `IdleStateHandler`，因为需要在超时后做的是**发心跳**而不是直接断开。

<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 1：心跳—超时—重连的状态闭环">
<text class="ts" x="380" y="24" text-anchor="middle">心跳是协议行为，重连是状态机行为</text>
<rect class="b1" x="25" y="70" width="135" height="46" rx="9"/>
<rect class="b2" x="185" y="70" width="135" height="46" rx="9"/>
<rect class="b3" x="345" y="70" width="140" height="46" rx="9"/>
<rect class="b5" x="510" y="70" width="100" height="46" rx="9"/>
<rect class="b1" x="635" y="70" width="100" height="46" rx="9"/>
<line class="l" x1="160" y1="93" x2="185" y2="93" marker-end="url(#arr)"/>
<line class="l" x1="320" y1="93" x2="345" y2="93" marker-end="url(#arr)"/>
<line class="l" x1="485" y1="93" x2="510" y2="93" marker-end="url(#arr)"/>
<line class="l" x1="610" y1="93" x2="635" y2="93" marker-end="url(#arr)"/>
<text class="ts" x="92" y="84" text-anchor="middle" dominant-baseline="middle">ACTIVE</text>
<text class="ts" x="92" y="103" text-anchor="middle" dominant-baseline="middle">正常收发</text>
<text class="ts" x="252" y="84" text-anchor="middle" dominant-baseline="middle">IdleState</text>
<text class="ts" x="252" y="103" text-anchor="middle" dominant-baseline="middle">空闲超时</text>
<text class="ts" x="415" y="84" text-anchor="middle" dominant-baseline="middle">发心跳</text>
<text class="ts" x="415" y="103" text-anchor="middle" dominant-baseline="middle">带序号</text>
<text class="ts" x="560" y="84" text-anchor="middle" dominant-baseline="middle">等 ACK</text>
<text class="ts" x="560" y="103" text-anchor="middle" dominant-baseline="middle">超时判定</text>
<text class="ts" x="685" y="84" text-anchor="middle" dominant-baseline="middle">重连</text>
<text class="ts" x="685" y="103" text-anchor="middle" dominant-baseline="middle">退避+抖动</text>
<rect class="bg" x="20" y="178" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="190" text-anchor="middle" dominant-baseline="middle">Idle 只报告 · ACK 才确认 · 退避加抖动</text>
</svg>
<figcaption>图 1：心跳—超时—重连的状态闭环</figcaption>
</figure>

## 二、两端阈值要配成倍数关系

这是心跳设计里最容易配错、而且配错了很难查的地方。

<figure class="fig">
<svg viewBox="0 0 760 250" class="dg" role="img" aria-label="图 2：客户端写空闲阈值与服务端读空闲阈值的倍数关系">
<text class="th" x="380" y="34" text-anchor="middle">两端的空闲阈值要配成倍数关系</text>
<text class="ts" x="40" y="78">客户端 writerIdle</text>
<rect class="b2" x="180" y="64" width="150" height="30" rx="7"/>
<text class="ts" x="255" y="79" text-anchor="middle" dominant-baseline="middle">30 秒发一次 Ping</text>
<text class="ts" x="40" y="122">服务端 readerIdle</text>
<rect class="b3" x="180" y="108" width="450" height="30" rx="7"/>
<text class="ts" x="405" y="123" text-anchor="middle" dominant-baseline="middle">90 秒没读到任何数据才判死</text>
<text class="ta" x="380" y="166" text-anchor="middle">= 3 倍，留出丢两个心跳的余量</text>
<rect class="bg" x="40" y="186" width="680" height="48" rx="9"/>
<text class="ts" x="380" y="206" text-anchor="middle" dominant-baseline="middle">配反了会误杀：两边都设 30s，网络抖一下就断连</text>
<text class="ts" x="380" y="226" text-anchor="middle" dominant-baseline="middle">只发不等 ACK 的心跳，发现不了「写得出去但对端已死」</text>
</svg>
<figcaption>图 2：客户端负责"定期说话"，服务端负责"久不出声就判死"，中间要留冗余</figcaption>
</figure>

分工是明确的：

- **客户端用 `writerIdle`**：我只要有 30 秒没往外写东西，就补一个 Ping。有业务流量时自然不会触发，心跳只在真空闲时才发。
- **服务端用 `readerIdle`**：我只要 90 秒没从这条连接读到**任何东西**（业务消息或心跳都算），就认定它死了。

倍数关系是关键。如果两边都配 30 秒，那么只要有一个心跳因为网络抖动晚到了，服务端立刻判死——**健康的连接被误杀**，客户端重连，然后周期性重复。配成 3 倍，意味着要连丢两个心跳才会断开，对偶发抖动有容忍度。

> [!WARNING] 心跳间隔还要小于 NAT 会话超时
> 取值上限由链路决定：心跳间隔必须小于路径上最短的那个 NAT / 防火墙会话超时（常见几分钟）。常用区间是 15～60 秒；再短会明显增加移动端的流量和耗电。

## 三、心跳必须等 ACK

**只发不等响应的心跳，等于没有心跳。**

原因在于 TCP 的写语义：`write()` 成功只代表数据进了本机内核的发送缓冲（见 [Future 与 Promise](#/core/future-promise)）。对端进程已经挂了、或者中间链路断了但 TCP 还没察觉，这些情况下 `write()` **全都成功**。

所以心跳帧要带序号，对端回 ACK，发送方按**是否收到 ACK** 判断链路：

```java
// 客户端：发 Ping 并累计未确认次数
case WRITER_IDLE -> {
    if (unacked.incrementAndGet() > 3) {         // 连续 3 个 Ping 没回
        log.warn("heartbeat lost, closing {}", ctx.channel());
        ctx.close();                             // 主动断，不等 write 失败
        return;
    }
    ctx.writeAndFlush(new Ping(seq.incrementAndGet()));
}

// 收到 Pong 时清零
void onPong(Pong pong) {
    unacked.set(0);
}
```

服务端侧则简单得多——它只看 `readerIdle`，因为**收到任何数据**都说明链路是通的，不需要单独计数。

## 四、重连：退避、抖动、上限

```java
long base  = Math.min(MAX_DELAY, INITIAL_DELAY << Math.min(attempt, 10));
long delay = base / 2 + ThreadLocalRandom.current().nextLong(base / 2);
```

三个要素缺一不可：

- **指数退避**：避免对一个已经挂掉的服务持续打点；
- **随机抖动**：没有它的话，所有客户端的退避曲线完全一致，会**整齐地在同一时刻重连**，把刚恢复的服务再打挂；
- **上限**：`MAX_DELAY` 通常取 30～60 秒。无限退避会导致服务恢复很久之后客户端还没连上。

`<< Math.min(attempt, 10)` 那一步是防溢出——`attempt` 累积到 60 的话 `1 << 60` 就不是你想要的数了。

重连次数达到阈值后应该**进入长退避并告警**，而不是无限重试或直接放弃。无限重试会掩盖问题，直接放弃则需要人工干预。

## 五、把连接管理成显式状态机

```text
CONNECTING → HANDSHAKING → AUTHENTICATED → ACTIVE
                                             ↓
                              RECONNECTING ← CLOSED
```

每个状态允许的操作不同，最重要的是：**只有 ACTIVE 状态才能发业务请求**。

没有显式状态机的典型症状是"偶发的消息丢失"——连接在 `CONNECTING` 或 `HANDSHAKING` 阶段，业务代码却已经开始发请求了，这些请求要么被丢弃要么报错，而且很难复现。

状态机应该放在**独立的连接管理器**里，不要塞进 `ChannelHandler`。原因在 [Bootstrap 与连接建立](#/transport/bootstrap) 里说过：Handler 是连接级对象，而重连状态是跨连接的。

## 例子：`userEventTriggered` 骨架

```java
@Override
public void userEventTriggered(ChannelHandlerContext ctx, Object evt) {
    if (!(evt instanceof IdleStateEvent e)) {
        ctx.fireUserEventTriggered(evt);     // 别吞掉别人的事件
        return;
    }
    switch (e.state()) {
        case WRITER_IDLE -> {                // 客户端：该发心跳了
            if (unacked.incrementAndGet() > MAX_UNACKED) {
                log.warn("heartbeat lost x{}, close {}", MAX_UNACKED, ctx.channel());
                ctx.close();
            } else {
                ctx.writeAndFlush(new Ping(seq.incrementAndGet()));
            }
        }
        case READER_IDLE ->                  // 服务端：久不出声，判死
            ctx.close();
        default -> { }
    }
}
```

两个容易写错的地方：

1. **不是 `IdleStateEvent` 的事件要往下传。** 直接吞掉会让后面的 Handler 收不到 `SslHandshakeCompletionEvent` 这类事件。
2. **客户端不要在 `READER_IDLE` 里发心跳。** 读空闲说明对端没说话，此时该做的是判死，不是继续写。两个方向的职责不要混。

## 深化：半开连接——写得出去不代表通

最难查的一类故障是**半开连接**：两端的 TCP 状态都是 `ESTABLISHED`，但中间的路径已经断了。

成因通常是中间设备：NAT 映射超时被回收、防火墙清理了会话表、云厂商的负载均衡器有空闲连接超时。这些设备**不会**给两端发 RST——它们只是悄悄忘掉了这条连接。

此时发生的事情是：

```text
客户端 write(Ping) → 成功（进了本机发送缓冲）
内核尝试发送       → 对端无 ACK
内核重传           → 指数退避重传，最多可达十几分钟
期间               → 发送缓冲持续积压，isWritable 最终变 false
客户端应用         → 完全不知道出了问题
```

所以：

**① 判死必须基于"没收到"，不能基于"发不出去"。** 等 write 失败可能要等十几分钟，而缺失 ACK 几十秒就能发现。

**② 判死后要主动 `close()`。** 不 close 的话这条连接会一直挂着占用资源，而且上层可能还在往里发消息。

**③ 要埋两个独立指标**：「最后一条业务消息时间」和「最后一次心跳 ACK 时间」。只看其中一个会有盲区——连接可能很久没有业务流量但心跳正常（健康），也可能心跳正常而业务消息处理不动（另一类问题）。

**④ 移动端从后台恢复时强制重连。** 不要信任切后台前的那条连接——操作系统可能已经把它的 socket 回收了，但应用层的对象还在。与其检测，不如直接重建，成本很低。

> [!TIP] 心跳帧不要进业务指标
> 把心跳和业务消息用不同的 metric 统计。混在一起的话，QPS 曲线里会混入一条恒定的心跳流量，业务量下跌时这条"底噪"会掩盖真实的跌幅。

## 常见坑

1. **只依赖 TCP keepalive**
   现象：对端挂了几小时才被发现。
   原因：默认空闲 2 小时才开始探测，见 [TCP 参数](#/transport/tcp-tuning)。
   修复：应用层心跳负责发现，keepalive 只兜底。

2. **心跳不等 ACK**
   现象：半开连接下客户端以为一切正常。
   原因：`write()` 成功不代表对端收到。
   修复：心跳带序号，按未确认次数判死。

3. **两端阈值配成一样**
   现象：健康连接被周期性误杀。
   原因：没有冗余，一次抖动就判死。
   修复：服务端 `readerIdle` 取客户端 `writerIdle` 的 2～3 倍。

4. **固定间隔重连**
   现象：服务恢复瞬间被重连洪峰再次打挂。
   原因：所有客户端同时重连。
   修复：指数退避 + 随机抖动 + 上限。

5. **`IdleStateHandler` 触发后直接 `close`**
   现象：空闲连接被频繁断开，重连率异常高。
   原因：把"空闲"当成了"故障"。
   修复：客户端 `WRITER_IDLE` 应该发心跳，只有判死才 close。

6. **吞掉非 Idle 的用户事件**
   现象：TLS 握手完成事件收不到，或其他 Handler 行为异常。
   原因：`userEventTriggered` 里没调 `fireUserEventTriggered`。
   修复：不认识的事件一律往下传。

## 自测题

> [!QUESTION] `IdleStateHandler` 会自动发心跳或关连接吗？
> 都不会。它只在空闲超时时触发 `IdleStateEvent`，发心跳和关连接都要你在 `userEventTriggered` 里自己写。想要超时即关闭的是 `ReadTimeoutHandler` / `WriteTimeoutHandler`。

> [!QUESTION] 客户端和服务端分别该用哪个 idle 参数？阈值怎么配？
> 客户端用 `writerIdle`（没写东西就补心跳），服务端用 `readerIdle`（久不出声就判死）。服务端阈值取客户端的 2～3 倍，留出丢一两个心跳的冗余，否则健康连接会被误杀。

> [!QUESTION] 为什么心跳必须等 ACK？
> `write()` 成功只代表数据进了本机内核发送缓冲。对端进程已挂或链路半开时写操作照样成功，只有收不到 ACK 才能发现问题。

> [!QUESTION] 半开连接下，为什么不能靠 write 失败来判死？
> 中间设备回收映射时不会发 RST，内核会按指数退避持续重传，最长可达十几分钟。等 write 失败太慢，必须靠缺失 ACK 来判定，并主动 `close()`。

> [!QUESTION] 重连退避的三个要素是什么？
> 指数退避（不持续打点已挂的服务）、随机抖动（避免所有客户端同时重连形成惊群）、上限（避免服务恢复后客户端迟迟连不上）。

> [!QUESTION] 为什么要同时埋"最后业务消息时间"和"最后心跳 ACK 时间"？
> 只看一个会有盲区：连接可能长期没有业务流量但心跳正常（健康），也可能心跳正常而业务处理不动（另一类问题）。两个指标配合才能区分。
