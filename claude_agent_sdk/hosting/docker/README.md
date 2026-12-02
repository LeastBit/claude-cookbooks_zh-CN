# 第 1 层 —— 本地 Docker

在本地运行共享镜像。有两条路径：

## 临时模式（无服务器）

一次提示词、一个进程，然后退出。适合任务型的工作（批处理、一次性分析），
这类场景没有需要恢复的对话。

```bash
cd claude_agent_sdk/
docker build -f hosting/Dockerfile -t research-agent .
docker run --rm \
  -e ANTHROPIC_API_KEY="$ANTHROPIC_API_KEY" \
  -e PROMPT="Claude Agent SDK 是什么？" \
  research-agent
```

## 混合模式（带服务器）

启动 FastAPI 服务器，并把 `./sessions` 挂载到 `/data`，使对话在容器重启后
依然保留。

```bash
cd claude_agent_sdk/hosting/docker/
docker compose up --build
```

然后，在另一个 shell 中：

```bash
curl -N -X POST http://localhost:8000/sessions/demo-1/messages \
  -H 'Content-Type: application/json' \
  -d '{"prompt":"最新的 AI 智能体趋势有哪些？"}'

# 追问——智能体记得第一轮对话：
curl -N -X POST http://localhost:8000/sessions/demo-1/messages \
  -H 'Content-Type: application/json' \
  -d '{"prompt":"详细讲讲其中第二个。"}'

curl http://localhost:8000/health
```

停止容器，再次执行 `docker compose up`，再发一条追问——智能体依然保有上下文，
因为 `./sessions` 把 `/data` 持久化了下来。
