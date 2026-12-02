"""
可观测性智能体——使用 MCP 服务器监控 GitHub。

本智能体演示通过 MCP（Model Context Protocol）集成来实现 GitHub
监控与 CI/CD 工作流分析。它使用官方 GitHub MCP 服务器
与 GitHub API 交互。

关键设计取舍：
- 使用 disallowed_tools 确保走 MCP 工具（而不是用 Bash 调 gh CLI）
- 聚焦于只读的 GitHub 操作，服务于可观测性
- 支持多轮对话以进行深入分析
"""

import asyncio
import os
from collections.abc import Callable
from typing import Any

from dotenv import load_dotenv
from utils.agent_visualizer import (
    display_agent_response,
    print_activity,
    reset_activity_context,
)

from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient, McpServerConfig

load_dotenv()

# 可观测性智能体的默认模型
DEFAULT_MODEL = "claude-opus-5-5"

# 针对可观测性任务优化的系统提示词
DEFAULT_SYSTEM_PROMPT = """你是一个可观测性智能体，专精于监控 \
GitHub 仓库与 CI/CD 工作流。请给出简洁、可执行的结论，\
适合值班工程师直接使用。重点在于识别问题、评估严重程度，\
并建议下一步行动。"""


def get_github_mcp_server() -> dict[str, McpServerConfig]:
    """
    获取 GitHub MCP 服务器配置。

    返回：
        MCP 服务器配置字典；若未设置 GITHUB_TOKEN 则返回空字典。
    """
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        return {}

    return {
        "github": {
            "command": "docker",
            "args": [
                "run",
                "-i",
                "--rm",
                "-e",
                "GITHUB_PERSONAL_ACCESS_TOKEN",
                "ghcr.io/github/github-mcp-server",
            ],
            "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": token},
        }
    }


async def send_query(
    prompt: str,
    activity_handler: Callable[[Any], None | Any] = print_activity,
    continue_conversation: bool = False,
    mcp_servers: dict[str, McpServerConfig] | None = None,
    use_github: bool = True,
    model: str = DEFAULT_MODEL,
    restrict_to_mcp: bool = True,
    display_result: bool = True,
) -> str | None:
    """
    向可观测性智能体发送查询，支持 MCP 服务器。

    参数：
        prompt：要发送的查询
        activity_handler：活动更新回调（默认：print_activity）
        continue_conversation：为 True 时继续上一段对话
        mcp_servers：自定义 MCP 服务器配置（启用 GitHub 时会与之合并）
        use_github：是否包含 GitHub MCP 服务器（默认：True）
        model：要使用的模型（默认：claude-opus-5-5）
        restrict_to_mcp：为 True 时禁用 Bash/Task，以确保使用 MCP 工具。
            若希望智能体有兜底手段，可设为 False。
        display_result：为 True 时在完成后用 display_agent_response()
            展示响应。程序化调用时可设为 False。

    返回：
        最终结果文本；若无结果则返回 None。
    """
    # 只对新对话重置活动上下文，续接的对话不重置
    if not continue_conversation:
        reset_activity_context()

    # 构建 MCP 服务器配置
    servers: dict[str, McpServerConfig] = {}
    if use_github:
        servers.update(get_github_mcp_server())
    if mcp_servers:
        servers.update(mcp_servers)

    # 根据已配置的 MCP 服务器构建允许使用的工具列表
    allowed_tools = [f"mcp__{name}" for name in servers]

    # 配置禁用工具以确保走 MCP
    # 否则智能体可以用 Bash 调 gh CLI 绕过 MCP
    # "Agent" 是子代理工具（claude-agent-sdk 0.2 之前叫 "Task"；两者都被接受）。
    disallowed_tools = ["Bash", "Agent", "Task", "WebSearch", "WebFetch"] if restrict_to_mcp else []

    options = ClaudeAgentOptions(
        model=model,
        allowed_tools=allowed_tools,
        disallowed_tools=disallowed_tools,
        continue_conversation=continue_conversation,
        system_prompt=DEFAULT_SYSTEM_PROMPT,
        mcp_servers=servers,  # 空字典也是合法的，无需传 None
        permission_mode="acceptEdits",
        # 只使用上面配置的 MCP 服务器；不加载用户/项目设置。
        setting_sources=[],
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
