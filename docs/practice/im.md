---
level: 深入
tags: [IM, 推送, 在线状态, ACK, 离线同步, 容量规划]
summary: 用 Netty 搭 IM / 推送服务：连接层与逻辑层拆分、会话路由表、会话内 seq 有序、ACK 重试、离线拉取、移动端心跳与容量估算。
---

# IM 推送服务：在线状态、消息投递与 ACK

> [!ABSTRACT] 一句话版本
> - 连接层（Netty 网关）只管「连接在哪、推给谁」，有状态但不懂业务；逻辑层无状态，负责 seq 分配、存储与路由。
> - 「必达」不是靠 TCP，而是靠 **会话内单调 seq + 客户端 ACK + 服务端有限次重试 + 重连后按 seq 拉取** 四件套。
> - 移动端心跳间隔由 NAT 超时决定、被电量约束；单节点容量按「每连接堆内 + 内核内存」算，几十万连接的瓶颈往往在内存和定时器，而不是 CPU。

## 一、整体架构：连接层与逻辑层为什么必须拆开

最常见的结构错误，是把业务逻辑写进持有长连接的 Netty 进程：每次发版都要重启网关，几十万连接同时重连，登录风暴打穿鉴权和 Redis（「重连雪崩」）。所以第一刀切在**连接**与**业务**之间：

| 层 | 状态 | 职责 | 发版频率 |
| --- | --- | --- | --- |
| 连接层（网关） | 有状态：持有 Channel | TLS、登录握手、心跳、编解码、下行推送、ACK 计时 | 低（按月），且必须灰度、分批 |
| 逻辑层（消息 / 会话 / 群组服务） | 无状态 | 鉴权、seq 分配、落库、路由查询、扇出、已读 | 高（按天） |
| 存储层 | 持久状态 | 路由表（Redis）、消息时间线（DB / KV）、MQ | — |

上行：网关把解码后的消息对象 RPC 给逻辑层；下行：逻辑层查路由表找到目标网关，经 MQ 或 RPC 投递，由该网关写进 Channel。

<figure class="fig">
<svg viewBox="0 0 760 330" class="dg" role="img" aria-label="图 1：IM 服务整体架构，连接层与逻辑层分离，路由表决定下行投递到哪个网关">
<text class="ts" x="380" y="22" text-anchor="middle">连接层只管连接与推送，逻辑层只管消息语义</text>
<rect class="b1" x="20" y="60" width="110" height="40" rx="9"/>
<rect class="b1" x="20" y="130" width="110" height="40" rx="9"/>
<rect class="b1" x="20" y="200" width="110" height="40" rx="9"/>
<text class="ts" x="75" y="80" text-anchor="middle" dominant-baseline="middle">手机 App</text>
<text class="ts" x="75" y="150" text-anchor="middle" dominant-baseline="middle">Web / 小程序</text>
<text class="ts" x="75" y="220" text-anchor="middle" dominant-baseline="middle">PC 客户端</text>
<rect class="bg" x="165" y="42" width="165" height="218" rx="10"/>
<text class="ts" x="247" y="58" text-anchor="middle" dominant-baseline="middle">连接层（Netty 网关）</text>
<rect class="b2" x="180" y="75" width="135" height="70" rx="9"/>
<rect class="b2" x="180" y="170" width="135" height="70" rx="9"/>
<text class="tb" x="247" y="92" text-anchor="middle" dominant-baseline="middle">网关 GA</text>
<text class="ts" x="247" y="112" text-anchor="middle" dominant-baseline="middle">鉴权 · 心跳 · 编解码</text>
<text class="ts" x="247" y="130" text-anchor="middle" dominant-baseline="middle">约 50 万连接</text>
<text class="tb" x="247" y="187" text-anchor="middle" dominant-baseline="middle">网关 GB</text>
<text class="ts" x="247" y="207" text-anchor="middle" dominant-baseline="middle">下行推送 · ACK 计时</text>
<text class="ts" x="247" y="225" text-anchor="middle" dominant-baseline="middle">约 50 万连接</text>
<line class="l" x1="130" y1="80" x2="180" y2="95" marker-end="url(#arr)"/>
<line class="l" x1="130" y1="150" x2="180" y2="130" marker-end="url(#arr)"/>
<line class="l" x1="130" y1="220" x2="180" y2="210" marker-end="url(#arr)"/>
<rect class="bg" x="370" y="42" width="190" height="218" rx="10"/>
<text class="ts" x="465" y="58" text-anchor="middle" dominant-baseline="middle">逻辑层（无状态）</text>
<rect class="b3" x="385" y="75" width="160" height="50" rx="9"/>
<rect class="b3" x="385" y="140" width="160" height="50" rx="9"/>
<rect class="b3" x="385" y="205" width="160" height="50" rx="9"/>
<text class="tb" x="465" y="92" text-anchor="middle" dominant-baseline="middle">消息服务</text>
<text class="ts" x="465" y="110" text-anchor="middle" dominant-baseline="middle">去重 · 分配 seq · 落库</text>
<text class="tb" x="465" y="157" text-anchor="middle" dominant-baseline="middle">会话与在线状态</text>
<text class="ts" x="465" y="175" text-anchor="middle" dominant-baseline="middle">登录 · 踢下线 · 多端</text>
<text class="tb" x="465" y="222" text-anchor="middle" dominant-baseline="middle">群组服务</text>
<text class="ts" x="465" y="240" text-anchor="middle" dominant-baseline="middle">成员 · 扇出 · 已读</text>
<line class="l" x1="315" y1="100" x2="385" y2="100" marker-end="url(#arr)"/>
<text class="ts" x="350" y="90" text-anchor="middle">① 上行</text>
<line class="ld" x1="315" y1="160" x2="385" y2="165" marker-end="url(#arr)"/>
<rect class="b5" x="600" y="60" width="140" height="44" rx="9"/>
<rect class="b5" x="600" y="120" width="140" height="44" rx="9"/>
<rect class="b5" x="600" y="180" width="140" height="44" rx="9"/>
<text class="tb" x="670" y="74" text-anchor="middle" dominant-baseline="middle">Redis 路由表</text>
<text class="ts" x="670" y="92" text-anchor="middle" dominant-baseline="middle">userId → 网关 + connId</text>
<text class="tb" x="670" y="134" text-anchor="middle" dominant-baseline="middle">MQ / RPC</text>
<text class="ts" x="670" y="152" text-anchor="middle" dominant-baseline="middle">按网关分 topic</text>
<text class="tb" x="670" y="194" text-anchor="middle" dominant-baseline="middle">消息存储</text>
<text class="ts" x="670" y="212" text-anchor="middle" dominant-baseline="middle">会话时间线 · 离线</text>
<line class="l" x1="545" y1="92" x2="600" y2="82" marker-end="url(#arr)"/>
<line class="l" x1="545" y1="105" x2="600" y2="140" marker-end="url(#arr)"/>
<line class="l" x1="545" y1="115" x2="600" y2="195" marker-end="url(#arr)"/>
<line class="ld" x1="545" y1="160" x2="600" y2="92" marker-end="url(#arr)"/>
<line class="la" x1="740" y1="142" x2="752" y2="142"/>
<line class="la" x1="752" y1="142" x2="752" y2="282"/>
<line class="la" x1="752" y1="282" x2="247" y2="282"/>
<line class="la" x1="247" y1="282" x2="247" y2="240" marker-end="url(#arr-a)"/>
<text class="ts" x="500" y="274" text-anchor="middle">② 下行：按路由表投到目标网关，再写进对应 Channel</text>
<rect class="bg" x="20" y="298" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="310" text-anchor="middle" dominant-baseline="middle">会话内 seq 保证有序 · ACK + 重试保证送达 · 离线按 seq 拉取兜底</text>
</svg>
<figcaption>图 1：IM 整体架构，网关有状态但不懂业务，逻辑层无状态；下行投递靠路由表找到目标网关</figcaption>
</figure>

线程归属：解码、心跳、写 Channel 都在 Channel 绑定的 EventLoop 上；调用逻辑层的 RPC 必须异步，回调里要碰 Channel 状态时用 `ctx.executor().execute(...)` 切回去（见 [业务线程池隔离：别阻塞 EventLoop](#/perf/threading)）。

## 二、登录握手与会话注册表

流程：TCP / TLS 握手 → 首包 `LOGIN(token, deviceId, platform, lastSyncSeq)` → 异步鉴权 → 写路由表 → 回 `LOGIN_OK` → 客户端发起离线同步。要点：

1. **登录超时**：连上 10 秒内不发 LOGIN 就关，防止扫描器和半开连接占满文件描述符。
2. **鉴权不阻塞 EventLoop**：本地 JWT 验签（几十微秒）可留在 EventLoop，查库 / RPC 必须异步。
3. **两张表**：网关本地 `ConcurrentHashMap<Long, Session>`（或 `Channel.attr`）用于下行定位 Channel；Redis 路由表用于跨节点查找。
4. **同端互踢**：同一 uid 同一 platform 再次登录，向旧连接所在网关发 KICK，旧连接写 `KICKED` 帧后关闭。

```java
public class LoginHandler extends SimpleChannelInboundHandler<LoginReq> {
    static final AttributeKey<Session> SESSION = AttributeKey.valueOf("im.session");
    private final AuthClient auth;            // 异步鉴权客户端（示意）
    private final SessionRegistry registry;   // 本地表 + Redis 路由（示意）

    @Override
    public void channelActive(ChannelHandlerContext ctx) {
        ctx.executor().schedule(() -> {        // 10s 内未登录则关闭
            if (ctx.channel().attr(SESSION).get() == null) ctx.close();
        }, 10, TimeUnit.SECONDS);
        ctx.fireChannelActive();
    }

    @Override
    protected void channelRead0(ChannelHandlerContext ctx, LoginReq req) {
        auth.verify(req.token()).whenComplete((uid, err) ->
            ctx.executor().execute(() -> {     // 切回本 Channel 的 EventLoop
                if (err != null || uid == null) {
                    ctx.writeAndFlush(LoginResp.fail()).addListener(ChannelFutureListener.CLOSE);
                    return;
                }
                Session s = new Session(uid, req.deviceId(), req.platform(), ctx.channel());
                ctx.channel().attr(SESSION).set(s);
                registry.register(s);           // 写本地表 + 异步写 Redis
                ctx.writeAndFlush(LoginResp.ok(s.connId()));
                ctx.pipeline().remove(this);    // 登录完成后不再需要本 handler
            }));
    }
}
```

路由表推荐按「用户 + 端」建 key：`im:route:{uid}:{platform}` → `gw-07#c-81342`，TTL 设为心跳间隔的 2～3 倍，由心跳顺带续期。删除时一定要 **比较后删除**：旧连接的 `channelInactive` 可能晚于新连接的登录到达，直接 `DEL` 会把新连接的路由删掉，用户「在线却收不到消息」。

```text
-- KEYS[1]=im:route:{uid}:{platform}   ARGV[1]=本连接的 gw#connId
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('DEL', KEYS[1])
end
return 0
```

> [!TIP] 续期不要每次心跳都打 Redis
> 50 万连接、心跳 240 秒，每节点续期 QPS ≈ 500000 / 240 ≈ 2083；20 个网关就是 4 万 QPS 的写。做法：本地记录上次续期时间，只在超过 TTL 的 1/3 时才续期，并用 pipeline 批量提交，写量能降到原来的几分之一。

## 三、消息 ID 与会话内有序

IM 里至少有三种 ID，各管一件事，混用就会出 bug：

| ID | 谁生成 | 作用 | 典型实现 |
| --- | --- | --- | --- |
| clientMsgId | 发送端 | 发送重试去重（幂等键） | UUID / 设备内自增 |
| seq | 服务端，按会话 | 会话内全序、断点续传位点 | Redis `INCR im:seq:{convId}` 或号段分配 |
| msgId（全局） | 服务端 | 存储主键、跨会话引用（撤回、引用回复） | Snowflake 类 64 位 ID |

为什么不用时间戳排序？多机时钟有毫秒级漂移，且时间戳**不连续**，接收端无法判断「中间是否丢了消息」。连续 seq 的价值在于**能发现空洞**：收到 1025 而本地最大是 1023，就知道 1024 丢了，主动按区间拉取。有序只保证**会话内**，不保证跨会话全局顺序；seq 分配靠 Redis `INCR` 的原子性，或把同一 convId 哈希到同一分区串行处理。

## 四、投递路径、ACK 与重试

下图是一条单聊消息从 A 到 B 的完整往返。注意两个 ACK 是不同的东西：④ 是服务端告诉发送方「我已落库」，⑨ 是接收方告诉服务端「我已收到」。

<figure class="fig">
<svg viewBox="0 0 760 400" class="dg" role="img" aria-label="图 2：单聊消息投递与 ACK 时序，发送确认和送达确认是两段独立的确认">
<rect class="b1" x="10" y="40" width="100" height="34" rx="8"/>
<rect class="b2" x="135" y="40" width="100" height="34" rx="8"/>
<rect class="b3" x="265" y="40" width="100" height="34" rx="8"/>
<rect class="b5" x="395" y="40" width="100" height="34" rx="8"/>
<rect class="b2" x="520" y="40" width="100" height="34" rx="8"/>
<rect class="b1" x="645" y="40" width="100" height="34" rx="8"/>
<text class="ts" x="60" y="57" text-anchor="middle" dominant-baseline="middle">发送方 A</text>
<text class="ts" x="185" y="57" text-anchor="middle" dominant-baseline="middle">网关 GA</text>
<text class="ts" x="315" y="57" text-anchor="middle" dominant-baseline="middle">消息服务</text>
<text class="ts" x="445" y="57" text-anchor="middle" dominant-baseline="middle">存储 / MQ</text>
<text class="ts" x="570" y="57" text-anchor="middle" dominant-baseline="middle">网关 GB</text>
<text class="ts" x="695" y="57" text-anchor="middle" dominant-baseline="middle">接收方 B</text>
<line class="ld" x1="60" y1="74" x2="60" y2="358"/>
<line class="ld" x1="185" y1="74" x2="185" y2="358"/>
<line class="ld" x1="315" y1="74" x2="315" y2="358"/>
<line class="ld" x1="445" y1="74" x2="445" y2="358"/>
<line class="ld" x1="570" y1="74" x2="570" y2="358"/>
<line class="ld" x1="695" y1="74" x2="695" y2="358"/>
<line class="l" x1="60" y1="100" x2="185" y2="100" marker-end="url(#arr)"/>
<text class="ts" x="122" y="93" text-anchor="middle">① SEND(cid=c7)</text>
<line class="l" x1="185" y1="128" x2="315" y2="128" marker-end="url(#arr)"/>
<text class="ts" x="250" y="121" text-anchor="middle">② 上行转发</text>
<line class="l" x1="315" y1="156" x2="445" y2="156" marker-end="url(#arr)"/>
<text class="ts" x="380" y="149" text-anchor="middle">③ 去重 · 分配 seq · 落库</text>
<line class="l" x1="315" y1="184" x2="185" y2="184" marker-end="url(#arr)"/>
<text class="ts" x="250" y="177" text-anchor="middle">④ SEND_ACK(seq)</text>
<line class="l" x1="185" y1="208" x2="60" y2="208" marker-end="url(#arr)"/>
<text class="ts" x="122" y="201" text-anchor="middle">⑤ 发送成功</text>
<line class="l" x1="315" y1="236" x2="445" y2="236" marker-end="url(#arr)"/>
<text class="ts" x="380" y="229" text-anchor="middle">⑥ 查路由后投 MQ</text>
<line class="l" x1="445" y1="264" x2="570" y2="264" marker-end="url(#arr)"/>
<text class="ts" x="507" y="257" text-anchor="middle">⑦ GB 消费</text>
<line class="l" x1="570" y1="292" x2="695" y2="292" marker-end="url(#arr)"/>
<text class="ts" x="632" y="285" text-anchor="middle">⑧ PUSH(seq=1024)</text>
<line class="la" x1="695" y1="320" x2="570" y2="320" marker-end="url(#arr-a)"/>
<text class="ta" x="632" y="313" text-anchor="middle">⑨ ACK(seq)</text>
<line class="l" x1="570" y1="348" x2="315" y2="348" marker-end="url(#arr)"/>
<text class="ts" x="442" y="341" text-anchor="middle">⑩ 更新送达位点</text>
<rect class="bg" x="20" y="368" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="380" text-anchor="middle" dominant-baseline="middle">⑨ 超时未到：GB 按 2s → 4s → 8s 重推 3 次，仍失败则停止重推，等 B 重连按 seq 拉取</text>
</svg>
<figcaption>图 2：单聊投递与 ACK 时序，④ 是「已落库」确认，⑨ 是「已送达」确认，二者缺一不可</figcaption>
</figure>

### 跨节点路由：MQ 还是 RPC

| 方式 | 做法 | 优点 | 缺点 |
| --- | --- | --- | --- |
| MQ | 每个网关订阅自己的 topic（如 `im-push-gw-07`） | 削峰、网关重启期间消息不丢、天然解耦 | 多一跳，p99 增加 5～20 ms；topic 数随网关数增长 |
| RPC 直连 | 逻辑层按路由表直接调用目标网关 | 延迟最低（同机房 1～2 ms） | 网关故障时调用方要处理失败与降级 |

常见折中：单聊 RPC 直连，失败降级为「只落库、等拉取」；群聊和系统推送走 MQ 削峰。无论哪种都要**先落库再投递**。

### ACK 与重试：用共享时间轮，不要每条消息一个定时任务

```java
// 每个网关一个共享时间轮：tick 100ms，512 个槽
private final HashedWheelTimer timer = new HashedWheelTimer(100, TimeUnit.MILLISECONDS, 512);
private final ConcurrentMap<Long, Timeout> pending = new ConcurrentHashMap<>(); // key = pushId

void push(Channel ch, PushMsg msg, int attempt) {
    if (!ch.isActive() || !ch.isWritable()) { markUndelivered(msg); return; } // 慢端不再堆积
    ch.writeAndFlush(msg, ch.voidPromise());
    long delayMs = 2000L << attempt;                     // 2s、4s、8s
    pending.put(msg.pushId(), timer.newTimeout(t -> {
        if (pending.remove(msg.pushId()) == null) return; // 已经 ACK
        if (attempt >= 2) markUndelivered(msg);           // 3 次仍未确认：交给离线同步
        else ch.eventLoop().execute(() -> push(ch, msg, attempt + 1));
    }, delayMs, TimeUnit.MILLISECONDS));
}

void onAck(long pushId) {                                 // 客户端 ACK 到达（EventLoop 线程）
    Timeout t = pending.remove(pushId);
    if (t != null) t.cancel();
}
```

几个要点：时间轮回调跑在 `HashedWheelTimer` 自己的 worker 线程上，所以重推要 `ch.eventLoop().execute(...)` 切回去；`isWritable()` 为 false 说明这台手机网络已经很慢，继续写只会把消息堆在 `ChannelOutboundBuffer` 里吃堆外内存（参见 [写缓冲、水位线与背压](#/perf/backpressure)）；客户端按 seq 去重，所以重复推送是安全的——**至少一次投递 + 接收端幂等 = 效果上的恰好一次**。

ACK 可以做成**累计确认**：客户端每 200 ms 或每 20 条回一次 `ACK(convId, maxContiguousSeq)`，一条 ACK 清掉该会话所有 ≤ seq 的待确认项，上行包量能降一个数量级。

## 五、离线存储、重连同步、多端与已读

**存储模型**：单聊用「写扩散到每个会话的时间线」即可；群聊用「读扩散」——消息只写一份到群时间线，每个成员只记自己的读位点 `readSeq`。否则一个 500 人群每条消息要写 500 份。

**重连同步**：客户端登录后上报各会话 `lastSeq`（或一个全局同步游标），服务端分页返回 `seq > lastSeq` 的消息，每页 100～200 条。比服务端整包下推安全：离线一周积压上万条时，下推会把单连接写缓冲瞬间撑到几十 MB。

**多端**：每个设备一条路由、一份同步游标；发送方自己的其他设备也要收到一份（多端同步），否则 PC 上发的消息手机上看不到。

**已读回执**：单聊把 `READ(convId, readSeq)` 发给对端并同步给自己其他设备（清角标）。群已读成本 O(成员数)，一般只对小群开启，或只统计已读人数并合并上报（同群每 3 秒最多一次）。

## 六、心跳：NAT 超时与电量之间的算术

移动网络的连接要穿过运营商 NAT，表项在无流量一段时间后被回收，之后服务端推的包被丢弃，**双方都以为连接还在**。NAT 超时因运营商和网络环境差异很大（一两分钟到几十分钟），必须实测。心跳越密越费电：每次发包都要唤醒射频，发完还在高功率「拖尾」秒级到十秒级。按每次拖尾 10 秒粗算：

```text
心跳 60s ： 86400 / 60  = 1440 次/天 × 10s ≈ 4.0 小时射频高功率
心跳 240s： 86400 / 240 =  360 次/天 × 10s ≈ 1.0 小时射频高功率
服务端：  50 万连接 / 240s ≈ 2083 个心跳包/秒，CPU 上可以忽略
```

常见策略是**自适应心跳**：从 60 秒起步，连续成功就按 30 秒步长加大，某次失效则回退一档并固定；网络类型变化时重新探测。App 进入后台后（Android Doze、iOS 后台限制）自身心跳不可靠，应依赖系统推送通道唤醒。服务端判死超时取「最大心跳间隔 × 2 + 余量」，避免一次丢包就误杀：

```java
// 客户端心跳最长 240s：服务端 540s 内没读到任何数据才判死
p.addLast(new IdleStateHandler(540, 0, 0, TimeUnit.SECONDS));
p.addLast(new HeartbeatHandler()); // userEventTriggered 收到 READER_IDLE 时 close
```

更多细节见 [心跳、重连与连接管理](#/reliability/heartbeat)。

## 例子：一台网关能扛多少连接

目标：单台 16 核 32 GB 的网关承载 50 万长连接。逐项估算（数字为数量级估算，上线前用 `jmap -histo:live` 和 `/proc/net/sockstat` 实测校准）：

| 项目 | 每连接 | × 50 万 |
| --- | --- | --- |
| Netty 对象：`NioSocketChannel`、Pipeline 与 6～8 个 ctx、`ChannelOutboundBuffer`、attr | 约 1.5～2 KB | 约 0.75～1 GB 堆 |
| 业务 Session（uid、deviceId、游标、待 ACK 计数） | 约 0.3～0.5 KB | 约 0.2 GB 堆 |
| `IdleStateHandler` 的定时任务 | 约 0.1 KB | 约 50 MB，但 50 万个任务在调度队列里 |
| 内核 socket 结构（空闲、无数据在途） | 约 2～4 KB | 约 1～2 GB 内核内存 |
| 读写缓冲（只在有数据时从池里借） | 平均很小 | 峰值取决于并发推送量 |

结论：堆给 4～6 GB（留足 GC 余量）、直接内存上限 2～4 GB、系统预留 2 GB 给内核，32 GB 机器在内存上是宽裕的。真正要提前改的是：

- `ulimit -n` 与 `fs.file-max` 调到 100 万以上；服务端只监听一个端口，**不受**临时端口数量（约 2.8 万）限制，那是客户端侧的问题。
- 推送峰值：1% 用户同时收消息 = 5000 次写 × 200 字节 ≈ 1 MB/s，很轻松。
- 真正的风险是**重连风暴**：50 万连接 30 秒内重连 = 每秒 1.7 万次 TLS 握手；ECDHE 握手约 1 ms CPU，16 核每秒约 1.6 万次，几乎打满。客户端重连必须带随机退避（如 1～30 秒均匀分布），发版必须分批摘流量。

## 深化：热点群的扇出

万人群里一条消息，朴素做法是逻辑层对每个成员查路由、逐个 RPC 投递：一万次 Redis 查询 + 一万次 RPC，再乘以群里每秒几十条消息，逻辑层直接被打爆。正确的做法是把扇出**推迟到离连接最近的地方**：

1. **按网关聚合**：逻辑层批量查出在线成员的路由，按网关分组。一万名在线成员分布在 20 个网关上，就只需要 20 次投递，每次带一个 uid 列表。
2. **网关本地扇出**：网关拿到 `(群消息, [uid...])` 后在本地表里找到 Channel 逐个写。同一个消息体编码一次，用 `retainedDuplicate()` 共享同一块 ByteBuf 写给多个 Channel，避免重复编码与拷贝；每个 Channel 写完由 Netty 各自 release 一次引用。
3. **推通知不推消息**：超大群只下发「群 X 有新消息，最新 seq=N」的轻量通知，并且同一用户同一群每 1～3 秒最多通知一次，客户端收到后按 seq 拉取。这把下行包数从「消息数 × 在线成员数」降到「时间窗数 × 在线成员数」。
4. **隔离**：大群扇出放到独立的 MQ topic 和消费线程池，避免热点群把单聊的投递延迟拖高。

```java
ByteBuf encoded = encoder.encode(groupMsg);           // 只编码一次，refCnt = 1
try {
    for (long uid : uids) {
        Channel ch = localSessions.channelOf(uid);
        if (ch != null && ch.isWritable()) {
            ch.writeAndFlush(encoded.retainedDuplicate(), ch.voidPromise()); // 每次 +1 引用
        }
    }
} finally {
    encoded.release();                                // 释放自己持有的那 1 个引用
}
```

注意这里跨 Channel 写同一个 ByteBuf：`retainedDuplicate()` 给每个写操作独立的读写指针，引用计数是线程安全的，所以即使这些 Channel 分属不同 EventLoop 也没问题。不要直接把 `encoded` 本身写给多个 Channel——读指针会被第一个写操作推进，后面的连接收到的是空包。ByteBuf 的视图与引用计数见 [ByteBuf 深入：引用计数与内存视图](#/core/bytebuf)。

## 常见坑

1. **业务逻辑写在网关里**：每次发版断几十万连接，引发重连雪崩。
2. **路由删除不比较 connId**：旧连接下线把新连接路由删掉，「显示在线却收不到消息」，只在弱网切换时复现。
3. **用时间戳排序**：时钟漂移导致乱序，且无法发现丢消息。
4. **ACK 计时每条消息一个 `schedule`**：几十万任务挂在 EventLoop 定时队列里，ACK 后不 cancel 还会堆积。用共享 `HashedWheelTimer`。
5. **离线消息整包下推 / 不看 `isWritable()`**：写缓冲暴涨，最终 `OutOfDirectMemoryError`。改为客户端按页拉取。
6. **心跳拍脑袋定 30 秒**：耗电投诉；应自适应探测 NAT 超时。
7. **重连不加随机退避**：网关重启后同一秒全部重连，TLS 握手打满 CPU，形成「重启—打满—再重启」循环。

## 自测题

> [!QUESTION] 为什么 IM 的「消息必达」不能只依赖 TCP 的可靠传输？
> 服务端 write 成功只代表进了本机内核缓冲；TCP 也只保证对端内核收到，不保证 App 处理了。NAT 表项被回收、进程被杀都会静默丢数据。所以需要应用层 ACK：推送后等 ACK，2s/4s/8s 重推 3 次，仍失败则停止，靠客户端重连后按 seq 拉取兜底。

> [!QUESTION] 会话内为什么要用连续的 seq，而不是全局 Snowflake ID 来排序？
> Snowflake ID 趋势递增但不连续，接收端无法判断中间是否缺消息；连续 seq 让客户端在收到 1025 而本地最大是 1023 时立刻发现 1024 缺失并按区间补拉。seq 只需要在会话内单调，可用 Redis `INCR im:seq:{convId}` 或号段分配实现，全局 ID 留给存储主键与撤回、引用等跨会话场景。

> [!QUESTION] 用户在手机上从 Wi-Fi 切到 4G，旧连接还没断，新连接已登录，可能出现什么问题？怎么防？
> 旧连接稍后触发 `channelInactive`，如果直接按 uid 删路由，会把新连接的路由删掉，用户「在线却收不到消息」。防法是路由值带上 `网关#connId`，删除时用 Lua 脚本比较值相等才删；同时新登录时主动向旧连接所在网关发 KICK，把旧连接关掉并释放它的待 ACK 项。

> [!QUESTION] 客户端心跳从 60 秒调到 240 秒，电量和服务端负载各变化多少？
> 每天心跳次数从 86400/60 = 1440 降到 86400/240 = 360；按每次唤醒射频拖尾 10 秒估算，高功率时间从约 4 小时降到约 1 小时。服务端 50 万连接的心跳包从约 8333/s 降到约 2083/s。代价是要求 NAT 超时大于 240 秒，否则需要自适应探测后回退；服务端判死超时要相应调到约 540 秒。

> [!QUESTION] 一个万人群每秒 20 条消息，朴素扇出与按网关聚合扇出的投递次数各是多少？
> 假设在线 1 万人分布在 20 个网关：朴素做法每秒 20 × 10000 = 20 万次 RPC 投递；按网关聚合后每秒 20 × 20 = 400 次投递，由网关在本地扇出 20 万次 Channel 写。再叠加「同一用户同一群 1 秒最多通知一次」，下行包从每秒 20 万降到每秒约 1 万。
