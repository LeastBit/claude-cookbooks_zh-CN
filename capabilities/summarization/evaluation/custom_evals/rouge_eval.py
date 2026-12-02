from typing import Any

import numpy as np
from rouge_score import rouge_scorer


def rouge_eval(summary, ground_truth, threshold=0.3) -> float:
    """
    使用 ROUGE 分数评估摘要。

    参数：
    summary (str): 待评估的摘要。
    ground_truth (str): 基准真相摘要。
    threshold (float): ROUGE 分数的阈值（默认：0.3）。

    返回：
    bool: 如果平均 ROUGE 分数高于阈值则返回 True，否则返回 False。
    """
    scorer = rouge_scorer.RougeScorer(["rouge1", "rouge2", "rougeL"], use_stemmer=True)
    scores = scorer.score(summary, ground_truth)

    # 计算平均 ROUGE 分数
    avg_rouge = np.mean(
        [scores["rouge1"].fmeasure, scores["rouge2"].fmeasure, scores["rougeL"].fmeasure]
    )

    return float(avg_rouge)


def get_assert(output: str, context, threshold=0.3) -> bool | float | dict[str, Any]:
    ground_truth = context["vars"]["ground_truth"]
    score = rouge_eval(output, ground_truth)

    if score >= threshold:
        return {"pass": True, "score": score, "reason": "平均分数高于阈值"}
    else:
        return {"pass": False, "score": score, "reason": "平均分数低于阈值"}
