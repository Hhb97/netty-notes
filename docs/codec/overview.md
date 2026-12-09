---
level: 进阶
tags: [编解码, ByteToMessageDecoder, cumulator, ReplayingDecoder, 消息边界]
summary: ByteToMessageDecoder 的调用契约、MERGE 与 COMPOSITE 两种累积策略怎么选、decode 里为什么要用 readRetainedSlice，以及 ReplayingDecoder 省事背后的代价。
---

# 编解码器体系与消息边界

> [!ABSTRACT] 一句话版本
> - 解码要分两层：**先定边界**（哪几个字节是一帧），**再定语义**（这帧是什么消息）。换序列化只动第二层。
> - `ByteToMessageDecoder` 自带累积缓冲，并且**构造时就禁止 `@Sharable`**——它天生有状态。
> - 一次读里 `decode()` 会被**反复调用**，直到它不再消费字节或不再产出消息；`out` 里每加一个对象就是一次独立的 `channelRead`。
> - 累积策略有 MERGE（默认，拷贝）和 COMPOSITE（零拷贝但索引更慢）两种，大帧多的场景值得实测后者。
> - 往 `out` 里放 `ByteBuf` 必须用 `readRetainedSlice()`，因为累积缓冲会被框架释放。

> [!NOTE] 分工
> 本页讲**解码器体系与累积机制**。
> 长度字段的五个参数怎么算见 [粘包拆包实战](#/codec/framing)；协议版本与序列化兼容见 [协议版本与兼容性](#/codec/serialization)；读侧背压见 [写缓冲与背压](#/perf/backpressure)。

## 一、三类编解码器与分层

| 类型 | 方向 | 典型基类 | 能不能 `@Sharable` |
| --- | --- | --- | --- |
| 字节 → 消息 | inbound | `ByteToMessageDecoder` | **不能**，构造时就会拒绝 |
| 消息 → 消息 | 双向 | `MessageToMessageDecoder` / `Encoder` | 无状态时可以 |
| 消息 → 字节 | outbound | `MessageToByteEncoder` | 无状态时可以 |

`ByteToMessageDecoder` 的构造函数里会调 `ensureNotSharable()`：只要这个类标了 `@Sharable`，**创建实例时就直接抛异常**，而不是等到线上串话才发现。这是 Netty 替你做的一次强制约束——因为它内部必然持有累积缓冲，共享一定出错。

<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 1：从字节流到业务消息的四层解码，每层只解决一个问题">
<text class="ts" x="380" y="24" text-anchor="middle">解码分层：先定边界，再定语义</text>
<rect class="b1" x="25" y="65" width="125" height="46" rx="9"/>
<rect class="b2" x="175" y="65" width="165" height="46" rx="9"/>
<rect class="b3" x="365" y="65" width="120" height="46" rx="9"/>
<rect class="b5" x="510" y="65" width="110" height="46" rx="9"/>
<rect class="b1" x="645" y="65" width="90" height="46" rx="9"/>
<line class="l" x1="150" y1="88" x2="175" y2="88" marker-end="url(#arr)"/>
<line class="l" x1="340" y1="88" x2="365" y2="88" marker-end="url(#arr)"/>
<line class="l" x1="485" y1="88" x2="510" y2="88" marker-end="url(#arr)"/>
<line class="l" x1="620" y1="88" x2="645" y2="88" marker-end="url(#arr)"/>
<text class="ts" x="87" y="79" text-anchor="middle" dominant-baseline="middle">Socket 字节流</text>
<text class="ts" x="87" y="98" text-anchor="middle" dominant-baseline="middle">半包 / 粘包</text>
<text class="ts" x="257" y="79" text-anchor="middle" dominant-baseline="middle">ByteToMessageDecoder</text>
<text class="ts" x="257" y="98" text-anchor="middle" dominant-baseline="middle">累积缓冲</text>
<text class="ts" x="425" y="79" text-anchor="middle" dominant-baseline="middle">帧解码</text>
<text class="ts" x="425" y="98" text-anchor="middle" dominant-baseline="middle">长度 / 分隔符</text>
<text class="ts" x="565" y="79" text-anchor="middle" dominant-baseline="middle">消息解码</text>
<text class="ts" x="565" y="98" text-anchor="middle" dominant-baseline="middle">JSON / Protobuf</text>
<text class="ts" x="690" y="79" text-anchor="middle" dominant-baseline="middle">业务 Handler</text>
<text class="ts" x="690" y="98" text-anchor="middle" dominant-baseline="middle">处理</text>
<rect class="bg" x="20" y="178" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="190" text-anchor="middle" dominant-baseline="middle">半包由框架累积 · 帧长度必须设上限 · 异常后关连接</text>
</svg>
<figcaption>图 1：从字节流到业务消息的四层解码，每层只解决一个问题</figcaption>
</figure>

分层的实际收益：换序列化（JSON → Protobuf）只替换第三层，帧格式和累积逻辑一行不用动；反过来调整帧头（加个 traceId）也不影响业务解码。

## 二、`decode()` 的调用契约

写解码器之前必须知道框架会怎么调它，否则很容易写出死循环或漏帧：

1. 一次 `channelRead` 里，框架**循环调用** `decode()`；
2. 每轮结束后检查两件事——**输入的可读字节有没有减少**，**`out` 里有没有新增对象**；
3. 两者都没变化就跳出循环，等下一批数据；
4. 连接关闭时额外调一次 `decodeLast()`，给你机会处理残留字节。

由此推出两条必须遵守的规则：

- **字节不够时直接 `return`，不要消费任何字节**。消费了又不产出，框架会认为还有进展，继续调你——轻则空转，重则把半包吃掉。
- **一次 `decode()` 只解一帧就返回**。剩下的交给下一轮循环，代码更简单，框架也会正确处理。

`out` 里每 `add` 一个对象，就会向下游触发一次独立的 `channelRead`。所以粘包时一次读事件可能产生 N 次 `channelRead`——业务 Handler 不能假设"一次读对应一条消息"。

## 三、累积策略：MERGE 还是 COMPOSITE

<figure class="fig">
<svg viewBox="0 0 760 250" class="dg" role="img" aria-label="图 2：MERGE 累积器拷贝合并，COMPOSITE 累积器用组合缓冲避免拷贝">
<rect class="bg" x="20" y="40" width="350" height="160" rx="10"/>
<text class="th" x="195" y="62" text-anchor="middle">MERGE（默认）</text>
<rect class="b1" x="40" y="78" width="140" height="34" rx="8"/>
<text class="ts" x="110" y="95" text-anchor="middle" dominant-baseline="middle">已累积 10KB</text>
<rect class="b1" x="200" y="78" width="140" height="34" rx="8"/>
<text class="ts" x="270" y="95" text-anchor="middle" dominant-baseline="middle">新到 10KB</text>
<line class="l" x1="110" y1="112" x2="110" y2="140" marker-end="url(#arr)"/>
<line class="l" x1="270" y1="112" x2="270" y2="140" marker-end="url(#arr)"/>
<rect class="b2" x="40" y="142" width="300" height="42" rx="8"/>
<text class="tb" x="190" y="158" text-anchor="middle" dominant-baseline="middle">新分配 20KB 并拷贝</text>
<text class="ts" x="190" y="176" text-anchor="middle" dominant-baseline="middle">大帧会反复扩容+拷贝</text>
<rect class="bg" x="390" y="40" width="350" height="160" rx="10"/>
<text class="th" x="565" y="62" text-anchor="middle">COMPOSITE</text>
<rect class="b1" x="410" y="78" width="140" height="34" rx="8"/>
<text class="ts" x="480" y="95" text-anchor="middle" dominant-baseline="middle">已累积 10KB</text>
<rect class="b1" x="570" y="78" width="140" height="34" rx="8"/>
<text class="ts" x="640" y="95" text-anchor="middle" dominant-baseline="middle">新到 10KB</text>
<line class="la" x1="480" y1="112" x2="480" y2="140" marker-end="url(#arr-a)"/>
<line class="la" x1="640" y1="112" x2="640" y2="140" marker-end="url(#arr-a)"/>
<rect class="b3" x="410" y="142" width="300" height="42" rx="8"/>
<text class="tb" x="560" y="158" text-anchor="middle" dominant-baseline="middle">组成 CompositeByteBuf</text>
<text class="ts" x="560" y="176" text-anchor="middle" dominant-baseline="middle">不拷贝，但索引更慢</text>
<text class="ts" x="380" y="228" text-anchor="middle">大帧多、半包多 → 试 COMPOSITE；小帧为主 → 保持 MERGE</text>
</svg>
<figcaption>图 2：MERGE 省索引开销，COMPOSITE 省内存拷贝，取舍点在帧的大小</figcaption>
</figure>

默认是 `MERGE_CUMULATOR`：把新到的字节**拷贝**进一个连续缓冲。小帧场景下这是最优解——拷贝几十字节的成本远低于维护组合结构。

`COMPOSITE_CUMULATOR` 用 `CompositeByteBuf` 把多段内存串起来，不拷贝。代价是后续每次 `getByte(i)` 都要先定位落在哪一段，索引操作变慢。

```java
public class MyDecoder extends ByteToMessageDecoder {
    public MyDecoder() {
        setCumulator(COMPOSITE_CUMULATOR);   // 只在实测有收益时才换
    }
}
```

什么时候值得换：**单帧大（几百 KB 以上）且经常半包**。此时 MERGE 会反复分配更大的缓冲并整体拷贝——一个 1 MB 的帧分 100 次到达，最坏情况下是上百次扩容和累计几十 MB 的拷贝量。

什么时候别换：帧小、或者解码时要做大量随机位置访问。先压测再决定，这是个需要数据支撑的选择，不是默认优化项。

## 四、消息边界的三种做法

| 做法 | 适合 | 注意 |
| --- | --- | --- |
| 固定长度 | 定长心跳、简单信令 | 浪费带宽，扩展性差 |
| 分隔符 | 文本协议（Redis、HTTP 行） | 必须处理转义，且要设最大长度 |
| **长度字段** | 自定义二进制协议 | 最通用，见 [粘包拆包实战](#/codec/framing) |

选择依据是**协议可控性**：协议由你定义就优先长度字段；要兼容既有文本协议才用分隔符。分隔符方案最容易被忽略的一点是——**没有最大长度限制的分隔符解码器等于没有上限**，一个不含分隔符的超长流能把累积缓冲撑爆。`DelimiterBasedFrameDecoder` 的第一个参数就是 `maxFrameLength`，别图省事传个巨大值。

## 五、上限、异常与背压

**上限是必需项，不是优化项。** 任何解码器都要设最大帧长，否则一个声称 2 GB 的帧就能把堆外内存打满。

**解码异常必须关连接。** 帧边界一旦不可信，继续读只会错上加错：

```java
@Override
public void exceptionCaught(ChannelHandlerContext ctx, Throwable cause) {
    log.warn("decode failed, peer={}, readable={}",
             ctx.channel().remoteAddress(), buf.readableBytes(), cause);
    ctx.close();
}
```

**解码快不等于处理得完。** 业务处理慢时，解出来的消息会在下游堆积，而解码器还在继续产出。这时要靠水位线停止读取，见 [写缓冲与背压](#/perf/backpressure)。一个实用的习惯是把「解码成功数」和「业务处理完成数」分开打点——两条曲线分叉的位置就是瓶颈所在。

## 例子：一个最小帧解码器

```java
public class FrameDecoder extends ByteToMessageDecoder {

    private static final int MAX_FRAME = 1 << 20;   // 1 MB

    @Override
    protected void decode(ChannelHandlerContext ctx, ByteBuf in, List<Object> out) {
        if (in.readableBytes() < 4) {
            return;                                  // 连长度字段都不全，不消费任何字节
        }
        int len = in.getInt(in.readerIndex());       // get 不移动指针
        if (len <= 0 || len > MAX_FRAME) {
            throw new CorruptedFrameException("bad length: " + len);
        }
        if (in.readableBytes() < 4 + len) {
            return;                                  // 半包，原样等下一次
        }
        in.skipBytes(4);                             // 确认整帧到齐后才真正消费
        out.add(in.readRetainedSlice(len));          // 必须 retain
    }
}
```

四个关键点：

1. **用 `getInt` 而不是 `readInt`**。先探测、确认整帧到齐再 `skipBytes` 消费，就不需要 `markReaderIndex` / `resetReaderIndex` 这一对容易写漏的调用。
2. **长度非法时抛异常而不是 `ctx.close()`**。抛出去会走 `exceptionCaught`，日志和关连接逻辑集中在一处；直接 close 会让上层完全不知道发生了什么。
3. **`readRetainedSlice` 而不是 `readSlice`**。累积缓冲归框架管，它会在合适的时候释放；下游拿到的 slice 必须自己持有一份引用计数，否则会读到已回收的内存。
4. **只解一帧就返回**。框架会继续调你处理剩下的，不用自己写 `while`。

## 深化：`ReplayingDecoder` 省事在哪，代价在哪

`ReplayingDecoder` 让你可以假装数据总是齐的——直接 `in.readInt()`，不用判断长度：

```java
protected void decode(ChannelHandlerContext ctx, ByteBuf in, List<Object> out) {
    int len = in.readInt();          // 不够就"自动"等待
    out.add(in.readBytes(len));
}
```

它的实现方式是：传进来的不是普通 `ByteBuf`，而是一个包装过的 `ReplayingDecoderByteBuf`。读到数据不足时，它**抛出一个内部的 `Signal` 异常**，框架捕获后回滚读指针，等下一批数据到了再从头重放整个 `decode()`。

两个真实代价：

**① 异常驱动的流程在半包频繁时很贵。** 每次数据不足都是一次抛出—捕获—回滚—重放。局域网小帧场景几乎感觉不到，但在半包率高的公网长帧场景，这个开销会明显体现在 CPU 上。

**② `decode()` 会被重复执行，所以必须幂等。** 这是更容易出事的一条。既然失败后要从头重放，那么 `decode()` 里任何**副作用都会被执行多次**——计数器会多加、日志会重复打、往外部 Map 里写的东西会写两遍。

```java
protected void decode(ChannelHandlerContext ctx, ByteBuf in, List<Object> out) {
    counter.increment();             // 半包时会被重复计数
    int len = in.readInt();          // 可能在这里抛 Signal 回滚
    out.add(in.readBytes(len));
}
```

所以结论是：**`ReplayingDecoder` 适合写一次性的原型和结构简单的协议**；生产代码里更推荐老老实实用 `ByteToMessageDecoder` 加长度判断，代码多三行，但行为完全可预测。真要用，就保证 `decode()` 里除了读 buffer 和往 `out` 里加对象之外没有任何副作用。

## 常见坑

1. **给 `ByteToMessageDecoder` 加 `@Sharable`**
   现象：创建实例时直接抛异常。
   原因：它构造时调 `ensureNotSharable()`，因为内部必然有累积状态。
   修复：每个 Channel 一个实例，由 `ChannelInitializer` 创建。

2. **`decode()` 里消费了字节却不产出**
   现象：CPU 空转，或者半包被吃掉导致后续全部错位。
   原因：框架按"字节减少或有产出"判断是否继续调用。
   修复：数据不够时原样 `return`，不动读指针。

3. **不设最大帧长**
   现象：一个异常客户端就能打满堆外内存。
   原因：累积缓冲会按长度字段声称的大小扩容。
   修复：所有解码器都显式设上限，分隔符解码器也一样。

4. **往 `out` 里放 `readSlice()` 的结果**
   现象：下游偶发读到乱码或抛引用计数异常。
   原因：累积缓冲被框架释放后，未 retain 的 slice 就失效了。
   修复：用 `readRetainedSlice()`。

5. **在 `decode()` 里做阻塞调用**
   现象：整条 EventLoop 上的连接一起变慢。
   原因：解码跑在 EventLoop 线程上。
   修复：解码只做格式转换，业务查询挪到业务线程池。

6. **`ReplayingDecoder` 里带副作用**
   现象：计数偏高、日志重复、外部状态被写多次。
   原因：半包时 `decode()` 会被回滚并重放。
   修复：保证 `decode()` 幂等，或改用 `ByteToMessageDecoder`。

## 自测题

> [!QUESTION] `ByteToMessageDecoder` 为什么不能加 `@Sharable`？框架怎么拦？
> 它内部必然持有累积缓冲这个连接级状态。构造函数里调 `ensureNotSharable()`，标了注解就在创建实例时直接抛异常，而不是等线上串话。

> [!QUESTION] 框架按什么条件决定要不要再调一次 `decode()`？
> 每轮结束后看两件事：输入的可读字节有没有减少、`out` 里有没有新增对象。两者都没变化就跳出循环等下一批数据。

> [!QUESTION] 数据不够一帧时为什么必须原样返回、不能消费字节？
> 因为消费了却不产出，框架会认为还有进展而继续调用，轻则空转，重则把半包吃掉导致后续全部错位。

> [!QUESTION] MERGE 和 COMPOSITE 两种累积器怎么选？
> MERGE 拷贝合并，索引快，适合小帧；COMPOSITE 用 `CompositeByteBuf` 不拷贝，但索引要先定位段落，适合大帧且半包频繁的场景。需要实测，不是默认优化项。

> [!QUESTION] 往 `out` 里放 `ByteBuf` 为什么要用 `readRetainedSlice()`？
> 累积缓冲由框架负责释放。未 retain 的 slice 与它共享引用计数，缓冲一释放 slice 就指向已回收内存，下游会读到乱码或抛引用计数异常。

> [!QUESTION] `ReplayingDecoder` 的两个代价是什么？
> 一是半包时靠抛 `Signal` 异常回滚重放，异常驱动在高半包率下开销明显；二是 `decode()` 会被重复执行，任何副作用都会执行多次，必须保证幂等。
