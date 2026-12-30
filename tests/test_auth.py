import json
import asyncio
import sqlite3
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.auth_store import AuthStore, hash_password, verify_password
from app.config import DedupConfig, Settings
from app.dedup.sqlite_store import SqliteStore
from app.main import create_app


@pytest.fixture
def client(tmp_path):
    settings = Settings(_env_file=None, jwt_secret="a" * 32, bootstrap_password="admin123",
                        sqlite_path=str(tmp_path / "test.sqlite"), crop_dir=tmp_path / "crops",
                        dedup=DedupConfig(store="sqlite"), stream_token="legacy")
    app = create_app(settings)
    store = AuthStore(settings, None)
    asyncio.run(store.initialize())
    app.state.auth_store = store
    app.state.source_mgr = SimpleNamespace(push_screen=lambda view, data: None)
    app.state.warehouse_runtimes = {"cas": SimpleNamespace(source_mgr=app.state.source_mgr)}
    yield TestClient(app, base_url="https://testserver")
    store.close()


def test_provisioning_is_hashed_and_idempotent(client):
    store = client.app.state.auth_store
    user = asyncio.run(store.get("cas@paratekno.com"))
    assert user["password_hash"] != "admin123"
    assert verify_password("admin123", user["password_hash"])
    changed = hash_password("changed")
    store.sqlite.execute("UPDATE auth_users SET password_hash=? WHERE email=?", (changed, user["email"]))
    store.sqlite.commit()
    store.close()
    replacement = AuthStore(client.app.state.settings, None)
    asyncio.run(replacement.initialize())
    client.app.state.auth_store = replacement
    assert asyncio.run(replacement.get(user["email"]))["password_hash"] == changed
    replacement.close()
    assert sqlite3.connect(client.app.state.settings.sqlite_path).execute("SELECT count(*) FROM auth_users").fetchone()[0] == 2


def test_login_cookie_logout_and_websocket(client):
    assert client.get("/api/auth/session").json() == {"authenticated": False, "user": None}
    assert client.get("/api/session/state", headers={"x-operator-token": "legacy"}).status_code == 401
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("wss://testserver/ws/push/top?token=legacy"):
            pass
    assert client.post("/api/auth/login", json={"email": "cas@paratekno.com", "password": "bad"}).status_code == 401
    assert client.post("/api/auth/login", json={"email": "cas@paratekno.com", "password": "admin123"}, headers={"origin": "https://evil.test"}).status_code == 403
    response = client.post("/api/auth/login", json={"email": "cas@paratekno.com", "password": "admin123"})
    assert response.json() == {"authenticated": True, "user": {"email": "cas@paratekno.com", "access": "cas"}}
    assert all(v in response.headers["set-cookie"].lower() for v in ("httponly", "samesite=strict", "secure"))
    assert client.get("/api/auth/session").json() == response.json()
    assert client.get("/crops/legacy.jpg").status_code == 403
    assert client.get("/crops/cas/%2e%2e%2flegacy.jpg").status_code == 403
    with client.websocket_connect("wss://testserver/ws/push/top") as ws:
        ws.send_bytes(b"frame")
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("wss://testserver/ws/push/top", headers={"origin": "https://evil.test"}):
            pass
    token = client.cookies.get("cv_session")
    assert client.post("/api/auth/logout").json() == {"authenticated": False, "user": None}
    client.cookies.set("cv_session", token, domain="testserver.local", path="/")
    assert client.get("/api/session/state").status_code == 401
    # Logout wajib tetap berhasil dengan cookie kedaluwarsa/invalid — pengguna tidak boleh terjebak.
    client.cookies.set("cv_session", "garbage", domain="testserver.local", path="/")
    assert client.post("/api/auth/logout").json() == {"authenticated": False, "user": None}


def test_bad_token_and_bgd_access(client):
    client.cookies.set("cv_session", "invalid", domain="testserver.local", path="/")
    assert client.get("/api/auth/session").json()["authenticated"] is False
    result = client.post("/api/auth/login", json={"email": "bgd@paratekno.com", "password": "admin123"})
    assert result.json()["user"]["access"] == "bgd"
    assert client.get("/crops/cas/other.jpg").status_code == 403
    assert client.get("/crops/CAS/other.jpg").status_code == 403


def test_spa_assets_cannot_escape_ui_directory(client):
    response = client.get("/%2e%2e/%2e%2e/.env")
    assert response.status_code == 404


def test_session_refreshes_when_near_expiry_and_caps_at_three_months(client):
    import jwt as pyjwt
    import time as time_module
    from app.security import COOKIE, REFRESH_AFTER, SESSION_SECONDS, issue_session

    settings = client.app.state.settings
    user = {"email": "cas@paratekno.com", "access": "cas"}
    now = int(time_module.time())
    aging = pyjwt.encode({"sub": user["email"], "access": "cas", "iat": now - SESSION_SECONDS + 1000,
                          "exp": now + 1000, "jti": "aging-jti"}, settings.jwt_secret, algorithm="HS256")
    client.cookies.set(COOKIE, aging, domain="testserver.local", path="/")
    response = client.get("/api/auth/session")
    assert response.json()["authenticated"] is True
    fresh = client.cookies.get(COOKIE)
    assert fresh != aging
    claims = pyjwt.decode(fresh, settings.jwt_secret, algorithms=["HS256"])
    assert claims["jti"] != "aging-jti"
    assert claims["exp"] - claims["iat"] == SESSION_SECONDS
    assert SESSION_SECONDS == 90 * 24 * 60 * 60
    assert REFRESH_AFTER < SESSION_SECONDS
    client.cookies.set(COOKIE, aging, domain="testserver.local", path="/")
    assert client.get("/api/session/state").status_code == 401  # token lama sudah digulirkan


def test_fresh_session_is_not_rotated(client):
    import jwt as pyjwt
    from app.security import COOKIE

    client.post("/api/auth/login", json={"email": "cas@paratekno.com", "password": "admin123"})
    token = client.cookies.get(COOKIE)
    client.get("/api/auth/session")
    assert client.cookies.get(COOKIE) == token  # masih panjang umur, tidak digulirkan


def test_authenticated_warehouse_awb_isolation(tmp_path, monkeypatch):
    from tests.conftest import StubEmbedder
    import app.main as main
    import app.awb.router as awb_router

    manifest_dates = {"bgd": "2026-11-24T10:00:00", "cas": "2026-11-25T11:00:00"}

    async def manifest_lookup(warehouse, mawb, hawb):
        return {"status": "found", "data": {"warehouse": warehouse, "created_at": manifest_dates[warehouse]}}

    async def manifest_candidates(warehouse, hawb):
        return []

    monkeypatch.setattr(awb_router, "fetch_manifest", manifest_lookup)
    monkeypatch.setattr(awb_router, "mawb_candidates", manifest_candidates)

    monkeypatch.setattr(main, "create_embedder", lambda _: StubEmbedder())
    settings = Settings(_env_file=None, jwt_secret="a" * 32, bootstrap_password="admin123",
                        sqlite_path=str(tmp_path / "integrated.sqlite"), crop_dir=tmp_path / "crops",
                        dedup=DedupConfig(store="sqlite"), warehouse_bgd_cameras="0", warehouse_cas_cameras="1")
    with TestClient(create_app(settings)) as client:
        assert client.post("/api/awb/qr-check", json={"qr_code": "HOUSE_1_2"}).status_code == 401
        assert client.post("/api/auth/login", json={"email": "bgd@paratekno.com", "password": "admin123"}).status_code == 200
        assert client.get("/api/sources").json()["cameras"] == ["camera:0"]
        assert client.post("/api/sources", json={"view": "top", "kind": "camera:1"}).status_code == 403
        bgd = client.post("/api/awb", json={"awb_number": "BGD-TEST"}).json()
        manifest_data = client.get(f"/api/awb/{bgd['id']}/manifest?warehouse=cas").json()["data"]
        assert manifest_data == {"warehouse": "bgd", "created_at": manifest_dates["bgd"]}
        assert client.post("/api/auth/logout").status_code == 200
        assert client.post("/api/auth/login", json={"email": "cas@paratekno.com", "password": "admin123"}).status_code == 200
        assert client.get("/api/sources").json()["cameras"] == ["camera:1"]
        assert client.post("/api/sources", json={"view": "top", "kind": "camera:0"}).status_code == 403
        assert client.get("/api/awb").json()["items"] == []
        assert client.get(f"/api/awb/{bgd['id']}").status_code == 404
        assert client.get(f"/api/awb/{bgd['id']}/manifest").status_code == 404
        cas = client.post("/api/awb", json={"awb_number": "CAS-TEST"}).json()
        manifest_data = client.get(f"/api/awb/{cas['id']}/manifest?warehouse=bgd").json()["data"]
        assert manifest_data == {"warehouse": "cas", "created_at": manifest_dates["cas"]}
        assert [item["awb_number"] for item in client.get("/api/awb").json()["items"]] == ["CAS-TEST"]
        assert client.post("/api/auth/logout").status_code == 200
        assert client.post("/api/auth/login", json={"email": "bgd@paratekno.com", "password": "admin123"}).status_code == 200
        assert client.get(f"/api/awb/{cas['id']}").status_code == 404
        assert [item["awb_number"] for item in client.get("/api/awb").json()["items"]] == ["BGD-TEST"]
        assert client.post("/api/session/start").status_code == 200
        client.post("/api/auth/logout")
        client.post("/api/auth/login", json={"email": "cas@paratekno.com", "password": "admin123"})
        assert client.get("/api/session/state").json()["running"] is False
        assert client.post("/api/session/start").status_code == 200
        client.post("/api/auth/logout")
        client.post("/api/auth/login", json={"email": "bgd@paratekno.com", "password": "admin123"})
        assert client.get("/api/session/state").json()["running"] is True
        assert client.post("/api/session/stop").status_code == 200

        # Label fallback must use the authenticated warehouse, not the query parameter.
        from app.warehouse import warehouse_context

        for site in ("bgd", "cas"):
            token = warehouse_context.set(site)
            try:
                asyncio.run(client.app.state.store.import_labels([
                    (f"MASTER-{site}", 2, "SHARED_HOUSE", 2, 1, None, None, None),
                ]))
            finally:
                warehouse_context.reset(token)
        scanned = {}
        for site in ("bgd", "cas"):
            client.post("/api/auth/logout")
            client.post("/api/auth/login", json={"email": f"{site}@paratekno.com", "password": "admin123"})
            check = client.post("/api/awb/qr-check?warehouse=other", json={"qr_code": "SHARED_HOUSE_1_2"})
            assert check.status_code == 200
            assert check.json()["mawb"] == f"MASTER-{site}" and check.json()["existing"] is False
            proof = check.json()["proof_token"]
            if site == "cas":
                rejected = client.post("/api/awb", json={"qr_code": "SHARED_HOUSE_1_2", "proof_token": bgd_proof})
                assert rejected.status_code == 422
            else:
                bgd_proof = proof
            response = client.post("/api/awb?warehouse=other", json={"qr_code": "SHARED_HOUSE_1_2", "proof_token": proof})
            assert response.status_code == 200
            scanned[site] = response.json()
            assert (scanned[site]["awb_number"], scanned[site]["part"], scanned[site]["total"]) == (f"MASTER-{site}", 1, 2)
            check = client.post("/api/awb/qr-check?warehouse=other", json={"qr_code": "SHARED_HOUSE_1_2"})
            assert check.json()["awb"]["id"] == scanned[site]["id"]
        assert scanned["bgd"]["id"] != scanned["cas"]["id"]
        assert client.get(f"/api/awb/{scanned['bgd']['id']}").status_code == 404
        client.post("/api/auth/logout")
        client.post("/api/auth/login", json={"email": "cas@paratekno.com", "password": "admin123"})
        assert client.get("/api/session/state").json()["running"] is True
        assert client.post("/api/session/stop").status_code == 200


def test_web_login_validates_turnstile(client, monkeypatch):
    from unittest.mock import AsyncMock

    settings = client.app.state.settings
    settings.turnstile_site_key = "site-key"
    settings.turnstile_secret_key = "secret-key"
    response = client.get("/api/auth/captcha")
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"site_key": "site-key"}

    body = {"email": "cas@paratekno.com", "password": "admin123"}
    assert client.post("/api/auth/web-login", json=body).status_code == 422
    result = {"success": False}
    verify = AsyncMock(return_value=SimpleNamespace(raise_for_status=lambda: None, json=lambda: result))
    context = AsyncMock()
    context.__aenter__.return_value = SimpleNamespace(post=verify)
    monkeypatch.setattr("app.main.httpx.AsyncClient", lambda **kwargs: context)
    assert client.post("/api/auth/web-login", json={**body, "captcha_token": "test"}).status_code == 422
    result.update(success=True, action="web_login")
    assert client.post("/api/auth/web-login", json={**body, "captcha_token": "test"}).status_code == 200


@pytest.mark.parametrize("warehouse", ["bgd", "cas"])
def test_bc_account_has_warehouse_scoped_label_access(client, warehouse):
    from io import BytesIO

    from openpyxl import Workbook

    settings = client.app.state.settings
    setattr(settings, f"bc_{warehouse}_password", "test-bc-password")
    store = AuthStore(settings, None)
    asyncio.run(store.initialize())
    store.close()
    login = client.post("/api/auth/web-login", json={
        "email": f"bc-{warehouse}@paratekno.com", "password": "test-bc-password",
    })
    assert login.status_code == 200
    assert client.get("/api/auth/session").json()["user"]["role"] == "bc"
    assert client.get("/api/auth/session").json()["user"]["access"] == warehouse
    assert client.delete("/api/awb/1?force=true").status_code == 403
    assert client.post("/api/session/start").status_code == 403
    assert client.get("/api/settings/tunnels").status_code == 403
    assert client.get(f"/{warehouse}/settings", follow_redirects=False).status_code == 200
    assert client.get("/api/auth/mfa").json() == {"enabled": False}
    assert client.post("/api/auth/mfa/setup", json={"current_password": "test-bc-password"}).status_code == 200
    assert client.post("/api/auth/credentials", json={"current_password": "test-bc-password"}).status_code == 400
    from app.warehouse import current_warehouse

    async def list_labels():
        assert current_warehouse() == warehouse
        return [{"hawb": "H1"}]

    async def import_labels(rows, pjt_code=None, *, metadata=None):
        assert current_warehouse() == warehouse
        assert len(rows) == 1
        return {"imported": 1}

    async def delete_labels(ids):
        assert current_warehouse() == warehouse and ids == [1]
        return 1

    async def awb_table_page(**options):
        assert current_warehouse() == warehouse
        return [], 0, 0

    async def awb_table_suggestions(field, query):
        assert current_warehouse() == warehouse
        return ["H1"]

    async def get_awb(awb_id):
        assert current_warehouse() == warehouse and awb_id == 1
        return None

    client.app.state.store = SimpleNamespace(
        list_labels=list_labels, import_labels=import_labels, delete_labels=delete_labels,
        awb_table_page=awb_table_page, awb_table_suggestions=awb_table_suggestions, get_awb=get_awb,
    )
    assert client.post("/api/awb/1/rescan", json={"reason": "Citra kabur", "priority": "Normal"}).status_code == 404
    assert client.get("/api/awb/table").json() == {"items": [], "record_count": 0, "row_count": 0}
    assert client.get("/api/awb/table-suggestions?field=hawb").json() == ["H1"]
    for page in ("matrix", "labels", "labels/guide"):
        assert client.get(f"/{warehouse}/{page}", follow_redirects=False).status_code == 200
    assert client.get("/api/labels").json() == [{"hawb": "H1"}]
    assert client.post("/api/awb/matrix/export", json={"format": "xlsx", "rows": []}).status_code == 200
    assert client.get("/api/labels/template").status_code == 200
    workbook = Workbook()
    workbook.active.append(["Mawb", "Pcs_mawb", "Hawb", "Pcs_hawb", "Airlines_name", "FlightNo", "Route"])
    workbook.active.append(["123-12345678", 1, "H1", 1, "Airline", "123", "CGK"])
    with BytesIO() as output:
        workbook.save(output)
        assert client.post("/api/labels/import", files={"file": ("labels.xlsx", output.getvalue())}).json() == {"imported": 1}
    workbook.close()
    assert client.post("/api/labels/delete-many", json={"ids": [1]}).json() == {"deleted": 1}
    assert client.get(f"/{warehouse}/live", follow_redirects=False).status_code == 200
    assert client.post("/api/sources", json={"view": "top", "kind": "synthetic"}).status_code == 403
    assert client.post("/api/session/stop").status_code == 403
    opposite_crop = "/crops/other.png" if warehouse == "cas" else "/crops/cas/other.png"
    assert client.get(opposite_crop).status_code == 403
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("wss://testserver/ws/push/top"):
            pass


@pytest.mark.parametrize("warehouse", ["bgd", "cas"])
def test_label_print_role_is_web_only_and_can_list_labels(client, warehouse, tmp_path):
    settings = client.app.state.settings
    setattr(settings, f"label_print_{warehouse}_password", "test-label-password")
    store = AuthStore(settings, None)
    asyncio.run(store.initialize())
    store.close()

    credentials = {"email": f"label-print-{warehouse}@paratekno.com", "password": "test-label-password"}
    assert client.post("/api/auth/login", json=credentials).status_code == 403
    assert client.post("/api/auth/web-login", json=credentials).json()["user"]["role"] == "label_print"

    label_store = SqliteStore(settings, tmp_path / "labels.sqlite")
    asyncio.run(label_store.initialize())
    client.app.state.store = label_store
    from app.warehouse import warehouse_context
    from tests.test_labels import workbook_bytes

    email = credentials["email"]
    assert client.get("/api/labels").json() == []
    assert client.post("/api/labels/import").status_code == 403
    assert client.post("/api/labels/delete-many", json={"ids": [1]}).status_code == 403
    assert asyncio.run(client.app.state.auth_store.update_user(
        email, warehouse, "label_print", True, None, "PJT-A"
    ))
    assert client.post("/api/auth/web-login", json=credentials).json()["user"]["pjt_code"] == "PJT-A"
    assert client.get("/api/auth/session").json()["user"]["pjt_code"] == "PJT-A"
    for site in ("cas", "bgd"):
        token = warehouse_context.set(site)
        try:
            asyncio.run(label_store.import_labels(
                [(site, 1, "H1", 1, 1, "", "", "")], "PJT-A"
            ))
            asyncio.run(label_store.import_labels(
                [(site, 1, "H2", 1, 1, "", "", "")], "PJT-B"
            ))
            asyncio.run(label_store.import_labels(
                [(site, 1, "H3", 1, 1, "", "", "")]
            ))
        finally:
            warehouse_context.reset(token)
    operator = TestClient(client.app, base_url="https://testserver")
    try:
        assert operator.post("/api/auth/web-login", json={
            "email": f"{warehouse}@paratekno.com", "password": settings.bootstrap_password,
        }).status_code == 200
        assert operator.get("/api/labels/pjt-codes").json() == ["PJT-A"]
        files = {"file": ("labels.xlsx", workbook_bytes(pcs=1))}
        assert operator.post("/api/labels/import", data={"pjt_code": "PJT-B"}, files=files).status_code == 422
        assert operator.post("/api/labels/import", data={"pjt_code": "pjt-a"}, files=files).status_code == 200
    finally:
        operator.close()
    template = client.get("/api/labels/template")
    assert template.status_code == 200
    from app.labels import parse_workbook
    assert parse_workbook(template.content) == [
        ("273-07001551", 8, "WFCGK61108", 8, part, "Garuda Indonesia", "SZX", "SZX-CGK")
        for part in range(1, 9)
    ]
    files = {"file": ("labels.xlsx", workbook_bytes(pcs=1, mawb="PJT-MAWB"))}
    assert client.post("/api/labels/import", data={"pjt_code": "PJT-B"}, files=files).status_code == 403
    assert client.post("/api/labels/import", files=files).json()["imported"] == 1
    for hawb in ("H2", "H3"):
        files = {"file": ("labels.xlsx", workbook_bytes(pcs=1, mawb=warehouse, hawb=hawb))}
        assert client.post("/api/labels/import", files=files).json()["imported"] == 1
        assert client.post("/api/labels/import", files=files).json()["updated"] == 1
    result = client.get("/api/labels?pjt_code=PJT-B").json()
    token = warehouse_context.set(warehouse)
    try:
        all_labels = asyncio.run(label_store.list_labels())
    finally:
        warehouse_context.reset(token)
    assert {(row["pjt_code"], row["hawb"]) for row in all_labels if row["mawb"] == warehouse} == {
        ("PJT-A", "H1"), ("PJT-A", "H2"), ("PJT-A", "H3"), ("PJT-B", "H2"), (None, "H3"),
    }
    assert {(row["mawb"], row["hawb"]) for row in result} == {
        (warehouse, "H1"), (warehouse, "H2"), (warehouse, "H3"), ("M1", "H1"), ("PJT-MAWB", "H1"),
    }
    assert client.get("/api/awb").status_code == 403
    own_id = next(row["id"] for row in result if row["mawb"] == "PJT-MAWB")
    foreign_ids = {row["id"] for row in all_labels if row["pjt_code"] != "PJT-A"}
    assert client.post("/api/labels/delete-many", json={"ids": [own_id, *foreign_ids]}).json() == {"deleted": 1}
    assert own_id not in {row["id"] for row in client.get("/api/labels").json()}
    token = warehouse_context.set(warehouse)
    try:
        assert foreign_ids <= {row["id"] for row in asyncio.run(label_store.list_labels())}
    finally:
        warehouse_context.reset(token)
        asyncio.run(label_store.close())
    assert client.get("/dashboard", follow_redirects=False).headers["location"] == f"/{warehouse}/labels"
    assert client.get(f"/{warehouse}/labels/guide", follow_redirects=False).status_code == 200
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("wss://testserver/ws/stream"):
            pass


def test_global_admin_manages_users_and_invalidates_previous_sessions(client):
    settings = client.app.state.settings
    settings.admin_email = "developer@example.com"
    settings.admin_password = "developer-test-password"
    asyncio.run(client.app.state.auth_store.initialize())
    credentials = {"email": settings.admin_email, "password": settings.admin_password}
    assert client.post("/api/auth/login", json=credentials).status_code == 403
    assert client.post("/api/auth/web-login", json=credentials).json()["user"]["role"] == "admin"
    assert client.post("/api/awb", json={}).status_code == 403
    assert client.get("/dashboard", follow_redirects=False).headers["location"] == "/users"
    assert client.get("/bgd/users", follow_redirects=False).headers["location"] == "/users"
    assert client.get("/cas/clearance-import-history", follow_redirects=False).headers["location"] == "/clearance-import-history"
    assert client.get("/users", follow_redirects=False).status_code == 200
    assert client.get("/clearance-import-history", follow_redirects=False).status_code == 200
    email = "new.operator@example.com"
    password = "initial-test-password"
    account = {"email": email, "password": password, "role": "operator", "access": "cas"}
    assert client.post("/api/users", json=account).status_code == 201
    assert client.post("/api/users", json=account).status_code == 409
    listed = client.get("/api/users").json()
    assert {"email": email, "role": "operator", "access": "cas", "active": True} in listed
    assert all("password_hash" not in user for user in listed)
    operator = TestClient(client.app, base_url="https://testserver")
    assert operator.post("/api/auth/login", json={"email": email, "password": password}).status_code == 200
    assert operator.get("/api/users").status_code == 403
    assert operator.get("/clearance-import-history", follow_redirects=False).headers["location"] == "/cas/dashboard"
    updated = {"role": "label_print", "access": "bgd", "active": True,
               "password": "updated-test-password", "pjt_code": "PJT-A"}
    assert client.put(f"/api/users/{email}", json=updated).status_code == 200
    assert operator.get("/api/auth/session").json()["authenticated"] is False
    assert operator.post("/api/auth/login", json={"email": email, "password": password}).status_code == 401
    assert operator.post("/api/auth/login", json={"email": email, "password": updated["password"]}).status_code == 403
    assert operator.post("/api/auth/web-login", json={"email": email, "password": updated["password"]}).json()["user"]["access"] == "bgd"
    assert client.put(f"/api/users/{email}", json={**updated, "menu_access": ["/users"]}).status_code == 422
    assert client.put(f"/api/users/{email}", json={**updated, "menu_access": ["/clearance-type"]}).json()["menu_access"] == ["/clearance-type"]
    assert operator.get("/api/auth/session").json()["authenticated"] is False
    login = {"email": email, "password": updated["password"]}
    assert operator.post("/api/auth/web-login", json=login).json()["user"]["menu_access"] == ["/clearance-type"]
    assert operator.get("/bgd/labels/guide", follow_redirects=False).headers["location"] == "/bgd/clearance-type"
    assert operator.get("/bgd/clearance-type", follow_redirects=False).status_code == 200
    assert operator.get("/api/labels/template").status_code == 403

    assert client.put(f"/api/users/{email}", json={**updated, "menu_access": []}).json()["menu_access"] == []
    assert operator.post("/api/auth/web-login", json=login).json()["user"]["menu_access"] == []
    assert operator.get("/bgd/clearance-type", follow_redirects=False).headers["location"] == "/bgd/no-access"
    assert operator.get("/bgd/no-access", follow_redirects=False).status_code == 200
    assert operator.get("/api/clearance-types").status_code == 403

    granted = {**updated, "menu_access": ["/labels", "/awb", "/matrix"]}
    assert client.put(f"/api/users/{email}", json=granted).json()["menu_access"] == ["/awb", "/matrix", "/labels"]
    assert operator.post("/api/auth/web-login", json=login).status_code == 200
    assert operator.get("/bgd/awb", follow_redirects=False).status_code == 200
    assert operator.post("/api/awb/matrix/export", json={"format": "xlsx", "rows": []}).status_code == 200
    assert operator.delete("/api/awb/1?force=true").status_code == 403
    assert operator.get("/api/clearance-types").status_code == 403
    assert client.put(f"/api/users/{email}", json={**updated, "menu_access": ["/settings"]}).json()["menu_access"] == ["/settings"]

    assert "menu_access" not in client.put(f"/api/users/{email}", json={**updated, "menu_access": None}).json()
    assert operator.post("/api/auth/web-login", json=login).status_code == 200
    assert operator.get("/api/labels/template").status_code == 200
    assert client.put(f"/api/users/{email}", json={**updated, "active": False}).status_code == 200
    assert operator.get("/api/auth/session").json()["authenticated"] is False
    operator.close()
    assert client.put(f"/api/users/{settings.admin_email}", json=updated).status_code == 404


def test_login_limit_shared_by_web_and_mobile(client, monkeypatch):
    from app import login_rate_limit

    now = 1_000
    monkeypatch.setattr(login_rate_limit, "monotonic", lambda: now)
    for index in range(login_rate_limit.LoginRateLimiter.ACCOUNT_LIMIT):
        path = "/api/auth/login" if index % 2 == 0 else "/api/auth/web-login"
        assert client.post(path, json={"email": "unknown@example.com", "password": "wrong"}).status_code == 401

    for path in ("/api/auth/login", "/api/auth/web-login"):
        blocked = client.post(path, json={"email": " UNKNOWN@example.com ", "password": "wrong"})
        assert blocked.status_code == 429
        assert blocked.headers["Retry-After"] == "300"

    now += 300
    assert client.post("/api/auth/login", json={"email": "unknown@example.com", "password": "wrong"}).status_code == 401


def test_login_ip_limit_blocks_multiple_accounts(client):
    from app.login_rate_limit import LoginRateLimiter

    for index in range(LoginRateLimiter.IP_LIMIT):
        assert client.post("/api/auth/login", json={"email": f"missing{index}@example.com", "password": "wrong"}).status_code == 401
    blocked = client.post("/api/auth/web-login", json={"email": "bgd@paratekno.com", "password": "admin123"})
    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) > 0


def test_general_label_print_scopes_data_and_imports_to_the_uploader(client, tmp_path):
    from io import BytesIO

    from openpyxl import Workbook

    store = SqliteStore(client.app.state.settings, tmp_path / "general-print.sqlite")
    asyncio.run(store.initialize())
    client.app.state.store = store
    auth = client.app.state.auth_store
    password = "general-test-password"
    for account in ("one", "two"):
        assert asyncio.run(auth.create_user(f"{account}@example.com", "cas", "general_label_print", password))

    def login(account):
        response = client.post("/api/auth/web-login", json={"email": f"{account}@example.com", "password": password})
        assert response.status_code == 200
        assert response.json()["user"]["role"] == "general_label_print"

    def upload(path, headers, *rows):
        workbook = Workbook()
        workbook.active.append(headers)
        for row in rows:
            workbook.active.append(row)
        with BytesIO() as contents:
            workbook.save(contents)
            return client.post(f"{path}/import", files={"file": ("import.xlsx", contents.getvalue())})

    aju = "/api/clearance-types"
    labels = "/api/labels"
    aju_headers = ("MAWB", "HAWB", "Clearance Type", "Kode PJT")
    label_headers = ("MAWB", "HAWB", "Pcs_hawb", "Kode PJT")
    try:
        login("one")
        assert client.get("/api/awb").status_code == 403
        assert client.get("/cas/settings", follow_redirects=False).status_code == 200
        assert client.get("/api/auth/mfa").status_code == 200
        assert client.get("/api/settings/tunnels").status_code == 403
        assert client.post("/api/auth/credentials", json={
            "email": "other@example.com", "current_password": password,
        }).status_code == 403
        assert client.get("/crops/cas/example.jpg").status_code == 403
        for blocked in ("CN1", "CN5", "cn 10", "on-dutty"):
            result = upload(aju, aju_headers, ("M", "HA", "BC23", "SAL"), ("M", "HB", blocked, "ANEKS"))
            assert result.status_code == 400 and "Baris 3" in result.json()["detail"]
        assert client.get(aju).json() == []
        result = upload(aju, aju_headers, ("M", "HA", "BC23", "sal"), ("M", "HB", "BC23", "aneks"))
        assert result.status_code == 200
        first_import = result.json()["id"]
        result = upload(labels, label_headers, ("M", "HA", 2, "sal"), ("M", "HB", 1, "aneks"))
        assert result.status_code == 200 and result.json()["imported"] == 3
        first_labels = client.get(labels).json()
        assert {row["pjt_code"] for row in first_labels} == {"SAL", "ANEKS"}
        assert {row["pjt_code"] for row in client.get(aju).json()} == {"SAL", "ANEKS"}

        login("two")
        assert client.get(aju).json() == client.get(labels).json() == []
        assert client.get(f"{aju}/import-history").json()["items"] == []
        assert client.get(f"{aju}/import-history/{first_import}").json()["upload"] is None
        assert client.get(f"{labels}/import-history").json()["items"] == []
        assert upload(aju, aju_headers, ("M", "HA", "BC23", "ANEKS")).status_code == 409
        assert upload(labels, label_headers, ("M", "HA", 1, "SAL")).status_code == 409
        assert client.post(f"{labels}/delete-many", json={"ids": [row["id"] for row in first_labels]}).json() == {"deleted": 0}
        assert client.post(f"{aju}/delete", json={"mawb": "M", "hawb": "HA"}).status_code == 404
        assert upload(aju, aju_headers, ("M", "HC", "BC23", "SAL")).status_code == 200
        login("one")
        assert {row["hawb"] for row in client.get(aju).json()} == {"HA", "HB"}
        assert client.get(labels).json() == first_labels
        assert client.post("/api/auth/credentials", json={
            "current_password": password, "new_password": "new-general-test-password",
        }).status_code == 200
        assert client.get(labels).json() == first_labels
    finally:
        asyncio.run(store.close())


def test_clearance_import_rejects_duplicate_cn1_aju(client, tmp_path):
    from io import BytesIO

    from openpyxl import Workbook

    store = SqliteStore(client.app.state.settings, tmp_path / "cn1.sqlite")
    asyncio.run(store.initialize())
    client.app.state.store = store
    path = "/api/clearance-types"

    def login(warehouse):
        assert client.post("/api/auth/login", json={
            "email": f"{warehouse}@paratekno.com", "password": "admin123",
        }).status_code == 200

    def upload(*rows):
        workbook = Workbook()
        workbook.active.append(("MAWB", "HAWB", "Clearance Type", "Nomor AJU"))
        for row in rows:
            workbook.active.append(row)
        with BytesIO() as output:
            workbook.save(output)
            return client.post(f"{path}/import", files={"file": ("aju.xlsx", output.getvalue())})

    try:
        login("cas")
        rejected = upload(("M1", "H1", "CN1", "000123"), ("M2", "H2", " cn1 ", "000123"))
        assert rejected.status_code == 409
        assert "baris 2 dan 3" in rejected.json()["detail"]
        assert client.get(path).json() == []

        assert upload(("M1", "H1", "CN1", "000123"), ("M2", "H2", "CN2", "000123")).status_code == 200
        assert upload(("M1", "H1", "CN1", "000123")).json()["unchanged"] == 1
        rejected = upload(("M2", "H2", "CN1", None), ("M3", "H3", "CN2", "000567"))
        assert rejected.status_code == 409
        assert "000123 sudah dipakai" in rejected.json()["detail"]
        import_id = rejected.headers["X-Import-ID"]
        history = client.get(f"{path}/import-history", params={"status": "rejected"}).json()["items"]
        assert next(item for item in history if item["id"] == import_id)["status"] == "rejected"
        assert [(row["hawb"], row["clearance_type"]) for row in client.get(path).json()] == [
            ("H1", "CN1"), ("H2", "CN2"),
        ]

        # Moving a number to another record is valid once its previous owner changes type.
        assert upload(("M2", "H2", "CN1", None), ("M1", "H1", "CN2", None)).json()["updated"] == 2
        login("bgd")
        assert upload(("M4", "H4", "CN1", "000123")).status_code == 200
    finally:
        asyncio.run(store.close())


def test_clearance_type_import_updates_only_the_current_warehouse(client, tmp_path, monkeypatch):
    from app.awb import manifest
    from app.awb.service import AwbService
    from app.warehouse import warehouse_context
    from datetime import datetime
    from io import BytesIO

    from openpyxl import Workbook, load_workbook

    full_header = ("MAWB", "Tgl AWB", "HAWB", "Nomor AJU", "Clearance Type", "Kode PJT")

    def workbook(rows, columns=("mawb", "hawb", "clearance_type")):
        output = BytesIO()
        sheet = Workbook()
        sheet.active.append(columns)
        for row in rows:
            sheet.active.append(row)
        sheet.save(output)
        return {"file": ("clearance.xlsx", output.getvalue())}

    def login(warehouse):
        assert client.post("/api/auth/login", json={
            "email": f"{warehouse}@paratekno.com", "password": "admin123",
        }).status_code == 200

    settings = client.app.state.settings
    store = SqliteStore(settings, tmp_path / "clearance.sqlite")
    asyncio.run(store.initialize())
    client.app.state.store = store
    path = "/api/clearance-types"
    try:
        assert client.get(path).status_code == 401
        login("cas")
        template = client.get(f"{path}/template")
        assert template.status_code == 200
        with BytesIO(template.content) as content:
            header = load_workbook(content, read_only=True)
            assert next(header.active.values) == full_header
            assert all(not any(row) for row in list(header.active.values)[1:])
            assert header.sheetnames == ["Clearance Type", "Contoh"]
            example_header, example, *_ = list(header["Contoh"].values)
            assert example_header == full_header
            assert example[1] == datetime(2026, 11, 30)
            assert example[3] == "000000000000000000000000000001"
            header.close()
        assert client.post(f"{path}/import", files={"file": ("template.xlsx", template.content)}).status_code == 400
        agent = "Mozilla/5.0 (Windows NT 10.0) Chrome/131.0.0.0 Safari/537.36"
        result = client.post(f"{path}/import", files=workbook([("M1", "H1", "A")]),
                             headers={"user-agent": agent, "x-forwarded-for": "203.0.113.10"}).json()
        assert result["saved"] == result["inserted"] == 1
        assert result["updated"] == result["unchanged"] == result["duplicates"] == 0
        history = f"{path}/import-history"
        items = client.get(history).json()["items"]
        saved, rejected = items
        assert (saved["id"], saved["uploader_email"], saved["filename"]) == (
            result["id"], "cas@paratekno.com", "clearance.xlsx",
        )
        assert len(saved["sha256"]) == 64
        assert (saved["browser"], saved["device"], saved["user_agent"]) == ("Chrome 131.0.0.0", "Windows", agent)
        assert saved["client_ip"] != "203.0.113.10"
        assert rejected["status"] == "rejected" and rejected["inserted"] == 0
        assert client.get(history, params={"filename": "TEMPLATE", "status": "rejected"}).json()["total"] == 1
        assert client.get(history, params={"status": "saved", "warehouse": "bgd"}).json()["total"] == 0
        details = client.get(f"{history}/{saved['id']}").json()["items"]
        assert [(row["row_number"], row["action"]) for row in details] == [(2, "inserted")]
        login("bgd")
        assert client.get(path).json() == []
        assert client.post(f"{path}/import", files=workbook(
            [("M1", datetime(2026, 11, 10), "H1", "00123", "B", "PJT-A")], full_header,
        )).status_code == 200
        assert client.get(f"{history}/{saved['id']}").json()["total"] == 0
        updated = client.post(f"{path}/import", files=workbook([("M1", "H1", "A"), ("M1", "H1", "C")])).json()
        assert updated["updated"] == updated["duplicates"] == 1
        details = client.get(f"{history}/{updated['id']}").json()["items"]
        assert [(row["row_number"], row["action"]) for row in details] == [(2, "duplicate"), (3, "updated")]
        before, after = (json.loads(details[1][key]) for key in ("before_data", "after_data"))
        assert before["clearance_type"] == "B" and after["clearance_type"] == "C"
        assert before["nomor_aju"] == after["nomor_aju"] == "00123"
        unchanged = client.post(f"{path}/import", files=workbook([("M1", "H1", "C")])).json()
        assert unchanged["unchanged"] == 1
        admin_history = "/api/users/clearance-import-history"
        label_history = "/api/users/label-import-history"
        from tests.test_labels import workbook_bytes
        label_result = client.post("/api/labels/import", files={"file": ("label.xlsx", workbook_bytes())}).json()
        label_id = label_result["id"]
        assert label_result["imported"] == 2
        detail_path = f"/clearance-import-history/detail/{saved['id']}"
        assert client.get(admin_history).status_code == 403
        assert client.get(label_history).status_code == 403
        assert client.get(f"{admin_history}/{saved['id']}").status_code == 403
        assert client.get(detail_path, follow_redirects=False).headers["location"] == "/bgd/dashboard"
        settings.admin_email = "developer@example.com"
        settings.admin_password = "developer-test-password"
        asyncio.run(client.app.state.auth_store.initialize())
        admin = TestClient(client.app, base_url="https://testserver")
        try:
            assert admin.post("/api/auth/web-login", json={
                "email": settings.admin_email, "password": settings.admin_password,
            }).status_code == 200
            global_items = admin.get(admin_history).json()["items"]
            assert {row["warehouse"] for row in global_items} == {"cas", "bgd"}
            assert {row["uploader_email"] for row in global_items} == {"cas@paratekno.com", "bgd@paratekno.com"}
            filtered = admin.get(admin_history, params={
                "warehouse": "bgd", "uploader_email": "BGD@", "filename": "clearance", "status": "saved",
            }).json()
            assert filtered["total"] == 3
            assert all(row["warehouse"] == "bgd" and row["status"] == "saved" for row in filtered["items"])
            assert admin.get(admin_history, params={"status": "invalid"}).status_code == 422
            global_details = admin.get(f"{admin_history}/{saved['id']}").json()["items"]
            assert [(row["row_number"], row["action"]) for row in global_details] == [(2, "inserted")]
            assert admin.get(f"{admin_history}/{saved['id']}").json()["upload"]["filename"] == "clearance.xlsx"
            assert admin.get(f"{admin_history}/missing").status_code == 404
            label_items = admin.get(label_history).json()["items"]
            assert [row["id"] for row in label_items] == [label_id]
            assert admin.get(f"{admin_history}/{label_id}").status_code == 404
            assert admin.get(f"/label-import-history/detail/{label_id}", follow_redirects=False).status_code == 200
            assert admin.get(detail_path, follow_redirects=False).status_code == 200
            assert admin.get(f"/cas{detail_path}", follow_redirects=False).headers["location"] == detail_path
        finally:
            admin.close()
        assert client.post(f"{path}/import", files=workbook([("M2", "H2", "A"), ("M3", "H3", "")])).status_code == 400
        assert client.get(path).json() == [{
            "mawb": "M1", "tglawb": "2026-11-10", "hawb": "H1", "nomor_aju": "00123",
            "clearance_type": "C", "pjt_code": "PJT-A",
        }]
        login("cas")
        assert client.get(path).json() == [{
            "mawb": "M1", "tglawb": None, "hawb": "H1", "nomor_aju": None,
            "clearance_type": "A", "pjt_code": None,
        }]
        client.app.state.awb = AwbService(settings, store)
        assert client.post(f"{path}/import", files=workbook([
            ("DIFFERENT-MAWB", None, "H1", None, "A", "PJT-CAS"),
            ("UNRELATED-MAWB", None, "H2", None, "B", "PJT-OTHER"),
        ], full_header)).status_code == 200
        token = warehouse_context.set("cas")
        try:
            asyncio.run(store.insert_awb("DIFFERENT-MAWB", hawb_number="H1"))
        finally:
            warehouse_context.reset(token)
        awbs = client.get("/api/awb?include_clearance=true").json()["items"]
        assert awbs[0]["clearance_types"] == ["A"]
        assert awbs[0]["pjt_code"] == "PJT-CAS"
        token = warehouse_context.set("cas")
        try:
            asyncio.run(store.insert_awb("OTHER-MAWB", hawb_number="H2"))
            latest = asyncio.run(store.insert_awb("DIFFERENT-MAWB", hawb_number="H1"))
        finally:
            warehouse_context.reset(token)
        recent = "/api/awb/recent?limit=1"
        assert [row["id"] for row in client.get(recent).json()["items"]] == [latest.id]
        grouped_preview = client.get(f"{recent}&grouped=true").json()["items"]
        assert [row["id"] for row in grouped_preview] == [latest.id, awbs[0]["id"]]
        assert all(row["clearance_types"] == ["A"] for row in grouped_preview)
        def lookup_bc11(mawbs):
            assert set(mawbs) <= {"DIFFERENT-MAWB", "OTHER-MAWB"}
            return {"DIFFERENT-MAWB": "000123"} if "DIFFERENT-MAWB" in mawbs else {}

        monkeypatch.setattr(manifest, "_lookup_cas_bc11", lookup_bc11)
        table = "/api/awb/table"
        page_one = client.get(table, params={"limit": 1}).json()
        page_two = client.get(table, params={"limit": 1, "page": 2}).json()
        assert page_one["record_count"] == page_one["row_count"] == 3
        assert page_one["items"][0]["id"] == latest.id
        assert page_one["items"][0]["bc11"] == "000123"
        assert page_two["items"][0]["hawb_number"] == "H2"
        assert page_two["items"][0]["bc11"] is None
        assert page_two["items"][0]["pjt_code"] is None
        grouped = client.get(table, params={"limit": 1, "grouped": True}).json()
        assert (grouped["record_count"], grouped["row_count"]) == (3, 2)
        assert [row["id"] for row in grouped["items"]] == [latest.id, awbs[0]["id"]]
        assert [row["bc11"] for row in grouped["items"]] == ["000123", "000123"]
        assert [row["pjt_code"] for row in grouped["items"]] == ["PJT-CAS", "PJT-CAS"]
        detail = client.get(f"/api/awb/{latest.id}", params={"include_table": True}).json()
        assert detail == page_one["items"][0]
        monkeypatch.setattr(manifest, "_search_cas_bc11", lambda number: {
            "000123": ["DIFFERENT-MAWB"],
        }.get(number, []))
        bc11_page = client.get(table, params={"bc11": " 000123 ", "limit": 1, "page": 2}).json()
        assert (bc11_page["record_count"], bc11_page["row_count"]) == (2, 2)
        assert [(row["id"], row["bc11"]) for row in bc11_page["items"]] == [(awbs[0]["id"], "000123")]
        bc11_group = client.get(table, params={"bc11": "000123", "grouped": True, "clearance": "a"}).json()
        assert (bc11_group["record_count"], bc11_group["row_count"]) == (2, 1)
        assert client.get(table, params={"bc11": "000123", "hawb": "H2"}).json()["items"] == []
        assert client.get(table, params={"bc11": "123"}).json()["row_count"] == 0
        monkeypatch.setattr(manifest, "_search_cas_bc11", lambda query, *, suggestions: (
            ["000123"] if suggestions and query == "001" else []
        ))
        suggestions = "/api/awb/table-suggestions"
        assert client.get(suggestions, params={"field": "bc11", "q": "001"}).json() == ["000123"]
        with sqlite3.connect(tmp_path / "clearance.sqlite") as conn:
            conn.execute("UPDATE awb_cas SET status_ceisa='success' WHERE id=?", (latest.id,))
        assert client.get(suggestions, params={"field": "status_ceisa", "q": "succ"}).json() == ["SUCCESS"]
        assert client.get(suggestions, params={"field": "status_ceisa"}).json() == ["QUEUED", "SUCCESS"]
        ceisa_rows = client.get(table, params={"status_ceisa": " success "}).json()
        assert ceisa_rows["row_count"] == 1
        assert [row["id"] for row in ceisa_rows["items"]] == [latest.id]
        ceisa_group = client.get(table, params={"status_ceisa": "success", "grouped": True}).json()
        assert ceisa_group["row_count"] == 1
        assert [row["id"] for row in ceisa_group["items"]] == [latest.id, awbs[0]["id"]]
        filtered = client.get(table, params={"mawb": "different", "hawb": "1", "clearance": "a"}).json()
        assert filtered["record_count"] == 2
        assert client.get(table, params={"start": "2026-01-01T00:00:00Z", "grouped": True}).json()["items"] == []
        assert client.get(table, params={"hawb": "%"}).json()["items"] == []
        assert client.get("/api/awb/table-suggestions", params={"field": "hawb", "q": "h"}).json() == ["H1", "H2"]
        login("bgd")
        assert client.get(recent).json()["items"] == []
        assert client.get(table).json()["record_count"] == 0
        assert client.get(suggestions, params={"field": "status_ceisa"}).json() == []
        token = warehouse_context.set("bgd")
        try:
            bgd_one = asyncio.run(store.insert_awb("BGD-M1", hawb_number="BH1"))
            asyncio.run(store.insert_awb("BGD-M1", hawb_number="BH2"))
            bgd_three = asyncio.run(store.insert_awb("BGD-M2", hawb_number="BH3"))
        finally:
            warehouse_context.reset(token)
        bgd_bc11 = {"000777": [("BGD-M1", "BH1"), ("BGD-M2", "BH3")]}

        def search_bgd_bc11(number, *, suggestions=False):
            if suggestions:
                return [value for value in bgd_bc11 if number in value]
            return bgd_bc11.get(number, [])

        monkeypatch.setattr(manifest, "_search_bgd_bc11", search_bgd_bc11)
        bgd_rows = client.get(table, params={"bc11": " 000777 "}).json()
        assert sorted(row["id"] for row in bgd_rows["items"]) == sorted([bgd_one.id, bgd_three.id])
        assert client.get(table, params={"bc11": "000999"}).json()["row_count"] == 0
        assert client.get(suggestions, params={"field": "bc11", "q": "077"}).json() == ["000777"]
        # BC11 and Flight both narrow to manifest pairs; only pairs in both remain.
        monkeypatch.setattr(manifest, "_flight_search", lambda warehouse, query, *, suggestions: [("BGD-M2 ", "BH3")])
        both = client.get(table, params={"bc11": "000777", "flight": "GA"}).json()
        assert [row["id"] for row in both["items"]] == [bgd_three.id]
        monkeypatch.setattr(manifest, "_flight_search", lambda warehouse, query, *, suggestions: [("BGD-M1", "BH2")])
        assert client.get(table, params={"bc11": "000777", "flight": "GA"}).json()["row_count"] == 0

        ranges = []

        def search_flight_dates(warehouse, first, last):
            ranges.append((warehouse, first.isoformat(), last.isoformat()))
            return [("BGD-M1", "BH1"), ("BGD-M1", "BH2")]

        monkeypatch.setattr(manifest, "_search_flight_dates", search_flight_dates)
        dated = client.get(table, params={"flight_from": "2026-12-27", "flight_to": "2026-12-29"}).json()
        assert sorted(row["hawb_number"] for row in dated["items"]) == ["BH1", "BH2"]
        # Combined filters keep only the pairs they share; one date alone means that single day.
        dated = client.get(table, params={"flight_to": "2026-12-29", "bc11": "000777"}).json()
        assert [row["id"] for row in dated["items"]] == [bgd_one.id]
        assert ranges == [("bgd", "2026-12-27", "2026-12-29"), ("bgd", "2026-12-29", "2026-12-29")]
        for bad in ({"flight_from": "2026-12-29", "flight_to": "2026-12-27"},
                    {"flight_from": "2026-01-01", "flight_to": "2026-12-27"}):
            assert client.get(table, params=bad).status_code == 422
        assert len(ranges) == 2

        def unavailable(number, *, suggestions=False):
            raise OSError("down")

        monkeypatch.setattr(manifest, "_search_flight_dates", lambda *_: unavailable(None))
        assert client.get(table, params={"flight_from": "2026-12-27"}).status_code == 503

        monkeypatch.setattr(manifest, "_search_bgd_bc11", unavailable)
        assert client.get(table, params={"bc11": "000777"}).status_code == 503
        assert client.get(suggestions, params={"field": "bc11", "q": "077"}).status_code == 503
        login("cas")
        key = {"mawb": "M1", "hawb": "H1"}
        assert client.post(f"{path}/delete", json=key).json() == {"deleted": 1}
        assert client.post(f"{path}/delete", json=key).status_code == 404
        login("bgd")
        assert client.get(path).json()[0]["clearance_type"] == "C"
        assert client.post(f"{path}/import", files=workbook([("M2", "H1", "A"), ("M3", "H1", "B")])).status_code == 200
        second_key = {"mawb": "M2", "hawb": "H1"}
        assert client.post(f"{path}/delete-many", json={"items": [key, second_key, second_key]}).json() == {"deleted": 2}
        assert [row["mawb"] for row in client.get(path).json()] == ["M3"]
        login("cas")
        assert client.post(f"{path}/import", files=workbook([
            ("M4", None, "H4", None, "A", "PJT-A"),
            ("M5", None, "H5", None, "B", "PJT-B"),
            ("M6", None, "H6", None, "C", None),
        ], full_header)).status_code == 200
        login("bgd")
        assert client.post(f"{path}/import", files=workbook([
            ("M7", None, "H7", None, "A", "PJT-A"),
        ], full_header)).status_code == 200
        assert asyncio.run(client.app.state.auth_store.create_user(
            "clearance-pjt@example.com", "cas", "label_print", "test-clearance-password", "PJT-A",
        ))
        assert client.post("/api/auth/web-login", json={
            "email": "clearance-pjt@example.com", "password": "test-clearance-password",
        }).status_code == 200
        assert client.get("/cas/clearance-type", follow_redirects=False).status_code == 200
        assert [row["mawb"] for row in client.get(path).json()] == ["M4"]
        assert client.get(f"{path}/template").status_code == 200
        assert client.post(f"{path}/import", files=workbook([("M8", "H8", "D")])).status_code == 200
        assert all(row["pjt_code"] == "PJT-A" for row in client.get(path).json())
        assert client.post(f"{path}/import", files=workbook([
            ("M9", "H9", "D"), ("M5", "H5", "D"),
        ])).status_code == 409
        assert client.post(f"{path}/import", files=workbook([
            ("M9", None, "H9", None, "D", "PJT-B"),
        ], full_header)).status_code == 400
        assert [row["mawb"] for row in client.get(path).json()] == ["M4", "M8"]
        assert client.post(f"{path}/delete", json={"mawb": "M5", "hawb": "H5"}).status_code == 404
        assert client.post(f"{path}/delete-many", json={"items": [
            {"mawb": "M4", "hawb": "H4"}, {"mawb": "M5", "hawb": "H5"}, {"mawb": "M7", "hawb": "H7"},
        ]}).json() == {"deleted": 1}

        assert asyncio.run(client.app.state.auth_store.update_user(
            "cas@paratekno.com", "cas", "operator", True, None, "CAS",
        ))
        login("cas")
        assert client.get("/api/auth/session").json()["user"]["pjt_code"] == "CAS"
        assert client.post(f"{path}/import", files=workbook([("M10", "H10", "A")])).status_code == 200
        own = next(row for row in client.get(path).json() if row["mawb"] == "M10")
        assert own["pjt_code"] == "CAS"
        assert client.post(f"{path}/import", files=workbook([("M5", "H5", "D")])).status_code == 409
        assert client.post(f"{path}/import", files=workbook([
            ("M11", None, "H11", None, "A", "PJT-B"),
        ], full_header)).status_code == 400
    finally:
        asyncio.run(store.close())


def test_daily_report_and_export_use_authenticated_warehouse(client, monkeypatch):
    import importlib
    from datetime import datetime, timezone
    from io import BytesIO

    from openpyxl import load_workbook

    module = importlib.import_module("app.daily_report")
    report_path = "/api/daily-report?capture_date=2026-12-01"
    assert client.get(report_path).status_code == 401

    async def manifest(warehouse, pairs):
        assert warehouse == "cas" and pairs == [("M1", "H1")]
        flight = ("2026-11-30", "FL1", "001")
        return {("M1", "H1"): flight}, [
            {"mawb": "M1", "hawb": hawb, "quantity": 3, "flight_date": flight[0], "flight": flight[1], "bc11": flight[2]}
            for hawb in ("H1", "H2")
        ]

    async def captures(start, end):
        from app.warehouse import current_warehouse

        assert current_warehouse() == "cas"
        assert start.astimezone(timezone.utc).isoformat() == "2026-11-30T17:00:00+00:00"
        first = {"mawb": "M1", "hawb": "H1", "part": 1, "parcel_id": 1,
                 "status_ceisa": "queued", "created_at": datetime(2026, 11, 30, 17, tzinfo=timezone.utc)}
        boundary = datetime(2026, 12, 1, 17, tzinfo=timezone.utc)
        if end == boundary:
            return [first]
        assert end.astimezone(timezone.utc).isoformat() == "2026-12-02T17:00:00+00:00"
        return [first, {**first, "part": 2, "parcel_id": 2, "created_at": boundary}]

    async def pieces(mawbs):
        assert mawbs == ["M1"]
        return [{"mawb": "M1", "hawb": hawb, "pieces": count} for hawb, count in (("H1", 2), ("H3", 1), ("H9", 5))]

    async def newest_flights(warehouse, pairs):
        assert warehouse == "cas" and pairs == [("M1", "H3"), ("M1", "H9")]
        return {("M1", "H3"): ("2026-11-30", "FL1", "001"), ("M1", "H9"): ("2026-11-29", "FL0", "000")}

    monkeypatch.setattr(module, "fetch_captured_flight_manifest", manifest)
    monkeypatch.setattr(module, "fetch_manifest_flights", newest_flights)
    client.app.state.store = SimpleNamespace(daily_xray_captures=captures, awb_piece_counts=pieces)
    assert client.post("/api/auth/web-login", json={"email": "cas@paratekno.com", "password": "admin123"}).status_code == 200
    missing = client.get("/api/daily-report/missing")
    assert missing.status_code == 404
    assert missing.json()["detail"] == "API endpoint not found"
    response = client.get(report_path + "&warehouse=bgd")
    assert response.status_code == 200
    row, = response.json()["items"]
    assert row["awb_unscanned"] == 0 and row["date"] == "2026-11-30"
    # Totals come from the AWB table: manifest-only H2 and H9 of another flight are not counted.
    assert (row["awb_total"], row["pieces_total"]) == (1, 3)
    exported = client.get("/api/daily-report/export?capture_date=2026-12-01")
    assert exported.status_code == 200
    with BytesIO(exported.content) as content:
        workbook = load_workbook(content, read_only=True)
        assert workbook.active["J6"].value == 0
        workbook.close()

    period = {"capture_from": "2026-12-01", "capture_to": "2026-12-02"}
    response = client.get("/api/daily-report", params=period)
    assert response.status_code == 200
    rows = response.json()["items"]
    assert [row["capture_date"] for row in rows] == ["2026-12-01", "2026-12-02"]
    assert [row["pieces_scan"] for row in rows] == [1, 1]
    export = client.get("/api/daily-report/export", params=period)
    assert export.status_code == 200
    workbook = load_workbook(BytesIO(export.content), read_only=True)
    assert "01-12-2026 sampai 02-12-2026" in workbook.active["A3"].value
    assert workbook.active["L7"].value.date().isoformat() == "2026-12-02"
    workbook.close()
    assert client.get("/api/daily-report", params={"capture_from": "2026-12-02", "capture_to": "2026-12-01"}).status_code == 422


def test_live_monitor_signaling_and_capture_isolation(client, monkeypatch):
    from uuid import uuid4

    import httpx
    from pydantic import SecretStr

    from app import live_monitor

    config = client.app.state.settings.live_mirror
    config.mode = "monitor"
    config.cas_token = SecretStr("p" * 40)
    config.bgd_token = SecretStr("b" * 40)
    resource = uuid4()
    upstream_calls = []

    class MediaClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def request(self, method, url, *, headers, content):
            upstream_calls.append((method, url, content))
            if method == "POST":
                path = url.removeprefix(live_monitor.MEDIA_MTX)
                return httpx.Response(201, headers={"Location": f"{path}/{resource}"}, content=b"answer")
            return httpx.Response(204)

    monkeypatch.setattr(live_monitor.httpx, "AsyncClient", MediaClient)
    prefix = "/api/live-monitor"
    assert client.post(f"{prefix}/watch/top", content=b"offer").status_code == 401
    token = {"Authorization": f"Bearer {'p' * 40}"}
    assert client.post(f"{prefix}/publish/bgd/top", headers=token).status_code == 401
    published = client.post(f"{prefix}/publish/cas/top", headers=token, content=b"offer")
    assert published.status_code == 201
    session = published.headers["location"]
    assert client.patch(session, headers=token, content=b"candidate").status_code == 204
    assert client.delete(session.replace("/top/", "/side/"), headers=token).status_code == 404
    assert upstream_calls[:2] == [
        ("POST", "http://127.0.0.1:8889/cas/top/whip", b"offer"),
        ("PATCH", f"http://127.0.0.1:8889/cas/top/whip/{resource}", b"candidate"),
    ]

    assert client.post("/api/auth/web-login", json={"email": "cas@paratekno.com", "password": "admin123"}).status_code == 200
    assert client.get("/api/auth/session").json()["user"]["live_monitor"] is True
    for path in ("/api/session/start", "/api/session/stop", "/api/sources", "/api/dedup/1/resolve"):
        assert client.post(path).status_code == 403
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/push/top"):
            pytest.fail("monitor accepted capture frames")

    watched = client.post(f"{prefix}/watch/side?warehouse=bgd", content=b"offer")
    assert watched.status_code == 201
    assert client.delete(watched.headers["location"]).status_code == 204
    assert upstream_calls[-2:] == [
        ("POST", "http://127.0.0.1:8889/cas/side/whep", b"offer"),
        ("DELETE", f"http://127.0.0.1:8889/cas/side/whep/{resource}", b""),
    ]


def test_monitor_lifespan_does_not_initialize_capture_or_embedder(tmp_path, monkeypatch):
    import importlib
    from contextlib import asynccontextmanager

    main = importlib.import_module("app.main")

    @asynccontextmanager
    async def noop(*args):
        yield

    def unexpected(*args, **kwargs):
        pytest.fail("Live Monitor must not initialize capture or inference")

    monkeypatch.setattr(main, "manifest_tunnels", noop)
    monkeypatch.setattr(main, "db_tunnel", noop)
    for name in ("create_embedder", "EmbeddingWorker", "SourceManager", "Pipeline"):
        monkeypatch.setattr(main, name, unexpected)
    settings = Settings(
        _env_file=None, jwt_secret="a" * 32, bootstrap_password="admin123",
        sqlite_path=str(tmp_path / "monitor.sqlite"), crop_dir=tmp_path / "crops",
        xray_machine_dir=tmp_path / "devices", dedup=DedupConfig(store="sqlite"),
        live_mirror={"mode": "monitor"},
    )

    with TestClient(main.create_app(settings), base_url="https://testserver") as monitor:
        for site in ("cas", "bgd"):
            credentials = {"email": f"{site}@paratekno.com", "password": "admin123"}
            assert monitor.post("/api/auth/web-login", json=credentials).status_code == 200
            assert monitor.get("/api/session/state").json()["mode"] == "monitor"
            assert monitor.get("/api/health").json()["model"] is None


def test_multiple_warehouse_switch_uses_operator_permissions(client):
    store = client.app.state.auth_store
    email = "bambang@paratekno.com"
    password = "warehouse-test-password"
    assert asyncio.run(store.create_user(email, "cas", "operator", password))
    with store.sqlite:
        store.sqlite.execute(
            "UPDATE auth_users SET role='multiple_warehouse', access='all' WHERE email=?",
            (email,),
        )
    session = client.post("/api/auth/web-login", json={"email": email, "password": password})
    assert session.json()["user"]["warehouses"] == ["cas", "bgd"]
    original = client.cookies.get("cv_session")
    assert client.post("/api/auth/warehouse", json={"warehouse": "bgd"}).json()["user"]["access"] == "bgd"
    assert client.get("/api/auth/session").json()["user"]["access"] == "bgd"
    assert client.post("/api/auth/warehouse", json={"warehouse": "cas"}).json()["user"]["access"] == "cas"
    client.cookies.set("cv_session", original, domain="testserver.local", path="/")
    assert client.get("/api/auth/session").json()["authenticated"] is False
    assert client.post("/api/auth/login", json={"email": "cas@paratekno.com", "password": "admin123"}).status_code == 200
    assert client.post("/api/auth/warehouse", json={"warehouse": "bgd"}).status_code == 403


def test_only_multiple_warehouse_accounts_delete_waiting_queue_entries(client):
    auth = client.app.state.auth_store
    email, password = "multi@example.com", "warehouse-test-password"
    assert asyncio.run(auth.create_user(email, "cas", "operator", password, None, ["/live"]))
    with auth.sqlite:
        auth.sqlite.execute("UPDATE auth_users SET role='multiple_warehouse', access='all' WHERE email=?", (email,))
    from app.warehouse import warehouse_context

    records = {1: "WAITING", 2: "REWAITING", 3: "PAIRED", 4: "WAITING"}
    deleted, events = [], []

    async def get_awb(awb_id):
        return SimpleNamespace(status=records[awb_id], awb_number="M1") if awb_id in records else None

    async def delete_awb(awb_id):
        if awb_id == 4:  # paired between the check and the delete
            return False
        deleted.append((awb_id, warehouse_context.get()))
        return True

    async def publish(event, data):
        events.append((event, data["id"]))

    client.app.state.store = SimpleNamespace(get_awb=get_awb, delete_awb=delete_awb)
    client.app.state.warehouse_runtimes = {
        site: SimpleNamespace(bus=SimpleNamespace(publish=publish)) for site in ("cas", "bgd")
    }
    assert client.delete("/api/awb/waiting/1").status_code == 401
    assert client.post("/api/auth/login", json={"email": "cas@paratekno.com", "password": "admin123"}).status_code == 200
    assert client.delete("/api/awb/waiting/1").status_code == 403
    assert deleted == []
    assert client.post("/api/auth/web-login", json={"email": email, "password": password}).status_code == 200
    assert client.post("/api/auth/warehouse", json={"warehouse": "bgd"}).status_code == 200
    assert client.delete("/api/awb/waiting/1").json() == {"id": 1, "deleted": True}
    assert [client.delete(f"/api/awb/waiting/{awb_id}").status_code for awb_id in (2, 3, 4, 9)] == [409, 409, 409, 404]
    assert deleted == [(1, "bgd")] and events == [("awb.deleted", 1)]


def test_pjt_changes_own_credentials_and_keeps_access(client):
    store = client.app.state.auth_store
    old_email = "pjt-cas@example.com"
    new_email = "renamed@example.com"
    old_password = "previous-test-password"
    new_password = "replacement-test-password"
    assert asyncio.run(store.create_user(old_email, "cas", "label_print", old_password, "CAS", ["/settings"]))
    assert client.get("/api/auth/credentials").status_code == 401
    assert client.post("/api/auth/web-login", json={"email": old_email, "password": old_password}).status_code == 200
    assert client.get("/cas/settings", follow_redirects=False).status_code == 200
    assert client.get("/api/settings/tunnels").status_code == 403
    assert client.get("/api/sync/status").status_code == 403
    assert client.post("/api/auth/credentials", json={"email": new_email, "current_password": "incorrect"}).status_code == 403
    assert client.post("/api/auth/credentials", json={"email": "cas@paratekno.com", "current_password": old_password}).status_code == 409
    old_token = client.cookies.get("cv_session")
    response = client.post("/api/auth/credentials", json={
        "email": new_email, "current_password": old_password, "new_password": new_password,
    })
    assert response.status_code == 200
    assert response.json()["user"] == {
        "email": new_email, "access": "cas", "role": "label_print", "pjt_code": "CAS", "menu_access": ["/settings"],
    }
    assert client.get("/api/auth/session").json()["user"]["email"] == new_email
    client.cookies.set("cv_session", old_token, domain="testserver.local", path="/")
    assert client.get("/api/auth/session").json()["authenticated"] is False
    assert client.post("/api/auth/web-login", json={"email": old_email, "password": old_password}).status_code == 401
    assert client.post("/api/auth/web-login", json={"email": new_email, "password": new_password}).status_code == 200


def test_bootstrap_does_not_recreate_renamed_operator(client):
    store = client.app.state.auth_store
    old_email = "cas@paratekno.com"
    new_email = "renamed-operator@example.com"
    assert client.post("/api/auth/login", json={"email": old_email, "password": "admin123"}).status_code == 200
    assert client.post("/api/auth/credentials", json={"email": new_email, "current_password": "admin123"}).status_code == 200
    store.close()
    asyncio.run(store.initialize())
    assert asyncio.run(store.get(old_email)) is None
    assert asyncio.run(store.get(new_email))["role"] == "operator"


def test_optional_web_mfa_enrollment_login_recovery_and_disable(client, monkeypatch):
    import time

    from app import mfa

    now = int(time.time())
    clock = SimpleNamespace(time=lambda: now)
    monkeypatch.setattr(mfa, "time", clock)
    credentials = {"email": "cas@paratekno.com", "password": "admin123"}
    assert client.post("/api/auth/web-login", json=credentials).json()["authenticated"]
    assert client.get("/api/auth/mfa").json() == {"enabled": False}
    old_session = client.cookies.get("cv_session")
    setup = client.post("/api/auth/mfa/setup", json={"current_password": "admin123"}).json()
    assert setup["uri"].startswith("otpauth://totp/")
    activation_code = mfa.totp(setup["secret"], now // 30)
    enabled = client.post("/api/auth/mfa/enable", json={"enrollment": setup["enrollment"], "code": activation_code})
    assert enabled.status_code == 200
    recovery_code = enabled.json()["recovery_codes"][0]
    user = asyncio.run(client.app.state.auth_store.get(credentials["email"]))
    assert setup["secret"] not in user["mfa_state"]
    assert recovery_code not in user["mfa_state"]

    client.cookies.clear()
    client.cookies.set("cv_session", old_session, domain="testserver.local", path="/")
    assert not client.get("/api/auth/session").json()["authenticated"]
    client.cookies.clear()
    old_app = client.post("/api/auth/login", json=credentials)
    assert old_app.status_code == 403 and "Perbarui aplikasi" in old_app.json()["detail"]
    mobile = client.post("/api/auth/login", json={**credentials, "supports_mfa": True})
    assert mobile.json()["mfa_required"] and "set-cookie" not in mobile.headers
    assert not client.get("/api/auth/session").json()["authenticated"]
    pending = client.post("/api/auth/web-login", json=credentials)
    assert pending.json()["mfa_required"] and "set-cookie" not in pending.headers
    assert not client.get("/api/auth/session").json()["authenticated"]
    proof = {"challenge": pending.json()["challenge"], "code": activation_code}
    assert client.post("/api/auth/web-mfa", json=proof).status_code == 401
    now += 30
    proof["code"] = mfa.totp(setup["secret"], now // 30)
    assert client.post("/api/auth/web-mfa", json=proof).json()["authenticated"]
    assert client.post("/api/auth/web-mfa", json=proof).status_code == 409

    # The mobile app answers its challenge on the same endpoint and receives a normal session.
    client.cookies.clear()
    now += 30
    mobile = client.post("/api/auth/login", json={**credentials, "supports_mfa": True}).json()
    signed_in = client.post("/api/auth/web-mfa", json={
        "challenge": mobile["challenge"], "code": mfa.totp(setup["secret"], now // 30),
    })
    assert signed_in.json()["authenticated"] and signed_in.json()["user"]["email"] == credentials["email"]
    assert client.get("/api/auth/session").json()["authenticated"]

    client.cookies.clear()
    pending = client.post("/api/auth/web-login", json=credentials).json()
    assert client.post("/api/auth/web-mfa", json={
        "challenge": pending["challenge"], "code": recovery_code,
    }).json()["authenticated"]
    client.cookies.clear()
    pending = client.post("/api/auth/web-login", json=credentials).json()
    assert client.post("/api/auth/web-mfa", json={
        "challenge": pending["challenge"], "code": recovery_code,
    }).status_code == 401

    # The full flow uses more attempts than a single user normally makes in five minutes.
    client.app.state.mfa_limiter = type(client.app.state.mfa_limiter)()
    now += 30
    current_code = mfa.totp(setup["secret"], now // 30)
    assert client.post("/api/auth/web-mfa", json={
        "challenge": pending["challenge"], "code": current_code,
    }).json()["authenticated"]
    now += 30
    disabled = client.post("/api/auth/mfa/disable", json={
        "current_password": "admin123", "code": mfa.totp(setup["secret"], now // 30),
    })
    assert disabled.json() == {"enabled": False}
    assert client.get("/api/auth/session").json()["authenticated"]
    assert client.post("/api/auth/login", json=credentials).json()["authenticated"]
