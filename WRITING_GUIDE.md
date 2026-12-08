# 写作规范

面向资深 Java 工程师的 Netty 专题笔记（以 **Netty 4.1** 为准，必要时注明 4.2 / 5 的差异）。不堆 API 用法，围绕**线程归属、内存归属、异常归属**讲清机制与工程边界。**准确性优先**：类名、方法名、参数默认值、ChannelOption 名称必须是 Netty / JDK 真实存在的；不确定的细节写成「以所用版本源码为准」，不要编造。代码只作示意，要能编译的风格（真实类名、泛型、正确的 release 语义），控制在 40 行以内。

## 页面骨架（所有页面一致）

```markdown
---
level: 进阶            # 基础 / 进阶 / 深入 三选一
tags: [标签一, 标签二]
summary: 一句话说明这页能学到什么（30～60 字）。
---

# 页面标题（必须与 assets/nav.js 里的 title 一字不差）

> [!ABSTRACT] 一句话版本
> - 要点 1
> - 要点 2
> - 要点 3

## 一、……
## 二、……
## 三、……
## 四、……           （4～6 个编号小节，由浅入深）

## 例子：……          （一个带具体数字、能照着算 / 照着做的完整例子）

## 深化：……          （本页最值得继续往下讲的一个具体问题，不写套话）

## 常见坑

## 自测题

> [!QUESTION] 问题？
> 答案……
```

- 小节标题用「一、二、三……」，二级标题 `##`，需要时用三级 `###`。
- `## 常见坑` 和 `## 自测题` 必须有；自测题至少 4 个 `[!QUESTION]`，答案要具体（给数字、给原因），不要「见上文」。
- 每页至少 **2 张 SVG 图解**（见下），再配 1～3 张对比表格。
- 可用提示块：`> [!TIP]`（实践建议）、`> [!WARNING]`（注意）、`> [!CAUTION]`（危险 / 易坏硬件）、`> [!IMPORTANT]`、`> [!NOTE]`，标题写在同一行 `> [!TIP] 标题`。
- 代码块标注语言（`java`、`bash`、`text`、`properties`），长度控制在 40 行以内，带必要注释。
- 页内引用别的笔记：`[标题](#/路径)`，**只能链到 `assets/nav.js` 已登记的页面**。
- 篇幅：**每页 10～14 KB**（比现有页面更厚）。内容要「有料」：原理 → 推导 / 数字 → 代码 → 实测现象 → 排错，而不是罗列概念。

## 内容质量要求

1. **先讲为什么，再讲怎么做。** 每个机制回答：它解决什么问题？不这样做线上会出什么现象（延迟毛刺、内存泄漏、连接打满、CPU 100%）？
2. **讲清三个归属**：代码跑在哪个线程（EventLoop 还是业务线程）、ByteBuf 归谁释放、异常沿哪个方向传播、谁负责关连接。
3. **带数字。** 线程数、缓冲区大小、水位线、超时、QPS 与 p99、内存占用，用具体数值演算并写出算式。
4. **贴近线上现场。** 写真实会遇到的现象与排查手段（日志关键字、`LEAK:` 报告、jstack 里 EventLoop 线程状态、`ss -s` / `netstat` 输出）。
5. **对比与取舍。** 用表格对比相近方案（如 NIO vs Epoll vs io_uring、聚合 vs 流式处理），给出选型结论。
6. **典型错误写出错误代码和正确代码**。
7. 不要出现真实公司内部信息、客户名、账号、密钥；示例中的服务名、主题、域名一律虚构（`example.com`）。
8. 语言：简体中文，技术名词保留英文，语气像资深同事在讲，不说教。

## SVG 图解规范（`tools/check.py` 与 `tools/svgcheck.py` 会校验）

每张图写成：

```html
<figure class="fig">
<svg viewBox="0 0 760 210" class="dg" role="img" aria-label="图 1：一句话描述">
……形状与文字……
</svg>
<figcaption>图 1：标题，一句话说明这张图想让读者看到什么</figcaption>
</figure>
```

- `<svg>` 上**不要写 width / height**，只写 `viewBox="0 0 W H"`（宽度统一 760，高度按需），并带 `class="dg"`、`role="img"`、`aria-label`。
- **`<figure>` 内部不能有空行**。
- 只用这些元素：`rect`、`circle`、`line`、`text`、`a`；**不要写 `fill` / `stroke` / `style` / `font-size` 属性**，颜色全靠 class：
  - 方块：`b`（中性）、`b1`（蓝）、`b2`（绿）、`b3`（橙）、`b4`（红）、`b5`（紫）、`bg`（虚线分组框）、`bf`（强调实心）、`nf`（无填充）
  - 文字：`t`（正文）、`tb`（加粗）、`th`（标题 15px）、`ts`（小字 11.5px）、`ta`（强调色）、`tw`（白字，配 `bf`）、`tm`（等宽）
  - 线：`l`（实线）、`ld`（虚线）、`la`（强调色）；箭头 `marker-end="url(#arr)"` 或 `url(#arr-a)`
- 文字居中写 `text-anchor="middle" dominant-baseline="middle"`，坐标放在方块中心；一个方块里的文字宽度（中文约 1 字号 / 字，英文约 0.56 字号 / 字符）不要超过方块宽度。
- 适合画：线程 / 调用链图、Pipeline 事件流、时序图（客户端 ↔ 服务端报文往返）、状态机、内存布局（ByteBuf 读写指针、内存池 Arena/Chunk/Page）、架构图。
- 画完运行 `python tools/svgcheck.py docs/你的目录/你的页面.md`，直到 0 个问题。
- 可以参考现有页面里的图：`docs/core/reactor.md`、`docs/core/pipeline.md`、`docs/perf/backpressure.md`。

## 工具与自检

```bash
python tools/check.py            # 全站校验；只看和你页面相关的行，其余 MISSING 是别人的页面
python tools/svgcheck.py docs/<目录>/<文件>.md
```

- 校验里 `search-index.json 已过期` 不用管（统一由负责人最后重建）。
- 不要改 `assets/nav.js`、`assets/app.js`、`index.html`、`README.md` 和别人负责的页面；不要运行 git。
