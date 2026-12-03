---
level: 进阶
tags: [ChannelHandler, 生命周期, handlerAdded, ChannelAttr]
summary: ChannelHandler 生命周期与上下文：handlerAdded/Removed、Channel 属性与连接级状态的安全存放方式。
---

# ChannelHandler 生命周期与上下文

> [!ABSTRACT] 一句话版本
> - Handler 的生命周期是：构造 → handlerAdded → channelRegistered → channelActive → 事件处理 → channelInactive → channelUnregistered → handlerRemoved。
> - 有状态 Handler 不能加 `@Sharable`；连接级状态应放 `Channel.attr()` 或实例字段。
> - 动态增删 Handler 必须发生在 Channel 的 EventLoop 线程。

## 一、生命周期的典型坑

`handlerAdded()` 在 Handler 加入 Pipeline 时触发，此时 Channel 可能还没活跃。不要在里面假设连接已建立。

`channelActive()` 才是连接可用点；`channelInactive()` 中应清理等待表、连接计数与业务资源。

<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 1：Handler 生命周期，资源清理点往往比初始化点更容易出错">
<text class="ts" x="380" y="24" text-anchor="middle">生命周期决定状态该放哪里</text>
<rect class="b1" x="25" y="72" width="125" height="44" rx="9"/>
<rect class="b2" x="170" y="72" width="125" height="44" rx="9"/>
<rect class="b3" x="315" y="72" width="125" height="44" rx="9"/>
<rect class="b5" x="460" y="72" width="125" height="44" rx="9"/>
<rect class="b1" x="605" y="72" width="130" height="44" rx="9"/>
<line class="l" x1="150" y1="94" x2="170" y2="94" marker-end="url(#arr)"/>
<line class="l" x1="295" y1="94" x2="315" y2="94" marker-end="url(#arr)"/>
<line class="l" x1="440" y1="94" x2="460" y2="94" marker-end="url(#arr)"/>
<line class="l" x1="585" y1="94" x2="605" y2="94" marker-end="url(#arr)"/>
<text class="ts" x="87" y="85" text-anchor="middle" dominant-baseline="middle">构造</text>
<text class="ts" x="87" y="104" text-anchor="middle" dominant-baseline="middle">new Handler</text>
<text class="ts" x="232" y="85" text-anchor="middle" dominant-baseline="middle">handlerAdded</text>
<text class="ts" x="232" y="104" text-anchor="middle" dominant-baseline="middle">加入 Pipeline</text>
<text class="ts" x="377" y="85" text-anchor="middle" dominant-baseline="middle">channelActive</text>
<text class="ts" x="377" y="104" text-anchor="middle" dominant-baseline="middle">连接可用</text>
<text class="ts" x="522" y="85" text-anchor="middle" dominant-baseline="middle">事件处理</text>
<text class="ts" x="522" y="104" text-anchor="middle" dominant-baseline="middle">read/write</text>
<text class="ts" x="670" y="85" text-anchor="middle" dominant-baseline="middle">inactive/removed</text>
<text class="ts" x="670" y="104" text-anchor="middle" dominant-baseline="middle">清理资源</text>
<rect class="bg" x="20" y="178" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="190" text-anchor="middle" dominant-baseline="middle">连接级状态放 Channel.attr · 清理放在 inactive/removed</text>
</svg>
<figcaption>图 1：Handler 生命周期，资源清理点往往比初始化点更容易出错</figcaption>
</figure>

## 二、状态放哪里

| 状态 | 放哪里 |
| --- | --- |
| 连接级（用户 ID、序列号） | `Channel.attr(AttributeKey)` |
| Handler 内部计数器 | 非共享 Handler 的实例字段 |
| 跨连接全局状态 | 线程安全容器 / 外部存储 |

`AttributeKey` 应定义为 static final，避免每次连接创建新 key。

## 三、动态增删 Handler

```java
ctx.pipeline().addBefore("codec", "auth", new AuthHandler());
```

Netty 会自动把非 EventLoop 线程的调用包装成任务。但如果紧接着依赖新 Handler 已生效，就会踩到异步时序——应把后续逻辑放进 `handlerAdded()` 或 `channelActive()`。

## 四、编码器与 Sharable

很多编码器（如 `StringEncoder`）无状态，可共享；但一旦内部缓存了连接级状态（如压缩上下文、序号），就必须改成非共享。

判断方法：两个 Channel 同时使用这个 Handler，字段会不会互相影响？会就不能共享。

## 例子：连接维度的用户标识

```java
private static final AttributeKey<Long> USER_ID =
        AttributeKey.valueOf("userId");

ctx.channel().attr(USER_ID).set(userId);

@Override
public void channelInactive(ChannelHandlerContext ctx) {
    waiting.remove(ctx.channel().attr(USER_ID).get());
}
```

## 深化：init 与 active 的区别

- `handlerAdded()` 只说明加入 pipeline，`channelActive()` 才说明连接就绪。
- 重连场景下同一个 Handler 可能经历多次 active/inactive，状态必须能重置。
- 在 `handlerRemoved()` 中释放 Handler 自己持有的资源，但不要 release 不属于它的 ByteBuf。

> [!TIP] 把状态键定义成常量
> 每次 `AttributeKey.valueOf("uid")` 新建 key 会造成状态丢失，务必 static final。

## 进阶：Handler 状态与内存泄漏

连接关闭后，Handler 实例可能被 Pipeline 移除，但如果它仍被外部集合引用（例如 `Map<Channel, Handler>`），就不会被回收。

Netty 推荐把状态挂在 Channel 上，正是因为 Channel 关闭时其 attr 会随对象一起释放。若必须维护外部映射，要在 `channelInactive()` 中显式 remove，且用 `Channel` 而非业务 ID 作为 key 的一部分，避免 ID 复用导致状态串台。

## 常见坑

1. 在 handlerAdded 里发起需要连接可用性的操作
2. 有状态 Handler 加 @Sharable
3. AttributeKey 每次连接新建
4. channelInactive 不清等待表
5. 动态 addLast 后立刻假设已生效

## 自测题

> [!QUESTION] Handler 生命周期中连接可用是在哪个回调？
> channelActive；handlerAdded 只表示 Handler 已加入 Pipeline。

> [!QUESTION] 连接级状态应该放在哪里？
> Channel.attr(AttributeKey)，key 定义为 static final；或放在非共享 Handler 的实例字段。

> [!QUESTION] 有状态 Handler 能加 @Sharable 吗？
> 不能。多个 Channel 共享时会互相污染状态。

> [!QUESTION] 动态增删 Handler 有什么时序坑？
> 非 EventLoop 线程调用会被包装成任务；紧接着依赖新 Handler 生效会踩到异步时序，应把逻辑放到生命周期回调里。
