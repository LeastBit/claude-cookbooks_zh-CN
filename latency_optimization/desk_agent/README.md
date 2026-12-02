# desk_agent

延迟 cookbook 背后的评测：一家虚构保险公司 Acme Insurance 的车险台席助理。数据中的人物、维修厂、理赔与保单均为虚构，如与真实情况雷同纯属巧合。理赔员把一项关于某笔理赔的任务交给助理，助理在其系统提示词中遵循一份很长的政策手册，用工具查询信息，最后调用该任务的记录工具。本包包含任务、系统提示词、模拟工具和评分器。它只使用标准库，不发起任何 API 调用，因此任何智能体循环都可以驱动它。

## 任务是如何构建的

`data/final/` 中的 154 个任务（50 个信函、54 个报价、50 个预筛）由固定种子一次性生成，种子记录在 `meta.json` 中。一个按手册规则执行的求解器会算出每个答案键，因此每个答案键都可由手册和任务自身材料推导而来。手册沿用成本优化 cookbook 的那一份，另外加入三部分：结算流程（Section 9）、零件目录（附录 A）以及助理的三个任务（Section 10）。信函模板和目录行通过 `get_template` 与 `lookup_parts` 获取，因此不会进入提示词。每个任务的 `level` 衡量它所需的工作量：信函从 A1 到 A2（先是一笔赔付或全额拒赔，再是部分拒赔或全损），报价按适用手册规则的数量从 B0 到 B8，预筛按维修厂在台账中被标记的既往理赔数量从 C0 到 C4。notebook 的混合指标让三类任务各占三分之一权重，任务内部各难度等权，因此请按您自己的流量重新加权各类任务的结果。加载任务本身不会生成任何内容。

## 评分方式

`grade(item, recorded)` 接收第一次记录工具的调用 `{"name": ..., "args": ...}` 或 `None`，在去掉形式上的无害差异后，将其与任务的答案键比对。信函需要正确的模板、针对损失发生州的正确 “Pay After Acceptance” 条目，以及填入裁定数字的模板已批准措辞。报价需要正确的结论，且金额误差在 50 美分以内。预筛需要恰好列出应计入的既往理赔，并给出正确得分。它返回 `correct` 以及 `ids_missed`、`amount_ok` 之类的诊断键；没有记录工具调用或用错记录工具的任务都判为错误。

## 函数

- `load_items("final")` 以字典列表返回任务。循环可读取 `id`、`type`、`level`、`cluster`、`claim_id` 和 `user_turn`，只有 `user_turn` 会发给模型。`cluster` 是重抽样单位：同一家维修厂的预筛任务共用一个，其他每个任务各自一个。`key` 及以 `_` 开头的字段属于工具和评分器。
- `system_prompt(*, no_commentary=False)` 返回系统提示词，被要求时在末尾追加 `NO_COMMENTARY`。
- `tool_specs(*, big_pages=False)` 返回五个查询工具和三个记录工具，可直接作为 `tools` 传入。`RECORDERS` 把任务类型映射到其记录工具，`is_terminal(name)` 对记录工具返回真。
- `first_turn(item, *, prefetch=False, big_pages=False)` 返回第一条用户消息；启用 `prefetch` 时它还附带理赔记录，报价任务还附带估价单第 1 页。
- `call_tool(item, name, args, *, big_pages=False)` 把工具结果作为字符串返回，输入有误时以 `"ERROR: "` 开头。`big_pages` 会把每页容量翻倍（估价单行数 15→30，台账行数 10→20，目录编号 20→40），并修改三处工具描述，因此要向 `tool_specs`、`first_turn` 和 `call_tool` 传相同的值。

`_gen/` 存放手册正文、零件目录和每种任务类型的评分器。notebook 中一次性的演示从那里读取同一份手册。生成器与求解器不随包发布。本包从 `data/final/` 读取 `items.json` 和 `ledgers.json`。

## 循环规则

每次尝试获得 `TURN_CAP`（16）次模型调用；达到上限前的最后一轮，每个工具结果都会附上 `TURN_CAP_MESSAGE`。若某轮出现记录工具调用，则第一次记录工具调用即答案。某轮只有文本而没有工具调用时，会收到一次 `NUDGE_MESSAGE`；再出现一次这样的轮次，该次尝试即以无答案结束。notebook 还把在 `max_tokens` 处被截断的回复或被拒绝的回复判为错误。

## 运行扫描与日志

本目录没有脚本会跑完整扫描。notebook 的 `run_task()` 遵循与我们运行的循环相同的规则，区别在于它会在 `TIME_LIMIT` 处结束任务，而我们的循环没有这个限制。每一轮中，我们按打乱后的顺序让每种配置把所有任务各跑一次，`results/README.md` 列出并统计了我们剔除的尝试，例如首次调用遇到冷缓存的那些。在扫描中，每个批次的系统提示词都以一行会话标签开头，该标签每轮都不同，因此批次之间不共享缓存，标签同时决定每个批次的打乱顺序；`run_task()` 不添加该标签。`results/sweep.jsonl` 每次计入的尝试一行：配置（`round`、notebook 中 `Config` 的各字段，以及每行都为 `"on"` 的 `caching`）、任务（`task`、`type`、`level`、`cluster`、`correct`）、任务的 token 与秒数合计，以及每次模型调用的秒数、首 token 秒数（`call_first_token_secs`，即到该调用首个 token 的时间，含思考）和输出与思考 token 数。秒数与首 token 秒数取自服务端对每个请求自己的计时，减去该请求等待仅由我们的测试框架添加的步骤的时间，再加上每次调用固定的 0.13 秒以代表网络，因此您自己客户端的计时会因网络不同而不同。`results/baseline.jsonl` 用相同字段再次给出基线，但未启用缓存（`caching` 为 `"off"`）；`results/examples.jsonl` 以 `baseline_task()` 返回的形状保存了其中三个任务。`results/race.jsonl` 保存“整合起来”一节背后的最终运行，遵循相同的循环规则，但其秒数由我们的客户端计时并包含网络；`results/README.md` 说明了它多出的字段。
