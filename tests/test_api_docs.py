import asyncio

import pytest
from fastapi.testclient import TestClient

from app.auth_store import AuthStore
from app.config import DedupConfig, Settings
from app.main import create_app

PASSWORD = "local-test-password"


@pytest.fixture
def client(tmp_path):
    settings = Settings(_env_file=None, jwt_secret="a" * 32, bootstrap_password=PASSWORD,
                        admin_email="admin@example.test", admin_password=PASSWORD, bc_cas_password=PASSWORD,
                        sqlite_path=str(tmp_path / "test.sqlite"), crop_dir=tmp_path / "crops",
                        dedup=DedupConfig(store="sqlite"))
    app = create_app(settings)
    app.state.auth_store = AuthStore(settings, None)
    asyncio.run(app.state.auth_store.initialize())
    yield TestClient(app, base_url="https://testserver", follow_redirects=False)
    app.state.auth_store.close()


def login(client, email):
    client.cookies.clear()
    assert client.post("/api/auth/web-login", json={"email": email, "password": PASSWORD}).status_code == 200


def test_api_reference_is_for_admins_only(client):
    for email in (None, "cas@paratekno.com", "bc-cas@paratekno.com"):
        if email:
            login(client, email)
        page = client.get("/docs")
        assert page.status_code == 307 and page.headers["location"] == "/dashboard"
        assert client.get("/openapi.json").status_code == 404
    login(client, "admin@example.test")
    page = client.get("/docs")
    assert page.status_code == 200 and "/scalar/docs.js" in page.text
    assert page.headers["cache-control"] == "no-store"
    assert "/api/awb/table" in client.get("/openapi.json").json()["paths"]


def test_admin_settings_page_does_not_open_warehouse_settings(client):
    login(client, "admin@example.test")
    assert client.get("/settings").status_code != 307
    assert client.get("/api/settings/xray-machine").status_code == 403


@pytest.mark.parametrize("path", ["/api/auth/session", "/api/awb/table", "/docs", "/missing.js"])
def test_every_response_has_security_headers(client, path):
    headers = client.get(path).headers
    assert "frame-ancestors 'none'" in headers["content-security-policy"]
    assert headers["x-frame-options"] == "DENY"
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["strict-transport-security"] == "max-age=31536000"


def test_plain_http_has_no_hsts(client):
    local = TestClient(client.app, base_url="http://127.0.0.1")
    assert "strict-transport-security" not in local.get("/api/auth/session").headers
