"""Optional WebRTC publisher for frames already annotated by the local pipeline."""

import logging
import threading
from urllib.parse import urlsplit

import cv2

logger = logging.getLogger(__name__)
FPS = 10
WIDTH, HEIGHT = 1280, 720


class LivePublisher:
    def __init__(self, config, warehouse, pipeline):
        self.config = config
        self.warehouse = warehouse
        self.pipeline = pipeline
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
        try:
            import gi
            gi.require_version("Gst", "1.0")
            from gi.repository import Gst
            Gst.init(None)
        except (ImportError, ValueError, RuntimeError):
            logger.warning("Live Monitor needs PyGObject and GStreamer on the capture host")
            return

        endpoint = f"{self.config.publish_url.rstrip('/')}/api/live-monitor/publish/{self.warehouse}/{view}"
        while not self.stopped.is_set():
            # Start signaling only when the pipeline has an actual annotated frame.
            if latest() is None:
                self.stopped.wait(0.2)
                continue
            media = None
            try:
                media = Gst.parse_launch(
                    f"appsrc name=source is-live=true do-timestamp=true format=time block=false "
                    f"max-buffers=1 leaky-type=downstream caps=video/x-raw,format=BGR,"
                    f"width={WIDTH},height={HEIGHT},framerate={FPS}/1 "
                    "! videoconvert ! video/x-raw,format=I420 "
                    "! x264enc tune=zerolatency speed-preset=ultrafast key-int-max=10 bitrate=1200 "
                    "! video/x-h264,profile=constrained-baseline "
                    "! rtph264pay pt=96 config-interval=-1 aggregate-mode=zero-latency "
                    "! whip.sink_0 whipsink name=whip use-link-headers=true"
                )
                sink = media.get_by_name("whip")
                sink.set_property("whip-endpoint", endpoint)
                sink.set_property("auth-token", token)
                if media.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
                    raise RuntimeError("publish startup failed")
                source = media.get_by_name("source")
                bus = media.get_bus()
                while not self.stopped.is_set():
                    frame = latest()
                    if frame is None:
                        break
                    if bus.pop_filtered(Gst.MessageType.ERROR | Gst.MessageType.EOS) is not None:
                        raise RuntimeError("media signaling or encoder failed")
                    height, width = frame.shape[:2]
                    scale = min(WIDTH / width, HEIGHT / height)
                    w, h = max(1, round(width * scale)), max(1, round(height * scale))
                    resized = cv2.resize(frame, (w, h), interpolation=cv2.INTER_AREA)
                    x, y = (WIDTH - w) // 2, (HEIGHT - h) // 2
                    pixels = cv2.copyMakeBorder(resized, y, HEIGHT - h - y, x, WIDTH - w - x,
                                                cv2.BORDER_CONSTANT, value=(0, 0, 0))
                    buffer = Gst.Buffer.new_wrapped(pixels.tobytes())
                    buffer.duration = Gst.SECOND // FPS
                    if source.emit("push-buffer", buffer) != Gst.FlowReturn.OK:
                        raise RuntimeError("media pipeline closed")
                    self.stopped.wait(1 / FPS)
            except Exception:
                logger.warning("Live Monitor publisher %s/%s unavailable; retrying", self.warehouse, view)
            finally:
                if media is not None:
                    media.set_state(Gst.State.NULL)
            self.stopped.wait(2)
