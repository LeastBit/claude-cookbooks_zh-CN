#!/usr/bin/env python3
"""
笔记本测试的 CLI 运行器。

用法：
    # 运行全部结构测试（快速，不调用 API）
    python scripts/test_notebooks.py

    # 针对指定笔记本运行测试
    python scripts/test_notebooks.py --notebook tool_use/calculator_tool.ipynb

    # 针对某个目录运行测试
    python scripts/test_notebooks.py --dir capabilities

    # 连笔记本执行一起运行（较慢，需要 API key）
    python scripts/test_notebooks.py --execute

    # 在隔离环境中通过 tox 运行
    python scripts/test_notebooks.py --tox

    # 列出全部可用笔记本
    python scripts/test_notebooks.py --list
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

# 将项目根目录加入路径
PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from rich.console import Console  # noqa: E402
from rich.table import Table  # noqa: E402

from tests.notebook_tests.utils import find_all_notebooks, validate_notebook_structure  # noqa: E402

console = Console()


def list_notebooks(directory: str | None = None) -> None:
    """列出项目中的全部笔记本。"""
    root = PROJECT_ROOT
    if directory:
        root = PROJECT_ROOT / directory

    notebooks = find_all_notebooks(root)

    table = Table(
        title=f"{root.relative_to(PROJECT_ROOT) if directory else '项目'} 中的笔记本"
    )
    table.add_column("路径", style="cyan")
    table.add_column("单元格数", justify="right")
    table.add_column("代码单元格数", justify="right")

    for nb_path in notebooks:
        try:
            result = validate_notebook_structure(nb_path)
            total_cells = len(result.cells)
            code_cells = len([c for c in result.cells if c.cell_type == "code"])
            rel_path = nb_path.relative_to(PROJECT_ROOT)
            table.add_row(str(rel_path), str(total_cells), str(code_cells))
        except Exception as e:
            rel_path = nb_path.relative_to(PROJECT_ROOT)
            table.add_row(str(rel_path), "错误", str(e))

    console.print(table)
    console.print(f"\n总计：{len(notebooks)} 个笔记本")


def run_quick_validation(notebook_path: Path) -> bool:
    """对单个笔记本执行快速校验。"""
    console.print(f"\n[bold]正在验证：[/bold] {notebook_path.relative_to(PROJECT_ROOT)}")

    result = validate_notebook_structure(notebook_path)

    if result.errors:
        console.print("[red]错误：[/red]")
        for error in result.errors:
            console.print(f"  [red]- {error}[/red]")

    if result.warnings:
        console.print("[yellow]警告：[/yellow]")
        for warning in result.warnings:
            console.print(f"  [yellow]- {warning}[/yellow]")

    if result.is_valid:
        console.print("[green]通过[/green]")
    else:
        console.print("[red]未通过[/red]")

    return result.is_valid


def run_pytest(args: list[str]) -> int:
    """使用给定参数运行 pytest。"""
    cmd = [sys.executable, "-m", "pytest", "tests/notebook_tests/test_notebooks.py"] + args
    console.print(f"[dim]正在运行：{' '.join(cmd)}[/dim]\n")
    return subprocess.call(cmd, cwd=PROJECT_ROOT)  # noqa: S603


def run_tox(env: str, extra_args: list[str]) -> int:
    """在指定环境中运行 tox。"""
    cmd = ["tox", "-e", env] + extra_args
    console.print(f"[dim]正在运行：{' '.join(cmd)}[/dim]\n")
    return subprocess.call(cmd, cwd=PROJECT_ROOT)  # noqa: S603


def main() -> int:
    parser = argparse.ArgumentParser(
        description="为 Anthropic Cookbook 运行笔记本测试",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )

    parser.add_argument(
        "--notebook",
        "-n",
        help="测试指定的笔记本（相对路径）",
    )
    parser.add_argument(
        "--dir",
        "-d",
        help="测试某个目录下的全部笔记本",
    )
    parser.add_argument(
        "--execute",
        "-x",
        action="store_true",
        help="真正执行笔记本（较慢，需要 API key）",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=300,
        help="笔记本执行的超时时间，单位为秒（默认：300）",
    )
    parser.add_argument(
        "--tox",
        "-t",
        action="store_true",
        help="在隔离的 tox 环境中运行测试",
    )
    parser.add_argument(
        "--tox-env",
        default="structure",
        help="使用的 tox 环境（默认：structure）",
    )
    parser.add_argument(
        "--list",
        "-l",
        action="store_true",
        help="列出全部笔记本",
    )
    parser.add_argument(
        "--quick",
        "-q",
        action="store_true",
        help="不经过 pytest，直接运行快速校验",
    )
    parser.add_argument(
        "--registry-only",
        action="store_true",
        help="只测试 registry.yaml 中列出的笔记本",
    )
    parser.add_argument(
        "--skip-third-party",
        action="store_true",
        help="跳过第三方集成相关的笔记本",
    )
    parser.add_argument(
        "extra_args",
        nargs="*",
        help="传给 pytest/tox 的附加参数",
    )

    args = parser.parse_args()

    # 处理 --list
    if args.list:
        list_notebooks(args.dir)
        return 0

    # 处理 --quick 的单笔记本校验
    if args.quick:
        if args.notebook:
            nb_path = PROJECT_ROOT / args.notebook
            return 0 if run_quick_validation(nb_path) else 1
        elif args.dir:
            notebooks = find_all_notebooks(PROJECT_ROOT / args.dir)
            failed = 0
            for nb_path in notebooks:
                if not run_quick_validation(nb_path):
                    failed += 1
            console.print(
                f"\n[bold]结果：[/bold] {len(notebooks) - failed}/{len(notebooks)} 通过"
            )
            return 1 if failed else 0
        else:
            console.print("[red]错误：--quick 需要配合 --notebook 或 --dir 使用[/red]")
            return 1

    # 组装 pytest 参数
    pytest_args = list(args.extra_args)

    if args.notebook:
        pytest_args.extend(["--notebook", args.notebook])

    if args.dir:
        pytest_args.extend(["--notebook-dir", args.dir])

    if args.execute:
        pytest_args.append("--execute-notebooks")
        pytest_args.extend(["--notebook-timeout", str(args.timeout)])

    if args.registry_only:
        pytest_args.append("--registry-only")

    if args.skip_third_party:
        pytest_args.append("--skip-third-party")

    # 通过 tox 或直接运行
    if args.tox:
        tox_env = args.tox_env
        if args.execute:
            tox_env = "execution"
        if args.notebook:
            tox_env = f"{tox_env}-single"

        # 将附加参数传给 tox
        tox_extra = []
        if pytest_args:
            tox_extra = ["--"] + pytest_args

        return run_tox(tox_env, tox_extra)
    else:
        return run_pytest(pytest_args)


if __name__ == "__main__":
    sys.exit(main())
