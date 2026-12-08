// Netty 专题笔记目录：按「NIO 基础 → 核心机制 → 编解码 → 传输 → 性能 → 稳定性 → 实战 → 源码与生态」排序
// 侧边栏与「上一篇 / 下一篇」的顺序就是推荐阅读顺序；叶子节点 path 对应 docs/<path>.md
window.NAV = [
  {
    id: 'overview', title: '总览与定位', desc: '先建立全局地图：Netty 解决了什么、在 Java 网络栈里处于哪一层、NIO 底座长什么样',
    children: [
      {
        title: '入门', children: [
          { title: '学习路线与版本选型', path: 'overview/roadmap' },
          { title: 'Netty 在 Java 网络栈中的位置', path: 'overview/position' },
          { title: '从 BIO 到 NIO：Selector、Channel 与 Buffer', path: 'overview/nio-basics' }
        ]
      }
    ]
  },
  {
    id: 'core', title: '核心机制', desc: 'Reactor、EventLoop、Pipeline、ByteBuf、Future 与 Handler 生命周期：Netty 的核心支柱',
    children: [
      {
        title: '线程与事件', children: [
          { title: 'Reactor 线程模型与 EventLoopGroup', path: 'core/reactor' },
          { title: 'NioEventLoop 内部：select、IO 与任务队列', path: 'core/eventloop' },
          { title: 'Future、Promise 与异步结果传递', path: 'core/future-promise' }
        ]
      },
      {
        title: '数据与管道', children: [
          { title: 'ChannelPipeline 与 Handler 责任链', path: 'core/pipeline' },
          { title: 'ByteBuf 深入：引用计数与内存视图', path: 'core/bytebuf' },
          { title: 'ChannelHandler 生命周期与上下文', path: 'core/handler-lifecycle' }
        ]
      },
      {
        title: '基础设施', children: [
          { title: 'FastThreadLocal、Recycler 与时间轮', path: 'core/utilities' }
        ]
      }
    ]
  },
  {
    id: 'codec', title: '编解码与协议', desc: '消息边界、帧设计、序列化，以及 HTTP、WebSocket、HTTP/2 等标准协议在 Netty 中的落地',
    children: [
      {
        title: '消息边界', children: [
          { title: '编解码器体系与消息边界', path: 'codec/overview' },
          { title: '粘包拆包：LengthFieldBasedFrameDecoder 实战', path: 'codec/framing' },
          { title: '协议版本、序列化与兼容性', path: 'codec/serialization' }
        ]
      },
      {
        title: '标准协议', children: [
          { title: 'HTTP 编解码：HttpServerCodec、聚合与分块传输', path: 'codec/http' },
          { title: 'WebSocket：握手、帧与消息推送', path: 'codec/websocket' },
          { title: 'HTTP/2：多路复用、流控与 Netty 实现', path: 'codec/http2' }
        ]
      }
    ]
  },
  {
    id: 'transport', title: '传输与安全', desc: 'Bootstrap、TCP 内核参数、Native 传输、UDP、连接池与 TLS：连接层面的性能与稳定性',
    children: [
      {
        title: '连接建立', children: [
          { title: 'Bootstrap 与连接建立', path: 'transport/bootstrap' },
          { title: 'TCP 参数与内核交互', path: 'transport/tcp-tuning' },
          { title: '客户端连接池与连接复用', path: 'transport/pool' }
        ]
      },
      {
        title: '传输实现', children: [
          { title: 'Native 传输：Epoll、KQueue 与 io_uring', path: 'transport/native' },
          { title: 'UDP 与 DatagramChannel', path: 'transport/udp' }
        ]
      },
      {
        title: '安全', children: [
          { title: 'TLS、SNI 与传输安全', path: 'transport/tls' }
        ]
      }
    ]
  },
  {
    id: 'perf', title: '性能与内存', desc: '零拷贝、内存池、线程隔离、背压与基准测试：把延迟和内存成本算清楚',
    children: [
      {
        title: '内存与拷贝', children: [
          { title: '零拷贝与 CompositeByteBuf', path: 'perf/zero-copy' },
          { title: '内存池、泄漏检测与直接内存', path: 'perf/memory' }
        ]
      },
      {
        title: '线程与流控', children: [
          { title: '业务线程池隔离：别阻塞 EventLoop', path: 'perf/threading' },
          { title: '写缓冲、水位线与背压', path: 'perf/backpressure' },
          { title: '性能瓶颈定位与基准测试', path: 'perf/benchmark' }
        ]
      }
    ]
  },
  {
    id: 'reliability', title: '稳定性工程', desc: '优雅关闭、心跳重连、限流防护、可观测与测试：让服务长期可靠运行',
    children: [
      {
        title: '生命周期', children: [
          { title: '优雅关闭与资源回收', path: 'reliability/shutdown' },
          { title: '心跳、重连与连接管理', path: 'reliability/heartbeat' }
        ]
      },
      {
        title: '保护', children: [
          { title: '流量整形、限流与过载保护', path: 'reliability/traffic' },
          { title: '安全防护：超大帧、慢连接与连接洪泛', path: 'reliability/defense' }
        ]
      },
      {
        title: '可观测与测试', children: [
          { title: '异常传播与线上故障定位', path: 'reliability/troubleshoot' },
          { title: '指标与可观测：连接、内存与 EventLoop 延迟', path: 'reliability/metrics' },
          { title: 'EmbeddedChannel 与 Handler 单元测试', path: 'reliability/testing' }
        ]
      }
    ]
  },
  {
    id: 'practice', title: '项目实战', desc: '长连接网关、RPC 骨架、IM 推送与 HTTP 代理，把机制串成可交付的系统',
    children: [
      {
        title: '实战', children: [
          { title: '长连接网关设计', path: 'practice/gateway' },
          { title: 'RPC 框架骨架：请求、路由与超时', path: 'practice/rpc' },
          { title: 'IM 推送服务：在线状态、消息投递与 ACK', path: 'practice/im' },
          { title: 'HTTP 反向代理：转发、背压与连接复用', path: 'practice/proxy' }
        ]
      }
    ]
  },
  {
    id: 'advanced', title: '深入与源码', desc: '自定义协议、源码阅读路径、主流框架里的 Netty 与面试题：从调用链理解设计意图',
    children: [
      {
        title: '深入', children: [
          { title: '自定义协议：从帧设计到压测', path: 'advanced/protocol' },
          { title: '源码阅读路线：从 accept 到 write', path: 'advanced/source' },
          { title: '主流框架里的 Netty：gRPC、Dubbo 与 Reactor Netty', path: 'advanced/ecosystem' },
          { title: 'Netty 面试高频题与答题思路', path: 'advanced/interview' }
        ]
      }
    ]
  }
];
