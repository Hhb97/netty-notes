---
level: 进阶
tags: [优雅关闭, shutdownGracefully, quiet period, preStop, 半关闭, FIN]
summary: quiet period 的重置语义、Netty 为什么不知道什么叫"在途请求"、容器里摘流量和 SIGTERM 并行带来的窗口，以及 FIN 与 RST 在日志里的区别。
---

# 优雅关闭与资源回收

> [!ABSTRACT] 一句话版本
> - `shutdownGracefully(quiet, timeout)` 的 **quiet period 会被新任务重置**，不是固定等待那么久。
> - **Netty 不知道什么是"一个业务请求"**，在途计数必须由应用层自己维护。
> - 容器里**摘流量和 SIGTERM 是并行发生的**，`preStop` 睡一会儿不是迷信，是在等摘流量生效。
> - 顺序永远是：**摘流量 → 拒绝新请求 → 等在途归零 → 关 EventLoop**，反过来一定丢请求。
> - 客户端看到 **FIN 是有序关闭，RST 是异常**，日志里要能区分这两者。

> [!NOTE] 分工
> 本页讲**关闭流程与资源回收**。
> 连接断开后 Handler 里的状态清理见 [Handler 生命周期](#/core/handler-lifecycle)；客户端侧的重连行为见 [心跳、重连与连接管理](#/reliability/heartbeat)。

## 一、关闭顺序

<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 1：优雅关闭的顺序，先对外摘流量再对内容错">
<text class="ts" x="380" y="24" text-anchor="middle">优雅关闭是协议问题，也是发布流程问题</text>
<rect class="b1" x="25" y="70" width="135" height="46" rx="9"/>
<rect class="b2" x="185" y="70" width="135" height="46" rx="9"/>
<rect class="b3" x="345" y="70" width="140" height="46" rx="9"/>
<rect class="b5" x="510" y="70" width="100" height="46" rx="9"/>
<rect class="b1" x="635" y="70" width="100" height="46" rx="9"/>
<line class="l" x1="160" y1="93" x2="185" y2="93" marker-end="url(#arr)"/>
<line class="l" x1="320" y1="93" x2="345" y2="93" marker-end="url(#arr)"/>
<line class="l" x1="485" y1="93" x2="510" y2="93" marker-end="url(#arr)"/>
<line class="l" x1="610" y1="93" x2="635" y2="93" marker-end="url(#arr)"/>
<text class="ts" x="92" y="84" text-anchor="middle" dominant-baseline="middle">收到停服信号</text>
<text class="ts" x="92" y="103" text-anchor="middle" dominant-baseline="middle">SIGTERM</text>
<text class="ts" x="252" y="84" text-anchor="middle" dominant-baseline="middle">摘流量</text>
<text class="ts" x="252" y="103" text-anchor="middle" dominant-baseline="middle">注册中心</text>
<text class="ts" x="415" y="84" text-anchor="middle" dominant-baseline="middle">拒绝新请求</text>
<text class="ts" x="415" y="103" text-anchor="middle" dominant-baseline="middle">等待在途归零</text>
<text class="ts" x="560" y="84" text-anchor="middle" dominant-baseline="middle">graceful</text>
<text class="ts" x="560" y="103" text-anchor="middle" dominant-baseline="middle">quiet + timeout</text>
<text class="ts" x="685" y="84" text-anchor="middle" dominant-baseline="middle">进程退出</text>
<text class="ts" x="685" y="103" text-anchor="middle" dominant-baseline="middle">连接有序关闭</text>
<rect class="bg" x="20" y="178" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="190" text-anchor="middle" dominant-baseline="middle">preStop · 在途计数 · quiet period · timeout</text>
</svg>
<figcaption>图 1：优雅关闭的顺序，先对外摘流量再对内容错</figcaption>
</figure>

```java
// 1. 先关监听，不再 accept 新连接
serverChannel.close().sync();

// 2. 等在途业务请求处理完（应用层自己的事，见第三节）
awaitInflightZero(30, TimeUnit.SECONDS);

// 3. 最后关线程组：boss 在前，worker 在后
boss.shutdownGracefully(2, 15, TimeUnit.SECONDS);
worker.shutdownGracefully(2, 15, TimeUnit.SECONDS);
```

顺序反了的后果很直接：先关 EventLoop，那些已经收到、还没处理完的请求会连同连接一起被强制中断，客户端看到的是连接重置。

## 二、quiet period 不是固定等待

`shutdownGracefully(quietPeriod, timeout, unit)` 的两个参数经常被理解成"先等 quiet 秒，最多等 timeout 秒"，实际语义是：

- **quiet period 是一个会被重置的静默计时器**。只要期间有新任务被提交到这个 EventLoopGroup，计时就**重新开始**；
- 连续 `quietPeriod` 没有任何新任务，才真正开始关闭；
- 无论如何，到了 `timeout` 就强制关闭。

无参的 `shutdownGracefully()` 默认是 **2 秒 quiet、15 秒 timeout**。

这个重置语义的实际影响是：**只要还有流量进来，quiet period 就永远不会走完**，最终一定是被 timeout 兜底强制关闭的。所以它不能替代"等在途请求处理完"——摘流量没做干净的话，quiet period 只是在陪跑。

参数怎么取：

| 参数 | 取值依据 |
| --- | --- |
| quiet period | 1～5 秒。略大于客户端的重试间隔，避免刚静默就又被打断 |
| timeout | 业务 p99 处理时间的 2～3 倍 |
| 容器 `terminationGracePeriodSeconds` | **必须大于** preStop 时长 + 整个关闭流程耗时 |

最后一行最容易配错：容器的宽限期到了，kubelet 会直接发 `SIGKILL`，你的优雅关闭做到一半就被砍了。

## 三、Netty 不知道什么是"在途请求"

Netty 的视野里只有 I/O 事件：连接建立、数据到达、数据写出。**"一个业务请求从开始到完成"这个概念，是你的协议定义的，框架看不见。**

所以在途计数必须自己维护：

```java
private final AtomicInteger inflight = new AtomicInteger();
private volatile boolean closing = false;

public void onRequest(ChannelHandlerContext ctx, Request req) {
    if (closing) {
        ctx.writeAndFlush(Response.serviceClosing(req.seq()));   // 明确拒绝
        return;
    }
    inflight.incrementAndGet();
    process(req).addListener(f -> {
        if (inflight.decrementAndGet() == 0 && closing) {
            inflightZero.trySuccess(null);      // 唤醒关闭流程
        }
    });
}
```

两个细节：

1. **拒绝要给明确响应**，别直接 close。客户端收到一个"服务正在关闭"的错误码，可以立刻换一台重试；连接被莫名重置则要等超时。
2. **减一要写在完成回调的 finally 语义里**。异常路径上漏减，计数永远归不了零，关闭流程就会一直卡到 timeout。

## 四、容器里的时序陷阱

<figure class="fig">
<svg viewBox="0 0 760 260" class="dg" role="img" aria-label="图 2：摘流量与 SIGTERM 并行发生，preStop 用来覆盖这段窗口">
<text class="th" x="380" y="34" text-anchor="middle">preStop 的作用是等摘流量生效</text>
<text class="ts" x="40" y="79">控制面</text>
<rect class="b3" x="150" y="64" width="300" height="30" rx="7"/>
<text class="ts" x="300" y="79" text-anchor="middle" dominant-baseline="middle">Endpoint 摘除 → kube-proxy 同步</text>
<text class="ts" x="470" y="79">之后才不会有新请求</text>
<text class="ts" x="40" y="129">Pod 内</text>
<rect class="b1" x="150" y="114" width="300" height="30" rx="7"/>
<text class="ts" x="300" y="129" text-anchor="middle" dominant-baseline="middle">preStop: sleep 5s</text>
<rect class="b4" x="460" y="114" width="240" height="30" rx="7"/>
<text class="ts" x="580" y="129" text-anchor="middle" dominant-baseline="middle">SIGTERM → 优雅关闭</text>
<line class="ld" x1="452" y1="56" x2="452" y2="152"/>
<text class="ta" x="380" y="178" text-anchor="middle">两条轨道并行——preStop 不睡够，SIGTERM 会先到</text>
<rect class="bg" x="40" y="196" width="680" height="48" rx="9"/>
<text class="ts" x="380" y="216" text-anchor="middle" dominant-baseline="middle">此时新请求还在进来，而服务已开始关闭 → 连接重置</text>
<text class="ts" x="380" y="236" text-anchor="middle" dominant-baseline="middle">terminationGracePeriodSeconds 必须大于 preStop + 关闭耗时</text>
</svg>
<figcaption>图 2：摘流量不是瞬时的，preStop 睡的那几秒就是在等它生效</figcaption>
</figure>

这是容器环境里最反直觉的一点：**Pod 被标记为 Terminating 之后，摘除 Endpoint 和执行 preStop/发 SIGTERM 是两条并行的轨道**。

控制面这边要把 Endpoint 的变更推给所有节点的 kube-proxy、Ingress、以及各种服务发现的客户端缓存——这需要时间，而且**时长不确定**，通常几百毫秒到几秒。在这段时间里，流量还在往这个 Pod 上打。

而 Pod 这边，如果没有 `preStop`，`SIGTERM` 会立刻到达，服务马上开始拒绝新请求。两件事一撞，就出现了"服务已经在关闭，但流量还在进来"的窗口。

```yaml
lifecycle:
  preStop:
    exec:
      command: ["sh", "-c", "sleep 5"]      # 纯粹用来等摘流量生效
terminationGracePeriodSeconds: 60           # > 5s + 优雅关闭耗时
```

`sleep 5` 看起来很土，但它确实是最可靠的做法——因为**你没有办法知道摘流量什么时候真的生效了**。注册中心（Nacos / Eureka / Consul）的客户端缓存同样有这个问题，而且刷新间隔往往更长，preStop 要睡得更久。

> [!CAUTION] 直接 `kill -9` 等于全部客户端收到 RST
> 容器被 `SIGKILL` 时，内核会对所有连接发 RST。客户端看到的不是有序关闭，而是"连接被重置"——重试逻辑、错误日志、监控告警全都会被触发。`terminationGracePeriodSeconds` 配得太小就会走到这一步。

## 五、资源清理清单

EventLoopGroup 关掉不等于干净了。这些是 Netty 不会帮你管的：

- **等待表**：`pending` Map 里未完成的 Promise，要全部失败掉并释放其中的 `ByteBuf`；
- **业务线程池**：单独 `shutdown()` 并 `awaitTermination()`；
- **连接池**：客户端侧持有的到下游的连接，要逐个优雅关闭；
- **`Channel.attr()` 里的业务对象**：随 Channel 回收，但如果它们被外部集合引用就不会（见 [Handler 生命周期](#/core/handler-lifecycle)）；
- **与外部系统的心跳**：注册中心、配置中心的续约线程。

## 例子：完整的关闭流程骨架

```java
public void shutdown() throws Exception {
    closing = true;                                  // ① 开始拒绝新请求

    serverChannel.close().sync();                    // ② 不再 accept

    if (!awaitInflightZero(30, TimeUnit.SECONDS)) {  // ③ 等在途归零
        log.warn("shutdown timeout, {} requests still inflight", inflight.get());
    }

    bizExecutor.shutdown();                          // ④ 业务线程池
    bizExecutor.awaitTermination(10, TimeUnit.SECONDS);

    drainPendingPromises();                          // ⑤ 等待表全部失败掉

    Future<?> b = boss.shutdownGracefully(2, 15, TimeUnit.SECONDS);
    Future<?> w = worker.shutdownGracefully(2, 15, TimeUnit.SECONDS);
    b.sync();                                        // ⑥ 最后关 IO
    w.sync();
}
```

③ 那一步的 `if` 很重要：**超时了要把还剩多少在途请求打进日志**。没有这行，你永远不知道自己的 timeout 配得够不够——线上每次发布都在强制关闭，但表面上一切正常。

## 深化：FIN 与 RST，以及半关闭

TCP 是双工的，一个方向的关闭不影响另一个方向。这给了优雅关闭一个更精细的选项。

**`Channel.close()` 同时关闭两个方向。** 调用后发出 FIN，并且不再接收数据。

**`shutdownOutput()` 只关写方向。** 发出 FIN 告诉对端"我不会再发了"，但**仍然可以继续读**对端发来的数据。这正是客户端侧优雅关闭想要的语义：停止发新请求，但要把在途响应读完。

```java
// 客户端优雅关闭：先停写，读完在途响应再彻底关
ch.shutdownOutput().addListener(f ->
    ch.closeFuture().addListener(g -> releaseResources()));
```

服务端要支持这个，需要开启半关闭，否则收到 FIN 就直接把连接关了：

```java
b.childOption(ChannelOption.ALLOW_HALF_CLOSURE, true);
```

开启后，收到对端 FIN 时触发的是 `ChannelInputShutdownEvent` 而不是 `channelInactive`——服务端可以在这个事件里把剩下的响应写完再关闭。

**日志里一定要能区分 FIN 和 RST**，它们的含义完全不同：

| 现象 | 含义 | 该怎么处理 |
| --- | --- | --- |
| 收到 FIN，`channelInactive` 正常触发 | 对端有序关闭 | 正常路径，info 级日志 |
| `IOException: Connection reset by peer` | 对端 RST——进程崩了、被 kill -9、或中间设备重置 | 异常路径，要告警 |
| 本端写出时报 `Broken pipe` | 对端已关闭却还在写 | 检查自己的连接状态机 |

把这三类混在一个 `exceptionCaught` 分支里打同样的日志，是发布期最常见的"告警噪音"来源——正常滚动发布产生的大量 FIN 会和真实故障的 RST 混在一起，然后所有人学会忽略这类告警。

> [!TIP] 幂等是优雅关闭的前提
> 在途请求超时后客户端会重试。如果业务不幂等，优雅关闭只是让重复处理发生得"更礼貌"一些。先确认幂等，再谈关闭流程。

## 常见坑

1. **先关 EventLoop 再摘流量**
   现象：发布期间大量请求失败。
   原因：新请求打到一个已经没有 I/O 线程的进程上。
   修复：严格按摘流量 → 拒绝 → 等在途 → 关 IO 的顺序。

2. **没有在途计数就直接关**
   现象：发布时丢请求，但日志里看不出来。
   原因：Netty 不知道业务请求的边界。
   修复：应用层维护计数，并在超时时打印剩余数量。

3. **容器没配 `preStop`**
   现象：每次发布都有一小批连接重置。
   原因：摘流量和 SIGTERM 并行，存在窗口。
   修复：`preStop` 睡几秒等摘流量生效。

4. **`terminationGracePeriodSeconds` 太小**
   现象：优雅关闭做到一半进程被 SIGKILL，客户端收到 RST。
   原因：宽限期小于 preStop + 关闭耗时。
   修复：按实际耗时放大后再加余量。

5. **拒绝新请求时直接 close**
   现象：客户端重试慢，错误表现为超时而非明确失败。
   原因：没给出可识别的错误响应。
   修复：返回"服务正在关闭"的错误码，让客户端立刻换一台。

6. **FIN 和 RST 打同样的日志**
   现象：发布期告警风暴，久而久之没人看。
   原因：正常关闭和异常重置混在一起。
   修复：分开统计，只对 RST 告警。

## 自测题

> [!QUESTION] `shutdownGracefully` 的 quiet period 是固定等待吗？
> 不是。它是一个会被重置的静默计时器——期间有新任务提交就重新开始计时。所以只要还有流量进来，最终一定是被 timeout 强制关闭的。

> [!QUESTION] 为什么 Netty 不能替你等在途请求处理完？
> Netty 只看到 I/O 事件，"一个业务请求从开始到完成"是协议层面的概念，框架看不见。必须由应用层维护在途计数。

> [!QUESTION] 容器里为什么需要 preStop 睡几秒？
> 因为摘除 Endpoint 和发送 SIGTERM 是并行的，而摘流量要推送到所有节点的 kube-proxy 和各种客户端缓存，耗时不确定。不睡的话会出现"服务已开始关闭但流量还在进来"的窗口。

> [!QUESTION] `close()` 和 `shutdownOutput()` 有什么区别？
> `close()` 同时关闭读写两个方向；`shutdownOutput()` 只发 FIN 关闭写方向，仍可继续读对端数据。后者适合客户端"停止发新请求但读完在途响应"。服务端要配合需开启 `ALLOW_HALF_CLOSURE`。

> [!QUESTION] 日志里 FIN 和 RST 为什么必须分开？
> FIN 是对端有序关闭，属正常路径；RST 意味着进程崩溃、被 kill -9 或中间设备重置，属异常。混在一起会让滚动发布产生的大量正常关闭淹没真实故障，最终导致告警被忽略。

> [!QUESTION] 在途计数超时后应该做什么？
> 强制关闭，但**必须把剩余在途数量打进日志**。否则无法判断 timeout 配得够不够，可能每次发布都在强制关闭而表面看起来一切正常。
