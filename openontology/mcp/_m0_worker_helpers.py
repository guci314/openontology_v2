"""Extracted pure AST, formatting, schema-enrichment, and entity-action helpers for M0SessionWorker.

Keeps ``_m0_worker.py`` focused on RPC session orchestration while staying cleanly inside the ``mcp`` layer.
"""

from __future__ import annotations

import ast
import inspect
import json
import os
import re
import textwrap
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Callable, Mapping, Sequence, get_args, get_origin

from pydantic import BaseModel

from ..dsl import WorkItem
from ..runtime.security import redact_masked_data
from ._identity_roster import select_ref_option_price

_DESTRUCTIVE_METHOD_PREFIXES = (
    "cancel",
    "delete",
    "reject",
    "void",
    "revoke",
    "abort",
    "terminate",
    "suspend",
    "blacklist",
    "freeze",
    "retire",
    "decommission",
)
_CREATION_METHOD_PREFIXES = ("create", "submit", "new", "register", "open", "init", "seed")
_REASSIGN_METHOD_PREFIXES = ("reassign", "transfer", "delegate", "handover", "reroute")

_CURRENCY_SYMBOLS = {"CNY": "¥", "RMB": "¥", "USD": "$", "EUR": "€", "HKD": "HK$", "GBP": "£", "JPY": "¥"}


def infer_allowed_guard_states(
    fn: Any,
    status_field: str,
    *,
    target_var: str | None = None,
    entity_name: str | None = None,
) -> set[str] | None:
    """Statically detect guard clauses like ``if self.status != 'draft': raise ...`` on the TARGET entity only."""
    try:
        src = textwrap.dedent(inspect.getsource(fn))
        tree = ast.parse(src)
    except Exception:
        return None
    fn_globals = getattr(fn, "__globals__", {}) or {}
    allowed_vars: set[str] | None = None
    if target_var:
        allowed_vars = {target_var}
    elif entity_name:
        matched_vars: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                call = node.value
                if (
                    isinstance(call.func, ast.Attribute)
                    and call.func.attr in ("require", "get")
                    and call.args
                    and isinstance(call.args[0], ast.Name)
                    and call.args[0].id == entity_name
                ):
                    for t in node.targets:
                        if isinstance(t, ast.Name):
                            matched_vars.add(t.id)
        if not matched_vars:
            return None
        allowed_vars = matched_vars

    allowed: set[str] | None = None
    for node in ast.walk(tree):
        if not (isinstance(node, ast.If) and isinstance(node.test, ast.Compare)):
            continue
        if not any(isinstance(st, ast.Raise) for st in node.body):
            continue
        if len(node.test.ops) != 1 or len(node.test.comparators) != 1:
            continue
        left = node.test.left
        if not (isinstance(left, ast.Attribute) and left.attr == status_field):
            continue
        if allowed_vars is not None:
            if not (isinstance(left.value, ast.Name) and left.value.id in allowed_vars):
                continue
        op_node = node.test.ops[0]
        comp = node.test.comparators[0]
        vals: set[str] = set()
        if isinstance(op_node, ast.NotEq) and isinstance(comp, ast.Constant) and isinstance(comp.value, str):
            vals.add(comp.value)
        elif isinstance(op_node, ast.NotIn):
            if isinstance(comp, (ast.Tuple, ast.List, ast.Set)):
                for elt in comp.elts:
                    if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                        vals.add(elt.value)
            elif isinstance(comp, ast.Name) and comp.id in fn_globals:
                gv = fn_globals[comp.id]
                if isinstance(gv, (tuple, list, set, frozenset)):
                    vals.update(str(x) for x in gv if isinstance(x, str))
        if vals:
            allowed = vals if allowed is None else (allowed & vals)
    return allowed


def infer_action_target_states(fn: Any, status_field: str) -> set[str] | None:
    """Statically infer literal target states assigned to ``self.<status_field>``."""
    try:
        src = textwrap.dedent(inspect.getsource(fn))
        tree = ast.parse(src)
    except Exception:
        return None
    targets: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if (
                    isinstance(t, ast.Attribute)
                    and isinstance(t.value, ast.Name)
                    and t.value.id == "self"
                    and t.attr == status_field
                ):
                    if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                        targets.add(node.value.value)
                    else:
                        return None
    return targets or None


def is_destructive_method(method_name: str | None) -> bool:
    if not method_name:
        return False
    low = method_name.lower()
    return any(low == p or low.startswith(f"{p}_") for p in _DESTRUCTIVE_METHOD_PREFIXES)


def is_creation_method(method_name: str | None) -> bool:
    if not method_name:
        return False
    low = method_name.lower()
    return any(low == p or low.startswith(f"{p}_") for p in _CREATION_METHOD_PREFIXES)


def extract_return_field_labels(return_type: Any, *, _seen: set[int] | None = None) -> dict[str, str]:
    """Recursively extract Chinese field descriptions from Value / list[Value] return annotations."""
    tp = return_type
    if tp is None or tp is Any:
        return {}
    origin = get_origin(tp)
    if origin in (list, tuple, set, Sequence):
        args = get_args(tp)
        tp = args[0] if args else None
    elif origin is not None:
        labels: dict[str, str] = {}
        for arg in get_args(tp):
            labels.update(extract_return_field_labels(arg, _seen=_seen))
        return labels
    if isinstance(tp, type) and issubclass(tp, BaseModel):
        seen = _seen if _seen is not None else set()
        if id(tp) in seen:
            return {}
        seen.add(id(tp))
        labels = {}
        for fname, finfo in tp.model_fields.items():
            desc = (finfo.description or finfo.title or "").strip()
            if desc:
                labels[fname] = desc
            for sub_k, sub_v in extract_return_field_labels(finfo.annotation, _seen=seen).items():
                labels.setdefault(sub_k, sub_v)
        return labels
    return {}


def redact_masked(obj: Any, masked_keys: set[str]) -> Any:
    """Recursively redact any masked field keys inside params/diffs/results."""
    return redact_masked_data(obj, masked_keys=masked_keys)


def format_object_label(
    ecls: type[Any],
    row: Mapping[str, Any],
    common_enum_zh: Mapping[str, str],
) -> str:
    """Build a concise human-readable label for a referenced Entity row (applying choice_labels)."""
    pk_name = ecls.primary_key_name()
    pk_str = str(row.get(pk_name) or "")
    masked = ecls.__oo_masked__
    rls_cols = ecls.__oo_rls__
    skip_names = {
        pk_name,
        "status",
        "rls_scope",
        "org",
        "created_at",
        "updated_at",
        "payload",
        "result_payload",
        "description",
        "reason",
        "cancel_reason",
        "resolution",
        "remark",
        "remarks",
        "note",
        "notes",
        "comment",
        "comments",
        "memo",
    }
    name_hints = ("name", "title", "label", "company", "department", "plan_name", "item_name", "material_name")
    noisy_suffixes = ("_note", "_notes", "_reason", "_remark", "_remarks", "_comment", "_level", "_grade", "_code", "_tag")

    def _is_preferred_name(fn: str) -> bool:
        fl = fn.lower()
        return any(tok in fl for tok in name_hints)

    ordered_fields = sorted(
        ecls.__oo_fields__.items(),
        key=lambda kv: (0 if _is_preferred_name(kv[0]) else 1),
    )
    parts: list[str] = []
    for fname, fmeta in ordered_fields:
        if (
            fname in skip_names
            or fname in masked
            or fname in rls_cols
            or fmeta.ref_target
            or fname.lower().endswith(noisy_suffixes)
        ):
            continue
        val = row.get(fname)
        if val is None or val == "" or isinstance(val, (dict, list, bool, int, float, Decimal, datetime, date)):
            continue
        sval = str(val).strip()
        if not sval or sval == pk_str or re.match(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", sval):
            continue
        ch_lbls = getattr(fmeta, "choice_labels", None) or {}
        if sval in ch_lbls:
            sval = str(ch_lbls[sval])
        elif sval.lower() in ch_lbls:
            sval = str(ch_lbls[sval.lower()])
        else:
            sval = str(common_enum_zh.get(sval, common_enum_zh.get(sval.lower(), sval)))
        if sval in parts:
            continue
        if len(sval) > 24:
            clipped = sval[:22].rstrip("（(【[「『，,、· ")
            sval = f"{clipped}…" if clipped else sval[:24]
        parts.append(sval)
        if len(parts) >= 2:
            break
    if parts and pk_str:
        return f"{' · '.join(parts)} ({pk_str})"
    return pk_str


def resolve_workitem_payload_field_labels(
    payload: Mapping[str, Any] | None,
    *,
    flat_labels: Mapping[str, str],
    all_field_labels_map: Mapping[str, Mapping[str, str]],
    pk_to_entity: Mapping[str, str],
) -> dict[str, str]:
    """Resolve entity-specific Chinese field labels for a WorkItem payload (preventing cross-entity title collision)."""
    if not isinstance(payload, Mapping) or not payload:
        return {}
    out: dict[str, str] = {}
    matched_entities: list[str] = []
    for key in payload.keys():
        ent = pk_to_entity.get(str(key))
        if ent and ent not in matched_entities:
            matched_entities.append(ent)
    # Apply matched target entity field labels with highest precedence (first matched PK = primary entity)
    for ent in reversed(matched_entities):
        for fk, fl in (all_field_labels_map.get(ent) or {}).items():
            if fk in payload and fl and fl != fk:
                out[fk] = fl
    for fk in payload.keys():
        s_fk = str(fk)
        if s_fk not in out and s_fk in flat_labels:
            out[s_fk] = flat_labels[s_fk]
    return out


def _clean_param_display_label(raw: str) -> str:
    """Trim verbose parenthetical technical notes from parameter labels shown in outbox/preview UI."""
    cleaned = re.sub(r"[（(][^）)]*[）)]\s*$", "", str(raw or "").strip()).strip()
    return cleaned or str(raw or "").strip()


def format_staged_outbox(
    ontology: Any,
    staged: Sequence[Mapping[str, Any]],
    flat_lbls: Mapping[str, str],
    display_label_fn: Callable[[str | None, str], str],
    *,
    runtime: Any = None,
) -> list[dict[str, Any]]:
    # Also build entity-ref-stem -> Chinese label map (e.g. LabBooking.client -> client_id: "科研客户单位")
    ref_stem_labels: dict[str, str] = {}
    for ecls in ontology.entities.values():
        for fname, fmeta in ecls.__oo_fields__.items():
            if fmeta.ref_target and fmeta.description:
                clean_d = _clean_param_display_label(fmeta.description)
                ref_stem_labels.setdefault(fname, clean_d)
                if not fname.endswith("_id"):
                    ref_stem_labels.setdefault(f"{fname}_id", f"{clean_d}编号")
    out: list[dict[str, Any]] = []
    for item in staged:
        rec = dict(item)
        sname = str(rec.get("target") or rec.get("service_name") or "")
        oname = str(rec.get("operation") or "")
        rec["service_name"] = sname
        sspec = ontology.service_interfaces.get(sname)
        param_labels = {k: _clean_param_display_label(v) for k, v in flat_lbls.items()}
        for rk, rv in ref_stem_labels.items():
            param_labels.setdefault(rk, rv)
        if sspec is not None:
            rec["service_label"] = display_label_fn(sspec.description, sname)
            ospec = sspec.operations.get(oname)
            if ospec is not None:
                rec["operation_label"] = display_label_fn(ospec.description, oname)
                for fk, finfo in ospec.input_model.model_fields.items():
                    desc = _clean_param_display_label(finfo.description or finfo.title or "")
                    if desc and desc.lower() != fk.lower():
                        param_labels[fk] = desc
        rec["param_labels"] = param_labels
        # Enrich with actual post-commit synchronous outbox execution status & result if already dispatched
        cid = str(rec.get("call_id") or "")
        if runtime is not None and cid and hasattr(runtime, "_outbox_tbl") and hasattr(runtime, "engine"):
            try:
                from sqlalchemy import select as _sa_select
                with runtime.engine.connect() as _conn:
                    _row = _conn.execute(
                        _sa_select(runtime._outbox_tbl).where(runtime._outbox_tbl.c.call_id == cid)
                    ).mappings().first()
                if _row is not None:
                    rec["outbox_status"] = str(_row.get("status") or "")
                    raw_res = _row.get("result_json")
                    if raw_res:
                        parsed_res = json.loads(str(raw_res))
                        if isinstance(parsed_res, Mapping):
                            rec["outbox_result"] = dict(parsed_res)
                            if parsed_res.get("sandbox_intercepted"):
                                rec["outbox_status"] = "SANDBOX_INTERCEPTED"
            except Exception:
                pass
        out.append(rec)
    return out


def friendly_error(
    exc: Exception,
    field_labels: Mapping[str, str] | None = None,
    state_labels: Mapping[str, str] | None = None,
    entity_labels: Mapping[str, str] | None = None,
    *,
    is_public: bool = False,
) -> tuple[str, str]:
    raw_code = str(getattr(exc, "code", type(exc).__name__))
    raw_msg = str(exc)
    low = raw_msg.lower()
    if raw_code == "STATE_DRIFT_SINCE_DRY_RUN" or "state drifted since dry_run" in low:
        return (
            "STATE_DRIFT_SINCE_DRY_RUN",
            "单据数据在您预演后已被他人更新，为防止并发覆盖，本次提交已自动拦截。请核对最新单据状态后重新预演并提交。",
        )
    if raw_code == "PARAMS_HASH_MISMATCH":
        return ("PARAMS_HASH_MISMATCH", "提交参数与预演快照不一致，请重新预演核对后再提交。")
    if raw_code == "BINDING_REVOKED":
        return ("BINDING_REVOKED", "您在该岗位的授权已解除或已办理离岗解绑，权限已立即失效，无法继续操作。")
    if raw_code == "ACTOR_DISABLED":
        return ("ACTOR_DISABLED", "当前岗位账号已被暂停或停用，暂时无法继续办理业务，请联系管理员核实。")
    if raw_code == "IAM_ADMIN_REQUIRED":
        return ("IAM_ADMIN_REQUIRED", "当前岗位仅支持查看，无权直接变更系统级绑定或人员名录，请通过业务流程按钮操作或联系系统管理员。")
    if raw_code == "REVOCATION_UNAUTHORIZED":
        return ("REVOCATION_UNAUTHORIZED", "仅绑定双方主体有权发起解绑，第三方无权代为撤权。")
    if "unique constraint failed" in low or "integrityerror" in low or "gkpj" in low:
        return ("DUPLICATE_KEY", "编号或唯一字段已存在，无法重复创建（请更换编号，或留空由系统自动生成）。")
    if "database is locked" in low or "database table is locked" in low or "e3q8" in low or "sqlite_busy" in low:
        return ("DB_LOCK_CONFLICT", "系统当前并发写入繁忙，请稍后重试。")
    if "not null constraint failed" in low:
        return ("MISSING_REQUIRED_FIELD", "缺少必填字段，请补全后重试。")
    m_nf = re.match(r"^([A-Za-z_][A-Za-z0-9_]*):([^\s]+)\s+not found$", raw_msg.strip())
    if m_nf:
        elbl = (entity_labels or {}).get(m_nf.group(1), m_nf.group(1))
        if is_public:
            return ("NOT_FOUND", f"未找到编号为「{m_nf.group(2)}」的{elbl}，请核对编号是否正确或联系工作人员协助。")
        return ("NOT_FOUND", f"未找到编号为「{m_nf.group(2)}」的{elbl}，请先创建或重新选择。")
    flat_fld_labels = dict(field_labels or {})
    val_zh = {
        "low": "低",
        "normal": "普通",
        "urgent": "紧急",
        "high": "高",
        "open": "待处理",
        "in_progress": "处理中",
        "completed": "已完成",
        "rejected": "已驳回",
        "cancelled": "已取消",
        "draft": "草稿",
        "confirmed": "已确认",
        "approved": "已批准",
        **{str(k): str(v) for k, v in (state_labels or {}).items() if v},
    }
    m_inv = re.search(r"Invalid\s+([a-zA-Z0-9_]+)\s+['\"]([^'\"]*)['\"];\s*expected one of\s*\(([^)]+)\)", raw_msg)
    if m_inv:
        fname, bad_val, opts_raw = m_inv.group(1), m_inv.group(2), m_inv.group(3)
        opts_zh = " / ".join(
            val_zh.get(o.strip().strip("'\""), o.strip().strip("'\""))
            for o in opts_raw.split(",")
            if o.strip()
        )
        return raw_code, f"「{flat_fld_labels.get(fname, fname)}」填写了不支持的值「{bad_val}」，请从有效选项中选择：{opts_zh}。"
    m_req = re.search(r"requires a non-empty\s+([a-zA-Z0-9_]+)", raw_msg)
    if m_req:
        return raw_code, f"请填写必填项「{flat_fld_labels.get(m_req.group(1), m_req.group(1))}」后再提交。"
    m_blank = re.search(r"([a-zA-Z0-9_]+)\s+must not be blank", raw_msg)
    if m_blank:
        return raw_code, f"「{flat_fld_labels.get(m_blank.group(1), m_blank.group(1))}」不能为空，请补充填写后再提交。"
    if "validation error" in low:
        cleaned = re.sub(r"\s*For further information visit https?://\S+", "", raw_msg)
        m_fld = re.search(r"(?:Params\s+|\n)([a-zA-Z0-9_.\-]+)[\s\n]+([^\[\n]+?)(?:\s*\[|$)", cleaned)
        if m_fld:
            parts = m_fld.group(1).strip().split(".")
            row_pfx = f"第 {int(parts[1]) + 1} 行" if len(parts) >= 3 and parts[1].isdigit() else ""
            flbl = flat_fld_labels.get(parts[-1], parts[-1])
            r_zh = m_fld.group(2).strip()
            for en, zh in (
                ("Input should be greater than or equal to ", "不能小于 "),
                ("Input should be greater than ", "必须大于 "),
                ("Input should be a valid decimal", "请输入有效数字"),
                ("Input should be a valid number", "请输入有效数字"),
                ("Input should be a valid integer", "请输入整数"),
                ("Input should be a valid datetime", "请输入有效日期时间（如 2025-01-01 09:00）"),
                ("Field required", "不能为空"),
            ):
                r_zh = r_zh.replace(en, zh)
            return raw_code, f"参数校验未通过：{row_pfx}「{flbl}」{r_zh}。"
    if any("\u4e00" <= ch <= "\u9fff" for ch in raw_msg):
        st_map = {
            str(k): str(v)
            for k, v in (state_labels or {}).items()
            if v
            and str(k) != str(v)
            and len(str(k)) >= 3
            and re.match(r"^[A-Za-z][A-Za-z0-9_]*$", str(k))
        }
        if st_map:
            pat = "|".join(re.escape(k) for k in sorted(st_map, key=len, reverse=True))
            raw_msg = re.sub(rf"(?<![a-zA-Z0-9_])({pat})(?![a-zA-Z0-9_])", lambda m: st_map[m.group(1)], raw_msg)
    return raw_code, raw_msg


def query_ref_options(
    worker: Any,
    entity_name: str,
    limit: int = 100,
    *,
    ref_where: Mapping[str, Any] | None = None,
    price_field: str | None = None,
    action_context: str = "",
) -> list[dict[str, Any]]:
    """Query RLS-governed, masked-safe dropdown options for a Ref[TargetEntity] parameter."""
    ecls = None if worker.surface == "public" else worker.runtime.ontology.entities.get(entity_name)
    if ecls is None:
        return []
    pk_name, masked = ecls.primary_key_name(), set(ecls.__oo_masked__)
    try:
        q = worker.sdk.objects(ecls)
        proxies = (q.where(**dict(ref_where)) if ref_where else q).limit(limit).all()
    except Exception:
        return []
    options: list[dict[str, Any]] = []
    st_field = getattr(ecls, "__oo_status_field__", "status")
    st_labels = getattr(ecls, "__oo_state_labels__", {}) or {}
    locked_single_status = bool(
        ref_where
        and st_field in ref_where
        and not isinstance(ref_where.get(st_field), (list, tuple, set))
    )
    for proxy in proxies:
        row = proxy.to_dict()
        pk_val = row.get(pk_name)
        if pk_val is None:
            continue
        pk_str, friendly = str(pk_val), worker._format_object_label(ecls, row)
        cur_st = str(row.get(st_field) or "").strip()
        is_inactive_st = cur_st.lower() in (
            "suspended",
            "archived",
            "blacklisted",
            "inactive",
            "disabled",
            "cancelled",
            "voided",
        )
        if cur_st and (is_inactive_st or (not locked_single_status and cur_st in st_labels)):
            st_zh = str(st_labels.get(cur_st) or cur_st)
            if st_zh and f"[{st_zh}]" not in friendly:
                friendly = f"{friendly} [{st_zh}]"
        price_val = select_ref_option_price(
            row,
            masked,
            explicit_price_field=price_field,
            action_context=action_context,
        )
        opt: dict[str, Any] = {"value": pk_str, "label": friendly}
        if price_val is not None:
            p_str = str(price_val)
            raw_ccy = str(row.get("currency") or "").strip().upper()
            ccy_sym = _CURRENCY_SYMBOLS.get(raw_ccy, f"{raw_ccy} " if raw_ccy else "¥")
            if f"{ccy_sym}{p_str}" not in friendly:
                opt["label"] = f"{friendly} · {ccy_sym}{p_str}"
            opt["meta"] = {"unit_price": p_str, **({"currency": raw_ccy} if raw_ccy else {})}
        options.append(opt)
    return options


def enrich_action_schema(worker: Any, raw_schema: Mapping[str, Any] | None, aspec: Any) -> dict[str, Any]:
    """Enrich an action JSON Schema with M2 Ref dropdown options, choices, auto-ID, and Chinese labels."""
    schema: dict[str, Any] = json.loads(json.dumps(raw_schema or {}))
    if aspec is None:
        return schema
    props = schema.get("properties")
    if not isinstance(props, dict):
        return schema
    req_list = list(schema.get("required") or [])
    hints = worker.runtime.ontology.infer_action_param_hints(aspec)
    # Infer primary target entity for Service.@op (e.g. register_instrument -> Instrument)
    # so generic param names like `name` inherit the EXACT entity's field description (never another entity's!).
    primary_target_cls = aspec.entity_cls
    if primary_target_cls is None and aspec.fn is not None:
        try:
            sem = worker.runtime.ontology._extract_action_semantics(
                aspec, {k: v for k, v in worker.runtime.ontology.entities.items() if k not in ("WorkItem", "WorkItemGroup")}
            )
            created_ents = [e for e, _ in sem.get("creates", ()) if e in worker.runtime.ontology.entities]
            if len(set(created_ents)) == 1:
                primary_target_cls = worker.runtime.ontology.entities[created_ents[0]]
            else:
                req_ents = [
                    str(h.get("ref_entity"))
                    for h in hints.values()
                    if h.get("ref_entity") in worker.runtime.ontology.entities
                ]
                # If an entity PK param matches a single entity directly (e.g. update_client(org_id=..., name=...))
                for ename, ecls in worker.runtime.ontology.entities.items():
                    if ecls.primary_key_name() in props and ename not in ("WorkItem", "WorkItemGroup"):
                        if primary_target_cls is None:
                            primary_target_cls = ecls
                        elif primary_target_cls is not ecls:
                            primary_target_cls = None
                            break
                if primary_target_cls is None and len(set(req_ents)) == 1 and aspec.method_name and "update" in aspec.method_name.lower():
                    primary_target_cls = worker.runtime.ontology.entities[req_ents[0]]
        except Exception:
            primary_target_cls = None
    act_ctx = f"{getattr(aspec, 'name', '')} {getattr(aspec, 'description', '')}"
    for pname, prop in props.items():
        if not isinstance(prop, dict):
            continue
        if not prop.get("description") and primary_target_cls is not None:
            fmeta = primary_target_cls.__oo_fields__.get(pname)
            if fmeta is not None and fmeta.description:
                prop["description"] = str(fmeta.description)
    for pname, h in hints.items():
        prop = props.get(pname)
        if not isinstance(prop, dict):
            continue
        if h.get("description") and not prop.get("description"):
            prop["description"] = str(h["description"])
        if h.get("choices") and "enum" not in prop:
            prop["enum"] = list(h["choices"])
        if h.get("choice_labels") and "x-oo-choice-labels" not in prop:
            prop["x-oo-choice-labels"] = dict(h["choice_labels"])
        if h.get("auto_id"):
            prop["x-oo-auto-generated"] = True
            prop["x-oo-auto-prefix"] = str(h["auto_id"].get("prefix") or "")
            if pname in req_list:
                req_list.remove(pname)
        ref_ent = h.get("ref_entity") or prop.get("x-oo-ref-entity")
        if ref_ent and worker.surface != "public":
            prop["x-oo-ref-entity"] = str(ref_ent)
            r_where = h.get("ref_where") or prop.get("x-oo-ref-where")
            p_fld = h.get("price_field") if "price_field" in h else prop.get("x-oo-price-field")
            prop["x-oo-options"] = query_ref_options(
                worker,
                str(ref_ent),
                ref_where=r_where,
                price_field=p_fld,
                action_context=f"{act_ctx} {pname}",
            )
        if h.get("advanced"):
            prop["x-oo-advanced"] = True
        if pname in worker._all_masked:
            prop["x-oo-masked"] = True

    # Enrich nested $defs Value schemas with x-oo-options for Ref[T] / Optional[Ref.where(...)] subfields
    defs = schema.get("$defs")
    if isinstance(defs, dict) and worker.surface != "public":
        for def_schema in defs.values():
            dprops = def_schema.get("properties") if isinstance(def_schema, dict) else None
            if not isinstance(dprops, dict):
                continue
            for spk, sub_prop in dprops.items():
                if not isinstance(sub_prop, dict) or "x-oo-options" in sub_prop:
                    continue
                ref_e = sub_prop.get("x-oo-ref-entity")
                ref_w = sub_prop.get("x-oo-ref-where")
                ref_p = sub_prop.get("x-oo-price-field")
                # Defensive fallback if anyOf still carries nested x-oo-ref-entity
                if not ref_e and isinstance(sub_prop.get("anyOf"), list):
                    for branch in sub_prop["anyOf"]:
                        if isinstance(branch, dict) and branch.get("x-oo-ref-entity"):
                            ref_e = branch.get("x-oo-ref-entity")
                            ref_w = ref_w or branch.get("x-oo-ref-where")
                            if ref_p is None and "x-oo-price-field" in branch:
                                ref_p = branch.get("x-oo-price-field")
                            sub_prop["x-oo-ref-entity"] = ref_e
                            if ref_w:
                                sub_prop["x-oo-ref-where"] = ref_w
                            if ref_p is not None:
                                sub_prop["x-oo-price-field"] = ref_p
                            break
                if ref_e:
                    sub_prop["x-oo-options"] = query_ref_options(
                        worker,
                        str(ref_e),
                        ref_where=ref_w,
                        price_field=ref_p,
                        action_context=f"{act_ctx} {spk}",
                    )

    # Enrich personnel / assignee parameters from Runtime ActorDirectory
    if worker.surface == "role":
        dispatched_targets = [
            tgt
            for tgt, _ in worker.runtime.ontology._extract_workitem_dispatches(aspec.fn)
            if tgt in worker.runtime.ontology.roles or tgt in worker.runtime.ontology.agent_interfaces
        ]
        for pname, prop in props.items():
            if not isinstance(prop, dict) or "x-oo-options" in prop or "enum" in prop:
                continue
            low = pname.lower()
            is_actor_id_param = low == "assignee_actor_id" or low.endswith("_actor_id")
            is_person_name_param = worker._is_person_name_key(low)
            if not (is_actor_id_param or (is_person_name_param and dispatched_targets)):
                continue
            cand_actors = []
            if dispatched_targets:
                for tgt in dispatched_targets:
                    cand_actors.extend(worker.runtime.actors.list(target_name=tgt, by_actor=worker.actor))
            if not cand_actors and is_actor_id_param:
                cand_actors = worker.runtime.actors.list(by_actor=worker.actor)
            if cand_actors:
                workloads = worker._active_actor_workloads()
                prop["x-oo-ref-entity"] = "__actor__"

                def _fmt_actor_opt(a: Any) -> str:
                    cnt = workloads.get(a.actor_id, 0)
                    return f"{a.display_name}（当前在办 {cnt} 单）" if cnt > 0 else f"{a.display_name}（空闲）"

                if is_actor_id_param:
                    prop["x-oo-options"] = [{"value": a.actor_id, "label": _fmt_actor_opt(a)} for a in cand_actors]
                else:
                    prop["x-oo-options"] = [{"value": a.display_name, "label": _fmt_actor_opt(a)} for a in cand_actors]
    if "required" in schema:
        schema["required"] = req_list
    return schema


def _infer_mutated_ref_entities(fn: Any, candidate_entities: set[str]) -> set[str]:
    """Statically detect which candidate entity classes are loaded and mutated inside ``fn``."""
    if fn is None or not candidate_entities:
        return set()
    try:
        src = textwrap.dedent(inspect.getsource(fn))
        tree = ast.parse(src)
    except Exception:
        return set()
    var_to_ent: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            call = node.value
            if (
                isinstance(call.func, ast.Attribute)
                and call.func.attr in ("require", "get")
                and call.args
                and isinstance(call.args[0], ast.Name)
                and call.args[0].id in candidate_entities
            ):
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name):
                        var_to_ent[tgt.id] = call.args[0].id
    if not var_to_ent:
        return set()
    mutated: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for tgt in targets:
                if isinstance(tgt, ast.Attribute) and isinstance(tgt.value, ast.Name):
                    ename = var_to_ent.get(tgt.value.id)
                    if ename:
                        mutated.add(ename)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
            ename = var_to_ent.get(node.func.value.id)
            if ename and node.func.attr not in ("to_dict", "model_dump", "get", "copy"):
                mutated.add(ename)
    return mutated


def _match_primary_entity_param(
    aspec: Any,
    hints: Mapping[str, Mapping[str, Any]],
    pk_name: str,
    target_mro_names: set[str],
) -> str | None:
    """Match a non-creation Service/@action to ``target_mro_names`` ONLY if it is the primary target entity.

    Prevents document-edit actions that also reference master-data foreign keys
    (e.g. ``revise(doc_id: Ref[Doc], partner_id: Ref[Partner], loc_id: Ref[Loc])``)
    from leaking onto secondary referenced master entities' detail cards.
    """
    if aspec.params_model is None:
        return None
    ref_params: list[tuple[str, str, Any]] = []
    for pname in aspec.params_model.model_fields:
        h = hints.get(pname) or {}
        if h.get("auto_id"):
            continue
        re_tgt = str(h.get("ref_entity") or "")
        if re_tgt:
            ref_params.append((pname, re_tgt, h.get("ref_where")))
    if not ref_params:
        return pk_name if pk_name in aspec.params_model.model_fields else None

    # 1. Explicit Ref.where(...) filter pins the exact primary target(s)
    where_params = [rp for rp in ref_params if isinstance(rp[2], Mapping) and rp[2]]
    if where_params:
        primary_candidates = where_params
    elif len(ref_params) == 1:
        primary_candidates = ref_params
    else:
        # 2. Multi-Ref action: prefer entities actually mutated inside fn; fallback to first declared Ref param
        mutated = _infer_mutated_ref_entities(aspec.fn, {re_tgt for _, re_tgt, _ in ref_params})
        mutated_params = [rp for rp in ref_params if rp[1] in mutated]
        primary_candidates = mutated_params if mutated_params else [ref_params[0]]

    for pname, re_tgt, _ in primary_candidates:
        if re_tgt in target_mro_names:
            return pname
    return None


def available_entity_actions(
    worker: Any,
    ecls: type[Any],
    pk_val: Any,
    item: Mapping[str, Any] | None = None,
    work_item_receipts: Sequence[Mapping[str, Any]] = (),
    related_tables: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    pk_name = ecls.primary_key_name()
    role_spec = worker.runtime.ontology.roles.get(worker.actor.role)
    transitions = ecls.__oo_transitions__
    status_field = ecls.__oo_status_field__
    cur_status = str(item.get(status_field) or "") if item is not None else ""
    legal_next = set(transitions.get(cur_status, ())) if (transitions and cur_status) else None
    is_terminal = bool(transitions and cur_status and not legal_next)
    is_work_item = issubclass(ecls, WorkItem)
    wi_to_target = str(item.get("to_target") or "") if (is_work_item and item is not None) else ""
    wi_from_role = str(item.get("from_role") or "") if (is_work_item and item is not None) else ""
    wi_assignee = str(item.get("assignee_actor_id") or "") if (is_work_item and item is not None) else ""
    wi_claimed_by = str(item.get("claimed_by") or "") if (is_work_item and item is not None) else ""
    out: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    target_mro_names = {
        cls.__name__
        for cls in ecls.__mro__
        if isinstance(cls, type) and cls.__name__ in worker.runtime.ontology.entities
    }
    for aspec in worker.runtime.ontology.actions.values():
        if not worker.runtime.ontology.is_role_allowed(worker.actor.role, aspec, role_spec=role_spec):
            continue
        prefill_map: dict[str, Any] = {pk_name: pk_val}
        if aspec.entity_cls is ecls:
            if is_work_item and worker.actor.role != "admin":
                if aspec.method_name in ("start", "release", "complete", "reject") and wi_to_target and worker.actor.role != wi_to_target:
                    continue
                if aspec.method_name in ("start", "release", "complete", "reject") and wi_assignee and worker.actor.actor_id != wi_assignee:
                    continue
                if (
                    aspec.method_name in ("release", "complete", "reject")
                    and cur_status == "IN_PROGRESS"
                    and wi_claimed_by
                    and worker.actor.actor_id != wi_claimed_by
                ):
                    continue
                if aspec.method_name == "cancel" and worker.actor.role not in (wi_from_role, wi_to_target):
                    continue
            if legal_next is not None:
                target_states = infer_action_target_states(aspec.fn, status_field)
                if target_states is not None and not (target_states & legal_next):
                    continue
            if cur_status:
                guarded_states = infer_allowed_guard_states(aspec.fn, status_field, target_var="self")
                if guarded_states is not None and cur_status not in guarded_states:
                    continue
        elif aspec.entity_cls is None and not is_terminal:
            if aspec.service_cls is not None:
                svc_s = worker.runtime.ontology.services.get(aspec.service_cls.__name__)
                op_s = svc_s.operations.get(aspec.method_name or "") if svc_s else None
                if op_s is not None and (
                    op_s.ui_hidden
                    or (
                        op_s.public
                        and worker.actor.role != "admin"
                        and (role_spec is None or aspec.name not in role_spec.allowed_actions)
                    )
                ):
                    continue
            if is_creation_method(aspec.method_name or aspec.name):
                if is_work_item:
                    continue
                hints = worker.runtime.ontology.infer_action_param_hints(aspec)
                if any(str((h.get("auto_id") or {}).get("entity") or "") in target_mro_names for h in hints.values()):
                    continue
                sem = worker.runtime.ontology._extract_action_semantics(
                    aspec, {k: v for k, v in worker.runtime.ontology.entities.items() if k not in ("WorkItem", "WorkItemGroup")}
                )
                if any(c_ent in target_mro_names for c_ent, _ in sem.get("creates", ())):
                    continue
                matched_ref_param = next(
                    (pname for pname, h in hints.items() if str(h.get("ref_entity") or "") in target_mro_names),
                    None,
                )
                if not matched_ref_param:
                    continue
                if cur_status:
                    guarded_states = infer_allowed_guard_states(aspec.fn, status_field, entity_name=ecls.__name__)
                    if guarded_states is not None and cur_status not in guarded_states:
                        continue
                prefill_map = {matched_ref_param: pk_val}
                for rls_k in ecls.__oo_rls__:
                    if rls_k in aspec.params_model.model_fields and item is not None and item.get(rls_k) is not None:
                        prefill_map[rls_k] = item.get(rls_k)
            else:
                hints = worker.runtime.ontology.infer_action_param_hints(aspec)
                matched_pk_param = _match_primary_entity_param(aspec, hints, pk_name, target_mro_names)
                if not matched_pk_param:
                    continue
                # Enforce Ref.where(...) filter constraints on the target entity (e.g. status="completed")
                ref_where = (hints.get(matched_pk_param) or {}).get("ref_where")
                if isinstance(ref_where, Mapping) and item is not None:
                    if any(str(item.get(wk) or "") != str(wv) for wk, wv in ref_where.items()):
                        continue
                if cur_status:
                    guarded_states = infer_allowed_guard_states(aspec.fn, status_field, entity_name=ecls.__name__)
                    if guarded_states is not None and cur_status not in guarded_states:
                        continue
                prefill_map = {matched_pk_param: pk_val}
        else:
            continue
        # Hide actions whose simple boolean precondition fails on current item (e.g. `if not booking.biosafety_required: raise`)
        if item is not None and aspec.fn is not None:
            try:
                _src = textwrap.dedent(inspect.getsource(aspec.fn))
                _tree = ast.parse(_src)
                _bool_blocked = False
                for _node in ast.walk(_tree):
                    if isinstance(_node, ast.If) and any(isinstance(st, ast.Raise) for st in _node.body):
                        # `if not x.flag: raise ...`
                        if isinstance(_node.test, ast.UnaryOp) and isinstance(_node.test.op, ast.Not) and isinstance(_node.test.operand, ast.Attribute):
                            _attr = _node.test.operand.attr
                            if _attr in item and isinstance(item[_attr], bool) and item[_attr] is False:
                                _bool_blocked = True
                                break
                        # `if x.flag: raise ...` (blocks when already True, e.g. already cleared!)
                        elif isinstance(_node.test, ast.Attribute):
                            _attr = _node.test.attr
                            if _attr in item and isinstance(item[_attr], bool) and item[_attr] is True:
                                _bool_blocked = True
                                break
                if _bool_blocked:
                    continue
            except Exception:
                pass
        if aspec.name in seen_names:
            continue
        seen_names.add(aspec.name)
        destructive = is_destructive_method(aspec.method_name)
        req_confirm = worker._action_requires_confirm(aspec, ecls)
        from ._workbench_dashboard import classify_action_style

        is_danger_style = classify_action_style(worker.runtime.ontology, aspec, ecls) == "danger"
        desc = aspec.description
        if is_work_item and aspec.method_name in ("start", "release", "complete", "reject", "cancel"):
            wi_descs = {
                "start": "开始处理待办",
                "release": "释放待办",
                "complete": "标记待办完成",
                "reject": "驳回待办",
                "cancel": "取消待办",
            }
            if not desc or not any("\u4e00" <= ch <= "\u9fff" for ch in desc):
                desc = wi_descs[aspec.method_name]
        enriched_schema = worker._enrich_action_schema(aspec.json_schema(), aspec)
        suggested_params: dict[str, Any] = {}
        is_edit_op = (aspec.entity_cls is ecls) or (aspec.entity_cls is None and pk_name in prefill_map)
        mlow = (aspec.method_name or "").lower()
        is_reassign = any(mlow == p or mlow.startswith(f"{p}_") for p in _REASSIGN_METHOD_PREFIXES)
        if is_edit_op and item is not None and not destructive:
            schema_props = (enriched_schema or {}).get("properties") or {}
            schema_req = set((enriched_schema or {}).get("required") or ())
            defs_map = (enriched_schema or {}).get("$defs") or {}
            for pname, pschema in schema_props.items():
                if pname in prefill_map or pname in ecls.__oo_masked__:
                    continue
                if pname in item and isinstance(item.get(pname), (str, int, float, bool)) and item.get(pname) not in ("", None):
                    if is_reassign and isinstance(pschema, dict):
                        pschema["x-oo-current-value"] = str(item.get(pname))
                    else:
                        suggested_params[pname] = item.get(pname)
                elif isinstance(pschema, Mapping) and pschema.get("type") == "array" and related_tables:
                    # Only auto-prefill existing child rows for REQUIRED, non-default, non-nullable list[Value] params
                    # (e.g. full-order line amendment/resubmit). Optional or default-empty list[Value] params
                    # (e.g. optional deductions/add-ons) MUST stay empty (0 rows) unless the operator adds them!
                    is_nullable_arr = any(
                        isinstance(br, Mapping) and br.get("type") == "null"
                        for br in (pschema.get("anyOf") or ())
                    )
                    if pname not in schema_req or "default" in pschema or is_nullable_arr:
                        continue
                    it_ref = str((pschema.get("items") or {}).get("$ref") or "")
                    it_def = defs_map.get(it_ref.split("/")[-1]) if it_ref.startswith("#/$defs/") else pschema.get("items")
                    it_props = (it_def or {}).get("properties") if isinstance(it_def, Mapping) else None
                    it_req = set((it_def or {}).get("required") or ()) if isinstance(it_def, Mapping) else set()
                    if isinstance(it_props, Mapping) and it_props:
                        for rt in related_tables:
                            rows = rt.get("rows") or []
                            if rows and (it_req or set(it_props)) <= set(rows[0].keys()):
                                suggested_params[pname] = [
                                    {k: r[k] for k in it_props if r.get(k) not in (None, "")} for r in rows
                                ]
                                break
        # Never prefill a dead/rejected/completed WorkItem ID onto an action that creates/dispatches a NEW WorkItem
        # (e.g. dispatch / reassign after rejection — reusing an old WI-* ID guarantees a PK collision!).
        dispatches_new_wi = False
        try:
            dispatches_new_wi = bool(worker.runtime.ontology._extract_workitem_dispatches(aspec.fn))
        except Exception:
            dispatches_new_wi = False
        if not dispatches_new_wi and any(
            mlow == p or mlow.startswith(f"{p}_")
            for p in ("dispatch", "reassign", "delegate", "assign", "send", "create", "open", "submit", "issue")
        ):
            dispatches_new_wi = True
        latest_any_receipt = next((r for r in work_item_receipts if r.get("status") in ("COMPLETED", "REJECTED")), None)
        if not dispatches_new_wi and latest_any_receipt is not None and latest_any_receipt.get("item_id"):
            schema_props = (enriched_schema or {}).get("properties") or {}
            aspec_hints = worker.runtime.ontology.infer_action_param_hints(aspec)
            for pname in schema_props:
                if (
                    pname not in prefill_map
                    and pname not in suggested_params
                    and pname in ("work_item_id", "item_id", "clearance_item_id")
                    and not (aspec_hints.get(pname) or {}).get("auto_id")
                ):
                    suggested_params[pname] = str(latest_any_receipt["item_id"])
        latest_ok_receipt = next((r for r in work_item_receipts if r.get("status") == "COMPLETED"), None)
        if latest_ok_receipt and aspec.entity_cls is ecls:
            raw_rp = latest_ok_receipt.get("raw_result_payload") or {}
            schema_props = (enriched_schema or {}).get("properties") or {}
            for pname in schema_props:
                if pname in prefill_map or pname in suggested_params:
                    continue
                if pname in raw_rp and raw_rp[pname] not in (None, ""):
                    raw_val = raw_rp[pname]
                    if isinstance(raw_val, Mapping):
                        suggested_params[pname] = dict(raw_val)
                    elif isinstance(raw_val, (bool, int, float)):
                        suggested_params[pname] = raw_val
                    elif isinstance(raw_val, str):
                        clean_s = raw_val.strip()
                        if clean_s:
                            suggested_params[pname] = clean_s
        action_entry: dict[str, Any] = {
            "action": aspec.name,
            "description": desc,
            "style": "danger" if is_danger_style else "primary",
            "requires_confirm": req_confirm,
            "prefill": prefill_map,
            "input_schema": enriched_schema,
        }
        if suggested_params:
            action_entry["suggested_params"] = suggested_params
        out.append(action_entry)
    return out


def _short_slot_label(runtime: Any, slot_kind: str, slot_name: str) -> str:
    onto = runtime.ontology
    spec = None
    if slot_kind == "role":
        spec = onto.roles.get(slot_name)
    elif slot_kind in ("organ", "agent"):
        spec = onto.agent_interfaces.get(slot_name)
    elif slot_kind == "service":
        spec = onto.service_interfaces.get(slot_name)
    if spec is None:
        return slot_name
    lbl = getattr(spec, "label", "") or ""
    if lbl:
        return str(lbl)
    doc = (getattr(spec, "description", "") or "").strip().splitlines()[0].strip()
    for sep in ("：", ":", "—", "（", "("):
        if sep in doc:
            doc = doc.split(sep, 1)[0].strip()
    return doc or slot_name


def find_linked_actors(runtime: Any, external_identity: str) -> dict[str, Any]:
    """Return active actors in ``runtime`` bound to exact ``external_identity`` (lazy cross-world discovery)."""
    ext = str(external_identity or "").strip()
    if not ext or not hasattr(runtime, "actors"):
        return {"items": []}
    onto = runtime.ontology
    onto_doc = (onto.description or "").strip().splitlines()[0].strip()
    for sep in ("：", ":", "—", "（", "("):
        if sep in onto_doc:
            onto_doc = onto_doc.split(sep, 1)[0].strip()
    onto_label = onto_doc or onto.name
    out: list[dict[str, Any]] = []
    for rec in runtime.actors.find_by_external_identity(ext, include_disabled=False):
        if rec.status != "active":
            continue
        sk = "role" if rec.target_kind == "role" else "organ"
        out.append(
            {
                "actor_id": rec.actor_id,
                "display_name": rec.display_name or rec.actor_id,
                "actor_type": rec.actor_type,
                "external_identity": rec.external_identity,
                "is_federated": True,
                "surface": "role" if rec.target_kind == "role" else "mailbox",
                "role": rec.target_name,
                "role_label": _short_slot_label(runtime, sk, rec.target_name),
                "rls_tags": dict(rec.rls_tags),
                "ontology": onto.name,
                "ontology_label": onto_label,
            }
        )
    return {"items": out}


def handle_binding_ops(runtime: Any, actor: Any, op: str, params: Mapping[str, Any]) -> dict[str, Any]:
    """Generic M2 WorldBinding slot management & external agent lease handler for M0 worker (RFC-0010 / RFC-0013)."""
    from ..errors import GovernanceViolationError, PermissionDeniedError
    from ..runtime.role_leases import validate_a2a_endpoint_url
    from ..runtime.security import rls_scope_matches
    from ..world import make_local_world_uri

    wb = runtime.world_bindings
    env_loopback = str(os.environ.get("OO_ALLOW_LOOPBACK_A2A") or "").strip().lower() in ("1", "true", "yes")
    allow_loopback_a2a = (
        bool(params["_host_allow_loopback_a2a"])
        if "_host_allow_loopback_a2a" in params
        else env_loopback
    )

    if op == "list_bindings":
        sk = params.get("slot_kind")
        sn = params.get("slot_name")
        inc_rev = bool(params.get("include_disabled", False))
        prod_locked = bool(params.get("production_locked", False))
        is_unscoped = actor.role == "admin" or (
            hasattr(runtime, "_is_rls_unscoped") and runtime._is_rls_unscoped(actor)
        )
        caller_rec = runtime.actors.get(actor.actor_id) if hasattr(runtime, "actors") else None
        caller_ext = str(getattr(caller_rec, "external_identity", "") or "")

        def _binding_visible(b_rls: Mapping[str, Any], b_uri: str, b_aid: str = "") -> bool:
            if prod_locked and actor.role != "admin":
                if b_aid and b_aid == actor.actor_id:
                    return True
                if caller_ext and b_uri == caller_ext:
                    return True
                return False
            if is_unscoped:
                return True
            clean_rls = {str(k): str(v) for k, v in dict(b_rls or {}).items() if v is not None and str(v) != ""}
            if clean_rls:
                return rls_scope_matches(actor, clean_rls)
            if actor.rls_tags:
                # Tenant-locked actor only sees unscoped bindings belonging to itself
                return bool((b_aid and b_aid == actor.actor_id) or (caller_ext and b_uri == caller_ext))
            return True

        lease_summaries = (
            runtime.role_leases.active_lease_summaries_by_binding()
            if hasattr(runtime, "role_leases")
            else {}
        )
        explicit = wb.list(
            slot_kind=str(sk) if sk else None,
            slot_name=str(sn) if sn else None,
            include_revoked=inc_rev,
        )
        items: list[dict[str, Any]] = []
        seen_ext: set[tuple[str, str]] = set()
        for b in explicit:
            if not _binding_visible(b.rls_tags, b.bound_world_uri):
                continue
            d = b.model_dump(mode="json")
            d["direction"] = "inward" if b.slot_kind in ("role", "organ") else "requires"
            d["slot_label"] = _short_slot_label(runtime, b.slot_kind, b.slot_name)
            lsum = lease_summaries.get(b.binding_id, {})
            d["a2a_endpoint"] = str(lsum.get("a2a_endpoint") or "")
            d["active_lease_count"] = int(lsum.get("active_lease_count") or 0)
            items.append(d)
            seen_ext.add((b.slot_name, b.bound_world_uri))
        # Project legacy ActorDirectory entries that don't yet have an explicit WorldBinding row
        if sk in (None, "role", "organ", "agent"):
            for rec in runtime.actors.list(include_disabled=inc_rev, by_actor=actor):
                slot_k = "role" if rec.target_kind == "role" else "organ"
                if sk and sk != slot_k:
                    continue
                if sn and sn != rec.target_name:
                    continue
                uri = rec.external_identity or make_local_world_uri(rec.actor_id)
                if (rec.target_name, uri) in seen_ext:
                    continue
                if not _binding_visible(rec.rls_tags, uri, rec.actor_id):
                    continue
                items.append(
                    {
                        "binding_id": f"actor::{rec.actor_id}",
                        "host_world_uri": runtime.world_uri,
                        "slot_kind": slot_k,
                        "direction": "inward",
                        "slot_name": rec.target_name,
                        "slot_label": _short_slot_label(runtime, slot_k, rec.target_name),
                        "bound_world_uri": uri,
                        "bound_display_name": rec.display_name,
                        "bound_kind": "agent" if rec.actor_type == "agent" else ("pooled_ontology" if uri.startswith("world://") and not uri.startswith("world://_local/") else "human"),
                        "required_interface": "",
                        "rls_tags": dict(rec.rls_tags),
                        "contract_ref": "",
                        "acceptance_mode": "direct",
                        "status": "active" if rec.status == "active" else "suspended",
                        "created_at": rec.created_at,
                        "updated_at": rec.updated_at,
                        "actor_id": rec.actor_id,
                        "legacy_actor_mirror": True,
                        "a2a_endpoint": "",
                        "active_lease_count": 0,
                    }
                )
        available_roles = [
            {"name": rname, "label": _short_slot_label(runtime, "role", rname)}
            for rname, rspec in sorted(runtime.ontology.roles.items())
            if not getattr(rspec, "public", False)
        ]
        return {
            "world_uri": runtime.world_uri,
            "can_manage": bool(actor.role == "admin"),
            "can_switch_admin": bool(params.get("_host_allow_admin_switch", False)) and actor.role != "admin",
            "allow_loopback_a2a": allow_loopback_a2a,
            "available_roles": available_roles,
            "declared_slots": [s.model_dump(mode="json") for s in wb.describe_declared_slots()],
            "count": len(items),
            "bindings": items,
        }

    if actor.role != "admin":
        raise PermissionDeniedError(
            f"world_ops op={op!r} requires role='admin' (started with --allow-admin)",
            code="IAM_ADMIN_REQUIRED",
        )

    if op == "bind_external_agent_lease":
        role_name = str(params.get("role_name") or params.get("slot_name") or "").strip()
        display_name = str(params.get("display_name") or "").strip()
        if not role_name:
            raise ValueError("world_ops op='bind_external_agent_lease' requires 'role_name'")
        if not display_name:
            raise ValueError("world_ops op='bind_external_agent_lease' requires 'display_name'")
        rspec = runtime.ontology.roles.get(role_name)
        if rspec is None or getattr(rspec, "public", False):
            raise GovernanceViolationError(
                f"目标岗位 {role_name!r} 不存在或为对外公开岗位，仅允许将外部智能体绑定至已声明的内部岗位",
                code="INVALID_INTERNAL_ROLE",
            )
        raw_rls = params.get("rls_tags")
        if raw_rls is not None and not isinstance(raw_rls, Mapping):
            raise ValueError("rls_tags 必须为键值对对象")
        clean_rls = {
            str(k).strip(): str(v).strip()
            for k, v in dict(raw_rls or {}).items()
            if str(k).strip() and v is not None and str(v).strip()
        }
        raw_ttl = params.get("ttl_seconds", 3600)
        if raw_ttl is None:
            raw_ttl = 3600
        if isinstance(raw_ttl, bool):
            raise GovernanceViolationError("租约有效期 ttl_seconds 必须为有效整数（1..86400 秒）", code="INVALID_LEASE_TTL")
        try:
            ttl_sec = int(raw_ttl)
        except (ValueError, TypeError) as exc:
            raise GovernanceViolationError("租约有效期 ttl_seconds 必须为有效整数（1..86400 秒）", code="INVALID_LEASE_TTL") from exc
        if ttl_sec <= 0 or ttl_sec > 86400:
            raise GovernanceViolationError("租约有效期 ttl_seconds 必须在 1 到 86400 秒之间", code="INVALID_LEASE_TTL")

        a2a_ep = str(params.get("a2a_endpoint") or "").strip()
        # Pre-validate SSRF guard BEFORE mutating WorldBinding so rejected endpoints leave zero orphan bindings!
        if a2a_ep:
            a2a_ep = validate_a2a_endpoint_url(a2a_ep, allow_loopback=allow_loopback_a2a)

        bound_uri = str(params.get("bound_world_uri") or "").strip()
        if not bound_uri:
            ascii_slug = re.sub(r"[^a-z0-9_-]+", "-", display_name.lower()).strip("-")
            if not ascii_slug:
                ascii_slug = re.sub(r"[^a-z0-9_-]+", "-", role_name.lower()).strip("-") or "agent"
            bound_uri = f"world://agent/{ascii_slug[:32]}-{uuid.uuid4().hex[:6]}"

        binding = wb.bind(
            slot_kind="role",
            slot_name=role_name,
            bound_world_uri=bound_uri,
            bound_display_name=display_name,
            bound_kind="agent",
            rls_tags=clean_rls,
            acceptance_mode="direct",
            by_actor=actor,
        )
        try:
            issued = runtime.role_leases.issue(
                binding.binding_id,
                ttl_seconds=ttl_sec,
                a2a_endpoint=a2a_ep,
                allow_loopback_a2a=allow_loopback_a2a,
                by_actor=actor,
            )
        except Exception:
            try:
                wb.revoke(binding.binding_id, reason="lease_issue_failed_rollback", by_actor=actor)
            except Exception:
                pass
            raise

        host_mcp = str(
            params.get("_host_mcp_url")
            if "_host_mcp_url" in params
            else (os.environ.get("OO_HOST_MCP_URL") or "")
        ).strip()
        out: dict[str, Any] = {
            "access_token": issued.access_token,
            "lease_id": issued.lease_id,
            "binding_id": issued.binding_id,
            "actor_id": issued.actor_id,
            "role_name": issued.role_name,
            "role_label": _short_slot_label(runtime, "role", issued.role_name),
            "display_name": display_name,
            "bound_world_uri": bound_uri,
            "rls_tags": dict(issued.rls_tags),
            "a2a_endpoint": issued.a2a_endpoint,
            "issued_at": issued.issued_at,
            "expires_at": issued.expires_at,
            "binding": binding.model_dump(mode="json"),
        }
        if host_mcp:
            out["osdk_mcp_url"] = host_mcp
            out["osdk_base_url"] = host_mcp[:-4] if host_mcp.endswith("/mcp") else host_mcp.rstrip("/")
        return out

    if op == "bind_slot":
        slot_kind = str(params.get("slot_kind") or "role").strip()
        slot_name = str(params.get("slot_name") or params.get("target_name") or "").strip()
        bound_uri = str(params.get("bound_world_uri") or params.get("external_identity") or "").strip()
        if not slot_name or not bound_uri:
            raise ValueError("world_ops op='bind_slot' requires 'slot_name' and 'bound_world_uri'")
        rec = wb.bind(
            slot_kind=slot_kind,  # type: ignore[arg-type]
            slot_name=slot_name,
            bound_world_uri=bound_uri,
            bound_display_name=str(params.get("display_name") or bound_uri),
            bound_kind=str(params.get("bound_kind") or "ontology"),  # type: ignore[arg-type]
            rls_tags=dict(params.get("rls_tags") or {}),
            acceptance_mode=str(params.get("acceptance_mode") or "direct"),  # type: ignore[arg-type]
            actor_id=str(params["actor_id"]) if params.get("actor_id") else None,
            by_actor=actor,
        )
        return {"binding": rec.model_dump(mode="json")}

    bid = str(params.get("binding_id") or "").strip()
    if not bid:
        raise ValueError(f"world_ops op={op!r} requires 'binding_id'")
    # Allow suspending/enabling/revoking projected legacy actor bindings seamlessly (P0-5: disable <-> suspended!)
    if bid.startswith("actor::"):
        aid = bid[len("actor::") :]
        if op == "suspend_binding":
            arec = runtime.actors.disable(aid, by_actor=actor)
            return {"actor": arec.model_dump(mode="json"), "suspended": True}
        if op == "revoke_binding":
            arec = runtime.actors.disable(aid, by_actor=actor)
            return {"actor": arec.model_dump(mode="json"), "revoked": True}
        if op == "accept_binding":
            arec = runtime.actors.enable(aid, by_actor=actor)
            return {"actor": arec.model_dump(mode="json"), "accepted": True}

    if op == "accept_binding":
        rec = wb.accept(bid, by_actor=actor)
    elif op == "suspend_binding":
        rec = wb.suspend(bid, reason=str(params.get("reason") or ""), by_actor=actor)
        if hasattr(runtime, "role_leases"):
            runtime.role_leases.revoke_for_binding(bid, by_actor=actor)
    else:
        rec = wb.revoke(bid, reason=str(params.get("reason") or ""), by_actor=actor)
        if hasattr(runtime, "role_leases"):
            runtime.role_leases.revoke_for_binding(bid, by_actor=actor)
    return {"binding": rec.model_dump(mode="json")}


def handle_actor_ops(runtime: Any, actor: Any, op: str, params: Mapping[str, Any]) -> dict[str, Any]:
    """Extracted M0 worker ActorDirectory ops handler (RFC-0010 Phase 0 line-ceiling headroom)."""
    from ..errors import PermissionDeniedError

    if op == "list_actors":
        t_name = params.get("target_name")
        t_kind = params.get("target_kind")
        inc_dis = bool(params.get("include_disabled", False))
        recs = runtime.actors.list(
            target_name=str(t_name) if t_name else None,
            target_kind=t_kind,  # type: ignore[arg-type]
            include_disabled=inc_dis,
            by_actor=actor,
        )
        return {
            "count": len(recs),
            "actors": [r.model_dump(mode="json") for r in recs],
        }
    if actor.role != "admin":
        raise PermissionDeniedError(
            f"world_ops op={op!r} requires role='admin' (started with --allow-admin)",
            code="IAM_ADMIN_REQUIRED",
        )
    if op == "register_actor":
        d_name = str(params.get("display_name") or "").strip()
        t_name = str(params.get("target_name") or "").strip()
        if not d_name or not t_name:
            raise ValueError("world_ops op='register_actor' requires 'display_name' and 'target_name'")
        rec = runtime.actors.register(
            display_name=d_name,
            target_name=t_name,
            actor_id=str(params["actor_id"]) if params.get("actor_id") else None,
            actor_type="agent" if str(params.get("actor_type") or "human") == "agent" else "human",
            target_kind=params.get("target_kind"),  # type: ignore[arg-type]
            rls_tags=dict(params.get("rls_tags") or {}),
            external_identity=str(params.get("external_identity") or ""),
            by_actor=actor,
        )
        return {"actor": rec.model_dump(mode="json")}
    aid = str(params.get("actor_id") or "").strip()
    if not aid:
        raise ValueError(f"world_ops op={op!r} requires 'actor_id'")
    if op == "update_actor":
        rec = runtime.actors.update(
            aid,
            display_name=params.get("display_name"),
            rls_tags=params.get("rls_tags"),
            external_identity=params.get("external_identity"),
            status=params.get("status"),  # type: ignore[arg-type]
            by_actor=actor,
        )
    elif op == "disable_actor":
        rec = runtime.actors.disable(aid, by_actor=actor)
    else:
        rec = runtime.actors.enable(aid, by_actor=actor)
    return {"actor": rec.model_dump(mode="json")}


def order_role_entities(
    ontology: Any,
    role_spec: Any,
    entity_names: Sequence[str],
) -> list[str]:
    """Order Role workbench entities so the Role's own-module entities appear before inherited base entities."""
    own_mod = getattr(getattr(role_spec, "cls", None), "__module__", "") if role_spec is not None else ""
    if not own_mod:
        mods = [
            getattr(rspec.cls, "__module__", "")
            for rspec in ontology.roles.values()
            if not getattr(rspec, "public", False) and getattr(rspec, "cls", None) is not None
        ]
        if mods:
            own_mod = max(set(mods), key=mods.count)
    if not own_mod:
        return list(entity_names)
    primary: list[str] = []
    inherited: list[str] = []
    for name in entity_names:
        ecls = ontology.entities.get(name)
        if ecls is not None and getattr(ecls, "__module__", "") == own_mod:
            primary.append(name)
        else:
            inherited.append(name)
    return primary + inherited


def resolve_sole_default_human_actor(
    runtime: Any,
    role: str,
    raw_aid: str,
    rls_tags: Mapping[str, str],
) -> Any | None:
    """Auto-bind the sole active matching human Actor when caller omitted actor_id (prevents ghost 'm0:<role>')."""
    if role == "admin":
        return None
    if raw_aid and raw_aid != f"m0:{role}":
        return None
    try:
        existing = runtime.actors.list(
            target_name=role,
            target_kind="role",
            include_disabled=False,
        )
    except Exception:
        return None
    req_rls = {str(k): str(v) for k, v in dict(rls_tags or {}).items() if v is not None and str(v) != ""}
    cands = [
        a
        for a in existing
        if getattr(a, "status", "active") == "active"
        and getattr(a, "actor_type", "human") == "human"
        and ({str(k): str(v) for k, v in dict(getattr(a, "rls_tags", None) or {}).items() if v} == req_rls)
    ]
    return cands[0] if len(cands) == 1 else None


def managed_public_roles_for_actor(runtime: Any, actor: Any) -> list[dict[str, Any]]:
    """Return metadata & pending counters for all ``public Role`` counters managed by this internal Actor."""
    if actor is None or getattr(actor, "role", "") in ("", "__public__"):
        return []
    from ..runtime.counter_chat import get_counter_chat

    chat = get_counter_chat(runtime)
    try:
        listing = chat.list_threads_for_staff(by_actor=actor)
    except Exception:
        return []
    threads = listing.get("threads") or []
    managed = listing.get("managed_public_roles") or []
    out: list[dict[str, Any]] = []
    for m in managed:
        rname = str(m.get("name") or "")
        role_threads = [t for t in threads if t.get("public_role") == rname]
        out.append(
            {
                "name": rname,
                "label": str(m.get("label") or rname),
                "handler_mode": str(m.get("handler_mode") or "human"),
                "waiting_count": sum(1 for t in role_threads if t.get("status") == "WAITING_STAFF"),
                "open_count": sum(1 for t in role_threads if t.get("status") != "CLOSED"),
            }
        )
    return out


def handle_counter_ops(worker: Any, op: str, params: Mapping[str, Any]) -> dict[str, Any]:
    """Dispatch RFC-0012 ``counter_*`` operations strictly enforcing surface, RLS, and CRL boundaries."""
    from ..errors import GovernanceViolationError, NotFoundError, PermissionDeniedError
    from ..runtime.counter_chat import get_counter_chat

    if worker.surface == "mailbox":
        raise PermissionDeniedError(
            f"world_ops op={op!r} is forbidden on surface='mailbox'",
            code="MAILBOX_SURFACE_ONTOLOGY_FORBIDDEN",
        )
    chat = get_counter_chat(worker.runtime)
    pub_roles = worker.runtime.ontology.public_roles

    def _derive_server_target_rls() -> dict[str, str]:
        subj = str(params.get("target_subject_id") or "").strip()
        pooled = getattr(worker.runtime, "_pooled_runtime", None)
        if subj and pooled is not None:
            return {str(pooled.rls_tag_key): subj}
        return dict(worker.actor.rls_tags)

    def _resolve_public_role(raw_role: str | None) -> str:
        r = str(raw_role or "").strip()
        if not r and getattr(worker, "_public_role_filter", ""):
            r = str(worker._public_role_filter)
        if not r and len(pub_roles) == 1:
            r = next(iter(pub_roles))
        if not r:
            raise NotFoundError(
                f"请指定目标对外接待岗位（public_role），当前世界可用：{sorted(pub_roles.keys())}",
                code="UNKNOWN_PUBLIC_ROLE",
            )
        return r

    if op in ("counter_open_thread", "counter_send_message") or (
        op == "counter_list_threads" and worker.surface == "public"
    ):
        target_uri = str(params.get("target_world_uri") or worker.runtime.world_uri)
        target_disp = str(
            params.get("target_display_name")
            or getattr(worker, "_world_display_name", "")
            or worker._ontology_display_label()
        )
        target_rls = _derive_server_target_rls()
        caller_uri = str(params.get("caller_world_uri") or worker.actor.actor_id or "ext:visitor")
        caller_disp = str(params.get("caller_display_name") or "").strip() or "访客"

        if op == "counter_open_thread":
            pr = _resolve_public_role(params.get("public_role"))
            res = chat.open_thread(
                pr,
                target_world_uri=target_uri,
                target_rls_tags=target_rls,
                caller_world_uri=caller_uri,
                caller_display_name=caller_disp,
            )
            res["target_display_name"] = target_disp
            return res

        if op == "counter_send_message":
            tid = str(params.get("thread_id") or "").strip()
            msg = str(params.get("message") or "")
            if not tid:
                raise GovernanceViolationError("缺少对话线程编号（thread_id）", code="COUNTER_THREAD_NOT_FOUND")
            res = chat.send_caller_message(
                tid,
                msg,
                caller_world_uri=caller_uri,
                world_label=target_disp,
            )
            res["target_display_name"] = target_disp
            return res

        pr = _resolve_public_role(params.get("public_role"))
        res = chat.list_threads_for_caller(
            pr,
            target_world_uri=target_uri,
            target_rls_tags=target_rls,
            caller_world_uri=caller_uri,
            thread_id=str(params.get("thread_id") or "").strip() or None,
        )
        res["target_display_name"] = target_disp
        return res

    # Staff-side reception queue operations (strictly forbidden on surface='public' unless trusted society-console admin)
    society_console_admin = bool(params.get("_society_console_admin", False)) and op == "counter_set_mode"
    if worker.surface != "role" and not society_console_admin:
        raise PermissionDeniedError(
            f"外部访客禁止执行柜台内部接待操作 {op!r}",
            code="COUNTER_STAFF_FORBIDDEN",
        )

    if op == "counter_list_threads":
        return chat.list_threads_for_staff(
            by_actor=worker.actor,
            public_role=str(params.get("public_role") or "").strip() or None,
            thread_id=str(params.get("thread_id") or "").strip() or None,
        )

    if op == "counter_reply":
        tid = str(params.get("thread_id") or "").strip()
        msg = str(params.get("message") or "")
        if not tid:
            raise GovernanceViolationError("缺少对话线程编号（thread_id）", code="COUNTER_THREAD_NOT_FOUND")
        return chat.reply_as_staff(
            tid,
            msg,
            by_actor=worker.actor,
            sender_display_name=worker.actor_display_name or worker.actor.actor_id,
        )

    if op == "counter_set_mode":
        raw_pr = str(params.get("public_role") or "").strip()
        if not raw_pr:
            managed = managed_public_roles_for_actor(worker.runtime, worker.actor)
            if len(managed) == 1:
                raw_pr = str(managed[0]["name"])
        pr = _resolve_public_role(raw_pr)
        raw_mode = str(params.get("handler_mode") or "").strip().lower()
        if raw_mode not in ("ai", "human"):
            raise GovernanceViolationError(
                f"无效的接待模式 {raw_mode!r}，仅支持 'ai' 或 'human'",
                code="INVALID_HANDLER_MODE",
            )
        from ..dsl import Actor as _Actor
        eff_actor = (
            _Actor(actor_id="system:society_console", role="admin", rls_tags={}, unmasked=False)
            if society_console_admin
            else worker.actor
        )
        eff_rls = _derive_server_target_rls() if society_console_admin else worker.actor.rls_tags
        target_disp = str(
            params.get("target_display_name")
            or getattr(worker, "_world_display_name", "")
            or worker._ontology_display_label()
        )
        return chat.set_handler_mode(
            pr,
            raw_mode,  # type: ignore[arg-type]
            by_actor=eff_actor,
            target_rls_tags=eff_rls,
            thread_id=str(params.get("thread_id") or "").strip() or None,
            target_display_name=target_disp,
        )

    raise ValueError(f"Unsupported counter op: {op!r}")
