"""Acme 台席智能体：任务、系统提示词、模拟工具与评分器。仅使用标准库。参见本目录下的 README.md。"""

import json

# 以下名称是本包的公开名称，在此重新导出：故标注 "noqa: F401"。
from .grade import grade  # noqa: F401
from .prompt import NO_COMMENTARY, system_prompt  # noqa: F401
from .tools import DATA, RECORDERS, TOOL_NAMES, call_tool, is_terminal, tool_specs  # noqa: F401

TURN_CAP = 16  # 每次尝试的模型调用次数
NUDGE_MESSAGE = "请使用一个工具。最后调用该任务的记录工具来收尾。"
TURN_CAP_MESSAGE = "这是您最后一次查询。现在就用您最好的答案调用记录工具。"


def load_items(split):
    """data/<split>/ 中的任务。循环可读取的字段：id、type、level、cluster、claim_id、user_turn。"""
    return json.loads((DATA / split / "items.json").read_text())


def first_turn(item, *, prefetch=False, big_pages=False):
    """第一个用户轮次。启用 prefetch 时，应用会附上这类任务首先需要的内容：理赔记录，以及报价任务所需的估价单第 1 页。"""
    if not prefetch:
        return item["user_turn"]
    parts = [
        item["user_turn"],
        "已为您预先查询。",
        "get_claim:\n" + call_tool(item, "get_claim", {"claim_id": item["claim_id"]}),
    ]
    if item["type"] == "quote":
        parts.append(
            "get_estimate，第 1 页：\n"
            + call_tool(
                item, "get_estimate", {"claim_id": item["claim_id"], "page": 1}, big_pages=big_pages
            )
        )
    return "\n\n".join(parts)
