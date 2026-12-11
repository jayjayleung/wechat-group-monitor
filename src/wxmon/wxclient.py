"""WeChatFerry 客户端封装：连接、群名解析、成员列表读取、消息流。"""
from __future__ import annotations

import logging
import time
from typing import Optional

log = logging.getLogger("wxmon.wx")

try:
    from wcferry import Wcf, WxMsg  # type: ignore
    HAS_WCFERRY = True
except Exception:  # pragma: no cover - 无 wcferry 时仍可跑 simulate
    Wcf = object  # type: ignore
    WxMsg = object  # type: ignore
    HAS_WCFERRY = False


class WxClient:
    """对 wcferry.Wcf 的薄封装，加了重试和缓存。"""

    def __init__(self, cfg):
        if not HAS_WCFERRY:
            raise RuntimeError(
                "未安装 wcferry。请执行: pip install wcferry>=39.3.3 "
                "（需 Windows + 对应版本微信客户端）"
            )
        self.cfg = cfg
        self.wcf = None  # type: ignore
        self._contact_cache: dict[str, str] = {}
        self._contact_ts: float = 0.0
        self.self_wxid: str = ""

    # ---------------- 生命周期 ----------------
    def connect(self, retries: int = 3) -> None:
        last = None
        for i in range(retries):
            try:
                kwargs = {"host": self.cfg.host, "port": self.cfg.port, "debug": self.cfg.debug}
                self.wcf = Wcf(**kwargs)  # type: ignore[misc]
                self.self_wxid = self.wcf.get_self_wxid() or ""
                log.info("已连接微信，self_wxid=%s", self.self_wxid)
                return
            except Exception as e:
                last = e
                log.warning("连接微信失败(%d/%d): %s", i + 1, retries, e)
                time.sleep(2 * (i + 1))
        raise RuntimeError(f"无法连接 WeChatFerry: {last}")

    def is_login(self) -> bool:
        try:
            return bool(self.wcf.is_login())  # type: ignore[union-attr]
        except Exception:
            return False

    def cleanup(self) -> None:
        try:
            if self.wcf is not None:
                self.wcf.disable_recv_msg()
        except Exception:
            pass
        try:
            if self.wcf is not None:
                self.wcf.cleanup()
        except Exception:
            pass

    def wx_profile(self) -> dict:
        """3.9 模式身份：wxid + 客户端版本。"""
        from .wxclient_v4 import _wx_version_from_pe, list_weixin_processes
        procs = list_weixin_processes()
        ver = ""
        if procs and procs[0].path:
            ver = _wx_version_from_pe(procs[0].path)
        return {
            "wxid": self.self_wxid,
            "version": ver or "3.9.x",
            "pid": procs[0].pid if procs else 0,
            "mode": "3.9",
        }

    # ---------------- 联系人 / 群 ----------------
    def refresh_contacts(self, ttl: float = 300.0) -> dict[str, str]:
        """返回 wxid -> 显示名 的全量联系人缓存。"""
        now = time.time()
        if self._contact_cache and now - self._contact_ts < ttl:
            return self._contact_cache
        mapping: dict[str, str] = {}
        try:
            for c in self.wcf.get_contacts():  # type: ignore[union-attr]
                name = getattr(c, "remark", None) or getattr(c, "name", None) or getattr(c, "alias", None) or ""
                mapping[getattr(c, "wxid", "")] = name
        except Exception as e:
            log.warning("拉取联系人失败: %s", e)
            return self._contact_cache or mapping
        self._contact_cache = mapping
        self._contact_ts = now
        return mapping

    def list_rooms(self) -> dict[str, str]:
        """返回 roomid -> 群名。"""
        return {
            wxid: (name or wxid)
            for wxid, name in self.refresh_contacts().items()
            if wxid.endswith("@chatroom")
        }

    def resolve_room_name(self, roomid: str) -> str:
        rooms = self.list_rooms()
        if roomid in rooms:
            return rooms[roomid]
        # 回退：直接查库
        try:
            rows = self.wcf.query_sql(  # type: ignore[union-attr]
                "MicroMsg.db",
                f"SELECT NickName FROM Contact WHERE UserName='{roomid}' LIMIT 1",
            )
            if rows and rows[0].get("NickName"):
                return rows[0]["NickName"]
        except Exception:
            pass
        return roomid

    def match_rooms(self, wanted: list[str]) -> dict[str, str]:
        """把配置里的「roomid 或群名」解析成 roomid -> 群名。"""
        rooms = self.list_rooms()
        if not wanted:
            return rooms
        result: dict[str, str] = {}
        for key in wanted:
            key = (key or "").strip()
            if not key:
                continue
            if key in rooms:
                result[key] = rooms[key]
                continue
            hits = [rid for rid, name in rooms.items() if name == key]
            if not hits:
                hits = [rid for rid, name in rooms.items() if key in (name or "")]
            if len(hits) == 1:
                result[hits[0]] = rooms[hits[0]]
            elif len(hits) > 1:
                log.warning("群名 '%s' 匹配到多个群，已跳过：%s", key, hits)
            else:
                log.warning("找不到群: %s", key)
        return result

    # ---------------- 成员列表 ----------------
    def get_members(self, roomid: str, retries: int = 3) -> dict[str, str]:
        """返回 wxid -> 群内显示名。失败时返回空 dict（调用方需判断）。"""
        last = None
        for i in range(retries):
            try:
                members = self.wcf.get_chatroom_members(roomid)  # type: ignore[union-attr]
                if members:
                    return {str(k): str(v) for k, v in dict(members).items()}
                last = "空列表"
            except Exception as e:
                last = e
            if i < retries - 1:
                time.sleep(0.8 * (i + 1))
        log.warning("获取群成员失败 %s: %s", roomid, last)
        return {}

    # ---------------- 消息流 ----------------
    def start_msg_stream(self, rooms=None) -> bool:
        try:
            return bool(self.wcf.enable_receiving_msg())  # type: ignore[union-attr]
        except Exception as e:
            log.error("开启消息接收失败: %s", e)
            return False

    def running(self) -> bool:
        try:
            return bool(self.wcf.is_receiving_msg())  # type: ignore[union-attr]
        except Exception:
            return False

    def get_msg(self) -> Optional[object]:
        try:
            return self.wcf.get_msg()  # type: ignore[union-attr]
        except Exception as e:
            log.debug("get_msg 异常: %s", e)
            return None

    def stop_msg_stream(self) -> None:
        try:
            self.wcf.disable_recv_msg()  # type: ignore[union-attr]
        except Exception:
            pass
