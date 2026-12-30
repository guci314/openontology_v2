"""Two-Layer Orthogonal Entity Stereotypes & Conformance Metadata (Pure PIM).

Layer 1 — Operational View Stereotype (``EntityKind``, RFC-0004 §5.1):
    ``"master"`` | ``"document"`` | ``"ledger"``
    Drives UI grouping, Mermaid L1/L2 views, FSM liveness gates, and ledger audits.

Layer 2 — Master Data Ontological Archetype (``MasterArchetype``, RFC-0004 §5.1.1):
    ``"party"``  -- Social/legal individual (REA Agent)       -> ``authoritative_identity``
    ``"spec"``   -- Abstract universal/type (REA ResourceType)-> ``family_resemblance``
    ``"asset"``  -- Concrete physical carrier (REA Resource)  -> ``physical_identity``
    ``"policy"`` -- Versioned rule/tariff/period/standard     -> ``versioned_rule``

Satisfaction / Conformance Relation (``satisfies``):
    Explicitly connects concrete physical entities (``archetype="asset"``) or fungible
    lot/stock carriers (``kind="ledger"``) to one or more abstract ``spec`` ideals.
"""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal, Sequence

from .errors import GovernanceViolationError

if TYPE_CHECKING:
    from .dsl import Entity, Ontology

EntityKind = Literal["master", "document", "ledger"]
MasterArchetype = Literal["party", "spec", "asset", "policy"]
AlignmentStrategy = Literal[
    "authoritative_identity",
    "physical_identity",
    "family_resemblance",
    "versioned_rule",
]

VALID_ENTITY_KINDS: frozenset[str] = frozenset({"master", "document", "ledger"})
VALID_MASTER_ARCHETYPES: frozenset[str] = frozenset({"party", "spec", "asset", "policy"})

MASTER_LIFECYCLE_STATES: frozenset[str] = frozenset(
    {
        "active",
        "enabled",
        "inactive",
        "disabled",
        "suspended",
        "blacklisted",
        "archived",
        "discontinued",
        "retired",
        "obsolete",
        "frozen",
        "maintenance",
    }
)

LEDGER_NUMERIC_FIELD_TOKENS: tuple[str, ...] = (
    "balance",
    "available",
    "used_",
    "limit",
    "stock",
    "inventory",
    "quota",
    "credit",
    "reserve",
)

_ARCHETYPE_TO_ALIGNMENT: dict[MasterArchetype, AlignmentStrategy] = {
    "party": "authoritative_identity",
    "asset": "physical_identity",
    "spec": "family_resemblance",
    "policy": "versioned_rule",
}


def master_alignment_strategy(archetype: MasterArchetype | None) -> AlignmentStrategy | None:
    """Return the cross-organization alignment paradigm implied by a ``MasterArchetype``."""
    if archetype is None:
        return None
    return _ARCHETYPE_TO_ALIGNMENT.get(archetype)


def normalize_satisfies_targets(
    satisfies: type["Entity"] | str | Sequence[type["Entity"] | str] | None,
    *,
    owner_name: str,
) -> tuple[str, ...]:
    """Normalize ``satisfies`` argument into a deduplicated tuple of target entity names."""
    if satisfies is None:
        return ()
    if isinstance(satisfies, (str, type)):
        raw_items: Sequence[Any] = (satisfies,)
    elif isinstance(satisfies, Sequence):
        raw_items = satisfies
    else:
        raise TypeError(
            f"@ontology.entity(satisfies=...) on {owner_name!r} expects an Entity class, entity name str, "
            f"or sequence thereof, got {type(satisfies).__name__}"
        )

    out: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        if isinstance(item, type):
            if not getattr(item, "__oo_concrete__", False):
                raise TypeError(
                    f"@ontology.entity(satisfies=...) on {owner_name!r} requires concrete Entity classes, got {item!r}"
                )
            tname = item.__name__
        elif isinstance(item, str):
            tname = item.strip()
            if not tname:
                raise ValueError(f"@ontology.entity(satisfies=...) on {owner_name!r} contains an empty entity name")
        else:
            raise TypeError(
                f"@ontology.entity(satisfies=...) on {owner_name!r} expects Entity class or str, got {item!r}"
            )
        if tname == owner_name:
            raise ValueError(f"Entity {owner_name!r} cannot declare satisfies={tname!r} on itself")
        if tname not in seen:
            seen.add(tname)
            out.append(tname)
    return tuple(out)


def normalize_entity_stereotype(
    *,
    kind: EntityKind | None,
    archetype: MasterArchetype | None,
    satisfies: type["Entity"] | str | Sequence[type["Entity"] | str] | None,
    entity_name: str,
    is_work_item: bool,
) -> tuple[EntityKind | None, MasterArchetype | None, tuple[str, ...]]:
    """Validate and normalize two-layer orthogonal stereotype annotations on ``@onto.entity``."""
    if kind is not None and kind not in VALID_ENTITY_KINDS:
        raise ValueError(
            f"@ontology.entity(kind=...) must be one of {sorted(VALID_ENTITY_KINDS)}, got {kind!r}"
        )
    if archetype is not None and archetype not in VALID_MASTER_ARCHETYPES:
        raise ValueError(
            f"@ontology.entity(archetype=...) must be one of {sorted(VALID_MASTER_ARCHETYPES)}, got {archetype!r}"
        )
    if is_work_item:
        if kind is not None or archetype is not None or satisfies is not None:
            raise ValueError(
                f"WorkItem subclass {entity_name!r} is already an async collaboration envelope and cannot declare "
                f"kind={kind!r}, archetype={archetype!r}, or satisfies"
            )
        return None, None, ()

    eff_kind: EntityKind | None = kind
    if archetype is not None:
        if eff_kind is None:
            eff_kind = "master"
        elif eff_kind != "master":
            raise ValueError(
                f"@ontology.entity(archetype={archetype!r}) on {entity_name!r} is only valid for master-data entities "
                f"(kind='master' or kind=None), got kind={eff_kind!r}"
            )

    sat_targets = normalize_satisfies_targets(satisfies, owner_name=entity_name)
    return eff_kind, archetype, sat_targets


def infer_entity_kind(onto: "Ontology", entity_name: str) -> EntityKind | None:
    """Resolve explicit ``EntityKind`` or infer a zero-breaking fallback archetype (RFC-0004).

    * ``WorkItem`` subclasses return ``None`` (first-class async collaboration envelopes).
    * Explicit ``@onto.entity(kind=...)`` declarations ALWAYS take precedence.
    """
    from .dsl import WorkItem

    ecls = onto.entities.get(entity_name)
    if ecls is None or issubclass(ecls, WorkItem):
        return None
    explicit = onto.entity_kinds.get(entity_name)
    if explicit is not None:
        return explicit

    non_wi = {k: v for k, v in onto.entities.items() if not issubclass(v, WorkItem)}
    trans = ecls.__oo_transitions__ or {}
    if trans:
        states = set(trans.keys()) | {d for dsts in trans.values() for d in dsts}
        if states and states <= MASTER_LIFECYCLE_STATES:
            return "master"
        return "document"

    # Count distinct non-WorkItem entities pointing to this entity via Ref[T]
    incoming_refs = sum(
        1
        for other_name, other_cls in non_wi.items()
        if other_name != entity_name and entity_name in other_cls.__oo_refs__.values()
    )
    own_fields = ecls.__oo_fields__
    has_ledger_numeric = any(
        fm.base_type in (Decimal, float, int)
        and any(tok in fname.lower() for tok in LEDGER_NUMERIC_FIELD_TOKENS)
        for fname, fm in own_fields.items()
    )
    # Subordinate line-item entities point to a parent stateful document and have 0 incoming refs
    points_to_stateful_doc = any(
        tgt in non_wi
        and bool(non_wi[tgt].__oo_transitions__)
        and not (
            (
                set(non_wi[tgt].__oo_transitions__.keys())
                | {d for ds in non_wi[tgt].__oo_transitions__.values() for d in ds}
            )
            <= MASTER_LIFECYCLE_STATES
        )
        for tgt in ecls.__oo_refs__.values()
    )
    if points_to_stateful_doc and incoming_refs == 0:
        return "document"
    if has_ledger_numeric and incoming_refs == 0:
        return "ledger"
    if incoming_refs >= 2:
        return "master"
    if incoming_refs >= 1 and not has_ledger_numeric:
        return "master"
    return "document"


def validate_satisfies_relations(onto: "Ontology") -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Validate declared ``satisfies`` conformance edges for ``check_pim_gates``."""
    violations: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    for ename, targets in sorted(getattr(onto, "entity_satisfies", {}).items()):
        src_arch = onto.entity_archetypes.get(ename)
        src_kind = onto.resolve_entity_kind(ename)
        if src_arch == "party":
            warnings.append(
                {
                    "gate": "Gate_Stereotype_Satisfies_Target",
                    "detail": (
                        f"主体实体 {ename!r} (archetype='party') 声明了 satisfies={list(targets)}，"
                        "通常满足关系用于物理实体(asset)或批次台账(ledger)满足规格理念(spec)。"
                    ),
                }
            )
        for tgt in targets:
            if tgt not in onto.entities:
                violations.append(
                    {
                        "gate": "Gate_Stereotype_Satisfies_Target",
                        "detail": f"实体 {ename!r} 声明 satisfies={tgt!r}，但目标实体 {tgt!r} 未在本体中注册。",
                    }
                )
                continue
            tgt_arch = onto.entity_archetypes.get(tgt)
            if tgt_arch is not None and tgt_arch != "spec":
                violations.append(
                    {
                        "gate": "Gate_Stereotype_Satisfies_Target",
                        "detail": (
                            f"实体 {ename!r} (kind={src_kind!r}, archetype={src_arch!r}) 声明 satisfies={tgt!r}，"
                            f"但目标 {tgt!r} 的主数据子类为 archetype={tgt_arch!r} 而非 'spec'（理念/规格）。"
                        ),
                    }
                )
    return violations, warnings


def validate_kpi_op(
    *,
    owner_name: str,
    op_name: str,
    is_kpi: bool,
    is_readonly: bool,
    params_model: Any = None,
    kpi_unit: str = "",
    kpi_entity: Any = None,
    is_external_interface: bool = False,
) -> tuple[bool, str, str]:
    """Enforce compile-time hard gates for ``@op(readonly=True, kpi=True)`` derived KPI operations."""
    if not is_kpi:
        return False, "", ""
    if is_external_interface:
        raise GovernanceViolationError(
            f"External ServiceInterface {owner_name}.{op_name} cannot declare kpi=True "
            "(homepage KPI refresh must never trigger external RPC)",
            code="KPI_FORBIDDEN_ON_EXTERNAL_INTERFACE",
        )
    if not is_readonly:
        raise GovernanceViolationError(
            f"KPI operation {owner_name}.{op_name} must declare readonly=True",
            code="KPI_MUST_BE_READONLY",
        )
    if params_model is not None:
        req_params = [pname for pname, finfo in params_model.model_fields.items() if finfo.is_required()]
        if req_params:
            raise GovernanceViolationError(
                f"KPI operation {owner_name}.{op_name} must take zero required parameters "
                f"(besides self and ReadContext), got {req_params}",
                code="KPI_MUST_BE_ZERO_ARG",
            )
    if kpi_entity is None:
        norm_ent = ""
    elif isinstance(kpi_entity, type):
        norm_ent = kpi_entity.__name__
    else:
        norm_ent = str(kpi_entity).strip()
    return True, str(kpi_unit or "").strip(), norm_ent
