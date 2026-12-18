"""Web 控制台：FastAPI 后端 + SSE 实时推送。"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

import yaml
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from ..demo import DemoWx, seed_history
from ..models import MemberEvent
from ..monitor import Monitor
from .hub import EventHub

log = logging.getLogger("wxmon.web")

# ── 时间范围 / 头像 辅助（与桌面 webbridge 保持同一套语义） ─────────
_RANGE_DAYS = {"today": 0, "yesterday": -1, "7d": 6, "30d": 29,
               "90d": 89, "all": None}


def _day_start(offset_days: int = 0) -> float:
    lt = time.localtime()
    base = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    return base + offset_days * 86400


def _resolve_range(range_key: Optional[str], since: Optional[float],
                   until: Optional[float]):
    if since or until:
        return since, until
    key = (range_key or "all").lower()
    if key == "today":
        return _day_start(0), None
    if key == "yesterday":
        return _day_start(-1), _day_start(0)
    if key in _RANGE_DAYS and _RANGE_DAYS[key] is not None:
        return _day_start(-_RANGE_DAYS[key]), None
    return None, None


def _attach_profiles(store, events: list[dict]) -> None:
    """补齐 alias / head_md5 / sex（来自 profiles 缓存）。"""
    wxids = list({e.get("wxid") for e in events if e.get("wxid")})
    if not wxids:
        return
    try:
        prof = store.get_profiles(wxids)
    except Exception:
        return
    for e in events:
        p = prof.get(e.get("wxid") or "")
        e["alias"] = (p or {}).get("alias", "")
        e["head_md5"] = (p or {}).get("head_md5", "")
        e["remark"] = (p or {}).get("remark", "")
        e["sex"] = int((p or {}).get("sex") or 0)

# 兼容 PyInstaller 打包后的路径
if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
    STATIC_DIR = Path(sys._MEIPASS) / "wxmon" / "web" / "static"  # type: ignore
else:
    STATIC_DIR = Path(__file__).parent / "static"


def _row_to_dict(r) -> dict:
    d = dict(r)
    d.pop("id", None)
    return d


def _save_rooms(cfg, room_ids: list[str]) -> None:
    """把监控群写回 yaml（会丢失原文件注释，UI 里有提示）。"""
    path = cfg.config_path
    if not path or not Path(path).exists():
        return
    p = Path(path)
    with p.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    raw.setdefault("monitor", {})
    raw["monitor"]["rooms"] = list(room_ids)
    with p.open("w", encoding="utf-8") as f:
        yaml.safe_dump(raw, f, allow_unicode=True, sort_keys=False, width=120)


def create_app(cfg, demo: bool = False) -> FastAPI:
    hub = EventHub()
    if demo:
        cfg.monitor.rooms = []          # demo 模式监控全部假群
        # demo 用独立数据库：假群/假成员/种子事件不能污染真实 state.db
        cfg.storage.db = "state-demo.db"

    def _on_event(ev: MemberEvent) -> None:
        hub.publish({"kind": "event", "event": ev.to_dict()})

    mon = Monitor(cfg, wx_client=DemoWx() if demo else None, on_event=_on_event)
    state: dict = {"error": None, "demo": demo}

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        hub.bind_loop(asyncio.get_running_loop())
        try:
            mon.start(block=False)
            if demo and mon.store.count_events() == 0:
                seed_history(mon.store, hours=24, count=40)
            state["error"] = None
        except Exception as e:  # 没装 wcferry / 微信未登录，UI 仍要能打开
            state["error"] = str(e)
            mon.last_error = str(e)
            log.error("监控启动失败: %s", e)
        yield
        try:
            mon.stop()
        except Exception:
            pass

    app = FastAPI(title="微信退群监控", lifespan=lifespan)

    # ---------------- 状态 ----------------
    @app.get("/api/status")
    def api_status():
        s = mon.status()
        s["demo"] = state["demo"]
        s["error"] = state["error"]
        s["stats"] = mon.store.stats()
        s["config_path"] = str(cfg.config_path) if cfg.config_path else None
        s["db_path"] = str(cfg.db_path)
        s["server_time"] = time.time()
        try:
            from wxmon import __version__
            s["version"] = __version__
        except Exception:
            s["version"] = ""
        # 自启状态直读注册表：用户在系统里手动删掉也立刻反映，不看 yaml
        try:
            from wxmon.autostart import get_autostart
            s["autostart"] = get_autostart()
        except Exception:
            s["autostart"] = getattr(cfg.prefs, "autostart", False)
        # 系统主题（跟随系统用）：读 Windows 应用主题设置（AppsUseLightTheme）
        try:
            import sys as _sys, winreg as _winreg
            if _sys.platform == "win32":
                with _winreg.OpenKey(_winreg.HKEY_CURRENT_USER,
                                     r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as _k:
                    _v, _ = _winreg.QueryValueEx(_k, "AppsUseLightTheme")
                s["system_theme"] = "light" if int(_v) else "dark"
            else:
                s["system_theme"] = "dark"
        except Exception:
            s["system_theme"] = "dark"
        # 主题偏好（dark / light / system）—— 存 yaml，不放浏览器存储
        s["theme_pref"] = getattr(cfg.prefs, "theme", "dark")
        return s

    # ---------------- 群 ----------------
    @app.get("/api/rooms")
    def api_rooms(ids: Optional[str] = Query(None)):
        """无 ids → 返回监控中群列表；带 ids=a,b,c → 保存监控群（与桌面 webbridge 契约一致）。"""
        if ids:
            want = [i for i in ids.split(",") if i]
            if not want:
                raise HTTPException(400, "ids 不能为空")
            if mon.wx is None:
                raise HTTPException(400, "微信客户端未就绪")
            all_rooms = mon.wx.list_rooms()
            picked = {rid: all_rooms[rid] for rid in want if rid in all_rooms}
            if not picked:
                raise HTTPException(400, "没有有效的群")
            added = [rid for rid in picked if rid not in mon.rooms]
            mon.rooms = picked
            for rid, name in picked.items():
                mon.store.upsert_room(rid, name)
            for rid in added:
                members = mon.wx.get_members(rid)
                if members:
                    mon.store.replace_members(rid, members)
                    mon.store.mark_baselined(rid)
            try:
                mon.wx.stop_msg_stream()
                mon.wx.start_msg_stream(list(picked))
            except Exception as e:
                log.warning("重启消息监听失败: %s", e)
            try:
                _save_rooms(cfg, list(picked))
                saved = True
            except Exception as e:
                log.warning("写回 config 失败: %s", e)
                saved = False
            return {"watched": len(picked), "saved": saved}
        return mon.store.room_summaries()

    @app.get("/api/room-owner")
    def api_room_owner(room_id: str = Query("")):
        """群主信息：补报/轮询事件无法得知实际操作人（微信未存该消息），
        前端据此展示「本群群主」作为候选参考。"""
        o = mon.room_owner(room_id)
        return {"room_id": room_id, "wxid": o.get("wxid", ""), "name": o.get("name", "")}

    @app.get("/api/rooms/{room_id}/members")
    def api_members(room_id: str, limit: int = Query(500, ge=1, le=5000)):
        members = mon.members(room_id)
        prof = {}
        if mon.store is not None and members:
            try:
                prof = mon.store.get_profiles(list(members.keys()))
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
        return {
            "room_id": room_id,
            "room_name": mon.get_room_name(room_id),
            "total": len(items),
            "members": items[:limit],
        }

    @app.get("/api/copy")
    def api_copy(text: str = ""):
        """Web 模式下没有系统剪贴板权限，由前端 navigator.clipboard 处理；
        这里仅作为提示端点，避免前端调用 404。"""
        return {"ok": False, "error": "web 模式请用浏览器剪贴板"}

    @app.get("/api/discover")
    def api_discover(force: int = 0):
        """所有可发现的群，标记是否正在监控。force=1 跳过缓存重扫。"""
        if mon.wx is None:
            return {"rooms": [], "error": state["error"]}
        try:
            all_rooms = mon.wx.list_rooms(force=bool(force))
        except Exception as e:
            return {"rooms": [], "error": str(e)}
        watched = set(mon.rooms)
        return {
            "rooms": [
                {
                    "room_id": rid,
                    "room_name": name,
                    "watched": rid in watched,
                    "member_count": len(mon.wx.get_members(rid)) if rid in watched else None,
                }
                for rid, name in sorted(all_rooms.items(), key=lambda kv: kv[1])
            ],
            "error": state["error"],
        }

    @app.post("/api/rooms")
    async def api_set_rooms(request: Request):
        body = await request.json()
        ids = body.get("room_ids") or []
        if not isinstance(ids, list):
            raise HTTPException(400, "room_ids 必须是数组")
        if mon.wx is None:
            raise HTTPException(400, "微信客户端未就绪")
        all_rooms = mon.wx.list_rooms()
        picked = {rid: all_rooms[rid] for rid in ids if rid in all_rooms}
        if not picked:
            raise HTTPException(400, "没有有效的群")

        added = [rid for rid in picked if rid not in mon.rooms]
        removed = [rid for rid in mon.rooms if rid not in picked]
        mon.rooms = picked
        for rid, name in picked.items():
            mon.store.upsert_room(rid, name)
        # 新加入的群立刻建档，避免下一次轮询把全群当新成员
        for rid in added:
            members = mon.wx.get_members(rid)
            if members:
                mon.store.replace_members(rid, members)
                mon.store.mark_baselined(rid)

        # 监控群变了：重启系统消息轮询（3.9.x 忽略该调用，4.x 重新定位消息表）
        try:
            mon.wx.stop_msg_stream()
            mon.wx.start_msg_stream(list(picked))
        except Exception as e:
            log.warning("重启消息监听失败: %s", e)

        try:
            _save_rooms(cfg, list(picked))
            saved = True
        except Exception as e:
            log.error("写回配置失败: %s", e)
            saved = False
        return {"ok": True, "watched": len(picked), "added": added,
                "removed": removed, "saved": saved}

    # ---------------- 事件 ----------------
    @app.get("/api/events")
    def api_events(
        room: Optional[str] = None,
        action: Optional[str] = None,
        q: Optional[str] = None,
        limit: int = Query(100, ge=1, le=1000),
        offset: int = Query(0, ge=0),
        range: Optional[str] = None,          # noqa: A002 - 与桌面端参数同名
        since: Optional[float] = None,
        until: Optional[float] = None,
    ):
        rs, ru = _resolve_range(range, since, until)
        rows = mon.store.query_events(room_id=room, action=action, keyword=q,
                                      limit=limit, offset=offset,
                                      since=rs, until=ru)
        events = [_row_to_dict(r) for r in rows]
        _attach_profiles(mon.store, events)
        return {
            "total": mon.store.count_events(room_id=room, action=action,
                                            since=rs, until=ru),
            "events": events,
            "range": {"since": rs, "until": ru},
        }

    @app.get("/api/trend")
    def api_trend(days: int = Query(30, ge=1, le=365),
                  room: Optional[str] = None):
        """按天聚合，供趋势图（天数一多时替代长列表）。"""
        return {"days": mon.store.count_by_day(days, room)}

    @app.get("/api/activity")
    def api_activity(days: int = Query(1, ge=1, le=365)):
        since = time.time() - days * 86400
        return {"rooms": mon.store.room_activity(since)}

    @app.get("/api/avatar/{wxid}")
    def api_avatar(wxid: str):
        """成员头像（微信本地库 JPEG）。无头像返回 404。"""
        data = b""
        wx = getattr(mon, "wx", None)
        if wx is not None and hasattr(wx, "get_avatars"):
            try:
                data = wx.get_avatars([wxid]).get(wxid, b"")
            except Exception:
                data = b""
        if not data:
            raise HTTPException(404, "no avatar")
        return Response(content=data, media_type="image/jpeg",
                        headers={"Cache-Control": "public, max-age=604800"})

    @app.delete("/api/events")
    def api_clear_events():
        """清空事件流水（群快照保留）。"""
        try:
            with mon.store._lock:  # noqa: SLF001 - 同一模块内的受控访问
                mon.store._conn.execute("DELETE FROM events")  # noqa: SLF001
                mon.store._conn.commit()
            return {"ok": True}
        except Exception as e:
            raise HTTPException(500, str(e))

    # ---------------- 操作 ----------------
    @app.post("/api/refresh")
    def api_refresh():
        if not mon.rooms:
            raise HTTPException(400, "当前没有监控中的群")
        n = mon.refresh_now()
        return {"ok": True, "new_events": n}

    @app.get("/api/reconnect")
    def api_reconnect():
        """手动重连微信：微信退出后重登不会自动恢复，清缓存并重建连接。

        demo 模式返回固定成功值；非 demo 模式下走 wx_client 的
        cleanup → connect → 重启消息流。
        """
        out = {"ok": False, "was_login": None, "now_login": None}
        if demo:
            return {"ok": True, "was_login": True, "now_login": True, "demo": True}
        try:
            wx = mon.wx
            if wx is not None and hasattr(wx, "cleanup"):
                try:
                    wx.cleanup()
                except Exception:
                    pass
            try:
                from wxmon import wxclient_v4
                wxclient_v4._PROFILE_CACHE["data"] = None
                wxclient_v4._PROFILE_CACHE["at"] = 0.0
            except Exception:
                pass
            if wx is not None and hasattr(wx, "is_login"):
                out["was_login"] = bool(wx.is_login())
            if wx is not None and hasattr(wx, "connect"):
                try:
                    wx.connect(retries=2)
                except Exception as e:
                    log.warning("重连微信失败: %s", e)
                    raise
            if wx is not None and hasattr(wx, "is_login"):
                out["now_login"] = bool(wx.is_login())
            if wx is not None and out.get("now_login") is True:
                try:
                    if hasattr(wx, "stop_msg_stream"):
                        wx.stop_msg_stream()
                    if hasattr(wx, "start_msg_stream"):
                        wx.start_msg_stream(list(mon.rooms.keys()))
                except Exception:
                    pass
            out["ok"] = bool(out.get("now_login"))
        except Exception as e:
            log.warning("reconnect 失败: %s", e)
            out["error"] = str(e)
        return out

    @app.post("/api/notify")
    async def api_notify(request: Request):
        body = await request.json()
        mon.set_notify(bool(body.get("enabled", True)))
        return {"ok": True, "enabled": mon.status()["notify_enabled"]}

    @app.get("/api/autostart")
    def api_autostart(on: Optional[str] = Query(None)):
        """开机自启：无参=只查状态，?on=0/1 切换（与桌面桥接同契约）。"""
        from wxmon.autostart import get_autostart, set_autostart
        cur = get_autostart()
        if on is None:
            return {"enabled": cur}
        enable = on not in ("0", "false", "False", "off")
        if demo:
            return {"ok": True, "enabled": enable, "demo": True}
        ok, msg = set_autostart(enable)
        if ok:
            try:
                cfg.prefs.autostart = enable
                from wxmon.config import save_config_file
                save_config_file(cfg)
            except Exception:
                pass
            return {"ok": True, "enabled": get_autostart(), "msg": msg}
        return {"ok": False, "enabled": cur, "error": msg}


    @app.get("/api/theme")
    def api_theme(value: Optional[str] = Query(None)):
        """主题偏好：无参=只查，?value=dark|light|system 切换（存 config.yaml）。"""
        cur = getattr(cfg.prefs, "theme", "dark")
        if value is None:
            return {"theme": cur}
        if value not in ("dark", "light", "system"):
            raise HTTPException(400, "value 只能是 dark / light / system")
        cfg.prefs.theme = value
        try:
            from wxmon.config import save_config_file
            save_config_file(cfg)
        except Exception as e:
            log.warning("保存主题偏好失败: %s", e)
        return {"ok": True, "theme": cfg.prefs.theme}

    @app.get("/api/ui-state")
    def api_ui_state(room: Optional[str] = Query(None),
                     all_read: Optional[str] = Query(None),
                     last_seen: Optional[str] = Query(None)):
        """界面状态（已读水位）：存 config/ui_state.json，不占浏览器存储。"""
        from wxmon import ui_state

        base = cfg.base_dir
        if room:
            st = ui_state.touch_room(base, room)
        elif all_read:
            st = ui_state.touch_all(base, mon.store.all_room_ids())
        elif last_seen:
            st = ui_state.touch_last_seen(base)
        else:
            st = ui_state.load(base)
        return {"room_read": st.get("room_read", {}),
                "last_seen": st.get("last_seen", 0)}

    @app.post("/api/test-notify")
    def api_test_notify():
        try:
            mon.test_notify()
            return {"ok": True}
        except Exception as e:
            raise HTTPException(500, str(e))

    # ---------------- SSE ----------------
    @app.get("/api/stream")
    async def api_stream(request: Request):
        async def gen():
            q = hub.subscribe()
            try:
                yield ": connected\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        item = await asyncio.wait_for(q.get(), timeout=15)
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"
                        continue
                    yield "data: " + json.dumps(item, ensure_ascii=False) + "\n\n"
            finally:
                hub.unsubscribe(q)

        return StreamingResponse(
            gen(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.get("/api/health")
    def api_health():
        return {"ok": True, "subscribers": hub.subscribers}

    @app.post("/api/shutdown")
    def api_shutdown():
        """优雅退出：托盘不可用时的兜底退出路径（浏览器模式）。"""
        server = app.state.uvicorn_server
        if server is not None:
            server.should_exit = True
        return {"ok": True}

    app.state.monitor = mon
    app.state.hub = hub
    app.state.cfg = cfg
    app.state.uvicorn_server = None

    if STATIC_DIR.exists():
        app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
    else:  # pragma: no cover
        @app.get("/")
        def _no_ui():
            return JSONResponse({"error": "静态资源缺失", "path": str(STATIC_DIR)}, 500)

    return app


def serve(cfg, host: str = "127.0.0.1", port: int = 8787, demo: bool = False,
          open_browser: bool = False) -> None:
    import uvicorn

    app = create_app(cfg, demo=demo)
    url = f"http://{host}:{port}/"
    print(f"\n  wxmon 控制台已启动: {url}")
    if demo:
        print("  演示模式：使用假数据，无需微信\n")
    if open_browser:
        import threading
        import webbrowser
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host=host, port=port, log_level="warning", access_log=False)
