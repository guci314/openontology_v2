"""Internal transaction/read-context, system tables, and change tracker for OntologyRuntime.

Strictly internal to the ``runtime`` layer (PSM).
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any, Mapping, Sequence, TypeVar

from pydantic import ValidationError
from sqlalchemy import Column, DateTime, Integer, MetaData, String, Table, Text, inspect as sa_inspect, select
from sqlalchemy.orm import Session

from ..dsl import Actor, Entity, EntityDiff, Ontology, ServiceInterface, WorkItem, WorkItemGroup
from ..errors import GovernanceViolationError, InvariantError, NotFoundError, PermissionDeniedError
from .directory import build_actors_table
from .security import json_safe as _json_safe
from .sync_rules import define_sync_links_table

if TYPE_CHECKING:
    from .engine import OntologyRuntime

TEntity = TypeVar("TEntity", bound=Entity)


def _build_system_tables(meta: MetaData) -> tuple[Table, Table, Table, Table, Table, Table]:
    registry_tbl = Table(
        "ontology_registry",
        meta,
        Column("key", String, primary_key=True),
        Column("payload_json", Text, nullable=False),
        Column("updated_at", DateTime, nullable=False),
    )
    ledger_tbl = Table(
        "ontology_ledger",
        meta,
        Column("run_id", String, primary_key=True),
        Column("actor_id", String, nullable=False, index=True),
        Column("actor_role", String, nullable=False, index=True),
        Column("actor_rls_tags_json", Text, nullable=False, default="{}"),
        Column("action_name", String, nullable=False, index=True),
        Column("params_json", Text, nullable=False),
        Column("diff_json", Text, nullable=False),
        Column("status", String, nullable=False, index=True),
        Column("error_code", String, nullable=True),
        Column("error_message", Text, nullable=True),
        Column("created_at", DateTime, nullable=False),
    )
    outbox_tbl = Table(
        "ontology_outbox",
        meta,
        Column("call_id", String, primary_key=True),
        Column("actor_id", String, nullable=False, index=True),
        Column("actor_role", String, nullable=False, index=True),
        Column("target", String, nullable=False, index=True),
        Column("operation", String, nullable=False),
        Column("params_json", Text, nullable=False),
        Column("status", String, nullable=False, index=True),
        Column("result_json", Text, nullable=False),
        Column("error_code", String, nullable=True),
        Column("error_message", Text, nullable=True),
        Column("mode", String, nullable=False, default="sync"),
        Column("origin", String, nullable=False, default="domain_commitment"),
        Column("source_entity_type", String, nullable=True),
        Column("source_entity_id", String, nullable=True),
        Column("sync_rule_id", String, nullable=True),
        Column("attempts", Integer, nullable=False, default=0),
        Column("max_retries", Integer, nullable=False, default=3),
        Column("dead_letter_role", String, nullable=False, default=""),
        Column("rls_tags_json", Text, nullable=False, default="{}"),
        Column("lease_until", DateTime, nullable=True),
        Column("created_at", DateTime, nullable=False),
        Column("updated_at", DateTime, nullable=False),
    )
    webhook_tbl = Table(
        "ontology_webhook_receipts",
        meta,
        Column("webhook_key", String, primary_key=True),
        Column("service_name", String, nullable=False, index=True),
        Column("operation", String, nullable=False),
        Column("run_id", String, nullable=False),
        Column("result_json", Text, nullable=False),
        Column("created_at", DateTime, nullable=False),
    )
    actors_tbl = build_actors_table(meta)
    sync_links_tbl = define_sync_links_table(meta)
    return registry_tbl, ledger_tbl, outbox_tbl, webhook_tbl, actors_tbl, sync_links_tbl


class _TxChangeTracker:
    """Accumulates entity CREATE/UPDATE/DELETE diffs across all flushes in a single TX."""

    def __init__(self) -> None:
        self._created: dict[tuple[str, str], Entity] = {}
        self._updated: dict[tuple[str, str], tuple[Entity, dict[str, Any]]] = {}
        self._pre_snapshots: dict[tuple[str, str], dict[str, Any]] = {}
        self._deleted: dict[tuple[str, str], dict[str, Any]] = {}

    def capture(self, session: Session, _flush_context: Any = None, _instances: Any = None) -> None:
        for obj in session.new:
            if not isinstance(obj, Entity):
                continue
            key = (type(obj).__name__, str(obj.primary_key_value()))
            self._deleted.pop(key, None)
            self._created[key] = obj

        for obj in session.dirty:
            if not isinstance(obj, Entity) or not session.is_modified(obj, include_collections=False):
                continue
            key = (type(obj).__name__, str(obj.primary_key_value()))
            if key in self._created:
                continue
            state = sa_inspect(obj)
            _, before_map = self._updated.setdefault(key, (obj, {}))
            capture_full_pre = key not in self._pre_snapshots
            full_pre: dict[str, Any] = {}
            for col in state.mapper.column_attrs:
                attr_key = col.key
                if attr_key == "_entity_type":
                    continue
                hist = state.attrs[attr_key].history
                if hist.has_changes():
                    old_val = hist.deleted[0] if hist.deleted else None
                    if attr_key not in before_map:
                        before_map[attr_key] = _json_safe(old_val)
                    if capture_full_pre:
                        full_pre[attr_key] = _json_safe(old_val)
                elif capture_full_pre:
                    full_pre[attr_key] = _json_safe(getattr(obj, attr_key, None))
            if capture_full_pre:
                self._pre_snapshots[key] = full_pre

        for obj in session.deleted:
            if not isinstance(obj, Entity):
                continue
            key = (type(obj).__name__, str(obj.primary_key_value()))
            if key in self._created:
                self._created.pop(key, None)
                continue
            snap = obj.to_dict(mask=False)
            prev_upd = self._updated.pop(key, None)
            if prev_upd is not None:
                snap.update(prev_upd[1])
            self._deleted[key] = snap

    def finalize(self, session: Session) -> tuple[list[EntityDiff], list[dict[str, Any]], list[dict[str, Any]]]:
        self.capture(session)
        diffs: list[EntityDiff] = []
        created_open_items: list[dict[str, Any]] = []
        replied_work_items: list[dict[str, Any]] = []

        for (etype, eid), obj in self._created.items():
            snap = _json_safe(obj.to_dict(mask=False))
            diffs.append(
                EntityDiff(
                    entity_type=etype,
                    entity_id=eid,
                    op="CREATE",
                    before={},
                    after=snap,
                )
            )
            if isinstance(obj, WorkItem) and obj.status == "OPEN" and obj.to_target:
                created_open_items.append(snap)

        for (etype, eid), (obj, before_map) in self._updated.items():
            before: dict[str, Any] = {}
            after: dict[str, Any] = {}
            for attr_key, old_val in before_map.items():
                new_val = _json_safe(getattr(obj, attr_key))
                if old_val != new_val:
                    before[attr_key] = old_val
                    after[attr_key] = new_val
            if before or after:
                diffs.append(
                    EntityDiff(
                        entity_type=etype,
                        entity_id=eid,
                        op="UPDATE",
                        before=before,
                        after=after,
                    )
                )
                if (
                    isinstance(obj, WorkItem)
                    and before.get("status") in ("OPEN", "IN_PROGRESS")
                    and after.get("status") in ("COMPLETED", "REJECTED")
                ):
                    replied_work_items.append(_json_safe(obj.to_dict(mask=False)))

        for (etype, eid), snap in self._deleted.items():
            diffs.append(
                EntityDiff(
                    entity_type=etype,
                    entity_id=eid,
                    op="DELETE",
                    before=_json_safe(snap),
                    after={},
                )
            )

        return diffs, created_open_items, replied_work_items


def _extract_session_diffs(session: Session) -> tuple[list[EntityDiff], list[dict[str, Any]]]:
    """Extract exact diffs + newly created OPEN WorkItems for Post-Commit push dispatch."""
    tracker = _TxChangeTracker()
    diffs, created_open, _ = tracker.finalize(session)
    return diffs, created_open


def _validate_fsm_transitions(
    diffs: Sequence[EntityDiff],
    ontology: Ontology,
    *,
    status_writes: Sequence[tuple[Any, str, Any, Any]] = (),
    created_keys: Sequence[tuple[str, str]] | set[tuple[str, str]] | frozenset[tuple[str, str]] = (),
) -> None:
    created_set = set(created_keys)
    for d in diffs:
        cls = ontology.entities.get(d.entity_type)
        if cls is None:
            continue
        transitions = cls.__oo_transitions__
        if not transitions:
            continue
        st_field = cls.__oo_status_field__
        if d.op == "CREATE":
            st = d.after.get(st_field)
            if st not in transitions:
                raise InvariantError(
                    f"{d.entity_type}:{d.entity_id} invalid initial status {st!r}",
                    code="ILLEGAL_INITIAL_STATUS",
                )
        elif d.op == "UPDATE" and st_field in d.after:
            old_st = d.before.get(st_field)
            new_st = d.after.get(st_field)
            allowed = transitions.get(old_st, ())
            if new_st not in allowed:
                raise InvariantError(
                    f"{d.entity_type}:{d.entity_id} illegal FSM transition {old_st!r} -> {new_st!r}",
                    code="ILLEGAL_FSM_TRANSITION",
                )

    if status_writes:
        first_seen: dict[int, tuple[Entity, str, Any]] = {}
        for obj, st_field, old_val, _new_val in status_writes:
            if not isinstance(obj, Entity):
                continue
            oid = id(obj)
            if oid not in first_seen:
                first_seen[oid] = (obj, st_field, old_val)
        for obj, st_field, first_old_st in first_seen.values():
            cls = type(obj)
            if cls.__name__ not in ontology.entities:
                continue
            transitions = cls.__oo_transitions__
            if not transitions or st_field != cls.__oo_status_field__:
                continue
            key = (cls.__name__, str(obj.primary_key_value()))
            if key in created_set:
                continue
            final_st = getattr(obj, st_field, None)
            allowed = transitions.get(first_old_st, ())
            if final_st not in allowed:
                raise InvariantError(
                    f"{cls.__name__}:{key[1]} illegal FSM transition {first_old_st!r} -> {final_st!r}",
                    code="ILLEGAL_FSM_TRANSITION",
                )


class _ReadOnlyEntityView:
    """Read-only proxy over a domain ``Entity`` inside ``@op(readonly=True)`` execution."""

    def __init__(self, obj: Entity, *, unmasked: bool) -> None:
        object.__setattr__(self, "_obj", obj)
        object.__setattr__(self, "_unmasked", unmasked)

    def __getattr__(self, name: str) -> Any:
        obj: Entity = object.__getattribute__(self, "_obj")
        unmasked: bool = object.__getattribute__(self, "_unmasked")
        cls = type(obj)
        if not unmasked and name in cls.__oo_masked__:
            return "***"
        prop = getattr(cls, name, None)
        if isinstance(prop, property) and prop.fget is not None:
            return prop.fget(self)
        if name == "primary_key_value":
            return obj.primary_key_value
        if name == "to_dict":
            return lambda *, mask=None: obj.to_dict(
                mask=(True if not unmasked else (bool(mask) if mask is not None else False))
            )
        val = getattr(obj, name)
        if isinstance(val, dict):
            return dict(val)
        if isinstance(val, list):
            return list(val)
        return val

    def __setattr__(self, name: str, value: Any) -> None:
        obj: Entity = object.__getattribute__(self, "_obj")
        raise GovernanceViolationError(
            f"Read-only Service operation cannot mutate {type(obj).__name__}.{name}",
            code="READONLY_SERVICE_MUTATION",
        )

    def __delattr__(self, name: str) -> None:
        obj: Entity = object.__getattribute__(self, "_obj")
        raise GovernanceViolationError(
            f"Read-only Service operation cannot delete attribute {type(obj).__name__}.{name}",
            code="READONLY_SERVICE_MUTATION",
        )

    def __repr__(self) -> str:
        obj: Entity = object.__getattribute__(self, "_obj")
        return f"<ReadOnlyView {type(obj).__name__}:{obj.primary_key_value()}>"


class _ReadOnlySessionContext:
    """Concrete ``ReadContext`` backed by a read-only SQLAlchemy Session."""

    def __init__(self, runtime: "OntologyRuntime", session: Session, actor: Actor) -> None:
        self._runtime = runtime
        self._session = session
        self.actor = actor
        self.ontology = runtime.ontology
        self._staged_outbox: list[dict[str, Any]] = []
        self._allocated_ids: dict[type[Entity], set[str]] = {}

    @property
    def now(self) -> datetime:
        return self._runtime.clock.now

    def _wrap(self, obj: TEntity) -> Any:
        return _ReadOnlyEntityView(obj, unmasked=self.actor.unmasked)

    def get(self, entity_cls: type[TEntity], pk: Any) -> Any:
        obj = self._session.get(entity_cls, pk)
        if obj is None or not self._runtime._rls_allows(self.actor, obj, session=self._session):
            return None
        return self._wrap(obj)

    def require(self, entity_cls: type[TEntity], pk: Any) -> Any:
        obj = self.get(entity_cls, pk)
        if obj is None:
            raise NotFoundError(f"{entity_cls.__name__}:{pk} not found")
        return obj

    def follow(self, entity: Any, ref_field: str) -> Any:
        raw = object.__getattribute__(entity, "_obj") if isinstance(entity, _ReadOnlyEntityView) else entity
        target_name = type(raw).__oo_refs__.get(ref_field)
        if not target_name:
            raise ValueError(f"{type(raw).__name__}.{ref_field} is not a Ref[T] field")
        target_cls = self.ontology.entities.get(target_name)
        if target_cls is None:
            raise NotFoundError(f"Referenced entity type {target_name!r} is not registered")
        return self.require(target_cls, getattr(raw, ref_field))

    def query(self, entity_cls: type[TEntity], **filters: Any) -> list[Any]:
        self._runtime._check_no_masked_filter(entity_cls, filters)
        stmt = select(entity_cls)
        for col_name, val in filters.items():
            stmt = stmt.where(getattr(entity_cls, col_name) == val)
        rows = list(self._session.scalars(stmt).all())
        return [self._wrap(r) for r in rows if self._runtime._rls_allows(self.actor, r, session=self._session)]


class _SessionTxContext:
    """Concrete ``TxContext`` backed by an active SQLAlchemy 2.0 Session."""

    def __init__(self, runtime: "OntologyRuntime", session: Session, actor: Actor) -> None:
        self._runtime = runtime
        self._session = session
        self.actor = actor
        self.ontology = runtime.ontology
        self._staged_outbox: list[dict[str, Any]] = []
        self._allocated_ids: dict[type[Entity], set[str]] = {}

    @property
    def now(self) -> datetime:
        return self._runtime.clock.now

    def get(self, entity_cls: type[TEntity], pk: Any) -> TEntity | None:
        obj = self._session.get(entity_cls, pk)
        if obj is not None and not self._runtime._rls_allows(self.actor, obj, session=self._session):
            return None
        return obj

    def require(self, entity_cls: type[TEntity], pk: Any) -> TEntity:
        obj = self.get(entity_cls, pk)
        if obj is None:
            raise NotFoundError(f"{entity_cls.__name__}:{pk} not found")
        return obj

    def follow(self, entity: Entity, ref_field: str) -> Entity:
        target_name = type(entity).__oo_refs__.get(ref_field)
        if not target_name:
            raise ValueError(f"{type(entity).__name__}.{ref_field} is not a Ref[T] field")
        target_cls = self.ontology.entities.get(target_name)
        if target_cls is None:
            raise NotFoundError(f"Referenced entity type {target_name!r} is not registered")
        return self.require(target_cls, getattr(entity, ref_field))

    def query(self, entity_cls: type[TEntity], **filters: Any) -> list[TEntity]:
        self._runtime._check_no_masked_filter(entity_cls, filters)
        stmt = select(entity_cls)
        for col_name, val in filters.items():
            stmt = stmt.where(getattr(entity_cls, col_name) == val)
        rows = list(self._session.scalars(stmt).all())
        return [r for r in rows if self._runtime._rls_allows(self.actor, r, session=self._session)]

    def next_id(self, entity_cls: type[Entity], *, prefix: str = "") -> str:
        """Generate a collision-free sequential ID (supports ``{YYYY}/{YY}/{MM}``) inside this transaction."""
        alloc = self._allocated_ids.setdefault(entity_cls, set())
        new_id = self._runtime.generate_next_id(
            entity_cls,
            prefix=prefix,
            session=self._session,
            extra_existing=alloc,
        )
        alloc.add(new_id)
        return new_id

    def generate_id(self, entity_cls: type[Entity], *, prefix: str = "") -> str:
        """Alias for ``next_id``: generate a collision-free sequential ID for ``entity_cls``."""
        if not (isinstance(entity_cls, type) and issubclass(entity_cls, Entity)):
            raise TypeError(
                f"tx.generate_id() 必须传入 Entity 实体类（如 tx.generate_id(LabBooking)），"
                f"不能直接传入 {type(entity_cls).__name__} ({entity_cls!r})；如需自定义前缀请传 prefix=..."
            )
        return self.next_id(entity_cls, prefix=prefix)

    def add(self, *entities: Entity) -> None:
        for obj in entities:
            if type(obj).__name__ not in self.ontology.entities:
                raise GovernanceViolationError(
                    f"Entity {type(obj).__name__!r} is not registered in ontology {self.ontology.name!r}"
                )
            pk_name = type(obj).primary_key_name()
            pk_meta = type(obj).__oo_fields__.get(pk_name)
            if pk_meta is not None and pk_meta.auto_generate and not str(getattr(obj, pk_name, "") or "").strip():
                setattr(obj, pk_name, self.next_id(type(obj)))
            if isinstance(obj, WorkItem):
                obj.created_at = self._runtime.clock.now
                scope = dict(getattr(obj, "rls_scope", None) or {})
                for col in type(obj).__oo_rls__:
                    val = getattr(obj, col, None)
                    if val is not None and col not in scope:
                        scope[col] = str(val)
                for k, v in self.actor.rls_tags.items():
                    scope.setdefault(str(k), str(v))
                obj.rls_scope = scope
            elif isinstance(obj, WorkItemGroup):
                obj.created_at = self._runtime.clock.now
                if not str(getattr(obj, "from_role", "") or "").strip() and self.actor.role:
                    obj.from_role = self.actor.role
                scope = dict(getattr(obj, "rls_scope", None) or {})
                for k, v in self.actor.rls_tags.items():
                    scope.setdefault(str(k), str(v))
                obj.rls_scope = scope
            if not self._runtime._rls_allows(self.actor, obj, session=self._session):
                scope_desc = "，".join(f"{k}={v}" for k, v in self.actor.rls_tags.items()) if self.actor.rls_tags else "未分配"
                raise PermissionDeniedError(
                    f"当前岗位无权写入数据范围之外的记录（当前数据范围：{scope_desc}），请核对所属区域/分部是否正确",
                    code="RLS_WRITE_FORBIDDEN",
                )
            self._session.add(obj)

    def save(self, *entities: Entity) -> None:
        for obj in entities:
            if obj not in self._session:
                self.add(obj)

    def delete(self, *entities: Entity) -> None:
        for obj in entities:
            if not self._runtime._rls_allows(self.actor, obj, session=self._session):
                raise PermissionDeniedError(
                    f"Actor {self.actor.actor_id!r} cannot delete {type(obj).__name__} outside RLS scope {self.actor.rls_tags!r}",
                    code="RLS_WRITE_FORBIDDEN",
                )
            self._session.delete(obj)

    def emit_service_call(
        self,
        target: type[ServiceInterface] | str,
        operation: str,
        *,
        params: Mapping[str, Any] | None = None,
        idempotency_key: str | None = None,
        dead_letter_role: str = "",
        max_retries: int = 3,
        rls_scope: Mapping[str, str] | None = None,
    ) -> str:
        """Stage a symbolic asynchronous ``ServiceInterface.@op`` command in ``ontology_outbox``."""
        svc_name = target.__name__ if isinstance(target, type) else str(target)
        svc_spec = self.ontology.service_interfaces.get(svc_name)
        if svc_spec is None:
            raise NotFoundError(
                f"Unknown external ServiceInterface {svc_name!r} for ServiceOutbox",
                code="UNKNOWN_SERVICE",
            )
        op_spec = svc_spec.operations.get(operation)
        if op_spec is None:
            raise NotFoundError(
                f"Unknown operation {svc_name}.{operation} for ServiceOutbox",
                code="UNKNOWN_OPERATION",
            )
        if op_spec.readonly:
            raise GovernanceViolationError(
                f"{svc_name}.{operation} is @readonly; call sdk.call_readonly() instead of ServiceOutbox",
                code="READONLY_OP_USE_CALL_READONLY",
            )
        if dead_letter_role and dead_letter_role not in self.ontology.roles:
            raise GovernanceViolationError(
                f"ServiceOutbox dead_letter_role {dead_letter_role!r} must be a declared internal Role",
                code="INVALID_DEAD_LETTER_ROLE",
            )
        raw_params = dict(params or {})
        try:
            validated = op_spec.input_model.model_validate(raw_params)
            clean_params = {k: getattr(validated, k) for k in op_spec.input_model.model_fields}
        except ValidationError as exc:
            raise InvariantError(
                f"Invalid parameters for ServiceOutbox {svc_name}.{operation}: {exc}",
                code="INVALID_PARAMS",
            ) from exc

        eff_rls = dict(self.actor.rls_tags)
        if rls_scope:
            for rk, rv in rls_scope.items():
                if rv is not None:
                    eff_rls[str(rk)] = str(rv)
        call_id = idempotency_key or f"outbox:{svc_name}:{operation}:{uuid.uuid4().hex[:12]}"
        now = self._runtime.clock.now
        rec = {
            "call_id": call_id,
            "actor_id": self.actor.actor_id,
            "actor_role": self.actor.role,
            "target": svc_name,
            "operation": operation,
            "params": _json_safe(clean_params),
            "dead_letter_role": dead_letter_role,
            "max_retries": max(1, int(max_retries)),
            "rls_tags": eff_rls,
            "created_at": now,
            "origin": "domain_commitment",
        }
        conn = self._session.connection()
        existing = conn.execute(
            select(self._runtime._outbox_tbl).where(self._runtime._outbox_tbl.c.call_id == call_id)
        ).mappings().first()
        if existing is not None:
            return call_id
        conn.execute(
            self._runtime._outbox_tbl.insert().values(
                call_id=call_id,
                actor_id=self.actor.actor_id,
                actor_role=self.actor.role,
                target=svc_name,
                operation=operation,
                params_json=json.dumps(rec["params"], ensure_ascii=False),
                status="PENDING",
                result_json="{}",
                error_code=None,
                error_message=None,
                mode="async_outbox",
                origin="domain_commitment",
                source_entity_type=None,
                source_entity_id=None,
                sync_rule_id=None,
                attempts=0,
                max_retries=rec["max_retries"],
                dead_letter_role=dead_letter_role,
                rls_tags_json=json.dumps(rec["rls_tags"], ensure_ascii=False, sort_keys=True),
                created_at=now,
                updated_at=now,
            )
        )
        self._staged_outbox.append(rec)
        return call_id


def _format_visible_tx_outputs(
    *,
    actor: Actor,
    diffs: Sequence[EntityDiff],
    staged_outbox: Sequence[Mapping[str, Any]],
    ret_val: Any,
    by_entity_masked: Mapping[str, set[str]],
    all_masked_fields: set[str],
    pre_state_snapshots: Mapping[tuple[str, str], Mapping[str, Any]] | None = None,
    auto_id_entities: Mapping[tuple[str, str], str] | None = None,
) -> tuple[str, list[EntityDiff], list[dict[str, Any]], Any]:
    """Compute raw TOCTOU diff_hash and redact diffs/outbox/return_value per PSM Transparency & @masked."""
    from ..dsl import compute_diff_hash
    from .security import redact_masked_data

    domain_outbox = [
        ob for ob in staged_outbox if str(ob.get("origin") or "domain_commitment") != "psm_sync"
    ]
    raw_diff_hash = compute_diff_hash(
        diffs,
        staged_outbox=domain_outbox,
        pre_state_snapshots=pre_state_snapshots,
        auto_id_entities=auto_id_entities,
    )

    visible_diffs = list(diffs)
    if not actor.unmasked and all_masked_fields:
        visible_diffs = []
        for d in diffs:
            ent_m = by_entity_masked.get(d.entity_type, set())
            visible_diffs.append(
                EntityDiff(
                    entity_type=d.entity_type,
                    entity_id=d.entity_id,
                    op=d.op,
                    before=redact_masked_data(
                        d.before, masked_keys=ent_m, by_entity=by_entity_masked, entity_type=d.entity_type
                    ),
                    after=redact_masked_data(
                        d.after, masked_keys=ent_m, by_entity=by_entity_masked, entity_type=d.entity_type
                    ),
                )
            )

    safe_ret = _json_safe(ret_val)
    if not actor.unmasked and all_masked_fields:
        safe_ret = redact_masked_data(safe_ret, masked_keys=all_masked_fields, by_entity=by_entity_masked)

    visible_outbox = [
        {
            "call_id": str(ob.get("call_id") or ""),
            "target": str(ob.get("target") or ""),
            "operation": str(ob.get("operation") or ""),
            "params": (
                ob.get("params") or {}
                if actor.unmasked
                else redact_masked_data(
                    ob.get("params") or {},
                    masked_keys=all_masked_fields,
                    by_entity=by_entity_masked,
                    match_sensitive_tokens=True,
                )
            ),
            "dead_letter_role": str(ob.get("dead_letter_role") or ""),
        }
        for ob in domain_outbox
    ]
    return raw_diff_hash, visible_diffs, visible_outbox, safe_ret
