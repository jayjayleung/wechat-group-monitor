"""Web 控制台接口测试（demo 模式，不需要微信）。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from wxmon.config import AppConfig, MonitorConfig, NotifyConfig, StorageConfig  # noqa: E402
from wxmon.web.app import create_app  # noqa: E402


@pytest.fixture()
def client(tmp_path):
    cfg = AppConfig(
        monitor=MonitorConfig(rooms=[], poll_interval=0, settle_delay=0,
                              dedup_window=60, only_exit=False),
        notify=NotifyConfig(channels=[], retries=0),
        storage=StorageConfig(db=str(tmp_path / "web.db")),
        base_dir=tmp_path,
    )
    app = create_app(cfg, demo=True)
    with TestClient(app) as c:
        yield c


def test_index_served(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "群聊守护" in r.text
    assert "/app.js" in r.text


def test_static_assets(client):
    assert client.get("/style.css").status_code == 200
    assert client.get("/app.js").status_code == 200


def test_status(client):
    r = client.get("/api/status")
    assert r.status_code == 200
    s = r.json()
    assert s["demo"] is True
    assert s["running"] is True
    assert s["login"] is True
    assert len(s["rooms"]) == 4
    assert "stats" in s and s["stats"]["rooms"] == 4


def test_rooms(client):
    rooms = client.get("/api/rooms").json()
    assert len(rooms) == 4
    assert all(r["member_count"] > 0 for r in rooms)
    assert all("room_id" in r and "room_name" in r for r in rooms)


def test_events_seeded(client):
    data = client.get("/api/events?limit=10").json()
    assert data["total"] >= 30          # demo 预置历史
    assert len(data["events"]) == 10
    ev = data["events"][0]
    for k in ("ts", "room_id", "room_name", "action", "name", "source"):
        assert k in ev


def test_events_filter_by_action(client):
    data = client.get("/api/events?action=kick").json()
    assert all(e["action"] == "kick" for e in data["events"])


def test_events_filter_by_room(client):
    rooms = client.get("/api/rooms").json()
    rid = rooms[0]["room_id"]
    data = client.get(f"/api/events?room={rid}").json()
    assert all(e["room_id"] == rid for e in data["events"])


def test_events_search(client):
    data = client.get("/api/events?q=wxid_").json()
    assert data["total"] > 0


def test_members(client):
    rid = client.get("/api/rooms").json()[0]["room_id"]
    data = client.get(f"/api/rooms/{rid}/members").json()
    assert data["total"] > 0
    assert len(data["members"]) == data["total"]
    assert "wxid" in data["members"][0]


def test_refresh(client):
    r = client.post("/api/refresh")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_notify_toggle(client):
    r = client.post("/api/notify", json={"enabled": False})
    assert r.json()["enabled"] is False
    assert client.get("/api/status").json()["notify_enabled"] is False
    r = client.post("/api/notify", json={"enabled": True})
    assert r.json()["enabled"] is True


def test_discover(client):
    data = client.get("/api/discover").json()
    assert len(data["rooms"]) == 4
    assert all(r["watched"] for r in data["rooms"])


def test_set_rooms(client):
    rooms = client.get("/api/discover").json()["rooms"]
    keep = rooms[0]["room_id"]
    r = client.post("/api/rooms", json={"room_ids": [keep]})
    assert r.status_code == 200
    assert r.json()["watched"] == 1
    assert len(client.get("/api/status").json()["rooms"]) == 1


def test_set_rooms_rejects_empty(client):
    r = client.post("/api/rooms", json={"room_ids": []})
    assert r.status_code == 400


def test_health(client):
    data = client.get("/api/health").json()
    assert data["ok"] is True
    assert "subscribers" in data


def test_reconnect_demo(client):
    """demo 模式的重连接口：直接返回成功，不碰真实客户端。"""
    r = client.get("/api/reconnect")
    assert r.status_code == 200
    d = r.json()
    assert d["ok"] is True
    assert d["demo"] is True
    assert d["now_login"] is True


def test_room_owner_demo(client):
    """群主接口：补报/轮询拿不到操作人时，前端拿它当候选参考。"""
    rid = client.get("/api/rooms").json()[0]["room_id"]
    d = client.get("/api/room-owner?room_id=" + rid).json()
    assert d["room_id"] == rid
    assert d["name"]                       # demo 里把群里第一个人当群主


def test_room_owner_unknown_room(client):
    """不存在的群不该抛错，返回空即可。"""
    d = client.get("/api/room-owner?room_id=不存在@chatroom").json()
    assert d["wxid"] == ""
    assert d["name"] == ""


def test_events_expose_ts_exact(client):
    """事件必须带 ts_exact 字段：前端靠它区分「发生时间 / 检测时间」。"""
    ev = client.get("/api/events?limit=5").json()["events"]
    assert ev
    assert all("ts_exact" in e for e in ev)


def test_autostart_status(client):
    """开机自启状态：只查不写，应该是 bool。"""
    d = client.get("/api/autostart").json()
    assert isinstance(d["enabled"], bool)


def test_status_has_system_theme_and_version(client):
    """状态接口要带系统主题（跟随系统用）和版本号（关于页显示）。"""
    s = client.get("/api/status").json()
    assert s["system_theme"] in ("light", "dark")
    assert s["version"]


def test_autostart_toggle_demo_does_not_touch_registry(client):
    """demo 下切换自启不能真的写注册表，只回显前端想要的状态。"""
    from wxmon.autostart import get_autostart

    before = get_autostart()
    r1 = client.get("/api/autostart?on=1").json()
    assert r1["ok"] is True and r1["enabled"] is True
    r0 = client.get("/api/autostart?on=0").json()
    assert r0["ok"] is True and r0["enabled"] is False
    assert get_autostart() == before      # 演示切换没有污染真实注册表



def test_reconnect_real(monkeypatch, tmp_path):
    """非 demo 的重连：清缓存 → 重连 → 重启消息流，全链路。"""
    from wxmon.web.app import create_app

    cfg = AppConfig(
        monitor=MonitorConfig(rooms=[], poll_interval=0, settle_delay=0,
                              dedup_window=60, only_exit=False),
        notify=NotifyConfig(channels=[], retries=0),
        storage=StorageConfig(db=str(tmp_path / "web-real.db")),
        base_dir=tmp_path,
    )

    calls = []

    class FakeWx:
        login_state = False

        def cleanup(self):
            calls.append("cleanup")

        def is_login(self):
            return self.login_state

        def connect(self, retries=1):
            calls.append(f"connect({retries})")
            self.login_state = True     # 重连成功后登录

        def stop_msg_stream(self):
            calls.append("stop_stream")

        def start_msg_stream(self, rooms=None):
            calls.append(f"start_stream({len(rooms)})")

    app = create_app(cfg, demo=False)
    # 让 Monitor 使用我们的假客户端，不碰真实的 wcferry
    from wxmon.web import app as _wapp
    _orig = _wapp.create_app
    def _patched(c, demo=False):
        a = _orig(c, demo=demo)
        mon = a.state.monitor
        fake = FakeWx()
        mon.wx = fake
        fake.login_state = False
        a.state._fake = fake
        return a
    monkeypatch.setattr(_wapp, "create_app", _patched)

    # 补齐 Monitor 启动所需方法（list_rooms 返回 dict 保持 rooms 结构一致）
    _app = _patched(cfg, demo=False)
    fake = _app.state._fake
    fake.login_state = False
    calls = []
    fake.match_rooms = lambda names: {n: n for n in names}
    fake.list_rooms = lambda: {}           # dict，与 self.rooms 类型一致
    fake.get_members = lambda r: []
    fake.poll_interval = 0

    with TestClient(_app) as c:
        r = c.get("/api/reconnect")
        assert r.status_code == 200
        d = r.json()
        assert d["ok"] is True
        assert d["was_login"] is False   # 重连前未登录
        assert d["now_login"] is True     # 重连后已登录
    # 核心链路：cleanup → connect → stop_stream → start_stream
    for c_ in ("cleanup", "connect(2)", "stop_stream"):
        assert c_ in calls, f"{c_} 未出现在 {calls}"
    assert "start_stream(0)" in calls      # 无 rooms 时传 0 个


def test_hub_broadcast():
    """SSE 中枢：跨线程发布要能送达所有订阅者。"""
    import asyncio
    from wxmon.web.hub import EventHub

    hub = EventHub()
    received = []

    async def scenario():
        hub.bind_loop(asyncio.get_running_loop())
        q1 = hub.subscribe()
        q2 = hub.subscribe()
        hub.publish({"kind": "event", "event": {"name": "张三"}})
        await asyncio.sleep(0.05)
        received.append(await q1.get())
        received.append(await q2.get())
        hub.unsubscribe(q1)
        hub.unsubscribe(q2)
        assert hub.subscribers == 0

    asyncio.run(scenario())
    assert len(received) == 2
    assert all(r["event"]["name"] == "张三" for r in received)


def test_hub_drops_for_slow_client():
    """队列满时丢最旧的，不能让发布方阻塞。"""
    import asyncio
    from wxmon.web.hub import EventHub

    hub = EventHub(max_queue=2)

    async def scenario():
        hub.bind_loop(asyncio.get_running_loop())
        q = hub.subscribe()
        for i in range(5):
            hub.publish({"kind": "event", "n": i})
        await asyncio.sleep(0.05)
        items = []
        while not q.empty():
            items.append(await q.get())
        return items

    items = asyncio.run(scenario())
    assert len(items) == 2
    assert items[-1]["n"] == 4          # 最新的一条必须还在
