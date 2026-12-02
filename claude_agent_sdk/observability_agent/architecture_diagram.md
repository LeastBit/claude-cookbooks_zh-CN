# 可观测性智能体架构

```mermaid
graph TD
    User[用户] --> Agent[可观测性智能体]
    Agent --> GitHub[GitHub MCP 服务器]

    Agent --> Tools[工具]
    Tools --> WebSearch[网页搜索]
    Tools --> Read[读取文件]

    GitHub --> Docker[Docker 容器]
    Docker --> API[GitHub API]

    style Agent fill:#f9f,stroke:#333,stroke-width:3px
    style GitHub fill:#bbf,stroke:#333,stroke-width:2px
```


# 通信流程图

```mermaid
sequenceDiagram
    participant User as 用户
    participant Agent as 智能体
    participant MCP as GitHub MCP
    participant API as GitHub API

    User->>Agent: 询问仓库情况
    Agent->>MCP: 通过 Docker 连接
    Agent->>MCP: 请求数据
    MCP->>API: 获取信息
    API-->>MCP: 返回数据
    MCP-->>Agent: 处理结果
    Agent-->>User: 展示答案
```
