"""存储层升级测试：旧库必须能无损升级到当前 schema。

回归点（1.1.0 前踩过）：`idx_events_msg` 这个唯一索引依赖 events.msg_id，
早期把它写进 SCHEMA 脚本里。旧库的 events 表没有 msg_id 列时，
executescript 会在 CREATE INDEX 处直接抛 "no such column: msg_id"，
补列代码排在后面根本轮不到执行 —— 应用启动即失败，用户只看到「双击没反应」。
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pytest  # noqa: E402

from wxmon.storage import Store  # noqa: E402


OLD_SCHEMA = """
CREATE TABLE rooms (
    room_id    TEXT PRIMARY KEY,
    room_name  TEXT,
    updated_at REAL
);
CREATE TABLE events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         REAL NOT NULL,
    room_id    TEXT NOT NULL,
    room_name  TEXT,
    action     TEXT NOT NULL,
    wxid       TEXT,
    name       TEXT,
    operator   TEXT,
    raw        TEXT,
    source     TEXT,
    resolved   INTEGER DEFAULT 0
);
CREATE INDEX idx_events_ts ON events(ts);
CREATE TABLE profiles (wxid TEXT PRIMARY KEY, alias TEXT, nick TEXT);
"""


def _make_old_db(path: Path) -> None:
    """造一个 1.0.x 时代的库：events 没有 msg_id，profiles 没有 sex。"""
    conn = sqlite3.connect(path)
    conn.executescript(OLD_SCHEMA)
    conn.execute(
        "INSERT INTO events(ts, room_id, room_name, action, name, source) "
        "VALUES(?,?,?,?,?,?)",
        (1.0, "r1", "老群", "leave", "张三", "event"),
    )
    conn.commit()
    conn.close()


def test_old_db_upgrades_without_error(tmp_path):
    db = tmp_path / "old.db"
    _make_old_db(db)

    store = Store(db)          # 这里以前会抛 OperationalError

    cols = [r["name"] for r in store._conn.execute("PRAGMA table_info(events)")]
    assert "msg_id" in cols

    pcols = [r["name"] for r in store._conn.execute("PRAGMA table_info(profiles)")]
    assert "sex" in pcols

    idx = [r["name"] for r in store._conn.execute("PRAGMA index_list(events)")]
    assert "idx_events_msg" in idx

    # 老数据还在
    assert store.count_events() == 1
    store.close()


def test_msg_id_unique_index_still_dedups(tmp_path):
    """补列后建的唯一索引要真的生效：同 msg_id 只落一条。"""
    db = tmp_path / "new.db"
    store = Store(db)

    from wxmon.models import LEAVE, MemberEvent

    ev = MemberEvent(ts=1.0, room_id="r1", room_name="群", action=LEAVE,
                     wxid="wxid_a", name="张三", operator="", raw="", source="event",
                     resolved=True, msg_id="m-1")
    assert store.record_event(ev) == 1
    assert store.record_event(ev) == 0          # 唯一索引挡掉重复
    store.close()


def test_reopen_is_idempotent(tmp_path):
    """反复打开同一个库不应重复补列/建索引，也不应报错。"""
    db = tmp_path / "again.db"
    for _ in range(3):
        Store(db).close()


def test_config_roundtrips_autostart_pref(tmp_path):
    """prefs.autostart 应能经 save/load_config 往返（默认关闭）。"""
    from wxmon.config import (
        AppConfig, MonitorConfig, NotifyConfig, StorageConfig,
        load_config, save_config_file,
    )

    p = tmp_path / "config.yaml"
    cfg = AppConfig(
        monitor=MonitorConfig(poll_interval=0),
        notify=NotifyConfig(channels=[], retries=0),
        storage=StorageConfig(db=str(tmp_path / "x.db")),
        base_dir=tmp_path, config_path=p,
    )
    assert cfg.prefs.autostart is False
    cfg.prefs.autostart = True
    save_config_file(cfg)

    back = load_config(p)
    assert back.prefs.autostart is True
    # 其他字段别被误改
    assert back.monitor.poll_interval == 0
