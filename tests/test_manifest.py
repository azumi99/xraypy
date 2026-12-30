import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.awb import manifest
from app.awb.router import _dump
from app.dedup.pg_store import _map_awb
from app.warehouse import warehouse_context


@pytest.mark.parametrize("warehouse", ["cas", "bgd"])
def test_lookup_parameterized_and_warehouse(monkeypatch, warehouse):
    cursor = MagicMock()
    cursor.fetchone.return_value = {key: None for key in (manifest.CAS_FIELDS if warehouse == "cas" else manifest.FIELDS)}
    connection = MagicMock()
    connection.cursor.return_value.__enter__.return_value = cursor
    connect = MagicMock(return_value=connection)
    monkeypatch.setitem(sys.modules, "pymysql", SimpleNamespace(connect=connect, cursors=SimpleNamespace(DictCursor=object)))
    monkeypatch.setattr(manifest, "dotenv_values", lambda _: {})
    for site in ("CAS", "BGD"):
        for key, value in {"HOST": site, "USER": "reader", "PASSWORD": "secret", "NAME": site}.items():
            monkeypatch.setenv(f"MANIFEST_{site}_DB_{key}", value)
        monkeypatch.delenv(f"MANIFEST_{site}_DB_READONLY_HOST", raising=False)
    cursor.fetchone.return_value["created_at"] = "2026-11-25 12:00:00"
    row = manifest._lookup(warehouse, "M' OR 1=1", "H' OR 1=1")
    assert row["created_at"] == "2026-11-25 12:00:00"
    assert connect.call_args.kwargs["host"] == warehouse.upper()
    sql, params = cursor.execute.call_args.args
    if warehouse == "cas":
        assert "`tpsonline_cas`.`nvocc_detil`" in sql
        assert "`NO_MASTER_BL_AWB` = %s AND `no_host_bl_awb` = %s" in sql
        assert "BINARY" not in sql  # BINARY menonaktifkan indeks pada tabel 1.6 jt baris
    else:
        assert "WHERE BINARY MasterAWB = BINARY %s AND BINARY HostAWB = BINARY %s" in sql
    assert "`created_at`" in sql
    assert "OR 1=1" not in sql
    assert params == ("M' OR 1=1", "H' OR 1=1")
    connection.close.assert_called_once()


def test_cas_manifest_returns_verified_fields(monkeypatch):
    cursor = MagicMock()
    cursor.fetchone.side_effect = [{
        **dict.fromkeys(manifest.CAS_FIELDS), "NO_MASTER_BL_AWB": "M1", "NO_HOST_BL_AWB": "H1", "JUMLAH_KEMASAN": "5",
        "PELABUHAN_ASAL": "CGK", "ID_DETIL": "DETAIL-7", "NOMOR_AJU": "AJU-1",
    }, {"TGL_BC_11": "20261227"}]
    cursor.fetchall.return_value = [
        {"URAIAN_BARANG": " Kabel "}, {"URAIAN_BARANG": "Adaptor"},
        {"URAIAN_BARANG": "Kabel"}, {"URAIAN_BARANG": None},
    ]
    connection = MagicMock()
    connection.cursor.return_value.__enter__.return_value = cursor
    monkeypatch.setattr(manifest, "_connect", lambda _: connection)
    row = manifest._lookup("cas", "M1", "H1")
    assert (row["mawb"], row["hawb"], row["quantity"], row["origin"]) == ("M1", "H1", "5", "CGK")
    assert row["description_goods"] == "Kabel\nAdaptor"
    assert "ID_DETIL" not in row
    manifest_query, goods_query, header_query = cursor.execute.call_args_list
    assert manifest_query.args[1] == ("M1", "H1")
    assert "`tpsonline_cas`.`nvocc_barang`" in goods_query.args[0]
    assert goods_query.args[1] == ("DETAIL-7",)
    assert row["date_of_flight"] == "20261227"
    assert "`tpsonline_cas`.`nvocc_header`" in header_query.args[0]
    assert header_query.args[1] == ("AJU-1",)


@pytest.mark.parametrize("warehouse", ["cas", "bgd"])
def test_mawb_candidates_use_warehouse_table_and_parameter(monkeypatch, warehouse):
    cursor = MagicMock()
    cursor.fetchall.return_value = [{"mawb": b"MASTER-1"}]
    connection = MagicMock()
    connection.cursor.return_value.__enter__.return_value = cursor
    monkeypatch.setattr(manifest, "_connect", lambda _: connection)
    assert manifest._mawb_lookup(warehouse, "H' OR 1=1") == ["MASTER-1"]
    sql, params = cursor.execute.call_args.args
    assert ("`tpsonline_cas`.`nvocc_detil`" if warehouse == "cas" else "imp_hostawb") in sql
    assert params == ("H' OR 1=1",)
    assert "OR 1=1" not in sql
    connection.close.assert_called_once()


def test_manifest_uses_owned_tunnel_socket(monkeypatch):
    import pymysql
    from app.tunnel_manager import manager

    config = {
        "MANIFEST_BGD_TUNNEL_ENABLED": "true", "MANIFEST_BGD_DB_READONLY_HOST": "127.0.0.1",
        "MANIFEST_BGD_DB_PORT": "13307", "MANIFEST_BGD_DB_USER": "user",
        "MANIFEST_BGD_DB_PASSWORD": "password", "MANIFEST_BGD_DB_NAME": "db",
        "MANIFEST_BGD_SSH_HOST": "example.test", "MANIFEST_BGD_SSH_PORT": "22",
        "MANIFEST_BGD_SSH_USER": "operator", "MANIFEST_BGD_SSH_PASSWORD": "password",
        "MANIFEST_BGD_TUNNEL_REMOTE_HOST": "db.example.test", "MANIFEST_BGD_TUNNEL_REMOTE_PORT": "3306",
    }
    for name in config:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(manifest, "dotenv_values", lambda _: config)
    connection = MagicMock()
    connect = MagicMock(return_value=connection)
    monkeypatch.setattr(pymysql, "connect", connect)
    owned_socket = MagicMock()
    monkeypatch.setattr(manager, "open_socket", MagicMock(return_value=owned_socket))
    assert manifest._connect("bgd") is connection
    assert connect.call_args.kwargs["defer_connect"] is True
    connection.connect.assert_called_once_with(sock=owned_socket)
    manager.open_socket.assert_called_once_with("bgd", timeout=5)

    manager.open_socket.side_effect = OSError("unavailable")
    connection.connect.reset_mock()
    with pytest.raises(OSError):
        manifest._connect("bgd")
    connection.connect.assert_not_called()


async def test_statuses(monkeypatch):
    assert (await manifest.fetch_manifest("cas", "M", None))["status"] == "missing_numbers"
    monkeypatch.setattr(manifest, "_lookup", lambda *args: None)
    assert (await manifest.fetch_manifest("cas", "M", "H"))["status"] == "not_found"
    def fail(*args):
        raise RuntimeError("secret")
    monkeypatch.setattr(manifest, "_lookup", fail)
    assert await manifest.fetch_manifest("cas", "M", "H") == {"status": "unavailable", "data": None}
    monkeypatch.setattr(manifest, "_lookup", lambda *args: {"mawb": "M"})
    assert (await manifest.fetch_manifest("bgd", "M", "H"))["status"] == "found"


async def test_sqlite_hawb_isolation_and_api(store):
    token = warehouse_context.set("cas")
    try:
        record = await store.insert_awb("M")
        store._connect().execute("UPDATE awb SET hawb_number=? WHERE id=?", ("H", record.id))
        store._connect().commit()
        assert _dump((await store.list_awbs())[0])["hawb_number"] == "H"
    finally:
        warehouse_context.reset(token)
    assert await store.list_awbs() == []


def test_pg_mapping_hawb():
    row = dict(id=1, awb_number="M", hawb_number="H", batch_id=None, status="WAITING", parcel_id=None, created_at=None, part=2, total=5)
    dumped = _dump(_map_awb(row))
    assert dumped["hawb_number"] == "H"
    assert dumped["part"] == 2 and dumped["total"] == 5


async def test_manifest_quantities_batch_pairs_and_keep_newest(monkeypatch):
    cursor = MagicMock()
    cursor.fetchall.return_value = [
        {"mawb": "M1 ", "hawb": "H1", "quantity": "3"},
        {"mawb": "M1", "hawb": "H1", "quantity": "9"},  # older manifest row
        {"mawb": "m1", "hawb": "h1", "quantity": "4"},  # case variant from a case-insensitive match
    ]
    connection = MagicMock()
    connection.cursor.return_value.__enter__.return_value = cursor
    monkeypatch.setattr(manifest, "_connect", lambda _: connection)
    assert await manifest.fetch_manifest_quantities("bgd", [("M1", "H1"), ("M1", "H1"), ("M2", "H' OR 1=1")]) == {
        ("M1", "H1"): "3",
    }
    sql, params = cursor.execute.call_args.args
    assert "imp_hostawb WHERE (MasterAWB, HostAWB) IN ((%s,%s),(%s,%s)) ORDER BY noid DESC" in " ".join(sql.split())
    assert params == ("M1", "H1", "M2", "H' OR 1=1")
    connection.close.assert_called_once()

    monkeypatch.setattr(manifest, "_connect", MagicMock(side_effect=OSError("down")))
    assert await manifest.fetch_manifest_quantities("cas", [("M1", "H1")]) is None
    assert await manifest.fetch_manifest_quantities("cas", []) == {}


@pytest.mark.parametrize(("warehouse", "column"), [("cas", "h.TGL_BC_11"), ("bgd", "DateOfFlight")])
def test_daily_report_and_flight_filter_use_the_same_flight_date(monkeypatch, warehouse, column):
    from datetime import date

    cursor = MagicMock()
    cursor.fetchall.return_value = [
        {"mawb": "M1", "hawb": "H1", "quantity": 1, "flight_date": "20261227", "flight": "CX0777", "bc11": "118977"},
    ]
    connection = MagicMock()
    connection.cursor.return_value.__enter__.return_value = cursor
    monkeypatch.setattr(manifest, "_connect", lambda _: connection)
    assigned, _ = manifest._captured_flight_manifest(warehouse, [("M1", "H1")])
    assert assigned == {("M1", "H1"): ("20261227", "CX0777", "118977")}
    pairs_query, flights_query = cursor.execute.call_args_list
    assert f"{column} AS flight_date" in pairs_query.args[0]
    assert f"({column}, " in flights_query.args[0]
    assert manifest._search_flight_dates(warehouse, date(2026, 12, 27), date(2026, 12, 28)) == [("M1", "H1")]
    query, params = cursor.execute.call_args.args
    assert f"{column} BETWEEN %s AND %s" in query
    assert params == (("20261227", "20261228") if warehouse == "cas" else ("2026-12-27", "2026-12-28"))
