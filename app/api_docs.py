"""API reference (Scalar) for administrators only."""

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from .security import current_session_user, session_claims

router = APIRouter(include_in_schema=False)
NO_STORE = {"Cache-Control": "no-store"}
NOTICE = """**Perhatian: percobaan di halaman ini memakai data asli.**

- Permintaan dikirim memakai sesi login admin Anda, jadi tidak perlu token.
- Semua API baca (GET) bisa dicoba. Datanya mengikuti gudang akun admin.
- API akun, WhatsApp, dan login (`/api/users`, `/api/auth`) yang mengubah data **benar-benar dijalankan**,
  termasuk menghapus pengguna, mengirim pesan WhatsApp, dan memutus WhatsApp.
- API lain yang mengubah data ditolak dengan 403.
"""
PAGE = """<!doctype html>
<html lang="id">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <link rel="icon" href="/favicon.svg" type="image/svg+xml" />
    <title>Dokumentasi API · Xray Cargo</title>
  </head>
  <body>
    <div id="app"></div>
    <script src="/scalar/api-reference-1.89.0.js"></script>
    <script src="/scalar/docs.js?v=2"></script>
  </body>
</html>
"""


async def _is_admin(request: Request) -> bool:
    user = await current_session_user(request, session_claims(request))
    return bool(user) and user["role"] == "admin"


@router.get("/docs")
async def api_reference(request: Request):
    if not await _is_admin(request):
        return RedirectResponse("/dashboard", headers=NO_STORE)
    return HTMLResponse(PAGE, headers=NO_STORE)


@router.get("/openapi.json")
async def openapi_schema(request: Request):
    if not await _is_admin(request):
        raise HTTPException(404)
    schema = request.app.openapi()
    return JSONResponse({**schema, "info": {**schema["info"], "description": NOTICE}}, headers=NO_STORE)
