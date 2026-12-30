import asyncio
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


def preview_socket(monkeypatch, top=None, side=None, answers=("ok",)):
    """Socket whose browser answers each frame in turn, then disconnects."""
    monkeypatch.setattr(ws_module, "require_operator_ws", AsyncMock(return_value={"access": "bgd", "role": "operator"}))
    monkeypatch.setattr(ws_module, "authorized", lambda _: True)
    monkeypatch.setattr(ws_module, "PREVIEW_INTERVAL_S", 0.01)
    frames = {"top": top, "side": side}
    pipeline = SimpleNamespace(latest_annotated=lambda: frames["top"], latest_annotated_side=lambda: frames["side"])
    monkeypatch.setattr(ws_module, "live_resources", lambda _: SimpleNamespace(bus=EventBus(), pipeline=pipeline))
    sent, waiting = [], iter(answers)

    async def receive_text():
        answer = next(waiting, None)
        if answer is None:
            raise RuntimeError("client disconnected")
        return answer

    async def send_bytes(data):
        sent.append(data)

    socket = SimpleNamespace(app=object(), accept=AsyncMock(), close=AsyncMock(), send_bytes=send_bytes,
                             receive_text=receive_text)
    return socket, frames, sent


@pytest.mark.parametrize(("shape", "expected"), [((8, 12, 3), (8, 12, 3)), ((1080, 1920, 3), (720, 1280, 3)),
                                                 ((1000, 500, 3), (720, 360, 3))])
async def test_preview_sends_one_view_scaled_down_without_changing_the_original(monkeypatch, shape, expected):
    side = np.full(shape, 123, dtype=np.uint8)
    socket, _, sent = preview_socket(monkeypatch, side=side, answers=())
    await asyncio.wait_for(ws_module.preview(socket, "side"), timeout=2)
    assert cv2.imdecode(np.frombuffer(sent[0], np.uint8), cv2.IMREAD_COLOR).shape == expected
    assert side.shape == shape


async def test_preview_waits_for_the_browser_and_skips_frames_it_missed(monkeypatch):
    shades = [np.full((8, 8, 3), shade, np.uint8) for shade in (0, 80, 160, 240)]
    socket, frames, sent = preview_socket(monkeypatch, top=shades[0])
    drawn = asyncio.Event()

    async def receive_text():
        if len(sent) == 2:
            raise RuntimeError("client disconnected")
        await drawn.wait()
        return "ok"

    socket.receive_text = receive_text
    task = asyncio.create_task(ws_module.preview(socket, "top"))
    for shade in shades[1:]:
        await asyncio.sleep(0.03)
        frames["top"] = shade
        assert len(sent) == 1  # nothing queues up while the browser is busy
    drawn.set()
    await asyncio.wait_for(task, timeout=1)
    assert abs(int(cv2.imdecode(np.frombuffer(sent[1], np.uint8), cv2.IMREAD_COLOR)[0, 0, 0]) - 240) <= 3


async def test_preview_clears_when_the_frame_disappears(monkeypatch):
    socket, frames, sent = preview_socket(monkeypatch, top=np.zeros((8, 8, 3), np.uint8), answers=("ok",))
    original = socket.send_bytes

    async def send_bytes(data):
        await original(data)
        frames["top"] = None

    socket.send_bytes = send_bytes
    await asyncio.wait_for(ws_module.preview(socket, "top"), timeout=1)
    assert sent[0].startswith(b"\xff\xd8") and sent[1] == b""


async def test_preview_closes_when_the_browser_stops_answering(monkeypatch):
    socket, _, sent = preview_socket(monkeypatch, top=np.zeros((8, 8, 3), np.uint8))
    monkeypatch.setattr(ws_module, "PREVIEW_TIMEOUT_S", 0.05)
    socket.receive_text = lambda: asyncio.sleep(10)
    await asyncio.wait_for(ws_module.preview(socket, "top"), timeout=1)
    assert len(sent) == 1
    socket.close.assert_awaited_once_with(code=1001)


async def test_preview_requires_live_access_and_a_local_pipeline(monkeypatch):
    socket, _, sent = preview_socket(monkeypatch, top=np.zeros((8, 8, 3), np.uint8))
    monkeypatch.setattr(ws_module, "require_operator_ws",
                        AsyncMock(return_value={"access": "bgd", "role": "operator", "menu_access": ["/awb"]}))
    await ws_module.preview(socket, "top")
    monkeypatch.setattr(ws_module, "require_operator_ws", AsyncMock(return_value={"access": "bgd", "role": "operator"}))
    monkeypatch.setattr(ws_module, "live_resources", lambda _: SimpleNamespace(bus=EventBus(), pipeline=None))
    await ws_module.preview(socket, "top")
    assert sent == [] and socket.close.await_count == 2
    socket.accept.assert_not_awaited()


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
