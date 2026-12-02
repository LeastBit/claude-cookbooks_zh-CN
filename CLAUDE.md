# Claude Cookbooks

一组用于构建 Claude API 应用的 Jupyter notebook 与 Python 示例。

## 快速开始

```bash
# 安装依赖
uv sync --all-extras

# 安装 pre-commit 钩子
uv run pre-commit install

# 配置 API 密钥
cp .env.example .env
# 编辑 .env 并填入您的 ANTHROPIC_API_KEY
```

## 开发命令

```bash
make format        # 使用 ruff 格式化代码
make lint          # 运行静态检查
make check         # 运行格式检查 + 静态检查
make fix           # 自动修复问题并格式化
make test          # 运行 pytest
```

或直接使用 uv：

```bash
uv run ruff format .           # 格式化
uv run ruff check .            # 静态检查
uv run ruff check --fix .      # 自动修复
uv run pre-commit run --all-files
```

## 代码风格

- **行宽：** 100 个字符
- **引号：** 双引号
- **格式化工具：** Ruff

notebook 对文件中部的导入（E402）、重复定义（F811）与变量命名（N803、N806）采用更宽松的规则。

## Git 工作流

**分支命名：** `<用户名>/<功能描述>`

**提交信息格式（约定式提交）：**
```
feat(scope): add new feature
fix(scope): fix bug
docs(scope): update documentation
style: lint/format
```

## 关键规则

1. **API 密钥：** 绝不要提交 `.env` 文件。使用 `dotenv.load_dotenv()`，然后通过 `os.environ` 或 `os.getenv()` 读取密钥。

2. **依赖管理：** 使用 `uv add <package>` 或 `uv add --dev <package>`。不要直接编辑 pyproject.toml。

3. **模型：** 使用当前的 Claude 模型。最新版本请查阅 platform.claude.com/docs。
   - Opus：`claude-opus-5-5`
   - Sonnet：`claude-sonnet-5-5`
   - Fable：`claude-fable-5-1`
   - Haiku：`claude-haiku-5-5`
   - **绝不要使用带日期的模型 ID**（例如 `claude-sonnet-4-5-20250929`），始终使用不带日期的别名。
   - **Bedrock 模型 ID** 的格式不同，请使用文档中的基础 Bedrock 模型 ID：
     - Opus 5.5：`anthropic.claude-opus-5-5`
     - Sonnet 5.5：`anthropic.claude-sonnet-5-5`
     - Fable 5.1：`anthropic.claude-fable-5-1`
     - Haiku 5.5：`anthropic.claude-haiku-5-5`
     - 全局端点需加 `global.` 前缀（推荐）：`global.anthropic.claude-opus-5-5`
     - 注意：以上是 Bedrock Messages API 端点的 ID。仅通过 InvokeModel 调用的集成（例如 `boto3` 的 `invoke_model`，或微调任务）需改用带日期的形式，例如 `anthropic.claude-haiku-4-5-20251001-v1:0`。

4. **notebook：**
   - 保留 notebook 中的输出（用于演示，系有意为之）
   - 一个 notebook 只讲一个概念
   - 测试 notebook 能自上而下运行且不报错

5. **质量检查：** 提交前运行 `make check`。pre-commit 钩子会校验格式与 notebook 结构。

## 斜杠命令

以下命令在 Claude Code 与 CI 中可用：

- `/notebook-review` —— 审查 notebook 质量
- `/model-check` —— 校验 Claude 模型引用
- `/link-review` —— 检查改动文件中的链接

## 项目结构

```
capabilities/      # Claude 核心能力（RAG、分类等）
evals/             # 模型评估模式与基准测试
skills/            # 基于技能的高级 notebook
tool_use/          # 工具使用与集成模式
multimodal/        # 视觉与图像处理
misc/              # 批处理、缓存、工具函数
third_party/       # Pinecone、Voyage、LlamaIndex 集成
extended_thinking/ # 扩展推理模式
scripts/           # 校验脚本
.claude/           # Claude Code 命令与技能
```

## 新增 cookbook

1. 在合适的目录中创建 notebook
2. 在 `registry.yaml` 中添加条目，包含 title、description、path、authors、categories
3. 若是新贡献者，在 `authors.yaml` 中添加作者信息
4. 运行质量检查并提交 PR
