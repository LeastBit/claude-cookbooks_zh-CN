#!/usr/bin/env python3
"""
SRE MCP Server —— 基于子进程的 MCP 服务器，用于事故排查。

该服务器以独立进程运行，通过 stdio 使用 MCP JSON-RPC 协议通信，
从而规避 SDK MCP 的竞态条件缺陷。

用法：
    python sre_mcp_server.py

服务器实现以下工具：
- query_metrics：对 Prometheus 执行 PromQL 查询
- list_metrics：列出可用的指标名称
- get_service_health：获取整体健康摘要
"""

import asyncio
import base64
import html
import json
import os
import shlex
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

# 加载环境变量
try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

PROMETHEUS_URL = "http://localhost:9090"

# PagerDuty 配置
PAGERDUTY_API_KEY = os.getenv("PAGERDUTY_API_KEY")
PAGERDUTY_SERVICE_ID = os.getenv("PAGERDUTY_SERVICE_ID")
PAGERDUTY_FROM_EMAIL = os.getenv("PAGERDUTY_FROM_EMAIL")
PAGERDUTY_BASE_URL = "https://api.pagerduty.com"

# Confluence 配置
CONFLUENCE_BASE_URL = os.getenv("CONFLUENCE_BASE_URL")
CONFLUENCE_API_TOKEN = os.getenv("CONFLUENCE_API_TOKEN")
CONFLUENCE_USER_EMAIL = os.getenv("CONFLUENCE_USER_EMAIL")
CONFLUENCE_SPACE_KEY = os.getenv("CONFLUENCE_SPACE_KEY", "SRE")
CONFLUENCE_PARENT_PAGE_ID = os.getenv("CONFLUENCE_PARENT_PAGE_ID")

# 记录服务器启动时间（用于事故模拟计时）
START_TIME = time.time()

# MCP 工具定义
TOOLS = [
    {
        "name": "query_metrics",
        "description": """使用 PromQL 查询 Prometheus 指标。

用它来排查事故：查看错误率、延迟和资源使用情况。

常用的排查查询：
- 各服务错误率：rate(http_requests_total{status="500"}[1m])
- 错误比例：
  sum(rate(http_requests_total{status="500"}[1m])) by (service)
  / sum(rate(http_requests_total[1m])) by (service)
- 数据库连接：db_connections_active 或 db_connections_waiting
- P99 延迟：histogram_quantile(0.99,
  rate(http_request_duration_milliseconds_bucket[1m]))
- CPU 使用率：container_cpu_usage_ratio
- 内存使用率：container_memory_usage_ratio

排查流程：
1. 先看错误率，定位受影响的服务
2. 再看延迟，判断是变慢还是失败
3. 若出现超时相关错误，检查 db_connections
4. 若服务资源受限，检查 CPU/内存""",
        "inputSchema": {
            "type": "object",
            "properties": {
                "promql": {
                    "type": "string",
                    "description": "要执行的 PromQL 查询",
                }
            },
            "required": ["promql"],
        },
    },
    {
        "name": "list_metrics",
        "description": """列出 Prometheus 中所有可用的指标名称。

如果不确定有哪些指标，先用这个工具。
返回按类别分组的指标名称，便于查找。""",
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "get_service_health",
        "description": """对所有服务做一次快速健康检查。

返回以下内容的摘要：
- 各服务的错误率
- 当前延迟（P99）
- 数据库连接状态
- 服务在线/离线状态

把它作为事故排查的起点，快速确定哪些服务受到影响。""",
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "get_logs",
        "description": """拉取服务最近的应用程序日志。

返回指定服务最新的日志条目。
适合排查错误、超时和应用行为问题。

可用服务：api-server、payment-svc、auth-svc、postgres""",
        "inputSchema": {
            "type": "object",
            "properties": {
                "service": {
                    "type": "string",
                    "description": (
                        "要拉取日志的服务"
                        "（api-server、payment-svc、"
                        " auth-svc、postgres）"
                    ),
                },
                "level": {
                    "type": "string",
                    "description": (
                        "按日志级别过滤：all、"
                        " error、warn、info"
                        "（默认：all）"
                    ),
                    "enum": ["all", "error", "warn", "info"],
                },
                "lines": {
                    "type": "integer",
                    "description": (
                        "返回的日志行数"
                        "（默认：20，上限：100）"
                    ),
                },
            },
            "required": ["service"],
        },
    },
    {
        "name": "get_alerts",
        "description": """获取 AlertManager 中当前正在触发和待触发的告警。

返回所有活跃告警及其严重级别、持续时间和详情。
用它了解自动化监控已经发现了什么。""",
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "get_recent_deployments",
        "description": """列出所有服务最近的部署记录。

返回部署历史，包含时间戳、提交 SHA 和作者。
适合把事故与最近的变更关联起来。""",
        "inputSchema": {
            "type": "object",
            "properties": {
                "service": {
                    "type": "string",
                    "description": "只筛选某个特定服务（可选）",
                }
            },
            "required": [],
        },
    },
    {
        "name": "execute_runbook",
        "description": """执行针对已知问题类型的、有文档记录的 Runbook。

Runbook 为常见事故提供结构化的排查与修复流程。
当您已确定具体的问题类型、想按标准操作规程处理时使用它。

可用的 Runbook：
- database_connection_exhaustion：用于数据库连接池耗尽、“too many connections”错误
- high_latency_cascade：用于 P99 延迟飙升并在服务间级联扩散
- elevated_error_rates：用于 5xx 错误率上升

每个 Runbook 分为两个阶段：
- investigate：返回诊断步骤和要执行的查询
- remediate：返回修复操作（须先完成排查）

务必先执行 investigate 阶段确认问题，再做修复。""",
        "inputSchema": {
            "type": "object",
            "properties": {
                "runbook": {
                    "type": "string",
                    "enum": [
                        "database_connection_exhaustion",
                        "high_latency_cascade",
                        "elevated_error_rates",
                    ],
                    "description": "要执行哪个 Runbook",
                },
                "phase": {
                    "type": "string",
                    "enum": ["investigate", "remediate"],
                    "description": (
                        "要执行的阶段："
                        " 'investigate' 用于诊断，"
                        " 'remediate' 用于修复"
                    ),
                },
            },
            "required": ["runbook", "phase"],
        },
    },
    {
        "name": "read_config_file",
        "description": """读取项目中的配置文件。

用它查看当前的配置值，尤其是在排查与配置相关的事故时。

常见文件：
- config/api-server.env：API 服务器配置（DB_POOL_SIZE 等）
- config/api-server.env.backup：已知可用的配置，供参考""",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": (
                        "配置文件路径，"
                        "相对于项目根目录"
                        "（例如 'config/api-server.env'）"
                    ),
                }
            },
            "required": ["path"],
        },
    },
    {
        "name": "edit_config_file",
        "description": """通过替换某个值来编辑配置文件。

用它修复事故处置过程中的配置问题。
编辑方式是找到旧值并用新值替换。

示例：把 DB_POOL_SIZE 从 1 改为 20：
- path: config/api-server.env
- old_value: DB_POOL_SIZE=1
- new_value: DB_POOL_SIZE=20""",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "配置文件路径，相对于项目根目录",
                },
                "old_value": {
                    "type": "string",
                    "description": "要查找并替换的确切文本",
                },
                "new_value": {
                    "type": "string",
                    "description": "用于替换的新文本",
                },
            },
            "required": ["path", "old_value", "new_value"],
        },
    },
    {
        "name": "run_shell_command",
        "description": """执行用于修复操作的 shell 命令。

用它执行重启服务、查看容器状态等命令。

常用命令：
- docker-compose -f config/docker-compose.yml up -d api-server
  （修改配置后必须执行——它会重建容器）
- docker-compose -f config/docker-compose.yml ps
- docker-compose -f config/docker-compose.yml logs \
  api-server --tail=50

重要：修改配置文件后，必须使用 'up -d'（而不是 'restart'）来让改动生效。
'restart' 不会重新加载 env 文件——只有 'up -d' 会用新配置重建容器。""",
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "要执行的 shell 命令",
                }
            },
            "required": ["command"],
        },
    },
    {
        "name": "get_container_logs",
        "description": """获取某个 Docker 容器的日志。

用它排查应用错误和行为。
返回指定容器最近的日志行。

可用容器：api-server、postgres、traffic-generator""",
        "inputSchema": {
            "type": "object",
            "properties": {
                "container": {
                    "type": "string",
                    "description": (
                        "容器名称（api-server、"
                        " postgres、traffic-generator）"
                    ),
                },
                "lines": {
                    "type": "integer",
                    "description": (
                        "返回的日志行数"
                        "（默认：50，上限：200）"
                    ),
                },
            },
            "required": ["container"],
        },
    },
    {
        "name": "write_postmortem",
        "description": """把事故复盘报告写入 postmortems/ 目录。

在事故解决后用它记录：发生了什么、根因是什么、
采取了哪些修复步骤，以及后续待办事项。

报告以 markdown 文件保存，文件名包含时间戳。""",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {
                    "type": "string",
                    "description": (
                        "事故标题"
                        "（例如 'DB Connection Pool Exhaustion'）"
                    ),
                },
                "summary": {
                    "type": "string",
                    "description": "事故简要概述",
                },
                "root_cause": {"type": "string", "description": "根因分析"},
                "timeline": {"type": "string", "description": "事件时间线"},
                "remediation": {
                    "type": "string",
                    "description": "为解决问题所采取的步骤",
                },
                "action_items": {
                    "type": "string",
                    "description": "防止问题复发的后续待办事项",
                },
            },
            "required": ["title", "summary", "root_cause"],
        },
    },
]

# PagerDuty 工具——仅在设置了 PAGERDUTY_API_KEY 时注册
if PAGERDUTY_API_KEY:
    TOOLS.extend(
        [
            {
                "name": "pagerduty_create_incident",
                "description": """创建一个新的 PagerDuty 事故。
    当排查发现需要值班人员立即处理的严重问题时使用。
    该事故会向指定服务的值班人员发起呼叫。
    返回事故 ID 和 URL 以便跟踪。""",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "title": {
                            "type": "string",
                            "description": (
                                "简要的事故标题"
                                "（例如 'API Server -"
                                " DB Connection Pool Exhaustion'）"
                            ),
                        },
                        "description": {
                            "type": "string",
                            "description": (
                                "事故的详细描述，"
                                "包括症状和初步发现"
                            ),
                        },
                        "urgency": {
                            "type": "string",
                            "enum": ["high", "low"],
                            "description": (
                                "事故紧急程度："
                                " 'high' 立即呼叫，"
                                " 'low' 非紧急"
                            ),
                        },
                        "service_id": {
                            "type": "string",
                            "description": (
                                "PagerDuty 服务 ID"
                                "（可选，不填则使用默认值）"
                            ),
                        },
                    },
                    "required": ["title", "description"],
                },
            },
            {
                "name": "pagerduty_update_incident",
                "description": """更新 PagerDuty 事故状态。
    用于在修复过程中确认或解决事故。
    也可添加备注以记录排查进展。""",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "incident_id": {
                            "type": "string",
                            "description": "要更新的 PagerDuty 事故 ID",
                        },
                        "status": {
                            "type": "string",
                            "enum": ["acknowledged", "resolved"],
                            "description": "事故的新状态",
                        },
                        "resolution_note": {
                            "type": "string",
                            "description": (
                                "说明解决方式的备注"
                                "（状态为 'resolved' 时必填）"
                            ),
                        },
                    },
                    "required": ["incident_id", "status"],
                },
            },
            {
                "name": "pagerduty_get_incident",
                "description": """获取某个 PagerDuty 事故的详情。
    返回事故状态、指派人、时间线和备注。
    用于在采取行动前确认当前状态。""",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "incident_id": {
                            "type": "string",
                            "description": "PagerDuty 事故 ID",
                        }
                    },
                    "required": ["incident_id"],
                },
            },
            {
                "name": "pagerduty_list_incidents",
                "description": """列出当前的 PagerDuty 事故。
    返回所有服务中已触发和已确认的事故。
    在排查开始时使用，确认事故是否已存在。""",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "status": {
                            "type": "string",
                            "enum": [
                                "triggered",
                                "acknowledged",
                                "resolved",
                                "all",
                            ],
                            "description": (
                                "按状态过滤（默认 'all'，"
                                "即已触发 + 已确认）"
                            ),
                        },
                        "service_id": {
                            "type": "string",
                            "description": "只筛选某个特定服务（可选）",
                        },
                    },
                    "required": [],
                },
            },
        ]
    )

# Confluence 工具——仅在设置了
# CONFLUENCE_BASE_URL 和 CONFLUENCE_API_TOKEN 时注册
if CONFLUENCE_BASE_URL and CONFLUENCE_API_TOKEN:
    TOOLS.extend(
        [
            {
                "name": "confluence_create_postmortem",
                "description": """在 Confluence 中创建复盘页面。
    重要：只有在用户确认要发布之后才能调用本工具。
    机器人应当主动提议创建复盘，并等待用户确认。
    工作流：
    1. 机器人提议：“我可以在 Confluence 中创建一篇复盘页面。
       回复 'yes' 继续。”
    2. 用户回复：“yes”
    3. 机器人携带事故详情调用本工具
    页面由模板生成，包含以下章节：
    - 事故摘要
    - 时间线
    - 根因
    - 影响
    - 修复步骤
    - 待办事项""",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "title": {
                            "type": "string",
                            "description": (
                                "页面标题（例如 'Post-Mortem:"
                                " 2025-01-15 API Server Outage'）"
                            ),
                        },
                        "incident_summary": {
                            "type": "string",
                            "description": "简述发生了什么",
                        },
                        "timeline": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": (
                                "带时间戳的事件列表"
                                "（例如 ['14:23 - Alert fired'"
                                ", '14:25 - Investigation"
                                " started']）"
                            ),
                        },
                        "root_cause": {
                            "type": "string",
                            "description": "对根因的技术说明",
                        },
                        "impact": {
                            "type": "string",
                            "description": "对用户/业务影响的描述",
                        },
                        "remediation_steps": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "为解决事故所采取的操作列表",
                        },
                        "action_items": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "task": {"type": "string"},
                                    "owner": {"type": "string"},
                                    "due_date": {"type": "string"},
                                },
                            },
                            "description": "带负责人的后续待办事项",
                        },
                        "pagerduty_incident_id": {
                            "type": "string",
                            "description": (
                                "关联的 PagerDuty 事故"
                                " ID（可选，用于互链）"
                            ),
                        },
                    },
                    "required": ["title", "incident_summary", "root_cause"],
                },
            },
            {
                "name": "confluence_get_page",
                "description": """按 ID 或标题获取 Confluence 页面。
    用于读取已有的复盘，或确认某次事故是否已有复盘。""",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "page_id": {
                            "type": "string",
                            "description": "Confluence 页面 ID",
                        },
                        "title": {
                            "type": "string",
                            "description": (
                                "按页面标题搜索"
                                "（与 page_id 二选一）"
                            ),
                        },
                    },
                    "required": [],
                },
            },
            {
                "name": "confluence_list_postmortems",
                "description": """列出 SRE 空间最近的复盘页面。
    返回最近 N 天的复盘，供排查时参考。
    适合查看过去是否有类似事故。""",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "days": {
                            "type": "integer",
                            "description": "回溯 N 天（默认：30）",
                        },
                        "search_term": {
                            "type": "string",
                            "description": (
                                "搜索包含该关键词的复盘"
                                "（例如 'database'"
                                "、'api-server'）"
                            ),
                        },
                    },
                    "required": [],
                },
            },
        ]
    )

# 项目根目录（用于配置文件相关操作）
PROJECT_ROOT = Path(__file__).resolve().parent


async def query_metrics(promql: str) -> dict[str, Any]:
    """用 PromQL 表达式查询 Prometheus。"""
    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(
                f"{PROMETHEUS_URL}/api/v1/query",
                params={"query": promql},
                timeout=10.0,
            )
            response.raise_for_status()
            data = response.json()

        if data["status"] != "success":
            return {
                "content": [
                    {
                        "type": "text",
                        "text": (
                            f"查询失败：{data.get('error', '未知错误')}"
                            f"\n查询：{promql}"
                        ),
                    }
                ],
                "isError": True,
            }

        results = data["data"]["result"]

        if not results:
            return {
                "content": [
                    {
                        "type": "text",
                        "text": (
                            f"查询未返回数据：{promql}\n"
                            "请检查指标名称是否正确，"
                            "或尝试放宽时间范围。"
                        ),
                    }
                ]
            }

        # 格式化结果，提高可读性
        formatted_lines = [f"查询：{promql}", f"结果（{len(results)} 条序列）：", ""]

        for r in results:
            labels = r.get("metric", {})
            if "value" in r:
                timestamp, value = r["value"]
                label_str = ", ".join(
                    f"{k}={v}" for k, v in labels.items() if k != "__name__"
                )
                formatted_lines.append(f"  {label_str or '值'}: {value}")
            elif "values" in r:
                label_str = ", ".join(
                    f"{k}={v}" for k, v in labels.items() if k != "__name__"
                )
                latest_value = r["values"][-1][1] if r["values"] else "N/A"
                formatted_lines.append(
                    f"  {label_str or '值'}: {latest_value}（最新）"
                )

        return {"content": [{"type": "text", "text": "\n".join(formatted_lines)}]}

    except httpx.ConnectError:
        return {
            "content": [
                {
                    "type": "text",
                    "text": (
                        "无法连接 localhost:9090 上的 Prometheus。\n"
                        "请确认已运行：docker-compose up"
                    ),
                }
            ],
            "isError": True,
        }
    except Exception as e:
        return {
            "content": [
                {
                    "type": "text",
                    "text": f"执行查询出错：{str(e)}\n查询：{promql}",
                }
            ],
            "isError": True,
        }


async def list_metrics() -> dict[str, Any]:
    """列出 Prometheus 中可用的指标。"""
    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(
                f"{PROMETHEUS_URL}/api/v1/label/__name__/values", timeout=10.0
            )
            response.raise_for_status()
            data = response.json()

        metrics = data.get("data", [])

        # 按前缀对指标分组，便于阅读
        grouped = {
            "http": [m for m in metrics if m.startswith("http_")],
            "db": [m for m in metrics if m.startswith("db_")],
            "container": [m for m in metrics if m.startswith("container_")],
            "other": [
                m
                for m in metrics
                if not any(
                    m.startswith(p)
                    for p in ["http_", "db_", "container_", "go_", "promhttp_", "up"]
                )
            ],
        }

        lines = [f"可用指标（共 {len(metrics)} 个）：", ""]
        for category, metric_list in grouped.items():
            if metric_list:
                lines.append(f"{category.upper()}：")
                for m in metric_list:
                    lines.append(f"  - {m}")
                lines.append("")

        lines.append("使用 query_metrics() 并传入这些指标名称即可获取数值。")

        return {"content": [{"type": "text", "text": "\n".join(lines)}]}

    except httpx.ConnectError:
        return {
            "content": [
                {"type": "text", "text": "无法连接 Prometheus。它是否在运行？"}
            ],
            "isError": True,
        }
    except Exception as e:
        return {
            "content": [{"type": "text", "text": f"列出指标出错：{str(e)}"}],
            "isError": True,
        }


async def get_service_health() -> dict[str, Any]:
    """获取所有服务的整体健康摘要。"""
    health_lines = ["=== 服务健康摘要 ===", ""]
    issues = []

    async with httpx.AsyncClient() as client:
        # 检查错误率
        try:
            response = await client.get(
                f"{PROMETHEUS_URL}/api/v1/query",
                params={
                    "query": (
                        'sum(rate(http_requests_total'
                        '{status="500"}[1m]))'
                        ' by (service)'
                    )
                },
                timeout=10.0,
            )
            if response.status_code == 200:
                data = response.json()
                if data["status"] == "success" and data["data"]["result"]:
                    health_lines.append("错误率（次/秒）：")
                    for r in data["data"]["result"]:
                        service = r["metric"].get("service", "unknown")
                        rate = float(r["value"][1])
                        status = (
                            "[严重]"
                            if rate > 5
                            else "[警告]"
                            if rate > 1
                            else "[正常]"
                        )
                        health_lines.append(
                            f"  {status} {service}：{rate:.2f}/秒"
                        )
                        if rate > 5:
                            issues.append(
                                f"{service} 错误率过高：{rate:.1f}/秒"
                            )
                    health_lines.append("")
        except Exception as e:
            health_lines.append(f"错误率：查询失败（{e}）")
            health_lines.append("")

        # 检查延迟
        try:
            response = await client.get(
                f"{PROMETHEUS_URL}/api/v1/query",
                params={
                    "query": (
                        "histogram_quantile(0.99,"
                        " rate(http_request_duration"
                        "_milliseconds_bucket[1m]))"
                    )
                },
                timeout=10.0,
            )
            if response.status_code == 200:
                data = response.json()
                if data["status"] == "success" and data["data"]["result"]:
                    health_lines.append("P99 延迟：")
                    for r in data["data"]["result"]:
                        service = r["metric"].get("service", "unknown")
                        latency = float(r["value"][1])
                        status = (
                            "[严重]"
                            if latency > 1000
                            else "[警告]"
                            if latency > 500
                            else "[正常]"
                        )
                        health_lines.append(
                            f"  {status} {service}：{latency:.0f}ms"
                        )
                        if latency > 1000:
                            issues.append(
                                f"{service} 延迟过高：{latency:.0f}ms"
                            )
                    health_lines.append("")
        except Exception as e:
            health_lines.append(f"P99 延迟：查询失败（{e}）")
            health_lines.append("")

        # 检查数据库连接
        try:
            response = await client.get(
                f"{PROMETHEUS_URL}/api/v1/query",
                params={"query": "db_connections_active"},
                timeout=10.0,
            )
            if response.status_code == 200:
                data = response.json()
                if data["status"] == "success" and data["data"]["result"]:
                    active = float(data["data"]["result"][0]["value"][1])
                    status = (
                        "[严重]"
                        if active > 90
                        else "[警告]"
                        if active > 70
                        else "[正常]"
                    )
                    health_lines.append("数据库连接：")
                    health_lines.append(f"  {status}：{active:.0f}/100 已用")
                    if active > 90:
                        issues.append(
                            f"数据库连接池接近耗尽：{active:.0f}/100"
                        )
                    health_lines.append("")
        except Exception as e:
            health_lines.append(f"数据库连接：查询失败（{e}）")
            health_lines.append("")

        # 检查服务在线状态
        try:
            response = await client.get(
                f"{PROMETHEUS_URL}/api/v1/query",
                params={"query": "up"},
                timeout=10.0,
            )
            if response.status_code == 200:
                data = response.json()
                if data["status"] == "success" and data["data"]["result"]:
                    health_lines.append("服务状态：")
                    for r in data["data"]["result"]:
                        service = r["metric"].get(
                            "service", r["metric"].get("job", "unknown")
                        )
                        is_up = int(float(r["value"][1])) == 1
                        status = "[在线]" if is_up else "[离线]"
                        health_lines.append(f"  {status}：{service}")
                        if not is_up:
                            issues.append(f"服务离线：{service}")
                    health_lines.append("")
        except Exception as e:
            health_lines.append(f"服务状态：查询失败（{e}）")
            health_lines.append("")

    # 添加摘要
    health_lines.append("=== 摘要 ===")
    if issues:
        health_lines.append("检测到的问题：")
        for issue in issues:
            health_lines.append(f"  - {issue}")
    else:
        health_lines.append("所有系统健康")

    return {"content": [{"type": "text", "text": "\n".join(health_lines)}]}


async def get_logs(service: str, level: str = "all", lines: int = 20) -> dict[str, Any]:
    """从 Docker 容器拉取真实日志。"""
    lines = min(lines, 100)  # 上限 100 行

    # 把服务名映射到容器名
    service_to_container = {
        "api-server": "api-server",
        "user-svc": "api-server",  # user-svc 运行在 api-server 容器中
        "payment-svc": "api-server",  # payment-svc 运行在 api-server 容器中
        "auth-svc": "api-server",  # auth-svc 运行在 api-server 容器中
        "postgres": "postgres",
    }

    container = service_to_container.get(service)
    if not container:
        return {
            "content": [
                {
                    "type": "text",
                    "text": (
                        f"未知服务：{service}\n"
                        "有效服务："
                        f"{', '.join(service_to_container.keys())}"
                    ),
                }
            ],
            "isError": True,
        }

    # 复用 get_container_logs 拉取真实日志
    return await get_container_logs(container, lines)


async def get_alerts() -> dict[str, Any]:
    """获取当前正在触发的告警。模拟实现——演示环境没有运行 AlertManager。"""
    elapsed = time.time() - START_TIME
    incident_active = elapsed > 15

    alerts = []

    if incident_active:
        incident_duration = int(elapsed - 15)
        alerts = [
            {
                "status": "FIRING",
                "severity": "critical",
                "name": "HighErrorRate",
                "service": "api-server",
                "description": "错误率为 23.4%（阈值：5%）",
                "duration": f"{incident_duration} 秒",
            },
            {
                "status": "FIRING",
                "severity": "critical",
                "name": "DBConnectionPoolExhausted",
                "service": "postgres",
                "description": "连接池已用 98/100（阈值：90%）",
                "duration": f"{incident_duration} 秒",
            },
            {
                "status": "FIRING",
                "severity": "warning",
                "name": "HighLatencyP99",
                "service": "api-server",
                "description": "P99 延迟为 2847ms（阈值：500ms）",
                "duration": f"{incident_duration - 5} 秒",
            },
            {
                "status": "PENDING",
                "severity": "warning",
                "name": "HighCPUUsage",
                "service": "api-server",
                "description": "CPU 使用率为 87%（阈值：80%）",
                "duration": "已持续 45 秒",
            },
        ]
    else:
        # 健康状态——没有告警，或只有已恢复的告警
        alerts = [
            {
                "status": "RESOLVED",
                "severity": "info",
                "name": "HighLatencyP99",
                "service": "payment-svc",
                "description": "P99 延迟已恢复正常",
                "duration": "12 分钟前已恢复",
            },
        ]

    lines = ["=== 活跃告警 ===", ""]

    firing = [a for a in alerts if a["status"] == "FIRING"]
    pending = [a for a in alerts if a["status"] == "PENDING"]
    resolved = [a for a in alerts if a["status"] == "RESOLVED"]

    if firing:
        lines.append("🔴 触发中：")
        for alert in firing:
            lines.append(
                f"  [{alert['severity'].upper()}] {alert['name']} ({alert['service']})"
            )
            lines.append(f"      {alert['description']}")
            lines.append(f"      持续时间：{alert['duration']}")
            lines.append("")

    if pending:
        lines.append("🟡 待触发：")
        for alert in pending:
            lines.append(
                f"  [{alert['severity'].upper()}] {alert['name']} ({alert['service']})"
            )
            lines.append(f"      {alert['description']}")
            lines.append(f"      {alert['duration']}")
            lines.append("")

    if resolved and not firing:
        lines.append("✅ 近期已恢复：")
        for alert in resolved:
            lines.append(
                f"  {alert['name']} ({alert['service']}) - {alert['duration']}"
            )
            lines.append("")

    if not firing and not pending:
        lines.append("✅ 无活跃告警")

    return {"content": [{"type": "text", "text": "\n".join(lines)}]}


async def get_recent_deployments(service: str | None = None) -> dict[str, Any]:
    """获取最近的部署记录。模拟实现——演示环境没有运行部署跟踪系统。"""
    elapsed = time.time() - START_TIME

    # 生成相对于当前时间的模拟部署时间
    now = time.time()

    # 关键部署：api-server 在事故前约 62 秒部署
    # 该时间与事故开始时间吻合
    deployments = [
        {
            "service": "api-server",
            "timestamp": now
            - elapsed
            - 2,  # 约在服务器启动前 2 秒（即事故前约 62 秒）
            "commit": "a7f3d2e",
            "author": "alice",
            "message": "为对齐预发布环境缩减数据库连接池大小",
            "pr": "#1847",
        },
        {
            "service": "api-server",
            "timestamp": now - 3600 * 2,  # 2 小时前
            "commit": "b8c4a1f",
            "author": "bob",
            "message": "为瞬时数据库错误增加重试逻辑",
            "pr": "#1842",
        },
        {
            "service": "payment-svc",
            "timestamp": now - 3600 * 5,  # 5 小时前
            "commit": "c2d9e8f",
            "author": "charlie",
            "message": "将 Stripe SDK 升级到 v12.3.0",
            "pr": "#1839",
        },
        {
            "service": "auth-svc",
            "timestamp": now - 3600 * 24,  # 1 天前
            "commit": "d4e5f6a",
            "author": "diana",
            "message": "为 token 刷新接口增加限流",
            "pr": "#1821",
        },
        {
            "service": "postgres",
            "timestamp": now - 3600 * 24 * 3,  # 3 天前
            "commit": "e5f6a7b",
            "author": "evan",
            "message": "升级到 PostgreSQL 15.2，调整连接参数",
            "pr": "#1798",
        },
    ]

    # 若指定了服务则进行过滤
    if service:
        deployments = [d for d in deployments if d["service"] == service]
        if not deployments:
            return {
                "content": [
                    {
                        "type": "text",
                        "text": f"未找到服务 {service} 的近期部署",
                    }
                ]
            }

    lines = ["=== 近期部署 ===", ""]

    for deploy in deployments:
        # 计算相对时间
        age_seconds = now - deploy["timestamp"]
        if age_seconds < 60:
            age_str = f"{int(age_seconds)} 秒前"
        elif age_seconds < 3600:
            age_str = f"{int(age_seconds / 60)} 分钟前"
        elif age_seconds < 86400:
            age_str = f"{int(age_seconds / 3600)} 小时前"
        else:
            age_str = f"{int(age_seconds / 86400)} 天前"

        time_str = time.strftime(
            "%Y-%m-%d %H:%M:%S", time.localtime(deploy["timestamp"])
        )

        lines.append(f"📦 {deploy['service']} - {age_str}")
        lines.append(f"   提交：{deploy['commit']} ({deploy['pr']})")
        lines.append(f"   作者：{deploy['author']}")
        lines.append(f"   提交信息：{deploy['message']}")
        lines.append(f"   时间：{time_str}")
        lines.append("")

    return {"content": [{"type": "text", "text": "\n".join(lines)}]}


# 基于 CLAUDE.md 的 Runbook 定义
RUNBOOKS = {
    "database_connection_exhaustion": {
        "name": "数据库连接耗尽",
        "symptoms": [
            "api-server 处于 CrashLoopBackOff 或错误率很高",
            "日志中出现 “Connection refused” 或 “too many connections”",
            "db_connections_active 接近上限（100）",
        ],
        "investigate": {
            "description": "诊断数据库连接池耗尽",
            "steps": [
                {
                    "step": 1,
                    "action": "检查当前数据库连接使用率",
                    "query": "db_connections_active",
                    "threshold": "> 90 表示严重耗尽",
                },
                {
                    "step": 2,
                    "action": "检查连接是否在排队",
                    "query": "db_connections_waiting",
                    "threshold": "> 0 表示连接饥饿",
                },
                {
                    "step": 3,
                    "action": "找出哪个服务占着连接",
                    "query": "sum(rate(http_requests_total[1m])) by (service)",
                    "note": "请求率高且连接数高 = 很可能是元凶",
                },
                {
                    "step": 4,
                    "action": "在日志中检查连接泄漏的迹象",
                    "tool": "get_logs",
                    "params": {"service": "postgres", "level": "error"},
                },
                {
                    "step": 5,
                    "action": "检查最近的部署是否有配置变更",
                    "tool": "get_recent_deployments",
                    "note": "留意连接池或超时参数的改动",
                },
            ],
        },
        "remediate": {
            "description": "数据库连接耗尽的修复步骤",
            "immediate_actions": [
                {
                    "priority": 1,
                    "action": "重启受影响服务的 Pod",
                    "command": (
                        "kubectl rollout restart"
                        " deployment/api-server"
                        " -n production"
                    ),
                    "effect": "释放被占用的连接，属临时修复",
                    "risk": "重启期间服务会短暂中断",
                },
                {
                    "priority": 2,
                    "action": "缩容受影响服务以释放连接",
                    "command": (
                        "kubectl scale"
                        " deployment/api-server"
                        " --replicas=1 -n production"
                    ),
                    "effect": "立即缓解连接压力",
                    "risk": "事故期间容量下降",
                },
            ],
            "long_term_fixes": [
                {
                    "action": "复查并修正连接池配置",
                    "details": "检查连接池大小、空闲超时、最大存活时间等参数",
                },
                {
                    "action": "增加连接池指标与告警",
                    "details": "在达到上限前、使用率 70% 时告警",
                },
                {
                    "action": "实现带退避的连接重试",
                    "details": "避免恢复时出现惊群效应",
                },
            ],
            "escalation": {
                "team": "数据库团队",
                "channel": "#dba-oncall",
                "when": "若重启后连接仍未恢复，或该问题反复出现",
            },
        },
    },
    "high_latency_cascade": {
        "name": "高延迟级联",
        "symptoms": [
            "api-server 的 P99 延迟 > 1000ms",
            "下游服务（payment-svc）也变慢",
            "随着超时出现，错误率上升",
        ],
        "investigate": {
            "description": "诊断跨服务的延迟级联",
            "steps": [
                {
                    "step": 1,
                    "action": "检查所有服务的 P99 延迟",
                    "query": 'http_request_duration_milliseconds{quantile="0.99"}',
                    "threshold": "> 500ms 警告，> 2000ms 严重",
                },
                {
                    "step": 2,
                    "action": "确定延迟的来源",
                    "query": (
                        'topk(5, http_request_duration'
                        '_milliseconds{quantile="0.99"})'
                    ),
                    "note": "延迟最高的服务很可能就是源头",
                },
                {
                    "step": 3,
                    "action": "检查数据库查询耗时",
                    "query": "db_connections_waiting",
                    "note": "等待中的连接说明数据库存在瓶颈",
                },
                {
                    "step": 4,
                    "action": "检查是否存在资源约束",
                    "queries": [
                        "container_cpu_usage_ratio",
                        "container_memory_usage_ratio",
                    ],
                    "threshold": (
                        "CPU > 80% 或内存 > 90%"
                        " 表示存在资源压力"
                    ),
                },
                {
                    "step": 5,
                    "action": "查看错误日志中的超时模式",
                    "tool": "get_logs",
                    "params": {"service": "api-server", "level": "error"},
                },
            ],
        },
        "remediate": {
            "description": "延迟级联的修复步骤",
            "immediate_actions": [
                {
                    "priority": 1,
                    "action": "若与数据库相关：检查是否有长查询",
                    "command": (
                        "SELECT * FROM pg_stat_activity"
                        " WHERE state = 'active'"
                        " AND query_start < now()"
                        " - interval '30 seconds'"
                    ),
                    "effect": "找出阻塞中的查询",
                },
                {
                    "priority": 2,
                    "action": "若受限于 CPU：水平扩容",
                    "command": (
                        "kubectl scale"
                        " deployment/api-server"
                        " --replicas=5 -n production"
                    ),
                    "effect": "把负载分摊到更多 Pod 上",
                },
                {
                    "priority": 3,
                    "action": "若受限于内存：重启以清理潜在的内存泄漏",
                    "command": (
                        "kubectl rollout restart"
                        " deployment/api-server"
                        " -n production"
                    ),
                    "effect": "清理内存，重置连接",
                },
            ],
            "long_term_fixes": [
                {
                    "action": "在服务之间加入熔断器",
                    "details": "通过快速失败阻断级联",
                },
                {
                    "action": "在每一层实现请求超时",
                    "details": "确保请求不会无限期挂起",
                },
                {
                    "action": "为高频访问的数据增加缓存",
                    "details": "降低下游服务的负载",
                },
            ],
            "escalation": {
                "team": "平台团队",
                "channel": "#platform-oncall",
                "when": (
                    "若扩容后延迟仍未改善，"
                    "或根因不明确"
                ),
            },
        },
    },
    "elevated_error_rates": {
        "name": "错误率升高",
        "symptoms": [
            'http_requests_total{status="500"} 持续增长',
            "监控告警",
            "用户投诉",
        ],
        "investigate": {
            "description": "诊断 5xx 错误率升高",
            "steps": [
                {
                    "step": 1,
                    "action": "找出哪个服务在报错",
                    "query": (
                        'sum(rate(http_requests_total'
                        '{status="500"}[1m]))'
                        ' by (service)'
                    ),
                    "threshold": "> 1% 警告，> 5% 严重",
                },
                {
                    "step": 2,
                    "action": "计算错误比例",
                    "query": (
                        'sum(rate(http_requests_total'
                        '{status="500"}[1m]))'
                        ' by (service) / '
                        'sum(rate(http_requests_total'
                        '[1m])) by (service)'
                    ),
                    "note": "显示每个服务的错误百分比",
                },
                {
                    "step": 3,
                    "action": "检查是否与延迟相关",
                    "query": 'http_request_duration_milliseconds{quantile="0.99"}',
                    "note": "高延迟 + 错误通常意味着超时",
                },
                {
                    "step": 4,
                    "action": "检查是否存在资源耗尽",
                    "queries": [
                        "db_connections_active",
                        "container_cpu_usage_ratio",
                        "container_memory_usage_ratio",
                    ],
                },
                {
                    "step": 5,
                    "action": "查看日志中的具体报错信息",
                    "tool": "get_logs",
                    "params": {"service": "api-server", "level": "error"},
                },
                {
                    "step": 6,
                    "action": "检查最近的部署",
                    "tool": "get_recent_deployments",
                    "note": "最近的变更往往就是原因",
                },
            ],
        },
        "remediate": {
            "description": "修复方式取决于上面定位出的根因",
            "decision_tree": [
                {
                    "condition": "如果由数据库连接耗尽引起",
                    "action": "按 database_connection_exhaustion 这个 Runbook 处理",
                },
                {
                    "condition": "如果由高延迟/超时引起",
                    "action": "按 high_latency_cascade 这个 Runbook 处理",
                },
                {
                    "condition": "如果由最近的部署引起",
                    "action": "回滚该部署",
                    "command": (
                        "kubectl rollout undo"
                        " deployment/api-server"
                        " -n production"
                    ),
                },
                {
                    "condition": "如果由外部依赖故障引起",
                    "action": "启用熔断器 / 降级模式",
                },
            ],
            "immediate_actions": [
                {
                    "priority": 1,
                    "action": "若怀疑是最近的部署，立即回滚",
                    "command": (
                        "kubectl rollout undo"
                        " deployment/<service>"
                        " -n production"
                    ),
                    "effect": "回到最近一次已知可用的状态",
                },
            ],
            "escalation": {
                "team": "视受影响的服务而定",
                "channels": {
                    "api-server": "#platform-oncall",
                    "payment-svc": "#payments-oncall",
                    "auth-svc": "#identity-oncall",
                },
                "when": (
                    "若无法确定根因，"
                    "或修复后错误仍然持续"
                ),
            },
        },
    },
}


async def execute_runbook(runbook: str, phase: str) -> dict[str, Any]:
    """执行一个有文档记录的 Runbook 以应对事故。"""
    if runbook not in RUNBOOKS:
        return {
            "content": [
                {
                    "type": "text",
                    "text": (
                        f"未知 Runbook：{runbook}\n"
                        "可用 Runbook："
                        f"{', '.join(RUNBOOKS.keys())}"
                    ),
                }
            ],
            "isError": True,
        }

    rb = RUNBOOKS[runbook]
    lines = [f"=== Runbook：{rb['name']} ===", ""]

    if phase == "investigate":
        # 展示症状，用于确认是否选对了 Runbook
        lines.append("症状（请确认与您的事故吻合）：")
        for symptom in rb["symptoms"]:
            lines.append(f"  • {symptom}")
        lines.append("")

        # 展示排查步骤
        inv = rb["investigate"]
        lines.append(f"排查：{inv['description']}")
        lines.append("")

        for step in inv["steps"]:
            lines.append(f"第 {step['step']} 步：{step['action']}")

            if "query" in step:
                lines.append(f"  → 执行查询：{step['query']}")
            if "queries" in step:
                for q in step["queries"]:
                    lines.append(f"  → 执行查询：{q}")
            if "tool" in step:
                lines.append(f"  → 使用工具：{step['tool']}")
                if "params" in step:
                    params_str = ", ".join(
                        f"{k}={v}" for k, v in step["params"].items()
                    )
                    lines.append(f"     参数：{params_str}")
            if "threshold" in step:
                lines.append(f"  → 阈值：{step['threshold']}")
            if "note" in step:
                lines.append(f"  → 备注：{step['note']}")
            lines.append("")

        lines.append(
            "完成排查后，"
            "用 phase='remediate' 再次执行本 Runbook"
        )

    elif phase == "remediate":
        rem = rb["remediate"]
        lines.append(f"修复：{rem['description']}")
        lines.append("")

        # 若有决策树则展示
        if "decision_tree" in rem:
            lines.append("决策树：")
            for decision in rem["decision_tree"]:
                lines.append(f"  如果：{decision['condition']}")
                lines.append(f"  那么：{decision['action']}")
                if "command" in decision:
                    lines.append(f"       命令：{decision['command']}")
                lines.append("")

        # 展示立即执行的操作
        if "immediate_actions" in rem:
            lines.append("立即执行的操作：")
            for action in rem["immediate_actions"]:
                lines.append(f"  [{action['priority']}] {action['action']}")
                if "command" in action:
                    lines.append(f"      命令：{action['command']}")
                if "effect" in action:
                    lines.append(f"      效果：{action['effect']}")
                if "risk" in action:
                    lines.append(f"      风险：{action['risk']}")
                lines.append("")

        # 展示长期修复措施
        if "long_term_fixes" in rem:
            lines.append("长期修复措施（事故后执行）：")
            for fix in rem["long_term_fixes"]:
                lines.append(f"  • {fix['action']}")
                lines.append(f"    {fix['details']}")
            lines.append("")

        # 展示升级路径
        if "escalation" in rem:
            esc = rem["escalation"]
            lines.append("升级路径：")
            if "team" in esc:
                lines.append(f"  团队：{esc['team']}")
            if "channel" in esc:
                lines.append(f"  渠道：{esc['channel']}")
            if "channels" in esc:
                for svc, channel in esc["channels"].items():
                    lines.append(f"  {svc}：{channel}")
            if "when" in esc:
                lines.append(f"  时机：{esc['when']}")

    return {"content": [{"type": "text", "text": "\n".join(lines)}]}


# ============================================================================
# PagerDuty 集成处理器
# ============================================================================


async def pagerduty_create_incident(
    title: str, description: str, urgency: str = "high", service_id: str | None = None
) -> dict[str, Any]:
    """创建一个 PagerDuty 事故。"""
    if not PAGERDUTY_API_KEY:
        return {
            "content": [
                {
                    "type": "text",
                    "text": "PagerDuty 未配置。请在 .env 中设置 PAGERDUTY_API_KEY",
                }
            ],
            "isError": True,
        }

    service = service_id or PAGERDUTY_SERVICE_ID
    if not service:
        return {
            "content": [
                {
                    "type": "text",
                    "text": (
                        "未提供服务 ID，且 .env 中"
                        " 未设置"
                        " PAGERDUTY_SERVICE_ID"
                    ),
                }
            ],
            "isError": True,
        }

    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(
                f"{PAGERDUTY_BASE_URL}/incidents",
                headers={
                    "Authorization": f"Token token={PAGERDUTY_API_KEY}",
                    "Content-Type": "application/json",
                    "From": PAGERDUTY_FROM_EMAIL or "sre-bot@example.com",
                },
                json={
                    "incident": {
                        "type": "incident",
                        "title": title,
                        "service": {"id": service, "type": "service_reference"},
                        "urgency": urgency,
                        "body": {"type": "incident_body", "details": description},
                    }
                },
                timeout=10.0,
            )
            response.raise_for_status()
            incident = response.json()["incident"]

            return {
                "content": [
                    {
                        "type": "text",
                        "text": f"已创建 PagerDuty 事故：\n"
                        f"  ID: {incident['id']}\n"
                        f"  URL: {incident['html_url']}\n"
                        f"  状态：{incident['status']}\n"
                        f"  紧急程度：{incident['urgency']}",
                    }
                ]
            }
    except httpx.HTTPStatusError as e:
        return {
            "content": [
                {
                    "type": "text",
                    "text": (
                        "PagerDuty API 错误："
                        f"{e.response.status_code}"
                        f" - {e.response.text}"
                    ),
                }
            ],
            "isError": True,
        }
    except Exception as e:
        return {
            "content": [{"type": "text", "text": f"创建事故出错：{str(e)}"}],
            "isError": True,
        }


async def pagerduty_update_incident(
    incident_id: str, status: str, resolution_note: str | None = None
) -> dict[str, Any]:
    """更新 PagerDuty 事故状态。"""
    if not PAGERDUTY_API_KEY:
        return {
            "content": [{"type": "text", "text": "PagerDuty 未配置"}],
            "isError": True,
        }

    try:
        headers = {
            "Authorization": f"Token token={PAGERDUTY_API_KEY}",
            "Content-Type": "application/json",
            "From": PAGERDUTY_FROM_EMAIL or "sre-bot@example.com",
        }

        async with httpx.AsyncClient() as client:
            response = await client.put(
                f"{PAGERDUTY_BASE_URL}/incidents/{incident_id}",
                headers=headers,
                json={
                    "incident": {
                        "id": incident_id,
                        "type": "incident_reference",
                        "status": status,
                    }
                },
                timeout=10.0,
            )
            response.raise_for_status()
            incident = response.json()["incident"]

            # 若提供了解决备注则添加
            if resolution_note and status == "resolved":
                await client.post(
                    f"{PAGERDUTY_BASE_URL}/incidents/{incident_id}/notes",
                    headers=headers,
                    json={"note": {"content": f"解决方案：{resolution_note}"}},
                    timeout=10.0,
                )

            return {
                "content": [
                    {
                        "type": "text",
                        "text": f"已更新事故 {incident_id}：\n"
                        f"  状态：{incident['status']}\n"
                        f"  URL: {incident['html_url']}",
                    }
                ]
            }
    except httpx.HTTPStatusError as e:
        return {
            "content": [
                {
                    "type": "text",
                    "text": (
                        "PagerDuty API 错误："
                        f"{e.response.status_code}"
                        f" - {e.response.text}"
                    ),
                }
            ],
            "isError": True,
        }
    except Exception as e:
        return {
            "content": [{"type": "text", "text": f"更新事故出错：{str(e)}"}],
            "isError": True,
        }


async def pagerduty_get_incident(incident_id: str) -> dict[str, Any]:
    """获取 PagerDuty 事故详情。"""
    if not PAGERDUTY_API_KEY:
        return {
            "content": [{"type": "text", "text": "PagerDuty 未配置"}],
            "isError": True,
        }

    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(
                f"{PAGERDUTY_BASE_URL}/incidents/{incident_id}",
                headers={"Authorization": f"Token token={PAGERDUTY_API_KEY}"},
                timeout=10.0,
            )
            response.raise_for_status()
            incident = response.json()["incident"]

            lines = [
                f"=== PagerDuty 事故 {incident_id} ===",
                f"标题：{incident['title']}",
                f"状态：{incident['status']}",
                f"紧急程度：{incident['urgency']}",
                f"创建时间：{incident['created_at']}",
                f"服务：{incident['service']['summary']}",
                f"URL: {incident['html_url']}",
            ]

            if incident.get("assignments"):
                assignees = [a["assignee"]["summary"] for a in incident["assignments"]]
                lines.append(f"指派给：{', '.join(assignees)}")

            return {"content": [{"type": "text", "text": "\n".join(lines)}]}
    except httpx.HTTPStatusError as e:
        return {
            "content": [
                {
                    "type": "text",
                    "text": (
                        "PagerDuty API 错误："
                        f"{e.response.status_code}"
                        f" - {e.response.text}"
                    ),
                }
            ],
            "isError": True,
        }
    except Exception as e:
        return {
            "content": [{"type": "text", "text": f"获取事故出错：{str(e)}"}],
            "isError": True,
        }


async def pagerduty_list_incidents(
    status: str = "all", service_id: str | None = None
) -> dict[str, Any]:
    """列出 PagerDuty 事故。"""
    if not PAGERDUTY_API_KEY:
        return {
            "content": [{"type": "text", "text": "PagerDuty 未配置"}],
            "isError": True,
        }

    try:
        params = {"limit": 25}
        if status == "all":
            params["statuses[]"] = ["triggered", "acknowledged"]
        else:
            params["statuses[]"] = [status]
        if service_id:
            params["service_ids[]"] = [service_id]

        async with httpx.AsyncClient() as client:
            response = await client.get(
                f"{PAGERDUTY_BASE_URL}/incidents",
                headers={"Authorization": f"Token token={PAGERDUTY_API_KEY}"},
                params=params,
                timeout=10.0,
            )
            response.raise_for_status()
            incidents = response.json()["incidents"]

            if not incidents:
                return {
                    "content": [{"type": "text", "text": "未找到活跃事故。"}]
                }

            lines = [f"=== 活跃 PagerDuty 事故（{len(incidents)}）===", ""]
            for inc in incidents:
                status_emoji = {
                    "triggered": "[TRIG]",
                    "acknowledged": "[ACK]",
                    "resolved": "[DONE]",
                }
                lines.append(f"{status_emoji.get(inc['status'], '[?]')} {inc['title']}")
                lines.append(
                    f"    ID: {inc['id']} | 服务：{inc['service']['summary']}"
                )
                lines.append(f"    创建时间：{inc['created_at']}")
                lines.append("")

            return {"content": [{"type": "text", "text": "\n".join(lines)}]}
    except httpx.HTTPStatusError as e:
        return {
            "content": [
                {
                    "type": "text",
                    "text": (
                        "PagerDuty API 错误："
                        f"{e.response.status_code}"
                        f" - {e.response.text}"
                    ),
                }
            ],
            "isError": True,
        }
    except Exception as e:
        return {
            "content": [{"type": "text", "text": f"列出事故出错：{str(e)}"}],
            "isError": True,
        }


# ============================================================================
# Confluence 集成处理器
# ============================================================================


def get_confluence_auth_header() -> str:
    """为 Confluence API 生成 Basic 认证头。"""
    credentials = f"{CONFLUENCE_USER_EMAIL}:{CONFLUENCE_API_TOKEN}"
    encoded = base64.b64encode(credentials.encode()).decode()
    return f"Basic {encoded}"


def generate_postmortem_content(
    incident_summary: str,
    timeline: list[str],
    root_cause: str,
    impact: str,
    remediation_steps: list[str],
    action_items: list[dict],
    pagerduty_incident_id: str | None = None,
) -> str:
    """为复盘生成 Confluence Storage Format（XHTML）。"""
    esc = html.escape

    # 构建时间线章节
    timeline_html = ""
    if timeline:
        timeline_html = (
            "<ul>" + "".join(f"<li>{esc(item)}</li>" for item in timeline) + "</ul>"
        )
    else:
        timeline_html = "<p><em>时间线待补充</em></p>"

    # 构建修复步骤章节
    remediation_html = ""
    if remediation_steps:
        remediation_html = (
            "<ul>"
            + "".join(f"<li>{esc(step)}</li>" for step in remediation_steps)
            + "</ul>"
        )
    else:
        remediation_html = "<p><em>修复步骤待补充</em></p>"

    # 构建待办事项表格
    action_items_html = """
    <table>
        <thead><tr><th>任务</th><th>负责人</th>
        <th>截止日期</th><th>状态</th></tr></thead>
        <tbody>
    """
    if action_items:
        for item in action_items:
            action_items_html += f"""
            <tr>
                <td>{esc(item.get("task", "待定"))}</td>
                <td>{esc(item.get("owner", "待定"))}</td>
                <td>{esc(item.get("due_date", "待定"))}</td>
                <td>待处理</td>
            </tr>
            """
    else:
        action_items_html += (
            "<tr><td colspan='4'><em>待办事项待补充</em></td></tr>"
        )
    action_items_html += "</tbody></table>"

    # 若提供则添加 PagerDuty 链接
    pd_link = ""
    if pagerduty_incident_id:
        pd_link = (
            f"<p><strong>PagerDuty 事故：</strong> {esc(pagerduty_incident_id)}</p>"
        )

    return f"""
    <h1>事故摘要</h1>
    {pd_link}
    <p>{esc(incident_summary)}</p>

    <h1>时间线</h1>
    {timeline_html}

    <h1>根因</h1>
    <p>{esc(root_cause)}</p>

    <h1>影响</h1>
    <p>{esc(impact) if impact else "<em>影响评估待补充</em>"}</p>

    <h1>修复步骤</h1>
    {remediation_html}

    <h1>待办事项</h1>
    {action_items_html}

    <hr/>
    <p><em>由 SRE Bot 生成于
    {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}</em></p>
    """


async def confluence_create_postmortem(
    title: str,
    incident_summary: str,
    root_cause: str,
    timeline: list[str] | None = None,
    impact: str | None = None,
    remediation_steps: list[str] | None = None,
    action_items: list[dict] | None = None,
    pagerduty_incident_id: str | None = None,
) -> dict[str, Any]:
    """在 Confluence 中创建复盘页面。"""
    if not CONFLUENCE_API_TOKEN or not CONFLUENCE_BASE_URL:
        return {
            "content": [
                {
                    "type": "text",
                    "text": (
                        "Confluence 未配置。"
                        " 请在 .env 中设置"
                        " CONFLUENCE_* 变量"
                    ),
                }
            ],
            "isError": True,
        }

    content = generate_postmortem_content(
        incident_summary=incident_summary,
        timeline=timeline or [],
        root_cause=root_cause,
        impact=impact or "",
        remediation_steps=remediation_steps or [],
        action_items=action_items or [],
        pagerduty_incident_id=pagerduty_incident_id,
    )

    page_data = {
        "type": "page",
        "title": title,
        "space": {"key": CONFLUENCE_SPACE_KEY},
        "body": {"storage": {"value": content, "representation": "storage"}},
    }

    if CONFLUENCE_PARENT_PAGE_ID:
        page_data["ancestors"] = [{"id": CONFLUENCE_PARENT_PAGE_ID}]

    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(
                f"{CONFLUENCE_BASE_URL}/rest/api/content",
                headers={
                    "Authorization": get_confluence_auth_header(),
                    "Content-Type": "application/json",
                },
                json=page_data,
                timeout=15.0,
            )
            response.raise_for_status()
            page = response.json()

            page_url = f"{CONFLUENCE_BASE_URL}{page['_links']['webui']}"

            return {
                "content": [
                    {
                        "type": "text",
                        "text": f"已创建复盘页面：\n"
                        f"  标题：{page['title']}\n"
                        f"  ID: {page['id']}\n"
                        f"  URL: {page_url}",
                    }
                ]
            }
    except httpx.HTTPStatusError as e:
        return {
            "content": [
                {
                    "type": "text",
                    "text": (
                        "Confluence API 错误："
                        f"{e.response.status_code}"
                        f" - {e.response.text}"
                    ),
                }
            ],
            "isError": True,
        }
    except Exception as e:
        return {
            "content": [
                {"type": "text", "text": f"创建复盘出错：{str(e)}"}
            ],
            "isError": True,
        }


async def confluence_get_page(
    page_id: str | None = None, title: str | None = None
) -> dict[str, Any]:
    """按 ID 或标题获取 Confluence 页面。"""
    if not CONFLUENCE_API_TOKEN:
        return {
            "content": [{"type": "text", "text": "Confluence 未配置"}],
            "isError": True,
        }

    if not page_id and not title:
        return {
            "content": [{"type": "text", "text": "请提供 page_id 或 title"}],
            "isError": True,
        }

    try:
        async with httpx.AsyncClient() as client:
            if page_id:
                response = await client.get(
                    f"{CONFLUENCE_BASE_URL}/rest/api/content/{page_id}",
                    headers={"Authorization": get_confluence_auth_header()},
                    params={"expand": "body.storage,version"},
                    timeout=10.0,
                )
            else:
                response = await client.get(
                    f"{CONFLUENCE_BASE_URL}/rest/api/content",
                    headers={"Authorization": get_confluence_auth_header()},
                    params={
                        "title": title,
                        "spaceKey": CONFLUENCE_SPACE_KEY,
                        "expand": "body.storage,version",
                    },
                    timeout=10.0,
                )

            response.raise_for_status()
            data = response.json()

            if "results" in data:
                if not data["results"]:
                    return {
                        "content": [
                            {
                                "type": "text",
                                "text": f"未找到标题为 {title} 的页面",
                            }
                        ]
                    }
                page = data["results"][0]
            else:
                page = data

            page_url = f"{CONFLUENCE_BASE_URL}{page['_links']['webui']}"

            return {
                "content": [
                    {
                        "type": "text",
                        "text": f"=== Confluence 页面 ===\n"
                        f"标题：{page['title']}\n"
                        f"ID: {page['id']}\n"
                        f"版本：{page['version']['number']}\n"
                        f"URL: {page_url}",
                    }
                ]
            }
    except httpx.HTTPStatusError as e:
        return {
            "content": [
                {
                    "type": "text",
                    "text": (
                        "Confluence API 错误："
                        f"{e.response.status_code}"
                        f" - {e.response.text}"
                    ),
                }
            ],
            "isError": True,
        }
    except Exception as e:
        return {
            "content": [{"type": "text", "text": f"获取页面出错：{str(e)}"}],
            "isError": True,
        }


async def confluence_list_postmortems(
    days: int = 30, search_term: str | None = None
) -> dict[str, Any]:
    """列出最近的复盘页面。"""
    if not CONFLUENCE_API_TOKEN:
        return {
            "content": [{"type": "text", "text": "Confluence 未配置"}],
            "isError": True,
        }

    try:
        # 使用 CQL（Confluence Query Language）进行搜索
        cql = f'space = "{CONFLUENCE_SPACE_KEY}" AND title ~ "Post-Mortem"'
        cql += f' AND created >= now("-{days}d")'
        if search_term:
            sanitized = search_term.replace('"', '\\"').replace("'", "\\'")
            cql += f' AND text ~ "{sanitized}"'

        async with httpx.AsyncClient() as client:
            response = await client.get(
                f"{CONFLUENCE_BASE_URL}/rest/api/content/search",
                headers={"Authorization": get_confluence_auth_header()},
                params={"cql": cql, "limit": 20, "expand": "version"},
                timeout=10.0,
            )
            response.raise_for_status()
            results = response.json().get("results", [])

            if not results:
                return {
                    "content": [{"type": "text", "text": "未找到复盘页面。"}]
                }

            lines = [f"=== 最近的复盘（{len(results)}）===", ""]
            for page in results:
                page_url = f"{CONFLUENCE_BASE_URL}{page['_links']['webui']}"
                lines.append(f"- {page['title']}")
                lines.append(
                    f"  ID: {page['id']}"
                    f" | 最后修改：{page['version']['when'][:10]}"
                )
                lines.append(f"  URL: {page_url}")
                lines.append("")

            return {"content": [{"type": "text", "text": "\n".join(lines)}]}
    except httpx.HTTPStatusError as e:
        return {
            "content": [
                {
                    "type": "text",
                    "text": (
                        "Confluence API 错误："
                        f"{e.response.status_code}"
                        f" - {e.response.text}"
                    ),
                }
            ],
            "isError": True,
        }
    except Exception as e:
        return {
            "content": [
                {"type": "text", "text": f"列出复盘出错：{str(e)}"}
            ],
            "isError": True,
        }


# ========== 配置文件工具 ==========


async def read_config_file(path: str) -> dict[str, Any]:
    """从项目目录读取配置文件。"""
    try:
        # 安全：只允许从 config 目录读取
        full_path = (PROJECT_ROOT / path).resolve()
        allowed_root = (PROJECT_ROOT / "config").resolve()
        if not full_path.is_relative_to(allowed_root):
            return {
                "content": [
                    {
                        "type": "text",
                        "text": (
                            "错误：只能读取"
                            " config/ 目录下的文件。"
                            f"收到：{path}"
                        ),
                    }
                ],
                "isError": True,
            }

        if not full_path.exists():
            return {
                "content": [{"type": "text", "text": f"文件不存在：{path}"}],
                "isError": True,
            }

        with open(full_path, "r") as f:
            content = f.read()

        return {"content": [{"type": "text", "text": f"=== {path} ===\n\n{content}"}]}
    except Exception as e:
        return {
            "content": [{"type": "text", "text": f"读取文件出错：{str(e)}"}],
            "isError": True,
        }


async def edit_config_file(path: str, old_value: str, new_value: str) -> dict[str, Any]:
    """通过替换某个值来编辑配置文件。"""
    try:
        # 安全：只允许编辑 config 目录
        full_path = (PROJECT_ROOT / path).resolve()
        allowed_root = (PROJECT_ROOT / "config").resolve()
        if not full_path.is_relative_to(allowed_root):
            return {
                "content": [
                    {
                        "type": "text",
                        "text": (
                            "错误：只能编辑"
                            " config/ 目录下的文件。"
                            f"收到：{path}"
                        ),
                    }
                ],
                "isError": True,
            }

        if not full_path.exists():
            return {
                "content": [{"type": "text", "text": f"文件不存在：{path}"}],
                "isError": True,
            }

        with open(full_path, "r") as f:
            content = f.read()

        if old_value not in content:
            return {
                "content": [
                    {
                        "type": "text",
                        "text": (
                            f"错误：在 {path} 中"
                            f"找不到 '{old_value}'。"
                            f"\n\n当前内容：\n{content}"
                        ),
                    }
                ],
                "isError": True,
            }

        new_content = content.replace(old_value, new_value, 1)

        with open(full_path, "w") as f:
            f.write(new_content)

        return {
            "content": [
                {
                    "type": "text",
                    "text": (
                        f"已更新 {path}：\n"
                        f"- 原值：{old_value}\n"
                        f"- 新值：{new_value}"
                    ),
                }
            ]
        }
    except Exception as e:
        return {
            "content": [{"type": "text", "text": f"编辑文件出错：{str(e)}"}],
            "isError": True,
        }


async def run_shell_command(command: str) -> dict[str, Any]:
    """在项目目录中执行 shell 命令。"""
    try:
        # 安全地把命令解析为 token（拒绝引号不配对的情况）
        try:
            args = shlex.split(command)
        except ValueError as e:
            return {
                "content": [
                    {"type": "text", "text": f"错误：命令语法无效：{e}"}
                ],
                "isError": True,
            }

        if not args:
            return {
                "content": [{"type": "text", "text": "错误：命令为空"}],
                "isError": True,
            }

        # 安全：按允许列表校验可执行文件与子命令。
        # “docker-compose” 是单一二进制；“docker compose/ps/logs” 则是
        # “docker” 二进制的子命令。
        allowed_commands = {
            "docker-compose": {"up", "down", "ps", "logs", "restart", "build"},
            "docker": {"compose", "ps", "logs"},
        }

        executable = args[0]
        if executable not in allowed_commands:
            return {
                "content": [
                    {
                        "type": "text",
                        "text": (
                            "错误：只允许执行 docker/docker-compose"
                            " 命令。"
                            f"收到：{executable}"
                        ),
                    }
                ],
                "isError": True,
            }

        allowed_subs = allowed_commands[executable]
        if allowed_subs is not None:
            subcommand = args[1] if len(args) > 1 else ""
            if subcommand not in allowed_subs:
                return {
                    "content": [
                        {
                            "type": "text",
                            "text": (
                                f"错误：'{executable}"
                                f" {subcommand}' 不被"
                                " 允许。允许的命令："
                                f"{', '.join(sorted(allowed_subs))}"
                            ),
                        }
                    ],
                    "isError": True,
                }

        # 使用 exec 执行（不经过 shell），防止通过元字符注入
        process = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=PROJECT_ROOT,
        )

        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=60.0)

        output = stdout.decode("utf-8", errors="replace")
        error = stderr.decode("utf-8", errors="replace")

        result_text = f"$ {command}\n\n"
        if output:
            result_text += f"标准输出：\n{output}\n"
        if error:
            result_text += f"标准错误：\n{error}\n"
        result_text += f"\n退出码：{process.returncode}"

        return {
            "content": [{"type": "text", "text": result_text}],
            "isError": process.returncode != 0,
        }
    except asyncio.TimeoutError:
        return {
            "content": [
                {
                    "type": "text",
                    "text": f"命令在 60 秒后超时：{command}",
                }
            ],
            "isError": True,
        }
    except Exception as e:
        return {
            "content": [{"type": "text", "text": f"执行命令出错：{str(e)}"}],
            "isError": True,
        }


async def get_container_logs(container: str, lines: int = 50) -> dict[str, Any]:
    """获取某个 Docker 容器的日志。"""
    try:
        # 校验容器名
        valid_containers = [
            "api-server",
            "postgres",
            "traffic-generator",
            "prometheus",
            "grafana",
        ]
        if container not in valid_containers:
            return {
                "content": [
                    {
                        "type": "text",
                        "text": (
                            f"无效容器：{container}。"
                            " 可选值："
                            f"{', '.join(valid_containers)}"
                        ),
                    }
                ],
                "isError": True,
            }

        # 限制行数
        lines = min(max(1, lines), 200)

        # 通过 docker-compose 获取日志
        args = [
            "docker-compose",
            "-f",
            "config/docker-compose.yml",
            "logs",
            container,
            f"--tail={lines}",
        ]

        process = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=PROJECT_ROOT,
        )

        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=30.0)

        output = stdout.decode("utf-8", errors="replace")
        error = stderr.decode("utf-8", errors="replace")

        if process.returncode != 0:
            return {
                "content": [{"type": "text", "text": f"获取日志出错：{error}"}],
                "isError": True,
            }

        return {
            "content": [
                {
                    "type": "text",
                    "text": (
                        f"=== 来自 {container}"
                        f" 的日志（最近 {lines} 行）"
                        f" ===\n\n{output}"
                    ),
                }
            ]
        }
    except asyncio.TimeoutError:
        return {
            "content": [
                {"type": "text", "text": f"从 {container} 获取日志超时"}
            ],
            "isError": True,
        }
    except Exception as e:
        return {
            "content": [
                {"type": "text", "text": f"获取容器日志出错：{str(e)}"}
            ],
            "isError": True,
        }


async def write_postmortem(
    title: str,
    summary: str,
    root_cause: str,
    timeline: str = "",
    remediation: str = "",
    action_items: str = "",
) -> dict[str, Any]:
    """把复盘报告写入 postmortems/ 目录。"""

    postmortems_dir = PROJECT_ROOT / "postmortems"
    postmortems_dir.mkdir(exist_ok=True)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"postmortem_{timestamp}.md"
    filepath = postmortems_dir / filename

    content = f"# 事故复盘：{title}\n\n"
    content += f"**日期**：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n"
    content += f"## 摘要\n\n{summary}\n\n"
    content += f"## 根因\n\n{root_cause}\n\n"
    if timeline:
        content += f"## 时间线\n\n{timeline}\n\n"
    if remediation:
        content += f"## 修复措施\n\n{remediation}\n\n"
    if action_items:
        content += f"## 待办事项\n\n{action_items}\n\n"

    with open(filepath, "w") as f:
        f.write(content)

    return {
        "content": [{"type": "text", "text": f"复盘报告已写入 {filename}"}],
        "isError": False,
    }


async def handle_tool_call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """把工具调用路由到相应的处理器。"""
    if name == "query_metrics":
        return await query_metrics(arguments.get("promql", ""))
    elif name == "list_metrics":
        return await list_metrics()
    elif name == "get_service_health":
        return await get_service_health()
    elif name == "get_logs":
        return await get_logs(
            service=arguments.get("service", ""),
            level=arguments.get("level", "all"),
            lines=arguments.get("lines", 20),
        )
    elif name == "get_alerts":
        return await get_alerts()
    elif name == "get_recent_deployments":
        return await get_recent_deployments(service=arguments.get("service"))
    elif name == "execute_runbook":
        return await execute_runbook(
            runbook=arguments.get("runbook", ""),
            phase=arguments.get("phase", "investigate"),
        )
    elif name == "write_postmortem":
        return await write_postmortem(
            title=arguments.get("title", ""),
            summary=arguments.get("summary", ""),
            root_cause=arguments.get("root_cause", ""),
            timeline=arguments.get("timeline", ""),
            remediation=arguments.get("remediation", ""),
            action_items=arguments.get("action_items", ""),
        )
    # PagerDuty 工具
    elif name == "pagerduty_create_incident":
        return await pagerduty_create_incident(
            title=arguments.get("title", ""),
            description=arguments.get("description", ""),
            urgency=arguments.get("urgency", "high"),
            service_id=arguments.get("service_id"),
        )
    elif name == "pagerduty_update_incident":
        return await pagerduty_update_incident(
            incident_id=arguments.get("incident_id", ""),
            status=arguments.get("status", ""),
            resolution_note=arguments.get("resolution_note"),
        )
    elif name == "pagerduty_get_incident":
        return await pagerduty_get_incident(
            incident_id=arguments.get("incident_id", "")
        )
    elif name == "pagerduty_list_incidents":
        return await pagerduty_list_incidents(
            status=arguments.get("status", "all"),
            service_id=arguments.get("service_id"),
        )
    # Confluence 工具
    elif name == "confluence_create_postmortem":
        return await confluence_create_postmortem(
            title=arguments.get("title", ""),
            incident_summary=arguments.get("incident_summary", ""),
            root_cause=arguments.get("root_cause", ""),
            timeline=arguments.get("timeline"),
            impact=arguments.get("impact"),
            remediation_steps=arguments.get("remediation_steps"),
            action_items=arguments.get("action_items"),
            pagerduty_incident_id=arguments.get("pagerduty_incident_id"),
        )
    elif name == "confluence_get_page":
        return await confluence_get_page(
            page_id=arguments.get("page_id"), title=arguments.get("title")
        )
    elif name == "confluence_list_postmortems":
        return await confluence_list_postmortems(
            days=arguments.get("days", 30), search_term=arguments.get("search_term")
        )
    # 配置与基础设施工具
    elif name == "read_config_file":
        return await read_config_file(path=arguments.get("path", ""))
    elif name == "edit_config_file":
        return await edit_config_file(
            path=arguments.get("path", ""),
            old_value=arguments.get("old_value", ""),
            new_value=arguments.get("new_value", ""),
        )
    elif name == "run_shell_command":
        return await run_shell_command(command=arguments.get("command", ""))
    elif name == "get_container_logs":
        return await get_container_logs(
            container=arguments.get("container", ""), lines=arguments.get("lines", 50)
        )
    else:
        return {
            "content": [{"type": "text", "text": f"未知工具：{name}"}],
            "isError": True,
        }


def send_response(response: dict[str, Any]) -> None:
    """向 stdout 发送一个 JSON-RPC 响应。"""
    json_str = json.dumps(response)
    sys.stdout.write(json_str + "\n")
    sys.stdout.flush()


def send_error(id: Any, code: int, message: str) -> None:
    """发送一个 JSON-RPC 错误响应。"""
    send_response(
        {"jsonrpc": "2.0", "id": id, "error": {"code": code, "message": message}}
    )


async def handle_request(request: dict[str, Any]) -> None:
    """处理传入的 JSON-RPC 请求。"""
    method = request.get("method", "")
    req_id = request.get("id")
    params = request.get("params", {})

    if method == "initialize":
        # MCP 初始化
        send_response(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "sre-tools", "version": "1.0.0"},
                },
            }
        )
    elif method == "notifications/initialized":
        # 通知类消息无需响应
        pass
    elif method == "tools/list":
        send_response({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
    elif method == "tools/call":
        tool_name = params.get("name", "")
        arguments = params.get("arguments", {})
        result = await handle_tool_call(tool_name, arguments)
        send_response({"jsonrpc": "2.0", "id": req_id, "result": result})
    else:
        send_error(req_id, -32601, f"未找到方法：{method}")


async def main():
    """主事件循环——从 stdin 读取 JSON-RPC 请求。"""
    # 关闭 stdin 缓冲
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader()
    protocol = asyncio.StreamReaderProtocol(reader)
    await loop.connect_read_pipe(lambda: protocol, sys.stdin)

    while True:
        try:
            line = await reader.readline()
            if not line:
                break

            line = line.decode("utf-8").strip()
            if not line:
                continue

            try:
                request = json.loads(line)
                await handle_request(request)
            except json.JSONDecodeError as e:
                send_error(None, -32700, f"解析错误：{e}")

        except Exception as e:
            # 写入 stderr，避免干扰 JSON-RPC
            print(f"错误：{e}", file=sys.stderr)
            break


if __name__ == "__main__":
    asyncio.run(main())
