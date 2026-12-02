"""
guide.ipynb 使用的编译器与抽取器。

编译器：  policies.md + schema.json + context.json --Claude--> {derived_fields, rules, uncompilable}
          并带有 validate_document() 重试循环（静态错误会回喂给模型）。
抽取器：  内容（文本 + 可选图片）--Claude--> 带类型的字段字典，其中输出
          schema 为 schema.json ∪ derived_fields，通过结构化输出强制约束。

随后由引擎（engine.py）进行确定性求值。Claude 从不做最终判定。
"""

from __future__ import annotations

import base64
import copy
import json
import pathlib
from typing import Any

import anthropic
from engine import validate_document

# 编译只在政策变化时运行，所以使用最强的模型。
# 抽取对每一条内容都要运行，所以使用更便宜、更快的模型。
COMPILER_MODEL = "claude-opus-5-5"
EXTRACTOR_MODEL = "claude-sonnet-5-5"
MODEL = COMPILER_MODEL  # 向后兼容的别名

client: anthropic.Anthropic | None = None


def _client() -> anthropic.Anthropic:
    """在调用方加载凭证之后，于首次使用时创建 API 客户端。"""
    global client
    if client is None:
        client = anthropic.Anthropic()
    return client


# ---------------------------------------------------------------------------
# 编译器：自然语言政策 -> 规则文档
# ---------------------------------------------------------------------------

RULE_FORMAT_SPEC = """\
输出一个 JSON 对象，其顶层键必须严格如下：

{
  "derived_fields": {
    "<snake_case_name>": {
      "type": ["boolean", "null"],
      "judge": "<给同时看图片和文本的模型的一句精确的是/否指令。\
说明何时回答 null（无法判断 / 不适用）。>",
      "source_policy": "<条款编号>"
    }
  },
  "rules": [
    {
      "id": "<clause>_<short_slug>",            // 唯一，例如 "1.1a_alcohol_targeting_21"
      "policy_ref": "<条款编号>",
      "policy_text": "<该条款，逐字或轻微精简>",
      "action": "block" | "flag",               // block = 直接拒绝；flag = 人工复核
      "uses_llm_fields": <当且仅当 'when' 引用了派生字段时为 true>,
      "scope": <condition>,                     // 可选：规则的适用范围。
                                                // 可以引用 CONTEXT 键和抽取出的字段。
                                                // 若规则处处适用，则完全省略此项。
      "when": <condition>                       // 针对抽取字段（含派生字段）的违规条件。
                                                // 规则命中 => 违反政策。
    }
  ],
  "uncompilable": [
    {"policy_ref": "...", "policy_text": "...",
     "reason": "<为何没有任何字段或判定能处理该条款——例如需要外部数据>"}
  ]
}

<condition> 语法（scope 与 when 相同）：
  {"all": [<condition>, ...]}   |   {"any": [<condition>, ...]}   |   {"not": <condition>}
  {"field": "<name>", "op": "<op>", "value": <literal>}

运算符：eq、neq、gt、gte、lt、lte、in、not_in、contains、not_contains、regex、exists
- "exists" 不带值；{"not": {"field": f, "op": "exists"}} 表示"f 缺失/为 null"。
- 数组字段上的 "contains" 检查是否包含该成员；字符串字段上则是忽略大小写的子串判断。
- "regex" 忽略大小写。

编译规则：
1. 优先用运算符处理已存在的 schema 字段。如果某条款无法用运算符表达，
   就定义一个带 "judge" 指令的派生布尔字段并引用它。
   只有当某条款所需的信息既不在内容中、也不在上下文中
   （例如查询外部注册库）时，才把它列入 "uncompilable"——绝不要凭空发明字段。
2. 把适用范围与违规条件分开："酒精广告必须 X" => scope: category==alcohol，
   when: NOT X。没有适用条件的条款不写 "scope" 键。
3. 一个条款列出多个地区/类别时，用 "in" 运算符编译成一条规则——绝不要按取值复制规则。
4. 一个条款包含若干相互独立的要求时，编译成多条规则（id 后缀
   a/b/c），这样每处违规都能单独报告。
5. 缺失值语义由引擎处理（null => 需要人工复核）；不要添加政策并未要求的
   null 检查。若要求某值必须存在，请使用 "exists"。
6. "when" 只能引用抽取/派生字段。"scope" 还可以引用上下文键。
"""


def compiler_prompt(policies: str, schema: dict, context_schema: dict) -> str:
    return f"""您是一个内容审核系统的政策编译器。请把下面的自然语言
政策文档转换为针对抽取 schema 的机器可校验规则。

<extraction_schema>
由抽取模型从每条内容中抽取的字段：
{json.dumps(schema, indent=2)}
</extraction_schema>

<context_schema>
调用方在评估时提供的事实（并非从内容中抽取）。
只有 "scope" 条件可以引用这些键：
{json.dumps(context_schema, indent=2)}
</context_schema>

<rule_format>
{RULE_FORMAT_SPEC}
</rule_format>

<policy_document>
{policies}
</policy_document>

请编译每一个条款。只回复 JSON 对象——不要散文，不要 markdown 代码围栏。"""


def _parse_json_reply(text: str) -> dict:
    """容忍 JSON 外面意外出现的 markdown 代码围栏。"""
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1]
        t = t.rsplit("```", 1)[0]
    return json.loads(t)


def compile_policies(
    policies: str, schema: dict, context_schema: dict, max_repair_rounds: int = 3
) -> tuple[dict, list[dict]]:
    """把政策文本编译为规则文档，并通过重新提示来修复静态错误。

    返回 (document, transcript_of_attempts)；这份记录向 notebook 读者展示
    校验器发现了什么，以及模型又是如何修复的。
    """
    messages: list[dict] = [
        {"role": "user", "content": compiler_prompt(policies, schema, context_schema)}
    ]
    attempts: list[dict] = []

    for round_no in range(max_repair_rounds + 1):
        with _client().messages.stream(
            model=COMPILER_MODEL,
            max_tokens=32000,
            messages=messages,
        ) as stream:
            response = stream.get_final_message()

        text = next((b.text for b in response.content if b.type == "text"), None)
        if text is None:
            raise RuntimeError("模型响应中没有文本块")
        try:
            doc = _parse_json_reply(text)
            problems = validate_document(doc, schema, context_schema)
        except (json.JSONDecodeError, AttributeError, TypeError) as e:
            doc, problems = None, {"<parse>": [f"响应不是合法的 JSON：{e}"]}

        attempts.append({"round": round_no, "problems": problems})
        if not problems:
            return doc, attempts

        messages.append({"role": "assistant", "content": text})
        messages.append(
            {
                "role": "user",
                "content": "您编译出的文档存在一些被 schema 静态校验发现的问题。"
                "只修复这些问题，并回复完整的修正后 JSON 对象：\n\n"
                + json.dumps(problems, indent=2),
            }
        )

    raise RuntimeError(
        f"编译器在 {max_repair_rounds} 次修复后仍未通过静态校验：{problems}"
    )


def compile_single_rule(
    description: str, doc: dict, schema: dict, context_schema: dict, max_repair_rounds: int = 2
) -> dict:
    """针对已有规则集，编译一条用自然语言描述的规则。

    返回只包含新增内容的 {"rules": [...], "derived_fields": {...}}；
    能复用的已有派生字段会复用，返回前先做校验。
    """
    prompt = f"""您是一个内容审核系统的政策编译器。审核员想向已有规则集
添加一条用自然语言描述的新规则。

<extraction_schema>
{json.dumps(schema, indent=2)}
</extraction_schema>

<context_schema>
调用方提供的投放位置事实。只有 "scope" 条件可以引用这些键：
{json.dumps(context_schema, indent=2)}
</context_schema>

<existing_derived_fields>
在适用时复用这些字段，而不是定义近似重复的字段：
{json.dumps(doc.get("derived_fields", {}), indent=2)}
</existing_derived_fields>

<existing_rule_ids>
{json.dumps([r["id"] for r in doc["rules"]])}
</existing_rule_ids>

<rule_format>
{RULE_FORMAT_SPEC}
</rule_format>

<new_rule_description>
{description}
</new_rule_description>

若描述包含若干不同行为（例如总体上标记，但在某个州直接拒绝），
应编译成多条规则；不要合并或丢弃任何部分。只回复 JSON 对象，
不要散文，不要代码围栏：
{{
  "rules": [ ... 1-4 条规则；id 不在 existing_rule_ids 中；policy_ref 为 "custom" ... ],
  "derived_fields": {{ ... 仅包含新需要的判定字段（没有则为空对象） ... }}
}}"""
    messages = [{"role": "user", "content": prompt}]
    for _ in range(max_repair_rounds + 1):
        response = _client().messages.create(
            model=COMPILER_MODEL, max_tokens=8000, messages=messages
        )
        text = next((b.text for b in response.content if b.type == "text"), None)
        if text is None:
            raise RuntimeError("模型响应中没有文本块")
        out = _parse_json_reply(text)
        candidate = {
            "derived_fields": {**doc.get("derived_fields", {}), **out.get("derived_fields", {})},
            "rules": doc["rules"] + out.get("rules", []),
        }
        problems = validate_document(candidate, schema, context_schema)
        if not problems:
            return out
        messages += [
            {"role": "assistant", "content": text},
            {
                "role": "user",
                "content": "静态校验发现了一些问题。只修复这些问题，"
                "并回复完整的修正后 JSON 对象：\n\n" + json.dumps(problems, indent=2),
            },
        ]
    raise RuntimeError(f"单条规则编译在重试后仍未通过校验：{problems}")


# ---------------------------------------------------------------------------
# 抽取器：内容 -> 带类型的字段（schema ∪ derived_fields，结构化输出）
# ---------------------------------------------------------------------------


def build_extraction_schema(schema: dict, derived_fields: dict) -> dict:
    """合并后且符合结构化输出要求的 schema：每个属性都是必需的，
    additionalProperties 为 false，派生字段的判定文本作为 description 携带。"""
    out = copy.deepcopy(schema)
    out.pop("$comment", None)
    for name, spec in derived_fields.items():
        out["properties"][name] = {
            "type": spec.get("type", ["boolean", "null"]),
            "description": "JUDGMENT: " + spec["judge"],
        }
    for spec in out["properties"].values():
        spec.pop("$comment", None)
    out["required"] = sorted(out["properties"].keys())
    out["additionalProperties"] = False
    return out


EXTRACTOR_SYSTEM = """您是一个面向政策审核流水线的内容分析抽取器。
您会收到一条内容提交（文本元数据；若该内容带有图片，还包括图片）
以及一组需要抽取的字段。请填写每个字段。

规则：
- 严格依据提交内容中实际存在的信息作答。不要猜测。
- 当字段类型允许 null 时，如果该值确实无法从提交内容中判断，
  就用 null——下游系统会把这类情况转人工复核。绝不要在证据充分时
  把 null 当作偷懒的默认值。
- 描述以 "JUDGMENT:" 开头的字段，需要您对所陈述的问题做出判断；
  请字面执行该指令。
- 您不对政策做任何决定。您只报告自己观察到的事实。"""


def extract_fields(
    submission: dict,
    schema: dict,
    derived_fields: dict,
    image_path: str | pathlib.Path | None = None,
) -> dict:
    """从一条提交内容中抽取带类型的字段。返回字段字典。"""
    content: list[dict[str, Any]] = []
    if image_path is not None:
        p = pathlib.Path(image_path)
        media_types = {
            "png": "image/png",
            "jpg": "image/jpeg",
            "jpeg": "image/jpeg",
            "webp": "image/webp",
        }
        ext = p.suffix.lstrip(".").lower()
        if ext not in media_types:
            raise ValueError(f"不支持的图片类型：{p.suffix}（应为 png、jpg 或 webp）")
        media_type = media_types[ext]
        content.append(
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": media_type,
                    "data": base64.standard_b64encode(p.read_bytes()).decode(),
                },
            }
        )
    content.append(
        {
            "type": "text",
            "text": "提交内容的元数据：\n"
            + json.dumps(submission, indent=2)
            + "\n\n请抽取所有字段。",
        }
    )

    response = _client().messages.create(
        model=EXTRACTOR_MODEL,
        max_tokens=4096,
        system=EXTRACTOR_SYSTEM,
        output_config={
            "format": {
                "type": "json_schema",
                "schema": build_extraction_schema(schema, derived_fields),
            }
        },
        messages=[{"role": "user", "content": content}],
    )
    text = next((b.text for b in response.content if b.type == "text"), None)
    if text is None:
        raise RuntimeError("模型响应中没有文本块")
    return json.loads(text)
