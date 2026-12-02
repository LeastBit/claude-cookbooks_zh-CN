# 自托管沙箱示例已迁移

这些示例现在位于 Claude Quickstarts 仓库：

**[claude-quickstarts/managed-agents/self-hosted-sandboxes](https://github.com/anthropics/claude-quickstarts/tree/main/managed-agents/self-hosted-sandboxes)**

它们是可直接运行的应用而非 notebook，而可直接运行的应用应归入 [claude-quickstarts](https://github.com/anthropics/claude-quickstarts)。本仓库保留 notebook 演示。

## 如果您搭建过旧版本

整体形态没有变：自托管环境就是一个工作队列，您自己的算力从其中领取会话。迁移过程中有六处变化：

- 两个目录被改名。`cf/` 现在是 `cloudflare-containers/`，`cf-worker/` 现在是 `cloudflare-worker/`。`daytona/`、`modal/` 和 `vercel/` 保持原名。quickstart 新增了 `docker-memory/` 和 `archil/`。
- 智能体与环境都是文件，用 [`ant apply`](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/apply) 创建。五个由 webhook 启动的厂商实现共用同一对文件，放在 `webhook-demo/` 中。您不再需要在 Console 中手工创建环境。环境密钥仍需在那里签发。
- `docs/usage-guide.md` 和 `docs/upgrade-guide.md` 已移除。每个厂商的 README 就是它自己的操作手册：搭建、部署、注册 webhook、测试。
- 在 Daytona、Modal 和 Vercel 上，沙箱不再持有环境密钥。每个沙箱会获得一个按会话划分的密钥，未携带该密钥的工作项会被拒绝。`cloudflare-containers/` 仍须把密钥传入容器，因此除非您设置 `ALLOW_ENVIRONMENT_KEY_IN_SANDBOX`，它会拒绝所有工作。其 README 说明了这种取舍何时可以接受。
- SDK 的最低版本从 0.97 提升到 0.124，`@anthropic-ai/sdk` 与 `anthropic` 皆然，正是在这一版本引入了按会话划分的密钥。
- 这里的 `docker/` 镜像曾为 MongoDB Atlas cookbook 内置 `pymongo`。该镜像留在了本仓库，并迁移到 [`mongodb_on_cma/self_hosted_sandbox/`](../mongodb_on_cma/self_hosted_sandbox/)，与该 notebook 其余支撑代码放在一起。quickstart 的 `docker/` 则是不含它的通用版本。

曾在此处的最后一版代码位于 [`a4b0d89`](https://github.com/anthropics/claude-cookbooks/tree/a4b0d89061bc65769fea7947c080b3b11d938515/managed_agents/self_hosted_sandboxes)。
