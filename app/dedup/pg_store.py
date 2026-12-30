"""pgvector-backed IdentityStore (schema `cv`, asyncpg, parameterized SQL)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

import asyncpg
import numpy as np

from ..clearance_audit import (
    check_import_owner, classify_owned_label_rows,
    HEADER_COLUMNS, ROW_COLUMNS, audit_values, check_existing_cn1_aju, classify_label_rows,
    classify_rows, cn1_aju_numbers, label_audit_key,
)
from ..config import Settings
from ..warehouse import current_warehouse, warehouse_sql
from .awb_table import contains, page_query, suggestion_query
from .shape_filter import ShapeFeatures
from .store import (
    RECENT_AWB_GROUPS_SQL,
    AwbRecord,
    AwbRequiredError,
    IdentityRecord,
    IdentityStore,
    SimilarMatch,
    filter_candidates_by_shape,
    hu_from_json,
    oversized_parcel_values,
    scope_window,
)

logger = logging.getLogger(__name__)


class _WarehouseConnection:
    def __init__(self, conn):
        self._conn = conn

    def __getattr__(self, name):
        method = getattr(self._conn, name)
        if name in ("fetch", "fetchrow", "fetchval", "execute"):
            async def run(query, *args, **kwargs):
                return await method(warehouse_sql(query), *args, **kwargs)
            return run
        return method


class PgVectorStore(IdentityStore):
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._pool: asyncpg.Pool | None = None

    async def initialize(self) -> None:
        from ..db import create_pool  # local import avoids circular at module load

        self._pool = await create_pool(self._settings)
        logger.info("pgvector store ready (schema cv)")

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    async def listen_for_awb_waiting_changes(
        self, publish: Callable[..., None], set_available: Callable[[bool], None],
    ) -> None:
        """Forward AWB queue changes as ``awb.waiting_changed`` and CEISA result changes as ``awb.ceisa_changed``."""
        assert self._pool is not None
        channels = {"cv_awb_waiting_changed": "awb.waiting_changed", "cv_awb_ceisa_changed": "awb.ceisa_changed"}

        def on_change(_connection, _pid, channel, warehouse):
            if warehouse in ("bgd", "cas"):
                publish(warehouse, channels[channel])

        while True:
            try:
                async with self._pool.acquire(timeout=10) as conn:
                    disconnected = asyncio.Event()

                    def on_disconnect(_connection, event=disconnected):
                        event.set()

                    for channel in channels:
                        await conn.add_listener(channel, on_change)
                    conn.add_termination_listener(on_disconnect)
                    set_available(True)
                    # Reconcile changes committed while the listener was disconnected.
                    for warehouse in ("bgd", "cas"):
                        for event_type in channels.values():
                            publish(warehouse, event_type)
                    try:
                        while not disconnected.is_set():
                            try:
                                await asyncio.wait_for(disconnected.wait(), timeout=15)
                            except TimeoutError:
                                await conn.execute("SELECT 1", timeout=5)
                    finally:
                        set_available(False)
                        if not conn.is_closed():
                            conn.remove_termination_listener(on_disconnect)
                            for channel in channels:
                                await conn.remove_listener(channel, on_change)
            except (OSError, TimeoutError, asyncpg.PostgresError, asyncpg.InterfaceError, RuntimeError):
                logger.warning("AWB notification listener disconnected; retrying")
            await asyncio.sleep(2)

    async def _run(self, query: str, *args):
        assert self._pool is not None
        async with self._pool.acquire() as conn:
            return await conn.fetch(warehouse_sql(query), *args)

    async def _runrow(self, query: str, *args):
        rows = await self._run(query, *args)
        return rows[0] if rows else None

    async def get_xray_device(self, warehouse: str) -> str | None:
        row = await self._runrow(
            "SELECT config::text FROM cv.xray_device WHERE warehouse=$1", warehouse,
        )
        return row[0] if row else None

    async def save_xray_device(self, warehouse: str, config: str, *, overwrite: bool = True, device_name: str | None = None) -> None:
        await self._run(
            """INSERT INTO cv.xray_device (warehouse, config, device_name)
               VALUES ($1, $2::jsonb, COALESCE($4::text,
                   (SELECT device_name FROM cv.xray_device WHERE warehouse=$1),
                   (SELECT candidate FROM (
                       SELECT CASE WHEN n=1 THEN 'Mesin bawaan' ELSE 'Mesin bawaan ' || n END AS candidate, n
                       FROM generate_series(1, 1 + (SELECT count(*) FROM cv.xray_machine_catalog WHERE warehouse=$1)
                                                 + (SELECT count(*) FROM cv.xray_device)) AS n
                   ) AS names
                   WHERE NOT EXISTS (SELECT 1 FROM cv.xray_machine_catalog
                                     WHERE warehouse=$1 AND lower(btrim(name))=lower(candidate))
                     AND NOT EXISTS (SELECT 1 FROM cv.xray_device WHERE lower(btrim(device_name))=lower(candidate))
                   ORDER BY n LIMIT 1)))
               ON CONFLICT (warehouse) DO UPDATE SET config=excluded.config,
                   device_name=COALESCE($4, xray_device.device_name) WHERE $3""",
            warehouse, config, overwrite, device_name,
        )

    async def list_xray_machines(self, warehouse: str) -> list[dict]:
        return [dict(row) for row in await self._run(
            "SELECT machine_id, name, config::text FROM cv.xray_machine_catalog WHERE warehouse=$1 ORDER BY machine_id",
            warehouse,
        )]

    async def get_xray_machine(self, warehouse: str, machine_id: str) -> dict | None:
        if machine_id == "DEFAULT":
            row = await self._runrow(
                "SELECT 'DEFAULT' AS machine_id, device_name AS name, config::text FROM cv.xray_device WHERE warehouse=$1",
                warehouse,
            )
        else:
            row = await self._runrow(
                "SELECT machine_id, name, config::text FROM cv.xray_machine_catalog WHERE warehouse=$1 AND machine_id=$2",
                warehouse, machine_id,
            )
        return dict(row) if row else None

    async def write_xray_machine(self, warehouse: str, machine_id: str, name: str, config: str,
                                 *, create: bool = False) -> bool:
        if create:
            query = """INSERT INTO cv.xray_machine_catalog (warehouse, machine_id, name, config)
                       VALUES ($1, $2, $3, $4::jsonb) ON CONFLICT DO NOTHING RETURNING machine_id"""
        else:
            query = """UPDATE cv.xray_machine_catalog SET name=$3, config=$4::jsonb
                       WHERE warehouse=$1 AND machine_id=$2 RETURNING machine_id"""
        return await self._runrow(query, warehouse, machine_id, name, config) is not None

    async def list_clearance_types(self, pjt_code: str | None = None, *, owner: str | None = None):
        return [dict(row) for row in await self._run(
            "SELECT mawb, tglawb, hawb, nomor_aju, clearance_type, pjt_code FROM cv.clearance_type WHERE warehouse=$1 AND ($2::text IS NULL OR pjt_code=$2) AND ($3::text IS NULL OR uploaded_by=$3) ORDER BY hawb, mawb",
            current_warehouse(), pjt_code, owner,
        )]

    async def clearance_types_by_hawb(self, hawbs: list[str]):
        return await self._run(
            """SELECT mawb, hawb, clearance_type, pjt_code FROM cv.clearance_type
               WHERE warehouse=$1 AND hawb=ANY($2::text[])""",
            current_warehouse(), hawbs,
        )

    async def delete_clearance_type(self, mawb: str, hawb: str, *, pjt_code: str | None = None, owner: str | None = None) -> bool:
        return bool(await self.delete_clearance_types([(mawb, hawb)], pjt_code=pjt_code, owner=owner))

    async def delete_clearance_types(self, keys: list[tuple[str, str]], *, pjt_code: str | None = None, owner: str | None = None) -> int:
        row = await self._runrow(
            """WITH deleted AS (
                   DELETE FROM cv.clearance_type AS entry
                   USING unnest($2::text[], $3::text[]) AS selected(mawb, hawb)
                   WHERE entry.warehouse=$1 AND entry.mawb=selected.mawb AND entry.hawb=selected.hawb
                     AND ($4::text IS NULL OR entry.pjt_code=$4)
                     AND ($5::text IS NULL OR entry.uploaded_by=$5)
                   RETURNING 1
               )
               SELECT count(*) FROM deleted""",
            current_warehouse(), [mawb for mawb, _ in keys], [hawb for _, hawb in keys], pjt_code, owner,
        )
        return row[0]

    async def import_clearance_types(self, rows, duplicates, metadata, *, pjt_code=None, error=None, owner=None):
        assert self._pool is not None
        warehouse = current_warehouse()
        async with self._pool.acquire() as conn, conn.transaction():
            existing = {}
            if error is None:
                # Keep the before snapshot consistent with concurrent imports and deletes.
                await conn.execute("LOCK TABLE cv.clearance_type IN SHARE ROW EXCLUSIVE MODE")
                records = await conn.fetch(
                    """SELECT entry.mawb, entry.hawb, entry.clearance_type, entry.tglawb,
                              entry.nomor_aju, entry.pjt_code, entry.uploaded_by
                       FROM cv.clearance_type AS entry
                       JOIN unnest($2::text[], $3::text[]) AS keys(mawb, hawb)
                         USING (mawb, hawb)
                       WHERE entry.warehouse=$1""",
                    warehouse, [row[1] for row in rows], [row[2] for row in rows],
                )
                records_by_key = {(row["mawb"], row["hawb"]): row for row in records}
                existing = {key: tuple(row)[2:-1] for key, row in records_by_key.items()}
                check_import_owner(rows, records_by_key, owner)
            writes, audit = classify_rows(rows, duplicates, existing, pjt_code, error)
            numbers = cn1_aju_numbers(rows, writes, existing) if error is None else {}
            if numbers:
                matches = await conn.fetch(
                    """SELECT mawb, hawb, TRIM(nomor_aju) FROM cv.clearance_type
                       WHERE warehouse=$1 AND UPPER(TRIM(clearance_type))='CN1'
                         AND TRIM(nomor_aju)=ANY($2::text[])""",
                    warehouse, list(numbers),
                )
                check_existing_cn1_aju(rows, numbers, matches)
            if writes:
                await conn.executemany(
                    """INSERT INTO cv.clearance_type (warehouse, mawb, hawb, clearance_type, tglawb, nomor_aju, pjt_code, uploaded_by)
                       VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                       ON CONFLICT (warehouse, mawb, hawb) DO UPDATE SET
                           clearance_type=excluded.clearance_type, tglawb=excluded.tglawb,
                           nomor_aju=excluded.nomor_aju, pjt_code=excluded.pjt_code""",
                    [(warehouse, *row, metadata[2]) for row in writes],
                )
            return await self._write_import_audit(conn, metadata, audit, error)

    @staticmethod
    async def _write_import_audit(conn, metadata, audit, error, import_type="clearance"):
        header, details, totals = audit_values(metadata, audit, error, import_type)
        await conn.execute(
            f"INSERT INTO cv.clearance_import_log ({HEADER_COLUMNS}) "
            "VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19)", *header,
        )
        if details:
            await conn.executemany(
                f"INSERT INTO cv.clearance_import_log_row ({ROW_COLUMNS}) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)",
                details,
            )
        return totals

    async def excel_import_history(self, email, offset, import_id=None, *, filters=None, import_type="clearance"):
        scope = "import_type=$1 AND warehouse=$2 AND uploader_email=$3" if email is not None else "import_type=$1"
        args = (import_type, current_warehouse(), email) if email is not None else (import_type,)
        upload = None
        if import_id is None:
            params = list(args)

            def bind(value):
                params.append(value)
                return f"${len(params)}"

            conditions = filters.conditions(bind, contains) if filters else []
            where = "WHERE " + " AND ".join([scope, *conditions])
            args = params
            table = "cv.clearance_import_log"
            order = "uploaded_at DESC, id DESC"
        else:
            key = f"${len(args) + 1}"
            upload = await self._runrow(
                f"SELECT * FROM cv.clearance_import_log WHERE id={key} AND {scope}", *args, import_id,
            )
            if upload is None:
                return {"items": [], "total": 0, "upload": None}
            where = "WHERE import_id=$1"
            args = (import_id,)
            table = "cv.clearance_import_log_row"
            order = "row_number, part"
        total = (await self._runrow(f"SELECT count(*) FROM {table} {where}", *args))[0]
        records = await self._run(
            f"SELECT * FROM {table} {where} ORDER BY {order} LIMIT 20 OFFSET ${len(args) + 1}", *args, offset,
        )
        return {"items": [dict(row) for row in records], "total": total, "upload": dict(upload) if upload else None}

    async def list_labels(self, pjt_code=None, *, owner=None):
        rows = await self._run(
            """SELECT * FROM cv.label_print WHERE ($1::text IS NULL OR pjt_code=$1)
                 AND ($2::text IS NULL OR uploaded_by=$2) ORDER BY created_at DESC, id DESC""",
            pjt_code, owner,
        )
        return [{key: row[key] for key in row.keys() if key != "uploaded_by"} for row in rows]

    async def photo_reference_exists(self, ref: str) -> bool:
        row = await self._runrow(
            "SELECT EXISTS (SELECT 1 FROM cv.awb WHERE label_photo_ref = $1) "
            "OR EXISTS (SELECT 1 FROM cv.parcel_identity WHERE crop_ref = $1 OR crop_ref_side = $1) AS found", ref,
        )
        return bool(row["found"])

    async def list_photo_references(self) -> list[str]:
        rows = await self._run(
            "SELECT label_photo_ref AS ref FROM cv.awb WHERE label_photo_ref IS NOT NULL "
            "UNION SELECT crop_ref FROM cv.parcel_identity WHERE crop_ref IS NOT NULL "
            "UNION SELECT crop_ref_side FROM cv.parcel_identity WHERE crop_ref_side IS NOT NULL"
        )
        return [row["ref"] for row in rows]

    async def photo_recovery_metadata(self, ref: str):
        rows = await self._run(
            "SELECT i.id AS identity_id, i.crop_ref, i.crop_ref_side, i.awb_id, "
            "a.* "
            "FROM cv.parcel_identity i LEFT JOIN cv.awb a ON a.id=i.awb_id "
            "WHERE i.crop_ref=$1 OR i.crop_ref_side=$1", ref)
        if len(rows) != 1:
            raise ValueError("photo has ambiguous parcel ownership")
        row = rows[0]
        if (row["crop_ref"] == ref) == (row["crop_ref_side"] == ref):
            raise ValueError("photo has ambiguous view")
        if row["awb_id"] is not None and (row["id"] is None or row["status"] != "PAIRED" or row["parcel_id"] != row["identity_id"]):
            raise ValueError("photo has inconsistent AWB ownership")
        return ("top" if row["crop_ref"] == ref else "side", _map_awb(row) if row["awb_id"] is not None else None)

    async def photo_references_existing(self, refs: list[str]) -> set[str]:
        if not refs:
            return set()
        rows = await self._run(
            "SELECT label_photo_ref AS ref FROM cv.awb WHERE label_photo_ref = ANY($1::text[]) "
            "UNION SELECT crop_ref FROM cv.parcel_identity WHERE crop_ref = ANY($1::text[]) "
            "UNION SELECT crop_ref_side FROM cv.parcel_identity WHERE crop_ref_side = ANY($1::text[])", refs,
        )
        return {row["ref"] for row in rows}

    async def label_mawbs(self, hawb_number: str) -> list[str]:
        return [row["mawb"] for row in await self._run(
            "SELECT DISTINCT mawb FROM cv.label_print WHERE hawb=$1 ORDER BY mawb", hawb_number
        )]

    async def import_labels(self, rows, pjt_code=None, *, metadata=None, error=None, row_codes=None):
        assert self._pool is not None
        inserted = updated = 0
        async with self._pool.acquire() as raw, raw.transaction():
            conn = _WarehouseConnection(raw)
            if metadata is not None:
                records = []
                if error is None and rows:
                    table = warehouse_sql("LOCK TABLE cv.label_print IN SHARE ROW EXCLUSIVE MODE")
                    await raw.execute(table)
                    keys = list({label_audit_key(row[1:]) for row in rows})
                    records = await conn.fetch(
                        """SELECT l.mawb, l.hawb, l.part, l.pcs_mawb, l.pcs_hawb, l.airlines_name, l.flight_no, l.route, l.pjt_code, l.uploaded_by
                           FROM cv.label_print AS l
                           JOIN unnest($1::text[], $2::text[], $3::integer[]) AS keys(mawb, hawb, part)
                             USING (mawb, hawb, part)
                           WHERE $5::boolean OR COALESCE(l.pjt_code, '')=COALESCE($4::text, '')""",
                        *zip(*keys), pjt_code, row_codes is not None,
                    )
                if row_codes is None:
                    existing = {tuple(row)[:3]: tuple(row)[3:-2] for row in records}
                    rows, audit = classify_label_rows(rows, existing, pjt_code, error)
                    rows = [(*row, pjt_code) for row in rows]
                else:
                    rows, audit = classify_owned_label_rows(rows, records, row_codes, metadata[2], error)
            query = """INSERT INTO cv.label_print
                (mawb, pcs_mawb, hawb, pcs_hawb, part, airlines_name, flight_no, route, pjt_code, uploaded_by)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
                ON CONFLICT (mawb, hawb, part, COALESCE(pjt_code, '')) DO UPDATE SET
                pcs_mawb=excluded.pcs_mawb, pcs_hawb=excluded.pcs_hawb,
                airlines_name=excluded.airlines_name, flight_no=excluded.flight_no,
                route=excluded.route, updated_at=now()"""
            if metadata is not None:
                if rows:
                    await raw.executemany(warehouse_sql(query), [(*row, metadata[2]) for row in rows])
                totals = await self._write_import_audit(raw, metadata, audit, error, "label")
                conflicts = totals["updated"] + totals["unchanged"] + totals["duplicates"]
                return {**totals, "id": metadata[0], "imported": totals["inserted"],
                        "changed": totals["updated"], "updated": conflicts, "skipped": conflicts}
            for row in rows:
                created = await conn.fetchval(query + " RETURNING (xmax = 0)", *row, pjt_code, None)
                if created:
                    inserted += 1
                else:
                    updated += 1
        return {"imported": inserted, "updated": updated, "skipped": updated}

    async def delete_labels(self, ids, pjt_code=None, *, owner=None):
        assert self._pool is not None
        async with self._pool.acquire() as conn:
            conn = _WarehouseConnection(conn)
            result = await conn.execute(
                "DELETE FROM cv.label_print WHERE id = ANY($1::bigint[]) AND ($2::text IS NULL OR pjt_code=$2) AND ($3::text IS NULL OR uploaded_by=$3)",
                ids, pjt_code, owner,
            )
        return int(result.split()[-1])

    # -- mapping -----------------------------------------------------------
    @staticmethod
    def _map(row) -> IdentityRecord:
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
            hu_moments=hu_from_json(row["hu_moments"]),
            crop_ref=row["crop_ref"],
            crop_ref_side=row["crop_ref_side"],
            device_name=row["device_name"],
            awb_id=row["awb_id"],
            awb_number=row["awb_number"],
            created_at=row["created_at"],
            **oversized_parcel_values(row),
        )

    _SELECT = """
        SELECT i.*, a.awb_number
        FROM cv.parcel_identity i
        LEFT JOIN cv.awb a ON a.id = i.awb_id
    """

    # -- parcels -----------------------------------------------------------
    async def get_by_track(self, batch_id: str, track_id: int) -> IdentityRecord | None:
        row = await self._runrow(f"{self._SELECT} WHERE i.batch_id=$1 AND i.track_id=$2", batch_id, track_id)
        return self._map(row) if row else None

    async def get(self, identity_id: int) -> IdentityRecord | None:
        row = await self._runrow(f"{self._SELECT} WHERE i.id=$1", identity_id)
        return self._map(row) if row else None

    async def get_many_metadata(self, identity_ids: list[int]) -> dict[int, IdentityRecord]:
        if not identity_ids:
            return {}
        rows = await self._run(
            "SELECT id, batch_id, track_id, status, idx, sim_score, crop_ref, crop_ref_side, created_at, device_name, "
            "oversized_cargo, photo_source, photo_source_side, captured_by "
            "FROM cv.parcel_identity WHERE id = ANY($1::bigint[])", identity_ids,
        )
        return {row["id"]: IdentityRecord(**dict(row)) for row in rows}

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
        cfg = self._settings.dedup
        batch_filter, since = scope_window(cfg, batch_id)
        conditions = ["i.model_name=$2", "i.model_version=$3", "i.embedding IS NOT NULL"]
        params: list = [embedding, model_name, model_version]
        if batch_filter is not None:
            params.append(batch_filter)
            conditions.append(f"i.batch_id=${len(params)}")
        if since is not None:
            params.append(since)
            conditions.append(f"i.created_at >= ${len(params)}")
        if exclude_id is not None:
            params.append(exclude_id)
            conditions.append(f"i.id <> ${len(params)}")
        where = " AND ".join(conditions)
        params.append(cfg.top_k)
        # canonical embeddings (HNSW on parcel_identity.embedding)
        rows = await self._run(
            f"""
            SELECT i.*, a.awb_number, 1 - (i.embedding <=> $1) AS sim, 0 AS orientation
            FROM cv.parcel_identity i
            LEFT JOIN cv.awb a ON a.id = i.awb_id
            WHERE {where}
            ORDER BY i.embedding <=> $1
            LIMIT ${len(params)}
            """,
            *params,
        )
        matches: dict[int, SimilarMatch] = {}
        for row in rows:
            rec = self._map({k: row[k] for k in row.keys() if k != "sim" and k != "orientation"})
            matches[rec.id] = SimilarMatch(rec, float(row["sim"]), int(row["orientation"]))
        # additional orientation variants, if any
        rows = await self._run(
            f"""
            SELECT i.*, a.awb_number, 1 - (e.embedding <=> $1) AS sim, e.orientation
            FROM cv.parcel_embedding e
            JOIN cv.parcel_identity i ON i.id = e.identity_id
            LEFT JOIN cv.awb a ON a.id = i.awb_id
            WHERE {where}
            ORDER BY e.embedding <=> $1
            LIMIT ${len(params)}
            """,
            *params,
        )
        for row in rows:
            sim, orient = float(row["sim"]), int(row["orientation"])
            rec = self._map({k: row[k] for k in row.keys() if k != "sim" and k != "orientation"})
            if rec.id not in matches or sim > matches[rec.id].similarity:
                matches[rec.id] = SimilarMatch(rec, sim, orient)
        kept = filter_candidates_by_shape(list(matches.values()), shape, cfg)
        kept.sort(key=lambda m: m.similarity, reverse=True)
        return kept[: cfg.top_k]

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
        row = await self._runrow(
            """
            INSERT INTO cv.parcel_identity
                (batch_id, track_id, status, duplicate_of, sim_score, review_reason,
                 model_name, model_version, area, aspect_ratio, hu_moments, crop_ref, embedding, device_name,
                 machine_id)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15)
            RETURNING id
            """,
            batch_id,
            track_id,
            status,
            duplicate_of,
            sim_score,
            review_reason,
            model_name,
            model_version,
            shape.area,
            shape.aspect_ratio,
            json_dumps_hu(shape.hu),
            crop_ref,
            embedding,
            device_name,
            machine_id,
        )
        assert row is not None
        rec = await self.get(row["id"])
        assert rec is not None
        return rec

    async def _insert_variant(
        self,
        identity_id: int,
        embedding: np.ndarray | None,
        model_name: str,
        model_version: str,
        orientation: int,
    ) -> None:
        await self._run(
            """
            INSERT INTO cv.parcel_embedding (identity_id, model_name, model_version, orientation, embedding)
            VALUES ($1,$2,$3,$4,$5)
            ON CONFLICT (identity_id, orientation) DO NOTHING
            """,
            identity_id,
            model_name,
            model_version,
            orientation,
            embedding,
        )

    async def finalize_new(
        self,
        *,
        batch_id: str,
        track_id: int,
        embedding: np.ndarray,
        model_name: str,
        model_version: str,
        shape: ShapeFeatures,
        crop_ref: str | None,
        sim_score: float | None,
        require_awb: bool,
        crop_ref_side: str | None = None,
        rescan_awb_id: int | None = None,
        device_name: str | None = None,
        machine_id: str | None = None,
    ) -> tuple[IdentityRecord, AwbRecord | None]:
        assert self._pool is not None
        async with self._pool.acquire() as conn:
            conn = _WarehouseConnection(conn)
            async with conn.transaction():
                # per-batch advisory lock: serialized idx + AWB pairing
                await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", batch_id)
                existing = await conn.fetchrow(
                    "SELECT id FROM cv.parcel_identity WHERE batch_id=$1 AND track_id=$2",
                    batch_id,
                    track_id,
                )
                if existing:
                    rec = await self._get_in_conn(conn, existing["id"])
                    return rec, None
                idx = await conn.fetchval(
                    "SELECT COALESCE(MAX(idx), -1) + 1 FROM cv.parcel_identity WHERE batch_id=$1 AND idx IS NOT NULL",
                    batch_id,
                )
                row = await conn.fetchrow(
                    """
                    INSERT INTO cv.parcel_identity
                        (batch_id, track_id, idx, status, sim_score, model_name, model_version,
                         area, aspect_ratio, hu_moments, crop_ref, embedding, crop_ref_side, device_name,
                         machine_id)
                    VALUES ($1,$2,$3,'NEW',$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14)
                    RETURNING id
                    """,
                    batch_id,
                    track_id,
                    idx,
                    sim_score,
                    model_name,
                    model_version,
                    shape.area,
                    shape.aspect_ratio,
                    json_dumps_hu(shape.hu),
                    crop_ref,
                    embedding,
                    crop_ref_side,
                    device_name,
                    machine_id,
                )
                awb = await self._pair_next_awb_conn(conn, row["id"], batch_id, rescan_awb_id, machine_id)
                if (require_awb or rescan_awb_id is not None) and awb is None:
                    raise AwbRequiredError("no WAITING AWB available for NEW parcel")
                rec = await self._get_in_conn(conn, row["id"])
                return rec, awb

    async def _get_in_conn(self, conn: asyncpg.Connection, identity_id: int) -> IdentityRecord:
        row = await conn.fetchrow(f"{self._SELECT} WHERE i.id=$1", identity_id)
        assert row is not None
        return self._map(row)

    @staticmethod
    async def _pair_next_awb_conn(
        conn: asyncpg.Connection, parcel_id: int, batch_id: str, rescan_awb_id: int | None = None,
        machine_id: str | None = None,
    ) -> AwbRecord | None:
        # A machine pairs only from its own queue; NULL rows predate per-machine queues.
        row = await conn.fetchrow(
            """
            UPDATE cv.awb SET status='PAIRED', parcel_id=$1, paired_at=now(),
                status_ceisa=CASE WHEN status='REWAITING' THEN 'queued' ELSE status_ceisa END,
                ceisa_response=CASE WHEN status='REWAITING' THEN NULL ELSE ceisa_response END
            WHERE id = (
                SELECT id FROM cv.awb
                WHERE status IN ('WAITING', 'REWAITING') AND (batch_id IS NULL OR batch_id=$2)
                  AND ($4::text IS NULL OR machine_id IS NULL OR machine_id=$4)
                ORDER BY COALESCE(rescan_queued_at, created_at), id
                LIMIT 1
                FOR UPDATE
            ) AND ($3::bigint IS NULL OR (id=$3 AND status='REWAITING'))
            RETURNING id, awb_number, batch_id, status, parcel_id, created_at, hawb_number, part, total, label_photo_ref, timecreated, status_ceisa, ceisa_response, machine_id
            """,
            parcel_id,
            batch_id,
            rescan_awb_id,
            machine_id,
        )
        if row is not None:
            await conn.execute("UPDATE cv.parcel_identity SET awb_id=NULL WHERE awb_id=$1 AND id<>$2",
                               row["id"], parcel_id)
            await conn.execute("UPDATE cv.parcel_identity SET awb_id=$2 WHERE id=$1", parcel_id, row["id"])
        return _map_awb(row) if row else None

    async def promote_to_new(
        self, identity_id: int, *, require_awb: bool
    ) -> tuple[IdentityRecord, AwbRecord | None]:
        assert self._pool is not None
        async with self._pool.acquire() as conn:
            conn = _WarehouseConnection(conn)
            async with conn.transaction():
                rec_row = await conn.fetchrow(
                    "SELECT batch_id, review_reason, machine_id FROM cv.parcel_identity"
                    " WHERE id=$1 AND status='REVIEW' FOR UPDATE", identity_id
                )
                if rec_row is None:
                    raise KeyError(f"identity {identity_id} not found")
                batch_id = rec_row["batch_id"]
                await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", batch_id)
                idx = await conn.fetchval(
                    "SELECT COALESCE(MAX(idx), -1) + 1 FROM cv.parcel_identity WHERE batch_id=$1 AND idx IS NOT NULL",
                    batch_id,
                )
                await conn.execute(
                    "UPDATE cv.parcel_identity SET status='NEW', idx=$2, review_reason=NULL WHERE id=$1",
                    identity_id,
                    idx,
                )
                guarded = (rec_row["review_reason"] or "").startswith("SELECTED_CAPTURE_")
                awb = None if guarded else await self._pair_next_awb_conn(
                    conn, identity_id, batch_id, machine_id=rec_row["machine_id"])
                if require_awb and awb is None and not guarded:
                    raise AwbRequiredError("no WAITING AWB available for promoted parcel")
                await conn.execute(
                    "INSERT INTO cv.review_audit (identity_id, action, operator, reason, model_version)"
                    " VALUES ($1,'NOT_DUPLICATE',$2,$3,NULL)",
                    identity_id,
                    "operator",
                    "resolved to NEW",
                )
                rec = await self._get_in_conn(conn, identity_id)
                return rec, awb

    async def resolve(
        self, identity_id: int, action: str, operator: str, reason: str | None
    ) -> IdentityRecord | None:
        if action not in ("CONFIRM_DUPLICATE", "RESCAN_INTENTIONAL"):
            raise ValueError(
                f"resolve action must be CONFIRM_DUPLICATE or RESCAN_INTENTIONAL, got {action!r}"
            )
        target = await self.confirm_duplicate_target(identity_id)
        new_status = "DUPLICATE"
        row = await self._runrow(
            """
            UPDATE cv.parcel_identity
            SET status=$2, duplicate_of=COALESCE(duplicate_of, $3)
            WHERE id=$1 RETURNING id
            """,
            identity_id,
            new_status,
            target.id if target else None,
        )
        if row is None:
            return None
        await self.insert_audit(identity_id, action, operator, reason, None, None)
        return await self.get(identity_id)

    async def confirm_duplicate_target(self, identity_id: int) -> IdentityRecord | None:
        rec = await self.get(identity_id)
        if rec is None:
            return None
        if rec.duplicate_of is not None:
            return await self.get(rec.duplicate_of)
        # no stored match (e.g. embedding failed) -> None
        return None

    async def pending_reviews(self) -> list[IdentityRecord]:
        rows = await self._run(f"{self._SELECT} WHERE i.status='REVIEW' ORDER BY i.created_at")
        return [self._map(r) for r in rows]

    async def add_side_capture(
        self,
        identity_id: int,
        embedding: np.ndarray | None,
        crop_ref: str,
        *,
        model_name: str,
        model_version: str,
    ) -> None:
        await self._run("UPDATE cv.parcel_identity SET crop_ref_side=$2 WHERE id=$1", identity_id, crop_ref)
        if embedding is not None:
            await self._insert_variant(identity_id, embedding, model_name, model_version, 1)

    async def list_audit(self, identity_id: int) -> list[dict]:
        rows = await self._run(
            "SELECT to_char(at, 'YYYY-MM-DD HH24:MI:SS') AS at, action, operator, reason, sim_score"
            " FROM cv.review_audit WHERE identity_id=$1 ORDER BY at DESC",
            identity_id,
        )
        return [dict(r) for r in rows]

    async def insert_audit(
        self,
        identity_id: int,
        action: str,
        operator: str,
        reason: str | None,
        sim_score: float | None,
        model_version: str | None,
    ) -> None:
        await self._run(
            """
            INSERT INTO cv.review_audit (identity_id, action, operator, reason, sim_score, model_version)
            VALUES ($1,$2,$3,$4,$5,$6)
            """,
            identity_id,
            action,
            operator,
            reason,
            sim_score,
            model_version,
        )

    async def last_idx(self, batch_id: str) -> int:
        val = await self._runrow(
            "SELECT COALESCE(MAX(idx), -1) AS m FROM cv.parcel_identity WHERE batch_id=$1 AND idx IS NOT NULL",
            batch_id,
        )
        return int(val["m"]) if val else -1

    # -- AWBs ---------------------------------------------------------------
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
        row = await self._runrow(
            """
            INSERT INTO cv.awb (awb_number, batch_id, hawb_number, part, total, timecreated, machine_id)
            VALUES ($1,$2,$3,$4,$5,CASE WHEN $6::boolean THEN now() ELSE NULL END,$7)
            RETURNING id, awb_number, batch_id, status, parcel_id, created_at, hawb_number, part, total, label_photo_ref, timecreated, status_ceisa, ceisa_response, machine_id
            """,
            awb_number,
            batch_id,
            hawb_number,
            part,
            total,
            qr_scanned,
            machine_id,
        )
        return _map_awb(row)

    async def save_oversized_capture(self, awb_id, *, awb_number, hawb_number, part, total, batch_id,
                                     crop_refs, sources, by):
        assert self._pool is not None
        async with self._pool.acquire() as conn:
            conn = _WarehouseConnection(conn)
            async with conn.transaction():
                if awb_id is None:
                    awb_id = await conn.fetchval(
                        """INSERT INTO cv.awb (awb_number, hawb_number, part, total, timecreated)
                           VALUES ($1,$2,$3,$4,now()) RETURNING id""", awb_number, hawb_number, part, total)
                elif await conn.fetchval(
                        "SELECT id FROM cv.awb WHERE id=$1 AND status='WAITING' AND parcel_id IS NULL FOR UPDATE",
                        awb_id) is None:
                    return None
                parcel_id = await conn.fetchval(
                    """INSERT INTO cv.parcel_identity (batch_id, track_id, idx, status, model_name, model_version,
                           crop_ref, crop_ref_side, awb_id, oversized_cargo, photo_source, photo_source_side, captured_by)
                       VALUES ($1, 1, 1, 'NEW', 'oversized-cargo', 'phone', $2, $3, $4, true, $5, $6, $7) RETURNING id""",
                    batch_id, *crop_refs, awb_id, *sources, by)
                # Leaving the queue: the next X-ray parcel must pair with the following koli.
                row = await conn.fetchrow(
                    "UPDATE cv.awb SET status='PAIRED', parcel_id=$2, paired_at=now(), batch_id=NULL WHERE id=$1 RETURNING *",
                    awb_id, parcel_id)
                return _map_awb(row), await self._get_in_conn(conn, parcel_id)

    async def list_awbs(self, status: str | tuple[str, ...] | None = None) -> list[AwbRecord]:
        if status == "WAITING":
            rows = await self._run(
                """SELECT * FROM cv.awb WHERE status IN ('WAITING', 'REWAITING')
                   ORDER BY COALESCE(rescan_queued_at, created_at), id"""
            )
        elif isinstance(status, tuple):
            rows = await self._run("SELECT * FROM cv.awb WHERE status=ANY($1::text[])", status)
        elif status:
            rows = await self._run("SELECT * FROM cv.awb WHERE status=$1 ORDER BY created_at, id", status)
        else:
            rows = await self._run("SELECT * FROM cv.awb ORDER BY created_at")
        return [_map_awb(row) for row in rows]

    async def list_rescan_notifications(self, email):
        rows = await self._run(
            """SELECT n.id AS notification_id, r.read_at,
                       COUNT(*) FILTER (WHERE r.read_at IS NULL) OVER () AS unread_count, a.*
                       FROM cv.notification n
                       LEFT JOIN cv.notification_read r ON r.notification_id=n.id AND r.email=$2
               JOIN cv.awb a ON a.id=n.awb_id AND a.rescan_requested_at=n.created_at
               WHERE n.warehouse=$1 AND n.kind='awb.rescan_requested'
                 AND a.status IN ('RESCAN', 'REWAITING')
               ORDER BY n.id DESC LIMIT 50""", current_warehouse(), email,
        )
        return (rows[0]["unread_count"] if rows else 0,
                [(row["notification_id"], row["read_at"], _map_awb(row)) for row in rows])

    async def mark_rescan_notification_read(self, awb_id, email):
        await self._run(
            """INSERT INTO cv.notification_read (notification_id, email)
               SELECT n.id, $3 FROM cv.notification n
               JOIN cv.awb a ON a.id=n.awb_id AND a.rescan_requested_at=n.created_at
               WHERE n.warehouse=$1 AND n.awb_id=$2 AND n.kind='awb.rescan_requested'
                 AND a.status IN ('RESCAN', 'REWAITING')
               ON CONFLICT DO NOTHING""", current_warehouse(), awb_id, email,
        )

    async def request_awb_rescan(self, awb_id, reason, priority, notes, requested_by):
        row = await self._runrow(
            """UPDATE cv.awb AS a SET status='RESCAN', rescan_reason=$2, rescan_priority=$3,
                      rescan_notes=$4, rescan_requested_by=$5, rescan_requested_at=now(), rescan_queued_at=NULL
               WHERE id=$1 AND status='PAIRED' AND EXISTS (
                   SELECT 1 FROM cv.parcel_identity p WHERE p.id=a.parcel_id AND NOT p.oversized_cargo
                   AND (NULLIF(p.crop_ref, '') IS NOT NULL OR NULLIF(p.crop_ref_side, '') IS NOT NULL)
               ) RETURNING *""",
            awb_id, reason, priority, notes, requested_by,
        )
        return _map_awb(row) if row is not None else None

    async def list_awb_rescan_archive(self, awb_id):
        rows = await self._run(
            """SELECT queued_at, captured_at, crop_ref, crop_ref_side, device_name FROM cv.awb_rescan_archive
               WHERE warehouse=$1 AND awb_id=$2 ORDER BY queued_at DESC""",
            current_warehouse(), awb_id,
        )
        return [dict(row) for row in rows]

    async def queue_awb_rescan(self, awb_id, requested_at, machine_id=None):
        row = await self._runrow(
            """UPDATE cv.awb SET status='REWAITING', rescan_queued_at=now(), batch_id=NULL,
                      machine_id=COALESCE($3, machine_id)
               WHERE id=$1 AND status='RESCAN' AND rescan_requested_at=$2 RETURNING *""",
            awb_id, requested_at, machine_id,
        )
        return _map_awb(row) if row is not None else None

    async def oversized_parcel_ids(self) -> set[int]:
        rows = await self._run("SELECT id FROM cv.parcel_identity WHERE oversized_cargo")
        return {row["id"] for row in rows}

    async def recent_monitor_captures(self, machine_id, since):
        return await self._run(
            """SELECT a.hawb_number, a.part, a.total, p.id AS parcel_id, p.crop_ref, p.crop_ref_side
               FROM cv.awb a JOIN cv.parcel_identity p ON p.id=a.parcel_id
               WHERE a.status='PAIRED' AND a.paired_at > $2 AND NOT p.oversized_cargo
                 AND COALESCE(p.machine_id, a.machine_id, 'DEFAULT')=$1
                 AND (NULLIF(p.crop_ref, '') IS NOT NULL OR NULLIF(p.crop_ref_side, '') IS NOT NULL)
               ORDER BY a.paired_at DESC, a.id DESC LIMIT 3""",
            machine_id, since,
        )

    async def daily_xray_captures(self, start, end):
        return await self._run(
            """SELECT a.awb_number AS mawb, a.hawb_number AS hawb, a.part, a.status_ceisa, a.ceisa_response,
                      p.id AS parcel_id, p.created_at, p.oversized_cargo
               FROM cv.parcel_identity p JOIN cv.awb a ON a.parcel_id=p.id
               WHERE p.created_at >= $1 AND p.created_at < $2
                 AND a.awb_number <> '' AND a.hawb_number <> ''
                 AND (NULLIF(p.crop_ref, '') IS NOT NULL OR NULLIF(p.crop_ref_side, '') IS NOT NULL)""",
            start, end,
        )

    async def awb_piece_counts(self, mawbs):
        """Pieces held in the AWB table per (MAWB, HAWB), whether scanned or still waiting."""
        return await self._run(
            """SELECT TRIM(awb_number) AS mawb, TRIM(hawb_number) AS hawb,
                      COUNT(DISTINCT part) + SUM(CASE WHEN part IS NULL THEN 1 ELSE 0 END) AS pieces
               FROM cv.awb WHERE TRIM(awb_number) = ANY($1::text[]) AND TRIM(hawb_number) <> ''
               GROUP BY TRIM(awb_number), TRIM(hawb_number)""",
            mawbs,
        )

    async def xray_captured_hawbs(self, since):
        """Scanned koli and last capture time per (MAWB, HAWB) whose newest capture is at or after ``since``."""
        return await self._run(
            """SELECT TRIM(a.awb_number) AS mawb, TRIM(a.hawb_number) AS hawb,
                      COUNT(*) AS scanned, MAX(p.created_at) AS last_captured
               FROM cv.awb a JOIN cv.parcel_identity p ON p.id=a.parcel_id
               WHERE a.status='PAIRED' AND TRIM(a.awb_number) <> '' AND TRIM(a.hawb_number) <> ''
               GROUP BY TRIM(a.awb_number), TRIM(a.hawb_number)
               HAVING MAX(p.created_at) >= $1""",
            since,
        )

    async def awb_table_page(self, **options):
        query, params = page_query(postgres=True, warehouse=current_warehouse(), **options)
        rows = await self._run(query, *params)
        return [_map_awb(row) for row in rows if row["id"] is not None], int(rows[0]["records"]), rows[0]["row_count"]

    async def awb_table_suggestions(self, field: str, query: str):
        params = (contains(query), current_warehouse()) if field == "clearance" else (contains(query),)
        rows = await self._run(suggestion_query(field, postgres=True), *params)
        return [row["value"] for row in rows]

    async def recent_awbs(self, limit: int, *, grouped: bool = False) -> list[AwbRecord]:
        if grouped:
            rows = await self._run(RECENT_AWB_GROUPS_SQL.format(table="cv.awb", limit="$1"), limit)
            return [_map_awb(row) for row in rows]
        rows = await self._run(
            """SELECT id, awb_number, batch_id, status, parcel_id, created_at, hawb_number, part, total,
                      label_photo_ref, timecreated, status_ceisa, ceisa_response
               FROM cv.awb ORDER BY id DESC LIMIT $1""",
            limit,
        )
        return [_map_awb(row) for row in rows]

    async def get_awb(self, awb_id: int) -> AwbRecord | None:
        row = await self._runrow(
            "SELECT * FROM cv.awb WHERE id=$1",
            awb_id,
        )
        return _map_awb(row) if row is not None else None

    async def attach_label_photo(self, awb_id: int, ref: str) -> bool:
        row = await self._runrow(
            "UPDATE cv.awb SET label_photo_ref=$2 WHERE id=$1 AND label_photo_ref IS NULL RETURNING id",
            awb_id, ref,
        )
        return row is not None

    async def delete_awb(self, awb_id: int, *, force: bool = False) -> bool:
        assert self._pool is not None
        async with self._pool.acquire() as conn:
            conn = _WarehouseConnection(conn)
            async with conn.transaction():
                awb = await conn.fetchrow("SELECT awb_number, parcel_id FROM cv.awb WHERE id=$1 FOR UPDATE", awb_id)
                if awb is None:
                    return False
                if awb["parcel_id"] is not None:
                    if not force:
                        return False
                    unlinked = await conn.fetch(
                        "UPDATE cv.parcel_identity SET awb_id=NULL WHERE awb_id=$1 RETURNING id",
                        awb_id,
                    )
                    for row in unlinked:
                        await conn.execute(
                            "INSERT INTO cv.review_audit (identity_id, action, operator, reason)"
                            " VALUES ($1, 'AWB_FORCE_UNLINK', 'operator', $2)",
                            row["id"],
                            f"AWB {awb['awb_number']} force-deleted; parcel unlinked",
                        )
                await conn.execute("DELETE FROM cv.awb WHERE id=$1", awb_id)
                return True


def json_dumps_hu(hu: list[float]) -> str:
    import json

    return json.dumps(hu)


def _map_awb(row) -> AwbRecord:
    return AwbRecord(
        id=row["id"],
        awb_number=row["awb_number"],
        batch_id=row["batch_id"],
        status=row["status"],
        parcel_id=row["parcel_id"],
        created_at=row["created_at"],
        hawb_number=row["hawb_number"],
        part=row["part"],
        total=row["total"],
        label_photo_ref=row.get("label_photo_ref"),
        timecreated=row.get("timecreated"),
        status_ceisa=row.get("status_ceisa", "queued"),
        ceisa_response=row.get("ceisa_response"),
        rescan_queued_at=row.get("rescan_queued_at"),
        rescan_requested_at=row.get("rescan_requested_at"),
        rescan_requested_by=row.get("rescan_requested_by"),
        rescan_notes=row.get("rescan_notes"),
        rescan_priority=row.get("rescan_priority"),
        rescan_reason=row.get("rescan_reason"),
        machine_id=row.get("machine_id"),
    )
