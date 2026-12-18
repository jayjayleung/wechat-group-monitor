"""界面状态（已读水位 / 最近已读时间）持久化到 config/ui_state.json。

为什么不放浏览器 localStorage：QtWebEngine 的 Local Storage 是 LevelDB，
长期使用后会退化 —— 实测累积后冷启动第一次 getItem 卡 5.5 秒，整个首屏
从 2.5s 变成 8s。改存文件既稳定，也能跟着配置一起备份/迁移。
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

_lock = threading.Lock()


def _path(base_dir: Any) -> Path:
    return Path(base_dir) / "ui_state.json"


def load(base_dir: Any) -> dict:
    """读界面状态：{"room_read": {room_id: ts}, "last_seen": ts}。"""
    data: dict = {}
    with _lock:
        try:
            data = json.loads(_path(base_dir).read_text(encoding="utf-8"))
        except Exception:
            data = {}
    if not isinstance(data, dict):
        data = {}

    out: dict = {"room_read": {}, "last_seen": 0.0}
    rr = data.get("room_read")
    if isinstance(rr, dict):
        cleaned = {}
        for k, v in rr.items():
            try:
                cleaned[str(k)] = float(v)
            except (TypeError, ValueError):
                continue
        out["room_read"] = cleaned
    try:
        out["last_seen"] = float(data.get("last_seen") or 0)
    except (TypeError, ValueError):
        out["last_seen"] = 0.0
    return out


def save(base_dir: Any, state: dict) -> None:
    """原子写：先写 .tmp 再 replace，避免半截文件。"""
    p = _path(base_dir)
    payload = {
        "room_read": (state.get("room_read") or {}),
        "last_seen": float(state.get("last_seen") or 0),
    }
    with _lock:
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp.replace(p)
        except Exception:
            pass


def touch_room(base_dir: Any, room_id: str, ts: float | None = None) -> dict:
    st = load(base_dir)
    st["room_read"][room_id] = float(ts if ts is not None else time.time())
    save(base_dir, st)
    return st


def touch_all(base_dir: Any, room_ids: list[str], ts: float | None = None) -> dict:
    now = float(ts if ts is not None else time.time())
    st = load(base_dir)
    for rid in room_ids:
        st["room_read"][rid] = now
    save(base_dir, st)
    return st


def touch_last_seen(base_dir: Any, ts: float | None = None) -> dict:
    st = load(base_dir)
    st["last_seen"] = float(ts if ts is not None else time.time())
    save(base_dir, st)
    return st
