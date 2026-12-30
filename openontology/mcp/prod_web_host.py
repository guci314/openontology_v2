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
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import parse_qs, quote, urlparse

from ..runtime.attachments import INLINE_SAFE_MIME_TYPES
from ..runtime.migrations import backup_sqlite_db, list_sqlite_backups
from .m0_tools import M0_APP_URI, create_m0_mcp_server

_SESSION_COOKIE_NAME = "oo_session"
_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32

_ADMIN_ONLY_WORLD_OPS = frozenset(
    {
        "society_overview",
        "create_world",
        "delete_world",
        "list_registry",
        "bind_slot",
        "unbind_slot",
        "manage_actor",
        "reload_session",
        "reset_sandbox",
        "set_handler_mode",
        "society_counter_set_mode",
    }
)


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


class UserAuthStore:
    """SQLite WAL-backed user credential, session token, and login rate-limit store."""

    def __init__(
        self,
        db_path: Path | str,
        *,
        session_ttl_seconds: int = 12 * 3600,
        max_login_failures: int = 5,
        lockout_window_seconds: int = 300,
    ) -> None:
        self.db_path = Path(db_path).expanduser().resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.session_ttl_seconds = max(60, int(session_ttl_seconds))
        self.max_login_failures = max(2, int(max_login_failures))
        self.lockout_window_seconds = max(10, int(lockout_window_seconds))
        self._lock = threading.RLock()
        self._failed_attempts: dict[tuple[str, str], list[float]] = {}
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS oo_web_users (
                    username TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    rls_tags_json TEXT NOT NULL DEFAULT '{}',
                    surface TEXT NOT NULL DEFAULT 'role',
                    active INTEGER NOT NULL DEFAULT 1,
                    is_admin INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS oo_web_sessions (
                    token_hash TEXT PRIMARY KEY,
                    username TEXT NOT NULL,
                    csrf_token TEXT NOT NULL,
                    m0_session_id TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    revoked INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS ix_oo_web_sessions_user ON oo_web_sessions (username);
                """
            )
            try:
                os.chmod(self.db_path, 0o600)
            except OSError:
                pass

    @staticmethod
    def _row_to_user(row: sqlite3.Row) -> WebUserRecord:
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
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._connect() as conn:
            if upsert:
                conn.execute(
                    """
                    INSERT INTO oo_web_users
                        (username, display_name, password_hash, actor_id, role, rls_tags_json, surface, active, is_admin, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
                    ON CONFLICT(username) DO UPDATE SET
                        display_name=excluded.display_name,
                        password_hash=excluded.password_hash,
                        actor_id=excluded.actor_id,
                        role=excluded.role,
                        rls_tags_json=excluded.rls_tags_json,
                        surface=excluded.surface,
                        active=1,
                        is_admin=excluded.is_admin,
                        updated_at=excluded.updated_at
                    """,
                    (
                        uname,
                        eff_disp,
                        pwd_hash,
                        eff_actor_id,
                        eff_role,
                        json.dumps(rls_clean, ensure_ascii=False, sort_keys=True),
                        eff_surface,
                        1 if is_admin else 0,
                        now,
                        now,
                    ),
                )
            else:
                try:
                    conn.execute(
                        """
                        INSERT INTO oo_web_users
                            (username, display_name, password_hash, actor_id, role, rls_tags_json, surface, active, is_admin, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
                        """,
                        (
                            uname,
                            eff_disp,
                            pwd_hash,
                            eff_actor_id,
                            eff_role,
                            json.dumps(rls_clean, ensure_ascii=False, sort_keys=True),
                            eff_surface,
                            1 if is_admin else 0,
                            now,
                            now,
                        ),
                    )
                except sqlite3.IntegrityError as exc:
                    raise ValueError(f"用户 {uname!r} 已存在") from exc
            row = conn.execute("SELECT * FROM oo_web_users WHERE username = ?", (uname,)).fetchone()
            assert row is not None
            return self._row_to_user(row)

    def get_user(self, username: str) -> WebUserRecord | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM oo_web_users WHERE username = ?", (str(username).strip(),)).fetchone()
            return self._row_to_user(row) if row is not None else None

    def list_users(self) -> list[WebUserRecord]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM oo_web_users ORDER BY username ASC").fetchall()
            return [self._row_to_user(r) for r in rows]

    def count_users(self) -> int:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) FROM oo_web_users WHERE active = 1").fetchone()
            return int(row[0] or 0) if row else 0

    def set_user_active(self, username: str, active: bool) -> list[str]:
        """Enable or disable a user; disabling revokes all active sessions and returns their M0 session IDs."""
        uname = str(username).strip()
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "UPDATE oo_web_users SET active = ?, updated_at = ? WHERE username = ?",
                (1 if active else 0, now, uname),
            )
            if cur.rowcount == 0:
                raise AuthError("USER_NOT_FOUND", f"用户 {uname!r} 不存在", status_code=404)
            revoked_m0: list[str] = []
            if not active:
                rows = conn.execute(
                    "SELECT m0_session_id FROM oo_web_sessions WHERE username = ? AND revoked = 0",
                    (uname,),
                ).fetchall()
                revoked_m0 = [str(r["m0_session_id"]) for r in rows if r["m0_session_id"]]
                conn.execute("UPDATE oo_web_sessions SET revoked = 1 WHERE username = ?", (uname,))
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
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM oo_web_users WHERE username = ?", (uname,)).fetchone()
            if row is None or not verify_password(old_password, str(row["password_hash"])):
                raise AuthError("INVALID_CREDENTIALS", "原密码不正确", status_code=401)
            new_hash = hash_password(new_password)
            now = datetime.now(timezone.utc).isoformat()
            conn.execute(
                "UPDATE oo_web_users SET password_hash = ?, updated_at = ? WHERE username = ?",
                (new_hash, now, uname),
            )
            if keep_token_hash:
                conn.execute(
                    "UPDATE oo_web_sessions SET revoked = 1 WHERE username = ? AND token_hash != ?",
                    (uname, keep_token_hash),
                )
            else:
                conn.execute("UPDATE oo_web_sessions SET revoked = 1 WHERE username = ?", (uname,))

    def _check_rate_limit(self, key: tuple[str, str], now_mono: float) -> None:
        hist = [ts for ts in self._failed_attempts.get(key, ()) if now_mono - ts <= self.lockout_window_seconds]
        self._failed_attempts[key] = hist
        if len(hist) >= self.max_login_failures:
            wait_s = max(1, int(self.lockout_window_seconds - (now_mono - hist[0])))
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
        rl_key = (uname.lower(), str(client_ip or "127.0.0.1"))
        now_mono = time.monotonic()
        with self._lock:
            self._check_rate_limit(rl_key, now_mono)
            with self._connect() as conn:
                row = conn.execute("SELECT * FROM oo_web_users WHERE username = ?", (uname,)).fetchone()
                if row is None or not verify_password(password, str(row["password_hash"])):
                    self._failed_attempts.setdefault(rl_key, []).append(now_mono)
                    raise AuthError("INVALID_CREDENTIALS", "用户名或密码错误", status_code=401)
                if not bool(row["active"]):
                    raise AuthError("USER_DISABLED", "该账号已停用，请联系管理员", status_code=403)
                self._failed_attempts.pop(rl_key, None)
                user = self._row_to_user(row)
                raw_token = secrets.token_urlsafe(32)
                csrf_token = secrets.token_urlsafe(24)
                now_dt = datetime.now(timezone.utc)
                exp_dt = now_dt + timedelta(seconds=self.session_ttl_seconds)
                conn.execute(
                    """
                    INSERT INTO oo_web_sessions
                        (token_hash, username, csrf_token, m0_session_id, created_at, expires_at, last_seen_at, revoked)
                    VALUES (?, ?, ?, '', ?, ?, ?, 0)
                    """,
                    (
                        _token_digest(raw_token),
                        user.username,
                        csrf_token,
                        now_dt.isoformat(),
                        exp_dt.isoformat(),
                        now_dt.isoformat(),
                    ),
                )
                return user, raw_token, csrf_token

    def bind_m0_session(self, raw_token: str, m0_session_id: str) -> None:
        th = _token_digest(raw_token)
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE oo_web_sessions SET m0_session_id = ? WHERE token_hash = ?",
                (str(m0_session_id), th),
            )

    def verify_session(self, raw_token: str | None) -> AuthenticatedSession | None:
        if not raw_token:
            return None
        th = _token_digest(raw_token)
        now_dt = datetime.now(timezone.utc)
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT s.*, u.display_name, u.actor_id, u.role, u.rls_tags_json, u.surface, u.active, u.is_admin,
                       u.created_at AS u_created_at, u.updated_at AS u_updated_at
                FROM oo_web_sessions s
                JOIN oo_web_users u ON u.username = s.username
                WHERE s.token_hash = ?
                """,
                (th,),
            ).fetchone()
            if row is None or bool(row["revoked"]) or not bool(row["active"]):
                return None
            try:
                exp_dt = datetime.fromisoformat(str(row["expires_at"]))
                if exp_dt.tzinfo is None:
                    exp_dt = exp_dt.replace(tzinfo=timezone.utc)
            except Exception:
                return None
            if now_dt >= exp_dt:
                conn.execute("UPDATE oo_web_sessions SET revoked = 1 WHERE token_hash = ?", (th,))
                return None
            conn.execute(
                "UPDATE oo_web_sessions SET last_seen_at = ? WHERE token_hash = ?",
                (now_dt.isoformat(), th),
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
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT m0_session_id FROM oo_web_sessions WHERE token_hash = ?", (th,)).fetchone()
            conn.execute("UPDATE oo_web_sessions SET revoked = 1 WHERE token_hash = ?", (th,))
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
    db_path: Path | str,
    auth_db_path: Path | str | None = None,
    work_dir: Path | str | None = None,
    host: str = "127.0.0.1",
    port: int = 8080,
    site_title: str = "OpenOntology 业务工作台",
    trust_proxy: bool = False,
    secure_cookies: bool = False,
    auto_migrate: bool = True,
    auto_backup: bool = True,
    backup_keep_last: int = 14,
    max_live_workers: int = 32,
    extra_routes: Mapping[str, Callable[..., bool]] | None = None,
) -> tuple[ThreadingHTTPServer, Any, UserAuthStore]:
    """Create a production multi-user authenticated concurrent HTTP server for an ontology runtime."""
    eff_db = Path(db_path).expanduser().resolve()
    eff_db.parent.mkdir(parents=True, exist_ok=True)
    eff_work = Path(work_dir).expanduser().resolve() if work_dir else (eff_db.parent / ".prod_web")
    eff_work.mkdir(parents=True, exist_ok=True)
    eff_auth_db = Path(auth_db_path).expanduser().resolve() if auth_db_path else (eff_work / "users_auth.sqlite3")

    if auto_backup and eff_db.is_file() and eff_db.stat().st_size > 0:
        backup_sqlite_db(eff_db, reason="prod_startup", keep_last=backup_keep_last)

    auth_store = UserAuthStore(eff_auth_db)
    srv = create_m0_mcp_server(
        allow_admin=True,
        session_store_path=eff_work / "sessions.json",
        society_dir=eff_work / "society",
        max_live_workers=max(8, int(max_live_workers)),
        worker_env={
            "OO_AUTO_MIGRATE": "1" if auto_migrate else "0",
            "OO_AUTO_BACKUP": "1" if auto_backup else "0",
        },
    )
    app_html_cache: dict[str, bytes] = {}
    app_cache_lock = threading.Lock()
    safe_title = html.escape(site_title, quote=True)
    login_html_bytes = LOGIN_PAGE_HTML.replace("__SITE_TITLE__", safe_title).encode("utf-8")

    def _ensure_user_m0_session(auth_sess: AuthenticatedSession, raw_token: str) -> str:
        if auth_sess.m0_session_id:
            # Verify worker still known to session manager
            existing = {s["session_id"] for s in srv.session_manager.list_sessions()}
            if auth_sess.m0_session_id in existing:
                return auth_sess.m0_session_id
        user = auth_sess.user
        open_args: dict[str, Any] = {
            "runtime_module": runtime_module,
            "db_path": str(eff_db),
            "role": user.role,
            "actor_id": user.actor_id,
            "surface": user.surface,
            "mode": "live",
            "emit_cards": True,
            "unmasked": bool(user.is_admin),
            "ui_initiated": True,
        }
        if user.rls_tags:
            open_args["rls_tags"] = dict(user.rls_tags)
        res = srv.call_tool("open_session", open_args)
        if not res.get("ok"):
            raise AuthError("SESSION_INIT_FAILED", str(res.get("message") or "无法初始化岗位会话"), status_code=500)
        sid = str(res["data"]["session_id"])
        auth_store.bind_m0_session(raw_token, sid)
        return sid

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

        def _read_cookie_token(self) -> str | None:
            raw_cookie = self.headers.get("Cookie")
            if not raw_cookie:
                return None
            c = SimpleCookie()
            try:
                c.load(raw_cookie)
            except Exception:
                return None
            morsel = c.get(_SESSION_COOKIE_NAME)
            return str(morsel.value) if morsel and morsel.value else None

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
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "db_ready": eff_db.parent.is_dir(),
                        "auto_migrate": auto_migrate,
                        "auto_backup": auto_backup,
                        "active_users": auth_store.count_users(),
                    },
                )
                return
            if path == "/login":
                self._send(200, login_html_bytes, "text/html; charset=utf-8")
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
                baks = [b.to_dict() for b in list_sqlite_backups(eff_db)]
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
                    rec = backup_sqlite_db(eff_db, reason=reason, keep_last=backup_keep_last)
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
                        if tname == "world_ops":
                            wop = str(targs.get("op") or "").strip().lower()
                            if wop in _ADMIN_ONLY_WORLD_OPS:
                                self._send_json(
                                    403,
                                    {
                                        "error": {
                                            "code": -32003,
                                            "data": {"code": "PRIVILEGE_ESCALATION_FORBIDDEN"},
                                            "message": f"当前账号无权执行管理操作：{wop}",
                                        }
                                    },
                                )
                                return

                    req_sid = str(targs.get("session_id") or "").strip()
                    if req_sid and req_sid != bound_sid and not sess.user.is_admin:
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
                    if tname not in ("open_session", "list_sessions", "open_m0_workbench") and not req_sid:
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

                # Filter session lists so non-admin users NEVER see peer employees' session_ids or rosters
                if (
                    not sess.user.is_admin
                    and req.get("method") == "tools/call"
                    and isinstance(req.get("params"), dict)
                    and req["params"].get("name") in ("list_sessions", "open_m0_workbench", "world_ops")
                    and isinstance(resp.get("result"), dict)
                ):
                    sc = resp["result"].get("structuredContent")
                    if isinstance(sc, dict) and isinstance(sc.get("data"), dict):
                        changed = False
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

    httpd = _ProdThreadingHTTPServer((host, port), ProdHandler)
    httpd.auth_store = auth_store  # type: ignore[attr-defined]
    httpd.mcp_server = srv  # type: ignore[attr-defined]
    httpd.db_path = eff_db  # type: ignore[attr-defined]
    return httpd, srv, auth_store


def main() -> None:
    parser = argparse.ArgumentParser(description="Launch OpenOntology v4 Production Multi-User Authenticated Web Host")
    parser.add_argument("--runtime", required=True, help="Runtime module path or .py file")
    parser.add_argument("--db", required=True, help="Persistent SQLite database path")
    parser.add_argument("--auth-db", default="", help="Optional path for user credential SQLite DB")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (use 127.0.0.1 behind Nginx/Caddy)")
    parser.add_argument("--port", type=int, default=8080, help="Bind port (default: 8080)")
    parser.add_argument("--title", default="OpenOntology 业务工作台", help="Display title")
    parser.add_argument("--trust-proxy", action="store_true", help="Trust X-Forwarded-Proto/Host/For from reverse proxy")
    parser.add_argument("--no-auto-migrate", action="store_true", help="Disable safe additive auto-migration")
    parser.add_argument("--no-auto-backup", action="store_true", help="Disable pre-start SQLite online backup")
    parser.add_argument(
        "--seed-user",
        action="append",
        default=[],
        help="Seed user as username:password:role[:actor_id[:surface[:admin]]]",
    )
    args = parser.parse_args()

    httpd, srv, auth_store = create_production_web_server(
        args.runtime,
        db_path=args.db,
        auth_db_path=args.auth_db or None,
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
