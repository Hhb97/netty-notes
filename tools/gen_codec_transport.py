#!/usr/bin/env python3
"""生成「编解码与协议」3 篇 +「传输与安全」3 篇。"""
from pagegen import write, fig

write(
 'codec/overview','进阶',['编解码','ByteToMessageDecoder','MessageToByteEncoder','消息边界'],
 'Netty 编解码器体系：入站/出站类型、解码器状态与消息边界，以及为什么解码器最怕「半包」和「异常后继续读」。',
 '编解码器体系与消息边界',
 ['编解码器的本质是把字节流转换成业务消息，再把业务消息写回字节流。',
  '`ByteToMessageDecoder` 会自动累积半包；有状态解码器必须每个 Channel 一个实例。',
  '解码失败后应关闭连接：帧边界已不可信，继续读只会错上加错。'],
 [
  ('## 一、三类编解码器',
   '| 类型 | 方向 | 典型基类 |\n| --- | --- | --- |\n'
   '| 字节 → 消息 | inbound | `ByteToMessageDecoder` |\n'
   '| 消息 → 消息 | inbound/outbound | `MessageToMessageDecoder/Encoder` |\n'
   '| 消息 → 字节 | outbound | `MessageToByteEncoder` |\n\n'
   '`ByteToMessageDecoder` 内部维护累计缓冲区：当字节不够一帧时，它不会把半包交给你，而是等待下一批数据。'),
  ('## 二、消息边界的三种做法',
   '- **固定长度**：简单，但浪费带宽；\n'
   '- **分隔符**：文本协议常用，需处理转义与最大长度；\n'
   '- **长度字段**：最通用，见 [粘包拆包实战](#/codec/framing)。\n\n'
   '选择依据是协议可控性：自己定义协议优先长度字段；兼容已有文本协议才用分隔符。'),
  ('## 三、解码器的状态',
   '解析器若持有中间状态（如 gzip 上下文、JSON 累积缓冲），就不能加 `@Sharable`。\n\n'
   'Netty 为每个 Channel 创建 Pipeline 实例，因此非共享 Handler 天然隔离。把状态放进 static 字段是常见错误。'),
  ('## 四、异常与上限',
   '任何解码器都要设最大帧长度，否则恶意客户端可以发一个声称 2 GB 的帧，直接把堆外内存打满。\n\n'
   '> [!WARNING] 解码异常要关闭连接\n> 在 `exceptionCaught()` 中记录对端地址、已读字节与异常原因，然后 `ctx.close()`。'),
 ],
 fig([(25,65,140,46,'Socket 字节流','半包 / 粘包','b1'),(195,65,140,46,'ByteToMessageDecoder','累积缓冲','b2'),
      (365,65,140,46,'帧解码','长度 / 分隔符','b3'),(535,65,100,46,'消息解码','JSON / Protobuf','b5'),
      (660,65,75,46,'业务 Handler','处理','b1')],
     [(165,88,195,88,'l'),(335,88,365,88,'l'),(505,88,535,88,'l'),(635,88,660,88,'l')],
     '图 1：从字节流到业务消息的四层解码，每层只解决一个问题',
     head='解码分层：先定边界，再定语义',
     foot='半包由框架累积 · 帧长度必须设上限 · 异常后关连接'),
 ('解码器也要有背压',
  ['一帧特别大会一次性占用大量内存；限制 `maxFrameLength` 是必需项。',
   '业务处理慢时，解码出的消息会在 inbound 缓冲区堆积；配合水位线停止读取，见 [写缓冲与背压](#/perf/backpressure)。',
   '把「解码成功」和「业务处理成功」分开统计，才能定位瓶颈在哪一层。'],
 ('分层的价值', '帧解码与业务解码分开后，换序列化协议只需替换一层，不必改帧格式。')),
 ['解码器加 @Sharable 且有字段状态', '不设最大帧长度', '解码异常后继续读',
  '把半包当成错误丢弃', '在 decoder 里做阻塞 DB 调用'],
 [('ByteToMessageDecoder 如何处理半包？',
   '内部累积字节，直到足够解出一帧才调用 decode；不足时等待下一批数据。'),
  ('有状态的解码器为什么不能共享？',
   '多个 Channel 共用同一实例会互相污染中间状态，如压缩上下文或累积缓冲。'),
  ('为什么必须设置最大帧长度？',
   '防止恶意或错误帧声明超大长度，耗尽堆外内存；超限时记录上下文并关闭连接。'),
  ('解码失败后为什么要关闭连接？',
   '帧边界已不可信，继续读取只会产生更多错帧；关闭连接让客户端重连是更稳的恢复方式。')],
 example=('一个最小帧解码器', '''```java
public class FrameDecoder extends ByteToMessageDecoder {
    @Override
    protected void decode(ChannelHandlerContext ctx, ByteBuf in, List<Object> out) {
        if (in.readableBytes() < 4) return;             // 半包，等下次
        in.markReaderIndex();
        int len = in.readInt();
        if (len <= 0 || len > 1 << 20) {                 // 上限 1 MB
            ctx.close(); return;
        }
        if (in.readableBytes() < len) {
            in.resetReaderIndex(); return;               // 撤销读取，等下次
        }
        out.add(in.readRetainedSlice(len));              // 跨 handler 传递需 retain
    }
}
```'''),
 advanced=('cumulation 的扩容策略', '''ByteToMessageDecoder 的累计缓冲 `cumulation` 会在容量不足时扩容。频繁半包的大帧会导致反复扩容与内存拷贝。

优化方向：

- 根据业务 P99 帧长预设初始容量；
- 帧长超过阈值直接拒绝，避免把累计缓冲撑到极大；
- 使用 `PooledByteBufAllocator` 并打开泄漏检测，观察是否有未释放帧。''')
)

write(
 'codec/framing','进阶',['粘包','拆包','LengthFieldBasedFrameDecoder','帧设计'],
 'LengthFieldBasedFrameDecoder 的五个参数怎么算：长度字段偏移、长度字段长度、长度调整、初始跳过的字节与剥离帧头。',
 '粘包拆包：LengthFieldBasedFrameDecoder 实战',
 ['TCP 是字节流，没有消息边界；粘包拆包必须在应用层协议里解决。',
  '长度字段方案最通用，关键是算准 `lengthFieldOffset`、`lengthAdjustment` 与 `initialBytesToStrip`。',
  '长度字段最好包含自身或明确约定「是否含头」，否则客户端与服务端会永久错位。'],
 [
  ('## 一、五个参数的含义',
   '```java\nnew LengthFieldBasedFrameDecoder(\n    maxFrameLength,\n    lengthFieldOffset,\n    lengthFieldLength,\n    lengthAdjustment,\n    initialBytesToStrip);\n```\n\n'
   '- `lengthFieldOffset`：长度字段从第几个字节开始；\n'
   '- `lengthFieldLength`：长度字段占几字节；\n'
   '- `lengthAdjustment`：在长度字段值基础上加多少，才是整帧剩余长度；\n'
   '- `initialBytesToStrip`：解出帧后剥掉前几个字节。'),
  ('## 二、两种常见帧格式',
   '| 帧格式 | 参数 |\n| --- | --- |\n'
   '| `[len][body]`，len = body 长度 | offset=0, lenLen=4, adjust=0, strip=4 |\n'
   '| `[magic][len][body]`，len = 整帧长度 | offset=2, lenLen=4, adjust=-6, strip=0 |\n\n'
   '第二种里 len 包含了 magic(2) + len字段(4)，所以要减 6 才是 body 长度。'),
  ('## 三、长度溢出与非法帧',
   '解码器会先检查 `lengthField` 是否在 `[0, maxFrameLength]` 内。超限时抛 `TooLongFrameException` 并丢弃后续字节直到重新同步——但重新同步位置由实现决定，不一定可靠。\n\n'
   '> [!CAUTION] 别靠「丢弃到下一帧」恢复\n> 如果长度字段被噪声改写，解码器可能连续错位。最稳的做法是关闭连接，由上层重连。'),
  ('## 四、与编码端成对设计',
   '服务端用 LengthFieldBasedFrameDecoder，客户端必须用 LengthFieldPrepender 或等价逻辑：\n\n'
   '```java\nch.pipeline().addLast(new LengthFieldPrepender(4));\n```\n\n'
   '两端对「长度是否包含头」的理解必须一致。上线前用固定测试向量互发一次，比看文档更可靠。'),
 ],
 fig([(25,70,140,46,'magic 2B','帧头','b1'),(190,70,140,46,'length 4B','body 长度','b2'),
      (355,70,140,46,'body','业务数据','b3'),(520,70,215,46,'对齐点','adjust = -6','b5')],
     [(165,93,190,93,'l'),(330,93,355,93,'l'),(495,93,520,93,'l')],
     '图 1：长度字段参数围绕「长度值到底包含什么」展开',
     head='格式：[magic][length][body]',
     foot='offset=2 · lenLen=4 · adjust=-6 · strip=0'),
 ('把参数写进协议文档',
  ['协议文档应明确：长度字段是否包含自身、是否包含 magic、字节序、最大帧长。',
   '客户端和服务端各用同一组测试向量：空 body、1 字节、最大长度、超限长度。',
   '字段长度用 4 字节时，注意 Java int 有符号上限，超过 2^31-1 会变负数。'],
 ('先定格式再写代码', '粘包问题不是 Netty 的 bug，是协议没定义边界；先把帧图画出来，再选解码器参数。')),
 ['长度字段是否含头理解不一致', 'maxFrameLength 设得过大', '超长帧后继续在同一连接上读',
  '客户端用 LengthFieldPrepender 服务端却用分隔符解码', '忽略字节序'],
 [('TCP 为什么会粘包拆包？',
   'TCP 是字节流协议，没有消息边界；发送方和接收方的缓冲与 MSS 会决定每次 read 拿到多少字节。'),
  ('LengthFieldBasedFrameDecoder 的 lengthAdjustment 怎么理解？',
   '它是在长度字段的字节值基础上加的增量，用来得到「长度字段之后还需读多少字节」；若长度包含头则要减掉头部长度。'),
  ('[magic(2)][len(4)][body] 且 len 表示整帧长度时，参数怎么设？',
   'lengthFieldOffset=2、lengthFieldLength=4、lengthAdjustment=-6、initialBytesToStrip=0。'),
  ('为什么要设置 maxFrameLength？',
   '防止超大长度字段耗尽内存；超限应记录上下文并关闭连接，而不是指望重新同步。')],
 example=('一组可复制的测试向量', '''```text
magic = 0xCAFE, len = 整帧长度（含 magic 与 len）

空 body：CA FE 00 00 00 06
1 字节：CA FE 00 00 00 07 2A
最大：  CA FE 00 0F 42 40 <65536 字节 body>
超限：  CA FE 7F FF FF FF → 期望 TooLongFrameException
```

服务端解码后应分别得到：空字节、0x2A、65536 字节 body。'''),
 advanced=('半包与内存峰值', '''一个 1 MB 的帧被拆成 100 个 10 KB 的包到达时，cumulation 会扩容到 1 MB，并在此过程中多次拷贝。

工程对策：

- 按 P99 帧长预分配累计缓冲，减少扩容次数；
- 单帧超过业务阈值（例如 256 KB）就拒绝，避免个别大帧拉高整体内存水位；
- 大文件传输不要放进单帧协议，改用流式分片并带 offset。''')
)

write(
 'codec/serialization','进阶',['序列化','Protobuf','协议版本','兼容性'],
 '协议版本与序列化兼容：字段编号、向前向后兼容、未知字段处理与灰度发布时的双写策略。',
 '协议版本、序列化与兼容性',
 ['协议一旦上线，字段编号就不可复用；删除字段要标记 reserved，而不是直接抹掉。',
  'Protobuf/Thrift 的兼容性来自「编号 + 可选字段」，不是来自类名或字段名。',
  '灰度期间要考虑双写双读：新写旧读、旧写新读都要能工作。'],
 [
  ('## 一、兼容性规则',
   '| 变更 | 是否兼容 |\n| --- | --- |\n'
   '| 新增 optional 字段 | 向后兼容 |\n'
   '| 删除字段但保留编号 reserved | 兼容 |\n'
   '| 改字段类型（int32 → string） | 不兼容 |\n'
   '| 复用已删除的编号 | 不兼容 |\n\n'
   '把规则写进代码评审清单，比靠记忆可靠。'),
  ('## 二、未知字段与透传',
   '老版本收到新字段时，Protobuf 会保留未知字段；如果你在中间层做「解析后重新序列化」，要确保未知字段被透传，否则灰度期间新字段会被静默抹掉。\n\n'
   '网关类服务尤其要注意：**不要做无意义的反序列化—再序列化**。'),
  ('## 三、版本字段放在哪里',
   '帧头里保留一个 `version` 字段，哪怕序列化框架已自带兼容性。\n\n'
   '用途：路由到不同解码器、统计版本分布、灰度时判断是否需要双读。没有版本号，线上出问题时只能靠猜。'),
  ('## 四、双写双读的代价',
   '灰度期新服务同时写新旧两种格式，消费者按能力选择读取路径。代价是：\n\n'
   '- 带宽与 CPU 上升；\n'
   '- 两条路径的状态必须一致；\n'
   '- 回滚时要确认旧格式仍在写。\n\n'
   '> [!TIP] 给灰度设退出条件\n> 明确「新版本占比 > 95% 且持续 24 小时」才停止双写，否则半年后没人敢删旧代码。'),
 ],
 fig([(25,68,140,46,'帧头 version','路由解码器','b1'),(195,68,140,46,'新格式','新增字段','b2'),
      (365,68,140,46,'旧消费者','忽略未知字段','b3'),(535,68,100,46,'双写期','新旧并行','b5'),
      (660,68,75,46,'稳定后','停旧格式','b1')],
     [(165,91,195,91,'l'),(335,91,365,91,'l'),(505,91,535,91,'l'),(635,91,660,91,'l')],
     '图 1：版本字段是灰度与回滚的抓手，序列化兼容只是基础',
     head='协议兼容是工程问题，不只是格式问题',
     foot='编号不复用 · 未知字段透传 · 双写要有退出条件'),
 ('兼容性测试的四个用例',
  ['新写旧读：新服务写、旧消费者读，不应崩溃；',
   '旧写新读：旧服务写、新消费者读，新字段取默认值；',
   '未知字段透传：中间层转发后新字段仍存在；',
   '版本分布异常：旧版本占比突然回升时告警。'],
 ('字段编号是协议资产', '删除字段时保留 reserved 编号，比“以后可能会再用”更重要。')),
 ['复用已删除的字段编号', '网关解析后重新序列化丢失未知字段',
  '帧头没有版本号', '灰度没有退出条件', '改字段类型却认为是兼容变更'],
 [('Protobuf 中哪些变更是兼容的？',
   '新增 optional 字段、删除字段并保留编号 reserved；改字段类型或复用编号不兼容。'),
  ('为什么网关要小心「解析后再序列化」？',
   '可能丢失未知字段，导致灰度期间新版本写入的字段被静默抹掉。'),
  ('为什么帧头仍要有版本号？',
   '用于路由解码器、统计版本分布、判断灰度是否需要双读；序列化框架自身的兼容性不覆盖这些运维需求。'),
  ('双写双读的退出条件应该怎么定？',
   '例如新版本占比超过阈值并稳定一段时间（如 95% 持续 24 小时），再停止写旧格式。')],
 example=('一次不兼容变更', '''```proto
// v1
message Order { int32 id = 1; string status = 2; }
// v2 错误：把 status 改成 int32，编号仍是 2
message Order { int32 id = 1; int32 status = 2; }
```

旧消费者按 string 解析，读到的是乱码或解析失败。正确做法是新增 `int32 status_code = 3`，旧字段保留并 deprecated。'''),
 advanced=('零拷贝序列化与堆外内存', '''将 Protobuf 序列化结果直接写入 ByteBuf 时，常见做法是 `toByteArray()` 再 `writeBytes()`，会产生一次堆内拷贝。

优化路径：

- 直接序列化到 `CodedOutputStream.newInstance(byteBuf.array(), offset, len)`（仅堆内 buffer）；
- 使用 `ByteBufOutputStream` 包装堆外 buffer，避免中间数组；
- 对热点消息做基准测试，确认序列化不是瓶颈再优化。

注意：序列化优化收益通常小于帧设计与背压调整，先量再改。''')
)

write(
 'transport/bootstrap','进阶',['Bootstrap','ServerBootstrap','ChannelOption','连接建立'],
 'Bootstrap 与 ServerBootstrap：选项继承规则、连接超时、localAddress 绑定与异步 connect 的正确写法。',
 'Bootstrap 与连接建立',
 ['服务端用 ServerBootstrap，客户端用 Bootstrap；两者的 ChannelOption 作用层级不同。',
  '子连接继承父 Channel 的部分选项，但 `SO_KEEPALIVE`、`TCP_NODELAY` 等应显式设在 childOption。',
  'connect 是异步的：返回 ChannelFuture，成功只表示 TCP 三次握手完成。'],
 [
  ('## 一、选项的层级',
   '```java\nServerBootstrap b = new ServerBootstrap();\nb.option(ChannelOption.SO_BACKLOG, 1024)             // 父 Channel：accept 队列\n .childOption(ChannelOption.TCP_NODELAY, true)       // 子连接：禁用 Nagle\n .childOption(ChannelOption.SO_KEEPALIVE, true);\n```\n\n'
   '把 `TCP_NODELAY` 设在 `option()` 上不会对已建立连接生效，这是最常见配置错误。'),
  ('## 二、客户端连接',
   '```java\nBootstrap b = new Bootstrap();\nb.group(worker).channel(NioSocketChannel.class)\n .handler(init);\nChannelFuture f = b.connect(host, port);\nf.addListener(listener -> {\n    if (listener.isSuccess()) { /* 连接建立 */ }\n});\n```\n\n'
   '连接超时要用 `ChannelOption.CONNECT_TIMEOUT_MILLIS`，而不是在业务层 sleep 等待。'),
  ('## 三、绑定本地地址',
   '高并发客户端可能需要绑定 localAddress 池，避免端口耗尽：\n\n'
   '- 连接数受四元组限制，单机主动连接数有上限；\n'
   '- 使用 `b.bind(localAddr)` 指定本地地址；\n'
   '- 监控 `TIME_WAIT` 数量与 ephemeral port 范围。'),
  ('## 四、初始化顺序',
   '`handler()` 与 `childHandler()` 的区别：前者作用于 Bootstrap 自身的 Channel，后者作用于 Server 接受的子连接。\n\n'
   '> [!NOTE] ChannelInitializer 只执行一次\n> 它在 Channel 注册完成后被调用一次，适合装配 Pipeline；不要在这里放连接级状态。'),
 ],
 fig([(25,68,140,46,'Bootstrap','客户端配置','b1'),(195,68,140,46,'connect()','异步握手','b2'),
      (365,68,140,46,'ChannelFuture','成功/失败','b3'),(525,68,122,46,'ChannelInitializer','装配 Pipeline','b5'),
      (660,68,75,46,'Handler','业务处理','b1')],
     [(165,91,195,91,'l'),(335,91,365,91,'l'),(505,91,525,91,'l'),(647,91,660,91,'l')],
     '图 1：客户端连接链路，选项与初始化各有作用时机',
     head='connect 成功 ≠ 业务可用',
     foot='childOption 才是子连接选项 · 超时显式设置 · local port 是资源'),
 ('端口与文件描述符',
  ['单机百万连接前，先检查 `ulimit -n`、ephemeral port 范围与 TIME_WAIT 回收策略。',
   '服务端监听端口只有一个，但每个远端地址不同，四元组仍唯一。',
   '客户端大量短连接会快速消耗本地端口，长连接池通常更稳。'],
 ('把配置集中起来', '把 option/childOption 集中到一个配置类，并在日志中打印最终值，避免线上「不知道配了什么」。')),
 ['把 TCP_NODELAY 设在 option 而不是 childOption', 'connect 后 sleep 等待连接完成',
  '忽略 CONNECT_TIMEOUT_MILLIS', 'ChannelInitializer 里放连接状态', '不监控 ephemeral port 使用'],
 [('option 与 childOption 的区别是什么？',
   'option 作用于服务端监听 Channel 或客户端 Channel；childOption 作用于 Server 接受的子连接。TCP_NODELAY 应设在 childOption。'),
  ('connect 成功意味着什么？',
   'TCP 三次握手完成；业务层的认证与协议握手仍需在后续消息中完成。'),
  ('客户端连接数受什么限制？',
   '本地 ephemeral port 范围、文件描述符上限以及四元组唯一性。'),
  ('ChannelInitializer 适合做什么？',
   '在 Channel 注册后一次性装配 Pipeline；不适合放连接级状态。')],
 example=('连接超时与认证超时分开', '''```java
b.option(ChannelOption.CONNECT_TIMEOUT_MILLIS, 3000);

ChannelFuture f = b.connect(host, port);
f.addListener(future -> {
    if (future.isSuccess()) {
        Channel ch = future.channel();
        ch.pipeline().addLast(new AuthTimeoutHandler(5000)); // 应用层认证超时
    }
});
```

连接超时管 TCP 握手，认证超时管第一帧业务响应，两者不能互相替代。'''),
 advanced=('连接预 warmth 与失败退避', '''高并发客户端启动时一次性建立大量连接，容易把服务端打垮。工程做法：

- 连接预热分批进行，按服务容量限制并发 connect；
- 失败重连用指数退避 + 抖动，避免惊群；
- 对目标 IP 做健康度统计，连续失败时临时摘除。

这些逻辑不应写在 ChannelHandler 里，而应由独立的连接管理器负责。''')
)

write(
 'transport/tcp-tuning','进阶',['TCP','内核参数','Nagle','Keepalive','Epoll'],
 'TCP 参数与内核交互：TCP_NODELAY、SO_RCVBUF/SO_SNDBUF、SO_BACKLOG、keepalive 与 Epoll 模式的选择。',
 'TCP 参数与内核交互',
 ['Netty 的 ChannelOption 只是把参数下发到内核；真正行为由内核实现与网络环境决定。',
  '低延迟场景关 Nagle；大吞吐场景调缓冲区；长连接场景配置应用层心跳而不是只依赖 TCP keepalive。',
  'Epoll 模式在 Linux 上性能更好，但要求 native 库与容器环境兼容。'],
 [
  ('## 一、常用参数',
   '| 参数 | 作用 | 何时调 |\n| --- | --- | --- |\n'
   '| `TCP_NODELAY` | 禁 Nagle，降低小包延迟 | RPC / 交互式协议 |\n'
   '| `SO_RCVBUF/SO_SNDBUF` | 内核收发缓冲 | 高带宽长肥管道 |\n'
   '| `SO_BACKLOG` | accept 队列长度 | 瞬时连接洪峰 |\n'
   '| `SO_KEEPALIVE` | TCP 保活探测 | 长连接辅助，不能替代心跳 |\n\n'
   '`TCP_NODELAY` 默认是开的（Netty 对 SocketChannel 会设置），但要在配置里显式确认。'),
  ('## 二、Nagle 与延迟 ACK',
   'Nagle 会合并小包，延迟 ACK 会推迟确认；两者叠加时可能出现 40 ms 级停顿。\n\n'
   'RPC 这类「请求—响应」小包场景应关闭 Nagle，并确认对端没有开启延迟 ACK。'),
  ('## 三、Epoll 与 NIO',
   '```java\nnew ServerBootstrap().channel(EpollServerSocketChannel.class)\n    .group(new EpollEventLoopGroup());\n```\n\n'
   'Epoll 使用 ET 模式与原生事件，减少系统调用；需要 `netty-transport-native-epoll` 且运行在 Linux。\n\n'
   '> [!CAUTION] 容器里先验证 native 可用\n> Netty **不会**自动回退：直接写死 `EpollEventLoopGroup` 而 native 库加载失败时，启动就会抛异常。常见写法是 `Epoll.isAvailable() ? new EpollEventLoopGroup() : new NioEventLoopGroup()`（Channel 类型同理），并在启动日志里打印实际使用的类型，详见 [Native 传输](#/transport/native)。'),
  ('## 四、缓冲区不是越大越好',
   '过大的 socket 缓冲会增加内存占用与排队延迟（bufferbloat）。先用 `ss -tinp` 看实际收发队列，再决定是否调整。\n\n'
   '真正的高吞吐来自：正确的帧大小、批量读写、避免每消息一次 syscall。'),
 ],
 fig([(25,68,140,46,'应用层','心跳 / 协议','b1'),(195,68,140,46,'Netty','ChannelOption','b2'),
      (365,68,140,46,'内核','TCP 栈 / 缓冲','b3'),(535,68,100,46,'网卡','队列 / 中断','b5'),
      (660,68,75,46,'对端','ACK / 窗口','b1')],
     [(165,91,195,91,'l'),(335,91,365,91,'l'),(505,91,535,91,'l'),(635,91,660,91,'l')],
     '图 1：TCP 行为由应用、Netty、内核与网络共同决定',
     head='调参前先确认瓶颈在哪一层',
     foot='小包先看 Nagle · 大包先看缓冲与窗口 · 长连接看心跳'),
 ('keepalive 的时间尺度',
  ['Linux 默认 TCP keepalive 通常是 2 小时级别，远长于业务可接受故障发现时间。',
   '应用层心跳（如 30 秒）负责快速发现死连接；TCP keepalive 只是兜底。',
   'NAT 与防火墙可能单独维护会话超时，心跳间隔要小于该超时。'],
 ('用 ss 看真实状态', '`ss -tinp` 能看到 rtt、cwnd 与重传；比盲目调 `SO_SNDBUF` 有效得多。')),
 ['只靠 TCP keepalive 做心跳', '用 `Epoll.isAvailable()` 做了兜底，却没打印实际类型，容器里以为用了 Epoll 实际跑的是 NIO', '把 socket 缓冲调到极大',
  '忽略延迟 ACK 造成的 40ms 停顿', '不区分连接超时与业务超时'],
 [('TCP_NODELAY 的作用是什么？',
   '禁用 Nagle 算法，让小包立即发送，降低交互延迟；适合 RPC 与交互式协议。'),
  ('为什么 TCP keepalive 不能替代应用层心跳？',
   '默认探测间隔通常是小时级，无法快速发现死连接；还需考虑 NAT/防火墙会话超时。'),
  ('Epoll 模式使用前要确认什么？',
   '是否运行在 Linux、依赖里是否带了对应平台的 native 包（如 `linux-x86_64` classifier）、容器里是否加载成功（`Epoll.isAvailable()` / `Epoll.unavailabilityCause()`）。Netty 不会自动回退，要么自己按 `isAvailable()` 选择，要么加载失败时启动直接报错。'),
  ('为什么 socket 缓冲不是越大越好？',
   '过大会增加内存占用与排队延迟，形成 bufferbloat；应先用 ss 观察队列与 RTT 再决定。')],
 example=('诊断 40ms 延迟', '''现象：小包 RPC P99 稳定在 40 ms 左右。

```bash
ss -tinp | grep <port>   # 看 rtt 与 delayed ack 迹象
```

排查顺序：

1. 确认 `TCP_NODELAY=true`；
2. 抓包看 ACK 是否延迟 40 ms；
3. 检查对端是否开启了 TCP_QUICKACK 或应用层批量处理。'''),
 advanced=('长肥管道与发送窗口', '''带宽时延积（BDP）决定「在等 ACK 之前需要缓存多少数据」：

```text
BDP = 带宽 × RTT
100 Mbps × 50 ms ≈ 625 KB
```

若 socket 发送缓冲远小于 BDP，吞吐会被窗口限制。此时调大 SO_SNDBUF 才有效。

但在数据中心短 RTT 场景，BDP 很小，瓶颈通常在应用层批处理与系统调用次数，而不是窗口。''')
)

write(
 'transport/tls','进阶',['TLS','SNI','SSLHandler','证书','安全'],
 'Netty TLS：SslHandler 的握手时机、SNI 多证书路由、证书校验与握手超时，以及如何避免把 TLS 当成纯配置问题。',
 'TLS、SNI 与传输安全',
 ['`SslHandler` 必须放在 Pipeline 最前：读时先解密，写时最后加密。',
  '握手未完成前不要发送业务数据；用 `handshakeFuture()` 等待 handshake 完成。',
  'SNI 用于在同一个端口上按域名选择证书，错误配置会导致证书不匹配。'],
 [
  ('## 一、SslHandler 的位置',
   '```java\nSSLEngine engine = sslCtx.newEngine(ch.alloc());\nengine.setUseClientMode(false);\nch.pipeline().addFirst("ssl", new SslHandler(engine));\n```\n\n'
   'inbound 从 head 开始，SslHandler 先解密；outbound 到 head 前最后加密，因此必须在最前。'),
  ('## 二、握手与超时',
   '```java\nSslHandler ssl = pipeline.get(SslHandler.class);\nssl.handshakeFuture().addListener(f -> {\n    if (!f.isSuccess()) ctx.close();\n});\nssl.setHandshakeTimeout(10, TimeUnit.SECONDS);\n```\n\n'
   '握手超时不设时，异常连接会长期占用 fd 与内存。'),
  ('## 三、SNI 多证书',
   '服务端通过 `SSLEngine.setSSLParameters()` 设置 `SNIHostName` 匹配规则，或使用 `SniHandler` 按域名动态选择 `SslContext`。\n\n'
   '一个端口托管多域名时，证书链必须覆盖所有 SNI；客户端校验失败通常表现为 handshake 失败而不是 HTTP 错误。'),
  ('## 四、证书校验',
   '客户端必须校验服务端证书链与主机名；服务端如需双向认证，要配置信任库并校验客户端证书。\n\n'
   '> [!CAUTION] 不要为了「先跑通」关闭校验\n> `InsecureTrustManagerFactory` 只适合本地调试。上线前恢复校验，否则等于没有 TLS。'),
 ],
 fig([(25,68,130,46,'TCP 连接','密文字节','b1'),(180,68,130,46,'SslHandler','解密 / 加密','b2'),
      (335,68,130,46,'SNI 路由','选择证书','b3'),(490,68,100,46,'握手','校验证书','b5'),
      (615,68,120,46,'业务 Pipeline','明文消息','b1')],
     [(155,91,180,91,'l'),(310,91,335,91,'l'),(465,91,490,91,'l'),(590,91,615,91,'l')],
     '图 1：TLS 在 Pipeline 最前，握手成功前业务数据不应进入',
     head='TLS 是连接级状态，不是一条 Handler 配置',
     foot='握手超时 · SNI 证书 · 双向认证校验，是三项必查'),
 ('TLS 握手也是延迟',
  ['完整握手需要多个 RTT；长连接复用能摊薄成本，短连接场景要考虑会话恢复。',
   '握手失败日志要区分：证书不匹配、协议版本不支持、密码套件不一致。',
   'TLS 记录层会改变包大小，压测时要按真实协议测。'],
 ('别把 TLS 与业务认证混在一起', 'TLS 证明「对方是谁」，业务认证证明「这个用户是谁」，两者的失败处理不同。')),
 ['SslHandler 放在业务 Handler 之后', '握手未完成就发业务消息', '不设握手超时',
  '生产环境使用 InsecureTrustManager', '多域名用错 SNI 证书'],
 [('SslHandler 为什么要放在 Pipeline 最前？',
   'inbound 先解密、outbound 最后加密，符合 TLS 作为传输层的位置。'),
  ('为什么要设置握手超时？',
   '避免异常连接长期占用 fd 与内存；握手失败应及时关闭连接并记录原因。'),
  ('SNI 的作用是什么？',
   '在同一监听端口上根据客户端提供的域名选择对应证书，支持多域名复用。'),
  ('为什么不能用 InsecureTrustManagerFactory 上线？',
   '它跳过证书链与主机名校验，等于放弃身份认证，容易遭受中间人攻击。')],
 example=('握手完成前的写操作', '''```java
ctx.writeAndFlush(businessMsg);          // 可能在握手完成前发出
sslHandler.handshakeFuture().addListener(f -> {
    if (f.isSuccess()) ctx.writeAndFlush(businessMsg); // 正确时机
});
```

客户端常见症状是服务端收到不可解的业务字节或连接直接关闭。'''),
 advanced=('会话恢复与性能', '''TLS 1.3 减少了握手 RTT，会话票据（session ticket）能进一步复用上下文。工程上：

- 确认 JDK 与 Netty 版本支持的 TLS 版本；
- 多实例部署时共享或统一 session ticket 密钥，否则跨实例恢复失败；
- 监控握手耗时 P99，而不只是 QPS。

若握手成为瓶颈，先看连接复用率，再考虑 TLS 硬件加速。''')
)

print('codec + transport done')
