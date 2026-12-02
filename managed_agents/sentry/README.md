# Sentry × Claude Managed Agents 已迁移

该示例现在位于 Claude Quickstarts 仓库：

**[claude-quickstarts/managed-agents/sentry](https://github.com/anthropics/claude-quickstarts/tree/main/managed-agents/sentry)**

它是可直接运行的应用而非 notebook，而可直接运行的应用应归入 [claude-quickstarts](https://github.com/anthropics/claude-quickstarts)。本仓库保留 notebook 演示，包括 [`sre_incident_responder.ipynb`](../sre_incident_responder.ipynb)。

## 如果您搭建过旧版本

定时分诊的运行方式保持不变。迁移过程中有两处变化：

- 保险库（vault）、环境与智能体在 `agents/sentry-triage/*.yaml` 中定义，并使用 `./agents/setup.sh` 与 [`ant` CLI](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart) 创建。`setup_agent.py`、`update_agent.py` 和 `agent_config.py` 已移除。如需修改智能体，请编辑 YAML 并重新运行 `./agents/setup.sh`，它还会把部署重新固定到新版本。
- `COOKBOOK_MODEL` 覆盖项已移除。请在 `agents/sentry-triage/agent.yaml` 中设置 `model`。

曾在此处的最后一版代码位于 [`a97b9a2`](https://github.com/anthropics/claude-cookbooks/tree/a97b9a2dc300635f0c26b5e05d0b54bbe0279ee5/managed_agents/sentry)。
