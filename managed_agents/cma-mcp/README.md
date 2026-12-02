# Managed Agents MCP 服务器已迁移

该示例现在位于 Claude Quickstarts 仓库：

**[claude-quickstarts/managed-agents/mcp-server-typescript](https://github.com/anthropics/claude-quickstarts/tree/main/managed-agents/mcp-server-typescript)**

它是可直接运行的应用而非 notebook，而可直接运行的应用应归入 [claude-quickstarts](https://github.com/anthropics/claude-quickstarts)。本仓库保留 notebook 演示。

## 如果您搭建过旧版本

九个工具与两种传输方式的行为保持不变。迁移过程中有五处变化：

- 目录名是 `mcp-server-typescript`，不再是 `cma-mcp`。如果您曾用绝对路径注册 stdio 服务器，请从新位置重新注册。
- bearer token 变量是 `MANAGED_AGENTS_MCP_TOKEN`，不再是 `CMA_MCP_TOKEN`。它至少要有 32 个字符，否则 HTTP 服务器会拒绝启动。
- HTTP 服务器默认绑定 `127.0.0.1`。旧版本监听所有网卡。若要从其他地址提供服务，请设置 `HOST`，并把对外主机名列入 `ALLOWED_HOSTS`。带有其他 `Host` 头的请求会被拒绝。
- `ALLOWED_AGENT_IDS` 是新增项。不设置时，token 可访问工作区内的所有智能体，与之前一致。设置为逗号分隔的列表，即可把该服务器限制在这些智能体上。
- 环境在 `environment.yaml` 中定义，并用 [`ant` CLI](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart) 创建。内联的 `--config` 命令已被移除。

曾在此处的最后一版代码位于 [`6b671ef`](https://github.com/anthropics/claude-cookbooks/tree/6b671ef60ada2a8d3b0c07cadb424172da5135f5/managed_agents/cma-mcp)。
