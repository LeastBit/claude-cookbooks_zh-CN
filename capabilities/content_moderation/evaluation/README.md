# 评估

在三个领域的带标签样本（`data/<domain>/samples.jsonl`）上运行完整流水线，并把
每个决策与其预期标签比较。使用 cookbook 目录下的 `engine.py` 与 `pipeline.py`，
也就是指南所导入的同一批模块。

```bash
pip install anthropic python-dotenv
# 在 capabilities/content_moderation/ 下（需要 ANTHROPIC_API_KEY）：
python evaluation/run_eval.py
```

ad_creatives 领域使用 `data/ad_creatives/rules.golden.json` 中手写的规则集；
另外两个领域在首次运行时由 Claude 编译，并缓存在 `evaluation/compiled/` 下。
结果写入 `evaluation/results.json`。
