"""WhatsApp notifications when a Live X-ray machine starts or stops streaming.

The watcher reads the same machine status as the Live Monitor cards (``machine_live_state``),
queues one message per matching recipient in ``cv.whatsapp_outbox``, and a single neonize
connection delivers them. WhatsApp trouble never touches the live frame path.
"""

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal, Protocol
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field, field_validator, model_validator

from .live_monitor import machine_live_state
from .security import identity
from .xray_machines import warehouse_machines

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/users/whatsapp", tags=["whatsapp"])

WAREHOUSES = ("cas", "bgd")
WIB = ZoneInfo("Asia/Jakarta")
MAX_ATTEMPTS = 5
RETRY_SECONDS = 60
PAGE_SIZE = 25
_PHONE = re.compile(r"^[1-9][0-9]{7,14}$")


def normalize_phone(value: str) -> str:
    """Accept 0812…, +62 812-…, 62812… and return international digits (62812…)."""
    digits = re.sub(r"[\s\-().]", "", value or "")
    if digits.startswith("+"):
        digits = digits[1:]
    elif digits.startswith("0"):
        digits = "62" + digits[1:]
    if not _PHONE.fullmatch(digits):
        raise ValueError("Nomor WhatsApp tidak valid. Contoh: 081234567890 atau 6281234567890.")
    return digits


# ---------------------------------------------------------------------------
# Live status transitions


@dataclass
class MachineEvent:
    kind: Literal["live_started", "live_stopped"]
    warehouse: str
    machine_id: str
    name: str
    at: float
    started_at: float | None = None
    last_frame_at: float | None = None


@dataclass
class _MachineState:
    announced: bool
    started_at: float | None = None
    offline_since: float | None = None


class LiveTransitions:
    """Turns periodic live/offline observations into start/stop events.

    A start is announced on the first live observation of a machine that is not announced.
    A stop is announced only after ``offline_seconds`` without frames, so short drops send nothing.
    Observations during the baseline (startup warm-up) set state without events, so a restart or
    deploy never notifies."""

    def __init__(self, offline_seconds: float):
        self.offline_seconds = offline_seconds
        self._machines: dict[tuple[str, str], _MachineState] = {}

    def observe(self, warehouse, machine_id, name, live: bool, last_frame: float, now: float,
                *, baseline: bool = False) -> MachineEvent | None:
        key = (warehouse, machine_id)
        state = self._machines.get(key)
        if state is None or baseline:
            self._machines[key] = _MachineState(announced=live, offline_since=None if live else now)
            return None
        if live:
            state.offline_since = None
            if state.announced:
                return None
            state.announced, state.started_at = True, now
            return MachineEvent("live_started", warehouse, machine_id, name, now)
        if state.offline_since is None:
            state.offline_since = now
        reference = last_frame or state.offline_since
        if not state.announced or now - reference < self.offline_seconds:
            return None
        event = MachineEvent("live_stopped", warehouse, machine_id, name, now,
                             started_at=state.started_at, last_frame_at=reference)
        state.announced, state.started_at = False, None
        return event


def _clock(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, WIB).strftime("%H:%M")


def _duration(seconds: float) -> str:
    minutes = max(0, round(seconds / 60))
    hours, minutes = divmod(minutes, 60)
    return f"{hours} jam {minutes} menit" if hours else f"{minutes} menit"


def event_message(event: MachineEvent, public_url: str = "") -> str:
    place = f"Gudang: {event.warehouse.upper()} · Mesin: {event.name}"
    if event.kind == "live_started":
        lines = ["🟢 Live X-ray aktif", place, f"Sejak {_clock(event.at)} WIB"]
    else:
        detail = f"Frame terakhir {_clock(event.last_frame_at or event.at)} WIB"
        if event.started_at is not None and event.last_frame_at is not None:
            detail += f" · aktif {_duration(event.last_frame_at - event.started_at)}"
        lines = ["🔴 Live X-ray berhenti", place, detail]
    if public_url:
        lines.append(public_url.rstrip("/") + "/live")
    return "\n".join(lines)


TEST_MESSAGE = "✅ Tes notifikasi WhatsApp Xray Cargo berhasil.\nNomor ini akan menerima notifikasi Live X-ray."


# ---------------------------------------------------------------------------
# Storage (PostgreSQL)


def _recipient(row) -> dict:
    data = dict(row)
    data["warehouses"] = list(data.get("warehouses") or [])
    for key in ("created_at", "updated_at"):
        if data.get(key) is not None:
            data[key] = data[key].isoformat()
    return data


def _message(row) -> dict:
    data = dict(row)
    for key in ("send_after", "created_at", "sent_at"):
        if data.get(key) is not None:
            data[key] = data[key].isoformat()
    return data


class WhatsAppRepository:
    def __init__(self, store):
        self.store = store

    async def list_recipients(self) -> list[dict]:
        rows = await self.store._run("SELECT * FROM cv.whatsapp_recipient ORDER BY name, phone")
        return [_recipient(row) for row in rows]

    async def create_recipient(self, body: "RecipientIn", actor: str | None) -> dict | None:
        row = await self.store._runrow(
            """INSERT INTO cv.whatsapp_recipient (phone, name, warehouses, all_warehouses, notify_stop, active, created_by)
               VALUES ($1, $2, $3, $4, $5, $6, $7) ON CONFLICT (phone) DO NOTHING RETURNING *""",
            body.phone, body.name, body.warehouses, body.all_warehouses, body.notify_stop, body.active, actor,
        )
        return _recipient(row) if row else None

    async def update_recipient(self, recipient_id: int, body: "RecipientIn") -> dict | None:
        row = await self.store._runrow(
            """UPDATE cv.whatsapp_recipient SET phone=$2, name=$3, warehouses=$4, all_warehouses=$5,
                      notify_stop=$6, active=$7, updated_at=now()
               WHERE id=$1 AND NOT EXISTS (SELECT 1 FROM cv.whatsapp_recipient o WHERE o.phone=$2 AND o.id<>$1)
               RETURNING *""",
            recipient_id, body.phone, body.name, body.warehouses, body.all_warehouses, body.notify_stop, body.active,
        )
        return _recipient(row) if row else None

    async def phone_taken(self, phone: str, exclude_id: int | None = None) -> bool:
        row = await self.store._runrow(
            "SELECT 1 FROM cv.whatsapp_recipient WHERE phone=$1 AND id IS DISTINCT FROM $2", phone, exclude_id,
        )
        return row is not None

    async def delete_recipient(self, recipient_id: int) -> bool:
        return bool(await self.store._run("DELETE FROM cv.whatsapp_recipient WHERE id=$1 RETURNING id", recipient_id))

    async def enqueue_event(self, event: MachineEvent, body: str) -> int:
        rows = await self.store._run(
            """INSERT INTO cv.whatsapp_outbox (recipient_id, phone, kind, warehouse, machine_id, body)
               SELECT id, phone, $1::text, $2::text, $3::text, $4::text FROM cv.whatsapp_recipient
               WHERE active AND (all_warehouses OR $2::text = ANY(warehouses))
                 AND ($1::text = 'live_started' OR notify_stop)
               RETURNING id""",
            event.kind, event.warehouse, event.machine_id, body,
        )
        return len(rows)

    async def enqueue_test(self, phone: str, body: str) -> int:
        row = await self.store._runrow(
            """INSERT INTO cv.whatsapp_outbox (recipient_id, phone, kind, body)
               VALUES ((SELECT id FROM cv.whatsapp_recipient WHERE phone=$1), $1, 'test', $2) RETURNING id""",
            phone, body,
        )
        return row["id"]

    async def claim(self, max_age_minutes: float) -> dict | None:
        await self.store._run(
            """UPDATE cv.whatsapp_outbox SET status='failed', error='Kedaluwarsa: tidak terkirim dalam batas waktu.'
               WHERE status='pending' AND created_at < now() - $1::float8 * interval '1 minute'""",
            max_age_minutes,
        )
        row = await self.store._runrow(
            """WITH next AS (
                   SELECT id FROM cv.whatsapp_outbox WHERE status='pending' AND send_after <= now()
                   ORDER BY send_after, id LIMIT 1 FOR UPDATE SKIP LOCKED
               )
               UPDATE cv.whatsapp_outbox o SET attempts=o.attempts+1, send_after=now()+interval '2 minutes'
               FROM next WHERE o.id=next.id RETURNING o.*""",
        )
        return dict(row) if row else None

    async def mark_sent(self, message_id: int) -> None:
        await self.store._run(
            "UPDATE cv.whatsapp_outbox SET status='sent', sent_at=now(), error=NULL WHERE id=$1", message_id,
        )

    async def mark_error(self, message_id: int, error: str, *, final: bool, retry_seconds: float = RETRY_SECONDS) -> None:
        await self.store._run(
            """UPDATE cv.whatsapp_outbox SET error=$2, status=CASE WHEN $3 THEN 'failed' ELSE 'pending' END,
                      send_after=now() + $4::float8 * interval '1 second' WHERE id=$1""",
            message_id, error[:500], final, retry_seconds,
        )

    async def outbox_page(self, page: int, size: int = PAGE_SIZE) -> dict:
        rows = await self.store._run(
            """SELECT *, count(*) OVER () AS total FROM cv.whatsapp_outbox
               ORDER BY created_at DESC, id DESC LIMIT $1 OFFSET $2""",
            size, (page - 1) * size,
        )
        total = rows[0]["total"] if rows else 0
        return {"items": [_message({k: v for k, v in dict(row).items() if k != "total"}) for row in rows], "total": total}

    async def summary(self) -> dict:
        row = await self.store._runrow(
            """SELECT count(*) FILTER (WHERE status='pending') AS pending,
                      count(*) FILTER (WHERE status='failed' AND created_at > now() - interval '24 hours') AS failed_24h,
                      count(*) FILTER (WHERE status='sent' AND sent_at > now() - interval '24 hours') AS sent_24h
               FROM cv.whatsapp_outbox""",
        )
        return dict(row)


# ---------------------------------------------------------------------------
# WhatsApp connection


class Sender(Protocol):
    state: str
    phone: str | None
    error: str | None
    qr: str | None

    @property
    def connected(self) -> bool: ...

    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    async def send(self, phone: str, body: str) -> None: ...
    async def pair(self, phone: str) -> str: ...
    async def refresh_qr(self) -> str: ...
    async def logout(self) -> None: ...


class NeonizeSender:
    """One neonize (whatsmeow) client; the linked session lives in a local SQLite file."""

    def __init__(self, session_path: Path):
        self.session_path = Path(session_path)
        self.state = "stopped"
        self.phone: str | None = None
        self.error: str | None = None
        self.qr: str | None = None
        self._client = None
        self._pair_lock = asyncio.Lock()
        self._connection_ready = asyncio.Event()

    @property
    def connected(self) -> bool:
        return self.state == "connected"

    async def start(self) -> None:
        # Imported lazily: neonize needs libmagic and a native library only on hosts that send.
        from neonize.aioze.client import NewAClient
        from neonize.events import (
            ConnectedEv,
            ConnectFailureEv,
            DisconnectedEv,
            LoggedOutEv,
            PairStatusEv,
            StreamReplacedEv,
        )

        self.session_path.parent.mkdir(parents=True, exist_ok=True)
        client = NewAClient(str(self.session_path))
        self._connection_ready.clear()
        self._client, self.state, self.error, self.qr = client, "connecting", None, None

        async def on_qr(_, data: bytes):
            if self._client is client:
                self.state, self.qr = "unpaired", data.decode(errors="replace")
                self._connection_ready.set()

        async def on_connected(connected_client, _):
            if self._client is not client:
                return
            self.state, self.error, self.qr = "connected", None, None
            self._connection_ready.set()
            try:
                me = await connected_client.get_me()
                self.phone = me.JID.User or self.phone
            except Exception:  # noqa: BLE001 — the number is only informative
                logger.debug("WhatsApp get_me failed", exc_info=True)
            logger.info("WhatsApp connected as %s", self.phone)

        async def on_pair_status(_, event):
            if self._client is client and event.Error:
                self.error = f"Penautan gagal: {event.Error}"

        async def on_disconnected(_, __):
            if self._client is client:
                self._connection_ready.clear()
                self.qr = None
                if self.state == "connected":
                    self.state = "connecting"

        async def on_logged_out(_, __):
            if self._client is not client:
                return
            self.state, self.phone, self.error = "logged_out", None, "Perangkat dikeluarkan dari WhatsApp. Tautkan ulang."

        async def on_replaced(_, __):
            if self._client is not client:
                return
            self.state, self.error = "replaced", "Sesi WhatsApp dipakai di tempat lain."

        async def on_failure(_, event):
            if self._client is client:
                self.state, self.error = "error", f"Koneksi WhatsApp gagal: {event.Message or event.Reason}"
                self._connection_ready.set()

        client.qr(on_qr)
        client.event(ConnectedEv)(on_connected)
        client.event(PairStatusEv)(on_pair_status)
        client.event(DisconnectedEv)(on_disconnected)
        client.event(LoggedOutEv)(on_logged_out)
        client.event(StreamReplacedEv)(on_replaced)
        client.event(ConnectFailureEv)(on_failure)
        task = await client.connect()

        def finished(done: asyncio.Task):
            if not done.cancelled() and self._client is client:
                if done.exception() is not None:
                    self.state, self.error = "error", f"Koneksi WhatsApp berhenti: {done.exception()}"
                self._connection_ready.set()

        task.add_done_callback(finished)

    async def stop(self) -> None:
        client, self._client = self._client, None
        self.state = "stopped"
        if client is None:
            return
        try:
            await client.disconnect()
        except Exception:  # noqa: BLE001
            logger.debug("WhatsApp disconnect failed", exc_info=True)
        if client.connect_task is not None:
            client.connect_task.cancel()
            await asyncio.gather(client.connect_task, return_exceptions=True)

    async def send(self, phone: str, body: str) -> None:
        from neonize.utils.jid import build_jid

        if self._client is None or not self.connected:
            raise RuntimeError("WhatsApp belum terhubung")
        await self._client.send_message(build_jid(phone), body)

    async def pair(self, phone: str) -> str:
        async with self._pair_lock:
            if self.connected:
                raise RuntimeError("WhatsApp sudah tertaut. Keluarkan dulu sebelum menautkan nomor lain.")
            # A socket that can still issue a code may be close to expiring.
            code = await self._pair_with_fresh_connection(phone)
            self.phone, self.error = phone, None
            return code

    async def _pair_with_fresh_connection(self, phone: str) -> str:
        await self._refresh_pairing()
        return await self._client.PairPhone(phone, True)

    async def refresh_qr(self) -> str:
        async with self._pair_lock:
            if self.connected:
                raise RuntimeError("WhatsApp sudah tertaut.")
            return await self._refresh_pairing()

    async def _refresh_pairing(self) -> str:
        await self.stop()
        await self.start()
        try:
            await asyncio.wait_for(self._connection_ready.wait(), timeout=15)
        except TimeoutError as exc:
            self.state = "error"
            self.error = "Koneksi WhatsApp belum siap. Coba minta kode lagi."
            raise RuntimeError(self.error) from exc
        if self.connected:
            raise RuntimeError("WhatsApp sudah tertaut.")
        if not self.qr:
            raise RuntimeError(self.error or "Koneksi WhatsApp terputus. Coba minta kode lagi.")
        return self.qr

    async def logout(self) -> None:
        if self._client is not None and self.connected:
            await self._client.logout()
        await self.stop()
        self.phone = None
        await self.start()


# ---------------------------------------------------------------------------
# Service


class WhatsAppService:
    def __init__(self, app_state, config, repo: WhatsAppRepository, sender: Sender, clock=time.time):
        self.state = app_state
        self.config = config
        self.repo = repo
        self.sender = sender
        self.clock = clock
        self.transitions = LiveTransitions(config.offline_minutes * 60)
        self.started_at = clock()

    async def check_live(self) -> int:
        """One watcher pass over every machine; returns the number of queued messages."""
        now = self.clock()
        baseline = now - self.started_at < self.config.warmup_seconds
        queued = 0
        for warehouse in WAREHOUSES:
            for machine in await warehouse_machines(self.state.store, warehouse):
                live, last = machine_live_state(self.state, warehouse, machine["machine_id"])
                event = self.transitions.observe(warehouse, machine["machine_id"], machine["name"], live, last, now,
                                                 baseline=baseline)
                if event is not None:
                    count = await self.repo.enqueue_event(event, event_message(event, self.config.public_url))
                    logger.info("WhatsApp %s %s/%s queued for %d recipient(s)",
                                event.kind, warehouse, machine["machine_id"], count)
                    queued += count
        return queued

    async def send_next(self) -> bool:
        if not self.sender.connected:
            return False
        message = await self.repo.claim(self.config.max_age_minutes)
        if message is None:
            return False
        try:
            await self.sender.send(message["phone"], message["body"])
        except Exception as error:  # noqa: BLE001 — logged on the message and retried
            final = message["attempts"] >= MAX_ATTEMPTS
            await self.repo.mark_error(message["id"], str(error) or type(error).__name__, final=final)
            logger.warning("WhatsApp message %s failed (attempt %s): %s", message["id"], message["attempts"], error)
        else:
            await self.repo.mark_sent(message["id"])
        return True

    async def _watch(self):
        while True:
            try:
                await self.check_live()
            except Exception:  # noqa: BLE001 — the next pass retries
                logger.exception("WhatsApp live watcher failed")
            await asyncio.sleep(self.config.poll_seconds)

    async def _deliver(self):
        while True:
            try:
                sent = await self.send_next()
            except Exception:  # noqa: BLE001
                logger.exception("WhatsApp delivery failed")
                sent = False
                await asyncio.sleep(30)
            await asyncio.sleep(self.config.send_interval_seconds if sent else 3)

    async def run(self):
        try:
            await self.sender.start()
        except Exception as error:  # noqa: BLE001 — keep the watcher queueing while sending is broken
            self.sender.state, self.sender.error = "error", f"WhatsApp tidak dapat dijalankan: {error}"
            logger.exception("WhatsApp sender failed to start")
        try:
            await asyncio.gather(self._watch(), self._deliver())
        finally:
            await self.sender.stop()


def whatsapp_enabled(settings, store) -> bool:
    from .dedup.pg_store import PgVectorStore

    return bool(settings.whatsapp.enabled and settings.live_mirror.mode == "monitor" and isinstance(store, PgVectorStore))


# ---------------------------------------------------------------------------
# Admin API (under /api/users so only the global admin reaches it)


class RecipientIn(BaseModel):
    phone: str
    name: str = Field("", max_length=80)
    all_warehouses: bool = False
    warehouses: list[Literal["cas", "bgd"]] = Field(default_factory=list, max_length=8)
    notify_stop: bool = False
    active: bool = True

    @field_validator("phone")
    @classmethod
    def valid_phone(cls, value: str) -> str:
        return normalize_phone(value)

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def valid_scope(self):
        if self.all_warehouses:
            self.warehouses = []
        elif not self.warehouses:
            raise ValueError("Pilih minimal satu warehouse atau Semua warehouse.")
        else:
            self.warehouses = sorted(set(self.warehouses))
        return self


class PhoneIn(BaseModel):
    phone: str

    @field_validator("phone")
    @classmethod
    def valid_phone(cls, value: str) -> str:
        return normalize_phone(value)


def _admin(request: Request) -> dict:
    user = identity(request) or {}
    if user.get("role") != "admin":
        raise HTTPException(403, "forbidden")
    return user


def _repo(request: Request) -> WhatsAppRepository:
    _admin(request)
    repo = getattr(request.app.state, "whatsapp_repo", None)
    if repo is None:
        raise HTTPException(503, "Notifikasi WhatsApp membutuhkan database PostgreSQL.")
    return repo


def _service(request: Request) -> WhatsAppService:
    _admin(request)
    service = getattr(request.app.state, "whatsapp", None)
    if service is None:
        raise HTTPException(503, "Layanan WhatsApp belum diaktifkan di server (CV_WHATSAPP__ENABLED).")
    return service


@router.get("/status")
async def status(request: Request):
    _admin(request)
    service = getattr(request.app.state, "whatsapp", None)
    repo = getattr(request.app.state, "whatsapp_repo", None)
    config = request.app.state.settings.whatsapp
    result = {
        "enabled": service is not None,
        "state": service.sender.state if service else "disabled",
        "phone": service.sender.phone if service else None,
        "error": service.sender.error if service else None,
        "qr": service.sender.qr if service else None,
        "offline_minutes": config.offline_minutes,
    }
    if repo is not None:
        result.update(await repo.summary())
    return result


@router.post("/qr")
async def refresh_qr(request: Request):
    service = _service(request)
    try:
        await service.sender.refresh_qr()
    except Exception as error:  # noqa: BLE001 — shown to the admin
        raise HTTPException(409, str(error) or "QR gagal dimuat.") from error
    return {"ready": True}


@router.post("/pair")
async def pair(body: PhoneIn, request: Request):
    service = _service(request)
    try:
        code = await service.sender.pair(body.phone)
    except Exception as error:  # noqa: BLE001 — shown to the admin
        raise HTTPException(409, str(error) or "Penautan gagal.") from error
    return {"code": code, "phone": body.phone}


@router.post("/logout")
async def logout(request: Request):
    service = _service(request)
    await service.sender.logout()
    return {"state": service.sender.state}


@router.post("/test", status_code=202)
async def send_test(body: PhoneIn, request: Request):
    repo = _repo(request)
    message_id = await repo.enqueue_test(body.phone, TEST_MESSAGE)
    return {"id": message_id}


@router.get("/recipients")
async def list_recipients(request: Request):
    return await _repo(request).list_recipients()


@router.post("/recipients", status_code=201)
async def create_recipient(body: RecipientIn, request: Request):
    repo = _repo(request)
    saved = await repo.create_recipient(body, _admin(request).get("email"))
    if saved is None:
        raise HTTPException(409, "Nomor sudah terdaftar.")
    return saved


@router.put("/recipients/{recipient_id}")
async def update_recipient(recipient_id: int, body: RecipientIn, request: Request):
    repo = _repo(request)
    saved = await repo.update_recipient(recipient_id, body)
    if saved is None:
        if await repo.phone_taken(body.phone, recipient_id):
            raise HTTPException(409, "Nomor sudah terdaftar.")
        raise HTTPException(404, "Penerima tidak ditemukan.")
    return saved


@router.delete("/recipients/{recipient_id}", status_code=204)
async def delete_recipient(recipient_id: int, request: Request):
    if not await _repo(request).delete_recipient(recipient_id):
        raise HTTPException(404, "Penerima tidak ditemukan.")


@router.get("/outbox")
async def outbox(request: Request, page: int = Query(1, ge=1, le=10_000)):
    return await _repo(request).outbox_page(page)

