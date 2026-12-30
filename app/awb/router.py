"""REST endpoints for AWB queue management."""

from __future__ import annotations

import asyncio
import csv
import logging
import os
import tempfile
import time
import uuid
from datetime import date
from io import BytesIO, StringIO
from pathlib import Path
from typing import Annotated, Any, Literal

import cv2
import jwt
import numpy as np
from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response
from PIL import Image, UnidentifiedImageError
from pydantic import AwareDatetime, BaseModel, Field, ValidationError, model_validator

from ..live import live_resources
from ..security import identity, require_operator
from ..warehouse import current_warehouse
from ..xray_machines import MachineChoiceError, queue_machine, warehouse_machines
from .manifest import (
    fetch_cas_bc11,
    fetch_manifest,
    mawb_candidates,
    search_bgd_bc11,
    search_cas_bc11,
    search_flight_dates,
    search_flights,
    suggest_bgd_bc11,
    suggest_cas_bc11,
)
from .service import AwbPairedError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/awb", tags=["awb"])


class AwbBody(BaseModel):
    awb_number: str | None = Field(default=None, min_length=3, max_length=128)
    qr_code: str | None = Field(default=None, min_length=1, max_length=128)
    batch_id: str | None = None
    hawb_number: str | None = Field(default=None, min_length=1, max_length=64)
    part: int | None = Field(default=None, strict=True, ge=1, le=2147483647)
    total: int | None = Field(default=None, strict=True, ge=1, le=2147483647)
    proof_token: str | None = Field(default=None, max_length=4096)
    rescan: bool = False
    machine_id: str | None = Field(default=None, pattern=r"^[A-Z0-9][A-Z0-9_-]{0,31}$")

    @model_validator(mode="after")
    def validate_input(self):
        if self.qr_code is not None and self.awb_number is not None:
            raise ValueError("Send qr_code or awb_number, not both")
        # Older mobile clients put the complete QR payload in awb_number.
        raw = self.qr_code if self.qr_code is not None else self.awb_number
        if raw is None or not raw.strip():
            raise ValueError("qr_code or awb_number is required")
        raw = raw.strip()
        if self.qr_code is not None or raw.count("_") >= 2:
            pieces = raw.rsplit("_", 2)
            if (len(pieces) != 3 or not pieces[0].strip() or len(pieces[0]) > 64
                    or any(not value.isascii() or not value.isdecimal() for value in pieces[1:])):
                raise ValueError("QR must use HAWB_PART_JUMLAH with positive integer Part and Total")
            hawb, part, total = pieces[0], int(pieces[1]), int(pieces[2])
            if not 1 <= part <= total <= 2147483647:
                raise ValueError("QR requires 1 <= Part <= Total <= 2147483647")
            for name, value in (("hawb_number", hawb), ("part", part), ("total", total)):
                if getattr(self, name) is not None and getattr(self, name) != value:
                    raise ValueError(f"{name} conflicts with QR payload")
                setattr(self, name, value)
            self.qr_code = raw
            self.awb_number = None
        else:
            if not 3 <= len(raw) <= 64:
                raise ValueError("awb_number must contain 3 to 64 characters")
            self.awb_number = raw
        if (self.part is None) != (self.total is None):
            raise ValueError("Part and Total must be supplied together")
        if self.part is not None and self.part > self.total:
            raise ValueError("Part must not exceed Total")
        if self.hawb_number is not None and not self.hawb_number.strip():
            raise ValueError("hawb_number must not be blank")
        if self.proof_token is not None and self.qr_code is None:
            raise ValueError("proof_token requires a QR payload")
        if self.rescan and (self.qr_code is None or self.proof_token is None):
            raise ValueError("rescan requires a verified QR payload")
        return self


class QrCheckBody(BaseModel):
    qr_code: str = Field(min_length=1, max_length=128)

    @model_validator(mode="after")
    def validate_qr(self):
        AwbBody(qr_code=self.qr_code)
        return self


class RescanBody(BaseModel):
    reason: Literal["Objek tertutup", "Citra kabur", "Anomali lainnya", "Tertukar"]
    priority: Literal["Normal", "Tinggi", "Mendesak"]
    notes: str = Field(default="", max_length=500)


@router.get("/rescans")
async def list_rescans(request: Request, _: None = Depends(require_operator)) -> dict[str, Any]:
    items = await request.app.state.store.list_awbs(("RESCAN", "REWAITING"))
    items.sort(key=lambda entry: (_rescan_time(entry), entry.id), reverse=True)
    return {"items": [_dump(item) for item in items]}


@router.post("/{awb_id}/rescan")
async def request_rescan(
    awb_id: int, body: RescanBody, request: Request, _: None = Depends(require_operator),
) -> dict[str, Any]:
    store = request.app.state.store
    if await store.get_awb(awb_id) is None:
        raise HTTPException(404, "AWB tidak ditemukan.")
    item = await store.request_awb_rescan(
        awb_id, body.reason, body.priority, body.notes.strip(), identity(request)["email"],
    )
    if item is None:
        raise HTTPException(409, "Koli harus berstatus Complete dan memiliki foto X-ray untuk mengajukan Rescan.")
    await live_resources(request.app).bus.publish("awb.rescan_requested", {"id": item.id})
    return _dump(item)


def _rescan_time(item) -> str:
    value = item.rescan_requested_at
    return value.isoformat() if hasattr(value, "isoformat") else value or ""


async def _dump_detail(request: Request, a) -> dict[str, Any]:
    """AWB record + paired parcel details (idx, status, crop for the photo)."""
    rec = await request.app.state.store.get(a.parcel_id) if a.parcel_id else None
    return _dump_with_parcel(a, rec)


def _dump_with_parcel(a, rec) -> dict[str, Any]:
    d = _dump(a)
    if rec is not None:
        created = rec.created_at.isoformat() if rec.created_at else None
        d["parcel"] = {
            "id": rec.id,
            "idx": rec.idx,
            "status": rec.status,
            "batch_id": rec.batch_id,
            "track_id": rec.track_id,
            "crop_ref": rec.crop_ref,
            "crop_ref_side": rec.crop_ref_side,
            "device_name": rec.device_name,
            "sim_score": rec.sim_score,
            "created_at": created,
            "oversized_cargo": bool(getattr(rec, "oversized_cargo", False)),
            **({"photo_source": rec.photo_source, "photo_source_side": rec.photo_source_side,
                "captured_by": rec.captured_by} if getattr(rec, "oversized_cargo", False) else {}),
        }
    return d


async def _dump_list(request: Request, items) -> dict[str, Any]:
    ids = list({a.parcel_id for a in items if a.parcel_id})
    parcels = await request.app.state.store.get_many_metadata(ids) if ids else {}
    return {"items": [_dump_with_parcel(a, parcels.get(a.parcel_id)) for a in items]}


async def _resolve_qr(body: AwbBody, request: Request):
    mawbs = await mawb_candidates(current_warehouse(), body.hawb_number)
    if mawbs is None:
        raise HTTPException(503, "Manifest tidak tersedia. Periksa koneksi lalu coba lagi.")
    source = "manifest"
    if not mawbs:
        mawbs = await request.app.state.store.label_mawbs(body.hawb_number)
        source = "label"
    if not mawbs:
        raise HTTPException(422, f"HAWB {body.hawb_number!r} tidak ditemukan di manifest atau label gudang ini")
    if len(mawbs) != 1:
        raise HTTPException(422, f"HAWB {body.hawb_number!r} maps to multiple MAWBs in this warehouse's {source}; resolve the ambiguous data")
    mawb = mawbs[0].strip()
    if not mawb:
        raise HTTPException(422, f"HAWB {body.hawb_number!r} has no usable MAWB in this warehouse's {source}")
    return mawb, await _find_qr_match(body, request, mawb), source


async def _find_qr_match(body: AwbBody, request: Request, mawb: str):
    existing = [
        a for a in await request.app.state.awb.all()
        if a.awb_number == mawb and a.hawb_number == body.hawb_number and a.part == body.part
    ]
    if len(existing) > 1:
        raise HTTPException(409, "Multiple AWBs match this MAWB, HAWB and part; resolve the duplicate records")
    return existing[0] if existing else None


@router.post("/qr-check")
async def check_qr(body: QrCheckBody, request: Request, _: None = Depends(require_operator)) -> dict[str, Any]:
    user = identity(request)
    if not user or not user.get("email"):
        raise HTTPException(401, "authentication required")
    parsed = AwbBody(qr_code=body.qr_code)
    mawb, match, source = await _resolve_qr(parsed, request)
    now = int(time.time())
    rescan_status = match.status.lower() if match and match.status in ("RESCAN", "REWAITING") else None
    rescan_claim = {"rescan_id": match.id, "rescan_at": _rescan_time(match)} if rescan_status == "rescan" else {}
    proof = jwt.encode({"purpose": "awb-qr-proof", "sub": user["email"],
                        "warehouse": current_warehouse(), "qr": parsed.qr_code,
                        "mawb": mawb, "iat": now, "exp": now + 300, **rescan_claim},
                       request.app.state.settings.jwt_secret, algorithm="HS256")
    return {"existing": match is not None, "mawb": mawb, "hawb_number": parsed.hawb_number,
            "part": parsed.part, "total": parsed.total, "proof_token": proof, "source": source,
            "awb": await _dump_detail(request, match) if match else None,
            **({"rescan_status": rescan_status} if rescan_status else {})}


async def _queue_machine(request: Request, machine_id: str | None) -> str:
    state = request.app.state
    try:
        return await queue_machine(state.store, current_warehouse(), machine_id)
    except MachineChoiceError as exc:
        raise HTTPException(422, str(exc)) from None


@router.get("/machines")
async def list_queue_machines(request: Request, _: None = Depends(require_operator)) -> dict[str, Any]:
    """X-ray machines whose AWB queues a scanner can join in this warehouse."""
    state = request.app.state
    items = await warehouse_machines(state.store, current_warehouse())
    return {"items": items, "required": len(items) > 1}


def _verify_proof(request: Request, body: AwbBody) -> dict[str, Any]:
    """Claims of a qr-check proof issued to this user for this QR and warehouse."""
    user = identity(request)
    if not user or not user.get("email"):
        raise HTTPException(401, "authentication required")
    try:
        claims = jwt.decode(body.proof_token, request.app.state.settings.jwt_secret,
                            algorithms=["HS256"], options={"require": ["purpose", "sub", "warehouse", "qr", "mawb", "iat", "exp"]})
        if (claims["purpose"] != "awb-qr-proof" or claims["sub"] != user["email"]
                or claims["warehouse"] != current_warehouse() or claims["qr"] != body.qr_code
                or not isinstance(claims["mawb"], str) or not claims["mawb"].strip()
                or claims["mawb"] != claims["mawb"].strip()
                or type(claims["iat"]) is not int or type(claims["exp"]) is not int
                or not 0 < claims["exp"] - claims["iat"] <= 300):
            raise ValueError("invalid proof claims")
    except (jwt.InvalidTokenError, ValueError, TypeError, KeyError):
        raise HTTPException(422, "QR proof invalid or expired; run qr-check again and retry") from None
    return claims


@router.post("")
async def insert_awb(body: AwbBody, request: Request, _: None = Depends(require_operator)) -> dict[str, Any]:
    service = request.app.state.awb
    machine_id = await _queue_machine(request, body.machine_id)
    mawb = body.awb_number
    if body.qr_code is not None:
        async with service.qr_locks[current_warehouse()]:
            if body.proof_token is not None:
                claims = _verify_proof(request, body)
                mawb = claims["mawb"]
                match = await _find_qr_match(body, request, mawb)
            else:
                mawb, match, _ = await _resolve_qr(body, request)
            if body.rescan:
                if (not match or claims.get("rescan_id") != match.id
                        or claims.get("rescan_at") != _rescan_time(match)):
                    raise HTTPException(409, "Koli ini belum ditandai Rescan atau permintaannya sudah berubah.")
                if match.status == "REWAITING":
                    return {**await _dump_detail(request, match), "existing": True}
                queued = await request.app.state.store.queue_awb_rescan(
                    match.id, match.rescan_requested_at, machine_id)
                if queued is None:
                    raise HTTPException(409, "Status rescan sudah berubah. Pindai ulang label.")
                await live_resources(request.app).bus.publish("awb.waiting_changed", {"id": queued.id})
                return {**await _dump_detail(request, queued), "existing": True}
            if match:
                out = await _dump_detail(request, match)
                out["existing"] = True
                return out
            record = await service.insert(mawb, body.batch_id, body.hawb_number, body.part, body.total,
                                          qr_scanned=True, machine_id=machine_id)
    else:
        record = await service.insert(mawb, body.batch_id, body.hawb_number, body.part, body.total,
                                      machine_id=machine_id)
    await live_resources(request.app).bus.publish("awb.inserted", {"awb": _dump(record)})
    return await _dump_detail(request, record)


@router.get("/waiting")
async def list_waiting(
    request: Request,
    machine: Annotated[str | None, Query(pattern=r"^[A-Z0-9][A-Z0-9_-]{0,31}$")] = None,
    _: None = Depends(require_operator),
) -> dict[str, Any]:
    service = request.app.state.awb
    items = await service.waiting(machine)
    return await _dump_list(request, items)


MatrixText = Annotated[str, Field(max_length=1024)]
MATRIX_EXPORT_COLUMNS = (
    "MAWB", "HAWB", "Pieces", "Waktu dibuat di manifest (WIB)",
    "Waktu scan label (WIB)", "Waktu foto X-ray terakhir (WIB)",
    "Waktu kirim CEISA (WIB)", "Waktu respons CEISA terakhir (WIB)",
)


class MatrixExportRow(BaseModel):
    mawb: MatrixText
    hawb: MatrixText
    pieces: int | None
    manifest_at: MatrixText
    label_scanned_at: MatrixText = ""
    xray_at: MatrixText
    ceisa_at: MatrixText = ""
    ceisa_response_at: MatrixText = ""


class MatrixExportBody(BaseModel):
    format: Literal["csv", "xlsx"]
    rows: list[MatrixExportRow] = Field(max_length=20000)


@router.post("/matrix/export")
def export_matrix(body: MatrixExportBody, _: None = Depends(require_operator)) -> Response:
    rows = [MATRIX_EXPORT_COLUMNS, *(
        (row.mawb, row.hawb, row.pieces, row.manifest_at, row.label_scanned_at,
         row.xray_at, row.ceisa_at, row.ceisa_response_at) for row in body.rows
    )]
    headers = {"Content-Disposition": f'attachment; filename="matrix.{body.format}"', "Cache-Control": "no-store"}
    if body.format == "csv":
        output = StringIO(newline="")
        writer = csv.writer(output)
        for row in rows:
            writer.writerow([
                "'" + value if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@"))
                else value for value in row
            ])
        return Response(output.getvalue().encode("utf-8-sig"), media_type="text/csv", headers=headers)

    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell

    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet("Matrix")
    for row in rows:
        cells = [WriteOnlyCell(sheet, value=value) for value in row]
        for cell, value in zip(cells, row):
            if isinstance(value, str):
                cell.data_type = "s"
        sheet.append(cells)
    output = BytesIO()
    workbook.save(output)
    return Response(output.getvalue(),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers=headers)


@router.get("/recent")
async def list_recent(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
    grouped: bool = False,
    _: None = Depends(require_operator),
) -> dict[str, Any]:
    items = await request.app.state.store.recent_awbs(limit, grouped=grouped)
    return await _dump_table(request, items)


MAX_FLIGHT_DAYS = 92  # a longer range would pull too much of the manifest


def _flight_dates(first: date | None, last: date | None) -> tuple[date, date] | None:
    """Inclusive flight date range; one side alone filters a single day."""
    if first is None and last is None:
        return None
    first, last = first or last, last or first
    if first > last:
        raise HTTPException(422, "Tanggal penerbangan sampai harus sama atau setelah tanggal dari.")
    if (last - first).days >= MAX_FLIGHT_DAYS:
        raise HTTPException(422, f"Rentang tanggal penerbangan maksimal {MAX_FLIGHT_DAYS} hari.")
    return first, last


@router.get("/table")
async def list_table(
    request: Request,
    page: Annotated[int, Query(ge=1, le=100_000_000)] = 1,
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
    grouped: bool = False,
    mawb: Annotated[str, Query(max_length=128)] = "",
    hawb: Annotated[str, Query(max_length=128)] = "",
    clearance: Annotated[str, Query(max_length=128)] = "",
    flight: Annotated[str, Query(max_length=128)] = "",
    bc11: Annotated[str, Query(max_length=128)] = "",
    status_ceisa: Annotated[str, Query(max_length=128)] = "",
    oversized: bool = False,
    start: AwareDatetime | None = None,
    end: AwareDatetime | None = None,
    flight_from: date | None = None,
    flight_to: date | None = None,
    _: None = Depends(require_operator),
) -> dict[str, Any]:
    warehouse = current_warehouse()
    bc11 = bc11.strip()
    empty = {"items": [], "record_count": 0, "row_count": 0}
    flight_dates = _flight_dates(flight_from, flight_to)
    bc11_mawbs = None
    pair_filters = []  # manifest (MAWB, HAWB) pairs per filter; the table compares them trimmed
    if bc11:
        try:
            if warehouse == "cas":
                bc11_mawbs = matches = await search_cas_bc11(bc11)
            else:
                matches = await search_bgd_bc11(bc11)
                pair_filters.append(matches)
        except Exception as exc:
            logger.warning("%s BC11 filter unavailable: %s", warehouse.upper(), type(exc).__name__)
            raise HTTPException(503, f"Manifest {warehouse.upper()} tidak tersedia untuk filter BC11.") from exc
        if not matches:
            return empty
    if flight.strip():
        try:
            pair_filters.append(await search_flights(warehouse, flight.strip()))
        except Exception:
            logger.exception("flight lookup failed")
            raise HTTPException(503, "Manifest tidak tersedia untuk filter Flight.") from None
    if flight_dates:
        try:
            pair_filters.append(await search_flight_dates(warehouse, *flight_dates))
        except Exception as exc:
            logger.warning("%s flight date filter unavailable: %s", warehouse.upper(), type(exc).__name__)
            raise HTTPException(503, "Manifest tidak tersedia untuk filter Tanggal Penerbangan.") from exc
    flight_pairs = None
    if pair_filters:
        flight_pairs = sorted(set.intersection(*(
            {(str(m).strip(), str(h).strip()) for m, h in pairs} for pairs in pair_filters
        )))
        if not flight_pairs:
            return empty
    items, records, rows = await request.app.state.store.awb_table_page(
        grouped=grouped, page=page, limit=limit, mawb=mawb.strip(), hawb=hawb.strip(),
        clearance=clearance.strip(), start=start, end=end, flight_pairs=flight_pairs, bc11_mawbs=bc11_mawbs,
        status_ceisa=status_ceisa.strip().upper(), oversized=oversized,
    )
    if bc11_mawbs is not None:
        table = await _dump_table(request, items)
        for item in table["items"]:
            item["bc11"] = bc11
    elif warehouse == "cas" and items:
        table = await _dump_cas_table(request, items)
    else:
        table = await _dump_table(request, items)
    return {**table, "record_count": records, "row_count": rows}


@router.get("/table-suggestions")
async def table_suggestions(
    request: Request,
    field: Literal["mawb", "hawb", "clearance", "flight", "bc11", "status_ceisa"],
    q: Annotated[str, Query(max_length=128)] = "",
    _: None = Depends(require_operator),
) -> list[str]:
    if field == "bc11":
        warehouse = current_warehouse()
        try:
            return await (suggest_cas_bc11 if warehouse == "cas" else suggest_bgd_bc11)(q.strip())
        except Exception as exc:
            logger.warning("%s BC11 suggestions unavailable: %s", warehouse.upper(), type(exc).__name__)
            raise HTTPException(503, "Saran BC11 tidak tersedia.") from exc
    if field != "flight":
        return await request.app.state.store.awb_table_suggestions(field, q.strip())
    try:
        return await search_flights(current_warehouse(), q.strip(), suggestions=True)
    except Exception:
        logger.exception("flight suggestions lookup failed")
        raise HTTPException(503, "Saran Flight tidak tersedia.") from None


@router.get("/{awb_id}")
async def get_awb(
    awb_id: int, request: Request, _: None = Depends(require_operator), include_table: bool = False,
) -> dict[str, Any]:
    """Detail satu AWB + parcel terpasang (untuk halaman /awb/:id)."""
    target = await request.app.state.store.get_awb(awb_id)
    if target is None:
        raise HTTPException(status_code=404, detail="AWB not found")
    archive = await request.app.state.store.list_awb_rescan_archive(awb_id)
    if include_table:
        table = await (_dump_cas_table(request, [target]) if current_warehouse() == "cas"
                       else _dump_table(request, [target]))
        item = table["items"][0]
        if archive:
            item["rescan_archive"] = archive
        return item
    out = await _dump_detail(request, target)
    out["rescan_archive"] = archive
    if target.parcel_id:
        out["audit"] = await request.app.state.store.list_audit(target.parcel_id)
    return out


PHOTO_MAX_BYTES = 10 * 1024 * 1024
PHOTO_MAX_PIXELS = 24_000_000
# Phone photos of oversized cargo come straight from 48-50 MP cameras or the gallery;
# they are accepted larger, then downscaled into capture PNGs (which also drops EXIF/GPS).
PHONE_PHOTO_MAX_BYTES = 30 * 1024 * 1024
PHONE_PHOTO_MAX_PIXELS = 64_000_000
# Stored as capture PNGs (lossless), so keep them well under the 12 MiB sync limit.
PHONE_PHOTO_MAX_SIDE = 1600


async def _read_photo_upload(file: UploadFile, max_bytes: int = PHOTO_MAX_BYTES,
                             max_pixels: int = PHOTO_MAX_PIXELS) -> tuple[bytes, str]:
    """Validated JPEG/PNG bytes and their file extension."""
    data = await file.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise HTTPException(413, f"Image exceeds {max_bytes // (1024 * 1024)} MiB")
    if file.content_type == "image/jpeg" and data.startswith(b"\xff\xd8\xff"):
        ext = "jpg"
    elif file.content_type == "image/png" and data.startswith(b"\x89PNG\r\n\x1a\n"):
        ext = "png"
    else:
        raise HTTPException(422, "Expected a JPEG or PNG image")
    try:
        with Image.open(BytesIO(data)) as header:
            if header.width * header.height > max_pixels:
                raise HTTPException(413, f"Image exceeds {max_pixels // 1_000_000} megapixels")
            if header.format != ("JPEG" if ext == "jpg" else "PNG"):
                raise HTTPException(422, "Image format does not match content type")
            header.verify()
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise HTTPException(422, "Invalid image") from None
    try:
        image = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
    except cv2.error:
        image = None
    if image is None or not image.size:
        raise HTTPException(422, "Invalid image")
    return data, ext


def _phone_capture(data: bytes) -> np.ndarray:
    """Upright BGRA image of a phone photo, sized like a stored capture (EXIF/GPS dropped)."""
    image = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)  # applies EXIF orientation
    if image is None or not image.size:
        raise HTTPException(422, "Invalid image")
    scale = PHONE_PHOTO_MAX_SIDE / max(image.shape[:2])
    if scale < 1:
        image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    return cv2.cvtColor(image, cv2.COLOR_BGR2BGRA)


def _write_photo(request: Request, data: bytes, ext: str) -> tuple[str, Path]:
    """Store a finalized label photo under label-photos/."""
    prefix = "cas/" if current_warehouse() == "cas" else ""
    ref = f"{prefix}label-photos/{uuid.uuid4().hex}.{ext}"
    root = Path(request.app.state.crop_dir).resolve()
    path = root / ref
    if not path.parent.resolve().is_relative_to(root):
        raise HTTPException(500, "Invalid storage directory")
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".label-", delete=False) as output:
        temp_path = Path(output.name)
        try:
            output.write(data)
            output.flush()
            os.link(temp_path, path)
        finally:
            temp_path.unlink(missing_ok=True)
    return ref, path


async def _enqueue_photo_sync(request: Request, refs: list[str]) -> None:
    sync = getattr(request.app.state, "photo_sync", None)
    if sync is None or not sync.enabled:
        return
    for ref in refs:
        try:
            await asyncio.to_thread(sync.enqueue, current_warehouse(), ref)
        except Exception:  # noqa: BLE001 — photo is already attached; do not report a failed upload
            logger.exception("failed to enqueue finalized phone photo")


@router.post("/{awb_id}/label-photo")
async def upload_label_photo(
    awb_id: int, request: Request, file: UploadFile, _: None = Depends(require_operator)
) -> dict[str, Any]:
    target = next((a for a in await request.app.state.awb.all() if a.id == awb_id), None)
    if target is None:
        raise HTTPException(404, "AWB not found")
    if target.label_photo_ref:
        raise HTTPException(409, "Label photo already exists")
    data, ext = await _read_photo_upload(file)
    path = None
    attached = False
    try:
        ref, path = _write_photo(request, data, ext)
        update = asyncio.create_task(request.app.state.store.attach_label_photo(awb_id, ref))
        try:
            attached = await asyncio.shield(update)
        except asyncio.CancelledError:
            attached = await update
            raise
        if not attached:
            exists = any(a.id == awb_id for a in await request.app.state.awb.all())
            raise HTTPException(409 if exists else 404, "Label photo already exists" if exists else "AWB not found")
    except BaseException:
        if path is not None and not attached:
            path.unlink(missing_ok=True)
        raise
    target.label_photo_ref = ref
    await _enqueue_photo_sync(request, [ref])
    await live_resources(request.app).bus.publish("awb.updated", {"id": awb_id})
    return await _dump_detail(request, target)


PhotoSource = Literal["camera", "gallery"]


@router.post("/oversized")
async def insert_oversized(
    request: Request,
    qr_code: Annotated[str, Form(min_length=1, max_length=128)],
    proof_token: Annotated[str, Form(min_length=1, max_length=4096)],
    top: UploadFile,
    side: UploadFile,
    top_source: Annotated[PhotoSource, Form()],
    side_source: Annotated[PhotoSource, Form()],
    _: None = Depends(require_operator),
) -> dict[str, Any]:
    """Oversized cargo: a koli captured with two phone photos instead of the X-ray machine.

    The photos are stored like an X-ray capture (top/side PNG on a parcel paired with the
    koli); the koli never enters the X-ray queue, and a WAITING koli of the same QR leaves it.
    """
    from ..dedup.store import OVERSIZED_BATCH_PREFIX, new_batch_id
    from ..pipeline import _save_capture, _save_original, phone_footer_scale

    try:
        body = AwbBody(qr_code=qr_code, proof_token=proof_token)
    except ValidationError as exc:
        raise HTTPException(422, exc.errors()[0]["msg"]) from None
    images = []
    for upload in (top, side):
        data, _ = await _read_photo_upload(upload, PHONE_PHOTO_MAX_BYTES, PHONE_PHOTO_MAX_PIXELS)
        images.append(await asyncio.to_thread(_phone_capture, data))
    store = request.app.state.store
    prefix = "cas/" if current_warehouse() == "cas" else ""
    batch_id = f"{prefix}{OVERSIZED_BATCH_PREFIX}{new_batch_id()}"
    refs = (f"{batch_id}/seq_1_top.png", f"{batch_id}/seq_1_side.png")
    root = Path(request.app.state.crop_dir).resolve()
    paths = [root / ref for ref in refs]
    if any(not path.parent.resolve().is_relative_to(root) for path in paths):
        raise HTTPException(500, "Invalid storage directory")
    written: list[Path] = []
    owned = []
    saved = None
    async with request.app.state.awb.qr_locks[current_warehouse()]:
        claims = _verify_proof(request, body)
        match = await _find_qr_match(body, request, claims["mawb"])
        if match is not None and match.parcel_id is not None:
            parcel = await store.get(match.parcel_id)
            if parcel is not None and parcel.oversized_cargo:
                return {**await _dump_detail(request, match), "existing": True}
        if match is not None and match.status != "WAITING":
            raise HTTPException(409, "Koli ini sudah diproses X-ray atau sedang rescan; tidak bisa ditandai oversized cargo.")
        try:
            # Same lifecycle as an X-ray capture: pending PNG, database record, then the final PNG.
            for path, image in zip(paths, images, strict=True):
                owned.append(await asyncio.to_thread(_save_original, path, image))
                written.append(path)
            task = asyncio.create_task(store.save_oversized_capture(
                match.id if match else None, awb_number=claims["mawb"], hawb_number=body.hawb_number,
                part=body.part, total=body.total, batch_id=batch_id, crop_refs=refs,
                sources=(top_source, side_source), by=claims["sub"],
            ))
            try:
                saved = await asyncio.shield(task)
            except asyncio.CancelledError:
                saved = await task
                raise
            if saved is None:
                raise HTTPException(409, "Status koli sudah berubah. Pindai ulang label.")
        except BaseException:
            if saved is None:
                for path in written:
                    path.unlink(missing_ok=True)
            raise
    awb, parcel = saved
    finalized = []
    for path, image, view, ref, token in zip(paths, images, ("top", "side"), refs, owned, strict=True):
        try:
            await asyncio.to_thread(_save_capture, path, image, view, awb, owned=token,
                                    footer_scale=phone_footer_scale(image), compress_oversized=True)
            finalized.append(ref)
        except Exception:  # noqa: BLE001 — the pending original stays; photo sync recovery finalizes it
            logger.exception("failed finalizing oversized cargo photo %s", view)
    sync = getattr(request.app.state, "photo_sync", None)
    if sync is not None and sync.enabled:
        for ref in finalized:
            try:
                await asyncio.to_thread(sync.enqueue, current_warehouse(), ref, True)
            except Exception:  # noqa: BLE001 — capture is already committed
                logger.exception("failed to enqueue oversized cargo photo")
    bus = live_resources(request.app).bus
    if match is None:
        await bus.publish("awb.inserted", {"awb": _dump(awb)})
    else:
        await bus.publish("awb.waiting_changed", {"id": awb.id})
        await bus.publish("awb.updated", {"id": awb.id})
    logger.info("oversized cargo saved: %s (id=%d, parcel=%d, from_queue=%s)", awb.awb_number, awb.id, parcel.id, match is not None)
    return {**_dump_with_parcel(awb, parcel), "existing": match is not None}


@router.get("/{awb_id}/manifest")
async def get_manifest(awb_id: int, request: Request, _: None = Depends(require_operator)) -> dict[str, Any]:
    target = await request.app.state.store.get_awb(awb_id)
    if target is None:
        raise HTTPException(status_code=404, detail="AWB not found")
    return await fetch_manifest(identity(request)["access"], target.awb_number, target.hawb_number)


@router.get("")
async def list_all(
    status: str | None = None, include_clearance: bool = False, request: Request = None, _: None = Depends(require_operator)
) -> dict[str, Any]:  # type: ignore[assignment]
    service = request.app.state.awb
    items = await service.all(status)
    if include_clearance:
        return await _dump_table(request, items)
    return await _dump_list(request, items)


async def _dump_cas_table(request: Request, items) -> dict[str, Any]:
    table, numbers = await asyncio.gather(
        _dump_table(request, items), fetch_cas_bc11(item.awb_number for item in items),
    )
    for item in table["items"]:
        item["bc11"] = numbers.get((item["awb_number"] or "").strip().upper())
    return table


async def _dump_table(request: Request, items) -> dict[str, Any]:
    if not items:
        return {"items": []}
    hawbs = list({item.hawb_number for item in items if item.hawb_number is not None})
    result, clearance_rows = await asyncio.gather(
        _dump_list(request, items), request.app.state.store.clearance_types_by_hawb(hawbs),
    )
    by_hawb = {}
    pjt_by_awb = {}
    for row in clearance_rows:
        by_hawb.setdefault(row["hawb"], set()).add(row["clearance_type"])
        pjt_by_awb[(row["mawb"], row["hawb"])] = (row["pjt_code"] or "").strip() or None
    clearance_types = {hawb: sorted(types) for hawb, types in by_hawb.items()}
    for item in result["items"]:
        item["clearance_types"] = clearance_types.get(item["hawb_number"], [])
        item["pjt_code"] = pjt_by_awb.get((item["awb_number"], item["hawb_number"]))
    return result


@router.delete("/waiting/{awb_id}")
async def delete_waiting_awb(awb_id: int, request: Request, _: None = Depends(require_operator)) -> dict[str, Any]:
    """Hapus permanen AWB berstatus WAITING dari Daftar Scan; khusus akun multiple warehouse."""
    user = request.state.validated_user
    if not user.get("warehouses"):  # only multiple warehouse accounts carry this list
        raise HTTPException(403, "Hanya akun multiple warehouse yang dapat menghapus antrean.")
    store = request.app.state.store
    target = await store.get_awb(awb_id)
    if target is None:
        raise HTTPException(404, "AWB not found")
    # delete_awb re-checks the parcel inside its transaction, so a koli paired meanwhile is kept.
    if target.status != "WAITING" or not await store.delete_awb(awb_id):
        raise HTTPException(409, "AWB sudah tidak berstatus Waiting.")
    logger.info("waiting AWB %s (id=%d) deleted by %s", target.awb_number, awb_id, user["email"])
    await live_resources(request.app).bus.publish("awb.deleted", {"id": awb_id, "force": False})
    return {"id": awb_id, "deleted": True}


@router.delete("/{awb_id}")
async def delete_awb(
    awb_id: int,
    force: bool = False,
    request: Request = None,  # type: ignore[assignment]
    _: None = Depends(require_operator),
) -> dict[str, Any]:
    """Hapus permanen AWB. WAITING/CANCELLED langsung terhapus; PAIRED hanya
    dengan ?force=true — ikatan ke paket dilepas (paket jadi tanpa AWB) dan
    setiap paket yang dilepas tercatat di cv.review_audit."""
    service = request.app.state.awb
    try:
        deleted = await service.delete(awb_id, force=force)
    except AwbPairedError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="AWB not found")
    await live_resources(request.app).bus.publish("awb.deleted", {"id": awb_id, "force": force})
    return {"id": awb_id, "deleted": True, "force": force}


def _dump(a) -> dict[str, Any]:
    created_at = a.created_at
    if hasattr(created_at, "isoformat"):
        created_at = created_at.isoformat()
    timecreated = a.timecreated
    if hasattr(timecreated, "isoformat"):
        timecreated = timecreated.isoformat()
    return {
        "id": a.id,
        "awb_number": a.awb_number,
        "hawb_number": a.hawb_number,
        "part": a.part,
        "total": a.total,
        "label_photo_ref": a.label_photo_ref,
        "timecreated": timecreated,
        "batch_id": a.batch_id,
        "status": a.status,
        "status_ceisa": a.status_ceisa,
        "ceisa_response": a.ceisa_response,
        **({"rescan": {
            "reason": a.rescan_reason,
            "priority": a.rescan_priority,
            "notes": a.rescan_notes,
            "requestedBy": a.rescan_requested_by,
            "requestedAt": _rescan_time(a),
        }} if getattr(a, "rescan_requested_at", None) else {}),
        "parcel_id": a.parcel_id,
        "machine_id": getattr(a, "machine_id", None),
        "created_at": created_at,
    }
