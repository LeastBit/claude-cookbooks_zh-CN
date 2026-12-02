"""MongoDB-on-CMA cookbook 的种子数据加载器。

样本数据是 20 笔欺诈审核交易，带有预先计算好的 1024 维 Voyage 嵌入，
以逐行 JSON 纯文本形式存放在 ``example_data/mongodb_on_cma/`` 下。以纯文本形式提供
（而非内联的 gzip+base64 大块数据）可以让 notebook 更易读，也避免过长的 base64 字符串
触发密钥扫描器告警。
"""

from __future__ import annotations

import json
from pathlib import Path

# example_data/mongodb_on_cma/seed_transactions.jsonl，相对于本文件解析，
# 因此无论调用方的工作目录在哪里，加载器都能正常工作。
SEED_PATH = (
    Path(__file__).resolve().parent.parent
    / "example_data"
    / "mongodb_on_cma"
    / "seed_transactions.jsonl"
)


def load_seed(path: Path | str | None = None) -> list[dict]:
    """以字典列表的形式返回种子交易数据（每行 JSONL 对应一项）。"""
    p = Path(path) if path is not None else SEED_PATH
    with open(p, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]
