import os
import re
from typing import Any

from anthropic import Anthropic


def evaluate_end_to_end(query, generated_answer, correct_answer):
    prompt = f"""
    你是一名 AI 助手，负责评估针对 Anthropic 文档所提问题的回答是否正确。

    问题：{query}

    正确答案：{correct_answer}

    生成回答：{generated_answer}

    基于正确答案判断，生成回答是否正确？请关注回答的实质内容，忽略可能存在的细微差异。

    措辞上的细微差别或改动并不重要。如果生成回答与正确答案表达的意思基本相同，那么该生成回答应判定为正确。

    但是，如果相较于正确答案，生成回答缺少了任何关键信息，则应判定为错误。

    最后，如果正确答案与生成回答之间存在任何直接矛盾，则应判定生成回答为错误。

    请按以下 XML 格式作答：
    <evaluation>
    <content>
    <explanation>在此填写您的解释</explanation>
    <is_correct>true/false</is_correct>
    </content>
    </evaluation>
    """

    client = Anthropic(api_key=os.environ.get("ANTHROPIC_API_KEY"))
    try:
        response = client.messages.create(
            model="claude-sonnet-5-5",
            max_tokens=1500,
            messages=[{"role": "user", "content": prompt}],
            stop_sequences=["</evaluation>"],
        )

        # 按类型读取文本块；当前模型可能在开头返回一个思考块
        response_text = "".join(block.text for block in response.content if block.type == "text")

        # 使用正则表达式提取解释和is_correct
        explanation_match = re.search(r"<explanation>(.*?)</explanation>", response_text, re.DOTALL)
        is_correct_match = re.search(r"<is_correct>(.*?)</is_correct>", response_text, re.DOTALL)

        is_correct = True
        if explanation_match and is_correct_match:
            explanation = explanation_match.group(1).strip()
            is_correct = is_correct_match.group(1).strip().lower() == "true"
        else:
            raise ValueError("无法从响应中提取解释或 is_correct")

        result = {
            "question": query,
            "correct_answer": correct_answer,
            "generated_answer": generated_answer,
            "is_correct": is_correct,
            "explanation": explanation,
        }

    except Exception as e:
        print(f"意外错误：{e}")
        result = {
            "question": query,
            "correct_answer": correct_answer,
            "generated_answer": generated_answer,
            "is_correct": False,
            "explanation": f"意外错误：{str(e)}",
        }

    return result


def get_assert(output: str, context) -> bool | float | dict[str, Any]:
    correct_answer = context["vars"]["correct_answer"]
    query = context["vars"]["query"]
    result = evaluate_end_to_end(query, output, correct_answer)
    score = 1
    if not result["is_correct"]:
        score = 0

    return {"pass": result["is_correct"], "score": score, "reason": result["explanation"]}
