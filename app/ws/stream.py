"""WebSocket stream: annotated frames + realtime parcel events.

Message format (JSON):
  {"type": "frame", "data": "<base64 JPEG>"}
  {"type": "parcel.saved" | "parcel.duplicate" | "parcel.review" |
            "parcel.review_resolved" | "session.started" | "session.stopped" |
            "awb.inserted" | "awb.cancelled", ...payload}

Overlay parcel status contract: ``tracking | saved | duplicate | review``;
``index`` is null for duplicate/review (no idx consumed).
"""

from __future__ import annotations

import asyncio
import base64
import logging

import cv2
from fastapi import APIRouter, WebSocket

from ..live import live_resources
from ..menu_access import DATA_MENUS, allowed_menus
from ..security import authorized, current_session_user, require_operator_ws, session_claims
from ..warehouse import warehouse_context

logger = logging.getLogger(__name__)
router = APIRouter(tags=["stream"])

FRAME_INTERVAL_S = 1 / 30  # Host WebSocket preview only.


def _encode_preview(frame):
    if frame is None:
        return None
    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 70])
    return base64.b64encode(buf).decode("ascii") if ok else None


@router.websocket("/ws/push/{view}")
async def push_screen(ws: WebSocket, view: str) -> None:
    """Browser getDisplayMedia pushes JPEG frames here (binary messages)."""
    if ws.app.state.settings.live_mirror.mode == "monitor":
        await ws.close(code=1008)
        return
    user = await require_operator_ws(ws)
    if not user:
        return
    if view not in ("top", "side"):
        await ws.close(code=1008)
        return
    if user["role"] != "operator" or "/live" not in allowed_menus(user):
        await ws.close(code=1008)
        return
    token = warehouse_context.set(user["access"])
    await ws.accept()
    mgr = live_resources(ws.app).source_mgr
    try:
        next_account_check = asyncio.get_running_loop().time() + 5
        while True:
            data = await ws.receive_bytes()
            if not authorized(ws):
                await ws.close(code=1008)
                return
            now = asyncio.get_running_loop().time()
            if now >= next_account_check:
                if not await current_session_user(ws, session_claims(ws)):
                    await ws.close(code=1008)
                    return
                next_account_check = now + 5
            await asyncio.to_thread(mgr.push_screen, view, data)
    except Exception:  # noqa: BLE001 — client disconnect ends the loop
        pass
    finally:
        warehouse_context.reset(token)


@router.websocket("/ws/stream")
async def stream(ws: WebSocket) -> None:
    user = await require_operator_ws(ws)
    if not user:
        return
    menus = allowed_menus(user)
    if not DATA_MENUS.intersection(menus):
        await ws.close(code=1008)
        return
    token = warehouse_context.set(user["access"])
    await ws.accept()
    runtime = live_resources(ws.app)
    bus = runtime.bus
    pipeline = runtime.pipeline
    queue = bus.subscribe()
    try:
        if getattr(getattr(ws.app, "state", None), "awb_waiting_notifications", False):
            await ws.send_json({"type": "awb.waiting_live", "available": True})
        last_frame = 0.0
        previous_frame = previous_side = None
        top_jpeg = side_jpeg = None
        next_account_check = asyncio.get_running_loop().time() + 5
        while True:
            if not authorized(ws):
                await ws.close(code=1008)
                return
            now = asyncio.get_running_loop().time()
            if now >= next_account_check:
                if not await current_session_user(ws, session_claims(ws)):
                    await ws.close(code=1008)
                    return
                next_account_check = now + 5
            timeout = max(0.0, last_frame + FRAME_INTERVAL_S - asyncio.get_event_loop().time())
            try:
                event = await asyncio.wait_for(queue.get(), timeout=timeout)
            except TimeoutError:
                event = None
            now = asyncio.get_event_loop().time()
            if now - last_frame >= FRAME_INTERVAL_S:
                show_preview = pipeline is not None and "/live" in menus
                frame = pipeline.latest_annotated() if show_preview else None
                side = pipeline.latest_annotated_side() if show_preview else None
                if frame is not previous_frame or side is not previous_side:
                    msg: dict = {
                        "type": "frame",
                        "overlays": pipeline.overlay_states() if frame is not None else [],
                    }
                    if frame is not previous_frame:
                        top_jpeg = await asyncio.to_thread(_encode_preview, frame)
                    if side is not previous_side:
                        side_jpeg = await asyncio.to_thread(_encode_preview, side)
                    msg["data"] = top_jpeg
                    if side_jpeg is not None:
                        msg["side"] = side_jpeg
                    await ws.send_json(msg)
                    previous_frame, previous_side = frame, side
                last_frame = now
            if event is not None and ("/live" in menus or event["type"].startswith(("awb.", "parcel.", "session.", "machine."))):
                await ws.send_json(event)
    except Exception as exc:  # noqa: BLE001 — client disconnects land here
        logger.debug("stream closed: %s", exc)
    finally:
        bus.unsubscribe(queue)
        warehouse_context.reset(token)
