"""OntologyRuntime — 100% Pure Local Brain Engine (PSM).

Key invariants enforced here:
* ZERO external network IO inside any DB transaction (no in-tx device settlement).
* ZERO ``ingest_perception`` backdoors — EVERY write passes through governed ``@action``.
* ZERO polling — new ``WorkItem``s committed to an inbox automatically push to the handler
  bound via ``runtime.bind(Target, Handler)`` AFTER the DB transaction has committed.
* First-class ``Clock`` for time/deadline-driven state transitions.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Mapping, Protocol, Sequence, TypeVar

from pydantic import BaseModel, TypeAdapter, ValidationError
from sqlalchemy import (
    Column,
    DateTime,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
    event as sa_event,
    inspect as sa_inspect,
    select,
    text,
)
from sqlalchemy.engine import Engine
from sqlalchemy.engine.url import make_url
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from ..dsl import (
    ActionResult,
    Actor,
    AgentInterface,
    AgentInterfaceSpec,
    Entity,
    EntityDiff,
    ExternalCallResult,
    Ontology,
    Role,
    Service,
    ServiceInterface,
    ServiceInterfaceSpec,
    Value,
    WorkItem,
    compute_diff_hash,
)
from ..errors import (
    GovernanceViolationError,
    InvariantError,
    NotFoundError,
    PermissionDeniedError,
    SideChannelViolationError,
)
from .clock import Clock
from .directory import ActorDirectory, ActorRecord, SQLActorDirectory, build_actors_table, resolve_session_actor
from .orm_compiler import compile_ontology_tables, runtime_metadata
from .osdk import OSDK

if TYPE_CHECKING:
    from .runner import LLMClient

TEntity = TypeVar("TEntity", bound=Entity)


class InboxHandlerProtocol(Protocol):
    """Protocol implemented by RoleRunner & peripheral Adapters bound via ``runtime.bind``."""

    def handle_work_item(self, runtime: "OntologyRuntime", work_item: dict[str, Any]) -> Any: ...


def _build_system_tables(meta: MetaData) -> tuple[Table, Table, Table]:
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
        Column("attempts", Integer, nullable=False, default=0),
        Column("max_retries", Integer, nullable=False, default=3),
        Column("dead_letter_role", String, nullable=False, default=""),
        Column("rls_tags_json", Text, nullable=False, default="{}"),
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
    return registry_tbl, ledger_tbl, outbox_tbl, webhook_tbl, actors_tbl


def _json_safe(val: Any) -> Any:
    if isinstance(val, Value):
        return val.model_dump(mode="json")
    if isinstance(val, Decimal):
        return float(val)
    if isinstance(val, (datetime, date)):
        return val.isoformat()
    if isinstance(val, BaseModel):
        return val.model_dump(mode="json")
    if isinstance(val, dict):
        return {str(k): _json_safe(v) for k, v in val.items()}
    if isinstance(val, (list, tuple, set)):
        return [_json_safe(v) for v in val]
    return val


class _TxChangeTracker:
    """Accumulates entity CREATE/UPDATE/DELETE diffs across all flushes in a single TX.

    SQLAlchemy's default ``autoflush=True`` flushes pending changes whenever an action runs
    ``tx.query(...)`` after a mutation, which resets ``session.dirty``/``history`` and
    ``session.new``. Listening to ``before_flush`` preserves the true pre-TX baseline and every
    newly created ``WorkItem`` regardless of query/write interleaving inside ``@action``.
    """

    def __init__(self) -> None:
        self._created: dict[tuple[str, str], Entity] = {}
        self._updated: dict[tuple[str, str], tuple[Entity, dict[str, Any]]] = {}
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
            for col in state.mapper.column_attrs:
                attr_key = col.key
                if attr_key == "_entity_type":
                    continue
                hist = state.attrs[attr_key].history
                if hist.has_changes() and attr_key not in before_map:
                    old_val = hist.deleted[0] if hist.deleted else None
                    before_map[attr_key] = _json_safe(old_val)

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
            snap = obj.to_dict(mask=False)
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
                    replied_work_items.append(obj.to_dict(mask=False))

        for (etype, eid), snap in self._deleted.items():
            diffs.append(
                EntityDiff(
                    entity_type=etype,
                    entity_id=eid,
                    op="DELETE",
                    before=snap,
                    after={},
                )
            )

        return diffs, created_open_items, replied_work_items


def _extract_session_diffs(session: Session) -> tuple[list[EntityDiff], list[dict[str, Any]]]:
    """Extract exact diffs + newly created OPEN WorkItems for Post-Commit push dispatch."""
    tracker = _TxChangeTracker()
    diffs, created_open, _ = tracker.finalize(session)
    return diffs, created_open


def _validate_fsm_transitions(diffs: Sequence[EntityDiff], ontology: Ontology) -> None:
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
            if old_st != new_st:
                allowed = transitions.get(old_st, ())
                if new_st not in allowed:
                    raise InvariantError(
                        f"{d.entity_type}:{d.entity_id} illegal FSM transition {old_st!r} -> {new_st!r}",
                        code="ILLEGAL_FSM_TRANSITION",
                    )


class _ReadOnlyEntityView:
    """Read-only proxy over a domain ``Entity`` inside ``@query`` execution.

    Enforces two security invariants simultaneously:
    * Masked fields are redacted to ``"***"`` when ``not unmasked``.
    * Any attempt to mutate an attribute raises ``GovernanceViolationError('READONLY_QUERY_MUTATION')``.
    """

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
            return lambda *, mask=None: obj.to_dict(mask=(not unmasked) if mask is None else bool(mask))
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

    @property
    def now(self) -> datetime:
        return self._runtime.clock.now

    def _wrap(self, obj: TEntity) -> Any:
        return _ReadOnlyEntityView(obj, unmasked=self.actor.unmasked)

    def get(self, entity_cls: type[TEntity], pk: Any) -> Any:
        obj = self._session.get(entity_cls, pk)
        if obj is None or not self._runtime._rls_allows(self.actor, obj):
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
        return [self._wrap(r) for r in rows if self._runtime._rls_allows(self.actor, r)]


class _SessionTxContext:
    """Concrete ``TxContext`` backed by an active SQLAlchemy 2.0 Session."""

    def __init__(self, runtime: "OntologyRuntime", session: Session, actor: Actor) -> None:
        self._runtime = runtime
        self._session = session
        self.actor = actor
        self.ontology = runtime.ontology
        self._staged_outbox: list[dict[str, Any]] = []

    @property
    def now(self) -> datetime:
        return self._runtime.clock.now

    def get(self, entity_cls: type[TEntity], pk: Any) -> TEntity | None:
        obj = self._session.get(entity_cls, pk)
        if obj is not None and not self._runtime._rls_allows(self.actor, obj):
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
        return [r for r in rows if self._runtime._rls_allows(self.actor, r)]

    def next_id(self, entity_cls: type[Entity], *, prefix: str = "") -> str:
        """Generate a collision-free sequential ID (supports ``{YYYY}/{YY}/{MM}``) inside this transaction."""
        return self._runtime.generate_next_id(entity_cls, prefix=prefix)

    def generate_id(self, entity_cls: type[Entity], *, prefix: str = "") -> str:
        """Alias for ``next_id``: generate a collision-free sequential ID for ``entity_cls``."""
        return self._runtime.generate_next_id(entity_cls, prefix=prefix)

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
            if not self._runtime._rls_allows(self.actor, obj):
                raise PermissionDeniedError(
                    f"Actor {self.actor.actor_id!r} cannot write {type(obj).__name__} outside RLS scope {self.actor.rls_tags!r}",
                    code="RLS_WRITE_FORBIDDEN",
                )
            self._session.add(obj)

    def save(self, *entities: Entity) -> None:
        for obj in entities:
            if obj not in self._session:
                self.add(obj)

    def delete(self, *entities: Entity) -> None:
        for obj in entities:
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
    ) -> str:
        """Stage a symbolic asynchronous ``ServiceInterface.@op`` command in ``ontology_outbox``.

        Committed atomically with the entity transaction and dispatched strictly Post-Commit
        (ZERO in-transaction external IO; never pollutes A2A ``work_items``).
        """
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
            "rls_tags": dict(self.actor.rls_tags),
            "created_at": now,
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


class OntologyRuntime:
    """Pure local PSM runtime: SQLAlchemy 2.0 + OSDK + Post-Commit Push Bus + Clock + DI bind."""

    def __init__(
        self,
        ontology: Ontology,
        *,
        db_url: str = "sqlite:///:memory:",
        auto_dispatch: bool = True,
        max_dispatch_depth: int = 16,
        start_time: datetime | None = None,
        strict_schema: bool = True,
        sync_agent_timeout_seconds: float | None = 30.0,
    ) -> None:
        self.ontology = ontology
        self.db_url = db_url
        self.auto_dispatch = auto_dispatch
        self._max_dispatch_depth = max_dispatch_depth
        self._dispatch_depth = 0
        self._in_tx_depth = 0
        self._strict_schema = strict_schema
        self.sync_agent_timeout_seconds = sync_agent_timeout_seconds

        url_obj = make_url(db_url)
        self._is_file_sqlite = bool(
            url_obj.drivername.startswith("sqlite")
            and url_obj.database
            and url_obj.database != ":memory:"
            and "mode=memory" not in db_url
        )
        if self._is_file_sqlite and url_obj.database:
            Path(url_obj.database).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)

        engine_kwargs: dict[str, Any] = {"future": True}
        if url_obj.drivername.startswith("sqlite"):
            engine_kwargs["connect_args"] = {"check_same_thread": False}
            if not self._is_file_sqlite:
                engine_kwargs["poolclass"] = StaticPool
        self.engine: Engine = create_engine(db_url, **engine_kwargs)
        if self._is_file_sqlite:
            @sa_event.listens_for(self.engine, "connect")
            def _configure_sqlite_pragmas(dbapi_conn: Any, _conn_record: Any) -> None:
                cur = dbapi_conn.cursor()
                try:
                    cur.execute("PRAGMA journal_mode=WAL")
                    cur.execute("PRAGMA busy_timeout=5000")
                    cur.execute("PRAGMA foreign_keys=ON")
                finally:
                    cur.close()

        self._session_factory = sessionmaker(bind=self.engine, expire_on_commit=False, future=True)
        self._sys_meta = MetaData()
        (
            self._registry_tbl,
            self._ledger_tbl,
            self._outbox_tbl,
            self._webhook_tbl,
            self._actors_tbl,
        ) = _build_system_tables(self._sys_meta)
        self._actor_directory: ActorDirectory = SQLActorDirectory(self, self._actors_tbl)
        self.require_registered_actors: bool = False

        # Dependency Injection bindings: target_name -> RoleRunner | ServiceAdapter | AgentAdapter
        self._bindings: dict[str, Any] = {}
        self._sandbox_isolated: bool = False
        self._sandbox_allow_readonly: bool = True
        self.sandbox_intercepted_calls: list[dict[str, Any]] = []
        self.gateway: Any = None
        self._commit_listeners: list[Callable[[ActionResult], None]] = []
        self.dispatch_log: list[dict[str, Any]] = []
        self.failed_dispatches: list[dict[str, Any]] = []
        self.reply_log: list[dict[str, Any]] = []
        self.outbox_log: list[dict[str, Any]] = []

        self._init_schema()
        self.clock = Clock(self, start_time=start_time)
        # Auto-register pure-PIM declarative schedules (e.g. 48h SLA escalation scans)
        for sname, sspec in self.ontology.schedules.items():
            self.clock.schedule_every(
                timedelta(seconds=sspec.interval_seconds),
                actor=Actor(actor_id=f"system:clock:{sname}", role=sspec.role, rls_tags=dict(sspec.rls_tags)),
                action=sspec.action_name,
                job_key=f"pim_schedule:{sname}",
            )

    def close(self) -> None:
        """Dispose underlying DB engine connections cleanly."""
        self.engine.dispose()

    @property
    def actors(self) -> ActorDirectory:
        """Runtime IAM ActorDirectory (built-in ``ontology_actors`` table or plugged enterprise directory)."""
        return self._actor_directory

    def bind_actor_directory(
        self,
        directory: ActorDirectory,
        *,
        require_registered: bool = False,
    ) -> None:
        """Bind a Day-2 enterprise IAM directory adapter (Feishu / WeCom / LDAP / Okta) without touching PIM."""
        self._actor_directory = directory
        self.require_registered_actors = require_registered

    def resolve_actor(
        self,
        actor_ref: str | None,
        *,
        target_name: str,
        target_kind: str = "role",
    ) -> ActorRecord | None:
        eff_kind = "organ" if target_kind == "organ" else "role"
        return resolve_session_actor(
            self._actor_directory,
            actor_ref,
            target_name=target_name,
            target_kind=eff_kind,  # type: ignore[arg-type]
            require_registered=self.require_registered_actors,
        )

    def __enter__(self) -> "OntologyRuntime":
        return self

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        self.close()

    def generate_next_id(self, entity_cls: type[Entity], *, prefix: str = "") -> str:
        """Generate a collision-free sequential ID across the full entity table.

        Supports dynamic date placeholders (``{YYYY}``, ``{YY}``, ``{MM}``) in ``id_prefix``
        and infers the dominant existing ``<PREFIX>-<SEQ>`` pattern when no explicit prefix is configured.
        """
        import re as _re
        from collections import Counter as _Counter

        pk_name = entity_cls.primary_key_name()
        pk_meta = entity_cls.__oo_fields__.get(pk_name)
        eff_prefix = prefix or (pk_meta.id_prefix if pk_meta and pk_meta.id_prefix else "")
        now_dt = self.clock.now
        if eff_prefix:
            eff_prefix = (
                eff_prefix.replace("{YYYY}", f"{now_dt.year:04d}")
                .replace("{YY}", f"{now_dt.year % 100:02d}")
                .replace("{MM}", f"{now_dt.month:02d}")
            )
        with self._session_factory() as session:
            existing = {str(getattr(row, pk_name, "")) for row in session.query(entity_cls).all()}
        if not eff_prefix and existing:
            pat_counts: _Counter[str] = _Counter()
            for eid in existing:
                m = _re.match(r"^([A-Za-z][A-Za-z0-9_-]*-)(\d+)$", eid)
                if m:
                    pat_counts[m.group(1)] += 1
            if pat_counts:
                eff_prefix = pat_counts.most_common(1)[0][0]
        if not eff_prefix:
            base = pk_name[:-3] if pk_name.endswith("_id") and len(pk_name) > 3 else pk_name
            eff_prefix = base[0].upper() if base else entity_cls.__name__[0].upper()
        stem = eff_prefix if eff_prefix.endswith(("-", "_")) else f"{eff_prefix}-"
        max_seq = 0
        for eid in existing:
            if eid.startswith(stem):
                tail = eid[len(stem) :]
                if tail.isdigit():
                    max_seq = max(max_seq, int(tail))
        seq = max_seq + 1
        while True:
            cand = f"{stem}{seq:03d}"
            if cand not in existing:
                return cand
            seq += 1

    # -- Dependency Injection & Factories ----------------------------------
    def osdk(self, actor: Actor) -> OSDK:
        """Create an Actor-bound OSDK client — the sole write/read gateway."""
        return OSDK(self, actor)

    def bind(self, target: type[Role] | type[ServiceInterface] | type[AgentInterface] | str, handler: Any) -> None:
        """Bind a PIM Role, ServiceInterface, or AgentInterface to a concrete Runtime implementation."""
        name = target.__name__ if isinstance(target, type) else str(target)

        if name in self.ontology.roles:
            self._bindings[name] = handler
            return

        if name in self.ontology.service_interfaces:
            spec = self.ontology.service_interfaces[name]
            if hasattr(handler, "attach_spec"):
                handler.attach_spec(spec)
            if self._sandbox_isolated:
                from .adapters import SandboxAdapterGuard

                if not isinstance(handler, SandboxAdapterGuard):
                    handler = SandboxAdapterGuard(
                        handler,
                        target_name=name,
                        kind="service_interface",
                        intercept_log=self.sandbox_intercepted_calls,
                        allow_readonly=self._sandbox_allow_readonly,
                    )
            self._bindings[name] = handler
            return

        if name in self.ontology.agent_interfaces:
            spec = self.ontology.agent_interfaces[name]
            # Legacy compatibility: enforce trust match only when BOTH sides explicitly set trust
            handler_trust = getattr(handler, "trust", None)
            if handler_trust is not None and spec.trust is not None and handler_trust != spec.trust:
                raise GovernanceViolationError(
                    f"Trust boundary mismatch: AgentInterface {name!r} declares trust={spec.trust!r}, "
                    f"cannot bind adapter with trust={handler_trust!r}",
                    code="TRUST_BOUNDARY_MISMATCH",
                )
            if hasattr(handler, "attach_spec"):
                handler.attach_spec(spec)
            if self._sandbox_isolated:
                from .adapters import SandboxAdapterGuard

                if not isinstance(handler, SandboxAdapterGuard):
                    handler = SandboxAdapterGuard(
                        handler,
                        target_name=name,
                        kind="agent_interface",
                        intercept_log=self.sandbox_intercepted_calls,
                        allow_readonly=self._sandbox_allow_readonly,
                    )
            self._bindings[name] = handler
            return

        raise NotFoundError(
            f"Target {name!r} is not a registered Role, ServiceInterface, or AgentInterface",
            code="UNKNOWN_BIND_TARGET",
        )

    def bind_human_role(self, role_ref: type[Role] | str) -> "OntologyRuntime":
        """Bind an internal Role as a passive human-in-the-loop inbox (zero autonomous LLM execution)."""
        from .adapters import HumanInboxAdapter

        role_name = role_ref.__name__ if isinstance(role_ref, type) else str(role_ref)
        if role_name not in self.ontology.roles:
            raise NotFoundError(f"Unknown Role {role_name!r} in ontology {self.ontology.name!r}")
        return self.bind(role_name, HumanInboxAdapter(role_name=role_name))

    def bind_role(
        self,
        role: type[Role] | str,
        llm: Any | None = None,
        *,
        model: Any | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        rls_tags: dict[str, str] | None = None,
        max_turns: int = 8,
    ) -> Any:
        """Bind an internal ``Role`` — defaults to official OpenAI Agents SDK (``OpenAIAgentsRoleRunner``).

        * ``runtime.bind_role(MyRole)``: binds an ``OpenAIAgentsRoleRunner`` that lazily resolves
          DeepSeek / configured OpenAI-compatible credentials on invocation (safe for offline wiring).
        * ``runtime.bind_role(MyRole, model=...)``: binds an ``OpenAIAgentsRoleRunner`` with an
          explicit ``agents.Model`` or model name string (plus optional ``api_key`` / ``base_url``).
        * ``runtime.bind_role(MyRole, fake_llm)``: when ``fake_llm`` implements ``.complete(...)``
          (offline deterministic ``LLMClient`` stub), wraps it in the lightweight offline ``RoleRunner``
          for fast deterministic unit tests.
        """
        if llm is not None and hasattr(llm, "handle_work_item"):
            self.bind(role, llm)
            return llm

        if llm is not None and hasattr(llm, "complete") and model is None:
            from .runner import RoleRunner

            runner = RoleRunner(llm, default_rls_tags=rls_tags)
            self.bind(role, runner)
            return runner

        from .openai_agents import OpenAIAgentsRoleRunner

        target_model = model if model is not None else llm
        if isinstance(target_model, str):
            runner = OpenAIAgentsRoleRunner(
                model=None,
                model_name=target_model,
                api_key=api_key,
                base_url=base_url,
                default_rls_tags=rls_tags,
                max_turns=max_turns,
            )
        else:
            runner = OpenAIAgentsRoleRunner(
                model=target_model,
                api_key=api_key,
                base_url=base_url,
                default_rls_tags=rls_tags,
                max_turns=max_turns,
            )
        self.bind(role, runner)
        return runner

    def enable_sandbox_isolation(self, *, allow_readonly: bool = True) -> None:
        """Hard-circuit-break all bound external ServiceInterface & AgentInterface write side effects."""
        from .adapters import SandboxAdapterGuard

        self._sandbox_isolated = True
        self._sandbox_allow_readonly = allow_readonly
        for name, handler in list(self._bindings.items()):
            if isinstance(handler, SandboxAdapterGuard):
                continue
            if name in self.ontology.service_interfaces:
                self._bindings[name] = SandboxAdapterGuard(
                    handler,
                    target_name=name,
                    kind="service_interface",
                    intercept_log=self.sandbox_intercepted_calls,
                    allow_readonly=allow_readonly,
                )
            elif name in self.ontology.agent_interfaces:
                self._bindings[name] = SandboxAdapterGuard(
                    handler,
                    target_name=name,
                    kind="agent_interface",
                    intercept_log=self.sandbox_intercepted_calls,
                    allow_readonly=allow_readonly,
                )

    def get_binding(self, target: type | str) -> Any | None:
        name = target.__name__ if isinstance(target, type) else str(target)
        return self._bindings.get(name)

    def unbound_targets(self) -> dict[str, list[str]]:
        """Return wiring checklist of PIM Roles, ServiceInterfaces & AgentInterfaces not yet bound."""
        return {
            "roles": sorted(r for r in self.ontology.roles if r not in self._bindings),
            "service_interfaces": sorted(s for s in self.ontology.service_interfaces if s not in self._bindings),
            "agent_interfaces": sorted(a for a in self.ontology.agent_interfaces if a not in self._bindings),
        }

    def verify_wiring(
        self,
        *,
        require_all_roles: bool = True,
        require_all_services: bool = True,
        require_all_agents: bool = True,
    ) -> dict[str, Any]:
        """Static AI-FDE pre-flight gate ensuring every declared interface & role is properly wired."""
        errors: list[str] = []
        unbound = self.unbound_targets()

        if require_all_roles and unbound["roles"]:
            errors.append(f"Unbound Roles: {unbound['roles']}")
        if require_all_services and unbound["service_interfaces"]:
            errors.append(f"Unbound ServiceInterfaces: {unbound['service_interfaces']}")
        if require_all_agents and unbound["agent_interfaces"]:
            errors.append(f"Unbound AgentInterfaces: {unbound['agent_interfaces']}")

        # Verify every declared operation on bound ServiceAdapters is implemented
        for svc_name, spec in self.ontology.service_interfaces.items():
            handler = self._bindings.get(svc_name)
            if handler is None:
                continue
            if hasattr(handler, "_resolve_fn"):
                for op_name in spec.operations:
                    try:
                        handler._resolve_fn(op_name)
                    except KeyError:
                        errors.append(f"ServiceInterface {svc_name!r} missing handler for operation {op_name!r}")

        # Re-verify trust boundary alignment on bound AgentInterfaces
        for ag_name, spec in self.ontology.agent_interfaces.items():
            handler = self._bindings.get(ag_name)
            if handler is None:
                continue
            h_trust = getattr(handler, "trust", None)
            if h_trust is not None and h_trust != spec.trust:
                errors.append(
                    f"AgentInterface {ag_name!r} trust mismatch: expected {spec.trust!r}, got {h_trust!r}"
                )

        if errors:
            raise GovernanceViolationError(
                "Runtime wiring verification failed:\n- " + "\n- ".join(errors),
                code="WIRING_VERIFICATION_FAILED",
            )

        return {
            "ok": True,
            "bound_roles": sorted(r for r in self.ontology.roles if r in self._bindings),
            "bound_services": sorted(s for s in self.ontology.service_interfaces if s in self._bindings),
            "bound_agents": sorted(a for a in self.ontology.agent_interfaces if a in self._bindings),
            "public_services": sorted(self.ontology.public_services.keys()),
            "public_roles": sorted(self.ontology.public_roles.keys()),
        }

    def on_commit(self, listener: Callable[[ActionResult], None]) -> None:
        """Register a read-only Post-Commit listener (runs outside the DB transaction)."""
        self._commit_listeners.append(listener)

    def sandbox_intercepts(self) -> list[dict[str, Any]]:
        """Return a snapshot list of external write calls blocked by sandbox isolation."""
        return list(self.sandbox_intercepted_calls)

    def attach_gateway(self, gateway: Any) -> Any:
        """Attach a configured ``RuntimeGateway`` to this runtime for FDE pre-flight verification."""
        self.gateway = gateway
        return gateway

    # -- Schema compilation & bootstrap ------------------------------------
    def _read_registry_json(self, key: str) -> dict[str, Any] | None:
        existing_tables = set(sa_inspect(self.engine).get_table_names())
        if "ontology_registry" not in existing_tables:
            return None
        with self.engine.connect() as conn:
            row = conn.execute(
                select(self._registry_tbl.c.payload_json).where(self._registry_tbl.c.key == key)
            ).first()
            if row is None:
                return None
            return dict(json.loads(row[0]))

    def _write_registry_json(self, key: str, payload: Mapping[str, Any]) -> None:
        now = datetime.now(timezone.utc)
        payload_json = json.dumps(dict(payload), ensure_ascii=False, sort_keys=True, default=str)
        with self.engine.begin() as conn:
            conn.execute(self._registry_tbl.delete().where(self._registry_tbl.c.key == key))
            conn.execute(
                self._registry_tbl.insert().values(
                    key=key,
                    payload_json=payload_json,
                    updated_at=now,
                )
            )

    def _check_schema_drift(self, entity_tables: Sequence[Table], current_desc: Mapping[str, Any]) -> None:
        insp = sa_inspect(self.engine)
        existing_tables = set(insp.get_table_names())
        drifts: list[str] = []

        for tbl in entity_tables:
            if tbl.name not in existing_tables:
                continue
            existing_cols = {c["name"] for c in insp.get_columns(tbl.name)}
            expected_cols = {c.name for c in tbl.columns}
            missing = sorted(expected_cols - existing_cols)
            if missing:
                drifts.append(f"Table {tbl.name!r} is missing PIM column(s): {missing}")

        if "ontology_registry" in existing_tables:
            prev_desc = self._read_registry_json(self.ontology.name)
            if prev_desc and isinstance(prev_desc.get("entities"), dict):
                prev_entities: dict[str, Any] = prev_desc["entities"]
                cur_entities: dict[str, Any] = current_desc.get("entities", {})
                for ename, cur_meta in cur_entities.items():
                    prev_meta = prev_entities.get(ename)
                    if not isinstance(prev_meta, dict):
                        continue
                    prev_fields = prev_meta.get("fields", {})
                    cur_fields = cur_meta.get("fields", {})
                    if not isinstance(prev_fields, dict) or not isinstance(cur_fields, dict):
                        continue
                    for fname, prev_finfo in prev_fields.items():
                        cur_finfo = cur_fields.get(fname)
                        if cur_finfo is None:
                            drifts.append(f"Entity {ename}.{fname} was removed from PIM relative to persisted DB")
                        elif isinstance(prev_finfo, dict) and isinstance(cur_finfo, dict):
                            if prev_finfo.get("type") != cur_finfo.get("type"):
                                drifts.append(
                                    f"Entity {ename}.{fname} type changed: "
                                    f"{prev_finfo.get('type')!r} -> {cur_finfo.get('type')!r}"
                                )

        if drifts:
            raise GovernanceViolationError(
                "Persisted M0 Brain DB schema does not match current PIM model:\n- "
                + "\n- ".join(drifts)
                + "\nMigrate the persisted DB or start a fresh DB before continuing.",
                code="SCHEMA_DRIFT_DETECTED",
            )

    def _migrate_builtin_work_items_tables(self, entity_tables: Sequence[Table]) -> None:
        """Auto-backfill additive framework WorkItem columns on pre-existing persisted DBs."""
        work_item_tbl_names = {
            cls.__tablename__
            for cls in self.ontology.entities.values()
            if issubclass(cls, WorkItem) and getattr(cls, "__tablename__", None)
        }
        insp = sa_inspect(self.engine)
        existing_tables = set(insp.get_table_names())
        builtin_additive_cols = ("assignee_actor_id", "claimed_by", "reply_role")
        for tbl in entity_tables:
            if tbl.name not in work_item_tbl_names or tbl.name not in existing_tables:
                continue
            existing_cols = {c["name"] for c in insp.get_columns(tbl.name)}
            missing_builtin = [c for c in builtin_additive_cols if c in tbl.c and c not in existing_cols]
            if not missing_builtin:
                continue
            with self.engine.begin() as conn:
                for col_name in missing_builtin:
                    conn.execute(
                        text(f'ALTER TABLE "{tbl.name}" ADD COLUMN "{col_name}" VARCHAR NOT NULL DEFAULT \'\'')
                    )
                    if self.engine.dialect.name == "sqlite":
                        conn.execute(
                            text(
                                f'CREATE INDEX IF NOT EXISTS "ix_{tbl.name}_{col_name}" '
                                f'ON "{tbl.name}" ("{col_name}")'
                            )
                        )

    def _init_schema(self) -> None:
        entity_tables = compile_ontology_tables(self.ontology)
        current_desc = self.ontology.describe()
        self._migrate_builtin_work_items_tables(entity_tables)
        if self._strict_schema:
            self._check_schema_drift(entity_tables, current_desc)
        runtime_metadata().create_all(self.engine, tables=entity_tables)
        self._sys_meta.create_all(self.engine)

        # Backfill actor_rls_tags_json on pre-existing persisted ledger tables
        insp = sa_inspect(self.engine)
        existing_sys_tables = set(insp.get_table_names())
        if "ontology_ledger" in existing_sys_tables:
            ledger_cols = {c["name"] for c in insp.get_columns("ontology_ledger")}
            if "actor_rls_tags_json" not in ledger_cols:
                with self.engine.begin() as conn:
                    conn.execute(
                        text("ALTER TABLE ontology_ledger ADD COLUMN actor_rls_tags_json TEXT NOT NULL DEFAULT '{}'")
                    )
        if "ontology_outbox" in existing_sys_tables:
            outbox_cols = {c["name"] for c in insp.get_columns("ontology_outbox")}
            outbox_migrations = [
                ("mode", "VARCHAR NOT NULL DEFAULT 'sync'"),
                ("attempts", "INTEGER NOT NULL DEFAULT 0"),
                ("max_retries", "INTEGER NOT NULL DEFAULT 3"),
                ("dead_letter_role", "VARCHAR NOT NULL DEFAULT ''"),
                ("rls_tags_json", "TEXT NOT NULL DEFAULT '{}'"),
            ]
            missing_ob = [(c, ddl) for c, ddl in outbox_migrations if c not in outbox_cols]
            if missing_ob:
                with self.engine.begin() as conn:
                    for col_name, col_ddl in missing_ob:
                        conn.execute(text(f'ALTER TABLE ontology_outbox ADD COLUMN "{col_name}" {col_ddl}'))

        if self.engine.dialect.name == "sqlite":
            with self.engine.begin() as conn:
                conn.execute(
                    text(
                        """
                        CREATE TRIGGER IF NOT EXISTS trg_ledger_no_delete
                        BEFORE DELETE ON ontology_ledger
                        BEGIN
                            SELECT RAISE(ABORT, 'GOVERNANCE_VIOLATION: ontology_ledger is append-only');
                        END;
                        """
                    )
                )
                conn.execute(
                    text(
                        """
                        CREATE TRIGGER IF NOT EXISTS trg_ledger_no_update
                        BEFORE UPDATE ON ontology_ledger
                        BEGIN
                            SELECT RAISE(ABORT, 'GOVERNANCE_VIOLATION: ontology_ledger is append-only');
                        END;
                        """
                    )
                )

        self._write_registry_json(self.ontology.name, current_desc)

    def list_tables(self) -> list[str]:
        return sorted(sa_inspect(self.engine).get_table_names())

    # -- Security & Anti-Side-Channel helpers ------------------------------
    @staticmethod
    def _work_item_rls_allows(actor: Actor, rls_scope: Mapping[str, Any] | None) -> bool:
        if actor.role == "admin" or not rls_scope:
            return True
        if actor.role == "ClockDaemon" and not actor.rls_tags:
            return True
        for k, v in rls_scope.items():
            if v is None:
                continue
            sk = str(k)
            if sk not in actor.rls_tags:
                return False
            actor_v = str(actor.rls_tags[sk])
            if actor_v != str(v):
                return False
        return True

    def _rls_allows(self, actor: Actor, entity: Entity) -> bool:
        if actor.role == "admin":
            return True
        if actor.role == "ClockDaemon" and not actor.rls_tags:
            return True
        if isinstance(entity, WorkItem):
            if not self._work_item_rls_allows(actor, getattr(entity, "rls_scope", None)):
                return False
        rls_cols = type(entity).__oo_rls__
        if not rls_cols:
            return True
        for col in rls_cols:
            if col not in actor.rls_tags:
                return False
            actor_v = str(actor.rls_tags[col])
            if str(getattr(entity, col, "")) != actor_v:
                return False
        return True

    def _check_no_masked_filter(self, entity_cls: type[Entity], filters: dict[str, Any]) -> None:
        masked = entity_cls.__oo_masked__
        bad = sorted(set(filters.keys()) & masked)
        if bad:
            raise SideChannelViolationError(
                f"Filtering on masked fields {bad} of {entity_cls.__name__} is forbidden",
                code="MASKED_PREDICATE_FORBIDDEN",
            )

    def _append_ledger(
        self,
        *,
        run_id: str,
        actor: Actor,
        action_name: str,
        params: dict[str, Any],
        diffs: Sequence[EntityDiff],
        status: str,
        error_code: str | None = None,
        error_message: str | None = None,
        conn: Any = None,
    ) -> None:
        row = {
            "run_id": run_id,
            "actor_id": actor.actor_id,
            "actor_role": actor.role,
            "actor_rls_tags_json": json.dumps(dict(actor.rls_tags), sort_keys=True, ensure_ascii=False),
            "action_name": action_name,
            "params_json": json.dumps(_json_safe(params), ensure_ascii=False),
            "diff_json": json.dumps([d.model_dump(mode="json") for d in diffs], ensure_ascii=False),
            "status": status,
            "error_code": error_code,
            "error_message": error_message,
            "created_at": datetime.now(timezone.utc),
        }
        if conn is not None:
            conn.execute(self._ledger_tbl.insert().values(**row))
        else:
            with self.engine.begin() as own_conn:
                own_conn.execute(self._ledger_tbl.insert().values(**row))

    # -- Governed internal Service execution (readonly ReadContext or ACID) -
    def execute_service(
        self,
        actor: Actor,
        service_ref: type[Service] | str | Callable[..., Any],
        op_name: str | None = None,
        *,
        dry_run: bool = False,
        **kwargs: Any,
    ) -> Any:
        try:
            svc_spec, op_spec = self.ontology.resolve_service_op(service_ref, op_name)
        except KeyError as exc:
            raise NotFoundError(str(exc), code="SERVICE_OP_NOT_FOUND") from exc

        if not op_spec.readonly:
            return self.execute(actor, op_spec.full_name, dry_run=dry_run, **kwargs)

        try:
            validated = op_spec.params_model.model_validate(kwargs)
            clean_params = {k: getattr(validated, k) for k in op_spec.params_model.model_fields}
        except ValidationError as exc:
            raise InvariantError(
                f"Invalid parameters for {op_spec.full_name}: {exc}", code="INVALID_PARAMS"
            ) from exc

        with self._session_factory() as session:
            session.autoflush = False
            try:
                rx = _ReadOnlySessionContext(self, session, actor)
                call_kwargs = dict(clean_params)
                if op_spec.ctx_param_name:
                    call_kwargs[op_spec.ctx_param_name] = rx
                if op_spec.injects_actor:
                    call_kwargs["actor"] = actor
                svc_inst = svc_spec.cls()
                ret_val = getattr(svc_inst, op_spec.name)(**call_kwargs)
                if (
                    session.new
                    or session.deleted
                    or any(session.is_modified(obj, include_collections=False) for obj in session.dirty)
                ):
                    session.rollback()
                    raise GovernanceViolationError(
                        f"Read-only Service op {op_spec.full_name!r} attempted to mutate persistent state",
                        code="READONLY_SERVICE_MUTATION",
                    )
                if op_spec.return_type is not Any and op_spec.return_type is not None:
                    return TypeAdapter(op_spec.return_type).validate_python(ret_val)
                return ret_val
            finally:
                session.rollback()

    def _work_item_rls_scope(self, item_id: str) -> dict[str, str]:
        """Recover persisted RLS scope for least-privilege async WorkItem settlement."""
        with self._session_factory() as session:
            wi = session.get(WorkItem, item_id)
            if wi is None:
                return {}
            scope: dict[str, str] = {
                str(k): str(v) for k, v in (getattr(wi, "rls_scope", None) or {}).items() if v is not None
            }
            for col in type(wi).__oo_rls__:
                val = getattr(wi, col, None)
                if val is not None:
                    scope.setdefault(col, str(val))
            return scope

    # -- Pure local governed execution engine (ZERO external IO in TX!) ----
    def execute(
        self,
        actor: Actor,
        action_ref: str | Callable[..., Any],
        *,
        dry_run: bool = False,
        expected_diff_hash: str | None = None,
        **kwargs: Any,
    ) -> ActionResult:
        run_id = f"run_{uuid.uuid4().hex[:12]}"
        try:
            spec = self.ontology.resolve_action(action_ref)
        except KeyError as exc:
            raise NotFoundError(str(exc), code="ACTION_NOT_FOUND") from exc

        action_name = spec.name
        role_spec = self.ontology.roles.get(actor.role)

        if spec.entity_cls is None:
            if not self.ontology.is_role_allowed(actor.role, spec, role_spec=role_spec):
                err = PermissionDeniedError(
                    f"Role {actor.role!r} is not allowed to invoke {action_name!r}"
                )
                if not dry_run:
                    self._append_ledger(
                        run_id=run_id,
                        actor=actor,
                        action_name=action_name,
                        params=kwargs,
                        diffs=(),
                        status="REJECTED",
                        error_code=err.code,
                        error_message=str(err),
                    )
                setattr(err, "run_id", run_id)
                raise err

        try:
            validated = spec.params_model.model_validate(kwargs)
            clean_params = {k: getattr(validated, k) for k in spec.params_model.model_fields}
        except ValidationError as exc:
            err = InvariantError(f"Invalid parameters for {action_name}: {exc}", code="INVALID_PARAMS")
            if not dry_run:
                self._append_ledger(
                    run_id=run_id,
                    actor=actor,
                    action_name=action_name,
                    params=kwargs,
                    diffs=(),
                    status="REJECTED",
                    error_code=err.code,
                    error_message=str(err),
                )
            setattr(err, "run_id", run_id)
            raise err from exc

        created_open_items: list[dict[str, Any]] = []
        result: ActionResult

        # Pure local DB transaction — NEVER holds a DB lock across external network calls!
        with self._session_factory() as session:
            self._in_tx_depth += 1
            try:
                with session.begin():
                    savepoint = session.begin_nested()
                    tx = _SessionTxContext(self, session, actor)
                    tracker = _TxChangeTracker()
                    sa_event.listen(session, "before_flush", tracker.capture)
                    try:
                        if spec.entity_cls is not None and spec.method_name is not None:
                            pk_name = spec.entity_cls.primary_key_name()
                            pk_val = clean_params.pop(pk_name)
                            instance = session.get(spec.entity_cls, pk_val)
                            if instance is None or not self._rls_allows(actor, instance):
                                raise NotFoundError(
                                    f"{spec.entity_cls.__name__}:{pk_val} not found",
                                    code="ENTITY_NOT_FOUND",
                                )
                            runtime_action_name = f"{type(instance).__name__}.{spec.method_name}"
                            eff_spec = self.ontology.actions.get(runtime_action_name, spec)
                            action_name = eff_spec.name
                            if not self.ontology.is_role_allowed(actor.role, eff_spec, role_spec=role_spec):
                                raise PermissionDeniedError(
                                    f"Role {actor.role!r} is not allowed to invoke {eff_spec.name!r}"
                                )
                            if isinstance(instance, WorkItem) and actor.role != "admin":
                                if not instance.to_target:
                                    raise PermissionDeniedError(
                                        f"WorkItem:{instance.item_id} has no assigned target and may only be mutated by admin",
                                        code="WORK_ITEM_TARGET_MISMATCH",
                                    )
                                if instance.to_target:
                                    allowed_roles = (
                                        {instance.to_target, instance.from_role}
                                        if spec.method_name == "cancel"
                                        else {instance.to_target}
                                    )
                                    if actor.role not in allowed_roles:
                                        raise PermissionDeniedError(
                                            f"WorkItem:{instance.item_id} targets {instance.to_target!r}, "
                                            f"not {actor.role!r}"
                                        )
                            call_kwargs = dict(clean_params)
                            if eff_spec.tx_param_name:
                                call_kwargs[eff_spec.tx_param_name] = tx
                            if eff_spec.injects_actor:
                                call_kwargs["actor"] = actor
                            ret_val = getattr(instance, spec.method_name)(**call_kwargs)
                        elif spec.service_cls is not None and spec.method_name is not None:
                            call_kwargs = dict(clean_params)
                            if spec.tx_param_name:
                                call_kwargs[spec.tx_param_name] = tx
                            if spec.injects_actor:
                                call_kwargs["actor"] = actor
                            svc_inst = spec.service_cls()
                            ret_val = getattr(svc_inst, spec.method_name)(**call_kwargs)
                        else:
                            call_kwargs = dict(clean_params)
                            if spec.tx_param_name:
                                call_kwargs[spec.tx_param_name] = tx
                            if spec.injects_actor:
                                call_kwargs["actor"] = actor
                            ret_val = spec.fn(**call_kwargs)

                        diffs, created_open_items, replied_work_items = tracker.finalize(session)
                    finally:
                        sa_event.remove(session, "before_flush", tracker.capture)
                    staged_outbox = list(tx._staged_outbox)

                    _validate_fsm_transitions(diffs, self.ontology)
                    session.flush()

                    inv_tx = _SessionTxContext(
                        self,
                        session,
                        Actor(actor_id="__invariant__", role="admin", unmasked=True),
                    )
                    for inv in self.ontology.invariants.values():
                        if inv.fn(inv_tx) is False:
                            raise InvariantError(f"Invariant {inv.name!r} failed", code=inv.code)

                    visible_diffs = diffs
                    if not actor.unmasked:
                        all_masked_fields: set[str] = set()
                        for ecls in self.ontology.entities.values():
                            all_masked_fields.update(ecls.__oo_masked__)
                        if all_masked_fields:
                            visible_diffs = [
                                EntityDiff(
                                    entity_type=d.entity_type,
                                    entity_id=d.entity_id,
                                    op=d.op,
                                    before={
                                        k: ("***" if k in all_masked_fields else v)
                                        for k, v in d.before.items()
                                    },
                                    after={
                                        k: ("***" if k in all_masked_fields else v)
                                        for k, v in d.after.items()
                                    },
                                )
                                for d in diffs
                            ]

                    if dry_run:
                        savepoint.rollback()
                        return ActionResult(
                            run_id=run_id,
                            action=action_name,
                            status="DRY_RUN",
                            diff=tuple(visible_diffs),
                            return_value=_json_safe(ret_val),
                        )

                    if expected_diff_hash is not None:
                        actual_diff_hash = compute_diff_hash(visible_diffs)
                        if str(expected_diff_hash) != actual_diff_hash:
                            raise GovernanceViolationError(
                                f"State drifted since dry_run preview for {action_name!r}: "
                                f"expected diff_hash {expected_diff_hash!r}, got {actual_diff_hash!r}",
                                code="STATE_DRIFT_SINCE_DRY_RUN",
                            )

                    self._append_ledger(
                        run_id=run_id,
                        actor=actor,
                        action_name=action_name,
                        params=kwargs,
                        diffs=diffs,
                        status="COMMITTED",
                        conn=session.connection(),
                    )
                    savepoint.commit()
                    result = ActionResult(
                        run_id=run_id,
                        action=action_name,
                        status="COMMITTED",
                        diff=tuple(visible_diffs),
                        return_value=_json_safe(ret_val),
                    )
            except Exception as exc:
                err_code = getattr(exc, "code", type(exc).__name__)
                raw_err_msg = str(exc)
                # Anti-side-channel: scrub SQLAlchemy bound parameter dumps so masked=True plaintext never leaks!
                safe_err_msg = re.sub(r"\[parameters:.*?\]", "[parameters: <redacted>]", raw_err_msg, flags=re.S)
                if not dry_run:
                    self._append_ledger(
                        run_id=run_id,
                        actor=actor,
                        action_name=action_name,
                        params=kwargs,
                        diffs=(),
                        status="REJECTED",
                        error_code=err_code,
                        error_message=safe_err_msg,
                    )
                setattr(exc, "run_id", run_id)
                if safe_err_msg != raw_err_msg:
                    raise GovernanceViolationError(safe_err_msg, code=str(err_code)) from None
                raise
            finally:
                self._in_tx_depth -= 1

        # --- POST-COMMIT (outside DB transaction!) ---
        for listener in self._commit_listeners:
            listener(result)

        if self.auto_dispatch and created_open_items:
            for item_dict in created_open_items:
                self._push_work_item(item_dict, run_id=run_id)

        if self.auto_dispatch and staged_outbox:
            for ob_rec in staged_outbox:
                self._dispatch_service_outbox(ob_rec, run_id=run_id)

        if replied_work_items:
            for item_dict in replied_work_items:
                self._push_work_item_reply(item_dict, run_id=run_id)

        return result

    def _push_work_item_reply(self, item_dict: dict[str, Any], *, run_id: str | None = None) -> Any:
        """Route completed/rejected A2A ``WorkItem`` replies strictly to an internal ``Role``."""
        reply_target = str(item_dict.get("reply_role") or item_dict.get("from_role") or "").strip()
        if not reply_target or reply_target == str(item_dict.get("to_target") or ""):
            return None
        # A2A purity: WorkItem replies are consumed ONLY by declared internal Roles (never Services).
        if reply_target not in self.ontology.roles:
            return None
        ts = self.clock.now.isoformat()
        rec = {
            "item_id": item_dict["item_id"],
            "run_id": run_id,
            "from_target": str(item_dict.get("to_target") or ""),
            "reply_role": reply_target,
            "status": str(item_dict.get("status") or ""),
            "resolution": str(item_dict.get("resolution") or ""),
            "result_payload": dict(item_dict.get("result_payload") or {}),
            "timestamp": ts,
            "delivered_to_runner": False,
        }
        handler = self._bindings.get(reply_target)
        if self.auto_dispatch and handler is not None and hasattr(handler, "handle_work_item_reply"):
            if self._dispatch_depth < self._max_dispatch_depth:
                self._dispatch_depth += 1
                try:
                    out = handler.handle_work_item_reply(self, item_dict)
                    rec["delivered_to_runner"] = True
                    self.reply_log.append(rec)
                    return out
                except Exception as exc:
                    rec["error_type"] = type(exc).__name__
                    rec["error_message"] = str(exc)
                    self.reply_log.append(rec)
                    return None
                finally:
                    self._dispatch_depth -= 1
        self.reply_log.append(rec)
        return None

    def _dispatch_service_outbox(self, ob_rec: Mapping[str, Any], *, run_id: str | None = None) -> dict[str, Any]:
        """Post-Commit dispatcher for symbolic ``ServiceOutbox`` records (OpenAPI 3.1 outbound writes)."""
        call_id = str(ob_rec["call_id"])
        target = str(ob_rec["target"])
        operation = str(ob_rec["operation"])
        params = dict(ob_rec.get("params") or {})
        dead_letter_role = str(ob_rec.get("dead_letter_role") or "")
        max_retries = max(1, int(ob_rec.get("max_retries", 3)))
        rls_tags = dict(ob_rec.get("rls_tags") or {})
        adapter = self._bindings.get(target)
        ts = self.clock.now
        if adapter is None:
            entry = {
                "call_id": call_id,
                "run_id": run_id,
                "target": target,
                "operation": operation,
                "status": "PENDING",
                "reason": "unbound_service",
                "timestamp": ts.isoformat(),
            }
            self.outbox_log.append(entry)
            return entry

        with self.engine.begin() as conn:
            row = conn.execute(
                select(self._outbox_tbl).where(self._outbox_tbl.c.call_id == call_id)
            ).mappings().first()
            if row is None or row["status"] in ("ACKNOWLEDGED", "COMPLETED", "DEAD_LETTER", "DISPATCHED"):
                return {
                    "call_id": call_id,
                    "target": target,
                    "operation": operation,
                    "status": str(row["status"]) if row else "MISSING",
                }
            if not rls_tags and row.get("rls_tags_json"):
                try:
                    loaded_rls = json.loads(str(row["rls_tags_json"]))
                    if isinstance(loaded_rls, dict):
                        rls_tags = {str(k): str(v) for k, v in loaded_rls.items()}
                except Exception:
                    pass
            attempts = int(row.get("attempts") or 0) + 1
            upd_res = conn.execute(
                self._outbox_tbl.update()
                .where(
                    self._outbox_tbl.c.call_id == call_id,
                    self._outbox_tbl.c.status.in_(("PENDING", "FAILED")),
                )
                .values(status="DISPATCHED", attempts=attempts, updated_at=ts)
            )
            if (upd_res.rowcount or 0) != 1:
                return {
                    "call_id": call_id,
                    "target": target,
                    "operation": operation,
                    "status": "ALREADY_CLAIMED",
                }

        try:
            raw_out = adapter.invoke_sync(operation, params, idempotency_key=call_id)
            serialized = _json_safe(raw_out)
            res_payload = serialized if isinstance(serialized, dict) else {"value": serialized}
            with self.engine.begin() as conn:
                conn.execute(
                    self._outbox_tbl.update()
                    .where(self._outbox_tbl.c.call_id == call_id)
                    .values(
                        status="ACKNOWLEDGED",
                        result_json=json.dumps(res_payload, ensure_ascii=False),
                        error_code=None,
                        error_message=None,
                        updated_at=self.clock.now,
                    )
                )
            entry = {
                "call_id": call_id,
                "run_id": run_id,
                "target": target,
                "operation": operation,
                "status": "ACKNOWLEDGED",
                "attempts": attempts,
                "result": serialized,
                "timestamp": self.clock.now.isoformat(),
            }
            self.outbox_log.append(entry)
            return entry
        except Exception as exc:
            err_code = str(getattr(exc, "code", type(exc).__name__))
            is_dead = attempts >= max_retries
            new_status = "DEAD_LETTER" if is_dead else "FAILED"
            with self.engine.begin() as conn:
                conn.execute(
                    self._outbox_tbl.update()
                    .where(self._outbox_tbl.c.call_id == call_id)
                    .values(
                        status=new_status,
                        error_code=err_code,
                        error_message=str(exc),
                        updated_at=self.clock.now,
                    )
                )
            entry = {
                "call_id": call_id,
                "run_id": run_id,
                "target": target,
                "operation": operation,
                "status": new_status,
                "attempts": attempts,
                "max_retries": max_retries,
                "error_code": err_code,
                "error_message": str(exc),
                "timestamp": self.clock.now.isoformat(),
            }
            self.outbox_log.append(entry)
            # Symbolic -> Connectionist escalation: dead-lettered machine calls spawn an A2A WorkItem alert for a Role
            if is_dead and dead_letter_role and dead_letter_role in self.ontology.roles:
                alert_item_id = f"DLQ-{uuid.uuid4().hex[:10].upper()}"
                alert_snap = self._create_inbound_work_item(
                    actor=Actor(actor_id="system:service_outbox", role="ServiceOutbox", rls_tags=rls_tags),
                    target_role=dead_letter_role,
                    operation="outbox_dead_letter",
                    summary=f"外部系统异步同步死信告警：{target}.{operation}（{err_code}）",
                    payload={
                        "call_id": call_id,
                        "target": target,
                        "operation": operation,
                        "params": params,
                        "attempts": attempts,
                        "error_code": err_code,
                        "error_message": str(exc),
                    },
                    rls_tags=rls_tags,
                    auto_push=self.auto_dispatch,
                    item_id=alert_item_id,
                )
                entry["dead_letter_work_item_id"] = alert_snap["item_id"]
            return entry

    def outbox_records(
        self,
        *,
        status: str | None = None,
        target: str | None = None,
        mode: str | None = "async_outbox",
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Inspect persisted ``ontology_outbox`` records."""
        stmt = select(self._outbox_tbl).order_by(self._outbox_tbl.c.created_at.desc()).limit(limit)
        if mode is not None:
            stmt = stmt.where(self._outbox_tbl.c.mode == mode)
        if status is not None:
            stmt = stmt.where(self._outbox_tbl.c.status == status)
        if target is not None:
            stmt = stmt.where(self._outbox_tbl.c.target == target)
        with self.engine.connect() as conn:
            rows = conn.execute(stmt).mappings().all()
        return [
            {
                "call_id": r["call_id"],
                "actor_id": r["actor_id"],
                "actor_role": r["actor_role"],
                "target": r["target"],
                "operation": r["operation"],
                "params": json.loads(r["params_json"]) if r["params_json"] else {},
                "status": r["status"],
                "result": json.loads(r["result_json"]) if r["result_json"] else {},
                "error_code": r["error_code"],
                "error_message": r["error_message"],
                "mode": r.get("mode", "sync"),
                "attempts": int(r.get("attempts") or 0),
                "max_retries": int(r.get("max_retries") or 3),
                "dead_letter_role": r.get("dead_letter_role") or "",
                "rls_tags": json.loads(r["rls_tags_json"]) if r.get("rls_tags_json") else {},
                "created_at": r["created_at"].isoformat() if hasattr(r["created_at"], "isoformat") else str(r["created_at"]),
                "updated_at": r["updated_at"].isoformat() if hasattr(r["updated_at"], "isoformat") else str(r["updated_at"]),
            }
            for r in rows
        ]

    def dispatch_pending_outbox(self, target: type | str | None = None) -> list[dict[str, Any]]:
        """Dispatch all PENDING/FAILED retryable ``async_outbox`` records."""
        tname = target.__name__ if isinstance(target, type) else target
        results: list[dict[str, Any]] = []
        for rec in self.outbox_records(target=tname, mode="async_outbox", limit=200):
            if rec["status"] in ("PENDING", "FAILED"):
                results.append(self._dispatch_service_outbox(rec))
        return results

    def _deliver_webhook(
        self,
        actor: Actor,
        service_name: str,
        webhook_name: str,
        *,
        idempotency_key: str | None = None,
        params: Mapping[str, Any],
    ) -> tuple[Any, str | None, bool]:
        """Idempotently execute a public ``Service.@webhook`` and record its receipt."""
        svc_spec = self.ontology.services.get(service_name)
        if svc_spec is None:
            raise NotFoundError(f"Unknown Service {service_name!r}", code="UNKNOWN_SERVICE")
        op_spec = svc_spec.operations.get(webhook_name)
        if op_spec is None or not op_spec.is_webhook:
            raise NotFoundError(f"Unknown webhook {service_name}.{webhook_name}", code="UNKNOWN_WEBHOOK")

        eff_key = idempotency_key
        if not eff_key and op_spec.idempotency_field and op_spec.idempotency_field in params:
            raw_k = params[op_spec.idempotency_field]
            if raw_k is not None and str(raw_k).strip():
                eff_key = f"{service_name}.{webhook_name}:{raw_k}"

        if eff_key:
            with self.engine.connect() as conn:
                existing = conn.execute(
                    select(self._webhook_tbl).where(self._webhook_tbl.c.webhook_key == eff_key)
                ).mappings().first()
            if existing is not None:
                stored = json.loads(existing["result_json"]) if existing["result_json"] else {}
                val = stored.get("value", stored) if isinstance(stored, dict) and list(stored.keys()) == ["value"] else stored
                return val, str(existing["run_id"]), True

        act_res = self.execute(actor, op_spec.full_name, **dict(params))
        serialized = _json_safe(act_res.return_value)
        res_doc = serialized if isinstance(serialized, dict) else {"value": serialized}
        if eff_key:
            with self.engine.begin() as conn:
                conn.execute(
                    self._webhook_tbl.insert().values(
                        webhook_key=eff_key,
                        service_name=service_name,
                        operation=webhook_name,
                        run_id=act_res.run_id,
                        result_json=json.dumps(res_doc, ensure_ascii=False),
                        created_at=self.clock.now,
                    )
                )
        return act_res.return_value, act_res.run_id, False

    def _push_work_item(self, item_dict: dict[str, Any], *, run_id: str | None = None) -> Any:
        target = str(item_dict.get("to_target") or "")
        handler = self._bindings.get(target)
        if handler is None:
            return None
        if self._dispatch_depth >= self._max_dispatch_depth:
            raise GovernanceViolationError(
                f"WorkItem dispatch recursion limit ({self._max_dispatch_depth}) exceeded for {target!r}",
                code="DISPATCH_DEPTH_EXCEEDED",
            )
        self._dispatch_depth += 1
        ts = self.clock.now.isoformat()
        try:
            out = handler.handle_work_item(self, item_dict)
            self.dispatch_log.append(
                {
                    "item_id": item_dict["item_id"],
                    "run_id": run_id,
                    "to_target": target,
                    "operation": item_dict.get("operation", ""),
                    "handler": type(handler).__name__,
                    "status": "DELIVERED",
                    "timestamp": ts,
                }
            )
            return out
        except GovernanceViolationError as gexc:
            if getattr(gexc, "code", "") == "DISPATCH_DEPTH_EXCEEDED":
                raise
            rec = {
                "item_id": item_dict["item_id"],
                "run_id": run_id,
                "to_target": target,
                "operation": item_dict.get("operation", ""),
                "handler": type(handler).__name__,
                "status": "FAILED",
                "error_type": type(gexc).__name__,
                "error_code": str(getattr(gexc, "code", type(gexc).__name__)),
                "error_message": str(gexc),
                "retryable": False,
                "timestamp": ts,
            }
            self.dispatch_log.append(rec)
            self.failed_dispatches.append(rec)
            return None
        except Exception as exc:
            # Post-Commit delivery isolation: brain transaction is ALREADY committed;
            # never overwrite a committed action with an unhandled downstream network/503 error.
            rec = {
                "item_id": item_dict["item_id"],
                "run_id": run_id,
                "to_target": target,
                "operation": item_dict.get("operation", ""),
                "handler": type(handler).__name__,
                "status": "FAILED",
                "error_type": type(exc).__name__,
                "error_code": str(getattr(exc, "code", type(exc).__name__)),
                "error_message": str(exc),
                "retryable": True,
                "timestamp": ts,
            }
            self.dispatch_log.append(rec)
            self.failed_dispatches.append(rec)
            return None
        finally:
            self._dispatch_depth -= 1

    def dispatch_pending(self, target: type | str | None = None) -> list[dict[str, Any]]:
        """Replay any unconsumed OPEN WorkItems (useful after restart or when auto_dispatch=False)."""
        admin_sdk = self.osdk(Actor(actor_id="__dispatcher__", role="admin", unmasked=True))
        target_name = target.__name__ if isinstance(target, type) else target
        items = admin_sdk.work_items.open(to_target=target_name)
        dispatched: list[dict[str, Any]] = []
        for item in items:
            d = item.to_dict()
            if self._bindings.get(str(d.get("to_target") or "")) is not None:
                self._push_work_item(d)
                dispatched.append(d)
        return dispatched

    def retry_failed_dispatches(self, *, include_persisted_in_progress: bool = True) -> list[dict[str, Any]]:
        """Idempotently replay retryable FAILED Post-Commit WorkItem dispatches once downstream recovers.

        When ``include_persisted_in_progress=True`` (default), also recovers persisted ``IN_PROGRESS``
        WorkItems targeting bound external ``ServiceInterface`` adapters after a process restart.
        """
        admin_sdk = self.osdk(Actor(actor_id="__dispatcher__", role="admin", unmasked=True))
        pending_failures = [rec for rec in self.failed_dispatches if rec.get("retryable")]
        still_failed: list[dict[str, Any]] = [rec for rec in self.failed_dispatches if not rec.get("retryable")]
        replayed: list[dict[str, Any]] = []
        seen_ids: set[str] = set()

        candidates: list[tuple[str, str | None]] = [
            (str(rec.get("item_id") or ""), rec.get("run_id"))
            for rec in pending_failures
            if rec.get("item_id")
        ]
        if include_persisted_in_progress:
            for item in admin_sdk.work_items.active():
                d = item.to_dict()
                wi_id = str(d.get("item_id") or "")
                tgt = str(d.get("to_target") or "")
                if (
                    wi_id
                    and d.get("status") == "IN_PROGRESS"
                    and tgt in self.ontology.service_interfaces
                    and tgt in self._bindings
                ):
                    candidates.append((wi_id, None))

        for wi_id, orig_run_id in candidates:
            if not wi_id or wi_id in seen_ids:
                continue
            seen_ids.add(wi_id)
            wi = admin_sdk.work_items.get(wi_id)
            if wi is None:
                continue
            d = wi.to_dict()
            if d.get("status") not in ("OPEN", "IN_PROGRESS"):
                continue
            before_n = len(self.dispatch_log)
            self._push_work_item(d, run_id=orig_run_id)
            new_entries = self.dispatch_log[before_n:]
            if new_entries and new_entries[-1].get("status") == "DELIVERED":
                replayed.append(new_entries[-1])
            elif new_entries:
                still_failed.append(new_entries[-1])
        self.failed_dispatches = still_failed
        return replayed

    # -- Direct pure read-only external contract query (zero side effects) -
    def _resolve_external_contract(
        self,
        target_ref: type[ServiceInterface] | type[AgentInterface] | str,
    ) -> tuple[str, str, ServiceInterfaceSpec | AgentInterfaceSpec]:
        name = target_ref.__name__ if isinstance(target_ref, type) else str(target_ref)
        if name in self.ontology.service_interfaces:
            return name, "service", self.ontology.service_interfaces[name]
        if name in self.ontology.agent_interfaces:
            return name, "agent", self.ontology.agent_interfaces[name]
        raise NotFoundError(f"Unknown external interface {name!r}", code="UNKNOWN_SERVICE")

    def _call_readonly(
        self,
        target_ref: type[ServiceInterface] | type[AgentInterface] | str,
        operation: str,
        **kwargs: Any,
    ) -> Any:
        name, kind, contract = self._resolve_external_contract(target_ref)
        if kind == "service":
            assert isinstance(contract, ServiceInterfaceSpec)
            op_spec = contract.operations.get(operation)
            if op_spec is None:
                raise NotFoundError(f"Unknown operation {name}.{operation}", code="UNKNOWN_OPERATION")
            if not op_spec.readonly:
                raise GovernanceViolationError(
                    f"{name}.{operation} has side effects and MUST be invoked via WorkItem or invoke_external(), "
                    "not call_readonly()",
                    code="SIDE_EFFECT_REQUIRES_WORK_ITEM",
                )
        else:
            assert isinstance(contract, AgentInterfaceSpec)
            skill_map = {sk.name: sk for sk in contract.skills}
            sk_spec = skill_map.get(operation)
            if sk_spec is None:
                raise NotFoundError(f"Unknown skill {name}.{operation}", code="UNKNOWN_OPERATION")
            if not sk_spec.readonly:
                raise GovernanceViolationError(
                    f"{name}.{operation} has side effects and MUST be invoked via WorkItem or invoke_external(), "
                    "not call_readonly()",
                    code="SIDE_EFFECT_REQUIRES_WORK_ITEM",
                )

        adapter = self._bindings.get(name)
        if adapter is None:
            raise NotFoundError(f"External interface {name!r} has no bound adapter", code="UNBOUND_SERVICE")
        return adapter.invoke_readonly(operation, **kwargs)

    def _call_readonly_service(
        self,
        service: type[ServiceInterface] | str,
        operation: str,
        **kwargs: Any,
    ) -> Any:
        return self._call_readonly(service, operation, **kwargs)

    # -- Runtime-managed short outbox (internal ontology_outbox table) -----
    def invoke_external(
        self,
        actor: Actor,
        target_ref: type[ServiceInterface] | type[AgentInterface] | str,
        operation: str,
        *,
        dry_run: bool = False,
        idempotency_key: str | None = None,
        **kwargs: Any,
    ) -> ExternalCallResult:
        """Execute a sync mutating external call outside DB TX via internal ``ontology_outbox``.

        Strictly forbidden inside ``@action`` / ``Service.@op`` DB transactions (Gate 3).
        Persists intent & reconciliation state in Runtime's internal ``ontology_outbox`` table
        plus ``ontology_ledger`` — zero pollution of domain ``work_items``.
        """
        if self._in_tx_depth > 0:
            raise GovernanceViolationError(
                "Managed external sync calls are forbidden inside an @action DB transaction (Gate 3)",
                code="EXTERNAL_IO_FORBIDDEN_IN_TX",
            )

        name, kind, contract = self._resolve_external_contract(target_ref)
        role_spec = self.ontology.roles.get(actor.role)
        if actor.role != "admin" and role_spec is not None and role_spec.can_delegate_to:
            if name not in role_spec.can_delegate_to:
                raise PermissionDeniedError(
                    f"Role {actor.role!r} is not allowed to delegate to external target {name!r}"
                )

        out_type: Any = Any
        clean_payload = dict(kwargs)
        if kind == "service":
            assert isinstance(contract, ServiceInterfaceSpec)
            op_spec = contract.operations.get(operation)
            if op_spec is None:
                raise NotFoundError(f"Unknown operation {name}.{operation}", code="UNKNOWN_OPERATION")
            if op_spec.readonly:
                raise GovernanceViolationError(
                    f"{name}.{operation} is read-only; use sdk.call_readonly({name!r}, {operation!r}, ...) instead",
                    code="READONLY_OP_USE_CALL_READONLY",
                )
            try:
                validated = op_spec.input_model.model_validate(clean_payload)
                clean_payload = {k: getattr(validated, k) for k in op_spec.input_model.model_fields}
            except ValidationError as exc:
                raise InvariantError(f"Invalid parameters for {name}.{operation}: {exc}", code="INVALID_PARAMS") from exc
            out_type = op_spec.output_type
        else:
            assert isinstance(contract, AgentInterfaceSpec)
            skill_map = {sk.name: sk for sk in contract.skills}
            sk_spec = skill_map.get(operation)
            if sk_spec is None:
                raise NotFoundError(f"Unknown skill {name}.{operation}", code="UNKNOWN_OPERATION")
            if sk_spec.readonly:
                raise GovernanceViolationError(
                    f"{name}.{operation} is read-only; use sdk.call_readonly({name!r}, {operation!r}, ...) instead",
                    code="READONLY_OP_USE_CALL_READONLY",
                )

        adapter = self._bindings.get(name)
        if adapter is None:
            raise NotFoundError(f"External interface {name!r} has no bound adapter", code="UNBOUND_SERVICE")

        call_id = idempotency_key or f"ext:{name}:{operation}:{uuid.uuid4().hex[:12]}"
        action_label = f"external:{name}.{operation}"
        now = datetime.now(timezone.utc)

        # Phase 1: Short local DB transaction — check idempotency in ontology_outbox & record OPEN intent
        with self.engine.begin() as conn:
            existing = conn.execute(
                select(self._outbox_tbl).where(self._outbox_tbl.c.call_id == call_id)
            ).mappings().first()
            if existing is not None:
                if existing["status"] == "COMPLETED":
                    raw_stored = json.loads(existing["result_json"])
                    raw_res = raw_stored.get("value", raw_stored) if isinstance(raw_stored, dict) else raw_stored
                    if out_type is not Any and out_type is not None:
                        try:
                            raw_res = TypeAdapter(out_type).validate_python(raw_res)
                        except Exception:
                            pass
                    return ExternalCallResult(
                        call_id=call_id,
                        target=name,
                        operation=operation,
                        status="COMPLETED",
                        result=raw_res,
                    )
                raise InvariantError(
                    f"Idempotency key {call_id!r} already exists in state {existing['status']!r}; reconcile before retrying",
                    code="IDEMPOTENCY_KEY_IN_FLIGHT",
                )

            if dry_run:
                return ExternalCallResult(
                    call_id=call_id,
                    target=name,
                    operation=operation,
                    status="DRY_RUN",
                    result=None,
                )

            conn.execute(
                self._outbox_tbl.insert().values(
                    call_id=call_id,
                    actor_id=actor.actor_id,
                    actor_role=actor.role,
                    target=name,
                    operation=operation,
                    params_json=json.dumps(_json_safe(clean_payload), ensure_ascii=False),
                    status="OPEN",
                    result_json="{}",
                    error_code=None,
                    error_message=None,
                    created_at=now,
                    updated_at=now,
                )
            )
            self._append_ledger(
                run_id=f"ext_beg_{uuid.uuid4().hex[:12]}",
                actor=actor,
                action_name=f"{action_label}:begin",
                params={"call_id": call_id, **clean_payload},
                diffs=(),
                status="COMMITTED",
                conn=conn,
            )

        # Phase 2: Outside DB transaction — synchronous external call with idempotency_key
        try:
            raw_out = adapter.invoke_sync(operation, clean_payload, idempotency_key=call_id)
            serialized = _json_safe(raw_out)
            res_payload = serialized if isinstance(serialized, dict) else {"value": serialized}
        except TimeoutError as exc:
            with self.engine.begin() as conn:
                conn.execute(
                    self._outbox_tbl.update()
                    .where(self._outbox_tbl.c.call_id == call_id)
                    .values(
                        status="IN_PROGRESS",
                        error_code="AMBIGUOUS_TIMEOUT",
                        error_message=str(exc),
                        updated_at=datetime.now(timezone.utc),
                    )
                )
                self._append_ledger(
                    run_id=f"ext_to_{uuid.uuid4().hex[:12]}",
                    actor=actor,
                    action_name=f"{action_label}:timeout",
                    params={"call_id": call_id},
                    diffs=(),
                    status="REJECTED",
                    error_code="AMBIGUOUS_TIMEOUT",
                    error_message=str(exc),
                    conn=conn,
                )
            return ExternalCallResult(
                call_id=call_id,
                target=name,
                operation=operation,
                status="AMBIGUOUS",
                error_code="AMBIGUOUS_TIMEOUT",
                error_message=str(exc),
            )
        except Exception as exc:
            err_code = getattr(exc, "code", type(exc).__name__)
            with self.engine.begin() as conn:
                conn.execute(
                    self._outbox_tbl.update()
                    .where(self._outbox_tbl.c.call_id == call_id)
                    .values(
                        status="REJECTED",
                        error_code=err_code,
                        error_message=str(exc),
                        updated_at=datetime.now(timezone.utc),
                    )
                )
                self._append_ledger(
                    run_id=f"ext_err_{uuid.uuid4().hex[:12]}",
                    actor=actor,
                    action_name=f"{action_label}:reject",
                    params={"call_id": call_id},
                    diffs=(),
                    status="REJECTED",
                    error_code=err_code,
                    error_message=str(exc),
                    conn=conn,
                )
            return ExternalCallResult(
                call_id=call_id,
                target=name,
                operation=operation,
                status="REJECTED",
                error_code=err_code,
                error_message=str(exc),
            )

        # Phase 3: Short local DB transaction — mark COMPLETED & append ledger
        with self.engine.begin() as conn:
            conn.execute(
                self._outbox_tbl.update()
                .where(self._outbox_tbl.c.call_id == call_id)
                .values(
                    status="COMPLETED",
                    result_json=json.dumps(res_payload, ensure_ascii=False),
                    updated_at=datetime.now(timezone.utc),
                )
            )
            self._append_ledger(
                run_id=f"ext_ok_{uuid.uuid4().hex[:12]}",
                actor=actor,
                action_name=f"{action_label}:complete",
                params={"call_id": call_id},
                diffs=(),
                status="COMMITTED",
                conn=conn,
            )

        return ExternalCallResult(
            call_id=call_id,
            target=name,
            operation=operation,
            status="COMPLETED",
            result=raw_out,
        )

    # -- Helper used by RuntimeGateway to enqueue inbound WorkItem ---------
    def _create_inbound_work_item(
        self,
        *,
        actor: Actor,
        target_role: str,
        operation: str,
        summary: str,
        payload: dict[str, Any],
        rls_tags: dict[str, str],
        auto_push: bool = True,
        item_id: str | None = None,
    ) -> dict[str, Any]:
        eff_item_id = item_id or f"in:{target_role}:{operation}:{uuid.uuid4().hex[:12]}"
        with self._session_factory() as session:
            with session.begin():
                wi = WorkItem(
                    item_id=eff_item_id,
                    from_role=actor.role,
                    to_target=target_role,
                    operation=operation,
                    summary=summary,
                    payload=_json_safe(payload),
                    status="OPEN",
                    rls_scope=dict(rls_tags),
                )
                session.add(wi)
                session.flush()
                snap = wi.to_dict(mask=False)
                self._append_ledger(
                    run_id=f"in_{uuid.uuid4().hex[:12]}",
                    actor=actor,
                    action_name=f"gateway:{target_role}.{operation}",
                    params={"item_id": eff_item_id, **payload},
                    diffs=(
                        EntityDiff(
                            entity_type="WorkItem",
                            entity_id=eff_item_id,
                            op="CREATE",
                            before={},
                            after=snap,
                        ),
                    ),
                    status="COMMITTED",
                    conn=session.connection(),
                )
        if auto_push and self.auto_dispatch:
            self._push_work_item(snap)
        return snap

    # -- Internal governed read primitives (backing OSDK) ------------------
    def _get_dict(self, actor: Actor, entity_cls: type[Entity], pk: Any) -> dict[str, Any] | None:
        with self._session_factory() as session:
            obj = session.get(entity_cls, pk)
            if obj is None or not self._rls_allows(actor, obj):
                return None
            return obj.to_dict(mask=not actor.unmasked)

    def read_sql(self, actor: Actor, sql: str) -> list[dict[str, Any]]:
        cleaned = sql.strip().rstrip(";")
        upper = cleaned.upper()
        if not (upper.startswith("SELECT ") or upper.startswith("WITH ")):
            raise GovernanceViolationError("read_sql only allows read-only SELECT statements")
        if re.search(r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|ATTACH|PRAGMA)\b", upper):
            raise GovernanceViolationError("Mutation SQL keywords are forbidden in read_sql")

        if actor.role != "admin":
            sys_tbls = (
                "ontology_ledger",
                "ontology_outbox",
                "ontology_actors",
                "ontology_webhook_receipts",
                "ontology_registry",
            )
            for stbl in sys_tbls:
                if re.search(rf"\b{stbl}\b", cleaned, flags=re.I):
                    raise PermissionDeniedError(
                        f"Direct SQL access to system table {stbl!r} requires role='admin'",
                        code="SYSTEM_TABLE_SQL_FORBIDDEN",
                    )

        all_masked: set[str] = set()
        for cls in self.ontology.entities.values():
            all_masked.update(cls.__oo_masked__)

        if not actor.unmasked and all_masked:
            clause_match = re.search(r"\b(WHERE|HAVING|ORDER\s+BY|GROUP\s+BY)\b(.*)", cleaned, flags=re.I | re.S)
            if clause_match:
                clause_body = clause_match.group(2)
                for mcol in sorted(all_masked):
                    if re.search(rf"\b{re.escape(mcol)}\b", clause_body, flags=re.I):
                        raise SideChannelViolationError(
                            f"SQL predicate/ordering on masked column {mcol!r} is forbidden",
                            code="SQL_MASKED_SIDE_CHANNEL",
                        )
            for mcol in sorted(all_masked):
                # Block aliasing (`SELECT tax_id AS x`) or wrapping masked columns in functions/CASE
                if re.search(rf"\b{re.escape(mcol)}\s+AS\b", cleaned, flags=re.I) or re.search(
                    rf"\b[a-zA-Z_][a-zA-Z0-9_]*\s*\([^)]*\b{re.escape(mcol)}\b", cleaned, flags=re.I
                ) or re.search(rf"\bCASE\b[^;]*\b{re.escape(mcol)}\b", cleaned, flags=re.I | re.S):
                    raise SideChannelViolationError(
                        f"Aliasing or transforming masked column {mcol!r} in SQL is forbidden",
                        code="SQL_MASKED_SIDE_CHANNEL",
                    )

        exec_sql = cleaned
        bind_params: dict[str, Any] = {}
        if actor.role != "admin":
            p_idx = 0
            for cls in self.ontology.entities.values():
                if not cls.__oo_rls__:
                    continue
                tname = cls.__oo_tablename__
                if not re.search(rf"\b{re.escape(tname)}\b", exec_sql, flags=re.I):
                    continue
                conds: list[str] = []
                for rcol in sorted(cls.__oo_rls__):
                    if rcol not in actor.rls_tags:
                        return []
                    pkey = f"_oo_rls_{p_idx}"
                    p_idx += 1
                    bind_params[pkey] = str(actor.rls_tags[rcol])
                    conds.append(f'"{rcol}" = :{pkey}')
                subq = f'(SELECT * FROM "{tname}" WHERE ' + " AND ".join(conds) + f') AS "{tname}"'
                exec_sql = re.sub(
                    rf"\b(FROM|JOIN)\s+\"?{re.escape(tname)}\"?\b",
                    lambda m, sq=subq: f"{m.group(1)} {sq}",
                    exec_sql,
                    flags=re.I,
                )

        with self.engine.connect() as conn:
            result = conn.execute(text(exec_sql), bind_params)
            cols = list(result.keys())
            out: list[dict[str, Any]] = []
            for row in result.fetchall():
                item = dict(zip(cols, row))
                if not actor.unmasked:
                    for mcol in all_masked:
                        if mcol in item:
                            item[mcol] = "***"
                out.append(item)
            return out

    @staticmethod
    def _redact_masked_obj(obj: Any, masked_keys: set[str]) -> Any:
        if not masked_keys:
            return obj
        if isinstance(obj, dict):
            return {
                k: ("***" if str(k) in masked_keys else OntologyRuntime._redact_masked_obj(v, masked_keys))
                for k, v in obj.items()
            }
        if isinstance(obj, list):
            return [OntologyRuntime._redact_masked_obj(item, masked_keys) for item in obj]
        return obj

    def ledger(self, *, limit: int = 100, unmasked: bool = False) -> list[dict[str, Any]]:
        all_masked: set[str] = set()
        if not unmasked:
            for ecls in self.ontology.entities.values():
                all_masked.update(ecls.__oo_masked__)
        with self.engine.connect() as conn:
            stmt = (
                select(self._ledger_tbl)
                .order_by(self._ledger_tbl.c.created_at.desc())
                .limit(limit)
            )
            rows = conn.execute(stmt).mappings().all()
            out: list[dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                d["actor_rls_tags"] = json.loads(d.pop("actor_rls_tags_json", "{}") or "{}")
                params_val = json.loads(d.pop("params_json"))
                diff_val = json.loads(d.pop("diff_json"))
                if all_masked:
                    params_val = self._redact_masked_obj(params_val, all_masked)
                    diff_val = self._redact_masked_obj(diff_val, all_masked)
                d["params"] = params_val
                d["diff"] = diff_val
                ca = d.get("created_at")
                if isinstance(ca, datetime):
                    if ca.tzinfo is None:
                        ca = ca.replace(tzinfo=timezone.utc)
                    d["created_at"] = ca.isoformat()
                out.append(d)
            return out
