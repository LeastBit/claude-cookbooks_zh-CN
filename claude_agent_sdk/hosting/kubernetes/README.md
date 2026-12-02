# 层级 3 —— Kubernetes（每会话一个 Pod）

> 本文件是 [Agent SDK 托管 cookbook](../../07_Hosting_the_agent.ipynb) 的一部分。
> 如果您还没选定托管层级，请先从那里开始 —— 它讲清了什么时候托管方案更合适、
> 什么时候您确实需要本文这套做法。

在 Kubernetes 集群上运行智能体，让每个会话拥有自己独立的 Pod，并通过网络层
控制确保智能体 Pod 只能访问 Anthropic API。

```
                     ┌──────────────────────────────────────────────────┐
                     │                  Kubernetes                      │
                     │                                                  │
  curl / SDK ──────► Gateway (FastAPI)                                  │
                     │  ├─ creates/deletes agent pods via K8s API       │
                     │  ├─ routes /sessions/{id}/messages to right pod  │
                     │  └─ session → pod mapping stored in Redis        │
                     │                                                  │
              ┌──────┴──────┐                                           │
              │             │                                           │
          Agent Pod    Agent Pod ──► Egress Proxy ──► api.anthropic.com │
          (session A)  (session B)      ▲                               │
              │             │            │                               │
              │     NetworkPolicy: pods can ONLY reach egress-proxy     │
              │                                                         │
            Redis (session → pod-IP mapping)                            │
                     │                                                  │
                     └──────────────────────────────────────────────────┘
```

智能体镜像与层级 1 从 [`hosting/Dockerfile`](../Dockerfile) 构建出的**是同一个**。
同样的镜像，不同的机制：不再是单个容器或 Modal 沙箱，而是由网关为每个会话分配
独立的 Pod，并由集群强制执行该 Pod 可访问的范围。

> **在自托管之前：** 如果您只是想要一个托管好的智能体而不必自己运维基础设施，
> 请使用 Anthropic 的托管方案 —— 参见[托管概览](../README.md)。本指南面向需要
> 把智能体跑在自己 Kubernetes 集群上的团队（受监管环境、已有平台、自定义网络）。


## 各组件为何存在

**网关（Gateway）** —— 每个用户会话都有自己的智能体 Pod。必须有东西按需创建这些
Pod、把流量路由到正确的那个，并在会话空闲后清理它们。这就是网关。它通过
Kubernetes API 管理 Pod 生命周期，并用 Redis 记住哪个会话对应哪个 Pod IP。

**出网代理 + NetworkPolicy** —— 智能体运行的是任意代码。这两者配合确保智能体 Pod
只能访问 `api.anthropic.com`，*别无其他*。NetworkPolicy 阻断除出网代理（443 端口）
和 DNS（53 端口）之外的所有出站流量。出网代理终结来自智能体的 TLS，再把请求重
新加密发往 Anthropic 的 API。任何访问互联网、其他服务或其他命名空间的尝试都会在
网络层被丢弃。

**Redis** —— 网关需要记住哪个 Pod 正在处理哪个会话。请求到达时，它会在 Redis 中
查询会话 ID 以找到 Pod IP，并把流量路由过去。Redis 会持久化到磁盘，因此映射关系
可以经受网关重启。

**待机池（Standby pool）** —— Pod 启动需要 10–30 秒（拉取镜像 + 容器启动）。网关会
预热可配置数量的待机 Pod，使新会话可以立即领取一个而不必等待。某个 Pod 被领取
后，池会在后台补充。

## 前置条件

| 工具 | 用途 |
|------|---------------|
| [kind](https://kind.sigs.k8s.io/) | 在 Docker 中运行的本地 Kubernetes 集群 |
| [kubectl](https://kubernetes.io/docs/tasks/tools/) | 应用清单、检查集群 |
| [docker](https://docs.docker.com/get-docker/) | 构建容器镜像 |
| `openssl` | 生成出网代理的 TLS 证书 |
| `ANTHROPIC_API_KEY` | 以环境变量形式设置 |

## 快速开始（本地，使用 kind）

```bash
cd hosting/kubernetes
export ANTHROPIC_API_KEY=sk-ant-...
./kind-quickstart.sh
```

该脚本会构建三个镜像、把它们加载进本地 `kind` 集群、应用所有清单，并把网关端口
转发到 `localhost:8080`。它还会为两个演示租户（`alice` 和 `bob`）生成 bearer
token，并在结束时打印出来 —— 导出您要用的那个：

```bash
export ALICE_TOKEN=...   # 由 kind-quickstart.sh 打印
export BOB_TOKEN=...
```

## 与它交互

路径和形态与层级 1/2 相同 —— 基础 URL 变了，而且网关现在要求一个能标识调用租户的
bearer token：

```bash
curl -N -X POST http://localhost:8080/sessions/demo/messages \
  -H "Authorization: Bearer $ALICE_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"prompt": "What tools do you have?"}'
```

对一个新 `session_id` 的首次请求会领取一个待机 Pod（如果池为空则新建一个）。之后
带有相同 `session_id` 的请求会路由到同一个 Pod，因此智能体看到的是一段连续对话。

该会话现在归 `alice` 所有 —— 网关会把创建者租户记录到 Redis，并在后续每个请求上
校验。用 `$BOB_TOKEN` 发起同样的调用会返回 `403 {"detail":"session belongs to another tenant"}`，
完全不带 token 则返回 `401`。租户映射是 `gateway-tenants` secret 中的一个静态
`token:tenant,token:tenant` 字符串；请把 [`gateway/main.py`](./gateway/main.py) 中的
`authenticate()` 桩替换为您的 IdP，以便从真实凭证中推导出租户。

观察这套机制如何运转：

```bash
kubectl -n claude-agent get pods -w
# 您会看到 agent-standby-* 的 Pod 出现，然后在您发起 curl 时其中一个转为 active
```

要结束会话，请通过网关操作，这样 Redis 中的映射会被清理（仅限所有者，与其他所有
会话操作一致）：

```bash
curl -X DELETE http://localhost:8080/sessions/demo \
  -H "Authorization: Bearer $ALICE_TOKEN"
```

（`kubectl delete pod` 也可以，但会在 Redis 中留下一条过期的 `session → pod-IP`
记录，直到对该会话的下一次请求返回 502。）

## 验证出网封锁

智能体运行的是模型决定运行的代码。出网代理 + NetworkPolicy 意味着一个被提示词注入
的智能体仍然无法访问任意主机。下面来证明这一点：

> `kind-quickstart.sh` 会安装 Calico，因为 kind 的默认 CNI（kindnet）不执行
> NetworkPolicy。在 GKE/EKS/AKS 或任何 Calico/Cilium 集群上，执行是默认开启的，
> 本节内容无需改动即可生效。

```bash
AGENT_POD=$(kubectl -n claude-agent get pods -l role=agent \
  -o jsonpath='{.items[0].metadata.name}')

# 这里应当失败 —— Calico 会丢弃除 egress-proxy 之外的所有路由。
# （智能体镜像是精简版，没有 curl，所以我们用 Python 的 socket。）
kubectl -n claude-agent exec "$AGENT_POD" -- python3 -c \
  "import socket; socket.setdefaulttimeout(5); socket.create_connection(('example.com',443)); print('REACHED — policy NOT enforcing')"
```

预期结果：`OSError: [Errno 101] Network is unreachable`（或超时）以及非零退出码。
正向对照 —— 即经出网代理的路径*确实*畅通 —— 已由上面那次 curl 返回模型输出所证明。

## 待机池

`STANDBY_POOL_SIZE`（位于 `agent-config` ConfigMap 中）控制网关保持多少预热 Pod
待命。查看当前状态（使用任意有效的租户 token）：

```bash
curl http://localhost:8080/api/pool -H "Authorization: Bearer $ALICE_TOKEN"
```

## 持久化

`server.py` 把对话记录（以及其 调用方 ID → SDK ID 映射）持久化到
`CLAUDE_CONFIG_DIR=/data`。在本层级中，那是 Pod 的临时文件系统，因此：

- **Pod 存活期间**（在空闲超时窗口内），后续消息会像层级 1 和 2 那样精确恢复对话。
- **Pod 被回收之后**，`/data` 就不存在了。该 `session_id` 的下一条消息会得到一个新的
  Pod，且没有任何历史。

对于 cookbook 演示来说这没问题 —— 会话的寿命超过 curl，但不超过集群。生产环境需要
能在 Pod 回收后存活的持久化存储。有两个选择：

1. **在 `/data` 挂载 PersistentVolumeClaim** 而不是使用 Pod 的本地磁盘，并让网关在
   会话回来时重新挂载同一个 PVC。这与 `server.py` 原样兼容，但会把每个会话绑定到
   单一可用区的卷上。
2. **用 SDK 的 [`SessionStore`](https://code.claude.com/docs/en/agent-sdk/session-storage)
   把 `/data` 镜像到外部存储**：本地磁盘写入仍然先发生；存储只是一个镜像，且
   `mirror_error` 不是致命错误。这正是 notebook 中 *Making it production-ready*
   一节描述的做法 —— 它需要在 `server.py` 中增加一个小 hook，而这个 cookbook 目前
   还没做到。

## 部署到您自己的集群

`kind` 验证了拓扑结构；这些清单是云厂商无关的。要在 EKS、AKS、GKE、OpenShift 或
裸金属上运行，只需替换镜像仓库和入口：

```bash
REG=your.registry.example.com/claude-agent     # ECR, ACR, GHCR, Artifact Registry, ...

# 1. 构建并推送三个镜像
docker build -t $REG/agent:latest -f ../Dockerfile ..
docker build -t $REG/gateway:latest ./gateway
docker build -t $REG/egress-proxy:latest ./egress-proxy
docker push $REG/agent:latest $REG/gateway:latest $REG/egress-proxy:latest

# 2. 为出网代理准备 TLS 证书
./generate-certs.sh

# 3. 命名空间 + secret + 配置
kubectl apply -f manifests/namespace.yaml
kubectl -n claude-agent create secret generic anthropic-api-key \
    --from-literal=ANTHROPIC_API_KEY="$ANTHROPIC_API_KEY"
kubectl -n claude-agent create secret generic gateway-tenants \
    --from-literal=GATEWAY_TENANTS="$(openssl rand -hex 16):tenant-a,$(openssl rand -hex 16):tenant-b"
kubectl -n claude-agent create secret generic egress-proxy-tls \
    --from-file=ca.crt=certs/ca.crt \
    --from-file=proxy.crt=certs/proxy.crt \
    --from-file=proxy.key=certs/proxy.key
kubectl -n claude-agent create configmap agent-config \
    --from-literal=AGENT_IMAGE=$REG/agent:latest \
    --from-literal=STANDBY_POOL_SIZE=2

# 4. 替换为您自己的仓库地址后应用清单
for f in manifests/*.yaml; do
  sed "s|REGISTRY_URL|$REG|g" "$f" | kubectl apply -f -
done
```

> 如果之后修改了 `$REG`，请一并重建 `agent-config` ConfigMap —— 网关在创建智能体
> Pod 时会从其中读取 `AGENT_IMAGE`，所以只对清单重新执行 `sed` 并不会重新指向新的
> 镜像。

然后通过您集群所用的任意 ingress 方式暴露 `gateway` Service —— 云 LoadBalancer、
Ingress 控制器或服务网格网关。有三处会随环境不同而变化：

- **仓库认证** —— 您的节点需要具备对 `$REG` 的拉取凭证
  （`imagePullSecrets`、IRSA/Workload Identity，或使用公开仓库）。
- **NetworkPolicy 执行** —— 出网封锁只有在您的 CNI 会执行 `NetworkPolicy` 时才有效
  （Cilium、Calico、GKE Dataplane V2、带 VPC CNI policy 插件的 EKS）。如果 CNI 忽略
  它，智能体 Pod 就能访问互联网。
- **网关前方的 TLS 与鉴权** —— 静态的 `GATEWAY_TENANTS` token 映射只是真实凭证的
  替代品。在公开暴露之前，请把您的 IdP / API 网关放在前面。

## 本方案不提供什么

- 真正的身份提供方。网关*确实*会强制按租户隔离会话所有权 —— `GATEWAY_TENANTS`
  中的每个 bearer token 都映射到一个租户，创建者租户拥有该会话，其他租户会收到 403 ——
  但 token 本身只是一个静态映射，没有签发、轮换、吊销或按租户的 RBAC。请把
  `authenticate()` 替换为您的 IdP；所有权校验无需改动。
- 持久化的会话存储（见[持久化](#persistence)）
- 网关自动扩缩或多区域路由
- DNS 层的出网控制 —— 53 端口对任意解析器保持开放，以便节点本地 DNS 缓存继续工作，
  这留下了 DNS 隧道作为残余的外泄通道。如果您的集群直接与 kube-dns/CoreDNS 通信，
  [`manifests/network-policy.yaml`](./manifests/network-policy.yaml) 中的注释展示了
  如何收紧这一项。
- 加固后的支撑服务 —— 网关、Redis 和 nginx 都以其官方镜像的默认（root）用户运行。
  加固的预算都给了智能体 Pod，因为运行模型驱动代码的正是它们；在生产之前，请按贵
  组织的基线锁定其余部分。
- 超出 [`OTEL_EXPORTER_OTLP_ENDPOINT`](https://code.claude.com/docs/en/agent-sdk/observability)
  免费提供范围之外的可观测性

## 清理

```bash
./teardown.sh        # 删除 kind 集群 + 移除 certs/
```

## 目录结构

```
kubernetes/
├── README.md
├── kind-quickstart.sh         # 在 kind 上本地端到端运行
├── teardown.sh
├── generate-certs.sh          # 为 egress-proxy 生成自签名 CA + 代理证书
├── gateway/
│   ├── main.py                # FastAPI：路由 + 回收
│   ├── k8s.py                 # Pod 生命周期 + 待机池
│   ├── proxy.py               # SSE 中继
│   ├── requirements.txt
│   └── Dockerfile
├── egress-proxy/
│   ├── nginx.conf
│   └── Dockerfile
└── manifests/
    ├── namespace.yaml
    ├── redis.yaml
    ├── egress-proxy.yaml
    ├── gateway.yaml           # ServiceAccount + RBAC + Deployment + Service
    └── network-policy.yaml
```
