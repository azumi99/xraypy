"""Authenticated live preview transport and WHIP/WHEP signaling."""

import asyncio
import hmac
import logging
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from fastapi import APIRouter, HTTPException, Request, Response, WebSocket, WebSocketDisconnect

from .menu_access import allowed_menus
from .security import current_session_user, same_origin, session_claims

router = APIRouter(prefix="/live-monitor")
logger = logging.getLogger(__name__)
MEDIA_MTX = "http://127.0.0.1:8889"
View = Literal["top", "side"]
Warehouse = Literal["cas", "bgd"]
MAX_FRAME_BYTES = 512 * 1024
FRAME_EXPIRY = 8
PUBLISH_IDLE_TIMEOUT = 15
MESSAGE_TIMEOUT = 8


class Preview:
    def __init__(self):
        self.frame = b""
        self.received_at = 0.0
        self.changed = asyncio.Event()

    def update(self, frame: bytes):
        self.frame = frame
        self.received_at = asyncio.get_running_loop().time()
        self.changed.set()
        self.changed = asyncio.Event()


def _preview(ws, warehouse, view):
    state = ws.app.state
    if not hasattr(state, "live_previews"):
        state.live_previews = {}
    key = (warehouse, view)
    if key not in state.live_previews:
        state.live_previews[key] = Preview()
    return state.live_previews[key]


def _publisher_authorized(connection, warehouse):
    token = connection.app.state.settings.live_mirror.token_for(warehouse)
    supplied = connection.headers.get("authorization", "")
    return len(token) >= 32 and hmac.compare_digest(supplied.encode(), f"Bearer {token}".encode())


@router.websocket("/frames/publish/{warehouse}/{view}")
async def publish_frames(ws: WebSocket, warehouse: Warehouse, view: View):
    if ws.app.state.settings.live_mirror.mode != "monitor" or not _publisher_authorized(ws, warehouse):
        await ws.close(code=1008)
        return
    preview = _preview(ws, warehouse, view)
    await ws.accept()
    frames = 0
    reason = "connection ended"
    try:
        while True:
            try:
                message = await asyncio.wait_for(ws.receive(), PUBLISH_IDLE_TIMEOUT)
            except TimeoutError:
                reason = "no frame received"
                await ws.close(code=1001)
                return
            if message["type"] == "websocket.disconnect":
                reason = f"peer disconnected ({message.get('code', 1005)})"
                return
            frame = message.get("bytes") or b""
            if len(frame) > MAX_FRAME_BYTES or not frame.startswith(b"\xff\xd8") or not frame.endswith(b"\xff\xd9"):
                reason = f"invalid JPEG ({len(frame)} bytes)"
                await ws.close(code=1003)
                return
            preview.update(frame)
            frames += 1
            try:
                await asyncio.wait_for(ws.send_text("ok"), MESSAGE_TIMEOUT)
            except TimeoutError:
                reason = "publisher acknowledgement timed out"
                await ws.close(code=1001)
                return
    except WebSocketDisconnect as exc:
        reason = f"peer disconnected ({exc.code})"
    finally:
        logger.info("Live Monitor publisher %s/%s closed after %d frames: %s", warehouse, view, frames, reason)


@router.websocket("/frames/watch/{view}")
async def watch_frames(ws: WebSocket, view: View):
    config = ws.app.state.settings.live_mirror
    user = await current_session_user(ws, session_claims(ws)) if config.mode == "monitor" and same_origin(ws) else None
    if not user or "/live" not in allowed_menus(user):
        await ws.close(code=1008)
        return
    preview = _preview(ws, user["access"], view)
    loop = asyncio.get_running_loop()
    check_at = loop.time() + 5
    previous = None
    await ws.accept()
    try:
        while True:
            if loop.time() >= check_at:
                user = await current_session_user(ws, session_claims(ws))
                if not user or "/live" not in allowed_menus(user):
                    await ws.close(code=1008)
                    return
                check_at = loop.time() + 5
            frame = preview.frame if loop.time() - preview.received_at < FRAME_EXPIRY else b""
            if frame is previous:
                try:
                    await asyncio.wait_for(preview.changed.wait(), 1)
                    continue
                except TimeoutError:
                    if frame:
                        continue
            await asyncio.wait_for(ws.send_bytes(frame), MESSAGE_TIMEOUT)
            if await asyncio.wait_for(ws.receive_text(), MESSAGE_TIMEOUT) != "ok":
                await ws.close(code=1008)
                return
            previous = frame
    except WebSocketDisconnect:
        pass
    except TimeoutError:
        await ws.close(code=1001)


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
    if not _publisher_authorized(request, warehouse):
        raise HTTPException(401, "Invalid publisher credentials")
    return await _proxy(request, warehouse, view, "whip", "publisher", session)


@router.api_route("/watch/{view}", methods=["POST", "OPTIONS"], include_in_schema=False)
@router.api_route("/watch/{view}/{session}", methods=["DELETE"], include_in_schema=False)
async def watch(request: Request, view: View, session: str | None = None):
    user = await current_session_user(request, session_claims(request))
    if not user or "/live" not in allowed_menus(user):
        raise HTTPException(403, "Live Monitor access required")
    return await _proxy(request, user["access"], view, "whep", user["email"], session)
