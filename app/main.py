"""FastAPI application factory and lifespan wiring."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from .auth_store import AuthStore, verify_password
from .awb.router import router as awb_router
from .awb.service import AwbService
from .awb.storage_history import StorageHistoryRecorder
from .config import Settings, load_settings
from .db_tunnel import db_tunnel
from .dedup.pg_store import PgVectorStore
from .dedup.review import router as review_router
from .dedup.service import DedupService
from .dedup.store import IdentityStore, import_legacy_xray_devices, make_store
from .embedding.registry import create_embedder
from .embedding.worker import EmbeddingWorker
from .events import EventBus
from .labels import router as labels_router
from .clearance import router as clearance_router
from .login_rate_limit import LoginRateLimiter
from .mfa import CHALLENGE_PATH, challenge_response, router as mfa_router
from .manifest_tunnels import manifest_tunnels
from .pipeline import Pipeline
from .notifications import (
    push_enabled, remove_session_devices, renew_session_devices,
    router as notifications_router, run_push_worker, worker_script,
)
from .menu_access import allowed_menus, api_allowed, granted_read_allowed, page_allowed
from .security import (
    COOKIE,
    REFRESH_AFTER,
    SESSION_SECONDS,
    current_session_user,
    identity,
    issue_session,
    login_response,
    public_user,
    require_operator,
    same_origin,
    session_claims,
    warehouse_user,
)
from .security_headers import add_security_headers
from .sources import SourceManager
from .warehouse import warehouse_context
from .whatsapp import NeonizeSender, WhatsAppRepository, WhatsAppService, whatsapp_enabled
from .whatsapp import router as whatsapp_router
from .xray_machines import HostMachineDefaults

logger = logging.getLogger(__name__)

UI_DIST = Path(__file__).parent.parent / "ui" / "dist"


class WarehouseSelection(BaseModel):
    warehouse: Literal["cas", "bgd"]


class Login(BaseModel):
    email: str
    password: str
    # Mobile builds that can answer an MFA challenge send this; older builds get a clear refusal instead.
    supports_mfa: bool = False


class WebLogin(Login):
    captcha_token: str = ""


class AccountCredentials(BaseModel):
    email: str | None = Field(None, max_length=254)
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str | None = Field(None, min_length=12, max_length=128)

    @field_validator("email")
    @classmethod
    def validate_email(cls, value):
        if value is None:
            return None
        value = value.strip().lower()
        if not re.fullmatch(r"[^\s/@]+@[^\s/@]+\.[^\s/@]+", value):
            raise ValueError("Email tidak valid.")
        return value


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()

    @asynccontextmanager
    async def backend_lifespan(app: FastAPI):
        if not settings.jwt_secret or len(settings.jwt_secret.encode()) < 32:
            raise RuntimeError("CV_JWT_SECRET must contain at least 32 bytes")
        if not settings.bootstrap_password:
            raise RuntimeError("CV_BOOTSTRAP_PASSWORD is required for initial user provisioning")
        # 1. embedder (refuses to start on failure, per spec)
        monitor = settings.live_mirror.mode == "monitor"
        worker = None
        if not monitor:
            embedder = create_embedder(settings.embedding)
            worker = EmbeddingWorker(embedder, settings.embedding)
            worker.start()
        # 2. identity store
        store: IdentityStore = make_store(settings)
        await store.initialize()
        await import_legacy_xray_devices(store, settings.xray_machine_dir)
        auth_store = AuthStore(settings, store)
        await auth_store.initialize()
        app.state.auth_store = auth_store
        # 3. services
        bus = EventBus()
        dedup = None if monitor else DedupService(settings, worker, store)
        awb = AwbService(settings, store)
        source_mgr = None if monitor else SourceManager(settings)
        pipeline = None if monitor else Pipeline(settings, dedup, bus, source_mgr)
        app.state.source_mgr = source_mgr
        # app state
        app.state.settings = settings
        app.state.worker = worker
        app.state.store = store
        app.state.dedup = dedup
        app.state.awb = awb
        app.state.bus = bus
        app.state.pipeline = pipeline
        settings.crop_dir.mkdir(parents=True, exist_ok=True)
        from .photo_sync import PhotoSync
        photo_sync = PhotoSync(settings, store)
        app.state.photo_sync = photo_sync
        if dedup is not None:
            dedup.photo_sync = photo_sync
        async def supervise_photo_sync():
            while True:
                try:
                    await photo_sync.run()
                    return
                except Exception:  # noqa: BLE001 — retry after transient outbox errors
                    logger.exception("photo sync worker stopped; retrying")
                    await asyncio.sleep(5)

        sync_task = asyncio.create_task(supervise_photo_sync()) if photo_sync.enabled else None

        pending_db_events: set[tuple[str, str]] = set()

        def publish_waiting_change(warehouse: str, event_type: str = "awb.waiting_changed") -> None:
            def flush() -> None:
                pending_db_events.discard(key)
                runtime = getattr(app.state, "warehouse_runtimes", {}).get(warehouse)
                if runtime is not None:
                    runtime.bus.publish_nowait(event_type, {})

            key = (warehouse, event_type)
            if event_type == "awb.waiting_changed":
                flush()  # the live AWB queue reacts immediately
            elif key not in pending_db_events:
                # Coalesce bursts (a CEISA batch updating rows one by one) into one event per second.
                pending_db_events.add(key)
                asyncio.get_running_loop().call_later(1.0, flush)

        app.state.awb_waiting_notifications = False

        def set_waiting_notifications_available(available: bool) -> None:
            app.state.awb_waiting_notifications = available
            for runtime in getattr(app.state, "warehouse_runtimes", {}).values():
                runtime.bus.publish_nowait("awb.waiting_live", {"available": available})

        awb_task = (asyncio.create_task(store.listen_for_awb_waiting_changes(
            publish_waiting_change, set_waiting_notifications_available,
        )) if isinstance(store, PgVectorStore) else None)
        logger.info(
            "cv-service ready (model=%s store=%s mode=%s)",
            embedder.name if worker is not None else "live-monitor",
            settings.dedup.store,
            settings.pipeline_mode,
        )
        fcm_task = asyncio.create_task(run_push_worker(settings, store)) if push_enabled(settings, store) else None
        app.state.whatsapp_repo = WhatsAppRepository(store) if isinstance(store, PgVectorStore) else None
        app.state.whatsapp = None
        whatsapp_task = None
        if whatsapp_enabled(settings, store):
            app.state.whatsapp = WhatsAppService(app.state, settings.whatsapp, app.state.whatsapp_repo,
                                                 NeonizeSender(settings.whatsapp.session_path))
            whatsapp_task = asyncio.create_task(app.state.whatsapp.run())
        from .live_monitor import watch_machine_status

        machine_task = (asyncio.create_task(watch_machine_status(app))
                        if settings.live_mirror.mode == "monitor" else None)
        # Only the central server writes to the warehouses; capture hosts share the same AWB tables.
        history_task = (asyncio.create_task(StorageHistoryRecorder(store).run())
                        if settings.live_mirror.mode == "monitor" and isinstance(store, PgVectorStore) else None)
        yield
        background_tasks = [task for task in (sync_task, awb_task, fcm_task, whatsapp_task, machine_task, history_task)
                            if task is not None]
        for task in background_tasks:
            task.cancel()
        await asyncio.gather(*background_tasks, return_exceptions=True)
        from .warehouse import warehouse_context
        for access, runtime in getattr(app.state, "warehouse_runtimes", {}).items():
            token = warehouse_context.set(access)
            try:
                if runtime.pipeline is not None:
                    await runtime.pipeline.stop_session()
                    runtime.source_mgr.close()
            finally:
                warehouse_context.reset(token)
        if pipeline is not None and "bgd" not in getattr(app.state, "warehouse_runtimes", {}):
            await pipeline.stop_session()
            source_mgr.close()
        if worker is not None:
            worker.stop()
        auth_store.close()
        await store.close()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
        async with manifest_tunnels(), db_tunnel(settings), backend_lifespan(app):
            yield

    # The API reference is served by app/api_docs.py to administrators only.
    app = FastAPI(title="cv-service", version="0.1.0", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.host_machine_defaults = HostMachineDefaults(settings.sqlite_path)
    app.state.revoked_jtis: set[str] = set()
    login_limiter = LoginRateLimiter()
    credentials_limiter = LoginRateLimiter()
    app.state.mfa_limiter = LoginRateLimiter()

    @app.middleware("http")
    async def protect(request: Request, call_next):
        path = request.url.path
        monitor = settings.live_mirror.mode == "monitor"
        if path.startswith("/api/live-monitor/publish/"):
            return await call_next(request)
        if path == "/api/sync/photos" and request.method in ("GET", "PUT"):
            from .photo_receiver import MAX_BYTES, _site
            try:
                _site(settings, request.headers.get("authorization"))
            except HTTPException as exc:
                return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
            if request.method == "PUT":
                length = request.headers.get("content-length", "")
                if not length.isascii() or not length.isdigit() or int(length) > MAX_BYTES + 65536:
                    return JSONResponse({"detail": "Request body too large or length missing"}, status_code=413)
            return await call_next(request)
        if path == "/api" or path.startswith("/api/") or path == "/crops" or path.startswith("/crops/"):
            if request.method not in ("GET", "HEAD", "OPTIONS") and not same_origin(request):
                return JSONResponse({"detail": "invalid origin"}, status_code=403)
            claims = session_claims(request)
            session_user = await current_session_user(request, claims)
            user = public_user(session_user) if session_user else None
            request.state.validated_user = user
            request.state.auth_role = session_user["role"] if session_user else None
            request.state.label_pjt_code = session_user.get("pjt_code") if session_user else None
            if path not in ("/api/auth/login", "/api/auth/web-login", "/api/auth/captcha", "/api/auth/session", "/api/auth/logout", CHALLENGE_PATH) and not user:
                return JSONResponse({"detail": "authentication required"}, status_code=401)
            if monitor and (path in ("/api/session/start", "/api/session/stop", "/api/sources")
                            or path.startswith("/api/dedup/")):
                return JSONResponse({"detail": "Capture disabled in Live Monitor mode"}, status_code=403)
            if monitor and user:
                user["live_monitor"] = True
            if user and user.get("role") == "admin":
                # Admins may read every API (used from the API reference) but only change accounts.
                reading = request.method in ("GET", "HEAD") and path.startswith("/api/")
                if not (reading or path.startswith("/api/auth/") or path == "/api/users" or path.startswith("/api/users/")):
                    return JSONResponse({"detail": "forbidden"}, status_code=403)
            if user and user.get("role") == "general_label_print" and not (
                path.startswith("/api/auth/") or api_allowed(
                    path, request.method, set(allowed_menus(user)) - {"/settings"},
                )
            ):
                return JSONResponse({"detail": "forbidden"}, status_code=403)
            if user and user.get("role") == "label_print":
                if not path.startswith("/api/auth/") and not (
                    granted_read_allowed(path, request.method, user)
                    or (request.method in ("GET", "HEAD") and path in ("/api/labels", "/api/labels/template", "/api/clearance-types", "/api/clearance-types/template"))
                    or (request.method == "POST" and path in ("/api/labels/import", "/api/labels/delete-many",
                        "/api/clearance-types/import", "/api/clearance-types/delete", "/api/clearance-types/delete-many")
                        and request.state.label_pjt_code)
                ):
                    return JSONResponse({"detail": "forbidden"}, status_code=403)
            if (user and user.get("role") != "admin" and path.startswith("/api/notifications")
                and "/awb" not in allowed_menus(user)):
                return JSONResponse({"detail": "forbidden"}, status_code=403)
            if user and user.get("role") == "bc":
                auth_path = path.startswith("/api/auth/")
                read_only = request.method in ("GET", "HEAD") and (
                    path.startswith("/crops/")
                    or path in {"/api/awb", "/api/awb/table", "/api/awb/table-suggestions", "/api/awb/rescans", "/api/awb/machines",
                                "/api/session/state", "/api/session/batches",
                                "/api/sync/status", "/api/sync/photo", "/api/labels", "/api/labels/template"}
                    or (path in ("/api/awb/waiting", "/api/live-monitor/machines", "/api/live-monitor/recent-captures")
                        and "/live" in allowed_menus(user))
                    or re.fullmatch(r"/api/awb/[0-9]+(?:/manifest)?", path)
                )
                allowed_post = request.method == "POST" and (
                    path in ("/api/awb/matrix/export", "/api/labels/import", "/api/labels/delete-many")
                    or re.fullmatch(r"/api/(?:awb/[0-9]+/rescan|notifications/read/[0-9]+)", path)
                )
                if not (auth_path or path in ("/api/notifications", "/api/notifications/config", "/api/notifications/device") or read_only or allowed_post or granted_read_allowed(path, request.method, user)):
                    return JSONResponse({"detail": "forbidden"}, status_code=403)
            if user and user.get("menu_access") is not None and not api_allowed(
                path, request.method, allowed_menus(user),
            ):
                return JSONResponse({"detail": "forbidden"}, status_code=403)
            if user and (path == "/crops" or path.startswith("/crops/")):
                crop = Path(path.removeprefix("/crops/")).parts
                is_cas_path = bool(crop) and crop[0].casefold() == "cas"
                if ".." in crop or (user["access"] == "bgd" and is_cas_path) or (user["access"] == "cas" and crop[:1] != ("cas",)):
                    return JSONResponse({"detail": "forbidden"}, status_code=403)
            if user:
                context_token = warehouse_context.set(user["access"])
                try:
                    response = await call_next(request)
                finally:
                    warehouse_context.reset(context_token)
                if ("set-cookie" not in response.headers
                    and path not in ("/api/auth/warehouse", "/api/auth/credentials", "/api/auth/logout",
                                     "/api/auth/login", "/api/auth/web-login", CHALLENGE_PATH, "/api/auth/mfa/setup")
                    and claims["exp"] - time.time() < REFRESH_AFTER):
                    # Sliding refresh: sesi aktif tidak pernah kedaluwarsa;
                    # masa berlaku mutlak tetap 3 bulan per token.
                    token, fresh = issue_session(settings, session_user)
                    await renew_session_devices(getattr(app.state, "store", None), claims["jti"], fresh)
                    app.state.revoked_jtis.add(claims["jti"])
                    response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True,
                                        samesite="strict", secure=request.url.scheme == "https", path="/")
                return response
        return await call_next(request)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        # Registered last, so it also covers responses the access check above returns early.
        return add_security_headers(await call_next(request), https=request.url.scheme == "https")

    @app.get("/api/auth/session")
    async def auth_session(request: Request):
        user = request.state.validated_user
        return JSONResponse({"authenticated": user is not None, "user": user}, headers={"Cache-Control": "no-store"})

    @app.post("/api/auth/warehouse")
    async def switch_warehouse(request: Request, body: WarehouseSelection):
        claims = session_claims(request)
        user = await current_session_user(request, claims)
        selected = warehouse_user(user, body.warehouse) if user and user.get("account_role") == "multiple_warehouse" else None
        if not selected:
            raise HTTPException(403, "Akses gudang tidak tersedia.")
        await remove_session_devices(getattr(app.state, "store", None), claims["jti"])
        token, _ = issue_session(settings, selected)
        app.state.revoked_jtis.add(claims["jti"])
        response = JSONResponse({"authenticated": True, "user": public_user(selected)}, headers={"Cache-Control": "no-store"})
        response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True,
                            samesite="strict", secure=request.url.scheme == "https", path="/")
        return response

    @app.post("/api/auth/credentials")
    async def change_credentials(request: Request, body: AccountCredentials):
        claims = session_claims(request)
        user = await current_session_user(request, claims)
        if not user or user["role"] not in ("operator", "pjt_label_print", "general_label_print", "bc") or "/settings" not in allowed_menus(user):
            raise HTTPException(403, "Akses pengaturan akun tidak tersedia.")
        email = body.email or user["email"]
        if user["role"] == "general_label_print" and email != user["email"]:
            raise HTTPException(403, "Email login digunakan untuk mengaitkan data unggahan akun ini.")
        if email == user["email"] and not body.new_password:
            raise HTTPException(400, "Isi email baru atau password baru.")
        wait = credentials_limiter.retry_after(request.client.host if request.client else "unknown", user["email"])
        if wait:
            raise HTTPException(429, "Terlalu banyak percobaan. Coba lagi nanti.", headers={"Retry-After": str(wait)})
        if not await asyncio.to_thread(verify_password, body.current_password, user["password_hash"]):
            raise HTTPException(403, "Password saat ini salah.")
        try:
            changed = await app.state.auth_store.change_credentials(user, email, body.new_password)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        if not changed:
            raise HTTPException(409, "Akun sudah berubah. Masuk kembali lalu coba lagi.")
        updated = {**user, "email": email, "session_version": user["session_version"] + 1}
        token, _ = issue_session(settings, updated)
        app.state.revoked_jtis.add(claims["jti"])
        result = public_user(updated)
        if settings.live_mirror.mode == "monitor":
            result["live_monitor"] = True
        response = JSONResponse({"authenticated": True, "user": result}, headers={"Cache-Control": "no-store"})
        response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True, samesite="strict",
                            secure=request.url.scheme == "https", path="/")
        return response

    @app.get("/api/auth/captcha")
    async def login_captcha():
        if bool(settings.turnstile_site_key) != bool(settings.turnstile_secret_key):
            raise HTTPException(503, "Turnstile configuration incomplete")
        return JSONResponse({"site_key": settings.turnstile_site_key}, headers={"Cache-Control": "no-store"})

    def limit_login(request: Request, body: Login) -> None:
        # Uvicorn supplies the client address after trusted proxy processing.
        ip = request.client.host if request.client else "unknown"
        wait = login_limiter.retry_after(ip, body.email)
        if wait:
            raise HTTPException(
                429, f"Terlalu banyak percobaan login. Coba lagi dalam {wait} detik.",
                headers={"Retry-After": str(wait), "Cache-Control": "no-store"},
            )

    @app.post("/api/auth/web-login")
    async def web_login(request: Request, body: WebLogin):
        limit_login(request, body)
        if bool(settings.turnstile_site_key) != bool(settings.turnstile_secret_key):
            raise HTTPException(503, "Turnstile configuration incomplete")
        if settings.turnstile_secret_key:
            if not 0 < len(body.captcha_token) <= 2048:
                raise HTTPException(422, "Verifikasi Turnstile diperlukan.")
            try:
                async with httpx.AsyncClient(timeout=5) as client:
                    verification = await client.post(
                        "https://challenges.cloudflare.com/turnstile/v0/siteverify",
                        data={"secret": settings.turnstile_secret_key, "response": body.captcha_token},
                    )
                    verification.raise_for_status()
                    result = verification.json()
            except (httpx.HTTPError, ValueError):
                raise HTTPException(503, "Verifikasi Turnstile tidak tersedia.") from None
            if not isinstance(result, dict) or result.get("success") is not True or result.get("action") != "web_login":
                raise HTTPException(422, "Verifikasi Turnstile gagal.")
        return await authenticate(request, body, web=True)

    @app.post("/api/auth/login")
    async def login(request: Request, body: Login):
        limit_login(request, body)
        return await authenticate(request, body, web=False)

    async def authenticate(request: Request, body: Login, *, web: bool):
        if not settings.jwt_secret or len(settings.jwt_secret.encode()) < 32:
            return JSONResponse({"detail": "authentication unavailable"}, status_code=503)
        user = await app.state.auth_store.get(body.email.strip().lower())
        if not user or not user["active"] or not await asyncio.to_thread(verify_password, body.password, user["password_hash"]):
            return JSONResponse({"detail": "invalid credentials"}, status_code=401)
        user = warehouse_user(user, "cas" if user["access"] == "all" else user["access"])
        if not user:
            return JSONResponse({"detail": "warehouse access unavailable"}, status_code=403)
        if not web and user.get("role") != "operator":
            return JSONResponse({"detail": "Login mobile hanya untuk operator."}, status_code=403)
        if user.get("mfa_state") is not None:
            if not web and not body.supports_mfa:
                raise HTTPException(403, "Akun ini memakai MFA. Perbarui aplikasi untuk masuk dengan kode Authenticator.")
            return challenge_response(request, user, web=web)
        return login_response(request, user)

    @app.post("/api/auth/logout")
    async def logout(request: Request):
        claims = session_claims(request)
        if claims:
            await remove_session_devices(getattr(app.state, "store", None), claims["jti"])
            app.state.revoked_jtis.add(claims["jti"])
        response = JSONResponse({"authenticated": False, "user": None}, headers={"Cache-Control": "no-store"})
        response.delete_cookie(COOKIE, path="/", httponly=True, samesite="strict", secure=request.url.scheme == "https")
        return response

    from .api_docs import router as api_docs_router
    from .daily_report import router as daily_report_router
    from .dashboard import router as dashboard_router
    from .users import router as users_router
    from .live_monitor import router as live_monitor_router
    app.include_router(api_docs_router)
    app.include_router(whatsapp_router, prefix="/api")
    app.include_router(users_router, prefix="/api")
    app.include_router(mfa_router, prefix="/api")
    app.include_router(live_monitor_router, prefix="/api")
    app.include_router(daily_report_router, prefix="/api")
    app.include_router(dashboard_router, prefix="/api")
    app.include_router(awb_router, prefix="/api")
    app.include_router(notifications_router, prefix="/api")
    app.add_api_route("/firebase-messaging-sw.js", worker_script, methods=["GET"], include_in_schema=False)
    from .settings_router import router as settings_router
    app.include_router(settings_router, prefix="/api")
    from .photo_delivery import router as photo_delivery_router
    from .photo_receiver import router as photo_receiver_router
    app.include_router(photo_receiver_router)
    app.include_router(photo_delivery_router)

    @app.get("/api/sync/status")
    async def photo_sync_status(request: Request, _: Annotated[None, Depends(require_operator)], ref: Annotated[list[str] | None, Query()] = None):
        ref = ref or []
        if len(ref) > 100:
            raise HTTPException(422, "Too many photo references")
        from .warehouse import current_warehouse
        site = current_warehouse()
        sync = request.app.state.photo_sync
        if not sync.enabled:
            from .photo_receiver import _site, photo_stored
            try:
                _site(settings, None)
            except HTTPException as exc:
                if exc.status_code != 401:
                    return {"enabled": False, "items": {}}
            else:
                return {"enabled": False, "items": {}}
            allowed = await request.app.state.store.photo_references_existing(ref)
            def check_stored(item):
                try:
                    return photo_stored(settings.crop_dir, site, item)
                except (OSError, ValueError, AttributeError):
                    return False
            results = await asyncio.gather(*(asyncio.to_thread(check_stored, item) for item in allowed))
            return {"enabled": True, "items": {item: "stored" if stored else "missing" for item, stored in zip(allowed, results, strict=True)}}
        allowed = await request.app.state.store.photo_references_existing(ref)
        return {"enabled": True, "items": await asyncio.to_thread(sync.status, site, allowed)}
    app.include_router(labels_router, prefix="/api")
    app.include_router(clearance_router, prefix="/api")
    app.include_router(review_router, prefix="/api")
    from .photos import router as photos_router

    app.include_router(photos_router, prefix="/api")
    from .session_router import router as session_router
    from .source_router import router as source_router

    app.include_router(session_router, prefix="/api")
    app.include_router(source_router, prefix="/api")
    from .ws.stream import router as ws_router

    app.include_router(ws_router)
    # crop thumbnails (paths come from the DB crop_ref) — MUST be mounted
    # BEFORE the catch-all "/" UI mount, or /crops/* requests never reach it
    app.state.crop_dir = settings.crop_dir
    settings.crop_dir.mkdir(parents=True, exist_ok=True)
    app.mount("/crops", StaticFiles(directory=str(settings.crop_dir)), name="crops")
    # UI: Vite+React build (ui/dist). Build dulu dengan `cd ui && npm run build`.
    # Catch-all: path tanpa ekstensi -> index.html (SPA routing /live /awb /review),
    # path berekstensi -> file asset dari ui/dist.
    UI_DIST.mkdir(parents=True, exist_ok=True)
    index_file = UI_DIST / "index.html"

    @app.get("/", include_in_schema=False)
    async def dashboard_index(request: Request):
        return RedirectResponse("/dashboard"
                                + (f"?{request.url.query}" if request.url.query else ""),
                                headers={"Cache-Control": "no-store"})

    @app.get("/{full_path:path}", include_in_schema=False)
    async def spa_fallback(full_path: str, request: Request):
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="API endpoint not found")
        if full_path and "." in full_path.split("/")[-1]:
            root = UI_DIST.resolve()
            candidate = (root / full_path).resolve()
            if candidate.is_relative_to(root) and candidate.is_file():
                return FileResponse(candidate)
            raise HTTPException(status_code=404)
        page = re.sub(r"^(?:bgd|cas)/", "", full_path)
        user = identity(request)
        if user:
            account = await current_session_user(request, session_claims(request))
            if account and account["role"] == "admin":
                menus = allowed_menus(account)
                requested = f"/{page}"
                target = requested if page_allowed(requested, menus) else (menus[0] if menus else "/no-access")
                if f"/{full_path}" != target:
                    query = f"?{request.url.query}" if request.url.query else ""
                    return RedirectResponse(target + query, headers={"Cache-Control": "no-store"})
                return FileResponse(index_file, headers={"Cache-Control": "no-cache"})
            if account and account.get("menu_access") is not None:
                menus = allowed_menus(account)
                if not page_allowed(f"/{page}", menus) or not full_path.startswith(f"{user['access']}/"):
                    target = f"/{user['access']}{menus[0] if menus else '/no-access'}"
                    return RedirectResponse(target, headers={"Cache-Control": "no-store"})
                return FileResponse(index_file, headers={"Cache-Control": "no-cache"})
        if user and page.split("/", 1)[0] in ("users", "clearance-import-history", "label-import-history", "whatsapp"):
            target = "/labels" if user.get("role") in ("label_print", "general_label_print") else "/dashboard"
            return RedirectResponse(f"/{user['access']}{target}", headers={"Cache-Control": "no-store"})
        if user and user.get("role") in ("label_print", "general_label_print") and full_path not in (
            f"{user['access']}/labels", f"{user['access']}/labels/guide", f"{user['access']}/clearance-type",
        ):
            if not (account and account["role"] in ("pjt_label_print", "general_label_print") and full_path == f"{user['access']}/settings"):
                return RedirectResponse(f"/{user['access']}/labels", headers={"Cache-Control": "no-store"})
        if user and user.get("role") == "bc" and not re.fullmatch(r"dashboard|live|awb(?:/[0-9]+)?|matrix|settings|labels(?:/guide)?", page):
            return RedirectResponse(f"/{user['access']}/dashboard", headers={"Cache-Control": "no-store"})
        return FileResponse(index_file, headers={"Cache-Control": "no-cache"})

    return app


app = create_app()
