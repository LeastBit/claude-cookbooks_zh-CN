"""
Claude Agent SDK 对话的可视化工具。

本模块是各 notebook 中所有展示函数的 PUBLIC API：
- 实时活动追踪（print_activity）
- 对话时间线（visualize_conversation）
- 最终结果展示（print_final_result）
- 带样式的 HTML 卡片展示（display_agent_response）

用法示例::

    from utils.agent_visualizer import (
        print_activity,
        reset_activity_context,
        visualize_conversation,
        display_agent_response,
    )

    # 在智能体执行过程中追踪活动
    reset_activity_context()
    messages = []
    async for msg in agent.receive_response():
        print_activity(msg)
        messages.append(msg)

    # 展示结果（自动识别 Jupyter 与终端）
    visualize_conversation(messages)
    display_agent_response(messages)
"""

from typing import Any

from utils.html_renderer import display_agent_response, visualize_conversation_html

__all__ = [
    "display_agent_response",
    "print_activity",
    "print_final_result",
    "reset_activity_context",
    "visualize_conversation",
]


def _is_jupyter() -> bool:
    """
    检测当前是否运行在 Jupyter notebook 环境中。

    在 Jupyter notebook/lab 中返回 True，在终端/脚本中返回 False。
    """
    try:
        from IPython import get_ipython

        shell = get_ipython()
        if shell is None:
            return False
        return bool(shell.__class__.__name__ == "ZMQInteractiveShell")
    except ImportError:
        return False
    except Exception:
        return False


# 制表符样式的配置常量
BOX_WIDTH = 58  # 主对话框的宽度
SUBAGENT_WIDTH = 54  # 子代理委派块的宽度（略窄，以形成视觉层次）

# 用于整洁排版的制表符字符
BOX_TOP = "╭" + "─" * BOX_WIDTH + "╮"
BOX_BOTTOM = "╰" + "─" * BOX_WIDTH + "╯"
BOX_DIVIDER = "├" + "─" * BOX_WIDTH + "┤"
BOX_SIDE = "│"
SUBAGENT_TOP = "┌" + "─" * SUBAGENT_WIDTH + "┐"
SUBAGENT_BOTTOM = "└" + "─" * SUBAGENT_WIDTH + "┘"
SUBAGENT_SIDE = "│"


def extract_model_from_messages(messages: list[Any]) -> str | None:
    """
    从消息列表中提取模型标识符。

    在 SystemMessage 或 ResultMessage 中查找模型信息。

    参数：
        messages：对话消息列表

    返回：
        模型标识符字符串；若未找到则返回 None
    """
    for msg in messages:
        msg_type = msg.__class__.__name__

        # 在 SystemMessage 中查找模型信息
        if msg_type == "SystemMessage":
            if hasattr(msg, "data") and isinstance(msg.data, dict):
                if "model" in msg.data:
                    return str(msg.data["model"])

        # 在 ResultMessage 中查找模型信息
        if msg_type == "ResultMessage":
            if hasattr(msg, "model"):
                return str(msg.model)

    return None


# 追踪子代理状态以用于活动展示
# 警告：这个全局状态并不是线程安全的。若在并发场景下使用本模块（例如多个 asyncio
# 任务同时处理不同对话），每个任务应在开始前调用 reset_activity_context()，并且要
# 意识到交错执行可能导致子代理追踪不正确。若需线程安全的用法，可考虑显式传递上下文
# 或使用 contextvars。
_subagent_context: dict[str, Any] = {
    "active": False,
    "name": None,
    "depth": 0,
}


def print_activity(msg: Any) -> None:
    """
    打印活动信息，并增强子代理的可见性。

    展示内容：
    - 主智能体的工具使用，带 🤖
    - 子代理调用，带 🚀 与子代理名称
    - 子代理内部的工具使用，带缩进的 📎

    示例::

        async for msg in agent.receive_response():
            print_activity(msg)  # 打印：🤖 正在使用：WebSearch()
            messages.append(msg)

    参数：
        msg：来自 Claude Agent SDK 响应流的消息对象
    """
    global _subagent_context

    if "Assistant" in msg.__class__.__name__:
        # 检查 content 是否存在且有元素
        if hasattr(msg, "content") and msg.content:
            first_block = msg.content[0]
            tool_name = first_block.name if hasattr(first_block, "name") else None

            if tool_name in ("Agent", "Task"):  # 子代理工具（SDK 0.2 之前叫 "Task"）
                # 从 Task 工具的输入中提取子代理详情
                if hasattr(first_block, "input") and first_block.input:
                    subagent_type = first_block.input.get("subagent_type", "unknown")
                    description = first_block.input.get("description", "")
                    _subagent_context["active"] = True
                    _subagent_context["name"] = subagent_type
                    _subagent_context["depth"] += 1

                    print(f"🚀 正在委派给子代理：{subagent_type}")
                    if description:
                        print(f"   └─ 任务：{description}")
                else:
                    print("🚀 正在委派给子代理...")
            elif tool_name:
                # 检查是否处于子代理上下文中
                if _subagent_context["active"]:
                    indent = "   " * _subagent_context["depth"]
                    print(f"{indent}📎 [{_subagent_context['name']}] 正在使用：{tool_name}()")
                else:
                    print(f"🤖 正在使用：{tool_name}()")
            else:
                if _subagent_context["active"]:
                    indent = "   " * _subagent_context["depth"]
                    print(f"{indent}📎 [{_subagent_context['name']}] 思考中...")
                else:
                    print("🤖 思考中...")
        else:
            if _subagent_context["active"]:
                indent = "   " * _subagent_context["depth"]
                print(f"{indent}📎 [{_subagent_context['name']}] 思考中...")
            else:
                print("🤖 思考中...")

    elif "User" in msg.__class__.__name__:
        # 检查这是否是 Task 工具的结果（子代理已完成）
        if hasattr(msg, "content") and msg.content:
            for result in msg.content if isinstance(msg.content, list) else [msg.content]:
                if isinstance(result, dict) and result.get("type") == "tool_result":
                    # 尝试判断这是否是 Task 的结果
                    content = result.get("content", "")
                    if isinstance(content, str) and (
                        "subagent" in content.lower() or _subagent_context["active"]
                    ):
                        if _subagent_context["active"]:
                            indent = "   " * _subagent_context["depth"]
                            print(f"{indent}✅ 子代理 [{_subagent_context['name']}] 已完成")
                            _subagent_context["depth"] = max(0, _subagent_context["depth"] - 1)
                            if _subagent_context["depth"] == 0:
                                _subagent_context["active"] = False
                                _subagent_context["name"] = None
                        else:
                            print("✓ 任务已完成")
                        return

        if _subagent_context["active"]:
            indent = "   " * _subagent_context["depth"]
            print(f"{indent}✓ 工具执行完成")
        else:
            print("✓ 工具执行完成")


def reset_activity_context() -> None:
    """
    重置子代理追踪上下文。

    在开始新的查询前调用，以确保子代理追踪处于干净状态。

    示例::

        # 每次新查询之前
        reset_activity_context()
        await agent.query("新的研究问题")
        async for msg in agent.receive_response():
            print_activity(msg)
    """
    global _subagent_context
    _subagent_context = {
        "active": False,
        "name": None,
        "depth": 0,
    }


def print_final_result(messages: list[Any], model: str | None = None) -> None:
    """
    打印智能体的最终结果与成本信息。

    参数：
        messages：对话消息列表
        model：可选的模型标识符，用于成本计算。
               若不提供，将尝试从消息中提取。
    """
    if not messages:
        return

    # 获取结果消息（最后一条消息）
    result_msg = messages[-1]

    # 若未提供模型，则尝试从消息中提取
    if model is None:
        model = extract_model_from_messages(messages)

    # 找到最后一条带有实际内容的助手消息
    for msg in reversed(messages):
        if msg.__class__.__name__ == "AssistantMessage" and msg.content:
            # 检查它是否有文本内容（而不仅仅是工具使用）
            for block in msg.content:
                if hasattr(block, "text"):
                    print(f"\n📝 最终结果：\n{block.text}")
                    break
            break

    # 打印成本（使用 SDK 报告的成本——它是权威数据）
    # 注意：total_cost_usd 是按模型计算的，由 API 给出
    reported_cost = getattr(result_msg, "total_cost_usd", None)
    num_turns = getattr(result_msg, "num_turns", 1)

    if reported_cost is not None:
        print(f"\n📊 成本：${reported_cost:.2f}")
        if num_turns and num_turns > 1:
            avg_cost = reported_cost / num_turns
            print(f"   （{num_turns} 轮，平均 ${avg_cost:.4f}/轮）")

    # 显示模型信息
    if model:
        print(f"   模型：{model}")

    # 若可用，打印耗时
    if hasattr(result_msg, "duration_ms"):
        print(f"⏱️  耗时：{result_msg.duration_ms / 1000:.2f}s")


def _format_tool_info(tool_name: str, tool_input: dict) -> str:
    """格式化工具信息，并附带相关参数。"""
    info_parts = [tool_name]

    if tool_input:
        if tool_name == "WebSearch" and "query" in tool_input:
            info_parts.append(f'→ "{tool_input["query"]}"')
        elif tool_name == "Bash" and "command" in tool_input:
            cmd = tool_input["command"]
            info_parts.append(f"→ {cmd}")
        elif tool_name == "Read" and "file_path" in tool_input:
            path = tool_input["file_path"]
            # 为便于阅读，只显示文件名
            filename = path.split("/")[-1] if "/" in path else path
            info_parts.append(f"→ {filename}")
        elif tool_name == "Write" and "file_path" in tool_input:
            path = tool_input["file_path"]
            filename = path.split("/")[-1] if "/" in path else path
            info_parts.append(f"→ {filename}")

    return " ".join(info_parts)


def _format_subagent_completion_line(subagent_name: str | None) -> str:
    """
    格式化子代理完成行，并安全处理 None 与过长的名称。

    参数：
        subagent_name：子代理名称（可能为 None）

    返回：
        格式化后的完成行字符串
    """
    name = (subagent_name or "unknown").upper()
    # 计算填充空格数，确保不会为负
    padding = max(0, 36 - len(name))
    return f"   {SUBAGENT_SIDE}  ✅ 子代理 [{name}] 完成" + " " * padding + SUBAGENT_SIDE


def visualize_conversation(messages: list[Any]) -> None:
    """
    为智能体对话创建整洁专业的可视化。

    自动识别环境：
    - Jupyter notebook：渲染带样式的 HTML 时间线，消息块按类型着色
    - 终端/脚本：回退为制表符字符可视化

    两种模式共有的特性：
    - 工具调用分组显示
    - 清晰的子代理委派区块
    - 按模型区分的成本明细

    示例::

        messages = []
        async for msg in agent.receive_response():
            messages.append(msg)

        # 在 Jupyter 中渲染 HTML，在终端中绘制制表符框线
        visualize_conversation(messages)

    参数：
        messages：来自智能体响应的消息对象列表
    """
    # 自动识别：在 Jupyter 中使用 HTML，其他环境回退到终端
    if _is_jupyter():
        visualize_conversation_html(messages)
        return

    # 终端回退：制表符框线可视化
    # 提取模型信息以用于成本计算
    model = extract_model_from_messages(messages)

    # 标题
    print()
    print(BOX_TOP)
    print(f"{BOX_SIDE}  🤖 智能体对话时间线" + " " * 36 + BOX_SIDE)
    print(BOX_BOTTOM)
    print()
    print(f"📝 模型：{model or 'unknown'}")

    # 追踪状态
    in_subagent = False
    current_subagent: str | None = None
    pending_tools: list[str] = []  # 收集连续的工具调用

    def flush_pending_tools(indent: str = "") -> None:
        """以紧凑格式打印累积的工具调用。"""
        nonlocal pending_tools
        if pending_tools:
            if len(pending_tools) == 1:
                print(f"{indent}   🔧 {pending_tools[0]}")
            else:
                print(f"{indent}   🔧 工具：{', '.join(pending_tools)}")
            pending_tools = []

    for msg in messages:
        msg_type = msg.__class__.__name__

        if msg_type == "SystemMessage":
            session_id = ""
            if hasattr(msg, "data") and "session_id" in msg.data:
                session_id = f"（会话：{msg.data['session_id'][:8]}...）"
            print(f"⚙️  系统已初始化{session_id}")

        elif msg_type == "AssistantMessage":
            if not msg.content:
                continue

            for block in msg.content:
                if hasattr(block, "text"):
                    # 在文本之前先冲刷掉累积的工具调用
                    flush_pending_tools("   " if in_subagent else "")

                    text = block.text

                    if in_subagent:
                        print(f"\n   📎 [{current_subagent}] 响应：")
                        # 让文本缩进更美观
                        for line in text.split("\n"):
                            if line.strip():
                                print(f"      {line.strip()}")
                    else:
                        print("\n🤖 助手：")
                        # 让文本缩进更美观
                        for line in text.split("\n"):
                            if line.strip():
                                print(f"   {line.strip()}")

                elif hasattr(block, "name"):
                    tool_name = block.name
                    tool_input = block.input if hasattr(block, "input") else {}

                    if tool_name in ("Agent", "Task"):  # 子代理工具（SDK 0.2 之前叫 "Task"）
                        # 冲刷累积的工具调用
                        flush_pending_tools("   " if in_subagent else "")

                        # 子代理委派——创建清晰的视觉区块
                        subagent_type = (
                            tool_input.get("subagent_type", "unknown") if tool_input else "unknown"
                        )
                        description = tool_input.get("description", "") if tool_input else ""
                        prompt = tool_input.get("prompt", "") if tool_input else ""

                        print()
                        print(f"   {SUBAGENT_TOP}")
                        print(
                            f"   {SUBAGENT_SIDE}  🚀 委派给：{subagent_type.upper():<30} {SUBAGENT_SIDE}"
                        )
                        if description:
                            print(f"   {SUBAGENT_SIDE}     📋 {description:<45} {SUBAGENT_SIDE}")
                        print(f"   {SUBAGENT_BOTTOM}")

                        if prompt:
                            print(f"   📝 提示词：{prompt}")

                        print()
                        in_subagent = True
                        current_subagent = subagent_type

                    else:
                        # 普通工具——累积起来分组显示
                        tool_info = _format_tool_info(tool_name, tool_input)
                        pending_tools.append(tool_info)

        elif msg_type == "UserMessage":
            if not msg.content or not isinstance(msg.content, list):
                continue

            for result in msg.content:
                if not isinstance(result, dict) or result.get("type") != "tool_result":
                    continue

                content = result.get("content", "")

                # 判断子代理是否完成（Task 工具结果且内容较长）
                is_subagent_result = in_subagent and isinstance(content, str) and len(content) > 200

                if is_subagent_result:
                    # 冲刷累积的工具调用
                    flush_pending_tools("   ")

                    # 展示子代理完成
                    print()
                    print(f"   {SUBAGENT_TOP}")
                    print(_format_subagent_completion_line(current_subagent))
                    print(f"   {SUBAGENT_BOTTOM}")

                    # 展示结果摘要
                    if content:
                        lines = [line.strip() for line in content.split("\n") if line.strip()]
                        if lines:
                            print("   📊 结果：")
                            for line in lines:
                                print(f"      {line}")
                    print()

                    in_subagent = False
                    current_subagent = None
                else:
                    # 普通工具结果——只需冲刷累积的工具调用
                    # （工具结果本身无需单独展示）
                    pass

            # 处理完用户消息后冲刷工具调用
            flush_pending_tools("   " if in_subagent else "")

        elif msg_type == "ResultMessage":
            # 冲刷所有剩余的待打印工具调用
            flush_pending_tools("   " if in_subagent else "")

            # 若子代理仍未关闭，则关闭它
            if in_subagent:
                print()
                print(f"   {SUBAGENT_TOP}")
                print(_format_subagent_completion_line(current_subagent))
                print(f"   {SUBAGENT_BOTTOM}")
                in_subagent = False

            # 最终统计
            print()
            print("─" * 60)
            stats_parts = []
            num_turns = getattr(msg, "num_turns", 1)
            if num_turns:
                stats_parts.append(f"轮数：{num_turns}")

            # 提取 token 用量（注意：这是所有轮次的累计值）
            input_tokens = 0
            output_tokens = 0
            if hasattr(msg, "usage") and msg.usage:
                input_tokens = msg.usage.get("input_tokens", 0)
                output_tokens = msg.usage.get("output_tokens", 0)
                total_tokens = input_tokens + output_tokens
                stats_parts.append(f"token 数：{total_tokens:,}")

            # 显示成本（使用 SDK 报告的成本——它是权威数据）
            reported_cost = getattr(msg, "total_cost_usd", None)
            if reported_cost:
                stats_parts.append(f"成本：${reported_cost:.2f}")

            if hasattr(msg, "duration_ms"):
                stats_parts.append(f"耗时：{msg.duration_ms / 1000:.1f}s")

            print(f"✅ 完成 │ {' │ '.join(stats_parts)}")

            # 显示模型信息
            if model:
                print(f"📊 模型：{model}")

            print("─" * 60)

    print()
