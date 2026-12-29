"""API reference (Scalar) for administrators only."""

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from .security import current_session_user, session_claims

router = APIRouter(include_in_schema=False)
NO_STORE = {"Cache-Control": "no-store"}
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
    <script src="/scalar/docs.js"></script>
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
    return JSONResponse(request.app.openapi(), headers=NO_STORE)
