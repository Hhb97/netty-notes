---
level: 进阶
tags: [自定义协议, 帧设计, 版本兼容, 分片, 测试向量, 协议指标]
summary: 帧头每个字段的取舍、未知版本与未知 type 该忽略还是拒绝、大 payload 为什么要分片，以及怎么把协议文档写成可执行的测试向量。
---

# 自定义协议：从帧设计到压测

> [!ABSTRACT] 一句话版本
> - `version` 和 `seq` 是**不能省**的两个字段，省下的几个字节换不回排障和灰度的成本。
> - 协议文档必须写清三件事：**字节序、length 数不数帧头、未知字段怎么处理**。
> - 对**未知 type 要能忽略**（前向兼容），对**未知 version 要明确拒绝**（防止错误解析）。
> - 大 payload 必须分片，单帧几 MB 会同时带来内存峰值和队头阻塞。
> - 测试矩阵要覆盖半包、粘包、超限、旧版本——**只测正常包等于没测**。

> [!NOTE] 分工
> 本页讲**协议本身怎么设计**。
> 长度字段的解码器参数怎么算见 [粘包拆包实战](#/codec/framing)；序列化格式与兼容性规则见 [协议版本、序列化与兼容性](#/codec/serialization)。

## 一、一个最小可用帧

```text
magic(2) | version(1) | type(1) | seq(8) | length(4) | body(length)
└──────────────── 定长头 16 字节 ────────────────┘
```

<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 1：定长帧头 + 变长 body，版本与序号是长期演进的关键字段">
<text class="ts" x="380" y="24" text-anchor="middle">协议设计不是省字节，是降低长期演进成本</text>
<rect class="b1" x="25" y="70" width="110" height="44" rx="9"/>
<rect class="b2" x="155" y="70" width="110" height="44" rx="9"/>
<rect class="b3" x="285" y="70" width="110" height="44" rx="9"/>
<rect class="b5" x="415" y="70" width="110" height="44" rx="9"/>
<rect class="b1" x="545" y="70" width="110" height="44" rx="9"/>
<rect class="b2" x="675" y="70" width="70" height="44" rx="9"/>
<line class="l" x1="135" y1="92" x2="155" y2="92" marker-end="url(#arr)"/>
<line class="l" x1="265" y1="92" x2="285" y2="92" marker-end="url(#arr)"/>
<line class="l" x1="395" y1="92" x2="415" y2="92" marker-end="url(#arr)"/>
<line class="l" x1="525" y1="92" x2="545" y2="92" marker-end="url(#arr)"/>
<line class="l" x1="655" y1="92" x2="675" y2="92" marker-end="url(#arr)"/>
<text class="ts" x="80" y="83" text-anchor="middle" dominant-baseline="middle">magic 2B</text>
<text class="ts" x="80" y="102" text-anchor="middle" dominant-baseline="middle">识别</text>
<text class="ts" x="210" y="83" text-anchor="middle" dominant-baseline="middle">ver 1B</text>
<text class="ts" x="210" y="102" text-anchor="middle" dominant-baseline="middle">版本</text>
<text class="ts" x="340" y="83" text-anchor="middle" dominant-baseline="middle">type 1B</text>
<text class="ts" x="340" y="102" text-anchor="middle" dominant-baseline="middle">消息类型</text>
<text class="ts" x="470" y="83" text-anchor="middle" dominant-baseline="middle">seq 8B</text>
<text class="ts" x="470" y="102" text-anchor="middle" dominant-baseline="middle">关联</text>
<text class="ts" x="600" y="83" text-anchor="middle" dominant-baseline="middle">len 4B</text>
<text class="ts" x="600" y="102" text-anchor="middle" dominant-baseline="middle">边界</text>
<text class="ts" x="710" y="83" text-anchor="middle" dominant-baseline="middle">body</text>
<text class="ts" x="710" y="102" text-anchor="middle" dominant-baseline="middle">负载</text>
<rect class="bg" x="20" y="178" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="190" text-anchor="middle" dominant-baseline="middle">version / seq 不能省 · 测试矩阵必须覆盖半包与旧版本</text>
</svg>
<figcaption>图 1：定长帧头 + 变长 body，版本与序号是长期演进的关键字段</figcaption>
</figure>

| 字段 | 能省吗 | 理由 |
| --- | --- | --- |
| `magic` | 视情况 | 独占端口可省；混用端口时它能让错连的客户端立刻被识别出来 |
| `version` | **不能** | 灰度、回滚、版本分布统计都要靠它 |
| `type` | 视情况 | 单用途协议可省，但加一个字节换来扩展空间通常划算 |
| `seq` | **不能** | 异步关联、超时、幂等的基础 |
| `length` | **不能** | 消息边界，见 [粘包拆包实战](#/codec/framing) |

两个具体建议：

- **`seq` 用 8 字节**。4 字节在高 QPS 下几小时就会回绕，撞上残留的等待表条目会把响应投递给错误的调用者（见 [RPC 框架骨架](#/practice/rpc)）。多 4 个字节换掉一整类难查的 bug，很划算。
- **帧头凑成 4 或 8 的倍数**。上面这个头正好 16 字节，读写时不跨边界，解析代码也更好写。有富余就留 `reserved` 字段，将来加标志位不用升版本。

## 二、三件必须写进文档的事

协议文档里只要缺了这三条中的任何一条，联调时一定会出问题：

**① 字节序。** 统一大端（网络字节序），并写在文档第一行。对端用 C 结构体 `memcpy` 发送时默认是小端，两边对不上的表现是长度字段读出一个荒谬的大数。

**② `length` 数不数帧头。** 可以是 body 长度、可以是整帧长度，两种都见过。只写"长度字段"四个字等于没写——对应的 `lengthAdjustment` 差了整整一个头部长度。

**③ 未知字段怎么处理。** 见下一节。

## 三、未知版本与未知 type，处理方式相反

这是前向兼容设计里最容易想当然的地方。两者的正确处理**方向相反**：

| 情况 | 处理 | 原因 |
| --- | --- | --- |
| **未知 `type`** | **忽略这一帧，继续读** | 新版本加了新消息类型，老客户端不认识是正常的 |
| **未知 `version`** | **明确拒绝并关连接** | 版本不同意味着帧结构可能变了，继续解析是在赌 |

为什么不能反过来：

- 如果未知 type 就断连，那么**服务端永远没法新增消息类型**——一加就会把所有老客户端踢下线。能忽略，才能做到"先上服务端，再慢慢升客户端"。
- 如果未知 version 还硬着头皮解析，解出来的字段全是错位的垃圾数据。**这比直接失败危险得多**，因为它会进入业务逻辑。

```java
if (version != SUPPORTED_VERSION) {
    log.warn("unsupported version {} from {}", version, ctx.channel().remoteAddress());
    ctx.writeAndFlush(errorFrame(ERR_VERSION));   // 先告诉对方原因
    ctx.close();
    return;
}
if (!KNOWN_TYPES.contains(type)) {
    unknownTypeCounter.increment();               // 埋个指标，别静默
    in.skipBytes(length);                         // 跳过 body，继续读下一帧
    return;
}
```

注意未知 type 那一支**必须正确跳过 body**——这也是 `length` 字段的价值之一：不认识内容也知道该跳过多少字节，帧边界不会乱。

## 四、大 payload 要分片

<figure class="fig">
<svg viewBox="0 0 760 250" class="dg" role="img" aria-label="图 2：单个大帧带来内存峰值与队头阻塞，分片后每片独立传输">
<text class="ts" x="40" y="46">10 MB 的大消息</text>
<rect class="b4" x="40" y="58" width="180" height="40" rx="9"/>
<text class="ts" x="130" y="78" text-anchor="middle" dominant-baseline="middle">单帧 10 MB</text>
<text class="ts" x="240" y="82">内存峰值高、阻塞后面所有帧</text>
<text class="ts" x="40" y="136">分片后</text>
<rect class="b2" x="40" y="148" width="120" height="40" rx="9"/>
<text class="tm" x="100" y="168" text-anchor="middle" dominant-baseline="middle">frag 1/160</text>
<rect class="b2" x="175" y="148" width="120" height="40" rx="9"/>
<text class="tm" x="235" y="168" text-anchor="middle" dominant-baseline="middle">frag 2/160</text>
<rect class="b2" x="310" y="148" width="120" height="40" rx="9"/>
<text class="tm" x="370" y="168" text-anchor="middle" dominant-baseline="middle">...</text>
<rect class="b2" x="445" y="148" width="120" height="40" rx="9"/>
<text class="tm" x="505" y="168" text-anchor="middle" dominant-baseline="middle">frag 160/160</text>
<text class="ts" x="580" y="172">每片 64 KB</text>
<rect class="bg" x="40" y="204" width="680" height="34" rx="9"/>
<text class="ts" x="380" y="221" text-anchor="middle" dominant-baseline="middle">每片带 fragId + offset + total，接收端按 fragId 重组并设超时</text>
</svg>
<figcaption>图 2：分片把一次大内存占用摊成多次小的，同时让小消息有机会插队</figcaption>
</figure>

单帧 10 MB 有两个问题，而且都不是"慢一点"而已：

- **内存峰值**：累积缓冲会一路扩到 10 MB，连接数一多就是几十 GB（见 [编解码器体系](#/codec/overview)）；
- **队头阻塞**：这 10 MB 写完之前，同一条连接上的所有小消息都在排队。心跳也在里面——于是对端可能因为"心跳超时"把一条正在正常传大文件的连接断掉。

分片协议的最小字段集：

```text
fragId(8)   | 同一条逻辑消息的所有分片共用
index(4)    | 第几片
total(4)    | 一共几片
offset(8)   | 在原始消息中的偏移，用于乱序重组和断点续传
```

接收端要维护一张重组表，并且**必须设超时**：发送方中途断开的话，那些收到一半的分片会永远留在表里。这和等待表是同一类问题，超时清理不能漏。

每片大小取 **16～64 KB** 比较常见：太小则头部开销和调度次数上升，太大就退回到了原来的问题。

## 五、上线前的测试矩阵

| 维度 | 必测用例 |
| --- | --- |
| 长度边界 | 空 body、1 字节、P99 长度、`maxFrameLength`、超限 |
| 到达方式 | **逐字节喂入**（半包）、多帧一次到达（粘包） |
| 版本与类型 | 旧版本、未来版本、未知 type、错误 magic |
| 异常 | 中途断开、分片不全、length 为负、length 远超实际 |
| 压力 | 心跳风暴、慢消费者、大小帧混合 |

第二行的"逐字节喂入"是最容易被跳过、也最容易暴露问题的一项——局域网下小帧通常一次读完，半包分支根本不会执行。用 `EmbeddedChannel` 一次喂一个字节，能同时测出半包处理和"多消费了不属于本帧的字节"两类 bug。

## 例子：一组可执行的测试向量

约定：大端、`magic = 0xCAFE`、`version = 1`、`length` 只数 body。

```text
Ping (type=1, seq=1, 空 body):
  CA FE 01 01 00 00 00 00 00 00 00 01 00 00 00 00

Data (type=3, seq=2, body="hello"):
  CA FE 01 03 00 00 00 00 00 00 00 02 00 00 00 05 68 65 6C 6C 6F

未知 type (type=99):
  CA FE 01 63 ... → 期望：跳过 body，计数 +1，连接保持

未来版本 (version=2):
  CA FE 02 01 ... → 期望：回 ERR_VERSION 后关闭连接

错误 magic:
  00 00 01 01 ... → 期望：立即关闭连接

长度超限 (length=0x7FFFFFFF):
  CA FE 01 03 ... 7F FF FF FF → 期望：TooLongFrameException 后关闭
```

把这组向量**直接放进协议文档**，任何人实现客户端时都能拿它自测。这比写三页文字描述有效得多——文字可以有歧义，字节串不会。

## 深化：协议指标比业务指标更早预警

协议层应该至少暴露这几个指标：

| 指标 | 说明什么 |
| --- | --- |
| 解码失败数 | 两端实现不一致，或有人在扫端口 |
| 未知版本数 | 灰度进度，或有老客户端没升级 |
| 未知 type 数 | 新功能的客户端覆盖率 |
| P99 帧长 | 用来定 `maxFrameLength` 和分片阈值 |
| 分片重组超时数 | 网络质量或发送端中断 |

这些指标的价值在于**它们通常比业务错误率先动**。举两个例子：

- 客户端发布了一个带 bug 的版本，编码时少写了一个字段——**解码失败数**会立刻上涨，而业务错误率要等到这些请求走完业务逻辑才会体现，中间可能差几分钟；
- 有人把 HTTP 健康检查配到了二进制协议端口上——**错误 magic 计数**会稳定地涨，业务侧则完全无感（因为这些连接根本没进业务）。

所以协议指标该配告警，而且阈值可以设得比业务指标敏感。配合异常日志里的 hex dump（见 [异常传播与线上故障定位](#/reliability/troubleshoot)），通常几分钟内就能定位到是谁发错了什么。

> [!TIP] 保留字段和保留 type 值
> 废弃某个 type 时，把它的值标记为 reserved，不要给新功能复用。原因和 Protobuf 的字段编号一样：老客户端还在用那个值，复用会让它们把新消息当成旧消息解析。

## 常见坑

1. **帧头省掉 version**
   现象：灰度时无法判断能不能停双写，出问题无法按版本过滤。
   原因：省了一个字节。
   修复：加回来，成本可以忽略。

2. **`seq` 用 4 字节或用时间戳**
   现象：高 QPS 下偶发响应错配。
   原因：4 字节会回绕；时间戳在同一毫秒内会重复。
   修复：用 8 字节自增。

3. **未知 type 就断连**
   现象：服务端一加新消息类型，老客户端全部掉线。
   原因：把前向兼容做反了。
   修复：未知 type 跳过 body 继续读，只对未知 version 拒绝。

4. **未知 version 继续解析**
   现象：业务拿到一堆错位的垃圾数据。
   原因：帧结构可能已经变了。
   修复：明确拒绝并关连接。

5. **大 payload 不分片**
   现象：内存峰值高，且传大文件期间心跳超时导致断连。
   原因：单帧占住了连接。
   修复：16～64 KB 分片，带 fragId / index / total / offset。

6. **测试只覆盖正常包**
   现象：本地和测试环境都正常，上线偶发解码错乱。
   原因：半包路径从没被执行过。
   修复：用 `EmbeddedChannel` 逐字节喂入。

## 自测题

> [!QUESTION] 帧头里哪两个字段不能省？为什么？
> `version` 和 `seq`。前者是灰度、回滚和版本统计的唯一抓手；后者是异步关联、超时和幂等的基础。省下的几个字节换不回排障成本。

> [!QUESTION] 未知 type 和未知 version 的处理方式为什么相反？
> 未知 type 要忽略并跳过 body——否则服务端永远无法新增消息类型，一加就会踢掉所有老客户端。未知 version 要明确拒绝——帧结构可能已变，继续解析会得到错位的垃圾数据，比直接失败更危险。

> [!QUESTION] 协议文档必须写清哪三件事？
> 字节序（统一大端并写在首行）、`length` 数不数帧头、未知字段的处理方式。缺任何一条联调都会出问题。

> [!QUESTION] 大 payload 不分片会有哪两个问题？
> 内存峰值（累积缓冲扩到整帧大小，乘以连接数很可观）和队头阻塞（这一帧写完前同连接上的所有小消息排队，包括心跳，可能导致误判断连）。

> [!QUESTION] 为什么协议指标比业务指标更早预警？
> 解码失败、未知版本这类问题在请求进入业务逻辑之前就能被发现。比如客户端发了个编码有 bug 的版本，解码失败数立刻上涨，而业务错误率要等请求走完才体现。

> [!QUESTION] 测试矩阵里最容易被跳过、也最有价值的一项是什么？
> 逐字节喂入测半包。局域网下小帧通常一次读完，半包分支根本不执行；用 `EmbeddedChannel` 一次喂一个字节能同时暴露半包处理和越界消费两类 bug。
