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
from contextvars import ContextVar
from dataclasses import dataclass, field as _dc_field, replace as _dc_replace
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
from .objectives import ObjectiveSpec, collect_role_objectives

from .errors import GovernanceViolationError, InvariantError, PermissionDeniedError, SideChannelViolationError
from .stereotypes import (
    AlignmentStrategy,
    EntityKind,
    LEDGER_NUMERIC_FIELD_TOKENS as _LEDGER_NUMERIC_FIELD_TOKENS,
    MASTER_LIFECYCLE_STATES as _MASTER_LIFECYCLE_STATES,
    MasterArchetype,
    VALID_ENTITY_KINDS as _VALID_ENTITY_KINDS,
    VALID_MASTER_ARCHETYPES as _VALID_MASTER_ARCHETYPES,
    infer_entity_kind,
    master_alignment_strategy,
    normalize_entity_stereotype,
    validate_kpi_op as _validate_kpi_op,
)

_UNSET = object()
TEntity = TypeVar("TEntity", bound="Entity")
_TX_STATUS_WRITE_LOG: ContextVar[list[tuple[Any, str, Any, Any]] | None] = ContextVar(
    "oo_tx_status_write_log", default=None
)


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


_VOLATILE_DIFF_FIELDS = frozenset(
    {
        "created_at",
        "updated_at",
        "effective_from",
        "effective_to",
        "opened_at",
        "submitted_at",
        "declared_at",
        "audited_at",
        "approved_at",
        "published_at",
        "closed_at",
        "cancelled_at",
        "confirmed_at",
        "retired_at",
        "recorded_at",
        "frozen_at",
        "unfrozen_at",
    }
)


def _is_iso_datetime_value(val: Any) -> bool:
    if isinstance(val, datetime):
        return True
    if not isinstance(val, str) or len(val) < 19 or ("T" not in val and " " not in val):
        return False
    try:
        datetime.fromisoformat(val.replace("Z", "+00:00"))
        return True
    except ValueError:
        return False


def _is_volatile_timestamp_field(field_name: str, val: Any) -> bool:
    if val is None:
        return False
    if field_name in _VOLATILE_DIFF_FIELDS:
        return True
    return field_name.endswith("_at") and _is_iso_datetime_value(val)


def compute_diff_hash(
    diffs: Sequence[EntityDiff | Mapping[str, Any]],
    *,
    staged_outbox: Sequence[Mapping[str, Any]] = (),
    pre_state_snapshots: Mapping[tuple[str, str], Mapping[str, Any]] | None = None,
    auto_id_entities: Mapping[tuple[str, str], str] | None = None,
) -> str:
    """Compute a deterministic SHA-256 digest binding the exact pre/post state diffs (and staged outbox) of a dry_run preview.

    Strips volatile auto-generated timestamps on ``CREATE`` diffs and normalizes newly auto-stamped
    audit/lifecycle timestamps (including generic ``*_at`` ISO timestamps) on ``CREATE``/``UPDATE``
    diffs so an immediate commit after ``dry_run`` matches when live wall-clock advances without
    concurrent state drift, while any concurrent change to entity state (including masked fields
    and untouched columns on updated rows via ``pre_state_snapshots``) or outbound commands flips
    the hash and aborts stale commits (TOCTOU guard).
    """
    normalized: list[dict[str, Any]] = []
    auto_map = dict(auto_id_entities or {})
    pre_map = dict(pre_state_snapshots or {})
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
        eff_eid = eid
        if op == "CREATE":
            auto_pk_field = auto_map.get((etype, eid))
            if auto_pk_field:
                eff_eid = "<AUTO_ID>"
            clean_after: dict[str, Any] = {}
            for k, v in after.items():
                if k in _VOLATILE_DIFF_FIELDS:
                    continue
                if auto_pk_field and k == auto_pk_field and str(v) == str(eid):
                    clean_after[k] = "<AUTO_ID>"
                else:
                    clean_after[k] = "<AUTO_TIMESTAMP>" if _is_volatile_timestamp_field(k, v) else v
            after = clean_after
        elif op == "UPDATE":
            for k in list(after.keys()):
                if _is_volatile_timestamp_field(k, after.get(k)) and after.get(k) != before.get(k):
                    after[k] = "<AUTO_TIMESTAMP>"
        entry: dict[str, Any] = {
            "op": op,
            "entity_type": etype,
            "entity_id": eff_eid,
            "before": before,
            "after": after,
        }
        if op == "UPDATE" and (etype, eid) in pre_map:
            entry["pre_state"] = dict(pre_map[(etype, eid)])
        normalized.append(entry)
    normalized.sort(
        key=lambda item: (
            item["entity_type"],
            item["entity_id"],
            item["op"],
            json.dumps(item["after"], sort_keys=True, default=str),
        )
    )
    payload_obj: Any = normalized
    if staged_outbox:
        norm_ob = [
            {
                "target": str(ob.get("target") or ""),
                "operation": str(ob.get("operation") or ""),
                "params": dict(ob.get("params") or {}),
            }
            for ob in staged_outbox
        ]
        norm_ob.sort(key=lambda item: (item["target"], item["operation"], json.dumps(item["params"], sort_keys=True, default=str)))
        payload_obj = {"diffs": normalized, "outbox": norm_ob}
    canonical = json.dumps(payload_obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    return f"sha256:{digest}"


class ActionResult(BaseModel):
    """Structured outcome of executing a governed ``@action``."""

    model_config = ConfigDict(frozen=True)

    run_id: str
    action: str
    status: str  # "COMMITTED" | "REJECTED" | "DRY_RUN"
    diff: tuple[EntityDiff, ...] = ()
    diff_hash: str | None = None
    staged_outbox: tuple[dict[str, Any], ...] = ()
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
        rls_scope: Mapping[str, str] | None = None,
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
                extra: dict[str, Any] = {}
                if v.choices:
                    extra["enum"] = list(v.choices)
                if v.choice_labels:
                    extra["x-oo-choice-labels"] = dict(v.choice_labels)
                if v.masked:
                    extra["x-oo-masked"] = True
                if extra:
                    f_kwargs["json_schema_extra"] = extra
                converted[k] = _PydanticField(**f_kwargs)
        return super().__new__(mcs, cls_name, bases, converted, **kwargs)


class Value(BaseModel, metaclass=_ValueMeta):
    """Immutable compound value object (no identity; replaced as a whole)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    @classmethod
    def model_json_schema(cls, *args: Any, **kwargs: Any) -> dict[str, Any]:
        schema = super().model_json_schema(*args, **kwargs)
        return _annotate_ref_schema(cls, schema)


class AttachmentRef(Value):
    """Pure-PIM reference to a content-addressed file, image, or PDF attachment."""

    attachment_id: str
    filename: str
    content_type: str = "application/octet-stream"
    size_bytes: int = 0
    sha256: str = ""


@dataclass(frozen=True)
class _RefMeta:
    target: Any
    where: tuple[tuple[str, Any], ...] = ()
    price_field: str | None = None

    def __get_pydantic_json_schema__(self, core_schema: Any, handler: Any) -> dict[str, Any]:
        js = dict(handler(core_schema))
        tname = self.target.__name__ if isinstance(self.target, type) else str(self.target)
        js["x-oo-ref-entity"] = tname
        if self.where:
            js["x-oo-ref-where"] = dict(self.where)
        if self.price_field is not None:
            js["x-oo-price-field"] = self.price_field
        if isinstance(js.get("anyOf"), list):
            new_branches = []
            for br in js["anyOf"]:
                if isinstance(br, dict) and br.get("type") != "null":
                    br_copy = dict(br)
                    br_copy.setdefault("x-oo-ref-entity", tname)
                    if self.where:
                        br_copy.setdefault("x-oo-ref-where", dict(self.where))
                    if self.price_field is not None:
                        br_copy.setdefault("x-oo-price-field", self.price_field)
                    new_branches.append(br_copy)
                else:
                    new_branches.append(br)
            js["anyOf"] = new_branches
        return js


class Ref:
    """Typed entity reference annotation: ``customer_id: Ref[CustomerProfile]`` or ``Ref.where(Partner, partner_type="supplier")``."""

    def __class_getitem__(cls, target: Any) -> Any:
        return Annotated[str, _RefMeta(target=target)]

    @classmethod
    def where(cls, target: Any, *, price_field: str | None = None, **filters: Any) -> Any:
        """Scoped Ref annotation with dropdown filter predicates and optional explicit price field."""
        return Annotated[str, _RefMeta(target=target, where=tuple(sorted(filters.items())), price_field=price_field)]

    @classmethod
    def with_price(cls, target: Any, price_field: str | None, **filters: Any) -> Any:
        """Typed Ref annotation pinning a specific price column (or '' to suppress price auto-fill)."""
        return Annotated[str, _RefMeta(target=target, where=tuple(sorted(filters.items())), price_field=price_field)]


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
    ref_where: Mapping[str, Any] = _dc_field(default_factory=dict)
    price_field: str | None = None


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
def _parse_ref_annotation_ast(node: ast.AST) -> Any:
    """Fallback AST resolver for forward-referenced ``Ref[...]`` / ``Ref.where(...)`` / ``Ref.with_price(...)``."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        left_none = isinstance(node.left, ast.Constant) and node.left.value is None
        right_none = isinstance(node.right, ast.Constant) and node.right.value is None
        if left_none:
            inner = _parse_ref_annotation_ast(node.right)
            return (inner | None) if inner is not None else None
        if right_none:
            inner = _parse_ref_annotation_ast(node.left)
            return (inner | None) if inner is not None else None
        return None
    if isinstance(node, ast.Subscript):
        base_name = (
            node.value.id
            if isinstance(node.value, ast.Name)
            else (node.value.attr if isinstance(node.value, ast.Attribute) else "")
        )
        if base_name == "Optional":
            inner = _parse_ref_annotation_ast(node.slice)
            return (inner | None) if inner is not None else None
        if base_name == "Ref":
            sl = node.slice
            if isinstance(sl, ast.Name):
                return Annotated[str, _RefMeta(target=sl.id)]
            if isinstance(sl, ast.Constant) and isinstance(sl.value, str):
                return Annotated[str, _RefMeta(target=sl.value)]
        return None
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        owner = node.func.value
        owner_name = owner.id if isinstance(owner, ast.Name) else (owner.attr if isinstance(owner, ast.Attribute) else "")
        if owner_name == "Ref" and node.func.attr in ("where", "with_price") and node.args:
            arg0 = node.args[0]
            if isinstance(arg0, ast.Name):
                tgt = arg0.id
            elif isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                tgt = arg0.value
            else:
                return None
            price_field: str | None = None
            if node.func.attr == "with_price" and len(node.args) >= 2:
                try:
                    pf_val = ast.literal_eval(node.args[1])
                    price_field = None if pf_val is None else str(pf_val)
                except Exception:
                    return None
            filters: dict[str, Any] = {}
            for kw in node.keywords:
                if not kw.arg:
                    continue
                try:
                    val = ast.literal_eval(kw.value)
                except Exception:
                    continue
                if kw.arg == "price_field":
                    price_field = None if val is None else str(val)
                else:
                    filters[kw.arg] = val
            return Annotated[str, _RefMeta(target=tgt, where=tuple(sorted(filters.items())), price_field=price_field)]
    return None


def _eval_annotation(raw: Any, ns: dict[str, Any]) -> Any:
    if not isinstance(raw, str):
        return raw
    try:
        return eval(raw, ns)  # noqa: S307 - resolving Python type annotations in module scope
    except Exception:
        try:
            parsed_ast = ast.parse(raw.strip(), mode="eval")
            resolved_ref = _parse_ref_annotation_ast(parsed_ast.body)
            if resolved_ref is not None:
                return resolved_ref
        except SyntaxError:
            pass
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


def _extract_ref_meta(tp: Any) -> tuple[Any, _RefMeta | None]:
    """Recursively unwrap ``Optional`` / ``Union`` / ``Annotated`` to extract ``(base_tp, _RefMeta)``."""
    origin = get_origin(tp)
    if origin is Annotated:
        args = get_args(tp)
        found: _RefMeta | None = None
        for meta in args[1:]:
            if isinstance(meta, _RefMeta):
                found = meta
                break
        inner_base, nested = _extract_ref_meta(args[0])
        return inner_base, found or nested
    if origin in (Union, getattr(typing, "UnionType", type(int | str))):
        args = [a for a in get_args(tp) if a is not type(None)]
        if len(args) == 1:
            return _extract_ref_meta(args[0])
        for a in args:
            b, meta = _extract_ref_meta(a)
            if meta is not None:
                return b, meta
    return tp, None


def _extract_field_spec_from_type(tp: Any) -> FieldSpec | None:
    origin = get_origin(tp)
    if origin is Annotated:
        args = get_args(tp)
        for meta in args[1:]:
            if isinstance(meta, FieldSpec):
                return meta
        return _extract_field_spec_from_type(args[0])
    if origin in (Union, getattr(typing, "UnionType", type(int | str))):
        for a in get_args(tp):
            if a is type(None):
                continue
            fs = _extract_field_spec_from_type(a)
            if fs is not None:
                return fs
    return None


def _find_ref_meta_in_field(finfo: Any) -> _RefMeta | None:
    for meta in getattr(finfo, "metadata", ()) or ():
        if isinstance(meta, _RefMeta):
            return meta
    _, meta = _extract_ref_meta(getattr(finfo, "annotation", None))
    return meta


def _extract_ref_target(tp: Any) -> tuple[Any, str | None]:
    base_tp, meta = _extract_ref_meta(tp)
    if meta is not None:
        tgt = meta.target
        tgt_name = tgt.__name__ if isinstance(tgt, type) else str(tgt)
        return base_tp, tgt_name
    return base_tp, None


def _find_concrete_parent(bases: tuple[type, ...], *, entity_name: str = "") -> type["Entity"] | None:
    """Resolve the unique nearest concrete Entity parent, rejecting multiple unrelated concrete parents.

    SQLAlchemy joined-table inheritance supports single concrete lineage only; allowing two unrelated
    concrete Entity bases (e.g. ``AcmeInvoice(VatInvoice, ArchivedInvoice)``) would silently drop the
    second parent's columns and bypass its invariants. Use 1:1 companion ``Ref[T]`` entities for
    orthogonal multi-overlay composition instead.
    """
    candidates: list[type] = []
    for base in bases:
        for cls in base.__mro__:
            if cls is object:
                continue
            if getattr(cls, "__oo_concrete__", False):
                if cls not in candidates:
                    candidates.append(cls)
                break
    if not candidates:
        return None
    # Keep only maximal (most specific) concrete ancestors; drop any base that is a superclass of another
    maximal = [
        c for c in candidates if not any(other is not c and issubclass(other, c) for other in candidates)
    ]
    if len(maximal) > 1:
        names = [c.__name__ for c in maximal]
        raise TypeError(
            f"Entity {entity_name or '<subclass>'!r} inherits from multiple unrelated concrete Entity parents "
            f"{names}. Joined-table inheritance cannot merge multiple concrete parents without silently "
            "dropping columns/invariants; model orthogonal overlays as 1:1 companion entities with Ref[Parent] instead."
        )
    return maximal[0]  # type: ignore[return-value]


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

        parent_entity = _find_concrete_parent(bases, entity_name=name)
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
            new_transitions = {k: tuple(v) for k, v in namespace["__transitions__"].items()}
            if parent_entity is not None and parent_entity.__name__ != "WorkItem" and transitions:
                # Additive-only FSM inheritance guard: M1 entity subclass may add states/edges, never silently drop parent edges
                missing_states = [st for st in transitions if st not in new_transitions]
                dropped_edges = [
                    (src, dst)
                    for src, dsts in transitions.items()
                    if src in new_transitions
                    for dst in dsts
                    if dst not in new_transitions[src]
                ]
                if missing_states or dropped_edges:
                    raise ValueError(
                        f"Entity subclass {name!r} cannot silently drop parent {parent_entity.__name__!r} FSM "
                        f"states/transitions (missing_states={missing_states}, dropped_edges={dropped_edges}). "
                        "Subclass __transitions__ must be a superset preserving all inherited parent states and edges."
                    )
            transitions = new_transitions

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
            base_tp, ref_meta = _extract_ref_meta(inner_tp)
            ref_target = (
                (ref_meta.target.__name__ if isinstance(ref_meta.target, type) else str(ref_meta.target))
                if ref_meta is not None
                else None
            )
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
                ref_where=dict(ref_meta.where) if ref_meta and ref_meta.where else {},
                price_field=ref_meta.price_field if ref_meta is not None else None,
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

    def __setattr__(self, name: str, value: Any) -> None:
        log = _TX_STATUS_WRITE_LOG.get()
        if log is not None and not name.startswith("_"):
            cls = type(self)
            st_field = getattr(cls, "__oo_status_field__", "status")
            if name == st_field and getattr(cls, "__oo_transitions__", None):
                old_val = self.__dict__.get(name, _UNSET)
                if old_val is not _UNSET:
                    log.append((self, name, old_val, value))
        super().__setattr__(name, value)

    @classmethod
    def primary_key_name(cls) -> str:
        return cls.__oo_pk__

    def primary_key_value(self) -> Any:
        return getattr(self, type(self).__oo_pk__)

    @staticmethod
    def _serialize_field_value(val: Any) -> Any:
        if isinstance(val, Value):
            return val.model_dump(mode="json")
        if isinstance(val, (datetime, date)):
            return val.isoformat()
        if isinstance(val, list):
            return [Entity._serialize_field_value(item) for item in val]
        if isinstance(val, tuple):
            return [Entity._serialize_field_value(item) for item in val]
        if isinstance(val, dict):
            return {k: Entity._serialize_field_value(v) for k, v in val.items()}
        return val

    def to_dict(self, *, mask: bool = False) -> dict[str, Any]:
        masked = type(self).__oo_masked__ if mask else frozenset()
        out: dict[str, Any] = {"_entity_type": type(self).__name__}
        for key in type(self).__oo_fields__:
            val = getattr(self, key, None)
            if key in masked:
                out[key] = "***"
            else:
                out[key] = self._serialize_field_value(val)
        return out


# ---------------------------------------------------------------------------
# Action, SOP, Skill, Readonly & Invariant decorators
# ---------------------------------------------------------------------------
def _annotate_ref_schema(
    params_model: type[BaseModel],
    schema: dict[str, Any],
    *,
    _root_defs: dict[str, Any] | None = None,
    _seen_models: set[int] | None = None,
) -> dict[str, Any]:
    seen = _seen_models if _seen_models is not None else set()
    if id(params_model) in seen:
        return schema
    seen.add(id(params_model))
    props = schema.get("properties")
    if isinstance(props, dict):
        for fname, finfo in params_model.model_fields.items():
            if fname not in props or not isinstance(props[fname], dict):
                continue
            ref_meta = _find_ref_meta_in_field(finfo)
            if ref_meta is not None:
                tgt = ref_meta.target.__name__ if isinstance(ref_meta.target, type) else str(ref_meta.target)
                props[fname]["x-oo-ref-entity"] = tgt
                if ref_meta.where:
                    props[fname]["x-oo-ref-where"] = dict(ref_meta.where)
                if ref_meta.price_field is not None:
                    props[fname]["x-oo-price-field"] = ref_meta.price_field
            fspec_found: FieldSpec | None = None
            for meta in getattr(finfo, "metadata", ()) or ():
                if isinstance(meta, FieldSpec):
                    fspec_found = meta
                    break
            if fspec_found is None:
                fspec_found = _extract_field_spec_from_type(getattr(finfo, "annotation", None))
            if fspec_found is not None:
                if fspec_found.choices and "enum" not in props[fname]:
                    props[fname]["enum"] = list(fspec_found.choices)
                if fspec_found.choice_labels:
                    props[fname]["x-oo-choice-labels"] = dict(fspec_found.choice_labels)
                if fspec_found.masked:
                    props[fname]["x-oo-masked"] = True
            inner_ann, _ = _unwrap_optional(getattr(finfo, "annotation", None))
            if get_origin(inner_ann) is Annotated:
                ann_args = get_args(inner_ann)
                if ann_args:
                    inner_ann, _ = _unwrap_optional(ann_args[0])
            if isinstance(inner_ann, type) and issubclass(inner_ann, AttachmentRef):
                props[fname]["x-oo-attachment"] = True
                props[fname]["format"] = "oo-attachment"
    # Also annotate Ref[T] / Ref.where / Ref.with_price on nested Value / BaseModel definitions inside $defs
    defs = _root_defs if _root_defs is not None else schema.get("$defs")
    if isinstance(defs, dict):
        queue: list[Any] = [finfo.annotation for finfo in params_model.model_fields.values()]
        visited_types: set[int] = set()
        while queue:
            cand = queue.pop(0)
            if cand is None or id(cand) in visited_types:
                continue
            visited_types.add(id(cand))
            inner, _ = _unwrap_optional(cand)
            if get_origin(inner) is Annotated:
                ann_args = get_args(inner)
                if ann_args:
                    queue.append(ann_args[0])
                continue
            origin = get_origin(inner)
            if origin is not None:
                for a in get_args(inner) or ():
                    if a is not type(None):
                        queue.append(a)
                continue
            if isinstance(inner, type) and issubclass(inner, BaseModel) and inner.__name__ in defs:
                sub_schema = defs[inner.__name__]
                if isinstance(sub_schema, dict):
                    _annotate_ref_schema(inner, sub_schema, _root_defs=defs, _seen_models=seen)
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
    requires_confirm: bool = False

    def json_schema(self) -> dict[str, Any]:
        return _annotate_ref_schema(self.params_model, self.params_model.model_json_schema())

    def to_mcp_tool(self) -> dict[str, Any]:
        tool: dict[str, Any] = {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.json_schema(),
        }
        if self.requires_confirm:
            tool["x-oo-requires-confirm"] = True
        return tool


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
    requires_confirm: bool = False
    ui_hidden: bool = False
    kpi: bool = False
    kpi_unit: str = ""
    kpi_entity: str = ""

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
    requires_confirm: bool = False,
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
                "requires_confirm": bool(requires_confirm),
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
    requires_confirm: bool = False,
    ui_hidden: bool = False,
    kpi: bool = False,
    kpi_unit: str = "",
    kpi_entity: Any = None,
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
                "requires_confirm": bool(requires_confirm),
                "ui_hidden": bool(ui_hidden),
                "kpi": bool(kpi),
                "kpi_unit": str(kpi_unit or "").strip(),
                "kpi_entity": kpi_entity,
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
    if isinstance(tp, typing.ForwardRef):
        return _contains_entity_or_ref(tp.__forward_arg__, known_entities, _seen=_seen)
    if isinstance(tp, str):
        if re.search(r"\bRef\s*(?:\[|\.(?:where|with_price)\s*\()", tp):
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
                    if _find_ref_meta_in_field(finfo) is not None:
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
            ann_inner = evaluated
            is_opt = False
            # Preserve Annotated[..., _RefMeta / pydantic.Field(title=..., description=...) / openontology.field(...)]
            # even when Optional[...] and Annotated[...] are arbitrarily nested (e.g. Annotated[Optional[Ref[T]], field(...)]).
            preserved_ref_meta: _RefMeta | None = None
            while True:
                unwrapped, opt_flag = _unwrap_optional(ann_inner)
                if opt_flag:
                    is_opt = True
                    ann_inner = unwrapped
                    continue
                if get_origin(ann_inner) is Annotated:
                    ann_args = get_args(ann_inner)
                    for meta_item in ann_args[1:]:
                        if isinstance(meta_item, _RefMeta):
                            preserved_ref_meta = meta_item
                        elif isinstance(meta_item, FieldSpec):
                            if meta_item.description:
                                field_meta_kwargs.setdefault("description", meta_item.description)
                            if meta_item.choices or meta_item.choice_labels:
                                jse = dict(field_meta_kwargs.get("json_schema_extra") or {})
                                if meta_item.choices:
                                    jse["enum"] = list(meta_item.choices)
                                if meta_item.choice_labels:
                                    jse["x-oo-choice-labels"] = dict(meta_item.choice_labels)
                                field_meta_kwargs["json_schema_extra"] = jse
                        else:
                            t_val = getattr(meta_item, "title", None)
                            d_val = getattr(meta_item, "description", None)
                            if t_val:
                                field_meta_kwargs.setdefault("title", str(t_val))
                            if d_val:
                                field_meta_kwargs.setdefault("description", str(d_val))
                    ann_inner = ann_args[0]
                    continue
                break
            ann_base, nested_ref_meta = _extract_ref_meta(ann_inner)
            if preserved_ref_meta is None:
                preserved_ref_meta = nested_ref_meta
            eff_type = (ann_base | None) if is_opt else ann_base
            ann = Annotated[eff_type, preserved_ref_meta] if preserved_ref_meta is not None else eff_type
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
        requires_confirm=bool(meta.get("requires_confirm", False)),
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
                if idem_field:
                    idem_valid = False
                    if idem_field in in_model.model_fields:
                        idem_valid = True
                    elif "." in idem_field:
                        root_p, sub_path = idem_field.split(".", 1)
                        if root_p in in_model.model_fields:
                            cur_tp, _ = _unwrap_optional(_eval_annotation(in_model.model_fields[root_p].annotation, eval_ns))
                            ok_path = True
                            for part in sub_path.split("."):
                                if isinstance(cur_tp, type) and issubclass(cur_tp, BaseModel) and part in cur_tp.model_fields:
                                    cur_tp, _ = _unwrap_optional(_eval_annotation(cur_tp.model_fields[part].annotation, eval_ns))
                                else:
                                    ok_path = False
                                    break
                            idem_valid = ok_path
                    elif len(in_model.model_fields) == 1:
                        only_f = next(iter(in_model.model_fields.values()))
                        only_tp, _ = _unwrap_optional(only_f.annotation)
                        if isinstance(only_tp, type) and issubclass(only_tp, BaseModel) and idem_field in only_tp.model_fields:
                            idem_valid = True
                    if not idem_valid:
                        raise GovernanceViolationError(
                            f"Webhook {cls.__name__}.{attr_name} declares idempotency_field={idem_field!r} "
                            f"which is not among its parameters {sorted(in_model.model_fields)}",
                            code="INVALID_WEBHOOK_IDEMPOTENCY_FIELD",
                        )
                is_kpi, kpi_unit_norm, kpi_entity_norm = _validate_kpi_op(
                    owner_name=cls.__name__,
                    op_name=attr_name,
                    is_kpi=bool(op_meta.get("kpi", False)),
                    is_readonly=is_ro,
                    params_model=in_model,
                    kpi_unit=str(op_meta.get("kpi_unit") or ""),
                    kpi_entity=op_meta.get("kpi_entity"),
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
                    requires_confirm=bool(op_meta.get("requires_confirm", False)),
                    ui_hidden=bool(op_meta.get("ui_hidden", False)),
                    kpi=is_kpi,
                    kpi_unit=kpi_unit_norm,
                    kpi_entity=kpi_entity_norm,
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
            ops = {
                op_name: _dc_replace(
                    ospec,
                    public=(op_name in contract_op_names or ospec.is_webhook) if contract_bases else True,
                )
                for op_name, ospec in ops.items()
            }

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
    objectives: tuple[ObjectiveSpec, ...] = ()
    public: bool = False
    implements: tuple[str, ...] = ()
    protocol: str = "a2a/v1"
    skill_bindings: dict[str, str] = None  # type: ignore[assignment]
    contract_skills: tuple[SkillSpec, ...] = ()
    rls_unscoped: bool = False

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
    rls_unscoped: ClassVar[bool] = False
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
            objectives=collect_role_objectives(cls),
            public=is_public,
            implements=implements_names,
            protocol=protocol,
            skill_bindings=skill_bindings,
            contract_skills=tuple(contract_skills),
            rls_unscoped=bool(getattr(cls, "rls_unscoped", False)),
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
                _validate_kpi_op(
                    owner_name=cls.__name__,
                    op_name=attr_name,
                    is_kpi=bool(op_meta.get("kpi", False)),
                    is_readonly=is_ro,
                    is_external_interface=True,
                )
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
    __state_labels__: ClassVar[dict[str, str]] = {
        "OPEN": "待处理",
        "IN_PROGRESS": "处理中",
        "COMPLETED": "已完成",
        "REJECTED": "已退回",
        "CANCELLED": "已取消",
    }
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
    group_id: str = field(default="", index=True, description="所属协同汇合组")
    deadline_at: datetime | None = field(default=None, description="截止时间")
    resolution: str = field(default="", description="处理结论")
    result_payload: dict[str, Any] = field(default_factory=dict, description="回执数据")
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc), description="创建时间")

    @classmethod
    def result_schema(cls) -> dict[str, Any] | None:
        """Return JSON Schema for structured A2A ``DataPart`` completion receipts if declared."""
        rm = getattr(cls, "__result_model__", None)
        if not (isinstance(rm, type) and issubclass(rm, BaseModel)):
            return None
        schema = rm.model_json_schema()
        props = schema.get("properties")
        if isinstance(props, dict):
            for fname, finfo in rm.model_fields.items():
                if fname not in props or not isinstance(props[fname], dict):
                    continue
                fspec_found: FieldSpec | None = None
                for meta in getattr(finfo, "metadata", ()) or ():
                    if isinstance(meta, FieldSpec):
                        fspec_found = meta
                        break
                if fspec_found is None:
                    fspec_found = _extract_field_spec_from_type(getattr(finfo, "annotation", None))
                if fspec_found is not None:
                    if fspec_found.choices and "enum" not in props[fname]:
                        props[fname]["enum"] = list(fspec_found.choices)
                    if fspec_found.choice_labels:
                        props[fname]["x-oo-choice-labels"] = dict(fspec_found.choice_labels)
                    if fspec_found.masked:
                        props[fname]["x-oo-masked"] = True
                raw_ann = getattr(finfo, "annotation", None)
                is_att = False
                if isinstance(raw_ann, typing.ForwardRef):
                    raw_ann = raw_ann.__forward_arg__
                if isinstance(raw_ann, str):
                    is_att = bool(re.search(r"\bAttachmentRef\b", raw_ann))
                else:
                    inner_ann, _ = _unwrap_optional(raw_ann)
                    if get_origin(inner_ann) is Annotated:
                        ann_args = get_args(inner_ann)
                        if ann_args:
                            inner_ann, _ = _unwrap_optional(ann_args[0])
                    if isinstance(inner_ann, type) and issubclass(inner_ann, AttachmentRef):
                        is_att = True
                if is_att:
                    props[fname]["x-oo-attachment"] = True
                    props[fname]["format"] = "oo-attachment"
        return schema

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
        if self.status == "IN_PROGRESS":
            self._assert_actor_can_operate(actor, check_claim=True)
            if actor is not None and (
                self.claimed_by == actor.actor_id
                or (self.claimed_by.startswith("agent:") and not actor.actor_id.startswith("agent:"))
            ):
                self.claimed_by = actor.actor_id
                return
            raise InvariantError(f"WorkItem:{self.item_id} must be OPEN to start", code="WORK_ITEM_NOT_OPEN")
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
            except ValidationError as exc:
                parts: list[str] = []
                for err in exc.errors():
                    loc = ".".join(str(x) for x in err.get("loc", ()))
                    finfo = rm.model_fields.get(loc)
                    flabel = (finfo.description or loc) if finfo is not None else (loc or "回执数据")
                    etype = str(err.get("type") or "")
                    if "missing" in etype:
                        parts.append(f"缺少必填项「{flabel}」")
                    elif "extra_forbidden" in etype:
                        parts.append(f"「{flabel}」不允许传入未定义字段")
                    elif "bool" in etype:
                        parts.append(f"「{flabel}」需选择是/否")
                    elif "int" in etype or "float" in etype or "decimal" in etype:
                        parts.append(f"「{flabel}」格式需为有效数值")
                    else:
                        msg_clean = re.sub(r"https?://\S+", "", str(err.get("msg") or "格式无效")).strip()
                        parts.append(f"「{flabel}」{msg_clean}")
                detail = "；".join(parts) if parts else "必填字段缺失或格式不符合要求"
                raise InvariantError(
                    f"待办 {self.item_id} 回执校验未通过：{detail}",
                    code="INVALID_WORK_ITEM_RESULT",
                ) from exc
            except Exception as exc:
                raise InvariantError(
                    f"待办 {self.item_id} 回执校验未通过：{exc}",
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

    @action(roles=(), description="取消待处理协作待办")
    def cancel(self, *, reason: str = "", actor: Actor | None = None) -> None:
        if self.status not in ("OPEN", "IN_PROGRESS"):
            raise InvariantError(
                f"WorkItem:{self.item_id} cannot cancel from {self.status!r}",
                code="WORK_ITEM_CLOSED",
            )
        if actor is not None and actor.role not in ("admin", self.from_role, self.reply_role):
            self._assert_actor_can_operate(actor, check_claim=(self.status == "IN_PROGRESS"))
        self.status = "CANCELLED"
        self.resolution = reason


class WorkItemGroup(Entity):
    """汇合栅栏：内核级并发扇出与法定人数协同汇合实体（RFC-0013）。"""

    __tablename__ = "work_item_groups"
    __state_labels__: ClassVar[dict[str, str]] = {
        "OPEN": "协同中",
        "SATISFIED": "已达标封口",
        "FAILED": "未达标失败",
        "TIMED_OUT": "已超时封口",
        "CANCELLED": "已取消",
    }
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "OPEN": ("SATISFIED", "FAILED", "TIMED_OUT", "CANCELLED"),
        "SATISFIED": (),
        "FAILED": (),
        "TIMED_OUT": (),
        "CANCELLED": (),
    }

    group_id: str = field(primary_key=True, description="协同组编号")
    from_role: str = field(default="", description="发起岗位")
    reply_role: str = field(default="", index=True, description="汇合后唤醒的裁决岗位")
    operation: str = field(default="", description="汇合业务主题")
    policy: str = field(default="ALL", description="汇合策略")
    quorum_count: int = field(default=0, description="法定通过数")
    require_all_completed: bool = field(default=True, description="是否任一退回即判失败")
    fail_fast: bool = field(default=False, description="数学不可达时提前封口")
    cancel_remaining_on_seal: bool = field(default=False, description="封口后自动取消剩余待办")
    suppress_member_replies: bool = field(default=True, description="屏蔽成员单项回执")
    total_items: int = field(default=0, description="扇出总任务数")
    completed_count: int = field(default=0, description="已完成数")
    rejected_count: int = field(default=0, description="已退回数")
    cancelled_count: int = field(default=0, description="已取消数")
    status: str = field(default="OPEN", index=True, description="状态")
    rls_scope: dict[str, str] = field(default_factory=dict)
    deadline_at: datetime | None = field(default=None, description="整体截止时间")
    sealed_at: datetime | None = field(default=None, description="封口时间")
    seal_reason: str = field(default="", description="封口结论摘要")
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc), description="创建时间")

    @action(roles=(), description="取消协同汇合组")
    def cancel(self, *, reason: str = "") -> None:
        if self.status != "OPEN":
            raise InvariantError(
                f"WorkItemGroup:{self.group_id} cannot cancel from {self.status!r}",
                code="WORK_ITEM_GROUP_CLOSED",
            )
        self.status = "CANCELLED"
        self.seal_reason = reason


BUILTIN_COORDINATION_ENTITIES: frozenset[str] = frozenset({"WorkItem", "WorkItemGroup"})
BUILTIN_MEMORY_ENTITIES: frozenset[str] = frozenset({"KnowledgeDoc", "EpisodeCase"})
BUILTIN_KERNEL_ENTITIES: frozenset[str] = BUILTIN_COORDINATION_ENTITIES | BUILTIN_MEMORY_ENTITIES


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


@dataclass(frozen=True)
class ModuleSpec:
    """Lightweight static domain module / package descriptor (RFC-0004)."""

    name: str
    label: str
    description: str = ""


@dataclass(frozen=True)
class FlowSpec:
    """Explicit end-to-end cross-role business value-stream descriptor (RFC-0004)."""

    name: str
    title: str
    description: str = ""
    entities: tuple[str, ...] = ()
    work_items: tuple[str, ...] = ()
    roles: tuple[str, ...] = ()


class DomainModule:
    """Lightweight logical namespace mounted on a single ``Ontology`` (RFC-0004).

    Enables splitting large PIM domains across multiple Python files while preserving
    single-database ACID transactions, typed ``Ref[T]`` across modules, and global ``@invariant``.
    """

    def __init__(self, ontology: "Ontology", spec: ModuleSpec) -> None:
        self._ontology = ontology
        self.spec = spec

    @property
    def name(self) -> str:
        return self.spec.name

    @property
    def label(self) -> str:
        return self.spec.label

    @property
    def description(self) -> str:
        return self.spec.description

    def entity(
        self,
        cls: type[Entity] | None = None,
        *,
        kind: EntityKind | None = None,
        archetype: MasterArchetype | None = None,
        satisfies: type[Entity] | str | Sequence[type[Entity] | str] | None = None,
    ) -> Any:
        return self._ontology.entity(cls, kind=kind, archetype=archetype, satisfies=satisfies, module=self.name)

    def service(self, cls: type[Service] | None = None) -> Any:
        return self._ontology.service(cls, module=self.name)

    def role(self, cls: type[Role] | None = None, *, public: bool | None = None, label: str = "") -> Any:
        return self._ontology.role(cls, public=public, label=label, module=self.name)

    def service_interface(self, cls: type[ServiceInterface]) -> type[ServiceInterface]:
        return self._ontology.service_interface(cls)

    def agent_interface(self, cls: type[AgentInterface]) -> type[AgentInterface]:
        return self._ontology.agent_interface(cls)

    def action(
        self,
        fn: Callable[..., Any] | None = None,
        *,
        name: str | None = None,
        roles: Sequence[str] = (),
        description: str = "",
        requires_confirm: bool = False,
        schedule_every: Any = None,
        schedule_role: str = "ClockDaemon",
        schedule_rls_tags: Mapping[str, str] | None = None,
    ) -> Any:
        return self._ontology.action(
            fn,
            name=name,
            roles=roles,
            description=description,
            requires_confirm=requires_confirm,
            schedule_every=schedule_every,
            schedule_role=schedule_role,
            schedule_rls_tags=schedule_rls_tags,
            module=self.name,
        )

    def invariant(
        self,
        fn: Callable[[TxContext], Any] | None = None,
        *,
        name: str | None = None,
        code: str = "INVARIANT_VIOLATION",
        description: str = "",
    ) -> Any:
        return self._ontology.invariant(
            fn,
            name=name,
            code=code,
            description=description,
            module=self.name,
        )

    def use(
        self,
        contract_cls: type[ServiceInterface] | type[AgentInterface],
        *,
        trust: str | None = None,
        alias: str | None = None,
    ) -> ServiceInterfaceSpec | AgentInterfaceSpec:
        return self._ontology.use(contract_cls, trust=trust, alias=alias)


class Ontology:
    """Pure PIM domain ontology container (RFC-0002 clean metamodel + RFC-0004 archetypes/modules/flows)."""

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
        self.modules: dict[str, ModuleSpec] = {}
        self._module_handles: dict[str, DomainModule] = {}
        self.flows: dict[str, FlowSpec] = {}
        self.entity_kinds: dict[str, EntityKind] = {}
        self.entity_archetypes: dict[str, MasterArchetype] = {}
        self.entity_satisfies: dict[str, tuple[str, ...]] = {}
        self.entity_modules: dict[str, str] = {}
        self.service_modules: dict[str, str] = {}
        self.role_modules: dict[str, str] = {}
        self.action_modules: dict[str, str] = {}
        self.invariant_modules: dict[str, str] = {}
        self._inherited_invariants: set[str] = set()

        self.entity(WorkItem)
        self.entity(WorkItemGroup)
        from .memory import (
            EpisodeCase,
            KnowledgeDoc,
            create_episode_case_draft,
            create_knowledge_doc_draft,
        )

        self.entity(KnowledgeDoc)
        self.entity(EpisodeCase)
        self.action(create_knowledge_doc_draft, name="KnowledgeDoc.create_draft", roles=(), description="起草企业规范文档")
        self.action(create_episode_case_draft, name="EpisodeCase.create_draft", roles=(), description="提报情景判例复盘草稿")
        for parent in extends:
            self.extend(parent)

    @staticmethod
    def _same_registration(kind: str, existing: Any, incoming: Any) -> bool:
        if existing is incoming:
            return True
        if kind in ("actions", "invariants"):
            return getattr(existing, "fn", existing) is getattr(incoming, "fn", incoming)
        if kind in ("services", "roles", "service_interfaces", "agent_interfaces"):
            return getattr(existing, "cls", existing) is getattr(incoming, "cls", incoming)
        return existing == incoming

    def extend(self, parent: "Ontology") -> "Ontology":
        if parent is self or parent in self.parents:
            return self
        self.parents.append(parent)

        def _merge_strict(kind: str, target: dict[str, Any], source: Mapping[str, Any]) -> None:
            for k, v in source.items():
                if k in target:
                    if not self._same_registration(kind, target[k], v):
                        raise ValueError(
                            f"Ontology {self.name!r}.extend({parent.name!r}) name conflict on {kind} {k!r}: "
                            "multiple parents define distinct objects with the same name; resolve explicitly instead of silent override."
                        )
                else:
                    target[k] = v

        _merge_strict("entities", self.entities, parent.entities)
        _merge_strict("services", self.services, parent.services)
        _merge_strict("roles", self.roles, parent.roles)
        _merge_strict("service_interfaces", self.service_interfaces, parent.service_interfaces)
        _merge_strict("agent_interfaces", self.agent_interfaces, parent.agent_interfaces)
        _merge_strict("actions", self.actions, parent.actions)
        _merge_strict("invariants", self.invariants, parent.invariants)
        self._inherited_invariants.update(parent.invariants.keys())
        for k, v in parent.schedules.items():
            self.schedules.setdefault(k, v)
        for k, v in parent.modules.items():
            self.modules.setdefault(k, v)
        for k, v in parent.flows.items():
            self.flows.setdefault(k, v)
        for k, v in parent.entity_kinds.items():
            self.entity_kinds.setdefault(k, v)
        for k, v in parent.entity_archetypes.items():
            self.entity_archetypes.setdefault(k, v)
        for k, v in parent.entity_satisfies.items():
            self.entity_satisfies.setdefault(k, v)
        for k, v in parent.entity_modules.items():
            self.entity_modules.setdefault(k, v)
        for k, v in parent.service_modules.items():
            self.service_modules.setdefault(k, v)
        for k, v in parent.role_modules.items():
            self.role_modules.setdefault(k, v)
        for k, v in parent.action_modules.items():
            self.action_modules.setdefault(k, v)
        for k, v in parent.invariant_modules.items():
            self.invariant_modules.setdefault(k, v)
        return self

    def module(self, name: str, *, label: str = "", description: str = "") -> DomainModule:
        """Register or retrieve a lightweight static ``DomainModule`` on this Ontology."""
        clean = str(name or "").strip()
        if not clean:
            raise ValueError("Ontology.module() requires a non-empty module name")
        existing = self.modules.get(clean)
        spec = ModuleSpec(
            name=clean,
            label=label.strip() or (existing.label if existing else clean),
            description=description.strip() or (existing.description if existing else ""),
        )
        self.modules[clean] = spec
        handle = self._module_handles.get(clean)
        if handle is None:
            handle = DomainModule(self, spec)
            self._module_handles[clean] = handle
        else:
            handle.spec = spec
        return handle

    def flow(
        self,
        name: str,
        *,
        title: str = "",
        description: str = "",
        entities: Sequence[type[Entity] | str] = (),
        work_items: Sequence[type[WorkItem] | str] = (),
        roles: Sequence[type[Role] | str] = (),
    ) -> FlowSpec:
        """Declare an explicit end-to-end business value-stream view (RFC-0004)."""
        clean = str(name or "").strip()
        if not clean:
            raise ValueError("Ontology.flow() requires a non-empty flow name")

        def _norm_names(items: Sequence[Any]) -> tuple[str, ...]:
            out: list[str] = []
            for it in items:
                n = it.__name__ if isinstance(it, type) else str(it).strip()
                if n and n not in out:
                    out.append(n)
            return tuple(out)

        spec = FlowSpec(
            name=clean,
            title=title.strip() or clean,
            description=description.strip(),
            entities=_norm_names(entities),
            work_items=_norm_names(work_items),
            roles=_norm_names(roles),
        )
        self.flows[clean] = spec
        return spec

    def resolve_entity_kind(self, entity_name: str) -> EntityKind | None:
        """Return explicit or deterministically inferred ``EntityKind`` for an entity."""
        return infer_entity_kind(self, entity_name)

    def resolve_entity_archetype(self, entity_name: str) -> MasterArchetype | None:
        """Return declared master-data ontological archetype (``party``/``spec``/``asset``/``policy``)."""
        return self.entity_archetypes.get(entity_name)

    def resolve_entity_satisfies(self, entity_name: str) -> tuple[str, ...]:
        """Return target ``spec`` entity names declared via ``satisfies=...``."""
        return self.entity_satisfies.get(entity_name, ())

    def _ensure_module(self, module: str | None) -> str | None:
        if module is None:
            return None
        clean = str(module).strip()
        if not clean:
            return None
        if clean not in self.modules:
            self.module(clean)
        return clean

    @property
    def public_services(self) -> dict[str, ServiceSpec]:
        return {k: v for k, v in self.services.items() if v.public}

    @property
    def public_roles(self) -> dict[str, RoleSpec]:
        return {k: v for k, v in self.roles.items() if v.public}

    def entity(
        self,
        cls: type[Entity] | None = None,
        *,
        kind: EntityKind | None = None,
        archetype: MasterArchetype | None = None,
        satisfies: type[Entity] | str | Sequence[type[Entity] | str] | None = None,
        module: str | None = None,
    ) -> Any:
        if kind is not None and kind not in _VALID_ENTITY_KINDS:
            raise ValueError(
                f"@ontology.entity(kind=...) must be one of {sorted(_VALID_ENTITY_KINDS)}, got {kind!r}"
            )
        if archetype is not None and archetype not in _VALID_MASTER_ARCHETYPES:
            raise ValueError(
                f"@ontology.entity(archetype=...) must be one of {sorted(_VALID_MASTER_ARCHETYPES)}, got {archetype!r}"
            )

        def _register(entity_cls: type[Entity]) -> type[Entity]:
            if not (
                isinstance(entity_cls, type)
                and issubclass(entity_cls, Entity)
                and getattr(entity_cls, "__oo_concrete__", False)
            ):
                raise TypeError(f"@ontology.entity requires a concrete Entity subclass, got {entity_cls!r}")
            eff_kind, eff_arch, sat_targets = normalize_entity_stereotype(
                kind=kind,
                archetype=archetype,
                satisfies=satisfies,
                entity_name=entity_cls.__name__,
                is_work_item=issubclass(entity_cls, WorkItem),
            )
            self.entities[entity_cls.__name__] = entity_cls
            if eff_kind is not None:
                self.entity_kinds[entity_cls.__name__] = eff_kind
            if eff_arch is not None:
                self.entity_archetypes[entity_cls.__name__] = eff_arch
            if sat_targets:
                self.entity_satisfies[entity_cls.__name__] = sat_targets
            eff_mod = self._ensure_module(module)
            if eff_mod is not None:
                self.entity_modules[entity_cls.__name__] = eff_mod

            seen_methods: set[str] = set()
            for base in entity_cls.__mro__:
                if base is object or base is Entity:
                    continue
                for attr_name, raw_val in base.__dict__.items():
                    if attr_name in seen_methods:
                        continue
                    if getattr(raw_val, "__oo_action_meta__", None) is not None:
                        seen_methods.add(attr_name)
                        spec = _compile_action_spec(raw_val, entity_cls=entity_cls, method_name=attr_name)
                        self.actions[spec.name] = spec
            return entity_cls

        return _register(cls) if cls is not None else _register

    def service(self, cls: type[Service] | None = None, *, module: str | None = None) -> Any:
        """Register a first-class deterministic ``Service`` actor (private or public/implements)."""

        def _register(svc_cls: type[Service]) -> type[Service]:
            if not (isinstance(svc_cls, type) and issubclass(svc_cls, Service) and svc_cls is not Service):
                raise TypeError(f"@ontology.service requires a Service subclass, got {svc_cls!r}")
            spec = svc_cls.compile_spec(known_entities=self.entities)
            self.services[spec.name] = spec
            eff_mod = self._ensure_module(module)
            if eff_mod is not None:
                self.service_modules[spec.name] = eff_mod

            for op_spec in spec.operations.values():
                if not op_spec.readonly:
                    act_spec = ActionSpec(
                        name=op_spec.full_name,
                        fn=op_spec.fn,
                        entity_cls=None,
                        service_cls=svc_cls,
                        method_name=op_spec.name,
                        roles=op_spec.roles,
                        description=op_spec.description,
                        params_model=op_spec.params_model,
                        tx_param_name=op_spec.ctx_param_name,
                        injects_actor=op_spec.injects_actor,
                        requires_confirm=op_spec.requires_confirm,
                    )
                    self.actions[act_spec.name] = act_spec
            return svc_cls

        return _register(cls) if cls is not None else _register

    def role(
        self,
        cls: type[Role] | None = None,
        *,
        public: bool | None = None,
        label: str = "",
        module: str | None = None,
    ) -> Any:
        def _register(role_cls: type[Role]) -> type[Role]:
            if not (isinstance(role_cls, type) and issubclass(role_cls, Role)):
                raise TypeError(f"@ontology.role requires a Role subclass, got {role_cls!r}")
            if public is not None:
                role_cls.public = bool(public)
            if label and str(label).strip():
                clean_lbl = str(label).strip()
                existing_doc = (getattr(role_cls, "__doc__", None) or "").strip()
                if not existing_doc:
                    role_cls.__doc__ = clean_lbl
                elif not existing_doc.startswith(clean_lbl):
                    role_cls.__doc__ = f"{clean_lbl}：{existing_doc}"
            spec = role_cls.compile_spec()
            self.roles[spec.name] = spec
            eff_mod = self._ensure_module(module)
            if eff_mod is not None:
                self.role_modules[spec.name] = eff_mod
            return role_cls

        return _register(cls) if cls is not None else _register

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
        requires_confirm: bool = False,
        schedule_every: Any = None,
        schedule_role: str = "ClockDaemon",
        schedule_rls_tags: Mapping[str, str] | None = None,
        module: str | None = None,
    ) -> Any:
        def _decorator(func: Callable[..., Any]) -> Callable[..., Any]:
            eff_roles = list(roles)
            if schedule_every is not None and schedule_role not in eff_roles:
                eff_roles.append(schedule_role)
            wrapped = action(
                func,
                name=name,
                roles=tuple(eff_roles),
                description=description,
                requires_confirm=requires_confirm,
            )
            spec = _compile_action_spec(wrapped, name_override=name, roles=tuple(eff_roles), description=description)
            self.actions[spec.name] = spec
            eff_mod = self._ensure_module(module)
            if eff_mod is not None:
                self.action_modules[spec.name] = eff_mod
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
        module: str | None = None,
    ) -> Any:
        def _decorator(func: Callable[[TxContext], Any]) -> Callable[[TxContext], Any]:
            inv_name = name or func.__name__
            if inv_name in self._inherited_invariants and self.invariants[inv_name].fn is not func:
                raise ValueError(
                    f"Ontology {self.name!r} cannot overwrite inherited parent invariant {inv_name!r}; "
                    "hard parent invariants are non-overridable. Register an additional distinct invariant name instead."
                )
            self.invariants[inv_name] = InvariantSpec(
                name=inv_name,
                code=code,
                fn=func,
                description=description or inspect.getdoc(func) or inv_name,
            )
            eff_mod = self._ensure_module(module)
            if eff_mod is not None:
                self.invariant_modules[inv_name] = eff_mod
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

    def export_readonly_service_tools(self, *, role: str | None = None) -> list[dict[str, Any]]:
        """Export read-only ``Service.@op(readonly=True)`` tools (filtered by role RBAC when provided)."""
        role_spec = self.roles.get(role) if role else None
        tools: list[dict[str, Any]] = []
        for svc_spec in self.services.values():
            for op_spec in svc_spec.operations.values():
                if not op_spec.readonly:
                    continue
                if role is not None and not self.is_service_op_allowed(role, svc_spec, op_spec, role_spec=role_spec):
                    continue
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
        "Decimal": "小数",
        "AttachmentRef": "附件",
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
    def _mm_annotation_type_label(
        cls,
        ann: Any,
        domain_entities: Mapping[str, type[Entity]] | None = None,
    ) -> str:
        if isinstance(ann, typing.ForwardRef):
            ann = ann.__forward_arg__
        if isinstance(ann, str):
            raw_s = ann.strip()
            m_opt = re.fullmatch(r"Optional\[(.+)\]", raw_s)
            if m_opt:
                raw_s = m_opt.group(1).strip()
            if "|" in raw_s:
                parts = [p.strip() for p in raw_s.split("|") if p.strip() not in ("None", "NoneType")]
                if parts:
                    raw_s = parts[0]
            if raw_s.startswith(("list[", "tuple[", "set[", "Sequence[")):
                return "列表"
            if raw_s.startswith(("dict[", "Mapping[")):
                return "对象"
            m_ref = re.fullmatch(r"Ref\[\s*['\"]?([A-Za-z_][A-Za-z0-9_]*)['\"]?\s*\]", raw_s)
            if m_ref:
                ref_target = m_ref.group(1)
                tgt_cls = (domain_entities or {}).get(ref_target)
                tgt_lbl = cls._mm_entity_label(tgt_cls) if tgt_cls is not None else ref_target
                safe_tgt = re.sub(r"[^0-9A-Za-z_\u4e00-\u9fff]", "", tgt_lbl)
                return f"关联_{safe_tgt}" if safe_tgt else "关联"
            base_name = raw_s.split("[", 1)[0].split(".")[-1].strip()
            return cls._TYPE_ZH_LABELS.get(base_name, base_name or "文本")
        inner, _ = _unwrap_optional(ann)
        base, ref_meta = _extract_ref_meta(inner)
        if ref_meta is not None:
            ref_target = ref_meta.target.__name__ if isinstance(ref_meta.target, type) else str(ref_meta.target)
            tgt_cls = (domain_entities or {}).get(ref_target)
            tgt_lbl = cls._mm_entity_label(tgt_cls) if tgt_cls is not None else ref_target
            safe_tgt = re.sub(r"[^0-9A-Za-z_\u4e00-\u9fff]", "", tgt_lbl)
            return f"关联_{safe_tgt}" if safe_tgt else "关联"
        origin = get_origin(base)
        if origin in (list, tuple, set):
            return "列表"
        if origin is dict:
            return "对象"
        if origin in (Union, getattr(typing, "UnionType", type(int | str))):
            non_none = [a for a in get_args(base) if a is not type(None)]
            if non_none:
                return cls._mm_annotation_type_label(non_none[0], domain_entities)
            return "文本"
        raw_t = getattr(base, "__name__", None)
        if not raw_t:
            return "文本"
        return cls._TYPE_ZH_LABELS.get(raw_t, raw_t)

    @classmethod
    def _mm_type_label(cls, fmeta: FieldMeta, domain_entities: Mapping[str, type[Entity]]) -> str:
        if fmeta.ref_target:
            tgt_cls = domain_entities.get(fmeta.ref_target)
            tgt_lbl = cls._mm_entity_label(tgt_cls) if tgt_cls is not None else fmeta.ref_target
            safe_tgt = re.sub(r"[^0-9A-Za-z_\u4e00-\u9fff]", "", tgt_lbl)
            return f"关联_{safe_tgt}" if safe_tgt else "关联"
        return cls._mm_annotation_type_label(fmeta.base_type, domain_entities)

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
        from .dsl_introspect import resolve_ast_str

        return resolve_ast_str(node, fn_globals)

    @staticmethod
    def _resolve_ast_str_seq(node: ast.AST, fn_globals: Mapping[str, Any]) -> list[str]:
        from .dsl_introspect import resolve_ast_str_seq

        return resolve_ast_str_seq(node, fn_globals)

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
        from .dsl_introspect import extract_workitem_dispatches

        return extract_workitem_dispatches(self, fn)

    def _extract_service_outbox_dispatches(self, fn: Callable[..., Any] | None) -> list[tuple[str, str]]:
        """Statically extract ``tx.emit_service_call(ServiceInterface, op, ...)`` calls via AST."""
        from .dsl_introspect import extract_service_outbox_dispatches

        return extract_service_outbox_dispatches(self, fn)

    def _extract_entity_action_fsm(
        self,
        ecls: type[Entity],
        fn: Callable[..., Any] | None,
    ) -> tuple[list[str], str | None, list[str]]:
        """Extract ``(from_states, to_state, guarded_states)`` for an ``Entity.@action`` via AST + FSM."""
        from .dsl_introspect import extract_entity_action_fsm

        return extract_entity_action_fsm(ecls, fn)

    def _extract_action_semantics(
        self,
        aspec: ActionSpec,
        domain_entities: Mapping[str, type[Entity]],
    ) -> dict[str, Any]:
        """Extract deterministic creates / requires / state_requires / FSM transitions / in-place updates via AST."""
        from .dsl_introspect import extract_action_semantics

        return extract_action_semantics(self, aspec, domain_entities)

    def _infer_invariant_choices(self) -> dict[str, tuple[str, ...]]:
        """Statically detect closed string domains from ``@invariant`` checks."""
        from .dsl_introspect import infer_invariant_choices

        return infer_invariant_choices(self)

    def _infer_action_inline_choices(self, fn: Callable[..., Any] | None) -> dict[str, tuple[str, ...]]:
        """Statically detect closed string domains checked inside an @action body."""
        from .dsl_introspect import infer_action_inline_choices

        return infer_action_inline_choices(fn)

    def infer_action_param_hints(self, aspec: ActionSpec) -> dict[str, dict[str, Any]]:
        """M2 static parameter metadata for forms/clients: Ref dropdowns, auto-generated PKs, choices, labels, advanced flags."""
        from .dsl_introspect import infer_action_param_hints

        return infer_action_param_hints(
            self,
            aspec,
            entity_base=Entity,
            work_item_base=WorkItem,
            find_ref_meta=_find_ref_meta_in_field,
            default_id_prefix=_default_id_prefix,
        )

    @staticmethod
    def _extract_touched_entities(fn: Callable[..., Any] | None, known_entities: set[str]) -> list[str]:
        """Statically detect Entity names referenced inside an @action or Service.@op body."""
        from .dsl_introspect import extract_touched_entities

        return extract_touched_entities(fn, known_entities)

    @staticmethod
    def _summarize_fsm_path(transitions: Mapping[str, Sequence[str]]) -> str:
        """Build a concise linear preview of an FSM."""
        from .dsl_introspect import summarize_fsm_path

        return summarize_fsm_path(transitions)

    def _build_overview_brief(self) -> dict[str, Any]:
        """Build a zero-jargon structured overview brief for human consumption."""
        from .dsl_introspect import build_overview_brief

        return build_overview_brief(self, work_item_base=WorkItem)

    def to_mermaid(self) -> dict[str, Any]:
        """Deterministically project this Ontology into Mermaid diagrams (zero hallucination)."""
        from .dsl_mermaid import render_ontology_mermaid

        return render_ontology_mermaid(self)

    def is_service_op_allowed(
        self,
        role: str,
        svc_spec: ServiceSpec,
        op_spec: ServiceMethodSpec,
        *,
        role_spec: RoleSpec | None = None,
    ) -> bool:
        if role == "admin":
            return True
        if op_spec.roles:
            if role in op_spec.roles:
                return True
            if role == "__public__" and svc_spec.public and op_spec.public:
                if any(r in self.public_roles for r in op_spec.roles):
                    return True
            if role_spec is not None and op_spec.full_name in role_spec.allowed_actions:
                return True
            return False
        if svc_spec.public and op_spec.public:
            return True
        if role_spec is not None and op_spec.full_name in role_spec.allowed_actions:
            return True
        # Private @op(readonly=True, roles=()) blocks __public__/external AgentInterfaces while allowing internal callers
        if op_spec.readonly and role != "__public__" and role not in self.agent_interfaces:
            return True
        return False

    def is_role_allowed(
        self,
        role: str,
        spec: ActionSpec,
        *,
        role_spec: RoleSpec | None = None,
    ) -> bool:
        if role == "admin":
            return True
        svc_spec = self.services.get(spec.service_cls.__name__) if spec.service_cls is not None else None
        op_spec = svc_spec.operations.get(spec.method_name) if (svc_spec is not None and spec.method_name is not None) else None
        if op_spec is not None and op_spec.is_webhook:
            return False
        if role in spec.roles:
            return True
        if role_spec is not None and spec.name in role_spec.allowed_actions:
            return True
        # Public Service @op(roles=()) is explicitly exposed to external/public callers (excluding @webhook);
        # also allow anonymous '__public__' on public Service @ops whose roles list names a declared public Role.
        if svc_spec is not None and svc_spec.public and op_spec is not None and op_spec.public:
            if not spec.roles or (role == "__public__" and any(r in self.public_roles for r in spec.roles)):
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
                    "kind": self.resolve_entity_kind(ename),
                    "kind_explicit": ename in self.entity_kinds,
                    "archetype": self.entity_archetypes.get(ename),
                    "alignment_strategy": master_alignment_strategy(self.entity_archetypes.get(ename)),
                    "satisfies": list(self.entity_satisfies.get(ename, ())),
                    "module": self.entity_modules.get(ename),
                    "fields": {
                        fname: {
                            "type": getattr(fm.base_type, "__name__", str(fm.base_type)),
                            "nullable": bool(fm.nullable),
                        }
                        for fname, fm in ecls.__oo_fields__.items()
                    },
                    "refs": dict(ecls.__oo_refs__),
                    "ref_where": {
                        fname: dict(fm.ref_where)
                        for fname, fm in ecls.__oo_fields__.items()
                        if fm.ref_where
                    },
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
            "modules": {
                mname: {
                    "label": mspec.label,
                    "description": mspec.description,
                    "entities": sorted(e for e, m in self.entity_modules.items() if m == mname),
                    "services": sorted(s for s, m in self.service_modules.items() if m == mname),
                    "roles": sorted(r for r, m in self.role_modules.items() if m == mname),
                }
                for mname, mspec in self.modules.items()
            },
            "flows": {
                fname: {
                    "title": fspec.title,
                    "description": fspec.description,
                    "entities": list(fspec.entities),
                    "work_items": list(fspec.work_items),
                    "roles": list(fspec.roles),
                }
                for fname, fspec in self.flows.items()
            },
            "services": {
                sname: {
                    "description": sspec.description,
                    "public": sspec.public,
                    "implements": list(sspec.implements),
                    "module": self.service_modules.get(sname),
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
                    "module": self.role_modules.get(rname),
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
                    "objectives": [
                        {"name": o.name, "goal": o.goal, "metric": o.metric, "mode": o.mode, "instructions": o.instructions}
                        for o in rspec.objectives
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
