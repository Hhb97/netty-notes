<div class="hero">
<div class="eyebrow">Netty Notes · For Senior Java Engineers</div>
<h1>Netty，把网络编程变成工程问题</h1>
<p>不堆 API，先回答三个归属：**这段代码在哪个线程、这个 ByteBuf 谁释放、这个异常被谁看到**。从 NIO 底座、Reactor 与 ByteBuf 出发，走到 HTTP / WebSocket / HTTP2、Native 传输、背压、限流防护、可观测，再到 IM、反向代理与源码调用链。</p>
<div class="hero-actions">
<a class="btn btn-primary" href="#/overview/roadmap">从学习路线开始</a>
<a class="btn btn-ghost" href="#/core/reactor">直接看 Reactor 线程模型</a>
</div>
</div>

<div id="reviewBox"></div>
<div id="home-stats"></div>

## 学习地图

四组主题、八个分类、42 篇。侧边栏顺序就是推荐阅读顺序，图中方块可点击跳转。

<figure class="fig">
<svg viewBox="0 0 760 250" class="dg" role="img" aria-label="Netty 学习地图：核心机制、编解码与传输、性能与稳定、实战与源码">
<a href="#/core/reactor"><rect class="b1" x="20" y="50" width="165" height="48" rx="9"/><text class="ts" x="102" y="74" text-anchor="middle" dominant-baseline="middle">① 核心机制</text></a>
<a href="#/codec/overview"><rect class="b2" x="205" y="50" width="165" height="48" rx="9"/><text class="ts" x="287" y="74" text-anchor="middle" dominant-baseline="middle">② 编解码与协议</text></a>
<a href="#/perf/zero-copy"><rect class="b3" x="390" y="50" width="165" height="48" rx="9"/><text class="ts" x="472" y="74" text-anchor="middle" dominant-baseline="middle">③ 性能与内存</text></a>
<a href="#/advanced/protocol"><rect class="b5" x="575" y="50" width="165" height="48" rx="9"/><text class="ts" x="657" y="74" text-anchor="middle" dominant-baseline="middle">④ 实战与源码</text></a>
<line class="l" x1="185" y1="74" x2="205" y2="74" marker-end="url(#arr)"/>
<line class="l" x1="370" y1="74" x2="390" y2="74" marker-end="url(#arr)"/>
<line class="l" x1="555" y1="74" x2="575" y2="74" marker-end="url(#arr)"/>
<text class="ts" x="380" y="26" text-anchor="middle">线程归属 · 内存归属 · 异常归属，是三条主线</text>
<rect class="bg" x="20" y="130" width="720" height="62" rx="10"/>
<text class="th" x="380" y="152" text-anchor="middle" dominant-baseline="middle">横切能力：Reactor · 引用计数 · 帧设计 · 背压 · 优雅关闭</text>
<text class="ts" x="380" y="176" text-anchor="middle" dominant-baseline="middle">它们不属于某一章，而是每次设计都要回答的问题</text>
<text class="ts" x="380" y="220" text-anchor="middle">面向资深 Java 工程师：默认你熟悉 NIO、并发、JVM 内存与线上排障</text>
</svg>
<figcaption>图 1：四组主题，核心机制是底座，稳定性与源码是长期维护的关键</figcaption>
</figure>

## 学习路线

| 你想解决什么 | 怎么读 |
| --- | --- |
| **NIO 基础薄弱** | [从 BIO 到 NIO](#/overview/nio-basics) → [Reactor 与 EventLoopGroup](#/core/reactor) → [NioEventLoop 内部](#/core/eventloop) |
| **线程模型不清** | [Reactor 与 EventLoopGroup](#/core/reactor) → [Future/Promise](#/core/future-promise) → [业务线程池隔离](#/perf/threading) |
| **内存与泄漏** | [ByteBuf 深入](#/core/bytebuf) → [内存池与泄漏检测](#/perf/memory) → [FastThreadLocal 与 Recycler](#/core/utilities) |
| **协议与粘包** | [编解码体系](#/codec/overview) → [长度字段实战](#/codec/framing) → [序列化兼容](#/codec/serialization) |
| **做 HTTP / 推送** | [HTTP 编解码](#/codec/http) → [WebSocket](#/codec/websocket) → [HTTP/2](#/codec/http2) |
| **性能上不去** | [Native 传输](#/transport/native) → [背压](#/perf/backpressure) → [瓶颈定位](#/perf/benchmark) → [TCP 参数](#/transport/tcp-tuning) |
| **线上不稳定** | [限流与过载保护](#/reliability/traffic) → [安全防护](#/reliability/defense) → [指标与可观测](#/reliability/metrics) → [故障定位](#/reliability/troubleshoot) |
| **要落地项目** | [自定义协议](#/advanced/protocol) → [网关](#/practice/gateway) → [IM 推送](#/practice/im) → [反向代理](#/practice/proxy) |
| **准备面试** | [源码阅读路线](#/advanced/source) → [主流框架里的 Netty](#/advanced/ecosystem) → [面试高频题](#/advanced/interview) |

> [!TIP] 先问归属，再看 API
> 任何 Netty 问题先问：运行在哪个线程？ByteBuf 谁释放？异常被谁看到？答案通常就在这三个问题里。

<div id="home-cats"></div>

## 阅读约定

- **核心要点**：先看结论与边界条件，再看机制。
- **原理图**：点击可放大，明暗主题下都清晰。
- **代码片断**：用于说明调用链与参数，API 名称以所用 Netty 版本为准。
- **每篇都有「例子」与「深化」**：例子带具体数字、可照着做，深化讲本页的边界与工程取舍。
- **自测题**：默认折叠；可标记掌握程度，按 1/3/7/14/30 天回到首页复习。
- 快捷键：<kbd>Ctrl</kbd> + <kbd>K</kbd> 或 <kbd>/</kbd> 打开全文搜索。
