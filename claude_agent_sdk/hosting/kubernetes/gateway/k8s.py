"""
Kubernetes pod 生命周期管理，服务于智能体会话。

使用 K8s API 为每个会话创建、监控并删除智能体 pod。
维护一个由预热 pod 组成的待命池，使新会话能立即启动，
而无需等待 30-60 秒让冷 pod 拉取镜像并启动。

给 K8s 新手的关键概念：
- “Pod”是 K8s 中最小的可部署单元——可以把它理解为一个包装了一个或多个
  容器的外壳（这里的每个 pod 只用一个容器）。
- “标签（Label）”是挂在 K8s 对象上的键/值标记。我们用它们来追踪哪些 pod
  处于待命、哪些处于活跃状态，以及某个 pod 归属于哪个会话。
- K8s API 是同步/阻塞的，因此每次调用都包在 `asyncio.to_thread()` 中，
  以免阻塞异步事件循环。
"""

import asyncio
import logging
import os
import uuid

import kubernetes
from kubernetes import client

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 模块级 K8s 配置
# ---------------------------------------------------------------------------
# load_incluster_config() 读取 K8s 自动挂载到每个 pod 的
# /var/run/secrets/kubernetes.io/ 下的服务账号 token。
# 只有当这段代码运行在 K8s 集群 *内部* 时才有效。
# 在本地运行时（例如测试、开发服务器）它会失败——我们捕获该异常并
# 翻转一个标志位，这样网关的其余部分仍能导入本模块。
_k8s_available = True

try:
    kubernetes.config.load_incluster_config()
except kubernetes.config.ConfigException:
    logger.warning(
        "加载集群内 K8s 配置失败——当前运行在 Kubernetes 之外。"
        "Pod 管理相关功能将不可用。"
    )
    _k8s_available = False

# AGENT_IMAGE 是智能体 pod 使用的容器镜像（例如 "us-docker.pkg.dev/…/agent:latest"）。
# K8s 可用时必填，否则忽略。校验发生在启动时（initialize_standby_pool），
# 而非导入时，这样配置错误的网关会在就绪探针上失败，
# 而不是在导入阶段反复崩溃重启。
AGENT_IMAGE = os.environ.get("AGENT_IMAGE", "")

# 创建智能体 pod 所使用的命名空间。命名空间是 K8s 划分资源的方式——
# 可以理解为集群对象的文件夹。
AGENT_NAMESPACE = os.getenv("AGENT_NAMESPACE", "claude-agent")

# 保持待命的预热 pod 数量。当用户启动会话时，
# 我们直接交付其中一个，而不是从零创建 pod。
STANDBY_POOL_SIZE = int(os.getenv("STANDBY_POOL_SIZE", "2"))

# 用于补充待命池的后台 asyncio 任务句柄。
_replenish_task: asyncio.Task | None = None


# ---------------------------------------------------------------------------
# Pod 清单构建器
# ---------------------------------------------------------------------------


def _build_pod_manifest(
    *,
    pod_name: str,
    labels: dict[str, str],
) -> client.V1Pod:
    """为智能体 pod 构建 V1Pod 清单。

    V1Pod 是 Kubernetes Pod spec 的 Python 表示。它有两个主要部分：
      - metadata：名称、命名空间、标签（用于查询/过滤的标记）
      - spec：实际的工作负载定义——容器、卷等

    V1Container 描述要运行的 Docker 容器。重要字段：
      - image：要拉取的容器镜像
      - env：注入容器的环境变量
      - volume_mounts：从 K8s 卷映射进容器的目录
      - resources：CPU/内存请求（调度提示）与限制（硬上限）
      - ports：容器监听的端口

    卷（Volume）是挂载到 pod 上的存储单元。这里我们把一个 K8s Secret
    挂载为只读目录，使容器无需把 TLS 证书打包进镜像就能访问它们。
    """

    # --- 容器定义 ---
    container = client.V1Container(
        name="agent",
        image=AGENT_IMAGE,
        # 使用 IfNotPresent 以便 kind 预加载的镜像可用。:latest 标签默认隐含
        # imagePullPolicy=Always，这会尝试从镜像仓库拉取，
        # 而忽略 kind 已经加载到节点上的镜像。
        image_pull_policy="IfNotPresent",
        # cookbook 镜像的入口默认是一次性运行；传入
        # "serve" 会启动长时间运行的 FastAPI 服务器（hosting/server.py）。
        args=["serve"],
        env=[
            # 从 K8s Secret 中获取 API key。Secret 用于存放敏感数据
            # （密码、token），静态存储时经过 base64 编码。使用
            # secretKeyRef 意味着该值在 pod 启动时注入，
            # 而绝不会出现在 pod spec 本身中。
            client.V1EnvVar(
                name="ANTHROPIC_API_KEY",
                value_from=client.V1EnvVarSource(
                    secret_key_ref=client.V1SecretKeySelector(
                        name="anthropic-api-key",
                        key="ANTHROPIC_API_KEY",
                    ),
                ),
            ),
            # 将 API 流量路由到出口代理（一个 sidecar 服务，
            # 负责 TLS 终结与出站访问控制）。
            client.V1EnvVar(
                name="ANTHROPIC_BASE_URL",
                value="https://egress-proxy",
            ),
            # 让 Node.js（以及其他工具）信任出口代理的
            # 自签名 CA 证书。
            client.V1EnvVar(
                name="NODE_EXTRA_CA_CERTS",
                value="/certs/ca.crt",
            ),
            # 智能体的 HTTP/WS 服务器在 pod 内监听的端口。
            client.V1EnvVar(
                name="PORT",
                value="8000",
            ),
            # SDK 写入会话记录的位置。默认挂载为 emptyDir——
            # 参见 README 的“持久化”一节。
            client.V1EnvVar(
                name="CLAUDE_CONFIG_DIR",
                value="/data",
            ),
        ],
        # 把出口代理的 TLS 证书挂载到 /certs，使智能体
        # 能够验证经由代理的 HTTPS 连接。
        volume_mounts=[
            client.V1VolumeMount(
                name="egress-proxy-tls",
                mount_path="/certs",
                read_only=True,
            ),
        ],
        # 资源请求与限制：
        # - “requests” 告诉 K8s 调度器需要预留多少容量。
        #   pod 不会被调度到无法满足这些请求的节点上。
        # - “limits” 是由内核（通过 cgroups）强制执行的硬上限。
        #   若容器超出内存限制，就会被 OOM 杀掉。
        resources=client.V1ResourceRequirements(
            requests={"cpu": "250m", "memory": "512Mi"},
            limits={"cpu": "1", "memory": "2Gi"},
        ),
        # 声明容器监听 8000 端口。这主要是文档性质的——K8s 并不强制执行——
        # 但它有助于工具和其他开发者
        # 理解该 pod 的网络接口。
        ports=[client.V1ContainerPort(container_port=8000)],
        # 就绪探针：pod 可能已经 phase=Running，而 uvicorn 仍在导入 SDK、
        # 尚未绑定 8000 端口。网关只会认领/路由到容器报告 Ready 的 pod，
        # 因此这个探针正是填补这一空档的关键。（kubelet 探针来自节点而非
        # pod，所以 NetworkPolicy 不会拦截它们。）
        readiness_probe=client.V1Probe(
            http_get=client.V1HTTPGetAction(path="/health", port=8000),
            initial_delay_seconds=2,
            period_seconds=2,
            failure_threshold=15,
        ),
        # 针对运行模型驱动代码的容器做 pod 级加固：
        # 禁止提权、丢弃 Linux 能力（capabilities）、启用默认的
        # seccomp 过滤（与 Docker 在 Tier 1 中应用的一致）。
        # 这里有意不设置 runAsNonRoot——共享的 Tier 1 镜像以 root 运行；
        # 改为非 root 用户属于镜像变更，而非清单变更。
        security_context=client.V1SecurityContext(
            allow_privilege_escalation=False,
            capabilities=client.V1Capabilities(drop=["ALL"]),
            seccomp_profile=client.V1SeccompProfile(type="RuntimeDefault"),
        ),
    )

    # --- Pod 定义 ---
    pod = client.V1Pod(
        metadata=client.V1ObjectMeta(
            name=pod_name,
            namespace=AGENT_NAMESPACE,
            # 标签是挂在 pod 上的任意键/值对。
            # 我们用它们来：
            #   - "app"：标识属于本应用的 pod
            #   - "role"：区分智能体 pod 与网关/代理 pod
            #   - "pool-status"：追踪待命/活跃的生命周期状态
            #   - "session-id"：把 pod 关联到拥有它的用户会话
            labels=labels,
        ),
        spec=client.V1PodSpec(
            # ServiceAccount 决定 pod 拥有哪些 K8s API 权限。
            # "agent-sa" 应配置最小化的 RBAC（该 pod
            # 完全不需要访问 K8s API）。
            service_account_name="agent-sa",
            # 智能体从不调用 K8s API，因此干脆不挂载
            # 服务账号 token——少一份运行模型驱动代码的 pod
            # 内部的凭据。
            automount_service_account_token=False,
            containers=[container],
            volumes=[
                # 把 "egress-proxy-tls" Secret 作为卷暴露出来。
                # Secret 的数据键会成为挂载路径下的文件。
                client.V1Volume(
                    name="egress-proxy-tls",
                    secret=client.V1SecretVolumeSource(
                        secret_name="egress-proxy-tls",  # noqa: S106 — 这是 k8s Secret 名称，不是凭据
                    ),
                ),
            ],
            # "Never" 表示容器退出后 K8s 不会重启它。
            # 智能体 pod 是短生命周期的——每个会话一个，用完即删。
            restart_policy="Never",
            # uvicorn 不会在收到 SIGTERM 后快速退出，因此默认的 30 秒
            # 宽限期只会拖延清理。智能体 pod 不持有任何值得优雅排空的
            # 状态——5 秒足矣。
            termination_grace_period_seconds=5,
        ),
    )
    return pod


# ---------------------------------------------------------------------------
# 待命池管理
# ---------------------------------------------------------------------------


async def _create_standby_pod() -> str:
    """创建一个待命 pod 并返回其名称。

    待命 pod 是预热的：它们已经拉取镜像、启动容器，
    然后空闲等待被某个会话认领。这样用户在连接时
    就不必等待镜像拉取 + 容器启动。
    """
    v1 = client.CoreV1Api()
    pod_name = f"agent-standby-{uuid.uuid4().hex[:8]}"
    labels = {
        "app": "claude-agent",
        "role": "agent",
        "pool-status": "standby",  # 尚未分配给任何会话
    }
    pod_manifest = _build_pod_manifest(pod_name=pod_name, labels=labels)

    logger.info(f"正在创建待命 pod {pod_name}")
    # asyncio.to_thread() 把阻塞式 K8s 客户端调用放到线程池工作线程中执行，
    # 从而不会阻塞异步事件循环。
    await asyncio.to_thread(
        v1.create_namespaced_pod,
        namespace=AGENT_NAMESPACE,
        body=pod_manifest,
    )
    return pod_name


def _pod_is_ready(pod) -> bool:
    """当 pod 处于 Running、已分配 IP 且所有容器都 Ready 时返回 True。

    “Running” 只表示容器进程已启动；真正告诉我们 uvicorn 已在监听的是
    就绪探针（对 /health 的 HTTP GET）。
    """
    return bool(
        pod.status.phase == "Running"
        and pod.status.pod_ip
        and pod.metadata.deletion_timestamp is None
        and all(cs.ready for cs in (pod.status.container_statuses or []))
    )


async def _wait_for_pod_running(pod_name: str, timeout: int = 120) -> str:
    """轮询 pod 直到它处于 Running *且* Ready。返回 pod IP。

    K8s pod 阶段：Pending -> Running -> Succeeded/Failed。
    必须等待，因为只有当 pod 处于 Running、由集群网络分配了 IP，
    并且其就绪探针确认智能体服务器已接受连接之后，它才可用。

    若 pod 失败则抛出 RuntimeError；若在 `timeout` 秒内未启动则抛出
    TimeoutError。
    """
    v1 = client.CoreV1Api()
    interval = 2
    elapsed = 0

    while elapsed < timeout:
        pod = await asyncio.to_thread(
            v1.read_namespaced_pod,
            name=pod_name,
            namespace=AGENT_NAMESPACE,
        )
        phase = pod.status.phase
        logger.debug(f"Pod {pod_name} 阶段：{phase}")

        if _pod_is_ready(pod):
            logger.info(f"Pod {pod_name} 已在 {pod.status.pod_ip} 就绪")
            return pod.status.pod_ip

        if phase in ("Failed", "Unknown"):
            raise RuntimeError(f"Pod {pod_name} 进入 {phase} 状态")

        await asyncio.sleep(interval)
        elapsed += interval

    raise TimeoutError(f"Pod {pod_name} 未能在 {timeout} 秒内变为 Ready")


async def _get_standby_pods() -> list[str]:
    """返回已 Ready、可用于服务会话的待命 pod 名称。

    使用 K8s 标签选择器做过滤——这很高效，因为 API 服务器在服务端完成
    过滤，而不是返回所有 pod。

    有意排除两种状态：处于 Terminating 的 pod（已设置 deletionTimestamp——
    认领它会把会话路由到一个即将终止的容器）以及尚未 Ready 的 pod
    （uvicorn 仍在启动——认领它会得到连接错误）。
    """
    v1 = client.CoreV1Api()
    pods = await asyncio.to_thread(
        v1.list_namespaced_pod,
        namespace=AGENT_NAMESPACE,
        label_selector="role=agent,pool-status=standby",
    )
    return [p.metadata.name for p in pods.items if _pod_is_ready(p)]


async def _count_standby_pods() -> int:
    """统计已存在或正在途中的待命 pod 数量（Pending 或 Running）。

    用于决定是否需要创建更多 pod。与 ``_get_standby_pods``（只返回
    *可认领* 的 pod）不同，这里把 Pending 的 pod 也计入——
    在冷集群上它们仍在拉取镜像，若不计入，
    补充逻辑就会过度创建。
    """
    v1 = client.CoreV1Api()
    pods = await asyncio.to_thread(
        v1.list_namespaced_pod,
        namespace=AGENT_NAMESPACE,
        label_selector="role=agent,pool-status=standby",
    )
    return sum(
        1
        for p in pods.items
        if p.status.phase in ("Pending", "Running") and p.metadata.deletion_timestamp is None
    )


async def _delete_pod_by_name(pod_name: str) -> None:
    """按名称删除单个 pod，忽略 404。"""
    v1 = client.CoreV1Api()
    try:
        await asyncio.to_thread(
            v1.delete_namespaced_pod,
            name=pod_name,
            namespace=AGENT_NAMESPACE,
        )
    except kubernetes.client.exceptions.ApiException as e:
        if e.status != 404:
            raise


async def _claim_standby_pod(session_id: str) -> str | None:
    """尝试为某个会话原子地认领一个待命 pod。返回 pod IP 或 None。

    通过打标签（patch）来原子认领。若两个网关同时抢同一个 pod，其中一个
    PATCH 会成功，另一个会因冲突错误而失败——失败的一方继续尝试下一个
    待命 pod。由于 K8s 的 patch 在对象级别是原子的，
    因此无需外部加锁也是安全的。
    """
    v1 = client.CoreV1Api()
    standby_pods = await _get_standby_pods()

    for pod_name in standby_pods:
        try:
            # 修改 pod 的标签，标记为 "active" 并关联到
            # 当前会话。这在 K8s API 中是原子操作。
            body = {
                "metadata": {
                    "labels": {
                        "pool-status": "active",
                        "session-id": str(session_id),
                    },
                },
            }
            patched = await asyncio.to_thread(
                v1.patch_namespaced_pod,
                name=pod_name,
                namespace=AGENT_NAMESPACE,
                body=body,
            )
            pod_ip = patched.status.pod_ip
            logger.info(f"已为会话 {session_id} 认领待命 pod {pod_name}，位于 {pod_ip}")
            return pod_ip
        except kubernetes.client.exceptions.ApiException as e:
            # 另一个网关实例可能已经先认领了这个 pod，
            # 或者它已被删除。继续尝试下一个。
            logger.warning(f"认领 pod {pod_name} 失败：{e.status}")
            continue

    return None


async def _replenish_pool() -> None:
    """把待命池补充到 STANDBY_POOL_SIZE。

    在某个 pod 被认领或删除后调用。每次只创建一个 pod，并在创建前重新
    统计池中数量，这样在补充 *过程中* 发生的认领会被本次执行纳入考虑，
    而不必等到下一次触发。统计包含 Pending 的 pod，
    以免镜像拉取缓慢导致过度创建。

    循环有次数上限，因此持续失败的镜像（错误的 tag、缺失的 secret）
    不会无限空转；它会在第一个失败的 pod 清理完毕后退出。
    """
    for _ in range(STANDBY_POOL_SIZE * 2):
        current_count = await _count_standby_pods()
        if current_count >= STANDBY_POOL_SIZE:
            logger.debug(
                f"待命池已有 {current_count}/{STANDBY_POOL_SIZE} 个 pod，"
                "无需补充"
            )
            return

        logger.info(
            f"正在补充待命池：{current_count}/{STANDBY_POOL_SIZE}，创建 1 个 pod"
        )
        pod_name = None
        try:
            pod_name = await _create_standby_pod()
            # 等待 pod 进入 Running 后再把它计为就绪
            await _wait_for_pod_running(pod_name)
        except Exception:
            logger.exception("创建待命 pod 失败")
            if pod_name:
                # 不要留下一个标记为 "standby" 的 Failed/卡死 pod——
                # 它会占据池中的名额却永远无法服务会话。
                try:
                    await _delete_pod_by_name(pod_name)
                except Exception:
                    logger.exception(f"无法清理失败的待命 pod {pod_name}")
            return


def _schedule_replenish() -> None:
    """以后台 asyncio 任务的方式启动池补充。

    这是“发射后不管”式的——调用方不会等待补充完成。
    若补充已在运行，此调用为空操作，以避免重复工作。
    """
    global _replenish_task
    if _replenish_task and not _replenish_task.done():
        return  # 已在补充中
    try:
        loop = asyncio.get_running_loop()
        _replenish_task = loop.create_task(_replenish_pool())
    except RuntimeError:
        logger.warning("没有运行中的事件循环，跳过补充")


# ---------------------------------------------------------------------------
# 公共 API
# ---------------------------------------------------------------------------


async def initialize_standby_pool() -> None:
    """在网关启动时预热待命池。

    在应用启动过程中调用一次。若 K8s 不可用（例如本地开发），
    则为空操作。
    """
    if not _k8s_available:
        logger.info("K8s 不可用——跳过待命池初始化")
        return
    if not AGENT_IMAGE:
        raise RuntimeError("在 Kubernetes 内运行时必须提供 AGENT_IMAGE 环境变量")
    logger.info(f"正在初始化大小为 {STANDBY_POOL_SIZE} 的待命池")
    await _replenish_pool()


async def create_agent_pod(session_id: str) -> str:
    """为某个会话获取一个运行中的智能体 pod。返回 pod IP 地址。

    策略：
    1. 尝试认领一个预热的待命 pod（瞬时完成）。
    2. 若没有可用的，则按需创建 pod（较慢——需要拉取镜像）。

    无论哪种方式，随后都会在后台补充池子，
    以便下一个会话（希望）能拿到待命 pod。
    """
    # 优先尝试认领一个预热的待命 pod
    pod_ip = await _claim_standby_pod(session_id)
    if pod_ip:
        _schedule_replenish()
        return pod_ip

    # 没有可用的待命 pod——回退到按需创建一个
    logger.warning(f"会话 {session_id} 没有可用的待命 pod，改为按需创建")
    pod_name = f"agent-session-{session_id}"
    labels = {
        "app": "claude-agent",
        "role": "agent",
        "pool-status": "active",
        "session-id": str(session_id),
    }
    pod_manifest = _build_pod_manifest(pod_name=pod_name, labels=labels)

    v1 = client.CoreV1Api()
    await asyncio.to_thread(
        v1.create_namespaced_pod,
        namespace=AGENT_NAMESPACE,
        body=pod_manifest,
    )

    pod_ip = await _wait_for_pod_running(pod_name)
    _schedule_replenish()
    return pod_ip


async def delete_agent_pod(session_id: str) -> None:
    """删除某个会话对应的智能体 pod。

    先按标签查找（对已认领的待命 pod 和按需 pod 都适用），
    再回退到常规名称作为兜底。
    """
    v1 = client.CoreV1Api()

    # 按 session-id 标签查找 pod（对已认领的待命 pod 和按需 pod 都适用，
    # 因为两者都会带上 session-id 标签）。
    pods = await asyncio.to_thread(
        v1.list_namespaced_pod,
        namespace=AGENT_NAMESPACE,
        label_selector=f"role=agent,session-id={session_id}",
    )

    if not pods.items:
        # 兜底：尝试按需 pod 使用的确定性名称
        pod_name = f"agent-session-{session_id}"
        try:
            await asyncio.to_thread(
                v1.delete_namespaced_pod,
                name=pod_name,
                namespace=AGENT_NAMESPACE,
            )
            logger.info(f"已删除 pod {pod_name}")
        except kubernetes.client.exceptions.ApiException as e:
            if e.status == 404:
                logger.debug(f"未找到会话 {session_id} 对应的 pod")
            else:
                raise
        return

    for pod in pods.items:
        pod_name = pod.metadata.name
        try:
            await asyncio.to_thread(
                v1.delete_namespaced_pod,
                name=pod_name,
                namespace=AGENT_NAMESPACE,
            )
            logger.info(f"已删除会话 {session_id} 的 pod {pod_name}")
        except kubernetes.client.exceptions.ApiException as e:
            if e.status == 404:
                logger.debug(f"Pod {pod_name} 已不存在")
            else:
                raise

    # 释放名额后补充池子
    _schedule_replenish()


async def get_pool_status() -> dict:
    """返回待命池的当前状态。

    适用于健康检查与调试——告诉你有多少待命 pod 已就绪，
    以及目标池大小是多少。
    """
    standby_pods = await _get_standby_pods()
    return {
        "target_size": STANDBY_POOL_SIZE,
        "ready_count": len(standby_pods),
        "standby_pods": standby_pods,
    }
