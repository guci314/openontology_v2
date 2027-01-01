"""Zero-Port Persistent Cross-Process Federation Relay, Authoritative CRL & Event Stream (RFC-0010 v2).

Honest Trust Boundary (P0-4):
* Under local desktop workbench deployment, all worker subprocesses belong to a single
  trusted OS user; the relay provides logical isolation, anti-forgery sender checks, and
  crash-recoverable idempotency rather than cross-host cryptographic zero-trust.
* True cryptographic zero-trust applies under distributed multi-host HTTP deployment
  with isolated per-world keys.

Key Mechanisms:
1. **Authoritative Revocation Table (`relay_revocations` / CRL, P0-1)**:
   - Writable ONLY by ``host_world_uri`` or ``bound_world_uri`` (3rd-party forgery blocked
     with ``REVOCATION_UNAUTHORIZED``).
   - Read synchronously in microseconds before every host action -> ZERO async revocation window.
2. **Strict 3-Way Service Slot Settlement (`relay_messages`, P0-2)**:
   - ``delivered``: remote accepted & committed (safe to settle in-transit account);
   - ``definite_reject``: remote explicitly rejected on business rules (ONLY state where
     sender compensation refund is permitted!);
   - ``unknown_outcome``: timeout/transport crash (compensation FORBIDDEN — raises
     ``COMPENSATION_FORBIDDEN_ON_UNKNOWN_OUTCOME``; must retry with same ``idempotency_key``!).
3. **Immutable Broadcast Event Stream (`relay_events` + `relay_consumer_offsets`)**:
   - Append-only 1-to-N fact stream with independent per-consumer offsets.
4. **Quiesced Consistent Snapshot (`quiesced_clone_to`, P0-3)**:
   - Acquires a workspace file lock (``quiesce.lock``) before backing up participating
     SQLite files + relay together to eliminate torn cross-DB cuts.
"""

from __future__ import annotations

import fcntl
import hashlib
import hmac
import json
import re
import sqlite3
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field

from ..errors import GovernanceViolationError, OpenOntologyError
from ..world import WorldBinding, WorldRef
from .security import json_safe


def _parse_utc_dt(raw: str | None) -> datetime:
    s = str(raw or "").strip()
    if not s:
        return datetime.min.replace(tzinfo=timezone.utc)
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)


def _normalize_utc_iso(raw: str | None, fallback: str) -> str:
    s = str(raw or "").strip()
    if not s:
        return fallback
    dt = _parse_utc_dt(s)
    return dt.isoformat() if dt != datetime.min.replace(tzinfo=timezone.utc) else fallback


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _strip_markdown_preview(text: str | None, max_len: int = 120) -> str:
    """Strip common Markdown syntax into clean single-line plain text truncated to ``max_len``."""
    raw = str(text or "")
    if not raw:
        return ""
    lines = []
    for ln in raw.replace("\r\n", "\n").split("\n"):
        s = ln.strip()
        if not s:
            continue
        if re.match(r"^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?$", s):
            continue
        s = re.sub(r"^\s*#{1,6}\s+", "", s)
        s = re.sub(r"^\s*>\s*", "", s)
        s = re.sub(r"^\s*[-*+]\s+", "", s)
        lines.append(s)
    joined = " ".join(lines)
    joined = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", joined)
    joined = re.sub(r"[`*_~]+", "", joined)
    joined = joined.replace("|", " ")
    joined = " ".join(joined.split())
    if len(joined) > max_len:
        return joined[: max_len - 1] + "…"
    return joined


_PULL_OP_TOKENS = frozenset({"pull", "debit", "collect"})
_PUSH_OP_TOKENS = frozenset({"push", "credit", "refund", "payroll"})


def _parse_positive_decimal(raw: Any) -> Decimal | None:
    if raw is None or isinstance(raw, bool) or not isinstance(raw, (int, float, Decimal, str)):
        return None
    try:
        val = Decimal(str(raw).strip())
    except (InvalidOperation, ValueError):
        return None
    if not val.is_finite() or val <= Decimal("0"):
        return None
    return val


def _parse_clearing_envelope(
    raw_payload_json: str | None,
    *,
    raw_response_json: str | None = None,
    operation: str = "",
) -> tuple[Decimal | None, str]:
    """Extract positive finite Decimal ``amount`` and normalized ``flow_direction`` ('push'|'pull'|'') from relay metadata."""
    try:
        parsed = json.loads(raw_payload_json or "{}")
    except Exception:
        return None, ""
    if not isinstance(parsed, Mapping) or "amount" not in parsed:
        return None, ""
    val = _parse_positive_decimal(parsed.get("amount"))
    if val is None:
        return None, ""
    raw_dir = str(parsed.get("flow_direction") or "").strip().lower()
    if raw_dir in ("pull", "inbound", "debit"):
        return val, "pull"
    if raw_dir in ("push", "outbound", "credit"):
        return val, "push"
    if raw_response_json:
        try:
            resp = json.loads(raw_response_json)
        except Exception:
            resp = None
        if isinstance(resp, Mapping):
            resp_dir = str(resp.get("flow_direction") or "").strip().lower()
            if resp_dir in ("pull", "inbound", "debit"):
                return val, "pull"
            if resp_dir in ("push", "outbound", "credit"):
                return val, "push"
            has_debit = _parse_positive_decimal(resp.get("debited")) is not None
            has_credit = (
                _parse_positive_decimal(resp.get("credited")) is not None
                or _parse_positive_decimal(resp.get("refunded")) is not None
            )
            if has_debit and not has_credit:
                return val, "pull"
            if has_credit and not has_debit:
                return val, "push"
    op_tokens = {tok for tok in re.split(r"[^a-z0-9]+", str(operation or "").lower()) if tok}
    if (op_tokens & _PULL_OP_TOKENS) and not (op_tokens & _PUSH_OP_TOKENS):
        return val, "pull"
    return val, "push"


def _canonical(payload: Mapping[str, Any]) -> str:
    return json.dumps(json_safe(dict(payload)), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sign_relay_envelope(secret: str, *, idempotency_key: str, payload: Mapping[str, Any]) -> str:
    msg = f"{idempotency_key}|{_canonical(payload)}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()


class DefiniteRejectError(OpenOntologyError):
    """Raised by a remote receiver ONLY when a request is definitively rejected on business rules (safe to compensate)."""

    def __init__(self, message: str, *, code: str = "DEFINITE_REJECT") -> None:
        super().__init__(message, code=code)


class RelayMessageRecord(BaseModel):
    """Persisted idempotent Service Slot invocation record with explicit 3-way outcome."""

    model_config = ConfigDict(frozen=True)

    message_id: str
    idempotency_key: str
    from_world_uri: str
    to_world_uri: str
    interface_name: str
    operation: str
    payload: dict[str, Any] = Field(default_factory=dict)
    status: str = "pending"  # pending | delivered | definite_reject | unknown_outcome | compensated
    response: dict[str, Any] = Field(default_factory=dict)
    error_message: str = ""
    correlation_id: str = ""
    signature: str = ""
    created_at: str = ""
    updated_at: str = ""


class RelayEventRecord(BaseModel):
    """Persisted immutable Event Slot domain fact."""

    model_config = ConfigDict(frozen=True)

    seq: int
    event_id: str
    topic: str
    publisher_world_uri: str
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: str = ""


class SQLiteFederationRelay:
    """Zero-port persistent cross-process federation relay with authoritative CRL & 3-way settlement."""

    def __init__(self, db_path: str | Path, *, shared_secret: str = "") -> None:
        self.db_path = Path(db_path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock_path = self.db_path.with_suffix(".quiesce.lock")
        self._secret = str(shared_secret or "")
        self._init_schema()

    @contextmanager
    def quiesce_lock(self, *, exclusive: bool = True) -> Iterator[None]:
        """Workspace-wide advisory file lock coordinating consistent multi-SQLite snapshots (P0-3)."""
        self._lock_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self._lock_path, "a+") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
            try:
                yield
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    def _init_schema(self) -> None:
        with closing(self._connect()) as conn:
            with conn:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS relay_worlds (
                        world_uri TEXT PRIMARY KEY,
                        ontology_name TEXT NOT NULL,
                        instance_id TEXT NOT NULL,
                        display_name TEXT NOT NULL,
                        kind TEXT NOT NULL,
                        runtime_module TEXT NOT NULL DEFAULT '',
                        db_path TEXT NOT NULL DEFAULT '',
                        provides_json TEXT NOT NULL DEFAULT '{}',
                        updated_at TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS relay_bindings (
                        binding_id TEXT PRIMARY KEY,
                        host_world_uri TEXT NOT NULL,
                        slot_kind TEXT NOT NULL,
                        slot_name TEXT NOT NULL,
                        bound_world_uri TEXT NOT NULL,
                        bound_display_name TEXT NOT NULL DEFAULT '',
                        bound_kind TEXT NOT NULL DEFAULT 'ontology',
                        required_interface TEXT NOT NULL DEFAULT '',
                        rls_tags_json TEXT NOT NULL DEFAULT '{}',
                        contract_ref TEXT NOT NULL DEFAULT '',
                        acceptance_mode TEXT NOT NULL DEFAULT 'direct',
                        status TEXT NOT NULL DEFAULT 'active',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_rb_host ON relay_bindings(host_world_uri);
                    CREATE INDEX IF NOT EXISTS idx_rb_bound ON relay_bindings(bound_world_uri);

                    CREATE TABLE IF NOT EXISTS relay_revocations (
                        revocation_id TEXT PRIMARY KEY,
                        binding_id TEXT NOT NULL DEFAULT '',
                        host_world_uri TEXT NOT NULL,
                        bound_world_uri TEXT NOT NULL,
                        slot_name TEXT NOT NULL DEFAULT '',
                        revoked_by TEXT NOT NULL,
                        reason TEXT NOT NULL DEFAULT '',
                        revoked_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_crl_lookup
                        ON relay_revocations(host_world_uri, bound_world_uri, slot_name);

                    CREATE TABLE IF NOT EXISTS relay_messages (
                        message_id TEXT PRIMARY KEY,
                        idempotency_key TEXT NOT NULL UNIQUE,
                        from_world_uri TEXT NOT NULL,
                        to_world_uri TEXT NOT NULL,
                        interface_name TEXT NOT NULL,
                        operation TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        status TEXT NOT NULL,
                        response_json TEXT NOT NULL DEFAULT '{}',
                        error_message TEXT NOT NULL DEFAULT '',
                        correlation_id TEXT NOT NULL DEFAULT '',
                        signature TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_rm_to ON relay_messages(to_world_uri, status);

                    CREATE TABLE IF NOT EXISTS relay_events (
                        seq INTEGER PRIMARY KEY AUTOINCREMENT,
                        event_id TEXT NOT NULL UNIQUE,
                        topic TEXT NOT NULL,
                        publisher_world_uri TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_re_topic ON relay_events(topic, seq);

                    CREATE TABLE IF NOT EXISTS relay_consumer_offsets (
                        consumer_world_uri TEXT NOT NULL,
                        topic TEXT NOT NULL,
                        last_seq INTEGER NOT NULL DEFAULT 0,
                        updated_at TEXT NOT NULL,
                        PRIMARY KEY (consumer_world_uri, topic)
                    );

                    CREATE TABLE IF NOT EXISTS relay_counter_threads (
                        thread_id TEXT PRIMARY KEY,
                        caller_world_uri TEXT NOT NULL,
                        caller_display_name TEXT NOT NULL DEFAULT '',
                        target_world_uri TEXT NOT NULL,
                        target_display_name TEXT NOT NULL DEFAULT '',
                        public_role TEXT NOT NULL,
                        public_role_label TEXT NOT NULL DEFAULT '',
                        handler_mode TEXT NOT NULL DEFAULT 'ai',
                        status TEXT NOT NULL DEFAULT 'OPEN',
                        turn_count INTEGER NOT NULL DEFAULT 0,
                        receipts_count INTEGER NOT NULL DEFAULT 0,
                        last_sender_side TEXT NOT NULL DEFAULT '',
                        last_text_preview TEXT NOT NULL DEFAULT '',
                        updated_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_rct_updated ON relay_counter_threads(updated_at DESC);
                    """
                )

    # -- Authoritative CRL (P0-1 & P0-4) -----------------------------------
    def revoke_in_crl(
        self,
        *,
        revoker_world_uri: str,
        host_world_uri: str,
        bound_world_uri: str,
        slot_name: str = "",
        binding_id: str = "",
        reason: str = "",
    ) -> dict[str, Any]:
        """Write an authoritative revocation record into CRL with strict sender verification.

        ONLY ``host_world_uri`` or ``bound_world_uri`` may revoke a binding — third-party
        worlds attempting to forge a revocation are hard-rejected with ``REVOCATION_UNAUTHORIZED``.
        """
        revoker = str(revoker_world_uri or "").strip()
        host_u = str(host_world_uri or "").strip()
        bound_u = str(bound_world_uri or "").strip()
        if not revoker or revoker not in (host_u, bound_u):
            raise GovernanceViolationError(
                f"Unauthorized CRL revocation attempt by {revoker!r}; only host {host_u!r} or bound {bound_u!r} may revoke",
                code="REVOCATION_UNAUTHORIZED",
            )
        rid = f"CRL-{uuid.uuid4().hex[:12].upper()}"
        now = _utc_now()
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO relay_revocations (
                        revocation_id, binding_id, host_world_uri, bound_world_uri,
                        slot_name, revoked_by, reason, revoked_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (rid, str(binding_id or ""), host_u, bound_u, str(slot_name or ""), revoker, str(reason or ""), now),
                )
                if binding_id:
                    conn.execute(
                        "UPDATE relay_bindings SET status = 'revoked', updated_at = ? WHERE binding_id = ?",
                        (now, binding_id),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE relay_bindings SET status = 'revoked', updated_at = ?
                        WHERE host_world_uri = ? AND bound_world_uri = ?
                          AND (? = '' OR slot_name = ?)
                        """,
                        (now, host_u, bound_u, str(slot_name or ""), str(slot_name or "")),
                    )
        return {
            "revocation_id": rid,
            "binding_id": binding_id,
            "host_world_uri": host_u,
            "bound_world_uri": bound_u,
            "slot_name": slot_name,
            "revoked_by": revoker,
            "reason": reason,
            "revoked_at": now,
        }

    def is_revoked_in_crl(
        self,
        *,
        host_world_uri: str,
        bound_world_uri: str,
        slot_name: str = "",
        binding_id: str = "",
    ) -> dict[str, Any] | None:
        """Microsecond synchronous CRL check called before every host action execution (ZERO window)."""
        with closing(self._connect()) as conn:
            if binding_id:
                row = conn.execute(
                    "SELECT * FROM relay_revocations WHERE binding_id = ? ORDER BY revoked_at DESC LIMIT 1",
                    (binding_id,),
                ).fetchone()
                if row is not None:
                    return dict(row)
            row = conn.execute(
                """
                SELECT * FROM relay_revocations
                WHERE host_world_uri = ? AND bound_world_uri = ?
                  AND (slot_name = '' OR slot_name = ?)
                ORDER BY revoked_at DESC LIMIT 1
                """,
                (host_world_uri, bound_world_uri, str(slot_name or "")),
            ).fetchone()
            if row is None:
                return None
            # If a newer ACTIVE binding was subsequently created AFTER this revocation, respect the newer binding
            rev_dt = _parse_utc_dt(row["revoked_at"])
            active_rows = conn.execute(
                """
                SELECT created_at FROM relay_bindings
                WHERE host_world_uri = ? AND bound_world_uri = ?
                  AND (? = '' OR slot_name = ?)
                  AND status = 'active'
                """,
                (host_world_uri, bound_world_uri, str(slot_name or ""), str(slot_name or "")),
            ).fetchall()
            if any(_parse_utc_dt(ar["created_at"]) > rev_dt for ar in active_rows):
                return None
            return dict(row)

    # -- World Catalog -----------------------------------------------------
    def register_world(
        self,
        ref: WorldRef,
        *,
        runtime_module: str = "",
        db_path: str = "",
        provides: Mapping[str, Any] | None = None,
    ) -> None:
        now = _utc_now()
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO relay_worlds (
                        world_uri, ontology_name, instance_id, display_name, kind,
                        runtime_module, db_path, provides_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(world_uri) DO UPDATE SET
                        ontology_name=excluded.ontology_name,
                        instance_id=excluded.instance_id,
                        display_name=excluded.display_name,
                        kind=excluded.kind,
                        runtime_module=excluded.runtime_module,
                        db_path=excluded.db_path,
                        provides_json=excluded.provides_json,
                        updated_at=excluded.updated_at
                    """,
                    (
                        ref.world_uri,
                        ref.ontology_name,
                        ref.instance_id,
                        ref.display_name,
                        ref.kind,
                        str(runtime_module or ""),
                        str(db_path or ""),
                        json.dumps(json_safe(dict(provides or {})), ensure_ascii=False),
                        now,
                    ),
                )

    def list_worlds(self, *, ontology_name: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM relay_worlds"
        args: list[Any] = []
        if ontology_name:
            sql += " WHERE ontology_name = ?"
            args.append(str(ontology_name))
        sql += " ORDER BY ontology_name ASC, display_name ASC"
        with closing(self._connect()) as conn:
            rows = conn.execute(sql, args).fetchall()
        return [
            {
                "world_uri": r["world_uri"],
                "ontology_name": r["ontology_name"],
                "instance_id": r["instance_id"],
                "display_name": r["display_name"],
                "kind": r["kind"],
                "runtime_module": r["runtime_module"],
                "db_path": r["db_path"],
                "provides": json.loads(r["provides_json"] or "{}"),
                "updated_at": r["updated_at"],
            }
            for r in rows
        ]

    def unregister_worlds(
        self,
        world_uris: Sequence[str] = (),
        *,
        db_paths: Sequence[str] = (),
    ) -> int:
        """Remove deregistered world catalog rows from ``relay_worlds`` (preserving CRL history)."""
        uris = {str(u).strip() for u in world_uris if str(u or "").strip()}
        canon_dbs: set[str] = set()
        for raw_p in db_paths:
            s = str(raw_p or "").strip()
            if not s or ":memory:" in s:
                continue
            clean = s[len("sqlite:///") :] if s.startswith("sqlite:///") else s
            canon_dbs.add(s)
            canon_dbs.add(clean)
            try:
                canon_dbs.add(str(Path(clean).expanduser().resolve()))
                canon_dbs.add(f"sqlite:///{Path(clean).expanduser().resolve()}")
            except Exception:
                pass
        if not uris and not canon_dbs:
            return 0
        removed = 0
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT world_uri, db_path FROM relay_worlds").fetchall()
            to_delete: list[str] = []
            for r in rows:
                wu = str(r["world_uri"] or "")
                dp = str(r["db_path"] or "")
                dp_clean = dp[len("sqlite:///") :] if dp.startswith("sqlite:///") else dp
                dp_resolved = ""
                if dp_clean and ":memory:" not in dp_clean:
                    try:
                        dp_resolved = str(Path(dp_clean).expanduser().resolve())
                    except Exception:
                        dp_resolved = dp_clean
                if wu in uris or (canon_dbs and (dp in canon_dbs or dp_clean in canon_dbs or dp_resolved in canon_dbs)):
                    to_delete.append(wu)
            if to_delete:
                with conn:
                    for wu in to_delete:
                        cur = conn.execute("DELETE FROM relay_worlds WHERE world_uri = ?", (wu,))
                        removed += int(cur.rowcount or 0)
        return removed

    # -- Cross-World Binding Mirror ----------------------------------------
    def upsert_binding(self, binding: WorldBinding) -> None:
        now = _utc_now()
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO relay_bindings (
                        binding_id, host_world_uri, slot_kind, slot_name,
                        bound_world_uri, bound_display_name, bound_kind,
                        required_interface, rls_tags_json, contract_ref,
                        acceptance_mode, status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(binding_id) DO UPDATE SET
                        status=excluded.status,
                        bound_display_name=excluded.bound_display_name,
                        rls_tags_json=excluded.rls_tags_json,
                        contract_ref=excluded.contract_ref,
                        updated_at=excluded.updated_at
                    """,
                    (
                        binding.binding_id,
                        binding.host_world_uri,
                        binding.slot_kind,
                        binding.slot_name,
                        binding.bound_world_uri,
                        binding.bound_display_name,
                        binding.bound_kind,
                        binding.required_interface,
                        json.dumps(binding.rls_tags, ensure_ascii=False, sort_keys=True),
                        binding.contract_ref,
                        binding.acceptance_mode,
                        binding.status,
                        _normalize_utc_iso(binding.created_at, now),
                        _normalize_utc_iso(binding.updated_at, now),
                    ),
                )

    def list_bindings(
        self,
        *,
        host_world_uri: str | None = None,
        bound_world_uri: str | None = None,
        include_revoked: bool = False,
    ) -> list[WorldBinding]:
        clauses: list[str] = []
        args: list[Any] = []
        if host_world_uri:
            clauses.append("host_world_uri = ?")
            args.append(host_world_uri)
        if bound_world_uri:
            clauses.append("bound_world_uri = ?")
            args.append(bound_world_uri)
        if not include_revoked:
            clauses.append("status != 'revoked'")
        sql = "SELECT * FROM relay_bindings"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY created_at DESC"
        with closing(self._connect()) as conn:
            rows = conn.execute(sql, args).fetchall()
        return [
            WorldBinding(
                binding_id=r["binding_id"],
                host_world_uri=r["host_world_uri"],
                slot_kind=r["slot_kind"],
                slot_name=r["slot_name"],
                bound_world_uri=r["bound_world_uri"],
                bound_display_name=r["bound_display_name"],
                bound_kind=r["bound_kind"],
                required_interface=r["required_interface"],
                rls_tags=json.loads(r["rls_tags_json"] or "{}"),
                contract_ref=r["contract_ref"],
                acceptance_mode=r["acceptance_mode"],
                status=r["status"],
                created_at=r["created_at"],
                updated_at=r["updated_at"],
            )
            for r in rows
        ]

    # -- Idempotent 3-Way Service Slot RPC Queue (P0-2) --------------------
    @staticmethod
    def _row_to_msg(r: sqlite3.Row) -> RelayMessageRecord:
        return RelayMessageRecord(
            message_id=r["message_id"],
            idempotency_key=r["idempotency_key"],
            from_world_uri=r["from_world_uri"],
            to_world_uri=r["to_world_uri"],
            interface_name=r["interface_name"],
            operation=r["operation"],
            payload=json.loads(r["payload_json"] or "{}"),
            status=r["status"],
            response=json.loads(r["response_json"] or "{}"),
            error_message=r["error_message"],
            correlation_id=r["correlation_id"],
            signature=r["signature"],
            created_at=r["created_at"],
            updated_at=r["updated_at"],
        )

    def get_message(self, message_id: str) -> RelayMessageRecord | None:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM relay_messages WHERE message_id = ?", (message_id,)).fetchone()
        return self._row_to_msg(row) if row is not None else None

    def send_service_message(
        self,
        *,
        idempotency_key: str,
        from_world_uri: str,
        to_world_uri: str,
        interface_name: str,
        operation: str,
        payload: Mapping[str, Any],
        correlation_id: str = "",
        handler: Callable[[dict[str, Any]], Mapping[str, Any]] | None = None,
    ) -> tuple[RelayMessageRecord, bool]:
        """Enqueue (and optionally deliver) an idempotent Service Slot message.

        Duplicate ``idempotency_key`` ALWAYS returns ``(existing, True)``:
        - If already ``delivered`` or ``definite_reject``/``compensated``, never re-executes handler;
        - If ``unknown_outcome`` or ``pending`` and ``handler`` is supplied, safely retries delivery!
        """
        idem = str(idempotency_key or "").strip()
        if not idem:
            raise GovernanceViolationError("idempotency_key is required for cross-world messages", code="IDEMPOTENCY_KEY_REQUIRED")
        clean_payload = json_safe(dict(payload))
        sig = sign_relay_envelope(self._secret, idempotency_key=idem, payload=clean_payload) if self._secret else ""
        now = _utc_now()
        mid = f"MSG-{uuid.uuid4().hex[:10].upper()}"

        with closing(self._connect()) as conn:
            with conn:
                existing = conn.execute(
                    "SELECT * FROM relay_messages WHERE idempotency_key = ?",
                    (idem,),
                ).fetchone()
                if existing is not None:
                    ex_rec = self._row_to_msg(existing)
                    if handler is not None and ex_rec.status in ("pending", "unknown_outcome"):
                        return self.deliver_message(ex_rec.message_id, handler=handler), True
                    return ex_rec, True
                conn.execute(
                    """
                    INSERT INTO relay_messages (
                        message_id, idempotency_key, from_world_uri, to_world_uri,
                        interface_name, operation, payload_json, status,
                        response_json, error_message, correlation_id, signature,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', '{}', '', ?, ?, ?, ?)
                    """,
                    (
                        mid,
                        idem,
                        from_world_uri,
                        to_world_uri,
                        interface_name,
                        operation,
                        json.dumps(clean_payload, ensure_ascii=False),
                        correlation_id or f"corr_{uuid.uuid4().hex[:8]}",
                        sig,
                        now,
                        now,
                    ),
                )

        if handler is not None:
            rec = self.deliver_message(mid, handler=handler)
            return rec, False

        rec = self.get_message(mid)
        assert rec is not None
        return rec, False

    def verify_message_signature(self, msg: RelayMessageRecord) -> bool:
        if not self._secret:
            return True
        expected = sign_relay_envelope(self._secret, idempotency_key=msg.idempotency_key, payload=msg.payload)
        return hmac.compare_digest(msg.signature, expected)

    def deliver_message(
        self,
        message_id: str,
        *,
        handler: Callable[[dict[str, Any]], Mapping[str, Any]],
    ) -> RelayMessageRecord:
        msg = self.get_message(message_id)
        if msg is None:
            raise GovernanceViolationError(f"Unknown relay message {message_id!r}", code="RELAY_MESSAGE_NOT_FOUND")
        if msg.status in ("delivered", "definite_reject", "compensated"):
            return msg
        if not self.verify_message_signature(msg):
            raise GovernanceViolationError(
                f"HMAC signature verification failed for relay message {message_id!r}",
                code="FEDERATION_INVALID_SIGNATURE",
            )
        try:
            resp = json_safe(dict(handler(msg.payload)))
            status = "delivered"
            err = ""
        except DefiniteRejectError as exc:
            resp = {"reject_code": exc.code}
            status = "definite_reject"
            err = str(exc)
        except Exception as exc:
            # Timeouts / transport / unexpected crashes MUST stay unknown_outcome (NEVER auto-compensate!)
            resp = {}
            status = "unknown_outcome"
            err = f"{type(exc).__name__}: {exc}"
        now = _utc_now()
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    UPDATE relay_messages
                    SET status = ?, response_json = ?, error_message = ?, updated_at = ?
                    WHERE message_id = ?
                    """,
                    (status, json.dumps(resp, ensure_ascii=False), err, now, message_id),
                )
        updated = self.get_message(message_id)
        assert updated is not None
        return updated

    def mark_compensated(self, message_id: str, *, note: str = "") -> RelayMessageRecord:
        """Mark a ``definite_reject`` message compensated — FORBIDDEN on ``unknown_outcome`` / ``delivered`` (P0-2)."""
        cur = self.get_message(message_id)
        if cur is None:
            raise GovernanceViolationError(f"Unknown relay message {message_id!r}", code="RELAY_MESSAGE_NOT_FOUND")
        if cur.status != "definite_reject":
            raise GovernanceViolationError(
                f"Compensation FORBIDDEN for message {message_id!r} in status={cur.status!r}; "
                "only 'definite_reject' may be compensated (retry 'unknown_outcome' with same idempotency_key)",
                code="COMPENSATION_FORBIDDEN_ON_UNKNOWN_OUTCOME",
            )
        now = _utc_now()
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    UPDATE relay_messages
                    SET status = 'compensated', error_message = ?, updated_at = ?
                    WHERE message_id = ?
                    """,
                    (note or cur.error_message or "compensated", now, message_id),
                )
        updated = self.get_message(message_id)
        assert updated is not None
        return updated

    def summarize_messages(
        self,
        limit: int = 20,
        *,
        display_names: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        """Return sanitized cross-world clearing summary & recent flows purely from relay metadata.

        NEVER peeks into any world's private DB and NEVER exposes arbitrary ``payload_json`` fields
        beyond the generic positive clearing scalar ``amount``.
        """
        eff_limit = max(0, int(limit))
        name_map: dict[str, str] = {}
        total_messages = 0
        delivered_count = 0
        in_transit_count = 0
        rejected_count = 0
        settled_clearing_count = 0
        settled_clearing_volume = Decimal("0.00")
        in_transit_clearing_volume = Decimal("0.00")
        flows: list[dict[str, Any]] = []

        with closing(self._connect()) as conn:
            for wr in conn.execute("SELECT world_uri, display_name FROM relay_worlds").fetchall():
                u = str(wr["world_uri"] or "").strip()
                dn = str(wr["display_name"] or "").strip()
                if u and dn:
                    name_map[u] = dn
            for br in conn.execute("SELECT bound_world_uri, bound_display_name FROM relay_bindings").fetchall():
                u = str(br["bound_world_uri"] or "").strip()
                dn = str(br["bound_display_name"] or "").strip()
                if u and dn and u not in name_map:
                    name_map[u] = dn
            if display_names:
                for u, dn in display_names.items():
                    ku = str(u or "").strip()
                    vdn = str(dn or "").strip()
                    if ku and vdn:
                        name_map[ku] = vdn

            rows = conn.execute(
                """
                SELECT message_id, from_world_uri, to_world_uri, interface_name, operation,
                       payload_json, response_json, status, created_at, updated_at
                FROM relay_messages
                ORDER BY updated_at DESC, rowid DESC
                """
            ).fetchall()

        for r in rows:
            total_messages += 1
            st = str(r["status"] or "")
            amt, flow_dir = _parse_clearing_envelope(
                r["payload_json"],
                raw_response_json=r["response_json"],
                operation=str(r["operation"] or ""),
            )
            if st == "delivered":
                delivered_count += 1
                if amt is not None:
                    settled_clearing_count += 1
                    settled_clearing_volume += amt
            elif st in ("pending", "unknown_outcome"):
                in_transit_count += 1
                if amt is not None:
                    in_transit_clearing_volume += amt
            elif st in ("definite_reject", "compensated"):
                rejected_count += 1

            if len(flows) < eff_limit:
                from_u = str(r["from_world_uri"] or "")
                to_u = str(r["to_world_uri"] or "")
                from_disp = name_map.get(from_u) or from_u
                to_disp = name_map.get(to_u) or to_u
                if flow_dir == "pull":
                    payer_u, payee_u = to_u, from_u
                    payer_disp, payee_disp = to_disp, from_disp
                else:
                    payer_u, payee_u = from_u, to_u
                    payer_disp, payee_disp = from_disp, to_disp
                flows.append(
                    {
                        "message_id": str(r["message_id"] or ""),
                        "from_world_uri": from_u,
                        "to_world_uri": to_u,
                        "from_display_name": from_disp,
                        "to_display_name": to_disp,
                        "flow_direction": flow_dir,
                        "payer_world_uri": payer_u,
                        "payee_world_uri": payee_u,
                        "payer_display_name": payer_disp,
                        "payee_display_name": payee_disp,
                        "interface_name": str(r["interface_name"] or ""),
                        "operation": str(r["operation"] or ""),
                        "flow_kind": "clearing" if amt is not None else "collaboration",
                        "status": st,
                        "amount": f"{amt.quantize(Decimal('0.01'))}" if amt is not None else "",
                        "created_at": str(r["created_at"] or ""),
                        "updated_at": str(r["updated_at"] or ""),
                    }
                )

        return {
            "summary": {
                "total_messages": total_messages,
                "delivered_count": delivered_count,
                "in_transit_count": in_transit_count,
                "rejected_count": rejected_count,
                "settled_clearing_count": settled_clearing_count,
                "settled_clearing_volume": f"{settled_clearing_volume.quantize(Decimal('0.01'))}",
                "in_transit_clearing_volume": f"{in_transit_clearing_volume.quantize(Decimal('0.01'))}",
            },
            "flows": flows,
        }

    # -- Inter-World Negotiation Thread Metadata Index ---------------------
    def upsert_counter_thread_summary(
        self,
        *,
        thread_id: str,
        caller_world_uri: str,
        caller_display_name: str,
        target_world_uri: str,
        target_display_name: str,
        public_role: str,
        public_role_label: str = "",
        handler_mode: str = "ai",
        status: str = "OPEN",
        turn_count: int = 0,
        receipts_count: int = 0,
        last_sender_side: str = "",
        last_text_preview: str = "",
        updated_at: str | None = None,
    ) -> dict[str, Any]:
        """Idempotently record sanitized inter-world negotiation metadata (ZERO private ledger peeking)."""
        tid = str(thread_id or "").strip()
        if not tid:
            raise GovernanceViolationError("thread_id is required for counter thread summary", code="COUNTER_THREAD_NOT_FOUND")
        clean_preview = _strip_markdown_preview(last_text_preview, max_len=120)
        now = _normalize_utc_iso(updated_at, _utc_now())
        rec = {
            "thread_id": tid,
            "caller_world_uri": str(caller_world_uri or "").strip(),
            "caller_display_name": str(caller_display_name or "").strip(),
            "target_world_uri": str(target_world_uri or "").strip(),
            "target_display_name": str(target_display_name or "").strip(),
            "public_role": str(public_role or "").strip(),
            "public_role_label": str(public_role_label or public_role or "").strip(),
            "handler_mode": str(handler_mode or "ai").strip(),
            "status": str(status or "OPEN").strip(),
            "turn_count": max(0, int(turn_count)),
            "receipts_count": max(0, int(receipts_count)),
            "last_sender_side": str(last_sender_side or "").strip(),
            "last_text_preview": clean_preview,
            "updated_at": now,
        }
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO relay_counter_threads (
                        thread_id, caller_world_uri, caller_display_name,
                        target_world_uri, target_display_name, public_role,
                        public_role_label, handler_mode, status, turn_count,
                        receipts_count, last_sender_side, last_text_preview, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(thread_id) DO UPDATE SET
                        caller_world_uri=excluded.caller_world_uri,
                        caller_display_name=CASE WHEN excluded.caller_display_name != '' THEN excluded.caller_display_name ELSE relay_counter_threads.caller_display_name END,
                        target_world_uri=excluded.target_world_uri,
                        target_display_name=CASE WHEN excluded.target_display_name != '' THEN excluded.target_display_name ELSE relay_counter_threads.target_display_name END,
                        public_role=excluded.public_role,
                        public_role_label=CASE WHEN excluded.public_role_label != '' THEN excluded.public_role_label ELSE relay_counter_threads.public_role_label END,
                        handler_mode=excluded.handler_mode,
                        status=excluded.status,
                        turn_count=excluded.turn_count,
                        receipts_count=excluded.receipts_count,
                        last_sender_side=excluded.last_sender_side,
                        last_text_preview=excluded.last_text_preview,
                        updated_at=excluded.updated_at
                    """,
                    (
                        rec["thread_id"],
                        rec["caller_world_uri"],
                        rec["caller_display_name"],
                        rec["target_world_uri"],
                        rec["target_display_name"],
                        rec["public_role"],
                        rec["public_role_label"],
                        rec["handler_mode"],
                        rec["status"],
                        rec["turn_count"],
                        rec["receipts_count"],
                        rec["last_sender_side"],
                        rec["last_text_preview"],
                        rec["updated_at"],
                    ),
                )
        return rec

    def list_counter_threads(
        self,
        limit: int = 20,
        *,
        display_names: Mapping[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """List recent inter-world negotiation thread summaries ordered by ``updated_at DESC``."""
        eff_limit = max(0, int(limit))
        if eff_limit == 0:
            return []
        name_map: dict[str, str] = {}
        with closing(self._connect()) as conn:
            for wr in conn.execute("SELECT world_uri, display_name FROM relay_worlds").fetchall():
                u = str(wr["world_uri"] or "").strip()
                dn = str(wr["display_name"] or "").strip()
                if u and dn:
                    name_map[u] = dn
            if display_names:
                for u, dn in display_names.items():
                    ku = str(u or "").strip()
                    vdn = str(dn or "").strip()
                    if ku and vdn:
                        name_map[ku] = vdn
            rows = conn.execute(
                """
                SELECT thread_id, caller_world_uri, caller_display_name,
                       target_world_uri, target_display_name, public_role,
                       public_role_label, handler_mode, status, turn_count,
                       receipts_count, last_sender_side, last_text_preview, updated_at
                FROM relay_counter_threads
                ORDER BY updated_at DESC, rowid DESC
                LIMIT ?
                """,
                (eff_limit,),
            ).fetchall()

        out: list[dict[str, Any]] = []
        for r in rows:
            cu = str(r["caller_world_uri"] or "")
            tu = str(r["target_world_uri"] or "")
            out.append(
                {
                    "thread_id": str(r["thread_id"] or ""),
                    "caller_world_uri": cu,
                    "caller_display_name": str(r["caller_display_name"] or "") or name_map.get(cu) or cu,
                    "target_world_uri": tu,
                    "target_display_name": str(r["target_display_name"] or "") or name_map.get(tu) or tu,
                    "public_role": str(r["public_role"] or ""),
                    "public_role_label": str(r["public_role_label"] or r["public_role"] or ""),
                    "handler_mode": str(r["handler_mode"] or "ai"),
                    "status": str(r["status"] or "OPEN"),
                    "turn_count": int(r["turn_count"] or 0),
                    "receipts_count": int(r["receipts_count"] or 0),
                    "last_sender_side": str(r["last_sender_side"] or ""),
                    "last_text_preview": str(r["last_text_preview"] or ""),
                    "updated_at": str(r["updated_at"] or ""),
                }
            )
        return out

    def pending_messages_for(self, to_world_uri: str) -> list[RelayMessageRecord]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM relay_messages WHERE to_world_uri = ? AND status IN ('pending', 'unknown_outcome') ORDER BY created_at ASC",
                (to_world_uri,),
            ).fetchall()
        return [self._row_to_msg(r) for r in rows]

    # -- Immutable Event Slot Stream (1-to-N Broadcast Topic) --------------
    def publish_event(
        self,
        *,
        topic: str,
        publisher_world_uri: str,
        payload: Mapping[str, Any],
        event_id: str | None = None,
    ) -> RelayEventRecord:
        eid = str(event_id or "").strip() or f"EVT-{uuid.uuid4().hex[:12].upper()}"
        now = _utc_now()
        clean_payload = json_safe(dict(payload))
        with closing(self._connect()) as conn:
            with conn:
                existing = conn.execute("SELECT * FROM relay_events WHERE event_id = ?", (eid,)).fetchone()
                if existing is not None:
                    return RelayEventRecord(
                        seq=int(existing["seq"]),
                        event_id=existing["event_id"],
                        topic=existing["topic"],
                        publisher_world_uri=existing["publisher_world_uri"],
                        payload=json.loads(existing["payload_json"] or "{}"),
                        created_at=existing["created_at"],
                    )
                cur = conn.execute(
                    """
                    INSERT INTO relay_events (event_id, topic, publisher_world_uri, payload_json, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (eid, str(topic).strip(), publisher_world_uri, json.dumps(clean_payload, ensure_ascii=False), now),
                )
                seq = int(cur.lastrowid or 0)
        return RelayEventRecord(
            seq=seq,
            event_id=eid,
            topic=str(topic).strip(),
            publisher_world_uri=publisher_world_uri,
            payload=clean_payload,
            created_at=now,
        )

    def poll_events(
        self,
        *,
        topic: str,
        consumer_world_uri: str,
        limit: int = 100,
        advance_offset: bool = True,
    ) -> list[RelayEventRecord]:
        with closing(self._connect()) as conn:
            with conn:
                off_row = conn.execute(
                    "SELECT last_seq FROM relay_consumer_offsets WHERE consumer_world_uri = ? AND topic = ?",
                    (consumer_world_uri, topic),
                ).fetchone()
                last_seq = int(off_row["last_seq"]) if off_row is not None else 0
                rows = conn.execute(
                    "SELECT * FROM relay_events WHERE topic = ? AND seq > ? ORDER BY seq ASC LIMIT ?",
                    (topic, last_seq, int(limit)),
                ).fetchall()
                events = [
                    RelayEventRecord(
                        seq=int(r["seq"]),
                        event_id=r["event_id"],
                        topic=r["topic"],
                        publisher_world_uri=r["publisher_world_uri"],
                        payload=json.loads(r["payload_json"] or "{}"),
                        created_at=r["created_at"],
                    )
                    for r in rows
                ]
                if advance_offset and events:
                    new_seq = events[-1].seq
                    conn.execute(
                        """
                        INSERT INTO relay_consumer_offsets (consumer_world_uri, topic, last_seq, updated_at)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(consumer_world_uri, topic) DO UPDATE SET
                            last_seq=excluded.last_seq,
                            updated_at=excluded.updated_at
                        """,
                        (consumer_world_uri, topic, new_seq, _utc_now()),
                    )
        return events

    # -- Quiesced Multi-SQLite Paired Sandbox Clone (P0-3) -----------------
    @staticmethod
    def _backup_sqlite(src: Path, dst: Path) -> None:
        dst.parent.mkdir(parents=True, exist_ok=True)
        src_conn = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=10.0)
        try:
            dst_conn = sqlite3.connect(str(dst), timeout=10.0)
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
        finally:
            src_conn.close()

    def clone_to(
        self,
        sandbox_relay_path: str | Path,
        *,
        extra_sqlite_pairs: Sequence[tuple[str | Path, str | Path]] = (),
    ) -> "SQLiteFederationRelay":
        """Take a workspace-quiesced consistent snapshot of the relay + all paired world DBs (P0-3)."""
        dst = Path(sandbox_relay_path).resolve()
        with self.quiesce_lock(exclusive=True):
            self._backup_sqlite(self.db_path, dst)
            # Clear live db_path pointers in the cloned relay so sandbox workers can NEVER touch live DBs (P0-3)
            with closing(sqlite3.connect(str(dst), timeout=10.0)) as conn:
                with conn:
                    conn.execute("UPDATE relay_worlds SET db_path = ''")
            for src_p, dst_p in extra_sqlite_pairs:
                sp = Path(src_p).resolve()
                if sp.exists():
                    self._backup_sqlite(sp, Path(dst_p).resolve())
        return SQLiteFederationRelay(dst, shared_secret=self._secret)


__all__ = [
    "DefiniteRejectError",
    "RelayEventRecord",
    "RelayMessageRecord",
    "SQLiteFederationRelay",
    "sign_relay_envelope",
]
