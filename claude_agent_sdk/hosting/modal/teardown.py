"""为当前应用停止所有沙箱，并删除会话卷。

cookbook 学完后运行它，以免为闲置资源付费::

    python hosting/modal/teardown.py
"""

from __future__ import annotations

import modal

# 直接内联（而不是从 modal_app 导入），以免 teardown 在导入时触发镜像构建
# 这一副作用。
APP_NAME = "research-agent-hosting"
VOLUME_NAME = "research-agent-sessions"


def main() -> None:
    app = modal.App.lookup(APP_NAME, create_if_missing=False)
    for sandbox in modal.Sandbox.list(app_id=app.app_id):
        print(f"正在终止沙箱 {sandbox.object_id}")
        sandbox.terminate()

    modal.Volume.objects.delete(VOLUME_NAME, allow_missing=True)
    print(f"已删除卷 {VOLUME_NAME}")


if __name__ == "__main__":
    main()
