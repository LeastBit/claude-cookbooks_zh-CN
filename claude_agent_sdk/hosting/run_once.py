"""临时模式：在 ``$PROMPT`` 上运行一次研究智能体，然后退出。

当容器在没有 ``serve`` 参数的情况下运行时，``entrypoint.sh`` 调用的就是它。
这是最小的部署形态——没有服务器、没有会话，只有一次提示词输入和一次结果输出。
"""

from __future__ import annotations

import asyncio
import os
import sys

from research_agent.agent import send_query

# 与 server.py 相同的默认值：使用 Sonnet 可以让测试运行更省钱。可用
# MODEL=claude-opus-5-5 覆盖，以匹配 notebook 00 的 DEFAULT_MODEL。
DEFAULT_MODEL = "claude-sonnet-5-5"

# 与 server.py 不同，这条路径保留 notebook 00 的默认工具（包括 Read）：
# $PROMPT 由调用方控制，且容器中不存放其他会话的状态，
# 因此恶意的网页结果没有任何敏感内容可以让 Read 去读取。


async def _main() -> int:
    prompt = os.environ.get("PROMPT")
    if not prompt:
        print("错误：必须提供 PROMPT 环境变量", file=sys.stderr)
        return 2
    result = await send_query(
        prompt,
        model=os.environ.get("MODEL", DEFAULT_MODEL),
        display_result=False,
    )
    if result:
        print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))
