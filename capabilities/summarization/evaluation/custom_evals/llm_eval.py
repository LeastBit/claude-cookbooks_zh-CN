import json
import os
from typing import Any

import anthropic


def llm_eval(summary, input):
    """
    使用 LLM（Claude）评估摘要。

    参数：
    summary (str)：待评估的摘要。
    input (str)：被摘要的原始文本。

    返回：
    bool：如果平均分高于阈值则返回 True，否则返回 False。
    """
    client = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))

    # 您也可以在这里加入一个示例，很可能能进一步提升效果！
    prompt = f"""请根据以下标准评估下面的摘要：
    1. 简洁性 (1-5)
    2. 准确性 (1-5)
    3. 完整性 (1-5)
    4. 清晰度 (1-5)
    5. 说明 - 对摘要被评估方式的一般性描述

    以下是您在评分时需要考虑的一些问题。

    1. 摘要是否准确抓住了法律文档的关键条款？
    2. 摘要是否遗漏了法律文档中的任何重要细节？
    3. 摘要是否包含对法律文档的任何不准确之处或错误表述？
    4. 摘要是否公正地呈现了法律文档的整体内容，还是过度强调了某些条款？
    5. 摘要是否准确反映了法律文档的语言和语气？
    6. 摘要是否抓住了法律文档中体现的关键概念和原则？
    7. 摘要是否遗漏了利用该文档做决策时应当包含的任何重要想法？

    请以 JSON 格式为每项标准提供分数，并且只回复 <json> 块。以下是您应始终遵循的格式：

    <json>
    {{
    "conciseness": <number>,
    "accuracy": <number>,
    "completeness": <number>,
    "clarity": <number>,
    "explanation": <string>
    }}
    </json>

    原始文本：{input}

    待评估摘要：{summary}

    评估（JSON 格式）："""

    response = client.messages.create(
        model="claude-sonnet-5-5",
        max_tokens=1000,
        messages=[{"role": "user", "content": prompt}],
        stop_sequences=["</json>"],
    )

    # 按类型读取文本块（当前模型可能在开头返回一个思考块）。回复会把对象包裹在 <json> 标签中
    # （停止序列会截掉结束标签），并且可能带有前言或代码围栏，
    # 因此解析最外层的 {...} 块。
    text = "".join(block.text for block in response.content if block.type == "text")
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError(f"评分器响应中没有 JSON 对象：{text[:200]!r}")
    evaluation = json.loads(text[start : end + 1])
    # 过滤掉非数值项并计算平均值
    numeric_values = [value for key, value in evaluation.items() if isinstance(value, (int, float))]
    avg_score = sum(numeric_values) / len(numeric_values)
    return avg_score, evaluation["explanation"]


def get_assert(output: str, context, threshold=0.5) -> bool | float | dict[str, Any]:
    input = context["vars"]["input"]
    score, evaluation = llm_eval(output, input)

    # 我们从 4 个不同维度衡量表现
    normalized_score = score / 4

    if normalized_score >= threshold:
        return {"pass": True, "score": score, "reason": evaluation}
    else:
        return {"pass": False, "score": score, "reason": evaluation}
