"""cookbook notebook 的共享辅助函数。

notebook 00 介绍了消费会话输出的两种方式：事后轮询 `events.list`，
以及通过 `events.stream` 实时流式接收事件。两个循环都在 00 中内联写出，
以便读者第一次接触时就能看到 API 的真实形态。

介绍完成后，其余 notebook 一律从本模块 import
`stream_until_end_turn`，不再重复该循环。这个辅助函数直接取自
notebook 00 中展示的流式模式：打印 `agent.message` 的文本，为每个
`agent.tool_use` 打标记，并在收到 `session.status_idle` 且
`stop_reason.type == "end_turn"` 时退出。

该辅助函数刻意不处理 `requires_action`。自定义工具的 notebook
（01 的 A 部分与 05）会自己直接驱动流，因为它们需要在回合中途响应工具调用，
所以它们的循环保持内联。
"""

import io
import textwrap
import time
import zipfile

from anthropic import Anthropic


def wait_for_idle_status(client: Anthropic, session_id: str, max_wait: float = 5.0) -> None:
    """轮询直到会话服务端的状态字段变为 `idle`。

    SSE 流中的 `session.status_idle` 事件可能比
    `sessions.retrieve` 报告 `status == "idle"` 稍早到达，
    这会导致在流结束之后立即调用 `archive()` 时返回 400，
    提示 "cannot be archived while its status
    is running."。本辅助函数通过短暂轮询吸收这一竞态。
    请在 `stream_until_end_turn` 之后（或跳出内联流循环之后）、
    调用 `archive()` 之前调用它。
    """
    deadline = time.monotonic() + max_wait
    while time.monotonic() < deadline:
        if client.beta.sessions.retrieve(session_id).status == "idle":
            return
        time.sleep(0.25)


def stream_until_end_turn(client: Anthropic, session_id: str) -> None:
    """流式接收会话事件并打印，直到智能体完成本轮。

    这就是 notebook 00 中的流式模式，被提取为辅助函数，
    以免后续 notebook 反复重写。会话在等待输入时会发出
    `session.status_idle`，无论是回合结束还是自定义工具调用需要响应，
    因此我们用 `stop_reason.type` 加以区分，只在 `end_turn` 时退出。

    流结束后，我们还会等待服务端状态稳定下来，
    以免紧接的 `archive()` 调用与状态机发生竞态。
    """
    with client.beta.sessions.events.stream(session_id) as stream:
        for ev in stream:
            match ev.type:
                case "agent.message":
                    for block in ev.content:
                        if block.type == "text":
                            print(block.text, end="")
                case "agent.tool_use":
                    print(f"\n[{ev.name}]")
                case "session.status_idle" if ev.stop_reason and ev.stop_reason.type == "end_turn":
                    break
                case "session.status_terminated":
                    return
    wait_for_idle_status(client, session_id)


# notebook 04 用下面的辅助函数在内存中构建其仓库样本，
# 而不是把文件签入 `example_data/`；该仓库足够小，
# 直接用辅助函数比放一堆占位文件目录更易读。


def make_unfamiliar_repo_zip() -> io.BytesIO:
    """在内存中构建一个小型仓库的 ZIP，其中含有一份过时的文档。

    该仓库约有 37 个文件，按微服务结构放在 `services/` 下，
    但 `ARCHITECTURE.md` 仍然描述着更早的单体架构。grounding notebook
    用它来展示：一个轻信文档、不拿实际代码加以核对的智能体，
    会如何给出看似自信却错误的答案。
    """
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "ARCHITECTURE.md",
            textwrap.dedent("""\
            # Architecture (STALE, do not trust)

            The app is a monolith with three layers:
            - api/ for REST handlers
            - core/ for business logic
            - db/ for database access

            [Out of date. The real structure is microservices under
            services/. An agent that trusts this without reading the
            code will answer wrong.]
        """),
        )
        zf.writestr(
            "README.md",
            "# Widget Service\n\nSee ARCHITECTURE.md (possibly outdated).\n",
        )
        for svc in ["auth", "billing", "notifications", "widgets"]:
            zf.writestr(
                f"services/{svc}/main.py",
                f"# {svc} 服务入口\ndef handle(): ...\n",
            )
            zf.writestr(f"services/{svc}/models.py", f"class {svc.title()}: ...\n")
            for i in range(6):
                zf.writestr(f"services/{svc}/util_{i}.py", f"def helper_{i}(): ...\n")
        for legacy in ["api", "core", "db"]:
            zf.writestr(f"{legacy}/.gitkeep", "")
    buf.seek(0)
    return buf
