from datetime import UTC, date, datetime, timedelta
from io import BytesIO

import numpy as np
from openpyxl import load_workbook

from app.daily_report import make_excel, summarize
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
        await store.insert_awb("M1", "batch", "H1", 2, 2)
        await store.insert_awb("M1", "batch", "H2")
        await store.insert_awb("M1", "batch", "H3")
        await store.insert_awb("M2", "batch", "H4")
        captures = await store.daily_xray_captures(start, end)
        pieces = {(row["mawb"], row["hawb"]): row["pieces"] for row in await store.awb_piece_counts(["M1"])}
        assert pieces == {("M1", "H1"): 2, ("M1", "H2"): 1, ("M1", "H3"): 1}
        assert await store.daily_xray_captures(end, end + timedelta(days=1)) == []
    finally:
        warehouse_context.reset(token)
    assert len(captures) == 1
    assert await store.daily_xray_captures(start, end) == []

    flight = ("20261201", "=TEST", "000123")
    report_date = date(2026, 12, 1)
    row, = summarize(pieces, captures, {("M1", "H1"): flight, ("M1", "H2"): flight, ("M1", "H3"): ("20261130", "OLD", "9")})
    assert (row["awb_total"], row["awb_scan"], row["awb_unscanned"]) == (1, 1, 0)  # H1 and H2 share one MAWB
    assert (row["pieces_total"], row["pieces_scan"], row["pieces_unscanned"]) == (3, 1, 0)  # H3 is on another flight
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
    row, = summarize({}, [{
        "mawb": "M1", "hawb": "H1", "part": None, "parcel_id": 11,
        "status_ceisa": "matched", "created_at": datetime(2026, 12, 1, tzinfo=UTC),
    }], {})
    assert row["awb_scan"] == row["pieces_scan"] == row["ceisa_matched"] == 1
    assert row["date"] is None and row["awb_total"] == row["pieces_total"] == 1 and row["pieces_unscanned"] == 0


def test_daily_report_counts_awbs_per_mawb():
    flight = ("2026-12-27", "CX0777", "118977")
    capture = {"part": 1, "status_ceisa": "MATCHED", "created_at": datetime(2026, 12, 28, tzinfo=UTC)}
    captures = [{**capture, "mawb": "M1", "hawb": f"H{n}", "parcel_id": n} for n in range(6)]
    captures.append({**capture, "mawb": "M2", "hawb": "H7", "parcel_id": 7, "oversized_cargo": True})
    pieces = {(item["mawb"], item["hawb"]): 1 for item in captures} | {("M3", "H8"): 4}
    row, = summarize(pieces, captures, dict.fromkeys(pieces, flight))
    assert (row["awb_total"], row["awb_scan"], row["awb_unscanned"]) == (3, 1, 1)
    assert (row["pieces_total"], row["pieces_scan"], row["pieces_unscanned"]) == (11, 6, 1)
    assert (row["ceisa_matched"], row["ceisa_submitted"]) == (2, 7)  # MAWBs, pieces


def test_daily_report_counts_ceisa_and_selects_latest_response():
    capture = {"mawb": "M1", "hawb": "H1", "created_at": datetime(2026, 12, 1, tzinfo=UTC)}
    row, = summarize({}, [
        {**capture, "part": 1, "parcel_id": 1, "status_ceisa": "SUBMITED",
         "ceisa_response": '{"timestamp":"2026-12-01 09:00:00","message":"Berhasil"}'},
        {**capture, "part": 2, "parcel_id": 2, "status_ceisa": "FAILED",
         "ceisa_response": '{"timestamp":"2026-12-01 08:00:00","message":"Gagal"}'},
        {**capture, "part": 3, "parcel_id": 3, "status_ceisa": "MATCHED", "oversized_cargo": True},
        {**capture, "part": 4, "parcel_id": 4, "status_ceisa": "FAILED", "oversized_cargo": True},
        {**capture, "part": 4, "parcel_id": 5, "status_ceisa": "SUBMITTED", "oversized_cargo": True},
    ], {})
    assert (row["ceisa_matched"], row["ceisa_submitted"], row["ceisa_failed"]) == (1, 3, 1)  # one MAWB, three pieces
    assert (row["awb_scan"], row["awb_unscanned"]) == (1, 1)
    assert (row["pieces_scan"], row["pieces_unscanned"], row["notes"]) == (2, 2, "Oversized")
    assert (row["ceisa_response"], row["ceisa_response_at"]) == ("Berhasil", "2026-12-01 09:00:00")


def test_daily_report_uses_photo_times_for_oversized_only():
    start = datetime(2026, 12, 1, 6, 0, tzinfo=UTC)
    end = start + timedelta(minutes=3)
    capture = {"mawb": "M1", "hawb": "H1", "status_ceisa": "MATCHED", "oversized_cargo": True}
    row, = summarize({}, [
        {**capture, "part": 1, "parcel_id": 1, "created_at": start},
        {**capture, "part": 2, "parcel_id": 2, "created_at": end},
    ], {})
    assert (row["started"], row["ended"], row["duration"]) == (start, end, 180)
    assert (row["pieces_scan"], row["pieces_unscanned"]) == (0, 2)

    row, = summarize({}, [
        {**capture, "part": 1, "parcel_id": 1, "created_at": start, "status_ceisa": "SUBMITED"},
    ], {})
    assert row["ceisa_matched"] == 1


async def test_daily_report_filters_by_flight_date_range_and_labels_the_export(monkeypatch):
    from types import SimpleNamespace

    import pytest
    from fastapi import HTTPException

    from app import daily_report

    rows = [{"date": date(2026, 12, 14), "flight": "GA1"}, {"date": date(2026, 12, 13), "flight": "GA2"},
            {"date": date(2026, 12, 11), "flight": "GA3"}, {"date": None, "flight": "Manifest belum tersedia"}]

    async def captures(start, end):
        return [{"mawb": "M1", "hawb": "H1"}]

    async def manifest(warehouse, pairs):
        return {}, []

    async def pieces(mawbs):
        return []

    monkeypatch.setattr(daily_report, "fetch_captured_flight_manifest", manifest)
    monkeypatch.setattr(daily_report, "summarize_by_day", lambda *args: list(rows))
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(store=SimpleNamespace(daily_xray_captures=captures, awb_piece_counts=pieces))))
    capture = (date(2026, 12, 14), date(2026, 12, 14))

    async def flights(flight_from, flight_to):
        report = await daily_report._report(request, *capture, daily_report.flight_period(flight_from, flight_to))
        return [row["flight"] for row in report["items"]]

    token = warehouse_context.set("cas")
    try:
        assert await flights(None, None) == ["GA1", "GA2", "GA3", "Manifest belum tersedia"]
        assert await flights(date(2026, 12, 12), date(2026, 12, 14)) == ["GA1", "GA2"]
        assert await flights(date(2026, 12, 13), None) == ["GA2"]
        assert await flights(None, date(2026, 12, 11)) == ["GA3"]
    finally:
        warehouse_context.reset(token)
    with pytest.raises(HTTPException):
        daily_report.flight_period(date(2026, 12, 14), date(2026, 12, 13))

    def caption(flights):
        workbook = load_workbook(BytesIO(make_excel([], date(2026, 12, 14), flights=flights)))
        return workbook["Rekapitulasi Harian"]["A3"].value
    assert caption((date(2026, 12, 12), date(2026, 12, 14))).endswith("· Tanggal penerbangan 12-12-2026 sampai 14-12-2026")
    assert caption((date(2026, 12, 14), date(2026, 12, 14))).endswith("· Tanggal penerbangan 14-12-2026")


def test_daily_report_capture_dates_are_optional_when_a_flight_date_is_set():
    import pytest
    from fastapi import HTTPException

    from app import daily_report

    day, other = date(2026, 12, 14), date(2026, 12, 16)
    assert daily_report.capture_period(None, None, None) is None
    assert daily_report.capture_period(None, day, None) == (day, day)
    assert daily_report.capture_period(None, None, other) == (other, other)
    assert daily_report.report_window((day, other), (other, other)) == (day, other)
    assert daily_report.report_window(None, (day, other)) == (date(2026, 12, 11), date(2027, 1, 15))
    with pytest.raises(HTTPException):
        daily_report.report_window(None, None)
    with pytest.raises(HTTPException):
        daily_report.capture_period(None, other, day)

    workbook = load_workbook(BytesIO(make_excel([], flights=(day, other))))
    assert workbook["Rekapitulasi Harian"]["A3"].value == "Tanggal penerbangan 14-12-2026 sampai 16-12-2026"
