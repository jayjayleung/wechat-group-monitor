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
