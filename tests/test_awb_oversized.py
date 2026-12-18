from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import cv2
import httpx
import numpy as np
import pytest
from fastapi import FastAPI

from app.awb.router import router
from app.awb.service import AwbService
from app.events import EventBus
from app.photo_sync import is_final_png
from app.security import require_operator
from app.warehouse import warehouse_context


@pytest.fixture
def app(store, settings, tmp_path, monkeypatch):
    from app.awb import router as router_module

    settings.jwt_secret = "test-secret-" * 4
    monkeypatch.setattr(router_module, "identity", lambda request: {"email": "operator@example.com"})
    monkeypatch.setattr(router_module, "mawb_candidates", AsyncMock(return_value=["MASTER"]))
    monkeypatch.setattr(router_module, "fetch_cas_bc11", AsyncMock(return_value={}))
    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.dependency_overrides[require_operator] = lambda: None
    app.state.store = store
    app.state.settings = settings
    app.state.awb = AwbService(settings, store)
    app.state.crop_dir = tmp_path / "crops"
    app.state.warehouse_runtimes = {site: SimpleNamespace(bus=EventBus()) for site in ("bgd", "cas")}
    return app


def _photos(top_source="camera", side_source="gallery"):
    _, top = cv2.imencode(".jpg", np.zeros((3000, 4000, 3), dtype=np.uint8))
    _, side = cv2.imencode(".png", np.full((40, 30, 3), 255, dtype=np.uint8))
    files = {"top": ("top.jpg", top.tobytes(), "image/jpeg"), "side": ("side.png", side.tobytes(), "image/png")}
    return files, {"top_source": top_source, "side_source": side_source}


async def _oversized(client, qr, **sources):
    proof = (await client.post("/api/awb/qr-check", json={"qr_code": qr})).json()["proof_token"]
    files, form = _photos(**sources)
    return await client.post("/api/awb/oversized", data={"qr_code": qr, "proof_token": proof, **form}, files=files)


def _stored_files(app):
    root = app.state.crop_dir
    return set(root.rglob("*.*")) if root.exists() else set()


@pytest.mark.parametrize("warehouse", ["cas", "bgd"])
async def test_oversized_cargo_is_stored_like_an_xray_capture(app, store, warehouse):
    token = warehouse_context.set(warehouse)
    events = app.state.warehouse_runtimes[warehouse].bus.subscribe()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
            response = await _oversized(client, "HOUSE_1_2")
            assert response.status_code == 200, response.text
            item = response.json()
            assert item["existing"] is False
            assert item["status"] == "PAIRED" and item["awb_number"] == "MASTER"
            assert (item["hawb_number"], item["part"], item["total"]) == ("HOUSE", 1, 2)
            parcel = item["parcel"]
            assert item["parcel_id"] == parcel["id"] and parcel["status"] == "NEW"
            assert parcel["oversized_cargo"] is True and parcel["captured_by"] == "operator@example.com"
            assert (parcel["photo_source"], parcel["photo_source_side"]) == ("camera", "gallery")
            prefix = "cas/" if warehouse == "cas" else ""
            assert parcel["batch_id"].startswith(f"{prefix}oversized-")
            assert parcel["crop_ref"] == f"{parcel['batch_id']}/seq_1_top.png"
            assert parcel["crop_ref_side"] == f"{parcel['batch_id']}/seq_1_side.png"
            for ref in (parcel["crop_ref"], parcel["crop_ref_side"]):
                data = (app.state.crop_dir / ref).read_bytes()
                assert is_final_png(data)  # watermarked and finalized like an X-ray capture
                assert await store.photo_reference_exists(ref)
            top = cv2.imdecode(np.frombuffer((app.state.crop_dir / parcel["crop_ref"]).read_bytes(), np.uint8), cv2.IMREAD_UNCHANGED)
            assert top.shape[1] == 1600 and top.shape[2] == 4  # downscaled BGRA, plus the footer rows
            # The HAWB footer scales with the photo (1200 px shorter side -> 4.8x the X-ray footer).
            assert top.shape[0] - 1200 == round(9 * 4.8) + 2 * round(3 * 4.8)
            record = await store.get(parcel["id"])
            assert record.awb_id == item["id"] and record.oversized_cargo
            assert events.get_nowait()["type"] == "awb.inserted"
            assert (await client.get("/api/awb/waiting")).json()["items"] == []
            detail = (await client.get(f"/api/awb/{item['id']}")).json()
            assert detail["parcel"]["oversized_cargo"] is True

            # The same QR again returns the saved koli without storing more photos.
            files = _stored_files(app)
            again = (await _oversized(client, "HOUSE_1_2")).json()
            assert again["existing"] is True and again["id"] == item["id"]
            assert _stored_files(app) == files

            table = (await client.get("/api/awb/table", params={"oversized": "true"})).json()
            assert [row["id"] for row in table["items"]] == [item["id"]]
            assert table["items"][0]["parcel"]["oversized_cargo"] is True
            now = datetime.now(UTC)
            window = {"start": (now - timedelta(hours=1)).isoformat(), "end": (now + timedelta(hours=1)).isoformat()}
            assert [row["id"] for row in (await client.get("/api/awb/table", params=window)).json()["items"]] == [item["id"]]
            # An oversized koli has no X-ray image to rescan.
            rescan = {"reason": "Citra kabur", "priority": "Normal", "notes": ""}
            assert (await client.post(f"/api/awb/{item['id']}/rescan", json=rescan)).status_code == 409
    finally:
        warehouse_context.reset(token)


async def test_waiting_koli_leaves_xray_queue(app, store):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        waiting = (await client.post("/api/awb", json={"qr_code": "HOUSE_2_2"})).json()
        other = (await client.post("/api/awb", json={"qr_code": "HOUSE_3_3"})).json()
        response = await _oversized(client, "HOUSE_2_2")
        assert response.status_code == 200, response.text
        item = response.json()
        assert item["id"] == waiting["id"] and item["existing"] is True and item["parcel"]["oversized_cargo"] is True
        assert [row["id"] for row in (await client.get("/api/awb/waiting")).json()["items"]] == [other["id"]]
        table = (await client.get("/api/awb/table", params={"oversized": "true"})).json()
        assert [row["id"] for row in table["items"]] == [item["id"]]


async def test_oversized_rejects_invalid_requests_without_storing(app, store, monkeypatch):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        assert (await _oversized(client, "HOUSE_1_1", top_source="scanner")).status_code == 422
        files, form = _photos()
        bad_proof = {"qr_code": "HOUSE_1_1", "proof_token": "invalid", **form}
        assert (await client.post("/api/awb/oversized", data=bad_proof, files=files)).status_code == 422
        proof = (await client.post("/api/awb/qr-check", json={"qr_code": "HOUSE_1_1"})).json()["proof_token"]
        other_qr = {"qr_code": "HOUSE_1_2", "proof_token": proof, **form}
        assert (await client.post("/api/awb/oversized", data=other_qr, files=files)).status_code == 422
        broken = {**files, "side": ("side.jpg", b"\xff\xd8\xffbad", "image/jpeg")}
        valid = {"qr_code": "HOUSE_1_1", "proof_token": proof, **form}
        assert (await client.post("/api/awb/oversized", data=valid, files=broken)).status_code == 422
        assert not _stored_files(app)

        monkeypatch.setattr(store, "save_oversized_capture", AsyncMock(side_effect=RuntimeError("db failure")))
        with pytest.raises(RuntimeError):
            await client.post("/api/awb/oversized", data=valid, files=files)
        assert not _stored_files(app)
        assert (await client.get("/api/awb")).json()["items"] == []


async def test_store_pairs_a_waiting_koli_once(app, store):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        waiting = (await client.post("/api/awb", json={"qr_code": "HOUSE_1_1"})).json()
    options = dict(awb_number="MASTER", hawb_number="HOUSE", part=1, total=1,
                   sources=("camera", "camera"), by="operator@example.com")
    saved = await store.save_oversized_capture(
        waiting["id"], batch_id="oversized-a", crop_refs=("oversized-a/seq_1_top.png", "oversized-a/seq_1_side.png"), **options)
    assert saved is not None
    awb, parcel = saved
    assert awb.status == "PAIRED" and awb.parcel_id == parcel.id and parcel.oversized_cargo
    # A second pairing is refused: the koli is no longer WAITING.
    assert await store.save_oversized_capture(
        waiting["id"], batch_id="oversized-b", crop_refs=("oversized-b/seq_1_top.png", "oversized-b/seq_1_side.png"), **options) is None
    assert await store.list_awbs("WAITING") == []
    assert await store.get_by_track("oversized-b", 1) is None


@pytest.mark.parametrize("status", ["PAIRED", "RESCAN", "REWAITING", "CANCELLED"])
async def test_processed_koli_cannot_become_oversized(app, store, monkeypatch, status):
    from app.awb import router as router_module
    from app.dedup.store import AwbRecord

    processed = AwbRecord(id=7, awb_number="MASTER", batch_id=None, status=status, parcel_id=None,
                          hawb_number="HOUSE", part=1, total=1)
    monkeypatch.setattr(router_module, "_find_qr_match", AsyncMock(return_value=processed))
    save = AsyncMock()
    monkeypatch.setattr(store, "save_oversized_capture", save)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        response = await _oversized(client, "HOUSE_1_1")
    assert response.status_code == 409
    save.assert_not_called()
    assert not _stored_files(app)


def test_large_phone_capture_is_finalized_under_obs_size_target(tmp_path):
    from app.photo_sync import is_final_png
    from app.pipeline import OVERSIZED_PHOTO_MAX_BYTES, _save_capture, phone_footer_scale

    image = np.random.default_rng(7).integers(0, 256, (1200, 1600, 4), dtype=np.uint8)
    image[:, :, 3] = 255
    path = tmp_path / "oversized-top.png"
    _save_capture(path, image, "top", footer_scale=phone_footer_scale(image), compress_oversized=True)
    data = path.read_bytes()
    assert len(data) <= OVERSIZED_PHOTO_MAX_BYTES
    assert is_final_png(data)
    assert cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR) is not None
