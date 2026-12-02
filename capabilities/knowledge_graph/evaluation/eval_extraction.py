"""知识图谱抽取的精确率/召回率评分。

在两篇人工标注的文章上重跑指南中的抽取提示词，
并针对 data/sample_triples.json 报告实体与关系的 P/R/F1。
"""

import json
from pathlib import Path
from typing import Literal
from urllib.parse import quote

import anthropic
import requests
from dotenv import load_dotenv
from pydantic import BaseModel

MODEL = "claude-haiku-5-5"
WIKI_API = "https://en.wikipedia.org/api/rest_v1/page/summary/"
# 维基媒体政策要求请求必须带有可识别的 User-Agent
HEADERS = {"User-Agent": "claude-cookbooks/1.0 (https://github.com/anthropics/claude-cookbooks)"}

EntityType = Literal["PERSON", "ORGANIZATION", "LOCATION", "EVENT", "ARTIFACT"]


class Entity(BaseModel):
    name: str
    type: EntityType
    description: str


class Relation(BaseModel):
    source: str
    predicate: str
    target: str


class ExtractedGraph(BaseModel):
    entities: list[Entity]
    relations: list[Relation]


PROMPT = """从下面的文档中抽取知识图谱。

<document>
{text}
</document>

只抽取围绕该文档核心主题的实体——跳过顺带提及的内容。每条关系都必须\
连接两个您抽取出的实体。"""

DATA_DIR = Path(__file__).parent.parent / "data"


def load_alias_map() -> dict[str, str]:
    """把各种表面形式变体映射到金标准中的规范名称。

    没有这份映射，预测出的 "National Aeronautics and Space Administration"
    永远无法匹配金标准中的 "NASA"，关系召回率会被人为压低。
    该文件与 notebook 共用，以保证内联评分与独立脚本评分保持一致。
    """
    with open(DATA_DIR / "alias_map.json", encoding="utf-8") as f:
        return json.load(f)


def fetch_summary(title: str) -> str:
    slug = quote(title.replace(" ", "_"), safe="")
    r = requests.get(WIKI_API + slug, headers=HEADERS, timeout=10)
    r.raise_for_status()
    return r.json()["extract"]


def extract(client: anthropic.Anthropic, text: str) -> ExtractedGraph:
    response = client.messages.parse(
        model=MODEL,
        max_tokens=4096,
        messages=[{"role": "user", "content": PROMPT.format(text=text)}],
        output_format=ExtractedGraph,
    )
    return response.parsed_output


def prf(predicted: set, gold: set) -> tuple[float, float, float]:
    tp = len(predicted & gold)
    p = tp / len(predicted) if predicted else 0.0
    r = tp / len(gold) if gold else 0.0
    f1 = 2 * p * r / (p + r) if (p + r) else 0.0
    return p, r, f1


def main() -> None:
    load_dotenv()
    client = anthropic.Anthropic()
    alias_map = load_alias_map()

    def canon(name: str) -> str:
        lower = name.lower().strip()
        return alias_map.get(lower, lower)

    with open(DATA_DIR / "sample_triples.json", encoding="utf-8") as f:
        gold = json.load(f)

    ent_p_sum = ent_r_sum = ent_f_sum = 0.0
    rel_p_sum = rel_r_sum = rel_f_sum = 0.0
    scored = 0

    for title, labels in gold.items():
        try:
            text = fetch_summary(title)
            result = extract(client, text)
        except (requests.RequestException, anthropic.APIError) as e:
            print(f"跳过 {title}：{e}")
            continue
        scored += 1

        pred_ents = {canon(e.name) for e in result.entities}
        gold_ents = {canon(e["name"]) for e in labels["entities"]}
        ep, er, ef = prf(pred_ents, gold_ents)
        ent_p_sum += ep
        ent_r_sum += er
        ent_f_sum += ef

        pred_rels = {(canon(r.source), canon(r.target)) for r in result.relations}
        gold_rels = {(canon(r["source"]), canon(r["target"])) for r in labels["relations"]}
        rp, rr, rf = prf(pred_rels, gold_rels)
        rel_p_sum += rp
        rel_r_sum += rr
        rel_f_sum += rf

        print(f"\n{title}")
        print(f"  实体：  P={ep:.2f}  R={er:.2f}  F1={ef:.2f}")
        print(f"  关系：  P={rp:.2f}  R={rr:.2f}  F1={rf:.2f}")
        missed_ents = gold_ents - pred_ents
        if missed_ents:
            print(f"  遗漏的实体：{', '.join(sorted(missed_ents))}")
        missed_rels = gold_rels - pred_rels
        if missed_rels:
            print(f"  遗漏的关系：{len(missed_rels)} 条")

    if not scored:
        print("没有为任何文档评分。")
        return

    print(f"\n{'=' * 50}")
    print(f"在 {scored} 篇文档上做宏平均：")
    print(
        f"  实体：  P={ent_p_sum / scored:.2f}  "
        f"R={ent_r_sum / scored:.2f}  F1={ent_f_sum / scored:.2f}"
    )
    print(
        f"  关系：  P={rel_p_sum / scored:.2f}  "
        f"R={rel_r_sum / scored:.2f}  F1={rel_f_sum / scored:.2f}"
    )


if __name__ == "__main__":
    main()
