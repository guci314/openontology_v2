"""Pure PIM Declarative DSL for OpenOntology v4 (ZERO SQLAlchemy / ZERO IO).

Implements the clean Neuro-Symbolic World Model metamodel (RFC-0002):
* Strong coupling (shared state, local ACID & global @invariant):
  1. ``Entity``           -- Objective stateful things (fields, Value, Ref[T], FSM, @action)
* Weak coupling actors (no shared state across boundaries, symmetric symbolic/connectionist):
  2. ``Service``          -- Symbolic deterministic actor (@op; public/implements -> ServiceInterface)
  3. ``Role``             -- Connectionist autonomous actor (@sop, RBAC; public/implements -> AgentInterface)
* Weak coupling contracts (direction- & trust-agnostic):
  4. ``ServiceInterface`` -- Symbolic deterministic contract (projects to OpenAPI 3.1)
  5. ``AgentInterface``   -- Connectionist autonomous contract (projects to A2A Agent Card)
* Orthogonal async mechanism:
  6. ``WorkItem(Entity)`` -- Built-in async collaboration envelope (intra- or cross-ontology)
"""

from __future__ import annotations

import ast
import copy
import hashlib
import inspect
import json
import re
import sys
import textwrap
import typing
from dataclasses import dataclass, field as _dc_field
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import (
    Annotated,
    Any,
    Callable,
    ClassVar,
    Literal,
    Mapping,
    Protocol,
    Sequence,
    TypeVar,
    Union,
    get_args,
    get_origin,
)

from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError, create_model

from .errors import GovernanceViolationError, InvariantError, PermissionDeniedError, SideChannelViolationError

_UNSET = object()
TEntity = TypeVar("TEntity", bound="Entity")


def _to_snake_case(name: str) -> str:
    s1 = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1).lower()


# ---------------------------------------------------------------------------
# Pure protocol types shared across PIM & Runtime
# ---------------------------------------------------------------------------
class Actor(BaseModel):
    """Runtime caller identity (an instance operating through OSDK)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    actor_id: str
    role: str
    rls_tags: dict[str, str] = {}
    unmasked: bool = False


class EntityDiff(BaseModel):
    """Exact field-level change record produced by a governed local DB transaction."""

    model_config = ConfigDict(frozen=True)

    entity_type: str
    entity_id: str
    op: str  # "CREATE" | "UPDATE" | "DELETE"
    before: dict[str, Any] = {}
    after: dict[str, Any] = {}


_VOLATILE_DIFF_FIELDS = frozenset({"created_at", "updated_at"})


def compute_diff_hash(diffs: Sequence[EntityDiff | Mapping[str, Any]]) -> str:
    """Compute a deterministic SHA-256 digest binding the exact pre/post state diffs of a dry_run preview.

    Strips volatile auto-generated timestamps (``created_at``, ``updated_at``) on ``CREATE`` diffs
    so an immediate commit after ``dry_run`` matches when no concurrent state drift occurred,
    while any concurrent change to entity state flips the hash and aborts stale commits (TOCTOU guard).
    """
    normalized: list[dict[str, Any]] = []
    for d in diffs:
        if isinstance(d, EntityDiff):
            op = d.op
            etype = d.entity_type
            eid = d.entity_id
            before = dict(d.before)
            after = dict(d.after)
        else:
            op = str(d.get("op") or "UPDATE")
            etype = str(d.get("entity_type") or "")
            eid = str(d.get("entity_id") or "")
            before = dict(d.get("before") or {})
            after = dict(d.get("after") or {})
        if op == "CREATE":
            after = {k: v for k, v in after.items() if k not in _VOLATILE_DIFF_FIELDS}
        normalized.append(
            {
                "op": op,
                "entity_type": etype,
                "entity_id": eid,
                "before": before,
                "after": after,
            }
        )
    normalized.sort(key=lambda item: (item["entity_type"], item["entity_id"], item["op"]))
    canonical = json.dumps(normalized, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    return f"sha256:{digest}"


class ActionResult(BaseModel):
    """Structured outcome of executing a governed ``@action``."""

    model_config = ConfigDict(frozen=True)

    run_id: str
    action: str
    status: str  # "COMMITTED" | "REJECTED" | "DRY_RUN"
    diff: tuple[EntityDiff, ...] = ()
    return_value: Any = None
    error_code: str | None = None
    error_message: str | None = None
    virtual_time: str | None = None


class ExternalCallResult(BaseModel):
    """Structured outcome of a Runtime-managed sync external call (short outbox)."""

    model_config = ConfigDict(frozen=True)

    call_id: str
    target: str
    operation: str
    status: Literal["DRY_RUN", "COMPLETED", "REJECTED", "AMBIGUOUS"]
    result: Any = None
    error_code: str | None = None
    error_message: str | None = None


class ReadContext(Protocol):
    """Read-only context protocol injected into ``Service.@op(readonly=True)`` (zero mutations, zero ledger writes)."""

    actor: Actor
    ontology: "Ontology"

    @property
    def now(self) -> datetime: ...
    def get(self, entity_cls: type[TEntity], pk: Any) -> TEntity | None: ...
    def require(self, entity_cls: type[TEntity], pk: Any) -> TEntity: ...
    def follow(self, entity: "Entity", ref_field: str) -> "Entity": ...
    def query(self, entity_cls: type[TEntity], **filters: Any) -> list[TEntity]: ...


class TxContext(ReadContext, Protocol):
    """Transactional context protocol injected into ``@action`` and ``@invariant`` functions."""

    def add(self, *entities: "Entity") -> None: ...
    def save(self, *entities: "Entity") -> None: ...
    def delete(self, *entities: "Entity") -> None: ...
    def generate_id(self, entity_cls: type["Entity"], *, prefix: str = "") -> str: ...
    def emit_service_call(
        self,
        target: type["ServiceInterface"] | str,
        operation: str,
        *,
        params: Mapping[str, Any] | None = None,
        idempotency_key: str | None = None,
        dead_letter_role: str = "",
        max_retries: int = 3,
    ) -> str: ...


# ---------------------------------------------------------------------------
# Value objects, Ref[T] & Field metadata
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class FieldSpec:
    primary_key: bool = False
    default: Any = _UNSET
    default_factory: Callable[[], Any] | None = None
    nullable: bool = False
    index: bool = False
    masked: bool = False
    rls_tag: bool = False
    description: str = ""
    auto_generate: bool = False
    id_prefix: str = ""
    choices: tuple[str, ...] = ()
    choice_labels: tuple[tuple[str, str], ...] = ()


class _ValueMeta(type(BaseModel)):  # type: ignore[misc]
    """Allow ``openontology.field(description=..., default=...)`` to work seamlessly on ``Value`` DTOs."""

    def __new__(
        mcs,
        cls_name: str,
        bases: tuple[type, ...],
        namespace: dict[str, Any],
        **kwargs: Any,
    ) -> Any:
        from pydantic import Field as _PydanticField

        converted = dict(namespace)
        for k, v in list(converted.items()):
            if isinstance(v, FieldSpec):
                f_kwargs: dict[str, Any] = {}
                if v.description:
                    f_kwargs["description"] = v.description
                if v.default_factory is not None:
                    f_kwargs["default_factory"] = v.default_factory
                elif v.default is not _UNSET:
                    f_kwargs["default"] = v.default
                converted[k] = _PydanticField(**f_kwargs)
        return super().__new__(mcs, cls_name, bases, converted, **kwargs)


class Value(BaseModel, metaclass=_ValueMeta):
    """Immutable compound value object (no identity; replaced as a whole)."""

    model_config = ConfigDict(frozen=True, extra="forbid")


@dataclass(frozen=True)
class _RefMeta:
    target: Any


class Ref:
    """Typed entity reference annotation: ``customer_id: Ref[CustomerProfile]``."""

    def __class_getitem__(cls, target: Any) -> Any:
        return Annotated[str, _RefMeta(target=target)]


@dataclass(frozen=True)
class FieldMeta:
    name: str
    python_type: Any
    base_type: Any
    nullable: bool
    primary_key: bool
    default: Any
    default_factory: Callable[[], Any] | None
    index: bool
    masked: bool
    rls_tag: bool
    ref_target: str | None
    description: str = ""
    auto_generate: bool = False
    id_prefix: str = ""
    choices: tuple[str, ...] = ()
    choice_labels: Mapping[str, str] = _dc_field(default_factory=dict)


def field(
    *,
    primary_key: bool = False,
    default: Any = _UNSET,
    default_factory: Callable[[], Any] | None = None,
    nullable: bool = False,
    index: bool = False,
    masked: bool = False,
    rls_tag: bool = False,
    description: str = "",
    auto_generate: bool = False,
    id_prefix: str = "",
    choices: Sequence[str] = (),
    choice_labels: Mapping[str, str] | None = None,
) -> Any:
    """Declare field metadata on an ``Entity`` (100% runtime-agnostic PIM)."""
    if default is not _UNSET and default_factory is not None:
        raise ValueError("Specify either default or default_factory, not both")
    return FieldSpec(
        primary_key=primary_key,
        default=default,
        default_factory=default_factory,
        nullable=nullable,
        index=index,
        masked=masked,
        rls_tag=rls_tag,
        description=description,
        auto_generate=auto_generate,
        id_prefix=id_prefix,
        choices=tuple(str(c) for c in choices),
        choice_labels=tuple((str(k), str(v)) for k, v in (choice_labels or {}).items()),
    )


# ---------------------------------------------------------------------------
# Annotation helpers (pure Python, zero ORM)
# ---------------------------------------------------------------------------
def _eval_annotation(raw: Any, ns: dict[str, Any]) -> Any:
    if not isinstance(raw, str):
        return raw
    try:
        return eval(raw, ns)  # noqa: S307 - resolving Python type annotations in module scope
    except Exception:
        m = re.fullmatch(r"\s*Ref\[\s*['\"]?([A-Za-z_][A-Za-z0-9_]*)['\"]?\s*\]\s*", raw)
        if m:
            return Annotated[str, _RefMeta(target=m.group(1))]
        return str


def _build_eval_namespace(module_name: str | None) -> dict[str, Any]:
    ns: dict[str, Any] = {
        "Any": Any,
        "Optional": typing.Optional,
        "Union": Union,
        "Literal": Literal,
        "Ref": Ref,
        "Value": Value,
        "ReadContext": ReadContext,
        "TxContext": TxContext,
        "Actor": Actor,
        "datetime": datetime,
        "date": date,
        "Decimal": Decimal,
    }
    mod = sys.modules.get(module_name or "")
    if mod is not None:
        ns.update(vars(mod))
    frame = inspect.currentframe()
    try:
        cur = frame.f_back if frame else None
        for _ in range(10):
            if cur is None:
                break
            for k, v in cur.f_locals.items():
                ns.setdefault(k, v)
            cur = cur.f_back
    finally:
        del frame
    return ns


def _is_classvar(tp: Any) -> bool:
    if isinstance(tp, str):
        return tp.strip().startswith("ClassVar")
    return get_origin(tp) is ClassVar


def _unwrap_optional(tp: Any) -> tuple[Any, bool]:
    origin = get_origin(tp)
    if origin in (Union, getattr(typing, "UnionType", type(int | str))):
        args = get_args(tp)
        non_none = [a for a in args if a is not type(None)]
        if len(non_none) == 1 and len(non_none) < len(args):
            return non_none[0], True
    return tp, False


def _extract_ref_target(tp: Any) -> tuple[Any, str | None]:
    if get_origin(tp) is Annotated:
        args = get_args(tp)
        base_tp = args[0]
        for meta in args[1:]:
            if isinstance(meta, _RefMeta):
                tgt = meta.target
                tgt_name = tgt.__name__ if isinstance(tgt, type) else str(tgt)
                return base_tp, tgt_name
        return base_tp, None
    return tp, None


def _find_concrete_parent(bases: tuple[type, ...]) -> type["Entity"] | None:
    for base in bases:
        for cls in base.__mro__:
            if cls is object:
                continue
            if getattr(cls, "__oo_concrete__", False):
                return cls  # type: ignore[return-value]
    return None


def _collect_abstract_fields(bases: tuple[type, ...]) -> dict[str, tuple[Any, FieldSpec]]:
    collected: dict[str, tuple[Any, FieldSpec]] = {}
    for base in reversed(bases):
        for cls in reversed(base.__mro__):
            if getattr(cls, "__oo_abstract_fields__", None):
                collected.update(cls.__oo_abstract_fields__)
    return collected


# ---------------------------------------------------------------------------
# Quadrant 1 (CNS · Symbolic): Entity
# ---------------------------------------------------------------------------
class _EntityMeta(type):
    """Compiles clean Python entity declarations into pure PIM metadata."""

    def __new__(mcs, name: str, bases: tuple[type, ...], namespace: dict[str, Any]) -> type:
        if name == "Entity" and not any(getattr(b, "__oo_base__", False) for b in bases):
            return super().__new__(mcs, name, bases, namespace)

        raw_annotations: dict[str, Any] = dict(namespace.get("__annotations__", {}))
        eval_ns = _build_eval_namespace(namespace.get("__module__"))
        is_abstract = bool(namespace.get("__abstract__", False))

        own_raw: dict[str, tuple[Any, FieldSpec]] = {}
        for attr_name, raw_tp in list(raw_annotations.items()):
            if attr_name.startswith("_") or _is_classvar(raw_tp):
                continue
            resolved_tp = _eval_annotation(raw_tp, eval_ns)
            raw_val = namespace.get(attr_name, _UNSET)
            if isinstance(raw_val, FieldSpec):
                fspec = raw_val
            elif callable(raw_val) or isinstance(raw_val, (property, classmethod, staticmethod)):
                continue
            else:
                fspec = FieldSpec(default=raw_val)
            own_raw[attr_name] = (resolved_tp, fspec)
            namespace.pop(attr_name, None)

        if is_abstract:
            merged_abstract = _collect_abstract_fields(bases)
            merged_abstract.update(own_raw)
            namespace["__oo_abstract_fields__"] = merged_abstract
            namespace["__oo_concrete__"] = False
            return super().__new__(mcs, name, bases, namespace)

        parent_entity = _find_concrete_parent(bases)
        if parent_entity is None:
            declared_raw = _collect_abstract_fields(bases)
            declared_raw.update(own_raw)
        else:
            declared_raw = own_raw

        all_fields: dict[str, FieldMeta] = {}
        masked: set[str] = set()
        indexed: set[str] = set()
        rls_fields: set[str] = set()
        refs: dict[str, str] = {}
        transitions: dict[str, tuple[str, ...]] = {}

        for base in reversed(bases):
            for cls in reversed(base.__mro__):
                if getattr(cls, "__oo_fields__", None):
                    all_fields.update(cls.__oo_fields__)
                masked.update(getattr(cls, "__oo_masked__", ()) or ())
                masked.update(getattr(cls, "__masked_fields__", ()) or ())
                indexed.update(getattr(cls, "__oo_indexed__", ()) or ())
                indexed.update(getattr(cls, "__indexed_fields__", ()) or ())
                rls_fields.update(getattr(cls, "__oo_rls__", ()) or ())
                rls_fields.update(getattr(cls, "__rls_fields__", ()) or ())
                refs.update(getattr(cls, "__oo_refs__", {}) or {})
                if getattr(cls, "__transitions__", None):
                    transitions = {k: tuple(v) for k, v in cls.__transitions__.items()}

        masked.update(namespace.get("__masked_fields__", ()) or ())
        indexed.update(namespace.get("__indexed_fields__", ()) or ())
        rls_fields.update(namespace.get("__rls_fields__", ()) or ())
        if "__transitions__" in namespace and namespace["__transitions__"] is not None:
            transitions = {k: tuple(v) for k, v in namespace["__transitions__"].items()}

        pk_name: str | None = namespace.get("__primary_key__")
        if parent_entity is not None:
            pk_name = parent_entity.__oo_pk__
        else:
            for fname, (_, fspec) in declared_raw.items():
                if fspec.primary_key:
                    pk_name = fname
                    break
            if pk_name is None and "id" in declared_raw:
                pk_name = "id"
            if pk_name is None:
                raise ValueError(
                    f"Entity {name!r} must declare a primary key via field(primary_key=True) or __primary_key__"
                )

        own_fields: dict[str, FieldMeta] = {}
        for fname, (resolved_tp, fspec) in declared_raw.items():
            inner_tp, is_opt = _unwrap_optional(resolved_tp)
            base_tp, ref_target = _extract_ref_target(inner_tp)
            is_pk = parent_entity is None and fname == pk_name
            nullable = (fspec.nullable or is_opt) and not is_pk
            if ref_target is not None:
                refs[fname] = ref_target
            if fspec.masked:
                masked.add(fname)
            if fspec.index:
                indexed.add(fname)
            if fspec.rls_tag:
                rls_fields.add(fname)
            fmeta = FieldMeta(
                name=fname,
                python_type=resolved_tp,
                base_type=base_tp,
                nullable=nullable,
                primary_key=is_pk,
                default=fspec.default,
                default_factory=fspec.default_factory,
                index=fname in indexed,
                masked=fname in masked,
                rls_tag=fname in rls_fields,
                ref_target=ref_target,
                description=fspec.description,
                auto_generate=bool(fspec.auto_generate and is_pk),
                id_prefix=fspec.id_prefix,
                choices=fspec.choices,
                choice_labels=dict(fspec.choice_labels),
            )
            own_fields[fname] = fmeta
            all_fields[fname] = fmeta

        overlap = sorted(masked & indexed)
        if overlap:
            raise SideChannelViolationError(
                f"Entity {name!r} cannot index masked fields {overlap} (anti-side-channel gate)",
                code="MASKED_FIELD_INDEXED",
            )

        if parent_entity is None:
            tablename = namespace.get("__tablename__") or _to_snake_case(name)
        elif own_fields:
            tablename = namespace.get("__tablename__") or _to_snake_case(name)
        else:
            tablename = parent_entity.__oo_tablename__

        namespace["__oo_concrete__"] = True
        namespace["__oo_pk__"] = pk_name
        namespace["__oo_tablename__"] = tablename
        namespace["__oo_fields__"] = dict(all_fields)
        namespace["__oo_own_fields__"] = dict(own_fields)
        namespace["__oo_masked__"] = frozenset(masked)
        namespace["__oo_indexed__"] = frozenset(indexed)
        namespace["__oo_rls__"] = frozenset(rls_fields)
        namespace["__oo_refs__"] = dict(refs)
        st_field_name = namespace.get(
            "__status_field__",
            getattr(parent_entity, "__oo_status_field__", "status"),
        )
        state_labels: dict[str, str] = {}
        if parent_entity is not None:
            state_labels.update(getattr(parent_entity, "__oo_state_labels__", {}))
        for _fm in all_fields.values():
            if _fm.choice_labels:
                state_labels.update(_fm.choice_labels)
        raw_st_labels = namespace.get("__state_labels__")
        if isinstance(raw_st_labels, Mapping):
            for _k, _v in raw_st_labels.items():
                state_labels[str(_k)] = str(_v)
        namespace["__oo_transitions__"] = transitions
        namespace["__oo_state_labels__"] = state_labels
        namespace["__oo_status_field__"] = st_field_name
        namespace["__oo_parent_entity__"] = parent_entity
        return super().__new__(mcs, name, bases, namespace)


class Entity(metaclass=_EntityMeta):
    """Pure PIM base class for symbolic domain entities (runtime-agnostic)."""

    __abstract__: ClassVar[bool] = True
    __oo_base__: ClassVar[bool] = True

    def __init__(self, **kwargs: Any) -> None:
        fields: dict[str, FieldMeta] = getattr(type(self), "__oo_fields__", {})
        for fname, fmeta in fields.items():
            if fname not in kwargs:
                if fmeta.default_factory is not None:
                    kwargs[fname] = fmeta.default_factory()
                elif fmeta.default is not _UNSET:
                    val_def = fmeta.default
                    kwargs[fname] = copy.deepcopy(val_def) if isinstance(val_def, (list, dict, set)) else val_def
                elif fmeta.nullable:
                    kwargs[fname] = None
        for k, v in kwargs.items():
            if k not in fields and not k.startswith("_"):
                raise TypeError(f"{k!r} is an invalid field for {type(self).__name__}")
            setattr(self, k, v)

    @classmethod
    def primary_key_name(cls) -> str:
        return cls.__oo_pk__

    def primary_key_value(self) -> Any:
        return getattr(self, type(self).__oo_pk__)

    def to_dict(self, *, mask: bool = False) -> dict[str, Any]:
        masked = type(self).__oo_masked__ if mask else frozenset()
        out: dict[str, Any] = {"_entity_type": type(self).__name__}
        for key in type(self).__oo_fields__:
            val = getattr(self, key, None)
            if key in masked:
                out[key] = "***"
            elif isinstance(val, Value):
                out[key] = val.model_dump(mode="json")
            elif isinstance(val, (datetime, date)):
                out[key] = val.isoformat()
            else:
                out[key] = val
        return out


# ---------------------------------------------------------------------------
# Action, SOP, Skill, Readonly & Invariant decorators
# ---------------------------------------------------------------------------
def _annotate_ref_schema(params_model: type[BaseModel], schema: dict[str, Any]) -> dict[str, Any]:
    props = schema.get("properties")
    if not isinstance(props, dict):
        return schema
    for fname, finfo in params_model.model_fields.items():
        if fname not in props or not isinstance(props[fname], dict):
            continue
        for meta in getattr(finfo, "metadata", ()) or ():
            if isinstance(meta, _RefMeta):
                tgt = meta.target.__name__ if isinstance(meta.target, type) else str(meta.target)
                props[fname]["x-oo-ref-entity"] = tgt
                break
    return schema


def _default_id_prefix(entity_name: str, pk_field: str) -> str:
    """Derive a clean short uppercase ID prefix (e.g. ticket_id -> 'T', RepairTicket -> 'RT')."""
    base = pk_field
    if base.endswith("_id") and len(base) > 3:
        base = base[:-3]
    elif base.endswith("_code") and len(base) > 5:
        base = base[:-5]
    parts = [p for p in re.split(r"[_\s]+", base) if p]
    if parts:
        return "".join(p[0].upper() for p in parts[:2])
    caps = re.findall(r"[A-Z]", entity_name)
    return "".join(caps[:2]) if caps else "ID"


@dataclass(frozen=True)
class ActionSpec:
    name: str
    fn: Callable[..., Any]
    entity_cls: type[Entity] | None
    method_name: str | None
    roles: tuple[str, ...]
    description: str
    params_model: type[BaseModel]
    tx_param_name: str | None
    injects_actor: bool
    service_cls: type["Service"] | None = None

    def json_schema(self) -> dict[str, Any]:
        return _annotate_ref_schema(self.params_model, self.params_model.model_json_schema())

    def to_mcp_tool(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.json_schema(),
        }


@dataclass(frozen=True)
class SopSpec:
    name: str
    role_name: str
    trigger: str
    instructions: str
    implements: str | None = None


TrustBoundary = Literal["organ", "counterparty"]


@dataclass(frozen=True)
class SkillSpec:
    name: str
    agent_name: str
    description: str
    input_modes: tuple[str, ...] = ("text",)
    output_modes: tuple[str, ...] = ("text",)
    readonly: bool = False


@dataclass(frozen=True)
class ServiceOperationSpec:
    name: str
    service_name: str
    readonly: bool
    description: str
    input_model: type[BaseModel]
    output_type: Any

    def input_schema(self) -> dict[str, Any]:
        return self.input_model.model_json_schema()

    def output_schema(self) -> dict[str, Any]:
        if self.output_type is Any or self.output_type is None:
            return {"type": "object"}
        try:
            return TypeAdapter(self.output_type).json_schema()
        except Exception:
            return {"type": "object"}


@dataclass(frozen=True)
class ServiceMethodSpec:
    """Compiled operation on an internal ``Service`` first-class actor."""

    name: str
    service_name: str
    fn: Callable[..., Any]
    readonly: bool
    roles: tuple[str, ...]
    description: str
    params_model: type[BaseModel]
    return_type: Any
    ctx_param_name: str | None
    injects_actor: bool
    public: bool = False
    is_webhook: bool = False
    idempotency_field: str | None = None

    @property
    def full_name(self) -> str:
        return f"{self.service_name}.{self.name}"

    def input_schema(self) -> dict[str, Any]:
        return _annotate_ref_schema(self.params_model, self.params_model.model_json_schema())

    def output_schema(self) -> dict[str, Any]:
        if self.return_type is Any or self.return_type is None:
            return {"type": "object"}
        try:
            return TypeAdapter(self.return_type).json_schema()
        except Exception:
            return {"type": "object"}

    def to_mcp_tool(self) -> dict[str, Any]:
        tool: dict[str, Any] = {
            "name": self.full_name,
            "description": self.description,
            "inputSchema": self.input_schema(),
        }
        if self.readonly:
            tool["readOnly"] = True
        return tool


@dataclass(frozen=True)
class InvariantSpec:
    name: str
    code: str
    fn: Callable[[TxContext], Any]
    description: str = ""


def action(
    fn: Callable[..., Any] | None = None,
    *,
    name: str | None = None,
    roles: Sequence[str] = (),
    description: str = "",
) -> Any:
    """Mark a method on an ``Entity`` or top-level function as a governed ``@action``."""

    def _decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        setattr(
            func,
            "__oo_action_meta__",
            {
                "name": name,
                "roles": tuple(roles),
                "description": description or inspect.getdoc(func) or func.__name__,
            },
        )
        return func

    return _decorator(fn) if fn is not None else _decorator


def sop(
    fn: Callable[..., Any] | None = None,
    *,
    trigger: str = "",
    implements: str | None = None,
) -> Any:
    """Mark a method on an internal ``Role`` as a natural-language SOP."""

    def _decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        setattr(
            func,
            "__oo_sop_meta__",
            {
                "name": func.__name__,
                "trigger": trigger,
                "instructions": inspect.cleandoc(inspect.getdoc(func) or ""),
                "implements": implements,
            },
        )
        return func

    return _decorator(fn) if fn is not None else _decorator


def op(
    fn: Callable[..., Any] | None = None,
    *,
    readonly: bool = False,
    roles: Sequence[str] = (),
    description: str = "",
) -> Any:
    """Declare a deterministic operation on a ``Service`` or ``ServiceInterface``."""

    def _decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        is_ro = bool(readonly or getattr(func, "__oo_readonly__", False))
        setattr(
            func,
            "__oo_op_meta__",
            {
                "readonly": is_ro,
                "roles": tuple(roles),
                "description": description,
            },
        )
        if is_ro:
            setattr(func, "__oo_readonly__", True)
        return func

    return _decorator(fn) if fn is not None else _decorator


def webhook(
    fn: Callable[..., Any] | None = None,
    *,
    idempotency_field: str | None = None,
    roles: Sequence[str] = (),
    description: str = "",
) -> Any:
    """Declare an OpenAPI 3.1 inbound ``@webhook`` callback handler on a public ``Service``."""

    def _decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        if getattr(func, "__oo_readonly__", False):
            raise GovernanceViolationError(
                f"Webhook {func.__name__!r} cannot be @readonly",
                code="WEBHOOK_CANNOT_BE_READONLY",
            )
        setattr(
            func,
            "__oo_webhook_meta__",
            {
                "idempotency_field": idempotency_field,
                "roles": tuple(roles),
                "description": description,
            },
        )
        setattr(
            func,
            "__oo_op_meta__",
            {
                "readonly": False,
                "roles": tuple(roles),
                "description": description,
                "is_webhook": True,
                "idempotency_field": idempotency_field,
            },
        )
        return func

    return _decorator(fn) if fn is not None else _decorator


def skill(
    fn: Callable[..., Any] | None = None,
    *,
    readonly: bool = False,
    input_modes: Sequence[str] = ("text",),
    output_modes: Sequence[str] = ("text",),
) -> Any:
    """Declare an autonomous capability skill on an ``AgentInterface`` (A2A Agent Card)."""

    def _decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        is_ro = bool(readonly or getattr(func, "__oo_readonly__", False))
        setattr(
            func,
            "__oo_skill_meta__",
            {
                "name": func.__name__,
                "description": inspect.cleandoc(inspect.getdoc(func) or func.__name__),
                "input_modes": tuple(input_modes),
                "output_modes": tuple(output_modes),
                "readonly": is_ro,
            },
        )
        if is_ro:
            setattr(func, "__oo_readonly__", True)
        return func

    return _decorator(fn) if fn is not None else _decorator


def webhook(
    fn: Callable[..., Any] | None = None,
    *,
    idempotency_field: str | None = None,
    roles: Sequence[str] = (),
    description: str = "",
) -> Any:
    """Declare an OpenAPI 3.1 inbound ``@webhook`` callback handler on a public ``Service``."""

    def _decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        if getattr(func, "__oo_readonly__", False):
            raise GovernanceViolationError(
                f"Webhook {func.__name__!r} cannot be @readonly",
                code="WEBHOOK_CANNOT_BE_READONLY",
            )
        setattr(
            func,
            "__oo_webhook_meta__",
            {
                "idempotency_field": idempotency_field,
                "roles": tuple(roles),
                "description": description,
            },
        )
        setattr(
            func,
            "__oo_op_meta__",
            {
                "readonly": False,
                "roles": tuple(roles),
                "description": description,
                "is_webhook": True,
                "idempotency_field": idempotency_field,
            },
        )
        return func

    return _decorator(fn) if fn is not None else _decorator


def readonly(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Mark a ``Service`` / ``ServiceInterface`` op or ``AgentInterface`` skill as pure read-only.

    Shorthand equivalent to ``@op(readonly=True)`` or ``@skill(readonly=True)``.
    """
    setattr(fn, "__oo_readonly__", True)
    op_meta = getattr(fn, "__oo_op_meta__", None)
    if isinstance(op_meta, dict):
        op_meta["readonly"] = True
    else:
        setattr(
            fn,
            "__oo_op_meta__",
            {
                "readonly": True,
                "roles": (),
                "description": "",
            },
        )
    skill_meta = getattr(fn, "__oo_skill_meta__", None)
    if isinstance(skill_meta, dict):
        skill_meta["readonly"] = True
    return fn


def _contains_entity_or_ref(
    tp: Any,
    known_entities: Mapping[str, type[Entity]] | None = None,
    *,
    _seen: set[int] | None = None,
) -> bool:
    """Recursively check whether a type annotation (including nested Value/BaseModel fields) exposes an internal Entity or Ref[T]."""
    if tp is None or tp is Any:
        return False
    if isinstance(tp, str):
        if re.search(r"\bRef\s*\[", tp):
            return True
        if known_entities:
            for ename in known_entities:
                if re.search(rf"\b{re.escape(ename)}\b", tp):
                    return True
        return False
    if get_origin(tp) is Annotated:
        args = get_args(tp)
        for meta in args[1:]:
            if isinstance(meta, _RefMeta):
                return True
        return _contains_entity_or_ref(args[0], known_entities, _seen=_seen)
    if isinstance(tp, type):
        try:
            if issubclass(tp, Entity):
                return True
        except TypeError:
            pass
        # Recursively inspect nested BaseModel / Value fields so Ref[T] or Entity cannot hide inside a Value!
        try:
            if issubclass(tp, BaseModel) and tp is not BaseModel:
                seen = _seen if _seen is not None else set()
                if id(tp) in seen:
                    return False
                seen.add(id(tp))
                for _fn, finfo in tp.model_fields.items():
                    for meta in getattr(finfo, "metadata", ()) or ():
                        if isinstance(meta, _RefMeta):
                            return True
                    if _contains_entity_or_ref(finfo.annotation, known_entities, _seen=seen):
                        return True
        except TypeError:
            pass
    args = get_args(tp)
    if args:
        return any(_contains_entity_or_ref(a, known_entities, _seen=_seen) for a in args)
    return False


def _compile_params_model(
    func: Callable[..., Any],
    *,
    model_name: str,
    skip_self: bool,
    inject_pk: tuple[str, Any] | None = None,
    skip_tx_and_actor: bool = False,
    skip_ctx_and_actor: bool = False,
    extra_ns: Mapping[str, Any] | None = None,
) -> tuple[type[BaseModel], str | None, bool, dict[str, Any]]:
    sig = inspect.signature(func)
    eval_ns = _build_eval_namespace(getattr(func, "__module__", None))
    if extra_ns:
        eval_ns.update(extra_ns)
    param_fields: dict[str, tuple[Any, Any]] = {}
    raw_evaluated_params: dict[str, Any] = {}
    ctx_param_name: str | None = None
    injects_actor = False

    if inject_pk is not None:
        param_fields[inject_pk[0]] = (inject_pk[1], ...)

    for idx, (pname, param) in enumerate(sig.parameters.items()):
        if skip_self and idx == 0 and pname == "self":
            continue
        if skip_tx_and_actor and pname in ("tx", "world"):
            ctx_param_name = pname
            continue
        if skip_ctx_and_actor and (
            pname in ("tx", "rx", "ctx", "world", "read")
            or (isinstance(param.annotation, str) and ("ReadContext" in param.annotation or "TxContext" in param.annotation))
            or param.annotation in (ReadContext, TxContext)
        ):
            ctx_param_name = pname
            continue
        if (skip_tx_and_actor or skip_ctx_and_actor) and pname == "actor":
            injects_actor = True
            continue
        if param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
            continue
        raw_ann = param.annotation
        field_meta_kwargs: dict[str, Any] = {}
        if raw_ann is inspect.Parameter.empty:
            ann: Any = Any
            raw_evaluated_params[pname] = Any
        else:
            evaluated = _eval_annotation(raw_ann, eval_ns)
            raw_evaluated_params[pname] = evaluated
            ann_inner, is_opt = _unwrap_optional(evaluated)
            # Preserve Annotated[..., pydantic.Field(title=..., description=...)] / openontology.field(...)
            if get_origin(ann_inner) is Annotated:
                ann_args = get_args(ann_inner)
                for meta_item in ann_args[1:]:
                    if isinstance(meta_item, FieldSpec):
                        if meta_item.description:
                            field_meta_kwargs.setdefault("description", meta_item.description)
                    else:
                        t_val = getattr(meta_item, "title", None)
                        d_val = getattr(meta_item, "description", None)
                        if t_val:
                            field_meta_kwargs.setdefault("title", str(t_val))
                        if d_val:
                            field_meta_kwargs.setdefault("description", str(d_val))
                ann_inner = ann_args[0]
            ann_base, _ = _extract_ref_target(ann_inner)
            ann = (ann_base | None) if is_opt else ann_base
        default_val = ... if param.default is inspect.Parameter.empty else param.default
        if field_meta_kwargs:
            from pydantic import Field as _PydanticField

            if default_val is ...:
                param_fields[pname] = (ann, _PydanticField(**field_meta_kwargs))
            else:
                param_fields[pname] = (ann, _PydanticField(default=default_val, **field_meta_kwargs))
        else:
            param_fields[pname] = (ann, default_val)

    safe_name = re.sub(r"[^A-Za-z0-9_]", "_", model_name)
    return create_model(safe_name, **param_fields), ctx_param_name, injects_actor, raw_evaluated_params  # type: ignore[call-overload]


def _compile_action_spec(
    func: Callable[..., Any],
    *,
    entity_cls: type[Entity] | None = None,
    method_name: str | None = None,
    name_override: str | None = None,
    roles: Sequence[str] = (),
    description: str = "",
) -> ActionSpec:
    meta = getattr(func, "__oo_action_meta__", {}) or {}
    eff_roles = tuple(roles) if roles else tuple(meta.get("roles", ()))
    eff_desc = description or meta.get("description") or inspect.getdoc(func) or func.__name__

    if name_override:
        eff_name = name_override
    elif meta.get("name"):
        eff_name = str(meta["name"])
    elif entity_cls is not None and method_name is not None:
        eff_name = f"{entity_cls.__name__}.{method_name}"
    else:
        eff_name = func.__name__

    pk_info = None
    if entity_cls is not None:
        pk_name = entity_cls.primary_key_name()
        pk_info = (pk_name, entity_cls.__oo_fields__[pk_name].base_type)

    params_model, tx_param_name, injects_actor, _ = _compile_params_model(
        func,
        model_name=f"{eff_name}_Params",
        skip_self=(entity_cls is not None),
        inject_pk=pk_info,
        skip_tx_and_actor=True,
    )
    return ActionSpec(
        name=eff_name,
        fn=func,
        entity_cls=entity_cls,
        method_name=method_name,
        roles=eff_roles,
        description=eff_desc,
        params_model=params_model,
        tx_param_name=tx_param_name,
        injects_actor=injects_actor,
    )


# ---------------------------------------------------------------------------
# Weak-coupling Symbolic Actor: Service (implements ServiceInterface)
# ---------------------------------------------------------------------------
def _schema_to_query_parameters(schema: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Convert an object JSON Schema into OpenAPI 3.1 ``in: query`` parameter specs for HTTP GET."""
    props = schema.get("properties") if isinstance(schema, Mapping) else {}
    required = set(schema.get("required") or []) if isinstance(schema, Mapping) else set()
    params: list[dict[str, Any]] = []
    if isinstance(props, Mapping):
        for pname, pschema in props.items():
            entry: dict[str, Any] = {
                "name": str(pname),
                "in": "query",
                "required": str(pname) in required,
                "schema": dict(pschema) if isinstance(pschema, Mapping) else {"type": "string"},
            }
            if isinstance(pschema, Mapping) and pschema.get("description"):
                entry["description"] = str(pschema["description"])
            params.append(entry)
    return params


@dataclass(frozen=True)
class ServiceSpec:
    """First-class deterministic symbolic actor inside an ``Ontology``."""

    name: str
    cls: type["Service"]
    description: str
    public: bool
    implements: tuple[str, ...]
    operations: dict[str, ServiceMethodSpec]

    def to_openapi(self, *, service_name: str | None = None) -> dict[str, Any]:
        """Project a public ``Service``'s public contract operations into an OpenAPI 3.1 document."""
        eff_name = service_name or self.name
        paths: dict[str, Any] = {}
        webhooks: dict[str, Any] = {}
        for op_name, op_spec in self.operations.items():
            if self.public and not op_spec.public:
                continue
            method = "get" if op_spec.readonly else "post"
            in_schema = op_spec.input_schema()
            op_obj: dict[str, Any] = {
                "operationId": f"{eff_name}.{op_name}",
                "summary": op_spec.description,
                "x-readonly": op_spec.readonly,
            }
            if op_spec.is_webhook and op_spec.idempotency_field:
                op_obj["x-idempotency-field"] = op_spec.idempotency_field
            if op_spec.readonly:
                op_obj["parameters"] = _schema_to_query_parameters(in_schema)
            else:
                op_obj["requestBody"] = {
                    "required": True,
                    "content": {"application/json": {"schema": in_schema}},
                }
            op_obj["responses"] = {
                "200": {
                    "description": "OK",
                    "content": {"application/json": {"schema": op_spec.output_schema()}},
                }
            }
            if op_spec.is_webhook:
                webhooks[op_name] = {"post": op_obj}
            else:
                paths[f"/{eff_name}/{op_name}"] = {method: op_obj}
        doc: dict[str, Any] = {
            "openapi": "3.1.0",
            "info": {"title": eff_name, "version": "1.0.0", "description": self.description},
            "paths": paths,
        }
        if webhooks:
            doc["webhooks"] = webhooks
        return doc


class Service:
    """First-class deterministic symbolic actor (RFC-0002).

    * ``public = False`` (default): private internal service for cross-entity orchestration
      and read-only derived calculations.
    * ``public = True`` or inheriting a ``ServiceInterface``: exposed outward as a
      ``ServiceInterface`` (Gate 6 forbids leaking internal ``Entity`` / ``Ref[T]`` types).
    """

    public: ClassVar[bool] = False

    @classmethod
    def compile_spec(cls, *, known_entities: Mapping[str, type[Entity]] | None = None) -> ServiceSpec:
        # Discover any explicitly implemented ServiceInterface base contracts
        contract_bases: list[type[ServiceInterface]] = []
        for base in cls.__mro__:
            if base in (object, Service, ServiceInterface):
                continue
            if issubclass(base, ServiceInterface) and not issubclass(base, Service):
                contract_bases.append(base)

        implements_names = tuple(dict.fromkeys(b.__name__ for b in contract_bases))
        explicit_public = cls.__dict__.get("public", None)
        if contract_bases and explicit_public is False:
            raise GovernanceViolationError(
                f"Service {cls.__name__!r} implements {implements_names} and cannot declare public=False",
                code="CONTRACT_IMPL_MUST_BE_PUBLIC",
            )
        is_public = bool(contract_bases) or bool(getattr(cls, "public", False))

        eval_ns = _build_eval_namespace(cls.__module__)
        if known_entities:
            eval_ns.update(known_entities)

        # Collect operations defined on Service subclasses (excluding abstract stubs on ServiceInterface)
        ops: dict[str, ServiceMethodSpec] = {}
        op_raw_params: dict[str, dict[str, Any]] = {}
        op_raw_returns: dict[str, Any] = {}

        for base in cls.__mro__:
            if base in (object, Service) or not issubclass(base, Service):
                continue
            for attr_name, raw_val in base.__dict__.items():
                if attr_name.startswith("_") or attr_name in ops:
                    continue
                if not inspect.isfunction(raw_val):
                    continue
                op_meta = getattr(raw_val, "__oo_op_meta__", None)
                wh_meta = getattr(raw_val, "__oo_webhook_meta__", None)
                is_ro_flag = bool(getattr(raw_val, "__oo_readonly__", False))
                if op_meta is None and wh_meta is None and not is_ro_flag:
                    continue
                op_meta = dict(op_meta or {})
                is_wh = bool(wh_meta is not None or op_meta.get("is_webhook", False))
                is_ro = bool(op_meta.get("readonly", False) or is_ro_flag)
                if is_wh and is_ro:
                    raise GovernanceViolationError(
                        f"Webhook {cls.__name__}.{attr_name} cannot be @readonly",
                        code="WEBHOOK_CANNOT_BE_READONLY",
                    )
                idem_field = (
                    (wh_meta or {}).get("idempotency_field")
                    or op_meta.get("idempotency_field")
                    or None
                )
                roles = tuple(op_meta.get("roles", ()))
                desc = op_meta.get("description") or inspect.cleandoc(inspect.getdoc(raw_val) or attr_name)
                in_model, ctx_param, inj_actor, raw_p_map = _compile_params_model(
                    raw_val,
                    model_name=f"{cls.__name__}_{attr_name}_Params",
                    skip_self=True,
                    skip_ctx_and_actor=True,
                    extra_ns=known_entities,
                )
                if idem_field and idem_field not in in_model.model_fields:
                    raise GovernanceViolationError(
                        f"Webhook {cls.__name__}.{attr_name} declares idempotency_field={idem_field!r} "
                        f"which is not among its parameters {sorted(in_model.model_fields)}",
                        code="INVALID_WEBHOOK_IDEMPOTENCY_FIELD",
                    )
                ret_ann = inspect.signature(raw_val).return_annotation
                out_type = Any if ret_ann is inspect.Signature.empty else _eval_annotation(ret_ann, eval_ns)
                ops[attr_name] = ServiceMethodSpec(
                    name=attr_name,
                    service_name=cls.__name__,
                    fn=raw_val,
                    readonly=is_ro,
                    roles=roles,
                    description=desc,
                    params_model=in_model,
                    return_type=out_type,
                    ctx_param_name=ctx_param,
                    injects_actor=inj_actor,
                    public=is_wh,
                    is_webhook=is_wh,
                    idempotency_field=idem_field,
                )
                op_raw_params[attr_name] = raw_p_map
                op_raw_returns[attr_name] = out_type

        has_webhooks = any(ospec.is_webhook for ospec in ops.values())
        if has_webhooks and explicit_public is False:
            raise GovernanceViolationError(
                f"Service {cls.__name__!r} declares @webhook handlers and cannot set public=False",
                code="CONTRACT_IMPL_MUST_BE_PUBLIC",
            )
        is_public = is_public or has_webhooks

        # Gate 6: Verify explicit ServiceInterface contract realization completeness & signature alignment
        contract_op_names: set[str] = set()
        for cbase in contract_bases:
            cspec = cbase.compile_spec()
            for cop_name, cop in cspec.operations.items():
                contract_op_names.add(cop_name)
                impl_op = ops.get(cop_name)
                if impl_op is None:
                    raise GovernanceViolationError(
                        f"Service {cls.__name__!r} implements {cbase.__name__!r} but is missing @op {cop_name!r}",
                        code="INCOMPLETE_SERVICE_IMPLEMENTATION",
                    )
                if impl_op.readonly != cop.readonly:
                    raise GovernanceViolationError(
                        f"Service {cls.__name__}.{cop_name} readonly={impl_op.readonly} mismatches "
                        f"contract {cbase.__name__}.{cop_name} readonly={cop.readonly}",
                        code="CONTRACT_SIGNATURE_MISMATCH",
                    )
                impl_params = set(impl_op.params_model.model_fields.keys())
                contract_params = set(cop.input_model.model_fields.keys())
                if impl_params != contract_params:
                    raise GovernanceViolationError(
                        f"Service {cls.__name__}.{cop_name} params {sorted(impl_params)} mismatch "
                        f"contract {cbase.__name__}.{cop_name} params {sorted(contract_params)}",
                        code="CONTRACT_SIGNATURE_MISMATCH",
                    )

        # Mark op-level public visibility:
        # When a Service implements ServiceInterface contract(s), ONLY operations declared on
        # those contracts are externally exposed (`public=True`). Private internal @ops on the
        # same Service remain strictly internal (`public=False`) and cannot leak to OpenAPI/Gateway.
        if is_public:
            updated_ops: dict[str, ServiceMethodSpec] = {}
            for op_name, ospec in ops.items():
                op_is_pub = (
                    (op_name in contract_op_names or ospec.is_webhook)
                    if contract_bases
                    else True
                )
                updated_ops[op_name] = ServiceMethodSpec(
                    name=ospec.name,
                    service_name=ospec.service_name,
                    fn=ospec.fn,
                    readonly=ospec.readonly,
                    roles=ospec.roles,
                    description=ospec.description,
                    params_model=ospec.params_model,
                    return_type=ospec.return_type,
                    ctx_param_name=ospec.ctx_param_name,
                    injects_actor=ospec.injects_actor,
                    public=op_is_pub,
                    is_webhook=ospec.is_webhook,
                    idempotency_field=ospec.idempotency_field,
                )
            ops = updated_ops

        # Gate 6: Public operations cannot expose internal Entity or Ref[T] in params or return types
        if is_public:
            for op_name, ospec in ops.items():
                if not ospec.public:
                    continue
                for pname, ptype in op_raw_params[op_name].items():
                    if _contains_entity_or_ref(ptype, known_entities):
                        raise GovernanceViolationError(
                            f"Public Service {cls.__name__}.{op_name} parameter {pname!r} leaks internal Entity/Ref",
                            code="PUBLIC_SERVICE_ENTITY_LEAK",
                        )
                if _contains_entity_or_ref(op_raw_returns[op_name], known_entities):
                    raise GovernanceViolationError(
                        f"Public Service {cls.__name__}.{op_name} return type leaks internal Entity/Ref",
                        code="PUBLIC_SERVICE_ENTITY_LEAK",
                    )

        return ServiceSpec(
            name=cls.__name__,
            cls=cls,
            description=inspect.cleandoc(inspect.getdoc(cls) or cls.__name__),
            public=is_public,
            implements=implements_names,
            operations=ops,
        )


# ---------------------------------------------------------------------------
# Weak-coupling Connectionist Actor: Role (implements AgentInterface)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class RoleSpec:
    """Internal connectionist organizational Role (ontology-aware, operates via OSDK)."""

    name: str
    cls: type["Role"]
    description: str
    allowed_actions: tuple[str, ...]
    can_delegate_to: tuple[str, ...]
    sops: tuple[SopSpec, ...]
    public: bool = False
    implements: tuple[str, ...] = ()
    protocol: str = "a2a/v1"
    skill_bindings: dict[str, str] = None  # type: ignore[assignment]
    contract_skills: tuple[SkillSpec, ...] = ()

    def __post_init__(self) -> None:
        if self.skill_bindings is None:
            object.__setattr__(self, "skill_bindings", {})

    def to_agent_card(
        self,
        *,
        role_name: str | None = None,
        actions: Mapping[str, ActionSpec] | None = None,
    ) -> dict[str, Any]:
        """Project a public ``Role`` into an A2A Agent Card (ontologyAware=False, zero trust)."""
        eff_name = role_name or self.name
        if self.contract_skills:
            skills_payload = [
                {
                    "id": f"{eff_name}.{sk.name}",
                    "name": sk.name,
                    "description": sk.description,
                    "readOnly": sk.readonly,
                    "inputModes": list(sk.input_modes),
                    "outputModes": list(sk.output_modes),
                }
                for sk in self.contract_skills
            ]
        else:
            skills_payload = [
                {
                    "id": f"{eff_name}.{s.name}",
                    "name": s.trigger or s.name,
                    "description": s.instructions or s.trigger or s.name,
                    "readOnly": False,
                    "inputModes": ["application/json", "text"],
                    "outputModes": ["application/json", "text"],
                }
                for s in self.sops
            ]
            if actions:
                for act_name in self.allowed_actions:
                    aspec = actions.get(act_name)
                    if aspec is None:
                        continue
                    skills_payload.append(
                        {
                            "id": f"{eff_name}.{aspec.name}",
                            "name": aspec.name,
                            "description": aspec.description or aspec.name,
                            "readOnly": False,
                            "inputModes": ["application/json", "text"],
                            "outputModes": ["application/json", "text"],
                            "inputSchema": aspec.json_schema(),
                        }
                    )
        return {
            "name": eff_name,
            "description": self.description,
            "protocol": self.protocol,
            "ontologyAware": False,
            "skills": skills_payload,
        }


class Role:
    """Internal connectionist Role inside the brain (operates strictly via OSDK; never touches physical IO)."""

    public: ClassVar[bool] = False
    __inherit_permissions__: ClassVar[bool] = True
    allowed_actions: ClassVar[tuple[Any, ...]] = ()
    can_delegate_to: ClassVar[tuple[Any, ...]] = ()

    @classmethod
    def _resolve_action_names(cls, items: Sequence[Any]) -> list[str]:
        out: list[str] = []
        for item in items or ():
            if isinstance(item, str):
                out.append(item)
            elif callable(item):
                meta = getattr(item, "__oo_action_meta__", {}) or {}
                if meta.get("name"):
                    out.append(str(meta["name"]))
                else:
                    qual = getattr(item, "__qualname__", item.__name__)
                    out.append(qual.split("<locals>.")[-1])
        return out

    @classmethod
    def _resolve_delegate_names(cls, items: Sequence[Any]) -> list[str]:
        return [tgt.__name__ if isinstance(tgt, type) else str(tgt) for tgt in (items or ())]

    @classmethod
    def compile_spec(cls) -> RoleSpec:
        # Discover any explicitly implemented AgentInterface contracts
        contract_bases: list[type[AgentInterface]] = []
        for base in cls.__mro__:
            if base in (object, Role, AgentInterface):
                continue
            if issubclass(base, AgentInterface) and not issubclass(base, Role):
                contract_bases.append(base)

        implements_names = tuple(dict.fromkeys(b.__name__ for b in contract_bases))
        explicit_public = cls.__dict__.get("public", None)
        if contract_bases and explicit_public is False:
            raise GovernanceViolationError(
                f"Role {cls.__name__!r} implements {implements_names} and cannot declare public=False",
                code="CONTRACT_IMPL_MUST_BE_PUBLIC",
            )
        is_public = bool(contract_bases) or bool(getattr(cls, "public", False))

        inherit_perms = bool(cls.__dict__.get("__inherit_permissions__", True))
        resolved_actions: list[str] = []
        delegates: list[str] = []

        if inherit_perms:
            visited: set[type] = set()

            def _collect_branch(curr: type) -> None:
                if curr in visited or curr in (object, Role) or not issubclass(curr, Role):
                    return
                visited.add(curr)
                if curr.__dict__.get("__inherit_permissions__", True) is not False:
                    for parent in curr.__bases__:
                        _collect_branch(parent)
                if "allowed_actions" in curr.__dict__:
                    resolved_actions.extend(cls._resolve_action_names(curr.__dict__["allowed_actions"]))
                if "can_delegate_to" in curr.__dict__:
                    delegates.extend(cls._resolve_delegate_names(curr.__dict__["can_delegate_to"]))

            _collect_branch(cls)
        else:
            resolved_actions.extend(cls._resolve_action_names(cls.__dict__.get("allowed_actions", ())))
            delegates.extend(cls._resolve_delegate_names(cls.__dict__.get("can_delegate_to", ())))

        sops: list[SopSpec] = []
        seen: set[str] = set()
        for base in cls.__mro__:
            if base in (object, Role) or not issubclass(base, Role):
                continue
            for attr_name, val in base.__dict__.items():
                meta = getattr(val, "__oo_sop_meta__", None)
                if meta and attr_name not in seen:
                    seen.add(attr_name)
                    sops.append(
                        SopSpec(
                            name=meta["name"],
                            role_name=cls.__name__,
                            trigger=meta["trigger"],
                            instructions=meta["instructions"],
                            implements=meta.get("implements"),
                        )
                    )

        # Gate 6: Verify explicit AgentInterface contract realization completeness
        skill_bindings: dict[str, str] = {}
        contract_skills: list[SkillSpec] = []
        protocol = "a2a/v1"
        if contract_bases:
            protocol = str(getattr(contract_bases[0], "protocol", "a2a/v1"))
            sop_by_impl = {s.implements: s.name for s in sops if s.implements}
            sop_by_name = {s.name: s.name for s in sops}
            seen_sk: set[str] = set()
            for cbase in contract_bases:
                cspec = cbase.compile_spec(require_trust=False)
                for sk in cspec.skills:
                    if sk.name in seen_sk:
                        continue
                    seen_sk.add(sk.name)
                    matched_sop = sop_by_impl.get(sk.name) or sop_by_name.get(sk.name)
                    if matched_sop is None:
                        raise GovernanceViolationError(
                            f"Role {cls.__name__!r} implements {cbase.__name__!r} but has no @sop matching skill {sk.name!r}",
                            code="INCOMPLETE_AGENT_IMPLEMENTATION",
                        )
                    skill_bindings[sk.name] = matched_sop
                    contract_skills.append(sk)

        return RoleSpec(
            name=cls.__name__,
            cls=cls,
            description=inspect.cleandoc(inspect.getdoc(cls) or cls.__name__),
            allowed_actions=tuple(dict.fromkeys(resolved_actions)),
            can_delegate_to=tuple(dict.fromkeys(delegates)),
            sops=tuple(sops),
            public=is_public,
            implements=implements_names,
            protocol=protocol,
            skill_bindings=skill_bindings,
            contract_skills=tuple(contract_skills),
        )


# ---------------------------------------------------------------------------
# Weak-coupling Symbolic Contract: ServiceInterface (OpenAPI 3.1)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ServiceInterfaceSpec:
    """Direction-agnostic deterministic service contract (OpenAPI 3.1)."""

    name: str
    cls: type["ServiceInterface"]
    description: str
    operations: dict[str, ServiceOperationSpec]

    def to_openapi(self, *, service_name: str | None = None) -> dict[str, Any]:
        """Export this symbolic interface as an OpenAPI 3.1 document."""
        eff_name = service_name or self.name
        paths: dict[str, Any] = {}
        for op_name, op_spec in self.operations.items():
            method = "get" if op_spec.readonly else "post"
            in_schema = op_spec.input_schema()
            op_obj: dict[str, Any] = {
                "operationId": f"{eff_name}.{op_name}",
                "summary": op_spec.description,
                "x-readonly": op_spec.readonly,
            }
            if op_spec.readonly:
                op_obj["parameters"] = _schema_to_query_parameters(in_schema)
            else:
                op_obj["requestBody"] = {
                    "required": True,
                    "content": {"application/json": {"schema": in_schema}},
                }
            op_obj["responses"] = {
                "200": {
                    "description": "OK",
                    "content": {"application/json": {"schema": op_spec.output_schema()}},
                }
            }
            paths[f"/{eff_name}/{op_name}"] = {method: op_obj}
        return {
            "openapi": "3.1.0",
            "info": {"title": eff_name, "version": "1.0.0", "description": self.description},
            "paths": paths,
        }


class ServiceInterface:
    """Symbolic boundary contract (OpenAPI 3.1 paradigm; direction-agnostic)."""

    @classmethod
    def compile_spec(cls) -> ServiceInterfaceSpec:
        eval_ns = _build_eval_namespace(cls.__module__)
        ops: dict[str, ServiceOperationSpec] = {}
        for base in cls.__mro__:
            if base in (object, ServiceInterface):
                continue
            for attr_name, raw_val in base.__dict__.items():
                if attr_name.startswith("_") or attr_name in ops:
                    continue
                if not inspect.isfunction(raw_val):
                    continue
                op_meta = getattr(raw_val, "__oo_op_meta__", None) or {}
                is_ro = bool(op_meta.get("readonly", False) or getattr(raw_val, "__oo_readonly__", False))
                in_model, _, _, _ = _compile_params_model(
                    raw_val,
                    model_name=f"{cls.__name__}_{attr_name}_Input",
                    skip_self=True,
                )
                ret_ann = inspect.signature(raw_val).return_annotation
                out_type = Any if ret_ann is inspect.Signature.empty else _eval_annotation(ret_ann, eval_ns)
                desc = op_meta.get("description") or inspect.cleandoc(inspect.getdoc(raw_val) or attr_name)
                ops[attr_name] = ServiceOperationSpec(
                    name=attr_name,
                    service_name=cls.__name__,
                    readonly=is_ro,
                    description=desc,
                    input_model=in_model,
                    output_type=out_type,
                )
        return ServiceInterfaceSpec(
            name=cls.__name__,
            cls=cls,
            description=inspect.cleandoc(inspect.getdoc(cls) or cls.__name__),
            operations=ops,
        )


# ---------------------------------------------------------------------------
# Weak-coupling Connectionist Contract: AgentInterface (A2A Card)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class AgentInterfaceSpec:
    """Direction- and trust-agnostic autonomous agent contract (A2A Agent Card).

    When referenced via ``onto.use(..., trust=...)``, trust (``organ`` vs ``counterparty``)
    lives on the collaboration edge.
    """

    name: str
    cls: type["AgentInterface"]
    trust: TrustBoundary | None
    protocol: str
    description: str
    skills: tuple[SkillSpec, ...]

    def with_trust(self, trust: TrustBoundary | None, *, name: str | None = None) -> "AgentInterfaceSpec":
        return AgentInterfaceSpec(
            name=name or self.name,
            cls=self.cls,
            trust=trust,
            protocol=self.protocol,
            description=self.description,
            skills=self.skills,
        )

    def to_agent_card(
        self,
        *,
        agent_name: str | None = None,
        trust: str | None = None,
        include_trust: bool = True,
    ) -> dict[str, Any]:
        """Export this connectionist interface as an A2A-style Agent Card."""
        eff_name = agent_name or self.name
        eff_trust = trust if trust is not None else self.trust
        card: dict[str, Any] = {
            "name": eff_name,
            "description": self.description,
            "protocol": self.protocol,
            "ontologyAware": False,
            "skills": [
                {
                    "id": f"{eff_name}.{sk.name}",
                    "name": sk.name,
                    "description": sk.description,
                    "readOnly": sk.readonly,
                    "inputModes": list(sk.input_modes),
                    "outputModes": list(sk.output_modes),
                }
                for sk in self.skills
            ],
        }
        if include_trust and eff_trust is not None:
            card["trust"] = eff_trust
        return card


class AgentInterface:
    """Connectionist boundary contract (A2A Agent Card paradigm; direction- & trust-agnostic).

    Trust (``organ`` vs ``counterparty``) belongs on the ``onto.use(..., trust=...)`` edge.
    Legacy v2 subclasses setting class-level ``trust`` remain supported for backward compatibility.
    """

    trust: ClassVar[str] = ""
    protocol: ClassVar[str] = "a2a/v1"

    @classmethod
    def compile_spec(cls, *, require_trust: bool = False) -> AgentInterfaceSpec:
        trust_val = str(getattr(cls, "trust", "") or "").strip()
        resolved_trust: TrustBoundary | None = None
        if trust_val:
            if trust_val not in ("organ", "counterparty"):
                raise ValueError(
                    f"AgentInterface {cls.__name__!r} trust must be 'organ' or 'counterparty', got {trust_val!r}"
                )
            resolved_trust = trust_val  # type: ignore[assignment]
        elif require_trust:
            raise ValueError(
                f"AgentInterface {cls.__name__!r} MUST explicitly declare trust='organ' or trust='counterparty'"
            )

        skills: list[SkillSpec] = []
        seen: set[str] = set()
        for base in cls.__mro__:
            if base in (object, AgentInterface):
                continue
            for attr_name, raw_val in base.__dict__.items():
                meta = getattr(raw_val, "__oo_skill_meta__", None)
                if meta and attr_name not in seen:
                    seen.add(attr_name)
                    is_ro = bool(meta.get("readonly", False) or getattr(raw_val, "__oo_readonly__", False))
                    skills.append(
                        SkillSpec(
                            name=meta["name"],
                            agent_name=cls.__name__,
                            description=meta["description"],
                            input_modes=meta["input_modes"],
                            output_modes=meta["output_modes"],
                            readonly=is_ro,
                        )
                    )
        return AgentInterfaceSpec(
            name=cls.__name__,
            cls=cls,
            trust=resolved_trust,
            protocol=str(getattr(cls, "protocol", "a2a/v1")),
            description=inspect.cleandoc(inspect.getdoc(cls) or cls.__name__),
            skills=tuple(skills),
        )


# ---------------------------------------------------------------------------
# Orthogonal async mechanism: WorkItem(Entity)
# ---------------------------------------------------------------------------
class WorkItem(Entity):
    """Built-in async collaboration envelope (orthogonal to strong/weak coupling).

    When committed with ``status='OPEN'``, Runtime's Post-Commit bus automatically pushes
    this item to the handler bound to ``to_target`` (intra-ontology Role or external adapter).
    """

    __tablename__ = "work_items"
    __result_model__: ClassVar[type[BaseModel] | None] = None
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "OPEN": ("IN_PROGRESS", "COMPLETED", "REJECTED", "CANCELLED"),
        "IN_PROGRESS": ("OPEN", "COMPLETED", "REJECTED", "CANCELLED"),
        "COMPLETED": (),
        "REJECTED": (),
        "CANCELLED": (),
    }

    item_id: str = field(primary_key=True, description="待办编号")
    from_role: str = field(default="", description="发起岗位")
    reply_role: str = field(default="", index=True, description="回执接收岗位")
    to_target: str = field(default="", index=True, description="指派对象")
    assignee_actor_id: str = field(default="", index=True, description="指定经办人")
    claimed_by: str = field(default="", index=True, description="认领人")
    operation: str = field(default="", description="协作动作")
    summary: str = field(default="", description="任务摘要")
    payload: dict[str, Any] = field(default_factory=dict, description="业务载荷")
    status: str = field(default="OPEN", index=True, description="状态")
    rls_scope: dict[str, str] = field(default_factory=dict)
    resolution: str = field(default="", description="处理结论")
    result_payload: dict[str, Any] = field(default_factory=dict, description="回执数据")
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc), description="创建时间")

    @classmethod
    def result_schema(cls) -> dict[str, Any] | None:
        """Return JSON Schema for structured A2A ``DataPart`` completion receipts if declared."""
        rm = getattr(cls, "__result_model__", None)
        if isinstance(rm, type) and issubclass(rm, BaseModel):
            return rm.model_json_schema()
        return None

    def _assert_actor_can_operate(self, actor: Actor | None, *, check_claim: bool = False) -> None:
        if actor is None or actor.role == "admin":
            return
        if self.assignee_actor_id and actor.actor_id != self.assignee_actor_id:
            raise PermissionDeniedError(
                f"WorkItem:{self.item_id} is assigned to {self.assignee_actor_id!r}, not {actor.actor_id!r}",
                code="WORK_ITEM_ASSIGNED_TO_OTHER",
            )
        if check_claim and self.claimed_by and actor.actor_id != self.claimed_by:
            # Human-in-the-loop takeover: a human operator in the same role may take over
            # a WorkItem pre-claimed by an automated runner ('agent:...'), while human-vs-human
            # and agent-vs-human claims remain strictly mutually exclusive.
            if self.claimed_by.startswith("agent:") and not actor.actor_id.startswith("agent:"):
                return
            raise PermissionDeniedError(
                f"WorkItem:{self.item_id} is claimed by {self.claimed_by!r}, not {actor.actor_id!r}",
                code="WORK_ITEM_CLAIMED_BY_OTHER",
            )

    @action(roles=(), description="开始处理待办")
    def start(self, *, actor: Actor | None = None) -> None:
        if self.status != "OPEN":
            raise InvariantError(f"WorkItem:{self.item_id} must be OPEN to start", code="WORK_ITEM_NOT_OPEN")
        self._assert_actor_can_operate(actor, check_claim=False)
        self.status = "IN_PROGRESS"
        if actor is not None:
            self.claimed_by = actor.actor_id

    @action(roles=(), description="释放已认领待办")
    def release(self, *, actor: Actor | None = None) -> None:
        if self.status != "IN_PROGRESS":
            raise InvariantError(
                f"WorkItem:{self.item_id} must be IN_PROGRESS to release",
                code="WORK_ITEM_NOT_IN_PROGRESS",
            )
        self._assert_actor_can_operate(actor, check_claim=True)
        self.status = "OPEN"
        self.claimed_by = ""

    @action(roles=(), description="标记待办完成")
    def complete(
        self,
        *,
        resolution: str = "",
        result_payload: dict[str, Any] | None = None,
        actor: Actor | None = None,
    ) -> None:
        if self.status not in ("OPEN", "IN_PROGRESS"):
            raise InvariantError(
                f"WorkItem:{self.item_id} cannot complete from {self.status!r}",
                code="WORK_ITEM_CLOSED",
            )
        self._assert_actor_can_operate(actor, check_claim=(self.status == "IN_PROGRESS"))
        rm = getattr(type(self), "__result_model__", None)
        validated_payload: dict[str, Any] | None = None
        if isinstance(rm, type) and issubclass(rm, BaseModel):
            raw_res = dict(result_payload) if result_payload is not None else {}
            try:
                validated_payload = rm.model_validate(raw_res).model_dump(mode="json")
            except Exception as exc:
                raise InvariantError(
                    f"WorkItem:{self.item_id} completion receipt failed {rm.__name__} validation: {exc}",
                    code="INVALID_WORK_ITEM_RESULT",
                ) from exc
        if actor is not None and (not self.claimed_by or self.claimed_by.startswith("agent:")):
            self.claimed_by = actor.actor_id
        self.status = "COMPLETED"
        self.resolution = resolution
        if validated_payload is not None:
            self.result_payload = validated_payload
        elif result_payload is not None:
            self.result_payload = dict(result_payload)

    @action(roles=(), description="驳回待办")
    def reject(
        self,
        *,
        reason: str = "",
        result_payload: dict[str, Any] | None = None,
        actor: Actor | None = None,
    ) -> None:
        if self.status not in ("OPEN", "IN_PROGRESS"):
            raise InvariantError(
                f"WorkItem:{self.item_id} cannot reject from {self.status!r}",
                code="WORK_ITEM_CLOSED",
            )
        self._assert_actor_can_operate(actor, check_claim=(self.status == "IN_PROGRESS"))
        if actor is not None and (not self.claimed_by or self.claimed_by.startswith("agent:")):
            self.claimed_by = actor.actor_id
        self.status = "REJECTED"
        self.resolution = reason
        if result_payload is not None:
            self.result_payload = dict(result_payload)

    @action(roles=(), description="Cancel an open work item.")
    def cancel(self, *, reason: str = "") -> None:
        if self.status not in ("OPEN", "IN_PROGRESS"):
            raise InvariantError(
                f"WorkItem:{self.item_id} cannot cancel from {self.status!r}",
                code="WORK_ITEM_CLOSED",
            )
        self.status = "CANCELLED"
        self.resolution = reason


# ---------------------------------------------------------------------------
# Ontology container (owl:imports-style composition via extends)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ScheduleSpec:
    """Declarative pure-PIM periodic SLA / temporal rule schedule bound to an ``@action``."""

    name: str
    action_name: str
    interval_seconds: int
    role: str = "ClockDaemon"
    rls_tags: tuple[tuple[str, str], ...] = ()
    description: str = ""


class Ontology:
    """Pure PIM domain ontology container (RFC-0002 clean metamodel)."""

    def __init__(self, name: str = "default", *, description: str = "", extends: Sequence["Ontology"] = ()) -> None:
        self.name = name
        self.description = description
        self.parents: list[Ontology] = []
        self.entities: dict[str, type[Entity]] = {}
        self.services: dict[str, ServiceSpec] = {}
        self.roles: dict[str, RoleSpec] = {}
        self.service_interfaces: dict[str, ServiceInterfaceSpec] = {}
        self.agent_interfaces: dict[str, AgentInterfaceSpec] = {}
        self.actions: dict[str, ActionSpec] = {}
        self.invariants: dict[str, InvariantSpec] = {}
        self.schedules: dict[str, ScheduleSpec] = {}

        self.entity(WorkItem)
        for parent in extends:
            self.extend(parent)

    def extend(self, parent: "Ontology") -> "Ontology":
        if parent is self or parent in self.parents:
            return self
        self.parents.append(parent)
        for k, v in parent.entities.items():
            self.entities.setdefault(k, v)
        for k, v in parent.services.items():
            self.services.setdefault(k, v)
        for k, v in parent.roles.items():
            self.roles.setdefault(k, v)
        for k, v in parent.service_interfaces.items():
            self.service_interfaces.setdefault(k, v)
        for k, v in parent.agent_interfaces.items():
            self.agent_interfaces.setdefault(k, v)
        for k, v in parent.actions.items():
            self.actions.setdefault(k, v)
        for k, v in parent.invariants.items():
            self.invariants.setdefault(k, v)
        for k, v in parent.schedules.items():
            self.schedules.setdefault(k, v)
        return self

    @property
    def public_services(self) -> dict[str, ServiceSpec]:
        return {k: v for k, v in self.services.items() if v.public}

    @property
    def public_roles(self) -> dict[str, RoleSpec]:
        return {k: v for k, v in self.roles.items() if v.public}

    def entity(self, cls: type[Entity]) -> type[Entity]:
        if not (isinstance(cls, type) and issubclass(cls, Entity) and getattr(cls, "__oo_concrete__", False)):
            raise TypeError(f"@ontology.entity requires a concrete Entity subclass, got {cls!r}")
        self.entities[cls.__name__] = cls

        seen_methods: set[str] = set()
        for base in cls.__mro__:
            if base is object or base is Entity:
                continue
            for attr_name, raw_val in base.__dict__.items():
                if attr_name in seen_methods:
                    continue
                if getattr(raw_val, "__oo_action_meta__", None) is not None:
                    seen_methods.add(attr_name)
                    spec = _compile_action_spec(raw_val, entity_cls=cls, method_name=attr_name)
                    self.actions[spec.name] = spec
        return cls

    def service(self, cls: type[Service]) -> type[Service]:
        """Register a first-class deterministic ``Service`` actor (private or public/implements)."""
        if not (isinstance(cls, type) and issubclass(cls, Service) and cls is not Service):
            raise TypeError(f"@ontology.service requires a Service subclass, got {cls!r}")
        spec = cls.compile_spec(known_entities=self.entities)
        self.services[spec.name] = spec

        for op_spec in spec.operations.values():
            if not op_spec.readonly:
                act_spec = ActionSpec(
                    name=op_spec.full_name,
                    fn=op_spec.fn,
                    entity_cls=None,
                    service_cls=cls,
                    method_name=op_spec.name,
                    roles=op_spec.roles,
                    description=op_spec.description,
                    params_model=op_spec.params_model,
                    tx_param_name=op_spec.ctx_param_name,
                    injects_actor=op_spec.injects_actor,
                )
                self.actions[act_spec.name] = act_spec
        return cls

    def role(self, cls: type[Role]) -> type[Role]:
        if not (isinstance(cls, type) and issubclass(cls, Role)):
            raise TypeError(f"@ontology.role requires a Role subclass, got {cls!r}")
        spec = cls.compile_spec()
        self.roles[spec.name] = spec
        return cls

    def service_interface(self, cls: type[ServiceInterface]) -> type[ServiceInterface]:
        if not (isinstance(cls, type) and issubclass(cls, ServiceInterface)):
            raise TypeError(f"@ontology.service_interface requires a ServiceInterface subclass, got {cls!r}")
        self.use(cls)
        return cls

    def agent_interface(self, cls: type[AgentInterface]) -> type[AgentInterface]:
        if not (isinstance(cls, type) and issubclass(cls, AgentInterface)):
            raise TypeError(f"@ontology.agent_interface requires an AgentInterface subclass, got {cls!r}")
        spec = cls.compile_spec(require_trust=True)
        self.use(cls, trust=spec.trust)
        return cls

    def use(
        self,
        contract_cls: type[ServiceInterface] | type[AgentInterface],
        *,
        trust: str | None = None,
        alias: str | None = None,
    ) -> ServiceInterfaceSpec | AgentInterfaceSpec:
        """Declare an external weak-coupling contract dependency on this ``Ontology``."""
        if not isinstance(contract_cls, type):
            raise TypeError(f"ontology.use() expects a ServiceInterface or AgentInterface class, got {contract_cls!r}")

        ref_name = alias or contract_cls.__name__
        if issubclass(contract_cls, ServiceInterface):
            spec = contract_cls.compile_spec()
            self.service_interfaces[ref_name] = spec
            return spec

        if issubclass(contract_cls, AgentInterface):
            base_spec = contract_cls.compile_spec(require_trust=False)
            eff_trust = (trust or base_spec.trust or "").strip()
            if eff_trust and eff_trust not in ("organ", "counterparty"):
                raise ValueError(
                    f"Using AgentInterface {contract_cls.__name__!r} ({ref_name!r}) "
                    f"got invalid trust={eff_trust!r}; expected None, 'organ', or 'counterparty'"
                )
            resolved_trust: TrustBoundary | None = eff_trust or None  # type: ignore[assignment]
            edge_spec = base_spec.with_trust(resolved_trust, name=ref_name)
            self.agent_interfaces[ref_name] = edge_spec
            return edge_spec

        raise TypeError(
            f"ontology.use() expects a ServiceInterface or AgentInterface subclass, got {contract_cls!r}"
        )

    def action(
        self,
        fn: Callable[..., Any] | None = None,
        *,
        name: str | None = None,
        roles: Sequence[str] = (),
        description: str = "",
        schedule_every: Any = None,
        schedule_role: str = "ClockDaemon",
        schedule_rls_tags: Mapping[str, str] | None = None,
    ) -> Any:
        def _decorator(func: Callable[..., Any]) -> Callable[..., Any]:
            eff_roles = list(roles)
            if schedule_every is not None and schedule_role not in eff_roles:
                eff_roles.append(schedule_role)
            wrapped = action(func, name=name, roles=tuple(eff_roles), description=description)
            spec = _compile_action_spec(wrapped, name_override=name, roles=tuple(eff_roles), description=description)
            self.actions[spec.name] = spec
            if schedule_every is not None:
                from datetime import timedelta as _td

                secs = int(schedule_every.total_seconds()) if isinstance(schedule_every, _td) else int(schedule_every)
                if secs <= 0:
                    raise ValueError(f"schedule_every must be positive seconds/timedelta, got {schedule_every!r}")
                self.schedules[spec.name] = ScheduleSpec(
                    name=spec.name,
                    action_name=spec.name,
                    interval_seconds=secs,
                    role=schedule_role,
                    rls_tags=tuple((str(k), str(v)) for k, v in (schedule_rls_tags or {}).items()),
                    description=spec.description,
                )
            return wrapped

        return _decorator(fn) if fn is not None else _decorator

    def invariant(
        self,
        fn: Callable[[TxContext], Any] | None = None,
        *,
        name: str | None = None,
        code: str = "INVARIANT_VIOLATION",
        description: str = "",
    ) -> Any:
        def _decorator(func: Callable[[TxContext], Any]) -> Callable[[TxContext], Any]:
            inv_name = name or func.__name__
            self.invariants[inv_name] = InvariantSpec(
                name=inv_name,
                code=code,
                fn=func,
                description=description or inspect.getdoc(func) or inv_name,
            )
            return func

        return _decorator(fn) if fn is not None else _decorator

    def resolve_action(self, action_ref: str | Callable[..., Any]) -> ActionSpec:
        if isinstance(action_ref, str):
            if action_ref not in self.actions:
                raise KeyError(f"Unknown action {action_ref!r}")
            return self.actions[action_ref]
        if callable(action_ref):
            meta = getattr(action_ref, "__oo_action_meta__", {}) or {}
            cand = meta.get("name")
            if cand and cand in self.actions:
                return self.actions[cand]
            qual = getattr(action_ref, "__qualname__", action_ref.__name__).split("<locals>.")[-1]
            if qual in self.actions:
                return self.actions[qual]
            if action_ref.__name__ in self.actions:
                return self.actions[action_ref.__name__]
        raise KeyError(f"Unknown action {action_ref!r}")

    def resolve_service_op(
        self,
        service_ref: type[Service] | str | Callable[..., Any],
        op_name: str | None = None,
    ) -> tuple[ServiceSpec, ServiceMethodSpec]:
        if callable(service_ref) and not isinstance(service_ref, type) and op_name is None:
            qual = getattr(service_ref, "__qualname__", service_ref.__name__).split("<locals>.")[-1]
            if "." in qual:
                sname, oname = qual.rsplit(".", 1)
                service_ref = sname
                op_name = oname
        if isinstance(service_ref, str) and op_name is None and "." in service_ref:
            sname, oname = service_ref.rsplit(".", 1)
        else:
            sname = service_ref.__name__ if isinstance(service_ref, type) else str(service_ref)
            oname = str(op_name or "")
        svc_spec = self.services.get(sname)
        if svc_spec is None:
            raise KeyError(f"Unknown Service {sname!r}")
        method_spec = svc_spec.operations.get(oname)
        if method_spec is None:
            raise KeyError(f"Unknown operation {oname!r} on Service {sname!r}")
        return svc_spec, method_spec

    def export_mcp_tools(self, *, role: str | None = None) -> list[dict[str, Any]]:
        role_spec = self.roles.get(role) if role else None
        tools: list[dict[str, Any]] = []
        for spec in self.actions.values():
            if role is not None and not self.is_role_allowed(role, spec, role_spec=role_spec):
                continue
            tools.append(spec.to_mcp_tool())
        return tools

    def export_readonly_service_tools(self) -> list[dict[str, Any]]:
        """Export read-only ``Service.@op(readonly=True)`` tools (protected by Entity RLS + masked fields)."""
        tools: list[dict[str, Any]] = []
        for svc_spec in self.services.values():
            for op_spec in svc_spec.operations.values():
                if op_spec.readonly:
                    tools.append(op_spec.to_mcp_tool())
        return tools

    def export_public_openapi(self) -> dict[str, dict[str, Any]]:
        """Project all ``public=True`` Services into OpenAPI 3.1 contracts."""
        return {
            name: spec.to_openapi(service_name=name)
            for name, spec in self.services.items()
            if spec.public
        }

    def export_public_agent_cards(self) -> dict[str, dict[str, Any]]:
        """Project all ``public=True`` Roles into A2A Agent Cards (ontologyAware=False, zero trust)."""
        return {
            name: spec.to_agent_card(role_name=name, actions=self.actions)
            for name, spec in self.roles.items()
            if spec.public
        }

    def export_openapi(self) -> dict[str, dict[str, Any]]:
        """Export external dependency ServiceInterface contracts as OpenAPI 3.1."""
        return {name: spec.to_openapi(service_name=name) for name, spec in self.service_interfaces.items()}

    def export_agent_cards(self) -> dict[str, dict[str, Any]]:
        """Export external dependency AgentInterface contracts as A2A Agent Cards (with edge trust)."""
        return {name: spec.to_agent_card(agent_name=name) for name, spec in self.agent_interfaces.items()}

    # Universal domain-agnostic lifecycle states only (vertical industry states belong in M1 __state_labels__)
    _STATE_ZH_LABELS: ClassVar[dict[str, str]] = {
        "draft": "草稿",
        "open": "待处理",
        "pending": "待处理",
        "submitted": "已提交",
        "approved": "已审批",
        "confirmed": "已确认",
        "assigned": "已指派",
        "dispatched": "已派单",
        "in_progress": "处理中",
        "processing": "处理中",
        "resolved": "已完工",
        "delivered": "已交付",
        "completed": "已完成",
        "done": "已完成",
        "closed": "已关单",
        "cancelled": "已取消",
        "canceled": "已取消",
        "rejected": "已驳回",
        "overdue": "已逾期",
        "failed": "已失败",
        "reviewed": "已复核",
        "active": "生效中",
        "inactive": "已停用",
        "acknowledged": "已确认回执",
        "escalated": "超时已升级",
        "pending_approval": "待审批",
        "suspended": "已暂停",
        "archived": "已归档",
        "void": "已作废",
        "voided": "已作废",
    }

    @staticmethod
    def _mm_sanitize(text: str, *, max_len: int = 44) -> str:
        clean = re.sub(r"\s+", " ", str(text or "")).strip()
        clean = clean.replace('"', "'").replace("<", "‹").replace(">", "›").replace("|", "/")
        clean = clean.replace("[", "(").replace("]", ")").replace("{", "(").replace("}", ")")
        if len(clean) > max_len:
            return clean[: max_len - 1].rstrip() + "…"
        return clean

    @staticmethod
    def _mm_short_title(desc: str | None, *, fallback: str, max_len: int = 28) -> str:
        """Extract a concise human-readable title (first clause) from a PIM description/docstring."""
        raw = re.sub(r"\s+", " ", str(desc or "")).strip()
        if not raw:
            return Ontology._mm_sanitize(fallback, max_len=max_len)
        first = re.split(r"[：:。；;！!?\n（(]", raw, maxsplit=1)[0].strip(" ，,.-—")
        if not first:
            first = raw
        # Prefer Chinese descriptions; if pure English boilerplate sentence is longer than fallback, keep concise
        has_cjk = bool(re.search(r"[\u4e00-\u9fff]", first))
        if not has_cjk and len(first) > max_len:
            return Ontology._mm_sanitize(fallback, max_len=max_len)
        return Ontology._mm_sanitize(first, max_len=max_len)

    _TYPE_ZH_LABELS: ClassVar[dict[str, str]] = {
        "str": "文本",
        "int": "整数",
        "float": "数值",
        "bool": "是否",
        "dict": "对象",
        "list": "列表",
        "datetime": "时间",
        "date": "日期",
        "Decimal": "金额",
        "Any": "任意",
    }

    @classmethod
    def _mm_state_label(cls, state: str, entity_cls: type[Entity] | None = None) -> str:
        key = str(state or "").strip()
        if entity_cls is not None:
            custom = getattr(entity_cls, "__oo_state_labels__", None) or {}
            if key in custom:
                return str(custom[key])
            if key.lower() in custom:
                return str(custom[key.lower()])
        return cls._STATE_ZH_LABELS.get(key.lower(), key)

    @staticmethod
    def _has_cjk(text: str | None) -> bool:
        return bool(re.search(r"[\u4e00-\u9fff]", str(text or "")))

    @classmethod
    def _mm_entity_label(cls, ecls: type[Entity]) -> str:
        doc = getattr(ecls, "__doc__", None)
        if doc and cls._has_cjk(doc):
            return cls._mm_short_title(doc, fallback=ecls.__name__, max_len=16)
        return ecls.__name__

    _WORKITEM_ACTION_ZH_LABELS: ClassVar[dict[str, str]] = {
        "start": "开始处理",
        "release": "释放待办",
        "complete": "标记完成",
        "reject": "驳回待办",
        "cancel": "取消待办",
    }

    @classmethod
    def _mm_type_label(cls, fmeta: FieldMeta, domain_entities: Mapping[str, type[Entity]]) -> str:
        if fmeta.ref_target:
            tgt_cls = domain_entities.get(fmeta.ref_target)
            tgt_lbl = cls._mm_entity_label(tgt_cls) if tgt_cls is not None else fmeta.ref_target
            safe_tgt = re.sub(r"[^0-9A-Za-z_\u4e00-\u9fff]", "", tgt_lbl)
            return f"关联_{safe_tgt}" if safe_tgt else "关联"
        raw_t = getattr(fmeta.base_type, "__name__", "Any")
        return cls._TYPE_ZH_LABELS.get(raw_t, raw_t)

    @classmethod
    def _mm_class_member_name(cls, text: str | None, *, fallback: str, max_len: int = 16) -> str:
        if text and cls._has_cjk(text):
            short = cls._mm_short_title(text, fallback=fallback, max_len=max_len)
            cleaned = re.sub(r"[\s/\\()（）:：\"'<>]+", "", short)
            if cleaned:
                return cleaned
        if fallback in cls._WORKITEM_ACTION_ZH_LABELS:
            return cls._WORKITEM_ACTION_ZH_LABELS[fallback]
        return fallback

    @staticmethod
    def _mm_id(prefix: str, name: str) -> str:
        safe = re.sub(r"[^A-Za-z0-9_]", "_", str(name))
        return f"{prefix}_{safe}"

    @staticmethod
    def _resolve_ast_str(node: ast.AST, fn_globals: Mapping[str, Any]) -> str | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.Name):
            val = fn_globals.get(node.id)
            if isinstance(val, str):
                return val
        return None

    @staticmethod
    def _resolve_ast_str_seq(node: ast.AST, fn_globals: Mapping[str, Any]) -> list[str]:
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            out: list[str] = []
            for elt in node.elts:
                s = Ontology._resolve_ast_str(elt, fn_globals)
                if s is not None:
                    out.append(s)
            return out
        if isinstance(node, ast.Name):
            val = fn_globals.get(node.id)
            if isinstance(val, (tuple, list, set, frozenset)) and all(isinstance(x, str) for x in val):
                return list(val)
        return []

    def _workitem_class_names(self) -> set[str]:
        names = {"WorkItem"}
        for ename, ecls in self.entities.items():
            try:
                if issubclass(ecls, WorkItem):
                    names.add(ename)
            except TypeError:
                pass
        return names

    def _extract_workitem_dispatches(self, fn: Callable[..., Any] | None) -> list[tuple[str, str]]:
        """Statically extract ``WorkItem`` (and subclass) dispatches via AST, resolving module constants."""
        if fn is None:
            return []
        try:
            src = textwrap.dedent(inspect.getsource(fn))
            tree = ast.parse(src)
        except (OSError, TypeError, SyntaxError, IndentationError):
            return []
        wi_names = self._workitem_class_names()
        fn_globals = getattr(fn, "__globals__", {}) or {}
        found: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            callee = node.func
            is_wi = (isinstance(callee, ast.Name) and callee.id in wi_names) or (
                isinstance(callee, ast.Attribute) and callee.attr in wi_names
            )
            if not is_wi:
                continue
            target_val: str | None = None
            op_val: str = ""
            for kw in node.keywords:
                if kw.arg == "to_target":
                    target_val = self._resolve_ast_str(kw.value, fn_globals)
                elif kw.arg == "operation":
                    op_val = self._resolve_ast_str(kw.value, fn_globals) or ""
            if target_val:
                pair = (target_val, op_val)
                if pair not in seen:
                    seen.add(pair)
                    found.append(pair)
        return found

    def _extract_service_outbox_dispatches(self, fn: Callable[..., Any] | None) -> list[tuple[str, str]]:
        """Statically extract ``tx.emit_service_call(ServiceInterface, op, ...)`` calls via AST."""
        if fn is None:
            return []
        try:
            src = textwrap.dedent(inspect.getsource(fn))
            tree = ast.parse(src)
        except (OSError, TypeError, SyntaxError, IndentationError):
            return []
        fn_globals = getattr(fn, "__globals__", {}) or {}
        found: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            callee = node.func
            if not (isinstance(callee, ast.Attribute) and callee.attr == "emit_service_call"):
                continue
            target_val: str | None = None
            op_val: str = ""
            if len(node.args) >= 1:
                arg0 = node.args[0]
                if isinstance(arg0, ast.Name) and arg0.id in self.service_interfaces:
                    target_val = arg0.id
                else:
                    target_val = self._resolve_ast_str(arg0, fn_globals)
            if len(node.args) >= 2:
                op_val = self._resolve_ast_str(node.args[1], fn_globals) or ""
            for kw in node.keywords:
                if kw.arg == "target":
                    if isinstance(kw.value, ast.Name) and kw.value.id in self.service_interfaces:
                        target_val = kw.value.id
                    else:
                        target_val = self._resolve_ast_str(kw.value, fn_globals)
                elif kw.arg == "operation":
                    op_val = self._resolve_ast_str(kw.value, fn_globals) or ""
            if target_val:
                pair = (target_val, op_val)
                if pair not in seen:
                    seen.add(pair)
                    found.append(pair)
        return found

    def _extract_entity_action_fsm(
        self,
        ecls: type[Entity],
        fn: Callable[..., Any] | None,
    ) -> tuple[list[str], str | None, list[str]]:
        """Extract ``(from_states, to_state, guarded_states)`` for an ``Entity.@action`` via AST + FSM."""
        if fn is None:
            return [], None, []
        try:
            src = textwrap.dedent(inspect.getsource(fn))
            tree = ast.parse(src)
        except (OSError, TypeError, SyntaxError, IndentationError):
            return [], None, []
        fn_globals = getattr(fn, "__globals__", {}) or {}
        to_state: str | None = None
        guarded: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for tgt in node.targets:
                    if (
                        isinstance(tgt, ast.Attribute)
                        and isinstance(tgt.value, ast.Name)
                        and tgt.value.id == "self"
                        and tgt.attr == "status"
                    ):
                        val = self._resolve_ast_str(node.value, fn_globals)
                        if val is not None:
                            to_state = val
            elif isinstance(node, ast.If) and isinstance(node.test, ast.Compare):
                # Detect guard: `if self.status != "open": raise ...` or `if self.status not in (...): raise ...`
                has_raise = any(isinstance(st, ast.Raise) for st in node.body)
                if not has_raise or len(node.test.ops) != 1 or len(node.test.comparators) != 1:
                    continue
                left = node.test.left
                if (
                    isinstance(left, ast.Attribute)
                    and isinstance(left.value, ast.Name)
                    and left.value.id == "self"
                    and left.attr == "status"
                ):
                    op_node = node.test.ops[0]
                    comp = node.test.comparators[0]
                    if isinstance(op_node, ast.NotEq):
                        s = self._resolve_ast_str(comp, fn_globals)
                        if s and s not in guarded:
                            guarded.append(s)
                    elif isinstance(op_node, ast.NotIn):
                        for s in self._resolve_ast_str_seq(comp, fn_globals):
                            if s not in guarded:
                                guarded.append(s)

        from_states: list[str] = list(guarded)
        trans = ecls.__oo_transitions__
        if to_state and not from_states and trans:
            from_states = [src_st for src_st, dsts in trans.items() if to_state in dsts]
        return from_states, to_state, guarded

    def _extract_action_semantics(
        self,
        aspec: ActionSpec,
        domain_entities: Mapping[str, type[Entity]],
    ) -> dict[str, Any]:
        """Extract deterministic creates / requires / FSM transitions / in-place updates via AST."""
        wi_names = self._workitem_class_names()
        non_wi_entities = {k: v for k, v in domain_entities.items() if k not in wi_names}
        creates: list[tuple[str, str | None]] = []
        requires: list[str] = []
        transitions: list[tuple[str, list[str], str]] = []
        updates: list[tuple[str, list[str]]] = []

        fn = aspec.fn
        if fn is None:
            return {"creates": creates, "requires": requires, "transitions": transitions, "updates": updates}

        if aspec.entity_cls is not None and aspec.entity_cls.__name__ in non_wi_entities:
            ename = aspec.entity_cls.__name__
            from_st, to_st, guarded = self._extract_entity_action_fsm(aspec.entity_cls, fn)
            if to_st is not None:
                transitions.append((ename, from_st, to_st))
            else:
                updates.append((ename, guarded))
            return {"creates": creates, "requires": requires, "transitions": transitions, "updates": updates}

        try:
            src = textwrap.dedent(inspect.getsource(fn))
            tree = ast.parse(src)
        except (OSError, TypeError, SyntaxError, IndentationError):
            return {"creates": creates, "requires": requires, "transitions": transitions, "updates": updates}

        fn_globals = getattr(fn, "__globals__", {}) or {}
        var_types: dict[str, str] = {}
        ctor_vars: dict[str, list[tuple[str, str | None]]] = {}

        def _extract_ctor_pair(expr: ast.AST) -> tuple[str, str | None] | None:
            if not isinstance(expr, ast.Call):
                return None
            cname = (
                expr.func.id
                if isinstance(expr.func, ast.Name)
                else (expr.func.attr if isinstance(expr.func, ast.Attribute) else None)
            )
            if cname not in non_wi_entities:
                return None
            init_st: str | None = None
            for kw in expr.keywords:
                if kw.arg == "status":
                    init_st = self._resolve_ast_str(kw.value, fn_globals)
            if init_st is None:
                fmeta = non_wi_entities[cname].__oo_fields__.get("status")
                if fmeta is not None and isinstance(fmeta.default, str):
                    init_st = fmeta.default
            return (cname, init_st)

        def _collect_expr_ctors(expr: ast.AST) -> list[tuple[str, str | None]]:
            pair = _extract_ctor_pair(expr)
            if pair is not None:
                return [pair]
            if isinstance(expr, ast.IfExp):
                return _collect_expr_ctors(expr.body) + _collect_expr_ctors(expr.orelse)
            return []

        # Pass 1: track local variable bindings (`tx.require`/`tx.get` and `EntityCls(...)` constructors)
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                if isinstance(node.value, ast.Call):
                    call = node.value
                    if (
                        isinstance(call.func, ast.Attribute)
                        and call.func.attr in ("require", "get")
                        and call.args
                        and isinstance(call.args[0], ast.Name)
                        and call.args[0].id in non_wi_entities
                    ):
                        ent_name = call.args[0].id
                        for tgt in node.targets:
                            if isinstance(tgt, ast.Name):
                                var_types[tgt.id] = ent_name
                pairs = _collect_expr_ctors(node.value)
                if pairs:
                    for tgt in node.targets:
                        if isinstance(tgt, ast.Name):
                            bucket = ctor_vars.setdefault(tgt.id, [])
                            for p in pairs:
                                if p not in bucket:
                                    bucket.append(p)
                            var_types.setdefault(tgt.id, pairs[0][0])
            elif isinstance(node, ast.AnnAssign) and node.value is not None and isinstance(node.target, ast.Name):
                pairs = _collect_expr_ctors(node.value)
                if pairs:
                    bucket = ctor_vars.setdefault(node.target.id, [])
                    for p in pairs:
                        if p not in bucket:
                            bucket.append(p)
                    var_types.setdefault(node.target.id, pairs[0][0])

        # Pass 2: detect `tx.require(...)`, `tx.add(...)` (inline or via variable), and delegated Entity actions
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue

            # Detect `tx.require(AssetUnit, ...)`
            if (
                isinstance(node.func, ast.Attribute)
                and node.func.attr == "require"
                and node.args
                and isinstance(node.args[0], ast.Name)
                and node.args[0].id in non_wi_entities
            ):
                ent_name = node.args[0].id
                if ent_name not in requires:
                    requires.append(ent_name)

            # Detect `tx.add(EntityCls(...))` or `order = EntityCls(...); tx.add(order)`
            if (
                isinstance(node.func, ast.Attribute)
                and node.func.attr == "add"
                and node.args
            ):
                arg0 = node.args[0]
                added_pairs = _collect_expr_ctors(arg0)
                if not added_pairs and isinstance(arg0, ast.Name) and arg0.id in ctor_vars:
                    added_pairs = list(ctor_vars[arg0.id])
                for pair in added_pairs:
                    if pair not in creates:
                        creates.append(pair)

            # Detect delegated Entity.@action call inside Service.@op: `order.mark_dispatched()`
            if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                var_name = node.func.value.id
                ent_name = var_types.get(var_name)
                if ent_name:
                    ent_action_key = f"{ent_name}.{node.func.attr}"
                    ent_aspec = self.actions.get(ent_action_key)
                    if ent_aspec is not None and ent_aspec.entity_cls is not None:
                        from_st, to_st, _ = self._extract_entity_action_fsm(ent_aspec.entity_cls, ent_aspec.fn)
                        if to_st is not None:
                            tr = (ent_name, from_st, to_st)
                            if tr not in transitions:
                                transitions.append(tr)

        return {"creates": creates, "requires": requires, "transitions": transitions, "updates": updates}

    def _infer_invariant_choices(self) -> dict[str, tuple[str, ...]]:
        """Statically detect closed string domains from ``@invariant`` checks like ``obj.priority not in PRIORITIES``."""
        inferred: dict[str, tuple[str, ...]] = {}
        for ispec in self.invariants.values():
            fn = ispec.fn
            if fn is None:
                continue
            try:
                src = textwrap.dedent(inspect.getsource(fn))
                tree = ast.parse(src)
            except (OSError, TypeError, SyntaxError, IndentationError):
                continue
            fn_globals = getattr(fn, "__globals__", {}) or {}
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.If)
                    and isinstance(node.test, ast.Compare)
                    and len(node.test.ops) == 1
                    and isinstance(node.test.ops[0], ast.NotIn)
                    and len(node.test.comparators) == 1
                    and isinstance(node.test.left, ast.Attribute)
                ):
                    attr_name = node.test.left.attr
                    vals = self._resolve_ast_str_seq(node.test.comparators[0], fn_globals)
                    if vals and attr_name not in inferred:
                        inferred[attr_name] = tuple(vals)
        return inferred

    def _infer_action_inline_choices(self, fn: Callable[..., Any] | None) -> dict[str, tuple[str, ...]]:
        """Statically detect closed string domains checked inside an @action body (e.g. ``if unit_type not in UNIT_TYPES:``)."""
        if fn is None:
            return {}
        try:
            src = textwrap.dedent(inspect.getsource(fn))
            tree = ast.parse(src)
        except (OSError, TypeError, SyntaxError, IndentationError):
            return {}
        fn_globals = getattr(fn, "__globals__", {}) or {}
        aliases: dict[str, str] = {}

        def _root_name(expr: ast.AST) -> str | None:
            cur = expr
            while isinstance(cur, ast.Call) and isinstance(cur.func, ast.Attribute):
                cur = cur.func.value
            if isinstance(cur, ast.Name):
                return aliases.get(cur.id, cur.id)
            return None

        inferred: dict[str, tuple[str, ...]] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                src_name = _root_name(node.value)
                if src_name:
                    aliases[node.targets[0].id] = src_name
            elif (
                isinstance(node, ast.If)
                and isinstance(node.test, ast.Compare)
                and len(node.test.ops) == 1
                and isinstance(node.test.ops[0], ast.NotIn)
                and len(node.test.comparators) == 1
            ):
                target_param: str | None = None
                if isinstance(node.test.left, ast.Name):
                    target_param = aliases.get(node.test.left.id, node.test.left.id)
                elif isinstance(node.test.left, ast.Call):
                    target_param = _root_name(node.test.left)
                if target_param:
                    vals = self._resolve_ast_str_seq(node.test.comparators[0], fn_globals)
                    if vals and target_param not in inferred:
                        inferred[target_param] = tuple(vals)
        return inferred

    def infer_action_param_hints(self, aspec: ActionSpec) -> dict[str, dict[str, Any]]:
        """M2 static parameter metadata for forms/clients: Ref dropdowns, auto-generated PKs, choices, labels, advanced flags."""
        domain_entities = {k: v for k, v in self.entities.items() if k != "WorkItem"}
        semantics = self._extract_action_semantics(aspec, domain_entities)
        created_entities = [ename for ename, _ in semantics.get("creates", ())]

        def _root_pk_entity(ecls: type[Entity]) -> str:
            pk_name = ecls.primary_key_name()
            root = ecls
            for base in ecls.__mro__[1:]:
                if (
                    isinstance(base, type)
                    and issubclass(base, Entity)
                    and base is not Entity
                    and base is not WorkItem
                    and base.__name__ in domain_entities
                    and base.primary_key_name() == pk_name
                ):
                    root = base
            return root.__name__

        # Build unambiguous maps across domain entities (collapsing inherited subclasses sharing a PK)
        ref_map: dict[str, set[str]] = {}
        pk_map: dict[str, set[str]] = {}
        field_desc_map: dict[str, str] = {}
        field_choices_map: dict[str, tuple[str, ...]] = {}
        for ename, ecls in domain_entities.items():
            pk_name = ecls.primary_key_name()
            pk_map.setdefault(pk_name, set()).add(_root_pk_entity(ecls))
            for fname, fmeta in ecls.__oo_fields__.items():
                if fmeta.ref_target and fmeta.ref_target in self.entities:
                    ref_map.setdefault(fname, set()).add(fmeta.ref_target)
                if fmeta.description and fname not in field_desc_map:
                    field_desc_map[fname] = fmeta.description
                if fmeta.choices and fname not in field_choices_map:
                    field_choices_map[fname] = fmeta.choices

        created_ref_map: dict[str, str] = {}
        for cname in created_entities:
            ccls = domain_entities.get(cname)
            if ccls is None:
                continue
            for fname, fmeta in ccls.__oo_fields__.items():
                if fmeta.ref_target and fmeta.ref_target in self.entities and fname not in created_ref_map:
                    created_ref_map[fname] = fmeta.ref_target

        inv_choices = self._infer_invariant_choices()
        for fname, vals in inv_choices.items():
            field_choices_map.setdefault(fname, vals)
        action_choices = self._infer_action_inline_choices(aspec.fn)
        for fname, vals in action_choices.items():
            field_choices_map.setdefault(fname, vals)

        short_name = (aspec.method_name or aspec.name.split(".")[-1]).lower()
        is_creation_action = bool(created_entities) or short_name.startswith(
            ("create_", "open_", "submit_", "issue_", "file_", "new_", "register_")
        )
        # Master-data registration (register_*) typically accepts user-specified codes (e.g. unit_code="A-101")
        # unless the Entity PK explicitly sets auto_generate=True.
        is_auto_id_creation = short_name.startswith(("create_", "open_", "submit_", "issue_", "file_", "new_"))

        _BUILTIN_PARAM_DESCS = {
            "work_item_id": "关联协作待办编号（可选，留空自动生成）",
            "sync_work_item_id": "外围系统同步任务编号（可选）",
            "result_payload": "结构化回执数据（可选）",
            "resolution": "处理结论",
            "reason": "原因说明",
            "arrival_note": "到场说明（可选）",
            "note": "备注说明",
            "notes": "备注说明",
            "remark": "备注说明",
            "assignee_actor_id": "指定经办人（可选）",
            "due_days": "账期天数",
            "amount": "金额",
            "amount_total": "订单总额",
            "channel": "支付/业务渠道",
            "org": "所属组织/区域",
        }

        hints: dict[str, dict[str, Any]] = {}
        for pname, finfo in aspec.params_model.model_fields.items():
            h: dict[str, Any] = {}

            # 1. Explicit Ref[T] on parameter
            explicit_ref: str | None = None
            for meta in getattr(finfo, "metadata", ()) or ():
                if isinstance(meta, _RefMeta):
                    explicit_ref = meta.target.__name__ if isinstance(meta.target, type) else str(meta.target)
                    break

            # 2. Check if this param is the primary key of a created entity (auto-generated ID)
            auto_id_info: dict[str, str] | None = None
            candidate_created = list(created_entities)
            if (
                not candidate_created
                and is_auto_id_creation
                and pname in pk_map
                and len(pk_map[pname]) == 1
                and pname not in ref_map
                and not explicit_ref
            ):
                candidate_created = [next(iter(pk_map[pname]))]
            for cname in candidate_created:
                ccls = domain_entities.get(cname)
                if ccls is None:
                    continue
                if pname == ccls.primary_key_name():
                    root_cname = _root_pk_entity(ccls)
                    root_cls = domain_entities.get(root_cname, ccls)
                    pk_meta = root_cls.__oo_fields__.get(pname) or ccls.__oo_fields__.get(pname)
                    explicit_auto = bool(pk_meta and pk_meta.auto_generate)
                    if explicit_auto or is_auto_id_creation:
                        prefix = (pk_meta.id_prefix if pk_meta and pk_meta.id_prefix else "") or _default_id_prefix(
                            root_cname, pname
                        )
                        auto_id_info = {"entity": root_cname, "pk_field": pname, "prefix": prefix}
                        break

            if auto_id_info is not None:
                h["auto_id"] = auto_id_info
            elif explicit_ref:
                h["ref_entity"] = explicit_ref
            elif pname in created_ref_map:
                h["ref_entity"] = created_ref_map[pname]
            elif pname in ref_map and len(ref_map[pname]) == 1:
                h["ref_entity"] = next(iter(ref_map[pname]))
            elif not is_creation_action and pname in pk_map and len(pk_map[pname]) == 1:
                h["ref_entity"] = next(iter(pk_map[pname]))

            # 3. Closed-domain enum choices
            if pname in field_choices_map:
                h["choices"] = list(field_choices_map[pname])

            # 4. Inherited Chinese field label or built-in technical param label
            if pname in field_desc_map:
                h["description"] = field_desc_map[pname]
            elif pname in _BUILTIN_PARAM_DESCS:
                h["description"] = _BUILTIN_PARAM_DESCS[pname]
            elif pname.endswith("_work_item_id"):
                h["description"] = "关联协作待办编号（可选）"

            # 5. Mark optional technical parameters as advanced (collapsed in UI by default)
            if not finfo.is_required() and (
                pname == "work_item_id" or pname.endswith("_work_item_id") or pname == "result_payload"
            ):
                h["advanced"] = True

            if h:
                hints[pname] = h
        return hints

    @staticmethod
    def _extract_touched_entities(fn: Callable[..., Any] | None, known_entities: set[str]) -> list[str]:
        """Statically detect Entity names referenced inside an @action or Service.@op body."""
        if fn is None or not known_entities:
            return []
        try:
            src = textwrap.dedent(inspect.getsource(fn))
            tree = ast.parse(src)
        except (OSError, TypeError, SyntaxError, IndentationError):
            return []
        found: list[str] = []
        seen: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id in known_entities and node.id not in seen:
                seen.add(node.id)
                found.append(node.id)
        return found

    @staticmethod
    def _summarize_fsm_path(transitions: Mapping[str, Sequence[str]]) -> str:
        """Build a concise linear preview of an FSM (e.g. 'draft → approved → dispatched → delivered')."""
        if not transitions:
            return ""
        all_targets = {d for dsts in transitions.values() for d in dsts}
        starts = [st for st in transitions if st not in all_targets] or [next(iter(transitions))]
        path: list[str] = [starts[0]]
        cur = starts[0]
        visited = {cur}
        while len(path) < 5:
            nexts = [d for d in transitions.get(cur, ()) if d not in visited]
            if not nexts:
                break
            # Prefer a non-cancelled / forward progression when branching
            pick = next((d for d in nexts if "cancel" not in d.lower() and "reject" not in d.lower()), nexts[0])
            path.append(pick)
            visited.add(pick)
            cur = pick
        return " → ".join(path)

    def _build_overview_brief(self) -> dict[str, Any]:
        """Build a zero-jargon structured overview brief for human consumption."""
        domain_entities = {k: v for k, v in self.entities.items() if k != "WorkItem"}
        core_entities = {k: v for k, v in domain_entities.items() if not issubclass(v, WorkItem)}
        work_item_entities = {k: v for k, v in domain_entities.items() if issubclass(v, WorkItem)}
        pub_services = [
            {
                "name": sname,
                "description": sspec.description,
                "operations": [
                    {"name": oname, "readonly": ospec.readonly, "description": ospec.description}
                    for oname, ospec in sspec.operations.items()
                ],
            }
            for sname, sspec in self.services.items()
            if sspec.public
        ]
        priv_services = [
            {
                "name": sname,
                "description": sspec.description,
                "operations": [
                    {"name": oname, "readonly": ospec.readonly, "description": ospec.description}
                    for oname, ospec in sspec.operations.items()
                ],
            }
            for sname, sspec in self.services.items()
            if not sspec.public
        ]
        pub_roles = [
            {
                "name": rname,
                "description": rspec.description,
                "sops": [s.trigger or s.name for s in rspec.sops],
            }
            for rname, rspec in self.roles.items()
            if rspec.public
        ]
        priv_roles = [
            {
                "name": rname,
                "description": rspec.description,
                "sops": [s.trigger or s.name for s in rspec.sops],
            }
            for rname, rspec in self.roles.items()
            if not rspec.public
        ]
        invariants_list = [
            {"name": iname, "code": ispec.code, "description": ispec.description}
            for iname, ispec in self.invariants.items()
        ]
        ext_services = [
            {
                "name": sname,
                "readonly": bool(sspec.operations) and all(op.readonly for op in sspec.operations.values()),
            }
            for sname, sspec in self.service_interfaces.items()
        ]
        ext_agents = [
            {"name": aname, "trust": aspec.trust, "protocol": aspec.protocol}
            for aname, aspec in self.agent_interfaces.items()
        ]

        parts: list[str] = []
        if pub_services:
            parts.append(f"{len(pub_services)} 个对外服务")
        if pub_roles:
            parts.append(f"{len(pub_roles)} 个对外柜台岗位")
        if priv_roles:
            parts.append(f"{len(priv_roles)} 个内部岗位")
        if priv_services:
            parts.append(f"{len(priv_services)} 个内部服务")
        if core_entities:
            parts.append(f"{len(core_entities)} 个核心实体")
        if work_item_entities:
            parts.append(f"{len(work_item_entities)} 类协作待办")
        if invariants_list:
            parts.append(f"{len(invariants_list)} 条业务红线")
        ext_total = len(ext_services) + len(ext_agents)
        if ext_total:
            parts.append(f"{ext_total} 个外部依赖")
        headline = f"{self.name}：" + ("、".join(parts) if parts else "空本体")

        has_fsm = any(bool(ecls.__oo_transitions__) for ecls in domain_entities.values())
        rec_views: list[str] = ["service_boundary"]
        if domain_entities or invariants_list:
            rec_views.append("domain_model")
        rec_views.append("business_process")
        if has_fsm:
            rec_views.append("state_diagrams")

        return {
            "name": self.name,
            "headline": headline,
            "inbound": {
                "public_services": pub_services,
                "public_roles": pub_roles,
            },
            "internal": {
                "private_services": priv_services,
                "private_roles": priv_roles,
                "entities": sorted(core_entities.keys()),
                "work_items": sorted(work_item_entities.keys()),
                "invariants": invariants_list,
            },
            "outbound": {
                "service_interfaces": ext_services,
                "agent_interfaces": ext_agents,
            },
            "recommended_views": rec_views,
        }

    def to_mermaid(self) -> dict[str, Any]:
        """Deterministically project this Ontology into Mermaid diagrams (zero hallucination).

        Returns 3 human-centric primary views:
        * ``service_boundary``  -- Left (Inbound public Service + counter Role) | Center (Core) | Right (Outbound deps)
        * ``domain_model``      -- Pure Entity classDiagram (+ [PK]/[masked]/[RLS] + BusinessInvariants; "" if stateless)
        * ``business_process``  -- Deterministic collaboration flow (triggers, AST WorkItems, FSM, dashed SOP delegation)
        Plus legacy keys (``overview``, ``class_diagram``, ``state_diagrams``) for full backward compatibility.
        """
        ov: list[str] = ["flowchart LR"]
        domain_entities = {k: v for k, v in self.entities.items() if k != "WorkItem"}
        domain_entity_names = set(domain_entities.keys())
        if domain_entities:
            ov.append('    subgraph ENT["强耦合 · Entity"]')
            for ename, ecls in domain_entities.items():
                pk = ecls.primary_key_name()
                ov.append(f'        E_{ename}["{ename} (pk: {pk})"]')
            ov.append("    end")
        if self.services:
            ov.append('    subgraph SRVS["符号主体 · Service (@op)"]')
            for sname, sspec in self.services.items():
                vis = "public" if sspec.public else "private"
                impl_tag = f" implements {','.join(sspec.implements)}" if sspec.implements else ""
                ov.append(f'        SV_{sname}["{sname} ({vis}{impl_tag})"]')
            ov.append("    end")
        if self.roles:
            ov.append('    subgraph ROLES["联结主体 · Role (@sop)"]')
            for rname, rspec in self.roles.items():
                vis = "public" if rspec.public else "private"
                ov.append(f'        R_{rname}["{rname} ({vis}, {len(rspec.sops)} SOP)"]')
            ov.append("    end")
        if self.service_interfaces:
            ov.append('    subgraph SVCS["外部依赖 · ServiceInterface (OpenAPI)"]')
            for sname, sspec in self.service_interfaces.items():
                ops = list(sspec.operations.values())
                if ops and all(op.readonly for op in ops):
                    ro_tag = "readonly"
                elif ops and any(op.readonly for op in ops):
                    ro_tag = "service + readonly"
                else:
                    ro_tag = "service"
                ov.append(f'        S_{sname}["{sname} ({ro_tag})"]')
            ov.append("    end")
        if self.agent_interfaces:
            ov.append('    subgraph AGENTS["外部依赖 · AgentInterface (A2A Card)"]')
            for aname, aspec in self.agent_interfaces.items():
                meta_tag = f"{aspec.trust} / {aspec.protocol}" if aspec.trust else aspec.protocol
                ov.append(f'        A_{aname}["{aname} ({meta_tag})"]')
            ov.append("    end")

        # Entity inheritance & Ref[T] edges
        for ename, ecls in domain_entities.items():
            parent = ecls.__oo_parent_entity__
            if parent is not None and parent.__name__ in domain_entities:
                ov.append(f"    E_{ename} -.->|inherits| E_{parent.__name__}")
            for ref_field, tgt_name in ecls.__oo_refs__.items():
                if tgt_name in domain_entities:
                    ov.append(f"    E_{ename} -->|{ref_field}| E_{tgt_name}")

        # Role -> Entity / Service governance edges
        for rname, rspec in self.roles.items():
            governed_entities: set[str] = set()
            governed_services: set[str] = set()
            for aspec in self.actions.values():
                if aspec.entity_cls is not None:
                    ename = aspec.entity_cls.__name__
                    if ename in domain_entities and (rname in aspec.roles or aspec.name in rspec.allowed_actions):
                        governed_entities.add(ename)
                elif aspec.service_cls is not None:
                    sname = aspec.service_cls.__name__
                    if sname in self.services and (rname in aspec.roles or aspec.name in rspec.allowed_actions):
                        governed_services.add(sname)
            for ename in sorted(governed_entities):
                ov.append(f"    R_{rname} -->|governs| E_{ename}")
            for sname in sorted(governed_services):
                ov.append(f"    R_{rname} -->|calls| SV_{sname}")

        # Role delegation edges to other Roles / ServiceInterfaces / AgentInterfaces
        for rname, rspec in self.roles.items():
            for tgt in rspec.can_delegate_to:
                if tgt in self.roles:
                    ov.append(f"    R_{rname} -->|WorkItem| R_{tgt}")
                elif tgt in self.service_interfaces:
                    sspec = self.service_interfaces[tgt]
                    ops = list(sspec.operations.values())
                    if ops and all(op.readonly for op in ops):
                        ov.append(f"    R_{rname} -.->|readonly| S_{tgt}")
                    else:
                        ov.append(f"    R_{rname} -->|WorkItem| S_{tgt}")
                elif tgt in self.agent_interfaces:
                    ov.append(f"    R_{rname} -->|WorkItem| A_{tgt}")

        # 2. Entity & Service Class Diagram
        cd: list[str] = ["classDiagram"]
        for ename, ecls in domain_entities.items():
            cd.append(f"    class {ename} {{")
            if issubclass(ecls, WorkItem):
                cd.append("        <<WorkItem>>")
            for fname, fmeta in ecls.__oo_own_fields__.items():
                tname = f"Ref_{fmeta.ref_target}" if fmeta.ref_target else getattr(fmeta.base_type, "__name__", "Any")
                tag = " [masked]" if fmeta.masked else (" [PK]" if fmeta.primary_key else "")
                cd.append(f"        +{tname} {fname}{tag}")
            for aspec in self.actions.values():
                if aspec.entity_cls is ecls and aspec.method_name:
                    cd.append(f"        +{aspec.method_name}()")
            cd.append("    }")
        for sname, sspec in self.services.items():
            cd.append(f"    class {sname} {{")
            cd.append(f"        <<{'public Service' if sspec.public else 'Service'}>>")
            for oname, ospec in sspec.operations.items():
                ro = " [readonly]" if ospec.readonly else ""
                cd.append(f"        +{oname}(){ro}")
            cd.append("    }")
        top_level_actions = sorted(
            aspec.name for aspec in self.actions.values() if aspec.entity_cls is None and aspec.service_cls is None
        )
        if top_level_actions:
            cd.append("    class DomainActions {")
            cd.append("        <<actions>>")
            for aname in top_level_actions:
                cd.append(f"        +{aname}()")
            cd.append("    }")
        for ename, ecls in domain_entities.items():
            parent = ecls.__oo_parent_entity__
            if parent is not None and parent.__name__ in self.entities:
                cd.append(f"    {parent.__name__} <|-- {ename}")
            for ref_field, tgt_name in ecls.__oo_refs__.items():
                if tgt_name in domain_entities:
                    cd.append(f"    {ename} --> {tgt_name} : {ref_field}")

        # 3. Per-Entity FSM State Diagrams (with Mermaid native Chinese state aliases)
        state_diagrams: dict[str, str] = {}
        for ename, ecls in domain_entities.items():
            trans = ecls.__oo_transitions__
            if not trans:
                continue
            sd: list[str] = ["stateDiagram-v2"]
            seen_states: list[str] = []
            for src, dsts in trans.items():
                if src not in seen_states:
                    seen_states.append(src)
                for dst in dsts:
                    if dst not in seen_states:
                        seen_states.append(dst)
            for st in seen_states:
                zh_st = self._mm_state_label(st, ecls)
                if zh_st != st:
                    sd.append(f'    state "{self._mm_sanitize(zh_st, max_len=20)}" as {st}')
            all_targets = {d for dsts in trans.values() for d in dsts}
            inits = [st for st in trans if st not in all_targets] or [next(iter(trans))]
            for st in inits:
                sd.append(f"    [*] --> {st}")
            for src, dsts in trans.items():
                if not dsts:
                    sd.append(f"    {src} --> [*]")
                else:
                    for dst in dsts:
                        sd.append(f"    {src} --> {dst}")
            state_diagrams[ename] = "\n".join(sd)

        # 4. Human-Centric View 1: Service & Boundary Model (Inbound | Core | Outbound)
        sb: list[str] = ["flowchart LR"]
        pub_services = {k: v for k, v in self.services.items() if v.public}
        priv_services = {k: v for k, v in self.services.items() if not v.public}
        pub_roles = {k: v for k, v in self.roles.items() if v.public}
        priv_roles = {k: v for k, v in self.roles.items() if not v.public}

        if pub_services or pub_roles:
            sb.append('    subgraph INBOUND["对外提供 · 服务窗口"]')
            for sname, sspec in pub_services.items():
                ops = list(sspec.operations.values())
                tag = "只读服务" if (ops and all(op.readonly for op in ops)) else "公开服务"
                s_disp = self._mm_short_title(sspec.description, fallback=sname, max_len=18)
                op_labels = [
                    self._mm_short_title(ospec.description, fallback=oname, max_len=14)
                    for oname, ospec in list(sspec.operations.items())[:3]
                ]
                op_names = "、".join(op_labels)
                if len(sspec.operations) > 3:
                    op_names += "…"
                op_suffix = f"<br/>{self._mm_sanitize(op_names, max_len=36)}" if op_names else ""
                sb.append(f'        PUB_S_{sname}["⚡ {s_disp}（{tag}）{op_suffix}"]')
            for rname, rspec in pub_roles.items():
                r_disp = self._mm_short_title(rspec.description, fallback=rname, max_len=18)
                sop_cnt = f" · {len(rspec.sops)} 条指引" if rspec.sops else ""
                sb.append(f'        PUB_R_{rname}["💬 {r_disp}（柜台岗位{sop_cnt}）"]')
            sb.append("    end")

        has_core = bool(priv_services or priv_roles or domain_entities)
        if has_core:
            sb.append(f'    subgraph CORE["业务系统核心 · {self._mm_sanitize(self.name, max_len=30)}"]')
            for sname, sspec in priv_services.items():
                s_disp = self._mm_short_title(sspec.description, fallback=sname, max_len=18)
                sb.append(f'        INT_S_{sname}["⚙ {s_disp}（内部服务）"]')
            for rname, rspec in priv_roles.items():
                r_disp = self._mm_short_title(rspec.description, fallback=rname, max_len=18)
                sop_cnt = f" · {len(rspec.sops)} 条指引" if rspec.sops else ""
                sb.append(f'        INT_R_{rname}["👤 {r_disp}（内部岗位{sop_cnt}）"]')
            if domain_entities:
                ent_labels = [self._mm_entity_label(ecls) for ecls in domain_entities.values()]
                ent_preview = " · ".join(ent_labels[:4]) + (" …" if len(ent_labels) > 4 else "")
                inv_line = f"<br/>{len(self.invariants)} 条业务红线" if self.invariants else ""
                sb.append(f'        DOM_CORE[("📦 领域模型<br/>{ent_preview}{inv_line}")]')
            sb.append("    end")

        if self.service_interfaces or self.agent_interfaces:
            sb.append('    subgraph OUTBOUND["外部依赖 · 系统与协作者"]')
            for sname, sspec in self.service_interfaces.items():
                ops = list(sspec.operations.values())
                ro_tag = "外部只读" if (ops and all(op.readonly for op in ops)) else "外部系统"
                s_disp = self._mm_short_title(sspec.description, fallback=sname, max_len=18)
                sb.append(f'        EXT_S_{sname}["🔌 {s_disp}（{ro_tag}）"]')
            for aname, aspec in self.agent_interfaces.items():
                a_disp = self._mm_short_title(aspec.description, fallback=aname, max_len=18)
                if aspec.trust == "organ":
                    sb.append(f'        EXT_A_{aname}["🏢 {a_disp}（自有外部终端）"]')
                elif aspec.trust == "counterparty":
                    sb.append(f'        EXT_A_{aname}["🤝 {a_disp}（外部对手方）"]')
                else:
                    sb.append(f'        EXT_A_{aname}["🤖 {a_disp}（外部协作者）"]')
            sb.append("    end")

        def _sb_op_label(target: str, op_name: str) -> str:
            if not op_name:
                return "派单协作"
            if target in self.agent_interfaces:
                sk = next((s for s in self.agent_interfaces[target].skills if s.name == op_name), None)
                if sk is not None and self._has_cjk(sk.description):
                    return f"派单：{self._mm_short_title(sk.description, fallback=op_name, max_len=18)}"
            if target in self.service_interfaces:
                ospec = self.service_interfaces[target].operations.get(op_name)
                if ospec is not None and self._has_cjk(ospec.description):
                    return f"同步：{self._mm_short_title(ospec.description, fallback=op_name, max_len=18)}"
            return f"协作任务：{self._mm_sanitize(op_name, max_len=24)}"

        def _sb_target_node(target: str) -> str | None:
            if target in pub_roles:
                return f"PUB_R_{target}"
            if target in priv_roles:
                return f"INT_R_{target}"
            if target in pub_services:
                return f"PUB_S_{target}"
            if target in priv_services:
                return f"INT_S_{target}"
            if target in self.service_interfaces:
                return f"EXT_S_{target}"
            if target in self.agent_interfaces:
                return f"EXT_A_{target}"
            return None

        sb_edges: list[str] = []
        sb_edge_set: set[str] = set()

        def _add_sb_edge(line: str) -> None:
            if line not in sb_edge_set:
                sb_edge_set.add(line)
                sb_edges.append(line)

        # Precompute AST WorkItem + ServiceOutbox dispatches and touched entities per Service & Action
        action_dispatches: dict[str, list[tuple[str, str]]] = {}
        action_entities: dict[str, list[str]] = {}
        for aname, aspec in self.actions.items():
            disps = list(self._extract_workitem_dispatches(aspec.fn))
            for pair in self._extract_service_outbox_dispatches(aspec.fn):
                if pair not in disps:
                    disps.append(pair)
            action_dispatches[aname] = disps
            touched = self._extract_touched_entities(aspec.fn, domain_entity_names)
            if aspec.entity_cls is not None and aspec.entity_cls.__name__ in domain_entity_names:
                if aspec.entity_cls.__name__ not in touched:
                    touched.insert(0, aspec.entity_cls.__name__)
            action_entities[aname] = touched

        service_dispatches: dict[str, list[tuple[str, str]]] = {}
        for sname, sspec in self.services.items():
            snode = f"PUB_S_{sname}" if sspec.public else f"INT_S_{sname}"
            svc_wi: list[tuple[str, str]] = []
            touches_dom = False
            for oname, ospec in sspec.operations.items():
                disps = list(self._extract_workitem_dispatches(ospec.fn))
                for pair in self._extract_service_outbox_dispatches(ospec.fn):
                    if pair not in disps:
                        disps.append(pair)
                for pair in disps:
                    if pair not in svc_wi:
                        svc_wi.append(pair)
                if self._extract_touched_entities(ospec.fn, domain_entity_names):
                    touches_dom = True
            service_dispatches[sname] = svc_wi
            if domain_entities and touches_dom:
                _add_sb_edge(f"    {snode} --> DOM_CORE")
            for tgt, op_lbl in svc_wi:
                tnode = _sb_target_node(tgt)
                if tnode:
                    edge_lbl = _sb_op_label(tgt, op_lbl)
                    _add_sb_edge(f"    {snode} -->|{edge_lbl}| {tnode}")

        # Emit AST-detected WorkItem edges from Entity/@onto.action -> outbound targets
        if domain_entities:
            for aname, aspec in self.actions.items():
                if aspec.service_cls is not None:
                    continue
                for tgt, op_lbl in action_dispatches.get(aname, ()):
                    tnode = _sb_target_node(tgt)
                    if tnode:
                        edge_lbl = _sb_op_label(tgt, op_lbl)
                        _add_sb_edge(f"    DOM_CORE -->|{edge_lbl}| {tnode}")

        for rname, rspec in self.roles.items():
            rnode = f"PUB_R_{rname}" if rspec.public else f"INT_R_{rname}"
            gov_dom = False
            gov_svcs: set[str] = set()
            for aspec in self.actions.values():
                if aspec.entity_cls is not None:
                    ename = aspec.entity_cls.__name__
                    if ename in domain_entities and (rname in aspec.roles or aspec.name in rspec.allowed_actions):
                        gov_dom = True
                elif aspec.service_cls is not None:
                    sname = aspec.service_cls.__name__
                    if sname in self.services and (rname in aspec.roles or aspec.name in rspec.allowed_actions):
                        gov_svcs.add(sname)
                elif domain_entities and (rname in aspec.roles or aspec.name in rspec.allowed_actions):
                    gov_dom = True
            for sname in sorted(gov_svcs):
                snode = f"PUB_S_{sname}" if self.services[sname].public else f"INT_S_{sname}"
                _add_sb_edge(f"    {rnode} -->|调用| {snode}")
            if gov_dom and domain_entities:
                _add_sb_edge(f"    {rnode} -->|操作| DOM_CORE")
            for tgt in rspec.can_delegate_to:
                tnode = _sb_target_node(tgt)
                if not tnode:
                    continue
                if tgt in self.service_interfaces:
                    ops = list(self.service_interfaces[tgt].operations.values())
                    if ops and all(op.readonly for op in ops):
                        _add_sb_edge(f"    {rnode} -.->|只读查询| {tnode}")
                        continue
                _add_sb_edge(f"    {rnode} -.->|委派| {tnode}")

        sb.extend(sb_edges)

        # 5. Human-Centric View 2: Pure Domain Model (Chinese-first classDiagram + BusinessInvariants)
        if not domain_entities and not self.invariants and not top_level_actions:
            domain_model_str = ""
        else:
            dm: list[str] = ["classDiagram"]
            for ename, ecls in domain_entities.items():
                ent_lbl = self._mm_entity_label(ecls)
                if ent_lbl != ename:
                    dm.append(f'    class {ename}["{ent_lbl}"] {{')
                else:
                    dm.append(f"    class {ename} {{")
                if issubclass(ecls, WorkItem):
                    dm.append("        <<协作待办>>")
                for fname, fmeta in ecls.__oo_own_fields__.items():
                    tname = self._mm_type_label(fmeta, domain_entities)
                    f_disp = self._mm_class_member_name(fmeta.description, fallback=fname, max_len=14)
                    tags: list[str] = []
                    if fmeta.primary_key:
                        tags.append("主键")
                    if fmeta.masked:
                        tags.append("脱敏")
                    if fmeta.rls_tag:
                        tags.append("数据范围")
                    tag_str = "".join(f" [{t}]" for t in tags)
                    dm.append(f"        +{tname} {f_disp}{tag_str}")
                for aspec in self.actions.values():
                    if aspec.entity_cls is ecls and aspec.method_name:
                        m_disp = self._mm_class_member_name(
                            aspec.description, fallback=aspec.method_name, max_len=16
                        )
                        dm.append(f"        +{m_disp}()")
                dm.append("    }")
            if top_level_actions:
                dm.append('    class DomainActions["领域动作"] {')
                dm.append("        <<领域动作>>")
                for aname in top_level_actions:
                    aspec_t = self.actions.get(aname)
                    a_disp = self._mm_class_member_name(
                        aspec_t.description if aspec_t else None, fallback=aname, max_len=18
                    )
                    dm.append(f"        +{a_disp}()")
                dm.append("    }")
            if self.invariants:
                dm.append('    class BusinessInvariants["业务红线"] {')
                dm.append("        <<业务红线>>")
                for idx, (iname, ispec) in enumerate(self.invariants.items(), start=1):
                    if self._has_cjk(ispec.description):
                        safe_desc = self._mm_sanitize(ispec.description, max_len=36).replace(":", "：")
                        dm.append(f"        +红线{idx} {safe_desc}")
                    else:
                        safe_code = re.sub(r"[^A-Za-z0-9_]", "_", ispec.code or iname)
                        safe_desc = self._mm_sanitize(ispec.description, max_len=36).replace(":", "：")
                        dm.append(f"        +{safe_code} {safe_desc}")
                dm.append("    }")
            for ename, ecls in domain_entities.items():
                parent = ecls.__oo_parent_entity__
                if parent is not None and parent.__name__ in domain_entities:
                    dm.append(f"    {parent.__name__} <|-- {ename}")
                for ref_field, tgt_name in ecls.__oo_refs__.items():
                    if tgt_name in domain_entities:
                        ref_meta = ecls.__oo_fields__.get(ref_field)
                        ref_lbl = self._mm_class_member_name(
                            ref_meta.description if ref_meta else None, fallback=ref_field, max_len=14
                        )
                        dm.append(f"    {ename} --> {tgt_name} : {ref_lbl}")
            domain_model_str = "\n".join(dm)

        # 6. Human-Centric View 3: Deterministic UML Swimlane Activity Diagram (flowchart TB)
        bp_str = self._build_business_process_swimlane(
            domain_entities=domain_entities,
            action_dispatches=action_dispatches,
            pub_services=pub_services,
            pub_roles=pub_roles,
        )

        return {
            "service_boundary": "\n".join(sb),
            "domain_model": domain_model_str,
            "business_process": bp_str,
            "overview": "\n".join(ov),
            "class_diagram": "\n".join(cd),
            "state_diagrams": state_diagrams,
        }

    def _build_business_process_swimlane(
        self,
        *,
        domain_entities: Mapping[str, type[Entity]],
        action_dispatches: Mapping[str, list[tuple[str, str]]],
        pub_services: Mapping[str, ServiceSpec],
        pub_roles: Mapping[str, RoleSpec],
    ) -> str:
        """Build a 100% deterministic UML Swimlane Activity Diagram (``flowchart TB``) from PIM + AST."""
        wi_names = self._workitem_class_names()
        non_wi_entities = {k: v for k, v in domain_entities.items() if k not in wi_names}

        # Filter out WorkItem methods, unchanged inherited entity methods, and Service-private entity helpers
        active_actions: dict[str, ActionSpec] = {}
        for aname, aspec in self.actions.items():
            if aspec.entity_cls is not None:
                if aspec.entity_cls.__name__ in wi_names:
                    continue
                # Skip inherited entity action if identical to parent's action
                parent = aspec.entity_cls.__oo_parent_entity__
                if parent is not None and aspec.method_name:
                    p_key = f"{parent.__name__}.{aspec.method_name}"
                    p_spec = self.actions.get(p_key)
                    if p_spec is not None and getattr(p_spec.fn, "__code__", None) is getattr(aspec.fn, "__code__", None):
                        continue
                # Skip internal helper actions callable ONLY by Service classes (represented via the Service.@op)
                if aspec.roles and all(r in self.services for r in aspec.roles):
                    any_role_allows = any(aname in rspec.allowed_actions for rspec in self.roles.values())
                    if not any_role_allows:
                        continue
            active_actions[aname] = aspec

        # Extract deterministic AST + FSM semantics per active action
        semantics: dict[str, dict[str, Any]] = {
            aname: self._extract_action_semantics(aspec, domain_entities)
            for aname, aspec in active_actions.items()
        }

        # Swimlane registry: lane_id -> (title, list_of_node_decls, set_of_node_ids)
        lanes: dict[str, tuple[str, list[str], set[str]]] = {}

        def _ensure_lane(lane_id: str) -> str:
            if lane_id in lanes:
                return lane_id
            if lane_id == "PUB_SVC":
                title = "泳道：⚡ 公开服务接口"
            elif lane_id == "CORE_FLOW":
                title = f"泳道：⚙ {self._mm_sanitize(self.name, max_len=24)}"
            elif lane_id in self.roles:
                rspec = self.roles[lane_id]
                icon = "💬" if rspec.public else "👤"
                kind = "柜台岗位" if rspec.public else "内部岗位"
                disp = self._mm_short_title(rspec.description, fallback=lane_id, max_len=16)
                title = f"泳道：{icon} {disp} ({kind})"
            elif lane_id in self.agent_interfaces:
                aspec_a = self.agent_interfaces[lane_id]
                if aspec_a.trust == "organ":
                    icon, kind = "🏢", "自有外部终端"
                elif aspec_a.trust == "counterparty":
                    icon, kind = "🤝", "外部对手方"
                else:
                    icon, kind = "🤖", "外部 Agent"
                disp = self._mm_short_title(aspec_a.description, fallback=lane_id, max_len=16)
                title = f"泳道：{icon} {disp} ({kind})"
            elif lane_id in self.service_interfaces:
                sspec_i = self.service_interfaces[lane_id]
                ops = list(sspec_i.operations.values())
                s_tag = "外部只读" if (ops and all(op.readonly for op in ops)) else "外部服务"
                disp = self._mm_short_title(sspec_i.description, fallback=lane_id, max_len=16)
                title = f"泳道：🔌 {disp} ({s_tag})"
            else:
                title = f"泳道：{lane_id}"
            lanes[lane_id] = (title, [], set())
            return lane_id

        def _add_lane_node(lane_id: str, nid: str, decl: str) -> None:
            _ensure_lane(lane_id)
            _, decls, seen_ids = lanes[lane_id]
            if nid not in seen_ids:
                seen_ids.add(nid)
                decls.append(decl)

        # Resolve primary swimlane owner for each active action
        action_lane: dict[str, str] = {}
        action_nid: dict[str, str] = {}
        for aname, aspec in active_actions.items():
            # Prefer external AgentInterface when explicitly listed in action.roles (e.g. FieldTechnicianOrgan)
            ext_actor = next((r for r in aspec.roles if r in self.agent_interfaces), None)
            if ext_actor:
                lane = ext_actor
            else:
                role_match = next(
                    (
                        rname
                        for rname, rspec in self.roles.items()
                        if rname in aspec.roles or aname in rspec.allowed_actions
                    ),
                    None,
                )
                if role_match:
                    lane = role_match
                elif aspec.service_cls is not None and aspec.service_cls.__name__ in pub_services:
                    lane = "PUB_SVC"
                else:
                    lane = "CORE_FLOW"

            action_lane[aname] = lane
            nid = self._mm_id("BP_OP", aname)
            action_nid[aname] = nid
            sem = semantics[aname]

            # Human-readable action title (prefer Chinese description clause, fallback to identifier)
            action_title = self._mm_short_title(aspec.description, fallback=aname, max_len=28)
            # Clean any embedded English state words if Chinese title already expresses creation
            sub_parts: list[str] = []
            if sem["transitions"]:
                _, f_sts, t_st = sem["transitions"][0]
                t_zh = self._mm_state_label(t_st)
                if f_sts and len(f_sts) == 1:
                    sub_parts.append(f"{self._mm_state_label(f_sts[0])} → {t_zh}")
                elif f_sts and len(f_sts) > 1:
                    f_zhs = [self._mm_state_label(s) for s in f_sts[:2]]
                    sub_parts.append(f"{'/'.join(f_zhs)}{'…' if len(f_sts) > 2 else ''} → {t_zh}")
                else:
                    sub_parts.append(f"→ {t_zh}")
            elif sem["creates"]:
                c_ent, c_st = sem["creates"][0]
                if c_st:
                    sub_parts.append(f"初始状态：{self._mm_state_label(c_st)}")
                elif not re.search(r"[\u4e00-\u9fff]", action_title):
                    sub_parts.append(f"创建 {c_ent}")
            label = f"⚡ {action_title}" + (f"<br/>{' · '.join(sub_parts)}" if sub_parts else "")
            _add_lane_node(lane, nid, f'{nid}["{label}"]')

        # Public readonly Service.@op nodes (not in self.actions, live in PUB_SVC lane)
        pub_ro_nids: list[str] = []
        for sname, sspec in pub_services.items():
            for oname, ospec in sspec.operations.items():
                if not ospec.readonly:
                    continue
                full_name = f"{sname}.{oname}"
                nid = self._mm_id("BP_OP", full_name)
                ro_desc = ospec.description if (ospec.description and ospec.description.strip() != oname) else ""
                ro_title = self._mm_short_title(ro_desc, fallback=full_name, max_len=28)
                _add_lane_node("PUB_SVC", nid, f'{nid}["⚡ {ro_title} (只读)"]')
                pub_ro_nids.append(nid)

        # Ensure every declared Role has its swimlane + SOP trigger card (if SOP declared)
        role_sop_nid: dict[str, str] = {}
        for rname, rspec in self.roles.items():
            _ensure_lane(rname)
            if rspec.sops:
                first_trigger = self._mm_sanitize(rspec.sops[0].trigger or rspec.sops[0].name, max_len=28)
                sop_id = self._mm_id("BP_SOP", rname)
                _add_lane_node(rname, sop_id, f'{sop_id}["📋 岗位指引：{first_trigger}"]')
                role_sop_nid[rname] = sop_id

        # Build edges + track graph degrees for clean start/end wiring
        bp_edges: list[str] = []
        bp_edge_set: set[str] = set()
        in_degree: dict[str, int] = {nid: 0 for nid in action_nid.values()}
        dispatched_lane_pairs: set[tuple[str, str]] = set()  # (source_action, target_lane)
        final_nodes: list[str] = []

        def _add_bp_edge(src: str, arrow: str, dst: str, *, count_in_degree: bool = True) -> None:
            line = f"    {src} {arrow} {dst}"
            if line not in bp_edge_set:
                bp_edge_set.add(line)
                bp_edges.append(line)
                if count_in_degree and dst in in_degree:
                    in_degree[dst] += 1

        # A. Prerequisite entity creation chain: action A creates E -> action B requires E
        creators_by_entity: dict[str, list[str]] = {}
        for aname, sem in semantics.items():
            for ent_name, _ in sem["creates"]:
                creators_by_entity.setdefault(ent_name, []).append(aname)
        for aname, sem in semantics.items():
            for req_ent in sem["requires"]:
                if any(c_ent == req_ent for c_ent, _ in sem["creates"]):
                    continue
                for creator in creators_by_entity.get(req_ent, ()):
                    if creator != aname and not semantics[creator]["transitions"]:
                        _add_bp_edge(action_nid[creator], "-->", action_nid[aname])

        # B. FSM state-based progression chain (producers[(E, state)] -> consumers[(E, state)])
        producers: dict[tuple[str, str], list[str]] = {}
        consumers: dict[tuple[str, str], list[str]] = {}
        for aname, sem in semantics.items():
            for ent_name, init_st in sem["creates"]:
                if init_st and ent_name in non_wi_entities and non_wi_entities[ent_name].__oo_transitions__:
                    producers.setdefault((ent_name, init_st), []).append(aname)
            for ent_name, from_sts, to_st in sem["transitions"]:
                producers.setdefault((ent_name, to_st), []).append(aname)
                for f_st in from_sts:
                    consumers.setdefault((ent_name, f_st), []).append(aname)

        def _find_agent_skill(aspec_a: AgentInterfaceSpec, op_lbl: str) -> SkillSpec | None:
            return next((s for s in aspec_a.skills if s.name == op_lbl), None)

        def _wi_handoff_label(target: str, op_lbl: str) -> str:
            if target in self.agent_interfaces:
                sk = _find_agent_skill(self.agent_interfaces[target], op_lbl)
                if sk and sk.description:
                    short = self._mm_short_title(sk.description, fallback="", max_len=12)
                    if short and re.search(r"[\u4e00-\u9fff]", short) and not re.search(r"[A-Za-z_]{4,}", short):
                        return f"异步派单：{short}"
                return "异步派单"
            if target in self.service_interfaces:
                op_s = self.service_interfaces[target].operations.get(op_lbl)
                if op_s and op_s.description:
                    short = self._mm_short_title(op_s.description, fallback="", max_len=12)
                    if short and re.search(r"[\u4e00-\u9fff]", short):
                        return f"异步通知：{short}"
                return "异步通知"
            return "异步交接"

        for (ent_name, state), prod_list in producers.items():
            cons_list = consumers.get((ent_name, state), [])
            for prod in prod_list:
                prod_disps = action_dispatches.get(prod, [])
                for cons in cons_list:
                    if prod == cons:
                        continue
                    cons_lane = action_lane[cons]
                    # Check if prod dispatches a WorkItem directly to cons's swimlane!
                    matching_wi = next((op_lbl for tgt, op_lbl in prod_disps if tgt == cons_lane), None)
                    if matching_wi is not None:
                        lbl = _wi_handoff_label(cons_lane, matching_wi)
                        _add_bp_edge(action_nid[prod], f"==>|{lbl}|", action_nid[cons])
                        dispatched_lane_pairs.add((prod, cons_lane))
                    else:
                        _add_bp_edge(action_nid[prod], "-->", action_nid[cons])

        # C. Optional in-place updates (e.g., RepairTicket.update_ticket on open)
        for aname, sem in semantics.items():
            for ent_name, guarded_sts in sem["updates"]:
                attached = False
                for g_st in guarded_sts:
                    for prod in producers.get((ent_name, g_st), ()):
                        if prod != aname:
                            _add_bp_edge(action_nid[prod], "-.->|可选更新|", action_nid[aname])
                            attached = True
                if not attached:
                    for creator in creators_by_entity.get(ent_name, ()):
                        if creator != aname:
                            _add_bp_edge(action_nid[creator], "-.->|可选更新|", action_nid[aname])

        # D. Terminal UML double-circle end nodes for FSM terminal states
        for aname, sem in semantics.items():
            for ent_name, _, to_st in sem["transitions"]:
                ecls = non_wi_entities.get(ent_name)
                if ecls is not None and ecls.__oo_transitions__ and to_st in ecls.__oo_transitions__:
                    if len(ecls.__oo_transitions__[to_st]) == 0:
                        end_nid = self._mm_id("BP_END", f"{ent_name}_{to_st}")
                        end_zh = self._mm_state_label(to_st)
                        _add_lane_node(action_lane[aname], end_nid, f'{end_nid}(("结束<br/>{end_zh}"))')
                        _add_bp_edge(action_nid[aname], "-->", end_nid)
                        if end_nid not in final_nodes:
                            final_nodes.append(end_nid)

        # E. Outbound AST WorkItem handoffs that did not connect to an in-ontology callback action
        role_hard_targets: dict[str, set[str]] = {}
        for aname, disps in action_dispatches.items():
            if aname not in action_nid:
                continue
            src_lane = action_lane[aname]
            for tgt, op_lbl in disps:
                role_hard_targets.setdefault(src_lane, set()).add(tgt)
                if (aname, tgt) in dispatched_lane_pairs:
                    continue
                if tgt in self.roles or tgt in self.agent_interfaces or tgt in self.service_interfaces:
                    recv_nid = self._mm_id("BP_RECV", f"{tgt}_{op_lbl or 'workitem'}")
                    if tgt in self.service_interfaces:
                        sspec_i = self.service_interfaces[tgt]
                        ops = list(sspec_i.operations.values())
                        s_tag = "外部只读" if (ops and all(op.readonly for op in ops)) else "外部服务"
                        disp_t = self._mm_short_title(sspec_i.description, fallback=tgt, max_len=16)
                        op_s = sspec_i.operations.get(op_lbl)
                        op_disp = self._mm_short_title(op_s.description if op_s else "", fallback=op_lbl, max_len=16) if op_lbl else ""
                        recv_lbl = f"🔌 {disp_t} ({s_tag})" + (f"<br/>{op_disp}" if op_disp else "")
                    elif tgt in self.agent_interfaces:
                        aspec_a = self.agent_interfaces[tgt]
                        a_icon = "🏢" if aspec_a.trust == "organ" else ("🤝" if aspec_a.trust == "counterparty" else "🤖")
                        disp_t = self._mm_short_title(aspec_a.description, fallback=tgt, max_len=16)
                        sk = _find_agent_skill(aspec_a, op_lbl)
                        sk_disp = self._mm_short_title(sk.description if sk else "", fallback=op_lbl, max_len=16) if op_lbl else ""
                        recv_lbl = f"{a_icon} {disp_t}" + (f"<br/>接收：{sk_disp}" if sk_disp else "")
                    else:
                        disp_t = self._mm_short_title(self.roles[tgt].description, fallback=tgt, max_len=16)
                        recv_lbl = f"📨 {disp_t}" + (f"<br/>{op_lbl}" if op_lbl else "")
                    _add_lane_node(tgt, recv_nid, f'{recv_nid}["{recv_lbl}"]')
                    lbl = _wi_handoff_label(tgt, op_lbl)
                    _add_bp_edge(action_nid[aname], f"==>|{lbl}|", recv_nid)
                    if tgt in self.agent_interfaces and src_lane in self.roles:
                        reply_target_nid = role_sop_nid.get(src_lane) or action_nid[aname]
                        _add_bp_edge(recv_nid, "-.->|回执回报|", reply_target_nid, count_in_degree=False)

        # F. Dashed SOP-level delegation / readonly reference edges (only for targets without hard WorkItem edge)
        def _lane_anchor(lane_id: str) -> str:
            if lane_id in role_sop_nid:
                return role_sop_nid[lane_id]
            if lane_id in lanes and lanes[lane_id][2]:
                return next(iter(lanes[lane_id][2]))
            nid = self._mm_id("BP_EXT", lane_id)
            if lane_id in self.service_interfaces:
                sspec_i = self.service_interfaces[lane_id]
                ops = list(sspec_i.operations.values())
                s_tag = "外部只读" if (ops and all(op.readonly for op in ops)) else "外部服务"
                disp = self._mm_short_title(sspec_i.description, fallback=lane_id, max_len=16)
                _add_lane_node(lane_id, nid, f'{nid}["🔌 {disp} ({s_tag})"]')
            elif lane_id in self.agent_interfaces:
                aspec_a = self.agent_interfaces[lane_id]
                if aspec_a.trust == "organ":
                    a_icon, a_tag = "🏢", "自有外部终端"
                elif aspec_a.trust == "counterparty":
                    a_icon, a_tag = "🤝", "外部对手方"
                else:
                    a_icon, a_tag = "🤖", "外部 Agent"
                disp = self._mm_short_title(aspec_a.description, fallback=lane_id, max_len=16)
                _add_lane_node(lane_id, nid, f'{nid}["{a_icon} {disp} ({a_tag})"]')
            else:
                disp = self._mm_short_title(self.roles[lane_id].description, fallback=lane_id, max_len=16) if lane_id in self.roles else lane_id
                _add_lane_node(lane_id, nid, f'{nid}["👤 {disp}"]')
            return nid

        for rname, rspec in self.roles.items():
            # Connect role's SOP card gently to its first root action inside the lane (if any)
            lane_root_ops = [
                action_nid[aname]
                for aname, lname in action_lane.items()
                if lname == rname and in_degree.get(action_nid[aname], 0) == 0
            ]
            if rname in role_sop_nid and lane_root_ops:
                _add_bp_edge(role_sop_nid[rname], "-.->", lane_root_ops[0], count_in_degree=False)

            r_anchor = _lane_anchor(rname)
            hard_tgts = role_hard_targets.get(rname, set())
            for tgt in rspec.can_delegate_to:
                if tgt in hard_tgts:
                    continue
                if tgt not in self.roles and tgt not in self.service_interfaces and tgt not in self.agent_interfaces:
                    continue
                t_anchor = _lane_anchor(tgt)
                if tgt in self.service_interfaces:
                    ops = list(self.service_interfaces[tgt].operations.values())
                    if ops and all(op.readonly for op in ops):
                        _add_bp_edge(r_anchor, "-.->|只读参考|", t_anchor)
                        continue
                _add_bp_edge(r_anchor, "-.->|可委派 / SOP|", t_anchor)

        # G. Top-level Entry node (EXT_USER for public ontologies, UML Start circle otherwise)
        top_lines: list[str] = ["flowchart TB"]
        if pub_services or pub_roles:
            top_lines.append('    EXT_USER(["🌐 外部调用方 / 客户"])')
            for ro_nid in pub_ro_nids:
                _add_bp_edge("EXT_USER", "-->", ro_nid)
            for aname, aspec in active_actions.items():
                if aspec.service_cls is not None and aspec.service_cls.__name__ in pub_services:
                    svc_s = self.services.get(aspec.service_cls.__name__)
                    op_s = svc_s.operations.get(aspec.method_name or "") if svc_s else None
                    if op_s is not None and op_s.public:
                        _add_bp_edge("EXT_USER", "-->", action_nid[aname])
            for rname in pub_roles:
                _add_bp_edge("EXT_USER", "-->", _lane_anchor(rname))
        else:
            root_nids = [nid for nid, deg in in_degree.items() if deg == 0]
            if root_nids:
                top_lines.append('    BP_START(("●"))')
                for rnid in root_nids:
                    _add_bp_edge("BP_START", "-->", rnid)

        # Emit swimlanes in clean deterministic order (PUB_SVC -> public roles -> internal roles -> CORE_FLOW -> external)
        ordered_lane_ids: list[str] = []
        if "PUB_SVC" in lanes:
            ordered_lane_ids.append("PUB_SVC")
        for rname in self.roles:
            if rname in lanes and self.roles[rname].public:
                ordered_lane_ids.append(rname)
        for rname in self.roles:
            if rname in lanes and not self.roles[rname].public:
                ordered_lane_ids.append(rname)
        if "CORE_FLOW" in lanes:
            ordered_lane_ids.append("CORE_FLOW")
        for lid in lanes:
            if lid not in ordered_lane_ids:
                ordered_lane_ids.append(lid)

        for lid in ordered_lane_ids:
            title, decls, _ = lanes[lid]
            if not decls:
                continue
            top_lines.append(f'    subgraph {self._mm_id("LANE", lid)}["{title}"]')
            for decl in decls:
                top_lines.append(f"        {decl}")
            top_lines.append("    end")

        top_lines.extend(bp_edges)
        if final_nodes:
            top_lines.append("    classDef finalNode stroke-width:3px;")
            top_lines.append(f"    class {','.join(final_nodes)} finalNode;")

        return "\n".join(top_lines)

    def is_role_allowed(
        self,
        role: str,
        spec: ActionSpec,
        *,
        role_spec: RoleSpec | None = None,
    ) -> bool:
        if role == "admin":
            return True
        if role in spec.roles:
            return True
        if role_spec is not None and spec.name in role_spec.allowed_actions:
            return True
        # Public Service @op(roles=()) is explicitly exposed to external/public callers
        if not spec.roles and spec.service_cls is not None and spec.method_name is not None:
            svc_spec = self.services.get(spec.service_cls.__name__)
            op_spec = svc_spec.operations.get(spec.method_name) if svc_spec else None
            if svc_spec is not None and svc_spec.public and op_spec is not None and op_spec.public:
                return True
        # Built-in WorkItem lifecycle actions are strictly scoped by to_target/from_role in engine.execute()
        if (
            not spec.roles
            and spec.entity_cls is not None
            and issubclass(spec.entity_cls, WorkItem)
            and spec.method_name in ("start", "release", "complete", "reject", "cancel")
        ):
            return True
        return False

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "entities": {
                ename: {
                    "table": ecls.__oo_tablename__,
                    "primary_key": ecls.primary_key_name(),
                    "parent": ecls.__oo_parent_entity__.__name__ if ecls.__oo_parent_entity__ else None,
                    "refs": dict(ecls.__oo_refs__),
                    "transitions": dict(ecls.__oo_transitions__),
                    "masked_fields": sorted(ecls.__oo_masked__),
                    "indexed_fields": sorted(ecls.__oo_indexed__),
                    "rls_fields": sorted(ecls.__oo_rls__),
                    **(
                        {"result_schema": ecls.result_schema()}
                        if issubclass(ecls, WorkItem) and ecls.result_schema() is not None
                        else {}
                    ),
                }
                for ename, ecls in self.entities.items()
            },
            "services": {
                sname: {
                    "description": sspec.description,
                    "public": sspec.public,
                    "implements": list(sspec.implements),
                    "operations": {
                        oname: {
                            "readonly": ospec.readonly,
                            "webhook": ospec.is_webhook,
                            "roles": list(ospec.roles),
                            "description": ospec.description,
                            "inputSchema": ospec.input_schema(),
                            "outputSchema": ospec.output_schema(),
                        }
                        for oname, ospec in sspec.operations.items()
                    },
                }
                for sname, sspec in self.services.items()
            },
            "roles": {
                rname: {
                    "description": rspec.description,
                    "public": rspec.public,
                    "implements": list(rspec.implements),
                    "allowed_actions": list(rspec.allowed_actions),
                    "can_delegate_to": list(rspec.can_delegate_to),
                    "sops": [
                        {
                            "name": s.name,
                            "trigger": s.trigger,
                            "implements": s.implements,
                            "instructions": s.instructions,
                        }
                        for s in rspec.sops
                    ],
                }
                for rname, rspec in self.roles.items()
            },
            "service_interfaces": self.export_openapi(),
            "agent_interfaces": self.export_agent_cards(),
            "public_openapi": self.export_public_openapi(),
            "public_agent_cards": self.export_public_agent_cards(),
            "actions": {aname: aspec.to_mcp_tool() for aname, aspec in self.actions.items()},
            "invariants": {
                iname: {"code": ispec.code, "description": ispec.description}
                for iname, ispec in self.invariants.items()
            },
            "schedules": {
                sname: {
                    "action": sspec.action_name,
                    "interval_seconds": sspec.interval_seconds,
                    "role": sspec.role,
                    "rls_tags": dict(sspec.rls_tags),
                    "description": sspec.description,
                }
                for sname, sspec in self.schedules.items()
            },
            "overview_brief": self._build_overview_brief(),
        }
