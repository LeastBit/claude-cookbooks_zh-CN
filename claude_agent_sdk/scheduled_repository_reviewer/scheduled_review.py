#!/usr/bin/env python3
"""定时仓库评审，会话可续接且输出经 schema 校验。

需要 claude-agent-sdk 0.2.140 或更高版本。每次调用执行一次评审，须在评审器
自己的服务目录下运行，并把要评审的仓库作为参数传入：

    cd /srv/reviewer && . ./reviewer.env && .venv/bin/python scheduled_review.py /path/to/your/repo

首次调用是冷启动评审，会把会话 id、评审 id 以及发现项 id 持久化到本脚本旁边的
.last_review_session。之后每次调用都用后续 schema 续接该会话，因此回复会指回上
一次评审、列出已解决的发现项，并报告任何新问题。RESUME-LINK 行会把回复与已持久
化的状态逐字段比对。删除会话文件即可强制重建基线。把脚本指向另一个仓库则会自动
开启新的基线。

任何一次运行若没有打印完成行且以非零码退出，或打印了 RESUME-LINK-BROKEN 行
（完整运行在续接链路未保持时会打印该行），都会触发告警。cron 本身不保留退出码，
因此文档给出的 crontab 条目末尾接了一个 tail，把状态写成 REVIEW-RUN-EXIT 行写入
日志。两类失败都不会打印完成行：

* 以终态错误结果结束的运行（通常是超出 max_turns 或 max_budget_usd）会抛出
  本脚本捕获的带类型的 ResultError。脚本打印 REVIEW-RUN-INCOMPLETE 并以 1 退出。
  续接运行若在执行中途失败（最常见的原因是保存的会话已无法续接），还会清空会话
  文件并打印 SESSION-FILE-CLEARED，使下一轮无需人工介入即可冷启动重建基线。
* 完全没有产生终态结果的运行（例如进程被杀或连接始终未能建立）会抛出自身的异常
  类型，并带 traceback 以非零码退出。

退出码：评审完成时为 0，未完成时为 1，用法错误时为 2。
用法错误还会在 stdout 上打印一行 stage=usage 的失败行，这样部署有误的 crontab
也会在被重定向的日志里留下可 grep 的痕迹。

本文件是 scheduled_repository_reviewer.ipynb 的配套脚本，那个 notebook 详细讲解了
这里的每一项选择，包括何时应当重建而非续接。位于服务目录内部的仓库会被当作用法
错误拒绝：脚本会剥夺自己读取服务目录文件的权限，因此那样的评审会读完什么都没有
就“完成”。
"""

import asyncio
import json
import sys
import uuid
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    HookContext,
    HookMatcher,
    ProcessError,
    ResultError,
    ResultMessage,
    TextBlock,
    ToolUseBlock,
    query,
)

SERVICE_DIR = Path(__file__).resolve().parent
SESSION_FILE = SERVICE_DIR / ".last_review_session"

READ_ONLY_TOOLS = ["Read", "Glob", "Grep"]
MODEL = "claude-sonnet-5-5"
FIRST_RUN_BUDGET_USD = 2.00
FOLLOW_UP_BUDGET_USD = 0.50
# 按真实仓库的需要留有余量来设定规模。请结合每次运行总结行中的 cost_usd
# 数值进行调整。
FIRST_RUN_MAX_TURNS = 40
FOLLOW_UP_MAX_TURNS = 20
TEXT_LOG_CHARS = 400


def clip(text: Any) -> str:
    """把文本压平为一行长度受限的日志，发生截断时标出截断位置。

    发现项以自由文本形式返回，并会落入供其他工具 grep 的日志。丢弃不可打印
    字符并合并空白，可以保证每个字段各自独占一行日志。
    """
    printable = "".join(char if char.isprintable() else " " for char in str(text))
    flat = " ".join(printable.split())
    return flat if len(flat) <= TEXT_LOG_CHARS else flat[:TEXT_LOG_CHARS] + "..."


REVIEWER_SYSTEM_PROMPT = (
    "你是一个按计划定时运行的仓库评审智能体，没有人盯着你。用你的只读工具检查"
    "文件，保持评审简短，并按调用方 schema 所描述的那样以 JSON 对象作答。"
)


class Verdict(StrEnum):
    """定时评审可能报告的两种结论。"""

    OK = "ok"
    CONCERNS = "concerns"


VERDICT_VALUES = [verdict.value for verdict in Verdict]

FINDING_SCHEMA = {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
        "file": {"type": "string"},
        "summary": {"type": "string"},
    },
    "required": ["id", "file", "summary"],
}

FIRST_REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "review_id": {"type": "string"},
        "verdict": {"type": "string", "enum": VERDICT_VALUES},
        "findings": {"type": "array", "items": FINDING_SCHEMA},
    },
    "required": ["review_id", "verdict", "findings"],
}

# 续接运行额外要求的内容：同一个评审对象，外加指回上一次评审的链接。
# 合并首个 schema 可以让共用的那一半只定义一次。
CONTINUITY_PROPERTIES = {
    "previous_review_id": {"type": "string"},
    "previous_finding_ids": {"type": "array", "items": {"type": "string"}},
    "resolved": {"type": "array", "items": {"type": "string"}},
}

FOLLOW_UP_REVIEW_SCHEMA = FIRST_REVIEW_SCHEMA | {
    "properties": FIRST_REVIEW_SCHEMA["properties"] | CONTINUITY_PROPERTIES,
    "required": [*FIRST_REVIEW_SCHEMA["required"], *CONTINUITY_PROPERTIES.keys()],
}


@dataclass
class RunOutcome:
    """一次定时运行回报的结果。"""

    session_id: str | None = None
    subtype: str = "no_result"
    num_turns: int = 0
    total_cost_usd: float | None = None
    denials: int = 0
    payload: dict[str, Any] = field(default_factory=dict)
    tools_attempted: list[str] = field(default_factory=list)


def cold_prompt(review_id: str) -> str:
    """没有既有会话可依托时，用于评审的提示词。"""
    return (
        f"对当前目录中的仓库进行定时评审 {review_id}。"
        "读取源文件，报告你能指向具体文件和函数的正确性或安全性"
        "问题。为每个发现项给出 "
        "一到两句话的摘要，以及形如 "
        "F1、F2 的 id。如果至少报告了一个发现项，结论用 "
        '"concerns"；若仓库看起来干净，则用 "ok"。'
        f"把 {review_id} 原样回填为 review_id。"
    )


def follow_up_prompt(review_id: str) -> str:
    """续接上一次运行的会话时，用于评审的提示词。"""
    return (
        f"一个周期之后，对同一个仓库进行定时评审 {review_id}。"
        "先再次列出仓库的文件，然后读取源文件"
        "当前的样子。基于你在本次对话中做过的最近一次评审来作答："
        "把它的评审 id 放入 previous_review_id，把它报告过的发现项 id "
        "放入 previous_finding_ids。报告仍然适用的发现项，"
        "沿用你之前给它们的 id；在 resolved 中列出已不再适用的"
        "既往发现项 id；把任何新出现的问题作为新发现项报告，"
        "并配上一到两句话的摘要。"
        f"把 {review_id} 原样回填为 review_id。"
    )


def deny_reads_outside_repo(repo: Path):
    """拒绝任何解析后路径落在 repo 之外的 Read、Grep 或 Glob 调用。

    该 hook 以确定性的方式把 Grep 和 Glob 限制在范围内，而不是依赖 Read 规则
    对这些工具的覆盖。候选路径会解析符号链接，因此通过仓库内链接发起的 Read
    若最终落到仓库外，也会被拒绝。绝对的 Glob 模式、含 `..` 段的模式，以及
    含分段检查无法推断的花括号语法的模式一律拒绝，而不去信任它们会留在各自
    的搜索根目录内。
    """

    def denial(reason: str) -> dict[str, Any]:
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        }

    async def deny(
        input_data: dict[str, Any], tool_use_id: str | None, context: HookContext
    ) -> dict[str, Any]:
        tool_input = input_data.get("tool_input") or {}
        raw = tool_input.get("file_path") or tool_input.get("path")
        if raw:
            candidate = Path(raw).expanduser()
            if not candidate.is_absolute():
                candidate = repo / candidate
            candidate = candidate.resolve()
            if not candidate.is_relative_to(repo):
                return denial(f"路径位于被评审仓库之外：{candidate}")
        if input_data.get("tool_name") == "Glob":
            pattern = tool_input.get("pattern")
            if isinstance(pattern, str) and (
                pattern.startswith(("/", "~")) or "{" in pattern or ".." in pattern.split("/")
            ):
                return denial(f"glob 模式可能超出被评审仓库：{pattern}")
        return {}

    return deny


def review_options(
    repo: Path,
    schema: dict[str, Any],
    max_turns: int,
    resume_session_id: str | None = None,
    service_dir: Path | None = None,
) -> ClaudeAgentOptions:
    """为一次定时评审构建选项。"""
    options = ClaudeAgentOptions(
        # 智能体在被评审的仓库内工作。
        cwd=str(repo),
        system_prompt=REVIEWER_SYSTEM_PROMPT,
        tools=READ_ONLY_TOOLS,
        # 采用 // 锚定形式是有意为之：若只有单个前导斜杠，规则会锚定到设置来源
        # 而非文件系统根目录，结果什么都匹配不到，在 dontAsk 模式下所有读取
        # 都会被拒绝。repo 是绝对路径，因此渲染出的规则会保留双斜杠。
        allowed_tools=[f"Read(/{repo}/**)", "Glob", "Grep"],
        permission_mode="dontAsk",
        model=MODEL,
        # 把机器级和账号级配置的 MCP 服务器排除在本会话之外。
        strict_mcp_config=True,
        max_turns=max_turns,
        max_budget_usd=FOLLOW_UP_BUDGET_USD if resume_session_id else FIRST_RUN_BUDGET_USD,
        hooks={
            "PreToolUse": [
                HookMatcher(matcher="Read|Grep|Glob", hooks=[deny_reads_outside_repo(repo)])
            ]
        },
        # 在笔记本电脑上和在运行 cron 任务的机器上行为一致。
        setting_sources=[],
        output_format={"type": "json_schema", "schema": schema},
        # 冷启动时为 None，续接时为已持久化的会话 id。
        resume=resume_session_id,
    )
    if service_dir is not None:
        # 在 hook 之外再加一层独立的防护，hook 本身已经拒绝这些读取：
        # 在服务目录（env 文件与会话文件所在之处）上禁用 Read 工具。
        options.disallowed_tools = [f"Read(/{service_dir}/**)"]
    return options


def sequence_of(value: Any) -> list[Any]:
    """返回列表形字段的元素；若不是列表则返回空。"""
    match value:
        case [*items]:
            return items
        case _:
            return []


def verdict_of(payload: dict[str, Any]) -> Verdict:
    """从结构化回复中读取结论；字段缺失或无法识别时回退到 concerns。"""
    match payload:
        case {"verdict": str(value)} if value in VERDICT_VALUES:
            return Verdict(value)
        case _:
            return Verdict.CONCERNS


def finding_ids(payload: dict[str, Any]) -> list[str]:
    """从结构化回复中收集发现项 id。"""
    ids: list[str] = []
    for finding in sequence_of(payload.get("findings")):
        match finding:
            case {"id": str(finding_id)}:
                ids.append(finding_id)
    return ids


def string_items(value: Any) -> list[str]:
    """从列表形字段中收集纯字符串。"""
    return [item for item in sequence_of(value) if isinstance(item, str)]


def read_state() -> dict[str, Any]:
    """加载上一次运行持久化的状态；失败时回退为冷启动。"""
    try:
        state = json.loads(SESSION_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        print("--- 会话文件无法读取，改为冷启动")
        return {}
    return state if isinstance(state, dict) else {}


async def run_review(
    *,
    repo: Path,
    label: str,
    prompt: str,
    schema: dict[str, Any],
    max_turns: int,
    resume_session_id: str | None = None,
    service_dir: Path | None = None,
) -> RunOutcome:
    """执行一次评审并返回其结构化结果。"""
    options = review_options(repo, schema, max_turns, resume_session_id, service_dir)
    outcome = RunOutcome()
    # 终态错误结果的原始负载，保留下来是为了让下面的 except 分支
    # 能以带类型的方式重新抛出。
    error_result: dict[str, Any] | None = None
    try:
        async for message in query(prompt=prompt, options=options):
            match message:
                case AssistantMessage(content=blocks):
                    for block in blocks:
                        match block:
                            case TextBlock(text=text):
                                line = text.strip()
                                if line:
                                    # 限制每个文本块被定时日志吸收的篇幅。
                                    print(f"[{label}] {clip(line)}")
                            case ToolUseBlock(name=tool_name):
                                outcome.tools_attempted.append(tool_name)
                case ResultMessage() as result:
                    outcome.session_id = result.session_id
                    outcome.subtype = result.subtype
                    outcome.num_turns = result.num_turns
                    outcome.total_cost_usd = result.total_cost_usd
                    outcome.denials = len(result.permission_denials or [])
                    if isinstance(result.structured_output, dict):
                        outcome.payload = result.structured_output
                    error_result = asdict(result) if result.is_error else None
    except ProcessError as exc:
        # 当错误结果是 CLI 发出的最后一帧时，SDK 本身就会抛出 ResultError。
        # CLI 2.1.301（随 claude-agent-sdk 0.2.168 捆绑）会在其后发送一个
        # task_summary 帧，此时 SDK 便回退为裸的 ProcessError；于是我们从本循环
        # 已经看到的那个结果里以带类型的方式重新抛出，使调用方只需保留一个
        # 范围很窄的 `except ResultError`。
        if isinstance(exc, ResultError) or error_result is None:
            raise
        reason = "; ".join(error_result.get("errors") or []) or error_result.get("result")
        message = f"Claude Code 返回了错误结果：{reason or error_result.get('subtype')}"
        raise ResultError(message, data=error_result, exit_code=exc.exit_code) from exc
    return outcome


def report(label: str, outcome: RunOutcome) -> Verdict:
    """为一次运行打印调度器可解析的行并返回其结论。"""
    cost = f"{outcome.total_cost_usd:.4f}" if outcome.total_cost_usd is not None else "n/a"
    print(
        f"{label} session={outcome.session_id} subtype={outcome.subtype} "
        f"turns={outcome.num_turns} denials={outcome.denials} "
        f"cost_usd={cost} "
        f"tools_attempted={','.join(dict.fromkeys(outcome.tools_attempted)) or 'none'}"
    )
    verdict = verdict_of(outcome.payload)
    print(f"VERDICT: {verdict}")
    for finding in sequence_of(outcome.payload.get("findings")):
        match finding:
            case {"id": str(finding_id), "file": str(file_path), "summary": str(summary)}:
                print(f"  {clip(finding_id)} {clip(file_path)}: {clip(summary)}")
    return verdict


async def main() -> int:
    if len(sys.argv) != 2:
        print("usage: scheduled_review.py /path/to/repository", file=sys.stderr)
        print("REVIEW-RUN-INCOMPLETE stage=usage reason=missing-argument")
        return 2
    repo = Path(sys.argv[1]).resolve()
    if not repo.is_dir():
        print(f"用法：找不到仓库：{repo}", file=sys.stderr)
        print("REVIEW-RUN-INCOMPLETE stage=usage reason=repository-not-found")
        return 2
    if repo == SERVICE_DIR or SERVICE_DIR in repo.parents:
        # 服务目录的读取拒绝会让这次评审形同瞎子。
        print(
            f"用法：仓库 {repo} 位于服务目录内部，"
            "而本脚本拒绝了自己读取该目录的权限",
            file=sys.stderr,
        )
        print("REVIEW-RUN-INCOMPLETE stage=usage reason=repository-inside-service-directory")
        return 2
    if repo in SERVICE_DIR.parents:
        # 反向嵌套会把 env 文件放进评审范围之内。
        print(
            f"用法：服务目录 {SERVICE_DIR} 位于仓库 {repo} 内部；"
            "请把服务目录放在被评审仓库之外",
            file=sys.stderr,
        )
        print("REVIEW-RUN-INCOMPLETE stage=usage reason=service-directory-inside-repository")
        return 2
    state = read_state()
    resume_id = state.get("session_id")
    if not isinstance(resume_id, str) or not resume_id:
        resume_id = None
    if resume_id is not None and state.get("repo") != str(repo):
        print("--- 会话文件评审的是另一个仓库，改为冷启动")
        resume_id = None
    label = "resumed" if resume_id else "cold"
    review_id = f"review-{uuid.uuid4().hex[:8]}"
    print(f"--- scheduled review ({label}) | resume={resume_id or 'none'}")

    try:
        outcome = await run_review(
            repo=repo,
            service_dir=SERVICE_DIR,
            label=label,
            prompt=follow_up_prompt(review_id) if resume_id else cold_prompt(review_id),
            schema=FOLLOW_UP_REVIEW_SCHEMA if resume_id else FIRST_REVIEW_SCHEMA,
            max_turns=FOLLOW_UP_MAX_TURNS if resume_id else FIRST_RUN_MAX_TURNS,
            resume_session_id=resume_id,
        )
    except ResultError as exc:
        # CLI 报告了终态错误结果，SDK 在此处抛出。打印失败行并返回非零状态。
        # 完成行永远不会执行。exc.data 携带原始结果负载，
        # 因此失败行仍能报告失败的运行消耗了多少。
        cost = (exc.data or {}).get("total_cost_usd")
        cost_str = f"{cost:.4f}" if isinstance(cost, (int, float)) else "n/a"
        print(
            f"REVIEW-RUN-INCOMPLETE stage={label} subtype={exc.subtype} "
            f"reason={exc.terminal_reason} cost_usd={cost_str}"
        )
        if label == "resumed" and exc.subtype == "error_during_execution":
            # 续接运行在执行中途失败，最常见的原因是保存的会话已无法续接，
            # 因此清掉这条链接，让下一轮自行冷启动重建基线。因触达上限而
            # 失败的情况保留文件：其 subtype 是 error_max_turns 和
            # error_max_budget_usd，修法是改配置，而不是重置。
            SESSION_FILE.unlink(missing_ok=True)
            print("SESSION-FILE-CLEARED: next run reviews cold")
        return 1

    if outcome.subtype != "success" or outcome.session_id is None or not outcome.payload:
        cost = f"{outcome.total_cost_usd:.4f}" if outcome.total_cost_usd is not None else "n/a"
        print(f"REVIEW-RUN-INCOMPLETE stage={label} subtype={outcome.subtype} cost_usd={cost}")
        return 1
    report(label, outcome)

    # 持久化下一次运行断言真实连续性所需的内容：要续接的会话，
    # 以及后续运行必须回想起来的评审 id 和发现项 id。
    state_json = json.dumps(
        {
            "repo": str(repo),
            "session_id": outcome.session_id,
            "review_id": review_id,
            "finding_ids": finding_ids(outcome.payload),
        }
    )
    # 先写再改名：写入中途被杀掉的运行不会留下截断的 JSON，
    # 否则会导致一次不必要的冷启动重建。
    try:
        tmp_file = SESSION_FILE.with_name(SESSION_FILE.name + ".tmp")
        tmp_file.write_text(state_json, encoding="utf-8")
        tmp_file.replace(SESSION_FILE)
    except OSError as exc:
        # 评审本身已完成，只有持久化失败。清掉旧链接，让下一次运行冷启动重建，
        # 而不是去续接一个早于本次评审的会话。
        print(
            f"SESSION-STATE-NOT-SAVED: review completed, "
            f"state not persisted ({exc.__class__.__name__})"
        )
        try:
            SESSION_FILE.unlink(missing_ok=True)
            print("SESSION-FILE-CLEARED: next run reviews cold")
        except OSError:
            print("SESSION-FILE-STALE: next run resumes the previous session")
        return 1
    if resume_id is not None:
        prior_ids = string_items(state.get("finding_ids"))
        recalled = string_items(outcome.payload.get("previous_finding_ids"))
        matched = sorted(set(recalled) & set(prior_ids))
        echoed = outcome.payload.get("previous_review_id") == state.get("review_id")
        print(
            f"RESUME-LINK same_session={outcome.session_id == resume_id} "
            f"prior_review_id_echoed={echoed} "
            f"recalled_findings={len(matched)}/{len(set(prior_ids))} "
            f"current_findings={len(set(finding_ids(outcome.payload)))}"
        )
        print(f"resolved={[clip(i) for i in string_items(outcome.payload.get('resolved'))]}")
        if outcome.session_id != resume_id or not echoed or (prior_ids and not matched):
            # 按设计，这行会在已完成的运行上打印：退出码仍为 0，
            # 因此告警应挂到这个标记上，而不是挂在退出状态上。
            print(
                f"RESUME-LINK-BROKEN same_session={outcome.session_id == resume_id} "
                f"recalled_findings={len(matched)}/{len(set(prior_ids))}"
            )
    print(f"REVIEW-RUN-COMPLETE: {label}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
