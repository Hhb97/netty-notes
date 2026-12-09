---
level: 进阶
tags: [TLS, SslHandler, SNI, 主机名校验, 会话恢复, 握手超时]
summary: SslHandler 为什么必须在最前、握手完成前写数据会怎样、链校验为什么挡不住中间人，以及会话恢复在多实例部署下为什么会静默失效。
---

# TLS、SNI 与传输安全

> [!ABSTRACT] 一句话版本
> - `SslHandler` 必须在 Pipeline **最前面**：inbound 先解密，outbound 最后加密。
> - 握手完成前写出的业务数据会被当成握手记录处理，对端通常直接断开——**要等 `handshakeFuture()`**。
> - **证书链校验 ≠ 主机名校验**。JDK 默认不校验主机名，不显式打开就挡不住中间人。
> - 握手超时必须设，否则半开的握手连接会长期占着 fd 和内存。
> - 多实例部署时，会话恢复会因为 ticket 密钥不一致而**静默退化**成完整握手。

> [!NOTE] 分工
> 本页讲 **TLS 在 Netty 里怎么接、怎么不出错**。
> TLS 让 `sendfile` 失效之后的文件传输方案见 [零拷贝与 CompositeByteBuf](#/perf/zero-copy)；握手失败后的连接处置见 [异常处理与故障定位](#/reliability/troubleshoot)。

## 一、`SslHandler` 的位置

```java
SslContext sslCtx = SslContextBuilder
        .forServer(certChainFile, keyFile)
        .build();

ch.pipeline()
  .addLast("ssl", sslCtx.newHandler(ch.alloc()))   // 必须第一个
  .addLast("frame", new LengthFieldBasedFrameDecoder(65536, 0, 4, 0, 4))
  .addLast("codec", new MyCodec())
  .addLast("biz",   new BizHandler());
```

位置不能商量，因为方向是对称的：inbound 从 head 往后走，`SslHandler` 第一个拿到密文解密；outbound 从 tail 往前走，它最后一个拿到明文加密。**放错位置的表现是对端收到一堆无法解析的字节**，而不是报一个清晰的错。

<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 1：TLS 在 Pipeline 最前，握手成功前业务数据不应进入">
<text class="ts" x="380" y="24" text-anchor="middle">TLS 是连接级状态，不是一条 Handler 配置</text>
<rect class="b1" x="25" y="68" width="130" height="46" rx="9"/>
<rect class="b2" x="180" y="68" width="130" height="46" rx="9"/>
<rect class="b3" x="335" y="68" width="130" height="46" rx="9"/>
<rect class="b5" x="490" y="68" width="100" height="46" rx="9"/>
<rect class="b1" x="615" y="68" width="120" height="46" rx="9"/>
<line class="l" x1="155" y1="91" x2="180" y2="91" marker-end="url(#arr)"/>
<line class="l" x1="310" y1="91" x2="335" y2="91" marker-end="url(#arr)"/>
<line class="l" x1="465" y1="91" x2="490" y2="91" marker-end="url(#arr)"/>
<line class="l" x1="590" y1="91" x2="615" y2="91" marker-end="url(#arr)"/>
<text class="ts" x="90" y="82" text-anchor="middle" dominant-baseline="middle">TCP 连接</text>
<text class="ts" x="90" y="101" text-anchor="middle" dominant-baseline="middle">密文字节</text>
<text class="ts" x="245" y="82" text-anchor="middle" dominant-baseline="middle">SslHandler</text>
<text class="ts" x="245" y="101" text-anchor="middle" dominant-baseline="middle">解密 / 加密</text>
<text class="ts" x="400" y="82" text-anchor="middle" dominant-baseline="middle">SNI 路由</text>
<text class="ts" x="400" y="101" text-anchor="middle" dominant-baseline="middle">选择证书</text>
<text class="ts" x="540" y="82" text-anchor="middle" dominant-baseline="middle">握手</text>
<text class="ts" x="540" y="101" text-anchor="middle" dominant-baseline="middle">校验证书</text>
<text class="ts" x="675" y="82" text-anchor="middle" dominant-baseline="middle">业务 Pipeline</text>
<text class="ts" x="675" y="101" text-anchor="middle" dominant-baseline="middle">明文消息</text>
<rect class="bg" x="20" y="178" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="190" text-anchor="middle" dominant-baseline="middle">握手超时 · SNI 证书 · 双向认证校验，是三项必查</text>
</svg>
<figcaption>图 1：TLS 在 Pipeline 最前，握手成功前业务数据不应进入</figcaption>
</figure>

## 二、握手完成之前不要发业务数据

```java
// 错误：connect 回调里直接发，此时 TLS 还在握手
ch.writeAndFlush(loginRequest);
```

正确做法是等握手这个**独立的 future**：

```java
SslHandler ssl = ch.pipeline().get(SslHandler.class);
ssl.handshakeFuture().addListener(f -> {
    if (f.isSuccess()) {
        ch.writeAndFlush(loginRequest);
    } else {
        log.warn("TLS handshake failed", f.cause());
        ch.close();
    }
});
```

也可以在 Handler 里监听事件，结构更清晰：

```java
@Override
public void userEventTriggered(ChannelHandlerContext ctx, Object evt) {
    if (evt instanceof SslHandshakeCompletionEvent e) {
        if (e.isSuccess()) {
            ctx.writeAndFlush(loginRequest);
        } else {
            ctx.close();
        }
    }
    ctx.fireUserEventTriggered(evt);
}
```

**握手超时必须显式设**：

```java
SslHandler ssl = sslCtx.newHandler(ch.alloc());
ssl.setHandshakeTimeout(10, TimeUnit.SECONDS);
```

不设的话，一个只建 TCP 连接、不发 ClientHello 的客户端就能让 fd 和内存一直被占着——这是成本极低的一种资源耗尽手段。

## 三、链校验不等于主机名校验

这是 TLS 配置里最危险的一个默认值。

JDK 的 `SSLEngine` 默认只做**证书链校验**：确认这张证书是由受信任的 CA 签发、没过期、没被吊销。但它**不会**检查"这张证书上的域名，是不是我想连的那个域名"。

后果很直接：攻击者只要能搞到**任意一张**受信任 CA 签发的证书（比如为自己域名申请一张免费证书），再把流量劫持过来，链校验就会通过。

```java
// 客户端：必须显式打开主机名校验
SSLEngine engine = sslCtx.newEngine(ch.alloc(), host, port);
SSLParameters params = engine.getSSLParameters();
params.setEndpointIdentificationAlgorithm("HTTPS");   // 关键这一行
engine.setSSLParameters(params);
ch.pipeline().addFirst(new SslHandler(engine));
```

两个要点：

- **`newEngine` 要传 `host` 和 `port`**。不传的话引擎不知道你想连谁，既做不了主机名校验，也发不出 SNI。
- **`setEndpointIdentificationAlgorithm("HTTPS")` 要显式设**。少了这行，上面那条就白传了。

> [!CAUTION] `InsecureTrustManagerFactory` 只配出现在本地调试
> 它跳过全部校验。一旦进了生产配置，TLS 就只剩加密、没有身份认证，和明文传输相比只是多了点 CPU 开销。把它和"是否为生产环境"的判断绑在一起，别让它有机会被配错。

服务端要做双向认证时，对称地配信任库：

```java
SslContextBuilder.forServer(certChain, key)
        .trustManager(clientCaFile)
        .clientAuth(ClientAuth.REQUIRE)      // 强制客户端出示证书
        .build();
```

## 四、服务端 SNI 多证书

一个端口要托管多个域名时，用 `SniHandler` 按客户端在 ClientHello 里带的域名选证书：

```java
DomainWildcardMappingBuilder<SslContext> mapping =
        new DomainWildcardMappingBuilder<>(defaultCtx);
mapping.add("*.example.com", wildcardCtx);
mapping.add("api.example.org", apiCtx);

ch.pipeline().addFirst(new SniHandler(mapping.build()));
```

`SniHandler` 会先窥探 ClientHello、取出 SNI、选好 `SslContext`，然后把自己替换成对应的 `SslHandler`。

**选错证书的表现是握手失败，不是 HTTP 错误**——客户端收不到任何应用层响应，日志里只有一行 handshake 异常。所以排查 "某个域名访问不了" 时，先确认 SNI 和证书的对应关系，不要从应用日志找起。

## 五、握手的延迟成本

<figure class="fig">
<svg viewBox="0 0 760 250" class="dg" role="img" aria-label="图 2：TCP 与各种 TLS 握手方式的 RTT 开销对比">
<text class="th" x="380" y="36" text-anchor="middle">建连总延迟 = TCP + TLS</text>
<text class="ts" x="40" y="76">TCP 三次握手</text>
<rect class="b1" x="210" y="62" width="120" height="28" rx="7"/>
<text class="ts" x="270" y="76" text-anchor="middle" dominant-baseline="middle">1 RTT</text>
<text class="ts" x="40" y="114">TLS 1.2 完整握手</text>
<rect class="b4" x="210" y="100" width="240" height="28" rx="7"/>
<text class="ts" x="330" y="114" text-anchor="middle" dominant-baseline="middle">2 RTT</text>
<text class="ts" x="40" y="152">TLS 1.3 完整握手</text>
<rect class="b3" x="210" y="138" width="120" height="28" rx="7"/>
<text class="ts" x="270" y="152" text-anchor="middle" dominant-baseline="middle">1 RTT</text>
<text class="ts" x="40" y="190">TLS 1.3 会话恢复</text>
<rect class="b2" x="210" y="176" width="40" height="28" rx="7"/>
<text class="ts" x="260" y="190">0 RTT · 有重放风险</text>
<rect class="bg" x="40" y="212" width="680" height="30" rx="9"/>
<text class="ts" x="380" y="228" text-anchor="middle" dominant-baseline="middle">短连接场景握手可能比业务本身还贵，优先提升连接复用率</text>
</svg>
<figcaption>图 2：跨地域 RTT 50 ms 时，TLS 1.2 建连光握手就要 150 ms</figcaption>
</figure>

算一笔账：跨地域 RTT 50 ms，TCP 1 RTT + TLS 1.2 的 2 RTT = **150 ms**，而业务请求本身可能只要 5 ms。这种情况下谈优化序列化毫无意义，该做的是**把连接复用起来**。

优先级很明确：

1. **连接复用**（长连接 / 连接池）——收益最大，见 [连接池与复用](#/transport/pool)；
2. **升到 TLS 1.3**——少一个 RTT；
3. **会话恢复**——复用之前的会话上下文；
4. **换 native SSL 提供方**（`SslProvider.OPENSSL`，需要 `netty-tcnative`）——降低加解密本身的 CPU 开销。

0-RTT 早期数据要谨慎：它**天然可被重放**，只适合幂等的请求。把一个下单请求放进 0-RTT early data 是会出事的。

## 例子：一个配置正确的客户端

```java
SslContext sslCtx = SslContextBuilder.forClient()
        .trustManager(InsecureTrustManagerFactory.INSTANCE)   // ← 只在本地调试
        .build();

// 生产配置应该是：
SslContext prodCtx = SslContextBuilder.forClient()
        .trustManager(caFile)        // 或省略，用 JDK 默认信任库
        .protocols("TLSv1.3", "TLSv1.2")
        .build();

Bootstrap b = new Bootstrap().handler(new ChannelInitializer<SocketChannel>() {
    @Override protected void initChannel(SocketChannel ch) {
        SSLEngine engine = prodCtx.newEngine(ch.alloc(), host, port);   // 传 host/port
        SSLParameters p = engine.getSSLParameters();
        p.setEndpointIdentificationAlgorithm("HTTPS");                  // 开主机名校验
        engine.setSSLParameters(p);

        SslHandler ssl = new SslHandler(engine);
        ssl.setHandshakeTimeout(10, TimeUnit.SECONDS);                  // 握手超时

        ch.pipeline().addLast(ssl).addLast(new MyCodec()).addLast(new BizHandler());
    }
});
```

四处关键点对应四类故障：不传 `host/port` → SNI 发不出且无法校验主机名；不设 `EndpointIdentificationAlgorithm` → 中间人可绕过；不设握手超时 → fd 被占满；用 `InsecureTrustManagerFactory` → TLS 形同虚设。

## 深化：会话恢复在多实例下为什么会静默失效

会话恢复的原理是：服务端把会话状态加密成一张 **session ticket** 发给客户端，客户端下次带着它来，服务端解密后直接复用，省掉完整握手。

关键在于**加密这张 ticket 的密钥是每个实例自己生成的**。于是在多实例部署下：

```text
客户端 → 负载均衡 → 实例 A   首次握手，拿到用 A 的密钥加密的 ticket
客户端 → 负载均衡 → 实例 B   带着 ticket 来，B 解不开 → 退回完整握手
```

**失败是静默的**——TLS 协议规定解不开 ticket 就走完整握手，不会报错。所以你看到的现象是：功能完全正常，但会话恢复率莫名其妙地低，延迟比预期高。实例越多，命中率越低；N 个实例随机负载时，恢复率大约只有 `1/N`。

三种处理方式：

1. **在多个实例间共享 ticket 密钥**，并定期轮换。这是最彻底的做法，但需要一套密钥分发机制。
2. **让 TLS 在负载均衡层终止**，后端走明文或内部证书。多数网关架构本来就这么做。
3. **接受它**——如果是长连接服务，握手成本本来就被摊薄了，不值得为此引入密钥分发的复杂度。

无论选哪种，**都要先把握手耗时和会话恢复率做成指标**。这件事最麻烦的地方就是它不报错，没有指标就永远不知道自己在付这笔钱。

> [!TIP] 区分 TLS 认证和业务认证
> TLS 回答"对面这台服务器是不是 example.com"，业务认证回答"这个用户是不是张三"。两者的失败处理完全不同：前者该直接断连接，后者该返回一个业务错误码。把它们混在一个异常分支里处理，排查时会非常痛苦。

## 常见坑

1. **`SslHandler` 不在最前**
   现象：对端收到无法解析的字节，或握手直接失败。
   原因：inbound 要先解密、outbound 要最后加密。
   修复：放在 Pipeline 第一个。

2. **握手完成前就发业务数据**
   现象：服务端收到不可解的字节，或连接被直接关闭。
   原因：此时连接还在握手阶段。
   修复：等 `handshakeFuture()` 或监听 `SslHandshakeCompletionEvent`。

3. **只做链校验，没开主机名校验**
   现象：平时一切正常，直到被中间人劫持。
   原因：JDK 默认不校验主机名。
   修复：`setEndpointIdentificationAlgorithm("HTTPS")`，并给 `newEngine` 传 host/port。

4. **不设握手超时**
   现象：fd 缓慢耗尽，连接数远超活跃业务量。
   原因：半开的握手连接不会自己结束。
   修复：`setHandshakeTimeout`，通常 10 秒足够。

5. **生产用 `InsecureTrustManagerFactory`**
   现象：没有现象——直到出事。
   原因：为了"先跑通"加上去，之后没人记得删。
   修复：和环境判断绑定，禁止出现在生产配置。

6. **多实例下会话恢复率很低**
   现象：握手耗时高于预期，但没有任何报错。
   原因：各实例的 ticket 密钥不同，解不开就静默退回完整握手。
   修复：共享密钥、在 LB 层终止 TLS，或接受现状——前提是先有指标。

## 自测题

> [!QUESTION] `SslHandler` 为什么必须放在 Pipeline 最前？放错会怎样？
> inbound 要第一个解密、outbound 要最后一个加密。放错的表现是对端收到无法解析的字节或握手失败，而不是一个清晰的错误。

> [!QUESTION] 为什么握手完成前不能发业务数据？怎么知道握手完成了？
> 此时连接还在 TLS 握手阶段，业务字节会被当成握手记录处理，对端通常直接断开。用 `handshakeFuture()` 加监听，或在 Handler 里接 `SslHandshakeCompletionEvent`。

> [!QUESTION] 证书链校验和主机名校验有什么区别？只做前者有什么风险？
> 链校验确认证书由受信任 CA 签发且未过期；主机名校验确认证书上的域名就是你要连的域名。只做链校验时，攻击者用任意一张受信任 CA 签发的证书就能通过，中间人可以成立。

> [!QUESTION] 客户端要做哪两件事才能真正打开主机名校验？
> 给 `newEngine(alloc, host, port)` 传 host 和 port，并显式设置 `SSLParameters.setEndpointIdentificationAlgorithm("HTTPS")`。少任何一步都不生效。

> [!QUESTION] 多实例部署下会话恢复为什么会失效？失败时有报错吗？
> session ticket 由各实例用自己的密钥加密，换一个实例就解不开。协议规定解不开就退回完整握手，**没有任何报错**，只表现为恢复率低、延迟偏高。

> [!QUESTION] 降低 TLS 建连延迟的优先级顺序是什么？
> 先提升连接复用率（收益最大），再升 TLS 1.3 少一个 RTT，然后是会话恢复，最后才是换 native SSL 提供方降低加解密 CPU 开销。
