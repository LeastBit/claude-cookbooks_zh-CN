import ast
from typing import Any


def calculate_mrr(retrieved_links: list[str], correct_links) -> float:
    for i, link in enumerate(retrieved_links, 1):
        if link in correct_links:
            return 1 / i
    return 0


def evaluate_retrieval(retrieved_links, correct_links):
    correct_links = ast.literal_eval(correct_links)
    true_positives = len(set(retrieved_links) & set(correct_links))
    precision = true_positives / len(retrieved_links) if retrieved_links else 0
    recall = true_positives / len(correct_links) if correct_links else 0
    f1 = 2 * (precision * recall) / (precision + recall) if (precision + recall) > 0 else 0
    mrr = calculate_mrr(retrieved_links, correct_links)
    return precision, recall, mrr, f1


def get_assert(output: str, context) -> bool | float | dict[str, Any]:
    correct_chunks = context["vars"]["correct_chunks"]

    try:
        precision, recall, mrr, f1 = evaluate_retrieval(output, correct_chunks)
        metrics: dict[str, float] = {}
        metrics["precision"] = precision
        metrics["recall"] = recall
        metrics["f1"] = f1
        metrics["mrr"] = mrr
        print("指标")
        print(metrics)
        overall_score = True
        if f1 < 0.3:
            overall_score = False
        return {
            "pass": overall_score,  # 如果 f1 > 0.3 则通过，否则失败
            "score": f1,
            "reason": f"精确率：{precision} \n 召回率：{recall} \n F1 分数：{f1} \n MRR：{mrr}",
            "componentResults": [
                {
                    "pass": True,
                    "score": mrr,
                    "reason": f"MRR 为 {mrr}",
                    "named_scores": {"MRR": mrr},
                },
                {
                    "pass": True,
                    "score": precision,
                    "reason": f"精确率为 {precision}",
                    "named_scores": {"Precision": precision},
                },
                {
                    "pass": True,
                    "score": recall,
                    "reason": f"召回率为 {recall}",
                    "named_scores": {"Recall": recall},
                },
                {"pass": True, "score": f1, "reason": f"F1 为 {f1}", "named_scores": {"F1": f1}},
            ],
        }
    except Exception as e:
        return {
            "pass": False,  # 如果 f1 > 0.3 则通过，否则失败
            "score": f1,
            "reason": f"意外错误：{str(e)}",
            "componentResults": [
                {
                    "pass": False,
                    "score": mrr,
                    "reason": f"意外错误：{str(e)}",
                    "named_scores": {"MRR": mrr},
                },
                {
                    "pass": False,
                    "score": precision,
                    "reason": f"意外错误：{str(e)}",
                    "named_scores": {"Precision": precision},
                },
                {
                    "pass": False,
                    "score": recall,
                    "reason": f"意外错误：{str(e)}",
                    "named_scores": {"Recall": recall},
                },
                {
                    "pass": False,
                    "score": f1,
                    "reason": f"意外错误：{str(e)}",
                    "named_scores": {"F1": f1},
                },
            ],
        }
