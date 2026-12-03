---
level: 进阶
tags: [编解码, ByteToMessageDecoder, MessageToByteEncoder, 消息边界]
summary: Netty 编解码器体系：入站/出站类型、解码器状态与消息边界，以及为什么解码器最怕「半包」和「异常后继续读」。
---

# 编解码器体系与消息边界

> [!ABSTRACT] 一句话版本
> - 编解码器的本质是把字节流转换成业务消息，再把业务消息写回字节流。
> - `ByteToMessageDecoder` 会自动累积半包；有状态解码器必须每个 Channel 一个实例。
> - 解码失败后应关闭连接：帧边界已不可信，继续读只会错上加错。

## 一、三类编解码器

| 类型 | 方向 | 典型基类 |
| --- | --- | --- |
| 字节 → 消息 | inbound | `ByteToMessageDecoder` |
| 消息 → 消息 | inbound/outbound | `MessageToMessageDecoder/Encoder` |
| 消息 → 字节 | outbound | `MessageToByteEncoder` |

`ByteToMessageDecoder` 内部维护累计缓冲区：当字节不够一帧时，它不会把半包交给你，而是等待下一批数据。

<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 1：从字节流到业务消息的四层解码，每层只解决一个问题">
<text class="ts" x="380" y="24" text-anchor="middle">解码分层：先定边界，再定语义</text>
<rect class="b1" x="25" y="65" width="140" height="46" rx="9"/>
<rect class="b2" x="195" y="65" width="140" height="46" rx="9"/>
<rect class="b3" x="365" y="65" width="140" height="46" rx="9"/>
<rect class="b5" x="535" y="65" width="100" height="46" rx="9"/>
<rect class="b1" x="660" y="65" width="75" height="46" rx="9"/>
<line class="l" x1="165" y1="88" x2="195" y2="88" marker-end="url(#arr)"/>
<line class="l" x1="335" y1="88" x2="365" y2="88" marker-end="url(#arr)"/>
<line class="l" x1="505" y1="88" x2="535" y2="88" marker-end="url(#arr)"/>
<line class="l" x1="635" y1="88" x2="660" y2="88" marker-end="url(#arr)"/>
<text class="ts" x="95" y="79" text-anchor="middle" dominant-baseline="middle">Socket 字节流</text>
<text class="ts" x="95" y="98" text-anchor="middle" dominant-baseline="middle">半包 / 粘包</text>
<text class="ts" x="265" y="79" text-anchor="middle" dominant-baseline="middle">ByteToMessageDecoder</text>
<text class="ts" x="265" y="98" text-anchor="middle" dominant-baseline="middle">累积缓冲</text>
<text class="ts" x="435" y="79" text-anchor="middle" dominant-baseline="middle">帧解码</text>
<text class="ts" x="435" y="98" text-anchor="middle" dominant-baseline="middle">长度 / 分隔符</text>
<text class="ts" x="585" y="79" text-anchor="middle" dominant-baseline="middle">消息解码</text>
<text class="ts" x="585" y="98" text-anchor="middle" dominant-baseline="middle">JSON / Protobuf</text>
<text class="ts" x="697" y="79" text-anchor="middle" dominant-baseline="middle">业务 Handler</text>
<text class="ts" x="697" y="98" text-anchor="middle" dominant-baseline="middle">处理</text>
<rect class="bg" x="20" y="178" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="190" text-anchor="middle" dominant-baseline="middle">半包由框架累积 · 帧长度必须设上限 · 异常后关连接</text>
</svg>
<figcaption>图 1：从字节流到业务消息的四层解码，每层只解决一个问题</figcaption>
</figure>

## 二、消息边界的三种做法

- **固定长度**：简单，但浪费带宽；
- **分隔符**：文本协议常用，需处理转义与最大长度；
- **长度字段**：最通用，见 [粘包拆包实战](#/codec/framing)。

选择依据是协议可控性：自己定义协议优先长度字段；兼容已有文本协议才用分隔符。

## 三、解码器的状态

解析器若持有中间状态（如 gzip 上下文、JSON 累积缓冲），就不能加 `@Sharable`。

Netty 为每个 Channel 创建 Pipeline 实例，因此非共享 Handler 天然隔离。把状态放进 static 字段是常见错误。

## 四、异常与上限

任何解码器都要设最大帧长度，否则恶意客户端可以发一个声称 2 GB 的帧，直接把堆外内存打满。

> [!WARNING] 解码异常要关闭连接
> 在 `exceptionCaught()` 中记录对端地址、已读字节与异常原因，然后 `ctx.close()`。

## 例子：一个最小帧解码器

```java
public class FrameDecoder extends ByteToMessageDecoder {
    @Override
    protected void decode(ChannelHandlerContext ctx, ByteBuf in, List<Object> out) {
        if (in.readableBytes() < 4) return;             // 半包，等下次
        in.markReaderIndex();
        int len = in.readInt();
        if (len <= 0 || len > 1 << 20) {                 // 上限 1 MB
            ctx.close(); return;
        }
        if (in.readableBytes() < len) {
            in.resetReaderIndex(); return;               // 撤销读取，等下次
        }
        out.add(in.readRetainedSlice(len));              // 跨 handler 传递需 retain
    }
}
```

## 深化：解码器也要有背压

- 一帧特别大会一次性占用大量内存；限制 `maxFrameLength` 是必需项。
- 业务处理慢时，解码出的消息会在 inbound 缓冲区堆积；配合水位线停止读取，见 [写缓冲与背压](#/perf/backpressure)。
- 把「解码成功」和「业务处理成功」分开统计，才能定位瓶颈在哪一层。

> [!TIP] 分层的价值
> 帧解码与业务解码分开后，换序列化协议只需替换一层，不必改帧格式。

## 进阶：cumulation 的扩容策略

ByteToMessageDecoder 的累计缓冲 `cumulation` 会在容量不足时扩容。频繁半包的大帧会导致反复扩容与内存拷贝。

优化方向：

- 根据业务 P99 帧长预设初始容量；
- 帧长超过阈值直接拒绝，避免把累计缓冲撑到极大；
- 使用 `PooledByteBufAllocator` 并打开泄漏检测，观察是否有未释放帧。

## 常见坑

1. 解码器加 @Sharable 且有字段状态
2. 不设最大帧长度
3. 解码异常后继续读
4. 把半包当成错误丢弃
5. 在 decoder 里做阻塞 DB 调用

## 自测题

> [!QUESTION] ByteToMessageDecoder 如何处理半包？
> 内部累积字节，直到足够解出一帧才调用 decode；不足时等待下一批数据。

> [!QUESTION] 有状态的解码器为什么不能共享？
> 多个 Channel 共用同一实例会互相污染中间状态，如压缩上下文或累积缓冲。

> [!QUESTION] 为什么必须设置最大帧长度？
> 防止恶意或错误帧声明超大长度，耗尽堆外内存；超限时记录上下文并关闭连接。

> [!QUESTION] 解码失败后为什么要关闭连接？
> 帧边界已不可信，继续读取只会产生更多错帧；关闭连接让客户端重连是更稳的恢复方式。
