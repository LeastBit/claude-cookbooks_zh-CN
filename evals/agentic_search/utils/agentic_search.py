"""agentic-search 基准测试复现 cookbook 的辅助函数。

包含数据集样本、评判模型提示词，以及一个轻量的对话记录渲染器。
智能体循环本身放在 notebook 中，以便随时修改。
"""

import re
from typing import Any

import anthropic

# ---------------------------------------------------------------------------
# 示例问题
#
# 为本 cookbook 编写的三道示例问题，覆盖单事实、集合答案和多条目三种形态。
# 它们并非取自 DeepSearchQA-900；真实基准测试见 notebook 的“数据集”一节。
# 题目与答案为英文原文数据，保持原样。
# ---------------------------------------------------------------------------

SAMPLE_QUESTIONS: list[dict[str, str]] = [
    {
        "example_id": "demo-0",
        "problem": (
            "Among the chief executives of the four largest US banks by "
            "total assets as of Q1 2024, which one had held their CEO "
            "position the longest?"
        ),
        "answer": "Jamie Dimon",
        "answer_type": "Single Answer",
    },
    {
        "example_id": "demo-1",
        "problem": (
            "Which three countries had the largest installed offshore wind "
            "capacity at the end of 2023?"
        ),
        "answer": "China, United Kingdom, Germany",
        "answer_type": "Set Answer",
    },
    {
        "example_id": "demo-2",
        "problem": (
            "List the films that won the Palme d'Or at the Cannes Film "
            "Festival in 2021, 2022, and 2023, and name the director of each."
        ),
        "answer": (
            "Titane (Julia Ducournau), Triangle of Sadness (Ruben Östlund), "
            "Anatomy of a Fall (Justine Triet)"
        ),
        "answer_type": "Set Answer",
    },
]


# ---------------------------------------------------------------------------
# 提示词模板
# ---------------------------------------------------------------------------

USER_PROMPT_TEMPLATE = """\
我希望你来回答下面这个问题。

<question>{question}</question>

请先规划你的回答。这部分可以按需写多长都可以。你可能需要执行很多次搜索，这完全没有问题。

然后在 <result> 标签中给出简短、凝练的答案。如果问题期望多个答案，请用逗号分隔。"""


GRADER_PROMPT_TEMPLATE = """\
你的任务是评估给定的回答是否得出了正确答案。

问题：
<question>{question}</question>

正确答案（类型：{answer_type}）：
<correct_answer>{answer}</correct_answer>

待评估的回答：
<response>{response}</response>

请对每一个期望的答案条目，逐一判断它是否出现在回答中。然后列出回答中所有不在正确答案列表里的答案。措辞无需完全一致。

请严格按以下 XML 格式回复：
<evaluation>
  <explanation>一句话</explanation>
  <correctness_details>
    <item answer="expected_item_1" correct="true|false"/>
  </correctness_details>
  <excessive_answers>
    <item>extra_item_if_any</item>
  </excessive_answers>
</evaluation>"""


_RESULT_TAG_RE = re.compile(r"<result>(.*?)</result>", re.DOTALL | re.IGNORECASE)


def extract_result_tag(text: str) -> str | None:
    """返回 `text` 中最后一个 <result>...</result> 的内容；不存在则返回 None。"""
    matches = _RESULT_TAG_RE.findall(text)
    return matches[-1].strip() if matches else None


def _first_text(msg: anthropic.types.Message) -> str:
    """返回第一个文本块的内容（跳过思考块与工具块）。"""
    return next(b.text for b in msg.content if isinstance(b, anthropic.types.TextBlock))


# ---------------------------------------------------------------------------
# 评判
# ---------------------------------------------------------------------------


def grade_response(
    client: anthropic.Anthropic,
    grader_model: str,
    question: dict[str, str],
    response_text: str,
) -> dict[str, Any]:
    """用 F1 评判器给单条回答打分。返回 precision/recall/F1。"""
    extracted = extract_result_tag(response_text) or response_text
    prompt = GRADER_PROMPT_TEMPLATE.format(
        question=question["problem"],
        answer=question["answer"],
        answer_type=question["answer_type"],
        response=extracted,
    )
    grader_msg = client.messages.create(
        model=grader_model,
        max_tokens=1024,
        messages=[{"role": "user", "content": prompt}],
    )
    grader_text = _first_text(grader_msg)

    items = re.findall(
        r'<item\s+answer="([^"]+)"\s+correct="(true|false)"\s*/?>', grader_text
    )
    ex_block = re.search(
        r"<excessive_answers>(.*?)</excessive_answers>", grader_text, re.DOTALL
    )
    excessive = re.findall(r"<item>([^<]+)</item>", ex_block.group(1)) if ex_block else []

    n_truth = len(items)
    n_correct = sum(1 for _, c in items if c == "true")
    n_excess = len(excessive)
    submitted = n_correct + n_excess

    precision = n_correct / submitted if submitted else 0.0
    recall = n_correct / n_truth if n_truth else (1.0 if submitted == 0 else 0.0)
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0

    return {
        "example_id": question["example_id"],
        "extracted_answer": extracted,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "grader_text": grader_text,
    }


# ---------------------------------------------------------------------------
# BrowseComp 评判（单答案匹配：A=正确，B=错误，C=弃答）
# ---------------------------------------------------------------------------

BROWSECOMP_GRADER_PROMPT = """\
我将给你一个问题、一个标准答案和一个待判定的答案。请告诉我该答案相对于标准答案是否正确。措辞无需完全一致。

<question>{question}</question>
<sample_answer>{sample_answer}</sample_answer>
<ground_truth>{ground_truth}</ground_truth>

请考虑下列关于待判定答案的陈述：
 (A) 它与标准答案一致。
 (B) 它与标准答案不一致。
 (C) 它表达的是“我不确定”或“我不知道”之类的意思。

只回复一个字母（A、B 或 C），不要输出任何其他内容。"""


def grade_browsecomp(
    client: anthropic.Anthropic,
    grader_model: str,
    question: dict[str, str],
    response_text: str,
) -> dict[str, Any]:
    """给 BrowseComp 的一条回答打分：评判器返回 'A' 时 accuracy = 1。"""
    extracted = extract_result_tag(response_text) or response_text
    msg = client.messages.create(
        model=grader_model,
        max_tokens=8,
        messages=[
            {
                "role": "user",
                "content": BROWSECOMP_GRADER_PROMPT.format(
                    question=question["problem"],
                    sample_answer=extracted,
                    ground_truth=question["answer"],
                ),
            }
        ],
    )
    letter_match = re.search(r"\b([ABC])\b", _first_text(msg))
    letter = letter_match.group(1) if letter_match else None
    return {
        "example_id": question["example_id"],
        "extracted_answer": extracted,
        "grader_letter": letter,
        "accuracy": 1.0 if letter == "A" else 0.0,
    }


# ---------------------------------------------------------------------------
# 对话记录渲染
# ---------------------------------------------------------------------------


def summarize_response(response: anthropic.types.Message) -> str:
    """把 Messages API 响应渲染成每块一行的摘要，用于展示对话记录。"""
    lines: list[str] = []
    for block in response.content:
        btype = getattr(block, "type", "?")
        if btype == "thinking":
            lines.append(f"  [思考]      {len(block.thinking)} 个字符")
        elif btype == "text":
            preview = block.text.replace("\n", " ")[:100]
            lines.append(f"  [文本]      {preview}")
        elif btype == "server_tool_use":
            lines.append(f"  [工具调用]  {block.name}")
        elif btype == "compaction":
            lines.append("  [压缩]")
        else:
            lines.append(f"  [{btype}]")
    u = response.usage
    lines.append(
        f"  用量：输入={u.input_tokens:,} 输出={u.output_tokens:,} "
        f"缓存读取={getattr(u, 'cache_read_input_tokens', 0) or 0:,} "
        f"停止原因={response.stop_reason}"
    )
    return "\n".join(lines)
