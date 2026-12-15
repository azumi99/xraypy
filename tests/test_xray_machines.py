from types import SimpleNamespace

import httpx
import pytest

from app.auth_store import AuthStore
from app.config import DedupConfig, Settings
from app.dedup.sqlite_store import SqliteStore
from app.main import create_app
from app.xray_machines import HostMachineDefaults


@pytest.mark.asyncio
async def test_hosts_using_same_account_select_independent_profiles(tmp_path):
    catalog_settings = Settings(
        _env_file=None, jwt_secret="a" * 32, bootstrap_password="test-password",
        dedup=DedupConfig(store="sqlite"), sqlite_path=str(tmp_path / "shared.sqlite"),
        crop_dir=tmp_path / "crops",
    )
    store = SqliteStore(catalog_settings)
    auth = AuthStore(catalog_settings, store)
    await store.initialize()
    await auth.initialize()

    def host(name):
        settings = catalog_settings.model_copy(update={"sqlite_path": str(tmp_path / f"{name}.sqlite")})
        app = create_app(settings)
        app.state.auth_store = auth
        app.state.store = store
        session = SimpleNamespace(running=False)

        async def start_session(*, machine):
            session.machine = machine
            session.running = True
            return name

        app.state.warehouse_runtimes = {
            "cas": SimpleNamespace(pipeline=SimpleNamespace(session=session, start_session=start_session)),
        }
        return app, session, httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="https://test")

    app_a, session_a, client_a = host("host-a")
    _, session_b, client_b = host("host-b")
    try:
        async with client_a, client_b:
            for client in (client_a, client_b):
                login = await client.post("/api/auth/web-login", json={
                    "email": "cas@paratekno.com", "password": "test-password",
                })
                assert login.json()["authenticated"]
            url = "/api/settings/xray-machines"
            default = (await client_a.get(url)).json()
            assert default["default_id"] == "DEFAULT"
            config = default["items"][0]["config"]
            assert default["items"][0]["name"] == "CAS-XRAY-01"
            assert default["next_name"] == "CAS-XRAY-02"
            assert (await client_a.post("/api/session/start?machine_id=DEFAULT")).status_code == 200
            assert session_a.machine["name"] == "CAS-XRAY-01"
            session_a.running = False

            machine_ids = []
            for index, direction in enumerate(("left_to_right", "right_to_left"), start=2):
                added = await client_a.post(url, json={
                    "name": "Manual",
                    "config": {**config, "captureDirection": direction},
                })
                assert added.status_code == 201
                assert added.json()["name"] == f"CAS-XRAY-{index:02d}"
                machine_ids.append(added.json()["machine_id"])
            edited = await client_a.put(url + "/DEFAULT", json={"name": "Manual", "config": config})
            assert edited.status_code == 200
            assert (await client_b.get("/api/settings/capture-direction")).json()["machine_name"] == "CAS-XRAY-01"
            assert (await client_b.put("/api/settings/capture-direction?direction=right_to_left")).status_code == 200
            device = await store.get_xray_machine("cas", "DEFAULT")
            assert device["name"] == "CAS-XRAY-01"

            machine_a, machine_b = machine_ids
            assert machine_a != machine_b
            edited = await client_b.put(url + f"/{machine_b}", json={"name": "Manual", "config": config})
            assert edited.status_code == 200
            assert (await store.get_xray_machine("cas", machine_b))["name"] == "CAS-XRAY-03"
            assert len((await client_b.get(url)).json()["items"]) == 3
            assert (await client_a.put(url + "/host-default", json={"machine_id": "CAS-99"})).status_code == 404
            for client, code in ((client_a, machine_a), (client_b, machine_b)):
                saved = await client.put(url + "/host-default", json={"machine_id": code})
                assert saved.json() == {"default_id": code}

            app_a.state.host_machine_defaults = HostMachineDefaults(app_a.state.settings.sqlite_path)
            for client, code, direction in (
                (client_a, machine_a, "left_to_right"), (client_b, machine_b, "right_to_left"),
            ):
                live = (await client.get("/api/settings/capture-direction")).json()
                assert (live["machine_id"], live["direction"]) == (code, direction)

            assert (await client_b.post(f"/api/session/start?machine_id={machine_a}")).status_code == 409
            assert (await client_a.post(f"/api/session/start?machine_id={machine_a}")).status_code == 200
            assert (await client_b.post("/api/session/start")).status_code == 200
            assert session_a.machine["machine_id"] == machine_a
            assert session_b.machine["config"].capture_direction == "right_to_left"
            assert (await client_a.put(url + "/host-default", json={"machine_id": machine_b})).status_code == 409

            other_login = await client_a.post("/api/auth/web-login", json={
                "email": "bgd@paratekno.com", "password": "test-password",
            })
            assert other_login.json()["authenticated"]
            assert (await client_a.get(url)).json()["default_id"] == "DEFAULT"
            assert (await client_a.post(url, json={"config": config})).json()["name"] == "BGD-XRAY-02"
            assert (await client_a.put(url + "/host-default", json={"machine_id": machine_a})).status_code == 404
    finally:
        auth.close()
        await store.close()


@pytest.mark.asyncio
async def test_builtin_device_primary_key_migrates_existing_sqlite(tmp_path):
    import sqlite3

    path = tmp_path / "legacy.sqlite"
    config = Settings(_env_file=None).xray_machine.model_dump_json(by_alias=True)
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE xray_device (warehouse TEXT PRIMARY KEY, config TEXT, device_name TEXT)")
        conn.execute("INSERT INTO xray_device VALUES ('cas', ?, NULL)", (config,))
        conn.execute("INSERT INTO xray_device VALUES ('bgd', ?, 'Smiths BGD')", (config,))
        conn.execute("""CREATE TABLE xray_machine_catalog (
            warehouse TEXT, machine_id TEXT, name TEXT, config TEXT, PRIMARY KEY (warehouse, machine_id)
        )""")
        conn.execute("INSERT INTO xray_machine_catalog VALUES ('cas', 'CAS-01', 'Mesin bawaan', ?)", (config,))

    store = SqliteStore(Settings(_env_file=None, sqlite_path=str(path)))
    try:
        await store.initialize()
        assert (await store.get_xray_machine("cas", "DEFAULT"))["name"] == "Mesin bawaan 2"
        assert (await store.get_xray_machine("bgd", "DEFAULT"))["name"] == "Smiths BGD"
        with sqlite3.connect(path) as conn:
            primary_key = {row[1]: row[5] for row in conn.execute("PRAGMA table_info(xray_device)") if row[5]}
            assert primary_key == {"device_name": 1}
        await store.save_xray_device("cas", config)
        assert (await store.get_xray_machine("cas", "DEFAULT"))["name"] == "Mesin bawaan 2"
        with pytest.raises(sqlite3.IntegrityError):
            await store.save_xray_device("cas", config, device_name="smiths bgd")
        await store.save_xray_device("cas", config, device_name="Smiths CAS")
        assert (await store.get_xray_machine("cas", "DEFAULT"))["name"] == "Smiths CAS"
    finally:
        await store.close()
