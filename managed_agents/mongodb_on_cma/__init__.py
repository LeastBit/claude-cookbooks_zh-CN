"""MongoDB-on-CMA：欺诈审核智能体 cookbook 的脚手架代码。

教学代码都放在 notebook 里 —— 检索流水线的构建函数、自定义工具处理器，以及
`requires_action` 闸门循环都在那里内联定义。本包只保留 notebook 会 import、但不需要
作为教学内容展开的脚手架部分：

- ``config``       —— 可调参数、索引名称、服务器版本检查
- ``embeddings``   —— Atlas AI / Voyage 嵌入与重排（rerank）客户端
- ``tools``        —— Atlas 初始化（种子数据、索引、预检）+ 共享的决策/审计文档构造函数
- ``ap2_mandates`` —— AP2（Agent Payments Protocol）授权的签名与验证（加密黑盒）
- ``seed``         —— 加载纯文本形式的示例数据
"""

from __future__ import annotations

from .config import (
    DEFAULT_MODEL,
    EMBED_DIM,
    EMBED_MODEL,
    RERANK_MODEL,
    EmbeddingDimensionMismatch,
    IndexTimeout,
    supports_rank_fusion,
)
from .embeddings import (
    AtlasEmbeddingClient,
    embed_documents,
    embed_query,
    make_embedding_client,
    rerank,
)
from .seed import load_seed
from .tools import (
    build_audit_event,
    build_decision_doc,
    ensure_indexes,
    has_anthropic_auth,
    missing_required_env,
    preflight,
    prepare_seed,
    resolve_model,
    search_index_model,
    seed_collection,
    server_version,
    vector_index_model,
    wait_for_index_sync,
)

__all__ = [
    "AtlasEmbeddingClient",
    "DEFAULT_MODEL",
    "EMBED_DIM",
    "EMBED_MODEL",
    "EmbeddingDimensionMismatch",
    "IndexTimeout",
    "RERANK_MODEL",
    "build_audit_event",
    "build_decision_doc",
    "embed_documents",
    "embed_query",
    "ensure_indexes",
    "has_anthropic_auth",
    "load_seed",
    "make_embedding_client",
    "missing_required_env",
    "preflight",
    "prepare_seed",
    "rerank",
    "resolve_model",
    "search_index_model",
    "seed_collection",
    "server_version",
    "supports_rank_fusion",
    "vector_index_model",
    "wait_for_index_sync",
]
