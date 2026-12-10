"""Rescan inbox and Firebase Cloud Messaging delivery."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from .awb.router import _dump
from .dedup.pg_store import PgVectorStore
from .security import identity, require_operator, session_claims
from .warehouse import current_warehouse, warehouse_context

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/notifications", tags=["notifications"], dependencies=[Depends(require_operator)])
SDK_URL = "https://www.gstatic.com/firebasejs/11.10.0"
TITLE = "Xray Cargo"
BODY = "Ada pengajuan rescan X-ray baru."


class Device(BaseModel):
    token: str = Field(min_length=20, max_length=4096, pattern=r"^[A-Za-z0-9_:.\-]+$")
    platform: Literal["web", "android"]


def push_enabled(settings, store):
    return isinstance(store, PgVectorStore) and bool(settings.fcm_enabled and settings.fcm_project)


@router.get("")
async def inbox(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    count, rows = await request.app.state.store.list_rescan_notifications(identity(request)["email"])
    return {"unread_count": count, "items": [
        {"notification_id": notification_id, "read_at": read_at, **_dump(item)}
        for notification_id, read_at, item in rows
    ]}


@router.post("/read/{awb_id}", status_code=204)
async def mark_read(awb_id: int, request: Request):
    await request.app.state.store.mark_rescan_notification_read(awb_id, identity(request)["email"])
    return Response(status_code=204)


@router.get("/config")
async def config(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    settings = request.app.state.settings
    enabled = push_enabled(settings, request.app.state.store)
    return {
        "android": enabled,
        "web": enabled and all((settings.fcm_web_api_key, settings.fcm_web_sender_id,
                                settings.fcm_web_app_id, settings.fcm_web_vapid_key)),
        "vapidKey": settings.fcm_web_vapid_key if enabled else "",
        "firebase": {
            "apiKey": settings.fcm_web_api_key,
            "projectId": settings.fcm_project,
            "messagingSenderId": settings.fcm_web_sender_id,
            "appId": settings.fcm_web_app_id,
        } if enabled else None,
    }


@router.put("/device", status_code=204)
async def register_device(device: Device, request: Request):
    store = request.app.state.store
    if not push_enabled(request.app.state.settings, store):
        raise HTTPException(503, "Push notification belum aktif.")
    claims = session_claims(request)
    if claims is None:
        raise HTTPException(401, "authentication required")
    await store._run(
        """INSERT INTO cv.notification_device
             (token, platform, email, warehouse, session_id, session_version, expires_at)
           VALUES ($1, $2, $3, $4, $5, $6, $7)
           ON CONFLICT (token) DO UPDATE SET platform=EXCLUDED.platform, email=EXCLUDED.email,
             warehouse=EXCLUDED.warehouse, session_id=EXCLUDED.session_id,
             session_version=EXCLUDED.session_version, expires_at=EXCLUDED.expires_at,
             registered_at=CASE WHEN cv.notification_device.session_id=EXCLUDED.session_id
               THEN cv.notification_device.registered_at ELSE now() END""",
        device.token, device.platform, claims["sub"], current_warehouse(), claims["jti"],
        claims.get("ver", 0), datetime.fromtimestamp(claims["exp"], UTC),
    )
    return Response(status_code=204)


async def remove_session_devices(store, session_id):
    if isinstance(store, PgVectorStore):
        await store._run("DELETE FROM cv.notification_device WHERE session_id=$1", session_id)


async def renew_session_devices(store, previous_id, claims):
    if isinstance(store, PgVectorStore):
        await store._run(
            "UPDATE cv.notification_device SET session_id=$2, expires_at=$3 WHERE session_id=$1",
            previous_id, claims["jti"], datetime.fromtimestamp(claims["exp"], UTC),
        )


def worker_script():
    script = Path(__file__).with_name("notification_worker.js").read_text()
    return Response(script.replace("__FIREBASE_SDK_URL__", SDK_URL), media_type="application/javascript",
                    headers={"Cache-Control": "no-cache"})


async def send_pending(store, sender):
    event = await store._runrow(
        """WITH pending AS (
               SELECT id FROM cv.notification WHERE push_after <= now()
               ORDER BY push_after, id LIMIT 1 FOR UPDATE SKIP LOCKED
           )
           UPDATE cv.notification n SET push_after=now()+interval '3 minutes',
             push_attempts=n.push_attempts+1 FROM pending WHERE n.id=pending.id RETURNING n.*""",
    )
    if event is None:
        return False
    scope = warehouse_context.set(event["warehouse"])
    try:
        active = await store._runrow(
            "SELECT hawb_number, part, total FROM cv.awb WHERE id=$1 AND status='RESCAN' AND rescan_requested_at=$2",
            event["awb_id"], event["created_at"],
        )
    finally:
        warehouse_context.reset(scope)
    retry = False
    if active and (datetime.now(UTC) - event["created_at"]).total_seconds() < 3600:
        devices = await store._run(
            """SELECT d.token, d.platform FROM cv.notification_device d
               JOIN cv.auth_users u ON u.email=d.email AND u.session_version=d.session_version
               WHERE d.warehouse=$1 AND d.registered_at <= $2 AND d.expires_at > now()
                 AND u.active AND ((u.access=$1 AND u.role IN ('operator','bc'))
                     OR (u.access='all' AND u.role='multiple_warehouse'))
                 AND (u.menu_access IS NULL OR '/awb'=ANY(u.menu_access))
                 AND NOT EXISTS (SELECT 1 FROM cv.notification_delivery x
                                 WHERE x.notification_id=$3 AND x.token=d.token)""",
            event["warehouse"], event["created_at"], event["id"],
        )

        hawb = (active["hawb_number"] or "").strip()
        part, total = active["part"], active["total"]
        body = BODY
        if hawb:
            body = f"Rescan HAWB {hawb}"
            if part is not None:
                body += f" · Koli {part}"
                if total is not None:
                    body += f"/{total}"

        async def deliver(device):
            result = await sender.send(event, device, body)
            if result == "sent":
                await store._run(
                    """INSERT INTO cv.notification_delivery (notification_id, token)
                       SELECT $1, token FROM cv.notification_device WHERE token=$2
                       ON CONFLICT DO NOTHING""", event["id"], device["token"],
                )
            elif result == "expired":
                await store._run("DELETE FROM cv.notification_device WHERE token=$1", device["token"])
            return result == "retry"

        for index in range(0, len(devices), 10):
            outcomes = await asyncio.gather(*(deliver(device) for device in devices[index:index + 10]))
            retry = any(outcomes) or retry
    await store._run(
        """UPDATE cv.notification SET push_after=CASE WHEN $2 AND push_attempts < 5
              THEN now()+interval '1 minute' ELSE NULL END WHERE id=$1 AND push_attempts=$3""",
        event["id"], retry, event["push_attempts"],
    )
    return True


class FirebaseSender:
    def __init__(self, session, project):
        self.session = session
        self.url = f"https://fcm.googleapis.com/v1/projects/{project}/messages:send"

    async def send(self, event, device, body):
        data = {key: str(event[key]) for key in ("warehouse", "kind", "awb_id")}
        data.update(notification_id=str(event["id"]), title=TITLE, body=body)
        message = {"token": device["token"], "data": data}
        if device["platform"] == "android":
            message["notification"] = {"title": TITLE, "body": body}
            message["android"] = {
                "priority": "HIGH", "ttl": "300s",
                "notification": {"channel_id": "rescan", "tag": data["notification_id"]},
            }
        else:
            message["webpush"] = {"headers": {"TTL": "300"}}
        try:
            response = await asyncio.to_thread(self.session.post, self.url, json={"message": message}, timeout=10)
            if response.ok:
                return "sent"
            details = response.json().get("error", {}).get("details", [])
            if any(detail.get("errorCode") == "UNREGISTERED" for detail in details):
                return "expired"
            logger.warning("FCM rejected a request (HTTP %s)", response.status_code)
        except Exception:
            logger.warning("FCM request failed")
        return "retry"


async def run_push_worker(settings, store):
    import google.auth
    from google.auth.transport.requests import AuthorizedSession

    sender = None
    while True:
        try:
            if sender is None:
                options = {"scopes": ["https://www.googleapis.com/auth/firebase.messaging"]}
                if settings.fcm_credentials_file:
                    credentials, _ = await asyncio.to_thread(
                        google.auth.load_credentials_from_file, settings.fcm_credentials_file, **options,
                    )
                else:
                    credentials, _ = await asyncio.to_thread(google.auth.default, **options)
                sender = FirebaseSender(AuthorizedSession(credentials), settings.fcm_project)
            if not await send_pending(store, sender):
                await asyncio.sleep(4)
        except asyncio.CancelledError:
            if sender is not None:
                sender.session.close()
            raise
        except Exception as error:
            logger.warning("FCM worker will retry (%s)", type(error).__name__)
            await asyncio.sleep(30)
