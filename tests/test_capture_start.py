from unittest.mock import MagicMock

from app.capture import Cv2FrameSource
from app.config import CaptureConfig


def test_start_does_not_reopen_a_running_camera(monkeypatch):
    source = Cv2FrameSource(CaptureConfig())
    source._thread = MagicMock()
    source._thread.is_alive.return_value = True
    previous = object()
    source._cap = previous
    opener = MagicMock()
    monkeypatch.setattr("app.capture.cv2.VideoCapture", opener)
    source.start()
    opener.assert_not_called()
    assert source._cap is previous


def test_hdmi_sources_use_configured_resolution_for_both_views(monkeypatch):
    from app.config import Settings
    from app.sources import SourceManager

    settings = Settings(_env_file=None, capture=CaptureConfig(width=1920, height=1080, fps=25))
    source = MagicMock()
    factory = MagicMock(return_value=source)
    monkeypatch.setattr("app.sources.SyntheticFrameSource", MagicMock())
    monkeypatch.setattr("app.sources.Cv2FrameSource", factory)
    manager = SourceManager(settings)

    manager._ensure_camera("top", "0")
    manager._ensure_camera("side", "1")
    configs = [call.args[0] for call in factory.call_args_list]
    assert [(cfg.source_kind, cfg.source, cfg.width, cfg.height, cfg.fps) for cfg in configs] == [
        ("device", "0", 1920, 1080, 25), ("device", "1", 1920, 1080, 25),
    ]
    assert source.start.call_count == 2


def test_hdmi_reports_driver_resolution_and_keeps_original_frame(caplog):
    import numpy as np

    source = Cv2FrameSource(CaptureConfig(source_kind="device"))
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)

    def read():
        source._stop.set()
        return True, frame

    source._cap = MagicMock()
    source._cap.read.side_effect = read
    source._run()

    assert "actual=1280x720 requested=1920x1080" in caplog.text
    assert np.array_equal(source.read(), frame)


def test_scan_camera_preserves_recent_frames_in_order_at_configured_fps(monkeypatch):
    import numpy as np

    now = 0.11
    monkeypatch.setattr("app.capture.time.monotonic", lambda: now)
    source = Cv2FrameSource(CaptureConfig(source_kind="device", fps=20))
    for captured_at, value in ((0.0, 1), (0.03, 2), (0.05, 3), (0.10, 4)):
        source._buffer_scan_frame(captured_at, np.full((4, 4, 3), value, dtype=np.uint8))

    for expected_time, value in ((0.0, 1), (0.05, 3), (0.10, 4)):
        captured_at, frame = source.read_for_scan()
        assert captured_at == expected_time
        assert frame[0, 0, 0] == value
    assert source.read_for_scan() is None

    source._buffer_scan_frame(0.20, np.zeros((4, 4, 3), dtype=np.uint8))
    now = 0.50
    assert source.read_for_scan() is None
