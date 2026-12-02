"""每晚运行 CMA_dreaming_with_a_dynamic_workflow.ipynb（“每晚做梦”）：导出智能体自上次运行以来的
会话，并将其蒸馏进智能体所读取的记忆存储。请在 cron 任务的环境中、按 notebook 中“Dream every night”
一节所示写在 crontab 行上，设置两项：

  COOKBOOK_AGENT_ID   已完成会话会被送入存储的那个智能体
  COOKBOOK_STORE_ID   就地更新的记忆存储（首次运行时在 "Memory store:" 之后打印）

凭据的获取方式与 notebook 一致（ANTHROPIC_API_KEY，或 notebook 旁边的 .env，否则用您的
ant auth login profile）；notebook 启动的会话永远不会看到这些凭据。本脚本会跳过 notebook 的
"%pip install" 单元格，因此夜间运行不会安装任何东西：请自行在运行本脚本的 Python 中安装所需包
（notebook 需要 anthropic 2.x 和 python-dotenv；本脚本需要 nbformat、nbclient 和 ipykernel；
手动运行一次 notebook 即可完成前两项）。
COOKBOOK_SINCE（ISO 时间戳）若设置，则作为某次运行窗口的起点，替代上次运行的起点
（首个夜晚为 24 小时前）；notebook 会读取这三项。
notebook 跑到末尾（或没有可蒸馏的对话记录）时退出状态为 0；中途停止时为 1（更早的单元格将其
停下，例如某个会话无法导出；或清理单元格抛出异常，例如有对话记录未被分析、某次运行未完成、
整理器未完成、或智能体报告失败）。运行失败的夜晚会保留其窗口，因此下一晚将再次覆盖它。
"""

import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import nbformat
from nbclient import NotebookClient

HERE = Path(__file__).resolve().parent
CACHE = Path.home() / ".cache" / "memory_distill"
STATE = CACHE / "nightly.json"  # 保存下一次运行窗口的起点
INSTALL_CELL = ("%pip install", "%%capture\n%pip install")  # notebook 安装单元格的开头写法


def main():
    agent_id, store_id = os.environ.get("COOKBOOK_AGENT_ID"), os.environ.get("COOKBOOK_STORE_ID")
    # 若为空，notebook 会转而蒸馏它的示例，或者每晚都新建一个存储。
    if not agent_id or not store_id:
        sys.exit(
            "请在 crontab 行上设置 COOKBOOK_AGENT_ID 和 COOKBOOK_STORE_ID（见 dreaming_nightly.py 顶部）。"
        )
    started = datetime.now(UTC)
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    # 自上次运行开始以来创建的会话；首个夜晚则取最近 24 小时。
    given = os.environ.get("COOKBOOK_SINCE")  # 您自己设定的窗口起点（若有）
    since = given or state.get("last_run") or (started - timedelta(days=1)).isoformat()
    out = CACHE / "nightly" / f"{started:%Y-%m-%dT%H%M%S}Z.ipynb"  # 当晚的运行日志
    out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    nb = nbformat.read(HERE / "CMA_dreaming_with_a_dynamic_workflow.ipynb", as_version=4)
    # 不做无人值守的包安装：notebook 中唯一的安装单元格被剔除（相关包必须已安装好）；
    # 若这样的单元格不是恰好一个，说明 notebook 的结构已经变了。
    install = [
        c for c in nb.cells if c.cell_type == "code" and c.source.lstrip().startswith(INSTALL_CELL)
    ]
    if len(install) != 1:
        sys.exit(
            f"预期 notebook 中有一个 %pip install 单元格，实际找到 {len(install)} 个；不予运行。"
        )
    nb.cells = [c for c in nb.cells if c is not install[0]]
    nothing = False  # 当晚没有可蒸馏的对话记录时置为 True
    os.environ["COOKBOOK_SINCE"] = since  # notebook 的内核会读取它，连同两个 id
    try:
        NotebookClient(nb, timeout=6 * 3600, resources={"metadata": {"path": str(HERE)}}).execute()
        done = True
    except Exception as exc:
        # 某个单元格抛出异常或超时，或内核挂掉；NothingToDistill 表示没有可蒸馏的对话记录。
        name = getattr(exc, "ename", type(exc).__name__)
        done = nothing = name == "NothingToDistill"
        if not nothing:
            print(f"notebook 已停止：{name}：{getattr(exc, 'evalue', exc)}")
    finally:
        if given is None:
            del os.environ["COOKBOOK_SINCE"]  # 让环境恢复原样
        else:
            os.environ["COOKBOOK_SINCE"] = given
        nbformat.write(nb, out)
        out.chmod(0o600)  # 其中含有记忆文本与对话记录摘录
    state["last_run"] = started.isoformat() if done else since  # 未完成的夜晚保留其窗口
    STATE.write_text(json.dumps(state, indent=1))
    STATE.chmod(0o600)
    if nothing:
        print(f"无需蒸馏：自 {since} 以来没有已完成的会话可供导出。日志：{out}")
    elif done:
        print(f"notebook 已运行至末尾。日志：{out}")
    else:
        print(f"已停止；下次运行将再次处理相同的会话。日志：{out}")
    sys.exit(0 if done else 1)


if __name__ == "__main__":
    main()
