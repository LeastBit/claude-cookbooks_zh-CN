# Skills Cookbook - Claude Code 指南

## 项目概览

这是一套综合性的 Jupyter notebook cookbook，用于演示 Claude 的 Skills 功能在文档生成（Excel、PowerPoint、PDF）方面的应用。它面向希望将 Skills 集成到自己应用中的开发者。

## 快速开始命令

### 环境配置
```bash
# 创建并激活虚拟环境
python -m venv venv
source venv/bin/activate  # Windows 上：venv\Scripts\activate

# 安装依赖（为支持 Skills，必须使用本地 whl）
pip install -r requirements.txt

# 配置 API 密钥
cp .env.example .env
# 编辑 .env 并添加您的 ANTHROPIC_API_KEY
```

### 运行 Notebook
```bash
# 启动 Jupyter
jupyter notebook

# 或使用带有 Jupyter 扩展的 VSCode
# 请确保在 VSCode 中选择 venv 内核：Cmd+Shift+P → "Python: Select Interpreter"
```

### 测试与验证
```bash
# 验证环境和 SDK 版本
python -c "import anthropic; print(f'SDK Version: {anthropic.__version__}')"

# 检查 outputs 目录中生成的文件
ls -lh outputs/
```

## 架构概览

### 目录结构
```
skills/
├── notebooks/              # 3 个循序渐进的 Jupyter notebook
│   ├── 01_skills_introduction.ipynb
│   ├── 02_skills_financial_applications.ipynb  # 进行中
│   └── 03_skills_custom_development.ipynb      # 进行中
├── sample_data/           # 示例所用的财务数据集
├── custom_skills/         # 自定义技能开发区域
├── outputs/               # 生成的文件（xlsx、pptx、pdf）
├── file_utils.py          # Files API 辅助函数
└── docs/                  # 实施进度跟踪
```

### 关键技术细节

**Beta API 要求：**
- 所有 Skills 功能都使用 `client.beta.*` 命名空间
- 必需的 beta 请求头：`code-execution-2025-08-25`、`files-api-2025-04-14`、`skills-2025-10-02`
- 必须使用带 `container` 参数的 `client.beta.messages.create()`
- 必须启用代码执行工具（`code_execution_20250825`）
- 通过 `skill_id` 引用预置的 Agent 技能，或通过 Skills API 创建并上传您自己的技能

**Files API 集成：**
- 技能会生成文件并返回 `file_id` 属性
- 使用 `client.files.download()` 下载文件（在 SDK 2.x 中已正式可用；`client.beta.files` 仍然可用）
- 使用 `client.files.retrieve_metadata()` 获取文件信息
- `file_utils.py` 中的辅助函数负责提取和下载

**内置技能：**
- `xlsx` - 带公式和图表的 Excel 工作簿
- `pptx` - PowerPoint 演示文稿
- `pdf` - PDF 文档
- `docx` - Word 文档

## 开发中的坑

### 1. SDK 版本
**重要**：请确保使用 Anthropic SDK 2.0.0 或更高版本。在 2.x 中，Skills 和 Files API 均已正式可用（`client.skills`、`client.files`）；技能对象会暴露 `display_name` / `latest_version_id`，技能版本通过 `id` 指定。
```bash
pip install "anthropic>=2.0.0"
# 如果进行了升级，安装后请重启 Jupyter 内核！
```

### 2. Skills 消息的 Beta 命名空间
**问题**：`betas` 参数无法识别
**解决方案**：对于需要传入 `betas=[...]` 的请求，使用 `client.beta.messages.create()`；下载文件使用 `client.files.download()`
```python
# ❌ 错误
response = client.messages.create(container={...}, betas=[...])
content = client.files.content(file_id)

# ✅ 正确
response = client.beta.messages.create(container={...}, betas=[...])
content = client.files.download(file_id)
```

### 3. Beta 请求头的位置
**问题**：在 default_headers 中设置 Skills beta 会导致所有请求都要求 code_execution
**解决方案**：改为按请求传入 `betas` 参数
```python
# ❌ 错误（影响所有请求）
client = Anthropic(default_headers={"anthropic-beta": "skills-2025-10-02"})

# ✅ 正确（按请求设置）
response = client.beta.messages.create(
    betas=["code-execution-2025-08-25", "files-api-2025-04-14", "skills-2025-10-02"],
    ...
)
```

### 4. 文件 ID 提取
**问题**：响应结构与标准 Messages API 不同
**解决方案**：文件 ID 位于 `bash_code_execution_tool_result.content.content[0].file_id`
```python
# 使用 file_utils.extract_file_ids()——它会处理 beta 响应结构
from file_utils import extract_file_ids, download_all_files
file_ids = extract_file_ids(response)
```

### 5. Files API 响应对象
**问题**：`'BinaryAPIResponse' object has no attribute 'content'`、`'FileMetadata' object has no attribute 'size'`
**解决方案**：文件内容用 `.read()`，文件大小用 `.size_bytes`
```python
# ❌ 错误
file_content = client.files.download(file_id)
with open(path, 'wb') as f:
    f.write(file_content.content)  # 没有 .content 属性！

# ✅ 正确
file_content = client.files.download(file_id)
with open(path, 'wb') as f:
    f.write(file_content.read())  # 使用 .read()

# FileMetadata 字段：id、filename、size_bytes（不是 size）、mime_type、created_at、type、downloadable、expires_at
metadata = client.files.retrieve_metadata(file_id)
print(f"Size: {metadata.size_bytes} bytes")  # 使用 size_bytes，而不是 size
```

### 6. Jupyter 内核选择
**问题**：Python 解释器选错 = 依赖不对
**解决方案**：始终在 VSCode/Jupyter 中选择 venv 内核
- VSCode：Cmd+Shift+P → "Python: Select Interpreter" → 选择 venv
- Jupyter：Kernel → Change Kernel → 选择 venv

### 7. 需要重新加载模块
**问题**：对 `file_utils.py` 的修改不会反映到正在运行的 notebook 中
**解决方案**：重启内核或重新加载模块
```python
import importlib
importlib.reload(file_utils)
```

### 8. 文档生成耗时
**问题**：文件创建比常规 API 调用更慢，用户可能以为单元格卡住了
**实际观测耗时：**
- Excel：约 2 分钟
- PowerPoint：约 1-2 分钟（简单的 2-3 页演示文稿）
- PDF：约 1-2 分钟

**解决方案**：在文件创建单元格之前明确提示预期耗时
```markdown
**⏱️ 注意**：Excel 生成通常需要 1-2 分钟。
请耐心等待——运行期间单元格会显示 [*]！
```
**重要**：保持示例简单、聚焦。对于范围明确的示例，生成时间稳定在 1-2 分钟。

## 常见任务

### 新增 Notebook 章节
1. 遵循 `01_skills_introduction.ipynb` 中的既有结构
2. 包含带导入和 beta 请求头的安装单元格
3. 展示 API 调用、响应处理和文件下载
4. 添加错误处理示例
5. 更新 `docs/skills_cookbook_plan.md` 检查清单

### 创建示例数据
1. 在 `sample_data/` 中添加贴近真实的财务数据
2. 表格数据用 CSV，结构化数据用 JSON
3. 包含表头和正确的格式
4. 在 notebook 中用 pandas 引用
5. 保持文件大小合理（<100KB）

### 测试文件下载
1. 运行 notebook 单元格生成文件
2. 检查响应中的 file_id
3. 使用 `download_all_files()` 辅助函数
4. 在 `outputs/` 目录中核对文件
5. 用原生应用打开文件进行验证

**注意**：文件默认会被覆盖。如果文件已存在，下载摘要中会显示 `[overwritten]`。设置 `overwrite=False` 可避免覆盖。

### 调试 API 错误
1. 检查 SDK 版本：`anthropic.__version__` 应为 `2.0.0` 或更高
2. 确认 beta 请求头是按请求传递的
3. 确保包含了 code_execution 工具
4. 用 `print(response)` 检查响应结构
5. 在 `response.stop_reason` 中查找错误细节

## 测试检查清单

提交 notebook 修改之前：
- [ ] 重启内核并运行所有单元格
- [ ] 验证所有文件下载都正常工作
- [ ] 检查 outputs/ 中生成的文件
- [ ] 验证文件能在原生应用中正确打开
- [ ] 更新 skills_cookbook_plan.md 检查清单
- [ ] 在全新的虚拟环境中测试

## 资源

- **API 参考**：https://docs.claude.com/en/api/messages
- **Files API**：https://docs.claude.com/en/api/files-content
- **Skills 文档**：https://docs.claude.com/en/docs/agents-and-tools/agent-skills/overview

## 项目专属说明

- **聚焦领域**：金融与分析，配合实际的业务应用
- **目标读者**：中级开发者和业务分析师
- **Notebook 1**：已完成并测试通过（文件下载可用）
- **Notebook 2**：金融应用——下一个优先事项
- **Notebook 3**：自定义技能开发——在 Notebook 2 之后进行

## 环境变量

`.env` 中必需：
```bash
ANTHROPIC_API_KEY=your-api-key-here
```

可选（用于进阶示例）：
```bash
ANTHROPIC_BASE_URL=https://api.anthropic.com  # 如使用代理
```
