---
level: 基础
tags: [BIO, NIO, Selector, ByteBuffer, epoll]
summary: 从一连接一线程的成本算起，讲清 Selector、Channel、ByteBuffer 与 epoll 的对应关系，以及手写 NIO 留下的坑为什么需要 Netty。
---

# 从 BIO 到 NIO：Selector、Channel 与 Buffer

> [!ABSTRACT] 一句话版本
> - BIO 让「等待」占住一个线程：1 万连接 = 1 万线程 ≈ 10 GB 栈地址预留 + 大量上下文切换。
> - NIO 把等待交给内核（Linux 上是 epoll），一个线程用 `Selector` 只处理「已经就绪」的连接，线程数与连接数解耦。
> - JDK NIO 只给了积木：半包、写不完、线程模型、异常隔离、epoll 空轮询都要自己处理——这正是 Netty 的起点。

## 一、BIO：一连接一线程的账

最朴素的服务端写法是 `ServerSocket.accept()` 拿到 `Socket`，然后丢给一个线程，在里面循环 `InputStream.read()`。`read()` 在没有数据时**阻塞当前线程**，所以每个连接必须独占一个线程。连接少的时候这很好：代码直观、调用栈就是业务流程、异常也好追。问题出在连接数上来以后。

**内存账。** 64 位 Linux 上 HotSpot 默认线程栈 `-Xss` 为 1 MB（`-XX:ThreadStackSize=1024`）：

```text
虚拟地址预留：10,000 线程 × 1 MB      ≈ 9.8 GB
实际驻留（只算被触碰的栈页，按 128 KB 估）：10,000 × 128 KB ≈ 1.2 GB
内核侧：每线程内核栈 16 KB（x86_64）  10,000 × 16 KB ≈ 156 MB
```

虚拟地址预留不等于物理内存，但它会撞上 `ulimit -u`、`kernel.threads-max`、`vm.max_map_count`（每个线程栈至少一段映射加一个 guard page），报错是熟悉的 `java.lang.OutOfMemoryError: unable to create native thread`——此时堆可能还很空。

**CPU 账。** 线程多了以后，大部分线程在睡眠，真正的成本是「醒来」。一次上下文切换直接开销约 1～5 µs，加上 cache / TLB 污染更多。假设 1 万连接、每连接每秒 10 条消息，每条消息至少一次唤醒：

```text
100,000 次唤醒/秒 × 3 µs ≈ 0.3 秒 CPU / 秒 ≈ 一个核的 30% 只用于切换
```

更麻烦的是尾延迟：可运行线程远多于核数时，一个刚就绪的连接要排队等调度，p99 会出现毫秒级毛刺，而且负载越高越陡。

| 维度 | BIO（一连接一线程） | NIO（多路复用） |
| --- | --- | --- |
| 线程数 | = 连接数 | ≈ CPU 核数，与连接数无关 |
| 空闲连接成本 | 一个睡眠线程（栈 + 调度实体） | 一个 fd + 一个 `SelectionKey` + 缓冲区 |
| 编程模型 | 同步、直观 | 事件驱动、状态机 |
| 适合 | 连接少、请求短（如内部管理端口） | 长连接、海量连接、网关、推送 |

> [!NOTE] 虚拟线程改变了 BIO 的账，但没改变协议的账
> JDK 21 的虚拟线程让「一连接一（虚拟）线程」不再按 1 MB 栈计费，阻塞 IO 会被挂起而不是占住平台线程。它解决了线程成本，但半包拆分、内存池、背压、零拷贝这些协议与内存层面的问题依然要有人做，这部分仍是 Netty 的价值。

<figure class="fig">
<svg viewBox="0 0 760 258" class="dg" role="img" aria-label="图 1：BIO 每个连接占一个阻塞线程，NIO 用一个线程加 Selector 处理所有就绪连接">
<text class="ts" x="380" y="22" text-anchor="middle">线程数随连接数增长 vs 线程数与连接数解耦</text>
<rect class="bg" x="20" y="36" width="350" height="178" rx="9"/>
<text class="tb" x="195" y="54" text-anchor="middle" dominant-baseline="middle">BIO：一连接一线程</text>
<rect class="b1" x="40" y="70" width="90" height="30" rx="7"/>
<rect class="b1" x="40" y="112" width="90" height="30" rx="7"/>
<rect class="b1" x="40" y="154" width="90" height="30" rx="7"/>
<text class="ts" x="85" y="85" text-anchor="middle" dominant-baseline="middle">连接 1</text>
<text class="ts" x="85" y="127" text-anchor="middle" dominant-baseline="middle">连接 2</text>
<text class="ts" x="85" y="169" text-anchor="middle" dominant-baseline="middle">连接 N</text>
<line class="l" x1="130" y1="85" x2="168" y2="85" marker-end="url(#arr)"/>
<line class="l" x1="130" y1="127" x2="168" y2="127" marker-end="url(#arr)"/>
<line class="l" x1="130" y1="169" x2="168" y2="169" marker-end="url(#arr)"/>
<rect class="b3" x="170" y="70" width="180" height="30" rx="7"/>
<rect class="b3" x="170" y="112" width="180" height="30" rx="7"/>
<rect class="b3" x="170" y="154" width="180" height="30" rx="7"/>
<text class="ts" x="260" y="85" text-anchor="middle" dominant-baseline="middle">线程 1：阻塞在 read()</text>
<text class="ts" x="260" y="127" text-anchor="middle" dominant-baseline="middle">线程 2：阻塞在 read()</text>
<text class="ts" x="260" y="169" text-anchor="middle" dominant-baseline="middle">线程 N：阻塞在 read()</text>
<text class="ts" x="195" y="200" text-anchor="middle" dominant-baseline="middle">N = 10000 → 栈预留约 10000 × 1 MB</text>
<rect class="bg" x="390" y="36" width="350" height="178" rx="9"/>
<text class="tb" x="565" y="54" text-anchor="middle" dominant-baseline="middle">NIO：1 个线程 + Selector 管 N 个连接</text>
<rect class="b1" x="405" y="70" width="80" height="24" rx="6"/>
<rect class="b1" x="405" y="102" width="80" height="24" rx="6"/>
<rect class="b1" x="405" y="134" width="80" height="24" rx="6"/>
<rect class="b1" x="405" y="166" width="80" height="24" rx="6"/>
<text class="ts" x="445" y="82" text-anchor="middle" dominant-baseline="middle">连接 1</text>
<text class="ts" x="445" y="114" text-anchor="middle" dominant-baseline="middle">连接 2</text>
<text class="ts" x="445" y="146" text-anchor="middle" dominant-baseline="middle">连接 3</text>
<text class="ts" x="445" y="178" text-anchor="middle" dominant-baseline="middle">连接 N</text>
<line class="l" x1="485" y1="82" x2="528" y2="118" marker-end="url(#arr)"/>
<line class="l" x1="485" y1="114" x2="528" y2="122" marker-end="url(#arr)"/>
<line class="l" x1="485" y1="146" x2="528" y2="128" marker-end="url(#arr)"/>
<line class="l" x1="485" y1="178" x2="528" y2="132" marker-end="url(#arr)"/>
<rect class="b2" x="530" y="100" width="86" height="50" rx="8"/>
<text class="ts" x="573" y="116" text-anchor="middle" dominant-baseline="middle">Selector</text>
<text class="ts" x="573" y="134" text-anchor="middle" dominant-baseline="middle">epoll_wait</text>
<line class="la" x1="616" y1="125" x2="638" y2="125" marker-end="url(#arr-a)"/>
<rect class="b5" x="640" y="100" width="88" height="50" rx="8"/>
<text class="ts" x="684" y="116" text-anchor="middle" dominant-baseline="middle">1 个线程</text>
<text class="ts" x="684" y="134" text-anchor="middle" dominant-baseline="middle">select 循环</text>
<text class="ts" x="565" y="200" text-anchor="middle" dominant-baseline="middle">只有就绪的连接才占用 CPU 时间</text>
<rect class="bg" x="20" y="226" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="238" text-anchor="middle" dominant-baseline="middle">BIO 的成本随连接数线性增长；NIO 用就绪通知把等待交给内核</text>
</svg>
<figcaption>图 1：BIO 每个连接占一个阻塞线程，NIO 用一个线程加 Selector 处理所有就绪连接</figcaption>
</figure>

## 二、NIO 三件套：Channel、Selector 与 SelectionKey

NIO 的核心转变是：**不再问「这个连接有数据吗」，而是问「哪些连接有数据了」**。

- `SocketChannel` / `ServerSocketChannel`：调用 `configureBlocking(false)` 后，`read()` 没数据时立即返回 0，`accept()` 没有新连接时返回 `null`，`write()` 发送缓冲区满时只写一部分（甚至 0 字节）。
- `Selector`：一个多路复用器。`register(selector, ops, attachment)` 把 Channel 和「感兴趣的事件」登记进去，返回一个 `SelectionKey`。
- `SelectionKey`：Channel 与 Selector 的注册关系。`interestOps()` 是你想听的事件，`readyOps()` 是本轮实际就绪的事件，`attachment()` 可以挂任意对象（Netty 就把自己的 `AbstractNioChannel` 挂在这里）。

| 常量 | 值 | 适用 Channel | 何时就绪 |
| --- | --- | --- | --- |
| `OP_READ` | 1 | `SocketChannel` | 接收缓冲区有数据，或对端关闭（read 返回 -1） |
| `OP_WRITE` | 4 | `SocketChannel` | 发送缓冲区有空间——**几乎总是就绪** |
| `OP_CONNECT` | 8 | `SocketChannel` | 非阻塞 connect 完成（需调用 `finishConnect()`） |
| `OP_ACCEPT` | 16 | `ServerSocketChannel` | 有已完成三次握手的连接待 accept |

select 循环的固定套路：

1. `selector.select()` 阻塞，直到至少一个 key 就绪、被 `wakeup()` 或线程被中断；返回本次新就绪的 key 数量。
2. 遍历 `selector.selectedKeys()`，按 `readyOps` 分派 accept / read / write / connect。
3. **处理完必须 `iterator.remove()`**。JDK 不会替你清空 selectedKeys，不删的话下一轮还会看到它，表现为同一事件被重复处理、`accept()` 返回 null 引发 NPE。

> [!WARNING] OP_WRITE 不能常驻
> 发送缓冲区（默认几十到几百 KB）绝大多数时间都有空间，所以一直注册 `OP_WRITE` 会让 `select()` 每次立刻返回，线程空转到 CPU 100%。正确做法：先直接 `write()`，写不完才注册 `OP_WRITE`，写完立即 `interestOps(ops & ~OP_WRITE)` 摘掉。Netty 的 `ChannelOutboundBuffer` + `incompleteWrite` 就是这套逻辑的工程化版本。

## 三、ByteBuffer：position、limit、capacity

`java.nio.ByteBuffer` 只有一个位置指针 `position`，读写共用，靠 `limit` 区分「写模式」与「读模式」。这是 NIO 新手 bug 的头号来源，也是 Netty 另起炉灶做 `ByteBuf`（读写双指针）的直接原因。

- `capacity`：容量，分配后不变。
- `position`：下一个读 / 写的位置。
- `limit`：写模式下 = capacity；读模式下 = 有效数据的末尾。
- `flip()`：`limit = position; position = 0`，从写模式切到读模式。
- `compact()`：把 `[position, limit)` 的未读数据拷到开头，`position = 剩余字节数; limit = capacity`，切回写模式。
- `clear()`：`position = 0; limit = capacity`，**不擦数据**，未读数据就此丢失。

<figure class="fig">
<svg viewBox="0 0 760 295" class="dg" role="img" aria-label="图 2：ByteBuffer 在写入、flip、读取、compact 四个时刻的 position 与 limit">
<text class="ts" x="380" y="22" text-anchor="middle">强调实线 = position，虚线 = limit，capacity = 10</text>
<text class="ts" x="20" y="63" dominant-baseline="middle">allocate(10) + 写 5 字节</text>
<text class="ts" x="20" y="115" dominant-baseline="middle">flip()：切到读模式</text>
<text class="ts" x="20" y="167" dominant-baseline="middle">get() 读走 3 字节</text>
<text class="ts" x="20" y="219" dominant-baseline="middle">compact()：搬移未读</text>
<rect class="b2" x="170" y="48" width="40" height="30"/>
<rect class="b2" x="210" y="48" width="40" height="30"/>
<rect class="b2" x="250" y="48" width="40" height="30"/>
<rect class="b2" x="290" y="48" width="40" height="30"/>
<rect class="b2" x="330" y="48" width="40" height="30"/>
<rect class="b" x="370" y="48" width="200" height="30"/>
<text class="tm" x="190" y="63" text-anchor="middle" dominant-baseline="middle">a</text>
<text class="tm" x="230" y="63" text-anchor="middle" dominant-baseline="middle">b</text>
<text class="tm" x="270" y="63" text-anchor="middle" dominant-baseline="middle">c</text>
<text class="tm" x="310" y="63" text-anchor="middle" dominant-baseline="middle">d</text>
<text class="tm" x="350" y="63" text-anchor="middle" dominant-baseline="middle">e</text>
<line class="la" x1="370" y1="42" x2="370" y2="84"/>
<line class="ld" x1="570" y1="42" x2="570" y2="84"/>
<text class="tm" x="590" y="63" dominant-baseline="middle">pos=5 lim=10</text>
<rect class="b2" x="170" y="100" width="40" height="30"/>
<rect class="b2" x="210" y="100" width="40" height="30"/>
<rect class="b2" x="250" y="100" width="40" height="30"/>
<rect class="b2" x="290" y="100" width="40" height="30"/>
<rect class="b2" x="330" y="100" width="40" height="30"/>
<rect class="b" x="370" y="100" width="200" height="30"/>
<text class="tm" x="190" y="115" text-anchor="middle" dominant-baseline="middle">a</text>
<text class="tm" x="230" y="115" text-anchor="middle" dominant-baseline="middle">b</text>
<text class="tm" x="270" y="115" text-anchor="middle" dominant-baseline="middle">c</text>
<text class="tm" x="310" y="115" text-anchor="middle" dominant-baseline="middle">d</text>
<text class="tm" x="350" y="115" text-anchor="middle" dominant-baseline="middle">e</text>
<line class="la" x1="170" y1="94" x2="170" y2="136"/>
<line class="ld" x1="370" y1="94" x2="370" y2="136"/>
<text class="tm" x="590" y="115" dominant-baseline="middle">pos=0 lim=5</text>
<rect class="b3" x="170" y="152" width="40" height="30"/>
<rect class="b3" x="210" y="152" width="40" height="30"/>
<rect class="b3" x="250" y="152" width="40" height="30"/>
<rect class="b2" x="290" y="152" width="40" height="30"/>
<rect class="b2" x="330" y="152" width="40" height="30"/>
<rect class="b" x="370" y="152" width="200" height="30"/>
<text class="tm" x="190" y="167" text-anchor="middle" dominant-baseline="middle">a</text>
<text class="tm" x="230" y="167" text-anchor="middle" dominant-baseline="middle">b</text>
<text class="tm" x="270" y="167" text-anchor="middle" dominant-baseline="middle">c</text>
<text class="tm" x="310" y="167" text-anchor="middle" dominant-baseline="middle">d</text>
<text class="tm" x="350" y="167" text-anchor="middle" dominant-baseline="middle">e</text>
<line class="la" x1="290" y1="146" x2="290" y2="188"/>
<line class="ld" x1="370" y1="146" x2="370" y2="188"/>
<text class="tm" x="590" y="167" dominant-baseline="middle">pos=3 lim=5</text>
<rect class="b2" x="170" y="204" width="40" height="30"/>
<rect class="b2" x="210" y="204" width="40" height="30"/>
<rect class="b" x="250" y="204" width="320" height="30"/>
<text class="tm" x="190" y="219" text-anchor="middle" dominant-baseline="middle">d</text>
<text class="tm" x="230" y="219" text-anchor="middle" dominant-baseline="middle">e</text>
<text class="ts" x="410" y="219" text-anchor="middle" dominant-baseline="middle">可继续写入（旧字节未清零）</text>
<line class="la" x1="250" y1="198" x2="250" y2="240"/>
<line class="ld" x1="570" y1="198" x2="570" y2="240"/>
<text class="tm" x="590" y="219" dominant-baseline="middle">pos=2 lim=10</text>
<rect class="bg" x="20" y="258" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="270" text-anchor="middle" dominant-baseline="middle">flip 切到读模式 · compact 保留未读数据并切回写模式 · clear 不擦数据只重置指针</text>
</svg>
<figcaption>图 2：同一个 ByteBuffer 在写入、flip、读取、compact 四个时刻的指针位置</figcaption>
</figure>

三个高频错误：

```java
// 错误 1：写完直接 write，忘记 flip —— position=5, limit=10，发出去的是 5 个垃圾字节
buf.put(data);
channel.write(buf);

// 错误 2：读了一部分就 clear —— 未读的 d、e 被后续写入覆盖，表现为「偶发丢字节」
channel.write(buf);
buf.clear();

// 正确：flip 读、compact 回写模式，保留没写出去的部分
buf.put(data);
buf.flip();
channel.write(buf);   // 非阻塞下可能只写出一部分
buf.compact();        // 未写出的数据移到开头，继续 put
```

还要注意 heap 与 direct 的区别：`ByteBuffer.allocate()` 分配在堆上，`SocketChannel.write(heapBuf)` 时 JDK 会先把它拷到一块临时 direct buffer（`sun.nio.ch.Util` 的线程本地缓存）再交给内核，多一次拷贝；`allocateDirect()` 省掉这次拷贝，但分配 / 回收昂贵，适合池化复用——这正是 Netty `PooledByteBufAllocator` 默认用池化 direct 内存的原因。

## 四、Selector 底下是什么：epoll、kqueue 与触发模式

`Selector.open()` 通过 `SelectorProvider` 选择平台实现：

| 平台 | JDK 实现类 | 系统调用 | 特点 |
| --- | --- | --- | --- |
| Linux | `sun.nio.ch.EPollSelectorImpl` | `epoll_create` / `epoll_ctl` / `epoll_wait` | O(就绪数)，适合海量连接 |
| macOS / BSD | `sun.nio.ch.KQueueSelectorImpl` | `kqueue` / `kevent` | 与 epoll 同级别 |
| Windows | `sun.nio.ch.WindowsSelectorImpl` | `select` | 每 1024 个句柄一组，靠辅助线程扩展，只适合开发机 |

epoll 的关键优势是「注册一次，反复等待」：`epoll_ctl` 把 fd 加入内核的红黑树，`epoll_wait` 只返回就绪列表，每次等待的成本与**就绪连接数**相关，而不是与总连接数相关。对比 `select` / `poll` 每次都要把全部 fd 拷进内核再线性扫描，1 万连接时差距就是数量级。

**水平触发（LT）与边缘触发（ET）：**

| 模式 | 通知时机 | 没读完会怎样 | 谁在用 |
| --- | --- | --- | --- |
| 水平触发 LT | 只要缓冲区里还有数据，每次 `epoll_wait` 都报告 | 下一轮继续报告，不会丢 | JDK `EPollSelectorImpl` |
| 边缘触发 ET | 只在状态变化（新数据到达）时报告一次 | 若不读到 `EAGAIN`，可能再也收不到通知 | Netty native epoll 默认（`EpollMode.EDGE_TRIGGERED`） |

LT 更宽容，但「就绪而不处理」会导致空转；ET 系统调用更少，但要求每次把数据读干净，或者自己记住「还没读完」并安排下一次读取。Netty 的 native epoll 传输在 ET 模式下就有这类补偿逻辑；可以通过 `EpollChannelOption.EPOLL_MODE` 切换，细节见 [Native 传输：Epoll、KQueue 与 io_uring](#/transport/native)。

## 五、AIO 为什么没被 Netty 采用

JDK 7 引入了 `AsynchronousSocketChannel`（NIO.2 / AIO），模型是 Proactor：发起 `read(buffer, attachment, handler)`，内核（或 JDK）读完后回调 `CompletionHandler`。听起来更先进，但 Netty 4 不提供 AIO 传输，原因很实际：

1. **Linux 上没有真正的异步网络 IO。** JDK 在 Linux 上用 epoll 加线程池模拟 AIO（`sun.nio.ch.EPollPort`），本质还是 Reactor，多了一层回调与线程切换，性能没有优势。
2. **缓冲区必须预先交出去。** Proactor 发起读时就要给一块 buffer：1 万个空闲长连接 × 8 KB = 80 MB 内存被挂起等待；Reactor 可以等数据就绪后再从内存池取 buffer。
3. **线程模型不可控。** 回调跑在 AIO 的 group 线程里，难以保证「一个连接的事件始终在同一线程」这一 Netty 的核心不变量。

Netty 5 的早期 alpha 曾经有过 AIO 传输，后来移除了。如今真正的 Linux 异步 IO 方向是 io_uring：Netty 先以 incubator 项目提供，4.2 起纳入主线（以所用版本为准）。

## 例子：40 行以内的原生 NIO echo 服务

```java
public final class NioEcho {
    public static void main(String[] args) throws IOException {
        Selector selector = Selector.open();
        ServerSocketChannel server = ServerSocketChannel.open();
        server.bind(new InetSocketAddress(9000));
        server.configureBlocking(false);
        server.register(selector, SelectionKey.OP_ACCEPT);
        while (true) {
            selector.select();                               // 阻塞到有就绪 key
            Iterator<SelectionKey> it = selector.selectedKeys().iterator();
            while (it.hasNext()) {
                SelectionKey key = it.next();
                it.remove();                                 // 必须手动移除
                if (key.isAcceptable()) {
                    SocketChannel ch = server.accept();
                    ch.configureBlocking(false);
                    ch.register(selector, SelectionKey.OP_READ, ByteBuffer.allocate(1024));
                } else if (key.isReadable()) {
                    SocketChannel ch = (SocketChannel) key.channel();
                    ByteBuffer buf = (ByteBuffer) key.attachment();
                    int n = ch.read(buf);                    // 对端 RST 时抛 IOException
                    if (n < 0) { key.cancel(); ch.close(); continue; }
                    buf.flip();
                    ch.write(buf);                           // 可能只写出一部分
                    buf.compact();
                }
            }
        }
    }
}
```

用 `nc localhost 9000` 能跑通，但离生产差得很远。逐条对照：

| 留下的问题 | 线上现象 | Netty 的对应方案 |
| --- | --- | --- |
| 没有消息边界 | 业务协议出现半包 / 粘包，偶发解析失败 | `ByteToMessageDecoder`、`LengthFieldBasedFrameDecoder` |
| 写不完没有注册 `OP_WRITE` | 对端读得慢时 buf 写满，`read()` 返回 0 但 key 仍就绪（LT），CPU 100% | `ChannelOutboundBuffer` + 按需注册 `OP_WRITE` + 水位线 |
| 单线程跑全部连接 | 只用一个核；任何一次慢处理阻塞所有连接 | `EventLoopGroup`：多个 EventLoop，Channel 固定绑定其一 |
| 一个连接的 `IOException` 未捕获 | 一个客户端 RST，整个 accept/read 循环崩掉 | 异常在 pipeline 内传播，`exceptionCaught` 只影响该连接 |
| 每连接 1 KB 堆 buffer | 1 万连接常驻 10 MB，写出时还要拷到临时 direct buffer | 池化 direct `ByteBuf` + 自适应读缓冲（`AdaptiveRecvByteBufAllocator`） |
| 没有超时 / 空闲检测 | 半开连接堆积，fd 慢慢耗尽 | `IdleStateHandler`、`EventLoop.schedule` |
| 依赖 `select()` 一定阻塞 | 命中 epoll 空轮询 bug 时线程空转 | `NioEventLoop` 计数并重建 Selector |

## 深化：epoll 空轮询——为什么「select 返回 0」也是一种故障

在某些 JDK + Linux 内核组合上（多数报告集中在 JDK 6/7 时代，典型如 JDK-6670302），连接被对端异常重置后，epoll 会对一个已失效的 fd 持续报告事件，而 JDK 的 Selector 过滤后又得出「0 个就绪 key」。结果是：

```text
select() 本应阻塞 → 立刻返回 0 → 循环 → 立刻返回 0 → ……
```

上面那个 echo 服务会在没有任何流量时把一个核跑满，`top -H` 能看到对应线程 100%，jstack 里它永远在 `select` 附近。由于 `select()` 返回 0 本身是合法的（被 `wakeup()` 唤醒、超时到期也会返回 0），**不能简单地把「返回 0」当错误**，只能看「是否连续、过于频繁地提前返回」。

Netty 的做法是：`NioEventLoop` 记录连续「既没有就绪 key 也没有执行任务」的 select 次数，达到 `io.netty.selectorAutoRebuildThreshold`（默认 512）时，新建一个 Selector，把旧 Selector 上所有 Channel 连同 interest ops 和 attachment 重新注册过去，再关闭旧的。日志里会看到类似 `Selector.select() returned prematurely 512 times in a row; rebuilding Selector` 的告警。完整的 run 循环与重建逻辑见 [NioEventLoop 内部：select、IO 与任务队列](#/core/eventloop)。

> [!TIP] 这条 bug 的工程启示
> 新版 JDK 上已很少复现，但它说明了一点：直接使用 NIO 时，你要为 JDK 和内核的行为差异兜底。Netty 的价值有一半在于这些已经替你踩过、修过的坑。

## 常见坑

1. **遍历 `selectedKeys()` 不调用 `remove()`**：同一事件下一轮重复出现，`accept()` 返回 null 导致 NPE。
2. **常驻注册 `OP_WRITE`**：发送缓冲区几乎总可写，`select()` 立刻返回，空转 CPU 100%。
3. **忘记 `flip()` 或 `flip()` 两次**：前者发出垃圾数据，后者 `limit` 变 0、什么也读不到。
4. **用 `clear()` 代替 `compact()`**：部分写出时剩余数据被覆盖，表现为偶发丢字节、协议错位。
5. **把 `read()` 返回 0 当作连接关闭**：非阻塞下 0 只表示「暂时没数据」，-1 才是对端关闭。
6. **在 select 线程里做阻塞操作**（查库、同步 RPC）：所有连接一起卡住，这和 Netty 里阻塞 EventLoop 是同一个问题。
7. **以为 BIO 一定比 NIO 慢**：连接数少、请求短时 BIO 吞吐和延迟都不差；NIO 的优势在连接数与线程数解耦。

## 自测题

> [!QUESTION] 1 万个连接用 BIO，默认栈大小下线程栈要预留多少虚拟内存？为什么实际物理占用往往小得多？
> 10,000 × 1 MB ≈ 9.8 GB 虚拟地址预留。物理内存只为实际触碰过的栈页分配，浅调用栈每线程可能只用几十到一两百 KB，所以 RSS 约 1 GB 量级；但线程数仍会撞上 `ulimit -u` / `threads-max` 等限制，并带来上下文切换成本。

> [!QUESTION] 为什么不能一直注册 OP_WRITE？正确用法是什么？
> 发送缓冲区大部分时间都有空间，`OP_WRITE` 几乎永远就绪，常驻会让 `select()` 每次立刻返回导致空转。正确做法：先直接写，写不完才注册 `OP_WRITE`，写完后立即从 interestOps 中移除。

> [!QUESTION] ByteBuffer 写入 abcde（capacity 10）后 flip，再 get 3 字节，然后 compact，position 与 limit 各是多少？
> flip 后 pos=0、lim=5；读 3 字节后 pos=3、lim=5；compact 把 d、e 移到开头，pos=2、lim=10，回到写模式。

> [!QUESTION] 水平触发和边缘触发的区别是什么？JDK 和 Netty native epoll 分别用哪种？
> LT 在缓冲区有数据时每次都通知；ET 只在新数据到达时通知一次，必须读到 EAGAIN 或自行安排后续读取。JDK 的 `EPollSelectorImpl` 用 LT，Netty native epoll 默认 ET，可用 `EpollChannelOption.EPOLL_MODE` 调整。

> [!QUESTION] Netty 为什么不用 JDK AIO？
> Linux 上 JDK AIO 是用 epoll + 线程池模拟的，没有性能收益；Proactor 要求读之前就交出 buffer，空闲长连接会挂住大量内存；回调线程不可控，破坏「一个 Channel 固定一个线程」的模型。

> [!QUESTION] 「select() 返回 0」什么时候是正常的，什么时候是空轮询？Netty 如何区分？
> 被 `wakeup()` 唤醒、超时到期、线程中断都可能返回 0，是正常的。只有在没有就绪 key、也没有任务要执行的情况下连续提前返回才可疑；Netty 统计这种连续次数，达到 512（`io.netty.selectorAutoRebuildThreshold`）时重建 Selector。
