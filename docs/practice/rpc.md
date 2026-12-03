---
level: 进阶
tags: [RPC, 请求路由, 超时, 幂等, Netty]
summary: 基于 Netty 的 RPC 骨架：请求 ID、路由表、超时与重试、服务端线程池隔离与幂等，把机制串成可交付框架。
---

# RPC 框架骨架：请求、路由与超时

> [!ABSTRACT] 一句话版本
> - RPC 最小闭环是：请求 ID → 异步等待 → 序列化发送 → 服务端线程池执行 → 响应回写。
> - 超时必须清理等待表；重试必须幂等；服务端阻塞不能落在 EventLoop。
> - 路由、序列化与传输分层，才能真正支持多种协议与注册中心。

## 一、客户端链路

```text
业务调用 → 生成 seq → 注册 Promise → 编码写 Channel → 等待响应/超时
```

Promise 绑定在调用方线程或专用执行器；响应到达 EventLoop 后 setSuccess。

<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 1：RPC 的请求—响应闭环，等待表与业务线程池是两个关键边界">
<text class="ts" x="380" y="24" text-anchor="middle">RPC 的难点不在通信，而超时、幂等与隔离</text>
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

## 二、服务端链路

```text
解码 → 路由到方法 → 提交业务线程池 → 执行 → 编码响应 → 写回
```

> [!CAUTION] 不要把方法调用放在 EventLoop
> 业务方法可能阻塞或耗时；用独立线程池，并把线程池拒绝与超时转成错误响应。

## 三、超时与重试

| 情况 | 处理 |
| --- | --- |
| 连接失败 | 换实例重试，带退避 |
| 调用超时 | 清理等待表，根据幂等键决定是否重试 |
| 服务端忙 | 返回明确错误码，客户端降级 |

重试次数要有上限，且必须带幂等键，否则可能产生重复副作用。

## 四、可观测

每个请求记录：seq、方法、目标实例、耗时、结果码、重试次数。

这些字段既是日志上下文，也是调用链追踪的基础。

## 例子：等待表与超时

```java
Promise<Response> p = new DefaultPromise<>(callerExecutor);
pending.put(seq, p);
ctx.writeAndFlush(request(seq));
ctx.executor().schedule(() -> {
    if (pending.remove(seq, p)) {
        p.setFailure(new RpcTimeoutException(seq));
    }
}, timeoutMs, TimeUnit.MILLISECONDS);
```

## 深化：幂等键的设计

- 幂等键由调用方生成并随请求传递，不能用重试次数拼接。
- 服务端对幂等键做去重，保留结果或状态一段时间；过期时间要大于最大重试窗口。
- 非幂等方法（如扣款）要么禁止自动重试，要么走事务型幂等。

> [!TIP] 超时不是错误码
> 超时意味着结果未知；客户端不能假定服务端没执行。

## 进阶：连接池与负载均衡

RPC 客户端通常维护「实例 → 连接池」二级结构：

- 选实例：按权重、一致性哈希或健康度；
- 选连接：最小在途请求数优先；
- 失败摘除：连续失败达到阈值后临时下线。

连接池大小不是越大越好，要结合服务端线程数；连接过多只会把排队从客户端移到服务端。

## 常见坑

1. 在 EventLoop 里执行业务方法
2. 超时不清理等待表
3. 重试不带幂等键
4. 用 seq 当幂等键反复生成
5. 日志没有 seq 与目标实例

## 自测题

> [!QUESTION] RPC 最小闭环包含哪些步骤？
> 生成 seq、注册 Promise、编码写出、服务端线程池执行、响应回写并完成 Promise。

> [!QUESTION] 为什么业务方法不能放在 EventLoop？
> 业务方法可能阻塞或耗时，会拖慢同 EventLoop 上的所有连接；应使用独立线程池。

> [!QUESTION] 超时后为什么不能简单重试？
> 超时意味着结果未知；重试需要幂等键，否则可能产生重复副作用。

> [!QUESTION] 每次调用应记录哪些字段？
> seq、方法、目标实例、耗时、结果码与重试次数，用于日志关联与链路追踪。
