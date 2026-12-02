"""
研究智能体——使用 Claude SDK 与内置的会话管理。

本智能体演示基于 Claude Agent SDK 的网页搜索与多模态研究能力。
它用 WebSearch 收集信息，用 Read 分析图片与文档。

关键设计取舍：
- 使用共享的可视化工具，保证展示风格一致
- 在系统提示词中要求引用来源，使研究结论可核验
- 支持多轮对话以进行迭代式研究
"""

import asyncio
from collections.abc import Callable
from typing import Any

from dotenv import load_dotenv
from utils.agent_visualizer import (
    display_agent_response,
    print_activity,
    reset_activity_context,
)

from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient

load_dotenv()

# 研究智能体的默认模型
DEFAULT_MODEL = "claude-opus-5-5"

# 带引用要求的系统提示词，以保证研究质量
RESEARCH_SYSTEM_PROMPT = """你是一个专精于 AI 领域的研究智能体。

在给出研究发现时：
- 始终附上来源 URL 作为引用
- 引用格式为 markdown 链接：[Source Title](URL)
- 在回答末尾用“Sources:”小节集中列出所有来源"""


def get_activity_text(msg: Any) -> str | None:
    """
    从消息中提取活动文本，供自定义日志/监控使用。

    提供这个函数，是为了方便想实现自定义活动处理器的用户
    （例如用于日志记录、WebSocket 流式推送等）。

    参数：
        msg：来自智能体响应流的消息对象

    返回：
        格式化后的活动字符串；若不适用则返回 None
    """
    try:
        if "Assistant" in msg.__class__.__name__:
            # 检查 content 是否存在且有元素
            if hasattr(msg, "content") and msg.content:
                first_content = msg.content[0] if isinstance(msg.content, list) else msg.content
                if hasattr(first_content, "name"):
                    return f"🤖 正在使用：{first_content.name}()"
            return "🤖 思考中..."
        elif "User" in msg.__class__.__name__:
            return "✓ 工具执行完成"
    except (AttributeError, IndexError):
        pass
    return None


async def send_query(
    prompt: str,
    activity_handler: Callable[[Any], None | Any] = print_activity,
    continue_conversation: bool = False,
    model: str = DEFAULT_MODEL,
    display_result: bool = True,
) -> str | None:
    """
    向研究智能体发送查询，支持网页搜索与多模态。

    参数：
        prompt：要发送的查询
        activity_handler：活动更新回调（默认：print_activity）
        continue_conversation：为 True 时继续上一段对话
        model：要使用的模型（默认：claude-opus-5-5）
        display_result：为 True 时在完成后用 display_agent_response()
            展示响应。程序化调用时可设为 False。

    注意：
        关于 activity_handler——我们同时支持同步与异步处理器，
        以便本模块适用于不同场景：
            - 同步处理器（如 print_activity）用于简单的控制台输出
            - 异步处理器用于需要 WebSocket/网络 I/O 的 Web 应用
        在生产环境中，通常只需按需要选一种

    返回：
        最终结果文本；若无结果则返回 None
    """
    # 只对新对话重置活动上下文，续接的对话不重置
    if not continue_conversation:
        reset_activity_context()

    options = ClaudeAgentOptions(
        model=model,
        allowed_tools=["WebSearch", "Read"],
        continue_conversation=continue_conversation,
        system_prompt=RESEARCH_SYSTEM_PROMPT,
        max_buffer_size=10 * 1024 * 1024,  # 10MB 缓冲区，用于处理图片与超长响应
        # 显式声明：自 claude-agent-sdk 0.2 起，若不设置这些项，会加载所有
        # 文件系统设置来源（用户、项目、本地），并让 CLI 自行选择权限模式。
        # 传空列表可让智能体保持隔离且可复现。
        setting_sources=[],
        permission_mode="default",
    )

    result = None
    messages: list[Any] = []

    try:
        async with ClaudeSDKClient(options=options) as agent:
            await agent.query(prompt=prompt)
            async for msg in agent.receive_response():
                messages.append(msg)
                if asyncio.iscoroutinefunction(activity_handler):
                    await activity_handler(msg)
                else:
                    activity_handler(msg)

                if hasattr(msg, "result"):
                    result = msg.result
    except Exception as e:
        print(f"❌ 查询出错：{e}")
        raise

    # 使用共享的可视化工具展示结果
    if display_result and messages:
        display_agent_response(messages)

    return result
