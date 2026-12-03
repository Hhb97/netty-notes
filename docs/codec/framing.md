---
level: 进阶
tags: [粘包, 拆包, LengthFieldBasedFrameDecoder, 帧设计]
summary: LengthFieldBasedFrameDecoder 的五个参数怎么算：长度字段偏移、长度字段长度、长度调整、初始跳过的字节与剥离帧头。
---

# 粘包拆包：LengthFieldBasedFrameDecoder 实战

> [!ABSTRACT] 一句话版本
> - TCP 是字节流，没有消息边界；粘包拆包必须在应用层协议里解决。
> - 长度字段方案最通用，关键是算准 `lengthFieldOffset`、`lengthAdjustment` 与 `initialBytesToStrip`。
> - 长度字段最好包含自身或明确约定「是否含头」，否则客户端与服务端会永久错位。

## 一、五个参数的含义

```java
new LengthFieldBasedFrameDecoder(
    maxFrameLength,
    lengthFieldOffset,
    lengthFieldLength,
    lengthAdjustment,
    initialBytesToStrip);
```

- `lengthFieldOffset`：长度字段从第几个字节开始；
- `lengthFieldLength`：长度字段占几字节；
- `lengthAdjustment`：在长度字段值基础上加多少，才是整帧剩余长度；
- `initialBytesToStrip`：解出帧后剥掉前几个字节。

<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 1：长度字段参数围绕「长度值到底包含什么」展开">
<text class="ts" x="380" y="24" text-anchor="middle">格式：[magic][length][body]</text>
<rect class="b1" x="25" y="70" width="140" height="46" rx="9"/>
<rect class="b2" x="190" y="70" width="140" height="46" rx="9"/>
<rect class="b3" x="355" y="70" width="140" height="46" rx="9"/>
<rect class="b5" x="520" y="70" width="215" height="46" rx="9"/>
<line class="l" x1="165" y1="93" x2="190" y2="93" marker-end="url(#arr)"/>
<line class="l" x1="330" y1="93" x2="355" y2="93" marker-end="url(#arr)"/>
<line class="l" x1="495" y1="93" x2="520" y2="93" marker-end="url(#arr)"/>
<text class="ts" x="95" y="84" text-anchor="middle" dominant-baseline="middle">magic 2B</text>
<text class="ts" x="95" y="103" text-anchor="middle" dominant-baseline="middle">帧头</text>
<text class="ts" x="260" y="84" text-anchor="middle" dominant-baseline="middle">length 4B</text>
<text class="ts" x="260" y="103" text-anchor="middle" dominant-baseline="middle">body 长度</text>
<text class="ts" x="425" y="84" text-anchor="middle" dominant-baseline="middle">body</text>
<text class="ts" x="425" y="103" text-anchor="middle" dominant-baseline="middle">业务数据</text>
<text class="ts" x="627" y="84" text-anchor="middle" dominant-baseline="middle">对齐点</text>
<text class="ts" x="627" y="103" text-anchor="middle" dominant-baseline="middle">adjust = -6</text>
<rect class="bg" x="20" y="178" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="190" text-anchor="middle" dominant-baseline="middle">offset=2 · lenLen=4 · adjust=-6 · strip=0</text>
</svg>
<figcaption>图 1：长度字段参数围绕「长度值到底包含什么」展开</figcaption>
</figure>

## 二、两种常见帧格式

| 帧格式 | 参数 |
| --- | --- |
| `[len][body]`，len = body 长度 | offset=0, lenLen=4, adjust=0, strip=4 |
| `[magic][len][body]`，len = 整帧长度 | offset=2, lenLen=4, adjust=-6, strip=0 |

第二种里 len 包含了 magic(2) + len字段(4)，所以要减 6 才是 body 长度。

## 三、长度溢出与非法帧

解码器会先检查 `lengthField` 是否在 `[0, maxFrameLength]` 内。超限时抛 `TooLongFrameException` 并丢弃后续字节直到重新同步——但重新同步位置由实现决定，不一定可靠。

> [!CAUTION] 别靠「丢弃到下一帧」恢复
> 如果长度字段被噪声改写，解码器可能连续错位。最稳的做法是关闭连接，由上层重连。

## 四、与编码端成对设计

服务端用 LengthFieldBasedFrameDecoder，客户端必须用 LengthFieldPrepender 或等价逻辑：

```java
ch.pipeline().addLast(new LengthFieldPrepender(4));
```

两端对「长度是否包含头」的理解必须一致。上线前用固定测试向量互发一次，比看文档更可靠。

## 例子：一组可复制的测试向量

```text
magic = 0xCAFE, len = 整帧长度（含 magic 与 len）

空 body：CA FE 00 00 00 06
1 字节：CA FE 00 00 00 07 2A
最大：  CA FE 00 0F 42 40 <65536 字节 body>
超限：  CA FE 7F FF FF FF → 期望 TooLongFrameException
```

服务端解码后应分别得到：空字节、0x2A、65536 字节 body。

## 深化：把参数写进协议文档

- 协议文档应明确：长度字段是否包含自身、是否包含 magic、字节序、最大帧长。
- 客户端和服务端各用同一组测试向量：空 body、1 字节、最大长度、超限长度。
- 字段长度用 4 字节时，注意 Java int 有符号上限，超过 2^31-1 会变负数。

> [!TIP] 先定格式再写代码
> 粘包问题不是 Netty 的 bug，是协议没定义边界；先把帧图画出来，再选解码器参数。

## 进阶：半包与内存峰值

一个 1 MB 的帧被拆成 100 个 10 KB 的包到达时，cumulation 会扩容到 1 MB，并在此过程中多次拷贝。

工程对策：

- 按 P99 帧长预分配累计缓冲，减少扩容次数；
- 单帧超过业务阈值（例如 256 KB）就拒绝，避免个别大帧拉高整体内存水位；
- 大文件传输不要放进单帧协议，改用流式分片并带 offset。

## 常见坑

1. 长度字段是否含头理解不一致
2. maxFrameLength 设得过大
3. 超长帧后继续在同一连接上读
4. 客户端用 LengthFieldPrepender 服务端却用分隔符解码
5. 忽略字节序

## 自测题

> [!QUESTION] TCP 为什么会粘包拆包？
> TCP 是字节流协议，没有消息边界；发送方和接收方的缓冲与 MSS 会决定每次 read 拿到多少字节。

> [!QUESTION] LengthFieldBasedFrameDecoder 的 lengthAdjustment 怎么理解？
> 它是在长度字段的字节值基础上加的增量，用来得到「长度字段之后还需读多少字节」；若长度包含头则要减掉头部长度。

> [!QUESTION] [magic(2)][len(4)][body] 且 len 表示整帧长度时，参数怎么设？
> lengthFieldOffset=2、lengthFieldLength=4、lengthAdjustment=-6、initialBytesToStrip=0。

> [!QUESTION] 为什么要设置 maxFrameLength？
> 防止超大长度字段耗尽内存；超限应记录上下文并关闭连接，而不是指望重新同步。
