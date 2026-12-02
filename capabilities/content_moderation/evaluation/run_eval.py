"""跨所有领域的端到端评估。

对 ../data/ 下的每个领域：
  1. 获取规则。ad_creatives 使用手写的金标准规则集；其他领域由 Claude
     根据各自的 policies.md 编译（缓存在 ./compiled/<domain>.json；
     删除缓存可强制重新编译）。
  2. 为 samples.jsonl 中的每个样本抽取字段（每个样本一次 Claude 调用；
     样本带有图片时使用视觉能力）。
  3. 进行确定性评估，并把决策与该样本的预期标签比较。

写入 results.json，并打印按领域划分的表格。

从 capabilities/content_moderation/ 下运行：   python evaluation/run_eval.py
需要在 ANTHROPIC_API_KEY 中提供 Anthropic API key（在本脚本旁边放一个 .env 文件也可以）。
"""

import json
import pathlib
import sys

from dotenv import load_dotenv

load_dotenv()

HERE = pathlib.Path(__file__).parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))

from engine import evaluate, validate_document  # noqa: E402
from pipeline import compile_policies, extract_fields  # noqa: E402

COMPILED = HERE / "compiled"
COMPILED.mkdir(exist_ok=True)

DOMAINS = ["ad_creatives", "product_listings", "ugc"]


def load_domain(name: str) -> dict:
    d = ROOT / "data" / name
    return {
        "dir": d,
        "schema": json.loads((d / "schema.json").read_text()),
        "context": json.loads((d / "context.json").read_text()),
        "policies": (d / "policies.md").read_text(),
        "samples": [
            json.loads(line)
            for line in (d / "samples.jsonl").read_text().splitlines()
            if line.strip()
        ],
    }


def rules_for(name: str, dom: dict) -> dict:
    if name == "ad_creatives":
        return json.loads((dom["dir"] / "rules.golden.json").read_text())
    cache = COMPILED / f"{name}.json"
    if cache.exists():
        return json.loads(cache.read_text())
    print(f"  正在用 Claude 编译 {name} 的政策…")
    doc, attempts = compile_policies(dom["policies"], dom["schema"], dom["context"])
    print(
        f"  共 {len(attempts)} 轮编译完成：{len(doc['rules'])} 条规则，"
        f"{len(doc.get('derived_fields', {}))} 个派生字段，{len(doc.get('uncompilable', []))} 条不可编译"
    )
    cache.write_text(json.dumps(doc, indent=2))
    return doc


def main() -> None:
    results = {"domains": {}, "totals": {"correct": 0, "n": 0}}
    for name in DOMAINS:
        dom = load_domain(name)
        doc = rules_for(name, dom)
        problems = validate_document(doc, dom["schema"], dom["context"])
        if problems:
            raise ValueError(f"{name}：规则集未通过静态校验：{problems}")

        print(f"\n═══ {name} —— {len(doc['rules'])} 条规则，{len(dom['samples'])} 个样本")
        rows = []
        for s in dom["samples"]:
            image = dom["dir"] / s["image"] if s.get("image") else None
            fields = extract_fields(
                s["submission"], dom["schema"], doc.get("derived_fields", {}), image_path=image
            )
            verdict = evaluate(doc["rules"], fields, s["context"])
            ok = verdict.decision == s["expected"]
            rows.append(
                {
                    "name": s["name"],
                    "expected": s["expected"],
                    "got": verdict.decision,
                    "ok": ok,
                    "fired": [r.rule_id for r in verdict.fired],
                    "unknown": [r.rule_id for r in verdict.unknown],
                }
            )
            mark = "✓" if ok else "✗"
            print(
                f"  {mark} {s['name']:<38} 期望 {s['expected']:<12} 实际 {verdict.decision:<12} "
                f"命中：{', '.join(r.rule_id for r in verdict.fired) or '—'}"
            )
        correct = sum(r["ok"] for r in rows)
        results["domains"][name] = {"rows": rows, "correct": correct, "n": len(rows)}
        results["totals"]["correct"] += correct
        results["totals"]["n"] += len(rows)
        print(f"  → {correct}/{len(rows)} 个决策正确")

    t = results["totals"]
    print(
        f"\n═══ 合计：{t['correct']}/{t['n']} 个决策正确 "
        f"（{100 * t['correct'] / t['n']:.0f}%）"
    )
    (HERE / "results.json").write_text(json.dumps(results, indent=2))
    print(f"结果已写入 {HERE / 'results.json'}")


if __name__ == "__main__":
    main()
