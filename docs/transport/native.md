---
level: 深入
tags: [Epoll, KQueue, io_uring, SO_REUSEPORT, Native 传输]
summary: 为什么 Linux 上要用 native 传输：调用路径差异、ET 语义、EpollChannelOption、SO_REUSEPORT 多 acceptor、io_uring 现状与安全回退写法。
---

# Native 传输：Epoll、KQueue 与 io_uring

> [!ABSTRACT] 一句话版本
> - Native 传输绕开 JDK Selector，用 JNI 直接调 epoll / kqueue / io_uring：中间层更薄、锁和临时对象更少，还能用 JDK 不提供的 Linux socket 选项。
> - 切换只是换 EventLoopGroup 与 Channel 类型，但两者必须配套；Netty **不会**自动回退，回退要自己用 `Epoll.isAvailable()` 写，并在启动日志里打印实际类型。
> - Epoll 默认边缘触发（ET），读写必须做到 EAGAIN；SO_REUSEPORT 让多个 boss 线程并行 accept，是短连接洪峰的扩展手段。
> - io_uring 在 4.1 时代是 incubator 模块，收益集中在 syscall 密集的场景；上线前要压测，还要确认内核版本与容器的 seccomp 策略。

## 一、为什么要有 native 传输

在 Linux 上，JDK NIO 的 `Selector` 底层同样是 epoll（`sun.nio.ch.EPollSelectorImpl`）。既然都是 epoll，Netty 为什么还要自己写一套 JNI？因为「epoll 之上那一层」有不少 Netty 用不上、却要付成本的东西：

1. **通用层的同步与对象**。`Selector.select()` 要维护 `SelectionKey`、selectedKeys 集合并做同步。Netty 已经用反射把 selectedKeys 换成数组版 `SelectedSelectionKeySet` 省掉了 HashSet 开销，但 JDK 内部的锁和 key 对象仍然在。
2. **兴趣集合变更有延迟**。较新的 JDK 里，`interestOps()` 的修改先进更新队列，等下一次 select 前才统一 `epoll_ctl`。Netty native 直接调用 `epoll_ctl`，注册 / 取消写事件更直接。
3. **只能水平触发（LT）**。JDK 只用 LT：fd 上有没读完的数据，每轮 `epoll_wait` 都会再报一次。Netty epoll 默认用 ET，配合自己的读循环减少重复唤醒。
4. **socket 选项受限**。JDK 9+ 有 `StandardSocketOptions.SO_REUSEPORT`，可以经 `NioChannelOption` 透传；但 `TCP_FASTOPEN`、`TCP_CORK`、`TCP_QUICKACK`、`TCP_USER_TIMEOUT`、`TCP_DEFER_ACCEPT` 这类 Linux 专属选项只有 native 传输才有。
5. **直接用内存地址做 IO**。native 读写直接把堆外 ByteBuf 的 `memoryAddress` 交给 `read` / `writev`（`IovArray`），不需要为每次 IO 包一层 `java.nio.ByteBuffer`；定时任务用 `timerfd`，唤醒用 `eventfd`，都是精简过的路径。

<figure class="fig">
<svg viewBox="0 0 760 270" class="dg" role="img" aria-label="图 1：JDK NIO 与 Netty native epoll 的调用路径对比">
<text class="ts" x="20" y="38">JDK NIO 路径（NioEventLoop）</text>
<rect class="b1" x="20" y="50" width="125" height="50" rx="9"/>
<rect class="b" x="170" y="50" width="125" height="50" rx="9"/>
<rect class="b" x="320" y="50" width="125" height="50" rx="9"/>
<rect class="b" x="470" y="50" width="125" height="50" rx="9"/>
<rect class="b5" x="620" y="50" width="125" height="50" rx="9"/>
<line class="l" x1="145" y1="75" x2="170" y2="75" marker-end="url(#arr)"/>
<line class="l" x1="295" y1="75" x2="320" y2="75" marker-end="url(#arr)"/>
<line class="l" x1="445" y1="75" x2="470" y2="75" marker-end="url(#arr)"/>
<line class="l" x1="595" y1="75" x2="620" y2="75" marker-end="url(#arr)"/>
<text class="ts" x="82" y="66" text-anchor="middle" dominant-baseline="middle">NioEventLoop</text>
<text class="ts" x="82" y="85" text-anchor="middle" dominant-baseline="middle">处理 SelectionKey</text>
<text class="ts" x="232" y="66" text-anchor="middle" dominant-baseline="middle">Selector.select</text>
<text class="ts" x="232" y="85" text-anchor="middle" dominant-baseline="middle">同步 + key 集合</text>
<text class="ts" x="382" y="66" text-anchor="middle" dominant-baseline="middle">EPollSelectorImpl</text>
<text class="ts" x="382" y="85" text-anchor="middle" dominant-baseline="middle">LT · 更新队列</text>
<text class="ts" x="532" y="66" text-anchor="middle" dominant-baseline="middle">JNI epoll_wait</text>
<text class="ts" x="532" y="85" text-anchor="middle" dominant-baseline="middle">ByteBuffer 读写</text>
<text class="ts" x="682" y="66" text-anchor="middle" dominant-baseline="middle">内核 epoll</text>
<text class="ts" x="682" y="85" text-anchor="middle" dominant-baseline="middle">通用选项</text>
<text class="ts" x="20" y="148">Netty native 路径（EpollEventLoop）</text>
<rect class="b2" x="20" y="160" width="125" height="50" rx="9"/>
<rect class="b2" x="170" y="160" width="125" height="50" rx="9"/>
<rect class="b2" x="320" y="160" width="125" height="50" rx="9"/>
<rect class="b2" x="470" y="160" width="125" height="50" rx="9"/>
<rect class="b5" x="620" y="160" width="125" height="50" rx="9"/>
<line class="la" x1="145" y1="185" x2="170" y2="185" marker-end="url(#arr-a)"/>
<line class="la" x1="295" y1="185" x2="320" y2="185" marker-end="url(#arr-a)"/>
<line class="la" x1="445" y1="185" x2="470" y2="185" marker-end="url(#arr-a)"/>
<line class="la" x1="595" y1="185" x2="620" y2="185" marker-end="url(#arr-a)"/>
<text class="ts" x="82" y="176" text-anchor="middle" dominant-baseline="middle">EpollEventLoop</text>
<text class="ts" x="82" y="195" text-anchor="middle" dominant-baseline="middle">epollWait 循环</text>
<text class="ts" x="232" y="176" text-anchor="middle" dominant-baseline="middle">Native.epollWait</text>
<text class="ts" x="232" y="195" text-anchor="middle" dominant-baseline="middle">直接 JNI</text>
<text class="ts" x="382" y="176" text-anchor="middle" dominant-baseline="middle">EpollEventArray</text>
<text class="ts" x="382" y="195" text-anchor="middle" dominant-baseline="middle">堆外事件数组</text>
<text class="ts" x="532" y="176" text-anchor="middle" dominant-baseline="middle">LinuxSocket</text>
<text class="ts" x="532" y="195" text-anchor="middle" dominant-baseline="middle">fd + 内存地址</text>
<text class="ts" x="682" y="176" text-anchor="middle" dominant-baseline="middle">内核 epoll</text>
<text class="ts" x="682" y="195" text-anchor="middle" dominant-baseline="middle">ET · Linux 选项</text>
<rect class="bg" x="20" y="232" width="720" height="26" rx="7"/>
<text class="ts" x="380" y="245" text-anchor="middle" dominant-baseline="middle">两条路最终都进 epoll，差别在中间层的锁、对象分配、触发模式和可用的 socket 选项</text>
</svg>
<figcaption>图 1：JDK NIO 与 Netty native epoll 的调用路径对比，native 少了通用 Selector 这一层</figcaption>
</figure>

| 痛点 | JDK NIO | Netty Epoll |
| --- | --- | --- |
| 事件分发 | Selector + SelectionKey，带同步 | 直接 `epoll_wait` 到堆外事件数组 |
| 触发模式 | 只有 LT | 默认 ET（4.1 可用 `EPOLL_MODE` 切 LT） |
| 兴趣集合修改 | 进更新队列，下次 select 生效 | 直接 `epoll_ctl` |
| Linux 专属选项 | 基本没有 | `EpollChannelOption` 全套 |
| 其他 | 跨平台、零依赖 | `splice`、`TCP_INFO`（`EpollSocketChannel.tcpInfo()`）、UDP 批量收发等 |

收益有多大？取决于连接数、消息大小和业务逻辑占比：业务 CPU 占大头时（JSON 序列化、TLS），换传输层几乎看不出差别；连接数多、消息小、syscall 密集时，CPU 和 p99 抖动通常有可见改善。**数字以自己的压测为准**，不要照搬别人的报告。

## 二、怎么切换：依赖、类型配套与回退

native 库以带 classifier 的 jar 分发，里面打包了 `.so`：

```xml
<dependency>
  <groupId>io.netty</groupId>
  <artifactId>netty-transport-native-epoll</artifactId>
  <version>${netty.version}</version>
  <classifier>linux-x86_64</classifier>   <!-- ARM 机器用 linux-aarch_64 -->
</dependency>
```

不写 classifier 只会拿到 Java 类，没有 `.so`，`Epoll.isAvailable()` 返回 false。native jar 的版本必须与 `netty-transport` 等主模块**完全一致**，用 `netty-bom` 统一管理；版本错配是 `UnsatisfiedLinkError` 的头号原因。

切换时 EventLoopGroup 和 Channel 必须配套：`EpollEventLoopGroup` 配 `EpollServerSocketChannel` / `EpollSocketChannel` / `EpollDatagramChannel`。混用（Epoll 的 group 配 Nio 的 channel）会在注册时失败，异常信息是 `incompatible event loop type`。

**Netty 不会自动回退。** 直接 `new EpollEventLoopGroup()` 在 native 不可用时会抛错（构造过程中会校验可用性，以所用版本源码为准）。所谓「回退到 NIO」只能是你自己的代码：

```java
public final class Transports {
    private static final Logger log = LoggerFactory.getLogger(Transports.class);
    public static final boolean EPOLL = Epoll.isAvailable();

    static {
        if (EPOLL) {
            log.info("transport=epoll");
        } else {
            log.warn("transport=nio, epoll unavailable", Epoll.unavailabilityCause());
        }
    }

    public static EventLoopGroup group(int threads) {
        return EPOLL ? new EpollEventLoopGroup(threads) : new NioEventLoopGroup(threads);
    }

    public static Class<? extends ServerSocketChannel> serverChannel() {
        return EPOLL ? EpollServerSocketChannel.class : NioServerSocketChannel.class;
    }

    public static Class<? extends SocketChannel> clientChannel() {
        return EPOLL ? EpollSocketChannel.class : NioSocketChannel.class;
    }
}
```

几个和加载相关的开关：`-Dio.netty.transport.noNative=true` 强制禁用 native（排障时用来对比）；`.so` 默认解压到临时目录，`/tmp` 挂了 `noexec` 时加载失败，可用 `-Dio.netty.native.workdir=/app/native` 指定可执行目录。

> [!NOTE] 4.2 的方向：IoHandler
> Netty 4.2 把「线程模型」和「IO 多路复用实现」拆开：统一用 `MultiThreadIoEventLoopGroup`，传入 `NioIoHandler.newFactory()`、`EpollIoHandler.newFactory()`、`KQueueIoHandler.newFactory()` 或 io_uring 的 IoHandler 工厂；`EpollEventLoopGroup` 等旧类保留但不再推荐。Channel 类型仍需与 IoHandler 配套。具体类名与弃用状态以版本为准。

## 三、边缘触发：为什么必须读到 EAGAIN

LT 与 ET 的区别只有一句话：**LT 报「状态」，ET 报「变化」**。LT 下只要接收缓冲非空，每次 `epoll_wait` 都会返回这个 fd；ET 下只有缓冲从「空」变「非空」（或又有新数据到达）那一刻才通知一次。

所以 ET 有一条铁律：收到 EPOLLIN 后必须一直 `read` 到返回 EAGAIN，否则剩下的数据不会再有通知，连接表现为「对端发了，服务端不处理」，直到对端再发新数据才「突然恢复」。accept 同理：ET 下要一直 `accept` 到 EAGAIN，否则 accept 队列里积压的连接没人取。

<figure class="fig">
<svg viewBox="0 0 760 250" class="dg" role="img" aria-label="图 2：同一个数据到达事件在 ET 下的两种结局">
<text class="ts" x="380" y="22" text-anchor="middle">同样是 3 KB 到达：天真的 ET 读法会卡住，Netty 的读循环不会</text>
<rect class="b" x="20" y="40" width="150" height="50" rx="9"/>
<rect class="b" x="200" y="40" width="150" height="50" rx="9"/>
<rect class="b3" x="380" y="40" width="160" height="50" rx="9"/>
<rect class="b4" x="570" y="40" width="170" height="50" rx="9"/>
<line class="l" x1="170" y1="65" x2="200" y2="65" marker-end="url(#arr)"/>
<line class="l" x1="350" y1="65" x2="380" y2="65" marker-end="url(#arr)"/>
<line class="l" x1="540" y1="65" x2="570" y2="65" marker-end="url(#arr)"/>
<text class="ts" x="95" y="56" text-anchor="middle" dominant-baseline="middle">3 KB 到达</text>
<text class="ts" x="95" y="75" text-anchor="middle" dominant-baseline="middle">缓冲由空变非空</text>
<text class="ts" x="275" y="56" text-anchor="middle" dominant-baseline="middle">epoll_wait 返回</text>
<text class="ts" x="275" y="75" text-anchor="middle" dominant-baseline="middle">EPOLLIN 仅一次</text>
<text class="ts" x="460" y="56" text-anchor="middle" dominant-baseline="middle">读 2 KB 就停</text>
<text class="ts" x="460" y="75" text-anchor="middle" dominant-baseline="middle">剩 1 KB 未读</text>
<text class="ts" x="655" y="56" text-anchor="middle" dominant-baseline="middle">再无边沿通知</text>
<text class="ts" x="655" y="75" text-anchor="middle" dominant-baseline="middle">连接看似卡死</text>
<rect class="b1" x="20" y="120" width="150" height="50" rx="9"/>
<rect class="b1" x="200" y="120" width="150" height="50" rx="9"/>
<rect class="b1" x="380" y="120" width="160" height="50" rx="9"/>
<rect class="b2" x="570" y="120" width="170" height="50" rx="9"/>
<line class="la" x1="170" y1="145" x2="200" y2="145" marker-end="url(#arr-a)"/>
<line class="la" x1="350" y1="145" x2="380" y2="145" marker-end="url(#arr-a)"/>
<line class="la" x1="540" y1="145" x2="570" y2="145" marker-end="url(#arr-a)"/>
<text class="ts" x="95" y="136" text-anchor="middle" dominant-baseline="middle">Netty 读循环</text>
<text class="ts" x="95" y="155" text-anchor="middle" dominant-baseline="middle">读到 EAGAIN 为止</text>
<text class="ts" x="275" y="136" text-anchor="middle" dominant-baseline="middle">或本轮预算用完</text>
<text class="ts" x="275" y="155" text-anchor="middle" dominant-baseline="middle">maxMessagesPerRead</text>
<text class="ts" x="460" y="136" text-anchor="middle" dominant-baseline="middle">补一个继续读任务</text>
<text class="ts" x="460" y="155" text-anchor="middle" dominant-baseline="middle">排进 EventLoop 队列</text>
<text class="ts" x="655" y="136" text-anchor="middle" dominant-baseline="middle">不丢通知</text>
<text class="ts" x="655" y="155" text-anchor="middle" dominant-baseline="middle">也不霸占线程</text>
<rect class="bg" x="20" y="200" width="720" height="34" rx="7"/>
<text class="ts" x="380" y="217" text-anchor="middle" dominant-baseline="middle">LT（JDK NIO）：缓冲非空就反复通知，少读不会卡死，代价是多一次唤醒与重复返回</text>
</svg>
<figcaption>图 2：ET 只在状态变化时通知一次，读循环必须读到 EAGAIN 或自行补读任务</figcaption>
</figure>

Netty 的读循环由 `RecvByteBufAllocator.Handle` 控制，停止条件有两个：读到 EAGAIN（本次读到的字节少于缓冲可写空间，或返回 0 / -1），或本轮已读满 `maxMessagesPerRead`（socket channel 默认 16 次）。后者是为了公平：一个疯狂发数据的连接不能独占 EventLoop。ET 模式下如果是「预算用完」退出的，内核不会再通知，Netty 会往 EventLoop 任务队列里补一个继续读的任务（`AbstractEpollChannel` 中 epollInReady 相关逻辑）。同理，`AUTO_READ=false` 后再手动 `read()`，Netty 也要自己补读，因为数据可能早就在缓冲里、不会再有新边沿。

这些细节由 Netty 兜住，业务 Handler 不用关心触发模式；需要关心的是你**自己用 JNI 或 FFM 包装 fd** 的场景。4.1 里可以用 `EpollChannelOption.EPOLL_MODE` 设 `EpollMode.LEVEL_TRIGGERED`，例如 `EpollSocketChannel.spliceTo()` 要求 LT 模式；新版本里该选项的去留以所用版本源码为准。

## 四、Linux 专属选项：EpollChannelOption

| 选项 | 作用层级 | 作用 | 适用场景与注意 |
| --- | --- | --- | --- |
| `SO_REUSEPORT` | option | 多个 socket 绑定同一端口，内核分发 | 多 acceptor、UDP 多线程；见第五节 |
| `TCP_FASTOPEN` | option（Integer，TFO 队列长度） | SYN 携带数据，复连省 1 RTT | 需 `net.ipv4.tcp_fastopen` 打开服务端位；SYN 数据可能重放，只用于幂等首包 |
| `TCP_FASTOPEN_CONNECT` | 客户端 option | 客户端发起 TFO | 内核版本要求较新，以文档为准 |
| `TCP_DEFER_ACCEPT` | option（秒） | 有数据到达才唤醒 accept | 过滤只建连不发数据的连接 |
| `TCP_USER_TIMEOUT` | childOption（毫秒） | 已发数据多久未被确认就断连 | 写路径上发现死连接，补 keepalive 的盲区 |
| `TCP_KEEPIDLE` / `TCP_KEEPINTVL` / `TCP_KEEPCNT` | childOption | 单连接 keepalive 参数 | 不用改全局 sysctl |
| `TCP_CORK` | childOption | 攒满一个 MSS 再发，或显式解除 | 响应头 + 文件体合并发包；与 NODELAY 语义相反，别同时依赖 |
| `TCP_QUICKACK` | childOption | 临时关闭延迟 ACK | 内核会在某些情况下自动退出 quickack，不是一次设置永久生效 |

```java
ServerBootstrap b = new ServerBootstrap()
    .group(boss, worker)
    .channel(EpollServerSocketChannel.class)
    .option(ChannelOption.SO_BACKLOG, 4096)
    .option(EpollChannelOption.SO_REUSEPORT, true)
    .option(EpollChannelOption.TCP_FASTOPEN, 256)
    .option(EpollChannelOption.TCP_DEFER_ACCEPT, 1)
    .childOption(ChannelOption.TCP_NODELAY, true)
    .childOption(EpollChannelOption.TCP_USER_TIMEOUT, 30_000)
    .childOption(EpollChannelOption.TCP_KEEPIDLE, 60)
    .childOption(EpollChannelOption.TCP_KEEPINTVL, 10)
    .childOption(EpollChannelOption.TCP_KEEPCNT, 3)
    .childHandler(new ServerInitializer());
```

> [!WARNING] 回退到 NIO 时，Epoll 选项会被静默忽略
> 把 `EpollChannelOption.*` 设到 NIO Channel 上不会抛异常，Bootstrap 只打一条 `Unknown channel option` 的 WARN 日志。回退之后 keepalive、user timeout 全部失效，而你以为它们还在。回退分支里要么改用 `NioChannelOption.of(ExtendedSocketOptions.TCP_KEEPIDLE)` 等 JDK 扩展选项，要么接受差异并告警。

TCP 通用参数（Nagle、缓冲区、backlog）的取舍见 [TCP 参数与内核交互](#/transport/tcp-tuning)。

## 五、SO_REUSEPORT：多个 boss 线程并行 accept

一个常见误解：`new EpollEventLoopGroup(4)` 作为 bossGroup，accept 就有 4 个线程了。实际上**一次 bind 只产生一个 ServerChannel，只注册到 bossGroup 中的一个 EventLoop**，其余 3 个线程闲着。长连接服务无所谓（accept 速率很低），但短连接、健康检查密集、移动端断网重连风暴这类场景，单个 boss 线程会先打满。

SO_REUSEPORT（Linux 3.9+）允许多个 socket 绑定同一个 ip:port，内核按四元组哈希把新连接分给其中一个 listen socket。配合 Netty：开启选项后对同一端口 bind N 次，每次 bind 都会注册到 `bossGroup.next()`，N 个 boss 线程各自 accept 自己的队列。

<figure class="fig">
<svg viewBox="0 0 760 330" class="dg" role="img" aria-label="图 3：SO_REUSEPORT 下多个 listen socket 由不同 boss 线程并行 accept">
<text class="ts" x="380" y="20" text-anchor="middle">N 个 listen socket 绑定同一端口，内核按四元组哈希分发新连接</text>
<rect class="b1" x="20" y="125" width="120" height="70" rx="9"/>
<text class="ts" x="80" y="143" text-anchor="middle" dominant-baseline="middle">客户端</text>
<text class="ts" x="80" y="160" text-anchor="middle" dominant-baseline="middle">SYN 洪峰</text>
<text class="ts" x="80" y="177" text-anchor="middle" dominant-baseline="middle">6 万连接 / 秒</text>
<rect class="b5" x="170" y="115" width="140" height="90" rx="9"/>
<text class="ts" x="240" y="140" text-anchor="middle" dominant-baseline="middle">内核</text>
<text class="ts" x="240" y="160" text-anchor="middle" dominant-baseline="middle">hash(四元组)</text>
<text class="ts" x="240" y="180" text-anchor="middle" dominant-baseline="middle">选一个 socket</text>
<line class="l" x1="140" y1="160" x2="170" y2="160" marker-end="url(#arr)"/>
<rect class="b2" x="350" y="40" width="170" height="46" rx="9"/>
<rect class="b2" x="350" y="105" width="170" height="46" rx="9"/>
<rect class="b2" x="350" y="170" width="170" height="46" rx="9"/>
<rect class="b2" x="350" y="235" width="170" height="46" rx="9"/>
<text class="ts" x="435" y="55" text-anchor="middle" dominant-baseline="middle">listen fd #1</text>
<text class="ts" x="435" y="72" text-anchor="middle" dominant-baseline="middle">boss-1 accept</text>
<text class="ts" x="435" y="120" text-anchor="middle" dominant-baseline="middle">listen fd #2</text>
<text class="ts" x="435" y="137" text-anchor="middle" dominant-baseline="middle">boss-2 accept</text>
<text class="ts" x="435" y="185" text-anchor="middle" dominant-baseline="middle">listen fd #3</text>
<text class="ts" x="435" y="202" text-anchor="middle" dominant-baseline="middle">boss-3 accept</text>
<text class="ts" x="435" y="250" text-anchor="middle" dominant-baseline="middle">listen fd #4</text>
<text class="ts" x="435" y="267" text-anchor="middle" dominant-baseline="middle">boss-4 accept</text>
<line class="la" x1="310" y1="160" x2="350" y2="63" marker-end="url(#arr-a)"/>
<line class="la" x1="310" y1="160" x2="350" y2="128" marker-end="url(#arr-a)"/>
<line class="la" x1="310" y1="160" x2="350" y2="193" marker-end="url(#arr-a)"/>
<line class="la" x1="310" y1="160" x2="350" y2="258" marker-end="url(#arr-a)"/>
<rect class="b3" x="565" y="95" width="175" height="130" rx="9"/>
<text class="ts" x="652" y="135" text-anchor="middle" dominant-baseline="middle">workerGroup</text>
<text class="ts" x="652" y="160" text-anchor="middle" dominant-baseline="middle">16 × EpollEventLoop</text>
<text class="ts" x="652" y="185" text-anchor="middle" dominant-baseline="middle">读写 / 编解码</text>
<line class="l" x1="520" y1="63" x2="565" y2="130" marker-end="url(#arr)"/>
<line class="l" x1="520" y1="128" x2="565" y2="150" marker-end="url(#arr)"/>
<line class="l" x1="520" y1="193" x2="565" y2="170" marker-end="url(#arr)"/>
<line class="l" x1="520" y1="258" x2="565" y2="190" marker-end="url(#arr)"/>
<rect class="bg" x="20" y="294" width="720" height="26" rx="7"/>
<text class="ts" x="380" y="307" text-anchor="middle" dominant-baseline="middle">每次 bind 注册到 bossGroup.next()；某个 listener 关闭时，它 accept 队列里的连接会被重置</text>
</svg>
<figcaption>图 3：SO_REUSEPORT 多 acceptor，accept 能力随 listen socket 数线性扩展</figcaption>
</figure>

```java
int acceptors = 4;
EventLoopGroup boss = new EpollEventLoopGroup(acceptors);
EventLoopGroup worker = new EpollEventLoopGroup(16);
ServerBootstrap b = new ServerBootstrap()
    .group(boss, worker)
    .channel(EpollServerSocketChannel.class)
    .option(EpollChannelOption.SO_REUSEPORT, true)
    .option(ChannelOption.SO_BACKLOG, 4096)
    .childHandler(new ServerInitializer());

List<Channel> listeners = new ArrayList<>();
for (int i = 0; i < acceptors; i++) {
    listeners.add(b.bind(8080).sync().channel());   // 每个 listener 落在不同 boss 线程
}
```

需要知道的边界：

- **哈希不感知负载**。分发只看四元组，某个 boss 慢了内核也照样往它的队列里塞。boss 线程只做 accept 和注册，基本不会慢，这一点通常可接受。
- **关闭 listener 会丢连接**。某个 listen socket 关闭时，已在它 accept 队列里、还没被 accept 的连接会被 RST。优雅下线要先摘流量，再按顺序关 listener。
- **同一端口可以被另一个进程「抢」**。只要同一用户的进程也开 SO_REUSEPORT 绑这个端口，就会分走一部分流量。重复部署的旧进程没退出时，现象是「一部分请求打到了旧版本」。
- 反过来这也是能力：新旧进程短暂重叠绑定同一端口，可以做不中断的热升级。

## 六、io_uring 与 KQueue

**io_uring** 与 epoll 是两种模型：epoll 是「就绪通知」，告诉你 fd 可读了，你再调 `read`；io_uring 是「完成通知」，应用把读写请求放进提交队列（SQ），内核做完后把结果放进完成队列（CQ），两个环形队列与内核共享内存。好处是一次 `io_uring_enter` 可以批量提交和收割大量 IO，syscall 次数显著下降。

- **4.1 时代**：独立仓库的 incubator 模块 `io.netty.incubator:netty-incubator-transport-native-io_uring`，类名是 `IOUringEventLoopGroup`、`IOUringServerSocketChannel`、`IOUringSocketChannel`，可用性检查 `IOUring.isAvailable()`。
- **4.2**：io_uring 并入主仓库，配合 IoHandler 模型使用（类名改为 `IoUring...` 风格），以版本为准。
- **何时有收益**：大量连接、小消息、syscall 占 CPU 比例高的代理 / 网关类负载。业务逻辑或 TLS 占大头时，收益会被淹没。
- **风险**：对内核版本要求高（具体最低版本以所用版本文档为准）；部分容器运行时的默认 seccomp 策略会禁止 io_uring 系统调用；一些发行版或安全基线会用 `kernel.io_uring_disabled` 关掉它。上线前必须准备 `isAvailable()` 回退，并在目标环境压测。

**KQueue** 是 macOS / BSD 上的等价物：`netty-transport-native-kqueue`，classifier `osx-x86_64` 或 `osx-aarch_64`，类 `KQueueEventLoopGroup`、`KQueueServerSocketChannel`，检查 `KQueue.isAvailable()`。主要价值是在 Mac 上开发时也走 native 路径；但 `EpollChannelOption` 在 Mac 上不存在，Linux 专属行为必须在 Linux 容器或 CI 里验证。

| 维度 | NIO | Epoll | KQueue | io_uring |
| --- | --- | --- | --- | --- |
| 平台 | 全平台 | Linux | macOS / BSD | Linux 较新内核 |
| 模型 | 就绪通知，LT | 就绪通知，默认 ET | 就绪通知 | 完成通知，SQ / CQ 共享环 |
| 依赖 | 无 | native-epoll + classifier | native-kqueue + classifier | 4.1 为 incubator 模块 |
| 专属选项 | `NioChannelOption` 透传 JDK 选项 | `EpollChannelOption` 全套 | `KQueueChannelOption` 少量 | 部分 Linux 选项，以版本为准 |
| 成熟度 | 最高 | 生产主力 | 以开发为主 | 需要自己压测验证 |
| 建议 | 默认与回退 | Linux 生产首选 | 本地开发 | syscall 瓶颈明确且内核可控时评估 |

选型结论：Linux 生产默认 Epoll + NIO 回退；Mac 开发用 NIO 或 KQueue 均可；io_uring 只在压测证明 syscall 是瓶颈、且能控制内核与容器策略时再上。

## 例子：短连接洪峰下给 accept 扩容

场景：一个 HTTP 服务被大量短连接访问（含 LB 健康检查和不复用连接的老客户端），峰值新建连接 **6 万 / 秒**，现象是峰值时连接建立 p99 出现 1 秒、3 秒的台阶。

**第一步：确认是 accept 瓶颈。**

```bash
ss -lnt 'sport = :8080'                        # LISTEN 行的 Recv-Q 接近 Send-Q（backlog 上限）
nstat -az TcpExtListenOverflows TcpExtListenDrops   # 两个计数持续增长
top -H -p <pid>                                # 单个 epollEventLoopGroup 线程 100%
```

1 秒、3 秒的台阶正是 SYN 被丢弃后客户端按初始 RTO（1 秒，之后翻倍）重传 SYN 的特征。

**第二步：估算单 boss 能力。** 假设 boss 线程处理一个新连接（`accept4`、创建 `EpollSocketChannel`、选 worker、投递注册任务）平均 20 µs，则单线程上限 = 1 s / 20 µs = **5 万 / 秒**，小于 6 万。每秒多出 1 万个连接排队，backlog 4096 大约 4096 / 10000 ≈ **0.4 秒**就会被填满，之后开始丢 SYN。

**第三步：改为 4 个 SO_REUSEPORT listener。** 理论能力 4 × 5 万 = 20 万 / 秒，峰值利用率 6 / 20 = **30%**，留了 3 倍余量。同时确认 `net.core.somaxconn` 不小于 `SO_BACKLOG`（内核 5.4 起默认 4096，更老的内核默认 128，backlog 会被它截断）。

**第四步：验证。** `ss -lnt 'sport = :8080'` 应能看到 4 行 LISTEN；`TcpExtListenOverflows` 不再增长；`top -H` 里 4 个 boss 线程 CPU 大致均匀。根治方向仍然是让客户端复用连接（见 [客户端连接池与连接复用](#/transport/pool)），accept 扩容只是让服务端扛得住。

## 深化：native 库在容器里为什么会「悄悄」失效

线上最常见的故事：开发环境压测时用的是 Epoll，换了基础镜像或机型后性能下降一截，查了半天才发现跑的是 NIO。触发条件通常是以下之一：

| 触发条件 | 现象 | 排查与修复 |
| --- | --- | --- |
| 只引入了无 classifier 的 jar | `isAvailable()` 为 false | 补 `linux-x86_64` / `linux-aarch_64` classifier |
| 机器从 x86 换到 ARM | 同上，cause 里是找不到库 | 两种 classifier 都打进镜像 |
| native jar 与主模块版本不一致 | `UnsatisfiedLinkError` 或符号找不到 | 用 `netty-bom` 锁版本，`mvn dependency:tree` 核对 |
| `/tmp` 为 `noexec` | 解压成功但 `dlopen` 失败 | `-Dio.netty.native.workdir` 指向可执行目录 |
| 基础镜像换成 musl（如 Alpine） | 加载失败，与 glibc 相关 | 换 glibc 镜像或验证兼容层，以实际测试为准 |

防线要做三层：

1. **启动时打印实际类型**：用上面的 `Transports` 记录 `transport=epoll|nio`，并把 `Epoll.unavailabilityCause()` 的完整堆栈打出来，不要只打一句 false。
2. **暴露成指标**：例如 `netty_transport{type="epoll"} 1`，发布后在监控里能一眼看到异常实例。
3. **CI 冒烟断言**：在与生产相同的 Linux 镜像里跑一个测试，直接调用 `Epoll.ensureAvailability()`，不可用就让构建失败。对必须用 Linux 选项的服务，宁可启动失败也不要静默降级。

运行中的确认手段：`lsof -p <pid> | grep netty_transport_native` 能看到已加载的 `.so`；jstack 里线程名是 `epollEventLoopGroup-x-y` 还是 `nioEventLoopGroup-x-y` 也一目了然（线程名前缀由 group 类名派生）。

## 常见坑

1. **以为 Netty 会自动回退。** 直接 new Epoll 的 group 在不可用时会抛错；回退必须自己写，而且回退分支里 Epoll 选项会被静默忽略。
2. **group 与 channel 不配套。** EpollEventLoopGroup 配 NioServerSocketChannel，注册时报 `incompatible event loop type`。
3. **漏 classifier 或版本错配。** native jar 必须带平台 classifier，并与 netty 主模块同版本。
4. **以为多线程 bossGroup 就能并行 accept。** 没有 SO_REUSEPORT 时一个端口只有一个 ServerChannel、一个 boss 线程。
5. **SO_REUSEPORT 引发的「幽灵流量」。** 旧进程没退出、同端口被重复绑定，一部分请求打到旧版本；滚动发布时关 listener 还会 RST 掉其队列里的连接。
6. **在 Mac 上验证 Linux 专属行为。** KQueue 没有 `EpollChannelOption`，TFO、user timeout 等只能在 Linux 上验证。
7. **盲目上 io_uring。** 不看瓶颈就切换，结果被内核版本、seccomp 或社区成熟度绊住；先证明 syscall 是瓶颈。

## 自测题

> [!QUESTION] 都是 epoll，Netty native epoll 比 JDK NIO 省在哪里？
> 省掉了 JDK Selector 这一层的同步、SelectionKey 对象与兴趣集合的延迟更新；用 ET 减少重复唤醒；IO 直接使用堆外 ByteBuf 的内存地址和 writev；还额外提供 TCP_USER_TIMEOUT、TCP_FASTOPEN、TCP_CORK 等 Linux 专属选项。业务 CPU 占大头时差别很小，收益要自己压测。

> [!QUESTION] ET 模式下只读了一部分数据就返回，会发生什么？Netty 如何避免？
> 剩余数据不会再触发通知，连接看起来卡住，直到对端发新数据。Netty 读循环要么读到 EAGAIN，要么在 maxMessagesPerRead（默认 16）预算用完时往 EventLoop 任务队列补一个继续读的任务，既不丢通知也不让单连接霸占线程。

> [!QUESTION] bossGroup 设成 4 个线程，一次 bind 能有几个线程在 accept？如何让 4 个都工作？
> 只有 1 个，一次 bind 只创建一个 ServerChannel，注册到 bossGroup.next()。要并行 accept，在 Epoll 下开启 EpollChannelOption.SO_REUSEPORT 后对同一端口 bind 4 次，每个 listener 落到不同 boss 线程，由内核按四元组哈希分发。

> [!QUESTION] 单个 boss 处理一个新连接耗时 20 µs，峰值 6 万连接/秒、backlog 4096，会怎样？
> 单线程上限 1 s / 20 µs = 5 万/秒，每秒有 1 万连接积压，约 0.4 秒填满 backlog，之后丢 SYN，客户端按 1 秒、3 秒重传，表现为建连 p99 的台阶；用 4 个 SO_REUSEPORT listener 扩到约 20 万/秒，利用率降到 30%。

> [!QUESTION] 上线后发现 TCP_USER_TIMEOUT 似乎没生效，第一步查什么？
> 查实际传输类型。若 native 加载失败而代码回退到 NIO，EpollChannelOption 只会打 Unknown channel option 的 WARN 并被忽略。看启动日志的 transport 字段、Epoll.unavailabilityCause() 和线程名前缀（epollEventLoopGroup 还是 nioEventLoopGroup）。

> [!QUESTION] 什么情况下值得评估 io_uring？
> 连接数大、消息小、syscall 在 CPU profile 里占比高的代理 / 网关负载，且能控制内核版本与容器 seccomp 策略时。4.1 需用 incubator 模块并保留 IOUring.isAvailable() 回退；业务计算或 TLS 是瓶颈时收益很小。
