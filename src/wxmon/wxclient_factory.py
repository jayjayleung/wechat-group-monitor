"""微信客户端工厂：3.9.x（wcferry）与 4.x（本地数据库轮询）双版本兼容。"""
from __future__ import annotations

import logging

log = logging.getLogger("wxmon.client")


def detect_wechat_version() -> str:
    """检测当前运行的 PC 微信版本通道。"""
    try:
        from ._v4 import list_weixin_processes

        if list_weixin_processes():
            return "4.x"
    except Exception:
        pass
    try:
        import subprocess

        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq WeChat.exe", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, errors="replace").stdout
        if "wechat.exe" in out.lower():
            return "3.9.x"
    except Exception:
        pass
    return ""


def create_wx_client(wcf_cfg):
    """按配置/自动检测返回可用客户端。"""
    mode = (getattr(wcf_cfg, "client", "auto") or "auto").lower()

    if mode == "wcferry":
        from .wxclient import WxClient

        return WxClient(wcf_cfg)

    if mode == "db4":
        from .wxclient_v4 import WxClientV4

        return WxClientV4(wcf_cfg)

    # auto：有 4.x 数据目录就走本地库（打包 exe 里进程探测不可靠，以目录为准）
    try:
        from .wxclient_v4 import find_db_root

        configured = getattr(wcf_cfg, "db_root", None)
        if configured or find_db_root():
            version = detect_wechat_version()
            log.info("检测到微信 4.x 数据目录（进程通道: %s），使用本地库模式",
                     version or "未知")
            from .wxclient_v4 import WxClientV4

            return WxClientV4(wcf_cfg)
    except Exception as e:
        log.warning("4.x 客户端探测失败，回退 wcferry: %s", e)

    version = detect_wechat_version()
    log.info("检测到微信版本通道: %s，使用 wcferry", version or "未知")

    from .wxclient import WxClient  # noqa: F401  (lazy import, keeps deps optional)

    return WxClient(wcf_cfg)