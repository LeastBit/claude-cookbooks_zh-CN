"""MongoDB Atlas 初始化辅助函数 + 共享的文档构造函数。

这些是 cookbook notebook 直接 import 而不作为教学内容展开的脚手架代码：写入种子数据、
创建向量索引与 Atlas Search 索引并等待它们既可查询、又已完成同步，以及预检检查。此外还包含
notebook 的 `record_decision` 处理器与 AP2 模块共用的小型 ID/时间戳构造函数和
决策/审计文档构造函数。检索流水线的构建函数与自定义工具处理器本身现在都内联在 notebook 中
（那才是教学内容）；`pymongo` 依然只会运行在边界属于您的那一侧。
"""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime, timedelta

from .config import (
    ANTHROPIC_AUTH_ENV,
    DEFAULT_MODEL,
    EMBED_DIM,
    REQUIRED_ENV,
    SEARCH_INDEX_NAME,
    VECTOR_INDEX_NAME,
    IndexTimeout,
)


def _new_id(prefix):
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def _now():
    return datetime.now(UTC)


def build_decision_doc(
    transaction_id,
    decision,
    *,
    confidence,
    risk_factors,
    reasoning,
    reviewed_by,
    decision_id=None,
    created_at=None,
) -> dict:
    return {
        "decision_id": decision_id or _new_id("dec"),
        "transaction_id": transaction_id,
        "decision": decision,
        "confidence_score": confidence,
        "risk_factors": list(risk_factors),
        "reasoning": reasoning,
        "reviewed_by": reviewed_by,
        "created_at": created_at or _now(),
    }


def build_audit_event(
    event_type,
    transaction_id,
    *,
    decision_id=None,
    severity="info",
    event_data=None,
    event_id=None,
    timestamp=None,
) -> dict:
    return {
        "event_id": event_id or _new_id("evt"),
        "timestamp": timestamp or _now(),
        "event_type": event_type,
        "transaction_id": transaction_id,
        "decision_id": decision_id,
        "severity": severity,
        "event_data": event_data or {},
    }


def resolve_model(env=None) -> str:
    import os

    return (env if env is not None else os.environ).get("COOKBOOK_MODEL", DEFAULT_MODEL)


def missing_required_env(env=None) -> list[str]:
    import os

    source = env if env is not None else os.environ
    return [name for name in REQUIRED_ENV if not source.get(name)]


def has_anthropic_auth(env=None) -> bool:
    """只要存在任一 Anthropic 认证信号（API key、auth token 或 profile）就返回 True。

    非 API key 的认证方式（例如 `ant` CLI 的 workload-identity federation）同样有效，
    因此这里是软检查：返回 False 只应给出警告而非阻断 —— SDK 仍会自行解析凭据。
    """
    import os

    source = env if env is not None else os.environ
    return any(source.get(name) for name in ANTHROPIC_AUTH_ENV)


def server_version(coll) -> str:
    return str(coll.database.command("buildInfo").get("version", "0.0"))


def prepare_seed(docs, *, now) -> list[dict]:
    prepared = []
    for doc in docs:
        doc = dict(doc)
        days = doc.pop("created_days_ago", 0)
        doc["created_at"] = now - timedelta(days=days)
        prepared.append(doc)
    return prepared


def seed_collection(coll, docs) -> int:
    coll.delete_many({})
    if docs:
        coll.insert_many(list(docs))
    return coll.count_documents({})


def ensure_indexes(
    coll, *, dim=EMBED_DIM, poll_interval=2.0, timeout_s=180.0, sleep=None, monotonic=None
) -> None:
    sleep = sleep or time.sleep
    monotonic = monotonic or time.monotonic
    coll.create_index("transaction_id", unique=True)
    existing = {idx["name"] for idx in coll.list_search_indexes()}
    if VECTOR_INDEX_NAME not in existing:
        coll.create_search_index(vector_index_model(dim))
    if SEARCH_INDEX_NAME not in existing:
        coll.create_search_index(search_index_model())
    deadline = monotonic() + timeout_s
    names = (VECTOR_INDEX_NAME, SEARCH_INDEX_NAME)
    while True:
        status = {idx["name"]: idx for idx in coll.list_search_indexes()}
        if all(status.get(n, {}).get("queryable") is True for n in names):
            break
        if monotonic() >= deadline:
            pending = [n for n in names if status.get(n, {}).get("queryable") is not True]
            raise IndexTimeout(f"{timeout_s} 秒内索引仍不可查询：{pending}")
        sleep(poll_interval)
    # 新写入的数据被索引摄取之前，`queryable` 就会变为 true，因此此时查询可能
    # 静默返回空结果。这里阻塞等待，直到两个索引确实都反映了已写入的种子文档。
    wait_for_index_sync(
        coll, deadline=deadline, poll_interval=poll_interval, sleep=sleep, monotonic=monotonic
    )


def wait_for_index_sync(
    coll, *, deadline=None, timeout_s=180.0, poll_interval=2.0, sleep=None, monotonic=None
) -> None:
    """阻塞等待，直到 Atlas Search 索引反映出当前文档。

    Atlas Search 与 Vector Search 都是最终一致的：索引一旦建好定义就会报告 ``queryable``，
    而这可能发生在它摄取最近写入的数据*之前*。在这个时间窗口内查询，即使数据已经存在也
    会返回空结果。这里会轮询一个向量探测查询和一个词法 ``exists`` 探测查询，直到两者都能
    命中（或集合确实为空），从而保证调用方永远不会查到滞后的索引。
    """
    sleep = sleep or time.sleep
    monotonic = monotonic or time.monotonic
    if deadline is None:
        deadline = monotonic() + timeout_s
    probe = coll.find_one({}, {"embedding": 1})
    if probe is None:
        return  # 尚未写入种子数据，无需等待
    qvec = probe["embedding"]
    vector_probe = [
        {
            "$vectorSearch": {
                "index": VECTOR_INDEX_NAME,
                "path": "embedding",
                "queryVector": qvec,
                "numCandidates": 100,
                "limit": 1,
            }
        },
        {"$limit": 1},
    ]
    lexical_probe = [
        {"$search": {"index": SEARCH_INDEX_NAME, "exists": {"path": "text"}}},
        {"$limit": 1},
    ]
    while True:
        vector_ready = bool(list(coll.aggregate(vector_probe)))
        lexical_ready = bool(list(coll.aggregate(lexical_probe)))
        if vector_ready and lexical_ready:
            return
        if monotonic() >= deadline:
            lagging = [
                name
                for name, ready in (
                    (VECTOR_INDEX_NAME, vector_ready),
                    (SEARCH_INDEX_NAME, lexical_ready),
                )
                if not ready
            ]
            raise IndexTimeout(f"索引在超时前仍未反映已写入的种子文档：{lagging}")
        sleep(poll_interval)


def vector_index_model(dim=EMBED_DIM) -> dict:
    return {
        "name": VECTOR_INDEX_NAME,
        "type": "vectorSearch",
        "definition": {
            "fields": [
                {
                    "type": "vector",
                    "path": "embedding",
                    "numDimensions": dim,
                    "similarity": "cosine",
                },
                {"type": "filter", "path": "status"},
            ]
        },
    }


def search_index_model() -> dict:
    return {
        "name": SEARCH_INDEX_NAME,
        "type": "search",
        "definition": {"mappings": {"dynamic": True}},
    }


def preflight(coll, *, expected_dim=EMBED_DIM) -> dict:
    issues: list[str] = []
    try:
        coll.database.command("ping")
    except Exception as exc:
        return {
            "ok": False,
            "issues": [f"无法连接 MongoDB（请检查 MONGO_URI / IP 白名单）：{exc}"],
        }
    indexes = {idx["name"]: idx for idx in coll.list_search_indexes()}
    for name in (VECTOR_INDEX_NAME, SEARCH_INDEX_NAME):
        index = indexes.get(name)
        if index is None:
            issues.append(
                f"缺少 MongoDB Atlas Search 索引 '{name}' —— 请创建它，并等待其变为可查询"
            )
        elif index.get("queryable") is not True:
            issues.append(f"索引 '{name}' 仍在构建中 —— 请等待其变为可查询")
    vector_index = indexes.get(VECTOR_INDEX_NAME)
    if vector_index is not None:
        definition = vector_index.get("latestDefinition") or vector_index.get("definition") or {}
        if not any(
            f.get("type") == "filter" and f.get("path") == "status"
            for f in definition.get("fields", [])
        ):
            issues.append(
                "向量索引缺少 `status` 过滤字段 —— 请用 vector_index_model() 重建"
            )
    return {"ok": not issues, "issues": issues}
