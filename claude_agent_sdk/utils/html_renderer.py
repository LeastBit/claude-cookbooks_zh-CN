"""
用于 Jupyter notebook 展示的 HTML 渲染工具。

本模块为多种内容类型提供带样式的 HTML 卡片渲染，
专为在 Jupyter notebook 中配合 Claude Agent SDK 使用而设计。

支持的内容类型：
- 图片（文件路径会转换为 base64）
- Pandas DataFrame 与 Series
- 智能体消息列表（提取最终的助手回复）
- 通用 Python 对象（dict、list、字符串）
"""

import base64
import html
import pprint
from typing import Any

# 可选依赖，均带优雅降级
HTML: Any = None
display: Any = None
pd: Any = None
markdown: Any = None

try:
    import pandas as pd
except ImportError:
    pass

try:
    from IPython.display import HTML, display
except ImportError:

    def display(obj: Any) -> None:
        """非 Jupyter 环境下的降级展示。"""
        print(obj.data if hasattr(obj, "data") else obj)

    class _HTML:
        """非 Jupyter 环境下的降级 HTML 包装。"""

        def __init__(self, data: Any):
            self.data = data

    HTML = _HTML

try:
    import markdown as _markdown

    markdown = _markdown
except ImportError:
    pass


# ─────────────────────────────────────────────────────────────────────────────
# CSS 常量
# ─────────────────────────────────────────────────────────────────────────────

CARD_CSS = """
<style>
.pretty-card {
    font-family: ui-sans-serif, system-ui;
    border: 2px solid transparent;
    border-radius: 14px;
    padding: 14px 16px;
    margin: 10px 0;
    background: linear-gradient(#fff, #fff) padding-box,
                linear-gradient(135deg, #3b82f6, #9333ea) border-box;
    color: #111;
    box-shadow: 0 4px 12px rgba(0,0,0,.08);
}
.pretty-title {
    font-weight: 700;
    margin-bottom: 8px;
    font-size: 14px;
    color: #111;
}
.pretty-card pre,
.pretty-card code {
    background: #f3f4f6;
    color: #111;
    padding: 8px;
    border-radius: 8px;
    display: block;
    overflow-x: auto;
    font-size: 13px;
    white-space: pre-wrap;
}
.pretty-card img {
    max-width: 100%;
    height: auto;
    border-radius: 8px;
}
/* 表格：pandas 生成的（.pretty-table）与 markdown 渲染的都适用 */
.pretty-card table {
    border-collapse: collapse;
    width: 100%;
    font-size: 13px;
    color: #111;
    margin: 0.5em 0;
}
.pretty-card th,
.pretty-card td {
    border: 1px solid #e5e7eb;
    padding: 6px 8px;
    text-align: left;
}
.pretty-card th {
    background: #f9fafb;
    font-weight: 600;
}
/* Markdown 标题 */
.pretty-card h1, .pretty-card h2, .pretty-card h3, .pretty-card h4 {
    margin: 0.5em 0 0.3em 0;
    color: #111;
}
.pretty-card h1 { font-size: 1.4em; }
.pretty-card h2 { font-size: 1.2em; }
.pretty-card h3 { font-size: 1.1em; }
/* Markdown 列表与段落 */
.pretty-card ul, .pretty-card ol {
    margin: 0.5em 0;
    padding-left: 1.5em;
}
.pretty-card p {
    margin: 0.5em 0;
}
.pretty-card hr {
    border: none;
    border-top: 1px solid #e5e7eb;
    margin: 1em 0;
}
</style>
"""


# ─────────────────────────────────────────────────────────────────────────────
# 内容类型检测
# ─────────────────────────────────────────────────────────────────────────────


def _is_message_list(content: Any) -> bool:
    """
    检查 content 是否为 SDK 消息对象列表。

    使用鸭子类型来判断是否为类消息对象，
    而不是依赖脆弱的类名字符串匹配。
    """
    if not isinstance(content, list) or not content:
        return False

    # 检查是否有元素看起来像消息（有 content 属性且类名像消息）
    for item in content[-3:]:  # 只看最后几项以提高效率
        class_name = getattr(item, "__class__", type(None)).__name__
        if "Message" in class_name and hasattr(item, "content"):
            return True
    return False


def _is_dataframe(content: Any) -> bool:
    """检查 content 是否为 pandas DataFrame。"""
    return pd is not None and isinstance(content, pd.DataFrame)


def _is_series(content: Any) -> bool:
    """检查 content 是否为 pandas Series。"""
    return pd is not None and isinstance(content, pd.Series)


# ─────────────────────────────────────────────────────────────────────────────
# 内容渲染器
# ─────────────────────────────────────────────────────────────────────────────


def _image_to_base64(image_path: str) -> str:
    """把图片文件转换为 base64 编码字符串。"""
    with open(image_path, "rb") as img_file:
        return base64.b64encode(img_file.read()).decode("utf-8")


def _render_image(image_path: str) -> str:
    """
    把图片路径渲染为带 base64 编码的 HTML img 标签。

    参数：
        image_path：图片文件的路径

    返回：
        内嵌 base64 图片的 HTML 字符串
    """
    b64 = _image_to_base64(image_path)
    return (
        f'<img src="data:image/png;base64,{b64}" '
        f'alt="Image" style="max-width:100%; height:auto; border-radius:8px;">'
    )


def _render_dataframe(df: Any) -> str:
    """
    把 pandas DataFrame 渲染为 HTML 表格。

    参数：
        df：pandas DataFrame

    返回：
        HTML 表格字符串
    """
    result: str = df.to_html(classes="pretty-table", index=False, border=0, escape=True)
    return result


def _render_series(series: Any) -> str:
    """
    把 pandas Series 渲染为 HTML 表格。

    参数：
        series：pandas Series

    返回：
        HTML 表格字符串
    """
    result: str = series.to_frame().to_html(classes="pretty-table", border=0, escape=True)
    return result


def _render_message_list(messages: list[Any]) -> str:
    """
    从消息列表中提取并渲染最终的助手文本。

    从后往前遍历消息，找到最后一条带文本内容的 AssistantMessage，
    然后渲染它（若可用则走 markdown）。

    参数：
        messages：SDK 消息对象列表

    返回：
        渲染后的 HTML 字符串
    """
    final_text = None

    for msg in reversed(messages):
        class_name = msg.__class__.__name__
        if "Assistant" in class_name and hasattr(msg, "content") and msg.content:
            for block in msg.content:
                if hasattr(block, "text"):
                    final_text = block.text
                    break
            if final_text:
                break

    if final_text:
        return _render_markdown_text(final_text)

    # 降级：格式化整个列表
    return _render_code_block(pprint.pformat(messages))


def _render_markdown_text(text: str) -> str:
    """
    若 markdown 库可用，则把文本渲染为 markdown HTML。

    启用表格、围栏代码块以及其他常见 markdown 特性的扩展。

    参数：
        text：纯文本，可能包含 markdown

    返回：
        HTML 字符串
    """
    if markdown is not None:
        result: str = markdown.markdown(
            text,
            extensions=["tables", "fenced_code", "nl2br", "sane_lists"],
        )
        return result
    # 降级：保留空白并转义 HTML
    return f"<pre style='white-space: pre-wrap;'>{html.escape(text)}</pre>"


def _render_code_block(content: str) -> str:
    """
    把内容渲染为代码块。

    参数：
        content：要在代码块中展示的字符串

    返回：
        HTML pre/code 块字符串
    """
    return f"<pre><code>{html.escape(content)}</code></pre>"


def _render_generic(content: Any) -> str:
    """
    渲染通用内容（dict、list、字符串及其他对象）。

    参数：
        content：任意 Python 对象

    返回：
        HTML 字符串表示
    """
    if isinstance(content, (list, dict)):
        return _render_code_block(pprint.pformat(content))
    elif isinstance(content, str):
        return _render_code_block(content)
    else:
        return _render_code_block(str(content))


# ─────────────────────────────────────────────────────────────────────────────
# 公共 API
# ─────────────────────────────────────────────────────────────────────────────


def render_content(content: Any, is_image: bool = False) -> str:
    """
    检测内容类型并渲染为 HTML。

    这是内容路由的主函数，会根据内容类型
    分派给相应的渲染器。

    参数：
        content：要渲染的内容（图片路径、DataFrame、消息等）
        is_image：若为 True，则把字符串内容当作图片路径处理

    返回：
        渲染后的 HTML 字符串
    """
    # 图片渲染（显式标志）
    if is_image and isinstance(content, str):
        return _render_image(content)

    # Pandas DataFrame
    if _is_dataframe(content):
        return _render_dataframe(content)

    # Pandas Series
    if _is_series(content):
        return _render_series(content)

    # SDK 消息列表
    if _is_message_list(content):
        return _render_message_list(content)

    # 通用降级
    return _render_generic(content)


def display_card(content: str, title: str | None = None) -> None:
    """
    在带样式的卡片中展示已渲染的 HTML 内容。

    参数：
        content：已渲染的 HTML 内容
        title：可选的卡片标题
    """
    title_html = f'<div class="pretty-title">{html.escape(title)}</div>' if title else ""
    card_html = f'<div class="pretty-card">{title_html}{content}</div>'
    display(HTML(CARD_CSS + card_html))


def display_agent_response(messages: list[Any], title: str = "智能体响应") -> None:
    """
    在带样式的卡片中展示对话的最终助手回复。

    从智能体的消息历史中提取最后一条文本回复，
    并以 markdown 格式渲染在美观的卡片中。

    参数：
        messages：来自智能体对话的 SDK 消息对象列表
        title：卡片标题（默认："智能体响应"）

    示例：
        >>> async for msg in query(prompt="Research AI trends", ...):
        ...     messages.append(msg)
        >>> display_agent_response(messages)
    """
    if not _is_message_list(messages):
        raise TypeError(
            "期望传入 SDK 消息对象列表。"
            "其他内容类型请使用 display_card() 或 render_content()。"
        )
    rendered = _render_message_list(messages)
    display_card(rendered, title)


# ─────────────────────────────────────────────────────────────────────────────
# 对话时间线（HTML）
# ─────────────────────────────────────────────────────────────────────────────

TIMELINE_CSS = """
<style>
.conversation-timeline {
    font-family: ui-sans-serif, system-ui;
    max-width: 900px;
    margin: 1em 0;
}
.timeline-header {
    background: linear-gradient(135deg, #3b82f6, #9333ea);
    color: white;
    padding: 12px 16px;
    border-radius: 12px 12px 0 0;
    font-weight: 700;
    font-size: 14px;
}
.timeline-body {
    border: 1px solid #e5e7eb;
    border-top: none;
    border-radius: 0 0 12px 12px;
    padding: 12px;
    background: #fafafa;
}
.msg-block {
    margin: 8px 0;
    padding: 10px 12px;
    border-radius: 8px;
    background: white;
    border-left: 3px solid #e5e7eb;
}
.msg-block.system { border-left-color: #6b7280; }
.msg-block.assistant { border-left-color: #3b82f6; }
.msg-block.tool { border-left-color: #10b981; background: #f0fdf4; }
.msg-block.subagent { border-left-color: #9333ea; background: #faf5ff; }
.msg-block.result { border-left-color: #f59e0b; background: #fffbeb; }
.msg-label {
    font-size: 11px;
    font-weight: 600;
    text-transform: uppercase;
    color: #6b7280;
    margin-bottom: 4px;
}
.msg-content {
    font-size: 13px;
    color: #111;
}
.msg-content pre {
    background: #f3f4f6;
    padding: 8px;
    border-radius: 6px;
    overflow-x: auto;
    font-size: 12px;
}
.tool-list {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    margin-top: 4px;
}
.tool-badge {
    background: #e0f2fe;
    color: #0369a1;
    padding: 2px 8px;
    border-radius: 4px;
    font-size: 11px;
    font-family: monospace;
}
.stats-bar {
    display: flex;
    gap: 16px;
    padding: 10px 12px;
    background: #f9fafb;
    border-radius: 8px;
    font-size: 12px;
    color: #374151;
    margin-top: 8px;
}
.stat-item { display: flex; gap: 4px; }
.stat-label { color: #6b7280; }
</style>
"""


def _extract_model_from_messages(messages: list[Any]) -> str | None:
    """从消息中提取模型标识符。"""
    for msg in messages:
        msg_type = msg.__class__.__name__
        if msg_type == "SystemMessage":
            if hasattr(msg, "data") and isinstance(msg.data, dict):
                if "model" in msg.data:
                    return str(msg.data["model"])
        if msg_type == "ResultMessage":
            if hasattr(msg, "model"):
                return str(msg.model)
    return None


def _format_tool_badge(tool_name: str, tool_input: dict | None = None) -> str:
    """把工具调用格式化为 HTML 徽章。"""
    info = tool_name
    if tool_input:
        if tool_name == "WebSearch" and "query" in tool_input:
            info = f'{tool_name}: "{tool_input["query"][:30]}..."'
        elif tool_name == "Read" and "file_path" in tool_input:
            filename = tool_input["file_path"].split("/")[-1]
            info = f"{tool_name}: {filename}"
    return f'<span class="tool-badge">{html.escape(info)}</span>'


def visualize_conversation_html(messages: list[Any]) -> None:
    """
    把完整对话渲染为带样式的 HTML 时间线。

    以适合 Jupyter notebook 的美观形式展示系统初始化、工具调用、
    助手回复与子代理委派。

    参数：
        messages：SDK 消息对象列表
    """
    if not messages:
        return

    model = _extract_model_from_messages(messages)
    blocks: list[str] = []
    pending_tools: list[str] = []

    def flush_tools() -> None:
        nonlocal pending_tools
        if pending_tools:
            tools_html = "".join(pending_tools)
            blocks.append(
                f'<div class="msg-block tool">'
                f'<div class="msg-label">🔧 工具</div>'
                f'<div class="tool-list">{tools_html}</div>'
                f"</div>"
            )
            pending_tools = []

    for msg in messages:
        msg_type = msg.__class__.__name__

        if msg_type == "SystemMessage":
            session_id = ""
            if hasattr(msg, "data") and isinstance(msg.data, dict):
                if "session_id" in msg.data:
                    session_id = f"（{msg.data['session_id'][:8]}...）"
            blocks.append(
                f'<div class="msg-block system">'
                f'<div class="msg-label">⚙️ 系统</div>'
                f'<div class="msg-content">已初始化{session_id}</div>'
                f"</div>"
            )

        elif msg_type == "AssistantMessage":
            if not msg.content:
                continue

            for block in msg.content:
                if hasattr(block, "text"):
                    flush_tools()
                    text_html = _render_markdown_text(block.text)
                    blocks.append(
                        f'<div class="msg-block assistant">'
                        f'<div class="msg-label">🤖 助手</div>'
                        f'<div class="msg-content">{text_html}</div>'
                        f"</div>"
                    )
                elif hasattr(block, "name"):
                    tool_name = block.name
                    tool_input = block.input if hasattr(block, "input") else {}

                    if tool_name in ("Agent", "Task"):  # 子代理工具（SDK 0.2 之前叫 "Task"）
                        flush_tools()
                        subagent_type = (
                            tool_input.get("subagent_type", "unknown") if tool_input else "unknown"
                        )
                        description = tool_input.get("description", "") if tool_input else ""
                        blocks.append(
                            f'<div class="msg-block subagent">'
                            f'<div class="msg-label">🚀 子代理：{html.escape(subagent_type)}</div>'
                            f'<div class="msg-content">{html.escape(description)}</div>'
                            f"</div>"
                        )
                    else:
                        pending_tools.append(_format_tool_badge(tool_name, tool_input))

        elif msg_type == "ResultMessage":
            flush_tools()

            # 构建统计信息
            stats_html = ""
            stats = []
            if hasattr(msg, "num_turns") and msg.num_turns:
                stats.append(
                    f'<span class="stat-item"><span class="stat-label">轮数：</span> {msg.num_turns}</span>'
                )
            if hasattr(msg, "usage") and msg.usage:
                total = msg.usage.get("input_tokens", 0) + msg.usage.get("output_tokens", 0)
                stats.append(
                    f'<span class="stat-item"><span class="stat-label">token 数：</span> {total:,}</span>'
                )
            if hasattr(msg, "total_cost_usd") and msg.total_cost_usd:
                stats.append(
                    f'<span class="stat-item"><span class="stat-label">成本：</span> ${msg.total_cost_usd:.2f}</span>'
                )
            if hasattr(msg, "duration_ms") and msg.duration_ms:
                stats.append(
                    f'<span class="stat-item"><span class="stat-label">耗时：</span> {msg.duration_ms / 1000:.1f}s</span>'
                )

            if stats:
                stats_html = f'<div class="stats-bar">{" ".join(stats)}</div>'

            blocks.append(
                f'<div class="msg-block result">'
                f'<div class="msg-label">✅ 完成</div>'
                f"{stats_html}"
                f"</div>"
            )

    # 组装时间线
    model_text = f" • {model}" if model else ""
    timeline_html = f"""
    {TIMELINE_CSS}
    <div class="conversation-timeline">
        <div class="timeline-header">🤖 智能体对话时间线{model_text}</div>
        <div class="timeline-body">
            {"".join(blocks)}
        </div>
    </div>
    """
    display(HTML(timeline_html))
