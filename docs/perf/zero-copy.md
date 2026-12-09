---
level: 进阶
tags: [零拷贝, CompositeByteBuf, sendfile, DefaultFileRegion, writev]
summary: 三件不同的事都被叫作零拷贝，只有 FileRegion 是内核级的；CompositeByteBuf 省的是用户态拷贝，而组件数量受 writev 的 iovec 上限约束。
---

# 零拷贝与 CompositeByteBuf

> [!ABSTRACT] 一句话版本
> - "零拷贝"在 Netty 里指**三件不同的事**，只有 `FileRegion` 走的 `sendfile` 是真正的内核级零拷贝。
> - `CompositeByteBuf` / `slice()` / `wrappedBuffer()` 省的是**用户态**的那次合并拷贝，内核那两次一次没少。
> - 用直接内存省掉的是 JVM 堆到堆外的拷贝，这和前两者又是另一回事。
> - 组件不是越多越好：写出时走 `writev`，而 iovec 数量有上限（Linux 上通常是 1024），超了就是多次系统调用。
> - **加了 TLS，`sendfile` 的优势直接归零**——数据必须进用户态才能加密。

> [!NOTE] 分工
> 本页讲**怎么少搬一次数据**。
> `slice` / `retainedSlice` 的引用计数语义见 [ByteBuf 深入](#/core/bytebuf)；池化分配器与直接内存参数见 [内存池、泄漏检测与直接内存](#/perf/memory)。

## 一、三件不同的事都叫"零拷贝"

| 说法 | 省掉的是 | 代表 API | 真·内核零拷贝？ |
| --- | --- | --- | --- |
| 文件传输零拷贝 | **内核→用户→内核**两次 | `DefaultFileRegion` | ✅ 是 |
| 缓冲合并零拷贝 | 用户态的**合并拷贝** | `CompositeByteBuf`、`wrappedBuffer` | ❌ 不是 |
| 直接内存零拷贝 | **JVM 堆→堆外**一次 | `PooledByteBufAllocator` 的 direct buffer | ❌ 不是 |

三者解决的问题完全不同，收益也不在一个量级。把它们混为一谈，就会出现"我都用上 CompositeByteBuf 了为什么还是慢"这类问题——因为合并拷贝本来就不是瓶颈。

## 二、普通写出与 sendfile 差在哪

<figure class="fig">
<svg viewBox="0 0 760 260" class="dg" role="img" aria-label="图 1：普通读写要经过用户态，sendfile 在内核内部直接转移">
<text class="ts" x="30" y="44">① 普通读文件再写出</text>
<rect class="b" x="30" y="60" width="120" height="44" rx="9"/>
<text class="ts" x="90" y="82" text-anchor="middle" dominant-baseline="middle">磁盘文件</text>
<line class="l" x1="150" y1="82" x2="170" y2="82" marker-end="url(#arr)"/>
<rect class="b1" x="170" y="60" width="140" height="44" rx="9"/>
<text class="ts" x="240" y="82" text-anchor="middle" dominant-baseline="middle">内核页缓存</text>
<line class="l" x1="310" y1="82" x2="330" y2="82" marker-end="url(#arr)"/>
<rect class="b3" x="330" y="60" width="150" height="44" rx="9"/>
<text class="ts" x="405" y="82" text-anchor="middle" dominant-baseline="middle">用户态 ByteBuf</text>
<line class="l" x1="480" y1="82" x2="500" y2="82" marker-end="url(#arr)"/>
<rect class="b1" x="500" y="60" width="140" height="44" rx="9"/>
<text class="ts" x="570" y="82" text-anchor="middle" dominant-baseline="middle">socket 缓冲</text>
<line class="l" x1="640" y1="82" x2="660" y2="82" marker-end="url(#arr)"/>
<rect class="b4" x="660" y="60" width="80" height="44" rx="9"/>
<text class="tb" x="700" y="82" text-anchor="middle" dominant-baseline="middle">4 次</text>
<text class="ts" x="30" y="134">② FileRegion + sendfile</text>
<rect class="b" x="30" y="150" width="120" height="44" rx="9"/>
<text class="ts" x="90" y="172" text-anchor="middle" dominant-baseline="middle">磁盘文件</text>
<line class="l" x1="150" y1="172" x2="170" y2="172" marker-end="url(#arr)"/>
<rect class="b1" x="170" y="150" width="140" height="44" rx="9"/>
<text class="ts" x="240" y="172" text-anchor="middle" dominant-baseline="middle">内核页缓存</text>
<line class="la" x1="310" y1="172" x2="330" y2="172" marker-end="url(#arr-a)"/>
<rect class="bg" x="330" y="150" width="150" height="44" rx="9"/>
<text class="ts" x="405" y="172" text-anchor="middle" dominant-baseline="middle">不经过用户态</text>
<line class="la" x1="480" y1="172" x2="500" y2="172" marker-end="url(#arr-a)"/>
<rect class="b1" x="500" y="150" width="140" height="44" rx="9"/>
<text class="ts" x="570" y="172" text-anchor="middle" dominant-baseline="middle">socket 缓冲</text>
<line class="la" x1="640" y1="172" x2="660" y2="172" marker-end="url(#arr-a)"/>
<rect class="b2" x="660" y="150" width="80" height="44" rx="9"/>
<text class="tb" x="700" y="172" text-anchor="middle" dominant-baseline="middle">2 次</text>
<text class="ts" x="380" y="236" text-anchor="middle">TLS 场景数据必须进用户态加密，sendfile 的优势消失</text>
</svg>
<figcaption>图 1：sendfile 省掉的是"进用户态再出去"这一个来回，和缓冲合并完全是两回事</figcaption>
</figure>

```java
RandomAccessFile raf = new RandomAccessFile(file, "r");
DefaultFileRegion region = new DefaultFileRegion(raf.getChannel(), 0, raf.length());
ctx.writeAndFlush(region);          // 底层走 FileChannel.transferTo → sendfile
```

适用范围很窄但效果显著：**大文件、无需修改内容、无 TLS**。静态资源服务、日志拉取、文件分发是典型场景。文件小的时候（几十 KB）收益基本被系统调用本身盖掉，不值得为它引入复杂度。

## 三、CompositeByteBuf：用户态层面的"零拷贝"

典型场景是包头 + 包体。常规写法要先分配一块能装下两者的新内存，再把两段都拷进去：

```java
ByteBuf merged = alloc.buffer(header.readableBytes() + body.readableBytes());
merged.writeBytes(header).writeBytes(body);   // 两次拷贝 + 一次分配
```

`CompositeByteBuf` 的做法是只建一个**逻辑视图**，底层仍是原来那两块内存：

```java
CompositeByteBuf out = alloc.compositeBuffer(2);
out.addComponent(true, header);     // true = 同时推进 writerIndex
out.addComponent(true, body);
ctx.writeAndFlush(out);             // Netty 写完后 release out，组件一并释放
```

`addComponent` 的第一个参数是**最容易写错的地方**：传 `false`（或用单参数版本）只把组件挂上去，不推进 `writerIndex`，结果就是 `readableBytes()` 为 0——数据明明加进去了却读不出来，现象是对端收到一个空帧。

<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 2：CompositeByteBuf 把多段内存拼成逻辑视图，避免物理合并">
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
<figcaption>图 2：CompositeByteBuf 把多段内存拼成逻辑视图，避免物理合并</figcaption>
</figure>

## 四、组件数量有上限

`CompositeByteBuf` 写出时，Netty 会把各个组件转成一组 `ByteBuffer` 交给 `writev` 一次发出（gathering write）。听起来很美，但 **iovec 的数量有上限**——Linux 上 `IOV_MAX` 通常是 1024，Netty 侧默认一次最多取 1024 个。

这带来两个实际约束：

- **组件超过上限就会拆成多次系统调用**，零拷贝省下的时间可能还不够补上多出来的 syscall；
- **每个组件都很小时，合并成一块连续内存反而更快**。内核遍历 1000 个 8 字节的 iovec，比处理一块 8 KB 的连续内存慢得多。

所以经验是：**组件数控制在个位数到几十个**，典型就是"包头 + 包体"或"包头 + 若干分片"。要把上千个小片段拼起来，老老实实 `writeBytes` 合并成一块。

> [!TIP] 判断依据是组件的平均大小
> 组件平均几 KB 以上，`CompositeByteBuf` 划算；平均只有几十字节，合并拷贝更划算。这个判断不需要压测也能八九不离十。

## 五、什么时候不该用

零拷贝的真实成本是**引用计数复杂度**，而这是线上事故的高发区：

- 组件的生命周期和主 buffer 绑在一起：`release` 主 buffer 会连带释放所有组件；
- 跨线程传递要整体 `retain()`，只 retain 某个组件是错的；
- 异常路径上忘记释放，泄漏点会指向一个 composite，比单个 buffer 难排查得多。

```java
// 错误：只 retain 了组件，主 buffer 释放后整体失效
executor.submit(() -> process(composite.component(0).retain()));

// 正确：整体 retain
composite.retain();
executor.submit(() -> {
    try { process(composite); } finally { composite.release(); }
});
```

所以顺序应该是：**先确认瓶颈真的在这里，再改数据路径**。用火焰图看 `writeBytes` / `memcpy` 的占比，占比不到 5% 就别动——绝大多数服务的瓶颈在协议设计、背压缺失和业务处理上，不在这一次内存拷贝。

## 例子：一次性写出包头 + 包体

```java
ByteBuf header = alloc.directBuffer(12);
header.writeInt(MAGIC).writeInt(seq).writeInt(body.readableBytes());

CompositeByteBuf out = alloc.compositeBuffer(2);
out.addComponent(true, header);      // 两个 true 都不能漏
out.addComponent(true, body);

ctx.writeAndFlush(out).addListener(f -> {
    if (!f.isSuccess()) {
        log.warn("write failed", f.cause());
    }
});
// 写成功或失败，Netty 都会 release out，组件随之释放，不要自己再 release
```

三个容易出错的点：

1. **`addComponent(true, ...)` 的 `true` 不能漏**，否则 `readableBytes()` 为 0，对端收到空帧；
2. **`header` 用 `directBuffer`**。如果 header 在堆内、body 在堆外，写出时 header 仍要被复制到堆外，等于白用了 composite；
3. **交给 Netty 之后不要自己 release**。`writeAndFlush` 成功失败都会释放，再 release 一次就是 `IllegalReferenceCountException`。

## 深化：TLS 让 sendfile 失效，然后呢

`sendfile` 成立的前提是**数据不需要被修改**——内核把页缓存里的字节直接搬到 socket 缓冲，中间没人碰它。加上 TLS 之后这个前提就没了：每个字节都要经过加密变换，而加密发生在用户态的 `SslHandler` 里。

所以在 HTTPS 服务里，`DefaultFileRegion` 退化成普通读写，甚至可能更糟——因为 `SslHandler` 本身就不支持 `FileRegion`，需要换一条路。标准做法是用分块传输：

```java
// 有 SslHandler 时改用 ChunkedFile
pipeline.addLast(new ChunkedWriteHandler());
// ...
ctx.writeAndFlush(new ChunkedFile(raf, 0, raf.length(), 8192));
```

`ChunkedWriteHandler` 会把大文件切成一块块读进来再写出，**内存占用是可控的**（由 chunk 大小决定，不是整个文件）。虽然没有了内核零拷贝，但至少不会因为一个大文件把堆外内存打满，而且它天然配合 writability——`ChunkedWriteHandler` 会在 `isWritable()` 为 false 时暂停，不可写时不会继续塞数据（见 [写缓冲与背压](#/perf/backpressure)）。

真要在 HTTPS 下追求文件传输性能，方向不是在应用层抠拷贝，而是：

- **把静态文件下沉到 CDN 或 Nginx**，让专门做这件事的组件去做；
- **用内核 TLS（kTLS）**，把加密下沉到内核从而恢复 `sendfile`——但这依赖内核版本和具体的 TLS 实现支持，上线前要实测确认真的生效了，而不是默默退回软件加密。

> [!TIP] 先确认 sendfile 真的走通了
> `strace -e trace=sendfile,write,writev` 抓一下进程，能直接看出走的是哪条路径。比看代码猜可靠——有太多东西（TLS、压缩、流量整形 Handler）会悄悄让它退化。

## 常见坑

1. **`addComponent` 漏了 `true`**
   现象：对端收到空帧，本地 `readableBytes()` 为 0。
   原因：组件挂上去了但 `writerIndex` 没推进。
   修复：统一用 `addComponent(true, buf)` 或 `addComponents(true, ...)`。

2. **只 retain 某个组件就跨线程传递**
   现象：异步任务读到乱码或抛引用计数异常。
   原因：主 buffer 释放后整个 composite 失效。
   修复：整体 `retain()` / `release()`。

3. **交给 Netty 后又自己 release**
   现象：`IllegalReferenceCountException`。
   原因：`writeAndFlush` 无论成败都会释放。
   修复：写出后所有权就归 Netty 了，不要再碰。

4. **TLS 场景还指望 sendfile**
   现象：换成 `FileRegion` 后性能没变化，甚至报不支持。
   原因：加密必须在用户态完成。
   修复：改用 `ChunkedWriteHandler` + `ChunkedFile`，或把静态文件下沉到 CDN。

5. **组件数量失控**
   现象：CPU 系统态占比升高，`writev` 调用次数远超预期。
   原因：超过 iovec 上限被拆成多次系统调用。
   修复：组件数控制在几十个以内，小片段先合并。

6. **没确认瓶颈就重写数据路径**
   现象：改造完上线，性能曲线纹丝不动，但出了几次泄漏。
   原因：拷贝本来就不是瓶颈，却引入了引用计数复杂度。
   修复：先用火焰图定位，占比不到 5% 就别动。

## 自测题

> [!QUESTION] Netty 里"零拷贝"指的三件事分别是什么？哪个是真正的内核零拷贝？
> 文件传输（`FileRegion` → `sendfile`）、缓冲合并（`CompositeByteBuf` / `slice` / `wrappedBuffer`）、直接内存（省掉 JVM 堆到堆外的拷贝）。只有第一个是内核级零拷贝，后两个省的是用户态的拷贝。

> [!QUESTION] `addComponent(true, buf)` 里的 `true` 是什么意思？漏了会怎样？
> 表示同时推进 `writerIndex`。漏了组件虽然挂上去，但 `readableBytes()` 仍是 0，现象是对端收到一个空帧。

> [!QUESTION] CompositeByteBuf 的组件为什么不是越多越好？
> 写出时走 `writev`，iovec 数量有上限（Linux 上通常 1024），超过就拆成多次系统调用。组件很小时，内核遍历大量 iovec 比处理一块连续内存更慢。

> [!QUESTION] 为什么 TLS 场景下 sendfile 的优势消失？替代方案是什么？
> sendfile 成立的前提是数据不被修改，而 TLS 要在用户态加密每个字节。替代方案是 `ChunkedWriteHandler` + `ChunkedFile` 分块传输，内存可控且天然配合 writability；或把静态文件下沉到 CDN。

> [!QUESTION] 跨线程传递 CompositeByteBuf 该怎么 retain？
> 整体 `retain()` 整体 `release()`。只 retain 某个组件是错的——主 buffer 释放后整个 composite 都会失效。

> [!QUESTION] 什么时候不该为零拷贝改造数据路径？
> 火焰图显示拷贝占比很低时。零拷贝的真实成本是引用计数复杂度，而多数服务的瓶颈在协议设计、背压缺失和业务处理上。
