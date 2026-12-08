---
level: 进阶
tags: [TCP, 内核参数, Nagle, Keepalive, Epoll]
summary: TCP 参数与内核交互：TCP_NODELAY、SO_RCVBUF/SO_SNDBUF、SO_BACKLOG、keepalive 与 Epoll 模式的选择。
---

# TCP 参数与内核交互

> [!ABSTRACT] 一句话版本
> - Netty 的 ChannelOption 只是把参数下发到内核；真正行为由内核实现与网络环境决定。
> - 低延迟场景关 Nagle；大吞吐场景调缓冲区；长连接场景配置应用层心跳而不是只依赖 TCP keepalive。
> - Epoll 模式在 Linux 上性能更好，但要求 native 库与容器环境兼容。

## 一、常用参数

| 参数 | 作用 | 何时调 |
| --- | --- | --- |
| `TCP_NODELAY` | 禁 Nagle，降低小包延迟 | RPC / 交互式协议 |
| `SO_RCVBUF/SO_SNDBUF` | 内核收发缓冲 | 高带宽长肥管道 |
| `SO_BACKLOG` | accept 队列长度 | 瞬时连接洪峰 |
| `SO_KEEPALIVE` | TCP 保活探测 | 长连接辅助，不能替代心跳 |

`TCP_NODELAY` 默认是开的（Netty 对 SocketChannel 会设置），但要在配置里显式确认。

<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 1：TCP 行为由应用、Netty、内核与网络共同决定">
<text class="ts" x="380" y="24" text-anchor="middle">调参前先确认瓶颈在哪一层</text>
<rect class="b1" x="25" y="68" width="140" height="46" rx="9"/>
<rect class="b2" x="195" y="68" width="140" height="46" rx="9"/>
<rect class="b3" x="365" y="68" width="140" height="46" rx="9"/>
<rect class="b5" x="535" y="68" width="100" height="46" rx="9"/>
<rect class="b1" x="660" y="68" width="75" height="46" rx="9"/>
<line class="l" x1="165" y1="91" x2="195" y2="91" marker-end="url(#arr)"/>
<line class="l" x1="335" y1="91" x2="365" y2="91" marker-end="url(#arr)"/>
<line class="l" x1="505" y1="91" x2="535" y2="91" marker-end="url(#arr)"/>
<line class="l" x1="635" y1="91" x2="660" y2="91" marker-end="url(#arr)"/>
<text class="ts" x="95" y="82" text-anchor="middle" dominant-baseline="middle">应用层</text>
<text class="ts" x="95" y="101" text-anchor="middle" dominant-baseline="middle">心跳 / 协议</text>
<text class="ts" x="265" y="82" text-anchor="middle" dominant-baseline="middle">Netty</text>
<text class="ts" x="265" y="101" text-anchor="middle" dominant-baseline="middle">ChannelOption</text>
<text class="ts" x="435" y="82" text-anchor="middle" dominant-baseline="middle">内核</text>
<text class="ts" x="435" y="101" text-anchor="middle" dominant-baseline="middle">TCP 栈 / 缓冲</text>
<text class="ts" x="585" y="82" text-anchor="middle" dominant-baseline="middle">网卡</text>
<text class="ts" x="585" y="101" text-anchor="middle" dominant-baseline="middle">队列 / 中断</text>
<text class="ts" x="697" y="82" text-anchor="middle" dominant-baseline="middle">对端</text>
<text class="ts" x="697" y="101" text-anchor="middle" dominant-baseline="middle">ACK / 窗口</text>
<rect class="bg" x="20" y="178" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="190" text-anchor="middle" dominant-baseline="middle">小包先看 Nagle · 大包先看缓冲与窗口 · 长连接看心跳</text>
</svg>
<figcaption>图 1：TCP 行为由应用、Netty、内核与网络共同决定</figcaption>
</figure>

## 二、Nagle 与延迟 ACK

Nagle 会合并小包，延迟 ACK 会推迟确认；两者叠加时可能出现 40 ms 级停顿。

RPC 这类「请求—响应」小包场景应关闭 Nagle，并确认对端没有开启延迟 ACK。

## 三、Epoll 与 NIO

```java
new ServerBootstrap().channel(EpollServerSocketChannel.class)
    .group(new EpollEventLoopGroup());
```

Epoll 使用 ET 模式与原生事件，减少系统调用；需要 `netty-transport-native-epoll` 且运行在 Linux。

> [!CAUTION] 容器里先验证 native 可用
> Netty **不会**自动回退：直接写死 `EpollEventLoopGroup` 而 native 库加载失败时，启动就会抛异常。常见写法是 `Epoll.isAvailable() ? new EpollEventLoopGroup() : new NioEventLoopGroup()`（Channel 类型同理），并在启动日志里打印实际使用的类型，详见 [Native 传输](#/transport/native)。

## 四、缓冲区不是越大越好

过大的 socket 缓冲会增加内存占用与排队延迟（bufferbloat）。先用 `ss -tinp` 看实际收发队列，再决定是否调整。

真正的高吞吐来自：正确的帧大小、批量读写、避免每消息一次 syscall。

## 例子：诊断 40ms 延迟

现象：小包 RPC P99 稳定在 40 ms 左右。

```bash
ss -tinp | grep <port>   # 看 rtt 与 delayed ack 迹象
```

排查顺序：

1. 确认 `TCP_NODELAY=true`；
2. 抓包看 ACK 是否延迟 40 ms；
3. 检查对端是否开启了 TCP_QUICKACK 或应用层批量处理。

## 深化：keepalive 的时间尺度

- Linux 默认 TCP keepalive 通常是 2 小时级别，远长于业务可接受故障发现时间。
- 应用层心跳（如 30 秒）负责快速发现死连接；TCP keepalive 只是兜底。
- NAT 与防火墙可能单独维护会话超时，心跳间隔要小于该超时。

> [!TIP] 用 ss 看真实状态
> `ss -tinp` 能看到 rtt、cwnd 与重传；比盲目调 `SO_SNDBUF` 有效得多。

## 进阶：长肥管道与发送窗口

带宽时延积（BDP）决定「在等 ACK 之前需要缓存多少数据」：

```text
BDP = 带宽 × RTT
100 Mbps × 50 ms ≈ 625 KB
```

若 socket 发送缓冲远小于 BDP，吞吐会被窗口限制。此时调大 SO_SNDBUF 才有效。

但在数据中心短 RTT 场景，BDP 很小，瓶颈通常在应用层批处理与系统调用次数，而不是窗口。

## 常见坑

1. 只靠 TCP keepalive 做心跳
2. 用 `Epoll.isAvailable()` 做了兜底，却没打印实际类型，容器里以为用了 Epoll 实际跑的是 NIO
3. 把 socket 缓冲调到极大
4. 忽略延迟 ACK 造成的 40ms 停顿
5. 不区分连接超时与业务超时

## 自测题

> [!QUESTION] TCP_NODELAY 的作用是什么？
> 禁用 Nagle 算法，让小包立即发送，降低交互延迟；适合 RPC 与交互式协议。

> [!QUESTION] 为什么 TCP keepalive 不能替代应用层心跳？
> 默认探测间隔通常是小时级，无法快速发现死连接；还需考虑 NAT/防火墙会话超时。

> [!QUESTION] Epoll 模式使用前要确认什么？
> 是否运行在 Linux、依赖里是否带了对应平台的 native 包（如 `linux-x86_64` classifier）、容器里是否加载成功（`Epoll.isAvailable()` / `Epoll.unavailabilityCause()`）。Netty 不会自动回退，要么自己按 `isAvailable()` 选择，要么加载失败时启动直接报错。

> [!QUESTION] 为什么 socket 缓冲不是越大越好？
> 过大会增加内存占用与排队延迟，形成 bufferbloat；应先用 ss 观察队列与 RTT 再决定。
