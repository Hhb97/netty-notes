---
level: 进阶
tags: [Future, Promise, 异步, ChannelFuture]
summary: Netty Future/Promise：写操作的完成语义、监听器线程与失败传播，以及如何避免把异步链写成回调地狱。
---

# Future、Promise 与异步结果传递

> [!ABSTRACT] 一句话版本
> - `ChannelFuture` 表示一次 I/O 操作的结果；`Promise` 是可写的 Future，用来手工完成或失败。
> - 写操作返回成功只表示**已写入 socket 缓冲区**，不表示对端已收到。
> - 监听器默认在操作所属的 EventLoop 执行，放重任务会阻塞事件循环。

## 一、写操作的语义

```java
ChannelFuture f = ctx.writeAndFlush(msg);
f.addListener(future -> {
    if (future.isSuccess()) { /* 已交给 socket */ }
    else { future.cause().printStackTrace(); }
});
```

要确认对端收到，需要应用层 ACK 或等待响应帧，不能依赖 `isSuccess()`。

<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 1：Promise 把 IO 完成事件传回业务线程，线程边界要显式">
<text class="ts" x="380" y="24" text-anchor="middle">Future 是读结果，Promise 是写结果</text>
<rect class="b1" x="25" y="65" width="145" height="46" rx="9"/>
<rect class="b2" x="195" y="65" width="145" height="46" rx="9"/>
<rect class="b3" x="365" y="65" width="145" height="46" rx="9"/>
<rect class="b5" x="535" y="65" width="100" height="46" rx="9"/>
<rect class="b1" x="660" y="65" width="75" height="46" rx="9"/>
<line class="l" x1="170" y1="88" x2="195" y2="88" marker-end="url(#arr)"/>
<line class="l" x1="340" y1="88" x2="365" y2="88" marker-end="url(#arr)"/>
<line class="l" x1="510" y1="88" x2="535" y2="88" marker-end="url(#arr)"/>
<line class="l" x1="635" y1="88" x2="660" y2="88" marker-end="url(#arr)"/>
<text class="ts" x="97" y="79" text-anchor="middle" dominant-baseline="middle">业务线程</text>
<text class="ts" x="97" y="98" text-anchor="middle" dominant-baseline="middle">创建 Promise</text>
<text class="ts" x="267" y="79" text-anchor="middle" dominant-baseline="middle">EventLoop</text>
<text class="ts" x="267" y="98" text-anchor="middle" dominant-baseline="middle">writeAndFlush</text>
<text class="ts" x="437" y="79" text-anchor="middle" dominant-baseline="middle">对端</text>
<text class="ts" x="437" y="98" text-anchor="middle" dominant-baseline="middle">处理并返回</text>
<text class="ts" x="585" y="79" text-anchor="middle" dominant-baseline="middle">EventLoop</text>
<text class="ts" x="585" y="98" text-anchor="middle" dominant-baseline="middle">setSuccess</text>
<text class="ts" x="697" y="79" text-anchor="middle" dominant-baseline="middle">业务线程</text>
<text class="ts" x="697" y="98" text-anchor="middle" dominant-baseline="middle">监听器</text>
<rect class="bg" x="20" y="178" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="190" text-anchor="middle" dominant-baseline="middle">isSuccess 只代表写入 socket · 超时与 cause 必须处理</text>
</svg>
<figcaption>图 1：Promise 把 IO 完成事件传回业务线程，线程边界要显式</figcaption>
</figure>

## 二、Promise 的典型用法

业务线程发起请求，EventLoop 收到响应后完成 Promise：

```java
Promise<Response> p = new DefaultPromise<>(eventLoop);
requestMap.put(id, p);
ctx.writeAndFlush(req);
// 收到响应：requestMap.remove(id).setSuccess(resp);
```

注意 Promise 绑定的 Executor 决定监听器执行线程；绑定到业务线程需显式指定。

## 三、失败传播

| 场景 | 处理 |
| --- | --- |
| 写失败 | 检查 cause，通常关闭连接 |
| 超时 | 用 `schedule` 取消 Promise 并移除等待表 |
| 解码失败 | 触发 `exceptionCaught`，关闭连接 |

> [!CAUTION] 不要吞掉 cause
> 只打印「write failed」而不记录 cause，线上几乎无法定位是连接重置还是缓冲区溢出。

## 四、避免回调地狱

多个异步步骤串联时，用 CompletableFuture 桥接：

```java
CompletableFuture<Resp> cf = new CompletableFuture<>();
p.addListener(f -> {
    if (f.isSuccess()) cf.complete((Resp) f.getNow());
    else cf.completeExceptionally(f.cause());
});
```

把 Netty 异步边界限制在 IO 层，业务层用统一的异步抽象。

## 例子：请求—响应超时闭环

```java
Promise<Response> p = new DefaultPromise<>(ctx.executor());
pending.put(seq, p);
ctx.writeAndFlush(req);
ctx.executor().schedule(() -> {
    if (pending.remove(seq, p)) {
        p.setFailure(new TimeoutException("seq=" + seq));
    }
}, 3, TimeUnit.SECONDS);
```

## 深化：监听器线程不是随便选的

- 监听器默认在 Future 关联的 EventLoop 执行；重任务会阻塞事件循环。
- 跨线程完成 Promise 时，队列中的监听器会在 Promise 绑定的 Executor 上执行。
- 超时任务要在 EventLoop 的时间轮里调度，避免为每个请求建定时器。

> [!TIP] 每个等待都要有超时
> 没有超时的 Promise 表等于内存泄漏；请求量一大就会 OOM。

## 进阶：取消语义与幂等

Netty 的 Future 取消语义较弱：`cancel()` 并不保证底层 I/O 真的停止。对超时请求，更重要的是**状态幂等**：

- 用 `pending.remove(seq, p)` 保证超时与响应只有一个生效；
- 响应迟到时如果发现已被移除，直接丢弃；
- 业务侧对同一 seq 的重复响应要幂等，避免重复扣款等副作用。

把「超时」当成业务状态机的一部分，而不是只靠 Netty 的 Future 取消。

## 常见坑

1. 把 write 成功当成对端已收到
2. 监听器里做数据库查询
3. 失败时不记录 cause
4. Promise 没有超时清理
5. 跨线程直接 setSuccess 而不关心监听器线程

## 自测题

> [!QUESTION] ChannelFuture.isSuccess() 表示什么？
> 表示写操作已成功提交给本机的 socket 缓冲区，不表示对端已经收到或处理。

> [!QUESTION] Promise 与 Future 的区别是什么？
> Future 只读结果；Promise 可写，能由业务代码 setSuccess/setFailure 来完成异步结果。

> [!QUESTION] 为什么监听器里不能做重任务？
> 监听器默认运行在 Future 关联的 EventLoop 上，重任务会阻塞该线程上的所有连接。

> [!QUESTION] 为什么每个等待中的请求都要有超时？
> 没有超时清理的等待表会持续积累，最终导致内存泄漏；超时还应取消 Promise 并移除映射。
