# MongoDB cookbook 的自托管沙箱

这是
[MongoDB Atlas cookbook](../../CMA_with_mongodb_atlas.ipynb) **路径 B** 背后的镜像：一个内置
`pymongo` 的自托管沙箱，让智能体可以通过 `bash` 工具查询 MongoDB。它放在这里是因为那个 notebook
依赖它。通用的自托管沙箱示例（含 Docker 与五家云厂商）位于
[claude-quickstarts](https://github.com/anthropics/claude-quickstarts/tree/main/managed-agents/self-hosted-sandboxes)。

宿主机直接运行 `ant beta:worker poll`；对每个领取到的工作项，它的
`--on-work` 脚本（`on-work.sh`）会 `docker run` 一个按会话划分的容器，其
entrypoint 是 `ant beta:worker run`。每个容器都会获得一个 `/workspace`（智能体的工作树；
技能会下载到这里），由按会话划分的 Docker 卷支撑，因此在一个会话内，工作树和技能可以跨容器保留。

它就是运行在您自己掌控的宿主机上的普通 Docker，CLI 与环境变量约定都与
[`docker/` 快速上手](https://github.com/anthropics/claude-quickstarts/tree/main/managed-agents/self-hosted-sandboxes/docker)相同。

- **`Dockerfile`** —— 按会话划分的镜像：固定版本的 `ant` CLI、`WORKDIR
  /workspace`、`ENTRYPOINT ["ant","beta:worker","run", …]`。CLI 负责心跳、
  积压任务对账、SSE、`bash`/`read`/`write`/`edit`/`glob`/
  `grep` 工具集，以及退出时强制停止工作项。
- **`on-work.sh`** —— 由轮询器按工作项调用。它读取轮询器设置的
  `ANTHROPIC_{WORK_ID,ENVIRONMENT_ID,SESSION_ID,ENVIRONMENT_KEY}`，
  从 stdin 读走工作 JSON，并在**前台** `exec` 一个 `--rm` 的按会话容器
  （幂等：针对同一活跃会话的重复工作项不会产生任何操作）。它会一直阻塞到容器退出 ——
  必须如此，因为 `ant beta:worker poll` 会在 `--on-work` 脚本返回的瞬间就向该工作项
  投递停止指令（CLI 没有关闭该行为的选项）。若改用分离式的 `docker run -d`，
  轮询器就会在容器领取该工作之前将其停掉，于是 `bash` 工具调用永远不会执行。
- **`start.sh`** —— 构建镜像，并以 `--on-work on-work.sh` 启动宿主机侧的轮询器。

空闲策略沿用 SDK 默认值：每个容器在收到 `stop_reason: end_turn` 的
`session.status_idle` 之后 60 秒退出；任何其他事件都会重置计时。
随后 `--rm` 会将其删除；按会话划分的卷则会保留，供该会话的下一条消息使用。

全程不需要组织级 API key：唯一的凭据是**环境密钥**。
轮询器用它来领取工作；它会被传入每个容器，既作为
`ANTHROPIC_ENVIRONMENT_KEY`（用于按会话的调用 —— 事件流、租约
心跳、强制停止），**也**作为 `ANTHROPIC_AUTH_TOKEN`（CLI 的
技能下载客户端只解析 `ANTHROPIC_API_KEY` /
`ANTHROPIC_AUTH_TOKEN`，不认 `ANTHROPIC_ENVIRONMENT_KEY` —— 少了它，技能会
静默下载失败）。

## 从沙箱中查询 MongoDB

本镜像内置 `python3` + `pymongo`，并且 `on-work.sh` 会把可选的 `MONGO_URI`
转发进每个按会话容器，因此智能体可以直接通过它的 `bash` 工具查询 MongoDB：

```sh
python3 -c 'import os; from pymongo import MongoClient; \
c = MongoClient(os.environ["MONGO_URI"]); \
print(list(c["mydb"]["mycoll"].find({}, {"_id": 0}).limit(5)))'
```

在宿主侧、`./start.sh` 之前设置它（它会沿轮询器 → `on-work.sh` → 容器依次传递）：

```sh
export MONGO_URI="mongodb+srv://<user>:<password>@<cluster>/"
```

`MONGO_URI` 是**您的**密钥，而不是 Anthropic 的。由于这是您自行构建并运行的容器，
它就是一个普通环境变量，永远不会到达控制面或会话事件历史 —— 这正是自托管的优势。
（*云端*沙箱没有可供数据库密钥使用的环境变量或保险库通道，因此在那里您需要把凭据留在宿主机侧，
放在自定义工具之后。参见
[MongoDB-on-CMA 首页](../README.md)与
[cookbook](../../CMA_with_mongodb_atlas.ipynb)，其第 1 节
逐一演示了三种连接路径。）

智能体的 `bash` 运行在这个容器内，因此它可以读到 `MONGO_URI` —— 在您信任该任务时这没问题。
若要遵循最小权限，可把内置工具集换成您自己的 worker 工具，暴露一个收窄的
`mongo_query(...)` 而不是原始 URI。更喜欢 MongoDB shell？把 `mongosh` 加入镜像
（MongoDB 的 apt 源），然后调用 `mongosh "$MONGO_URI" --eval '…'`。

## 前置条件

- Docker
- 宿主机 PATH 中有 `ant`，且为 `Dockerfile` 中固定的**同一构建**
  （`ARG ANT_VERSION`）。安装方法：

  ```sh
  VERSION=1.10.0   # 必须与 Dockerfile 中的 ANT_VERSION 一致
  OS=$(uname -s | tr '[:upper:]' '[:lower:]')
  ARCH=$(uname -m | sed -e 's/x86_64/amd64/' -e 's/aarch64/arm64/')
  curl -fsSL "https://github.com/anthropics/anthropic-cli/releases/download/v${VERSION}/ant_${VERSION}_${OS}_${ARCH}.tar.gz" \
    | sudo tar -xz -C /usr/local/bin ant
  ant --version
  ```

## 运行

```sh
export ANTHROPIC_ENVIRONMENT_ID=env_...
export ANTHROPIC_ENVIRONMENT_KEY=sk-ant-oat...
./start.sh
```

然后创建一个指向该 `ANTHROPIC_ENVIRONMENT_ID` 的会话，并向它发送一条
消息。您应当依次看到：

```
[start] polling env=env_... base=https://api.anthropic.com
[on-work] session=sesn_... work=work_... container=... (started)
```

容器日志（`docker logs cma-sesn_...`）会显示 `ant beta:worker run` 的
JSON：`downloaded skill …`、`executing tool …` 等。容器空闲退出后会自行删除；
`cma-ws-<session_id>` 卷则会保留，供该会话的下一条消息使用（用 `docker volume rm` 丢弃）。

与 claude-quickstarts 中
[由 webhook 启动的厂商实现](https://github.com/anthropics/claude-quickstarts/tree/main/managed-agents/self-hosted-sandboxes)不同，这里没有
webhook —— `ant beta:worker poll` 直接对环境做长轮询，因此
无需向互联网暴露任何东西。
