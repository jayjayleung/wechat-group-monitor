"""演示模式：假的微信客户端，无需安装微信即可预览 UI 与完整链路。"""
from __future__ import annotations

import itertools
import queue
import random
import threading
import time
from typing import Optional

DEMO_ROOMS = [
    ("示例技术群", 128),
    ("产品内测群", 64),
    ("客户支持群", 47),
    ("公司全员群", 213),
]

SURNAMES = "赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜"
GIVEN = ["小明", "思远", "子墨", "雨欣", "浩然", "梓涵", "宇轩", "一诺",
         "欣怡", "俊杰", "晨曦", "若曦", "嘉豪", "诗涵", "天佑", "语嫣"]
TAGS = ["", "", "", "-运营", "-研发", "-测试", "-外包", "(休息)", "_2"]

_counter = itertools.count(1)


def make_name() -> str:
    return f"{random.choice(SURNAMES)}{random.choice(GIVEN)}{random.choice(TAGS)}"


class FakeMsg:
    __slots__ = ("type", "roomid", "content", "sender", "id")

    def __init__(self, roomid: str, content: str, mtype: int = 10000,
                 sender: str = "", mid: int = 0):
        self.type = mtype
        self.roomid = roomid
        self.content = content
        self.sender = sender
        self.id = mid

    def __repr__(self) -> str:
        return f"FakeMsg({self.roomid!r}, {self.content!r})"


class DemoWx:
    """与 WxClient 同接口的假实现：定时随机产生退群 / 被踢 / 进群。"""

    def __init__(self, tick_range: tuple[float, float] = (8.0, 20.0)):
        self.self_wxid = "wxid_demo_self"
        self._tick_range = tick_range
        self._lock = threading.RLock()
        self._q: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._rooms: dict[str, str] = {}
        self._members: dict[str, dict[str, str]] = {}
        self._seed()

    # ---------------- 初始化 ----------------
    def _seed(self) -> None:
        for i, (name, size) in enumerate(DEMO_ROOMS, start=1):
            rid = f"demo{i}@chatroom"
            self._rooms[rid] = name
            members = {}
            for _ in range(size):
                n = next(_counter)
                members[f"wxid_demo{i}_{n:04d}"] = make_name()
            self._members[rid] = members

    # ---------------- WxClient 接口 ----------------
    def connect(self, retries: int = 3) -> None:
        return None

    def is_login(self) -> bool:
        return True

    def cleanup(self) -> None:
        self.stop_msg_stream()

    def list_rooms(self, force: bool = False, ttl: float = 30.0) -> dict[str, str]:
        """演示群列表。

        force/ttl 只是为了与实盘客户端（带缓存）签名一致 ——
        /api/discover 会传 force=1 强制重扫，演示端无需缓存直接返回。
        """
        with self._lock:
            return dict(self._rooms)

    def match_rooms(self, wanted: list[str]) -> dict[str, str]:
        rooms = self.list_rooms()
        if not wanted:
            return rooms
        out = {}
        for key in wanted:
            key = (key or "").strip()
            if key in rooms:
                out[key] = rooms[key]
            else:
                for rid, name in rooms.items():
                    if name == key:
                        out[rid] = name
        return out

    def resolve_room_name(self, roomid: str) -> str:
        return self._rooms.get(roomid, roomid)

    def get_members(self, roomid: str, retries: int = 3) -> dict[str, str]:
        with self._lock:
            return dict(self._members.get(roomid, {}))

    def start_msg_stream(self, rooms=None) -> bool:
        self._stop.clear()
        self._thread = threading.Thread(target=self._ticker, name="demo-ticker", daemon=True)
        self._thread.start()
        return True

    def running(self) -> bool:
        return not self._stop.is_set()

    def get_msg(self) -> Optional[FakeMsg]:
        try:
            return self._q.get(timeout=0.5)
        except queue.Empty:
            return None

    def stop_msg_stream(self) -> None:
        self._stop.set()

    # ---------------- 造事件 ----------------
    def _ticker(self) -> None:
        while not self._stop.is_set():
            delay = random.uniform(*self._tick_range)
            if self._stop.wait(delay):
                return
            try:
                self._tick()
            except Exception:
                pass

    def _tick(self) -> None:
        with self._lock:
            if not self._rooms:
                return
            rid = random.choice(list(self._rooms))
            members = self._members.get(rid) or {}
            if len(members) < 3:
                return
            roll = random.random()
            if roll < 0.55:                       # 主动退群
                wxid = random.choice(list(members))
                name = members.pop(wxid)
                content = f'"{name}"退出了群聊'
            elif roll < 0.8:                      # 被踢
                wxid = random.choice(list(members))
                name = members.pop(wxid)
                if random.random() < 0.5:
                    content = f'你将"{name}"移出了群聊'
                else:
                    content = f'"{self._nick(rid)}"将"{name}"移出了群聊'
            else:                                 # 进群
                wxid = f"wxid_demo_new_{next(_counter):04d}"
                name = make_name()
                members[wxid] = name
                content = f'"{name}"通过扫描"你"分享的二维码加入群聊'
            self._members[rid] = members

        self._q.put(FakeMsg(rid, content))

    def _nick(self, rid: str) -> str:
        members = self._members.get(rid) or {}
        if not members:
            return "群主"
        return next(iter(members.values()))

    def room_owner(self, room_id: str) -> dict:
        """demo 用：把群里第一个人当群主，让「操作人参考」在演示里也有内容。"""
        members = self._members.get(room_id) or {}
        if not members:
            return {"wxid": "", "name": ""}
        wxid, name = next(iter(members.items()))
        return {"wxid": wxid, "name": name}


def seed_history(store, hours: int = 24, count: int = 36) -> None:
    """给 demo 模式预置一批历史事件，让 UI 一打开就有内容。"""
    from .models import MemberEvent, LEAVE, KICK, JOIN

    now = time.time()
    rooms = store.all_room_ids()
    if not rooms:
        return
    actions = [(LEAVE, 0.55), (KICK, 0.28), (JOIN, 0.17)]
    pool = [a for a, w in actions]
    weights = [w for _, w in actions]

    for _ in range(count):
        rid = random.choice(rooms)
        room_name = store.get_room_name(rid) or rid
        action = random.choices(pool, weights=weights, k=1)[0]
        members = store.load_members(rid)
        wxid = f"wxid_hist_{next(_counter):04d}"
        name = make_name()
        if members and action != JOIN:
            wxid = random.choice(list(members))
            name = members[wxid]
        # 演示数据也要符合真实来源语义：poll 来源是成员比对发现的，
        # 时间只能是检测时刻（ts_exact=0），且拿不到操作人。
        source = "poll" if random.random() < 0.35 else "event"
        approx = source == "poll"
        ev = MemberEvent(
            ts=now - random.uniform(0, hours * 3600),
            room_id=rid, room_name=room_name, action=action,
            wxid=wxid, name=name,
            operator=("群主" if (action == KICK and not approx
                                 and random.random() < 0.6) else None),
            source=source,
            resolved=True,
            ts_exact=0 if approx else 1,
        )
        store.record_event(ev)
