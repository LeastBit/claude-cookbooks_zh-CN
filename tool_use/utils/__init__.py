"""
Claude 工具使用 cookbook 的共享工具集。

该包包含用于编写 cookbook 演示的可复用组件：
- visualize：针对 Claude API 响应的 Rich 终端可视化
- team_expense_api：用于团队费用管理演示的示例模拟 API
"""

from .visualize import show_response, visualize

__all__ = ["visualize", "show_response"]
