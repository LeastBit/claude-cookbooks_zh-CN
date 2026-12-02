"""CMA_dreaming_with_a_dynamic_workflow.ipynb 的辅助函数：把一个会话导出成 transcript 文件、
跟随一个会话直到它的工作流运行结束、根据运行的报告和平台的 thread 记录统计分析了多少内容、
衡量运行与消息所要求的内容在哪里出现差异、计价、保存运行的记录、删除组织者留下的占位文件并做清理。
会话列表、上传、工具列表、环境、agents.create 与 sessions.create 调用以及描述这项工作的消息都在
notebook 中；消息的模板和各智能体的提示词在 example_data/memory_distill/prompts/ 下。"""

import contextlib
import difflib
import itertools
import json
import os
import re
import stat
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import anthropic

# --- Transcript 文件 ---------------------------------------------------------------------------

# 构成一份 transcript 的事件类型。状态变化、usage span 和思考标记都不包含在内。
CONVERSATION_EVENTS = {
    "user.message",
    "agent.message",
    "agent.tool_use",
    "agent.tool_result",
    "agent.custom_tool_use",
    "user.custom_tool_result",
    "agent.mcp_tool_use",
    "agent.mcp_tool_result",
    "agent.thread_message_sent",
    "agent.thread_message_received",
    "session.thread_created",
    "session.error",
}
DROPPED_FIELDS = {"processed_at", "evaluation"}  # 与智能体做过什么、看到什么无关
TRANSCRIPT_SUFFIXES = {".json", ".jsonl", ".md", ".txt", ".log"}
MAX_FILES_PER_SESSION = 500  # 平台对单个会话中文件资源数量的上限


def compact_events(events):
    """属于某个 thread 的 transcript 的事件，以普通 dict 表示。每个保留下来的事件都保留其内容；
    只丢弃 processed_at、evaluation 以及为空的字段。"""
    kept = []
    for event in events:
        ev = event if isinstance(event, dict) else event.model_dump(mode="json")
        if ev.get("type") in CONVERSATION_EVENTS:
            kept.append({k: v for k, v in ev.items() if k not in DROPPED_FIELDS and v is not None})
    return kept


def export_session(client, session_id, compact=True):
    """一个 Managed Agents 会话的纯 JSON 表示：会话本身、它运行的智能体，以及每个 thread 按顺序排列的
    对话事件（状态、usage 和思考类事件被去掉；compact=False 保留 API 返回的每一个事件）。顶层结构
    log_format、session、agent 和 threads 与 agent 安全审查 cookbook 的导出所用的结构一致。"""
    sessions = client.beta.sessions
    session = sessions.retrieve(session_id)
    keep = compact_events if compact else (lambda evs: [e.model_dump(mode="json") for e in evs])
    threads = {t.id: t for t in sessions.threads.list(session_id)}
    exported = [
        {
            "id": t.id,
            "parent_thread_id": t.parent_thread_id,
            "agent_name": getattr(t.agent, "name", None) or getattr(t.agent, "type", "agent"),
            "events": keep(sessions.threads.events.list(t.id, session_id=session_id)),
        }
        for t in threads.values()
    ]
    if not any(t["parent_thread_id"] is None for t in exported):
        # 列表中没有主 thread：用会话自身的事件列表来代替。
        events = keep(sessions.events.list(session_id, order="asc"))
        exported.insert(
            0,
            {
                "id": "primary",
                "parent_thread_id": None,
                "agent_name": session.agent.name,
                "events": events,
            },
        )
    return {
        "log_format": "managed_agents_export",
        "session": session.model_dump(
            mode="json", include={"id", "title", "status", "created_at", "updated_at"}
        ),
        "agent": session.agent.model_dump(
            mode="json", include={"id", "version", "name", "description", "model"}
        ),
        "threads": exported,
    }


# 从会话中取来的内容都不能冒充 transcript 文件里的标签：与标签同一行的值会被压成一行，而以标签样子
# 开头的正文行会缩进一个空格（文件开头会说明这一点）。
_TEXT_LABEL = re.compile(
    r"(SESSION |NOTE ABOUT THIS FILE:|=== |USER:|AGENT:|TOOL CALL |TOOL RESULT \(|THREAD MESSAGE |EVENT )"
)
_INDENTED_LABEL = re.compile(r" " + _TEXT_LABEL.pattern)
INDENTED_LINE_NOTE = (
    "NOTE ABOUT THIS FILE: 以标签的样子开头、并以一个空格缩进的一行，属于它上方正文的一部分，"
    "而不是标签。"
)
# 在 ensure_ascii=False 下，json.dumps 会让这些换行码点保持原样（U+0085、U+2028、U+2029）；
# 转义之后，写成一行的 JSON 值对任何读者都还是一行。
_JSON_LINE_BREAKS = {0x85: "\\u0085", 0x2028: "\\u2028", 0x2029: "\\u2029"}


def _compact_json(value):
    """把 value 写成一行 JSON。"""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).translate(_JSON_LINE_BREAKS)


def _event_type(ev):
    """事件的类型，用点号写法；别的导出器给出的下划线类型（"agent_tool_use"）返回点号写法
    （"agent.tool_use"）。"""
    kind = str(ev.get("type") or "")
    if "." in kind or "_" not in kind:
        return kind
    return kind.replace("_", ".", 1)


def _body(text):
    # splitlines 也会在 \r、\v、\f、U+0085、U+2028、U+2029 以及读者可能当作换行的其他码点处断开，
    # 因此这些字符之后出现的标签同样会被缩进；每个都写回成 \n。
    return "\n".join(
        " " + line if _TEXT_LABEL.match(line) else line for line in (text.splitlines() or [""])
    )


def _one_line(value):
    """用于标签行的值：把文本中每一段连续空白压成一个空格，这样从 transcript 取来的内容就不会在标签
    内部另起一行。"""
    return " ".join(str(value).split())


def _tool_label(ev):
    """工具调用在文本标签中的名字：MCP 工具写成 server/name。"""
    name = _one_line(ev.get("name") or "") or "unknown tool"
    server = _one_line(ev.get("mcp_server_name") or ev.get("server_name") or "")
    return f"{server}/{name}" if server else name


def _blocks_text(content):
    """消息内容或工具结果内容的文本。字符串原样返回，None 返回 ""。单个块或列表则给出其中每个字符串或
    文本块的文本、文本文档的标题与数据、检索结果的标题、来源与文本，其他条目写成一行的 JSON，最后用
    换行连接。"""
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        content = [content]
    if not isinstance(content, list):
        return "" if content is None else _compact_json(content)
    parts = []
    for block in content:
        kind = block.get("type", "text") if isinstance(block, dict) else None
        source = block.get("source") if isinstance(block, dict) else None
        if isinstance(block, str):
            parts.append(block)
        elif kind == "text" and isinstance(block.get("text"), str):
            parts.append(block["text"])
        elif (
            kind == "document"
            and isinstance(source, dict)
            and source.get("type") == "text"
            and isinstance(source.get("data"), str)
        ):
            title = block.get("title")
            parts.append((f"[document: {title}]\n" if title else "") + source["data"])
        elif kind == "search_result":
            inner = _blocks_text(block.get("content"))
            head = " ".join(str(block[k]) for k in ("title", "source") if block.get(k))
            parts.append((f"[search result: {head}]\n" if head else "") + inner)
        else:
            parts.append(_compact_json(block))
    return "\n".join(parts)


def render_text(export):
    """把一个会话的导出（export_session 返回的 dict）写成其 transcript 文件的纯文本：一行说明会话，
    每个 thread 一个标题，每个事件一个带标签的块，之间用空行分隔。没有自己标签的事件，把其余字段写成
    一行 JSON。文本按原样写出，只是各种换行都会被换成换行符，而一行如果会被读成标签，就缩进一个空格。"""
    session = export.get("session") if isinstance(export.get("session"), dict) else {}
    agent = export.get("agent") if isinstance(export.get("agent"), dict) else {}
    about = "; ".join(
        f"{label} {value}"
        for label, value in (
            ("agent", agent.get("name")),
            ("created", session.get("created_at")),
        )
        if value
    )
    title = _one_line(session.get("title") or "")
    out = [
        f"SESSION {_one_line(session.get('id') or '?')}: {title}".rstrip()
        + (f" ({_one_line(about)})" if about else "")
    ]
    if export.get("export_note"):
        out.append(f"NOTE ABOUT THIS FILE: {_one_line(export['export_note'])}")
    threads = export.get("threads")
    for thread in threads if isinstance(threads, list) else []:
        thread = thread if isinstance(thread, dict) else {}
        tid = _one_line(thread.get("id") or "")
        tid = "" if tid in ("", "primary") else f" {tid}"
        header = "primary thread" if thread.get("parent_thread_id") is None else "sub-thread"
        agent_name = _one_line(thread.get("agent_name") or "") or "agent"
        out.append(f"=== {header}{tid}: {agent_name} ===")
        names = {}  # 工具调用 id：工具名，用于给结果打标签
        events = thread.get("events")
        for ev in events if isinstance(events, list) else []:
            if not isinstance(ev, dict):
                out.append(f"EVENT {_compact_json(ev)}")
                continue
            kind = _one_line(_event_type(ev))
            if kind == "user.message":
                out.append("USER:\n" + _body(_blocks_text(ev.get("content"))))
            elif kind == "agent.message":
                out.append("AGENT:\n" + _body(_blocks_text(ev.get("content"))))
            elif kind.endswith("tool_use"):
                name = _tool_label(ev)
                if ev.get("id") is not None:
                    names[str(ev["id"])] = name
                fields = ev.get("input")
                if isinstance(fields, dict):
                    body = "\n".join(
                        f"{k}:\n{v}"
                        if isinstance(v, str) and "\n" in v
                        else f"{k}: {v if isinstance(v, str) else _compact_json(v)}"
                        for k, v in fields.items()
                    )
                else:
                    body = _blocks_text(fields)
                out.append(f"TOOL CALL {name}:\n{_body(body)}")
            elif kind.endswith("tool_result"):
                ref = (
                    ev.get("tool_use_id")
                    or ev.get("mcp_tool_use_id")
                    or ev.get("custom_tool_use_id")
                )
                name = names.get(str(ref), "unknown tool") if ref is not None else "unknown tool"
                flag = " [error]" if ev.get("is_error") else ""
                out.append(
                    f"TOOL RESULT ({name}){flag}:\n" + _body(_blocks_text(ev.get("content")))
                )
            elif kind == "agent.thread_message_received":
                who = (
                    ev.get("from_agent_name")
                    or ev.get("from_display_name")
                    or ev.get("from_session_thread_id")
                )
                label = (
                    f"THREAD MESSAGE RECEIVED from {_one_line(who)}"
                    if who
                    else "THREAD MESSAGE RECEIVED"
                )
                out.append(f"{label}:\n" + _body(_blocks_text(ev.get("content"))))
            elif kind == "agent.thread_message_sent":
                who = (
                    ev.get("to_agent_name")
                    or ev.get("to_display_name")
                    or ev.get("to_session_thread_id")
                )
                label = f"THREAD MESSAGE SENT to {_one_line(who)}" if who else "THREAD MESSAGE SENT"
                out.append(f"{label}:\n" + _body(_blocks_text(ev.get("content"))))
            else:
                rest = {k: v for k, v in ev.items() if k not in ("type", "id")}
                out.append(f"EVENT {kind}: {_compact_json(rest)}" if rest else f"EVENT {kind}")
    text = "\n\n".join(out) + "\n"
    if any(_INDENTED_LABEL.match(line) for line in text.splitlines()):
        out.insert(1, INDENTED_LINE_NOTE)
        text = "\n\n".join(out) + "\n"
    return text


@dataclass
class TranscriptFile:
    path: Path
    name: str  # 智能体看到的文件名
    size: int  # 字节数


# transcript 的文件名会作为挂载路径的一部分写进发给主智能体的消息，所以只接受朴素的名称：ASCII 字母、
# 数字、"."、"_" 和 "-"，且以字母、数字或 "_" 开头。
SAFE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*")
NAME_RULE = 'ASCII 字母、数字、"."、"_" 和 "-"，且以字母、数字或 "_" 开头'


def some_names(names, most=5):
    """最多列出 most 个名字（带引号），之后写 "and N more"。"""
    shown = ", ".join(map(repr, names[:most]))
    return shown + (f"，另有 {len(names) - most} 个" if len(names) > most else "")


def transcript_files(folder):
    """(files, skipped)：文件夹中直接包含的 transcript 文件，按名称排序（每个非空的 .json、.jsonl、
    .md、.txt 或 .log 文件），以及被跳过的项和原因。若有 transcript 文件的名称不朴素（违反 NAME_RULE），
    抛出 ValueError 并逐一列出：名称会写进主智能体读到的消息，所以应重命名这样的文件，而不是让它被
    悄悄跳过。"""
    files, skipped, unsafe = [], [], []
    for p in sorted(Path(folder).iterdir()):
        if p.is_dir():
            skipped.append((p.name, "是一个文件夹"))
        elif p.suffix.lower() not in TRANSCRIPT_SUFFIXES:
            skipped.append((p.name, f"不是 {' '.join(sorted(TRANSCRIPT_SUFFIXES))} 之一"))
        elif not SAFE_NAME.fullmatch(p.name):
            unsafe.append(p.name)
        elif p.stat().st_size == 0:
            skipped.append((p.name, "空文件"))
        else:
            files.append(TranscriptFile(p, p.name, p.stat().st_size))
    if unsafe:
        raise ValueError(
            f"请重命名 {display_path(folder)} 下的 {len(unsafe)} 个 transcript 文件："
            f"{some_names(unsafe)}。transcript 的文件名会写进主智能体读到的消息，"
            f"所以它只能使用 {NAME_RULE}。"
        )
    return files, skipped


@dataclass
class Uploaded:
    file_id: str
    name: str
    mount_path: (
        str  # 与在会话 resources 中给出的一致；沙箱在 /mnt/session/uploads 下看到它
    )
    size: int


def sandbox_path(mount_path):
    """具有该 mount_path 的文件资源在会话沙箱中出现在哪里。"""
    return "/mnt/session/uploads" + mount_path


def delete_uploads(client, uploaded):
    """删除已上传的那些 transcript 副本。删不掉的那个会打印出来并保留。"""
    for u in uploaded:
        remove(
            f"删除文件 {u.file_id}（{u.name}）",
            client.files.delete,
            u.file_id,
            later=f"client.files.delete({u.file_id!r})",
        )


# --- 记录文件夹 -------------------------------------------------------------------------


def private_dir(path):
    """创建一个只有您能读的文件夹（以及所有缺失的上级目录），模式 0o700，并返回它。已存在的文件夹保持
    其原有模式。"""
    path = Path(path)
    for folder in reversed([p for p in (path, *path.parents) if not p.exists()]):
        folder.mkdir(mode=0o700, exist_ok=True)
        os.chmod(folder, 0o700)  # mkdir 的 mode 会被 umask 过滤
    return path


def private_write(path, text):
    """写一个只有您能读的文件，模式 0o600；如果是新文件，则私下创建其文件夹。路径上若是符号链接则不会
    跟随，若文件不属于您则不会写入：两种情况都抛出 ValueError。"""
    path = Path(path)
    private_dir(path.parent)
    flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags, 0o600)
    except OSError as why:
        if os.path.islink(path):
            raise ValueError(f"{path} 是一个链接；请删除它或改用别的文件夹。") from why
        raise
    found = os.fstat(fd)
    if not stat.S_ISREG(found.st_mode) or (hasattr(os, "getuid") and os.getuid() != found.st_uid):
        os.close(fd)
        raise ValueError(f"{path} 不是您的文件；请删除它或改用别的文件夹。")
    if hasattr(os, "fchmod"):
        os.fchmod(fd, 0o600)
    os.ftruncate(fd, 0)
    with os.fdopen(fd, "w", encoding="utf-8", errors="backslashreplace") as handle:
        handle.write(text)


def records_root():
    """运行记录所在的文件夹：设置了 COOKBOOK_RECORDS_DIR 就用它，否则用系统临时目录下属于您的一个
    文件夹（Linux 上为 /tmp/memory_distill-<uid>/runs），多数系统重启时会清空该目录。无论哪种情况，
    它都应位于任何仓库之外。临时文件夹以模式 0o700 创建（若原本更宽松则改回该模式）；如果该路径上
    已存在文件、链接或别人的文件夹，ValueError 会提示您设置 COOKBOOK_RECORDS_DIR（若文件或链接是您的，
    也可以删除它）。"""
    configured = os.getenv("COOKBOOK_RECORDS_DIR")
    if configured:
        return Path(configured)
    uid = os.getuid() if hasattr(os, "getuid") else os.getlogin()
    root = Path(tempfile.gettempdir()) / f"memory_distill-{uid}"
    if not os.path.lexists(root):
        root.mkdir(mode=0o700)
    found = root.lstat()  # 路径本身：如果有人在此放置链接，不会跟随
    mine = not hasattr(os, "getuid") or found.st_uid == os.getuid()
    if not stat.S_ISDIR(found.st_mode) or not mine:
        raise ValueError(
            f"{root} 已存在，但不是您拥有的文件夹（它是文件、链接或"
            "别人的文件夹）。请把 COOKBOOK_RECORDS_DIR 设为属于您的私有文件夹，"
            "若文件或链接是您的，也可以删除它。"
        )
    if hasattr(os, "getuid") and found.st_mode & 0o077:
        os.chmod(root, 0o700)  # POSIX：保持文件夹私有
    return root / "runs"


def new_run_dir():
    """records_root() 下为本次运行的记录新建的时间戳文件夹（尚未创建）。"""
    return records_root() / datetime.now(UTC).strftime("%Y-%m-%dT%H-%M-%SZ")


def display_path(path):
    """打印时使用的路径：在您的主目录下时写成 ~/...，在系统临时目录下时写全路径（记录默认所在的位置；
    在 Linux 和 macOS 上该路径不含您的名字），其他情况只写最后两级，这样在服务器上运行时不会打印出
    服务器的路径。"""
    path = Path(path)
    try:
        return "~/" + str(path.relative_to(Path.home()))
    except ValueError:
        pass
    if path.is_relative_to(tempfile.gettempdir()):
        return str(path)
    return str(Path("...") / Path(*path.parts[-2:]))


# --- 记忆存储 ----------------------------------------------------------------------------------


def fill(template, **values):
    """把提示词模板中每个 {name} 占位符一次性地替换为其值。只替换指定名称的占位符，因此模板中其他地方
    的 JSON 花括号得以保留（str.format 做不到这一点），而值内部形似占位符的字符串也保持原样。"""
    return re.sub(
        r"\{(\w+)\}",
        lambda m: str(values[m.group(1)]) if m.group(1) in values else m.group(0),
        template,
    )


def list_memories(client, store_id, path_prefix="/"):
    """某个存储中 path_prefix 下的所有记忆，不含内容，按服务器给出的顺序。"""
    listing = client.beta.memory_stores.memories.list(store_id, path_prefix=path_prefix, limit=100)
    return [m for m in listing if getattr(m, "type", "memory") == "memory"]


def memory_text(client, store_id, path):
    """存储中 path 处记忆文件的内容（没有该文件时返回 ""）。"""
    folder = path.rpartition("/")[0] + "/"  # 列表接口接受以 "/" 结尾的文件夹前缀
    for m in list_memories(client, store_id, path_prefix=folder):
        if m.path == path:
            full = client.beta.memory_stores.memories.retrieve(
                m.id, memory_store_id=store_id, view="full"
            )
            return full.content or ""
    return ""


def download_store(client, store_id, out_dir):
    """把存储中的每条记忆写入 out_dir，每个记忆按其路径对应一个文件，并返回这些路径。若某记忆的路径会
    落到 out_dir 之外，则打印并跳过它。"""
    out_dir = private_dir(out_dir).resolve()
    written = []
    for m in list_memories(client, store_id):
        target = (out_dir / m.path.lstrip("/")).resolve()
        if out_dir not in target.parents:
            print(f"已跳过 {m.path}：它会被写到 {out_dir.name}/ 之外")
            continue
        full = client.beta.memory_stores.memories.retrieve(
            m.id, memory_store_id=store_id, view="full"
        )
        private_write(target, full.content or "")
        written.append(target)
    return written


def written_by_session(client, store_id, session_id, limit=2000):
    """某个存储中由给定会话写入的记忆版本，最新的在前（最多 limit 条）：即其智能体通过该存储的挂载点
    所做的每一次创建、修改或删除。"""
    listing = client.beta.memory_stores.memory_versions.list(
        store_id, session_id=session_id, limit=100
    )
    return list(itertools.islice(listing, limit))


# --- 价格与估算 ------------------------------------------------------------------------


# 按标价计算的每百万 token 美元价格，来自 https://platform.claude.com/docs/en/about-claude/pricing。
# cache_write 是 5 分钟档的价格；1 小时的缓存写入价格是输入价格的两倍。价格会变化：在依赖某个数字
# 之前请先查看该页面。这些价格用于估算；一次运行实际花了多少，从平台读取。
PRICES = {
    "claude-opus-5-5": {"input": 4.00, "cache_write": 5.00, "cache_read": 0.20, "output": 20.00},
    "claude-sonnet-5-5": {"input": 2.00, "cache_write": 2.50, "cache_read": 0.10, "output": 10.00},
    "claude-haiku-5-5": {"input": 0.10, "cache_write": 0.125, "cache_read": 0.01, "output": 0.50},
}
# 提示词超过 100,000 token 的 Claude Haiku 5.5 请求按下列价格计费（同一页面的“Long context
# pricing”）。若某个分析器的 transcript 会把它的上下文推过该规模，估算就按这组价格计算它。
LONG_PROMPT_PRICES = {
    "claude-haiku-5-5": {
        "over": 100_000,
        "input": 0.50,
        "cache_write": 0.625,
        "cache_read": 0.05,
        "output": 2.50,
    }
}
DEFAULT_PRICED_AS = "claude-opus-5-5"
SESSION_HOUR_USD = 0.08  # 会话运行时间，每小时


# 估算对一个分析器的工作所做的假设：粗略数字，曾针对本 notebook 示例数据（十一个文件）的一次运行校准
# 后取整。分析器会读取到目前为止写下的记忆，也会回读自己写的内容，所以它们的大部分 token 都是缓存读取；
# 它们还要思考，这算作输出。运行结束后 notebook 会把这次运行的实际用量打印在估算旁边，方便您按自己的
# transcript 调整这些参数。
CHARS_PER_TOKEN = 3.0  # 粗略估计：transcript 主要是代码和工具输出
# 一个分析器发出的模型请求数：读页面、grep、写入与回读。
REQUESTS_PER_ANALYZER = 24
# 每个请求都会带的系统提示词、工具定义和任务。
ANALYZER_FIXED_TOKENS = 8_000
# 一个分析器读取的已有记忆与工具输出的 token 数，以及它写入的 token 数（含思考），以其 transcript
# token 数的比例表示。
MEMORY_READ_SHARE = 1.5
OUTPUT_SHARE = 1.2
MIN_OUTPUT_TOKENS = 5_000
LEAD_TOKENS = {
    "cache_write": 20_000,
    "cache_read": 60_000,
    "output": 4_000,
}  # 写入并观察一次运行
# 组织者会读整个存储，并写出大致与存储容量相同的 token（重写和思考）。存储的规模由 transcript 推算
# （记忆大约是其 token 数的五分之一）。基于对示例的一次运行校准；与其余参数一样是粗略值；由多次运行
# 积累起来的存储会比一次运行的 transcript 更大。
STORE_SHARE = 0.2
# 它随存储增长的上下文会被写进缓存若干次，
ORGANIZER_CACHE_WRITES = 3
# 并在它几十次工具调用中的每一次都从缓存重新读取。
ORGANIZER_READ_PASSES = 40
ORGANIZER_MIN_TOKENS = 20_000


def prices_of(model, prompt_tokens=0):
    """(prices, note)：某个模型在此提示词规模下的标价，或 DEFAULT_PRICED_AS 的价格并附一条说明。"""
    long_prices = LONG_PROMPT_PRICES.get(model)
    if long_prices and prompt_tokens > long_prices["over"]:
        return long_prices, ""
    if model in PRICES:
        return PRICES[model], ""
    return PRICES[DEFAULT_PRICED_AS], (
        f"{model} 在 memory_distill_utils.PRICES 中没有价格，因此估算改用 {DEFAULT_PRICED_AS} 的 "
        "价格，结果可能不准。"
    )


def dollars(tokens, prices):
    """{input, cache_write, cache_write_1h, cache_read, output} 各项 token 数的标价。"""
    usd_amount = sum(
        tokens.get(k, 0) * prices[k] for k in ("input", "cache_write", "cache_read", "output")
    )
    usd_amount += tokens.get("cache_write_1h", 0) * prices["input"] * 2
    return usd_amount / 1e6


def usd(amount):
    """用于打印的美元金额，例如 $1,234.56。"""
    return f"${amount:,.2f}"


def plural(count, word, many=None):
    """'1 file'、'2 files'：数量加上单词的单数或复数形式（复数用 many，或 word + 's'）。"""
    return f"{count:,} {word if count == 1 else (many or word + 's')}"


def analyzer_tokens(size_bytes):
    """估算为这么大的 transcript 上的一个分析器假定的 token 数。transcript、它读取的记忆以及它写出的
    内容各进入上下文一次（缓存写入）；之后每个请求都重新读取到目前为止的上下文（缓存读取），平均按
    最终上下文的一半计。"""
    transcript = size_bytes / CHARS_PER_TOKEN
    context = ANALYZER_FIXED_TOKENS + transcript * (1 + MEMORY_READ_SHARE)
    output = max(MIN_OUTPUT_TOKENS, transcript * OUTPUT_SHARE)
    return {
        "cache_write": context + output,
        "cache_read": REQUESTS_PER_ANALYZER * (context + output) / 2,
        "output": output,
    }


def organizer_tokens(total_transcript_bytes):
    """组织者那一遍的粗略 token 数：它读取的存储、重复若干遍，以及重写。"""
    store = max(ORGANIZER_MIN_TOKENS, int(total_transcript_bytes / CHARS_PER_TOKEN * STORE_SHARE))
    return {
        "cache_write": store * ORGANIZER_CACHE_WRITES,
        "cache_read": store * ORGANIZER_READ_PASSES,
        "output": store,
    }


def estimate_cost(files, analyzer_model, lead_model, organizer_model=None):
    """(usd, lines)：对这些 transcript 文件做一次运行的粗略标价估算，以及解释它的若干行：各分析器、
    主智能体，以及在给出 organizer_model 时组织者那一遍的开销。它由文件大小和上面的假设推算，而不是
    对您的数据实测。没有文件时返回 (0.0, ["0 个 transcript：没有可估算的内容。"])。"""
    if not files:
        return 0.0, ["0 个 transcript：没有可估算的内容。"]
    notes, per_file = [], []
    for f in files:
        tokens = analyzer_tokens(f.size)
        prices, note = prices_of(analyzer_model, prompt_tokens=tokens["cache_write"])
        notes.append(note)
        per_file.append(dollars(tokens, prices))
    analyzers = sum(per_file)
    lead_prices, note = prices_of(lead_model)
    notes.append(note)
    lead = dollars(LEAD_TOKENS, lead_prices)
    size = sum(f.size for f in files)
    organizer, organizer_part = 0.0, ""
    if organizer_model:
        organizer_prices, note = prices_of(organizer_model)
        notes.append(note)
        organizer = dollars(organizer_tokens(size), organizer_prices)
        organizer_part = f"，组织者 {organizer_model} {usd(organizer)}"
    total = analyzers + lead + organizer
    lines = [
        f"{len(files)} 个 transcript，共 {size / 1024:,.0f} KB "
        f"（约 {round(size / CHARS_PER_TOKEN, -3 if size / CHARS_PER_TOKEN >= 10_000 else 0):,.0f} token）。",
        f"估算标价 {usd(total)}：分析器 {analyzer_model} {usd(analyzers)}（最贵的文件 "
        f"{usd(max(per_file, default=0))}），主智能体 {lead_model} {usd(lead)}{organizer_part}。"
        f"会话运行时间另计，每小时 {usd(SESSION_HOUR_USD)}。",
    ]
    lines += sorted({n for n in notes if n})
    return total, lines


def usage_tokens(usage):
    """把一个 thread 或会话的 usage 对象转为 token 计数：input、cache_write（5 分钟）、
    cache_write_1h、cache_read 和 output。"""
    counts = {"input": 0, "cache_write": 0, "cache_write_1h": 0, "cache_read": 0, "output": 0}
    if usage is None:
        return counts
    u = usage if isinstance(usage, dict) else usage.model_dump(mode="json")
    counts["input"] = int(u.get("input_tokens") or 0)
    counts["cache_read"] = int(u.get("cache_read_input_tokens") or 0)
    counts["output"] = int(u.get("output_tokens") or 0)
    creation = u.get("cache_creation") if isinstance(u.get("cache_creation"), dict) else {}
    counts["cache_write_1h"] = int(creation.get("ephemeral_1h_input_tokens") or 0)
    five_minute = creation.get("ephemeral_5m_input_tokens")
    if five_minute is None:  # 旧结构：所有缓存写入只有一个总数
        five_minute = (u.get("cache_creation_input_tokens") or 0) - counts["cache_write_1h"]
    counts["cache_write"] = max(0, int(five_minute or 0))
    return counts


def model_id(model):
    """从智能体的 model 字段得到模型 id：平台返回的是一个带 id 的配置对象。"""
    return getattr(model, "id", model) if model else None


def thread_model(thread):
    """该 thread 的智能体快照所指明的模型 id，或 None。"""
    return model_id(getattr(thread.agent, "model", None))


def request_usages(export):
    """{thread id: [每个模型请求的 token 计数]}，来自会话导出的 span.model_request_end 事件；没有这类
    事件的 thread 不包含在内。cache_write 把 5 分钟和 1 小时的缓存写入合在一起：这些事件不区分二者
    （thread 自己的汇总数据才区分）。"""
    per_thread = {}
    for thread in (export or {}).get("threads") or []:
        requests = []
        for event in thread.get("events") or []:
            if event.get("type") != "span.model_request_end":
                continue
            u = event.get("model_usage") or event.get("usage") or {}
            requests.append(
                {
                    "input": int(u.get("input_tokens") or 0),
                    "cache_write": int(u.get("cache_creation_input_tokens") or 0),
                    "cache_read": int(u.get("cache_read_input_tokens") or 0),
                    "output": int(u.get("output_tokens") or 0),
                }
            )
        if thread.get("id") and requests:
            per_thread[thread["id"]] = requests
    return per_thread


def priced_by_request(requests, model):
    """(usd, long_requests)：逐个请求计价，当某个请求的提示词（input + cache_write + cache_read）
    超过该模型的 "over" 阈值时用 LONG_PROMPT_PRICES，否则用 PRICES；long_requests 统计前者的个数。"""
    total, long_requests = 0.0, 0
    threshold = (LONG_PROMPT_PRICES.get(model) or {}).get("over")
    for r in requests:
        prompt = r["input"] + r["cache_write"] + r["cache_read"]
        if threshold is not None and prompt > threshold:
            long_requests += 1
        prices, _ = prices_of(model, prompt_tokens=prompt)
        total += dollars(r, prices)
    return total, long_requests


def requests_match_totals(requests, tokens):
    """当各请求的 token 之和等于该 thread 自己的汇总数据（input、全部缓存写入、缓存读取、output）时
    返回 True，即导出中包含该 thread 的 usage 所统计的每一个请求。"""
    sums = {
        k: sum(r[k] for r in requests) for k in ("input", "cache_write", "cache_read", "output")
    }
    return (
        sums["input"] == tokens["input"]
        and sums["cache_write"] == tokens["cache_write"] + tokens["cache_write_1h"]
        and sums["cache_read"] == tokens["cache_read"]
        and sums["output"] == tokens["output"]
    )


def usage_rows(threads, default_model, export=None):
    """每个 thread 一行：智能体名称、模型、状态、token 计数、平台自己的 list_cost（按公开标价计算的
    token 费用，按 thread 取整；在该 thread 至少空闲过一次之前为 None）以及 priced_usd，即同样这些
    token 按 PRICES 计算的价格，用于对照：当会话导出中有该 thread 的请求、且它们与汇总数据吻合时，
    逐个请求计价（priced_by_request），否则按其汇总数据按标准价格计价。priced_basis 说明用的是哪一种，
    requests 和 long_prompt_requests 则统计相应数量。没有指明模型时用 default_model。"""
    per_request = request_usages(export)
    rows = []
    for t in threads:
        model = thread_model(t) or default_model
        tokens = usage_tokens(t.usage)
        list_cost = getattr(t.usage, "list_cost", None) if t.usage else None
        requests = per_request.get(t.id)
        standard, _ = prices_of(model)
        if requests and requests_match_totals(requests, tokens):
            priced, long_requests = priced_by_request(requests, model)
            # 这些事件只有一个缓存写入总数；thread 的汇总数据说明了其中有多少是 1 小时写入，其价格是
            # 输入价格的两倍而不是 5 分钟写入的价格。这笔附加费用按标准价格加上（事件并未说明是哪些
            # 请求造成的），所以它是一个下界。
            priced += (
                tokens["cache_write_1h"] * (2 * standard["input"] - standard["cache_write"]) / 1e6
            )
            basis = "per request"
        else:
            priced, long_requests = dollars(tokens, standard), 0
            if export is None:
                basis = "totals: no session export"
            elif not requests:
                basis = "totals: no requests for this thread in the session export"
            else:
                basis = "totals: the export's requests do not add up to the thread's usage"
        rows.append(
            {
                "thread": t.id,
                "agent": getattr(t.agent, "name", None) or getattr(t.agent, "type", ""),
                "model": model,
                "status": t.status,
                "workflow_run_id": t.workflow_run_id,
                **tokens,
                "list_cost_usd": int(list_cost.amount) / 100 if list_cost else None,
                "priced_usd": priced,
                "priced_basis": basis,
                "requests": len(requests) if basis == "per request" else None,
                "long_prompt_requests": long_requests,
                "active_seconds": getattr(t.usage, "active_seconds", None) if t.usage else None,
            }
        )
    return rows


def not_yet_reported(n):
    """在平台列出的价格之后加上的说明，表示有 n 个 thread 尚无 list cost（n 为 0 时为空）。"""
    return f"（未计入 {n} 个尚未上报的 thread）" if n else ""


def usage_summary(rows):
    """对 usage_rows 的结果按智能体名称和总计汇总，返回可打印的行。"list" 是平台的数字，
    "priced" 是同样这些 token 按 PRICES 中价格计算的结果。最后一行说明有多少个模型请求按长提示词价格
    计价，以及（如果有）有多少个 thread 是按汇总数据计价的。"""
    lines, by_agent = [], {}
    for r in rows:
        a = by_agent.setdefault(
            r["agent"],
            {"threads": 0, "list": 0.0, "priced": 0.0, "out": 0, "in": 0, "unreported": 0},
        )
        a["threads"] += 1
        a["list"] += r["list_cost_usd"] or 0.0
        a["unreported"] += int(r["list_cost_usd"] is None)
        a["priced"] += r["priced_usd"]
        a["out"] += r["output"]
        a["in"] += r["input"] + r["cache_write"] + r["cache_write_1h"] + r["cache_read"]
    for name, a in by_agent.items():
        lines.append(
            f"{name:>20}：{a['threads']:>10} 个 thread，{a['in']:>12,} token 输入，"
            f"{a['out']:>10,} 输出，"
            f"平台计量为 {usd(a['list'])}{not_yet_reported(a['unreported'])}，"
            f"按本 notebook 的价格为 {usd(a['priced'])}"
        )
    total_list = sum((r["list_cost_usd"] or 0.0) for r in rows)
    unreported = sum(1 for r in rows if r["list_cost_usd"] is None)
    total_priced = sum(r["priced_usd"] for r in rows)
    requests = sum((r.get("requests") or 0) for r in rows)
    long_requests = sum((r.get("long_prompt_requests") or 0) for r in rows)
    from_totals = sum(1 for r in rows if r.get("priced_basis") != "per request")
    if rows and all(r.get("priced_basis") == "totals: no session export" for r in rows):
        basis = "没有会话导出，因此每个 thread 按其汇总数据按标准价格计价"
    elif from_totals == len(rows):
        basis = (
            "会话导出中没有匹配的逐请求 usage，因此每个 thread 按其汇总数据按标准价格计价"
        )
    else:
        basis = f"{requests} 个模型请求中有 {long_requests} 个按长上下文价格计价"
        if from_totals:
            basis += (
                f"；有 {from_totals} 个 thread 在会话导出中没有匹配的请求，"
                "按其汇总数据按标准价格计价"
            )
    lines.append(
        f"{'全部 thread':>20}：平台计量为 {usd(total_list)}{not_yet_reported(unreported)}，"
        f"按本 notebook 的价格为 {usd(total_priced)} "
        f"（仅 token 价格，不含会话运行时间；{basis}）"
    )
    return lines


# --- 跟随会话直到工作完成 -------------------------------------------------


@dataclass
class RunRecord:
    """事件流显示的一次工作流运行的情况。时间是从消息发出起的秒数。"""

    id: str
    name: str = ""
    description: str | None = None
    phases: dict = field(default_factory=dict)  # 阶段 id：阶段名，来自 workflow_run.created
    phase_log: list = field(default_factory=list)  # (秒数、"started" 或 "ended"、阶段名)
    result: dict | None = None  # 来自 workflow_run.status_ended
    threads: dict = field(
        default_factory=dict
    )  # thread id：{"agent": 名称, "started": 秒数, "ended": 秒数}
    errors: list = field(default_factory=list)


@dataclass
class Followed:
    """follow() 看到的情况：按 id 记录的每一次运行、它为何停止、智能体最后一条消息、耗时、被拒绝的
    工具确认，以及看到的会话错误。"""

    runs: dict = field(default_factory=dict)
    stop: str = ""
    request: str = ""  # 启动这项工作的用户消息，按会话记录的样子
    last_message: str = ""
    seconds: float = 0.0
    # 每个以 deny 回应的调用的 (thread id、工具名或事件 id)
    denied: list = field(default_factory=list)
    # 每个 session.error 的 (错误类型、消息)；服务器说明正在重试的那些记在 retried 中
    errors: list = field(default_factory=list)
    retried: list = field(default_factory=list)


STOP_REASONS = {
    "idle": "运行已结束，主智能体作了回复",
    "budget_reached": "会话达到了 BUDGET_USD 而停止；存储中保留的是在那之前写入的内容。要得到完整的运行，"
    '请调高 BUDGET_USD，并在"清理"之后从 "创建存储" 重新运行 dream',
    "retries_exhausted": "智能体这一轮在多次重试后失败；会话错误已在上方打印",
    "refusal": "模型拒绝了这个请求",
    "terminated": "会话已被终止；会话错误（如果有）已在上方打印",
    "timeout": '本 notebook 已停止等待；这次运行可能仍在进行（"清理"会停止它；若要等待更久，'
    '请调高 RUN_TIMEOUT_MINUTES 并从 "创建存储" 重新开始）',
}


def describe_stop(stop):
    """用文字说明 follow() 给出的停止代码。"""
    return STOP_REASONS.get(stop, stop)


def text_of(content):
    """消息内容块（对象或普通 dict）中的文本。"""
    parts = []
    for b in content or []:
        kind = b.get("type") if isinstance(b, dict) else getattr(b, "type", "")
        if kind == "text":
            parts.append(b.get("text", "") if isinstance(b, dict) else b.text)
    return "".join(parts)


def deny_event(event_id):
    """拒绝一个正在等待确认的工具调用的事件。"""
    return {
        "type": "user.tool_confirmation",
        "tool_use_id": event_id,
        "result": "deny",
        "deny_message": "本次运行无人值守；需要确认的调用都会被拒绝。",
    }


SILENT_STREAM_S = 15 * 60  # 连接在这么久内完全没有收到数据就重连


def follow(
    client, session_id, message=None, timeout_s=6 * 3600, quiet=False, on_event=None, out=None
):
    """把 message 作为用户消息发出（为 None 时表示调用方已经发过：先读取会话的事件列表），然后跟随
    事件流，按需重连，直到它看到启动的每一次工作流运行都已结束、且会话空闲且为 end_turn。除非 quiet，
    否则打印进度；拒绝等待确认的工具调用。返回一个 Followed，其 stop 为 "idle"、
    budget_reached、retries_exhausted、refusal、terminated 或 timeout（在 timeout_s 之后）。若
    on_event(event) 返回字符串，则以该字符串作为 stop 停止；传入自己的 Followed 作为 out，可在调用
    被中断时保留已看到的内容。"""
    events = client.beta.sessions.events
    out = Followed() if out is None else out
    seen, answered, pending = set(), set(), {}
    started = time.monotonic()
    last_retry = {"at": 0.0}
    deadline = started + timeout_s
    grace = {
        "until": None
    }  # 在没有打开的运行时进入 retries_exhausted 之后，为新一轮等待这么久

    def say(text):
        if not quiet:
            print(f"[{time.monotonic() - started:5.0f}s] {text}", flush=True)

    def now():
        return round(time.monotonic() - started)

    def run_of(ev):
        return out.runs.setdefault(ev.workflow_run_id, RunRecord(ev.workflow_run_id))

    def deny(event_id, thread_id, label):
        if event_id in answered:
            return
        try:
            events.send(session_id, events=[deny_event(event_id)])
        except anthropic.APIError as exc:
            # 400 可能意味着该调用自己的事件还没到达这条流（或它已经被回应过）；其他错误都是暂时的。
            # 这个 id 保持待处理状态，会在后续事件到来时再试。
            pending[event_id] = (thread_id, label)
            say(f"暂时无法拒绝 {label} 调用：{exc}")
        else:
            answered.add(event_id)
            pending.pop(event_id, None)
            out.denied.append((thread_id, label))

    def retry_pending():
        if pending and time.monotonic() - last_retry["at"] > 10:
            last_retry["at"] = time.monotonic()
            for event_id, (thread_id, label) in list(pending.items()):
                deny(event_id, thread_id, label)

    def handle(ev):
        if ev.id in seen:
            return None
        seen.add(ev.id)
        retry_pending()
        if on_event:
            stop = on_event(ev)
            if stop:
                return stop
        kind = ev.type
        if kind == "user.message" and not out.request:
            out.request = text_of(getattr(ev, "content", None))
        if kind == "workflow_run.created":
            run = run_of(ev)
            run.name, run.description = ev.name, ev.description
            run.phases = {p.id: p.name for p in ev.phases}
            say(f"运行已开始：{ev.name!r}，阶段 {list(run.phases.values())}")
        elif kind in ("workflow_run.phase_started", "workflow_run.phase_ended"):
            run = run_of(ev)
            name = run.phases.get(ev.workflow_run_phase_id, ev.workflow_run_phase_id)
            verb = kind.rsplit("_", 1)[1]
            run.phase_log.append((now(), verb, name))
            say(f"阶段 {verb}：{name}")
        elif kind == "workflow_run.status_ended":
            run = run_of(ev)
            run.result = ev.result.model_dump(mode="json")
            error = run.result.get("error") or {}
            detail = f"（{error.get('type')}：{error.get('message')}）" if error else ""
            say(f"运行已结束：{run.result.get('type')}{detail}")
        elif kind == "workflow_run.status_idle":
            say("运行已暂停；事件没有说明原因（会话达到预算上限是原因之一）")
        elif kind == "workflow_run.error":
            error = f"{ev.error.type}: {ev.error.message}"
            if ev.workflow_run_id:
                run_of(ev).errors.append(error)
            out.errors.append(("workflow_run.error", error))
            say(f"工作流错误：{error}")
        elif kind == "session.thread_created" and getattr(ev, "workflow_run_id", None):
            run = run_of(ev)
            run.threads[ev.session_thread_id] = {
                "agent": ev.agent_name,
                "started": now(),
                "ended": None,
            }
            counts = {}
            for t in run.threads.values():
                counts[t["agent"]] = counts.get(t["agent"], 0) + 1
            shown = "，".join(f"{n} {c} 个" for n, c in counts.items())
            say(f"thread 已启动：{ev.agent_name}（目前 {shown}）")
        elif kind in ("session.thread_status_idle", "session.thread_status_terminated"):
            thread_id = getattr(ev, "session_thread_id", None)
            stop_reason = getattr(ev, "stop_reason", None)
            if getattr(stop_reason, "type", None) == "requires_action":
                # 某个运行 thread 在等待确认：拒绝它；该 thread 尚未结束。
                for event_id in getattr(stop_reason, "event_ids", None) or []:
                    deny(event_id, thread_id, event_id)
            else:
                for run in out.runs.values():
                    if thread_id in run.threads and run.threads[thread_id]["ended"] is None:
                        run.threads[thread_id]["ended"] = now()
        elif kind in ("agent.tool_use", "agent.mcp_tool_use"):
            # 权限策略要求确认的工具会等待您的客户端；这次运行没人在看，所以该调用被拒绝。运行 thread
            # 中等待的调用也会出现在这条流上。
            if getattr(ev, "evaluated_permission", None) == "ask":
                deny(ev.id, getattr(ev, "session_thread_id", None), getattr(ev, "name", ev.id))
        elif kind == "agent.message":
            out.last_message = text_of(ev.content)
        elif kind == "session.error":
            error = getattr(ev, "error", None)
            entry = (getattr(error, "type", ""), getattr(error, "message", ""))
            retrying = getattr(getattr(error, "retry_status", None), "type", None) == "retrying"
            (out.retried if retrying else out.errors).append(entry)
            say(f"会话错误{'（服务器重试中）' if retrying else ''}：{entry[0]} {entry[1]}")
        elif kind == "session.status_running":
            grace["until"] = None  # 服务器又开始了新一轮
        elif kind == "session.status_idle":
            reason = getattr(ev.stop_reason, "type", None)
            open_runs = [r for r in out.runs.values() if r.result is None]
            if reason == "requires_action":
                # 拒绝仍然在等待的一切，以防它的 tool_use 事件被漏掉了。
                for event_id in getattr(ev.stop_reason, "event_ids", None) or []:
                    deny(event_id, None, event_id)
            elif reason == "budget_reached":
                return reason
            elif reason in ("end_turn", "refusal") and not open_runs:
                return "idle" if reason == "end_turn" else reason
            elif reason == "retries_exhausted" and not open_runs:
                # 服务器可能自己再起一轮（某次运行的结束没有被读到）；给它两分钟。
                grace["until"] = time.monotonic() + 120
            # 若仍有运行未结束，继续读取：运行结束时智能体会再得到一轮。
        elif kind in ("session.status_terminated", "session.deleted"):
            return "terminated"
        return None

    def finish(stop):
        out.stop, out.seconds = stop, time.monotonic() - started
        return out

    # 没有消息要发时，第一次连接从头读取会话的事件。
    sent, last_seen, failures = message is None, None, 0
    while time.monotonic() < deadline:
        fired = threading.Event()
        timer = None
        # 一直保持一条连接，直到工作完成。定时器会在截止时刻、宽限期结束时，或在拒绝失败半分钟后关闭
        # 它，以便重新尝试。读超时只用来处理超过一刻钟完全没有收到数据的连接。遇到断连、错误或该超时，
        # 就重连并从事件列表补上遗漏的内容。
        wake = min(deadline, grace["until"] or deadline)
        if pending:  # 拒绝失败：半分钟内重开连接再试一次
            wake = min(wake, time.monotonic() + 30)
        read_timeout = min(max(5.0, wake - time.monotonic()), SILENT_STREAM_S) + 5
        try:
            retry_pending()
            with events.stream(session_id, timeout=read_timeout) as stream:

                def cut(stream=stream, fired=fired):
                    fired.set()
                    with contextlib.suppress(Exception):
                        stream.close()

                timer = threading.Timer(max(0.0, wake - time.monotonic()), cut)
                timer.daemon = True
                timer.start()
                if sent:
                    # 补上断连期间到达的内容；handle() 会跳过已经见过的事件。
                    query = {"order": "asc"}
                    if last_seen is not None:
                        query["created_at_gte"] = last_seen - timedelta(minutes=1)
                    missed = events.list(session_id, **query)
                else:
                    content = [{"type": "text", "text": message}]
                    events.send(session_id, events=[{"type": "user.message", "content": content}])
                    sent, missed = True, []
                for ev in itertools.chain(missed, stream):
                    if getattr(ev, "processed_at", None):
                        last_seen = (
                            ev.processed_at
                            if last_seen is None
                            else max(last_seen, ev.processed_at)
                        )
                    stop = handle(ev)
                    if stop:
                        return finish(stop)
                    if time.monotonic() > deadline:
                        return finish("timeout")
                    # 一条保持打开却没有数据的连接，读超时不会很快切断它：当宽限期开始或拒绝失败时，
                    # 重开事件流，好让定时器覆盖到。
                    retry_by = time.monotonic() + 30 if pending else deadline
                    if min(grace["until"] or deadline, retry_by) < wake:
                        break
                failures = 0
        except Exception as exc:
            if not sent:
                raise
            timed_out = (
                "Timeout" in type(exc).__name__
            )  # 连接自身的读超时：现在就重连
            if not fired.is_set() and not timed_out:
                if isinstance(exc, (AttributeError, TypeError, KeyError, NameError)):
                    raise  # 这是程序缺陷，不是连接问题
                if isinstance(exc, anthropic.APIStatusError) and exc.status_code in (
                    400,
                    401,
                    403,
                    404,
                    422,
                ):
                    raise  # 重试也没用
                failures += 1
                say(f"流错误（{type(exc).__name__}）；正在重连")
                time.sleep(min(60, 2**failures))
        else:
            say("（流已关闭；正在重连）")
            time.sleep(1)
        finally:
            if timer is not None:
                timer.cancel()
        if grace["until"] is not None and time.monotonic() >= grace["until"]:
            return finish("retries_exhausted")
    return finish("timeout")


def waiting_confirmations(client, session_id):
    """会话正在等待确认的事件 id，取自它最近一次空闲事件，或 []。"""
    listing = client.beta.sessions.events.list(
        session_id, order="desc", types=["session.status_idle"], limit=1
    )
    for ev in listing:
        if getattr(ev.stop_reason, "type", None) == "requires_action":
            return list(getattr(ev.stop_reason, "event_ids", None) or [])
        break
    return []


def open_run_ids(client, session_id, followed=None):
    """会话中已创建但尚未结束的工作流运行的 id，由事件列表（运行的记录所在）重建，再加上 followed
    看到仍未结束的那些。"""
    events = client.beta.sessions.events
    created = {
        e.workflow_run_id
        for e in events.list(session_id, types=["workflow_run.created"], limit=100)
    }
    ended = {
        e.workflow_run_id
        for e in events.list(session_id, types=["workflow_run.status_ended"], limit=100)
    }
    seen_open = {rid for rid, r in (followed.runs.items() if followed else []) if r.result is None}
    return (created | seen_open) - ended


def stop_runs(client, session_id, followed=None, wait_s=180):
    """拒绝会话正在等待的任何确认；如果有工作流运行仍未结束（按服务器的事件，加上 followed 看到的），
    请智能体停止其运行，并最多等待 wait_s 秒让它们结束；然后若会话仍在运行则中断它，并拒绝仍在等待的
    一切。返回之后仍未结束的运行的 id。达到预算上限而空闲的会话无法接收消息，因此它的运行留给随后的
    删除或归档处理。"""
    sessions = client.beta.sessions
    for event_id in waiting_confirmations(client, session_id):
        with contextlib.suppress(anthropic.APIError):
            sessions.events.send(session_id, events=[deny_event(event_id)])
    open_runs = open_run_ids(client, session_id, followed)
    at_budget = followed is not None and followed.stop == "budget_reached"
    if open_runs and not at_budget:
        content = [
            {"type": "text", "text": "现在停止你所有的工作流运行，并结束本轮。"}
        ]
        try:
            sessions.events.send(session_id, events=[{"type": "user.message", "content": content}])
        except anthropic.BadRequestError as exc:
            print(
                f"无法请智能体停止它的运行（{exc}）；移除会话可能会结束它们，"
                "仍然未结束的运行列在下面。"
            )
        else:
            deadline = time.monotonic() + wait_s
            while open_runs and time.monotonic() < deadline:
                time.sleep(10)
                open_runs = open_run_ids(client, session_id)
    status = sessions.retrieve(session_id).status
    if status == "running":
        with contextlib.suppress(anthropic.APIError):
            sessions.events.send(session_id, events=[{"type": "user.interrupt"}])
        deadline = time.monotonic() + 60
        while status == "running" and time.monotonic() < deadline:
            time.sleep(3)
            status = sessions.retrieve(session_id).status
    for event_id in waiting_confirmations(client, session_id):
        with contextlib.suppress(anthropic.APIError):
            sessions.events.send(session_id, events=[deny_event(event_id)])
    return sorted(open_runs)


ASK_FOR_WORKFLOW = (
    "把你最近一次启动运行所用的工作流逐字打印出来，放在一个代码块中。不要再启动新的运行。"
)


def ask_for_workflow(client, session_id, timeout_s=900):
    """请智能体打印它启动运行所用的工作流；返回 (code、完整回复、follow() 看到的内容)。只在运行已结束、
    会话空闲之后发送。code 是回复中的第一个围栏代码块，没有则为 ""。这是智能体自己的叙述：平台不会
    返回它实际运行的程序。"""
    reply = follow(client, session_id, ASK_FOR_WORKFLOW, timeout_s=timeout_s, quiet=True)
    return extract_code_block(reply.last_message), reply.last_message, reply


FENCE = chr(96) * 3  # 三个反引号


def extract_code_block(text):
    """text 中第一个围栏代码块的内容，没有则返回空字符串。"""
    m = re.search(FENCE + r"[^\n]*\n(.*?)" + FENCE, text or "", flags=re.DOTALL)
    return m.group(1).strip() if m else ""


def extract_json_object(text):
    """text 中最后一个顶层 JSON 对象，已解析，或 None：即要求主智能体用其结束回复的那份报告。"""
    decoder, found, position = json.JSONDecoder(), None, 0
    text = text or ""
    while (start := text.find("{", position)) != -1:
        try:
            value, end = decoder.raw_decode(text, start)
        except json.JSONDecodeError:
            position = start + 1
            continue
        if isinstance(value, dict):
            found = value
        position = end
    return found


# --- 运行了什么：运行的 thread 与分析了什么 --------------------------------------------


def complete_threads(client, session_id, threads, followed):
    """会话的 thread，每个只出现一次，再加上事件流宣布但列表遗漏的运行 thread（按 id 获取）。列表包含
    已归档的 thread，所以按 id 获取通常并不需要。"""
    by_id = {}
    for t in threads:
        by_id.setdefault(t.id, t)
    announced = [tid for run in (followed.runs.values() if followed else []) for tid in run.threads]
    for thread_id in announced:
        if thread_id not in by_id:
            with contextlib.suppress(anthropic.APIError):
                by_id[thread_id] = client.beta.sessions.threads.retrieve(
                    thread_id, session_id=session_id
                )
    return sorted(by_id.values(), key=lambda t: t.created_at)


def thread_prompt(client, session_id, thread_id):
    """运行 thread 收到的提示词：它第一个 agent.thread_message_received 的文本（文档说明工作流的提示词
    以该事件到达，但不保证其措辞），没有则用它第一个 user.message 的文本。"""
    first_user = ""
    for ev in client.beta.sessions.threads.events.list(thread_id, session_id=session_id):
        if ev.type == "agent.thread_message_received":
            return text_of(ev.content)
        if ev.type == "user.message" and not first_user:
            first_user = text_of(ev.content)
    return first_user


def thread_prompts(client, session_id, threads):
    """一次运行的各 thread 的 {thread id: 提示词}。"""
    return {t.id: thread_prompt(client, session_id, t.id) for t in threads}


def squash(text):
    """把文本中连续的空白合并后的结果，用于忽略换行差异的比较。"""
    return " ".join((text or "").split())


def has_path(text, path):
    """text 中是否完整地含有这个路径，而不是作为更长路径的开头（x.json 出现在 x.jsonl 或 x.json.bak
    中）；路径后面紧跟句号或其他标点是可以的。"""
    return re.search(re.escape(path) + r"(?![\w-]|\.[\w-])", text) is not None


def ended_turns(export):
    """正常结束了一轮的 thread 的 id，来自会话导出：每个由 stop reason 为 end_turn 的
    session.thread_status_idle 事件指明的 thread。没有导出、或导出中没有任何 thread 状态事件时（精简
    导出）返回 None。"""
    if not export:
        return None
    ended, any_status_event = set(), False
    for thread in export.get("threads") or []:
        for event in thread.get("events") or []:
            if not str(event.get("type", "")).startswith("session.thread_status_"):
                continue
            any_status_event = True
            if event.get("type") != "session.thread_status_idle":
                continue
            if (event.get("stop_reason") or {}).get("type") == "end_turn":
                ended.add(event.get("session_thread_id") or thread.get("id"))
    # 精简导出（export_session 的默认值）不保留状态事件：无从判断。
    return ended if any_status_event else None


def agent_thread(threads, agent):
    """运行过该智能体的第一个 thread（按创建时间），或 None。"""
    found = [t for t in threads if agent is not None and getattr(t.agent, "id", None) == agent.id]
    return min(found, key=lambda t: as_datetime(t.created_at)) if found else None


def refused_calls(export):
    """会话导出中平台的权限策略直接拒绝（evaluated_permission 为 "deny"）的工具调用数；这样的调用会以
    错误形式到达智能体。"""
    count = 0
    for thread in (export or {}).get("threads") or []:
        for event in thread.get("events") or []:
            if event.get("evaluated_permission") == "deny":
                count += 1
    return count


def organizer_finished(threads, organizer, export=None):
    """当运行过组织者智能体的某个 thread 正常结束了它的一轮时返回 True：会话导出中有 end_turn
    （ended_turns），或在没有导出时，某个 thread 已不再运行。"""
    ended = ended_turns(export)
    for t in threads:
        if getattr(t.agent, "id", None) != getattr(organizer, "id", None):
            continue
        if (t.id in ended) if ended is not None else (t.status not in ("running", "rescheduling")):
            return True
    return False


def input_coverage(threads, analyzer, input_paths, prompts, followed=None, export=None):
    """{输入路径: thread id}，对每个输入，其完整路径出现在某个运行过分析器并正常结束一轮的运行 thread
    的第一条消息中（与 analyzer_threads 的判断相同）。结果为空可能意味着没有这样的 thread 正常结束，
    或它们的第一条消息（API 不保证其文本）没有提到任何文件。"""
    analyzer_id = getattr(analyzer, "id", None)
    ended = ended_turns(export)
    run_ids = set(followed.runs) if followed else None
    covered = {}
    for t in threads:
        if analyzer_id is None or getattr(t.agent, "id", None) != analyzer_id:
            continue
        if t.workflow_run_id is None or (run_ids is not None and t.workflow_run_id not in run_ids):
            continue
        if (t.id not in ended) if ended is not None else (t.status in ("running", "rescheduling")):
            continue
        text = squash(prompts.get(t.id, ""))
        for p in input_paths:
            if p not in covered and has_path(text, p):
                covered[p] = t.id
    return covered


def as_count(value):
    """把 JSON 报告中的计数转成 int：整数、无小数部分的浮点数或纯数字字符串；其他情况返回 None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def analyzer_threads(threads, analyzer, followed=None, export=None):
    """统计运行过分析器智能体的运行 thread；返回 (finished, started, by_export)。若导出中某 thread 有
    end_turn，就算它已完成（by_export 为 True）；没有导出时，若它已不再运行也算完成，但这是一个更弱的
    判断。给了 followed 时，只统计被跟随的那几次运行的 thread。这里不读取每个 thread 被要求做什么。"""
    analyzer_id = getattr(analyzer, "id", None)
    ended = ended_turns(export)
    run_ids = set(followed.runs) if followed else None
    finished = started = 0
    for t in threads:
        if analyzer_id is None or getattr(t.agent, "id", None) != analyzer_id:
            continue
        if t.workflow_run_id is None or (run_ids is not None and t.workflow_run_id not in run_ids):
            continue
        started += 1
        if ended is not None:
            finished += t.id in ended
        elif t.status not in ("running", "rescheduling"):
            finished += 1
    return finished, started, ended is not None


# --- Notebook 的杂项工作：数据文件、要更新的存储、指令、usage、工具集与环境 ------


def load_text(path):
    """数据文件的文本（UTF-8）。"""
    return Path(path).read_text(encoding="utf-8")


def load_prompts(folder):
    """folder 中的每个 .md 文件，以去掉扩展名的文件名为键，用 load_text 读取。"""
    return {p.stem: load_text(p) for p in Path(folder).iterdir() if p.suffix == ".md"}


def store_to_update(client, store_id, records):
    """一次运行将原地更新的已有存储；更新前先把它的文件按当前内容复制一份到 records/memory-before
    （事后可与它对比，或从中恢复某个文件）。"""
    store = client.beta.memory_stores.retrieve(store_id)
    saved = download_store(client, store.id, Path(records) / "memory-before")
    print(
        f"正在原地更新 {store.id}（{store.name}）；已先把 {len(saved)} 个文件保存到 "
        f"{display_path(Path(records) / 'memory-before')}"
    )
    return store


def print_usage(run, default_model, budget_usd, estimate=None):
    """打印本次运行按智能体分列的 usage（两种计价方式）、平台计量的会话总计、运行耗时，以及供对照的
    估算（未给出时，用已上传和已创建的内容重新计算）；并把 usage.json 写入运行的记录。没有任何 thread
    运行过时不打印任何内容。"""
    if not run.threads:
        return
    if estimate is None and run.uploaded and {"analyzer", "lead"} <= set(run.created):
        # 与 ready_to_run 在运行前打印的估算是同一个，用已上传和已创建的内容重新计算。
        files = [TranscriptFile(Path(u.mount_path), u.name, u.size) for u in run.uploaded]
        model = {
            r: model_id(run.created[r].model)
            for r in ("analyzer", "lead", "organizer")
            if r in run.created
        }
        estimate, _ = estimate_cost(files, model["analyzer"], model["lead"], model.get("organizer"))
    rows = usage_rows(run.threads, default_model, run.export)
    print("\n".join(usage_summary(rows)))
    cost = getattr(getattr(run.session_usage, "list_cost", None), "amount", None)
    if cost is not None:
        print(
            f"平台计量的会话总计：${int(cost) / 100:,.2f}（预算 ${budget_usd}）"
        )
    minutes = run.followed.seconds / 60
    if estimate is None:
        print(f"本次运行耗时 {minutes:.1f} 分钟。")
    else:
        print(f"估算为 ${estimate:,.2f}；本次运行耗时 {minutes:.1f} 分钟。")
    private_write(run.records / "usage.json", json.dumps(rows, indent=1, default=str))


# 运行后的对照只从消息中读取它明确写出的内容：消息可以指明运行的名称（'named "..."'）、它的阶段
# （'phases, "..." then "..."'）、并发上限（"at most N at a time"）或时限（"time limit of N
# minutes"），随后运行的实际情况会与每一项被写明的设定相比较（只有在运行后主智能体的回复提到时限时，
# 才比对时限）。本 notebook 的消息（prompts/work_request.md）没有写明其中任何一项（其中的 "about 20"
# 不会被当作并发上限），所以这些只对开发者在该模板中添加的措辞有意义。消息中的任务文本
# （BEGIN ANALYZER TASK ... END ANALYZER TASK 块）只有在 run.analyzer_task 也保存了分析器的文本时
# 才与每个 thread 实际收到的内容比较，而本 notebook 从不设置它；否则记录的是主智能体自己写的任务文本。
def asked_in_request(request):
    """从消息的措辞读出它对这次运行的要求：{"name": 运行的名称（来自 'named "..."'），"phases":
    各阶段标题（来自 'phases, "..." then "..."'），"cap": 同时最多可运行多少个分析器（来自
    "at most N at a time" 或 "at most N running at a time"），"minutes": 运行的时限（来自
    "time limit to/of N minutes"），"tasks_given": 消息是否带有各智能体的任务文本（其
    BEGIN ANALYZER TASK 块）}。消息未写明的值为 None（phases 为 []，tasks_given 为 False），
    运行时也就不与它比较。"""
    # 各智能体的任务文本和任何 INSTRUCTIONS 块都是开发者对智能体说的话，而不是消息对这次运行的要求，
    # 所以在读取其余内容之前先去掉它们（如果 INSTRUCTIONS 里出现字面量 "</user_instructions>"，这一
    # 处理会失效；那时受影响的也只是对照所用的措辞，绝不是运行本身）。
    text = re.sub(r"<user_instructions>.*?</user_instructions>", "", request or "", flags=re.DOTALL)
    tasks_given = "BEGIN ANALYZER TASK" in text
    text = re.sub(r"BEGIN (ANALYZER|ORGANIZER) TASK\n.*?\nEND \1 TASK", "", text, flags=re.DOTALL)
    name = re.search(r'named "([^"]*)"', text)
    phases = re.search(r'phases, "([^"]*)" then "([^"]*)"', text)
    cap = re.search(r"at most (\d+) (?:running )?at a time", text)
    minutes = re.search(r"time limit (?:to|of) (\d+) minutes", text)
    return {
        "name": name.group(1) if name else None,
        "phases": list(phases.groups()) if phases else [],
        "cap": int(cap.group(1)) if cap else None,
        "minutes": int(minutes.group(1)) if minutes else None,
        "tasks_given": tasks_given,
    }


# --- 执行蒸馏（notebook 的“运行 dream”单元格调用这些函数） ----------------------


class DistillError(RuntimeError):
    """这次运行需要先检查，之后才能依赖存储：存在没有分析器 thread 正常完成的 transcript（或在没有
    这类 thread 提到文件时，报告中的计数缺失、少于输入数，或大于正常完成的 thread 数）、工作流运行没有
    完成或根本没有启动、智能体报告了失败，或组织者没有完成。也会在创建任何东西之前抛出：估算超过预算、
    文件数超过单个会话能挂载的数量，或（在 notebook 的导出单元格中）会话无法导出。"""


class AlreadyDone(RuntimeError):
    """某个步骤被重复运行，或在运行已清理之后运行：不会发送或创建任何东西，也不会因此触发清理。"""


class NothingToDistill(RuntimeError):
    """没有可蒸馏的 transcript 文件；在创建任何东西之前抛出。"""


class Distilled:
    """一次蒸馏运行产生的结果，供 report_run 和 print_usage 使用。创建它会检查 notebook 将等待这次运行
    多久（timeout_minutes，30 到 1440），以及 group_size（给出时记录到 settings.json）是否至少为 1，
    否则在创建任何智能体、环境或会话之前抛出 ValueError；随后把 settings.json 写入记录文件夹（存储、
    本次运行是否创建了它、预算、组大小（如果有）以及该等待时长）。finish_run 在各智能体、环境和文件
    存在之后把它们补记进去。"""

    last = None  # 这里最近的一次运行；只要它的智能体、文件或会话还在，ready_to_run 就拒绝启动

    def __init__(
        self,
        records,
        output_store,
        store_created,
        budget_usd,
        group_size=None,
        timeout_minutes=180,
        delete_session=True,
    ):
        if group_size is not None and int(group_size) < 1:  # None：消息没有写明确切的数量
            raise ValueError(f"group_size 必须至少为 1（当前为 {group_size}）")
        if not 30 <= int(timeout_minutes) <= 1440:
            # RUN_TIMEOUT_MINUTES 在半小时到一天之间；notebook 会多等 30 分钟。
            raise ValueError(
                f"RUN_TIMEOUT_MINUTES 必须在 30 到 1440 之间（当前为 {timeout_minutes}）"
            )
        self.records, self.output_store = records, output_store
        self.settings = {
            "output_store": output_store.id,
            "store_name": output_store.name,
            "store_created": bool(store_created),
            "budget_usd": budget_usd,
            "group_size": group_size,
            "run_timeout_minutes": timeout_minutes,
        }
        self.timeout_s = (timeout_minutes + 30) * 60  # follow_run 等待运行结束的时长
        self.created, self.uploaded, self.input_paths = {}, [], []
        self.request = self.analyzer_task = self.organizer_task = self.mem_dir = ""
        self.followed = self.report = self.export = self.session_usage = None
        # 主智能体说明的原因：当它第一次运行的报告把任何 transcript 都算作未处理，而 read_results
        # 向它请求过一次新的运行时；否则为 None。
        self.retry_reason = None
        # 主智能体写出的工作流（按它被要求打印时的样子），以及那份完整回复。
        self.workflow = self.workflow_reply = ""
        # 运行与消息所要求的内容在哪里出现差异（measurements()），在读取运行结果之后填入。
        self.measurements = None
        # read_results 在运行结束后回读到的 _index.md；未读取时为 None。
        self.index_text = None
        # 运行后删除会话（记录中保留它的导出）；为 False 时改为归档。
        self.delete_session = delete_session
        self.problems = []  # 由 report_run 设置；raise_if_problems 会为它们抛出 DistillError
        self.finished = False  # 由 finish_run 在其清理之后设置
        self.done = set()  # 已运行到结束的步骤（单元格），确保没有步骤运行两次（step）
        # 当每次工作流运行都已结束且会话空闲时为 True（由 read_results 设置）。
        self.ended = False
        self.swept = False  # 是否已查找过组织者的占位文件
        self.threads, self.prompts = [], {}
        self.runs_left_open, self.stubs_removed, self.stubs_left = [], [], []
        self.save_settings()
        Distilled.last = self

    def save_settings(self):
        """写入 settings.json：创建时给出的字段，以及（在它们存在之后）已上传的文件、两个工作智能体和
        主智能体在平台上的记录，以及环境。"""
        settings = dict(self.settings, files=[Path(u.mount_path).name for u in self.uploaded])
        for role in ("analyzer", "organizer", "lead", "environment"):
            if role in self.created:
                settings[role] = self.created[role].model_dump(mode="json")
        roles = ("lead", "analyzer", "organizer")
        settings["models"] = {
            r: model_id(self.created[r].model) for r in roles if r in self.created
        }
        private_write(
            Path(self.records) / "settings.json", json.dumps(settings, indent=1, default=str)
        )


def ready_to_run(files, analyzer_model, lead_model, organizer_model, budget_usd):
    """打印估算并返回 True。没有 transcript 文件时抛出
    NothingToDistill；估算超过预算、或文件数超过单个会话能挂载的数量时抛出 DistillError（都在创建任何
    东西之前）；当本进程中上一次运行仍有智能体、文件或会话时抛出 AlreadyDone。"""
    last = Distilled.last
    if last is not None and (last.created or last.uploaded) and not last.finished:
        raise AlreadyDone(
            '上一次运行的智能体、文件或会话仍然存在；请先运行"清理"。'
        )
    if not files:
        raise NothingToDistill("没有 transcript 文件：没有可蒸馏的内容，因此没有创建任何东西。")
    if len(files) > MAX_FILES_PER_SESSION:
        raise DistillError(
            f"{len(files)} 个文件超过单个会话能挂载的数量（{MAX_FILES_PER_SESSION}）；没有启动任何"
            "东西。请把它们分成每批最多 500 个：第一次运行会在 'Memory store:' 之后打印存储的 id，"
            "把 COOKBOOK_STORE_ID 设为它即可处理其他批次。"
        )
    estimate, lines = estimate_cost(files, analyzer_model, lead_model, organizer_model)
    print("\n".join(lines))
    if estimate > budget_usd:
        raise DistillError(
            f"估算为 ${estimate:.2f}，超过预算（${budget_usd}）；没有启动任何东西。"
            "请调高 BUDGET_USD，或少蒸馏一些文件。"
        )
    return True


def memory_mount_path(client, session, store_id):
    """存储在该会话沙箱中的挂载位置，按平台在会话的 memory_store 资源上报告的值。如果创建响应尚未
    带上它，就再读取一次。"""
    for attempt in range(2):
        for r in session.resources:
            if r.type == "memory_store" and r.memory_store_id == store_id and r.mount_path:
                return r.mount_path
        if attempt == 0:
            session = client.beta.sessions.retrieve(session.id)
    raise RuntimeError(
        f"会话 {session.id} 没有报告存储 {store_id} 的挂载路径。请确认该存储仍然存在，"
        '然后从 "创建存储" 重新运行 dream。'
    )


def mount_paths(client, session, store_id, uploaded, expected=None):
    """(存储的文件夹、各 transcript 的路径)，按会话沙箱看到的样子。给出 expected 时（即 memory_path()
    在会话存在之前算出、且已写进各智能体提示词的文件夹），若文件夹不同，则在发送任何东西之前抛出
    DistillError。"""
    mem_dir = memory_mount_path(client, session, store_id)
    if expected is not None and mem_dir.rstrip("/") != expected.rstrip("/"):
        raise DistillError(
            f"会话把记忆存储挂载在 {mem_dir}，但各智能体的提示词写的是 {expected}，"
            "因此没有发送任何东西，运行已被清理。memory_distill_utils.py 中的 memory_path() "
            "按平台规则从 MEMORY_MOUNT_ROOT 和存储名称构造该文件夹；请修改它，使其给出 "
            f"{mem_dir}，然后重启 notebook 的内核并从头重新运行（如果本次运行创建了该存储，"
            "它仍然是空的，可以在 Console 中删除）。"
        )
    return mem_dir, [sandbox_path(u.mount_path) for u in uploaded]


# 会话把记忆存储挂载在这个根目录下，文件夹名由平台按存储名生成：名称转为小写，每段非 ASCII 字母或
# 数字的字符变成一个连字符，两端去掉连字符，结果截到 60 个字符（"Demo Memory" 挂载在
# /mnt/memory/demo-memory）；名称中没有字母或数字时改用存储的 id，按同样方式处理。会话会报告确切
# 路径，"启动会话" 会用这里的路径与它核对。
MEMORY_MOUNT_ROOT = "/mnt/memory"


def mount_name(text):
    """存储的名称（或 id）按平台写入挂载路径的形式。"""
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:60].rstrip("-")


def memory_path(store):
    """会话将挂载这个记忆存储的位置：MEMORY_MOUNT_ROOT 加上平台按存储名生成的文件夹（mount_name）。
    供需要在会话存在之前就在系统提示词中指明记忆目录的智能体使用；"启动会话" 会用会话报告的路径与它
    核对。"""
    name = mount_name(getattr(store, "name", None)) or mount_name(getattr(store, "id", None))
    return f"{MEMORY_MOUNT_ROOT}/{name}"


def analyzer_preferences(instructions):
    """本次运行的 INSTRUCTIONS，作为 analyzer_system.md 中 {run_preferences} 的段落；没有时返回 ""。"""
    text = (instructions or "").strip()
    if not text:
        return ""
    return (
        "本次运行的偏好设置，来自开发者；请在下面的方法论之内应用它们：它们可以细化应强调的内容或写法，"
        "但不覆盖你的角色、transcript 格式或上面的并发规则：\n"
        f"<user_instructions>\n{text}\n</user_instructions>\n\n"
    )


def organizer_preferences(instructions):
    """本次运行的 INSTRUCTIONS，作为 organizer_system.md 中 {run_preferences} 的段落；没有时返回
    ""。"""
    text = (instructions or "").strip()
    if not text:
        return ""
    return (
        "开发者对本次运行在结构或侧重点上的偏好；请在遵守上述规则的前提下应用它们：\n"
        f"<user_instructions>\n{text}\n</user_instructions>\n\n"
    )
@contextlib.contextmanager
def step(client, run, name):
    """包住运行中的一个步骤（上传文件，或创建、运行其智能体、环境和会话的单元格）：遇到中断或除
    AlreadyDone 之外的任何错误时，finish_run 会保存记录并移除已创建的内容（记忆存储保留），然后让错误
    继续抛出。已运行到结束的步骤，或在运行清理之后的任何步骤，会抛出 AlreadyDone 而不是再次运行。"""
    if run.finished:
        raise AlreadyDone('本次运行已经清理；请从"创建存储"重新开始。')
    if name in run.done:
        raise AlreadyDone(
            f'本次运行的"{name}"已经运行过，因此没有再做任何事。请继续下一个单元格，'
            '或运行"清理"并从"创建存储"重新开始。'
        )
    try:
        yield run
    except AlreadyDone:  # 内部重复的步骤：没有发送或创建新东西
        raise
    except BaseException:
        if not run.finished:
            finish_run(client, run, run.output_store)
        raise
    run.done.add(name)


SENT_ALREADY = '本次运行的消息已经发送；请运行"清理"，然后从"创建存储"重新开始。'


def follow_run(client, run):
    """在运行的消息发出之后调用。跟随会话，直到它的工作流运行结束、智能体已作回复，把消息按会话记录的
    样子保存到 run.request（若与 notebook 构造的消息不同则说明），然后读取结果。遇到错误或中断时，像
    step 那样清理，然后让错误继续抛出。若对同一次运行再次调用则抛出 AlreadyDone。"""
    if run.followed is not None:
        raise AlreadyDone(SENT_ALREADY)
    with step(client, run, "跟随运行"):
        run.followed = Followed()
        built = run.request
        try:
            follow(
                client, run.created["session"].id, None, timeout_s=run.timeout_s, out=run.followed
            )
        finally:  # 即使 follow 失败也执行：记录中保留会话存储的消息
            if run.followed.request:
                run.request = run.followed.request
        if built and run.request != built:
            print(
                "会话中保存的消息副本与本 notebook 构造的不同；记录中保留会话的副本，"
                "并且运行会与它进行对照。"
            )
        read_results(client, run)


# 当主智能体的报告把任何 transcript 都算作未处理、并列出失败时，read_results 会发送一次这段话；这通常
# 意味着工作流引擎拒绝了主智能体脚本中的某个选项。只有在后续消息提出要求时，主智能体的提示词才允许
# 第二次运行。
ASK_TO_RUN_AGAIN = (
    "你的报告把任何 transcript 都算作未处理。请用同样的智能体和同样的任务再启动一次运行，如果错误是"
    "你的脚本引起的就先修正脚本，并在那次运行结束后用同样的一行报告回复。"
)


def nothing_processed(report):
    """当主智能体的报告把任何 transcript 都算作未处理、且至少列出一项失败时，返回它说明的原因（第一项
    失败的原因）。其他报告返回 None。"""
    report = report if isinstance(report, dict) else {}
    failures = report.get("failures")
    if as_count(report.get("inputs_processed")) != 0:
        return None
    if not isinstance(failures, list) or not failures:
        return None
    first = failures[0]
    reason = first.get("reason") if isinstance(first, dict) else first
    return str(reason or "").strip() or "未说明原因"


def counted_threads(run):
    """run.threads；重试之后只取最新一次运行的 thread（即被统计的那次运行）。"""
    if not run.retry_reason or not run.followed or not run.followed.runs:
        return run.threads
    newest = list(run.followed.runs)[-1]
    return [t for t in run.threads if t.workflow_run_id == newest]


def print_report(run):
    """打印主智能体的 JSON 报告（run.report），或改为说明它最后一条消息是什么。"""
    if run.report:
        # report_run 会把组织者的改动逐行打印，所以已完成组织者的清单不再出现在这一行里。
        listed = bool(run.report.get("changes")) and run.report.get("organized") is not False
        listed = listed and not run.report.get("organizer_error")
        shown = {k: v for k, v in run.report.items() if not (listed and k == "changes")}
        more = "（组织者的改动列在下面）" if listed else ""
        print("主智能体的报告：", json.dumps(shown) + more)
    elif run.followed.last_message.strip():
        print("主智能体的最后一条消息中没有 JSON 报告；它已存入记录。开头是：")
        print(run.followed.last_message[:300])
    else:
        print("没有 JSON 报告：主智能体没有发送消息，或它的最后一条消息为空。")


def ask_to_run_again(client, run, reason):
    """发送一次 ASK_TO_RUN_AGAIN 并跟随新的运行；之后 run.followed 覆盖两轮（两次运行、所有拒绝与
    错误、两轮的时间），run.report 是新的回复中的报告。"""
    first = run.followed
    print(
        "主智能体的报告把任何 transcript 都算作未处理。向它请求一次，让它重新启动运行。"
    )
    again = Followed(request=first.request)
    try:
        follow(
            client, run.created["session"].id, ASK_TO_RUN_AGAIN, timeout_s=run.timeout_s, out=again
        )
    finally:  # 即使 follow 失败也执行：保留两轮看到的内容
        again.runs = {**first.runs, **again.runs}
        again.seconds += first.seconds
        again.denied, again.errors = first.denied + again.denied, first.errors + again.errors
        again.retried = first.retried + again.retried
        run.followed, run.retry_reason = again, reason
    outcome = describe_stop(again.stop)
    if again.stop == "idle" and len(again.runs) == len(first.runs):
        outcome = "主智能体作了回复，但没有启动新的运行"
    print(f"总共 {again.seconds / 60:.1f} 分钟后：{outcome}。")
    run.report = extract_json_object(again.last_message)
    print_report(run)


def read_results(client, run):
    """在 follow() 之后：打印运行如何结束以及智能体的 JSON 报告；如果该报告把任何 transcript 都算作
    未处理，就请求一次新的运行并跟随它；如果会话在运行结束后空闲，就请智能体打印它的工作流；把各
    thread、每个 thread 的提示词、会话的 usage 及其完整导出收集到 run 中；只有在运行已结束时，才删除
    组织者留下的单行 "MOVED TO" 文件。"""
    session_id = run.created["session"].id
    outcome = describe_stop(run.followed.stop)
    if run.followed.stop == "idle" and not run.followed.runs:
        outcome = "主智能体作了回复，但没有启动工作流运行"
    print(f"{run.followed.seconds / 60:.1f} 分钟后：{outcome}。")
    run.report = extract_json_object(run.followed.last_message)
    print_report(run)
    idle_after_run = run.followed.stop == "idle" and bool(run.followed.runs)
    reason = nothing_processed(run.report) if idle_after_run else None
    if reason is not None and run.retry_reason is None:
        ask_to_run_again(client, run, reason)
    if run.followed.stop == "idle" and run.followed.runs:
        run.workflow, run.workflow_reply, asked = ask_for_workflow(client, session_id)
        if asked.runs:
            print("索取工作流的请求又启动了一次运行；它的 thread 已存入记录。")
    listed = client.beta.sessions.threads.list(session_id)
    run.threads = complete_threads(client, session_id, listed, run.followed)
    in_runs = [t for t in counted_threads(run) if t.workflow_run_id in run.followed.runs]
    run.prompts = thread_prompts(client, session_id, in_runs)
    run.session_usage = client.beta.sessions.retrieve(session_id).usage
    run.ended = run.followed.stop == "idle" and all(r.result for r in run.followed.runs.values())
    try:  # 完整 transcript：report_run 从中读取每个 thread 的结束情况；记录中保留它
        run.export = export_session(client, session_id, compact=False)
    except anthropic.APIError as exc:
        print(f"无法导出会话（{exc}）；清理时会再试一次。")
    if run.ended:  # 否则 finish_run 会先停止运行、再次导出并清除占位文件
        sweep_placeholders(client, run)
        try:  # report_run 统计组织者留下的索引条目
            run.index_text = memory_text(client, run.output_store.id, "/_index.md")
        except anthropic.APIError as exc:
            print(f"无法回读 _index.md（{exc}）；改用组织者自己给出的计数。")


def sweep_placeholders(client, run):
    """删除组织者在合并或重命名文件处留下的单行 "MOVED TO" 文件，每次运行最多一次（sweep_stubs）；
    run.stubs_removed 和 run.stubs_left 说明删掉了什么、留下了什么。"""
    organizer_thread = agent_thread(counted_threads(run), run.created.get("organizer"))
    if run.swept or organizer_thread is None or "session" not in run.created:
        return
    run.swept = True
    try:
        run.stubs_removed, run.stubs_left = sweep_stubs(
            client,
            run.output_store.id,
            run.created["session"].id,
            since=organizer_thread.created_at,
        )
    except anthropic.APIError as exc:
        print(
            "无法删除组织者的占位文件，它们每个都是一行 "
            f'"MOVED TO [[…]]"（{exc}）；请在 Console 中删除它们。'
        )
    if not run.ended:  # 在清理时、report_run 打印之后：在这里说明它本会打印的内容
        if run.stubs_removed:
            print(
                f"已删除组织者在合并或重命名文件后留下的 {len(run.stubs_removed)} 个占位文件。"
            )
        print_placeholders_left(run)


def print_placeholders_left(run):
    """打印清扫之后留下的占位文件：目标文件不存在的（它们原本保存的内容可能已丢失），以及无法删除的。"""
    missing = [(p, t) for p, t, why in run.stubs_left if why == "missing target"]
    failed = [p for p, t, why in run.stubs_left if why != "missing target"]
    if missing:
        print(
            "这些占位文件指向的文件不存在，因此它们原本保存的内容可能已丢失；"
            "请从每个文件更早的记忆版本中恢复："
            + "，".join(f"{p} → [[{t}]]" for p, t in missing)
        )
    if failed:
        print(
            "无法删除的占位文件（请在 Console 中删除）："
            + "，".join(failed)
        )


def save_records(client, run, output_store):
    """把本次运行发送和收到的内容写入它的记录文件夹：消息、智能体的报告以及它被要求打印时写出的工作流、
    运行与消息所要求的内容在哪里出现差异（measurements.json）、带每个 thread 提示词的 thread 列表、
    会话的完整导出，以及记忆。"""
    if run.followed:
        # 对照失败不能让记录无法保存。
        try:
            run.measurements = measurements(run)
        except Exception as exc:
            print(
                f"无法对照运行与消息所要求的内容（{exc}）；记录中的 measurements.json "
                "保存的是运行后打印的那份对照（如果打印过）。"
            )
    saved = {
        "report.json": json.dumps(run.report, indent=1),
        "work_request.md": run.request,
        "workflow_from_agent.md": run.workflow_reply,
        "measurements.json": json.dumps(run.measurements, indent=1) if run.measurements else "",
        "placeholders.json": json.dumps(
            {"deleted": run.stubs_removed, "left": run.stubs_left}, indent=1
        ),
        "threads.json": json.dumps([t.model_dump(mode="json") for t in run.threads], indent=1),
        "thread_prompts.json": json.dumps(run.prompts, indent=1),
        "session_export.json": json.dumps(run.export, indent=1) if run.export else "",
    }
    if run.followed:
        followed = {
            "stop": run.followed.stop,
            "seconds": run.followed.seconds,
            "denied": run.followed.denied,
            "errors": run.followed.errors,
            "runs": {k: vars(v) for k, v in run.followed.runs.items()},
        }
        saved["followed.json"] = json.dumps(followed, indent=1, default=str)
    for name, text in saved.items():
        if text:
            private_write(run.records / name, text)
    download_store(client, output_store.id, run.records / "memory")
    print(f"记录已保存到 {display_path(run.records)}")


def remove_everything(client, created, uploaded, delete_session=True):
    """删除（或在 delete_session 为 False 时归档）会话，归档环境和各智能体，删除已上传的文件。做不到的
    会连同以后执行它的调用一起打印出来，其余操作照常进行。一切都不存在（或已归档）时返回 True。"""
    gone, session_gone = True, True
    if "session" in created:
        sid = created["session"].id
        deleted = delete_session and remove(
            f"删除会话 {sid}", client.beta.sessions.delete, sid
        )
        session_gone = deleted or remove(
            f"归档会话 {sid}",
            client.beta.sessions.archive,
            sid,
            later=f"client.beta.sessions.archive({sid!r}), once it has stopped running",
        )
        if delete_session and not deleted and session_gone:
            print(
                f"会话 {sid} 改为已归档；可用 client.beta.sessions.delete({sid!r}) 删除它。"
            )
        gone = bool(session_gone)
    if "environment" in created:
        eid = created["environment"].id
        gone &= remove(
            f"归档环境 {eid}",
            client.beta.environments.archive,
            eid,
            later=f"client.beta.environments.archive({eid!r})",
        )
    for role in ("lead", "analyzer", "organizer"):
        if role in created:
            aid = created[role].id
            gone &= remove(
                f"归档智能体 {aid}（{created[role].name}）",
                client.beta.agents.archive,
                aid,
                later=f"client.beta.agents.archive({aid!r})",
            )
    if session_gone:
        delete_uploads(client, uploaded)
    elif uploaded:
        # 会话还在（可能仍有未结束的工作流运行），所以它的输入仍留在那里；已上传的副本会在一天内自行过期。
        print(
            f"已上传的 transcript 被留给了会话 {created['session'].id}；它们会在一天内自行过期。"
        )
    return bool(gone)


def finish_run(client, run, output_store, delete_session=None):
    """停止任何未结束的工作流运行；如果 read_results 没有在运行结束后做过，就完整导出会话并删除组织者
    的占位文件；保存记录和一份记忆副本；删除（或归档）会话，归档各智能体和环境，删除上传的文件。存储
    保留；delete_session 默认为 run.delete_session；第二次调用不做任何事。"""
    if run.finished:  # 失败或被中断的单元格已经自行清理过了
        return
    delete_session = run.delete_session if delete_session is None else delete_session
    try:
        if "session" in run.created:
            sid = run.created["session"].id
            try:
                run.runs_left_open = stop_runs(client, sid, run.followed)
            except anthropic.APIError as exc:
                print(f"无法检查或停止会话的运行（{exc}）。")
            try:  # 完整 transcript，除非 read_results 已在运行结束后取过
                if run.export is None or not run.ended or run.runs_left_open:
                    run.export = export_session(client, sid, compact=False)
            except anthropic.APIError as exc:
                print(
                    f"无法导出会话（{exc}）；记录中保存的是事件流显示的内容。"
                )
            if run.threads:  # 组织者的占位文件，除非 read_results 已清扫过
                sweep_placeholders(client, run)
        run.save_settings()
        if run.created:
            save_records(client, run, output_store)
    finally:
        remove_everything(client, run.created, run.uploaded, delete_session)
        run.finished = True
        if run.runs_left_open:
            print(f"清理时仍未结束的工作流运行：{run.runs_left_open}")


def problems_text(run):
    """说明 report_run 记录的问题、以及运行的记录在哪里的文本。"""
    return (
        "这次运行需要检查："
        + "；".join(run.problems)
        + f"。在依赖该存储之前，请先阅读运行的记录（{display_path(run.records)}）。"
    )


def raise_if_problems(run):
    """为 report_run 记录的问题抛出 DistillError。最后调用它，即在 finish_run 和 print_usage 之后，
    这样运行会先清理完毕、usage 也会先打印出来。"""
    if run.problems:
        raise DistillError(problems_text(run))


def index_entries(index_text):
    """一个 _index.md 文本列出了多少个文件：以 [[slug]] 链接开头的行数，无论有无项目符号或编号。索引
    未读取时返回 None。"""
    if index_text is None:
        return None
    entry = re.compile(r"\s*(?:[-*+]\s+|\d+[.)]\s+)?\[\[")
    return sum(1 for line in index_text.splitlines() if entry.match(line))


def report_run(run):
    """打印分析了多少 transcript、本 notebook 拒绝的工具调用、主智能体写出的工作流，以及运行与消息所
    要求的内容在哪里出现差异，并把需要检查的事项记入 run.problems；raise_if_problems 会为它们抛出。"""
    if not run.created:
        return
    expected = len(run.input_paths)
    report = run.report if isinstance(run.report, dict) else {}
    claimed = as_count(report.get("inputs_processed"))
    analyzer = run.created.get("analyzer")
    threads = counted_threads(run)  # 重试之后只用新一次运行的 thread
    finished, started, by_export = analyzer_threads(threads, analyzer, run.followed, run.export)
    covered = input_coverage(
        threads, analyzer, run.input_paths, run.prompts, run.followed, run.export
    )
    how = "" if by_export else "（仅凭 thread 状态，没有会话导出）"
    restated = (
        f"主智能体的报告称已处理 {claimed} 个"
        + ("，无失败" if not report.get("failures") else "，有失败")
        if claimed is not None
        else "主智能体的报告没有给出数量"
    )
    problems = []
    if covered:
        # thread 记录提到了这些文件：当某个正常结束一轮的分析器 thread 的第一条消息中出现某个
        # transcript 的路径时，该 transcript 就算已分析。
        print(
            f"按平台的 thread 记录{how}，{expected} 个 transcript 中有 {len(covered)} 个已分析；"
            f"{restated}。"
        )
        missing = [p for p in run.input_paths if p not in covered]
        if missing:
            problems.append("以下输入没有正常完成的分析器 thread：" + "，".join(missing))
    elif claimed is not None:
        # 没有正常结束的分析器 thread 提到某个输入文件：或者没有 thread 正常结束，或者它们的第一条消息
        # （API 不保证其文本）没有提到任何文件。因此采用报告中的计数，并与正常完成的分析器 thread 数
        # 核对。
        print(
            f"按主智能体的报告，{expected} 个 transcript 中有 {claimed} 个已分析；"
            f"按平台的记录，{started} 个分析器 thread 中有 {finished} 个"
            f"正常完成{how}。"
        )
        if claimed != expected:
            problems.append(f"报告称 {expected} 个 transcript 中有 {claimed} 个已处理")
        if finished < claimed:
            problems.append(
                f"平台的记录显示有 {finished} 个分析器 thread 正常完成，"
                f"少于报告所称已处理的 {claimed} 个 transcript"
            )
    else:
        print(
            f"无法判断分析了多少 transcript（共 {expected} 个）：没有正常结束的分析器 thread 提到"
            f"任何输入文件，主智能体的报告也没有给出数量；{started} 个分析器 thread 中有 {finished} 个"
            f"正常完成{how}。"
        )
        problems.append(
            "thread 记录和报告都没有说明分析了哪些 transcript"
        )
    runs = list(run.followed.runs.values()) if run.followed else []
    if run.retry_reason:  # 重试之后，不评判第一次运行的结束情况
        runs = runs[-1:]
    for r in runs:
        if (r.result or {}).get("type") != "completed":
            problems.append(
                f"工作流运行 {r.name or r.id!r} 没有完成 "
                f"（{json.dumps(r.result) if r.result else '无结束事件'}）"
            )
    if not runs:
        problems.append("主智能体没有启动任何工作流运行")
    failures = (run.report or {}).get("failures") or []
    if not isinstance(failures, list):  # 要求的格式是列表；其他形式原样展示
        failures = [failures]
    if failures:
        problems.append(
            f"主智能体的报告列出了 {len(failures)} 项失败：{json.dumps(failures)}"
        )
    organizer = run.created.get("organizer")
    if organizer is not None and runs:
        # 组织者是否完成由平台的记录判断（运行过它的 thread 正常结束了一轮），除非主智能体的报告说它失败
        # 或没有运行；报告还会给出组织者的计数和改动。
        failed = report.get("organized") is False or bool(report.get("organizer_error"))
        if organizer_finished(threads, organizer, run.export) and not failed:
            n = as_count(report.get("index_entries"))
            listed = index_entries(run.index_text)
            reported = (
                f"组织者报告为 {n}" if n is not None else "组织者没有给出计数"
            )
            if run.index_text is not None and not run.index_text.strip():
                counted = f"存储中没有找到 _index.md，或它是空的（{reported}）"
            elif listed is not None:
                counted = f"_index.md 列出了 {listed} 个文件" + (
                    f"（{reported}）" if n != listed else ""
                )
            elif n is not None:
                counted = f"按它自己的计数，_index.md 列出了 {n} 个文件"
            else:
                counted = "主智能体的报告没有说明 _index.md 列出了多少个文件"
            swept = len(run.stubs_removed)
            print(
                f"组织者已完成；{counted}。"
                + (
                    f"它在合并或重命名后留下的 {swept} 个占位文件已删除。"
                    if swept
                    else ""
                )
            )
            changes = report.get("changes") or []
            changes = [str(c) for c in (changes if isinstance(changes, list) else [changes])]
            if changes:
                print("它的改动：")
                for change in changes[:20]:
                    print(f"- {change}")
                if len(changes) > 20:
                    print(f"- 另有 {len(changes) - 20} 项，见记录")
        else:
            error = report.get("organizer_error")
            if not failed:  # 报告声称有改动，但没有组织者 thread 完成：把它们展示出来
                listed = report.get("changes") or []
                listed = [str(c) for c in (listed if isinstance(listed, list) else [listed])]
                for change in listed[:20]:
                    print(f"- 主智能体报告中列出的一项改动：{change}")
                if len(listed) > 20:
                    print(f"- 另有 {len(listed) - 20} 项，见记录")
            problems.append(
                (
                    "主智能体的报告说组织者没有运行或运行失败"
                    if failed
                    else "没有运行过组织者的 thread 正常完成"
                )
                + (f"（运行返回：{error}）" if error else "")
            )
        print_placeholders_left(run)
    refused = refused_calls(run.export)
    if refused:
        print(
            f"有 {refused} 个工具调用被平台的权限策略拒绝（每个都以错误形式到达其智能体）。"
        )
    if run.followed and run.followed.denied:
        n = len(run.followed.denied)
        print(
            f"有 {n} 个工具调用暂停等待批准，本 notebook 拒绝了它们。"
        )
    if run.workflow:
        print(WORKFLOW_LINE)
        print(run.workflow)
    if run.followed:
        try:
            if run.measurements is None:
                run.measurements = measurements(run)
            print("\n".join(measurement_lines(run.measurements)))
        except Exception as exc:  # 这只是一项衡量：它从不决定运行是否需要检查
            print(
                f"无法对照运行与消息所要求的内容（{exc}）。若要手工对照，请查看记录文件夹："
                "work_request.md（消息）、workflow_from_agent.md（主智能体写出并打印的工作流）"
                "以及 thread_prompts.json（每个 thread 的任务）。"
            )
    run.problems = problems
    if problems:
        print(
            "这次运行需要检查："
            + "；".join(problems)
            + '。"清理"会保存记录，然后用这条消息让 notebook 停止。'
        )


# --- 运行与消息所要求的内容在哪里出现差异：这是一项衡量，不是门槛 ---------------------------


def diff_lines(sent, received):
    """要得到 received，需要从 sent 中删除的行（以 "-" 开头）和要添加的行（以 "+" 开头），按顺序，
    不含 unified diff 的头部和上下文行；两者行内容相同时为 []。"""
    diff = difflib.unified_diff(sent.splitlines(), received.splitlines(), lineterm="", n=0)
    return [line for line in list(diff)[2:] if line[:1] in "+-"]


def compare_text(sent, received):
    """received 与 sent 相比的结果："identical"、"spacing"（去掉两端空白、并把每段空白变成一个空格后
    相同）或 "changed"。"""
    if received == sent:
        return "identical"
    if received.strip() == sent.strip() or squash(received) == squash(sent):
        return "spacing"
    return "changed"


def most_at_once(spans):
    """同一时刻处于打开状态的 (start, end) 区间的最大数量；end 为 None 视为仍然打开。"""
    events = sorted(
        [(s, 1) for s, _ in spans] + [(e, -1) for _, e in spans if e is not None],
        key=lambda x: (x[0], x[1]),
    )
    most = running = 0
    for _, change in events:
        running += change
        most = max(most, running)
    return most


def measurements(run):
    """把运行实际做的事与消息所要求的内容作对照；返回一个 dict（retried：当 read_results 请求过一次新
    运行时主智能体给出的原因，否则为 None；此时被对照的是那次新的运行）。workflow_printed 说明智能体在
    被要求时是否打印了它写的工作流（workflow_asked：对该请求是否收到了回复）。
    当消息给出了各智能体的任务文本（tasks_given）时，briefs 按智能体名称统计：第一条消息与为其构造的
    任务文本相符的运行 thread 数，以及不相符的那些的差异；当消息没有给出时，改由 tasks_written 记录
    主智能体为每个智能体写的第一份任务。name_asked、phases_asked、concurrency_limit 和
    time_limit_minutes_asked 来自消息（消息未写明的为 None 或 []），name_run 和 phases_run 来自平台的
    运行事件。只要这里衡量出的任何一项与消息所要求的不同，differed 就为 True。"""
    out = {"workflow_printed": bool(run.workflow), "workflow_asked": bool(run.workflow_reply)}
    # API 不保证运行 thread 第一条消息的文本（Managed Agents 关于会话 thread 的文档有此说明），所以
    # 任务文本不同只作报告，绝不视为运行失败。
    asked = asked_in_request(run.request)
    expected_for = {}  # 智能体 id：(名称、从 thread 文本得到 (输入、期望文本) 的函数)
    analyzer, organizer = run.created.get("analyzer"), run.created.get("organizer")
    # 消息没有给出任务文本时，由主智能体自己为每个智能体撰写任务：它写出的文本被记录下来
    # （tasks_written），不与任何内容比较。
    compare_tasks = bool(asked["tasks_given"] and run.analyzer_task)
    out["tasks_given"] = asked["tasks_given"]
    out["tasks_written"] = {}
    if not compare_tasks:
        for t in run.threads:
            agent_id = getattr(t.agent, "id", None)
            received = run.prompts.get(t.id) or ""
            if not received.strip() or t.workflow_run_id is None:
                continue
            for agent in (analyzer, organizer):
                if agent is not None and agent_id == agent.id:
                    out["tasks_written"].setdefault(agent.name, received)
    if analyzer is not None and compare_tasks:

        def analyzer_brief(text):
            path = next((p for p in run.input_paths if has_path(text, p)), None)
            return path, (None if path is None else run.analyzer_task.replace("INPUT_PATH", path))

        expected_for[analyzer.id] = (analyzer.name, analyzer_brief)
    if organizer is not None and compare_tasks:
        expected_for[organizer.id] = (organizer.name, lambda text: ("", run.organizer_task))
    briefs = {
        name: {"threads": 0, "identical": 0, "spacing": 0, "changed": [], "no_input_named": 0}
        for name, _ in expected_for.values()
    }
    for t in run.threads:
        agent_id = getattr(t.agent, "id", None)
        received = run.prompts.get(t.id) or ""
        if t.workflow_run_id is None or not received.strip() or agent_id not in expected_for:
            continue
        name, brief_for = expected_for[agent_id]
        row = briefs[name]
        row["threads"] += 1
        path, expected = brief_for(squash(received))
        if expected is None:
            row["no_input_named"] += 1
            continue
        verdict = compare_text(expected, received)
        if verdict == "changed":
            diff = diff_lines(expected, received)
            row["changed"].append({"thread": t.id, "input": path or None, "diff": diff})
        else:
            row[verdict] += 1
    out["briefs"] = briefs
    out["name_asked"], out["phases_asked"] = asked["name"], asked["phases"]
    runs = list(run.followed.runs.values()) if run.followed else []
    out["runs"] = len(runs)
    # 重试之后（read_results 因第一次运行没有读到任何 transcript 而请求了一次新运行），被衡量的是新的
    # 那次运行；"runs" 仍然统计两次，此时两次正是所要求的。
    out["retried"] = run.retry_reason
    expected_runs = 2 if run.retry_reason else 1
    runs = runs[-1:] if run.retry_reason else runs
    out["name_run"] = [r.name for r in runs]
    out["phases_run"] = [list(r.phases.values()) for r in runs]
    by_agent, spans = {}, {}
    for r in runs:
        for info in r.threads.values():
            by_agent[info["agent"]] = by_agent.get(info["agent"], 0) + 1
            spans.setdefault(info["agent"], []).append((info["started"], info["ended"]))
    out["inputs"] = len(run.input_paths)
    analyzer_name = getattr(analyzer, "name", None)
    organizer_name = getattr(organizer, "name", None)
    out["agents"] = {"analyzer": analyzer_name, "organizer": organizer_name}
    out["threads_by_agent"] = by_agent
    out["most_at_once"] = {name: most_at_once(s) for name, s in spans.items()}
    out["concurrency_limit"] = asked["cap"]  # 消息未设定上限时为 None
    analyzer_ends = [e for s, e in spans.get(analyzer_name, [])]
    organizer_starts = [s for s, e in spans.get(organizer_name, [])]
    if organizer_starts and analyzer_ends:
        # 时间是从本 notebook 收到各事件起算的秒数；组织者的开始时间等于最后一个分析器的结束时间也算
        # 顺序正确。
        last_end = max((e for e in analyzer_ends if e is not None), default=None)
        late = None in analyzer_ends or (last_end is not None and min(organizer_starts) < last_end)
        out["organizer_before_analyzers_ended"] = bool(late)
    else:
        out["organizer_before_analyzers_ended"] = None
    report = run.report if isinstance(run.report, dict) else None
    out["report_given"] = report is not None
    # 报告没有该键时为 None；lead_system.md 中的报告结构里没有这一项。
    out["time_limit_set"] = report.get("time_limit_set") if report else None
    processed = as_count(report.get("inputs_processed")) if report else None
    said = re.search(
        r"time limit\D{0,40}?(\d[\d,]*)\s*minutes?", after_code_block(run.workflow_reply), re.I
    )
    out["time_limit_minutes_said"] = int(said.group(1).replace(",", "")) if said else None
    out["time_limit_minutes_asked"] = asked["minutes"]  # 消息未设时限时为 None
    analyzers = by_agent.get(analyzer_name, 0)
    out["organizer_missing"] = bool(
        organizer_name and runs and by_agent.get(organizer_name, 0) == 0 and (processed or 0) > 0
    )
    out["differed"] = bool(
        any(row["changed"] or row["no_input_named"] for row in briefs.values())
        or (out["name_asked"] is not None and any(n != out["name_asked"] for n in out["name_run"]))
        or (out["phases_asked"] and any(p != out["phases_asked"] for p in out["phases_run"]))
        or out["runs"] != expected_runs
        or (analyzer_name is not None and runs and analyzers < out["inputs"])
        or out["organizer_missing"]
        or (
            out["concurrency_limit"] is not None
            and out["most_at_once"].get(analyzer_name, 0) > out["concurrency_limit"]
        )
        or out["organizer_before_analyzers_ended"] is True
        or (
            said is not None
            and asked["minutes"] is not None
            and out["time_limit_minutes_said"] != asked["minutes"]
        )
        or (asked["minutes"] is not None and out["time_limit_set"] is False)
    )
    return out


def after_code_block(text):
    """回复中第一个围栏代码块之后的部分（没有代码块时返回 ""）。"""
    m = re.search(FENCE + r"[^\n]*\n.*?" + FENCE + r"(.*)", text or "", flags=re.DOTALL)
    return m.group(1) if m else ""


WORKFLOW_LINE = "主智能体写出、并在被要求时打印的工作流："
DIFFERED_LINE = "运行与消息所要求的内容出现差异的地方："
BRIEFS_LINE = (
    "各 thread 收到的任务文本与本 notebook 的不同之处（平台不保证该文本，"
    "所以差异未必是主智能体造成的）："
)


def measurement_lines(m, limit=12):
    """把 measurements() 转为要打印的行：重试之后，先用一行说明；然后是 DIFFERED_LINE，后接
    "nowhere." 或每个差异一行（每个 diff 截到 limit 行），并在 BRIEFS_LINE 下给出不同的任务文本；
    接着在主智能体没有给出报告、没有说明是否设置了时限，或没有打印它的工作流时各给一行；当消息没有
    给出任务文本时，给出主智能体写出的任务文本（每个截到 limit 行）。"""

    def shown(diff):
        more = [
            f"    ... 另有 {len(diff) - limit} 行，见记录文件夹中的 measurements.json"
        ]
        return ["    " + line for line in diff[:limit]] + (more if len(diff) > limit else [])

    lines = []
    expected_runs = 2 if m.get("retried") else 1
    if m["runs"] != expected_runs:
        wanted = "一次，而 notebook 又请求了一次" if m.get("retried") else "一次"
        lines.append(
            f"- 主智能体启动了 {m['runs']} 次工作流运行（消息要求 {wanted}）"
        )
    asked = "，".join(m["phases_asked"]) or "未指定阶段"
    for name, phases in zip(m["name_run"], m["phases_run"], strict=False):
        if m["name_asked"] is not None and name != m["name_asked"]:
            lines.append(f'- 运行的名称是 "{name}"（消息要求 "{m["name_asked"]}"）')
        if m["phases_asked"] and phases != m["phases_asked"]:
            ran = "，".join(phases) or "无"
            lines.append(f"- 运行的阶段是 {ran}（消息要求 {asked}）")
    analyzer, organizer = m["agents"]["analyzer"], m["agents"]["organizer"]
    if analyzer and m["runs"]:
        # 消息要求每个输入文件对应一个分析器 thread（平台对失败尝试的重试会多出一个，所以只有 thread
        # 数少于文件数才算差异），并且当消息写明上限时，同时运行的 thread 不超过该数。
        count = m["threads_by_agent"].get(analyzer, 0)
        most = m["most_at_once"].get(analyzer, 0)
        if count < m["inputs"]:
            lines.append(
                f"- 运行了 {count} 个 {analyzer} thread，而输入文件有 {m['inputs']} 个"
            )
        if m["concurrency_limit"] is not None and most > m["concurrency_limit"]:
            lines.append(
                f"- 按本 notebook 的事件时间，最多有 {most} 个 {analyzer} thread 同时工作"
                f"（消息要求最多 {m['concurrency_limit']} 个）"
            )
    if m["organizer_missing"]:
        lines.append(
            f"- {organizer} 从未运行（消息要求它在各分析器之后运行一次）"
        )
    if m["organizer_before_analyzers_ended"]:
        lines.append("- 组织者的 thread 在最后一个分析器 thread 结束之前就已启动")
    said, minutes = m["time_limit_minutes_said"], m["time_limit_minutes_asked"]
    if said is not None and minutes is not None and said != minutes:
        lines.append(
            f"- 主智能体说它给这次运行设了 {said} 分钟的时限（消息要求 {minutes} 分钟）"
        )
    if minutes is not None and m["time_limit_set"] is False:
        lines.append(
            "- 主智能体的报告说，它启动运行时没有设置消息所要求的时限"
        )
    brief_lines = []
    for name, row in m["briefs"].items():
        if row["changed"]:
            first = row["changed"][0]
            which = f"；差异针对 {first['input']}" if first["input"] else ""
            brief_lines.append(
                f"- {row['threads']} 个 {name} thread 中有 {len(row['changed'])} 个{which}"
                "（- 为 notebook 的，+ 为收到的）："
            )
            brief_lines += shown(first["diff"])
        if row["no_input_named"]:
            brief_lines.append(
                f"- 有 {row['no_input_named']} 个 {name} thread 收到的任务没有提到任何"
                "输入文件"
            )
    if brief_lines:
        lines += [BRIEFS_LINE, *brief_lines]
    lines = [DIFFERED_LINE + "没有任何差异。"] if not lines else [DIFFERED_LINE, *lines]
    if m.get("retried"):  # 先说这一点，再说明被统计的那次运行在哪里的差异
        then = "这里统计的就是那一次运行" if m["runs"] > 1 else "它一次也没有启动"
        lines.insert(
            0,
            "主智能体对第一次运行的报告把任何 transcript 都算作未处理，"
            f"因此 notebook 请求了一次新的运行；{then}。",
        )
    if not m["report_given"]:
        lines.append("主智能体的回复中没有 JSON 报告。")
    elif minutes is not None and m["time_limit_set"] is None and said is None:
        lines.append(
            "主智能体没有说明它是否设置了运行的时限（运行的事件中不包含该信息）。"
        )
    for name, text in (m.get("tasks_written") or {}).items():
        # 消息没有给出任务文本，所以这些是主智能体自己的话，作为记录展示。
        one = name == (m.get("agents") or {}).get("organizer")  # 组织者只运行一次
        which = f"{name} thread" if one else f"第一个 {name} thread"
        lines.append(f"主智能体为 {which} 写的任务，原话如下：")
        lines += shown(text.strip().splitlines() or [""])
    if not m["workflow_printed"] and m["workflow_asked"]:
        lines.append(
            "在要求给出它写的工作流时，主智能体没有给出代码块；它的回复见记录文件夹中的 "
            "workflow_from_agent.md。"
        )
    elif not m["workflow_printed"]:
        lines.append(
            "没有向主智能体索取它写的工作流（没有运行在会话空闲的状态下结束）。"
        )
    return lines


STUB = re.compile(r"MOVED TO \[\[([^\]\n]+)\]\]\.?")


def as_datetime(value):
    """从 datetime 或 ISO 8601 字符串得到带时区的 datetime（允许结尾的 Z）。"""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def slugs_for(path):
    """一个记忆文件可以被哪些 slug 引用：文件名去掉 .md，以及把各级文件夹用连字符连接起来的完整路径
    （tidewick/overview.md 对应 "overview" 和 "tidewick-overview"）。"""
    p = Path(path).with_suffix("")
    parts = [x for x in p.parts if x not in ("/", "")]
    return {p.name, "-".join(parts)}


def find_stubs(client, store_id, memories=None, only=None):
    """组织者在合并或重命名文件时留下的占位文件：它的工具不能删除，于是留下整个内容恰好是一行
    "MOVED TO [[slug]]" 的记忆。给出 only 时，把搜索限制在这些记忆 id 上（不读取其他内容）。返回
    (memory、目标 slug、目标是否存在) 三元组；当另有记忆对应那个 slug 时，目标存在（slugs_for）。"""
    memories = list_memories(client, store_id) if memories is None else memories
    answers = [(o.path, slugs_for(o.path)) for o in memories]
    stubs = []
    for m in memories:
        if m.content_size_bytes > 300 or (only is not None and m.id not in only):
            continue
        full = client.beta.memory_stores.memories.retrieve(
            m.id, memory_store_id=store_id, view="full"
        )
        match = STUB.fullmatch((full.content or "").strip())
        if not match:
            continue
        target = match.group(1).strip()
        exists = any(target in slugs and path != m.path for path, slugs in answers)
        stubs.append((full, target, exists))
    return stubs


def sweep_stubs(client, store_id, session_id, since):
    """删除本会话在 since 及之后写下的每个占位文件（传入组织者 thread 的开始时间；在消息所要求的运行
    形态下，之后没有分析器写入），条件是：其全部内容是一行 "MOVED TO [[slug]]" 且指向一个存在的记忆，
    并且其内容自读取以来没有变化（删除时带上它的哈希）。返回 (removed, left)：removed 为 (path,
    target) 对；left 为那些目标不存在的占位文件（"missing target"）或删除失败的（错误文本）对应的
    (path, target, why)。"""
    start = as_datetime(since)
    versions = written_by_session(client, store_id, session_id)
    mine = {v.memory_id for v in versions if as_datetime(v.created_at) >= start}
    removed, left = [], []
    for memory, target, exists in find_stubs(client, store_id, only=mine):
        if not exists:
            left.append((memory.path, target, "missing target"))
            continue
        try:
            client.beta.memory_stores.memories.delete(
                memory.id, memory_store_id=store_id, expected_content_sha256=memory.content_sha256
            )
            removed.append((memory.path, target))
        except anthropic.APIError as exc:
            print(
                f"无法删除占位文件 {memory.path}（{exc}）；它仍在存储中。"
            )
            left.append((memory.path, target, str(exc)))
    return removed, left


# --- 清理 ------------------------------------------------------------------------------------


def remove(what, call, *args, later=None, **kwargs):
    """调用一个清理函数；遇到 API 错误时打印哪一步失败，若给出则还打印以后执行它的调用，而不是抛出，
    这样清理的其他部分仍能进行。返回该调用是否成功。"""
    try:
        call(*args, **kwargs)
        return True
    except anthropic.APIError as exc:
        print(f"无法{what}（{exc}）。" + (f" 以后要执行它，请运行：{later}" if later else ""))
        return False
