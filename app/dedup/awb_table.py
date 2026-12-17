"""Queries for the paginated AWB workspace, shared by both stores."""

import json
from datetime import UTC

GROUP_KEYS = (
    "COALESCE(TRIM(a.awb_number), '')",
    "COALESCE(TRIM(a.hawb_number), '')",
    "CASE WHEN TRIM(a.awb_number) <> '' AND TRIM(a.hawb_number) <> '' THEN 0 ELSE a.id END",
)
CEISA_STATUS = "UPPER(COALESCE(status_ceisa, 'queued'))"


def contains(value):
    return "%" + value.lower().replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"


def page_query(*, postgres, warehouse, grouped, page, limit, mawb, hawb, clearance, start, end,
               flight_pairs, bc11_mawbs=None, status_ceisa="", oversized=False):
    schema = "cv." if postgres else ""
    awb = f"{schema}awb"
    parcel = f"{schema}parcel_identity"
    types = f"{schema}clearance_type"
    params = []

    def bind(value):
        params.append(value)
        return f"${len(params)}" if postgres else f"?{len(params)}"

    conditions = []
    for column, value in (("awb_number", mawb), ("hawb_number", hawb)):
        if value:
            conditions.append(f"LOWER(a.{column}) LIKE {bind(contains(value))} ESCAPE '!'")
    if clearance:
        conditions.append(f"""EXISTS (
            SELECT 1 FROM {types} c
            WHERE c.warehouse={bind(warehouse)} AND c.hawb=a.hawb_number
              AND LOWER(c.clearance_type) LIKE {bind(contains(clearance))} ESCAPE '!'
        )""")
    if bc11_mawbs is not None:
        if postgres:
            conditions.append(f"UPPER(TRIM(a.awb_number)) = ANY({bind(bc11_mawbs)}::text[])")
        else:
            conditions.append(
                f"UPPER(TRIM(a.awb_number)) IN (SELECT value FROM json_each({bind(json.dumps(bc11_mawbs))}))"
            )
    flight_cte = ""
    if flight_pairs is not None:
        if postgres:
            arg = bind(json.dumps([{"mawb": m, "hawb": h} for m, h in flight_pairs]))
            source = f"SELECT mawb, hawb FROM jsonb_to_recordset({arg}::jsonb) AS f(mawb text, hawb text)"
        else:
            arg = bind(json.dumps(flight_pairs))
            source = f"SELECT json_extract(value, '$[0]') AS mawb, json_extract(value, '$[1]') AS hawb FROM json_each({arg})"
        flight_cte = f"flight_matches AS ({source}),"
        conditions.append("""(TRIM(a.awb_number), TRIM(a.hawb_number)) IN
            (SELECT mawb, hawb FROM flight_matches)""")

    piece_conditions = []
    if status_ceisa:
        piece_conditions.append(f"{CEISA_STATUS} = {bind(status_ceisa)}")
    if start is not None or end is not None:
        time_column = "p.created_at" if postgres else "julianday(p.created_at)"
        checks = ["p.id=a.parcel_id", "(NULLIF(p.crop_ref, '') IS NOT NULL OR NULLIF(p.crop_ref_side, '') IS NOT NULL)"]
        for op, value in ((">=", start), ("<", end)):
            if value is not None:
                arg = bind(value if postgres else value.astimezone(UTC).isoformat())
                checks.append(f"{time_column} {op} {arg if postgres else f'julianday({arg})'}")
        piece_conditions.append(f"EXISTS (SELECT 1 FROM {parcel} p WHERE {' AND '.join(checks)})")
    if oversized:
        piece_conditions.append(f"EXISTS (SELECT 1 FROM {parcel} p WHERE p.id=a.parcel_id AND p.oversized_cargo = TRUE)")
    if not grouped:
        conditions.extend(piece_conditions)

    predicate = " AND ".join(conditions) or "1=1"
    page_limit = bind(limit)
    offset = bind((page - 1) * limit)
    if not grouped:
        return f"""
            WITH {flight_cte} totals AS (SELECT COUNT(*) AS records FROM {awb} a WHERE {predicate}),
            selected AS (
                SELECT a.* FROM {awb} a WHERE {predicate}
                ORDER BY a.id DESC LIMIT {page_limit} OFFSET {offset}
            )
            SELECT selected.*, totals.records, totals.records AS row_count
            FROM totals LEFT JOIN selected ON TRUE ORDER BY selected.id DESC
        """, params

    projection = ", ".join(f"{key} AS key{i}" for i, key in enumerate(GROUP_KEYS))
    key_join = " AND ".join(f"{key}=s.key{i}" for i, key in enumerate(GROUP_KEYS))
    having = (
        f"HAVING MAX(CASE WHEN {' AND '.join(piece_conditions)} THEN 1 ELSE 0 END)=1"
        if piece_conditions else ""
    )
    return f"""
        WITH {flight_cte} group_counts AS (
            SELECT {projection}, MAX(a.id) AS last_id, COUNT(*) AS records
            FROM {awb} a WHERE {predicate} GROUP BY {', '.join(GROUP_KEYS)} {having}
        ), totals AS (
            SELECT COUNT(*) AS row_count, COALESCE(SUM(records), 0) AS records FROM group_counts
        ), selected AS (
            SELECT * FROM group_counts ORDER BY last_id DESC LIMIT {page_limit} OFFSET {offset}
        ), page_items AS (
            SELECT a.* FROM selected s JOIN {awb} a ON {key_join} WHERE {predicate}
        )
        SELECT page_items.*, totals.records, totals.row_count
        FROM totals LEFT JOIN page_items ON TRUE ORDER BY page_items.id DESC
    """, params


def suggestion_query(field, *, postgres):
    schema = "cv." if postgres else ""
    params = ("$1", "$2") if postgres else ("?1", "?2")
    column, table = {
        "mawb": ("awb_number", "awb"),
        "hawb": ("hawb_number", "awb"),
        "clearance": ("clearance_type", "clearance_type"),
        "status_ceisa": (CEISA_STATUS, "awb"),
    }[field]
    constraint = f"AND warehouse={params[1]}" if field == "clearance" else ""
    return f"""SELECT DISTINCT {column} AS value FROM {schema}{table}
        WHERE {column} <> '' AND LOWER({column}) LIKE {params[0]} ESCAPE '!' {constraint}
        ORDER BY value LIMIT 10"""
