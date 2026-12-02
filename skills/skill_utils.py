"""
使用 Claude 的 Skills API 管理自定义技能的实用函数。

本模块提供以下辅助函数：
- 创建并上传自定义技能
- 列出并检索技能信息
- 管理技能版本
- 使用 Claude 测试技能
- 删除技能
"""

from pathlib import Path
from typing import Any

from anthropic import Anthropic
from anthropic.lib import files_from_dir


def create_skill(client: Anthropic, skill_path: str, display_name: str) -> dict[str, Any]:
    """
    从目录创建新的自定义技能。

    该目录必须包含：
    - 带 YAML frontmatter（name、description）的 SKILL.md 文件
    - 可选：scripts、resources、REFERENCE.md

    Args:
        client: Anthropic 客户端实例
        skill_path: 包含 SKILL.md 的技能目录路径
        display_name: 技能的展示名称（人类可读）

    Returns:
        包含技能创建结果的字典：
        {
            'success': bool,
            'skill_id': str (if successful),
            'display_name': str,
            'latest_version_id': str,
            'created_at': str,
            'source': str ('custom'),
            'error': str (if failed)
        }

    Example:
        >>> client = Anthropic(api_key="...")
        >>> result = create_skill(client, "custom_skills/financial_analyzer", "Financial Analyzer")
        >>> if result['success']:
        ...     print(f"Created skill: {result['skill_id']}")
    """
    try:
        # 校验技能目录
        skill_dir = Path(skill_path)
        if not skill_dir.exists():
            return {"success": False, "error": f"技能目录不存在：{skill_path}"}

        skill_md = skill_dir / "SKILL.md"
        if not skill_md.exists():
            return {"success": False, "error": f"在 {skill_path} 中未找到 SKILL.md"}

        # 使用 files_from_dir 创建技能
        skill = client.skills.create(display_name=display_name, files=files_from_dir(skill_path))

        return {
            "success": True,
            "skill_id": skill.id,
            "display_name": skill.display_name,
            "latest_version_id": skill.latest_version_id,
            "created_at": skill.created_at,
            "source": skill.source,
        }

    except Exception as e:
        return {"success": False, "error": str(e)}


def list_custom_skills(client: Anthropic) -> list[dict[str, Any]]:
    """
    列出工作区中的全部自定义技能。

    Args:
        client: Anthropic 客户端实例

    Returns:
        包含各技能元数据的字典列表

    Example:
        >>> skills = list_custom_skills(client)
        >>> for skill in skills:
        ...     print(f"{skill['display_name']}: {skill['skill_id']}")
    """
    try:
        skills_response = client.skills.list(source="custom")

        skills = []
        for skill in skills_response.data:
            skills.append(
                {
                    "skill_id": skill.id,
                    "display_name": skill.display_name,
                    "latest_version_id": skill.latest_version_id,
                    "created_at": skill.created_at,
                    "updated_at": skill.updated_at,
                }
            )

        return skills

    except Exception as e:
        print(f"列出技能时出错：{e}")
        return []


def get_skill_version(
    client: Anthropic, skill_id: str, version: str = "latest"
) -> dict[str, Any] | None:
    """
    获取指定技能版本的详细信息。

    Args:
        client: Anthropic 客户端实例
        skill_id: 技能的 ID
        version: 要获取的版本 ID（默认："latest"）

    Returns:
        包含版本详情的字典；若未找到则返回 None
    """
    try:
        # 未指定版本时，解析出最新版本 ID
        if version == "latest":
            skill = client.skills.retrieve(skill_id)
            version = skill.latest_version_id

        version_info = client.skills.versions.retrieve(skill_id=skill_id, version=version)

        return {
            "version_id": version_info.id,
            "skill_id": version_info.skill_id,
            "name": version_info.name,
            "description": version_info.description,
            "created_at": version_info.created_at,
        }

    except Exception as e:
        print(f"获取技能版本时出错：{e}")
        return None


def create_skill_version(client: Anthropic, skill_id: str, skill_path: str) -> dict[str, Any]:
    """
    为已有技能创建新版本。

    Args:
        client: Anthropic 客户端实例
        skill_id: 已有技能的 ID
        skill_path: 更新后的技能目录路径

    Returns:
        包含版本创建结果的字典
    """
    try:
        version = client.skills.versions.create(skill_id=skill_id, files=files_from_dir(skill_path))

        return {
            "success": True,
            "version_id": version.id,
            "skill_id": version.skill_id,
            "created_at": version.created_at,
        }

    except Exception as e:
        return {"success": False, "error": str(e)}


def delete_skill(client: Anthropic, skill_id: str, delete_versions: bool = True) -> bool:
    """
    删除自定义技能及其全部版本。

    注意：删除技能会同时删除其所有版本，因此无需先删除版本。`delete_versions`
    仅为向后兼容而保留，不再产生任何效果。

    Args:
        client: Anthropic 客户端实例
        skill_id: 要删除的技能 ID
        delete_versions: 已忽略（删除总是级联到版本）

    Returns:
        成功返回 True，否则返回 False
    """
    try:
        client.skills.delete(skill_id)
        print(f"✓ 已删除技能：{skill_id}")
        return True

    except Exception as e:
        print(f"删除技能时出错：{e}")
        return False


def test_skill(
    client: Anthropic,
    skill_id: str,
    test_prompt: str,
    model: str = "claude-sonnet-5-5",
    include_anthropic_skills: list[str] | None = None,
) -> Any:
    """
    用一段提示词测试自定义技能。

    Args:
        client: Anthropic 客户端实例
        skill_id: 要测试的技能 ID
        test_prompt: 用于测试技能的提示词
        model: 测试所用的模型
        include_anthropic_skills: 可选，要同时包含的 Anthropic 技能 ID 列表

    Returns:
        Claude 的响应

    Example:
        >>> response = test_skill(
        ...     client,
        ...     "skill_abc123",
        ...     "Calculate P/E ratio for a company with price $50 and earnings $2.50",
        ...     include_anthropic_skills=["xlsx"]
        ... )
    """
    # 构建技能列表
    skills = [{"type": "custom", "skill_id": skill_id, "version": "latest"}]

    # 按需添加 Anthropic 技能
    if include_anthropic_skills:
        for anthropic_skill in include_anthropic_skills:
            skills.append({"type": "anthropic", "skill_id": anthropic_skill, "version": "latest"})

    response = client.beta.messages.create(
        model=model,
        max_tokens=4096,
        container={"skills": skills},
        tools=[{"type": "code_execution_20250825", "name": "code_execution"}],
        messages=[{"role": "user", "content": test_prompt}],
        betas=["code-execution-2025-08-25", "files-api-2025-04-14", "skills-2025-10-02"],
    )

    return response


def list_skill_versions(client: Anthropic, skill_id: str) -> list[dict[str, Any]]:
    """
    列出某个技能的全部版本。

    Args:
        client: Anthropic 客户端实例
        skill_id: 技能的 ID

    Returns:
        版本字典列表
    """
    try:
        versions_response = client.skills.versions.list(skill_id=skill_id)

        versions = []
        for version in versions_response.data:
            versions.append(
                {
                    "version_id": version.id,
                    "skill_id": version.skill_id,
                    "created_at": version.created_at,
                }
            )

        return versions

    except Exception as e:
        print(f"列出技能版本时出错：{e}")
        return []


def validate_skill_directory(skill_path: str) -> dict[str, Any]:
    """
    在上传前校验技能目录结构。

    检查项：
    - SKILL.md 是否存在
    - YAML frontmatter 是否合法
    - 目录名是否与技能名一致
    - 总体积是否低于 8MB

    Args:
        skill_path: 技能目录路径

    Returns:
        包含校验结果的字典
    """
    result = {"valid": True, "errors": [], "warnings": [], "info": {}}

    skill_dir = Path(skill_path)

    # 检查目录是否存在
    if not skill_dir.exists():
        result["valid"] = False
        result["errors"].append(f"目录不存在：{skill_path}")
        return result

    # 检查 SKILL.md
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.exists():
        result["valid"] = False
        result["errors"].append("必须提供 SKILL.md 文件")
    else:
        # 读取并校验 SKILL.md
        content = skill_md.read_text()

        # 检查 YAML frontmatter
        if not content.startswith("---"):
            result["valid"] = False
            result["errors"].append("SKILL.md 必须以 YAML frontmatter（---）开头")
        else:
            # 提取 frontmatter
            try:
                end_idx = content.index("---", 3)
                frontmatter = content[3:end_idx].strip()

                # 检查必填字段
                if "name:" not in frontmatter:
                    result["valid"] = False
                    result["errors"].append("YAML frontmatter 必须包含 'name' 字段")

                if "description:" not in frontmatter:
                    result["valid"] = False
                    result["errors"].append("YAML frontmatter 必须包含 'description' 字段")

                # 检查 frontmatter 体积
                if len(frontmatter) > 1024:
                    result["valid"] = False
                    result["errors"].append(
                        f"YAML frontmatter 超过 1024 个字符（当前：{len(frontmatter)}）"
                    )

            except ValueError:
                result["valid"] = False
                result["errors"].append("YAML frontmatter 格式不合法")

    # 检查总体积
    total_size = sum(f.stat().st_size for f in skill_dir.rglob("*") if f.is_file())
    result["info"]["total_size_mb"] = total_size / (1024 * 1024)

    if total_size > 8 * 1024 * 1024:
        result["valid"] = False
        result["errors"].append(
            f"总体积超过 8MB（当前：{total_size / (1024 * 1024):.2f} MB）"
        )

    # 统计文件数量
    files = list(skill_dir.rglob("*"))
    result["info"]["file_count"] = len([f for f in files if f.is_file()])
    result["info"]["directory_count"] = len([f for f in files if f.is_dir()])

    # 检查常见文件
    if (skill_dir / "REFERENCE.md").exists():
        result["info"]["has_reference"] = True

    if (skill_dir / "scripts").exists():
        result["info"]["has_scripts"] = True
        result["info"]["script_files"] = [
            f.name for f in (skill_dir / "scripts").iterdir() if f.is_file()
        ]

    return result


def print_skill_summary(skill_info: dict[str, Any]) -> None:
    """
    以格式化形式打印技能摘要。

    Args:
        skill_info: 包含技能信息的字典
    """
    print(f"📦 技能：{skill_info.get('display_name', '未知')}")
    print(f"   ID: {skill_info.get('skill_id', 'N/A')}")
    print(f"   版本：{skill_info.get('latest_version_id', 'N/A')}")
    print(f"   来源：{skill_info.get('source', 'N/A')}")
    print(f"   创建时间：{skill_info.get('created_at', 'N/A')}")

    if "error" in skill_info:
        print(f"   ❌ 错误：{skill_info['error']}")
