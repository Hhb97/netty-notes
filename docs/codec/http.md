---
level: 进阶
tags: [HTTP, HttpServerCodec, HttpObjectAggregator, chunked, keep-alive, 100-continue]
summary: HttpServerCodec 解出哪些消息、聚合与流式怎么选、chunked 与 keep-alive 怎么处理，以及一个正确释放内存的 JSON 服务。
---

# HTTP 编解码：HttpServerCodec、聚合与分块传输

> [!ABSTRACT] 一句话版本
> - `HttpServerCodec` = `HttpRequestDecoder` + `HttpResponseEncoder`，解码结果是流：`HttpRequest` + 若干 `HttpContent` + `LastHttpContent`。
> - `HttpObjectAggregator` 拼出 `FullHttpRequest`，代价是 body 全驻内存：`maxContentLength` × 并发 = 最坏直接内存。
> - 响应要说清 body 在哪结束（`Content-Length` / chunked / 写完关连接）；`FullHttpRequest` 有引用计数，谁持有谁释放。

## 一、HttpServerCodec 拆开看：消息类型与解码顺序

`HttpServerCodec` 继承 `CombinedChannelDuplexHandler<HttpRequestDecoder, HttpResponseEncoder>`，一个 Handler 占住入站、出站两个方向；它还记住每个请求的方法，响应 `HEAD` 时不写 body——这是推荐用组合类而不是分别 `addLast` 两个 Handler 的原因。

解码器（`HttpObjectDecoder`，继承 `ByteToMessageDecoder`）按「请求行 → 头 → body」推进，**body 读到多少交多少，不等齐**：

| 解码产物 | 接口 / 常见实现 | 含义 | 引用计数 |
| --- | --- | --- | --- |
| 请求行 + 头 | `HttpRequest` / `DefaultHttpRequest` | 方法、URI、版本、headers | 否 |
| body 片段 | `HttpContent` / `DefaultHttpContent` | 一段 `ByteBuf`，≤ `maxChunkSize` | **是** |
| 最后一段 | `LastHttpContent` | 可能带数据和 trailing headers；无 body 时是 `LastHttpContent.EMPTY_LAST_CONTENT` | **是** |
| 聚合后的完整请求 | `FullHttpRequest` | `HttpRequest` + `LastHttpContent` 合一，由聚合器产出 | **是** |

所以没有 body 的 `GET` 也会产生两个对象：`HttpRequest` 和 `EMPTY_LAST_CONTENT`。body 长度有两种描述：`Content-Length: N`，或 `Transfer-Encoding: chunked`（每块前缀十六进制长度，以 `0\r\n\r\n` 收尾，常见于边生成边上传）。

<figure class="fig">
<svg viewBox="0 0 760 336" class="dg" role="img" aria-label="图 1：chunked 请求的字节如何被解成 HttpRequest、HttpContent 与 LastHttpContent">
<text class="ts" x="170" y="30" text-anchor="middle">线路上的字节（Transfer-Encoding: chunked）</text>
<text class="ts" x="520" y="30" text-anchor="middle">HttpServerCodec 解出的对象</text>
<text class="ts" x="695" y="30" text-anchor="middle">聚合后</text>
<rect class="b" x="20" y="50" width="300" height="38" rx="8"/>
<rect class="b" x="20" y="98" width="300" height="38" rx="8"/>
<rect class="b" x="20" y="146" width="300" height="38" rx="8"/>
<rect class="b" x="20" y="194" width="300" height="38" rx="8"/>
<rect class="b" x="20" y="242" width="300" height="38" rx="8"/>
<text class="ts" x="170" y="61" text-anchor="middle" dominant-baseline="middle">POST /upload HTTP/1.1</text>
<text class="ts" x="170" y="77" text-anchor="middle" dominant-baseline="middle">Transfer-Encoding: chunked + 空行</text>
<text class="ts" x="170" y="117" text-anchor="middle" dominant-baseline="middle">2000\r\n · 8192 字节 · \r\n</text>
<text class="ts" x="170" y="165" text-anchor="middle" dominant-baseline="middle">2000\r\n · 8192 字节 · \r\n</text>
<text class="ts" x="170" y="213" text-anchor="middle" dominant-baseline="middle">800\r\n · 2048 字节 · \r\n</text>
<text class="ts" x="170" y="253" text-anchor="middle" dominant-baseline="middle">0\r\n（终止块）</text>
<text class="ts" x="170" y="269" text-anchor="middle" dominant-baseline="middle">X-Checksum: 9f2c\r\n · \r\n（trailer）</text>
<line class="l" x1="320" y1="69" x2="420" y2="69" marker-end="url(#arr)"/>
<line class="l" x1="320" y1="117" x2="420" y2="117" marker-end="url(#arr)"/>
<line class="l" x1="320" y1="165" x2="420" y2="165" marker-end="url(#arr)"/>
<line class="l" x1="320" y1="213" x2="420" y2="213" marker-end="url(#arr)"/>
<line class="l" x1="320" y1="261" x2="420" y2="261" marker-end="url(#arr)"/>
<rect class="b1" x="420" y="50" width="200" height="38" rx="8"/>
<rect class="b3" x="420" y="98" width="200" height="38" rx="8"/>
<rect class="b3" x="420" y="146" width="200" height="38" rx="8"/>
<rect class="b3" x="420" y="194" width="200" height="38" rx="8"/>
<rect class="b5" x="420" y="242" width="200" height="38" rx="8"/>
<text class="ts" x="520" y="69" text-anchor="middle" dominant-baseline="middle">HttpRequest：方法、URI、头</text>
<text class="ts" x="520" y="117" text-anchor="middle" dominant-baseline="middle">HttpContent（8192 B）</text>
<text class="ts" x="520" y="165" text-anchor="middle" dominant-baseline="middle">HttpContent（8192 B）</text>
<text class="ts" x="520" y="213" text-anchor="middle" dominant-baseline="middle">HttpContent（2048 B）</text>
<text class="ts" x="520" y="261" text-anchor="middle" dominant-baseline="middle">LastHttpContent + trailer</text>
<line class="ld" x1="620" y1="69" x2="650" y2="69" marker-end="url(#arr)"/>
<line class="ld" x1="620" y1="117" x2="650" y2="117" marker-end="url(#arr)"/>
<line class="ld" x1="620" y1="165" x2="650" y2="165" marker-end="url(#arr)"/>
<line class="ld" x1="620" y1="213" x2="650" y2="213" marker-end="url(#arr)"/>
<line class="ld" x1="620" y1="261" x2="650" y2="261" marker-end="url(#arr)"/>
<rect class="b2" x="650" y="50" width="90" height="230" rx="9"/>
<text class="ts" x="695" y="135" text-anchor="middle" dominant-baseline="middle">Full</text>
<text class="ts" x="695" y="155" text-anchor="middle" dominant-baseline="middle">HttpRequest</text>
<text class="ts" x="695" y="175" text-anchor="middle" dominant-baseline="middle">18 432 B</text>
<text class="ts" x="695" y="195" text-anchor="middle" dominant-baseline="middle">1 个对象</text>
<rect class="bg" x="20" y="296" width="720" height="28" rx="7"/>
<text class="ts" x="380" y="310" text-anchor="middle" dominant-baseline="middle">maxChunkSize = 8192：超过 8192 的 chunk 会被拆成多个 HttpContent，而不是被拒绝</text>
</svg>
<figcaption>图 1：同一个 chunked 上传，线路上是 4 个 chunk，解码后是 1 + 3 + 1 个对象，聚合器再把它们拼成 1 个 FullHttpRequest</figcaption>
</figure>

chunk 边界和 `HttpContent` 边界**不一一对应**：64 KB 的 chunk 会被切成 8 段，半个 chunk 到达时也先交出半个；trailer 只能从 `LastHttpContent.trailingHeaders()` 取。

## 二、解码器的三个上限与 DecoderResult

`HttpServerCodec()` 无参构造等价于 `new HttpServerCodec(4096, 8192, 8192)`：

| 参数 | 默认值 | 管什么 | 超限时 |
| --- | --- | --- | --- |
| `maxInitialLineLength` | 4096 | 请求行长度（含 URI 和 query） | 产出一个 `decoderResult()` 失败的消息 |
| `maxHeaderSize` | 8192 | 所有头加起来的字节数 | 同上 |
| `maxChunkSize` | 8192 | 单个 `HttpContent` 的最大字节数 | **不报错**，只是切得更碎 |

HTTP 解码器遇到非法输入**通常不走 `exceptionCaught`**，而是交出一个 `decoderResult()` 失败的消息（原因是 `TooLongFrameException`，较新的 4.1 细分为 `TooLongHttpLineException` / `TooLongHttpHeaderException`），并丢弃该连接的剩余输入。所以业务 Handler 第一步要检查 `req.decoderResult().isSuccess()`，失败按原因回 414 / 431 / 400 并关连接（见第六节代码）。

典型现场：前端把大 JSON 塞进 GET 的 query，URI 超过 4 KB，服务端无异常日志——正解是改 POST 而不是调大上限。`maxHeaderSize` 常被大 Cookie 和追踪头撑爆，上调到 16 KB 很常见。较新的 4.1 还提供 `HttpDecoderConfig` 统一配置（以所用版本源码为准）。

## 三、聚合还是流式：HttpObjectAggregator 的内存账

`HttpObjectAggregator(int maxContentLength)` 把消息流拼成 `FullHttpRequest`，body 放在 `CompositeByteBuf` 里（组件过多时合并，产生一次整体拷贝）。代价与附带行为：

1. **整个 body 驻留内存直到你释放**，直接内存 ≈ 并发 × body 大小。
2. **超限替你回 413**：带 `Content-Length` 的读 body 前就拒绝；chunked 读到一半才发现，回 413 后连接通常被关（以所用版本源码为准）。
3. **顺带处理 `Expect: 100-continue`**：合法回 `100 Continue`，超限回 `417`。

流式处理直接消费 `HttpContent`、逐段释放，内存只与在途段数有关。

| 维度 | 聚合（`FullHttpRequest`） | 流式（`HttpContent` 逐段） |
| --- | --- | --- |
| 单请求内存 | ≈ body 大小（合并时短暂接近 2 倍） | ≈ 一两个 read 的大小，常见 8～64 KB |
| 代码 | 简单 | Handler 有状态，要处理中断与超限计数 |
| 适合 | JSON / 表单 API，body ≤ 1 MB | 文件上传、代理转发 |
| 背压 | 无：读满才交给你 | `autoRead=false` 让 TCP 窗口挡住客户端 |

结论：**API 用聚合，`maxContentLength` 按接口真实上限设（如 1 MB）；上传和代理用流式**。两类接口并存时，可在 `HttpRequest` 到达后按 URI 动态 `addAfter` 聚合器，或干脆拆端口。

## 四、Keep-Alive、Content-Length 与 100-continue

服务端每个响应都要回答：**body 在哪结束？写完连接还要不要？** `HttpUtil.isKeepAlive(req)` 的规则是：HTTP/1.1 默认 true，除非带 `Connection: close`；HTTP/1.0 默认 false，除非带 `Connection: keep-alive`（此时响应也要带回这个头，否则客户端自己关）。`HttpUtil.setKeepAlive(resp, keepAlive)` 按版本自动写或删 `Connection` 头；false 时写完加 `ChannelFutureListener.CLOSE`。也可在 codec 后放 `HttpServerKeepAliveHandler` 统一处理。

**忘记 `Content-Length` 最常见**：`HttpResponseEncoder` 不替你算长度。长连接下既无长度又非 chunked 的响应，客户端只能「读到连接关闭」，表现为一直挂到超时，服务端日志却一切正常。

`Expect: 100-continue` 是上传前的试探：先发头，等 `100 Continue` 再发 body，被拒就省下上传流量。聚合器自动处理；流式时在 codec 后加 `HttpServerExpectContinueHandler`，或判断 `HttpUtil.is100ContinueExpected(req)` 后手动回 `CONTINUE`。都不处理时，curl 会等约 1 秒超时才发 body，每个上传凭空多 1 秒。

## 五、压缩与大文件：HttpContentCompressor、ChunkedWriteHandler

`HttpContentCompressor` 入站记下 `Accept-Encoding`，出站按它压缩（gzip / deflate；新版本在依赖存在时支持 br、zstd，以所用版本源码为准），默认级别 6，并把 `Content-Length` 改成 chunked。注意：小响应压缩不划算，可用 `new HttpContentCompressor(6, 15, 8, 1024)` 跳过 1 KB 以下（新版本推荐 `CompressionOptions` 形式）；每个压缩中的响应持有约 256 KB 的 zlib 上下文，1 万个并发大响应就是约 2.5 GB。

大文件不能先读进 `ByteBuf` 再写。`ChunkedWriteHandler` 配合 `ChunkedInput` 只在 Channel 可写时拉下一块（`ChunkedFile` 默认 8192 字节），天然带背压。

```java
RandomAccessFile raf = new RandomAccessFile(file, "r");
long len = raf.length();
HttpResponse resp = new DefaultHttpResponse(HttpVersion.HTTP_1_1, HttpResponseStatus.OK);
HttpUtil.setContentLength(resp, len);
resp.headers().set(HttpHeaderNames.CONTENT_TYPE, HttpHeaderValues.APPLICATION_OCTET_STREAM);
ctx.write(resp);
if (ctx.pipeline().get(SslHandler.class) == null) {   // 明文：sendfile 零拷贝
    ctx.write(new DefaultFileRegion(raf.getChannel(), 0, len));
    ctx.writeAndFlush(LastHttpContent.EMPTY_LAST_CONTENT);
} else {                                               // TLS：分块读入用户态加密
    ctx.writeAndFlush(new HttpChunkedInput(new ChunkedFile(raf, 0, len, 8192)));
}
```

`HttpChunkedInput` 读完自动产出 `LastHttpContent`。`DefaultFileRegion` 绕过所有 `HttpObject` 处理，**不能与压缩用于同一响应**，否则头写着 gzip、body 却是原始字节。详见 [零拷贝与 CompositeByteBuf](#/perf/zero-copy)。

## 六、一个最小 HTTP 服务：Pipeline 与 JSON Handler

<figure class="fig">
<svg viewBox="0 0 760 216" class="dg" role="img" aria-label="图 2：HTTP 服务端 Pipeline，入站解码与聚合，出站分块、压缩与编码">
<text class="ts" x="380" y="26" text-anchor="middle">HTTP 服务端 Pipeline：读从左到右（实线），写从右到左（强调色）</text>
<rect class="b" x="20" y="50" width="105" height="72" rx="9"/>
<rect class="b1" x="143" y="50" width="105" height="72" rx="9"/>
<rect class="b3" x="266" y="50" width="105" height="72" rx="9"/>
<rect class="b2" x="389" y="50" width="105" height="72" rx="9"/>
<rect class="b5" x="512" y="50" width="105" height="72" rx="9"/>
<rect class="b" x="635" y="50" width="105" height="72" rx="9"/>
<text class="ts" x="72" y="68" text-anchor="middle" dominant-baseline="middle">head</text>
<text class="ts" x="72" y="86" text-anchor="middle" dominant-baseline="middle">Socket</text>
<text class="ts" x="72" y="104" text-anchor="middle" dominant-baseline="middle">ByteBuf</text>
<text class="ts" x="195" y="68" text-anchor="middle" dominant-baseline="middle">HttpServer</text>
<text class="ts" x="195" y="86" text-anchor="middle" dominant-baseline="middle">Codec</text>
<text class="ts" x="195" y="104" text-anchor="middle" dominant-baseline="middle">解码 + 编码</text>
<text class="ts" x="318" y="68" text-anchor="middle" dominant-baseline="middle">HttpContent</text>
<text class="ts" x="318" y="86" text-anchor="middle" dominant-baseline="middle">Compressor</text>
<text class="ts" x="318" y="104" text-anchor="middle" dominant-baseline="middle">出站 gzip</text>
<text class="ts" x="441" y="68" text-anchor="middle" dominant-baseline="middle">HttpObject</text>
<text class="ts" x="441" y="86" text-anchor="middle" dominant-baseline="middle">Aggregator</text>
<text class="ts" x="441" y="104" text-anchor="middle" dominant-baseline="middle">聚合 ≤ 1 MB</text>
<text class="ts" x="564" y="68" text-anchor="middle" dominant-baseline="middle">ChunkedWrite</text>
<text class="ts" x="564" y="86" text-anchor="middle" dominant-baseline="middle">Handler</text>
<text class="ts" x="564" y="104" text-anchor="middle" dominant-baseline="middle">大文件分块</text>
<text class="ts" x="687" y="68" text-anchor="middle" dominant-baseline="middle">JsonHandler</text>
<text class="ts" x="687" y="86" text-anchor="middle" dominant-baseline="middle">业务线程组</text>
<text class="ts" x="687" y="104" text-anchor="middle" dominant-baseline="middle">释放请求</text>
<line class="l" x1="125" y1="78" x2="143" y2="78" marker-end="url(#arr)"/>
<line class="l" x1="248" y1="78" x2="266" y2="78" marker-end="url(#arr)"/>
<line class="l" x1="371" y1="78" x2="389" y2="78" marker-end="url(#arr)"/>
<line class="l" x1="494" y1="78" x2="512" y2="78" marker-end="url(#arr)"/>
<line class="l" x1="617" y1="78" x2="635" y2="78" marker-end="url(#arr)"/>
<line class="la" x1="143" y1="96" x2="125" y2="96" marker-end="url(#arr-a)"/>
<line class="la" x1="266" y1="96" x2="248" y2="96" marker-end="url(#arr-a)"/>
<line class="la" x1="389" y1="96" x2="371" y2="96" marker-end="url(#arr-a)"/>
<line class="la" x1="512" y1="96" x2="494" y2="96" marker-end="url(#arr-a)"/>
<line class="la" x1="635" y1="96" x2="617" y2="96" marker-end="url(#arr-a)"/>
<rect class="bg" x="20" y="140" width="720" height="28" rx="7"/>
<text class="ts" x="380" y="154" text-anchor="middle" dominant-baseline="middle">inbound：字节 → HttpRequest + HttpContent × n + LastHttpContent → FullHttpRequest</text>
<rect class="bg" x="20" y="176" width="720" height="28" rx="7"/>
<text class="ts" x="380" y="190" text-anchor="middle" dominant-baseline="middle">outbound：FullHttpResponse / HttpChunkedInput → 分块 → gzip → HTTP/1.1 字节</text>
</svg>
<figcaption>图 2：压缩器夹在 codec 与 ChunkedWriteHandler 之间，才能压到分块产出的 HttpContent；业务 Handler 放在独立线程组</figcaption>
</figure>

```java
public class HttpServerInitializer extends ChannelInitializer<SocketChannel> {
    // 一个 Channel 固定绑定组里的一个执行器，同连接上的请求仍按顺序处理
    private final EventExecutorGroup bizGroup = new DefaultEventExecutorGroup(32);

    @Override
    protected void initChannel(SocketChannel ch) {
        ChannelPipeline p = ch.pipeline();
        p.addLast("codec", new HttpServerCodec(4096, 16 * 1024, 8192));
        p.addLast("compressor", new HttpContentCompressor());
        p.addLast("aggregator", new HttpObjectAggregator(1024 * 1024)); // 1 MB 上限
        p.addLast("chunked", new ChunkedWriteHandler());
        p.addLast(bizGroup, "json", new JsonHandler());
    }
}
```

压缩器出站时必须位于 `ChunkedWriteHandler` 与 codec 之间；业务 Handler 挂到独立线程组，阻塞不会卡住 EventLoop（取舍见 [业务线程池隔离：别阻塞 EventLoop](#/perf/threading)）。

```java
public class JsonHandler extends SimpleChannelInboundHandler<FullHttpRequest> {
    private static final ObjectMapper MAPPER = new ObjectMapper(); // Jackson，线程安全

    @Override
    protected void channelRead0(ChannelHandlerContext ctx, FullHttpRequest req) throws Exception {
        if (!req.decoderResult().isSuccess()) {
            sendErrorAndClose(ctx, HttpResponseStatus.BAD_REQUEST);
            return;
        }
        boolean keepAlive = HttpUtil.isKeepAlive(req);
        // 必须在 channelRead0 返回前读完 content：返回后父类会自动 release(req)
        OrderRequest in = MAPPER.readValue(new ByteBufInputStream(req.content()), OrderRequest.class);
        byte[] body = MAPPER.writeValueAsBytes(orderService.place(in));

        FullHttpResponse resp = new DefaultFullHttpResponse(
                HttpVersion.HTTP_1_1, HttpResponseStatus.OK, Unpooled.wrappedBuffer(body));
        resp.headers().set(HttpHeaderNames.CONTENT_TYPE, HttpHeaderValues.APPLICATION_JSON);
        HttpUtil.setContentLength(resp, body.length);   // 少了这行，长连接客户端会一直等
        HttpUtil.setKeepAlive(resp, keepAlive);
        ChannelFuture f = ctx.writeAndFlush(resp);      // resp 的释放交给出站链路
        if (!keepAlive) {
            f.addListener(ChannelFutureListener.CLOSE);
        }
    }
}
```

三个归属：**线程**——`channelRead0` 跑在 `bizGroup`；**内存**——`req` 在方法返回后由父类释放，`resp` 交给出站链路写出后释放；**连接**——非长连接由写完成监听器关闭。若要交给自己的线程池异步执行，自动释放就成了陷阱：

```java
// 错误：channelRead0 返回后 req 已被释放，池化内存可能已被别的连接复用
executor.execute(() -> process(ctx, req));

// 正确：retain 后转交，由异步任务在 finally 里释放
FullHttpRequest held = req.retain();
executor.execute(() -> {
    try { process(ctx, held); } finally { held.release(); }
});
```

错误写法在测试环境往往「能跑」，上线后才出现偶发 JSON 解析失败和 `IllegalReferenceCountException: refCnt: 0`。

## 例子：1 000 个并发上传的内存账

上传接口写成 `new HttpObjectAggregator(10 * 1024 * 1024)`，JVM `-Xmx4g`，未设 `-XX:MaxDirectMemorySize`（默认约等于最大堆，4 GB）。

```text
最坏直接内存 = 并发上传数 × maxContentLength
            = 1 000 × 10 MB = 10 000 MB ≈ 9.8 GB      > 4 GB 上限
合并拷贝时峰值还会更高：单个 10 MB 请求合并瞬间 ≈ 20 MB
能安全承载的并发 ≈ 4 GB × 0.7（给池化与其他连接留余量）/ 10 MB ≈ 280
```

压测现象：三百并发左右开始出现 `OutOfDirectMemoryError`，客户端看到 connection reset，同进程其他 API 的分配也一起失败。

改成流式：有状态的 `SimpleChannelInboundHandler<HttpObject>` 在 `HttpRequest` 时开临时文件，每个 `HttpContent` 写盘并计数（超限回 413），`LastHttpContent` 时回 201，`channelInactive` 删半截文件。每连接在途约 64 KB，`1 000 × 64 KB ≈ 64 MB`，相差两个数量级。`multipart/form-data` 用 `HttpPostRequestDecoder` + `DefaultHttpDataFactory`，后者默认把超过 16 KB（`MINSIZE`）的字段落盘。

## 深化：流式上传如何把背压传回客户端

流式只解决了「body 不全驻内存」，没解决「下游比上游慢」。上传落到对象存储只有 20 MB/s，客户端却以 200 MB/s 上传：每秒 180 MB 的 `HttpContent` 堆在业务线程组的任务队列里，内存照样爆，只是换了地方。正确做法是把下游速度反映到 TCP 接收窗口上：

1. 在途字节超过高水位（如 4 MB）时 `ctx.channel().config().setAutoRead(false)`，不再从 socket 读；
2. 内核接收缓冲区填满，TCP 窗口归零，客户端 `write` 阻塞，速度被压到 20 MB/s；
3. 降到低水位（如 1 MB）时 `setAutoRead(true)` 恢复。

这是写方向水位线在读方向的镜像，见 [写缓冲、水位线与背压](#/perf/backpressure)；长期 `autoRead=false` 的连接要配读超时防慢速攻击，见 [安全防护：超大帧、慢连接与连接洪泛](#/reliability/defense)。另外 pipelining 要求响应按请求顺序返回：一个 Channel 固定一个执行器时天然有序，自己分发到多线程池就得按序号重排。

## 常见坑

1. **忘记 `Content-Length`**：客户端挂到超时；不想算就 `HttpUtil.setTransferEncodingChunked(resp, true)`。
2. **没装聚合器却收 `FullHttpRequest`**：类型匹配不上，消息在 tail 被丢弃（DEBUG 日志 “Discarded inbound message”）。
3. **交给业务线程不 `retain()`**：偶发脏数据；`retain()` 后忘记 `release()` 则报 `LEAK:`。
4. **在 EventLoop 上阻塞**：直接查库，同一 EventLoop 上几千个连接 p99 从 5 ms 涨到秒级。
5. **`maxContentLength` 设成 100 MB 或 `Integer.MAX_VALUE`**：等于关掉保护。
6. **不检查 `decoderResult()`**：坏请求的 URI 变成 `/bad-request`，业务报怪错。
7. **`DefaultFileRegion` 与压缩 / TLS 混用**：头与 body 不匹配；TLS 下改用 `HttpChunkedInput`。

## 自测题

> [!QUESTION] 一个没有 body 的 GET 请求经过 `HttpServerCodec` 后，业务 Handler 会收到几个对象？分别是什么？
> 两个：`HttpRequest` 和 `LastHttpContent.EMPTY_LAST_CONTENT`；加了 `HttpObjectAggregator` 才合成一个 `FullHttpRequest`。

> [!QUESTION] `maxChunkSize` = 8192 时来了一个 64 KB 的 chunk，会怎样？
> 不报错，被切成至少 8 个 ≤ 8192 字节的 `HttpContent`。它控制单段大小，不是上限保护。

> [!QUESTION] 1 000 个并发上传、`maxContentLength` = 10 MB、直接内存上限 4 GB，会 OOM 吗？流式要多少？
> 最坏 1 000 × 10 MB ≈ 9.8 GB > 4 GB，会 `OutOfDirectMemoryError`，安全并发约 280。流式每连接在途约 64 KB，合计约 64 MB。

> [!QUESTION] HTTP/1.0 客户端带 `Connection: keep-alive`，响应要注意什么？
> 必须带 `Content-Length`，并带回 `Connection: keep-alive`（`HttpUtil.setKeepAlive(resp, true)` 按版本写入），否则 1.0 客户端读完就关连接。

> [!QUESTION] 不处理 `Expect: 100-continue` 会怎样？
> curl 等客户端约 1 秒超时后才发 body，每个上传多 1 秒延迟，且超限请求无法在上传前被 413/417 拒绝。聚合器自动处理；流式时用 `HttpServerExpectContinueHandler`。

> [!QUESTION] 下载 2 GB 文件，明文和 TLS 分别怎么写？
> 先写带 `Content-Length` 的 `HttpResponse`。明文用 `DefaultFileRegion` 零拷贝再补 `EMPTY_LAST_CONTENT`；TLS 用 `HttpChunkedInput(new ChunkedFile(raf, 0, len, 8192))`，按可写状态拉取，只占几块 8 KB。
