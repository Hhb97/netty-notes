---
level: 进阶
tags: [异常传播, exceptionCaught, 故障定位, 日志]
summary: 异常传播与线上故障定位：exceptionCaught 的处理边界、日志上下文与常见故障模式对照表。
---

# 异常传播与线上故障定位

> [!ABSTRACT] 一句话版本
> - 异常沿 Pipeline 向 tail 传播；某个 Handler 吞掉异常会导致上层永远等不到失败。
> - 日志必须包含连接标识、帧序号、对端地址与最新状态，否则多连接并发时无法定位。
> - 线上大多数 Netty 故障可归为：连接泄漏、写缓冲积压、EventLoop 阻塞、解码错位。

## 一、异常传播路径

```java
@Override
public void exceptionCaught(ChannelHandlerContext ctx, Throwable cause) {
    log.warn("conn={} remote={} seq={}", connId(ctx), ctx.channel().remoteAddress(), seq, cause);
    ctx.close();   // 不确定能否恢复时关闭
}
```

如果某个 Handler 捕获异常后不调用 `ctx.fireExceptionCaught()`，后续 Handler 与业务 Future 都不会感知。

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
<text class="ts" x="252" y="103" text-anchor="middle" dominant-baseline="middle">连接/延迟/写缓冲/解码</text>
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

## 二、四类故障对照

| 现象 | 先查 |
| --- | --- |
| 连接数持续涨 | 关闭路径、等待表泄漏 |
| p99 突然升高 | EventLoop 阻塞、GC 停顿 |
| writable=false 持续 | 慢消费者、下游阻塞 |
| 解码异常频发 | 帧格式不一致、长度字段错误 |

先看指标，再抓日志，最后才改代码。

## 三、日志上下文

每条日志至少带：`channel.id()`、对端地址、协议 seq、当前状态。

用 MDC 把 connId 放进线程上下文，但注意 EventLoop 线程被多个 Channel 共享，必须在每次事件处理时重新设置。

## 四、故障演练

定期模拟：网络抖动、对端突然 RST、慢消费者、TLS 握手失败。

> [!TIP] 看连接数曲线
> 连接数不随流量回落，几乎一定是关闭路径有遗漏。

## 例子：一条有用的异常日志

```text
[conn=7f3a2c11 remote=/10.2.3.4:51234 seq=1892 state=AUTH]
LengthFieldBasedFrameDecoder: frame length 104857600 > max 1048576
→ close channel, notify monitor
```

没有 connId / seq / state 的日志，在多连接并发时几乎无法关联。

## 深化：异常处理的边界

- 可恢复异常（如单帧格式错）可记录后继续；不可恢复异常（帧边界错乱）必须关连接。
- 业务异常不要直接抛到 Pipeline，应转成应用层错误码响应。
- Future 监听器中的异常同样需要记录 cause，否则会被吞掉。

> [!TIP] 先恢复再复盘
> 线上故障时先摘流量、重启或降级，保留堆转储与日志后再查根因。

## 进阶：慢消费者与内存曲线

当写缓冲持续积压时，DirectMemory 会同步上涨。排查顺序：

1. 看 `channel.isWritable()` 的切换频率；
2. 看对端接收窗口与 RTT；
3. 看业务线程是否有锁等待；
4. 最后才考虑调大缓冲。

把「写缓冲字节数」直接做成仪表盘指标，比等到 OOM 再查高效得多。

## 常见坑

1. Handler 吞掉异常不传播
2. 日志没有连接标识
3. 把业务异常直接抛到 Pipeline
4. 连接数不回落却只调大上限
5. 故障后不留现场直接重启

## 自测题

> [!QUESTION] 异常在 Pipeline 中如何传播？
> 沿 inbound 方向向 tail 传播；若某 Handler 捕获后不再 fireExceptionCaught，后续节点与 Future 就感知不到。

> [!QUESTION] 日志至少应包含哪些上下文？
> channel.id、对端地址、协议序号与当前状态；EventLoop 共享时需每次事件重设 MDC。

> [!QUESTION] 连接数持续上涨首先怀疑什么？
> 关闭路径遗漏或等待表泄漏，而不是先调大连接上限。

> [!QUESTION] 哪些异常应该关闭连接？
> 帧边界错乱、TLS 握手失败、协议版本不兼容等不可恢复错误；单帧格式错可按协议约定返回错误码。
