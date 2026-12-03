---
level: 基础
tags: [Netty, 学习路线, 版本, Java 网络]
summary: 面向资深 Java 工程师的 Netty 学习路线：先看线程模型与内存，再看协议与稳定性，最后读源码和做压测。
---

# 学习路线与版本选型

> [!ABSTRACT] 一句话版本
> - Netty 的价值不在「封装了 NIO」，而在把 Reactor、内存、协议、背压与生命周期做成了可组合的抽象。
> - 资深工程师应优先搞清**线程归属、内存归属、异常归属**，API 用法反而可以查文档。
> - 版本选型看 Netty 4.1 的长期维护分支；Netty 5 的 API 变更较大，生产选型以团队依赖与官方支持为准。

## 一、四个学习阶段

| 阶段 | 主题 | 验收标准 |
| --- | --- | --- |
| ① 核心 | Reactor / Pipeline / ByteBuf / Future | 能画出一次 read 的线程切换与内存流转 |
| ② 协议 | 帧设计 / 编解码 / 序列化 | 能解释长度字段各参数的含义并定位粘包 |
| ③ 性能 | 零拷贝 / 内存池 / 背压 | 能用火焰图和 DirectMemory 指标定位瓶颈 |
| ④ 工程 | 优雅关闭 / 重连 / 故障定位 / 源码 | 能处理一次线上长连接集群故障 |

<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 1：四个阶段，每阶段都要能回答具体的归属问题">
<text class="ts" x="380" y="24" text-anchor="middle">资深工程师学 Netty，先学结构与边界</text>
<rect class="b1" x="25" y="60" width="150" height="48" rx="9"/>
<rect class="b2" x="205" y="60" width="150" height="48" rx="9"/>
<rect class="b3" x="385" y="60" width="150" height="48" rx="9"/>
<rect class="b5" x="565" y="60" width="170" height="48" rx="9"/>
<line class="l" x1="175" y1="84" x2="205" y2="84" marker-end="url(#arr)"/>
<line class="l" x1="355" y1="84" x2="385" y2="84" marker-end="url(#arr)"/>
<line class="l" x1="535" y1="84" x2="565" y2="84" marker-end="url(#arr)"/>
<text class="ts" x="100" y="75" text-anchor="middle" dominant-baseline="middle">① 核心</text>
<text class="ts" x="100" y="94" text-anchor="middle" dominant-baseline="middle">Reactor / ByteBuf</text>
<text class="ts" x="280" y="75" text-anchor="middle" dominant-baseline="middle">② 协议</text>
<text class="ts" x="280" y="94" text-anchor="middle" dominant-baseline="middle">帧 / 编解码</text>
<text class="ts" x="460" y="75" text-anchor="middle" dominant-baseline="middle">③ 性能</text>
<text class="ts" x="460" y="94" text-anchor="middle" dominant-baseline="middle">零拷贝 / 背压</text>
<text class="ts" x="650" y="75" text-anchor="middle" dominant-baseline="middle">④ 工程</text>
<text class="ts" x="650" y="94" text-anchor="middle" dominant-baseline="middle">关闭 / 故障 / 源码</text>
<rect class="bg" x="20" y="178" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="190" text-anchor="middle" dominant-baseline="middle">线程归属 · 内存归属 · 异常归属，是三条主线</text>
</svg>
<figcaption>图 1：四个阶段，每阶段都要能回答具体的归属问题</figcaption>
</figure>

## 二、版本与依赖

Netty 4.1 是目前生产环境的主流分支，注意：

- 依赖要显式声明 `netty-transport-native-epoll` 等可选模块，避免把 native 与 NIO 混用；
- 与 Spring WebFlux、gRPC、RocketMQ 等框架集成时，以它们锁定的 Netty 版本为准，不要单独升级；
- JDK 版本影响直接内存回收与虚拟线程等特性，压测环境要与生产一致。

## 三、先建立三个归属问题

读任何一章都先问：

1. **这段代码在哪个线程执行？** EventLoop、业务线程池还是调用方线程；
2. **这个 ByteBuf 由谁 release？** 谁创建谁释放、经过 pipeline 后所有权是否转移；
3. **这个异常会被谁看到？** `exceptionCaught`、Future 监听器还是被吞掉。

Netty 的大多数线上问题，都能归到这三类归属不清。

## 例子：一次 read 的归属清单

排查一次读事件时按这个顺序记：

```text
1. 线程：NIO EventLoop 线程 → 是否调用 pipeline.fireChannelRead()
2. 内存：ByteBuf 由 allocator 分配 → handler 是否 retain/release
3. 异常：解码失败 → exceptionCaught 是否被某个 handler 吞掉
```

把这三行写进排查记录，比反复打日志有效。

## 深化：把 API 用法背下来没有意义

- `pipeline.addLast()` 谁都会写，难的是判断 handler 该在哪个 EventLoop 执行。
- `ByteBuf.release()` 谁都会调，难的是确定经过 inbound/outbound 后所有权有没有变。
- 能回答「一次 write 从业务线程到 socket 经历了几次线程切换」，才算掌握核心。

> [!TIP] 把归属写进代码注释
> 在 handler 入口标注「本方法运行在 EventLoop」或「可能来自业务线程」，能省掉大量排查时间。

## 进阶：从 API 到机制

Netty 的 API 大多围绕三个抽象组织：

- **Channel**：一次连接，归属一个 EventLoop；
- **Pipeline**：Handler 链，决定事件传播顺序和线程执行位置；
- **ByteBuf**：数据容器，引用计数决定生命周期。

看到任何新组件（如 `Http2FrameCodec`），先把它归到这三者之一，再去看它改写了哪一段行为。

## 常见坑

1. 把 Netty 当 NIO 工具箱而不理解线程模型
2. 随意混用不同依赖的 Netty 版本
3. 忽略直接内存的JVM参数
4. 先读源码再建立整体地图
5. 压测环境与生产 JDK 不一致

## 自测题

> [!QUESTION] 资深工程师学 Netty 应该优先掌握什么？
> 线程归属、内存归属、异常归属；API 用法可以查文档，但这三件事决定系统是否稳定。

> [!QUESTION] 四个学习阶段的验收标准是什么？
> 核心能画出 read 的线程与内存流转；协议能解释长度字段；性能能用指标定位瓶颈；工程能处理线上故障。

> [!QUESTION] 版本选型要注意什么？
> 以 4.1 主流维护分支为基础，与 Spring WebFlux / gRPC 等框架锁定的版本保持一致，按需引入 native 传输模块。

> [!QUESTION] 为什么生产与压测的 JDK 版本要一致？
> 直接内存回收、GC 行为与网络相关实现随 JDK 变化，版本不一致会让压测结果失真。
