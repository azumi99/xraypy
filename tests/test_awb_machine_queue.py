"""Each X-ray machine pairs NEW parcels only from its own AWB queue."""

import os

import httpx
import numpy as np
import pytest
from fastapi import FastAPI

from app.awb.router import router
from app.awb.service import AwbService
from app.db import _active_dim, create_pool
from app.dedup.pg_store import PgVectorStore
from app.dedup.shape_filter import ShapeFeatures
from app.events import EventBus
from app.security import require_operator
from app.warehouse import warehouse_context
from app.xray_machines import LEGACY_MACHINE

CAPTURE = dict(embedding=np.ones(64, dtype=np.float32), model_name="stub", model_version="stub-v1",
               shape=ShapeFeatures(area=500, aspect_ratio=2, hu=[0] * 7), crop_ref=None,
               sim_score=None, require_awb=False)


async def _finalize(store, track_id, machine_id):
    _, awb = await store.finalize_new(batch_id=f"batch-{machine_id}", track_id=track_id,
                                      machine_id=machine_id, **CAPTURE)
    return awb


async def test_new_parcels_pair_only_from_their_machine_queue(store):
    a1 = await store.insert_awb("A-1", machine_id="MA")
    b1 = await store.insert_awb("B-1", machine_id="MB")
    a2 = await store.insert_awb("A-2", machine_id="MA")

    assert (await _finalize(store, 1, "MB")).id == b1.id
    assert (await _finalize(store, 2, "MA")).id == a1.id
    assert (await _finalize(store, 3, "MA")).id == a2.id
    # Machine B's queue is empty; machine A's entries are never taken.
    assert await _finalize(store, 4, "MB") is None


async def test_legacy_rows_without_machine_stay_pairable(store):
    legacy = await store.insert_awb("OLD-1")
    await store.insert_awb("B-1", machine_id="MB")
    assert legacy.machine_id is None
    assert (await _finalize(store, 1, "MA")).id == legacy.id
    assert await _finalize(store, 2, "MA") is None


async def test_review_promotion_pairs_from_the_capturing_machine(store):
    await store.insert_awb("A-1", machine_id="MA")
    b1 = await store.insert_awb("B-1", machine_id="MB")
    review = await store.insert_identity(
        batch_id="batch-MB", track_id=1, status="REVIEW", embedding=None, model_name="stub",
        model_version="stub-v1", shape=CAPTURE["shape"], crop_ref=None, review_reason="GRAY_ZONE",
        machine_id="MB",
    )
    _, awb = await store.promote_to_new(review.id, require_awb=False)
    assert awb.id == b1.id


async def test_rescan_requeue_moves_to_the_scanning_machine(store):
    awb = await store.insert_awb("A-1", machine_id="MA")
    paired = await _finalize(store, 1, "MA")
    assert paired.id == awb.id
    store_conn = store._connect()
    store_conn.execute("UPDATE awb SET status='RESCAN', rescan_requested_at='t1' WHERE id=?", (awb.id,))
    store_conn.commit()
    queued = await store.queue_awb_rescan(awb.id, "t1", "MB")
    assert queued.status == "REWAITING" and queued.machine_id == "MB"


async def test_postgres_pairing_respects_machine_queues(settings):
    dsn = os.environ.get("CV_DISPOSABLE_MACHINE_QUEUE_DSN")
    if not dsn:
        pytest.skip("requires an explicitly disposable, empty PostgreSQL database")
    settings.database_url = dsn
    pool = await create_pool(settings)  # applies migrations and registers the vector codec
    try:
        store = PgVectorStore(settings)
        store._pool = pool
        pg_capture = {**CAPTURE, "embedding": np.ones(_active_dim(settings), dtype=np.float32)}
        token = warehouse_context.set("cas")
        try:
            legacy = await store.insert_awb("OLD-1")
            a1 = await store.insert_awb("A-1", machine_id="MA")
            b1 = await store.insert_awb("B-1", machine_id="MB")
            assert (a1.machine_id, b1.machine_id) == ("MA", "MB")

            async def finalize(track_id, machine_id):
                return (await store.finalize_new(batch_id=f"pg-{machine_id}", track_id=track_id,
                                                 machine_id=machine_id, **pg_capture))[1]

            assert (await finalize(1, "MB")).id == legacy.id
            assert (await finalize(2, "MB")).id == b1.id
            assert await finalize(3, "MB") is None
            review = await store.insert_identity(
                batch_id="pg-MA", track_id=9, status="REVIEW", embedding=None, model_name="stub",
                model_version="stub-v1", shape=CAPTURE["shape"], crop_ref=None, review_reason="GRAY_ZONE",
                machine_id="MA",
            )
            assert (await store.promote_to_new(review.id, require_awb=False))[1].id == a1.id
            waiting = await store.list_awbs("WAITING")
            assert waiting == []
        finally:
            warehouse_context.reset(token)
    finally:
        await pool.close()


@pytest.fixture
def app(store, settings):
    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.dependency_overrides[require_operator] = lambda: None
    app.state.store = store
    app.state.awb = AwbService(settings, store)
    app.state.bus = EventBus()
    app.state.source_mgr = None
    app.state.pipeline = None
    app.state.settings = settings
    return app


def _client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test")


async def test_single_machine_warehouse_assigns_queue_automatically(app):
    async with _client(app) as client:
        machines = (await client.get("/api/awb/machines")).json()
        assert machines["required"] is False
        assert [item["machine_id"] for item in machines["items"]] == [LEGACY_MACHINE]
        created = (await client.post("/api/awb", json={"awb_number": "MAWB-1"})).json()
        assert created["machine_id"] == LEGACY_MACHINE


async def test_multi_machine_warehouse_requires_a_known_machine(app, store, settings):
    config = settings.xray_machine.model_dump_json(by_alias=True)
    assert await store.write_xray_machine("bgd", "M2", "BGD-XRAY-02", config, create=True)
    async with _client(app) as client:
        machines = (await client.get("/api/awb/machines")).json()
        assert machines["required"] is True
        assert [item["machine_id"] for item in machines["items"]] == [LEGACY_MACHINE, "M2"]

        missing = await client.post("/api/awb", json={"awb_number": "MAWB-1"})
        assert missing.status_code == 422 and "Pilih mesin" in missing.json()["detail"]
        unknown = await client.post("/api/awb", json={"awb_number": "MAWB-1", "machine_id": "NOPE"})
        assert unknown.status_code == 422

        first = (await client.post("/api/awb", json={"awb_number": "MAWB-1", "machine_id": "M2"})).json()
        second = (await client.post("/api/awb", json={"awb_number": "MAWB-2", "machine_id": LEGACY_MACHINE})).json()
        assert first["machine_id"] == "M2" and second["machine_id"] == LEGACY_MACHINE

        only_m2 = (await client.get("/api/awb/waiting", params={"machine": "M2"})).json()["items"]
        assert [item["id"] for item in only_m2] == [first["id"]]
        everything = (await client.get("/api/awb/waiting")).json()["items"]
        assert {item["id"] for item in everything} == {first["id"], second["id"]}
