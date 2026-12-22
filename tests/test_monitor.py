"""监控逻辑集成测试：用假微信客户端验证 diff / 绑定 wxid / 去抖。"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pytest  # noqa: E402

from wxmon.config import AppConfig, MonitorConfig, NotifyConfig, StorageConfig  # noqa: E402
from wxmon.models import JOIN, KICK, LEAVE, SystemEvent  # noqa: E402
from wxmon.monitor import Monitor  # noqa: E402


class FakeWx:
    """可以随意改成员列表的假客户端。"""

    def __init__(self):
        self.members: dict[str, dict[str, str]] = {}
        self.self_wxid = "wxid_self"
        self.fail = False
        self.join_notices: dict = {}
        self.admins: list = []
        self.active_senders: dict = {}

    def get_members(self, roomid, retries=3):
        if self.fail:
            return {}
        return dict(self.members.get(roomid, {}))

    def find_join_notice(self, room_id, name, since=None):
        return self.join_notices.get((room_id, name))

    def last_message_ts(self, room_id, wxid, scan=3000):
        return getattr(self, "last_msg", {}).get((room_id, wxid))

    def room_admins(self, room_id):
        return list(self.admins)

    def senders_between(self, room_id, since, until):
        return dict(self.active_senders)


ROOM = "111@chatroom"


@pytest.fixture()
def mon(tmp_path):
    cfg = AppConfig(
        monitor=MonitorConfig(
            rooms=[ROOM], poll_interval=0, settle_delay=0,
            dedup_window=120, only_exit=True,
        ),
        notify=NotifyConfig(channels=[], retries=0),
        storage=StorageConfig(db=str(tmp_path / "t.db")),
        base_dir=tmp_path,
    )
    m = Monitor(cfg)
    m.wx = FakeWx()
    m.rooms = {ROOM: "测试群"}
    m.store.upsert_room(ROOM, "测试群")
    yield m
    m.store.close()


@pytest.fixture()
def mon_all(tmp_path):
    """only_exit=False 的监控实例：入群事件才不会被过滤掉。"""
    cfg = AppConfig(
        monitor=MonitorConfig(
            rooms=[ROOM], poll_interval=0, settle_delay=0,
            dedup_window=120, only_exit=False,
        ),
        notify=NotifyConfig(channels=[], retries=0),
        storage=StorageConfig(db=str(tmp_path / "ta.db")),
        base_dir=tmp_path,
    )
    m = Monitor(cfg)
    m.wx = FakeWx()
    m.rooms = {ROOM: "测试群"}
    m.store.upsert_room(ROOM, "测试群")
    yield m
    m.store.close()


def test_baseline_silent(mon):
    mon.wx.members[ROOM] = {"wxid_a": "张三", "wxid_b": "李四"}
    assert mon.poll_once() == 0          # 首次只建基线，不发告警
    assert mon.store.load_members(ROOM) == {"wxid_a": "张三", "wxid_b": "李四"}
    assert len(mon.store.recent_events()) == 0


def test_poll_detects_leave(mon):
    mon.wx.members[ROOM] = {"wxid_a": "张三", "wxid_b": "李四"}
    mon.poll_once()
    mon.wx.members[ROOM] = {"wxid_a": "张三"}
    assert mon.poll_once() == 1
    evs = mon.store.recent_events()
    assert len(evs) == 1
    assert evs[0]["action"] == LEAVE
    assert evs[0]["wxid"] == "wxid_b"
    assert evs[0]["name"] == "李四"
    assert evs[0]["source"] == "poll"
    # 轮询只能知道「发现少了一个人」，时间是检测时刻，不是发生时刻
    assert evs[0]["ts_exact"] == 0


def test_poll_leave_records_activity_gap(mon):
    """退出前几分钟还在发言 → 写一条「疑似被移出」旁证；不篡改 action。"""
    mon.wx.members[ROOM] = {"wxid_a": "张三", "wxid_b": "李四"}
    mon.poll_once()
    mon.wx.members[ROOM] = {"wxid_a": "张三"}
    mon.wx.last_msg = {(ROOM, "wxid_b"): time.time() - 120}   # 2 分钟前还在说话
    assert mon.poll_once() == 1
    ev = mon.store.recent_events()[0]
    assert ev["action"] == LEAVE
    assert ev["note"] and "疑似被移出" in ev["note"]


def test_poll_leave_quiet_member_note(mon):
    """退出前几小时没发言 → 更像主动退群。"""
    mon.wx.members[ROOM] = {"wxid_a": "张三", "wxid_b": "李四"}
    mon.poll_once()
    mon.wx.members[ROOM] = {"wxid_a": "张三"}
    mon.wx.last_msg = {(ROOM, "wxid_b"): time.time() - 3 * 3600}
    mon.poll_once()
    ev = mon.store.recent_events()[0]
    assert ev["note"] and "更像主动退群" in ev["note"]


def test_poll_leave_guesses_kick_operator(mon):
    """退出窗口内只有某管理员发言 → 线索里给出疑似操作人（排除自己）。"""
    mon.wx.members[ROOM] = {"wxid_a": "张三", "wxid_b": "李四"}
    mon.poll_once()
    mon.wx.members[ROOM] = {"wxid_a": "张三"}
    now = time.time()
    mon.wx.last_msg = {(ROOM, "wxid_b"): now - 180}
    mon.wx.admins = [
        {"wxid": "wxid_self", "name": "我自己", "role": "admin"},
        {"wxid": "wxid_admin", "name": "管理员A", "role": "admin"},
        {"wxid": "wxid_owner", "name": "群主", "role": "owner"},
    ]
    mon.wx.active_senders = {"wxid_self": now - 30, "wxid_admin": now - 60}
    mon.poll_once()
    ev = mon.store.recent_events()[0]
    assert "疑似被移出" in ev["note"]
    assert "疑似操作人：管理员A" in ev["note"]
    assert "我自己" not in ev["note"]


def test_parse_chatroom_members_flags():
    """chat_room.ext_buffer protobuf：owner=0x19，admin 带 0x800 位。"""
    from wxmon.wxclient_v4 import _parse_chatroom_members

    def varint(n):
        out = b""
        while True:
            b = n & 0x7F
            n >>= 7
            out += bytes([b | (0x80 if n else 0)])
            if not n:
                return out

    def fb(num, data):
        return varint((num << 3) | 2) + varint(len(data)) + data

    def fv(num, val):
        return varint(num << 3) + varint(val)

    def member(wxid, name, flags):
        return fb(1, wxid.encode()) + fb(2, name.encode()) + fv(3, flags)

    raw = (fb(1, member("wxid_owner", "群主", 0x19))
           + fb(1, member("wxid_admin", "管理员", 0x811))
           + fb(1, member("wxid_plain", "普通成员", 0x01)))
    ms = _parse_chatroom_members(raw)
    assert [m["wxid"] for m in ms] == ["wxid_owner", "wxid_admin", "wxid_plain"]
    assert ms[0]["flags"] == 0x19 and not (ms[0]["flags"] & 0x800)
    assert ms[1]["flags"] & 0x800
    assert ms[2]["name"] == "普通成员"


def test_event_time_is_exact(mon):
    """系统消息触发的事件带消息真实时间，应该是精确时间（ts_exact=1）。"""
    mon.wx.members[ROOM] = {"wxid_a": "张三", "wxid_b": "李四"}
    mon.poll_once()
    mon.wx.members[ROOM] = {"wxid_a": "张三"}
    mon._handle_member_event(
        ROOM, SystemEvent(action=LEAVE, name="李四", raw='"李四"退出了群聊'))
    evs = mon.store.recent_events()
    assert evs[0]["ts_exact"] == 1


def test_poll_dedup(mon):
    mon.wx.members[ROOM] = {"wxid_a": "张三", "wxid_b": "李四"}
    mon.poll_once()
    mon.wx.members[ROOM] = {"wxid_a": "张三"}
    mon.poll_once()
    # 名单没再变化，不会重复上报
    assert mon.poll_once() == 0
    assert len(mon.store.recent_events()) == 1


def test_event_binds_wxid(mon):
    mon.wx.members[ROOM] = {"wxid_a": "张三", "wxid_b": "李四"}
    mon.poll_once()
    mon.wx.members[ROOM] = {"wxid_a": "张三"}
    mon._handle_member_event(ROOM, SystemEvent(action=LEAVE, name="李四", raw='"李四"退出了群聊'))
    evs = mon.store.recent_events()
    assert len(evs) == 1
    assert evs[0]["wxid"] == "wxid_b"
    assert evs[0]["resolved"] == 1


def test_kick_event(mon):
    mon.wx.members[ROOM] = {"wxid_a": "张三", "wxid_b": "李四"}
    mon.poll_once()
    mon.wx.members[ROOM] = {"wxid_a": "张三"}
    mon._handle_member_event(
        ROOM, SystemEvent(action=KICK, name="李四", operator="群主", raw='"群主"将"李四"移出了群聊')
    )
    evs = mon.store.recent_events()
    assert evs[0]["action"] == KICK
    assert evs[0]["operator"] == "群主"


def test_poll_join_backfills_notice(mon_all):
    """轮询发现入群时，回查系统消息拿真实时间和邀请人。

    入群和退群不对称：微信存「X 邀请 Y 加入了群聊」，所以入群的真实时间
    和邀请人都能捞回来；退群没有这类消息，只能停留在检测时间。
    """
    mon_all.wx.members[ROOM] = {"wxid_a": "张三"}
    mon_all.poll_once()
    real_ts = 1700000000.0
    mon_all.wx.join_notices[(ROOM, "李四")] = {"ts": real_ts, "operator": "王五"}
    mon_all.wx.members[ROOM] = {"wxid_a": "张三", "wxid_b": "李四"}
    assert mon_all.poll_once() == 1
    evs = mon_all.store.recent_events()
    assert len(evs) == 1
    assert evs[0]["action"] == JOIN
    assert evs[0]["operator"] == "王五"
    assert abs(evs[0]["ts"] - real_ts) < 1
    assert evs[0]["ts_exact"] == 1


def test_poll_join_without_notice_falls_back(mon_all):
    """回查不到入群消息：保持检测时间语义，不编造。"""
    mon_all.wx.members[ROOM] = {"wxid_a": "张三"}
    mon_all.poll_once()
    before = mon_all.store.recent_events()
    assert len(before) == 0
    mon_all.wx.members[ROOM] = {"wxid_a": "张三", "wxid_b": "李四"}
    assert mon_all.poll_once() == 1
    evs = mon_all.store.recent_events()
    assert evs[0]["action"] == JOIN
    assert evs[0]["operator"] is None
    assert evs[0]["ts_exact"] == 0


def test_members_unavailable_no_false_positive(mon):
    """拉不到成员列表时，不能把全群当成退群。"""
    mon.wx.members[ROOM] = {"wxid_a": "张三", "wxid_b": "李四"}
    mon.poll_once()
    mon.wx.fail = True
    assert mon.poll_once() == 0
    assert mon.store.load_members(ROOM) == {"wxid_a": "张三", "wxid_b": "李四"}


def test_ignore_wxids(mon):
    mon.cfg.monitor.ignore_wxids = ["wxid_self"]
    mon.wx.members[ROOM] = {"wxid_a": "张三", "wxid_self": "我"}
    mon.poll_once()
    mon.wx.members[ROOM] = {"wxid_a": "张三"}
    assert mon.poll_once() == 0
    assert len(mon.store.recent_events()) == 0
