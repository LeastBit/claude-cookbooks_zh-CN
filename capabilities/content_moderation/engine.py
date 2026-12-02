"""
guide.ipynb 使用的确定性规则引擎。

编译产物（编译器输出的内容）
-------------------------------------------
{
  "derived_fields": {                      # 编译器所需的、由 LLM 判定的布尔字段；运行时合并进
    "<name>": {"type": ["boolean","null"], # 抽取 schema（仍然只有一次 Claude 调用）
               "judge": "<instruction>", "source_policy": "1.1"}
  },
  "rules": [
    {
      "id": "nj_gambling_helpline",
      "policy_ref": "5.1",
      "policy_text": "In New Jersey, gambling creatives must display the 1-800-GAMBLER helpline.",
      "action": "block" | "flag",
      "scope": <condition>,                # 可选。规则适用的范围。针对
                                           # context ∪ fields 求值（同名时以 context 为准）。
                                           # 省略 scope 表示处处适用。
      "when": <condition>                  # 违规条件。针对抽取出的字段
                                           # （含派生字段）求值。命中即表示违反政策。
    }
  ],
  "uncompilable": [                        # 既无法映射为 schema 字段、也无法交由 LLM
    {"policy_ref": "...", "policy_text": "...", "reason": "..."}   # 判定的条款（例如需要外部数据）
  ]
}

<condition> 语法（scope 与 when 相同）：
  {"all": [...]} | {"any": [...]} | {"not": <condition>}
  {"field": "<name>", "op": "<operator>", "value": <literal>}

运算符：eq、neq、gt、gte、lt、lte、in、not_in、contains、not_contains、regex、exists

三值逻辑
------------------
抽取可能返回 null（"无法从图片中判断"），上下文也可能缺少某些键。
对缺失/null 值的断言求值为 UNKNOWN（None），并按 Kleene 逻辑传播。
  scope=False        -> out_of_scope（跳过，但记录日志）
  scope=True/无      -> when：True->fired，False->clear，None->unknown
  scope=None         -> when：False->clear，其余->unknown   （失效安全，而非失效放行）
任何会影响结论的 unknown 都会让决策变为 "needs_review"，而不是给出笃定的判定。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

OPS = {
    "eq": lambda a, v: a == v,
    "neq": lambda a, v: a != v,
    "gt": lambda a, v: a > v,
    "gte": lambda a, v: a >= v,
    "lt": lambda a, v: a < v,
    "lte": lambda a, v: a <= v,
    "in": lambda a, v: a in v,
    "not_in": lambda a, v: a not in v,
    "contains": lambda a, v: (v.lower() in a.lower()) if isinstance(a, str) else (v in a),
    "not_contains": lambda a, v: (
        (v.lower() not in a.lower()) if isinstance(a, str) else (v not in a)
    ),
    "regex": lambda a, v: re.search(v, str(a), re.IGNORECASE) is not None,
    "exists": lambda a, v: True,  # 下方特殊处理；仅在 a 不为 None 时才会走到这里
}


@dataclass
class Step:
    """审计轨迹中的一行：一条叶子断言，或一个 all/any/not 连接词。"""

    field: str
    op: str
    expected: Any
    actual: Any
    result: bool | None
    depth: int = 0
    group: bool = False  # True = 该行是 all/any/not 连接词，而非叶子节点


@dataclass
class RuleResult:
    rule_id: str
    action: str
    outcome: str  # "fired" | "clear" | "unknown" | "out_of_scope"
    scope_trace: list[Step] = field(default_factory=list)
    trace: list[Step] = field(default_factory=list)
    scope_result: bool | None = True  # True = 在适用范围内 / 无 scope 子句


@dataclass
class Verdict:
    decision: str  # "block" | "flag" | "needs_review" | "approve"
    fired: list[RuleResult]
    unknown: list[RuleResult]
    clear: list[RuleResult]
    out_of_scope: list[RuleResult]

    @staticmethod
    def _fmt(steps: list[Step], indent: str) -> list[str]:
        out = []
        for s in steps:
            mark = {True: "T", False: "F", None: "?"}[s.result]
            pad = indent + "  " * s.depth
            if s.group:
                out.append(f"{pad}{mark}  {s.op}:")
            else:
                rhs = "" if s.op == "exists" else f" {s.expected!r}"
                out.append(f"{pad}{mark}  {s.field} {s.op}{rhs}  (actual: {s.actual!r})")
        return out

    def explain(self) -> str:
        lines = [f"DECISION: {self.decision.upper()}"]
        for r in self.fired:
            lines.append(f"  ✗ [{r.action}] {r.rule_id}")
            if r.scope_trace:
                lines.append("      scope:")
                lines += self._fmt(r.scope_trace, "        ")
            lines += self._fmt(r.trace, "      ")
        for r in self.unknown:
            missing = sorted(
                {s.field for s in r.scope_trace + r.trace if s.result is None and not s.group}
            )
            why = "scope indeterminate" if r.scope_result is None else "could not determine"
            lines.append(f"  ? [{r.action}] {r.rule_id}  — {why}: {', '.join(missing)}")
        if self.out_of_scope:
            lines.append(f"  – out of scope: {', '.join(r.rule_id for r in self.out_of_scope)}")
        if not self.fired and not self.unknown:
            lines.append(f"  ✓ all {len(self.clear)} applicable rules clear")
        return "\n".join(lines)


def _eval(cond: dict, values: dict, trace: list[Step], depth: int = 0) -> bool | None:
    for connective in ("all", "any", "not"):
        if connective in cond:
            header = Step("", connective, None, None, None, depth, group=True)
            trace.append(header)
            children = cond[connective] if connective != "not" else [cond[connective]]
            results = [_eval(c, values, trace, depth + 1) for c in children]
            if connective == "all":
                out = (
                    False
                    if any(r is False for r in results)
                    else (None if any(r is None for r in results) else True)
                )
            elif connective == "any":
                out = (
                    True
                    if any(r is True for r in results)
                    else (None if any(r is None for r in results) else False)
                )
            else:
                out = None if results[0] is None else (not results[0])
            header.result = out
            return out

    name, op, expected = cond["field"], cond["op"], cond.get("value")
    actual = values.get(name)
    if op == "exists":
        result: bool | None = actual is not None
    elif actual is None:
        result = None
    else:
        try:
            result = bool(OPS[op](actual, expected))
        except (TypeError, re.error):
            result = None
    trace.append(Step(name, op, expected, actual, result, depth))
    return result


def evaluate_rule(rule: dict, fields: dict, context: dict | None = None) -> RuleResult:
    context = context or {}
    rr = RuleResult(rule["id"], rule.get("action", "flag"), "clear")

    if "scope" in rule:
        # 同名冲突时 context 优先；scope 也可以基于抽取字段判定（例如 ad_category）
        rr.scope_result = _eval(rule["scope"], {**fields, **context}, rr.scope_trace)
        if rr.scope_result is False:
            rr.outcome = "out_of_scope"
            return rr

    w = _eval(rule["when"], fields, rr.trace)
    if rr.scope_result is None:  # 无法确认是否适用：只有明确通过才算安全
        rr.outcome = "clear" if w is False else "unknown"
    else:
        rr.outcome = "fired" if w is True else "clear" if w is False else "unknown"
    return rr


def evaluate(rules: list[dict], fields: dict, context: dict | None = None) -> Verdict:
    results = [evaluate_rule(r, fields, context) for r in rules]
    fired = [r for r in results if r.outcome == "fired"]
    unknown = [r for r in results if r.outcome == "unknown"]
    clear = [r for r in results if r.outcome == "clear"]
    oos = [r for r in results if r.outcome == "out_of_scope"]
    if any(r.action == "block" for r in fired):
        decision = "block"
    elif fired:
        decision = "flag"
    elif unknown:
        decision = "needs_review"
    else:
        decision = "approve"
    return Verdict(decision, fired, unknown, clear, oos)


# ---------------------------------------------------------------------------
# 对编译产物的静态校验。在真正运行之前就能发现：编译器引用了不存在的字段、
# 用未声明的上下文键做 scope、把枚举与集合外的值做比较，等等。
# 这正是编译器重试循环回喂给 Claude 的内容。
# ---------------------------------------------------------------------------

NUMERIC_OPS = {"gt", "gte", "lt", "lte"}
LIST_OPS = {"in", "not_in"}


def _check_condition(cond: Any, props: dict, path: str, problems: list[str]) -> None:
    if not isinstance(cond, dict):
        problems.append(f"{path}: 条件必须是一个对象")
        return
    keys = [k for k in ("all", "any", "not", "field") if k in cond]
    if len(keys) != 1:
        problems.append(f"{path}: 必须且只能有 all/any/not/field 之一，实际为 {list(cond)}")
        return
    k = keys[0]
    if k in ("all", "any"):
        if not isinstance(cond[k], list) or not cond[k]:
            problems.append(f"{path}.{k}: 必须是非空列表")
            return
        for i, c in enumerate(cond[k]):
            _check_condition(c, props, f"{path}.{k}[{i}]", problems)
        return
    if k == "not":
        _check_condition(cond["not"], props, f"{path}.not", problems)
        return

    name, op = cond.get("field"), cond.get("op")
    if name not in props:
        problems.append(f"{path}: 未知字段 {name!r}（可用字段：{sorted(props)}）")
        return
    if op not in OPS:
        problems.append(f"{path}: 未知运算符 {op!r}")
        return
    spec = props[name]
    ftype = spec.get("type")
    types = set(ftype) if isinstance(ftype, list) else {ftype}
    types.discard("null")
    val = cond.get("value")
    if op in NUMERIC_OPS and not types & {"number", "integer"}:
        problems.append(f"{path}: 运算符 {op!r} 需要数值字段，而 {name!r} 的类型是 {ftype}")
    if op in LIST_OPS and not isinstance(val, list):
        problems.append(f"{path}: 运算符 {op!r} 需要一个列表值")
    if "enum" in spec and op in ("eq", "neq") and val not in spec["enum"]:
        problems.append(f"{path}: {val!r} 不在 {name!r} 的枚举范围内：{spec['enum']}")
    if "enum" in spec and op in LIST_OPS and isinstance(val, list):
        bad = [v for v in val if v not in spec["enum"]]
        if bad:
            problems.append(f"{path}: {bad!r} 不在 {name!r} 的枚举范围内：{spec['enum']}")
    if op == "regex":
        try:
            re.compile(str(val))
        except re.error as e:
            problems.append(f"{path}: 非法正则 {val!r}: {e}")


def validate_document(
    doc: dict, schema: dict, context_schema: dict | None = None
) -> dict[str, list[str]]:
    """校验完整的编译产物 {derived_fields, rules, uncompilable}。

    返回 {rule_id_or_section: [problems]}；空字典表示格式良好。
    - 'when' 可以引用 schema 字段 + 派生字段。
    - 'scope' 可以引用上下文键 + schema 字段 + 派生字段。
    """
    out: dict[str, list[str]] = {}
    derived = doc.get("derived_fields", {})

    dprobs: list[str] = []
    for name, spec in derived.items():
        if name in schema.get("properties", {}):
            dprobs.append(f"派生字段 {name!r} 与 schema 字段重名")
        if not spec.get("judge"):
            dprobs.append(f"派生字段 {name!r} 缺少 'judge' 指令")
    if dprobs:
        out["derived_fields"] = dprobs

    field_props = {**schema.get("properties", {}), **derived}
    scope_props = {**field_props, **(context_schema or {}).get("properties", {})}

    seen: set[str] = set()
    for r in doc.get("rules", []):
        rid = r.get("id", "<missing id>")
        probs: list[str] = []
        for key in ("id", "when"):
            if key not in r:
                probs.append(f"规则缺少 '{key}'")
        if r.get("action") not in (None, "block", "flag"):
            probs.append(f"action 必须是 'block' 或 'flag'，实际为 {r.get('action')!r}")
        if rid in seen:
            probs.append(f"规则 id 重复 {rid!r}")
        seen.add(rid)
        if "scope" in r:
            _check_condition(r["scope"], scope_props, f"{rid}.scope", probs)
        if "when" in r:
            _check_condition(r["when"], field_props, f"{rid}.when", probs)
        if probs:
            out.setdefault(rid, []).extend(probs)
    return out
