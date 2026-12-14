from datetime import UTC, date, datetime, timedelta
from io import BytesIO

import numpy as np
from openpyxl import load_workbook

from app.daily_report import make_excel, manifest_groups, summarize
from app.warehouse import warehouse_context


async def test_daily_report_reconciles_captures_and_exports_typed_values(store, shape):
    now = datetime.now(UTC)
    start, end = now - timedelta(minutes=5), now + timedelta(minutes=5)
    token = warehouse_context.set("cas")
    try:
        await store.insert_awb("M1", "batch", "H1", 1, 2)
        await store.finalize_new(
            batch_id="batch", track_id=1, embedding=np.ones(64, dtype=np.float32), model_name="m",
            model_version="v", shape=shape, crop_ref="photo.png", sim_score=None, require_awb=True,
        )
        captures = await store.daily_xray_captures(start, end)
        assert await store.daily_xray_captures(end, end + timedelta(days=1)) == []
    finally:
        warehouse_context.reset(token)
    assert len(captures) == 1
    assert await store.daily_xray_captures(start, end) == []

    groups = manifest_groups([
        {"mawb": "M1", "hawb": "H1", "quantity": "2", "flight_date": "20261201", "flight": "=TEST", "bc11": "000123"},
        {"mawb": "M1", "hawb": "H1", "quantity": "7", "flight_date": "20261201", "flight": "=TEST", "bc11": "000123"},
        {"mawb": "M1", "hawb": "H2", "quantity": 3, "flight_date": "20261201", "flight": "=TEST", "bc11": "000123"},
    ])
    report_date = date(2026, 12, 1)
    row, = summarize(groups, captures, {("M1", "H1"): ("20261201", "=TEST", "000123")})
    assert (row["awb_total"], row["awb_scan"], row["awb_unscanned"]) == (2, 1, 1)
    assert (row["pieces_total"], row["pieces_scan"], row["pieces_unscanned"]) == (5, 1, 4)
    assert row["ceisa_matched"] == 0 and row["duration"] == 0
    assert row["started"].utcoffset() == timedelta(hours=7)

    workbook = load_workbook(BytesIO(make_excel([row], report_date)))
    sheet = workbook["Rekapitulasi Harian"]
    assert sheet.max_column == 19
    assert sheet["B6"].value == datetime(2026, 12, 1)
    assert sheet["C6"].value == "=TEST" and sheet["C6"].data_type == "s"
    assert sheet["D6"].value == "000123"
    assert sheet["N6"].value == timedelta(0)
    workbook.close()


def test_capture_without_manifest_preserves_scan_counts():
    row, = summarize(manifest_groups([]), [{
        "mawb": "M1", "hawb": "H1", "part": None, "parcel_id": 11,
        "status_ceisa": "matched", "created_at": datetime(2026, 12, 1, tzinfo=UTC),
    }], {})
    assert row["awb_scan"] == row["pieces_scan"] == row["ceisa_matched"] == 1
    assert row["date"] is None and row["awb_total"] is None and row["pieces_unscanned"] is None


def test_daily_report_counts_ceisa_and_selects_latest_response():
    capture = {"mawb": "M1", "hawb": "H1", "created_at": datetime(2026, 12, 1, tzinfo=UTC)}
    row, = summarize(manifest_groups([]), [
        {**capture, "part": 1, "parcel_id": 1, "status_ceisa": "SUBMITED",
         "ceisa_response": '{"timestamp":"2026-12-01 09:00:00","message":"Berhasil"}'},
        {**capture, "part": 2, "parcel_id": 2, "status_ceisa": "FAILED",
         "ceisa_response": '{"timestamp":"2026-12-01 08:00:00","message":"Gagal"}'},
    ], {})
    assert (row["ceisa_submitted"], row["ceisa_failed"]) == (1, 1)
    assert (row["ceisa_response"], row["ceisa_response_at"]) == ("Berhasil", "2026-12-01 09:00:00")
