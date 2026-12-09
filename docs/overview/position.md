---
level: 基础
tags: [Netty 定位, BIO, NIO, Reactor, 选型, EventLoop 阻塞]
summary: Netty 补上了 JDK NIO 与业务之间缺失的那一层、它明确不负责哪些事、一次阻塞调用会被放大多少倍，以及什么时候不该用 Netty。
---

# Netty 在 Java 网络栈中的位置

> [!ABSTRACT] 一句话版本
> - Netty 不替代 Java 网络编程，它补的是 **JDK NIO 与业务逻辑之间**那一层：事件分发、内存管理、协议编解码。
> - 它**不负责**业务线程隔离、限流熔断、服务发现——这些是应用层的事，别指望框架自带。
> - **在 EventLoop 里做一次阻塞调用，影响的是这条线程上的所有连接**，放大倍数就是连接数。
> - 简单 HTTP CRUD 用 Spring MVC 更省事；长连接、自定义协议、高吞吐低延迟才是 Netty 的场景。

> [!NOTE] 分工
> 本页讲**定位与选型**。
> 学习顺序与版本选择见 [学习路线与版本选型](#/overview/roadmap)；JDK NIO 本身的 Selector、Buffer 机制见 [从 BIO 到 NIO](#/overview/nio-basics)。

## 一、从一次请求看分层

一次 TCP 请求要穿过这几层：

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

| 模型 | 连接与线程 | 问题 |
| --- | --- | --- |
| BIO | 一连接一线程 | 1 万连接就是 1 万线程，内存和切换成本都撑不住 |
| 手写 NIO | 一 Selector 管多连接 | 事件循环、半包、内存释放、空轮询全要自己写 |
| **Netty** | Reactor 多线程 + Pipeline | 把上面那些收进一个经过大规模验证的实现 |

抽象的价值不在省代码量，而在**把易错的底层细节收拢到一处**。手写 NIO 的 demo 几十行就能跑通，但生产环境要处理的是：半包粘包、Selector 空轮询导致 CPU 100%、连接半关闭、写缓冲水位、堆外内存释放、跨线程安全、TLS 升级——每一条都有坑，而且都是踩过才知道。

## 二、Netty 明确不做的事

| 不属于 Netty | 该由谁负责 |
| --- | --- |
| 业务线程池与隔离 | 应用自己配置，见 [业务线程池隔离](#/perf/threading) |
| 限流、熔断、降级 | Sentinel / Resilience4j / 自研 |
| 服务发现与负载均衡 | 注册中心 / 网关 |
| 业务状态机、重连策略 | 应用代码 |
| 序列化格式选择 | 应用决定，见 [协议版本与兼容性](#/codec/serialization) |

最容易误解的是第一行——**很多人以为用了 Netty 就"自带高并发"**，然后把数据库查询写进 Handler，结果比用 Tomcat 还慢。

> [!NOTE] 不要把 Pipeline 当业务框架
> Handler 适合做协议解析和**无阻塞**的数据转换。它不是用来组织业务流程的——那是业务代码该做的事，而且必须在别的线程上做。

## 三、一次阻塞调用会被放大多少

<figure class="fig">
<svg viewBox="0 0 760 230" class="dg" role="img" aria-label="图 2：一个 Handler 里的阻塞调用会影响整条 EventLoop 上的所有连接">
<rect class="b2" x="40" y="60" width="200" height="50" rx="9"/>
<text class="tb" x="140" y="79" text-anchor="middle" dominant-baseline="middle">1 个 Handler</text>
<text class="ts" x="140" y="99" text-anchor="middle" dominant-baseline="middle">DB 查询 20ms</text>
<line class="la" x1="240" y1="85" x2="300" y2="85" marker-end="url(#arr-a)"/>
<rect class="b3" x="300" y="60" width="200" height="50" rx="9"/>
<text class="tb" x="400" y="79" text-anchor="middle" dominant-baseline="middle">1 条 EventLoop</text>
<text class="ts" x="400" y="99" text-anchor="middle" dominant-baseline="middle">被占住 20ms</text>
<line class="la" x1="500" y1="85" x2="560" y2="85" marker-end="url(#arr-a)"/>
<rect class="b4" x="560" y="60" width="160" height="50" rx="9"/>
<text class="tb" x="640" y="79" text-anchor="middle" dominant-baseline="middle">2000 条连接</text>
<text class="ts" x="640" y="99" text-anchor="middle" dominant-baseline="middle">全部延迟</text>
<text class="ts" x="380" y="146" text-anchor="middle">每秒 100 次这样的调用 = 每秒 2 秒的阻塞 → 队列无限增长</text>
<rect class="bg" x="40" y="168" width="680" height="46" rx="9"/>
<text class="ts" x="380" y="186" text-anchor="middle" dominant-baseline="middle">这是 Netty 最常见的线上事故，和 Netty 本身没关系</text>
<text class="ts" x="380" y="206" text-anchor="middle" dominant-baseline="middle">修复：耗时操作提交业务线程池，Handler 只做非阻塞转换</text>
</svg>
<figcaption>图 2：放大倍数就是这条 EventLoop 上的连接数</figcaption>
</figure>

算一下就知道有多严重：8 核机器默认 16 条 Worker 线程，2 万连接平摊下来每条线程约 1250 个连接。某个 Handler 里做了一次 20 ms 的数据库查询，这 20 ms 内**这 1250 个连接的所有事件都在排队**。

如果这样的调用每秒发生 100 次，那就是**每秒产生 2 秒的阻塞**——队列只会越积越长，延迟从毫秒级直接滑向秒级，最后超时雪崩。

修复方式见 [业务线程池隔离](#/perf/threading)，核心就一条：**Handler 里不做任何可能阻塞的事**。

## 四、什么时候不该用 Netty

| 场景 | 建议 |
| --- | --- |
| 普通 HTTP CRUD 服务 | Spring MVC / Spring Boot，开发效率高得多 |
| 请求量不大的内部接口 | 任何成熟的 Web 框架都够 |
| 团队没人懂线程模型 | 先补基础，否则比不用更危险 |
| **长连接、推送、IM** | **Netty** |
| **自定义二进制协议** | **Netty** |
| **代理、网关、RPC 框架底座** | **Netty** |

判断标准不是"性能要求高"——Spring Boot 扛几千 QPS 毫无压力。真正的分界是：

- **要不要维持大量长连接**？这是 Netty 最核心的优势；
- **协议是不是自定义的**？HTTP 的话成熟框架更省事；
- **需不需要精细控制内存和线程**？需要才值得付出复杂度。

第三行值得单独说：Netty 把底层细节暴露给了你，这意味着**用错的代价也更大**。一个不理解线程模型的团队用 Netty，写出来的东西往往比用 Spring MVC 还慢还不稳。

## 例子：同一个需求的两种选择

```text
需求：一个接收设备上报数据的服务，10 万台设备，每台每 30 秒上报一次

方案 A：HTTP + Spring Boot
  QPS = 100000 / 30 ≈ 3300，Spring Boot 完全扛得住
  但每次上报都要建连接（或维持 HTTP 长连接池），开销在连接而非数据

方案 B：自定义二进制协议 + Netty 长连接
  10 万条常驻连接，每条每 30 秒一帧
  连接内存 ≈ 10万 × 5KB = 500 MB，可控
  帧大小 20 字节 vs HTTP 头部几百字节，带宽省一个数量级
```

**如果设备侧还要接收下行指令，方案 B 几乎是唯一选择**——HTTP 做服务端主动推送要么轮询要么 SSE，都不如长连接直接。

反过来，如果只是上行数据、设备数只有几千台，方案 A 的开发和运维成本低得多。

## 深化：别把 Netty 当"性能银弹"

Netty 能解决的是**IO 模型层面**的效率问题：少开线程、少拷贝内存、少做系统调用。它解决不了的是：

- **业务逻辑慢**。一次查询 200 ms，换什么网络框架都是 200 ms；
- **下游服务扛不住**。网关转发再快，后端处理不过来照样超时；
- **架构问题**。串行调用五个服务，网络层优化省下的几毫秒无关紧要。

所以引入 Netty 之前，先确认瓶颈**真的在网络层**。实际工作中，大部分"性能问题"的根因在数据库、在锁竞争、在不合理的调用链路上——这些地方的收益比优化 IO 大得多。

一个实用的判断方法：**看 CPU 在哪**。如果进程大部分时间在等（CPU 低、延迟高），瓶颈在下游或锁；如果 CPU 高且主要在系统态，才轮到网络层优化。

> [!TIP] 先用框架，撞到墙再下沉
> 除非一开始就确定要长连接或自定义协议，否则用成熟框架起步、确认撞到了 IO 层的墙再换 Netty，是风险更低的路径。

## 常见坑

1. **把 Netty 当 HTTP 框架替代 Spring**
   现象：开发效率大幅下降，还要自己处理路由、参数绑定、异常映射。
   原因：用错了场景。
   修复：普通 HTTP 服务用 Spring MVC。

2. **在 EventLoop 里做阻塞调用**
   现象：QPS 不高但 p99 几百毫秒，同批连接一起变慢。
   原因：一条线程服务上千个连接。
   修复：提交业务线程池。

3. **以为 Netty 自带限流熔断**
   现象：流量突增直接打穿。
   原因：这些不在 Netty 的职责范围。
   修复：自己接限流组件，见 [流量控制](#/reliability/traffic)。

4. **所有 Handler 共用一个业务线程池**
   现象：一类慢请求把所有业务都拖住。
   原因：没有按业务隔离。
   修复：关键链路单独配池。

5. **忽略直接内存导致的 RSS 增长**
   现象：容器被 OOMKilled 但堆看起来很空。
   原因：Netty 默认用堆外内存。
   修复：见 [内存池、泄漏检测与直接内存](#/perf/memory)。

## 自测题

> [!QUESTION] JDK NIO 提供了什么，Netty 补了什么？
> JDK 提供 Selector / Channel / Buffer 这些原语；Netty 补上 EventLoop 线程模型、Pipeline 责任链、ByteBuf 内存管理与编解码框架，以及半包、空轮询、水位线这些生产必需的处理。

> [!QUESTION] Netty 明确不负责哪些事？
> 业务线程池与隔离、限流熔断降级、服务发现与负载均衡、业务状态机与重连策略、序列化格式选择。这些都是应用层的职责。

> [!QUESTION] 在 EventLoop 里做一次 20 ms 的阻塞调用，影响范围有多大？
> 影响这条 EventLoop 上的所有连接。2 万连接 16 条线程时每条约 1250 个连接，这 20 ms 内它们的事件全在排队。每秒 100 次这样的调用就是每秒 2 秒的阻塞，队列会无限增长。

> [!QUESTION] 什么时候不该用 Netty？
> 普通 HTTP CRUD、请求量不大的内部接口用成熟 Web 框架更省事；团队不熟悉线程模型时用 Netty 反而更危险。分界在于是否需要大量长连接、是否自定义协议、是否需要精细控制内存与线程。

> [!QUESTION] 为什么说 Netty 不是"性能银弹"？
> 它优化的是 IO 模型层面——少开线程、少拷贝、少系统调用。业务逻辑慢、下游扛不住、调用链路不合理这些问题它一个都解决不了。引入前先确认瓶颈真的在网络层：CPU 低而延迟高说明在等下游或锁，不在网络。
