"""Global administrator endpoints for warehouse accounts."""

import re
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field, field_validator, model_validator

from .clearance_audit import ExcelImportHistoryQuery
from .menu_access import GRANTABLE_MENUS
from .pjt import normalize_pjt_code
from .security import identity

router = APIRouter(prefix="/users", tags=["users"])


class UserAccess(BaseModel):
    access: Literal["bgd", "cas", "all"]
    role: Literal["operator", "bc", "label_print", "general_label_print", "multiple_warehouse"]

    pjt_code: str | None = None
    menu_access: list[str] | None = Field(default=None, max_length=8)

    @model_validator(mode="after")
    def validate_pjt(self):
        if self.role == "multiple_warehouse":
            self.access = "all"
        elif self.access == "all":
            raise ValueError("Pilih CAS atau BGD untuk role ini.")
        if self.role == "label_print" and not self.pjt_code:
            raise ValueError("Kode PJT wajib untuk akun Print Label")
        if self.role in ("operator", "label_print", "multiple_warehouse") and self.pjt_code:
            self.pjt_code = normalize_pjt_code(self.pjt_code)
        else:
            self.pjt_code = None
        if self.menu_access is not None:
            role = "operator" if self.role == "multiple_warehouse" else self.role
            if role == "label_print" and self.pjt_code:
                role = "pjt_label_print"
            allowed = GRANTABLE_MENUS[role]
            if any(menu not in allowed for menu in self.menu_access):
                raise ValueError("Menu ini tidak bisa diberikan ke role akun")
            self.menu_access = [menu for menu in allowed if menu in self.menu_access]
        return self


class CreateUser(UserAccess):
    email: str = Field(max_length=254)
    password: str = Field(min_length=12, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value):
        value = value.strip().lower()
        if not re.fullmatch(r"[^\s/@]+@[^\s/@]+\.[^\s/@]+", value):
            raise ValueError("Email tidak valid")
        return value


class UpdateUser(UserAccess):
    active: bool
    password: str | None = Field(default=None, min_length=12, max_length=128)


def admin_store(request: Request):
    if (identity(request) or {}).get("role") != "admin":
        raise HTTPException(403, "forbidden")
    return request.app.state.auth_store


@router.get("")
async def list_users(request: Request):
    return await admin_store(request).list_users()


@router.get("/clearance-import-history")
async def clearance_import_history(request: Request, query: Annotated[ExcelImportHistoryQuery, Query()]):
    admin_store(request)
    return await request.app.state.store.excel_import_history(None, query.offset, filters=query)


@router.get("/clearance-import-history/{import_id}")
async def clearance_import_details(request: Request, import_id: str, page: int = Query(1, ge=1, le=1_000_000)):
    return await _import_details(request, import_id, page, "clearance")


@router.get("/label-import-history")
async def label_import_history(request: Request, query: Annotated[ExcelImportHistoryQuery, Query()]):
    admin_store(request)
    return await request.app.state.store.excel_import_history(None, query.offset, filters=query, import_type="label")


@router.get("/label-import-history/{import_id}")
async def label_import_details(request: Request, import_id: str, page: int = Query(1, ge=1, le=1_000_000)):
    return await _import_details(request, import_id, page, "label")


async def _import_details(request, import_id, page, import_type):
    admin_store(request)
    result = await request.app.state.store.excel_import_history(
        None, (page - 1) * 20, import_id.lower(), import_type=import_type,
    )
    if result["upload"] is None:
        raise HTTPException(404, "Riwayat upload tidak ditemukan.")
    return result


@router.post("", status_code=201)
async def create_user(body: CreateUser, request: Request):
    if not await admin_store(request).create_user(body.email, body.access, body.role, body.password, body.pjt_code, body.menu_access):
        raise HTTPException(409, "Email sudah terdaftar")
    return {"email": body.email, "access": body.access, "role": body.role, "active": True, **({"pjt_code": body.pjt_code} if body.pjt_code else {}), **({"menu_access": body.menu_access} if body.menu_access is not None else {})}


@router.put("/{email}")
async def update_user(email: str, body: UpdateUser, request: Request):
    store = admin_store(request)
    if not await store.update_user(
        email, body.access, body.role, body.active, body.password, body.pjt_code,
        body.menu_access, update_menus="menu_access" in body.model_fields_set,
    ):
        raise HTTPException(404, "Akun yang bisa dikelola tidak ditemukan")
    saved = await store.get(email)
    multiple = saved["role"] == "multiple_warehouse"
    return {
        "email": email, "access": saved["access"], "role": saved["role"] if multiple else body.role, "active": bool(saved["active"]),
        **({"pjt_code": saved["pjt_code"]} if saved["pjt_code"] else {}),
        **({"menu_access": saved["menu_access"]} if saved["menu_access"] is not None else {}),
        **({"warehouses": ["cas", "bgd"]} if multiple else {}),
    }
