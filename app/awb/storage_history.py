"""Keep one XRAY row per HAWB in the warehouse's storage_history once all its koli are captured."""

import asyncio
import logging
import time
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from ..dashboard import _quantity
from ..warehouse import warehouse_context
from .manifest import _connect, fetch_manifest_quantities

logger = logging.getLogger(__name__)

WIB = ZoneInfo("Asia/Jakarta")
TABLES = {"bgd": "tpsonline_mau.storage_history", "cas": "tpsonline_cas.storage_history"}
STORAGE_NAME = "XRAY"
EARLIEST = datetime(2000, 1, 1, tzinfo=UTC)
LOOKBACK = timedelta(days=7)  # capture window checked every round; the first round covers everything
RECHECK_SECONDS = 300  # manifest quantities may arrive or change after the scan
FAILURE_SECONDS = 60  # pause for a warehouse after an error
LOCK_NAME = "cv_xray_storage_history"


def _key(mawb, hawb):
    return mawb.strip().upper(), hawb.strip().upper()  # the table's collation ignores case


def _pending(cursor, table, entries):
    """Entries without an XRAY row, and (row id, entry) for rows holding another capture time."""
    placeholders = ",".join(["%s"] * len(entries))
    cursor.execute(
        f"SELECT id, hawb, mawb, `date`, `time` FROM {table} "
        f"WHERE nama_storage=%s AND hawb IN ({placeholders}) ORDER BY id",
        (STORAGE_NAME, *(hawb for _, hawb, _ in entries)),
    )
    existing = {_key(row["mawb"] or "", row["hawb"]): row for row in cursor.fetchall()}
    missing, changed = [], []
    for entry in entries:
        mawb, hawb, captured = entry
        row = existing.get(_key(mawb, hawb))
        local = captured.astimezone(WIB)
        if row is None:
            missing.append(entry)
        elif (row["date"], row["time"]) != (
            local.date(), timedelta(hours=local.hour, minutes=local.minute, seconds=local.second),
        ):
            changed.append((row["id"], entry))
    return missing, changed


def _record(warehouse, entries):
    """Add or correct the XRAY row of each (MAWB, HAWB, last capture); returns (added, updated)."""
    table = TABLES[warehouse]
    added = updated = 0
    conn = _connect(warehouse, write=True)
    try:
        with conn.cursor() as cursor:
            # The table has no unique key, so check-and-write is serialized across servers.
            cursor.execute("SELECT GET_LOCK(%s, 3) AS locked", (LOCK_NAME,))
            if cursor.fetchone()["locked"] != 1:
                raise TimeoutError("storage history is locked by another server")
            try:
                for start in range(0, len(entries), 250):
                    missing, changed = _pending(cursor, table, entries[start:start + 250])
                    for mawb, hawb, captured in missing:
                        local = captured.astimezone(WIB)
                        cursor.execute(
                            f"INSERT INTO {table} (hawb, mawb, nama_storage, `date`, `time`, created_at) "
                            "VALUES (%s, %s, %s, %s, %s, NOW())",
                            (hawb, mawb, STORAGE_NAME, f"{local:%Y-%m-%d}", f"{local:%H:%M:%S}"),
                        )
                    for row_id, (_, _, captured) in changed:
                        local = captured.astimezone(WIB)
                        cursor.execute(
                            f"UPDATE {table} SET `date`=%s, `time`=%s WHERE id=%s AND nama_storage=%s",
                            (f"{local:%Y-%m-%d}", f"{local:%H:%M:%S}", row_id, STORAGE_NAME),
                        )
                    conn.commit()
                    added += len(missing)
                    updated += len(changed)
            finally:
                cursor.execute("SELECT RELEASE_LOCK(%s)", (LOCK_NAME,))
    finally:
        conn.close()
    return added, updated


class StorageHistoryRecorder:
    def __init__(self, store):
        self._store = store
        # (warehouse, MAWB, HAWB) -> (scan state, when to look again); None once recorded
        self._checked = {}
        self._full_check_done = set()

    async def check(self, warehouse):
        now = time.monotonic()
        since = datetime.now(UTC) - LOOKBACK if warehouse in self._full_check_done else EARLIEST
        token = warehouse_context.set(warehouse)
        try:
            rows = await self._store.xray_captured_hawbs(since)
        finally:
            warehouse_context.reset(token)
        due = {}
        for row in rows:
            pair, state = (row["mawb"], row["hawb"]), (row["scanned"], row["last_captured"])
            previous, retry_at = self._checked.get((warehouse, *pair), (None, 0))
            if previous != state or (retry_at is not None and now >= retry_at):
                due[pair] = state
        if not due:
            self._full_check_done.add(warehouse)
            return 0, 0
        quantities = await fetch_manifest_quantities(warehouse, list(due))
        if quantities is None:
            return 0, 0  # manifest unreachable; everything stays due
        complete = [(*pair, captured) for pair, (scanned, captured) in due.items()
                    if scanned == _quantity(quantities.get(pair))]
        added, updated = await asyncio.to_thread(_record, warehouse, complete) if complete else (0, 0)
        recorded = {(mawb, hawb) for mawb, hawb, _ in complete}
        for pair, state in due.items():
            self._checked[(warehouse, *pair)] = (state, None if pair in recorded else now + RECHECK_SECONDS)
        self._full_check_done.add(warehouse)
        if added or updated:
            logger.info("storage history %s: %d XRAY rows added, %d updated", warehouse, added, updated)
        return added, updated

    async def run(self, interval=10.0):
        paused = {}
        while True:
            await asyncio.sleep(interval)
            for warehouse in TABLES:
                if time.monotonic() < paused.get(warehouse, 0):
                    continue
                try:
                    await self.check(warehouse)
                except Exception as exc:  # noqa: BLE001 — retried after the pause
                    paused[warehouse] = time.monotonic() + FAILURE_SECONDS
                    # 1290 is a read-only replica: MANIFEST_<warehouse>_DB_HOST must name the primary.
                    code = exc.args[0] if exc.args and isinstance(exc.args[0], int) else ""
                    logger.warning("storage history unavailable for %s: %s %s", warehouse, type(exc).__name__, code)
