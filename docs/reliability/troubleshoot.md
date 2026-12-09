---
level: 进阶
tags: [异常传播, exceptionCaught, MDC, 故障定位, 连接数曲线, 日志上下文]
summary: inbound 与 outbound 两条完全不同的异常路径、MDC 在共享 EventLoop 上不清理为什么比不设置更危险、哪些异常该关连接，以及连接数曲线怎么当照妖镜用。
---

# 异常传播与线上故障定位

> [!ABSTRACT] 一句话版本
> - 异常有**两条路**：inbound 异常走 `exceptionCaught` 向 tail 传播，**outbound 异常只让 promise 失败**，两边要分别接住。
> - 某个 Handler 捕获后不调 `fireExceptionCaught()`，后面的 Handler 和统一异常处理就全瞎了。
> - EventLoop 线程被多个 Channel 共享，**MDC 不清理比不设置更危险**——日志会指向一条完全无关的连接。
> - **帧边界错乱必须关连接**，继续读只会错上加错；单帧业务错误应转成错误码响应。
> - 连接数不随流量回落，几乎一定是关闭路径有遗漏，调大上限只是推迟事故。

> [!NOTE] 分工
> 本页讲**异常路径与排障方法**。
> 性能类问题的定位（火焰图、压测）见 [性能瓶颈定位与基准测试](#/perf/benchmark)；内存类见 [内存池、泄漏检测与直接内存](#/perf/memory)；指标埋点见 [指标与可观测](#/reliability/metrics)。

## 一、异常有两条路，不是一条

<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 1：从现象到修复的定位闭环，上下文日志是中间的关键一环">
<text class="ts" x="380" y="24" text-anchor="middle">偶发问题最难，因为它总在没人盯着的时候发生</text>
<rect class="b1" x="25" y="70" width="135" height="46" rx="9"/>
<rect class="b2" x="185" y="70" width="135" height="46" rx="9"/>
<rect class="b3" x="345" y="70" width="140" height="46" rx="9"/>
<rect class="b5" x="510" y="70" width="100" height="46" rx="9"/>
<rect class="b1" x="635" y="70" width="100" height="46" rx="9"/>
<line class="l" x1="160" y1="93" x2="185" y2="93" marker-end="url(#arr)"/>
<line class="l" x1="320" y1="93" x2="345" y2="93" marker-end="url(#arr)"/>
<line class="l" x1="485" y1="93" x2="510" y2="93" marker-end="url(#arr)"/>
<line class="l" x1="610" y1="93" x2="635" y2="93" marker-end="url(#arr)"/>
<text class="ts" x="92" y="84" text-anchor="middle" dominant-baseline="middle">现象</text>
<text class="ts" x="92" y="103" text-anchor="middle" dominant-baseline="middle">指标异常</text>
<text class="ts" x="252" y="84" text-anchor="middle" dominant-baseline="middle">分类</text>
<text class="ts" x="252" y="103" text-anchor="middle" dominant-baseline="middle">连接/延迟/缓冲/解码</text>
<text class="ts" x="415" y="84" text-anchor="middle" dominant-baseline="middle">上下文</text>
<text class="ts" x="415" y="103" text-anchor="middle" dominant-baseline="middle">connId/seq/状态</text>
<text class="ts" x="560" y="84" text-anchor="middle" dominant-baseline="middle">定位</text>
<text class="ts" x="560" y="103" text-anchor="middle" dominant-baseline="middle">日志+火焰图</text>
<text class="ts" x="685" y="84" text-anchor="middle" dominant-baseline="middle">修复</text>
<text class="ts" x="685" y="103" text-anchor="middle" dominant-baseline="middle">单点验证</text>
<rect class="bg" x="20" y="178" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="190" text-anchor="middle" dominant-baseline="middle">异常不要吞 · 日志带上下文 · 连接数曲线是照妖镜</text>
</svg>
<figcaption>图 1：从现象到修复的定位闭环，上下文日志是中间的关键一环</figcaption>
</figure>

| 异常来源 | 传播方式 | 怎么接 |
| --- | --- | --- |
| inbound（解码、业务处理） | 沿 Pipeline 向 tail 传播，逐个经过 `exceptionCaught` | 在最后一个 Handler 统一处理 |
| **outbound（写出、编码）** | **让对应的 `ChannelPromise` 失败** | **给写操作加 listener** |
| Future / Promise 监听器内部 | 不会传播到任何地方 | 监听器里自己 try-catch |

第二行是最常见的盲区——**只实现 `exceptionCaught` 的服务，对写失败是完全无感的**（详见 [Pipeline 与责任链](#/core/pipeline)）。把两条路汇到一处的办法是给写操作挂一个监听器：

```java
ctx.writeAndFlush(msg).addListener(ChannelFutureListener.FIRE_EXCEPTION_ON_FAILURE);
```

第三行同样容易漏：监听器里抛出的异常既不走 `exceptionCaught`，也不会让任何 future 失败，它会被 Netty 记一条日志然后吞掉。监听器里的逻辑要自己兜住。

```java
@Override
public void exceptionCaught(ChannelHandlerContext ctx, Throwable cause) {
    if (isExpected(cause)) {                     // 对端 RST 这类噪音
        log.debug("conn={} closed by peer", connId(ctx));
    } else {
        log.warn("conn={} remote={} seq={} state={}",
                 connId(ctx), ctx.channel().remoteAddress(), seq, state, cause);
    }
    ctx.close();
}
```

**捕获之后如果不打算彻底处理，必须调 `ctx.fireExceptionCaught(cause)` 往下传**，否则后面的统一异常处理 Handler 什么都收不到。

## 二、哪些异常该关连接

判断标准只有一条：**连接上的状态还可不可信**。

| 异常 | 状态还可信吗 | 处理 |
| --- | --- | --- |
| `TooLongFrameException` / `CorruptedFrameException` | ❌ 帧边界已错乱 | **必须关** |
| TLS 握手失败 | ❌ 连接没建立起来 | 关 |
| 协议版本不兼容 | ❌ 后续都解不了 | 关 |
| 业务校验失败（参数非法） | ✅ 只是这一条消息的问题 | **返回错误码，不关** |
| `IOException: Connection reset by peer` | 连接已经没了 | 清理资源，日志降级 |

最容易做错的是第四行：业务异常直接抛进 Pipeline，然后被统一异常处理关掉连接。结果是一个用户传了个非法参数，整条长连接被断开，客户端重连——这在推送类服务里会放大成明显的抖动。

**业务异常应该在业务 Handler 内部转成错误码响应**，不要让它逃逸到 `exceptionCaught`。

> [!NOTE] `Connection reset by peer` 是噪音还是故障
> 它本身不说明问题——客户端正常退出、移动端切网、滚动发布都会产生。该做的是**和连接数、错误率一起看**：平时有个稳定的底噪很正常，突然翻倍才值得查。单独给它配告警只会制造噪音。

## 三、日志上下文与 MDC 的陷阱

没有连接标识的日志，在成千上万条并发连接下基本不可用。每条至少要带：`channel.id()`、对端地址、协议 seq、连接状态。

用 MDC 可以避免每行都手写这些字段，但在 Netty 里有个坑：**一条 EventLoop 线程轮流处理很多 Channel**。

<figure class="fig">
<svg viewBox="0 0 760 250" class="dg" role="img" aria-label="图 2：共享 EventLoop 上不清理 MDC 会让日志指向错误的连接">
<text class="th" x="380" y="34" text-anchor="middle">一条 EventLoop 线程轮流处理多个 Channel</text>
<rect class="b2" x="40" y="60" width="210" height="60" rx="9"/>
<text class="tb" x="145" y="82" text-anchor="middle" dominant-baseline="middle">处理 ch-A</text>
<text class="tm" x="145" y="104" text-anchor="middle" dominant-baseline="middle">MDC.put(connId, A)</text>
<line class="l" x1="250" y1="90" x2="275" y2="90" marker-end="url(#arr)"/>
<rect class="b3" x="275" y="60" width="210" height="60" rx="9"/>
<text class="tb" x="380" y="82" text-anchor="middle" dominant-baseline="middle">处理 ch-B</text>
<text class="ts" x="380" y="104" text-anchor="middle" dominant-baseline="middle">忘了 put，也没 clear</text>
<line class="la" x1="485" y1="90" x2="510" y2="90" marker-end="url(#arr-a)"/>
<rect class="b4" x="510" y="60" width="210" height="60" rx="9"/>
<text class="tb" x="615" y="82" text-anchor="middle" dominant-baseline="middle">日志输出</text>
<text class="ta" x="615" y="104" text-anchor="middle" dominant-baseline="middle">connId=A（错的）</text>
<rect class="bg" x="40" y="150" width="680" height="80" rx="9"/>
<text class="tb" x="380" y="172" text-anchor="middle" dominant-baseline="middle">正确做法：每次事件 put，finally 里 clear</text>
<text class="tm" x="380" y="196" text-anchor="middle" dominant-baseline="middle">try { MDC.put(...); ... } finally { MDC.clear(); }</text>
<text class="ts" x="380" y="218" text-anchor="middle" dominant-baseline="middle">不清理比不设置更危险——日志会指向完全无关的连接</text>
</svg>
<figcaption>图 2：线程复用下的 MDC 残留，会把排查引向一条毫不相干的连接</figcaption>
</figure>

**不清理比不设置更危险。** 不设置的话日志里没有 connId，你知道自己缺信息；残留的话日志里有一个**看起来很可信但完全错误**的 connId，排查会被带到另一条连接上，可能浪费几个小时。

```java
@Override
public void channelRead(ChannelHandlerContext ctx, Object msg) {
    MDC.put("connId", connId(ctx));
    try {
        ctx.fireChannelRead(msg);
    } finally {
        MDC.clear();                 // 必须清，而且要在 finally 里
    }
}
```

还有一点：**业务线程池里的日志不会自动带上 MDC**。任务被投递到别的线程后，MDC 不会跟着走。需要的话要在投递时显式捕获再在任务里恢复。

## 四、四类故障的首查项

| 现象 | 先查什么 | 不要先做什么 |
| --- | --- | --- |
| 连接数持续上涨 | 关闭路径、等待表、`handlerRemoved` | 不要先调大连接上限 |
| p99 突然升高 | EventLoop 是否被阻塞、GC 日志 | 不要先加线程 |
| `isWritable` 长期 false | 慢消费者、下游阻塞 | 不要先调大水位线 |
| 解码异常频发 | 两端帧格式是否一致、版本是否错配 | 不要先调大 `maxFrameLength` |

右边那列是重点——这四种"先做的事"都能让现象**暂时缓解**，于是问题被掩盖，几天后以更大的规模回来。

## 例子：一条有用的异常日志

```text
[conn=7f3a2c11 remote=/10.2.3.4:51234 seq=1892 state=AUTHENTICATED]
TooLongFrameException: frame length 104857600 exceeds max 1048576
  first 16 bytes: CA FE 06 40 00 00 00 00 48 54 54 50 2F 31 2E 31
→ closing channel
```

对比一下没有上下文的版本：

```text
TooLongFrameException: frame length 104857600 exceeds max 1048576
```

第一条能直接得出结论：`48 54 54 50` 是 `HTTP` 的 ASCII——有人把 HTTP 请求发到了这个二进制协议端口上，大概率是健康检查或端口扫描配错了。第二条只能告诉你"有人发了个超大帧"，然后就没有然后了。

**把出错时的前若干字节 hex dump 出来**，是协议类问题最高效的一条日志。用 `ByteBufUtil.hexDump(buf, 0, Math.min(16, buf.readableBytes()))`，注意限制长度，别把整帧打进日志。

## 深化：连接数曲线是照妖镜

如果只能留一个指标，我会选**当前连接数**。原因是它能同时暴露好几类问题，而且非常直观：

**① 连接数不随流量回落 → 关闭路径有遗漏。** 夜间流量降到白天的 10%，连接数只降了 20%，说明有连接断开了但资源没被回收。常见位置是：`channelInactive` 里清理（而非 `handlerRemoved`，见 [Handler 生命周期](#/core/handler-lifecycle)）、外部 Map 没摘除、等待表没清。

**② 连接数阶梯式上涨 → 客户端在重连风暴中。** 每次服务抖动都新增一批连不上也不放弃的连接。查客户端的退避逻辑。

**③ 连接数正常但 fd 在涨 → 泄漏的不是 Channel。** 可能是文件、是下游连接池、是 epoll 实例。`lsof -p <pid>` 按类型统计一下就知道。

**④ 单个 EventLoop 上的连接数严重不均 → 分布问题。** 加线程没用，见 [Reactor 线程模型](#/core/reactor)。

所以连接数要**分维度埋**，至少按 EventLoop 线程和连接状态两个维度拆开。一个全局总数只能告诉你"有问题"，拆开之后才能告诉你"问题在哪"。

> [!TIP] 先恢复，再复盘
> 线上故障时顺序是：摘流量 → 保留现场（堆转储、`jstack`、最近日志）→ 重启或降级 → 事后查根因。直接重启最快，但现场也就没了，同一个问题会以同样的方式再来一次。

## 常见坑

1. **Handler 吞掉异常不传播**
   现象：统一异常处理形同虚设，故障无日志。
   原因：捕获后没调 `fireExceptionCaught`。
   修复：不彻底处理就往下传。

2. **只接 `exceptionCaught`，不管写失败**
   现象：消息丢失但服务端零错误日志。
   原因：outbound 异常只让 promise 失败。
   修复：写操作挂 `FIRE_EXCEPTION_ON_FAILURE` 或自定义 listener。

3. **MDC 不清理**
   现象：日志里的 connId 指向一条无关的连接。
   原因：EventLoop 线程被多个 Channel 共享。
   修复：`try/finally` 里 `MDC.clear()`。

4. **业务异常抛进 Pipeline**
   现象：一个非法参数把整条长连接断掉。
   原因：被统一异常处理当成不可恢复错误。
   修复：业务异常在 Handler 内转成错误码响应。

5. **连接数涨就调大上限**
   现象：问题推迟几天后以更大规模回来。
   原因：掩盖了关闭路径的遗漏。
   修复：先查连接数和流量曲线是否同步回落。

6. **故障后直接重启不留现场**
   现象：同一个问题反复出现，每次都查不到根因。
   原因：重启清掉了所有线索。
   修复：先 `jstack` + 堆转储 + 拉日志，再重启。

## 自测题

> [!QUESTION] inbound 和 outbound 的异常分别怎么传播？
> inbound 异常沿 Pipeline 向 tail 传播，逐个经过 `exceptionCaught`；outbound 异常不走这条路，而是让对应的 `ChannelPromise` 失败。只实现 `exceptionCaught` 的服务对写失败完全无感。

> [!QUESTION] 为什么 MDC 不清理比不设置更危险？
> 不设置时日志里没有 connId，你知道自己缺信息；残留时日志里有一个看起来可信但完全错误的 connId，会把排查引向另一条连接。EventLoop 线程被多个 Channel 共享，必须在 finally 里 clear。

> [!QUESTION] 哪些异常必须关连接？哪些不该？
> 帧边界错乱（`TooLongFrameException` / `CorruptedFrameException`）、TLS 握手失败、协议版本不兼容必须关，因为连接状态已不可信；业务校验失败只是单条消息的问题，应转成错误码响应。

> [!QUESTION] 连接数不随流量回落说明什么？
> 关闭路径有遗漏——连接断了但资源没回收。常见位置是清理写在了 `channelInactive` 而非 `handlerRemoved`、外部 Map 没摘除、等待表没清。调大连接上限只会推迟事故。

> [!QUESTION] 异常日志里为什么要 hex dump 前几个字节？
> 协议类问题靠它能一眼定位。比如看到 `48 54 54 50` 就知道有人把 HTTP 请求发到了二进制协议端口上。注意限制长度，别把整帧打进日志。

> [!QUESTION] 线上故障的处理顺序是什么？
> 摘流量 → 保留现场（堆转储、jstack、日志）→ 重启或降级 → 事后查根因。直接重启最快但会清掉所有线索，同一个问题会再来一次。
