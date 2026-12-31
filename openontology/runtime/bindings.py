"""Runtime Fractal Binding Registry, ObjectWorldInstance & PooledWorldRuntime (RFC-0010).

Implements the M2 runtime side of the unified ``WorldInstance`` metamodel while preserving
100% backward compatibility with ``ActorDirectory`` and ``OntologyRuntime``:

* ``SQLBindingRegistry`` -- Persistent ``ontology_bindings`` system table managing typed
  inward (``role``, ``organ``) and downward (``agent``, ``service``, ``event``) slot bindings
  with bilateral lifecycle (``pending -> active -> suspended/revoked``), immediate CRL
  capability revocation, strict non-transitive Role grants, and dual-write mirror into ``ActorDirectory``.
* ``ObjectWorldInstance`` -- Wraps any autonomous Python service object as a first-class
  ``WorldInstance`` pluggable into external ``service`` slots.
* ``OntologyWorldInstance`` -- Wraps an ``OntologyRuntime`` as a ``WorldInstance``.
* ``PooledWorldRuntime`` -- Generic multi-tenant pool over an ``OntologyRuntime`` exposing
  each RLS-isolated subject record as an independent logical ``WorldInstance``.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Callable, Literal, Mapping, Sequence

from sqlalchemy import Column, DateTime, MetaData, String, Table, Text, select

from ..dsl import Actor
from ..errors import GovernanceViolationError, NotFoundError, PermissionDeniedError
from ..world import (
    AcceptanceMode,
    BindingStatus,
    EventInterface,
    SlotDescriptor,
    SlotKind,
    WorldBinding,
    WorldKind,
    WorldRef,
    make_world_uri,
    parse_world_uri,
)
from .security import RESERVED_SYSTEM_ROLES

if TYPE_CHECKING:
    from .engine import OntologyRuntime


def build_bindings_table(meta: MetaData) -> Table:
    """Define the built-in ``ontology_bindings`` PSM system table."""
    return Table(
        "ontology_bindings",
        meta,
        Column("binding_id", String, primary_key=True),
        Column("host_world_uri", String, nullable=False, index=True),
        Column("slot_kind", String, nullable=False, index=True),
        Column("slot_name", String, nullable=False, index=True),
        Column("bound_world_uri", String, nullable=False, index=True),
        Column("bound_display_name", String, nullable=False, default=""),
        Column("bound_kind", String, nullable=False, default="ontology"),
        Column("required_interface", String, nullable=False, default=""),
        Column("rls_tags_json", Text, nullable=False, default="{}"),
        Column("contract_ref", String, nullable=False, default=""),
        Column("acceptance_mode", String, nullable=False, default="direct"),
        Column("status", String, nullable=False, default="active", index=True),
        Column("created_at", DateTime, nullable=False),
        Column("updated_at", DateTime, nullable=False),
    )


def _actor_id_for_world_uri(bound_world_uri: str, bound_kind: WorldKind, slot_name: str) -> str:
    """Derive a deterministic, readable ActorDirectory mirror ID for a bound WorldInstance."""
    onto, inst = parse_world_uri(bound_world_uri)
    if bound_kind in ("human", "agent") and not onto:
        return f"{bound_kind}:{inst}"
    if bound_kind == "human" and onto == "human":
        return f"human:{inst}"
    if bound_kind == "agent" and onto == "agent":
        return f"agent:{inst}"
    if onto == "local" and ":" in inst:
        return inst
    # Preserve concise readable ID for federated/pooled world instances
    if inst and inst != "default":
        return f"world:{onto}:{inst}" if onto else f"world:{inst}"
    return f"world:{onto or slot_name.lower()}:{uuid.uuid4().hex[:6]}"


class SQLBindingRegistry:
    """Persistent slot-binding registry inside ``OntologyRuntime`` (``ontology_bindings``)."""

    def __init__(self, runtime: "OntologyRuntime", bindings_tbl: Table) -> None:
        self._runtime = runtime
        self._tbl = bindings_tbl
        self._revoke_hooks: list[Callable[[WorldBinding], None]] = []

    def add_revoke_hook(self, fn: Callable[[WorldBinding], None]) -> None:
        self._revoke_hooks.append(fn)

    @staticmethod
    def _row_to_binding(row: Mapping[str, Any]) -> WorldBinding:
        raw_rls = row.get("rls_tags_json")
        rls = dict(json.loads(raw_rls)) if raw_rls else {}
        c_at = row.get("created_at")
        u_at = row.get("updated_at")
        def _iso_utc(dt: Any) -> str:
            if hasattr(dt, "isoformat"):
                if getattr(dt, "tzinfo", None) is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.isoformat()
            return str(dt or "")

        return WorldBinding(
            binding_id=str(row["binding_id"]),
            host_world_uri=str(row["host_world_uri"]),
            slot_kind=str(row["slot_kind"]),  # type: ignore[arg-type]
            slot_name=str(row["slot_name"]),
            bound_world_uri=str(row["bound_world_uri"]),
            bound_display_name=str(row.get("bound_display_name") or ""),
            bound_kind=str(row.get("bound_kind") or "ontology"),  # type: ignore[arg-type]
            required_interface=str(row.get("required_interface") or ""),
            rls_tags={str(k): str(v) for k, v in rls.items()},
            contract_ref=str(row.get("contract_ref") or ""),
            acceptance_mode=str(row.get("acceptance_mode") or "direct"),  # type: ignore[arg-type]
            status=str(row.get("status") or "active"),  # type: ignore[arg-type]
            created_at=_iso_utc(c_at),
            updated_at=_iso_utc(u_at),
        )

    def _validate_slot(self, slot_kind: SlotKind, slot_name: str) -> None:
        sname = str(slot_name or "").strip()
        if not sname or sname in RESERVED_SYSTEM_ROLES:
            raise PermissionDeniedError(
                f"Cannot bind reserved or empty slot {sname!r}",
                code="ADMIN_ROLE_FORBIDDEN",
            )
        onto = self._runtime.ontology
        if slot_kind == "role":
            if sname not in onto.roles:
                raise NotFoundError(
                    f"Unknown role slot {sname!r}; declared roles: {sorted(onto.roles.keys())}",
                    code="UNKNOWN_SLOT_TARGET",
                )
        elif slot_kind == "organ":
            aspec = onto.agent_interfaces.get(sname)
            if aspec is None or aspec.trust != "organ":
                raise NotFoundError(
                    f"Unknown internal organ slot {sname!r}",
                    code="UNKNOWN_SLOT_TARGET",
                )
        elif slot_kind == "agent":
            if sname not in onto.agent_interfaces:
                raise NotFoundError(
                    f"Unknown agent slot {sname!r}; declared agent interfaces: {sorted(onto.agent_interfaces.keys())}",
                    code="UNKNOWN_SLOT_TARGET",
                )
        elif slot_kind == "service":
            if sname not in onto.service_interfaces:
                raise NotFoundError(
                    f"Unknown service slot {sname!r}; declared service interfaces: {sorted(onto.service_interfaces.keys())}",
                    code="UNKNOWN_SLOT_TARGET",
                )
        # 'event' slots allow dynamic registration of immutable broadcast event topics

    def get(self, binding_id: str) -> WorldBinding | None:
        with self._runtime.engine.connect() as conn:
            row = conn.execute(
                select(self._tbl).where(self._tbl.c.binding_id == str(binding_id))
            ).mappings().first()
        return self._row_to_binding(row) if row is not None else None

    def list(
        self,
        *,
        slot_kind: SlotKind | None = None,
        slot_name: str | None = None,
        bound_world_uri: str | None = None,
        include_revoked: bool = False,
    ) -> list[WorldBinding]:
        stmt = select(self._tbl).order_by(
            self._tbl.c.slot_kind.asc(),
            self._tbl.c.slot_name.asc(),
            self._tbl.c.created_at.desc(),
        )
        if slot_kind is not None:
            stmt = stmt.where(self._tbl.c.slot_kind == str(slot_kind))
        if slot_name is not None:
            stmt = stmt.where(self._tbl.c.slot_name == str(slot_name))
        if bound_world_uri is not None:
            stmt = stmt.where(self._tbl.c.bound_world_uri == str(bound_world_uri))
        if not include_revoked:
            stmt = stmt.where(self._tbl.c.status != "revoked")
        with self._runtime.engine.connect() as conn:
            rows = conn.execute(stmt).mappings().all()
        return [self._row_to_binding(r) for r in rows]

    def _sync_actor_mirror(
        self,
        binding: WorldBinding,
        *,
        actor_id: str | None = None,
        by_actor: Actor | None = None,
    ) -> None:
        """Keep legacy ActorDirectory 100% synchronized with active/revoked role & organ bindings."""
        if binding.slot_kind not in ("role", "organ", "agent"):
            return
        onto = self._runtime.ontology
        if binding.slot_kind in ("organ", "agent"):
            aspec = onto.agent_interfaces.get(binding.slot_name)
            if aspec is None or aspec.trust != "organ":
                return
            t_kind: Literal["role", "organ"] = "organ"
        else:
            t_kind = "role"

        admin = by_actor if (by_actor is not None and by_actor.role in ("admin", "system")) else Actor(
            actor_id="system:binding_sync", role="system"
        )
        actors = self._runtime.actors
        existing = actors.get(actor_id) if actor_id else None
        if existing is None:
            matches = [
                a
                for a in actors.list(target_name=binding.slot_name, target_kind=t_kind, include_disabled=True)
                if a.external_identity == binding.bound_world_uri
            ]
            existing = matches[0] if matches else None

        desired_status: Literal["active", "disabled"] = "active" if binding.status == "active" else "disabled"
        eff_actor_type: Literal["human", "agent"] = "agent" if binding.bound_kind == "agent" else "human"

        if existing is None:
            if binding.status == "revoked":
                return
            eff_aid = actor_id or _actor_id_for_world_uri(
                binding.bound_world_uri,
                binding.bound_kind,
                binding.slot_name,
            )
            created = actors.register(
                display_name=binding.bound_display_name or binding.bound_world_uri,
                target_name=binding.slot_name,
                actor_id=eff_aid,
                actor_type=eff_actor_type,
                target_kind=t_kind,
                rls_tags=binding.rls_tags,
                external_identity=binding.bound_world_uri,
                by_actor=admin,
            )
            if desired_status == "disabled":
                actors.disable(created.actor_id, by_actor=admin)
        else:
            actors.update(
                existing.actor_id,
                display_name=binding.bound_display_name or existing.display_name,
                rls_tags=binding.rls_tags,
                external_identity=binding.bound_world_uri,
                status=desired_status,
                by_actor=admin,
            )

    def bind(
        self,
        *,
        slot_kind: SlotKind,
        slot_name: str,
        bound_world_uri: str,
        bound_display_name: str = "",
        bound_kind: WorldKind = "ontology",
        required_interface: str = "",
        rls_tags: Mapping[str, str] | None = None,
        contract_ref: str = "",
        acceptance_mode: AcceptanceMode = "direct",
        binding_id: str | None = None,
        actor_id: str | None = None,
        initial_status: BindingStatus | None = None,
        by_actor: Actor | None = None,
    ) -> WorldBinding:
        """Bind a target ``WorldInstance`` into a declared slot on this runtime.

        Note: ``bound_kind`` is strictly a UI display hint and MUST NEVER be used for
        authorization decisions (RFC-0010 v2 P1-4).
        """
        if by_actor is not None and by_actor.role not in ("admin", "system"):
            raise PermissionDeniedError(
                f"Role {by_actor.role!r} cannot mutate WorldBindings; admin/system privilege required",
                code="IAM_ADMIN_REQUIRED",
            )
        self._validate_slot(slot_kind, slot_name)
        target_uri = str(bound_world_uri or "").strip()
        if not target_uri:
            raise GovernanceViolationError("bound_world_uri must not be blank", code="INVALID_WORLD_URI")
        clean_rls = {str(k): str(v) for k, v in dict(rls_tags or {}).items() if str(k).strip()}
        if any(v.strip() == "*" for v in clean_rls.values()):
            raise GovernanceViolationError("Wildcard '*' RLS tags are forbidden in WorldBinding", code="INVALID_ACTOR_RLS")

        # Prevent duplicate active/pending binding for the same (slot_kind, slot_name, bound_world_uri)
        existing_same = [
            b
            for b in self.list(slot_kind=slot_kind, slot_name=slot_name, bound_world_uri=target_uri, include_revoked=False)
            if b.status in ("active", "pending")
        ]
        if existing_same:
            raise GovernanceViolationError(
                f"WorldInstance {target_uri!r} is already bound to {slot_kind}:{slot_name} "
                f"(binding_id={existing_same[0].binding_id!r}, status={existing_same[0].status!r})",
                code="BINDING_ALREADY_EXISTS",
            )

        bid = str(binding_id or "").strip() or f"BND-{uuid.uuid4().hex[:10].upper()}"
        init_status: BindingStatus = initial_status if initial_status is not None else (
            "pending" if acceptance_mode == "bilateral" else "active"
        )
        now = datetime.now(timezone.utc)
        host_uri = self._runtime.world_uri
        audit_actor = by_actor or Actor(actor_id="system:bindings", role="system")

        with self._runtime.engine.begin() as conn:
            conn.execute(
                self._tbl.insert().values(
                    binding_id=bid,
                    host_world_uri=host_uri,
                    slot_kind=slot_kind,
                    slot_name=slot_name,
                    bound_world_uri=target_uri,
                    bound_display_name=str(bound_display_name or target_uri).strip(),
                    bound_kind=bound_kind,
                    required_interface=str(required_interface or "").strip(),
                    rls_tags_json=json.dumps(clean_rls, ensure_ascii=False, sort_keys=True),
                    contract_ref=str(contract_ref or "").strip(),
                    acceptance_mode=acceptance_mode,
                    status=init_status,
                    created_at=now,
                    updated_at=now,
                )
            )
            self._runtime._append_ledger(
                run_id=f"wb_bind_{uuid.uuid4().hex[:10]}",
                actor=audit_actor,
                action_name="world:bind_slot",
                params={
                    "binding_id": bid,
                    "slot_kind": slot_kind,
                    "slot_name": slot_name,
                    "bound_world_uri": target_uri,
                    "bound_kind": bound_kind,
                    "acceptance_mode": acceptance_mode,
                    "status": init_status,
                },
                diffs=(),
                status="COMMITTED",
                conn=conn,
            )

        rec = self.get(bid)
        assert rec is not None
        self._sync_actor_mirror(rec, actor_id=actor_id, by_actor=audit_actor)
        return rec

    def _transition(
        self,
        binding_id: str,
        target_status: BindingStatus,
        *,
        allowed_from: tuple[BindingStatus, ...],
        reason: str = "",
        by_actor: Actor | None = None,
    ) -> WorldBinding:
        if by_actor is not None and by_actor.role not in ("admin", "system"):
            raise PermissionDeniedError(
                f"Role {by_actor.role!r} cannot transition WorldBinding; admin/system privilege required",
                code="IAM_ADMIN_REQUIRED",
            )
        cur = self.get(binding_id)
        if cur is None:
            raise NotFoundError(f"WorldBinding {binding_id!r} not found", code="BINDING_NOT_FOUND")
        if cur.status not in allowed_from:
            raise GovernanceViolationError(
                f"Cannot transition WorldBinding {binding_id!r} from {cur.status!r} to {target_status!r}",
                code="INVALID_BINDING_TRANSITION",
            )
        now = datetime.now(timezone.utc)
        audit_actor = by_actor or Actor(actor_id="system:bindings", role="system")
        with self._runtime.engine.begin() as conn:
            conn.execute(
                self._tbl.update()
                .where(self._tbl.c.binding_id == binding_id)
                .values(status=target_status, updated_at=now)
            )
            self._runtime._append_ledger(
                run_id=f"wb_tr_{uuid.uuid4().hex[:10]}",
                actor=audit_actor,
                action_name=f"world:binding_{target_status}",
                params={
                    "binding_id": binding_id,
                    "from_status": cur.status,
                    "to_status": target_status,
                    "bound_world_uri": cur.bound_world_uri,
                    "reason": reason,
                },
                diffs=(),
                status="COMMITTED",
                conn=conn,
            )
        updated = self.get(binding_id)
        assert updated is not None
        self._sync_actor_mirror(updated, by_actor=audit_actor)
        if target_status in ("revoked", "suspended"):
            if target_status == "revoked":
                relay = getattr(self._runtime, "_federation_relay", None)
                if relay is not None and hasattr(relay, "revoke_in_crl"):
                    try:
                        relay.revoke_in_crl(
                            revoker_world_uri=self._runtime.world_uri,
                            host_world_uri=updated.host_world_uri,
                            bound_world_uri=updated.bound_world_uri,
                            slot_name=updated.slot_name,
                            binding_id=updated.binding_id,
                            reason=reason or "host_revoked",
                        )
                    except Exception:
                        pass
            for hook in list(self._revoke_hooks):
                try:
                    hook(updated)
                except Exception:
                    pass
        return updated

    def accept(self, binding_id: str, *, by_actor: Actor | None = None) -> WorldBinding:
        """Accept a pending bilateral binding, activating its capability grant."""
        return self._transition(
            binding_id,
            "active",
            allowed_from=("pending", "suspended"),
            by_actor=by_actor,
        )

    def suspend(self, binding_id: str, *, reason: str = "", by_actor: Actor | None = None) -> WorldBinding:
        """Temporarily suspend an active binding (immediately blocks capability usage)."""
        return self._transition(
            binding_id,
            "suspended",
            allowed_from=("active",),
            reason=reason,
            by_actor=by_actor,
        )

    def revoke(self, binding_id: str, *, reason: str = "", by_actor: Actor | None = None) -> WorldBinding:
        """Permanently revoke a binding (immediately invalidates Role OSDK grant & Actor mirror)."""
        return self._transition(
            binding_id,
            "revoked",
            allowed_from=("pending", "active", "suspended"),
            reason=reason,
            by_actor=by_actor,
        )

    def revoke_by_bound_world(
        self,
        bound_world_uri: str,
        *,
        slot_name: str | None = None,
        reason: str = "",
        by_actor: Actor | None = None,
    ) -> list[WorldBinding]:
        """Revoke all non-revoked bindings held by ``bound_world_uri`` (e.g. unilateral resignation)."""
        targets = self.list(bound_world_uri=bound_world_uri, slot_name=slot_name, include_revoked=False)
        revoked: list[WorldBinding] = []
        for b in targets:
            revoked.append(self.revoke(b.binding_id, reason=reason, by_actor=by_actor))
        return revoked

    def is_active_role_grant(self, caller_ref: str, role_name: str) -> bool:
        """Verify direct (STRICTLY NON-TRANSITIVE) active ``role`` slot grant on this host."""
        ref = str(caller_ref or "").strip()
        if not ref:
            return False
        bindings = self.list(slot_kind="role", slot_name=role_name, include_revoked=False)
        for b in bindings:
            if b.status == "active" and b.bound_world_uri == ref:
                return True
        # Also allow actor_id mirror lookup strictly on this host
        act = self._runtime.actors.get(ref)
        if act is not None and act.status == "active" and act.target_kind == "role" and act.target_name == role_name:
            return True
        return False

    def describe_declared_slots(self) -> list[SlotDescriptor]:
        """Enumerate all typed downward slots declared on this runtime's ontology."""
        onto = self._runtime.ontology
        slots: list[SlotDescriptor] = []
        for rname, rspec in sorted(onto.roles.items()):
            if rspec.public:
                continue
            slots.append(
                SlotDescriptor(
                    slot_kind="role",
                    slot_name=rname,
                    required_interface=str(getattr(rspec, "implements", "") or ""),
                    description=str(rspec.description or ""),
                    grants_internal_osdk=True,
                )
            )
        for sname, sspec in sorted(onto.service_interfaces.items()):
            slots.append(
                SlotDescriptor(
                    slot_kind="service",
                    slot_name=sname,
                    required_interface=sname,
                    description=str(sspec.description or ""),
                    grants_internal_osdk=False,
                )
            )
        for aname, aspec in sorted(onto.agent_interfaces.items()):
            slots.append(
                SlotDescriptor(
                    slot_kind="organ" if aspec.trust == "organ" else "agent",
                    slot_name=aname,
                    required_interface=aname,
                    description=str(aspec.description or ""),
                    grants_internal_osdk=False,
                )
            )
        return slots


class ObjectWorldInstance:
    """Wrap any independent Python service object as a first-class ``WorldInstance``.

    Preserves the autonomy boundary rule: ONLY wrap standalone service/compute objects
    that expose a clean ``ServiceInterface`` contract — never fine-grained domain data
    objects (Entity / Value) or same-transaction pure functions.
    """

    def __init__(
        self,
        *,
        object_id: str,
        display_name: str,
        service_interfaces: Mapping[str, Any],
        events: Sequence[EventInterface] = (),
    ) -> None:
        self._ref = WorldRef.for_leaf(object_id, display_name=display_name, kind="object")
        self._services: dict[str, Any] = dict(service_interfaces)
        self._events: tuple[EventInterface, ...] = tuple(events)

    @property
    def world_ref(self) -> WorldRef:
        return self._ref

    def provides_services(self) -> tuple[str, ...]:
        return tuple(sorted(self._services.keys()))

    def provides_agents(self) -> tuple[str, ...]:
        return ()

    def provides_events(self) -> tuple[str, ...]:
        return tuple(e.name for e in self._events)

    def describe_slots(self) -> list[SlotDescriptor]:
        return []

    def invoke_service(
        self,
        interface_name: str,
        operation: str,
        params: Mapping[str, Any] | None = None,
    ) -> Any:
        if interface_name not in self._services:
            raise NotFoundError(
                f"ObjectWorldInstance {self._ref.world_uri!r} does not provide ServiceInterface {interface_name!r}",
                code="SERVICE_INTERFACE_NOT_PROVIDED",
            )
        target = self._services[interface_name]
        fn = target[operation] if isinstance(target, Mapping) else getattr(target, operation, None)
        if not callable(fn):
            raise NotFoundError(
                f"Operation {operation!r} not found on {interface_name!r}",
                code="OPERATION_NOT_FOUND",
            )
        return fn(**dict(params or {}))


class OntologyWorldInstance:
    """Adapter exposing any ``OntologyRuntime`` through the unified ``WorldInstance`` protocol."""

    def __init__(
        self,
        runtime: "OntologyRuntime",
        *,
        display_name: str = "",
        events: Sequence[EventInterface] = (),
    ) -> None:
        self.runtime = runtime
        self._display_name = display_name or runtime.ontology.name
        self._events = tuple(events)

    @property
    def world_ref(self) -> WorldRef:
        return self.runtime.world_ref

    def provides_services(self) -> tuple[str, ...]:
        return tuple(sorted(self.runtime.ontology.public_services.keys()))

    def provides_agents(self) -> tuple[str, ...]:
        return tuple(sorted(self.runtime.ontology.public_roles.keys()))

    def provides_events(self) -> tuple[str, ...]:
        return tuple(e.name for e in self._events)

    def describe_slots(self) -> list[SlotDescriptor]:
        return self.runtime.world_bindings.describe_declared_slots()

    def invoke_service(
        self,
        interface_name: str,
        operation: str,
        params: Mapping[str, Any] | None = None,
    ) -> Any:
        if self.runtime.gateway is not None:
            return self.runtime.gateway.call_public_service(
                interface_name,
                operation,
                params=dict(params or {}),
            )
        svc_spec = self.runtime.ontology.public_services.get(interface_name)
        if svc_spec is None:
            raise NotFoundError(
                f"WorldInstance {self.world_ref.world_uri!r} does not export public service {interface_name!r}",
                code="SERVICE_INTERFACE_NOT_PROVIDED",
            )
        sdk = self.runtime.osdk(Actor(actor_id="ext:world_invoke", role="ExternalConsumer"))
        return sdk.services.invoke(svc_spec.cls, operation, **dict(params or {}))


class PooledWorldRuntime:
    """Generic logical-fractal, physically-pooled runtime over an RLS-scoped ``OntologyRuntime``.

    Hosts N autonomous logical ``WorldInstance``s (e.g. 10,000 sovereign subjects) inside a
    single physical ``OntologyRuntime`` / SQLite or Postgres engine with strict per-instance
    RLS isolation (``rls_tag_key == instance_id``).
    """

    def __init__(
        self,
        runtime: "OntologyRuntime",
        *,
        rls_tag_key: str,
        subject_role: str,
        steward_role: str = "admin",
    ) -> None:
        self.runtime = runtime
        self.rls_tag_key = str(rls_tag_key).strip()
        self.subject_role = str(subject_role).strip()
        self.steward_role = str(steward_role).strip()

    def ref_for(self, instance_id: str, *, display_name: str = "") -> WorldRef:
        return WorldRef.for_ontology(
            self.runtime.ontology.name,
            instance_id=instance_id,
            display_name=display_name or instance_id,
            pooled=True,
        )

    def instance_actor(self, instance_id: str) -> Actor:
        uri = make_world_uri(self.runtime.ontology.name, instance_id)
        return Actor(
            actor_id=uri,
            role=self.subject_role,
            rls_tags={self.rls_tag_key: str(instance_id)},
            unmasked=False,
        )

    def instance_osdk(self, instance_id: str) -> Any:
        """Return strictly RLS-isolated OSDK scoped exclusively to ``instance_id``."""
        return self.runtime.osdk(self.instance_actor(instance_id))

    def ensure_subject_actor(
        self,
        instance_id: str,
        *,
        display_name: str,
        actor_id: str | None = None,
        by_actor: Actor | None = None,
    ) -> Any:
        """Mirror a pooled logical ``WorldInstance`` into the pool's ActorDirectory for UI login."""
        uri = make_world_uri(self.runtime.ontology.name, instance_id)
        aid = actor_id or f"subject:{instance_id}"
        admin = by_actor or Actor(actor_id="system:pool_steward", role="system")
        existing = self.runtime.actors.get(aid)
        if existing is not None:
            return self.runtime.actors.update(
                aid,
                display_name=display_name,
                rls_tags={self.rls_tag_key: str(instance_id)},
                external_identity=uri,
                status="active",
                by_actor=admin,
            )
        return self.runtime.actors.register(
            display_name=display_name,
            target_name=self.subject_role,
            actor_id=aid,
            actor_type="human",
            target_kind="role",
            rls_tags={self.rls_tag_key: str(instance_id)},
            external_identity=uri,
            by_actor=admin,
        )


__all__ = [
    "ObjectWorldInstance",
    "OntologyWorldInstance",
    "PooledWorldRuntime",
    "SQLBindingRegistry",
    "build_bindings_table",
    "enforce_runtime_caller_access",
]


def enforce_runtime_caller_access(runtime: "OntologyRuntime", actor: Actor) -> None:
    """Enforce registered Actor / WorldBinding status + synchronous CRL revocation check (RFC-0010 P0-1)."""
    if actor.role in RESERVED_SYSTEM_ROLES:
        return
    aid = str(actor.actor_id or "")
    if aid.startswith(("system:", "__")):
        return
    if aid.startswith(("adapter:", "organ:", "agent_ext:", "counterparty:", "ext:")) and (
        actor.role in runtime.ontology.service_interfaces
        or actor.role in runtime.ontology.agent_interfaces
        or actor.role == "ExternalConsumer"
    ):
        return

    rec = runtime.actors.get(aid)
    # 1. Synchronous CRL revocation check against attached federation relay (ZERO polling window, P0-1!)
    relay = getattr(runtime, "_federation_relay", None)
    ext_uri = str(getattr(rec, "external_identity", "") or "") if rec is not None else (aid if aid.startswith("world://") else "")
    if relay is not None and ext_uri and hasattr(relay, "is_revoked_in_crl"):
        crl_hit = relay.is_revoked_in_crl(
            host_world_uri=runtime.world_uri,
            bound_world_uri=ext_uri,
            slot_name=actor.role,
        )
        if crl_hit is not None:
            # Mirror terminal revocation into local WorldBindings & ActorDirectory so UI stays consistent
            try:
                admin = Actor(actor_id="system:crl_enforcer", role="system")
                runtime.world_bindings.revoke_by_bound_world(
                    ext_uri,
                    slot_name=actor.role,
                    reason=str(crl_hit.get("reason") or "revoked_in_crl"),
                    by_actor=admin,
                )
                if rec is not None and rec.status == "active":
                    runtime.actors.disable(rec.actor_id, by_actor=admin)
            except Exception:
                pass
            raise PermissionDeniedError(
                f"WorldBinding for {ext_uri!r} on slot {actor.role!r} has been revoked in authoritative CRL "
                f"(revoked_by={crl_hit.get('revoked_by')!r}, legacy_code=ACTOR_DISABLED)",
                code="BINDING_REVOKED",
            )

    if rec is None:
        if not runtime.require_registered_actors:
            return
        raise PermissionDeniedError(
            f"Actor {aid!r} is not registered in ActorDirectory",
            code="ACTOR_NOT_REGISTERED",
        )

    if rec.status != "active":
        # Distinguish terminal WorldBinding revocation (BINDING_REVOKED) vs reversible suspension/disable (ACTOR_DISABLED)
        if ext_uri:
            revoked_b = [
                b
                for b in runtime.world_bindings.list(
                    slot_kind="role",
                    slot_name=rec.target_name,
                    bound_world_uri=ext_uri,
                    include_revoked=True,
                )
                if b.status == "revoked"
            ]
            active_or_susp_b = [
                b
                for b in runtime.world_bindings.list(
                    slot_kind="role",
                    slot_name=rec.target_name,
                    bound_world_uri=ext_uri,
                    include_revoked=False,
                )
            ]
            if revoked_b and not active_or_susp_b:
                raise PermissionDeniedError(
                    f"WorldBinding for {aid!r} ({rec.display_name}) is permanently revoked (legacy_code=ACTOR_DISABLED)",
                    code="BINDING_REVOKED",
                )
        raise PermissionDeniedError(
            f"Actor {aid!r} ({rec.display_name}) is disabled and cannot execute actions",
            code="ACTOR_DISABLED",
        )

    if not runtime.require_registered_actors:
        return
    if rec.target_name != actor.role:
        raise PermissionDeniedError(
            f"Actor {aid!r} belongs to role {rec.target_name!r}, not {actor.role!r}",
            code="ACTOR_ROLE_MISMATCH",
        )
    for rk, rv in rec.rls_tags.items():
        if str(actor.rls_tags.get(rk, "")) != str(rv):
            raise PermissionDeniedError(
                f"Actor {aid!r} RLS tags do not match registered directory scope",
                code="ACTOR_RLS_MISMATCH",
            )
