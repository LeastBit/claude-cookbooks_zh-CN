# 在 Claude Managed Agents 上使用 MongoDB

[**使用 MongoDB Atlas 与 Claude Managed Agents 的欺诈审核智能体**](../CMA_with_mongodb_atlas.ipynb)
cookbook 的脚手架代码。**教学代码都内联在 notebook 中** —— 四个检索流水线构建函数、
自定义工具处理器，以及 `requires_action` 闸门循环都在那里定义。
本包只保留 notebook 会 import 而不需要阅读的部分。

| 模块 | 内容 |
| --- | --- |
| [`config.py`](config.py) | 可调参数、索引名称，以及 MongoDB 服务器版本检查（`supports_rank_fusion`）。 |
| [`embeddings.py`](embeddings.py) | 嵌入 + 重排客户端，将 MongoDB Atlas AI 端点适配为 `voyageai` 接口，因此 cookbook 与供应商无关。 |
| [`tools.py`](tools.py) | MongoDB Atlas 初始化 —— 写入种子数据、创建向量索引与 Atlas Search 索引并等待其可查询且完成同步、预检 —— 以及 notebook 的 `record_decision` 处理器和 AP2 模块共用的决策/审计文档构造函数。 |
| [`ap2_mandates.py`](ap2_mandates.py) | AP2（Agent Payments Protocol）授权的签发与验证（ES256 JWT）—— 一个加密黑盒，notebook 通过 `verify_mandates` 调用它并依据判定结果行事。 |
| [`seed.py`](seed.py) | 从 [`../example_data/mongodb_on_cma/`](../example_data/mongodb_on_cma/seed_transactions.jsonl) 加载纯文本样本数据。 |
| [`self_hosted_sandbox/`](self_hosted_sandbox/) | cookbook 路径 B 所用的 Docker 镜像：一个内置 `pymongo` 的自托管沙箱，智能体在其中通过 `bash` 查询 MongoDB，而 `MONGO_URI` 只是一个普通的容器环境变量。它不是 Python 模块，也没有任何地方 import 它。 |

MongoDB 凭据（`MONGO_URI`）始终只存在于边界属于您的那一侧：`pymongo`
运行在 notebook 宿主机侧的处理器中，绝不会进入智能体的上下文或它的沙箱。连接方式与
端到端的欺诈审核智能体请参见 cookbook。
