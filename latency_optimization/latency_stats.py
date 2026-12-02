"""延迟 cookbook 已记录扫描的统计、表格与图表。不调用 API。

results/sweep.jsonl 与 results/race.jsonl 中，每次计入的任务尝试占一行。每个文件里，每种配置都在相同的轮次中运行相同的任务，
因此每次比较都在一轮内完成，再跨轮合并。"""

import json
import re
from dataclasses import dataclass, fields

import matplotlib.pyplot as plt
import numpy as np
from IPython.display import HTML
from matplotlib.lines import Line2D

PERCENTILES = {"p50": 0.5, "p90": 0.9}
# 百分位指标度量的是什么，以 "p50" 或 "p90" 前面的词为键：(字段, 其描述)。
# "p90" 度量每个任务的秒数（整个任务的 TTLT），"first token p90" 度量到首个可见 token 的秒数
WAITS = {
    "": ("secs", "任务耗时（秒）"),
    "first token": ("first_token_secs", "到首个可见 token 的耗时（秒）"),
}
# Anthropic 的图表配色。模型按顺序取前三种分类色相
COLORS = {"opus": "#2a78d6", "sonnet": "#eb6834", "haiku": "#1baf7a"}
INK, SOFT_INK = "#0b0b0b", "#52514e"  # 主要文本与次要文本
GREY, GRID, SURFACE = (
    "#c3c2b7",
    "#e1e0d9",
    "#fcfcfb",
)  # 坐标轴与所有应当后退的元素、网格线、背景
BRAND = {
    "figure.facecolor": SURFACE,
    "axes.facecolor": SURFACE,
    "axes.axisbelow": True,  # 网格线是实线，因此要压在其他元素下面
    "axes.edgecolor": GREY,
    "axes.labelcolor": SOFT_INK,
    "axes.titlecolor": INK,
    "grid.color": GRID,
    "legend.labelcolor": SOFT_INK,
    "text.color": INK,
    "xtick.color": GREY,
    "xtick.labelcolor": SOFT_INK,
    "ytick.color": GREY,
    "ytick.labelcolor": SOFT_INK,
}
TIE = 1e-9  # 差异如此之小即视为相等：准确率打平很常见，浮点舍入不应破坏平局


def _text(rows, places=1):
    """把每个值转成文本。以 " s" 结尾的表头把单位交给它的值：{"done, s": 4.5} 读作 4.5s"""
    form = {float: f"{{:.{places}f}}".format, int: "{:,}".format}

    def cell(k, v):
        text = form.get(type(v), str)(v)
        return (k[:-2].rstrip(","), f"{text}s") if k.endswith(" s") else (k, text)

    return [dict(cell(k, v) for k, v in row.items()) for row in rows]


def _aligned(rows):
    """把文本行组成一张对齐的表：第一列左对齐，其余列右对齐"""
    wide = {k: max(len(k), *(len(row[k]) for row in rows)) for k in rows[0]}
    first, *rest = wide
    lines = (
        [row[first].ljust(wide[first]), *(row[k].rjust(wide[k]) for k in rest)]
        for row in [{k: k for k in wide}, *rows]
    )
    return "\n".join("   ".join(line).rstrip() for line in lines)


def show(rows, places=1):
    """把字典按对齐的表格打印，浮点数保留 `places` 位小数，并在秒数后标出单位"""
    print(_aligned(_text(rows, places)))


class Table(HTML):
    """一张 HTML 表格；在无法渲染 HTML 输出的地方，它以与 show() 相同的对齐表格形式呈现"""

    def __init__(self, html, text):
        super().__init__(html)
        self.text = text

    def __repr__(self):
        return self.text


def table(rows):
    """把同样的行组成 HTML 表格。值不做转义，因此可以携带诸如 <b> 的标签"""
    rows = _text(rows)
    lines = [
        [f"<th>{k}</th>" for k in rows[0]],
        *([f"<td>{v}</td>" for v in r.values()] for r in rows),
    ]
    html = "<table>" + "".join(f"<tr>{''.join(line)}</tr>" for line in lines) + "</table>"
    untagged = [{k: re.sub(r"</?\w+>", "", v) for k, v in r.items()} for r in rows]
    return Table(html, _aligned(untagged))


def show_task(row, cfg):
    """先为任务的每次模型调用显示一行，再打印任务合计。cfg：该任务运行时的配置，用于计价"""
    from IPython.display import display

    calls = [
        {
            "call": f"{row['task']}，第 {n} 次调用",
            "wait, s": c["secs"],
            "tools called": "、".join(c["tools"]),
            "input tokens": c["input_tokens"],
            "cache read, tokens": c["cache_read"],
            "cache write, tokens": c["cache_write"],
            "output tokens": c["output_tokens"],
            "of which thinking": c["thinking_tokens"],
        }
        for n, c in enumerate(row["calls"], 1)
    ]
    # 每次调用都为 0 的、以 "tokens" 结尾的列（不启用缓存时任务里的缓存列）会被略去
    empty = {k for k in calls[0] if k.endswith("tokens") and not any(c[k] for c in calls)}
    display(table([{k: v for k, v in c.items() if k not in empty} for c in calls]))
    secs = sum(c["secs"] for c in row["calls"])
    usd = sum(cfg.dollars(c) for c in row["calls"])
    grade = "正确" if row["correct"] else "错误"
    print(f"→ {grade}，等待模型 {secs:.1f}s，${usd:.3f}\n")


def first_visible_token(line):
    """从任务开始到首个可见 token（即第一个不是思考的内容：文本或工具调用）的秒数：首次调用到其首个 token 的时间
    （该 token 会把隐藏的思考也算作 token），再加上按该调用自身的每输出 token 秒数折算的思考时间。日志没有标记思考
    在哪里结束，因此当首次调用发生思考时这是估算值，不思考时则是服务端自己的测量值"""
    if "call_first_visible_secs" in line:  # 日志中有该字段时直接测得
        return line["call_first_visible_secs"][0]
    first, secs = line["call_first_token_secs"][0], line["call_secs"][0]
    tokens, thinking = line["call_output_tokens"][0], line["call_thinking_tokens"][0]
    return first + thinking * (secs - first) / tokens if tokens else first


def _wait(metric):
    """对 "p90"、"first token p90" 之类的百分位指标返回 (字段, 分位)，对待平均的字段返回 None"""
    wait, _, percentile = metric.rpartition(" ")
    return (WAITS[wait][0], PERCENTILES[percentile]) if percentile in PERCENTILES else None


def in_words(metric):
    """用文字表述百分位指标，与图表中打印的一致。"first token p90" 读作 "p90 到首个可见 token 的秒数" """
    wait, _, percentile = metric.rpartition(" ")
    return f"{percentile} {WAITS[wait][1]}"


@dataclass(frozen=True)
class Versus:
    """一种配置对另一种配置：秒数、调用次数、token 或美元的比值，或准确率的百分点差"""

    change: float
    lo: float  # lo 到 hi 是 95% 区间
    hi: float
    rounds: tuple  # 每一轮中的同一数值
    verdict: str  # "cut"、"raised" 或 "not significant"


class Sweep:
    def __init__(self, path, config, draws=2000, seed=210384, keep=None, stop=None):
        """path：日志，每行一个 JSON 对象，或作为一份日志读取的日志列表。config：notebook 中的 Config 类。每一行都会用
        同名字段构建一个实例，其 dollars() 为该行的 token 计价。draws：每个区间的重抽次数。keep：若给出，只读取 keep(line)
        为真的行。stop：若给出，运行超过这么多秒的任务按 notebook 的 run_task() 停止时的方式计分：它用掉 `stop` 秒且
        未记录任何内容，因此判为错误。它的调用与 token 保持日志中的原样"""
        self.config = config
        paths = path if isinstance(path, (list, tuple)) else [path]
        lines = [json.loads(line) for p in paths for line in open(p)]
        lines = [line for line in lines if keep is None or keep(line)]
        # 混合指标让各类任务（type 字段）等权，任务内部各难度等权
        levels = sorted({(r["type"], r["level"]) for r in lines})
        types = [kind for kind, _ in levels]
        self.share = {level: 1 / len(set(types)) / types.count(kind) for kind, level in levels}
        self.hardest = tuple(
            max(lv for k, lv in levels if k == kind) for kind in sorted(set(types))
        )
        # 同一簇中的任务（比如同一家维修厂的两个预筛）一起重抽，归入较低的难度级别
        stratum = {}
        for r in lines:
            mine = (r["type"], r["level"])
            stratum[r["cluster"]] = min(stratum.get(r["cluster"], mine), mine)
        number = {cluster: i for i, cluster in enumerate(sorted(stratum))}
        self.rounds = sorted({r["round"] for r in lines})
        self.rows, seen = {}, set()
        for r in lines:
            cfg = config(**{f.name: r[f.name] for f in fields(config)})
            assert (cfg, r["round"], r["task"]) not in seen, (
                f"{r['task']} 在第 {r['round']} 轮中为 {cfg.name} 出现了两次。如果日志含有 config "
                "所缺的字段（例如 caching），请传入包含该字段的 config 类"
            )
            seen.add((cfg, r["round"], r["task"]))
            if stop is not None and r["secs"] > stop:
                r |= {"secs": float(stop), "correct": False}
            if "call_first_token_secs" in r:
                r["first_token_secs"] = first_visible_token(r)
            r |= {
                "usd": cfg.dollars(r),
                "calls": len(r["call_secs"]),
                "group": number[r["cluster"]],
            }
            self.rows.setdefault((cfg, r["round"]), []).append(r)
        self.settings = sorted({cfg for cfg, _ in self.rows}, key=lambda cfg: cfg.order)
        # 计算 95% 区间时，在每个难度级别内对任务做有放回重抽。一次重抽同时适用于所有配置与轮次，
        # 从而保持每次比较都是配对的。第 0 行是任务本来的样子
        rng = np.random.default_rng(seed)
        strata = [np.array([number[c] for c in sorted(stratum) if stratum[c] == s]) for s in levels]
        self.draws = np.zeros((1 + draws, len(stratum)))
        self.draws[0] = 1
        for draw in self.draws[1:]:
            for ids in filter(len, strata):
                np.add.at(draw, ids[rng.integers(0, len(ids), len(ids))], 1)
        self._memo = {}

    def pick(self, **want):
        """字段匹配的配置，如 pick(model=OPUS, effort="low")"""
        return [cfg for cfg in self.settings if all(getattr(cfg, f) == v for f, v in want.items())]

    def stat(self, cfg, metric, **only):
        """metric："p50" 或 "p90"（每任务秒数），"first token p50" 或 "first token p90"（到首个可见 token 的秒数），
        或要平均的字段（"correct"、"usd"、"calls"、"output_tokens"）。
        only：只保留部分任务，如 type="quote" 或 level=sweep.hardest。
        返回形状为 (轮数, 1 + 重抽次数) 的数组，第 0 列是任务本来的样子"""
        only = {f: v if isinstance(v, tuple) else (v,) for f, v in only.items()}
        memo = (cfg, metric, tuple(sorted(only.items())))
        if memo not in self._memo:
            out = []
            for rnd in self.rounds:
                rows = [r for r in self.rows[(cfg, rnd)] if all(r[f] in v for f, v in only.items())]
                assert rows, f"第 {rnd} 轮中 {cfg.name} 没有符合 {only} 的任务"
                w = self.draws[:, [r["group"] for r in rows]]
                level = np.array([r["level"] for r in rows])
                # 每个难度级别都保留其权重份额，无论重抽或剔除情况如何
                for lv in np.unique(level):
                    total = w[:, level == lv].sum(axis=1, keepdims=True)
                    w[:, level == lv] *= self.share[lv] / np.where(total > 0, total, 1)
                total = w.sum(axis=1)
                # 某次重抽若不含 `only` 保留的任何任务，就会 0 除以 0，其数值为 NaN
                with np.errstate(invalid="ignore"):
                    # 加权百分位：按秒数排序，取累计权重首次达到该分位的任务
                    if _wait(metric):
                        field, quantile = _wait(metric)
                        assert all(field in r for r in rows), (
                            f"日志中 {cfg.name} 没有 call_first_token_secs"
                        )
                        order = np.argsort([r[field] for r in rows], kind="stable")
                        reached = (
                            np.cumsum(w[:, order], axis=1) / total[:, None] >= quantile - 1e-12
                        )
                        secs = np.array([r[field] for r in rows])[order][reached.argmax(axis=1)]
                        out.append(np.where(total > 0, secs, np.nan))
                    else:
                        out.append(w @ np.array([r[metric] for r in rows], float) / total)
            self._memo[memo] = np.array(out)
        return self._memo[memo]

    def value(self, cfg, metric, **only):
        """在任务本来的样子上调用 stat()，再跨轮取平均"""
        return float(self.stat(cfg, metric, **only)[:, 0].mean())

    def versus(self, cfg, base, metric="p50"):
        """cfg 对 base。秒数、计数与美元给出比值，取各轮比值几何平均。当 95% 区间不含 1 且每一轮都落在同一侧时，
        记为 "cut" 或 "raised"，前提是至少三轮。metric="correct" 给出百分点差，仅按其区间判断"""
        a, b = self.stat(cfg, metric), self.stat(base, metric)
        if metric == "correct":
            each, null = 100 * (a - b), 0
            pooled, below, above = each.mean(axis=0), True, True
        else:
            each, null = a / b, 1
            pooled, enough = np.exp(np.log(each).mean(axis=0)), len(self.rounds) >= 3
            below = enough and (each[:, 0] < 1 - TIE).all()
            above = enough and (each[:, 0] > 1 + TIE).all()
        lo, hi = np.percentile(pooled[1:], [2.5, 97.5])
        cut, raised = below and hi < null - TIE, above and lo > null + TIE
        verdict = "cut" if cut else "raised" if raised else "not significant"
        return Versus(float(pooled[0]), float(lo), float(hi), tuple(each[:, 0]), verdict)

    def fit(self, cfg, rounds=None):
        """用过该配置每次模型调用的点拟合一条直线：秒数 = a + b * 输出 token。
        返回 (a, 100 * b)：每次调用的固定秒数，以及每 100 个输出 token 的秒数。rounds：默认全部轮次"""
        rows = [r for rnd in rounds or self.rounds for r in self.rows[(cfg, rnd)]]
        tokens = np.concatenate([r["call_output_tokens"] for r in rows])
        b, a = np.polyfit(tokens, np.concatenate([r["call_secs"] for r in rows]), 1)
        return float(a), float(100 * b)

    def frontier(self, settings, metric="p50"):
        """最快者在前：比每一个更快的配置都更准确的配置"""
        front = []
        for cfg in sorted(
            settings, key=lambda c: (self.value(c, metric), -self.value(c, "correct"))
        ):
            if not front or self.value(cfg, "correct") > self.value(front[-1], "correct") + TIE:
                front.append(cfg)
        return front

    def against(self, cfg, base, metric, form="×{:.2f}（{:.2f} 至 {:.2f}）"):
        """cfg 相对 base 的变化及其 95% 区间，被判定为 cut 或 raised 时加粗"""
        v = self.versus(cfg, base, metric)
        text = form.format(v.change, v.lo, v.hi).replace("-0.0", "+0.0")
        return "" if cfg == base else text if v.verdict == "not significant" else f"<b>{text}</b>"

    def result_row(self, cfg, base, versus="first row", rounds=False, waits=("p50", "p90")):
        """结果表中的一行：cfg 自身的数值，以及相对 base 的变化。versus：表头中对 base 的称呼。
        waits：要展示的百分位指标，如 "p50" 或 "first token p90"。rounds=True 时再为每个指标加上各轮的比值"""
        points = self.against(cfg, base, "correct", "{:+.1f}（{:+.1f} 至 {:+.1f}）")
        row = {"setting": cfg.name, "correct": f"{self.value(cfg, 'correct'):.1%}"}
        row[f"correct vs {versus}, points"] = points
        for metric in waits:
            seconds = self.value(cfg, metric)
            # 与 rank_row() 中一致：到首 token 的等待保留两位小数
            row[f"{metric} s"] = seconds if _wait(metric)[0] == "secs" else f"{seconds:.2f}"
            row[f"{metric} vs {versus}"] = self.against(cfg, base, metric)
            if rounds:
                each = self.versus(cfg, base, metric).rounds if cfg != base else ()
                row[f"{metric} ratio in each round"] = " ".join(f"{x:.2f}" for x in each)
        row["calls / task"] = self.value(cfg, "calls")
        row["output tokens / task"] = round(self.value(cfg, "output_tokens"))
        row["$ / task"] = f"${self.value(cfg, 'usd'):.4f}"
        return row

    def results_table(self, settings, base=None, rounds=False, waits=("p50", "p90")):
        """一张表，首行为 base（默认为基线 Config()），之后每种配置一行，均与 base 比较。
        在所有行中都为空的列会被略去，因为比较只针对 base"""
        base = base or self.config()
        rest = [cfg for cfg in settings if cfg != base]
        rows = [self.result_row(cfg, base, rounds=rounds, waits=waits) for cfg in [base, *rest]]
        return table(
            [{k: v for k, v in row.items() if any(r[k] != "" for r in rows)} for row in rows]
        )


def to_beat(sweep, cfg, products):
    """每个产品一行：cfg 在该产品所看指标上的 p50 与 p90。products：{名称: 其指标，如 "first token p90"}"""
    rows = []
    for name, metric in products.items():
        wait, _, percentile = metric.rpartition(" ")
        places = 2 if wait else 1
        row = {"product": name, "wait": WAITS[wait][1]}
        row |= {p: f"{sweep.value(cfg, f'{wait} {p}'.strip()):.{places}f}s" for p in PERCENTILES}
        rows.append(row | {"optimizes for": percentile})
    return table(rows)


def rank_row(sweep, cfg, bounds, tied=""):
    """某产品排名中的一行：先是该产品自己的指标，然后每任务秒数。
    最难级别：各类任务在其最难级别上的准确率，等权平均"""
    hardest = np.mean([sweep.value(cfg, "correct", level=level) for level in sweep.hardest])
    row = {
        "setting": cfg.name,
        "correct (hardest level)": f"{sweep.value(cfg, 'correct'):.1%} ({hardest:.1%})",
    }
    for metric in dict.fromkeys((bounds.metric, "p50", "p90")):
        seconds = sweep.value(cfg, metric)
        # 到首 token 的等待都不到一两秒，因此保留两位小数
        row[f"{metric} s"] = seconds if _wait(metric)[0] == "secs" else f"{seconds:.2f}"
    return row | {"$ / task": f"${sweep.value(cfg, 'usd'):.4f}", "tied with the fastest": tied}


def _color(name):
    return next(c for part, c in COLORS.items() if part in name.lower())


def _marks(settings):
    """为配置中出现的每种循环指定一个标记，顺序与表格列出的顺序一致"""
    loops = dict.fromkeys(cfg.loop_name for cfg in sorted(settings, key=lambda cfg: cfg.order[-1]))
    return dict(zip(loops, "osD^vP", strict=False))


def _entry(label, marker="o", color=SOFT_INK, lw=0, **look):
    """图例中的一项"""
    return Line2D([], [], marker=marker, color=color, lw=lw, label=label, **look)


def _tidy(ax, title):
    ax.spines[["top", "right"]].set_visible(False)
    ax.set_title(title, loc="left", fontsize=11)


@plt.rc_context(BRAND)
def curve_chart(rows):
    """单 token 回复的秒数随提示词长度的变化，每个模型一条线。
    rows: [{"model", "prompt tokens", "s"}]"""
    _, ax = plt.subplots(figsize=(7, 3.6))
    names = dict.fromkeys(r["model"] for r in rows)
    for name in names:
        points = [r for r in rows if r["model"] == name]
        xs = [p["prompt tokens"] / 1000 for p in points]
        ax.plot(xs, [p["s"] for p in points], marker="o", ms=5, color=_color(name))
    ax.set_xlabel("prompt token 数（千）")
    ax.set_ylabel("单 token 回复的秒数")
    ax.set_xlim(0)
    ax.set_ylim(0)
    ax.grid(True)
    legend = [_entry(name, color=_color(name)) for name in names]
    ax.legend(handles=legend, frameon=False, fontsize=9, loc="upper left")
    _tidy(ax, "延迟与输入提示词长度的关系")
    plt.show()


@plt.rc_context(BRAND)
def speed_chart(sweep, settings):
    """每次模型调用的秒数对其输出 token 数，并画出 sweep.fit() 拟合的直线，每种配置的模型一种颜色"""
    _, ax = plt.subplots(figsize=(7, 4))
    legend, tops = [], []
    for cfg in settings:
        rows = [r for rnd in sweep.rounds for r in sweep.rows[(cfg, rnd)]]
        tokens = np.concatenate([r["call_output_tokens"] for r in rows])
        secs = np.concatenate([r["call_secs"] for r in rows])
        color = _color(cfg.name)
        ax.scatter(tokens, secs, s=6, alpha=0.25, color=color, linewidths=0)
        a, b = sweep.fit(cfg)  # 每次调用的秒数，以及每 100 个输出 token 的秒数
        end = np.percentile(tokens, 95)  # 直线只覆盖该模型多数调用所在的区间
        ax.plot([0, end], [a, a + b * end / 100], color=color, lw=2)
        tops.append((np.percentile(tokens, 99), np.percentile(secs, 99)))
        model = cfg.name.split(" · ")[0]
        legend.append(_entry(f"{model}，{round(100 / b)} tokens/s", color=color, lw=2, marker=""))
    # 坐标轴停在 99 分位，以免少数长调用把其余点压扁
    ax.set_xlim(0, max(x for x, _ in tops))
    ax.set_ylim(0, max(y for _, y in tops))
    ax.set_xlabel("单次调用的输出 token 数")
    ax.set_ylabel("单次调用的秒数")
    ax.grid(True)
    ax.legend(handles=legend, frameon=False, fontsize=9, loc="upper left")
    _tidy(ax, "调用耗时与输出 token 数的关系（medium effort）")
    plt.show()


@plt.rc_context(BRAND)
def frontier_chart(sweep, settings, bounds, pick, title):
    """准确率对 bounds.metric 处的秒数，按模型着色。前沿只在达标的配置上勾勒，且只有前沿与 pick 标注名称"""
    metric = bounds.metric
    inside, marks = [cfg for cfg in settings if not bounds.outside(cfg)], _marks(settings)
    at = {cfg: (sweep.value(cfg, metric), sweep.value(cfg, "correct")) for cfg in settings}
    floor = min(0.9, bounds.bar - 0.03) - 0.01
    front = sweep.frontier(inside, metric)
    _, ax = plt.subplots(figsize=(10, 6))
    xs, ys = [at[cfg][0] for cfg in front], [at[cfg][1] for cfg in front]
    ax.step(
        [*xs, max(at[cfg][0] for cfg in inside)],
        [*ys, ys[-1]],
        where="post",
        color=GREY,
        lw=4,
        alpha=0.6,
        zorder=1,
    )
    for cfg in settings:
        (x, y), color = at[cfg], _color(cfg.name)
        edge = INK if cfg.speed == "fast" else color
        ax.plot(x, y, marks[cfg.loop_name], color=color, mec=edge, ms=8, zorder=3)
    ax.plot(*at[pick], "*", color=INK, mec=SURFACE, ms=22, zorder=5)
    named, heights = sorted({*front, pick}, key=lambda cfg: at[cfg][1]), []
    # 名称排在右侧一列，与各自的标记齐平，两个会重叠时就往上挪
    for cfg in named:
        heights.append(max(at[cfg][1], heights[-1] + (1 - floor) / 28) if heights else at[cfg][1])
    for cfg, y in zip(named, np.array(heights) - max(0, heights[-1] - 1), strict=True):
        tie = {"arrowstyle": "-", "lw": 0.6, "color": _color(cfg.name), "alpha": 0.6}
        where = {"xytext": (1.01, y), "textcoords": ("axes fraction", "data"), "va": "center"}
        ax.annotate(cfg.name, at[cfg], fontsize=8.5, color=SOFT_INK, arrowprops=tie, **where)
    ax.axhline(bounds.bar, color=INK, ls="--", lw=1)
    label = f"质量线 {bounds.bar:.0%}"
    ax.annotate(label, (0.07, bounds.bar), xycoords=("axes fraction", "data"), va="top", fontsize=9)
    ax.set_xscale("log")
    ax.margins(x=0.06)
    ax.set_ylim(floor, 1.003)
    lo, hi = ax.get_xlim()
    ticks = [
        t for t in (0.3, 0.4, 0.5, 0.7, 1, 1.5, 2, 3, 4, 5, 7, 10, 15, 20, 30) if lo <= t <= hi
    ]
    ax.set_xticks(ticks, [f"{t:g}" for t in ticks])
    ax.xaxis.set_minor_formatter(lambda *_: "")
    ax.yaxis.set_major_formatter(lambda v, _: f"{v:.0%}")
    below = dict.fromkeys(
        cfg.with_loop("baseline loop").name for cfg in settings if at[cfg][1] < floor
    )
    note = f"\n正确率低于 {floor:.0%} 的标记不绘制：{', '.join(below)}" if below else ""
    ax.set_xlabel(f"{in_words(metric)}，对数刻度{note}")
    ax.set_ylabel("任务正确率")
    legend = [_entry(loop, mark) for loop, mark in marks.items()]
    legend += [_entry("黑色描边：快速模式", mfc=GREY, mec=INK, color=SURFACE)]
    legend += [_entry(f"{name.title()} 5.5", color=c) for name, c in COLORS.items()]
    legend += [_entry("达标配置的前沿", marker="", color=GREY, lw=4)]
    legend += [_entry("达标配置中最快的一个", "*", INK, mec=SURFACE, ms=13)]
    ax.legend(
        handles=legend,
        frameon=False,
        fontsize=8.5,
        ncols=5,
        loc="upper left",
        bbox_to_anchor=(0, -0.14 - 0.03 * bool(below)),
    )
    _tidy(ax, title)
    plt.show()
