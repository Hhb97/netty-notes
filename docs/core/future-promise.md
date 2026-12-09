---
level: 进阶
tags: [Future, Promise, 异步, ChannelFuture, BlockingOperationException, 超时]
summary: write 成功到底保证到哪一步、监听器跑在哪条线程、为什么在 EventLoop 里 sync() 会抛 BlockingOperationException，以及等待表为什么必须带超时。
---

# Future、Promise 与异步结果传递

> [!ABSTRACT] 一句话版本
> - `Future` 只读结果，`Promise` 可写——业务代码用 `setSuccess` / `setFailure` 手工完成它。
> - `ChannelFuture.isSuccess()` 只保证数据**进了本机内核的发送缓冲**，离"对端业务处理完"还差两步。
> - 监听器跑在 Promise 绑定的 Executor 上：在那条线程上就直接执行，不在就投递过去。
> - 在 EventLoop 线程里调 `sync()` / `await()` 会抛 `BlockingOperationException`——这是 Netty 主动帮你拦下的死锁。
> - 没有超时的等待表就是内存泄漏，而且取消语义很弱，真正要靠的是**状态幂等**。

> [!NOTE] 分工
> 本页讲**异步结果的语义与线程**。
> 写失败为什么不触发 `exceptionCaught`，见 [Pipeline 与责任链](#/core/pipeline)；时间轮本身的实现见 [FastThreadLocal、Recycler 与时间轮](#/core/utilities)。

## 一、write 成功，到底保证到哪一步

这是最常被误读的一个语义。一次写出要经过四个阶段，而 `isSuccess()` 只覆盖到第二个：

<figure class="fig">
<svg viewBox="0 0 760 230" class="dg" role="img" aria-label="图 1：一次写出的四个阶段，isSuccess 只保证到第二阶段">
<text class="ts" x="380" y="26" text-anchor="middle">一次 writeAndFlush 要走完的四步</text>
<rect class="b1" x="30" y="48" width="160" height="58" rx="9"/>
<text class="tb" x="110" y="68" text-anchor="middle" dominant-baseline="middle">① 应用 write</text>
<text class="ts" x="110" y="90" text-anchor="middle" dominant-baseline="middle">进 outbound 缓冲</text>
<line class="l" x1="190" y1="77" x2="210" y2="77" marker-end="url(#arr)"/>
<rect class="b2" x="210" y="48" width="160" height="58" rx="9"/>
<text class="tb" x="290" y="68" text-anchor="middle" dominant-baseline="middle">② 写入内核缓冲</text>
<text class="ts" x="290" y="90" text-anchor="middle" dominant-baseline="middle">promise 完成</text>
<line class="l" x1="370" y1="77" x2="390" y2="77" marker-end="url(#arr)"/>
<rect class="b3" x="390" y="48" width="160" height="58" rx="9"/>
<text class="tb" x="470" y="68" text-anchor="middle" dominant-baseline="middle">③ 对端内核 ACK</text>
<text class="ts" x="470" y="90" text-anchor="middle" dominant-baseline="middle">TCP 层确认</text>
<line class="l" x1="550" y1="77" x2="570" y2="77" marker-end="url(#arr)"/>
<rect class="b5" x="570" y="48" width="160" height="58" rx="9"/>
<text class="tb" x="650" y="68" text-anchor="middle" dominant-baseline="middle">④ 对端应用读到</text>
<text class="ts" x="650" y="90" text-anchor="middle" dominant-baseline="middle">业务真正收到</text>
<line class="la" x1="290" y1="110" x2="290" y2="136" marker-end="url(#arr-a)"/>
<text class="ta" x="290" y="152" text-anchor="middle">isSuccess() 只保证到这里</text>
<line class="l" x1="650" y1="110" x2="650" y2="136" marker-end="url(#arr)"/>
<text class="ts" x="650" y="152" text-anchor="middle">只能靠应用层 ACK 确认</text>
<rect class="bg" x="30" y="178" width="700" height="34" rx="9"/>
<text class="ts" x="380" y="196" text-anchor="middle" dominant-baseline="middle">把 write 成功当成对端已收到，是最常见的可靠性误判</text>
</svg>
<figcaption>图 1：isSuccess 停在第二步；第三步是 TCP 的事，第四步只有应用层自己知道</figcaption>
</figure>

```java
ChannelFuture f = ctx.writeAndFlush(msg);
f.addListener(future -> {
    if (future.isSuccess()) {
        // 数据已交给内核，仅此而已
    } else {
        log.warn("write failed, ch={}", ctx.channel(), future.cause());
    }
});
```

差别在什么时候会咬人：对端进程被 kill、或者网络中断但 TCP 还没探测到时，`write()` 照样成功——数据静静躺在本机的发送缓冲里，几十秒后才可能以 `Connection reset` 的形式暴露。所以**任何需要"确认送达"的业务，都必须有应用层 ACK 或响应帧**，不能依赖 `isSuccess()`。

## 二、Future 与 Promise

| | 能做什么 | 谁来完成 |
| --- | --- | --- |
| `Future` | 查询状态、加监听器、等待 | 框架 |
| `Promise` | 以上全部，外加 `setSuccess` / `setFailure` | **你的代码** |

`ChannelFuture` 是前者，`ChannelPromise` 是后者。写操作内部拿到的就是一个 `ChannelPromise`，Netty 在数据落到内核后调它的 `setSuccess`。

自己造 Promise 的典型场景是**请求—响应**：业务线程发出请求后拿到一个 Promise，EventLoop 收到响应帧时把它完成。

```java
Promise<Response> p = new DefaultPromise<>(ctx.executor());
pending.put(seq, p);
ctx.writeAndFlush(req);
// 解码到响应时：pending.remove(seq).setSuccess(resp);
```

构造函数里那个 `Executor` 不是摆设——它决定了**监听器在哪条线程上跑**。

## 三、监听器跑在哪条线程

规则只有一条：**在 Promise 绑定的 Executor 上**。完成 Promise 时如果当前已经是那条线程，监听器直接执行；不是，就包装成任务投递过去。

两个推论：

- 用 `ctx.executor()` 构造的 Promise，监听器跑在 **EventLoop** 上。在里面查数据库，就是在阻塞事件循环（见 [业务线程隔离](#/perf/threading)）。
- 想让监听器跑在业务线程池上，就用那个线程池构造 Promise：`new DefaultPromise<>(bizExecutor)`。

还有一点容易忽略：**给一个已经完成的 Future 加监听器，监听器仍然会被调用**，只是立刻执行。所以不用担心"注册晚了会丢回调"这种竞态。

> [!TIP] 两个现成的监听器常量
> `ChannelFutureListener.CLOSE_ON_FAILURE` 写失败就关连接；`FIRE_EXCEPTION_ON_FAILURE` 把写失败转成 `exceptionCaught` 事件，让 outbound 失败也能汇进统一的异常处理。

## 四、在 EventLoop 里 `sync()` 会被直接拦下

```java
// 在 handler 里这么写，必抛异常
ctx.writeAndFlush(msg).sync();
```

<figure class="fig">
<svg viewBox="0 0 760 250" class="dg" role="img" aria-label="图 2：在 EventLoop 里用 addListener 正常，用 sync 会抛 BlockingOperationException">
<rect class="bg" x="20" y="36" width="350" height="184" rx="10"/>
<text class="th" x="195" y="58" text-anchor="middle">用 addListener()</text>
<rect class="b1" x="40" y="76" width="310" height="44" rx="9"/>
<text class="tm" x="195" y="92" text-anchor="middle" dominant-baseline="middle">future.addListener(f -&gt; {...})</text>
<text class="ts" x="195" y="110" text-anchor="middle" dominant-baseline="middle">注册后立刻返回</text>
<line class="l" x1="195" y1="120" x2="195" y2="142" marker-end="url(#arr)"/>
<rect class="b2" x="40" y="144" width="310" height="44" rx="9"/>
<text class="tb" x="195" y="160" text-anchor="middle" dominant-baseline="middle">完成时回调</text>
<text class="ts" x="195" y="178" text-anchor="middle" dominant-baseline="middle">在绑定的 Executor 上执行</text>
<rect class="bg" x="390" y="36" width="350" height="184" rx="10"/>
<text class="th" x="565" y="58" text-anchor="middle">用 sync()</text>
<rect class="b3" x="410" y="76" width="310" height="44" rx="9"/>
<text class="tm" x="565" y="92" text-anchor="middle" dominant-baseline="middle">future.sync()</text>
<text class="ts" x="565" y="110" text-anchor="middle" dominant-baseline="middle">想等它完成</text>
<line class="la" x1="565" y1="120" x2="565" y2="142" marker-end="url(#arr-a)"/>
<rect class="b4" x="410" y="144" width="310" height="44" rx="9"/>
<text class="tb" x="565" y="160" text-anchor="middle" dominant-baseline="middle">BlockingOperationException</text>
<text class="ts" x="565" y="178" text-anchor="middle" dominant-baseline="middle">完成它的就是当前线程</text>
<text class="ts" x="380" y="236" text-anchor="middle">Handler 内只能 addListener；sync() 留给启动代码和测试</text>
</svg>
<figcaption>图 2：Netty 主动拦下这个死锁——把会挂死的 bug 变成会报错的 bug</figcaption>
</figure>

抛的是 `BlockingOperationException`。原因很直白：`sync()` 要等这个 Promise 完成，而完成它的正是当前这条 EventLoop 线程——线程自己等自己，永久死锁。Netty 在 `await()` / `sync()` 里加了检查，发现调用方就是关联的 EventLoop 就直接抛异常，**把一个会挂死的 bug 变成一个会报错的 bug**。

所以：

- **在 Handler 内部**：只能用 `addListener()`，不能用 `sync()` / `await()`。
- **在启动代码、测试、业务线程里**：可以用 `sync()`，比如 `bootstrap.bind(port).sync()`。

`sync()` 和 `await()` 的区别是失败处理：`sync()` 会把 `cause()` 重新抛出来，`await()` 只是返回，要你自己查 `isSuccess()`。**绝大多数情况下该用 `sync()`**，用 `await()` 很容易把失败漏掉。

## 五、每个等待都必须有超时

没有超时的 `pending` 表是确定的内存泄漏：对端不回、连接半开、响应帧被丢弃，这些情况下 Promise 永远不完成，Map 里的条目也永远不删。请求量一上来就是 OOM。

超时用 EventLoop 自带的调度，不要给每个请求建一个 `Timer`：

```java
ScheduledFuture<?> timeout = ctx.executor().schedule(() -> {
    Promise<Response> p = pending.remove(seq);
    if (p != null) {
        p.tryFailure(new TimeoutException("seq=" + seq));
    }
}, 3, TimeUnit.SECONDS);
```

收到响应时记得**把超时任务取消掉**，否则 3 秒内的在途任务会一直堆在调度队列里：

```java
pending.remove(seq);
timeout.cancel(false);
p.trySuccess(resp);
```

> [!CAUTION] 用 `trySuccess` / `tryFailure`，不要用 `setSuccess`
> `setSuccess()` 在 Promise 已完成时会抛 `IllegalStateException`。超时和响应是天然竞态的，两边都用 `try*` 版本，谁先到谁生效，另一个安静地返回 false。

## 例子：一个完整的请求—响应超时闭环

把上面几点合起来，一个能用的实现长这样：

```java
public Promise<Response> request(ChannelHandlerContext ctx, Request req) {
    long seq = req.seq();
    Promise<Response> p = new DefaultPromise<>(ctx.executor());
    pending.put(seq, p);

    ScheduledFuture<?> timeout = ctx.executor().schedule(() -> {
        if (pending.remove(seq, p)) {                  // 原子移除，避免和响应竞态
            p.tryFailure(new TimeoutException("seq=" + seq));
        }
    }, 3, TimeUnit.SECONDS);

    p.addListener(f -> timeout.cancel(false));         // 无论成功失败都清掉定时任务

    ctx.writeAndFlush(req).addListener(f -> {
        if (!f.isSuccess() && pending.remove(seq, p)) { // 写都失败了，不用再等
            p.tryFailure(f.cause());
        }
    });
    return p;
}
```

四个细节值得对着看一遍：

1. `pending.remove(seq, p)` 用的是**双参数版本**，只有值匹配才删——防止超时任务误删一个序号复用后的新 Promise；
2. 超时任务挂在 `ctx.executor()` 上，用的是 EventLoop 的时间轮，不额外建线程；
3. Promise 完成后立刻取消超时任务，避免调度队列堆积；
4. 写失败时直接让 Promise 失败，不用傻等 3 秒。

## 深化：取消语义很弱，真正要靠状态幂等

`ChannelFuture.cancel()` 看起来像是能撤销一次写，实际上很弱：消息一旦被 flush 进内核缓冲，没有任何办法把它追回来。超时时取消 Promise，取消的只是**你这边的等待**，对端该收到还是会收到、该处理还是会处理。

这件事的工程含义是：**超时不是"没发生"，而是"结果未知"**。所以不能靠 `cancel()` 保证一致性，只能靠两层设计：

**① 客户端侧的竞态收口。** 超时和响应必须只有一个生效，用 `pending.remove(seq, p)` 的原子语义 + `tryFailure` / `trySuccess` 来保证。响应迟到时发现自己已被移除，安静丢弃即可。

**② 服务端侧的业务幂等。** 既然超时后客户端很可能重试，同一个请求就会被处理两次。带副作用的操作（扣款、下单、发消息）必须按业务幂等键去重，不能靠"客户端不会重发"这个假设。

**序号也要考虑复用。** 用 `int` 自增序号的协议，在长连接上跑久了会绕回来。如果超时任务还没清理干净，新请求刚好拿到同一个 seq，就会被旧的超时任务误伤——这正是上面坚持用双参数 `remove` 的原因。

> [!TIP] `voidPromise()` 能省掉对象分配
> 极高频的写出场景可以用 `ctx.voidPromise()`，Netty 不会为这次写创建 Promise 对象。代价是**没法加监听器**，失败只能通过 `exceptionCaught` 感知。确实测出 Promise 分配是瓶颈时再用，不要默认开。

## 常见坑

1. **把 write 成功当成对端已收到**
   现象：业务认为消息已送达，对端却说没收到，且无任何异常。
   原因：`isSuccess()` 只保证进了本机内核发送缓冲。
   修复：需要确认送达就加应用层 ACK 或响应帧。

2. **在 Handler 里调 `sync()`**
   现象：启动或首次请求时抛 `BlockingOperationException`。
   原因：当前线程就是要完成这个 Promise 的 EventLoop，等于自己等自己。
   修复：Handler 内一律用 `addListener()`。

3. **监听器里做阻塞操作**
   现象：p99 延迟上升，同一 EventLoop 上的连接一起变慢。
   原因：监听器默认跑在 Promise 绑定的 EventLoop 上。
   修复：用业务线程池构造 Promise，或在监听器里只做投递。

4. **等待表没有超时**
   现象：内存缓慢上涨，堆里 `Promise` 和 pending Map 占比越来越大。
   原因：对端不回或连接半开时 Promise 永不完成。
   修复：每个请求配超时任务，完成后取消。

5. **用 `setSuccess` 而不是 `trySuccess`**
   现象：偶发 `IllegalStateException: complete already`。
   原因：超时和响应同时到达，两边都去完成同一个 Promise。
   修复：统一用 `trySuccess` / `tryFailure`。

6. **失败时不记录 `cause()`**
   现象：日志只有一行 "write failed"，无法定位。
   原因：只判断了 `isSuccess()` 没取 `cause()`。
   修复：把 cause 作为异常参数打进日志，连接重置和缓冲区溢出才能区分。

## 自测题

> [!QUESTION] `ChannelFuture.isSuccess()` 保证到哪一步？
> 只保证数据已写入本机内核的发送缓冲。对端 TCP 是否 ACK、对端应用是否读到并处理，都不在它的语义里，需要应用层 ACK 才能确认。

> [!QUESTION] `Future` 和 `Promise` 的区别是什么？
> `Future` 只读——查状态、加监听器、等待；`Promise` 可写，能由业务代码 `setSuccess` / `setFailure` 完成。`ChannelPromise` 就是写操作内部持有的那个。

> [!QUESTION] 监听器在哪条线程上执行？怎么改？
> 在 Promise 绑定的 Executor 上：已经是那条线程就直接执行，否则投递过去。想跑在业务线程池上，就用那个线程池构造 `DefaultPromise`。

> [!QUESTION] 为什么在 Handler 里调 `sync()` 会抛 `BlockingOperationException`？
> 因为完成这个 Promise 的正是当前 EventLoop 线程，等待等于自己等自己，必然死锁。Netty 主动检查并抛异常，把挂死变成报错。Handler 内只能用 `addListener()`。

> [!QUESTION] 为什么要用 `trySuccess` / `tryFailure` 而不是 `setSuccess`？
> 超时任务和响应是天然竞态的，两边都可能去完成同一个 Promise。`set*` 在已完成时抛 `IllegalStateException`，`try*` 只返回 false。

> [!QUESTION] 超时取消了 Promise，为什么还需要服务端幂等？
> `cancel()` 取消的只是客户端的等待，消息已经发出去了，对端照样会处理。超时意味着"结果未知"而非"没发生"，客户端重试后带副作用的操作必须按业务幂等键去重。
