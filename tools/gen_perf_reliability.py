#!/usr/bin/env python3
"""生成「性能与内存」4 篇 +「稳定性工程」3 篇。"""
from pagegen import write, fig

write(
 'perf/zero-copy','进阶',['零拷贝','CompositeByteBuf','sendfile','DefaultFileRegion'],
 'Netty 零拷贝的三种形态：CompositeByteBuf 合并视图、DefaultFileRegion 的 sendfile、以及为什么「零拷贝」不等于「没有内存拷贝」。',
 '零拷贝与 CompositeByteBuf',
 ['零拷贝减少的是**内核态与用户态之间的数据拷贝**，不代表完全没有复制。',
  'CompositeByteBuf 把多个 buffer 组成一个逻辑视图，适合拼包头 + 包体。',
  'DefaultFileRegion 用 sendfile 直接把文件发送到 socket，适合大文件传输。'],
 [
  ('## 一、三种零拷贝',
   '| 手段 | 解决什么 | 限制 |\n| --- | --- | --- |\n'
   '| `CompositeByteBuf` | 合并多个 buffer，不做物理拼接 | 组件需正确释放 |\n'
   '| `DefaultFileRegion` | 文件直接发到 socket | 需要传输层支持 |\n'
   '| `ByteBuf.slice()` | 共享底层内存 | 引用计数共享 |\n\n'
   '普通 `writeBytes()` 会把数据从堆内拷到堆外；零拷贝尽量让数据留在原地。'),
  ('## 二、CompositeByteBuf 示例',
   '```java\nCompositeByteBuf buf = alloc.compositeBuffer();\nbuf.addComponent(true, header);\nbuf.addComponent(true, body);\nctx.writeAndFlush(buf);   // Netty 负责 release\n```\n\n'
   '`addComponent(true, ...)` 的第一个参数表示增加写指针。忘记它会让数据不可读。'),
  ('## 三、文件传输',
   '```java\nDefaultFileRegion region = new DefaultFileRegion(file, 0, file.length());\nctx.write(region, ctx.newPromise());\n```\n\n'
   'sendfile 避免把文件内容读进堆外内存；对大文件效果显著。若必须做 TLS，数据需要加密，sendfile 优势会下降。'),
  ('## 四、别为了零拷贝牺牲可维护性',
   '零拷贝带来的引用计数复杂度很高：组件 buffer 的释放时机、跨线程传递、异常路径都要处理。\n\n'
   '> [!TIP] 先量再优化\n> 用火焰图确认 `writeBytes` 占比后再改；多数业务瓶颈在协议设计和业务处理，不在这一步拷贝。'),
 ],
 fig([(25,70,140,46,'header ByteBuf','包头','b1'),(190,70,140,46,'body ByteBuf','包体','b2'),
      (355,70,160,46,'CompositeByteBuf','逻辑视图','b3'),(540,70,100,46,'Socket','一次写出','b5'),
      (665,70,70,46,'对端','接收','b1')],
     [(165,93,190,93,'l'),(330,93,355,93,'l'),(515,93,540,93,'l'),(640,93,665,93,'l')],
     '图 1：CompositeByteBuf 把多段内存拼成逻辑视图，避免物理合并',
     head='零拷贝是「少搬一次」，不是「不分配」',
     foot='引用计数更复杂 · sendfile 受 TLS 影响 · 先量后改'),
 ('零拷贝的隐藏成本',
  ['CompositeByteBuf 的组件生命周期独立，release 主 buffer 会连带 release 组件。',
   '跨线程传递 CompositeByteBuf 需要整体 retain，而不是只 retain 某个组件。',
   '过多小组件会增加 gather write 的 syscall 复杂度，组件数量也要控制。'],
 ('大文件与小消息不同', 'sendfile 适合文件；小消息更适合批量写与合理帧大小，别生搬硬套。')),
 ['把 slice 当独立 buffer 管理引用计数', 'addComponent 忘加写指针', 'TLS 场景仍期待 sendfile 收益',
  '为了零拷贝到处 retain/release', '不确认瓶颈就重写数据路径'],
 [('Netty 的零拷贝主要包括哪些？',
   'CompositeByteBuf 合并视图、slice/duplicate 共享内存、DefaultFileRegion 使用 sendfile。'),
  ('CompositeByteBuf 的 addComponent(true, buf) 中 true 表示什么？',
   '增加写指针；忘记会导致加入的组件不可读。'),
  ('为什么 TLS 场景 sendfile 收益下降？',
   '数据需要加密，无法完全绕过用户态；仍需读取并处理文件内容。'),
  ('零拷贝为什么增加引用计数复杂度？',
   '组件 buffer 与主 buffer 共享内存但生命周期独立，跨线程与异常路径都要正确 retain/release。')],
 example=('一次性写请求', '''```java
ByteBuf header = alloc.buffer(16);
header.writeInt(seq).writeLong(timestamp);
ByteBuf body = encodedBody;              // 已 retain 给本次写出

CompositeByteBuf out = alloc.compositeBuffer(2);
out.addComponent(true, header);
out.addComponent(true, body);
ctx.writeAndFlush(out);                 // 成功后 Netty release out 及组件
```'''),
 advanced=('gather write 的系统调用开销', '''CompositeByteBuf 让 Netty 使用 gathering write（writev），一次 syscall 写多个 buffer。但内核仍需遍历每个 iovec：

- 组件太多（例如上千个）会增加内核开销；
- 每组件很小时，合成一个较大的连续 buffer 反而更快。

经验阈值通过基准测试确定，不要假定「组件越多越零拷贝越好」。''')
)

write(
 'perf/memory','进阶',['内存池','泄漏检测','直接内存','MaxDirectMemorySize'],
 'ByteBuf 内存池与泄漏检测：PooledByteBufAllocator 的结构、泄漏级别选择、直接内存与 JVM 参数的关系。',
 '内存池、泄漏检测与直接内存',
 ['直接内存不受 GC 直接管理，引用计数归零才会归还分配器。',
  '`MaxDirectMemorySize` 限制的是 JVM 直接内存总量，池化后仍可能因为泄漏而耗尽。',
  '泄漏检测级别越高越准，开销也越大；生产建议 simple/sampling，压测用 paranoid。'],
 [
  ('## 一、池化分配器',
   'Netty 默认使用 `PooledByteBufAllocator`：Arena → Chunk → Page → Subpage 分层，按 size class 复用 buffer。\n\n'
   '收益：减少分配与 GC 压力；代价：未释放的 buffer 会长期占用 Arena。'),
  ('## 二、泄漏检测',
   '```bash\n-Dio.netty.leakDetection.level=paranoid\n```\n\n'
   '| 级别 | 用途 |\n| --- | --- |\n'
   '| disabled | 关闭 |\n'
   '| simple | 生产抽样，开销低 |\n'
   '| advanced | 定位阶段 |\n'
   '| paranoid | 压测，开销最高 |\n\n'
   '报告会给出泄漏 buffer 的分配栈，通常能直接定位到忘记 release 的分支。'),
  ('## 三、直接内存参数',
   '```bash\n-XX:MaxDirectMemorySize=2g\n```\n\n'
   '如果不设置，默认与堆最大值相关。容器环境还要考虑 cgroup 限制：JVM 看到的内存可能大于容器限额，导致被 OOM Killer 杀掉。'),
  ('## 四、堆内还是堆外',
   '| 场景 | 建议 |\n| --- | --- |\n'
   '| 高频短生命周期 | 池化堆外 |\n'
   '| 小对象且生命周期短 | 堆内 Unpooled 也可 |\n'
   '| 需要直接传给 native/sendfile | 堆外 |\n\n'
   '> [!CAUTION] 不要混用分配器\n> 不同分配器创建的 buffer 释放路径不同；跨组件传递时约定清楚。'),
 ],
 fig([(25,68,130,46,'请求到达','分配 ByteBuf','b1'),(180,68,130,46,'PooledAllocator','Arena/Chunk','b2'),
      (335,68,130,46,'业务处理','retain/release','b3'),(490,68,100,46,'引用计数=0','归还池','b5'),
      (615,68,120,46,'泄漏','计数>0','b1')],
     [(155,91,180,91,'l'),(310,91,335,91,'l'),(465,91,490,91,'l'),(590,91,615,91,'l')],
     '图 1：池化内存的闭环，引用计数不归零就不会回到 Arena',
     head='直接内存问题通常不是「内存不够」而是「没还回来」',
     foot='先查泄漏报告 · 再看 MaxDirectMemorySize · 最后看容器限制'),
 ('排查顺序别反了',
  ['RSS 持续上涨时，先看 Netty 泄漏日志，再怀疑 JVM 参数。',
   '增加 -XX:MaxDirectMemorySize 只能延后 OOM，不能修复泄漏。',
   '把 DirectMemory 使用量做成指标，与 QPS 和连接数一起看。'],
 ('池化参数通常不用调', '先修正使用模式，再考虑 maxOrder/pageSize 等参数。')),
 ['把泄漏检测长期设成 paranoid', '只调大 MaxDirectMemorySize 不查泄漏',
  '容器里不设堆外内存上限', '混用 Unpooled 与 Pooled buffer 且释放路径不清',
  '跨线程传递 buffer 不 retain'],
 [('直接内存为什么需要引用计数？',
   '它不受 GC 直接管理；ByteBuf 引用计数归零才归还分配器，否则会持续占用直到进程结束。'),
  ('泄漏检测各级别怎么选？',
   '生产可用 simple/sampling，定位用 advanced，压测用 paranoid；级别越高开销越大。'),
  ('为什么调大 MaxDirectMemorySize 不能解决泄漏？',
   '它只扩大可用上限，未释放的 buffer 仍不会归还，最终还是会耗尽。'),
  ('容器环境要注意什么？',
   '检查 cgroup 内存限制与 JVM 感知值；堆内、堆外、线程栈和元空间之和不能超限额。')],
 example=('定位一个泄漏分支', '''泄漏报告类似：

```text
LEAK: ByteBuf.release() was not called before it's garbage-collected.
Recent access records:
  at io.netty.buffer.PooledByteBufAllocator.newDirectBuffer(...)
  at com.example.codec.FrameDecoder.decode(FrameDecoder.java:42)
```

打开 `FrameDecoder.java:42`，检查是否有一个 `return` 分支在 `retain()` 之后没有 release。'''),
 advanced=('Arena 与碎片', '''PooledByteBufAllocator 按线程本地 Arena 分配，减少锁竞争。但线程频繁创建销毁时，Arena 可能随线程退出才释放。

两个现象：

- 流量高峰后 DirectMemory 不回落，但泄漏检测无报告：可能是 Arena 缓存；
- 分配失败但统计显示空闲很多：size class 不匹配导致碎片。

处理方式是调整线程模型与 buffer 大小分布，而不是盲目扩容。''')
)

write(
 'perf/backpressure','进阶',['背压','水位线','写缓冲','AUTO_READ'],
 '写缓冲、高低水位线与 AUTO_READ：如何防止慢消费者把内存打满，以及为什么「停止读取」比「无限排队」更安全。',
 '写缓冲、水位线与背压',
 ['Netty 为每个 Channel 维护写缓冲队列；写速度快于网络发送时会积压。',
  '高低水位线通过 `channelWritabilityChanged()` 通知业务，而不是自动阻塞写入。',
  'AUTO_READ=false 可在读侧限流，但恢复读取要显式调用 `read()`。'],
 [
  ('## 一、写缓冲的堆积',
   '```java\nch.config().setWriteBufferHighWaterMark(64 * 1024);\nch.config().setWriteBufferLowWaterMark(32 * 1024);\n```\n\n'
   '超过高水位时 `channel.isWritable()` 变 false；低于低水位时恢复。中间留差值是为了避免状态反复抖动。'),
  ('## 二、业务要自己响应',
   '```java\n@Override\npublic void channelWritabilityChanged(ChannelHandlerContext ctx) {\n    if (ctx.channel().isWritable()) flushPending();\n    else pauseProducing();\n}\n```\n\n'
   'Netty 不会替你停止生产。忽略 writable 状态，队列会一直涨到 OOM。'),
  ('## 三、读侧限流',
   '```java\nch.config().setAutoRead(false);\n// 处理完一批后 ch.read();\n```\n\n'
   '适合消费速度不稳定的场景。要注意：关闭 AUTO_READ 后必须确保有地方重新调用 read()，否则连接会「假死」。'),
  ('## 四、评测指标',
   '关注三个指标：写缓冲字节数、writable=false 持续时间、事件循环任务队列长度。\n\n'
   '> [!NOTE] 背压不是限流\n> 背压保护自身内存；限流保护下游服务。两者都要做，但位置不同。'),
 ],
 fig([(25,70,135,46,'生产者','业务写消息','b1'),(185,70,135,46,'写缓冲','队列积压','b2'),
      (345,70,140,46,'高水位','isWritable=false','b3'),(510,70,110,46,'业务暂停','等待恢复','b5'),
      (645,70,90,46,'Socket','实际发送','b1')],
     [(160,93,185,93,'l'),(320,93,345,93,'l'),(485,93,510,93,'l')],
     '图 1：写缓冲达到高水位后，业务必须主动降速',
     head='背压的核心是把「慢」传递到生产者',
     foot='高低水位留差值 · AUTO_READ 要显式恢复 · 指标要监控'),
 ('水位线的取值',
  ['高水位太低会频繁 false，导致生产反复停顿；太高则内存峰值大。',
   '按「单次突发量 × 可接受时长」估算，再用压测校准。',
   '多 Channel 共享的 EventLoop 也要看整体任务队列，不能只看单连接。'],
 ('区分写失败与背压', '写失败是连接问题；writable=false 是速度问题。处理路径不同。')),
 ['忽略 channelWritabilityChanged', '高水位与低水位设成相同值',
  '关闭 AUTO_READ 后忘记 read()', '用 Thread.sleep 做背压', '把背压当成限流用'],
 [('高低水位线的作用是什么？',
   '超过高水位时 isWritable 变 false，低于低水位恢复；通知业务调整生产速度，差值避免震荡。'),
  ('Netty 会自动阻塞写入吗？',
   '不会。它只改变 Channel 的可写状态，业务必须监听 channelWritabilityChanged 并主动降速。'),
  ('AUTO_READ=false 后要注意什么？',
   '必须确保有逻辑重新调用 read()，否则连接不再读取事件，表现为假死。'),
  ('背压与限流的区别是什么？',
   '背压保护自身内存与队列；限流保护下游服务容量，两者作用位置不同。')],
 example=('暂停与恢复生产', '''```java
private final Queue<ByteBuf> pending = new ArrayDeque<>();

@Override
public void channelWritabilityChanged(ChannelHandlerContext ctx) {
    if (ctx.channel().isWritable()) {
        while (!pending.isEmpty() && ctx.channel().isWritable()) {
            ctx.write(pending.poll());
        }
        ctx.flush();
    }
}
```'''),
 advanced=('跨 Channel 的全局背压', '''单 Channel 水位线只能保护该连接。若一个慢消费者占用大量 EventLoop 时间，同线程其他连接也会受影响。

更完整的方案：

- 在事件循环维度统计任务队列长度；
- 对慢连接做分级：暂停读 → 丢弃低优先级消息 → 断开；
- 关键业务使用独立 EventLoopGroup 隔离。

背压策略要可观测：记录触发次数、持续时间和恢复时间，便于复盘。''')
)

write(
 'perf/benchmark','进阶',['基准测试','火焰图','p99','瓶颈定位'],
 'Netty 性能瓶颈定位：区分 CPU、 syscall、锁竞争与 GC，使用 async-profiler 与正确压测方法得到可信数据。',
 '性能瓶颈定位与基准测试',
 ['压测前先固定机器、JDK、参数与数据量；否则结果不可比较。',
  '「QPS 上不去」要先分清是 CPU 打满、syscall 多、锁竞争还是下游慢。',
  '延迟看 p99/p999，平均值会掩盖尾部问题。'],
 [
  ('## 一、压测的三条纪律',
   '- 预热足够时间，让 JIT 与内存池进入稳定状态；\n'
   '- 施压端与服务端分离，避免互相抢 CPU；\n'
   '- 记录每次测试的配置快照（JDK、参数、Netty 版本、连接数）。'),
  ('## 二、看哪些指标',
   '| 指标 | 说明异常 |\n| --- | --- |\n'
   '| CPU 用户态高 | 编解码或业务逻辑重 |\n'
   '| CPU 内核态高 | syscall / 上下文切换多 |\n'
   '| p99 高但 CPU 低 | 锁竞争、下游阻塞或 GC 停顿 |\n'
   '| DirectMemory 涨 | 泄漏或缓冲积压 |\n\n'
   '先用 `top -H` 找到热点线程，再用 async-profiler 抓栈。'),
  ('## 三、火焰图怎么用',
   '在 EventLoop 线程火焰图中，如果大量栈停在 `NativeMethodAccessorImpl` 或 `writeBytes`，说明拷贝/反射是热点。\n\n'
   '如果停在 `Unsafe.park`，多为锁等待或 Future 阻塞，需检查是否有业务阻塞 EventLoop。'),
  ('## 四、不要把压测当调优',
   '> [!TIP] 每次只改一个变量\n> 同时改线程数、缓冲大小和批大小，结果无法归因。用固定基线逐项对比。\n\n'
   '吞吐量与延迟常常互相矛盾：批量写提高吞吐但增加延迟。要明确 SLO 再优化。'),
 ],
 fig([(25,70,140,46,'压测设计','预热 / 固定配置','b1'),(190,70,140,46,'指标采集','CPU / p99 / 队列','b2'),
      (355,70,140,46,'线程定位','top -H','b3'),(520,70,100,46,'火焰图','async-profiler','b5'),
      (645,70,90,46,'单点改动','逐项验证','b1')],
     [(165,93,190,93,'l'),(330,93,355,93,'l'),(495,93,520,93,'l'),(620,93,645,93,'l')],
     '图 1：从指标到火焰图再到单点改动的定位闭环',
     head='没有基线的优化就是猜测',
     foot='CPU 用户态 vs 内核态 · p99 · DirectMemory · 每次只改一项'),
 ('区分连接数与消息量',
  ['1 万连接每 10 秒一条消息，和 100 连接每毫秒一条消息，瓶颈完全不同。',
   '长连接场景关注内存与心跳开销；短连接场景关注 accept 与端口消耗。',
   '压测脚本要能同时报告连接数、QPS、消息大小分布。'],
 ('可复现比漂亮数字重要', '记录配置与版本，让同事能复现你的结果。')),
 ['施压端和服务端同机', '没有预热直接取数', '同时改多个参数', '只看平均延迟',
  '用压测环境的 JDK 与生产不一致'],
 [('压测前要固定哪些条件？',
   '机器、JDK、JVM 参数、Netty 版本、连接数与消息大小分布，并做足够预热。'),
  ('CPU 内核态高通常说明什么？',
   'syscall 或上下文切换多；用户态高则更可能是编解码或业务逻辑。'),
  ('为什么延迟要看 p99 而不是平均值？',
   '平均值会被大量快速请求稀释，尾部延迟才决定用户体验与超时率。'),
  ('为什么每次只改一个变量？',
   '同时改多个参数无法归因效果，容易得出错误结论。')],
 example=('一次定位记录', '''```text
基线：1000 长连接，64B 消息，QPS 5 万，p99 8ms
现象：QPS 到 8 万后 p99 升到 80ms，CPU 70% 用户态

top -H：EventLoop 线程 CPU 均衡
火焰图：35% 在 JSON 序列化，20% 在 ByteBuf.writeBytes

结论：先优化序列化与批量写，不动线程数
```'''),
 advanced=('微基准的陷阱', '''JMH 测 Bean 序列化很快，不代表线上更快：线上还有帧边界、线程切换、socket 缓冲与网络 RTT。

Netty 性能结论应来自**端到端压测**，微基准只用来解释火焰图中已发现的热点。否则容易出现「局部优化 10%，整体无变化」的结果。''')
)

write(
 'reliability/shutdown','进阶',['优雅关闭','shutdownGracefully','资源回收','滚动发布'],
 'Netty 优雅关闭：shutdownGracefully 的 quiet period 与 timeout、停止接受新连接、等待在途请求与 Kubernetes 预停钩子。',
 '优雅关闭与资源回收',
 ['直接 `close()` 会立即断开连接，在途请求可能失败；优雅关闭先停止 accept，再等在途完成。',
  '`shutdownGracefully(quietPeriod, timeout, unit)` 的两个时间分别控制「静默期」与「最长等待」。',
  '容器环境要在 preStop 中把服务从注册中心摘除后，再触发优雅关闭。'],
 [
  ('## 一、正确顺序',
   '```java\nboss.shutdownGracefully(2, 15, TimeUnit.SECONDS);\nworker.shutdownGracefully(2, 15, TimeUnit.SECONDS);\n```\n\n'
   'Netty 会先停止接受新连接，等待 quiet period 内没有新任务，再在 timeout 内逐步关闭。'),
  ('## 二、在途请求怎么等',
   'Netty 不知道哪些连接上有业务请求。应用层要维护在途计数器：\n\n'
   '- 请求进入时 +1，完成或超时时 -1；\n'
   '- 收到关闭信号后拒绝新请求；\n'
   '- 在途归零后再关闭 EventLoopGroup。'),
  ('## 三、容器场景',
   '```text\npreStop: 摘流量 → sleep 5s → 触发优雅关闭 → 等待 connection 归零\nterminationGracePeriodSeconds > 优雅关闭 timeout\n```\n\n'
   '若直接杀进程，TCP 连接会 RST，客户端看到的是连接重置而不是有序关闭。'),
  ('## 四、资源清理清单',
   '- 等待表 / 连接池 / 业务线程池；\n'
   '- Channel.attr 中持有的业务对象；\n'
   '- 与外部系统（注册中心、配置中心）的心跳。\n\n'
   '> [!CAUTION] 关闭顺序\n> 先摘流量，再停业务，最后停 EventLoop；反过来会丢请求。'),
 ],
 fig([(25,70,135,46,'收到停服信号','SIGTERM','b1'),(185,70,135,46,'摘流量','注册中心','b2'),
      (345,70,140,46,'拒绝新请求','等待在途归零','b3'),(510,70,100,46,'graceful','quiet + timeout','b5'),
      (635,70,100,46,'进程退出','连接有序关闭','b1')],
     [(160,93,185,93,'l'),(320,93,345,93,'l'),(485,93,510,93,'l'),(610,93,635,93,'l')],
     '图 1：优雅关闭的顺序，先对外摘流量再对内容错',
     head='优雅关闭是协议问题，也是发布流程问题',
     foot='preStop · 在途计数 · quiet period · timeout'),
 ('时间参数怎么取',
  ['quiet period 略大于客户端重试间隔，避免误判；常见 1～5 秒。',
   'timeout 取业务 P99 处理时间的 2～3 倍，但要小于容器 terminationGracePeriod。',
   '超时后仍未完成的连接会被强制关闭，要在日志中明确记录。'],
 ('幂等是前提', '在途请求可能重试，业务侧必须幂等，否则优雅关闭只是「更礼貌地重复处理」。')),
 ['先停 EventLoop 再摘流量', '没有在途计数直接关 group',
  'terminationGracePeriod 小于关闭 timeout', '客户端重试间隔大于 quiet period',
  '关闭时不清理等待表'],
 [('shutdownGracefully 的两个时间参数是什么？',
   'quiet period 是静默期，timeout 是最长等待时间；超过 timeout 会强制关闭剩余连接。'),
  ('为什么 Netty 不知道在途业务请求？',
   'Netty 只看到 IO 事件；业务请求边界由应用层定义，需在应用层维护在途计数。'),
  ('容器 preStop 应该做什么？',
   '先从注册中心摘除流量并等待生效，再触发优雅关闭，确保没有新请求进入。'),
  ('为什么关闭顺序很重要？',
   '先停 EventLoop 会让新请求直接失败；正确顺序是摘流量、拒绝新请求、等在途完成、再停 IO。')],
 example=('在途计数骨架', '''```java
AtomicInteger inflight = new AtomicInteger();

void onRequest() {
    if (closing) { reject(); return; }
    inflight.incrementAndGet();
}

void onDone() {
    if (inflight.decrementAndGet() == 0 && closing) {
        boss.shutdownGracefully(2, 15, TimeUnit.SECONDS);
    }
}
```'''),
 advanced=('半关闭与 TCP FIN', '''TCP 是双工的，FIN 只关闭一个方向。`Channel.close()` 会同时关闭读写；若想「不再写但继续读响应」，可用 `ctx.channel().shutdownOutput()`（部分传输支持）。

这在优雅关闭中很有用：先停止发送新请求，继续读完在途响应，再完全关闭。日志中要记录 FIN 与 RST 的区别，RST 通常意味着异常路径。''')
)

write(
 'reliability/heartbeat','进阶',['心跳','IdleStateHandler','重连','连接管理'],
 '心跳、重连与连接管理：IdleStateHandler 的三种空闲状态、应用层 ACK 与指数退避，避免心跳风暴与惊群。',
 '心跳、重连与连接管理',
 ['TCP keepalive 默认小时级，不能替代应用层心跳。',
  '`IdleStateHandler` 只报告空闲，不会替你发心跳或断连接。',
  '重连必须指数退避加抖动，否则大量客户端同时恢复会打垮服务端。'],
 [
  ('## 一、IdleStateHandler 三种状态',
   '```java\nch.pipeline().addLast(new IdleStateHandler(30, 20, 0, TimeUnit.SECONDS));\n```\n\n'
   '- readerIdle：多久没读到数据；\n'
   '- writerIdle：多久没写数据；\n'
   '- allIdle：两者都空闲。\n\n'
   '收到 `IdleStateEvent` 后在 `userEventTriggered()` 中发心跳或关闭连接。'),
  ('## 二、心跳要等 ACK',
   '只发不等响应的心跳无法发现「单向不通」。心跳帧应带序号，服务端回 ACK，客户端超时未收到则断线重连。\n\n'
   '> [!NOTE] 心跳间隔\n> 要小于 NAT / 防火墙会话超时，一般 15～60 秒；过短会增加带宽与电量消耗。'),
  ('## 三、重连策略',
   '```text\ndelay = min(maxDelay, base * 2^attempt) + random(0, jitter)\n```\n\n'
   '固定间隔重连会造成惊群；加抖动后客户端恢复时间分散，服务端更容易承受。'),
  ('## 四、连接状态机',
   '把连接管理成显式状态：CONNECTING → AUTHENTICATED → ACTIVE → RECONNECTING → CLOSED。\n\n'
   '每个状态允许的 Operation 不同，例如 CONNECTING 时不能发送业务请求。'),
 ],
 fig([(25,70,135,46,'ACTIVE','正常收发','b1'),(185,70,135,46,'IdleState','空闲超时','b2'),
      (345,70,140,46,'发心跳','带序号','b3'),(510,70,100,46,'等 ACK','超时判定','b5'),
      (635,70,100,46,'重连','退避+抖动','b1')],
     [(160,93,185,93,'l'),(320,93,345,93,'l'),(485,93,510,93,'l'),(610,93,635,93,'l')],
     '图 1：心跳—超时—重连的状态闭环',
     head='心跳是协议行为，重连是状态机行为',
     foot='Idle 只报告 · ACK 才确认 · 退避加抖动'),
 ('心跳风暴',
  ['服务端重启后所有客户端同时重连，容易形成流量洪峰；抖动是必需项。',
   '心跳失败不要无限重试，达到阈值后进入长退避并告警。',
   '心跳帧尽量小，且不要触发业务指标统计。'],
 ('把心跳与业务保活分开', '业务层的「用户在线状态」应基于最近业务消息，而不是仅凭心跳。')),
 ['只依赖 TCP keepalive', '心跳不等 ACK', '固定 1 秒重连', '重连没有上限',
  'IdleStateHandler 触发后直接 close 而不发心跳'],
 [('IdleStateHandler 的作用是什么？',
   '检测读/写/总空闲并触发 IdleStateEvent；它不会自动发心跳或关闭连接。'),
  ('为什么心跳要等 ACK？',
   '只发不等无法发现单向不通或对端进程假死；带序号的 ACK 才能确认链路双向可用。'),
  ('重连为什么要指数退避加抖动？',
   '避免大量客户端同时恢复形成惊群；抖动把恢复时间分散，降低服务端瞬时压力。'),
  ('心跳间隔如何取？',
   '小于 NAT/防火墙会话超时，常见 15～60 秒；过短会增加带宽与电量消耗。')],
 example=('userEventTriggered 骨架', '''```java
@Override
public void userEventTriggered(ChannelHandlerContext ctx, Object evt) {
    if (evt instanceof IdleStateEvent) {
        IdleState state = ((IdleStateEvent) evt).state();
        if (state == IdleState.READER_IDLE) {
            if (missedHeartbeat.incrementAndGet() >= 3) {
                ctx.close(); return;
            }
        }
        ctx.writeAndFlush(new Ping(seq.incrementAndGet()));
    } else {
        ctx.fireUserEventTriggered(evt);
    }
}
```'''),
 advanced=('半开连接与 NAT', '''NAT 映射超时后，客户端与服务端都认为自己仍有连接，但实际路径已断。此时心跳会持续写到「黑洞」，直到内核缓冲满。

对策：

- 心跳超时后主动 close，不要等 write 失败；
- 监控「最后一条业务消息时间」与「最后心跳 ACK 时间」两个指标；
- 移动端从后台恢复时强制重连，不依赖旧连接。''')
)

write(
 'reliability/troubleshoot','进阶',['异常传播','exceptionCaught','故障定位','日志'],
 '异常传播与线上故障定位：exceptionCaught 的处理边界、日志上下文与常见故障模式对照表。',
 '异常传播与线上故障定位',
 ['异常沿 Pipeline 向 tail 传播；某个 Handler 吞掉异常会导致上层永远等不到失败。',
  '日志必须包含连接标识、帧序号、对端地址与最新状态，否则多连接并发时无法定位。',
  '线上大多数 Netty 故障可归为：连接泄漏、写缓冲积压、EventLoop 阻塞、解码错位。'],
 [
  ('## 一、异常传播路径',
   '```java\n@Override\npublic void exceptionCaught(ChannelHandlerContext ctx, Throwable cause) {\n    log.warn("conn={} remote={} seq={}", connId(ctx), ctx.channel().remoteAddress(), seq, cause);\n    ctx.close();   // 不确定能否恢复时关闭\n}\n```\n\n'
   '如果某个 Handler 捕获异常后不调用 `ctx.fireExceptionCaught()`，后续 Handler 与业务 Future 都不会感知。'),
  ('## 二、四类故障对照',
   '| 现象 | 先查 |\n| --- | --- |\n'
   '| 连接数持续涨 | 关闭路径、等待表泄漏 |\n'
   '| p99 突然升高 | EventLoop 阻塞、GC 停顿 |\n'
   '| writable=false 持续 | 慢消费者、下游阻塞 |\n'
   '| 解码异常频发 | 帧格式不一致、长度字段错误 |\n\n'
   '先看指标，再抓日志，最后才改代码。'),
  ('## 三、日志上下文',
   '每条日志至少带：`channel.id()`、对端地址、协议 seq、当前状态。\n\n'
   '用 MDC 把 connId 放进线程上下文，但注意 EventLoop 线程被多个 Channel 共享，必须在每次事件处理时重新设置。'),
  ('## 四、故障演练',
   '定期模拟：网络抖动、对端突然 RST、慢消费者、TLS 握手失败。\n\n'
   '> [!TIP] 看连接数曲线\n> 连接数不随流量回落，几乎一定是关闭路径有遗漏。'),
 ],
 fig([(25,70,135,46,'现象','指标异常','b1'),(185,70,135,46,'分类','连接/延迟/写缓冲/解码','b2'),
      (345,70,140,46,'上下文','connId/seq/状态','b3'),(510,70,100,46,'定位','日志+火焰图','b5'),
      (635,70,100,46,'修复','单点验证','b1')],
     [(160,93,185,93,'l'),(320,93,345,93,'l'),(485,93,510,93,'l'),(610,93,635,93,'l')],
     '图 1：从现象到修复的定位闭环，上下文日志是中间的关键一环',
     head='偶发问题最难，因为它总在没人盯着的时候发生',
     foot='异常不要吞 · 日志带上下文 · 连接数曲线是照妖镜'),
 ('异常处理的边界',
  ['可恢复异常（如单帧格式错）可记录后继续；不可恢复异常（帧边界错乱）必须关连接。',
   '业务异常不要直接抛到 Pipeline，应转成应用层错误码响应。',
   'Future 监听器中的异常同样需要记录 cause，否则会被吞掉。'],
 ('先恢复再复盘', '线上故障时先摘流量、重启或降级，保留堆转储与日志后再查根因。')),
 ['Handler 吞掉异常不传播', '日志没有连接标识', '把业务异常直接抛到 Pipeline',
  '连接数不回落却只调大上限', '故障后不留现场直接重启'],
 [('异常在 Pipeline 中如何传播？',
   '沿 inbound 方向向 tail 传播；若某 Handler 捕获后不再 fireExceptionCaught，后续节点与 Future 就感知不到。'),
  ('日志至少应包含哪些上下文？',
   'channel.id、对端地址、协议序号与当前状态；EventLoop 共享时需每次事件重设 MDC。'),
  ('连接数持续上涨首先怀疑什么？',
   '关闭路径遗漏或等待表泄漏，而不是先调大连接上限。'),
  ('哪些异常应该关闭连接？',
   '帧边界错乱、TLS 握手失败、协议版本不兼容等不可恢复错误；单帧格式错可按协议约定返回错误码。')],
 example=('一条有用的异常日志', '''```text
[conn=7f3a2c11 remote=/10.2.3.4:51234 seq=1892 state=AUTH]
LengthFieldBasedFrameDecoder: frame length 104857600 > max 1048576
→ close channel, notify monitor
```

没有 connId / seq / state 的日志，在多连接并发时几乎无法关联。'''),
 advanced=('慢消费者与内存曲线', '''当写缓冲持续积压时，DirectMemory 会同步上涨。排查顺序：

1. 看 `channel.isWritable()` 的切换频率；
2. 看对端接收窗口与 RTT；
3. 看业务线程是否有锁等待；
4. 最后才考虑调大缓冲。

把「写缓冲字节数」直接做成仪表盘指标，比等到 OOM 再查高效得多。''')
)

print('perf + reliability done')
