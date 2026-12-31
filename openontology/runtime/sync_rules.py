"""PSM Declarative Transactional Sync Engine & Crosswalk Link Store (RFC-0004).

Enforces Constitution #6 (PSM Transparency):
* Legacy external-system sync rules live strictly in PSM ``runtime/`` (zero PIM fields/actions).
* Rules evaluate inside the same DB ``SAVEPOINT`` after ``@invariant`` passes, staging silent
  infrastructure outbox records (``origin='psm_sync'``) that NEVER leak into M0 business cards
  or business operators' ``dry_run`` previews.
* On Outbox ``ACKNOWLEDGED``, external IDs returned by adapters are automatically bound into
  ``ontology_sync_links`` (and optional adapter state stores) without any PIM callback action.
* On sandbox isolation, ``SandboxAdapterGuard`` intercepts writes silently and marks links
  ``SANDBOX_INTERCEPTED`` while keeping original external systems untouched.
* Only FDE diagnostic tools (``openontology_fde``), Popperian falsifier, and ``DEAD_LETTER``
  fault-light alerts inspect ``ontology_sync_links``.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Callable, Literal, Mapping, Sequence

from sqlalchemy import Column, DateTime, Integer, MetaData, String, Table, Text, or_, select
from sqlalchemy.orm import Session

from ..dsl import Actor, Entity, EntityDiff, ReadContext
from ..errors import GovernanceViolationError, NotFoundError
from .security import (
    collect_masked_fields,
    collect_sensitive_values,
    json_safe as _json_safe,
    redact_masked_data,
    rls_scope_matches,
    sanitize_error_message,
)

if TYPE_CHECKING:
    from .engine import OntologyRuntime

SyncAckMode = Literal["mark_synced", "mark_unsynced"]


@dataclass(frozen=True)
class SyncContext:
    """Read-only context passed to PSM ``SyncRule`` callbacks inside the DB SAVEPOINT."""

    entity_type: str
    entity_id: str
    op: Literal["CREATE", "UPDATE", "DELETE"]
    before: Mapping[str, Any]
    after: Mapping[str, Any]
    read_tx: ReadContext
    external_id: str | None
    sync_revision: int
    actor: Actor
    now: datetime


@dataclass(frozen=True)
class SyncRule:
    """Declarative PSM sync subscription bound via ``runtime.bind_sync_rule(...)``."""

    rule_id: str
    entity: str | type[Entity]
    target: str
    operation: str
    build_payload: Callable[[SyncContext], Mapping[str, Any] | None]
    on_transition: tuple[Sequence[str] | str | None, Sequence[str] | str] | None = None
    on_create: bool = False
    on_update: bool = False
    on_delete: bool = False
    when: Callable[[SyncContext], bool] | None = None
    idempotency_key: Callable[[SyncContext], str] | None = None
    extract_external_id: Callable[[Any], str | None] | None = None
    on_acknowledged: SyncAckMode = "mark_synced"
    dead_letter_role: str = ""
    max_retries: int = 3
    description: str = ""

    @property
    def entity_name(self) -> str:
        return self.entity.__name__ if isinstance(self.entity, type) else str(self.entity)


def define_sync_links_table(meta: MetaData) -> Table:
    """Define runtime-managed ``ontology_sync_links`` table (PSM-private crosswalk & sync state)."""
    return Table(
        "ontology_sync_links",
        meta,
        Column("link_key", String, primary_key=True),
        Column("target", String, nullable=False, index=True),
        Column("entity_type", String, nullable=False, index=True),
        Column("entity_id", String, nullable=False, index=True),
        Column("external_id", String, nullable=True, index=True),
        Column("sync_status", String, nullable=False, index=True),
        Column("sync_revision", Integer, nullable=False, default=0),
        Column("last_call_id", String, nullable=True),
        Column("last_rule_id", String, nullable=True),
        Column("last_error", Text, nullable=True),
        Column("rls_tags_json", Text, nullable=False, default="{}"),
        Column("updated_at", DateTime, nullable=False),
    )


def sync_link_key(target: str, entity_type: str, entity_id: str) -> str:
    return f"{target}:{entity_type}:{entity_id}"


def _norm_state_set(raw: Sequence[str] | str | None) -> set[str] | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        if raw in ("*", ""):
            return None
        return {raw}
    vals = {str(s) for s in raw if str(s) and str(s) != "*"}
    return vals or None


def _rule_matches_diff(rule: SyncRule, diff: EntityDiff, status_field: str) -> bool:
    if diff.entity_type != rule.entity_name:
        return False
    if rule.on_transition is not None:
        from_spec, to_spec = rule.on_transition
        from_set = _norm_state_set(from_spec)
        to_set = _norm_state_set(to_spec)
        if diff.op == "DELETE":
            return False
        new_st = diff.after.get(status_field)
        old_st = diff.before.get(status_field) if diff.op == "UPDATE" else None
        if new_st is None:
            return False
        if diff.op == "UPDATE" and old_st == new_st:
            return False
        if to_set is not None and str(new_st) not in to_set:
            return False
        if from_set is not None and (old_st is None or str(old_st) not in from_set):
            return False
        return True
    if diff.op == "CREATE" and rule.on_create:
        return True
    if diff.op == "UPDATE" and rule.on_update:
        return True
    if diff.op == "DELETE" and rule.on_delete:
        return True
    return False


def _extract_entity_rls(
    ecls: type[Entity] | None,
    diff: EntityDiff,
    actor: Actor,
    *,
    read_tx: ReadContext | None = None,
    existing_link_rls: Mapping[str, Any] | None = None,
) -> dict[str, str]:
    rls: dict[str, str] = {}
    if ecls is not None and ecls.__oo_rls__:
        for snap in (diff.after, diff.before):
            if not snap:
                continue
            for rf in ecls.__oo_rls__:
                if rf not in rls:
                    v = snap.get(rf)
                    if v is not None and str(v) != "":
                        rls[str(rf)] = str(v)
        missing = [rf for rf in ecls.__oo_rls__ if rf not in rls]
        if missing and read_tx is not None:
            try:
                ent = read_tx.get(ecls, diff.entity_id)
            except Exception:
                ent = None
            if ent is not None:
                for rf in missing:
                    v = getattr(ent, rf, None)
                    if v is not None and str(v) != "":
                        rls[str(rf)] = str(v)
        if not rls and existing_link_rls:
            for rf in ecls.__oo_rls__:
                v = existing_link_rls.get(rf)
                if v is not None and str(v) != "":
                    rls[str(rf)] = str(v)
    if not rls and actor.rls_tags:
        for k, v in actor.rls_tags.items():
            if v is not None and str(v) != "*":
                rls[str(k)] = str(v)
    return rls


def validate_sync_rule(runtime: "OntologyRuntime", rule: SyncRule) -> None:
    if not rule.rule_id or not str(rule.rule_id).strip():
        raise ValueError("SyncRule.rule_id must be non-empty")
    if rule.entity_name not in runtime.ontology.entities:
        raise NotFoundError(
            f"SyncRule {rule.rule_id!r} references unknown entity {rule.entity_name!r}",
            code="UNKNOWN_SYNC_ENTITY",
        )
    if not any((rule.on_transition is not None, rule.on_create, rule.on_update, rule.on_delete)):
        raise ValueError(
            f"SyncRule {rule.rule_id!r} must specify at least one trigger (on_transition/on_create/on_update/on_delete)"
        )
    if rule.dead_letter_role and rule.dead_letter_role not in runtime.ontology.roles:
        raise GovernanceViolationError(
            f"SyncRule {rule.rule_id!r} dead_letter_role {rule.dead_letter_role!r} must be a declared internal Role",
            code="INVALID_DEAD_LETTER_ROLE",
        )


class _FrozenEntityProxy:
    """Strictly read-only attribute proxy for Entities read inside a PSM ``SyncRule``."""

    __slots__ = ("_target",)

    def __init__(self, target: Any) -> None:
        object.__setattr__(self, "_target", target)

    def __getattr__(self, name: str) -> Any:
        return getattr(object.__getattribute__(self, "_target"), name)

    def __setattr__(self, name: str, value: Any) -> None:
        raise GovernanceViolationError(
            f"SyncRule.read_tx is strictly read-only; cannot mutate {type(object.__getattribute__(self, '_target')).__name__}.{name}",
            code="SYNC_RULE_MUTATION_FORBIDDEN",
        )

    def __delattr__(self, name: str) -> None:
        raise GovernanceViolationError(
            f"SyncRule.read_tx is strictly read-only; cannot delete attribute {name}",
            code="SYNC_RULE_MUTATION_FORBIDDEN",
        )

    def __repr__(self) -> str:
        return repr(object.__getattribute__(self, "_target"))


class _StrictSyncReadContext(ReadContext):
    """Strict read-only wrapper around ``_SessionTxContext`` for PSM ``SyncRule`` evaluation."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    @property
    def actor(self) -> Actor:
        return self._inner.actor

    @property
    def now(self) -> datetime:
        return self._inner.now

    def _wrap(self, obj: Any) -> Any:
        if obj is None:
            return None
        if isinstance(obj, Entity):
            return _FrozenEntityProxy(obj)
        return obj

    def get(self, entity_cls: type[Entity], pk: Any) -> Any:
        return self._wrap(self._inner.get(entity_cls, pk))

    def require(self, entity_cls: type[Entity], pk: Any) -> Any:
        return self._wrap(self._inner.require(entity_cls, pk))

    def query(self, entity_cls: type[Entity], **filters: Any) -> list[Any]:
        return [self._wrap(o) for o in self._inner.query(entity_cls, **filters)]

    def count(self, entity_cls: type[Entity], **filters: Any) -> int:
        return int(self._inner.count(entity_cls, **filters))

    def exists(self, entity_cls: type[Entity], pk: Any) -> bool:
        return bool(self._inner.exists(entity_cls, pk))

    def _forbid_write(self, method: str) -> Any:
        raise GovernanceViolationError(
            f"SyncRule.read_tx is strictly read-only; {method}() is forbidden",
            code="SYNC_RULE_MUTATION_FORBIDDEN",
        )

    def add(self, *args: Any, **kwargs: Any) -> Any:
        return self._forbid_write("add")

    def delete(self, *args: Any, **kwargs: Any) -> Any:
        return self._forbid_write("delete")

    def save(self, *args: Any, **kwargs: Any) -> Any:
        return self._forbid_write("save")

    def emit_service_call(self, *args: Any, **kwargs: Any) -> Any:
        return self._forbid_write("emit_service_call")

    def create_work_item(self, *args: Any, **kwargs: Any) -> Any:
        return self._forbid_write("create_work_item")

    def generate_id(self, *args: Any, **kwargs: Any) -> Any:
        return self._forbid_write("generate_id")


def _assert_session_clean_after_sync_rule(session: Session, rule_id: str) -> None:
    if session.new or session.deleted or any(session.is_modified(obj, include_collections=False) for obj in session.dirty):
        raise GovernanceViolationError(
            f"SyncRule {rule_id!r} attempted to mutate domain state inside read-only evaluation",
            code="SYNC_RULE_MUTATION_FORBIDDEN",
        )


def evaluate_sync_rules_in_savepoint(
    runtime: "OntologyRuntime",
    session: Session,
    read_tx: ReadContext,
    diffs: Sequence[EntityDiff],
    actor: Actor,
    *,
    dry_run: bool = False,
) -> list[dict[str, Any]]:
    """Evaluate PSM ``SyncRule``s inside the active SAVEPOINT and stage silent ``psm_sync`` outbox rows."""
    if not runtime._sync_rules or not diffs:
        return []

    strict_read_tx = _StrictSyncReadContext(read_tx)
    conn = session.connection()
    now = runtime.clock.now
    staged: list[dict[str, Any]] = []
    links_tbl = runtime._sync_links_tbl
    outbox_tbl = runtime._outbox_tbl

    for diff in diffs:
        ecls = runtime.ontology.entities.get(diff.entity_type)
        status_field = ecls.__oo_status_field__ if ecls is not None else "status"
        for rule in runtime._sync_rules:
            if not _rule_matches_diff(rule, diff, status_field):
                continue
            lkey = sync_link_key(rule.target, diff.entity_type, diff.entity_id)
            existing_link = conn.execute(
                select(links_tbl).where(links_tbl.c.link_key == lkey)
            ).mappings().first()
            cur_ext_id = str(existing_link["external_id"]) if (existing_link and existing_link.get("external_id")) else None
            cur_rev = int(existing_link["sync_revision"] or 0) if existing_link else 0
            next_rev = cur_rev + 1

            ctx = SyncContext(
                entity_type=diff.entity_type,
                entity_id=diff.entity_id,
                op=diff.op,
                before=dict(diff.before),
                after=dict(diff.after),
                read_tx=strict_read_tx,
                external_id=cur_ext_id,
                sync_revision=next_rev,
                actor=actor,
                now=now,
            )
            try:
                if rule.when is not None and not rule.when(ctx):
                    _assert_session_clean_after_sync_rule(session, rule.rule_id)
                    continue
                payload_raw = rule.build_payload(ctx)
                _assert_session_clean_after_sync_rule(session, rule.rule_id)
                if payload_raw is None:
                    continue
                clean_payload = _json_safe(dict(payload_raw))
                call_id = (
                    rule.idempotency_key(ctx)
                    if rule.idempotency_key is not None
                    else f"sync:{rule.rule_id}:{diff.entity_type}:{diff.entity_id}:r{next_rev}"
                )
                _assert_session_clean_after_sync_rule(session, rule.rule_id)
            except GovernanceViolationError:
                raise
            except Exception as exc:
                _, all_masked = collect_masked_fields(runtime.ontology)
                sens_vals = collect_sensitive_values(diff.after, all_masked) | runtime._collect_stored_masked_values()
                if actor.role == "admin" and actor.unmasked:
                    detail = str(exc)
                else:
                    _ = sanitize_error_message(str(exc), sensitive_values=sens_vals)
                    detail = "后台外部同步预处理失败，请稍后重试或联系系统集成管理员排查"
                raise GovernanceViolationError(detail, code="SYNC_RULE_EVAL_ERROR") from exc
            existing_rls_map: dict[str, Any] = {}
            if existing_link and existing_link.get("rls_tags_json"):
                try:
                    parsed_rls = json.loads(str(existing_link["rls_tags_json"]))
                    if isinstance(parsed_rls, dict):
                        existing_rls_map = parsed_rls
                except Exception:
                    existing_rls_map = {}
            eff_rls = _extract_entity_rls(
                ecls,
                diff,
                actor,
                read_tx=read_tx,
                existing_link_rls=existing_rls_map,
            )
            rec = {
                "call_id": call_id,
                "actor_id": actor.actor_id,
                "actor_role": actor.role,
                "target": rule.target,
                "operation": rule.operation,
                "params": clean_payload,
                "dead_letter_role": rule.dead_letter_role,
                "max_retries": max(1, int(rule.max_retries)),
                "rls_tags": eff_rls,
                "created_at": now,
                "origin": "psm_sync",
                "source_entity_type": diff.entity_type,
                "source_entity_id": diff.entity_id,
                "sync_rule_id": rule.rule_id,
            }

            if dry_run:
                # Never mutate sync links in dry_run; SAVEPOINT rolls back anyway
                staged.append(rec)
                continue

            existing_ob = conn.execute(
                select(outbox_tbl).where(outbox_tbl.c.call_id == call_id)
            ).mappings().first()
            if existing_ob is not None:
                continue

            conn.execute(
                outbox_tbl.insert().values(
                    call_id=call_id,
                    actor_id=actor.actor_id,
                    actor_role=actor.role,
                    target=rule.target,
                    operation=rule.operation,
                    params_json=json.dumps(clean_payload, ensure_ascii=False),
                    status="PENDING",
                    result_json="{}",
                    error_code=None,
                    error_message=None,
                    mode="async_outbox",
                    origin="psm_sync",
                    source_entity_type=diff.entity_type,
                    source_entity_id=diff.entity_id,
                    sync_rule_id=rule.rule_id,
                    attempts=0,
                    max_retries=rec["max_retries"],
                    dead_letter_role=rule.dead_letter_role,
                    rls_tags_json=json.dumps(eff_rls, ensure_ascii=False, sort_keys=True),
                    created_at=now,
                    updated_at=now,
                )
            )
            pending_status = "PENDING_REVERT" if rule.on_acknowledged == "mark_unsynced" else "PENDING_SYNC"
            if existing_link is None:
                conn.execute(
                    links_tbl.insert().values(
                        link_key=lkey,
                        target=rule.target,
                        entity_type=diff.entity_type,
                        entity_id=diff.entity_id,
                        external_id=cur_ext_id,
                        sync_status=pending_status,
                        sync_revision=next_rev,
                        last_call_id=call_id,
                        last_rule_id=rule.rule_id,
                        last_error=None,
                        rls_tags_json=json.dumps(eff_rls, ensure_ascii=False, sort_keys=True),
                        updated_at=now,
                    )
                )
            else:
                conn.execute(
                    links_tbl.update()
                    .where(links_tbl.c.link_key == lkey)
                    .values(
                        sync_status=pending_status,
                        sync_revision=next_rev,
                        last_call_id=call_id,
                        last_rule_id=rule.rule_id,
                        last_error=None,
                        rls_tags_json=json.dumps(eff_rls, ensure_ascii=False, sort_keys=True),
                        updated_at=now,
                    )
                )
            staged.append(rec)

    return staged


def _resolve_rule_by_id(runtime: "OntologyRuntime", rule_id: str) -> SyncRule | None:
    for r in runtime._sync_rules:
        if r.rule_id == rule_id:
            return r
    return None


def on_sync_outbox_acknowledged(
    runtime: "OntologyRuntime",
    ob_rec: Mapping[str, Any],
    raw_result: Any,
    *,
    is_sandbox_intercepted: bool = False,
    conn: Any = None,
) -> None:
    """Auto-bind returned external ID into PSM ``ontology_sync_links`` after Outbox ACK."""
    if str(ob_rec.get("origin") or "") != "psm_sync":
        return
    target = str(ob_rec.get("target") or "")
    etype = str(ob_rec.get("source_entity_type") or "")
    eid = str(ob_rec.get("source_entity_id") or "")
    rule_id = str(ob_rec.get("sync_rule_id") or "")
    call_id = str(ob_rec.get("call_id") or "")
    if not (target and etype and eid):
        return

    lkey = sync_link_key(target, etype, eid)
    rule = _resolve_rule_by_id(runtime, rule_id)
    links_tbl = runtime._sync_links_tbl
    now = runtime.clock.now

    extracted_ext_id: str | None = None
    if not is_sandbox_intercepted:
        if rule is not None and rule.extract_external_id is not None:
            cand = rule.extract_external_id(raw_result)
            extracted_ext_id = str(cand).strip() if cand else None
        elif isinstance(raw_result, Mapping):
            for k in ("external_id", "external_doc_no", "doc_no", "id"):
                v = raw_result.get(k)
                if v is not None and str(v).strip():
                    extracted_ext_id = str(v).strip()
                    break

    def _apply(c: Any) -> None:
        existing = c.execute(select(links_tbl).where(links_tbl.c.link_key == lkey)).mappings().first()
        prev_ext = str(existing["external_id"]) if (existing and existing.get("external_id")) else None
        eff_ext = extracted_ext_id or prev_ext
        if is_sandbox_intercepted:
            new_status = "SANDBOX_INTERCEPTED"
        elif rule is not None and rule.on_acknowledged == "mark_unsynced":
            new_status = "NOT_SYNCED"
        else:
            new_status = "SYNCED"

        if existing is None:
            c.execute(
                links_tbl.insert().values(
                    link_key=lkey,
                    target=target,
                    entity_type=etype,
                    entity_id=eid,
                    external_id=eff_ext,
                    sync_status=new_status,
                    sync_revision=1,
                    last_call_id=call_id,
                    last_rule_id=rule_id,
                    last_error=None,
                    rls_tags_json=json.dumps(dict(ob_rec.get("rls_tags") or {}), ensure_ascii=False, sort_keys=True),
                    updated_at=now,
                )
            )
        else:
            # Optimistic concurrency guard: ignore stale revision ACKs when a newer call_id already took ownership
            cur_last_call = existing.get("last_call_id")
            if cur_last_call is not None and call_id and str(cur_last_call) != call_id:
                return
            c.execute(
                links_tbl.update()
                .where(
                    links_tbl.c.link_key == lkey,
                    or_(links_tbl.c.last_call_id == call_id, links_tbl.c.last_call_id.is_(None)),
                )
                .values(
                    external_id=eff_ext,
                    sync_status=new_status,
                    last_call_id=call_id or cur_last_call,
                    last_rule_id=rule_id,
                    last_error=None,
                    updated_at=now,
                )
            )

    if conn is not None:
        _apply(conn)
    else:
        runtime._run_write_tx(_apply)


def on_sync_outbox_failed(
    runtime: "OntologyRuntime",
    ob_rec: Mapping[str, Any],
    *,
    new_status: str,
    safe_error: str,
    conn: Any = None,
) -> None:
    """Record redacted failure/dead-letter state on ``ontology_sync_links`` (guarded by ``last_call_id``)."""
    if str(ob_rec.get("origin") or "") != "psm_sync":
        return
    target = str(ob_rec.get("target") or "")
    etype = str(ob_rec.get("source_entity_type") or "")
    eid = str(ob_rec.get("source_entity_id") or "")
    call_id = str(ob_rec.get("call_id") or "")
    if not (target and etype and eid):
        return
    lkey = sync_link_key(target, etype, eid)
    links_tbl = runtime._sync_links_tbl

    def _apply(c: Any) -> None:
        conds = [links_tbl.c.link_key == lkey]
        if call_id:
            conds.append(or_(links_tbl.c.last_call_id == call_id, links_tbl.c.last_call_id.is_(None)))
        c.execute(
            links_tbl.update()
            .where(*conds)
            .values(
                sync_status=new_status,
                last_error=safe_error,
                updated_at=runtime.clock.now,
            )
        )

    if conn is not None:
        _apply(conn)
    else:
        runtime._run_write_tx(_apply)


def on_sync_outbox_requeued(
    runtime: "OntologyRuntime",
    conn: Any,
    ob_rec: Mapping[str, Any],
) -> None:
    """Reset ``ontology_sync_links`` back to ``PENDING_SYNC`` / ``PENDING_REVERT`` when a PSM outbox item is requeued."""
    if str(ob_rec.get("origin") or "") != "psm_sync":
        return
    target = str(ob_rec.get("target") or "")
    etype = str(ob_rec.get("source_entity_type") or "")
    eid = str(ob_rec.get("source_entity_id") or "")
    rule_id = str(ob_rec.get("sync_rule_id") or "")
    call_id = str(ob_rec.get("call_id") or "")
    if not (target and etype and eid):
        return
    rule = _resolve_rule_by_id(runtime, rule_id)
    pending_status = "PENDING_REVERT" if (rule is not None and rule.on_acknowledged == "mark_unsynced") else "PENDING_SYNC"
    lkey = sync_link_key(target, etype, eid)
    links_tbl = runtime._sync_links_tbl
    conds = [links_tbl.c.link_key == lkey]
    if call_id:
        conds.append(or_(links_tbl.c.last_call_id == call_id, links_tbl.c.last_call_id.is_(None)))
    conn.execute(
        links_tbl.update()
        .where(*conds)
        .values(
            sync_status=pending_status,
            last_error=None,
            updated_at=runtime.clock.now,
        )
    )


def upsert_master_sync_link(
    runtime: "OntologyRuntime",
    *,
    target: str,
    entity_type: str,
    entity_id: str,
    external_id: str,
    rls_tags: Mapping[str, Any] | None = None,
) -> None:
    """Mirror a ``BidirectionalSyncAdapter`` master-data crosswalk binding into ``ontology_sync_links``."""
    if not (target and entity_type and entity_id and external_id):
        return
    links_tbl = getattr(runtime, "_sync_links_tbl", None)
    if links_tbl is None:
        return
    lkey = sync_link_key(target, entity_type, entity_id)
    now = runtime.clock.now
    clean_rls = {str(k): str(v) for k, v in (rls_tags or {}).items() if v is not None and str(v) != ""}
    def _apply_upsert(conn: Any) -> None:
        existing = conn.execute(select(links_tbl).where(links_tbl.c.link_key == lkey)).mappings().first()
        if existing is None:
            conn.execute(
                links_tbl.insert().values(
                    link_key=lkey,
                    target=target,
                    entity_type=entity_type,
                    entity_id=entity_id,
                    external_id=external_id,
                    sync_status="SYNCED",
                    sync_revision=1,
                    last_call_id=f"uplink:{target}:{entity_id}",
                    last_rule_id="bidirectional_uplink",
                    last_error=None,
                    rls_tags_json=json.dumps(clean_rls, ensure_ascii=False, sort_keys=True),
                    updated_at=now,
                )
            )
        else:
            conn.execute(
                links_tbl.update()
                .where(links_tbl.c.link_key == lkey)
                .values(
                    external_id=external_id,
                    sync_status="SYNCED",
                    sync_revision=int(existing.get("sync_revision") or 0) + 1,
                    last_error=None,
                    rls_tags_json=json.dumps(clean_rls, ensure_ascii=False, sort_keys=True),
                    updated_at=now,
                )
            )

    runtime._run_write_tx(_apply_upsert)


def query_sync_links(
    runtime: "OntologyRuntime",
    *,
    target: str | None = None,
    entity_type: str | None = None,
    entity_id: str | None = None,
    sync_status: str | None = None,
    limit: int = 200,
    actor: Actor | None = None,
    unmasked: bool = False,
) -> list[dict[str, Any]]:
    """FDE / Popperian diagnostic query over PSM ``ontology_sync_links`` (RLS & redaction enforced)."""
    links_tbl = runtime._sync_links_tbl
    stmt = select(links_tbl).order_by(links_tbl.c.updated_at.desc())
    if target:
        stmt = stmt.where(links_tbl.c.target == target)
    if entity_type:
        stmt = stmt.where(links_tbl.c.entity_type == entity_type)
    if entity_id:
        stmt = stmt.where(links_tbl.c.entity_id == entity_id)
    if sync_status:
        stmt = stmt.where(links_tbl.c.sync_status == sync_status)

    with runtime.engine.connect() as conn:
        rows = [dict(r) for r in conn.execute(stmt).mappings().all()]

    by_ent, all_masked = collect_masked_fields(runtime.ontology)
    sens_vals = set() if unmasked else runtime._collect_stored_masked_values()
    eff_unmasked = bool(unmasked or (actor is not None and actor.unmasked))

    out: list[dict[str, Any]] = []
    for row in rows:
        rls_scope = json.loads(row.get("rls_tags_json") or "{}")
        if actor is not None and actor.role != "admin" and not rls_scope_matches(actor, rls_scope):
            continue
        err_msg = row.get("last_error")
        if err_msg and not eff_unmasked:
            err_msg = sanitize_error_message(str(err_msg), sensitive_values=sens_vals)
        item = {
            "link_key": row["link_key"],
            "target": row["target"],
            "entity_type": row["entity_type"],
            "entity_id": row["entity_id"],
            "external_id": row.get("external_id"),
            "sync_status": row["sync_status"],
            "sync_revision": int(row.get("sync_revision") or 0),
            "last_call_id": row.get("last_call_id"),
            "last_rule_id": row.get("last_rule_id"),
            "last_error": err_msg,
            "rls_tags": rls_scope,
            "updated_at": row["updated_at"].isoformat() if hasattr(row.get("updated_at"), "isoformat") else row.get("updated_at"),
        }
        if not eff_unmasked:
            item = redact_masked_data(
                item,
                masked_keys=all_masked,
                by_entity=by_ent,
                sensitive_values=sens_vals,
                match_sensitive_tokens=True,
            )
        out.append(item)
        if len(out) >= limit:
            break
    return out
