---
level: 进阶
tags: [序列化, Protobuf, 协议版本, 兼容性]
summary: 协议版本与序列化兼容：字段编号、向前向后兼容、未知字段处理与灰度发布时的双写策略。
---

# 协议版本、序列化与兼容性

> [!ABSTRACT] 一句话版本
> - 协议一旦上线，字段编号就不可复用；删除字段要标记 reserved，而不是直接抹掉。
> - Protobuf/Thrift 的兼容性来自「编号 + 可选字段」，不是来自类名或字段名。
> - 灰度期间要考虑双写双读：新写旧读、旧写新读都要能工作。

## 一、兼容性规则

| 变更 | 是否兼容 |
| --- | --- |
| 新增 optional 字段 | 向后兼容 |
| 删除字段但保留编号 reserved | 兼容 |
| 改字段类型（int32 → string） | 不兼容 |
| 复用已删除的编号 | 不兼容 |

把规则写进代码评审清单，比靠记忆可靠。

<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 1：版本字段是灰度与回滚的抓手，序列化兼容只是基础">
<text class="ts" x="380" y="24" text-anchor="middle">协议兼容是工程问题，不只是格式问题</text>
<rect class="b1" x="25" y="68" width="140" height="46" rx="9"/>
<rect class="b2" x="195" y="68" width="140" height="46" rx="9"/>
<rect class="b3" x="365" y="68" width="140" height="46" rx="9"/>
<rect class="b5" x="535" y="68" width="100" height="46" rx="9"/>
<rect class="b1" x="660" y="68" width="75" height="46" rx="9"/>
<line class="l" x1="165" y1="91" x2="195" y2="91" marker-end="url(#arr)"/>
<line class="l" x1="335" y1="91" x2="365" y2="91" marker-end="url(#arr)"/>
<line class="l" x1="505" y1="91" x2="535" y2="91" marker-end="url(#arr)"/>
<line class="l" x1="635" y1="91" x2="660" y2="91" marker-end="url(#arr)"/>
<text class="ts" x="95" y="82" text-anchor="middle" dominant-baseline="middle">帧头 version</text>
<text class="ts" x="95" y="101" text-anchor="middle" dominant-baseline="middle">路由解码器</text>
<text class="ts" x="265" y="82" text-anchor="middle" dominant-baseline="middle">新格式</text>
<text class="ts" x="265" y="101" text-anchor="middle" dominant-baseline="middle">新增字段</text>
<text class="ts" x="435" y="82" text-anchor="middle" dominant-baseline="middle">旧消费者</text>
<text class="ts" x="435" y="101" text-anchor="middle" dominant-baseline="middle">忽略未知字段</text>
<text class="ts" x="585" y="82" text-anchor="middle" dominant-baseline="middle">双写期</text>
<text class="ts" x="585" y="101" text-anchor="middle" dominant-baseline="middle">新旧并行</text>
<text class="ts" x="697" y="82" text-anchor="middle" dominant-baseline="middle">稳定后</text>
<text class="ts" x="697" y="101" text-anchor="middle" dominant-baseline="middle">停旧格式</text>
<rect class="bg" x="20" y="178" width="720" height="24" rx="7"/>
<text class="ts" x="380" y="190" text-anchor="middle" dominant-baseline="middle">编号不复用 · 未知字段透传 · 双写要有退出条件</text>
</svg>
<figcaption>图 1：版本字段是灰度与回滚的抓手，序列化兼容只是基础</figcaption>
</figure>

## 二、未知字段与透传

老版本收到新字段时，Protobuf 会保留未知字段；如果你在中间层做「解析后重新序列化」，要确保未知字段被透传，否则灰度期间新字段会被静默抹掉。

网关类服务尤其要注意：**不要做无意义的反序列化—再序列化**。

## 三、版本字段放在哪里

帧头里保留一个 `version` 字段，哪怕序列化框架已自带兼容性。

用途：路由到不同解码器、统计版本分布、灰度时判断是否需要双读。没有版本号，线上出问题时只能靠猜。

## 四、双写双读的代价

灰度期新服务同时写新旧两种格式，消费者按能力选择读取路径。代价是：

- 带宽与 CPU 上升；
- 两条路径的状态必须一致；
- 回滚时要确认旧格式仍在写。

> [!TIP] 给灰度设退出条件
> 明确「新版本占比 > 95% 且持续 24 小时」才停止双写，否则半年后没人敢删旧代码。

## 例子：一次不兼容变更

```proto
// v1
message Order { int32 id = 1; string status = 2; }
// v2 错误：把 status 改成 int32，编号仍是 2
message Order { int32 id = 1; int32 status = 2; }
```

旧消费者按 string 解析，读到的是乱码或解析失败。正确做法是新增 `int32 status_code = 3`，旧字段保留并 deprecated。

## 深化：兼容性测试的四个用例

- 新写旧读：新服务写、旧消费者读，不应崩溃；
- 旧写新读：旧服务写、新消费者读，新字段取默认值；
- 未知字段透传：中间层转发后新字段仍存在；
- 版本分布异常：旧版本占比突然回升时告警。

> [!TIP] 字段编号是协议资产
> 删除字段时保留 reserved 编号，比“以后可能会再用”更重要。

## 进阶：零拷贝序列化与堆外内存

将 Protobuf 序列化结果直接写入 ByteBuf 时，常见做法是 `toByteArray()` 再 `writeBytes()`，会产生一次堆内拷贝。

优化路径：

- 直接序列化到 `CodedOutputStream.newInstance(byteBuf.array(), offset, len)`（仅堆内 buffer）；
- 使用 `ByteBufOutputStream` 包装堆外 buffer，避免中间数组；
- 对热点消息做基准测试，确认序列化不是瓶颈再优化。

注意：序列化优化收益通常小于帧设计与背压调整，先量再改。

## 常见坑

1. 复用已删除的字段编号
2. 网关解析后重新序列化丢失未知字段
3. 帧头没有版本号
4. 灰度没有退出条件
5. 改字段类型却认为是兼容变更

## 自测题

> [!QUESTION] Protobuf 中哪些变更是兼容的？
> 新增 optional 字段、删除字段并保留编号 reserved；改字段类型或复用编号不兼容。

> [!QUESTION] 为什么网关要小心「解析后再序列化」？
> 可能丢失未知字段，导致灰度期间新版本写入的字段被静默抹掉。

> [!QUESTION] 为什么帧头仍要有版本号？
> 用于路由解码器、统计版本分布、判断灰度是否需要双读；序列化框架自身的兼容性不覆盖这些运维需求。

> [!QUESTION] 双写双读的退出条件应该怎么定？
> 例如新版本占比超过阈值并稳定一段时间（如 95% 持续 24 小时），再停止写旧格式。
