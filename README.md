# Netty Notes · 面向资深 Java 工程师的 Netty 专题笔记

在线阅读：https://hhb97.github.io/netty-notes/

不堆 API 用法，围绕**线程归属、内存归属、异常归属**讲清 Netty 的核心机制与工程边界。纯静态，无构建步骤。

共 **4 个顶部标签 / 8 个分类 / 42 篇**，侧边栏顺序即推荐阅读顺序（NIO 基础 → 核心机制 → 编解码 → 传输 → 性能 → 稳定性 → 实战 → 源码与生态）。

## 目录

| 顶部标签 | 分类（篇数） | 解决什么 |
| --- | --- | --- |
| **核心机制** | 总览与定位（3）、核心机制（7） | 版本选型、NIO 底座、Reactor 与 EventLoop 内部、Pipeline、ByteBuf、Future/Promise、FastThreadLocal / Recycler / 时间轮 |
| **协议与传输** | 编解码与协议（6）、传输与安全（6） | 消息边界、长度字段、序列化兼容、HTTP / WebSocket / HTTP2、Bootstrap、TCP 参数、连接池、Epoll / io_uring、UDP、TLS |
| **性能与稳定** | 性能与内存（5）、稳定性工程（7） | 零拷贝、内存池、业务线程隔离、背压、基准测试、优雅关闭、心跳重连、限流、安全防护、指标、故障定位、单元测试 |
| **实战与源码** | 项目实战（4）、深入与源码（4） | 长连接网关、RPC 骨架、IM 推送、HTTP 反向代理、自定义协议、源码调用链、gRPC / Dubbo / Reactor Netty、面试题 |

每篇包含：front matter、核心要点、原理图或调用链图、对比表格、**可照着做的「例子」**、**本页专属的「深化」**、常见坑、页尾自测题。自测题支持掌握度跟踪，浏览器按 1 / 3 / 7 / 14 / 30 天安排复习，进度只存本地。

「深化」不是套话：每页都写本页的边界与工程取舍，例如 NIO 空轮询修复、引用计数与 Arena 碎片、lengthAdjustment 的计算、TLS 会话恢复、背压与限流的区别、RPC 超时后的幂等语义、HTTP/2 流控窗口、连接池的健康检查。

## 工具链

```bash
python tools/gen_overview_core.py      # 总览 + 核心
python tools/gen_codec_transport.py    # 编解码 + 传输
python tools/gen_perf_reliability.py   # 性能 + 稳定性
python tools/gen_advanced_practice.py  # 深入 + 实战
python tools/build_index.py            # 搜索索引
python tools/check.py                  # 内容校验
python tools/svgcheck.py               # SVG 排版检查
```

`gen_*.py` 只生成最初的 24 篇页面（由 `tools/pagegen.py` 统一骨架）；其余页面是手写的，规范见 [WRITING_GUIDE.md](WRITING_GUIDE.md)。SVG 只使用 CSS 类着色，随明暗主题变化。

## 本地预览

```bash
python -m http.server 8000
```

打开 http://localhost:8000 。

## 新增笔记

1. 在 `docs/<分类>/` 下新建 `.md`，front matter 含 `level` / `tags` / `summary`；
2. 在 `assets/nav.js` 登记 `{ title: '标题', path: '分类/文件名' }`；新分类还需要在 `assets/app.js` 的 `TAB_GROUPS` 中挂载；
3. 按 [WRITING_GUIDE.md](WRITING_GUIDE.md) 写：页尾必须有 `## 常见坑`、`## 自测题`，每页至少 1 张 `<figure class="fig">`（新页面建议 2 张）；
4. 运行 `python tools/build_index.py && python tools/check.py && python tools/svgcheck.py`。

写作原则：**准确性优先**。具体 API、参数默认值与版本差异以所用 Netty 版本的官方文档与源码为准；文中代码用于说明机制与调用链。
