#!/usr/bin/env python3
"""生成「总览与定位」2 篇 +「核心机制」5 篇。"""
from pagegen import write, fig

write(
 'overview/roadmap','基础',['Netty','学习路线','版本','Java 网络'],
 '面向资深 Java 工程师的 Netty 学习路线：先看线程模型与内存，再看协议与稳定性，最后读源码和做压测。',
 '学习路线与版本选型',
 ['Netty 的价值不在「封装了 NIO」，而在把 Reactor、内存、协议、背压与生命周期做成了可组合的抽象。',
  '资深工程师应优先搞清**线程归属、内存归属、异常归属**，API 用法反而可以查文档。',
  '版本选型看 Netty 4.1 的长期维护分支；Netty 5 的 API 变更较大，生产选型以团队依赖与官方支持为准。'],
 [
  ('## 一、四个学习阶段',
   '| 阶段 | 主题 | 验收标准 |\n| --- | --- | --- |\n'
   '| ① 核心 | Reactor / Pipeline / ByteBuf / Future | 能画出一次 read 的线程切换与内存流转 |\n'
   '| ② 协议 | 帧设计 / 编解码 / 序列化 | 能解释长度字段各参数的含义并定位粘包 |\n'
   '| ③ 性能 | 零拷贝 / 内存池 / 背压 | 能用火焰图和 DirectMemory 指标定位瓶颈 |\n'
   '| ④ 工程 | 优雅关闭 / 重连 / 故障定位 / 源码 | 能处理一次线上长连接集群故障 |'),
  ('## 二、版本与依赖',
   'Netty 4.1 是目前生产环境的主流分支，注意：\n\n'
   '- 依赖要显式声明 `netty-transport-native-epoll` 等可选模块，避免把 native 与 NIO 混用；\n'
   '- 与 Spring WebFlux、gRPC、RocketMQ 等框架集成时，以它们锁定的 Netty 版本为准，不要单独升级；\n'
   '- JDK 版本影响直接内存回收与虚拟线程等特性，压测环境要与生产一致。'),
  ('## 三、先建立三个归属问题',
   '读任何一章都先问：\n\n'
   '1. **这段代码在哪个线程执行？** EventLoop、业务线程池还是调用方线程；\n'
   '2. **这个 ByteBuf 由谁 release？** 谁创建谁释放、经过 pipeline 后所有权是否转移；\n'
   '3. **这个异常会被谁看到？** `exceptionCaught`、Future 监听器还是被吞掉。\n\n'
   'Netty 的大多数线上问题，都能归到这三类归属不清。'),
 ],
 fig([(25,60,150,48,'① 核心','Reactor / ByteBuf','b1'),(205,60,150,48,'② 协议','帧 / 编解码','b2'),
      (385,60,150,48,'③ 性能','零拷贝 / 背压','b3'),(565,60,170,48,'④ 工程','关闭 / 故障 / 源码','b5')],
     [(175,84,205,84,'l'),(355,84,385,84,'l'),(535,84,565,84,'l')],
     '图 1：四个阶段，每阶段都要能回答具体的归属问题',
     head='资深工程师学 Netty，先学结构与边界',foot='线程归属 · 内存归属 · 异常归属，是三条主线'),
 ('把 API 用法背下来没有意义',
  ['`pipeline.addLast()` 谁都会写，难的是判断 handler 该在哪个 EventLoop 执行。',
   '`ByteBuf.release()` 谁都会调，难的是确定经过 inbound/outbound 后所有权有没有变。',
   '能回答「一次 write 从业务线程到 socket 经历了几次线程切换」，才算掌握核心。'],
 ('把归属写进代码注释', '在 handler 入口标注「本方法运行在 EventLoop」或「可能来自业务线程」，能省掉大量排查时间。')),
 ['把 Netty 当 NIO 工具箱而不理解线程模型', '随意混用不同依赖的 Netty 版本', '忽略直接内存的JVM参数',
  '先读源码再建立整体地图', '压测环境与生产 JDK 不一致'],
 [('资深工程师学 Netty 应该优先掌握什么？',
   '线程归属、内存归属、异常归属；API 用法可以查文档，但这三件事决定系统是否稳定。'),
  ('四个学习阶段的验收标准是什么？',
   '核心能画出 read 的线程与内存流转；协议能解释长度字段；性能能用指标定位瓶颈；工程能处理线上故障。'),
  ('版本选型要注意什么？',
   '以 4.1 主流维护分支为基础，与 Spring WebFlux / gRPC 等框架锁定的版本保持一致，按需引入 native 传输模块。'),
  ('为什么生产与压测的 JDK 版本要一致？',
   '直接内存回收、GC 行为与网络相关实现随 JDK 变化，版本不一致会让压测结果失真。')],
 example=('一次 read 的归属清单', '''排查一次读事件时按这个顺序记：

```text
1. 线程：NIO EventLoop 线程 → 是否调用 pipeline.fireChannelRead()
2. 内存：ByteBuf 由 allocator 分配 → handler 是否 retain/release
3. 异常：解码失败 → exceptionCaught 是否被某个 handler 吞掉
```

把这三行写进排查记录，比反复打日志有效。'''),
 advanced=('从 API 到机制', '''Netty 的 API 大多围绕三个抽象组织：

- **Channel**：一次连接，归属一个 EventLoop；
- **Pipeline**：Handler 链，决定事件传播顺序和线程执行位置；
- **ByteBuf**：数据容器，引用计数决定生命周期。

看到任何新组件（如 `Http2FrameCodec`），先把它归到这三者之一，再去看它改写了哪一段行为。''')
)

write(
 'overview/position','基础',['Java 网络','NIO','Netty','Reactor','阻塞 IO'],
 'Netty 在 Java 网络栈中的位置：它替换了什么、没有替换什么，以及为什么它比手写 NIO 更适合长期维护。',
 'Netty 在 Java 网络栈中的位置',
 ['JDK NIO 提供 Selector / Channel / Buffer，但不提供线程模型、内存管理与协议栈。',
  'Netty 在 NIO 之上补了四层：事件循环、责任链、缓冲管理与编解码框架。',
  'Netty 不替你做业务线程池隔离、限流和业务状态机，这些仍是应用层的责任。'],
 [
  ('## 一、从一次请求看分层',
   '一次 TCP 请求经过：内核 socket → JDK NIO Channel → Netty Channel/Pipeline → 业务 Handler → 业务服务。\n\n'
   'Netty 解决的是中间两层：把「selector 轮询 + buffer 搬运 + 事件分发」变成可组合的抽象。'),
  ('## 二、为什么不用手写 NIO',
   '手写 NIO 在 demo 里几十行就能跑，但生产要处理：半包、粘包、selector 空轮询、连接半关闭、写缓冲水位、内存释放、线程切换、TLS Upgrade。\n\n'
   '这些恰好是 Netty 的 Core 模块已经解决并经过大规模验证的部分。'),
  ('## 三、Netty 不做什么',
   '| 不属于 Netty | 由谁负责 |\n| --- | --- |\n'
   '| 业务线程池与隔离 | 应用自己配置 |\n'
   '| 限流、熔断、降级 | Sentinel / Resilience4j / 自研 |\n'
   '| 服务发现与负载均衡 | 注册中心 / 网关 |\n'
   '| 业务状态机 | 应用代码 |\n\n'
   '> [!NOTE] 不要把 Pipeline 当业务框架\n> Handler 适合做协议和无 IO 阻塞的转换，复杂业务应尽快丢给业务线程池。'),
 ],
 fig([(25,65,135,46,'内核 socket','连接 / 收发','b1'),(185,65,135,46,'JDK NIO','Selector / Buffer','b2'),
      (345,65,135,46,'Netty Core','Pipeline / ByteBuf','b3'),(505,65,120,46,'业务 Handler','协议逻辑','b5'),
      (650,65,85,46,'业务服务','线程池','b1')],
     [(160,88,185,88,'l'),(320,88,345,88,'l'),(480,88,505,88,'l'),(625,88,650,88,'l')],
     '图 1：Netty 处于 JDK NIO 与业务逻辑之间，负责事件与数据抽象',
     head='Netty 不是替代 Java 网络编程，而是补上生产级缺失层',
     foot='它解决事件/内存/协议，不解决业务隔离与限流'),
 ('别把阻塞调用放进 EventLoop',
  ['一次数据库查询或 HTTP 调用就会阻塞整个 EventLoop，导致同线程上的所有连接延迟飙升。',
   '正确做法是 `pipeline` 中只做编解码和非阻塞转换，耗时操作提交给业务线程池。',
   '用 `DefaultEventExecutorGroup` 给指定 Handler 单独线程池，是低成本的隔离手段。'],
 ('判断该不该用 Netty', '需要长连接、自定义协议、高吞吐或低延迟时用；简单 HTTP CRUD 用 Spring MVC 更省事。')),
 ['把 Netty 当 HTTP 服务器框架替代 Spring', '在 EventLoop 里做阻塞 DB 查询', '以为 Netty 自带限流与熔断',
  '所有 Handler 共用一个业务线程池', '忽略直接内存导致的 RSS 增长'],
 [('JDK NIO 提供了什么，Netty 补了什么？',
   'JDK 提供 Selector/Channel/Buffer；Netty 补上 EventLoop 线程模型、Pipeline 责任链、ByteBuf 管理与编解码框架。'),
  ('Netty 不负责哪些事情？',
   '业务线程池隔离、限流熔断、服务发现与业务状态机，这些属于应用层。'),
  ('为什么不能在 EventLoop 里做数据库调用？',
   'EventLoop 单线程服务多个 Channel，阻塞会拖慢同线程所有连接，造成延迟飙升甚至超时雪崩。'),
  ('什么时候不该用 Netty？',
   '简单的 HTTP CRUD 服务用 Spring MVC 等高层框架更省事；Netty 适合长连接、自定义协议和高吞吐场景。')],
 example=('一次阻塞调用的延迟放大', '''假设一个 EventLoop 管理 2000 个连接，某 Handler 里做了 20 ms 的 DB 查询：

```text
该 EventLoop 上所有连接的事件处理至少延迟 20 ms
若每秒 100 次这样的调用 → 累计阻塞 2 秒/秒 → 队列无限增长
```

修复：把该 Handler 放到 `DefaultEventExecutorGroup`，或在 handler 中提交业务线程池并用 Promise 回写结果。'''),
 advanced=('从 BIO 到 Reactor 的抽象演进', '''理解 Netty 定位的最好方式，是比较三种模型：

- BIO：一连接一线程，简单但连接数受限；
- NIO：一 Selector 多线程，但事件循环、粘包、内存管理都要自己写；
- Netty：把上述能力抽象为 Channel / Pipeline / EventLoop，并通过 Handler 组合。

抽象的价值不在代码量，而在**把易错的底层细节收拢到一个经过验证的实现里**。''')
)

write(
 'core/reactor','进阶',['Reactor','EventLoop','线程模型','Netty'],
 'Reactor 线程模型与 EventLoopGroup：单线程与多线程 Reactor 的选择、线程数设置与任务投递的正确姿势。',
 'Reactor 线程模型与 EventLoopGroup',
 ['Netty 默认的 Reactor 模型是「一个 EventLoop 管多个 Channel，一个 Channel 只绑定一个 EventLoop」。',
  'Boss 组负责 accept，Worker 组负责读写；把业务逻辑塞进 Worker 会拖垮整个事件循环。',
  '线程数不是越大越好：默认 `2 × CPU 核数` 是起点，最终要以压测的 p99 延迟为准。'],
 [
  ('## 一、模型结构',
   '```java\nEventLoopGroup boss = new NioEventLoopGroup(1);\nEventLoopGroup worker = new NioEventLoopGroup(); // 默认 2*CPU\nServerBootstrap b = new ServerBootstrap();\nb.group(boss, worker).channel(NioServerSocketChannel.class);\n```\n\n'
   '一个 Channel 注册到一个 EventLoop 后，它的所有 I/O 事件都由同一个线程处理，**天然避免连接内的并发竞争**。'),
  ('## 二、线程数怎么定',
   '| 场景 | 建议起点 |\n| --- | --- |\n'
   '| 纯 IO 转发、CPU 轻 | CPU 核数 × 2 |\n'
   '| 协议编解码较重 | 按 CPU 核数，避免上下文切换 |\n'
   '| 混合业务处理 | IO 与业务线程池分离 |\n\n'
   '判断标准不是线程利用率，而是**p99 延迟与任务队列长度**。线程太多会增加切换到错误的 EventLoop 的概率。'),
  ('## 三、任务投递',
   '```java\nctx.executor().execute(() -> {...});          // 在 Channel 所属 EventLoop\nworker.submit(() -> {...});                    // 任意一个 Worker EventLoop\nchannel.eventLoop().execute(() -> {...});      // 指定 Channel 的 EventLoop\n```\n\n'
   '如果当前线程就是目标 EventLoop，Netty 会直接执行，不再入队。跨线程投递才需要队列。'),
  ('## 四、时间轮任务',
   'EventLoop 自带时间轮，适合大量短周期定时任务（心跳、超时）：\n\n'
   '```java\nctx.executor().schedule(() -> ctx.close(), 30, TimeUnit.SECONDS);\n```\n\n'
   '它比 `ScheduledThreadPoolExecutor` 更轻，但精度受事件循环阻塞影响；不能在里面做重任务。'),
 ],
 fig([(25,62,145,46,'Boss EventLoop','accept 注册','b1'),(200,62,145,46,'Worker 组','多个 EventLoop','b2'),
      (375,40,140,42,'Channel A','绑定 EL-1','b3'),(375,98,140,42,'Channel B','绑定 EL-2','b3'),
      (550,62,185,46,'业务线程池','耗时逻辑','b5')],
     [(170,85,200,85,'l'),(345,76,375,61,'l'),(345,94,375,119,'l'),(515,61,550,76,'l'),(515,119,550,94,'l')],
     '图 1：Boss / Worker 与 Channel 的线程归属，业务应尽快离开 EventLoop',
     head='一个 Channel 只属于一个 EventLoop',
     foot='IO 线程不跑业务 · 线程数看 p99 · 定时任务用时间轮'),
 ('线程归属错误是性能问题的第一嫌疑',
  ['在 EventLoop 里调用阻塞 API，会让所有共享该 EventLoop 的连接一起变慢。',
   '跨线程操作 Channel 时，使用 `eventLoop().execute()` 而不是直接调用，避免并发修改 pipeline。',
   '要统计每个 EventLoop 的任务积压，可在 `pendingTasks()` 上做采样。'],
 ('用 p99 而不是平均值调线程数', '平均值会被大量快速请求稀释，真正影响体验的是尾部延迟。')),
 ['把业务 DB 调用写在 channelRead0', 'Boss 线程数设成 CPU 核数', '线程越多越好',
  '跨线程直接操作 pipeline', '在 EventLoop 定时任务里做聚合计算'],
 [('Netty Reactor 模型中 Channel 与 EventLoop 的关系是什么？',
   '一个 Channel 注册后只绑定一个 EventLoop，其所有 I/O 事件由同一线程处理，避免连接内并发竞争。'),
  ('Boss 与 Worker 组分别负责什么？',
   'Boss 负责 accept 与注册，Worker 负责已建立连接的读写事件。'),
  ('为什么不能把数据库调用放在 EventLoop？',
   'EventLoop 单线程管理多个 Channel，阻塞会拖慢同线程所有连接，造成尾部延迟与超时雪崩。'),
  ('如何给指定 Channel 投递任务？',
   '用 `channel.eventLoop().execute()` 或 `ctx.executor().execute()`；若当前线程已是目标 EventLoop，则直接执行。')],
 example=('验证线程归属', '''在 Handler 里打印线程名：

```java
@Override
public void channelRead(ChannelHandlerContext ctx, Object msg) {
    System.out.println(Thread.currentThread().getName());
    ctx.fireChannelRead(msg);
}
```

若同一个 Channel 的日志线程名不一致，说明有跨线程直接调用了 pipeline，应改为 `eventLoop().execute()`。'''),
 advanced=('NIO 空轮询与 EventLoop 修复', '''JDK NIO Selector 曾存在空轮询导致 CPU 100% 的问题。Netty 的 `NioEventLoop` 通过统计 select 返回 0 的次数，超过阈值后重建 Selector。

理解这个修复有两个意义：

- 不要随意替换 `NioEventLoop` 的 select 逻辑；
- 若线上看到某 EventLoop 线程 CPU 长期 100%，先查是否命中了这个路径，而不是盲目加线程。''')
)

write(
 'core/pipeline','进阶',['Pipeline','Handler','责任链','inbound','outbound'],
 'ChannelPipeline 与 Handler 责任链：inbound/outbound 传播方向、Handler 共享与线程约束，以及上下文参数选择的坑。',
 'ChannelPipeline 与 Handler 责任链',
 ['Pipeline 是 Handler 的有序链表：inbound 从头传播，outbound 从尾传播。',
  '`@Sharable` 的 Handler 才能被多个 Channel 共用；有状态的 Handler 必须每个 Channel 一个实例。',
  '调用 `channel.write()` 从尾部开始 outbound，调用 `ctx.write()` 从当前 Handler 的前一个开始。'],
 [
  ('## 一、事件传播方向',
   '```java\nch.pipeline()\n   .addLast("ssl", sslHandler)\n   .addLast("frame", frameDecoder)\n   .addLast("codec", codec)\n   .addLast("biz", bizHandler);\n```\n\n'
   'inbound（read）：head → ssl → frame → codec → biz → tail\noutbound（write）：biz → codec → ssl → head → socket\n\n'
   '这也解释了为什么编解码器要放在业务 Handler 前面：读的时候先解码，写的时候后编码。'),
  ('## 二、ctx.write 与 channel.write',
   '| 调用 | 起点 | 典型用途 |\n| --- | --- | --- |\n'
   '| `ctx.write(msg)` | 当前 Handler 的前一个 | 转换后继续走后续编码 |\n'
   '| `channel.write(msg)` | Pipeline 尾部 | 从业务层发起一次完整写出 |\n\n'
   '在 encoder 里误用 `channel.write()` 会造成死循环：消息又从尾部走回自己。'),
  ('## 三、Sharable 与状态',
   '无状态 Handler 可加 `@Sharable` 复用；带 connection 级状态（如握手状态、计数器）的 Handler 不能共享。\n\n'
   '判断标准：这个 Handler 的字段是否会随一次连接变化？会变就不能共享。'),
  ('## 四、异常传播',
   '`exceptionCaught()` 默认向 tail 传播并打印日志。若某个 Handler 吞掉异常但不关闭连接，调用方可能一直等到超时。\n\n'
   '> [!CAUTION] 编解码失败必须关连接\n> 帧边界错乱后继续读，通常只会错上加错。解码失败时记录上下文并 `ctx.close()`。'),
 ],
 fig([(25,62,130,44,'head','读起点','b1'),(180,62,130,44,'ssl','inbound','b2'),
      (335,62,130,44,'frame','拆包','b3'),(490,62,130,44,'codec','解码','b5'),(645,62,90,44,'biz','业务','b1')],
     [(155,84,180,84,'l'),(310,84,335,84,'l'),(465,84,490,84,'l'),(620,84,645,84,'l')],
     '图 1：inbound 从头到尾；write 从尾到头，ssl 仍在最后一道',
     head='Pipeline 的顺序就是协议层次',
     foot='ctx.write 从当前往前 · channel.write 从尾部开始'),
 ('Handler 顺序决定语义',
  ['TLS Handler 必须最先处理读、最后处理写，因此它通常放在 inbound 头部。',
   '帧解码器必须在业务 Handler 之前；心跳响应一般放在业务之后，避免影响协议帧。',
   '动态增删 Handler 必须发生在 EventLoop 线程，否则可能与事件传播并发。'],
 ('把 Pipeline 画出来', '线上出问题时，打印 `pipeline.toString()` 并贴在工单里，能省掉大量“到底装了哪些 Handler”的争论。')),
 ['在 encoder 里调用 channel.write 造成回环', '有状态 Handler 标注 @Sharable', '编解码失败不关连接',
  '跨线程 addLast/remove', '心跳 Handler 放在帧解码器之前'],
 [('inbound 与 outbound 的传播方向分别是什么？',
   'inbound 从 head 到 tail，outbound 从 tail 到 head；因此解码器在前、编码器在后（从读的角度）。'),
  ('ctx.write 与 channel.write 的区别是什么？',
   'ctx.write 从当前 Handler 的前一个开始 outbound；channel.write 从 Pipeline 尾部开始，容易在 encoder 中造成回环。'),
  ('什么样的 Handler 才能加 @Sharable？',
   '无状态、字段不随连接变化的 Handler；有连接级状态的 Handler 必须每个 Channel 一个实例。'),
  ('解码失败后为什么应该关闭连接？',
   '帧边界已不可信，继续读只会产生更多错误帧；关连接并让客户端重连是更稳的恢复方式。')],
 example=('一次错误的 write 回环', '''业务 Handler 调 `channel.write(decodedMsg)`，而 encoder 内部又调 `channel.write(encodedBuf)`：

```text
tail → encoder → head → socket   （业务写出）
tail → encoder → head → socket   （encoder 自己又发起一次）
```

结果每条消息写两遍、CPU 翻倍。正确做法是 encoder 用 `ctx.write(encodedBuf, promise)`。'''),
 advanced=('Pipeline 的线程安全边界', '''`Pipeline` 的修改方法（`addLast`/`remove`）会检查调用线程是否为 Channel 的 EventLoop；不是则把操作包装成任务投递。

但 Handler 内部的**业务字段**不受保护：如果你在业务线程池里改 Handler 的状态，仍然会与 EventLoop 上的读写竞争。

经验规则：Handler 的字段要么是 final/不可变，要么只在 EventLoop 内访问；需要跨线程共享的状态放到 Channel.attr() 或外部并发容器。''')
)

write(
 'core/bytebuf','进阶',['ByteBuf','引用计数','直接内存','内存视图'],
 'ByteBuf 深入：readerIndex/writerIndex/capacity 三段式、派生缓冲区与引用计数，以及 release 责任的判定方法。',
 'ByteBuf 深入：引用计数与内存视图',
 ['ByteBuf 用两个指针把缓冲区分成三段：可读、可写、可扩容。',
  '`slice()`/`duplicate()` 与原 buffer 共享内存但独立索引，**引用计数仍是同一个**。',
  'Netty 4 用引用计数管理堆外内存：忘记 release 会泄漏，重复 release 会抛异常。'],
 [
  ('## 一、三段式结构',
   '```text\n0 ... readerIndex ... writerIndex ... capacity\n  可读区      可写区       可扩容区\n```\n\n'
   '`readInt()` 会推进 readerIndex；`writeInt()` 会推进 writerIndex。越界访问会抛 `IndexOutOfBoundsException`，比直接操作 byte[] 更容易定位。'),
  ('## 二、派生缓冲区',
   '| 方法 | 索引 | 引用计数 |\n| --- | --- | --- |\n'
   '| `slice()` | 独立 | 共享 |\n| `duplicate()` | 独立 | 共享 |\n'
   '| `retainedSlice()` | 独立 | +1 |\n| `copy()` | 独立 | 新 buffer |\n\n'
   '把 slice 传给异步任务后原 buffer 被 release，异步任务会读到已回收内存——这是最常见的堆外泄漏/崩溃组合。'),
  ('## 三、release 责任怎么判',
   'Netty 的 inbound 消息：被消费后由**最后一个 handler** release；SimpleChannelInboundHandler 会自动 release。\n\n'
   'outbound 消息：写入 Netty 后由 Netty 负责 release；自己 retain 过的必须配对 release。\n\n'
   '> [!WARNING] 不确定时不要猜\n> 打开 `-Dio.netty.leakDetection.level=paranoid` 跑压测，泄漏报告会指出分配位置。'),
  ('## 四、池化与分配器',
   '`PooledByteBufAllocator` 是默认选择：按 size class 分桶，减少分配与 GC 压力。\n\n'
   '小对象频繁分配用池化；长期持有、跨线程传递的大 buffer 要谨慎，池化 buffer 未释放会长期占用 Arena。'),
 ],
 fig([(25,70,180,50,'0 → readerIndex','已读区','b1'),(225,70,180,50,'reader → writer','可读区','b2'),
      (425,70,180,50,'writer → capacity','可写区','b3'),(625,70,110,50,'扩容区','必要时扩容','b5')],
     [(205,95,225,95,'l'),(405,95,425,95,'l'),(605,95,625,95,'l')],
     '图 1：ByteBuf 的三段式结构，所有读写操作都是指针移动',
     head='ByteBuf 不是 byte[] 的简单封装',
     foot='派生缓冲区共享引用计数 · release 责任必须明确'),
 ('所有权要写进方法签名',
  ['接收 ByteBuf 的方法，要么约定「消费后 release」，要么约定「调用方仍持有」。',
   '跨线程传递时 retain，接收线程处理完 release；否则原线程 release 后数据可能被回收。',
   '用 `ByteBufUtil.prettyHexDump()` 打印内容，比 toString 更有用。'],
 ('泄漏检测要分阶段跑', 'paranoid 级别开销大，适合压测窗口；生产可用 simple 或 sampling。')),
 ['忘记 release 导致堆外内存持续上涨', '重复 release 导致 IllegalReferenceCountException',
  '把 slice 传给异步任务却没 retain', '用 copy() 复制大 buffer 造成瞬时内存峰值',
  '在业务线程修改 EventLoop 持有的 ByteBuf 索引'],
 [('ByteBuf 三个索引分别是什么？',
   'readerIndex、writerIndex 和 capacity；它们把缓冲区分为已读、可读、可写与可扩容区。'),
  ('slice() 与 retainedSlice() 的区别是什么？',
   'slice 与原 buffer 共享引用计数；retainedSlice 会增加引用计数，适合跨线程/延迟消费。'),
  ('为什么忘记 release 会造成堆外内存泄漏？',
   '直接内存由 ByteBuf 引用计数控制，不被 GC 直接管理；计数不归零就不会归还分配器。'),
  ('如何定位 ByteBuf 泄漏？',
   '开启 `-Dio.netty.leakDetection.level=paranoid` 压测，报告会给出泄漏 buffer 的分配栈。')],
 example=('一次典型的异步 slice 错误', '''```java
ByteBuf frame = extractFrame(buf); // 内部 slice()
executor.submit(() -> decode(frame)); // 异步消费
return; // inbound handler 结束，原 buf 被 release
```

修复：

```java
ByteBuf frame = extractFrame(buf).retain();
executor.submit(() -> {
    try { decode(frame); } finally { frame.release(); }
});
```'''),
 advanced=('池化内存与 Arena 碎片', '''PooledByteBufAllocator 把内存切成 Arena → Chunk → Page → Subpage。小 buffer 从 Subpage 分配，大 buffer 直接占 Page/Chunk。

两个工程结论：

- 长生命周期 buffer 会长期占用 Chunk，导致「总空闲很多但分配失败」；
- `maxOrder`、`pageSize`、`tinyCacheSize` 等参数很少需要改，先确认使用模式是否合理。

出现 Direct memory OOM 时，先看泄漏报告，再看 `-XX:MaxDirectMemorySize` 与池化统计，而不是盲目调大。''')
)

write(
 'core/future-promise','进阶',['Future','Promise','异步','ChannelFuture'],
 'Netty Future/Promise：写操作的完成语义、监听器线程与失败传播，以及如何避免把异步链写成回调地狱。',
 'Future、Promise 与异步结果传递',
 ['`ChannelFuture` 表示一次 I/O 操作的结果；`Promise` 是可写的 Future，用来手工完成或失败。',
  '写操作返回成功只表示**已写入 socket 缓冲区**，不表示对端已收到。',
  '监听器默认在操作所属的 EventLoop 执行，放重任务会阻塞事件循环。'],
 [
  ('## 一、写操作的语义',
   '```java\nChannelFuture f = ctx.writeAndFlush(msg);\nf.addListener(future -> {\n    if (future.isSuccess()) { /* 已交给 socket */ }\n    else { future.cause().printStackTrace(); }\n});\n```\n\n'
   '要确认对端收到，需要应用层 ACK 或等待响应帧，不能依赖 `isSuccess()`。'),
  ('## 二、Promise 的典型用法',
   '业务线程发起请求，EventLoop 收到响应后完成 Promise：\n\n'
   '```java\nPromise<Response> p = new DefaultPromise<>(eventLoop);\nrequestMap.put(id, p);\nctx.writeAndFlush(req);\n// 收到响应：requestMap.remove(id).setSuccess(resp);\n```\n\n'
   '注意 Promise 绑定的 Executor 决定监听器执行线程；绑定到业务线程需显式指定。'),
  ('## 三、失败传播',
   '| 场景 | 处理 |\n| --- | --- |\n'
   '| 写失败 | 检查 cause，通常关闭连接 |\n'
   '| 超时 | 用 `schedule` 取消 Promise 并移除等待表 |\n'
   '| 解码失败 | 触发 `exceptionCaught`，关闭连接 |\n\n'
   '> [!CAUTION] 不要吞掉 cause\n> 只打印「write failed」而不记录 cause，线上几乎无法定位是连接重置还是缓冲区溢出。'),
  ('## 四、避免回调地狱',
   '多个异步步骤串联时，用 CompletableFuture 桥接：\n\n'
   '```java\nCompletableFuture<Resp> cf = new CompletableFuture<>();\np.addListener(f -> {\n    if (f.isSuccess()) cf.complete((Resp) f.getNow());\n    else cf.completeExceptionally(f.cause());\n});\n```\n\n'
   '把 Netty 异步边界限制在 IO 层，业务层用统一的异步抽象。'),
 ],
 fig([(25,65,145,46,'业务线程','创建 Promise','b1'),(195,65,145,46,'EventLoop','writeAndFlush','b2'),
      (365,65,145,46,'对端','处理并返回','b3'),(535,65,100,46,'EventLoop','setSuccess','b5'),
      (660,65,75,46,'业务线程','监听器','b1')],
     [(170,88,195,88,'l'),(340,88,365,88,'l'),(510,88,535,88,'l'),(635,88,660,88,'l')],
     '图 1：Promise 把 IO 完成事件传回业务线程，线程边界要显式',
     head='Future 是读结果，Promise 是写结果',
     foot='isSuccess 只代表写入 socket · 超时与 cause 必须处理'),
 ('监听器线程不是随便选的',
  ['监听器默认在 Future 关联的 EventLoop 执行；重任务会阻塞事件循环。',
   '跨线程完成 Promise 时，队列中的监听器会在 Promise 绑定的 Executor 上执行。',
   '超时任务要在 EventLoop 的时间轮里调度，避免为每个请求建定时器。'],
 ('每个等待都要有超时', '没有超时的 Promise 表等于内存泄漏；请求量一大就会 OOM。')),
 ['把 write 成功当成对端已收到', '监听器里做数据库查询', '失败时不记录 cause',
  'Promise 没有超时清理', '跨线程直接 setSuccess 而不关心监听器线程'],
 [('ChannelFuture.isSuccess() 表示什么？',
   '表示写操作已成功提交给本机的 socket 缓冲区，不表示对端已经收到或处理。'),
  ('Promise 与 Future 的区别是什么？',
   'Future 只读结果；Promise 可写，能由业务代码 setSuccess/setFailure 来完成异步结果。'),
  ('为什么监听器里不能做重任务？',
   '监听器默认运行在 Future 关联的 EventLoop 上，重任务会阻塞该线程上的所有连接。'),
  ('为什么每个等待中的请求都要有超时？',
   '没有超时清理的等待表会持续积累，最终导致内存泄漏；超时还应取消 Promise 并移除映射。')],
 example=('请求—响应超时闭环', '''```java
Promise<Response> p = new DefaultPromise<>(ctx.executor());
pending.put(seq, p);
ctx.writeAndFlush(req);
ctx.executor().schedule(() -> {
    if (pending.remove(seq, p)) {
        p.setFailure(new TimeoutException("seq=" + seq));
    }
}, 3, TimeUnit.SECONDS);
```'''),
 advanced=('取消语义与幂等', '''Netty 的 Future 取消语义较弱：`cancel()` 并不保证底层 I/O 真的停止。对超时请求，更重要的是**状态幂等**：

- 用 `pending.remove(seq, p)` 保证超时与响应只有一个生效；
- 响应迟到时如果发现已被移除，直接丢弃；
- 业务侧对同一 seq 的重复响应要幂等，避免重复扣款等副作用。

把「超时」当成业务状态机的一部分，而不是只靠 Netty 的 Future 取消。''')
)

write(
 'core/handler-lifecycle','进阶',['ChannelHandler','生命周期','handlerAdded','ChannelAttr'],
 'ChannelHandler 生命周期与上下文：handlerAdded/Removed、Channel 属性与连接级状态的安全存放方式。',
 'ChannelHandler 生命周期与上下文',
 ['Handler 的生命周期是：构造 → handlerAdded → channelRegistered → channelActive → 事件处理 → channelInactive → channelUnregistered → handlerRemoved。',
  '有状态 Handler 不能加 `@Sharable`；连接级状态应放 `Channel.attr()` 或实例字段。',
  '动态增删 Handler 必须发生在 Channel 的 EventLoop 线程。'],
 [
  ('## 一、生命周期的典型坑',
   '`handlerAdded()` 在 Handler 加入 Pipeline 时触发，此时 Channel 可能还没活跃。不要在里面假设连接已建立。\n\n'
   '`channelActive()` 才是连接可用点；`channelInactive()` 中应清理等待表、连接计数与业务资源。'),
  ('## 二、状态放哪里',
   '| 状态 | 放哪里 |\n| --- | --- |\n'
   '| 连接级（用户 ID、序列号） | `Channel.attr(AttributeKey)` |\n'
   '| Handler 内部计数器 | 非共享 Handler 的实例字段 |\n'
   '| 跨连接全局状态 | 线程安全容器 / 外部存储 |\n\n'
   '`AttributeKey` 应定义为 static final，避免每次连接创建新 key。'),
  ('## 三、动态增删 Handler',
   '```java\nctx.pipeline().addBefore("codec", "auth", new AuthHandler());\n```\n\n'
   'Netty 会自动把非 EventLoop 线程的调用包装成任务。但如果紧接着依赖新 Handler 已生效，就会踩到异步时序——应把后续逻辑放进 `handlerAdded()` 或 `channelActive()`。'),
  ('## 四、编码器与 Sharable',
   '很多编码器（如 `StringEncoder`）无状态，可共享；但一旦内部缓存了连接级状态（如压缩上下文、序号），就必须改成非共享。\n\n'
   '判断方法：两个 Channel 同时使用这个 Handler，字段会不会互相影响？会就不能共享。'),
 ],
 fig([(25,72,125,44,'构造','new Handler','b1'),(170,72,125,44,'handlerAdded','加入 Pipeline','b2'),
      (315,72,125,44,'channelActive','连接可用','b3'),(460,72,125,44,'事件处理','read/write','b5'),
      (605,72,130,44,'inactive/removed','清理资源','b1')],
     [(150,94,170,94,'l'),(295,94,315,94,'l'),(440,94,460,94,'l'),(585,94,605,94,'l')],
     '图 1：Handler 生命周期，资源清理点往往比初始化点更容易出错',
     head='生命周期决定状态该放哪里',
     foot='连接级状态放 Channel.attr · 清理放在 inactive/removed'),
 ('init 与 active 的区别',
  ['`handlerAdded()` 只说明加入 pipeline，`channelActive()` 才说明连接就绪。',
   '重连场景下同一个 Handler 可能经历多次 active/inactive，状态必须能重置。',
   '在 `handlerRemoved()` 中释放 Handler 自己持有的资源，但不要 release 不属于它的 ByteBuf。'],
 ('把状态键定义成常量', '每次 `AttributeKey.valueOf("uid")` 新建 key 会造成状态丢失，务必 static final。')),
 ['在 handlerAdded 里发起需要连接可用性的操作', '有状态 Handler 加 @Sharable',
  'AttributeKey 每次连接新建', 'channelInactive 不清等待表', '动态 addLast 后立刻假设已生效'],
 [('Handler 生命周期中连接可用是在哪个回调？',
   'channelActive；handlerAdded 只表示 Handler 已加入 Pipeline。'),
  ('连接级状态应该放在哪里？',
   'Channel.attr(AttributeKey)，key 定义为 static final；或放在非共享 Handler 的实例字段。'),
  ('有状态 Handler 能加 @Sharable 吗？',
   '不能。多个 Channel 共享时会互相污染状态。'),
  ('动态增删 Handler 有什么时序坑？',
   '非 EventLoop 线程调用会被包装成任务；紧接着依赖新 Handler 生效会踩到异步时序，应把逻辑放到生命周期回调里。')],
 example=('连接维度的用户标识', '''```java
private static final AttributeKey<Long> USER_ID =
        AttributeKey.valueOf("userId");

ctx.channel().attr(USER_ID).set(userId);

@Override
public void channelInactive(ChannelHandlerContext ctx) {
    waiting.remove(ctx.channel().attr(USER_ID).get());
}
```'''),
 advanced=('Handler 状态与内存泄漏', '''连接关闭后，Handler 实例可能被 Pipeline 移除，但如果它仍被外部集合引用（例如 `Map<Channel, Handler>`），就不会被回收。

Netty 推荐把状态挂在 Channel 上，正是因为 Channel 关闭时其 attr 会随对象一起释放。若必须维护外部映射，要在 `channelInactive()` 中显式 remove，且用 `Channel` 而非业务 ID 作为 key 的一部分，避免 ID 复用导致状态串台。''')
)

print('overview + core done')
