"""Signed browser sessions shared by HTTP and WebSocket endpoints."""

import secrets
import time
from urllib.parse import urlsplit

import jwt

from .menu_access import DATA_MENUS, allowed_menus
from fastapi import HTTPException, Request, WebSocket, status

from fastapi.responses import JSONResponse

COOKIE = "cv_session"
SESSION_SECONDS = 90 * 24 * 60 * 60  # kedaluwarsa maksimal: 3 bulan
REFRESH_AFTER = SESSION_SECONDS // 2  # digulirkan bila tersisa < 45 hari


def same_origin(connection) -> bool:
    origin = connection.headers.get("origin")
    if not origin:
        return True
    parsed = urlsplit(origin)
    return parsed.scheme in ("http", "https") and parsed.netloc == connection.headers.get("host")


def issue_session(settings, user: dict) -> tuple[str, dict]:
    now = int(time.time())
    claims = {
        "sub": user["email"], "access": user["access"], "iat": now,
        "exp": now + SESSION_SECONDS, "jti": secrets.token_urlsafe(32),
    }
    if user.get("role") == "pjt_label_print":
        # Older backends compare the token role to the DB role literally.
        claims["role"] = "label_print:pjt"
    elif user.get("role") in ("bc", "label_print", "general_label_print", "admin"):
        claims["role"] = user["role"]
    claims["ver"] = user.get("session_version", 0)
    return jwt.encode(claims, settings.jwt_secret, algorithm="HS256"), claims


def session_claims(connection) -> dict | None:
    token = connection.cookies.get(COOKIE)
    secret = getattr(connection.app.state.settings, "jwt_secret", None)
    if not token or not secret:
        return None
    try:
        claims = jwt.decode(token, secret, algorithms=["HS256"], options={"require": ["exp", "iat", "sub", "jti", "access"]})
        if claims["access"] not in ("cas", "bgd") or not isinstance(claims["sub"], str):
            return None
        # ponytail: denylist logout di memori; restart mengosongkannya, tetapi
        # logout normal juga menghapus cookie di klien.
        if claims["jti"] in getattr(connection.app.state, "revoked_jtis", ()):
            return None
        return claims
    except (jwt.InvalidTokenError, TypeError, KeyError):
        return None


def warehouse_user(user, warehouse):
    if user.get("account_role", user["role"]) == "multiple_warehouse" and warehouse in ("cas", "bgd"):
        return {**user, "access": warehouse, "role": "operator", "account_role": "multiple_warehouse"}
    return user if warehouse == user["access"] else None


async def current_session_user(connection, claims):
    if not claims:
        return None
    user = await connection.app.state.auth_store.get(claims["sub"])
    if not user or not user["active"] or user["session_version"] != claims.get("ver", 0):
        return None
    user = warehouse_user(user, claims["access"])
    if user is None:
        return None
    expected_role = "label_print:pjt" if user["role"] == "pjt_label_print" else user["role"]
    if expected_role != claims.get("role", "operator"):
        return None
    return user


def identity(connection):
    claims = session_claims(connection)
    if claims is None:
        return None
    return public_user({"email": claims["sub"], "access": claims["access"], "role": "pjt_label_print" if claims.get("role") == "label_print:pjt" else claims.get("role")})


def public_user(user: dict) -> dict:
    result = {"email": user["email"], "access": user["access"]}
    role = user.get("role")
    if role in ("bc", "label_print", "pjt_label_print", "general_label_print", "admin"):
        result["role"] = "label_print" if role == "pjt_label_print" else role
    if role in ("operator", "pjt_label_print") and user.get("pjt_code"):
        result["pjt_code"] = user["pjt_code"]
    if user.get("menu_access") is not None:
        result["menu_access"] = user["menu_access"]
    if user.get("account_role") == "multiple_warehouse":
        result["warehouses"] = ["cas", "bgd"]
    return result


def authorized(connection) -> bool:
    return identity(connection) is not None


def upload_owner(request: Request) -> str | None:
    if request.state.auth_role == "general_label_print":
        return request.state.validated_user["email"]
    return None


def require_operator(request: Request) -> None:
    if not authorized(request):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="authentication required")


async def require_operator_ws(websocket: WebSocket) -> dict | None:
    user = await current_session_user(websocket, session_claims(websocket)) if same_origin(websocket) else None
    if user and DATA_MENUS.intersection(allowed_menus(user)):
        return user
    await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="authentication required")
    return None


def login_response(request, user, payload=None):
    token, _ = issue_session(request.app.state.settings, user)
    response = JSONResponse(
        payload if payload is not None else {"authenticated": True, "user": public_user(user)},
        headers={"Cache-Control": "no-store"},
    )
    response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True,
                        samesite="strict", secure=request.url.scheme == "https", path="/")
    return response
