"""Pure PIM Fractal WorldInstance Metamodel & Three-Interface Primitives (RFC-0010).

Zero DB / Zero IO / Zero Runtime coupling (Gate 1 strict PIM purity).

Unifies composable autonomous subjects under ``WorldInstance`` with:
* Canonical URI addressing (``world://<ontology>/<instance_id>``, reserved ``world://_local/<id>``
  for zero-entity leaf instances; ``ontology_name`` and ``instance_id`` derived deterministically
  from ``world_uri``).
* ``WorldRef.kind`` / ``WorldBinding.bound_kind`` strictly display-only — FORBIDDEN in authorization.
* Three orthogonal interface faces:
  - Upward (``provides``): ``public Service`` / ``ServiceInterface``, ``EventInterface`` publish, ``public Role`` / ``AgentInterface``
  - Downward (``requires``): ``service`` (point-to-point Outbox RPC), ``agent`` (external A2A), ``event`` (fact subscription)
  - Inward (``inward``): ``role`` (reverse OSDK grant, strictly non-transitive), ``organ`` (trusted internal async WorkItem terminal)
"""

from __future__ import annotations

from typing import Any, Literal, Mapping, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, model_validator


WorldKind = Literal[
    "ontology",
    "pooled_ontology",
    "object",
    "agent",
    "human",
    "remote",
]

SlotKind = Literal[
    "role",
    "organ",
    "agent",
    "service",
    "event",
]

SlotDirection = Literal[
    "inward",
    "requires",
]

BindingStatus = Literal[
    "pending",
    "active",
    "suspended",
    "revoked",
]

AcceptanceMode = Literal[
    "direct",
    "bilateral",
]

LOCAL_WORLD_NAMESPACE = "_local"
_URI_SAFE_BYTES = frozenset(
    b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
)


def _pct_encode(text: str) -> str:
    return "".join(chr(b) if b in _URI_SAFE_BYTES else f"%{b:02X}" for b in text.encode("utf-8"))


def _pct_decode(text: str) -> str:
    buf = bytearray()
    raw = text.encode("utf-8")
    i, n = 0, len(raw)
    while i < n:
        if raw[i] == 37 and i + 2 < n:
            try:
                buf.append(int(raw[i + 1 : i + 3].decode("ascii"), 16))
                i += 3
                continue
            except ValueError:
                pass
        buf.append(raw[i])
        i += 1
    return buf.decode("utf-8", errors="replace")


def make_world_uri(ontology_name: str, instance_id: str = "default") -> str:
    """Build a canonical fractal ``world://`` URI for a WorldInstance."""
    onto = str(ontology_name or LOCAL_WORLD_NAMESPACE).strip().strip("/")
    inst = _pct_encode(str(instance_id or "default").strip().strip("/"))
    return f"world://{onto}/{inst}"


def make_local_world_uri(leaf_id: str) -> str:
    """Build a canonical URI under the reserved ``_local`` namespace (zero collision with business ontologies)."""
    return make_world_uri(LOCAL_WORLD_NAMESPACE, leaf_id)


def parse_world_uri(world_uri: str) -> tuple[str, str]:
    """Parse ``world://<ontology_name>/<instance_id>`` into ``(ontology_name, instance_id)``."""
    raw = str(world_uri or "").strip()
    if raw.startswith("world://"):
        body = raw[len("world://") :]
        if "/" in body:
            onto, inst = body.split("/", 1)
            return onto.strip(), _pct_decode(inst.strip()) or "default"
        return body.strip(), "default"
    if ":" in raw:
        prefix, rest = raw.split(":", 1)
        return prefix.strip(), rest.strip() or "default"
    return LOCAL_WORLD_NAMESPACE, raw or "default"


class WorldRef(BaseModel):
    """Canonical immutable reference identifying any fractal ``WorldInstance``.

    ``ontology_name`` and ``instance_id`` are always derived canonically from ``world_uri``.
    ``kind`` is strictly a UI display hint and MUST NEVER be used for authorization decisions.
    """

    model_config = ConfigDict(frozen=True)

    world_uri: str
    ontology_name: str = ""
    instance_id: str = "default"
    display_name: str = ""
    kind: WorldKind = "ontology"

    @model_validator(mode="after")
    def _derive_from_uri(self) -> "WorldRef":
        onto, inst = parse_world_uri(self.world_uri)
        eff_onto = "" if onto == LOCAL_WORLD_NAMESPACE else onto
        if self.ontology_name != eff_onto or self.instance_id != inst:
            object.__setattr__(self, "ontology_name", eff_onto)
            object.__setattr__(self, "instance_id", inst)
        if not self.display_name:
            object.__setattr__(self, "display_name", inst)
        return self

    @classmethod
    def for_ontology(
        cls,
        ontology_name: str,
        *,
        instance_id: str = "default",
        display_name: str = "",
        pooled: bool = False,
    ) -> "WorldRef":
        return cls(
            world_uri=make_world_uri(ontology_name, instance_id),
            display_name=display_name or instance_id,
            kind="pooled_ontology" if pooled else "ontology",
        )

    @classmethod
    def for_leaf(
        cls,
        leaf_id: str,
        *,
        display_name: str = "",
        kind: Literal["human", "agent", "object", "remote"] = "human",
    ) -> "WorldRef":
        return cls(
            world_uri=make_local_world_uri(f"{kind}:{leaf_id}"),
            display_name=display_name or leaf_id,
            kind=kind,
        )


class EventContract(BaseModel):
    """Pure-PIM immutable domain fact schema exported or subscribed via an ``EventInterface``."""

    model_config = ConfigDict(frozen=True)

    topic: str
    description: str = ""
    payload_fields: dict[str, str] = Field(default_factory=dict)


class EventInterface(BaseModel):
    """Transport-agnostic broadcast domain fact stream contract (1-to-N, complements 1-to-1 @webhook)."""

    model_config = ConfigDict(frozen=True)

    name: str
    description: str = ""
    events: tuple[EventContract, ...] = ()

    def topic_names(self) -> tuple[str, ...]:
        return tuple(e.topic for e in self.events)


class BindingLifecyclePayload(BaseModel):
    """Domain-agnostic M2 standard lifecycle envelope (ZERO industry vocabulary, RFC-0010 P1-10)."""

    model_config = ConfigDict(frozen=True)

    binding_id: str
    host_world_uri: str
    slot_name: str
    bound_world_uri: str
    contract_ref: str = ""
    reason: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


class SlotDescriptor(BaseModel):
    """Typed inward (Role/Organ) or downward (Service/Agent/Event) composition slot declared by a ``WorldInstance``."""

    model_config = ConfigDict(frozen=True)

    slot_kind: SlotKind
    slot_name: str
    direction: SlotDirection = "inward"
    required_interface: str = ""
    description: str = ""
    grants_internal_osdk: bool = False

    @model_validator(mode="before")
    @classmethod
    def _infer_direction(cls, data: Any) -> Any:
        if isinstance(data, Mapping) and "direction" not in data:
            sk = str(data.get("slot_kind") or "role")
            d = dict(data)
            d["direction"] = "inward" if sk in ("role", "organ") else "requires"
            return d
        return data


class WorldBinding(BaseModel):
    """First-class typed binding connecting a host ``WorldInstance`` slot to a bound ``WorldInstance``.

    Frozen snapshot — every lifecycle transition creates a new record & appends an audit ledger entry.
    ``bound_kind`` is display-only and MUST NEVER influence authorization.
    """

    model_config = ConfigDict(frozen=True)

    binding_id: str
    host_world_uri: str
    slot_kind: SlotKind
    slot_name: str
    bound_world_uri: str
    bound_display_name: str = ""
    bound_kind: WorldKind = "ontology"
    required_interface: str = ""
    rls_tags: dict[str, str] = Field(default_factory=dict)
    contract_ref: str = ""
    acceptance_mode: AcceptanceMode = "direct"
    status: BindingStatus = "active"
    created_at: str = ""
    updated_at: str = ""

    @property
    def is_active(self) -> bool:
        return self.status == "active"

    @property
    def grants_internal_role_osdk(self) -> bool:
        return self.slot_kind == "role" and self.status == "active"


@runtime_checkable
class WorldInstance(Protocol):
    """Single fractal composable protocol (v2 Phase 1-3 delivers ontology/pooled_ontology/human; object/agent/remote reserved)."""

    @property
    def world_ref(self) -> WorldRef: ...

    def provides_services(self) -> tuple[str, ...]: ...

    def provides_agents(self) -> tuple[str, ...]: ...

    def provides_events(self) -> tuple[str, ...]: ...

    def describe_slots(self) -> list[SlotDescriptor]: ...

    def invoke_service(self, interface_name: str, operation: str, params: Mapping[str, Any] | None = None) -> Any: ...


__all__ = [
    "AcceptanceMode",
    "BindingLifecyclePayload",
    "BindingStatus",
    "EventContract",
    "EventInterface",
    "LOCAL_WORLD_NAMESPACE",
    "SlotDescriptor",
    "SlotKind",
    "WorldBinding",
    "WorldInstance",
    "WorldKind",
    "WorldRef",
    "make_local_world_uri",
    "make_world_uri",
    "parse_world_uri",
]
