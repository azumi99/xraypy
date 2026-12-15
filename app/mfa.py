"""Authenticator enrollment, one-time verification, and recovery."""

import asyncio
import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from urllib.parse import quote, urlencode

from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .auth_store import verify_password
from .menu_access import allowed_menus
from .security import current_session_user, login_response, session_claims, warehouse_user

router = APIRouter(prefix="/auth")
CHALLENGE_PATH = "/api/auth/web-mfa"


class PasswordCheck(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)


class EnrollmentCheck(BaseModel):
    enrollment: str = Field(max_length=4096)
    code: str = Field(pattern=r"^[0-9]{6}$")


class DisableCheck(PasswordCheck):
    code: str = Field(min_length=6, max_length=64)


class LoginCheck(BaseModel):
    challenge: str = Field(max_length=4096)
    code: str = Field(min_length=6, max_length=64)


def cipher(settings, purpose):
    key = (settings.mfa_secret or settings.jwt_secret).encode()
    derived = hmac.digest(key, f"xray-cargo/mfa/{purpose}".encode(), "sha256")
    return Fernet(base64.urlsafe_b64encode(derived))


def seal(request, purpose, data):
    return cipher(request.app.state.settings, purpose).encrypt(json.dumps(data).encode()).decode()


def unseal(request, purpose, token, ttl):
    try:
        return json.loads(cipher(request.app.state.settings, purpose).decrypt(token.encode(), ttl=ttl))
    except InvalidToken:
        raise HTTPException(401, "Verifikasi kedaluwarsa. Mulai lagi.") from None


def totp(secret, step):
    digest = hmac.digest(base64.b32decode(secret), step.to_bytes(8, "big"), "sha1")
    offset = digest[-1] & 15
    value = int.from_bytes(digest[offset:offset + 4], "big") & 0x7fffffff
    return f"{value % 1_000_000:06d}"


def matching_step(secret, code, last=-1):
    if re.fullmatch(r"[0-9]{6}", code):
        current = int(time.time()) // 30
        for step in (current, current - 1):
            if step > last and hmac.compare_digest(totp(secret, step), code):
                return step
    return None


def binding(user):
    state = (user["mfa_state"] or "").encode()
    return [user["email"], user["session_version"], hashlib.sha256(state).hexdigest()]


def challenge_response(request, user, *, web=True):
    challenge = seal(request, "login", {"account": binding(user), "nonce": secrets.token_hex(16), "web": web})
    return JSONResponse({"authenticated": False, "mfa_required": True, "challenge": challenge},
                        headers={"Cache-Control": "no-store"})


def limit(request, email):
    wait = request.app.state.mfa_limiter.retry_after(request.client.host if request.client else "unknown", email)
    if wait:
        raise HTTPException(429, "Terlalu banyak percobaan. Coba lagi nanti.", headers={"Retry-After": str(wait)})


async def settings_user(request):
    claims = session_claims(request)
    user = await current_session_user(request, claims)
    if not user or "/settings" not in allowed_menus(user):
        raise HTTPException(403, "Akses pengaturan akun tidak tersedia.")
    return user, claims


async def check_password(user, password):
    if not await asyncio.to_thread(verify_password, password, user["password_hash"]):
        raise HTTPException(403, "Password saat ini salah.")


def verified_state(request, user, code):
    state = json.loads(user["mfa_state"])
    secret = unseal(request, "secret", state["secret"], None)
    code = code.strip()
    step = matching_step(secret, code, state["last"])
    if step is not None:
        state["last"] = step
        return state
    digest = hashlib.sha256(code.upper().encode()).hexdigest()
    for saved in state["recovery"]:
        if hmac.compare_digest(digest, saved):
            state["recovery"].remove(saved)
            return state
    raise HTTPException(401, "Kode salah, kedaluwarsa, atau sudah digunakan.")


@router.get("/mfa")
async def status(request: Request):
    user, _ = await settings_user(request)
    return JSONResponse({"enabled": user["mfa_state"] is not None}, headers={"Cache-Control": "no-store"})


@router.post("/mfa/setup")
async def setup(request: Request, body: PasswordCheck):
    user, claims = await settings_user(request)
    if user["mfa_state"] is not None:
        raise HTTPException(409, "MFA sudah aktif.")
    limit(request, user["email"])
    await check_password(user, body.current_password)
    secret = base64.b32encode(secrets.token_bytes(20)).decode()
    label = quote(f"Xray Cargo:{user['email']}", safe="")
    query = urlencode({"secret": secret, "issuer": "Xray Cargo"})
    enrollment = seal(request, "setup", {"account": binding(user), "session": claims["jti"], "secret": secret})
    return JSONResponse({"secret": secret, "uri": f"otpauth://totp/{label}?{query}", "enrollment": enrollment},
                        headers={"Cache-Control": "no-store"})


@router.post("/mfa/enable")
async def enable(request: Request, body: EnrollmentCheck):
    user, claims = await settings_user(request)
    limit(request, user["email"])
    data = unseal(request, "setup", body.enrollment, 600)
    if user["mfa_state"] is not None or data["account"] != binding(user) or data["session"] != claims["jti"]:
        raise HTTPException(409, "Pengaturan berubah. Mulai aktivasi lagi.")
    step = matching_step(data["secret"], body.code)
    if step is None:
        raise HTTPException(401, "Kode Authenticator salah atau kedaluwarsa.")
    codes = [secrets.token_hex(10).upper() for _ in range(8)]
    state = {
        "secret": seal(request, "secret", data["secret"]),
        "last": step,
        "recovery": [hashlib.sha256(code.encode()).hexdigest() for code in codes],
    }
    return await change_mfa(request, user, json.dumps(state), {"enabled": True, "recovery_codes": codes})


@router.post("/mfa/disable")
async def disable(request: Request, body: DisableCheck):
    user, _ = await settings_user(request)
    if user["mfa_state"] is None:
        raise HTTPException(409, "MFA sudah nonaktif.")
    limit(request, user["email"])
    await check_password(user, body.current_password)
    verified_state(request, user, body.code)
    return await change_mfa(request, user, None, {"enabled": False})


async def change_mfa(request, user, state, result):
    if not await request.app.state.auth_store.update_mfa(user, state, revoke_sessions=True):
        raise HTTPException(409, "Pengaturan berubah. Coba lagi.")
    return login_response(request, {**user, "session_version": user["session_version"] + 1}, result)


@router.post("/web-mfa")
async def complete_login(request: Request, body: LoginCheck):
    data = unseal(request, "login", body.challenge, 300)
    email = data["account"][0]
    limit(request, email)
    store = request.app.state.auth_store
    user = await store.get(email)
    if not user or not user["active"] or not user["mfa_state"] or data["account"] != binding(user):
        raise HTTPException(409, "Verifikasi kedaluwarsa. Masuk kembali.")
    selected = warehouse_user(user, "cas" if user["access"] == "all" else user["access"])
    if not selected:
        raise HTTPException(403, "Akses gudang tidak tersedia.")
    # Challenges issued before the web flag existed came only from the web login.
    if not data.get("web", True) and selected.get("role") != "operator":
        raise HTTPException(403, "Login mobile hanya untuk operator.")
    state = verified_state(request, user, body.code)
    if not await store.update_mfa(user, json.dumps(state)):
        raise HTTPException(409, "Verifikasi kedaluwarsa. Masuk kembali.")
    return login_response(request, selected)
