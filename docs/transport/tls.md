---
level: 进阶
tags: [TLS, SNI, SSLHandler, 证书, 安全]
summary: Netty TLS：SslHandler 的握手时机、SNI 多证书路由、证书校验与握手超时，以及如何避免把 TLS 当成纯配置问题。
---

# TLS、SNI 与传输安全

> [!ABSTRACT] 一句话版本
> - `SslHandler` 必须放在 Pipeline 最前：读时先解密，写时最后加密。
> - 握手未完成前不要发送业务数据；用 `handshakeFuture()` 等待 handshake 完成。
> - SNI 用于在同一个端口上按域名选择证书，错误配置会导致证书不匹配。

## 一、SslHandler 的位置

```java
SSLEngine engine = sslCtx.newEngine(ch.alloc());
engine.setUseClientMode(false);
ch.pipeline().addFirst("ssl", new SslHandler(engine));
```

inbound 从 head 开始，SslHandler 先解密；outbound 到 head 前最后加密，因此必须在最前。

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

## 二、握手与超时

```java
SslHandler ssl = pipeline.get(SslHandler.class);
ssl.handshakeFuture().addListener(f -> {
    if (!f.isSuccess()) ctx.close();
});
ssl.setHandshakeTimeout(10, TimeUnit.SECONDS);
```

握手超时不设时，异常连接会长期占用 fd 与内存。

## 三、SNI 多证书

服务端通过 `SSLEngine.setSSLParameters()` 设置 `SNIHostName` 匹配规则，或使用 `SniHandler` 按域名动态选择 `SslContext`。

一个端口托管多域名时，证书链必须覆盖所有 SNI；客户端校验失败通常表现为 handshake 失败而不是 HTTP 错误。

## 四、证书校验

客户端必须校验服务端证书链与主机名；服务端如需双向认证，要配置信任库并校验客户端证书。

> [!CAUTION] 不要为了「先跑通」关闭校验
> `InsecureTrustManagerFactory` 只适合本地调试。上线前恢复校验，否则等于没有 TLS。

## 例子：握手完成前的写操作

```java
ctx.writeAndFlush(businessMsg);          // 可能在握手完成前发出
sslHandler.handshakeFuture().addListener(f -> {
    if (f.isSuccess()) ctx.writeAndFlush(businessMsg); // 正确时机
});
```

客户端常见症状是服务端收到不可解的业务字节或连接直接关闭。

## 深化：TLS 握手也是延迟

- 完整握手需要多个 RTT；长连接复用能摊薄成本，短连接场景要考虑会话恢复。
- 握手失败日志要区分：证书不匹配、协议版本不支持、密码套件不一致。
- TLS 记录层会改变包大小，压测时要按真实协议测。

> [!TIP] 别把 TLS 与业务认证混在一起
> TLS 证明「对方是谁」，业务认证证明「这个用户是谁」，两者的失败处理不同。

## 进阶：会话恢复与性能

TLS 1.3 减少了握手 RTT，会话票据（session ticket）能进一步复用上下文。工程上：

- 确认 JDK 与 Netty 版本支持的 TLS 版本；
- 多实例部署时共享或统一 session ticket 密钥，否则跨实例恢复失败；
- 监控握手耗时 P99，而不只是 QPS。

若握手成为瓶颈，先看连接复用率，再考虑 TLS 硬件加速。

## 常见坑

1. SslHandler 放在业务 Handler 之后
2. 握手未完成就发业务消息
3. 不设握手超时
4. 生产环境使用 InsecureTrustManager
5. 多域名用错 SNI 证书

## 自测题

> [!QUESTION] SslHandler 为什么要放在 Pipeline 最前？
> inbound 先解密、outbound 最后加密，符合 TLS 作为传输层的位置。

> [!QUESTION] 为什么要设置握手超时？
> 避免异常连接长期占用 fd 与内存；握手失败应及时关闭连接并记录原因。

> [!QUESTION] SNI 的作用是什么？
> 在同一监听端口上根据客户端提供的域名选择对应证书，支持多域名复用。

> [!QUESTION] 为什么不能用 InsecureTrustManagerFactory 上线？
> 它跳过证书链与主机名校验，等于放弃身份认证，容易遭受中间人攻击。
