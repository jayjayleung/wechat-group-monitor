r"""开机自启：Windows HKCU\...\Run 注册表项管理。

只写当前用户，不需要管理员权限。卸载开关在 UI 里，不碰 Run 以外的键。
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path

log = logging.getLogger("wxmon.autostart")

# 用应用显示名，别用 wxmon-qt，用户自己重装/迁移时一眼能认出来
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "群聊守护"


def _target_cmd() -> str:
    """冻结版：exe 完整路径 + app；开发模式：当前解释器 + -m wxmon app。"""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" app'
    # 开发模式下 pythonw.exe 起 GUI 没有控制台窗口，python.exe 会弹黑窗
    exe = sys.executable
    wexe = exe.replace("python.exe", "pythonw.exe")
    if not Path(wexe).exists():
        wexe = exe
    return f'"{wexe}" -m wxmon app'


def get_autostart() -> bool:
    """当前用户是否已在开机自启。"""
    if sys.platform != "win32":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                            winreg.KEY_READ) as key:
            winreg.QueryValueEx(key, RUN_VALUE)
        return True
    except FileNotFoundError:
        return False
    except Exception:
        return False


def set_autostart(enable: bool) -> tuple[bool, str]:
    """写入/移除开机自启。返回 (success, msg)。"""
    if sys.platform != "win32":
        return False, "仅 Windows 支持开机自启"
    try:
        import winreg
    except ImportError:
        return False, "winreg 不可用"

    try:
        if enable:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                                winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, _target_cmd())
            log.info("开机自启已开启：%s -> %s", RUN_VALUE, _target_cmd())
            return True, "已开启开机自启"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                            winreg.KEY_SET_VALUE) as key:
            try:
                winreg.DeleteValue(key, RUN_VALUE)
            except FileNotFoundError:
                pass
        log.info("开机自启已关闭：%s", RUN_VALUE)
        return True, "已关闭开机自启"
    except PermissionError:
        return False, "权限不足，无法写入注册表"
    except Exception as e:
        log.warning("设置开机自启失败: %s", e)
        return False, str(e)


def repair_autostart_if_enabled(cfg) -> None:
    """配置里开着自启但注册表丢了（比如手动删过）时补齐。"""
    if not getattr(cfg.prefs, "autostart", False):
        return
    if get_autostart():
        return
    ok, msg = set_autostart(True)
    log.info("自启配置与注册表不一致，已按配置补写：%s", msg)
