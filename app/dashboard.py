"""Operational dashboard summary, computed on the server so the browser loads one small payload."""

from __future__ import annotations

import re
import time
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from . import ceisa_response
from .awb.manifest import fetch_manifest_quantities
from .live_monitor import machine_live_state
from .security import require_operator
from .warehouse import current_warehouse
from .xray_machines import warehouse_machines

WIB = ZoneInfo("Asia/Jakarta")
PERIODS = {"today": 1, "7d": 7, "30d": 30}
TREND_MIN_DAYS = 7
ACTIVITY_LIMIT = 8
MANIFEST_CACHE_SECONDS = 300
BATCH_TIME = re.compile(r"(?:^|/)(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})-")
PHOTO_NAME = re.compile(r"seq_[0-9]+_(?:top|side)\.png")

router = APIRouter(prefix="/dashboard", tags=["dashboard"])


def _aware(value: datetime | str | None, naive_zone=UTC) -> datetime | None:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.strip().replace(" ", "T", 1))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo else value.replace(tzinfo=naive_zone)


def _local_date(value) -> date | None:
    moment = _aware(value)
    return moment.astimezone(WIB).date() if moment else None


def batch_time(batch_id: str) -> datetime | None:
    """Start time encoded in a batch id such as ``cas/20261216-083000-ab12``."""
    match = BATCH_TIME.search(batch_id)
    if not match:
        return None
    try:
        return datetime(*map(int, match.groups()), tzinfo=UTC)
    except ValueError:
        return None


def photo_batches(refs: list[str]) -> list[dict[str, Any]]:
    """X-ray photo counts per batch, newest batch first."""
    counts: Counter[str] = Counter()
    for ref in set(refs):
        batch_id, _, filename = ref.rpartition("/")
        if batch_id and PHOTO_NAME.fullmatch(filename):
            counts[batch_id] += 1
    batches = [{"batch_id": batch_id, "photo_count": count, "started_at": batch_time(batch_id)}
               for batch_id, count in counts.items()]
    return sorted(batches, key=lambda batch: batch["started_at"] or datetime.min.replace(tzinfo=UTC), reverse=True)


def _pair(item) -> tuple[str, str] | None:
    mawb, hawb = (item.awb_number or "").strip(), (item.hawb_number or "").strip()
    return (mawb, hawb) if mawb and hawb else None


def _quantity(raw) -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, str):
        raw = raw.strip()
        if not raw:
            return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return int(value) if value.is_integer() and value > 0 else None


def mawb_groups(items, start: date, end: date) -> list[dict[str, Any]]:
    """MAWBs whose first AWB falls in [start, end], with every AWB of that MAWB."""
    groups: dict[str, list] = {}
    for item in items:
        mawb = (item.awb_number or "").strip()
        if mawb and item.status != "CANCELLED":
            groups.setdefault(mawb, []).append(item)
    selected = []
    for mawb, members in groups.items():
        dates = [day for day in (_local_date(item.created_at) for item in members) if day]
        if dates and start <= min(dates) <= end:
            selected.append({"mawb": mawb, "items": members})
    return selected


def mawb_status(group, quantities: dict[tuple[str, str], Any] | None) -> str:
    """COMPLETE, INCOMPLETE, OVER or UNAVAILABLE, matching ui/src/awbGroups.js."""
    expected = {}
    for item in group["items"]:
        pair = _pair(item)
        if pair is None or quantities is None:
            return "UNAVAILABLE"
        quantity = _quantity(quantities.get(pair))
        if quantity is None or expected.get(pair[1], quantity) != quantity:
            return "UNAVAILABLE"
        expected[pair[1]] = quantity
    scanned = sum(item.status == "PAIRED" for item in group["items"])
    total = sum(expected.values())
    return "COMPLETE" if scanned == total else "INCOMPLETE" if scanned < total else "OVER"


def _ceisa_failure(item) -> tuple[str, datetime | None]:
    summary, timestamp = ceisa_response.latest(item.ceisa_response)
    return summary or "", _aware(timestamp, WIB) if timestamp else None


SUBMIT_TYPES = re.compile(r"CN|ONDUTT?Y")  # any CN type (CN1, CN5, …) or ON DUTY; same rule as ui/src/ceisaResponse.js


def submits_to_ceisa(types) -> bool:
    """CN and ON DUTY shipments finish at SUBMITED; every other clearance type finishes at MATCHED."""
    return any(SUBMIT_TYPES.search(re.sub(r"[\s_-]+", "", kind or "").upper()) for kind in types)


def ceisa_stage(item, types) -> str:
    """queued, waiting (matched but still owed a submit), done, or failed."""
    status = (item.status_ceisa or "queued").strip().upper()
    if status == "FAILED":
        return "failed"
    if status in ("SUBMITED", "SUBMITTED"):
        return "done"
    if status == "MATCHED":
        return "waiting" if submits_to_ceisa(types) else "done"
    return "queued"


CEISA_BUCKETS = ("queued", "matched", "submitted", "failed")


def ceisa_bucket(item) -> str:
    """The CEISA status of a complete koli: queued (no result yet), matched, submitted, or failed."""
    status = (item.status_ceisa or "queued").strip().upper()
    return {"MATCHED": "matched", "SUBMITED": "submitted", "SUBMITTED": "submitted", "FAILED": "failed"}.get(
        status, "queued")


def _koli_title(item) -> str:
    parts = [f"AWB {item.awb_number}"]
    if item.hawb_number:
        parts.append(f"HAWB {item.hawb_number}")
    if item.part and item.total:
        parts.append(f"koli {item.part}/{item.total}")
    return " · ".join(parts)


def _documents(items) -> tuple[int, int]:
    """Distinct (HAWB, MAWB) counts of the given koli."""
    hawbs = {pair for pair in map(_pair, items) if pair}
    mawbs = {(item.awb_number or "").strip() for item in items} - {""}
    return len(hawbs), len(mawbs)


def _iso(moment: datetime | None) -> str | None:
    return moment.astimezone(UTC).isoformat() if moment else None


def summarize(items, batches, quantities, *, period: str, now: datetime, clearance=None,
              oversized_parcel_ids=frozenset()) -> dict[str, Any]:
    """``clearance`` maps a stripped (MAWB, HAWB) pair to its clearance types."""
    clearance = clearance or {}
    days = PERIODS[period]
    today = now.astimezone(WIB).date()
    start = today - timedelta(days=days - 1)
    previous_start = start - timedelta(days=days)
    previous_end = start - timedelta(days=1)

    def within(day, first, last):
        return day is not None and first <= day <= last

    live_items = [item for item in items if item.status != "CANCELLED"]
    dated = [(item, _local_date(item.created_at)) for item in live_items]
    current = [item for item, day in dated if within(day, start, today)]
    previous = [item for item, day in dated if within(day, previous_start, previous_end)]
    batch_days = [(batch, batch["started_at"].astimezone(WIB).date() if batch["started_at"] else None)
                  for batch in batches]
    current_batches = [batch for batch, day in batch_days if within(day, start, today)]
    previous_batches = [batch for batch, day in batch_days if within(day, previous_start, previous_end)]

    waiting = [item for item in live_items if item.status == "WAITING"]
    oldest = min((moment for moment in (_aware(item.created_at) for item in waiting) if moment), default=None)
    failed = [item for item in live_items if (item.status_ceisa or "").upper() == "FAILED"]
    failure_times = [moment for moment in (_ceisa_failure(item)[1] for item in failed) if moment]

    groups = mawb_groups(items, start, today)
    statuses = Counter(mawb_status(group, quantities) for group in groups)

    trend_days = max(days, TREND_MIN_DAYS)
    trend = {today - timedelta(days=offset): Counter() for offset in range(trend_days - 1, -1, -1)}
    for item, day in dated:
        if day in trend and item.status in ("WAITING", "PAIRED"):
            trend[day][item.status] += 1
        if day in trend and item.status == "PAIRED":
            trend[day][ceisa_bucket(item)] += 1
            if item.parcel_id in oversized_parcel_ids:
                trend[day]["oversized"] += 1
    for batch, day in batch_days:
        if day in trend:
            trend[day]["xray"] += batch["photo_count"]
            trend[day]["batches"] += 1

    activity = [{"kind": "awb", "at": _aware(item.created_at), "status": item.status, "title": _koli_title(item)}
                for item in live_items if _aware(item.created_at)]
    activity += [{"kind": "batch", "at": batch["started_at"], "status": None,
                  "title": f"Batch X-ray · {batch['photo_count']} foto"} for batch in batches if batch["started_at"]]
    for item in failed:
        summary, moment = _ceisa_failure(item)
        if moment:
            activity.append({"kind": "ceisa_failed", "at": moment, "status": "FAILED",
                             "title": f"CEISA gagal · HAWB {item.hawb_number or item.awb_number}",
                             "detail": summary})
    activity.sort(key=lambda event: event["at"], reverse=True)

    paired = sum(item.status == "PAIRED" for item in current)
    hawbs, mawbs = _documents(current)
    stages = Counter(ceisa_stage(item, clearance.get(_pair(item), ())) for item in current)
    ceisa_statuses = Counter((item.status_ceisa or "queued").strip().upper() for item in current)
    return {
        "period": period,
        "range": {"from": start.isoformat(), "to": today.isoformat()},
        "generated_at": _iso(now),
        "kpi": {
            "awb": len(current),
            "awb_previous": len(previous),
            "hawb": hawbs,
            "mawb": mawbs,
            "paired": paired,
            "complete_percent": round(100 * paired / len(current)) if current else None,
            "waiting": len(waiting),
            "oldest_waiting_at": _iso(oldest),
            "xray": sum(batch["photo_count"] for batch in current_batches),
            "xray_previous": sum(batch["photo_count"] for batch in previous_batches),
            "batches": len(current_batches),
        },
        "actions": {
            "ceisa_failed": len(failed),
            "ceisa_failed_last_at": _iso(max(failure_times, default=None)),
            "rescan": sum(item.status == "RESCAN" for item in live_items),
            "rewaiting": sum(item.status == "REWAITING" for item in live_items),
            "incomplete_mawb": statuses["INCOMPLETE"],
            "unavailable_mawb": statuses["UNAVAILABLE"],
        },
        "funnel": {
            "awb": len(current),
            "paired": paired,
            "oversized": sum(item.status == "PAIRED" and item.parcel_id in oversized_parcel_ids for item in current),
            "ceisa_done": stages["done"],
            "ceisa_done_submitted": ceisa_statuses["SUBMITED"] + ceisa_statuses["SUBMITTED"],
            "ceisa_done_matched": stages["done"] - ceisa_statuses["SUBMITED"] - ceisa_statuses["SUBMITTED"],
            "ceisa_waiting_submit": stages["waiting"],
            "ceisa_queued": stages["queued"],
            "ceisa_failed": stages["failed"],
        },
        "trend": [{"date": day.isoformat(), "waiting": values["WAITING"], "paired": values["PAIRED"],
                   "oversized": values["oversized"],
                   **{f"paired_{bucket}": values[bucket] for bucket in CEISA_BUCKETS},
                   "xray": values["xray"], "batches": values["batches"]} for day, values in trend.items()],
        "activity": [{**event, "at": _iso(event["at"])} for event in activity[:ACTIVITY_LIMIT]],
    }


async def _quantities(request: Request, warehouse: str, pairs: set[tuple[str, str]]):
    """Manifest package counts with a short per-warehouse cache; None when the manifest is unreachable."""
    cache = getattr(request.app.state, "dashboard_manifest_cache", None)
    if cache is None:
        cache = request.app.state.dashboard_manifest_cache = {}
    clock = time.monotonic()
    found = {}
    missing = []
    for pair in pairs:
        cached = cache.get((warehouse, pair))
        if cached and cached[1] > clock:
            if cached[0] is not None:
                found[pair] = cached[0]
        else:
            missing.append(pair)
    if missing:
        fetched = await fetch_manifest_quantities(warehouse, missing)
        if fetched is None:
            return None
        for pair in missing:
            cache[(warehouse, pair)] = (fetched.get(pair), clock + MANIFEST_CACHE_SECONDS)
            if fetched.get(pair) is not None:
                found[pair] = fetched[pair]
    if len(cache) > 50_000:
        for key in [key for key, value in cache.items() if value[1] <= clock]:
            del cache[key]
    return found


async def _machines(request: Request, warehouse: str, items) -> list[dict[str, Any]] | None:
    state = request.app.state
    if state.settings.live_mirror.mode != "monitor":
        return None
    waiting = Counter(item.machine_id for item in items if item.status == "WAITING")
    machines = []
    for machine in await warehouse_machines(state.store, warehouse):
        live, last = machine_live_state(state, warehouse, machine["machine_id"])
        machines.append({
            **machine,
            "status": "live" if live else "offline",
            "last_frame_at": _iso(datetime.fromtimestamp(last, UTC)) if last else None,
            "waiting": waiting.get(machine["machine_id"], 0) + waiting.get(None, 0),
        })
    return machines


@router.get("/summary")
async def dashboard_summary(
    request: Request, period: Literal["today", "7d", "30d"] = "today", _: None = Depends(require_operator),
):
    warehouse = current_warehouse()
    store = request.app.state.store
    items = await store.list_awbs()
    batches = photo_batches(await store.list_photo_references())
    now = datetime.now(UTC)
    start = now.astimezone(WIB).date() - timedelta(days=PERIODS[period] - 1)
    pairs = {pair for group in mawb_groups(items, start, now.astimezone(WIB).date())
             for pair in map(_pair, group["items"]) if pair}
    quantities = await _quantities(request, warehouse, pairs) if pairs else {}
    clearance = {}
    hawbs = sorted({(item.hawb_number or "").strip() for item in items
                    if (_local_date(item.created_at) or date.min) >= start} - {""})
    for row in await store.clearance_types_by_hawb(hawbs) if hawbs else []:
        key = ((row["mawb"] or "").strip(), (row["hawb"] or "").strip())
        clearance.setdefault(key, set()).add(row["clearance_type"])
    summary = summarize(items, batches, quantities, period=period, now=now, clearance=clearance,
                        oversized_parcel_ids=await store.oversized_parcel_ids())
    summary["warehouse"] = warehouse
    summary["machines"] = await _machines(request, warehouse, items)
    return JSONResponse(summary, headers={"Cache-Control": "no-store"})
