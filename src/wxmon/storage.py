"""SQLite 状态存储：成员快照、事件流水、去抖。"""
from __future__ import annotations

import logging

import sqlite3
import threading
import time
from pathlib import Path

log = logging.getLogger("wxmon.storage")
from typing import Optional

from .models import MemberEvent

SCHEMA = """
CREATE TABLE IF NOT EXISTS rooms (
    room_id    TEXT PRIMARY KEY,
    room_name  TEXT,
    baseline   INTEGER DEFAULT 0,
    updated_at REAL
);

CREATE TABLE IF NOT EXISTS members (
    room_id  TEXT NOT NULL,
    wxid     TEXT NOT NULL,
    name     TEXT,
    updated_at REAL,
    PRIMARY KEY (room_id, wxid)
);

CREATE TABLE IF NOT EXISTS events (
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
    resolved   INTEGER DEFAULT 0,
    msg_id     TEXT,
    ts_exact   INTEGER DEFAULT 1,
    note       TEXT
);

CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
CREATE INDEX IF NOT EXISTS idx_events_room ON events(room_id, ts);
CREATE INDEX IF NOT EXISTS idx_events_dedup ON events(room_id, wxid, action, ts);

-- 成员档案缓存：微信号 / 头像 md5 / 性别（微信本地库只对好友缓存，其余缺失）
CREATE TABLE IF NOT EXISTS profiles (
    wxid        TEXT PRIMARY KEY,
    alias       TEXT,
    nick_name   TEXT,
    remark      TEXT,
    head_md5    TEXT,
    sex         INTEGER DEFAULT 0,   -- 0 未知 / 1 男 / 2 女（来自 extra_buffer protobuf）
    updated_at  REAL
);

-- 撤回恢复用的原文缓冲：撤回通知没有 msgid，只能按（群, 发送者, 时间窗）匹配
CREATE TABLE IF NOT EXISTS msgs (
    room_id  TEXT NOT NULL,
    msg_id   TEXT NOT NULL,
    ts       REAL NOT NULL,
    sender   TEXT,
    sender_name TEXT,
    mtype    INTEGER,
    content  TEXT,
    PRIMARY KEY (room_id, msg_id)
);
CREATE INDEX IF NOT EXISTS idx_msgs_room_ts ON msgs(room_id, ts);
"""


class Store:
    def __init__(self, db_path: str | Path):
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        with self._lock:
            self._conn.executescript(SCHEMA)
            # 旧库补列（SQLite 不支持 IF NOT EXISTS 加列）
            try:
                cols = [r[1] for r in self._conn.execute("PRAGMA table_info(profiles)")]
                if "sex" not in cols:
                    self._conn.execute(
                        "ALTER TABLE profiles ADD COLUMN sex INTEGER DEFAULT 0")
            except Exception:
                pass
            try:
                ecols = [r[1] for r in self._conn.execute("PRAGMA table_info(events)")]
                if "msg_id" not in ecols:
                    self._conn.execute("ALTER TABLE events ADD COLUMN msg_id TEXT")
                    log.info("events 表已补 msg_id 列（用于跨重启去重）")
            except Exception:
                pass
            try:
                ecols = [r[1] for r in self._conn.execute("PRAGMA table_info(events)")]
                if "ts_exact" not in ecols:
                    # 旧库里所有历史事件都是「系统消息触发」或「未知来源」，
                    # 默认按精确时间对待；新写入的 poll/startup 会显式置 0。
                    self._conn.execute(
                        "ALTER TABLE events ADD COLUMN ts_exact INTEGER DEFAULT 1")
                    log.info("events 表已补 ts_exact 列（区分发生时间/检测时间）")
            except Exception:
                pass
            try:
                ecols = [r[1] for r in self._conn.execute("PRAGMA table_info(events)")]
                if "note" not in ecols:
                    # 补充说明：退出方式旁证等「不是结论的线索」
                    self._conn.execute("ALTER TABLE events ADD COLUMN note TEXT")
            except Exception:
                pass
            # 同一条源消息只记一次事件。回溯补报会反复读到同一批老消息，
            # 只靠时间窗口去抖（dedup_window）拦不住：窗口一过就会重复插入。
            #
            # 必须在补列之后建：旧库（1.0.x 之前）的 events 表没有 msg_id，
            # 把它放在 SCHEMA 里会让 executescript 在 CREATE INDEX 处直接抛
            # "no such column: msg_id"，补列代码根本轮不到执行，启动即失败。
            try:
                self._conn.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_events_msg "
                    "ON events(msg_id) WHERE msg_id IS NOT NULL AND msg_id <> ''")
            except Exception:
                pass
            self._conn.commit()

    # ---------- 房间 ----------
    def upsert_room(self, room_id: str, room_name: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO rooms(room_id, room_name, updated_at) VALUES(?,?,?) "
                "ON CONFLICT(room_id) DO UPDATE SET room_name=excluded.room_name, updated_at=excluded.updated_at",
                (room_id, room_name, time.time()),
            )
            self._conn.commit()

    def get_room_name(self, room_id: str) -> Optional[str]:
        with self._lock:
            row = self._conn.execute(
                "SELECT room_name FROM rooms WHERE room_id=?", (room_id,)
            ).fetchone()
        return row["room_name"] if row else None

    def remove_room(self, room_id: str) -> None:
        """群已退出/解散：从监控表移除（保留历史事件，便于回溯）。"""
        with self._lock:
            self._conn.execute("DELETE FROM rooms WHERE room_id=?", (room_id,))
            self._conn.execute("DELETE FROM members WHERE room_id=?", (room_id,))
            self._conn.commit()

    def is_baselined(self, room_id: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT baseline FROM rooms WHERE room_id=?", (room_id,)
            ).fetchone()
        return bool(row and row["baseline"])

    def mark_baselined(self, room_id: str) -> None:
        with self._lock:
            self._conn.execute("UPDATE rooms SET baseline=1 WHERE room_id=?", (room_id,))
            self._conn.commit()

    # ---------- 成员快照 ----------
    def load_members(self, room_id: str) -> dict[str, str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT wxid, name FROM members WHERE room_id=?", (room_id,)
            ).fetchall()
        return {r["wxid"]: (r["name"] or "") for r in rows}

    def replace_members(self, room_id: str, members: dict[str, str]) -> None:
        now = time.time()
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("DELETE FROM members WHERE room_id=?", (room_id,))
            cur.executemany(
                "INSERT INTO members(room_id, wxid, name, updated_at) VALUES(?,?,?,?)",
                [(room_id, w, n, now) for w, n in members.items()],
            )
            self._conn.commit()

    def all_room_ids(self) -> list[str]:
        with self._lock:
            rows = self._conn.execute("SELECT room_id FROM rooms").fetchall()
        return [r["room_id"] for r in rows]

    # ---------- 撤回原文缓冲 ----------
    def save_msg(self, room_id: str, msg_id: str, ts: float, sender: str,
                 sender_name: str, mtype: int, content: str) -> None:
        if not msg_id or not content:
            return
        with self._lock:
            # 同一条消息可能被二次上报（例如启动回溯 + 实时捕获）。
            # 不能简单 DO NOTHING —— 早先那次可能没带 sender/sender_name
            # （无昵称 revokemsg 还原前），需要让后到的非空值补全。
            self._conn.execute(
                "INSERT INTO msgs(room_id, msg_id, ts, sender, sender_name, mtype, content) "
                "VALUES(?,?,?,?,?,?,?) ON CONFLICT(room_id, msg_id) DO UPDATE SET "
                "  sender = CASE WHEN excluded.sender <> '' THEN excluded.sender ELSE msgs.sender END, "
                "  sender_name = CASE WHEN excluded.sender_name <> '' THEN excluded.sender_name ELSE msgs.sender_name END",
                (room_id, msg_id, ts, sender, sender_name, mtype, content),
            )
            self._conn.commit()

    def find_original_for_recall(self, room_id: str, sender: str, sender_name: str,
                                 window: float = 600.0) -> Optional[sqlite3.Row]:
        """撤回通知反查原文：优先按 wxid，其次按群内昵称，取时间窗内最后一条。

        一并返回 mtype —— 图片 / 视频 / 文件等消息的 content 是原始 XML，
        调用方需要按类型转成「[图片]」这类可读描述，否则界面上是一堆标签。
        """
        since = time.time() - window
        cols = "sender, sender_name, content, ts, mtype"
        with self._lock:
            row = None
            if sender:
                row = self._conn.execute(
                    f"SELECT {cols} FROM msgs "
                    "WHERE room_id=? AND sender=? AND ts>=? AND mtype NOT IN (10000,10002) "
                    "ORDER BY ts DESC LIMIT 1",
                    (room_id, sender, since),
                ).fetchone()
            if row is None and sender_name:
                row = self._conn.execute(
                    f"SELECT {cols} FROM msgs "
                    "WHERE room_id=? AND sender_name=? AND ts>=? AND mtype NOT IN (10000,10002) "
                    "ORDER BY ts DESC LIMIT 1",
                    (room_id, sender_name, since),
                ).fetchone()
        return row

    def prune_msgs(self, max_age: float = 48 * 3600.0, max_per_room: int = 300) -> None:
        """缓冲保留 48h / 每群最多 max_per_room 条。"""
        cutoff = time.time() - max_age
        with self._lock:
            self._conn.execute("DELETE FROM msgs WHERE ts < ?", (cutoff,))
            self._conn.execute(
                """
                DELETE FROM msgs WHERE rowid IN (
                  SELECT m.rowid FROM msgs m
                  JOIN (SELECT room_id, ts FROM msgs GROUP BY room_id ORDER BY ts) r
                    ON m.room_id = r.room_id
                  WHERE m.ts < (
                    SELECT MAX(ts) FROM (
                      SELECT ts FROM msgs WHERE room_id = r.room_id
                      ORDER BY ts DESC LIMIT ?
                    )
                  )
                )
                """,
                (max_per_room,),
            )
            self._conn.commit()

    # ---------- 事件 ----------
    def record_event(self, ev: MemberEvent) -> int:
        """写入一条事件；msg_id 已存在则跳过，返回 0。"""
        with self._lock:
            try:
                cur = self._conn.execute(
                    "INSERT INTO events(ts, room_id, room_name, action, wxid, "
                    "name, operator, raw, source, resolved, msg_id, ts_exact) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        ev.ts, ev.room_id, ev.room_name, ev.action, ev.wxid,
                        ev.name, ev.operator, ev.raw, ev.source,
                        int(ev.resolved), ev.msg_id or None,
                        int(getattr(ev, "ts_exact", 1)),
                    ),
                )
            except sqlite3.IntegrityError:
                # 唯一索引冲突 = 这条源消息已经记过（回溯重复读取）
                log.debug("事件已存在，跳过: %s %s %s",
                          ev.room_name, ev.name, ev.msg_id)
                return 0
            self._conn.commit()
            return int(cur.lastrowid)

    def seen_exact(self, room_id: str, action: str, wxid: Optional[str],
                   name: str, ts: float, tol: float = 2.0) -> bool:
        """精确去重：同群 + 同动作 + 同人 + 同一时刻（±tol 秒）是否已记过。

        专门给回溯补报用：它读的是历史消息，ts 用的是消息真实时间，
        `seen_recently` 的时间窗（相对当前时刻）根本覆盖不到，
        所以每次重启都会把同一批老消息再记一遍。
        """
        lo, hi = ts - tol, ts + tol
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM events WHERE room_id=? AND action=? "
                "AND ts BETWEEN ? AND ? "
                "AND (COALESCE(wxid,'')=? OR COALESCE(name,'')=?) LIMIT 1",
                (room_id, action, lo, hi, wxid or "", name or ""),
            ).fetchone()
        return row is not None

    def set_event_note_by(self, room_id: str, wxid: str, note: str) -> int:
        """给最近一条该成员的未标注事件补 note（退出方式旁证等）。

        只改已有事件，不新建：旁证必须在事件存在的前提下才有意义。
        返回被改的行数。
        """
        if not room_id or not wxid or not note:
            return 0
        with self._lock:
            row = self._conn.execute(
                "SELECT id FROM events WHERE room_id=? AND wxid=? "
                "AND action IN ('leave','kick') ORDER BY id DESC LIMIT 1",
                (room_id, wxid)).fetchone()
            if row is None:
                return 0
            self._conn.execute(
                "UPDATE events SET note=? WHERE id=?", (note, row["id"]))
            self._conn.commit()
            return 1

    def seen_recently(self, room_id: str, wxid: Optional[str], name: str,
                      action: str, window: float, extra: Optional[str] = None) -> bool:
        """去抖：同一群、同一人、同一动作在 window 秒内是否已经报过。

        extra（如撤回事件的原文）非空时，内容不同不算重复——
        否则同一人 2 分钟内撤两条会被吞掉第二条。
        """
        since = time.time() - window
        # 同一事件可能先以「只有显示名」上报，随后轮询才绑定上 wxid，
        # 所以 wxid 和 name 任一命中都算已报过。
        extra_sql = " AND (? IS NULL OR raw = ?)"
        args = [room_id, action, since, wxid, wxid, name]
        if extra is None:
            extra_sql = " AND ? IS NULL"
            args.append(None)
        else:
            args.append(extra)
            args.append(extra)
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM events "
                "WHERE room_id=? AND action=? AND ts>=? "
                "  AND ((? IS NOT NULL AND wxid=?) OR (name=? AND name<>''))"
                + extra_sql +
                " LIMIT 1",
                tuple(args),
            ).fetchone()
        return row is not None

    def recent_events(self, limit: int = 50) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(
                "SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()

    # ---------- UI 查询 ----------
    def query_events(self, room_id: Optional[str] = None, action: Optional[str] = None,
                     keyword: Optional[str] = None, limit: int = 100,
                     offset: int = 0, since: Optional[float] = None,
                     until: Optional[float] = None) -> list[sqlite3.Row]:
        sql = "SELECT * FROM events WHERE 1=1"
        args: list = []
        if room_id:
            sql += " AND room_id=?"
            args.append(room_id)
        if action:
            sql += " AND action=?"
            args.append(action)
        if keyword:
            like = f"%{keyword}%"
            sql += " AND (name LIKE ? OR wxid LIKE ? OR room_name LIKE ? OR raw LIKE ?)"
            args += [like, like, like, like]
        if since is not None:
            sql += " AND ts >= ?"
            args.append(float(since))
        if until is not None:
            sql += " AND ts < ?"
            args.append(float(until))
        sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
        args += [int(limit), int(offset)]
        with self._lock:
            return self._conn.execute(sql, args).fetchall()

    def count_events(self, room_id: Optional[str] = None,
                     action: Optional[str] = None,
                     keyword: Optional[str] = None,
                     since: Optional[float] = None,
                     until: Optional[float] = None) -> int:
        sql = "SELECT COUNT(*) AS n FROM events WHERE 1=1"
        args: list = []
        if room_id:
            sql += " AND room_id=?"
            args.append(room_id)
        if action:
            sql += " AND action=?"
            args.append(action)
        if keyword:
            like = f"%{keyword}%"
            sql += " AND (name LIKE ? OR wxid LIKE ? OR room_name LIKE ? OR raw LIKE ?)"
            args += [like, like, like, like]
        if since is not None:
            sql += " AND ts >= ?"
            args.append(float(since))
        if until is not None:
            sql += " AND ts < ?"
            args.append(float(until))
        with self._lock:
            row = self._conn.execute(sql, args).fetchone()
        return int(row["n"]) if row else 0

    def count_by_day(self, days: int = 30,
                     room_id: Optional[str] = None) -> list[dict]:
        """按天聚合事件数（趋势图用）。返回 [{day: 'YYYY-MM-DD', total, exit}]"""
        lt = time.localtime()
        day_start = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
        since = day_start - (days - 1) * 86400
        sql = ("SELECT ts, action FROM events WHERE ts >= ?"
               + (" AND room_id = ?" if room_id else ""))
        args: list = [since] + ([room_id] if room_id else [])
        buckets: dict[str, dict] = {}
        with self._lock:
            for r in self._conn.execute(sql, args).fetchall():
                d = time.strftime("%Y-%m-%d", time.localtime(r["ts"]))
                b = buckets.setdefault(d, {"day": d, "total": 0, "exit": 0})
                b["total"] += 1
                if r["action"] in ("leave", "kick", "self_leave"):
                    b["exit"] += 1
        # 补零：连续天数
        out = []
        for i in range(days):
            d = time.strftime("%Y-%m-%d", time.localtime(since + i * 86400))
            out.append(buckets.get(d, {"day": d, "total": 0, "exit": 0}))
        return out

    def room_activity(self, since: float) -> list[dict]:
        """时间窗内每个群的事件数（按群聚合视图用）。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT room_id, room_name, COUNT(*) AS n, "
                "  SUM(CASE WHEN action IN ('leave','kick','self_leave') THEN 1 ELSE 0 END) AS exits, "
                "  MAX(ts) AS last_ts "
                "FROM events WHERE ts >= ? GROUP BY room_id ORDER BY last_ts DESC",
                (since,)).fetchall()
        return [dict(r) for r in rows]

    # ---------- 成员档案（微信号 / 头像） ----------
    def upsert_profiles(self, items: list[dict]) -> int:
        """写入/更新成员档案。items: [{wxid, alias, nick_name, remark, head_md5, sex}]"""
        if not items:
            return 0
        now = time.time()
        rows = [
            (it.get("wxid"), it.get("alias") or "", it.get("nick_name") or "",
             it.get("remark") or "", it.get("head_md5") or "",
             int(it.get("sex") or 0), now)
            for it in items if it.get("wxid")
        ]
        if not rows:
            return 0
        with self._lock:
            self._conn.executemany(
                "INSERT INTO profiles(wxid, alias, nick_name, remark, head_md5, sex, updated_at) "
                "VALUES(?,?,?,?,?,?,?) "
                "ON CONFLICT(wxid) DO UPDATE SET "
                "  alias=excluded.alias, nick_name=excluded.nick_name, "
                "  remark=excluded.remark, head_md5=excluded.head_md5, "
                "  sex=excluded.sex, updated_at=excluded.updated_at "
                "WHERE excluded.alias<>'' OR excluded.head_md5<>'' OR excluded.sex<>0 "
                "   OR profiles.alias='' ",
                rows,
            )
            self._conn.commit()
        return len(rows)

    def get_profiles(self, wxids: list[str]) -> dict[str, dict]:
        if not wxids:
            return {}
        marks = ",".join("?" * len(wxids))
        with self._lock:
            rows = self._conn.execute(
                f"SELECT wxid, alias, nick_name, remark, head_md5, sex FROM profiles "
                f"WHERE wxid IN ({marks})", list(wxids)).fetchall()
        return {r["wxid"]: dict(r) for r in rows}

    def profiles_for_room(self, room_id: str) -> dict[str, dict]:
        """某群成员的档案（联 members 表）。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT p.wxid, p.alias, p.nick_name, p.remark, p.head_md5 "
                "FROM profiles p JOIN members m ON m.wxid = p.wxid "
                "WHERE m.room_id = ?", (room_id,)).fetchall()
        return {r["wxid"]: dict(r) for r in rows}

    def count_room_exits_today(self, room_id: str) -> int:
        """某群今日退群数（群列表徽标用）。"""
        lt = time.localtime()
        day_start = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM events WHERE room_id=? AND ts>=?"
                " AND action IN ('leave','kick','self_leave')",
                (room_id, day_start),
            ).fetchone()
            return int(row["n"]) if row else 0

    def stats(self) -> dict:
        """总览：总数、今日退群、按动作分组、覆盖群数。"""
        lt = time.localtime()
        day_start = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
        week_start = day_start - 6 * 86400
        with self._lock:
            total = self._conn.execute("SELECT COUNT(*) AS n FROM events").fetchone()["n"]
            today_exit = self._conn.execute(
                "SELECT COUNT(*) AS n FROM events WHERE ts>=? AND action IN ('leave','kick','self_leave')",
                (day_start,),
            ).fetchone()["n"]
            today_all = self._conn.execute(
                "SELECT COUNT(*) AS n FROM events WHERE ts>=?", (day_start,)
            ).fetchone()["n"]
            # 昨日同时段对比（趋势百分比用；只统计到昨天同一时刻，避免时间不公平）
            yd_start = day_start - 86400
            yd_end = yd_start + (time.time() - day_start)
            yesterday_exit = self._conn.execute(
                "SELECT COUNT(*) AS n FROM events WHERE ts>=? AND ts<? "
                "AND action IN ('leave','kick','self_leave')",
                (yd_start, yd_end),
            ).fetchone()["n"]
            yesterday_all = self._conn.execute(
                "SELECT COUNT(*) AS n FROM events WHERE ts>=? AND ts<?",
                (yd_start, yd_end),
            ).fetchone()["n"]
            # 今日按动作分组（tabs 上的计数用）
            by_action_today = {
                r["action"]: r["n"]
                for r in self._conn.execute(
                    "SELECT action, COUNT(*) AS n FROM events WHERE ts>=? "
                    "GROUP BY action", (day_start,)
                ).fetchall()
            }
            last_event_ts = self._conn.execute(
                "SELECT MAX(ts) AS t FROM events").fetchone()["t"]
            week_exit = self._conn.execute(
                "SELECT COUNT(*) AS n FROM events WHERE ts>=? AND action IN ('leave','kick','self_leave')",
                (week_start,),
            ).fetchone()["n"]
            by_action = {
                r["action"]: r["n"]
                for r in self._conn.execute(
                    "SELECT action, COUNT(*) AS n FROM events GROUP BY action"
                ).fetchall()
            }
            rooms = self._conn.execute("SELECT COUNT(*) AS n FROM rooms").fetchone()["n"]
            members = self._conn.execute("SELECT COUNT(*) AS n FROM members").fetchone()["n"]
            # 最近 24 小时退群趋势，按小时分桶
            since = time.time() - 24 * 3600
            hourly = self._conn.execute(
                "SELECT CAST((ts - ?) / 3600 AS INTEGER) AS h, COUNT(*) AS n FROM events "
                "WHERE ts>=? AND action IN ('leave','kick','self_leave') GROUP BY h ORDER BY h",
                (since, since),
            ).fetchall()
        return {
            "total": int(total),
            "today_exit": int(today_exit),
            "today_all": int(today_all),
            "yesterday_exit": int(yesterday_exit),
            "yesterday_all": int(yesterday_all),
            "by_action_today": by_action_today,
            "last_event_ts": float(last_event_ts) if last_event_ts else 0.0,
            "week_exit": int(week_exit),
            "by_action": by_action,
            "rooms": int(rooms),
            "members": int(members),
            "hourly": [{"hour": int(r["h"]), "count": int(r["n"])} for r in hourly],
        }

    def room_summaries(self) -> list[dict]:
        """每个群：成员数、24h 退群数、最近事件时间。"""
        since = time.time() - 24 * 3600
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT r.room_id, r.room_name,
                       (SELECT COUNT(*) FROM members m WHERE m.room_id = r.room_id) AS member_count,
                       (SELECT COUNT(*) FROM events e
                          WHERE e.room_id = r.room_id AND e.ts >= ?
                            AND e.action IN ('leave','kick','self_leave')) AS exits_24h,
                       (SELECT MAX(e.ts) FROM events e WHERE e.room_id = r.room_id) AS last_ts
                FROM rooms r
                ORDER BY r.room_name
                """,
                (since,),
            ).fetchall()
        return [
            {
                "room_id": r["room_id"],
                "room_name": r["room_name"] or r["room_id"],
                "member_count": int(r["member_count"] or 0),
                "exits_24h": int(r["exits_24h"] or 0),
                "last_ts": r["last_ts"],
            }
            for r in rows
        ]

    def close(self) -> None:
        with self._lock:
            if self._conn is None:
                return
            try:
                self._conn.commit()
            except Exception:
                pass
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None
