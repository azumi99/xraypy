"""WebSockets of the scan page: browser camera input, realtime events and the annotated preview.

``/ws/stream`` carries JSON events only (parcel.*, session.*, awb.*, machine.*). ``/ws/preview/{view}``
carries JPEG frames, each sent after the browser confirmed it finished drawing the previous one.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Literal

import cv2
from fastapi import APIRouter, WebSocket

from ..live import live_resources
from ..menu_access import DATA_MENUS, allowed_menus
from ..security import authorized, current_session_user, require_operator_ws, session_claims
from ..warehouse import warehouse_context

logger = logging.getLogger(__name__)
router = APIRouter(tags=["stream"])

# The preview is independent of capture, which always works on the original frames.
PREVIEW_INTERVAL_S = 1 / 10
PREVIEW_WIDTH, PREVIEW_HEIGHT = 1280, 720
PREVIEW_REFRESH_S = 5.0  # repeat an unchanged frame so the browser knows the stream is alive
PREVIEW_TIMEOUT_S = 10.0
EVENT_WAIT_S = 1.0


def _encode_preview(frame):
    height, width = frame.shape[:2]
    scale = min(1.0, PREVIEW_WIDTH / width, PREVIEW_HEIGHT / height)
    if scale < 1:
        frame = cv2.resize(frame, (max(1, round(width * scale)), max(1, round(height * scale))),
                           interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 70])
    return buf.tobytes() if ok else b""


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


@router.websocket("/ws/preview/{view}")
async def preview(ws: WebSocket, view: Literal["top", "side"]) -> None:
    user = await require_operator_ws(ws)
    if not user:
        return
    token = warehouse_context.set(user["access"])
    try:
        pipeline = live_resources(ws.app).pipeline
        if pipeline is None or "/live" not in allowed_menus(user):
            await ws.close(code=1008)
            return
        latest = pipeline.latest_annotated if view == "top" else pipeline.latest_annotated_side
        await ws.accept()
        loop = asyncio.get_running_loop()
        check_at = loop.time() + 5
        previous, refresh_at = None, 0.0
        while True:
            started = loop.time()
            if not authorized(ws):
                await ws.close(code=1008)
                return
            if started >= check_at:
                if not await current_session_user(ws, session_claims(ws)):
                    await ws.close(code=1008)
                    return
                check_at = started + 5
            frame = latest()
            if frame is not previous or started >= refresh_at:
                # An empty message clears the canvas when no source is delivering frames.
                data = await asyncio.to_thread(_encode_preview, frame) if frame is not None else b""
                await asyncio.wait_for(ws.send_bytes(data), PREVIEW_TIMEOUT_S)
                if await asyncio.wait_for(ws.receive_text(), PREVIEW_TIMEOUT_S) != "ok":
                    await ws.close(code=1008)
                    return
                previous, refresh_at = frame, loop.time() + PREVIEW_REFRESH_S
            await asyncio.sleep(max(0.01, PREVIEW_INTERVAL_S - (loop.time() - started)))
    except TimeoutError:
        await ws.close(code=1001)
    except Exception as exc:  # noqa: BLE001 — client disconnects land here
        logger.debug("preview closed: %s", exc)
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
    bus = live_resources(ws.app).bus
    queue = bus.subscribe()
    try:
        if getattr(getattr(ws.app, "state", None), "awb_waiting_notifications", False):
            await ws.send_json({"type": "awb.waiting_live", "available": True})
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
            try:
                event = await asyncio.wait_for(queue.get(), timeout=EVENT_WAIT_S)
            except TimeoutError:
                continue
            if "/live" in menus or event["type"].startswith(("awb.", "parcel.", "session.", "machine.")):
                await ws.send_json(event)
    except Exception as exc:  # noqa: BLE001 — client disconnects land here
        logger.debug("stream closed: %s", exc)
    finally:
        bus.unsubscribe(queue)
        warehouse_context.reset(token)
