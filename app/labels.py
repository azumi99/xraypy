"""Label import and authenticated endpoints."""

import asyncio
from datetime import UTC, datetime
from functools import partial
from io import BytesIO
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response
from openpyxl import Workbook, load_workbook
import xlrd
from pydantic import BaseModel

from .clearance_audit import ExcelImportHistoryQuery, import_metadata
from .pjt import normalize_pjt_code
from .security import identity, require_operator, upload_owner
from .warehouse import current_warehouse

router = APIRouter(prefix="/labels", tags=["labels"], dependencies=[Depends(require_operator)])


class DeleteLabels(BaseModel):
    ids: list[int]


def _count(value, name):
    if value is None or str(value).strip() == "" or value == 0:
        return None
    number = float(value)
    if not number.is_integer() or number < 0 or number > 2147483647:
        raise ValueError(f"Invalid {name}")
    return int(number)


def _text(value):
    return str(value).strip() if value is not None and str(value).strip() else None


def _parse_rows(values, *, track_rows=False, require_pjt=False) -> list[tuple]:
    headers = [str(value or "").strip().lower() for value in next(values, ())]
    if "mawb" not in headers or "hawb" not in headers:
        raise ValueError("Workbook must contain mawb and hawb headers")
    rows = []
    for number, cells in enumerate(values, start=2):
        row = dict(zip(headers, cells, strict=False))
        mawb = str(row.get("mawb") or "").strip()
        hawb = str(row.get("hawb") or "").strip()
        if not mawb and not hawb:
            continue
        pjt = None
        if require_pjt:
            try:
                pjt = normalize_pjt_code(str(row.get("kode pjt") or row.get("pjt_code") or row.get("pjt code") or ""))
            except ValueError as exc:
                raise ValueError(f"Baris {number}: {exc}") from exc
        pcs_mawb = _count(row.get("pcs_mawb"), "pcs_mawb")
        pcs_hawb = _count(row.get("pcs_hawb"), "pcs_hawb")
        flight = _text(row.get("flightno")) or _text(row.get("flight_no"))
        if len(rows) + (pcs_hawb or 1) > 100_000:
            raise ValueError("Workbook expands to more than 100000 labels")
        for part in range(1, (pcs_hawb or 1) + 1):
            label = (mawb, pcs_mawb, hawb, pcs_hawb, part, _text(row.get("airlines_name")), flight, _text(row.get("route")))
            rows.append((number, *label, pjt) if require_pjt else (number, *label) if track_rows else label)
    return rows


def parse_workbook(data: bytes, parse_rows=_parse_rows) -> list[tuple]:
    try:
        if data.startswith(bytes.fromhex("d0cf11e0a1b11ae1")):
            workbook = xlrd.open_workbook(file_contents=data)
            try:
                sheet = workbook.sheet_by_index(0)
                return parse_rows(iter(sheet.row_values(i) for i in range(sheet.nrows)))
            finally:
                workbook.release_resources()
        workbook = load_workbook(BytesIO(data), read_only=True, data_only=True)
        try:
            sheet = workbook.worksheets[0]
            return parse_rows(sheet.iter_rows(values_only=True))
        finally:
            workbook.close()
    except Exception as exc:
        raise ValueError(f"Invalid Excel workbook: {exc}") from exc


@router.get("")
async def list_labels(request: Request):
    store = request.app.state.store
    if (identity(request) or {}).get("role") == "label_print":
        code = request.state.label_pjt_code
        return await store.list_labels(code) if code else []
    owner = upload_owner(request)
    return await store.list_labels(owner=owner) if owner is not None else await store.list_labels()


@router.get("/import-history")
async def label_import_history(request: Request, query: Annotated[ExcelImportHistoryQuery, Query()]):
    return await request.app.state.store.excel_import_history(
        request.state.validated_user["email"], query.offset, filters=query, import_type="label",
    )


@router.get("/import-history/{import_id}")
async def label_import_details(import_id: str, request: Request, page: int = Query(1, ge=1, le=1_000_000)):
    return await request.app.state.store.excel_import_history(
        request.state.validated_user["email"], (page - 1) * 20, import_id, import_type="label",
    )


@router.get("/pjt-codes")
async def list_pjt_codes(request: Request):
    return await request.app.state.auth_store.list_pjt_codes(current_warehouse())


@router.get("/template")
async def download_template(request: Request):
    owner = upload_owner(request)
    if owner is not None or (identity(request) or {}).get("role") == "label_print":
        workbook = Workbook()
        workbook.active.append(["Mawb", "Pcs_mawb", "Hawb", "Pcs_hawb", "Airlines_name", "FlightNo", "Route",
                                *(["Kode PJT"] if owner is not None else [])])
        if owner is None:
            workbook.active.append(["273-07001551", 8, "WFCGK61108", 8, "Garuda Indonesia", "SZX", "SZX-CGK"])
        output = BytesIO()
        workbook.save(output)
        workbook.close()
        return Response(
            output.getvalue(),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": 'attachment; filename="LABEL XRAY CARGO.xlsx"'},
        )
    return FileResponse(
        Path(__file__).with_name("templates") / "LABEL FEDEX.xlsx",
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename="LABEL XRAY CARGO.xlsx",
    )


@router.post("/import")
async def import_labels(request: Request, file: Annotated[UploadFile, File()],
                        pjt_code: Annotated[str | None, Form()] = None):
    uploaded_at = datetime.now(UTC)
    try:
        payload = await file.read()
    finally:
        await file.close()
    metadata = import_metadata(request, file.filename, payload, uploaded_at)
    store = request.app.state.store
    print_only = (identity(request) or {}).get("role") == "label_print"
    rows = []
    row_codes = None
    owner = upload_owner(request)
    code = None
    try:
        if print_only:
            code = request.state.label_pjt_code
            if not code:
                raise HTTPException(403, "Akun belum memiliki kode PJT.")
            if pjt_code and normalize_pjt_code(pjt_code) != code:
                raise HTTPException(403, "Import hanya untuk PJT akun ini.")
        elif owner is None:
            code = normalize_pjt_code(pjt_code) if pjt_code else None
        if code:
            metadata = (*metadata[:4], code, *metadata[5:])
        rows = await asyncio.to_thread(parse_workbook, payload, partial(_parse_rows, track_rows=True, require_pjt=owner is not None))
        if owner is not None:
            row_codes = {row[0]: row[-1] for row in rows}
            rows = [row[:-1] for row in rows]
        if code and not print_only and code not in await list_pjt_codes(request):
            raise HTTPException(422, "Kode PJT belum terdaftar di warehouse ini.")
    except (HTTPException, ValueError) as exc:
        message = str(exc.detail) if isinstance(exc, HTTPException) else str(exc)
        await store.import_labels(rows, code, metadata=metadata, error=message)
        status = exc.status_code if isinstance(exc, HTTPException) else 400
        raise HTTPException(status, message, headers={"X-Import-ID": metadata[0]}) from exc
    try:
        if row_codes is None:
            return await store.import_labels(rows, code, metadata=metadata)
        return await store.import_labels(rows, code, metadata=metadata, row_codes=row_codes)
    except ValueError as exc:
        await store.import_labels(rows, code, metadata=metadata, error=str(exc), row_codes=row_codes)
        raise HTTPException(409, str(exc), headers={"X-Import-ID": metadata[0]}) from exc


@router.post("/delete-many")
async def delete_labels(body: DeleteLabels, request: Request):
    store = request.app.state.store
    if (identity(request) or {}).get("role") == "label_print":
        code = request.state.label_pjt_code
        if not code:
            raise HTTPException(403, "Akun belum memiliki kode PJT.")
        return {"deleted": await store.delete_labels(body.ids, code)}
    owner = upload_owner(request)
    deleted = await store.delete_labels(body.ids, owner=owner) if owner is not None else await store.delete_labels(body.ids)
    return {"deleted": deleted}
