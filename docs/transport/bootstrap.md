---
level: 进阶
tags: [Bootstrap, ServerBootstrap, ChannelOption, 连接建立]
summary: Bootstrap 与 ServerBootstrap：选项继承规则、连接超时、localAddress 绑定与异步 connect 的正确写法。
---

# Bootstrap 与连接建立

> [!ABSTRACT] 一句话版本
> - 服务端用 ServerBootstrap，客户端用 Bootstrap；两者的 ChannelOption 作用层级不同。
> - 子连接继承父 Channel 的部分选项，但 `SO_KEEPALIVE`、`TCP_NODELAY` 等应显式设在 childOption。
> - connect 是异步的：返回 ChannelFuture，成功只表示 TCP 三次握手完成。

## 一、选项的层级

```java
ServerBootstrap b = new ServerBootstrap();
b.option(ChannelOption.SO_BACKLOG, 1024)             // 父 Channel：accept 队列
 .childOption(ChannelOption.TCP_NODELAY, true)       // 子连接：禁用 Nagle
 .childOption(ChannelOption.SO_KEEPALIVE, true);
```

把 `TCP_NODELAY` 设在 `option()` 上不会对已建立连接生效，这是最常见配置错误。

<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 1：客户端连接链路，选项与初始化各有作用时机">
<text class="ts" x="380" y="24" text-anchor="middle">connect 成功 ≠ 业务可用</text>
<rect class="b1" x="25" y="68" width="140" height="46" rx="9"/>
<rect class="b2" x="195" y="68" width="140" height="46" rx="9"/>
<rect class="b3" x="365" y="68" width="140" height="46" rx="9"/>
<rect class="b5" x="535" y="68" width="100" height="46" rx="9"/>
<rect class="b1" x="660" y="68" width="75" height="46" rx="9"/>
<line class="l" x1="165" y1="91" x2="195" y2="91" marker-end="url(#arr)"/>
<line class="l" x1="335" y1="91" x2="365" y2="91" marker-end="url(#arr)"/>
<line class="l" x1="505" y1="91" x2="535" y2="91" marker-end="url(#arr)"/>
<line class="l" x1="635" y1="91" x2="660" y2="91" marker-end="url(#arr)"/>
<text class="ts" x="95" y="82" text-anchor="middle" dominant-baseline="middle">Bootstrap</text>
<text class="ts" x="95" y="101" text-anchor="middle" dominant-baseline="middle">客户端配置</text>
<text class="ts" x="265" y="82" text-anchor="middle" dominant-baseline="middle">connect()</text>
<text class="ts" x="265" y="101" text-anchor="middle" dominant-baseline="middle">异步握手</text>
<text class="ts" x="435" y="82" text-anchor="middle" dominant-baseline="middle">ChannelFuture</text>
<text class="ts" x="435" y="101" text-anchor="middle" dominant-baseline="middle">成功/失败</text>
<text class="ts" x="585" y="82" text-anchor="middle" dominant-baseline="middle">ChannelInitializer</text>
<text class="ts" x="585" y="101" text-anchor="middle" dominant-baseline="middle">装配 Pipeline</text>
<text class="ts" x="697" y="82" text-anchor="middle" dominant-baseline="middle">Handler</text>
<text class="ts" x="697" y="101" text-anchor="middle" dominant-baseline="middle">业务处理</text>
<rect class="bg" x="20" y="178" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="190" text-anchor="middle" dominant-baseline="middle">childOption 才是子连接选项 · 超时显式设置 · local port 是资源</text>
</svg>
<figcaption>图 1：客户端连接链路，选项与初始化各有作用时机</figcaption>
</figure>

## 二、客户端连接

```java
Bootstrap b = new Bootstrap();
b.group(worker).channel(NioSocketChannel.class)
 .handler(init);
ChannelFuture f = b.connect(host, port);
f.addListener(listener -> {
    if (listener.isSuccess()) { /* 连接建立 */ }
});
```

连接超时要用 `ChannelOption.CONNECT_TIMEOUT_MILLIS`，而不是在业务层 sleep 等待。

## 三、绑定本地地址

高并发客户端可能需要绑定 localAddress 池，避免端口耗尽：

- 连接数受四元组限制，单机主动连接数有上限；
- 使用 `b.bind(localAddr)` 指定本地地址；
- 监控 `TIME_WAIT` 数量与 ephemeral port 范围。

## 四、初始化顺序

`handler()` 与 `childHandler()` 的区别：前者作用于 Bootstrap 自身的 Channel，后者作用于 Server 接受的子连接。

> [!NOTE] ChannelInitializer 只执行一次
> 它在 Channel 注册完成后被调用一次，适合装配 Pipeline；不要在这里放连接级状态。

## 例子：连接超时与认证超时分开

```java
b.option(ChannelOption.CONNECT_TIMEOUT_MILLIS, 3000);

ChannelFuture f = b.connect(host, port);
f.addListener(future -> {
    if (future.isSuccess()) {
        Channel ch = future.channel();
        ch.pipeline().addLast(new AuthTimeoutHandler(5000)); // 应用层认证超时
    }
});
```

连接超时管 TCP 握手，认证超时管第一帧业务响应，两者不能互相替代。

## 深化：端口与文件描述符

- 单机百万连接前，先检查 `ulimit -n`、ephemeral port 范围与 TIME_WAIT 回收策略。
- 服务端监听端口只有一个，但每个远端地址不同，四元组仍唯一。
- 客户端大量短连接会快速消耗本地端口，长连接池通常更稳。

> [!TIP] 把配置集中起来
> 把 option/childOption 集中到一个配置类，并在日志中打印最终值，避免线上「不知道配了什么」。

## 进阶：连接预 warmth 与失败退避

高并发客户端启动时一次性建立大量连接，容易把服务端打垮。工程做法：

- 连接预热分批进行，按服务容量限制并发 connect；
- 失败重连用指数退避 + 抖动，避免惊群；
- 对目标 IP 做健康度统计，连续失败时临时摘除。

这些逻辑不应写在 ChannelHandler 里，而应由独立的连接管理器负责。

## 常见坑

1. 把 TCP_NODELAY 设在 option 而不是 childOption
2. connect 后 sleep 等待连接完成
3. 忽略 CONNECT_TIMEOUT_MILLIS
4. ChannelInitializer 里放连接状态
5. 不监控 ephemeral port 使用

## 自测题

> [!QUESTION] option 与 childOption 的区别是什么？
> option 作用于服务端监听 Channel 或客户端 Channel；childOption 作用于 Server 接受的子连接。TCP_NODELAY 应设在 childOption。

> [!QUESTION] connect 成功意味着什么？
> TCP 三次握手完成；业务层的认证与协议握手仍需在后续消息中完成。

> [!QUESTION] 客户端连接数受什么限制？
> 本地 ephemeral port 范围、文件描述符上限以及四元组唯一性。

> [!QUESTION] ChannelInitializer 适合做什么？
> 在 Channel 注册后一次性装配 Pipeline；不适合放连接级状态。
