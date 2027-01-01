"""Peripheral Adapters belonging to Runtime (PSM), shielding external worlds from ontology internals.

Adapters encapsulate everything outside the pure Brain (HTTP, Apache Camel, Spark, Flink,
legacy CRM/ERP, WeChat/Feishu, WorkBuddy, external A2A counterparties) while keeping the
boundary strictly clean:
* Downlink (Brain -> Periphery): Post-Commit push of ``WorkItem`` (zero in-tx network IO, zero polling).
* Uplink (Periphery -> Brain): Strictly via Actor-scoped ``OSDK`` calling governed ``@action``s.
"""

from __future__ import annotations

import inspect
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Literal, Mapping, Protocol, Sequence

from pydantic import BaseModel, TypeAdapter

from ..dsl import Actor, AgentInterfaceSpec, ServiceInterfaceSpec, Value
from ..errors import GovernanceViolationError, NotFoundError, SettlementError
from ..protocols import REACommitmentProposal, SemanticCollapseResult, collapse_rea_proposal
from .engine import OntologyRuntime
from .security import (
    collect_masked_fields,
    collect_sensitive_values,
    fingerprint_secret,
    json_safe,
    normalize_for_shadow,
    redact_masked_data,
    sanitize_error_message,
)


def _serialize_output(val: Any) -> Any:
    if isinstance(val, (Value, BaseModel)):
        return val.model_dump(mode="json")
    return val


def _work_item_rls_tags(runtime: OntologyRuntime, work_item: Mapping[str, Any]) -> dict[str, str]:
    """Extract RLS tag values carried by a WorkItem (rls_scope + subclass rls_tag columns)."""
    tags: dict[str, str] = {}
    raw_scope = work_item.get("rls_scope")
    if isinstance(raw_scope, Mapping):
        for k, v in raw_scope.items():
            if v is not None:
                tags[str(k)] = str(v)
    rls_cols: set[str] = set()
    for cls in runtime.ontology.entities.values():
        if cls.__oo_rls__ and any(base.__name__ == "WorkItem" for base in cls.__mro__):
            rls_cols.update(cls.__oo_rls__)
    for col in rls_cols:
        if col in work_item and work_item[col] is not None:
            tags.setdefault(col, str(work_item[col]))
    return tags


# ---------------------------------------------------------------------------
# 1. Symbolic Peripheral Adapter (binds to ServiceInterface / OpenAPI)
# ---------------------------------------------------------------------------
class HumanInboxAdapter:
    """First-class passive human-in-the-loop Role handler (leaves WorkItems OPEN for M0 human workbench)."""

    def __init__(self, *, role_name: str = "") -> None:
        self.role_name = role_name

    def handle_work_item(self, runtime: OntologyRuntime, work_item: dict[str, Any]) -> None:
        del runtime, work_item
        return None


class ServiceAdapter:
    """Binds a deterministic ``ServiceInterface`` (HelloWorldService, ERP API, RAG, Payment).

    * Validates inputs & outputs against the compiled ``ServiceInterfaceSpec`` Pydantic schemas.
    * Side-effecting operations are push-dispatched Post-Commit from ``WorkItem`` outbox.
    * Pure ``@readonly`` operations can be invoked directly via ``sdk.call_readonly_service``.
    """

    def __init__(
        self,
        impl: Mapping[str, Callable[..., Any]] | Any,
        *,
        on_completed: Callable[[OntologyRuntime, dict[str, Any], Any], None] | None = None,
        on_failed: Callable[[OntologyRuntime, dict[str, Any], Exception], None] | None = None,
        actor_role: str | None = None,
        retryable_exceptions: tuple[type[BaseException], ...] = (ConnectionError, TimeoutError),
        federated_relay_bound: bool = False,
    ) -> None:
        self._impl = impl
        self._on_completed = on_completed
        self._on_failed = on_failed
        self._actor_role = actor_role
        self._retryable_exceptions = tuple(retryable_exceptions)
        self.federated_relay_bound = bool(federated_relay_bound)
        self.spec: ServiceInterfaceSpec | None = None

    def attach_spec(self, spec: ServiceInterfaceSpec) -> None:
        self.spec = spec

    def _resolve_fn(self, operation: str) -> Callable[..., Any]:
        if isinstance(self._impl, Mapping):
            if operation not in self._impl:
                raise KeyError(f"ServiceAdapter missing handler for operation {operation!r}")
            return self._impl[operation]
        fn = getattr(self._impl, operation, None)
        if not callable(fn):
            raise KeyError(f"ServiceAdapter implementation {self._impl!r} has no callable {operation!r}")
        return fn

    def _validate_and_call(self, operation: str, raw_kwargs: Mapping[str, Any]) -> Any:
        fn = self._resolve_fn(operation)
        clean_kwargs = dict(raw_kwargs)
        out_type: Any = Any
        if self.spec is not None and operation in self.spec.operations:
            op_spec = self.spec.operations[operation]
            validated = op_spec.input_model.model_validate(clean_kwargs)
            clean_kwargs = {k: getattr(validated, k) for k in op_spec.input_model.model_fields}
            out_type = op_spec.output_type
        raw_out = fn(**clean_kwargs)
        if out_type is not Any and out_type is not None:
            return TypeAdapter(out_type).validate_python(raw_out)
        return raw_out

    def invoke_readonly(self, operation: str, **kwargs: Any) -> Any:
        """Direct zero-side-effect query for ``@readonly`` ServiceInterface methods."""
        return self._validate_and_call(operation, kwargs)

    def invoke_sync(
        self,
        operation: str,
        raw_kwargs: Mapping[str, Any],
        *,
        idempotency_key: str | None = None,
    ) -> Any:
        """Sync mutating invocation executed outside DB transactions under managed outbox."""
        fn = self._resolve_fn(operation)
        clean_kwargs = dict(raw_kwargs)
        out_type: Any = Any
        if self.spec is not None and operation in self.spec.operations:
            op_spec = self.spec.operations[operation]
            validated = op_spec.input_model.model_validate(clean_kwargs)
            clean_kwargs = {k: getattr(validated, k) for k in op_spec.input_model.model_fields}
            out_type = op_spec.output_type
        if idempotency_key is not None:
            sig = inspect.signature(fn)
            if "idempotency_key" in sig.parameters:
                clean_kwargs["idempotency_key"] = idempotency_key
        raw_out = fn(**clean_kwargs)
        if out_type is not Any and out_type is not None:
            return TypeAdapter(out_type).validate_python(raw_out)
        return raw_out

    def handle_work_item(self, runtime: OntologyRuntime, work_item: dict[str, Any]) -> Any:
        """Push-invoked Post-Commit for side-effecting ``ServiceInterface`` WorkItems."""
        item_id = str(work_item["item_id"])
        svc_name = str(work_item["to_target"])
        operation = str(work_item.get("operation") or "")
        if not operation and self.spec and len(self.spec.operations) == 1:
            operation = next(iter(self.spec.operations))

        rls_tags = _work_item_rls_tags(runtime, work_item)
        sdk = runtime.osdk(
            Actor(
                actor_id=f"adapter:service:{svc_name}",
                role=self._actor_role or svc_name,
                rls_tags=rls_tags,
            )
        )
        if work_item.get("status") == "OPEN":
            sdk.work_items.start(item_id)

        try:
            result = self._validate_and_call(operation, work_item.get("payload") or {})
            result_data = _serialize_output(result)
            result_dict = result_data if isinstance(result_data, dict) else {"value": result_data}
            if self._on_completed is not None:
                self._on_completed(runtime, work_item, result)
            sdk.work_items.complete(
                item_id,
                resolution=f"{svc_name}.{operation} succeeded",
                result_payload=result_dict,
            )
            return result
        except Exception as exc:
            if isinstance(exc, self._retryable_exceptions) or bool(getattr(exc, "retryable", False)):
                raise
            if self._on_failed is not None:
                self._on_failed(runtime, work_item, exc)
            sdk.work_items.reject(
                item_id,
                reason=f"{svc_name}.{operation} failed: {exc}",
                result_payload={"error": type(exc).__name__, "message": str(exc)},
            )
            return None


# ---------------------------------------------------------------------------
# 2. Zero-Overlay Bidirectional Sync Adapter (Legacy CRM / ERP <-> OSDK)
# ---------------------------------------------------------------------------
class AdapterStateStore(Protocol):
    """Persistence interface for adapter-private sync state (strictly outside Brain DB)."""

    def load_crosswalk(self, service_name: str) -> dict[str, str]: ...

    def save_crosswalk_binding(self, service_name: str, external_id: str, ontology_id: str) -> None: ...

    def load_shadows(self, service_name: str) -> dict[str, dict[str, Any]]: ...

    def save_shadow(self, service_name: str, ontology_id: str, shadow: Mapping[str, Any]) -> None: ...


class SQLiteAdapterStateStore:
    """Adapter-private SQLite store for Crosswalk & LastSyncedShadow (never touches Brain DB).

    Lives in ``<ontology>/data/adapters.sqlite3`` (or any caller-specified file path) so
    zero sync/mapping tables ever enter the ontology Brain database (Gate 2).
    """

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _init_schema(self) -> None:
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS adapter_crosswalk (
                        service_name TEXT NOT NULL,
                        external_id TEXT NOT NULL,
                        ontology_id TEXT NOT NULL,
                        PRIMARY KEY (service_name, external_id),
                        UNIQUE (service_name, ontology_id)
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS adapter_last_synced_shadow (
                        service_name TEXT NOT NULL,
                        ontology_id TEXT NOT NULL,
                        shadow_json TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        PRIMARY KEY (service_name, ontology_id)
                    )
                    """
                )

    def load_crosswalk(self, service_name: str) -> dict[str, str]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT external_id, ontology_id FROM adapter_crosswalk WHERE service_name = ?",
                (service_name,),
            ).fetchall()
        return {str(ext_id): str(onto_id) for ext_id, onto_id in rows}

    def save_crosswalk_binding(self, service_name: str, external_id: str, ontology_id: str) -> None:
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO adapter_crosswalk (service_name, external_id, ontology_id)
                    VALUES (?, ?, ?)
                    ON CONFLICT(service_name, external_id) DO UPDATE SET ontology_id = excluded.ontology_id
                    """,
                    (service_name, str(external_id), str(ontology_id)),
                )

    def load_shadows(self, service_name: str) -> dict[str, dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT ontology_id, shadow_json FROM adapter_last_synced_shadow WHERE service_name = ?",
                (service_name,),
            ).fetchall()
        return {str(onto_id): dict(json.loads(shadow_json)) for onto_id, shadow_json in rows}

    def save_shadow(self, service_name: str, ontology_id: str, shadow: Mapping[str, Any]) -> None:
        now = datetime.now(timezone.utc).isoformat()
        payload = json.dumps(json_safe(dict(shadow)), ensure_ascii=False, sort_keys=True)
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO adapter_last_synced_shadow (service_name, ontology_id, shadow_json, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(service_name, ontology_id) DO UPDATE SET
                        shadow_json = excluded.shadow_json,
                        updated_at = excluded.updated_at
                    """,
                    (service_name, str(ontology_id), payload, now),
                )


class CrosswalkTable:
    """Adapter-private external_id <-> ontology_id mapping (never enters Brain DB)."""

    def __init__(self, *, on_bind: Callable[[str, str], None] | None = None) -> None:
        self._ext_to_onto: dict[str, str] = {}
        self._onto_to_ext: dict[str, str] = {}
        self._on_bind = on_bind

    def hydrate(self, mapping: Mapping[str, str]) -> None:
        """Populate in-memory maps from persisted store without re-triggering on_bind."""
        for ext_id, onto_id in mapping.items():
            self._ext_to_onto[str(ext_id)] = str(onto_id)
            self._onto_to_ext[str(onto_id)] = str(ext_id)

    def bind(self, external_id: str, ontology_id: str) -> None:
        ext_s = str(external_id)
        onto_s = str(ontology_id)
        self._ext_to_onto[ext_s] = onto_s
        self._onto_to_ext[onto_s] = ext_s
        if self._on_bind is not None:
            self._on_bind(ext_s, onto_s)

    def peek_ontology_id(self, external_id: str, *, prefix: str = "") -> tuple[str, bool]:
        """Compute candidate ontology_id without persisting until uplink validation commits."""
        key = str(external_id)
        if key in self._ext_to_onto:
            return self._ext_to_onto[key], True
        return (f"{prefix}{key}" if prefix else key), False

    def to_ontology_id(self, external_id: str, *, prefix: str = "", create_if_missing: bool = False) -> str | None:
        key = str(external_id)
        if key not in self._ext_to_onto:
            if not create_if_missing:
                return None
            self.bind(key, f"{prefix}{key}" if prefix else key)
        return self._ext_to_onto[key]

    def to_external_id(self, ontology_id: str) -> str:
        return self._onto_to_ext[str(ontology_id)]


@dataclass(frozen=True)
class BidirectionalSyncReport:
    pushed_to_brain: int
    skipped_echo_or_unchanged: int
    deltas: dict[str, dict[str, Any]]
    failed_rows: tuple[dict[str, Any], ...] = ()

    @property
    def dead_lettered(self) -> int:
        return len(self.failed_rows)


@dataclass(frozen=True)
class TimeoutReconciliation:
    ontology_id: str
    physical_already_matched: bool
    observed_state: dict[str, Any] | None
    recommended_action: str  # "CONFIRM_COMMITTED" | "SAFE_TO_RETRY" | "MANUAL_RECONCILE"


class BidirectionalSyncAdapter:
    """Zero-overlay bidirectional sync between a heterogeneous external CRM/ERP and Brain.

    Lives strictly outside the ontology kernel:
    * ``CrosswalkTable``      -- maps external IDs to ontology IDs
    * ``LastSyncedShadow``    -- suppresses echo ping-pong loops & computes minimal field diffs
    * Uplink (CRM -> Brain)   -- calls a governed ``@action`` strictly through ``OSDK``
    * Downlink (Brain -> CRM) -- push-triggered by ``WorkItem`` outbox with CAS conflict detection
                                 and Observe-Before-Retry timeout reconciliation
    """

    def __init__(
        self,
        *,
        service_name: str,
        id_prefix: str,
        ext_to_onto_transform: Callable[[Mapping[str, Any]], dict[str, Any]],
        onto_to_ext_transform: Callable[[Mapping[str, Any]], dict[str, Any]],
        read_external: Callable[[str], dict[str, Any] | None],
        write_external: Callable[[str, dict[str, Any]], None],
        uplink_action: str = "",
        pk_param_name: str = "",
        actor: Actor,
        state_store: AdapterStateStore | None = None,
        payload_mode: Literal["auto", "delta", "full"] = "auto",
        readonly_handlers: Mapping[str, Callable[..., Any]] | None = None,
        sensitive_external_fields: Sequence[str] = (),
        create_action: str | None = None,
        update_action: str | None = None,
    ) -> None:
        if not uplink_action and not (create_action or update_action):
            raise ValueError("BidirectionalSyncAdapter requires uplink_action or create_action/update_action")
        self.service_name = service_name
        self.id_prefix = id_prefix
        self._ext_to_onto = ext_to_onto_transform
        self._onto_to_ext = onto_to_ext_transform
        self._read_external = read_external
        self._write_external = write_external
        self._uplink_action = uplink_action
        self._create_action = create_action or uplink_action
        self._update_action = update_action or uplink_action
        self._pk_param_name = pk_param_name
        self._actor = actor
        self._state_store = state_store
        self._payload_mode = payload_mode
        self._readonly_handlers: dict[str, Callable[..., Any]] = dict(readonly_handlers or {})
        self._sensitive_external_fields: set[str] = {str(k).lower() for k in sensitive_external_fields}
        on_bind = (
            (lambda ext_id, onto_id: state_store.save_crosswalk_binding(service_name, ext_id, onto_id))
            if state_store is not None
            else None
        )
        self.crosswalk = CrosswalkTable(on_bind=on_bind)
        self.last_synced_shadow: dict[str, dict[str, Any]] = {}
        self.dead_letters: list[dict[str, Any]] = []
        if state_store is not None:
            self.crosswalk.hydrate(state_store.load_crosswalk(service_name))
            self.last_synced_shadow.update(state_store.load_shadows(service_name))
        self.spec: ServiceInterfaceSpec | None = None
        self._known_masked_fields: set[str] = set()

    def _encode_shadow(self, mapped: Mapping[str, Any], masked_fields: set[str]) -> dict[str, Any]:
        """Encode shadow snapshot: hash masked fields (zero plaintext on disk) & normalize Decimal/date."""
        encoded: dict[str, Any] = {}
        for k, v in mapped.items():
            if k in masked_fields:
                encoded[k] = fingerprint_secret(v)
            else:
                encoded[k] = normalize_for_shadow(v)
        return encoded

    def _update_shadow(
        self,
        ontology_id: str,
        shadow: Mapping[str, Any],
        *,
        masked_fields: set[str] | None = None,
    ) -> None:
        mset = masked_fields if masked_fields is not None else self._known_masked_fields
        clean = self._encode_shadow(shadow, mset)
        self.last_synced_shadow[ontology_id] = clean
        if self._state_store is not None:
            self._state_store.save_shadow(self.service_name, ontology_id, clean)

    def attach_spec(self, spec: ServiceInterfaceSpec) -> None:
        self.spec = spec

    def invoke_readonly(self, operation: str, **kwargs: Any) -> Any:
        """Support ``@op(readonly=True)`` queries declared on the same external ServiceInterface."""
        fn = self._readonly_handlers.get(operation)
        if fn is None:
            raise NotFoundError(
                f"BidirectionalSyncAdapter {self.service_name!r} has no readonly_handler for {operation!r}",
                code="UNKNOWN_OPERATION",
            )
        return fn(**kwargs)

    def invoke_sync(
        self,
        operation: str,
        raw_kwargs: Mapping[str, Any],
        *,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Support v4 ``invoke_external`` and ``ServiceOutbox`` downlink writes cleanly."""
        del operation, idempotency_key
        payload = dict(raw_kwargs or {})
        if self._pk_param_name not in payload:
            raise GovernanceViolationError(
                f"BidirectionalSyncAdapter.invoke_sync requires {self._pk_param_name!r} in payload",
                code="INVALID_PARAMS",
            )
        onto_id = str(payload[self._pk_param_name])
        expected_before = dict(payload.get("expected_before") or {})
        if isinstance(payload.get("changes"), Mapping):
            changes = dict(payload["changes"])
        else:
            changes = {
                k: v for k, v in payload.items() if k not in (self._pk_param_name, "expected_before")
            }
        ext_id = self.crosswalk.to_external_id(onto_id)
        if expected_before:
            current_ext = self._read_external(ext_id)
            if current_ext is not None:
                current_onto = self._ext_to_onto(current_ext)
                for k, exp_val in expected_before.items():
                    if normalize_for_shadow(current_onto.get(k)) != normalize_for_shadow(exp_val):
                        raise SettlementError(
                            f"CAS conflict on {onto_id}.{k}: expected={exp_val!r}, "
                            f"external_now={current_onto.get(k)!r}",
                            code="CAS_CONFLICT",
                        )
        ext_patch = self._onto_to_ext(changes)
        self._write_external(ext_id, ext_patch)
        observed_ext = self._read_external(ext_id)
        if observed_ext is None:
            raise SettlementError(f"External record {ext_id} disappeared on read-back", code="READBACK_MISSING")
        observed_onto = self._ext_to_onto(observed_ext)
        for k, v in changes.items():
            if normalize_for_shadow(observed_onto.get(k)) != normalize_for_shadow(v):
                raise SettlementError(
                    f"Read-back mismatch on {onto_id}.{k}: expected={v!r}, observed={observed_onto.get(k)!r}",
                    code="READBACK_MISMATCH",
                )
        prev_shadow = dict(self.last_synced_shadow.get(onto_id, {}))
        encoded_obs = self._encode_shadow(observed_onto, self._known_masked_fields)
        prev_shadow.update(encoded_obs)
        self.last_synced_shadow[onto_id] = prev_shadow
        if self._state_store is not None:
            self._state_store.save_shadow(self.service_name, onto_id, prev_shadow)
        redacted_changes = redact_masked_data(
            json_safe(changes),
            masked_keys=self._known_masked_fields,
            match_sensitive_tokens=True,
        )
        return {"external_id": ext_id, "synced": redacted_changes}

    # -- Uplink (External CRM/ERP -> Brain via OSDK @action) ---------------
    def sync_from_external(
        self,
        runtime: OntologyRuntime,
        external_rows: Sequence[Mapping[str, Any]],
        *,
        external_id_field: str,
        isolate_errors: bool = True,
    ) -> BidirectionalSyncReport:
        sdk = runtime.osdk(self._actor)
        pushed = 0
        skipped = 0
        deltas: dict[str, dict[str, Any]] = {}
        failed_rows: list[dict[str, Any]] = []

        _, all_masked = collect_masked_fields(runtime.ontology)
        self._known_masked_fields = set(all_masked)

        # Probe onto_to_ext_transform to discover external column names corresponding to masked ontology fields
        inferred_ext_sensitive: set[str] = set(self._sensitive_external_fields)
        for mkey in all_masked:
            inferred_ext_sensitive.add(mkey.lower())
            try:
                probe_out = self._onto_to_ext({mkey: "__OO_MASK_PROBE__"})
                if isinstance(probe_out, Mapping):
                    for ek in probe_out.keys():
                        inferred_ext_sensitive.add(str(ek).lower())
            except Exception:
                pass

        def _redact_external_row(raw_row: Mapping[str, Any], mapped_row: Mapping[str, Any] | None = None) -> dict[str, Any]:
            masked_vals = collect_sensitive_values(raw_row, inferred_ext_sensitive)
            if isinstance(mapped_row, Mapping):
                masked_vals |= collect_sensitive_values(mapped_row, all_masked)
            return redact_masked_data(
                json_safe(dict(raw_row)),
                masked_keys=inferred_ext_sensitive | all_masked,
                sensitive_values=masked_vals,
                match_sensitive_tokens=True,
            )

        def _required_and_accepted(action_name: str) -> tuple[set[str], set[str]]:
            aspec_local = runtime.ontology.actions.get(action_name)
            if aspec_local is None:
                return set(), set()
            fields = aspec_local.params_model.model_fields
            return (
                {pname for pname, finfo in fields.items() if finfo.is_required()},
                set(fields.keys()),
            )

        create_req, create_accepted = _required_and_accepted(self._create_action)
        update_req, update_accepted = _required_and_accepted(self._update_action)

        for row in external_rows:
            raw_ext = row.get(external_id_field)
            ext_id = str(raw_ext).strip() if raw_ext is not None else ""
            if not ext_id:
                try:
                    _probe_mapped = self._ext_to_onto(row)
                except Exception:
                    _probe_mapped = None
                err_entry = {
                    "external_id": "",
                    "ontology_id": "",
                    "error_code": "EMPTY_EXTERNAL_ID",
                    "error_message": f"External row missing non-empty {external_id_field!r}",
                    "row": _redact_external_row(row, _probe_mapped),
                }
                if not isolate_errors:
                    raise ValueError(err_entry["error_message"])
                failed_rows.append(err_entry)
                self.dead_letters.append(err_entry)
                continue

            onto_id, already_bound = self.crosswalk.peek_ontology_id(ext_id, prefix=self.id_prefix)
            mapped: dict[str, Any] | None = None
            try:
                mapped = self._ext_to_onto(row)
                encoded_now = self._encode_shadow(mapped, all_masked)
                prev = self.last_synced_shadow.get(onto_id)
                if prev is None:
                    delta = dict(mapped)
                else:
                    delta = {}
                    for k, v in mapped.items():
                        prev_val = prev.get(k)
                        cur_encoded = encoded_now.get(k)
                        # Support legacy pre-upgrade plaintext shadows seamlessly on first comparison
                        if k in all_masked and prev_val is not None and not str(prev_val).startswith("sha256:"):
                            prev_cmp = fingerprint_secret(prev_val)
                        else:
                            prev_cmp = normalize_for_shadow(prev_val) if k not in all_masked else prev_val
                        if prev_cmp != cur_encoded:
                            delta[k] = v
                if prev is not None and not delta:
                    skipped += 1
                    continue

                # If crosswalk has no binding yet, check whether the candidate onto_id already exists in Brain
                # so we gracefully update instead of hitting DUPLICATE_KEY when crosswalk was rebuilt or pre-seeded.
                effective_bound = already_bound
                update_aspec = runtime.ontology.actions.get(self._update_action)
                create_aspec = runtime.ontology.actions.get(self._create_action)
                inferred_ecls = (
                    (update_aspec.entity_cls if update_aspec is not None else None)
                    or (create_aspec.entity_cls if create_aspec is not None else None)
                )
                if inferred_ecls is None and self._pk_param_name:
                    for _e in runtime.ontology.entities.values():
                        if _e.__oo_pk__ == self._pk_param_name:
                            inferred_ecls = _e
                            break
                if (
                    not effective_bound
                    and self._update_action != self._create_action
                    and inferred_ecls is not None
                    and onto_id
                ):
                    try:
                        if sdk.objects(inferred_ecls).get(onto_id) is not None:
                            effective_bound = True
                    except Exception:
                        pass

                target_action = self._update_action if effective_bound else self._create_action
                req_fields = update_req if effective_bound else create_req
                accepted_fields = update_accepted if effective_bound else create_accepted

                if self._payload_mode == "full" or (not effective_bound and self._create_action != self._update_action):
                    call_payload = dict(mapped)
                elif self._payload_mode == "auto":
                    call_payload = dict(delta)
                    for req_k in req_fields:
                        if req_k != self._pk_param_name and req_k not in call_payload and req_k in mapped:
                            call_payload[req_k] = mapped[req_k]
                else:
                    call_payload = dict(delta)

                if accepted_fields:
                    call_payload = {k: v for k, v in call_payload.items() if k in accepted_fields}

                invoke_kwargs = dict(call_payload)
                if (
                    self._pk_param_name
                    and self._pk_param_name not in invoke_kwargs
                    and (not accepted_fields or self._pk_param_name in accepted_fields)
                ):
                    invoke_kwargs[self._pk_param_name] = onto_id

                # Strictly invoke governed @action through OSDK BEFORE persisting crosswalk binding!
                res = sdk.actions.invoke(target_action, **invoke_kwargs)
                bound_onto_id = str(invoke_kwargs[self._pk_param_name]) if (self._pk_param_name and self._pk_param_name in invoke_kwargs) else onto_id
                bound_entity_type = inferred_ecls.__name__ if inferred_ecls is not None else ""
                if not effective_bound and (self._pk_param_name not in invoke_kwargs):
                    # Prefer exact entity_id from CREATE diff (handles auto_generate=True PKs with None/opaque return values)
                    created_diff = next(
                        (
                            d
                            for d in (res.diff or ())
                            if d.op == "CREATE"
                            and (not bound_entity_type or d.entity_type == bound_entity_type)
                            and d.entity_id
                        ),
                        None,
                    )
                    if created_diff is None:
                        created_diff = next((d for d in (res.diff or ()) if d.op == "CREATE" and d.entity_id), None)
                    if created_diff is not None:
                        bound_onto_id = str(created_diff.entity_id)
                        bound_entity_type = str(created_diff.entity_type)
                    else:
                        rv = res.return_value
                        if isinstance(rv, str) and rv.strip():
                            bound_onto_id = rv.strip()
                        elif isinstance(rv, Mapping) and self._pk_param_name and rv.get(self._pk_param_name):
                            bound_onto_id = str(rv[self._pk_param_name])
                elif not bound_entity_type and res.diff:
                    bound_entity_type = str(res.diff[0].entity_type)
                if not already_bound:
                    self.crosswalk.bind(ext_id, bound_onto_id)
                if bound_entity_type:
                    from .sync_rules import upsert_master_sync_link

                    ent_cls_rls = runtime.ontology.entities.get(bound_entity_type)
                    link_rls: dict[str, Any] = {}
                    if ent_cls_rls is not None and ent_cls_rls.__oo_rls__:
                        for rf in ent_cls_rls.__oo_rls__:
                            if rf in mapped and mapped[rf] not in (None, ""):
                                link_rls[rf] = str(mapped[rf])
                    upsert_master_sync_link(
                        runtime,
                        target=self.service_name,
                        entity_type=bound_entity_type,
                        entity_id=bound_onto_id,
                        external_id=ext_id,
                        rls_tags=link_rls,
                    )
                self._update_shadow(bound_onto_id, mapped, masked_fields=all_masked)
                deltas[bound_onto_id] = {k: ("***" if k in all_masked else json_safe(v)) for k, v in delta.items()}
                pushed += 1
            except Exception as exc:
                if not isolate_errors:
                    raise
                sens_vals = collect_sensitive_values(row, inferred_ext_sensitive)
                if isinstance(mapped, Mapping):
                    sens_vals |= collect_sensitive_values(mapped, all_masked)
                dl_entry = {
                    "external_id": ext_id,
                    "ontology_id": onto_id,
                    "error_code": str(getattr(exc, "code", type(exc).__name__)),
                    "error_message": sanitize_error_message(str(exc), sensitive_values=sens_vals),
                    "row": _redact_external_row(row, mapped),
                }
                failed_rows.append(dl_entry)
                self.dead_letters.append(dl_entry)

        return BidirectionalSyncReport(
            pushed_to_brain=pushed,
            skipped_echo_or_unchanged=skipped,
            deltas=deltas,
            failed_rows=tuple(failed_rows),
        )

    # -- Downlink (Brain WorkItem -> External CRM/ERP with CAS + Echo Suppression) --
    def handle_work_item(self, runtime: OntologyRuntime, work_item: dict[str, Any]) -> None:
        item_id = str(work_item["item_id"])
        payload = dict(work_item.get("payload") or {})
        onto_id = str(payload[self._pk_param_name])
        changes: dict[str, Any] = dict(payload.get("changes") or {})
        expected_before: dict[str, Any] = dict(payload.get("expected_before") or {})

        _, all_masked = collect_masked_fields(runtime.ontology)
        self._known_masked_fields = set(all_masked)

        wi_sdk = runtime.osdk(
            Actor(
                actor_id=f"adapter:service:{self.service_name}",
                role=self.service_name,
                rls_tags=dict(self._actor.rls_tags),
                unmasked=True,
            )
        )
        if work_item.get("status") == "OPEN":
            wi_sdk.work_items.start(item_id)

        try:
            ext_id = self.crosswalk.to_external_id(onto_id)
            # CAS optimistic conflict check: verify external CRM hasn't diverged since Brain read it
            if expected_before:
                current_ext = self._read_external(ext_id)
                if current_ext is not None:
                    current_onto = self._ext_to_onto(current_ext)
                    for k, exp_val in expected_before.items():
                        if normalize_for_shadow(current_onto.get(k)) != normalize_for_shadow(exp_val):
                            raise SettlementError(
                                f"CAS conflict on {onto_id}.{k}: expected={exp_val!r}, "
                                f"external_now={current_onto.get(k)!r}",
                                code="CAS_CONFLICT",
                            )

            ext_patch = self._onto_to_ext(changes)
            self._write_external(ext_id, ext_patch)

            # Independent read-back verification
            observed_ext = self._read_external(ext_id)
            if observed_ext is None:
                raise SettlementError(f"External record {ext_id} disappeared on read-back", code="READBACK_MISSING")
            observed_onto = self._ext_to_onto(observed_ext)
            for k, v in changes.items():
                if normalize_for_shadow(observed_onto.get(k)) != normalize_for_shadow(v):
                    raise SettlementError(
                        f"Read-back mismatch on {onto_id}.{k}: expected={v!r}, observed={observed_onto.get(k)!r}",
                        code="READBACK_MISMATCH",
                    )

            # Echo suppression: update shadow (hashed for masked fields, normalized for Decimal/date)
            prev_shadow = dict(self.last_synced_shadow.get(onto_id, {}))
            prev_shadow.update(self._encode_shadow(observed_onto, all_masked))
            self.last_synced_shadow[onto_id] = prev_shadow
            if self._state_store is not None:
                self._state_store.save_shadow(self.service_name, onto_id, prev_shadow)

            redacted_changes = redact_masked_data(
                json_safe(changes),
                masked_keys=all_masked,
                match_sensitive_tokens=True,
            )
            wi_sdk.work_items.complete(
                item_id,
                resolution=f"Synced {onto_id} -> external:{ext_id}",
                result_payload={"external_id": ext_id, "synced": redacted_changes},
            )
        except (TimeoutError, ConnectionError):
            # Transient network/timeout errors must propagate for retry/reconciliation instead of permanent REJECTED
            raise
        except Exception as exc:
            sens_vals = collect_sensitive_values(changes, all_masked) | collect_sensitive_values(payload, all_masked)
            wi_sdk.work_items.reject(
                item_id,
                reason=sanitize_error_message(str(exc), sensitive_values=sens_vals),
                result_payload={"error_code": getattr(exc, "code", type(exc).__name__)},
            )

    def reconcile_after_timeout(
        self,
        ontology_id: str,
        *,
        expected_before: Mapping[str, Any],
        expected_after: Mapping[str, Any],
    ) -> TimeoutReconciliation:
        """Observe-Before-Retry completely encapsulated inside the adapter."""
        ext_id = self.crosswalk.to_external_id(ontology_id)
        observed_ext = self._read_external(ext_id)
        if observed_ext is None:
            return TimeoutReconciliation(ontology_id, False, None, "SAFE_TO_RETRY")
        observed_onto = self._ext_to_onto(observed_ext)
        if all(observed_onto.get(k) == v for k, v in expected_after.items()):
            return TimeoutReconciliation(ontology_id, True, observed_onto, "CONFIRM_COMMITTED")
        if all(observed_onto.get(k) == v for k, v in expected_before.items()):
            return TimeoutReconciliation(ontology_id, False, observed_onto, "SAFE_TO_RETRY")
        return TimeoutReconciliation(ontology_id, False, observed_onto, "MANUAL_RECONCILE")


# ---------------------------------------------------------------------------
# 3. Unified Connectionist Peripheral Adapter: AgentAdapter (trust-agnostic)
#    Unifies external Agents, human channels (Feishu/mobile), and counterparties
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class AgentRequest:
    """Ontology-oblivious weak-coupling request dispatched to any external ``AgentInterface``."""

    request_id: str
    agent_name: str
    skill: str
    instruction: str
    payload: dict[str, Any]
    protocol: str = "a2a/v1"


@dataclass(frozen=True)
class AgentResult:
    """Structured outcome returned by an external ``AgentInterface``."""

    ok: bool
    message: str = ""
    payload: dict[str, Any] = field(default_factory=dict)


class AgentAdapter:
    """Unified adapter binding any external ``AgentInterface`` (zero ontology internals leaked).

    Supports:
    * Immediate execution via ``handler(AgentRequest) -> AgentResult``
    * Async human/channel execution (``handler=None`` -> queued in ``pending_requests`` + ``submit_async_result``)
    * Pure read-only consultation via ``readonly_handler(skill_name, **kwargs)``
    """

    trust: str | None = None

    def __init__(
        self,
        handler: Callable[[AgentRequest], AgentResult] | None = None,
        *,
        channel: str = "a2a/v1",
        readonly_handler: Callable[..., Any] | None = None,
    ) -> None:
        self._handler = handler
        self._readonly_handler = readonly_handler
        self.channel = channel
        self.spec: AgentInterfaceSpec | None = None
        self.pending_requests: list[AgentRequest] = []
        self.delivered_requests: list[AgentRequest] = []

    @staticmethod
    def _clean_payload(raw: Mapping[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in raw.items() if not (str(k).startswith("_") or str(k).startswith("internal_"))}

    def attach_spec(self, spec: AgentInterfaceSpec) -> None:
        self.spec = spec

    def invoke_readonly(self, skill_name: str, **kwargs: Any) -> Any:
        if self._readonly_handler is None:
            raise GovernanceViolationError(
                f"AgentAdapter has no readonly_handler configured for skill {skill_name!r}",
                code="READONLY_HANDLER_MISSING",
            )
        return self._readonly_handler(skill_name, **self._clean_payload(kwargs))

    def invoke_sync(
        self,
        skill_name: str,
        payload: Mapping[str, Any],
        *,
        idempotency_key: str | None = None,
    ) -> AgentResult:
        if self._handler is None:
            raise GovernanceViolationError(
                f"AgentAdapter has no sync handler for skill {skill_name!r}",
                code="SYNC_EXECUTOR_MISSING",
            )
        agent_name = self.spec.name if self.spec else "agent"
        clean = self._clean_payload(payload)
        req = AgentRequest(
            request_id=idempotency_key or f"sync:{agent_name}:{skill_name}",
            agent_name=agent_name,
            skill=skill_name,
            instruction=str(clean.get("summary") or clean.get("instruction") or clean.get("proposal") or skill_name),
            payload=clean,
            protocol=self.spec.protocol if self.spec else self.channel,
        )
        self.delivered_requests.append(req)
        return self._handler(req)

    def handle_work_item(self, runtime: OntologyRuntime, work_item: dict[str, Any]) -> AgentRequest:
        item_id = str(work_item["item_id"])
        agent_name = str(work_item["to_target"])
        req = AgentRequest(
            request_id=item_id,
            agent_name=agent_name,
            skill=str(work_item.get("operation") or ""),
            instruction=str(work_item.get("summary") or ""),
            payload=self._clean_payload(work_item.get("payload") or {}),
            protocol=self.spec.protocol if self.spec else self.channel,
        )
        self.delivered_requests.append(req)

        if self._handler is None:
            self.pending_requests.append(req)
            return req

        rls_tags = _work_item_rls_tags(runtime, work_item)
        sdk = runtime.osdk(Actor(actor_id=f"agent_ext:{agent_name}", role=agent_name, rls_tags=rls_tags))
        if work_item.get("status") == "OPEN":
            sdk.work_items.start(item_id)
        res = self._handler(req)
        if res.ok:
            sdk.work_items.complete(
                item_id,
                resolution=res.message or "Completed",
                result_payload=dict(res.payload),
            )
        else:
            sdk.work_items.reject(
                item_id,
                reason=res.message or "Rejected",
                result_payload=dict(res.payload),
            )
        return req

    def submit_async_result(
        self,
        runtime: OntologyRuntime,
        *,
        request_id: str,
        responder_id: str,
        ok: bool,
        message: str = "",
        payload: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Complete or reject a pending async external agent/human request."""
        agent_name = self.spec.name if self.spec else "agent"
        rls_tags = runtime._work_item_rls_scope(request_id)
        sdk = runtime.osdk(Actor(actor_id=f"ext:{responder_id}", role=agent_name, rls_tags=rls_tags))
        self.pending_requests = [r for r in self.pending_requests if r.request_id != request_id]
        if ok:
            res = sdk.work_items.complete(
                request_id,
                resolution=message or "Completed",
                result_payload=dict(payload or {}),
            )
        else:
            res = sdk.work_items.reject(
                request_id,
                reason=message or "Rejected",
                result_payload=dict(payload or {}),
            )
        return res.model_dump(mode="json")


# ---------------------------------------------------------------------------
# 3A. Legacy Connectionist Peripheral Adapter A: OrganAdapter (trust="organ")
#    Covers controlled body organs: coding WorkBuddy, internal Feishu/WeChat humans
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class OrganCommand:
    """Ontology-oblivious command dispatched to a controlled body organ."""

    command_id: str
    organ_name: str
    skill: str
    instruction: str
    context: dict[str, Any]


@dataclass(frozen=True)
class OrganArtifact:
    """Execution output returned by an ontology-oblivious organ."""

    ok: bool
    summary: str
    artifacts: dict[str, Any]


class OrganAdapter:
    """Binds a controlled ``AgentInterface(trust='organ')`` (e.g., coding WorkBuddy, Feishu human).

    * Never passes OSDK or internal ontology schemas to the organ.
    * Supports both immediate autonomous organs (callback executes immediately on push)
      and async human channels (stores pending commands/cards until human responds).
    """

    trust = "organ"

    def __init__(
        self,
        executor: Callable[[OrganCommand], OrganArtifact] | None = None,
        *,
        channel: str = "a2a",
        readonly_handler: Callable[..., Any] | None = None,
    ) -> None:
        self._executor = executor
        self._readonly_handler = readonly_handler
        self.channel = channel
        self.spec: AgentInterfaceSpec | None = None
        self.pending_commands: list[OrganCommand] = []
        self.delivered_commands: list[OrganCommand] = []

    def invoke_readonly(self, skill_name: str, **kwargs: Any) -> Any:
        """Pure read-only consultation against a controlled organ (zero WorkItem)."""
        if self._readonly_handler is None:
            raise GovernanceViolationError(
                f"OrganAdapter has no readonly_handler configured for skill {skill_name!r}",
                code="READONLY_HANDLER_MISSING",
            )
        return self._readonly_handler(skill_name, **kwargs)

    def invoke_sync(
        self,
        skill_name: str,
        payload: Mapping[str, Any],
        *,
        idempotency_key: str | None = None,
    ) -> OrganArtifact:
        """Managed sync execution against an immediate organ executor."""
        if self._executor is None:
            raise GovernanceViolationError(
                f"OrganAdapter has no sync executor for skill {skill_name!r}",
                code="SYNC_EXECUTOR_MISSING",
            )
        organ_name = self.spec.name if self.spec else "organ"
        cmd = OrganCommand(
            command_id=idempotency_key or f"sync:{organ_name}:{skill_name}",
            organ_name=organ_name,
            skill=skill_name,
            instruction=str(payload.get("summary") or payload.get("instruction") or skill_name),
            context={k: v for k, v in payload.items() if not str(k).startswith("_")},
        )
        self.delivered_commands.append(cmd)
        return self._executor(cmd)

    def attach_spec(self, spec: AgentInterfaceSpec) -> None:
        if spec.trust != "organ":
            raise GovernanceViolationError(
                f"OrganAdapter cannot bind counterparty AgentInterface {spec.name!r}",
                code="TRUST_BOUNDARY_MISMATCH",
            )
        self.spec = spec

    def handle_work_item(self, runtime: OntologyRuntime, work_item: dict[str, Any]) -> OrganCommand:
        item_id = str(work_item["item_id"])
        organ_name = str(work_item["to_target"])
        # Strip all internal ontology metadata (_entity_type, internal_*, etc.)
        raw_ctx = dict(work_item.get("payload") or {})
        clean_ctx = {k: v for k, v in raw_ctx.items() if not (str(k).startswith("_") or str(k).startswith("internal_"))}
        cmd = OrganCommand(
            command_id=item_id,
            organ_name=organ_name,
            skill=str(work_item.get("operation") or ""),
            instruction=str(work_item.get("summary") or ""),
            context=clean_ctx,
        )
        self.delivered_commands.append(cmd)

        if self._executor is None:
            # Async human channel (e.g., Feishu card pushed; awaiting human response)
            self.pending_commands.append(cmd)
            return cmd

        rls_tags = _work_item_rls_tags(runtime, work_item)
        sdk = runtime.osdk(Actor(actor_id=f"organ:{organ_name}", role=organ_name, rls_tags=rls_tags))
        if work_item.get("status") == "OPEN":
            sdk.work_items.start(item_id)
        artifact = self._executor(cmd)
        if artifact.ok:
            sdk.work_items.complete(
                item_id,
                resolution=artifact.summary,
                result_payload=dict(artifact.artifacts),
            )
        else:
            sdk.work_items.reject(
                item_id,
                reason=artifact.summary,
                result_payload=dict(artifact.artifacts),
            )
        return cmd

    def submit_async_result(
        self,
        runtime: OntologyRuntime,
        *,
        command_id: str,
        responder_id: str,
        approved: bool,
        summary: str = "",
        artifacts: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Complete an async human/organ command (e.g. Feishu Approve/Reject click)."""
        organ_name = self.spec.name if self.spec else "organ"
        rls_tags = runtime._work_item_rls_scope(command_id)
        sdk = runtime.osdk(Actor(actor_id=f"human:{responder_id}", role=organ_name, rls_tags=rls_tags))
        self.pending_commands = [c for c in self.pending_commands if c.command_id != command_id]
        if approved:
            res = sdk.work_items.complete(
                command_id,
                resolution=summary or "Approved",
                result_payload=dict(artifacts or {}),
            )
        else:
            res = sdk.work_items.reject(
                command_id,
                reason=summary or "Rejected",
                result_payload=dict(artifacts or {}),
            )
        return res.model_dump(mode="json")


# ---------------------------------------------------------------------------
# 4. Connectionist Peripheral Adapter B: CounterpartyAdapter (trust="counterparty")
#    Covers independent external companies / suppliers / counterparties (zero-trust REA/A2A)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class CounterpartyEnvelope:
    """Zero-trust inter-organization REA/A2A envelope (zero private fields or internal actions)."""

    protocol: str
    envelope_id: str
    counterparty: str
    skill: str
    proposal: str
    rea_payload: dict[str, Any]
    structured_proposal: REACommitmentProposal | None = None
    collapsed: bool = False


@dataclass(frozen=True)
class CounterpartyResponse:
    accepted: bool
    message: str
    counter_terms: dict[str, Any]


class CounterpartyAdapter:
    """Binds a zero-trust ``AgentInterface(trust='counterparty')`` (external org / supplier).

    Upgraded per ``docs/principles/integration_principles.md`` with an enforceable **Semantic Collapse Gate**:
    * Backward compatible with plain ``rea_payload`` dict callers when ``require_semantic_collapse=False``.
    * When ``require_semantic_collapse=True``, or when a payload carries ``rea_proposal`` /
      ``REACommitmentProposal``, or via ``invoke_rea_negotiation(...)``, validates and freezes
      untrusted negotiation terms through ``collapse_rea_proposal(...)`` before dispatching.
    """

    trust = "counterparty"
    PROTOCOL = "open-ontology-rea-waist/v1"

    def __init__(
        self,
        negotiator: Callable[[CounterpartyEnvelope], CounterpartyResponse] | None = None,
        *,
        readonly_handler: Callable[..., Any] | None = None,
        require_semantic_collapse: bool = False,
        strict_injection_guard: bool = True,
    ) -> None:
        self._negotiator = negotiator
        self._readonly_handler = readonly_handler
        self._require_semantic_collapse = bool(require_semantic_collapse)
        self._strict_injection_guard = bool(strict_injection_guard)
        self.spec: AgentInterfaceSpec | None = None
        self.sent_envelopes: list[CounterpartyEnvelope] = []

    def _collapse_if_required(
        self,
        raw_payload: Mapping[str, Any] | REACommitmentProposal,
        *,
        force: bool = False,
    ) -> tuple[dict[str, Any], REACommitmentProposal | None, bool]:
        if isinstance(raw_payload, REACommitmentProposal):
            res: SemanticCollapseResult = collapse_rea_proposal(
                raw_payload, strict_injection_guard=self._strict_injection_guard
            )
            if not res.collapsed or res.proposal is None:
                raise GovernanceViolationError(
                    f"REA Semantic Collapse Gate rejected proposal: {'; '.join(res.violations)}",
                    code="SEMANTIC_COLLAPSE_FAILED",
                )
            return res.proposal.model_dump(mode="json"), res.proposal, True

        has_nested = "rea_proposal" in raw_payload
        should_collapse = force or self._require_semantic_collapse or has_nested
        if should_collapse:
            candidate = raw_payload["rea_proposal"] if has_nested else raw_payload
            res = collapse_rea_proposal(candidate, strict_injection_guard=self._strict_injection_guard)
            if not res.collapsed or res.proposal is None:
                raise GovernanceViolationError(
                    f"REA Semantic Collapse Gate rejected proposal: {'; '.join(res.violations)}",
                    code="SEMANTIC_COLLAPSE_FAILED",
                )
            clean_dict = res.proposal.model_dump(mode="json")
            return clean_dict, res.proposal, True

        clean_rea = {
            k: v
            for k, v in raw_payload.items()
            if not (str(k).startswith("_") or str(k).startswith("internal_"))
        }
        return clean_rea, None, False

    def invoke_rea_negotiation(
        self,
        skill_name: str,
        proposal: REACommitmentProposal | Mapping[str, Any],
        *,
        idempotency_key: str | None = None,
    ) -> CounterpartyResponse:
        """Strictly typed REA/A2A negotiation passing through the Semantic Collapse Gate."""
        if self._negotiator is None:
            raise GovernanceViolationError(
                f"CounterpartyAdapter has no sync negotiator for skill {skill_name!r}",
                code="SYNC_NEGOTIATOR_MISSING",
            )
        clean_rea, structured, collapsed = self._collapse_if_required(proposal, force=True)
        cp_name = self.spec.name if self.spec else "counterparty"
        env = CounterpartyEnvelope(
            protocol=self.spec.protocol if self.spec else self.PROTOCOL,
            envelope_id=idempotency_key or f"rea:{cp_name}:{skill_name}:{structured.proposal_ref if structured else 'x'}",
            counterparty=cp_name,
            skill=skill_name,
            proposal=str((structured.natural_language_summary if structured else "") or skill_name),
            rea_payload=clean_rea,
            structured_proposal=structured,
            collapsed=collapsed,
        )
        self.sent_envelopes.append(env)
        return self._negotiator(env)

    def invoke_readonly(self, skill_name: str, **kwargs: Any) -> Any:
        """Pure read-only consultation against an external counterparty (zero WorkItem)."""
        if self._readonly_handler is None:
            raise GovernanceViolationError(
                f"CounterpartyAdapter has no readonly_handler configured for skill {skill_name!r}",
                code="READONLY_HANDLER_MISSING",
            )
        clean_kw = {k: v for k, v in kwargs.items() if not (str(k).startswith("_") or str(k).startswith("internal_"))}
        return self._readonly_handler(skill_name, **clean_kw)

    def invoke_sync(
        self,
        skill_name: str,
        payload: Mapping[str, Any],
        *,
        idempotency_key: str | None = None,
    ) -> CounterpartyResponse:
        """Managed sync negotiation against a zero-trust counterparty."""
        if self._negotiator is None:
            raise GovernanceViolationError(
                f"CounterpartyAdapter has no sync negotiator for skill {skill_name!r}",
                code="SYNC_NEGOTIATOR_MISSING",
            )
        cp_name = self.spec.name if self.spec else "counterparty"
        clean_rea, structured, collapsed = self._collapse_if_required(payload)
        env = CounterpartyEnvelope(
            protocol=self.spec.protocol if self.spec else self.PROTOCOL,
            envelope_id=idempotency_key or f"sync:{cp_name}:{skill_name}",
            counterparty=cp_name,
            skill=skill_name,
            proposal=str(clean_rea.get("summary") or clean_rea.get("proposal") or clean_rea.get("natural_language_summary") or skill_name),
            rea_payload=clean_rea,
            structured_proposal=structured,
            collapsed=collapsed,
        )
        self.sent_envelopes.append(env)
        return self._negotiator(env)

    def attach_spec(self, spec: AgentInterfaceSpec) -> None:
        if spec.trust != "counterparty":
            raise GovernanceViolationError(
                f"CounterpartyAdapter cannot bind internal organ AgentInterface {spec.name!r}",
                code="TRUST_BOUNDARY_MISMATCH",
            )
        self.spec = spec

    def handle_work_item(self, runtime: OntologyRuntime, work_item: dict[str, Any]) -> CounterpartyEnvelope:
        item_id = str(work_item["item_id"])
        cp_name = str(work_item["to_target"])
        raw_payload = dict(work_item.get("payload") or {})
        clean_rea, structured, collapsed = self._collapse_if_required(raw_payload)
        env = CounterpartyEnvelope(
            protocol=self.spec.protocol if self.spec else self.PROTOCOL,
            envelope_id=item_id,
            counterparty=cp_name,
            skill=str(work_item.get("operation") or ""),
            proposal=str(work_item.get("summary") or ""),
            rea_payload=clean_rea,
            structured_proposal=structured,
            collapsed=collapsed,
        )
        self.sent_envelopes.append(env)

        if self._negotiator is None:
            return env

        rls_tags = _work_item_rls_tags(runtime, work_item)
        sdk = runtime.osdk(Actor(actor_id=f"counterparty:{cp_name}", role=cp_name, rls_tags=rls_tags))
        if work_item.get("status") == "OPEN":
            sdk.work_items.start(item_id)
        resp = self._negotiator(env)
        if resp.accepted:
            sdk.work_items.complete(
                item_id,
                resolution=resp.message,
                result_payload={"accepted": True, "terms": dict(resp.counter_terms), "collapsed": collapsed},
            )
        else:
            sdk.work_items.reject(
                item_id,
                reason=resp.message,
                result_payload={"accepted": False, "counter_terms": dict(resp.counter_terms), "collapsed": collapsed},
            )
        return env


# ---------------------------------------------------------------------------
# 5. Kernel-Level Sandbox Peripheral Write Circuit-Breaker
# ---------------------------------------------------------------------------
class SandboxAdapterGuard:
    """Wraps any external ``ServiceInterface`` or ``AgentInterface`` adapter in sandbox mode.

    * Pure read-only consultations (``invoke_readonly``) may still pass through when ``allow_readonly=True``.
    * ALL outbound write side effects (``handle_work_item``, ``invoke_sync``, ``submit_async_result``,
      ``push_to_external``) are hard-intercepted and logged into ``intercept_log`` so a sandbox session
      can NEVER message real Feishu users or mutate real external ERP/CRM systems.
    """

    def __init__(
        self,
        inner: Any,
        *,
        target_name: str,
        kind: str,
        intercept_log: list[dict[str, Any]],
        allow_readonly: bool = True,
    ) -> None:
        self.inner = inner
        self.target_name = target_name
        self.kind = kind
        self._intercept_log = intercept_log
        self.allow_readonly = allow_readonly
        self.trust = getattr(inner, "trust", None)
        self.spec = getattr(inner, "spec", None)

    def attach_spec(self, spec: Any) -> None:
        self.spec = spec
        if hasattr(self.inner, "attach_spec"):
            self.inner.attach_spec(spec)

    def invoke_readonly(self, op_or_skill: str, **kwargs: Any) -> Any:
        if not self.allow_readonly:
            raise GovernanceViolationError(
                f"Sandbox blocked external readonly call {self.target_name}.{op_or_skill}",
                code="SANDBOX_READONLY_BLOCKED",
            )
        return self.inner.invoke_readonly(op_or_skill, **kwargs)

    def invoke_sync(
        self,
        op_or_skill: str,
        payload: Mapping[str, Any],
        *,
        idempotency_key: str | None = None,
        dispatch_mode: str = "sync_external",
        rls_tags: Mapping[str, Any] | None = None,
        origin: str = "domain_commitment",
        masked_keys: set[str] | None = None,
        sensitive_values: set[str] | None = None,
    ) -> dict[str, Any]:
        rec = {
            "kind": self.kind,
            "target": self.target_name,
            "mode": dispatch_mode,
            "origin": str(origin or "domain_commitment"),
            "operation": op_or_skill,
            "idempotency_key": idempotency_key,
            "rls_tags": {str(k): str(v) for k, v in (rls_tags or {}).items() if v is not None},
            "payload": redact_masked_data(
                json_safe(dict(payload)),
                masked_keys=set(masked_keys or ()),
                sensitive_values=set(sensitive_values or ()),
                match_sensitive_tokens=True,
            ),
        }
        self._intercept_log.append(rec)
        return {"sandbox_intercepted": True, "target": self.target_name, "operation": op_or_skill}

    def handle_work_item(self, runtime: OntologyRuntime, work_item: dict[str, Any]) -> dict[str, Any]:
        _, all_masked = collect_masked_fields(runtime.ontology)
        rls_scope = _work_item_rls_tags(runtime, work_item)
        rec = {
            "kind": self.kind,
            "target": self.target_name,
            "mode": "work_item",
            "item_id": str(work_item.get("item_id") or ""),
            "operation": str(work_item.get("operation") or ""),
            "summary": str(work_item.get("summary") or ""),
            "rls_tags": rls_scope,
            "payload": redact_masked_data(
                json_safe(dict(work_item.get("payload") or {})),
                masked_keys=all_masked,
                match_sensitive_tokens=True,
            ),
        }
        self._intercept_log.append(rec)
        return {"sandbox_intercepted": True, **rec}

    def submit_async_result(self, *args: Any, **kwargs: Any) -> Any:
        raise GovernanceViolationError(
            f"Sandbox blocked external async write on {self.target_name}",
            code="SANDBOX_EXTERNAL_WRITE_FORBIDDEN",
        )


def _end_of_adapters_marker() -> None:
    return None
