"""客户端与智能体 Pod 之间透明的 SSE 中继。

网关并不理解智能体的事件流——它只是原样转发字节。Pod 内的
``hosting/server.py`` 在 ``POST /sessions/{id}/messages`` 上使用 Server-Sent
Events；我们发起该请求，并把原始 SSE 字节转发给调用方，不做任何解析。
即使智能体的传输格式发生变化，本文件也无需改动。
"""

import json
import logging
from collections.abc import AsyncIterator

import httpx
from fastapi import HTTPException

logger = logging.getLogger(__name__)

AGENT_PORT = 8000

# 连接/写入/连接池都有超时，使失效的 Pod IP 能快速失败；读取不设超时，
# 因为一轮智能体执行合法地可能流式输出数分钟。
_TIMEOUT = httpx.Timeout(connect=10.0, read=None, write=10.0, pool=10.0)


async def relay_sse(
    pod_ip: str,
    session_id: str,
    body: dict,
) -> AsyncIterator[bytes]:
    """把请求体 POST 给智能体 Pod，返回原始 SSE 字节流。

    上游连接在**本协程返回之前**就已建立，因此失效或不可达的 Pod 会以干净的
    502 呈现给调用方，而不是在流中途断开连接（客户端看到的会是
    ``curl (18)``）。调用方 await 本协程，再把返回的迭代器包进
    ``StreamingResponse``，并设置 ``media_type="text/event-stream"``。

    ``aiter_raw()``（而非 ``aiter_lines()``）会精确保留多行 ``data:`` 负载
    和空行事件分隔符——不做任何重新组帧。
    """
    url = f"http://{pod_ip}:{AGENT_PORT}/sessions/{session_id}/messages"
    # 故意不使用 async with——客户端必须比 send(..., stream=True) 活得更久。
    client = httpx.AsyncClient(timeout=_TIMEOUT)
    try:
        req = client.build_request("POST", url, json=body)
        upstream = await client.send(req, stream=True)
    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
        await client.aclose()
        raise HTTPException(
            status_code=502,
            detail=f"智能体 Pod {pod_ip} 不可达：{exc}",
        ) from exc

    if upstream.status_code >= 400:
        body_bytes = await upstream.aread()
        await upstream.aclose()
        await client.aclose()
        raise HTTPException(
            status_code=502,
            detail=f"智能体 Pod 返回 {upstream.status_code}："
            f"{body_bytes.decode(errors='replace')[:200]}",
        )

    async def _stream() -> AsyncIterator[bytes]:
        try:
            async for chunk in upstream.aiter_raw():
                yield chunk
        except httpx.HTTPError as exc:
            # Pod 在流中途死亡（OOM 被杀、被驱逐）。HTTP 状态码已经发出，
            # 因此无法再返回 502——改为发送契约约定的 ``event: error`` 帧，
            # 而不是直接断开连接。
            logger.warning(f"来自 {pod_ip} 的上游流已中止：{exc!r}")
            payload = json.dumps({"message": f"智能体 Pod 流已中止：{exc}"})
            yield f"event: error\ndata: {payload}\n\n".encode()
        finally:
            await upstream.aclose()
            await client.aclose()

    return _stream()
