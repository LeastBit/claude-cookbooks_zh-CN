"""
Agent SDK 托管 cookbook 中 Kubernetes 层的网关服务。

这是客户端直接对话的唯一入口。它负责：
  1. 把 ``session_id`` 映射到智能体 pod（Redis），并通过 k8s.py 按需创建 pod。
  2. 把 ``POST /sessions/{id}/messages`` 中继到正确的 pod，并把 SSE 响应原样
     流式返回（proxy.py）。
  3. 回收空闲时间超过 ``IDLE_TIMEOUT_S`` 的 pod。

架构：
  Client <--HTTP/SSE--> Gateway (本文件) <--HTTP/SSE--> Agent Pod（每个会话一个）

Redis 只存储路由元数据（pod IP、时间戳）。网关是无状态的——
您可以在负载均衡后面运行多个副本。
"""

import asyncio
import logging
import os
import re
import secrets
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import redis.asyncio as redis
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from k8s import (
    create_agent_pod,
    delete_agent_pod,
    get_pool_status,
    initialize_standby_pool,
)
from proxy import relay_sse

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------

REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379")

# 连续这么多秒没有流量的智能体 pod 会被删除。对交互式会话来说，900 秒（15 分钟）
# 是合理的默认值；若是长时间运行的自主任务，请调大。活跃时间是在请求 *到达* 时
# 打上的，而不是在流进行中——请把这个值设在远大于您最长预期轮次的位置。
IDLE_TIMEOUT_S = int(os.getenv("IDLE_TIMEOUT_S", "900"))

# 一个请求最多等待另一个进行中的请求完成同一会话 pod 的供给多久
# （见 _ensure_session_pod）。
PROVISION_TIMEOUT_S = 180

# 在请求体到达 JSON 解析器或智能体 pod 之前就拒绝超大请求体。
# 对一条提示词来说，256 KB 已经很宽裕了。
MAX_BODY_BYTES = 256 * 1024

# 静态 bearer token → 租户映射，例如 ``GATEWAY_TENANTS="tokenA:alice,tokenB:bob"``。
# 每个请求（/health 除外）都必须带上匹配其中某一项的
# ``Authorization: Bearer <token>``；匹配到的租户即成为调用方身份，
# 会话也归属于它。不设置 = 不做鉴权、所有请求共用一个租户——
# 这只适合本地随手调试，绝不可用于任何他人可达的部署。
# token 为空的配对（":alice"）会被丢弃而不是建立映射——
# 空键会让空的 Authorization 头变成有效凭据。
_TOKEN_TO_TENANT: dict[str, str] = {}
for _pair in os.getenv("GATEWAY_TENANTS", "").split(","):
    _parts = _pair.split(":", 1)
    if len(_parts) != 2:
        continue
    _token, _tenant = _parts[0].strip(), _parts[1].strip()
    if not _token:
        continue
    _TOKEN_TO_TENANT[_token] = _tenant
logger.info("gateway: 已加载 %d 个租户 token", len(_TOKEN_TO_TENANT))

# 会话 ID 必须匹配该模式，以防路径穿越 / 标签滥用。
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def _validate_session_id(session_id: str) -> str:
    if not _SESSION_ID_RE.match(session_id):
        raise HTTPException(
            status_code=400,
            detail="无效的 session_id：允许 1-64 个字母数字、连字符或下划线",
        )
    return session_id


# 模块级 Redis 客户端——``from_url()`` 不会打开 socket；
# 连接池在第一次 await 时才惰性拨号。
redis_client: redis.Redis = redis.from_url(REDIS_URL, decode_responses=True)


# ---------------------------------------------------------------------------
# 生命周期
# ---------------------------------------------------------------------------


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """启动时：预热待命池并启动空闲回收器。
    关闭时：停止回收器并关闭 Redis。
    """
    await initialize_standby_pool()
    reaper = asyncio.create_task(_reap_idle_loop())
    yield
    reaper.cancel()
    await redis_client.aclose()


app = FastAPI(title="Claude Agent Gateway (k8s)", lifespan=lifespan)


# 只对带 Content-Length 的请求强制上限；分块传输的请求体会直接放行。
# 生产环境请在网关/负载均衡上设置真实的请求体大小限制。
@app.middleware("http")
async def _limit_body_size(request: Request, call_next):
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > MAX_BODY_BYTES:
        return JSONResponse(status_code=413, content={"detail": "请求体过大"})
    return await call_next(request)


# ---------------------------------------------------------------------------
# 鉴权
# ---------------------------------------------------------------------------


def authenticate(request: Request) -> str:
    """返回调用方的租户 id。请把这里换成您自己的 IdP。

    本演示强制租户隔离：``GATEWAY_TENANTS`` 中的每个 bearer token 映射到一个
    租户，每个会话归属于创建它的租户，携带其他租户 token 的调用方会得到 403。
    不真实的部分是凭据本身——一个静态 token 表，没有签发、轮换或吊销机制。
    生产部署应在此校验 OIDC/JWT/mTLS 凭据并从其声明中推导出租户；
    下游的归属检查可以完全保持不变。
    """
    if not _TOKEN_TO_TENANT:
        return "anonymous"  # 未设置 GATEWAY_TENANTS——开放访问，单一租户
    auth = request.headers.get("authorization", "")
    presented = auth.removeprefix("Bearer ") if auth.startswith("Bearer ") else ""
    if not presented:
        raise HTTPException(status_code=401, detail="未授权")
    # 对每一项都做 compare_digest，避免查表成为时序侧信道。
    matched: str | None = None
    for token, tenant in _TOKEN_TO_TENANT.items():
        if secrets.compare_digest(presented, token):
            matched = tenant
    if matched is None:
        raise HTTPException(status_code=401, detail="未授权")
    return matched


# ---------------------------------------------------------------------------
# 健康检查
# ---------------------------------------------------------------------------


@app.get("/health")
async def health():
    """存活/就绪探针。不做鉴权，以便 kubelet 调用。"""
    return {"status": "healthy", "timestamp": datetime.now(UTC).isoformat()}


# ---------------------------------------------------------------------------
# 会话 → pod 映射
# ---------------------------------------------------------------------------


async def _owned_pod_ip(session_id: str, tenant: str) -> str | None:
    """若会话存在且属于 ``tenant``，返回其 pod IP。

    返回 ``None`` 表示会话尚不存在——调用方可以创建它并成为其所有者。
    若会话存在但由其他租户创建，则返回 403：这正是网关存在所要执行的归属检查，
    而且它在 *每一次* 查找时都会运行，不只是在创建时。
    """
    data = await redis_client.hgetall(f"session:{session_id}")
    if not data:
        return None
    if data.get("tenant") != tenant:
        raise HTTPException(status_code=403, detail="该会话属于其他租户")
    return data.get("pod_ip")


async def _ensure_session_pod(session_id: str, tenant: str) -> str:
    """查找或供给某个会话的 pod。返回其 IP。

    Redis 哈希 ``session:{id}`` 是路由 *以及* 归属的唯一真相来源：第一个向某个
    ``session_id`` 发起 POST 的租户被记录为它的所有者，之后每次查找都会重新核对
    调用方是否匹配。

    每个会话用一把 ``SET NX`` 锁来守护供给过程：没有它，当第一个请求仍在等待 pod
    时到来的客户端重试，会为同一个会话再认领 *第二个* pod，并一直泄漏到空闲回收器
    运行。竞争失败的一方转而等待胜者写下的映射出现——之后仍然要经过归属检查，
    因此两个租户同时抢建同一个 ``session_id`` 也无法共用一个 pod。
    """
    pod_ip = await _owned_pod_ip(session_id, tenant)
    if pod_ip:
        return pod_ip

    lock_key = f"session:{session_id}:provisioning"
    got_lock = await redis_client.set(lock_key, "1", nx=True, ex=PROVISION_TIMEOUT_S)
    if not got_lock:
        for _ in range(PROVISION_TIMEOUT_S):
            await asyncio.sleep(1)
            pod_ip = await _owned_pod_ip(session_id, tenant)
            if pod_ip:
                return pod_ip
        raise HTTPException(status_code=503, detail="会话 pod 仍在启动，请稍后重试")

    try:
        pod_ip = await create_agent_pod(session_id)
        now = datetime.now(UTC).isoformat()
        await redis_client.hset(
            f"session:{session_id}",
            mapping={
                "id": session_id,
                "tenant": tenant,
                "status": "active",
                "pod_ip": pod_ip,
                "created_at": now,
                "last_activity": now,
            },
        )
        await redis_client.sadd("sessions:active", session_id)
        return pod_ip
    finally:
        await redis_client.delete(lock_key)


# ---------------------------------------------------------------------------
# 唯一重要的那条路由
# ---------------------------------------------------------------------------


@app.post("/sessions/{session_id}/messages")
async def post_message(
    session_id: str,
    request: Request,
    tenant: str = Depends(authenticate),
):
    """把一轮对话转发给会话的智能体 pod，并把 SSE 流式返回。

    路径与形态同 ``hosting/server.py``（第 1/2 层），因此针对 Docker 或 Modal 层
    编写的客户端代码在这里无需改动即可工作——只有 base URL 会变。对某个
    ``session_id`` 的第一次 POST 会让调用方的租户成为其所有者；此后其他租户会
    得到 403。
    """
    _validate_session_id(session_id)
    body = await request.json()
    pod_ip = await _ensure_session_pod(session_id, tenant)
    await redis_client.hset(f"session:{session_id}", "last_activity", datetime.now(UTC).isoformat())
    try:
        stream = await relay_sse(pod_ip, session_id, body)
    except HTTPException as exc:
        if exc.status_code != 502:
            raise
        # 映射的 pod 已消失（被驱逐、被 OOM 杀死、节点重启），但 Redis 记录比它
        # 活得更久。删除这个已死的 pod 对象（若它已不存在则为空操作），只丢弃
        # 过期的 ``pod_ip`` 字段——保留哈希中的其余内容意味着会话永远不会变成
        # 无主状态，因此其他租户无法在恢复过程中抢走这个 id——然后重新供给一个
        # 新 pod，只试一次。没有这段逻辑的话，该会话上的每个请求都会持续 502，
        # 直到空闲回收器恰好把它清理掉。
        logger.warning(f"会话 {session_id} 的 pod 映射已失效；正在重新供给")
        await delete_agent_pod(session_id)
        await redis_client.hdel(f"session:{session_id}", "pod_ip")
        pod_ip = await _ensure_session_pod(session_id, tenant)
        stream = await relay_sse(pod_ip, session_id, body)
    return StreamingResponse(stream, media_type="text/event-stream")


@app.delete("/sessions/{session_id}")
async def delete_session(
    session_id: str,
    tenant: str = Depends(authenticate),
):
    """删除会话的 pod 并遗忘其映射。

    仅限所有者：删除他人的会话与读取它一样，都是越权。删除一个不存在的会话会
    返回 200 空操作，好让客户端无需特判即可重试——而且它绝不能触碰集群，
    否则可能杀掉另一个租户仍在供给的 pod（pod 先于其 Redis 记录存在）。
    """
    _validate_session_id(session_id)
    if not await redis_client.exists(f"session:{session_id}"):
        return {"status": "deleted"}  # 不存在——无事可做，不触碰任何东西
    await _owned_pod_ip(session_id, tenant)  # 调用方不是所有者时返回 403
    await delete_agent_pod(session_id)
    await redis_client.delete(f"session:{session_id}")
    await redis_client.srem("sessions:active", session_id)
    return {"status": "deleted"}


@app.get("/api/pool")
async def pool_status(_tenant: str = Depends(authenticate)):
    """待命池大小——便于监控。"""
    return await get_pool_status()


# ---------------------------------------------------------------------------
# 空闲回收器
# ---------------------------------------------------------------------------


async def _reap_idle_loop():
    """后台任务：删除会话空闲过久的 pod。

    没有它，每个会话都会永久占用一个 pod（及其 CPU/内存请求）。
    每 60 秒运行一次；每轮检查所有活跃会话的 ``last_activity``，
    回收任何超过超时阈值的会话。

    Pod 删除与 Redis 清理都是幂等的（404 会被吞掉），因此多个网关副本同时运行
    这个循环是安全的——它们只是竞相达到同一个结果。
    """
    while True:
        try:
            now = datetime.now(UTC)
            for session_id in await redis_client.smembers("sessions:active"):
                last = await redis_client.hget(f"session:{session_id}", "last_activity")
                if not last:
                    continue
                idle = (now - datetime.fromisoformat(last)).total_seconds()
                if idle > IDLE_TIMEOUT_S:
                    logger.info(f"正在回收空闲会话 {session_id}（已空闲 {idle:.0f} 秒）")
                    await delete_agent_pod(session_id)
                    await redis_client.delete(f"session:{session_id}")
                    await redis_client.srem("sessions:active", session_id)
        except Exception:
            logger.exception("空闲回收轮次失败")
        await asyncio.sleep(60)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8080)  # noqa: S104 — 容器内部服务
