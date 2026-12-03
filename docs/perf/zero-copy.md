---
level: 进阶
tags: [零拷贝, CompositeByteBuf, sendfile, DefaultFileRegion]
summary: Netty 零拷贝的三种形态：CompositeByteBuf 合并视图、DefaultFileRegion 的 sendfile、以及为什么「零拷贝」不等于「没有内存拷贝」。
---

# 零拷贝与 CompositeByteBuf

> [!ABSTRACT] 一句话版本
> - 零拷贝减少的是**内核态与用户态之间的数据拷贝**，不代表完全没有复制。
> - CompositeByteBuf 把多个 buffer 组成一个逻辑视图，适合拼包头 + 包体。
> - DefaultFileRegion 用 sendfile 直接把文件发送到 socket，适合大文件传输。

## 一、三种零拷贝

| 手段 | 解决什么 | 限制 |
| --- | --- | --- |
| `CompositeByteBuf` | 合并多个 buffer，不做物理拼接 | 组件需正确释放 |
| `DefaultFileRegion` | 文件直接发到 socket | 需要传输层支持 |
| `ByteBuf.slice()` | 共享底层内存 | 引用计数共享 |

普通 `writeBytes()` 会把数据从堆内拷到堆外；零拷贝尽量让数据留在原地。

<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 1：CompositeByteBuf 把多段内存拼成逻辑视图，避免物理合并">
<text class="ts" x="380" y="24" text-anchor="middle">零拷贝是「少搬一次」，不是「不分配」</text>
<rect class="b1" x="25" y="70" width="140" height="46" rx="9"/>
<rect class="b2" x="190" y="70" width="140" height="46" rx="9"/>
<rect class="b3" x="355" y="70" width="160" height="46" rx="9"/>
<rect class="b5" x="540" y="70" width="100" height="46" rx="9"/>
<rect class="b1" x="665" y="70" width="70" height="46" rx="9"/>
<line class="l" x1="165" y1="93" x2="190" y2="93" marker-end="url(#arr)"/>
<line class="l" x1="330" y1="93" x2="355" y2="93" marker-end="url(#arr)"/>
<line class="l" x1="515" y1="93" x2="540" y2="93" marker-end="url(#arr)"/>
<line class="l" x1="640" y1="93" x2="665" y2="93" marker-end="url(#arr)"/>
<text class="ts" x="95" y="84" text-anchor="middle" dominant-baseline="middle">header ByteBuf</text>
<text class="ts" x="95" y="103" text-anchor="middle" dominant-baseline="middle">包头</text>
<text class="ts" x="260" y="84" text-anchor="middle" dominant-baseline="middle">body ByteBuf</text>
<text class="ts" x="260" y="103" text-anchor="middle" dominant-baseline="middle">包体</text>
<text class="ts" x="435" y="84" text-anchor="middle" dominant-baseline="middle">CompositeByteBuf</text>
<text class="ts" x="435" y="103" text-anchor="middle" dominant-baseline="middle">逻辑视图</text>
<text class="ts" x="590" y="84" text-anchor="middle" dominant-baseline="middle">Socket</text>
<text class="ts" x="590" y="103" text-anchor="middle" dominant-baseline="middle">一次写出</text>
<text class="ts" x="700" y="84" text-anchor="middle" dominant-baseline="middle">对端</text>
<text class="ts" x="700" y="103" text-anchor="middle" dominant-baseline="middle">接收</text>
<rect class="bg" x="20" y="178" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="190" text-anchor="middle" dominant-baseline="middle">引用计数更复杂 · sendfile 受 TLS 影响 · 先量后改</text>
</svg>
<figcaption>图 1：CompositeByteBuf 把多段内存拼成逻辑视图，避免物理合并</figcaption>
</figure>

## 二、CompositeByteBuf 示例

```java
CompositeByteBuf buf = alloc.compositeBuffer();
buf.addComponent(true, header);
buf.addComponent(true, body);
ctx.writeAndFlush(buf);   // Netty 负责 release
```

`addComponent(true, ...)` 的第一个参数表示增加写指针。忘记它会让数据不可读。

## 三、文件传输

```java
DefaultFileRegion region = new DefaultFileRegion(file, 0, file.length());
ctx.write(region, ctx.newPromise());
```

sendfile 避免把文件内容读进堆外内存；对大文件效果显著。若必须做 TLS，数据需要加密，sendfile 优势会下降。

## 四、别为了零拷贝牺牲可维护性

零拷贝带来的引用计数复杂度很高：组件 buffer 的释放时机、跨线程传递、异常路径都要处理。

> [!TIP] 先量再优化
> 用火焰图确认 `writeBytes` 占比后再改；多数业务瓶颈在协议设计和业务处理，不在这一步拷贝。

## 例子：一次性写请求

```java
ByteBuf header = alloc.buffer(16);
header.writeInt(seq).writeLong(timestamp);
ByteBuf body = encodedBody;              // 已 retain 给本次写出

CompositeByteBuf out = alloc.compositeBuffer(2);
out.addComponent(true, header);
out.addComponent(true, body);
ctx.writeAndFlush(out);                 // 成功后 Netty release out 及组件
```

## 深化：零拷贝的隐藏成本

- CompositeByteBuf 的组件生命周期独立，release 主 buffer 会连带 release 组件。
- 跨线程传递 CompositeByteBuf 需要整体 retain，而不是只 retain 某个组件。
- 过多小组件会增加 gather write 的 syscall 复杂度，组件数量也要控制。

> [!TIP] 大文件与小消息不同
> sendfile 适合文件；小消息更适合批量写与合理帧大小，别生搬硬套。

## 进阶：gather write 的系统调用开销

CompositeByteBuf 让 Netty 使用 gathering write（writev），一次 syscall 写多个 buffer。但内核仍需遍历每个 iovec：

- 组件太多（例如上千个）会增加内核开销；
- 每组件很小时，合成一个较大的连续 buffer 反而更快。

经验阈值通过基准测试确定，不要假定「组件越多越零拷贝越好」。

## 常见坑

1. 把 slice 当独立 buffer 管理引用计数
2. addComponent 忘加写指针
3. TLS 场景仍期待 sendfile 收益
4. 为了零拷贝到处 retain/release
5. 不确认瓶颈就重写数据路径

## 自测题

> [!QUESTION] Netty 的零拷贝主要包括哪些？
> CompositeByteBuf 合并视图、slice/duplicate 共享内存、DefaultFileRegion 使用 sendfile。

> [!QUESTION] CompositeByteBuf 的 addComponent(true, buf) 中 true 表示什么？
> 增加写指针；忘记会导致加入的组件不可读。

> [!QUESTION] 为什么 TLS 场景 sendfile 收益下降？
> 数据需要加密，无法完全绕过用户态；仍需读取并处理文件内容。

> [!QUESTION] 零拷贝为什么增加引用计数复杂度？
> 组件 buffer 与主 buffer 共享内存但生命周期独立，跨线程与异常路径都要正确 retain/release。
