"""SQLite + numpy-brute-force IdentityStore.

Dev/test/small-volume fallback behind the same IdentityStore interface.
Single instance only: idx assignment + AWB pairing are guarded by a process
lock instead of Postgres advisory locks.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from ..clearance_audit import (
    check_import_owner, classify_owned_label_rows,
    HEADER_COLUMNS, ROW_COLUMNS, audit_values, check_existing_cn1_aju, classify_label_rows,
    classify_rows, cn1_aju_numbers, label_audit_key,
)
from ..config import Settings
from ..warehouse import current_warehouse, warehouse_sql
from .awb_table import GROUP_KEYS, contains, page_query, suggestion_query
from .shape_filter import ShapeFeatures
from .store import (
    RECENT_AWB_GROUPS_SQL,
    AwbRecord,
    AwbRequiredError,
    IdentityRecord,
    IdentityStore,
    SimilarMatch,
    filter_candidates_by_shape,
    oversized_parcel_values,
    scope_window,
)

logger = logging.getLogger(__name__)


class _WarehouseConnection:
    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql, *args):
        return self._conn.execute(warehouse_sql(sql), *args)

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def __enter__(self):
        self._conn.__enter__()
        return self

    def __exit__(self, *args):
        return self._conn.__exit__(*args)


_SCHEMA = """
CREATE TABLE IF NOT EXISTS parcel_identity (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT NOT NULL,
    track_id INTEGER NOT NULL,
    idx INTEGER,
    status TEXT NOT NULL,
    duplicate_of INTEGER,
    sim_score REAL,
    review_reason TEXT,
    model_name TEXT NOT NULL,
    model_version TEXT NOT NULL,
    area REAL,
    aspect_ratio REAL,
    hu_moments TEXT,
    crop_ref TEXT,
    crop_ref_side TEXT,
    device_name TEXT,
    awb_id INTEGER,
    created_at TEXT NOT NULL,
    oversized_cargo INTEGER NOT NULL DEFAULT 0,
    photo_source TEXT,
    photo_source_side TEXT,
    captured_by TEXT,
    UNIQUE (batch_id, track_id)
);
CREATE TABLE IF NOT EXISTS parcel_embedding (
    identity_id INTEGER NOT NULL,
    model_name TEXT NOT NULL,
    model_version TEXT NOT NULL,
    orientation INTEGER NOT NULL,
    embedding BLOB NOT NULL,
    UNIQUE (identity_id, orientation)
);
CREATE TABLE IF NOT EXISTS review_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    identity_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    operator TEXT NOT NULL,
    reason TEXT,
    sim_score REAL,
    model_version TEXT,
    at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS awb (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    awb_number TEXT NOT NULL,
    hawb_number TEXT,
    part INTEGER,
    total INTEGER,
    label_photo_ref TEXT,
    timecreated TEXT,
    status_ceisa TEXT NOT NULL DEFAULT 'queued',
    ceisa_response TEXT,
    batch_id TEXT,
    status TEXT NOT NULL DEFAULT 'WAITING',
    parcel_id INTEGER,
    paired_at TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS session (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT NOT NULL UNIQUE,
    started_at TEXT NOT NULL,
    stopped_at TEXT
);
CREATE TABLE IF NOT EXISTS clearance_import_log (
    id TEXT PRIMARY KEY,
    warehouse TEXT NOT NULL CHECK (warehouse IN ('cas', 'bgd')),
    uploader_email TEXT NOT NULL,
    uploader_role TEXT NOT NULL,
    pjt_code TEXT,
    filename TEXT NOT NULL,
    sha256 TEXT NOT NULL CHECK (length(sha256) = 64),
    uploaded_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('saved', 'rejected')),
    error TEXT,
    inserted INTEGER NOT NULL,
    updated INTEGER NOT NULL,
    unchanged INTEGER NOT NULL,
    duplicates INTEGER NOT NULL,
    import_type TEXT NOT NULL DEFAULT 'clearance' CHECK (import_type IN ('clearance', 'label'))
);

CREATE TABLE IF NOT EXISTS clearance_import_log_row (
    import_id TEXT NOT NULL REFERENCES clearance_import_log(id),
    row_number INTEGER NOT NULL,
    mawb TEXT NOT NULL,
    hawb TEXT NOT NULL,
    pjt_code TEXT,
    action TEXT NOT NULL CHECK (action IN ('inserted', 'updated', 'unchanged', 'duplicate', 'rejected')),
    before_data TEXT,
    after_data TEXT,
    part INTEGER NOT NULL DEFAULT 0 CHECK (part >= 0),
    PRIMARY KEY (import_id, row_number, part)
);

CREATE INDEX IF NOT EXISTS clearance_import_log_uploader_idx
    ON clearance_import_log (warehouse, uploader_email, uploaded_at DESC, id DESC);

CREATE TABLE IF NOT EXISTS clearance_type (
    warehouse TEXT NOT NULL CHECK (warehouse IN ('cas', 'bgd')),
    mawb TEXT NOT NULL, hawb TEXT NOT NULL, clearance_type TEXT NOT NULL,
    tglawb TEXT, nomor_aju TEXT, pjt_code TEXT,
    PRIMARY KEY (warehouse, mawb, hawb)
);
CREATE INDEX IF NOT EXISTS ix_clearance_type_warehouse_hawb
    ON clearance_type (warehouse, hawb);
CREATE TABLE IF NOT EXISTS xray_device (
    warehouse TEXT NOT NULL UNIQUE CHECK (warehouse IN ('cas', 'bgd')),
    config TEXT NOT NULL,
    device_name TEXT NOT NULL,
    PRIMARY KEY (device_name)
);
CREATE TABLE IF NOT EXISTS xray_machine_catalog (
    warehouse TEXT NOT NULL CHECK (warehouse IN ('cas', 'bgd')),
    machine_id TEXT NOT NULL, name TEXT NOT NULL, config TEXT NOT NULL,
    PRIMARY KEY (warehouse, machine_id)
);
CREATE TABLE IF NOT EXISTS label_print (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mawb TEXT NOT NULL, pcs_mawb INTEGER, hawb TEXT NOT NULL, pcs_hawb INTEGER,
    part INTEGER NOT NULL, airlines_name TEXT, flight_no TEXT, route TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (mawb, hawb, part)
);
"""


def _available_builtin_device_name(conn, warehouse, base_name="Mesin bawaan"):
    names = {row[0] for row in conn.execute(
        """SELECT lower(trim(name)) FROM xray_machine_catalog WHERE warehouse=?
           UNION SELECT lower(trim(device_name)) FROM xray_device""",
        (warehouse,),
    )}
    candidate = base_name
    suffix = 1
    while candidate.lower() in names:
        suffix += 1
        candidate = f"{base_name} {suffix}"
    return candidate


def _migrate_xray_device_primary_key(conn):
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        columns = {row[1]: row[5] for row in conn.execute("PRAGMA table_info(xray_device)")}
        if columns.get("device_name") == 1 and not columns["warehouse"]:
            return
        conn.execute("DROP TRIGGER IF EXISTS unique_xray_catalog_device_name_insert")
        conn.execute("DROP TRIGGER IF EXISTS unique_xray_catalog_device_name_update")
        conn.execute("ALTER TABLE xray_device RENAME TO xray_device_previous")
        conn.execute("""CREATE TABLE xray_device (
            warehouse TEXT NOT NULL UNIQUE CHECK (warehouse IN ('cas', 'bgd')),
            config TEXT NOT NULL,
            device_name TEXT NOT NULL,
            PRIMARY KEY (device_name)
        )""")
        previous_name = "device_name" if "device_name" in columns else "NULL"
        for warehouse, config, name in conn.execute(
            f"SELECT warehouse, config, {previous_name} FROM xray_device_previous ORDER BY ({previous_name} IS NULL), warehouse"
        ):
            if name is None:
                name = _available_builtin_device_name(conn, warehouse)
            elif conn.execute(
                "SELECT 1 FROM xray_device WHERE lower(trim(device_name))=lower(trim(?))", (name,),
            ).fetchone():
                name = _available_builtin_device_name(conn, warehouse, f"{name} ({warehouse.upper()})")
            conn.execute(
                "INSERT INTO xray_device (warehouse, config, device_name) VALUES (?, ?, ?)", (warehouse, config, name),
            )
        conn.execute("DROP TABLE xray_device_previous")


_XRAY_DEVICE_NAME_TRIGGERS = """
CREATE UNIQUE INDEX IF NOT EXISTS unique_xray_device_normalized_name
    ON xray_device (lower(trim(device_name)));

CREATE TRIGGER IF NOT EXISTS unique_xray_default_device_name_insert
BEFORE INSERT ON xray_device WHEN EXISTS (
    SELECT 1 FROM xray_machine_catalog
    WHERE warehouse = NEW.warehouse AND lower(trim(name)) = lower(trim(NEW.device_name))
)
BEGIN SELECT RAISE(ABORT, 'duplicate xray device name'); END;

CREATE TRIGGER IF NOT EXISTS unique_xray_default_device_name_update
BEFORE UPDATE OF device_name ON xray_device
WHEN lower(trim(NEW.device_name)) IS NOT lower(trim(OLD.device_name)) AND EXISTS (
    SELECT 1 FROM xray_machine_catalog
    WHERE warehouse = NEW.warehouse AND lower(trim(name)) = lower(trim(NEW.device_name))
)
BEGIN SELECT RAISE(ABORT, 'duplicate xray device name'); END;

CREATE TRIGGER IF NOT EXISTS unique_xray_catalog_device_name_insert
BEFORE INSERT ON xray_machine_catalog WHEN EXISTS (
    SELECT 1 FROM xray_device
    WHERE warehouse = NEW.warehouse AND lower(trim(device_name)) = lower(trim(NEW.name))
) OR EXISTS (
    SELECT 1 FROM xray_machine_catalog
    WHERE warehouse = NEW.warehouse AND machine_id <> NEW.machine_id
      AND lower(trim(name)) = lower(trim(NEW.name))
)
BEGIN SELECT RAISE(ABORT, 'duplicate xray device name'); END;

CREATE TRIGGER IF NOT EXISTS unique_xray_catalog_device_name_update
BEFORE UPDATE OF name ON xray_machine_catalog
WHEN lower(trim(NEW.name)) IS NOT lower(trim(OLD.name)) AND (
    EXISTS (SELECT 1 FROM xray_device
            WHERE warehouse = NEW.warehouse AND lower(trim(device_name)) = lower(trim(NEW.name)))
    OR EXISTS (SELECT 1 FROM xray_machine_catalog
               WHERE warehouse = NEW.warehouse AND machine_id <> NEW.machine_id
                 AND lower(trim(name)) = lower(trim(NEW.name)))
)
BEGIN SELECT RAISE(ABORT, 'duplicate xray device name'); END;
"""


class SqliteStore(IdentityStore):
    def __init__(self, settings: Settings, path: str | Path | None = None) -> None:
        self._settings = settings
        self._path = str(path or getattr(settings, "sqlite_path", ":memory:"))
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._loop_lock = asyncio.Lock()

    # -- plumbing ----------------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = sqlite3.connect(self._path, check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
            tables = {row[0] for row in self._conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "label_fedex" in tables:
                if "label_print" in tables:
                    self._conn.close()
                    self._conn = None
                    raise RuntimeError("Both label_fedex and label_print exist; resolve before migration")
                self._conn.execute("ALTER TABLE label_fedex RENAME TO label_print")
                tables.add("label_print")
            for name in ("awb", "label_print", "parcel_identity", "parcel_embedding", "review_audit", "session"):
                if name in tables and f"{name}_bgd" in tables:
                    self._conn.close()
                    self._conn = None
                    raise RuntimeError(f"Both {name} and {name}_bgd exist; resolve before migration")
            for name in ("awb", "label_print", "parcel_identity", "parcel_embedding", "review_audit", "session"):
                if name in tables:
                    self._conn.execute(f"ALTER TABLE {name} RENAME TO {name}_bgd")
            self._conn.executescript(warehouse_sql(_SCHEMA, "bgd"))
            self._conn.executescript(warehouse_sql(_SCHEMA, "cas"))
            _migrate_xray_device_primary_key(self._conn)
            self._conn.executescript(_XRAY_DEVICE_NAME_TRIGGERS)
            columns = {row[1] for row in self._conn.execute("PRAGMA table_info(clearance_type)")}
            for column in ("tglawb", "nomor_aju", "pjt_code", "uploaded_by"):
                if column not in columns:
                    self._conn.execute(f"ALTER TABLE clearance_type ADD COLUMN {column} TEXT")
            columns = {row[1] for row in self._conn.execute("PRAGMA table_info(clearance_import_log)")}
            for column in ("client_ip", "browser", "device", "user_agent"):
                if column not in columns:
                    self._conn.execute(f"ALTER TABLE clearance_import_log ADD COLUMN {column} TEXT")
            self._migrate_import_audit(self._conn)
        return _WarehouseConnection(self._conn)

    @staticmethod
    def _migrate_import_audit(conn):
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            headers = {row[1] for row in conn.execute("PRAGMA table_info(clearance_import_log)")}
            if "import_type" not in headers:
                conn.execute("ALTER TABLE clearance_import_log ADD COLUMN import_type TEXT NOT NULL DEFAULT 'clearance' "
                             "CHECK (import_type IN ('clearance', 'label'))")
            columns = {row[1] for row in conn.execute("PRAGMA table_info(clearance_import_log_row)")}
            if "part" not in columns:
                conn.execute("ALTER TABLE clearance_import_log_row RENAME TO clearance_import_log_row_previous")
                conn.execute("""CREATE TABLE clearance_import_log_row (
                    import_id TEXT NOT NULL REFERENCES clearance_import_log(id), row_number INTEGER NOT NULL,
                    mawb TEXT NOT NULL, hawb TEXT NOT NULL, pjt_code TEXT,
                    action TEXT NOT NULL CHECK (action IN ('inserted','updated','unchanged','duplicate','rejected')),
                    before_data TEXT, after_data TEXT, part INTEGER NOT NULL DEFAULT 0 CHECK (part >= 0),
                    PRIMARY KEY (import_id, row_number, part))""")
                conn.execute(f"INSERT INTO clearance_import_log_row ({ROW_COLUMNS}) "
                             "SELECT *, 0 FROM clearance_import_log_row_previous")
                conn.execute("DROP TABLE clearance_import_log_row_previous")
            conn.execute("CREATE INDEX IF NOT EXISTS clearance_import_log_type_order_idx "
                         "ON clearance_import_log (import_type, uploaded_at DESC, id DESC)")

    async def initialize(self) -> None:
        await asyncio.to_thread(self._connect)

        # migrate existing dev databases
        def _migrate() -> None:
            with self._lock:
                conn = self._connect()
                raw = conn._conn
                for table in ("parcel_identity_bgd", "parcel_identity_cas"):
                    cols = {r[1] for r in raw.execute(f"PRAGMA table_info({table})")}
                    if "crop_ref_side" not in cols:
                        raw.execute(f"ALTER TABLE {table} ADD COLUMN crop_ref_side TEXT")
                    if "device_name" not in cols:
                        raw.execute(f"ALTER TABLE {table} ADD COLUMN device_name TEXT")
                    if "machine_id" not in cols:
                        raw.execute(f"ALTER TABLE {table} ADD COLUMN machine_id TEXT")
                    if "oversized_cargo" not in cols:
                        raw.execute(f"ALTER TABLE {table} ADD COLUMN oversized_cargo INTEGER NOT NULL DEFAULT 0")
                    for field in ("photo_source", "photo_source_side", "captured_by"):
                        if field not in cols:
                            raw.execute(f"ALTER TABLE {table} ADD COLUMN {field} TEXT")
                for table in ("awb_bgd", "awb_cas"):
                    cols = {r[1] for r in raw.execute(f"PRAGMA table_info({table})")}
                    if "machine_id" not in cols:
                        raw.execute(f"ALTER TABLE {table} ADD COLUMN machine_id TEXT")
                    if "hawb_number" not in cols:
                        raw.execute(f"ALTER TABLE {table} ADD COLUMN hawb_number TEXT")
                    if "part" not in cols:
                        raw.execute(f"ALTER TABLE {table} ADD COLUMN part INTEGER")
                    if "total" not in cols:
                        raw.execute(f"ALTER TABLE {table} ADD COLUMN total INTEGER")
                    if "label_photo_ref" not in cols:
                        raw.execute(f"ALTER TABLE {table} ADD COLUMN label_photo_ref TEXT")
                    if "timecreated" not in cols:
                        raw.execute(f"ALTER TABLE {table} ADD COLUMN timecreated TEXT")
                    if "status_ceisa" not in cols:
                        raw.execute(f"ALTER TABLE {table} ADD COLUMN status_ceisa TEXT NOT NULL DEFAULT 'queued'")
                    raw.execute(f"UPDATE {table} SET status_ceisa='queued' WHERE status_ceisa='waiting'")
                    if "ceisa_response" not in cols:
                        raw.execute(f"ALTER TABLE {table} ADD COLUMN ceisa_response TEXT")
                    for field in ("reason", "priority", "notes", "requested_by", "requested_at", "queued_at"):
                        if f"rescan_{field}" not in cols:
                            raw.execute(f"ALTER TABLE {table} ADD COLUMN rescan_{field} TEXT")
                for table in ("label_print_bgd", "label_print_cas"):
                    columns = {row[1] for row in raw.execute(f"PRAGMA table_info({table})")}
                    for column in ("pjt_code", "uploaded_by"):
                        if column not in columns:
                            raw.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")
                conn.commit()
                with raw:
                    raw.execute("BEGIN IMMEDIATE")
                    for table in ("label_print_bgd", "label_print_cas"):
                        schema = raw.execute(
                            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
                        ).fetchone()[0]
                        updated_schema = re.sub(
                            r",\s*UNIQUE\s*\(\s*mawb\s*,\s*hawb\s*,\s*part\s*\)",
                            "", schema, flags=re.IGNORECASE,
                        )
                        if updated_schema != schema:
                            sequence = raw.execute("SELECT seq FROM sqlite_sequence WHERE name=?", (table,)).fetchone()
                            raw.execute(f"ALTER TABLE {table} RENAME TO {table}_previous")
                            raw.execute(updated_schema)
                            raw.execute(f"INSERT INTO {table} SELECT * FROM {table}_previous")
                            raw.execute(f"DROP TABLE {table}_previous")
                            if sequence:
                                raw.execute("DELETE FROM sqlite_sequence WHERE name=?", (table,))
                                raw.execute("INSERT INTO sqlite_sequence(name, seq) VALUES (?, ?)", (table, sequence[0]))
                        raw.execute(
                            f"CREATE UNIQUE INDEX IF NOT EXISTS {table}_pjt_unique "
                            f"ON {table}(mawb, hawb, part, COALESCE(pjt_code, ''))"
                        )
                foreign_keys = raw.execute("PRAGMA foreign_keys").fetchone()[0]
                raw.execute("PRAGMA foreign_keys=OFF")
                try:
                    raw.execute("BEGIN IMMEDIATE")
                    for table in ("awb_bgd", "awb_cas"):
                        indexes = list(raw.execute(f'PRAGMA index_list("{table}")'))
                        targets = [i for i in indexes if i[2] and
                                   [r[2] for r in raw.execute(f'PRAGMA index_info("{i[1]}")')] in
                                   (["awb_number"], ["hawb_number"])]
                        if not targets:
                            continue
                        for index in targets:
                            if index[3] == "c":
                                raw.execute('DROP INDEX "' + index[1].replace('"', '""') + '"')
                        if not any(i[3] == "u" for i in targets):
                            continue
                        sql = raw.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()[0]
                        for column in ("awb_number", "hawb_number"):
                            ident = rf'(?:"{column}"|\[{column}\]|`{column}`|\b{column}\b)'
                            sql = re.sub(rf'({ident}\s+[^,]*?)\s+UNIQUE\b(?:\s+ON\s+CONFLICT\s+\w+)?', r'\1', sql, flags=re.I)
                            sql = re.sub(rf',\s*(?:CONSTRAINT\s+\w+\s+)?UNIQUE\s*\(\s*{ident}\s*\)(?:\s+ON\s+CONFLICT\s+\w+)?', '', sql, flags=re.I)
                        sql = re.sub(r'^(CREATE\s+TABLE\s+)(?:IF\s+NOT\s+EXISTS\s+)?(?:"[^"]+"|\[[^]]+\]|`[^`]+`|\w+)', r'\1"_awb_migration"', sql, count=1, flags=re.I)
                        objects = [r[0] for r in raw.execute("SELECT sql FROM sqlite_master WHERE tbl_name=? AND type IN ('index','trigger') AND sql IS NOT NULL", (table,))]
                        seq = raw.execute("SELECT seq FROM sqlite_sequence WHERE name=?", (table,)).fetchone()
                        raw.execute(sql)
                        columns = [r[1] for r in raw.execute(f'PRAGMA table_info("{table}")')]
                        names = ', '.join('"' + c.replace('"', '""') + '"' for c in columns)
                        raw.execute(f'INSERT INTO "_awb_migration" ({names}) SELECT {names} FROM "{table}"')
                        raw.execute(f'DROP TABLE "{table}"')
                        raw.execute(f'ALTER TABLE "_awb_migration" RENAME TO "{table}"')
                        for statement in objects:
                            raw.execute(statement)
                        if seq:
                            raw.execute("INSERT INTO sqlite_sequence(name, seq) SELECT ?, ? WHERE NOT EXISTS (SELECT 1 FROM sqlite_sequence WHERE name=?)", (table, seq[0], table))
                            raw.execute("UPDATE sqlite_sequence SET seq=MAX(seq, ?) WHERE name=?", (seq[0], table))
                        for index in raw.execute(f'PRAGMA index_list("{table}")'):
                            if index[2] and [r[2] for r in raw.execute(f'PRAGMA index_info("{index[1]}")')] in (["awb_number"], ["hawb_number"]):
                                raise RuntimeError(f"Could not remove number uniqueness from {table}")
                    group_keys = ", ".join(key.replace("a.", "") for key in GROUP_KEYS)
                    for table in ("awb_bgd", "awb_cas"):
                        raw.execute(f"CREATE INDEX IF NOT EXISTS ix_{table}_table_group ON {table} ({group_keys})")
                        raw.execute(f"CREATE INDEX IF NOT EXISTS ix_{table}_parcel_capture ON {table} (parcel_id)")
                    for table in ("parcel_identity_bgd", "parcel_identity_cas"):
                        raw.execute(f"DROP INDEX IF EXISTS ix_{table}_daily_xray")
                    if raw.execute("PRAGMA foreign_key_check").fetchone():
                        raise RuntimeError("Foreign key violation after AWB migration")
                    raw.execute("""CREATE TABLE IF NOT EXISTS notification (
                        id INTEGER PRIMARY KEY,
                        warehouse TEXT NOT NULL,
                        kind TEXT NOT NULL,
                        awb_id INTEGER NOT NULL,
                        created_at TEXT NOT NULL,
                        UNIQUE (warehouse, kind, awb_id, created_at)
                    )""")
                    raw.execute("""CREATE TABLE IF NOT EXISTS notification_read (
                        notification_id INTEGER NOT NULL REFERENCES notification(id) ON DELETE CASCADE,
                        email TEXT NOT NULL,
                        read_at TEXT NOT NULL,
                        PRIMARY KEY (notification_id, email)
                    )""")
                    raw.execute("""CREATE TABLE IF NOT EXISTS awb_rescan_archive (
                        warehouse TEXT NOT NULL,
                        awb_id INTEGER NOT NULL,
                        queued_at TEXT NOT NULL,
                        captured_at TEXT,
                        crop_ref TEXT,
                        crop_ref_side TEXT,
                        device_name TEXT,
                        PRIMARY KEY (warehouse, awb_id, queued_at)
                    )""")
                    archive_columns = {row[1] for row in raw.execute("PRAGMA table_info(awb_rescan_archive)")}
                    if "device_name" not in archive_columns:
                        raw.execute("ALTER TABLE awb_rescan_archive ADD COLUMN device_name TEXT")
                        for warehouse in ("bgd", "cas"):
                            raw.execute(f"DROP TRIGGER IF EXISTS record_awb_rescan_archive_{warehouse}")
                    for warehouse in ("bgd", "cas"):
                        table = f"awb_{warehouse}"
                        parcel_table = f"parcel_identity_{warehouse}"
                        raw.execute(f"""CREATE TRIGGER IF NOT EXISTS record_awb_rescan_archive_{warehouse}
                            AFTER UPDATE OF status ON {table}
                            WHEN OLD.status = 'RESCAN' AND NEW.status = 'REWAITING'
                                AND NEW.rescan_queued_at IS NOT NULL
                            BEGIN
                                INSERT OR IGNORE INTO awb_rescan_archive
                                    (warehouse, awb_id, queued_at, captured_at, crop_ref, crop_ref_side, device_name)
                                SELECT '{warehouse}', OLD.id, NEW.rescan_queued_at,
                                       p.created_at, p.crop_ref, p.crop_ref_side, p.device_name
                                FROM {parcel_table} p WHERE p.id = OLD.parcel_id
                                AND (NULLIF(p.crop_ref, '') IS NOT NULL OR NULLIF(p.crop_ref_side, '') IS NOT NULL);
                            END""")
                        raw.execute(f"""INSERT OR IGNORE INTO awb_rescan_archive
                                (warehouse, awb_id, queued_at, captured_at, crop_ref, crop_ref_side, device_name)
                            SELECT ?, a.id, a.rescan_queued_at, p.created_at, p.crop_ref, p.crop_ref_side, p.device_name
                            FROM {table} a JOIN {parcel_table} p ON p.id = a.parcel_id
                            WHERE a.status = 'REWAITING' AND a.rescan_queued_at IS NOT NULL
                            AND (NULLIF(p.crop_ref, '') IS NOT NULL OR NULLIF(p.crop_ref_side, '') IS NOT NULL)""",
                            (warehouse,))
                        raw.execute(f"""INSERT OR IGNORE INTO notification (warehouse, kind, awb_id, created_at)
                            SELECT ?, 'awb.rescan_requested', id, rescan_requested_at FROM {table}
                            WHERE status IN ('RESCAN', 'REWAITING') AND rescan_requested_at IS NOT NULL""", (warehouse,))
                        raw.execute(f"""CREATE TRIGGER IF NOT EXISTS record_rescan_notification_{warehouse}
                            AFTER UPDATE OF status ON {table}
                            WHEN OLD.status <> 'RESCAN' AND NEW.status = 'RESCAN' AND NEW.rescan_requested_at IS NOT NULL
                            BEGIN
                                INSERT OR IGNORE INTO notification (warehouse, kind, awb_id, created_at)
                                VALUES ('{warehouse}', 'awb.rescan_requested', NEW.id, NEW.rescan_requested_at);
                            END""")
                    raw.commit()
                except Exception:
                    raw.rollback()
                    raise
                finally:
                    raw.execute(f"PRAGMA foreign_keys={foreign_keys}")

        await asyncio.to_thread(_migrate)
        logger.info("sqlite store ready at %s", self._path)

    async def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def _now(self) -> str:
        return datetime.now(UTC).isoformat()

    def _next_identity_id(self) -> int:
        assert self._conn is not None
        return self._conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 FROM sqlite_sequence "
            "WHERE name IN ('parcel_identity_bgd', 'parcel_identity_cas')"
        ).fetchone()[0]

    def _next_awb_id(self) -> int:
        assert self._conn is not None
        return self._conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 FROM sqlite_sequence "
            "WHERE name IN ('awb_bgd', 'awb_cas')"
        ).fetchone()[0]

    async def photo_reference_exists(self, ref: str) -> bool:
        def run():
            with self._lock:
                row = self._connect().execute(
                    "SELECT EXISTS (SELECT 1 FROM awb WHERE label_photo_ref = ?) "
                    "OR EXISTS (SELECT 1 FROM parcel_identity WHERE crop_ref = ? OR crop_ref_side = ?) AS found",
                    (ref, ref, ref),
                ).fetchone()
                return bool(row["found"])
        return await asyncio.to_thread(run)

    async def list_photo_references(self) -> list[str]:
        def run():
            with self._lock:
                rows = self._connect().execute(
                    "SELECT label_photo_ref AS ref FROM awb WHERE label_photo_ref IS NOT NULL "
                    "UNION SELECT crop_ref FROM parcel_identity WHERE crop_ref IS NOT NULL "
                    "UNION SELECT crop_ref_side FROM parcel_identity WHERE crop_ref_side IS NOT NULL"
                ).fetchall()
                return [row["ref"] for row in rows]
        return await asyncio.to_thread(run)

    async def photo_recovery_metadata(self, ref: str):
        def run():
            with self._lock:
                rows = self._connect().execute(
                    "SELECT i.id AS identity_id, i.crop_ref, i.crop_ref_side, i.awb_id, "
                    "a.* "
                    "FROM parcel_identity i LEFT JOIN awb a ON a.id=i.awb_id "
                    "WHERE i.crop_ref=? OR i.crop_ref_side=?", (ref, ref)).fetchall()
                if len(rows) != 1:
                    raise ValueError("photo has ambiguous parcel ownership")
                row = rows[0]
                if (row["crop_ref"] == ref) == (row["crop_ref_side"] == ref):
                    raise ValueError("photo has ambiguous view")
                if row["awb_id"] is not None and (row["id"] is None or row["status"] != "PAIRED" or row["parcel_id"] != row["identity_id"]):
                    raise ValueError("photo has inconsistent AWB ownership")
                return ("top" if row["crop_ref"] == ref else "side", _map_awb_row(row) if row["awb_id"] is not None else None)
        return await asyncio.to_thread(run)

    async def photo_references_existing(self, refs: list[str]) -> set[str]:
        if not refs:
            return set()
        def run():
            placeholders = ",".join("?" for _ in refs)
            with self._lock:
                rows = self._connect().execute(
                    f"SELECT label_photo_ref AS ref FROM awb WHERE label_photo_ref IN ({placeholders}) "
                    f"UNION SELECT crop_ref FROM parcel_identity WHERE crop_ref IN ({placeholders}) "
                    f"UNION SELECT crop_ref_side FROM parcel_identity WHERE crop_ref_side IN ({placeholders})",
                    (*refs, *refs, *refs),
                ).fetchall()
                return {row["ref"] for row in rows}
        return await asyncio.to_thread(run)

    async def get_xray_device(self, warehouse: str) -> str | None:
        def run():
            with self._lock:
                row = self._connect().execute(
                    "SELECT config FROM xray_device WHERE warehouse=?", (warehouse,),
                ).fetchone()
                return row[0] if row else None

        return await asyncio.to_thread(run)

    async def save_xray_device(self, warehouse: str, config: str, *, overwrite: bool = True, device_name: str | None = None) -> None:
        def run():
            with self._lock, self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute("SELECT device_name FROM xray_device WHERE warehouse=?", (warehouse,)).fetchone()
                if row is not None:
                    if overwrite:
                        conn.execute(
                            "UPDATE xray_device SET config=?, device_name=COALESCE(?, device_name) WHERE warehouse=?",
                            (config, device_name, warehouse),
                        )
                    return
                name = device_name if device_name is not None else _available_builtin_device_name(conn, warehouse)
                conn.execute(
                    "INSERT INTO xray_device (warehouse, config, device_name) VALUES (?, ?, ?)",
                    (warehouse, config, name),
                )

        await asyncio.to_thread(run)

    async def list_xray_machines(self, warehouse: str) -> list[dict]:
        def run():
            with self._lock:
                return [dict(row) for row in self._connect().execute(
                    "SELECT machine_id, name, config FROM xray_machine_catalog WHERE warehouse=? ORDER BY machine_id",
                    (warehouse,),
                )]
        return await asyncio.to_thread(run)

    async def get_xray_machine(self, warehouse: str, machine_id: str) -> dict | None:
        def run():
            with self._lock:
                conn = self._connect()
                if machine_id == "DEFAULT":
                    row = conn.execute(
                        "SELECT 'DEFAULT' AS machine_id, device_name AS name, config FROM xray_device WHERE warehouse=?",
                        (warehouse,),
                    ).fetchone()
                else:
                    row = conn.execute(
                        "SELECT machine_id, name, config FROM xray_machine_catalog WHERE warehouse=? AND machine_id=?",
                        (warehouse, machine_id),
                    ).fetchone()
                return dict(row) if row else None
        return await asyncio.to_thread(run)

    async def write_xray_machine(self, warehouse: str, machine_id: str, name: str, config: str,
                                 *, create: bool = False) -> bool:
        def run():
            with self._lock, self._connect() as conn:
                if create:
                    return conn.execute(
                        """INSERT INTO xray_machine_catalog (warehouse, machine_id, name, config)
                           VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING""",
                        (warehouse, machine_id, name, config),
                    ).rowcount == 1
                return conn.execute(
                    "UPDATE xray_machine_catalog SET name=?, config=? WHERE warehouse=? AND machine_id=?",
                    (name, config, warehouse, machine_id),
                ).rowcount == 1
        return await asyncio.to_thread(run)

    async def list_clearance_types(self, pjt_code: str | None = None, *, owner: str | None = None):
        def run():
            with self._lock:
                return [dict(row) for row in self._connect().execute(
                    "SELECT mawb, tglawb, hawb, nomor_aju, clearance_type, pjt_code FROM clearance_type WHERE warehouse=? AND (? IS NULL OR pjt_code=?) AND (? IS NULL OR uploaded_by=?) ORDER BY hawb, mawb",
                    (current_warehouse(), pjt_code, pjt_code, owner, owner),
                )]
        return await asyncio.to_thread(run)

    async def clearance_types_by_hawb(self, hawbs: list[str]):
        def lookup():
            rows = []
            with self._lock:
                conn = self._connect()
                for start in range(0, len(hawbs), 500):
                    chunk = hawbs[start:start + 500]
                    placeholders = ",".join("?" for _ in chunk)
                    rows.extend(conn.execute(
                        f"""SELECT mawb, hawb, clearance_type, pjt_code FROM clearance_type
                            WHERE warehouse=? AND hawb IN ({placeholders})""",
                        (current_warehouse(), *chunk),
                    ).fetchall())
            return rows

        return await asyncio.to_thread(lookup)

    async def delete_clearance_type(self, mawb: str, hawb: str, *, pjt_code: str | None = None, owner: str | None = None) -> bool:
        return bool(await self.delete_clearance_types([(mawb, hawb)], pjt_code=pjt_code, owner=owner))

    async def delete_clearance_types(self, keys: list[tuple[str, str]], *, pjt_code: str | None = None, owner: str | None = None) -> int:
        def run():
            warehouse = current_warehouse()
            with self._lock, self._connect() as conn:
                return conn.executemany(
                    "DELETE FROM clearance_type WHERE warehouse=? AND mawb=? AND hawb=? AND (? IS NULL OR pjt_code=?) AND (? IS NULL OR uploaded_by=?)",
                    ((warehouse, mawb, hawb, pjt_code, pjt_code, owner, owner) for mawb, hawb in keys),
                ).rowcount

        return await asyncio.to_thread(run)

    async def import_clearance_types(self, rows, duplicates, metadata, *, pjt_code=None, error=None, owner=None):
        def run():
            warehouse = current_warehouse()
            with self._lock:
                conn = self._connect()
                with conn:
                    existing = {}
                    if error is None:
                        conn.execute("BEGIN IMMEDIATE")
                        keys = json.dumps([[row[1], row[2]] for row in rows])
                        records = conn.execute(
                            """SELECT entry.mawb, entry.hawb, entry.clearance_type, entry.tglawb,
                                      entry.nomor_aju, entry.pjt_code, entry.uploaded_by
                               FROM json_each(?) AS keys JOIN clearance_type AS entry
                                 ON entry.mawb=json_extract(keys.value, '$[0]')
                                AND entry.hawb=json_extract(keys.value, '$[1]')
                               WHERE entry.warehouse=?""",
                            (keys, warehouse),
                        )
                        records_by_key = {(row["mawb"], row["hawb"]): row for row in records}
                        existing = {key: tuple(row)[2:-1] for key, row in records_by_key.items()}
                        check_import_owner(rows, records_by_key, owner)
                    writes, audit = classify_rows(rows, duplicates, existing, pjt_code, error)
                    numbers = cn1_aju_numbers(rows, writes, existing) if error is None else {}
                    if numbers:
                        matches = conn.execute(
                            """SELECT mawb, hawb, TRIM(nomor_aju) FROM clearance_type
                               WHERE warehouse=? AND UPPER(TRIM(clearance_type))='CN1'
                                 AND TRIM(nomor_aju) IN (SELECT value FROM json_each(?))""",
                            (warehouse, json.dumps(list(numbers))),
                        )
                        check_existing_cn1_aju(rows, numbers, matches)
                    if writes:
                        conn.executemany(
                            """INSERT INTO clearance_type (warehouse, mawb, hawb, clearance_type, tglawb, nomor_aju, pjt_code, uploaded_by)
                               VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                               ON CONFLICT (warehouse, mawb, hawb) DO UPDATE SET
                                   clearance_type=excluded.clearance_type, tglawb=excluded.tglawb,
                                   nomor_aju=excluded.nomor_aju, pjt_code=excluded.pjt_code""",
                            [(warehouse, *row, metadata[2]) for row in writes],
                        )
                    return self._write_import_audit(conn, metadata, audit, error)

        return await asyncio.to_thread(run)

    @staticmethod
    def _write_import_audit(conn, metadata, audit, error, import_type="clearance"):
        header, details, totals = audit_values(metadata, audit, error, import_type)
        conn.execute(
            f"INSERT INTO clearance_import_log ({HEADER_COLUMNS}) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (*header[:7], header[7].isoformat(), *header[8:]),
        )
        conn.executemany(
            f"INSERT INTO clearance_import_log_row ({ROW_COLUMNS}) VALUES (?,?,?,?,?,?,?,?,?)", details,
        )
        return totals

    async def excel_import_history(self, email, offset, import_id=None, *, filters=None, import_type="clearance"):
        def run():
            with self._lock:
                conn = self._connect()
                scope = "import_type=? AND warehouse=? AND uploader_email=?" if email is not None else "import_type=?"
                args = (import_type, current_warehouse(), email) if email is not None else (import_type,)
                upload = None
                if import_id is None:
                    table = "clearance_import_log"
                    params = list(args)

                    def bind(value):
                        params.append(value)
                        return "?"

                    conditions = filters.conditions(bind, contains) if filters else []
                    where = "WHERE " + " AND ".join([scope, *conditions])
                    args = params
                    order = "uploaded_at DESC, id DESC"
                else:
                    table = "clearance_import_log_row"
                    upload = conn.execute(
                        f"SELECT * FROM clearance_import_log WHERE {scope} AND id=?", (*args, import_id),
                    ).fetchone()
                    if upload is None:
                        return {"items": [], "total": 0, "upload": None}
                    where = "WHERE import_id=?"
                    order = "row_number, part"
                    args = (import_id,)
                total = conn.execute(f"SELECT count(*) FROM {table} {where}", args).fetchone()[0]
                records = conn.execute(
                    f"SELECT * FROM {table} {where} ORDER BY {order} LIMIT 20 OFFSET ?", (*args, offset),
                )
                return {"items": [dict(row) for row in records], "total": total, "upload": dict(upload) if upload else None}

        return await asyncio.to_thread(run)

    async def list_labels(self, pjt_code=None, *, owner=None):
        def run():
            with self._lock:
                rows = self._connect().execute(
                    """SELECT * FROM label_print WHERE (? IS NULL OR pjt_code=?)
                         AND (? IS NULL OR uploaded_by=?) ORDER BY created_at DESC, id DESC""",
                    (pjt_code, pjt_code, owner, owner),
                )
                return [{key: row[key] for key in row.keys() if key != "uploaded_by"} for row in rows]
        return await asyncio.to_thread(run)

    async def label_mawbs(self, hawb_number: str) -> list[str]:
        def run():
            with self._lock:
                return [row[0] for row in self._connect().execute(
                    "SELECT DISTINCT mawb FROM label_print WHERE hawb=? ORDER BY mawb", (hawb_number,)
                )]
        return await asyncio.to_thread(run)

    async def import_labels(self, rows, pjt_code=None, *, metadata=None, error=None, row_codes=None):
        def run():
            inserted = updated = 0
            with self._lock:
                conn = self._connect()
                with conn:
                    conn.execute("BEGIN IMMEDIATE")
                    writes = rows
                    if metadata is not None:
                        records = []
                        if error is None and rows:
                            keys = json.dumps(list({label_audit_key(row[1:]) for row in rows}))
                            records = conn.execute(
                                """SELECT l.mawb, l.hawb, l.part, l.pcs_mawb, l.pcs_hawb, l.airlines_name, l.flight_no, l.route, l.pjt_code, l.uploaded_by
                                   FROM json_each(?) AS keys JOIN label_print AS l
                                     ON l.mawb=json_extract(keys.value, '$[0]')
                                    AND l.hawb=json_extract(keys.value, '$[1]')
                                    AND l.part=json_extract(keys.value, '$[2]')
                                   WHERE ? OR COALESCE(l.pjt_code, '')=COALESCE(?, '')""",
                                (keys, row_codes is not None, pjt_code),
                            )
                        if row_codes is None:
                            existing = {tuple(row)[:3]: tuple(row)[3:-2] for row in records}
                            writes, audit = classify_label_rows(rows, existing, pjt_code, error)
                            writes = [(*row, pjt_code) for row in writes]
                        else:
                            writes, audit = classify_owned_label_rows(rows, records, row_codes, metadata[2], error)
                    query = """INSERT INTO label_print
                        (mawb, pcs_mawb, hawb, pcs_hawb, part, airlines_name, flight_no, route, pjt_code, uploaded_by)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT (mawb, hawb, part, COALESCE(pjt_code, '')) DO UPDATE SET
                        pcs_mawb=excluded.pcs_mawb, pcs_hawb=excluded.pcs_hawb,
                        airlines_name=excluded.airlines_name, flight_no=excluded.flight_no,
                        route=excluded.route, updated_at=CURRENT_TIMESTAMP"""
                    if metadata is not None:
                        conn.executemany(warehouse_sql(query), [(*row, metadata[2]) for row in writes])
                        totals = self._write_import_audit(conn, metadata, audit, error, "label")
                        conflicts = totals["updated"] + totals["unchanged"] + totals["duplicates"]
                        return {**totals, "id": metadata[0], "imported": totals["inserted"],
                                "changed": totals["updated"], "updated": conflicts, "skipped": conflicts}
                    for row in writes:
                        exists = conn.execute(
                            "SELECT 1 FROM label_print WHERE mawb=? AND hawb=? AND part=? AND pjt_code IS ?",
                            (row[0], row[2], row[4], pjt_code),
                        ).fetchone()
                        conn.execute(query, (*row, pjt_code, None))
                        if exists:
                            updated += 1
                        else:
                            inserted += 1
            return {"imported": inserted, "updated": updated, "skipped": updated}
        return await asyncio.to_thread(run)

    async def delete_labels(self, ids, pjt_code=None, *, owner=None):
        def run():
            with self._lock:
                conn = self._connect()
                with conn:
                    return sum(conn.execute(
                        "DELETE FROM label_print WHERE id=? AND (? IS NULL OR pjt_code=?) AND (? IS NULL OR uploaded_by=?)",
                        (id_, pjt_code, pjt_code, owner, owner),
                    ).rowcount for id_ in ids)
        return await asyncio.to_thread(run)

    # -- mapping ------------------------------------------------------------
    @staticmethod
    def _map_identity(row: sqlite3.Row, awb_number: str | None = None) -> IdentityRecord:
        return IdentityRecord(
            id=row["id"],
            batch_id=row["batch_id"],
            track_id=row["track_id"],
            status=row["status"],
            idx=row["idx"],
            duplicate_of=row["duplicate_of"],
            sim_score=row["sim_score"],
            review_reason=row["review_reason"],
            model_name=row["model_name"],
            model_version=row["model_version"],
            area=row["area"],
            aspect_ratio=row["aspect_ratio"],
            hu_moments=json.loads(row["hu_moments"]) if row["hu_moments"] else [],
            crop_ref=row["crop_ref"],
            crop_ref_side=row["crop_ref_side"],
            device_name=row["device_name"],
            awb_id=row["awb_id"],
            awb_number=awb_number,
            created_at=datetime.fromisoformat(row["created_at"]) if row["created_at"] else None,
            **oversized_parcel_values(row),
        )

    # -- parcels -------------------------------------------------------------
    async def get_by_track(self, batch_id: str, track_id: int) -> IdentityRecord | None:
        return await asyncio.to_thread(self._get_by_track, batch_id, track_id)

    def _get_by_track(self, batch_id: str, track_id: int) -> IdentityRecord | None:
        with self._lock:
            conn = self._connect()
            row = conn.execute(
                "SELECT * FROM parcel_identity WHERE batch_id=? AND track_id=?", (batch_id, track_id)
            ).fetchone()
            if row is None:
                return None
            awb_number = None
            if row["awb_id"]:
                arow = conn.execute("SELECT awb_number FROM awb WHERE id=?", (row["awb_id"],)).fetchone()
                awb_number = arow["awb_number"] if arow else None
            return self._map_identity(row, awb_number)

    async def get(self, identity_id: int) -> IdentityRecord | None:
        return await asyncio.to_thread(self._get, identity_id)

    async def get_many_metadata(self, identity_ids: list[int]) -> dict[int, IdentityRecord]:
        if not identity_ids:
            return {}

        def run():
            with self._lock:
                rows = self._connect().execute(
                    "SELECT id, batch_id, track_id, status, idx, sim_score, crop_ref, crop_ref_side, created_at, device_name, "
                    "oversized_cargo, photo_source, photo_source_side, captured_by "
                    "FROM parcel_identity WHERE id IN (SELECT value FROM json_each(?))",
                    (json.dumps(identity_ids),),
                ).fetchall()
            return {row["id"]: IdentityRecord(
                id=row["id"], batch_id=row["batch_id"], track_id=row["track_id"],
                status=row["status"], idx=row["idx"], sim_score=row["sim_score"],
                crop_ref=row["crop_ref"], crop_ref_side=row["crop_ref_side"], device_name=row["device_name"],
                created_at=datetime.fromisoformat(row["created_at"]) if row["created_at"] else None,
                **oversized_parcel_values(row),
            ) for row in rows}

        return await asyncio.to_thread(run)

    def _get(self, identity_id: int) -> IdentityRecord | None:
        with self._lock:
            conn = self._connect()
            row = conn.execute("SELECT * FROM parcel_identity WHERE id=?", (identity_id,)).fetchone()
            if row is None:
                return None
            awb_number = None
            if row["awb_id"]:
                arow = conn.execute("SELECT awb_number FROM awb WHERE id=?", (row["awb_id"],)).fetchone()
                awb_number = arow["awb_number"] if arow else None
            return self._map_identity(row, awb_number)

    def _find_similar_sync(
        self,
        embedding: np.ndarray,
        *,
        model_name: str,
        model_version: str,
        batch_id: str,
        exclude_id: int | None,
        shape: ShapeFeatures | None,
    ) -> list[SimilarMatch]:
        cfg = self._settings.dedup
        batch_filter, since = scope_window(cfg, batch_id)
        with self._lock:
            conn = self._connect()
            query = (
                "SELECT p.*, e.orientation, e.embedding AS emb FROM parcel_identity p "
                "JOIN parcel_embedding e ON e.identity_id = p.id "
                "WHERE e.model_name=? AND e.model_version=?"
            )
            params: list = [model_name, model_version]
            if batch_filter is not None:
                query += " AND p.batch_id=?"
                params.append(batch_filter)
            if since is not None:
                query += " AND p.created_at>=?"
                params.append(since.isoformat())
            if exclude_id is not None:
                query += " AND p.id<>?"
                params.append(exclude_id)
            rows = conn.execute(query, params).fetchall()
        matches: dict[int, SimilarMatch] = {}
        for row in rows:
            if row["emb"] is None:
                continue
            emb = np.frombuffer(row["emb"], dtype=np.float32)
            denom = float(np.linalg.norm(emb) * np.linalg.norm(embedding))
            sim = float(emb @ embedding / denom) if denom > 0 else 0.0
            rec = self._map_identity({k: row[k] for k in row.keys() if k not in ("orientation", "emb")})
            if rec.id not in matches or sim > matches[rec.id].similarity:
                matches[rec.id] = SimilarMatch(rec, sim, row["orientation"])
        kept = filter_candidates_by_shape(list(matches.values()), shape, cfg)
        kept.sort(key=lambda m: m.similarity, reverse=True)
        return kept[: cfg.top_k]

    async def find_similar(
        self,
        embedding: np.ndarray,
        *,
        model_name: str,
        model_version: str,
        batch_id: str,
        exclude_id: int | None = None,
        shape: ShapeFeatures | None = None,
    ) -> list[SimilarMatch]:
        return await asyncio.to_thread(
            self._find_similar_sync,
            embedding,
            model_name=model_name,
            model_version=model_version,
            batch_id=batch_id,
            exclude_id=exclude_id,
            shape=shape,
        )

    async def insert_identity(
        self,
        *,
        batch_id: str,
        track_id: int,
        status: str,
        embedding: np.ndarray | None,
        model_name: str,
        model_version: str,
        shape: ShapeFeatures,
        crop_ref: str | None,
        sim_score: float | None = None,
        duplicate_of: int | None = None,
        review_reason: str | None = None,
        device_name: str | None = None,
        machine_id: str | None = None,
    ) -> IdentityRecord:
        return await asyncio.to_thread(
            self._insert_identity_sync,
            batch_id=batch_id,
            track_id=track_id,
            status=status,
            embedding=embedding,
            model_name=model_name,
            model_version=model_version,
            shape=shape,
            crop_ref=crop_ref,
            sim_score=sim_score,
            duplicate_of=duplicate_of,
            review_reason=review_reason,
            device_name=device_name,
            machine_id=machine_id,
        )

    def _insert_identity_sync(
        self,
        *,
        batch_id: str,
        track_id: int,
        status: str,
        embedding: np.ndarray | None,
        model_name: str,
        model_version: str,
        shape: ShapeFeatures,
        crop_ref: str | None,
        sim_score: float | None,
        duplicate_of: int | None,
        review_reason: str | None,
        device_name: str | None = None,
        machine_id: str | None = None,
    ) -> IdentityRecord:
        with self._lock:
            conn = self._connect()
            if duplicate_of is not None and self._get(duplicate_of) is None:
                raise ValueError("duplicate target not found in warehouse")
            try:
                conn.execute("BEGIN IMMEDIATE")
                cur = conn.execute(
                    """
                    INSERT INTO parcel_identity
                        (id, batch_id, track_id, status, duplicate_of, sim_score, review_reason,
                         model_name, model_version, area, aspect_ratio, hu_moments, crop_ref, created_at, device_name,
                         machine_id)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        self._next_identity_id(), batch_id,
                        track_id,
                        status,
                        duplicate_of,
                        sim_score,
                        review_reason,
                        model_name,
                        model_version,
                        shape.area,
                        shape.aspect_ratio,
                        json.dumps(shape.hu),
                        crop_ref,
                        self._now(),
                        device_name,
                        machine_id,
                    ),
                )
                identity_id = cur.lastrowid
                if embedding is not None:
                    conn.execute(
                        "INSERT INTO parcel_embedding (identity_id, model_name, model_version, orientation, embedding)"
                        " VALUES (?,?,?,0,?)",
                        (identity_id, model_name, model_version, embedding.astype(np.float32).tobytes()),
                    )
                conn.commit()
            except sqlite3.IntegrityError as exc:
                conn.rollback()
                raise DuplicateIdentityError(
                    f"identity (batch={batch_id}, track={track_id}) already exists"
                ) from exc
            except Exception:
                conn.rollback()
                raise
        rec = self._get(identity_id)
        assert rec is not None
        return rec

    def _next_idx_sync(self, conn: sqlite3.Connection, batch_id: str) -> int:
        row = conn.execute(
            "SELECT COALESCE(MAX(idx), -1) + 1 AS nxt FROM parcel_identity WHERE batch_id=? AND idx IS NOT NULL",
            (batch_id,),
        ).fetchone()
        return int(row["nxt"])

    def _pair_next_awb_sync(
        self, conn: sqlite3.Connection, parcel_id: int, batch_id: str, rescan_awb_id: int | None = None,
        machine_id: str | None = None,
    ) -> AwbRecord | None:
        # A machine pairs only from its own queue; NULL rows predate per-machine queues.
        row = conn.execute(
            "SELECT id, status FROM awb WHERE status IN ('WAITING', 'REWAITING') AND (batch_id IS NULL OR batch_id=?)"
            " AND (? IS NULL OR machine_id IS NULL OR machine_id=?)"
            " ORDER BY COALESCE(rescan_queued_at, created_at), id LIMIT 1",
            (batch_id, machine_id, machine_id),
        ).fetchone()
        if row is None or (rescan_awb_id is not None and (row["id"], row["status"]) != (rescan_awb_id, "REWAITING")):
            return None
        conn.execute(
            """UPDATE awb SET status='PAIRED', parcel_id=?, paired_at=?,
               status_ceisa=CASE WHEN status='REWAITING' THEN 'queued' ELSE status_ceisa END,
               ceisa_response=CASE WHEN status='REWAITING' THEN NULL ELSE ceisa_response END
               WHERE id=?""",
            (parcel_id, self._now(), row["id"]),
        )
        conn.execute("UPDATE parcel_identity SET awb_id=NULL WHERE awb_id=? AND id<>?", (row["id"], parcel_id))
        conn.execute("UPDATE parcel_identity SET awb_id=? WHERE id=?", (row["id"], parcel_id))
        return _map_awb_row(conn.execute("SELECT * FROM awb WHERE id=?", (row["id"],)).fetchone())

    def _finalize_new_sync(self, **kw) -> tuple[IdentityRecord, AwbRecord | None]:
        with self._lock:
            conn = self._connect()
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT id FROM parcel_identity WHERE batch_id=? AND track_id=?",
                (kw["batch_id"], kw["track_id"]),
            ).fetchone()
            if existing:
                conn.commit()
                return self._get(existing["id"]), None  # idempotent re-delivery
            idx = self._next_idx_sync(conn, kw["batch_id"])
            try:
                cur = conn.execute(
                    """
                    INSERT INTO parcel_identity
                        (id, batch_id, track_id, idx, status, sim_score, model_name, model_version,
                         area, aspect_ratio, hu_moments, crop_ref, created_at, crop_ref_side, device_name,
                         machine_id)
                    VALUES (?,?,?,?,'NEW',?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        self._next_identity_id(), kw["batch_id"],
                        kw["track_id"],
                        idx,
                        kw["sim_score"],
                        kw["model_name"],
                        kw["model_version"],
                        kw["shape"].area,
                        kw["shape"].aspect_ratio,
                        json.dumps(kw["shape"].hu),
                        kw["crop_ref"],
                        self._now(),
                        kw.get("crop_ref_side"),
                        kw.get("device_name"),
                        kw.get("machine_id"),
                    ),
                )
                identity_id = cur.lastrowid
                conn.execute(
                    "INSERT INTO parcel_embedding (identity_id, model_name, model_version, orientation, embedding)"
                    " VALUES (?,?,?,0,?)",
                    (
                        identity_id,
                        kw["model_name"],
                        kw["model_version"],
                        kw["embedding"].astype(np.float32).tobytes(),
                    ),
                )
                awb = self._pair_next_awb_sync(
                    conn, identity_id, kw["batch_id"], kw.get("rescan_awb_id"), kw.get("machine_id"))
                if (kw["require_awb"] or kw.get("rescan_awb_id") is not None) and awb is None:
                    raise AwbRequiredError("no WAITING AWB available for NEW parcel")
                conn.commit()
            except sqlite3.IntegrityError as exc:
                conn.rollback()
                raise DuplicateIdentityError(
                    f"identity (batch={kw['batch_id']}, track={kw['track_id']}) already exists"
                ) from exc
            except Exception:
                conn.rollback()
                raise
        rec = self._get(identity_id)
        assert rec is not None
        return rec, awb

    async def finalize_new(self, **kw) -> tuple[IdentityRecord, AwbRecord | None]:
        async with self._loop_lock:
            return await asyncio.to_thread(self._finalize_new_sync, **kw)

    def _promote_sync(self, identity_id: int, require_awb: bool) -> tuple[IdentityRecord, AwbRecord | None]:
        with self._lock:
            conn = self._connect()
            row = conn.execute(
                "SELECT batch_id, review_reason, machine_id FROM parcel_identity WHERE id=? AND status='REVIEW'",
                (identity_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"identity {identity_id} not found")
            idx = self._next_idx_sync(conn, row["batch_id"])
            conn.execute(
                "UPDATE parcel_identity SET status='NEW', idx=?, review_reason=NULL WHERE id=?",
                (idx, identity_id),
            )
            guarded = (row["review_reason"] or "").startswith("SELECTED_CAPTURE_")
            awb = None if guarded else self._pair_next_awb_sync(
                conn, identity_id, row["batch_id"], machine_id=row["machine_id"])
            if require_awb and awb is None and not guarded:
                conn.rollback()
                raise AwbRequiredError("no WAITING AWB available for promoted parcel")
            conn.execute(
                "INSERT INTO review_audit (identity_id, action, operator, reason, model_version, at)"
                " VALUES (?,?,?,?,?,?)",
                (identity_id, "NOT_DUPLICATE", "operator", "resolved to NEW", None, self._now()),
            )
            conn.commit()
        rec = self._get(identity_id)
        assert rec is not None
        return rec, awb

    async def promote_to_new(
        self, identity_id: int, *, require_awb: bool
    ) -> tuple[IdentityRecord, AwbRecord | None]:
        async with self._loop_lock:
            return await asyncio.to_thread(self._promote_sync, identity_id, require_awb)

    async def resolve(
        self, identity_id: int, action: str, operator: str, reason: str | None
    ) -> IdentityRecord | None:
        if action not in ("CONFIRM_DUPLICATE", "RESCAN_INTENTIONAL"):
            raise ValueError(f"invalid resolve action: {action!r}")
        target = await self.confirm_duplicate_target(identity_id)
        await asyncio.to_thread(
            self._resolve_sync, identity_id, action, operator, reason, target.id if target else None
        )
        return await self.get(identity_id)

    def _resolve_sync(
        self, identity_id: int, action: str, operator: str, reason: str | None, duplicate_of: int | None
    ) -> None:
        with self._lock:
            conn = self._connect()
            if self._get(identity_id) is None:
                return
            conn.execute(
                "UPDATE parcel_identity SET status='DUPLICATE', duplicate_of=COALESCE(duplicate_of, ?) WHERE id=?",
                (duplicate_of, identity_id),
            )
            conn.execute(
                "INSERT INTO review_audit (identity_id, action, operator, reason, at) VALUES (?,?,?,?,?)",
                (identity_id, action, operator, reason, self._now()),
            )
            conn.commit()

    def _pending_reviews_sync(self) -> list[IdentityRecord]:
        with self._lock:
            conn = self._connect()
            rows = conn.execute(
                "SELECT id FROM parcel_identity WHERE status='REVIEW' ORDER BY created_at"
            ).fetchall()
        return [r for r in (self._get(row["id"]) for row in rows) if r is not None]

    async def pending_reviews(self) -> list[IdentityRecord]:
        return await asyncio.to_thread(self._pending_reviews_sync)

    async def confirm_duplicate_target(self, identity_id: int) -> IdentityRecord | None:
        rec = await self.get(identity_id)
        if rec is None or rec.duplicate_of is None:
            return None
        return await self.get(rec.duplicate_of)

    async def add_side_capture(
        self,
        identity_id: int,
        embedding: np.ndarray | None,
        crop_ref: str,
        *,
        model_name: str,
        model_version: str,
    ) -> None:
        def _run() -> None:
            with self._lock:
                conn = self._connect()
                if self._get(identity_id) is None:
                    return
                conn.execute("UPDATE parcel_identity SET crop_ref_side=? WHERE id=?", (crop_ref, identity_id))
                if embedding is not None:
                    conn.execute(
                        "INSERT OR IGNORE INTO parcel_embedding (identity_id, model_name, model_version, orientation, embedding)"
                        " VALUES (?,?,?,?,?)",
                        (identity_id, model_name, model_version, 1, embedding.astype(np.float32).tobytes()),
                    )
                conn.commit()

        await asyncio.to_thread(_run)

    async def list_audit(self, identity_id: int) -> list[dict]:
        def _run() -> list[dict]:
            with self._lock:
                conn = self._connect()
                rows = conn.execute(
                    "SELECT at, action, operator, reason, sim_score FROM review_audit"
                    " WHERE identity_id=? ORDER BY at DESC",
                    (identity_id,),
                ).fetchall()
                return [dict(r) for r in rows]

        return await asyncio.to_thread(_run)

    async def insert_audit(
        self,
        identity_id: int,
        action: str,
        operator: str,
        reason: str | None,
        sim_score: float | None,
        model_version: str | None,
    ) -> None:
        await asyncio.to_thread(
            self._insert_audit_sync, identity_id, action, operator, reason, sim_score, model_version
        )

    def _insert_audit_sync(self, identity_id, action, operator, reason, sim_score, model_version) -> None:
        with self._lock:
            conn = self._connect()
            if self._get(identity_id) is None:
                return
            conn.execute(
                "INSERT INTO review_audit (identity_id, action, operator, reason, sim_score, model_version, at)"
                " VALUES (?,?,?,?,?,?,?)",
                (identity_id, action, operator, reason, sim_score, model_version, self._now()),
            )
            conn.commit()

    async def last_idx(self, batch_id: str) -> int:
        def _run() -> int:
            with self._lock:
                conn = self._connect()
                row = conn.execute(
                    "SELECT COALESCE(MAX(idx), -1) AS m FROM parcel_identity WHERE batch_id=? AND idx IS NOT NULL",
                    (batch_id,),
                ).fetchone()
                return int(row["m"])

        return await asyncio.to_thread(_run)

    # -- AWBs ------------------------------------------------------------------
    async def insert_awb(
        self,
        awb_number: str,
        batch_id: str | None = None,
        hawb_number: str | None = None,
        part: int | None = None,
        total: int | None = None,
        *,
        qr_scanned: bool = False,
        machine_id: str | None = None,
    ) -> AwbRecord:
        return await asyncio.to_thread(
            self._insert_awb_sync, awb_number, batch_id, hawb_number, part, total, qr_scanned, machine_id,
        )

    def _insert_awb_sync(
        self,
        awb_number: str,
        batch_id: str | None,
        hawb_number: str | None,
        part: int | None,
        total: int | None,
        qr_scanned: bool,
        machine_id: str | None = None,
    ) -> AwbRecord:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                now = self._now()
                cursor = conn.execute(
                    "INSERT INTO awb (id, awb_number, batch_id, hawb_number, part, total, created_at, "
                    "timecreated, status_ceisa, machine_id) VALUES (?,?,?,?,?,?,?,?,'queued',?)",
                    (self._next_awb_id(), awb_number, batch_id, hawb_number, part, total, now,
                     now if qr_scanned else None, machine_id),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            row = conn.execute("SELECT * FROM awb WHERE id=?", (cursor.lastrowid,)).fetchone()
        return _map_awb_row(row)

    async def save_oversized_capture(self, awb_id, *, awb_number, hawb_number, part, total, batch_id,
                                     crop_refs, sources, by):
        def run():
            with self._lock:
                conn = self._connect()
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    now = self._now()
                    target = awb_id
                    if target is None:
                        target = conn.execute(
                            "INSERT INTO awb (id, awb_number, hawb_number, part, total, created_at, timecreated, status_ceisa) "
                            "VALUES (?,?,?,?,?,?,?,'queued')",
                            (self._next_awb_id(), awb_number, hawb_number, part, total, now, now),
                        ).lastrowid
                    elif conn.execute("SELECT id FROM awb WHERE id=? AND status='WAITING' AND parcel_id IS NULL",
                                      (target,)).fetchone() is None:
                        conn.rollback()
                        return None
                    parcel_id = conn.execute(
                        "INSERT INTO parcel_identity (batch_id, track_id, idx, status, model_name, model_version, crop_ref, "
                        "crop_ref_side, awb_id, created_at, oversized_cargo, photo_source, photo_source_side, captured_by) "
                        "VALUES (?, 1, 1, 'NEW', 'oversized-cargo', 'phone', ?, ?, ?, ?, 1, ?, ?, ?)",
                        (batch_id, *crop_refs, target, now, *sources, by),
                    ).lastrowid
                    conn.execute("UPDATE awb SET status='PAIRED', parcel_id=?, paired_at=?, batch_id=NULL WHERE id=?",
                                 (parcel_id, now, target))
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
                row = conn.execute("SELECT * FROM awb WHERE id=?", (target,)).fetchone()
                parcel = conn.execute("SELECT * FROM parcel_identity WHERE id=?", (parcel_id,)).fetchone()
            return _map_awb_row(row), self._map_identity(parcel, awb_number)
        return await asyncio.to_thread(run)

    def _list_awbs_sync(self, status: str | tuple[str, ...] | None) -> list[AwbRecord]:
        with self._lock:
            conn = self._connect()
            if status == "WAITING":
                rows = conn.execute(
                    """SELECT * FROM awb WHERE status IN ('WAITING', 'REWAITING')
                       ORDER BY COALESCE(rescan_queued_at, created_at), id"""
                ).fetchall()
            elif isinstance(status, tuple):
                rows = conn.execute(
                    "SELECT * FROM awb WHERE status IN (SELECT value FROM json_each(?))", (json.dumps(status),),
                ).fetchall()
            elif status:
                rows = conn.execute(
                    "SELECT * FROM awb WHERE status=? ORDER BY created_at, id", (status,)
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM awb ORDER BY created_at").fetchall()
        return [_map_awb_row(r) for r in rows]

    async def list_awbs(self, status: str | tuple[str, ...] | None = None) -> list[AwbRecord]:
        return await asyncio.to_thread(self._list_awbs_sync, status)

    async def list_rescan_notifications(self, email):
        def fetch():
            with self._lock:
                return self._connect().execute(
                    """SELECT n.id AS notification_id, r.read_at,
                       COUNT(*) FILTER (WHERE r.read_at IS NULL) OVER () AS unread_count, a.*
                       FROM notification n
                       LEFT JOIN notification_read r ON r.notification_id=n.id AND r.email=?
                       JOIN awb a ON a.id=n.awb_id AND a.rescan_requested_at=n.created_at
                       WHERE n.warehouse=? AND n.kind='awb.rescan_requested'
                         AND a.status IN ('RESCAN', 'REWAITING')
                       ORDER BY n.id DESC LIMIT 50""", (email, current_warehouse()),
                ).fetchall()
        rows = await asyncio.to_thread(fetch)
        return (rows[0]["unread_count"] if rows else 0,
                [(row["notification_id"], row["read_at"], _map_awb_row(row)) for row in rows])

    async def mark_rescan_notification_read(self, awb_id, email):
        def write():
            with self._lock:
                conn = self._connect()
                with conn:
                    conn.execute(
                        """INSERT INTO notification_read (notification_id, email, read_at)
                           SELECT n.id, ?, ? FROM notification n
                           JOIN awb a ON a.id=n.awb_id AND a.rescan_requested_at=n.created_at
                           WHERE n.warehouse=? AND n.awb_id=? AND n.kind='awb.rescan_requested'
                             AND a.status IN ('RESCAN', 'REWAITING')
                           ON CONFLICT DO NOTHING""", (email, self._now(), current_warehouse(), awb_id),
                    )
        await asyncio.to_thread(write)

    async def request_awb_rescan(self, awb_id, reason, priority, notes, requested_by):
        return await asyncio.to_thread(
            self._update_rescan,
            """UPDATE awb SET status='RESCAN', rescan_reason=?, rescan_priority=?,
                      rescan_notes=?, rescan_requested_by=?, rescan_requested_at=?, rescan_queued_at=NULL
               WHERE id=? AND status='PAIRED' AND EXISTS (
                   SELECT 1 FROM parcel_identity p WHERE p.id=parcel_id AND p.oversized_cargo = 0
                   AND (NULLIF(p.crop_ref, '') IS NOT NULL OR NULLIF(p.crop_ref_side, '') IS NOT NULL)
               ) RETURNING *""",
            (reason, priority, notes, requested_by, self._now(), awb_id),
        )

    async def list_awb_rescan_archive(self, awb_id):
        def lookup():
            with self._lock:
                return [dict(row) for row in self._connect().execute(
                    """SELECT queued_at, captured_at, crop_ref, crop_ref_side, device_name FROM awb_rescan_archive
                       WHERE warehouse=? AND awb_id=? ORDER BY queued_at DESC""",
                    (warehouse, awb_id),
                )]

        warehouse = current_warehouse()
        return await asyncio.to_thread(lookup)

    async def queue_awb_rescan(self, awb_id, requested_at, machine_id=None):
        return await asyncio.to_thread(
            self._update_rescan,
            """UPDATE awb SET status='REWAITING', rescan_queued_at=?, batch_id=NULL,
                      machine_id=COALESCE(?, machine_id)
               WHERE id=? AND status='RESCAN' AND rescan_requested_at=? RETURNING *""",
            (self._now(), machine_id, awb_id, requested_at),
        )

    def _update_rescan(self, sql, params):
        with self._lock:
            conn = self._connect()
            with conn:
                row = conn.execute(sql, params).fetchone()
                return _map_awb_row(row) if row is not None else None

    async def oversized_parcel_ids(self) -> set[int]:
        def lookup():
            with self._lock:
                rows = self._connect().execute("SELECT id FROM parcel_identity WHERE oversized_cargo = 1")
                return {row["id"] for row in rows}

        return await asyncio.to_thread(lookup)

    async def recent_monitor_captures(self, machine_id, since):
        def lookup():
            with self._lock:
                return self._connect().execute(
                    """SELECT a.hawb_number, a.part, a.total, p.id AS parcel_id, p.crop_ref, p.crop_ref_side
                       FROM awb a JOIN parcel_identity p ON p.id=a.parcel_id
                       WHERE a.status='PAIRED' AND julianday(a.paired_at) > julianday(?) AND p.oversized_cargo=0
                         AND COALESCE(p.machine_id, a.machine_id, 'DEFAULT')=?
                         AND (NULLIF(p.crop_ref, '') IS NOT NULL OR NULLIF(p.crop_ref_side, '') IS NOT NULL)
                       ORDER BY julianday(a.paired_at) DESC, a.id DESC LIMIT 3""",
                    (since.isoformat(), machine_id),
                ).fetchall()

        return await asyncio.to_thread(lookup)

    async def daily_xray_captures(self, start, end):
        def lookup():
            with self._lock:
                return self._connect().execute(
                    """SELECT a.awb_number AS mawb, a.hawb_number AS hawb, a.part, a.status_ceisa, a.ceisa_response,
                              p.id AS parcel_id, p.created_at, p.oversized_cargo
                       FROM parcel_identity p JOIN awb a ON a.parcel_id=p.id
                       WHERE p.created_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]*'
                         AND julianday(p.created_at) >= julianday(?) AND julianday(p.created_at) < julianday(?)
                         AND a.awb_number <> '' AND a.hawb_number <> ''
                         AND (NULLIF(p.crop_ref, '') IS NOT NULL OR NULLIF(p.crop_ref_side, '') IS NOT NULL)""",
                    (start.isoformat(), end.isoformat()),
                ).fetchall()
        return await asyncio.to_thread(lookup)

    async def awb_piece_counts(self, mawbs):
        """Pieces held in the AWB table per (MAWB, HAWB), whether scanned or still waiting."""
        def lookup():
            with self._lock:
                return self._connect().execute(
                    """SELECT TRIM(awb_number) AS mawb, TRIM(hawb_number) AS hawb,
                              COUNT(DISTINCT part) + SUM(CASE WHEN part IS NULL THEN 1 ELSE 0 END) AS pieces
                       FROM awb WHERE TRIM(awb_number) IN (SELECT value FROM json_each(?)) AND TRIM(hawb_number) <> ''
                       GROUP BY TRIM(awb_number), TRIM(hawb_number)""",
                    (json.dumps(mawbs),),
                ).fetchall()
        return await asyncio.to_thread(lookup)

    async def xray_captured_hawbs(self, since):
        """Scanned koli and last capture time per (MAWB, HAWB) whose newest capture is at or after ``since``."""
        def lookup():
            with self._lock:
                rows = self._connect().execute(
                    """SELECT TRIM(a.awb_number) AS mawb, TRIM(a.hawb_number) AS hawb,
                              COUNT(*) AS scanned, MAX(p.created_at) AS last_captured
                       FROM awb a JOIN parcel_identity p ON p.id=a.parcel_id
                       WHERE a.status='PAIRED' AND TRIM(a.awb_number) <> '' AND TRIM(a.hawb_number) <> ''
                       GROUP BY TRIM(a.awb_number), TRIM(a.hawb_number)
                       HAVING julianday(MAX(p.created_at)) >= julianday(?)""",
                    (since.isoformat(),),
                ).fetchall()
            return [{**dict(row), "last_captured": datetime.fromisoformat(row["last_captured"])} for row in rows]
        return await asyncio.to_thread(lookup)

    async def awb_table_page(self, **options):
        query, params = page_query(postgres=False, warehouse=current_warehouse(), **options)

        def lookup():
            with self._lock:
                rows = self._connect().execute(query, params).fetchall()
            return [_map_awb_row(row) for row in rows if row["id"] is not None], rows[0]["records"], rows[0]["row_count"]

        return await asyncio.to_thread(lookup)

    async def awb_table_suggestions(self, field: str, query: str):
        params = (contains(query), current_warehouse()) if field == "clearance" else (contains(query),)

        def lookup():
            with self._lock:
                rows = self._connect().execute(suggestion_query(field, postgres=False), params).fetchall()
            return [row["value"] for row in rows]

        return await asyncio.to_thread(lookup)

    async def recent_awbs(self, limit: int, *, grouped: bool = False) -> list[AwbRecord]:
        query = RECENT_AWB_GROUPS_SQL.format(table="awb", limit="?") if grouped else (
            "SELECT * FROM awb ORDER BY id DESC LIMIT ?"
        )

        def lookup():
            with self._lock:
                rows = self._connect().execute(query, (limit,)).fetchall()
            return [_map_awb_row(row) for row in rows]

        return await asyncio.to_thread(lookup)

    async def get_awb(self, awb_id: int) -> AwbRecord | None:
        def lookup():
            with self._lock:
                row = self._connect().execute("SELECT * FROM awb WHERE id=?", (awb_id,)).fetchone()
            return _map_awb_row(row) if row is not None else None

        return await asyncio.to_thread(lookup)

    async def attach_label_photo(self, awb_id: int, ref: str) -> bool:
        def update():
            with self._lock:
                conn = self._connect()
                try:
                    result = conn.execute("UPDATE awb SET label_photo_ref=? WHERE id=? AND label_photo_ref IS NULL", (ref, awb_id))
                    conn.commit()
                    return result.rowcount == 1
                except BaseException:
                    conn.rollback()
                    raise
        return await asyncio.to_thread(update)

    async def delete_awb(self, awb_id: int, *, force: bool = False) -> bool:
        def _run() -> bool:
            with self._lock:
                conn = self._connect()
                awb = conn.execute("SELECT awb_number, parcel_id FROM awb WHERE id=?", (awb_id,)).fetchone()
                if awb is None:
                    return False
                if awb["parcel_id"] is not None:
                    if not force:
                        return False
                    unlinked = conn.execute(
                        "SELECT id FROM parcel_identity WHERE awb_id=?", (awb_id,)
                    ).fetchall()
                    for row in unlinked:
                        conn.execute("UPDATE parcel_identity SET awb_id=NULL WHERE id=?", (row["id"],))
                        conn.execute(
                            "INSERT INTO review_audit (identity_id, action, operator, reason, at)"
                            " VALUES (?, 'AWB_FORCE_UNLINK', 'operator', ?, ?)",
                            (
                                row["id"],
                                f"AWB {awb['awb_number']} force-deleted; parcel unlinked",
                                self._now(),
                            ),
                        )
                conn.execute("DELETE FROM awb WHERE id=?", (awb_id,))
                conn.commit()
                return True

        return await asyncio.to_thread(_run)


def _map_awb_row(row) -> AwbRecord:
    return AwbRecord(
        id=row["id"],
        awb_number=row["awb_number"],
        label_photo_ref=row["label_photo_ref"],
        timecreated=row["timecreated"],
        status_ceisa=row["status_ceisa"],
        ceisa_response=row["ceisa_response"],
        rescan_queued_at=row["rescan_queued_at"],
        rescan_requested_at=row["rescan_requested_at"],
        rescan_requested_by=row["rescan_requested_by"],
        rescan_notes=row["rescan_notes"],
        rescan_priority=row["rescan_priority"],
        rescan_reason=row["rescan_reason"],
        batch_id=row["batch_id"],
        status=row["status"],
        parcel_id=row["parcel_id"],
        created_at=row["created_at"],
        hawb_number=row["hawb_number"],
        part=row["part"],
        total=row["total"],
        machine_id=row["machine_id"] if "machine_id" in row.keys() else None,
    )


class DuplicateIdentityError(RuntimeError):
    pass
