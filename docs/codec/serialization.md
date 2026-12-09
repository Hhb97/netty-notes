---
level: 进阶
tags: [序列化, Protobuf, 协议版本, 兼容性, 反序列化安全, 灰度]
summary: 字段编号与字段名的兼容性差异、未知字段为什么会在网关被抹掉、Java 原生序列化为什么不能收外部数据，以及双写灰度怎么设退出条件。
---

# 协议版本、序列化与兼容性

> [!ABSTRACT] 一句话版本
> - Protobuf 的兼容性锚在**字段编号**上，JSON 锚在**字段名**上——同一个"改名"操作，一边安全一边是破坏性变更。
> - 编号一旦上线就不可复用；删字段要写 `reserved`，把禁令留在代码里而不是留在记忆里。
> - 网关做"反序列化—再序列化"会**静默抹掉未知字段**，灰度期新字段就是这么丢的。
> - **Java 原生序列化不能用于不可信输入**，这不是性能问题，是远程代码执行风险。
> - 帧头仍要有 `version`，序列化框架自带的兼容性解决不了"线上现在跑的是哪个版本"。

> [!NOTE] 分工
> 本页讲**协议演进与兼容性**。
> 帧怎么划边界见 [粘包拆包实战](#/codec/framing)；解码器体系与累积机制见 [编解码器体系](#/codec/overview)。

## 一、兼容性锚在哪里

这是最该先想清楚的一件事：**序列化格式靠什么认一个字段？**

| 格式 | 认什么 | 改字段名 | 改字段编号 |
| --- | --- | --- | --- |
| Protobuf / Thrift | **编号** | 兼容（名字不在报文里） | 破坏性 |
| JSON / XML | **名字** | **破坏性** | 不适用 |

同一句"把 `status` 改成 `orderStatus`"，在 Protobuf 里是安全的重构，在 JSON 里会让所有老消费者读不到这个字段，而且**不会报错**，只会拿到默认值。跨团队协作时，这条差异值得写进协议文档的第一页。

Protobuf 的具体规则：

| 变更 | 是否兼容 | 说明 |
| --- | --- | --- |
| 新增字段（用没用过的编号） | ✅ | 老消费者按未知字段处理 |
| 删除字段并 `reserved` 编号 | ✅ | 推荐做法 |
| 修改字段名 | ✅ | 名字不参与编码 |
| `int32` → `int64` | ⚠️ | 同为 varint，能读但可能截断，当成破坏性变更对待更安全 |
| `int32` → `string` | ❌ | wire type 不同，解析直接失败 |
| 复用已删除的编号 | ❌ | 老消费者会把新数据当成旧字段解析 |

```proto
message Order {
  int32  id      = 1;
  reserved 2;              // 曾经是 status，永久退休
  reserved "status";       // 名字也一起禁掉，防止有人重新加回来
  int32  status_code = 3;  // 新字段用新编号
}
```

`reserved` 的价值不在运行时，而在**编译期**：别人想复用编号 2 时会直接编译失败。这比写在 wiki 上的"注意事项"可靠得多。

## 二、未知字段与网关透传

老版本收到新字段时，Protobuf 会把它们存进"未知字段"区域，重新序列化时原样写回去。灰度期间新旧版本能共存，靠的就是这个机制。

> [!NOTE] proto3 的一段历史
> proto3 在 3.0～3.4 版本**丢弃**未知字段，3.5 起恢复保留。如果你的项目还钉在很老的版本上，这条机制可能并不成立——先确认再依赖它。

真正会出事的是**网关和中间层**：

```java
// 危险：解析成对象再重新序列化
Order order = Order.parseFrom(bytes);
order = order.toBuilder().setTraceId(id).build();
byte[] out = order.toByteArray();      // 用旧版 .proto 编译的类 → 新字段可能丢
```

如果网关用的是**旧版本的 `.proto` 生成类**，它不认识上游新加的字段。虽然未知字段机制会尽量保留，但只要中间经过了手工字段拷贝、`Map` 转换、或者换了一种序列化格式，新字段就被抹掉了——而且下游没有任何报错，只是取到默认值。

两条实用对策：

- **能不解析就不解析。** 只需要加个 traceId 的话，放帧头里，别动 body。
- **必须解析时，保持网关的 `.proto` 与上游同步更新**，并把这件事写进上游的发布检查项。

## 三、帧头为什么还要有 `version`

序列化框架的兼容性只管"能不能解析"，不管这几件事：

- **路由**：v1 和 v2 的语义不同，需要走不同的处理分支；
- **观测**：线上现在 v1 占多少、v2 占多少，这是停止双写的唯一依据；
- **排障**：出问题时能直接按版本过滤日志，不用靠猜。

所以帧头里留 1 个字节的 `version` 几乎零成本，收益是上面三条。没有它，灰度期的每个问题都要从"这条消息到底是哪个版本发的"开始查。

<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 1：版本字段是灰度与回滚的抓手，序列化兼容只是基础">
<text class="ts" x="380" y="24" text-anchor="middle">协议兼容是工程问题，不只是格式问题</text>
<rect class="b1" x="25" y="68" width="135" height="46" rx="9"/>
<rect class="b2" x="185" y="68" width="125" height="46" rx="9"/>
<rect class="b3" x="335" y="68" width="145" height="46" rx="9"/>
<rect class="b5" x="505" y="68" width="110" height="46" rx="9"/>
<rect class="b1" x="640" y="68" width="95" height="46" rx="9"/>
<line class="l" x1="160" y1="91" x2="185" y2="91" marker-end="url(#arr)"/>
<line class="l" x1="310" y1="91" x2="335" y2="91" marker-end="url(#arr)"/>
<line class="l" x1="480" y1="91" x2="505" y2="91" marker-end="url(#arr)"/>
<line class="l" x1="615" y1="91" x2="640" y2="91" marker-end="url(#arr)"/>
<text class="ts" x="92" y="82" text-anchor="middle" dominant-baseline="middle">帧头 version</text>
<text class="ts" x="92" y="101" text-anchor="middle" dominant-baseline="middle">路由解码器</text>
<text class="ts" x="247" y="82" text-anchor="middle" dominant-baseline="middle">新格式</text>
<text class="ts" x="247" y="101" text-anchor="middle" dominant-baseline="middle">新增字段</text>
<text class="ts" x="407" y="82" text-anchor="middle" dominant-baseline="middle">旧消费者</text>
<text class="ts" x="407" y="101" text-anchor="middle" dominant-baseline="middle">忽略未知字段</text>
<text class="ts" x="560" y="82" text-anchor="middle" dominant-baseline="middle">双写期</text>
<text class="ts" x="560" y="101" text-anchor="middle" dominant-baseline="middle">新旧并行</text>
<text class="ts" x="687" y="82" text-anchor="middle" dominant-baseline="middle">稳定后</text>
<text class="ts" x="687" y="101" text-anchor="middle" dominant-baseline="middle">停旧格式</text>
<rect class="bg" x="20" y="178" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="190" text-anchor="middle" dominant-baseline="middle">编号不复用 · 未知字段透传 · 双写要有退出条件</text>
</svg>
<figcaption>图 1：版本字段是灰度与回滚的抓手，序列化兼容只是基础</figcaption>
</figure>

## 四、格式选型，以及一条安全红线

| 格式 | 体积 | 跨语言 | 演进能力 | 备注 |
| --- | --- | --- | --- | --- |
| Protobuf | 小 | 好 | 强（编号锚定） | 自定义二进制协议的默认选择 |
| JSON | 大 | 好 | 弱（名字锚定） | 可读性换体积，调试友好 |
| MessagePack | 中 | 好 | 弱 | 二进制的 JSON，schema 仍要自己管 |
| **Java 原生序列化** | 大 | **无** | 差 | **不要用于外部输入** |

> [!CAUTION] Java 原生序列化不是性能问题，是安全问题
> `ObjectInputStream` 在反序列化过程中会调用目标类的构造逻辑。攻击者只要让一段精心构造的字节流进入反序列化入口，就可能借助 classpath 上已有的类拼出一条调用链，最终达成**远程代码执行**。这类漏洞在 Java 生态里出现过很多次，且与你自己的代码写得好不好无关——风险来自 classpath 上的第三方库。
>
> 结论很简单：**面向外部、面向不可信来源的通信，一律不用 Java 原生序列化**。Netty 提供的 `ObjectEncoder` / `ObjectDecoder` 只适合完全受控的内网场景，并且必须配合白名单式的 `ClassResolver`。新项目直接选 Protobuf，省掉这整类问题。

## 五、双写双读与退出条件

灰度期新服务同时写新旧两种格式，消费者按能力选读取路径。代价是实打实的：带宽和 CPU 上升、两条路径的状态要保持一致、回滚时必须确认旧格式仍在写。

所以**双写必须在开始之前就定好退出条件**，否则它会变成永久状态——半年后没人敢删旧代码，因为没人说得清还有没有消费者在读。

一个可执行的退出条件长这样：

```text
停止写旧格式的前提（全部满足）：
  1. 新版本消费者占比 > 99%，且持续 24 小时
  2. 旧格式读取量连续 7 天为 0
  3. 已确认剩余的旧版本消费者清单（具体到服务名）
  4. 回滚预案：重新打开双写的开关还在，且演练过
```

第 2 条比第 1 条重要——**占比看的是你知道的消费者，读取量看的是所有消费者**，包括那个谁都忘了的定时任务。

## 例子：一次不兼容变更

```proto
// v1
message Order {
  int32  id     = 1;
  string status = 2;      // "PAID" / "SHIPPED"
}

// v2 错误示范：类型变了，编号没变
message Order {
  int32 id     = 1;
  int32 status = 2;       // 改成枚举值
}
```

旧消费者按 `string` 解析编号 2，而新服务写进去的是 varint。现象是解析异常或者读到一串乱码字符——而且**错得很隐蔽**：如果新值恰好对应可打印字符，解析不会报错，业务只是拿到一个莫名其妙的状态字符串。

正确做法是让两个字段共存一段时间：

```proto
message Order {
  int32  id          = 1;
  string status      = 2 [deprecated = true];  // 双写期继续填
  int32  status_code = 3;                      // 新消费者读这个
}
```

双写期内两个字段都填，等退出条件满足后再把 `status` 删掉并 `reserved 2`。

## 深化：序列化结果怎么进 ByteBuf，差几次拷贝

最常见的写法会产生两次拷贝：

```java
byte[] bytes = msg.toByteArray();   // ① 序列化到新建的 byte[]
out.writeBytes(bytes);              // ② 拷进 ByteBuf
```

如果 `out` 是堆外 buffer，第 ② 步还隐含一次**堆内到堆外**的复制。

<figure class="fig">
<svg viewBox="0 0 760 230" class="dg" role="img" aria-label="图 2：两种序列化写入方式的拷贝次数对比">
<rect class="b1" x="30" y="56" width="150" height="44" rx="9"/>
<text class="tb" x="105" y="78" text-anchor="middle" dominant-baseline="middle">消息对象</text>
<line class="l" x1="180" y1="78" x2="210" y2="78" marker-end="url(#arr)"/>
<rect class="b3" x="210" y="56" width="170" height="44" rx="9"/>
<text class="tm" x="295" y="72" text-anchor="middle" dominant-baseline="middle">toByteArray()</text>
<text class="ts" x="295" y="90" text-anchor="middle" dominant-baseline="middle">新建 byte[]</text>
<line class="l" x1="380" y1="78" x2="410" y2="78" marker-end="url(#arr)"/>
<rect class="b3" x="410" y="56" width="170" height="44" rx="9"/>
<text class="tm" x="495" y="72" text-anchor="middle" dominant-baseline="middle">writeBytes()</text>
<text class="ts" x="495" y="90" text-anchor="middle" dominant-baseline="middle">拷进 ByteBuf</text>
<line class="l" x1="580" y1="78" x2="610" y2="78" marker-end="url(#arr)"/>
<rect class="b4" x="610" y="56" width="120" height="44" rx="9"/>
<text class="tb" x="670" y="78" text-anchor="middle" dominant-baseline="middle">2 次拷贝</text>
<rect class="b1" x="30" y="136" width="150" height="44" rx="9"/>
<text class="tb" x="105" y="158" text-anchor="middle" dominant-baseline="middle">消息对象</text>
<line class="la" x1="180" y1="158" x2="210" y2="158" marker-end="url(#arr-a)"/>
<rect class="b2" x="210" y="136" width="370" height="44" rx="9"/>
<text class="tb" x="395" y="152" text-anchor="middle" dominant-baseline="middle">序列化器直接写进 ByteBuf</text>
<text class="ts" x="395" y="170" text-anchor="middle" dominant-baseline="middle">ByteBufOutputStream 包装</text>
<line class="la" x1="580" y1="158" x2="610" y2="158" marker-end="url(#arr-a)"/>
<rect class="b2" x="610" y="136" width="120" height="44" rx="9"/>
<text class="tb" x="670" y="158" text-anchor="middle" dominant-baseline="middle">1 次拷贝</text>
<text class="ts" x="380" y="208" text-anchor="middle">堆外 ByteBuf 时，路径 A 还多一次堆内到堆外的复制</text>
</svg>
<figcaption>图 2：少一次中间数组，省的不只是拷贝，还有一次短命对象的分配</figcaption>
</figure>

用 `ByteBufOutputStream` 把目标 buffer 包起来，让序列化器直接往里写，就能去掉中间数组：

```java
ByteBufOutputStream bos = new ByteBufOutputStream(out);
msg.writeTo(bos);              // 直接写进 ByteBuf，没有中间 byte[]
```

但这里要说一句实话：**这个优化的优先级很低**。在绝大多数服务里，序列化的开销远小于帧设计不合理、背压缺失、或者在 EventLoop 上做了阻塞调用带来的损失。顺序应该是：

1. 先确认帧大小合理、`maxFrameLength` 设对了；
2. 再确认背压生效、EventLoop 没被阻塞；
3. **压测数据指向序列化是热点时**，才来做这一层优化。

跳过前两步直接优化序列化，大概率是在一个占比 3% 的环节上省了 30%。

> [!TIP] 字段编号是协议资产
> 和数据库主键一样，编号的价值在于**稳定**。删字段时写 `reserved`，比"以后说不定还能再用"重要得多。

## 常见坑

1. **复用已删除的字段编号**
   现象：老消费者把新数据当成旧字段解析，拿到荒谬的值。
   原因：Protobuf 按编号认字段，编号就是身份。
   修复：删字段时写 `reserved`，让复用在编译期失败。

2. **在 JSON 协议里改字段名**
   现象：老消费者读到默认值，无任何报错。
   原因：JSON 的兼容性锚在名字上。
   修复：当成破坏性变更走双写流程，别当重构做。

3. **网关解析后重新序列化**
   现象：灰度期新字段被静默抹掉。
   原因：网关用的是旧版 `.proto` 生成类，或中间做了手工字段拷贝。
   修复：能不解析就不解析；必须解析就同步更新网关的 proto。

4. **用 Java 原生序列化收外部数据**
   现象：平时正常，直到被构造的字节流打穿。
   原因：反序列化会触发 classpath 上第三方类的调用链。
   修复：外部通信一律换 Protobuf；内网受控场景也要用白名单 `ClassResolver`。

5. **帧头没有版本号**
   现象：灰度出问题时无法按版本过滤，也说不清能不能停双写。
   原因：序列化框架的兼容性不提供版本可观测性。
   修复：帧头留 1 字节 version，并按版本打点。

6. **双写没有退出条件**
   现象：一年后旧格式代码还在，没人敢删。
   原因：开始时没定什么情况算结束。
   修复：事先写死退出条件，并以"旧格式读取量为 0"为准而不是"新版本占比"。

## 自测题

> [!QUESTION] Protobuf 和 JSON 的兼容性锚点有什么不同？改字段名会怎样？
> Protobuf 锚在字段编号上，名字不参与编码，改名是安全的；JSON 锚在字段名上，改名会让老消费者读到默认值且不报错，属于破坏性变更。

> [!QUESTION] 删除字段时为什么要写 `reserved`？
> 它的价值在编译期：别人想复用这个编号或名字时会直接编译失败。若被复用，老消费者会把新数据当成旧字段解析，产生隐蔽的错误值。

> [!QUESTION] 网关为什么要避免"反序列化—再序列化"？
> 网关若用旧版 `.proto` 生成类，或中间做了手工字段拷贝、格式转换，上游新加的字段会被静默抹掉，下游只会取到默认值，没有任何报错。

> [!QUESTION] 为什么不能用 Java 原生序列化处理外部输入？
> 反序列化过程会触发目标类的构造逻辑，攻击者可借助 classpath 上已有的第三方类拼出调用链，造成远程代码执行。风险与自己的代码质量无关，只能通过不用它来规避。

> [!QUESTION] 停止双写的判断依据，看"新版本占比"还是"旧格式读取量"？
> 看旧格式读取量。占比只反映你已知的消费者，读取量才覆盖所有消费者，包括被遗忘的定时任务。

> [!QUESTION] 序列化写入 ByteBuf 的优化该排在第几位？
> 最后。先确认帧大小与 `maxFrameLength` 合理、背压生效、EventLoop 没被阻塞；只有压测数据指向序列化是热点时才做，否则是在占比很小的环节上做优化。
