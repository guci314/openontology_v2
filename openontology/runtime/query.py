"""LINQ-style ObjectSet query compiler (belongs strictly to Runtime / PSM).

Compiles declarative object-set operations (``where``, ``traverse``, ``order_by``,
``limit``, ``offset``, ``count``, ``aggregate``) into real SQLAlchemy 2.0 ``select()``
statements with:
* Push-down RLS filtering on every entity hop (prevents cross-tenant join leaks)
* Structural anti-side-channel enforcement on ``__masked_fields__`` (where, order_by, aggregate)
* Automatic bidirectional ``Ref[T]`` traversal without exposing table names or SQL JOINs
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Mapping, Sequence

from sqlalchemy import Numeric, cast, func, literal, or_, select
from sqlalchemy.orm import Session, aliased
from sqlalchemy.sql import Select

from ..dsl import Actor, Entity
from ..errors import SideChannelViolationError
from .security import decimal_sort_key

_SUPPORTED_OPS = frozenset(
    {"eq", "ne", "gt", "gte", "lt", "lte", "in", "not_in", "contains", "startswith", "endswith", "is_null"}
)
_SUPPORTED_AGGS = frozenset({"sum", "avg", "min", "max", "count"})


@dataclass(frozen=True)
class Predicate:
    field: str
    op: str
    value: Any


@dataclass(frozen=True)
class OrderSpec:
    field: str
    desc: bool = False


@dataclass(frozen=True)
class TraverseHop:
    source_cls: type[Entity]
    target_cls: type[Entity]
    source_predicates: tuple[Predicate, ...]
    via: str | None = None


def _coerce_scalar(base_type: Any, val: Any) -> Any:
    """Coerce ISO-8601 JSON strings / numeric inputs into Python ``date``/``datetime``/``Decimal``."""
    if val is None:
        return val
    if base_type is Decimal:
        if isinstance(val, Decimal):
            return val
        return Decimal(str(val))
    if not isinstance(val, str):
        return val
    if base_type is datetime:
        return datetime.fromisoformat(val.replace("Z", "+00:00"))
    if base_type is date:
        if "T" in val or " " in val:
            return datetime.fromisoformat(val.replace("Z", "+00:00")).date()
        return date.fromisoformat(val)
    return val


def parse_predicates(entity_cls: type[Entity], filters: dict[str, Any]) -> tuple[Predicate, ...]:
    """Parse ``field__op=value`` kwargs into validated ``Predicate`` objects."""
    preds: list[Predicate] = []
    fields_map = entity_cls.__oo_fields__
    masked = entity_cls.__oo_masked__

    for raw_key, val in filters.items():
        if "__" in raw_key:
            fname, op = raw_key.rsplit("__", 1)
            if op not in _SUPPORTED_OPS:
                raise ValueError(f"Unsupported filter operator {op!r} in {raw_key!r}")
        else:
            fname, op = raw_key, "eq"

        if fname not in fields_map:
            raise ValueError(f"Unknown field {fname!r} on entity {entity_cls.__name__!r}")
        if fname in masked:
            raise SideChannelViolationError(
                f"Filtering on masked field {entity_cls.__name__}.{fname} is forbidden",
                code="MASKED_PREDICATE_FORBIDDEN",
            )
        base_type = fields_map[fname].base_type
        if op in ("in", "not_in") and val is not None:
            coerced: Any = [_coerce_scalar(base_type, item) for item in val]
        elif op in ("eq", "ne", "gt", "gte", "lt", "lte"):
            coerced = _coerce_scalar(base_type, val)
        else:
            coerced = val
        preds.append(Predicate(field=fname, op=op, value=coerced))
    return tuple(preds)


def parse_order_specs(entity_cls: type[Entity], fields: Sequence[str]) -> tuple[OrderSpec, ...]:
    """Parse ``order_by('-amount_total', 'order_id')`` specs with anti-side-channel check."""
    specs: list[OrderSpec] = []
    valid_fields = set(entity_cls.__oo_fields__.keys())
    masked = entity_cls.__oo_masked__

    for raw in fields:
        desc = raw.startswith("-")
        fname = raw[1:] if desc else raw
        if fname not in valid_fields:
            raise ValueError(f"Unknown order_by field {fname!r} on entity {entity_cls.__name__!r}")
        if fname in masked:
            raise SideChannelViolationError(
                f"Ordering by masked field {entity_cls.__name__}.{fname} is forbidden",
                code="MASKED_ORDER_FORBIDDEN",
            )
        specs.append(OrderSpec(field=fname, desc=desc))
    return tuple(specs)


def _entity_has_effective_rls(
    entity_cls: type[Entity],
    entities: Mapping[str, type[Entity]] | None,
    _visited: frozenset[str] = frozenset(),
) -> bool:
    if entity_cls.__oo_rls__:
        return True
    if not entities or entity_cls.__name__ in _visited:
        return False
    next_v = _visited | {entity_cls.__name__}
    for _ref_f, tgt_name in getattr(entity_cls, "__oo_refs__", {}).items():
        tgt_cls = entities.get(tgt_name)
        if tgt_cls is not None and tgt_cls is not entity_cls and _entity_has_effective_rls(tgt_cls, entities, next_v):
            return True
    return False


def _apply_rls(
    stmt: Select[Any],
    entity_ref: Any,
    entity_cls: type[Entity],
    actor: Actor,
    *,
    rls_unscoped: bool = False,
    entities: Mapping[str, type[Entity]] | None = None,
    _visited: frozenset[str] = frozenset(),
) -> Select[Any]:
    """Push direct & parent-inherited (via Ref[Parent]) RLS filters into SQL WHERE clauses."""
    if actor.role == "admin" or rls_unscoped:
        return stmt
    for rls_col in entity_cls.__oo_rls__:
        if rls_col not in actor.rls_tags:
            return stmt.where(False)
        val = str(actor.rls_tags[rls_col])
        stmt = stmt.where(getattr(entity_ref, rls_col) == val)

    # Inherited parent RLS: when a non-WorkItem child entity has no direct rls_tag columns,
    # propagate RLS from any RLS-bearing parent Entity referenced via forward Ref[Parent].
    # Rule: (a) every populated non-NULL RLS-bearing Ref target group must satisfy parent RLS;
    # (b) at least one RLS-bearing Ref must be populated and match (prevents all-NULL orphan leaks).
    from ..dsl import WorkItem as _WorkItem

    if (
        not entity_cls.__oo_rls__
        and not issubclass(entity_cls, _WorkItem)
        and entities
        and entity_cls.__name__ not in _visited
    ):
        next_v = _visited | {entity_cls.__name__}
        grouped: dict[str, list[tuple[str, type[Entity]]]] = {}
        for ref_field, tgt_name in getattr(entity_cls, "__oo_refs__", {}).items():
            tgt_cls = entities.get(tgt_name)
            if tgt_cls is None or tgt_cls is entity_cls or tgt_name in next_v:
                continue
            if _entity_has_effective_rls(tgt_cls, entities, next_v):
                grouped.setdefault(tgt_name, []).append((ref_field, tgt_cls))
        if grouped:
            any_match_clauses = []
            for _tgt_name, ref_list in grouped.items():
                grp_exists = []
                grp_all_nullable = True
                grp_null_checks = []
                for ref_field, tgt_cls in ref_list:
                    fmeta = entity_cls.__oo_fields__.get(ref_field)
                    if not (fmeta and fmeta.nullable):
                        grp_all_nullable = False
                    ref_col = getattr(entity_ref, ref_field)
                    grp_null_checks.append(ref_col.is_(None))
                    parent_alias = aliased(tgt_cls)
                    sub = (
                        select(literal(1))
                        .select_from(parent_alias)
                        .where(getattr(parent_alias, tgt_cls.primary_key_name()) == ref_col)
                    )
                    sub = _apply_rls(
                        sub,
                        parent_alias,
                        tgt_cls,
                        actor,
                        rls_unscoped=False,
                        entities=entities,
                        _visited=next_v,
                    )
                    ex = sub.exists()
                    grp_exists.append(ex)
                    any_match_clauses.append(ex)
                grp_match = grp_exists[0] if len(grp_exists) == 1 else or_(*grp_exists)
                if grp_all_nullable and len(grouped) > 1:
                    # Optional secondary polymorphic parent FK: allowed if NULL, otherwise must match RLS
                    stmt = stmt.where(or_(*grp_null_checks, grp_match))
                else:
                    stmt = stmt.where(grp_match)
            if len(grouped) > 1 and any_match_clauses:
                stmt = stmt.where(or_(*any_match_clauses))
    return stmt


def _is_decimal_field(entity_cls: type[Entity], fname: str) -> bool:
    fmeta = entity_cls.__oo_fields__.get(fname)
    return bool(fmeta is not None and fmeta.base_type is Decimal)


def _apply_predicate(
    stmt: Select[Any],
    entity_ref: Any,
    entity_cls: type[Entity],
    pred: Predicate,
    *,
    dialect_name: str = "sqlite",
) -> Select[Any]:
    col = getattr(entity_ref, pred.field)
    op = pred.op
    val = pred.value
    is_dec = _is_decimal_field(entity_cls, pred.field)

    if is_dec and op in ("eq", "ne", "gt", "gte", "lt", "lte", "in", "not_in"):
        if dialect_name == "sqlite":
            lhs = func.oo_dec_key(col)
            cmp_val: Any = [decimal_sort_key(v) for v in val] if op in ("in", "not_in") else decimal_sort_key(val)
        else:
            lhs = cast(col, Numeric)
            cmp_val = (
                [v if isinstance(v, Decimal) else Decimal(str(v)) for v in val]
                if op in ("in", "not_in")
                else (val if isinstance(val, Decimal) else Decimal(str(val)))
            )
        if op == "eq":
            return stmt.where(lhs == cmp_val)
        if op == "ne":
            return stmt.where(lhs != cmp_val)
        if op == "gt":
            return stmt.where(lhs > cmp_val)
        if op == "gte":
            return stmt.where(lhs >= cmp_val)
        if op == "lt":
            return stmt.where(lhs < cmp_val)
        if op == "lte":
            return stmt.where(lhs <= cmp_val)
        if op == "in":
            return stmt.where(lhs.in_(cmp_val))
        if op == "not_in":
            return stmt.where(lhs.notin_(cmp_val))

    if op == "eq":
        return stmt.where(col == val)
    if op == "ne":
        return stmt.where(col != val)
    if op == "gt":
        return stmt.where(col > val)
    if op == "gte":
        return stmt.where(col >= val)
    if op == "lt":
        return stmt.where(col < val)
    if op == "lte":
        return stmt.where(col <= val)
    if op == "in":
        return stmt.where(col.in_(list(val)))
    if op == "not_in":
        return stmt.where(col.notin_(list(val)))
    if op == "contains":
        return stmt.where(col.contains(str(val)))
    if op == "startswith":
        return stmt.where(col.startswith(str(val)))
    if op == "endswith":
        return stmt.where(col.endswith(str(val)))
    if op == "is_null":
        return stmt.where(col.is_(None) if bool(val) else col.is_not(None))
    raise ValueError(f"Unhandled operator {op!r}")


def _resolve_ref_link(
    source_cls: type[Entity],
    target_cls: type[Entity],
    via: str | None,
) -> tuple[str, str]:
    """Resolve bidirectional ``Ref[T]`` relationship between ``source_cls`` and ``target_cls``.

    Returns ``(direction, ref_field_name)`` where direction is:
    * ``"forward"``: ``source_cls.<ref_field>`` references ``target_cls.<pk>``
    * ``"reverse"``: ``target_cls.<ref_field>`` references ``source_cls.<pk>``
    """
    source_names = {c.__name__ for c in source_cls.__mro__ if getattr(c, "__oo_concrete__", False)}
    target_names = {c.__name__ for c in target_cls.__mro__ if getattr(c, "__oo_concrete__", False)}

    forward_matches = [f for f, tgt in source_cls.__oo_refs__.items() if tgt in target_names]
    reverse_matches = [f for f, tgt in target_cls.__oo_refs__.items() if tgt in source_names]

    if via is not None:
        if via in forward_matches:
            return "forward", via
        if via in reverse_matches:
            return "reverse", via
        raise ValueError(
            f"No Ref relation via {via!r} between {source_cls.__name__} and {target_cls.__name__}"
        )

    candidates: list[tuple[str, str]] = [
        *[("forward", f) for f in forward_matches],
        *[("reverse", f) for f in reverse_matches],
    ]
    if not candidates:
        raise ValueError(
            f"No Ref[T] relationship declared between {source_cls.__name__} and {target_cls.__name__}"
        )
    if len(candidates) > 1:
        raise ValueError(
            f"Ambiguous Ref[T] relationships between {source_cls.__name__} and {target_cls.__name__}: "
            f"{candidates}; specify via='<field_name>'"
        )
    return candidates[0]


def build_select_stmt(
    *,
    target_cls: type[Entity],
    hops: Sequence[TraverseHop],
    predicates: Sequence[Predicate],
    orders: Sequence[OrderSpec],
    limit_val: int | None,
    offset_val: int | None,
    actor: Actor,
    rls_unscoped: bool = False,
    entities: Mapping[str, type[Entity]] | None = None,
    dialect_name: str = "sqlite",
) -> Select[Any]:
    """Compile an ``ObjectSet`` query chain into a governed SQLAlchemy 2.0 ``Select``."""
    stmt = select(target_cls)

    if hops:
        # Join in reverse order from target_cls back to the root source so dst_ref is always in FROM
        hop_aliases: list[Any] = [aliased(h.source_cls) for h in hops]
        for idx in reversed(range(len(hops))):
            hop = hops[idx]
            src_alias = hop_aliases[idx]
            dst_ref = hop_aliases[idx + 1] if idx + 1 < len(hops) else target_cls
            direction, ref_field = _resolve_ref_link(hop.source_cls, hop.target_cls, hop.via)
            if direction == "forward":
                join_cond = getattr(src_alias, ref_field) == getattr(dst_ref, hop.target_cls.primary_key_name())
            else:
                join_cond = getattr(dst_ref, ref_field) == getattr(src_alias, hop.source_cls.primary_key_name())
            stmt = stmt.join(src_alias, join_cond)
            # Enforce RLS + predicates on every traversed hop!
            stmt = _apply_rls(stmt, src_alias, hop.source_cls, actor, rls_unscoped=rls_unscoped, entities=entities)
            for pred in hop.source_predicates:
                stmt = _apply_predicate(stmt, src_alias, hop.source_cls, pred, dialect_name=dialect_name)
        # Deduplicate target entities when traversing 1-to-N -> N-to-1
        stmt = stmt.distinct()

    # Apply RLS & predicates on target entity
    stmt = _apply_rls(stmt, target_cls, target_cls, actor, rls_unscoped=rls_unscoped, entities=entities)
    for pred in predicates:
        stmt = _apply_predicate(stmt, target_cls, target_cls, pred, dialect_name=dialect_name)

    for o in orders:
        col = getattr(target_cls, o.field)
        if _is_decimal_field(target_cls, o.field):
            order_expr: Any = func.oo_dec_key(col) if dialect_name == "sqlite" else cast(col, Numeric)
        else:
            order_expr = col
        stmt = stmt.order_by(order_expr.desc() if o.desc else order_expr.asc())

    if offset_val is not None:
        stmt = stmt.offset(offset_val)
    if limit_val is not None:
        stmt = stmt.limit(limit_val)
    return stmt


def execute_aggregate(
    session: Session,
    *,
    target_cls: type[Entity],
    hops: Sequence[TraverseHop],
    predicates: Sequence[Predicate],
    actor: Actor,
    specs: dict[str, tuple[str, str]],
    allowed_pks: Sequence[Any] | None = None,
    rls_unscoped: bool = False,
    entities: Mapping[str, type[Entity]] | None = None,
) -> dict[str, Any]:
    """Execute governed SQL aggregations (sum / avg / min / max / count) over an ObjectSet.

    Preserves exact ``Decimal`` arithmetic for ``Decimal`` columns (zero IEEE-754 float drift)
    and supports caller-supplied ``allowed_pks`` for ``WorkItem`` JSON ``rls_scope`` filtering.
    """
    valid_fields = set(target_cls.__oo_fields__.keys())
    entity_cls_masked = target_cls.__oo_masked__
    pk_name = target_cls.primary_key_name()

    for out_name, (fname, agg_op) in specs.items():
        if agg_op not in _SUPPORTED_AGGS:
            raise ValueError(f"Unsupported aggregation {agg_op!r}; expected one of {sorted(_SUPPORTED_AGGS)}")
        if fname != "*":
            if fname not in valid_fields:
                raise ValueError(f"Unknown aggregate field {fname!r} on {target_cls.__name__!r}")
            if fname in entity_cls_masked:
                raise SideChannelViolationError(
                    f"Aggregating masked field {target_cls.__name__}.{fname} is forbidden",
                    code="MASKED_AGGREGATE_FORBIDDEN",
                )

    if allowed_pks is not None and not allowed_pks:
        return {
            out_name: (0 if agg_op == "count" else None)
            for out_name, (_fname, agg_op) in specs.items()
        }

    needs_decimal_exact = any(
        fname != "*" and agg_op in ("sum", "avg", "min", "max") and _is_decimal_field(target_cls, fname)
        for _out, (fname, agg_op) in specs.items()
    )

    dialect_name = session.bind.dialect.name if session.bind is not None else "sqlite"
    base_stmt = build_select_stmt(
        target_cls=target_cls,
        hops=hops,
        predicates=predicates,
        orders=(),
        limit_val=None,
        offset_val=None,
        actor=actor,
        rls_unscoped=rls_unscoped,
        entities=entities,
        dialect_name=dialect_name,
    )
    if allowed_pks is not None:
        base_stmt = base_stmt.where(getattr(target_cls, pk_name).in_(list(allowed_pks)))

    if needs_decimal_exact:
        rows = list(session.scalars(base_stmt).all())
        result: dict[str, Any] = {}
        for out_name, (fname, agg_op) in specs.items():
            if agg_op == "count":
                if fname == "*":
                    result[out_name] = len(rows)
                else:
                    result[out_name] = sum(1 for r in rows if getattr(r, fname, None) is not None)
                continue
            vals = [getattr(r, fname, None) for r in rows]
            non_null = [v for v in vals if v is not None]
            if not non_null:
                result[out_name] = None
                continue
            if _is_decimal_field(target_cls, fname):
                decs = [v if isinstance(v, Decimal) else Decimal(str(v)) for v in non_null]
                if agg_op == "sum":
                    result[out_name] = sum(decs, Decimal("0"))
                elif agg_op == "avg":
                    result[out_name] = sum(decs, Decimal("0")) / Decimal(len(decs))
                elif agg_op == "min":
                    result[out_name] = min(decs)
                elif agg_op == "max":
                    result[out_name] = max(decs)
            else:
                if agg_op == "sum":
                    result[out_name] = sum(non_null)
                elif agg_op == "avg":
                    result[out_name] = sum(non_null) / len(non_null)
                elif agg_op == "min":
                    result[out_name] = min(non_null)
                elif agg_op == "max":
                    result[out_name] = max(non_null)
        return result

    pk_subq = base_stmt.with_only_columns(getattr(target_cls, pk_name)).subquery()

    agg_cols = []
    out_keys: list[str] = []
    for out_name, (fname, agg_op) in specs.items():
        col = func.count() if (agg_op == "count" and fname == "*") else getattr(func, agg_op)(getattr(target_cls, fname))
        agg_cols.append(col.label(out_name))
        out_keys.append(out_name)

    agg_stmt = select(*agg_cols).where(getattr(target_cls, pk_name).in_(select(pk_subq)))
    row = session.execute(agg_stmt).one()
    return {k: row[idx] for idx, k in enumerate(out_keys)}
