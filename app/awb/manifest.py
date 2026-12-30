"""Read-only manifest lookup; optional SSH tunnels are managed by the app lifespan."""

import asyncio
import logging
import os

from dotenv import dotenv_values

logger = logging.getLogger(__name__)

FIELDS = {
    "MasterAWB": "mawb", "HostAWB": "hawb", "tglAWB": "hawb_date", "airlinescode": "airlines_code",
    "FlightNo": "flight_no", "DateOfFlight": "date_of_flight", "Origin": "origin",
    "Quantity": "quantity", "Weight": "weight", "Volume": "volume", "HSCode": "hs_code",
    "DescriptionGoods": "description_goods", "shippername": "shipper_name",
    "shipperaddress": "shipper_address", "shippercity": "shipper_city", "shippercountry": "shipper_country",
    "Consigneename": "consignee_name", "Consigneeaddress": "consignee_address",
    "Consigneecity": "consignee_city", "Consigneecountry": "consignee_country",
    "bc11": "bc11", "tglbc": "tgl_bc", "nopos": "no_pos", "subpos": "no_sub_pos", "subsubpos": "no_sub_sub_pos",
    "SPPB": "sppb", "TGLSPPB": "tgl_sppb",
    "DateEntry": "date_entry", "TimeEntry": "time_entry", "BagNumber": "bag_number",
}
CAS_FIELDS = {
    "NO_MASTER_BL_AWB": "mawb", "NO_HOST_BL_AWB": "hawb",
    "TGL_MASTER_BL_AWB": "mawb_date", "TGL_HOST_BL_AWB": "hawb_date",
    "PELABUHAN_ASAL": "origin", "PELABUHAN_AKHIR": "destination",
    "JUMLAH_KEMASAN": "quantity", "JENIS_KEMASAN": "package_type",
    "BRUTO": "weight", "VOLUME": "volume", "NAMA_SHIPPER": "shipper_name",
    "ALMT_SHIPPER": "shipper_address", "NEG_SHIPPER": "shipper_country",
    "NAMA_CONSIGNEE": "consignee_name", "ALMT_CONSIGNEE": "consignee_address",
    "NEG_CONSIGNEE": "consignee_country", "NOMOR_AJU": "nomor_aju",
    "NO_POS": "no_pos", "NO_SUB_POS": "no_sub_pos", "STATUS_DETIL": "status_detail",
}


def _connect(warehouse, *, write=False):
    """Manifest connection; ``write`` goes to the primary server when reads use a replica."""
    import pymysql

    from ..manifest_tunnels import _config, write_config, write_env

    if warehouse not in ("cas", "bgd"):
        raise ValueError("invalid warehouse")
    env = {**dotenv_values(".env"), **os.environ}
    primary = write_env(env, warehouse.upper()) if write else None
    tunnel, config = warehouse, None
    if primary:
        tunnel, config, env = f"{warehouse}_write", write_config(env, warehouse.upper()), primary
    prefix = f"MANIFEST_{warehouse.upper()}_DB_"
    host = env.get(prefix + "READONLY_HOST") or env.get(prefix + "HOST")
    user, password, database = (env.get(prefix + key) for key in ("USER", "PASSWORD", "NAME"))
    if not all((host, user, password, database)):
        raise ValueError("manifest configuration incomplete")
    timeout = float(env.get("MANIFEST_CONNECT_TIMEOUT", "5"))
    if not 0 < timeout <= 60:
        raise ValueError("invalid manifest timeout")
    options = dict(host=host, port=int(env.get(prefix + "PORT", "3306")), user=user,
                   password=password, database=database, connect_timeout=timeout,
                   read_timeout=timeout, write_timeout=timeout,
                   cursorclass=pymysql.cursors.DictCursor)
    enabled = (env.get(f"MANIFEST_{warehouse.upper()}_TUNNEL_ENABLED") or "false").lower()
    if enabled == "false":
        return pymysql.connect(**options)
    if enabled != "true":
        raise ValueError("invalid manifest tunnel configuration")
    from ..tunnel_manager import manager

    if config is None:
        config = _config(env, warehouse.upper())
        if config is None or config["local_port"] != options["port"]:
            raise ValueError("manifest tunnel destination mismatch")
    conn = pymysql.connect(**options, defer_connect=True)
    sock = manager.open_socket(tunnel, timeout=timeout)
    try:
        conn.connect(sock=sock)
    except BaseException:
        sock.close()
        raise
    return conn


def _lookup(warehouse, mawb, hawb):
    conn = _connect(warehouse)
    try:
        with conn.cursor() as cursor:
            if warehouse == "cas":
                # Pencocokan tanpa BINARY mempertahankan penggunaan indeks CAS.
                fields = CAS_FIELDS
                source = (
                    "FROM `tpsonline_cas`.`nvocc_detil` "
                    "WHERE `NO_MASTER_BL_AWB` = %s AND `no_host_bl_awb` = %s LIMIT 1"
                )
            else:
                fields = FIELDS
                source = (
                    "FROM imp_hostawb WHERE BINARY MasterAWB = BINARY %s AND BINARY HostAWB = BINARY %s"
                    " ORDER BY noid DESC LIMIT 1"
                )
            columns = ", ".join(f"`{column}`" for column in fields)
            if warehouse == "cas":
                columns += ", `ID_DETIL`"
            try:
                cursor.execute(f"SELECT {columns}, `created_at` {source}", (mawb, hawb))
            except Exception as exc:
                # Older manifest schemas can omit created_at.
                if not exc.args or exc.args[0] != 1054 or "created_at" not in str(exc):
                    raise
                cursor.execute(f"SELECT {columns} {source}", (mawb, hawb))
            row = cursor.fetchone()
            if not row:
                return None
            result = {**{name: row[column] for column, name in fields.items()}, "created_at": row.get("created_at")}
            if warehouse == "cas" and row.get("ID_DETIL"):
                cursor.execute(
                    "SELECT `URAIAN_BARANG` FROM `tpsonline_cas`.`nvocc_barang` "
                    "WHERE `ID_DETIL` = %s ORDER BY `id`",
                    (row["ID_DETIL"],),
                )
                descriptions = ((item["URAIAN_BARANG"] or "").strip() for item in cursor.fetchall())
                result["description_goods"] = "\n".join(dict.fromkeys(text for text in descriptions if text)) or None
            if warehouse == "cas" and row.get("NOMOR_AJU"):
                cursor.execute(
                    "SELECT `TGL_BC_11` FROM `tpsonline_cas`.`nvocc_header` "
                    "WHERE `NOMOR_AJU` = %s ORDER BY `id` DESC LIMIT 1",
                    (row["NOMOR_AJU"],),
                )
                header = cursor.fetchone()
                result["date_of_flight"] = header["TGL_BC_11"] if header else None
            return result
    finally:
        conn.close()


async def fetch_manifest(warehouse, mawb, hawb):
    if not mawb or not mawb.strip() or not hawb or not hawb.strip():
        return {"status": "missing_numbers", "data": None}
    try:
        row = await asyncio.to_thread(_lookup, warehouse, mawb.strip(), hawb.strip())
    except Exception:
        return {"status": "unavailable", "data": None}
    return {"status": "found" if row is not None else "not_found", "data": row}


def _lookup_cas_bc11(mawbs):
    placeholders = ", ".join(["%s"] * len(mawbs))
    conn = _connect("cas")
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                f"""SELECT d.no_bl_awb AS mawb, TRIM(h.no_bc11) AS bc11
                    FROM tpsonline_cas.mohon_plp_det AS d
                    JOIN tpsonline_cas.mohon_plp AS h ON h.id_mohon = d.id_mohon
                    WHERE d.no_bl_awb IN ({placeholders}) AND TRIM(h.no_bc11) <> ''
                    ORDER BY h.id_mohon DESC, d.id DESC""",
                mawbs,
            )
            numbers = {}
            for row in cursor.fetchall():
                numbers.setdefault(row["mawb"].strip().upper(), row["bc11"])
            return numbers
    finally:
        conn.close()


async def fetch_cas_bc11(mawbs):
    keys = sorted({mawb.strip().upper() for mawb in mawbs if mawb and mawb.strip()})
    if not keys:
        return {}
    try:
        return await asyncio.to_thread(_lookup_cas_bc11, keys)
    except Exception as exc:
        logger.warning("CAS BC11 lookup unavailable: %s", type(exc).__name__)
        return {}


def _search_cas_bc11(number, *, suggestions=False):
    column = "TRIM(h.no_bc11)" if suggestions else "d.no_bl_awb"
    condition = "LOWER(TRIM(h.no_bc11)) LIKE %s ESCAPE '!'" if suggestions else "TRIM(h.no_bc11) = %s"
    order_limit = "ORDER BY value LIMIT 10" if suggestions else ""
    value = (
        "%" + number.lower().replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
        if suggestions else number
    )
    conn = _connect("cas")
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                f"""SELECT DISTINCT {column} AS value
                   FROM tpsonline_cas.mohon_plp AS h
                   JOIN tpsonline_cas.mohon_plp_det AS d ON d.id_mohon = h.id_mohon
                   WHERE {condition} AND d.no_bl_awb <> '' AND TRIM(h.no_bc11) <> ''
                     AND NOT EXISTS (
                         SELECT 1
                         FROM tpsonline_cas.mohon_plp_det AS newer
                         JOIN tpsonline_cas.mohon_plp AS header ON header.id_mohon = newer.id_mohon
                         WHERE newer.no_bl_awb = d.no_bl_awb AND header.id_mohon > h.id_mohon
                           AND TRIM(header.no_bc11) <> ''
                     )
                   {order_limit}""",
                (value,),
            )
            values = [row["value"] for row in cursor.fetchall()]
            return values if suggestions else sorted({value.strip().upper() for value in values})
    finally:
        conn.close()


async def search_cas_bc11(number):
    return await asyncio.to_thread(_search_cas_bc11, number)


async def suggest_cas_bc11(query):
    return await asyncio.to_thread(_search_cas_bc11, query, suggestions=True)


def _decode(value):
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else value


def _search_bgd_bc11(number, *, suggestions=False):
    """BGD keeps BC11 per HAWB row: matching (MAWB, HAWB) pairs on their newest row, or BC11 suggestions."""
    conn = _connect("bgd")
    try:
        with conn.cursor() as cursor:
            if suggestions:
                pattern = "%" + number.lower().replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
                cursor.execute(
                    """SELECT DISTINCT TRIM(bc11) AS value FROM imp_hostawb
                       WHERE TRIM(bc11) <> '' AND LOWER(TRIM(bc11)) LIKE %s ESCAPE '!'
                       ORDER BY value LIMIT 10""",
                    (pattern,),
                )
                return [_decode(row["value"]) for row in cursor.fetchall()]
            cursor.execute(
                """SELECT DISTINCT BINARY m.MasterAWB AS mawb, BINARY m.HostAWB AS hawb
                   FROM imp_hostawb m
                   WHERE m.MasterAWB <> '' AND m.HostAWB <> '' AND TRIM(m.bc11) = %s
                     AND NOT EXISTS (
                         SELECT 1 FROM imp_hostawb newer
                         WHERE newer.MasterAWB=m.MasterAWB AND newer.HostAWB=m.HostAWB
                           AND BINARY newer.MasterAWB=BINARY m.MasterAWB
                           AND BINARY newer.HostAWB=BINARY m.HostAWB AND newer.noid>m.noid
                     )""",
                (number,),
            )
            return sorted({(_decode(row["mawb"]).strip(), _decode(row["hawb"]).strip()) for row in cursor.fetchall()})
    finally:
        conn.close()


async def search_bgd_bc11(number):
    return await asyncio.to_thread(_search_bgd_bc11, number)


async def suggest_bgd_bc11(query):
    return await asyncio.to_thread(_search_bgd_bc11, query, suggestions=True)


def _mawb_lookup(warehouse, hawb):
    """Distinct MAWB milik satu HAWB menurut manifest (read-only)."""
    conn = _connect(warehouse)
    try:
        with conn.cursor() as cursor:
            if warehouse == "cas":
                sql = ("SELECT DISTINCT `NO_MASTER_BL_AWB` AS mawb "
                       "FROM `tpsonline_cas`.`nvocc_detil` WHERE `no_host_bl_awb` = %s LIMIT 5")
            else:
                sql = ("SELECT DISTINCT BINARY `MasterAWB` AS mawb FROM imp_hostawb "
                       "WHERE BINARY `HostAWB` = BINARY %s LIMIT 5")
            cursor.execute(sql, (hawb,))
            return [
                row["mawb"].decode("utf-8", "replace") if isinstance(row["mawb"], bytes) else str(row["mawb"])
                for row in cursor.fetchall()
            ]
    finally:
        conn.close()


async def mawb_candidates(warehouse, hawb):
    """Kandidat MAWB dari manifest; None bila manifest tidak terjangkau."""
    try:
        return await asyncio.to_thread(_mawb_lookup, warehouse, hawb.strip())
    except Exception:
        return None


def _flight_search(warehouse, query, *, suggestions):
    pattern = "%" + query.lower().replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
    conn = _connect(warehouse)
    try:
        with conn.cursor() as cursor:
            if suggestions:
                cursor.execute(
                    """SELECT DISTINCT FlightNo AS value FROM imp_hostawb
                       WHERE FlightNo <> '' AND LOWER(FlightNo) LIKE %s ESCAPE '!'
                       ORDER BY value LIMIT 10""",
                    (pattern,),
                )
                return [row["value"] for row in cursor.fetchall()]
            cursor.execute(
                """SELECT DISTINCT BINARY m.MasterAWB AS mawb, BINARY m.HostAWB AS hawb
                   FROM imp_hostawb m
                   WHERE m.MasterAWB <> '' AND m.HostAWB <> '' AND LOWER(m.FlightNo) LIKE %s ESCAPE '!'
                     AND NOT EXISTS (
                         SELECT 1 FROM imp_hostawb newer
                         WHERE newer.MasterAWB=m.MasterAWB AND newer.HostAWB=m.HostAWB
                           AND BINARY newer.MasterAWB=BINARY m.MasterAWB
                           AND BINARY newer.HostAWB=BINARY m.HostAWB AND newer.noid>m.noid
                     )""",
                (pattern,),
            )
            return [
                tuple(value.decode("utf-8", "replace") if isinstance(value, bytes) else value
                      for value in (row["mawb"], row["hawb"]))
                for row in cursor.fetchall()
            ]
    finally:
        conn.close()


async def search_flights(warehouse, query, *, suggestions=False):
    # The CAS manifest schema has no flight number field.
    if warehouse == "cas":
        return []
    return await asyncio.to_thread(_flight_search, warehouse, query, suggestions=suggestions)


def _search_flight_dates(warehouse, first, last):
    """(MAWB, HAWB) pairs whose flight date, as shown in the manifest detail, lies in the inclusive range."""
    conn = _connect(warehouse)
    try:
        with conn.cursor() as cursor:
            if warehouse == "cas":
                cursor.execute(
                    """SELECT DISTINCT d.NO_MASTER_BL_AWB AS mawb, d.NO_HOST_BL_AWB AS hawb
                       FROM tpsonline_cas.nvocc_header h
                       JOIN tpsonline_cas.nvocc_detil d ON d.NOMOR_AJU = h.NOMOR_AJU
                       WHERE h.TGL_BC_11 BETWEEN %s AND %s""",
                    (f"{first:%Y%m%d}", f"{last:%Y%m%d}"),
                )
            else:
                cursor.execute(
                    """SELECT DISTINCT BINARY m.MasterAWB AS mawb, BINARY m.HostAWB AS hawb
                       FROM imp_hostawb m
                       WHERE m.DateOfFlight BETWEEN %s AND %s
                         AND NOT EXISTS (
                             SELECT 1 FROM imp_hostawb newer
                             WHERE newer.MasterAWB=m.MasterAWB AND newer.HostAWB=m.HostAWB
                               AND BINARY newer.MasterAWB=BINARY m.MasterAWB
                               AND BINARY newer.HostAWB=BINARY m.HostAWB AND newer.noid>m.noid
                         )""",
                    (first.isoformat(), last.isoformat()),
                )
            pairs = {tuple(str(_decode(row[key]) or "").strip() for key in ("mawb", "hawb")) for row in cursor.fetchall()}
            return sorted(pair for pair in pairs if all(pair))
    finally:
        conn.close()


async def search_flight_dates(warehouse, first, last):
    return await asyncio.to_thread(_search_flight_dates, warehouse, first, last)


def _awb_source(warehouse):
    """(SELECT, AWB key columns, flight key columns, newest-first order) of a warehouse's manifest."""
    if warehouse == "cas":
        source = """
            SELECT d.NO_MASTER_BL_AWB AS mawb, d.NO_HOST_BL_AWB AS hawb,
                   d.JUMLAH_KEMASAN AS quantity, h.TGL_BC_11 AS flight_date,
                   h.NO_VOYAGE AS flight, h.NO_BC_11 AS bc11
            FROM tpsonline_cas.nvocc_header h
            JOIN tpsonline_cas.nvocc_detil d ON d.NOMOR_AJU=h.NOMOR_AJU
        """
        awbs = "(d.NO_MASTER_BL_AWB, d.NO_HOST_BL_AWB)"
        flights = "(h.TGL_BC_11, COALESCE(TRIM(h.NO_VOYAGE), ''), COALESCE(TRIM(h.NO_BC_11), ''))"
        return source, awbs, flights, "h.id DESC, d.id DESC"
    source = """
        SELECT MasterAWB AS mawb, HostAWB AS hawb, Quantity AS quantity,
               DateOfFlight AS flight_date, FlightNo AS flight, bc11 FROM imp_hostawb
    """
    awbs = "(MasterAWB, HostAWB)"
    flights = "(DateOfFlight, COALESCE(TRIM(FlightNo), ''), COALESCE(TRIM(bc11), ''))"
    return source, awbs, flights, "noid DESC"


def _lookup_rows(cursor, warehouse, columns, keys):
    source, _, _, order = _awb_source(warehouse)
    width = len(keys[0])
    placeholders = ",".join(["(" + ",".join(["%s"] * width) + ")"] * len(keys))
    cursor.execute(
        f"{source} WHERE {columns} IN ({placeholders}) ORDER BY {order}",
        tuple(value for key in keys for value in key),
    )
    return cursor.fetchall()


def _manifest_quantities(warehouse, pairs):
    """Newest manifest package count per (MAWB, HAWB); pairs missing from the manifest are left out."""
    _, awbs, _, _ = _awb_source(warehouse)
    selected = set(pairs)
    quantities = {}
    conn = _connect(warehouse)
    try:
        with conn.cursor() as cursor:
            for start in range(0, len(pairs), 250):
                for row in _lookup_rows(cursor, warehouse, awbs, pairs[start:start + 250]):
                    pair = manifest_pair(row)
                    if pair in selected:
                        quantities.setdefault(pair, row["quantity"])
    finally:
        conn.close()
    return quantities


async def fetch_manifest_quantities(warehouse, pairs):
    """Package counts for stripped (MAWB, HAWB) pairs in one batched query; None when the manifest is unreachable."""
    pairs = sorted(set(pairs))
    if not pairs:
        return {}
    try:
        return await asyncio.to_thread(_manifest_quantities, warehouse, pairs)
    except Exception as exc:  # noqa: BLE001 — the dashboard shows the MAWBs as unavailable instead
        logger.warning("manifest quantities unavailable: %s", type(exc).__name__)
        return None


def _newest_flights(cursor, warehouse, pairs):
    """Flight of each (MAWB, HAWB) according to its newest manifest row."""
    _, awbs, _, _ = _awb_source(warehouse)
    selected = set(pairs)
    assigned = {}
    for start in range(0, len(pairs), 250):
        for row in _lookup_rows(cursor, warehouse, awbs, pairs[start:start + 250]):
            pair = manifest_pair(row)
            if pair in selected:
                assigned.setdefault(pair, manifest_flight(row))
    return assigned


def _manifest_flights(warehouse, pairs):
    conn = _connect(warehouse)
    try:
        with conn.cursor() as cursor:
            return _newest_flights(cursor, warehouse, pairs)
    finally:
        conn.close()


async def fetch_manifest_flights(warehouse, pairs):
    return await asyncio.to_thread(_manifest_flights, warehouse, pairs)


def _captured_flight_manifest(warehouse, pairs):
    _, _, flights, _ = _awb_source(warehouse)
    manifest_rows = []
    conn = _connect(warehouse)
    try:
        with conn.cursor() as cursor:
            assigned = _newest_flights(cursor, warehouse, pairs)
            flight_keys = sorted({key for key in assigned.values() if key[0]})
            for start in range(0, len(flight_keys), 100):
                manifest_rows.extend(_lookup_rows(cursor, warehouse, flights, flight_keys[start:start + 100]))
    finally:
        conn.close()
    return assigned, manifest_rows


def manifest_pair(row):
    return tuple(str(row[field] or "").strip() for field in ("mawb", "hawb"))


def manifest_flight(row):
    return tuple(str(row[field] or "").strip() for field in ("flight_date", "flight", "bc11"))


async def fetch_captured_flight_manifest(warehouse, pairs):
    return await asyncio.to_thread(_captured_flight_manifest, warehouse, pairs)
