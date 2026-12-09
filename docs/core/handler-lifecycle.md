---
level: 进阶
tags: [ChannelHandler, 生命周期, handlerAdded, handlerRemoved, AttributeKey, 状态管理]
summary: 回调的完整顺序与各自能做什么、连接级状态该放 attr 还是实例字段、AttributeKey 的真实语义，以及为什么清理要写在 handlerRemoved 而不是 channelInactive。
---

# ChannelHandler 生命周期与上下文

> [!ABSTRACT] 一句话版本
> - 顺序是：构造 → `handlerAdded` → `channelRegistered` → `channelActive` → 事件处理 → `channelInactive` → `channelUnregistered` → `handlerRemoved`。
> - `handlerAdded` 只说明加进了 Pipeline，**连接未必可用**；`channelActive` 才是能发数据的时点。
> - `AttributeKey.valueOf()` 走常量池，同名返回**同一个** key——风险不是重复创建，而是**不同模块撞名**。
> - 清理代码放 `handlerRemoved` 比放 `channelInactive` 可靠：前者一定会执行，后者在连接从未建立时根本不触发。
> - 跨连接共享的状态必须手动清，而这恰恰是最容易漏的一类。

> [!NOTE] 分工
> 本页讲**单个 Handler 的生命周期与状态存放**。
> 事件在链上怎么传播、`@Sharable` 重复添加为什么会抛异常，见 [Pipeline 与责任链](#/core/pipeline)；Handler 里持有 `ByteBuf` 的释放责任见 [ByteBuf 深入](#/core/bytebuf)。

## 一、完整的回调顺序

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

每个回调能做什么、不能做什么：

| 回调 | 此时的状态 | 适合做 | 不要做 |
| --- | --- | --- | --- |
| `handlerAdded` | 已在 Pipeline 上，Channel 可能还没注册 | 初始化内部字段、申请资源 | 发数据、假设连接可用 |
| `channelRegistered` | 已绑定 EventLoop | 做需要 `ctx.executor()` 的准备 | 发数据 |
| `channelActive` | **连接已就绪** | 发握手帧、启动心跳、注册到连接表 | 阻塞操作 |
| `channelRead` | 有数据到达 | 处理业务 | 假设一次读对应一条消息 |
| `channelInactive` | 连接已断 | 清理连接表、取消定时任务 | 再往这个 Channel 写 |
| `handlerRemoved` | **必定执行** | 释放 Handler 自己持有的资源 | 释放不属于它的 `ByteBuf` |

> [!WARNING] `channelActive` 不保证被调用
> 连接建立失败、TLS 握手没过、或者 Handler 在 active 之前就被移除，`channelActive` 一次都不会触发。但只要 `handlerAdded` 执行过，`handlerRemoved` 就**一定**会执行。这条不对称决定了清理代码该写在哪。

## 二、状态放哪里

<figure class="fig">
<svg viewBox="0 0 760 250" class="dg" role="img" aria-label="图 2：三类状态各自的存放位置与回收方式">
<rect class="b2" x="30" y="60" width="220" height="120" rx="10"/>
<text class="th" x="140" y="84" text-anchor="middle">连接级</text>
<text class="ts" x="140" y="112" text-anchor="middle">用户 ID、序列号</text>
<text class="tm" x="140" y="140" text-anchor="middle">Channel.attr()</text>
<text class="ts" x="140" y="166" text-anchor="middle">随 Channel 回收</text>
<rect class="b3" x="270" y="60" width="220" height="120" rx="10"/>
<text class="th" x="380" y="84" text-anchor="middle">Handler 级</text>
<text class="ts" x="380" y="112" text-anchor="middle">解码中间状态</text>
<text class="tm" x="380" y="140" text-anchor="middle">实例字段</text>
<text class="ts" x="380" y="166" text-anchor="middle">随 Handler 回收</text>
<rect class="b4" x="510" y="60" width="220" height="120" rx="10"/>
<text class="th" x="620" y="84" text-anchor="middle">全局</text>
<text class="ts" x="620" y="112" text-anchor="middle">连接表、指标</text>
<text class="tm" x="620" y="140" text-anchor="middle">并发容器</text>
<text class="ts" x="620" y="166" text-anchor="middle">必须手动清理</text>
<rect class="bg" x="30" y="196" width="700" height="36" rx="9"/>
<text class="ts" x="380" y="214" text-anchor="middle" dominant-baseline="middle">只有第三类要你自己清，而它恰恰是最容易漏的那一类</text>
</svg>
<figcaption>图 2：前两类随对象一起回收，全局状态必须在生命周期回调里显式摘除</figcaption>
</figure>

前两类基本不会出事：Channel 关闭后它的 attr 随对象一起被 GC；非共享的 Handler 实例也跟着 Pipeline 一起走。**出事的全是第三类**——你自己维护的 `Map<Long, Channel>` 连接表、在线人数计数器、按用户聚合的缓存，这些不会自动变小。

## 三、`AttributeKey` 的真实语义

```java
private static final AttributeKey<Long> USER_ID = AttributeKey.valueOf("userId");

ctx.channel().attr(USER_ID).set(userId);
Long uid = ctx.channel().attr(USER_ID).get();
```

有一点要说清楚：**`AttributeKey.valueOf(name)` 走的是常量池，同名字符串返回的是同一个 key**。所以反复调用 `AttributeKey.valueOf("userId")` 不会创建新 key，也不会丢状态——它和 `static final` 拿到的是同一个对象。

写成 `static final` 的真正理由是另外两条：

- **避免每次调用都去查常量池**，虽然开销很小，但在热路径上没必要；
- **让名字集中可见**。因为同名就是同一个 key，两个互不相干的模块各自 `valueOf("userId")`，会**悄悄共享同一个槽位并互相覆盖**。这类 bug 没有任何报错，只表现为状态莫名其妙被改掉。

```java
// 推荐：带上模块前缀，把撞名的可能性降到最低
AttributeKey.valueOf("auth.userId");
AttributeKey.valueOf("ratelimit.userId");
```

需要强制独占某个名字时用 `AttributeKey.newInstance(name)`——名字已存在它会直接抛 `IllegalArgumentException`，把撞名从线上问题变成启动期问题。

## 四、动态增删 Handler 的两个时序坑

```java
ctx.pipeline().addBefore("codec", "auth", new AuthHandler());
```

**坑一：不在 EventLoop 线程上调用时，操作会被包装成任务投递。** 方法返回不代表已经生效，紧接着依赖新 Handler 的逻辑会踩空。要在新 Handler 生效后做事，就把那段逻辑写进它自己的 `handlerAdded()`。

**坑二：新加入的 Handler 收不到此前已发生的事件。** 事件是即时传播的，不会重放。握手完成后才挂上去的业务 Handler，永远收不到这条连接的 `channelActive`。需要补偿就自己检查：

```java
@Override
public void handlerAdded(ChannelHandlerContext ctx) {
    if (ctx.channel().isActive()) {
        onConnected(ctx);        // 补一次，因为 channelActive 已经过去了
    }
}
```

`ChannelInitializer` 就是按这个模式工作的：它自己是 `@Sharable` 的，在 `initChannel` 执行完之后把自己从 Pipeline 里移除，所以你能放心地把同一个实例交给所有连接。

## 例子：连接表的完整进出

一个在线连接表，要同时处理"正常断开"和"从没连上"两条路径：

```java
public class SessionHandler extends ChannelInboundHandlerAdapter {

    private static final AttributeKey<Long> USER_ID =
            AttributeKey.valueOf("session.userId");

    private final Map<Long, Channel> online;   // 全局连接表
    private Long registered;                   // 本 Handler 登记过的 id

    @Override
    public void channelActive(ChannelHandlerContext ctx) {
        long uid = resolveUser(ctx);
        ctx.channel().attr(USER_ID).set(uid);
        online.put(uid, ctx.channel());
        registered = uid;                      // 记下来，便于清理
        ctx.fireChannelActive();
    }

    @Override
    public void handlerRemoved(ChannelHandlerContext ctx) {
        if (registered != null) {
            online.remove(registered, ctx.channel());   // 双参数，值匹配才删
            registered = null;
        }
    }
}
```

三个细节：

1. **清理写在 `handlerRemoved` 而不是 `channelInactive`**。TLS 握手失败这类场景下 `channelActive` 和 `channelInactive` 都不会触发，但 `handlerRemoved` 一定会；用一个 `registered` 字段记录"我到底登记过没有"，就能安全地只清自己登记的那条。
2. **`online.remove(key, value)` 用双参数版本**。同一用户换设备重连时，新连接可能已经把表里的 value 替换掉了，单参数 remove 会把新连接误删——表现为用户刚登录就收不到推送。
3. **key 带了 `session.` 前缀**，避免和别的模块撞名。

## 深化：清理点为什么比初始化点更容易写错

初始化只有一条路径——连上了就初始化。清理有**三条**：

- **正常关闭**：`channelInactive` → `channelUnregistered` → `handlerRemoved`，全套都走；
- **连接从未建立**（TLS 握手失败、连接超时）：`channelActive` 从未触发，所以 `channelInactive` 也不会触发，但 `handlerRemoved` 会；
- **Handler 被动态移除**（协议升级后换掉旧编解码器）：连接还活着，`channelInactive` 遥遥无期，只有 `handlerRemoved` 立刻触发。

把清理写在 `channelInactive` 里，后两条路径全漏。表现就是经典的"连接早断了但在线数不降"，或者压测几轮之后内存阶梯式上涨。

可执行的规则：

- **凡是"我往外部结构里加了一条"，配对的删除就写在 `handlerRemoved`**；
- `channelInactive` 只做**需要连接语义**的事，比如通知对端下线、触发重连；
- 删除时用值匹配的 `remove(key, value)`，别用单参数版本；
- 用一个实例字段记录「本 Handler 实际登记了什么」，不要在清理时重新推导——那时候 attr 可能已经被别人改了。

> [!TIP] 用连接数对账
> 定期打一条日志，对比 `online.size()` 和真实的活跃连接数（比如 `ChannelGroup` 的大小或 `ss -s` 的结果）。两个数开始分叉的那一刻，就是清理路径漏了某一条。

## 常见坑

1. **在 `handlerAdded` 里发数据**
   现象：偶发写失败，或者数据根本没发出去。
   原因：此时 Channel 可能还没注册、还没 active。
   修复：挪到 `channelActive`。

2. **清理写在 `channelInactive`**
   现象：连接早断了但在线数不降，内存阶梯式上涨。
   原因：握手失败和 Handler 被动态移除这两条路径不触发 `channelInactive`。
   修复：改写到 `handlerRemoved`，并用字段记录自己登记过什么。

3. **`AttributeKey` 撞名**
   现象：某个字段的值莫名其妙被改成别的模块的数据，无报错。
   原因：同名 `valueOf` 返回同一个 key，两个模块共用了一个槽位。
   修复：key 名带模块前缀，或用 `newInstance` 强制独占。

4. **`online.remove(key)` 用了单参数版本**
   现象：用户换设备重连后立刻收不到推送。
   原因：旧连接的清理把新连接从表里删掉了。
   修复：用 `remove(key, value)`，值匹配才删。

5. **动态 `addBefore` 后立刻假设已生效**
   现象：偶发的"新 Handler 没起作用"。
   原因：非 EventLoop 线程调用会被包装成任务，方法返回时还没执行。
   修复：把后续逻辑写进新 Handler 的 `handlerAdded`。

6. **以为动态加入的 Handler 会收到 `channelActive`**
   现象：握手后挂上去的业务 Handler 从不初始化。
   原因：事件即时传播，不重放。
   修复：在 `handlerAdded` 里检查 `ctx.channel().isActive()` 补一次。

## 自测题

> [!QUESTION] `handlerAdded` 和 `channelActive` 的区别是什么？
> `handlerAdded` 只说明 Handler 已加入 Pipeline，此时 Channel 可能还没注册、还没就绪；`channelActive` 才表示连接可用、可以发数据。

> [!QUESTION] 为什么清理代码该写在 `handlerRemoved` 而不是 `channelInactive`？
> 因为 `channelActive` 不保证被调用——握手失败、连接超时、Handler 被动态移除这几条路径都不会触发 `channelInactive`；而只要 `handlerAdded` 执行过，`handlerRemoved` 就一定会执行。

> [!QUESTION] 反复调用 `AttributeKey.valueOf("userId")` 会创建多个 key 吗？
> 不会。它走常量池，同名返回同一个对象。真正的风险是反过来的：两个不相干的模块用了同一个名字，会悄悄共享同一个槽位互相覆盖，且没有任何报错。

> [!QUESTION] 三类状态分别放在哪里？哪一类需要手动清理？
> 连接级放 `Channel.attr()`，Handler 级放非共享实例的字段，跨连接的放并发容器。前两类随对象一起回收，只有第三类必须在生命周期回调里显式摘除。

> [!QUESTION] 从连接表里删除时为什么要用双参数 `remove(key, value)`？
> 同一用户换设备重连时，新连接可能已经替换了表里的 value。单参数 remove 会把新连接误删，表现为用户刚登录就收不到推送。

> [!QUESTION] 动态加入的 Handler 为什么收不到 `channelActive`？怎么补？
> 事件是即时传播的，加入之前发生的不会重放。需要的话在 `handlerAdded` 里检查 `ctx.channel().isActive()`，为真就自己补一次初始化。
