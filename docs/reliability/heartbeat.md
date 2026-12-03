---
level: 进阶
tags: [心跳, IdleStateHandler, 重连, 连接管理]
summary: 心跳、重连与连接管理：IdleStateHandler 的三种空闲状态、应用层 ACK 与指数退避，避免心跳风暴与惊群。
---

# 心跳、重连与连接管理

> [!ABSTRACT] 一句话版本
> - TCP keepalive 默认小时级，不能替代应用层心跳。
> - `IdleStateHandler` 只报告空闲，不会替你发心跳或断连接。
> - 重连必须指数退避加抖动，否则大量客户端同时恢复会打垮服务端。

## 一、IdleStateHandler 三种状态

```java
ch.pipeline().addLast(new IdleStateHandler(30, 20, 0, TimeUnit.SECONDS));
```

- readerIdle：多久没读到数据；
- writerIdle：多久没写数据；
- allIdle：两者都空闲。

收到 `IdleStateEvent` 后在 `userEventTriggered()` 中发心跳或关闭连接。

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

## 二、心跳要等 ACK

只发不等响应的心跳无法发现「单向不通」。心跳帧应带序号，服务端回 ACK，客户端超时未收到则断线重连。

> [!NOTE] 心跳间隔
> 要小于 NAT / 防火墙会话超时，一般 15～60 秒；过短会增加带宽与电量消耗。

## 三、重连策略

```text
delay = min(maxDelay, base * 2^attempt) + random(0, jitter)
```

固定间隔重连会造成惊群；加抖动后客户端恢复时间分散，服务端更容易承受。

## 四、连接状态机

把连接管理成显式状态：CONNECTING → AUTHENTICATED → ACTIVE → RECONNECTING → CLOSED。

每个状态允许的 Operation 不同，例如 CONNECTING 时不能发送业务请求。

## 例子：userEventTriggered 骨架

```java
@Override
public void userEventTriggered(ChannelHandlerContext ctx, Object evt) {
    if (evt instanceof IdleStateEvent) {
        IdleState state = ((IdleStateEvent) evt).state();
        if (state == IdleState.READER_IDLE) {
            if (missedHeartbeat.incrementAndGet() >= 3) {
                ctx.close(); return;
            }
        }
        ctx.writeAndFlush(new Ping(seq.incrementAndGet()));
    } else {
        ctx.fireUserEventTriggered(evt);
    }
}
```

## 深化：心跳风暴

- 服务端重启后所有客户端同时重连，容易形成流量洪峰；抖动是必需项。
- 心跳失败不要无限重试，达到阈值后进入长退避并告警。
- 心跳帧尽量小，且不要触发业务指标统计。

> [!TIP] 把心跳与业务保活分开
> 业务层的「用户在线状态」应基于最近业务消息，而不是仅凭心跳。

## 进阶：半开连接与 NAT

NAT 映射超时后，客户端与服务端都认为自己仍有连接，但实际路径已断。此时心跳会持续写到「黑洞」，直到内核缓冲满。

对策：

- 心跳超时后主动 close，不要等 write 失败；
- 监控「最后一条业务消息时间」与「最后心跳 ACK 时间」两个指标；
- 移动端从后台恢复时强制重连，不依赖旧连接。

## 常见坑

1. 只依赖 TCP keepalive
2. 心跳不等 ACK
3. 固定 1 秒重连
4. 重连没有上限
5. IdleStateHandler 触发后直接 close 而不发心跳

## 自测题

> [!QUESTION] IdleStateHandler 的作用是什么？
> 检测读/写/总空闲并触发 IdleStateEvent；它不会自动发心跳或关闭连接。

> [!QUESTION] 为什么心跳要等 ACK？
> 只发不等无法发现单向不通或对端进程假死；带序号的 ACK 才能确认链路双向可用。

> [!QUESTION] 重连为什么要指数退避加抖动？
> 避免大量客户端同时恢复形成惊群；抖动把恢复时间分散，降低服务端瞬时压力。

> [!QUESTION] 心跳间隔如何取？
> 小于 NAT/防火墙会话超时，常见 15～60 秒；过短会增加带宽与电量消耗。
