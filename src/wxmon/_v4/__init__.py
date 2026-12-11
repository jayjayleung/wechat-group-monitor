"""微信 4.x 本地数据库访问：key 扫描 + SQLCipher 只读查询。

来源：wechat4-db-decrypt 的 Windows Config.Cipher 扫描思路（WTFPL）。
本包内 keyscan/memory/profiles 为精简移植，只保留只读扫描所需部分。
"""
from .keyscan import hunt  # noqa: F401
from .memory import list_weixin_processes, find_main_weixin_pid  # noqa: F401
from .sqlcipher import page1_hmac_ok  # noqa: F401

__all__ = ["hunt", "list_weixin_processes", "find_main_weixin_pid", "page1_hmac_ok"]