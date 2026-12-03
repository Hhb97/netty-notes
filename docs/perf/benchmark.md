---
level: 进阶
tags: [基准测试, 火焰图, p99, 瓶颈定位]
summary: Netty 性能瓶颈定位：区分 CPU、 syscall、锁竞争与 GC，使用 async-profiler 与正确压测方法得到可信数据。
---

# 性能瓶颈定位与基准测试

> [!ABSTRACT] 一句话版本
> - 压测前先固定机器、JDK、参数与数据量；否则结果不可比较。
> - 「QPS 上不去」要先分清是 CPU 打满、syscall 多、锁竞争还是下游慢。
> - 延迟看 p99/p999，平均值会掩盖尾部问题。

## 一、压测的三条纪律

- 预热足够时间，让 JIT 与内存池进入稳定状态；
- 施压端与服务端分离，避免互相抢 CPU；
- 记录每次测试的配置快照（JDK、参数、Netty 版本、连接数）。

<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 1：从指标到火焰图再到单点改动的定位闭环">
<text class="ts" x="380" y="24" text-anchor="middle">没有基线的优化就是猜测</text>
<rect class="b1" x="25" y="70" width="140" height="46" rx="9"/>
<rect class="b2" x="190" y="70" width="140" height="46" rx="9"/>
<rect class="b3" x="355" y="70" width="140" height="46" rx="9"/>
<rect class="b5" x="520" y="70" width="100" height="46" rx="9"/>
<rect class="b1" x="645" y="70" width="90" height="46" rx="9"/>
<line class="l" x1="165" y1="93" x2="190" y2="93" marker-end="url(#arr)"/>
<line class="l" x1="330" y1="93" x2="355" y2="93" marker-end="url(#arr)"/>
<line class="l" x1="495" y1="93" x2="520" y2="93" marker-end="url(#arr)"/>
<line class="l" x1="620" y1="93" x2="645" y2="93" marker-end="url(#arr)"/>
<text class="ts" x="95" y="84" text-anchor="middle" dominant-baseline="middle">压测设计</text>
<text class="ts" x="95" y="103" text-anchor="middle" dominant-baseline="middle">预热 / 固定配置</text>
<text class="ts" x="260" y="84" text-anchor="middle" dominant-baseline="middle">指标采集</text>
<text class="ts" x="260" y="103" text-anchor="middle" dominant-baseline="middle">CPU / p99 / 队列</text>
<text class="ts" x="425" y="84" text-anchor="middle" dominant-baseline="middle">线程定位</text>
<text class="ts" x="425" y="103" text-anchor="middle" dominant-baseline="middle">top -H</text>
<text class="ts" x="570" y="84" text-anchor="middle" dominant-baseline="middle">火焰图</text>
<text class="ts" x="570" y="103" text-anchor="middle" dominant-baseline="middle">async-profiler</text>
<text class="ts" x="690" y="84" text-anchor="middle" dominant-baseline="middle">单点改动</text>
<text class="ts" x="690" y="103" text-anchor="middle" dominant-baseline="middle">逐项验证</text>
<rect class="bg" x="20" y="178" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="190" text-anchor="middle" dominant-baseline="middle">CPU 用户态 vs 内核态 · p99 · DirectMemory · 每次只改一项</text>
</svg>
<figcaption>图 1：从指标到火焰图再到单点改动的定位闭环</figcaption>
</figure>

## 二、看哪些指标

| 指标 | 说明异常 |
| --- | --- |
| CPU 用户态高 | 编解码或业务逻辑重 |
| CPU 内核态高 | syscall / 上下文切换多 |
| p99 高但 CPU 低 | 锁竞争、下游阻塞或 GC 停顿 |
| DirectMemory 涨 | 泄漏或缓冲积压 |

先用 `top -H` 找到热点线程，再用 async-profiler 抓栈。

## 三、火焰图怎么用

在 EventLoop 线程火焰图中，如果大量栈停在 `NativeMethodAccessorImpl` 或 `writeBytes`，说明拷贝/反射是热点。

如果停在 `Unsafe.park`，多为锁等待或 Future 阻塞，需检查是否有业务阻塞 EventLoop。

## 四、不要把压测当调优

> [!TIP] 每次只改一个变量
> 同时改线程数、缓冲大小和批大小，结果无法归因。用固定基线逐项对比。

吞吐量与延迟常常互相矛盾：批量写提高吞吐但增加延迟。要明确 SLO 再优化。

## 例子：一次定位记录

```text
基线：1000 长连接，64B 消息，QPS 5 万，p99 8ms
现象：QPS 到 8 万后 p99 升到 80ms，CPU 70% 用户态

top -H：EventLoop 线程 CPU 均衡
火焰图：35% 在 JSON 序列化，20% 在 ByteBuf.writeBytes

结论：先优化序列化与批量写，不动线程数
```

## 深化：区分连接数与消息量

- 1 万连接每 10 秒一条消息，和 100 连接每毫秒一条消息，瓶颈完全不同。
- 长连接场景关注内存与心跳开销；短连接场景关注 accept 与端口消耗。
- 压测脚本要能同时报告连接数、QPS、消息大小分布。

> [!TIP] 可复现比漂亮数字重要
> 记录配置与版本，让同事能复现你的结果。

## 进阶：微基准的陷阱

JMH 测 Bean 序列化很快，不代表线上更快：线上还有帧边界、线程切换、socket 缓冲与网络 RTT。

Netty 性能结论应来自**端到端压测**，微基准只用来解释火焰图中已发现的热点。否则容易出现「局部优化 10%，整体无变化」的结果。

## 常见坑

1. 施压端和服务端同机
2. 没有预热直接取数
3. 同时改多个参数
4. 只看平均延迟
5. 用压测环境的 JDK 与生产不一致

## 自测题

> [!QUESTION] 压测前要固定哪些条件？
> 机器、JDK、JVM 参数、Netty 版本、连接数与消息大小分布，并做足够预热。

> [!QUESTION] CPU 内核态高通常说明什么？
> syscall 或上下文切换多；用户态高则更可能是编解码或业务逻辑。

> [!QUESTION] 为什么延迟要看 p99 而不是平均值？
> 平均值会被大量快速请求稀释，尾部延迟才决定用户体验与超时率。

> [!QUESTION] 为什么每次只改一个变量？
> 同时改多个参数无法归因效果，容易得出错误结论。
