---
level: 进阶
tags: [自定义协议, 帧设计, 压测, 灰度]
summary: 从帧设计到压测的自定义协议落地流程：字段取舍、版本协商、兼容测试、灰度与监控指标。
---

# 自定义协议：从帧设计到压测

> [!ABSTRACT] 一句话版本
> - 协议设计先定边界与版本，再定字段；字段能省则省，但版本号与请求 ID 必须留。
> - 帧头尽量定长，帧体按长度字段切分；字节序、符号位和最大长度要写进文档。
> - 协议上线前要用测试向量覆盖空包、边界包、超长包与旧版本包。

## 一、一个最小可用帧

```text
magic(2) | version(1) | type(1) | seq(4) | length(4) | body(length)
```

- `magic` 用于快速识别协议；
- `version` 用于路由解码器与灰度；
- `type` 区分请求/响应/心跳；
- `seq` 用于异步关联与幂等；
- `length` 只表示 body 长度。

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
<text class="ts" x="470" y="83" text-anchor="middle" dominant-baseline="middle">seq 4B</text>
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

## 二、字段取舍

| 字段 | 能否省略 | 理由 |
| --- | --- | --- |
| version | 不能 | 灰度与回滚必须有抓手 |
| seq | 不能 | 异步匹配、超时与幂等 |
| type | 视情况 | 单用途协议可省 |
| magic | 视情况 | 独占端口可省，混用端口建议保留 |

省字段带来的带宽收益，通常远小于排障成本。

## 三、上线前测试矩阵

- 空 body、1 字节、P99 长度、最大长度、超限长度；
- 半包到达、粘包到达、乱序到达；
- 旧版本客户端、未知 type、错误 magic；
- 心跳风暴与慢消费者。

## 四、监控指标

协议层至少暴露：解码失败数、未知版本数、未知 type 数、平均帧长、P99 帧长、心跳超时数。

> [!TIP] 协议指标早于业务指标
> 协议异常通常先于业务错误率上升，是很好的预警信号。

## 例子：一组测试向量

```text
Ping:   CA FE 01 01 00 00 00 01 00 00 00 00
Pong:   CA FE 01 02 00 00 00 01 00 00 00 00
Data:   CA FE 01 03 00 00 00 02 00 00 00 05 68 65 6C 6C 6F
BadMagic: 00 00 01 01 ... → 期望直接关闭连接
OldVersion: CA FE 00 01 ... → 期望按 v0 解码或明确拒绝
```

## 深化：协议文档要可执行

- 把测试向量写进文档，任何人都能用固定字节串验证实现。
- 字节序统一为大端，并在文档首行声明；混用字节序是最难查的错位之一。
- 保留字段编号与 type 值，废弃时标记 reserved。

> [!TIP] 先跑通再优化
> 先保证兼容与可观测，再考虑压缩帧头；协议错误代价远高于几个字节带宽。

## 进阶：帧长与吞吐

小帧会让每帧头开销占比升高，大帧会增加延迟与内存峰值。经验做法：

- 业务消息聚合到 1～8 KB 区间，减少 syscalls；
- 超大 payload 用分片协议，每片独立 seq 与 offset；
- 在压测中同时记录 p99 延迟与带宽利用率，找平衡点。

帧长度不是越大越好，它与超时重试成本直接相关。

## 常见坑

1. 帧头省掉版本号
2. seq 用时间戳代替导致重复
3. 不定义字节序
4. 测试只覆盖正常包
5. 超长帧后继续在同一连接上读

## 自测题

> [!QUESTION] 最小可用帧应包含哪些字段？
> magic、version、type、seq、length 与 body；单用途协议可省 magic/type，但 version 与 seq 建议保留。

> [!QUESTION] 为什么 version 字段不能省？
> 它用于路由解码器、统计版本分布、灰度双读与回滚判断。

> [!QUESTION] 上线前测试矩阵要覆盖哪些情况？
> 空包/边界/超长包、半包/粘包/乱序、旧版本/未知 type/错误 magic、心跳风暴与慢消费者。

> [!QUESTION] 协议层应该监控哪些指标？
> 解码失败数、未知版本数、未知 type 数、平均与 P99 帧长、心跳超时数。
