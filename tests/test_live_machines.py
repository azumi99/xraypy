"""Live Monitor keeps one stream per X-ray machine of a warehouse."""

import asyncio
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from starlette.websockets import WebSocketDisconnect

from app.auth_store import AuthStore
from app.config import DedupConfig, Settings
from app.dedup.sqlite_store import SqliteStore
from app.main import create_app
from app.warehouse import warehouse_context

JPEG = b"\xff\xd8" + b"frame" + b"\xff\xd9"
TOKEN = {"Authorization": f"Bearer {'p' * 40}"}
ORIGIN = {"origin": "https://testserver"}


@pytest.fixture
def client(tmp_path):
    settings = Settings(_env_file=None, jwt_secret="a" * 32, bootstrap_password="admin123",
                        sqlite_path=str(tmp_path / "test.sqlite"), crop_dir=tmp_path / "crops",
                        dedup=DedupConfig(store="sqlite"), live_mirror={"mode": "monitor"})
    settings.live_mirror.cas_token = SecretStr("p" * 40)
    app = create_app(settings)
    auth = AuthStore(settings, None)
    asyncio.run(auth.initialize())
    app.state.auth_store = auth
    store = SqliteStore(settings, path=str(tmp_path / "store.sqlite"))
    asyncio.run(store.initialize())
    config = settings.xray_machine.model_dump_json(by_alias=True)
    assert asyncio.run(store.write_xray_machine("cas", "M2", "CAS-XRAY-02", config, create=True))
    app.state.store = store
    app.state.warehouse_runtimes = {}
    yield TestClient(app, base_url="https://testserver")
    asyncio.run(store.close())
    auth.close()


def _publish(client, path):
    return client.websocket_connect(f"/api/live-monitor/frames/publish/{path}", headers=TOKEN)


def _send(ws, frame=JPEG):
    ws.send_bytes(frame)
    assert ws.receive_text() == "ok"


def _login(client):
    credentials = {"email": "cas@paratekno.com", "password": "admin123"}
    assert client.post("/api/auth/web-login", json=credentials).status_code == 200


def _watch(client, path):
    # The test client does not attach secure session cookies to WebSocket requests.
    cookie = "; ".join(f"{name}={value}" for name, value in client.cookies.items())
    return client.websocket_connect(f"/api/live-monitor/frames/watch/{path}", headers={**ORIGIN, "cookie": cookie})


def test_machines_stream_independently_and_report_status(client):
    _login(client)
    with _publish(client, "cas/M2/top") as publisher:
        _send(publisher)
        with _watch(client, "M2/top") as viewer:
            assert viewer.receive_bytes() == JPEG
            viewer.send_text("ok")
        with _watch(client, "DEFAULT/top") as viewer:
            assert viewer.receive_bytes() == b""  # the built-in machine is not streaming
            viewer.send_text("ok")
        status = client.get("/api/live-monitor/machines").json()
        assert status["warehouse"] == "cas"
        by_id = {item["machine_id"]: item for item in status["items"]}
        assert by_id["M2"]["status"] == "live" and by_id["M2"]["last_frame_at"]
        assert by_id["DEFAULT"]["status"] == "offline"


def test_queue_counts_follow_machine_queues(client):
    store = client.app.state.store
    token = warehouse_context.set("cas")
    try:
        asyncio.run(store.insert_awb("A-1", machine_id="M2"))
        asyncio.run(store.insert_awb("A-2", machine_id="M2"))
        asyncio.run(store.insert_awb("OLD"))
    finally:
        warehouse_context.reset(token)
    _login(client)
    items = {item["machine_id"]: item for item in client.get("/api/live-monitor/machines").json()["items"]}
    assert items["M2"]["waiting"] == 2 and items["DEFAULT"]["waiting"] == 0
    assert items["M2"]["waiting_unassigned"] == 1


def test_second_publisher_for_a_streaming_machine_is_rejected(client):
    with _publish(client, "cas/M2/top") as first:
        _send(first)
        with pytest.raises(WebSocketDisconnect) as rejected:
            with _publish(client, "cas/M2/top") as second:
                second.receive_text()
        assert rejected.value.code == 4409
        _send(first)  # the original host keeps streaming


def test_unknown_machine_and_bad_token_are_rejected(client):
    with pytest.raises(WebSocketDisconnect) as unknown:
        with _publish(client, "cas/NOPE/top") as ws:
            ws.receive_text()
    assert unknown.value.code == 4404
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/api/live-monitor/frames/publish/bgd/M2/top", headers=TOKEN) as ws:
            ws.receive_text()


def test_legacy_routes_map_to_the_builtin_machine(client):
    _login(client)
    with _publish(client, "cas/side") as publisher:
        _send(publisher)
        with _watch(client, "side") as viewer:
            assert viewer.receive_bytes() == JPEG
            viewer.send_text("ok")
        items = {item["machine_id"]: item for item in client.get("/api/live-monitor/machines").json()["items"]}
        assert items["DEFAULT"]["status"] == "live"


def test_machine_status_requires_live_access(client):
    assert client.get("/api/live-monitor/machines").status_code == 401


def test_publisher_uses_its_machine_endpoint():
    from app.live_publisher import LivePublisher

    pipeline = SimpleNamespace(latest_annotated=lambda: None, latest_annotated_side=lambda: None)
    assert LivePublisher(None, "cas", pipeline, machine_id="M2").machine_id == "M2"
    assert LivePublisher(None, "cas", pipeline).machine_id == "DEFAULT"


async def test_machine_status_watcher_publishes_transitions():
    from app.events import EventBus
    from app.live import LiveResources
    from app.live_monitor import Preview, watch_machine_status

    bus = EventBus()
    queue = bus.subscribe()
    preview = Preview()
    state = SimpleNamespace(live_previews={("cas", "M2", "top"): preview},
                            warehouse_runtimes={"cas": LiveResources(None, bus, None)})
    app = SimpleNamespace(state=state)
    task = asyncio.create_task(watch_machine_status(app, interval=0.01))
    try:
        preview.update(JPEG)
        assert await asyncio.wait_for(queue.get(), 1) == {"type": "machine.status", "machine_id": "M2", "status": "live"}
        preview.received_at -= 60  # frames stopped arriving
        assert await asyncio.wait_for(queue.get(), 1) == {"type": "machine.status", "machine_id": "M2", "status": "offline"}
        await asyncio.sleep(0.05)
        assert queue.empty()  # no repeats while nothing changes
    finally:
        task.cancel()
