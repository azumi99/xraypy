"""Dashboard summary: period KPIs, backlog actions, MAWB completeness, and access."""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app import dashboard
from app.auth_store import AuthStore
from app.config import DedupConfig, Settings
from app.dashboard import batch_time, mawb_status, photo_batches, summarize
from app.dedup.sqlite_store import SqliteStore
from app.dedup.store import AwbRecord
from app.main import create_app
from app.menu_access import api_allowed
from app.warehouse import warehouse_context

NOW = datetime(2026, 12, 16, 5, 0, tzinfo=UTC)  # 12:00 WIB


def awb(id, mawb, hawb, status="PAIRED", days_ago=0, ceisa="queued", response=None, parcel_id=None):
    return AwbRecord(id=id, awb_number=mawb, batch_id=None, status=status, parcel_id=parcel_id,
                     created_at=NOW - timedelta(days=days_ago), hawb_number=hawb,
                     status_ceisa=ceisa, ceisa_response=response)


def test_batch_time_and_photo_counts():
    assert batch_time("cas/20261216-083000-ab12") == datetime(2026, 12, 16, 8, 30, tzinfo=UTC)
    assert batch_time("manual") is None
    batches = photo_batches([
        "cas/20261215-010000-a/seq_1_top.png", "cas/20261215-010000-a/seq_1_side.png",
        "cas/20261216-010000-b/seq_1_top.png", "cas/20261216-010000-b/crop.png",
    ])
    assert [(batch["batch_id"], batch["photo_count"]) for batch in batches] == [
        ("cas/20261216-010000-b", 1), ("cas/20261215-010000-a", 2),
    ]


def test_mawb_status_follows_manifest_quantities():
    group = {"mawb": "M1", "items": [awb(1, "M1", "H1"), awb(2, "M1", "H1", "WAITING"), awb(3, "M1", "H2")]}
    assert mawb_status(group, {("M1", "H1"): 2, ("M1", "H2"): "1"}) == "INCOMPLETE"
    assert mawb_status(group, {("M1", "H1"): 1, ("M1", "H2"): 1}) == "COMPLETE"
    assert mawb_status(group, {("M1", "H1"): 2}) == "UNAVAILABLE"
    assert mawb_status(group, None) == "UNAVAILABLE"
    assert mawb_status({"mawb": "M1", "items": [awb(4, "M1", None)]}, {}) == "UNAVAILABLE"


def test_summary_splits_period_kpis_from_current_backlog():
    failure = json.dumps({"status": False, "message": "Clearance type not found.", "timestamp": "2026-12-16 10:12:00"})
    items = [
        awb(1, "M1", "H1"),
        awb(2, "M1", "H2", "WAITING", ceisa="matched"),
        awb(3, "M2", "H3", ceisa="SUBMITED", parcel_id=30),
        awb(4, "M3", "H4", "RESCAN", days_ago=1, ceisa="FAILED", response=failure),
        awb(5, "M4", "H5", "REWAITING", days_ago=3),
        awb(6, "M5", "H6", "CANCELLED"),
    ]
    batches = photo_batches(["cas/20261216-010000-a/seq_1_top.png", "cas/20261215-010000-b/seq_1_top.png",
                             "cas/20261215-010000-b/seq_1_side.png"])
    quantities = {("M1", "H1"): 1, ("M1", "H2"): 1, ("M2", "H3"): 1}
    summary = summarize(items, batches, quantities, period="today", now=NOW, oversized_parcel_ids={30})

    assert summary["range"] == {"from": "2026-12-16", "to": "2026-12-16"}
    kpi = summary["kpi"]
    assert (kpi["awb"], kpi["awb_previous"], kpi["paired"], kpi["complete_percent"]) == (3, 1, 2, 67)
    assert (kpi["hawb"], kpi["mawb"]) == (3, 2)
    assert (kpi["waiting"], kpi["xray"], kpi["xray_previous"], kpi["batches"]) == (1, 1, 2, 1)
    assert kpi["oldest_waiting_at"] == NOW.isoformat()
    actions = summary["actions"]
    assert (actions["ceisa_failed"], actions["rescan"], actions["rewaiting"]) == (1, 1, 1)
    assert actions["ceisa_failed_last_at"] == "2026-12-16T03:12:00+00:00"  # 10:12 WIB
    assert (actions["incomplete_mawb"], actions["unavailable_mawb"]) == (1, 0)
    assert summary["funnel"] == {"awb": 3, "paired": 2, "oversized": 1, "ceisa_done": 2, "ceisa_done_submitted": 1,
                                 "ceisa_done_matched": 1, "ceisa_waiting_submit": 0, "ceisa_queued": 1,
                                 "ceisa_failed": 0}
    assert len(summary["trend"]) == 7 and summary["trend"][-1] == {
        "date": "2026-12-16", "waiting": 1, "paired": 2, "paired_queued": 1, "paired_matched": 0,
        "paired_submitted": 1, "paired_failed": 0, "oversized": 1, "xray": 1, "batches": 1,
    }
    kinds = [event["kind"] for event in summary["activity"]]
    assert "ceisa_failed" in kinds and "batch" in kinds
    assert all("M5" not in event["title"] for event in summary["activity"])


def test_activity_names_the_koli_of_a_hawb():
    item = awb(1, "M1", "H1")
    item.part, item.total = 2, 3
    summary = summarize([item], [], {}, period="today", now=NOW)
    assert summary["activity"][0]["title"] == "AWB M1 · HAWB H1 · koli 2/3"


def test_seven_day_period_counts_mawbs_by_their_first_awb():
    items = [awb(1, "M1", "H1", days_ago=8), awb(2, "M1", "H2", "WAITING"), awb(3, "M2", "H3", "WAITING", days_ago=2)]
    summary = summarize(items, [], {("M2", "H3"): 1}, period="7d", now=NOW)
    assert summary["range"] == {"from": "2026-12-10", "to": "2026-12-16"}
    assert summary["kpi"]["awb"] == 2 and summary["kpi"]["awb_previous"] == 1
    assert summary["actions"]["incomplete_mawb"] == 1  # M1 started before the period


def test_dashboard_api_access():
    assert api_allowed("/api/dashboard/summary", "GET", ("/dashboard",))
    assert not api_allowed("/api/dashboard/summary", "GET", ("/awb",))
    assert not api_allowed("/api/dashboard/summary", "POST", ("/dashboard",))


@pytest.fixture
def client(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, jwt_secret="a" * 32, bootstrap_password="admin123",
                        sqlite_path=str(tmp_path / "test.sqlite"), crop_dir=tmp_path / "crops",
                        dedup=DedupConfig(store="sqlite"), live_mirror={"mode": "monitor"})
    app = create_app(settings)
    auth = AuthStore(settings, None)
    asyncio.run(auth.initialize())
    app.state.auth_store = auth
    store = SqliteStore(settings, path=str(tmp_path / "store.sqlite"))
    asyncio.run(store.initialize())
    app.state.store = store
    app.state.warehouse_runtimes = {}
    calls = []

    async def quantities(warehouse, pairs):
        calls.append((warehouse, sorted(pairs)))
        return {("M1", "H1"): 2}

    monkeypatch.setattr(dashboard, "fetch_manifest_quantities", quantities)
    test_client = TestClient(app, base_url="https://testserver")
    test_client.manifest_calls = calls
    test_client.store = store
    yield test_client
    asyncio.run(store.close())
    auth.close()


def test_summary_endpoint_caches_manifest_lookups(client):
    assert client.get("/api/dashboard/summary").status_code == 401
    token = warehouse_context.set("cas")
    try:
        asyncio.run(client.store.insert_awb("M1", None, "H1", 1, 2, machine_id="DEFAULT"))
    finally:
        warehouse_context.reset(token)
    credentials = {"email": "cas@paratekno.com", "password": "admin123"}
    assert client.post("/api/auth/web-login", json=credentials).status_code == 200

    response = client.get("/api/dashboard/summary?period=7d")
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["warehouse"] == "cas" and body["period"] == "7d"
    assert body["kpi"]["awb"] == 1 and body["kpi"]["waiting"] == 1
    assert body["actions"]["incomplete_mawb"] == 1
    assert body["machines"][0]["status"] == "offline" and body["machines"][0]["waiting"] == 1

    client.get("/api/dashboard/summary?period=7d")
    assert client.manifest_calls == [("cas", [("M1", "H1")])]
    assert client.get("/api/dashboard/summary?period=1y").status_code == 422


def test_ceisa_is_done_at_submit_for_cn_and_duty_and_at_match_otherwise():
    assert dashboard.submits_to_ceisa(["CN1"]) and dashboard.submits_to_ceisa(["ON DUTY"])
    assert dashboard.submits_to_ceisa(["on_duty"]) and not dashboard.submits_to_ceisa(["BC23", "UN DUTY"])
    assert all(dashboard.submits_to_ceisa([kind]) for kind in ("CN5", "cn 10", "CN DUTTY"))
    items = [
        awb(1, "M1", "H1", ceisa="matched"),    # CN1: still owes a submit
        awb(2, "M1", "H2", ceisa="matched"),    # BC23: done
        awb(3, "M1", "H3", ceisa="SUBMITED"),   # CN1: done
        awb(4, "M1", "H4", ceisa="FAILED"),
        awb(5, "M1", "H5"),                     # queued
        awb(6, "M1", "H6", ceisa="matched"),    # no clearance type: done at match
    ]
    clearance = {("M1", "H1"): {"CN1"}, ("M1", "H2"): {"BC23"}, ("M1", "H3"): {"CN1"}}
    funnel = summarize(items, [], {}, period="today", now=NOW, clearance=clearance)["funnel"]
    assert {key: funnel[key] for key in funnel if key.startswith("ceisa")} == {
        "ceisa_done": 3, "ceisa_done_submitted": 1, "ceisa_done_matched": 2,
        "ceisa_waiting_submit": 1, "ceisa_queued": 1, "ceisa_failed": 1,
    }
