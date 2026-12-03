// Netty 专题笔记目录：面向资深 Java 工程师，按「核心 → 协议 → 性能 → 实战」组织
window.NAV = [
  {
    id: 'overview', title: '总览与定位', desc: '先建立全局地图：Netty 解决了什么、在 Java 网络栈里处于哪一层',
    children: [
      { title: '入门', children: [
        { title: '学习路线与版本选型', path: 'overview/roadmap' },
        { title: 'Netty 在 Java 网络栈中的位置', path: 'overview/position' }
      ]}
    ]
  },
  {
    id: 'core', title: '核心机制', desc: 'Reactor、Pipeline、ByteBuf、Future 与 Handler 生命周期：Netty 的五根支柱',
    children: [
      { title: '线程与事件', children: [
        { title: 'Reactor 线程模型与 EventLoopGroup', path: 'core/reactor' },
        { title: 'Future、Promise 与异步结果传递', path: 'core/future-promise' }
      ]},
      { title: '数据与管道', children: [
        { title: 'ChannelPipeline 与 Handler 责任链', path: 'core/pipeline' },
        { title: 'ByteBuf 深入：引用计数与内存视图', path: 'core/bytebuf' },
        { title: 'ChannelHandler 生命周期与上下文', path: 'core/handler-lifecycle' }
      ]}
    ]
  },
  {
    id: 'codec', title: '编解码与协议', desc: '消息边界、帧设计、序列化与版本兼容：协议层的工程取舍',
    children: [
      { title: '消息边界', children: [
        { title: '编解码器体系与消息边界', path: 'codec/overview' },
        { title: '粘包拆包：LengthFieldBasedFrameDecoder 实战', path: 'codec/framing' }
      ]},
      { title: '协议演进', children: [
        { title: '协议版本、序列化与兼容性', path: 'codec/serialization' }
      ]}
    ]
  },
  {
    id: 'transport', title: '传输与安全', desc: 'Bootstrap、TCP 内核参数、Epoll 与 TLS：连接层面的性能与稳定性',
    children: [
      { title: '连接建立', children: [
        { title: 'Bootstrap 与连接建立', path: 'transport/bootstrap' },
        { title: 'TCP 参数与内核交互', path: 'transport/tcp-tuning' }
      ]},
      { title: '安全', children: [
        { title: 'TLS、SNI 与传输安全', path: 'transport/tls' }
      ]}
    ]
  },
  {
    id: 'perf', title: '性能与内存', desc: '零拷贝、内存池、背压与基准测试：把延迟和内存成本算清楚',
    children: [
      { title: '内存与拷贝', children: [
        { title: '零拷贝与 CompositeByteBuf', path: 'perf/zero-copy' },
        { title: '内存池、泄漏检测与直接内存', path: 'perf/memory' }
      ]},
      { title: '流控与度量', children: [
        { title: '写缓冲、水位线与背压', path: 'perf/backpressure' },
        { title: '性能瓶颈定位与基准测试', path: 'perf/benchmark' }
      ]}
    ]
  },
  {
    id: 'reliability', title: '稳定性工程', desc: '优雅关闭、心跳重连与故障定位：让服务长期可靠运行',
    children: [
      { title: '生命周期', children: [
        { title: '优雅关闭与资源回收', path: 'reliability/shutdown' },
        { title: '心跳、重连与连接管理', path: 'reliability/heartbeat' }
      ]},
      { title: '可观测', children: [
        { title: '异常传播与线上故障定位', path: 'reliability/troubleshoot' }
      ]}
    ]
  },
  {
    id: 'advanced', title: '深入与源码', desc: '自定义协议落地与源码阅读路径，从调用链理解设计意图',
    children: [
      { title: '深入', children: [
        { title: '自定义协议：从帧设计到压测', path: 'advanced/protocol' },
        { title: '源码阅读路线：从 accept 到 write', path: 'advanced/source' }
      ]}
    ]
  },
  {
    id: 'practice', title: '项目实战', desc: '长连接网关与 RPC 骨架，把机制串成可交付的系统',
    children: [
      { title: '实战', children: [
        { title: '长连接网关设计', path: 'practice/gateway' },
        { title: 'RPC 框架骨架：请求、路由与超时', path: 'practice/rpc' }
      ]}
    ]
  }
];
