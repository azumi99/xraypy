"""Publish frames already annotated by the local pipeline."""

import asyncio
import logging
import threading
from urllib.parse import urlsplit

import cv2

from .xray_machines import LEGACY_MACHINE

logger = logging.getLogger(__name__)
FPS = 10
WIDTH, HEIGHT = 1280, 720
MAX_JPEG_BYTES = 512 * 1024


def _preview_pixels(frame):
    height, width = frame.shape[:2]
    scale = min(WIDTH / width, HEIGHT / height)
    w, h = max(1, round(width * scale)), max(1, round(height * scale))
    resized = cv2.resize(frame, (w, h), interpolation=cv2.INTER_AREA)
    x, y = (WIDTH - w) // 2, (HEIGHT - h) // 2
    return cv2.copyMakeBorder(resized, y, HEIGHT - h - y, x, WIDTH - w - x,
                              cv2.BORDER_CONSTANT, value=(0, 0, 0))


class LivePublisher:
    def __init__(self, config, warehouse, pipeline, machine_id=None):
        self.config = config
        self.warehouse = warehouse
        self.pipeline = pipeline
        # Each host streams as its own machine so the monitor can show machines side by side.
        self.machine_id = machine_id or LEGACY_MACHINE
        self.stopped = threading.Event()
        self.threads = []

    def start(self):
        token = self.config.token_for(self.warehouse)
        try:
            url = urlsplit(self.config.publish_url)
        except ValueError:
            logger.warning("Invalid Live Monitor publish URL")
            return
        if url.scheme != "https" or not url.hostname or url.username or url.query or url.fragment or len(token) < 32:
            logger.warning("Live Monitor publisher requires an HTTPS base URL and a token for %s", self.warehouse)
            return
        for view, latest in (("top", self.pipeline.latest_annotated), ("side", self.pipeline.latest_annotated_side)):
            thread = threading.Thread(target=self._run, args=(view, latest, token), daemon=True)
            thread.start()
            self.threads.append(thread)

    def close(self):
        self.stopped.set()
        for thread in self.threads:
            thread.join(timeout=2)

    def _run(self, view, latest, token):
        asyncio.run(self._run_websocket(view, latest, token))

    async def _run_websocket(self, view, latest, token):
        try:
            from websockets.asyncio.client import connect
            from websockets.exceptions import WebSocketException
        except ImportError:
            logger.warning("Live Monitor requires websockets from requirements.txt")
            return

        endpoint = self.config.publish_url.rstrip("/").replace("https://", "wss://", 1)
        endpoint += f"/api/live-monitor/frames/publish/{self.warehouse}/{self.machine_id}/{view}"
        loop = asyncio.get_running_loop()
        while not self.stopped.is_set():
            if latest() is None:
                await asyncio.sleep(0.2)
                continue
            try:
                async with connect(
                    endpoint, additional_headers={"Authorization": f"Bearer {token}"},
                    open_timeout=5, close_timeout=1, compression=None,
                ) as socket:
                    previous = None
                    reported_online = False
                    while not self.stopped.is_set():
                        started = loop.time()
                        frame = latest()
                        if frame is None:
                            break
                        if frame is not previous:
                            previous = frame
                            ok, jpeg = cv2.imencode(".jpg", _preview_pixels(frame), [cv2.IMWRITE_JPEG_QUALITY, 70])
                            if ok and jpeg.nbytes <= MAX_JPEG_BYTES:
                                await asyncio.wait_for(socket.send(jpeg.tobytes()), 2)
                                if await asyncio.wait_for(socket.recv(), 2) != "ok":
                                    raise RuntimeError("Invalid preview acknowledgement")
                                if not reported_online:
                                    logger.info("Live Monitor WebSocket %s/%s/%s connected", self.warehouse, self.machine_id, view)
                                    reported_online = True
                        await asyncio.sleep(max(0, 1 / FPS - (loop.time() - started)))
            except (OSError, TimeoutError, WebSocketException, RuntimeError):
                if not self.stopped.is_set():
                    logger.warning("Live Monitor WebSocket %s/%s/%s disconnected; retrying", self.warehouse, self.machine_id, view)
                    await asyncio.sleep(2)
