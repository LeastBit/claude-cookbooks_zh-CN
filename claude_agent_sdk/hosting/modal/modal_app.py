"""通过 ``modal.Sandbox`` 把研究智能体部署到 Modal。

本脚本原样复用 ``hosting/Dockerfile``——也就是第 1 层在本地运行的同一个镜像——
因此在各层之间变化的只有运维机制，而不是智能体本身或其接口。

在 ``claude_agent_sdk/`` 目录下运行::

    python hosting/modal/modal_app.py

前置条件：``pip install modal && modal setup``，以及一个名为 ``anthropic``、
内含 ``ANTHROPIC_API_KEY`` 的 Modal secret。

.. note::
   会话记录会持久化到挂载在 ``/data`` 的 ``modal.Volume`` 上。卷采用显式的
   commit 语义；如果您同时运行大量沙箱、写入大量会话并发现写入丢失，请把
   持久化切换到 ``SessionStore`` 适配器
   （https://code.claude.com/docs/en/agent-sdk/session-storage）。
"""

from __future__ import annotations

import secrets
from pathlib import Path

import modal

APP_NAME = "research-agent-hosting"
VOLUME_NAME = "research-agent-sessions"

# 构建上下文必须是 claude_agent_sdk/（本文件的祖父目录），这样镜像才能把
# research_agent/ 和 utils/ 与 hosting/ 一起 COPY 进去。
BUILD_CONTEXT = Path(__file__).resolve().parents[2]
DOCKERFILE = BUILD_CONTEXT / "hosting" / "Dockerfile"

# 由驱动脚本创建的沙箱需要一个*已注册*的 app，而不是本地的
# ``modal.App(...)`` 对象——``lookup`` 会在首次运行时把它注册到服务端。
app = modal.App.lookup(APP_NAME, create_if_missing=True)

image = modal.Image.from_dockerfile(
    str(DOCKERFILE),
    context_dir=str(BUILD_CONTEXT),
)

sessions_volume = modal.Volume.from_name(VOLUME_NAME, create_if_missing=True)


def deploy() -> None:
    # Modal 隧道是一个公开的 HTTPS URL，前面没有任何防护。
    # 设置 AGENT_AUTH_TOKEN 后，server.py 会拒绝不带该 token 的请求——
    # 这是第 1 层和第 3 层所假设存在的网关的最小替代品。
    auth_token = secrets.token_urlsafe(32)

    with modal.enable_output():
        # 镜像的 ENTRYPOINT 是 ./hosting/entrypoint.sh；与 compose 的
        # `command: ["serve"]` 一样，这个参数会追加在其后，而不是替换它。
        sandbox = modal.Sandbox.create(
            "serve",
            app=app,
            image=image,
            secrets=[
                modal.Secret.from_name("anthropic"),
                modal.Secret.from_dict({"AGENT_AUTH_TOKEN": auth_token}),
            ],
            volumes={"/data": sessions_volume},
            encrypted_ports=[8000],
            timeout=60 * 60,  # 编排器侧的闲置回收；服务器自身永不主动退出
        )

    tunnel = sandbox.tunnels()[8000]
    print(f"沙箱：{sandbox.object_id}")
    print(f"URL：{tunnel.url}")
    print(f"token：{auth_token}")
    print()
    print("⚠️  该 URL 是公开的，token 是唯一的防护——请勿同时分享两者。")
    print()
    print("试试看：")
    print(
        f"  curl -N -X POST {tunnel.url}/sessions/demo-1/messages \\\n"
        f"    -H 'Authorization: Bearer {auth_token}' \\\n"
        "    -H 'Content-Type: application/json' \\\n"
        '    -d \'{"prompt":"What are the latest AI agent trends?"}\''
    )


if __name__ == "__main__":
    deploy()
