"""
Claude 客服工具
实现用于处理支持工单的工具函数
"""

import json
from typing import Literal

from anthropic import beta_tool

from .customer_service_api import (
    KNOWLEDGE_BASE,
    TEAM_ROUTING,
    Ticket,
    TicketCategory,
    TicketGenerator,
    TicketPriority,
    TicketStatus,
)

# 用于演示的全局状态——生产环境中这里应当是数据库
_ticket_queue: list[Ticket] = []
_current_tickets: dict[str, Ticket] = {}
_queue_index = 0


def initialize_ticket_queue(count: int = 25):
    """用生成的工单初始化工单队列"""
    global _ticket_queue, _queue_index, _current_tickets
    _ticket_queue = TicketGenerator.generate_batch(count)
    _queue_index = 0
    _current_tickets = {}


def _get_ticket(ticket_id: str) -> Ticket | None:
    """按 ID 获取工单的辅助函数"""
    return _current_tickets.get(ticket_id)


def _serialize_ticket(ticket: Ticket) -> str:
    """将工单转换为 JSON 字符串"""
    return json.dumps(
        {
            "id": ticket.id,
            "customer_name": ticket.customer_name,
            "customer_email": ticket.customer_email,
            "subject": ticket.subject,
            "description": ticket.description,
            "category": ticket.category.value if ticket.category else None,
            "priority": ticket.priority.value if ticket.priority else None,
            "status": ticket.status.value,
            "created_at": ticket.created_at.isoformat() if ticket.created_at else None,
            "assigned_team": ticket.assigned_team,
            "notes": ticket.notes,
        },
        indent=2,
    )


@beta_tool
def get_next_ticket() -> str:
    """
    从队列中获取下一张未处理的工单。
    以 JSON 字符串返回工单详情。
    """
    global _queue_index

    if _queue_index >= len(_ticket_queue):
        return json.dumps(
            {
                "error": "队列中已没有更多工单",
                "processed": _queue_index,
                "total": len(_ticket_queue),
            }
        )

    ticket = _ticket_queue[_queue_index]
    _queue_index += 1
    _current_tickets[ticket.id] = ticket

    return _serialize_ticket(ticket)


@beta_tool
def classify_ticket(
    ticket_id: str, category: Literal["billing", "technical", "account", "product", "shipping"]
) -> str:
    """
    将工单归类到某个类别。

    参数：
        ticket_id: 工单 ID
        category: 要分配的类别

    返回：
        确认信息
    """
    ticket = _get_ticket(ticket_id)
    if not ticket:
        return json.dumps({"error": f"未找到工单 {ticket_id}"})

    ticket.category = TicketCategory(category)

    return json.dumps(
        {
            "success": True,
            "message": f"工单 {ticket_id} 已归类为 {category}",
            "ticket_id": ticket_id,
        }
    )


@beta_tool
def search_knowledge_base(category: str, query: str) -> str:
    """
    在知识库中搜索相关信息。

    参数：
        category: 要搜索的类别（billing、technical、account）
        query: 用于搜索的关键词

    返回：
        相关知识库文章（JSON）
    """
    category_lower = category.lower()

    if category_lower not in KNOWLEDGE_BASE:
        return json.dumps(
            {
                "error": f"未找到类别 '{category}'",
                "available_categories": list(KNOWLEDGE_BASE.keys()),
            }
        )

    category_kb = KNOWLEDGE_BASE[category_lower]

    # 简单的关键词搜索
    query_lower = query.lower()
    results = {}

    for key, value in category_kb.items():
        if isinstance(value, dict):
            # 搜索嵌套字典
            for sub_key, sub_value in value.items():
                if query_lower in sub_key.lower() or query_lower in str(sub_value).lower():
                    if key not in results:
                        results[key] = {}
                    results[key][sub_key] = sub_value
        else:
            # 搜索扁平的键值对
            if query_lower in key.lower() or query_lower in value.lower():
                results[key] = value

    return json.dumps(
        {
            "category": category,
            "query": query,
            "results": results if results else category_kb,
            "all_available": category_kb,
        },
        indent=2,
    )


@beta_tool
def set_priority(ticket_id: str, priority: Literal["low", "medium", "high", "urgent"]) -> str:
    """
    设置工单的优先级。

    参数：
        ticket_id: 工单 ID
        priority: 优先级

    返回：
        确认信息
    """
    ticket = _get_ticket(ticket_id)
    if not ticket:
        return json.dumps({"error": f"未找到工单 {ticket_id}"})

    old_priority = ticket.priority.value if ticket.priority else "unset"
    ticket.priority = TicketPriority(priority)

    return json.dumps(
        {
            "success": True,
            "message": f"工单 {ticket_id} 的优先级已从 {old_priority} 更新为 {priority}",
            "ticket_id": ticket_id,
            "old_priority": old_priority,
            "new_priority": priority,
        }
    )


@beta_tool
def route_to_team(ticket_id: str, team: str) -> str:
    """
    将工单转交给相应的支持团队。

    参数：
        ticket_id: 工单 ID
        team: 团队名称（billing-team、tech-support、account-services、product-success、logistics-team）

    返回：
        确认信息
    """
    ticket = _get_ticket(ticket_id)
    if not ticket:
        return json.dumps({"error": f"未找到工单 {ticket_id}"})

    valid_teams = list(TEAM_ROUTING.values())
    if team not in valid_teams:
        return json.dumps(
            {
                "error": f"无效的团队 '{team}'",
                "valid_teams": valid_teams,
            }
        )

    old_team = ticket.assigned_team
    ticket.assigned_team = team
    ticket.status = TicketStatus.OPEN

    return json.dumps(
        {
            "success": True,
            "message": f"工单 {ticket_id} 已转交给 {team}",
            "ticket_id": ticket_id,
            "old_team": old_team,
            "new_team": team,
        }
    )


@beta_tool
def draft_response(ticket_id: str, response: str) -> str:
    """
    起草给客户的回复。

    参数：
        ticket_id: 工单 ID
        response: 回复草稿文本

    返回：
        草稿已保存的确认信息
    """
    ticket = _get_ticket(ticket_id)
    if not ticket:
        return json.dumps({"error": f"未找到工单 {ticket_id}"})

    # 使用特殊前缀将草稿存入备注
    draft_note = f"[DRAFT RESPONSE] {response}"
    ticket.notes.append(draft_note)

    return json.dumps(
        {
            "success": True,
            "message": f"工单 {ticket_id} 的回复草稿已保存",
            "ticket_id": ticket_id,
            "draft_length": len(response),
        }
    )


@beta_tool
def add_note(ticket_id: str, note: str) -> str:
    """
    为工单添加内部备注。

    参数：
        ticket_id: 工单 ID
        note: 供团队参考的内部备注

    返回：
        确认信息
    """
    ticket = _get_ticket(ticket_id)
    if not ticket:
        return json.dumps({"error": f"未找到工单 {ticket_id}"})

    ticket.notes.append(note)

    return json.dumps(
        {
            "success": True,
            "message": f"工单 {ticket_id} 已添加备注",
            "ticket_id": ticket_id,
            "total_notes": len(ticket.notes),
        }
    )


@beta_tool
def mark_complete(ticket_id: str) -> str:
    """
    将工单标记为已处理，等待团队复核。

    参数：
        ticket_id: 工单 ID

    返回：
        确认信息以及工单处理摘要
    """
    ticket = _get_ticket(ticket_id)
    if not ticket:
        return json.dumps({"error": f"未找到工单 {ticket_id}"})

    # 校验工单是否满足完成条件
    if not ticket.category:
        return json.dumps({"error": "未做类别归类的工单无法完成"})

    if not ticket.priority:
        return json.dumps({"error": "未设置优先级的工单无法完成"})

    if not ticket.assigned_team:
        return json.dumps({"error": "未转交团队的工单无法完成"})

    ticket.status = TicketStatus.RESOLVED

    summary = {
        "success": True,
        "message": f"工单 {ticket_id} 已标记为完成",
        "ticket_id": ticket_id,
        "summary": {
            "customer": ticket.customer_name,
            "subject": ticket.subject,
            "category": ticket.category.value,
            "priority": ticket.priority.value,
            "assigned_team": ticket.assigned_team,
            "total_notes": len(ticket.notes),
            "status": ticket.status.value,
        },
    }

    return json.dumps(summary, indent=2)


# 供演示与测试使用的辅助函数
def get_all_tools():
    """返回所有可用于在 Anthropic API 注册的工具函数"""
    return [
        get_next_ticket,
        classify_ticket,
        search_knowledge_base,
        set_priority,
        route_to_team,
        draft_response,
        add_note,
        mark_complete,
    ]
