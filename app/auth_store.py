"""Persist browser accounts independently of the parcel store implementation."""

import asyncio
import hashlib
import hmac
import json
import secrets
import sqlite3

import asyncpg


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1)
    return f"scrypt$16384$8$1${salt}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, n, r, p, salt, digest = encoded.split("$")
        if algorithm != "scrypt" or (n, r, p) != ("16384", "8", "1"):
            return False
        actual = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p))
        return hmac.compare_digest(actual, bytes.fromhex(digest))
    except (ValueError, TypeError):
        return False


class AuthStore:
    def __init__(self, settings, store):
        self.settings = settings
        self.store = store
        self.sqlite = None

    async def initialize(self):
        users = [(f"{access}@paratekno.com", await asyncio.to_thread(hash_password, self.settings.bootstrap_password), access, "operator")
                 for access in ("cas", "bgd")]
        for role, prefix in (("bc", "bc"), ("label_print", "label-print")):
            for access in ("bgd", "cas"):
                password = getattr(self.settings, f"{role}_{access}_password")
                if password:
                    hashed = await asyncio.to_thread(hash_password, password)
                    users.append((f"{prefix}-{access}@paratekno.com", hashed, access, role))
        if self.settings.admin_email and self.settings.admin_password:
            hashed = await asyncio.to_thread(hash_password, self.settings.admin_password)
            users.append((self.settings.admin_email.strip().lower(), hashed, "bgd", "admin"))
        if self.settings.dedup.store == "sqlite":
            self.sqlite = sqlite3.connect(self.settings.sqlite_path, check_same_thread=False)
            schema = """CREATE TABLE IF NOT EXISTS auth_users (
                email TEXT PRIMARY KEY, password_hash TEXT NOT NULL,
                access TEXT NOT NULL CHECK (access IN ('cas', 'bgd', 'all')),
                role TEXT NOT NULL DEFAULT 'operator' CHECK (role IN ('operator', 'bc', 'label_print', 'admin', 'pjt_label_print', 'multiple_warehouse', 'general_label_print')),
                active BOOLEAN NOT NULL DEFAULT TRUE, session_version INTEGER NOT NULL DEFAULT 0, pjt_code TEXT, menu_access TEXT,
                original_email TEXT, mfa_state TEXT,
                CHECK ((role = 'multiple_warehouse') = (access = 'all'))
            )"""
            with self.sqlite:
                self.sqlite.execute("BEGIN")
                self.sqlite.execute(schema)
                existing = self.sqlite.execute("SELECT sql FROM sqlite_master WHERE name='auth_users'").fetchone()[0]
                if "'general_label_print'" not in existing:
                    columns = {row[1] for row in self.sqlite.execute("PRAGMA table_info(auth_users)")}
                    fields = {
                        "role": "'operator'", "active": "TRUE", "session_version": "0", "pjt_code": "NULL",
                        "menu_access": "NULL", "original_email": "NULL", "mfa_state": "NULL",
                    }
                    values = ", ".join(field if field in columns else default for field, default in fields.items())
                    old_role = "role" if "role" in columns else fields["role"]
                    self.sqlite.execute("ALTER TABLE auth_users RENAME TO auth_users_previous")
                    self.sqlite.execute(schema)
                    self.sqlite.execute(
                        "INSERT INTO auth_users "
                        "(email, password_hash, access, role, active, session_version, pjt_code, menu_access, original_email, mfa_state) "
                        f"SELECT email, password_hash, CASE WHEN {old_role}='multiple_warehouse' THEN 'all' ELSE access END, {values} FROM auth_users_previous"
                    )
                    self.sqlite.execute("DROP TABLE auth_users_previous")
                    if "'all'" not in existing:
                        self.sqlite.execute(
                            """UPDATE auth_users
                               SET role='multiple_warehouse', access='all'
                               WHERE (email='bambang@paratekno.com' AND role='operator') OR role='multiple_warehouse'"""
                        )
                if "warehouse_roles" in {row[1] for row in self.sqlite.execute("PRAGMA table_info(auth_users)")}:
                    self.sqlite.execute("ALTER TABLE auth_users DROP COLUMN warehouse_roles")
                if "original_email" not in {row[1] for row in self.sqlite.execute("PRAGMA table_info(auth_users)")}:
                    self.sqlite.execute("ALTER TABLE auth_users ADD COLUMN original_email TEXT")
                if "mfa_state" not in {row[1] for row in self.sqlite.execute("PRAGMA table_info(auth_users)")}:
                    self.sqlite.execute("ALTER TABLE auth_users ADD COLUMN mfa_state TEXT")
                self.sqlite.executemany(
                    "INSERT OR IGNORE INTO auth_users (email, password_hash, access, role) "
                    "SELECT ?, ?, ?, ? WHERE NOT EXISTS (SELECT 1 FROM auth_users WHERE original_email=?)",
                    [(*user, user[0]) for user in users],
                )
        else:
            async with self.store._pool.acquire() as conn, conn.transaction():
                await conn.execute("LOCK TABLE cv.auth_users IN SHARE ROW EXCLUSIVE MODE")
                await conn.executemany(
                    "INSERT INTO cv.auth_users (email, password_hash, access, role) "
                    "SELECT $1, $2, $3, $4 WHERE NOT EXISTS (SELECT 1 FROM cv.auth_users WHERE original_email=$1) "
                    "ON CONFLICT (email) DO NOTHING", users,
                )

    async def change_credentials(self, user, email, password):
        hashed = await asyncio.to_thread(hash_password, password) if password else None
        try:
            if self.sqlite is not None:
                with self.sqlite:
                    return self.sqlite.execute(
                        """UPDATE auth_users SET original_email=CASE WHEN email<>? THEN COALESCE(original_email,email) ELSE original_email END,
                           email=?, password_hash=COALESCE(?,password_hash), session_version=session_version+1
                           WHERE email=? AND session_version=? AND active""",
                        (email, email, hashed, user["email"], user["session_version"]),
                    ).rowcount == 1
            async with self.store._pool.acquire() as conn, conn.transaction():
                if email != user["email"]:
                    await conn.execute("LOCK TABLE cv.auth_users IN SHARE ROW EXCLUSIVE MODE")
                return await conn.fetchval(
                    """UPDATE cv.auth_users SET original_email=CASE WHEN email<>$1 THEN COALESCE(original_email,email) ELSE original_email END,
                       email=$1, password_hash=COALESCE($2,password_hash), session_version=session_version+1
                       WHERE email=$3 AND session_version=$4 AND active RETURNING email""",
                    email, hashed, user["email"], user["session_version"],
                ) is not None
        except (sqlite3.IntegrityError, asyncpg.UniqueViolationError) as exc:
            raise ValueError("Email sudah terdaftar.") from exc

    async def get(self, email):
        if self.sqlite is not None:
            row = self.sqlite.execute("SELECT email, password_hash, access, role, active, session_version, pjt_code, menu_access, mfa_state FROM auth_users WHERE email = ?", (email,)).fetchone()
            if row is None:
                return None
            keys = ("email", "password_hash", "access", "role", "active", "session_version", "pjt_code", "menu_access", "mfa_state")
            result = dict(zip(keys, row, strict=True))
            result["menu_access"] = json.loads(result["menu_access"]) if result["menu_access"] is not None else None
            return result
        async with self.store._pool.acquire() as conn:
            row = await conn.fetchrow("SELECT email, password_hash, access, role, active, session_version, pjt_code, menu_access, mfa_state FROM cv.auth_users WHERE email = $1", email)
            return dict(row) if row else None

    async def update_mfa(self, user, state, *, revoke_sessions=False):
        args = (state, int(revoke_sessions), user["email"], user["session_version"], user["mfa_state"])
        if self.sqlite is not None:
            with self.sqlite:
                return self.sqlite.execute(
                    """UPDATE auth_users SET mfa_state=?, session_version=session_version+?
                       WHERE email=? AND session_version=? AND active AND mfa_state IS ?""",
                    args,
                ).rowcount == 1
        async with self.store._pool.acquire() as conn:
            return await conn.fetchval(
                """UPDATE cv.auth_users SET mfa_state=$1, session_version=session_version+$2
                   WHERE email=$3 AND session_version=$4 AND active
                     AND mfa_state IS NOT DISTINCT FROM $5 RETURNING email""",
                *args,
            ) is not None

    async def list_users(self):
        if self.sqlite is not None:
            rows = self.sqlite.execute("SELECT email, access, role, active, pjt_code, menu_access FROM auth_users ORDER BY email").fetchall()
            return [{"email": email, "access": access, "role": "label_print" if role == "pjt_label_print" else role, "active": bool(active), **({"pjt_code": pjt_code} if pjt_code else {}), **({"menu_access": json.loads(menus)} if menus is not None else {}), **({"warehouses": ["cas", "bgd"]} if role == "multiple_warehouse" else {})}
                    for email, access, role, active, pjt_code, menus in rows]
        async with self.store._pool.acquire() as conn:
            return [{key: value for key, value in row.items() if key not in ("pjt_code", "menu_access", "warehouses" ) or value is not None}
                    for row in await conn.fetch(
                "SELECT email, access, CASE WHEN role='pjt_label_print' THEN 'label_print' ELSE role END AS role, active, pjt_code, menu_access, CASE WHEN role='multiple_warehouse' THEN ARRAY['cas', 'bgd'] END AS warehouses FROM cv.auth_users ORDER BY email"
            )]

    async def list_pjt_codes(self, access):
        if self.sqlite is not None:
            return [row[0] for row in self.sqlite.execute(
                "SELECT DISTINCT pjt_code FROM auth_users WHERE access=? AND role='pjt_label_print' "
                "AND pjt_code IS NOT NULL ORDER BY pjt_code", (access,)
            )]
        async with self.store._pool.acquire() as conn:
            return [row["pjt_code"] for row in await conn.fetch(
                "SELECT DISTINCT pjt_code FROM cv.auth_users WHERE access=$1 AND role='pjt_label_print' "
                "AND pjt_code IS NOT NULL ORDER BY pjt_code", access
            )]

    async def create_user(self, email, access, role, password, pjt_code=None, menu_access=None):
        role = "pjt_label_print" if role == "label_print" and pjt_code else role
        hashed = await asyncio.to_thread(hash_password, password)
        if self.sqlite is not None:
            with self.sqlite:
                result = self.sqlite.execute(
                    "INSERT OR IGNORE INTO auth_users (email, password_hash, access, role, pjt_code, menu_access) VALUES (?, ?, ?, ?, ?, ?)",
                    (email, hashed, access, role, pjt_code, json.dumps(menu_access) if menu_access is not None else None),
                )
            return result.rowcount == 1
        async with self.store._pool.acquire() as conn:
            return await conn.fetchval(
                "INSERT INTO cv.auth_users (email, password_hash, access, role, pjt_code, menu_access) VALUES ($1, $2, $3, $4, $5, $6) "
                "ON CONFLICT (email) DO NOTHING RETURNING email", email, hashed, access, role, pjt_code, menu_access,
            ) is not None

    async def update_user(self, email, access, role, active, password, pjt_code=None, menu_access=None, *, update_menus=False):
        role = "pjt_label_print" if role == "label_print" and pjt_code else role
        hashed = await asyncio.to_thread(hash_password, password) if password is not None else None
        if self.sqlite is not None:
            with self.sqlite:
                result = self.sqlite.execute(
                    "UPDATE auth_users SET access=?, role=?, active=?, password_hash=COALESCE(?, password_hash), "
                    "pjt_code=?, menu_access=CASE WHEN ? THEN ? WHEN role=? THEN menu_access ELSE NULL END, "
                    "session_version=session_version+1 WHERE email=? AND role <> 'admin'",
                    (access, role, active, hashed, pjt_code, update_menus,
                     json.dumps(menu_access) if menu_access is not None else None, role, email),
                )
            return result.rowcount == 1
        async with self.store._pool.acquire() as conn:
            return await conn.fetchval(
                "UPDATE cv.auth_users SET access=$1, role=$2, active=$3, password_hash=COALESCE($4, password_hash), "
                "pjt_code=$5, menu_access=CASE WHEN $6::boolean THEN $7::text[] WHEN role=$2 THEN menu_access ELSE NULL END, "
                "session_version=session_version+1 WHERE email=$8 AND role <> 'admin' RETURNING email",
                access, role, active, hashed, pjt_code, update_menus, menu_access, email,
            ) is not None

    def close(self):
        if self.sqlite is not None:
            self.sqlite.close()
