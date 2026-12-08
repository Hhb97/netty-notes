---
level: 进阶
tags: [连接池, ChannelPool, FixedChannelPool, 多路复用, 利特尔法则]
summary: 客户端为什么要复用连接、Netty ChannelPool 的获取与归还语义、健康检查与淘汰，以及用利特尔法则算池大小。
---

# 客户端连接池与连接复用

> [!ABSTRACT] 一句话版本
> - 新建一条 TLS 连接要多付 2～3 个 RTT 和一次非对称加密，短连接还会制造 TIME_WAIT、耗尽本地端口；复用连接是客户端性能的第一杠杆。
> - Netty 的 `FixedChannelPool` 提供上限、排队上限和获取超时；`ChannelPoolHandler` 管连接创建与借还回调，`ChannelHealthChecker` 决定借出前是否可用。
> - 借了必须还、只还一次、状态不明的连接先关再还；归还写在结果的 listener 里，而不是成功分支里。
> - 独占式（HTTP/1.1）连接数 ≈ 在途请求数；多路复用（RPC、HTTP/2）靠请求 id 关联，几条连接就够。池大小用利特尔法则 L = λ × W 估算。

## 一、为什么要复用连接：算一笔账

每次新建连接，在第一个请求字节发出前要先付握手：

| 步骤 | 往返次数 | 同机房 RTT 0.5 ms | 跨地域 RTT 30 ms |
| --- | --- | --- | --- |
| TCP 三次握手 | 1 RTT | 0.5 ms | 30 ms |
| TLS 1.2 完整握手 | 2 RTT | 1 ms | 60 ms |
| TLS 1.3 完整握手 | 1 RTT | 0.5 ms | 30 ms |
| 请求 + 响应 | 1 RTT | 0.5 ms | 30 ms |
| **新连接 + TLS 1.2 合计** | 4 RTT | 2 ms | **120 ms** |
| **复用已有连接** | 1 RTT | 0.5 ms | **30 ms** |

跨地域调用时，不复用连接的延迟是复用的 4 倍。除了延迟，还有三笔隐性成本：

1. **CPU**：TLS 握手里的非对称运算（签名、密钥交换）每次在毫秒量级，服务端每秒几千次新建 TLS 连接就能吃掉可观的核数。
2. **慢启动**：新连接的拥塞窗口从初始值（常见 10 个 MSS，约 14 KB）开始，大响应要多走几个 RTT 才能把窗口撑开；复用的热连接没有这个成本。
3. **TIME_WAIT 与端口耗尽**：主动关闭方要在 TIME_WAIT 停留 60 秒（Linux 固定值）。默认本地端口范围 `32768～60999` 共 28232 个，对同一个目标 ip:port，持续短连接的上限约为 28232 / 60 ≈ **470 次 / 秒**；超过就开始报 `Cannot assign requested address`。

结论：除非调用频率极低，客户端都应该持有并复用连接。

## 二、Netty 的 ChannelPool 家族

`io.netty.channel.pool` 包提供了一套轻量的连接池：

| 类型 | 作用 | 要点 |
| --- | --- | --- |
| `ChannelPool` | 接口：`acquire()` / `release(Channel)` / `close()` | 全部异步，返回 Future |
| `SimpleChannelPool` | 无上限池：有空闲就复用，没有就新建 | 默认 LIFO 取空闲连接，没有内置空闲淘汰 |
| `FixedChannelPool` | 在 Simple 之上加 `maxConnections`、`maxPendingAcquires`、获取超时 | 生产首选 |
| `ChannelPoolHandler` | `channelCreated` / `channelAcquired` / `channelReleased` 回调 | `AbstractChannelPoolHandler` 只需实现 `channelCreated` |
| `ChannelHealthChecker` | 借出（及默认在归还）时判断连接是否可用 | 默认 `ChannelHealthChecker.ACTIVE`，即 `isActive()` |
| `ChannelPoolMap` / `AbstractChannelPoolMap` | 按 key（通常是目标地址）懒创建、缓存多个池 | 每个下游地址一个池 |

几个容易误解的语义：

- **池会接管 Bootstrap 的 handler。** 池内部 clone 传入的 Bootstrap，并把 handler 换成自己的初始化器，新连接建立时回调 `channelCreated`。所以 pipeline 要在 `channelCreated` 里装，**不要**在 Bootstrap 上设 handler。
- **`channelCreated` 每条连接只调一次**，`channelAcquired` / `channelReleased` 每次借还都调。
- **FixedChannelPool 的计数与排队在一个 EventLoop 上串行执行**（构造时从 Bootstrap 的 group 里取 `next()`），所以它不需要锁，但这个线程上不能有阻塞操作。
- **超出 `maxPendingAcquires`** 时 acquire 立即失败（`IllegalStateException`）；排队超过 `acquireTimeoutMillis` 时按 `AcquireTimeoutAction` 处理：`FAIL` 让 Future 以超时异常失败，`NEW` 则无视上限新建连接（实际连接数会超过 `maxConnections`，慎用）。
- **默认 `maxPendingAcquires` 是 `Integer.MAX_VALUE`**，等于无限排队。下游变慢时，排队请求会堆在内存里，延迟无限拉长，必须显式设上限。

<figure class="fig">
<svg viewBox="0 0 760 330" class="dg" role="img" aria-label="图 1：FixedChannelPool 的获取与归还生命周期">
<text class="ts" x="380" y="20" text-anchor="middle">acquire：排队 → 取空闲或新建 → 健康检查 → 借出；release：检查 → 回调 → 放回并唤醒排队者</text>
<rect class="b1" x="15" y="40" width="130" height="50" rx="9"/>
<rect class="b" x="165" y="40" width="130" height="50" rx="9"/>
<rect class="b" x="315" y="40" width="130" height="50" rx="9"/>
<rect class="b2" x="465" y="40" width="130" height="50" rx="9"/>
<rect class="b5" x="615" y="40" width="130" height="50" rx="9"/>
<line class="l" x1="145" y1="65" x2="165" y2="65" marker-end="url(#arr)"/>
<line class="l" x1="295" y1="65" x2="315" y2="65" marker-end="url(#arr)"/>
<line class="l" x1="445" y1="65" x2="465" y2="65" marker-end="url(#arr)"/>
<line class="l" x1="595" y1="65" x2="615" y2="65" marker-end="url(#arr)"/>
<text class="ts" x="80" y="56" text-anchor="middle" dominant-baseline="middle">acquire()</text>
<text class="ts" x="80" y="75" text-anchor="middle" dominant-baseline="middle">未达上限直接进入</text>
<text class="ts" x="230" y="56" text-anchor="middle" dominant-baseline="middle">空闲队列出队</text>
<text class="ts" x="230" y="75" text-anchor="middle" dominant-baseline="middle">默认 LIFO</text>
<text class="ts" x="380" y="56" text-anchor="middle" dominant-baseline="middle">健康检查</text>
<text class="ts" x="380" y="75" text-anchor="middle" dominant-baseline="middle">不健康则关闭重取</text>
<text class="ts" x="530" y="56" text-anchor="middle" dominant-baseline="middle">channelAcquired</text>
<text class="ts" x="530" y="75" text-anchor="middle" dominant-baseline="middle">Future 完成</text>
<text class="ts" x="680" y="56" text-anchor="middle" dominant-baseline="middle">业务读写</text>
<text class="ts" x="680" y="75" text-anchor="middle" dominant-baseline="middle">等响应结束</text>
<rect class="b3" x="15" y="130" width="130" height="50" rx="9"/>
<rect class="b" x="165" y="130" width="130" height="50" rx="9"/>
<rect class="b" x="315" y="130" width="130" height="50" rx="9"/>
<line class="ld" x1="80" y1="130" x2="80" y2="90" marker-end="url(#arr)"/>
<line class="l" x1="230" y1="90" x2="230" y2="130" marker-end="url(#arr)"/>
<line class="l" x1="295" y1="155" x2="315" y2="155" marker-end="url(#arr)"/>
<line class="l" x1="445" y1="155" x2="530" y2="90" marker-end="url(#arr)"/>
<text class="ts" x="80" y="146" text-anchor="middle" dominant-baseline="middle">达到 maxConnections</text>
<text class="ts" x="80" y="165" text-anchor="middle" dominant-baseline="middle">进 pending 排队</text>
<text class="ts" x="230" y="146" text-anchor="middle" dominant-baseline="middle">空闲队列为空</text>
<text class="ts" x="230" y="165" text-anchor="middle" dominant-baseline="middle">connect 新连接</text>
<text class="ts" x="380" y="146" text-anchor="middle" dominant-baseline="middle">channelCreated</text>
<text class="ts" x="380" y="165" text-anchor="middle" dominant-baseline="middle">装 pipeline</text>
<rect class="b5" x="615" y="220" width="130" height="50" rx="9"/>
<rect class="b" x="465" y="220" width="130" height="50" rx="9"/>
<rect class="b" x="315" y="220" width="130" height="50" rx="9"/>
<rect class="b2" x="165" y="220" width="130" height="50" rx="9"/>
<line class="la" x1="680" y1="90" x2="680" y2="220" marker-end="url(#arr-a)"/>
<line class="la" x1="615" y1="245" x2="595" y2="245" marker-end="url(#arr-a)"/>
<line class="la" x1="465" y1="245" x2="445" y2="245" marker-end="url(#arr-a)"/>
<line class="la" x1="315" y1="245" x2="295" y2="245" marker-end="url(#arr-a)"/>
<line class="ld" x1="165" y1="245" x2="80" y2="180" marker-end="url(#arr)"/>
<text class="ts" x="680" y="236" text-anchor="middle" dominant-baseline="middle">release(ch)</text>
<text class="ts" x="680" y="255" text-anchor="middle" dominant-baseline="middle">只调一次</text>
<text class="ts" x="530" y="236" text-anchor="middle" dominant-baseline="middle">归还时健康检查</text>
<text class="ts" x="530" y="255" text-anchor="middle" dominant-baseline="middle">不健康不放回</text>
<text class="ts" x="380" y="236" text-anchor="middle" dominant-baseline="middle">channelReleased</text>
<text class="ts" x="380" y="255" text-anchor="middle" dominant-baseline="middle">回调</text>
<text class="ts" x="230" y="236" text-anchor="middle" dominant-baseline="middle">放回空闲队列</text>
<text class="ts" x="230" y="255" text-anchor="middle" dominant-baseline="middle">唤醒排队者</text>
<rect class="bg" x="15" y="292" width="730" height="26" rx="7"/>
<text class="ts" x="380" y="305" text-anchor="middle" dominant-baseline="middle">计数与排队都在池的 EventLoop 上串行执行；漏还一次，池就永久少一个名额</text>
</svg>
<figcaption>图 1：FixedChannelPool 的获取与归还生命周期，上排是借出路径，下排是归还路径</figcaption>
</figure>

按下游地址建池的典型写法：

```java
Bootstrap base = new Bootstrap()
    .group(workerGroup)
    .channel(NioSocketChannel.class)
    .option(ChannelOption.CONNECT_TIMEOUT_MILLIS, 1000)
    .option(ChannelOption.TCP_NODELAY, true);

ChannelPoolMap<InetSocketAddress, FixedChannelPool> pools =
    new AbstractChannelPoolMap<InetSocketAddress, FixedChannelPool>() {
        @Override
        protected FixedChannelPool newPool(InetSocketAddress key) {
            return new FixedChannelPool(
                base.clone().remoteAddress(key),
                new AbstractChannelPoolHandler() {
                    @Override
                    public void channelCreated(Channel ch) {        // 每条新连接只调一次
                        ch.attr(BORN_AT).set(System.nanoTime());
                        ch.pipeline().addLast(new IdleStateHandler(0, 0, 30))
                                     .addLast(new HttpClientCodec())
                                     .addLast(new HttpObjectAggregator(1 << 20))
                                     .addLast(new ClientHandler());
                    }
                },
                HEALTH,                                              // 见第五节
                FixedChannelPool.AcquireTimeoutAction.FAIL,
                100,                                                 // acquireTimeoutMillis
                200,                                                 // maxConnections
                400);                                                // maxPendingAcquires
        }
    };
```

## 三、借了要还：release 的正确姿势

连接池最常见的线上故障不是「池太小」，而是**漏还**：某条错误路径没有 release，名额就永久少一个。`FixedChannelPool` 的计数不会自己恢复，漏到上限后所有 acquire 都排队超时，而 `ss` 里看到的连接其实大部分闲着。

错误写法：

```java
Channel ch = pool.acquire().sync().getNow();   // ① 在 EventLoop 上调用会抛 BlockingOperationException
ch.writeAndFlush(req);
FullHttpResponse resp = waitResponse(ch);      // ② 这里抛异常，下面的 release 永远不会执行
pool.release(ch);
```

正确写法：归还挂在「这次调用的结果」上，无论成功、失败还是超时，都只走一次；状态不明的连接先关再还：

```java
void call(FixedChannelPool pool, FullHttpRequest req, Promise<FullHttpResponse> result) {
    pool.acquire().addListener((Future<Channel> f) -> {
        if (!f.isSuccess()) {                        // 排队超时 / 连接失败
            req.release();
            result.tryFailure(f.cause());
            return;
        }
        Channel ch = f.getNow();
        ch.attr(RESULT).set(result);                 // ClientHandler 收到完整响应时 trySuccess
        ScheduledFuture<?> timeout = ch.eventLoop().schedule(
            () -> result.tryFailure(new TimeoutException("response timeout")), 2, TimeUnit.SECONDS);
        result.addListener(r -> {                    // 唯一的归还点
            timeout.cancel(false);
            if (!r.isSuccess()) {
                ch.close();                          // 可能还有半个响应在路上，不能给下一个人用
            }
            pool.release(ch);                        // 已关闭的连接在归还健康检查时被丢弃
        });
        ch.writeAndFlush(req).addListener((ChannelFutureListener) w -> {
            if (!w.isSuccess()) {
                result.tryFailure(w.cause());
            }
        });
    });
}
```

三个归属要说清：

- **线程**：listener 跑在 Channel 的 EventLoop 上，回调里不能做阻塞操作；业务后续处理交给业务线程池。
- **ByteBuf**：`req` 交给 `writeAndFlush` 后由 Netty 释放；acquire 失败时请求没写出去，要自己 `release()`。响应由 `ClientHandler` 交给 `result` 后，归调用方释放。
- **关连接**：HTTP/1.1 下超时或异常时响应可能只读了一半，这条连接上的字节流已经「错位」，必须关闭；响应头带 `Connection: close` 时也要关闭而不是放回。

`FixedChannelPool` 对同一条连接归还两次时会以 `IllegalArgumentException` 失败（连接上记录的所属池已被清除），这往往说明有两条路径都写了 release。

## 四、独占连接 vs 多路复用连接

<figure class="fig">
<svg viewBox="0 0 760 290" class="dg" role="img" aria-label="图 2：独占连接池与多路复用连接的对比">
<text class="th" x="190" y="26" text-anchor="middle">独占：HTTP/1.1 连接池</text>
<text class="th" x="570" y="26" text-anchor="middle">多路复用：RPC / HTTP/2</text>
<rect class="b1" x="20" y="55" width="100" height="40" rx="8"/>
<rect class="b1" x="20" y="120" width="100" height="40" rx="8"/>
<rect class="b1" x="20" y="185" width="100" height="40" rx="8"/>
<text class="ts" x="70" y="75" text-anchor="middle" dominant-baseline="middle">请求 A</text>
<text class="ts" x="70" y="140" text-anchor="middle" dominant-baseline="middle">请求 B</text>
<text class="ts" x="70" y="205" text-anchor="middle" dominant-baseline="middle">请求 C</text>
<line class="l" x1="120" y1="75" x2="250" y2="75" marker-end="url(#arr)"/>
<line class="l" x1="120" y1="140" x2="250" y2="140" marker-end="url(#arr)"/>
<line class="l" x1="120" y1="205" x2="250" y2="205" marker-end="url(#arr)"/>
<text class="ts" x="185" y="66" text-anchor="middle">conn-1 独占</text>
<text class="ts" x="185" y="131" text-anchor="middle">conn-2 独占</text>
<text class="ts" x="185" y="196" text-anchor="middle">conn-3 独占</text>
<rect class="b2" x="250" y="55" width="110" height="170" rx="9"/>
<text class="ts" x="305" y="130" text-anchor="middle" dominant-baseline="middle">服务端</text>
<text class="ts" x="305" y="150" text-anchor="middle" dominant-baseline="middle">按序响应</text>
<line class="ld" x1="380" y1="45" x2="380" y2="235"/>
<rect class="b1" x="400" y="55" width="90" height="40" rx="8"/>
<rect class="b1" x="400" y="120" width="90" height="40" rx="8"/>
<rect class="b1" x="400" y="185" width="90" height="40" rx="8"/>
<text class="tm" x="445" y="75" text-anchor="middle" dominant-baseline="middle">id=7</text>
<text class="tm" x="445" y="140" text-anchor="middle" dominant-baseline="middle">id=8</text>
<text class="tm" x="445" y="205" text-anchor="middle" dominant-baseline="middle">id=9</text>
<rect class="b3" x="525" y="105" width="100" height="70" rx="9"/>
<text class="ts" x="575" y="125" text-anchor="middle" dominant-baseline="middle">单条连接</text>
<text class="ts" x="575" y="142" text-anchor="middle" dominant-baseline="middle">帧带请求 id</text>
<text class="ts" x="575" y="159" text-anchor="middle" dominant-baseline="middle">3 个同时在途</text>
<line class="la" x1="490" y1="75" x2="525" y2="120" marker-end="url(#arr-a)"/>
<line class="la" x1="490" y1="140" x2="525" y2="140" marker-end="url(#arr-a)"/>
<line class="la" x1="490" y1="205" x2="525" y2="160" marker-end="url(#arr-a)"/>
<rect class="b2" x="650" y="55" width="95" height="170" rx="9"/>
<text class="ts" x="697" y="130" text-anchor="middle" dominant-baseline="middle">服务端</text>
<text class="ts" x="697" y="150" text-anchor="middle" dominant-baseline="middle">乱序响应</text>
<line class="la" x1="625" y1="140" x2="650" y2="140" marker-end="url(#arr-a)"/>
<rect class="bg" x="20" y="250" width="725" height="28" rx="7"/>
<text class="ts" x="382" y="264" text-anchor="middle" dominant-baseline="middle">独占：在途请求数 = 借出连接数 · 多路复用：在途数受流控与带宽限制，响应靠 id 找回 Promise</text>
</svg>
<figcaption>图 2：独占连接一条只承载一个在途请求，多路复用连接用请求 id 关联乱序响应</figcaption>
</figure>

**独占式**（HTTP/1.1）：一条连接同一时刻只能有一个请求在途（pipelining 理论上可行，但队头阻塞和中间件兼容性让它几乎没人用）。所以借出期间连接归调用方独占，响应读完才能还——这正是 `ChannelPool` 的 acquire / release 模型。

**多路复用式**（自定义 RPC、HTTP/2）：请求帧里带 id，响应可以乱序返回，客户端用 `id → Promise` 的表找回调用方。此时连接不需要「借出」，几条长连接轮询或按负载选择即可，`FixedChannelPool` 的独占语义反而不合适。核心是在途表和超时清理：

```java
final class MuxClient {
    private final AtomicLong ids = new AtomicLong();
    private final ConcurrentMap<Long, Promise<Response>> inflight = new ConcurrentHashMap<>();

    Future<Response> call(Channel ch, Request req, long timeoutMs) {
        long id = ids.incrementAndGet();
        Promise<Response> p = ch.eventLoop().newPromise();
        inflight.put(id, p);
        ScheduledFuture<?> t = ch.eventLoop().schedule(() -> {
            if (inflight.remove(id) != null) p.tryFailure(new TimeoutException("rpc " + id));
        }, timeoutMs, TimeUnit.MILLISECONDS);
        p.addListener(f -> t.cancel(false));
        ch.writeAndFlush(req.withId(id)).addListener((ChannelFutureListener) w -> {
            if (!w.isSuccess() && inflight.remove(id) != null) p.tryFailure(w.cause());
        });
        return p;
    }

    void onResponse(Response r) {                  // ClientHandler.channelRead 中调用
        Promise<Response> p = inflight.remove(r.id());
        if (p != null) p.trySuccess(r);            // 已超时被移除的迟到响应直接丢弃
    }
}
```

（`Request` / `Response` 为示意的业务类型。）还要在 `channelInactive` 时让这条连接上所有在途请求立即失败，否则它们只能等超时。完整的 RPC 客户端结构见 [RPC 框架骨架：请求、路由与超时](#/practice/rpc)，HTTP/2 的流与流控见 [HTTP/2：多路复用、流控与 Netty 实现](#/codec/http2)。

| 维度 | 独占连接池 | 多路复用连接 |
| --- | --- | --- |
| 典型协议 | HTTP/1.1、多数数据库协议 | 自定义 RPC、HTTP/2、gRPC |
| 每连接在途数 | 1 | 数十到数百（受流控 / 服务端设置限制） |
| 需要的连接数 | ≈ 峰值在途请求数 | 通常 1～4 条 / 下游实例 |
| 池模型 | acquire / release | 选择连接 + id 关联 |
| 主要风险 | 漏还、池耗尽、连接数爆炸 | 单连接队头阻塞（TCP 层）、单 EventLoop 打满 |
| 慢请求的影响 | 占住一条连接 | 占住一个 id，不阻塞同连接其他请求 |

## 五、预热、空闲淘汰与连接寿命

**预热。** 池是懒创建的，服务刚启动时第一批请求要付全部握手成本，表现为发布后几秒的 p99 尖刺。启动时并发 acquire N 条再全部 release，就能把握手提前到接流量之前。注意 `SimpleChannelPool` / `FixedChannelPool` 都没有「最小空闲数」，预热出来的连接仍会被空闲淘汰回收。

**空闲淘汰。** 下游服务、LB、NAT 都有自己的空闲超时（几十秒到几分钟不等，有的云负载均衡默认 350 秒）。它们静默断掉空闲连接后，客户端第一次复用会收到 RST，日志里是 `Connection reset by peer`。原则是**客户端空闲超时小于链路上任何一跳的空闲超时**：例如下游 60 秒，客户端用 `IdleStateHandler(0, 0, 30)` 在 30 秒无读写时主动关闭。即便如此，「服务端恰好在你发请求的同时关连接」的竞态仍然存在，所以对幂等请求在 RST 时换一条新连接重试一次。

**连接寿命与 DNS。** 连接建好后就绑死在某个 IP 上。下游扩容、迁移或 DNS 切换后，老连接永远不会去新 IP，新实例收不到流量、旧实例下线时一批请求失败。做法：

- 给连接设最大寿命（例如 5 分钟，再加 ±20% 随机抖动避免同时重建），在健康检查里判断；
- 池的 key 用主机名（`InetSocketAddress.createUnresolved`），让 Bootstrap 每次 connect 时重新解析；注意 JVM 自身有 DNS 缓存（`networkaddress.cache.ttl`），Netty 的 `DnsAddressResolverGroup` 则按记录的 TTL 缓存。

```java
static final ChannelHealthChecker HEALTH = ch -> {
    Long born = ch.attr(BORN_AT).get();
    boolean young = born != null && System.nanoTime() - born < lifetimeNanos(ch);
    return ch.eventLoop().newSucceededFuture(ch.isActive() && young);   // 不健康 → 关闭后重取
};
```

（`lifetimeNanos` 返回带抖动的寿命，可在 `channelCreated` 时算好存进 attr。）

> [!WARNING] 归还时不健康 ≠ 被关闭
> 按 4.1 的实现，acquire 时健康检查失败的连接会被池关闭再重取；但 release 时检查失败只是「不放回空闲队列」，连接本身并不会被关闭（以所用版本源码为准）。用寿命做健康检查时，要在 `channelReleased` 里对过期连接主动 `close()`，否则它会游离在池外直到空闲超时；同理 `IdleStateHandler` 只发事件，`ClientHandler` 收到 `IdleStateEvent` 时要自己关闭连接。

心跳与断线重连的细节见 [心跳、重连与连接管理](#/reliability/heartbeat)。

## 六、池多大：利特尔法则

利特尔法则：系统中平均在途数 **L = λ × W**，λ 是到达速率（QPS），W 是平均停留时间（单次调用耗时）。对独占式连接池，L 就是平均需要被借出的连接数。

```text
下游 QPS λ = 8,000/s，平均耗时 W = 12 ms
平均在途 L = 8,000 × 0.012 = 96 条连接
```

但平均值不够用：耗时有长尾，流量有突发。实际取值的思路：

- **maxConnections**：取平均在途的 1.5～2 倍，比如 96 × 2 ≈ **200**。再大也没意义——下游变慢时，更多连接只是把更多请求压到已经过载的下游。
- **maxPendingAcquires**：等于「可接受的排队时长 × QPS」。允许排队 50 ms：8,000 × 0.05 = **400**。超过就快速失败，让上游降级。
- **acquireTimeoutMillis**：小于调用方整体超时的一部分，例如总超时 500 ms 时设 50～100 ms。
- **反推全局连接数**：50 个客户端实例 × 200 = 10,000 条连接打到下游，要确认下游的连接上限和内存扛得住；如果按下游实例建池（10 个实例），每个池的上限应是 200 / 10 = 20。

多路复用时 L 不再决定连接数：96 个在途请求放在 2 条连接上，每条 48 个，远低于常见的每连接并发上限（例如 HTTP/2 服务端常设的 100～250 个并发流）。此时连接数由带宽和 EventLoop 并行度决定，一般取 1～4 条。

## 例子：一个网关调用下游的完整测算

网关通过 HTTP/1.1 调用订单服务（`orders.example.com`，6 个实例，同机房 RTT 0.5 ms），网关 20 个实例。

**流量**：网关总峰值 40,000 QPS，均摊到每个网关实例 2,000 QPS；订单服务平均耗时 15 ms，p99 60 ms。

**平均在途**：每个网关实例 L = 2,000 × 0.015 = **30**。

**突发考虑**：若一段时间内大量请求落在 p99 尾部，在途会接近 2,000 × 0.06 = 120。取 maxConnections = **64**（约平均在途的 2 倍），maxPendingAcquires = 2,000 × 0.05 = **100**，acquire 超时 50 ms。真到 120 在途时，有 64 个在连接上、56 个在排队，排队上限还没到；如果下游持续变慢，超出部分快速失败触发降级，而不是让网关内存里堆满请求。

**按实例分池**：每个网关实例对 6 个订单实例各一个池，每池上限 64 / 6 ≈ **11**，取 12。

**下游视角**：订单服务总连接数最多 20 × 6 × 12 = **1,440**，每个订单实例约 240 条，完全可控。

**握手成本对比**：如果不复用连接、每次新建（同机房、TLS 1.3），每请求多 2 个 RTT ≈ 1 ms，平均耗时 15 ms 变 16 ms，看似不多；但 40,000 次 / 秒的 TLS 握手对订单服务是额外的大量 CPU；网关每个实例对每个订单实例约 2,000 / 6 ≈ 333 次 / 秒短连接，已占到单目标 TIME_WAIT 端口上限（约 470 次 / 秒）的七成，流量再涨 40% 就会撞上端口耗尽。

## 深化：「连接池耗尽」到底耗尽了什么

告警：网关大量 `acquire` 超时，但订单服务 p99 正常、CPU 不高。按以下顺序看：

1. **在途连接数**：`ss -tn state established '( dport = :8080 )' | wc -l` 显示每个池都卡在上限 12 条。
2. **这些连接在干什么**：`ss -tni` 看各连接的 `lastsnd` / `lastrcv`，如果大部分连接已经几十秒没有收发，说明它们**被借出但没人在用**——典型的漏还。
3. **对账借还**：在 `channelAcquired` / `channelReleased` 里各加计数器，二者差值持续增长就坐实了泄漏。较新的 4.1 版本 `FixedChannelPool` 提供 `acquiredChannelCount()`（以所用版本源码为准），可直接导出为指标。
4. **找泄漏路径**：给每次 acquire 记录调用点（采样即可），超过 N 秒未归还的连接打日志。常见元凶：解码异常走了 `exceptionCaught` 但没有完成 result；调用方超时后取消了 Future，却没人归还连接；业务分支提前 `return`。

泄漏速度的估算：错误率 0.01% × 2,000 QPS = 每秒 0.2 次漏还，12 个名额在 60 秒后耗尽——这就是「每次发布后一分钟左右开始报错，重启就好」的典型节奏。修复方式就是第三节的写法：归还挂在 result 上，只有一个出口。

## 常见坑

1. **在 Bootstrap 上设 handler。** 池会替换掉它；pipeline 要在 `ChannelPoolHandler.channelCreated` 里装。
2. **在 EventLoop 线程上 `acquire().sync()`。** 会抛 `BlockingOperationException`；全程用 listener。
3. **只在成功路径 release。** 任何异常路径漏还一次，池就永久少一个名额，最终所有 acquire 超时。
4. **重复 release。** 两条路径都归还，第二次以 `IllegalArgumentException` 失败，说明归还点设计有问题。
5. **把半读状态的连接放回池。** 超时或异常后 HTTP/1.1 连接上的字节流已经错位，下一个借用者会读到上一个请求的响应；先 close 再 release。
6. **`maxPendingAcquires` 用默认值。** 默认无限排队，下游变慢时请求在内存里越堆越多，延迟无上限。
7. **客户端空闲超时大于 LB / 服务端。** 复用到被对端静默关闭的连接，偶发 `Connection reset by peer`。
8. **连接永不过期。** DNS 切换、扩缩容后流量一直打在老 IP 上；设最大寿命并加抖动。
9. **对多路复用协议套独占池。** RPC / HTTP/2 一条连接就能承载大量并发，用 acquire / release 独占只会白白多建连接。

## 自测题

> [!QUESTION] 跨地域 RTT 30 ms，新建 TCP + TLS 1.2 连接再发一个请求，比复用连接多等多久？
> 新连接需要 TCP 1 RTT + TLS 1.2 2 RTT + 请求 1 RTT = 4 RTT = 120 ms，复用只需 1 RTT = 30 ms，多等 90 ms；若用 TLS 1.3 则是 3 RTT = 90 ms，多 60 ms。

> [!QUESTION] 下游 QPS 8000、平均耗时 12 ms，独占式连接池的 maxConnections 和 maxPendingAcquires 怎么取？
> 利特尔法则 L = 8000 × 0.012 = 96 条平均在途，maxConnections 取约 2 倍即 200；可接受排队 50 ms 时，maxPendingAcquires = 8000 × 0.05 = 400，超过就快速失败。

> [!QUESTION] 为什么 release 要写在结果 Promise 的 listener 里，而不是写在收到响应的分支里？
> 因为调用可能因连接失败、写失败、解码异常、超时等多种原因结束，只在成功分支归还会漏掉其他路径，每漏一次池就永久少一个名额。挂在结果 listener 上保证所有结局都只归还一次，失败时还能先 close 再还。

> [!QUESTION] 对短连接客户端，同一目标 ip:port 每秒最多能新建多少连接？为什么？
> 主动关闭方的 TIME_WAIT 在 Linux 上持续 60 秒，默认本地端口范围 32768～60999 共 28232 个，持续速率约 28232 / 60 ≈ 470 次/秒，超过会出现 Cannot assign requested address。

> [!QUESTION] 下游做了 DNS 切换，为什么客户端流量迟迟不迁移？怎么解决？
> 已建立的池化连接绑死在旧 IP 上，永不过期就永远不会重新解析。给连接设最大寿命（如 5 分钟加随机抖动）并在健康检查中淘汰，池的 key 用未解析的主机名让每次 connect 重新解析，同时注意 JVM 与 Netty 解析器的 DNS 缓存 TTL。

> [!QUESTION] RPC 多路复用连接为什么不适合用 FixedChannelPool 的 acquire / release？
> 多路复用连接一条可同时承载几十上百个在途请求，靠请求 id 关联乱序响应；独占式借还会把在途数限制为连接数，白白多建连接。应保持 1～4 条长连接，按轮询或在途数选择，并用 id → Promise 表加超时清理。
