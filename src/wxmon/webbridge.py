"""QWebEngine 桥接：自定义 wxmon:// scheme，进程内服务 API 与静态资源。

- 不监听任何端口：fetch('/api/...') 被 Qt 拦截路由到 Python 函数。
- 前端 HTML/CSS/JS 零改动（web/static 原样服务）。
- 事件推送：monitor.on_event → 队列 → 主线程 runJavaScript('window.__wxEmit(...)')。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
import threading
import time
import urllib.parse
from pathlib import Path

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QBuffer, QObject, QTimer, QUrl
from PySide6.QtWebEngineCore import (
    QWebEngineUrlScheme, QWebEngineUrlSchemeHandler, QWebEngineUrlRequestJob,
)

SCHEME = b"wxmon"
log = logging.getLogger("wxmon.bridge")


MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".ico": "image/x-icon",
    ".png": "image/png",
    ".svg": "image/svg+xml",
}

# ── 时间范围 / 头像 辅助 ──────────────────────────────────────
_RANGE_DAYS = {"today": 0, "yesterday": -1, "7d": 6, "30d": 29,
               "90d": 89, "all": None}


def _day_start(offset_days: int = 0) -> float:
    lt = time.localtime()
    base = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    return base + offset_days * 86400


def _resolve_range(range_key: str, since_s: str, until_s: str):
    """把 range=yesterday/7d/... 或显式 since/until 解析成 (since, until)。"""
    if since_s or until_s:
        try:
            return (float(since_s) if since_s else None,
                    float(until_s) if until_s else None)
        except ValueError:
            pass
    key = (range_key or "all").lower()
    if key == "today":
        return _day_start(0), None
    if key == "yesterday":
        return _day_start(-1), _day_start(0)
    if key in _RANGE_DAYS and _RANGE_DAYS[key] is not None:
        return _day_start(-_RANGE_DAYS[key]), None
    return None, None       # all


def _attach_profiles(store, events: list[dict]) -> None:
    """给事件补 alias / head_md5 / sex（来自 profiles 缓存表）。"""
    if store is None or not events:
        return
    wxids = list({e.get("wxid") for e in events if e.get("wxid")})
    if not wxids:
        return
    try:
        prof = store.get_profiles(wxids)
    except Exception:
        return
    for e in events:
        p = prof.get(e.get("wxid") or "")
        e["alias"] = (p or {}).get("alias") or ""
        e["head_md5"] = (p or {}).get("head_md5") or ""
        e["remark"] = (p or {}).get("remark") or ""
        e["sex"] = int((p or {}).get("sex") or 0)


_AVATAR_MEM: dict[str, bytes] = {}
_AVATAR_LOCK = threading.Lock()

# 头像补全：本地 head_image.db 只缓存了极少数（约 7%），
# 但 contact.big_head_url 几乎 100% 有值，且 wx.qlogo.cn 无需鉴权即可下载。
# 下载在后台线程做，绝不阻塞 Qt 主线程。
_AVATAR_DL_LOCK = threading.Lock()
_AVATAR_DL_QUEUE: list[tuple[str, str]] = []
_AVATAR_DL_THREADS = 0
_AVATAR_DL_MAX_THREADS = 4        # 并发下载数：串行时 50 个头像要十几秒
_AVATAR_DL_FAILED: set[str] = set()
_AVATAR_DL_DONE = 0
_AVATAR_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")


def _http_get(url: str, timeout: float = 8.0) -> bytes:
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": _AVATAR_UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read(512 * 1024)
    if data[:2] == b"\xff\xd8" or data[:4] == b"\x89PNG":
        return data
    return b""


def _avatar_dl_worker() -> None:
    global _AVATAR_DL_THREADS, _AVATAR_DL_DONE
    while True:
        with _AVATAR_DL_LOCK:
            if not _AVATAR_DL_QUEUE:
                _AVATAR_DL_THREADS -= 1
                return
            wxid, url = _AVATAR_DL_QUEUE.pop(0)
        try:
            data = _http_get(url)
            if data:
                _avatar_disk_put(wxid, data)
                with _AVATAR_LOCK:
                    if len(_AVATAR_MEM) > 3000:
                        _AVATAR_MEM.clear()
                    _AVATAR_MEM[wxid] = data
                _AVATAR_DL_DONE += 1
            else:
                with _AVATAR_DL_LOCK:
                    _AVATAR_DL_FAILED.add(wxid)
        except Exception:
            with _AVATAR_DL_LOCK:
                _AVATAR_DL_FAILED.add(wxid)
        time.sleep(0.02)     # 轻微限速，避免给 CDN 压力


def _avatar_fetch_async(wxid: str, url: str) -> None:
    """把下载任务排进后台队列，立即返回（调用方在 UI 主线程）。"""
    global _AVATAR_DL_THREADS
    if not wxid or not url:
        return
    spawn = False
    with _AVATAR_DL_LOCK:
        if wxid in _AVATAR_DL_FAILED:
            return
        if any(w == wxid for w, _ in _AVATAR_DL_QUEUE):
            return
        _AVATAR_DL_QUEUE.append((wxid, url))
        if _AVATAR_DL_THREADS < _AVATAR_DL_MAX_THREADS:
            _AVATAR_DL_THREADS += 1
            spawn = True
    if spawn:
        threading.Thread(target=_avatar_dl_worker, name="avatar-dl",
                         daemon=True).start()


def _avatar_cache_dir() -> Path:
    """头像磁盘缓存目录（首次从 SQLite 读出或下载后落盘，后续 0ms）。"""
    try:
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "wxmon" / "avatars"
    except Exception:
        base = Path.home() / ".wxmon" / "avatars"
    try:
        base.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    return base


def _avatar_disk_get(wxid: str) -> bytes:
    try:
        p = _avatar_cache_dir() / (hashlib.md5(wxid.encode()).hexdigest() + ".jpg")
        if p.is_file():
            return p.read_bytes()
    except Exception:
        pass
    return b""


def _avatar_disk_put(wxid: str, data: bytes) -> None:
    if not data:
        return
    try:
        p = _avatar_cache_dir() / (hashlib.md5(wxid.encode()).hexdigest() + ".jpg")
        if not p.is_file():
            p.write_bytes(data)
    except Exception:
        pass


def prefetch_avatars(wxids: list[str], client) -> int:
    """给一批 wxid 排队下载头像（启动时预热用）。返回入队数量。"""
    if not wxids or client is None:
        return 0
    try:
        mem = client._contact_mem()          # noqa: SLF001 内部方法，同包内使用
    except Exception:
        return 0
    n = 0
    for w in wxids:
        v = mem.get(w)
        if not v or len(v) < 6:
            continue
        if v[3]:                              # 本地已有 md5 → 不用下载
            continue
        if _avatar_disk_get(w):               # 磁盘已有 → 跳过
            continue
        url = v[5]
        if url:
            _avatar_fetch_async(w, url)
            n += 1
    return n


def _avatar_bytes(store, client, wxid: str) -> bytes:
    """头像字节：内存 → 磁盘 → 微信本地库 → 后台下载（下次请求就有）。

    本地 head_image.db 只覆盖约 7% 的群成员；contact.big_head_url 覆盖约 100%，
    所以miss 时入队后台下载，避免在 Qt 主线程做网络 IO。
    """
    with _AVATAR_LOCK:
        if wxid in _AVATAR_MEM:
            return _AVATAR_MEM[wxid]

    data = _avatar_disk_get(wxid)
    if not data and client is not None and hasattr(client, "get_avatars"):
        try:
            data = client.get_avatars([wxid]).get(wxid, b"")
            if data:
                _avatar_disk_put(wxid, data)
        except Exception:
            data = b""

    if not data and client is not None:
        # 本地没有 → 用 big_head_url 后台补
        try:
            mem = client._contact_mem()      # noqa: SLF001
            v = mem.get(wxid)
            if v and len(v) >= 6 and v[5]:
                _avatar_fetch_async(wxid, v[5])
        except Exception:
            pass

    with _AVATAR_LOCK:
        if len(_AVATAR_MEM) > 3000:      # 简单上限，防无限增长
            _AVATAR_MEM.clear()
        _AVATAR_MEM[wxid] = data
    return data


def register_scheme() -> None:
    """注册自定义 scheme（必须在 QApplication 创建前调用）。"""
    scheme = QWebEngineUrlScheme()
    scheme.setName(SCHEME)
    scheme.setSyntax(QWebEngineUrlScheme.Syntax.Host)
    scheme.setFlags(
        QWebEngineUrlScheme.SecureScheme
        | QWebEngineUrlScheme.LocalScheme
        | QWebEngineUrlScheme.LocalAccessAllowed
        | QWebEngineUrlScheme.ContentSecurityPolicyIgnored
        | QWebEngineUrlScheme.CorsEnabled
        | QWebEngineUrlScheme.FetchApiAllowed
    )
    scheme.registerScheme(scheme)


def _json_bytes(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")


def _win32_set_clipboard(text: str, retries: int = 8) -> bool:
    """用 Win32 API 直接写剪贴板（比 Qt 的 OLE 路径可靠）。

    Qt 的 QClipboard.setText 在 Windows 上走 OLE 延迟渲染，
    遇到别的程序持有 OpenClipboard 就整条链路失败（0x800401d0），
    表现为「点了复制没反应」。这里直接 OpenClipboard + SetClipboardData。

    注意：ctypes 默认把返回值当 c_int，而 GlobalAlloc/GlobalLock 在 64 位
    返回指针 —— 不声明 restype 会被截断，导致 SetClipboardData 收到野指针
    而静默失败。下面逐个声明 argtypes/restype。
    """
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes as W

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        u32 = ctypes.WinDLL("user32", use_last_error=True)

        k32.GlobalAlloc.restype = W.HGLOBAL
        k32.GlobalAlloc.argtypes = [W.UINT, ctypes.c_size_t]
        k32.GlobalLock.restype = W.LPVOID
        k32.GlobalLock.argtypes = [W.HGLOBAL]
        k32.GlobalUnlock.restype = W.BOOL
        k32.GlobalUnlock.argtypes = [W.HGLOBAL]
        k32.GlobalFree.restype = W.HGLOBAL
        k32.GlobalFree.argtypes = [W.HGLOBAL]

        u32.OpenClipboard.restype = W.BOOL
        u32.OpenClipboard.argtypes = [W.HWND]
        u32.EmptyClipboard.restype = W.BOOL
        u32.CloseClipboard.restype = W.BOOL
        u32.SetClipboardData.restype = W.HANDLE
        u32.SetClipboardData.argtypes = [W.UINT, W.HANDLE]

        CF_UNICODETEXT = 13
        GMEM_MOVEABLE = 0x0002
        data = text.encode("utf-16-le") + b"\x00\x00"

        for _ in range(retries):
            if not u32.OpenClipboard(None):
                time.sleep(0.05)
                continue
            h = None
            try:
                u32.EmptyClipboard()
                h = k32.GlobalAlloc(GMEM_MOVEABLE, len(data))
                if not h:
                    return False
                p = k32.GlobalLock(h)
                if not p:
                    return False
                ctypes.memmove(p, data, len(data))
                k32.GlobalUnlock(h)
                if u32.SetClipboardData(CF_UNICODETEXT, W.HANDLE(h)):
                    h = None            # 所有权已移交系统，不能再 GlobalFree
                    return True
            finally:
                if h:
                    k32.GlobalFree(W.HGLOBAL(h))
                u32.CloseClipboard()
            time.sleep(0.05)
        return False
    except Exception:
        return False


def _copy_to_clipboard(text: str) -> tuple[bool, str]:
    """写入系统剪贴板：Win32 原生 → Qt clipboard → 回读校验。"""
    if _win32_set_clipboard(text):
        return True, ""
    try:
        from PySide6.QtWidgets import QApplication as _QApp
        app = _QApp.instance()
        cb = _QApp.clipboard()
        if cb is None:
            return False, "剪贴板不可用"
        for _ in range(5):
            cb.setText(text)
            if app is not None:
                app.processEvents()
            time.sleep(0.04)
            try:
                if cb.text() == text:
                    return True, ""
            except Exception:
                pass
        return False, "剪贴板被其他程序占用，请稍后重试"
    except Exception as e:
        return False, str(e)


class WxmonSchemeHandler(QWebEngineUrlSchemeHandler):
    """wxmon:// 请求处理器：/api/* → Python，其余 → web/static。"""

    def __init__(self, get_ctx, static_dir: Path, parent=None):
        super().__init__(parent)
        self._get_ctx = get_ctx          # () -> dict(cfg, store, monitor, client, demo)
        self._static_dir = static_dir
        self._buffers: list[QBuffer] = []
        self._quit_hook = None           # MainWindow 注入的整体退出函数

    def set_quit_hook(self, hook) -> None:
        """注入整体退出函数（MainWindow.quit_app：停监控 + 隐藏托盘 + quit）。"""
        self._quit_hook = hook

    # ---------------- 响应 ----------------
    def _reply(self, job, body: bytes, ctype: str, status: int = 200):
        buf = QBuffer(self)
        buf.setData(body)
        buf.open(QBuffer.ReadOnly)
        self._buffers.append(buf)
        if len(self._buffers) > 200:
            self._buffers = self._buffers[-50:]
        job.reply(ctype.encode(), buf)

    def _reply_json(self, job, obj, status: int = 200):
        # 请求头无法设置状态码，错误信息放 body 的 detail 字段（前端 api() 已兼容）
        self._reply(job, _json_bytes(obj), "application/json")

    def _api_autostart(self, cfg, want: str):
        """开机自启：GET=只查，?on=0/1 切换。配置写 yaml，注册表是事实来源。"""
        from .autostart import get_autostart, set_autostart
        from .config import save_config_file

        cur = get_autostart()
        if want == "":
            return 200, {"enabled": cur}, "application/json"

        enable = want not in ("0", "false", "False", "off")
        ok, msg = set_autostart(enable)
        if ok:
            try:
                if cfg is not None:
                    cfg.prefs.autostart = enable
                    save_config_file(cfg)
            except Exception:
                pass
            cur = get_autostart()
            return 200, {"ok": True, "enabled": cur, "msg": msg}, "application/json"
        return 200, {"ok": False, "enabled": cur, "error": msg}, "application/json"

    def requestStarted(self, job):
        url = job.requestUrl()
        path = url.path()
        try:
            if path.startswith("/api/"):
                status, obj, ctype = self._api(path, url, job)
                if status == 204:  # SSE 占位：立即结束（前端 nosse 模式不会请求）
                    job.fail(QWebEngineUrlRequestJob.ErrorAborted)
                    return
                # 二进制响应（头像）：{"__binary__": b"..."} → 原样回 JPEG
                if isinstance(obj, dict) and "__binary__" in obj:
                    body = obj["__binary__"]
                    if body:
                        self._reply(job, body, obj.get("Content-Type", "image/jpeg"))
                        return
                    job.fail(QWebEngineUrlRequestJob.ErrorNotFound)
                    return
                self._reply_json(job, obj, status)
            else:
                body, ctype = self._static(path)
                if body is None:
                    self._reply_json(job, {"detail": "not found"}, "application/json")
                else:
                    self._reply(job, body, ctype)
        except Exception as e:
            self._reply_json(job, {"detail": str(e)}, "application/json")

    # ---------------- 静态资源 ----------------
    def _static(self, path: str):
        name = path.lstrip("/") or "index.html"
        if ".." in name:
            return None, ""
        fp = self._static_dir / name
        if not fp.is_file():
            if not name.startswith("api"):
                fp = self._static_dir / "index.html"  # SPA 回退
            else:
                return None, ""
        suffix = fp.suffix.lower()
        return fp.read_bytes(), MIME.get(suffix, "application/octet-stream")

    # ---------------- API 路由 ----------------
    def _api(self, path: str, url: QUrl, job):
        ctx = self._get_ctx()
        cfg, store, mon, client, demo = (ctx.get("cfg"), ctx.get("store"),
                                         ctx.get("monitor"), ctx.get("client"),
                                         ctx.get("demo"))
        q = url.query()

        def qp(key, default=""):
            # 前端 encodeURIComponent 会把 @ → %40、, → %2C、中文 → %XX，
            # 必须先 unquote_plus，否则群 ID 匹配不上（"没有有效的群"）。
            for pair in q.split("&"):
                if "=" in pair:
                    k, v = pair.split("=", 1)
                    if k == key:
                        return urllib.parse.unquote_plus(v)
            return default

        if path == "/api/rooms":
            # GET /api/rooms?ids=a,b,c  → 保存监控群（前端 saveRooms 用）
            ids_param = qp("ids")
            if ids_param:
                if mon is None or client is None:
                    return 200, {"error": "未连接微信"}, "application/json"
                ids = [i for i in ids_param.split(",") if i]
                all_rooms = client.list_rooms()
                picked = {rid: all_rooms[rid] for rid in ids if rid in all_rooms}
                if not picked:
                    return 200, {"error": "没有有效的群"}, "application/json"

                added = [rid for rid in picked if rid not in mon.rooms]
                mon.rooms = picked
                for rid, name in picked.items():
                    mon.store.upsert_room(rid, name)
                # 新加入的群在后台建档 + 重启消息监听。
                # 全选 220 个群时逐群拉成员列表要几十秒，放主线程会把 UI 卡死。
                def _baseline(client=client, mon=mon, added=added, picked=dict(picked)):
                    for rid in added:
                        try:
                            members = client.get_members(rid)
                        except Exception:
                            members = None
                        if members:
                            try:
                                mon.store.replace_members(rid, members)
                                mon.store.mark_baselined(rid)
                            except Exception:
                                pass
                    try:
                        mon.wx.stop_msg_stream()
                        mon.wx.start_msg_stream(list(picked))
                    except Exception:
                        pass
                if added:
                    threading.Thread(target=_baseline,
                                     name="rooms-save-baseline", daemon=True).start()
                # 写回 config.yaml
                saved = False
                if cfg is not None:
                    try:
                        from .config import save_config_file
                        cfg.monitor.rooms = list(picked)
                        save_config_file(cfg)
                        saved = True
                    except Exception:
                        saved = False
                return 200, {"watched": len(picked), "saved": saved,
                             "baselining": bool(added)}, "application/json"

            if store is None:
                return 200, [], "application/json"
            return 200, store.room_summaries(), "application/json"

        if path == "/api/room-owner":
            # 补报/轮询拿不到操作人，前端用「本群群主」做候选参考
            rid = (qp("room_id") or "").strip()
            if mon is None or not rid:
                return 200, {"room_id": rid, "wxid": "", "name": ""}, "application/json"
            o = mon.room_owner(rid)
            return 200, {"room_id": rid, "wxid": o.get("wxid", ""),
                         "name": o.get("name", "")}, "application/json"

        if path.startswith("/api/rooms/") and path.endswith("/members"):
            rid = path[len("/api/rooms/"):-len("/members")]
            if mon is None:
                return 200, {"room_id": rid, "members": [], "total": 0}
            members = mon.members(rid)
            prof: dict = {}
            if store is not None and members:
                try:
                    prof = store.get_profiles(list(members.keys()))
                except Exception:
                    prof = {}
            items = []
            for w, n in members.items():
                p = prof.get(w) or {}
                items.append({
                    "wxid": w,
                    "name": n or "",
                    "alias": p.get("alias") or "",
                    "remark": p.get("remark") or "",
                    "sex": int(p.get("sex") or 0),
                    "head_md5": p.get("head_md5") or "",
                })
            items.sort(key=lambda x: x["name"] or x["wxid"])
            # 顺带给这些人的头像排后台下载（本地缺图时用 big/small_head_url 补）
            try:
                if client is not None:
                    prefetch_avatars([i["wxid"] for i in items[:200]], client)
            except Exception:
                pass
            return 200, {"room_id": rid, "room_name": mon.get_room_name(rid),
                         "total": len(items), "members": items}, "application/json"

        if path == "/api/copy":
            # QtWebEngine 里 wxmon:// 不是安全上下文，navigator.clipboard 会被拒，
            # document.execCommand('copy') 也常失效 → 由 Qt/Win32 直接写系统剪贴板。
            text = qp("text")
            if not text:
                return 200, {"ok": False, "error": "空内容"}, "application/json"
            ok, err = _copy_to_clipboard(text)
            if ok:
                return 200, {"ok": True, "len": len(text)}, "application/json"
            return 200, {"ok": False, "error": err}, "application/json"

        if path == "/api/discover":
            if client is None:
                return 200, {"rooms": [], "error": "未连接微信"}, "application/json"
            try:
                # force=1：跳过 30s 缓存，重扫才能看到刚加入/新建的群
                force = qp("force", "0") not in ("0", "", "false")
                all_rooms = client.list_rooms(force=force)
            except Exception as e:
                return 200, {"rooms": [], "error": str(e)}, "application/json"
            watched = set(mon.rooms) if mon is not None else set()
            # 成员数从库内快照取，不在主线程逐群查微信库（曾导致弹窗卡死）
            counts: dict[str, int] = {}
            if store is not None:
                try:
                    counts = {s["room_id"]: int(s.get("member_count") or 0)
                              for s in store.room_summaries()}
                except Exception:
                    counts = {}
            out = []
            for rid, name in sorted(all_rooms.items(), key=lambda kv: kv[1]):
                mc = counts.get(rid) if rid in watched else None
                out.append({"room_id": rid, "room_name": name,
                            "watched": rid in watched, "member_count": mc})
            return 200, {"rooms": out, "error": None}, "application/json"

        if path == "/api/events":
            if store is None:
                return 200, {"total": 0, "events": []}, "application/json"
            room = qp("room")
            action = qp("action")
            kw = qp("q")
            limit = int(qp("limit", "50") or 50)
            offset = int(qp("offset", "0") or 0)
            # 时间范围：range=today|yesterday|7d|30d|90d|all 或 since/until 时间戳
            since, until = _resolve_range(qp("range"), qp("since"), qp("until"))
            rows = store.query_events(room, action, kw, limit, offset, since, until)
            total = store.count_events(room, action, kw, since, until)
            events = [dict(r) for r in rows]
            _attach_profiles(store, events)
            # 给列表里缺本地头像的人排后台下载（wx.qlogo.cn 约 97% 可下载）
            try:
                _wx = [e.get("wxid") for e in events if e.get("wxid")]
                if _wx and client is not None:
                    prefetch_avatars(_wx, client)
            except Exception:
                pass
            return 200, {"total": total, "events": events,
                         "range": {"since": since, "until": until}}, "application/json"

        if path == "/api/trend":
            # 按天聚合，供趋势图（天数一多时用图形代替长列表）
            if store is None:
                return 200, {"days": []}, "application/json"
            days = max(1, min(365, int(qp("days", "30") or 30)))
            room = qp("room") or None
            return 200, {"days": store.count_by_day(days, room)}, "application/json"

        if path == "/api/activity":
            # 时间窗内按群聚合：哪些群在闹
            if store is None:
                return 200, {"rooms": []}, "application/json"
            days = max(1, min(365, int(qp("days", "1") or 1)))
            since = time.time() - days * 86400
            return 200, {"rooms": store.room_activity(since)}, "application/json"

        if path.startswith("/api/avatar/"):
            # 头像：GET /api/avatar/<wxid>  → 原始 JPEG（带强缓存）
            wxid = urllib.parse.unquote_plus(path[len("/api/avatar/"):])
            if not wxid:
                return 404, {"detail": "missing wxid"}, "application/json"
            data = _avatar_bytes(store, client, wxid)
            if not data:
                # 无头像时返回 1x1 透明 PNG，避免前端反复 404 重试
                return 200, b"", "image/png"
            etag = hashlib.md5(data).hexdigest()
            resp = {"__binary__": data,
                    "Content-Type": "image/jpeg",
                    "Cache-Control": "public, max-age=604800",
                    "ETag": f'"{etag}"'}
            return 200, resp, "image/jpeg"

        if path == "/api/status":
            # 与 FastAPI /api/status 同构：前端 renderStats 依赖 stats.* 字段
            s = mon.status() if mon is not None else {}
            s["demo"] = bool(demo)
            s["error"] = None
            s["stats"] = store.stats() if store is not None else {}
            s["config_path"] = str(getattr(cfg, "config_path", "") or "") or None
            s["db_path"] = str(getattr(cfg, "db_path", "") or "")
            s["server_time"] = time.time()
            try:
                from . import __version__
                s["version"] = __version__
            except Exception:
                s["version"] = ""
            # 微信身份：wxid + 昵称 + 客户端版本号（用于 UI 头部显示）
            wx_profile = {"wxid": "", "nickname": "", "version": "", "pid": 0, "mode": ""}
            if client is not None:
                try:
                    if hasattr(client, "wx_profile"):
                        wx_profile = client.wx_profile() or {}
                except Exception:
                    # 无法获取版本信息（如微信未运行/权限不足），静默 fallback
                    pass
            if not wx_profile.get("wxid") and mon is not None:
                wx_profile["wxid"] = mon.status().get("self_wxid", "")
            if not wx_profile:
                wx_profile = {"wxid": "", "nickname": "", "version": "未知", "pid": 0, "mode": ""}
            wx_profile.setdefault("nickname", "")
            s["wx"] = wx_profile
            s["recall_monitoring"] = bool(getattr(
                getattr(cfg, "monitor", None), "recall_monitoring", False))
            try:
                from .autostart import get_autostart
                s["autostart"] = get_autostart()
            except Exception:
                s["autostart"] = bool(getattr(getattr(cfg, "prefs", None),
                                               "autostart", False)) if cfg else False
            # 系统主题（跟随系统用）：读 Windows 应用主题设置
            try:
                import winreg
                with winreg.OpenKey(
                        winreg.HKEY_CURRENT_USER,
                        r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as _k:
                    _v, _ = winreg.QueryValueEx(_k, "AppsUseLightTheme")
                s["system_theme"] = "light" if int(_v) else "dark"
            except Exception:
                s["system_theme"] = "dark"
            # 主题偏好存 config.yaml（prefs.theme），前端不再用浏览器 localStorage
            s["theme_pref"] = getattr(getattr(cfg, "prefs", None), "theme", "dark") if cfg else "dark"
            return 200, s, "application/json"

        if path == "/api/reconnect":
            # 手动重连微信：微信退出后再登录，应用不会自动重连（缓存的
            # db_dir / contact 连接 / key 都已过期），必须清缓存重新打开。
            #
            # 实测路径：WeChat 关闭 → is_login() 变 False → 用户重登 →
            #   进程回来了，但 _self_identity 缓存、数据库连接还指旧文件。
            #   正确做法是重新 _reset，然后跑一次完整初始化。
            #
            # 这比「重开应用」对体验更好：不用关窗口、不用重新加载页面。
            out = {"ok": False, "was_login": None, "now_login": None}
            try:
                if client is not None and hasattr(client, "cleanup"):
                    try:
                        client.cleanup()
                    except Exception:
                        pass
                # 清掉缓存的身份信息，让 wx_profile 强制重查
                try:
                    from . import wxclient_v4
                    wxclient_v4._PROFILE_CACHE["data"] = None
                    wxclient_v4._PROFILE_CACHE["at"] = 0.0
                except Exception:
                    pass

                if mon is not None and mon.wx is not None:
                    out["was_login"] = bool(mon.wx.is_login())
                    # 重新建立连接：重新扫数据目录、重新解 key
                    try:
                        mon.wx.connect(retries=2)
                    except Exception as e:
                        log.warning("重连微信失败: %s", e)
                        raise
                    out["now_login"] = bool(mon.wx.is_login())

                    # 消息流也要重启（旧的目标表绑定可能还指着老库）
                    try:
                        if hasattr(mon.wx, "stop_msg_stream"):
                            mon.wx.stop_msg_stream()
                        if out["now_login"]:
                            mon.wx.start_msg_stream(list(mon.rooms.keys()))
                    except Exception as e:
                        log.warning("消息流重启失败: %s", e)

                    out["ok"] = out["now_login"]
                else:
                    # 还没有 monitor（比如刚启动就点了重连）
                    out["ok"] = False
            except Exception as e:
                log.warning("/api/reconnect 异常: %s", e)
                out["error"] = str(e)
            return 200, out, "application/json"

        if path == "/api/refresh":
            n = mon.refresh_now() if mon is not None else 0
            return 200, {"ok": True, "new_events": n}, "application/json"

        if path == "/api/autostart":
            return self._api_autostart(cfg, qp("on"))

        if path == "/api/theme":
            # 主题偏好：存 yaml 的 prefs.theme（不放浏览器存储，见 app.js 注释）
            value = qp("value")
            cur = getattr(getattr(cfg, "prefs", None), "theme", "dark") if cfg else "dark"
            if not value:
                return 200, {"theme": cur}, "application/json"
            if value not in ("dark", "light", "system"):
                return 200, {"error": "value 只能是 dark / light / system"}, "application/json"
            if cfg is not None:
                try:
                    from .config import save_config_file
                    cfg.prefs.theme = value
                    save_config_file(cfg)
                    cur = cfg.prefs.theme
                except Exception as e:
                    log.warning("保存主题偏好失败: %s", e)
            return 200, {"ok": True, "theme": cur}, "application/json"

        if path == "/api/ui-state":
            # 已读水位：config/ui_state.json（不占浏览器 LevelDB）
            from . import ui_state
            base = getattr(cfg, "base_dir", ".") if cfg else "."
            room = qp("room")
            all_read = qp("all_read")
            last_seen = qp("last_seen")
            if room:
                st = ui_state.touch_room(base, room)
            elif all_read:
                ids = store.all_room_ids() if store is not None else []
                st = ui_state.touch_all(base, ids)
            elif last_seen:
                st = ui_state.touch_last_seen(base)
            else:
                st = ui_state.load(base)
            return 200, {"room_read": st.get("room_read", {}),
                         "last_seen": st.get("last_seen", 0)}, "application/json"

        if path == "/api/recall":
            # 撤回监听开关：读 cfg（Monitor 每条消息实时读，无需重启），写回 yaml
            want = qp("on")
            saved = False
            if want != "":
                on = want not in ("0", "false", "False")
                if cfg is not None:
                    try:
                        from .config import save_config_file
                        cfg.monitor.recall_monitoring = on
                        save_config_file(cfg)
                        saved = True
                    except Exception:
                        saved = False
            enabled = bool(getattr(getattr(cfg, "monitor", None),
                                   "recall_monitoring", False)) if cfg else False
            return 200, {"enabled": enabled, "saved": saved}, "application/json"

        if path == "/api/pins":
            # 群置顶：pins.json 存在 config 目录（与 config.yaml 同级）
            base = Path(getattr(cfg, "base_dir", ".") or ".")
            pins_path = base / "pins.json"

            def load_pins() -> list:
                try:
                    data = json.loads(pins_path.read_text(encoding="utf-8"))
                    return [str(x) for x in data] if isinstance(data, list) else []
                except Exception:
                    return []

            def save_pins(items: list) -> None:
                try:
                    pins_path.write_text(json.dumps(items, ensure_ascii=False, indent=2),
                                         encoding="utf-8")
                except Exception:
                    pass

            cur = load_pins()
            toggle = qp("toggle")
            if toggle:
                if toggle in cur:
                    cur = [x for x in cur if x != toggle]
                else:
                    cur.append(toggle)
                save_pins(cur)
            return 200, {"pinned": cur}, "application/json"

        if path == "/api/notify":
            if mon is not None:
                mon.set_notify(qp("on", "1") not in ("0", "false", "False"))
            return 200, {"ok": True, "enabled": qp("on", "1") not in ("0", "false")}, "application/json"

        if path == "/api/shutdown":
            if mon is not None:
                mon.stop()
            # 整体退出走主窗口钩子：先停监控、再隐藏托盘、最后 quit。
            # 直接 QApplication.quit() 会让 closeEvent 误判为「点 × 最小化到托盘」，
            # 弹出「程序在托盘运行」的气泡；钩子会设置 _quitting 标志抑制该行为。
            if self._quit_hook is not None:
                QTimer.singleShot(100, self._quit_hook)
            else:
                QTimer.singleShot(100, QApplication.quit)
            return 200, {"ok": True}, "application/json"

        if path == "/api/stream":
            # 桌面模式事件推送走 EventPusher（runJavaScript），SSE 不可用：
            # 返回 detail，让前端 EventSource 的 onerror 走 nosse 降级路径。
            return 409, {"detail": "SSE 不可用（桌面模式使用事件推送）"}, "application/json"

        if path == "/api/health":
            return 200, {"ok": True}, "application/json"

        return 404, {"detail": f"unknown api: {path}"}, "application/json"


class EventPusher(QObject):
    """monitor.on_event → 队列 → 主线程 runJavaScript pushEvent。"""

    def __init__(self, page, parent=None, on_push=None):
        super().__init__(parent)
        self._page = page
        self._on_push = on_push   # 事件入队时回调（Qt 层：托盘提示等）
        self._queue = []
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._flush)
        self._timer.start(300)

    def attach(self, monitor):
        def on_event(ev):
            d = ev.to_dict() if hasattr(ev, "to_dict") else dict(ev)
            if self._on_push is not None:
                try:
                    self._on_push(d)
                except Exception:
                    pass
            self._queue.append(d)
        monitor.on_event = on_event

    def _flush(self):
        if not self._queue:
            return
        batch, self._queue = self._queue, []
        # 一批事件合并成一次 IPC：逐条 runJavaScript 在密集事件时会把主线程打满
        if len(batch) == 1:
            payload = {"kind": "event", "event": batch[0]}
            js = "window.__wxEmit && window.__wxEmit(%s)" % json.dumps(
                payload, ensure_ascii=False, default=str)
        else:
            payload = [{"kind": "event", "event": d} for d in batch]
            js = "window.__wxEmitBatch && window.__wxEmitBatch(%s)" % json.dumps(
                payload, ensure_ascii=False, default=str)
        try:
            self._page.runJavaScript(js)
        except Exception:
            pass
