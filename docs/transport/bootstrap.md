---
level: 进阶
tags: [Bootstrap, ServerBootstrap, childOption, SO_BACKLOG, 连接超时, 端口耗尽]
summary: option 与 childOption 分别作用在哪个 Channel 上、SO_BACKLOG 为什么常常不生效、connect 成功到业务可用之间还差什么，以及客户端端口耗尽怎么算。
---

# Bootstrap 与连接建立

> [!ABSTRACT] 一句话版本
> - `ServerBootstrap` 管**两个层级**：`option` / `handler` 作用于监听 Channel，`childOption` / `childHandler` 作用于每条子连接。
> - 把 `TCP_NODELAY` 写在 `option()` 上是最常见的配置错误——它对子连接**完全无效**，且不会报错。
> - `SO_BACKLOG` 会被内核的 `somaxconn` 截断，配了 1024 而内核是 128 时，实际生效的是 128。
> - `connect()` 成功只代表 **TCP 三次握手完成**，离业务可用还差协议握手和认证。
> - 客户端连接数的上限由**四元组**决定：对单个目标 `ip:port` 最多约 6 万条，换目标就能翻倍。

> [!NOTE] 分工
> 本页讲**启动配置与连接建立**。
> 具体 TCP 参数的取值与调优见 [TCP 参数与内核交互](#/transport/tcp-tuning)；Epoll / KQueue 的选择见 [Native 传输](#/transport/native)；连接池化见 [连接池与复用](#/transport/pool)。

## 一、两个层级，四个方法

<figure class="fig">
<svg viewBox="0 0 760 240" class="dg" role="img" aria-label="图 1：ServerBootstrap 的两个层级，option 与 childOption 作用对象不同">
<text class="th" x="380" y="34" text-anchor="middle">一个 ServerBootstrap，两个层级</text>
<rect class="b1" x="40" y="60" width="280" height="80" rx="10"/>
<text class="tb" x="180" y="82" text-anchor="middle" dominant-baseline="middle">ServerSocketChannel</text>
<text class="ts" x="180" y="104" text-anchor="middle" dominant-baseline="middle">监听 Channel，整个进程一个</text>
<text class="tm" x="180" y="126" text-anchor="middle" dominant-baseline="middle">option() / handler()</text>
<text class="ts" x="350" y="84" text-anchor="middle">accept</text>
<line class="la" x1="320" y1="100" x2="380" y2="100" marker-end="url(#arr-a)"/>
<rect class="bg" x="380" y="52" width="340" height="116" rx="10"/>
<text class="th" x="550" y="72" text-anchor="middle">子连接 SocketChannel</text>
<rect class="b2" x="398" y="86" width="304" height="24" rx="7"/>
<text class="ts" x="550" y="98" text-anchor="middle" dominant-baseline="middle">连接 #1 · 独立 Pipeline</text>
<rect class="b2" x="398" y="116" width="304" height="24" rx="7"/>
<text class="ts" x="550" y="128" text-anchor="middle" dominant-baseline="middle">连接 #2 · 独立 Pipeline</text>
<text class="tm" x="550" y="158" text-anchor="middle">childOption() / childHandler()</text>
<rect class="bg" x="40" y="190" width="680" height="36" rx="9"/>
<text class="ts" x="380" y="208" text-anchor="middle" dominant-baseline="middle">TCP_NODELAY 设在 option() 上对子连接完全无效，而且不会报错</text>
</svg>
<figcaption>图 1：左边一个，右边成千上万；选项设错层级不会报错，只会静默失效</figcaption>
</figure>

```java
ServerBootstrap b = new ServerBootstrap();
b.group(boss, worker)
 .channel(NioServerSocketChannel.class)
 .option(ChannelOption.SO_BACKLOG, 1024)          // 监听 Channel：accept 队列
 .handler(new LoggingHandler())                   // 监听 Channel 的 Pipeline
 .childOption(ChannelOption.TCP_NODELAY, true)    // 每条子连接
 .childOption(ChannelOption.SO_KEEPALIVE, true)
 .childHandler(new MyInitializer());              // 每条子连接的 Pipeline
```

一张对照表记住就够了：

| 方法 | 作用对象 | 典型用途 |
| --- | --- | --- |
| `option()` | 监听 Channel | `SO_BACKLOG`、`SO_REUSEADDR` |
| `handler()` | 监听 Channel 的 Pipeline | accept 日志、连接数统计 |
| `childOption()` | 每条子连接 | `TCP_NODELAY`、`SO_KEEPALIVE`、水位线 |
| `childHandler()` | 每条子连接的 Pipeline | 编解码、业务 Handler |

**客户端的 `Bootstrap` 只有 `option()` 和 `handler()`**，因为它本来就只有一个 Channel，没有"子连接"的概念。从服务端代码复制配置过来时很容易把 `childOption` 原样抄上，编译都过不了——这反倒是好事，比静默失效强。

## 二、`SO_BACKLOG` 与两个内核队列

TCP 建连时内核维护的是**两个**队列，不是一个：

| 队列 | 装什么 | 受什么限制 |
| --- | --- | --- |
| SYN 队列（半连接） | 收到 SYN、还没完成握手 | `net.ipv4.tcp_max_syn_backlog` |
| accept 队列（全连接） | 握手已完成、等应用 `accept()` | `min(SO_BACKLOG, net.core.somaxconn)` |

关键在第二行的 `min()`：**`SO_BACKLOG` 配多大都没用，如果内核的 `somaxconn` 比它小**。老一些的内核默认 `somaxconn` 是 128，于是无论你写 1024 还是 65535，实际生效的都是 128。

```bash
# 看内核上限
cat /proc/sys/net/core/somaxconn

# 看监听 socket 的实际队列：Recv-Q 是当前积压，Send-Q 是生效的 backlog
ss -lnt | grep :8080
```

`ss -lnt` 这一行信息量很大：`Send-Q` 直接显示**实际生效**的 backlog 值，和你配的不一样就说明被截断了；`Recv-Q` 持续接近 `Send-Q` 则说明 accept 跟不上——此时该查的是为什么 Boss 线程的 register 任务排队（见 [Reactor 线程模型](#/core/reactor)），而不是继续调大 backlog。

> [!WARNING] accept 队列满了会静默丢弃
> 队列满时内核默认直接丢掉握手完成的连接（取决于 `tcp_abort_on_overflow`），客户端那边看起来是连上了，发数据却一直没响应，直到超时。服务端日志里**什么都不会有**。所以 `ss -lnt` 的 `Recv-Q` 值得做成一条监控。

## 三、`connect()` 成功到业务可用之间

<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 2：客户端连接链路，选项与初始化各有作用时机">
<text class="ts" x="380" y="24" text-anchor="middle">connect 成功 ≠ 业务可用</text>
<rect class="b1" x="25" y="68" width="140" height="46" rx="9"/>
<rect class="b2" x="195" y="68" width="140" height="46" rx="9"/>
<rect class="b3" x="365" y="68" width="140" height="46" rx="9"/>
<rect class="b5" x="525" y="68" width="122" height="46" rx="9"/>
<rect class="b1" x="660" y="68" width="75" height="46" rx="9"/>
<line class="l" x1="165" y1="91" x2="195" y2="91" marker-end="url(#arr)"/>
<line class="l" x1="335" y1="91" x2="365" y2="91" marker-end="url(#arr)"/>
<line class="l" x1="505" y1="91" x2="525" y2="91" marker-end="url(#arr)"/>
<line class="l" x1="647" y1="91" x2="660" y2="91" marker-end="url(#arr)"/>
<text class="ts" x="95" y="82" text-anchor="middle" dominant-baseline="middle">Bootstrap</text>
<text class="ts" x="95" y="101" text-anchor="middle" dominant-baseline="middle">客户端配置</text>
<text class="ts" x="265" y="82" text-anchor="middle" dominant-baseline="middle">connect()</text>
<text class="ts" x="265" y="101" text-anchor="middle" dominant-baseline="middle">异步握手</text>
<text class="ts" x="435" y="82" text-anchor="middle" dominant-baseline="middle">ChannelFuture</text>
<text class="ts" x="435" y="101" text-anchor="middle" dominant-baseline="middle">成功/失败</text>
<text class="ts" x="585" y="82" text-anchor="middle" dominant-baseline="middle">ChannelInitializer</text>
<text class="ts" x="585" y="101" text-anchor="middle" dominant-baseline="middle">装配 Pipeline</text>
<text class="ts" x="697" y="82" text-anchor="middle" dominant-baseline="middle">Handler</text>
<text class="ts" x="697" y="101" text-anchor="middle" dominant-baseline="middle">业务处理</text>
<rect class="bg" x="20" y="178" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="190" text-anchor="middle" dominant-baseline="middle">childOption 才是子连接选项 · 超时显式设置 · local port 是资源</text>
</svg>
<figcaption>图 2：客户端连接链路，选项与初始化各有作用时机</figcaption>
</figure>

```java
Bootstrap b = new Bootstrap()
        .group(worker)
        .channel(NioSocketChannel.class)
        .option(ChannelOption.CONNECT_TIMEOUT_MILLIS, 3000)
        .handler(new MyInitializer());

b.connect(host, port).addListener((ChannelFuture f) -> {
    if (f.isSuccess()) {
        // TCP 握手完成，但协议握手、认证都还没做
    } else {
        log.warn("connect failed to {}:{}", host, port, f.cause());
    }
});
```

两件事要分清：

- **`CONNECT_TIMEOUT_MILLIS` 只管 TCP 握手**，Netty 的默认值是 30 秒——对大多数内网服务来说长得离谱，建议显式设成 1～3 秒。
- **业务可用要自己判断**。TLS 握手、协议版本协商、登录认证都在握手之后，任何一步卡住，TCP 连接都是"正常"的。所以**认证超时要单独设一个 Handler**，不能指望连接超时替你兜。

> [!CAUTION] 不要 `connect().sync()` 之后 sleep
> 在业务线程里 `sync()` 是可以的（它不是 EventLoop 线程），但用 `Thread.sleep` 等待"连接应该好了吧"是纯粹的赌博。用 listener 或 `sync()`，见 [Future 与 Promise](#/core/future-promise)。

## 四、`ChannelInitializer` 的执行时机

```java
public class MyInitializer extends ChannelInitializer<SocketChannel> {
    @Override
    protected void initChannel(SocketChannel ch) {
        ch.pipeline()
          .addLast(new LengthFieldBasedFrameDecoder(65536, 0, 4, 0, 4))
          .addLast(new MyCodec())
          .addLast(new BizHandler());      // 每条连接新建，不要共用实例
    }
}
```

它在 Channel **注册到 EventLoop 之后**被调用，调用完就把自己从 Pipeline 里移除。所以：

- 它本身是 `@Sharable` 的，一个实例给所有连接用没问题；
- **里面 `new` 出来的 Handler 才是每条连接独立的**——这正是有状态 Handler 该待的地方；
- 不要在 `initChannel` 里发数据，此时连接还没 active（见 [Handler 生命周期](#/core/handler-lifecycle)）。

## 五、客户端的端口和文件描述符

一条 TCP 连接由四元组唯一标识：`(本地IP, 本地端口, 远端IP, 远端端口)`。所以**客户端的连接数上限是"对每个目标"算的**：

```text
对单个 目标IP:目标端口  → 受本地 ephemeral 端口范围限制，约 2.8 万～6 万条
连 2 个目标端口          → 上限翻倍
绑多个本地 IP            → 再按 IP 数翻倍
```

```bash
cat /proc/sys/net/ipv4/ip_local_port_range   # 默认常见是 32768 60999，约 2.8 万
ulimit -n                                    # 文件描述符上限，百万连接前必改
ss -s                                        # 看 TIME_WAIT 总量
```

大量**短连接**客户端最容易撞上这个：每条连接关闭后进入 `TIME_WAIT` 占着端口约 60 秒，端口回收速度跟不上建连速度，表现为周期性的 `Cannot assign requested address`。根治办法是**改用长连接池**，而不是去调 `tcp_tw_reuse` 这类内核参数——后者在 NAT 环境下还有副作用。

## 例子：连接超时与认证超时分开

```java
b.option(ChannelOption.CONNECT_TIMEOUT_MILLIS, 3000);   // 只管 TCP 握手

b.connect(host, port).addListener((ChannelFuture f) -> {
    if (!f.isSuccess()) {
        scheduleReconnect(f.cause());
        return;
    }
    Channel ch = f.channel();
    // 认证超时单独计时：5 秒内没收到认证响应就断开
    ch.pipeline().addLast(new AuthTimeoutHandler(5, TimeUnit.SECONDS));
    ch.writeAndFlush(buildAuthRequest());
});
```

为什么必须分开：这两个超时覆盖的是完全不同的故障。

| 故障 | 表现 | 哪个超时兜住 |
| --- | --- | --- |
| 目标进程挂了 | 连接被 RST | connect 立刻失败 |
| 目标机器网络不通 | SYN 无响应 | `CONNECT_TIMEOUT_MILLIS` |
| **进程活着但卡死** | **TCP 连得上，不回业务响应** | **只有认证超时能发现** |

第三种最危险——它看起来是一条健康连接，会被连接池当成可用的派发出去，然后每个请求都超时。

## 深化：批量建连要退避，而且不能写在 Handler 里

服务重启或网络抖动恢复时，成千上万个客户端会在同一瞬间重连。这个**惊群**能把刚起来的服务再打挂一次，然后触发新一轮重连——形成自激振荡。

三条必须做的：

**① 指数退避 + 随机抖动。** 只有指数退避不够，所有客户端的退避曲线是一样的，它们会整齐地在同一时刻再次重连。必须加抖动把时间打散：

```java
long base = Math.min(MAX_BACKOFF, INITIAL << Math.min(attempt, 10));
long delay = base / 2 + ThreadLocalRandom.current().nextLong(base / 2);
```

**② 首次连接也要分批。** 客户端进程启动时建 1000 条连接，不要一次性发出去，按并发度限流慢慢建。

**③ 这些逻辑不要写在 `ChannelHandler` 里。** 这是最容易做错的结构问题——重连逻辑写在 `channelInactive` 里看起来很顺手，但 Handler 是**连接级**的对象，而重连是**跨连接**的状态（第几次重试、下次什么时候、这个目标还健不健康）。连接断了 Handler 就该被回收，让它持有跨连接状态会同时带来内存泄漏和逻辑错乱。

正确的结构是一个独立的连接管理器：它持有重试次数、退避状态、目标健康度，Handler 只负责在 `channelInactive` 时通知它一声。

> [!TIP] 把最终配置打印到启动日志
> 把 `option` / `childOption` 集中在一个配置类里，启动时打印实际生效的值。线上排查时"到底配了什么"这个问题，不应该靠翻代码回答。

## 常见坑

1. **`TCP_NODELAY` 设在 `option()` 上**
   现象：小包延迟依旧，改了配置毫无变化。
   原因：它作用于监听 Channel，对子连接无效，且不报错。
   修复：改成 `childOption()`。

2. **`SO_BACKLOG` 配了很大却不生效**
   现象：连接洪峰时仍有连接被丢。
   原因：被内核 `somaxconn` 截断。
   修复：`ss -lnt` 看 `Send-Q` 确认实际值，同步调整内核参数。

3. **不设 `CONNECT_TIMEOUT_MILLIS`**
   现象：网络不通时客户端卡 30 秒。
   原因：Netty 默认就是 30 秒。
   修复：内网服务显式设成 1～3 秒。

4. **只有连接超时，没有认证超时**
   现象：对端进程卡死，连接池里全是"可用"的死连接。
   原因：TCP 层正常，业务层无响应。
   修复：加应用层首帧超时 Handler。

5. **重连逻辑写在 Handler 里**
   现象：重试次数错乱，或 Handler 泄漏。
   原因：Handler 是连接级对象，装不下跨连接状态。
   修复：独立的连接管理器持有退避状态。

6. **短连接客户端撞端口耗尽**
   现象：周期性 `Cannot assign requested address`。
   原因：`TIME_WAIT` 占着端口，回收跟不上。
   修复：改长连接池，而不是先去调内核参数。

## 自测题

> [!QUESTION] `option` 和 `childOption` 的区别是什么？设错了会怎样？
> `option` 作用于监听 Channel（或客户端自己的 Channel），`childOption` 作用于服务端 accept 出来的每条子连接。设错不会报错，只会静默失效——`TCP_NODELAY` 写在 `option` 上是最常见的例子。

> [!QUESTION] 为什么 `SO_BACKLOG` 配了 1024 可能只生效 128？
> accept 队列长度取 `min(SO_BACKLOG, net.core.somaxconn)`，老内核的 `somaxconn` 默认是 128。用 `ss -lnt` 的 `Send-Q` 能看到实际生效值。

> [!QUESTION] TCP 建连涉及哪两个内核队列？
> SYN 队列（半连接，收到 SYN 未完成握手，受 `tcp_max_syn_backlog` 限制）和 accept 队列（全连接，握手完成等应用 accept）。

> [!QUESTION] `connect()` 成功代表什么？还差什么？
> 只代表 TCP 三次握手完成。TLS 握手、协议协商、业务认证都在之后，任何一步卡住 TCP 连接看起来都是正常的，所以要单独设认证超时。

> [!QUESTION] 客户端连接数的上限怎么算？
> 按四元组算，对**单个**目标 `ip:port` 受本地 ephemeral 端口范围限制（约 2.8 万～6 万）。连接多个目标端口或绑多个本地 IP 都能成倍提升。

> [!QUESTION] 为什么重连退避必须带随机抖动？
> 纯指数退避下所有客户端的退避曲线相同，会整齐地在同一时刻再次重连，形成惊群并自激振荡。抖动把重连时刻打散。
