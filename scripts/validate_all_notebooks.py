#!/usr/bin/env python3
"""
带仪表板与报告功能的综合笔记本验证工具。

功能：
- 带检查点的渐进式验证
- 问题分类与自动修复
- 带趋势的仪表板生成
- GitHub 问题导出
- 带状态持久化的幂等运行
"""

import argparse
import json
import os
import re
import subprocess
from datetime import datetime
from pathlib import Path

NO_CREDS_WARNING = (
    "⚠️  警告：ANTHROPIC_API_KEY 与 ANTHROPIC_AUTH_TOKEN 均未设置，将跳过执行测试。"
)


def has_anthropic_credentials() -> bool:
    """是否具备可用于 notebook 执行的 Anthropic API 凭据。"""
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


# 每个模型家族中最新的模型。所有更旧的模型都映射到其中之一。
LATEST_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-1", "claude-haiku-5-5"}

# API 仍在提供服务，但同一家族中已有更新的模型 -> 警告（可自动修复）。
SUPERSEDED_MODELS: dict[str, str] = {
    # Opus 家族
    "claude-opus-5": "claude-opus-5-5",
    "claude-opus-4-8": "claude-opus-5-5",
    "claude-opus-4-7": "claude-opus-5-5",
    "claude-opus-4-6": "claude-opus-5-5",
    "claude-opus-4-5-20251101": "claude-opus-5-5",
    "claude-opus-4-5": "claude-opus-5-5",
    # Sonnet 家族
    "claude-sonnet-5": "claude-sonnet-5-5",
    "claude-sonnet-4-6": "claude-sonnet-5-5",
    # Fable 家族
    "claude-fable-5": "claude-fable-5-1",
    # Haiku 家族
    "claude-haiku-4-5-20251001": "claude-haiku-5-5",
    "claude-haiku-4-5": "claude-haiku-5-5",
}

# 已退役（API 返回 404），或已正式弃用并公布退役日期（见 model-deprecations 页面）
# -> 错误（可自动修复）。
RETIRED_MODELS: dict[str, str] = {
    # Opus 家族
    "claude-opus-4-1-20250805": "claude-opus-5-5",  # 2026-08-05 退役
    "claude-opus-4-1": "claude-opus-5-5",
    "claude-opus-4-20250514": "claude-opus-5-5",
    "claude-opus-4-0": "claude-opus-5-5",
    "claude-3-opus-20240229": "claude-opus-5-5",
    "claude-3-opus-latest": "claude-opus-5-5",
    # Sonnet 家族
    "claude-sonnet-4-5-20250929": "claude-sonnet-5-5",  # 2026-09-30 弃用，2026-11-30 退役
    "claude-sonnet-4-5": "claude-sonnet-5-5",
    "claude-sonnet-4-20250514": "claude-sonnet-5-5",
    "claude-sonnet-4-0": "claude-sonnet-5-5",
    "claude-3-7-sonnet-20250219": "claude-sonnet-5-5",
    "claude-3-7-sonnet-latest": "claude-sonnet-5-5",
    "claude-3-5-sonnet-20240620": "claude-sonnet-5-5",
    "claude-3-5-sonnet-20241022": "claude-sonnet-5-5",
    "claude-3-5-sonnet-latest": "claude-sonnet-5-5",
    "claude-3-sonnet-20240229": "claude-sonnet-5-5",
    # Haiku 家族
    "claude-3-5-haiku-20241022": "claude-haiku-5-5",
    "claude-3-5-haiku-latest": "claude-haiku-5-5",
    "claude-3-haiku-20240307": "claude-haiku-5-5",
}

# 每个旧 ID -> 其替代模型（先查已被取代的，再查已退役的；供 --auto-fix 使用）。
OLDER_MODELS: dict[str, str] = {**SUPERSEDED_MODELS, **RETIRED_MODELS}


def model_id_pattern(model_id: str) -> re.Pattern[str]:
    """整段 ID 匹配器：`claude-opus-5` 不能匹配到 `claude-opus-5-5` 或 Bedrock 的
    `anthropic.claude-*` ID 内部，因此这里不能使用简单的子串检查。"""
    return re.compile(r"(?<![\w.-])" + re.escape(model_id) + r"(?![\w-])")


OLDER_MODEL_PATTERNS = {old: model_id_pattern(old) for old in OLDER_MODELS}

# 带日期的第一方 ID（例如 claude-sonnet-4-5-20250929）。后行断言会跳过 Bedrock ID
# （anthropic.claude-...-v1:0），这类 ID 合法地带有日期。
DATED_MODEL_PATTERN = re.compile(r"(?<![\w.])claude-[a-z0-9.-]+?-\d{8}(?!-v\d)")

# 有意固定使用旧模型的 notebook（价格表、已记录的评估/基准测试结果、特定模型的计费行为）。
# 这里的旧模型命中只作为提示信息报告，永不自动修复。需与
# tests/notebook_tests/test_notebooks.py 中的 TestModelUsage.ALLOWED_LEGACY_MODELS 保持同步，
# 但仅固定 Bedrock ID 的条目除外（例如 finetuning_on_bedrock）：上面的模式不会匹配
# `anthropic.` 前缀 ID 的内部，因此 Bedrock ID 不在本脚本的处理范围内。上面的模型表同样
# 镜像在 .claude/skills/cookbook-audit/validate_notebook.py（单 notebook 审查）中。
PINNED_LEGACY_NOTEBOOKS = {
    "cost_optimization/cost_optimization.ipynb",
    "fable_5_fallback_billing/guide.ipynb",
    "multimodal/crop_tool.ipynb",
    "evals/agentic_search/reproduce_agentic_search_benchmarks.ipynb",
    # 这两个 notebook 讲解的是 assistant 消息预填充技术，只有 Claude Haiku 4.5 支持。
    "misc/how_to_enable_json_mode.ipynb",
    "misc/sampling_past_max_tokens.ipynb",
}


REPO_ROOT = Path(__file__).resolve().parent.parent


def is_pinned_legacy_notebook(notebook_path: Path) -> bool:
    """当 notebook 相对仓库根目录的路径出现在 PINNED_LEGACY_NOTEBOOKS 中时返回 True
    （精确匹配，与 TestModelUsage.ALLOWED_LEGACY_MODELS 的键方式一致）。"""
    try:
        rel = Path(notebook_path).resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return False
    return rel in PINNED_LEGACY_NOTEBOOKS


class NotebookValidator:
    """检查 Jupyter notebook 中的常见问题。"""

    def __init__(self):
        self.state_file = Path(".notebook_validation_state.json")
        self.checkpoint_file = Path(".notebook_validation_checkpoint.json")
        self.state = self.load_state()

    def load_state(self) -> dict:
        """如果存在，加载之前的验证状态。"""
        if self.state_file.exists():
            try:
                with open(self.state_file) as f:
                    return json.load(f)
            except json.JSONDecodeError:
                print("警告：无法解析状态文件，将重新开始")

        return {
            "version": "1.0",
            "last_full_run": None,
            "notebooks": {},
            "history": [],
            "ignored": {},
        }

    def save_state(self):
        """保存当前状态到文件。"""
        # 更新历史记录
        total = len(self.state["notebooks"])
        passing = sum(1 for n in self.state["notebooks"].values() if n.get("status") == "pass")

        today = datetime.now().strftime("%Y-%m-%d")

        # 更新或添加今天的条目
        if self.state["history"] and self.state["history"][-1]["date"] == today:
            self.state["history"][-1] = {"date": today, "passing": passing, "total": total}
        else:
            self.state["history"].append({"date": today, "passing": passing, "total": total})

        # 只保留最近 30 天的历史记录
        self.state["history"] = self.state["history"][-30:]

        with open(self.state_file, "w") as f:
            json.dump(self.state, f, indent=2, default=str)

    def validate_notebook(self, notebook_path: Path, mode: str = "full") -> dict:
        """验证单个笔记本。"""
        result = {"status": "pass", "issues": [], "last_validated": datetime.now().isoformat()}

        # 快速结构检查
        try:
            with open(notebook_path) as f:
                nb = json.load(f)
        except Exception as e:
            result["status"] = "error"
            result["issues"].append(
                {"type": "invalid_json", "severity": "critical", "details": str(e)}
            )
            return result

        # 检查空单元格
        for i, cell in enumerate(nb.get("cells", [])):
            if not cell.get("source"):
                result["issues"].append(
                    {
                        "type": "empty_cell",
                        "severity": "info",
                        "cell": i,
                        "details": "发现空单元格",
                    }
                )

        # 检查错误输出
        for i, cell in enumerate(nb.get("cells", [])):
            if cell.get("cell_type") == "code":
                for output in cell.get("outputs", []):
                    if output.get("output_type") == "error":
                        result["status"] = (
                            "warning" if result["status"] == "pass" else result["status"]
                        )
                        result["issues"].append(
                            {
                                "type": "error_output",
                                "severity": "warning",
                                "cell": i,
                                "details": "单元格包含错误输出",
                            }
                        )

        pinned = is_pinned_legacy_notebook(notebook_path)
        for i, cell in enumerate(nb.get("cells", [])):
            if cell.get("cell_type") == "code":
                source = "".join(cell.get("source", []))

                # 检查带日期的 API 模型 ID（排除必须带日期的 Bedrock ID）
                for dated_model in DATED_MODEL_PATTERN.findall(source):
                    result["status"] = "warning" if result["status"] == "pass" else result["status"]
                    result["issues"].append(
                        {
                            "type": "dated_model_id",
                            "severity": "warning",
                            "cell": i,
                            "details": (
                                f"发现带日期的模型 ID '{dated_model}'。请改用不带日期的"
                                f"别名（{', '.join(sorted(LATEST_MODELS))}）。"
                            ),
                        }
                    )

                # 检查已被取代（仍在服务）和已退役（404）的模型；按整段 ID
                # 匹配，见 model_id_pattern。
                for old_model, new_model in OLDER_MODELS.items():
                    if not OLDER_MODEL_PATTERNS[old_model].search(source):
                        continue
                    retired = old_model in RETIRED_MODELS
                    if pinned:
                        result["issues"].append(
                            {
                                "type": "pinned_legacy_model",
                                "severity": "info",
                                "cell": i,
                                "details": {"current": old_model, "suggested": new_model},
                            }
                        )
                        continue
                    if retired:
                        result["status"] = "error"
                    elif result["status"] == "pass":
                        result["status"] = "warning"
                    result["issues"].append(
                        {
                            "type": "retired_model" if retired else "superseded_model",
                            "severity": "error" if retired else "warning",
                            "cell": i,
                            "details": {"current": old_model, "suggested": new_model},
                        }
                    )

                # 检查硬编码的 API key
                if "sk-ant-" in source:
                    result["status"] = "error"
                    result["issues"].append(
                        {
                            "type": "hardcoded_api_key",
                            "severity": "critical",
                            "cell": i,
                            "details": "检测到硬编码的 Claude API key",
                        }
                    )
                elif (
                    "api_key=" in source.lower()
                    and "os.environ" not in source
                    and "getenv" not in source
                ):
                    result["status"] = "error"
                    result["issues"].append(
                        {
                            "type": "api_key_not_env",
                            "severity": "critical",
                            "cell": i,
                            "details": "API key 未使用环境变量",
                        }
                    )

        # 若为完整模式，则执行 notebook
        if mode == "full" and result["status"] != "error":
            if has_anthropic_credentials():
                exec_result = self.execute_notebook(notebook_path)
                if not exec_result["success"]:
                    result["status"] = "error"
                    result["issues"].append(
                        {
                            "type": "execution_failure",
                            "severity": "error",
                            "details": exec_result["error"],
                        }
                    )

        return result

    def execute_notebook(self, notebook_path: Path) -> dict:
        """执行 notebook 并返回执行是否成功。"""
        cmd = [
            "jupyter",
            "nbconvert",
            "--to",
            "notebook",
            "--execute",
            "--ExecutePreprocessor.timeout=120",
            "--output",
            "/dev/null",
            "--stdout",
            str(notebook_path),
        ]

        try:
            # 此处 cmd 完全可控，因此 subprocess.run 使用 shell=False 是安全的
            result = subprocess.run(cmd, capture_output=True, timeout=130, text=True)  # noqa: S603
            if result.returncode == 0:
                return {"success": True}
            else:
                # 从 stderr 中提取错误信息
                error_lines = result.stderr.split("\n")
                error_msg = next(
                    (line for line in error_lines if "Error" in line or "error" in line),
                    "执行失败",
                )
                return {"success": False, "error": error_msg[:200]}  # 限制错误信息长度
        except subprocess.TimeoutExpired:
            return {"success": False, "error": "执行超时（>120s）"}
        except FileNotFoundError:
            return {"success": False, "error": "未找到 jupyter 命令"}
        except Exception as e:
            return {"success": False, "error": str(e)[:200]}

    def generate_dashboard(self) -> str:
        """生成验证结果的仪表板视图。"""
        if not self.state["notebooks"]:
            return "尚未验证任何笔记本。请先运行验证。"

        total = len(self.state["notebooks"])
        passing = sum(1 for n in self.state["notebooks"].values() if n.get("status") == "pass")

        # 计算百分比
        percentage = (passing / total * 100) if total > 0 else 0

        # 按类型归类问题
        issues_by_type = {}
        for path, data in self.state["notebooks"].items():
            for issue in data.get("issues", []):
                issue_type = issue["type"]
                if issue_type not in issues_by_type:
                    issues_by_type[issue_type] = []
                issues_by_type[issue_type].append((path, issue))

        # 构建仪表板
        dashboard = f"""
📊 笔记本验证仪表板
════════════════════════════════════════════

总体情况：{passing}/{total} 个笔记本通过验证 ({percentage:.1f}%)
"""

        # 添加进度条
        bar_length = 20
        filled = int(bar_length * passing / total) if total > 0 else 0
        bar = "█" * filled + "░" * (bar_length - filled)
        dashboard += f"进度：[{bar}]\n"

        # 如果有历史记录，添加趋势
        if len(self.state["history"]) > 1:
            prev = self.state["history"][-2]
            prev_pct = (prev["passing"] / prev["total"] * 100) if prev["total"] > 0 else 0
            change = percentage - prev_pct
            trend = "📈" if change > 0 else "📉" if change < 0 else "➡️"
            dashboard += f"趋势：{trend} {change:+.1f}% 相比上次运行\n"

        dashboard += "\n" + "─" * 45 + "\n"

        # 按严重程度分组问题
        critical_issues = []
        error_issues = []
        warning_issues = []
        info_issues = []

        for _issue_type, notebooks in issues_by_type.items():
            for path, issue in notebooks:
                if issue["severity"] == "critical":
                    critical_issues.append((path, issue))
                elif issue["severity"] == "error":
                    error_issues.append((path, issue))
                elif issue["severity"] == "warning":
                    warning_issues.append((path, issue))
                else:
                    info_issues.append((path, issue))

        # 按严重程度显示
        if critical_issues:
            dashboard += f"\n🔴 严重问题 ({len(critical_issues)})\n"
            dashboard += "必须立即修复：\n"
            for path, issue in critical_issues[:5]:
                dashboard += f"  • {Path(path).name}: {issue['type'].replace('_', ' ')}\n"
            if len(critical_issues) > 5:
                dashboard += f"  ...以及另外 {len(critical_issues) - 5} 个\n"

        if error_issues:
            dashboard += f"\n🟠 错误 ({len(error_issues)})\n"
            for path, issue in error_issues[:5]:
                dashboard += f"  • {Path(path).name}: {issue.get('details', issue['type'])[:50]}\n"
            if len(error_issues) > 5:
                dashboard += f"  ...以及另外 {len(error_issues) - 5} 个\n"

        if warning_issues:
            dashboard += f"\n🟡 警告 ({len(warning_issues)})\n"
            # 按类型分组警告
            warning_types = {}
            for _path, issue in warning_issues:
                wtype = issue["type"]
                if wtype not in warning_types:
                    warning_types[wtype] = 0
                warning_types[wtype] += 1

            for wtype, count in warning_types.items():
                dashboard += f"  • {wtype.replace('_', ' ').title()}: {count} 个笔记本\n"

        # 添加快速操作
        dashboard += "\n" + "─" * 45 + "\n"
        dashboard += "快速操作：\n"

        if any(
            i[1]["type"] in ("superseded_model", "retired_model")
            for i in error_issues + warning_issues
        ):
            dashboard += "  → 运行 --auto-fix 以更新已被取代和已退役的模型 ID\n"
        if critical_issues:
            dashboard += "  → 首先修复严重安全问题\n"
        if not has_anthropic_credentials():
            dashboard += (
                "  → 设置 ANTHROPIC_API_KEY（或 ANTHROPIC_AUTH_TOKEN）以启用执行测试\n"
            )

        return dashboard

    def export_github_issue(self) -> str:
        """将结果导出为 GitHub 问题 markdown。"""
        if not self.state["notebooks"]:
            return "没有可导出的验证结果。请先运行验证。"

        total = len(self.state["notebooks"])
        passing = sum(1 for n in self.state["notebooks"].values() if n.get("status") == "pass")
        percentage = (passing / total * 100) if total > 0 else 0

        # 分组问题
        critical = []
        errors = []
        warnings = []

        for path, data in self.state["notebooks"].items():
            for issue in data.get("issues", []):
                if issue["severity"] == "critical":
                    critical.append((path, issue))
                elif issue["severity"] == "error":
                    errors.append((path, issue))
                elif issue["severity"] == "warning":
                    warnings.append((path, issue))

        # 构建 markdown
        markdown = f"""## 📊 笔记本验证报告

**日期：** {datetime.now().strftime("%Y-%m-%d %H:%M")}
**状态：** {passing}/{total} 个笔记本通过验证 ({percentage:.1f}%)
"""

        # 添加进度条
        bar_length = 30
        filled = int(bar_length * passing / total) if total > 0 else 0
        bar = "█" * filled + "░" * (bar_length - filled)
        markdown += f"**进度：** `[{bar}]`\n\n"

        # 如有历史记录，添加趋势图
        if len(self.state["history"]) > 1:
            markdown += "<details>\n<summary>📈 趋势（最近 7 次运行）</summary>\n\n```\n"
            for entry in self.state["history"][-7:]:
                pct = (entry["passing"] / entry["total"] * 100) if entry["total"] > 0 else 0
                bar_len = int(pct / 5)  # 缩放到 20 个字符
                markdown += f"{entry['date']}: {'█' * bar_len:<20} {pct:.1f}% ({entry['passing']}/{entry['total']})\n"
            markdown += "```\n\n</details>\n\n"

        # 严重问题
        if critical:
            markdown += f"### 🔴 严重问题 ({len(critical)})\n"
            markdown += "**必须立即修复** - 安全风险：\n\n"

            for path, issue in critical:
                rel_path = Path(path).relative_to(".") if Path(path).is_absolute() else path
                markdown += f"- [ ] `{rel_path}`\n"
                markdown += f"  - **问题：** {issue['type'].replace('_', ' ').title()}\n"
                markdown += f"  - **单元格：** {issue.get('cell', 'N/A')}\n"
                markdown += f"  - **详情：** {issue.get('details', 'N/A')}\n\n"

        # 错误
        if errors:
            markdown += f"### 🟠 执行错误 ({len(errors)})\n"
            markdown += "无法运行的笔记本：\n\n"

            error_dict = {}
            for path, issue in errors:
                rel_path = str(Path(path).relative_to(".") if Path(path).is_absolute() else path)
                if rel_path not in error_dict:
                    error_dict[rel_path] = []
                error_dict[rel_path].append(issue)

            for path, issues in list(error_dict.items())[:10]:
                markdown += f"- [ ] `{path}`\n"
                for issue in issues:
                    details = issue.get("details", "")
                    if isinstance(details, str) and len(details) > 100:
                        details = details[:100] + "..."
                    markdown += f"  - {details}\n"
                markdown += "\n"

            if len(error_dict) > 10:
                markdown += f"\n*...以及另外 {len(error_dict) - 10} 个有错误的笔记本*\n\n"

        # 警告
        if warnings:
            markdown += f"### 🟡 警告 ({len(warnings)})\n"

            # 按类型分组
            warning_types = {}
            for path, issue in warnings:
                wtype = issue["type"]
                if wtype not in warning_types:
                    warning_types[wtype] = []
                warning_types[wtype].append((path, issue))

            for wtype, items in warning_types.items():
                markdown += f"\n**{wtype.replace('_', ' ').title()} ({len(items)} 个笔记本):**\n\n"

                for path, issue in items[:5]:
                    rel_path = Path(path).relative_to(".") if Path(path).is_absolute() else path
                    markdown += f"- [ ] `{rel_path}`"

                    details = issue.get("details", {})
                    if isinstance(details, dict) and "current" in details:
                        markdown += f" - `{details['current']}` → `{details['suggested']}`"
                    markdown += "\n"

                if len(items) > 5:
                    markdown += f"  - *...以及另外 {len(items) - 5} 个*\n"
                markdown += "\n"

        # 添加修复命令
        markdown += "### 🔧 快速修复命令\n\n```bash\n"
        markdown += "# 自动修复已被取代和已退役的模型 ID\n"
        markdown += "python scripts/validate_all_notebooks.py --auto-fix\n\n"
        markdown += "# 运行完整验证\n"
        markdown += "python scripts/validate_all_notebooks.py --full\n\n"
        markdown += "# 生成更新后的报告\n"
        markdown += "python scripts/validate_all_notebooks.py --export > report.md\n"
        markdown += "```\n"

        return markdown

    def run_validation(self, mode="quick", pattern="**/*.ipynb"):
        """对所有笔记本运行验证。"""
        notebooks = list(Path(".").glob(pattern))
        notebooks = [n for n in notebooks if ".ipynb_checkpoints" not in str(n)]

        if not notebooks:
            print(f"未找到匹配模式的笔记本：{pattern}")
            return

        print(f"\n🔍 在 {mode} 模式下验证 {len(notebooks)} 个笔记本...")
        print("─" * 50)

        failed = []
        warned = []

        for i, notebook in enumerate(notebooks, 1):
            # 检查是否需要重新验证
            nb_stat = notebook.stat()
            nb_mtime = datetime.fromtimestamp(nb_stat.st_mtime).isoformat()

            stored = self.state["notebooks"].get(str(notebook), {})

            # 如果未更改且未强制完整验证，则跳过
            if (
                stored.get("last_modified") == nb_mtime
                and mode == "quick"
                and stored.get("last_validated")
            ):
                status = stored.get("status", "unknown")
                icon = "✅" if status == "pass" else "⚠️" if status == "warning" else "❌"
                print(f"[{i:3}/{len(notebooks)}] {icon} {notebook} (已缓存)")
                if status == "error":
                    failed.append(notebook)
                elif status == "warning":
                    warned.append(notebook)
                continue

            # 验证
            print(f"[{i:3}/{len(notebooks)}] ", end="")
            result = self.validate_notebook(notebook, mode)

            # 存储结果
            self.state["notebooks"][str(notebook)] = {**result, "last_modified": nb_mtime}

            # 显示结果
            if result["status"] == "pass":
                print(f"✅ {notebook}")
            elif result["status"] == "warning":
                print(f"⚠️  {notebook}")
                warned.append(notebook)
                for issue in result["issues"][:2]:  # 显示前 2 个问题
                    details = issue.get("details", "")
                    if isinstance(details, dict):
                        details = str(details.get("current", details))
                    print(f"     → {issue['type']}: {str(details)[:60]}")
            else:
                print(f"❌ {notebook}")
                failed.append(notebook)
                for issue in result["issues"][:2]:
                    details = issue.get("details", "")
                    if isinstance(details, dict):
                        details = str(details.get("current", details))
                    print(f"     → {issue['type']}: {str(details)[:60]}")

            # 定期保存状态
            if i % 10 == 0:
                self.save_state()

        self.save_state()

        # 摘要
        print("\n" + "═" * 50)
        total = len(notebooks)
        passed = total - len(failed) - len(warned)
        print(f"✅ 通过：{passed}/{total}")
        if warned:
            print(f"⚠️  警告：{len(warned)}/{total}")
        if failed:
            print(f"❌ 失败：{len(failed)}/{total}")

        print(self.generate_dashboard())

    def run_progressive_validation(self):
        """在用户控制下分批运行验证。"""
        notebooks = list(Path(".").glob("**/*.ipynb"))
        notebooks = [n for n in notebooks if ".ipynb_checkpoints" not in str(n)]

        if not notebooks:
            print("未找到笔记本")
            return

        batch_size = 5
        total_batches = (len(notebooks) - 1) // batch_size + 1

        print("\n📚 渐进式验证")
        print(f"总计：{len(notebooks)} 个笔记本分为 {total_batches} 批")
        print("─" * 50)

        for batch_num, i in enumerate(range(0, len(notebooks), batch_size), 1):
            batch = notebooks[i : i + batch_size]
            print(f"\n📦 批次 {batch_num}/{total_batches}")

            batch_failed = []
            batch_warned = []

            for notebook in batch:
                print(f"  正在验证 {notebook}...", end=" ")
                result = self.validate_notebook(notebook, mode="quick")
                self.state["notebooks"][str(notebook)] = result

                if result["status"] == "pass":
                    print("✅")
                elif result["status"] == "warning":
                    print("⚠️")
                    batch_warned.append(notebook)
                    for issue in result["issues"][:1]:
                        print(f"    → {issue['type']}")
                else:
                    print("❌")
                    batch_failed.append(notebook)
                    for issue in result["issues"][:1]:
                        details = issue.get("details", issue["type"])
                        if isinstance(details, dict):
                            details = str(details)
                        print(f"    → {str(details)[:50]}")

            self.save_state()

            # 批次摘要
            if batch_failed or batch_warned:
                print(
                    f"\n  批次摘要：{len(batch_failed)} 个失败，{len(batch_warned)} 个警告"
                )

            # 询问是否继续
            if i + batch_size < len(notebooks):
                print("\n选项：")
                print("  [c] 继续下一批")
                print("  [d] 仪表板 - 显示当前统计")
                print("  [q] 退出并保存进度")

                choice = input("\n请选择 (c/d/q)：").strip().lower()

                if choice == "d":
                    print(self.generate_dashboard())
                    input("\n按回车键继续...")
                elif choice == "q":
                    print("进度已保存。使用 --resume 继续。")
                    break

    def auto_fix_issues(self):
        """自动修复安全的问题：已被取代和已退役的模型 ID。"""
        print("\n🔧 正在自动修复安全的问题...")
        print("─" * 50)

        fixable_notebooks = []

        # 找出存在可修复问题的笔记本
        for path, data in self.state["notebooks"].items():
            if not Path(path).exists():
                continue

            has_older_model = any(
                i["type"] in ("superseded_model", "retired_model") for i in data.get("issues", [])
            )
            if has_older_model:
                fixable_notebooks.append(Path(path))

        if not fixable_notebooks:
            print("未找到可自动修复的问题！")
            return

        print(f"找到 {len(fixable_notebooks)} 个存在已被取代或已退役模型的笔记本\n")

        fixed_count = 0
        for notebook_path in fixable_notebooks:
            print(f"正在修复 {notebook_path}...", end=" ")
            if self.fix_older_models(notebook_path):
                print("✅")
                fixed_count += 1
                # 重新验证
                result = self.validate_notebook(notebook_path, mode="quick")
                self.state["notebooks"][str(notebook_path)] = result
            else:
                print("❌ (失败)")

        self.save_state()

        print(f"\n✅ 成功修复了 {fixed_count}/{len(fixable_notebooks)} 个笔记本")

        if fixed_count > 0:
            print("\n重新运行验证以确认所有问题都已解决。")

    def fix_older_models(self, notebook_path: Path) -> bool:
        """将已被取代和已退役的模型 ID 替换为同一家族中最新的模型。"""
        if is_pinned_legacy_notebook(notebook_path):
            print("(已跳过：该 notebook 有意固定使用旧模型)", end=" ")
            return False
        try:
            with open(notebook_path) as f:
                nb = json.load(f)

            modified = False
            for cell in nb.get("cells", []):
                if cell.get("cell_type") == "code":
                    source = cell.get("source", [])
                    source_is_str = isinstance(source, str)
                    lines = [source] if source_is_str else source
                    new_source = []
                    cell_modified = False

                    for line in lines:
                        new_line = line
                        for old, new in OLDER_MODELS.items():
                            new_line, n = OLDER_MODEL_PATTERNS[old].subn(new, new_line)
                            if n:
                                cell_modified = True
                        new_source.append(new_line)

                    if cell_modified:
                        cell["source"] = new_source[0] if source_is_str else new_source
                        modified = True

            if modified:
                # 以良好的格式保存
                with open(notebook_path, "w") as f:
                    json.dump(nb, f, indent=1, ensure_ascii=False)

            return modified

        except Exception as e:
            print(f"错误：{e}")
            return False

    def interactive_menu(self):
        """主交互菜单。"""
        while True:
            print("\n" + "═" * 50)
            print("📓 笔记本验证工具")
            print("═" * 50)
            print("1. 快速扫描（仅结构，使用缓存）")
            print("2. 完整验证（含执行）")
            print("3. 渐进式验证（交互式）")
            print("4. 显示仪表板")
            print("5. 导出 GitHub 问题")
            print("6. 自动修复已被取代/已退役的模型 ID")
            print("7. 验证指定目录")
            print("8. 清除缓存并重新验证")
            print("9. 退出")
            print("─" * 50)

            choice = input("请选择操作 (1-9)：").strip()

            if choice == "1":
                self.run_validation(mode="quick")
            elif choice == "2":
                if not has_anthropic_credentials():
                    print("\n" + NO_CREDS_WARNING)
                    cont = input("仍要继续吗？(y/n)：")
                    if cont.lower() != "y":
                        continue
                self.run_validation(mode="full")
            elif choice == "3":
                self.run_progressive_validation()
            elif choice == "4":
                print(self.generate_dashboard())
            elif choice == "5":
                print("\n" + self.export_github_issue())
                save = input("\n保存到文件？(y/n)：")
                if save.lower() == "y":
                    filename = f"validation_report_{datetime.now().strftime('%Y%m%d_%H%M')}.md"
                    with open(filename, "w") as f:
                        f.write(self.export_github_issue())
                    print(f"✅ 已保存到 {filename}")
            elif choice == "6":
                self.auto_fix_issues()
            elif choice == "7":
                directory = input("请输入目录路径（例如 skills/）：").strip()
                pattern = (
                    f"{directory}**/*.ipynb"
                    if directory.endswith("/")
                    else f"{directory}/**/*.ipynb"
                )
                self.run_validation(mode="quick", pattern=pattern)
            elif choice == "8":
                self.state = {
                    "version": "1.0",
                    "last_full_run": None,
                    "notebooks": {},
                    "history": self.state.get("history", []),
                    "ignored": {},
                }
                print("缓存已清除！")
                self.run_validation(mode="quick")
            elif choice == "9":
                print("👋 再见！")
                break
            else:
                print("无效选项，请重试。")


def main():
    """主入口。"""
    parser = argparse.ArgumentParser(
        description="检查 Jupyter notebook 中的常见问题",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例：
  %(prog)s                    # 交互模式
  %(prog)s --quick           # 快速验证（使用缓存）
  %(prog)s --full            # 完整验证（含执行）
  %(prog)s --auto-fix        # 修复已被取代/已退役的模型 ID
  %(prog)s --export          # 导出 GitHub 问题 markdown
  %(prog)s --dashboard       # 显示验证仪表板
        """,
    )

    parser.add_argument(
        "--quick", action="store_true", help="运行快速验证（仅结构）"
    )
    parser.add_argument("--full", action="store_true", help="运行完整验证（含执行）")
    parser.add_argument("--dashboard", action="store_true", help="显示验证仪表板")
    parser.add_argument(
        "--export", action="store_true", help="将结果导出为 GitHub 问题 markdown"
    )
    parser.add_argument(
        "--auto-fix", action="store_true", help="自动修复已被取代和已退役的模型 ID"
    )
    parser.add_argument("--dir", metavar="PATH", help="验证指定目录")

    args = parser.parse_args()

    validator = NotebookValidator()

    # 处理命令行参数
    if args.quick:
        validator.run_validation(mode="quick")
    elif args.full:
        if not has_anthropic_credentials():
            print(NO_CREDS_WARNING)
        validator.run_validation(mode="full")
    elif args.dashboard:
        print(validator.generate_dashboard())
    elif args.export:
        print(validator.export_github_issue())
    elif args.auto_fix:
        validator.auto_fix_issues()
    elif args.dir:
        pattern = (
            f"{args.dir}/**/*.ipynb" if not args.dir.endswith("/") else f"{args.dir}**/*.ipynb"
        )
        validator.run_validation(mode="quick", pattern=pattern)
    else:
        # 交互模式
        validator.interactive_menu()


if __name__ == "__main__":
    main()
