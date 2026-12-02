#!/usr/bin/env python3
"""校验 authors.yaml 的排序（不区分大小写的字母序），并可按需自动修复。"""

import argparse
import sys
from pathlib import Path
from typing import Any

import yaml

# 确保 Windows 下输出 UTF-8
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

AUTHORS_FILE = Path(__file__).parent.parent / "authors.yaml"

HEADER = """\
# yaml-language-server: $schema=./.github/authors_schema.json
# Authors mapping: GitHub username -> Author details
# This file maps author GitHub usernames (used in registry.yaml) to their full details
# for display on the website.

"""


def load_authors() -> dict[str, Any] | None:
    """读取 authors.yaml 并返回其中的数据。"""
    with open(AUTHORS_FILE, encoding="utf-8") as f:
        return yaml.safe_load(f)


def is_sorted(data: dict) -> bool:
    """检查键是否按字母序排列（不区分大小写）。"""
    keys = list(data.keys())
    return keys == sorted(keys, key=str.lower)


def sort_authors(data: dict, check_only: bool = False) -> bool:
    """对 authors.yaml 排序并写回。若文件已变更或将被变更则返回 True。"""
    sorted_data = dict(sorted(data.items(), key=lambda x: x[0].lower()))

    if check_only:
        return list(data.keys()) != list(sorted_data.keys())

    with open(AUTHORS_FILE, "w", encoding="utf-8") as f:
        f.write(HEADER)
        yaml.dump(sorted_data, f, default_flow_style=False, allow_unicode=True, sort_keys=False)

    return True


def show_diff(keys: list, sorted_keys: list) -> None:
    """显示当前顺序与期望顺序之间的差异。"""
    print("authors.yaml 未按字母序排序（不区分大小写）。")
    print("\n当前顺序：")
    for k in keys:
        print(f"  {k}")

    print("\n期望顺序：")
    for k in sorted_keys:
        print(f"  {k}")

    print("\n位置错误的条目：")
    for i, (current, expected) in enumerate(zip(keys, sorted_keys, strict=False)):
        if current != expected:
            print(f"  位置 {i}：实际为 '{current}'，期望为 '{expected}'")


def main():
    parser = argparse.ArgumentParser(description="校验或修复 authors.yaml 的排序")
    parser.add_argument(
        "--fix", action="store_true", help="直接排序文件，而不仅是校验"
    )
    args = parser.parse_args()

    data = load_authors()

    if not data:
        print("authors.yaml 为空")
        sys.exit(0)

    already_sorted = is_sorted(data)

    if args.fix:
        if already_sorted:
            print("1 个文件保持不变")
        else:
            sort_authors(data)
            print("1 个文件已重新格式化")
        sys.exit(0)

    # 校验模式
    if already_sorted:
        print("1 个文件保持不变")
        sys.exit(0)

    keys = list(data.keys())
    sorted_keys = sorted(keys, key=str.lower)
    show_diff(keys, sorted_keys)
    print("\n使用 --fix 运行即可自动排序")
    sys.exit(1)


if __name__ == "__main__":
    main()
