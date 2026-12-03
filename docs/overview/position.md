---
level: 基础
tags: [Java 网络, NIO, Netty, Reactor, 阻塞 IO]
summary: Netty 在 Java 网络栈中的位置：它替换了什么、没有替换什么，以及为什么它比手写 NIO 更适合长期维护。
---

# Netty 在 Java 网络栈中的位置

> [!ABSTRACT] 一句话版本
> - JDK NIO 提供 Selector / Channel / Buffer，但不提供线程模型、内存管理与协议栈。
> - Netty 在 NIO 之上补了四层：事件循环、责任链、缓冲管理与编解码框架。
> - Netty 不替你做业务线程池隔离、限流和业务状态机，这些仍是应用层的责任。

## 一、从一次请求看分层

一次 TCP 请求经过：内核 socket → JDK NIO Channel → Netty Channel/Pipeline → 业务 Handler → 业务服务。

Netty 解决的是中间两层：把「selector 轮询 + buffer 搬运 + 事件分发」变成可组合的抽象。

<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 1：Netty 处于 JDK NIO 与业务逻辑之间，负责事件与数据抽象">
<text class="ts" x="380" y="24" text-anchor="middle">Netty 不是替代 Java 网络编程，而是补上生产级缺失层</text>
<rect class="b1" x="25" y="65" width="135" height="46" rx="9"/>
<rect class="b2" x="185" y="65" width="135" height="46" rx="9"/>
<rect class="b3" x="345" y="65" width="135" height="46" rx="9"/>
<rect class="b5" x="505" y="65" width="120" height="46" rx="9"/>
<rect class="b1" x="650" y="65" width="85" height="46" rx="9"/>
<line class="l" x1="160" y1="88" x2="185" y2="88" marker-end="url(#arr)"/>
<line class="l" x1="320" y1="88" x2="345" y2="88" marker-end="url(#arr)"/>
<line class="l" x1="480" y1="88" x2="505" y2="88" marker-end="url(#arr)"/>
<line class="l" x1="625" y1="88" x2="650" y2="88" marker-end="url(#arr)"/>
<text class="ts" x="92" y="79" text-anchor="middle" dominant-baseline="middle">内核 socket</text>
<text class="ts" x="92" y="98" text-anchor="middle" dominant-baseline="middle">连接 / 收发</text>
<text class="ts" x="252" y="79" text-anchor="middle" dominant-baseline="middle">JDK NIO</text>
<text class="ts" x="252" y="98" text-anchor="middle" dominant-baseline="middle">Selector / Buffer</text>
<text class="ts" x="412" y="79" text-anchor="middle" dominant-baseline="middle">Netty Core</text>
<text class="ts" x="412" y="98" text-anchor="middle" dominant-baseline="middle">Pipeline / ByteBuf</text>
<text class="ts" x="565" y="79" text-anchor="middle" dominant-baseline="middle">业务 Handler</text>
<text class="ts" x="565" y="98" text-anchor="middle" dominant-baseline="middle">协议逻辑</text>
<text class="ts" x="692" y="79" text-anchor="middle" dominant-baseline="middle">业务服务</text>
<text class="ts" x="692" y="98" text-anchor="middle" dominant-baseline="middle">线程池</text>
<rect class="bg" x="20" y="178" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="190" text-anchor="middle" dominant-baseline="middle">它解决事件/内存/协议，不解决业务隔离与限流</text>
</svg>
<figcaption>图 1：Netty 处于 JDK NIO 与业务逻辑之间，负责事件与数据抽象</figcaption>
</figure>

## 二、为什么不用手写 NIO

手写 NIO 在 demo 里几十行就能跑，但生产要处理：半包、粘包、selector 空轮询、连接半关闭、写缓冲水位、内存释放、线程切换、TLS Upgrade。

这些恰好是 Netty 的 Core 模块已经解决并经过大规模验证的部分。

## 三、Netty 不做什么

| 不属于 Netty | 由谁负责 |
| --- | --- |
| 业务线程池与隔离 | 应用自己配置 |
| 限流、熔断、降级 | Sentinel / Resilience4j / 自研 |
| 服务发现与负载均衡 | 注册中心 / 网关 |
| 业务状态机 | 应用代码 |

> [!NOTE] 不要把 Pipeline 当业务框架
> Handler 适合做协议和无 IO 阻塞的转换，复杂业务应尽快丢给业务线程池。

## 例子：一次阻塞调用的延迟放大

假设一个 EventLoop 管理 2000 个连接，某 Handler 里做了 20 ms 的 DB 查询：

```text
该 EventLoop 上所有连接的事件处理至少延迟 20 ms
若每秒 100 次这样的调用 → 累计阻塞 2 秒/秒 → 队列无限增长
```

修复：把该 Handler 放到 `DefaultEventExecutorGroup`，或在 handler 中提交业务线程池并用 Promise 回写结果。

## 深化：别把阻塞调用放进 EventLoop

- 一次数据库查询或 HTTP 调用就会阻塞整个 EventLoop，导致同线程上的所有连接延迟飙升。
- 正确做法是 `pipeline` 中只做编解码和非阻塞转换，耗时操作提交给业务线程池。
- 用 `DefaultEventExecutorGroup` 给指定 Handler 单独线程池，是低成本的隔离手段。

> [!TIP] 判断该不该用 Netty
> 需要长连接、自定义协议、高吞吐或低延迟时用；简单 HTTP CRUD 用 Spring MVC 更省事。

## 进阶：从 BIO 到 Reactor 的抽象演进

理解 Netty 定位的最好方式，是比较三种模型：

- BIO：一连接一线程，简单但连接数受限；
- NIO：一 Selector 多线程，但事件循环、粘包、内存管理都要自己写；
- Netty：把上述能力抽象为 Channel / Pipeline / EventLoop，并通过 Handler 组合。

抽象的价值不在代码量，而在**把易错的底层细节收拢到一个经过验证的实现里**。

## 常见坑

1. 把 Netty 当 HTTP 服务器框架替代 Spring
2. 在 EventLoop 里做阻塞 DB 查询
3. 以为 Netty 自带限流与熔断
4. 所有 Handler 共用一个业务线程池
5. 忽略直接内存导致的 RSS 增长

## 自测题

> [!QUESTION] JDK NIO 提供了什么，Netty 补了什么？
> JDK 提供 Selector/Channel/Buffer；Netty 补上 EventLoop 线程模型、Pipeline 责任链、ByteBuf 管理与编解码框架。

> [!QUESTION] Netty 不负责哪些事情？
> 业务线程池隔离、限流熔断、服务发现与业务状态机，这些属于应用层。

> [!QUESTION] 为什么不能在 EventLoop 里做数据库调用？
> EventLoop 单线程服务多个 Channel，阻塞会拖慢同线程所有连接，造成延迟飙升甚至超时雪崩。

> [!QUESTION] 什么时候不该用 Netty？
> 简单的 HTTP CRUD 服务用 Spring MVC 等高层框架更省事；Netty 适合长连接、自定义协议和高吞吐场景。
