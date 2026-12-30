import asyncio
import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock

import cv2
import numpy as np
import pytest

from app.events import EventBus
from app.ws import stream as ws_module


@pytest.mark.parametrize("notifications", [False, True])
async def test_awb_event_delivered_without_video_frames(monkeypatch, notifications):
    bus = EventBus()
    original_subscribe = bus.subscribe

    def subscribe():
        queue = original_subscribe()
        event = {"type": "awb.waiting_changed"} if notifications else {"type": "awb.inserted", "awb": {"id": 1}}
        queue.put_nowait(event)
        return queue

    monkeypatch.setattr(bus, "subscribe", subscribe)
    monkeypatch.setattr(ws_module, "require_operator_ws", AsyncMock(return_value={"access": "bgd", "role": "operator"}))
    monkeypatch.setattr(ws_module, "authorized", lambda _: True)
    pipeline = SimpleNamespace(latest_annotated=lambda: None, latest_annotated_side=lambda: None)
    monkeypatch.setattr(ws_module, "live_resources", lambda _: SimpleNamespace(bus=bus, pipeline=pipeline))
    sent = []

    async def send_json(event):
        sent.append(event)
        if event["type"] != "awb.waiting_live":
            raise RuntimeError("client disconnected")

    state = SimpleNamespace(awb_waiting_notifications=notifications)
    socket = SimpleNamespace(app=SimpleNamespace(state=state), accept=AsyncMock(), send_json=send_json)
    await asyncio.wait_for(ws_module.stream(socket), timeout=1)
    expected = (
        [{"type": "awb.waiting_live", "available": True}, {"type": "awb.waiting_changed"}]
        if notifications else [{"type": "awb.inserted", "awb": {"id": 1}}]
    )
    assert sent == expected


async def test_side_frame_is_streamed_without_top_frame(monkeypatch):
    bus = EventBus()
    monkeypatch.setattr(ws_module, "require_operator_ws", AsyncMock(return_value={"access": "bgd", "role": "operator"}))
    monkeypatch.setattr(ws_module, "authorized", lambda _: True)
    side = np.full((8, 12, 3), 123, dtype=np.uint8)
    pipeline = SimpleNamespace(latest_annotated=lambda: None, latest_annotated_side=lambda: side,
                               overlay_states=lambda: [])
    monkeypatch.setattr(ws_module, "live_resources", lambda _: SimpleNamespace(bus=bus, pipeline=pipeline))
    sent = []

    async def send_json(event):
        sent.append(event)
        raise RuntimeError("client disconnected")

    socket = SimpleNamespace(app=object(), accept=AsyncMock(), send_json=send_json)
    await asyncio.wait_for(ws_module.stream(socket), timeout=1)
    assert sent[0]["type"] == "frame" and sent[0]["data"] is None
    decoded = cv2.imdecode(np.frombuffer(base64.b64decode(sent[0]["side"]), dtype=np.uint8), cv2.IMREAD_COLOR)
    assert decoded.shape == side.shape


def test_screen_share_discards_an_expired_frame_and_accepts_a_new_one(monkeypatch):
    from app.capture import ScreenShareSource

    clock = 100.0
    monkeypatch.setattr("app.capture.time.monotonic", lambda: clock)
    screen = ScreenShareSource()
    ok, jpeg = cv2.imencode(".jpg", np.full((16, 16, 3), 123, np.uint8))
    assert ok
    screen.push(jpeg.tobytes())
    assert screen.read() is not None

    clock += screen.STALE_AFTER_S
    assert screen.read() is None
    screen.push(jpeg.tobytes())
    assert screen.read() is not None


def test_tracking_reads_each_browser_frame_once_in_order():
    from types import SimpleNamespace as NS

    from app.config import CaptureConfig
    from app.sources import SourceManager

    sources = SourceManager(NS(capture=CaptureConfig()))
    for shade in (50, 200):
        ok, jpeg = cv2.imencode(".jpg", np.full((16, 16, 3), shade, np.uint8))
        assert ok
        sources.push_screen("top", jpeg.tobytes())
    times = []
    for shade in (50, 200):
        camera_times = {}
        frames = sources.read_frames(camera_times=camera_times)
        assert set(frames) == set(camera_times) == {"top"}
        assert abs(int(frames["top"][0, 0, 0]) - shade) <= 3
        times.append(camera_times["top"])
    assert times == sorted(times)
    assert sources.read_frames(camera_times={}) is None
    assert sources.read_frames() is not None  # the preview still sees the latest frame


async def test_stream_clears_browser_preview_when_both_frames_disappear(monkeypatch):
    bus = EventBus()
    monkeypatch.setattr(ws_module, "require_operator_ws", AsyncMock(return_value={"access": "bgd", "role": "operator"}))
    monkeypatch.setattr(ws_module, "authorized", lambda _: True)
    monkeypatch.setattr(ws_module, "FRAME_INTERVAL_S", 0.01)
    frame = np.full((8, 12, 3), 123, dtype=np.uint8)
    pipeline = SimpleNamespace(latest_annotated=lambda: frame, latest_annotated_side=lambda: frame,
                               overlay_states=lambda: [])
    monkeypatch.setattr(ws_module, "live_resources", lambda _: SimpleNamespace(bus=bus, pipeline=pipeline))
    sent = []

    async def send_json(event):
        nonlocal frame
        sent.append(event)
        frame = None
        if len(sent) == 2:
            raise RuntimeError("client disconnected")

    socket = SimpleNamespace(app=object(), accept=AsyncMock(), send_json=send_json)
    await asyncio.wait_for(ws_module.stream(socket), timeout=1)
    assert sent[0]["data"] and sent[0]["side"]
    assert sent[1] == {"type": "frame", "data": None, "overlays": []}
