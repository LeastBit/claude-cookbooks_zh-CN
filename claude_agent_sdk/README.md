# 使用 Claude Agent SDK 构建强大的智能体

使用 [Claude Agent SDK](https://github.com/anthropics/claude-agent-sdk-python) 构建智能体的系列示例，涵盖从 SDK 核心基础到多智能体编排与生产部署的完整路径。

## 快速开始

#### 1. 安装 uv、[node](https://nodejs.org/en/download/) 和 Claude Code CLI（如果您还没有安装）

```curl -LsSf https://astral.sh/uv/install.sh | sh```

```npm install -g @anthropic-ai/claude-code```

`npm` 这一步是可选的，除非某个 notebook 在自己的前置条件中单独列出了 CLI 安装：`claude-agent-sdk` 包已经捆绑了 CLI。

#### 2. 克隆并设置项目

```git clone https://github.com/anthropics/claude-cookbooks.git```

```cd claude-cookbooks/claude_agent_sdk```

```uv sync```

uv 环境为所有 notebook 提供统一的内核。首个单元格自行安装依赖的 notebook 则可以在任何其他内核上运行。

#### 3. 将 venv 注册为 Jupyter 内核，以便在 notebook 中使用

```uv run python -m ipykernel install --user --name="cc-sdk-tutorial" --display-name "Python (cc-sdk-tutorial)"```

#### 4. Claude API 密钥
1. 访问 [platform.claude.com](https://platform.claude.com/dashboard)
2. 注册或登录您的账户
3. 点击“Get API keys”
4. 复制密钥并粘贴到您的 `.env` 文件中，格式为 ```ANTHROPIC_API_KEY=```

#### 5. 示例 02 所需的 GitHub Token
如果您计划学习示例 02（可观测性智能体）：
1. 在[此处](https://github.com/settings/personal-access-tokens/new)获取 GitHub 个人访问令牌
2. 选择“细粒度（Fine-grained）”令牌，使用默认选项（公开仓库，无账户权限）
3. 将其添加到您的 `.env` 文件中，格式为 `GITHUB_TOKEN="<token>"`
4. 确保您的机器上已运行 [Docker](https://www.docker.com/products/docker-desktop/)

#### 6. 可选：导入配套智能体模块
若要在 notebook 之外使用基础系列示例的配套代码，请在 `claude_agent_sdk/` 目录下运行 Python，这样配套包才能被解析为可导入的模块。

## 您将学到什么

通过基础系列，您将接触到：
- **SDK 核心基础**：Python SDK 中的 `query()` 以及 `ClaudeSDKClient` 和 `ClaudeAgentOptions` 接口
- **工具使用模式**：从基础 WebSearch 到复杂的 MCP 服务器集成
- **多智能体编排**：使用专门的子代理并加以协调
- **企业级功能**：借助 hook 实现合规跟踪与审计追踪
- **外部系统集成**：通过 Model Context Protocol（MCP）

注意：这些示例假定您对 Claude Code 有一定程度的熟悉。理想情况下，如果您一直使用 Claude Code 来增强编码任务，并希望将其原始的智能体能力用于软件工程之外的任务，这些示例将帮助您入门。

## 基础系列

基础系列带您从基础的智能体实现走到能够应对现实世界复杂性的复杂多智能体系统。每个示例都在前一个的基础上构建，引入新的概念与能力，同时保持实用、可用于生产的实现。

### [00：一行式研究智能体](00_The_one_liner_research_agent.ipynb)

从用几行代码构建的简单而强大的研究智能体开始您的旅程。本 notebook 介绍 SDK 的核心概念，并展示 Claude Agent SDK 如何实现自主的信息收集与综合。

**核心概念：**
- 使用 `query()` 和异步迭代的基本智能体循环
- 用于自主研究的 WebSearch 工具
- 使用 Read 工具的多模态能力
- 使用 `ClaudeSDKClient` 管理对话上下文
- 用于智能体专门化的系统提示词

**配套代码：** [`research_agent/`](research_agent/)

### [01：首席助理智能体](01_The_chief_of_staff_agent.ipynb)

为初创公司的 CEO 构建一个全面的 AI 首席助理，展示面向生产环境的高级 SDK 功能。本 notebook 演示如何创建具备治理、合规和专门知识的复杂智能体架构。

**探索的关键功能：**
- **记忆与上下文：** 使用 CLAUDE.md 文件实现持久化指令
- **输出样式：** 针对不同受众定制沟通方式
- **计划模式：** 复杂任务只做战略规划而不执行
- **自定义斜杠命令：** 常见操作的用户友好快捷方式
- **Hook：** 自动化合规跟踪与审计追踪
- **子代理编排：** 协调专门的智能体提供领域专业知识
- **Bash 工具集成：** 执行 Python 脚本以提供流程化知识和复杂计算

**配套代码：** [`chief_of_staff_agent/`](chief_of_staff_agent/)

### [02：可观测性智能体](02_The_observability_agent.ipynb)

通过 Model Context Protocol 将智能体连接到外部系统，突破本地能力的边界。把您的智能体从被动观察者转变为 DevOps 工作流中的主动参与者。

**高级能力：**
- **Git MCP 服务器：** 13+ 个用于仓库分析和版本控制的工具
- **GitHub MCP 服务器：** 100+ 个用于完整 GitHub 平台集成的工具
- **实时监控：** CI/CD 流水线分析与故障检测
- **智能事件响应：** 自动化的根本原因分析
- **生产工作流自动化：** 从监控到可执行的洞察

**配套代码：** [`observability_agent/`](observability_agent/)

### [03：站点可靠性智能体](03_The_site_reliability_agent.ipynb)

从只读观察走向读写修复。构建一个 SRE 事件响应智能体，它能够调查生产事件、诊断根本原因、实施修复并记录结果 —— 全程自主完成。

**关键能力：**
- **MCP 工具服务器：** 通过 JSON-RPC 子进程提供 12+ 个用于指标、基础设施、诊断和文档的工具
- **Prometheus 集成：** 用 PromQL 查询错误率、延迟和数据库连接情况
- **读写修复：** 编辑配置文件、重启 Docker 服务并验证修复效果
- **安全 Hook：** 用 PreToolUse hook 校验写操作（连接池大小范围、配置合理性检查）
- **端到端事件生命周期：** 从检测到修复再到事后复盘的文档记录
- **生产扩展：** 通过条件式 MCP 工具注册，可选集成 PagerDuty 和 Confluence

**配套代码：** [`site_reliability_agent/`](site_reliability_agent/)

### [04：从 OpenAI Agents SDK 迁移](04_migrating_from_openai_agents_sdk.ipynb)

把一个现有的 OpenAI Agents SDK 应用迁移到 Claude Agent SDK，在同一个费用审批智能体示例中逐一映射每个原语，同时让两个 SDK 都实际运行。

**核心概念：**
- **原语映射：** 把 `@function_tool`、护栏和 `Runner.run` 映射到 Claude 的等价物
- **单智能体迁移：** 自定义工具、输入/输出护栏、多轮会话以及可持久恢复
- **客户端 vs. `query()`：** 何时使用有状态的 `ClaudeSDKClient`、何时使用无状态的 `query()`
- **可观测性：** 把 SDK 的 OpenTelemetry 导出接入现有体系

### [05：构建会话浏览器](05_Building_a_session_browser.ipynb)

构建用户期望在智能体产品中看到的对话历史侧边栏：直接读取 SDK 写入磁盘的会话记录，而不必自己编写解析器。

**核心概念：**
- **列出会话：** 分页的会话列表，附带分支、标题和最后修改时间等元数据
- **读取记录：** 不启动智能体即可回放已存储会话的消息
- **整理历史：** 重命名、打标签和筛选会话
- **分叉：** 在任意位置分叉会话，并把分叉作为实时的 `query()` 调用继续运行

**配套代码：** [`session_browser_demo/`](session_browser_demo/)

### [06：漏洞检测智能体](06_The_vulnerability_detection_agent.ipynb)

构建一个漏洞发现智能体：对 C 语言目标做威胁建模，用内置文件工具搜寻内存安全缺陷，并把发现分诊成评审者可以直接采取行动的报告。

**核心概念：**
- **威胁建模：** 一个“先引导、再访谈”的 `ClaudeSDKClient` 会话，产出 `THREAT_MODEL.md`
- **智能体化查找循环：** 使用内置的 `Read`/`Grep`/`Glob` 工具，而不是自己手写文件访问逻辑
- **串联阶段：** 分别用 find、triage、report 三个 `query()` 调用输出符合 schema 的 JSON

**配套代码：** [`vulnerability_detection_agent/`](vulnerability_detection_agent/)

### [07：托管您的智能体](07_Hosting_the_agent.ipynb)

把示例 00 中的研究智能体依次部署到三个运维成熟度层级，每一层都使用相同的容器镜像和 HTTP 接口。

**核心概念：**
- **Docker：** 面向开发闭环和内部工具的本地与单 VM 托管
- **Modal：** 托管式无服务器，提供 URL 并支持缩容到零
- **Kubernetes：** 在您自己的集群中进行多租户部署
- **可移植接口：** 三个层级中智能体代码、镜像和 HTTP 接口完全一致

**配套代码：** [`hosting/`](hosting/)

### [08：用动态工作流大规模编排子代理](08_Dynamic_workflows.ipynb)

突破单个上下文窗口能够协调的规模。从 Agent SDK 触发动态工作流：Claude 为您的任务编写 JavaScript 编排脚本，运行时在后台把脚本执行到一支并行的子代理集群上。

**核心概念：**
- **子代理 vs. 工作流：** 计划由谁持有：模型的上下文还是确定性的脚本
- **从 SDK 触发工作流：** `Workflow` 工具、`allowed_tools` 以及运行进度的流式输出
- **扇出 + 对抗式验证：** 为每个主张并行分配一名验证者，每个结论都要先经受质疑者智能体的挑战才作数
- **读懂生成的脚本：** `agent()`、`parallel()`、`pipeline()`、阶段划分以及结构化输出的 schema

## 独立示例

独立、任务导向的示例。每个示例都有独立目录，其中包含 notebook 以及所需的配套文件。

### [构建定时仓库评审器](scheduled_repository_reviewer/scheduled_repository_reviewer.ipynb)

把反复出现的评审苦力活变成由您掌控的无人值守任务。构建一个只读的评审智能体，按计划评审仓库，在多次运行之间恢复会话，从而在完成一次完整的基线评审之后只进行简短的后续评审，并用 schema 校验字段回显上一次评审的 id 和发现项，以证明这种连续性。本 notebook 手工运行前两个周期，最后用配套脚本 [`scheduled_review.py`](scheduled_repository_reviewer/scheduled_review.py) 把评审器放到定时计划上运行。

**核心概念：**
- **只读智能体：** `tools` 决定存在哪些内置工具，`allowed_tools` 决定哪些工具无需提示即可运行；把两者都限制为 `Read`、`Glob` 和 `Grep`，智能体就没有任何写工具
- **无人值守权限模式：** 使用 `permission_mode="dontAsk"` 配合预先批准的工具，并用 `max_turns` 和 `max_budget_usd` 限制单次运行可消耗的轮次与花费
- **可恢复会话实现连续性：** 从 `ResultMessage` 中捕获 `session_id`，在多次调用之间持久化，并在下次运行时传入 `resume`
- **由 schema 校验的连续性：** 后续评审的 `output_format` schema 要求回复回显上一次评审的 id 和发现项 id，因此恢复链接是一个可以进行断言的字段
- **带类型的失败路径与可 grep 的输出：** `VERDICT:` 行来自结构化回复自身的字段，完成行只在确认成功后才打印，而一个收窄的 `ResultError` 捕获让超出上限的运行以非零状态退出并输出 `REVIEW-RUN-INCOMPLETE`

## 背景
### Claude Agent SDK 的演进

Claude Code 已成为 Anthropic 最成功的产品之一，但这不仅仅是因为它处于 SOTA 的编码能力。它真正的突破在于更根本的东西：**Claude 在智能体工作上表现格外出色**。

Claude Code 的特别之处不只在于代码理解，而在于它能够：
- 自主地把复杂任务拆解为可管理的步骤
- 高效使用工具，并就使用哪些工具、何时使用做出明智判断
- 在长时间运行的任务中保持上下文和记忆
- 优雅地从错误中恢复，并在需要时调整方法
- 判断何时应该请求澄清、何时可以在合理假设下继续推进

这些能力使 Claude Code 成为最接近 Claude 原始智能体能力“裸金属”承载层的东西：一个最小却完整且精妙的接口，让模型的能力以尽可能少的开销得以发挥。

### 超越编码：智能体构建者的工具包

它最初是 Anthropic 工程师为加速开发工作流而构建的内部工具，公开发布后却展现出意想不到的潜力。在 Claude Agent SDK 及其 GitHub 集成发布之后，开发者开始把它用于远超编码范围的任务：

- **研究智能体**：跨多个来源收集并综合信息
- **数据分析智能体**：探索数据集并生成洞察
- **工作流自动化智能体**：处理重复性的业务流程
- **监控与可观测性智能体**：观察系统并响应问题
- **内容生成智能体**：创作并打磨各类内容

模式很清楚：SDK 无意间成了一个有效的智能体构建框架。它原本为应对软件开发复杂性而设计的架构，被证明极其适合通用的智能体创建。

本示例系列演示如何借助 Claude Agent SDK 为任何领域或用例构建高效的智能体，从简单自动化到复杂的企业系统。

## 贡献

发现问题或有建议？请提交 issue 或 pull request！
