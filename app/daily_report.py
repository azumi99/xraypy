"""Reconcile a day of X-ray captures with their flight manifests."""

import asyncio
import logging
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from io import BytesIO
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from . import ceisa_response
from .awb.manifest import fetch_captured_flight_manifest, fetch_manifest_flights, manifest_pair
from .security import require_operator
from .warehouse import current_warehouse

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/daily-report", tags=["daily-report"], dependencies=[Depends(require_operator)])
WIB = ZoneInfo("Asia/Jakarta")
CEISA_SUCCESS_STATUSES = {"MATCHED", "SUBMITED", "SUBMITTED"}
COLUMNS = (
    ("date", "TANGGAL PENERBANGAN", 24),
    ("flight", "FLIGHT NO.", 16),
    ("bc11", "NO BC 11", 16),
    ("awb_total", "JUMLAH AWB (TOTAL)", 22),
    ("awb_scan", "JUMLAH AWB (XRAY SCAN)", 26),
    ("pieces_total", "JUMLAH KOLI (TOTAL)", 22),
    ("pieces_scan", "JUMLAH KOLI (XRAY SCAN)", 26),
    ("awb_unscanned", "JUMLAH AWB (TIDAK XRAY SCAN)", 32),
    ("pieces_unscanned", "JUMLAH KOLI (TIDAK XRAY SCAN)", 32),
    ("ceisa_matched", "JUMLAH CEISA MATCHED", 24),
    ("started", "WAKTU MULAI", 23),
    ("ended", "WAKTU AKHIR", 23),
    ("duration", "DURASI", 15),
    ("notes", "KETERANGAN TIDAK XRAY", 32),
    ("ceisa_submitted", "KOLI CEISA BERHASIL", 24),
    ("ceisa_failed", "KOLI CEISA GAGAL", 22),
    ("ceisa_response", "RESPONS CEISA TERAKHIR", 44),
    ("ceisa_response_at", "WAKTU RESPONS CEISA", 24),
)


def capture_timestamp(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).astimezone(WIB)


def summarize(pieces, captures, assignments):
    """One row per captured flight. `pieces` is the AWB table's piece count per (MAWB, HAWB) and supplies the
    totals; `assignments` gives each pair's flight, the only thing taken from the manifest.
    An AWB here is a MAWB; the HAWBs (house BLs) under it are not counted separately."""
    def flight_of(pair):
        key = assignments.get(pair)
        return key if key and key[0] else ("", "", "")

    by_pair = defaultdict(list)
    for capture in captures:
        by_pair[manifest_pair(capture)].append(capture)
    groups = defaultdict(set)
    for pair in by_pair:
        groups[flight_of(pair)].add(pair)
    for pair in pieces:
        key = flight_of(pair)
        if key[0] and key in groups:
            groups[key].add(pair)

    rows = []
    for key, pairs in sorted(groups.items()):
        raw_date, flight, bc11 = key
        try:
            flight_date = date.fromisoformat(raw_date)
        except ValueError:
            flight_date = None
        known_manifest = bool(raw_date)
        scanned_mawbs, oversized_mawbs, matched_mawbs = set(), set(), set()
        pieces_scan = pieces_total = pieces_unscanned = submitted = 0
        first = last = None
        failed = 0
        latest_response = None
        for pair in sorted(pairs):
            records = by_pair.get(pair, [])
            by_piece = {
                ("part", item["part"]) if item["part"] is not None else ("parcel", item["parcel_id"]): item
                for item in sorted(records, key=lambda item: item["parcel_id"])
            }
            oversized = sum(bool(dict(item).get("oversized_cargo")) for item in by_piece.values())
            scanned = len(by_piece) - oversized
            if scanned:
                scanned_mawbs.add(pair[0])
            if oversized:
                oversized_mawbs.add(pair[0])
            pieces_scan += scanned
            pieces_unscanned += oversized
            pieces_total += max(pieces.get(pair, 0), len(by_piece))
            statuses = [(item["status_ceisa"] or "").strip().upper() for item in by_piece.values()]
            successful = sum(status in CEISA_SUCCESS_STATUSES for status in statuses)
            submitted += successful
            if successful:
                matched_mawbs.add(pair[0])
            failed += statuses.count("FAILED")
            for item in records:
                response = dict(item).get("ceisa_response")
                if response:
                    summary, response_at = ceisa_response.latest(response)
                    try:
                        response_time = capture_timestamp(response_at) if response_at else None
                    except ValueError:
                        response_time = None
                    priority = (response_time is not None, response_time or (capture_timestamp(item["created_at"]) if item["created_at"] else datetime.min.replace(tzinfo=UTC)), item["parcel_id"])
                    if latest_response is None or priority > latest_response[0]:
                        latest_response = priority, summary, response_at if response_time else None
                timestamp = item["created_at"]
                if not timestamp:
                    continue
                timestamp = capture_timestamp(timestamp)
                first = timestamp if first is None else min(first, timestamp)
                last = timestamp if last is None else max(last, timestamp)
        rows.append({
            "date": flight_date, "flight": flight or ("Manifest belum tersedia" if not known_manifest else ""), "bc11": bc11,
            "awb_total": len({mawb for mawb, _ in pairs}), "awb_scan": len(scanned_mawbs),
            "awb_unscanned": len(oversized_mawbs),
            "pieces_total": pieces_total,
            "pieces_unscanned": pieces_unscanned,
            "pieces_scan": pieces_scan, "ceisa_matched": len(matched_mawbs), "started": first, "ended": last,
            "ceisa_submitted": submitted, "ceisa_failed": failed,
            "ceisa_response": latest_response[1] if latest_response else None,
            "ceisa_response_at": latest_response[2] if latest_response else None,
            "duration": int((last - first).total_seconds()) if first is not None else None,
            "notes": "Oversized" if pieces_unscanned else "",
        })
    return rows


def summarize_by_day(pieces, captures, assignments):
    days = defaultdict(list)
    for capture in captures:
        days[capture_timestamp(capture["created_at"]).date()].append(capture)
    rows = []
    for day, day_captures in sorted(days.items()):
        rows.extend({"capture_date": day, **row} for row in summarize(pieces, day_captures, assignments))
    return rows


# Without capture dates, captures are searched around the flight dates instead of the whole history.
FLIGHT_CAPTURE_DAYS_BEFORE = 3
FLIGHT_CAPTURE_DAYS_AFTER = 30


def capture_period(capture_date, capture_from, capture_to):
    """Optional capture date range; one side alone filters a single day."""
    if capture_from is None and capture_to is None:
        capture_from = capture_to = capture_date
    if capture_from is None and capture_to is None:
        return None
    capture_from, capture_to = capture_from or capture_to, capture_to or capture_from
    if capture_from > capture_to or capture_to == date.max:
        raise HTTPException(422, "Isi rentang tanggal capture yang valid. Tanggal sampai harus sama atau setelah tanggal dari.")
    return capture_from, capture_to


def report_window(captures, flights):
    """Capture window to query: the chosen capture dates, else a window around the flight dates."""
    if captures is not None:
        return captures
    if flights is None:
        raise HTTPException(422, "Isi tanggal capture X-ray atau tanggal penerbangan.")
    return (flights[0] - timedelta(days=FLIGHT_CAPTURE_DAYS_BEFORE),
            min(flights[1] + timedelta(days=FLIGHT_CAPTURE_DAYS_AFTER), date.max - timedelta(days=1)))


def flight_period(flight_from, flight_to):
    """Optional flight date range; one side alone filters a single day."""
    if flight_from is None and flight_to is None:
        return None
    flight_from, flight_to = flight_from or flight_to, flight_to or flight_from
    if flight_from > flight_to:
        raise HTTPException(422, "Tanggal penerbangan sampai harus sama atau setelah tanggal dari.")
    return flight_from, flight_to


async def _report(request, capture_from: date, capture_to: date, flights: tuple[date, date] | None = None):
    start = datetime.combine(capture_from, datetime.min.time(), WIB)
    end = datetime.combine(capture_to + timedelta(days=1), datetime.min.time(), WIB)
    store = request.app.state.store
    captures = await store.daily_xray_captures(start, end)
    pairs = sorted({manifest_pair(row) for row in captures})
    if not pairs:
        return {"items": [], "warning": None}
    warehouse = current_warehouse()
    warning = None
    mawbs = {mawb for mawb, _ in pairs}
    try:
        assignments, source = await fetch_captured_flight_manifest(warehouse, pairs)
        mawbs |= {manifest_pair(row)[0] for row in source} - {""}
    except Exception:
        logger.warning("daily report manifest unavailable for %s", warehouse, exc_info=True)
        warning = "Manifest sedang tidak dapat diakses. Rekap hanya menampilkan hasil capture X-ray."
        assignments = {}
    pieces = {manifest_pair(row): int(row["pieces"]) for row in await store.awb_piece_counts(sorted(mawbs))}
    others = sorted(set(pieces) - set(assignments))
    if assignments and others:
        try:
            assignments = {**await fetch_manifest_flights(warehouse, others), **assignments}
        except Exception:
            logger.warning("daily report flights unavailable for %s", warehouse, exc_info=True)
            warning = "Manifest sedang tidak dapat diakses. AWB yang belum di-capture mungkin tidak masuk Total."
    rows = await asyncio.to_thread(summarize_by_day, pieces, captures, assignments)
    if flights is not None:
        rows = [row for row in rows if row["date"] is not None and flights[0] <= row["date"] <= flights[1]]
    return {"items": rows, "warning": warning}


def make_excel(rows, capture_from=None, warning=None, *, capture_to=None, flights=None):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Rekapitulasi Harian"
    for index, title in enumerate((
        "REKAPITULASI LAPORAN HARIAN HASIL PEMINDAIAN BARANG IMPOR", "PADA TPS",
    ), start=1):
        sheet.merge_cells(start_row=index, start_column=1, end_row=index, end_column=len(COLUMNS) + 1)
        cell = sheet.cell(index, 1, title)
        cell.font = Font(bold=True, size=14 if index == 1 else 11)
        cell.alignment = Alignment(horizontal="center")
    parts = []
    if capture_from is not None:
        parts.append(f"Tanggal capture X-ray (WIB) {capture_from:%d-%m-%Y}")
        if capture_to is not None and capture_to != capture_from:
            parts[-1] += f" sampai {capture_to:%d-%m-%Y}"
    if flights is not None:
        parts.append(f"Tanggal penerbangan {flights[0]:%d-%m-%Y}")
        if flights[1] != flights[0]:
            parts[-1] += f" sampai {flights[1]:%d-%m-%Y}"
    if parts:
        sheet.merge_cells(start_row=3, start_column=1, end_row=3, end_column=len(COLUMNS) + 1)
        caption = " · ".join(parts)
        sheet["A3"] = f"{caption} · {warning}" if warning else caption
        sheet["A3"].alignment = Alignment(horizontal="center")
    for column, width, title in [(1, 7, "NO"), *(
        (column, width, title) for column, (_, title, width) in enumerate(COLUMNS, start=2)
    )]:
        sheet.merge_cells(start_row=4, start_column=column, end_row=5, end_column=column)
        cell = sheet.cell(4, column, title)
        cell.fill = PatternFill("solid", fgColor="10394C")
        cell.font = Font(bold=True, color="FFFFFF")
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        sheet.column_dimensions[get_column_letter(column)].width = width
    sheet.freeze_panes = "A6"
    sheet.sheet_view.showGridLines = False
    for number, row in enumerate(rows, start=1):
        sheet.cell(number + 5, 1, number)
        for column, (key, _, _) in enumerate(COLUMNS, start=2):
            value = row[key]
            if isinstance(value, datetime):
                value = value.replace(tzinfo=None)
            if key == "duration" and value is not None:
                value = timedelta(seconds=value)
            cell = sheet.cell(number + 5, column, value)
            if isinstance(value, str):
                cell.data_type = "s"
            if key == "date":
                cell.number_format = "dd-mm-yyyy"
            elif key in ("started", "ended"):
                cell.number_format = "dd-mm-yyyy hh:mm"
            elif key == "duration":
                cell.number_format = "[h]:mm:ss"
            if number % 2:
                cell.fill = PatternFill("solid", fgColor="EDF5F8")
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


@router.get("")
async def daily_report(
    request: Request, capture_date: date | None = None,
    capture_from: date | None = None, capture_to: date | None = None,
    flight_from: date | None = None, flight_to: date | None = None,
):
    flights = flight_period(flight_from, flight_to)
    start, end = report_window(capture_period(capture_date, capture_from, capture_to), flights)
    return await _report(request, start, end, flights)


@router.get("/export")
async def export_daily_report(
    request: Request, capture_date: date | None = None,
    capture_from: date | None = None, capture_to: date | None = None,
    flight_from: date | None = None, flight_to: date | None = None,
):
    flights = flight_period(flight_from, flight_to)
    captures = capture_period(capture_date, capture_from, capture_to)
    start, end = report_window(captures, flights)
    report = await _report(request, start, end, flights)
    payload = await asyncio.to_thread(make_excel, report["items"], captures and captures[0], report["warning"],
                                      capture_to=captures and captures[1], flights=flights)
    parts = []
    if captures is not None:
        parts.append(str(start) if start == end else f"{start}_sampai_{end}")
    if flights is not None:
        parts.append(f"penerbangan_{flights[0]}" + (f"_sampai_{flights[1]}" if flights[1] != flights[0] else ""))
    period = "_".join(parts)
    return Response(
        payload, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="rekap-harian-xray-{period}.xlsx"', "Cache-Control": "no-store"},
    )
