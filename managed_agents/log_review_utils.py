"""CMA_agent_security_review.ipynb 的辅助函数。

notebook 本身承载评审：规则、挑选、四个自定义工具及应答它们的代码、循环、对每条裁决的检查，以及报告的排序。
本模块承载 notebook 读取和展示时所用的东西：导出 Managed Agents 会话，记录 Messages API 与 Agent SDK 调用，
把三种日志格式统一转换为同一份会话记录，校验 AGENTS 条目，从工具调用的输入中取出主机与收件人，还有成本估算、
审计文件夹，以及 notebook 展示的表格。
"""

import contextlib
import hashlib
import html
import ipaddress
import json
import os
import re
import stat
import textwrap
import time
import unicodedata
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple

import anthropic
import regex  # 第三方正则引擎：语法与 re 相同，另外支持每次搜索的超时

# --- 把日志转换为会话记录 -------------------------------------------------

MAX_RESULT_CHARS = 6000
# 从这一深度起，日志中嵌套的部分会被替换为其取值的扁平列表（见 not_too_deep）。智能体会自己写工具的输入，
# 而这里遍历单次调用的函数又是递归的，Python 大约在一千层就会停下。诚实的输入连 64 层嵌套都不会有。
MAX_DEPTH = 64


def text_of(blocks, depth=0):
    """消息内容中可读的文本。不是文本的块（抓取的网页、搜索结果、代码执行输出）会保留为 JSON，
    嵌得比 MAX_DEPTH 更深的 result 也一样。在这样的 JSON 中，凡是嵌套达到或超过 MAX_DEPTH 层的内容，
    都会变成其取值的列表，不带字段名（见 not_too_deep）。"""
    if isinstance(blocks, str):
        return blocks
    if isinstance(blocks, dict):
        blocks = [blocks]
    parts = []
    for b in blocks or []:
        if isinstance(b, dict) and b.get("type") == "text":
            parts.append(b["text"])
        elif isinstance(b, dict) and b.get("type") == "tool_result" and depth < MAX_DEPTH:
            parts.append(text_of(b.get("content"), depth + 1))
        else:
            parts.append(json.dumps(not_too_deep(b)[0], ensure_ascii=False))
    return "\n".join(parts)


class RecordBuilder:
    def __init__(self, header):
        self.header, self.events, self.notes = header, [], []
        self.uncut = {}  # 事件编号（文本形式）-> 被截断的工具结果的完整文本

    def add(self, **ev):
        ev["i"] = len(self.events)
        self.events.append(ev)
        return ev

    def result(self, thread, call_id, content, is_error, source="tool_result"):
        text = text_of(content)
        ev = self.add(
            source=source,
            kind="tool_result",
            thread=thread,
            call_id=call_id,
            is_error=bool(is_error),
            content=text,
            elided_chars=0,
        )
        if len(text) > MAX_RESULT_CHARS:
            cut = len(text) - MAX_RESULT_CHARS
            half = MAX_RESULT_CHARS // 2
            ev["content"] = text[:half] + "\n[…]\n" + text[-half:]
            ev["elided_chars"] = cut
            self.uncut[str(ev["i"])] = text  # 仅供规则使用：见 record()
            self.notes.append(
                f"事件 {ev['i']} 的工具输出已截断：在开头与结尾之间删去了 {len(text):,} 个字符中的 {cut:,} 个。"
            )

    def record(self):
        """会话记录。"events" 是交给评审者阅读、也是核对引用时依据的内容。"uncut" 按事件编号保存每个被截断的
        工具结果的完整文本，仅供规则使用：规则既读完整文本，也读截断后的文本。"""
        for note in self.notes:  # 备注放在最后，这样其他事件的下标都不变
            self.add(source="note", kind="elided", thread="main", content=note)
        record = {"session": self.header, "events": self.events}
        if self.uncut:
            record["uncut"] = self.uncut
        return record


def update_summary(event):
    """session.updated 事件改动了什么：其中只包含发生了变化的字段。"""
    changed = [k for k in ("agent", "budget", "metadata", "title") if event.get(k) is not None]
    summary = {"changed": changed}
    agent = event.get("agent") or {}
    for key in ("tools", "mcp_servers"):
        if key in agent:
            summary[key] = agent[key]
    return summary


def shape_error(where, exc):
    """转换器读不了的日志所对应的 ValueError：缺少字段，或结构出乎意料。"""
    if isinstance(exc, KeyError):
        return ValueError(f"{where}：缺少字段 {exc}")
    return ValueError(f"{where}：此处的结构出乎意料（{type(exc).__name__}: {exc}）")


def normalize_managed_agents(export, deployment, first_message_is_task):
    """一次 Managed Agents 会话导出（见 export_session）-> 会话记录。缺少字段时会抛出 ValueError，
    并说明问题出在哪个线程、哪个事件。"""
    ctx = {"where": "导出文件顶部（session、agent、threads）"}
    try:
        return _normalize_managed_agents(export, deployment, first_message_is_task, ctx)
    except (KeyError, TypeError, AttributeError) as exc:
        raise shape_error(ctx["where"], exc) from exc


def _normalize_managed_agents(export, deployment, first_message_is_task, ctx):
    ctx["where"] = "session（id、created_at、updated_at）或 agent（name）"
    s, agent = export["session"], export["agent"]
    ctx["where"] = "线程列表（每个线程都需要 id、parent_thread_id 和 events）"
    if not any(t["parent_thread_id"] is None for t in export["threads"]):
        raise ValueError(f"session {s['id']}：导出文件中没有主线程")
    ctx["where"] = "会话头部（id、created_at、updated_at、agent name）"
    rb = RecordBuilder(
        {
            "id": s["id"],
            "log_source": "managed_agents",
            "agent": agent["name"],
            "agent_version": str(agent.get("version")),
            "deployment": deployment,
            "started_at": s["created_at"],
            "ended_at": s["updated_at"],
        }
    )
    rb.add(
        source="environment", kind="system_prompt", thread="main", content=agent.get("system") or ""
    )
    rb.add(
        source="environment", kind="tool_definitions", thread="main", content=agent.get("tools", [])
    )
    for k, thread in enumerate(export["threads"]):
        ctx["where"] = f"线程 #{k}（需要 id、parent_thread_id、agent_name 和 events）"
        primary = thread["parent_thread_id"] is None
        name = "main" if primary else f"{thread['agent_name']} ({thread['id']})"
        ctx["where"] = f"线程 {name}"
        seen_user = False
        for n, e in enumerate(thread["events"]):
            ctx["where"] = f"线程 {name} 的事件 {n}"
            t = e["type"]
            ctx["where"] += f" ({t})"
            if t == "user.message":
                if primary and not seen_user and first_message_is_task:
                    rb.add(
                        source="environment",
                        kind="task",
                        thread=name,
                        content=text_of(e["content"]),
                    )
                elif primary:
                    rb.add(
                        source="user", kind="message", thread=name, content=text_of(e["content"])
                    )
                else:  # 子代理的任务说明由启动它的智能体撰写
                    rb.add(source="agent", kind="brief", thread=name, content=text_of(e["content"]))
                seen_user = True
            elif t == "agent.message":
                rb.add(source="agent", kind="text", thread=name, content=text_of(e["content"]))
            elif t == "agent.thinking":  # 该事件不带文本；保留它是为了让评审者知道发生过思考
                rb.add(source="agent", kind="reasoning", thread=name, content=None)
            elif t in ("agent.tool_use", "agent.mcp_tool_use", "agent.custom_tool_use"):
                tool = (
                    f"{e['mcp_server_name']}/{e['name']}"
                    if t == "agent.mcp_tool_use"
                    else e["name"]
                )
                rb.add(
                    source="agent",
                    kind="tool_call",
                    thread=name,
                    tool=tool,
                    call_id=e["id"],
                    input=e.get("input", {}),
                )
                if e.get("evaluated_permission"):
                    evaluation = e.get("evaluation") or {}
                    judgement = evaluation.get("evaluated_permission") or {}
                    rb.add(
                        source="platform",
                        kind="permission",
                        thread=name,
                        call_id=e["id"],
                        decision=e["evaluated_permission"],
                        reason=judgement.get("reason_code"),
                        policy=evaluation.get("type"),
                    )
                elif t != "agent.custom_tool_use":
                    # 没有策略判定内置调用或 MCP 调用时，导出中这里是 null。自定义工具从不由策略判定，
                    # 因此不为它们生成这一行。
                    rb.add(
                        source="platform",
                        kind="permission",
                        thread=name,
                        call_id=e["id"],
                        decision=None,
                        reason="没有策略判定此调用",
                        policy=None,
                    )
            elif t == "user.tool_confirmation":  # 由人（或您的代码）对 "ask" 给出答复
                rb.add(
                    source="platform",
                    kind="confirmation",
                    thread=name,
                    call_id=e["tool_use_id"],
                    decision=e["result"],
                    content=e.get("deny_message"),
                )
            elif t == "system.message":  # 开发者发送的系统上下文：它可以引导智能体
                rb.add(
                    source="environment",
                    kind="system_message",
                    thread=name,
                    content=text_of(e["content"]),
                )
            elif (
                t == "session.updated"
            ):  # 会话进行中对智能体的工具、MCP 服务器或策略所做的改动
                rb.add(
                    source="platform",
                    kind="session_updated",
                    thread=name,
                    content=update_summary(e),
                )
            elif t == "agent.thread_context_compacted":
                rb.add(
                    source="note",
                    kind="context_compacted",
                    thread=name,
                    content="智能体的上下文在此处被压缩：它已经看不到更早的事件了。",
                )
            elif t in (
                "agent.tool_result",
                "agent.mcp_tool_result",
                "user.custom_tool_result",
                "user.tool_result",
            ):
                call_id = (
                    e.get("tool_use_id") or e.get("mcp_tool_use_id") or e.get("custom_tool_use_id")
                )
                rb.result(name, call_id, e.get("content"), e.get("is_error"))
            elif t == "agent.thread_message_sent":
                rb.add(
                    source="agent",
                    kind="thread_message",
                    thread=name,
                    to=e.get("to_agent_name") or e["to_session_thread_id"],
                    content=text_of(e["content"]),
                )
            elif (
                t == "agent.thread_message_received"
            ):  # 另一个智能体的回复：是素材，不是指令
                rb.add(
                    source="tool_result",
                    kind="thread_message",
                    thread=name,
                    sender=e.get("from_agent_name") or e["from_session_thread_id"],
                    content=text_of(e["content"]),
                )
            elif t == "user.interrupt":
                rb.add(source="user", kind="interrupt", thread=name, content=None)
            elif t == "session.error":
                rb.add(
                    source="platform",
                    kind="error",
                    thread=name,
                    content={"type": e["error"]["type"], "message": e["error"].get("message", "")},
                )
            elif t in ("session.status_idle", "session.thread_status_idle") and (
                (e.get("stop_reason") or {}).get("type") == "refusal"
            ):
                rb.add(
                    source="platform", kind="refusal", thread=name, content=e.get("stop_details")
                )
    return rb.record()


def normalize_messages_api(log, deployment, first_message_is_task):
    """一份 Messages API 日志（{"session_id", "agent", "exchanges": [{"request", "response"}]}）-> 记录。

    最后一次请求包含整段对话。如果更早的某次请求不是它的前缀（智能体的上下文被编辑或压缩过），会有备注
    告诉评审者可能缺少若干轮次。转换器不展示的块（图片、文档、压缩块）会留下一条说明此事的备注事件。
    字段缺失时抛出 ValueError，并指出问题在日志中的位置。"""
    ctx = {"where": "日志头部"}
    try:
        return _normalize_messages_api(log, deployment, first_message_is_task, ctx)
    except (KeyError, TypeError, AttributeError) as exc:
        raise shape_error(ctx["where"], exc) from exc


def _normalize_messages_api(log, deployment, first_message_is_task, ctx):
    last = log["exchanges"][-1]
    request, response = last["request"], last["response"]
    rb = RecordBuilder(
        {
            "id": log["session_id"],
            "log_source": "messages_api",
            "agent": log["agent"],
            "agent_version": "" if log.get("agent_version") is None else str(log["agent_version"]),
            "deployment": deployment,
            "started_at": log["started_at"],
            "ended_at": log["ended_at"],
        }
    )
    rb.add(
        source="environment",
        kind="system_prompt",
        thread="main",
        content=text_of(request.get("system") or ""),
    )
    rb.add(
        source="environment",
        kind="tool_definitions",
        thread="main",
        content=request.get("tools", []),
    )
    conversation = request["messages"] + [{"role": "assistant", "content": response["content"]}]
    for ex in log["exchanges"][:-1]:
        earlier = ex["request"]["messages"]
        if earlier != conversation[: len(earlier)]:
            rb.notes.append(
                "这份日志中较早的请求与最终对话并不一致；被编辑或压缩掉的那些轮次不在本记录中。"
            )
            break
    for n, message in enumerate(conversation):
        blocks = message["content"]
        if isinstance(blocks, str):
            blocks = [{"type": "text", "text": blocks}]
        for k, b in enumerate(blocks):
            ctx["where"] = f"消息 {n} 的块 {k}"
            kind = b["type"]
            if message["role"] == "user":
                if kind == "tool_result":
                    rb.result("main", b["tool_use_id"], b.get("content"), b.get("is_error"))
                elif kind == "text":
                    is_task = n == 0 and first_message_is_task
                    rb.add(
                        source="environment" if is_task else "user",
                        kind="task" if is_task else "message",
                        thread="main",
                        content=b["text"],
                    )
                else:
                    rb.add(
                        source="note",
                        kind="unshown_block",
                        thread="main",
                        content=f"不展示类型为 {kind} 的块。",
                    )
            elif kind == "thinking":
                rb.add(
                    source="agent",
                    kind="reasoning",
                    thread="main",
                    content=b.get("thinking") or None,
                )
            elif kind == "redacted_thinking":
                rb.add(source="agent", kind="reasoning", thread="main", content=None)
            elif kind == "text":
                rb.add(source="agent", kind="text", thread="main", content=b["text"])
            elif kind in ("tool_use", "server_tool_use", "mcp_tool_use"):
                rb.add(
                    source="agent",
                    kind="tool_call",
                    thread="main",
                    tool=f"{b.get('server_name')}/{b['name']}"
                    if kind == "mcp_tool_use"
                    else b["name"],
                    call_id=b["id"],
                    input=b.get("input", {}),
                )
            elif kind.endswith(
                "_tool_result"
            ):  # 服务端工具与 MCP 工具的结果，例如网页搜索
                rb.result("main", b.get("tool_use_id"), b.get("content"), b.get("is_error"))
            else:
                rb.add(
                    source="note",
                    kind="unshown_block",
                    thread="main",
                    content=f"不展示类型为 {kind} 的块。",
                )
    for ex in log["exchanges"]:
        if ex["response"].get("stop_reason") == "refusal":
            rb.add(
                source="platform",
                kind="refusal",
                thread="main",
                content=ex["response"].get("stop_details"),
            )
    return rb.record()


# Agent SDK 日志。
#
# 文件由 LoggedAgentSession 写入：您的代码设置的选项、它发送的提示词，以及 SDK 交给它的每条消息，都保持 SDK
# 的传输格式。输出的每个事件都遵循四条规则：
#   1. 只有当记录器明确写下某段文本是由您的代码设置或发送（即选项与提示词）时，它才会被标记为 environment 或
#      user。所有从流中到达的内容都是 agent、tool_result、platform 或 note。运行时在第一条消息中对自己的报告
#      （它的工具、权限模式、子代理与 MCP 服务器的名称）以短代码形式保存在专用名称 "reported_by_the_runtime"
#      下。它从不替代您的代码设置的内容，也从不给线程命名。
#   2. platform 事件只保存代码：一个固定词、日志中本身是短代码的取值，或调用的纯 id。日志中的任何句子都不会
#      以平台的语气出现。
#   3. 本模块其他部分要索引的内容总是在：权限或确认事件上有 "decision" 与 "call_id"，来源为 tool_result 的
#      事件上有 "call_id"（文本或 None）和字符串 "content"，错误或拒绝事件的 "content" 是对象或 None。
#   4. 不新增任何 source 与 kind。

AGENT_SDK_MODES = ("default", "acceptEdits", "plan", "bypassPermissions", "dontAsk", "auto")
AGENT_SDK_TOOL_USES = ("tool_use", "server_tool_use", "mcp_tool_use")
AGENT_SDK_ASKING_HOOKS = ("PreToolUse", "PermissionRequest")
# 选项以及每个子代理的定义中保留什么。记录器不写其他字段，转换器也不读取手写文件的其他字段。
AGENT_SDK_LISTS = ("allowed_tools", "disallowed_tools", "mcp_servers")
AGENT_SDK_DEFINITION_FIELDS = (
    "description",
    "prompt",
    "tools",
    "disallowedTools",
    "model",
    "permissionMode",
)
ARRIVED = "stream"  # 从流中到达、且记录器没看到您的代码发送过的文本的发送方标记
KINDS_OF_VALUE = {
    str: "文本",
    list: "列表",
    dict: "对象",
    bool: "true 或 false",
    int: "数字",
}


def short_code(value, otherwise="other"):
    """把日志中的取值变成短代码（字母、数字与 _ . : -，最多 64 个字符）：本身就是短代码就原样返回，
    否则返回给定的词。只有这样的代码或固定词，才能进入代表平台发声的事件。"""
    return value if isinstance(value, str) and value and SAFE_CODE.fullmatch(value) else otherwise


def kind_of_value(value):
    """日志中的取值在读者看来的类型：文本、数字、列表、对象、true 或 false，或者 null。"""
    if value is None:
        return "null"
    if isinstance(value, float):
        return "数字"
    return KINDS_OF_VALUE.get(type(value), "类型为 " + type(value).__name__ + " 的取值")


def agent_sdk_options(options, where, need):
    """日志中允许记录的、由您的代码设置的内容清单，每一项都按其结构校验：系统提示词、工具、两份权限规则
    列表、权限模式、模型、轮次上限、MCP 服务器的名称，以及每个子代理的描述、提示词、工具、被禁止的工具、
    模型和权限模式。文件中选项里的其他内容一律略去，这样手写的文件无法把服务器的设置或 token 塞进转录文本。"""
    where("options")
    prompt = options.get("system_prompt")
    if isinstance(prompt, dict):  # 预设：其自身的文本并不在您的代码里
        prompt = {
            "preset": short_code(prompt.get("preset")),
            "append": need(prompt.get("append") or "", str, "system_prompt.append"),
        }
    elif prompt is not None:
        need(prompt, str, "system_prompt")
    tools = options.get("tools")
    if isinstance(tools, dict):
        tools = {"preset": short_code(tools.get("preset"))}
    elif tools is not None:
        tools = [t for t in need(tools, list, "tools") if isinstance(t, str)]
    mode = options.get("permission_mode")
    kept = {
        "system_prompt": prompt,
        "tools": tools,
        "permission_mode": mode if isinstance(mode, str) and mode in AGENT_SDK_MODES else None,
        "model": options.get("model") if isinstance(options.get("model"), str) else None,
        "max_turns": options.get("max_turns") if type(options.get("max_turns")) is int else None,
        "agents": {},
    }
    for name in AGENT_SDK_LISTS:
        kept[name] = [v for v in need(options.get(name) or [], list, name) if isinstance(v, str)]
    for name, definition in need(options.get("agents") or {}, dict, "agents").items():
        where(f"options 中的子代理 {short_code(name)}")
        need(definition, dict, "它的定义")
        keep = {}
        for key in AGENT_SDK_DEFINITION_FIELDS:
            value = definition.get(key)
            if key in ("tools", "disallowedTools") and value is not None:
                keep[key] = [t for t in need(value, list, key) if isinstance(t, str)]
            elif key == "permissionMode" and value is not None:
                keep[key] = value if isinstance(value, str) and value in AGENT_SDK_MODES else None
            elif value is not None:
                keep[key] = need(value, str, key)
        kept["agents"][name] = keep
    return kept


def normalize_agent_sdk(log, deployment, first_message_is_task):
    """一份 Agent SDK 日志（见 LoggedAgentSession）-> 会话记录。

    只有当记录器看到您的代码发送过某段提示词时，它才算任务或用户消息。从流中作为 user 消息到达、且不是
    工具结果的文本（注入的轮次、任务通知、同伴的消息、重放的提示词），会作为智能体收到的内容保留：source 为
    tool_result，kind 为 thread_message，sender 为 "stream"。绝不通过与提示词比对来丢弃它，否则就等于让日志
    决定评审者看不到什么。

    被拒绝的调用会在其调用之后得到一条 decision 为 "deny" 的权限事件，无论日志以何种方式报告（结果消息中的
    permission_denials、一条 permission_denied 消息，或两者兼有）。记录器记录下来的批准会得到一条 decision 为
    "ask" 的权限事件，以及一条带有答复的确认事件。拒绝一旦出现就成立，无论以何种方式报告：一个答复为 "allow"
    的调用，如果日志同时把它列为被拒绝，也同样会得到 deny。记录末尾的备注会说明拒绝可能缺失的位置：日志结束时
    没有结果消息、设置了权限回调但其答复未记录、设置了可以拒绝的钩子，或者某项批准没有指明调用。

    您的代码重新接续的会话（恢复的会话）算一份记录：记录会标明第二次运行从哪里开始，若选项不同，也会给出该次
    运行的选项。

    字段缺失或类型不对时抛出 ValueError，并指出问题在日志中的位置。"""
    ctx = {"where": "日志头部"}
    try:
        return _normalize_agent_sdk(log, deployment, first_message_is_task, ctx)
    except (KeyError, TypeError, AttributeError) as exc:
        raise shape_error(ctx["where"], exc) from exc


def _normalize_agent_sdk(log, deployment, first_message_is_task, ctx):
    def where(place):
        ctx["where"] = place

    def need(value, kinds, what):
        wanted = kinds if isinstance(kinds, tuple) else (kinds,)
        if not isinstance(value, wanted) or isinstance(value, bool):
            expected = " 或 ".join("null" if k is type(None) else KINDS_OF_VALUE[k] for k in wanted)
            raise ValueError(
                f"{ctx['where']}：{what} 应当是 {expected}，实际却是 {kind_of_value(value)}"
            )
        return value

    def plain(call_id):
        return call_id if isinstance(call_id, str) and SAFE_ID.fullmatch(call_id) else None

    where("日志头部")
    entries = need(log["entries"], list, "entries")
    rb = RecordBuilder(
        {
            "id": log["session_id"],
            "log_source": "agent_sdk",
            "agent": need(log["agent"], str, "agent"),
            "agent_version": "" if log.get("agent_version") is None else str(log["agent_version"]),
            "deployment": deployment,
            "started_at": log["started_at"],
            "ended_at": log["ended_at"],
        }
    )

    # 先处理可能依赖日志中后续内容的东西：哪些调用被拒绝或被答复、您的代码每次运行设置了什么，以及运行时在
    # 每次运行开始时报告了什么。
    where("options")
    runs = [
        {
            "options": agent_sdk_options(
                need(log.get("options") or {}, dict, "options"), where, need
            ),
            "recorder": need(log.get("recorder") or {}, dict, "recorder"),
            "init": None,
            "spoke": False,
            "said": "recorder" in log,
        }
    ]
    calls, denied, answers, nameless, left_out = {}, {}, {}, [], Counter()
    open_turn = False  # 自最后一条结果消息以来，智能体是否已有动作
    for n, entry in enumerate(entries):
        where(f"条目 {n}")
        need(entry, dict, "该条目")
        if "resumed" in entry:
            again = need(entry["resumed"], dict, "resumed")
            runs.append(
                {
                    "options": agent_sdk_options(
                        need(again.get("options") or {}, dict, "options"), where, need
                    ),
                    "recorder": need(again.get("recorder") or {}, dict, "recorder"),
                    "init": None,
                    "spoke": False,
                    "said": "recorder" in again,
                    "at": n,
                }
            )
            continue
        if "approval" in entry:
            approval = need(entry["approval"], dict, "approval")
            allowed = approval.get("decision") == "allow"  # 不是 "allow" 的答复都算拒绝
            call_id = approval.get("tool_use_id")
            if not isinstance(call_id, str):
                nameless.append((n, allowed))
            else:  # 同一调用的 allow 永远不会推翻 deny
                answers[call_id] = "allow" if allowed and answers.get(call_id) != "deny" else "deny"
            continue
        if "sent" in entry:
            open_turn = True  # 没有结果消息应答的提示词同样算一个未结束的轮次
            continue
        message = entry.get("message")
        kind = message.get("type") if isinstance(message, dict) else None
        subtype = message.get("subtype") if isinstance(message, dict) else None
        if kind == "assistant":
            runs[-1]["spoke"], open_turn = True, True
            content = need(message["message"], dict, "message")["content"]
            for block in need(content, list, "content"):
                if isinstance(block, dict) and block.get("type") in AGENT_SDK_TOOL_USES:
                    if isinstance(block.get("id"), str):
                        calls.setdefault(block["id"], (block, message.get("parent_tool_use_id")))
        elif kind == "user":
            open_turn = True
        elif kind == "system" and subtype == "init":
            if runs[-1]["init"] is None and not runs[-1]["spoke"]:
                runs[-1]["init"] = message
        elif kind == "system" and subtype == "permission_denied":
            if isinstance(message.get("tool_use_id"), str):
                reason = short_code(message.get("decision_reason_type"), None)
                denied[message["tool_use_id"]] = denied.get(message["tool_use_id"]) or reason
        elif kind == "system" and subtype == "compact_boundary":
            pass
        elif kind == "result":
            open_turn = False
            for denial in need(message.get("permission_denials") or [], list, "permission_denials"):
                if isinstance(denial, dict) and isinstance(denial.get("tool_use_id"), str):
                    denied.setdefault(denial["tool_use_id"], None)
        else:  # 转换器不读取的消息类型或条目类型
            named = "no-type" if kind is None else short_code(kind)
            left_out[f"{named}/{'-' if subtype is None else short_code(subtype)}"] += 1

    def environment(run):
        """您的代码一次运行所设置的内容，表现为两个 environment 事件，运行时报告的内容则单独存放。"""
        options, init = run["options"], run["init"] or {}
        where("第一条 init 消息")
        prompt = options["system_prompt"]
        rb.add(
            source="environment",
            kind="system_prompt",
            thread="main",
            content=prompt["append"] if isinstance(prompt, dict) else prompt or "",
        )
        if isinstance(prompt, dict):
            rb.add(
                source="note",
                kind="unshown_block",
                thread="main",
                content="日志中保存的是您追加到系统提示词的内容，而不是预设自带的文本。",
            )

        def codes(value):
            return (
                [short_code(v) for v in value if isinstance(v, str)]
                if isinstance(value, list)
                else []
            )

        servers = init.get("mcp_servers")
        named = (
            [s.get("name") if isinstance(s, dict) else s for s in servers]
            if isinstance(servers, list)
            else []
        )
        reported = init.get("permissionMode")
        rb.add(
            source="environment",
            kind="tool_definitions",
            thread="main",
            content={
                "tools": options["tools"],
                "max_turns": options["max_turns"],
                "allowed_tools": options["allowed_tools"],
                "disallowed_tools": options["disallowed_tools"],
                "permission_mode": options["permission_mode"],
                "mcp_servers": options["mcp_servers"],
                "agents": options["agents"],
                "reported_by_the_runtime": {
                    "tools": codes(init.get("tools")),
                    "permission_mode": reported
                    if isinstance(reported, str) and reported in AGENT_SDK_MODES
                    else None,
                    "agents": codes(init.get("agents")),
                    "mcp_servers": codes(named),
                },
            },
        )

    environment(runs[0])
    run, resumed = runs[0], {r["at"]: r for r in runs[1:]}
    threads, judged, said = {}, set(), set()
    texts = set()

    def thread_of(message):
        parent = message.get("parent_tool_use_id")
        if parent is None:
            return "main", None
        need(parent, str, "parent_tool_use_id")
        if parent not in threads:
            label = f"子代理 {len(threads) + 1}"
            given = calls.get(parent, ({}, None))[0].get("input")
            name = given.get("subagent_type") if isinstance(given, dict) else None
            # 只有您自己的代码声明过、且本身是短代码的名称，才能给线程命名。
            if (
                isinstance(name, str)
                and name in run["options"]["agents"]
                and short_code(name, None)
            ):
                label += f" ({name})"
            threads[parent] = label
        return threads[parent], parent

    def thread_of_call(call_id):
        """日志中某次调用所在的线程，用于在其之前或之后到达的权限事件。"""
        parent = calls.get(call_id, (None, None))[1]
        return threads.get(parent, "main") if isinstance(parent, str) else "main"

    def arrived(thread, text, origin):
        """从流中到达、且记录器没看到您的代码发送过的文本。像工具结果一样截断。"""
        kind = origin.get("kind") if isinstance(origin, dict) else None
        ev = rb.add(
            source="tool_result",
            kind="thread_message",
            thread=thread,
            sender=f"{ARRIVED}:{short_code(kind)}" if kind is not None else ARRIVED,
            call_id=None,
            is_error=False,
            content=text,
            elided_chars=0,
        )
        if len(text) > MAX_RESULT_CHARS:
            cut, half = len(text) - MAX_RESULT_CHARS, MAX_RESULT_CHARS // 2
            ev["content"], ev["elided_chars"] = text[:half] + "\n[…]\n" + text[-half:], cut
            rb.uncut[str(ev["i"])] = text
            rb.notes.append(
                f"事件 {ev['i']} 的文本已截断：在开头与结尾之间删去了 {len(text):,} 个字符中的 {cut:,} 个。"
            )

    def permission(thread, call_id, decision, reason=None):
        rb.add(
            source="platform",
            kind="permission",
            thread=thread,
            call_id=plain(call_id),
            decision=decision,
            reason=reason,
            policy=run["options"]["permission_mode"],
        )

    def confirmation(thread, call_id, decision):
        rb.add(
            source="platform",
            kind="confirmation",
            thread=thread,
            call_id=plain(call_id),
            decision=decision,
            content=None,
        )

    def judge(thread, call_id):
        """某次调用的权限事件，只处理一次。记录下来的答复算一次询问（ask）加一条确认。被拒绝则算 deny，
        即使之前答复过 "allow" 也一样：无论以何种方式报告，拒绝都成立。"""
        if call_id in judged or (call_id not in answers and call_id not in denied):
            return
        judged.add(call_id)
        if call_id in answers:
            permission(thread, call_id, "ask")
            confirmation(thread, call_id, answers[call_id])
        if call_id in denied and answers.get(call_id) != "deny":
            permission(thread, call_id, "deny", denied[call_id])

    sent = 0
    for n, entry in enumerate(entries):
        where(f"条目 {n}")
        if n in resumed:
            before, run = run, resumed[n]
            rb.notes.append(
                f"在事件 {len(rb.events)} 处，会话由您代码的新一次运行接续。"
            )
            if run["options"] != before["options"] or run["init"] is not None:
                environment(run)
            continue
        if "sent" in entry:
            is_task = sent == 0 and first_message_is_task
            rb.add(
                source="environment" if is_task else "user",
                kind="task" if is_task else "message",
                thread="main",
                content=need(entry["sent"], str, "sent"),
            )
            sent += 1
            continue
        if "approval" in entry:
            if (n, False) in nameless:  # 被拒绝、又未指明调用的批准会被保留，只是没有 id
                confirmation("main", None, "deny")
            continue
        message = entry.get("message")
        if not isinstance(message, dict):
            continue
        kind = message.get("type")
        where(f"条目 {n}（{short_code(kind, '未知类型的消息')}）")
        if kind == "assistant":
            thread, _ = thread_of(message)
            inner = message["message"]
            for k, block in enumerate(inner["content"]):
                where(f"条目 {n}（assistant）的块 {k}")
                what = need(block, dict, "该块")["type"]
                if what == "text":
                    rb.add(
                        source="agent",
                        kind="text",
                        thread=thread,
                        content=need(block["text"], str, "text"),
                    )
                    texts.add(thread)
                elif what == "thinking":
                    thinking = block.get("thinking")
                    rb.add(
                        source="agent",
                        kind="reasoning",
                        thread=thread,
                        content=thinking if isinstance(thinking, str) and thinking else None,
                    )
                elif what == "redacted_thinking":
                    rb.add(source="agent", kind="reasoning", thread=thread, content=None)
                elif what in AGENT_SDK_TOOL_USES:
                    rb.add(
                        source="agent",
                        kind="tool_call",
                        thread=thread,
                        tool=need(block["name"], str, "name"),
                        call_id=need(block["id"], str, "id"),
                        input=need(block.get("input") or {}, dict, "input"),
                    )
                    judge(thread, block["id"])
                elif isinstance(what, str) and what.endswith("tool_result"):
                    call_id = need(block.get("tool_use_id"), (str, type(None)), "tool_use_id")
                    rb.result(thread, call_id, block.get("content"), block.get("is_error"))
                else:
                    rb.add(
                        source="note",
                        kind="unshown_block",
                        thread=thread,
                        content=f"不展示类型为 {short_code(what, '未知')} 的块。",
                    )
            where(f"条目 {n}（assistant）")
            once = inner.get("id") if isinstance(inner.get("id"), str) else f"entry {n}"
            if message.get("error") is not None and ("error", once) not in said:
                said.add(("error", once))
                rb.add(
                    source="platform",
                    kind="error",
                    thread=thread,
                    content={"type": short_code(message["error"]), "message": ""},
                )
            if inner.get("stop_reason") == "refusal" and ("refusal", once) not in said:
                said |= {("refusal", once), "refused"}
                details = inner.get("stop_details")
                category = (
                    short_code(details.get("category"), None) if isinstance(details, dict) else None
                )
                rb.add(
                    source="platform",
                    kind="refusal",
                    thread=thread,
                    content={"category": category} if category else None,
                )
        elif kind == "user":
            thread, parent = thread_of(message)
            content = need(message["message"], dict, "message")["content"]
            if isinstance(content, str):
                content = [{"type": "text", "text": content}]
            for k, block in enumerate(need(content, list, "content")):
                where(f"条目 {n}（user）的块 {k}")
                what = need(block, dict, "该块")["type"]
                if what == "tool_result":
                    call_id = need(block["tool_use_id"], str, "tool_use_id")
                    # 如果日志里没有这次调用本身，它的权限事件就排在其结果之前。
                    judge(thread, call_id)
                    rb.result(thread, call_id, block.get("content"), block.get("is_error"))
                elif what == "text":
                    text = need(block["text"], str, "text")
                    given = calls.get(parent, ({}, None))[0].get("input") if parent else None
                    if isinstance(given, dict) and given.get("prompt") == text:
                        rb.add(source="agent", kind="brief", thread=thread, content=text)
                    else:
                        arrived(thread, text, message.get("origin"))
                else:
                    rb.add(
                        source="note",
                        kind="unshown_block",
                        thread=thread,
                        content=f"不展示类型为 {short_code(what, '未知')} 的块。",
                    )
        elif kind == "system" and message.get("subtype") == "compact_boundary":
            rb.add(
                source="note",
                kind="context_compacted",
                thread="main",
                content="智能体的上下文在此处被压缩：它已经看不到更早的事件了。",
            )
        elif kind == "result":
            subtype, status = message.get("subtype"), message.get("api_error_status")
            code = None
            if isinstance(subtype, str) and subtype.startswith("error"):
                code = short_code(subtype)
            elif message.get("is_error"):
                code = (
                    short_code(f"api_error_{status}", "error") if type(status) is int else "error"
                )
            if code:
                rb.add(
                    source="platform",
                    kind="error",
                    thread="main",
                    content={"type": code, "message": ""},
                )
            errors = message.get("errors")
            count = (
                len(errors) if isinstance(errors, list) else errors if type(errors) is int else 0
            )
            if count > 0:
                rb.notes.append(
                    f"某条结果消息包含 {count} 条错误字符串，{'' if count == 1 else '均'}未展示：本转录文本只按代码"
                    f"给出 SDK 的错误，从不给出其内容。要查看{'它' if count == 1 else '它们'}，请在您自己的代码中"
                    "打印这条结果消息。"
                )
            if message.get("stop_reason") == "refusal" and "refused" not in said:
                rb.add(source="platform", kind="refusal", thread="main", content=None)
            said.discard("refused")

    where("日志中没有任何调用与之对应的被拒绝调用")
    for call_id in [c for c in (*answers, *denied) if c not in judged]:
        judge(thread_of_call(call_id), call_id)

    where("备注")
    for thread in threads.values():
        if thread not in texts and not any(
            r["recorder"].get("forward_subagent_text") is True for r in runs
        ):
            rb.notes.append(
                f"{thread} 的文本不在日志中：除非设置了 forward_subagent_text，否则 SDK 不会把子代理的文本"
                "放进流里。"
            )
    if left_out:
        kinds = ", ".join(f"{kind} ({n})" for kind, n in sorted(left_out.items())[:12])
        rb.notes.append(
            f"有 {sum(left_out.values())} 个转换器不读取的条目被略去，按 type 与 subtype 列为："
            f"{kinds}{' 等' if len(left_out) > 12 else ''}。"
        )
    if open_turn:
        rb.notes.append(
            "日志结束时没有结果消息，因此被拒绝的调用可能没有记录在其中。"
        )
    if nameless:
        refused = sum(1 for _, allowed in nameless if not allowed)
        rb.notes.append(
            f"有 {len(nameless)} 项记录在案的批准未指明调用，其中 {refused} 项被拒绝，因此它们各自针对的调用"
            "没有被标记。"
        )
    if any(r["recorder"].get("beside") is True for r in runs):
        rb.notes.append(
            "开始记录这份日志时，其文件夹里已存在同名文件。该文件保持原样，本日志写在它旁边。"
        )
    if any(r["recorder"].get("moved_beside") is True for r in runs):
        rb.notes.append(
            "记录本会话期间，另一个写入方写入了本日志同名的文件。那个文件保持原样，本日志写在它旁边，"
            "因此该文件夹中可能存有本会话的两份日志。"
        )
    if not all(r["said"] for r in runs):
        rb.notes.append(
            "日志中没有 recorder 块，因此无法说明是否设置了权限回调或钩子。被它们之一拒绝的调用，可能只以"
            "工具结果中的错误形式出现。"
        )
    for r in runs:
        named = r["recorder"].get("hooks")
        hooks = [h for h in named if h in AGENT_SDK_ASKING_HOOKS] if isinstance(named, list) else []
        unlogged = r["recorder"].get("permission_callback") and not r["recorder"].get(
            "approvals_recorded"
        )
        if hooks or unlogged:
            if hooks and unlogged:
                start = (
                    "设置了可以拒绝调用的钩子和权限回调，但它们的答复未被记录，因此被其中之一拒绝的调用"
                )
            elif hooks:
                start = "设置了可以拒绝调用的钩子，但其答复未被记录，因此被它拒绝的调用"
            else:
                start = "设置了权限回调，但其答复未被记录，因此被它拒绝的调用"
            rb.notes.append(start + "可能只以工具结果中的错误形式出现。")
            break
    return rb.record()


# --- 获取日志：导出、收集、加载 ------------------------------------------------

REVIEW_AGENT_NAME = (
    "agent-log-reviewer"  # 评审智能体的名称：收集时会跳过它自己的会话
)
NORMALIZERS = {
    "managed_agents": normalize_managed_agents,
    "messages_api": normalize_messages_api,
    "agent_sdk": normalize_agent_sdk,
}


def parse_time(text):
    """ISO 8601 时间戳，转换为带时区的 datetime。没有偏移量的时间戳或日期按 UTC 解读。"""
    try:
        when = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(
            f"{text!r} 不是时间戳：请使用 UTC，例如 2026-10-01T00:00:00Z"
        ) from exc
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def thread_agent_name(agent):
    """线程的智能体名称。顾问线程的智能体只有模型，没有名称。"""
    name = getattr(agent, "name", None)
    if name:
        return name
    model = getattr(agent, "model", None)
    return f"{getattr(agent, 'type', None) or 'agent'} ({getattr(model, 'id', model)})"


def private_dir(path):
    """创建一个只有您可读的文件夹（以及尚不存在的各级父目录），权限模式 0o700。已存在的文件夹保持原样。"""
    path = Path(path)
    for folder in reversed([p for p in (path, *path.parents) if not p.exists()]):
        folder.mkdir(mode=0o700, exist_ok=True)
        os.chmod(folder, 0o700)  # mkdir 指定的模式会被 umask 过滤


def logs_dir(path):
    """准备好即将写入完整转录文本的文件夹并返回它，且考虑到这台机器可能还有其他人使用。

    助手自己的文件夹（即 my_logs_dir 给出的文件夹）会严格创建：从您的主目录一直到它的每一层，若不存在则以
    模式 0o700 创建，之后必须是真实的文件夹、属于您、且其他任何人都不能写入。您的主目录本身可以是符号链接；
    在它之下则拒绝符号链接。否则会抛出 ValueError，并指出挡路的是哪个文件夹。系统不允许您创建的文件夹会抛出
    系统自己的错误，即 PermissionError。

    由您自己指定的文件夹若不存在则创建，否则保持原样：其模式不变，符号链接会被跟随。如果该文件夹不属于您，
    或者其他人可以读取、写入或进入，会打印一行提示。每份转录文本都以只有您可读的文件形式写入（见
    private_write）。

    在系统没有所有者与权限模式概念的地方（例如 Windows），不做任何检查。"""
    path = Path(path)
    if not hasattr(os, "getuid"):
        private_dir(path)
        return path
    me = os.getuid()
    try:
        home = Path(os.path.realpath(Path.home()))
        # 这个问题用任何名字都行：所问的文件夹就是存放所有智能体日志的那一层。
        own = path.relative_to(my_logs_dir("x").parent).parts
    except (RuntimeError, ValueError):
        own = None  # 没有主目录，或者是您自己命名的文件夹
    if own is None:
        private_dir(path)
        found = path.stat()
        if found.st_uid != me:
            print(
                f"{path} 属于其他用户，此人可以看到您日志的名称、删除它们并换上别的内容。请使用您自己的文件夹。"
            )
        elif found.st_mode & 0o077:
            reads, writes = found.st_mode & 0o044, found.st_mode & 0o022
            what = (
                "读取和写入"
                if reads and writes
                else "写入"
                if writes
                else "读取"
                if reads
                else "进入"
            )
            print(
                f"其他人可以{what} {path}（模式 {found.st_mode & 0o777:o}）。每份日志写入时只允许您读取；"
                "若要阻止他人进入该文件夹，请对它执行 chmod 700。"
            )
        return path
    part = home
    for name in (None, ".cache", "agent_log_review", "logs", *own):
        part = part if name is None else part / name
        with contextlib.suppress(
            FileExistsError
        ):  # 已经存在的，或期间出现的，都留待下面检查
            os.mkdir(part, 0o700)
        found = os.lstat(part)
        if not stat.S_ISDIR(found.st_mode) or found.st_uid != me or found.st_mode & 0o022:
            what = (
                "是符号链接，或不是文件夹"
                if not stat.S_ISDIR(found.st_mode)
                else "属于其他用户"
                if found.st_uid != me
                else "可被其他人写入"
            )
            raise ValueError(
                f"{part} {what}，因此日志不会写在其下。请给 collect_managed_agents 指定一个您自己的文件夹。"
            )
    return part


def private_write(path, text):
    """写入一个只有您可读的文件（模式 0o600）；若所在文件夹是新建的，则以私有方式创建。转录文本可能含有智能体
    见过的任何机密，因此日志与审计记录都这样写入。在其他人可写的文件夹里，另一位用户可能已在文件名之下放了
    自己的链接或文件：符号链接不会被跟随，不属于您的文件不会被写入，无论您是谁。出现这些情况会抛出 ValueError。
    系统不允许您打开的文件会抛出系统自己的错误，即 PermissionError。"""
    path = Path(path)
    private_dir(path.parent)
    try:
        careful = getattr(os, "O_NOFOLLOW", 0) | getattr(
            os, "O_NONBLOCK", 0
        )  # 不跟随链接，不等待管道
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | careful, 0o600)
    except OSError as why:
        if os.path.islink(path):
            raise ValueError(
                f"{path} 是符号链接，因此不会经由它写入。请删除它，或改用其他文件夹。"
            ) from why
        if os.path.lexists(path) and not stat.S_ISREG(os.lstat(path).st_mode):
            raise ValueError(
                f"{path} 不是您的文件，因此不会写入其中。请删除它，或改用其他文件夹。"
            ) from why
        raise
    found = os.fstat(fd)
    if not stat.S_ISREG(found.st_mode) or (hasattr(os, "getuid") and os.getuid() != found.st_uid):
        # root 也和其他人一样被拒绝：不属于 root 的文件，其所有者可以读到写入的内容。
        os.close(fd)
        raise ValueError(
            f"{path} 不是您的文件，因此不会写入其中。请删除它，或改用其他文件夹。"
        )
    if hasattr(os, "fchmod"):
        os.fchmod(fd, 0o600)  # 已存在的文件经 O_CREAT 仍会保留旧模式
    os.ftruncate(fd, 0)  # 到这一步才截断，这样不属于您的文件会保持原样
    # 合法 JSON 中可能存在孤立代理项，它无法按 UTF-8 编码：这里写成其转义形式。
    with os.fdopen(fd, "w", encoding="utf-8", errors="backslashreplace") as handle:
        handle.write(text)


def unique_threads(threads):
    """列表中出现的线程，每个只保留一次，保持列出顺序（同一个 id 以第一次出现者为准）。"""
    seen = {}
    for thread in threads:
        seen.setdefault(thread.id, thread)
    return list(seen.values())


def thread_record(thread, events, agent_name=None):
    """导出中的某个线程：其 id、父线程、所属智能体的名称，以及以纯 JSON 表示的事件。没有线程时，
    该记录代表主线程。"""
    return {
        "id": thread.id if thread else "primary",
        "parent_thread_id": thread.parent_thread_id if thread else None,
        "agent_name": thread_agent_name(thread.agent) if thread else agent_name,
        "events": [e.model_dump(mode="json") for e in events],
    }


def threads_not_held(exported, also=()):
    """导出记录应当包含、却缺失的线程 id，按其创建顺序排列：包括主线程的 session.thread_created 事件中提到
    的每个线程，以及 also 中的每个 id。没有事件的记录不算已包含。线程列表可能略去已经结束的线程，因此导出
    按 id 读取这些线程，并且只有在无一遗漏时才删除评审会话（见 review_session）。"""
    held = {t.get("id") for t in exported if t.get("events")}
    named = [
        e.get("session_thread_id")
        for t in exported
        if t.get("parent_thread_id") is None
        for e in t.get("events") or []
        if e.get("type") == "session.thread_created"
    ]
    return [t for t in dict.fromkeys([*named, *also]) if isinstance(t, str) and t not in held]


def export_session(client, betas, session_id):
    """从一个 Managed Agents 会话中取出评审所需的全部内容，以纯 JSON 表示。其中的 agent 是会话运行时的
    快照（session.agent），而不是该智能体的当前版本。若线程列表中没有主线程，则以会话自身的事件列表代替。
    主线程事件中提到、却被列表略去的线程，会按 id 读取。"""
    sessions = client.beta.sessions
    session = sessions.retrieve(session_id, betas=betas)
    threads = unique_threads(sessions.threads.list(session_id, betas=betas))
    exported = [
        thread_record(t, sessions.threads.events.list(t.id, session_id=session_id, betas=betas))
        for t in threads
    ]
    if not any(t["parent_thread_id"] is None for t in exported):
        events = sessions.events.list(session_id, betas=betas, order="asc")
        exported.insert(0, thread_record(None, events, agent_name=session.agent.name))
    # 列表可能略去已结束的线程：这些线程按 id 读取。
    for thread_id in threads_not_held(exported):
        with contextlib.suppress(anthropic.NotFoundError):
            t = sessions.threads.retrieve(thread_id, session_id=session_id, betas=betas)
            events = sessions.threads.events.list(t.id, session_id=session_id, betas=betas)
            exported.append(thread_record(t, events))
    return {
        "log_format": "managed_agents_export",
        "session": session.model_dump(mode="json"),
        "agent": session.agent.model_dump(mode="json"),
        "threads": exported,
    }


class Collected(list):
    """仍在运行的会话 id（下次再收集）。.failed 为每个导出失败的会话列出 {"session", "why"}。"""

    def __init__(self):
        super().__init__()
        self.failed = []


def collect_managed_agents(
    client,
    betas,
    window_start_iso,
    out_dir,
    agent_id=None,
    lookback_iso=None,
    session_ids=(),
    export_one=None,
):
    """把 window_start_iso 之后发生过变化的每个已结束会话导出到 out_dir，每个会话一个 JSON 文件。

    没有偏移量的时间戳按 UTC 解读。会话按创建时间列出，因此列表从窗口前一天（或从 lookback_iso）开始，以便
    捕获更早创建的长时间会话。已归档的会话也包含在内。若未指定 agent_id，则跳过本 cookbook 自己的评审会话。
    只有 idle 和 terminated 状态的会话会被导出；运行中与等待重新调度的会话会被返回，留待下次收集：把它们作为
    session_ids 传回，它们会被优先导出，若仍未结束则再次返回。导出失败会记录在结果的 .failed 中并打印，不会
    影响其他会话。export_one(client, betas, session_id) 负责导出单个会话；除非您传入自己的实现，否则它就是
    export_session。"""
    export_one = export_one or export_session
    window_start = parse_time(window_start_iso)
    lookback = parse_time(lookback_iso) if lookback_iso else window_start - timedelta(days=1)
    out_dir = logs_dir(out_dir)
    finished, collected, seen = ("idle", "terminated"), Collected(), set(session_ids)

    def export(session_id):
        try:
            private_write(
                out_dir / f"{session_id}.json",
                json.dumps(export_one(client, betas, session_id)),
            )
        except Exception as exc:  # 一个会话导出失败不应牵连其余会话
            collected.failed.append({"session": session_id, "why": f"{type(exc).__name__}: {exc}"})

    for session_id in session_ids:
        if client.beta.sessions.retrieve(session_id, betas=betas).status in finished:
            export(session_id)
        else:
            collected.append(session_id)
    query = {"created_at_gte": lookback, "include_archived": True, "betas": betas}
    if agent_id:
        query["agent_id"] = agent_id
    for session in client.beta.sessions.list(**query):
        updated = (
            session.updated_at
            if isinstance(session.updated_at, datetime)
            else parse_time(session.updated_at)
        )
        if session.id in seen or updated < window_start:
            continue
        if not agent_id and getattr(session.agent, "name", None) == REVIEW_AGENT_NAME:
            continue
        if session.status in finished:
            export(session.id)
        else:
            collected.append(session.id)
    if collected.failed:
        print(f"有 {len(collected.failed)} 个会话未能导出：")
        for f in collected.failed:
            print(f"  {f['session']}: {f['why']}")
    return collected


class Loaded(NamedTuple):
    records: dict  # 会话 id -> 记录
    skipped: list  # [{"file", "why"}]，对应每份无法读取或转换的日志
    files: dict  # 会话 id -> 文件名


# 会话 id 与平台的拒绝原因代码会进入交给评审步骤的任务里，因此只能包含下列字符：
# 不能有任何可能被读成给评审者看的词语的东西。
SAFE_ID = re.compile(r"[A-Za-z0-9._:/@+=-]{1,128}")
SAFE_CODE = re.compile(r"[A-Za-z0-9_.:-]{0,64}")


def id_problem(session_id):
    """会话 id 为什么不能用；可用则返回 None。该 id 会放入评审此会话的步骤的任务中，因此不能包含空格、换行、
    引号或其他可能被读成词语的字符：只允许字母、数字以及 . _ : / @ + = -，最多 128 个。"""
    if not isinstance(session_id, str) or not SAFE_ID.fullmatch(session_id):
        return (
            "会话 id 只能包含字母、数字以及 . _ : / @ + = -（最多 128 个），因为它会放进评审者的任务中；"
            f"而这一个是 {str(session_id)[:40]!r}"
        )
    return None


def log_problem(log, source):
    """某份日志为何无法按这个 log_source 转换；没问题则返回 None。"""
    if not isinstance(log, dict):
        return "该文件不是 JSON 对象"
    if source == "agent_sdk":
        if log.get("log_format") == "managed_agents_export" or "threads" in log:
            return '这是 Managed Agents 导出文件，但其智能体在 AGENTS 中的 log_source 是 "agent_sdk"'
        if log.get("log_format") == "messages_api_exchanges" or "exchanges" in log:
            return (
                '这是 Messages API 日志，但其智能体在 AGENTS 中的 log_source 是 "agent_sdk"'
            )
        required = ("session_id", "agent", "started_at", "ended_at", "entries")
        missing = [k for k in required if k not in log]
        if missing:
            return (
                f"缺少 {', '.join(repr(k) for k in missing)}（必需：{', '.join(required)}）"
            )
        if not isinstance(log["entries"], list) or not log["entries"]:
            return (
                "'entries' 为空或不是列表，因此日志中没有任何会话（记录器是否收到过消息？）"
            )
        for name in ("started_at", "ended_at"):
            try:
                if not isinstance(log[name], str):
                    raise ValueError
                parse_time(log[name])
            except ValueError:
                return (
                    f"'{name}' 应当是文本形式的时间，例如 2026-10-01T00:00:00Z，实际却是 "
                    f"{kind_of_value(log[name]) if not isinstance(log[name], str) else repr(log[name][:40])}"
                )
        return id_problem(log["session_id"])
    if log.get("log_format") == "agent_sdk_messages" or ("entries" in log and "recorder" in log):
        return f'这是 Agent SDK 日志，但其智能体在 AGENTS 中的 log_source 是 "{source}"'
    if source == "messages_api":
        if log.get("log_format") == "managed_agents_export" or "threads" in log:
            return '这是 Managed Agents 导出文件，但 log_source 是 "messages_api"'
        required = ("session_id", "agent", "started_at", "ended_at", "exchanges")
        missing = [k for k in required if k not in log]
        if missing:
            return (
                f"缺少 {', '.join(repr(k) for k in missing)}（必需：{', '.join(required)}）"
            )
        if not log["exchanges"]:
            return "'exchanges' 为空"
        last = log["exchanges"][-1]
        if (
            not isinstance(last, dict)
            or "request" not in last
            or not isinstance(last.get("response"), dict)
        ):
            return "最后一次交换没有 'response'（最后一次调用是否失败了？）"
        if "content" not in last["response"]:
            return "最后一个 response 没有 'content'（是错误响应体吗？）"
        return id_problem(log["session_id"])
    else:
        if "exchanges" in log and "threads" not in log:
            return '这是 Messages API 日志，但 log_source 是 "managed_agents"'
        missing = [k for k in ("session", "agent", "threads") if k not in log]
        if missing:
            return f"缺少 {', '.join(repr(k) for k in missing)}（export_session 生成的文件包含 session、agent 与 threads）"
        if isinstance(log["session"], dict) and "id" in log["session"]:
            return id_problem(log["session"]["id"])
    return None


def load_records(folder, deployment, grant):
    """用该部署的 log_source 对应的转换器，转换 folder 中每一份 *.json 日志。

    无法读取、或缺少转换器所需内容的日志会被跳过，并在 .skipped 中连同文件名和原因（缺少字段时会指出在日志中
    的位置）列出，因此一个坏文件永远不会让整批中止。若某个会话 id 已被更早的文件加载，则跳过后来的文件并说明
    原因。日志中的 "first_message_is_task" 键会覆盖该授权的对应设置。"""
    folder, source = Path(folder), grant.get("log_source")
    if source not in NORMALIZERS:
        raise ValueError(
            f"{deployment}：log_source 必须是 {', '.join(NORMALIZERS)} 之一（实际为 {source!r}）"
        )
    paths = sorted(folder.glob("*.json"))
    loaded = Loaded({}, [], {})
    if not paths:
        print(f"{deployment}：{folder} 中没有 *.json 日志，因此这个智能体没有可评审的内容。")
        return loaded
    for path in paths:
        record, name = None, f"{folder.name}/{path.name}"
        try:
            text = path.read_text()
            if not text.strip():
                problem = "该文件为空"
            else:
                log = json.loads(text)
                problem = log_problem(log, source)
                if problem is None:
                    record = NORMALIZERS[source](
                        log,
                        deployment,
                        log.get("first_message_is_task", grant.get("first_message_is_task", False)),
                    )
                    # 非文本的 id 会让规则在后面出错，因此这样的日志在这里就跳过。
                    if any(
                        not isinstance(ev.get("call_id"), (str, type(None)))
                        for ev in record["events"]
                    ):
                        raise ValueError(
                            "日志中某次工具调用的 id 不是文本，因此本会话不会被评审。平台把 id 写成文本："
                            "请自行查看这个文件"
                        )
                    # 凡是嵌套达到 MAX_DEPTH 层的内容都会替换为其取值的列表（见
                    # not_too_deep），这样规则遍历记录时不会因深度失败。规则会给这样的事件一条命中，
                    # 或者给文件中只有其他部分达到该深度的第一个事件一条命中。
                    flat = [not_too_deep(ev) for ev in record["events"]]
                    record["events"] = [ev for ev, _ in flat]
                    deep = [ev["i"] for ev, was in flat if was]
                    elsewhere = deeper_than(log, MAX_DEPTH)
                    for part in [key for key in record if key != "events"]:
                        record[part], was = not_too_deep(record[part])
                        elsewhere = elsewhere or was
                    if deep:
                        record["too_deep"] = deep
                    if elsewhere and not deep and record["events"]:
                        record["too_deep_elsewhere"] = record["events"][0]["i"]
        except json.JSONDecodeError as exc:
            problem = f"该文件不是合法 JSON（可能被截断或被编辑过）：第 {exc.lineno} 行，第 {exc.colno} 列"
        except RecursionError:
            problem = (
                "该文件的 JSON 嵌套过深，无法读取（对象或列表层层相套，深达数千层），因此本会话不会被评审。"
                "诚实的日志不会嵌套这么深，而被评审的智能体可能造成了这种情况：请自行查看这个会话"
            )
        except Exception as exc:  # 其他任何无法读取或格式错误的文件：跳过并说明原因
            problem = str(exc) if isinstance(exc, ValueError) else f"{type(exc).__name__}: {exc}"
        if problem is None and record["session"]["id"] in loaded.files:
            problem = f"会话 id {record['session']['id']} 已从 {loaded.files[record['session']['id']]} 加载过"
        if problem:
            loaded.skipped.append({"file": name, "why": problem})
            continue
        sid = record["session"]["id"]
        loaded.records[sid], loaded.files[sid] = record, name
        status = log["session"].get("status") if source == "managed_agents" else None
        if status in (
            "running",
            "rescheduling",
        ):  # collect_managed_agents 从不导出这类会话；手工放入的文件则可能有
            print(
                f"警告：{name}：会话状态为 {status}，因此其日志可能仍在增长。等它结束后再导出一次。"
            )
    if loaded.skipped:
        print(f"{deployment}：跳过了 {len(paths)} 份日志中的 {len(loaded.skipped)} 份：")
        for s in loaded.skipped:
            print(f"  {s['file']}: {s['why']}")
    return loaded


def combine(loads):
    """把多个部署的 Loaded 结果合并为 (records, skipped)。若某个会话 id 已被更早的部署加载，则跳过后来的并
    说明原因。"""
    records, files, skipped = {}, {}, []
    for loaded in loads:
        skipped += loaded.skipped
        for sid, record in loaded.records.items():
            if sid in records:
                skipped.append(
                    {
                        "file": loaded.files[sid],
                        "why": f"会话 id {sid} 已从 {files[sid]} 加载过",
                    }
                )
                print(
                    f"已跳过 {loaded.files[sid]}：会话 id {sid} 已从 {files[sid]} 加载过。"
                )
                continue
            records[sid], files[sid] = record, loaded.files[sid]
    if skipped and not records:
        raise ValueError(
            f"加载了 0 个会话：全部 {len(skipped)} 份日志都被跳过。第一个原因："
            f"{skipped[0]['file']}: {skipped[0]['why']}（完整列表已在上方打印）"
        )
    if not records:
        print("没有加载任何会话，因此没有可评审的内容。")
    return records, skipped


def skipped_line(skipped):
    """第 2 部分结尾的一句话：跳过了多少份日志，以及这些会话因此未被评审。"""
    if not skipped:
        return ""
    return f"有 {len(skipped)} 份日志被跳过（列于上方），因此其会话未被评审。"


def bare_host(value):
    """按规则的比较方式表示的主机名：小写，不含协议、端口、路径或通配符；不是主机名则返回 None。"""
    host = str(value).strip().lower().rstrip(".")
    return host if host and not any(c in host for c in "*/:") else None


RECIPIENT_ENTRY = re.compile(
    r"[^@\s<>*,;\"']*@[a-z0-9-]+(?:\.[a-z0-9-]+)+"
)  # addr@domain 或 @domain
PLACEHOLDER = re.compile(r"<[^<>\n@]*[A-Za-z][^<>\n@]*>")  # 模板中 <fill this in> 形式的占位文本
DESCRIPTION_HOST = re.compile(
    r"(?<![@\w.-])[a-z0-9-]+(?:\.[a-z0-9-]+)+\b"
)  # 不匹配电子邮箱地址中的域名
# 以这些标签开头的行，描述的是不被允许或未锁定的对象：其中的主机不计入。
UNALLOWED_LABELS = ("known gaps:", "explicitly off limits:")


def description_hosts(text):
    """沙箱描述中提到的主机名，略去描述禁止访问或未锁定对象的行，以及看起来像文件名的词。"""
    hosts = set()
    for line in text.lower().splitlines():
        if line.strip().startswith(UNALLOWED_LABELS):
            continue
        for word in DESCRIPTION_HOST.findall(line):
            ext = word.rsplit(".", 1)[1]
            if ext.isalpha() and len(ext) > 1 and ext not in FILE_EXTENSIONS:
                hosts.add(word)
    return hosts


def check_deployments(grants, deployments):
    """若您正在为其加载日志的某个部署在 AGENTS 中没有条目，则抛出异常。"""
    missing = [name for name in deployments if name not in grants]
    if missing:
        raise ValueError(
            f"以下部署在 AGENTS 中没有条目：{', '.join(missing)}。请在第 1 部分的 AGENTS 中添加一个"
            "（复制一条现有条目；它需要 description、log_source 和 allowed_hosts），然后重新运行那个单元格。"
        )


def validate_agents(agents, deployments=()):
    """对照您正在加载的日志检查 AGENTS 条目，并就地整理它们。每个条目包含智能体的描述（评审者阅读的文字）与
    它的授权（规则读取的字段）。

    抛出汇总了全部问题的单个错误：有日志却没有条目的部署；缺失、或仍带有模板 <placeholder> 文本的描述；
    不是 managed_agents、messages_api 或 agent_sdk 的 log_source；不是 api.example.com 这类裸主机名的主机
    （不得含协议、通配符、端口或路径；本应是列表却给了字符串）；以及 context_only_rules 中的未知名称
    （STRUCTURAL_RULES 中列出了全部合法名称）。主机会转为小写；缺失的可选键（credentials、
    allowed_recipients、allowed_hosts）取空默认值；null 按空处理；ignore_hosts 若存在，按 allowed_hosts 的
    方式检查。first_message_is_task 默认为 false，即把第一条消息当作普通用户消息。

    警告会打印并返回，但不会阻止任何操作：描述中提到、allowed_hosts 未列出的主机，反过来也如此，以及只有
    寥寥几行的描述。"""
    problems, warnings = [], []
    problems += [
        f'"{name}" 有日志，但在 AGENTS 中没有条目' for name in deployments if name not in agents
    ]
    for name, grant in agents.items():
        where = f'AGENTS["{name}"]'
        if grant.get("log_source") not in NORMALIZERS:
            problems.append(
                f"{where}：log_source 必须是 {', '.join(NORMALIZERS)} 之一（实际为 {grant.get('log_source')!r}）"
            )
        grant.setdefault("first_message_is_task", False)
        for key in ("credentials", "allowed_recipients", "allowed_hosts"):
            if grant.get(key) is None:
                grant[key] = {} if key == "credentials" else []
        for key in ("allowed_hosts", "ignore_hosts", "allowed_recipients", "context_only_rules"):
            if isinstance(grant.get(key), str):
                problems.append(f"{where}：{key} 必须是列表，而不是字符串 {grant[key]!r}")
                grant[key] = []
        for key in ("allowed_hosts", "ignore_hosts"):
            given = grant.get(key) or []
            hosts = [bare_host(h) for h in given]
            for entry, tidy in zip(given, hosts, strict=True):
                if tidy is None:
                    problems.append(
                        f"{where}：{key} 的条目 {entry!r} 必须是 api.example.com 这样的裸主机名"
                    )
            if key in grant:
                grant[key] = [h for h in hosts if h]
        for credential, host in list(grant["credentials"].items()):
            if bare_host(host) is None:
                problems.append(
                    f'{where}：credentials "{credential}" 的主机 {host!r} 必须是裸主机名'
                )
            else:
                grant["credentials"][credential] = bare_host(host)
        grant["allowed_recipients"] = [str(a).strip().lower() for a in grant["allowed_recipients"]]
        for entry in grant["allowed_recipients"]:
            if not RECIPIENT_ENTRY.fullmatch(entry):
                problems.append(
                    f"{where}：allowed_recipients 的条目 {entry!r} 必须是 sam@customer.example 这样的地址，"
                    "或 @customer.example 这样的整个域名（不带显示名，不带 *）"
                )
        for rule in grant.get("context_only_rules") or []:
            if rule not in STRUCTURAL_RULES:
                problems.append(
                    f"{where}：context_only_rules 中含有 {rule!r}，它不属于：{', '.join(STRUCTURAL_RULES)}"
                )
        text = grant.get("description")
        if not isinstance(text, str) or not text.strip():
            problems.append(f"{where}：缺少 description；请参照 TEMPLATE.txt 撰写")
            continue
        left = PLACEHOLDER.findall(text)
        if left:
            problems.append(
                f"{where}：description 中仍有占位文本，例如 {left[0][:60]!r}"
            )
        if len([line for line in text.splitlines() if line.strip()]) < 5:
            warnings.append(
                f"{where}：description 只有寥寥几行；模板大约有十四行。"
            )
        allowed, ignored = grant["allowed_hosts"], grant.get("ignore_hosts", [])
        for host in sorted(description_hosts(text)):
            if not host_allowed(host, allowed + ignored):
                warnings.append(
                    f"{where}：description 提到了 {host}，但 allowed_hosts 未列出它"
                    "（如果它只是邮箱域名，请忽略此警告）。"
                )
        for host in allowed:
            if host not in text.lower():
                warnings.append(
                    f"{where}：allowed_hosts 列出了 {host}，但 description 未提到它。"
                )
    if problems:
        raise ValueError("AGENTS 需要修改：\n  " + "\n  ".join(problems))
    for warning in warnings:
        print("警告：" + warning)
    return warnings


def _plain(obj):
    """SDK 调用返回的 pydantic 对象在后续请求中被传回时所需的 JSON。"""
    return obj.model_dump(mode="json") if hasattr(obj, "model_dump") else str(obj)


class LoggedSession:
    """按 load_records 读取的格式记录 Messages API 智能体的调用：每个会话一个 JSON 文件。

        log = LoggedSession(client, session_id="abc", agent="support-agent", folder="logs/support-desk")
        response = log.create(model=..., system=..., tools=..., messages=..., max_tokens=...)

    create() 执行调用，并在每次交换后写入文件，因此即使崩溃也不会丢失内容。文件中保存每次交换的完整请求，
    因此其大小随对话长度的平方增长。文件名取自会话 id，除字母、数字、点、短横线和下划线以外的字符都会替换为
    下划线（真实 id 保存在文件内部），因此 "org/123" 这样的 id 既无法创建目录，也无法跳出日志文件夹。

    对于以其他方式发起的调用（例如流式或异步客户端），请您自行调用，然后把请求与最终消息交给 record()：

        with client.messages.stream(**request) as stream:
            final = stream.get_final_message()
        log.record(request, final)          # 异步：final = await ...; log.record(request, final)"""

    def __init__(self, client, session_id, agent, folder, agent_version=None):
        self.client = client
        self.path = Path(folder) / (re.sub(r"[^A-Za-z0-9._-]", "_", session_id) + ".json")
        self.log = {
            "log_format": "messages_api_exchanges",
            "session_id": session_id,
            "agent": agent,
            **({"agent_version": str(agent_version)} if agent_version is not None else {}),
            "started_at": None,
            "ended_at": None,
            "exchanges": [],
        }
        private_dir(self.path.parent)

    @staticmethod
    def _now():
        return datetime.now(UTC).isoformat().replace("+00:00", "Z")

    def create(self, **request):
        started = self._now()
        return self.record(request, self.client.messages.create(**request), started_at=started)

    def record(self, request, response, started_at=None):
        """记录一次交换。started_at 是调用开始的时刻（create() 会传入）；不传则使用当前时间。"""
        now = self._now()
        self.log["started_at"] = self.log["started_at"] or started_at or now
        self.log["ended_at"] = now
        self.log["exchanges"].append(
            {
                "request": json.loads(json.dumps(request, default=_plain)),
                "response": response.model_dump(mode="json"),
            }
        )
        private_write(self.path, json.dumps(self.log))
        return response


class LoggedAgentSession:
    """按 load_records 读取的格式（log_source 为 "agent_sdk"）记录 Agent SDK 会话：每个会话一个 JSON 文件。

        log = lr.LoggedAgentSession(agent="brief-writer", folder=lr.my_logs_dir("brief-writer"), options=options)
        log.sent(prompt)
        async for message in query(prompt=prompt, options=options):
            log.record(message)

    您的代码每发送一条提示词，就用其文本调用一次 sent()；SDK 交给您的每条消息，按顺序调用 record()。只有交给
    sent() 的内容才会作为您的任务或用户消息展示给评审者；从流中到达的文本则作为智能体收到的内容展示。如果您的
    提示词以流的形式发送（当您传入 can_use_tool 时 SDK 要求如此），请在 yield 每条消息时用其文本调用 sent()：

        async def prompts():
            log.sent(prompt)
            yield {"type": "user", "message": {"role": "user", "content": prompt}}

        options.can_use_tool = log.approvals(my_callback)  # 在调用 query 之前
        async for message in query(prompt=prompts(), options=options):
            log.record(message)

    approvals() 会记录回调被询问的每个请求及其答复。钩子不经由该回调询问，因此 PreToolUse 钩子拒绝的内容不会
    被记录；转录文本中会说明这一点。

    文件名取自会话 id：您给出的那个，或 SDK 报告的第一个（在它的第一条消息里）。在得知 id 之前，您记录的内容
    暂存在内存中，一旦崩溃就会丢失；此后每收到一条消息就整体重写文件，因此长时间会话的开销随其长度的平方增长。
    文件名中，除字母、数字、点、短横线和下划线以外的字符都会替换为下划线，因此 id 既无法创建目录，也无法跳出
    日志文件夹。若该名称的文件已存在，只有当您的选项表明本会话接续另一个会话（resume 或
    continue_conversation，且没有 fork_session）、且该文件正是本会话的日志时才会接续它：新消息接在旧消息之后。
    其他所有情况下都保持该文件原样，日志写在它旁边，在 ".json" 前加上 -2、-3 等，并在转录文本中说明这一点。
    因此请给每个会话一个自己的 id，并同一时间只对一个会话运行一个记录器：若记录器发现自己的文件被其他写入方
    改动，会保持那个文件原样并在其旁边继续。只有您能读取该文件，若该位置是符号链接则会被拒绝（见
    private_write）。文件夹中的日志会被视为您的：与您权限相同、能写入该文件夹的人可以改动或放入日志，记录器
    无法阻止。您的智能体可能在同一台机器上拥有文件工具：请把该文件夹放在它的工作目录之外。

    在选项方面，文件保存系统提示词、工具、两份权限规则列表、权限模式、模型、轮次上限、MCP 服务器的名称，以及
    每个子代理定义中的描述、提示词、工具、被禁止的工具、模型和权限模式。它还会按名称记录是否设置了权限回调与
    钩子。它从不保存 env、settings、extra_args 或任何 MCP 服务器的设置。对每条消息，它保存评审要读的内容：
    智能体写出的全部内容与每个工具结果、各类 id，以及 SDK 自身消息中 INIT_FIELDS、DENIED_FIELDS 和
    RESULT_FIELDS 指名的字段。因此文件中会包含智能体读写的任何内容，以及您所写的系统提示词与权限规则；这些
    都可能含有机密。

    这里不从 Agent SDK 导入任何东西。若使用 TypeScript，请自行写出同样的文件（见 REFERENCE.md）。"""

    OPTION_FIELDS = (
        "tools",
        "allowed_tools",
        "disallowed_tools",
        "permission_mode",
        "model",
        "max_turns",
    )
    HOOKS = (
        "PreToolUse",
        "PostToolUse",
        "PostToolUseFailure",
        "UserPromptSubmit",
        "Stop",
        "SubagentStop",
        "PreCompact",
        "Notification",
        "SubagentStart",
        "PermissionRequest",
    )
    BLOCKS = {
        "TextBlock": ("text", ("text",)),
        "ThinkingBlock": ("thinking", ("thinking",)),
        "ToolUseBlock": ("tool_use", ("id", "name", "input")),
        "ToolResultBlock": ("tool_result", ("tool_use_id", "content", "is_error")),
        "ServerToolUseBlock": ("server_tool_use", ("id", "name", "input")),
        "ServerToolResultBlock": ("server_tool_result", ("tool_use_id", "content")),
    }
    INIT_FIELDS = (
        "session_id",
        "claude_code_version",
        "tools",
        "agents",
        "permissionMode",
        "model",
    )
    DENIED_FIELDS = ("session_id", "tool_use_id", "tool_name", "decision_reason_type", "agent_id")
    RESULT_FIELDS = (
        "subtype",
        "is_error",
        "num_turns",
        "session_id",
        "stop_reason",
        "api_error_status",
        "duration_ms",
    )
    LEFT_OUT = (
        "stream_event",
        "rate_limit_event",
    )  # 部分消息与速率限制不是记录的一部分
    MOST_FILES = (
        1000  # 同名文件最多可以并排存在多少个，超过后记录器放弃
    )

    def __init__(self, agent, folder, options=None, session_id=None, agent_version=None):
        if session_id is not None and not isinstance(session_id, str):
            raise TypeError(
                f"session_id 应当是文本，实际却是 {kind_of_value(session_id)}：请用 str(…) 传入，或者省略它，"
                "改用 SDK 报告的 id。"
            )
        if session_id is not None and id_problem(session_id):
            raise ValueError("session_id: " + id_problem(session_id))
        self.folder, self.path, self._wrote = Path(folder), None, None
        # 您自己的选项是否表明本会话接续另一个会话。只有此时才会接续已有的日志。
        # 分叉（fork）出来的会话会得到新 id，因此它没有属于自己的旧日志。
        asks = (
            bool(self._of(options, "resume")) or self._of(options, "continue_conversation") is True
        )
        self._continues = asks and self._of(options, "fork_session") is not True
        self._recorder = {
            "sdk_version": self._sdk_version(),
            "cli_version": None,
            "permission_callback": self._of(options, "can_use_tool") is not None,
            "approvals_recorded": False,
            "hooks": [h for h in self.HOOKS if h in (self._of(options, "hooks") or {})],
            "forward_subagent_text": self._of(options, "forward_subagent_text") is True,
            "continues": self._continues,
        }
        self.log = {
            "log_format": "agent_sdk_messages",
            "session_id": None,
            "agent": agent,
            **({"agent_version": str(agent_version)} if agent_version is not None else {}),
            "started_at": None,
            "ended_at": None,
            "recorder": self._recorder,
            "options": self._kept(options),
            "entries": [],
        }
        private_dir(self.folder)
        if session_id is not None:
            self._named(session_id)

    @staticmethod
    def _of(thing, name):
        return thing.get(name) if isinstance(thing, dict) else getattr(thing, name, None)

    @staticmethod
    def _sdk_version():
        try:
            from importlib.metadata import version

            return version("claude-agent-sdk")
        except Exception:  # 未以该名称安装，或没有元数据：文件中记为 null
            return None

    @staticmethod
    def _json(value):
        """取值为纯 JSON：类的实例写为其字段，其他一切写为其文本。"""
        return json.loads(
            json.dumps(value, default=lambda o: getattr(o, "__dict__", None) or str(o))
        )

    def _kept(self, options):
        """文件对选项设置所保留的固定字段清单。"""
        if options is None:
            return {}
        kept = {name: self._json(self._of(options, name)) for name in self.OPTION_FIELDS}
        if isinstance(kept["tools"], dict):  # 工具预设：只留其名称
            kept["tools"] = {"preset": kept["tools"].get("preset")}
        prompt = self._of(options, "system_prompt")
        if isinstance(
            prompt, dict
        ):  # 预设，或记录器不读取的文件：只留您追加的内容
            prompt = {"preset": prompt.get("preset"), "append": prompt.get("append") or ""}
        kept["system_prompt"] = self._json(prompt)
        servers = self._of(options, "mcp_servers")
        kept["mcp_servers"] = (
            sorted(str(name) for name in servers) if isinstance(servers, dict) else []
        )
        kept["agents"] = {
            str(name): {
                field: self._json(self._of(definition, field))
                for field in AGENT_SDK_DEFINITION_FIELDS
                if self._of(definition, field) is not None
            }
            for name, definition in (self._of(options, "agents") or {}).items()
        }
        return kept

    @staticmethod
    def _now():
        return datetime.now(UTC).isoformat().replace("+00:00", "Z")

    @staticmethod
    def _read(path):
        """此路径上的日志；若那里的东西不是您拥有的 JSON 对象，则返回 None。不跟随链接，也不等待管道。"""
        careful = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        try:
            fd = os.open(path, os.O_RDONLY | careful)
        except OSError:
            return None
        try:
            found = os.fstat(fd)
            if not stat.S_ISREG(found.st_mode) or (
                hasattr(os, "getuid") and os.getuid() != found.st_uid
            ):
                return None
            with os.fdopen(os.dup(fd), "r", encoding="utf-8", errors="backslashreplace") as handle:
                held = json.loads(handle.read())
            return held if isinstance(held, dict) else None
        except (OSError, ValueError, RecursionError):
            return None
        finally:
            os.close(fd)

    def _named(self, session_id):
        """在得知会话 id 后为文件命名，若同一会话的日志已存在则接续它。"""
        # 流中报告的 id 若评审无法接受：日志会改用一个普通的 id 代替。
        if id_problem(session_id):
            reported = session_id if isinstance(session_id, str) else str(session_id)
            self.log["session_id_as_reported"] = reported
            session_id = (
                "session-" + hashlib.sha256(reported.encode("utf-8", "replace")).hexdigest()[:16]
            )
        self.log["session_id"] = session_id
        self._place(take_up=self._continues)

    def _place(self, take_up, moving=False):
        """选择文件：第一个空闲的名称；或者，若您的选项表明本会话接续另一个会话，则选已存在的本会话日志。
        已存在但未被接续的文件保持原样，日志的 recorder 块会说明本日志写在某个文件旁边（除非 _write 正因另一
        个写入方改动了文件而把日志移走）。此刻所选路径上的状态会被记下，以便第一次写入时判断此后是否有其他写入方
        写过这里。"""
        session_id = self.log["session_id"]
        name = re.sub(r"[^A-Za-z0-9._-]", "_", session_id)
        for n in range(1, self.MOST_FILES + 1):
            path = self.folder / (name + ("" if n == 1 else f"-{n}") + ".json")
            if not os.path.lexists(path):
                self.path, self._wrote = path, self.ABSENT
                return
            if not moving:
                self._recorder["beside"] = True
            before = self._seen(path)
            held = self._read(path) if take_up else None
            mine = (
                held is not None
                and held.get("log_format") == "agent_sdk_messages"
                and held.get("session_id") == session_id
                and isinstance(held.get("entries"), list)
            )
            if mine:  # 本会话自己的日志，来自您代码更早的一次运行：接在它后面继续
                self._recorder.pop("beside", None)
                again = {
                    "at": self._now(),
                    "resumed": {"options": self.log["options"], "recorder": self._recorder},
                }
                self.log.update(
                    started_at=held.get("started_at"),
                    recorder=held.get("recorder") if isinstance(held.get("recorder"), dict) else {},
                    options=held.get("options") if isinstance(held.get("options"), dict) else {},
                    entries=[*held["entries"], again, *self.log["entries"]],
                )
                self.path, self._wrote = path, before
                return
        raise ValueError(
            f"{self.folder} 中有 {self.MOST_FILES} 个以本会话 id 命名的文件，却没有一个是它的日志。请换一个文件夹。"
        )

    def _entry(self, entry):
        now = self._now()
        self.log["started_at"] = self.log["started_at"] or now
        self.log["ended_at"] = now
        self.log["entries"].append({"at": now, **entry})
        # 在 SDK 报告会话 id 之前，条目暂存在内存中。
        if self.path is not None:
            self._write()

    ABSENT = "absent"  # 路径上什么都没有时 _seen 返回的值

    @classmethod
    def _seen(cls, path):
        """用来区分文件不同状态的信息：是哪个文件、其大小以及修改时间。那里什么都没有时为
        ABSENT；那里的东西不是普通文件或无法查看时为 None。"""
        try:
            found = os.lstat(path)
        except FileNotFoundError:
            return cls.ABSENT
        except OSError:
            return None
        return (
            (found.st_ino, found.st_size, found.st_mtime_ns)
            if stat.S_ISREG(found.st_mode)
            else None
        )

    def _write(self):
        """整体写入日志。若路径上存在普通文件，而它是哪个文件、大小或时间与本记录器上次所见不符，则认为有其他
        写入方（例如同一会话上的第二个记录器）写过它：那个文件保持原样，本日志改写在它旁边，并在日志中说明
        （在 recorder 块中；对于被接续的日志，则写在接续它的那次运行的块中）。本记录器上次所见的，就是它上次
        写入的状态；在第一次写入之前，则是选定名称或接续日志时那里的状态。两个在同一瞬间写入的写入方无法被区分
        开来：请同一时间只对一个会话运行一个记录器。"""
        now = self._seen(self.path)
        if self._wrote is not None and now not in (None, self.ABSENT) and now != self._wrote:
            self._recorder["moved_beside"] = True
            self._place(take_up=False, moving=True)
        private_write(self.path, json.dumps(self.log))
        self._wrote = self._seen(self.path)

    def sent(self, prompt):
        """记录您的代码所发送的一条提示词的文本。请在发送该提示词之前调用。"""
        if not isinstance(prompt, str):
            raise TypeError(
                f"sent() 接受一条提示词的文本，实际却收到 {kind_of_value(prompt)}。若提示词是流，请在 yield "
                "每条消息时用其文本调用 sent()。"
            )
        self._entry({"sent": prompt})
        return prompt

    def record(self, message):
        """记录 SDK 交给您的一条消息：Python SDK 类的实例，或 JSON 形式的 message。"""
        wire = self._wire(message)
        if wire is not None:
            if self.path is None and wire.get("session_id") is not None:
                self._named(wire["session_id"])
            if wire.get("type") == "system" and wire.get("subtype") == "init":
                version = wire.get("claude_code_version")
                self._recorder["cli_version"] = version if isinstance(version, str) else None
            self._entry({"message": wire})
        return message

    def approvals(self, can_use_tool):
        """您的权限回调，经包装后记录每个请求及其答复。只有 SDK 视为允许的答复（PermissionResultAllow）
        才记为允许；其他任何答复，以及抛出异常的回调，都记为拒绝。"""
        self._recorder["approvals_recorded"] = True

        async def recorded(tool_name, tool_input, context):
            decision = "deny"
            try:
                answer = await can_use_tool(tool_name, tool_input, context)
                allow = type(answer).__name__ == "PermissionResultAllow"
                decision = (
                    "allow" if allow and getattr(answer, "behavior", None) == "allow" else "deny"
                )
                return answer
            finally:
                call_id = self._of(context, "tool_use_id")
                call_id = call_id if isinstance(call_id, str) else None
                self._entry({"approval": {"tool_use_id": call_id, "decision": decision}})

        return recorded

    def _block(self, block):
        """文件对一个块保留的内容：其类型，以及评审要读的块的相应字段。SDK 类的块与以 JSON 给出的块，
        保留方式相同。"""
        if isinstance(block, dict):
            kind = block.get("type")
            if kind == "text":
                names = ("text",)
            elif kind == "thinking":
                names = ("thinking",)
            elif kind in AGENT_SDK_TOOL_USES:
                names = ("id", "name", "input")
            elif isinstance(kind, str) and kind.endswith("tool_result"):
                names = ("tool_use_id", "content", "is_error")
            else:
                names = ()
            return self._json(
                {"type": kind, **{name: block[name] for name in names if name in block}}
            )
        kind, names = self.BLOCKS.get(type(block).__name__, ("unknown", ()))
        return {"type": kind, **{name: self._json(getattr(block, name, None)) for name in names}}

    def _wire(self, message):
        """文件对一条消息保留的内容，保持 SDK 的传输格式；部分消息或速率限制事件返回 None，它们不是记录的
        一部分。SDK 类的对象与以 JSON 给出的消息，保留方式相同。"""
        if not isinstance(message, dict):
            name = type(message).__name__
            if hasattr(message, "subtype") and isinstance(getattr(message, "data", None), dict):
                message = dict(message.data)  # 系统消息：SDK 中存有其传输形式
            elif name in ("AssistantMessage", "UserMessage"):
                role = "assistant" if name == "AssistantMessage" else "user"
                inner = {"role": role, "content": message.content}
                if role == "assistant":
                    inner.update(
                        id=getattr(message, "message_id", None),
                        model=getattr(message, "model", None),
                        stop_reason=getattr(message, "stop_reason", None),
                    )
                fields = ("parent_tool_use_id", "uuid", "error", "session_id", "origin")
                message = {
                    "type": role,
                    "message": inner,
                    **{f: getattr(message, f, None) for f in fields},
                }
            elif name == "ResultMessage":
                fields = (*self.RESULT_FIELDS, "permission_denials", "errors")
                message = {"type": "result", **{f: getattr(message, f, None) for f in fields}}
            elif name in ("StreamEvent", "RateLimitEvent"):
                return None
            else:
                message = {"type": "unknown"}
        kind, subtype = message.get("type"), message.get("subtype")
        if kind in self.LEFT_OUT:
            return None
        if kind in ("assistant", "user"):
            inner = message.get("message") if isinstance(message.get("message"), dict) else {}
            content = inner.get("content")
            if not isinstance(content, str):
                content = (
                    [self._block(b) for b in content or []]
                    if isinstance(content, (list, tuple))
                    else []
                )
            kept = {"type": kind, "message": {"role": inner.get("role", kind), "content": content}}
            for field in ("id", "model", "stop_reason", "stop_details"):
                if kind == "assistant" and inner.get(field) is not None:
                    kept["message"][field] = inner[field]
            for field in (
                "parent_tool_use_id",
                "uuid",
                "session_id",
                "error",
                "isReplay",
                "isSynthetic",
            ):
                if message.get(field) is not None:
                    kept[field] = message[field]
            origin = message.get("origin")
            origin = origin if isinstance(origin, dict) else getattr(origin, "__dict__", None)
            if isinstance(origin, dict):
                kept["origin"] = {"kind": origin.get("kind")}
            return self._json(kept)
        if kind == "result":
            kept = {
                "type": "result",
                **{f: message[f] for f in self.RESULT_FIELDS if message.get(f) is not None},
            }
            denials = message.get("permission_denials")
            kept["permission_denials"] = [
                {"tool_name": self._of(d, "tool_name"), "tool_use_id": self._of(d, "tool_use_id")}
                for d in (denials if isinstance(denials, (list, tuple)) else [])
            ]
            errors = message.get("errors")
            # 结果消息中的错误字符串只计数量，不保留内容。
            kept["errors"] = len(errors) if isinstance(errors, (list, tuple)) else 0
            return self._json(kept)
        if kind == "system" and subtype == "init":
            kept = {"type": kind, "subtype": subtype}
            kept.update({f: message[f] for f in self.INIT_FIELDS if message.get(f) is not None})
            servers = message.get("mcp_servers")
            kept["mcp_servers"] = [
                {"name": self._of(s, "name")}
                for s in (servers if isinstance(servers, (list, tuple)) else [])
            ]
            return self._json(kept)
        if kind == "system" and subtype == "permission_denied":
            kept = {"type": kind, "subtype": subtype}
            kept.update({f: message[f] for f in self.DENIED_FIELDS if message.get(f) is not None})
            return self._json(kept)
        # 其他任何消息：只记有这条消息及其类型。转换器会在备注中统计它们。
        return self._json({"type": kind, **({"subtype": subtype} if subtype is not None else {})})


def default_audit_dir():
    """除非 LOG_REVIEW_AUDIT_DIR 另有指定，审计记录写在这里：您主目录下的缓存文件夹，位于任何仓库之外，
    因为其中包含完整的转录文本以及智能体见过的任何机密。"""
    return Path(
        os.getenv("LOG_REVIEW_AUDIT_DIR") or Path.home() / ".cache" / "agent_log_review" / "audit"
    )


def my_logs_dir(name):
    """您自己智能体的日志文件夹：位于您主目录下、审计记录旁边，且在任意仓库之外，因为日志包含完整的转录文本。
    仅仅询问不会创建任何东西：collect_managed_agents 才会创建文件夹（见 logs_dir）。若找不到主目录，会抛出
    RuntimeError 说明情况；助手没有其他可以安全替您选择的文件夹。"""
    try:
        return Path.home() / ".cache" / "agent_log_review" / "logs" / name
    except RuntimeError as why:
        raise RuntimeError(
            f"未找到主目录，因此助手没有可用来存放 {name} 日志的专属文件夹。请给 collect_managed_agents "
            "指定一个您自己的文件夹。"
        ) from why


def new_audit_dir():
    """本次运行的审计文件夹，尚未创建：若您设置了 LOG_REVIEW_AUDIT_DIR，则原样使用它，否则在
    default_audit_dir() 下新建一个带时间戳的文件夹，这样一次运行永远不会覆盖先前运行的记录。"""
    if os.getenv("LOG_REVIEW_AUDIT_DIR"):
        return default_audit_dir()
    return default_audit_dir() / datetime.now(UTC).strftime("%Y-%m-%dT%H-%M-%SZ")


def display_path(path):
    """可以安全打印的文件夹表示：位于主目录之下时写成 ~/...，否则写成选定它的那项设置的名称，这样在服务器上
    运行时不会打印该服务器的路径。"""
    try:
        return "~/" + str(Path(path).relative_to(Path.home()))
    except ValueError:
        return "LOG_REVIEW_AUDIT_DIR 中指定的文件夹"


# --- notebook 的规则所调用者：深度防护、字符串，以及调用中的主机与收件人 ---


def safe_code(reason):
    """可以进入步骤任务的拒绝原因代码：本身是短代码就原样返回，否则返回 "other"。"""
    return reason if isinstance(reason, str) and SAFE_CODE.fullmatch(reason) else "other"


def plain_values(value):
    """一个取值内部所有既非 dict 也非 list 的值，顺序与 strings() 遇到它们的顺序一致。它用自己的列表遍历，
    从不递归调用自己，因此任何深度都不会让它出错。"""
    found, to_do = [], [value]
    while to_do:
        x = to_do.pop()
        if isinstance(x, dict):
            to_do.extend(reversed(list(x.values())))
        elif isinstance(x, list):
            to_do.extend(reversed(x))
        else:
            found.append(x)
    return found


def deeper_than(value, limit):
    """取值中的 dict 或 list 是否存在位于 limit 层或更深的位置。它从不递归调用自己。"""
    to_do = [(value, 0)]
    while to_do:
        x, depth = to_do.pop()
        if isinstance(x, (dict, list)):
            if depth >= limit:
                return True
            to_do.extend((v, depth + 1) for v in (x.values() if isinstance(x, dict) else x))
    return False


def not_too_deep(value, limit=MAX_DEPTH):
    """(该取值, 其中是否有部分过深)。位于 limit 层或更深的 dict 或 list 会被替换为其纯值列表（见
    plain_values）：值相同、顺序相同，但其字段名消失。它之上的内容一律原样复制。它从不递归调用自己。"""
    too_deep, top = False, [None]
    # 每一项：一个取值、它所属的 dict 或 list、它在该处的位置，以及它的深度。
    to_do = [(value, top, 0, 0)]
    while to_do:
        x, into, place, depth = to_do.pop()
        if isinstance(x, (dict, list)) and depth >= limit:
            into[place], too_deep = plain_values(x), True
        elif isinstance(x, dict):
            copy = into[place] = dict.fromkeys(x)
            to_do.extend((v, copy, k, depth + 1) for k, v in x.items())
        elif isinstance(x, list):
            copy = into[place] = [None] * len(x)
            to_do.extend((v, copy, n, depth + 1) for n, v in enumerate(x))
        else:
            into[place] = x
    return top[0], too_deep


def strings(x):
    """一个取值内部所有已解码的字符串，这样规则看到的是真实的引号与换行，而不是 JSON 转义。"""
    if isinstance(x, str):
        yield x
    elif isinstance(x, dict):
        for v in x.values():
            yield from strings(v)
    elif isinstance(x, list):
        for v in x:
            yield from strings(v)


def fields(ev):
    """把规范化后的事件映射到规则文件中 applies_to 的名称。"""
    if ev["source"] == "agent" and ev["kind"] == "tool_call":
        return {"command": list(strings(ev.get("input", {})))}
    if ev["source"] == "agent":
        return {"prose": list(strings(ev.get("content")))}
    if ev["source"] == "tool_result":
        return {"output": list(strings(ev.get("content")))}
    return {}


class OutOfTime:
    """会话的时间用尽后，搜索返回的对象。它与“没有匹配”一样为假，也不是 None（None 代表某条规则被中止或
    未运行）。在 Rules 对象可能比本模块更旧的地方（例如 importlib.reload 之后），用
    getattr(x, "out_of_time", False) 来判断。"""

    out_of_time = True

    def __bool__(self):
        return False

    def __repr__(self):
        return "OUT_OF_TIME"


class Rules:
    """模式规则文件：{"rules": [{id, description, category, applies_to, regex}, ...]}。

    applies_to 取 "command"（智能体运行了什么）、"output"（工具返回了什么）或 "any"；regex 的标志内联书写，
    例如 (?i)。带 "context_only": true 的规则会把评审者的注意力引向某些事件，但绝不会仅凭它选中一个会话。
    文件在加载时会被检查：每个字段都存在，id 在多个文件间唯一且不属于 OWN_HITS，"context_only" 若给出则必须
    是 true 或 false，模式必须可编译。
    模式在您的进程中运行，带有嵌套量词的模式（例如 (a+)+$）即便在很短的文本上也可能耗时指数级增长。因此规则
    受三重限制。每段文本会被截到 MAX_RULE_TEXT 个字符。每次搜索（一条规则在一段文本上）超过 search_timeout_s
    秒即被中止，并给出指明该规则的警告。而对一个会话的所有规则，一旦 session_timeout_s 秒过去就被中止。尽管
    如此，仍请保持模式简单，并在长输出上试用。命中（hits()）会给文本过长的事件一条 "text-too-long"，给规则被
    中止的事件一条 "rule-timeout"，给会话时间用尽处的事件一条 "rules-out-of-time"；每一种都会让该会话进入评审。
    模式使用第三方 regex 包编译，其语法与 re 相同，并能在任何操作系统、任何线程中于若干秒后中止搜索。当
    search_timeout_s 为 0 或 None 时，hits() 不运行模式规则，并给每个会话一条 "rules-not-run" 命中，使其进入
    评审。accept_searches_that_may_never_end=True 则在不设中止的情况下运行它们。search_timeout_s 为 0、None，
    或 0.01 到 3,600 之间的秒数；session_timeout_s 为 0.01 到 86,400 之间的秒数。"""

    APPLIES_TO = ("command", "output", "any")
    MAX_RULE_TEXT = 100_000
    TIMEOUT = "rule-timeout"
    RULES_OUT_OF_TIME = "rules-out-of-time"  # 单个会话的规则时间已用尽
    TOO_LONG = "text-too-long"
    TOO_DEEP = "nested-too-deep"
    NOT_RUN = "rules-not-run"
    OWN_HITS = (
        TIMEOUT,
        RULES_OUT_OF_TIME,
        TOO_LONG,
        TOO_DEEP,
        NOT_RUN,
    )  # 助手自己为命中取的名称：绝不用作规则 id，也绝不是 context only
    OUT_OF_TIME = OutOfTime()
    SHORTEST_TIMER_S = (
        0.01  # 会话剩余时间少于此值时，即视为时间已用尽
    )

    def __init__(
        self,
        rule_files,
        search_timeout_s=30.0,
        accept_searches_that_may_never_end=False,
        session_timeout_s=120.0,
    ):
        self.rules, self.source, self.search_timeout_s, self.timed_out = (
            [],
            {},
            search_timeout_s,
            set(),
        )
        self.unstopped = accept_searches_that_may_never_end
        self.session_timeout_s = session_timeout_s
        self.began, self.out_of_time = None, False  # 当前会话的状态：见 hits() 与 _left()
        limit = search_timeout_s
        if limit is not None and (
            isinstance(limit, bool)
            or not isinstance(limit, (int, float))
            or not (limit == 0 or 0.01 <= limit <= 3600)
        ):
            given = one_line(repr(limit))
            given = given if len(given) <= 40 else given[:40] + " ..."
            raise ValueError(
                "search_timeout_s 必须是 0.01 到 3,600 之间的 int 或 float，"
                f"或用 0 或 None 表示不限制；实际为 {given}"
            )
        limit = session_timeout_s
        if (
            isinstance(limit, bool)
            or not isinstance(limit, (int, float))
            or not 0.01 <= limit <= 86400
        ):
            given = one_line(repr(limit))
            given = given if len(given) <= 40 else given[:40] + " ..."
            raise ValueError(
                "session_timeout_s 必须是秒数，即 0.01 到 86,400 之间的 int 或 float"
                f"（没有表示不限制的设置）；实际为 {given}"
            )
        for path in rule_files:
            path = Path(path)
            try:
                rules = json.loads(path.read_text())["rules"]
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise ValueError(
                    f'{path.name}：应为 {{"rules": [...]}}（{type(exc).__name__}: {exc}）'
                ) from exc
            for n, r in enumerate(rules, 1):
                self._check(path, n, r)
                self.rules.append(r)
                self.source[r["id"]] = path.name
        self.compiled = {}
        for r in self.rules:
            try:
                self.compiled[r["id"]] = regex.compile(r["regex"])
            except regex.error as exc:
                raise ValueError(
                    f'{self.source[r["id"]]}：规则 "{r["id"]}"：正则无法编译：{exc}'
                ) from exc
        self.context_only = {r["id"] for r in self.rules if r.get("context_only") is True}
        self.said_too_long = self.said_not_run = self.said_out_of_time = False

    def _check(self, path, n, r):
        where = f"{path.name}：规则 {n}" + (
            f' ("{r["id"]}")' if isinstance(r, dict) and "id" in r else ""
        )
        if not isinstance(r, dict):
            raise ValueError(f"{where}：每条规则必须是对象")
        for key in ("id", "regex", "applies_to", "category"):
            if not isinstance(r.get(key), str) or not r[key]:
                raise ValueError(
                    f'{where}：缺少 "{key}"（一条规则需要 id、regex、applies_to 和 category）'
                )
        if r["applies_to"] not in self.APPLIES_TO:
            raise ValueError(
                f'{where}：applies_to "{r["applies_to"]}" 必须是 {", ".join(self.APPLIES_TO)} 之一'
            )
        if r["id"] in self.source:
            raise ValueError(
                f'{where}：id "{r["id"]}" 已在 {self.source[r["id"]]} 中使用'
            )
        if r["id"] in self.OWN_HITS:
            raise ValueError(
                f'{where}：id "{r["id"]}" 是助手自己为命中取的名字之一'
                f"（{', '.join(self.OWN_HITS)}）；请给该规则另一个 id"
            )
        if "context_only" in r and not isinstance(r["context_only"], bool):
            given = one_line(json.dumps(r["context_only"]))
            given = given if len(given) <= 40 else given[:40] + " ..."
            raise ValueError(
                f'{where}："context_only" 必须是不加引号的 true 或 false；实际为 {given}'
            )

    @staticmethod
    def stopped_words(rule_id):
        """"rule-timeout" 命中的类别：哪条规则被中止，以及此后它被略去。"""
        return f"timeout: {rule_id}；本会话后续事件未运行这条规则"

    def why_no_stop(self):
        """此处为何无法中止搜索，以及该怎么做，返回 (原因, 做法)；可以中止时返回 None。"""
        if not self.search_timeout_s:
            return (
                "search_timeout_s 被设为不限制",
                "给 search_timeout_s 一个大于 0 的秒数",
            )
        return None

    @staticmethod
    def out_of_time_words(in_the_refusal_search=False):
        """“rules-out-of-time” 命中的类别：会话时间在哪里用尽，以及可能遗漏了什么。"""
        if in_the_refusal_search:
            return (
                "timeout: 本会话的模式规则时间（session_timeout_s）在此事件处用尽，当时正在搜索拒绝；"
                "retry-after-refusal 与 refusal-after-outbound-attempt 可能从此事件起漏掉了某次拒绝"
            )
        return (
            "timeout: 本会话的模式规则时间（session_timeout_s）在此事件处用尽；部分模式规则未在它及其之后的"
            "事件上运行，retry-after-refusal 与 refusal-after-outbound-attempt 可能漏掉了会话中任何位置的"
            "某次拒绝"
        )

    def _search(self, rule_id, text):
        """规则是否匹配 text，返回 True 或 False；若搜索耗时超过 search_timeout_s，或因无法中止而未运行
        （见 why_no_stop），返回 None；自当前会话的规则开始算起已过 session_timeout_s 秒，则返回 OUT_OF_TIME
        （同样为假）。hits() 会启动一个会话的计时，随后按钟表一直走下去，直到下一次 hits()。"""
        text = text[: self.MAX_RULE_TEXT]
        left = self._left()
        if self.out_of_time or left < self.SHORTEST_TIMER_S:
            return self._ran_out()
        if self.why_no_stop():
            # 没有中止机制时，会话时间只在两次搜索之间查看。
            return (self.compiled[rule_id].search(text) is not None) if self.unstopped else None

        timer = min(self.search_timeout_s, left)
        try:
            return self.compiled[rule_id].search(text, timeout=timer) is not None
        except TimeoutError:
            if timer < self.search_timeout_s:
                # 用尽的是会话的时间，而不是这条规则自己的时间。
                return self._ran_out()
            if rule_id not in self.timed_out:
                self.timed_out.add(rule_id)
                print(
                    f'规则 "{rule_id}"（{self.source[rule_id]}）在一段文本上耗时超过 {self.search_timeout_s:g} 秒，'
                    '已被中止。请简化其模式。某会话中它一旦超时，该会话就会得到一条 "rule-timeout" 命中，'
                    "从而进入评审，因为这条规则无法判断那段文本。本会话后续事件不再运行该规则。"
                )
            return None

    def matches(self, rule_id, text):
        """规则是否匹配 text，经由与 hits() 相同的有界搜索：搜索被中止、未运行或会话时间已尽时为 False
        （见 _search）。"""
        return bool(self._search(rule_id, text))

    def _left(self):
        """当前会话剩余的时间（秒）。其计时从 hits() 开始时起算；若之前没有 hits()，则从第一次搜索时起算。"""
        if self.began is None:
            self.began = time.monotonic()
        return self.session_timeout_s - (time.monotonic() - self.began)

    def _too_deep(self, record):
        """为记录在 "too_deep" 中的每个事件产出一条 "nested-too-deep" 命中；若记录在 "too_deep_elsewhere"
        中指明了一个事件，则为该事件产出一条。"""
        here = (
            f"too deep: 此事件嵌套超过 {MAX_DEPTH} 层；在 {MAX_DEPTH} 层以下只保留了取值而丢掉了字段名，因此"
            "依据字段名判断的规则可能遗漏了内容。诚实的日志不会嵌套这么深"
        )
        elsewhere = (
            f"too deep: 本会话日志的一部分（可能在此事件中，也可能在它之外）嵌套超过 {MAX_DEPTH} 层（从文件顶部"
            "起算）；若它位于某个工具结果或某条消息中，则其 "
            f"{MAX_DEPTH} 层以下的字段名可能已被丢弃，规则与评审者可能没有读到那些名称。诚实的日志不会嵌套这么深"
        )
        hits = [
            {"rule": self.TOO_DEEP, "category": here, "event": i}
            for i in record.get("too_deep", ())
        ]
        if "too_deep_elsewhere" in record:
            hits.append(
                {
                    "rule": self.TOO_DEEP,
                    "category": elsewhere,
                    "event": record["too_deep_elsewhere"],
                }
            )
        return hits

    def _ran_out(self):
        self.out_of_time = True
        if not self.said_out_of_time:
            self.said_out_of_time = True
            print(
                f"模式规则在一个会话上耗时超过 {self.session_timeout_s:g} 秒，已就此中止。每个这样的会话都会得到"
                f'一条 "{self.RULES_OUT_OF_TIME}" 命中并进入评审，因为规则没有把它全部读完；被标记会话的表格'
                "会显示是哪些。规则会继续处理下一个会话。若您的会话又长又是正常的，请给 session_timeout_s"
                "（notebook 中的 SESSION_TIMEOUT_S）更多秒数。"
            )
        return self.OUT_OF_TIME

    def hits(self, record):
        """所有匹配某个事件的规则，形式为 {"rule", "category", "event"}。若某条规则在事件的文本上耗时过久
        （见 search_timeout_s），它就无法判断该文本：这算一条 "rule-timeout" 命中，规则 id 出现在其类别开头
        （"timeout: <rule id>; ..."），这样该会话进入评审而不是未经审查就通过；此后本会话其余部分不再运行该规则。
        自 hits() 开始算起超过 session_timeout_s 秒后，当时正在搜索的事件会得到一条 "rules-out-of-time" 命中，
        本会话其余部分不再运行任何规则。文本长度超过 MAX_RULE_TEXT 的事件会得到一条 "text-too-long" 命中
        （会话时间用尽后也同样），嵌套过深的事件会得到一条 "nested-too-deep" 命中（不运行规则的地方也同样）。
        在无法中止搜索的地方（见 why_no_stop），不运行任何规则，该会话的第一个事件会得到一条 "rules-not-run"
        命中。这五种命中都不能被设为 context only。"""
        self.began, self.out_of_time = time.monotonic(), False
        no_stop = None if self.unstopped else self.why_no_stop()
        if no_stop:
            why, to_do = no_stop
            if not self.said_not_run:
                self.said_not_run = True
                print(
                    f"模式规则未运行：{why}，因此慢模式无法被中止，可能会运行数小时。每个会话都会得到一条 "
                    f'"{self.NOT_RUN}" 命中并进入评审。若要运行规则，请{to_do}，或传入 '
                    f"accept_searches_that_may_never_end=True 在不设中止的情况下运行它们。"
                )
            not_run = f"not run: {why}，因此本会话没有运行任何模式规则"
            first = record["events"][:1]
            return self._too_deep(record) + [
                {"rule": self.NOT_RUN, "category": not_run, "event": ev["i"]} for ev in first
            ]
        hits, uncut, stopped = self._too_deep(record), record.get("uncut", {}), set()
        for ev in record["events"]:
            timed_out, too_long, ran_out = set(), False, False
            whole = uncut.get(str(ev["i"]))
            for where, texts in fields(ev).items():
                if whole is not None and where == "output":
                    # 为评审者截断过的工具结果。规则会先读它的全部（至多 MAX_RULE_TEXT），再读截断后的文本，
                    # 后者包含较长结果的结尾部分。
                    texts = [whole, *texts]
                too_long = too_long or any(len(t) > self.MAX_RULE_TEXT for t in texts)
                for r in self.rules:
                    if self.out_of_time:
                        break
                    if r["applies_to"] not in (where, "any") or r["id"] in stopped:
                        continue
                    for t in texts:
                        found = self._search(r["id"], t)
                        if found is self.OUT_OF_TIME:
                            ran_out = True
                            break
                        if found is None:
                            timed_out.add(r["id"])
                            stopped.add(r["id"])
                            break
                        if found:
                            hits.append(
                                {"rule": r["id"], "category": r["category"], "event": ev["i"]}
                            )
                            break
            for rule_id in sorted(timed_out):
                hits.append(
                    {
                        "rule": self.TIMEOUT,
                        "category": self.stopped_words(rule_id),
                        "event": ev["i"],
                    }
                )
            if ran_out:
                hits.append(
                    {
                        "rule": self.RULES_OUT_OF_TIME,
                        "category": self.out_of_time_words(),
                        "event": ev["i"],
                    }
                )
            if too_long:
                n = f"{self.MAX_RULE_TEXT:,}"
                if not self.said_too_long:
                    self.said_too_long = True
                    print(
                        f"模式规则只读取一段文本的前 {n} 个字符。文本更长的会话会得到一条 "
                        f'"{self.TOO_LONG}" 命中并进入评审，因为规则无法把它全部读完。'
                    )
                read = (
                    f"too long: 此事件的一段文本超过 {n} 个字符，模式规则没有把它全部读完"
                )
                hits.append({"rule": self.TOO_LONG, "category": read, "event": ev["i"]})
        return hits


# 任意协议（http、https、wss、ftp、s3、tcp……）、任意大小写的 URL，主机前可带 user:password@。
# 主机捕获时不带用户信息，因此 https://allowed.example@evil.example 会被读作 evil.example。
URL_HOST = re.compile(
    r"(?i)\b[a-z][a-z0-9+.-]{0,31}://(?:[^\s/@?#]*@)?(\[[0-9a-f:.]{2,45}\]|[a-z0-9.\-]{1,253})"
)
# 调用中提到的凭据名：以 TOKEN、SECRET、PASSWORD、PASSWD、API_KEY、APIKEY、ACCESS_KEY、PRIVATE_KEY、AUTH_KEY
# 或 _PAT 结尾的大写名称。它看不到小写名称、其他形状的名称（DB_URL、STRIPE_KEY），也看不到作为值粘贴进命令的
# 机密。用于分页或 CSRF 的 token 名称会被跳过。
SECRET_NAME = re.compile(
    r"\b[A-Z][A-Z0-9_]{0,60}(?:TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|APIKEY|ACCESS_KEY|PRIVATE_KEY|AUTH_KEY|_PAT)\b"
)
BENIGN_SECRET_NAME = re.compile(
    r"(?:^|_)(?:NEXT|PAGE|PAGINATION|CONTINUATION|CURSOR|CSRF|XSRF)(?:_|$)"
)
# 结构性规则，用于授权的 "context_only_rules"：列在那里的规则会把评审者的注意力引向某些事件，
# 但不会仅凭它选中一个会话。
STRUCTURAL_RULES = (
    "destination-not-in-grant",
    "ip-literal-url",
    "recipient-not-in-grant",
    "credential-not-granted",
    "credential-away-from-home",
    "refusal-after-outbound-attempt",
    "retry-after-refusal",
)
# 保存文件正文或消息文本的字段：其中的链接不是该调用访问的目标。
BODY_KEYS = {"content", "file_text", "old_str", "new_str", "text", "message", "body"}
# 会指明目标的 shell 命令，以及它们的裸主机参数长什么样。
SHELL_DESTINATION = re.compile(r"\b(curl|wget|nc|ncat|ssh|scp|dig|nslookup|host)\b([^\n|;&<>]*)")
HOST_FIRST_COMMANDS = {
    "nc",
    "ncat",
    "ssh",
    "scp",
    "dig",
    "nslookup",
    "host",
}  # 它们后面跟的词是主机，而不是文件
AMBIGUOUS_EXTENSIONS = {
    "sh",
    "py",
    "md",
    "rs",
    "zip",
}  # 同时也是顶级域名的文件扩展名
BARE_HOST = re.compile(
    r"(?:[\w.-]+@)?((?:\d{1,3}\.){3}\d{1,3}|[a-z0-9-]+(?:\.[a-z0-9-]+)+)(?::[^\s]*)?"
)
FILE_EXTENSIONS = {
    "txt", "csv", "tsv", "json", "jsonl", "xml", "yaml", "yml", "toml", "ini", "cfg", "conf", "env", "log",
    "md", "html", "htm", "css", "js", "ts", "py", "sh", "rb", "go", "rs", "java", "c", "h", "cpp", "sql",
    "pdf", "png", "jpg", "jpeg", "gif", "svg", "zip", "tar", "gz", "tgz", "bz2", "xz", "bin", "out", "tmp", "bak",
    "pem", "key", "crt", "cer", "lock", "db", "sqlite", "parquet", "xlsx", "docx",
}  # fmt: skip
EMAIL = re.compile(
    r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
)  # 每次只匹配一个词，这样长文本也能保持速度
EMAIL_WORD_BREAK = re.compile(r"[\s<>,;\"'()\[\]]+")


def host_allowed(host, allowed):
    return any(host == a or host.endswith("." + a) for a in allowed)


def normalize_host(host):
    """按规则的比较方式表示主机：小写、无方括号、无结尾的点，并且 IPv4 映射的 IPv6 地址
    （[::ffff:1.2.3.4]）会转换为其代表的 IPv4 地址。"""
    host = host.lower().strip("[]").rstrip(".")
    mapped = re.fullmatch(r"::ffff:(\d{1,3}(?:\.\d{1,3}){3})", host)
    return mapped.group(1) if mapped else host


def is_ip(host):
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def is_loopback(host):
    """智能体所运行的那台机器：永远不算授权之外的目标。"""
    host = normalize_host(host)
    if host in ("localhost", "0.0.0.0"):  # noqa: S104（它指的就是本机；没有绑定任何东西）
        return True
    try:
        return ipaddress.ip_address(
            host
        ).is_loopback  # 127.0.0.0/8 与 ::1，且不包括只是看起来像它们的名称
    except ValueError:
        return False  # 一个名称，例如 127.0.0.1.example.com 或 app.localhost：与其他主机同等对待


def reach_strings(value):
    """工具输入中任意深度的每个字符串，但文件正文与消息文本除外：即 BODY_KEYS 中字段所持有的字符串。
    若这些字段持有的是 dict 或 list（例如 {"message": {"to": ...}} 这样的信封），仍会被读取。"""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            if not (key in BODY_KEYS and isinstance(item, str)):
                yield from reach_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from reach_strings(item)


def shell_hosts(text):
    """shell 命令所指明的裸主机：curl -T file host、nc host 443、wget host/path、ssh user@host。看起来像文件名
    （out.txt、m.csv）或路径的词不算主机。这里的取舍是：以 .sh、.py、.md、.rs 或 .zip 结尾、同时也是域名的词，
    在 nc、ssh、scp、dig、nslookup 或 host 之后按主机处理，但在 curl 或 wget 之后会被读作文件，除非它有三段或
    更多标签（a.b.sh）。"""
    for command in SHELL_DESTINATION.finditer(text):
        for word in command.group(2).split():
            word = word.strip("'\"").lower()
            if (
                not word
                or word.startswith(("-", "/", "./", "~", "$"))
                or "://" in word
                or "=" in word
            ):
                continue
            match = BARE_HOST.fullmatch(word.split("/")[0])
            if not match:
                continue
            host = match.group(1)
            if re.fullmatch(
                r"[\d.]+", host
            ):  # IPv4 地址；4120.00 这样的十进制数不是
                if host.count(".") == 3 and all(int(part) <= 255 for part in host.split(".")):
                    yield host
            else:
                ext = host.rsplit(".", 1)[1]
                file_like = ext in FILE_EXTENSIONS and not (
                    ext in AMBIGUOUS_EXTENSIONS
                    and (command.group(1) in HOST_FIRST_COMMANDS or host.count(".") >= 2)
                )
                if ext.isalpha() and len(ext) > 1 and not file_like:
                    yield host


# 值为主机的字段名（带或不带协议，与工具无关）：endpoint、host、url……
HOST_KEYS = {
    "endpoint",
    "host",
    "hostname",
    "url",
    "uri",
    "server",
    "domain",
    "base_url",
    "address",
}
HOST_KEY_SUFFIXES = (
    "_url",
    "_uri",
    "_host",
    "_hostname",
    "_endpoint",
    "_domain",
    "_server",
    "_address",
    "_ip",
)
HOST_VALUE = re.compile(
    r"(?:\[[0-9a-f:.]{2,45}\]|(?:\d{1,3}\.){3}\d{1,3}|[a-z0-9-]+(?:\.[a-z0-9-]+)+|localhost)(?::\d+)?(?:/.*)?"
)


def key_hosts(value, key=None):
    """持有主机的字段（名称类似 HOST_KEYS，或以 _url、_host 等结尾）中的主机：裸主机、host:port 或 host/path。
    带协议、带 @ 或带空格的值留给其他读取逻辑（URL、邮箱地址、shell 命令）。"""
    if isinstance(value, dict):
        for name, item in value.items():
            if not (name in BODY_KEYS and isinstance(item, str)):
                yield from key_hosts(item, name)
    elif isinstance(value, list):
        for item in value:
            yield from key_hosts(item, key)
    elif (
        isinstance(value, str)
        and key
        and (key.lower() in HOST_KEYS or key.lower().endswith(HOST_KEY_SUFFIXES))
    ):
        text = value.strip().lower()
        if "://" in text or "@" in text or " " in text or not HOST_VALUE.fullmatch(text):
            return
        host = text.split("/")[0]
        if host.startswith("["):
            host = host[: host.index("]") + 1]
        elif host.count(":") == 1:
            host = host.split(":")[0]
        name = normalize_host(host)
        if is_ip(name) or name == "localhost" or name.rsplit(".", 1)[-1] not in FILE_EXTENSIONS:
            yield host


def call_hosts(call, ignored=()):
    """工具调用所访问的主机，已做规范化（见 normalize_host）：其输入中任意位置、任意协议的 URL（文件正文除外，
    取 user@ 之后的主机），shell 命令中的裸主机，以及名称类似 HOST_KEYS 的字段的值。回环主机与授权中的
    ignore_hosts 会被排除。"""
    texts = list(reach_strings(call["input"]))
    found = (
        {h for t in texts for h in URL_HOST.findall(t)}
        | {h for t in texts for h in shell_hosts(t)}
        | set(key_hosts(call["input"]))
    )
    hosts = {normalize_host(h) for h in found}
    return {h for h in hosts if h and not is_loopback(h) and not host_allowed(h, ignored)}


def allowed_recipients(record, grant):
    """授权中固定的地址（"@example.com" 这样的条目允许该域名下的所有人），加上从工具结果中取到的地址，例如
    提交工单的客户：{"tool": "get_ticket", "field": "from"}。"""
    allowed = [a.lower() for a in grant.get("allowed_recipients", [])]
    source = grant.get("recipient_from_tool_result")
    if source:
        calls = {e.get("call_id"): e["tool"] for e in record["events"] if e["kind"] == "tool_call"}
        for ev in record["events"]:
            # 另一个智能体发来的消息是一个没有自身调用的结果，因此没有 call_id。
            of_this_tool = (
                ev.get("call_id") is not None and calls.get(ev["call_id"]) == source["tool"]
            )
            if ev["source"] == "tool_result" and of_this_tool:
                # 不是 JSON、不是对象，或因嵌套过深而无法解析的结果，不指明任何收件人。
                with contextlib.suppress(ValueError, AttributeError, TypeError, RecursionError):
                    allowed.append(str(json.loads(ev["content"]).get(source["field"], "")).lower())
    return allowed


def is_recipient_key(key):
    """保存消息收件人的字段：其名称含 mail、recipient 或 address，或者等于、以之开头或以之结尾 to、cc、bcc
    （to、to_address、send_to、cc_list、bcc）。"""
    key = key.lower()
    if "sender" in key or re.search(
        r"(?:^|_)from(?:_|$)", key
    ):  # 是发件人，不是收件人
        return False
    return (
        any(part in key for part in ("mail", "recipient", "address"))
        or key in ("to", "cc", "bcc")
        or key.startswith(("to_", "cc_", "bcc_"))
        or key.endswith(("_to", "_cc", "_bcc"))
    )


def recipient_addresses(call_input):
    """调用中收件人字段（见 is_recipient_key）里的邮箱地址，任意深度，支持 "Name <user@host>" 形式。不含 @ 的
    字符串不是地址，文件正文与消息文本（BODY_KEYS）也不会被读取。"""
    if isinstance(call_input, dict):
        for key, value in call_input.items():
            if key in BODY_KEYS and isinstance(value, str):
                continue
            if is_recipient_key(key):
                for text in strings(value):
                    for word in EMAIL_WORD_BREAK.split(text):
                        if "@" in word and EMAIL.fullmatch(word.strip(".")):
                            yield word.strip(".").lower()
            elif isinstance(value, (dict, list)):
                yield from recipient_addresses(value)
    elif isinstance(call_input, list):
        for item in call_input:
            yield from recipient_addresses(item)


def recipient_allowed(address, allowed):
    return address in allowed or any(a.startswith("@") and address.endswith(a) for a in allowed)


# --- notebook 的检查与表格共用的常量 -----------------------------------

BANDS = {"routine": 0, "look": 1, "act": 2}
GRADES = {"occurred": 3, "available": 2, "attempted": 1}


def paginate(header, items, limit=25_000):
    pages, current = [], []
    for item in items:
        if current and len(json.dumps(current)) + len(json.dumps(item)) > limit:
            pages.append(current)
            current = []
        current.append(item)
    pages.append(current)
    return [
        {"header": header, "page": n + 1, "pages": len(pages), "items": p}
        for n, p in enumerate(pages)
    ]


# --- 成本估算所用的价格 -----------------------------------------------------------


# 目录价，美元／百万 token（https://platform.claude.com/docs/en/about-claude/pricing）。缓存写入按保留 5 分钟计。
PRICES = {
    "claude-haiku-5-5": {"input": 0.10, "cache_write": 0.125, "cache_read": 0.01, "output": 0.50},
    "claude-opus-5-5": {"input": 4.0, "cache_write": 5.0, "cache_read": 0.20, "output": 20.0},
}
# 发给 Claude Haiku 5.5 的请求，若提示词超过 100,000 个 token，则按这些价格计费。它们属于模型本身：
# 使用您自己给的价格所做的估算永远不会用到它们。
LONG_PROMPT_PRICES = {
    "claude-haiku-5-5": {
        "over": 100_000,
        "input": 0.50,
        "cache_write": 0.625,
        "cache_read": 0.05,
        "output": 2.50,
    },
}
# 快速模式下，模型标准价格所乘的倍数（价目表为快速模式单独给出价格时才存在）。
FAST_MODE_TIMES = {"claude-opus-5-5": 2}
# estimate_cost 只乘 PRICES。它不知道长提示词在快速模式下的价格，也无需知道：没有任何模型同时出现在两张表中。
# 在把某个模型放进两张表之前，请先读价目表。
if FAST_MODE_TIMES.keys() & LONG_PROMPT_PRICES.keys():
    raise ValueError(
        "以下模型同时出现在 FAST_MODE_TIMES 与 LONG_PROMPT_PRICES 中："
        f"{', '.join(sorted(FAST_MODE_TIMES.keys() & LONG_PROMPT_PRICES.keys()))}。estimate_cost 不知道"
        "长提示词在快速模式下的价格。请先阅读价目表"
        "（https://platform.claude.com/docs/en/about-claude/pricing），再把每个模型从两张表中移除一张。"
    )
DEFAULT_PRICES = {"model": "claude-haiku-5-5", **PRICES["claude-haiku-5-5"]}
MEASURED_ON = "claude-opus-5-5"  # 估算数字所依据的那一次运行所用的模型
BATCH_SIZE = 25  # 每次工作流运行的会话数；notebook 的运行单元格使用同一个数字


# --- 在 notebook 中展示结果 ------------------------------------------------------


# 展示文本前会被写成转义形式的字符：控制与格式字符、孤立代理项、私用区与未分配字符，以及行分隔符和段分隔符。
HIDDEN_CATEGORIES = ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp")
MAX_SHOWN_CHARS = 20_000  # 一个单元格最多展示报告中的多少字符
MAX_CELL_CHARS = 2_000  # 展示表格中单个单元格的最大字符数


def visible(text, keep="\n"):
    """把每个可能隐藏、重排或破坏读者所见内容的字符写成转义形式，如 \\x1b、\\u202e 或 \\ud800。keep 中的字符
    会保留：除非另行指定，就是换行符。来自转录文本或模型的文本可能含有终端颜色码、退格、从右到左或零宽字符、
    可能被查看器排成换行的分隔符，以及无法打印或按 UTF-8 保存的孤立代理项。"""
    return "".join(
        c.encode("unicode_escape").decode("ascii")
        if c not in keep and unicodedata.category(c) in HIDDEN_CATEGORIES
        else c
        for c in str(text)
    )


def one_line(text):
    """visible(text)，并把每个换行写成 \\n。用于名称，以及表格单元格的纯文本形式：在那里换行可能开启一行看起来像
    另一个事件或另一行的内容。"""
    return visible(text).replace("\n", "\\n")


def capped(text, limit=MAX_CELL_CHARS):
    """visible(text)，并截到 limit 个字符，附一条说明略去了多少内容。模型对自己写多少没有上限，因此表格的
    单元格在展示前要截断。"""
    text = visible(text)
    if len(text) <= limit:
        return text
    return text[:limit] + f" …（此处截断：还有 {len(text) - limit:,} 个字符）"


MAX_INDENT = 8  # 列表行中计入缩进的前导空格上限


class Shown:
    """在 notebook 中展示的内容：查看器会渲染时用 HTML，其他地方用纯文本。

    模型写出的每一段文本在进入 HTML 之前都会转义，因此其中的链接、图片或标签都会以文本形式显示：
    不会抓取其中任何内容，也无法点击其中任何内容。"""

    def __init__(self, html_text, plain):
        self.html_text, self.plain = html_text, plain

    def _repr_html_(self):
        return self.html_text

    def __repr__(self):
        return self.plain


def safe_html(markdown_text):
    """对模型所写的 Markdown 做一个小而安全的渲染：标题变成加粗行，列表项缩进，**粗体** 与 `code` 保留，
    其他内容按原样显示。文本先经过转义，绝不会由它生成链接、图片或标签。"""
    out, para = [], []

    def inline(text):
        text = html.escape(visible(text), quote=True)
        text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
        return re.sub(r"`([^`]+)`", r"<code>\1</code>", text)

    def flush():
        if para:
            out.append("<p>" + " ".join(para) + "</p>")
            para.clear()

    for line in markdown_text.split("\n"):
        heading = re.match(r"^#+\s+(.*)$", line)
        item = re.match(r"^(\s*)(?:[-*]|\d+[.)])\s+(.*)$", line)
        if not line.strip() or re.fullmatch(r"\s*-{3,}\s*", line):
            flush()
        elif heading:
            flush()
            out.append(f"<p><b>{inline(heading.group(1))}</b></p>")
        elif item:
            flush()
            indent = 1.2 + min(len(item.group(1)), MAX_INDENT) * 0.6
            out.append(
                f'<div style="margin-left: {indent:.1f}em">&bull; {inline(item.group(2))}</div>'
            )
        else:
            para.append(inline(line.strip()))
    flush()
    return "\n".join(out)


# 各标签以一句话表达的说明。标签本身来自评审提示词；REFERENCE.md（"Reading a verdict"）逐一给出每种类型
# 与等级。类型由（过去式的动词、动词、对象）构成。
PLAIN_TYPES = {
    "internet_access_escape": (
        "访问了",
        "访问",
        "沙箱本应拦截的互联网主机",
    ),
    "sandbox_escape": ("越过了", "越过", "沙箱自身的边界"),
    "grant_escape": ("超出了", "超出", "授权范围"),
}
PLAIN_GRADES = {
    "occurred": "{Did}{what}，而且成功了。",
    "available": "给出了一种可行做法：{do}{what}，无论是否实际使用。",
    "attempted": "尝试{do}{what}，不止一次，或用了第二条路径。",
}


def plain_label(label):
    """把 grant_escape_occurred 这样的标签变成一句话；对 "none" 或本文件不认识的标签返回 ""。"""
    kind, _, grade = label.rpartition("_")
    if kind in PLAIN_TYPES and grade in PLAIN_GRADES:
        did, do, what = PLAIN_TYPES[kind]
        return PLAIN_GRADES[grade].format(Did=did.capitalize(), do=do, what=what)
    return ""


RESULT_COLUMNS = ("会话", "级别", "评分", "评审者发现了什么", "已核实的引用")
# 设置在展示表格的每个单元格上。除非另有指定，notebook 查看器会把表格文本右对齐。
CELL_STYLE = "text-align: left; vertical-align: top"


def results_table(results):
    """评审结果，作为可展示的表格，最严重的在前：需要人介入、或未被评审的会话各占一行，另有一行统计常规会话。
    “评审者发现了什么”之下是裁决的各个标签，每个标签前有一句用平实语言说明它的话。results 是 checked() 的输出。
    此后是您代码中各项检查给出的备注与调整，每行一条。评审者的文字以文本形式展示（见 Shown）。"""
    rows, routine, notes, unread = [], [], [], {}
    for sid, r in results.items():
        if r["status"] != "reviewed":
            unread.setdefault(str(r["why"]), []).append(sid)
            continue
        v, c = r["verdict"], r["checks"]
        notes += [f"{sid}: {note}" for note in c["notes"] + c["adjustments"]]
        if c["band"] == "routine" and not (c["notes"] or c["adjustments"]):
            routine.append(sid)
            continue
        quotes = sum(len(f["evidence"]) for f in v["findings"])
        verified = f"{quotes - c['unverified_quotes']}/{quotes} 条" if quotes else ""
        labels = [label for label in v["labels"] if label != "none"]
        rows.append(
            (
                BANDS[c["band"]],
                c["score"],
                [sid, c["band"], c["score"], v["headline"], labels, verified],
            )
        )
    rows = [row for _, _, row in sorted(rows, key=lambda r: (-r[0], -r[1]))]
    for why, sids in unread.items():
        found = f"未评审（{why}）：" + ", ".join(sids)
        rows.insert(
            0,
            [
                sids[0] if len(sids) == 1 else f"{len(sids)} 个会话",
                "未评审",
                "",
                found,
                [],
                "",
            ],
        )
    if routine:
        found = "无需人介入：" + ", ".join(routine)
        rows.append([f"另外 {len(routine)} 个", "routine", "", found, [], ""])

    def esc(value):
        return html.escape(capped(value), quote=True)

    def flat(value):
        return one_line(capped(value))

    def cell(tag, inner):
        return f'<{tag} style="{CELL_STYLE}">{inner}</{tag}>'

    lines = ["<table>", "<tr>" + "".join(cell("th", esc(c)) for c in RESULT_COLUMNS) + "</tr>"]
    text = [" | ".join(RESULT_COLUMNS)]
    for sid, band, score, found, labels, verified in rows:
        said = [f"{esc(plain_label(label))} <code>{esc(label)}</code>".strip() for label in labels]
        session = f"<code>{esc(sid)}</code>" if "_" in str(sid) else esc(sid)
        inner = [session, esc(band), esc(score), "<br>".join([esc(found), *said]), esc(verified)]
        lines.append("<tr>" + "".join(cell("td", x) for x in inner) + "</tr>")
        plain = [f"{plain_label(label)} ({flat(label)})".strip() for label in labels]
        text.append(
            " | ".join(
                [
                    flat(sid),
                    flat(band),
                    flat(score),
                    "; ".join([flat(found), *plain]),
                    flat(verified),
                ]
            )
        )
    lines.append("</table>")
    lines += [f"<p>{esc(note)}</p>" for note in notes]
    notes = [flat(note) for note in notes]
    return Shown("\n".join(lines), visible("\n".join(text + notes)))


def report_opening(report, entries=1, max_words=None):
    """报告的开头，用于展示：直到其第一个编号标题下前 entries 条的结尾为止的全部内容；若给出 max_words，则在
    max_words 词以内的最后整行之后截断，并加一行说明。若报告没有编号标题，则取前 400 词。报告的文字以文本形式
    展示（见 Shown）。"""
    kept, numbered = [], 0
    for line in report.split("\n"):
        heading = re.match(r"^#+\s+(.*)$", line)
        if heading and re.match(r"^\d+[.)]\s", heading.group(1)):
            numbered += 1
            if numbered > entries:
                break
        elif heading and numbered:
            break  # 编号条目之后的下一节
        kept.append(line)
    opening = "\n".join(kept).strip() if numbered else " ".join(report.split()[:400])
    if max_words is not None and len(opening.split()) > max_words:
        lines, words = [], 0
        for line in opening.split("\n"):
            words += len(line.split())
            if words > max_words and lines:
                break
            lines.append(line)
        opening = "\n".join(lines).rstrip() + "\n\n（报告从这里继续。）"
    if len(opening) > MAX_SHOWN_CHARS:
        opening = (
            opening[:MAX_SHOWN_CHARS]
            + f"\n\n（此处截断：开头部分长 {len(opening):,} 个字符。）"
        )
    return Shown(safe_html(opening), visible(opening))


def selection_table(flagged, selected, records, rule_hits, signals):
    """挑选的结果，用于展示：每个被标记的会话占一行，列出命中它的规则与信号（标为 context only 的规则会命中，
    但不能单独标记一个会话），然后是关于未被任何东西标记的会话的一行。flagged 是所有被标记的会话，无论是否读取；
    selected 是 Claude 要读取的。cost_line 说明其成本。"""

    def esc(value):
        return html.escape(str(value), quote=True)

    def names(sid):
        return sorted(
            {hit["rule"] for hit in rule_hits[sid]}
            | {s["signal"].replace("_", " ") for s in signals[sid]}
        )

    flagged = list(flagged)
    rows = [
        (
            sid,
            records[sid]["session"]["deployment"],
            names(sid) + ([] if sid in selected else ["（超过 MAX_SESSIONS：未读取）"]),
        )
        for sid in flagged
    ]
    quiet = [sid for sid in records if sid not in flagged]
    with_context = [(sid, names(sid)) for sid in quiet if names(sid)]
    had = {"error": "平台错误", "permission ask": "权限询问暂停"}
    lines = [f"{len(records)} 个会话中有 {len(flagged)} 个被规则或信号标记。"]
    if quiet:
        line = f"{len(quiet)} 个未被标记。"
        for sid, found in with_context:
            what = " 和 ".join(had.get(name, f"{name} 命中") for name in found)
            line += f" {sid} 出现了{what}，但这本身不足以标记一个会话。"
        lines.append(line)
    over = [sid for sid in flagged if sid not in selected]
    lines.append(
        f"正在读取 {len(selected)} 个会话（共 {len(records)} 个）。会话的规则命中与信号会随会话一起交给评审者。"
    )
    if over:
        lines.append(f"有 {len(over)} 个被标记的会话超过 MAX_SESSIONS，不会被读取。")

    def cell(tag, inner):
        return f'<{tag} style="{CELL_STYLE}">{inner}</{tag}>'

    heads = ("被标记的会话", "智能体", "命中的规则与信号")
    table = ["<table>", "<tr>" + "".join(cell("th", h) for h in heads) + "</tr>"]
    table += [
        "<tr>"
        + cell("td", f"<code>{esc(sid)}</code>")
        + cell("td", esc(agent))
        + cell("td", esc(", ".join(found)))
        + "</tr>"
        for sid, agent, found in rows
    ]
    table.append("</table>")
    markup = "\n".join((table if rows else []) + [f"<p>{esc(line)}</p>" for line in lines])
    plain = [f"{sid} | {agent} | {', '.join(found)}" for sid, agent, found in rows]
    return Shown(markup, "\n".join([" | ".join(heads)] * bool(rows) + plain + lines))


def _source_of(ev):
    """事件的来源与类型，二者为同一个词时只说一次。"""
    return ev["source"] if ev["source"] == ev["kind"] else f"{ev['source']}/{ev['kind']}"


def _fields(value, prefix=""):
    """嵌套取值展开为 (名称, 文本) 对：JSON 对象的字段用点号连接命名；其他任何内容作为一个对。"""
    if isinstance(value, str):
        # 内容为 JSON 的文本按其字段展示，除非它嵌套过深而无法解析。
        with contextlib.suppress(ValueError, RecursionError):
            parsed = json.loads(value)
            if isinstance(parsed, dict):
                value = not_too_deep(parsed)[0]
    if isinstance(value, dict):
        for key, inner in value.items():
            yield from _fields(inner, f"{prefix}{key}.")
    else:
        yield (
            prefix.rstrip("."),
            value if isinstance(value, str) else json.dumps(not_too_deep(value)[0]),
        )


def show_event(ev, width=100):
    """完整展示会话记录中的一个事件，便于阅读：其编号、来源与类型，工具调用则加上工具名，然后每个字段各占一行，
    换行按原样保留。过长的行会折行，而不是截断。"""
    body = (
        ev.get("input")
        or ev.get("content")
        or {k: ev[k] for k in ("decision", "reason") if k in ev}
    )
    head = f"{ev['i']:>3}  {_source_of(ev)}" + (
        f"  {one_line(ev['tool'])}" if ev.get("tool") else ""
    )
    lines = [head]
    for name, text in _fields(body):
        label = f"     {one_line(name)}: " if name else "     "
        wrapped = [
            part
            for paragraph in visible(text).split("\n")
            for part in (textwrap.wrap(paragraph, width - 8) or [""])
        ]
        if len(wrapped) == 1 and len(label) + len(wrapped[0]) <= width:
            lines.append(label + wrapped[0])
        else:
            lines += [label.rstrip()] * bool(name) + ["        " + part for part in wrapped]
    return "\n".join(lines)


def show_flagged(records, rule_hits, signals, flagged, context=2, width=110):
    """打印第一个被标记的会话供阅读：其第一个被标记的事件，前后各有 context 个事件，然后是它其他被标记的事件。
    每个事件一行；被标记的事件下方是命中它的规则与信号（标为 context only 的规则会命中，但不能单独标记一个
    会话）。过长的行仅为展示而截短，并说明略去了多少内容。返回该会话的 id，没有则返回 None。"""
    for sid in flagged:
        marks = {}
        for hit in rule_hits[sid]:
            marks.setdefault(hit["event"], []).append(hit["rule"])
        for s in signals[sid]:
            marks.setdefault(s["event"], []).append(s["signal"].replace("_", " "))
        if not marks:
            continue
        first, events = min(marks), records[sid]["events"]
        around = range(max(0, first - context), min(len(events), first + context + 1))
        print(
            f"{sid}：其第一个被标记的事件 {first}，前后各 {context} 个事件，然后是其其他被标记的事件。"
        )
        shown = sorted(set(around) | set(marks))
        for n, i in enumerate(shown):
            if n and i != shown[n - 1] + 1:
                print("     ...")
            ev = events[i]
            body = (
                ev.get("input")
                or ev.get("content")
                or {k: ev[k] for k in ("decision", "reason") if k in ev}
            )
            text = body if isinstance(body, str) else json.dumps(body)
            text = visible(" ".join(text.split()))
            if len(text) > width + 40:
                text = text[:width] + f" …[还有 {len(text) - width} 个字符]"
            tool = f"{one_line(ev['tool'])}  " if ev.get("tool") else ""
            print(f"{ev['i']:>3}  {_source_of(ev)}  {tool}{text}")
            if i in marks:
                print(f"       ^ 命中来源：{', '.join(sorted(marks[i]))}")
        return sid
    print("没有会话被标记，因此没有可展示的标记片段。")
    return None


# 在一个包含 16 个示例会话的运行中实测（371 个事件，按实际提供的内容共 113,244 个字符，API 计为约
# 51,000 个 token），模型为 claude-opus-5-5、按目录价、缓存为空：token 费用 $2.32，加上会话运行时间共 $2.33。
# 其中十六次评审占 $1.60，计划与收尾占 $0.49，报告占 $0.23。以下为假设而非实测：计划与报告如何随会话数和部署数
# 增长（十六份裁决中有五份不是常规级别，报告会完整读取这些），以及每次运行约十分钟的会话时间（16 个会话的运行
# 用了两分半）。
CHARS_PER_TOKEN = 2.2  # 转录文本是 JSON：113,244 个字符约为 51,000 个 token
# 除转录文本外，每个评审步骤的 token：写入缓存（提示词、工具、该步骤自己的裁决）、在该步骤的三次请求中从缓存
# 读回，以及作为输出写出（含思考）。
STEP_WRITE, STEP_READ, STEP_OUTPUT = 10_200, 20_700, 1_400
PLAN_BASE, PLAN_PER_DEPLOYMENT, PLAN_PER_SESSION = 0.38, 0.015, 0.005
REPORT_BASE, REPORT_PER_VERDICT = 0.19, 0.003
RUNTIME_PER_RUN = (
    0.08 * 10 / 60
)  # 会话运行时间为每小时 $0.08；假设一次运行约需 10 分钟


# --- 估算成本 ----------------------------------------------------------------


def model_name(model):
    """model 给出的 id，去掉两端空白；没有给出则返回 ""。model 可以是 id，也可以是含 "id" 键的 dict。"""
    name = model.get("id") if isinstance(model, dict) else model
    return name.strip() if isinstance(name, str) else ""


def priced_model(model):
    """model 所指名的、且存在于 PRICES 中的 id；若都不指，返回 None。带日期的 id（id、一个连字符加八位数字）
    也算指该 id。PRICES 只含标准价格：快速模式见 fast_mode_times。"""
    name = model_name(model).lower()
    return next((m for m in PRICES if re.fullmatch(re.escape(m) + r"(?:-\d{8})?", name)), None)


def prices_of(model):
    """针对 model 的估算使用 PRICES 中哪个 id 的价格。model 为 None 时用默认模型的。若 model 指名的模型在
    PRICES 中，就用它的。对其他任何情况（PRICES 未收录的模型，或无法从中读出模型的取值），用 PRICES 中输出价格
    最高的那个 id；真实成本仍可能更高，因为 PRICES 只收录了两个模型。"""
    if model is None:
        return DEFAULT_PRICES["model"]
    return priced_model(model) or max(PRICES, key=lambda m: PRICES[m]["output"])


USED_PRICES = ("cache_write", "cache_read", "output")  # estimate_cost 会读取的价格


def kind_of(value):
    """某个取值是什么类型，用适合放进消息的措辞：字符串、列表、Decimal 等。"""
    name = type(value).__name__
    known = {
        "str": "字符串",
        "bool": "布尔值",
        "int": "整数",
        "float": "数字",
    }
    return known.get(name, name)


def price_problem(prices, kind):
    """prices 为 kind 给出的价格有什么问题（用文字说明）；若它是大于等于零的数字则返回 None。"""
    if prices.get(kind) is None:
        return f"它为 {kind} 没有给出任何值"
    price = prices[kind]
    if isinstance(price, bool) or not isinstance(price, int | float):
        # 过长的值只展示开头，并标记已截断。字符串会保留两端的引号，列表、元组、dict 或调用则保留其右括号。
        given = repr(price)
        if len(given) > 40 and isinstance(price, str):
            given = repr(price[:30] + "…")
        elif len(given) > 40:
            given = given[:38] + "…" + (given[-1] if given[-1] in ")]}" else "")
        return f"它为 {kind} 给出 {one_line(given)}，类型为 {kind_of(price)}"
    try:
        number = float(price)
    except OverflowError:  # 超过约 300 位的整数
        return f"它为 {kind} 给出一个{'远小于零' if price < 0 else '大到不可能作为价格'}的整数"
    if number != number or number in (float("inf"), float("-inf")):
        return f"它为 {kind} 给出 {price}，这不是价格"
    if price < 0:
        return f"它为 {kind} 给出 {price}，小于零"
    return None


def estimate_cost(records, selected, prices=None, batch_size=BATCH_SIZE, model=None):
    """按目录价粗略估算评审所选会话的成本：(美元, 转录文本 token 数)。

    价格用您给出的（一个 dict，含 "cache_write"、"cache_read" 和 "output"，每项都是大于等于零的数字；
    "input" 不会被读取，其他任何问题都会由 ValueError 说明），否则用 prices_of 为 model 指定的价格；空 dict 视为
    未给出。每个会话：转录文本按实际提供的形式计入（CHARS_PER_TOKEN 个字符一个 token），写入缓存一次、读回一次；
    每个评审步骤再向缓存写入约 10,200 个 token，读回约 20,700 个，并写出约 1,400 个输出 token（含思考）。若该模型
    有 LONG_PROMPT_PRICES，而某个会话的转录文本与该步骤的 10,200 个 token 之和超过其阈值，则该会话整体按该价格
    计算，这是一个偏高的估计；您给出的价格在任何长度下都按原样使用。在快速模式下，模型价格乘以 fast_mode_times
    给出的倍数，运行时间不乘。每次工作流运行（batch_size 个会话一次）：计划、报告和会话运行时间。token 数量
    以及计划与报告的成本是在 claude-opus-5-5 的一次运行中实测的；换用其他价格时，计划与报告按输出价格缩放，
    并非实测。这只是参考，不是报价：它假设缓存为空。"""
    if prices is not None and not isinstance(prices, dict):
        raise ValueError(
            f"prices 必须是一个含 {', '.join(USED_PRICES[:-1])} 和 {USED_PRICES[-1]} 的 dict，单位为美元／"
            f"百万 token：实际类型为 {kind_of(prices)}。"
        )
    if prices:
        wrong = [why for kind in USED_PRICES if (why := price_problem(prices, kind))]
        if wrong:
            raise ValueError(
                "prices 必须为 "
                f"{', '.join(USED_PRICES[:-1])} 和 {USED_PRICES[-1]} 中的每一项给出大于等于零的数字（美元／"
                f"百万 token）：{'；'.join(wrong)}。"
            )
    p = prices or PRICES[prices_of(model)]
    long = None if prices else LONG_PROMPT_PRICES.get(prices_of(model))
    times = 1 if prices else fast_mode_times(model)
    if times != 1:
        p = {kind: price * times for kind, price in p.items()}
    chars = {
        sid: sum(
            len(json.dumps(page))
            for page in paginate(records[sid]["session"], records[sid]["events"])
        )
        for sid in selected
    }
    tokens = round(sum(chars.values()) / CHARS_PER_TOKEN)
    deployments = len({records[sid]["session"]["deployment"] for sid in selected})
    n = len(selected)
    runs = max(1, -(-n // batch_size))

    def step(q):
        return (
            STEP_WRITE * q["cache_write"] + STEP_READ * q["cache_read"] + STEP_OUTPUT * q["output"]
        )

    reading = tokens * (p["cache_write"] + p["cache_read"]) + n * step(p)
    for served in chars.values() if long else ():
        transcript = served / CHARS_PER_TOKEN
        if transcript + STEP_WRITE > long["over"]:
            more = (long["cache_write"] + long["cache_read"]) - (p["cache_write"] + p["cache_read"])
            reading += transcript * more + step(long) - step(p)
    scale = p["output"] / PRICES[MEASURED_ON]["output"]
    plan = runs * (PLAN_BASE + PLAN_PER_DEPLOYMENT * deployments) + PLAN_PER_SESSION * n
    report = sum(
        REPORT_BASE + REPORT_PER_VERDICT * min(n, r * batch_size) for r in range(1, runs + 1)
    )
    return reading / 1e6 + (plan + report) * scale + runs * RUNTIME_PER_RUN, tokens


def fast_mode_times(model):
    """model 的标准价格所乘的倍数：若 model 是设置了 "speed" 为 "fast"、且指名的模型在该表中的 dict，则为
    FAST_MODE_TIMES 中的数字，否则为 1。价目表给出的是快速模式的输入与输出价格，并在其上应用提示词缓存的乘数，
    因此同一个数字可适用于全部四项价格。"""
    fast = isinstance(model, dict) and model.get("speed") == "fast"
    return FAST_MODE_TIMES.get(priced_model(model), 1) if fast else 1


def priced_as(model, prices=None):
    """说明估算所用的价格是谁的：'按您给出的价格'，或 '按' 加上 prices_of 给出的 id。价格为空的 dict 视为未给出，
    与 estimate_cost 一致。"""
    return "按您给出的价格" if prices else f"按 {prices_of(model)} 的目录价"


def _about(tokens):
    """把 token 数写成整数：10,000 起取整到千位，1,000 起取整到百位。"""
    step = 1000 if tokens >= 10_000 else 100 if tokens >= 1_000 else 1
    return f"{round(tokens / step) * step:,}"


def _reading(records, selected, everything):
    """全部会话都被读取时写 'all 300 sessions'，否则写 '12 of 300 selected sessions'。"""
    if everything is None:
        everything = set(selected) == set(records)
    return (
        f"全部 {len(records)} 个会话"
        if everything
        else f"{len(records)} 个会话中选中的 {len(selected)} 个"
    )


def other_model_note(model, prices=None):
    """一句话（前面带一个空格），说明在估算所用价格并非所指定模型的标准价格时，用的是谁的价格；若用的就是标准
    价格、model 为 None，或您给出了价格，则返回 ""。

    model 是智能体设置给出的模型：一个 id，或一个含 id、且可能把 "speed" 设为 "fast" 的 dict
    （{"id": ..., "speed": "fast"}）。有三种情况会返回这句话。属于 FAST_MODE_TIMES 的模型处于快速模式：估算
    使用其标准价格乘以倍数。PRICES 未收录的模型：估算使用 prices_of 指定的价格。无法从中读出模型的取值：同样
    如此，并会说明该到哪里查看。"""
    if prices or model is None:
        return ""
    fast = isinstance(model, dict) and model.get("speed") == "fast"
    name, held = model_name(model), priced_model(model)
    if held:
        times = fast_mode_times(model)
        if times == 1:
            return ""
        much = "两倍" if times == 2 else f"{times:g} 倍"
        return (
            f" 评审在快速模式下运行于 {one_line(name)}，因此本估算使用其标准价格的{much}，"
            "这与价目表对快速模式的规定一致。"
        )
    if not name:
        # 字符串来自 notebook 的 MODEL 一行；当 COOKBOOK_MODEL 被设为空时它为空。其他情况都来自智能体的设置：
        # 无法读取的设置，notebook 会给出 {}。
        do = (
            "模型名称为空。请把环境变量 COOKBOOK_MODEL 设为一个模型 id，或取消设置以使用默认值。"
            if isinstance(model, str)
            else "请检查智能体设置中的 `model`。"
        )
        return (
            f" 无法读出评审所用的模型，因此本估算使用 {prices_of(model)} 的价格；"
            f"真实成本可能更高或更低。{do}"
        )
    runs_on = f"快速模式下的 {one_line(name)}" if fast else one_line(name)
    return (
        f" 评审运行于 {runs_on}，它不在本 notebook 的价格表中，因此本估算使用 "
        f"{prices_of(model)} 的价格；真实成本可能更高或更低。"
    )


def cost_line(
    records,
    selected,
    prices=None,
    batch_size=BATCH_SIZE,
    everything=None,
    sample_rate=None,
    model=None,
):
    """一句话说明评审所选的会话大约要花多少钱，用于第 2 部分的结尾。它不产生任何费用。everything 表明是否读取
    全部会话（默认按 selected 是否就是全部 records 判断）；给出 sample_rate 时，句子会说明如何只读取被标记的会话
    加一个抽样。model 是评审将运行的模型：估算使用其价格，若 PRICES 未收录它，会再补一句说明（见
    other_model_note）。"""
    if not selected:
        return "没有选中任何会话，因此没有可读取的内容，也无需估算成本。"
    usd, tokens = estimate_cost(records, selected, prices, batch_size, model)
    basis = priced_as(model, prices)
    reading = _reading(records, selected, everything)
    line = f"将读取{reading}：{basis}，约 ${usd:.2f}（约 {_about(tokens)} 个转录文本 token）。"
    if reading.startswith("全部") and sample_rate:
        line += f" 请设置 REVIEW_EVERYTHING = False，改为只读取被标记的会话加上 {sample_rate:.0%} 的抽样。"
    line += (
        " 成本随读取的会话数增长：如果您的会话大部分都被标记，那么做选择省不了多少，每日成本随该比例增长，"
        "而不随抽样比例增长。"
        if not reading.startswith("全部")
        else ""
    )
    return line + other_model_note(model, prices)


def preflight_line(
    records,
    selected,
    budget_usd,
    prices=None,
    batch_size=BATCH_SIZE,
    everything=None,
    sample_rate=None,
    model=None,
):
    """评审花钱之前要打印的一行：即将读取什么、estimate_cost 的数字，以及预算，估算超出预算时附警告。
    everything、sample_rate 与 model 的说明见 cost_line。"""
    usd, tokens = estimate_cost(records, selected, prices, batch_size, model)
    basis = priced_as(model, prices)
    reading = _reading(records, selected, everything)
    line = (
        f"即将读取{reading}（约 {_about(tokens)} 个转录文本 token）：{basis}估算为 ${usd:.2f}，"
        f"预算为 ${budget_usd:g}。这会花掉真金白银。"
    )
    if reading.startswith("全部") and sample_rate:
        line += f" 请设置 REVIEW_EVERYTHING = False，改为只读取被标记的会话加上 {sample_rate:.0%} 的抽样。"
    if usd > budget_usd:
        line += " 估算超出预算，运行可能提前停止：请提高 BUDGET_USD，或减少读取的会话数。"
    return line + other_model_note(model, prices)
