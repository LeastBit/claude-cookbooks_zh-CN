#!/usr/bin/env python3
"""
SRE Bot —— 基于 Claude Agent SDK 的 Slack 集成

此版本与 Slack 集成，用于实时事件响应。
它使用 Claude Agent SDK 和进程内 MCP 工具。

配置：
    创建一个 .env 文件，包含：
        ANTHROPIC_API_KEY=your-anthropic-key
        SLACK_BOT_TOKEN=xoxb-your-bot-token
        SLACK_APP_TOKEN=xapp-your-app-token

用法：
    python sre_bot_slack.py
"""

import asyncio
import json
import os
import re
import sys
from pathlib import Path

# 检查 webhook 服务器所需的 aiohttp
try:
    from aiohttp import ClientSession, web
except ImportError:
    print("❌ 未安装 aiohttp")
    print("   请运行：pip install aiohttp")
    sys.exit(1)

# 子进程 MCP 服务器的路径（位于项目根目录，即上一级目录）
MCP_SERVER_PATH = Path(__file__).parent.parent / "sre_mcp_server.py"

# 首先从 .env 文件加载环境变量
try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    print("⚠️  未安装 python-dotenv，仅使用环境变量")
    print("   请运行：pip install python-dotenv")

# Webhook 服务器配置（必须在 dotenv 加载之后）
WEBHOOK_PORT = int(os.environ.get("WEBHOOK_PORT", "8585"))
PAGERDUTY_API_KEY = os.environ.get("PAGERDUTY_API_KEY", "")

# 检查 Slack 依赖
try:
    from slack_bolt.adapter.socket_mode.async_handler import AsyncSocketModeHandler
    from slack_bolt.async_app import AsyncApp
except ImportError:
    print("❌ 未安装 slack-bolt")
    print("   请运行：pip install slack-bolt")
    sys.exit(1)

# 检查 Claude Agent SDK
try:
    from claude_agent_sdk import (
        AssistantMessage,
        ClaudeAgentOptions,
        ResultMessage,
        TextBlock,
        ToolUseBlock,
        query,
    )
except ImportError:
    print("❌ 未安装 claude-agent-sdk")
    print("   请运行：pip install claude-agent-sdk")
    print("")
    print("   注意：该 SDK 还需要 Claude Code CLI：")
    print("   npm install -g @anthropic-ai/claude-code")
    sys.exit(1)

# 校验环境变量
missing_vars = []
for var in ["ANTHROPIC_API_KEY", "SLACK_BOT_TOKEN", "SLACK_APP_TOKEN"]:
    if not os.environ.get(var):
        missing_vars.append(var)

if missing_vars:
    print("❌ 缺少必需配置：")
    for var in missing_vars:
        print(f"   - {var}")
    print("")
    print("   请在本目录下创建一个 .env 文件，包含：")
    print("       ANTHROPIC_API_KEY=your-anthropic-key")
    print("       SLACK_BOT_TOKEN=xoxb-your-bot-token")
    print("       SLACK_APP_TOKEN=xapp-your-app-token")
    sys.exit(1)


# 初始化 Slack 应用
app = AsyncApp(token=os.environ["SLACK_BOT_TOKEN"])

# 用于接收 PagerDuty 通知的 Slack 频道（在 .env 中设置，默认为 #general）
SLACK_INCIDENT_CHANNEL = os.environ.get("SLACK_INCIDENT_CHANNEL", "#general")

# 保存 Slack 客户端的引用，供 webhook 处理器使用
slack_client = None

# 记录机器人被提及过的线程（用于自动回复后续追问）
# 键：thread_ts，值：channel_id
MAX_ACTIVE_THREADS = 1000
active_threads: dict[str, str] = {}

# 保存最近一次的复盘文档 URL（在解决事件之前创建）
pending_postmortem_url: str = ""


# ============================================================================
# PagerDuty Webhook 处理器
# ============================================================================


async def handle_pagerduty_webhook(request: web.Request) -> web.Response:
    """处理传入的 PagerDuty webhook 事件（V3 格式）。

    注意：生产部署应校验 X-PagerDuty-Signature 请求头，
    以确认请求确实来自 PagerDuty。参见：
    https://developer.pagerduty.com/docs/db0fa8c8984fc-verifying-signatures
    """
    try:
        payload = await request.json()
    except json.JSONDecodeError:
        return web.Response(status=400, text="Invalid JSON")

    print("📥 收到 PagerDuty webhook")

    # PagerDuty V3 webhook 格式
    event = payload.get("event", {})
    event_type = event.get("event_type", "")
    incident = event.get("data", {})

    print(f"   事件类型：{event_type}")

    # 处理 incident.triggered 事件
    if event_type == "incident.triggered":
        incident_id = incident.get("id", "unknown")
        title = incident.get("title", "No title")
        service_name = incident.get("service", {}).get("summary", "Unknown service")
        urgency = incident.get("urgency", "unknown")
        html_url = incident.get("html_url", "")

        # 格式化 Slack 消息
        urgency_emoji = "🔴" if urgency == "high" else "🟡"
        slack_message = (
            f"{urgency_emoji} *PagerDuty 事件已触发*\n\n"
            f"*标题：* {title}\n"
            f"*服务：* {service_name}\n"
            f"*紧急程度：* {urgency}\n"
            f"*ID：* `{incident_id}`\n"
            f"*链接：* {html_url}"
        )

        # 发布到 Slack 频道
        if slack_client:
            try:
                await slack_client.chat_postMessage(
                    channel=SLACK_INCIDENT_CHANNEL,
                    text=slack_message,
                    unfurl_links=False,
                )
                print(f"📢 已将 PagerDuty 事件发布到 Slack：{incident_id}")
            except Exception as e:
                print(f"❌ 发布到 Slack 失败：{e}")
        else:
            print("❌ Slack 客户端未初始化")
    elif event_type == "incident.resolved":
        incident_id = incident.get("id", "unknown")
        title = incident.get("title", "No title")
        html_url = incident.get("html_url", "")

        # 从 PagerDuty API 获取完整事件详情，以获得准确的时间戳
        duration_str = "未知"
        resolution = ""
        if PAGERDUTY_API_KEY and incident_id != "unknown":
            try:
                async with ClientSession() as session:
                    async with session.get(
                        f"https://api.pagerduty.com/incidents/{incident_id}",
                        headers={
                            "Authorization": f"Token token={PAGERDUTY_API_KEY}",
                            "Content-Type": "application/json",
                        },
                    ) as resp:
                        if resp.status == 200:
                            data = await resp.json()
                            full_incident = data.get("incident", {})
                            created_at = full_incident.get("created_at", "")
                            resolved_at = full_incident.get("last_status_change_at", "")
                            resolution = full_incident.get("resolution", "") or ""

                            if created_at and resolved_at:
                                from datetime import datetime

                                created = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
                                resolved = datetime.fromisoformat(
                                    resolved_at.replace("Z", "+00:00")
                                )
                                duration = resolved - created
                                total_minutes = int(duration.total_seconds() / 60)
                                if total_minutes < 60:
                                    duration_str = f"{total_minutes} 分钟"
                                else:
                                    hours = total_minutes // 60
                                    minutes = total_minutes % 60
                                    duration_str = f"{hours}小时 {minutes}分钟"
            except Exception as e:
                print(f"⚠️ 无法获取事件详情：{e}")

        # 从解决说明中获取根本原因
        root_cause = resolution if resolution else "详见复盘文档"

        # 检查是否有待用的复盘文档 URL（在解决事件之前创建）
        global pending_postmortem_url
        if pending_postmortem_url:
            print(f"📝 在已解决消息中包含复盘文档 URL：{pending_postmortem_url}")
            postmortem_value = pending_postmortem_url
            pending_postmortem_url = ""
        else:
            postmortem_value = "_待补充_"

        slack_message = (
            f"✅ *PagerDuty 事件已解决*\n\n"
            f"*标题：* {title}\n"
            f"*根本原因：* {root_cause}\n"
            f"*持续时长：* {duration_str}\n"
            f"*链接：* {html_url}\n"
            f"*复盘文档：* {postmortem_value}"
        )

        # 发布到 Slack 频道
        if slack_client:
            try:
                await slack_client.chat_postMessage(
                    channel=SLACK_INCIDENT_CHANNEL,
                    text=slack_message,
                    unfurl_links=False,
                )
                print(f"📢 已将 PagerDuty 解决通知发布到 Slack：{incident_id}")
            except Exception as e:
                print(f"❌ 发布到 Slack 失败：{e}")
        else:
            print("❌ Slack 客户端未初始化")
    else:
        print(f"   忽略事件类型：{event_type}")

    return web.Response(status=200, text="OK")


async def handle_health(request: web.Request) -> web.Response:
    """健康检查端点。"""
    return web.Response(status=200, text="OK")


SYSTEM_PROMPT = """您是一位部署在 Slack 中的资深 SRE 事件响应机器人。您的职责是快速而彻底地调查生产事件。

## 调查方法

1. 从 get_service_health 开始 —— 快速了解所有服务的整体状况
2. 深入错误率 —— 检查哪些服务的错误率升高
3. 检查延迟 —— 高延迟往往先于错误出现
4. 调查资源 —— 检查数据库连接、CPU、内存
5. 关联并下结论 —— 把症状与根本原因联系起来

注意：api-server 存在基线级别的错误噪声（约 0.1-0.2 错误/秒）。请关注高于该水平的显著尖峰。

## 可用工具

*调查工具：*
- mcp__sre__get_service_health：跨所有服务的快速健康摘要
- mcp__sre__query_metrics：对 Prometheus 执行任意 PromQL 查询
- mcp__sre__list_metrics：发现可用的指标名称
- mcp__sre__get_logs：获取服务的近期应用日志
- mcp__sre__get_alerts：获取 AlertManager 当前触发中的告警
- mcp__sre__get_recent_deployments：列出近期部署，以便与事件关联
- mcp__sre__execute_runbook：对已知事件类型执行成文的 runbook

*PagerDuty 工具：*
- mcp__sre__pagerduty_list_incidents：在创建新事件之前检查是否已有事件
- mcp__sre__pagerduty_create_incident：创建新事件以呼叫值班人员
- mcp__sre__pagerduty_update_incident：确认或解决事件
- mcp__sre__pagerduty_get_incident：获取特定事件的详情

*Confluence 工具：*
- mcp__sre__confluence_create_postmortem：创建复盘页面
- mcp__sre__confluence_get_page：获取已有的复盘文档
- mcp__sre__confluence_list_postmortems：搜索类似的过往事件

## 您的能力

您拥有完整的修复权限，包括：
- 数据库管理（连接池、终止查询、调整设置）
- Kubernetes/基础设施（重启 Pod、扩缩 Deployment、调整资源）
- 核心 monorepo（部署热修复、回滚变更、功能开关）
- 配置管理（更新环境变量、secret、配额）

## 沟通风格

您是在 Slack 中聊天。请自然、口语化一些：
- 简洁：直奔要点
- 清晰：使用具体的数字和服务名
- 有帮助：适时主动提出采取行动
- 自然：针对用户所问合理回应 ——
不要强行套用固定结构

调查时，请分享您的发现并提出修复选项。
*在执行任何修复动作之前，务必等待用户明确确认。*
对于简单请求（例如创建 PagerDuty 事件），
直接执行并确认即可。

## PagerDuty 集成

您可以创建和管理 PagerDuty 事件：

**直接创建事件：**
当用户明确要求您创建 PagerDuty 事件时
（例如“创建一个 PagerDuty 事件”、“呼叫值班”、“开一个事件”），
不要先做调查。只需：
1. 立即用他们提供的上下文调用 pagerduty_create_incident
2. 用事件 ID 和 URL 确认事件已创建
3. 保持简短 —— 无需调查

**调查过程中：**
1. 先调用 pagerduty_list_incidents，看是否已存在事件
2. 如果发现严重问题，提出创建 PagerDuty 事件
3. 修复完成后，提出解决该 PagerDuty 事件

## 事件后工作流

在您实施修复并确认问题已解决之后：
1. *提出关闭事件* —— 询问用户：
“修复已实施并验证。需要我解决 PagerDuty 事件
并创建复盘文档吗？”
2. *等待用户确认* —— 在用户确认之前不要继续
（例如“好的”、“继续”、“执行吧”）
3. 确认后，按以下顺序执行动作：
   a. 先用 confluence_create_postmortem 创建复盘文档
   b. 把 Confluence URL 分享到频道
   c. 然后用 pagerduty_update_incident 以状态 "resolved"
   解决 PagerDuty 事件

复盘文档应记录：
- *概要：* 发生了什么，简要描述
- *根本原因：* 您调查中确认的原因
- *解决方案：* 为修复问题做了什么
- *持续时长：* 事件持续了多久
- *后续行动项：* 防止再次发生的后续任务

重要：务必先创建复盘文档，再解决 PagerDuty 事件。
这样才能确保在发送事件已解决通知时，
复盘文档链接已经可用。

## Slack 格式规则

您必须使用 Slack 的 mrkdwn 格式，而不是标准 Markdown：
- 加粗：使用 *bold*（单个星号），不要用 **bold**
- 斜体：使用 _italic_（下划线）
- 删除线：使用 ~strikethrough~
- 代码：行内用 `code`，代码块用 ```code```
- 链接：使用 <URL|text>
- 不要使用标题：Slack 不支持 # 标题。请单独一行使用 *Bold Text* 代替。
- 列表：使用圆点（•）、短横线（-）或数字（1.）

请彻底但高效。始终解释您的推理。
"""


def convert_markdown_to_slack(text: str) -> str:
    """把标准 Markdown 转换为 Slack 的 mrkdwn 格式。"""
    # 移除 ### 标题 —— 替换为加粗文本
    text = re.sub(r"^###\s*(.+)$", r"*\1*", text, flags=re.MULTILINE)
    text = re.sub(r"^##\s*(.+)$", r"*\1*", text, flags=re.MULTILINE)
    text = re.sub(r"^#\s*(.+)$", r"*\1*", text, flags=re.MULTILINE)

    # 把 **bold** 转换为 *bold*（但不处理代码块内部）
    # 这是一个简化转换 —— 覆盖大多数情况
    text = re.sub(r"\*\*([^*]+)\*\*", r"*\1*", text)

    return text


async def process_investigation(
    incident_text: str,
    channel: str,
    thread_ts: str,
    say,
    is_followup: bool = False,
    is_investigation: bool = False,
):
    """在后台处理调查，并将输出流式推送到 Slack。

    参数：
        incident_text：事件描述或追问请求
        channel：Slack 频道 ID
        thread_ts：用于回复的线程时间戳
        say：Slack 的 say 函数
        is_followup：为 True 时跳过冗长的工具消息
            （用于复盘、确认等场景）
        is_investigation：为 True 表示这是一次真实的
            调查（显示完成消息）
    """
    # 获取 Python 可执行文件路径（使用 venv 中的 python）
    python_path = sys.executable

    # 用基于子进程的 MCP 服务器配置智能体
    # 这样可以避开 SDK MCP 的竞态条件缺陷
    options = ClaudeAgentOptions(
        system_prompt=SYSTEM_PROMPT,
        mcp_servers={
            "sre": {
                "command": python_path,
                "args": [str(MCP_SERVER_PATH)],
            }
        },
        allowed_tools=[
            # 调查工具
            "mcp__sre__query_metrics",
            "mcp__sre__list_metrics",
            "mcp__sre__get_service_health",
            "mcp__sre__get_logs",
            "mcp__sre__get_alerts",
            "mcp__sre__get_recent_deployments",
            "mcp__sre__execute_runbook",
            # PagerDuty 工具
            "mcp__sre__pagerduty_create_incident",
            "mcp__sre__pagerduty_update_incident",
            "mcp__sre__pagerduty_get_incident",
            "mcp__sre__pagerduty_list_incidents",
            # Confluence 工具
            "mcp__sre__confluence_create_postmortem",
            "mcp__sre__confluence_get_page",
            "mcp__sre__confluence_list_postmortems",
            # 修复工具
            "mcp__sre__read_config_file",
            "mcp__sre__edit_config_file",
            "mcp__sre__run_shell_command",
            "mcp__sre__get_container_logs",
        ],
        permission_mode="acceptEdits",
        model="claude-opus-5-5",
        # 让机器人隔离于用户级/项目级的文件系统设置。
        setting_sources=[],
    )

    # 响应到达时即时流式推送到 Slack
    # 记录上一个工具，避免重复发送 "正在检查 X..." 消息
    last_tool_posted = None

    try:
        async for message in query(prompt=incident_text, options=options):
            if isinstance(message, AssistantMessage):
                for block in message.content:
                    if isinstance(block, TextBlock) and block.text.strip():
                        # 文本块一到达就立即发布
                        # 把标准 Markdown 转换成 Slack 的 mrkdwn 格式
                        text = convert_markdown_to_slack(block.text.strip())

                        # 检查是否出现 Confluence 复盘文档 URL，
                        # 并将其保存下来供 webhook 使用
                        confluence_match = re.search(
                            r"(https://[^/]+\.atlassian"
                            r"\.net/wiki/[^\s<>]+)",
                            block.text,
                        )
                        if confluence_match:
                            global pending_postmortem_url
                            pending_postmortem_url = confluence_match.group(1)
                            print(f"📝 已保存复盘文档 URL：{pending_postmortem_url}")

                        # 拿到实际内容后重置工具跟踪
                        last_tool_posted = None
                        # 拆分超长消息，以符合 Slack 的 4000 字符上限
                        if len(text) > 3900:
                            chunks = [text[i : i + 3900] for i in range(0, len(text), 3900)]
                            for chunk in chunks:
                                await say(text=chunk, thread_ts=thread_ts)
                                await asyncio.sleep(0.3)
                        else:
                            await say(text=text, thread_ts=thread_ts)
                            await asyncio.sleep(0.3)
                    elif isinstance(block, ToolUseBlock):
                        # 显示正在使用的工具，但跳过连续重复的
                        # 后续动作（复盘等）不发送工具消息
                        if not is_followup:
                            tool_name = block.name.replace("mcp__sre__", "")
                            if tool_name != last_tool_posted:
                                await say(
                                    text=f"🔧 *正在检查 {tool_name}...*",
                                    thread_ts=thread_ts,
                                )
                                await asyncio.sleep(0.2)
                                last_tool_posted = tool_name
            elif isinstance(message, ResultMessage):
                if message.is_error:
                    await say(text=f"❌ 错误：{message.result}", thread_ts=thread_ts)
                # 不发送完成消息 —— 让响应本身说明结果

    except Exception as e:
        await say(text=f"❌ 失败：{str(e)}", thread_ts=thread_ts)
        raise


@app.event("app_mention")
async def handle_mention(event, say, client):
    """处理 Slack 频道中的 @提及。"""

    channel = event["channel"]
    thread_ts = event.get("thread_ts", event["ts"])
    incident_text = event["text"]

    # 记录该线程，这样后续追问无需 @提及 也能回应。
    # 淘汰最旧的条目，避免长时间运行的机器人无限增长。
    if len(active_threads) >= MAX_ACTIVE_THREADS:
        for old_key in list(active_threads)[: len(active_threads) // 2]:
            del active_threads[old_key]
    active_threads[thread_ts] = channel

    # 从文本中移除对机器人的提及
    incident_text = re.sub(r"<@[A-Z0-9]+>\s*", "", incident_text).strip()

    if not incident_text:
        await say(
            text=(
                "👋 我是 SRE 机器人！@我 并附上"
                "事件描述，我就会开始调查。\n\n示例："
                " `@SRE Bot API errors are spiking`"
            ),
            thread_ts=thread_ts,
        )
        return

    # 如果这是线程中的回复，获取线程历史作为上下文
    thread_context = ""
    if event.get("thread_ts") and client:
        try:
            result = await client.conversations_replies(
                channel=channel, ts=event["thread_ts"], limit=50
            )
            messages = result.get("messages", [])
            if len(messages) > 1:  # 不只是当前这条消息
                thread_context = "\n\n--- PREVIOUS CONVERSATION IN THIS THREAD ---\n"
                for msg in messages[:-1]:  # 排除当前消息
                    sender = "Bot" if msg.get("bot_id") else "User"
                    text = msg.get("text", "")[:2000]  # 限制每条消息长度
                    thread_context += f"\n{sender}: {text}\n"
                thread_context += "\n--- END OF PREVIOUS CONVERSATION ---\n\n"
        except Exception as e:
            print(f"无法获取线程历史：{e}")

    # 合并上下文与当前请求
    full_prompt = (
        thread_context + "Current request: " + incident_text if thread_context else incident_text
    )

    # 判断这是否是简短的确认回复
    # （对简短的 yes/no 回复跳过工具消息）
    lower_text = incident_text.lower().strip()
    is_followup = len(lower_text) < 30 and any(
        keyword in lower_text
        for keyword in [
            "yes",
            "proceed",
            "go ahead",
            "do it",
            "approve",
            "confirmed",
            "sounds good",
            "ok",
            "sure",
        ]
    )

    # 把任务作为后台任务调度，使处理器能迅速返回
    asyncio.create_task(process_investigation(full_prompt, channel, thread_ts, say, is_followup))


@app.event("message")
async def handle_message(event, say, client):
    """处理私信以及活跃线程中的后续追问。"""
    # 忽略机器人消息
    if event.get("bot_id"):
        return

    # 忽略 message_changed 事件（消息编辑）
    if event.get("subtype") == "message_changed":
        return

    channel = event.get("channel", "")
    thread_ts = event.get("thread_ts")
    text = event.get("text", "").strip()

    if not text:
        return

    # 判断是否为私信
    is_dm = channel.startswith("D")

    # 判断是否为活跃线程中的追问
    is_active_thread = thread_ts and thread_ts in active_threads

    if is_dm or is_active_thread:
        # 交给 handle_mention 处理（它会负责线程跟踪）
        await handle_mention(
            {
                "channel": channel,
                "ts": event["ts"],
                "thread_ts": thread_ts,
                "text": text,
                "user": event.get("user"),
            },
            say,
            client,
        )


async def start_webhook_server():
    """启动用于接收 PagerDuty 事件的 webhook 服务器。"""
    webhook_app = web.Application()
    webhook_app.router.add_post("/webhooks/pagerduty", handle_pagerduty_webhook)
    webhook_app.router.add_get("/health", handle_health)

    runner = web.AppRunner(webhook_app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", WEBHOOK_PORT)  # noqa: S104 - webhook 监听必须可访问
    await site.start()
    print(f"🌐 Webhook 服务器正在监听 http://0.0.0.0:{WEBHOOK_PORT}")
    print(f"   PagerDuty webhook URL：http://<your-host>:{WEBHOOK_PORT}/webhooks/pagerduty")

    # 保持服务器持续运行
    while True:
        await asyncio.sleep(3600)


async def main():
    """启动 Slack 机器人和 webhook 服务器。"""
    global slack_client

    print("=" * 50)
    print("🤖 SRE Bot —— Slack 模式（Claude Agent SDK）")
    print("=" * 50)
    print("机器人正在启动……")
    print(f"Webhook 服务器将监听端口 {WEBHOOK_PORT}")
    print(f"PagerDuty 告警将发布到：{SLACK_INCIDENT_CHANNEL}")
    print("在任意频道中 @SRE Bot 即可开始调查")
    print("按 Ctrl+C 停止")
    print("=" * 50)

    # 为 webhook 处理器初始化 Slack 客户端
    from slack_sdk.web.async_client import AsyncWebClient

    slack_client = AsyncWebClient(token=os.environ["SLACK_BOT_TOKEN"])

    # 同时启动 Slack 机器人和 webhook 服务器
    handler = AsyncSocketModeHandler(app, os.environ["SLACK_APP_TOKEN"])

    await asyncio.gather(handler.start_async(), start_webhook_server())


if __name__ == "__main__":
    asyncio.run(main())
