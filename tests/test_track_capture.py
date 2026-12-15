import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import cv2
import numpy as np
import pytest

import app.pipeline as pipeline_module
from app.config import Settings
from app.detector import ParcelTracker
from app.pipeline import Pipeline, _save_capture


def test_track_survives_missed_frame_and_captures_once(tmp_path):
    async def run():
        settings = Settings(crop_dir=tmp_path)
        settings.detector.min_track_hits = 2
        pipeline = Pipeline(settings, MagicMock(), MagicMock(), MagicMock())
        pipeline.session.batch_id = "test"
        frame = np.zeros((100, 400, 3), dtype=np.uint8)
        detections = iter([
            [SimpleNamespace(parcel_id=1, bbox=(0, 10, 80, 80), conf=0.9)],
            [],
            [SimpleNamespace(parcel_id=1, bbox=(40, 10, 120, 80), conf=0.9)],
            [],
            *[[SimpleNamespace(parcel_id=1, bbox=(35, 10, 115, 80), conf=0.9)]] * 3,
        ])
        pipeline._detector = SimpleNamespace(process=lambda _: next(detections))
        captures = []

        async def capture(det, top, side, batch_id):
            captures.append((det.parcel_id, batch_id))

        pipeline._handle_track_parcel = capture
        for _ in range(7):
            await pipeline._process_track_frame({"top": frame})
            await asyncio.sleep(0)
        assert captures == [(1, "test")]

    asyncio.run(run())


def test_held_top_box_does_not_trigger_capture(tmp_path):
    async def run():
        pipeline = Pipeline(Settings(crop_dir=tmp_path), MagicMock(), MagicMock(), MagicMock())
        detections = iter([
            [SimpleNamespace(parcel_id=1, bbox=(30, 10, 80, 40), conf=0.9, observed=True)],
            [SimpleNamespace(parcel_id=1, bbox=(30, 10, 80, 40), conf=0.9, observed=False)],
        ])
        pipeline._detector = SimpleNamespace(process=lambda _: next(detections))
        frame = np.zeros((100, 200, 3), dtype=np.uint8)
        await pipeline._process_track_frame({"top": frame})
        await pipeline._process_track_frame({"top": frame})
        assert 1 in pipeline.overlays
        assert pipeline._track_states[1]["hits"] == 1
        assert not pipeline._pending_top

    asyncio.run(run())


@pytest.mark.parametrize("direction,boxes,expected", [
    ("left_to_right", [(0, 10, 60, 70), (2, 10, 105, 70), (40, 10, 140, 70)],
     (40, 13, 140, 73)),
    ("right_to_left", [(339, 10, 399, 70), (294, 10, 397, 70), (259, 10, 359, 70)],
     (259, 13, 359, 73)),
])
async def test_top_capture_waits_for_entry_edge_clearance(tmp_path, direction, boxes, expected):
    settings = Settings(_env_file=None, crop_dir=tmp_path, xray_machine={"capture_direction": direction})
    pipeline = Pipeline(settings, MagicMock(), MagicMock(), MagicMock())
    pipeline.session.batch_id = "test"
    frame = np.zeros((100, 400, 3), dtype=np.uint8)
    detections = iter(boxes)
    pipeline._detector = SimpleNamespace(process=lambda _: [SimpleNamespace(parcel_id=1, bbox=next(detections), conf=0.9)])
    pipeline._capture_with_effect = AsyncMock()
    for _ in range(2):
        await pipeline._process_track_frame({"top": frame})
        assert not pipeline._pending_top
    await pipeline._process_track_frame({"top": frame})
    await asyncio.sleep(0)
    pipeline._capture_with_effect.assert_awaited_once()
    assert pipeline._capture_with_effect.await_args.args[0].bbox == expected


def test_blob_assist_detects_parcel_without_detecting_control_panel():
    backend = SimpleNamespace(process=lambda _: [], reset=lambda: None)
    tracker = ParcelTracker(Settings().detector, backend)
    frame = np.full((360, 640, 3), 220, dtype=np.uint8)
    frame[100:240, 40:160] = 70
    frame[310:] = 40
    detections = tracker.process(frame)
    assert len(detections) == 1
    x1, y1, x2, y2 = detections[0].bbox
    assert x1 <= 45 and y1 <= 105 and x2 >= 155 and y2 >= 235
    assert y2 < 310


def test_side_box_uses_its_own_detection(tmp_path):
    async def run():
        pipeline = Pipeline(Settings(crop_dir=tmp_path), MagicMock(), MagicMock(), MagicMock())
        pipeline._detector = SimpleNamespace(process=lambda _: [])
        parcel = SimpleNamespace(parcel_id=3, bbox=(40, 10, 100, 25), conf=0.9)
        pipeline._side_detector = SimpleNamespace(process=lambda _: [parcel])
        frame = np.zeros((100, 200, 3), dtype=np.uint8)
        await pipeline._process_track_frame({"top": frame, "side": frame})
        assert pipeline._annotated_side.shape == frame.shape
        assert pipeline._annotated_side[35, 40].any()

    asyncio.run(run())


def test_capture_effect_clears_after_failure(tmp_path):
    async def run():
        pipeline = Pipeline(Settings(crop_dir=tmp_path), MagicMock(), MagicMock(), MagicMock())
        state = {"capturing": True}

        async def fail(*args):
            raise ValueError("capture failed")

        pipeline._handle_track_parcel = fail
        try:
            await pipeline._capture_with_effect(None, None, None, "test", state)
        except ValueError:
            pass
        assert not state["capturing"]

    asyncio.run(run())


def test_independent_side_pairing_and_color_crops(tmp_path, monkeypatch):
    async def run():
        labels = []
        times = iter([datetime(2020, 1, 1, 0, 0, second, tzinfo=UTC) for second in (1, 2, 3, 4)])
        monkeypatch.setattr(pipeline_module, "datetime", SimpleNamespace(now=lambda: next(times)))
        put_text = pipeline_module.ImageDraw.ImageDraw.text

        def record_text(image, origin, text, **kwargs):
            labels.append(text)
            return put_text(image, origin, text, **kwargs)

        monkeypatch.setattr(pipeline_module.ImageDraw.ImageDraw, "text", record_text)
        dedup = MagicMock()
        dedup.store.get_by_track = AsyncMock(return_value=None)
        dedup.worker.embed = AsyncMock(return_value=None)
        gates = {1: asyncio.Event(), 2: asyncio.Event()}
        saved = {1: asyncio.Event(), 2: asyncio.Event()}
        processed = []

        async def add_side_capture(parcel_id, *_args, **_kwargs):
            saved[parcel_id].set()

        dedup.store.add_side_capture = AsyncMock(side_effect=add_side_capture)

        async def process_parcel(**kwargs):
            assert kwargs["device_name"] == "BGD-XRAY-01"
            await gates[kwargs["track_id"]].wait()
            i = kwargs["track_id"]
            processed.append(i)
            awb = SimpleNamespace(id=i, parcel_id=i, status="PAIRED", awb_number=f"M{i}", hawb_number=f"H{i}", part=i, total=2)
            return SimpleNamespace(record=SimpleNamespace(id=i, batch_id="batch", track_id=i, crop_ref=kwargs["crop_ref"], awb_id=i), awb=awb)

        dedup.process_parcel = process_parcel
        pipeline = Pipeline(Settings(crop_dir=tmp_path, track_roi={"top_start": 0, "top_end": 1, "side_start": 0, "side_end": 1}), dedup, MagicMock(), MagicMock())
        pipeline.session.batch_id = "batch"
        pipeline.session.machine_name = "BGD-XRAY-01"
        pipeline._apply_decision = AsyncMock()
        pipeline._bus.publish = AsyncMock()
        top = np.zeros((100, 400, 3), dtype=np.uint8)
        side = np.full((100, 400, 3), (12, 34, 56), dtype=np.uint8)

        def det(i, x):
            return SimpleNamespace(parcel_id=i, bbox=(x, 10, x + 80, 80), conf=0.9)

        top_frames = iter([[det(1, 0)]] + [[det(1, 40)]] * 3 + [[det(2, 0)]] + [[det(2, 40)]] * 3)
        side_frames = iter([[det(10, 0)]] + [[det(10, 40)]] * 3 + [[], [det(20, 0)]] + [[det(20, 40)]] * 3)
        pipeline._detector = SimpleNamespace(process=lambda _: next(top_frames))
        pipeline._side_detector = SimpleNamespace(process=lambda _: next(side_frames))
        # First side arrives before top, second side after both top triggers.
        for _ in range(4):
            await pipeline._process_track_frame({"side": side})
        first_side_time = pipeline._pending_side[0]["captured_at"]
        assert first_side_time.second == 1
        base = pipeline_module.time.monotonic() + 10
        pipeline._pending_side[0]["time"] = base
        for _ in range(4):
            await pipeline._process_track_frame({"top": top})
        first_top_time = pipeline._pending_top[0]["captured_at"]
        assert first_top_time.second == 2
        pipeline._pending_top[0]["time"] = base
        for _ in range(4):
            await pipeline._process_track_frame({"top": top})
        pipeline._pending_top[1]["time"] = base + 10
        await pipeline._process_track_frame({"side": side})
        side = np.full_like(side, (56, 34, 12))
        for _ in range(4):
            await pipeline._process_track_frame({"side": side})
        pipeline._pending_side[1]["time"] = base + 10
        pipeline._match_track_captures(base + 12)
        gates[2].set()
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(saved[2].wait(), timeout=0.05)
        gates[1].set()
        await asyncio.wait_for(asyncio.gather(saved[1].wait(), saved[2].wait()), timeout=3)
        assert processed == [1, 2]
        calls = dedup.store.add_side_capture.await_args_list
        assert {c.args[0]: c.args[2] for c in calls} == {
            1: "batch/seq_1_side.png", 2: "batch/seq_2_side.png"
        }
        image = cv2.imread(str(tmp_path / "batch/seq_1_side.png"), cv2.IMREAD_UNCHANGED)
        assert np.all(image[:91, :105] == (12, 34, 56, 255))
        side_embeddings = [call.args[0] for call in dedup.worker.embed.await_args_list]
        assert len(side_embeddings) == 2
        for color in ((12, 34, 56, 255), (56, 34, 12, 255)):
            assert any(np.all(image == color) for image in side_embeddings)
        assert len(calls) == 2
        rendered = "".join(labels)
        for i in (1, 2):
            for view_code in ("T", "S"):
                assert f"H{i}_{view_code}_{i}" in rendered

    asyncio.run(run())


def test_strip_trigger_passes_frame_timestamp(tmp_path, monkeypatch):
    async def run():
        when = datetime(2020, 2, 3, 4, 5, 6, tzinfo=UTC)
        monkeypatch.setattr(pipeline_module, "datetime", SimpleNamespace(now=lambda: when))
        pipeline = Pipeline(Settings(crop_dir=tmp_path), MagicMock(), MagicMock(), MagicMock())
        parcel = SimpleNamespace(seq=1)
        pipeline._tracker.update = MagicMock(return_value=[parcel])
        pipeline._sync_overlays = MagicMock()
        pipeline._annotate = MagicMock()
        pipeline._handle_new_parcel = AsyncMock()
        frame = np.zeros((100, 200, 3), dtype=np.uint8)
        await pipeline._process_strip_frame({"top": frame, "side": frame})
        await asyncio.sleep(0)
        assert pipeline._handle_new_parcel.await_args.args[3] == when

    asyncio.run(run())


def test_capture_long_fields_and_tiny_image(tmp_path, monkeypatch):
    image = np.array([[[4, 5, 6, 7]]], dtype=np.uint8)
    awb = SimpleNamespace(awb_number="M" * 130, hawb_number="h" * 140, part=123)
    captured = datetime(2020, 2, 3, 4, 5, 6, tzinfo=UTC)
    calls = []
    put_text = pipeline_module.ImageDraw.ImageDraw.text

    def record(image, origin, text, **kwargs):
        calls.append((text, origin))
        return put_text(image, origin, text, **kwargs)

    monkeypatch.setattr(pipeline_module.ImageDraw.ImageDraw, "text", record)
    path = tmp_path / "tiny.png"
    _save_capture(path, image, "side", awb, captured_at=captured)
    saved = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
    assert sum(np.all(saved == image[0, 0], axis=2).flat) == 1
    rendered = "".join(text for text, _ in calls)
    assert rendered == "h" * 140 + "_S_123"


def test_timestamp_pairing_rejects_ambiguous_and_stale(tmp_path):
    async def run():
        settings = Settings(crop_dir=tmp_path)
        settings.capture.pairing_max_skew_s = 0.5
        settings.capture.pairing_side_delay_s = 2
        pipeline = Pipeline(settings, MagicMock(), MagicMock(), MagicMock())
        pipeline.session.batch_id = "batch"
        paired = []
        pipeline._store_paired_side = lambda slot: paired.append((slot["seq"], slot["side"]))

        def top(seq, t, batch="batch"):
            pipeline._queue_track_capture(pipeline._pending_top, {"batch_id": batch, "seq": seq, "time": t, "side": None})

        def side(name, raw_time, batch="batch"):
            pipeline._queue_track_capture(pipeline._pending_side, {"batch_id": batch, "time": raw_time - 2, "side": name})

        # Side-first and top-first; arrivals need not be timestamp ordered.
        side("b", 12.3)
        top(1, 10)
        side("a", 12)
        top(2, 10.3)
        pipeline._match_track_captures(13)
        assert paired == []  # both candidates are ambiguous, despite differing distances
        assert not pipeline._pending_top and not pipeline._pending_side

        # A missed side must not shift the next match to the oldest top.
        top(3, 20)
        top(4, 22)
        side("d", 24.1)
        pipeline._match_track_captures(25)
        assert paired == [(4, "d")]
        assert not pipeline._pending_top and not pipeline._pending_side

        # Independent close events remain ordered when windows do not overlap.
        side("f", 33)
        top(5, 30)
        top(6, 31)
        side("e", 32)
        pipeline._match_track_captures(34)
        assert paired[-2:] == [(5, "e"), (6, "f")]

        top(7, 40, "old")
        side("new", 42)
        pipeline._match_track_captures(43)
        assert len(paired) == 3
        assert not pipeline._pending_top and not pipeline._pending_side

    asyncio.run(run())


@pytest.mark.parametrize("view", ["top", "side"])
def test_saved_watermark_overlay_preserves_original_and_existing_file(tmp_path, monkeypatch, view):
    original = np.random.default_rng(7).integers(0, 256, (60, 320, 4), dtype=np.uint8)
    copy = original.copy()
    calls = []
    put_text = pipeline_module.ImageDraw.ImageDraw.text

    def record_text(image, origin, text, **kwargs):
        calls.append((text, origin))
        return put_text(image, origin, text, **kwargs)

    monkeypatch.setattr(pipeline_module.ImageDraw.ImageDraw, "text", record_text)
    path = tmp_path / "capture.png"
    _save_capture(path, original, view)
    saved = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
    assert np.array_equal(original, copy)
    assert np.array_equal(saved[:60, :320], copy)
    assert "".join(call[0] for call in calls) == ("-_T_-" if view == "top" else "-_S_-")
    before = path.read_bytes()
    with pytest.raises(FileExistsError):
        _save_capture(path, np.zeros_like(original), view)
    assert path.read_bytes() == before


@pytest.mark.parametrize("mode", ["track", "strip"])
def test_capture_modes_save_both_views_without_watermarking_dedup(tmp_path, monkeypatch, mode):
    async def run():
        dedup = MagicMock()
        dedup.store.get_by_track = AsyncMock(return_value=None)
        awb = SimpleNamespace(id=7, parcel_id=1, status="PAIRED", awb_number="123", hawb_number="h42", part=2, total=5)
        record = SimpleNamespace(id=1, batch_id="batch", track_id=1, crop_ref="batch/seq_1_top.png", awb_id=7)
        dedup.process_parcel = AsyncMock(return_value=SimpleNamespace(record=record, awb=awb))
        dedup.worker.embed = AsyncMock(return_value=None)
        dedup.store.add_side_capture = AsyncMock()
        pipeline = Pipeline(Settings(crop_dir=tmp_path), dedup, MagicMock(), MagicMock())
        pipeline.session.batch_id = "batch"
        pipeline._apply_decision = AsyncMock()
        labels = []
        put_text = pipeline_module.ImageDraw.ImageDraw.text

        def record_text(image, origin, text, **kwargs):
            labels.append(text)
            return put_text(image, origin, text, **kwargs)

        monkeypatch.setattr(pipeline_module.ImageDraw.ImageDraw, "text", record_text)
        frame = np.full((100, 400, 3), (12, 34, 56), dtype=np.uint8)
        if mode == "track":
            slot = {"batch_id": "batch", "seq": 1, "side": frame.copy(), "decision": None}
            await pipeline._handle_track_parcel(SimpleNamespace(parcel_id=1, bbox=(40, 10, 120, 80)), frame, slot, "batch")
            await asyncio.sleep(0.1)
        else:
            parcel = SimpleNamespace(seq=1, patch_bgr=frame.copy(), x1=0, x2=100)
            await pipeline._handle_new_parcel(parcel, frame.shape, frame)
        rendered = "".join(labels)
        assert "h42_T_2" in rendered
        assert "h42_S_2" in rendered
        for view, source in (("top", dedup.process_parcel.await_args.kwargs["crop_bgra"]),
                             ("side", dedup.worker.embed.await_args.args[0])):
            saved = cv2.imread(str(tmp_path / f"batch/seq_1_{view}.png"), cv2.IMREAD_UNCHANGED)
            assert np.array_equal(saved[:source.shape[0], :source.shape[1]], source)

    asyncio.run(run())


def test_stop_discards_unmatched_captures(tmp_path):
    async def run():
        bus = SimpleNamespace(publish=AsyncMock())
        pipeline = Pipeline(Settings(crop_dir=tmp_path), MagicMock(), bus, MagicMock())
        pipeline.session.batch_id = "old"
        pipeline.session.running = True
        pipeline._pending_top.append({"batch_id": "old"})
        pipeline._pending_side.append(np.zeros((10, 10, 3), dtype=np.uint8))
        pipeline._side_track_states[1] = {"captured": True}
        await pipeline.stop_session()
        assert not pipeline._pending_top
        assert not pipeline._pending_side
        assert not pipeline._side_track_states

    asyncio.run(run())


def test_capture_awb_requires_exact_identity_and_handles_lookup_failure(tmp_path):
    async def run():
        dedup = MagicMock()
        pipeline = Pipeline(Settings(crop_dir=tmp_path), dedup, MagicMock(), MagicMock())
        record = SimpleNamespace(id=3, awb_id=9)
        other = SimpleNamespace(id=9, parcel_id=4, status="PAIRED")
        match = SimpleNamespace(id=9, parcel_id=3, status="PAIRED")
        decision = SimpleNamespace(record=record, awb=other)
        assert await pipeline._capture_awb(decision) is None
        decision.awb = None
        dedup.store.list_awbs = AsyncMock(return_value=[other, match])
        assert await pipeline._capture_awb(decision) is None
        dedup.store.list_awbs = AsyncMock(return_value=[match])
        assert await pipeline._capture_awb(decision) is match
        dedup.store.list_awbs = AsyncMock(side_effect=RuntimeError("offline"))
        assert await pipeline._capture_awb(decision) is None

    asyncio.run(run())


def test_failed_top_does_not_assign_its_side_to_next_parcel(tmp_path):
    async def run():
        dedup = MagicMock()
        dedup.store.get_by_track = AsyncMock(return_value=None)
        dedup.process_parcel = AsyncMock(side_effect=RuntimeError("failed"))
        pipeline = Pipeline(Settings(crop_dir=tmp_path), dedup, MagicMock(), MagicMock())
        frame = np.zeros((100, 200, 3), dtype=np.uint8)
        slot = {"batch_id": "batch", "seq": 1, "side": frame.copy(), "decision": None}
        await pipeline._handle_track_parcel(SimpleNamespace(parcel_id=1, bbox=(40, 10, 120, 80)), frame, slot, "batch")
        assert slot["decision"] is None
        assert (tmp_path / "batch/seq_1_top.png").exists()
        assert not pipeline._pending_side

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["track", "strip"])
@pytest.mark.parametrize("failure", ["original", "watermark"])
def test_capture_write_failures_keep_database_references_valid(tmp_path, monkeypatch, mode, failure):
    async def run():
        dedup = MagicMock()
        dedup.store.get_by_track = AsyncMock(return_value=None)
        dedup.store.add_side_capture = AsyncMock()
        dedup.worker.embed = AsyncMock(return_value=None)
        record = SimpleNamespace(id=1, batch_id="batch", track_id=1, crop_ref="batch/seq_1_top.png", awb_id=None)
        path = tmp_path / record.crop_ref

        async def decide(**kwargs):
            saved = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
            assert np.array_equal(saved, kwargs["crop_bgra"])
            return SimpleNamespace(record=record, awb=None)

        dedup.process_parcel = AsyncMock(side_effect=decide)
        pipeline = Pipeline(Settings(crop_dir=tmp_path), dedup, MagicMock(), MagicMock())
        pipeline.session.batch_id = "batch"
        pipeline._apply_decision = AsyncMock()

        def fail(*args, **kwargs):
            raise OSError("injected failure")

        monkeypatch.setattr(pipeline_module, "_save_original" if failure == "original" else "_save_capture", fail)
        frame = np.full((100, 400, 3), (12, 34, 56), dtype=np.uint8)
        if mode == "track":
            slot = {"batch_id": "batch", "seq": 1, "side": frame.copy(), "decision": None}
            await pipeline._handle_track_parcel(SimpleNamespace(parcel_id=1, bbox=(40, 10, 120, 80)), frame, slot, "batch")
            await asyncio.sleep(0.1)
        else:
            await pipeline._handle_new_parcel(SimpleNamespace(seq=1, patch_bgr=frame, x1=0, x2=100), frame.shape, frame)
        if failure == "original":
            dedup.process_parcel.assert_not_awaited()
            assert not path.exists()
            assert pipeline.session.parcel_count == 0
        else:
            dedup.process_parcel.assert_awaited_once()
            assert np.array_equal(cv2.imread(str(path), cv2.IMREAD_UNCHANGED), dedup.process_parcel.await_args.kwargs["crop_bgra"])
            assert pipeline.session.parcel_count == 1
            pipeline._apply_decision.assert_awaited_once()
            side_ref = dedup.store.add_side_capture.await_args.args[2]
            assert np.array_equal(cv2.imread(str(tmp_path / side_ref), cv2.IMREAD_UNCHANGED), dedup.worker.embed.await_args.args[0])

    asyncio.run(run())


@pytest.mark.parametrize("existing_identity", [False, True])
def test_existing_capture_or_identity_is_never_overwritten(tmp_path, existing_identity):
    async def run():
        dedup = MagicMock()
        dedup.store.get_by_track = AsyncMock(return_value=object() if existing_identity else None)
        dedup.process_parcel = AsyncMock()
        pipeline = Pipeline(Settings(crop_dir=tmp_path), dedup, MagicMock(), MagicMock())
        pipeline.session.batch_id = "batch"
        path = tmp_path / "batch/seq_1_top.png"
        path.parent.mkdir()
        path.write_bytes(b"existing")
        frame = np.zeros((100, 200, 3), dtype=np.uint8)
        await pipeline._handle_track_parcel(SimpleNamespace(parcel_id=1, bbox=(40, 10, 120, 80)), frame, None, "batch")
        dedup.process_parcel.assert_not_awaited()
        assert path.read_bytes() == b"existing"

    asyncio.run(run())


def test_atomic_capture_write_failures_preserve_files(tmp_path, monkeypatch):
    image = np.full((50, 120, 4), 123, dtype=np.uint8)
    path = tmp_path / "capture.png"
    real_link = pipeline_module.os.link

    def fail(*args, **kwargs):
        raise OSError("injected filesystem failure")

    monkeypatch.setattr(pipeline_module.os, "link", fail)
    with pytest.raises(OSError):
        pipeline_module._save_original(path, image)
    assert not path.exists()
    assert list(tmp_path.iterdir()) == []
    monkeypatch.setattr(pipeline_module.os, "link", real_link)
    owned = pipeline_module._save_original(path, image)
    original = path.read_bytes()
    monkeypatch.setattr(pipeline_module.os, "replace", fail)
    with pytest.raises(OSError):
        _save_capture(path, image, "top", owned=owned)
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]


async def test_flat_side_capture_waits_until_parcel_clears_left_edge():
    settings = Settings(_env_file=None)
    pipeline = Pipeline(settings, MagicMock(), MagicMock(), MagicMock())
    pipeline.session.batch_id = "batch"
    backend = SimpleNamespace(process=lambda _: [])
    pipeline._side_detector = ParcelTracker(settings.detector, backend, side=True)

    def side_frame(left, right):
        frame = np.full((480, 720, 3), 220, np.uint8)
        frame[380:422, left:right] = (150, 230, 240)
        frame[422:] = 40
        return frame

    for frame in (side_frame(0, 565), side_frame(0, 590), side_frame(0, 600)):
        await pipeline._process_side_track_frame(frame)
        assert not pipeline._pending_side

    await pipeline._process_side_track_frame(side_frame(12, 612))
    assert len(pipeline._pending_side) == 1
    await pipeline._process_side_track_frame(side_frame(24, 624))
    assert len(pipeline._pending_side) == 1

    crop = pipeline._pending_side[0]["side"]
    assert tuple(crop[-1, crop.shape[1] // 2]) == (150, 230, 240)


@pytest.mark.parametrize("positions", [[40, 40, 40], [55, 50, 45]])
async def test_side_capture_requires_rightward_motion(positions):
    pipeline = Pipeline(Settings(_env_file=None), MagicMock(), MagicMock(), MagicMock())
    boxes = iter(positions)

    def detect(_):
        x = next(boxes)
        return [SimpleNamespace(parcel_id=1, bbox=(x, 50, x + 120, 100), conf=0.9)]

    pipeline._side_detector = SimpleNamespace(process=detect)
    for _ in positions:
        await pipeline._process_side_track_frame(np.full((480, 720, 3), 220, np.uint8))
    assert not pipeline._pending_side


@pytest.mark.parametrize("side_delay", [0.0, 0.75])
async def test_top_capture_pairs_independently_settled_side(tmp_path, side_delay):
    settings = Settings(_env_file=None, crop_dir=tmp_path)
    dedup = MagicMock(photo_sync=None)
    dedup.store.get_by_track = AsyncMock(return_value=None)
    dedup.store.add_side_capture = AsyncMock()
    dedup.worker.embed = AsyncMock(return_value=None)
    record = SimpleNamespace(id=7, batch_id="batch", track_id=1, crop_ref="batch/seq_1_top.png", awb_id=None)
    dedup.process_parcel = AsyncMock(return_value=SimpleNamespace(record=record, awb=None))
    pipeline = Pipeline(settings, dedup, MagicMock(), MagicMock())
    pipeline.session.batch_id = "batch"
    pipeline._apply_decision = AsyncMock()
    saved = asyncio.Event()
    save_side_capture = pipeline._save_side_capture

    async def save_side(slot, image):
        await save_side_capture(slot, image)
        saved.set()

    pipeline._save_side_capture = save_side
    top_boxes = iter([(0, 10, 80, 100)] + [(35, 10, 115, 100)] * 3)
    pipeline._detector = SimpleNamespace(process=lambda _: [
        SimpleNamespace(parcel_id=1, bbox=next(top_boxes), conf=0.9),
    ])
    side_boxes = iter([(0, 30, 100, 95)] + [(35, 30, 135, 95)] * 3)
    pipeline._side_detector = SimpleNamespace(process=lambda _: [
        SimpleNamespace(parcel_id=2, bbox=next(side_boxes), conf=0.9),
    ])
    top = np.zeros((200, 400, 3), dtype=np.uint8)
    side = np.full_like(top, (12, 34, 56))
    for _ in range(4):
        await pipeline._process_track_frame({"top": top})
    top_seconds = pipeline._pending_top[0]["time"]
    pipeline._match_track_captures(top_seconds + side_delay)
    assert len(pipeline._pending_top) == 1
    for offset in (-0.15, -0.10, -0.05, 0):
        await pipeline._process_side_track_frame(side, top_seconds + side_delay + offset, "batch")
    assert len(pipeline._pending_side) == 1
    pipeline._match_track_captures(top_seconds + side_delay + 2 * settings.capture.pairing_max_skew_s + 0.1)
    await asyncio.wait_for(saved.wait(), timeout=3)

    dedup.store.add_side_capture.assert_awaited_once()
    path = tmp_path / "batch/seq_1_side.png"
    assert tuple(cv2.imread(str(path), cv2.IMREAD_UNCHANGED)[0, 0]) == (12, 34, 56, 255)
    assert (tmp_path / "batch/seq_1_top.png").exists()
    assert not pipeline._pending_side


async def test_missing_side_leaves_awb_waiting(tmp_path):
    settings = Settings(_env_file=None, crop_dir=tmp_path)
    dedup = MagicMock()
    dedup.store.get_by_track = AsyncMock(return_value=None)
    dedup.process_parcel = AsyncMock()
    pipeline = Pipeline(settings, dedup, MagicMock(), MagicMock())
    pipeline.session.batch_id = "batch"
    done = asyncio.Event()
    capture = pipeline._capture_with_effect

    async def capture_and_signal(*args):
        await capture(*args)
        done.set()

    pipeline._capture_with_effect = capture_and_signal
    boxes = iter([(0, 10, 80, 100)] + [(35, 10, 115, 100)] * 3)
    pipeline._detector = SimpleNamespace(process=lambda _: [
        SimpleNamespace(parcel_id=1, bbox=next(boxes), conf=0.9),
    ])
    top = np.zeros((200, 400, 3), dtype=np.uint8)
    for _ in range(4):
        await pipeline._process_track_frame({"top": top})
    top_time = pipeline._pending_top[0]["time"]
    pipeline._match_track_captures(top_time + 2 * settings.capture.pairing_max_skew_s + 0.1)
    await asyncio.wait_for(done.wait(), timeout=3)

    assert (tmp_path / "batch/seq_1_top.png").exists()
    dedup.process_parcel.assert_not_awaited()


def test_pairing_resolves_competing_top_detections_by_belt_position():
    pipeline = Pipeline(Settings(_env_file=None), MagicMock(), MagicMock(), MagicMock())
    pipeline.session.batch_id = "batch"
    paired = []
    pipeline._store_paired_side = lambda slot: paired.append(slot["seq"])
    pipeline._pending_top.extend([
        {"batch_id": "batch", "time": 10.0, "seq": 3, "belt_span": (0.15, 0.65)},
        {"batch_id": "batch", "time": 10.2, "seq": 4, "belt_span": (0.45, 0.66)},
    ])
    pipeline._pending_side.append({
        "batch_id": "batch", "time": 10.1, "track_id": 5,
        "belt_span": (0.16, 0.64), "side": np.zeros((20, 40, 3), np.uint8),
    })
    pipeline._match_track_captures(12.0)

    assert paired == [3]


async def test_side_capture_uses_first_complete_silhouette():
    pipeline = Pipeline(Settings(_env_file=None), MagicMock(), MagicMock(), MagicMock())
    pipeline.session.batch_id = "batch"
    box = iter([(0, 135, 195, 205), (0, 135, 240, 205), (200, 135, 350, 205)])
    pipeline._side_detector = SimpleNamespace(process=lambda _: [
        SimpleNamespace(parcel_id=1, bbox=next(box), conf=0.9),
    ])

    def frame(left, right):
        result = np.full((480, 720, 3), 220, np.uint8)
        result[230:345, left:right] = 90
        return result

    paired = []
    pipeline._store_paired_side = lambda slot: paired.append(slot["side"])
    pipeline._pending_top.append({"batch_id": "batch", "time": 10.20, "seq": 3})
    await pipeline._process_side_track_frame(frame(0, 205), 10.0, "batch")
    await pipeline._process_side_track_frame(frame(0, 260), 10.1, "batch")
    assert not pipeline._pending_side

    await pipeline._process_side_track_frame(frame(65, 371), 10.20, "batch")
    assert len(pipeline._pending_side) == 1
    pipeline._match_track_captures(11.0)
    crop, = paired
    ys, xs = np.where(crop[:, :, 0] == 90)
    assert xs.max() - xs.min() + 1 == 306
    assert ys.max() - ys.min() + 1 == 115
    assert min(xs.min(), crop.shape[1] - 1 - xs.max()) >= 40
    assert min(ys.min(), crop.shape[0] - 1 - ys.max()) >= 15


def test_pairing_recovers_side_first_after_regular_window_with_belt_overlap():
    pipeline = Pipeline(Settings(_env_file=None), MagicMock(), MagicMock(), MagicMock())
    pipeline.session.batch_id = "batch"
    paired = []
    pipeline._store_paired_side = lambda slot: paired.append(slot["seq"])
    image = np.zeros((24, 60, 3), np.uint8)
    pipeline._pending_side.append({
        "batch_id": "batch", "time": 10.0, "track_id": 5, "side": image, "belt_span": (0.22, 0.62),
    })
    pipeline._match_track_captures(10.6)
    assert len(pipeline._pending_side) == 1
    pipeline._pending_top.append({"batch_id": "batch", "time": 10.8, "seq": 3, "belt_span": (0.20, 0.65)})
    pipeline._match_track_captures(11.9)
    assert paired == [3]


async def test_wide_flat_top_captures_on_first_full_frame():
    pipeline = Pipeline(Settings(_env_file=None), MagicMock(), MagicMock(), MagicMock())
    pipeline.session.batch_id = "batch"
    boxes = iter([(0, 210, 621, 302), (4, 210, 625, 302), (31, 210, 652, 302), (50, 210, 671, 302)])
    pipeline._detector = SimpleNamespace(process=lambda _: [
        SimpleNamespace(parcel_id=1, bbox=next(boxes), conf=0.9),
    ])
    pipeline._capture_with_effect = AsyncMock()
    frame = np.zeros((480, 720, 3), np.uint8)
    for _ in range(2):
        await pipeline._process_track_frame({"top": frame})
        assert not pipeline._pending_top

    await pipeline._process_track_frame({"top": frame})
    assert len(pipeline._pending_top) == 1
    await pipeline._process_track_frame({"top": frame})
    await asyncio.sleep(0)
    pipeline._capture_with_effect.assert_awaited_once()
    assert len(pipeline._pending_top) == 1


@pytest.mark.parametrize("view", ["top", "side"])
async def test_last_parcel_can_stop_before_normal_capture_margin(view):
    pipeline = Pipeline(Settings(_env_file=None), MagicMock(), MagicMock(), MagicMock())
    pipeline.session.batch_id = "batch"
    pipeline._capture_with_effect = AsyncMock()
    detector = "_detector" if view == "top" else "_side_detector"
    # Detector boxes look clear on the second frame while the silhouette still touches the edge.
    boxes = iter([(0, 80, 179, 159), (16, 80, 179, 159)] + [(16, 80, 195, 159)] * 3)
    setattr(pipeline, detector, SimpleNamespace(process=lambda _: [
        SimpleNamespace(parcel_id=1, bbox=next(boxes), conf=0.9),
    ]))
    roi_start, _ = pipeline._track_roi_rows(480, view)

    def frame(left):
        image = np.full((480, 720, 3), 220, np.uint8)
        image[roi_start + 80:roi_start + 160, left:left + 180] = 90
        return image

    for left in (0, 0):
        await pipeline._process_track_frame({view: frame(left)})
        assert not pipeline._pending_top and not pipeline._pending_side

    await pipeline._process_track_frame({view: frame(16)})
    if view == "top":
        assert len(pipeline._pending_top) == 1
        await asyncio.sleep(0)
        pipeline._capture_with_effect.assert_awaited_once()
        assert pipeline._capture_with_effect.call_args.args[0].bbox == (16, roi_start + 80, 195, roi_start + 159)
    else:
        candidate, = pipeline._pending_side
        assert np.count_nonzero(candidate["side"][:, :, 0] == 90) == 180 * 80


@pytest.mark.parametrize("view", ["top", "side"])
@pytest.mark.parametrize("entry", [(0, 2), (5, 8)])
async def test_full_frame_before_padding_margin_without_silhouette(view, entry):
    pipeline = Pipeline(Settings(_env_file=None), MagicMock(), MagicMock(), MagicMock())
    pipeline.session.batch_id = "batch"
    pipeline._capture_with_effect = AsyncMock()
    frame = np.zeros((480, 720, 3), np.uint8)
    boxes = iter([
        (entry[0], 80, entry[0] + 179, 159), (entry[1], 80, entry[1] + 179, 159),
        (16, 80, 195, 159),
    ])
    detector = "_detector" if view == "top" else "_side_detector"
    setattr(pipeline, detector, SimpleNamespace(process=lambda _: [
        SimpleNamespace(parcel_id=1, bbox=next(boxes), conf=0.9),
    ]))

    for _ in range(2):
        await pipeline._process_track_frame({view: frame})
        assert not pipeline._pending_top and not pipeline._pending_side
    await pipeline._process_track_frame({view: frame})

    if view == "top":
        await asyncio.sleep(0)
        pipeline._capture_with_effect.assert_awaited_once()
        assert len(pipeline._pending_top) == 1
    else:
        candidate, = pipeline._pending_side
        assert candidate["track_id"] == 1


def test_pairing_rejects_previously_paired_side_image_under_new_track_id(tmp_path):
    settings = Settings(_env_file=None, crop_dir=tmp_path)
    pipeline = Pipeline(settings, MagicMock(), MagicMock(), MagicMock())
    pipeline.session.batch_id = "batch"
    first_image = np.zeros((80, 160, 3), dtype=np.uint8)
    first_image[10:70, 20:130] = (0, 120, 255)

    def pair(seq, track_id, image):
        captured_at = seq * 10.0
        top = {"batch_id": "batch", "time": captured_at, "seq": seq, "side": None, "decision": None}
        side = {
            "batch_id": "batch", "time": captured_at, "track_id": track_id,
            "belt_span": (0.2, 0.5), "side": image,
        }
        pipeline._side_image_already_paired(side)
        pipeline._pending_top.append(top)
        pipeline._pending_side.append(side)
        pipeline._match_track_captures(captured_at + 3 * settings.capture.pairing_max_skew_s + 1)
        return top["side"]

    assert pair(1, 10, first_image) is first_image
    assert pair(2, 11, first_image.copy()) is None
    different_image = np.full_like(first_image, 90)
    assert pair(3, 12, different_image) is different_image


@pytest.mark.parametrize("view", ["top", "side"])
async def test_does_not_capture_track_acquired_in_middle_of_belt(view):
    pipeline = Pipeline(Settings(_env_file=None), MagicMock(), MagicMock(), MagicMock())
    pipeline.session.batch_id = "batch"
    pipeline._capture_with_effect = AsyncMock()
    boxes = iter([(250, 80, 390, 159)] + [(272, 80, 412, 159)] * 3)
    detector = "_detector" if view == "top" else "_side_detector"
    setattr(pipeline, detector, SimpleNamespace(process=lambda _: [
        SimpleNamespace(parcel_id=1, bbox=next(boxes), conf=0.9),
    ]))
    frame = np.zeros((480, 720, 3), np.uint8)
    await pipeline._process_track_frame({view: frame})
    assert not pipeline._pending_top and not pipeline._pending_side

    for _ in range(3):
        await pipeline._process_track_frame({view: frame})
    await asyncio.sleep(0)
    pipeline._capture_with_effect.assert_not_awaited()
    assert not pipeline._pending_top and not pipeline._pending_side


async def test_incoming_parcel_can_replace_previous_position_without_recapture():
    settings = Settings(_env_file=None, track_roi={"top_start": 0, "top_end": 1})
    pipeline = Pipeline(settings, MagicMock(), MagicMock(), MagicMock())
    pipeline.session.batch_id = "batch"
    pipeline._capture_with_effect = AsyncMock()
    detections = []
    pipeline._detector = ParcelTracker(settings.detector, SimpleNamespace(process=lambda _: detections))

    async def observe(*parcels):
        frame = np.full((360, 640, 3), 220, np.uint8)
        detections.clear()
        for parcel, left in parcels:
            patch = frame[90:156, left:left + 100]
            patch[:] = (60, 100, 140) if parcel == "A" else (160, 80, 40)
            patch[:, 24:54] = (120, 150, 80) if parcel == "A" else (30, 140, 110)
            detections.append(SimpleNamespace(bbox=(left, 90, left + 99, 155), conf=0.9))
        await pipeline._process_track_frame({"top": frame})
        await asyncio.sleep(0)

    await observe(("A", 0))
    for _ in range(3):
        await observe(("A", 50))
    assert [call.args[0].parcel_id for call in pipeline._capture_with_effect.await_args_list] == [1]

    # B enters at the left edge as A jumps beyond the IoU window.
    await observe(("B", 0), ("A", 208))
    assert pipeline.overlays[1].x1 == pytest.approx(208, abs=2)
    await observe(("B", 25), ("A", 234))
    for _ in range(3):
        await observe(("B", 50), ("A", 265))
    assert [call.args[0].parcel_id for call in pipeline._capture_with_effect.await_args_list] == [1, 2]


@pytest.mark.parametrize("upper", [0, 42, 89])
async def test_thin_top_crop_keeps_native_pixels_and_reaches_capture_storage(tmp_path, upper):
    pipeline = Pipeline(Settings(_env_file=None, crop_dir=tmp_path), MagicMock(), MagicMock(), MagicMock())
    pipeline._prepare_top_capture = AsyncMock(return_value=None)
    frame = np.full((100, 140, 3), 220, np.uint8)
    frame[upper:upper + 11, 20:111] = 70
    det = SimpleNamespace(parcel_id=1, bbox=(20, upper, 110, upper + 10))

    await pipeline._handle_track_parcel(det, frame, None, "batch")

    patch = pipeline._prepare_top_capture.await_args.args[-1]
    assert patch.shape[0] >= 32
    assert np.count_nonzero(patch[:, :, 0] == 70) == 11 * 91


@pytest.mark.parametrize("view", ["top", "side"])
async def test_new_left_edge_parcel_wins_even_if_pushed_parcel_gets_new_id(view):
    pipeline = Pipeline(Settings(_env_file=None), MagicMock(), MagicMock(), MagicMock())
    pipeline.session.batch_id = "batch"
    pipeline._capture_with_effect = AsyncMock()
    observations = []
    detector = "_detector" if view == "top" else "_side_detector"
    setattr(pipeline, detector, SimpleNamespace(process=lambda _: observations))
    frame = np.full((480, 720, 3), 220, np.uint8)

    async def observe(*parcels):
        image = frame.copy()
        observations[:] = [SimpleNamespace(parcel_id=track, bbox=(left, 80, left + 99, 150), conf=0.9)
                           for track, left, _ in parcels]
        y0, _ = pipeline._track_roi_rows(frame.shape[0], view)
        for _, left, color in parcels:
            image[y0 + 80:y0 + 151, left:left + 100] = color
        await pipeline._process_track_frame({view: image})

    def captured_ids():
        if view == "top":
            return [slot["seq"] for slot in pipeline._pending_top]
        return [slot["track_id"] for slot in pipeline._pending_side]

    await observe((1, 0, 60))
    for _ in range(3):
        await observe((1, 35, 60))
    assert captured_ids() == [1]

    # Track 9 is the same physical parcel as 1 after the detector loses its ID.
    await observe((9, 180, 60), (2, 0, 100))
    assert captured_ids() == [1]
    await observe((9, 220, 60), (2, 20, 100))
    assert captured_ids() == [1, 2]
    await observe((9, 260, 60), (2, 40, 100))
    await observe((9, 260, 60), (2, 65, 100))
    assert captured_ids() == [1, 2]


async def test_only_leftmost_observed_parcel_can_trigger():
    pipeline = Pipeline(Settings(_env_file=None), MagicMock(), MagicMock(), MagicMock())
    pipeline.session.batch_id = "batch"
    pipeline._capture_with_effect = AsyncMock()
    positions = iter([(0, 0), (0, 65), (15, 65), (30, 65), (90, 65)])
    frame = np.zeros((480, 720, 3), np.uint8)

    def detect(_):
        left, right = next(positions)
        return [
            SimpleNamespace(parcel_id=2, bbox=(right, 180, right + 110, 270), conf=0.9),
            SimpleNamespace(parcel_id=1, bbox=(left, 70, left + 95, 150), conf=0.9),
        ]

    pipeline._detector = SimpleNamespace(process=detect)
    # Both tracks originate at the edge, then the right one clears it first.
    for _ in range(2):
        await pipeline._process_track_frame({"top": frame})
        assert not pipeline._pending_top
    await pipeline._process_track_frame({"top": frame})
    assert [slot["seq"] for slot in pipeline._pending_top] == [1]
    await pipeline._process_track_frame({"top": frame})
    assert [slot["seq"] for slot in pipeline._pending_top] == [1]
    await pipeline._process_track_frame({"top": frame})
    assert [slot["seq"] for slot in pipeline._pending_top] == [1, 2]


async def test_next_capture_prepares_and_pairs_without_waiting_for_previous_photo_sync(tmp_path):
    settings = Settings(_env_file=None, crop_dir=tmp_path)
    dedup = MagicMock()
    pipeline = Pipeline(settings, dedup, MagicMock(), MagicMock())
    pipeline.session.batch_id = "batch"
    pipeline._apply_decision = AsyncMock()
    pipeline._store_paired_side = MagicMock()
    second_top_saved = asyncio.Event()
    first_sync_started = asyncio.Event()
    release_first_sync = asyncio.Event()
    second_processed = asyncio.Event()
    order = []

    async def prepare(_batch, seq, path, image):
        owned = await asyncio.to_thread(pipeline_module._save_original, path, image)
        if seq == 2:
            second_top_saved.set()
        return owned

    async def process(**kwargs):
        seq = kwargs["track_id"]
        order.append(seq)
        if seq == 2:
            second_processed.set()
        return SimpleNamespace(record=SimpleNamespace(
            batch_id="batch", track_id=seq, crop_ref=kwargs["crop_ref"], awb_id=None,
        ))

    async def sync(ref):
        if ref.endswith("seq_1_top.png"):
            first_sync_started.set()
            await release_first_sync.wait()

    pipeline._prepare_top_capture = prepare
    pipeline._enqueue_final_photo = sync
    dedup.process_parcel = process
    frame = np.zeros((100, 200, 3), np.uint8)

    def start(seq):
        ready = asyncio.get_running_loop().create_future()
        slot = {"side_ready": ready, "side": frame.copy()}
        det = SimpleNamespace(parcel_id=seq, bbox=(40, 10, 120, 80))
        task = asyncio.create_task(pipeline._capture_with_effect(det, frame, slot, "batch", {"capturing": True}))
        return ready, task

    first_ready, first = start(1)
    second_ready, second = start(2)
    second_ready.set_result(True)
    try:
        await asyncio.wait_for(second_top_saved.wait(), timeout=3)
        assert order == []
        first_ready.set_result(True)
        await asyncio.wait_for(first_sync_started.wait(), timeout=3)
        await asyncio.wait_for(second_processed.wait(), timeout=3)
        assert order == [1, 2]
        assert not first.done()
    finally:
        release_first_sync.set()
        for ready in (first_ready, second_ready):
            if not ready.done():
                ready.set_result(False)
        await asyncio.wait_for(asyncio.gather(first, second), timeout=3)


@pytest.mark.parametrize("view", ["top", "side"])
async def test_start_session_ignores_parcels_already_on_screen_until_new_entry(tmp_path, view):
    settings = Settings(_env_file=None, crop_dir=tmp_path, pipeline_mode="track")
    dedup = MagicMock()
    dedup.store.last_idx = AsyncMock(return_value=0)
    dedup.store.get_xray_device = AsyncMock(return_value=None)
    bus = MagicMock(publish=AsyncMock())
    pipeline = Pipeline(settings, dedup, bus, MagicMock())
    pipeline._run_loop = AsyncMock()
    pipeline._capture_with_effect = AsyncMock()
    observations = []
    detector = "_detector" if view == "top" else "_side_detector"
    setattr(pipeline, detector, SimpleNamespace(process=lambda _: observations, reset=lambda: None))
    frame = np.zeros((480, 720, 3), np.uint8)

    async def observe(*positions):
        observations[:] = [
            SimpleNamespace(parcel_id=track, bbox=(left, 80, left + 99, 150), conf=0.9)
            for track, left in positions
        ]
        await pipeline._process_track_frame({view: frame})
        await asyncio.sleep(0)

    await pipeline.start_session()
    try:
        # The initial scene has a parcel in the middle and a box reaching the edge.
        await observe((1, 0), (2, 260))
        await observe((3, 0), (2, 280))  # Even a new tracker ID at the occupied edge stays ineligible.
        await observe((3, 40), (2, 310))  # First clear edge arms this camera.
        assert not pipeline._pending_top and not pipeline._pending_side
        pipeline._capture_with_effect.assert_not_awaited()

        await observe((4, 0), (3, 130), (2, 330))
        await observe((4, 25), (3, 180), (2, 350))
        if view == "top":
            await observe((4, 25), (3, 180), (2, 350))
            pipeline._capture_with_effect.assert_awaited_once()
            assert pipeline._capture_with_effect.await_args.args[0].parcel_id == 4
        else:
            assert [side["track_id"] for side in pipeline._pending_side] == [4]
    finally:
        await pipeline.stop_session()


@pytest.mark.parametrize("view", ["top", "side"])
async def test_skips_parcel_that_first_clears_after_leaving_left_capture_zone(view):
    pipeline = Pipeline(Settings(_env_file=None), MagicMock(), MagicMock(), MagicMock())
    pipeline.session.batch_id = "batch"
    pipeline._capture_with_effect = AsyncMock()
    boxes = iter([(0, 80, 60, 150), (80, 80, 180, 150), (190, 80, 290, 150)])
    detector = "_detector" if view == "top" else "_side_detector"
    setattr(pipeline, detector, SimpleNamespace(process=lambda _: [
        SimpleNamespace(parcel_id=1, bbox=next(boxes), conf=0.9),
    ]))
    frame = np.zeros((480, 720, 3), np.uint8)

    for _ in range(3):
        await pipeline._process_track_frame({view: frame})
    await asyncio.sleep(0)
    pipeline._capture_with_effect.assert_not_awaited()
    assert not pipeline._pending_top and not pipeline._pending_side


@pytest.mark.parametrize("view", ["top", "side"])
@pytest.mark.parametrize("edge_detected", [False, True])
async def test_left_parcel_captures_when_tracker_assigns_id_after_it_clears_edge(view, edge_detected):
    pipeline = Pipeline(Settings(_env_file=None), MagicMock(), MagicMock(), MagicMock())
    pipeline.session.batch_id = "batch"
    pipeline._capture_with_effect = AsyncMock()
    detector = "_detector" if view == "top" else "_side_detector"
    old = SimpleNamespace(parcel_id=8, bbox=(200, 80, 300, 145), conf=0.99)
    clipped = SimpleNamespace(parcel_id=1, bbox=(0, 80, 79, 145), conf=0.99)
    full = SimpleNamespace(parcel_id=2, bbox=(55, 80, 174, 145), conf=0.99)
    swapped = SimpleNamespace(parcel_id=3, bbox=full.bbox, conf=0.99)
    detections = iter([[clipped] if edge_detected else [], [old, full], [old, full], [old, swapped]])
    setattr(pipeline, detector, SimpleNamespace(process=lambda _: next(detections)))
    y0, _ = pipeline._track_roi_rows(480, view)

    for left, right in ((0, 80), (55, 175), (55, 175), (55, 175)):
        image = np.full((480, 720, 3), 220, np.uint8)
        image[y0 + 80:y0 + 146, left:right] = 70
        await pipeline._process_track_frame({view: image})
    await asyncio.sleep(0)

    if view == "top":
        pipeline._capture_with_effect.assert_awaited_once()
        assert pipeline._capture_with_effect.await_args.args[0].parcel_id == 2
    else:
        assert [slot["track_id"] for slot in pipeline._pending_side] == [2]


@pytest.mark.parametrize("view", ["top", "side"])
@pytest.mark.parametrize("already_present", [False, True])
async def test_first_complete_detection_requires_visible_entry_from_clear_belt(view, already_present):
    pipeline = Pipeline(Settings(_env_file=None), MagicMock(), MagicMock(), MagicMock())
    pipeline.session.batch_id = "batch"
    pipeline._capture_with_effect = AsyncMock()
    detector = "_detector" if view == "top" else "_side_detector"
    old = SimpleNamespace(parcel_id=1, bbox=(315, 80, 460, 145), conf=0.99)
    new = SimpleNamespace(parcel_id=4, bbox=(61, 80, 190, 145), conf=0.99)
    changed_id = SimpleNamespace(parcel_id=5, bbox=new.bbox, conf=0.99)
    detections = iter([[old], [old, new], [old, new], [old, changed_id]])
    setattr(pipeline, detector, SimpleNamespace(process=lambda _: next(detections)))
    y0, _ = pipeline._track_roi_rows(480, view)

    for present in (already_present, True, True, True):
        image = np.full((480, 720, 3), 220, np.uint8)
        image[y0 + 80:y0 + 146, 315:461] = 90
        if present:
            image[y0 + 80:y0 + 146, 61:191] = (35, 135, 230)
        await pipeline._process_track_frame({view: image})
    await asyncio.sleep(0)

    expected = [] if already_present else [4]
    if view == "top":
        assert [call.args[0].parcel_id for call in pipeline._capture_with_effect.await_args_list] == expected
    else:
        assert [slot["track_id"] for slot in pipeline._pending_side] == expected


async def test_buffered_views_pair_by_their_own_acquisition_times(monkeypatch):
    pipeline = Pipeline(Settings(_env_file=None), MagicMock(), MagicMock(), MagicMock())
    pipeline.session.batch_id = "batch"
    pipeline._capture_with_effect = AsyncMock()
    boxes = iter([(0, 80, 90, 150), (35, 80, 125, 150)])
    side_boxes = iter([(0, 80, 95, 150), (35, 80, 130, 150)])
    pipeline._detector = SimpleNamespace(process=lambda _: [SimpleNamespace(parcel_id=1, bbox=next(boxes), conf=0.9)])
    pipeline._side_detector = SimpleNamespace(process=lambda _: [
        SimpleNamespace(parcel_id=2, bbox=next(side_boxes), conf=0.9),
    ])
    monkeypatch.setattr(pipeline_module.time, "monotonic", lambda: 10.2)
    frame = np.zeros((480, 720, 3), np.uint8)
    await pipeline._process_track_frame({"top": frame, "side": frame}, camera_times={"top": 10.0, "side": 10.04})
    await pipeline._process_track_frame({"top": frame, "side": frame}, camera_times={"top": 10.05, "side": 10.10})
    top, = pipeline._pending_top
    side, = pipeline._pending_side
    assert (top["time"], side["time"]) == (10.05, 10.10)


@pytest.mark.parametrize("view", ["top", "side"])
async def test_small_colored_parcel_triggers_from_entry_when_yolo_misses(view):
    settings = Settings(_env_file=None, track_roi={"top_start": 0, "top_end": 1, "side_start": 0, "side_end": 1})
    pipeline = Pipeline(settings, MagicMock(), MagicMock(), MagicMock())
    pipeline.session.batch_id = "batch"
    pipeline._capture_with_effect = AsyncMock()
    detector = ParcelTracker(settings.detector, SimpleNamespace(process=lambda _: []), side=view == "side")
    setattr(pipeline, "_detector" if view == "top" else "_side_detector", detector)

    for left in (0, 16, 16):
        frame = np.full((360, 640, 3), 220, np.uint8)
        frame[220:232, left:left + 25] = (130, 90, 55)
        frame[215:230, 190:225] = 60  # Small gray noise elsewhere on the image.
        await pipeline._process_track_frame({view: frame})
    await asyncio.sleep(0)

    if view == "top":
        pipeline._capture_with_effect.assert_awaited_once()
        assert len(pipeline._pending_top) == 1
    else:
        assert len(pipeline._pending_side) == 1


async def test_local_top_and_side_tracking_run_concurrently():
    pipeline = Pipeline(Settings(_env_file=None), MagicMock(), MagicMock(), MagicMock())
    top_started = asyncio.Event()
    side_started = asyncio.Event()

    async def top(*_):
        top_started.set()
        await side_started.wait()

    async def side(*_):
        side_started.set()
        await top_started.wait()

    pipeline._process_top_track_frame = top
    pipeline._process_side_track_frame = side
    frame = np.zeros((64, 64, 3), dtype=np.uint8)

    await asyncio.wait_for(pipeline._process_track_frame({"top": frame, "side": frame}), timeout=1)


async def test_top_waits_until_expanding_silhouette_clears_edge():
    pipeline = Pipeline(Settings(_env_file=None), MagicMock(), MagicMock(), MagicMock())
    pipeline.session.batch_id = "batch"
    pipeline._capture_with_effect = AsyncMock()
    boxes = iter([(0, 70, 12, 160), (10, 70, 20, 160), (15, 70, 80, 160),
                  (25, 70, 135, 160)])
    pipeline._detector = SimpleNamespace(process=lambda _: [
        SimpleNamespace(parcel_id=10, bbox=next(boxes), conf=0.99),
    ])
    roi_start, _ = pipeline._track_roi_rows(360, "top")

    def frame(left, right):
        image = np.full((360, 640, 3), 220, np.uint8)
        image[roi_start + 70:roi_start + 161, left:right + 1] = 90
        return image

    for right in (12, 20, 80):
        await pipeline._process_track_frame({"top": frame(0, right)})
        assert not pipeline._pending_top
    await pipeline._process_track_frame({"top": frame(25, 135)})
    await asyncio.sleep(0)
    assert pipeline._capture_with_effect.await_args.args[0].bbox[::2] == (25, 135)


async def test_side_pair_rejects_top_sliver_without_claiming_awb():
    pipeline = Pipeline(Settings(_env_file=None), MagicMock(), MagicMock(), MagicMock())
    pipeline.session.batch_id = "batch"
    ready = asyncio.get_running_loop().create_future()
    pipeline._pending_top.append(dict(batch_id="batch", time=10.0, seq=10, aspect=0.10,
                                      belt_span=(0.02, 0.03), side_ready=ready))
    pipeline._pending_side.append(dict(batch_id="batch", time=10.1, track_id=7,
                                       belt_span=(0.02, 0.30), side=np.zeros((30, 180, 3), np.uint8)))

    pipeline._match_track_captures(12.0)

    assert await ready is False
    assert not pipeline._pending_top and not pipeline._pending_side


@pytest.mark.parametrize("matching_tops, expected", [(0, False), (1, True), (2, False)])
async def test_late_side_capture_requires_unique_geometric_match(matching_tops, expected):
    pipeline = Pipeline(Settings(_env_file=None), MagicMock(), MagicMock(), MagicMock())
    pipeline.session.batch_id = "batch"
    boxes = iter([(0, 80, 80, 150), (85, 80, 247, 150)])
    pipeline._side_detector = SimpleNamespace(process=lambda _: [
        SimpleNamespace(parcel_id=7, bbox=next(boxes), conf=0.99),
    ])
    frame = np.zeros((480, 720, 3), np.uint8)

    await pipeline._process_side_track_frame(frame, 10.0, "batch")
    for seq in range(matching_tops):
        pipeline._pending_top.append({
            "batch_id": "batch", "seq": seq, "time": 10.1, "belt_span": (0.08, 0.33),
        })
    await pipeline._process_side_track_frame(frame, 10.3, "batch")
    assert bool(pipeline._pending_side) is expected
    if expected:
        candidate, = pipeline._pending_side
        assert candidate["recovery_top_seq"] == 0
        paired = []
        pipeline._store_paired_side = lambda slot: paired.append(slot["seq"])
        pipeline._pending_top.append({
            "batch_id": "batch", "seq": 8, "time": 10.31, "belt_span": (0.08, 0.33),
        })
        pipeline._match_track_captures(12.0)
        assert paired == [0]
