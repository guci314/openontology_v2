"""Production Multi-User Authenticated Concurrent Web Host for OpenOntology v4 (Layer C · MCP).

Bridges the gap between the single-user local demo harness (``workbench_harness.py``) and
real multi-employee production deployment:

* **Real User Auth & Credential Store (``UserAuthStore``)**: Salted ``hashlib.scrypt`` password
  hashing, opaque HMAC/SHA-256 session cookies (``HttpOnly; SameSite=Lax``, plus ``Secure``
  behind HTTPS reverse proxies via ``trust_proxy=True``), per-session CSRF tokens, and
  sliding-window brute-force login throttling.
* **Server-Enforced Actor Binding & Zero Hijacking**: Authenticated users are bound server-side
  to their ``(actor_id, role, rls_tags, surface)`` and isolated M0 worker session. Clients can
  NEVER forge roles, spoof ``rls_tags``, escalate via ``open_session``, or touch another user's
  ``session_id`` (hard ``403 SESSION_OWNERSHIP_FORBIDDEN``).
* **True Per-User Concurrency**: No global single ``threading.Lock()`` across ``/rpc``; each
  employee's isolated M0 worker executes concurrently under per-session I/O locks.
* **Operational Readiness**: Automatic pre-start online SQLite backup & safe additive schema
  auto-migration enabled by default, ``/healthz`` & ``/readyz`` probes, admin backup/user APIs,
  and mobile-responsive login & workbench shell.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import html
import json
import os
import secrets
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import parse_qs, quote, urlparse

from sqlalchemy import (
    Column,
    Float,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
    delete,
    event as sa_event,
    func,
    select,
    text,
    update,
)
from sqlalchemy.engine import Engine
from sqlalchemy.engine.url import make_url
from sqlalchemy.exc import IntegrityError as SAIntegrityError

from ..runtime.attachments import INLINE_SAFE_MIME_TYPES
from ..runtime.migrations import (
    backup_postgres_db,
    backup_sqlite_db,
    list_postgres_backups,
    list_sqlite_backups,
    resolve_sqlite_file_path,
)
from .m0_tools import M0_APP_URI, OpenSessionParams, create_m0_mcp_server

_SESSION_COOKIE_NAME = "oo_session"
_PUBLIC_VISITOR_COOKIE_NAME = "oo_pub_visitor"
_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32

# Strict non-admin world_ops allowlists (fail-closed: ANY unrecognised or admin/society/debug op is 403!)
_NON_ADMIN_ALLOWED_WORLD_OPS = frozenset(
    {
        "ledger",
        "clock_status",
        "sync_wall_clock",
        "pending_organs",
        "list_actors",
        "list_bindings",
        "identity_directory",
        "counter_list_threads",
        "counter_reply",
        "counter_set_mode",
        "export_tabular",
        "import_tabular",
        "import_template",
        "upload_attachment",
        "get_attachment",
        "render_print_doc",
    }
)
_MAILBOX_ALLOWED_WORLD_OPS = frozenset(
    {
        "clock_status",
        "upload_attachment",
        "get_attachment",
    }
)
_PUBLIC_ALLOWED_WORLD_OPS = frozenset(
    {
        "counter_open_thread",
        "counter_send_message",
        "counter_list_threads",
    }
)
_PUBLIC_ALLOWED_TOOLS = frozenset(
    {
        "get_role_handbook",
        "call_readonly_service",
        "dry_run_action",
        "invoke_action",
        "world_ops",
    }
)
_SENSITIVE_PATH_KEYS = frozenset({"db_url", "db_path", "runtime_module", "sandbox_source_db", "sandbox_target_db", "adapter_state_dir"})


def _strip_sensitive_paths(obj: Any) -> bool:
    """Recursively remove server filesystem paths from non-admin RPC payloads (returns True if modified)."""
    changed = False
    if isinstance(obj, dict):
        for k in list(obj.keys()):
            if k in _SENSITIVE_PATH_KEYS:
                obj.pop(k, None)
                changed = True
            else:
                if _strip_sensitive_paths(obj[k]):
                    changed = True
    elif isinstance(obj, list):
        for item in obj:
            if _strip_sensitive_paths(item):
                changed = True
    return changed


class AuthError(Exception):
    """Structured authentication/authorization error mapped cleanly to HTTP status codes."""

    def __init__(self, code: str, message: str, *, status_code: int = 401) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class WebUserRecord:
    username: str
    display_name: str
    actor_id: str
    role: str
    rls_tags: dict[str, str]
    surface: str
    active: bool
    is_admin: bool
    created_at: str
    updated_at: str

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "username": self.username,
            "display_name": self.display_name,
            "actor_id": self.actor_id,
            "role": self.role,
            "rls_tags": dict(self.rls_tags),
            "surface": self.surface,
            "active": self.active,
            "is_admin": self.is_admin,
        }


@dataclass(frozen=True)
class AuthenticatedSession:
    token_hash: str
    user: WebUserRecord
    csrf_token: str
    m0_session_id: str
    expires_at: str


def hash_password(password: str, *, salt: bytes | None = None) -> str:
    if not password or len(password) < 6:
        raise ValueError("密码长度不能少于 6 位")
    eff_salt = salt if salt is not None else secrets.token_bytes(16)
    dk = hashlib.scrypt(
        password.encode("utf-8"),
        salt=eff_salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${eff_salt.hex()}${dk.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        parts = str(encoded or "").split("$")
        if len(parts) != 6 or parts[0] != "scrypt":
            return False
        n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
        salt = bytes.fromhex(parts[4])
        expected = bytes.fromhex(parts[5])
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            dklen=len(expected),
        )
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def _token_digest(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _normalize_db_url(path_or_url: Path | str) -> str:
    raw = str(path_or_url).strip()
    if "://" in raw:
        return raw
    p = Path(raw).expanduser().resolve()
    p.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{p}"


class UserAuthStore:
    """Multi-backend (SQLite WAL / PostgreSQL) user credential, session token, and distributed login rate-limit store.

    Safe for multi-process / multi-node horizontal scaling behind a load balancer when backed by PostgreSQL:
    all users, active sessions, per-node worker ownership mappings, and brute-force rate-limit buckets are
    persisted in the shared database with zero in-process-only auth state.
    """

    def __init__(
        self,
        db_path: Path | str,
        *,
        db_url: str | None = None,
        session_ttl_seconds: int = 12 * 3600,
        max_login_failures: int = 5,
        lockout_window_seconds: int = 300,
    ) -> None:
        self.db_url = _normalize_db_url(db_url if db_url else db_path)
        sq_file = resolve_sqlite_file_path(self.db_url)
        self.db_path: Path | None = sq_file
        if sq_file is not None:
            sq_file.parent.mkdir(parents=True, exist_ok=True)
        self.session_ttl_seconds = max(60, int(session_ttl_seconds))
        self.max_login_failures = max(2, int(max_login_failures))
        self.lockout_window_seconds = max(10, int(lockout_window_seconds))
        self._lock = threading.RLock()

        url_obj = make_url(self.db_url)
        eng_kwargs: dict[str, Any] = {"future": True}
        if url_obj.drivername.startswith("sqlite"):
            eng_kwargs["connect_args"] = {"check_same_thread": False}
        else:
            eng_kwargs["pool_pre_ping"] = True
            eng_kwargs["pool_size"] = 8
            eng_kwargs["max_overflow"] = 16
        self._engine: Engine = create_engine(self.db_url, **eng_kwargs)
        if url_obj.drivername.startswith("sqlite"):
            @sa_event.listens_for(self._engine, "connect")
            def _cfg_sq(dbapi_conn: Any, _rec: Any) -> None:
                cur = dbapi_conn.cursor()
                try:
                    cur.execute("PRAGMA journal_mode=WAL")
                    cur.execute("PRAGMA busy_timeout=10000")
                finally:
                    cur.close()

        self._meta = MetaData()
        self._users_tbl = Table(
            "oo_web_users",
            self._meta,
            Column("username", String(128), primary_key=True),
            Column("display_name", String(256), nullable=False),
            Column("password_hash", Text, nullable=False),
            Column("actor_id", String(256), nullable=False),
            Column("role", String(128), nullable=False),
            Column("rls_tags_json", Text, nullable=False, default="{}"),
            Column("surface", String(32), nullable=False, default="role"),
            Column("active", Integer, nullable=False, default=1),
            Column("is_admin", Integer, nullable=False, default=0),
            Column("created_at", String(64), nullable=False),
            Column("updated_at", String(64), nullable=False),
        )
        self._sessions_tbl = Table(
            "oo_web_sessions",
            self._meta,
            Column("token_hash", String(128), primary_key=True),
            Column("username", String(128), nullable=False),
            Column("csrf_token", String(128), nullable=False),
            Column("m0_session_id", String(128), nullable=False, default=""),
            Column("created_at", String(64), nullable=False),
            Column("expires_at", String(64), nullable=False),
            Column("last_seen_at", String(64), nullable=False),
            Column("revoked", Integer, nullable=False, default=0),
            Index("ix_oo_web_sessions_user", "username"),
        )
        self._workers_tbl = Table(
            "oo_web_session_workers",
            self._meta,
            Column("m0_session_id", String(128), primary_key=True),
            Column("token_hash", String(128), nullable=False),
            Column("username", String(128), nullable=False, default=""),
            Column("node_id", String(128), nullable=False),
            Column("created_at", String(64), nullable=False),
            Index("ix_oo_web_workers_tok", "token_hash"),
        )
        self._attempts_tbl = Table(
            "oo_web_login_attempts",
            self._meta,
            Column("attempt_id", String(64), primary_key=True),
            Column("rate_key", String(256), nullable=False),
            Column("attempted_ts", Float, nullable=False),
            Index("ix_oo_web_login_attempts_key", "rate_key", "attempted_ts"),
        )
        self._init_db()

    def close(self) -> None:
        self._engine.dispose()

    def ping(self) -> bool:
        try:
            with self._engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            return True
        except Exception:
            return False

    def _init_db(self) -> None:
        with self._lock:
            self._meta.create_all(self._engine)
            # Backfill username column on pre-existing users_auth DBs (safe additive migration)
            try:
                from sqlalchemy import inspect as _sa_insp

                w_cols = {c["name"] for c in _sa_insp(self._engine).get_columns("oo_web_session_workers")}
                if "username" not in w_cols:
                    with self._engine.begin() as conn:
                        conn.execute(
                            text("ALTER TABLE oo_web_session_workers ADD COLUMN username VARCHAR(128) NOT NULL DEFAULT ''")
                        )
            except Exception:
                pass
            if self.db_path is not None and self.db_path.is_file():
                try:
                    os.chmod(self.db_path, 0o600)
                except OSError:
                    pass

    @staticmethod
    def _row_to_user(row: Mapping[str, Any]) -> WebUserRecord:
        rls_raw = json.loads(row["rls_tags_json"]) if row["rls_tags_json"] else {}
        return WebUserRecord(
            username=str(row["username"]),
            display_name=str(row["display_name"]),
            actor_id=str(row["actor_id"]),
            role=str(row["role"]),
            rls_tags={str(k): str(v) for k, v in rls_raw.items()} if isinstance(rls_raw, dict) else {},
            surface=str(row["surface"] or "role"),
            active=bool(row["active"]),
            is_admin=bool(row["is_admin"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    def create_user(
        self,
        username: str,
        password: str,
        *,
        role: str,
        actor_id: str | None = None,
        display_name: str | None = None,
        rls_tags: Mapping[str, str] | None = None,
        surface: str = "role",
        is_admin: bool = False,
        upsert: bool = False,
    ) -> WebUserRecord:
        uname = str(username or "").strip()
        if not uname:
            raise ValueError("用户名不能为空")
        eff_role = str(role or "").strip()
        if not eff_role:
            raise ValueError("岗位角色不能为空")
        eff_surface = str(surface or "role").strip().lower()
        if eff_surface not in ("role", "mailbox"):
            raise ValueError(f"不支持的界面类型：{eff_surface!r}")
        eff_actor_id = str(actor_id or f"user:{uname}").strip()
        eff_disp = str(display_name or uname).strip()
        pwd_hash = hash_password(password)
        rls_clean = {str(k): str(v) for k, v in (rls_tags or {}).items() if v is not None and str(v) != ""}
        rls_json = json.dumps(rls_clean, ensure_ascii=False, sort_keys=True)
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._engine.begin() as conn:
            existing = conn.execute(
                select(self._users_tbl.c.username).where(self._users_tbl.c.username == uname)
            ).first()
            if existing is not None:
                if not upsert:
                    raise ValueError(f"用户 {uname!r} 已存在")
                conn.execute(
                    update(self._users_tbl)
                    .where(self._users_tbl.c.username == uname)
                    .values(
                        display_name=eff_disp,
                        password_hash=pwd_hash,
                        actor_id=eff_actor_id,
                        role=eff_role,
                        rls_tags_json=rls_json,
                        surface=eff_surface,
                        active=1,
                        is_admin=1 if is_admin else 0,
                        updated_at=now,
                    )
                )
            else:
                try:
                    conn.execute(
                        self._users_tbl.insert().values(
                            username=uname,
                            display_name=eff_disp,
                            password_hash=pwd_hash,
                            actor_id=eff_actor_id,
                            role=eff_role,
                            rls_tags_json=rls_json,
                            surface=eff_surface,
                            active=1,
                            is_admin=1 if is_admin else 0,
                            created_at=now,
                            updated_at=now,
                        )
                    )
                except SAIntegrityError as exc:
                    raise ValueError(f"用户 {uname!r} 已存在") from exc
            row = conn.execute(select(self._users_tbl).where(self._users_tbl.c.username == uname)).mappings().first()
            assert row is not None
            return self._row_to_user(row)

    def get_user(self, username: str) -> WebUserRecord | None:
        with self._engine.connect() as conn:
            row = (
                conn.execute(select(self._users_tbl).where(self._users_tbl.c.username == str(username).strip()))
                .mappings()
                .first()
            )
            return self._row_to_user(row) if row is not None else None

    def list_users(self) -> list[WebUserRecord]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(self._users_tbl).order_by(self._users_tbl.c.username.asc())).mappings().all()
            return [self._row_to_user(r) for r in rows]

    def count_users(self) -> int:
        with self._engine.connect() as conn:
            val = conn.execute(
                select(func.count()).select_from(self._users_tbl).where(self._users_tbl.c.active == 1)
            ).scalar()
            return int(val or 0)

    def set_user_active(self, username: str, active: bool) -> list[str]:
        """Enable or disable a user; disabling revokes all active sessions across all nodes."""
        uname = str(username).strip()
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._engine.begin() as conn:
            res = conn.execute(
                update(self._users_tbl)
                .where(self._users_tbl.c.username == uname)
                .values(active=1 if active else 0, updated_at=now)
            )
            if res.rowcount == 0:
                raise AuthError("USER_NOT_FOUND", f"用户 {uname!r} 不存在", status_code=404)
            revoked_m0: list[str] = []
            if not active:
                sess_rows = (
                    conn.execute(
                        select(self._sessions_tbl.c.token_hash, self._sessions_tbl.c.m0_session_id).where(
                            self._sessions_tbl.c.username == uname,
                            self._sessions_tbl.c.revoked == 0,
                        )
                    )
                    .mappings()
                    .all()
                )
                tok_hashes = [str(r["token_hash"]) for r in sess_rows]
                revoked_set = {str(r["m0_session_id"]) for r in sess_rows if r["m0_session_id"]}
                if tok_hashes:
                    w_rows = conn.execute(
                        select(self._workers_tbl.c.m0_session_id).where(
                            self._workers_tbl.c.token_hash.in_(tok_hashes)
                        )
                    ).scalars().all()
                    revoked_set.update(str(s) for s in w_rows if s)
                    conn.execute(delete(self._workers_tbl).where(self._workers_tbl.c.token_hash.in_(tok_hashes)))
                revoked_m0 = sorted(revoked_set)
                conn.execute(
                    update(self._sessions_tbl).where(self._sessions_tbl.c.username == uname).values(revoked=1)
                )
            return revoked_m0

    def change_password(
        self,
        username: str,
        old_password: str,
        new_password: str,
        *,
        keep_token_hash: str | None = None,
    ) -> None:
        uname = str(username).strip()
        with self._lock, self._engine.begin() as conn:
            row = conn.execute(select(self._users_tbl).where(self._users_tbl.c.username == uname)).mappings().first()
            if row is None or not verify_password(old_password, str(row["password_hash"])):
                raise AuthError("INVALID_CREDENTIALS", "原密码不正确", status_code=401)
            new_hash = hash_password(new_password)
            now = datetime.now(timezone.utc).isoformat()
            conn.execute(
                update(self._users_tbl)
                .where(self._users_tbl.c.username == uname)
                .values(password_hash=new_hash, updated_at=now)
            )
            if keep_token_hash:
                conn.execute(
                    update(self._sessions_tbl)
                    .where(self._sessions_tbl.c.username == uname, self._sessions_tbl.c.token_hash != keep_token_hash)
                    .values(revoked=1)
                )
            else:
                conn.execute(
                    update(self._sessions_tbl).where(self._sessions_tbl.c.username == uname).values(revoked=1)
                )

    def _check_rate_limit_conn(self, conn: Any, rate_key: str, now_ts: float) -> None:
        cutoff = now_ts - float(self.lockout_window_seconds)
        conn.execute(
            delete(self._attempts_tbl).where(
                self._attempts_tbl.c.rate_key == rate_key,
                self._attempts_tbl.c.attempted_ts < cutoff,
            )
        )
        rows = (
            conn.execute(
                select(self._attempts_tbl.c.attempted_ts)
                .where(self._attempts_tbl.c.rate_key == rate_key)
                .order_by(self._attempts_tbl.c.attempted_ts.asc())
            )
            .scalars()
            .all()
        )
        if len(rows) >= self.max_login_failures:
            wait_s = max(1, int(self.lockout_window_seconds - (now_ts - float(rows[0]))))
            raise AuthError(
                "RATE_LIMITED",
                f"登录失败次数过多，请 {wait_s} 秒后再试",
                status_code=429,
            )

    def authenticate(
        self,
        username: str,
        password: str,
        *,
        client_ip: str = "127.0.0.1",
    ) -> tuple[WebUserRecord, str, str]:
        uname = str(username or "").strip()
        rate_key = f"{uname.lower()}|{str(client_ip or '127.0.0.1')}"
        now_dt = datetime.now(timezone.utc)
        now_ts = now_dt.timestamp()
        with self._lock:
            with self._engine.begin() as conn:
                self._check_rate_limit_conn(conn, rate_key, now_ts)
                row = conn.execute(select(self._users_tbl).where(self._users_tbl.c.username == uname)).mappings().first()
                if row is None or not verify_password(password, str(row["password_hash"])):
                    conn.execute(
                        self._attempts_tbl.insert().values(
                            attempt_id=uuid.uuid4().hex,
                            rate_key=rate_key,
                            attempted_ts=now_ts,
                        )
                    )
                    auth_fail: AuthError | None = AuthError("INVALID_CREDENTIALS", "用户名或密码错误", status_code=401)
                elif not bool(row["active"]):
                    auth_fail = AuthError("USER_DISABLED", "该账号已停用，请联系管理员", status_code=403)
                else:
                    auth_fail = None
                    conn.execute(delete(self._attempts_tbl).where(self._attempts_tbl.c.rate_key == rate_key))
                    user = self._row_to_user(row)
                    raw_token = secrets.token_urlsafe(32)
                    csrf_token = secrets.token_urlsafe(24)
                    exp_dt = now_dt + timedelta(seconds=self.session_ttl_seconds)
                    conn.execute(
                        self._sessions_tbl.insert().values(
                            token_hash=_token_digest(raw_token),
                            username=user.username,
                            csrf_token=csrf_token,
                            m0_session_id="",
                            created_at=now_dt.isoformat(),
                            expires_at=exp_dt.isoformat(),
                            last_seen_at=now_dt.isoformat(),
                            revoked=0,
                        )
                    )
                    return user, raw_token, csrf_token
            assert auth_fail is not None
            raise auth_fail

    def bind_m0_session(
        self,
        raw_token: str,
        m0_session_id: str,
        *,
        node_id: str = "default",
        username: str = "",
    ) -> None:
        th = _token_digest(raw_token)
        sid = str(m0_session_id)
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._engine.begin() as conn:
            eff_user = str(username or "").strip()
            if not eff_user:
                u_row = conn.execute(
                    select(self._sessions_tbl.c.username).where(self._sessions_tbl.c.token_hash == th)
                ).first()
                if u_row is not None:
                    eff_user = str(u_row[0] or "")
            conn.execute(
                update(self._sessions_tbl).where(self._sessions_tbl.c.token_hash == th).values(m0_session_id=sid)
            )
            exists_w = conn.execute(
                select(self._workers_tbl.c.m0_session_id).where(self._workers_tbl.c.m0_session_id == sid)
            ).first()
            if exists_w is None:
                conn.execute(
                    self._workers_tbl.insert().values(
                        m0_session_id=sid,
                        token_hash=th,
                        username=eff_user,
                        node_id=str(node_id),
                        created_at=now,
                    )
                )
            else:
                conn.execute(
                    update(self._workers_tbl)
                    .where(self._workers_tbl.c.m0_session_id == sid)
                    .values(token_hash=th, username=eff_user, node_id=str(node_id))
                )

    def owns_m0_session(
        self,
        token_hash: str,
        m0_session_id: str,
        *,
        username: str | None = None,
    ) -> bool:
        """Check whether ``m0_session_id`` belongs to this authenticated user (strictly blocks cross-user hijack)."""
        sid = str(m0_session_id or "").strip()
        if not sid:
            return False
        want_user = str(username or "").strip()
        with self._engine.connect() as conn:
            row = conn.execute(
                select(self._workers_tbl.c.token_hash, self._workers_tbl.c.username).where(
                    self._workers_tbl.c.m0_session_id == sid
                )
            ).first()
            if row is not None:
                if hmac.compare_digest(str(row[0]), str(token_hash)):
                    return True
                if want_user:
                    w_user = str(row[1] or "").strip()
                    if w_user and hmac.compare_digest(w_user, want_user):
                        return True
                    # Back-compat fallback for pre-migration rows without username populated
                    if not w_user:
                        owner_row = conn.execute(
                            select(self._sessions_tbl.c.username).where(self._sessions_tbl.c.token_hash == str(row[0]))
                        ).first()
                        if owner_row is not None and hmac.compare_digest(str(owner_row[0]), want_user):
                            return True
            srow = conn.execute(
                select(self._sessions_tbl.c.token_hash, self._sessions_tbl.c.username).where(
                    self._sessions_tbl.c.m0_session_id == sid
                )
            ).first()
            if srow is not None:
                if hmac.compare_digest(str(srow[0]), str(token_hash)):
                    return True
                if want_user and hmac.compare_digest(str(srow[1]), want_user):
                    return True
            return False

    def verify_session(self, raw_token: str | None) -> AuthenticatedSession | None:
        if not raw_token:
            return None
        th = _token_digest(raw_token)
        now_dt = datetime.now(timezone.utc)
        with self._engine.begin() as conn:
            j = self._sessions_tbl.join(
                self._users_tbl, self._users_tbl.c.username == self._sessions_tbl.c.username
            )
            row = (
                conn.execute(
                    select(
                        self._sessions_tbl.c.token_hash,
                        self._sessions_tbl.c.username,
                        self._sessions_tbl.c.csrf_token,
                        self._sessions_tbl.c.m0_session_id,
                        self._sessions_tbl.c.expires_at,
                        self._sessions_tbl.c.revoked,
                        self._users_tbl.c.display_name,
                        self._users_tbl.c.actor_id,
                        self._users_tbl.c.role,
                        self._users_tbl.c.rls_tags_json,
                        self._users_tbl.c.surface,
                        self._users_tbl.c.active,
                        self._users_tbl.c.is_admin,
                        self._users_tbl.c.created_at.label("u_created_at"),
                        self._users_tbl.c.updated_at.label("u_updated_at"),
                    )
                    .select_from(j)
                    .where(self._sessions_tbl.c.token_hash == th)
                )
                .mappings()
                .first()
            )
            if row is None or bool(row["revoked"]) or not bool(row["active"]):
                return None
            try:
                exp_dt = datetime.fromisoformat(str(row["expires_at"]))
                if exp_dt.tzinfo is None:
                    exp_dt = exp_dt.replace(tzinfo=timezone.utc)
            except Exception:
                return None
            if now_dt >= exp_dt:
                conn.execute(
                    update(self._sessions_tbl).where(self._sessions_tbl.c.token_hash == th).values(revoked=1)
                )
                return None
            conn.execute(
                update(self._sessions_tbl)
                .where(self._sessions_tbl.c.token_hash == th)
                .values(last_seen_at=now_dt.isoformat())
            )
            rls_raw = json.loads(row["rls_tags_json"]) if row["rls_tags_json"] else {}
            user = WebUserRecord(
                username=str(row["username"]),
                display_name=str(row["display_name"]),
                actor_id=str(row["actor_id"]),
                role=str(row["role"]),
                rls_tags={str(k): str(v) for k, v in rls_raw.items()} if isinstance(rls_raw, dict) else {},
                surface=str(row["surface"] or "role"),
                active=bool(row["active"]),
                is_admin=bool(row["is_admin"]),
                created_at=str(row["u_created_at"]),
                updated_at=str(row["u_updated_at"]),
            )
            return AuthenticatedSession(
                token_hash=th,
                user=user,
                csrf_token=str(row["csrf_token"]),
                m0_session_id=str(row["m0_session_id"] or ""),
                expires_at=str(row["expires_at"]),
            )

    def revoke_session(self, raw_token: str | None) -> str:
        if not raw_token:
            return ""
        th = _token_digest(raw_token)
        with self._lock, self._engine.begin() as conn:
            row = (
                conn.execute(
                    select(self._sessions_tbl.c.m0_session_id).where(self._sessions_tbl.c.token_hash == th)
                )
                .mappings()
                .first()
            )
            conn.execute(update(self._sessions_tbl).where(self._sessions_tbl.c.token_hash == th).values(revoked=1))
            conn.execute(delete(self._workers_tbl).where(self._workers_tbl.c.token_hash == th))
            return str(row["m0_session_id"] or "") if row else ""


# -- Responsive Chinese Business Login & Authenticated Shell HTML ----------
LOGIN_PAGE_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1" />
<title>登录 · __SITE_TITLE__</title>
<style>
  *, *::before, *::after { box-sizing: border-box; }
  html, body {
    margin: 0; padding: 0; min-height: 100vh;
    background: linear-gradient(155deg, #f1f5f9 0%, #e2e8f0 100%);
    font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif;
    color: #0f172a; display: flex; align-items: center; justify-content: center;
  }
  .login-card {
    width: min(410px, calc(100vw - 28px));
    background: #ffffff; border-radius: 14px; padding: 28px 24px 24px;
    border: 1px solid #cbd5e1; box-shadow: 0 18px 42px rgba(15,23,42,.10);
  }
  .brand { font-size: 20px; font-weight: 700; color: #0f172a; margin: 0 0 4px; }
  .sub { font-size: 13px; color: #475569; margin: 0 0 22px; }
  .field { margin-bottom: 14px; }
  .field label { display: block; font-size: 13px; font-weight: 600; color: #334155; margin-bottom: 6px; }
  .field input {
    width: 100%; height: 42px; padding: 0 12px; border-radius: 8px;
    border: 1px solid #cbd5e1; font-size: 15px; color: #0f172a; background: #fff;
  }
  .field input:focus { outline: none; border-color: #2563eb; box-shadow: 0 0 0 3px rgba(37,99,235,.15); }
  .btn {
    width: 100%; height: 44px; border: 0; border-radius: 8px; cursor: pointer;
    background: #1d4ed8; color: #ffffff; font-size: 15px; font-weight: 600; margin-top: 6px;
  }
  .btn:hover { background: #1e40af; }
  .btn:disabled { opacity: .6; cursor: not-allowed; }
  .err {
    margin-top: 12px; padding: 10px 12px; border-radius: 8px; display: none;
    background: #fef2f2; border: 1px solid #fecaca; color: #b91c1c; font-size: 13px;
  }
</style>
</head>
<body>
  <main class="login-card">
    <h1 class="brand">__SITE_TITLE__</h1>
    <p class="sub">请使用您的员工账号登录业务工作台</p>
    <form id="loginForm" autocomplete="on">
      <div class="field">
        <label for="username">账号</label>
        <input id="username" name="username" type="text" required autocomplete="username" placeholder="请输入员工账号" />
      </div>
      <div class="field">
        <label for="password">密码</label>
        <input id="password" name="password" type="password" required autocomplete="current-password" placeholder="请输入登录密码" />
      </div>
      <button id="submitBtn" class="btn" type="submit">登录工作台</button>
      <div id="errBox" class="err" role="alert"></div>
    </form>
  </main>
<script>
  const form = document.getElementById("loginForm");
  const errBox = document.getElementById("errBox");
  const btn = document.getElementById("submitBtn");
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    errBox.style.display = "none";
    btn.disabled = true;
    btn.textContent = "正在验证...";
    try {
      const resp = await fetch("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          username: document.getElementById("username").value.trim(),
          password: document.getElementById("password").value,
        }),
      });
      const data = await resp.json();
      if (!resp.ok || !data.ok) {
        errBox.textContent = data.message || "登录失败，请检查账号和密码";
        errBox.style.display = "block";
        btn.disabled = false;
        btn.textContent = "登录工作台";
        return;
      }
      window.location.replace("/");
    } catch (err) {
      errBox.textContent = "网络连接异常，请稍后重试";
      errBox.style.display = "block";
      btn.disabled = false;
      btn.textContent = "登录工作台";
    }
  });
</script>
</body>
</html>
"""

PROD_WORKBENCH_HOST_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>__SITE_TITLE__</title>
<style>
  html, body { margin:0; padding:0; height:100%; background:#f1f5f9; font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif; }
  .shell { display:flex; flex-direction:column; height:100vh; height:100dvh; }
  .topbar {
    display:flex; flex-wrap:wrap; gap:8px; align-items:center; justify-content:space-between;
    padding:8px 14px; background:#0f172a; color:#f8fafc; min-height:46px;
  }
  .topbar-left { display:flex; align-items:center; gap:10px; min-width:0; }
  .brand { font-weight:700; font-size:14px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .topbar-right { display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
  .user-pill {
    font-size:12px; padding:3px 10px; border-radius:999px;
    background:#1e293b; border:1px solid #334155; color:#e2e8f0;
  }
  .btn-top {
    border:1px solid #475569; background:#1e293b; color:#f8fafc;
    border-radius:7px; padding:5px 10px; font-size:12px; cursor:pointer;
  }
  .btn-top:hover { background:#334155; }
  .stage { flex:1; min-height:0; }
  iframe { width:100%; height:100%; border:0; display:block; background:#fff; }
  @media (max-width: 640px) {
    .topbar { padding:8px 10px; }
    .brand { font-size:13px; max-width:52vw; }
    .user-pill { font-size:11px; padding:2px 8px; }
  }
</style>
</head>
<body>
<div class="shell">
  <header class="topbar">
    <div class="topbar-left">
      <span class="brand">__SITE_TITLE__</span>
    </div>
    <div class="topbar-right">
      <span class="user-pill" id="userPill"></span>
      <button class="btn-top" id="logoutBtn" type="button">退出登录</button>
    </div>
  </header>
  <div class="stage"><iframe id="appFrame" src="/app.html"></iframe></div>
</div>
<script>
  const AUTH_CTX = __AUTH_CTX_JSON__;
  const frame = document.getElementById("appFrame");
  const roleLabel = AUTH_CTX.user.role_label || AUTH_CTX.user.role;
  document.getElementById("userPill").textContent = `${AUTH_CTX.user.display_name} · ${roleLabel}`;

  async function rpc(method, params) {
    const r = await fetch("/rpc", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-OO-CSRF-Token": AUTH_CTX.csrf_token,
      },
      body: JSON.stringify({ jsonrpc: "2.0", id: Math.floor(Math.random() * 1e9), method, params }),
    });
    if (r.status === 401) {
      window.location.replace("/login");
      return { error: { code: -32001, message: "登录已过期，请重新登录" } };
    }
    return await r.json();
  }

  function postToApp(msg) {
    if (frame.contentWindow) frame.contentWindow.postMessage(msg, window.location.origin);
  }

  async function loadUserWorkbench() {
    const resp = await rpc("tools/call", {
      name: "get_role_handbook",
      arguments: { session_id: AUTH_CTX.session_id, emit_cards: true },
    });
    if (resp && resp.result) {
      postToApp({ jsonrpc: "2.0", method: "ui/notifications/tool-result", params: resp.result });
    }
  }

  window.addEventListener("message", async (ev) => {
    if (ev.source !== frame.contentWindow) return;
    const msg = ev.data;
    if (!msg || typeof msg !== "object" || msg.jsonrpc !== "2.0") return;
    const { id, method, params } = msg;
    if (method === "ui/initialize") {
      postToApp({
        jsonrpc: "2.0",
        id,
        result: {
          protocolVersion: "2026-01-26",
          hostInfo: { name: "openontology-prod-web", version: "4.1.0" },
          hostCapabilities: { serverTools: {} },
          hostContext: { theme: "light", displayMode: "inline", hideSessionBar: !AUTH_CTX.user.is_admin },
        },
      });
      return;
    }
    if (method === "ui/notifications/initialized") {
      await loadUserWorkbench();
      return;
    }
    if (method === "tools/call") {
      const resp = await rpc("tools/call", params || {});
      if (resp && resp.error !== undefined) {
        postToApp({ jsonrpc: "2.0", id, error: resp.error });
      } else {
        postToApp({ jsonrpc: "2.0", id, result: resp ? resp.result : {} });
      }
      return;
    }
    if (method === "ui/message" || method === "ui/update-model-context") {
      if (id !== undefined) postToApp({ jsonrpc: "2.0", id, result: {} });
      return;
    }
    if (id !== undefined) postToApp({ jsonrpc: "2.0", id, result: {} });
  });

  document.getElementById("logoutBtn").addEventListener("click", async () => {
    await fetch("/api/auth/logout", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-OO-CSRF-Token": AUTH_CTX.csrf_token },
      body: "{}",
    });
    window.location.replace("/login");
  });
</script>
</body>
</html>
"""

PUBLIC_PORTAL_HOST_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>对外客户自助服务台 · __SITE_TITLE__</title>
<style>
  html, body { margin:0; padding:0; height:100%; background:#f1f5f9; font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif; }
  .shell { display:flex; flex-direction:column; height:100vh; height:100dvh; }
  .topbar {
    display:flex; flex-wrap:wrap; gap:8px; align-items:center; justify-content:space-between;
    padding:8px 14px; background:#0f172a; color:#f8fafc; min-height:46px;
  }
  .brand { font-weight:700; font-size:14px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .badge { font-size:12px; padding:3px 10px; border-radius:999px; background:#1e293b; border:1px solid #334155; color:#cbd5e1; }
  .stage { flex:1; min-height:0; }
  iframe { width:100%; height:100%; border:0; display:block; background:#fff; }
</style>
</head>
<body>
<div class="shell">
  <header class="topbar">
    <span class="brand">__SITE_TITLE__ · 客户自助服务台</span>
    <span class="badge">独立访客会话</span>
  </header>
  <div class="stage"><iframe id="appFrame" src="/public/app.html"></iframe></div>
</div>
<script>
  const PUB_CTX = __PUB_CTX_JSON__;
  const frame = document.getElementById("appFrame");
  async function rpc(method, params) {
    const r = await fetch("/api/public/rpc", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-OO-CSRF-Token": PUB_CTX.csrf_token,
      },
      body: JSON.stringify({ jsonrpc: "2.0", id: Math.floor(Math.random() * 1e9), method, params }),
    });
    return await r.json();
  }
  function postToApp(msg) {
    if (frame.contentWindow) frame.contentWindow.postMessage(msg, window.location.origin);
  }
  async function loadPublicPortal() {
    const resp = await rpc("tools/call", {
      name: "get_role_handbook",
      arguments: { session_id: PUB_CTX.session_id, emit_cards: true },
    });
    if (resp && resp.result) {
      postToApp({ jsonrpc: "2.0", method: "ui/notifications/tool-result", params: resp.result });
    }
  }
  window.addEventListener("message", async (ev) => {
    if (ev.source !== frame.contentWindow) return;
    const msg = ev.data;
    if (!msg || typeof msg !== "object" || msg.jsonrpc !== "2.0") return;
    const { id, method, params } = msg;
    if (method === "ui/initialize") {
      postToApp({
        jsonrpc: "2.0",
        id,
        result: {
          protocolVersion: "2026-01-26",
          hostInfo: { name: "openontology-prod-public", version: "4.1.0" },
          hostCapabilities: { serverTools: {} },
          hostContext: { theme: "light", displayMode: "inline", hideSessionBar: true },
        },
      });
      return;
    }
    if (method === "ui/notifications/initialized") {
      await loadPublicPortal();
      return;
    }
    if (method === "tools/call") {
      const resp = await rpc("tools/call", params || {});
      if (resp && resp.error !== undefined) {
        postToApp({ jsonrpc: "2.0", id, error: resp.error });
      } else {
        postToApp({ jsonrpc: "2.0", id, result: resp ? resp.result : {} });
      }
      return;
    }
    if (id !== undefined) postToApp({ jsonrpc: "2.0", id, result: {} });
  });
</script>
</body>
</html>
"""


def _safe_script_json(obj: Any) -> str:
    return (
        json.dumps(obj, ensure_ascii=False)
        .replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def create_production_web_server(
    runtime_module: str,
    *,
    db_path: Path | str | None = None,
    db_url: str | None = None,
    auth_db_path: Path | str | None = None,
    auth_db_url: str | None = None,
    work_dir: Path | str | None = None,
    attachments_dir: Path | str | None = None,
    backup_dir: Path | str | None = None,
    node_id: str | None = None,
    host: str = "127.0.0.1",
    port: int = 8080,
    site_title: str = "OpenOntology 业务工作台",
    trust_proxy: bool = False,
    secure_cookies: bool = False,
    auto_migrate: bool = True,
    auto_backup: bool = True,
    backup_keep_last: int = 14,
    max_live_workers: int = 32,
    outbox_sweep_interval: float = 5.0,
    extra_routes: Mapping[str, Callable[..., bool]] | None = None,
) -> tuple[ThreadingHTTPServer, Any, UserAuthStore]:
    """Create a production multi-user authenticated concurrent HTTP server for an ontology runtime.

    Supports BOTH single-node SQLite WAL (`db_path=...`) AND stateless multi-node PostgreSQL
    deployments (`db_url="postgresql+psycopg://..."`, `auth_db_url="postgresql+psycopg://..."`,
    shared `attachments_dir`, and DB-backed sessions + distributed login throttling).
    """
    if not db_url and not db_path:
        raise ValueError("create_production_web_server requires either db_path or db_url")
    eff_db_url = _normalize_db_url(db_url if db_url else db_path)  # type: ignore[arg-type]
    eff_sqlite_file = resolve_sqlite_file_path(eff_db_url)
    eff_node_id = str(node_id or f"node-{uuid.uuid4().hex[:8]}").strip()

    if work_dir:
        eff_work = Path(work_dir).expanduser().resolve()
    elif eff_sqlite_file is not None:
        eff_work = eff_sqlite_file.parent / ".prod_web"
    else:
        eff_work = (Path.cwd() / ".prod_web" / eff_node_id).resolve()
    eff_work.mkdir(parents=True, exist_ok=True)

    eff_db: Path = eff_sqlite_file if eff_sqlite_file is not None else (eff_work / "remote_db.ref")
    if eff_sqlite_file is not None:
        eff_sqlite_file.parent.mkdir(parents=True, exist_ok=True)

    if auth_db_url:
        eff_auth_url = _normalize_db_url(auth_db_url)
    elif auth_db_path:
        eff_auth_url = _normalize_db_url(auth_db_path)
    elif eff_sqlite_file is None:
        # Multi-node PostgreSQL default: share auth/sessions/rate-limit tables in the same PostgreSQL cluster!
        eff_auth_url = eff_db_url
    else:
        eff_auth_url = _normalize_db_url(eff_work / "users_auth.sqlite3")

    eff_att_dir = (
        Path(attachments_dir).expanduser().resolve()
        if attachments_dir
        else ((eff_sqlite_file.parent / ".attachments") if eff_sqlite_file is not None else (eff_work / ".attachments"))
    )
    eff_att_dir.mkdir(parents=True, exist_ok=True)
    eff_backup_dir = (
        Path(backup_dir).expanduser().resolve()
        if backup_dir
        else ((eff_sqlite_file.parent / ".backups") if eff_sqlite_file is not None else (eff_work / ".backups"))
    )

    if auto_backup:
        if eff_sqlite_file is not None and eff_sqlite_file.is_file() and eff_sqlite_file.stat().st_size > 0:
            backup_sqlite_db(eff_sqlite_file, backup_dir=eff_backup_dir, reason="prod_startup", keep_last=backup_keep_last)
        elif eff_sqlite_file is None and eff_db_url.startswith("postgresql"):
            try:
                backup_postgres_db(eff_db_url, backup_dir=eff_backup_dir, reason="prod_startup", keep_last=backup_keep_last)
            except Exception:
                pass

    auth_store = UserAuthStore(eff_auth_url, db_url=eff_auth_url)
    srv = create_m0_mcp_server(
        allow_admin=True,
        switcher_mode="production",
        allow_multi_user_sessions=True,
        session_store_path=eff_work / f"sessions_{eff_node_id}.json",
        society_dir=eff_work / "society",
        max_live_workers=max(8, int(max_live_workers)),
        worker_env={
            "OO_AUTO_MIGRATE": "1" if auto_migrate else "0",
            "OO_AUTO_BACKUP": "1" if auto_backup else "0",
            "OO_ATTACHMENTS_DIR": str(eff_att_dir),
            "OO_BACKUP_DIR": str(eff_backup_dir),
        },
    )
    app_html_cache: dict[str, bytes] = {}
    app_cache_lock = threading.Lock()
    node_m0_map: dict[str, str] = {}
    node_m0_lock = threading.RLock()
    pub_visitor_sessions: dict[str, dict[str, str]] = {}
    pub_visitor_lock = threading.RLock()
    safe_title = html.escape(site_title, quote=True)
    login_html_bytes = LOGIN_PAGE_HTML.replace("__SITE_TITLE__", safe_title).encode("utf-8")

    # Background Outbox Sweeper (flushes PENDING / FAILED / expired-lease outbox rows after contention or crash)
    sweeper_stop = threading.Event()

    def _outbox_sweeper_loop() -> None:
        interval = max(0.25, float(outbox_sweep_interval or 5.0))
        while not sweeper_stop.wait(interval):
            try:
                srv.session_manager.dispatch_pending_outbox(limit=200)
            except Exception:
                pass

    sweeper_thread: threading.Thread | None = None
    if outbox_sweep_interval and float(outbox_sweep_interval) > 0:
        sweeper_thread = threading.Thread(target=_outbox_sweeper_loop, name=f"oo-outbox-sweeper-{eff_node_id}", daemon=True)
        sweeper_thread.start()

    def _check_business_db_ready() -> bool:
        if eff_sqlite_file is not None:
            return eff_sqlite_file.parent.is_dir()
        try:
            probe_eng = create_engine(eff_db_url, future=True)
            try:
                with probe_eng.connect() as conn:
                    conn.execute(text("SELECT 1"))
                return True
            finally:
                probe_eng.dispose()
        except Exception:
            return False

    def _ensure_user_m0_session(auth_sess: AuthenticatedSession, raw_token: str) -> str:
        with node_m0_lock:
            existing_sids = {s["session_id"] for s in srv.session_manager.list_sessions()}
            cached_local = node_m0_map.get(auth_sess.token_hash)
            if cached_local and cached_local in existing_sids:
                return cached_local
            if auth_sess.m0_session_id and auth_sess.m0_session_id in existing_sids:
                node_m0_map[auth_sess.token_hash] = auth_sess.m0_session_id
                return auth_sess.m0_session_id
            user = auth_sess.user
            open_args: dict[str, Any] = {
                "runtime_module": runtime_module,
                "role": user.role,
                "actor_id": user.actor_id,
                "actor_display_name": user.display_name,
                "surface": user.surface,
                "mode": "live",
                "emit_cards": True,
                "unmasked": bool(user.is_admin),
                "ui_initiated": True,
            }
            if eff_sqlite_file is not None:
                open_args["db_path"] = str(eff_sqlite_file)
            else:
                open_args["db_url"] = eff_db_url
            if user.rls_tags:
                open_args["rls_tags"] = dict(user.rls_tags)
            try:
                opened = srv.session_manager.open_session(
                    OpenSessionParams.model_validate(open_args),
                    worker_allow_admin=bool(user.is_admin),
                )
            except Exception as exc:
                raise AuthError("SESSION_INIT_FAILED", str(exc) or "无法初始化岗位会话", status_code=500) from exc
            sid = str(opened["session_id"])
            node_m0_map[auth_sess.token_hash] = sid
            auth_store.bind_m0_session(raw_token, sid, node_id=eff_node_id, username=user.username)
            return sid

    def _ensure_public_visitor_session(raw_visitor_tok: str) -> dict[str, str]:
        vhash = _token_digest(raw_visitor_tok)
        visitor_actor_id = f"ext:visitor:{vhash[:12]}"
        with pub_visitor_lock:
            existing_sids = {s["session_id"] for s in srv.session_manager.list_sessions()}
            rec = pub_visitor_sessions.get(vhash)
            if rec is not None and rec["session_id"] in existing_sids:
                return rec
            open_args: dict[str, Any] = {
                "runtime_module": runtime_module,
                "role": "__public__",
                "actor_id": visitor_actor_id,
                "actor_display_name": "外部访客",
                "surface": "public",
                "mode": "live",
                "emit_cards": True,
                "unmasked": False,
                "ui_initiated": True,
            }
            if eff_sqlite_file is not None:
                open_args["db_path"] = str(eff_sqlite_file)
            else:
                open_args["db_url"] = eff_db_url
            opened = srv.session_manager.open_session(
                OpenSessionParams.model_validate(open_args),
                worker_allow_admin=False,
            )
            csrf_tok = rec["csrf_token"] if rec is not None else secrets.token_urlsafe(24)
            out_rec = {
                "session_id": str(opened["session_id"]),
                "csrf_token": csrf_tok,
                "actor_id": visitor_actor_id,
            }
            pub_visitor_sessions[vhash] = out_rec
            if len(pub_visitor_sessions) > 512:
                pub_visitor_sessions.pop(next(iter(pub_visitor_sessions)))
            return out_rec

    class ProdHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *a: Any) -> None:
            pass

        def _client_ip(self) -> str:
            if trust_proxy:
                xff = str(self.headers.get("X-Forwarded-For") or "").strip()
                if xff:
                    return xff.split(",")[0].strip()
            return str(self.client_address[0]) if self.client_address else "127.0.0.1"

        def _is_https(self) -> bool:
            if secure_cookies:
                return True
            if trust_proxy:
                proto = str(self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
                return proto == "https"
            return False

        def _effective_host(self) -> str:
            if trust_proxy:
                xfh = str(self.headers.get("X-Forwarded-Host") or "").split(",")[0].strip()
                if xfh:
                    return xfh
            return str(self.headers.get("Host") or "").strip()

        def _is_same_origin(self, origin: str) -> bool:
            try:
                parsed = urlparse(origin)
            except Exception:
                return False
            expected_scheme = "https" if self._is_https() else "http"
            if parsed.scheme != expected_scheme:
                # Also allow http localhost when trust_proxy isn't enforcing https
                if not (parsed.scheme == "http" and not self._is_https()):
                    return False
            eff_host = self._effective_host()
            if eff_host:
                return parsed.netloc.lower() == eff_host.lower()
            actual_port = self.server.server_address[1]
            return parsed.hostname in ("127.0.0.1", "localhost") and parsed.port == actual_port

        def _read_cookie_named(self, name: str) -> str | None:
            raw_cookie = self.headers.get("Cookie")
            if not raw_cookie:
                return None
            c = SimpleCookie()
            try:
                c.load(raw_cookie)
            except Exception:
                return None
            morsel = c.get(name)
            return str(morsel.value) if morsel and morsel.value else None

        def _read_cookie_token(self) -> str | None:
            return self._read_cookie_named(_SESSION_COOKIE_NAME)

        def _set_public_visitor_cookie_header(self, raw_token: str) -> str:
            parts = [
                f"{_PUBLIC_VISITOR_COOKIE_NAME}={raw_token}",
                "Path=/",
                "HttpOnly",
                "SameSite=Lax",
                f"Max-Age={auth_store.session_ttl_seconds}",
            ]
            if self._is_https():
                parts.append("Secure")
            return "; ".join(parts)

        def _require_auth(self, *, require_csrf: bool = False) -> tuple[AuthenticatedSession, str] | None:
            raw_tok = self._read_cookie_token()
            sess = auth_store.verify_session(raw_tok)
            if sess is None or not raw_tok:
                self._send_json(401, {"ok": False, "error": "UNAUTHENTICATED", "message": "请先登录账号"})
                return None
            if require_csrf:
                origin = str(self.headers.get("Origin") or "").strip()
                if origin and not self._is_same_origin(origin):
                    self._send_json(403, {"ok": False, "error": "CROSS_ORIGIN_FORBIDDEN", "message": "禁止跨站请求"})
                    return None
                supplied = str(self.headers.get("X-OO-CSRF-Token") or "")
                if not supplied or not hmac.compare_digest(supplied, sess.csrf_token):
                    self._send_json(403, {"ok": False, "error": "CSRF_INVALID", "message": "CSRF 校验失败，请刷新页面重试"})
                    return None
            return sess, raw_tok

        def _send(
            self,
            status: int,
            body: bytes,
            ctype: str,
            *,
            extra_headers: Mapping[str, str] | None = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _send_json(
            self,
            status: int,
            payload: Any,
            *,
            extra_headers: Mapping[str, str] | None = None,
        ) -> None:
            out = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
            self._send(status, out, "application/json; charset=utf-8", extra_headers=extra_headers)

        def _read_json_body(self, max_bytes: int = 20 * 1024 * 1024) -> dict[str, Any] | None:
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                self._send_json(400, {"ok": False, "error": "INVALID_LENGTH", "message": "请求长度无效"})
                return None
            if length < 0 or length > max_bytes:
                self._send_json(413, {"ok": False, "error": "PAYLOAD_TOO_LARGE", "message": "请求体超过大小限制"})
                return None
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                parsed = json.loads(raw.decode("utf-8"))
                return parsed if isinstance(parsed, dict) else {}
            except Exception:
                self._send_json(400, {"ok": False, "error": "INVALID_JSON", "message": "JSON 解析失败"})
                return None

        def _set_session_cookie_header(self, raw_token: str) -> str:
            parts = [
                f"{_SESSION_COOKIE_NAME}={raw_token}",
                "Path=/",
                "HttpOnly",
                "SameSite=Lax",
                f"Max-Age={auth_store.session_ttl_seconds}",
            ]
            if self._is_https():
                parts.append("Secure")
            return "; ".join(parts)

        def _clear_session_cookie_header(self) -> str:
            parts = [f"{_SESSION_COOKIE_NAME}=", "Path=/", "HttpOnly", "SameSite=Lax", "Max-Age=0"]
            if self._is_https():
                parts.append("Secure")
            return "; ".join(parts)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            if path in ("/healthz", "/health"):
                self._send_json(200, {"ok": True})
                return
            if path == "/readyz":
                db_ok = _check_business_db_ready()
                auth_ok = auth_store.ping()
                ok_all = bool(db_ok and auth_ok)
                self._send_json(
                    200 if ok_all else 503,
                    {
                        "ok": ok_all,
                        "node_id": eff_node_id,
                        "db_backend": "sqlite" if eff_sqlite_file is not None else make_url(eff_db_url).get_backend_name(),
                        "db_ready": db_ok,
                        "auth_ready": auth_ok,
                        "auto_migrate": auto_migrate,
                        "auto_backup": auto_backup,
                        "active_users": auth_store.count_users() if auth_ok else 0,
                    },
                )
                return
            if path == "/login":
                self._send(200, login_html_bytes, "text/html; charset=utf-8")
                return
            if path in ("/public", "/public/"):
                raw_vtok = self._read_cookie_named(_PUBLIC_VISITOR_COOKIE_NAME)
                new_cookie_hdr: dict[str, str] | None = None
                if not raw_vtok:
                    raw_vtok = secrets.token_urlsafe(24)
                    new_cookie_hdr = {"Set-Cookie": self._set_public_visitor_cookie_header(raw_vtok)}
                try:
                    vctx = _ensure_public_visitor_session(raw_vtok)
                except Exception as exc:
                    self._send_json(404, {"ok": False, "error": "NO_PUBLIC_SURFACE", "message": str(exc)})
                    return
                pub_payload = {
                    "session_id": vctx["session_id"],
                    "csrf_token": vctx["csrf_token"],
                }
                page = (
                    PUBLIC_PORTAL_HOST_HTML.replace("__SITE_TITLE__", safe_title)
                    .replace("__PUB_CTX_JSON__", _safe_script_json(pub_payload))
                    .encode("utf-8")
                )
                self._send(200, page, "text/html; charset=utf-8", extra_headers=new_cookie_hdr)
                return
            if path == "/public/app.html":
                with app_cache_lock:
                    if "html" not in app_html_cache:
                        res = srv.read_resource(M0_APP_URI)
                        app_html_cache["html"] = res["contents"][0]["text"].encode("utf-8")
                    body = app_html_cache["html"]
                self._send(200, body, "text/html; charset=utf-8")
                return
            if path == "/api/auth/me":
                auth = self._require_auth(require_csrf=False)
                if auth is None:
                    return
                sess, raw_tok = auth
                sid = _ensure_user_m0_session(sess, raw_tok)
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "user": sess.user.to_public_dict(),
                        "csrf_token": sess.csrf_token,
                        "session_id": sid,
                    },
                )
                return
            if path in ("/", "/index.html"):
                raw_tok = self._read_cookie_token()
                sess = auth_store.verify_session(raw_tok)
                if sess is None or not raw_tok:
                    self._send(302, b"", "text/plain", extra_headers={"Location": "/login"})
                    return
                sid = _ensure_user_m0_session(sess, raw_tok)
                user_pub = sess.user.to_public_dict()
                sess_meta = next((s for s in srv.session_manager.list_sessions() if s.get("session_id") == sid), None)
                if sess_meta and sess_meta.get("role_label"):
                    user_pub["role_label"] = str(sess_meta["role_label"])
                ctx_payload = {
                    "user": user_pub,
                    "csrf_token": sess.csrf_token,
                    "session_id": sid,
                }
                page = (
                    PROD_WORKBENCH_HOST_HTML.replace("__SITE_TITLE__", safe_title)
                    .replace("__AUTH_CTX_JSON__", _safe_script_json(ctx_payload))
                    .encode("utf-8")
                )
                self._send(200, page, "text/html; charset=utf-8")
                return
            if path == "/app.html":
                auth = self._require_auth(require_csrf=False)
                if auth is None:
                    return
                with app_cache_lock:
                    if "html" not in app_html_cache:
                        res = srv.read_resource(M0_APP_URI)
                        app_html_cache["html"] = res["contents"][0]["text"].encode("utf-8")
                    body = app_html_cache["html"]
                self._send(200, body, "text/html; charset=utf-8")
                return
            if path == "/api/admin/users":
                auth = self._require_auth(require_csrf=False)
                if auth is None:
                    return
                sess, _ = auth
                if not sess.user.is_admin:
                    self._send_json(403, {"ok": False, "error": "ADMIN_REQUIRED", "message": "仅管理员可执行此操作"})
                    return
                self._send_json(200, {"ok": True, "users": [u.to_public_dict() for u in auth_store.list_users()]})
                return
            if path == "/api/admin/backups":
                auth = self._require_auth(require_csrf=False)
                if auth is None:
                    return
                sess, _ = auth
                if not sess.user.is_admin:
                    self._send_json(403, {"ok": False, "error": "ADMIN_REQUIRED", "message": "仅管理员可查看备份列表"})
                    return
                if eff_sqlite_file is not None:
                    baks = [b.to_dict() for b in list_sqlite_backups(eff_sqlite_file, backup_dir=eff_backup_dir)]
                else:
                    baks = [b.to_dict() for b in list_postgres_backups(eff_db_url, backup_dir=eff_backup_dir)]
                self._send_json(200, {"ok": True, "backups": baks})
                return
            if path == "/api/export":
                auth = self._require_auth(require_csrf=False)
                if auth is None:
                    return
                sess, raw_tok = auth
                bound_sid = _ensure_user_m0_session(sess, raw_tok)
                qs = parse_qs(parsed.query)
                ent = (qs.get("entity") or [""])[0].strip()
                fmt = (qs.get("format") or ["csv"])[0].strip().lower()
                res = srv.call_tool(
                    "world_ops",
                    {"session_id": bound_sid, "op": "export_tabular", "entity": ent, "format": fmt},
                )
                if not res.get("ok"):
                    self._send_json(400, res)
                    return
                d = res["data"]
                raw_bytes = base64.b64decode(d["content_base64"])
                fname_enc = quote(str(d["filename"]))
                self._send(
                    200,
                    raw_bytes,
                    str(d["mime_type"]),
                    extra_headers={"Content-Disposition": f"attachment; filename*=UTF-8''{fname_enc}"},
                )
                return
            if path.startswith("/api/attachments/"):
                auth = self._require_auth(require_csrf=False)
                if auth is None:
                    return
                sess, raw_tok = auth
                bound_sid = _ensure_user_m0_session(sess, raw_tok)
                att_id = path[len("/api/attachments/") :].strip("/")
                res = srv.call_tool(
                    "world_ops",
                    {"session_id": bound_sid, "op": "get_attachment", "attachment_id": att_id},
                )
                if not res.get("ok"):
                    code = str(res.get("error") or "")
                    sc = 403 if "FORBIDDEN" in code else 404
                    self._send_json(sc, res)
                    return
                d = res["data"]
                raw_bytes = base64.b64decode(d["content_base64"])
                ctype = str(d["content_type"])
                disp = "inline" if ctype in INLINE_SAFE_MIME_TYPES else "attachment"
                fname_enc = quote(str(d["filename"]))
                self._send(
                    200,
                    raw_bytes,
                    ctype,
                    extra_headers={
                        "Content-Disposition": f"{disp}; filename*=UTF-8''{fname_enc}",
                        "Content-Security-Policy": "default-src 'none'; sandbox",
                    },
                )
                return
            if path == "/api/print":
                auth = self._require_auth(require_csrf=False)
                if auth is None:
                    return
                sess, raw_tok = auth
                bound_sid = _ensure_user_m0_session(sess, raw_tok)
                qs = parse_qs(parsed.query)
                ent = (qs.get("entity") or [""])[0].strip()
                pk = (qs.get("pk") or [""])[0].strip()
                res = srv.call_tool(
                    "world_ops",
                    {"session_id": bound_sid, "op": "render_print_doc", "entity": ent, "pk": pk},
                )
                if not res.get("ok"):
                    self._send_json(404, res)
                    return
                self._send(200, str(res["data"]["html"]).encode("utf-8"), "text/html; charset=utf-8")
                return
            if extra_routes:
                for prefix, fn in extra_routes.items():
                    if path == prefix or path.startswith(prefix.rstrip("/") + "/"):
                        if fn("GET", self, parsed, srv, auth_store, eff_db):
                            return
            self._send_json(404, {"ok": False, "error": "NOT_FOUND", "message": "未找到对应接口"})

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            if path == "/api/auth/login":
                body = self._read_json_body(max_bytes=16384)
                if body is None:
                    return
                try:
                    user, raw_tok, csrf_tok = auth_store.authenticate(
                        str(body.get("username") or ""),
                        str(body.get("password") or ""),
                        client_ip=self._client_ip(),
                    )
                    auth_sess = auth_store.verify_session(raw_tok)
                    assert auth_sess is not None
                    sid = _ensure_user_m0_session(auth_sess, raw_tok)
                except AuthError as exc:
                    self._send_json(exc.status_code, {"ok": False, "error": exc.code, "message": exc.message})
                    return
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "user": user.to_public_dict(),
                        "csrf_token": csrf_tok,
                        "session_id": sid,
                    },
                    extra_headers={"Set-Cookie": self._set_session_cookie_header(raw_tok)},
                )
                return

            if path == "/api/auth/logout":
                auth = self._require_auth(require_csrf=True)
                if auth is None:
                    return
                _, raw_tok = auth
                auth_store.revoke_session(raw_tok)
                self._send_json(
                    200,
                    {"ok": True},
                    extra_headers={"Set-Cookie": self._clear_session_cookie_header()},
                )
                return

            if path == "/api/auth/change-password":
                auth = self._require_auth(require_csrf=True)
                if auth is None:
                    return
                sess, _ = auth
                body = self._read_json_body(max_bytes=16384)
                if body is None:
                    return
                try:
                    auth_store.change_password(
                        sess.user.username,
                        str(body.get("old_password") or ""),
                        str(body.get("new_password") or ""),
                        keep_token_hash=sess.token_hash,
                    )
                except (AuthError, ValueError) as exc:
                    sc = getattr(exc, "status_code", 400)
                    code = getattr(exc, "code", "INVALID_PASSWORD")
                    self._send_json(sc, {"ok": False, "error": code, "message": str(exc)})
                    return
                self._send_json(200, {"ok": True})
                return

            if path == "/api/admin/users":
                auth = self._require_auth(require_csrf=True)
                if auth is None:
                    return
                sess, _ = auth
                if not sess.user.is_admin:
                    self._send_json(403, {"ok": False, "error": "ADMIN_REQUIRED", "message": "仅管理员可管理账号"})
                    return
                body = self._read_json_body(max_bytes=65536)
                if body is None:
                    return
                op = str(body.get("op") or "create").strip().lower()
                try:
                    if op in ("disable", "enable"):
                        revoked_sids = auth_store.set_user_active(str(body.get("username") or ""), active=(op == "enable"))
                        for rsid in revoked_sids:
                            try:
                                srv.session_manager.close_session(rsid)
                            except Exception:
                                pass
                        self._send_json(200, {"ok": True, "username": body.get("username"), "active": op == "enable"})
                        return
                    rec = auth_store.create_user(
                        str(body.get("username") or ""),
                        str(body.get("password") or ""),
                        role=str(body.get("role") or ""),
                        actor_id=body.get("actor_id"),
                        display_name=body.get("display_name"),
                        rls_tags=body.get("rls_tags") if isinstance(body.get("rls_tags"), dict) else None,
                        surface=str(body.get("surface") or "role"),
                        is_admin=bool(body.get("is_admin", False)),
                        upsert=bool(body.get("upsert", False)),
                    )
                    self._send_json(200, {"ok": True, "user": rec.to_public_dict()})
                except (AuthError, ValueError) as exc:
                    sc = getattr(exc, "status_code", 400)
                    code = getattr(exc, "code", "INVALID_USER_REQUEST")
                    self._send_json(sc, {"ok": False, "error": code, "message": str(exc)})
                return

            if path == "/api/admin/backup":
                auth = self._require_auth(require_csrf=True)
                if auth is None:
                    return
                sess, _ = auth
                if not sess.user.is_admin:
                    self._send_json(403, {"ok": False, "error": "ADMIN_REQUIRED", "message": "仅管理员可触发备份"})
                    return
                body = self._read_json_body(max_bytes=16384) or {}
                reason = str(body.get("reason") or "admin_manual")
                try:
                    if eff_sqlite_file is not None:
                        rec = backup_sqlite_db(eff_sqlite_file, backup_dir=eff_backup_dir, reason=reason, keep_last=backup_keep_last)
                    else:
                        rec = backup_postgres_db(eff_db_url, backup_dir=eff_backup_dir, reason=reason, keep_last=backup_keep_last)
                    self._send_json(200, {"ok": True, "backup": rec.to_dict()})
                except Exception as exc:
                    self._send_json(500, {"ok": False, "error": "BACKUP_FAILED", "message": str(exc)})
                return

            if path == "/api/attachments/upload":
                auth = self._require_auth(require_csrf=True)
                if auth is None:
                    return
                sess, raw_tok = auth
                bound_sid = _ensure_user_m0_session(sess, raw_tok)
                body = self._read_json_body(max_bytes=16 * 1024 * 1024)
                if body is None:
                    return
                res = srv.call_tool(
                    "world_ops",
                    {
                        "session_id": bound_sid,
                        "op": "upload_attachment",
                        "filename": str(body.get("filename") or "attachment.bin"),
                        "content_base64": str(body.get("content_base64") or ""),
                        "content_type": str(body.get("content_type") or "") or None,
                    },
                )
                self._send_json(200 if res.get("ok") else 400, res)
                return

            if path == "/api/public/rpc":
                ctype = str(self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                if ctype != "application/json":
                    self._send_json(415, {"error": {"code": -32600, "message": "Content-Type must be application/json"}})
                    return
                origin = str(self.headers.get("Origin") or "").strip()
                if origin and not self._is_same_origin(origin):
                    self._send_json(403, {"error": {"code": -32003, "message": "禁止跨站请求"}})
                    return
                raw_vtok = self._read_cookie_named(_PUBLIC_VISITOR_COOKIE_NAME)
                if not raw_vtok:
                    self._send_json(401, {"error": {"code": -32001, "message": "访客会话未初始化，请先打开 /public"}})
                    return
                try:
                    vctx = _ensure_public_visitor_session(raw_vtok)
                except Exception as exc:
                    self._send_json(404, {"error": {"code": -32004, "message": str(exc)}})
                    return
                supplied_csrf = str(self.headers.get("X-OO-CSRF-Token") or "")
                if not supplied_csrf or not hmac.compare_digest(supplied_csrf, vctx["csrf_token"]):
                    self._send_json(403, {"error": {"code": -32003, "data": {"code": "CSRF_INVALID"}, "message": "CSRF 校验失败，请刷新页面重试"}})
                    return
                req = self._read_json_body()
                if req is None:
                    return
                if req.get("method") != "tools/call" or not isinstance(req.get("params"), dict):
                    self._send_json(403, {"error": {"code": -32003, "message": "对外服务台仅支持公开业务调用"}})
                    return
                tname = str(req["params"].get("name") or "")
                targs = req["params"].get("arguments")
                if not isinstance(targs, dict):
                    targs = {}
                    req["params"]["arguments"] = targs
                if tname not in _PUBLIC_ALLOWED_TOOLS:
                    self._send_json(
                        403,
                        {
                            "error": {
                                "code": -32003,
                                "data": {"code": "PUBLIC_SURFACE_FORBIDDEN"},
                                "message": f"对外服务台禁止调用内部工具：{tname}",
                            }
                        },
                    )
                    return
                if tname == "world_ops":
                    wop = str(targs.get("op") or "").strip().lower()
                    if wop not in _PUBLIC_ALLOWED_WORLD_OPS:
                        self._send_json(
                            403,
                            {
                                "error": {
                                    "code": -32003,
                                    "data": {"code": "PUBLIC_SURFACE_FORBIDDEN"},
                                    "message": f"对外服务台禁止执行操作：{wop}",
                                }
                            },
                        )
                        return
                    # Strictly pin caller identity to this visitor's isolated cookie identity (zero cross-visitor bleed!)
                    targs["caller_world_uri"] = vctx["actor_id"]
                    targs.pop("world_uri", None)
                    targs.pop("instance_id", None)
                targs["session_id"] = vctx["session_id"]
                targs["ui_initiated"] = True
                resp = srv.handle_rpc(req) or {}
                if isinstance(resp.get("result"), dict):
                    sc = resp["result"].get("structuredContent")
                    if isinstance(sc, dict) and _strip_sensitive_paths(sc):
                        if isinstance(resp["result"].get("content"), list) and resp["result"]["content"]:
                            resp["result"]["content"][0]["text"] = json.dumps(sc, ensure_ascii=False, default=str)
                self._send_json(200, resp)
                return

            if path == "/rpc":
                ctype = str(self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                if ctype != "application/json":
                    self._send_json(415, {"error": {"code": -32600, "message": "Content-Type must be application/json"}})
                    return
                auth = self._require_auth(require_csrf=True)
                if auth is None:
                    return
                sess, raw_tok = auth
                bound_sid = _ensure_user_m0_session(sess, raw_tok)
                req = self._read_json_body()
                if req is None:
                    return

                # Enforce strict server-side tool & session ownership isolation (ZERO cross-user hijacking!)
                if req.get("method") == "tools/call" and isinstance(req.get("params"), dict):
                    tname = str(req["params"].get("name") or "")
                    targs = req["params"].get("arguments")
                    if not isinstance(targs, dict):
                        targs = {}
                        req["params"]["arguments"] = targs

                    if not sess.user.is_admin:
                        if tname == "open_session":
                            self._send_json(
                                403,
                                {
                                    "error": {
                                        "code": -32003,
                                        "data": {"code": "PRIVILEGE_ESCALATION_FORBIDDEN"},
                                        "message": "生产模式禁止客户端自行切换岗位或伪造身份会话",
                                    }
                                },
                            )
                            return
                        if sess.user.surface == "mailbox" and tname in ("list_sessions", "list_active_sessions"):
                            self._send_json(
                                403,
                                {
                                    "error": {
                                        "code": -32003,
                                        "data": {"code": "PRIVILEGE_ESCALATION_FORBIDDEN"},
                                        "message": "外勤终端无权列举平台会话列表",
                                    }
                                },
                            )
                            return
                        if tname == "world_ops":
                            wop = str(targs.get("op") or "").strip().lower()
                            allowed_ops = (
                                _MAILBOX_ALLOWED_WORLD_OPS
                                if sess.user.surface == "mailbox"
                                else _NON_ADMIN_ALLOWED_WORLD_OPS
                            )
                            if wop not in allowed_ops:
                                self._send_json(
                                    403,
                                    {
                                        "error": {
                                            "code": -32003,
                                            "data": {"code": "PRIVILEGE_ESCALATION_FORBIDDEN"},
                                            "message": f"当前账号无权执行管理或越权操作：{wop}",
                                        }
                                    },
                                )
                                return

                    req_sid = str(targs.get("session_id") or "").strip()
                    if req_sid and req_sid != bound_sid:
                        if auth_store.owns_m0_session(sess.token_hash, req_sid, username=sess.user.username):
                            # Seamless sticky-less multi-node failover & post-restart stale-tab continuity:
                            # session_id belonged to THIS SAME authenticated user -> rewrite to active worker!
                            targs["session_id"] = bound_sid
                        elif not sess.user.is_admin:
                            self._send_json(
                                403,
                                {
                                    "error": {
                                        "code": -32003,
                                        "data": {"code": "SESSION_OWNERSHIP_FORBIDDEN"},
                                        "message": "禁止越权访问其他员工的会话",
                                    }
                                },
                            )
                            return
                    if tname not in ("open_session", "list_sessions", "list_active_sessions", "open_m0_workbench") and not req_sid:
                        targs["session_id"] = bound_sid
                    if tname == "open_m0_workbench" and not sess.user.is_admin:
                        targs["session_id"] = bound_sid
                    if tname in (
                        "get_role_handbook",
                        "query_objects",
                        "invoke_action",
                        "dry_run_action",
                        "work_items",
                        "call_readonly_service",
                        "world_ops",
                    ):
                        targs.setdefault("ui_initiated", True)

                # NO global lock here! Concurrent requests across users execute in parallel via per-session rec.io_lock!
                resp = srv.handle_rpc(req) or {}

                # Filter session lists & strip server filesystem paths so non-admin users NEVER see peer sessions or host paths
                if (
                    not sess.user.is_admin
                    and req.get("method") == "tools/call"
                    and isinstance(req.get("params"), dict)
                    and isinstance(resp.get("result"), dict)
                ):
                    sc = resp["result"].get("structuredContent")
                    if isinstance(sc, dict) and isinstance(sc.get("data"), dict):
                        changed = _strip_sensitive_paths(sc)
                        call_tname = req["params"].get("name")
                        if call_tname in ("list_sessions", "list_active_sessions", "open_m0_workbench", "world_ops"):
                            if isinstance(sc["data"].get("sessions"), list):
                                sc["data"]["sessions"] = [
                                    s for s in sc["data"]["sessions"] if isinstance(s, dict) and s.get("session_id") == bound_sid
                                ]
                                changed = True
                            if isinstance(sc["data"].get("linked_identities"), list):
                                sc["data"]["linked_identities"] = []
                                changed = True
                            if "roster" in sc["data"]:
                                sc["data"]["roster"] = None
                                changed = True
                        if changed and isinstance(resp["result"].get("content"), list) and resp["result"]["content"]:
                            resp["result"]["content"][0]["text"] = json.dumps(sc, ensure_ascii=False, default=str)

                self._send_json(200, resp)
                return

            if extra_routes:
                for prefix, fn in extra_routes.items():
                    if path == prefix or path.startswith(prefix.rstrip("/") + "/"):
                        if fn("POST", self, parsed, srv, auth_store, eff_db):
                            return
            self._send_json(404, {"ok": False, "error": "NOT_FOUND", "message": "未找到对应接口"})

    class _ProdThreadingHTTPServer(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = True
        request_queue_size = 128

        def server_close(self) -> None:
            sweeper_stop.set()
            super().server_close()

    httpd = _ProdThreadingHTTPServer((host, port), ProdHandler)
    httpd.auth_store = auth_store  # type: ignore[attr-defined]
    httpd.mcp_server = srv  # type: ignore[attr-defined]
    httpd.db_path = eff_db  # type: ignore[attr-defined]
    httpd._outbox_sweeper_stop = sweeper_stop  # type: ignore[attr-defined]
    httpd._outbox_sweeper_thread = sweeper_thread  # type: ignore[attr-defined]
    return httpd, srv, auth_store


def main() -> None:
    parser = argparse.ArgumentParser(description="Launch OpenOntology v4 Production Multi-User Authenticated Web Host")
    parser.add_argument("--runtime", required=True, help="Runtime module path or .py file")
    parser.add_argument("--db", default="", help="Persistent SQLite database path OR full SQLAlchemy URL (postgresql+psycopg://...)")
    parser.add_argument("--db-url", default="", help="Full SQLAlchemy database URL (overrides --db when set)")
    parser.add_argument("--auth-db", default="", help="Optional path or URL for user credential/session DB")
    parser.add_argument("--auth-db-url", default="", help="Optional full SQLAlchemy URL for shared auth/session/rate-limit DB")
    parser.add_argument("--attachments-dir", default="", help="Shared attachment blob directory (e.g. NFS/PVC mount for multi-node)")
    parser.add_argument("--backup-dir", default="", help="Directory for SQLite/PostgreSQL online backup snapshots")
    parser.add_argument("--node-id", default="", help="Unique replica node identifier for multi-node horizontal scaling")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (use 127.0.0.1 behind Nginx/Caddy)")
    parser.add_argument("--port", type=int, default=8080, help="Bind port (default: 8080)")
    parser.add_argument("--title", default="OpenOntology 业务工作台", help="Display title")
    parser.add_argument("--trust-proxy", action="store_true", help="Trust X-Forwarded-Proto/Host/For from reverse proxy")
    parser.add_argument("--no-auto-migrate", action="store_true", help="Disable safe additive auto-migration")
    parser.add_argument("--no-auto-backup", action="store_true", help="Disable pre-start online backup")
    parser.add_argument(
        "--seed-user",
        action="append",
        default=[],
        help="Seed user as username:password:role[:actor_id[:surface[:admin]]]",
    )
    args = parser.parse_args()
    raw_db = args.db_url or args.db
    if not raw_db:
        raise SystemExit("Must provide --db (path or URL) or --db-url")

    httpd, srv, auth_store = create_production_web_server(
        args.runtime,
        db_path=None if "://" in raw_db else raw_db,
        db_url=raw_db if "://" in raw_db else None,
        auth_db_path=(args.auth_db or None) if "://" not in (args.auth_db or "") else None,
        auth_db_url=args.auth_db_url or (args.auth_db if "://" in (args.auth_db or "") else None),
        attachments_dir=args.attachments_dir or None,
        backup_dir=args.backup_dir or None,
        node_id=args.node_id or None,
        host=args.host,
        port=args.port,
        site_title=args.title,
        trust_proxy=args.trust_proxy,
        auto_migrate=not args.no_auto_migrate,
        auto_backup=not args.no_auto_backup,
    )
    for spec in args.seed_user:
        parts = spec.split(":")
        if len(parts) < 3:
            raise SystemExit(f"Invalid --seed-user format (need user:pass:role): {spec}")
        uname, pwd, role = parts[0], parts[1], parts[2]
        aid = parts[3] if len(parts) > 3 and parts[3] else None
        surf = parts[4] if len(parts) > 4 and parts[4] else "role"
        is_adm = len(parts) > 5 and parts[5].lower() in ("1", "true", "admin", "yes")
        auth_store.create_user(uname, pwd, role=role, actor_id=aid, surface=surf, is_admin=is_adm, upsert=True)

    url = f"http://{args.host}:{httpd.server_address[1]}/"
    print(f"OpenOntology Production Web Host running at {url} (users={auth_store.count_users()})", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        srv.session_manager.close_all()


if __name__ == "__main__":
    main()
