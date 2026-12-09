---
level: 进阶
tags: [长连接网关, session, 多路复用, 百万连接, 内存估算, 踢下线]
summary: 网关为什么不能把客户端连接 1:1 透传到后端、两条连接的生命周期如何解耦、百万连接的内存怎么算，以及跨实例踢下线为什么必须靠路由表。
---

# 长连接网关设计

> [!ABSTRACT] 一句话版本
> - 网关的核心价值是**把海量客户端连接收敛成少量后端连接**，1:1 透传等于没有网关。
> - 客户端连接和后端连接是**两个独立的生命周期**，任何一边断开都不该直接拖死另一边。
> - 百万连接的内存要按「每连接固定开销 × 连接数」实打实地算，**10 KB/连接就是 10 GB**。
> - 跨实例踢下线必须靠**全局路由表**，因为旧连接可能挂在另一台网关上。
> - 故障隔离的底线：单连接的问题只关单连接，别让一个用户拖垮整个 EventLoop。

> [!NOTE] 分工
> 本页讲**网关的结构设计**。
> 心跳与重连见 [心跳、重连与连接管理](#/reliability/heartbeat)；写缓冲与慢消费者见 [写缓冲、水位线与背压](#/perf/backpressure)；后端连接池的选址与健康度见 [连接池与复用](#/transport/pool)。

## 一、四层职责

| 层 | 职责 | 不要做什么 |
| --- | --- | --- |
| 接入 | TLS、鉴权、连接管理 | 业务逻辑 |
| 协议 | 帧解析、心跳、序列化 | 路由决策 |
| 路由 | 用户 → 后端实例映射 | IO 细节 |
| 后端池 | 连接池、超时、熔断 | 协议解析 |

层与层之间传递**消息对象**，不要直接传 `ByteBuf`——否则引用计数的责任会在四层之间来回漂，最后没人说得清该谁释放（见 [ByteBuf 深入](#/core/bytebuf)）。

<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 1：网关四层结构，连接与后端生命周期分离">
<text class="ts" x="380" y="24" text-anchor="middle">网关不是转发器，是连接与业务之间的缓冲层</text>
<rect class="b1" x="25" y="66" width="130" height="46" rx="9"/>
<rect class="b2" x="180" y="66" width="130" height="46" rx="9"/>
<rect class="b3" x="335" y="66" width="130" height="46" rx="9"/>
<rect class="b5" x="490" y="66" width="120" height="46" rx="9"/>
<rect class="b1" x="635" y="66" width="100" height="46" rx="9"/>
<line class="l" x1="155" y1="89" x2="180" y2="89" marker-end="url(#arr)"/>
<line class="l" x1="310" y1="89" x2="335" y2="89" marker-end="url(#arr)"/>
<line class="l" x1="465" y1="89" x2="490" y2="89" marker-end="url(#arr)"/>
<line class="l" x1="610" y1="89" x2="635" y2="89" marker-end="url(#arr)"/>
<text class="ts" x="90" y="80" text-anchor="middle" dominant-baseline="middle">客户端</text>
<text class="ts" x="90" y="99" text-anchor="middle" dominant-baseline="middle">长连接</text>
<text class="ts" x="245" y="80" text-anchor="middle" dominant-baseline="middle">接入层</text>
<text class="ts" x="245" y="99" text-anchor="middle" dominant-baseline="middle">TLS / 鉴权</text>
<text class="ts" x="400" y="80" text-anchor="middle" dominant-baseline="middle">协议层</text>
<text class="ts" x="400" y="99" text-anchor="middle" dominant-baseline="middle">帧 / 心跳</text>
<text class="ts" x="550" y="80" text-anchor="middle" dominant-baseline="middle">路由层</text>
<text class="ts" x="550" y="99" text-anchor="middle" dominant-baseline="middle">session 映射</text>
<text class="ts" x="685" y="80" text-anchor="middle" dominant-baseline="middle">后端池</text>
<text class="ts" x="685" y="99" text-anchor="middle" dominant-baseline="middle">连接 / 熔断</text>
<rect class="bg" x="20" y="178" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="190" text-anchor="middle" dominant-baseline="middle">四层解耦 · session 映射 · 内存按连接数估算</text>
</svg>
<figcaption>图 1：网关四层结构，连接与后端生命周期分离</figcaption>
</figure>

## 二、后端连接模型：不要 1:1 透传

这是网关设计的第一个分叉口，走错了后面全是补丁。

<figure class="fig">
<svg viewBox="0 0 760 250" class="dg" role="img" aria-label="图 2：1:1 透传会把后端打爆，多路复用把海量连接收敛成少量">
<text class="ts" x="40" y="48">① 1:1 透传</text>
<rect class="b2" x="40" y="58" width="200" height="42" rx="9"/>
<text class="ts" x="140" y="79" text-anchor="middle" dominant-baseline="middle">100 万客户端连接</text>
<line class="l" x1="240" y1="68" x2="400" y2="68" marker-end="url(#arr)"/>
<line class="l" x1="240" y1="79" x2="400" y2="79" marker-end="url(#arr)"/>
<line class="l" x1="240" y1="90" x2="400" y2="90" marker-end="url(#arr)"/>
<rect class="b4" x="400" y="58" width="200" height="42" rx="9"/>
<text class="ts" x="500" y="79" text-anchor="middle" dominant-baseline="middle">100 万后端连接</text>
<text class="ts" x="615" y="79">后端被打爆</text>
<text class="ts" x="40" y="138">② 多路复用</text>
<rect class="b2" x="40" y="148" width="200" height="42" rx="9"/>
<text class="ts" x="140" y="169" text-anchor="middle" dominant-baseline="middle">100 万客户端连接</text>
<line class="la" x1="240" y1="158" x2="400" y2="169" marker-end="url(#arr-a)"/>
<line class="la" x1="240" y1="169" x2="400" y2="169" marker-end="url(#arr-a)"/>
<line class="la" x1="240" y1="180" x2="400" y2="169" marker-end="url(#arr-a)"/>
<rect class="b2" x="400" y="148" width="200" height="42" rx="9"/>
<text class="ts" x="500" y="169" text-anchor="middle" dominant-baseline="middle">几十条长连接</text>
<text class="ts" x="615" y="169">靠 seq 区分</text>
<rect class="bg" x="40" y="206" width="680" height="34" rx="9"/>
<text class="ts" x="380" y="223" text-anchor="middle" dominant-baseline="middle">网关的价值就在这一步：把海量连接收敛成少量后端连接</text>
</svg>
<figcaption>图 2：如果客户端有多少连接、后端就有多少连接，这个网关没有存在的意义</figcaption>
</figure>

正确的模型是**在少量后端长连接上多路复用**：每条请求带一个全局唯一的 `seq`，响应按 `seq` 找回对应的客户端 Channel。

```java
// 路由层维护两张表
Map<Long, Channel>  sessionByUser;      // userId → 客户端 Channel
Map<Long, Long>     userBySeq;          // 请求 seq → userId（等响应回来时用）
```

这样后端只需要维持几十条连接，而不是和客户端连接数相等。代价是**多了一张等待表**，而这张表必须和 RPC 一样带超时清理（见 [RPC 框架骨架](#/practice/rpc)）——否则后端不回响应时，`userBySeq` 会无限增长。

> [!WARNING] 一条后端连接上的队头阻塞
> 多路复用意味着多个用户的请求共享一条 TCP 连接。某个大响应把这条连接占住时，后面的小请求都要排队。所以后端连接池不能只有一两条，也不能把大报文和小报文混在同一条连接上——必要时分开两组池子。

## 三、两条连接的生命周期是独立的

客户端连接断开和后端连接断开，是两件不相干的事，处理方式完全不同：

| 事件 | 该做什么 | 不该做什么 |
| --- | --- | --- |
| 客户端断开 | 清 session 表、清该用户的在途 seq | 不要关后端连接（它还在服务别人） |
| 后端连接断开 | 重连、把在途请求全部失败掉 | 不要断开客户端连接 |
| 用户重复登录 | 按全局路由表踢掉旧连接 | 不要只在本实例找 |

最常见的错误是第一行的括号里那句——因为 1:1 透传的思维惯性，客户端一断就顺手把后端连接也关了。

清理代码要写在 `handlerRemoved` 而不是 `channelInactive`，原因见 [Handler 生命周期](#/core/handler-lifecycle)：握手失败这类路径根本不会触发 `channelInactive`，而那些连接同样占着 session 表的位置。

## 四、百万连接的内存账

这笔账必须在设计阶段就算，而不是压测时才发现。每条连接的固定开销大致是：

```text
Netty Channel + Pipeline + Handler 实例     ~2 KB
读缓冲（按 1 KB 初始，大帧时更多）          ~1 KB
写缓冲（空闲时近 0，积压时按水位线）        0 ~ 64 KB
Session 对象（userId、状态、序号、时间戳）  ~0.5 KB
TLS 会话状态（开 TLS 时）                   ~1 KB
─────────────────────────────────────────
空闲稳态                                    ~5 KB
```

100 万连接 × 5 KB = **5 GB**，这还是**全部空闲**的理想情况。如果写缓冲水位线设成 64 KB，最坏情况下光写缓冲就是 64 GB——当然不可能所有连接同时积压，但**这个上界必须算出来并做限制**。

能动的几个地方：

- **懒分配读缓冲**：空闲连接不预占，Netty 的 `AdaptiveRecvByteBufAllocator` 本身会按实际读到的数据量调整；
- **压缩 session 状态**：别往 session 里塞用户资料、配置快照这类能从别处查到的东西；
- **共享不可变对象**：协议配置、路由规则这类每条连接都一样的，用同一个实例；
- **水位线按连接重要性分级**：普通用户 32 KB，关键链路可以给大一点。

> [!TIP] 用真实连接数做压测，不要外推
> 1 万连接的内存占用 × 100 不等于 100 万连接的占用——GC 行为、Arena 碎片、线程本地缓存都是非线性的（见 [内存池、泄漏检测与直接内存](#/perf/memory)）。

## 五、跨实例的 session 与踢下线

单实例网关里，"同一用户重复登录就踢掉旧连接"很简单：查本地 Map，找到旧 Channel，close。

**多实例下这个逻辑是错的**——用户的旧连接很可能挂在另一台网关上，本地表里根本没有。此时你会得到两条同时在线的连接，推送消息随机落到其中一条，表现为"消息时有时无"。

正确做法是维护一张**全局路由表**（Redis 之类）：

```text
key:   user:{userId}
value: {gatewayInstanceId, channelId, loginAt}
```

新连接登录时：
1. 写入路由表（用 CAS 或 Lua 保证原子，拿到旧值）；
2. 旧值存在且指向**别的实例** → 给那台实例发一条踢下线指令（走消息队列或实例间 RPC）；
3. 旧值指向**本实例** → 直接 close 本地那条。

两个细节容易漏：

- **路由表要有过期时间**。网关实例被 kill -9 时来不及清理，留下的条目会让后续推送一直发往一个不存在的实例。TTL 配合心跳续期能自愈。
- **踢下线要带 loginAt 或版本号**。否则两次快速登录可能出现"后到的踢掉先到的，但先到的那条踢下线指令晚到，把新连接也踢了"。

## 例子：session 条目与清理

```java
class Session {
    final long    userId;
    final Channel clientChannel;
    final long    loginAt;          // 用于踢下线时比对版本
    volatile int  lastSeq;          // 幂等与重放判断
    volatile long lastHeartbeatAt;
}

@Override
public void handlerRemoved(ChannelHandlerContext ctx) {
    Session s = ctx.channel().attr(SESSION).get();
    if (s == null) return;                       // 握手就失败的连接

    sessionByUser.remove(s.userId, s.clientChannel);   // 双参数，值匹配才删
    routeTable.removeIfMatches(s.userId, instanceId, s.loginAt);
    failPendingRequests(s.userId);               // 在途 seq 全部失败掉
    // 注意：不动后端连接
}
```

`sessionByUser.remove(key, value)` 用双参数版本是关键——用户换设备重连时，新连接可能已经把表里的 value 换掉了，单参数 remove 会把新连接误删，表现为"刚登录就收不到推送"。

## 深化：批量转发的收益与代价

网关最容易被忽略的开销是**系统调用次数**。一条消息一次 `writeAndFlush`，百万连接下就是每秒百万次 syscall。

优化手段是在一次 EventLoop 循环里攒一批再 flush：

```java
// channelRead 里只 write，不 flush
ctx.write(msg);

// 本轮读事件全部处理完后统一 flush
@Override
public void channelReadComplete(ChannelHandlerContext ctx) {
    ctx.flush();
}
```

`channelReadComplete` 正是为这个场景准备的——它在**本轮所有 `channelRead` 之后**触发一次。这个改动通常能把 syscall 次数降一个数量级，而代码只多两行。

但要清楚代价：

**① 延迟增加。** 消息要等本轮读完才发出去。对实时性要求极高的场景（行情、游戏同步），这点延迟可能不可接受。

**② 批大小不可控。** 它取决于这一轮读到了多少数据，流量低谷时一批可能只有一条，批量根本没发生。

**③ 和背压的交互。** 攒批期间 `ChannelOutboundBuffer` 在涨，而 `isWritable()` 的检查如果只在 flush 时做，可能已经积压过头了。批量写一定要配合水位线检查（见 [写缓冲、水位线与背压](#/perf/backpressure)）。

所以这是个**按 SLO 做的取舍**：推送类服务通常值得（吞吐优先），交易类通常不值得（延迟优先）。混合业务的网关可以按消息优先级分流——高优先级立即 flush，普通消息攒批。

> [!TIP] 指标要分层埋
> 客户端连接数、后端连接数、写缓冲积压、路由失败数、在途 seq 数量——这五个要分别监控。只看一个总的"网关 QPS"，出问题时完全不知道卡在哪一层。

## 常见坑

1. **客户端连接 1:1 透传到后端**
   现象：后端连接数被打爆，或网关根本扛不住连接数。
   原因：没有做多路复用。
   修复：少量后端长连接 + seq 多路复用。

2. **客户端断开时顺手关掉后端连接**
   现象：一个用户下线，其他用户的请求全失败。
   原因：两条连接的生命周期被绑在一起。
   修复：各自独立管理。

3. **把业务逻辑写进接入层 Handler**
   现象：EventLoop 被阻塞，全局延迟升高。
   原因：分层被打破。
   修复：接入层只做 TLS、鉴权、连接管理。

4. **多实例下只在本地找旧连接**
   现象：同一用户两条连接同时在线，推送时有时无。
   原因：旧连接挂在别的实例上。
   修复：全局路由表 + 跨实例踢下线指令。

5. **路由表没有 TTL**
   现象：实例被 kill -9 后，推送持续发往不存在的实例。
   原因：条目没人清理。
   修复：配 TTL，靠心跳续期。

6. **没算单连接内存就上百万连接**
   现象：压测到几十万连接时 OOM。
   原因：每连接几 KB 乘以连接数是个很大的数。
   修复：设计阶段算账，并用真实连接数压测而非外推。

## 自测题

> [!QUESTION] 网关为什么不能把客户端连接 1:1 透传到后端？
> 那样后端连接数等于客户端连接数，后端会被打爆，网关也就失去了存在意义。正确做法是在少量后端长连接上用 seq 多路复用，把海量连接收敛成少量。

> [!QUESTION] 客户端连接断开时，该不该关闭后端连接？
> 不该。后端连接是复用的，还在为其他用户服务。该做的是清 session 表、清该用户的在途 seq，并把清理写在 `handlerRemoved` 而不是 `channelInactive`。

> [!QUESTION] 百万连接的内存怎么估算？空闲稳态大约多少？
> 按每连接的固定开销乘连接数：Channel+Pipeline 约 2 KB、读缓冲约 1 KB、session 约 0.5 KB、TLS 约 1 KB，空闲稳态约 5 KB，百万连接约 5 GB。写缓冲的最坏情况要按水位线单独算上界。

> [!QUESTION] 多实例网关怎么实现"重复登录踢掉旧连接"？
> 靠全局路由表记录 `userId → {实例, channelId, loginAt}`。新登录时原子地写入并取回旧值，旧值指向别的实例就发跨实例踢下线指令。路由表要有 TTL，踢下线指令要带 loginAt 防止踢错。

> [!QUESTION] `channelReadComplete` 批量 flush 的收益和代价是什么？
> 收益是把每消息一次 syscall 降一个数量级；代价是延迟增加、批大小不可控、以及攒批期间写缓冲在涨需要配合水位线检查。属于按 SLO 做的取舍。

> [!QUESTION] 多路复用的后端连接有什么风险？
> 队头阻塞——多个用户共享一条 TCP 连接，一个大响应会让后面的小请求排队。所以连接池不能只有一两条，大报文和小报文最好分开两组池子。
