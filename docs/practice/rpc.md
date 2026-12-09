---
level: 进阶
tags: [RPC, seq, 超时预算, deadline, 幂等, 连接池, 背压]
summary: seq 回绕会把响应投错人、超时预算必须沿调用链递减传递、线程池拒绝要转成错误响应，以及为什么连接池调大只是把排队搬了个地方。
---

# RPC 框架骨架：请求、路由与超时

> [!ABSTRACT] 一句话版本
> - **超时意味着结果未知**，不是"没执行"。重试必须带调用方生成的幂等键。
> - `seq` 用 `int` 自增会回绕，回绕后撞上还没清理的旧条目，**响应会被投递给错误的调用者**。
> - 超时预算要沿调用链**递减传递**，否则上游放弃后下游还在白干。
> - 业务线程池拒绝时要返回明确错误码，**静默丢弃会让客户端等到超时**。
> - 连接池调大不会提升吞吐，只是把排队从客户端搬到服务端。

> [!NOTE] 分工
> 本页讲**RPC 客户端与服务端的骨架**。
> `Promise` 的线程语义与超时清理见 [Future、Promise 与异步结果传递](#/core/future-promise)；连接池的选址与健康度见 [连接池与复用](#/transport/pool)；长连接网关的多路复用见 [长连接网关设计](#/practice/gateway)。

## 一、一次调用的完整链路

```text
客户端：业务调用 → 生成 seq → 注册 Promise → 编码写出 → 等响应/超时
服务端：解码 → 路由到方法 → 提交业务线程池 → 执行 → 编码 → 写回
```

<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 1：RPC 的请求—响应闭环，等待表与业务线程池是两个关键边界">
<text class="ts" x="380" y="24" text-anchor="middle">RPC 的难点不在通信，而在超时、幂等与隔离</text>
<rect class="b1" x="25" y="66" width="125" height="46" rx="9"/>
<rect class="b2" x="175" y="66" width="125" height="46" rx="9"/>
<rect class="b3" x="325" y="66" width="125" height="46" rx="9"/>
<rect class="b5" x="475" y="66" width="125" height="46" rx="9"/>
<rect class="b1" x="625" y="66" width="110" height="46" rx="9"/>
<line class="l" x1="150" y1="89" x2="175" y2="89" marker-end="url(#arr)"/>
<line class="l" x1="300" y1="89" x2="325" y2="89" marker-end="url(#arr)"/>
<line class="l" x1="450" y1="89" x2="475" y2="89" marker-end="url(#arr)"/>
<line class="l" x1="600" y1="89" x2="625" y2="89" marker-end="url(#arr)"/>
<text class="ts" x="87" y="80" text-anchor="middle" dominant-baseline="middle">业务调用</text>
<text class="ts" x="87" y="99" text-anchor="middle" dominant-baseline="middle">生成 seq</text>
<text class="ts" x="237" y="80" text-anchor="middle" dominant-baseline="middle">等待表</text>
<text class="ts" x="237" y="99" text-anchor="middle" dominant-baseline="middle">Promise</text>
<text class="ts" x="387" y="80" text-anchor="middle" dominant-baseline="middle">EventLoop</text>
<text class="ts" x="387" y="99" text-anchor="middle" dominant-baseline="middle">编码写出</text>
<text class="ts" x="537" y="80" text-anchor="middle" dominant-baseline="middle">服务端池</text>
<text class="ts" x="537" y="99" text-anchor="middle" dominant-baseline="middle">执行方法</text>
<text class="ts" x="680" y="80" text-anchor="middle" dominant-baseline="middle">响应</text>
<text class="ts" x="680" y="99" text-anchor="middle" dominant-baseline="middle">setSuccess</text>
<rect class="bg" x="20" y="178" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="190" text-anchor="middle" dominant-baseline="middle">seq 关联 · Promise 等待 · 业务线程池 · 幂等重试</text>
</svg>
<figcaption>图 1：RPC 的请求—响应闭环，等待表与业务线程池是两个关键边界</figcaption>
</figure>

两个边界要特别小心：

- **等待表**：`seq → Promise` 的映射，必须有超时清理，否则就是内存泄漏；
- **业务线程池**：方法执行绝不能放在 EventLoop 上（见 [业务线程池隔离](#/perf/threading)）。

## 二、`seq` 的生成与回绕

```java
private final AtomicInteger seqGen = new AtomicInteger();
int seq = seqGen.incrementAndGet();      // 看起来没问题
```

`int` 自增到 `2^31-1` 之后会变成负数，再继续就回绕到最小值。单条连接上 10 万 QPS 的话，大约 **6 小时**就能绕一圈。

回绕本身不是问题，**和没清理干净的旧条目撞上才是问题**：

```text
t=0h     seq=12345 发出，对端卡住没回
t=6h     seq 回绕到 12345，新请求用了同一个 key
         pending.put(12345, newPromise)   ← 旧条目被覆盖
t=6h+1s  旧请求的响应终于回来了
         pending.remove(12345) → 拿到的是 newPromise
         新请求的调用方收到了一个 6 小时前的响应
```

这类 bug 极难复现，而且后果严重——**响应被投递给了错误的调用者**。三条防线：

1. **用 `long`**。`long` 自增在任何现实 QPS 下都绕不完。
2. **等待表必须有超时清理**，且超时时间远小于回绕周期。这是根本解法——没有残留条目就不会撞。
3. **响应回来时校验**。把请求的方法名或一个随机 token 一起带回来比对，不匹配就丢弃并告警。

> [!NOTE] seq 的作用域是"一条连接"
> 不同连接上的 seq 可以重复，所以等待表要么按连接维护，要么 key 里带上连接标识。多路复用的网关场景尤其要注意这一点。

## 三、超时预算要沿调用链传递

<figure class="fig">
<svg viewBox="0 0 760 250" class="dg" role="img" aria-label="图 2：每跳各设固定超时会让总耗时叠加，传递 deadline 才能约束全链">
<text class="ts" x="40" y="48">① 每跳各设 3 秒</text>
<rect class="b4" x="40" y="60" width="160" height="40" rx="9"/>
<text class="ts" x="120" y="80" text-anchor="middle" dominant-baseline="middle">A 超时 3s</text>
<line class="l" x1="200" y1="80" x2="240" y2="80" marker-end="url(#arr)"/>
<rect class="b4" x="240" y="60" width="160" height="40" rx="9"/>
<text class="ts" x="320" y="80" text-anchor="middle" dominant-baseline="middle">B 超时 3s</text>
<line class="l" x1="400" y1="80" x2="440" y2="80" marker-end="url(#arr)"/>
<rect class="b4" x="440" y="60" width="160" height="40" rx="9"/>
<text class="ts" x="520" y="80" text-anchor="middle" dominant-baseline="middle">C 超时 3s</text>
<text class="ts" x="615" y="80">总共可能 9s</text>
<text class="ts" x="40" y="138">② 传递 deadline</text>
<rect class="b2" x="40" y="150" width="160" height="40" rx="9"/>
<text class="ts" x="120" y="170" text-anchor="middle" dominant-baseline="middle">A deadline=3s</text>
<line class="la" x1="200" y1="170" x2="240" y2="170" marker-end="url(#arr-a)"/>
<rect class="b2" x="240" y="150" width="160" height="40" rx="9"/>
<text class="ts" x="320" y="170" text-anchor="middle" dominant-baseline="middle">B 剩余 2.4s</text>
<line class="la" x1="400" y1="170" x2="440" y2="170" marker-end="url(#arr-a)"/>
<rect class="b2" x="440" y="150" width="160" height="40" rx="9"/>
<text class="ts" x="520" y="170" text-anchor="middle" dominant-baseline="middle">C 剩余 1.8s</text>
<text class="ts" x="615" y="170">全链不超 3s</text>
<rect class="bg" x="40" y="206" width="680" height="34" rx="9"/>
<text class="ts" x="380" y="223" text-anchor="middle" dominant-baseline="middle">A 放弃之后 B、C 还在干活——算力白烧，而且结果没人要</text>
</svg>
<figcaption>图 2：固定超时会沿调用链叠加；传递剩余预算才能让全链在一个上界内</figcaption>
</figure>

每一跳各设一个固定超时，是最常见也最浪费的做法。三跳各 3 秒，最坏情况总耗时 9 秒；而入口的 A 在 3 秒时就已经放弃了——**后面 6 秒里 B 和 C 做的所有工作都没人要**。

正确做法是传递 **deadline**（或剩余预算）：

```java
// 请求头里带上绝对时间戳
long deadlineMs = System.currentTimeMillis() + 3000;
request.setDeadline(deadlineMs);

// 下游收到后，用剩余时间作为自己调下一跳的超时
long remaining = request.getDeadline() - System.currentTimeMillis();
if (remaining <= 0) {
    return Response.deadlineExceeded();     // 已经没意义了，直接返回
}
nextHopClient.call(req, remaining - RESERVE_MS);   // 留一点余量给自己
```

两个实现要点：

- **传绝对时间戳还是剩余毫秒数？** 绝对时间戳要求全链时钟同步，剩余毫秒数不依赖时钟但会累积网络传输的误差。跨机房场景建议传剩余毫秒数，并在每跳扣掉一个保守的网络往返余量。
- **下游要主动检查**。收到请求发现 deadline 已过就立刻返回，不要执行——这是整个机制最大的收益来源，能在过载时省下大量无用功。

## 四、服务端：拒绝也要有响应

```java
try {
    bizExecutor.execute(() -> handle(ctx, req));
} catch (RejectedExecutionException e) {
    // 必须回一个明确的错误响应
    ctx.writeAndFlush(Response.serverBusy(req.seq()));
}
```

线程池满了直接丢弃请求，是个很隐蔽的错误：客户端那边**什么都收不到**，只能等到超时。假设超时配了 3 秒，那么服务端"快速失败"的效果，在客户端看来是"慢 3 秒才失败"——过载时这会让客户端的等待表迅速堆积，把问题传染回去。

明确返回 `serverBusy` 之后，客户端可以**立刻**换一台实例重试，整体表现好得多。

线程池的队列也要有界。无界队列的效果是：请求全都排进去，`RejectedExecutionException` 永远不触发，然后所有请求一起超时——比直接拒绝更糟，因为连快速失败的机会都没有了。

## 五、重试与幂等

| 情况 | 能不能自动重试 |
| --- | --- |
| 连接失败 / 连接被拒 | ✅ 请求根本没发出去，安全 |
| 服务端返回 `serverBusy` | ✅ 明确没执行 |
| **调用超时** | ⚠️ **结果未知**，只有幂等方法能重试 |
| 服务端返回业务错误 | ❌ 重试也是同样的结果 |

第三行是关键。**超时不是"没执行"，是"不知道有没有执行"**——请求可能已经到了、执行完了，只是响应在回来的路上丢了。所以：

- **幂等键由调用方生成**，随请求传递，重试时**保持不变**；
- 不能用 `seq` 或重试次数拼出来——那样每次重试的键都不同，去重就失效了；
- 服务端对幂等键做去重，保留结果一段时间，**过期时间要大于最大重试窗口**；
- 非幂等方法（扣款、下单）要么禁止自动重试，要么走事务型幂等方案。

## 例子：等待表与超时

```java
public Promise<Response> call(Channel ch, Request req, long timeoutMs) {
    long seq = seqGen.incrementAndGet();                  // long，不是 int
    req.setSeq(seq);
    req.setDeadline(System.currentTimeMillis() + timeoutMs);

    Promise<Response> p = new DefaultPromise<>(callerExecutor);
    pending.put(seq, p);

    ScheduledFuture<?> timeout = ch.eventLoop().schedule(() -> {
        if (pending.remove(seq, p)) {                     // 双参数，值匹配才删
            p.tryFailure(new RpcTimeoutException(seq, timeoutMs));
        }
    }, timeoutMs, TimeUnit.MILLISECONDS);

    p.addListener(f -> timeout.cancel(false));            // 完成后清掉定时任务

    ch.writeAndFlush(req).addListener(f -> {
        if (!f.isSuccess() && pending.remove(seq, p)) {
            p.tryFailure(f.cause());                      // 写都失败了，不用等
        }
    });
    return p;
}
```

对照 [Future、Promise](#/core/future-promise) 里讲过的几点：双参数 `remove` 防止 seq 复用时误删、`tryFailure` 应对超时与响应的竞态、完成后取消定时任务避免调度队列堆积、写失败立即失败而不是傻等。

额外加一层**在途请求上限**，防止下游卡住时客户端自己先 OOM：

```java
if (pending.size() >= MAX_INFLIGHT) {
    return failedPromise(new RpcOverloadException());     // 本地快速失败
}
```

这是客户端侧的背压——没有它，下游一卡，等待表会以 QPS 的速度增长。

## 深化：连接池大小不是越大越好

一个常见的直觉是"吞吐不够就加连接"，但对 RPC 来说这往往没用。

服务端的处理能力由**业务线程池大小**决定，和客户端开多少连接无关。客户端把连接从 8 条加到 64 条，请求只是更快地到达服务端，然后在服务端的队列里排队——**排队位置从客户端移到了服务端**，总吞吐一点没变，而且更糟：

- 服务端队列变长，p99 延迟上升；
- 客户端失去了"快速失败"的能力——请求已经发出去了，只能等；
- 过载时的雪崩来得更快，因为服务端队列里积压了大量**已经超时**的请求。

合理的连接数取决于**在途请求数**和**单连接的队头阻塞程度**：

| 协议特性 | 连接数怎么定 |
| --- | --- |
| 单连接支持多路复用（带 seq） | 少量即可，通常 2～8 条 |
| 单连接串行请求响应 | 需要等于期望的并发度 |
| 大小报文混在一起 | 分两组池子，避免大报文阻塞小请求 |

选连接的策略用**最小在途优先**（least-outstanding），比轮询好得多——它天然避开了那条正在处理大响应的连接。

真正该调的是服务端线程池和超时预算。客户端能做的是把**无效请求挡在外面**：在途上限、deadline 检查、熔断。这些比加连接有用得多。

> [!TIP] 每次调用都记这几个字段
> `seq`、方法名、目标实例、耗时、结果码、重试次数、剩余 deadline。前六个是排障基础，最后一个能直接看出是不是预算在链路上被耗光了。

## 常见坑

1. **`seq` 用 `int` 且等待表不清理**
   现象：极低概率收到一个很久以前的响应，数据对不上。
   原因：seq 回绕撞上残留条目。
   修复：用 `long`、等待表带超时清理、响应回来时校验。

2. **每跳各设固定超时**
   现象：入口已经超时返回，下游还在执行。
   原因：没有传递 deadline。
   修复：请求头带剩余预算，下游先检查再执行。

3. **线程池拒绝时静默丢弃**
   现象：服务端过载时客户端大面积超时而非快速失败。
   原因：客户端收不到任何响应。
   修复：捕获 `RejectedExecutionException` 并返回 `serverBusy`。

4. **业务线程池用无界队列**
   现象：过载时所有请求一起超时，连拒绝都不会发生。
   原因：队列无限吞，拒绝策略永不触发。
   修复：有界队列 + 明确的拒绝响应。

5. **重试不带幂等键，或幂等键每次重新生成**
   现象：重复扣款、重复下单。
   原因：超时意味着结果未知，而去重失效。
   修复：幂等键由调用方生成，重试时保持不变。

6. **靠加连接提升吞吐**
   现象：连接加了一倍，QPS 不变，p99 变差。
   原因：瓶颈在服务端线程池，排队只是换了个地方。
   修复：调服务端容量和超时预算，客户端做在途上限与熔断。

## 自测题

> [!QUESTION] 为什么 `seq` 用 `int` 可能导致响应投递给错误的调用者？
> `int` 自增会回绕（10 万 QPS 下约 6 小时一圈）。如果等待表里还有同 seq 的残留条目，新请求会覆盖它，而旧请求的迟到响应会被当成新请求的响应取走。用 `long`、清理等待表、响应校验三道防线。

> [!QUESTION] 为什么超时预算要沿调用链传递？
> 每跳各设固定超时会让总耗时叠加，入口放弃后下游还在白干。传递 deadline 后，下游收到就能先检查是否已过期，过期直接返回，过载时能省下大量无用功。

> [!QUESTION] 服务端线程池拒绝时，直接丢弃请求有什么问题？
> 客户端什么都收不到，只能等到超时。服务端的"快速失败"在客户端看来变成了"慢几秒才失败"，等待表会迅速堆积。应返回明确的 `serverBusy` 让客户端立刻换一台重试。

> [!QUESTION] 哪些失败可以自动重试？超时为什么特殊？
> 连接失败和明确的 `serverBusy` 可以重试（请求确定没执行）；业务错误重试无意义；**超时意味着结果未知**——请求可能已执行、只是响应丢了，所以只有带幂等键的幂等方法才能重试。

> [!QUESTION] 幂等键为什么不能用 seq 或重试次数拼接？
> 那样每次重试的键都不同，服务端的去重完全失效。幂等键必须由调用方生成并在整个重试过程中保持不变。

> [!QUESTION] 为什么加连接通常提不了 RPC 吞吐？
> 服务端处理能力由业务线程池决定。加连接只是让请求更快到达并在服务端排队，排队位置从客户端挪到服务端，总吞吐不变而 p99 变差，还失去了客户端快速失败的能力。
