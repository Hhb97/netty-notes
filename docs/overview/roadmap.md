---
level: 基础
tags: [学习路线, 版本选型, 线程归属, 内存归属, 异常归属, native 传输]
summary: 四个阶段各自的验收标准、贯穿全站的三条归属主线，以及 Netty 版本和 native 传输依赖该怎么选。
---

# 学习路线与版本选型

> [!ABSTRACT] 一句话版本
> - 分四个阶段：**核心 → 协议 → 性能 → 工程**，每个阶段都有可验证的出口标准。
> - 全站真正要建立的是三条主线：**线程归属、内存归属、异常归属**。线上问题几乎都能归到这三类不清。
> - API 用法可以查文档，**判断"这段代码跑在哪条线程"才是门槛**。
> - 版本以 **4.1** 为准，且要**跟随上层框架锁定的版本**，不要单独升级。
> - native 传输要按平台引入 classifier，并在启动时检查可用性和打印实际类型。

> [!NOTE] 分工
> 本页讲**怎么学、用哪个版本**。
> Netty 适合什么场景、不适合什么场景见 [Netty 在 Java 网络栈中的位置](#/overview/position)。

## 一、四个阶段与验收标准

| 阶段 | 主题 | 出口标准（能做到才算过） |
| --- | --- | --- |
| ① 核心 | Reactor、Pipeline、ByteBuf、Future | 能画出一次 read 的**线程切换与内存流转** |
| ② 协议 | 帧设计、编解码、序列化 | 能算出 `lengthAdjustment` 并定位一次粘包 |
| ③ 性能 | 零拷贝、内存池、背压 | 能用火焰图和 DirectMemory 指标**定位**瓶颈 |
| ④ 工程 | 优雅关闭、重连、故障定位、源码 | 能独立处理一次线上长连接集群故障 |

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

出口标准都是**动词**，这是有意的——"看过 Pipeline 那一章"不算过，"能画出一次 read 的线程切换"才算。拿不准自己在哪个阶段，就试着做一遍出口标准里的事。

## 二、三条归属主线

<figure class="fig">
<svg viewBox="0 0 760 240" class="dg" role="img" aria-label="图 2：线程归属、内存归属、异常归属三条主线">
<rect class="b1" x="40" y="60" width="220" height="110" rx="10"/>
<text class="th" x="150" y="86" text-anchor="middle">线程归属</text>
<text class="ts" x="150" y="116" text-anchor="middle">这段代码在哪条线程跑？</text>
<text class="ts" x="150" y="144" text-anchor="middle">EventLoop / 业务池 / 调用方</text>
<rect class="b2" x="270" y="60" width="220" height="110" rx="10"/>
<text class="th" x="380" y="86" text-anchor="middle">内存归属</text>
<text class="ts" x="380" y="116" text-anchor="middle">这个 ByteBuf 谁 release？</text>
<text class="ts" x="380" y="144" text-anchor="middle">所有权有没有转移</text>
<rect class="b3" x="500" y="60" width="220" height="110" rx="10"/>
<text class="th" x="610" y="86" text-anchor="middle">异常归属</text>
<text class="ts" x="610" y="116" text-anchor="middle">谁能看到这个异常？</text>
<text class="ts" x="610" y="144" text-anchor="middle">exceptionCaught / promise</text>
<rect class="bg" x="40" y="186" width="680" height="36" rx="9"/>
<text class="ts" x="380" y="204" text-anchor="middle" dominant-baseline="middle">线上问题几乎都能归到这三类归属不清</text>
</svg>
<figcaption>图 2：读每一章时都先问这三个问题，比记 API 有用得多</figcaption>
</figure>

**① 线程归属**：这段代码在 EventLoop、业务线程池还是调用方线程上执行？
搞错的后果是阻塞整条 EventLoop（[业务线程池隔离](#/perf/threading)）、并发改坏 `ByteBuf` 指针（[Reactor 线程模型](#/core/reactor)）、或者在 Handler 里 `sync()` 把自己锁死（[Future 与 Promise](#/core/future-promise)）。

**② 内存归属**：这个 `ByteBuf` 该由谁 `release`？经过 Pipeline 之后所有权转移了吗？
搞错的后果是堆外内存泄漏或 `IllegalReferenceCountException`（[ByteBuf 深入](#/core/bytebuf)）。

**③ 异常归属**：这个异常会被谁看到？
inbound 走 `exceptionCaught`，outbound 只让 promise 失败，监听器里抛的异常两边都不走（[异常传播与线上故障定位](#/reliability/troubleshoot)）。

> [!TIP] 把归属写进代码注释
> 在 Handler 方法入口标一行「本方法运行在 EventLoop 线程」或「msg 的所有权在此转移，调用方不要再碰」。几个字的注释，能省掉后来者大量的排查时间。

## 三、版本与依赖

**主版本用 4.1。** 这是长期维护的生产分支，生态里绝大多数框架也锁在这上面。

**跟随上层框架，不要单独升级。** Spring WebFlux、gRPC-Java、RocketMQ、Elasticsearch 客户端都内置了 Netty，各自锁定了版本。自己在 `pom.xml` 里单独指定一个更高版本，很容易出现 `NoSuchMethodError`——因为这些框架用了 Netty 的内部 API，而内部 API 在小版本间是会变的。

```xml
<!-- 推荐：用 BOM 统一管理，避免各模块版本打架 -->
<dependencyManagement>
  <dependencies>
    <dependency>
      <groupId>io.netty</groupId>
      <artifactId>netty-bom</artifactId>
      <version>${netty.version}</version>
      <type>pom</type>
      <scope>import</scope>
    </dependency>
  </dependencies>
</dependencyManagement>
```

**native 传输要带 classifier。** `netty-transport-native-epoll` 这类模块是平台相关的，必须指定分类器，否则运行时找不到动态库：

```xml
<dependency>
  <groupId>io.netty</groupId>
  <artifactId>netty-transport-native-epoll</artifactId>
  <classifier>linux-x86_64</classifier>
</dependency>
```

而且 **Netty 不会自动回退**——写死 `EpollEventLoopGroup` 而 native 库加载失败时，启动直接抛异常。标准写法是显式判断并**把实际使用的类型打进启动日志**：

```java
boolean epoll = Epoll.isAvailable();
if (!epoll) {
    log.warn("epoll unavailable, fallback to NIO", Epoll.unavailabilityCause());
}
log.info("transport = {}", epoll ? "epoll" : "nio");
```

容器里尤其要确认这一点——很多人以为自己用上了 Epoll，实际跑的是 NIO。详见 [Native 传输](#/transport/native)。

**压测环境的 JDK 要和生产一致。** 直接内存回收、GC 行为、虚拟线程支持都随 JDK 版本变化，不一致会让压测结论失真。

## 例子：一次 read 的归属清单

排查任何一次读事件相关的问题，按这三行记录：

```text
1. 线程：NIO EventLoop 线程 nioEventLoopGroup-3-2
         → 中途有没有切到业务线程？切回来了吗？
2. 内存：ByteBuf 由 PooledByteBufAllocator 分配
         → 哪个 Handler 消费了它？有没有 retain 给异步任务？
3. 异常：解码失败 → exceptionCaught
         → 有没有被中间某个 Handler 吞掉？
```

把这三行写进排查记录，比反复加日志有效得多——它会直接告诉你该去看哪一段代码。

## 深化：把 API 用法背下来没有意义

`pipeline.addLast()` 谁都会写，`ByteBuf.release()` 谁都会调。这些是查文档就能解决的事，不构成门槛。

真正的门槛是这类判断：

- 这个 Handler 该不该加 `@Sharable`？——取决于它有没有连接级状态；
- 这个 `ByteBuf` 传给异步任务前要不要 `retain()`？——取决于所有权是否转移；
- 这个异常该关连接还是返回错误码？——取决于连接状态还可不可信；
- 写出去的消息为什么没到？——取决于你有没有监听那个 promise。

一个检验标准：**能不能说清"一次 write 从业务线程到 socket，经历了几次线程切换"**。答得出来，说明三条归属都建立起来了；答不出来，说明还停留在 API 层面。

学习顺序上也有个常见误区：**先读源码再建立整体地图**。Netty 类很多，没有骨架地图就去读源码，读完只会记住一堆类名。正确顺序是先过一遍前三个阶段，带着具体问题再去读源码（见 [源码阅读路线](#/advanced/source)）。

> [!TIP] 每学完一章，回答一个"归属"问题
> 比如学完 Pipeline 就问自己："`ctx.write()` 之后这个 msg 归谁了？"学完 ByteBuf 就问："`slice()` 出来的那块内存，原 buffer 释放后还能用吗？"答不上来就回头再看。

## 常见坑

1. **把 Netty 当 NIO 工具箱，不理解线程模型**
   现象：代码能跑，压测一上量就各种诡异问题。
   原因：没建立线程归属的概念。
   修复：先过阶段 ①。

2. **单独升级 Netty 版本**
   现象：运行时 `NoSuchMethodError`。
   原因：上层框架用了 Netty 的内部 API。
   修复：跟随框架锁定的版本，用 BOM 统一管理。

3. **native 传输没带 classifier**
   现象：本地正常，Linux 上启动报找不到库。
   原因：平台相关模块需要分类器。
   修复：按平台指定，并在启动日志打印实际类型。

4. **以为用上了 Epoll 实际是 NIO**
   现象：性能和预期有差距，但看不出原因。
   原因：`isAvailable()` 返回 false 时静默回退了。
   修复：把实际类型和不可用原因都打进日志。

5. **先读源码再建地图**
   现象：读了很多类，说不清一次请求怎么走的。
   原因：没有骨架。
   修复：先完成阶段 ①～③，带着问题读源码。

6. **压测 JDK 与生产不一致**
   现象：压测数据漂亮，上线表现差。
   原因：直接内存回收和 GC 行为随 JDK 变化。
   修复：压测环境对齐生产。

## 自测题

> [!QUESTION] 四个学习阶段的出口标准分别是什么？
> 核心阶段能画出一次 read 的线程切换与内存流转；协议阶段能算出 `lengthAdjustment` 并定位粘包；性能阶段能用火焰图和 DirectMemory 指标定位瓶颈；工程阶段能独立处理一次线上长连接集群故障。

> [!QUESTION] 贯穿全站的三条主线是什么？
> 线程归属（代码跑在哪条线程）、内存归属（ByteBuf 谁 release、所有权是否转移）、异常归属（谁能看到这个异常）。线上问题几乎都能归到这三类不清。

> [!QUESTION] 为什么不能单独升级 Netty 版本？
> Spring WebFlux、gRPC、RocketMQ 等框架内置并锁定了 Netty 版本，而且用到了内部 API，这些 API 在小版本间会变。单独升级容易出现运行时 `NoSuchMethodError`。

> [!QUESTION] 引入 native 传输要注意什么？
> 按平台指定 classifier（如 `linux-x86_64`），用 `Epoll.isAvailable()` 显式判断而不是写死，并把实际使用的传输类型和不可用原因打进启动日志——Netty 不会自动回退。

> [!QUESTION] 怎么判断自己是否真的掌握了核心？
> 看能不能说清"一次 write 从业务线程到 socket 经历了几次线程切换"。答得出来说明三条归属都建立了；答不出来说明还停留在 API 用法层面。
