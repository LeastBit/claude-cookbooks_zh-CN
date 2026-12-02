# sweep.jsonl 中包含什么

每一行都在启用提示词缓存的情况下运行（其 caching 字段为 “on”）。

3 轮、33 种配置中共运行 15,246 次任务尝试，其中 15,172 次计入。

文件约 8.4 MB。

按规则剔除：

- 首个请求遇到冷缓存：67
- 某个请求被重试：7

## baseline.jsonl 中包含什么

这些行背后没有任何请求携带 cache_control（其 caching 字段为 “off”）。

3 轮、1 种配置中共运行 462 次任务尝试，其中 462 次计入。

按规则剔除：无

## 两个文件共有的字段

每行是一次任务尝试。latency_stats.py 的 Sweep 读取的字段有：round；六个 Config 字段（model、effort、thinking、speed、loop、commentary）以及 caching（sweep.jsonl 中为 “on”，baseline.jsonl 中为 “off”），notebook 的[提示词缓存](../latency_optimization.ipynb#prompt-caching)一节用它比较基线在有缓存与无缓存时的差异；task、type、level 与 cluster（任务的 id、其类别、其难度级别，以及一起重抽的任务组，当任务相互独立时就是任务自身的 id）；correct；secs；PRICE 中计价的四项 token 数（input_tokens、cache_write、cache_read、output_tokens）；以及 call_secs、call_first_token_secs、call_output_tokens、call_thinking_tokens，每次模型调用一个条目。secs 与 call_secs 是服务端对每个请求自己的计时，减去仅由我们的测试框架添加的一步，再加上每次调用固定的 0.13 秒以代表网络。call_first_token_secs 是每次模型调用的首 token 秒数：服务端到其首个生成 token 的时间（含思考），再加上同样固定的 0.13 秒。与 call_secs 一样，它取自服务端自己的计时。当一次调用先思考再书写时，其首个 token 就是思考 token，因此那一刻客户端还读不到任何内容；notebook 把首次调用的思考按其自身的输出速率折算后相加，来估算任务的首个可见 token。call_thinking_tokens 是每次调用输出 token 中属于思考的部分。

## race.jsonl 中包含什么

notebook [整合起来](../latency_optimization.ipynb#putting-it-all-together)一节背后的最终运行：9 组入围的模型配置（Haiku 5.5 与 Sonnet 5.5 的各 effort，Opus 5.5 快速模式的各 effort），每组都分别测试 prefetch 与更大分页的开关。

3 轮、36 种配置中共运行 16,632 次任务尝试，其中 16,632 次计入。notebook 剔除了 `low` 的 Haiku 5.5（它在基线循环上未达到 95% 的质量线），并对另外 32 组排名。每一行都在启用提示词缓存的情况下运行，且每种配置的缓存在其任务开始前已写入，因此没有任何计入的尝试遇到冷缓存。

本次运行没有时间限制，有 49 次尝试超过了 notebook 的 60 秒 `TIME_LIMIT`，全部是 `high` 的 Haiku 5.5。文件按原样保留它们。notebook 以 `stop=TIME_LIMIT` 读取，按 `run_task()` 会留下的结果给每次尝试计分：在 60 秒处停止、未记录任何内容，因此判为错误。

字段与 sweep.jsonl 相同，另加 call_first_visible_secs（每次模型调用到其首段文本或工具调用的秒数，直接测量）和 first_cache_read（首次调用的缓存读取量）。本文件中的秒数由运行该循环的客户端计时，从每个请求开始到其最后一个事件，因此包含网络。
