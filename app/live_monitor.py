"""Authenticated live preview transport and WHIP/WHEP signaling."""

import asyncio
import hmac
import logging
import time
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from fastapi import APIRouter, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from pydantic import StringConstraints

from .menu_access import allowed_menus
from .security import current_session_user, same_origin, session_claims
from .xray_machines import LEGACY_MACHINE, warehouse_machines

router = APIRouter(prefix="/live-monitor")
logger = logging.getLogger(__name__)
MEDIA_MTX = "http://127.0.0.1:8889"
View = Literal["top", "side"]
Warehouse = Literal["cas", "bgd"]
MachineId = Annotated[str, StringConstraints(pattern=r"^[A-Z0-9][A-Z0-9_-]{0,31}$")]
THUMB_INTERVAL = 1.0
MAX_FRAME_BYTES = 512 * 1024
FRAME_EXPIRY = 8
PUBLISH_IDLE_TIMEOUT = 15
MESSAGE_TIMEOUT = 8


class Preview:
    def __init__(self):
        self.frame = b""
        self.received_at = 0.0
        self.received_wall = 0.0
        self.owner = None
        self.changed = asyncio.Event()

    def update(self, frame: bytes):
        self.frame = frame
        self.received_at = asyncio.get_running_loop().time()
        self.received_wall = time.time()
        self.changed.set()
        self.changed = asyncio.Event()

    def fresh(self) -> bool:
        return bool(self.frame) and asyncio.get_running_loop().time() - self.received_at < FRAME_EXPIRY


def _preview(connection, warehouse, machine_id, view):
    state = connection.app.state
    if not hasattr(state, "live_previews"):
        state.live_previews = {}
    key = (warehouse, machine_id, view)
    if key not in state.live_previews:
        state.live_previews[key] = Preview()
    return state.live_previews[key]


def machine_live_state(state, warehouse: str, machine_id: str) -> tuple[bool, float]:
    """Whether a machine streams right now (top or side view) and its last frame wall time (0 if never).

    Shared by the Live Monitor cards and the WhatsApp notifier so both always agree."""
    previews = getattr(state, "live_previews", {})
    views = [previews.get((warehouse, machine_id, view)) for view in ("top", "side")]
    live = any(preview is not None and preview.fresh() for preview in views)
    last = max((preview.received_wall for preview in views if preview is not None), default=0)
    return live, last


def live_machine_ids(state) -> set[tuple[str, str]]:
    """(warehouse, machine_id) of every machine streaming right now."""
    machines = {(warehouse, machine_id) for warehouse, machine_id, _ in list(getattr(state, "live_previews", {}))}
    return {key for key in machines if machine_live_state(state, *key)[0]}


async def watch_machine_status(app, interval: float = 2.0) -> None:
    """Publish ``machine.status`` on the warehouse bus whenever a machine goes live or offline."""
    from .live import live_resources

    previous: set[tuple[str, str]] = set()
    while True:
        await asyncio.sleep(interval)
        try:
            current = live_machine_ids(app.state)
            for warehouse, machine_id in sorted(current ^ previous):
                status = "live" if (warehouse, machine_id) in current else "offline"
                await live_resources(app, warehouse).bus.publish(
                    "machine.status", {"machine_id": machine_id, "status": status})
            previous = current
        except Exception:  # noqa: BLE001 — keep watching after a transient error
            logger.exception("machine status watcher failed")


def _publisher_authorized(connection, warehouse):
    token = connection.app.state.settings.live_mirror.token_for(warehouse)
    supplied = connection.headers.get("authorization", "")
    return len(token) >= 32 and hmac.compare_digest(supplied.encode(), f"Bearer {token}".encode())


async def _known_machine(connection, warehouse, machine_id) -> bool:
    store = getattr(connection.app.state, "store", None)
    if store is None:
        return machine_id == LEGACY_MACHINE
    machines = await warehouse_machines(store, warehouse)
    return any(machine["machine_id"] == machine_id for machine in machines)


@router.websocket("/frames/publish/{warehouse}/{view}")
async def publish_legacy_frames(ws: WebSocket, warehouse: Warehouse, view: View):
    # Hosts released before per-machine streams publish as the built-in machine.
    await publish_frames(ws, warehouse, LEGACY_MACHINE, view)


@router.websocket("/frames/publish/{warehouse}/{machine_id}/{view}")
async def publish_frames(ws: WebSocket, warehouse: Warehouse, machine_id: MachineId, view: View):
    if ws.app.state.settings.live_mirror.mode != "monitor" or not _publisher_authorized(ws, warehouse):
        await ws.close(code=1008)
        return
    if not await _known_machine(ws, warehouse, machine_id):
        logger.warning("Live Monitor publisher rejected: unknown machine %s/%s", warehouse, machine_id)
        await ws.close(code=4404)
        return
    preview = _preview(ws, warehouse, machine_id, view)
    if preview.owner is not None and preview.fresh():
        # Another host is streaming this machine; two hosts must not share one machine profile.
        logger.warning("Live Monitor publisher rejected: %s/%s/%s already streaming", warehouse, machine_id, view)
        await ws.close(code=4409)
        return
    owner = object()
    preview.owner = owner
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
            if preview.owner is not owner:
                reason = "replaced by a newer publisher"
                await ws.close(code=4409)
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
        if preview.owner is owner:
            preview.owner = None
        logger.info("Live Monitor publisher %s/%s/%s closed after %d frames: %s",
                    warehouse, machine_id, view, frames, reason)


async def _live_user(connection):
    config = connection.app.state.settings.live_mirror
    if config.mode != "monitor" or not same_origin(connection):
        return None
    user = await current_session_user(connection, session_claims(connection))
    return user if user and "/live" in allowed_menus(user) else None


@router.websocket("/frames/watch/{view}")
async def watch_legacy_frames(ws: WebSocket, view: View):
    await watch_frames(ws, LEGACY_MACHINE, view)


@router.websocket("/frames/watch/{machine_id}/{view}")
async def watch_frames(ws: WebSocket, machine_id: MachineId, view: View, mode: Literal["full", "thumb"] = "full"):
    user = await _live_user(ws)
    if not user:
        await ws.close(code=1008)
        return
    preview = _preview(ws, user["access"], machine_id, view)
    # Grid thumbnails refresh about once per second to keep many machines affordable.
    interval = THUMB_INTERVAL if mode == "thumb" else 0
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
            frame = preview.frame if preview.fresh() else b""
            if frame is previous:
                try:
                    await asyncio.wait_for(preview.changed.wait(), 1)
                    continue
                except TimeoutError:
                    if frame:
                        continue
            sent_at = loop.time()
            await asyncio.wait_for(ws.send_bytes(frame), MESSAGE_TIMEOUT)
            if await asyncio.wait_for(ws.receive_text(), MESSAGE_TIMEOUT) != "ok":
                await ws.close(code=1008)
                return
            previous = frame
            if interval:
                await asyncio.sleep(max(0, interval - (loop.time() - sent_at)))
    except WebSocketDisconnect:
        pass
    except TimeoutError:
        await ws.close(code=1001)


def can_read(user) -> bool:
    """Live Monitor data for its viewers, and for admins trying the API reference."""
    return bool(user) and (user["role"] == "admin" or "/live" in allowed_menus(user))


@router.get("/machines")
async def live_machines(request: Request):
    """Machines of the viewer's warehouse with their stream and queue state."""
    user = await current_session_user(request, session_claims(request))
    if not can_read(user):
        raise HTTPException(403, "Live Monitor access required")
    warehouse = user["access"]
    state = request.app.state
    machines = await warehouse_machines(state.store, warehouse)
    waiting = {}
    try:
        for awb in await state.store.list_awbs("WAITING"):
            waiting[awb.machine_id] = waiting.get(awb.machine_id, 0) + 1
    except Exception:  # noqa: BLE001 — stream status stays useful while the store is down
        logger.exception("Live Monitor queue counts unavailable")
        waiting = None
    items = []
    for machine in machines:
        live, last = machine_live_state(state, warehouse, machine["machine_id"])
        items.append({
            **machine,
            "status": "live" if live else "offline",
            "last_frame_at": last or None,
            "waiting": None if waiting is None else waiting.get(machine["machine_id"], 0),
        })
    if waiting is not None and waiting.get(None):
        # Entries queued before per-machine queues can still pair with any machine.
        for item in items:
            item["waiting_unassigned"] = waiting[None]
    return JSONResponse({"warehouse": warehouse, "items": items}, headers={"Cache-Control": "no-store"})


@router.get("/recent-captures")
async def recent_captures(request: Request, machine: MachineId):
    user = await current_session_user(request, session_claims(request))
    if not can_read(user):
        raise HTTPException(403, "Live Monitor access required")
    state = request.app.state
    if state.settings.live_mirror.mode != "monitor":
        raise HTTPException(404, "Live Monitor is disabled")
    since = datetime.now(UTC) - timedelta(minutes=2)
    rows = await state.store.recent_monitor_captures(machine, since)
    items = [
        {"hawb_number": row["hawb_number"], "part": row["part"], "total": row["total"],
         "parcel": {"id": row["parcel_id"], "crop_ref": row["crop_ref"], "crop_ref_side": row["crop_ref_side"]}}
        for row in rows
    ]
    return JSONResponse({"items": items}, headers={"Cache-Control": "no-store"})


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
