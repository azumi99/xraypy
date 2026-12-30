import pytest

from app import manifest_tunnels


@pytest.fixture
def env():
    return {"MANIFEST_BGD_TUNNEL_ENABLED": "true", "MANIFEST_BGD_TUNNEL_REMOTE_HOST": "192.0.2.10",
            "MANIFEST_BGD_TUNNEL_REMOTE_PORT": "3306", "MANIFEST_BGD_DB_READONLY_HOST": "127.0.0.1",
            "MANIFEST_BGD_DB_PORT": "13307", "MANIFEST_BGD_SSH_HOST": "ssh.example.test",
            "MANIFEST_BGD_SSH_PORT": "23022", "MANIFEST_BGD_SSH_USER": "tunnel",
            "MANIFEST_BGD_SSH_PASSWORD": "private-password"}


@pytest.mark.parametrize("key,value", [("TUNNEL_ENABLED", "yes"), ("SSH_PASSWORD", ""),
    ("SSH_HOST", "-evil"), ("SSH_USER", "bad user"), ("SSH_PORT", "0"),
    ("DB_PORT", "65536"), ("DB_READONLY_HOST", "192.0.2.10"),
    ("TUNNEL_REMOTE_HOST", ""), ("TUNNEL_REMOTE_PORT", "not-a-port")])
def test_invalid_config(env, key, value):
    env["MANIFEST_BGD_" + key] = value
    with pytest.raises(ValueError):
        manifest_tunnels._config(env, "BGD")


def test_manifest_tunnel_accepts_explicit_key_without_password(env, tmp_path):
    key = tmp_path / "ssh-key"
    key.write_text("test")
    env.pop("MANIFEST_BGD_SSH_PASSWORD")
    env["MANIFEST_BGD_SSH_KEY"] = str(key)
    config = manifest_tunnels._config(env, "BGD")
    assert config["key"] == str(key)
    assert config["password"] is None


async def test_lifespan_configures_independent_sites(env, monkeypatch):
    env.update({k.replace("_BGD_", "_CAS_"): v for k, v in list(env.items())})
    env["MANIFEST_CAS_DB_PORT"] = "13308"
    monkeypatch.setattr(manifest_tunnels, "dotenv_values", lambda _: env)
    monkeypatch.delenv("MANIFEST_BGD_TUNNEL_ENABLED", raising=False)
    monkeypatch.delenv("MANIFEST_CAS_TUNNEL_ENABLED", raising=False)
    manager = manifest_tunnels.manager
    monkeypatch.setattr(manager, "start", lambda name: None)
    async with manifest_tunnels.manifest_tunnels():
        assert manager.status("bgd")["enabled"]
        assert manager.status("cas")["enabled"]
    assert not manager.status("bgd")["enabled"]
    assert not manager.status("cas")["enabled"]


def test_writes_go_to_the_primary_and_reads_stay_on_the_replica(env):
    assert manifest_tunnels.write_env(env, "BGD") is None
    for same_server in ("127.0.0.1", "localhost"):
        assert manifest_tunnels.write_config({**env, "MANIFEST_BGD_DB_HOST": same_server}, "BGD") is None
    env["MANIFEST_BGD_DB_HOST"] = "192.0.2.20"
    config = manifest_tunnels.write_config(env, "BGD")
    assert (config["remote_host"], config["remote_port"], config["local_port"]) == ("192.0.2.20", 3306, 0)
    assert config["host"] == "ssh.example.test"
    assert manifest_tunnels._config(env, "BGD")["remote_host"] == "192.0.2.10"
    env["MANIFEST_BGD_TUNNEL_ENABLED"] = "false"
    assert manifest_tunnels.write_config(env, "BGD") is None
    assert manifest_tunnels.write_env(env, "BGD")["MANIFEST_BGD_DB_READONLY_HOST"] == "192.0.2.20"


@pytest.mark.parametrize(("write", "tunnel"), [(False, "bgd"), (True, "bgd_write")])
def test_connect_uses_the_write_tunnel_only_for_writes(env, monkeypatch, write, tunnel):
    import pymysql

    from app.awb import manifest

    env.update({"MANIFEST_BGD_DB_HOST": "192.0.2.20", "MANIFEST_BGD_DB_USER": "u",
                "MANIFEST_BGD_DB_PASSWORD": "p", "MANIFEST_BGD_DB_NAME": "n"})
    monkeypatch.setattr(manifest, "dotenv_values", lambda _: env)
    monkeypatch.delenv("MANIFEST_BGD_TUNNEL_ENABLED", raising=False)
    monkeypatch.setattr(pymysql, "connect", lambda **_: type("C", (), {"connect": lambda self, sock: None})())
    opened = []
    monkeypatch.setattr(manifest_tunnels.manager, "open_socket", lambda name, timeout: opened.append(name))
    manifest._connect("bgd", write=write)
    assert opened == [tunnel]
