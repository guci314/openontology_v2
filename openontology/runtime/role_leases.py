"""Autonomous External WorldInstance Role Docking: RoleLease + A2A + MCP/REST OSDK (RFC-0013 Phase 3).

Hardened M2 implementation:
* **Downlink (Host -> External Agent)**: Standard A2A JSON-RPC 2.0 ``tasks/send`` carrying ONLY
  pure WorkItem/barrier metadata (zero plaintext ``access_token``, real-time CRL check, strict
  RLS scoping, SSRF-hardened endpoint validation, sandbox fuse inheritance).
* **Uplink (External Agent -> Host OSDK)**: Standard Streamable HTTP MCP (``POST /mcp``, primary)
  and Thin REST JSON API (``GET /osdk/handbook``, ``POST /osdk/<tool>``, fallback), sharing one
  ``Authorization: Bearer <osdk_access_token>`` verified in real time against ``ontology_role_leases``,
  ``ontology_bindings``, and authoritative federation CRL, enforcing strict readonly service checks,
  single-WorkItem lease scoping, per-lease multimodal budgets, dual-hash (``params_hash`` + ``diff_hash``),
  and unforgeable ledger attribution.
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import re
import secrets
import socket
import threading
import urllib.request
import uuid
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Callable, Mapping
from urllib.parse import urlparse

from sqlalchemy import Column, DateTime, MetaData, String, Table, Text, select, update

from ..dsl import Actor, WorkItem, compute_diff_hash
from ..errors import GovernanceViolationError, NotFoundError, OpenOntologyError, PermissionDeniedError
from .bindings import enforce_runtime_caller_access
from .security import json_safe as _json_safe, sanitize_error_message

if TYPE_CHECKING:
    from .engine import OntologyRuntime

# ContextVar propagating active RoleLease provenance into engine._append_ledger (Invariant R6)
ACTIVE_ROLE_LEASE_VAR: ContextVar[tuple[str, str] | None] = ContextVar("oo_active_role_lease", default=None)

MAX_ROLE_LEASE_TTL_SECONDS = 86400  # 24h hard ceiling for short-lived capability tokens

_ALLOWED_LEASE_TOOLS: frozenset[str] = frozenset(
    {
        "get_role_handbook",
        "query_objects",
        "call_readonly_service",
        "dry_run_action",
        "invoke_action",
        "work_items",
        "upload_attachment",
        "inspect_attachment",
        "list_memory_docs",
        "read_memory_doc",
        "search_episode_cases",
        "read_episode_case",
    }
)

_RESERVED_EXTERNAL_PARAM_KEYS: frozenset[str] = frozenset(
    {
        "_via_webhook_gateway",
        "_webhook_receipt",
        "_binding_id",
        "_lease_id",
        "_actor",
        "dry_run",
        "expected_diff_hash",
        "expected_params_hash",
        "op_name",
    }
)

_CREDENTIAL_QUERY_RE = re.compile(
    r"(?:^|[&#?])[a-z0-9_.-]*(?:token|apikey|api_key|secret|auth|password|passwd|jwt|bearer|credential|key)[a-z0-9_.-]*=",
    re.IGNORECASE,
)

_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
_NAT64_WELL_KNOWN_NET = ipaddress.ip_network("64:ff9b::/96")
_NAT64_LOCAL_NET = ipaddress.ip_network("64:ff9b:1::/48")
_IPV4_COMPAT_NET = ipaddress.ip_network("::/96")
_IPV4_MAPPED_NET = ipaddress.ip_network("::ffff:0:0/96")
_SIIT_TRANSLATED_NET = ipaddress.ip_network("::ffff:0:0:0/96")
_TEREDO_NET = ipaddress.ip_network("2001::/32")
_SIXTOFOUR_NET = ipaddress.ip_network("2002::/16")


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _compute_params_hash(action_name: str, params: Mapping[str, Any]) -> str:
    canonical = json.dumps(
        {"action": str(action_name), "params": _json_safe(dict(params))},
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_role_leases_table(meta: MetaData) -> Table:
    """Define the single built-in PSM system table ``ontology_role_leases``."""
    return Table(
        "ontology_role_leases",
        meta,
        Column("lease_id", String(64), primary_key=True),
        Column("binding_id", String(64), nullable=False, index=True),
        Column("actor_id", String(128), nullable=False, index=True),
        Column("role_name", String(128), nullable=False, index=True),
        Column("rls_tags_json", Text, nullable=False, default="{}"),
        Column("token_hash", String(64), nullable=False, unique=True, index=True),
        Column("a2a_endpoint", Text, nullable=False, default=""),
        Column("scope_work_item_id", String(128), nullable=False, default=""),
        Column("issued_at", DateTime(timezone=True), nullable=False),
        Column("expires_at", DateTime(timezone=True), nullable=False),
        Column("revoked_at", DateTime(timezone=True), nullable=True),
    )


def _try_parse_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Parse standard IPv4/IPv6 and legacy shorthand IPv4 literals (127.1, decimal, hex, octal)."""
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    # Catch decimal / hex / octal / shorthand IPv4 literals via inet_aton
    if re.match(r"^[0-9a-fA-FxX.]+$", host):
        try:
            packed = socket.inet_aton(host)
            return ipaddress.IPv4Address(packed)
        except OSError:
            pass
    return None


def validate_a2a_endpoint_url(
    url: str,
    *,
    allowed_hosts: tuple[str, ...] = (),
    allow_loopback: bool = False,
) -> str:
    """Hardened SSRF & credential-leak guard for outbound A2A endpoints (Invariant R5)."""
    raw = str(url or "")
    if any(ch in raw for ch in ("\r", "\n", "\x00", "\t")):
        raise GovernanceViolationError("A2A URL 包含非法控制字符", code="UNSAFE_A2A_ENDPOINT")
    clean = raw.strip()
    if not clean:
        return ""
    parsed = urlparse(clean)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise GovernanceViolationError(
            f"不安全的 A2A 目标地址（仅允许 http/https 合法主机）：{clean!r}",
            code="UNSAFE_A2A_ENDPOINT",
        )
    if parsed.username is not None or parsed.password is not None:
        raise GovernanceViolationError("安全策略禁止在 A2A URL 中嵌入 userinfo 凭证", code="UNSAFE_A2A_ENDPOINT")
    try:
        port = parsed.port
    except ValueError as exc:
        raise GovernanceViolationError(f"A2A URL 端口非法：{exc}", code="UNSAFE_A2A_ENDPOINT") from exc
    if port is not None and not (1 <= port <= 65535):
        raise GovernanceViolationError(f"A2A URL 端口越界：{port}", code="UNSAFE_A2A_ENDPOINT")
    if (parsed.query and _CREDENTIAL_QUERY_RE.search(parsed.query)) or (
        parsed.fragment and _CREDENTIAL_QUERY_RE.search(parsed.fragment)
    ):
        raise GovernanceViolationError(
            "安全策略禁止在 A2A URL Query/Fragment 中携带令牌或密钥",
            code="UNSAFE_A2A_ENDPOINT",
        )

    host = parsed.hostname.lower().rstrip(".")
    if not host:
        raise GovernanceViolationError("A2A 主机名为空", code="UNSAFE_A2A_ENDPOINT")

    # Cloud metadata & internal domain names are ALWAYS blocked regardless of allow_loopback
    if host in ("metadata.google.internal", "metadata") or host.endswith((".internal", ".local")):
        raise GovernanceViolationError(
            f"安全策略拦截内部或云元数据保留域名作为 A2A 目标：{host!r}",
            code="UNSAFE_A2A_ENDPOINT",
        )

    if allowed_hosts:
        if host not in {h.lower().rstrip(".") for h in allowed_hosts}:
            raise GovernanceViolationError(f"A2A 主机 {host!r} 不在显式白名单内", code="UNSAFE_A2A_ENDPOINT")
        return clean

    if host == "localhost" or host.endswith(".localhost"):
        if not allow_loopback:
            raise GovernanceViolationError(f"未显式允许回环主机名作为 A2A 目标：{host!r}", code="UNSAFE_A2A_ENDPOINT")
        return clean

    ip = _try_parse_ip(host)
    if ip is not None:
        if isinstance(ip, ipaddress.IPv6Address):
            if ip == ipaddress.IPv6Address("::1"):
                if not allow_loopback:
                    raise GovernanceViolationError(f"未显式允许回环地址作为 A2A 目标：{host!r}", code="UNSAFE_A2A_ENDPOINT")
                return clean
            # Block ALL IPv6 transition/embedded-IPv4 encodings (::ffff:0:0/96, ::ffff:0:0:0/96,
            # ::/96, NAT64 64:ff9b::/96 & 64:ff9b:1::/48, Teredo 2001::/32, 6to4 2002::/16) and non-global IPv6!
            if (
                ip in _IPV4_MAPPED_NET
                or ip in _SIIT_TRANSLATED_NET
                or ip in _IPV4_COMPAT_NET
                or ip in _NAT64_WELL_KNOWN_NET
                or ip in _NAT64_LOCAL_NET
                or ip in _TEREDO_NET
                or ip in _SIXTOFOUR_NET
                or not ip.is_global
            ):
                raise GovernanceViolationError(
                    f"安全策略拦截内网/保留/隧道/元数据 IPv6 地址作为 A2A 目标：{host!r}",
                    code="UNSAFE_A2A_ENDPOINT",
                )
            return clean
        if ip.is_loopback:
            if not allow_loopback:
                raise GovernanceViolationError(f"未显式允许回环地址作为 A2A 目标：{host!r}", code="UNSAFE_A2A_ENDPOINT")
            return clean
        if ip in _CGNAT_NET or not ip.is_global:
            raise GovernanceViolationError(
                f"安全策略拦截内网/保留/元数据地址作为 A2A 目标：{host!r}",
                code="UNSAFE_A2A_ENDPOINT",
            )
    return clean


@dataclass(frozen=True)
class IssuedRoleLease:
    """Returned ONCE on lease issuance; caller installs ``access_token`` strictly in Agent Harness transport."""

    lease_id: str
    binding_id: str
    actor_id: str
    role_name: str
    rls_tags: dict[str, str]
    access_token: str
    a2a_endpoint: str
    scope_work_item_id: str
    issued_at: str
    expires_at: str


@dataclass(frozen=True)
class AuthenticatedRoleLease:
    """Verified runtime lease context derived on every MCP / REST OSDK request."""

    lease_id: str
    binding_id: str
    actor: Actor
    scope_work_item_id: str = ""
    a2a_endpoint: str = ""


class RoleLeaseRegistry:
    """Manages short-lived, binding-bound, CRL-verified ``RoleLease`` capability tokens."""

    def __init__(self, runtime: "OntologyRuntime", leases_tbl: Table) -> None:
        self._runtime = runtime
        self._tbl = leases_tbl
        self._budget_lock = threading.Lock()
        self._lease_image_counts: dict[str, int] = {}

    def _is_crl_revoked(self, *, binding_id: str, bound_world_uri: str, slot_name: str) -> bool:
        relay = getattr(self._runtime, "_federation_relay", None)
        if relay is None or not hasattr(relay, "is_revoked_in_crl"):
            return False
        try:
            return bool(
                relay.is_revoked_in_crl(
                    host_world_uri=self._runtime.world_uri,
                    bound_world_uri=bound_world_uri,
                    slot_name=slot_name,
                    binding_id=binding_id,
                )
            )
        except Exception as exc:
            import logging as _logging

            _logging.getLogger(__name__).warning("CRL revocation check failed for binding %s: %s", binding_id, exc)
            return False

    def remaining_image_budget(self, lease_id: str) -> int:
        cap = int(self._runtime.multimodal_policy.max_images_per_run)
        with self._budget_lock:
            used = self._lease_image_counts.get(str(lease_id), 0)
        return max(0, cap - used)

    def consume_image_budget(self, lease_id: str, count: int) -> None:
        if count <= 0:
            return
        with self._budget_lock:
            lid = str(lease_id)
            self._lease_image_counts[lid] = self._lease_image_counts.get(lid, 0) + int(count)

    def issue(
        self,
        binding_id: str,
        *,
        ttl_seconds: int = 900,
        a2a_endpoint: str = "",
        scope_work_item_id: str = "",
        allowed_a2a_hosts: tuple[str, ...] = (),
        allow_loopback_a2a: bool = False,
        by_actor: Actor | None = None,
    ) -> IssuedRoleLease:
        if by_actor is not None and by_actor.role not in ("admin", "system"):
            raise PermissionDeniedError(
                f"Role {by_actor.role!r} cannot issue RoleLeases; admin/system privilege required",
                code="IAM_ADMIN_REQUIRED",
            )
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int) or ttl_seconds <= 0 or ttl_seconds > MAX_ROLE_LEASE_TTL_SECONDS:
            raise GovernanceViolationError(
                f"RoleLease ttl_seconds 必须在 1..{MAX_ROLE_LEASE_TTL_SECONDS} 秒之间，收到 {ttl_seconds!r}",
                code="INVALID_LEASE_TTL",
            )
        binding = self._runtime.world_bindings.get(str(binding_id))
        if binding is None:
            raise NotFoundError(f"WorldBinding {binding_id!r} not found", code="BINDING_NOT_FOUND")
        if binding.slot_kind != "role":
            raise GovernanceViolationError(
                f"RoleLease may only be issued for slot_kind='role' bindings, got {binding.slot_kind!r}",
                code="INVALID_LEASE_BINDING_KIND",
            )
        if binding.status != "active":
            raise GovernanceViolationError(
                f"WorldBinding {binding_id!r} is {binding.status!r}, must be 'active' to issue a lease",
                code="BINDING_NOT_ACTIVE",
            )
        if self._is_crl_revoked(
            binding_id=binding.binding_id,
            bound_world_uri=binding.bound_world_uri,
            slot_name=binding.slot_name,
        ):
            raise PermissionDeniedError(
                f"绑定关系 {binding_id!r} 已在权威 CRL 中吊销，禁止签发新租约",
                code="BINDING_REVOKED",
            )
        eff_a2a = validate_a2a_endpoint_url(
            a2a_endpoint,
            allowed_hosts=allowed_a2a_hosts,
            allow_loopback=allow_loopback_a2a,
        )
        now = self._runtime.clock.now
        expires = now + timedelta(seconds=ttl_seconds)

        mirrored_list = self._runtime.actors.find_by_external_identity(
            binding.bound_world_uri,
            target_name=binding.slot_name,
        )
        # Preserve canonical world:// URI when no ActorDirectory mirror exists so CRL extraction works cleanly
        actor_id = mirrored_list[0].actor_id if mirrored_list else binding.bound_world_uri

        raw_token = f"oo_rl_{secrets.token_urlsafe(32)}"
        tok_hash = _hash_token(raw_token)
        lease_id = f"LEASE-{uuid.uuid4().hex[:10].upper()}"
        clean_rls = {str(k): str(v) for k, v in dict(binding.rls_tags).items() if str(k).strip()}
        audit_actor = by_actor or Actor(actor_id="system:role_leases", role="system")

        def _insert(conn: Any) -> None:
            conn.execute(
                self._tbl.insert().values(
                    lease_id=lease_id,
                    binding_id=binding.binding_id,
                    actor_id=actor_id,
                    role_name=binding.slot_name,
                    rls_tags_json=json.dumps(clean_rls, ensure_ascii=False, sort_keys=True),
                    token_hash=tok_hash,
                    a2a_endpoint=eff_a2a,
                    scope_work_item_id=str(scope_work_item_id or "").strip(),
                    issued_at=now,
                    expires_at=expires,
                    revoked_at=None,
                )
            )
            self._runtime._append_ledger(
                run_id=f"rl_iss_{uuid.uuid4().hex[:10]}",
                actor=audit_actor,
                action_name="world:issue_role_lease",
                params={
                    "lease_id": lease_id,
                    "binding_id": binding.binding_id,
                    "role_name": binding.slot_name,
                    "ttl_seconds": ttl_seconds,
                    "scope_work_item_id": str(scope_work_item_id or "").strip(),
                },
                diffs=(),
                status="COMMITTED",
                conn=conn,
            )

        self._runtime._run_write_tx(_insert)
        return IssuedRoleLease(
            lease_id=lease_id,
            binding_id=binding.binding_id,
            actor_id=actor_id,
            role_name=binding.slot_name,
            rls_tags=clean_rls,
            access_token=raw_token,
            a2a_endpoint=eff_a2a,
            scope_work_item_id=str(scope_work_item_id or "").strip(),
            issued_at=now.isoformat(),
            expires_at=expires.isoformat(),
        )

    def revoke(self, lease_id: str, *, by_actor: Actor | None = None) -> bool:
        if by_actor is not None and by_actor.role not in ("admin", "system"):
            raise PermissionDeniedError(
                f"Role {by_actor.role!r} cannot revoke RoleLeases; admin/system privilege required",
                code="IAM_ADMIN_REQUIRED",
            )
        now = self._runtime.clock.now
        audit_actor = by_actor or Actor(actor_id="system:role_leases", role="system")

        def _rev(conn: Any) -> int:
            res = conn.execute(
                update(self._tbl)
                .where(self._tbl.c.lease_id == str(lease_id), self._tbl.c.revoked_at.is_(None))
                .values(revoked_at=now)
            )
            cnt = int(res.rowcount or 0)
            if cnt > 0:
                self._runtime._append_ledger(
                    run_id=f"rl_rev_{uuid.uuid4().hex[:10]}",
                    actor=audit_actor,
                    action_name="world:revoke_role_lease",
                    params={"lease_id": str(lease_id)},
                    diffs=(),
                    status="COMMITTED",
                    conn=conn,
                )
            return cnt

        return self._runtime._run_write_tx(_rev) > 0

    def revoke_for_binding(self, binding_id: str, *, by_actor: Actor | None = None) -> int:
        if by_actor is not None and by_actor.role not in ("admin", "system"):
            raise PermissionDeniedError(
                f"Role {by_actor.role!r} cannot revoke RoleLeases; admin/system privilege required",
                code="IAM_ADMIN_REQUIRED",
            )
        now = self._runtime.clock.now
        audit_actor = by_actor or Actor(actor_id="system:role_leases", role="system")

        def _rev(conn: Any) -> int:
            res = conn.execute(
                update(self._tbl)
                .where(self._tbl.c.binding_id == str(binding_id), self._tbl.c.revoked_at.is_(None))
                .values(revoked_at=now)
            )
            cnt = int(res.rowcount or 0)
            if cnt > 0:
                self._runtime._append_ledger(
                    run_id=f"rl_revb_{uuid.uuid4().hex[:10]}",
                    actor=audit_actor,
                    action_name="world:revoke_binding_leases",
                    params={"binding_id": str(binding_id), "revoked_count": cnt},
                    diffs=(),
                    status="COMMITTED",
                    conn=conn,
                )
            return cnt

        return self._runtime._run_write_tx(_rev)

    def active_a2a_leases_for_role(
        self,
        role_name: str,
        *,
        assignee_actor_id: str = "",
    ) -> list[dict[str, Any]]:
        """Return currently valid active leases with a configured ``a2a_endpoint`` (real-time CRL checked)."""
        now_utc = _as_utc(self._runtime.clock.now)
        with self._runtime.engine.connect() as conn:
            stmt = (
                select(self._tbl)
                .where(
                    self._tbl.c.role_name == str(role_name),
                    self._tbl.c.revoked_at.is_(None),
                    self._tbl.c.a2a_endpoint != "",
                )
                .order_by(self._tbl.c.issued_at.desc(), self._tbl.c.lease_id.desc())
            )
            if assignee_actor_id:
                stmt = stmt.where(self._tbl.c.actor_id == str(assignee_actor_id))
            rows = conn.execute(stmt).mappings().all()

        out: list[dict[str, Any]] = []
        seen_bindings: set[str] = set()
        for row in rows:
            exp = _as_utc(row.get("expires_at"))
            if exp is not None and now_utc is not None and exp <= now_utc:
                continue
            bid = str(row["binding_id"])
            if bid in seen_bindings:
                continue
            binding = self._runtime.world_bindings.get(bid)
            if binding is None or binding.status != "active":
                continue
            if self._is_crl_revoked(
                binding_id=binding.binding_id,
                bound_world_uri=binding.bound_world_uri,
                slot_name=binding.slot_name,
            ):
                self.revoke_for_binding(binding.binding_id)
                continue
            seen_bindings.add(bid)
            out.append(
                {
                    "lease_id": str(row["lease_id"]),
                    "binding_id": bid,
                    "actor_id": str(row["actor_id"]),
                    "role_name": str(row["role_name"]),
                    "rls_tags": json.loads(str(row["rls_tags_json"] or "{}")),
                    "a2a_endpoint": str(row["a2a_endpoint"]),
                }
            )
        return out

    def active_lease_summaries_by_binding(self) -> dict[str, dict[str, Any]]:
        """Return non-sensitive active lease counts and latest A2A endpoints keyed by ``binding_id``.

        NEVER exposes ``access_token`` or ``token_hash``. Respects revocation, TTL expiry, active
        binding status, and real-time federation CRL.
        """
        now_utc = _as_utc(self._runtime.clock.now)
        with self._runtime.engine.connect() as conn:
            stmt = (
                select(
                    self._tbl.c.binding_id,
                    self._tbl.c.a2a_endpoint,
                    self._tbl.c.expires_at,
                )
                .where(self._tbl.c.revoked_at.is_(None))
                .order_by(self._tbl.c.issued_at.desc(), self._tbl.c.lease_id.desc())
            )
            rows = conn.execute(stmt).mappings().all()

        out: dict[str, dict[str, Any]] = {}
        checked_bindings: dict[str, bool] = {}
        for row in rows:
            exp = _as_utc(row.get("expires_at"))
            if exp is not None and now_utc is not None and exp <= now_utc:
                continue
            bid = str(row["binding_id"])
            if bid not in checked_bindings:
                binding = self._runtime.world_bindings.get(bid)
                if binding is None or binding.status != "active":
                    checked_bindings[bid] = False
                elif self._is_crl_revoked(
                    binding_id=binding.binding_id,
                    bound_world_uri=binding.bound_world_uri,
                    slot_name=binding.slot_name,
                ):
                    self.revoke_for_binding(binding.binding_id)
                    checked_bindings[bid] = False
                else:
                    checked_bindings[bid] = True
            if not checked_bindings[bid]:
                continue
            entry = out.setdefault(bid, {"active_lease_count": 0, "a2a_endpoint": ""})
            entry["active_lease_count"] += 1
            ep = str(row.get("a2a_endpoint") or "").strip()
            if ep and not entry["a2a_endpoint"]:
                entry["a2a_endpoint"] = ep
        return out

    def authenticate(
        self,
        raw_bearer_token: str,
        *,
        require_bearer_prefix: bool = False,
    ) -> AuthenticatedRoleLease:
        """Real-time capability token verification: Bearer format + hash + TTL + active binding + zero-window CRL."""
        raw = str(raw_bearer_token or "").strip()
        if require_bearer_prefix:
            if not raw:
                raise PermissionDeniedError("缺少 Authorization: Bearer 访问令牌", code="MISSING_ROLE_LEASE")
            if not raw.lower().startswith("bearer "):
                raise PermissionDeniedError("Authorization 头必须使用 Bearer 认证方案", code="INVALID_ROLE_LEASE")
            tok = raw[7:].strip()
            if not tok:
                raise PermissionDeniedError("缺少 Authorization: Bearer 访问令牌", code="MISSING_ROLE_LEASE")
        else:
            tok = raw[7:].strip() if raw.lower().startswith("bearer ") else raw
            if not tok:
                raise PermissionDeniedError("缺少有效的 RoleLease 访问令牌", code="MISSING_ROLE_LEASE")

        tok_hash = _hash_token(tok)
        with self._runtime.engine.connect() as conn:
            row = conn.execute(select(self._tbl).where(self._tbl.c.token_hash == tok_hash)).mappings().first()
        if row is None:
            raise PermissionDeniedError("无效的 RoleLease 访问令牌", code="INVALID_ROLE_LEASE")

        binding_id = str(row["binding_id"])
        binding = self._runtime.world_bindings.get(binding_id)
        if binding is None or binding.status == "revoked":
            raise PermissionDeniedError(
                f"绑定关系 {binding_id!r} 已被吊销，访问令牌即时失效",
                code="BINDING_REVOKED",
            )
        if binding.status == "suspended":
            raise PermissionDeniedError(
                f"绑定关系 {binding_id!r} 处于暂停状态，访问已阻断",
                code="ACTOR_DISABLED",
            )
        if binding.status != "active":
            raise PermissionDeniedError(
                f"绑定关系 {binding_id!r} 状态为 {binding.status!r}，无法访问",
                code="BINDING_NOT_ACTIVE",
            )
        # Direct authoritative federation CRL check (independent of ActorDirectory mirror!)
        if self._is_crl_revoked(
            binding_id=binding.binding_id,
            bound_world_uri=binding.bound_world_uri,
            slot_name=binding.slot_name,
        ):
            self.revoke_for_binding(binding.binding_id)
            raise PermissionDeniedError(
                f"绑定关系 {binding_id!r} 已在权威 CRL 中吊销，访问令牌即时失效",
                code="BINDING_REVOKED",
            )
        if row.get("revoked_at") is not None:
            raise PermissionDeniedError(
                f"访问令牌 {row['lease_id']!r} 已被吊销",
                code="ROLE_LEASE_REVOKED",
            )
        exp_utc = _as_utc(row.get("expires_at"))
        now_utc = _as_utc(self._runtime.clock.now)
        if exp_utc is not None and now_utc is not None and now_utc >= exp_utc:
            raise PermissionDeniedError(
                f"访问令牌 {row['lease_id']!r} 已过期",
                code="ROLE_LEASE_EXPIRED",
            )

        rls_tags = json.loads(str(row["rls_tags_json"] or "{}"))
        actor = Actor(
            actor_id=str(row["actor_id"]),
            role=str(row["role_name"]),
            rls_tags={str(k): str(v) for k, v in dict(rls_tags or {}).items()},
        )
        enforce_runtime_caller_access(self._runtime, actor)

        return AuthenticatedRoleLease(
            lease_id=str(row["lease_id"]),
            binding_id=binding_id,
            actor=actor,
            scope_work_item_id=str(row.get("scope_work_item_id") or ""),
            a2a_endpoint=str(row.get("a2a_endpoint") or ""),
        )


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Fail-closed redirect blocker preventing 301/302/303/307/308 SSRF pivots to internal/IMDS hosts."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        raise GovernanceViolationError(
            f"安全策略禁止 A2A 下行推送跟随 HTTP {code} 重定向（防 SSRF）",
            code="UNSAFE_A2A_ENDPOINT",
        )


def _default_a2a_http_post(url: str, body: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
    raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=raw, headers=headers, method="POST")
    opener = urllib.request.build_opener(_NoRedirectHandler())
    with opener.open(req, timeout=15.0) as resp:
        txt = resp.read().decode("utf-8")
        return json.loads(txt) if txt.strip() else {"ok": True}


class A2ARolePushAdapter:
    """Standard A2A JSON-RPC 2.0 ``tasks/send`` downlink push for externally docked Role Agents."""

    def __init__(
        self,
        *,
        transport: Callable[[str, dict[str, Any], dict[str, str]], dict[str, Any]] | None = None,
        host_mcp_url: str = "",
        sandbox_safe: bool = False,
    ) -> None:
        self._transport = transport or _default_a2a_http_post
        self.host_mcp_url = str(host_mcp_url or "").strip()
        self.sandbox_safe = bool(sandbox_safe)

    def _emit_a2a_task(
        self,
        runtime: "OntologyRuntime",
        *,
        target_role: str,
        task_id: str,
        session_id: str,
        summary: str,
        data_payload: Mapping[str, Any],
        rls_scope: Mapping[str, Any] | None = None,
        assignee_actor_id: str = "",
    ) -> list[dict[str, Any]]:
        leases = runtime.role_leases.active_a2a_leases_for_role(target_role, assignee_actor_id=assignee_actor_id)
        if not leases:
            return []
        req_scope = {str(k): str(v) for k, v in dict(rls_scope or {}).items() if v is not None and str(v) != ""}
        matched: list[dict[str, Any]] = []
        for linfo in leases:
            l_rls = dict(linfo.get("rls_tags") or {})
            cand_actor = Actor(actor_id=str(linfo["actor_id"]), role=target_role, rls_tags=l_rls)
            if req_scope:
                if not runtime._is_rls_unscoped(cand_actor) and not runtime._work_item_rls_allows(cand_actor, req_scope):
                    continue
            else:
                # Global unscoped task (rls_scope={}): never broadcast to tenant-scoped external bindings
                # unless explicitly addressed via matching assignee_actor_id!
                if l_rls and not (assignee_actor_id and str(linfo["actor_id"]) == str(assignee_actor_id)):
                    continue
            matched.append(linfo)

        responses: list[dict[str, Any]] = []
        for linfo in matched:
            if runtime._sandbox_isolated and not self.sandbox_safe:
                runtime.sandbox_intercepted_calls.append(
                    {
                        "target": target_role,
                        "operation": "a2a:tasks/send",
                        "endpoint": linfo["a2a_endpoint"],
                        "task_id": task_id,
                        "binding_id": linfo["binding_id"],
                        "reason": "sandbox_isolation_fuse",
                        "timestamp": runtime.clock.now.isoformat(),
                    }
                )
                continue

            rpc_body = {
                "jsonrpc": "2.0",
                "id": f"a2a-{uuid.uuid4().hex[:10]}",
                "method": "tasks/send",
                "params": {
                    "id": task_id,
                    "sessionId": session_id or task_id,
                    "message": {
                        "role": "user",
                        "parts": [
                            {"type": "text", "text": summary or f"OpenOntology task {task_id}"},
                            {"type": "data", "data": _json_safe(dict(data_payload))},
                        ],
                    },
                    "metadata": {
                        "openontology": {
                            "host_world_uri": runtime.world_uri,
                            "binding_id": linfo["binding_id"],
                            "lease_id": linfo["lease_id"],
                            "role_name": target_role,
                            "osdk_mcp_url": self.host_mcp_url,
                        }
                    },
                },
            }
            headers = {
                "Content-Type": "application/json",
                "X-OpenOntology-World": runtime.world_uri,
                "X-OpenOntology-Binding": linfo["binding_id"],
            }
            resp = self._transport(linfo["a2a_endpoint"], rpc_body, headers)
            responses.append({"binding_id": linfo["binding_id"], "response": resp})
        return responses

    def handle_work_item(self, runtime: "OntologyRuntime", work_item: dict[str, Any]) -> list[dict[str, Any]]:
        return self._emit_a2a_task(
            runtime,
            target_role=str(work_item.get("to_target") or ""),
            task_id=str(work_item.get("item_id") or ""),
            session_id=str(work_item.get("group_id") or work_item.get("item_id") or ""),
            summary=str(work_item.get("summary") or ""),
            data_payload={"kind": "work_item", "work_item": work_item},
            rls_scope=work_item.get("rls_scope"),
            assignee_actor_id=str(work_item.get("assignee_actor_id") or ""),
        )

    def handle_barrier_sealed(self, runtime: "OntologyRuntime", barrier_event: dict[str, Any]) -> list[dict[str, Any]]:
        gid = str(barrier_event.get("group_id") or "")
        return self._emit_a2a_task(
            runtime,
            target_role=str(barrier_event.get("reply_role") or ""),
            task_id=f"barrier:{gid}",
            session_id=gid,
            summary=str(barrier_event.get("seal_reason") or f"WorkItemGroup {gid} sealed"),
            data_payload={"kind": "barrier_sealed", "barrier": barrier_event},
            rls_scope=barrier_event.get("rls_scope"),
        )


def _actor_can_read_work_item_row(actor: Actor, row: Mapping[str, Any]) -> bool:
    if actor.role == "admin":
        return True
    to_t = str(row.get("to_target") or "")
    from_r = str(row.get("from_role") or "")
    reply_r = str(row.get("reply_role") or "")
    if actor.role not in (to_t, from_r, reply_r):
        return False
    assignee = str(row.get("assignee_actor_id") or "")
    if assignee and assignee != actor.actor_id and actor.role not in (from_r, reply_r):
        return False
    return True


def _reject_reserved_external_params(params: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(params, Mapping):
        raise GovernanceViolationError("params 必须为 JSON 对象", code="INVALID_PARAMS")
    bad = sorted(k for k in params if str(k) in _RESERVED_EXTERNAL_PARAM_KEYS)
    if bad:
        raise GovernanceViolationError(f"禁止在外部参数中传入系统保留键：{bad}", code="RESERVED_PARAM_FORBIDDEN")
    return dict(params)


def mcp_tool_definitions(runtime: "OntologyRuntime", auth: AuthenticatedRoleLease) -> list[dict[str, Any]]:
    """Return the strictly allowlisted MCP tool definitions for a docked RoleLease."""
    del runtime, auth
    return [
        {
            "name": "get_role_handbook",
            "description": "Inspect this docked Role's @sop, visible entities, allowed actions, and RLS scope.",
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "query_objects",
            "description": "Query domain entities under this Role's RLS and masked-field anti-side-channel protection.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "entity": {"type": "string"},
                    "where": {"type": "object"},
                    "order_by": {"type": "array", "items": {"type": "string"}},
                    "offset": {"type": "integer", "default": 0},
                    "limit": {"type": "integer", "default": 50},
                },
                "required": ["entity"],
            },
        },
        {
            "name": "call_readonly_service",
            "description": "Invoke an authorized readonly internal Service.@op(readonly=True) or external ServiceInterface.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "service_op": {"type": "string"},
                    "params": {"type": "object"},
                },
                "required": ["service_op"],
            },
        },
        {
            "name": "dry_run_action",
            "description": "Preview a governed @action inside a SAVEPOINT and receive params_hash + diff_hash.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {"type": "string"},
                    "params": {"type": "object"},
                },
                "required": ["action"],
            },
        },
        {
            "name": "invoke_action",
            "description": "Commit a governed @action subject to RBAC, RLS, @invariant, dual-hash, and immutable ledger audit.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {"type": "string"},
                    "params": {"type": "object"},
                    "expected_params_hash": {"type": "string"},
                    "expected_diff_hash": {"type": "string"},
                },
                "required": ["action"],
            },
        },
        {
            "name": "work_items",
            "description": "List, claim (start), release, complete, or reject assigned WorkItems.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "op": {"type": "string", "enum": ["open", "active", "get", "start", "release", "complete", "reject"]},
                    "item_id": {"type": "string"},
                    "resolution": {"type": "string"},
                    "reason": {"type": "string"},
                    "result_payload": {"type": "object"},
                },
                "required": ["op"],
            },
        },
        {
            "name": "upload_attachment",
            "description": "Upload a base64-encoded file into AttachmentStore under this Actor's RLS scope.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "filename": {"type": "string"},
                    "content_base64": {"type": "string"},
                    "content_type": {"type": "string"},
                },
                "required": ["filename", "content_base64"],
            },
        },
        {
            "name": "inspect_attachment",
            "description": "Inspect an authorized AttachmentRef under RLS and Fail-Closed multimodal policy.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "attachment_id": {"type": "string"},
                    "page_start": {"type": "integer", "default": 1},
                    "page_end": {"type": "integer", "default": 3},
                    "detail": {"type": "string", "enum": ["low", "high", "auto"], "default": "high"},
                    "supports_vision": {"type": "boolean", "default": True},
                },
                "required": ["attachment_id"],
            },
        },
        {
            "name": "list_memory_docs",
            "description": "List or search authorized enterprise KnowledgeDocs (policies, SOPs, playbooks, references) under RBAC+RLS.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "doc_kind": {"type": "string"},
                    "query": {"type": "string"},
                    "include_drafts": {"type": "boolean", "default": False},
                    "limit": {"type": "integer", "default": 20},
                },
            },
        },
        {
            "name": "read_memory_doc",
            "description": "Read full Markdown content of an authorized KnowledgeDoc by doc_id or active PUBLISHED slug (zero host FS access).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "doc_id_or_slug": {"type": "string"},
                    "offset": {"type": "integer", "default": 0},
                    "limit": {"type": "integer"},
                },
                "required": ["doc_id_or_slug"],
            },
        },
        {
            "name": "search_episode_cases",
            "description": "Search curated enterprise EpisodeCases (PRECEDENT / ANTI_PATTERN / OBSERVATION) under RBAC+RLS.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "outcome_kind": {"type": "string"},
                    "anchor_entity": {"type": "string"},
                    "tag": {"type": "string"},
                    "limit": {"type": "integer", "default": 10},
                },
            },
        },
        {
            "name": "read_episode_case",
            "description": "Read a single curated EpisodeCase by case_id under RBAC+RLS.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "case_id": {"type": "string"},
                },
                "required": ["case_id"],
            },
        },
    ]


def execute_leased_osdk_tool(
    runtime: "OntologyRuntime",
    auth: AuthenticatedRoleLease,
    tool_name: str,
    arguments: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute one strictly allowlisted OSDK operation under a verified RoleLease."""
    tname = str(tool_name or "").strip()
    if tname not in _ALLOWED_LEASE_TOOLS:
        raise PermissionDeniedError(
            f"受控外部岗位租约禁止调用工具 {tname!r}（仅允许 OSDK 业务能力）",
            code="LEASE_TOOL_FORBIDDEN",
        )
    if arguments is not None and not isinstance(arguments, Mapping):
        raise GovernanceViolationError("工具参数必须为 JSON 对象", code="INVALID_PARAMS")
    args = dict(arguments or {})
    sdk = runtime.osdk(auth.actor)
    tok = ACTIVE_ROLE_LEASE_VAR.set((auth.binding_id, auth.lease_id))
    try:
        if tname == "get_role_handbook":
            from .memory_store import build_handbook_memory_section

            rspec = runtime.ontology.roles.get(auth.actor.role)
            return {
                "ok": True,
                "world_uri": runtime.world_uri,
                "binding_id": auth.binding_id,
                "lease_id": auth.lease_id,
                "actor_id": auth.actor.actor_id,
                "role": auth.actor.role,
                "rls_tags": dict(auth.actor.rls_tags),
                "description": rspec.description if rspec else "",
                "allowed_actions": list(rspec.allowed_actions) if rspec else [],
                "sops": [
                    {"name": s.name, "trigger": s.trigger, "instructions": s.instructions}
                    for s in (rspec.sops if rspec else ())
                ],
                "entities": sorted(runtime.ontology.entities.keys()),
                "institutional_memory": build_handbook_memory_section(runtime, auth.actor),
            }

        if tname == "query_objects":
            ent_name = str(args.get("entity") or "").strip()
            ecls = runtime.ontology.entities.get(ent_name)
            if ecls is None:
                raise NotFoundError(f"Unknown entity {ent_name!r}", code="UNKNOWN_ENTITY")
            qs = sdk.objects(ecls)
            where = args.get("where")
            if where is not None:
                if not isinstance(where, Mapping):
                    raise GovernanceViolationError("where 必须为 JSON 对象", code="INVALID_PARAMS")
                if where:
                    qs = qs.where(**dict(where))
            if auth.scope_work_item_id and issubclass(ecls, WorkItem):
                req_iid = where.get("item_id") if isinstance(where, Mapping) else None
                if req_iid is not None and str(req_iid) != auth.scope_work_item_id:
                    raise PermissionDeniedError(
                        f"当前单任务租约仅允许查询待办 {auth.scope_work_item_id!r}",
                        code="LEASE_SCOPE_MISMATCH",
                    )
                qs = qs.where(item_id=auth.scope_work_item_id)
            order_by = args.get("order_by")
            if order_by:
                if isinstance(order_by, str):
                    qs = qs.order_by(order_by)
                elif isinstance(order_by, list):
                    qs = qs.order_by(*(str(x) for x in order_by))
            raw_limit = args.get("limit", 50)
            raw_offset = args.get("offset", 0)
            if isinstance(raw_limit, bool) or isinstance(raw_offset, bool):
                raise GovernanceViolationError("limit/offset 必须为整数", code="INVALID_PARAMS")
            try:
                limit = max(1, min(500, int(raw_limit if raw_limit is not None else 50)))
                offset = max(0, int(raw_offset if raw_offset is not None else 0))
            except (ValueError, TypeError) as exc:
                raise GovernanceViolationError(f"无效的分页参数：{exc}", code="INVALID_PARAMS") from exc
            if offset > 0:
                qs = qs.offset(offset)
            rows = [obj.to_dict() for obj in qs.limit(limit).all()]
            if issubclass(ecls, WorkItem):
                rows = [r for r in rows if _actor_can_read_work_item_row(auth.actor, r)]
            return {"ok": True, "entity": ent_name, "count": len(rows), "rows": _json_safe(rows)}

        if tname == "call_readonly_service":
            svc_op = str(args.get("service_op") or "").strip()
            params = _reject_reserved_external_params(args.get("params") or {})
            if "." not in svc_op:
                raise NotFoundError(f"Invalid service_op {svc_op!r}", code="SERVICE_OP_NOT_FOUND")
            sname, oname = svc_op.split(".", 1)
            if sname in runtime.ontology.services:
                sspec = runtime.ontology.services[sname]
                ospec = sspec.operations.get(oname)
                if ospec is None:
                    raise NotFoundError(f"Unknown service op {svc_op!r}", code="SERVICE_OP_NOT_FOUND")
                if not ospec.readonly or ospec.is_webhook:
                    raise GovernanceViolationError(
                        f"call_readonly_service 仅允许调用 @op(readonly=True) 只读服务，拒绝执行写服务/回调 {svc_op!r}",
                        code="READONLY_SERVICE_REQUIRED",
                    )
                out = sdk.services.invoke(sname, oname, **params)
            elif sname in runtime.ontology.service_interfaces:
                ispec = runtime.ontology.service_interfaces[sname]
                ospec = ispec.operations.get(oname)
                if ospec is None:
                    raise NotFoundError(f"Unknown external service op {svc_op!r}", code="SERVICE_OP_NOT_FOUND")
                if not ospec.readonly:
                    raise GovernanceViolationError(
                        f"call_readonly_service 仅允许调用 @readonly 外部只读接口，拒绝执行写接口 {svc_op!r}",
                        code="READONLY_SERVICE_REQUIRED",
                    )
                out = sdk.call_readonly_service(sname, oname, **params)
            else:
                raise NotFoundError(f"Unknown service {sname!r}", code="SERVICE_OP_NOT_FOUND")
            val = out.model_dump(mode="json") if hasattr(out, "model_dump") else out
            return {"ok": True, "service_op": svc_op, "result": _json_safe(val)}

        if tname in ("dry_run_action", "invoke_action"):
            act_name = str(args.get("action") or "").strip()
            params = _reject_reserved_external_params(args.get("params") or {})
            if auth.scope_work_item_id:
                try:
                    aspec = runtime.ontology.resolve_action(act_name)
                except KeyError:
                    aspec = None
                if aspec is not None and aspec.entity_cls is not None and issubclass(aspec.entity_cls, WorkItem):
                    req_iid = str(params.get("item_id") or "").strip()
                    if req_iid != auth.scope_work_item_id:
                        raise PermissionDeniedError(
                            f"当前单任务租约仅允许操作待办 {auth.scope_work_item_id!r}",
                            code="LEASE_SCOPE_MISMATCH",
                        )
            p_hash = _compute_params_hash(act_name, params)
            if tname == "dry_run_action":
                res = sdk.actions.dry_run(act_name, **params)
                return {"ok": True, "params_hash": p_hash, **res.model_dump(mode="json")}
            exp_p_hash = args.get("expected_params_hash")
            if exp_p_hash is not None and str(exp_p_hash) != p_hash:
                raise GovernanceViolationError(
                    "提交入参与 dry_run 预演不一致（params_hash 不匹配）",
                    code="PARAMS_DRIFT_SINCE_DRY_RUN",
                )
            exp_hash = args.get("expected_diff_hash")
            res = sdk.actions.invoke(act_name, expected_diff_hash=exp_hash, **params)
            return {"ok": True, "params_hash": p_hash, **res.model_dump(mode="json")}

        if tname == "work_items":
            op = str(args.get("op") or "open").strip().lower()
            item_id = str(args.get("item_id") or "").strip()
            if auth.scope_work_item_id and item_id and item_id != auth.scope_work_item_id:
                raise PermissionDeniedError(
                    f"当前单任务租约仅允许操作待办 {auth.scope_work_item_id!r}",
                    code="LEASE_SCOPE_MISMATCH",
                )
            if op in ("open", "active"):
                raw_items = (
                    sdk.work_items.open(to_target=auth.actor.role)
                    if op == "open"
                    else sdk.work_items.active(to_target=auth.actor.role)
                )
                items = [w.to_dict() for w in raw_items if _actor_can_read_work_item_row(auth.actor, w.to_dict())]
                if auth.scope_work_item_id:
                    items = [w for w in items if w.get("item_id") == auth.scope_work_item_id]
                return {"ok": True, "items": _json_safe(items)}
            if op == "get":
                w = sdk.work_items.get(item_id)
                if w is None or not _actor_can_read_work_item_row(auth.actor, w.to_dict()):
                    raise NotFoundError(f"WorkItem {item_id!r} not found", code="WORK_ITEM_NOT_FOUND")
                return {"ok": True, "item": _json_safe(w.to_dict())}
            if op == "start":
                res = sdk.work_items.start(item_id)
                return {"ok": True, **res.model_dump(mode="json")}
            if op == "release":
                res = sdk.work_items.release(item_id)
                return {"ok": True, **res.model_dump(mode="json")}
            if op == "complete":
                res = sdk.work_items.complete(
                    item_id,
                    resolution=str(args.get("resolution") or ""),
                    result_payload=args.get("result_payload"),
                )
                return {"ok": True, **res.model_dump(mode="json")}
            if op == "reject":
                res = sdk.work_items.reject(
                    item_id,
                    reason=str(args.get("reason") or ""),
                    result_payload=args.get("result_payload"),
                )
                return {"ok": True, **res.model_dump(mode="json")}
            raise GovernanceViolationError(f"Unsupported work_items op: {op!r}", code="INVALID_WORK_ITEM_OP")

        if tname == "upload_attachment":
            raw_b64 = str(args.get("content_base64") or "")
            try:
                raw_bytes = base64.b64decode(raw_b64, validate=True)
            except Exception as exc:
                raise GovernanceViolationError(f"无效的 Base64 附件内容：{exc}", code="INVALID_ATTACHMENT_BASE64") from exc
            att_ref = sdk.upload_attachment(
                filename=str(args.get("filename") or "attachment.bin"),
                raw_bytes=raw_bytes,
                declared_content_type=args.get("content_type"),
            )
            return {"ok": True, "attachment": att_ref.model_dump(mode="json")}

        if tname == "inspect_attachment":
            raw_sv = args.get("supports_vision", True)
            if not isinstance(raw_sv, bool):
                raise GovernanceViolationError("supports_vision 必须为布尔值 true 或 false", code="INVALID_PARAMS")
            raw_ps = args.get("page_start", 1)
            raw_pe = args.get("page_end", 3)
            if isinstance(raw_ps, bool) or isinstance(raw_pe, bool) or not isinstance(raw_ps, int) or not isinstance(raw_pe, int):
                raise GovernanceViolationError("page_start/page_end 必须为正整数", code="INVALID_PAGE_RANGE")
            rem_budget = runtime.role_leases.remaining_image_budget(auth.lease_id)
            obs = sdk.inspect_attachment(
                str(args.get("attachment_id") or ""),
                page_start=raw_ps,
                page_end=raw_pe,
                detail=str(args.get("detail") or "high"),
                supports_vision=raw_sv,
                remaining_image_budget=rem_budget,
            )
            from .multimodal import ImagePart

            images = [
                {"mime_type": p.mime_type, "base64_data": p.base64_data, "detail": p.detail}
                for p in obs.content_parts
                if isinstance(p, ImagePart)
            ]
            consumed_imgs = len(images) or (1 if obs.perception_mode == "vision_sidecar" else 0)
            if consumed_imgs:
                runtime.role_leases.consume_image_budget(auth.lease_id, consumed_imgs)
            return {
                "ok": True,
                "audit": obs.to_audit_dict(),
                "untrusted_evidence": obs.to_untrusted_text_envelope(),
                "images": images,
            }

        if tname == "list_memory_docs":
            return sdk.memory.list_docs(
                doc_kind=str(args.get("doc_kind") or ""),
                query=str(args.get("query") or ""),
                include_drafts=bool(args.get("include_drafts", False)),
                include_superseded=bool(args.get("include_superseded", False)),
                limit=int(args.get("limit") or 20),
            )

        if tname == "read_memory_doc":
            key = str(args.get("doc_id_or_slug") or args.get("slug") or args.get("doc_id") or "")
            raw_lim = args.get("limit")
            return sdk.memory.read_doc(
                key,
                offset=int(args.get("offset") or 0),
                limit=int(raw_lim) if raw_lim is not None else None,
            )

        if tname == "search_episode_cases":
            return sdk.memory.search_cases(
                query=str(args.get("query") or ""),
                outcome_kind=str(args.get("outcome_kind") or ""),
                anchor_entity=str(args.get("anchor_entity") or ""),
                tag=str(args.get("tag") or ""),
                include_drafts=bool(args.get("include_drafts", False)),
                limit=int(args.get("limit") or 10),
            )

        if tname == "read_episode_case":
            return sdk.memory.read_case(str(args.get("case_id") or ""))

        raise PermissionDeniedError(f"Unsupported leased tool {tname!r}", code="LEASE_TOOL_FORBIDDEN")
    finally:
        ACTIVE_ROLE_LEASE_VAR.reset(tok)


def handle_mcp_jsonrpc(
    runtime: "OntologyRuntime",
    auth: AuthenticatedRoleLease,
    rpc_body: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Handle one Streamable HTTP MCP JSON-RPC 2.0 request authenticated by a ``RoleLease``.

    Returns ``None`` for JSON-RPC notifications (no ``id`` member) so the HTTP server responds 202.
    """
    is_notification = "id" not in rpc_body
    rpc_id = rpc_body.get("id")
    method = str(rpc_body.get("method") or "").strip()
    raw_params = rpc_body.get("params")
    if raw_params is not None and not isinstance(raw_params, Mapping):
        if is_notification:
            return None
        return {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "error": {"code": -32602, "message": "Invalid params: expected JSON object"},
        }
    params: Mapping[str, Any] = raw_params or {}

    if method == "notifications/initialized" or (is_notification and method.startswith("notifications/")):
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "result": {
                "protocolVersion": str(params.get("protocolVersion") or "2025-03-26"),
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "openontology-inward-osdk", "version": "4.13.0"},
            },
        }
    if method == "ping":
        return None if is_notification else {"jsonrpc": "2.0", "id": rpc_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rpc_id, "result": {"tools": mcp_tool_definitions(runtime, auth)}}
    if method == "tools/call":
        tname = str(params.get("name") or "").strip()
        raw_targs = params.get("arguments")
        if raw_targs is not None and not isinstance(raw_targs, Mapping):
            err_doc = {"ok": False, "error": "INVALID_PARAMS", "message": "Tool arguments must be a JSON object"}
            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(err_doc, ensure_ascii=False)}],
                    "structuredContent": err_doc,
                    "isError": True,
                },
            }
        try:
            structured = execute_leased_osdk_tool(runtime, auth, tname, raw_targs or {})
            images = structured.pop("images", None) or []
            content_blocks: list[dict[str, Any]] = [
                {"type": "text", "text": json.dumps(structured, ensure_ascii=False, default=str)}
            ]
            for img in images:
                if isinstance(img, Mapping) and img.get("base64_data"):
                    content_blocks.append(
                        {"type": "image", "data": str(img["base64_data"]), "mimeType": str(img.get("mime_type") or "image/png")}
                    )
            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "result": {
                    "content": content_blocks,
                    "structuredContent": structured,
                    "isError": False,
                },
            }
        except (OpenOntologyError, ValueError, TypeError) as exc:
            err_code = getattr(exc, "code", "INVALID_PARAMS")
            err_doc = {"ok": False, "error": str(err_code), "message": sanitize_error_message(str(exc))}
            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(err_doc, ensure_ascii=False)}],
                    "structuredContent": err_doc,
                    "isError": True,
                },
            }

    if is_notification:
        return None
    return {
        "jsonrpc": "2.0",
        "id": rpc_id,
        "error": {"code": -32601, "message": f"Method not found: {method!r}"},
    }
