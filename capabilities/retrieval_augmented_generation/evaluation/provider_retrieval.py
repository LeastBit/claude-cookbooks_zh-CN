import json
import os

from anthropic import Anthropic
from vectordb import SummaryIndexedVectorDB, VectorDB

# 初始化向量数据库
db = VectorDB("anthropic_docs")
# 加载 Claude 文档
with open("../data/anthropic_docs.json") as f:
    anthropic_docs = json.load(f)
db.load_data(anthropic_docs)


def retrieve_base(query, options, context):
    input_query = context["vars"]["query"]
    results = db.search(input_query, k=3)
    outputs = []
    for result in results:
        outputs.append(result["metadata"]["chunk_link"])
    print(outputs)
    result = {"output": outputs}
    return result


# 初始化向量数据库
db_summary = SummaryIndexedVectorDB("anthropic_docs_summaries")
# 加载 Claude 文档
with open("../data/anthropic_summary_indexed_docs.json") as f:
    anthropic_docs_summaries = json.load(f)
db_summary.load_data(anthropic_docs_summaries)


def retrieve_level_two(query, options, context):
    input_query = context["vars"]["query"]
    results = db_summary.search(input_query, k=3)
    outputs = []
    for result in results:
        outputs.append(result["metadata"]["chunk_link"])
    print(outputs)
    result = {"output": outputs}
    return result


def _rerank_results(query: str, results: list[dict], k: int = 3) -> list[dict]:
    # 准备带索引的摘要
    summaries = []
    print(len(results))
    for i, result in enumerate(results):
        summary = "[{}] 文档：{} {}".format(
            i, result["metadata"]["chunk_heading"], result["metadata"]["summary"]
        )
        summary += " \n {}".format(result["metadata"]["text"])
        summaries.append(summary)

    # 用换行符连接摘要
    joined_summaries = "\n".join(summaries)

    prompt = f"""
    查询：{query}
    你将收到一组文档，每个文档前都有方括号中的索引号。你的任务是从列表中选择{k}个最相关的文档来帮助我们回答查询。

    {joined_summaries}

    仅输出{k}个最相关文档的索引，按相关性排序，用逗号分隔，用XML标签括起来：
    <relevant_indices>在此处填写您的索引编号，用逗号分隔</relevant_indices>
    """

    client = Anthropic(api_key=os.environ.get("ANTHROPIC_API_KEY"))
    try:
        # 使用 Haiku 重排序，与 notebook 中的检索步骤保持一致：这项任务简短，
        # 因此更快也更便宜。不使用预填充或 temperature：当前模型会拒绝这两种参数。
        response = client.messages.create(
            model="claude-haiku-5-5",
            max_tokens=1024,
            messages=[{"role": "user", "content": prompt}],
            stop_sequences=["</relevant_indices>"],
        )

        response_text = "".join(b.text for b in response.content if b.type == "text").strip()
        indices_str = response_text.split("<relevant_indices>")[-1].strip()
        relevant_indices = []
        for idx in indices_str.split(","):
            try:
                relevant_indices.append(int(idx.strip()))
            except ValueError:
                continue  # 跳过无效索引
        print(indices_str)
        print(relevant_indices)
        # 如果我们没有获得足够多的有效索引，则回退到按原始顺序的前k个
        if len(relevant_indices) == 0:
            relevant_indices = list(range(min(k, len(results))))

        # 确保我们没有超出范围的索引
        relevant_indices = [idx for idx in relevant_indices if idx < len(results)]

        # 返回重排序的结果
        reranked_results = [results[idx] for idx in relevant_indices[:k]]
        # 分配降序相关性得分
        for i, result in enumerate(reranked_results):
            result["relevance_score"] = (
                100 - i
            )  # 最高得分为100，每个排名递减1

        return reranked_results

    except Exception as e:
        print(f"重排序过程中发生错误：{str(e)}")
        # 回退到返回前k个结果而不重排序
        return results[:k]


# 初始化向量数据库
db_rerank = SummaryIndexedVectorDB("anthropic_docs_summaries_rerank")
# 加载 Claude 文档
with open("../data/anthropic_summary_indexed_docs.json") as f:
    anthropic_docs_summaries = json.load(f)
db_rerank.load_data(anthropic_docs_summaries)


def retrieve_level_three(query, options, context):
    # 第1步：从摘要数据库获取初始结果
    initial_results = db_rerank.search(query, k=20)

    # 第2步：重新排序结果
    reranked_results = _rerank_results(query, initial_results, k=3)

    # 第3步：从重新排序的结果生成新的上下文字符串
    new_context = ""
    for result in reranked_results:
        chunk = result["metadata"]
        new_context += (
            f"\n <document> \n {chunk['chunk_heading']}\n\n{chunk['text']} \n </document> \n"
        )

    outputs = []
    for result in reranked_results:
        outputs.append(result["metadata"]["chunk_link"])
    print(outputs)
    result = {"output": outputs}
    return result
