# 公路旅行规划器已迁移

该示例现在位于 Claude Quickstarts 仓库：

**[claude-quickstarts/managed-agents/roadtrip-planner](https://github.com/anthropics/claude-quickstarts/tree/main/managed-agents/roadtrip-planner)**

它是可直接运行的应用而非 notebook，而可直接运行的应用应归入 [claude-quickstarts](https://github.com/anthropics/claude-quickstarts)。本仓库保留 notebook 演示，包括 [`CMA_coordinate_specialist_team.ipynb`](../CMA_coordinate_specialist_team.ipynb) 和 [`CMA_watch_subagents_live.ipynb`](../CMA_watch_subagents_live.ipynb)，它们以 notebook 形式覆盖了同样的 `multiagent` 与 `event_deltas` 特性。

## 如果您搭建过旧版本

该应用演示的仍是那四项特性。迁移过程中有三处变化：

- 两个智能体、环境与保险库（vault）都在 `agents/` 下的 YAML 中定义，并使用 `./agents/setup.sh` 与 [`ant` CLI](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart) 创建。`npm run setup` 与 `npm run teardown` 已移除。拆除操作为 `./agents/teardown.sh`。
- 配置从 `.env` 读取，而非 `.env.local`；资源 ID 命名为 `CLAUDE_*`（`CLAUDE_VAULT_ID`、`CLAUDE_AGENT_ID`），而非 `ROADTRIP_PLANNER_*`。
- 目录名是 `roadtrip-planner`，中间带连字符。

曾在此处的最后一版代码位于 [`a97b9a2`](https://github.com/anthropics/claude-cookbooks/tree/a97b9a2dc300635f0c26b5e05d0b54bbe0279ee5/managed_agents/roadtrip_planner)。
