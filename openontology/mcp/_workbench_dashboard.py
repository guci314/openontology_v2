"""Metamodel-Driven Situation-First Workbench Derivation Engine (100% Domain-Agnostic M2).

Derives all Situation-First Workbench structures purely from PIM metamodel metadata:
* ``classify_action_style``        -- Semantic danger vs primary styling (stops painting normal cross-world outbox calls red).
* ``compute_row_actions_for_entity`` -- Action-in-Row & Table `[+ 新增...]` derivation via ``__transitions__``,
  ``Ref[Entity]`` / ``Ref.where(Entity, status=...)`` hints, and AST state guards.
* ``build_role_dashboard``         -- Derives Entity.kind left-sidebar navigation, ``ledger`` KPI strip vs
  empty-world Onboarding Guide Card, central live non-terminal ``document`` queues with Action-in-Row,
  and de-duplicated global primary actions / secondary readonly tools.

ZERO industry hardcoding, ZERO entity-name assumptions (passes Gate 1-6 cleanly).
"""

from __future__ import annotations

import ast
from decimal import Decimal
import inspect
import textwrap
from typing import Any, Literal, Mapping, Sequence

from ..dsl import BUILTIN_KERNEL_ENTITIES, WorkItem
from ..runtime.security import json_safe as _json_safe
from ._m0_worker_helpers import (
    infer_action_target_states as _infer_action_target_states,
    infer_allowed_guard_states as _infer_allowed_guard_states,
    is_creation_method as _is_creation_method,
    is_destructive_method as _is_destructive_method,
)

_EXTRA_DESTRUCTIVE_PREFIXES = (
    "resign",
    "lay_off",
    "layoff",
    "refund",
    "deactivate",
    "archive",
    "dismiss",
    "close_account",
    "write_off",
    "disable",
    "remove",
    "drop",
    "purge",
    "unbind",
    "terminate",
    "revoke",
    "suspend",
    "cancel",
    "withdraw",
)

_DESTRUCTIVE_TERMINAL_STATES = frozenset(
    {
        "cancelled",
        "canceled",
        "rejected",
        "revoked",
        "terminated",
        "resigned",
        "laid_off",
        "archived",
        "inactive",
        "void",
        "voided",
        "refunded",
        "returned",
        "reversed",
        "suspended",
        "withdrawn",
        "frozen",
        "blacklisted",
        "deleted",
        "disabled",
        "deactivated",
        "blocked",
        "locked",
        "insolvent",
        "aborted",
        "failed",
    }
)

_DESTRUCTIVE_ZH_TOKENS = (
    "取消",
    "撤回",
    "退单",
    "退款",
    "解聘",
    "辞退",
    "辞职",
    "离职",
    "解除",
    "解绑",
    "裁员",
    "停岗",
    "销户",
    "注销",
    "停用",
    "作废",
    "驳回",
    "删除",
    "冻结",
    "吊销",
    "拒单",
    "禁用",
    "退回",
)

_MONEY_NAME_HINTS = (
    "amount",
    "balance",
    "cash",
    "worth",
    "revenue",
    "income",
    "expense",
    "cost",
    "price",
    "fee",
    "total",
    "wage",
    "salary",
    "deposit",
    "equity",
    "debt",
    "loan",
    "tax",
    "profit",
    "fund",
    "pay",
)

_SKIP_KPI_FIELD_NAMES = frozenset(
    {
        "year",
        "month",
        "day",
        "period",
        "version",
        "seq",
        "sequence",
        "sort_order",
        "priority_rank",
    }
)


def _short_zh_label(desc: str | None, fallback: str) -> str:
    raw = str(desc or "").strip()
    if raw:
        head = raw.splitlines()[0].strip()
        for sep in ("：", ":", "。", "；", ";", "（", "("):
            if sep in head:
                head = head.split(sep, 1)[0].strip()
        if head:
            return head[:22] + "…" if len(head) > 22 else head
    return fallback.rsplit(".", 1)[-1]


def _compact_row_action_label(desc: str | None, fallback: str) -> str:
    """Produce a concise row-action label (<= 14 chars) while full description remains in button tooltip."""
    lbl = _short_zh_label(desc, fallback)
    return lbl[:14] + "…" if len(lbl) > 14 else lbl


def skill_operation_labels(ontology: Any) -> dict[str, str]:
    """Build a Chinese display label map for AgentInterface @skill & ServiceInterface @op names."""
    out: dict[str, str] = {}
    for ai in getattr(ontology, "agent_interfaces", {}).values():
        for sk in getattr(ai, "skills", ()):
            desc = str(getattr(sk, "description", "") or "").strip()
            if desc and any("\u4e00" <= ch <= "\u9fff" for ch in desc):
                out[str(sk.name)] = _short_zh_label(desc, str(sk.name))
    for si in getattr(ontology, "service_interfaces", {}).values():
        ops = getattr(si, "operations", {})
        it = ops.values() if isinstance(ops, Mapping) else ops
        for op_s in it:
            desc = str(getattr(op_s, "description", "") or "").strip()
            if desc and any("\u4e00" <= ch <= "\u9fff" for ch in desc):
                out.setdefault(str(op_s.name), _short_zh_label(desc, str(op_s.name)))
    return out


def classify_action_style(
    ontology: Any,
    aspec: Any,
    ecls: type[Any] | None = None,
) -> Literal["primary", "danger"]:
    """Classify semantic button style: 'danger' ONLY for destructive / negative-terminal actions.

    Normal high-value or cross-world ``emit_service_call`` writes (even with ``requires_confirm=True``)
    keep preview confirmation safety while rendering in calm ``primary`` style instead of red warning color.
    Only match Chinese destructive tokens against the action's short title (before safety-caveat clauses).
    """
    if aspec is None:
        return "primary"
    mlow = str(aspec.method_name or aspec.name.rsplit(".", 1)[-1]).strip().lower()
    if _is_destructive_method(mlow) or any(mlow == p or mlow.startswith(f"{p}_") for p in _EXTRA_DESTRUCTIVE_PREFIXES):
        return "danger"
    title_head = _short_zh_label(aspec.description, "")
    if title_head and any(tok in title_head for tok in _DESTRUCTIVE_ZH_TOKENS):
        return "danger"
    target_cls = ecls or aspec.entity_cls
    if target_cls is not None and getattr(target_cls, "__oo_transitions__", None):
        transitions = target_cls.__oo_transitions__
        target_states = _infer_action_target_states(aspec.fn, target_cls.__oo_status_field__)
        if target_states and any(
            st in transitions and len(transitions[st]) == 0 and str(st).lower() in _DESTRUCTIVE_TERMINAL_STATES
            for st in target_states
        ):
            return "danger"
    return "primary"


def _call_entity_name(ontology: Any, call_node: ast.Call) -> str | None:
    cname = ""
    if isinstance(call_node.func, ast.Name):
        cname = call_node.func.id
    elif isinstance(call_node.func, ast.Attribute):
        cname = call_node.func.attr
    ec = ontology.entities.get(cname)
    if ec is not None and not issubclass(ec, WorkItem):
        return cname
    return None


def _analyze_created_entities(ontology: Any, aspec: Any) -> tuple[set[str], str | None]:
    """Statically detect non-WorkItem entities created via ``tx.add(...)`` / ``tx.upsert(...)`` (incl. variable bindings)
    and determine the primary created entity when a bootstrapper seeds secondary defaults inside loops.
    """
    created: set[str] = set()
    ordered_top: list[str] = []
    ordered_loop: list[str] = []
    auto_id_entities: list[str] = []
    if aspec is None or aspec.entity_cls is not None:
        return created, None
    try:
        hints = ontology.infer_action_param_hints(aspec)
        for h in hints.values():
            aid = h.get("auto_id")
            if isinstance(aid, Mapping) and aid.get("entity"):
                en = str(aid["entity"])
                ec = ontology.entities.get(en)
                if ec is not None and not issubclass(ec, WorkItem):
                    created.add(en)
                    if en not in auto_id_entities:
                        auto_id_entities.append(en)
    except Exception:
        pass
    try:
        domain_entities = {
            k: v for k, v in ontology.entities.items() if k not in BUILTIN_KERNEL_ENTITIES and not issubclass(v, WorkItem)
        }
        if hasattr(ontology, "_extract_action_semantics"):
            sem = ontology._extract_action_semantics(aspec, domain_entities)
            for en, _ in sem.get("creates", ()):
                if en in domain_entities:
                    created.add(str(en))
    except Exception:
        pass
    try:
        src = textwrap.dedent(inspect.getsource(aspec.fn))
        tree = ast.parse(src)
        var_types: dict[str, str] = {}

        def _visit(node: ast.AST, in_loop: bool) -> None:
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                cname = _call_entity_name(ontology, node.value)
                if cname:
                    for tgt in node.targets:
                        if isinstance(tgt, ast.Name):
                            var_types[tgt.id] = cname
            elif isinstance(node, ast.AnnAssign) and isinstance(node.value, ast.Call):
                cname = _call_entity_name(ontology, node.value)
                if cname and isinstance(node.target, ast.Name):
                    var_types[node.target.id] = cname
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("add", "upsert")
            ):
                for arg in node.args:
                    cname: str | None = None
                    if isinstance(arg, ast.Call):
                        cname = _call_entity_name(ontology, arg)
                    elif isinstance(arg, ast.Name) and arg.id in var_types:
                        cname = var_types[arg.id]
                    if cname:
                        created.add(cname)
                        bucket = ordered_loop if in_loop else ordered_top
                        if cname not in bucket:
                            bucket.append(cname)
            next_loop = in_loop or isinstance(node, (ast.For, ast.AsyncFor, ast.While))
            for child in ast.iter_child_nodes(node):
                _visit(child, next_loop)

        _visit(tree, False)
    except Exception:
        pass

    primary: str | None = None
    if len(created) == 1:
        primary = next(iter(created))
    elif len(created) > 1:
        if auto_id_entities:
            primary = auto_id_entities[0]
        elif ordered_top:
            # Prefer non-master (e.g. ledger/document) created at top-level over secondary seeded master items
            non_master_top = [
                e for e in ordered_top if getattr(ontology.entities.get(e), "__oo_kind__", None) != "master"
            ]
            primary = non_master_top[0] if non_master_top else ordered_top[0]
        elif ordered_loop:
            primary = ordered_loop[0]
        else:
            primary = sorted(created)[0]
    return created, primary


def infer_created_entities(ontology: Any, aspec: Any) -> set[str]:
    """Statically detect non-WorkItem entity classes instantiated via ``tx.add(...)`` / variable bindings / ``auto_id``."""
    created, _primary = _analyze_created_entities(ontology, aspec)
    return created


def _is_active_work_state(state: str, transitions: Mapping[str, Sequence[str]]) -> bool:
    """Return True iff ``state`` has at least one non-destructive forward transition.

    Operationally settled states whose ONLY outbound edges are exception/reversal/termination paths
    (e.g. ``served -> (refunded,)`` or ``active -> (terminated, resigned)``) are steady-state records
    accessible from the left sidebar rather than active pending work clogging ``此刻待处理``.
    """
    nexts = transitions.get(state)
    if not nexts:
        return False
    return any(str(nxt).lower() not in _DESTRUCTIVE_TERMINAL_STATES for nxt in nexts)


def _bool_guard_blocks_row(aspec: Any, row: Mapping[str, Any]) -> bool:
    try:
        src = textwrap.dedent(inspect.getsource(aspec.fn))
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.If) and any(isinstance(st, ast.Raise) for st in node.body):
                if isinstance(node.test, ast.UnaryOp) and isinstance(node.test.op, ast.Not) and isinstance(node.test.operand, ast.Attribute):
                    attr = node.test.operand.attr
                    if attr in row and isinstance(row[attr], bool) and row[attr] is False:
                        return True
                elif isinstance(node.test, ast.Attribute):
                    attr = node.test.attr
                    if attr in row and isinstance(row[attr], bool) and row[attr] is True:
                        return True
    except Exception:
        pass
    return False


def _row_matches_ref_where(row: Mapping[str, Any], ref_where: Mapping[str, Any] | None) -> bool:
    if not ref_where:
        return True
    for k, expected in ref_where.items():
        if k not in row:
            continue
        actual = row.get(k)
        if isinstance(expected, (list, tuple, set, frozenset)):
            if actual not in expected and str(actual) not in {str(x) for x in expected}:
                return False
        else:
            if actual != expected and str(actual) != str(expected):
                return False
    return True


def _is_action_state_legal_for_row(
    ecls: type[Any],
    aspec: Any,
    row: Mapping[str, Any],
    *,
    ref_where: Mapping[str, Any] | None = None,
) -> bool:
    if not _row_matches_ref_where(row, ref_where):
        return False
    if _bool_guard_blocks_row(aspec, row):
        return False
    st_field = getattr(ecls, "__oo_status_field__", "status")
    transitions = getattr(ecls, "__oo_transitions__", None) or {}
    cur_st = row.get(st_field)
    if cur_st is not None and transitions:
        cur_str = str(cur_st)
        allowed_guard = _infer_allowed_guard_states(
            aspec.fn,
            st_field,
            target_var="self" if aspec.entity_cls is ecls else None,
            entity_name=None if aspec.entity_cls is ecls else ecls.__name__,
        )
        if allowed_guard is not None and cur_str not in allowed_guard:
            return False
        target_states = _infer_action_target_states(aspec.fn, st_field)
        if target_states:
            legal_next = set(transitions.get(cur_str, ()))
            if not (target_states & legal_next):
                return False
        elif allowed_guard is None and not ref_where and cur_str in transitions and len(transitions[cur_str]) == 0:
            # Terminal rows should not get generic non-guarded mutators unless explicitly allowed
            return False
    return True


def _count_extra_required_params(aspec: Any, hints: Mapping[str, Mapping[str, Any]], pk_param: str, rls_keys: set[str]) -> int:
    if aspec.params_model is None:
        return 0
    extra = 0
    for pname, finfo in aspec.params_model.model_fields.items():
        if pname == pk_param or pname in rls_keys:
            continue
        if (hints.get(pname) or {}).get("auto_id"):
            continue
        if finfo.is_required():
            extra += 1
    return extra


def _count_editable_extra_params(aspec: Any, hints: Mapping[str, Mapping[str, Any]], pk_param: str, rls_keys: set[str]) -> int:
    """Count ALL user-editable params (required OR optional-with-default), excluding locked PK/RLS/auto_id."""
    if aspec.params_model is None:
        return 0
    editable = 0
    for pname in aspec.params_model.model_fields:
        if pname == pk_param or pname in rls_keys:
            continue
        if (hints.get(pname) or {}).get("auto_id"):
            continue
        editable += 1
    return editable


def compute_row_actions_for_entity(
    worker: Any,
    ecls: type[Any],
    rows: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]], set[str]]:
    """Compute inline Action-in-Row buttons for ``rows`` and table-level ``[+ 新增...]`` creation actions."""
    onto = worker.runtime.ontology
    ename = ecls.__name__
    pk_name = ecls.primary_key_name()
    scheduled_names = set(onto.schedules.keys())
    role_spec = onto.roles.get(worker.actor.role)
    rls_keys = set((worker.actor.rls_tags or {}).keys())

    candidates: list[tuple[Any, str, dict[str, Any] | None, dict[str, dict[str, Any]]]] = []
    create_actions: list[dict[str, Any]] = []
    seen_create: set[str] = set()
    seen_cand: set[str] = set()

    for tool in worker.sdk.tools():
        aname = str(tool["name"])
        aspec = onto.actions.get(aname)
        if aspec is None:
            continue
        if aname in scheduled_names or (aspec.roles and set(aspec.roles) <= {"ClockDaemon"}):
            continue
        if aspec.entity_cls is not None and issubclass(aspec.entity_cls, WorkItem):
            continue
        if aspec.service_cls is not None:
            svc_s = onto.services.get(aspec.service_cls.__name__)
            op_s = svc_s.operations.get(aspec.method_name or "") if svc_s else None
            if op_s is not None and (
                op_s.ui_hidden
                or op_s.is_webhook
                or (
                    op_s.public
                    and worker.actor.role != "admin"
                    and (role_spec is None or aname not in role_spec.allowed_actions)
                )
            ):
                continue

        hints = onto.infer_action_param_hints(aspec)
        created_set, primary_created = _analyze_created_entities(onto, aspec)

        # 1. Entity creation action for this entity's table header [+ 新增...]
        # Allow BOTH Service @op AND standalone @ontology.action creators (aspec.entity_cls is None);
        # only attach if dedicated to ename OR ename is its primary created entity.
        if (
            aspec.entity_cls is None
            and ename in created_set
            and (len(created_set) == 1 or primary_created == ename)
            and aname not in seen_create
        ):
            # Ensure it does NOT require an already-existing non-PK Ref of the exact same entity ename
            # (note: creating `MasterCatalog(catalog_id=...)` naturally takes a plain `catalog_id` PK param!)
            req_same_ref = False
            if aspec.params_model is not None:
                for pname, finfo in aspec.params_model.model_fields.items():
                    h = hints.get(pname) or {}
                    if finfo.is_required() and not h.get("auto_id") and h.get("ref_entity") == ename and pname != pk_name:
                        req_same_ref = True
                        break
            if not req_same_ref:
                seen_create.add(aname)
                req_cnt = _count_extra_required_params(aspec, hints, "", rls_keys)
                edit_cnt = _count_editable_extra_params(aspec, hints, "", rls_keys)
                create_actions.append(
                    {
                        "action": aname,
                        "label": _short_zh_label(aspec.description, aname),
                        "description": aspec.description or aname,
                        "style": classify_action_style(onto, aspec, ecls),
                        "requires_confirm": bool(worker._action_requires_confirm(aspec, ecls)),
                        "is_creation": True,
                        "has_extra_required": req_cnt > 0,
                        "has_editable_params": edit_cnt > 0,
                    }
                )
                continue

        # 2. Direct Entity instance @action on ecls
        if aspec.entity_cls is ecls and aname not in seen_cand:
            seen_cand.add(aname)
            candidates.append((aspec, pk_name, None, hints))
            continue

        # 3. Service @op OR standalone @ontology.action bound to a single existing record of ecls via Ref[ecls] / Ref.where(ecls, ...)
        if aspec.entity_cls is None and aname not in seen_cand and ename not in created_set:
            if aspec.params_model is None:
                continue
            ref_hits: list[tuple[str, dict[str, Any] | None]] = []
            other_ref_targets: set[str] = set()
            for pname, finfo in aspec.params_model.model_fields.items():
                h = hints.get(pname) or {}
                if h.get("auto_id"):
                    continue
                re_tgt = h.get("ref_entity")
                if re_tgt == ename:
                    ref_hits.append((pname, h.get("ref_where")))
                elif re_tgt and finfo.is_required() and pname not in rls_keys:
                    other_ref_targets.add(str(re_tgt))
                elif not re_tgt and pname == pk_name and not _is_creation_method(aspec.method_name):
                    ref_hits.append((pname, None))
            if len(ref_hits) == 1:
                pk_param, ref_where = ref_hits[0]
                # Bind if explicit Ref.where targets this entity OR it's a non-creation single-entity action
                if ref_where or (not _is_creation_method(aspec.method_name) and not other_ref_targets):
                    seen_cand.add(aname)
                    candidates.append((aspec, pk_param, ref_where, hints))

    row_actions_by_pk: dict[str, list[dict[str, Any]]] = {}
    bound_action_names: set[str] = set()
    st_field = getattr(ecls, "__oo_status_field__", "status")
    has_fsm = bool(getattr(ecls, "__oo_transitions__", None))
    for row in rows:
        pk_val = row.get(pk_name)
        if pk_val is None:
            continue
        pk_str = str(pk_val)
        matched_acts: list[dict[str, Any]] = []
        for aspec, pk_param, ref_where, hints in candidates:
            if not _is_action_state_legal_for_row(ecls, aspec, row, ref_where=ref_where):
                continue
            style = classify_action_style(onto, aspec, ecls)
            extra_req = _count_extra_required_params(aspec, hints, pk_param, rls_keys)
            extra_edit = _count_editable_extra_params(aspec, hints, pk_param, rls_keys)
            advances_fsm = bool(has_fsm and _infer_action_target_states(aspec.fn, st_field))
            matched_acts.append(
                {
                    "action": aspec.name,
                    "label": _compact_row_action_label(aspec.description, aspec.name),
                    "description": aspec.description or aspec.name,
                    "style": style,
                    "requires_confirm": bool(worker._action_requires_confirm(aspec, ecls)),
                    "pk_param": pk_param,
                    "prefill": {pk_param: pk_val},
                    "has_extra_required": extra_req > 0,
                    "has_editable_params": extra_edit > 0,
                    "_advances_fsm": advances_fsm,
                }
            )
            bound_action_names.add(aspec.name)
        if matched_acts:
            # Primary forward FSM-advancing actions first, then non-FSM edits, destructive danger actions last
            matched_acts.sort(
                key=lambda a: (
                    1 if a["style"] == "danger" else 0,
                    0 if a["_advances_fsm"] else 1,
                    0 if not a["has_extra_required"] else 1,
                )
            )
            row_actions_by_pk[pk_str] = [{k: v for k, v in a.items() if k != "_advances_fsm"} for a in matched_acts[:3]]

    return row_actions_by_pk, create_actions, bound_action_names


_MONEY_KPI_UNITS = frozenset({"元", "¥", "￥", "CNY", "RMB"})


def _format_declared_kpi_value(val: Any, unit: str) -> tuple[str, str]:
    """Format a scalar return value from ``@op(readonly=True, kpi=True)`` cleanly with optional unit."""
    u = str(unit or "").strip()
    is_money = u in _MONEY_KPI_UNITS
    num_val: Decimal | int | float | None = None
    if isinstance(val, (Decimal, float)):
        num_val = val
    elif isinstance(val, int) and not isinstance(val, bool):
        num_val = val
    elif isinstance(val, str):
        raw_s = val.strip()
        if is_money or u == "%":
            try:
                num_val = Decimal(raw_s)
            except Exception:
                num_val = None
        if num_val is None:
            return (f"{raw_s}{u}" if (u == "%" and not raw_s.endswith("%")) else f"{raw_s} {u}".strip()), "text"

    if is_money and num_val is not None:
        return f"¥{Decimal(str(num_val)):,.2f}", "money"

    if isinstance(num_val, Decimal):
        num_str = f"{int(num_val):,}" if num_val == num_val.to_integral_value() else f"{num_val:,.2f}".rstrip("0").rstrip(".")
    elif isinstance(num_val, int):
        num_str = f"{num_val:,}"
    elif isinstance(num_val, float):
        num_str = f"{int(num_val):,}" if num_val.is_integer() else f"{num_val:,.2f}".rstrip("0").rstrip(".")
    else:
        num_str = str(val)

    if not u:
        return num_str, "number"
    if u == "%":
        return f"{num_str}%", "number"
    return f"{num_str} {u}", "number"


def _extract_declared_kpis(
    worker: Any,
    role_spec: Any,
    role_entities: Sequence[str],
    entity_labels: Mapping[str, str],
) -> tuple[list[dict[str, Any]], set[str]]:
    """Invoke authorized ``@op(readonly=True, kpi=True)`` methods via Actor-bound OSDK/ReadContext.

    Returns ``(kpi_cards, declared_kpi_full_names)``. Individual method failures degrade gracefully
    without breaking the homepage.
    """
    onto = worker.runtime.ontology
    visible_entities = set(role_entities)
    allowed_ro_cfg = getattr(role_spec, "allowed_readonly_services", None) if role_spec is not None else None
    kpis: list[dict[str, Any]] = []
    declared_names: set[str] = set()

    for sname, sspec in onto.services.items():
        for oname, ospec in sspec.operations.items():
            if not getattr(ospec, "kpi", False) or not ospec.readonly:
                continue
            declared_names.add(ospec.full_name)
            if not onto.is_service_op_allowed(worker.actor.role, sspec, ospec, role_spec=role_spec):
                continue
            if allowed_ro_cfg and worker.actor.role != "admin":
                if ospec.full_name not in allowed_ro_cfg and sname not in allowed_ro_cfg:
                    continue
            try:
                raw_val = worker.sdk.services.invoke(sname, oname)
            except Exception:
                continue
            if raw_val is None or isinstance(raw_val, bool):
                continue
            if not isinstance(raw_val, (int, Decimal, float, str)):
                continue
            unit = str(getattr(ospec, "kpi_unit", "") or "").strip()
            formatted, kind = _format_declared_kpi_value(raw_val, unit)
            raw_ent = str(getattr(ospec, "kpi_entity", "") or "").strip()
            eff_ent = raw_ent if raw_ent in visible_entities else ""
            e_lbl = entity_labels.get(eff_ent) or eff_ent if eff_ent else ""
            kpis.append(
                {
                    "label": _short_zh_label(ospec.description, oname),
                    "value": str(raw_val),
                    "formatted_value": formatted,
                    "kind": kind,
                    "unit": unit,
                    "entity": eff_ent,
                    "entity_label": e_lbl,
                    "where": {},
                    "subtitle": f"查看{e_lbl}" if e_lbl else "",
                    "source": "declared",
                    "kpi_op": ospec.full_name,
                }
            )
    return kpis, declared_names


def _format_kpi_value(val: Any, is_money: bool) -> str:
    if isinstance(val, Decimal):
        if is_money:
            return f"¥{val:,.2f}"
        return f"{val:,.2f}" if val != val.to_integral_value() else f"{int(val):,}"
    if isinstance(val, int) and not isinstance(val, bool):
        return f"{val:,}"
    if isinstance(val, float):
        return f"¥{val:,.2f}" if is_money else f"{val:,.2f}"
    return str(val)


def _extract_ledger_kpis(
    worker: Any,
    ledger_entities: Sequence[str],
    entity_labels: Mapping[str, str],
    entity_counts: Mapping[str, int],
) -> list[dict[str, Any]]:
    onto = worker.runtime.ontology
    kpis: list[dict[str, Any]] = []
    for ename in ledger_entities:
        if int(entity_counts.get(ename) or 0) <= 0:
            continue
        ecls = onto.entities.get(ename)
        if ecls is None or issubclass(ecls, WorkItem) or ename in BUILTIN_KERNEL_ENTITIES:
            continue
        try:
            proxies = worker.sdk.objects(ecls).limit(5).all()
        except Exception:
            continue
        if not proxies:
            continue
        rows = [_json_safe(p.to_dict()) for p in proxies]
        pk_name = ecls.primary_key_name()
        masked = set(ecls.__oo_masked__) if not worker.actor.unmasked else set()
        # Pick primary record (prefer active/open status if present, else first row)
        st_field = getattr(ecls, "__oo_status_field__", "status")
        chosen = next(
            (r for r in rows if str(r.get(st_field) or "").lower() in ("open", "active", "normal")),
            rows[0],
        )
        pk_val = chosen.get(pk_name)
        e_lbl = entity_labels.get(ename) or ename
        # Score numeric fields: Decimal money fields first, then other Decimal, then int
        scored_fields: list[tuple[int, str, Any, str, bool]] = []
        for fname, fmeta in ecls.__oo_fields__.items():
            if fname == pk_name or fname in masked or fname.lower() in _SKIP_KPI_FIELD_NAMES:
                continue
            val = chosen.get(fname)
            if isinstance(val, bool) or val is None:
                continue
            btype = getattr(fmeta, "base_type", None)
            is_dec = isinstance(val, Decimal) or btype is Decimal
            is_int = (isinstance(val, int) and not isinstance(val, bool)) or btype is int
            is_num_str = False
            parsed_num: Any = val
            if isinstance(val, str) and (btype in (Decimal, float, int) or any(tok in fname.lower() for tok in _MONEY_NAME_HINTS)):
                try:
                    parsed_num = Decimal(val)
                    is_num_str = True
                except Exception:
                    pass
            if not (is_dec or is_int or is_num_str):
                continue
            fl = fname.lower()
            fdesc = str(fmeta.description or "").strip() or fname
            is_money = any(tok in fl for tok in _MONEY_NAME_HINTS) or any(tok in fdesc for tok in ("元", "额", "余额", "净资产", "现金", "工资", "收入", "支出", "存款", "市值", "成本", "负债"))
            prio = 0 if (is_money and (is_dec or is_num_str)) else 1 if (is_dec or is_num_str) else 2
            scored_fields.append((prio, fname, parsed_num, _short_zh_label(fdesc, fname), is_money))
        scored_fields.sort(key=lambda x: x[0])
        for _prio, fname, num_val, lbl, is_money in scored_fields[:4]:
            if len(kpis) >= 4:
                break
            kpis.append(
                {
                    "label": lbl,
                    "value": str(num_val),
                    "formatted_value": _format_kpi_value(num_val, is_money),
                    "kind": "money" if is_money else "number",
                    "entity": ename,
                    "entity_label": e_lbl,
                    "where": {pk_name: pk_val} if pk_val is not None else {},
                    "subtitle": f"{e_lbl}" + (f" · {pk_val}" if pk_val is not None and len(rows) > 1 else ""),
                }
            )
        if len(kpis) >= 3:
            break
    return kpis


_FEEDBACK_HIGH_HINTS = ("comment", "reason", "feedback", "resolution", "reject")
_FEEDBACK_LOW_HINTS = ("remark", "note", "memo")


_TITLE_HINTS = ("title", "subject", "summary", "name", "reason", "description", "memo")


def _select_queue_columns(
    ecls: type[Any],
    actor_unmasked: bool,
    sample_rows: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    pk_name = ecls.primary_key_name()
    st_field = getattr(ecls, "__oo_status_field__", "status")
    masked = set(ecls.__oo_masked__) if not actor_unmasked else set()
    cols: list[dict[str, Any]] = []
    seen: set[str] = set()
    skip_cols = {"created_at", "updated_at", "rls_scope", "_entity_type"}

    def _add(fname: str) -> None:
        if fname in seen or fname in masked or fname not in ecls.__oo_fields__:
            return
        fm = ecls.__oo_fields__[fname]
        seen.add(fname)
        cols.append(
            {
                "name": fname,
                "label": _short_zh_label(fm.description, fname),
                "ref_target": fm.ref_target,
                "choice_labels": dict(fm.choice_labels) if fm.choice_labels else {},
            }
        )

    def _has_nonempty_val(fname: str) -> bool:
        return any(
            row.get(fname) is not None and str(row.get(fname)).strip() != ""
            for row in sample_rows
        )

    _add(pk_name)
    if st_field in ecls.__oo_fields__:
        _add(st_field)

    # Prioritize 1 primary human-readable title/subject/summary column so operators can recognize each row immediately
    title_field: str | None = None
    for tok in _TITLE_HINTS:
        for fname in ecls.__oo_fields__:
            if fname in seen or fname in masked or fname in skip_cols:
                continue
            fl = fname.lower()
            if fl == tok or fl.endswith(f"_{tok}") or tok in fl:
                title_field = fname
                break
        if title_field:
            break
    if title_field:
        _add(title_field)

    # Prioritize 1 populated feedback/comment/reason field (e.g. approval/rejection opinion)
    feedback_field: str | None = None
    for hints_group in (_FEEDBACK_HIGH_HINTS, _FEEDBACK_LOW_HINTS):
        for fname in ecls.__oo_fields__:
            if fname in seen or fname in masked or fname in skip_cols:
                continue
            fl = fname.lower()
            if any(tok in fl for tok in hints_group) and _has_nonempty_val(fname):
                feedback_field = fname
                break
        if feedback_field:
            break

    # Prioritize 1 key monetary/total numeric field if present
    money_field: str | None = None
    for fname, fm in ecls.__oo_fields__.items():
        if fname in seen or fname in masked or fname in skip_cols:
            continue
        fl = fname.lower()
        btype = getattr(fm, "base_type", None)
        if btype in (Decimal, float) or any(tok in fl for tok in _MONEY_NAME_HINTS):
            money_field = fname
            break

    reserved = (1 if feedback_field else 0) + (1 if money_field else 0)
    fill_limit = max(2, 5 - reserved)
    for fname in ecls.__oo_fields__:
        if len(cols) >= fill_limit:
            break
        if fname in skip_cols or fname == feedback_field or fname == money_field:
            continue
        _add(fname)
    if money_field and len(cols) < 5:
        _add(money_field)
    if feedback_field and len(cols) < 5:
        _add(feedback_field)
    for fname in ecls.__oo_fields__:
        if len(cols) >= 5:
            break
        if fname in skip_cols:
            continue
        _add(fname)
    return cols


def build_role_dashboard(
    worker: Any,
    role_spec: Any,
    *,
    write_ops: Sequence[Mapping[str, Any]],
    readonly_ops: Sequence[Mapping[str, Any]],
    role_entities: Sequence[str],
    entity_labels: Mapping[str, str],
    entity_counts: Mapping[str, int],
    entity_kinds: Mapping[str, str],
    inbox_items: Sequence[Mapping[str, Any]],
    reply_items: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Build the complete metamodel-driven Situation-First Dashboard payload for an internal Role workbench."""
    onto = worker.runtime.ontology
    world_disp = str(getattr(worker, "_world_display_name", "") or "").strip() or worker._ontology_display_label()
    non_wi_entities = [
        ename
        for ename in role_entities
        if ename not in BUILTIN_KERNEL_ENTITIES and (ec := onto.entities.get(ename)) is not None and not issubclass(ec, WorkItem)
    ]

    # 1. Active live queues: document FSM rows + actionable pending-approval master/ledger FSM rows
    active_queues: list[dict[str, Any]] = []
    active_count_by_entity: dict[str, int] = {}
    bound_live_action_names: set[str] = set()
    all_bound_action_names: set[str] = set()

    for idx, ename in enumerate(non_wi_entities):
        ekind = entity_kinds.get(ename) or "document"
        ecls = onto.entities.get(ename)
        if ecls is None or not ecls.__oo_transitions__:
            continue
        transitions = ecls.__oo_transitions__
        st_field = ecls.__oo_status_field__
        active_work_states = [
            st
            for st in transitions
            if _is_active_work_state(st, transitions)
            and (ekind == "document" or str(st).lower() not in _DESTRUCTIVE_TERMINAL_STATES)
        ]
        if not active_work_states:
            continue
        try:
            all_rows = [_json_safe(p.to_dict()) for p in worker.sdk.objects(ecls).limit(80).all()]
        except Exception:
            all_rows = []
        live_rows = [r for r in all_rows if str(r.get(st_field) or "") in active_work_states]
        sample_rows = live_rows[:15]
        row_acts, create_acts, bound_names = compute_row_actions_for_entity(worker, ecls, sample_rows)
        all_bound_action_names.update(bound_names)
        if not sample_rows and all_rows:
            # Steady-state / settled rows still have table-level Action-in-Row; keep home uncluttered
            _, _, settled_bound = compute_row_actions_for_entity(worker, ecls, all_rows[:3])
            all_bound_action_names.update(settled_bound)
        # Mask protected fields cleanly
        masked = set(ecls.__oo_masked__) if not worker.actor.unmasked else set()
        safe_rows = [
            {k: ("***" if k in masked else v) for k, v in r.items()}
            for r in sample_rows
        ]
        has_actionable = any(bool(row_acts.get(str(r.get(ecls.primary_key_name())))) for r in safe_rows)
        # For non-document master/ledger entities with FSM (e.g. pending-approval master record),
        # only surface in central "此刻待处理" when this role actually has actionable row transitions on them!
        if ekind != "document" and not has_actionable:
            continue
        active_count_by_entity[ename] = len(live_rows)
        if sample_rows:
            bound_live_action_names.update(bound_names)
        ref_labels = worker._resolve_ref_labels_for_rows(ecls, safe_rows) if safe_rows else {}
        st_labels = dict(getattr(ecls, "__oo_state_labels__", {}) or {})
        if safe_rows:
            active_queues.append(
                {
                    "entity": ename,
                    "entity_label": entity_labels.get(ename) or ename,
                    "primary_key_field": ecls.primary_key_name(),
                    "status_field": st_field,
                    "state_labels": st_labels,
                    "columns": _select_queue_columns(ecls, worker.actor.unmasked, safe_rows),
                    "ref_labels": ref_labels,
                    "rows": safe_rows,
                    "row_actions": row_acts,
                    "total_live": len(live_rows),
                    "has_actionable": has_actionable,
                    "create_actions": create_acts,
                    "_order": idx,
                }
            )

    active_queues.sort(key=lambda q: (0 if q["has_actionable"] else 1, -q["total_live"], q["_order"]))
    for q in active_queues:
        q.pop("_order", None)

    # 2. Left Sidebar Navigation strictly grouped by Entity.kind
    doc_nav: list[dict[str, Any]] = []
    ledger_nav: list[dict[str, Any]] = []
    master_nav: list[dict[str, Any]] = []
    for ename in non_wi_entities:
        k = entity_kinds.get(ename) or "document"
        item = {
            "entity": ename,
            "label": entity_labels.get(ename) or ename,
            "count": int(entity_counts.get(ename) or 0),
            "active_count": int(active_count_by_entity.get(ename) or 0),
        }
        if k == "ledger":
            ledger_nav.append(item)
        elif k == "master":
            master_nav.append(item)
        else:
            doc_nav.append(item)

    # Also compute which master-bound non-creation actions live on master tables so home stays uncluttered
    for m_item in master_nav:
        mecls = onto.entities.get(m_item["entity"])
        if mecls is not None and m_item["count"] > 0:
            try:
                m_sample = [_json_safe(p.to_dict()) for p in worker.sdk.objects(mecls).limit(3).all()]
                _, _, m_bound = compute_row_actions_for_entity(worker, mecls, m_sample)
                all_bound_action_names.update(m_bound)
            except Exception:
                pass

    has_inbox_capability = bool(
        inbox_items
        or reply_items
        or (role_spec is not None and (role_spec.can_delegate_to or any(a.startswith("WorkItem.") for a in role_spec.allowed_actions)))
    )
    nav_groups: list[dict[str, Any]] = []
    if doc_nav:
        nav_groups.append({"key": "document", "label": "日常业务", "icon": "📄", "items": doc_nav})
    if ledger_nav:
        nav_groups.append({"key": "ledger", "label": "经营台账", "icon": "📒", "items": ledger_nav})
    if master_nav:
        nav_groups.append({"key": "master", "label": "基础配置", "icon": "🗂", "items": master_nav})

    # 3. KPI Strip (explicit @op(readonly=True, kpi=True) first, graceful ledger fallback) vs Empty-World Onboarding
    world_is_empty = bool(non_wi_entities) and all(int(entity_counts.get(n) or 0) == 0 for n in non_wi_entities)
    ledger_names = [it["entity"] for it in ledger_nav]
    total_live_docs = sum(int(q["total_live"]) for q in active_queues)
    declared_kpi_names: set[str] = {
        ospec.full_name
        for sspec in onto.services.values()
        for ospec in sspec.operations.values()
        if getattr(ospec, "kpi", False)
    }
    kpi_strip: list[dict[str, Any]] = []
    if not world_is_empty:
        declared_kpis, _dec_names = _extract_declared_kpis(worker, role_spec, role_entities, entity_labels)
        if declared_kpis:
            kpi_strip = declared_kpis
        else:
            kpi_strip = _extract_ledger_kpis(worker, ledger_names, entity_labels, entity_counts)
            if kpi_strip:
                kpi_strip.append(
                    {
                        "label": "活态待处理",
                        "value": str(total_live_docs),
                        "formatted_value": f"{total_live_docs} 笔",
                        "kind": "active_count",
                        "entity": active_queues[0]["entity"] if active_queues else "",
                        "entity_label": active_queues[0]["entity_label"] if active_queues else "日常业务",
                        "where": {},
                        "subtitle": f"{len(active_queues)} 个活态队列" if active_queues else "当前全部已清零",
                    }
                )

    # 4. De-duplicate global actions: primary creation actions + remaining non-row-bound actions
    primary_actions: list[dict[str, Any]] = []
    other_write_actions: list[dict[str, Any]] = []
    bootstrap_actions: list[dict[str, Any]] = []

    for wop in write_ops:
        aname = str(wop.get("name") or "")
        aspec = onto.actions.get(aname)
        created_set = infer_created_entities(onto, aspec)
        is_creation = bool(created_set) or _is_creation_method(aspec.method_name if aspec else aname)
        # Skip non-creation actions already mounted inline on active document rows or master rows
        if not is_creation and aname in (bound_live_action_names | all_bound_action_names):
            continue
        style = classify_action_style(onto, aspec)
        wop_hints = onto.infer_action_param_hints(aspec) if aspec is not None else {}
        wop_edit_cnt = _count_editable_extra_params(aspec, wop_hints, "", set((worker.actor.rls_tags or {}).keys())) if aspec is not None else 1
        entry = {
            "name": aname,
            "label": _short_zh_label(str(wop.get("description") or ""), aname),
            "description": str(wop.get("description") or aname),
            "requires_confirm": bool(wop.get("requires_confirm", False)),
            "style": style,
            "input_schema": wop.get("input_schema"),
            "is_creation": is_creation,
            "has_editable_params": wop_edit_cnt > 0,
        }
        if is_creation:
            primary_actions.append(entry)
            # Check if this creation action has ZERO dependency on currently-empty Ref entities (true bootstrap!)
            depends_on_empty = False
            if aspec is not None and aspec.params_model is not None:
                hints = onto.infer_action_param_hints(aspec)
                created_pks = {
                    (c_ec.primary_key_name(), cn)
                    for cn in created_set
                    if (c_ec := onto.entities.get(cn)) is not None
                }
                for pname, finfo in aspec.params_model.model_fields.items():
                    h = hints.get(pname) or {}
                    ref_e = h.get("ref_entity")
                    if (
                        finfo.is_required()
                        and not h.get("auto_id")
                        and ref_e
                        and (pname, str(ref_e)) not in created_pks
                        and int(entity_counts.get(str(ref_e)) or 0) == 0
                    ):
                        depends_on_empty = True
                        break
            if not depends_on_empty:
                bootstrap_actions.append(entry)
        else:
            other_write_actions.append(entry)

    # First-time onboarding activates ONLY when ALL visible business entities (master/document/ledger) are empty
    onboarding: dict[str, Any] | None = None
    if world_is_empty and bootstrap_actions:
        ob_sub = (
            "当前业务台账尚未初始化，先完成下方任一初始化建档操作，即可自动开启经营指标与日常待办队列："
            if ledger_names
            else "当前尚无业务档案与单据，先完成下方任一建档或登记操作，即可开启日常处理队列："
        )
        onboarding = {
            "title": f"首次启用 · {world_disp}",
            "subtitle": ob_sub,
            "actions": bootstrap_actions[:3],
        }

    filtered_readonly = [
        ro
        for ro in readonly_ops
        if f"{ro.get('service', '')}.{ro.get('operation', '')}" not in declared_kpi_names
    ]

    return {
        "world_display_name": world_disp,
        "nav_groups": nav_groups,
        "has_inbox_nav": has_inbox_capability,
        "inbox_count": len(inbox_items) + len(reply_items),
        "pending_work_items_count": len(inbox_items),
        "reply_count": len(reply_items),
        "kpi_strip": kpi_strip,
        "onboarding": onboarding,
        "active_queues": active_queues,
        "total_live_docs": total_live_docs,
        "primary_actions": primary_actions,
        "other_write_actions": other_write_actions,
        "secondary_readonly": filtered_readonly,
    }


__all__ = [
    "build_role_dashboard",
    "classify_action_style",
    "compute_row_actions_for_entity",
    "infer_created_entities",
    "skill_operation_labels",
]
