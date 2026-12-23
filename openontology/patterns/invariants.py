"""M1.5 Composable ``@invariant`` Combinators (Pure PIM, Zero IO/ORM).

Each combinator registers a standard governed ``@onto.invariant`` directly on an
``Ontology`` instance using concrete entity classes and field names supplied by
the M1 domain author (or automated distillation compiler).
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Sequence

from openontology.dsl import Entity, Ontology, ReadContext
from openontology.errors import InvariantError


def _to_dec(val: Any) -> Decimal:
    if isinstance(val, Decimal):
        return val
    return Decimal(str(val if val is not None else "0"))


def bind_header_lines_invariant(
    onto: Ontology,
    *,
    header: type[Entity],
    header_amount_field: str,
    line: type[Entity],
    fk_field: str,
    line_amount_field: str,
    active_states: Sequence[str] = (),
    tolerance: Decimal = Decimal("0.01"),
    name: str | None = None,
) -> Any:
    """Enforce ``header.<amount> == sum(lines.<amount>)`` across active header states."""
    inv_name = name or f"m15_header_lines_{header.__name__}_{line.__name__}"
    pk_name = header.primary_key_name()
    status_field = getattr(header, "__oo_status_field__", "status")
    enforced = frozenset(active_states)

    def _check(ctx: ReadContext) -> None:
        headers = ctx.query(header)
        if not headers:
            return
        lines_by_fk: dict[Any, list[Any]] = {}
        for ln in ctx.query(line):
            lines_by_fk.setdefault(getattr(ln, fk_field), []).append(ln)
        for hdr in headers:
            if enforced and getattr(hdr, status_field, None) not in enforced:
                continue
            hdr_pk = getattr(hdr, pk_name)
            rel_lines = lines_by_fk.get(hdr_pk, [])
            line_sum = sum((_to_dec(getattr(ln, line_amount_field)) for ln in rel_lines), Decimal("0"))
            hdr_amt = _to_dec(getattr(hdr, header_amount_field))
            if abs(hdr_amt - line_sum) > tolerance:
                raise InvariantError(
                    f"{header.__name__}({hdr_pk}) 总额 {hdr_amt} 与 {line.__name__} 明细合计 {line_sum} 不一致",
                    code="M15_HEADER_LINES_MISMATCH",
                )

    _check.__name__ = inv_name
    _check.__doc__ = f"单头明细金额守恒：{header.__name__}.{header_amount_field} == sum({line.__name__}.{line_amount_field})"
    return onto.invariant(name=inv_name, description=_check.__doc__)(_check)


def bind_sod_invariant(
    onto: Ontology,
    *,
    entity: type[Entity],
    actor_fields: Sequence[str],
    enforced_states: Sequence[str] = (),
    name: str | None = None,
) -> Any:
    """Enforce Separation of Duties (Hohfeldian authority segregation): distinct actors across specified fields."""
    if len(actor_fields) < 2:
        raise ValueError("bind_sod_invariant requires at least two actor_fields")
    inv_name = name or f"m15_sod_{entity.__name__}_{'_'.join(actor_fields)}"
    pk_name = entity.primary_key_name()
    status_field = getattr(entity, "__oo_status_field__", "status")
    enforced = frozenset(enforced_states)
    fields_tuple = tuple(actor_fields)

    def _check(ctx: ReadContext) -> None:
        for row in ctx.query(entity):
            if enforced and getattr(row, status_field, None) not in enforced:
                continue
            seen: dict[str, str] = {}
            for fname in fields_tuple:
                raw = str(getattr(row, fname, "") or "").strip()
                if not raw:
                    continue
                if raw in seen:
                    raise InvariantError(
                        f"{entity.__name__}({getattr(row, pk_name)}) 违反权责分离红线："
                        f"{seen[raw]} 与 {fname} 不得为同一经办人 ({raw})",
                        code="M15_SOD_VIOLATION",
                    )
                seen[raw] = fname

    _check.__name__ = inv_name
    _check.__doc__ = f"权责分离红线：{entity.__name__} 的 {list(fields_tuple)} 不得为同一主体"
    return onto.invariant(name=inv_name, description=_check.__doc__)(_check)


def bind_non_negative_ledger_invariant(
    onto: Ontology,
    *,
    ledger: type[Entity],
    balance_fields: Sequence[str],
    max_field_pairs: Sequence[tuple[str, str]] = (),
    name: str | None = None,
) -> Any:
    """Enforce REA ledger conservation: designated balances >= 0 and optional ``used <= total`` caps."""
    inv_name = name or f"m15_ledger_conservation_{ledger.__name__}"
    pk_name = ledger.primary_key_name()
    bal_tuple = tuple(balance_fields)
    pair_tuple = tuple(max_field_pairs)

    def _check(ctx: ReadContext) -> None:
        for row in ctx.query(ledger):
            pk = getattr(row, pk_name)
            for bf in bal_tuple:
                val = _to_dec(getattr(row, bf))
                if val < Decimal("0"):
                    raise InvariantError(
                        f"台账 {ledger.__name__}({pk}) 字段 {bf}={val} 违反非负守恒红线",
                        code="M15_LEDGER_NEGATIVE_BALANCE",
                    )
            for used_f, cap_f in pair_tuple:
                used_v = _to_dec(getattr(row, used_f))
                cap_v = _to_dec(getattr(row, cap_f))
                if used_v > cap_v:
                    raise InvariantError(
                        f"台账 {ledger.__name__}({pk}) {used_f}({used_v}) 超出上限 {cap_f}({cap_v})",
                        code="M15_LEDGER_CAP_EXCEEDED",
                    )

    _check.__name__ = inv_name
    _check.__doc__ = f"REA 台账守恒：{ledger.__name__} 字段 {list(bal_tuple)} 非负且不超上限"
    return onto.invariant(name=inv_name, description=_check.__doc__)(_check)


def bind_recusal_invariant(
    onto: Ontology,
    *,
    decision_entity: type[Entity],
    actor_field: str,
    excluded_actors_field: str,
    enforced_states: Sequence[str] = (),
    name: str | None = None,
) -> Any:
    """Enforce conflict-of-interest recusal: adjudicator/evaluator cannot appear in excluded related actors."""
    inv_name = name or f"m15_recusal_{decision_entity.__name__}_{actor_field}"
    pk_name = decision_entity.primary_key_name()
    status_field = getattr(decision_entity, "__oo_status_field__", "status")
    enforced = frozenset(enforced_states)

    def _check(ctx: ReadContext) -> None:
        for row in ctx.query(decision_entity):
            if enforced and getattr(row, status_field, None) not in enforced:
                continue
            actor_val = str(getattr(row, actor_field, "") or "").strip()
            if not actor_val:
                continue
            raw_excl = getattr(row, excluded_actors_field, None)
            if isinstance(raw_excl, str):
                excluded = {tok.strip() for tok in raw_excl.replace(";", ",").split(",") if tok.strip()}
            elif isinstance(raw_excl, (list, tuple, set, frozenset)):
                excluded = {str(x).strip() for x in raw_excl if str(x).strip()}
            else:
                excluded = set()
            if actor_val in excluded:
                raise InvariantError(
                    f"{decision_entity.__name__}({getattr(row, pk_name)}) 违反利益回避红线："
                    f"裁决/评审主体 {actor_val} 属于关联回避名单",
                    code="M15_RECUSAL_VIOLATION",
                )

    _check.__name__ = inv_name
    _check.__doc__ = f"利益回避红线：{decision_entity.__name__}.{actor_field} 不得命中 {excluded_actors_field}"
    return onto.invariant(name=inv_name, description=_check.__doc__)(_check)


def bind_policy_effective_window_invariant(
    onto: Ontology,
    *,
    policy_entity: type[Entity],
    scope_field: str = "",
    effective_status: str = "effective",
    max_active_per_scope: int = 1,
    name: str | None = None,
) -> Any:
    """Enforce at most ``max_active_per_scope`` active ``Policy`` versions per scope (prevents ambiguous soft-law)."""
    inv_name = name or f"m15_policy_active_unique_{policy_entity.__name__}"
    status_field = getattr(policy_entity, "__oo_status_field__", "status")

    def _check(ctx: ReadContext) -> None:
        counts: dict[str, int] = {}
        for row in ctx.query(policy_entity):
            if getattr(row, status_field, None) != effective_status:
                continue
            key = str(getattr(row, scope_field, "__global__") or "__global__") if scope_field else "__global__"
            counts[key] = counts.get(key, 0) + 1
            if counts[key] > max_active_per_scope:
                raise InvariantError(
                    f"策略实体 {policy_entity.__name__} 在作用域 {key!r} 下存在多个同时生效版本（上限 {max_active_per_scope}）",
                    code="M15_POLICY_OVERLAP",
                )

    _check.__name__ = inv_name
    _check.__doc__ = f"软法唯一生效红线：{policy_entity.__name__} 同一作用域至多 {max_active_per_scope} 个生效版本"
    return onto.invariant(name=inv_name, description=_check.__doc__)(_check)
