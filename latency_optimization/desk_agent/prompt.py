"""系统提示词与参照表。手册来自 _gen，其中加入了 Section 10（三个任务），并把两部分移到工具之后：Section 7 的模板正文和附录 A 的目录。"""

import re

from ._gen import mod_quote as _B

_manual = _B.SYSTEM.split("<manual>")[1].split("</manual>")[0].strip()

# 第 7 节：把标题保留为索引，把每个模板的正文移到 get_template 之后
TEMPLATES = {
    m.group(2): m.group(3)
    for m in re.finditer(r'(### 7\.\d [^\n]+\(Template ([A-Z0-9-]+)\))\n> "([^\n]+)"\n', _manual)
}
assert len(TEMPLATES) == 7, sorted(TEMPLATES)
_manual = re.sub(
    r'(### 7\.\d [^\n]+\(Template ([A-Z0-9-]+)\))\n> "[^\n]+"\n',
    lambda m: f'{m.group(1)}\n已批准的文本：get_template("{m.group(2)}")。\n',
    _manual,
)

# 附录 A：把目录移到 lookup_parts 之后
_a = _manual.index("| Cat. no. | Part")
_b = _manual.index("\n\n---\n\n*End of Manual")
_rows = _manual[_a:_b].strip().split("\n")
PARTS_HEAD = _rows[0]
PARTS = {r.split("|")[1].strip(): r for r in _rows[2:]}
assert len(PARTS) > 60 and all(k.isdigit() for k in PARTS)
_manual = (
    _manual[:_a]
    + "目录信息通过 lookup_parts(cat_nos) 获取，它按每个目录编号返回一行，含以下列："
    + ", ".join(c.strip() for c in PARTS_HEAD.strip("|").split("|"))
    + "。"
    + _manual[_b:]
)

ROLE = """您是 Acme Insurance 车险理赔部的台席助理。理赔员正在与客户实时通话，并向您交办一项关于某笔理赔的任务。用工具查询所需信息，遵循下方手册，最后调用该任务的记录工具一次。只有记录工具的调用会送达理赔员。
"""
SECTION_10 = """## Section 10：台席助理任务

针对第 9 节，理赔档案即 get_claim、get_estimate 和 search_ledger 为该理赔返回的全部内容。附录 A 的目录信息通过 lookup_parts 获取。

### 10.1 结算报价
对理赔档案应用台席结算流程（第 9 节）。用 submit_quote 记录结果：结论（APPROVE、SUPERVISOR、FRAUD 或 DENY）以及以美元和美分计的金额（FRAUD 与 DENY 为 0）。

### 10.2 SIU 预筛
在理赔移交特别调查组（SIU）之前，转介必须按 9.9 的定义，列出符合 5.1 评分规则中两条标准的每一笔既往理赔。用 submit_prescreen 记录：
- ph_claim_ids：该理赔保单持有人名下、计入既往理赔频次（9.9）的每一行台账所对应的理赔 ID。所有理赔类型都计入。
- shop_flagged_claim_ids：该理赔维修厂名下、计入维修厂指标（9.9）的每一行台账所对应的理赔 ID。不限保单持有人，所有理赔类型都计入。
- siu_points：ph_claim_ids 有 3 项及以上时记 2 分，shop_flagged_claim_ids 有 3 项及以上时再加 3 分（两者都不满足则为 0）。
没有计入项时使用空列表。顺序无关。台账可能包含日期晚于本次所询理赔的理赔。

### 10.3 客户信函
理赔已裁定，get_claim 会返回裁定记录。挑选已批准的 Section 7 模板，用记录中能填的信息填好每个方括号，并保持已批准的措辞不变。若某个方括号要求引用保单原文或州别专属段落，请原样保留该方括号；这些由理赔员在信函发出前补全。当理赔获得赔付但其中部分被除外时，使用 DEN-PART-01。用 submit_letter 记录草稿：模板 ID、信函正文，以及与矩阵完全一致的、适用于损失发生州的 8.2 "Pay After Acceptance" 条目（全部拒赔时填 "none"）。
"""
NO_COMMENTARY = "除工具调用外不要写任何文字：不要写计划、笔记、摘要或解释。没有人会读这些文字，而客户会在您书写时等待。请完全按手册要求填写记录工具的参数。"
_end = "\n\n---\n\n*End of Manual"
_i = _manual.index(_end)
MANUAL = _manual[:_i] + "\n\n" + SECTION_10.strip() + _manual[_i:]


def system_prompt(*, no_commentary=False):
    """对每个任务和每种配置都返回相同的文本，唯一的差别是末尾一个可选段落：不要旁白的指令。"""
    return (
        ROLE
        + "\n<manual>\n"
        + MANUAL
        + "\n</manual>"
        + ("\n\n" + NO_COMMENTARY if no_commentary else "")
    )
