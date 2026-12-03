---
level: 进阶
tags: [网关, 长连接, 连接管理, 路由, 灰度]
summary: 长连接网关设计：接入层、协议层、路由层与后端连接池的职责边界，以及连接数、内存与故障隔离的关键取舍。
---

# 长连接网关设计

> [!ABSTRACT] 一句话版本
> - 网关的核心价值是把连接生命周期与业务处理解耦，而不是简单转发字节。
> - 接入层、协议层、路由层、后端连接池要独立，否则一处变更牵动全局。
> - 连接数指标、写缓冲指标与后端连接池指标必须分开看。

## 一、四层职责

| 层 | 职责 | 不要做什么 |
| --- | --- | --- |
| 接入 | TLS、鉴权、连接管理 | 业务逻辑 |
| 协议 | 帧解析、心跳、序列化 | 路由决策 |
| 路由 | 用户 → 后端实例映射 | IO 细节 |
| 后端池 | 连接池、超时、熔断 | 协议解析 |

每层通过消息对象传递，而不是直接操作 ByteBuf。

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

## 二、连接与session

客户端连接与后端连接是两个独立生命周期。网关要维护映射表，并处理：

- 客户端断开时释放后端连接；
- 后端断开时通知客户端并重连；
- 用户重复登录时踢掉旧连接（需要全局 session 表）。

## 三、内存与连接数

百万连接的内存估算：每连接 ByteBuf 缓冲 + Pipeline + session 对象。即使每连接只 10 KB，一百万连接也要 10 GB。

优化方向：懒分配读缓冲、共享不可变配置、压缩 session 状态、按连接级别设置水位线。

## 四、故障隔离

> [!CAUTION] 不要让一个用户拖垮网关
> 单连接写缓冲过大时，应只关闭该连接；全局 EventLoop 阻塞则说明有业务逻辑混入了 IO 线程。

按业务或租户分组 EventLoop，是低成本的隔离手段。

## 例子：session 映射条目

```java
class Session {
    Channel clientChannel;
    Channel backendChannel;
    long userId;
    String protocolVersion;
    int lastSeq;          // 用于幂等与重放判断
    long lastHeartbeatAt; // 用于在线状态与超时
}
```

关闭客户端连接时必须同时清理 session 表与后端连接，否则连接数会只涨不跌。

## 深化：灰度与多版本

- 协议版本号在接入层解析，路由层据此选择后端版本池。
- 灰度期间同一用户可以固定路由到同一版本，避免状态跳变。
- 后端版本下线前，先确认没有活跃 session。

> [!TIP] 指标分层
> 客户端连接数、后端连接数、写缓冲积压、路由失败数要分别监控。

## 进阶：Gather 与批量转发

网关转发时应尽量避免「一条消息一次 write」。做法：

- 在一个 EventLoop 循环中收集多条消息，批量 flush；
- 对同目标的消息合并到 CompositeByteBuf；
- 用 writable 状态控制批量大小。

批量会提高吞吐但增加延迟，网关要按 SLO 选择批大小。

## 常见坑

1. 把业务逻辑写进接入层 Handler
2. 客户端连接与后端连接共用生命周期
3. 忽略单连接内存成本
4. 所有用户共用一个 EventLoop 且无隔离
5. 没有 session 踢下线机制

## 自测题

> [!QUESTION] 长连接网关四层职责如何划分？
> 接入层做 TLS/鉴权/连接管理，协议层做帧与心跳，路由层维护 session 映射，后端池做连接与熔断。

> [!QUESTION] 客户端连接与后端连接为什么要解耦？
> 两者生命周期不同；解耦后才能独立重连、踢下线、灰度路由与资源回收。

> [!QUESTION] 百万连接内存怎么估算？
> 按每连接缓冲 + Pipeline + session 对象的实际大小乘连接数，并留足 GC 与峰值余量。

> [!QUESTION] 故障隔离的基本原则是什么？
> 单连接问题只关单连接；业务逻辑不得混入 EventLoop；必要时按租户分组 EventLoop。
