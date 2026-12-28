"""Audit values shared by the Clearance Type persistence backends."""

import json
import re
from collections import Counter
from hashlib import sha256
from ipaddress import ip_address
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field

FIELDS = ("clearance_type", "tglawb", "nomor_aju", "pjt_code")
CONFLICT = "Impor dibatalkan. Ada data Clearance Type di luar kode PJT akun."
HEADER_COLUMNS = (
    "id, warehouse, uploader_email, uploader_role, pjt_code, filename, sha256, uploaded_at, "
    "client_ip, browser, device, user_agent, status, error, inserted, updated, unchanged, duplicates, import_type"
)
ROW_COLUMNS = "import_id, row_number, mawb, hawb, pjt_code, action, before_data, after_data, part"


class ExcelImportHistoryQuery(BaseModel):
    page: int = Field(1, ge=1, le=1_000_000)
    filename: str = Field("", max_length=255)
    uploader_email: str = Field("", max_length=254)
    pjt_code: str = Field("", max_length=128)
    warehouse: Literal["cas", "bgd"] | None = None
    status: Literal["saved", "rejected"] | None = None

    @property
    def offset(self):
        return (self.page - 1) * 20

    def conditions(self, bind, contains):
        clauses = []
        for column in ("filename", "uploader_email", "pjt_code"):
            value = getattr(self, column).strip()
            if value:
                clauses.append(f"LOWER({column}) LIKE {bind(contains(value))} ESCAPE '!'")
        for column in ("warehouse", "status"):
            value = getattr(self, column)
            if value:
                clauses.append(f"{column}={bind(value)}")
        return clauses


def import_metadata(request, filename, payload, uploaded_at):
    user = request.state.validated_user
    return (
        str(uuid4()), user["access"], user["email"], request.state.auth_role,
        request.state.label_pjt_code, (filename or "Excel")[:255].replace("\x00", ""),
        sha256(payload).hexdigest(), uploaded_at, *upload_client_metadata(request),
    )


def upload_client_metadata(request):
    # Use the ASGI peer address after the server's trusted-proxy processing.
    try:
        client_ip = str(ip_address(request.client.host)) if request.client else None
    except ValueError:
        client_ip = None
    agent = request.headers.get("user-agent", "").replace("\x00", "").strip()[:1024] or None
    if not agent:
        return client_ip, None, None, None
    browser = next((f"{name} {match[1]}" for name, pattern in (
        ("Edge", r"(?:EdgiOS|EdgA|Edg|Edge)/([\d.]+)"),
        ("Opera", r"(?:OPR|OPiOS)/([\d.]+)"),
        ("Samsung Internet", r"SamsungBrowser/([\d.]+)"),
        ("Firefox", r"(?:FxiOS|Firefox)/([\d.]+)"),
        ("Chrome", r"(?:CriOS|Chrome)/([\d.]+)"),
        ("Safari", r"Version/([\d.]+).*Safari/"),
    ) if (match := re.search(pattern, agent))), None)
    device = next((label for marker, label in (
        ("iPad", "iPad"), ("iPhone", "iPhone"), ("Android", "Android"),
        ("Windows", "Windows"), ("CrOS", "ChromeOS"), ("Macintosh", "Mac"), ("Linux", "Linux"),
    ) if marker in agent), None)
    return client_ip, browser, device, agent


def classify_rows(rows, duplicates, existing, pjt_code, error=None):
    writes = []
    audit = []
    for number, mawb, hawb, kind, date, aju, code in rows:
        before = existing.get((mawb, hawb))
        if error is not None:
            audit.append((number, mawb, hawb, code, "rejected", None, None))
            continue
        if before is not None and pjt_code is not None and before[-1] != pjt_code:
            raise ValueError(CONFLICT)
        after = (kind, date, aju, code)
        if before is not None:
            after = (kind, *(old if new is None else new for old, new in zip(before[1:], after[1:])))
        action = "inserted" if before is None else "unchanged" if before == after else "updated"
        if action != "unchanged":
            writes.append((mawb, hawb, *after))
        audit.append((
            number, mawb, hawb, after[-1], action,
            json.dumps(dict(zip(FIELDS, before))) if action == "updated" else None,
            json.dumps(dict(zip(FIELDS, after))) if action != "unchanged" else None,
        ))
    audit.extend((number, mawb, hawb, code, "duplicate", None, None)
                 for number, mawb, hawb, _, _, _, code in duplicates)
    return writes, audit


def cn1_aju_numbers(rows, writes, existing):
    """Find the effective CN1 numbers after applying the upload's updates."""
    changes = {(mawb, hawb): fields for mawb, hawb, *fields in writes}
    numbers = {}
    for number, mawb, hawb, *_ in rows:
        key = (mawb, hawb)
        kind, _, aju, _ = changes[key] if key in changes else existing[key]
        if kind.strip().upper() != "CN1" or not aju or not aju.strip():
            continue
        aju = aju.strip()
        if aju in numbers:
            raise ValueError(f"Nomor AJU {aju} duplikat untuk CN1 di baris {numbers[aju]} dan {number}.")
        numbers[aju] = number
    return numbers


def check_existing_cn1_aju(rows, numbers, matches):
    keys = {(mawb, hawb) for _, mawb, hawb, *_ in rows}
    for mawb, hawb, aju in matches:
        if (mawb, hawb) not in keys:
            raise ValueError(f"Baris {numbers[aju]}: Nomor AJU {aju} sudah dipakai oleh data CN1 lain di gudang ini.")


LABEL_FIELDS = ("pcs_mawb", "pcs_hawb", "airlines_name", "flight_no", "route")


def label_audit_key(row):
    return row[0], row[2], row[4]


def check_import_owner(rows, existing, owner):
    if owner is not None:
        for number, mawb, hawb, *_ in rows:
            current = existing.get((mawb, hawb))
            if current is not None and current["uploaded_by"] != owner:
                raise ValueError(f"Baris {number}: MAWB dan HAWB sudah terdaftar di luar akun ini.")


def classify_owned_label_rows(rows, records, row_codes, owner, error):
    existing = {(row["pjt_code"], *tuple(row)[:3]): row for row in records}
    groups = {}
    for row in rows:
        code = row_codes[row[0]]
        current = existing.get((code, *label_audit_key(row[1:])))
        if not error and current is not None and current["uploaded_by"] != owner:
            raise ValueError(f"Baris {row[0]}: label sudah terdaftar di luar akun ini.")
        groups.setdefault(code, []).append(row)
    snapshots = {}
    for (code, *key), row in existing.items():
        snapshots.setdefault(code, {})[tuple(key)] = tuple(row)[3:-2]
    writes, audit = [], []
    for code, group in groups.items():
        changed, details = classify_label_rows(group, snapshots.get(code, {}), code, error)
        writes.extend((*row, code) for row in changed)
        audit.extend(details)
    return writes, audit


def classify_label_rows(rows, existing, pjt_code, error):
    latest = {}
    audit = []
    for number, *row in rows:
        mawb, hawb, part = label_audit_key(row)
        if error:
            audit.append((number, mawb, hawb, pjt_code, "rejected", None, None, part))
            continue
        key = (mawb, hawb, part)
        if key in latest:
            audit.append((latest[key][0], mawb, hawb, pjt_code, "duplicate", None, None, part))
        latest[key] = (number, row)
    writes = []
    for key, (number, row) in latest.items():
        before = existing.get(key)
        after = (row[1], row[3], *row[5:])
        action = "inserted" if before is None else "unchanged" if before == after else "updated"
        if action != "unchanged":
            writes.append(row)
        audit.append((
            number, key[0], key[1], pjt_code, action,
            json.dumps(dict(zip(LABEL_FIELDS, before))) if action == "updated" else None,
            json.dumps(dict(zip(LABEL_FIELDS, after))) if action != "unchanged" else None,
            key[2],
        ))
    return writes, audit


def audit_values(metadata, audit, error, import_type="clearance"):
    counts = Counter(row[4] for row in audit)
    totals = {key: counts[key] for key in ("inserted", "updated", "unchanged")}
    totals["duplicates"] = counts["duplicate"]
    header = (*metadata, "saved" if error is None else "rejected", error, *totals.values(), import_type)
    details = [(metadata[0], *row) if import_type == "label" else (metadata[0], *row, 0) for row in audit]
    return header, details, totals
