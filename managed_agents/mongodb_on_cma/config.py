"""MongoDB-on-CMA cookbook 的共享配置。

检索、工具与 AP2 各模块共用的可调参数、索引名称、阈值，以及服务器版本检查。
本模块刻意保持轻依赖，以便其他模块可以自由引用。
"""

from __future__ import annotations

DEFAULT_MODEL = "claude-haiku-5-5"
EMBED_MODEL = "voyage-4-large"
EMBED_DIM = 1024
RERANK_MODEL = "rerank-2.5"
DECIDED_STATUSES = ("approved", "rejected", "escalated", "completed")
VECTOR_INDEX_NAME = "transactions_vector_index"
SEARCH_INDEX_NAME = "transactions_search_index"
LEXICAL_PATHS = ["text", "sender.name", "recipient.name"]
PROJECT_FIELDS = ["transaction_id", "text", "amount", "sender", "recipient", "decision"]
# MONGO_URI 是必填项：它是本 cookbook 所掌握的宿主机侧数据通路。
# 对 Anthropic 的认证则刻意不强制要求 —— SDK 会自行解析 API key、auth token 或
# profile（例如 `ant` CLI 的 workload-identity federation），因此我们只做软检查、
# 只要出现其中任一信号即可，而不强求 ANTHROPIC_API_KEY。
REQUIRED_ENV = ("MONGO_URI",)
ANTHROPIC_AUTH_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE")

ATLAS_EMBEDDINGS_URL = "https://ai.mongodb.com/v1/embeddings"
ATLAS_RERANK_URL = "https://ai.mongodb.com/v1/rerank"


class EmbeddingDimensionMismatch(RuntimeError): ...


class IndexTimeout(RuntimeError): ...


def _parse_major_minor(version: str) -> tuple[int, int]:
    parts = str(version).split(".")
    try:
        return (int(parts[0]), int(parts[1]) if len(parts) > 1 else 0)
    except (ValueError, IndexError):
        return (0, 0)


def supports_rank_fusion(version: str) -> bool:
    return _parse_major_minor(version) >= (8, 0)
