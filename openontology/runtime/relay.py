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
import sqlite3
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timezone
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
