# Linear × Claude Managed Agents 已迁移

该示例现在位于 Claude Quickstarts 仓库：

**[claude-quickstarts/managed-agents/linear](https://github.com/anthropics/claude-quickstarts/tree/main/managed-agents/linear)**

它是可直接运行的应用而非 notebook，而可直接运行的应用应归入 [claude-quickstarts](https://github.com/anthropics/claude-quickstarts)。本仓库保留 notebook 演示。

## 如果您搭建过旧版本

桥接服务的行为保持不变。迁移过程中有四处变化：

- 智能体与环境在 `agents/linear-assistant/*.yaml` 中定义，并使用 `./agents/setup.sh` 与 [`ant` CLI](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart) 创建。`bun run setup` 已移除。
- Anthropic webhook 路由是 `/managed-agents/webhook`，不再是 `/cma-webhook`。请在 Claude Console → Manage → Webhooks 中更新端点 URL。
- 配置从 `.env` 读取，而非 `.env.local`。
- 第一个安装该智能体的 Linear 工作区将拥有该桥接服务。来自其他任何工作区的安装都会被拒绝，除非您把它们列入 `LINEAR_ALLOWED_ORG_IDS`。旧版本允许任何能访问该服务器的工作区安装它。

曾在此处的最后一版代码位于 [`a97b9a2`](https://github.com/anthropics/claude-cookbooks/tree/a97b9a2dc300635f0c26b5e05d0b54bbe0279ee5/managed_agents/linear)。
