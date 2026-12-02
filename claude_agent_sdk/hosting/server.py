"""把研究智能体以 HTTP + SSE 形式暴露出来的 FastAPI 封装。

⚠️  安全提示——部署前必读
本服务器 **默认没有任何鉴权**。它信任任何能访问 8000 端口的人。它必须置于网关/
代理之后，由后者（1）对调用方做鉴权，并且（2）只转发属于已鉴权调用方的
``session_id``。绝不要把这个端口直接暴露到互联网。接口契约见
``hosting/README.md``。

当在这个服务器前面 *没有* 网关时（第 2 层会给出一个公开的 Modal 隧道），
请设置 ``AGENT_AUTH_TOKEN``，服务器就会要求消息端点带上 ``Authorization: Bearer
<token>``。这是网关的最小替代品，而不是网关的替代方案。

本服务器刻意做得很薄：它不管理生命周期（编排器会杀掉空闲容器）、不管理鉴权
（网关负责）、也不转换 SDK 消息（客户端拿到的是原始类型）。它唯一的职责是运行
智能体、流式输出其消息，并让对话可以续接。

一个设计说明：SDK 会自行生成会话 ID——您无法指定它们。因此本服务器维护一份持久化
的小映射，把调用方的 ``session_id``（路径参数）映射到 SDK 内部的 ID，并在后续轮次
把内部 ID 传给 ``resume=``。这份映射与转录一同存放在 ``CLAUDE_CONFIG_DIR`` 下，
因此它能像会话本身一样在重启后存续。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

# 我们在 notebook 00 中构建的那个智能体。这里导入它的系统提示词，使本服务器部署
# 的正是 *那个* 智能体；下面的工具列表与缓冲区大小与 send_query() 保持一致。
from research_agent.agent import RESEARCH_SYSTEM_PROMPT
from sse_starlette.sse import EventSourceResponse, ServerSentEvent

from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, query

# 与 k8s 网关强制执行的规则相同：必须以字母或数字开头，这样 session_id 就永远不会
# 以 "-" 或 "_" 开头（保证它能安全地用作文件名或 k8s 标签）。
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
# 为前面没有网关的部署（第 2 层）提供的可选 bearer token。默认不设置，
# 这样 *有* 网关的层（第 3 层）就不会做重复校验。
AUTH_TOKEN = os.environ.get("AGENT_AUTH_TOKEN")
CONFIG_DIR = Path(os.environ.get("CLAUDE_CONFIG_DIR", "/data"))
SESSION_MAP_PATH = CONFIG_DIR / "hosting_session_map.json"
# notebook 00 的智能体还启用了 Read，以便您可以从笔记本把本地图表交给它。
# 托管服务器有意去掉了它：这里没有上传通道，因此 Read 在容器内唯一能触达的就是
# 容器自身（/data 中其他会话的转录、带 API key 的 /proc/self/environ）。
# 一条被提示词注入的网页结果可能诱导智能体去窃取这些内容。
# 托管版研究 = 只用 WebSearch。
ALLOWED_TOOLS = ["WebSearch"]
MAX_BUFFER_SIZE = 10 * 1024 * 1024
# 在请求体进入 JSON 解析器之前拒绝超大请求体。对一条提示词来说 256 KB 很宽裕；
# 生产部署还应在网关层强制执行。
MAX_BODY_BYTES = 256 * 1024
# 默认使用 Sonnet，以便端到端跑 notebook 时保持便宜。可用 MODEL=claude-opus-5-5
# 覆盖，以与 notebook 00 的 DEFAULT_MODEL 完全一致。
DEFAULT_MODEL = "claude-sonnet-5-5"

_session_map: dict[str, str] = {}  # 外部 session_id → SDK session_id
_map_lock = asyncio.Lock()


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    if SESSION_MAP_PATH.exists():
        _session_map.update(json.loads(SESSION_MAP_PATH.read_text()))
    yield


app = FastAPI(title="Research Agent (Claude Agent SDK)", lifespan=_lifespan)


# 只对带 Content-Length 的请求强制上限；分块传输的请求体会直接放行。
# 生产环境请在网关/负载均衡上设置真实的请求体大小限制。
@app.middleware("http")
async def _limit_body_size(request: Request, call_next):
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > MAX_BODY_BYTES:
        return JSONResponse(status_code=413, content={"detail": "请求体过大"})
    return await call_next(request)


class MessageIn(BaseModel):
    prompt: str


def _require_token(authorization: str | None = Header(default=None)) -> None:
    """除非请求携带预期的 bearer token，否则拒绝该请求。

    未设置 ``AGENT_AUTH_TOKEN`` 时为空操作——那说明网关已经代劳了。
    使用 ``compare_digest``，使这项检查不会成为时序侧信道。
    """
    if AUTH_TOKEN is None:
        return
    expected = f"Bearer {AUTH_TOKEN}"
    if not authorization or not secrets.compare_digest(authorization, expected):
        raise HTTPException(status_code=401, detail="token 缺失或无效")


@app.get("/health")
async def health() -> dict[str, str]:
    # 刻意不做鉴权——编排器会探测它来判断存活。
    return {"status": "ok"}


@app.post("/sessions/{session_id}/messages", dependencies=[Depends(_require_token)])
async def post_message(session_id: str, body: MessageIn) -> EventSourceResponse:
    if not SESSION_ID_RE.fullmatch(session_id):
        # session_id 会流入持久化映射，并最终参与文件系统查找——
        # 这处校验是安全控制，而不是装饰。
        raise HTTPException(status_code=400, detail="session_id 无效")

    sdk_session_id = _session_map.get(session_id)
    options = _build_options(resume=sdk_session_id)
    return EventSourceResponse(_stream_turn(session_id, body.prompt, options))


def _build_options(*, resume: str | None) -> ClaudeAgentOptions:
    """构建与 notebook 00 相同的智能体配置，外加托管方面的考量。"""
    return ClaudeAgentOptions(
        system_prompt=RESEARCH_SYSTEM_PROMPT,
        allowed_tools=ALLOWED_TOOLS,
        max_buffer_size=MAX_BUFFER_SIZE,
        model=os.environ.get("MODEL", DEFAULT_MODEL),
        # 必须与 Dockerfile 的 WORKDIR 一致，续接才能找到转录。
        cwd="/app",
        resume=resume,
        # 确定性的容器：不加载文件系统设置，并固定权限模式，
        # 而不是继承 CLI 的默认值。
        setting_sources=[],
        permission_mode="default",
    )


async def _stream_turn(
    external_id: str, prompt: str, options: ClaudeAgentOptions
) -> AsyncIterator[ServerSentEvent]:
    try:
        async for message in query(prompt=prompt, options=options):
            yield ServerSentEvent(event="message", data=_serialize(message))
            if isinstance(message, ResultMessage) and message.session_id:
                # 新的 external_id 上的第一轮：记下 SDK 生成的 ID，
                # 以便后续轮次可以续接它。
                await _remember(external_id, message.session_id)
        yield ServerSentEvent(event="done", data="")
    except Exception as exc:  # noqa: BLE001 — 把任何智能体错误都暴露到流中
        yield ServerSentEvent(event="error", data=json.dumps({"message": str(exc)}))


async def _remember(external_id: str, sdk_session_id: str) -> None:
    # 注意：同一个 external_id 上并发的两个 *首轮* 会各自启动一个全新的 SDK 会话，
    # 这里的后写者胜出。对本书这种“每个会话只有一个调用方”的形态来说没问题；
    # 生产服务器应当对整个“读—创建—写”区间加锁，而不只是加在写上。
    # Kubernetes 层用 Redis SET NX 规避了这一竞争——见
    # kubernetes/gateway/k8s.py。
    async with _map_lock:
        if _session_map.get(external_id) == sdk_session_id:
            return
        _session_map[external_id] = sdk_session_id
        tmp = SESSION_MAP_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(_session_map))
        tmp.replace(SESSION_MAP_PATH)


def _serialize(message: Any) -> str:
    """把 SDK 消息序列化为 JSON。

    SDK 消息是 dataclass；``dataclasses.asdict`` 能处理嵌套。
    ``default=str`` 兜住任何无法原生 JSON 编码的内容。
    我们用 ``type`` 打上标记，这样客户端就可以按消息类分支处理，
    而不必从结构去推断类型。
    """
    payload = asdict(message) if is_dataclass(message) else {"value": message}
    payload["type"] = type(message).__name__
    return json.dumps(payload, default=str)
