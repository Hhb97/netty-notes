---
level: 进阶
tags: [优雅关闭, shutdownGracefully, 资源回收, 滚动发布]
summary: Netty 优雅关闭：shutdownGracefully 的 quiet period 与 timeout、停止接受新连接、等待在途请求与 Kubernetes 预停钩子。
---

# 优雅关闭与资源回收

> [!ABSTRACT] 一句话版本
> - 直接 `close()` 会立即断开连接，在途请求可能失败；优雅关闭先停止 accept，再等在途完成。
> - `shutdownGracefully(quietPeriod, timeout, unit)` 的两个时间分别控制「静默期」与「最长等待」。
> - 容器环境要在 preStop 中把服务从注册中心摘除后，再触发优雅关闭。

## 一、正确顺序

```java
boss.shutdownGracefully(2, 15, TimeUnit.SECONDS);
worker.shutdownGracefully(2, 15, TimeUnit.SECONDS);
```

Netty 会先停止接受新连接，等待 quiet period 内没有新任务，再在 timeout 内逐步关闭。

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

## 二、在途请求怎么等

Netty 不知道哪些连接上有业务请求。应用层要维护在途计数器：

- 请求进入时 +1，完成或超时时 -1；
- 收到关闭信号后拒绝新请求；
- 在途归零后再关闭 EventLoopGroup。

## 三、容器场景

```text
preStop: 摘流量 → sleep 5s → 触发优雅关闭 → 等待 connection 归零
terminationGracePeriodSeconds > 优雅关闭 timeout
```

若直接杀进程，TCP 连接会 RST，客户端看到的是连接重置而不是有序关闭。

## 四、资源清理清单

- 等待表 / 连接池 / 业务线程池；
- Channel.attr 中持有的业务对象；
- 与外部系统（注册中心、配置中心）的心跳。

> [!CAUTION] 关闭顺序
> 先摘流量，再停业务，最后停 EventLoop；反过来会丢请求。

## 例子：在途计数骨架

```java
AtomicInteger inflight = new AtomicInteger();

void onRequest() {
    if (closing) { reject(); return; }
    inflight.incrementAndGet();
}

void onDone() {
    if (inflight.decrementAndGet() == 0 && closing) {
        boss.shutdownGracefully(2, 15, TimeUnit.SECONDS);
    }
}
```

## 深化：时间参数怎么取

- quiet period 略大于客户端重试间隔，避免误判；常见 1～5 秒。
- timeout 取业务 P99 处理时间的 2～3 倍，但要小于容器 terminationGracePeriod。
- 超时后仍未完成的连接会被强制关闭，要在日志中明确记录。

> [!TIP] 幂等是前提
> 在途请求可能重试，业务侧必须幂等，否则优雅关闭只是「更礼貌地重复处理」。

## 进阶：半关闭与 TCP FIN

TCP 是双工的，FIN 只关闭一个方向。`Channel.close()` 会同时关闭读写；若想「不再写但继续读响应」，可用 `ctx.channel().shutdownOutput()`（部分传输支持）。

这在优雅关闭中很有用：先停止发送新请求，继续读完在途响应，再完全关闭。日志中要记录 FIN 与 RST 的区别，RST 通常意味着异常路径。

## 常见坑

1. 先停 EventLoop 再摘流量
2. 没有在途计数直接关 group
3. terminationGracePeriod 小于关闭 timeout
4. 客户端重试间隔大于 quiet period
5. 关闭时不清理等待表

## 自测题

> [!QUESTION] shutdownGracefully 的两个时间参数是什么？
> quiet period 是静默期，timeout 是最长等待时间；超过 timeout 会强制关闭剩余连接。

> [!QUESTION] 为什么 Netty 不知道在途业务请求？
> Netty 只看到 IO 事件；业务请求边界由应用层定义，需在应用层维护在途计数。

> [!QUESTION] 容器 preStop 应该做什么？
> 先从注册中心摘除流量并等待生效，再触发优雅关闭，确保没有新请求进入。

> [!QUESTION] 为什么关闭顺序很重要？
> 先停 EventLoop 会让新请求直接失败；正确顺序是摘流量、拒绝新请求、等在途完成、再停 IO。
