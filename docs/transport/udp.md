---
level: 进阶
tags: [UDP, DatagramChannel, MTU, 组播, QUIC]
summary: 用 Netty 写 UDP 服务：DatagramPacket 收发、报文大小与 MTU、接收缓冲与突发丢包、组播，以及在 UDP 上补可靠性。
---

# UDP 与 DatagramChannel

> [!ABSTRACT] 一句话版本
> - UDP 没有连接、没有重传、保留消息边界：一个 `DatagramPacket` 就是一条消息，丢、乱序、重复都要业务自己面对。
> - Netty 里 UDP 用 `Bootstrap` + `NioDatagramChannel`，没有父子 Channel：所有对端共用一个 Channel、一个 EventLoop 线程，对端状态要按 `sender()` 自己管理。
> - 单个报文载荷控制在 1472 字节（IPv4、MTU 1500）以内，跨公网保守取约 1200；默认接收分配器只给 2048 字节，超出会被截断。
> - 突发丢包多数发生在 socket 接收缓冲：`SO_RCVBUF` 受 `net.core.rmem_max` 限制，用 `UdpRcvbufErrors` 验证。

## 一、什么时候用 UDP

TCP 给你的是「可靠、有序的字节流」，代价是握手、队头阻塞和内核里的重传状态。下面这些场景里，这些保证要么用不上，要么反而有害：

| 场景 | 为什么选 UDP | 丢包时的态度 |
| --- | --- | --- |
| 指标上报（StatsD 风格） | 发送方不能被采集端拖慢，无连接、发完即走 | 丢少量样本可接受 |
| DNS 查询 | 一问一答，单包能装下，握手比查询本身还贵 | 超时重发即可 |
| 游戏 / 实时状态同步 | 新状态覆盖旧状态，重传旧包没有意义 | 只要最新的 |
| 音视频 | 迟到的数据等于丢失，由编解码器容错 | 宁丢不等 |
| QUIC / HTTP/3 的底座 | 在用户态实现可靠传输与多路复用，避开 TCP 队头阻塞 | 协议层重传 |

选 UDP 意味着你接下了这些责任：丢包、乱序、重复、没有拥塞控制（发太快会把自己和别人的链路一起打满）、NAT 映射超时（不少 NAT 对 UDP 映射只保留几十秒，需要保活包）。如果业务要求「每条都不能丢且有序」，又没有能力实现一个像样的可靠层，用 TCP 或 QUIC 更划算。

## 二、Netty 里的 UDP：一个 Channel 服务所有对端

UDP 没有 accept，也就没有 `ServerBootstrap` 和子 Channel——`ServerBootstrap.channel()` 要求 `ServerChannel`，传 `NioDatagramChannel` 连编译都过不去。服务端和客户端都用 `Bootstrap`，服务端 `bind(port)`，客户端 `bind(0)` 取随机端口：

```java
EventLoopGroup group = new NioEventLoopGroup(1);
Bootstrap b = new Bootstrap()
    .group(group)
    .channel(NioDatagramChannel.class)
    .option(ChannelOption.SO_RCVBUF, 4 * 1024 * 1024)
    .option(ChannelOption.RCVBUF_ALLOCATOR, new FixedRecvByteBufAllocator(2048))
    .handler(new SimpleChannelInboundHandler<DatagramPacket>() {
        @Override
        protected void channelRead0(ChannelHandlerContext ctx, DatagramPacket pkt) {
            ByteBuf in = pkt.content();                 // 本方法返回后由父类自动 release
            ByteBuf out = ctx.alloc().buffer(in.readableBytes());
            out.writeBytes(in);
            ctx.writeAndFlush(new DatagramPacket(out, pkt.sender()));  // out 交给 Netty 释放
        }
    });
b.bind(9999).sync().channel().closeFuture().sync();
```

几个和 TCP 不一样的地方：

- **消息就是 `DatagramPacket`**：`content()` 是载荷，`sender()` 是来源地址，`recipient()` 是本地地址。写出时必须构造带目标地址的 `DatagramPacket`；对 Channel 调过 `connect(remote)` 之后可以直接写 ByteBuf（以版本源码为准），而且已连接的 UDP socket 能收到 ICMP 端口不可达，表现为 `PortUnreachableException`。
- **不需要拆包器**。`LengthFieldBasedFrameDecoder` 等 `ByteToMessageDecoder` 用在 UDP 上没有意义，一个报文就是一帧。要复用已有的 `MessageToMessage` 编解码器，可以用 `DatagramPacketDecoder` / `DatagramPacketEncoder` 包一层。
- **对端状态不能放 Channel attr**。TCP 里一个连接一个 Channel，attr 天然按连接隔离；UDP 里所有对端共用一个 Channel，会话状态要放进以 `InetSocketAddress` 为 key 的 Map，并配过期清理（否则伪造源地址的流量能把 Map 撑爆）。
- **一个 Channel 只有一个线程**。所有报文都在这个 Channel 绑定的那个 EventLoop 上处理，`NioEventLoopGroup(8)` 也只有 1 个线程在收包。单线程扛不住时的扩展方法见第六节的 SO_REUSEPORT。

ByteBuf 归属与 TCP 相同：入站 `DatagramPacket` 是引用计数对象，`SimpleChannelInboundHandler` 会在 `channelRead0` 返回后释放；要把它交给业务线程异步处理，先 `pkt.retain()`，由业务线程处理完 `release()`。出站包写出后由 Netty 释放，写失败也一样，不要再手动 release。

## 三、报文大小：1472 是怎么来的

以太网 MTU 默认 1500 字节，指的是 IP 包的最大长度（不含以太网帧头）。IPv4 头 20 字节、UDP 头 8 字节，剩给应用的就是 **1500 − 20 − 8 = 1472**。超过这个值，IP 层会把报文分片。

<figure class="fig">
<svg viewBox="0 0 760 250" class="dg" role="img" aria-label="图 1：IPv4 下一个以太网帧中 UDP 载荷的上限">
<text class="ts" x="380" y="20" text-anchor="middle">MTU 1500 = IPv4 头 20 + UDP 头 8 + 载荷 1472</text>
<line class="la" x1="90" y1="40" x2="670" y2="40"/>
<line class="la" x1="90" y1="34" x2="90" y2="46"/>
<line class="la" x1="670" y1="34" x2="670" y2="46"/>
<text class="ts" x="380" y="54" text-anchor="middle" dominant-baseline="middle">IP 包 ≤ MTU 1500 B</text>
<rect class="b" x="20" y="70" width="70" height="50" rx="6"/>
<rect class="b1" x="90" y="70" width="90" height="50" rx="6"/>
<rect class="b3" x="180" y="70" width="70" height="50" rx="6"/>
<rect class="b2" x="250" y="70" width="420" height="50" rx="6"/>
<rect class="b" x="670" y="70" width="70" height="50" rx="6"/>
<text class="ts" x="55" y="86" text-anchor="middle" dominant-baseline="middle">以太网头</text>
<text class="ts" x="55" y="104" text-anchor="middle" dominant-baseline="middle">14 B</text>
<text class="ts" x="135" y="86" text-anchor="middle" dominant-baseline="middle">IPv4 头</text>
<text class="ts" x="135" y="104" text-anchor="middle" dominant-baseline="middle">20 B</text>
<text class="ts" x="215" y="86" text-anchor="middle" dominant-baseline="middle">UDP 头</text>
<text class="ts" x="215" y="104" text-anchor="middle" dominant-baseline="middle">8 B</text>
<text class="ts" x="460" y="86" text-anchor="middle" dominant-baseline="middle">UDP 载荷（DatagramPacket.content）</text>
<text class="ts" x="460" y="104" text-anchor="middle" dominant-baseline="middle">最多 1472 B，超过即 IP 分片</text>
<text class="ts" x="705" y="86" text-anchor="middle" dominant-baseline="middle">FCS</text>
<text class="ts" x="705" y="104" text-anchor="middle" dominant-baseline="middle">4 B</text>
<rect class="b5" x="20" y="150" width="165" height="46" rx="8"/>
<rect class="b5" x="205" y="150" width="165" height="46" rx="8"/>
<rect class="b5" x="390" y="150" width="165" height="46" rx="8"/>
<rect class="b5" x="575" y="150" width="165" height="46" rx="8"/>
<text class="ts" x="102" y="165" text-anchor="middle" dominant-baseline="middle">IPv6（头 40 B）</text>
<text class="ts" x="102" y="182" text-anchor="middle" dominant-baseline="middle">1500 − 40 − 8 = 1452</text>
<text class="ts" x="287" y="165" text-anchor="middle" dominant-baseline="middle">PPPoE（MTU 1492）</text>
<text class="ts" x="287" y="182" text-anchor="middle" dominant-baseline="middle">1492 − 28 = 1464</text>
<text class="ts" x="472" y="165" text-anchor="middle" dominant-baseline="middle">VXLAN 隧道（1450）</text>
<text class="ts" x="472" y="182" text-anchor="middle" dominant-baseline="middle">1450 − 28 = 1422</text>
<text class="ts" x="657" y="165" text-anchor="middle" dominant-baseline="middle">跨公网保守值</text>
<text class="ts" x="657" y="182" text-anchor="middle" dominant-baseline="middle">约 1200 B</text>
<rect class="bg" x="20" y="214" width="720" height="26" rx="7"/>
<text class="ts" x="380" y="227" text-anchor="middle" dominant-baseline="middle">路径上最小的 MTU 说了算；Netty 默认接收分配器 2048 B，大于它的报文会被截断</text>
</svg>
<figcaption>图 1：UDP 载荷上限由路径 MTU 减去 IP 与 UDP 头决定，隧道和 IPv6 会进一步压缩</figcaption>
</figure>

**为什么要避免分片？** 分片后任何一片丢失，整个报文都会在接收端重组失败而被丢弃。设单片丢包率 1%，一个被切成 3 片的报文丢失概率是 1 − 0.99³ ≈ **2.97%**，放大了近 3 倍；很多防火墙还会直接丢弃分片。理论上 UDP 载荷可以到 65507 字节（65535 − 20 − 8），但那是给本机回环和特殊网络用的，不是给公网用的。

**Netty 侧的截断**：`NioDatagramChannel` 默认的接收分配器是固定 2048 字节（`FixedRecvByteBufAllocator`，以所用版本源码为准）。对端发来 3000 字节的报文，你只会拿到前 2048 字节，**没有任何异常**，剩余部分被 JDK 丢弃。协议允许大报文时，要把 `RCVBUF_ALLOCATOR` 调到协议上限，同时在报文头里写长度字段做校验，发现截断就计数告警。

| 链路 | MTU | 不分片的最大 UDP 载荷 |
| --- | --- | --- |
| 以太网 + IPv4 | 1500 | 1472 |
| 以太网 + IPv6 | 1500 | 1452 |
| PPPoE + IPv4 | 1492 | 1464 |
| VXLAN 覆盖网络 + IPv4 | 1450 | 1422 |
| 机房 Jumbo Frame + IPv4 | 9000 | 8972 |
| 跨公网（QUIC 的取值思路） | 未知 | 约 1200 |

## 四、接收缓冲与突发丢包

UDP 没有流控：发送方不知道接收方忙不忙。报文到达后先进 socket 的接收缓冲，等 EventLoop 来读；缓冲满了内核就直接丢，计入 `UdpRcvbufErrors`，应用层完全无感。最典型的触发是**短暂停顿**：一次 30 ms 的 GC、EventLoop 上一次慢的业务调用、一次日志刷盘阻塞。

缓冲要多大？按「停顿期间到达的报文 × 每个报文在内核里的实际占用」算。注意内核记账用的是 skb 的 truesize，不是载荷字节数——一个几百字节的报文在缓冲里可能占 1～2 KB 以上（具体取决于网卡驱动和内核版本）。

```text
峰值 200,000 pps，最长停顿 20 ms
停顿期间到达：200,000 × 0.02 = 4,000 个报文
每个报文按 truesize 2 KB 估算：4,000 × 2 KB ≈ 8 MB
=> SO_RCVBUF 至少 8 MB，net.core.rmem_max 要 ≥ 8 MB（取 16 MB 留余量）
```

`SO_RCVBUF` 的设置值会被 `net.core.rmem_max` 截断（常见默认值约 208 KB），**而且不报错**；Linux 还会把你设的值翻倍用于记账开销。所以只改代码不改 sysctl，等于没改：

```bash
sysctl -w net.core.rmem_max=16777216        # 允许应用申请到 16 MB
nstat -az UdpRcvbufErrors UdpInErrors       # 缓冲满导致的丢包计数
ss -uamn 'sport = :9999'                     # skmem 里 rb 为实际上限，d 为该 socket 丢包数
```

缓冲只能削峰，不能解决长期处理能力不足：平均处理速度低于到达速度时，再大的缓冲也只是推迟丢包。EventLoop 上只做解码和分发，重活交给业务线程池（见 [业务线程池隔离：别阻塞 EventLoop](#/perf/threading)）；还不够就用多个 socket 分摊（第六节）。网卡 ring buffer 和软中断也会丢包，可以看 `ethtool -S` 与 `/proc/net/softnet_stat`，但那已是网卡层面的调优。

## 五、广播与组播

**广播**：设 `ChannelOption.SO_BROADCAST` 为 true，向 `255.255.255.255` 或子网广播地址发送，只在本二层网段内有效，适合局域网设备发现。

**组播**：接收方加入组播组（IPv4 的 `224.0.0.0/4`，内部应用常用 `239.x.x.x`），发送方向组地址发一次，网络负责复制给所有成员。Netty 中 `DatagramChannel` 提供 `joinGroup` / `leaveGroup`：

```java
NetworkInterface nif = NetworkInterface.getByName("eth0");
InetSocketAddress group = new InetSocketAddress("239.1.2.3", 5000);

Bootstrap b = new Bootstrap()
    .group(loop)
    // IPv4 组播建议显式指定协议族；强转用于消除 channelFactory 重载的歧义
    .channelFactory((io.netty.channel.ChannelFactory<NioDatagramChannel>)
        () -> new NioDatagramChannel(InternetProtocolFamily.IPv4))
    .option(ChannelOption.SO_REUSEADDR, true)          // 同机多个进程收同一组
    .option(ChannelOption.IP_MULTICAST_IF, nif)
    .option(ChannelOption.IP_MULTICAST_TTL, 1)         // 不出本网段
    .handler(new MulticastHandler());

DatagramChannel ch = (DatagramChannel) b.bind(group.getPort()).sync().channel();
ch.joinGroup(group, nif).sync();
```

现实约束：多数公有云 VPC 默认不支持组播；跨网段需要路由器支持 IGMP / PIM。组播在交易所行情、机房内服务发现等受控网络里常见，在云上通常要换成「中心化扇出」（例如消息总线）。

## 六、可靠性与扩展：在 UDP 上补齐 TCP 拿走的东西

要在 UDP 上做「尽量可靠」的传输，至少需要这几个零件：

| 零件 | 解决的问题 | 实现要点 |
| --- | --- | --- |
| 序列号 | 识别丢包、乱序、重复 | 每个报文带单调递增的 seq |
| ACK | 让发送方知道哪些到了 | 累计 ACK + 选择性 ACK（位图） |
| 重传定时器 | 丢包后补发 | RTO 由 RTT 估算，指数退避，限制次数 |
| 去重窗口 | 重传导致的重复到达 | 记录最近 N 个 seq 的位图 |
| 幂等 | 重复报文不能重复生效 | 业务操作带唯一 id |
| 发送节奏 | 避免把链路打满 | 限制在途报文数（窗口）或按速率发 |

<figure class="fig">
<svg viewBox="0 0 760 370" class="dg" role="img" aria-label="图 2：序列号、选择性 ACK 与超时重传的时序">
<rect class="b1" x="90" y="16" width="120" height="34" rx="8"/>
<rect class="b2" x="550" y="16" width="120" height="34" rx="8"/>
<text class="t" x="150" y="33" text-anchor="middle" dominant-baseline="middle">发送方</text>
<text class="t" x="610" y="33" text-anchor="middle" dominant-baseline="middle">接收方</text>
<line class="ld" x1="150" y1="50" x2="150" y2="345"/>
<line class="ld" x1="610" y1="50" x2="610" y2="345"/>
<line class="l" x1="150" y1="70" x2="610" y2="95" marker-end="url(#arr)"/>
<text class="ts" x="380" y="72" text-anchor="middle">seq=1</text>
<line class="l" x1="610" y1="105" x2="150" y2="130" marker-end="url(#arr)"/>
<text class="ts" x="380" y="107" text-anchor="middle">ACK 1</text>
<line class="la" x1="150" y1="145" x2="380" y2="157"/>
<text class="ta" x="400" y="162">✕ seq=2 丢失</text>
<line class="l" x1="150" y1="175" x2="610" y2="200" marker-end="url(#arr)"/>
<text class="ts" x="380" y="179" text-anchor="middle">seq=3</text>
<line class="l" x1="610" y1="210" x2="150" y2="235" marker-end="url(#arr)"/>
<text class="ts" x="380" y="212" text-anchor="middle">ACK 1 + SACK{3}（3 先缓存）</text>
<rect class="b3" x="20" y="245" width="115" height="34" rx="8"/>
<text class="ts" x="77" y="262" text-anchor="middle" dominant-baseline="middle">seq=2 RTO 到期</text>
<line class="la" x1="150" y1="285" x2="610" y2="310" marker-end="url(#arr-a)"/>
<text class="ts" x="380" y="288" text-anchor="middle">重传 seq=2（RTO 翻倍）</text>
<line class="l" x1="610" y1="318" x2="150" y2="340" marker-end="url(#arr)"/>
<text class="ts" x="380" y="321" text-anchor="middle">ACK 3（累计确认）</text>
<rect class="b4" x="640" y="190" width="105" height="40" rx="8"/>
<text class="ts" x="692" y="203" text-anchor="middle" dominant-baseline="middle">缺 2，先不</text>
<text class="ts" x="692" y="218" text-anchor="middle" dominant-baseline="middle">交付 3</text>
</svg>
<figcaption>图 2：丢包后接收方用选择性 ACK 报告空洞，发送方在 RTO 到期后只重传缺失的报文</figcaption>
</figure>

下面是发送端的骨架：在途表、定时器、重试计数都只在 Channel 所在的 EventLoop 线程访问，因此不需要锁；`payload` 在 ACK 或放弃时释放，每次重传都另外分配一个帧，保证归属清晰。

```java
final class ReliableSender {
    private final Map<Long, Pending> inflight = new HashMap<>();  // 只在 EventLoop 线程访问
    private long nextSeq;

    void send(ChannelHandlerContext ctx, ByteBuf payload, InetSocketAddress peer) {
        Pending p = new Pending(nextSeq++, payload, peer, 200);    // 初始 RTO 200 ms
        inflight.put(p.seq, p);
        transmit(ctx, p);
    }

    private void transmit(ChannelHandlerContext ctx, Pending p) {
        ByteBuf frame = ctx.alloc().buffer(8 + p.payload.readableBytes());
        frame.writeLong(p.seq).writeBytes(p.payload, p.payload.readerIndex(), p.payload.readableBytes());
        ctx.writeAndFlush(new DatagramPacket(frame, p.peer));        // frame 由 Netty 释放
        p.timer = ctx.executor().schedule(() -> onTimeout(ctx, p), p.rtoMillis, TimeUnit.MILLISECONDS);
    }

    private void onTimeout(ChannelHandlerContext ctx, Pending p) {
        if (inflight.get(p.seq) != p) return;                        // 已被 ACK
        if (++p.retries > 5) {                                       // 放弃：释放并上报
            inflight.remove(p.seq);
            p.payload.release();
            return;
        }
        p.rtoMillis = Math.min(p.rtoMillis * 2, 4000);               // 指数退避，封顶 4 s
        transmit(ctx, p);
    }

    void onAck(long seq) {                                           // 由入站 Handler 在同一线程调用
        Pending p = inflight.remove(seq);
        if (p != null) {
            p.timer.cancel(false);
            p.payload.release();
        }
    }
}
```

（`Pending` 是持有 seq、payload、peer、rtoMillis、retries、timer 的普通字段类。）真实系统还要做 RTT 估算、在途窗口和接收端去重。工作量远比看起来大，生产上优先考虑成熟方案：QUIC、KCP、Aeron 这类现成实现。

**用 SO_REUSEPORT 把 UDP 分到多个线程。** 前面说过一个 DatagramChannel 只有一个线程。在 Linux 上可以用 `EpollDatagramChannel` 开启 `EpollChannelOption.SO_REUSEPORT`，对同一端口 bind N 次，每个 Channel 落到不同 EventLoop，内核按四元组哈希分发——同一个对端（源 ip:port 不变）总落在同一个 socket 上，按对端维护的状态天然不用跨线程：

```java
EventLoopGroup group = new EpollEventLoopGroup(4);
Bootstrap b = new Bootstrap()
    .group(group)
    .channel(EpollDatagramChannel.class)
    .option(EpollChannelOption.SO_REUSEPORT, true)
    .option(ChannelOption.SO_RCVBUF, 8 * 1024 * 1024)
    .handler(new ChannelInitializer<DatagramChannel>() {   // 每个 Channel 一份新 Handler
        @Override
        protected void initChannel(DatagramChannel ch) {
            ch.pipeline().addLast(new MetricsDecoder(), new MetricsHandler());
        }
    });
for (int i = 0; i < 4; i++) {
    b.bind(8125).sync();                                    // 每次 bind 注册到 group.next()
}
```

`handler()` 里如果直接放一个普通 Handler 实例，第二次 bind 时会因为它不是 `@Sharable` 而报错，所以用 `ChannelInitializer`。Epoll 的 UDP 还支持用 `recvmmsg` 批量收包（与 `EpollChannelOption.MAX_DATAGRAM_PAYLOAD_SIZE` 等选项相关，以所用版本源码为准）。更多 native 选项见 [Native 传输：Epoll、KQueue 与 io_uring](#/transport/native)。

> [!NOTE] Netty 的 QUIC
> Netty 提供 QUIC 编解码器：4.1 时代是独立的 incubator 模块 `netty-incubator-codec-quic`，通过 JNI 封装 Cloudflare 的 quiche，核心类有 `QuicServerCodecBuilder`、`QuicClientCodecBuilder`、`QuicChannel`（一条 QUIC 连接）和 `QuicStreamChannel`（连接上的一条流），在其上还有 HTTP/3 的 incubator 模块。QUIC 在 UDP 上实现了加密（内置 TLS 1.3）、可靠重传、拥塞控制、流级多路复用和连接迁移——如果你正准备在 UDP 上「自己补可靠性」，先评估 QUIC。4.2 之后的模块归属以版本为准。

## 例子：一个指标采集 UDP 服务的容量估算

需求：2000 台主机各自以 UDP 上报指标，按行协议打包，每个报文平均 400 字节，聚合后峰值 **100,000 pps**。

**带宽**：100,000 × (400 + 8 + 20) B ≈ 42.8 MB/s ≈ **342 Mbit/s**，万兆网卡毫无压力，瓶颈不在带宽。

**单线程能力**：压测测得解码 + 入聚合队列每包约 4 µs，单 EventLoop 上限 1 s / 4 µs = 25 万 pps，峰值利用率 40%。看起来够，但要考虑停顿。

**停顿与缓冲**：采集服务 Young GC 最长 30 ms，期间到达 100,000 × 0.03 = **3,000** 个报文；按每个 truesize 2 KB 估算需要约 **6 MB** 接收缓冲。设 `SO_RCVBUF` 为 8 MB，`net.core.rmem_max` 设为 16 MB。

**分摊**：40% 利用率下一次 GC 之后需要追赶积压，再叠加流量突增就会丢。改用 4 个 `EpollDatagramChannel` + SO_REUSEPORT，单线程利用率降到约 10%，每个 socket 的突发量也降为四分之一。

**报文大小**：客户端按行累积，攒到 **1400 字节**或 50 ms 就发一个报文（低于 1472，给隧道留余量），服务端把 `FixedRecvByteBufAllocator` 设为 2048 足够；报文头带长度字段，发现截断就计数。

**验收**：压测期间 `nstat -az UdpRcvbufErrors` 增量为 0，`ss -uamn` 中各 socket 的 `d` 计数不增长；人为触发一次 Full GC，丢包计数仍为 0 或在可接受范围。

## 深化：UDP 服务为什么「不报错地丢数据」

UDP 丢数据几乎从不抛异常，每一层都只留下一个计数器。排查时按路径逐层对账：

| 丢失位置 | 观测手段 | 处理 |
| --- | --- | --- |
| 发送端缓冲满 / 发得过快 | 发送端 `UdpSndbufErrors`，写 Future 失败数 | 发送节奏控制，增大 `SO_SNDBUF` |
| 中间网络 / 分片丢弃 | 两端计数对不上，抓包看是否有分片 | 控制报文不超过路径 MTU |
| 网卡 ring / 软中断 | `ethtool -S`、`/proc/net/softnet_stat` | 调 ring、RSS 多队列 |
| socket 接收缓冲满 | `UdpRcvbufErrors`、`ss -uamn` 的 `d` | 增大缓冲、多 socket 分摊、消除停顿 |
| 无监听端口 | `UdpNoPorts` | 检查部署与端口 |
| Netty 接收截断 | 应用层长度校验计数 | 调大 `RCVBUF_ALLOCATOR` |
| 解码异常被吞 | `exceptionCaught` 日志与计数 | 解码失败计数并采样日志 |

经验做法是**端到端编号**：发送方给每个报文打 `(源 id, seq)`，接收方按源统计空洞数量，这样能直接算出「丢包率」，再和上表的计数器对照，定位丢在哪一层。

## 常见坑

1. **想用 ServerBootstrap 写 UDP 服务。** UDP 没有 accept 和子 Channel，必须用 `Bootstrap`。
2. **大报文被静默截断。** 默认接收分配器 2048 字节，超出部分直接没了；要么限制报文大小，要么调大分配器并做长度校验。
3. **依赖 IP 分片发大报文。** 一片丢全包丢，丢包率按片数放大，还可能被防火墙丢弃。
4. **只设 SO_RCVBUF 不改 rmem_max。** 设置值被内核上限截断且不报错，用 `ss -uamn` 看实际 `rb`。
5. **把对端状态存在 Channel attr 里。** 所有对端共用一个 Channel，状态会互相覆盖；要按 `sender()` 建表并设置过期。
6. **以为多线程 group 能并行收包。** 一个 DatagramChannel 只用一个 EventLoop；要并行就 SO_REUSEPORT 多 bind。
7. **多次 bind 共用一个非 @Sharable Handler。** 第二次 bind 时报错；用 `ChannelInitializer` 给每个 Channel 新建实例。
8. **异步处理时忘了 retain。** `SimpleChannelInboundHandler` 返回后会释放报文，交给业务线程的 content 已经是 refCnt 0。

## 自测题

> [!QUESTION] IPv4、MTU 1500 时 UDP 单报文最大不分片载荷是多少？IPv6 呢？
> IPv4：1500 − 20（IP 头）− 8（UDP 头）= 1472 字节；IPv6：1500 − 40 − 8 = 1452 字节。经过 VXLAN（MTU 1450）则只剩 1422 字节，跨公网一般保守取约 1200 字节。

> [!QUESTION] 一个报文被分成 3 片，单片丢包率 1%，整个报文丢失的概率是多少？
> 1 − 0.99³ ≈ 2.97%。任何一片丢失都会导致重组失败、整包丢弃，丢包率接近被放大 3 倍，这就是要把报文控制在 MTU 以内的原因。

> [!QUESTION] 峰值 20 万 pps，最长停顿 20 ms，socket 接收缓冲大约要多大？只改代码够吗？
> 停顿期间到达 200,000 × 0.02 = 4,000 个报文，按每个 truesize 约 2 KB 估算需要约 8 MB。只调 SO_RCVBUF 不够，它会被 net.core.rmem_max 截断且不报错，要同时调大 rmem_max，并用 UdpRcvbufErrors 和 ss -uamn 验证。

> [!QUESTION] 为什么 NioEventLoopGroup(8) 跑一个 UDP 服务，CPU 只有一个核在忙？怎么扩展？
> 一个 DatagramChannel 只注册到一个 EventLoop，所有报文都在这一个线程上处理。Linux 上用 EpollDatagramChannel 开启 SO_REUSEPORT，对同一端口 bind 多次，内核按四元组哈希分发，同一对端固定落在同一个 socket，状态不用跨线程。

> [!QUESTION] 对端发来 3000 字节的报文，Netty 默认配置下业务会看到什么？
> 只看到前 2048 字节，没有异常，剩余部分被丢弃。NioDatagramChannel 默认使用固定 2048 字节的接收分配器；协议允许大报文时要调大 RCVBUF_ALLOCATOR，并在报文头加长度字段检测截断。

> [!QUESTION] 自己在 UDP 上做可靠传输，最少要哪些零件？
> 序列号（识别丢失、乱序、重复）、ACK（累计 + 选择性）、基于 RTT 的重传定时器与指数退避、接收端去重窗口、业务幂等，以及控制在途数量的发送节奏。工作量很大，生产上优先评估 QUIC 等成熟协议。
