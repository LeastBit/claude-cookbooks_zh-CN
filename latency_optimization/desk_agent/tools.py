"""八个模拟工具：五个查询工具和三个记录工具。每个工具都是 (item, arguments) 的纯函数：不读时钟、不用随机数、除本包自带的数据文件外不做任何 I/O。"""

import json
import re
from functools import cache
from pathlib import Path

from .prompt import PARTS, PARTS_HEAD, TEMPLATES

DATA = Path(__file__).parent / "data"
RECORDERS = {"quote": "submit_quote", "prescreen": "submit_prescreen", "letter": "submit_letter"}
SIZES = {
    False: dict(est=15, rows=10, parts=20),
    True: dict(est=30, rows=20, parts=40),
}  # 以 big_pages 为键。页面足够小，最长的估价单和台账搜索都要翻好几页
LEDGER_COLS = ["claim", "policyholder", "loss date", "type", "status", "paid", "shop", "SIU flag"]
_S, _I, _BOOL = {"type": "string"}, {"type": "integer", "minimum": 1}, {"type": "boolean"}
_IDS = {"type": "array", "items": {"type": "string"}}


def _spec(name, description, props, required):
    return {
        "name": name,
        "description": description,
        "input_schema": {"type": "object", "properties": props, "required": required},
    }


def tool_specs(*, big_pages=False):
    z = SIZES[bool(big_pages)]
    return [
        _spec(
            "get_claim",
            "理赔记录。对于正在结算的理赔：保单、车辆、损失事实、其他费用和档案备注。对于正在预筛的理赔：保单持有人、损失日期和维修厂。对于已裁定的理赔：裁定记录。",
            {"claim_id": _S},
            ["claim_id"],
        ),
        _spec(
            "get_estimate",
            f"在册的维修估价单，每页 {z['est']} 行。每页都会说明总页数。计费总额和任何补充说明都在最后一页。",
            {"claim_id": _S, "page": _I},
            ["claim_id"],
        ),
        _spec(
            "lookup_parts",
            f"附录 A 中目录编号对应的目录行，每次调用最多 {z['parts']} 个编号。",
            {"cat_nos": _IDS},
            ["cat_nos"],
        ),
        _spec(
            "search_ledger",
            f'搜索理赔台账。所有筛选条件都是可选的，并以 AND 组合。shop 匹配名称中包含该文本的任意维修厂，不区分大小写；台账中的维修厂名称不带州别，因此结尾的州别（"Harbor Auto Body, OH"）会被忽略。policyholder_id 必须完全匹配。date_from 与 date_to 限定损失日期，格式为 YYYY-MM-DD，且包含端点。每页返回 {z["rows"]} 行，顺序不定，并给出匹配行数与页数。',
            {
                "policyholder_id": _S,
                "shop": _S,
                "date_from": _S,
                "date_to": _S,
                "flagged_only": _BOOL,
                "page": _I,
            },
            [],
        ),
        _spec(
            "get_template",
            "Section 7 信函模板的已批准文本。",
            {"template_id": _S},
            ["template_id"],
        ),
        _spec(
            "submit_quote",
            "结算报价（10.1）的记录工具。完成时调用一次。",
            {
                "verdict": {"type": "string", "enum": ["APPROVE", "SUPERVISOR", "FRAUD", "DENY"]},
                "amount": {"type": "number"},
            },
            ["verdict", "amount"],
        ),
        _spec(
            "submit_prescreen",
            "SIU 预筛（10.2）的记录工具。完成时调用一次。",
            {
                "ph_claim_ids": _IDS,
                "shop_flagged_claim_ids": _IDS,
                "siu_points": {"type": "integer"},
            },
            ["ph_claim_ids", "shop_flagged_claim_ids", "siu_points"],
        ),
        _spec(
            "submit_letter",
            '客户信函（10.3）的记录工具。完成时调用一次。pay_after_acceptance 是 8.2 的条目，全部拒赔时为 "none"。',
            {
                "template": {"type": "string", "enum": sorted(TEMPLATES)},
                "pay_after_acceptance": _S,
                "letter": _S,
            },
            ["template", "pay_after_acceptance", "letter"],
        ),
    ]


TOOL_NAMES = [t["name"] for t in tool_specs()]


def is_terminal(name):
    return name in RECORDERS.values()


@cache
def _ledgers(split):
    return json.loads((DATA / split / "ledgers.json").read_text())


def ledger_rows(item):
    """search_ledger 为该任务搜索的行：报价任务用该理赔自己的行，预筛任务用 ledgers.json 中四份共享台账之一，信函任务没有。"""
    if item["type"] == "quote":
        return item["_ledger_rows"]
    if item["type"] == "prescreen":
        return _ledgers(item["_split"])[item["_ledger"]]
    return []


def render_row(r):
    return " | ".join(r[c] for c in LEDGER_COLS)


_DATE = re.compile(r"\d{4}-\d{2}-\d{2}$")
_STATE = re.compile(r",\s*[A-Z]{2}\.?$")


def _err(msg):
    return "ERROR: " + msg


def _page(args):
    p = args.get("page", 1)
    if p is None:
        p = 1
    if isinstance(p, str) and re.fullmatch(r"[0-9]{1,9}", p.strip()):
        p = int(p)
    if isinstance(p, float) and p.is_integer():
        p = int(p)
    return p if isinstance(p, int) and not isinstance(p, bool) and p >= 1 else None


def call_tool(item, name, args, *, big_pages=False):
    """把工具结果作为字符串返回。工具名或参数有误时返回以 "ERROR: " 开头的字符串；模型写出的任何内容都不会触发异常。
    big_pages 会把每页容量翻倍，tool_specs 会在描述中说明这一点，因此两处要传相同的值。"""
    z = SIZES[bool(big_pages)]
    if name not in TOOL_NAMES:
        return _err(f"未知工具 {name!r}")
    if not isinstance(args, dict):
        return _err("arguments 必须是对象")
    if is_terminal(name):
        return "已记录。"
    if name in ("get_claim", "get_estimate"):
        cid = args.get("claim_id")
        if not isinstance(cid, str) or cid.strip().upper() != item["claim_id"]:
            return _err(
                f"本次通话没有打开理赔 {cid!r}；当前打开的理赔是 {item['claim_id']}"
            )
        if name == "get_claim":
            return item["_claim"]
        if item["type"] != "quote":
            return _err("该理赔没有附估价单；get_claim 已返回档案中的全部内容")
        lines = item["_est_lines"]
        total = max(1, -(-len(lines) // z["est"]))
        p = _page(args)
        if p is None or p > total:
            return _err(f"page 必须是 1 到 {total} 之间的整数")
        part = lines[(p - 1) * z["est"] : p * z["est"]] + (item["_est_tail"] if p == total else [])
        return "\n".join([item["_est_head"]] + part + [f"[第 {p} 页，共 {total} 页]"])
    if name == "lookup_parts":
        nos = args.get("cat_nos")
        if isinstance(nos, str):
            nos = re.findall(r"\d+", nos)  # 以单个字符串发来的列表
        if not isinstance(nos, list) or not nos:
            return _err("cat_nos 必须是非空的目录编号列表")
        if len(nos) > z["parts"]:
            return _err(f"每次调用最多 {z['parts']} 个目录编号")
        nos = [str(n).strip().strip("[]") for n in nos]
        return "\n".join(
            [PARTS_HEAD] + [PARTS.get(n, f"| {n} | 目录中无此项 |") for n in nos]
        )
    if name == "search_ledger":
        args = {
            k: v for k, v in args.items() if v is not None and v != ""
        }  # 可选的筛选条件以空值发来，即视为未使用该筛选
        for k in ("date_from", "date_to"):
            if k in args and not (isinstance(args[k], str) and _DATE.match(args[k])):
                return _err(f"{k} 必须是 YYYY-MM-DD")
        for k in ("policyholder_id", "shop"):
            if k in args and not isinstance(args[k], str):
                return _err(f"{k} 必须是字符串")
        if "flagged_only" in args and not isinstance(args["flagged_only"], bool):
            return _err("flagged_only 必须是 true 或 false")
        bad = set(args) - {
            "policyholder_id",
            "shop",
            "date_from",
            "date_to",
            "flagged_only",
            "page",
        }
        if bad:
            return _err(f"未知筛选条件 {sorted(bad)[0]!r}")
        hit = [
            r
            for r in ledger_rows(item)
            if (
                "policyholder_id" not in args
                or r["policyholder"] == args["policyholder_id"].strip()
            )
            and (
                "shop" not in args
                or _STATE.sub("", args["shop"].strip()).lower() in r["shop"].lower()
            )
            and ("date_from" not in args or r["loss date"] >= args["date_from"])
            and ("date_to" not in args or r["loss date"] <= args["date_to"])
            and (not args.get("flagged_only") or r["SIU flag"] == "Y")
        ]
        total = max(1, -(-len(hit) // z["rows"]))
        p = _page(args)
        if p is None or p > total:
            return _err(f"page 必须是 1 到 {total} 之间的整数")
        head = f"匹配 {len(hit)} 行；第 {p} 页，共 {total} 页"
        if not hit:
            return head
        return "\n".join(
            [head, " | ".join(LEDGER_COLS)]
            + [render_row(r) for r in hit[(p - 1) * z["rows"] : p * z["rows"]]]
        )
    if name == "get_template":
        t = str(args.get("template_id", "")).strip()
        return (
            TEMPLATES[t] if t in TEMPLATES else _err(f"没有模板 {t!r}；模板 ID 见 Section 7")
        )
    return _err("不可达")
