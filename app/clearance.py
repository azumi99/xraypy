"""Warehouse-scoped Clearance Type import and listing."""

import asyncio
import re
from datetime import UTC, datetime
from io import BytesIO
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response
from openpyxl import Workbook
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import Table, TableStyleInfo
from pydantic import BaseModel

from .clearance_audit import ExcelImportHistoryQuery, import_metadata
from .labels import parse_workbook
from .pjt import normalize_pjt_code
from .security import identity, upload_owner

router = APIRouter(prefix="/clearance-types", tags=["clearance-types"])
COLUMNS = ("mawb", "tglawb", "hawb", "nomor_aju", "clearance_type", "Kode PJT")
TEMPLATE_HEADERS = ("MAWB", "Tgl AWB", "HAWB", "Nomor AJU", "Clearance Type", "Kode PJT")
REQUIRED_COLUMNS = ("mawb", "hawb", "clearance_type")
MAX_CLEARANCE_RECORDS = 100_000


def _parse_rows(values):
    headers = [str(value or "").strip().lower().replace("_", " ") for value in next(values, ())]
    headers = [{"clearance type": "clearance_type", "nomor aju": "nomor_aju",
                "pjt code": "kode pjt", "tgl awb": "tglawb"}.get(header, header) for header in headers]
    if any(headers.count(column) != 1 for column in REQUIRED_COLUMNS):
        raise ValueError("Kolom wajib: mawb, hawb, clearance_type.")
    if any(headers.count(column.lower()) > 1 for column in COLUMNS):
        raise ValueError("Setiap kolom hanya boleh muncul sekali.")
    positions = {column: headers.index(column.lower()) for column in COLUMNS if column.lower() in headers}
    records = {}
    duplicates = []
    for number, cells in enumerate(values, start=2):
        fields = {}
        for column, index in positions.items():
            value = cells[index] if index < len(cells) else None
            if column == "tglawb" and isinstance(value, datetime):
                value = value.date().isoformat()
            fields[column] = str(value).strip() if value is not None else ""
        if not any(fields.values()):
            continue
        if not all(fields[column] for column in REQUIRED_COLUMNS):
            raise ValueError(f"Baris {number}: isi mawb, hawb, dan clearance_type.")
        mawb, hawb, kind = (fields[column] for column in REQUIRED_COLUMNS)
        key = (mawb, hawb)
        if key in records:
            duplicates.append(records[key])
        records[key] = (number, mawb, hawb, kind, *(fields.get(column) or None for column in
                              ("tglawb", "nomor_aju", "Kode PJT")))
        if len(records) > MAX_CLEARANCE_RECORDS:
            raise ValueError("Maksimal 100.000 pasangan MAWB dan HAWB per file.")
    if not records:
        raise ValueError("File belum berisi data.")
    return list(records.values()), duplicates


@router.get("")
async def list_clearance_types(request: Request):
    store = request.app.state.store
    if (identity(request) or {}).get("role") == "label_print":
        code = request.state.label_pjt_code
        return await store.list_clearance_types(code) if code else []
    owner = upload_owner(request)
    return await store.list_clearance_types(owner=owner) if owner is not None else await store.list_clearance_types()


def _write_scope(request: Request) -> str | None:
    if (identity(request) or {}).get("role") != "label_print":
        return None
    code = request.state.label_pjt_code
    if not code:
        raise HTTPException(403, "Kode PJT wajib untuk mengelola Clearance Type.")
    return code


class ClearanceKey(BaseModel):
    mawb: str
    hawb: str


@router.post("/delete")
async def delete_clearance_type(body: ClearanceKey, request: Request):
    if not await request.app.state.store.delete_clearance_type(
        body.mawb, body.hawb, pjt_code=_write_scope(request), owner=upload_owner(request),
    ):
        raise HTTPException(404, "Data Clearance Type tidak ditemukan.")
    return {"deleted": 1}


class ClearanceSelection(BaseModel):
    items: list[ClearanceKey]


@router.post("/delete-many")
async def delete_clearance_types(body: ClearanceSelection, request: Request):
    keys = {(item.mawb, item.hawb) for item in body.items}
    return {"deleted": await request.app.state.store.delete_clearance_types(
        sorted(keys), pjt_code=_write_scope(request), owner=upload_owner(request),
    )}


@router.get("/template")
def clearance_template(request: Request):
    with BytesIO() as output:
        workbook = Workbook()
        entry = workbook.active
        entry.title = "Clearance Type"
        example = workbook.create_sheet("Contoh")
        for sheet in (entry, example):
            sheet.append(TEMPLATE_HEADERS)
            sheet.freeze_panes = "A2"
            sheet.sheet_view.showGridLines = False
            sheet.row_dimensions[1].height = 28
            for index, width in enumerate((21, 16, 23, 38, 22, 16), start=1):
                column = sheet.column_dimensions[get_column_letter(index)]
                column.width = width
                column.number_format = "@" if index != 2 else "yyyy-mm-dd"
                heading = sheet.cell(1, index)
                heading.font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
                heading.fill = PatternFill("solid", fgColor="17354B")
                heading.alignment = Alignment(horizontal="left", vertical="center", indent=1)

        example.append(("999-00000000", datetime(2026, 11, 30), "HAWB-CONTOH-001",
                        "000000000000000000000000000001", "A", request.state.label_pjt_code or "PJT-CONTOH"))
        example.merge_cells("A4:F4")
        example["A4"] = "Isi data aktual di sheet Clearance Type. Sheet ini hanya berisi contoh pengisian."
        example["A4"].font = Font(name="Calibri", size=11, color="486276", italic=True)
        line = Side(style="thin", color="CCDCE7")
        for sheet, name, last_row in (
            (entry, "ClearanceType", MAX_CLEARANCE_RECORDS + 1),
            (example, "ContohClearanceType", 2),
        ):
            sheet.sheet_format.defaultRowHeight = 24
            table = Table(displayName=name, ref=f"A1:F{last_row}")
            table.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True)
            sheet.add_table(table)
            sheet.conditional_formatting.add(
                f"A2:F{last_row}",
                FormulaRule(formula=["TRUE"], border=Border(left=line, right=line, bottom=line)),
            )
        for cell in example[2]:
            cell.alignment = Alignment(horizontal="left", vertical="center", indent=1)
            cell.number_format = "yyyy-mm-dd" if cell.column == 2 else "@"
        workbook.save(output)
        workbook.close()
        return Response(
            output.getvalue(),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": 'attachment; filename="CLEARANCE TYPE.xlsx"', "Cache-Control": "no-store"},
        )


@router.get("/import-history")
async def clearance_import_history(request: Request, query: Annotated[ExcelImportHistoryQuery, Query()]):
    return await request.app.state.store.excel_import_history(
        request.state.validated_user["email"], query.offset, filters=query,
    )


@router.get("/import-history/{import_id}")
async def clearance_import_details(
    request: Request, import_id: str, page: int = Query(1, ge=1, le=1_000_000),
):
    return await request.app.state.store.excel_import_history(
        request.state.validated_user["email"], (page - 1) * 20, import_id,
    )


@router.post("/import")
async def import_clearance_types(request: Request, file: UploadFile):
    uploaded_at = datetime.now(UTC)
    try:
        data = await file.read()
    finally:
        await file.close()
    user = request.state.validated_user
    role = request.state.auth_role
    account_code = request.state.label_pjt_code
    metadata = import_metadata(request, file.filename, data, uploaded_at)
    owner = upload_owner(request)
    import_id = metadata[0]
    store = request.app.state.store
    rows, duplicates = [], []
    try:
        rows, duplicates = await asyncio.to_thread(parse_workbook, data, _parse_rows)
        if owner is not None:
            for number, _, _, kind, _, _, pjt in [*rows, *duplicates]:
                if re.sub(r"[\s_-]+", "", kind).upper() in {"CN1", "ONDUTY", "ONDUTTY", "CNDUTY", "CNDUTTY"}:
                    raise ValueError(f"Baris {number}: clearance type {kind} tidak diizinkan untuk Print Label Umum.")
                if not pjt:
                    raise ValueError(f"Baris {number}: kode PJT wajib diisi.")
                try:
                    normalize_pjt_code(pjt)
                except ValueError as exc:
                    raise ValueError(f"Baris {number}: {exc}") from exc
            rows = [(*row[:-1], normalize_pjt_code(row[-1])) for row in rows]
            duplicates = [(*row[:-1], normalize_pjt_code(row[-1])) for row in duplicates]
        code = account_code if role == "operator" else _write_scope(request)
        if code:
            if any(row[-1] and normalize_pjt_code(row[-1]) != code for row in rows):
                raise ValueError("Kode PJT di file harus sama dengan kode PJT akun.")
            rows = [(*row[:-1], code) for row in rows]
    except (HTTPException, ValueError) as exc:
        message = str(exc.detail) if isinstance(exc, HTTPException) else str(exc)
        await store.import_clearance_types(rows, duplicates, metadata, error=message)
        status = exc.status_code if isinstance(exc, HTTPException) else 400
        raise HTTPException(status, message, headers={"X-Import-ID": import_id}) from exc
    try:
        totals = await store.import_clearance_types(rows, duplicates, metadata, pjt_code=code, owner=owner)
    except ValueError as exc:
        await store.import_clearance_types(rows, duplicates, metadata, error=str(exc))
        raise HTTPException(409, str(exc), headers={"X-Import-ID": import_id}) from exc
    return {"id": import_id, "saved": len(rows), **totals}
