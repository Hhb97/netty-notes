---
level: 深入
tags: [gRPC, Dubbo, Reactor Netty, WebFlux, 依赖冲突, 生态]
summary: 主流框架如何使用 Netty：gRPC-Java、Dubbo、Reactor Netty / WebFlux 的线程与背压模型，版本冲突与 shaded 包的坑，以及在框架内部调优 Netty 的入口。
---

# 主流框架里的 Netty：gRPC、Dubbo 与 Reactor Netty

> [!ABSTRACT] 一句话版本
> - 框架在 Netty 之上加了三样东西：**协议语义**（HTTP/2、Dubbo 协议）、**编程模型**（Stub、Reactive Streams）、**线程分派**（业务代码跑在哪）。调优和排障都要先分清问题在哪一层。
> - gRPC 默认把回调派发到业务 executor，Dubbo 用 dispatcher + 业务线程池，Reactor Netty 默认**留在 EventLoop 上**——三者对「能不能阻塞」的答案完全不同。
> - 一个进程里常常同时有好几份 Netty（直接依赖 + shaded），版本冲突和资源叠加（EventLoop 线程、直接内存池）是线上最常见的生态问题。

## 一、谁在用 Netty，用在哪一层

| 项目 | Netty 的角色 | 入口类 / 模块 | 备注 |
| --- | --- | --- | --- |
| gRPC-Java | HTTP/2 传输 | `io.grpc.netty.NettyServerBuilder`、`NettyChannelBuilder` | `grpc-netty`（用你的 Netty）与 `grpc-netty-shaded`（自带重定位的 Netty） |
| Apache Dubbo | 默认 TCP 传输 | `dubbo-remoting-netty4` 中的 `NettyServer`、`NettyClient` | Dubbo 3 的 Triple 协议基于 HTTP/2，同样跑在 Netty 上 |
| Reactor Netty | 反应式 TCP / HTTP 客户端与服务端 | `reactor.netty.http.server.HttpServer`、`reactor.netty.http.client.HttpClient` | Spring WebFlux 的默认运行时，Spring Cloud Gateway 也基于它 |
| Elasticsearch | 节点间传输与 HTTP 接口 | `transport-netty4` 模块 | — |
| Cassandra | CQL native protocol 服务端；Java 驱动 | — | 驱动和服务端都基于 Netty |
| Lettuce / Redisson | Redis 客户端 | — | 都基于 Netty |
| Vert.x | 整个运行时的 IO 层 | — | 基于 Netty 的事件循环 |
| Apache Kafka | **不使用 Netty** | `org.apache.kafka.common.network.Selector` | 自研的基于 JDK NIO 的网络层，常被误以为用了 Netty |

<figure class="fig">
<svg viewBox="0 0 760 325" class="dg" role="img" aria-label="图 1：框架、Netty、传输实现与操作系统的分层关系">
<text class="ts" x="380" y="22" text-anchor="middle">框架决定协议与线程分派，Netty 决定 IO 与内存，内核决定连接与缓冲</text>
<rect class="b" x="20" y="40" width="100" height="46" rx="9"/>
<rect class="b" x="20" y="110" width="100" height="46" rx="9"/>
<rect class="b" x="20" y="180" width="100" height="46" rx="9"/>
<rect class="b" x="20" y="250" width="100" height="34" rx="9"/>
<text class="tb" x="70" y="63" text-anchor="middle" dominant-baseline="middle">框架层</text>
<text class="tb" x="70" y="133" text-anchor="middle" dominant-baseline="middle">Netty 层</text>
<text class="tb" x="70" y="203" text-anchor="middle" dominant-baseline="middle">传输实现</text>
<text class="tb" x="70" y="267" text-anchor="middle" dominant-baseline="middle">操作系统</text>
<rect class="b1" x="135" y="40" width="140" height="46" rx="9"/>
<rect class="b1" x="285" y="40" width="140" height="46" rx="9"/>
<rect class="b1" x="435" y="40" width="140" height="46" rx="9"/>
<rect class="b1" x="585" y="40" width="140" height="46" rx="9"/>
<text class="tb" x="205" y="56" text-anchor="middle" dominant-baseline="middle">gRPC-Java</text>
<text class="ts" x="205" y="74" text-anchor="middle" dominant-baseline="middle">grpc-netty(-shaded)</text>
<text class="tb" x="355" y="56" text-anchor="middle" dominant-baseline="middle">Dubbo</text>
<text class="ts" x="355" y="74" text-anchor="middle" dominant-baseline="middle">remoting-netty4</text>
<text class="tb" x="505" y="56" text-anchor="middle" dominant-baseline="middle">Reactor Netty</text>
<text class="ts" x="505" y="74" text-anchor="middle" dominant-baseline="middle">WebFlux · Gateway</text>
<text class="tb" x="655" y="56" text-anchor="middle" dominant-baseline="middle">Elasticsearch 等</text>
<text class="ts" x="655" y="74" text-anchor="middle" dominant-baseline="middle">transport-netty4</text>
<rect class="b2" x="135" y="110" width="140" height="46" rx="9"/>
<rect class="b2" x="285" y="110" width="140" height="46" rx="9"/>
<rect class="b2" x="435" y="110" width="140" height="46" rx="9"/>
<rect class="b2" x="585" y="110" width="140" height="46" rx="9"/>
<text class="tb" x="205" y="126" text-anchor="middle" dominant-baseline="middle">EventLoopGroup</text>
<text class="ts" x="205" y="144" text-anchor="middle" dominant-baseline="middle">线程模型</text>
<text class="tb" x="355" y="126" text-anchor="middle" dominant-baseline="middle">ChannelPipeline</text>
<text class="ts" x="355" y="144" text-anchor="middle" dominant-baseline="middle">处理链</text>
<text class="tb" x="505" y="126" text-anchor="middle" dominant-baseline="middle">ByteBufAllocator</text>
<text class="ts" x="505" y="144" text-anchor="middle" dominant-baseline="middle">池化内存</text>
<text class="tb" x="655" y="126" text-anchor="middle" dominant-baseline="middle">HTTP/2 · HTTP</text>
<text class="ts" x="655" y="144" text-anchor="middle" dominant-baseline="middle">协议编解码</text>
<rect class="b3" x="135" y="180" width="140" height="46" rx="9"/>
<rect class="b3" x="285" y="180" width="140" height="46" rx="9"/>
<rect class="b3" x="435" y="180" width="140" height="46" rx="9"/>
<rect class="b3" x="585" y="180" width="140" height="46" rx="9"/>
<text class="tb" x="205" y="196" text-anchor="middle" dominant-baseline="middle">JDK NIO</text>
<text class="ts" x="205" y="214" text-anchor="middle" dominant-baseline="middle">跨平台 · Selector</text>
<text class="tb" x="355" y="196" text-anchor="middle" dominant-baseline="middle">Epoll</text>
<text class="ts" x="355" y="214" text-anchor="middle" dominant-baseline="middle">Linux · 边缘触发</text>
<text class="tb" x="505" y="196" text-anchor="middle" dominant-baseline="middle">KQueue</text>
<text class="ts" x="505" y="214" text-anchor="middle" dominant-baseline="middle">macOS / BSD</text>
<text class="tb" x="655" y="196" text-anchor="middle" dominant-baseline="middle">io_uring</text>
<text class="ts" x="655" y="214" text-anchor="middle" dominant-baseline="middle">较新内核</text>
<rect class="b5" x="135" y="250" width="590" height="34" rx="9"/>
<text class="ts" x="430" y="267" text-anchor="middle" dominant-baseline="middle">socket · epoll / kqueue / io_uring · TCP 协议栈 · 收发缓冲区</text>
<line class="l" x1="205" y1="86" x2="205" y2="110" marker-end="url(#arr)"/>
<line class="l" x1="355" y1="86" x2="355" y2="110" marker-end="url(#arr)"/>
<line class="l" x1="505" y1="86" x2="505" y2="110" marker-end="url(#arr)"/>
<line class="l" x1="655" y1="86" x2="655" y2="110" marker-end="url(#arr)"/>
<line class="l" x1="205" y1="156" x2="205" y2="180" marker-end="url(#arr)"/>
<line class="l" x1="355" y1="156" x2="355" y2="180" marker-end="url(#arr)"/>
<line class="l" x1="505" y1="156" x2="505" y2="180" marker-end="url(#arr)"/>
<line class="l" x1="655" y1="156" x2="655" y2="180" marker-end="url(#arr)"/>
<line class="l" x1="205" y1="226" x2="205" y2="250" marker-end="url(#arr)"/>
<line class="l" x1="355" y1="226" x2="355" y2="250" marker-end="url(#arr)"/>
<line class="l" x1="505" y1="226" x2="505" y2="250" marker-end="url(#arr)"/>
<line class="l" x1="655" y1="226" x2="655" y2="250" marker-end="url(#arr)"/>
<rect class="bg" x="20" y="294" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="306" text-anchor="middle" dominant-baseline="middle">排障先定层：协议错误看框架层，线程阻塞和内存看 Netty 层，连接与缓冲看内核</text>
</svg>
<figcaption>图 1：框架 → Netty → 传输实现 → 内核的分层，每一层都有自己的调优入口</figcaption>
</figure>

## 二、gRPC-Java：HTTP/2 之上的 RPC

gRPC-Java 的 Netty 传输把每个 RPC 映射为一条 HTTP/2 stream。服务端 pipeline 的核心是 gRPC 自己的 `NettyServerHandler`，它基于 Netty 的 `Http2ConnectionHandler` 处理帧与流控，再把消息交给 gRPC 的 `ServerCall` 层。线程归属分两段：

- **EventLoop**：HTTP/2 帧编解码、流控窗口、PING / GOAWAY；
- **executor**：`ServerCall.Listener` 的回调（即你的 service 方法）。默认是一个共享的缓存线程池；调用 `directExecutor()` 后回调直接跑在 EventLoop 上，延迟最低，但服务方法里任何阻塞都会卡住同一 EventLoop 上的所有连接。

```java
EventLoopGroup boss = new EpollEventLoopGroup(1);
EventLoopGroup worker = new EpollEventLoopGroup(8);
Server server = NettyServerBuilder.forPort(9090)
    .bossEventLoopGroup(boss)
    .workerEventLoopGroup(worker)
    .channelType(EpollServerSocketChannel.class)  // 必须与 EventLoopGroup 类型匹配
    .executor(bizPool)                            // 业务线程池，有界并带拒绝策略
    .flowControlWindow(1 << 20)                   // 每个 stream 的初始流控窗口 1 MiB
    .maxInboundMessageSize(8 << 20)               // 默认 4 MiB，大消息需显式放开
    .keepAliveTime(60, TimeUnit.SECONDS)
    .permitKeepAliveTime(30, TimeUnit.SECONDS)    // 客户端 ping 太频繁会被 GOAWAY
    .addService(new OrderServiceImpl())
    .build().start();
// 自己创建的 EventLoopGroup 需要在 server.shutdown() 之后自己 shutdownGracefully()
```

**shaded 版本**：`grpc-netty-shaded` 把 Netty、`netty-tcnative-boringssl-static` 和 native 库重定位到 `io.grpc.netty.shaded.io.netty` 包下，同时 gRPC 自己的 Netty 适配类也被移到 `io.grpc.netty.shaded.io.grpc.netty`。好处是不和应用里的 Netty 冲突；代价是：上面这段代码里的 `EpollEventLoopGroup` 必须用 shaded 包里的那个，混用会直接编译失败或类型不匹配；进程里会多一整套 Netty（独立的 EventLoop 线程与独立的 `PooledByteBufAllocator`）。用非 shaded 的 `grpc-netty` 时，Netty 版本必须和 gRPC 测试过的版本对齐，gRPC 仓库的 `SECURITY.md` 列出了各版本对应的 Netty 与 tcnative 版本。

HTTP/2 层面的细节（stream、流控窗口、GOAWAY）见 [HTTP/2：多路复用、流控与 Netty 实现](#/codec/http2)。

## 三、Dubbo：自定义协议 + 线程分派

Dubbo 默认的 `dubbo` 协议是一个典型的定长头协议：16 字节头 = 魔数 `0xdabb`（2 字节）+ 标志位（1）+ 状态（1）+ 请求 ID（8）+ 数据长度（4），后面跟序列化后的 body。在 Netty 4 传输里，Dubbo 用 `NettyCodecAdapter` 把自己的 Codec 适配成 Netty 的编解码 handler，`NettyServerHandler` 把事件转给 Dubbo 的 `ChannelHandler` 链；请求-响应的关联通过请求 ID 和一个等待表（`DefaultFuture`）完成——和 [RPC 框架骨架：请求、路由与超时](#/practice/rpc) 里的设计如出一辙。

Dubbo 的线程模型由两个参数决定（具体默认值以所用版本为准）：

| 参数 | 含义 | 常见取值 |
| --- | --- | --- |
| `iothreads` | Netty worker 线程数 | 默认约为 CPU 核数 + 1，并有上限 |
| `dispatcher` | 哪些事件派发到业务线程池 | `all`（默认，请求、响应、连接事件都派发）、`direct`（全在 IO 线程）、`message`（只派发请求响应）、`execution`、`connection` |
| `threadpool` / `threads` | 业务线程池类型与大小 | `fixed`，默认 200 个线程 |

线上最典型的日志是 `Thread pool is EXHAUSTED!`：业务线程池满了，新请求被拒绝。它说明的是**业务处理慢**（下游慢、锁竞争），而不是 Netty 的问题；盲目把 `threads` 从 200 调到 2000 只会把问题推给下游。Dubbo 3 的 Triple 协议基于 HTTP/2、兼容 gRPC，传输仍然是 Netty。

## 四、Reactor Netty 与 Spring WebFlux

Reactor Netty 把 Netty 的 Channel 包装成 Reactive Streams 的 `Publisher`：入站数据是 `Flux<ByteBuf>`，出站是 `send(Publisher)`。最大的区别是**默认不切线程**：你的 WebFlux handler 就跑在 `reactor-http-nio-N`（使用 Epoll 时是 `reactor-http-epoll-N`）这个 EventLoop 线程上。

<figure class="fig">
<svg viewBox="0 0 760 300" class="dg" role="img" aria-label="图 2：一次 WebFlux 请求在 Reactor Netty 中的路径，以及背压如何映射到 autoRead 与 isWritable">
<text class="ts" x="380" y="22" text-anchor="middle">一次 WebFlux 请求：默认全程在同一个 EventLoop 线程上，除非显式切换</text>
<rect class="b1" x="36" y="50" width="120" height="60" rx="9"/>
<rect class="b2" x="178" y="50" width="120" height="60" rx="9"/>
<rect class="b3" x="320" y="50" width="120" height="60" rx="9"/>
<rect class="b3" x="462" y="50" width="120" height="60" rx="9"/>
<rect class="b5" x="604" y="50" width="120" height="60" rx="9"/>
<text class="tb" x="96" y="70" text-anchor="middle" dominant-baseline="middle">EventLoop</text>
<text class="ts" x="96" y="90" text-anchor="middle" dominant-baseline="middle">reactor-http-nio-1</text>
<text class="ts" x="238" y="70" text-anchor="middle" dominant-baseline="middle">ChannelOperations</text>
<text class="ts" x="238" y="90" text-anchor="middle" dominant-baseline="middle">请求 ↔ Publisher</text>
<text class="ts" x="380" y="70" text-anchor="middle" dominant-baseline="middle">ReactorHttp</text>
<text class="ts" x="380" y="90" text-anchor="middle" dominant-baseline="middle">HandlerAdapter</text>
<text class="ts" x="522" y="70" text-anchor="middle" dominant-baseline="middle">DispatcherHandler</text>
<text class="ts" x="522" y="90" text-anchor="middle" dominant-baseline="middle">WebFlux 路由分派</text>
<text class="ts" x="664" y="70" text-anchor="middle" dominant-baseline="middle">@Controller</text>
<text class="ts" x="664" y="90" text-anchor="middle" dominant-baseline="middle">返回 Mono / Flux</text>
<line class="l" x1="156" y1="80" x2="178" y2="80" marker-end="url(#arr)"/>
<line class="l" x1="298" y1="80" x2="320" y2="80" marker-end="url(#arr)"/>
<line class="l" x1="440" y1="80" x2="462" y2="80" marker-end="url(#arr)"/>
<line class="l" x1="582" y1="80" x2="604" y2="80" marker-end="url(#arr)"/>
<line class="la" x1="664" y1="110" x2="664" y2="165" marker-end="url(#arr-a)"/>
<rect class="b5" x="604" y="165" width="120" height="60" rx="9"/>
<rect class="b3" x="462" y="165" width="120" height="60" rx="9"/>
<rect class="b2" x="320" y="165" width="120" height="60" rx="9"/>
<rect class="b2" x="178" y="165" width="120" height="60" rx="9"/>
<rect class="b1" x="36" y="165" width="120" height="60" rx="9"/>
<text class="ts" x="664" y="185" text-anchor="middle" dominant-baseline="middle">Flux&lt;DataBuffer&gt;</text>
<text class="ts" x="664" y="205" text-anchor="middle" dominant-baseline="middle">响应体流</text>
<text class="ts" x="522" y="185" text-anchor="middle" dominant-baseline="middle">send(Publisher)</text>
<text class="ts" x="522" y="205" text-anchor="middle" dominant-baseline="middle">按 request(n) 拉取</text>
<text class="ts" x="380" y="185" text-anchor="middle" dominant-baseline="middle">writeAndFlush</text>
<text class="ts" x="380" y="205" text-anchor="middle" dominant-baseline="middle">受 isWritable 约束</text>
<text class="ts" x="238" y="185" text-anchor="middle" dominant-baseline="middle">ChannelOutbound</text>
<text class="ts" x="238" y="205" text-anchor="middle" dominant-baseline="middle">Buffer · 水位线</text>
<text class="ts" x="96" y="185" text-anchor="middle" dominant-baseline="middle">socket</text>
<text class="ts" x="96" y="205" text-anchor="middle" dominant-baseline="middle">内核发送缓冲</text>
<line class="l" x1="604" y1="195" x2="582" y2="195" marker-end="url(#arr)"/>
<line class="l" x1="462" y1="195" x2="440" y2="195" marker-end="url(#arr)"/>
<line class="l" x1="320" y1="195" x2="298" y2="195" marker-end="url(#arr)"/>
<line class="l" x1="178" y1="195" x2="156" y2="195" marker-end="url(#arr)"/>
<rect class="bg" x="20" y="242" width="720" height="48" rx="7"/>
<text class="ts" x="380" y="257" text-anchor="middle" dominant-baseline="middle">入站：下游没有 request 时 FluxReceive 关闭 autoRead，有需求再打开</text>
<text class="ts" x="380" y="277" text-anchor="middle" dominant-baseline="middle">出站：Channel 不可写时暂停向 Publisher 要数据，恢复可写后继续</text>
</svg>
<figcaption>图 2：WebFlux 请求在 Reactor Netty 中的路径，Reactive Streams 的 request(n) 被映射为 autoRead 与 isWritable</figcaption>
</figure>

**背压映射**是 Reactor Netty 最值得学的设计：Reactive Streams 的 `request(n)` 被翻译成 Netty 的读写控制。入站侧，`FluxReceive` 在订阅者没有需求时关闭 Channel 的 autoRead，需求恢复后再打开；出站侧，发送 `Publisher` 时按 Channel 的可写性决定是否继续向上游要数据（具体实现在 `ChannelOperations`、`FluxReceive`、`MonoSendMany` 等类中，以所用版本源码为准）。这正是 [写缓冲、水位线与背压](#/perf/backpressure) 里手写的那套逻辑，被标准化成了 Reactive Streams 协议。

**常用配置**：

```java
LoopResources loops = LoopResources.create("http", 1, 8, true); // 前缀、select 线程、worker 线程、daemon
ConnectionProvider pool = ConnectionProvider.builder("downstream")
    .maxConnections(200)                       // 默认 2 × max(CPU, 8)
    .pendingAcquireMaxCount(1000)
    .pendingAcquireTimeout(Duration.ofSeconds(2))  // 默认 45s，太长
    .maxIdleTime(Duration.ofSeconds(20))       // 短于下游 keep-alive 超时
    .evictInBackground(Duration.ofSeconds(30))
    .build();
HttpClient client = HttpClient.create(pool)
    .runOn(loops)
    .option(ChannelOption.CONNECT_TIMEOUT_MILLIS, 1000)
    .responseTimeout(Duration.ofSeconds(3));
WebClient webClient = WebClient.builder()
    .clientConnector(new ReactorClientHttpConnector(client)).build();
```

服务端在 Spring Boot 里通过 `NettyServerCustomizer` 拿到 `HttpServer` 做同样的定制；worker 线程数也可以用系统属性 `reactor.netty.ioWorkerCount` 调整（默认 `max(CPU, 4)`）。

> [!CAUTION] 在 reactor-http 线程上阻塞
> 在 WebFlux handler 里调用 JDBC、`Thread.sleep` 或 `Mono.block()`，阻塞的是 EventLoop——同一线程上的几千个连接一起卡住。`block()` 会直接抛 `IllegalStateException: block()/blockFirst()/blockLast() are blocking, which is not supported in thread reactor-http-nio-2`；而 JDBC 不会报错，只会让 p99 悄悄变成秒级。阻塞调用用 `subscribeOn(Schedulers.boundedElastic())` 或 `publishOn(...)` 移出 EventLoop，参见 [业务线程池隔离：别阻塞 EventLoop](#/perf/threading)。

## 五、版本冲突：一个进程里的多份 Netty

Netty 由十几个模块组成（`netty-buffer`、`netty-codec-http2`、`netty-transport-native-epoll` 等），**所有模块必须同一版本**。Maven 的依赖调解是「最近者优先」，Gradle 是「最高版本优先」，两者都可能拼出一个混合版本的 classpath：

| 现象 | 典型原因 |
| --- | --- |
| `NoSuchMethodError` / `NoClassDefFoundError: io/netty/...` | 模块版本不一致，例如 `netty-codec-http2` 比 `netty-codec-http` 新 |
| `Epoll.isAvailable()` 为 false | native 包缺 classifier（`linux-x86_64` / `linux-aarch_64`）或与 Java 部分版本不一致；用 `Epoll.unavailabilityCause()` 打印原因 |
| TLS 握手异常、找不到 OpenSSL | `netty-tcnative` 版本与 Netty 不匹配，回退到 JDK SSL |
| 直接内存翻倍、线程数暴涨 | shaded 与非 shaded 两份 Netty 各自初始化 EventLoop 和内存池 |

治理手段：

```xml
<dependencyManagement>
  <dependencies>
    <dependency>
      <groupId>io.netty</groupId>
      <artifactId>netty-bom</artifactId>
      <version>${netty.version}</version>   <!-- Spring Boot 项目直接覆盖 netty.version 属性 -->
      <type>pom</type>
      <scope>import</scope>
    </dependency>
  </dependencies>
</dependencyManagement>
```

排查命令：`mvn dependency:tree -Dincludes=io.netty`、`gradle dependencyInsight --dependency netty-handler`。启动时打印 `io.netty.util.Version.identify()` 的结果，能直接看到运行时每个 Netty 模块的实际版本与 commit。

## 六、在框架里调 Netty：入口对照表

| 调优点 | gRPC-Java | Dubbo | Reactor Netty / WebFlux |
| --- | --- | --- | --- |
| IO 线程数 | `workerEventLoopGroup(...)` | `iothreads` | `LoopResources.create(...)`、`reactor.netty.ioWorkerCount` |
| Native 传输 | `channelType(Epoll...)` + Epoll 组 | 以所用版本配置为准 | classpath 有 epoll 即默认启用（`runOn(loops, preferNative)`） |
| 业务线程 | `executor(...)` / `directExecutor()` | `dispatcher` + `threads` | 默认在 EventLoop，需要时 `publishOn` |
| 连接与流控 | `flowControlWindow`、`keepAliveTime` | 连接数、心跳参数 | `ConnectionProvider`、`responseTimeout` |
| 全局 Netty 参数 | `-Dio.netty.*`（shaded 时属性前缀可能被重定位，务必验证生效） | `-Dio.netty.*` | `-Dio.netty.*` |

通用的 Netty 系统属性：`io.netty.leakDetection.level`（压测环境用 `paranoid`，生产保持默认 `simple`）、`io.netty.allocator.type`、`io.netty.maxDirectMemory`、`io.netty.eventLoopThreads`（只影响未显式指定线程数的 EventLoopGroup）。

## 例子：WebFlux 网关调用下游，默认连接池不够用

一个 8 核 Pod 上的 WebFlux 服务，每个请求调用一次下游 HTTP/1.1 接口，下游平均耗时 50 ms，目标 2000 QPS。

```text
所需并发连接（Little 定律）= 2000 QPS × 0.05 s = 100 条
默认 maxConnections      = 2 × max(8, 8)      = 16 条
16 条连接的吞吐上限      = 16 / 0.05 s       = 320 QPS
多出来的请求排队等待借连接；超出 pendingAcquireMaxCount 或等待超过 pendingAcquireTimeout（默认 45 s）就失败
```

现象是：CPU 很低、下游很闲，但上游看到大量超时，日志里出现 `PoolAcquirePendingLimitException` 或 `PoolAcquireTimeoutException`（取决于版本和配置）。修复：按 Little 定律留 1.5～2 倍余量，`maxConnections(200)`；`pendingAcquireTimeout` 缩到 1～2 秒，让过载快速失败而不是排队 45 秒；同时给 `ConnectionProvider` 开启 `metrics(true)`，监控「在用 / 空闲 / 等待」三个数。连接池的一般原理见 [客户端连接池与连接复用](#/transport/pool)。

## 深化：同一个进程里的资源叠加

一个典型的 Spring 微服务可能同时带着：WebFlux（Reactor Netty）、gRPC 客户端（shaded Netty）、Lettuce（Redis）、某个消息客户端。每个都可能各自创建 EventLoopGroup 和使用自己的内存池：

```text
Reactor Netty worker：  max(CPU, 4)           = 8 个线程
gRPC（shaded）worker：  按 Netty 默认 2 × CPU = 16 个线程（未显式指定时，以版本为准）
Lettuce IO 线程：       按其默认配置          = 若干个
合计 30+ 个 IO 线程跑在 8 核上，大部分时间空闲，但上下文切换与缓存失效是实打实的
```

直接内存同理：Netty 的 `PooledByteBufAllocator` 按 arena 管理内存，每个 arena 按 chunk（较新的 4.1.x 默认 4 MiB，早期版本为 16 MiB，以所用版本为准）向系统申请；两份 Netty 就是两套 arena，两套线程缓存。压测时如果看到直接内存比预期高出一截，先数一数进程里有几份 Netty。

收敛的办法：

1. 尽量统一用非 shaded 的同一份 Netty（用 BOM 对齐版本），让 gRPC、Lettuce 等能注入共享的 `EventLoopGroup`：gRPC 有 `eventLoopGroup(...)`，Lettuce 有 `ClientResources`，Reactor Netty 有 `LoopResources`。
2. 无法共享时，显式把每个组件的 IO 线程数设小（客户端通常 2～4 个就够）。
3. 统一观测：`PooledByteBufAllocator.DEFAULT.metric()` 只能看到本份 Netty 的池，shaded 那份要用它自己包名下的类去取，见 [内存池、泄漏检测与直接内存](#/perf/memory)。

> [!TIP] 读框架源码学 Netty 的用法
> gRPC 的 `WriteQueue` 展示了如何把多个写命令攒批后一次 flush；Reactor Netty 的 `ChannelOperations` 展示了如何把 Channel 生命周期桥接到 Reactive Streams；Dubbo 的 `DefaultFuture` 展示了请求 ID + 超时扫描的等待表。带着「它怎么处理背压 / 超时 / 线程切换」的问题去读，比从 `bootstrap` 开始读效率高得多，方法见 [源码阅读路线：从 accept 到 write](#/advanced/source)。

## 常见坑

1. **WebFlux 里调用阻塞 API**：EventLoop 被卡住，同线程上的所有连接一起变慢；`block()` 会直接抛异常，JDBC 则静默拖慢。
2. **gRPC 用 `directExecutor()` 却在服务方法里做 IO**：所有 HTTP/2 连接的帧处理都被拖住，表现为 PING 超时、GOAWAY。
3. **shaded 与非 shaded 混用**：`EpollEventLoopGroup` 来自错误的包，编译失败或运行时类型不匹配；或两份 Netty 叠加资源。
4. **只升级了部分 Netty 模块**：`NoSuchMethodError` 在某个冷门路径（比如第一次 HTTP/2 请求）才出现。用 BOM 锁版本。
5. **连接池用默认值上生产**：Reactor Netty 默认 `maxConnections` 只有 `2 × max(CPU, 8)`，`pendingAcquireTimeout` 45 秒，高 QPS 调用慢下游时排队到超时。
6. **Dubbo 线程池耗尽就加线程**：`Thread pool is EXHAUSTED!` 的根因通常是下游慢，加线程只会放大下游压力。
7. **以为 Kafka 也用 Netty**：在 Kafka 客户端上找 Netty 参数是白费力气，它有自己基于 JDK NIO 的网络层。

## 自测题

> [!QUESTION] gRPC、Dubbo、Reactor Netty 三者的业务代码默认跑在哪个线程上？
> gRPC 默认派发到一个共享的缓存线程池（可用 `executor(...)` 替换，`directExecutor()` 则在 EventLoop 上执行）；Dubbo 默认 `dispatcher=all`，请求派发到 `fixed` 业务线程池（默认 200 线程）；Reactor Netty / WebFlux 默认直接在 `reactor-http-nio-N` 这个 EventLoop 线程上执行，阻塞调用必须用 `publishOn` / `subscribeOn` 显式移出。

> [!QUESTION] Reactor Netty 如何把 Reactive Streams 的背压映射到 Netty？
> 入站：下游订阅者没有 `request(n)` 需求时，`FluxReceive` 关闭 Channel 的 autoRead，内核接收缓冲填满后 TCP 窗口把压力传给对端；需求恢复后再打开读。出站：发送 Publisher 时只在 Channel 可写时继续向上游 request 数据，不可写时暂停，等 `channelWritabilityChanged` 恢复。本质就是 autoRead + 水位线，被标准化成 request(n)。

> [!QUESTION] 8 核机器上的 WebFlux 服务以 2000 QPS 调用平均 50 ms 的下游，默认连接池会出什么问题？
> 所需并发 = 2000 × 0.05 = 100 条连接，而默认 `maxConnections = 2 × max(8, 8) = 16`，吞吐上限只有 16 / 0.05 = 320 QPS。多余请求在借连接处排队，超过等待队列上限或 45 秒等待超时后失败，表现为 CPU 低、下游闲、上游大量超时。应把 `maxConnections` 调到 150～200，并把 `pendingAcquireTimeout` 缩短到 1～2 秒。

> [!QUESTION] `grpc-netty-shaded` 解决了什么问题，又带来了什么代价？
> 它把 Netty 和 tcnative 重定位到 `io.grpc.netty.shaded.io.netty` 包下，避免与应用里其他版本的 Netty 冲突，也省去对齐版本的麻烦。代价是：进程里多一整套 Netty（独立 EventLoop 线程、独立内存池，直接内存可能翻倍）；需要传入 EventLoopGroup 或 Channel 类型时必须用 shaded 包里的类；部分 `io.netty.*` 系统属性可能需要带前缀才能对 shaded 那份生效，需要验证。

> [!QUESTION] 线上出现 `NoSuchMethodError: io.netty...`，怎么定位和修复？
> 这通常是 Netty 各模块版本不一致。用 `mvn dependency:tree -Dincludes=io.netty` 或 `gradle dependencyInsight` 查出每个模块的实际版本与来源，启动时打印 `io.netty.util.Version.identify()` 确认运行时版本；修复是在 `dependencyManagement` 中导入 `io.netty:netty-bom`（Spring Boot 项目覆盖 `netty.version`），让所有模块统一到同一版本，并确认 native 与 tcnative 包的版本匹配。
