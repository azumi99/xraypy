"""Warehouse-scoped Clearance Type import and listing."""

import asyncio
from datetime import datetime
from io import BytesIO

from fastapi import APIRouter, HTTPException, Request, UploadFile
from fastapi.responses import Response
from openpyxl import Workbook
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import Table, TableStyleInfo
from pydantic import BaseModel

from .labels import parse_workbook
from .pjt import normalize_pjt_code
from .security import identity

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
        records[mawb, hawb] = (mawb, hawb, kind, *(fields.get(column) or None for column in
                              ("tglawb", "nomor_aju", "Kode PJT")))
        if len(records) > MAX_CLEARANCE_RECORDS:
            raise ValueError("Maksimal 100.000 pasangan MAWB dan HAWB per file.")
    if not records:
        raise ValueError("File belum berisi data.")
    return list(records.values())


@router.get("")
async def list_clearance_types(request: Request):
    store = request.app.state.store
    if (identity(request) or {}).get("role") == "label_print":
        code = request.state.label_pjt_code
        return await store.list_clearance_types(code) if code else []
    return await store.list_clearance_types()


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
    if not await request.app.state.store.delete_clearance_type(body.mawb, body.hawb, pjt_code=_write_scope(request)):
        raise HTTPException(404, "Data Clearance Type tidak ditemukan.")
    return {"deleted": 1}


class ClearanceSelection(BaseModel):
    items: list[ClearanceKey]


@router.post("/delete-many")
async def delete_clearance_types(body: ClearanceSelection, request: Request):
    keys = {(item.mawb, item.hawb) for item in body.items}
    return {"deleted": await request.app.state.store.delete_clearance_types(sorted(keys), pjt_code=_write_scope(request))}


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


@router.post("/import")
async def import_clearance_types(request: Request, file: UploadFile):
    try:
        rows = await asyncio.to_thread(parse_workbook, await file.read(), _parse_rows)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    finally:
        await file.close()
    role = (identity(request) or {}).get("role", "operator")
    code = request.state.label_pjt_code if role == "operator" else _write_scope(request)
    if code:
        try:
            if any(row[-1] and normalize_pjt_code(row[-1]) != code for row in rows):
                raise ValueError("Kode PJT di file harus sama dengan kode PJT akun.")
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        rows = [(*row[:-1], code) for row in rows]
    try:
        await request.app.state.store.import_clearance_types(rows, pjt_code=code)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"saved": len(rows)}
