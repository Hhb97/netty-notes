---
level: 进阶
tags: [EmbeddedChannel, 单元测试, JUnit 5, LocalChannel, 泄漏检测]
summary: 用 EmbeddedChannel 在无 Socket、无线程的环境里驱动 Handler：碎片输入、异常与关闭、ByteBuf 泄漏、定时逻辑，再用 LocalChannel 和真实端口补齐集成测试。
---

# EmbeddedChannel 与 Handler 单元测试

> [!ABSTRACT] 一句话版本
> - `EmbeddedChannel` 是一个没有 Socket、事件循环跑在当前线程的 Channel：`writeInbound` / `readInbound`、`writeOutbound` / `readOutbound` 让测试直接站在 pipeline 两端。
> - 解码器一定要用「拆成 1 字节逐个喂」和「多帧粘在一起」两种输入测试，并断言所有输入 `ByteBuf` 的 `refCnt()` 归零。
> - EmbeddedChannel 测不到线程、背压和真实 TCP 行为；这些交给 `LocalChannel` 与真实端口的集成测试。

## 一、为什么先用 EmbeddedChannel

Handler 的 bug 大多是「输入边界」和「资源归属」问题：半包没处理、异常没关连接、ByteBuf 少 release 一次。用真实客户端 + 服务端去复现，需要启动端口、控制 TCP 分段、等待异步结果，测试又慢又不稳定。`EmbeddedChannel` 把这些都拿掉了：

- **没有 Socket**：写到 head 的出站消息进入 `outboundMessages` 队列，到达 tail 的入站消息进入 `inboundMessages` 队列；
- **没有额外线程**：`EmbeddedEventLoop.inEventLoop()` 恒为 true，pipeline 事件在测试线程里同步执行；通过 `execute()` / `schedule()` 投递的任务进入它的队列，调用 `runPendingTasks()` 才会执行；
- **异常不丢**：传到 tail 仍未处理的异常被记录下来，在下一次 `writeInbound` / `writeOutbound` / `finish` / `checkException()` 时**重新抛给测试**。

<figure class="fig">
<svg viewBox="0 0 760 280" class="dg" role="img" aria-label="图 1：被测 Handler 放进 EmbeddedChannel，测试代码站在 pipeline 两端驱动输入并读取输出">
<text class="ts" x="380" y="20" text-anchor="middle">被测 Handler 放进 EmbeddedChannel：输入、输出、任务、异常都由测试直接驱动</text>
<rect class="bg" x="200" y="38" width="350" height="164" rx="9"/>
<text class="ts" x="375" y="52" text-anchor="middle" dominant-baseline="middle">EmbeddedChannel 的 pipeline</text>
<rect class="b1" x="20" y="66" width="160" height="44" rx="8"/>
<text class="ts" x="100" y="80" text-anchor="middle" dominant-baseline="middle">测试：writeInbound(buf)</text>
<text class="ts" x="100" y="98" text-anchor="middle" dominant-baseline="middle">可多次调用，拆碎数据</text>
<line class="l" x1="180" y1="88" x2="213" y2="88" marker-end="url(#arr)"/>
<rect class="b3" x="215" y="66" width="145" height="44" rx="8"/>
<text class="ts" x="287" y="80" text-anchor="middle" dominant-baseline="middle">Decoder（被测）</text>
<text class="ts" x="287" y="98" text-anchor="middle" dominant-baseline="middle">decode(ctx, in, out)</text>
<line class="l" x1="360" y1="88" x2="393" y2="88" marker-end="url(#arr)"/>
<rect class="b" x="395" y="66" width="140" height="44" rx="8"/>
<text class="ts" x="465" y="80" text-anchor="middle" dominant-baseline="middle">Inbound Handler</text>
<text class="ts" x="465" y="98" text-anchor="middle" dominant-baseline="middle">channelRead</text>
<line class="l" x1="535" y1="88" x2="568" y2="88" marker-end="url(#arr)"/>
<rect class="b2" x="570" y="66" width="170" height="44" rx="8"/>
<text class="ts" x="655" y="80" text-anchor="middle" dominant-baseline="middle">inboundMessages 队列</text>
<text class="ts" x="655" y="98" text-anchor="middle" dominant-baseline="middle">readInbound() 取出</text>
<rect class="b2" x="20" y="146" width="160" height="44" rx="8"/>
<text class="ts" x="100" y="160" text-anchor="middle" dominant-baseline="middle">outboundMessages 队列</text>
<text class="ts" x="100" y="178" text-anchor="middle" dominant-baseline="middle">readOutbound() 取出</text>
<line class="l" x1="215" y1="168" x2="182" y2="168" marker-end="url(#arr)"/>
<rect class="b3" x="215" y="146" width="145" height="44" rx="8"/>
<text class="ts" x="287" y="160" text-anchor="middle" dominant-baseline="middle">Encoder（被测）</text>
<text class="ts" x="287" y="178" text-anchor="middle" dominant-baseline="middle">encode(ctx, msg, out)</text>
<line class="l" x1="395" y1="168" x2="362" y2="168" marker-end="url(#arr)"/>
<rect class="b" x="395" y="146" width="140" height="44" rx="8"/>
<text class="ts" x="465" y="160" text-anchor="middle" dominant-baseline="middle">Outbound Handler</text>
<text class="ts" x="465" y="178" text-anchor="middle" dominant-baseline="middle">write → ctx.write</text>
<line class="l" x1="570" y1="168" x2="537" y2="168" marker-end="url(#arr)"/>
<rect class="b1" x="570" y="146" width="170" height="44" rx="8"/>
<text class="ts" x="655" y="160" text-anchor="middle" dominant-baseline="middle">测试：writeOutbound(msg)</text>
<text class="ts" x="655" y="178" text-anchor="middle" dominant-baseline="middle">自动 flush</text>
<line class="ld" x1="375" y1="202" x2="375" y2="222" marker-end="url(#arr)"/>
<rect class="b5" x="170" y="224" width="410" height="46" rx="8"/>
<text class="ts" x="375" y="238" text-anchor="middle" dominant-baseline="middle">EmbeddedEventLoop：任务在测试线程里同步执行</text>
<text class="ts" x="375" y="257" text-anchor="middle" dominant-baseline="middle">runPendingTasks() · advanceTimeBy() · checkException()</text>
</svg>
<figcaption>图 1：测试代码站在 pipeline 两端，入站从左往右、出站从右往左，事件循环由测试线程驱动</figcaption>
</figure>

## 二、API 速查与返回值语义

| 方法 | 作用 | 返回值 / 注意 |
| --- | --- | --- |
| `writeInbound(Object...)` | 从 head 触发 `channelRead`，最后触发 `channelReadComplete` | 入站队列非空返回 true；有未处理异常直接抛出 |
| `readInbound()` | 取出到达 tail 的第一条入站消息 | 没有返回 null；泛型方法，赋值即强转 |
| `writeOutbound(Object...)` | 从 tail 写入并 flush | 出站队列非空返回 true；写失败抛出异常 |
| `readOutbound()` | 取出到达 head（「写到网络」）的消息 | 取到的 `ByteBuf` 归测试释放 |
| `finish()` | 关闭 Channel，检查异常 | 两个队列任一非空返回 true，可用来断言「没有残留」 |
| `finishAndReleaseAll()` | 关闭并 release 所有残留消息 | 适合放在 `@AfterEach` 兜底 |
| `checkException()` | 抛出记录的未处理异常 | 只检查不推进事件 |
| `runPendingTasks()` | 执行已投递任务与已到期定时任务 | `runScheduledPendingTasks()` 只跑定时任务，返回距下一个任务的纳秒数 |
| `advanceTimeBy(long, TimeUnit)` / `freezeTime()` | 推进 / 冻结 EmbeddedEventLoop 的时钟 | 较新的 4.1.x 才有，以所用版本为准 |
| `inboundMessages()` / `outboundMessages()` | 直接拿到底层队列 | 断言数量时比反复 read 方便 |

两个容易误解的点：`writeInbound` 返回 false 并不代表失败，只是「还没有完整消息产出」，这恰好是测试半包的断言点；`readInbound()` 取出的 `ByteBuf` 所有权转移给测试，**测试也要 release**，否则 PARANOID 下自己的测试会报泄漏。

## 三、解码器：碎片输入与粘包输入

真实 TCP 不保证一次 `channelRead` 恰好是一帧。最严格的测试是把一帧拆成 1 字节逐个喂进去：任何「假设 readableBytes 足够」的解码器都会在这里现形。

<figure class="fig">
<svg viewBox="0 0 760 266" class="dg" role="img" aria-label="图 2：把 10 字节的帧拆成 1 字节逐个写入，前 9 次无输出，第 10 次产出完整帧">
<text class="ts" x="380" y="20" text-anchor="middle">一帧 = 4 字节长度（值为 6）+ 6 字节内容 hello!，共 10 字节</text>
<text class="ts" x="20" y="57" dominant-baseline="middle">输入帧（hex）</text>
<rect class="b1" x="170" y="42" width="40" height="30"/>
<rect class="b1" x="210" y="42" width="40" height="30"/>
<rect class="b1" x="250" y="42" width="40" height="30"/>
<rect class="b1" x="290" y="42" width="40" height="30"/>
<rect class="b2" x="330" y="42" width="40" height="30"/>
<rect class="b2" x="370" y="42" width="40" height="30"/>
<rect class="b2" x="410" y="42" width="40" height="30"/>
<rect class="b2" x="450" y="42" width="40" height="30"/>
<rect class="b2" x="490" y="42" width="40" height="30"/>
<rect class="b2" x="530" y="42" width="40" height="30"/>
<text class="tm" x="190" y="57" text-anchor="middle" dominant-baseline="middle">00</text>
<text class="tm" x="230" y="57" text-anchor="middle" dominant-baseline="middle">00</text>
<text class="tm" x="270" y="57" text-anchor="middle" dominant-baseline="middle">00</text>
<text class="tm" x="310" y="57" text-anchor="middle" dominant-baseline="middle">06</text>
<text class="tm" x="350" y="57" text-anchor="middle" dominant-baseline="middle">68</text>
<text class="tm" x="390" y="57" text-anchor="middle" dominant-baseline="middle">65</text>
<text class="tm" x="430" y="57" text-anchor="middle" dominant-baseline="middle">6c</text>
<text class="tm" x="470" y="57" text-anchor="middle" dominant-baseline="middle">6c</text>
<text class="tm" x="510" y="57" text-anchor="middle" dominant-baseline="middle">6f</text>
<text class="tm" x="550" y="57" text-anchor="middle" dominant-baseline="middle">21</text>
<text class="ts" x="590" y="57" dominant-baseline="middle">长度头 + 内容</text>
<line class="ld" x1="190" y1="72" x2="110" y2="114" marker-end="url(#arr)"/>
<rect class="b1" x="20" y="116" width="165" height="46" rx="8"/>
<text class="ts" x="102" y="131" text-anchor="middle" dominant-baseline="middle">循环 10 次</text>
<text class="ts" x="102" y="149" text-anchor="middle" dominant-baseline="middle">writeInbound(1 字节)</text>
<line class="l" x1="185" y1="139" x2="213" y2="139" marker-end="url(#arr)"/>
<rect class="b3" x="215" y="116" width="165" height="46" rx="8"/>
<text class="ts" x="297" y="131" text-anchor="middle" dominant-baseline="middle">ByteToMessageDecoder</text>
<text class="ts" x="297" y="149" text-anchor="middle" dominant-baseline="middle">cumulation 逐字节累积</text>
<line class="l" x1="380" y1="139" x2="408" y2="139" marker-end="url(#arr)"/>
<rect class="b" x="410" y="116" width="150" height="46" rx="8"/>
<text class="ts" x="485" y="131" text-anchor="middle" dominant-baseline="middle">前 9 次返回 false</text>
<text class="ts" x="485" y="149" text-anchor="middle" dominant-baseline="middle">readInbound() == null</text>
<line class="l" x1="560" y1="139" x2="588" y2="139" marker-end="url(#arr)"/>
<rect class="b2" x="590" y="116" width="150" height="46" rx="8"/>
<text class="ts" x="665" y="131" text-anchor="middle" dominant-baseline="middle">第 10 次返回 true</text>
<text class="ts" x="665" y="149" text-anchor="middle" dominant-baseline="middle">readInbound() = 帧</text>
<rect class="b5" x="20" y="186" width="720" height="40" rx="8"/>
<text class="ts" x="380" y="206" text-anchor="middle" dominant-baseline="middle">断言：内容 = hello! · 输入 refCnt() == 0 · finish() == false（无残留消息）</text>
<rect class="bg" x="20" y="234" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="246" text-anchor="middle" dominant-baseline="middle">同一帧再按 2、3、7 字节切分跑一遍；再把两帧拼在一起测粘包</text>
</svg>
<figcaption>图 2：碎片输入测试的数据流，前 9 次只累积不产出，第 10 次凑齐后产出一帧</figcaption>
</figure>

```java
class LengthFrameDecoderTest {
    static ByteBuf frame(String body) {
        byte[] b = body.getBytes(StandardCharsets.UTF_8);
        return Unpooled.buffer().writeInt(b.length).writeBytes(b);
    }

    static EmbeddedChannel newChannel() {   // maxFrameLength=1024, 长度字段 offset 0 长 4，解码后剥掉长度头
        return new EmbeddedChannel(new LengthFieldBasedFrameDecoder(1024, 0, 4, 0, 4));
    }

    @ParameterizedTest
    @ValueSource(ints = {1, 2, 3, 7, 10})
    void decodesWhateverTheChunkSize(int chunk) {
        EmbeddedChannel ch = newChannel();
        ByteBuf input = frame("hello!");                       // 10 字节
        while (input.isReadable()) {
            int n = Math.min(chunk, input.readableBytes());
            boolean produced = ch.writeInbound(input.readRetainedSlice(n));
            assertEquals(!input.isReadable(), produced);       // 只有最后一块才产出
        }
        ByteBuf out = ch.readInbound();
        assertEquals("hello!", out.toString(StandardCharsets.UTF_8));
        out.release();
        input.release();
        assertEquals(0, input.refCnt());                       // 解码器释放了所有切片
        assertFalse(ch.finish());                              // 没有残留消息
    }

    @Test
    void splitsTwoFramesArrivingTogether() {
        EmbeddedChannel ch = newChannel();
        assertTrue(ch.writeInbound(Unpooled.wrappedBuffer(frame("a"), frame("bc"))));
        assertEquals(2, ch.inboundMessages().size());
        assertTrue(ch.finishAndReleaseAll());                  // 有残留返回 true，并全部释放
    }
}
```

`readRetainedSlice(n)` 给每一块 +1 引用计数，交给解码器后由它负责 release；输入本身最后由测试 release。最后 `refCnt() == 0` 证明这一来一回没有漏掉、也没有多放。

## 四、出站、异常与关闭

**出站 handler。** 用 `writeOutbound` 写入业务对象，再 `readOutbound` 取出最终字节。一个实用的发现：4.1 的 `LengthFieldPrepender` 为了避免拷贝，会把「长度头」和「原 body」作为**两个** `ByteBuf` 依次输出，所以要读两次；写断言前先打印 `outboundMessages().size()` 看清结构，比猜更快。

```java
@Test
void prependsLengthHeader() {
    EmbeddedChannel ch = new EmbeddedChannel(new LengthFieldPrepender(4), new StringEncoder(StandardCharsets.UTF_8));
    assertTrue(ch.writeOutbound("hi"));                 // 出站顺序：StringEncoder → LengthFieldPrepender
    ByteBuf all = Unpooled.buffer();
    for (ByteBuf b; (b = ch.readOutbound()) != null; ) {
        all.writeBytes(b);
        b.release();                                    // 读出来的 ByteBuf 归测试释放
    }
    assertEquals(2 + 4, all.readableBytes());
    assertEquals(2, all.readInt());
    assertEquals("hi", all.toString(StandardCharsets.UTF_8));
    all.release();
}
```

**异常。** 帧超长时 `LengthFieldBasedFrameDecoder` 抛 `TooLongFrameException`（`DecoderException` 的子类）。如果 pipeline 里没人处理，它会被 EmbeddedChannel 记录，并从 `writeInbound` 原样抛出：

```java
@Test
void oversizedFrameIsRejectedAndDiscarded() {
    EmbeddedChannel ch = new EmbeddedChannel(new LengthFieldBasedFrameDecoder(16, 0, 4, 0, 4));
    ByteBuf big = Unpooled.buffer().writeInt(1000).writeZero(8);   // 声称 1000 字节
    assertThrows(TooLongFrameException.class, () -> ch.writeInbound(big));
    assertEquals(0, big.refCnt());                     // 已读部分被丢弃，累积区被释放
    assertFalse(ch.finish());
}
```

**关闭行为。** 生产代码通常在 `exceptionCaught` 里关连接。这时异常已被处理，不会再抛给测试，断言点变成 Channel 状态：

```java
EmbeddedChannel ch = new EmbeddedChannel(
        new LengthFieldBasedFrameDecoder(16, 0, 4, 0, 4),
        new ChannelInboundHandlerAdapter() {
            @Override
            public void exceptionCaught(ChannelHandlerContext ctx, Throwable cause) { ctx.close(); }
        });
ch.writeInbound(Unpooled.buffer().writeInt(1000).writeZero(8));   // 不再抛出
assertFalse(ch.isOpen());                                         // 连接被关闭
```

反过来，**「本该关连接却只打了日志」**也要有测试：断言 `isOpen()` 为 false，是防止有人把 `ctx.close()` 改成 `log.warn` 的最低成本手段。

## 五、泄漏检测与时间相关逻辑

**ByteBuf 泄漏。** 在测试 JVM 上统一开 PARANOID（每次分配都跟踪）：

```xml
<!-- maven-surefire-plugin -->
<argLine>-Dio.netty.leakDetection.level=paranoid</argLine>
```

或者在测试类里 `ResourceLeakDetector.setLevel(ResourceLeakDetector.Level.PARANOID)`。但要清楚它的局限：泄漏报告（日志里的 `LEAK: ByteBuf.release() was not called before it's garbage-collected.`）依赖 GC 回收了未释放的对象、且之后又有新的跟踪分配才会输出，在短测试里**很可能根本不出现**。因此单元测试里更可靠的手段是显式断言：

- 输入：测试自己创建的 `ByteBuf`，最后 `assertEquals(0, buf.refCnt())`；
- 输出：读出来的消息测试负责 release；
- 结束：`finish()` 返回 false 说明没有残留，或者 `finishAndReleaseAll()` 兜底；
- 想让泄漏报告「让测试失败」，可以通过 `ResourceLeakDetectorFactory.setResourceLeakDetectorFactory` 注入一个覆盖 `reportTracedLeak` 的检测器来收集报告，需在 ByteBuf 相关类加载前设置，细节以所用版本源码为准。

**定时逻辑。** 自己写的、只依赖 `ctx.executor().schedule()` 的 handler，在较新的 4.1.x 上可以用 `advanceTimeBy` 精确推进时间（`EmbeddedEventLoop` 重写了当前时间的计算）：

```java
class LoginTimeoutHandler extends ChannelInboundHandlerAdapter {
    private ScheduledFuture<?> timeout;
    @Override public void channelActive(ChannelHandlerContext ctx) {
        timeout = ctx.executor().schedule(() -> { ctx.close(); }, 5, TimeUnit.SECONDS);
        ctx.fireChannelActive();
    }
    @Override public void channelRead(ChannelHandlerContext ctx, Object msg) {
        if (timeout != null) { timeout.cancel(false); timeout = null; }
        ctx.fireChannelRead(msg);
    }
}

@Test
void closesWhenNoLoginWithin5s() {
    EmbeddedChannel ch = new EmbeddedChannel(new LoginTimeoutHandler());
    ch.advanceTimeBy(4, TimeUnit.SECONDS);
    ch.runPendingTasks();
    assertTrue(ch.isOpen());                 // 4 s：未到期
    ch.advanceTimeBy(2, TimeUnit.SECONDS);
    ch.runPendingTasks();
    assertFalse(ch.isOpen());                // 6 s：已关闭
}
```

> [!WARNING] 4.1 的 IdleStateHandler 不吃 advanceTimeBy
> 4.1 的 `IdleStateHandler` 用 `System.nanoTime()` 计算「距上次读写过了多久」。`advanceTimeBy` 能让它的定时任务提前执行，但任务里用真实时钟一算发现还没空闲够，就按剩余时间重新调度，**不会触发 `IdleStateEvent`**。4.2 的 `IdleStateHandler` 改为从 `ctx.executor().ticker()` 取时间，才能被 EmbeddedChannel 的时钟控制。4.1 下的可行方案：业务反应逻辑直接注入事件测试（见下方例子）；IdleStateHandler 本身用很小的真实超时（如 50 ms）+ 短暂 sleep + `runPendingTasks()` 验证一次即可。

## 六、集成测试：LocalChannel 与真实端口

`LocalChannel` / `LocalServerChannel` 是 JVM 内的传输：没有 Socket 和系统调用，但有**真实的 EventLoop 线程**、真实的 Bootstrap 流程和异步回调。适合验证「多个 handler 组装后能否协作」「跨线程写回是否正确」。

```java
class EchoLocalIT {
    private final EventLoopGroup group = new DefaultEventLoopGroup(2);

    @AfterEach
    void tearDown() { group.shutdownGracefully(0, 1, TimeUnit.SECONDS).syncUninterruptibly(); }

    @Test
    void echoesOverLocalTransport() throws Exception {
        LocalAddress addr = new LocalAddress("echo-" + UUID.randomUUID());   // 地址唯一，避免用例互相干扰
        new ServerBootstrap().group(group).channel(LocalServerChannel.class)
                .childHandler(new ChannelInboundHandlerAdapter() {
                    @Override public void channelRead(ChannelHandlerContext ctx, Object msg) { ctx.writeAndFlush(msg); }
                }).bind(addr).sync();
        BlockingQueue<String> got = new LinkedBlockingQueue<>();
        Channel client = new Bootstrap().group(group).channel(LocalChannel.class)
                .handler(new SimpleChannelInboundHandler<String>() {
                    @Override protected void channelRead0(ChannelHandlerContext ctx, String msg) { got.add(msg); }
                }).connect(addr).sync().channel();
        client.writeAndFlush("ping").sync();
        assertEquals("ping", got.poll(2, TimeUnit.SECONDS));   // 带超时等待，失败不会卡死 CI
    }
}
```

LocalChannel 直接传递对象引用，不经过序列化；要覆盖编解码，就把真实的 codec 加进两端 pipeline。需要验证 TCP 参数、真实分段、native 传输或 TLS 时，再上真实端口：绑定 `new InetSocketAddress("127.0.0.1", 0)` 让内核分配空闲端口，用 `((InetSocketAddress) serverChannel.localAddress()).getPort()` 取回，避免并行 CI 里端口冲突。

| 测试层 | 覆盖 | 测不到 | 单用例耗时 |
| --- | --- | --- | --- |
| EmbeddedChannel | 单个 / 少量 handler 的输入输出、异常、release | 线程、背压、真实 TCP | 毫秒以下 |
| LocalChannel | handler 组装、Bootstrap、跨线程写回 | Socket 参数、TCP 分段、native | 毫秒级 |
| 真实端口（NIO / Epoll） | 端到端协议、TLS、ChannelOption、水位线 | 大规模并发 | 十到数百毫秒 |
| 压测环境 | 吞吐、p99、内存、长连接稳定性 | — | 分钟级 |

## 例子：心跳处理器的完整单测

被测逻辑：读空闲事件到来时发 `PING`，连续 3 次读空闲没有收到任何数据就关闭连接；收到任何数据计数清零。

```java
class HeartbeatHandler extends ChannelDuplexHandler {
    private int missed;

    @Override
    public void userEventTriggered(ChannelHandlerContext ctx, Object evt) throws Exception {
        if (evt instanceof IdleStateEvent && ((IdleStateEvent) evt).state() == IdleState.READER_IDLE) {
            if (++missed >= 3) { ctx.close(); return; }
            ctx.writeAndFlush("PING");
            return;
        }
        super.userEventTriggered(ctx, evt);
    }

    @Override
    public void channelRead(ChannelHandlerContext ctx, Object msg) throws Exception {
        missed = 0;
        super.channelRead(ctx, msg);
    }
}

@Test
void pingsTwiceThenClosesOnThirdIdle() {
    EmbeddedChannel ch = new EmbeddedChannel(new HeartbeatHandler());
    IdleStateEvent idle = IdleStateEvent.READER_IDLE_STATE_EVENT;
    ch.pipeline().fireUserEventTriggered(idle);
    ch.pipeline().fireUserEventTriggered(idle);
    assertEquals(2, ch.outboundMessages().size());       // 两次 PING
    ch.writeInbound("PONG");                             // 收到数据，计数清零
    assertEquals("PONG", ch.readInbound());
    ch.pipeline().fireUserEventTriggered(idle);          // 1
    ch.pipeline().fireUserEventTriggered(idle);          // 2
    assertTrue(ch.isOpen());
    ch.pipeline().fireUserEventTriggered(idle);          // 3 → 关闭
    assertFalse(ch.isOpen());
    ch.finishAndReleaseAll();
}
```

这里没有任何时间推进：时间相关的部分（多久算空闲）由 `IdleStateHandler` 负责，业务规则（几次算死、何时清零）由事件驱动测试覆盖，两者分开测，测试既快又稳定。用例跑完约 1 ms，可以放心放在每次提交的 CI 里。

## 深化：EmbeddedChannel 的「假」在哪里

EmbeddedChannel 足够好用，以至于容易让人以为测过了就万事大吉。它和真实 Channel 有四处关键差异：

1. **线程永远「在 EventLoop 里」。** `inEventLoop()` 恒为 true，所以「业务线程直接操作 pipeline」「非线程安全的 handler 被 `@Sharable` 共享」这类并发 bug 在这里全都隐形。只有 LocalChannel / 真实端口 + 多线程投递才能暴露。
2. **写永远立即完成。** 出站消息到达 head 就进队列，不经过 `ChannelOutboundBuffer` 的真实刷写，`isWritable()` 基本不变，`channelWritabilityChanged` 难以自然触发；背压逻辑要么在真实端口上用慢消费者验证，要么在单测里手动调用对应方法。
3. **没有 TCP 语义。** 没有 Nagle、没有 RST、没有半关闭的时序差异；`ChannelOption` 设置大多被忽略。
4. **时间默认是真实流逝的。** 不调用 `freezeTime()` 时，EmbeddedEventLoop 的时钟仍随系统时间前进，测试机卡顿可能让「4 秒时未到期」的断言偶发失败；涉及精确时间断言时先 `freezeTime()`，再用 `advanceTimeBy` 手动推进（以所用版本是否提供为准）。

结论：把 EmbeddedChannel 当作「协议与资源归属」的单元测试工具，而把「线程归属与流控」留给集成测试。两层都写，CI 里前者每次跑，后者每次合并前跑。

## 常见坑

1. **只用完整帧测试解码器**：上线后半包触发 `IndexOutOfBoundsException` 或错位解析；至少要有 1 字节切分和粘包两组输入。
2. **测试里不 release 读出的 ByteBuf**：PARANOID 下自己制造泄漏噪音，掩盖真正的问题。
3. **把 `writeInbound` 返回 false 当失败**：它只表示还没产出消息，异常是以抛出的形式出现的。
4. **以为 `advanceTimeBy` 能驱动 4.1 的 IdleStateHandler**：它内部用 `System.nanoTime()`，只会重新调度、不会发事件。
5. **投递到 `ctx.executor()` 的任务没执行**：EmbeddedEventLoop 不会自己跑队列，要调用 `runPendingTasks()`。
6. **集成测试写死端口、用 `Thread.sleep` 等结果**：并行 CI 端口冲突、时快时慢；用端口 0 和带超时的 `BlockingQueue.poll`。
7. **测试结束不关 EventLoopGroup**：线程泄漏，测试 JVM 越跑越慢，甚至无法退出。

## 自测题

> [!QUESTION] writeInbound 的返回值代表什么？handler 抛出的异常如何到达测试？
> 返回值表示调用后 inbound 队列是否非空，即「是否有消息到达了 tail」，false 不代表失败。未被任何 handler 处理、传到 tail 的异常被 EmbeddedChannel 记录，并在 `writeInbound`、`writeOutbound`、`finish` 或 `checkException()` 时重新抛出。

> [!QUESTION] 一帧 10 字节按 1 字节切分喂入 LengthFieldBasedFrameDecoder，writeInbound 的返回值序列是什么？测试结束时应断言什么？
> 前 9 次返回 false，第 10 次返回 true；然后读出一帧并校验内容，release 读出的帧和测试持有的输入，断言输入 `refCnt() == 0`，并断言 `finish()` 为 false（无残留）。

> [!QUESTION] 为什么单元测试里不能只依赖 PARANOID 泄漏报告？
> 泄漏报告要在未释放对象被 GC 回收、且之后有新的跟踪分配时才输出，短测试中往往不会发生 GC，报告可能根本不出现。显式断言 `refCnt()` 和 `finish()` 返回值是确定性的。

> [!QUESTION] 在 Netty 4.1 中如何测试「连续 3 次读空闲后关闭」？为什么不直接 advanceTimeBy？
> 用 `pipeline().fireUserEventTriggered(IdleStateEvent.READER_IDLE_STATE_EVENT)` 直接注入事件测试业务规则。4.1 的 IdleStateHandler 用 `System.nanoTime()` 计算空闲时长，`advanceTimeBy` 只会让定时任务提前运行，任务发现真实时间未到便重新调度，不会发出 IdleStateEvent。

> [!QUESTION] EmbeddedChannel、LocalChannel、真实端口三种测试各适合验证什么？
> EmbeddedChannel 验证单个 handler 的编解码、异常与 release；LocalChannel 有真实 EventLoop 线程，验证 handler 组装、Bootstrap 与跨线程写回；真实端口验证 TCP 分段、ChannelOption、TLS、native 传输与背压。

> [!QUESTION] 为什么在 EmbeddedChannel 里测不出「业务线程直接调用 pipeline」的并发 bug？
> `EmbeddedEventLoop.inEventLoop()` 恒为 true，所有事件都在测试线程同步执行，不存在多线程交错；这类问题需要用 LocalChannel 或真实端口，配合多个业务线程并发写入来暴露。
