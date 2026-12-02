"""
独立的 Claude API 响应可视化器
"""

import json
from typing import Any

from rich.console import Console
from rich.panel import Panel
from rich.syntax import Syntax
from rich.text import Text
from rich.tree import Tree


class ParsedContent:
    """表示从 Claude 消息中解析出的内容块。"""

    def __init__(self, content_type: str, data: dict[str, Any]):
        self.type = content_type
        self.data = data


class ParsedMessage:
    """表示带有元数据的已解析 Claude 消息。"""

    def __init__(
        self,
        role: str,
        content: list[ParsedContent],
        model: str | None = None,
        stop_reason: str | None = None,
        usage: dict[str, int] | None = None,
    ):
        self.role = role
        self.content = content
        self.model = model
        self.stop_reason = stop_reason
        self.usage = usage or {}


def parse_content_block(block: dict[str, Any] | Any) -> ParsedContent:
    """解析消息中的单个内容块。"""
    # 处理字典格式（来自 JSON）
    if isinstance(block, dict):
        content_type = block.get("type", "unknown")
        return ParsedContent(content_type, block)

    # 处理 Anthropic SDK 对象
    if hasattr(block, "type"):
        content_type = block.type
        # 转换为字典，便于访问
        if hasattr(block, "model_dump"):
            data = block.model_dump()
        elif hasattr(block, "dict"):
            data = block.dict()
        else:
            data = {"raw": str(block)}
        return ParsedContent(content_type, data)

    # 纯文本字符串的兜底处理
    if isinstance(block, str):
        return ParsedContent("text", {"text": block})

    return ParsedContent("unknown", {"raw": str(block)})


def parse_response(response: dict[str, Any] | Any) -> ParsedMessage:
    """将 Claude API 响应解析为结构化格式。"""
    # 处理字典格式（来自 JSON）
    if isinstance(response, dict):
        role = response.get("role", "unknown")
        content_blocks = response.get("content", [])
        model = response.get("model")
        stop_reason = response.get("stop_reason")
        usage = response.get("usage", {})

        parsed_content = [parse_content_block(block) for block in content_blocks]

        return ParsedMessage(
            role=role,
            content=parsed_content,
            model=model,
            stop_reason=stop_reason,
            usage=usage,
        )

    # 处理 Anthropic SDK 的 Message 对象
    if hasattr(response, "content"):
        role = getattr(response, "role", "unknown")
        content_blocks = response.content
        model = getattr(response, "model", None)
        stop_reason = getattr(response, "stop_reason", None)

        # 提取用量统计
        usage = {}
        if hasattr(response, "usage"):
            usage_obj = response.usage
            if hasattr(usage_obj, "input_tokens"):
                usage["input_tokens"] = usage_obj.input_tokens
            if hasattr(usage_obj, "output_tokens"):
                usage["output_tokens"] = usage_obj.output_tokens

        parsed_content = [parse_content_block(block) for block in content_blocks]

        return ParsedMessage(
            role=role,
            content=parsed_content,
            model=model,
            stop_reason=stop_reason,
            usage=usage,
        )

    raise ValueError(f"不支持的响应类型：{type(response)}")


def format_json(data: Any, max_length: int = 500) -> str:
    """将数据格式化为 JSON 字符串，过长时截断。"""
    json_str = json.dumps(data, indent=2)
    if len(json_str) > max_length:
        json_str = json_str[:max_length] + "\n  ...（已截断）"
    return json_str


def render_text_content(content: ParsedContent, tree: Tree) -> None:
    """渲染文本内容块。"""
    text = content.data.get("text", "")
    if text:
        # 截断超长文本
        if len(text) > 1000:
            text = text[:1000] + "\n...（已截断）"
        text_node = tree.add("[cyan]文本[/cyan]")
        text_node.add(Text(text, style="white"))


def render_tool_use(content: ParsedContent, tree: Tree) -> None:
    """渲染 tool_use 内容块。"""
    tool_name = content.data.get("name", "unknown")
    tool_id = content.data.get("id", "")
    tool_input = content.data.get("input", {})
    caller = content.data.get("caller", {})

    tool_node = tree.add(f"[yellow]工具使用：[/yellow] [bold yellow]{tool_name}[/bold yellow]")

    if tool_id:
        tool_node.add(f"[dim white]ID：[/dim white] {tool_id}")

    # 在可获取时显示调用方类型
    if caller:
        caller_type = caller.get("type", "unknown")
        if caller_type == "code_execution_20250825":
            caller_label = "代码执行环境"
        elif caller_type == "direct":
            caller_label = "模型（直接调用）"
        else:
            caller_label = caller_type
        tool_node.add(f"[dim white]调用方：[/dim white] {caller_label}")

    if tool_input:
        input_node = tool_node.add("[green]输入：[/green]")
        json_syntax = Syntax(format_json(tool_input), "json", theme="monokai", line_numbers=False)
        input_node.add(json_syntax)


def render_server_tool_use(content: ParsedContent, tree: Tree) -> None:
    """渲染 server_tool_use 内容块。"""
    tool_id = content.data.get("id", "")
    tool_input = content.data.get("input", {})
    caller = content.data.get("caller", {})

    server_node = tree.add("[yellow]服务端工具使用[/yellow]")

    if tool_id:
        server_node.add(f"[dim white]ID：[/dim white] {tool_id}")

    if caller:
        caller_type = caller.get("type", "unknown")
        server_node.add(f"[dim white]调用方：[/dim white] {caller_type}")

    # 在可获取时显示输入中的代码
    if tool_input:
        code = tool_input.get("code")
        if code:
            code_node = server_node.add("[green]代码：[/green]")
            if len(code) > 1000:
                code = code[:1000] + "\n...（已截断）"
            code_syntax = Syntax(code, "python", theme="monokai", line_numbers=True)
            code_node.add(code_syntax)
        else:
            input_node = server_node.add("[green]输入：[/green]")
            json_syntax = Syntax(
                format_json(tool_input), "json", theme="monokai", line_numbers=False
            )
            input_node.add(json_syntax)


def render_tool_result(content: ParsedContent, tree: Tree) -> None:
    """渲染 tool_result 内容块。"""
    tool_id = content.data.get("tool_use_id", "")
    is_error = content.data.get("is_error", False)
    result_content = content.data.get("content", "")

    status = "[red]错误[/red]" if is_error else "[green]成功[/green]"
    result_node = tree.add(f"[yellow]工具结果：[/yellow] {status}")

    if tool_id:
        result_node.add(f"[dim white]工具使用 ID：[/dim white] {tool_id}")

    if result_content:
        if isinstance(result_content, list):
            for item in result_content:
                if isinstance(item, dict) and item.get("type") == "text":
                    text = item.get("text", "")
                    if text:
                        output_node = result_node.add("[cyan]输出：[/cyan]")
                        if len(text) > 1000:
                            text = text[:1000] + "\n...（已截断）"
                        output_node.add(Text(text, style="white"))
                else:
                    output_node = result_node.add("[cyan]输出：[/cyan]")
                    output_node.add(str(item))
        else:
            output_node = result_node.add("[cyan]输出：[/cyan]")
            text = str(result_content)
            if len(text) > 1000:
                text = text[:1000] + "\n...（已截断）"
            output_node.add(Text(text, style="white"))


def render_code_execution_result(content: ParsedContent, tree: Tree) -> None:
    """渲染 code_execution_tool_result 内容块。"""
    nested_content = content.data.get("content", {})

    if isinstance(nested_content, dict):
        return_code = nested_content.get("return_code", 0)
        stdout = nested_content.get("stdout", "")
        stderr = nested_content.get("stderr", "")

        status = (
            f"[green]成功（退出码 {return_code}）[/green]"
            if return_code == 0
            else f"[red]错误（退出码 {return_code}）[/red]"
        )
        result_node = tree.add(f"[yellow]代码执行结果：[/yellow] {status}")

        if stdout:
            stdout_node = result_node.add("[green]stdout：[/green]")
            if len(stdout) > 2000:
                stdout = stdout[:2000] + "\n...（已截断）"
            stdout_node.add(Text(stdout, style="white"))

        if stderr:
            stderr_node = result_node.add("[red]stderr：[/red]")
            if len(stderr) > 2000:
                stderr = stderr[:2000] + "\n...（已截断）"
            stderr_node.add(Text(stderr, style="white"))

        if not stdout and not stderr:
            result_node.add("[dim white]（无输出）[/dim white]")
    else:
        result_node = tree.add("[yellow]代码执行结果[/yellow]")
        json_syntax = Syntax(format_json(content.data), "json", theme="monokai", line_numbers=False)
        result_node.add(json_syntax)


def render_content_block(content: ParsedContent, tree: Tree) -> None:
    """按类型渲染单个内容块。"""
    if content.type == "text":
        render_text_content(content, tree)
    elif content.type == "tool_use":
        render_tool_use(content, tree)
    elif content.type == "tool_result":
        render_tool_result(content, tree)
    elif content.type == "server_tool_use":
        render_server_tool_use(content, tree)
    elif content.type == "code_execution_tool_result":
        render_code_execution_result(content, tree)
    else:
        # 未知内容类型
        unknown_node = tree.add(f"[magenta]未知类型：[/magenta] {content.type}")
        json_syntax = Syntax(format_json(content.data), "json", theme="monokai", line_numbers=False)
        unknown_node.add(json_syntax)


def visualize_message(message: ParsedMessage, console: Console = None) -> None:
    """在终端中可视化一条 Claude API 消息。"""
    if console is None:
        console = Console()

    # 创建主树，并在标题中显示 token 用量
    usage_str = ""
    if message.usage:
        input_tokens = message.usage.get("input_tokens", 0)
        output_tokens = message.usage.get("output_tokens", 0)
        total_tokens = input_tokens + output_tokens
        usage_str = f" [dim white]│[/dim white] [magenta]tokens：[/magenta] [cyan]{input_tokens:,}[/cyan] 输入 • [green]{output_tokens:,}[/green] 输出 • [yellow]{total_tokens:,}[/yellow] 总计"

    tree = Tree(f"[bold cyan]Claude 消息[/bold cyan] ([green]{message.role}[/green]){usage_str}")

    # 添加元数据
    if message.model:
        tree.add(f"[dim white]模型：[/dim white] {message.model}")

    if message.stop_reason:
        tree.add(f"[dim white]停止原因：[/dim white] {message.stop_reason}")

    # 添加内容块
    if message.content:
        content_tree = tree.add(f"[bold white]内容[/bold white]（{len(message.content)} 个内容块）")
        for i, content in enumerate(message.content, 1):
            block_tree = content_tree.add(f"[dim white]内容块 {i}[/dim white]")
            render_content_block(content, block_tree)

    # 创建包含树的面板
    panel = Panel(
        tree,
        title="[bold]Claude API 响应[/bold]",
        border_style="cyan",
        expand=False,
    )

    console.print(panel)


class visualize:
    """
    Claude API 响应自动可视化的上下文管理器。

    用法：
        viz = visualize(auto_show=True)
        response = client.messages.create(...)
        viz.capture(response)
    """

    def __init__(self, auto_show: bool = True):
        """
        初始化可视化器。

        参数：
            auto_show: 是否自动显示可视化结果（默认：True）
        """
        self.auto_show = auto_show
        self.responses = []
        self.console = Console()

    def capture(self, response: Any) -> None:
        """
        捕获一条响应用于可视化。

        参数：
            response: 要捕获的 Claude API 响应
        """
        self.responses.append(response)

        if self.auto_show:
            message = parse_response(response)
            visualize_message(message, self.console)

    def show_all(self) -> None:
        """显示所有已捕获的响应。"""
        for response in self.responses:
            message = parse_response(response)
            visualize_message(message, self.console)


def show_response(response: Any) -> None:
    """
    可视化单条响应的简单辅助函数。

    参数：
        response: Claude API 响应（Message 对象或字典）
    """
    message = parse_response(response)
    visualize_message(message)
