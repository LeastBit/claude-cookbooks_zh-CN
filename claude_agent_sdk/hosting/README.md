# 托管研究智能体

本目录把
[`00_The_one_liner_research_agent.ipynb`](../00_The_one_liner_research_agent.ipynb)
中的研究智能体分三层部署：本地 Docker、Modal 和 Kubernetes。智能体、容器镜像与
HTTP 接口在三个层中都是 **相同的**——只有容器周边的运维机制不同。

完整叙述请阅读 [`07_Hosting_the_agent.ipynb`](../07_Hosting_the_agent.ipynb)。

## 接口契约

三个层都遵循这一契约。Kubernetes 网关据此进行路由。

```
智能体镜像暴露：

  GET  /health
       → 200 {"status": "ok"}
       供编排使用的存活检查。

  POST /sessions/{session_id}/messages
       Body: {"prompt": "<user message>"}
       → 200 text/event-stream
         event: message  — data 是一条序列化后的 SDK 消息
                           （SystemMessage | AssistantMessage | ResultMessage）
         event: done     — 本轮结束
         event: error    — data 为 {"message": "..."}
       会话存在则续接，不存在则创建。
       流中只包含新一轮的事件，不含历史。

  session_id 必须匹配 ^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$。不合法 → 400。

  端口：8000
  必需环境变量：ANTHROPIC_API_KEY
  可选环境变量：MODEL（默认：claude-sonnet-5-5）、
                CLAUDE_CONFIG_DIR（默认：/data——挂载它以实现持久化）、
                AGENT_AUTH_TOKEN（设置后 /sessions/* 需要
                                  Authorization: Bearer <token>；/health 仍开放）

  ⚠️  安全提示：本服务器默认没有鉴权。它必须置于网关/代理之后，由后者
      （1）对调用方做鉴权，并且（2）只转发属于已鉴权调用方的
      session_id。不要直接把 8000 端口暴露到互联网。

      如果前面没有网关（第 2 层：Modal 会给出一个公开隧道），请设置
      AGENT_AUTH_TOKEN。它只是最小替代品，而非替代方案——它并不会把
      session_id 限定到具体调用方。

  生命周期：服务器不会自行终止。空闲容器的清理由编排器负责。
```

## 目录结构

```
hosting/
  README.md            ← 本文件
  Dockerfile           ← 共用的智能体镜像（构建上下文 = claude_agent_sdk/）
  Dockerfile.dockerignore
  server.py            ← FastAPI + SSE 服务器（混合模式路径）
  run_once.py          ← 短生命周期路径：一次提示词，打印结果，退出
  entrypoint.sh        ← 分发：一次性运行还是启动服务器
  requirements.txt
  .env.example         ← ANTHROPIC_API_KEY、MODEL
  docker/              ← 第 1 层：本地 Docker / docker-compose
  modal/               ← 第 2 层：Modal 沙箱
  kubernetes/          ← 第 3 层：在您自己的 k8s 集群上每个会话一个 pod
```

## 构建

Docker 构建上下文是 **上层** 目录（`claude_agent_sdk/`），而不是 `hosting/`，
因为镜像需要把 `research_agent/` 和 `utils/` 与 `hosting/` 放在一起：

```bash
cd claude_agent_sdk/
docker build -f hosting/Dockerfile -t research-agent .
```

> 构建会使用同级的 `Dockerfile.dockerignore`（注意文件名带前缀），
> 这要求启用 BuildKit——即 Docker 23.0+ 与 Docker Desktop 的默认构建器。
> 在较旧的引擎上，请用 `DOCKER_BUILDKIT=1` 运行构建。
