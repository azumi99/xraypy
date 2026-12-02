"""Optional WebRTC publisher for frames already annotated by the local pipeline."""

import asyncio
import logging
import re
import sys
import threading
from fractions import Fraction
from urllib.parse import urljoin, urlsplit

import cv2
import httpx

logger = logging.getLogger(__name__)
FPS = 10
WIDTH, HEIGHT = 1280, 720


def _preview_pixels(frame):
    height, width = frame.shape[:2]
    scale = min(WIDTH / width, HEIGHT / height)
    w, h = max(1, round(width * scale)), max(1, round(height * scale))
    resized = cv2.resize(frame, (w, h), interpolation=cv2.INTER_AREA)
    x, y = (WIDTH - w) // 2, (HEIGHT - h) // 2
    return cv2.copyMakeBorder(resized, y, HEIGHT - h - y, x, WIDTH - w - x,
                              cv2.BORDER_CONSTANT, value=(0, 0, 0))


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
        endpoint = f"{self.config.publish_url.rstrip('/')}/api/live-monitor/publish/{self.warehouse}/{view}"
        if sys.platform == "win32":
            asyncio.run(self._run_aiortc(view, latest, token, endpoint))
            return
        try:
            import gi
            gi.require_version("Gst", "1.0")
            from gi.repository import Gst
            Gst.init(None)
        except (ImportError, ValueError, RuntimeError):
            logger.warning("Live Monitor needs PyGObject and GStreamer on the capture host")
            return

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
                    pixels = _preview_pixels(frame)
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


    async def _run_aiortc(self, view, latest, token, endpoint):
        try:
            from aiortc import (
                RTCConfiguration, RTCIceServer, RTCPeerConnection,
                RTCRtpSender, RTCSessionDescription, VideoStreamTrack,
            )
            from aiortc.mediastreams import MediaStreamError
            from av import VideoFrame
        except (ImportError, OSError):
            logger.warning("Live Monitor Windows requires aiortc in the backend Python environment")
            return

        class PreviewTrack(VideoStreamTrack):
            frame_index = 0

            async def recv(self):
                if self.frame_index:
                    await asyncio.sleep(1 / FPS)
                image = latest()
                if image is None:
                    raise MediaStreamError
                frame = VideoFrame.from_ndarray(_preview_pixels(image), format="bgr24")
                frame.pts = self.frame_index
                frame.time_base = Fraction(1, FPS)
                self.frame_index += 1
                return frame

        headers = {"Authorization": f"Bearer {token}"}
        async with httpx.AsyncClient(timeout=8) as client:
            while not self.stopped.is_set():
                if latest() is None:
                    await asyncio.sleep(0.2)
                    continue
                peer = None
                session = None
                try:
                    options = await client.options(endpoint, headers=headers)
                    options.raise_for_status()
                    servers = []
                    for link in re.split(r",(?=\s*<)", options.headers.get("link", "")):
                        url = re.match(r"\s*<((?:stuns?|turns?):[^>]+)>", link)
                        if url and re.search(r'rel="?ice-server"?', link):
                            username = re.search(r'username="([^"]*)"', link)
                            credential = re.search(r'credential="([^"]*)"', link)
                            servers.append(RTCIceServer(
                                urls=url[1], username=username[1] if username else None,
                                credential=credential[1] if credential else None,
                            ))
                    peer = RTCPeerConnection(RTCConfiguration(iceServers=servers))
                    track = peer.addTransceiver(PreviewTrack(), direction="sendonly")
                    codecs = RTCRtpSender.getCapabilities("video").codecs
                    track.setCodecPreferences([codec for codec in codecs if codec.mimeType == "video/H264"])
                    await asyncio.wait_for(peer.setLocalDescription(await peer.createOffer()), timeout=10)
                    if self.stopped.is_set():
                        return
                    response = await client.post(
                        endpoint, content=peer.localDescription.sdp,
                        headers={**headers, "Content-Type": "application/sdp"},
                    )
                    response.raise_for_status()
                    location = urljoin(endpoint, response.headers.get("location", ""))
                    if not location.startswith(endpoint + "/"):
                        raise RuntimeError("invalid WHIP resource")
                    session = location
                    await peer.setRemoteDescription(RTCSessionDescription(sdp=response.text, type="answer"))
                    deadline = asyncio.get_running_loop().time() + 12
                    reported_online = False
                    while not self.stopped.is_set() and latest() is not None:
                        if peer.connectionState in ("failed", "closed"):
                            raise RuntimeError("ICE connection failed")
                        if peer.connectionState == "connected":
                            if not reported_online:
                                logger.info("Live Monitor publisher %s/%s connected", self.warehouse, view)
                                reported_online = True
                        elif asyncio.get_running_loop().time() > deadline:
                            raise TimeoutError
                        await asyncio.sleep(0.25)
                except httpx.HTTPStatusError as exc:
                    logger.warning("Live Monitor publisher %s/%s WHIP HTTP %s; retrying",
                                   self.warehouse, view, exc.response.status_code)
                except Exception as exc:
                    logger.warning("Live Monitor publisher %s/%s failed (%s); retrying",
                                   self.warehouse, view, type(exc).__name__)
                finally:
                    if peer is not None:
                        await peer.close()
                    if session is not None:
                        try:
                            await client.delete(session, headers=headers, timeout=2)
                        except httpx.HTTPError:
                            pass
                if not self.stopped.is_set():
                    await asyncio.sleep(2)
