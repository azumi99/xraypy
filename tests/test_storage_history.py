from datetime import UTC, date, datetime, timedelta
from unittest.mock import MagicMock

import numpy as np
import pytest

from app.awb import storage_history
from app.awb.storage_history import StorageHistoryRecorder
from app.warehouse import warehouse_context


@pytest.fixture
def history(monkeypatch):
    """Recorder dependencies: manifest quantities, inserted entries and an adjustable clock."""
    state = MagicMock(quantities={}, inserted=[], clock=1000.0)

    async def quantities(_warehouse, pairs):
        state.asked = pairs
        return None if state.quantities is None else {p: q for p, q in state.quantities.items() if p in pairs}

    def insert(warehouse, entries):
        state.inserted += [(warehouse, *entry) for entry in entries]
        return len(entries), 0

    monkeypatch.setattr(storage_history, "fetch_manifest_quantities", quantities)
    monkeypatch.setattr(storage_history, "_record", insert)
    monkeypatch.setattr(storage_history.time, "monotonic", lambda: state.clock)
    return state


async def scan(store, shape, track, mawb="M1", hawb="H1"):
    await store.insert_awb(mawb, "batch", hawb, track, 2)
    await store.finalize_new(
        batch_id="batch", track_id=track, embedding=np.ones(64, dtype=np.float32), model_name="m",
        model_version="v", shape=shape, crop_ref="photo.png", sim_score=None, require_awb=True,
    )


@pytest.mark.parametrize("warehouse", ["cas", "bgd"])
async def test_hawb_is_recorded_once_when_its_last_koli_is_captured(store, shape, history, warehouse):
    history.quantities = {("M1", "H1"): "2"}
    recorder = StorageHistoryRecorder(store)
    token = warehouse_context.set(warehouse)
    try:
        await scan(store, shape, 1)
        assert await recorder.check(warehouse) == (0, 0) and history.inserted == []
        await scan(store, shape, 2)
        assert await recorder.check(warehouse) == (1, 0)
        assert await recorder.check(warehouse) == (0, 0)
        history.clock += 10_000
        assert await recorder.check(warehouse) == (0, 0)
        rows = await store.xray_captured_hawbs(datetime(2026, 1, 1, tzinfo=UTC))
        assert await store.xray_captured_hawbs(datetime.now(UTC) + timedelta(minutes=1)) == []
    finally:
        warehouse_context.reset(token)
    (entry,) = history.inserted
    assert entry == (warehouse, "M1", "H1", rows[0]["last_captured"])
    assert await recorder.check("bgd" if warehouse == "cas" else "cas") == (0, 0)


async def test_manifest_quantity_is_rechecked_and_failures_are_retried(store, shape, history, monkeypatch):
    recorder = StorageHistoryRecorder(store)
    await scan(store, shape, 1)
    history.quantities = None  # manifest down: still due on the next round
    assert await recorder.check("bgd") == (0, 0)
    history.quantities = {}
    assert await recorder.check("bgd") == (0, 0)
    history.quantities = {("M1", "H1"): 1}
    assert await recorder.check("bgd") == (0, 0)  # not asked again until the recheck interval passes
    history.clock += storage_history.RECHECK_SECONDS
    working = storage_history._record

    def failing(*_):
        raise OSError("down")

    monkeypatch.setattr(storage_history, "_record", failing)
    with pytest.raises(OSError):
        await recorder.check("bgd")
    monkeypatch.setattr(storage_history, "_record", working)
    assert await recorder.check("bgd") == (1, 0)


async def test_first_round_covers_older_hawbs_and_later_rounds_only_recent_ones(store, history, monkeypatch):
    asked = []

    async def captured(since):
        asked.append(since)
        return []

    monkeypatch.setattr(store, "xray_captured_hawbs", captured)
    recorder = StorageHistoryRecorder(store)
    await recorder.check("bgd")
    await recorder.check("bgd")
    await recorder.check("cas")
    assert asked[0] == asked[2] == storage_history.EARLIEST
    assert datetime.now(UTC) - asked[1] < timedelta(days=8)


@pytest.mark.parametrize(("warehouse", "table"), [
    ("bgd", "tpsonline_mau.storage_history"), ("cas", "tpsonline_cas.storage_history"),
])
def test_record_adds_missing_rows_and_updates_only_changed_ones(monkeypatch, warehouse, table):
    captured = datetime(2026, 12, 30, 17, 5, 9, 900000, tzinfo=UTC)  # 00:05:09 WIB the next day
    same = {"date": date(2026, 12, 31), "time": timedelta(minutes=5, seconds=9)}
    cursor = MagicMock()
    cursor.fetchone.return_value = {"locked": 1}
    cursor.fetchall.return_value = [
        {"id": 8, "hawb": "h2", "mawb": "M1", **same},
        {"id": 9, "hawb": "H3", "mawb": "M1", **same, "time": timedelta(hours=1)},
        {"id": 10, "hawb": "H1", "mawb": "OTHER", **same},
    ]
    connection = MagicMock()
    connection.cursor.return_value.__enter__.return_value = cursor
    monkeypatch.setattr(storage_history, "_connect", lambda _, write: connection)
    entries = [("M1", hawb, captured) for hawb in ("H1", "H2", "H3")]
    assert storage_history._record(warehouse, entries) == (1, 1)
    writes = [call.args for call in cursor.execute.call_args_list if not call.args[0].startswith("SELECT")]
    assert [write[0].split(" (")[0].split(" SET")[0] for write in writes] == [f"INSERT INTO {table}", f"UPDATE {table}"]
    assert writes[0][1] == ("H1", "M1", "XRAY", "2026-12-31", "00:05:09")
    assert writes[1][1] == ("2026-12-31", "00:05:09", 9, "XRAY")
    connection.commit.assert_called_once()
    connection.close.assert_called_once()


def test_insert_gives_up_when_another_server_holds_the_lock(monkeypatch):
    cursor = MagicMock()
    cursor.fetchone.return_value = {"locked": 0}
    connection = MagicMock()
    connection.cursor.return_value.__enter__.return_value = cursor
    monkeypatch.setattr(storage_history, "_connect", lambda _, write: connection)
    with pytest.raises(TimeoutError):
        storage_history._record("bgd", [("M1", "H1", datetime.now(UTC))])
    connection.commit.assert_not_called()
    connection.close.assert_called_once()
