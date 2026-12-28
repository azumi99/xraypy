"""Identity store access — pgvector (primary) and sqlite+numpy (dev/fallback).

Both implement the same ``IdentityStore`` interface. Vector comparison is
ALWAYS restricted to rows with the active ``model_name``/``model_version``
so embeddings from different models are never mixed.

idx assignment: only NEW parcels get an idx. The pgvector store takes a
transaction-scoped advisory lock per batch (multi-instance safe); the sqlite
store uses a process lock (single instance). No gaps: DUPLICATE/REVIEW rows
keep idx NULL and never consume a number.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
from pydantic import ValidationError

from ..config import DedupConfig, Settings, XrayMachineConfig
from .shape_filter import ShapeFeatures, candidates_match

logger = logging.getLogger(__name__)


async def import_legacy_xray_devices(store: IdentityStore, directory: Path) -> None:
    for warehouse in ("cas", "bgd"):
        if await store.get_xray_device(warehouse) is not None:
            continue
        try:
            data = await asyncio.to_thread((directory / f"{warehouse}.json").read_bytes)
            config = XrayMachineConfig.model_validate_json(data)
        except FileNotFoundError:
            continue
        except (OSError, ValidationError):
            logger.warning("Could not import local X-ray device settings for %s", warehouse)
            continue
        await store.save_xray_device(warehouse, config.model_dump_json(by_alias=True), overwrite=False)


ACTIONS_REVIEW = "NOT_DUPLICATE", "CONFIRM_DUPLICATE", "RESCAN_INTENTIONAL"


@dataclass(slots=True)
class IdentityRecord:
    id: int
    batch_id: str
    track_id: int
    status: str  # NEW | REVIEW | DUPLICATE
    idx: int | None = None
    duplicate_of: int | None = None
    sim_score: float | None = None
    review_reason: str | None = None
    model_name: str = ""
    model_version: str = ""
    area: float | None = None
    aspect_ratio: float | None = None
    hu_moments: list[float] = field(default_factory=list)
    crop_ref: str | None = None
    crop_ref_side: str | None = None
    awb_id: int | None = None
    awb_number: str | None = None
    created_at: datetime | None = None
    device_name: str | None = None
    # Oversized cargo: phone photos of the goods stored like an X-ray capture (no X-ray, no embedding).
    oversized_cargo: bool = False
    photo_source: str | None = None
    photo_source_side: str | None = None
    captured_by: str | None = None


OVERSIZED_PARCEL_FIELDS = ("oversized_cargo", "photo_source", "photo_source_side", "captured_by")
OVERSIZED_BATCH_PREFIX = "oversized-"


def oversized_parcel_values(row) -> dict:
    """Oversized columns of a parcel row; absent on rows from partial SELECTs."""
    keys = row.keys()
    return {name: (bool(row[name]) if name == "oversized_cargo" else row[name])
            for name in OVERSIZED_PARCEL_FIELDS if name in keys}


@dataclass(slots=True)
class AwbRecord:
    id: int
    awb_number: str
    batch_id: str | None
    status: str  # WAITING | PAIRED | CANCELLED | RESCAN | REWAITING
    parcel_id: int | None
    created_at: datetime | None = None
    hawb_number: str | None = None
    part: int | None = None
    total: int | None = None
    label_photo_ref: str | None = None
    timecreated: datetime | str | None = None
    status_ceisa: str = "queued"
    ceisa_response: str | None = None
    rescan_reason: str | None = None
    rescan_priority: str | None = None
    rescan_notes: str | None = None
    rescan_requested_by: str | None = None
    rescan_requested_at: datetime | str | None = None
    rescan_queued_at: datetime | str | None = None
    machine_id: str | None = None


@dataclass(slots=True)
class SimilarMatch:
    record: IdentityRecord
    similarity: float
    orientation: int


RECENT_AWB_GROUPS_SQL = """
    WITH groups AS (
        SELECT *, CASE WHEN TRIM(awb_number) <> '' AND TRIM(hawb_number) <> ''
                       THEN MAX(id) OVER (PARTITION BY TRIM(awb_number), TRIM(hawb_number))
                       ELSE id END AS latest_id
        FROM {table}
    ), ranked AS (
        SELECT *, DENSE_RANK() OVER (ORDER BY latest_id DESC) AS group_rank FROM groups
    )
    SELECT * FROM ranked WHERE group_rank <= {limit} ORDER BY id DESC
"""


class IdentityStore(ABC):
    """Async interface shared by pgvector and sqlite backends."""

    @abstractmethod
    async def initialize(self) -> None: ...

    @abstractmethod
    async def close(self) -> None: ...

    @abstractmethod
    async def get_xray_device(self, warehouse: str) -> str | None: ...

    @abstractmethod
    async def save_xray_device(self, warehouse: str, config: str, *, overwrite: bool = True, device_name: str | None = None) -> None: ...

    @abstractmethod
    async def list_xray_machines(self, warehouse: str) -> list[dict]: ...

    @abstractmethod
    async def get_xray_machine(self, warehouse: str, machine_id: str) -> dict | None: ...

    @abstractmethod
    async def write_xray_machine(self, warehouse: str, machine_id: str, name: str, config: str,
                                 *, create: bool = False) -> bool: ...

    # -- parcels ----------------------------------------------------------
    @abstractmethod
    async def get_by_track(self, batch_id: str, track_id: int) -> IdentityRecord | None: ...

    @abstractmethod
    async def get(self, identity_id: int) -> IdentityRecord | None: ...

    @abstractmethod
    async def get_many_metadata(self, identity_ids: list[int]) -> dict[int, IdentityRecord]:
        """Fetch parcel display metadata in the current warehouse."""

    @abstractmethod
    async def photo_reference_exists(self, ref: str) -> bool:
        """Check whether a photo reference belongs to the current warehouse."""

    @abstractmethod
    async def photo_references_existing(self, refs: list[str]) -> set[str]:
        """Find referenced photos in the current warehouse using a single query."""

    @abstractmethod
    async def list_photo_references(self) -> list[str]:
        """List photo references in the current warehouse for recovery."""

    async def photo_recovery_metadata(self, ref: str):
        """Return the unique parcel view and paired AWB for a referenced photo."""
        raise NotImplementedError

    @abstractmethod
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
        """Top-K nearest stored parcels (active model only, scope-aware,
        shape-prefiltered), best-first."""

    @abstractmethod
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
        """Insert without idx (REVIEW / DUPLICATE). embedding may be None when
        inference failed (stored as NULL; searches skip NULL rows)."""

    @abstractmethod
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
        """Atomically: lock batch -> next idx -> insert NEW -> pair next WAITING AWB."""

    @abstractmethod
    async def promote_to_new(
        self, identity_id: int, *, require_awb: bool
    ) -> tuple[IdentityRecord, AwbRecord | None]:
        """REVIEW -> NEW with the next idx (review resolution path)."""

    @abstractmethod
    async def resolve(
        self, identity_id: int, action: str, operator: str, reason: str | None
    ) -> IdentityRecord | None:
        """CONFIRM_DUPLICATE / RESCAN_INTENTIONAL (NOT_DUPLICATE -> promote_to_new)."""

    @abstractmethod
    async def pending_reviews(self) -> list[IdentityRecord]: ...

    @abstractmethod
    async def confirm_duplicate_target(self, identity_id: int) -> IdentityRecord | None:
        """Best stored match for a REVIEW parcel being confirmed as duplicate."""

    @abstractmethod
    async def add_side_capture(
        self,
        identity_id: int,
        embedding: np.ndarray | None,
        crop_ref: str,
        *,
        model_name: str,
        model_version: str,
    ) -> None:
        """Attach the second-POV (side) crop + its embedding (orientation=1).
        The variant participates in duplicate search automatically."""

    @abstractmethod
    async def list_audit(self, identity_id: int) -> list[dict]:
        """Audit rows for one parcel, newest first."""

    @abstractmethod
    async def insert_audit(
        self,
        identity_id: int,
        action: str,
        operator: str,
        reason: str | None,
        sim_score: float | None,
        model_version: str | None,
    ) -> None: ...

    @abstractmethod
    async def last_idx(self, batch_id: str) -> int: ...

    # -- AWBs -------------------------------------------------------------
    @abstractmethod
    async def label_mawbs(self, hawb_number: str) -> list[str]:
        """Distinct MAWBs for an exact HAWB in the current warehouse's labels."""

    @abstractmethod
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
    ) -> AwbRecord: ...

    @abstractmethod
    async def save_oversized_capture(
        self,
        awb_id: int | None,
        *,
        awb_number: str,
        hawb_number: str,
        part: int,
        total: int,
        batch_id: str,
        crop_refs: tuple[str, str],
        sources: tuple[str, str],
        by: str,
    ) -> tuple[AwbRecord, IdentityRecord] | None:
        """Pair a phone-photo parcel with a new koli, or with WAITING koli ``awb_id``.

        Returns None when ``awb_id`` is no longer a WAITING koli without a parcel.
        """

    @abstractmethod
    async def list_awbs(self, status: str | tuple[str, ...] | None = None) -> list[AwbRecord]: ...

    async def oversized_parcel_ids(self) -> set[int]: ...

    async def recent_monitor_captures(self, machine_id: str, since: datetime): ...

    @abstractmethod
    async def list_rescan_notifications(self, email: str): ...

    @abstractmethod
    async def mark_rescan_notification_read(self, awb_id: int, email: str) -> None: ...

    @abstractmethod
    async def recent_awbs(self, limit: int, *, grouped: bool = False) -> list[AwbRecord]: ...

    @abstractmethod
    async def get_awb(self, awb_id: int) -> AwbRecord | None: ...

    @abstractmethod
    async def delete_awb(self, awb_id: int, *, force: bool = False) -> bool:
        """Permanently remove an AWB. WAITING/CANCELLED always deletable;
        PAIRED only with force=True (unlinks the parcel first, which becomes
        AWB-less; every unlinked parcel is recorded in review_audit)."""


def make_store(settings: Settings) -> IdentityStore:
    if settings.dedup.store == "pgvector":
        from .pg_store import PgVectorStore

        return PgVectorStore(settings)
    from .sqlite_store import SqliteStore

    return SqliteStore(settings)


# ---------------------------------------------------------------------------
# shared helpers
# ---------------------------------------------------------------------------


def scope_window(cfg: DedupConfig, batch_id: str) -> tuple[str | None, datetime | None]:
    """Returns (batch_filter, since) for the configured dedup scope."""
    if cfg.scope == "batch":
        return batch_id, None
    if cfg.scope == "day":
        today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        return None, today
    return None, None


def filter_candidates_by_shape(
    matches: list[SimilarMatch],
    shape: ShapeFeatures | None,
    cfg: DedupConfig,
) -> list[SimilarMatch]:
    if shape is None:
        return matches
    kept = []
    for m in matches:
        rec = m.record
        if candidates_match(shape, rec.area, rec.aspect_ratio, rec.hu_moments, cfg.shape_filter):
            kept.append(m)
    if not kept and matches:
        logger.debug("shape pre-filter removed all %d vector candidates", len(matches))
    return kept


def hu_from_json(raw: str | None) -> list[float]:
    if not raw:
        return []
    try:
        return [float(v) for v in json.loads(raw)]
    except (ValueError, TypeError):
        return []


def default_crop_path(crop_dir: Path, batch_id: str, track_id: int) -> Path:
    safe_batch = batch_id.replace("/", "_")
    return crop_dir / safe_batch / f"track_{track_id}.png"


class AwbExistsError(RuntimeError):
    """AWB number already exists in the queue."""


class AwbRequiredError(RuntimeError):
    """NEW parcel but no WAITING AWB and require_for_new is set."""


def new_batch_id() -> str:
    return datetime.now(UTC).strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
