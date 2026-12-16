import asyncio
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import whatsapp
from app.auth_store import AuthStore
from app.config import DedupConfig, Settings, WhatsAppConfig
from app.main import create_app
from app.whatsapp import (
    MAX_ATTEMPTS,
    LiveTransitions,
    MachineEvent,
    RecipientIn,
    WhatsAppService,
    event_message,
    normalize_phone,
)

FIVE_MINUTES = 300


def wib(hour, minute):
    return datetime(2026, 12, 16, hour, minute, tzinfo=whatsapp.WIB).timestamp()


def test_normalize_phone_accepts_local_and_international_formats():
    assert normalize_phone("0812-3456-7890") == "6281234567890"
    assert normalize_phone("+62 812 3456 7890") == "6281234567890"
    assert normalize_phone("6281234567890") == "6281234567890"
    for invalid in ("", "0812", "abc", "+0812345678"):
        with pytest.raises(ValueError):
            normalize_phone(invalid)


def test_transitions_announce_start_and_stop_without_flapping():
    machines = LiveTransitions(FIVE_MINUTES)
    observe = lambda live, last, now, **kw: machines.observe("cas", "M1", "CAS-XRAY-01", live, last, now, **kw)  # noqa: E731

    # Restart while offline: baseline only, nothing announced.
    assert observe(False, 0, 0, baseline=True) is None
    started = observe(True, 10, 10)
    assert (started.kind, started.at) == ("live_started", 10)
    assert observe(True, 20, 20) is None
    # A short drop and recovery sends nothing.
    assert observe(False, 30, 100) is None
    assert observe(True, 110, 110) is None
    assert observe(False, 120, 120 + FIVE_MINUTES - 1) is None
    stopped = observe(False, 120, 120 + FIVE_MINUTES)
    assert (stopped.kind, stopped.started_at, stopped.last_frame_at) == ("live_stopped", 10, 120)
    assert observe(False, 120, 2000) is None
    assert observe(True, 2010, 2010).kind == "live_started"


def test_transitions_do_not_announce_a_machine_already_live_at_startup():
    machines = LiveTransitions(FIVE_MINUTES)
    assert machines.observe("bgd", "M1", "BGD", True, 5, 5, baseline=True) is None
    assert machines.observe("bgd", "M1", "BGD", True, 15, 15) is None
    stopped = machines.observe("bgd", "M1", "BGD", False, 15, 15 + FIVE_MINUTES)
    assert stopped.kind == "live_stopped" and stopped.started_at is None
    # A machine that never streamed never sends a stop.
    assert machines.observe("bgd", "M2", "BGD-2", False, 0, 0) is None
    assert machines.observe("bgd", "M2", "BGD-2", False, 0, 10_000) is None


def test_event_messages_use_wib_time_and_session_duration():
    started = MachineEvent("live_started", "cas", "M1", "CAS-XRAY-01", wib(7, 58))
    assert event_message(started, "https://xray.example.id/") == (
        "🟢 Live X-ray aktif\nGudang: CAS · Mesin: CAS-XRAY-01\nSejak 07:58 WIB\nhttps://xray.example.id/live"
    )
    stopped = MachineEvent("live_stopped", "bgd", "M1", "BGD-XRAY-01", wib(16, 47),
                           started_at=wib(7, 58), last_frame_at=wib(16, 42))
    assert event_message(stopped) == (
        "🔴 Live X-ray berhenti\nGudang: BGD · Mesin: BGD-XRAY-01\nFrame terakhir 16:42 WIB · aktif 8 jam 44 menit"
    )
    unknown_start = MachineEvent("live_stopped", "bgd", "M1", "B", wib(9, 0), last_frame_at=wib(8, 55))
    assert event_message(unknown_start).endswith("Frame terakhir 08:55 WIB")


def test_recipient_scope_validation():
    assert RecipientIn(phone="0812345678", all_warehouses=True, warehouses=["cas"]).warehouses == []
    assert RecipientIn(phone="0812345678", warehouses=["cas", "bgd", "cas"]).warehouses == ["bgd", "cas"]
    with pytest.raises(ValidationError, match="minimal satu warehouse"):
        RecipientIn(phone="0812345678")
    with pytest.raises(ValidationError, match="Nomor WhatsApp tidak valid"):
        RecipientIn(phone="12", all_warehouses=True)


class FakeRepo:
    def __init__(self, messages=()):
        self.events, self.messages, self.sent, self.errors = [], list(messages), [], []

    async def enqueue_event(self, event, body):
        self.events.append((event.kind, event.warehouse, event.machine_id, body))
        return 2

    async def claim(self, max_age_minutes):
        if not self.messages:
            return None
        message = self.messages.pop(0)
        message["attempts"] += 1
        return message

    async def mark_sent(self, message_id):
        self.sent.append(message_id)

    async def mark_error(self, message_id, error, *, final, retry_seconds=60):
        self.errors.append((message_id, error, final))


class FakeSender:
    def __init__(self, connected=True, fail=None):
        self.state = "connected" if connected else "connecting"
        self.phone = self.error = self.qr = None
        self.fail = fail
        self.delivered = []

    @property
    def connected(self):
        return self.state == "connected"

    async def send(self, phone, body):
        if self.fail:
            raise RuntimeError(self.fail)
        self.delivered.append((phone, body))


def service(repo, sender, now, config=None):
    config = config or WhatsAppConfig(enabled=True, warmup_seconds=60, offline_minutes=5)
    return WhatsAppService(SimpleNamespace(store=object()), config, repo, sender, clock=lambda: now[0])


async def test_watcher_queues_events_from_the_live_monitor_status(monkeypatch):
    live = {("cas", "DEFAULT"): (False, 0), ("bgd", "DEFAULT"): (True, 1)}

    async def machines(store, warehouse):
        return [{"machine_id": "DEFAULT", "name": f"{warehouse.upper()}-XRAY-01"}]

    monkeypatch.setattr(whatsapp, "warehouse_machines", machines)
    monkeypatch.setattr(whatsapp, "machine_live_state", lambda state, warehouse, machine_id: live[warehouse, machine_id])
    now = [1000.0]
    repo = FakeRepo()
    watcher = service(repo, FakeSender(), now)
    assert await watcher.check_live() == 0  # warm-up baseline

    now[0] = 1100
    live["cas", "DEFAULT"] = (True, 1100)
    assert await watcher.check_live() == 2
    assert repo.events[0][:3] == ("live_started", "cas", "DEFAULT")
    assert "Mesin: CAS-XRAY-01" in repo.events[0][3]

    now[0] = 1100 + FIVE_MINUTES + 30
    live["bgd", "DEFAULT"] = (False, 1105)
    await watcher.check_live()
    assert [event[:2] for event in repo.events] == [("live_started", "cas"), ("live_stopped", "bgd")]


async def test_delivery_waits_for_connection_and_retries_failures():
    message = lambda: {"id": 7, "phone": "6281234567890", "body": "hai", "attempts": 0}  # noqa: E731
    repo = FakeRepo([message()])
    now = [0.0]
    assert await service(repo, FakeSender(connected=False), now).send_next() is False
    assert repo.messages  # nothing claimed while WhatsApp is not linked

    sender = FakeSender()
    assert await service(repo, sender, now).send_next() is True
    assert (sender.delivered, repo.sent) == ([("6281234567890", "hai")], [7])
    assert await service(repo, sender, now).send_next() is False

    failing = FakeRepo([message(), {**message(), "attempts": MAX_ATTEMPTS - 1}])
    broken = service(failing, FakeSender(fail="timeout"), now)
    await broken.send_next()
    await broken.send_next()
    assert failing.errors == [(7, "timeout", False), (7, "timeout", True)]


@pytest.fixture
def client(tmp_path):
    settings = Settings(_env_file=None, jwt_secret="a" * 32, bootstrap_password="admin123",
                        admin_email="developer@example.com", admin_password="developer-test-password",
                        sqlite_path=str(tmp_path / "test.sqlite"), crop_dir=tmp_path / "crops",
                        dedup=DedupConfig(store="sqlite"))
    app = create_app(settings)
    store = AuthStore(settings, None)
    asyncio.run(store.initialize())
    app.state.auth_store = store
    yield TestClient(app, base_url="https://testserver")
    store.close()


def login(client, email, password):
    assert client.post("/api/auth/web-login", json={"email": email, "password": password}).status_code == 200


class MemoryRepo:
    def __init__(self):
        self.rows, self.tests = {}, []

    async def create_recipient(self, body, actor):
        if any(row["phone"] == body.phone for row in self.rows.values()):
            return None
        row = {"id": len(self.rows) + 1, **body.model_dump(), "created_by": actor}
        self.rows[row["id"]] = row
        return row

    async def list_recipients(self):
        return list(self.rows.values())

    async def enqueue_test(self, phone, body):
        self.tests.append(phone)
        return 1

    async def summary(self):
        return {"pending": 0, "failed_24h": 0, "sent_24h": 0}


def test_whatsapp_api_is_admin_only(client):
    assert client.get("/api/users/whatsapp/status").status_code == 401
    login(client, "cas@paratekno.com", "admin123")
    assert client.get("/api/users/whatsapp/status").status_code == 403
    assert client.get("/api/users/whatsapp/recipients").status_code == 403
    assert client.get("/cas/whatsapp", follow_redirects=False).headers["location"] == "/cas/dashboard"


def test_whatsapp_api_manages_recipients_for_the_admin(client):
    login(client, "developer@example.com", "developer-test-password")
    assert client.get("/whatsapp", follow_redirects=False).status_code == 200
    status = client.get("/api/users/whatsapp/status").json()
    assert (status["enabled"], status["state"]) == (False, "disabled")
    # SQLite development store: recipients need PostgreSQL.
    assert client.get("/api/users/whatsapp/recipients").status_code == 503
    assert client.post("/api/users/whatsapp/pair", json={"phone": "081234567890"}).status_code == 503

    client.app.state.whatsapp_repo = repo = MemoryRepo()
    created = client.post("/api/users/whatsapp/recipients",
                          json={"phone": "0812-3456-7890", "name": " Supervisor ", "warehouses": ["bgd"], "notify_stop": True})
    assert created.status_code == 201
    assert {key: created.json()[key] for key in ("phone", "name", "warehouses", "created_by")} == {
        "phone": "6281234567890", "name": "Supervisor", "warehouses": ["bgd"], "created_by": "developer@example.com"}
    duplicate = client.post("/api/users/whatsapp/recipients", json={"phone": "+6281234567890", "all_warehouses": True})
    assert duplicate.status_code == 409
    assert client.post("/api/users/whatsapp/recipients", json={"phone": "0812345678"}).status_code == 422
    assert len(client.get("/api/users/whatsapp/recipients").json()) == 1
    assert client.post("/api/users/whatsapp/test", json={"phone": "081234567890"}).status_code == 202
    assert repo.tests == ["6281234567890"]
    assert client.get("/api/users/whatsapp/status").json()["pending"] == 0


@pytest.mark.asyncio
async def test_pair_uses_fresh_socket_even_when_existing_socket_has_qr(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    sender = whatsapp.NeonizeSender(tmp_path / "session.db")
    expired = AsyncMock()
    current = AsyncMock(return_value="test-code")
    sender._client = SimpleNamespace(PairPhone=expired)
    sender.qr = "expired"

    async def restart():
        sender._client = SimpleNamespace(PairPhone=current)
        sender.qr = "fresh"
        sender._connection_ready.set()

    monkeypatch.setattr(sender, "stop", AsyncMock())
    monkeypatch.setattr(sender, "start", restart)
    assert await sender.pair("6281234567890") == "test-code"
    expired.assert_not_awaited()
    sender.stop.assert_awaited_once()
    current.assert_awaited_once()
