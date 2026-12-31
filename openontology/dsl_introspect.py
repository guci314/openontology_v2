"""Pure-PIM static AST, FSM, parameter-hint, and human overview introspection (Layer A · DSL).

Strictly pure Python (stdlib + Pydantic annotations only): ZERO database, network, IO, or
runtime imports (enforced by Gate 1 & Gate 2).
"""

from __future__ import annotations

import ast
import inspect
import textwrap
from typing import TYPE_CHECKING, Any, Callable, Mapping, Sequence

if TYPE_CHECKING:
    from .dsl import ActionSpec, Entity, Ontology


def resolve_ast_str(node: ast.AST, fn_globals: Mapping[str, Any]) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        val = fn_globals.get(node.id)
        if isinstance(val, str):
            return val
    return None


def resolve_ast_str_seq(node: ast.AST, fn_globals: Mapping[str, Any]) -> list[str]:
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        out: list[str] = []
        for elt in node.elts:
            s = resolve_ast_str(elt, fn_globals)
            if s is not None:
                out.append(s)
        return out
    if isinstance(node, ast.Name):
        val = fn_globals.get(node.id)
        if isinstance(val, (tuple, list, set, frozenset)) and all(isinstance(x, str) for x in val):
            return list(val)
    return []


def extract_workitem_dispatches(onto: "Ontology", fn: Callable[..., Any] | None) -> list[tuple[str, str]]:
    """Statically extract ``WorkItem`` (and subclass) dispatches via AST, resolving module constants."""
    if fn is None:
        return []
    try:
        src = textwrap.dedent(inspect.getsource(fn))
        tree = ast.parse(src)
    except (OSError, TypeError, SyntaxError, IndentationError):
        return []
    wi_names = onto._workitem_class_names()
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
                target_val = resolve_ast_str(kw.value, fn_globals)
            elif kw.arg == "operation":
                op_val = resolve_ast_str(kw.value, fn_globals) or ""
        if target_val:
            pair = (target_val, op_val)
            if pair not in seen:
                seen.add(pair)
                found.append(pair)
    return found


def extract_service_outbox_dispatches(onto: "Ontology", fn: Callable[..., Any] | None) -> list[tuple[str, str]]:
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
            if isinstance(arg0, ast.Name) and arg0.id in onto.service_interfaces:
                target_val = arg0.id
            else:
                target_val = resolve_ast_str(arg0, fn_globals)
        if len(node.args) >= 2:
            op_val = resolve_ast_str(node.args[1], fn_globals) or ""
        for kw in node.keywords:
            if kw.arg == "target":
                if isinstance(kw.value, ast.Name) and kw.value.id in onto.service_interfaces:
                    target_val = kw.value.id
                else:
                    target_val = resolve_ast_str(kw.value, fn_globals)
            elif kw.arg == "operation":
                op_val = resolve_ast_str(kw.value, fn_globals) or ""
        if target_val:
            pair = (target_val, op_val)
            if pair not in seen:
                seen.add(pair)
                found.append(pair)
    return found


def extract_entity_action_fsm(
    ecls: type["Entity"],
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
                    val = resolve_ast_str(node.value, fn_globals)
                    if val is not None:
                        to_state = val
        elif isinstance(node, ast.If) and isinstance(node.test, ast.Compare):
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
                    s = resolve_ast_str(comp, fn_globals)
                    if s and s not in guarded:
                        guarded.append(s)
                elif isinstance(op_node, ast.NotIn):
                    for s in resolve_ast_str_seq(comp, fn_globals):
                        if s not in guarded:
                            guarded.append(s)

    from_states: list[str] = list(guarded)
    trans = ecls.__oo_transitions__
    if to_state and not from_states and trans:
        from_states = [src_st for src_st, dsts in trans.items() if to_state in dsts]
    return from_states, to_state, guarded


def extract_action_semantics(
    onto: "Ontology",
    aspec: "ActionSpec",
    domain_entities: Mapping[str, type["Entity"]],
) -> dict[str, Any]:
    """Extract deterministic creates / requires / state_requires / FSM transitions / in-place updates via AST."""
    wi_names = onto._workitem_class_names()
    non_wi_entities = {k: v for k, v in domain_entities.items() if k not in wi_names}
    creates: list[tuple[str, str | None]] = []
    requires: list[str] = []
    state_requires: list[tuple[str, list[str]]] = []
    transitions: list[tuple[str, list[str], str]] = []
    updates: list[tuple[str, list[str]]] = []

    def _add_state_req(ent_name: str, states: Sequence[str]) -> None:
        clean = [str(s) for s in states if s]
        if not clean:
            return
        for idx, (en, existing) in enumerate(state_requires):
            if en == ent_name:
                merged = list(existing)
                for st in clean:
                    if st not in merged:
                        merged.append(st)
                state_requires[idx] = (en, merged)
                return
        state_requires.append((ent_name, clean))

    if aspec.params_model is not None:
        for finfo in aspec.params_model.model_fields.values():
            for meta in getattr(finfo, "metadata", ()) or ():
                tgt = getattr(meta, "target", None)
                where_pairs = getattr(meta, "where", None) or ()
                if tgt is None or not where_pairs:
                    continue
                tname = tgt.__name__ if isinstance(tgt, type) else str(tgt)
                ecls_t = non_wi_entities.get(tname)
                if ecls_t is None or not ecls_t.__oo_transitions__:
                    continue
                st_col = ecls_t.__oo_status_field__
                for wk, wv in where_pairs:
                    if wk == st_col and isinstance(wv, str) and wv:
                        _add_state_req(tname, [wv])

    fn = aspec.fn
    if fn is None:
        return {
            "creates": creates,
            "requires": requires,
            "state_requires": state_requires,
            "transitions": transitions,
            "updates": updates,
        }

    if aspec.entity_cls is not None and aspec.entity_cls.__name__ in non_wi_entities:
        ename = aspec.entity_cls.__name__
        from_st, to_st, guarded = extract_entity_action_fsm(aspec.entity_cls, fn)
        if to_st is not None:
            transitions.append((ename, from_st, to_st))
        else:
            updates.append((ename, guarded))

    try:
        src = textwrap.dedent(inspect.getsource(fn))
        tree = ast.parse(src)
    except (OSError, TypeError, SyntaxError, IndentationError):
        return {
            "creates": creates,
            "requires": requires,
            "state_requires": state_requires,
            "transitions": transitions,
            "updates": updates,
        }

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
                init_st = resolve_ast_str(kw.value, fn_globals)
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

    guarded_by_var: dict[str, list[str]] = {}
    assigned_by_var: dict[str, list[str]] = {}
    def _iter_guard_compares(test_node: ast.AST) -> list[ast.Compare]:
        if isinstance(test_node, ast.Compare):
            return [test_node]
        if isinstance(test_node, ast.BoolOp) and isinstance(test_node.op, ast.Or):
            comps: list[ast.Compare] = []
            for v in test_node.values:
                if isinstance(v, ast.Compare):
                    comps.append(v)
            return comps
        return []

    for node in ast.walk(tree):
        if isinstance(node, ast.If) and any(isinstance(st, ast.Raise) for st in node.body):
            for cmp_node in _iter_guard_compares(node.test):
                left = cmp_node.left
                if (
                    isinstance(left, ast.Attribute)
                    and isinstance(left.value, ast.Name)
                    and left.value.id in var_types
                    and len(cmp_node.ops) == 1
                    and len(cmp_node.comparators) == 1
                ):
                    vname = left.value.id
                    ename = var_types[vname]
                    ecls_v = non_wi_entities.get(ename)
                    if ecls_v is not None and left.attr == ecls_v.__oo_status_field__:
                        op_node = cmp_node.ops[0]
                        comp = cmp_node.comparators[0]
                        vals: list[str] = []
                        if isinstance(op_node, ast.NotEq):
                            sv = resolve_ast_str(comp, fn_globals)
                            if sv:
                                vals.append(sv)
                        elif isinstance(op_node, ast.NotIn):
                            if isinstance(comp, (ast.Tuple, ast.List, ast.Set)):
                                for elt in comp.elts:
                                    sv = resolve_ast_str(elt, fn_globals)
                                    if sv:
                                        vals.append(sv)
                            elif isinstance(comp, ast.Name) and comp.id in fn_globals:
                                gv = fn_globals[comp.id]
                                if isinstance(gv, (tuple, list, set, frozenset)):
                                    vals.extend(str(x) for x in gv if isinstance(x, str))
                        if vals:
                            bucket = guarded_by_var.setdefault(vname, [])
                            for sv in vals:
                                if sv not in bucket:
                                    bucket.append(sv)
        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                if (
                    isinstance(tgt, ast.Attribute)
                    and isinstance(tgt.value, ast.Name)
                    and tgt.value.id in var_types
                ):
                    vname = tgt.value.id
                    ename = var_types[vname]
                    ecls_v = non_wi_entities.get(ename)
                    if ecls_v is not None and ecls_v.__oo_transitions__ and tgt.attr == ecls_v.__oo_status_field__:
                        sv = resolve_ast_str(node.value, fn_globals)
                        if sv:
                            bucket = assigned_by_var.setdefault(vname, [])
                            if sv not in bucket:
                                bucket.append(sv)

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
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

        if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
            var_name = node.func.value.id
            ent_name = var_types.get(var_name)
            if ent_name:
                ent_action_key = f"{ent_name}.{node.func.attr}"
                ent_aspec = onto.actions.get(ent_action_key)
                if ent_aspec is not None and ent_aspec.entity_cls is not None:
                    from_st, to_st, _ = extract_entity_action_fsm(ent_aspec.entity_cls, ent_aspec.fn)
                    if to_st is not None:
                        tr = (ent_name, from_st, to_st)
                        if tr not in transitions:
                            transitions.append(tr)

    created_entities = {c for c, _ in creates}
    for vname, to_states in assigned_by_var.items():
        ent_name = var_types.get(vname)
        if not ent_name or ent_name in created_entities:
            continue
        ecls_v = non_wi_entities.get(ent_name)
        if ecls_v is None or not ecls_v.__oo_transitions__:
            continue
        from_sts = list(guarded_by_var.get(vname, ()))
        for to_st in to_states:
            tr = (ent_name, from_sts, to_st)
            if tr not in transitions:
                transitions.append(tr)
    for vname, g_states in guarded_by_var.items():
        ent_name = var_types.get(vname)
        if not ent_name or ent_name in created_entities:
            continue
        ecls_v = non_wi_entities.get(ent_name)
        if ecls_v is not None and ecls_v.__oo_transitions__:
            _add_state_req(ent_name, g_states)

    return {
        "creates": creates,
        "requires": requires,
        "state_requires": state_requires,
        "transitions": transitions,
        "updates": updates,
    }


def infer_invariant_choices(onto: "Ontology") -> dict[str, tuple[str, ...]]:
    """Statically detect closed string domains from ``@invariant`` checks."""
    inferred: dict[str, tuple[str, ...]] = {}
    for ispec in onto.invariants.values():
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
                vals = resolve_ast_str_seq(node.test.comparators[0], fn_globals)
                if vals and attr_name not in inferred:
                    inferred[attr_name] = tuple(vals)
    return inferred


def infer_action_inline_choices(fn: Callable[..., Any] | None) -> dict[str, tuple[str, ...]]:
    """Statically detect closed string domains checked inside an @action body."""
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
                vals = resolve_ast_str_seq(node.test.comparators[0], fn_globals)
                if vals and target_param not in inferred:
                    inferred[target_param] = tuple(vals)
    return inferred


def infer_action_param_hints(
    onto: "Ontology",
    aspec: "ActionSpec",
    *,
    entity_base: type[Any],
    work_item_base: type[Any],
    find_ref_meta: Callable[[Any], Any],
    default_id_prefix: Callable[[str, str], str],
) -> dict[str, dict[str, Any]]:
    """M2 static parameter metadata for forms/clients: Ref dropdowns, auto-generated PKs, choices, labels, advanced flags."""
    from .dsl import BUILTIN_COORDINATION_ENTITIES

    domain_entities = {k: v for k, v in onto.entities.items() if k not in BUILTIN_COORDINATION_ENTITIES}
    semantics = extract_action_semantics(onto, aspec, domain_entities)
    created_entities = [ename for ename, _ in semantics.get("creates", ())]

    def _root_pk_entity(ecls: type[Any]) -> str:
        pk_name = ecls.primary_key_name()
        root = ecls
        for base in ecls.__mro__[1:]:
            if (
                isinstance(base, type)
                and issubclass(base, entity_base)
                and base is not entity_base
                and base is not work_item_base
                and base.__name__ in domain_entities
                and base.primary_key_name() == pk_name
            ):
                root = base
        return root.__name__

    ref_map: dict[str, set[str]] = {}
    pk_map: dict[str, set[str]] = {}
    field_desc_map: dict[str, str] = {}
    field_choices_map: dict[str, tuple[str, ...]] = {}
    field_choice_labels_map: dict[str, dict[str, str]] = {}
    for ename, ecls in domain_entities.items():
        pk_name = ecls.primary_key_name()
        pk_map.setdefault(pk_name, set()).add(_root_pk_entity(ecls))
        for fname, fmeta in ecls.__oo_fields__.items():
            if fmeta.ref_target and fmeta.ref_target in onto.entities:
                ref_map.setdefault(fname, set()).add(fmeta.ref_target)
            if fmeta.description and fname not in field_desc_map:
                field_desc_map[fname] = fmeta.description
            if fmeta.choices and fname not in field_choices_map:
                field_choices_map[fname] = fmeta.choices
            if fmeta.choice_labels and fname not in field_choice_labels_map:
                field_choice_labels_map[fname] = {str(k): str(v) for k, v in fmeta.choice_labels.items()}

    created_ref_map: dict[str, str] = {}
    for cname in created_entities:
        ccls = domain_entities.get(cname)
        if ccls is None:
            continue
        for fname, fmeta in ccls.__oo_fields__.items():
            if fmeta.ref_target and fmeta.ref_target in onto.entities and fname not in created_ref_map:
                created_ref_map[fname] = fmeta.ref_target

    inv_choices = infer_invariant_choices(onto)
    for fname, vals in inv_choices.items():
        field_choices_map.setdefault(fname, vals)
    action_choices = infer_action_inline_choices(aspec.fn)
    for fname, vals in action_choices.items():
        field_choices_map.setdefault(fname, vals)

    short_name = (aspec.method_name or aspec.name.split(".")[-1]).lower()
    is_creation_action = bool(created_entities) or short_name.startswith(
        ("create_", "open_", "submit_", "issue_", "file_", "new_", "register_")
    )
    is_auto_id_creation = short_name.startswith(("create_", "open_", "submit_", "issue_", "file_", "new_"))

    builtin_param_descs = {
        "work_item_id": "关联协作待办编号（可选，留空自动生成）",
        "sync_work_item_id": "外围系统同步任务编号（可选）",
        "result_payload": "结构化回执数据（可选）",
        "resolution": "处理结论",
        "reason": "原因说明",
        "note": "备注说明",
        "notes": "备注说明",
        "remark": "备注说明",
        "assignee_actor_id": "指定经办人（可选）",
    }

    hints: dict[str, dict[str, Any]] = {}
    for pname, finfo in aspec.params_model.model_fields.items():
        h: dict[str, Any] = {}

        explicit_ref: str | None = None
        explicit_ref_where: dict[str, Any] | None = None
        explicit_price_field: str | None = None
        found_ref_meta = find_ref_meta(finfo)
        if found_ref_meta is not None:
            explicit_ref = (
                found_ref_meta.target.__name__
                if isinstance(found_ref_meta.target, type)
                else str(found_ref_meta.target)
            )
            if found_ref_meta.where:
                explicit_ref_where = dict(found_ref_meta.where)
            if found_ref_meta.price_field is not None:
                explicit_price_field = found_ref_meta.price_field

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
                    prefix = (pk_meta.id_prefix if pk_meta and pk_meta.id_prefix else "") or default_id_prefix(
                        root_cname, pname
                    )
                    auto_id_info = {"entity": root_cname, "pk_field": pname, "prefix": prefix}
                    break

        if auto_id_info is not None:
            h["auto_id"] = auto_id_info
        elif explicit_ref:
            h["ref_entity"] = explicit_ref
            if explicit_ref_where:
                h["ref_where"] = explicit_ref_where
            if explicit_price_field is not None:
                h["price_field"] = explicit_price_field
        elif pname in created_ref_map:
            h["ref_entity"] = created_ref_map[pname]
        elif pname in ref_map and len(ref_map[pname]) == 1:
            h["ref_entity"] = next(iter(ref_map[pname]))
        elif not is_creation_action and pname in pk_map and len(pk_map[pname]) == 1:
            h["ref_entity"] = next(iter(pk_map[pname]))

        if pname in field_choices_map:
            h["choices"] = list(field_choices_map[pname])
        if pname in field_choice_labels_map:
            h["choice_labels"] = dict(field_choice_labels_map[pname])

        if pname in field_desc_map:
            h["description"] = field_desc_map[pname]
        elif pname in builtin_param_descs:
            h["description"] = builtin_param_descs[pname]
        elif pname.endswith("_work_item_id"):
            h["description"] = "关联协作待办编号（可选）"

        if not finfo.is_required() and (
            pname == "work_item_id" or pname.endswith("_work_item_id") or pname == "result_payload"
        ):
            h["advanced"] = True

        if h:
            hints[pname] = h
    return hints


def extract_touched_entities(fn: Callable[..., Any] | None, known_entities: set[str]) -> list[str]:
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


def summarize_fsm_path(transitions: Mapping[str, Sequence[str]]) -> str:
    """Build a concise linear preview of an FSM."""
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
        pick = next((d for d in nexts if "cancel" not in d.lower() and "reject" not in d.lower()), nexts[0])
        path.append(pick)
        visited.add(pick)
        cur = pick
    return " → ".join(path)


def build_overview_brief(onto: "Ontology", *, work_item_base: type[Any]) -> dict[str, Any]:
    """Build a zero-jargon structured overview brief for human consumption."""
    from .dsl import BUILTIN_COORDINATION_ENTITIES

    domain_entities = {k: v for k, v in onto.entities.items() if k not in BUILTIN_COORDINATION_ENTITIES}
    core_entities = {k: v for k, v in domain_entities.items() if not issubclass(v, work_item_base)}
    work_item_entities = {k: v for k, v in domain_entities.items() if issubclass(v, work_item_base)}
    pub_services = [
        {
            "name": sname,
            "description": sspec.description,
            "operations": [
                {"name": oname, "readonly": ospec.readonly, "description": ospec.description}
                for oname, ospec in sspec.operations.items()
            ],
        }
        for sname, sspec in onto.services.items()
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
        for sname, sspec in onto.services.items()
        if not sspec.public
    ]
    pub_roles = [
        {
            "name": rname,
            "description": rspec.description,
            "sops": [s.trigger or s.name for s in rspec.sops],
        }
        for rname, rspec in onto.roles.items()
        if rspec.public
    ]
    priv_roles = [
        {
            "name": rname,
            "description": rspec.description,
            "sops": [s.trigger or s.name for s in rspec.sops],
        }
        for rname, rspec in onto.roles.items()
        if not rspec.public
    ]
    invariants_list = [
        {"name": iname, "code": ispec.code, "description": ispec.description}
        for iname, ispec in onto.invariants.items()
    ]
    ext_services = [
        {
            "name": sname,
            "readonly": bool(sspec.operations) and all(op.readonly for op in sspec.operations.values()),
        }
        for sname, sspec in onto.service_interfaces.items()
    ]
    ext_agents = [
        {"name": aname, "trust": aspec.trust, "protocol": aspec.protocol}
        for aname, aspec in onto.agent_interfaces.items()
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
    headline = f"{onto.name}：" + ("、".join(parts) if parts else "空本体")

    has_fsm = any(bool(ecls.__oo_transitions__) for ecls in domain_entities.values())
    rec_views: list[str] = ["service_boundary"]
    if domain_entities or invariants_list:
        rec_views.append("domain_model")
    rec_views.append("business_process")
    if has_fsm:
        rec_views.append("state_diagrams")

    return {
        "name": onto.name,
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
