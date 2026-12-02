"""Authenticated WHIP/WHEP signaling proxy. Media stays in MediaMTX."""

import hmac
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from fastapi import APIRouter, HTTPException, Request, Response

from .menu_access import allowed_menus
from .security import current_session_user, session_claims

router = APIRouter(prefix="/live-monitor")
MEDIA_MTX = "http://127.0.0.1:8889"
View = Literal["top", "side"]
Warehouse = Literal["cas", "bgd"]


def _session_signature(request, prefix, owner, resource):
    key = request.app.state.settings.jwt_secret.encode()
    return hmac.digest(key, f"{prefix}/{resource}\n{owner}".encode(), "sha256").hex()


async def _proxy(request, warehouse, view, protocol, owner, session=None):
    if request.app.state.settings.live_mirror.mode != "monitor":
        raise HTTPException(404, "Live Monitor unavailable")
    prefix = f"/{warehouse}/{view}/{protocol}"
    target = prefix
    if session is not None:
        try:
            raw, signature = session.split(".", 1)
            resource = UUID(raw)
        except ValueError:
            raise HTTPException(404, "Media session not found") from None
        if not hmac.compare_digest(signature.encode(), _session_signature(request, prefix, owner, resource).encode()):
            raise HTTPException(404, "Media session not found")
        target = f"{prefix}/{resource}"
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 65536:
            raise HTTPException(413, "Signaling message too large")
        body.extend(chunk)
    headers = {key: request.headers[key] for key in ("content-type", "if-match") if key in request.headers}
    try:
        async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
            upstream = await client.request(request.method, MEDIA_MTX + target, headers=headers, content=bytes(body))
    except httpx.HTTPError:
        raise HTTPException(503, "Media server unavailable") from None

    reply = {"Cache-Control": "no-store"}
    for key in ("content-type", "etag", "link", "accept-patch"):
        if key in upstream.headers:
            reply[key] = upstream.headers[key]
    if upstream.status_code == 201:
        location = urlsplit(upstream.headers.get("location", "")).path
        try:
            if not location.startswith(prefix + "/"):
                raise ValueError
            resource = UUID(location.removeprefix(prefix + "/"))
        except ValueError:
            raise HTTPException(502, "Invalid media session") from None
        public_path = f"publish/{warehouse}/{view}" if protocol == "whip" else f"watch/{view}"
        signature = _session_signature(request, prefix, owner, resource)
        reply["Location"] = f"/api/live-monitor/{public_path}/{resource}.{signature}"
    return Response(upstream.content, status_code=upstream.status_code, headers=reply)


@router.api_route("/publish/{warehouse}/{view}", methods=["POST", "OPTIONS"], include_in_schema=False)
@router.api_route("/publish/{warehouse}/{view}/{session}", methods=["PATCH", "DELETE"], include_in_schema=False)
async def publish(request: Request, warehouse: Warehouse, view: View, session: str | None = None):
    config = request.app.state.settings.live_mirror
    token = config.token_for(warehouse)
    supplied = request.headers.get("authorization", "")
    if len(token) < 32 or not hmac.compare_digest(supplied.encode(), f"Bearer {token}".encode()):
        raise HTTPException(401, "Invalid publisher credentials")
    return await _proxy(request, warehouse, view, "whip", "publisher", session)


@router.api_route("/watch/{view}", methods=["POST", "OPTIONS"], include_in_schema=False)
@router.api_route("/watch/{view}/{session}", methods=["DELETE"], include_in_schema=False)
async def watch(request: Request, view: View, session: str | None = None):
    user = await current_session_user(request, session_claims(request))
    if not user or "/live" not in allowed_menus(user):
        raise HTTPException(403, "Live Monitor access required")
    return await _proxy(request, user["access"], view, "whep", user["email"], session)
