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
import os
import random
import re
import threading
import time
import uuid
from contextvars import ContextVar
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
    and_,
    create_engine,
    event as sa_event,
    inspect as sa_inspect,
    or_,
    select,
    text,
)
from sqlalchemy.engine import Engine
from sqlalchemy.engine.url import make_url
from sqlalchemy.exc import IntegrityError, OperationalError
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
    WorkItemGroup,
    _TX_STATUS_WRITE_LOG,
    compute_diff_hash,
)
from ..errors import (
    GovernanceViolationError,
    InvariantError,
    NotFoundError,
    OpenOntologyError,
    PermissionDeniedError,
    SideChannelViolationError,
)
from .clock import Clock
from ..memory import EpisodeCase, KnowledgeDoc, MemoryBudgetPolicy
from .memory_store import (
    MemoryRetrieverAdapter,
    memory_entity_visible_to_actor,
    validate_memory_invariants_in_tx,
)
from .multimodal import MultimodalPolicy, VisionPerceptionAdapter
from .role_leases import ACTIVE_ROLE_LEASE_VAR, RoleLeaseRegistry, build_role_leases_table
from ..world import WorldRef, make_world_uri
from .bindings import SQLBindingRegistry, build_bindings_table, enforce_runtime_caller_access
from .directory import ActorDirectory, ActorRecord, SQLActorDirectory, build_actors_table, resolve_session_actor
from .migrations import (
    BackupRecord,
    MigrationPlan,
    backup_sqlite_db,
    build_migrations_table,
    init_runtime_schema,
    list_schema_migrations,
    list_sqlite_backups,
    plan_schema_migration,
    resolve_sqlite_file_path,
)
from .orm_compiler import compile_ontology_tables, runtime_metadata
from .osdk import OSDK
from .security import (
    RESERVED_SYSTEM_ROLES,
    collect_masked_fields,
    collect_sensitive_values,
    decimal_sort_key,
    json_safe as _json_safe,
    redact_masked_data,
    rls_scope_matches,
    sanitize_error_message,
    validate_and_rewrite_read_sql,
)
from .sync_rules import (
    SyncRule,
    evaluate_sync_rules_in_savepoint,
    on_sync_outbox_acknowledged,
    on_sync_outbox_failed,
    on_sync_outbox_requeued,
    query_sync_links,
    sync_link_key,
    validate_sync_rule,
)
from .work_barriers import (
    ConcurrentDispatchPool,
    build_work_dispatch_table,
    dispatch_pending_work_queue as _dispatch_pending_work_queue,
    dispatch_post_commit_work_queue as _dispatch_post_commit_work_queue,
    enqueue_barriers_in_tx as _enqueue_barriers_in_tx,
    enqueue_open_work_items_in_tx as _enqueue_open_work_items_in_tx,
    evaluate_work_item_barriers_in_tx as _evaluate_work_item_barriers_in_tx,
    sweep_expired_barriers as _sweep_expired_barriers,
    work_dispatch_records as _work_dispatch_records,
)
from .outbox_dispatch import WEBHOOK_DISPATCH_CTX_VAR

if TYPE_CHECKING:
    from .runner import LLMClient

TEntity = TypeVar("TEntity", bound=Entity)

_IN_TX_DEPTH_VAR: ContextVar[int] = ContextVar("oo_in_tx_depth", default=0)
_DISPATCH_DEPTH_VAR: ContextVar[int] = ContextVar("oo_dispatch_depth", default=0)
_BEGIN_IMMEDIATE_VAR: ContextVar[bool] = ContextVar("oo_begin_immediate", default=False)


class InboxHandlerProtocol(Protocol):
    """Protocol implemented by RoleRunner & peripheral Adapters bound via ``runtime.bind``."""

    def handle_work_item(self, runtime: "OntologyRuntime", work_item: dict[str, Any]) -> Any: ...


from ._tx_context import (
    _ReadOnlyEntityView,
    _ReadOnlySessionContext,
    _SessionTxContext,
    _TxChangeTracker,
    _build_system_tables,
    _extract_session_diffs,
    _format_visible_tx_outputs,
    _validate_fsm_transitions,
)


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
        auto_migrate: bool | None = None,
        auto_backup: bool | None = None,
        backup_keep_last: int = 14,
        sync_agent_timeout_seconds: float | None = 30.0,
        world_uri: str | None = None,
        dispatch_mode: Literal["inline", "concurrent"] = "inline",
        max_dispatch_workers: int = 8,
    ) -> None:
        self.ontology = ontology
        self.world_uri: str = str(world_uri or make_world_uri(ontology.name, "default"))
        self.db_url = db_url
        self.auto_dispatch = auto_dispatch
        self.dispatch_mode: Literal["inline", "concurrent"] = "concurrent" if dispatch_mode == "concurrent" else "inline"
        self._dispatch_pool: ConcurrentDispatchPool | None = (
            ConcurrentDispatchPool(max_workers=max_dispatch_workers) if self.dispatch_mode == "concurrent" else None
        )
        self._max_dispatch_depth = max_dispatch_depth
        self._write_lock = threading.RLock()
        self._strict_schema = strict_schema
        self._auto_migrate = (
            bool(auto_migrate)
            if auto_migrate is not None
            else str(os.environ.get("OO_AUTO_MIGRATE", "")).strip().lower() in ("1", "true", "yes", "on")
        )
        self._auto_backup = (
            bool(auto_backup)
            if auto_backup is not None
            else str(os.environ.get("OO_AUTO_BACKUP", "")).strip().lower() in ("1", "true", "yes", "on")
        )
        self._backup_keep_last = max(1, int(backup_keep_last))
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
        else:
            engine_kwargs["pool_pre_ping"] = True
            engine_kwargs["pool_size"] = int(os.environ.get("OO_DB_POOL_SIZE", "10") or "10")
            engine_kwargs["max_overflow"] = int(os.environ.get("OO_DB_MAX_OVERFLOW", "20") or "20")
        self.engine: Engine = create_engine(db_url, **engine_kwargs)
        if url_obj.drivername.startswith("sqlite"):
            is_file_sq = self._is_file_sqlite

            @sa_event.listens_for(self.engine, "connect")
            def _configure_sqlite_conn(dbapi_conn: Any, _conn_record: Any) -> None:
                dbapi_conn.create_function("oo_dec_key", 1, decimal_sort_key)
                # Always disable pysqlite's implicit transaction management so SQLAlchemy's explicit
                # BEGIN / SAVEPOINT / ROLLBACK nesting works identically on :memory: and file SQLite!
                dbapi_conn.isolation_level = None
                if is_file_sq:
                    cur = dbapi_conn.cursor()
                    try:
                        cur.execute("PRAGMA journal_mode=WAL")
                        cur.execute("PRAGMA busy_timeout=10000")
                        cur.execute("PRAGMA foreign_keys=ON")
                    finally:
                        cur.close()

            @sa_event.listens_for(self.engine, "begin")
            def _sqlite_begin(conn: Any) -> None:
                if is_file_sq and _BEGIN_IMMEDIATE_VAR.get():
                    conn.exec_driver_sql("BEGIN IMMEDIATE")
                else:
                    conn.exec_driver_sql("BEGIN")

        self._session_factory = sessionmaker(bind=self.engine, expire_on_commit=False, future=True)
        self._sys_meta = MetaData()
        (
            self._registry_tbl,
            self._ledger_tbl,
            self._outbox_tbl,
            self._webhook_tbl,
            self._actors_tbl,
            self._sync_links_tbl,
        ) = _build_system_tables(self._sys_meta)
        self._actor_directory: ActorDirectory = SQLActorDirectory(self, self._actors_tbl)
        self._bindings_tbl = build_bindings_table(self._sys_meta)
        self._migrations_tbl = build_migrations_table(self._sys_meta)
        self._work_dispatch_tbl = build_work_dispatch_table(self._sys_meta)
        self._role_leases_tbl = build_role_leases_table(self._sys_meta)
        self._world_bindings: SQLBindingRegistry = SQLBindingRegistry(self, self._bindings_tbl)
        self._role_leases: RoleLeaseRegistry = RoleLeaseRegistry(self, self._role_leases_tbl)
        self._world_bindings.add_revoke_hook(lambda b: self._role_leases.revoke_for_binding(b.binding_id))
        self.last_migration: dict[str, Any] | None = None
        self.require_registered_actors: bool = False

        # Dependency Injection bindings: target_name -> RoleRunner | ServiceAdapter | AgentAdapter
        self._bindings: dict[str, Any] = {}
        # PSM-private external sync channels & declarative sync rules (invisible to PIM & M0 business cards)
        self._sync_channels: dict[str, Any] = {}
        self._sync_rules: list[SyncRule] = []
        self._sandbox_isolated: bool = False
        self._sandbox_allow_readonly: bool = True
        self._sandbox_allow_federated_relay: bool = False
        self.sandbox_intercepted_calls: list[dict[str, Any]] = []
        self.gateway: Any = None
        self._attachment_store: Any = None
        self._multimodal_policy: MultimodalPolicy = MultimodalPolicy()
        self._vision_adapter: VisionPerceptionAdapter | None = None
        self._memory_budget: MemoryBudgetPolicy = MemoryBudgetPolicy()
        self._memory_retriever: MemoryRetrieverAdapter | None = None
        self._commit_listeners: list[Callable[[ActionResult], None]] = []
        self.dispatch_log: list[dict[str, Any]] = []
        self.failed_dispatches: list[dict[str, Any]] = []
        self.reply_log: list[dict[str, Any]] = []
        self.barrier_log: list[dict[str, Any]] = []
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
        """Dispose underlying DB engine connections and dispatch worker pool cleanly."""
        if self._dispatch_pool is not None:
            self._dispatch_pool.shutdown()
        self.engine.dispose()

    @staticmethod
    def _is_sqlite_busy_error(exc: BaseException) -> bool:
        if not isinstance(exc, OperationalError):
            return False
        low = str(exc).lower()
        return (
            "database is locked" in low
            or "database table is locked" in low
            or "sqlite_busy" in low
            or "busy" in low
        )

    def _run_write_tx(self, fn: Callable[[Any], Any], *, max_retries: int = 8) -> Any:
        """Run a DB write callback under ``BEGIN IMMEDIATE`` (on SQLite) with short jittered busy-retry."""
        attempts = max(1, int(max_retries))
        for idx in range(attempts):
            imm_token = _BEGIN_IMMEDIATE_VAR.set(self._is_file_sqlite)
            try:
                with self._write_lock:
                    with self.engine.begin() as conn:
                        return fn(conn)
            except OperationalError as exc:
                if not (self._is_file_sqlite and self._is_sqlite_busy_error(exc) and idx + 1 < attempts):
                    raise
                delay = min(0.35, 0.02 * (1.7**idx)) + random.uniform(0.0, 0.025)
                time.sleep(delay)
            finally:
                _BEGIN_IMMEDIATE_VAR.reset(imm_token)
        raise RuntimeError("Unreachable write transaction retry loop")

    @property
    def actors(self) -> ActorDirectory:
        """Runtime IAM ActorDirectory (built-in ``ontology_actors`` table or plugged enterprise directory)."""
        return self._actor_directory

    @property
    def world_bindings(self) -> SQLBindingRegistry:
        """Fractal ``WorldBinding`` slot registry (RFC-0010, synced with ``actors``)."""
        return self._world_bindings

    @property
    def role_leases(self) -> RoleLeaseRegistry:
        """Short-lived, binding-bound, CRL-checked RoleLease registry (RFC-0013)."""
        return self._role_leases

    @property
    def world_ref(self) -> WorldRef:
        return WorldRef.for_ontology(self.ontology.name, instance_id=self.world_uri.rsplit("/", 1)[-1], display_name=self.ontology.name)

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

    def generate_next_id(
        self,
        entity_cls: type[Entity],
        *,
        prefix: str = "",
        session: Session | None = None,
        extra_existing: set[str] | None = None,
    ) -> str:
        """Generate a collision-free sequential ID across committed + in-flight entities.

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
        pk_col = getattr(entity_cls, pk_name)
        existing: set[str] = set(extra_existing or ())
        if session is not None:
            with session.no_autoflush:
                existing.update(str(v) for v in session.scalars(select(pk_col)).all() if v is not None)
                for obj in session.new:
                    if isinstance(obj, entity_cls):
                        pv = getattr(obj, pk_name, None)
                        if pv:
                            existing.add(str(pv))
        else:
            with self._session_factory() as own_session:
                existing.update(str(v) for v in own_session.scalars(select(pk_col)).all() if v is not None)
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
            if self._sandbox_isolated and not (
                self._sandbox_allow_federated_relay and getattr(handler, "federated_relay_bound", False)
            ):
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
            if self._sandbox_isolated and not (
                self._sandbox_allow_federated_relay and getattr(handler, "federated_relay_bound", False)
            ):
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
        if rls_tags and any(str(v).strip() == "*" for v in rls_tags.values()):
            raise PermissionDeniedError(
                "Wildcard rls_tags='*' is forbidden on bind_role(); bind explicit tenant values instead",
                code="WILDCARD_RLS_FORBIDDEN",
            )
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

    def enable_sandbox_isolation(
        self,
        *,
        allow_readonly: bool = True,
        allow_federated_relay: bool = False,
    ) -> None:
        """Hard-circuit-break all bound external ServiceInterface, AgentInterface & PSM sync channel writes."""
        from .adapters import SandboxAdapterGuard

        self._sandbox_isolated = True
        self._sandbox_allow_readonly = allow_readonly
        self._sandbox_allow_federated_relay = bool(allow_federated_relay)
        for name, handler in list(self._bindings.items()):
            if isinstance(handler, SandboxAdapterGuard):
                continue
            if name in self.ontology.service_interfaces:
                if allow_federated_relay and getattr(handler, "federated_relay_bound", False):
                    continue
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
        for cname, chandler in list(self._sync_channels.items()):
            if isinstance(chandler, SandboxAdapterGuard):
                continue
            self._sync_channels[cname] = SandboxAdapterGuard(
                chandler,
                target_name=cname,
                kind="service_interface",
                intercept_log=self.sandbox_intercepted_calls,
                allow_readonly=allow_readonly,
            )

    def bind_sync_channel(self, channel_name: str, adapter: Any) -> None:
        """Register a PSM-private external sync adapter (invisible to PIM & M0 business UI)."""
        from .adapters import SandboxAdapterGuard

        clean = str(channel_name or "").strip()
        if not clean:
            raise ValueError("bind_sync_channel requires a non-empty channel_name")
        eff_adapter = adapter
        if self._sandbox_isolated and not isinstance(adapter, SandboxAdapterGuard):
            eff_adapter = SandboxAdapterGuard(
                adapter,
                target_name=clean,
                kind="service_interface",
                intercept_log=self.sandbox_intercepted_calls,
                allow_readonly=self._sandbox_allow_readonly,
            )
        self._sync_channels[clean] = eff_adapter

    def bind_sync_rule(self, rule: SyncRule) -> None:
        """Register a declarative PSM transactional sync rule (RFC-0004, transparent to PIM & M0 UI)."""
        validate_sync_rule(self, rule)
        self._sync_rules = [r for r in self._sync_rules if r.rule_id != rule.rule_id]
        self._sync_rules.append(rule)

    def sync_links(
        self,
        *,
        target: str | None = None,
        entity_type: str | None = None,
        entity_id: str | None = None,
        sync_status: str | None = None,
        limit: int = 200,
        actor: Actor | None = None,
        unmasked: bool = False,
    ) -> list[dict[str, Any]]:
        """FDE/diagnostic readback of PSM ``ontology_sync_links`` (RLS & masked-redacted)."""
        return query_sync_links(
            self,
            target=target,
            entity_type=entity_type,
            entity_id=entity_id,
            sync_status=sync_status,
            limit=limit,
            actor=actor,
            unmasked=unmasked,
        )

    def crosswalk_external_id(self, target: str, entity_type: str, entity_id: str) -> str | None:
        """Look up the PSM-bound external ID for ``(target, entity_type, entity_id)``."""
        lkey = sync_link_key(str(target), str(entity_type), str(entity_id))
        with self.engine.connect() as conn:
            row = conn.execute(
                select(self._sync_links_tbl.c.external_id).where(self._sync_links_tbl.c.link_key == lkey)
            ).first()
        return str(row[0]) if (row is not None and row[0]) else None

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

        # Validate declarative PSM SyncRules target bindings (RFC-0004)
        for srule in self._sync_rules:
            if srule.target not in self._sync_channels and srule.target not in self._bindings:
                errors.append(
                    f"SyncRule {srule.rule_id!r} targets unbound sync channel/service {srule.target!r}"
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
            "bound_sync_channels": sorted(self._sync_channels.keys()),
            "sync_rules": [
                {"rule_id": r.rule_id, "entity": r.entity_name, "target": r.target, "operation": r.operation}
                for r in self._sync_rules
            ],
            "public_services": sorted(self.ontology.public_services.keys()),
            "public_roles": sorted(self.ontology.public_roles.keys()),
        }

    def on_commit(self, listener: Callable[[ActionResult], None]) -> None:
        """Register a read-only Post-Commit listener (runs outside the DB transaction)."""
        self._commit_listeners.append(listener)

    def sandbox_intercepts(self, *, actor: Actor | None = None) -> list[dict[str, Any]]:
        """Return a snapshot list of external write calls blocked by sandbox isolation (RLS, PSM transparency & masked governed)."""
        by_ent, all_masked = collect_masked_fields(self.ontology)
        need_redact = actor is None or not actor.unmasked
        stored_sens = self._collect_stored_masked_values() if (need_redact and self.sandbox_intercepted_calls and all_masked) else set()
        out: list[dict[str, Any]] = []
        for rec in self.sandbox_intercepted_calls:
            if actor is not None and actor.role != "admin":
                if str(rec.get("origin") or "domain_commitment") == "psm_sync":
                    continue
                scope = rec.get("rls_tags") if isinstance(rec.get("rls_tags"), Mapping) else None
                if scope is not None and not rls_scope_matches(actor, scope):
                    continue
                if scope is None and rec.get("item_id"):
                    wi_scope = self._work_item_rls_scope(str(rec["item_id"]))
                    if not rls_scope_matches(actor, wi_scope):
                        continue
            item = dict(rec)
            if need_redact:
                item = redact_masked_data(
                    item,
                    masked_keys=all_masked,
                    by_entity=by_ent,
                    sensitive_values=stored_sens,
                    match_sensitive_tokens=True,
                )
            out.append(item)
        return out

    def attach_gateway(self, gateway: Any) -> Any:
        """Attach a configured ``RuntimeGateway`` to this runtime for FDE pre-flight verification."""
        self.gateway = gateway
        return gateway

    def attach_attachment_store(self, store: Any) -> Any:
        """Attach a hardened ``AttachmentStore`` for OSDK uploads and multimodal Role inspection."""
        self._attachment_store = store
        return store

    @property
    def attachment_store(self) -> Any:
        return self._attachment_store

    def configure_multimodal(
        self,
        *,
        policy: MultimodalPolicy | None = None,
        vision_adapter: VisionPerceptionAdapter | None = None,
    ) -> None:
        """Configure multimodal inspection budgets and optional OCR/VLM sidecar adapter."""
        if policy is not None:
            self._multimodal_policy = policy
        if vision_adapter is not None:
            self._vision_adapter = vision_adapter

    @property
    def multimodal_policy(self) -> MultimodalPolicy:
        return self._multimodal_policy

    @property
    def vision_adapter(self) -> VisionPerceptionAdapter | None:
        return self._vision_adapter

    def configure_memory(
        self,
        *,
        budget: MemoryBudgetPolicy | None = None,
        retriever: MemoryRetrieverAdapter | None = None,
    ) -> None:
        """Configure enterprise dual-memory handbook budgets and optional Pre-Filtered semantic retriever."""
        if budget is not None:
            self._memory_budget = budget
        if retriever is not None:
            self._memory_retriever = retriever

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

    def _init_schema(self) -> None:
        self.last_migration = init_runtime_schema(
            self,
            strict_schema=self._strict_schema,
            auto_migrate=self._auto_migrate,
            auto_backup=self._auto_backup,
            backup_keep_last=self._backup_keep_last,
        )

    def plan_migration(self) -> MigrationPlan:
        """Return a dry-run schema migration plan comparing live DB tables against current PIM."""
        entity_tables = compile_ontology_tables(self.ontology)
        return plan_schema_migration(self, entity_tables, self.ontology.describe())

    def schema_migrations(self, *, limit: int = 50) -> list[dict[str, Any]]:
        """Inspect applied additive schema migration history (newest first)."""
        return list_schema_migrations(self, limit=limit)

    def backup_database(
        self,
        *,
        reason: str = "manual",
        backup_dir: Path | str | None = None,
        keep_last: int | None = None,
    ) -> BackupRecord:
        """Create an ACID-consistent online backup (SQLite online backup or PostgreSQL pg_dump)."""
        keep = self._backup_keep_last if keep_last is None else keep_last
        db_file = resolve_sqlite_file_path(self.db_url)
        if db_file is not None:
            return backup_sqlite_db(
                db_file,
                backup_dir=backup_dir,
                reason=reason,
                keep_last=keep,
            )
        if self.engine.dialect.name == "postgresql":
            from .migrations import backup_postgres_db

            eff_dir = backup_dir or os.environ.get("OO_BACKUP_DIR") or (Path.cwd() / ".backups")
            return backup_postgres_db(
                self.db_url,
                backup_dir=eff_dir,
                reason=reason,
                keep_last=keep,
            )
        raise GovernanceViolationError(
            "Online backup requires a file-backed sqlite:/// or postgresql:// database URL",
            code="BACKUP_UNSUPPORTED_DIALECT",
        )

    def list_backups(self, *, backup_dir: Path | str | None = None) -> list[BackupRecord]:
        """List verified backup snapshots for this runtime's database (SQLite or PostgreSQL)."""
        db_file = resolve_sqlite_file_path(self.db_url)
        if db_file is not None:
            return list_sqlite_backups(db_file, backup_dir=backup_dir)
        if self.engine.dialect.name == "postgresql":
            from .migrations import list_postgres_backups

            eff_dir = backup_dir or os.environ.get("OO_BACKUP_DIR") or (Path.cwd() / ".backups")
            return list_postgres_backups(self.db_url, backup_dir=eff_dir)
        return []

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

    def _is_rls_unscoped(self, actor: Actor) -> bool:
        if actor.role == "admin":
            return True
        if actor.rls_tags:
            return False
        if actor.role == "ClockDaemon":
            return True
        rspec = self.ontology.roles.get(actor.role)
        return bool(rspec and getattr(rspec, "rls_unscoped", False))

    def _entity_has_effective_rls(
        self,
        entity_cls: type[Entity],
        _visited: frozenset[str] = frozenset(),
    ) -> bool:
        if entity_cls.__oo_rls__:
            return True
        if entity_cls.__name__ in _visited:
            return False
        next_v = _visited | {entity_cls.__name__}
        for _ref_f, tgt_name in getattr(entity_cls, "__oo_refs__", {}).items():
            tgt_cls = self.ontology.entities.get(tgt_name)
            if tgt_cls is not None and tgt_cls is not entity_cls and self._entity_has_effective_rls(tgt_cls, next_v):
                return True
        return False

    def _rls_allows(
        self,
        actor: Actor,
        entity: Entity,
        *,
        session: Session | None = None,
        _visited: frozenset[str] = frozenset(),
    ) -> bool:
        if isinstance(entity, (KnowledgeDoc, EpisodeCase)):
            return memory_entity_visible_to_actor(self, actor, entity)
        if self._is_rls_unscoped(actor):
            return True
        if isinstance(entity, WorkItemGroup):
            g_scope = getattr(entity, "rls_scope", None) or {}
            if actor.rls_tags and not g_scope:
                return False
            if not self._work_item_rls_allows(actor, g_scope):
                return False
            if bool(getattr(entity, "suppress_member_replies", False)):
                allowed_group_roles = {
                    "admin",
                    str(getattr(entity, "from_role", "") or "").strip(),
                    str(getattr(entity, "reply_role", "") or "").strip(),
                }
                if actor.role not in allowed_group_roles:
                    return False
        elif isinstance(entity, WorkItem):
            if not self._work_item_rls_allows(actor, getattr(entity, "rls_scope", None)):
                return False
        ecls = type(entity)
        rls_cols = ecls.__oo_rls__
        for col in rls_cols:
            if col not in actor.rls_tags:
                return False
            actor_v = str(actor.rls_tags[col])
            if str(getattr(entity, col, "")) != actor_v:
                return False

        # Inherited parent RLS via forward Ref[Parent] when non-WorkItem child entity declares no direct rls_tag
        if not rls_cols and not isinstance(entity, (WorkItem, WorkItemGroup)) and ecls.__name__ not in _visited:
            next_v = _visited | {ecls.__name__}
            grouped: dict[str, list[tuple[str, type[Entity]]]] = {}
            for ref_field, tgt_name in getattr(ecls, "__oo_refs__", {}).items():
                tgt_cls = self.ontology.entities.get(tgt_name)
                if tgt_cls is None or tgt_cls is ecls or tgt_name in next_v:
                    continue
                if self._entity_has_effective_rls(tgt_cls, next_v):
                    grouped.setdefault(tgt_name, []).append((ref_field, tgt_cls))
            if grouped:
                from sqlalchemy.orm import object_session as _sa_obj_session

                eff_sess = session or _sa_obj_session(entity)
                own_sess = None
                try:
                    if eff_sess is None:
                        own_sess = self._session_factory()
                        eff_sess = own_sess
                    matched_at_least_one_group = False
                    for _tgt_name, ref_list in grouped.items():
                        populated_refs = [
                            (rf, tc, getattr(entity, rf, None))
                            for rf, tc in ref_list
                            if getattr(entity, rf, None) is not None
                        ]
                        if not populated_refs:
                            all_nullable = all(
                                bool(ecls.__oo_fields__.get(rf) and ecls.__oo_fields__[rf].nullable)
                                for rf, _ in ref_list
                            )
                            if all_nullable and len(grouped) > 1:
                                continue
                            return False
                        matched_any = False
                        for _ref_field, tgt_cls, ref_pk in populated_refs:
                            with eff_sess.no_autoflush:
                                parent_obj = eff_sess.get(tgt_cls, ref_pk)
                                if parent_obj is None:
                                    pk_attr = tgt_cls.primary_key_name()
                                    for cand in eff_sess.new:
                                        if isinstance(cand, tgt_cls) and getattr(cand, pk_attr, None) == ref_pk:
                                            parent_obj = cand
                                            break
                            if parent_obj is not None and self._rls_allows(
                                actor, parent_obj, session=eff_sess, _visited=next_v
                            ):
                                matched_any = True
                                break
                        if not matched_any:
                            return False
                        matched_at_least_one_group = True
                    if not matched_at_least_one_group:
                        return False
                finally:
                    if own_sess is not None:
                        own_sess.close()
        return True

    def _check_no_masked_filter(self, entity_cls: type[Entity], filters: dict[str, Any]) -> None:
        masked = entity_cls.__oo_masked__
        bad = sorted(set(filters.keys()) & masked)
        if bad:
            raise SideChannelViolationError(
                f"Filtering on masked fields {bad} of {entity_cls.__name__} is forbidden",
                code="MASKED_PREDICATE_FORBIDDEN",
            )

    def _enforce_registered_actor(self, actor: Actor) -> None:
        enforce_runtime_caller_access(self, actor)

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
        _, all_masked = collect_masked_fields(self.ontology)
        eff_params = dict(params)
        eff_params.pop("_binding_id", None)
        eff_params.pop("_lease_id", None)
        active_lease = ACTIVE_ROLE_LEASE_VAR.get()
        if active_lease is not None:
            eff_params["_binding_id"] = active_lease[0]
            eff_params["_lease_id"] = active_lease[1]
        sens_vals = collect_sensitive_values(eff_params, all_masked)
        safe_err = sanitize_error_message(error_message, sensitive_values=sens_vals) if error_message else error_message
        row = {
            "run_id": run_id,
            "actor_id": actor.actor_id,
            "actor_role": actor.role,
            "actor_rls_tags_json": json.dumps(dict(actor.rls_tags), sort_keys=True, ensure_ascii=False),
            "action_name": action_name,
            "params_json": json.dumps(_json_safe(eff_params), ensure_ascii=False),
            "diff_json": json.dumps([_json_safe(d.model_dump(mode="python")) for d in diffs], ensure_ascii=False),
            "status": status,
            "error_code": error_code,
            "error_message": safe_err,
            "created_at": datetime.now(timezone.utc),
        }
        if conn is not None:
            conn.execute(self._ledger_tbl.insert().values(**row))
        else:
            self._run_write_tx(lambda own_conn: own_conn.execute(self._ledger_tbl.insert().values(**row)))

    # -- Governed internal Service execution (readonly ReadContext or ACID) -
    def execute_service(
        self,
        actor: Actor,
        service_ref: type[Service] | str | Callable[..., Any],
        op_name: str | None = None,
        /,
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

        self._enforce_registered_actor(actor)
        role_spec = self.ontology.roles.get(actor.role)
        if not self.ontology.is_service_op_allowed(actor.role, svc_spec, op_spec, role_spec=role_spec):
            raise PermissionDeniedError(
                f"Role {actor.role!r} is not allowed to invoke readonly service op {op_spec.full_name!r}",
                code="PERMISSION_DENIED",
            )

        try:
            validated = op_spec.params_model.model_validate(kwargs)
            clean_params = {k: getattr(validated, k) for k in op_spec.params_model.model_fields}
        except ValidationError as exc:
            raise InvariantError(
                f"Invalid parameters for {op_spec.full_name}: {sanitize_error_message(str(exc))}",
                code="INVALID_PARAMS",
            ) from exc

        with self._session_factory() as session:
            session.autoflush = False
            try:
                # Gate 6 Public Service Boundary: anonymous public visitors without tenant rls_tags
                # delegate internal Entity reads to the Gate-6-verified public Service (which NEVER returns
                # Entities directly, only stripped Value DTOs). Tenant-scoped callers (actor.rls_tags non-empty)
                # ALWAYS retain strict tenant RLS filtering!
                ctx_actor = (
                    Actor(actor_id=actor.actor_id, role="admin", rls_tags={}, unmasked=False)
                    if (
                        svc_spec.public
                        and op_spec.public
                        and not actor.rls_tags
                        and (actor.role == "__public__" or (role_spec is not None and role_spec.public))
                    )
                    else actor
                )
                rx = _ReadOnlySessionContext(self, session, ctx_actor)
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
                    ret_val = TypeAdapter(op_spec.return_type).validate_python(ret_val)
                if not actor.unmasked:
                    by_ent, all_masked = collect_masked_fields(self.ontology)
                    if all_masked and isinstance(ret_val, (dict, list)):
                        stored_sens = self._collect_stored_masked_values()
                        ret_val = redact_masked_data(
                            ret_val,
                            masked_keys=all_masked,
                            by_entity=by_ent,
                            sensitive_values=stored_sens,
                            match_sensitive_tokens=True,
                        )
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

    def _format_validation_error_zh(self, exc: ValidationError, spec: Any) -> str:
        """Translate Pydantic ``ValidationError`` into clean Chinese business wording (zero URLs/class names)."""
        hints = self.ontology.infer_action_param_hints(spec)
        target_entities: list[type[Entity]] = []
        seen_e: set[str] = set()
        for h in hints.values():
            ai = h.get("auto_id") if isinstance(h, Mapping) else None
            if isinstance(ai, Mapping) and ai.get("entity"):
                ec = self.ontology.entities.get(str(ai["entity"]))
                if ec is not None and ec.__name__ not in seen_e:
                    seen_e.add(ec.__name__)
                    target_entities.append(ec)
        if spec.entity_cls is not None and spec.entity_cls.__name__ not in seen_e:
            seen_e.add(spec.entity_cls.__name__)
            target_entities.append(spec.entity_cls)
        try:
            sem = self.ontology._extract_action_semantics(spec, self.ontology.entities)
            for en, _ in sem.get("creates", ()):
                ec = self.ontology.entities.get(en)
                if ec is not None and en not in seen_e:
                    seen_e.add(en)
                    target_entities.append(ec)
        except Exception:
            pass

        def _param_label(pname: str) -> str:
            for ec in target_entities:
                fm = ec.__oo_fields__.get(pname)
                if fm is not None and fm.description:
                    return str(fm.description).strip()
            h = hints.get(pname) or {}
            if h.get("description"):
                return str(h["description"]).strip()
            fi = spec.params_model.model_fields.get(pname)
            if fi is not None and fi.description:
                return str(fi.description).strip()
            return pname

        parts: list[str] = []
        for err_item in exc.errors(include_url=False):
            loc = err_item.get("loc") or ()
            pname = str(loc[0]) if loc else ""
            lbl = _param_label(pname) if pname else "输入参数"
            etype = str(err_item.get("type") or "")
            if etype == "missing":
                parts.append(f"缺少必填项「{lbl}」")
            elif etype in ("decimal_parsing", "decimal_type", "float_parsing", "float_type", "int_parsing", "int_type"):
                parts.append(f"「{lbl}」数值格式无效")
            elif etype in ("bool_parsing", "bool_type"):
                parts.append(f"「{lbl}」应为是或否")
            elif "date" in etype or "time" in etype:
                parts.append(f"「{lbl}」日期或时间格式无效")
            elif etype in ("literal_error", "enum"):
                parts.append(f"「{lbl}」取值不在允许范围内")
            else:
                parts.append(f"「{lbl}」格式校验未通过")
        uniq = list(dict.fromkeys(parts))
        return "参数校验未通过：" + ("；".join(uniq) if uniq else "请核对必填项与数据格式")

    # -- Pure local governed execution engine (ZERO external IO in TX!) ----
    def execute(
        self,
        actor: Actor,
        action_ref: str | Callable[..., Any],
        /,
        *,
        dry_run: bool = False,
        expected_diff_hash: str | None = None,
        **kwargs: Any,
    ) -> ActionResult:
        if any(k in kwargs for k in ("_via_webhook_gateway", "_webhook_receipt", "_actor")):
            raise GovernanceViolationError(
                "禁止通过业务参数注入系统保留内部标志（_via_webhook_gateway / _webhook_receipt / _actor）",
                code="RESERVED_PARAM_FORBIDDEN",
            )
        _via_webhook_gateway, _webhook_receipt = WEBHOOK_DISPATCH_CTX_VAR.get()
        # Consume once immediately so inline Post-Commit WorkItem / SyncRule downstream execute() calls
        # NEVER inherit the parent webhook's gateway privilege or idempotency receipt!
        wh_clear_tok = WEBHOOK_DISPATCH_CTX_VAR.set((False, None))
        try:
            return self._execute_consumed(
                actor,
                action_ref,
                dry_run=dry_run,
                expected_diff_hash=expected_diff_hash,
                _via_webhook_gateway=_via_webhook_gateway,
                _webhook_receipt=_webhook_receipt,
                **kwargs,
            )
        finally:
            WEBHOOK_DISPATCH_CTX_VAR.reset(wh_clear_tok)

    def _execute_consumed(
        self,
        actor: Actor,
        action_ref: str | Callable[..., Any],
        /,
        *,
        dry_run: bool = False,
        expected_diff_hash: str | None = None,
        _via_webhook_gateway: bool = False,
        _webhook_receipt: tuple[str, str, str] | None = None,
        **kwargs: Any,
    ) -> ActionResult:
        run_id = f"run_{uuid.uuid4().hex[:12]}"
        try:
            spec = self.ontology.resolve_action(action_ref)
        except KeyError as exc:
            raise NotFoundError(str(exc), code="ACTION_NOT_FOUND") from exc

        action_name = spec.name
        self._enforce_registered_actor(actor)
        role_spec = self.ontology.roles.get(actor.role)
        by_entity_masked, all_masked_fields = collect_masked_fields(self.ontology)
        param_sens_vals = collect_sensitive_values(kwargs, all_masked_fields)

        if spec.entity_cls is None:
            svc_spec_chk = self.ontology.services.get(spec.service_cls.__name__) if spec.service_cls is not None else None
            op_spec_chk = svc_spec_chk.operations.get(spec.method_name) if (svc_spec_chk is not None and spec.method_name is not None) else None
            is_wh_op = bool(op_spec_chk is not None and op_spec_chk.is_webhook)
            if is_wh_op:
                allowed = _via_webhook_gateway or actor.role == "admin"
                err = PermissionDeniedError("系统回调接口仅限外部通道验签推送，禁止直接调用", code="WEBHOOK_DIRECT_INVOKE_FORBIDDEN")
            else:
                allowed = self.ontology.is_role_allowed(actor.role, spec, role_spec=role_spec)
                err = PermissionDeniedError(f"Role {actor.role!r} is not allowed to invoke {action_name!r}")
            if not allowed:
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

        hints_for_auto = self.ontology.infer_action_param_hints(spec)
        blank_auto_id_params: dict[str, tuple[type[Entity], str]] = {}
        for pname, h_info in hints_for_auto.items():
            auto_info = h_info.get("auto_id") if isinstance(h_info, Mapping) else None
            if not isinstance(auto_info, Mapping):
                continue
            raw_v = kwargs.get(pname)
            if raw_v is None or (isinstance(raw_v, str) and not raw_v.strip()):
                ecls_auto = self.ontology.entities.get(str(auto_info.get("entity") or ""))
                if ecls_auto is not None:
                    blank_auto_id_params[pname] = (ecls_auto, str(auto_info.get("prefix") or ""))

        def _validate_params(raw_p: Mapping[str, Any], *, log_rejection: bool = True) -> dict[str, Any]:
            try:
                validated = spec.params_model.model_validate(raw_p)
                return {k: getattr(validated, k) for k in spec.params_model.model_fields}
            except ValidationError as exc:
                friendly_val = self._format_validation_error_zh(exc, spec)
                safe_val_msg = sanitize_error_message(friendly_val, sensitive_values=param_sens_vals)
                err_v = InvariantError(safe_val_msg, code="INVALID_PARAMS")
                if log_rejection and not dry_run:
                    self._append_ledger(
                        run_id=run_id,
                        actor=actor,
                        action_name=action_name,
                        params=dict(raw_p),
                        diffs=(),
                        status="REJECTED",
                        error_code=err_v.code,
                        error_message=safe_val_msg,
                    )
                    setattr(err_v, "run_id", run_id)
                raise err_v from exc

        pre_clean_params: dict[str, Any] | None = None
        if not blank_auto_id_params:
            pre_clean_params = _validate_params(kwargs)

        created_open_items: list[dict[str, Any]] = []
        replied_work_items: list[dict[str, Any]] = []
        staged_outbox: list[dict[str, Any]] = []
        result: ActionResult

        # Pure local DB transaction — NEVER holds a DB lock across external network calls!
        # Even dry_run flushes into a SAVEPOINT before rolling back, so file SQLite uses BEGIN IMMEDIATE
        # + short busy-retry on BOTH dry_run and commit to eliminate e3q8 read->write upgrade deadlocks!
        max_busy_attempts = 8 if self._is_file_sqlite else 1
        depth_token = _IN_TX_DEPTH_VAR.set(_IN_TX_DEPTH_VAR.get() + 1)
        imm_token = _BEGIN_IMMEDIATE_VAR.set(self._is_file_sqlite)
        try:
            lock_ctx = self._write_lock if not dry_run else threading.RLock()
            for busy_attempt in range(max_busy_attempts):
                created_open_items = []
                replied_work_items = []
                staged_outbox = []
                try:
                    with lock_ctx:
                        with self._session_factory() as session:
                            try:
                                with session.begin():
                                    if _webhook_receipt is not None and not dry_run:
                                        wh_key, _wh_svc, _wh_op = _webhook_receipt
                                        existing_wh = session.connection().execute(
                                            select(self._webhook_tbl).where(self._webhook_tbl.c.webhook_key == wh_key)
                                        ).mappings().first()
                                        if existing_wh is not None:
                                            stored = json.loads(existing_wh["result_json"]) if existing_wh["result_json"] else {}
                                            cached_val = (
                                                stored.get("value", stored)
                                                if isinstance(stored, dict) and list(stored.keys()) == ["value"]
                                                else stored
                                            )
                                            if not actor.unmasked and all_masked_fields:
                                                cached_val = redact_masked_data(
                                                    cached_val, masked_keys=all_masked_fields, by_entity=by_entity_masked
                                                )
                                            return ActionResult(
                                                run_id=str(existing_wh["run_id"]),
                                                action=action_name,
                                                status="COMMITTED",
                                                diff=(),
                                                return_value=cached_val,
                                            )

                                    eff_kwargs = dict(kwargs)
                                    auto_id_entities: dict[tuple[str, str], str] = {}
                                    if blank_auto_id_params:
                                        for ap_name, (ap_ecls, ap_pfx) in blank_auto_id_params.items():
                                            gen_id = self.generate_next_id(ap_ecls, prefix=ap_pfx, session=session)
                                            eff_kwargs[ap_name] = gen_id
                                            auto_id_entities[(ap_ecls.__name__, str(gen_id))] = ap_ecls.primary_key_name()
                                        clean_params = _validate_params(eff_kwargs, log_rejection=False)
                                    else:
                                        assert pre_clean_params is not None
                                        clean_params = dict(pre_clean_params)

                                    savepoint = session.begin_nested()
                                    # Gate 6 Public Boundary: when an anonymous unscoped public visitor (rls_tags={})
                                    # invokes a public Service @op or public Role Service @op, RBAC has already verified
                                    # allowed_actions on the real actor, and ledger/redaction still use the real actor
                                    # (unmasked=False); internal tx.require/query runs unscoped so public self-service
                                    # can resolve target records across branches without leaking tenant rls_tags.
                                    is_unscoped_public_svc = (
                                        not actor.rls_tags
                                        and spec.service_cls is not None
                                        and (
                                            (actor.role == "__public__" and spec.service_cls.__name__ in self.ontology.public_services)
                                            or (role_spec is not None and role_spec.public)
                                            or _via_webhook_gateway
                                        )
                                    )
                                    tx_actor = (
                                        Actor(actor_id=actor.actor_id, role="admin", rls_tags={}, unmasked=False)
                                        if is_unscoped_public_svc
                                        else actor
                                    )
                                    tx = _SessionTxContext(self, session, tx_actor)
                                    tracker = _TxChangeTracker()
                                    status_writes: list[tuple[Any, str, Any, Any]] = []
                                    sw_token = _TX_STATUS_WRITE_LOG.set(status_writes)
                                    sa_event.listen(session, "before_flush", tracker.capture)
                                    orig_exc: Exception | None = None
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
                                            if isinstance(instance, WorkItemGroup) and actor.role != "admin":
                                                if not getattr(instance, "rls_scope", None) and actor.rls_tags and not self._is_rls_unscoped(actor):
                                                    raise PermissionDeniedError(
                                                        f"受限租户岗位无权操作全局协同组 WorkItemGroup:{instance.group_id}",
                                                        code="RLS_WRITE_FORBIDDEN",
                                                    )
                                                owners = {
                                                    r for r in (getattr(instance, "from_role", ""), getattr(instance, "reply_role", "")) if r
                                                }
                                                if owners and actor.role not in owners:
                                                    raise PermissionDeniedError(
                                                        f"WorkItemGroup:{instance.group_id} 仅允许发起或裁决岗位（{sorted(owners)}）操作，当前岗位 {actor.role!r} 无权操作",
                                                        code="WORK_ITEM_GROUP_FORBIDDEN",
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

                                        session.flush()
                                        # Re-verify RLS ownership on ALL user-mutated/created entities BEFORE kernel barrier transitions
                                        # (prevents rls_tag tampering while allowing kernel barrier seal to update WorkItemGroup & auto-cancel siblings).
                                        user_touched_keys = set(tracker._created.keys()) | set(tracker._updated.keys())
                                        if tx_actor.role != "admin":
                                            scope_desc = (
                                                "，".join(f"{k}={v}" for k, v in tx_actor.rls_tags.items())
                                                if tx_actor.rls_tags
                                                else "未分配"
                                            )
                                            for (_et, _eid), (upd_obj, _bmap) in tracker._updated.items():
                                                if not self._rls_allows(tx_actor, upd_obj, session=session):
                                                    raise PermissionDeniedError(
                                                        f"当前岗位无权将记录修改到数据范围之外（当前数据范围：{scope_desc}）",
                                                        code="RLS_WRITE_FORBIDDEN",
                                                    )
                                            for (_et, _eid), new_obj in tracker._created.items():
                                                if not self._rls_allows(tx_actor, new_obj, session=session):
                                                    raise PermissionDeniedError(
                                                        f"当前岗位无权写入数据范围之外的新记录（当前数据范围：{scope_desc}）",
                                                        code="RLS_WRITE_FORBIDDEN",
                                                    )

                                        validate_memory_invariants_in_tx(
                                            session,
                                            list(tracker._created.values()),
                                            [u for u, _ in tracker._updated.values()],
                                        )
                                        suppressed_groups, sealed_barriers = _evaluate_work_item_barriers_in_tx(
                                            self,
                                            session,
                                            created_entities=tracker._created,
                                            updated_entities=tracker._updated,
                                            actor=tx_actor,
                                            run_id=run_id,
                                            dispatch_depth=_DISPATCH_DEPTH_VAR.get(),
                                        )
                                        diffs, created_open_items, replied_work_items = tracker.finalize(session)
                                        if suppressed_groups:
                                            replied_work_items = [
                                                it for it in replied_work_items
                                                if str(it.get("group_id") or "").strip() not in suppressed_groups
                                            ]
                                    except Exception as inner_exc:
                                        orig_exc = inner_exc
                                        raise
                                    finally:
                                        _TX_STATUS_WRITE_LOG.reset(sw_token)
                                        sa_event.remove(session, "before_flush", tracker.capture)
                                        if orig_exc is not None:
                                            try:
                                                if savepoint.is_active:
                                                    savepoint.rollback()
                                            except Exception:
                                                pass
                                    staged_outbox = list(tx._staged_outbox)
                                    for alloc_cls, alloc_ids in tx._allocated_ids.items():
                                        pk_attr = alloc_cls.primary_key_name()
                                        for aid in alloc_ids:
                                            auto_id_entities.setdefault((alloc_cls.__name__, str(aid)), pk_attr)

                                    try:
                                        _validate_fsm_transitions(
                                            diffs,
                                            self.ontology,
                                            status_writes=status_writes,
                                            created_keys=tracker._created.keys(),
                                        )
                                        session.flush()

                                        inv_tx = _SessionTxContext(
                                            self,
                                            session,
                                            Actor(actor_id="__invariant__", role="admin", unmasked=True),
                                        )
                                        for inv in self.ontology.invariants.values():
                                            if inv.fn(inv_tx) is False:
                                                inv_msg = (inv.description or "").strip() or f"业务红线校验未通过（{inv.code or inv.name}）"
                                                raise InvariantError(inv_msg, code=inv.code)

                                        # Evaluate PSM declarative SyncRules atomically inside the SAME SAVEPOINT (RFC-0004).
                                        # These stage origin='psm_sync' records that stay invisible to M0 business operators.
                                        psm_sync_outbox = evaluate_sync_rules_in_savepoint(
                                            self,
                                            session,
                                            inv_tx,
                                            diffs,
                                            actor,
                                            dry_run=dry_run,
                                        )
                                        if psm_sync_outbox:
                                            staged_outbox.extend(psm_sync_outbox)

                                        raw_diff_hash, visible_diffs, visible_outbox, safe_ret = _format_visible_tx_outputs(
                                            actor=actor,
                                            diffs=diffs,
                                            staged_outbox=staged_outbox,
                                            ret_val=ret_val,
                                            by_entity_masked=by_entity_masked,
                                            all_masked_fields=all_masked_fields,
                                            pre_state_snapshots=tracker._pre_snapshots,
                                            auto_id_entities=auto_id_entities or None,
                                        )
                                        if tx_actor.role != "admin" and not self._is_rls_unscoped(tx_actor):
                                            filtered_vdiffs = []
                                            for _vd in visible_diffs:
                                                _dk = (_vd.entity_type, _vd.entity_id)
                                                if _dk in user_touched_keys:
                                                    filtered_vdiffs.append(_vd)
                                                    continue
                                                _k_entry = tracker._updated.get(_dk)
                                                _k_obj = _k_entry[0] if _k_entry is not None else tracker._created.get(_dk)
                                                if _k_obj is None or self._rls_allows(tx_actor, _k_obj, session=session):
                                                    filtered_vdiffs.append(_vd)
                                            visible_diffs = filtered_vdiffs

                                        if dry_run:
                                            savepoint.rollback()
                                            return ActionResult(
                                                run_id=run_id,
                                                action=action_name,
                                                status="DRY_RUN",
                                                diff=tuple(visible_diffs),
                                                diff_hash=raw_diff_hash,
                                                staged_outbox=tuple(visible_outbox),
                                                return_value=safe_ret,
                                            )

                                        if expected_diff_hash is not None:
                                            legacy_visible_hash = compute_diff_hash(visible_diffs)
                                            exp_s = str(expected_diff_hash)
                                            # Reject unless matches true raw_diff_hash (which embeds full UPDATE pre_state!)
                                            # Legacy fallback applies ONLY when no UPDATE pre-state / outbox / masking exists
                                            raw_matches = exp_s == raw_diff_hash
                                            legacy_safe = (
                                                not staged_outbox
                                                and not tracker._pre_snapshots
                                                and visible_diffs == diffs
                                                and exp_s == legacy_visible_hash
                                            )
                                            if not (raw_matches or legacy_safe):
                                                raise GovernanceViolationError(
                                                    f"State drifted since dry_run preview for {action_name!r}: "
                                                    f"expected diff_hash {expected_diff_hash!r}, got {raw_diff_hash!r}",
                                                    code="STATE_DRIFT_SINCE_DRY_RUN",
                                                )

                                        if _webhook_receipt is not None:
                                            wh_key, wh_svc, wh_op = _webhook_receipt
                                            serialized_wh = _json_safe(ret_val)
                                            res_doc = serialized_wh if isinstance(serialized_wh, dict) else {"value": serialized_wh}
                                            session.connection().execute(
                                                self._webhook_tbl.insert().values(
                                                    webhook_key=wh_key,
                                                    service_name=wh_svc,
                                                    operation=wh_op,
                                                    run_id=run_id,
                                                    result_json=json.dumps(res_doc, ensure_ascii=False),
                                                    created_at=self.clock.now,
                                                )
                                            )

                                        self._append_ledger(
                                            run_id=run_id,
                                            actor=actor,
                                            action_name=action_name,
                                            params=eff_kwargs,
                                            diffs=diffs,
                                            status="COMMITTED",
                                            conn=session.connection(),
                                        )
                                        queued_work_dispatch_ids = _enqueue_open_work_items_in_tx(
                                            self,
                                            session.connection(),
                                            created_open_items,
                                            run_id=run_id,
                                            dispatch_depth=_DISPATCH_DEPTH_VAR.get(),
                                        )
                                        queued_barrier_dispatch_ids = _enqueue_barriers_in_tx(
                                            self,
                                            session.connection(),
                                            sealed_barriers,
                                            run_id=run_id,
                                        )
                                        savepoint.commit()
                                        result = ActionResult(
                                            run_id=run_id,
                                            action=action_name,
                                            status="COMMITTED",
                                            diff=tuple(visible_diffs),
                                            diff_hash=raw_diff_hash,
                                            staged_outbox=tuple(visible_outbox),
                                            return_value=safe_ret,
                                        )
                                    except Exception:
                                        try:
                                            if savepoint.is_active:
                                                savepoint.rollback()
                                        except Exception:
                                            pass
                                        raise
                            except OperationalError as op_exc:
                                if self._is_file_sqlite and self._is_sqlite_busy_error(op_exc) and busy_attempt + 1 < max_busy_attempts:
                                    raise
                                err_code = getattr(op_exc, "code", type(op_exc).__name__)
                                raw_err_msg = str(op_exc)
                                safe_err_msg = sanitize_error_message(raw_err_msg, sensitive_values=param_sens_vals)
                                setattr(op_exc, "run_id", run_id)
                                raise
                            except Exception as exc:
                                err_code = getattr(exc, "code", type(exc).__name__)
                                raw_err_msg = str(exc)
                                eff_sens = set(param_sens_vals)
                                if not actor.unmasked:
                                    try:
                                        eff_sens |= self._collect_stored_masked_values()
                                    except Exception:
                                        pass
                                safe_err_msg = sanitize_error_message(raw_err_msg, sensitive_values=eff_sens)
                                if not dry_run and not getattr(exc, "run_id", None):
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
                                    if isinstance(exc, OpenOntologyError):
                                        redacted_exc = type(exc)(safe_err_msg, code=str(err_code))
                                    else:
                                        redacted_exc = GovernanceViolationError(safe_err_msg, code=str(err_code))
                                    setattr(redacted_exc, "run_id", run_id)
                                    raise redacted_exc from None
                                raise
                    break
                except OperationalError as op_exc:
                    if self._is_file_sqlite and self._is_sqlite_busy_error(op_exc) and busy_attempt + 1 < max_busy_attempts:
                        delay = min(0.35, 0.02 * (1.7**busy_attempt)) + random.uniform(0.0, 0.025)
                        time.sleep(delay)
                        continue
                    raise
        finally:
            _IN_TX_DEPTH_VAR.reset(depth_token)
            _BEGIN_IMMEDIATE_VAR.reset(imm_token)

        # --- POST-COMMIT (outside DB transaction!) ---
        for listener in self._commit_listeners:
            listener(result)

        if self.auto_dispatch:
            post_dispatch_ids = list(queued_work_dispatch_ids) + list(queued_barrier_dispatch_ids)
            if post_dispatch_ids:
                _dispatch_post_commit_work_queue(
                    self,
                    post_dispatch_ids,
                    dispatch_depth_var=_DISPATCH_DEPTH_VAR,
                )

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
            if _DISPATCH_DEPTH_VAR.get() < self._max_dispatch_depth:
                d_tok = _DISPATCH_DEPTH_VAR.set(_DISPATCH_DEPTH_VAR.get() + 1)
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
                    _DISPATCH_DEPTH_VAR.reset(d_tok)
        self.reply_log.append(rec)
        return None

    def _dispatch_service_outbox(self, ob_rec: Mapping[str, Any], *, run_id: str | None = None) -> dict[str, Any]:
        """Post-Commit dispatcher for symbolic ``ServiceOutbox`` records (OpenAPI 3.1 outbound writes)."""
        from .outbox_dispatch import dispatch_service_outbox

        return dispatch_service_outbox(self, ob_rec, run_id=run_id)

    def outbox_records(
        self,
        *,
        status: str | None = None,
        target: str | None = None,
        mode: str | None = "async_outbox",
        limit: int = 100,
        actor: Actor | None = None,
        unmasked: bool = False,
    ) -> list[dict[str, Any]]:
        """Inspect persisted ``ontology_outbox`` records (RLS-filtered & masked-redacted)."""
        from .outbox_dispatch import outbox_records

        return outbox_records(self, status=status, target=target, mode=mode, limit=limit, actor=actor, unmasked=unmasked)

    def requeue_outbox(
        self,
        call_id: str,
        *,
        actor: Actor | None = None,
        reset_attempts: bool = True,
        dispatch: bool = False,
    ) -> dict[str, Any]:
        """Requeue a ``DEAD_LETTER``, ``FAILED``, or stale ``DISPATCHED`` outbox command back to ``PENDING``."""
        from .outbox_dispatch import requeue_outbox

        return requeue_outbox(self, call_id, actor=actor, reset_attempts=reset_attempts, dispatch=dispatch)

    def dispatch_pending_outbox(
        self,
        target: type | str | None = None,
        *,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        """Dispatch eligible ``PENDING``/``FAILED`` (and lease-expired ``DISPATCHED``) outbox records."""
        from .outbox_dispatch import dispatch_pending_outbox

        return dispatch_pending_outbox(self, target, limit=limit)

    @staticmethod
    def _extract_webhook_idempotency_value(field_path: str, params: Mapping[str, Any]) -> Any:
        from .outbox_dispatch import extract_webhook_idempotency_value

        return extract_webhook_idempotency_value(field_path, params)

    def _deliver_webhook(
        self,
        actor: Actor,
        service_name: str,
        webhook_name: str,
        *,
        idempotency_key: str | None = None,
        params: Mapping[str, Any],
    ) -> tuple[Any, str | None, bool]:
        """Atomically execute a public ``Service.@webhook`` and record its receipt inside the same DB transaction."""
        from .outbox_dispatch import deliver_webhook

        return deliver_webhook(self, actor, service_name, webhook_name, idempotency_key=idempotency_key, params=params)

    def _push_work_item(self, item_dict: dict[str, Any], *, run_id: str | None = None) -> Any:
        from .outbox_dispatch import push_work_item

        return push_work_item(self, item_dict, dispatch_depth_var=_DISPATCH_DEPTH_VAR, run_id=run_id)

    def dispatch_pending(self, target: type | str | None = None) -> list[dict[str, Any]]:
        """Replay any unconsumed OPEN WorkItems (useful after restart or when auto_dispatch=False)."""
        from .outbox_dispatch import dispatch_pending

        return dispatch_pending(self, target)

    def retry_failed_dispatches(self, *, include_persisted_in_progress: bool = True) -> list[dict[str, Any]]:
        """Idempotently replay retryable FAILED Post-Commit WorkItem dispatches once downstream recovers."""
        from .outbox_dispatch import retry_failed_dispatches

        return retry_failed_dispatches(self, include_persisted_in_progress=include_persisted_in_progress)

    def dispatch_pending_work_queue(self, target: type | str | None = None) -> list[dict[str, Any]]:
        """Replay durable PENDING / retryable FAILED ``ontology_work_dispatch`` entries after restart or bind."""
        return _dispatch_pending_work_queue(self, dispatch_depth_var=_DISPATCH_DEPTH_VAR, target=target)

    def work_dispatch_records(
        self,
        *,
        status: str | None = None,
        kind: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Inspect persisted ``ontology_work_dispatch`` queue entries."""
        return _work_dispatch_records(self, status=status, kind=kind, limit=limit)

    def sweep_expired_barriers(self) -> list[dict[str, Any]]:
        """Atomically seal OPEN ``WorkItemGroup`` barriers past ``deadline_at`` to ``TIMED_OUT``."""
        return _sweep_expired_barriers(self, dispatch_depth_var=_DISPATCH_DEPTH_VAR)

    def wait_for_dispatches(self, *, timeout: float = 30.0) -> bool:
        """Wait for in-flight concurrent post-commit dispatches to finish (returns True immediately in inline mode)."""
        if self._dispatch_pool is None:
            return True
        return self._dispatch_pool.wait_all(timeout=timeout)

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

    def _collect_stored_masked_values(self) -> set[str]:
        """Harvest non-empty persisted values of ``masked=True`` columns for full-chain redaction."""
        by_ent, _ = collect_masked_fields(self.ontology)
        if not by_ent:
            return set()
        found: set[str] = set()
        try:
            with self._session_factory() as sess:
                for ename, mcols in by_ent.items():
                    ecls = self.ontology.entities.get(ename)
                    if ecls is None or not mcols:
                        continue
                    cols = [getattr(ecls, c, None) for c in sorted(mcols)]
                    cols = [c for c in cols if c is not None]
                    if not cols:
                        continue
                    for row in sess.execute(select(*cols)).all():
                        for val in row:
                            if val is None or isinstance(val, (Mapping, list, tuple, bool)):
                                continue
                            s_raw = str(val).strip()
                            if len(s_raw) >= 4 and s_raw != "***":
                                found.add(s_raw)
                            if isinstance(val, Decimal):
                                s_norm = format(val.normalize(), "f") if val != 0 else "0"
                                if len(s_norm) >= 4:
                                    found.add(s_norm)
        except Exception:
            pass
        return found

    def _redact_external_output(self, actor: Actor | None, raw_out: Any, *, extra_sens: set[str] | None = None) -> Any:
        if actor is None or actor.unmasked:
            return raw_out
        by_ent, all_masked = collect_masked_fields(self.ontology)
        sens_vals = set(extra_sens or ()) | self._collect_stored_masked_values()
        if not all_masked and not sens_vals:
            return raw_out
        if isinstance(raw_out, BaseModel):
            dumped = raw_out.model_dump(mode="python")
            redacted = redact_masked_data(
                dumped,
                masked_keys=all_masked,
                by_entity=by_ent,
                sensitive_values=sens_vals,
                match_sensitive_tokens=True,
            )
            if redacted == dumped:
                return raw_out
            if isinstance(redacted, dict):
                try:
                    return type(raw_out).model_validate(redacted)
                except Exception:
                    try:
                        return type(raw_out).model_construct(**redacted)
                    except Exception:
                        return redacted
            return redacted
        if isinstance(raw_out, list) and raw_out and all(isinstance(x, BaseModel) for x in raw_out):
            return [self._redact_external_output(actor, item, extra_sens=extra_sens) for item in raw_out]
        return redact_masked_data(
            raw_out,
            masked_keys=all_masked,
            by_entity=by_ent,
            sensitive_values=sens_vals,
            match_sensitive_tokens=True,
        )

    def _call_readonly(
        self,
        target_ref: type[ServiceInterface] | type[AgentInterface] | str,
        operation: str,
        /,
        *,
        _actor: Actor | None = None,
        **kwargs: Any,
    ) -> Any:
        name, kind, contract = self._resolve_external_contract(target_ref)
        clean_kwargs = dict(kwargs)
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
            try:
                validated_ext = op_spec.input_model.model_validate(kwargs)
                clean_kwargs = {k: getattr(validated_ext, k) for k in op_spec.input_model.model_fields}
            except ValidationError as exc:
                raise InvariantError(
                    f"Invalid parameters for {name}.{operation}: {sanitize_error_message(str(exc))}",
                    code="INVALID_PARAMS",
                ) from exc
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
        try:
            raw_out = adapter.invoke_readonly(operation, **clean_kwargs)
        except Exception as exc:
            if _actor is not None and _actor.unmasked:
                raise
            _, all_m = collect_masked_fields(self.ontology)
            sens = collect_sensitive_values(kwargs, all_m) | self._collect_stored_masked_values()
            safe_msg = sanitize_error_message(str(exc), sensitive_values=sens)
            if safe_msg != str(exc):
                if isinstance(exc, OpenOntologyError):
                    raise type(exc)(safe_msg, code=exc.code) from None
                try:
                    raise type(exc)(safe_msg) from None
                except Exception:
                    raise RuntimeError(safe_msg) from None
            raise
        return self._redact_external_output(_actor, raw_out)

    def _call_readonly_service(
        self,
        service: type[ServiceInterface] | str,
        operation: str,
        /,
        *,
        _actor: Actor | None = None,
        **kwargs: Any,
    ) -> Any:
        return self._call_readonly(service, operation, _actor=_actor, **kwargs)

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
        if _IN_TX_DEPTH_VAR.get() > 0:
            raise GovernanceViolationError(
                "Managed external sync calls are forbidden inside an @action DB transaction (Gate 3)",
                code="EXTERNAL_IO_FORBIDDEN_IN_TX",
            )
        self._enforce_registered_actor(actor)

        name, kind, contract = self._resolve_external_contract(target_ref)
        role_spec = self.ontology.roles.get(actor.role)
        if actor.role != "admin" and role_spec is not None and role_spec.can_delegate_to:
            if name not in role_spec.can_delegate_to:
                raise PermissionDeniedError(
                    f"Role {actor.role!r} is not allowed to delegate to external target {name!r}"
                )

        call_id = idempotency_key or f"ext:{name}:{operation}:{uuid.uuid4().hex[:12]}"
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
            if "idempotency_key" in op_spec.input_model.model_fields and "idempotency_key" not in clean_payload:
                clean_payload["idempotency_key"] = call_id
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
                    safe_res = self._redact_external_output(actor, raw_res)
                    return ExternalCallResult(
                        call_id=call_id,
                        target=name,
                        operation=operation,
                        status="COMPLETED",
                        result=safe_res,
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
                    rls_tags_json=json.dumps(dict(actor.rls_tags), ensure_ascii=False, sort_keys=True),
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

        _, all_masked_ext = collect_masked_fields(self.ontology)
        ext_sens_vals = collect_sensitive_values(clean_payload, all_masked_ext) | self._collect_stored_masked_values()

        # Phase 2: Outside DB transaction — synchronous external call with idempotency_key
        try:
            from .adapters import SandboxAdapterGuard

            if isinstance(adapter, SandboxAdapterGuard):
                raw_out = adapter.invoke_sync(
                    operation,
                    clean_payload,
                    idempotency_key=call_id,
                    dispatch_mode="sync_external",
                    rls_tags=actor.rls_tags,
                )
            else:
                raw_out = adapter.invoke_sync(operation, clean_payload, idempotency_key=call_id)
            serialized = _json_safe(raw_out)
            res_payload = serialized if isinstance(serialized, dict) else {"value": serialized}
        except TimeoutError as exc:
            safe_err = sanitize_error_message(str(exc), sensitive_values=ext_sens_vals)
            with self.engine.begin() as conn:
                conn.execute(
                    self._outbox_tbl.update()
                    .where(self._outbox_tbl.c.call_id == call_id)
                    .values(
                        status="IN_PROGRESS",
                        error_code="AMBIGUOUS_TIMEOUT",
                        error_message=safe_err,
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
                    error_message=safe_err,
                    conn=conn,
                )
            return ExternalCallResult(
                call_id=call_id,
                target=name,
                operation=operation,
                status="AMBIGUOUS",
                error_code="AMBIGUOUS_TIMEOUT",
                error_message=safe_err,
            )
        except Exception as exc:
            err_code = getattr(exc, "code", type(exc).__name__)
            safe_err = sanitize_error_message(str(exc), sensitive_values=ext_sens_vals)
            with self.engine.begin() as conn:
                conn.execute(
                    self._outbox_tbl.update()
                    .where(self._outbox_tbl.c.call_id == call_id)
                    .values(
                        status="REJECTED",
                        error_code=err_code,
                        error_message=safe_err,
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
                    error_message=safe_err,
                    conn=conn,
                )
            return ExternalCallResult(
                call_id=call_id,
                target=name,
                operation=operation,
                status="REJECTED",
                error_code=err_code,
                error_message=safe_err,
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

        safe_out = self._redact_external_output(actor, raw_out, extra_sens=ext_sens_vals)
        return ExternalCallResult(
            call_id=call_id,
            target=name,
            operation=operation,
            status="COMPLETED",
            result=safe_out,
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
        queued_in_ids: list[str] = []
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
                    created_at=self.clock.now,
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
                queued_in_ids = _enqueue_open_work_items_in_tx(
                    self,
                    session.connection(),
                    [snap],
                    dispatch_depth=_DISPATCH_DEPTH_VAR.get(),
                )
        if auto_push and self.auto_dispatch and queued_in_ids:
            _dispatch_post_commit_work_queue(self, queued_in_ids, dispatch_depth_var=_DISPATCH_DEPTH_VAR)
        return snap

    # -- Internal governed read primitives (backing OSDK) ------------------
    def _get_dict(self, actor: Actor, entity_cls: type[Entity], pk: Any) -> dict[str, Any] | None:
        with self._session_factory() as session:
            obj = session.get(entity_cls, pk)
            if obj is None or not self._rls_allows(actor, obj):
                return None
            return obj.to_dict(mask=not actor.unmasked)

    def read_sql(self, actor: Actor, sql: str) -> list[dict[str, Any]]:
        exec_sql, bind_params, all_masked, force_empty = validate_and_rewrite_read_sql(
            sql, actor=actor, ontology=self.ontology
        )
        if force_empty:
            return []

        with self.engine.connect() as conn:
            result = conn.execute(text(exec_sql), bind_params)
            cols = list(result.keys())
            lower_masked = {m.lower() for m in all_masked}
            out: list[dict[str, Any]] = []
            for row in result.fetchall():
                item = dict(zip(cols, row))
                if not actor.unmasked and lower_masked:
                    for c in list(item.keys()):
                        if c.lower() in lower_masked:
                            item[c] = "***"
                out.append(item)
            return out

    def ledger(
        self,
        *,
        limit: int = 100,
        unmasked: bool = False,
        actor: Actor | None = None,
    ) -> list[dict[str, Any]]:
        eff_unmasked = bool(unmasked or (actor is not None and actor.unmasked))
        by_ent, all_masked = collect_masked_fields(self.ontology)
        stmt = select(self._ledger_tbl).order_by(self._ledger_tbl.c.created_at.desc())
        if actor is None or self._is_rls_unscoped(actor):
            stmt = stmt.limit(limit)
        ontology_has_rls = any(bool(e.__oo_rls__) for e in self.ontology.entities.values())
        with self.engine.connect() as conn:
            rows = conn.execute(stmt).mappings().all()
            out: list[dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                rls_t = json.loads(d.pop("actor_rls_tags_json", "{}") or "{}")
                if actor is not None and not self._is_rls_unscoped(actor):
                    if rls_t:
                        if not rls_scope_matches(actor, rls_t):
                            continue
                    elif ontology_has_rls or actor.rls_tags:
                        if d.get("actor_id") != actor.actor_id:
                            continue
                    elif d.get("actor_id") != actor.actor_id and d.get("actor_role") != actor.role:
                        continue
                d["actor_rls_tags"] = rls_t
                params_val = json.loads(d.pop("params_json"))
                diff_val = json.loads(d.pop("diff_json"))
                if not eff_unmasked and all_masked:
                    sens_vals = collect_sensitive_values(params_val, all_masked) | collect_sensitive_values(diff_val, all_masked)
                    params_val = redact_masked_data(params_val, masked_keys=all_masked, by_entity=by_ent, sensitive_values=sens_vals)
                    diff_val = redact_masked_data(diff_val, masked_keys=all_masked, by_entity=by_ent, sensitive_values=sens_vals)
                    if d.get("error_message"):
                        d["error_message"] = sanitize_error_message(str(d["error_message"]), sensitive_values=sens_vals)
                d["params"] = params_val
                d["diff"] = diff_val
                ca = d.get("created_at")
                if isinstance(ca, datetime):
                    if ca.tzinfo is None:
                        ca = ca.replace(tzinfo=timezone.utc)
                    d["created_at"] = ca.isoformat()
                out.append(d)
                if len(out) >= limit:
                    break
            return out
