"""Role defaults and per-account menu grants."""

import re

ROLE_MENUS = {
    "admin": ("/users", "/clearance-import-history", "/label-import-history", "/whatsapp", "/settings"),
    "operator": ("/dashboard", "/live", "/awb", "/matrix", "/daily-report", "/labels", "/clearance-type", "/settings"),
    "bc": ("/dashboard", "/live", "/awb", "/matrix", "/labels", "/settings"),
    "label_print": ("/labels", "/clearance-type"),
    "general_label_print": ("/labels", "/clearance-type", "/settings"),
    "pjt_label_print": ("/labels", "/clearance-type", "/settings"),
}
READ_ONLY_MENUS = ("/dashboard", "/awb", "/matrix", "/labels", "/clearance-type")
GRANTABLE_MENUS = {
    **ROLE_MENUS,
    "bc": (*READ_ONLY_MENUS, "/live", "/daily-report", "/settings"),
    "label_print": READ_ONLY_MENUS,
    "pjt_label_print": (*READ_ONLY_MENUS, "/settings"),
}
DATA_MENUS = {"/dashboard", "/live", "/awb", "/matrix"}
AWB_READ_MENUS = {"/dashboard", "/awb", "/matrix"}
IMPORT_HISTORY_DETAIL = re.compile(
    r"(/(?:clearance|label)-import-history)/detail/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE,
)


def allowed_menus(user):
    role = user.get("role") or "operator"
    custom = user.get("menu_access")
    if custom is None:
        return ROLE_MENUS.get(role, ())
    return tuple(menu for menu in GRANTABLE_MENUS.get(role, ()) if menu in custom or (role in ("bc", "general_label_print") and menu == "/settings"))


def page_allowed(path, menus):
    if path == "/no-access":
        return not menus
    if path in menus:
        return True
    if path == "/labels/guide":
        return "/labels" in menus
    if match := IMPORT_HISTORY_DETAIL.fullmatch(path):
        return match[1] in menus
    return "/awb" in menus and bool(re.fullmatch(r"/awb/(?:[0-9]+|rescan(?:/[0-9]+)?)", path))


def api_allowed(path, method, menus):
    allowed = set(menus)
    if path.startswith("/api/live-monitor/watch/") or path in (
        "/api/live-monitor/machines", "/api/live-monitor/recent-captures",
    ):
        return "/live" in allowed
    if path.startswith("/api/auth/"):
        return True
    for menu in ("/clearance-import-history", "/label-import-history"):
        prefix = f"/api/users{menu}"
        if path == prefix or path.startswith(prefix + "/"):
            return menu in allowed
    if path == "/api/users" or path.startswith("/api/users/"):
        return "/users" in allowed
    if path == "/api/settings/capture-direction":
        return "/live" in allowed
    if path.startswith(("/api/labels/", "/api/clearance-types/", "/api/settings/")) or path in (
        "/api/labels", "/api/clearance-types",
    ):
        root = path.split("/")[2]
        return {"labels": "/labels", "clearance-types": "/clearance-type", "settings": "/settings"}[root] in allowed
    if path in ("/api/daily-report", "/api/daily-report/export"):
        return method in ("GET", "HEAD") and "/daily-report" in allowed
    if path in ("/api/notifications", "/api/notifications/config", "/api/notifications/device") or re.fullmatch(r"/api/notifications/read/[0-9]+", path):
        return "/awb" in allowed
    if path == "/api/awb/matrix/export":
        return "/matrix" in allowed
    if path in ("/api/awb/table", "/api/awb/table-suggestions", "/api/awb/recent"):
        return "/awb" in allowed
    if path == "/api/awb/waiting" or path.startswith("/api/awb/waiting/"):
        return "/live" in allowed
    if path == "/api/awb/machines":
        return bool(allowed & {"/awb", "/live"})
    if (path == "/api/awb" and method in ("GET", "HEAD")) or (
        path.startswith("/api/awb/") and path.endswith("/manifest")
    ):
        return bool(allowed & AWB_READ_MENUS)
    if path.startswith("/api/awb/") or path == "/api/awb":
        return "/awb" in allowed
    if path.startswith("/api/session/"):
        if path == "/api/session/state":
            return bool(allowed & DATA_MENUS)
        if path == "/api/session/batches":
            return "/dashboard" in allowed
        return "/live" in allowed
    if path == "/api/dashboard/summary":
        return method in ("GET", "HEAD") and "/dashboard" in allowed
    if path == "/api/sources" or path.startswith("/api/dedup/"):
        return "/live" in allowed
    if path in ("/api/sync/photo", "/api/sync/status", "/crops") or path.startswith("/crops/"):
        return bool(allowed & {"/awb", "/live", "/settings"})
    if path == "/api/photos/sync":
        return "/settings" in allowed
    if path == "/api/health":
        return bool(allowed)
    return False


def granted_read_allowed(path, method, user):
    """Provide the read endpoints used by newly granted operational menus."""
    menus = allowed_menus(user)
    if user.get("role") in ("label_print", "pjt_label_print"):
        menus = tuple(menu for menu in menus if menu != "/settings")
    if user.get("menu_access") is None or not api_allowed(path, method, menus):
        return False
    if method == "POST":
        return path == "/api/awb/matrix/export"
    if method not in ("GET", "HEAD"):
        return False
    return (
        path.startswith("/crops/")
        or path in {
            "/api/awb", "/api/awb/table", "/api/awb/table-suggestions", "/api/awb/recent", "/api/awb/machines",
            "/api/session/state", "/api/session/batches", "/api/dashboard/summary", "/api/sync/status", "/api/sync/photo",
            "/api/clearance-types", "/api/daily-report", "/api/daily-report/export",
        }
        or bool(re.fullmatch(r"/api/awb/[0-9]+(?:/manifest)?", path))
    )
