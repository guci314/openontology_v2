"""OSDK — Actor-Scoped Object-Oriented SDK (Sole Governed Read/Write Gateway).

Provides:
* LINQ-style ``ObjectSet`` queries (``where``, ``traverse``, ``order_by``, ``limit``,
  ``offset``, ``count``, ``exists``, ``aggregate``) with per-hop RLS & anti-side-channel protection.
* Immutable ``ObjectProxy`` instances whose attribute mutation physically raises
  ``GovernanceViolationError`` and whose domain methods execute governed ``@action``s.
* ``sdk.actions`` (write + SAVEPOINT ``dry_run``)
* ``sdk.services`` (internal ``Service.@op`` — readonly ``ReadContext`` or mutating ACID)
* ``sdk.work_items`` (first-class M2 async collaboration client)
* ``sdk.call_readonly`` / ``sdk.call_readonly_service`` (pure read-only external queries)
* ``sdk.invoke_external`` (out-of-tx Runtime-managed short outbox)
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable, Generic, Iterator, TypeVar, get_args, get_origin

from pydantic import BaseModel
from sqlalchemy import func, select

from ..dsl import (
    ActionResult,
    Actor,
    AgentInterface,
    Entity,
    ExternalCallResult,
    Service,
    ServiceInterface,
    WorkItem,
    WorkItemGroup,
)
from ..errors import GovernanceViolationError, NotFoundError, PermissionDeniedError
from ..memory import EpisodeCase, KnowledgeDoc
from .bindings import enforce_runtime_caller_access
from .query import (
    OrderSpec,
    Predicate,
    TraverseHop,
    build_select_stmt,
    execute_aggregate,
    parse_order_specs,
    parse_predicates,
)

if TYPE_CHECKING:
    from .engine import OntologyRuntime

TEntity = TypeVar("TEntity", bound=Entity)


class ObjectProxy(Generic[TEntity]):
    """Read-only proxy over a domain ``Entity``; methods execute governed ``@action``s."""

    def __init__(self, sdk: "OSDK", entity_cls: type[TEntity], data: dict[str, Any]) -> None:
        object.__setattr__(self, "_sdk", sdk)
        object.__setattr__(self, "_entity_cls", entity_cls)
        object.__setattr__(self, "_data", dict(data))

    def __getitem__(self, key: str) -> Any:
        return object.__getattribute__(self, "_data")[key]

    def get(self, key: str, default: Any = None) -> Any:
        return object.__getattribute__(self, "_data").get(key, default)

    def __contains__(self, key: str) -> bool:
        return key in object.__getattribute__(self, "_data")

    def to_dict(self) -> dict[str, Any]:
        return dict(object.__getattribute__(self, "_data"))

    @property
    def entity_type(self) -> str:
        data = object.__getattribute__(self, "_data")
        cls = object.__getattribute__(self, "_entity_cls")
        return str(data.get("_entity_type") or cls.__name__)

    @property
    def primary_key(self) -> Any:
        cls = object.__getattribute__(self, "_entity_cls")
        return object.__getattribute__(self, "_data")[cls.primary_key_name()]

    def __getattr__(self, name: str) -> Any:
        data = object.__getattribute__(self, "_data")
        cls = object.__getattribute__(self, "_entity_cls")
        sdk: OSDK = object.__getattribute__(self, "_sdk")
        actual_name = str(data.get("_entity_type") or cls.__name__)
        actual_cls = sdk._runtime.ontology.entities.get(actual_name, cls)
        if name in data:
            val = data[name]
            fmeta = actual_cls.__oo_fields__.get(name)
            if fmeta is not None and val is not None:
                ann = fmeta.python_type
                origin = get_origin(ann)
                if origin in (list, tuple) and isinstance(val, list):
                    args = get_args(ann)
                    elem_t = args[0] if args else None
                    if isinstance(elem_t, type) and issubclass(elem_t, BaseModel):
                        hydrated = [
                            elem_t.model_validate(it) if isinstance(it, dict) else it
                            for it in val
                        ]
                        return tuple(hydrated) if origin is tuple else hydrated
            return val
        action_name = f"{actual_cls.__name__}.{name}"
        if action_name not in sdk._runtime.ontology.actions:
            action_name = f"{cls.__name__}.{name}"
        if action_name in sdk._runtime.ontology.actions:
            pk_name = cls.primary_key_name()
            pk_val = data[pk_name]

            def _bound_action(*, dry_run: bool = False, **kwargs: Any) -> ActionResult:
                return sdk._runtime.execute(
                    sdk.actor,
                    action_name,
                    dry_run=dry_run,
                    **{pk_name: pk_val, **kwargs},
                )

            _bound_action.__name__ = name
            return _bound_action

        prop = getattr(actual_cls, name, None)
        if isinstance(prop, property) and prop.fget is not None:
            return prop.fget(self)

        raise AttributeError(f"{actual_cls.__name__} proxy has no field or governed @action {name!r}")

    def __setattr__(self, name: str, value: Any) -> None:
        cls = object.__getattribute__(self, "_entity_cls")
        raise GovernanceViolationError(
            f"Direct mutation of {cls.__name__}.{name} is forbidden; invoke a governed @action instead.",
            code="OSDK_DIRECT_MUTATION_FORBIDDEN",
        )

    def __repr__(self) -> str:
        cls = object.__getattribute__(self, "_entity_cls")
        return f"<{cls.__name__}Proxy {self.primary_key!r}>"


class ObjectSet(Generic[TEntity]):
    """Lazy, immutable LINQ-style query builder over a domain ``Entity`` type."""

    def __init__(
        self,
        sdk: "OSDK",
        entity_cls: type[TEntity],
        *,
        hops: tuple[TraverseHop, ...] = (),
        predicates: tuple[Predicate, ...] = (),
        orders: tuple[OrderSpec, ...] = (),
        limit_val: int | None = None,
        offset_val: int | None = None,
    ) -> None:
        self._sdk = sdk
        self._entity_cls = entity_cls
        self._hops = hops
        self._predicates = predicates
        self._orders = orders
        self._limit = limit_val
        self._offset = offset_val

    def _clone(self, **updates: Any) -> "ObjectSet[TEntity]":
        return ObjectSet(
            self._sdk,
            updates.get("entity_cls", self._entity_cls),
            hops=updates.get("hops", self._hops),
            predicates=updates.get("predicates", self._predicates),
            orders=updates.get("orders", self._orders),
            limit_val=updates.get("limit_val", self._limit),
            offset_val=updates.get("offset_val", self._offset),
        )

    def where(self, **filters: Any) -> "ObjectSet[TEntity]":
        parsed = parse_predicates(self._entity_cls, filters)
        return self._clone(predicates=self._predicates + parsed)

    def filter(self, **filters: Any) -> list[ObjectProxy[TEntity]]:
        """Eager shorthand for ``where(**filters).all()``."""
        return self.where(**filters).all()

    def traverse(self, target_cls: type[Entity], *, via: str | None = None) -> "ObjectSet[Any]":
        hop = TraverseHop(
            source_cls=self._entity_cls,
            target_cls=target_cls,
            source_predicates=self._predicates,
            via=via,
        )
        return ObjectSet(
            self._sdk,
            target_cls,
            hops=self._hops + (hop,),
            predicates=(),
            orders=(),
            limit_val=None,
            offset_val=None,
        )

    def order_by(self, *fields: str) -> "ObjectSet[TEntity]":
        parsed = parse_order_specs(self._entity_cls, fields)
        return self._clone(orders=self._orders + parsed)

    def limit(self, n: int) -> "ObjectSet[TEntity]":
        if n < 0:
            raise ValueError("limit must be >= 0")
        return self._clone(limit_val=int(n))

    def offset(self, n: int) -> "ObjectSet[TEntity]":
        if n < 0:
            raise ValueError("offset must be >= 0")
        return self._clone(offset_val=int(n))

    def _build_stmt(self, *, include_paging: bool = True):
        return build_select_stmt(
            target_cls=self._entity_cls,
            hops=self._hops,
            predicates=self._predicates,
            orders=self._orders if include_paging else (),
            limit_val=self._limit if include_paging else None,
            offset_val=self._offset if include_paging else None,
            actor=self._sdk.actor,
            rls_unscoped=self._sdk._runtime._is_rls_unscoped(self._sdk.actor),
            entities=self._sdk._runtime.ontology.entities,
            dialect_name=self._sdk._runtime.engine.dialect.name,
        )

    def _needs_work_item_rls_filter(self) -> bool:
        if issubclass(self._entity_cls, (KnowledgeDoc, EpisodeCase)):
            return self._sdk.actor.role != "admin"
        return issubclass(self._entity_cls, (WorkItem, WorkItemGroup)) and not self._sdk._runtime._is_rls_unscoped(
            self._sdk.actor
        )

    def all(self) -> list[ObjectProxy[TEntity]]:
        enforce_runtime_caller_access(self._sdk._runtime, self._sdk.actor)
        if self._needs_work_item_rls_filter():
            stmt = build_select_stmt(
                target_cls=self._entity_cls,
                hops=self._hops,
                predicates=self._predicates,
                orders=self._orders,
                limit_val=None,
                offset_val=None,
                actor=self._sdk.actor,
                rls_unscoped=self._sdk._runtime._is_rls_unscoped(self._sdk.actor),
                entities=self._sdk._runtime.ontology.entities,
                dialect_name=self._sdk._runtime.engine.dialect.name,
            )
            with self._sdk._runtime._session_factory() as session:
                rows = [
                    r
                    for r in session.scalars(stmt).all()
                    if self._sdk._runtime._rls_allows(self._sdk.actor, r)
                ]
                start = self._offset or 0
                end = (start + self._limit) if self._limit is not None else None
                sliced = rows[start:end]
                mask = not self._sdk.actor.unmasked
                return [ObjectProxy(self._sdk, self._entity_cls, r.to_dict(mask=mask)) for r in sliced]

        stmt = self._build_stmt(include_paging=True)
        with self._sdk._runtime._session_factory() as session:
            rows = list(session.scalars(stmt).all())
            mask = not self._sdk.actor.unmasked
            return [ObjectProxy(self._sdk, self._entity_cls, r.to_dict(mask=mask)) for r in rows]

    def first(self) -> ObjectProxy[TEntity] | None:
        items = self.limit(1).all()
        return items[0] if items else None

    def one(self) -> ObjectProxy[TEntity]:
        items = self.limit(2).all()
        if not items:
            raise NotFoundError(f"No matching {self._entity_cls.__name__} found")
        if len(items) > 1:
            raise ValueError(f"Expected exactly 1 {self._entity_cls.__name__}, found multiple")
        return items[0]

    def count(self) -> int:
        enforce_runtime_caller_access(self._sdk._runtime, self._sdk.actor)
        if self._needs_work_item_rls_filter():
            stmt = self._build_stmt(include_paging=False)
            with self._sdk._runtime._session_factory() as session:
                return sum(
                    1
                    for r in session.scalars(stmt).all()
                    if self._sdk._runtime._rls_allows(self._sdk.actor, r)
                )
        base = self._build_stmt(include_paging=False)
        pk_col = getattr(self._entity_cls, self._entity_cls.primary_key_name())
        subq = base.with_only_columns(pk_col).subquery()
        with self._sdk._runtime._session_factory() as session:
            return int(session.scalar(select(func.count()).select_from(subq)) or 0)

    def exists(self) -> bool:
        return self.first() is not None

    def aggregate(self, **specs: tuple[str, str]) -> dict[str, Any]:
        enforce_runtime_caller_access(self._sdk._runtime, self._sdk.actor)
        with self._sdk._runtime._session_factory() as session:
            allowed_pks: list[Any] | None = None
            if self._needs_work_item_rls_filter():
                stmt = self._build_stmt(include_paging=False)
                allowed_pks = [
                    r.primary_key_value()
                    for r in session.scalars(stmt).all()
                    if self._sdk._runtime._rls_allows(self._sdk.actor, r)
                ]
            return execute_aggregate(
                session,
                target_cls=self._entity_cls,
                hops=self._hops,
                predicates=self._predicates,
                actor=self._sdk.actor,
                specs=specs,
                allowed_pks=allowed_pks,
                rls_unscoped=self._sdk._runtime._is_rls_unscoped(self._sdk.actor),
                entities=self._sdk._runtime.ontology.entities,
            )

    def get(self, pk: Any) -> ObjectProxy[TEntity] | None:
        enforce_runtime_caller_access(self._sdk._runtime, self._sdk.actor)
        row = self._sdk._runtime._get_dict(self._sdk.actor, self._entity_cls, pk)
        if row is None:
            return None
        return ObjectProxy(self._sdk, self._entity_cls, row)

    def call(
        self,
        pk: Any,
        method_name: str,
        *,
        dry_run: bool = False,
        **kwargs: Any,
    ) -> ActionResult:
        pk_name = self._entity_cls.primary_key_name()
        action_name = f"{self._entity_cls.__name__}.{method_name}"
        return self._sdk._runtime.execute(
            self._sdk.actor,
            action_name,
            dry_run=dry_run,
            **{pk_name: pk, **kwargs},
        )

    def __iter__(self) -> Iterator[ObjectProxy[TEntity]]:
        return iter(self.all())


_RESERVED_OSDK_KWARGS: frozenset[str] = frozenset(
    {"_via_webhook_gateway", "_webhook_receipt", "_binding_id", "_lease_id", "_actor", "expected_params_hash"}
)


def _reject_reserved_osdk_kwargs(kwargs: dict[str, Any]) -> None:
    bad = sorted(k for k in kwargs if k in _RESERVED_OSDK_KWARGS)
    if bad:
        raise GovernanceViolationError(
            f"禁止传入系统保留内部参数：{bad}",
            code="RESERVED_PARAM_FORBIDDEN",
        )


class ActionsClient:
    """Governed action invocation & SAVEPOINT dry-run client."""

    def __init__(self, sdk: "OSDK") -> None:
        self._sdk = sdk

    def invoke(
        self,
        action_ref: str | Callable[..., Any],
        /,
        *,
        expected_diff_hash: str | None = None,
        **kwargs: Any,
    ) -> ActionResult:
        _reject_reserved_osdk_kwargs(kwargs)
        return self._sdk._runtime.execute(
            self._sdk.actor,
            action_ref,
            dry_run=False,
            expected_diff_hash=expected_diff_hash,
            **kwargs,
        )

    def dry_run(self, action_ref: str | Callable[..., Any], /, **kwargs: Any) -> ActionResult:
        _reject_reserved_osdk_kwargs(kwargs)
        return self._sdk._runtime.execute(self._sdk.actor, action_ref, dry_run=True, **kwargs)

    def list(self) -> list[dict[str, Any]]:
        return self._sdk.tools()


class ServicesClient:
    """Governed invocation client for internal ``Service`` actors (readonly & mutating ``@op``)."""

    def __init__(self, sdk: "OSDK") -> None:
        self._sdk = sdk

    def invoke(
        self,
        service_ref: type[Service] | str | Callable[..., Any],
        op_name: str | None = None,
        /,
        *,
        dry_run: bool = False,
        **kwargs: Any,
    ) -> Any:
        _reject_reserved_osdk_kwargs(kwargs)
        enforce_runtime_caller_access(self._sdk._runtime, self._sdk.actor)
        return self._sdk._runtime.execute_service(
            self._sdk.actor,
            service_ref,
            op_name,
            dry_run=dry_run,
            **kwargs,
        )

    def dry_run(
        self,
        service_ref: type[Service] | str | Callable[..., Any],
        op_name: str | None = None,
        /,
        **kwargs: Any,
    ) -> ActionResult:
        _reject_reserved_osdk_kwargs(kwargs)
        return self._sdk._runtime.execute_service(
            self._sdk.actor,
            service_ref,
            op_name,
            dry_run=True,
            **kwargs,
        )

    def list_readonly(self) -> list[dict[str, Any]]:
        return self._sdk._runtime.ontology.export_readonly_service_tools(role=self._sdk.actor.role)


class WorkItemsClient:
    """First-class M2 async WorkItem client exposed on OSDK."""

    def __init__(self, sdk: "OSDK") -> None:
        self._sdk = sdk

    def get(self, item_id: str) -> ObjectProxy[WorkItem] | None:
        return self._sdk.objects(WorkItem).get(item_id)

    def _visible_to_actor(self, items: list[ObjectProxy[WorkItem]], *, include_other_assignees: bool) -> list[ObjectProxy[WorkItem]]:
        if include_other_assignees or self._sdk.actor.role == "admin":
            return items
        my_id = self._sdk.actor.actor_id
        out: list[ObjectProxy[WorkItem]] = []
        for wi in items:
            assignee = str(wi.get("assignee_actor_id") or "")
            if assignee and assignee != my_id:
                continue
            out.append(wi)
        return out

    def open(
        self,
        *,
        to_target: str | None = None,
        include_other_assignees: bool = False,
    ) -> list[ObjectProxy[WorkItem]]:
        q = self._sdk.objects(WorkItem).where(status="OPEN")
        if to_target is not None:
            q = q.where(to_target=to_target)
        return self._visible_to_actor(q.all(), include_other_assignees=include_other_assignees)

    def active(
        self,
        *,
        to_target: str | None = None,
        include_other_assignees: bool = False,
    ) -> list[ObjectProxy[WorkItem]]:
        q = self._sdk.objects(WorkItem).where(status__in=("OPEN", "IN_PROGRESS"))
        if to_target is not None:
            q = q.where(to_target=to_target)
        return self._visible_to_actor(q.all(), include_other_assignees=include_other_assignees)

    def completed(
        self,
        *,
        to_target: str | None = None,
        only_mine: bool = True,
    ) -> list[ObjectProxy[WorkItem]]:
        """List terminal (COMPLETED/REJECTED/CANCELLED) WorkItems handled by this Actor/target (for Mailbox history)."""
        q = self._sdk.objects(WorkItem).where(status__in=("COMPLETED", "REJECTED", "CANCELLED"))
        if to_target is not None:
            q = q.where(to_target=to_target)
        rows = self._visible_to_actor(q.all(), include_other_assignees=not only_mine)
        if not only_mine or self._sdk.actor.role == "admin":
            return rows
        my_id = self._sdk.actor.actor_id
        out: list[ObjectProxy[WorkItem]] = []
        for wi in rows:
            claimed = str(wi.get("claimed_by") or "")
            assignee = str(wi.get("assignee_actor_id") or "")
            st = str(wi.get("status") or "")
            if claimed == my_id or assignee == my_id:
                out.append(wi)
            elif st == "CANCELLED" and not claimed and not assignee:
                # Pooled or released-to-pool tasks cancelled before re-claim remain visible in target's history
                out.append(wi)
        return out

    def replies(self, *, role: str | None = None) -> list[ObjectProxy[WorkItem]]:
        """List COMPLETED/REJECTED A2A WorkItem replies routed back to this internal Role."""
        eff_role = role or self._sdk.actor.role
        rows = self._sdk.objects(WorkItem).where(status__in=("COMPLETED", "REJECTED")).all()
        if eff_role == "admin" and role is None:
            return rows
        out: list[ObjectProxy[WorkItem]] = []
        for wi in rows:
            reply_r = str(wi.get("reply_role") or wi.get("from_role") or "")
            if reply_r == eff_role and str(wi.get("to_target") or "") != eff_role:
                out.append(wi)
        return out

    def start(self, item_id: str) -> ActionResult:
        return self._sdk.actions.invoke("WorkItem.start", item_id=item_id)

    def release(self, item_id: str) -> ActionResult:
        return self._sdk.actions.invoke("WorkItem.release", item_id=item_id)

    def complete(
        self,
        item_id: str,
        *,
        resolution: str = "",
        result_payload: dict[str, Any] | None = None,
    ) -> ActionResult:
        return self._sdk.actions.invoke(
            "WorkItem.complete",
            item_id=item_id,
            resolution=resolution,
            result_payload=result_payload,
        )

    def reject(
        self,
        item_id: str,
        *,
        reason: str = "",
        result_payload: dict[str, Any] | None = None,
    ) -> ActionResult:
        return self._sdk.actions.invoke(
            "WorkItem.reject",
            item_id=item_id,
            reason=reason,
            result_payload=result_payload,
        )

    def cancel(self, item_id: str, *, reason: str = "") -> ActionResult:
        return self._sdk.actions.invoke("WorkItem.cancel", item_id=item_id, reason=reason)


class MemoryClient:
    """Actor-scoped client for enterprise unstructured memory (KnowledgeDoc & EpisodeCase, RFC-0014)."""

    def __init__(self, sdk: "OSDK") -> None:
        self._sdk = sdk

    def list_docs(
        self,
        *,
        doc_kind: str = "",
        query: str = "",
        include_drafts: bool = False,
        include_superseded: bool = False,
        limit: int = 20,
    ) -> dict[str, Any]:
        from .memory_store import list_memory_docs

        return list_memory_docs(
            self._sdk._runtime,
            self._sdk.actor,
            doc_kind=doc_kind,
            query=query,
            include_drafts=include_drafts,
            include_superseded=include_superseded,
            limit=limit,
        )

    def read_doc(
        self,
        doc_id_or_slug: str,
        *,
        offset: int = 0,
        limit: int | None = None,
    ) -> dict[str, Any]:
        from .memory_store import read_memory_doc

        return read_memory_doc(
            self._sdk._runtime,
            self._sdk.actor,
            doc_id_or_slug,
            offset=offset,
            limit=limit,
        )

    def search_cases(
        self,
        *,
        query: str = "",
        outcome_kind: str = "",
        anchor_entity: str = "",
        tag: str = "",
        include_drafts: bool = False,
        include_archived: bool = False,
        limit: int = 10,
    ) -> dict[str, Any]:
        from .memory_store import search_episode_cases

        return search_episode_cases(
            self._sdk._runtime,
            self._sdk.actor,
            query=query,
            outcome_kind=outcome_kind,
            anchor_entity=anchor_entity,
            tag=tag,
            include_drafts=include_drafts,
            include_archived=include_archived,
            limit=limit,
        )

    def read_case(self, case_id: str) -> dict[str, Any]:
        from .memory_store import read_episode_case

        return read_episode_case(self._sdk._runtime, self._sdk.actor, case_id)

    def handbook_section(self) -> dict[str, Any]:
        from .memory_store import build_handbook_memory_section

        return build_handbook_memory_section(self._sdk._runtime, self._sdk.actor)


class OSDK:
    """Actor-scoped Ontology SDK — the sole programmatic gateway for Agents & Adapters."""

    def __init__(self, runtime: "OntologyRuntime", actor: Actor) -> None:
        self._runtime = runtime
        self.actor = actor
        self.actions = ActionsClient(self)
        self.services = ServicesClient(self)
        self.work_items = WorkItemsClient(self)
        self.memory = MemoryClient(self)

    def objects(self, entity_cls: type[TEntity]) -> ObjectSet[TEntity]:
        return ObjectSet(self, entity_cls)

    def _check_external_readonly_auth(self, target: type[ServiceInterface] | type[AgentInterface] | str) -> None:
        if self.actor.role == "admin":
            return
        name = target.__name__ if isinstance(target, type) else str(target)
        if self.actor.role == "__public__" or self.actor.role in self._runtime.ontology.agent_interfaces:
            raise PermissionDeniedError(
                f"External actor role {self.actor.role!r} is not allowed to query external target {name!r}",
                code="EXTERNAL_TARGET_FORBIDDEN",
            )
        scoped_targets = {t for r in self._runtime.ontology.roles.values() for t in r.can_delegate_to}
        role_spec = self._runtime.ontology.roles.get(self.actor.role)
        if name in scoped_targets and (role_spec is None or name not in role_spec.can_delegate_to):
            raise PermissionDeniedError(
                f"Role {self.actor.role!r} is not allowed to query external target {name!r}",
                code="EXTERNAL_TARGET_FORBIDDEN",
            )

    def call_readonly(
        self,
        target: type[ServiceInterface] | type[AgentInterface] | str,
        operation: str,
        /,
        **kwargs: Any,
    ) -> Any:
        """Query a pure ``readonly=True`` external ``ServiceInterface`` or ``AgentInterface``."""
        _reject_reserved_osdk_kwargs(kwargs)
        enforce_runtime_caller_access(self._runtime, self.actor)
        self._check_external_readonly_auth(target)
        return self._runtime._call_readonly(target, operation, _actor=self.actor, **kwargs)

    def call_readonly_service(
        self,
        service: type[ServiceInterface] | str,
        operation: str,
        /,
        **kwargs: Any,
    ) -> Any:
        """Backward-compatible alias for querying a pure ``@readonly`` external ServiceInterface."""
        _reject_reserved_osdk_kwargs(kwargs)
        enforce_runtime_caller_access(self._runtime, self.actor)
        self._check_external_readonly_auth(service)
        return self._runtime._call_readonly(service, operation, _actor=self.actor, **kwargs)

    def invoke_external(
        self,
        target: type[ServiceInterface] | type[AgentInterface] | str,
        operation: str,
        *,
        dry_run: bool = False,
        idempotency_key: str | None = None,
        **kwargs: Any,
    ) -> ExternalCallResult:
        """Execute a sync mutating external call outside DB TX under Runtime's internal ``ontology_outbox``."""
        return self._runtime.invoke_external(
            self.actor,
            target,
            operation,
            dry_run=dry_run,
            idempotency_key=idempotency_key,
            **kwargs,
        )

    def sql(self, query: str) -> list[dict[str, Any]]:
        enforce_runtime_caller_access(self._runtime, self.actor)
        return self._runtime.read_sql(self.actor, query)

    def tools(self) -> list[dict[str, Any]]:
        return self._runtime.ontology.export_mcp_tools(role=self.actor.role)

    def openapi(self) -> dict[str, dict[str, Any]]:
        return self._runtime.ontology.export_openapi()

    def public_openapi(self) -> dict[str, dict[str, Any]]:
        return self._runtime.ontology.export_public_openapi()

    def agent_cards(self) -> dict[str, dict[str, Any]]:
        return self._runtime.ontology.export_agent_cards()

    def public_agent_cards(self) -> dict[str, dict[str, Any]]:
        return self._runtime.ontology.export_public_agent_cards()

    def describe(self) -> dict[str, Any]:
        return self._runtime.ontology.describe()

    def ledger(self, *, limit: int = 100) -> list[dict[str, Any]]:
        enforce_runtime_caller_access(self._runtime, self.actor)
        return self._runtime.ledger(limit=limit, actor=self.actor, unmasked=self.actor.unmasked)

    def upload_attachment(
        self,
        *,
        filename: str,
        raw_bytes: bytes,
        declared_content_type: str | None = None,
    ) -> Any:
        """Upload a verified file into the runtime's ``AttachmentStore`` under this Actor's RLS tags."""
        enforce_runtime_caller_access(self._runtime, self.actor)
        store = self._runtime.attachment_store
        if store is None:
            raise GovernanceViolationError(
                "当前运行态未挂载附件存储（AttachmentStore），无法上传附件",
                code="ATTACHMENT_STORE_NOT_CONFIGURED",
            )
        return store.save(
            actor=self.actor,
            world_uri=self._runtime.world_uri,
            filename=filename,
            raw_bytes=raw_bytes,
            declared_content_type=declared_content_type,
        ).to_ref()

    def inspect_attachment(
        self,
        attachment_id: str,
        *,
        page_start: int = 1,
        page_end: int = 3,
        detail: str = "high",
        supports_vision: bool = True,
        remaining_image_budget: int | None = None,
    ) -> Any:
        """Inspect an authorized ``AttachmentRef`` under Actor RLS & Fail-Closed multimodal rules."""
        from .multimodal import inspect_attachment_for_actor

        return inspect_attachment_for_actor(
            self._runtime,
            self.actor,
            attachment_id,
            page_start=page_start,
            page_end=page_end,
            detail=detail,  # type: ignore[arg-type]
            supports_vision=supports_vision,
            remaining_image_budget=remaining_image_budget,
        )
