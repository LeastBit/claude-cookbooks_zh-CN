# Claude Managed Agents cookbook

Claude Managed Agents 是 Anthropic 提供的托管运行时，用于运行有状态、可使用工具的智能体。您只需定义一次智能体和沙箱环境，随后在多轮之间保持文件、工具状态和对话的会话中运行它们。这些教程从端到端展示了这一过程。

## Managed Agents 上的 MongoDB

想给智能体配一个真正的数据库——用于检索、图遍历，并作为它的系统记录？
**[`CMA_with_mongodb_atlas.ipynb`](CMA_with_mongodb_atlas.ipynb)**
是整合版 cookbook：连接 MongoDB 与 CMA 智能体的三种方式（以及每种路径上凭证存放的位置）、四种检索模式（向量 / 全文 / 混合 / 图）作为可直接取用的构建块，以及一个端到端的人在回路欺诈审查智能体，以 Atlas 作为系统记录与审计主干。

## 应用型 cookbook

- **[data_analyst_agent.ipynb](data_analyst_agent.ipynb)** 构建一个分析师智能体，用 pandas 和 plotly 把 CSV 变成叙事化的 HTML 报告。您将配置环境与智能体、挂载数据集、以流式方式运行，并取回生成的产物。
- **[slack_data_bot.ipynb](slack_data_bot.ipynb)** 把该智能体封装进一个 Slack 机器人。在消息中提及它并附带 CSV，就能在会话线程内收到报告；后续回复会延续同一个会话。
- **[sre_incident_responder.ipynb](sre_incident_responder.ipynb)** 把 Managed Agents 放到值班路径上：寻呼告警启动一个会话，智能体进行调查并提交 PR，然后在合并前暂停等待人工批准。您将接好告警 webhook、挂载一个技能与自定义工具，并在 Console 中查看完整运行过程。
- **[CMA_agent_security_review.ipynb](CMA_agent_security_review.ipynb)** 构建一个针对已结束智能体会话的审查系统。您将描述每个智能体的权限边界，把 Managed Agents、Messages API 或 Agent SDK 的日志转成转录稿，让 Claude 在动态工作流中审查每个会话，并得到一份带引证证据的排序报告。
- **[CMA_dreaming_with_a_dynamic_workflow.ipynb](CMA_dreaming_with_a_dynamic_workflow.ipynb)** 构建一个可以真正跑起来的小型 dreaming 流程。您将把智能体已结束的会话导出为转录稿，让动态工作流把它们提炼成 wiki 风格的记忆存储，供后续会话以只读方式挂载，并通过 cron 每晚运行。

## 引导式教程

这些端到端教程通过贴近真实的工作流讲授 Managed Agents 的 API 面。没有严格的阅读顺序，
但 `CMA_iterate_fix_failing_tests.ipynb` 是一个很好的入口，
它介绍了其他 notebook 都在其之上构建的每一种 API 形态。

| Notebook | 讲授内容 |
| --- | --- |
| [`CMA_iterate_fix_failing_tests.ipynb`](CMA_iterate_fix_failing_tests.ipynb) | 面向失败测试套件的“执行 → 观察 → 修复”循环。作为入口 notebook：以让一个有 bug 的包通过测试为线索，介绍智能体 / 环境 / 会话、文件挂载以及流式事件循环。 |
| [`CMA_orchestrate_issue_to_pr.ipynb`](CMA_orchestrate_issue_to_pr.ipynb) | 通过模拟的 `gh` CLI 走完 Issue → 修复 → PR → CI → 评审 → 合并。多轮引导、在链路中途从 CI 失败和评审意见中恢复。侧栏说明如何把文件挂载换成针对真实仓库的 `github_repository` 资源。 |
| [`CMA_explore_unfamiliar_codebase.ipynb`](CMA_explore_unfamiliar_codebase.ipynb) | 在陌生代码库中建立可靠的认知基础，并预埋了一个过时文档陷阱。侧栏说明如何用 `sessions.resources.add` 向运行中的会话添加资源。 |
| [`CMA_gate_human_in_the_loop.ipynb`](CMA_gate_human_in_the_loop.ipynb) | 通过自定义工具 `decide()` / `escalate()` 实现人在回路的费用审批。涵盖自定义工具往返模式、`requires_action` 空闲回弹，以及并行工具调用去重。 |
| [`CMA_with_mongodb_atlas.ipynb`](CMA_with_mongodb_atlas.ipynb) | **MongoDB Atlas** 端到端：三种连接路径（宿主侧自定义工具、自托管沙箱、自托管 MCP）、四种检索模式（向量 / 全文 / RRF 混合 / `$graphLookup`），以及一个在回路中的人工欺诈审查智能体，它在同一个集群中记录决策并维护只追加的审计轨迹。对高风险案例通过 `requires_action` 闸门暂停；展示了用于 CI 的自动放行闸门和生产环境的 webhook 交接。 |
| [`CMA_prompt_versioning_and_rollback.ipynb`](CMA_prompt_versioning_and_rollback.ipynb) | 服务端提示词版本管理：创建 v1，在带标签的测试集上评估，发布 v2，检测到回归，通过将会话固定到版本 1 来回滚。涵盖 `agents.update`、`sessions.create` 上的版本固定，以及当提示词不再是代码时评审闸门应移到何处。 |
| [`CMA_operate_in_production.ipynb`](CMA_operate_in_production.ipynb) | 生产环境配置：MCP 工具集、用于按最终用户区分凭证的 vault、通过 `session.status_idled` 与 `session.budget_reached` webhook 模式实现无需长连接的 HITL 与成本监控、用于数据驻留的 `inference_geo` 固定，以及资源生命周期的 CRUD 操作。 |
| [`CMA_remember_user_preferences.ipynb`](CMA_remember_user_preferences.ipynb) | 记忆存储：一个购物智能体在某个会话中学习客户偏好，并在下一个会话中回忆起来。涵盖 `memory_stores.create`、带按附件 `instructions` 的 `resources` 挂载、从您自己的应用中查看与预置记忆，以及把按客户可读写的存储与全品牌只读存储组合使用。 |
| [`CMA_coordinate_specialist_team.ipynb`](CMA_coordinate_specialist_team.ipynb) | 通过 `multiagent` 协调器配置构建异构团队：一个协调器运行三个专职成员（网页搜索研究员、文件阅读馆员、基于规则的定价员），各自使用收窄的工具集来组装一份销售提案。涵盖 `multiagent` 字段、`thread_created` / `thread_message_received` 事件类型、为什么按角色收窄工具范围很重要，以及协调器在撰写前会咨询的 `advisor` 成员条目。 |
| [`CMA_watch_subagents_live.ipynb`](CMA_watch_subagents_live.ipynb) | 一个可以实时观看的课程规划团队。涵盖按线程的 `event_deltas`（使子代理文本实时流式输出）、会话创建时的 `initial_events`、作为成本杠杆的按智能体模型 `effort`，以及无需版本的 `agents.update`。它建立在 coordinate-specialist-team 的形态之上。 |
| [`CMA_plan_big_execute_small.ipynb`](CMA_plan_big_execute_small.ipynb) | 编排器模式的经济学：前沿编排器把 token 密集的网页阅读委派给廉价的并行工作进程，并与严格程度匹配的单前沿模型对照组比较，使用按线程的 `usage.list_cost` 计量，以及作为扇出护栏的会话 `budget`。 |
| [`CMA_verify_with_outcome_grader.ipynb`](CMA_verify_with_outcome_grader.ipynb) | 用 Outcomes 构建“评分—修订”循环：撰写者起草一份带引证的研究简报，无状态评分器抓取每个 URL 并按评分标准核对每处引文，反馈驱动修订，直到简报通过。涵盖 `user.define_outcome`、`span.outcome_evaluation_*` 事件，以及如何编写评分器能据以行动的评分标准。 |
| [`CMA_consult_an_advisor.ipynb`](CMA_consult_an_advisor.ipynb) | 一个中端工作智能体，在对话中途通过 `advisor` 成员条目咨询更强的模型。涵盖 `multiagent.agents` 中的 `{"type": "advisor"}` 条目、主事件流上 `anthropic.advisor` 线程的生命周期、来自顾问线程 `usage` 的单次咨询成本，以及脱敏投递分支。 |
| [`CMA_cap_session_spend.ipynb`](CMA_cap_session_spend.ipynb) | 对单个会话施加强制性的花费上限。涵盖 `sessions.create` 上的 `budget` 字段、`session.usage` 快照事件与 `usage.list_cost`、`budget_reached` 暂停，以及通过 `sessions.update` 提高、降低和移除上限。 |
| [`CMA_use_skills_from_a_repo.ipynb`](CMA_use_skills_from_a_repo.ipynb) | 在会话开始时从已挂载仓库根目录的 `.claude/skills/` 中发现技能，智能体上无需 `skills` 字段。涵盖扫描器期望的目录布局、先读后遵循的协议，以及生命周期规则（技能数量上限、单次扫描、惰性嵌套发现）。 |
| [`CMA_pin_inference_geo.ipynb`](CMA_pin_inference_geo.ipynb) | 智能体定义上的数据驻留：`model.inference_geo` 固定、固定生效的位置、它与工作区 `allowed_inference_geos` 策略的相互作用，以及用 `agent_with_overrides` 对单个会话覆盖地理位置。 |
| [`CMA_agent_security_review.ipynb`](CMA_agent_security_review.ipynb) | 对已结束智能体会话做事后安全审查。描述每个智能体允许做什么，把 Managed Agents 会话、Messages API 日志或 Agent SDK 日志转成转录稿，用代码中的规则标出可疑之处，然后让 Claude 在动态工作流中审查每个会话，其自定义工具会调用您的代码检查，并依据一份带引证证据的排序报告采取行动。第 1 部分和第 2 部分可离线运行。 |

流式事件循环在
iterate notebook 中被逐行讲解，之后被抽到
`utilities.stream_until_end_turn` 中，这样其他 notebook 就可以
直接导入它，而不必重复 `match ev.type:` 块。闸门
notebook 和 MongoDB cookbook 是例外：它们保持循环内联，
因为自定义工具智能体除了 `end_turn` 之外还需要处理
`requires_action` 空闲回弹，
而该辅助函数并不覆盖这种情况。

## 快速开始

在环境中设置 `ANTHROPIC_API_KEY`，然后在 Jupyter 中打开
`data_analyst_agent.ipynb` 并从上到下运行各个单元格。每个 notebook 会自行安装
依赖，并在需要时提示输入凭证。`CMA_orchestrate_issue_to_pr.ipynb`
中的 orchestrate-to-PR 侧栏、`CMA_operate_in_production.ipynb`
中由 vault 支持的 MCP 示例，以及
`CMA_use_skills_from_a_repo.ipynb` 还需要设置 `GITHUB_TOKEN`
（一个具有公开仓库读取权限的细粒度 PAT 就足够）。
`CMA_with_mongodb_atlas.ipynb` 中的 MongoDB cookbook 另外
需要把 `MONGO_URI` 设为 Atlas SRV 连接字符串（M0
免费集群即可）；提供商密钥——`MDB_ATLAS_API_KEY` 或
`VOYAGE_API_KEY`——是可选的，仅用于启用
实时嵌入与重排序路径。

所有 cookbook 的样例数据——应用型 cookbook 的输入 CSV 与配套资源，
以及引导式教程所读取的预埋陷阱样例——都位于
`example_data/` 下。目录结构图见
[`example_data/OVERVIEW.md`](example_data/OVERVIEW.md)。

## 可运行应用

本目录存放的是 notebook。基于 Managed Agents 构建的完整应用，例如
Slack 与 Linear 机器人、Sentry 分类智能体、公路旅行规划器、
MCP 服务器，以及过去放在这里的自托管沙箱变体，
都位于
[claude-quickstarts/managed-agents](https://github.com/anthropics/claude-quickstarts/tree/main/managed-agents)。
