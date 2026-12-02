# 第 2 层 — Modal

通过 `modal.Sandbox` 在 [Modal](https://modal.com) 上运行 **同一个**
`hosting/Dockerfile` 镜像。您会得到一个公开的 HTTPS URL、缩容到零的能力，
而且无需管理任何基础设施。

## 前置条件

```bash
pip install modal
modal setup            # 打开浏览器完成身份验证
modal secret create anthropic ANTHROPIC_API_KEY="$ANTHROPIC_API_KEY"
```

## 部署

```bash
cd claude_agent_sdk/
python hosting/modal/modal_app.py
```

这会在 Modal 上远程构建该 Dockerfile（构建上下文 = `claude_agent_sdk/`，与本地
相同），启动一个运行 `serve` 的沙箱，并打印一个隧道 URL。

## 与它对话

部署脚本会打印一行 `url:` 和一行 `token:`。隧道 URL 是公开的，
因此服务器要求消息端点携带 bearer token（只有 `/health` 是开放的）：

```bash
curl -N -X POST "$MODAL_URL/sessions/demo-1/messages" \
  -H "Authorization: Bearer $MODAL_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"prompt":"最近有哪些 AI 智能体趋势？"}'
```

## 持久化

默认情况下 `modal_app.py` 会把一个 `modal.Volume` 挂载到 `/data`——与第 1 层相同的
`CLAUDE_CONFIG_DIR` 技巧。会话转录可以在沙箱重启后存续。

> **注意：** `modal.Volume` 具有显式的提交语义。如果您的负载有很多沙箱并发写入
> 很多会话，并且发现了写入丢失，请改用由 Modal `Dict` 或外部存储支撑的
> [`SessionStore`](https://code.claude.com/docs/en/agent-sdk/session-storage)——
> 第 3 层用的也是这个方案。

## 存活检查

Modal 会让沙箱一直运行，直到传给 `Sandbox.create` 的 `timeout=` 到期；它不会探测
`GET /health`。如果内部的服务器死掉，沙箱仍会保持运行，请求会一直失败直到超时把
它回收。对于比演示更长久的部署，请用自己的监控去探测 `/health`，
并在它不再响应时重建沙箱。

## 拆除

```bash
python hosting/modal/teardown.py
```

停止沙箱并移除卷，这样您就不会为闲置资源付费。
