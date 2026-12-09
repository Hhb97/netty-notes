---
level: 进阶
tags: [粘包, 拆包, LengthFieldBasedFrameDecoder, 帧设计, failFast]
summary: 把 LengthFieldBasedFrameDecoder 的五个参数算明白：长度字段量的是哪一段、半包怎么被累积、超长帧用 failFast 还是等整帧，以及两端如何用测试向量对齐。
---

# 粘包拆包：LengthFieldBasedFrameDecoder 实战

> [!ABSTRACT] 一句话版本
> - TCP 是**字节流**，`write()` 的次数和 `read()` 的次数没有任何对应关系；消息边界只能由应用层协议定义。
> - 五个参数里只有 `lengthAdjustment` 需要动脑：它把长度字段的**值**换算成「长度字段之后还要再读几个字节」。
> - 长度字段按**无符号**读取（4 字节读成 `long`），所以解码端不会溢出成负数；风险在你自己手写的编码端。
> - `failFast=true`（默认）在长度字段一超限就抛异常，不会先把几百 MB 读进内存再报错。
> - 两端对「长度是否含头」的理解必须一致，上线前用固定测试向量互发一次。

> [!NOTE] 分工
> 本页只讲**长度字段方案的参数演算与半包行为**。
> 分隔符、定长等其它划边界方式，以及 cumulation 的扩容策略，见 [编解码器总览](#/codec/overview)；序列化格式的选择见 [序列化选型](#/codec/serialization)。

## 一、为什么一定会粘包拆包

这不是 Netty 的问题，是 TCP 的定义。发送端调用 `write()` 只是把字节拷进内核发送缓冲，内核按自己的节奏切分成段发出去，切在哪里由三件事决定：

- **MSS**：以太网上典型值 1460 字节。一次 `write()` 10 KB 的数据，至少会被切成 7 个段；
- **Nagle 算法**：小包可能被攒在一起再发，于是两次 `write()` 合成一个段；
- **接收缓冲与读取时机**：接收端一次 `read()` 拿到多少，取决于调用时缓冲里积了多少。

所以同样是发 3 条消息，接收端可能一次读到 3 条（粘包）、也可能读 5 次才凑齐第 1 条（拆包）。**这两种情况必须同时处理**，只测其中一种的代码上线必崩。

## 二、五个参数量的是哪一段

```java
new LengthFieldBasedFrameDecoder(
    maxFrameLength,        // 帧长上限，超过就抛 TooLongFrameException
    lengthFieldOffset,     // 长度字段从第几个字节开始
    lengthFieldLength,     // 长度字段占几字节：只能是 1 / 2 / 3 / 4 / 8
    lengthAdjustment,      // 在长度字段的值上加多少，才是「还要再读几字节」
    initialBytesToStrip);  // 解出整帧后，从头剥掉几个字节再往下传
```

<figure class="fig">
<svg viewBox="0 0 760 250" class="dg" role="img" aria-label="图 1：长度字段的四个参数分别量的是哪一段字节">
<text class="ts" x="380" y="22" text-anchor="middle">帧格式 [magic 2B][len 4B][body]</text>
<line class="la" x1="60" y1="46" x2="156" y2="46" marker-end="url(#arr-a)"/>
<text class="ts" x="108" y="38" text-anchor="middle">offset=2</text>
<line class="la" x1="164" y1="46" x2="316" y2="46" marker-end="url(#arr-a)"/>
<text class="ts" x="240" y="38" text-anchor="middle">lenLen=4</text>
<rect class="b1" x="60" y="58" width="100" height="48" rx="8"/>
<text class="tb" x="110" y="76" text-anchor="middle" dominant-baseline="middle">magic</text>
<text class="ts" x="110" y="94" text-anchor="middle" dominant-baseline="middle">2 字节</text>
<rect class="b3" x="160" y="58" width="160" height="48" rx="8"/>
<text class="tb" x="240" y="76" text-anchor="middle" dominant-baseline="middle">length</text>
<text class="ts" x="240" y="94" text-anchor="middle" dominant-baseline="middle">4 字节</text>
<rect class="b2" x="320" y="58" width="380" height="48" rx="8"/>
<text class="tb" x="510" y="76" text-anchor="middle" dominant-baseline="middle">body</text>
<text class="ts" x="510" y="94" text-anchor="middle" dominant-baseline="middle">业务数据</text>
<text class="tm" x="60" y="124" text-anchor="middle">0</text>
<text class="tm" x="160" y="124" text-anchor="middle">2</text>
<text class="tm" x="320" y="124" text-anchor="middle">6</text>
<rect class="bg" x="60" y="144" width="640" height="94" rx="10"/>
<text class="ts" x="380" y="168" text-anchor="middle">① len 只数 body → offset=2 lenLen=4 adjust=0 strip=6</text>
<text class="ts" x="380" y="194" text-anchor="middle">② len 数整帧 → offset=2 lenLen=4 adjust=-6 strip=0</text>
<text class="ts" x="380" y="222" text-anchor="middle">adjust 把 len 的值换算成「长度字段之后还要读几字节」</text>
</svg>
<figcaption>图 1：同一个帧格式，len 的含义不同，adjust 就差了 6</figcaption>
</figure>

推导方式固定：设长度字段读出来的值是 `L`，长度字段结束的位置是 `offset + lenLen`，整帧总长是 `T`，那么

```text
还要再读的字节数 = T - (offset + lenLen) = L + adjustment
⇒ adjustment = T - L - offset - lenLen
```

代进图里的两种约定：

- 约定 ①，`L` = body 长度，`T` = 6 + L → `adjustment = (6+L) - L - 2 - 4 = 0`
- 约定 ②，`L` = 整帧长度 = `T` → `adjustment = T - T - 2 - 4 = -6`

## 三、三组常见格式

| 帧格式 | len 的含义 | offset | lenLen | adjust | strip |
| --- | --- | --- | --- | --- | --- |
| `[len][body]` | body 长度 | 0 | 4 | 0 | 4 |
| `[magic][len][body]` | body 长度 | 2 | 4 | 0 | 6 |
| `[magic][len][body]` | 整帧长度 | 2 | 4 | -6 | 0 |

`initialBytesToStrip` 决定业务 Handler 收到的是**整帧**还是**纯 body**。想自己解析 magic 做协议版本判断就设 0，不想管头就剥掉。

> [!WARNING] strip 不能大于帧长
> `initialBytesToStrip` 超过实际帧长时抛 `CorruptedFrameException`。变长头部的协议别把 strip 写死。

## 四、半包是怎么被攒起来的

解码器内部有一个累积缓冲（cumulation）。每次 `channelRead` 把新到的字节追加进去，然后尝试解一帧：字节不够就**返回 null**，什么都不往下传，等下一次读。

<figure class="fig">
<svg viewBox="0 0 760 270" class="dg" role="img" aria-label="图 2：一个 26 字节的帧经过三次 read 才被解出来">
<text class="ts" x="380" y="26" text-anchor="middle">帧格式 [magic 2B][len 4B][body 20B]，len 数整帧 = 26</text>
<rect class="b1" x="25" y="52" width="120" height="44" rx="8"/>
<text class="tb" x="85" y="68" text-anchor="middle" dominant-baseline="middle">read #1</text>
<text class="ts" x="85" y="86" text-anchor="middle" dominant-baseline="middle">到达 4 字节</text>
<line class="l" x1="145" y1="74" x2="175" y2="74" marker-end="url(#arr)"/>
<rect class="b3" x="175" y="52" width="200" height="44" rx="8"/>
<text class="tm" x="275" y="68" text-anchor="middle" dominant-baseline="middle">cumulation 4B</text>
<text class="ts" x="275" y="86" text-anchor="middle" dominant-baseline="middle">连帧头都不全</text>
<line class="l" x1="375" y1="74" x2="405" y2="74" marker-end="url(#arr)"/>
<rect class="b" x="405" y="52" width="330" height="44" rx="8"/>
<text class="ts" x="570" y="74" text-anchor="middle" dominant-baseline="middle">返回 null，不往下传</text>
<rect class="b1" x="25" y="122" width="120" height="44" rx="8"/>
<text class="tb" x="85" y="138" text-anchor="middle" dominant-baseline="middle">read #2</text>
<text class="ts" x="85" y="156" text-anchor="middle" dominant-baseline="middle">到达 8 字节</text>
<line class="l" x1="145" y1="144" x2="175" y2="144" marker-end="url(#arr)"/>
<rect class="b3" x="175" y="122" width="200" height="44" rx="8"/>
<text class="tm" x="275" y="138" text-anchor="middle" dominant-baseline="middle">cumulation 12B</text>
<text class="ts" x="275" y="156" text-anchor="middle" dominant-baseline="middle">读出 len = 26</text>
<line class="l" x1="375" y1="144" x2="405" y2="144" marker-end="url(#arr)"/>
<rect class="b" x="405" y="122" width="330" height="44" rx="8"/>
<text class="ts" x="570" y="144" text-anchor="middle" dominant-baseline="middle">还差 14 字节，仍返回 null</text>
<rect class="b1" x="25" y="192" width="120" height="44" rx="8"/>
<text class="tb" x="85" y="208" text-anchor="middle" dominant-baseline="middle">read #3</text>
<text class="ts" x="85" y="226" text-anchor="middle" dominant-baseline="middle">到达 14 字节</text>
<line class="l" x1="145" y1="214" x2="175" y2="214" marker-end="url(#arr)"/>
<rect class="b2" x="175" y="192" width="200" height="44" rx="8"/>
<text class="tm" x="275" y="208" text-anchor="middle" dominant-baseline="middle">cumulation 26B</text>
<text class="ts" x="275" y="226" text-anchor="middle" dominant-baseline="middle">整帧到齐</text>
<line class="la" x1="375" y1="214" x2="405" y2="214" marker-end="url(#arr-a)"/>
<rect class="b2" x="405" y="192" width="330" height="44" rx="8"/>
<text class="ts" x="570" y="214" text-anchor="middle" dominant-baseline="middle">解出 1 帧，交给下一个 Handler</text>
<text class="ts" x="380" y="260" text-anchor="middle">解不出来就什么都不传，这是半包处理的全部秘密</text>
</svg>
<figcaption>图 2：字节不够就返回 null，攒够为止——半包逻辑不需要你写一行代码</figcaption>
</figure>

两个要注意的后果：

- **一次 `channelRead` 可能产出 0 帧，也可能产出多帧**。如果上一次读里粘了 3 条消息，解码器会在同一次事件里连续往下传 3 次。业务 Handler 不能假设"一次读对应一条消息"。
- **累积缓冲会随最大帧长增长**。一个 1 MB 的帧被拆成 100 个 10 KB 的包到达时，cumulation 会一路扩到 1 MB，中间伴随多次拷贝。所以 `maxFrameLength` 不只是安全参数，也是**内存水位参数**。

## 五、超长帧：failFast 与失败后的恢复

长度字段一旦被噪声或协议不一致写坏，可能读出一个天文数字。解码器的应对分两种：

```java
new LengthFieldBasedFrameDecoder(
    64 * 1024, 2, 4, -6, 0,
    true);   // failFast：默认就是 true
```

- `failFast = true`（默认）：**长度字段刚读出来就比对上限**，超限立刻抛 `TooLongFrameException`，不会把后面的字节读进内存；
- `failFast = false`：先把整帧读完再抛。除非协议要求丢弃完整帧后继续同步，否则没有理由关掉它。

抛异常之后解码器会进入丢弃模式，跳过剩余字节尝试重新对齐。但**对齐点是算出来的，不是找出来的**——如果长度字段本身不可信，跳过的字节数也不可信，很可能一路错下去。

> [!CAUTION] 别指望自动重新同步
> 帧边界一旦错乱，继续在这条连接上读通常只会错上加错。稳妥做法是在 `exceptionCaught` 里记录上下文（对端地址、已读字节、长度字段的原始十六进制）然后 `ctx.close()`，让上层重连。

`maxFrameLength` 怎么定：取业务 P99 帧长的 2～4 倍，再对照内存预算验算。比如 2 万连接、`maxFrameLength` 设 1 MB，最坏情况下光累积缓冲就可能吃掉 20 GB 堆外内存——这个数算出来就知道该把上限调到多少了。

## 例子：一组可复制的测试向量

约定 `magic = 0xCAFE`，`len` 为 4 字节大端、数整帧长度（含 magic 与 len 自身）。解码器参数 `(maxFrameLength=65536, offset=2, lenLen=4, adjust=-6, strip=0)`。

```text
空 body：    CA FE 00 00 00 06
1 字节 body：CA FE 00 00 00 07 2A
10 字节 body：CA FE 00 00 00 10 01 02 03 04 05 06 07 08 09 0A
超限：       CA FE 00 01 00 07          → 期望 TooLongFrameException
```

逐字节走一遍第二条：

```text
offset=2  → 从第 2 字节开始读长度字段
lenLen=4  → 读 00 00 00 07，无符号，L = 7
adjust=-6 → 长度字段之后还要读 7 + (-6) = 1 字节
已读 2+4=6 字节，再读 1 字节 → 整帧 7 字节 ✓
strip=0   → 整帧 CA FE 00 00 00 07 2A 原样往下传
```

把这四条写成单元测试，用 `EmbeddedChannel` 验证，并且**按字节逐个喂进去**，这样半包路径才真的被覆盖：

```java
EmbeddedChannel ch = new EmbeddedChannel(
        new LengthFieldBasedFrameDecoder(65536, 2, 4, -6, 0));
byte[] frame = {(byte) 0xCA, (byte) 0xFE, 0, 0, 0, 7, 0x2A};
for (byte b : frame) {                      // 一次只喂 1 字节
    ch.writeInbound(Unpooled.wrappedBuffer(new byte[]{b}));
}
ByteBuf out = ch.readInbound();
assertEquals(7, out.readableBytes());
out.release();
```

一次喂一个字节能同时测出两类 bug：半包没处理，以及解码器错误地消费了不属于本帧的字节。

## 深化：字节序和"谁来数自己"是最容易踩的两处

**① 字节序默认是大端。** `LengthFieldBasedFrameDecoder` 按网络字节序读长度字段。如果对端是用 C 结构体直接 `memcpy` 发出来的，x86 上就是小端，两边会对不上——现象是长度字段读出来是个荒谬的大数，然后立刻 `TooLongFrameException`。Netty 提供了带 `ByteOrder` 参数的构造器，但**更该做的是在协议文档里把字节序写死**，而不是在解码端迁就。

**② 长度字段数不数自己。** 这是跨团队联调最常见的一天期扣分点。`[magic][len][body]` 这个格式，`len` 可以是 body 长度、可以是 `len+body` 长度、也可以是整帧长度，三种都见过，对应的 `adjustment` 分别是 `0`、`-4`、`-6`。文档只写"长度字段"四个字等于没写。

关于溢出，要分清两端：

- **解码端不会溢出**。`lengthFieldLength=4` 时按无符号读成 `long`，取值范围 0 ～ 2³²-1，不存在负数。
- **编码端可能溢出**。你自己写 `buf.writeInt(totalLength)` 时，`totalLength` 是 `int`，超过 2³¹-1 就是负数了。不过实际上任何合理的 `maxFrameLength` 都远小于 2 GB，真触发这个的前提是帧长已经完全失控。

还有一个容易漏的约束：`lengthFieldLength` **只能取 1、2、3、4、8**，其它值直接抛 `IllegalArgumentException`。想用 6 字节长度字段的自定义协议，得自己写解码器。

## 常见坑

1. **两端对「长度是否含头」理解不一致**
   现象：联调时服务端一直 `TooLongFrameException` 或解出的 body 少几个字节。
   原因：`adjustment` 算错，差值恰好等于头部长度。
   修复：用上面那组测试向量互发一次，比对文档快得多。

2. **`maxFrameLength` 设成 `Integer.MAX_VALUE`**
   现象：一个异常客户端就能把堆外内存打满。
   原因：累积缓冲会一路扩容到长度字段声称的大小。
   修复：按 P99 帧长的 2～4 倍设定，并按连接数验算总内存。

3. **超长帧后继续在同一条连接上读**
   现象：错误像滚雪球，日志里连续刷 `CorruptedFrameException`。
   原因：帧边界已不可信，重新对齐的位置同样不可信。
   修复：记录上下文后 `ctx.close()`，让客户端重连。

4. **只测了粘包没测半包**
   现象：本地与测试环境都正常，上线后偶发丢包或解码错乱。
   原因：局域网下一个小帧通常一次读完，半包路径从没被执行过。
   修复：用 `EmbeddedChannel` 按字节逐个喂入。

5. **忽略字节序**
   现象：长度字段读出来是个几十亿的数。
   原因：对端是小端直接发结构体。
   修复：协议文档写死大端；确需小端时用带 `ByteOrder` 的构造器。

6. **假设一次 `channelRead` 只对应一条消息**
   现象：高并发下部分消息被漏处理。
   原因：粘包时一次事件会连续产出多帧。
   修复：业务 Handler 只处理单条消息，不做跨事件的计数假设。

## 自测题

> [!QUESTION] TCP 为什么会粘包拆包？
> TCP 是字节流协议，没有消息边界。内核按 MSS（以太网典型 1460 字节）切分、Nagle 可能合并小包、接收端一次 `read()` 拿到多少取决于缓冲里积了多少，所以 `write()` 次数和 `read()` 次数没有对应关系。

> [!QUESTION] `lengthAdjustment` 怎么推导？
> 设长度字段的值为 L、整帧长为 T，则 `adjustment = T - L - lengthFieldOffset - lengthFieldLength`。L 若是 body 长度则为 0；L 若是整帧长度（头占 6 字节）则为 -6。

> [!QUESTION] `failFast` 为什么默认开着，关掉有什么代价？
> 开着时长度字段一读出来就比对上限，超限立刻抛异常，不会把超大帧读进内存；关掉会先读完整帧再抛，一个异常客户端就能撑爆内存。

> [!QUESTION] 4 字节长度字段会不会溢出成负数？
> 解码端不会——按无符号读成 `long`，范围 0～2³²-1。风险在编码端：自己 `writeInt()` 时用的是有符号 `int`，超过 2³¹-1 会变负数。

> [!QUESTION] 为什么半包测试要一次只喂一个字节？
> 局域网下小帧通常一次读完，半包分支根本不会执行。按字节逐个喂入能强制走完累积路径，同时暴露"解码器多消费了不属于本帧的字节"这类 bug。

> [!QUESTION] `maxFrameLength` 除了防攻击还有什么作用？
> 它同时是内存水位参数。累积缓冲会扩容到长度字段声称的大小，所以「连接数 × maxFrameLength」就是最坏情况下的堆外内存占用，必须算一遍再定值。
