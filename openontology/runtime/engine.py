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
from sqlalchemy.exc import IntegrityError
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
    OpenOntologyError,
    PermissionDeniedError,
    SideChannelViolationError,
)
from .clock import Clock
from ..world import WorldRef, make_world_uri
from .bindings import SQLBindingRegistry, build_bindings_table, enforce_runtime_caller_access
from .directory import ActorDirectory, ActorRecord, SQLActorDirectory, build_actors_table, resolve_session_actor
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
        sync_agent_timeout_seconds: float | None = 30.0,
        world_uri: str | None = None,
    ) -> None:
        self.ontology = ontology
        self.world_uri: str = str(world_uri or make_world_uri(ontology.name, "default"))
        self.db_url = db_url
        self.auto_dispatch = auto_dispatch
        self._max_dispatch_depth = max_dispatch_depth
        self._write_lock = threading.RLock()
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
        if url_obj.drivername.startswith("sqlite"):
            is_file_sq = self._is_file_sqlite

            @sa_event.listens_for(self.engine, "connect")
            def _configure_sqlite_conn(dbapi_conn: Any, _conn_record: Any) -> None:
                dbapi_conn.create_function("oo_dec_key", 1, decimal_sort_key)
                if is_file_sq:
                    dbapi_conn.isolation_level = None
                    cur = dbapi_conn.cursor()
                    try:
                        cur.execute("PRAGMA journal_mode=WAL")
                        cur.execute("PRAGMA busy_timeout=5000")
                        cur.execute("PRAGMA foreign_keys=ON")
                    finally:
                        cur.close()

            if is_file_sq:
                @sa_event.listens_for(self.engine, "begin")
                def _sqlite_begin(conn: Any) -> None:
                    if _BEGIN_IMMEDIATE_VAR.get():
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
        self._world_bindings: SQLBindingRegistry = SQLBindingRegistry(self, self._bindings_tbl)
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

    @property
    def world_bindings(self) -> SQLBindingRegistry:
        """Fractal ``WorldBinding`` slot registry (RFC-0010, synced with ``actors``)."""
        return self._world_bindings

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
                ("origin", "VARCHAR NOT NULL DEFAULT 'domain_commitment'"),
                ("source_entity_type", "VARCHAR"),
                ("source_entity_id", "VARCHAR"),
                ("sync_rule_id", "VARCHAR"),
                ("attempts", "INTEGER NOT NULL DEFAULT 0"),
                ("max_retries", "INTEGER NOT NULL DEFAULT 3"),
                ("dead_letter_role", "VARCHAR NOT NULL DEFAULT ''"),
                ("rls_tags_json", "TEXT NOT NULL DEFAULT '{}'"),
                ("lease_until", "DATETIME"),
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

    def _is_rls_unscoped(self, actor: Actor) -> bool:
        if actor.role == "admin":
            return True
        if actor.rls_tags:
            return False
        if actor.role == "ClockDaemon":
            return True
        rspec = self.ontology.roles.get(actor.role)
        return bool(rspec and getattr(rspec, "rls_unscoped", False))

    def _rls_allows(self, actor: Actor, entity: Entity) -> bool:
        if self._is_rls_unscoped(actor):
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
        sens_vals = collect_sensitive_values(params, all_masked)
        safe_err = sanitize_error_message(error_message, sensitive_values=sens_vals) if error_message else error_message
        row = {
            "run_id": run_id,
            "actor_id": actor.actor_id,
            "actor_role": actor.role,
            "actor_rls_tags_json": json.dumps(dict(actor.rls_tags), sort_keys=True, ensure_ascii=False),
            "action_name": action_name,
            "params_json": json.dumps(_json_safe(params), ensure_ascii=False),
            "diff_json": json.dumps([_json_safe(d.model_dump(mode="python")) for d in diffs], ensure_ascii=False),
            "status": status,
            "error_code": error_code,
            "error_message": safe_err,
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

    # -- Pure local governed execution engine (ZERO external IO in TX!) ----
    def execute(
        self,
        actor: Actor,
        action_ref: str | Callable[..., Any],
        *,
        dry_run: bool = False,
        expected_diff_hash: str | None = None,
        _webhook_receipt: tuple[str, str, str] | None = None,
        _via_webhook_gateway: bool = False,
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

        try:
            validated = spec.params_model.model_validate(kwargs)
            clean_params = {k: getattr(validated, k) for k in spec.params_model.model_fields}
        except ValidationError as exc:
            safe_val_msg = sanitize_error_message(f"Invalid parameters for {action_name}: {exc}", sensitive_values=param_sens_vals)
            err = InvariantError(safe_val_msg, code="INVALID_PARAMS")
            if not dry_run:
                self._append_ledger(
                    run_id=run_id,
                    actor=actor,
                    action_name=action_name,
                    params=kwargs,
                    diffs=(),
                    status="REJECTED",
                    error_code=err.code,
                    error_message=safe_val_msg,
                )
            setattr(err, "run_id", run_id)
            raise err from exc

        created_open_items: list[dict[str, Any]] = []
        replied_work_items: list[dict[str, Any]] = []
        staged_outbox: list[dict[str, Any]] = []
        result: ActionResult

        # Pure local DB transaction — NEVER holds a DB lock across external network calls!
        depth_token = _IN_TX_DEPTH_VAR.set(_IN_TX_DEPTH_VAR.get() + 1)
        imm_token = _BEGIN_IMMEDIATE_VAR.set(self._is_file_sqlite and not dry_run)
        try:
            lock_ctx = self._write_lock if not dry_run else threading.RLock()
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
                            except Exception as inner_exc:
                                orig_exc = inner_exc
                                raise
                            finally:
                                sa_event.remove(session, "before_flush", tracker.capture)
                                if orig_exc is not None:
                                    try:
                                        if savepoint.is_active:
                                            savepoint.rollback()
                                    except Exception:
                                        pass
                            staged_outbox = list(tx._staged_outbox)

                            try:
                                # Re-verify RLS ownership on ALL mutated/created entities before commit (prevents rls_tag tampering)
                                if tx_actor.role != "admin":
                                    scope_desc = (
                                        "，".join(f"{k}={v}" for k, v in tx_actor.rls_tags.items())
                                        if tx_actor.rls_tags
                                        else "未分配"
                                    )
                                    for (_et, _eid), (upd_obj, _bmap) in tracker._updated.items():
                                        if not self._rls_allows(tx_actor, upd_obj):
                                            raise PermissionDeniedError(
                                                f"当前岗位无权将记录修改到数据范围之外（当前数据范围：{scope_desc}）",
                                                code="RLS_WRITE_FORBIDDEN",
                                            )
                                    for (_et, _eid), new_obj in tracker._created.items():
                                        if not self._rls_allows(tx_actor, new_obj):
                                            raise PermissionDeniedError(
                                                f"当前岗位无权写入数据范围之外的新记录（当前数据范围：{scope_desc}）",
                                                code="RLS_WRITE_FORBIDDEN",
                                            )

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
                                )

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
                                    # Reject unless matches true raw_diff_hash (or legacy hash ONLY when no masked field/outbox changed)
                                    raw_matches = exp_s == raw_diff_hash
                                    legacy_safe = (
                                        not staged_outbox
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
                            if isinstance(exc, OpenOntologyError):
                                redacted_exc = type(exc)(safe_err_msg, code=str(err_code))
                            else:
                                redacted_exc = GovernanceViolationError(safe_err_msg, code=str(err_code))
                            setattr(redacted_exc, "run_id", run_id)
                            raise redacted_exc from None
                        raise
        finally:
            _IN_TX_DEPTH_VAR.reset(depth_token)
            _BEGIN_IMMEDIATE_VAR.reset(imm_token)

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
        call_id = str(ob_rec["call_id"])
        target = str(ob_rec["target"])
        operation = str(ob_rec["operation"])
        params = dict(ob_rec.get("params") or {})
        dead_letter_role = str(ob_rec.get("dead_letter_role") or "")
        max_retries = max(1, int(ob_rec.get("max_retries", 3)))
        rls_tags = dict(ob_rec.get("rls_tags") or {})
        adapter = self._sync_channels.get(target) or self._bindings.get(target)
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
            lease_expired = bool(
                row is not None
                and row["status"] == "DISPATCHED"
                and row.get("lease_until") is not None
                and (
                    row["lease_until"].replace(tzinfo=timezone.utc)
                    if isinstance(row["lease_until"], datetime) and row["lease_until"].tzinfo is None
                    else row["lease_until"]
                )
                <= ts
            )
            if row is None or (row["status"] in ("ACKNOWLEDGED", "COMPLETED", "DEAD_LETTER")) or (
                row["status"] == "DISPATCHED" and not lease_expired
            ):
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
            lease_until = ts + timedelta(seconds=300)
            allowed_from = ("PENDING", "FAILED", "DISPATCHED") if lease_expired else ("PENDING", "FAILED")
            upd_res = conn.execute(
                self._outbox_tbl.update()
                .where(
                    self._outbox_tbl.c.call_id == call_id,
                    self._outbox_tbl.c.status.in_(allowed_from),
                )
                .values(status="DISPATCHED", attempts=attempts, lease_until=lease_until, updated_at=ts)
            )
            if (upd_res.rowcount or 0) != 1:
                return {
                    "call_id": call_id,
                    "target": target,
                    "operation": operation,
                    "status": "ALREADY_CLAIMED",
                }

        by_ent, all_masked = collect_masked_fields(self.ontology)
        sens_vals = collect_sensitive_values(params, all_masked) | self._collect_stored_masked_values()
        try:
            from .adapters import SandboxAdapterGuard

            if isinstance(adapter, SandboxAdapterGuard):
                raw_out = adapter.invoke_sync(
                    operation,
                    params,
                    idempotency_key=call_id,
                    dispatch_mode="service_outbox",
                    rls_tags=rls_tags,
                    origin=str(ob_rec.get("origin") or "domain_commitment"),
                    masked_keys=all_masked,
                    sensitive_values=sens_vals,
                )
            else:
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
                        lease_until=None,
                        updated_at=self.clock.now,
                    )
                )
            on_sync_outbox_acknowledged(
                self,
                ob_rec,
                raw_out,
                is_sandbox_intercepted=isinstance(adapter, SandboxAdapterGuard),
            )
            entry = {
                "call_id": call_id,
                "run_id": run_id,
                "target": target,
                "operation": operation,
                "status": "ACKNOWLEDGED",
                "attempts": attempts,
                "result": redact_masked_data(
                    serialized,
                    masked_keys=all_masked,
                    by_entity=by_ent,
                    sensitive_values=sens_vals,
                    match_sensitive_tokens=True,
                ),
                "timestamp": self.clock.now.isoformat(),
            }
            self.outbox_log.append(entry)
            return entry
        except Exception as exc:
            err_code = str(getattr(exc, "code", type(exc).__name__))
            safe_err = sanitize_error_message(str(exc), sensitive_values=sens_vals)
            is_dead = attempts >= max_retries
            new_status = "DEAD_LETTER" if is_dead else "FAILED"
            with self.engine.begin() as conn:
                conn.execute(
                    self._outbox_tbl.update()
                    .where(self._outbox_tbl.c.call_id == call_id)
                    .values(
                        status=new_status,
                        error_code=err_code,
                        error_message=safe_err,
                        lease_until=None,
                        updated_at=self.clock.now,
                    )
                )
            on_sync_outbox_failed(self, ob_rec, new_status=new_status, safe_error=safe_err)
            entry = {
                "call_id": call_id,
                "run_id": run_id,
                "target": target,
                "operation": operation,
                "status": new_status,
                "attempts": attempts,
                "max_retries": max_retries,
                "error_code": err_code,
                "error_message": safe_err,
                "timestamp": self.clock.now.isoformat(),
            }
            self.outbox_log.append(entry)
            # Symbolic -> Connectionist escalation: dead-lettered machine calls spawn a REDACTED A2A WorkItem alert
            if is_dead and dead_letter_role and dead_letter_role in self.ontology.roles:
                safe_params = redact_masked_data(
                    params,
                    masked_keys=all_masked,
                    by_entity=by_ent,
                    sensitive_values=sens_vals,
                    match_sensitive_tokens=True,
                )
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
                        "params": safe_params,
                        "attempts": attempts,
                        "error_code": err_code,
                        "error_message": safe_err,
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
        actor: Actor | None = None,
        unmasked: bool = False,
    ) -> list[dict[str, Any]]:
        """Inspect persisted ``ontology_outbox`` records (RLS-filtered & masked-redacted)."""
        stmt = select(self._outbox_tbl).order_by(self._outbox_tbl.c.created_at.desc())
        if mode is not None:
            stmt = stmt.where(self._outbox_tbl.c.mode == mode)
        if status is not None:
            stmt = stmt.where(self._outbox_tbl.c.status == status)
        if target is not None:
            stmt = stmt.where(self._outbox_tbl.c.target == target)
        if actor is None or actor.role == "admin":
            stmt = stmt.limit(limit)
        with self.engine.connect() as conn:
            rows = conn.execute(stmt).mappings().all()

        eff_unmasked = bool(unmasked or (actor is not None and actor.unmasked))
        by_ent, all_masked = collect_masked_fields(self.ontology)
        stored_sens = self._collect_stored_masked_values() if (not eff_unmasked and rows and all_masked) else set()
        out: list[dict[str, Any]] = []
        for r in rows:
            origin_val = str(r.get("origin") or "domain_commitment")
            if actor is not None and actor.role != "admin" and origin_val == "psm_sync":
                continue
            rls_t = json.loads(r["rls_tags_json"]) if r.get("rls_tags_json") else {}
            if actor is not None and actor.role != "admin" and not rls_scope_matches(actor, rls_t):
                continue
            p_val = json.loads(r["params_json"]) if r["params_json"] else {}
            res_val = json.loads(r["result_json"]) if r["result_json"] else {}
            err_msg = r["error_message"]
            if not eff_unmasked:
                sens = collect_sensitive_values(p_val, all_masked) | stored_sens
                p_val = redact_masked_data(p_val, masked_keys=all_masked, by_entity=by_ent, sensitive_values=sens, match_sensitive_tokens=True)
                res_val = redact_masked_data(res_val, masked_keys=all_masked, by_entity=by_ent, sensitive_values=sens, match_sensitive_tokens=True)
                if err_msg:
                    err_msg = sanitize_error_message(str(err_msg), sensitive_values=sens)
            out.append(
                {
                    "call_id": r["call_id"],
                    "actor_id": r["actor_id"],
                    "actor_role": r["actor_role"],
                    "target": r["target"],
                    "operation": r["operation"],
                    "params": p_val,
                    "status": r["status"],
                    "result": res_val,
                    "error_code": r["error_code"],
                    "error_message": err_msg,
                    "mode": r.get("mode", "sync"),
                    "origin": origin_val,
                    "attempts": int(r.get("attempts") or 0),
                    "max_retries": int(r.get("max_retries") or 3),
                    "dead_letter_role": r.get("dead_letter_role") or "",
                    "rls_tags": rls_t,
                    "created_at": r["created_at"].isoformat() if hasattr(r["created_at"], "isoformat") else str(r["created_at"]),
                    "updated_at": r["updated_at"].isoformat() if hasattr(r["updated_at"], "isoformat") else str(r["updated_at"]),
                }
            )
            if len(out) >= limit:
                break
        return out

    def requeue_outbox(
        self,
        call_id: str,
        *,
        actor: Actor | None = None,
        reset_attempts: bool = True,
        dispatch: bool = False,
    ) -> dict[str, Any]:
        """Requeue a ``DEAD_LETTER``, ``FAILED``, or stale ``DISPATCHED`` outbox command back to ``PENDING``."""
        if actor is not None:
            self._enforce_registered_actor(actor)
        with self.engine.begin() as conn:
            row = conn.execute(
                select(self._outbox_tbl).where(self._outbox_tbl.c.call_id == str(call_id))
            ).mappings().first()
            if row is None:
                raise NotFoundError(f"Outbox record {call_id!r} not found", code="OUTBOX_NOT_FOUND")
            rls_t = json.loads(row["rls_tags_json"]) if row.get("rls_tags_json") else {}
            if actor is not None and actor.role != "admin" and not rls_scope_matches(actor, rls_t):
                raise PermissionDeniedError(
                    f"Actor {actor.actor_id!r} cannot requeue outbox {call_id!r} outside RLS scope",
                    code="RLS_WRITE_FORBIDDEN",
                )
            if row["status"] in ("ACKNOWLEDGED", "COMPLETED"):
                raise InvariantError(
                    f"Outbox record {call_id!r} is already {row['status']!r}",
                    code="OUTBOX_ALREADY_ACKNOWLEDGED",
                )
            updates: dict[str, Any] = {
                "status": "PENDING",
                "error_code": None,
                "error_message": None,
                "lease_until": None,
                "updated_at": self.clock.now,
            }
            if reset_attempts:
                updates["attempts"] = 0
            conn.execute(
                self._outbox_tbl.update().where(self._outbox_tbl.c.call_id == str(call_id)).values(**updates)
            )
            rec = {
                "call_id": row["call_id"],
                "target": row["target"],
                "operation": row["operation"],
                "params": json.loads(row["params_json"]) if row["params_json"] else {},
                "dead_letter_role": row.get("dead_letter_role") or "",
                "max_retries": int(row.get("max_retries") or 3),
                "rls_tags": rls_t,
                "origin": row.get("origin") or "domain_commitment",
                "source_entity_type": row.get("source_entity_type"),
                "source_entity_id": row.get("source_entity_id"),
                "sync_rule_id": row.get("sync_rule_id"),
            }
            on_sync_outbox_requeued(self, conn, rec)
        if dispatch:
            return self._dispatch_service_outbox(rec)
        return {"call_id": str(call_id), "status": "PENDING", "attempts": 0 if reset_attempts else int(row.get("attempts") or 0)}

    def dispatch_pending_outbox(
        self,
        target: type | str | None = None,
        *,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        """Dispatch eligible ``PENDING``/``FAILED`` (and lease-expired ``DISPATCHED``) outbox records without head-of-line starvation."""
        tname = target.__name__ if isinstance(target, type) else target
        now = self.clock.now
        stmt = (
            select(self._outbox_tbl)
            .where(
                self._outbox_tbl.c.mode == "async_outbox",
                or_(
                    self._outbox_tbl.c.status.in_(("PENDING", "FAILED")),
                    and_(
                        self._outbox_tbl.c.status == "DISPATCHED",
                        self._outbox_tbl.c.lease_until.is_not(None),
                        self._outbox_tbl.c.lease_until <= now,
                    ),
                ),
            )
            .order_by(self._outbox_tbl.c.attempts.asc(), self._outbox_tbl.c.created_at.asc())
        )
        if tname is not None:
            stmt = stmt.where(self._outbox_tbl.c.target == tname)
        if limit > 0:
            stmt = stmt.limit(limit)
        with self.engine.connect() as conn:
            rows = conn.execute(stmt).mappings().all()
        results: list[dict[str, Any]] = []
        for r in rows:
            rec = {
                "call_id": r["call_id"],
                "target": r["target"],
                "operation": r["operation"],
                "params": json.loads(r["params_json"]) if r["params_json"] else {},
                "dead_letter_role": r.get("dead_letter_role") or "",
                "max_retries": int(r.get("max_retries") or 3),
                "rls_tags": json.loads(r["rls_tags_json"]) if r.get("rls_tags_json") else {},
                "origin": r.get("origin") or "domain_commitment",
                "source_entity_type": r.get("source_entity_type"),
                "source_entity_id": r.get("source_entity_id"),
                "sync_rule_id": r.get("sync_rule_id"),
            }
            results.append(self._dispatch_service_outbox(rec))
        return results

    @staticmethod
    def _extract_webhook_idempotency_value(field_path: str, params: Mapping[str, Any]) -> Any:
        if field_path in params:
            return params[field_path]
        if "." in field_path:
            cur: Any = params
            for part in field_path.split("."):
                if isinstance(cur, Mapping) and part in cur:
                    cur = cur[part]
                elif hasattr(cur, part):
                    cur = getattr(cur, part)
                else:
                    return None
            return cur
        if len(params) == 1:
            only_val = next(iter(params.values()))
            if isinstance(only_val, Mapping) and field_path in only_val:
                return only_val[field_path]
            if hasattr(only_val, field_path):
                return getattr(only_val, field_path)
        return None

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
        svc_spec = self.ontology.services.get(service_name)
        if svc_spec is None:
            raise NotFoundError(f"Unknown Service {service_name!r}", code="UNKNOWN_SERVICE")
        op_spec = svc_spec.operations.get(webhook_name)
        if op_spec is None or not op_spec.is_webhook:
            raise NotFoundError(f"Unknown webhook {service_name}.{webhook_name}", code="UNKNOWN_WEBHOOK")

        ns_prefix = f"{service_name}.{webhook_name}:"
        eff_key: str | None = None
        if idempotency_key and str(idempotency_key).strip():
            raw_ik = str(idempotency_key).strip()
            eff_key = raw_ik if raw_ik.startswith(ns_prefix) else f"{ns_prefix}{raw_ik}"
        elif op_spec.idempotency_field:
            raw_k = self._extract_webhook_idempotency_value(op_spec.idempotency_field, params)
            if raw_k is not None and str(raw_k).strip():
                eff_key = f"{ns_prefix}{raw_k}"

        if eff_key:
            with self.engine.connect() as conn:
                existing = conn.execute(
                    select(self._webhook_tbl).where(self._webhook_tbl.c.webhook_key == eff_key)
                ).mappings().first()
            if existing is not None:
                stored = json.loads(existing["result_json"]) if existing["result_json"] else {}
                val = stored.get("value", stored) if isinstance(stored, dict) and list(stored.keys()) == ["value"] else stored
                return val, str(existing["run_id"]), True

        wh_tuple = (eff_key, service_name, webhook_name) if eff_key else None
        try:
            act_res = self.execute(
                actor,
                op_spec.full_name,
                _webhook_receipt=wh_tuple,
                _via_webhook_gateway=True,
                **dict(params),
            )
            return act_res.return_value, act_res.run_id, False
        except IntegrityError:
            if eff_key:
                with self.engine.connect() as conn:
                    existing = conn.execute(
                        select(self._webhook_tbl).where(self._webhook_tbl.c.webhook_key == eff_key)
                    ).mappings().first()
                if existing is not None:
                    stored = json.loads(existing["result_json"]) if existing["result_json"] else {}
                    val = stored.get("value", stored) if isinstance(stored, dict) and list(stored.keys()) == ["value"] else stored
                    return val, str(existing["run_id"]), True
            raise

    def _push_work_item(self, item_dict: dict[str, Any], *, run_id: str | None = None) -> Any:
        target = str(item_dict.get("to_target") or "")
        handler = self._bindings.get(target)
        if handler is None:
            return None
        if _DISPATCH_DEPTH_VAR.get() >= self._max_dispatch_depth:
            raise GovernanceViolationError(
                f"WorkItem dispatch recursion limit ({self._max_dispatch_depth}) exceeded for {target!r}",
                code="DISPATCH_DEPTH_EXCEEDED",
            )
        d_tok = _DISPATCH_DEPTH_VAR.set(_DISPATCH_DEPTH_VAR.get() + 1)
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
                "error_message": sanitize_error_message(str(gexc)),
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
                "error_message": sanitize_error_message(str(exc)),
                "retryable": True,
                "timestamp": ts,
            }
            self.dispatch_log.append(rec)
            self.failed_dispatches.append(rec)
            return None
        finally:
            _DISPATCH_DEPTH_VAR.reset(d_tok)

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
        *,
        _actor: Actor | None = None,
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
        try:
            raw_out = adapter.invoke_readonly(operation, **kwargs)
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
