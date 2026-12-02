# 知识图谱抽取评估

针对 `../data/sample_triples.json` 中人工标注的金标准集，为实体与关系抽取打分。

## 运行

在仓库根目录下安装依赖并设置 API key：

```bash
uv sync --all-extras
cp .env.example .env  # 然后编辑 .env，加入 ANTHROPIC_API_KEY
```

然后执行：

```bash
uv run python capabilities/knowledge_graph/evaluation/eval_extraction.py
```

## 指标

**实体 P/R/F1** —— 若抽取出的实体规范化后的名称与同一文档中的某个金标准实体匹配，则计为真阳性。规范化会转为小写，并通过 `data/alias_map.json` 映射已知的表面形式变体（"National Aeronautics and Space Administration" → "nasa"）。

**关系 P/R/F1** —— 若一条关系的两个端点规范化后都与某个金标准（source, target）配对匹配，则计为真阳性。**谓词措辞被忽略**："commanded" 与 "was commander of" 都算，但同一对实体之间一个语义上错误的谓词（例如 "destroyed"）同样会算。这使得报告出的关系召回率是一个上界——它衡量的是抽取器是否找对了*连接*，而不是是否正确标注了连接。若要更严格的评分，可以再加入谓词相似度检查（例如为每个候选配对调用一次 Claude 判定）。

## 预期基线

下表的区间是用 `claude-haiku-4-5` 配合指南中的抽取提示词记录下来的；脚本现在默认使用 `claude-haiku-5-5`，因此请重跑一次以刷新这些数值：

| 指标 | P | R | F1 |
|---|---|---|---|
| 实体 | 0.80–0.90 | 0.70–0.85 | 0.75–0.85 |
| 关系 | 0.70–0.85 | 0.55–0.70 | 0.60–0.75 |

这些区间仅供参考；由于模型的不确定性，实际得分每次运行都会有所波动。

关系召回率是其中最难看的数字——抽取器往往偏保守，宁可少给几条高置信度的边，也不追求全覆盖。把抽取提示词调向更高召回率（例如"抽取文中陈述的每一条关系，哪怕是次要的"）会以牺牲精确率为代价。
