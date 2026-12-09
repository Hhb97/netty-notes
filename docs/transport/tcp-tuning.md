---
level: 进阶
tags: [TCP_NODELAY, Nagle, 延迟ACK, SO_SNDBUF, BDP, keepalive, ss]
summary: Nagle 与延迟 ACK 怎么叠出 40ms 停顿、显式设缓冲为什么会关掉内核自动调节、BDP 算到多少才值得调窗口，以及 keepalive 的真实时间尺度。
---

# TCP 参数与内核交互

> [!ABSTRACT] 一句话版本
> - **Nagle + 延迟 ACK 叠加会产生稳定的 40 ms 停顿**，两个各自合理的优化凑在一起就成了故障。
> - **显式设 `SO_RCVBUF` / `SO_SNDBUF` 会关掉内核的缓冲自动调节**，多数情况下是负优化。
> - 调缓冲只在 **BDP 大于当前窗口**时才有意义；数据中心短 RTT 场景下 BDP 很小，瓶颈不在这里。
> - TCP keepalive 默认要 **2 小时**才开始探测，完全不能替代应用层心跳。
> - 调参前先用 `ss -tinp` 看真实的 rtt、cwnd、重传，不要凭感觉调。

> [!NOTE] 分工
> 本页讲**参数与内核行为**。
> `option` / `childOption` 该怎么写见 [Bootstrap 与连接建立](#/transport/bootstrap)；Epoll / KQueue / io_uring 的选择与可用性检查见 [Native 传输](#/transport/native)；应用层心跳设计见 [心跳与空闲检测](#/reliability/heartbeat)。

## 一、先确认瓶颈在哪一层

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

| 参数 | 作用 | 什么时候动它 |
| --- | --- | --- |
| `TCP_NODELAY` | 禁用 Nagle | RPC、交互式协议——**几乎总该开** |
| `SO_SNDBUF` / `SO_RCVBUF` | 内核收发缓冲 | 只在 BDP 大于当前窗口时 |
| `SO_BACKLOG` | accept 队列 | 连接洪峰，见 [Bootstrap](#/transport/bootstrap) |
| `SO_KEEPALIVE` | TCP 保活 | 兜底用，不能当心跳 |

## 二、40 ms 停顿是怎么来的

这是小包场景最经典的一个坑，而且**两边的行为单独看都合理**：

- **发送端的 Nagle**：上一个小包还没收到 ACK 时，后续小数据先攒着，等凑成大包或收到 ACK 再发。目的是减少小包数量。
- **接收端的延迟 ACK**：收到数据先不急着回 ACK，等一小会儿看有没有数据要一起捎回去。目的是减少纯 ACK 包。

凑在一起就死锁了——发送端等 ACK，接收端等数据。直到接收端的延迟 ACK 定时器超时（Linux 上最小 **40 ms**）才打破僵局。

<figure class="fig">
<svg viewBox="0 0 760 270" class="dg" role="img" aria-label="图 2：Nagle 等 ACK、延迟 ACK 等数据，互相等待直到 40ms 定时器超时">
<rect class="b1" x="60" y="40" width="180" height="36" rx="9"/>
<text class="tb" x="150" y="58" text-anchor="middle" dominant-baseline="middle">客户端（Nagle 开）</text>
<rect class="b2" x="520" y="40" width="180" height="36" rx="9"/>
<text class="tb" x="610" y="58" text-anchor="middle" dominant-baseline="middle">服务端（延迟 ACK）</text>
<line class="ld" x1="150" y1="76" x2="150" y2="230"/>
<line class="ld" x1="610" y1="76" x2="610" y2="230"/>
<text class="ts" x="380" y="92" text-anchor="middle">① 小包 A 立即发出</text>
<line class="l" x1="150" y1="100" x2="610" y2="100" marker-end="url(#arr)"/>
<text class="ts" x="155" y="128">② 应用又写了小包 B</text>
<text class="ts" x="605" y="128" text-anchor="end">延迟 ACK：等等看有没有数据一起回</text>
<text class="ts" x="155" y="150">Nagle：上一个还没 ACK，攒着</text>
<text class="ts" x="380" y="172" text-anchor="middle">③ 40ms 后定时器超时，ACK 单独发出</text>
<line class="la" x1="610" y1="180" x2="150" y2="180" marker-end="url(#arr-a)"/>
<text class="ts" x="380" y="202" text-anchor="middle">④ 小包 B 这才发出</text>
<line class="l" x1="150" y1="210" x2="610" y2="210" marker-end="url(#arr)"/>
<text class="ts" x="380" y="256" text-anchor="middle">两个各自合理的优化叠在一起，就成了稳定的 40ms 停顿</text>
</svg>
<figcaption>图 2：发送端等 ACK，接收端等数据，谁都不动——直到定时器超时</figcaption>
</figure>

**解法是关掉发送端的 Nagle**：

```java
b.childOption(ChannelOption.TCP_NODELAY, true);   // 服务端
b.option(ChannelOption.TCP_NODELAY, true);        // 客户端
```

Netty 对 socket channel 默认就会开 `TCP_NODELAY`，但**仍然建议在配置里显式写出来**——一是明确意图，二是防止有人为了"减少小包"把它关掉。

识别特征很明显：**延迟稳定在 40 ms 附近**（而不是忽高忽低），且只在小包、请求—响应式的交互中出现。看到这个数字基本就能定位，不用再猜。

> [!TIP] 更好的办法是别发两个小包
> 关 Nagle 只是治标。如果能在应用层把 header 和 body 合成一次写出（见 [零拷贝与 CompositeByteBuf](#/perf/zero-copy)），根本就不会触发这个交互。

## 三、缓冲区：显式设置会关掉自动调节

这一条很少有人提，但它让"调大缓冲"经常变成负优化。

Linux 的 socket 缓冲**默认是自动调节的**：内核根据连接的实际 RTT 和吞吐，在 `net.ipv4.tcp_rmem` / `tcp_wmem` 给出的 `min default max` 区间里动态伸缩。连接闲着就小，跑满就长大。

```bash
cat /proc/sys/net/ipv4/tcp_rmem     # 例如：4096  131072  6291456
```

而**一旦你显式调用 `setsockopt(SO_RCVBUF)`（也就是在 Netty 里设 `ChannelOption.SO_RCVBUF`），内核就会对这个 socket 关闭自动调节**，之后它的缓冲就固定在你给的值上。

后果有两面：

- 你设了个比默认值大的数，看起来是"调优"，但其实**封死了内核往更大调的能力**——自动调节的上限（`tcp_rmem` 的第三个值）往往比你拍的数大得多；
- 连接数一多，每条都按你设的固定值占内存，总量可能远超预期。

所以结论是：**绝大多数情况下不要设这两个参数**，让内核自己调。真要设，先确认你的值比 `tcp_rmem` 的 max 还大，否则就是在往小了限制。

## 四、BDP：什么时候调窗口才有意义

带宽时延积决定了"在收到 ACK 之前需要在途多少数据才能把带宽跑满"：

```text
BDP = 带宽 × RTT

跨地域：100 Mbps × 50 ms = 100e6/8 × 0.05 ≈ 625 KB
同机房：10 Gbps  × 0.2 ms = 10e9/8 × 0.0002 ≈ 250 KB
同机架：10 Gbps  × 0.05 ms ≈ 62 KB
```

只有当**发送缓冲明显小于 BDP** 时，吞吐才会被窗口卡住——此时调大才有效。而数据中心内部 RTT 只有零点几毫秒，BDP 通常比默认缓冲还小，调它一点用没有。

**数据中心场景真正的瓶颈几乎总在应用层**：帧太小导致 syscall 次数过多、没有批量写、每条消息一次 flush。这些的收益比调内核缓冲大一个数量级。

> [!TIP] `flush` 的次数比缓冲大小更值得关心
> `write()` 多次、最后 `flush()` 一次，和每次 `writeAndFlush()`，系统调用次数可能差几十倍。先把这个改对。

## 五、keepalive 的真实时间尺度

```bash
cat /proc/sys/net/ipv4/tcp_keepalive_time     # 默认 7200，即 2 小时
cat /proc/sys/net/ipv4/tcp_keepalive_intvl    # 默认 75 秒
cat /proc/sys/net/ipv4/tcp_keepalive_probes   # 默认 9 次
```

算一下：连接空闲 **2 小时**后才发第一个探测包，之后每 75 秒探测一次、连续 9 次失败才判定断开——**从故障发生到被发现，超过 2 小时 11 分钟**。

这个尺度对任何业务都没有意义。而且还有两个额外问题：

- **这些是内核全局参数**，改了影响整机所有连接；Netty 的 `SO_KEEPALIVE` 只能开关，调不了时间（要按连接调需要 native transport 的 `TCP_KEEPIDLE` 等选项）。
- **NAT 和防火墙有自己的会话超时**，通常是几分钟。连接在它们那里早就被清掉了，两端却都还以为连着——这就是"连接假死"的典型成因。

所以：**`SO_KEEPALIVE` 只作为兜底，真正的故障发现必须靠应用层心跳**，而且心跳间隔要**小于**链路上最短的那个 NAT 会话超时。详见 [心跳与空闲检测](#/reliability/heartbeat)。

## 例子：诊断一次 40 ms 延迟

```text
现象：小包 RPC 的 p99 稳定在 40~45 ms，p50 只有 2 ms，CPU 很闲
```

```bash
# ① 确认 TCP_NODELAY 是否真的生效（看启动日志打印的实际配置）
# ② 看 RTT —— 如果 rtt 只有 0.2ms 而延迟 40ms，差的就不是网络
ss -tinp | grep -A1 ':8080'
#   rtt:0.213/0.08  cwnd:10  ...

# ③ 抓包确认 ACK 延迟
tcpdump -i any -nn port 8080 -ttt | head -40
#   看相邻包的时间差，出现稳定的 0.040000 就是延迟 ACK
```

```text
结论：客户端把 TCP_NODELAY 设在了 option() 上（这是个服务端 Bootstrap，
      应该用 childOption），实际没生效。

修复后：p99 从 42 ms 降到 3 ms。
```

这个案例的关键是 **② 那一步**：`rtt` 只有 0.2 ms 却有 40 ms 延迟，直接排除了网络和对端处理慢，把范围缩到协议栈行为上。没有这一步，很容易走到"是不是网络抖动""要不要加机器"的弯路上。

## 深化：`ss -tinp` 该看哪几个字段

`ss -tinp` 一条连接能吐出二三十个字段，实际常用的就这几个：

| 字段 | 含义 | 怎么用 |
| --- | --- | --- |
| `rtt:a/b` | 平滑 RTT / 抖动（ms） | 和你的延迟预算对照；RTT 小而延迟大 → 问题不在网络 |
| `cwnd` | 拥塞窗口（单位 MSS） | 一直很小（如 10）说明在被拥塞控制限制 |
| `retrans:x/y` | 当前/累计重传 | 持续增长说明链路有丢包，调应用层参数没用 |
| `send` | 当前估算发送速率 | 和期望带宽对比 |
| `Recv-Q` / `Send-Q` | 收发队列积压 | 应用读得慢 / 对端收得慢 |

一个实用的判断流程：

1. **`Recv-Q` 持续很大** → 应用读得慢，查 EventLoop 是不是被阻塞了（见 [业务线程隔离](#/perf/threading)）；
2. **`Send-Q` 持续很大且 `cwnd` 小** → 被对端窗口或拥塞控制限制，查网络；
3. **`Send-Q` 大但 `cwnd` 正常** → 对端收得慢，这是对端的问题；
4. **`retrans` 在涨** → 链路丢包，任何应用层调参都救不了，去查网络。

> [!CAUTION] 先排除丢包再谈调优
> `retrans` 持续增长的情况下，所有应用层的性能结论都不可信——你测的是网络抖动。这一步要放在压测之前确认，而不是出了问题再回头查。

## 常见坑

1. **只靠 TCP keepalive 做故障发现**
   现象：对端进程挂了，连接一直显示正常，几小时后才超时。
   原因：默认 2 小时才开始探测。
   修复：应用层心跳负责发现，keepalive 只兜底。

2. **显式设 `SO_RCVBUF` 以为是调优**
   现象：调大了缓冲，高带宽场景吞吐反而不如默认。
   原因：显式设置关闭了内核自动调节，封死了往上调的空间。
   修复：删掉这个配置，让内核自己调。

3. **`TCP_NODELAY` 设错层级**
   现象：延迟稳定在 40 ms。
   原因：服务端写成了 `option()` 而不是 `childOption()`。
   修复：见 [Bootstrap](#/transport/bootstrap)，并在启动日志打印实际配置。

4. **把 socket 缓冲调到极大**
   现象：内存占用飙升，延迟反而变差。
   原因：bufferbloat——数据在队列里排得更久。
   修复：先 `ss -tinp` 看队列和 RTT 再决定。

5. **心跳间隔大于 NAT 会话超时**
   现象：连接"假死"，两端都以为连着，实际中间设备早已清理。
   原因：心跳没能维持住 NAT 表项。
   修复：心跳间隔取链路上最短会话超时的一半以下。

6. **带着丢包做性能结论**
   现象：压测数据波动大，不同轮次差异明显。
   原因：`retrans` 在增长，测的其实是网络。
   修复：压测前先确认重传为 0。

## 自测题

> [!QUESTION] 40 ms 停顿是怎么产生的？怎么识别？
> 发送端 Nagle 等待上一个包的 ACK，接收端延迟 ACK 等待数据捎带，互相等待直到接收端的延迟 ACK 定时器超时（Linux 最小 40 ms）。识别特征是延迟**稳定**在 40 ms 附近，且只在小包请求—响应场景出现。

> [!QUESTION] 为什么不建议显式设置 `SO_RCVBUF`？
> Linux 默认对 socket 缓冲做自动调节，而显式 `setsockopt` 会关闭该 socket 的自动调节。你设的固定值往往小于自动调节的上限，等于封死了往上调的空间，同时每条连接都固定占用这么多内存。

> [!QUESTION] 什么情况下调大发送缓冲才有意义？
> 只有当 BDP（带宽 × RTT）明显大于当前窗口时。跨地域高带宽链路 BDP 可达几百 KB，值得调；数据中心内 RTT 零点几毫秒，BDP 很小，瓶颈在应用层的 syscall 次数而非窗口。

> [!QUESTION] TCP keepalive 为什么不能替代应用层心跳？
> 默认空闲 2 小时才开始探测，加上探测间隔和次数，发现故障要两个多小时；参数还是内核全局的。此外 NAT 和防火墙的会话超时只有几分钟，连接早被清掉了两端却不知道。

> [!QUESTION] `ss -tinp` 里 `Recv-Q` 很大说明什么？
> 应用读得慢，内核收到的数据没被及时取走。对 Netty 服务来说通常意味着 EventLoop 被阻塞了，该去查有没有人在 I/O 线程上做阻塞操作。

> [!QUESTION] 为什么压测前要先确认 `retrans` 为 0？
> 重传持续增长说明链路在丢包，这种情况下测到的吞吐和延迟反映的是网络抖动，任何应用层的性能结论都不可信。
