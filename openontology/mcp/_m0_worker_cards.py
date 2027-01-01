"""Card-projection builders extracted from ``_m0_worker.py`` (Layer C · MCP).

Keeps ``M0SessionWorker`` concise and well under Gate 5 anti-bloat ceilings while preserving
100% identical Role / Mailbox / Related-Tables / WorkItem-Receipt card payloads.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Mapping

from ..dsl import WorkItem
from ..runtime.counter_chat import get_counter_chat
from ..runtime.security import json_safe as _json_safe
from ._m0_worker_helpers import (
    infer_allowed_guard_states as _infer_allowed_guard_states,
    is_creation_method as _is_creation_method,
    managed_public_roles_for_actor as _managed_public_roles_for_actor,
    order_role_entities as _order_role_entities,
    resolve_workitem_payload_field_labels as _resolve_wi_payload_labels,
)
from ._workbench_dashboard import (
    build_role_dashboard as _build_role_dashboard,
    classify_action_style as _classify_action_style,
)
from .cards import CardActionIntent, CardExecution, build_mailbox_card, build_role_card

if TYPE_CHECKING:
    from ._m0_worker import M0SessionWorker


def _build_role_memory_section(w: "M0SessionWorker") -> dict[str, Any]:
    from ..runtime.memory_store import build_handbook_memory_section

    return build_handbook_memory_section(w.runtime, w.actor)


def build_mailbox_workbench_card(w: "M0SessionWorker") -> dict[str, Any]:
    target_name = w.actor.role
    aspec = w.runtime.ontology.agent_interfaces.get(target_name)
    active_items = [wi.to_dict() for wi in w.sdk.work_items.active(to_target=target_name)]
    my_aid = w.actor.actor_id
    name_to_id = w._actor_name_to_id_map()
    all_fmap = w._all_field_labels_map()
    flat_labels: dict[str, str] = {}
    for fld_map in all_fmap.values():
        for k, v in fld_map.items():
            if k not in flat_labels and v != k:
                flat_labels[k] = v
    pk_to_ent = w._domain_pk_to_entity()
    for wi in active_items:
        rschema = w._work_item_result_schema(wi)
        if rschema:
            wi["_result_schema"] = rschema
            wi["_result_field_labels"] = w._work_item_result_field_labels(wi)
        wi["_payload_field_labels"] = _resolve_wi_payload_labels(
            wi.get("payload") if isinstance(wi.get("payload"), Mapping) else None,
            flat_labels=flat_labels,
            all_field_labels_map=all_fmap,
            pk_to_entity=pk_to_ent,
        )
        claimed = str(wi.get("claimed_by") or "")
        assignee = w._infer_workitem_assignee_id(wi, name_to_id)
        if assignee and not wi.get("assignee_actor_id"):
            wi["assignee_actor_id"] = assignee
        if claimed == my_aid or (not claimed and assignee == my_aid):
            bucket = "mine"
        elif not claimed and not assignee:
            bucket = "pool"
        else:
            bucket = "others"
        wi["_bucket"] = bucket
        payload_obj = wi.get("payload") if isinstance(wi.get("payload"), Mapping) else {}
        prio = str(payload_obj.get("priority") or wi.get("priority") or "").lower()
        wi["_urgent"] = prio in ("urgent", "high") or "紧急" in str(wi.get("summary") or "")

    _bucket_rank = {"mine": 0, "pool": 1, "others": 2}
    active_items.sort(
        key=lambda item: (
            _bucket_rank.get(str(item.get("_bucket") or "pool"), 1),
            0 if item.get("status") == "IN_PROGRESS" else 1,
            0 if item.get("_urgent") else 1,
            str(item.get("created_at") or ""),
        )
    )
    history_items = [wi.to_dict() for wi in w.sdk.work_items.completed(to_target=target_name, only_mine=True)]
    for h in history_items:
        h["_result_field_labels"] = w._work_item_result_field_labels(h)
        h["_payload_field_labels"] = _resolve_wi_payload_labels(
            h.get("payload") if isinstance(h.get("payload"), Mapping) else None,
            flat_labels=flat_labels,
            all_field_labels_map=all_fmap,
            pk_to_entity=pk_to_ent,
        )
    history_items.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
    disp = w._display_label_from_doc(aspec.description if aspec else "", target_name)
    target_info = {
        "name": target_name,
        "display_name": disp,
        "description": aspec.description if aspec else target_name,
        "trust": aspec.trust if aspec else "organ",
        "protocol": aspec.protocol if aspec else "a2a/v1",
    }
    return build_mailbox_card(
        ontology=w.runtime.ontology.name,
        ontology_label=w._ontology_display_label(),
        session_id=w.session_id,
        mode="sandbox" if w.mode == "sandbox" else "live",
        clock_now=w._card_clock_now(),
        actor=w._card_actor(),
        target_info=target_info,
        inbox_items=_json_safe(active_items),
        history_items=_json_safe(history_items),
        field_labels=flat_labels,
        actor_labels=w._actor_labels_map(),
        role_labels=w._role_labels_map(),
    )


def build_role_workbench_card(w: "M0SessionWorker") -> dict[str, Any]:
    if w.surface == "mailbox":
        return build_mailbox_workbench_card(w)
    if w.surface == "public":
        write_ops, readonly_ops = w._public_surface_ops()
        pub_sops: list[dict[str, str]] = []
        pub_desc_parts: list[str] = []
        pub_roles_meta: list[dict[str, str]] = []
        chat_mgr = get_counter_chat(w.runtime)
        for rname, rspec in sorted(w.runtime.ontology.public_roles.items()):
            if w._public_role_filter and rname != w._public_role_filter:
                continue
            pub_roles_meta.append(
                {
                    "name": rname,
                    "label": w._display_label_from_doc(rspec.description, rname),
                    "description": rspec.description or rname,
                    "handler_mode": chat_mgr.get_handler_mode(rname, w.actor.rls_tags),
                }
            )
            if rspec.description:
                pub_desc_parts.append(rspec.description)
            for s in rspec.sops:
                pub_sops.append(
                    {
                        "name": s.name,
                        "trigger": s.trigger or "",
                        "instructions": s.instructions or "",
                    }
                )
        portal_title = w.actor_display_name if w._public_role_filter else "公开服务台"
        from ..runtime.memory_store import build_handbook_memory_section

        role_info = {
            "name": portal_title,
            "description": "；".join(pub_desc_parts)
            if pub_desc_parts
            else "对外开放服务入口：可直接通过自助服务表单提交，或联系柜台开启对话。",
            "public": True,
            "world_uri": w.runtime.world_uri,
            "world_display_name": w._world_display_name or w._ontology_display_label(),
            "public_roles": pub_roles_meta,
            "can_delegate_to": [],
            "sops": pub_sops,
            "institutional_memory": build_handbook_memory_section(w.runtime, w.actor),
        }
        card = build_role_card(
            ontology=w.runtime.ontology.name,
            ontology_label=w._ontology_display_label(),
            session_id=w.session_id,
            mode="sandbox" if w.mode == "sandbox" else "live",
            clock_now=w._card_clock_now(),
            actor=w._card_actor(),
            role_info=role_info,
            inbox_items=[],
            in_progress_count=0,
            write_ops=write_ops,
            readonly_ops=readonly_ops,
            entities=[],
        )
        card["title"] = f"{w._world_display_name or w._ontology_display_label()} · {portal_title}"
        return card

    role_spec = w.runtime.ontology.roles.get(w.actor.role)
    target_filter = None if w.actor.role == "admin" else w.actor.role
    active_items = [wi.to_dict() for wi in w.sdk.work_items.active(to_target=target_filter)]
    active_items.sort(key=lambda item: (0 if item.get("status") == "OPEN" else 1, str(item.get("created_at") or "")))
    in_prog_count = sum(1 for item in active_items if item.get("status") == "IN_PROGRESS")
    for wi in active_items:
        rschema = w._work_item_result_schema(wi)
        if rschema:
            wi["_result_schema"] = rschema
        links = w._work_item_payload_link_intents(wi)
        if links:
            wi["_extra_actions"] = [lnk.model_dump(mode="json") for lnk in links]

    reply_items_raw = [wi.to_dict() for wi in w.sdk.work_items.replies()]
    reply_items_raw.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
    pk_to_entity = w._domain_pk_to_entity()
    reply_items: list[dict[str, Any]] = []
    for rwi in reply_items_raw:
        payload_obj = rwi.get("payload") if isinstance(rwi.get("payload"), Mapping) else {}
        parent_terminal = False
        for pk_k, pk_v in payload_obj.items():
            if pk_k in pk_to_entity and pk_v not in (None, ""):
                ent_cls = w.runtime.ontology.entities.get(pk_to_entity[pk_k])
                if ent_cls is not None and ent_cls.__oo_transitions__:
                    try:
                        parent_obj = w.sdk.objects(ent_cls).get(pk_v)
                        if parent_obj is not None:
                            st_field = ent_cls.__oo_status_field__
                            cur_st = str(parent_obj.to_dict().get(st_field) or "")
                            if cur_st in ent_cls.__oo_transitions__ and len(ent_cls.__oo_transitions__[cur_st]) == 0:
                                parent_terminal = True
                                break
                    except Exception:
                        pass
        if parent_terminal:
            continue
        rwi["_result_field_labels"] = w._work_item_result_field_labels(rwi)
        links = w._work_item_payload_link_intents(rwi)
        if links:
            rwi["_extra_actions"] = [lnk.model_dump(mode="json") for lnk in links]
        reply_items.append(rwi)

    write_ops: list[dict[str, Any]] = []
    scheduled_names = set(w.runtime.ontology.schedules.keys())
    for tool in w.sdk.tools():
        aspec = w.runtime.ontology.actions.get(tool["name"])
        if aspec is not None:
            if aspec.name in scheduled_names or (aspec.roles and set(aspec.roles) <= {"ClockDaemon"}):
                continue
            if aspec.entity_cls is not None:
                continue
            if aspec.service_cls is not None:
                svc_s = w.runtime.ontology.services.get(aspec.service_cls.__name__)
                op_s = svc_s.operations.get(aspec.method_name or "") if svc_s else None
                if op_s is not None and (
                    op_s.ui_hidden
                    or (
                        op_s.public
                        and w.actor.role != "admin"
                        and (role_spec is None or aspec.name not in role_spec.allowed_actions)
                    )
                ):
                    continue
            if aspec.service_cls is not None and not _is_creation_method(aspec.method_name):
                req_fields = {k for k, f in aspec.params_model.model_fields.items() if f.is_required()}
                matched_pks = req_fields & set(pk_to_entity.keys())
                if matched_pks:
                    first_ent_name = pk_to_entity[next(iter(matched_pks))]
                    first_ent = w.runtime.ontology.entities.get(first_ent_name)
                    st_field = first_ent.__oo_status_field__ if first_ent is not None else "status"
                    if _infer_allowed_guard_states(aspec.fn, st_field, entity_name=first_ent_name) is not None:
                        continue
        kind = "service_op" if (aspec is not None and aspec.service_cls is not None) else "entity_action"
        in_schema = w._enrich_action_schema(tool["inputSchema"], aspec) if aspec is not None else tool["inputSchema"]
        req_conf = w._action_requires_confirm(aspec)
        write_ops.append(
            {
                "name": tool["name"],
                "kind": kind,
                "description": tool["description"],
                "requires_confirm": req_conf,
                "style": _classify_action_style(w.runtime.ontology, aspec),
                "input_schema": in_schema,
            }
        )

    readonly_ops: list[dict[str, Any]] = []
    scoped_ext_targets = {t for r in w.runtime.ontology.roles.values() for t in r.can_delegate_to}
    for sname, sspec in sorted(w.runtime.ontology.services.items()):
        svc_lbl = w._display_label_from_doc(sspec.description, sname)
        for oname, ospec in sorted(sspec.operations.items()):
            if not ospec.readonly or getattr(ospec, "ui_hidden", False) or getattr(ospec, "kpi", False):
                continue
            if not w.runtime.ontology.is_service_op_allowed(w.actor.role, sspec, ospec, role_spec=role_spec):
                continue
            readonly_ops.append(
                {
                    "service": sname,
                    "service_label": svc_lbl,
                    "operation": oname,
                    "display_label": w._display_label_from_doc(ospec.description, f"{svc_lbl}·{oname}"),
                    "kind": "internal_service",
                    "description": ospec.description,
                    "input_schema": w._enrich_readonly_schema(ospec.input_schema()),
                }
            )
    for sname, sspec in sorted(w.runtime.ontology.service_interfaces.items()):
        if (
            w.actor.role != "admin"
            and sname in scoped_ext_targets
            and (role_spec is None or sname not in role_spec.can_delegate_to)
        ):
            continue
        svc_lbl = w._display_label_from_doc(sspec.description, sname)
        for oname, ospec in sorted(sspec.operations.items()):
            if ospec.readonly:
                readonly_ops.append(
                    {
                        "service": sname,
                        "service_label": svc_lbl,
                        "operation": oname,
                        "display_label": w._display_label_from_doc(ospec.description, f"{svc_lbl}·{oname}"),
                        "kind": "external_service",
                        "description": ospec.description,
                        "input_schema": w._enrich_readonly_schema(ospec.input_schema()),
                    }
                )

    role_disp = (
        "系统管理员"
        if w.actor.role == "admin"
        else w._display_label_from_doc(role_spec.description if role_spec else "", w.actor.role)
    )
    role_info = {
        "name": w.actor.role,
        "display_name": role_disp,
        "description": role_spec.description if role_spec else "系统管理员（槽位绑定、外部智能体租约与全局运维管理）",
        "public": bool(role_spec.public) if role_spec else False,
        "world_uri": w.runtime.world_uri,
        "managed_public_roles": _managed_public_roles_for_actor(w.runtime, w.actor),
        "can_delegate_to": list(role_spec.can_delegate_to) if role_spec else [],
        "sops": [
            {"name": s.name, "trigger": s.trigger, "instructions": s.instructions}
            for s in (role_spec.sops if role_spec else ())
        ],
        "institutional_memory": _build_role_memory_section(w),
    }

    from ..dsl import BUILTIN_MEMORY_ENTITIES

    entity_labels_map = w._entity_labels_map()
    entity_counts: dict[str, int] = {}
    pending_summary: list[dict[str, Any]] = []
    has_wi_sub = any(n != "WorkItem" and issubclass(c, WorkItem) for n, c in w.runtime.ontology.entities.items())
    _steady_non_pending = frozenset(
        {
            "active", "normal", "enabled", "effective", "approved", "published",
            "good_standing", "posted", "cleared", "settled", "issued", "released",
            "fully_received", "pgi_posted", "bom_active", "mat_active", "mo_settled",
            "cst_posted", "lot_released", "signed", "paid", "completed", "fulfilled",
            "delivered", "available",
        }
    )
    _actionable_pending_tokens = frozenset(
        {
            "open", "pending", "draft", "in_progress", "submitted", "waiting",
            "review", "pending_approval", "pending_review", "dispatched", "assigned",
            "new", "unpaid", "requested", "created", "queued", "preparing",
        }
    )
    for ename, ecls in sorted(w.runtime.ontology.entities.items()):
        if ename in BUILTIN_MEMORY_ENTITIES:
            continue
        if ename == "WorkItem" and has_wi_sub:
            continue
        try:
            cnt_res = w.sdk.objects(ecls).aggregate(total=("*", "count"))
            total_c = int(cnt_res.get("total") or 0)
        except Exception:
            total_c = 0
        if ename == "WorkItemGroup" and total_c == 0 and not any(
            an.startswith("WorkItemGroup.") for an in (role_spec.allowed_actions if role_spec is not None else ())
        ):
            continue
        entity_counts[ename] = total_c
        if ecls.__oo_transitions__ and not issubclass(ecls, WorkItem) and ename != "WorkItemGroup" and total_c > 0:
            transitions = ecls.__oo_transitions__
            all_targets = {dst for dsts in transitions.values() for dst in dsts}
            init_states = [st for st in transitions if st not in all_targets and len(transitions[st]) > 0]
            if not init_states:
                init_states = [next(iter(transitions))]
            st_field = ecls.__oo_status_field__
            st_lbl_map = getattr(ecls, "__oo_state_labels__", {}) or {}
            entity_kind = w.runtime.ontology.resolve_entity_kind(ename)
            cand_states = [s for s in transitions if transitions.get(s) and str(s).lower() not in _steady_non_pending]
            if entity_kind == "master":
                cand_states = [
                    s
                    for s in cand_states
                    if str(s).lower() in _actionable_pending_tokens
                    or str(st_lbl_map.get(s) or "").startswith(("待", "未", "草稿", "审核", "审批"))
                ]
            picked = [s for s in init_states if s in cand_states] + [s for s in cand_states if s not in init_states]
            for wf_st in picked:
                try:
                    p_res = w.sdk.objects(ecls).where(**{st_field: wf_st}).aggregate(c=("*", "count"))
                    p_cnt = int(p_res.get("c") or 0)
                except Exception:
                    p_cnt = 0
                if p_cnt > 0:
                    st_lbl_zh = str(st_lbl_map.get(wf_st) or "")
                    st_low = str(wf_st).lower()
                    is_actionable_pending = bool(
                        st_low in _actionable_pending_tokens
                        or st_lbl_zh.startswith(("待", "未", "草稿", "审核", "审批", "处理中", "已派", "已提", "已受", "异常", "挂起"))
                    )
                    pending_summary.append(
                        {
                            "entity": ename,
                            "entity_label": entity_labels_map.get(ename) or ename,
                            "status_field": st_field,
                            "status": wf_st,
                            "status_label": st_lbl_zh,
                            "count": p_cnt,
                            "is_pending": is_actionable_pending,
                        }
                    )

    flat_field_labels = w._all_flat_field_labels()
    role_entities = _order_role_entities(
        w.runtime.ontology,
        role_spec,
        [n for n in sorted(w.runtime.ontology.entities) if n in entity_counts],
    )
    entity_kinds_map = {
        n: k
        for n in role_entities
        if (k := w.runtime.ontology.resolve_entity_kind(n)) is not None
    }
    entity_modules_map = {
        n: w.runtime.ontology.entity_modules[n]
        for n in role_entities
        if n in w.runtime.ontology.entity_modules
    }
    module_labels_map = {mname: mspec.label for mname, mspec in w.runtime.ontology.modules.items()}
    dashboard_payload = _build_role_dashboard(
        w,
        role_spec,
        write_ops=write_ops,
        readonly_ops=readonly_ops,
        role_entities=role_entities,
        entity_labels=entity_labels_map,
        entity_counts=entity_counts,
        entity_kinds=entity_kinds_map,
        inbox_items=active_items,
        reply_items=_json_safe(reply_items[:20]),
    )
    return build_role_card(
        ontology=w.runtime.ontology.name,
        ontology_label=w._ontology_display_label(),
        session_id=w.session_id,
        mode="sandbox" if w.mode == "sandbox" else "live",
        clock_now=w._card_clock_now(),
        actor=w._card_actor(),
        role_info=role_info,
        inbox_items=_json_safe(active_items),
        in_progress_count=in_prog_count,
        reply_items=_json_safe(reply_items[:20]),
        write_ops=write_ops,
        readonly_ops=readonly_ops,
        entities=role_entities,
        entity_labels=entity_labels_map,
        dashboard=dashboard_payload,
        entity_counts=entity_counts,
        entity_kinds=entity_kinds_map,
        entity_modules=entity_modules_map,
        module_labels=module_labels_map,
        pending_summary=pending_summary,
        role_display_name=role_disp,
        actor_labels=w._actor_labels_map(),
        role_labels=w._role_labels_map(),
        field_labels=flat_field_labels,
    )


def build_related_tables(w: "M0SessionWorker", actual_cls: type[Any], pk_val: Any) -> list[dict[str, Any]]:
    """Discover reverse Ref[T] child entities for ``actual_cls`` and query them under RLS."""
    if w.surface == "public" or pk_val is None or str(pk_val) == "":
        return []
    target_names = {
        cls.__name__
        for cls in actual_cls.__mro__
        if isinstance(cls, type) and cls.__name__ in w.runtime.ontology.entities and cls.__name__ != "WorkItem"
    }
    if not target_names:
        return []

    tables: list[dict[str, Any]] = []
    skip_cols = {"rls_scope", "payload", "result_payload", "_entity_type"}
    for child_name, child_cls in sorted(w.runtime.ontology.entities.items()):
        if child_name == "WorkItem":
            continue
        for fname, fmeta in child_cls.__oo_fields__.items():
            ref_t = fmeta.ref_target.__name__ if isinstance(fmeta.ref_target, type) else fmeta.ref_target
            if not ref_t or str(ref_t) not in target_names:
                continue
            inherited_same = False
            for base in child_cls.__mro__[1:]:
                if (
                    isinstance(base, type)
                    and base.__name__ in w.runtime.ontology.entities
                    and base.__name__ != "WorkItem"
                ):
                    bmeta = base.__oo_fields__.get(fname)
                    if bmeta is not None:
                        b_ref = bmeta.ref_target.__name__ if isinstance(bmeta.ref_target, type) else bmeta.ref_target
                        if str(b_ref) == str(ref_t):
                            inherited_same = True
                            break
            if inherited_same:
                continue

            try:
                proxies = w.sdk.objects(child_cls).where(**{fname: pk_val}).limit(20).all()
            except Exception:
                continue
            raw_rows = _json_safe([p.to_dict() for p in proxies])
            child_masked = child_cls.__oo_masked__
            is_wi_child = issubclass(child_cls, WorkItem)
            wi_plumbing = (
                {"reply_role", "operation", "from_role", "to_target", "assignee_actor_id", "created_at"}
                if is_wi_child
                else set()
            )
            child_cols = [
                {
                    "name": cf,
                    "label": str(cm.description or "").strip() or w._COMMON_FIELD_ZH.get(cf, cf),
                    "type": str(cm.base_type.__name__ if isinstance(cm.base_type, type) else cm.base_type),
                    "masked": cf in child_masked,
                    "ref_target": cm.ref_target.__name__ if isinstance(cm.ref_target, type) else cm.ref_target,
                    **({"choice_labels": dict(cm.choice_labels)} if getattr(cm, "choice_labels", None) else {}),
                }
                for cf, cm in child_cls.__oo_fields__.items()
                if cf != fname and cf not in skip_cols and cf not in wi_plumbing
            ]
            st_idx = next((i for i, c in enumerate(child_cols) if c["name"] == "status"), None)
            if st_idx is not None and st_idx > 1:
                child_cols.insert(1, child_cols.pop(st_idx))
            safe_rows = [
                dict(r) if w.actor.unmasked else {k: ("***" if k in child_masked else v) for k, v in r.items()}
                for r in raw_rows
            ]
            child_ref_labels = w._resolve_ref_labels_for_rows(child_cls, safe_rows)
            if is_wi_child:
                act_lbls = w._actor_labels_map()
                if act_lbls:
                    child_ref_labels["claimed_by"] = act_lbls
                    child_ref_labels["assignee_actor_id"] = act_lbls
                if any(isinstance(r.get("result_payload"), Mapping) and r.get("result_payload") for r in raw_rows):
                    def _fmt_rp_val(v: Any) -> str:
                        if v is True:
                            return "是"
                        if v is False:
                            return "否"
                        if isinstance(v, Mapping) and "attachment_id" in v and "filename" in v:
                            return f"📎 {v['filename']}"
                        if isinstance(v, list):
                            return "、".join(_fmt_rp_val(x) for x in v)
                        return str(v)

                    child_cols.append({"name": "_receipt_summary", "label": "回执详情", "type": "str", "masked": False, "ref_target": None})
                    for sr, rr in zip(safe_rows, raw_rows):
                        rp = rr.get("result_payload")
                        if isinstance(rp, Mapping) and rp:
                            rf_labels = w._work_item_result_field_labels(rr)
                            sr["_receipt_summary"] = " · ".join(
                                f"{rf_labels.get(k, k)}：{_fmt_rp_val(v)}"
                                for k, v in rp.items() if v not in (None, "", {}, [])
                            )
                        else:
                            sr["_receipt_summary"] = ""
                base_wi_fields = set(WorkItem.__oo_fields__.keys())
                pk_cname = child_cls.primary_key_name()

                def _wi_col_rank(col: Mapping[str, Any]) -> tuple[int, int]:
                    cn = str(col["name"])
                    if cn == pk_cname:
                        return (0, 0)
                    if cn == "status":
                        return (1, 0)
                    if cn not in base_wi_fields and cn != "_receipt_summary":
                        return (2, 0)
                    if cn == "claimed_by":
                        return (3, 0)
                    if cn == "resolution":
                        return (4, 0)
                    if cn == "_receipt_summary":
                        return (5, 0)
                    if cn == "summary":
                        return (7, 0)
                    return (6, 0)

                child_cols.sort(key=_wi_col_rank)
            tables.append(
                {
                    "entity_type": child_name,
                    "label": w._entity_display_label(child_cls),
                    "ref_field": fname,
                    "ref_field_label": str(fmeta.description or "").strip() or fname,
                    "primary_key_field": child_cls.primary_key_name(),
                    "columns": child_cols,
                    "rows": safe_rows,
                    "count": len(safe_rows),
                    "ref_labels": child_ref_labels,
                    "state_labels": dict(getattr(child_cls, "__oo_state_labels__", {}) or {}),
                }
            )
    ent_tab_counts: dict[str, int] = {}
    for t in tables:
        ent_tab_counts[t["entity_type"]] = ent_tab_counts.get(t["entity_type"], 0) + 1
    for t in tables:
        if ent_tab_counts.get(t["entity_type"], 0) > 1:
            flbl = str(t.get("ref_field_label") or t.get("ref_field") or "").strip()
            if flbl:
                t["label"] = f"{t['label']}（{flbl}）"
    tables.sort(key=lambda t: (0 if t["count"] > 0 else 1, t["entity_type"], t["ref_field"]))
    return tables


def collect_work_item_receipts(w: "M0SessionWorker", actual_cls: type[Any], pk_val: Any) -> list[dict[str, Any]]:
    """Collect completed/rejected child WorkItem receipts linked to this Entity."""
    if w.surface == "public" or issubclass(actual_cls, WorkItem) or pk_val is None or str(pk_val) == "":
        return []
    target_names = {
        cls.__name__
        for cls in actual_cls.__mro__
        if isinstance(cls, type) and cls.__name__ in w.runtime.ontology.entities and cls.__name__ != "WorkItem"
    }
    if not target_names:
        return []
    act_lbls = w._actor_labels_map()
    role_lbls = w._role_labels_map()
    flat_fld_labels: dict[str, str] = {}
    for fld_map in w._all_field_labels_map().values():
        for k, v in fld_map.items():
            if k not in flat_fld_labels and v != k:
                flat_fld_labels[k] = v

    def _wi_sort_key(row: Mapping[str, Any]) -> tuple[str, tuple[tuple[int, Any], ...]]:
        ts = str(row.get("updated_at") or row.get("created_at") or "")
        return (ts, tuple((1, int(t)) if t.isdigit() else (0, t) for t in re.split(r"(\d+)", str(row.get("item_id") or ""))))

    receipts: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for child_name, child_cls in sorted(w.runtime.ontology.entities.items()):
        if child_name == "WorkItem" or not issubclass(child_cls, WorkItem):
            continue
        for fname, fmeta in child_cls.__oo_fields__.items():
            ref_t = fmeta.ref_target.__name__ if isinstance(fmeta.ref_target, type) else fmeta.ref_target
            if not ref_t or str(ref_t) not in target_names:
                continue
            try:
                proxies = w.sdk.objects(child_cls).where(**{fname: pk_val}).limit(20).all()
            except Exception:
                continue
            latest_by_tgt: dict[str, dict[str, Any]] = {}
            for proxy in proxies:
                row = _json_safe(proxy.to_dict())
                to_tgt = str(row.get("to_target") or "")
                prev = latest_by_tgt.get(to_tgt)
                if prev is None or _wi_sort_key(row) > _wi_sort_key(prev):
                    latest_by_tgt[to_tgt] = row
            for row in latest_by_tgt.values():
                iid, st = str(row.get("item_id") or ""), str(row.get("status") or "")
                if not iid or iid in seen_ids or st not in ("COMPLETED", "REJECTED"):
                    continue
                rp = row.get("result_payload") if isinstance(row.get("result_payload"), Mapping) else {}
                res_text = str(row.get("resolution") or "").strip()
                if not rp and not res_text:
                    continue
                seen_ids.add(iid)
                rf_labels = w._work_item_result_field_labels(row)
                fields_out = [
                    {"key": str(rk), "label": str(rf_labels.get(str(rk)) or flat_fld_labels.get(str(rk)) or rk), "value": rv}
                    for rk, rv in rp.items()
                    if rv not in (None, "", {}, [])
                ]
                claimed, to_tgt = str(row.get("claimed_by") or ""), str(row.get("to_target") or "")
                receipts.append(
                    {
                        "item_id": iid,
                        "status": st,
                        "to_target": to_tgt,
                        "to_target_label": str(role_lbls.get(to_tgt) or to_tgt),
                        "claimed_by": claimed,
                        "claimed_by_label": str(act_lbls.get(claimed) or ""),
                        "resolution": res_text,
                        "fields": fields_out,
                        "raw_result_payload": dict(rp),
                        "created_at": str(row.get("created_at") or ""),
                        "updated_at": str(row.get("updated_at") or ""),
                    }
                )
    receipts.sort(key=_wi_sort_key, reverse=True)
    return receipts


def work_item_card_extras(
    w: "M0SessionWorker",
    ecls: type[Any],
    item: Mapping[str, Any] | None,
) -> tuple[str | None, list[CardActionIntent]]:
    if not issubclass(ecls, WorkItem) or item is None:
        return None, []
    direct_ref_fields = {
        fname
        for fname, fmeta in ecls.__oo_fields__.items()
        if fmeta.ref_target and item.get(fname) not in (None, "")
    }
    extras: list[CardActionIntent] = w._work_item_payload_link_intents(item, exclude_keys=direct_ref_fields)

    to_target = str(item.get("to_target") or "")
    status = str(item.get("status") or "")
    item_id = str(item.get("item_id") or "")
    if w.actor.role == "admin" or not to_target or w.actor.role == to_target:
        return None, extras
    if status not in ("OPEN", "IN_PROGRESS"):
        return None, extras

    to_target_disp = w._role_labels_map().get(to_target, to_target)
    notice = (
        f"当前协作待办已指派给「{to_target_disp}」处理，本岗位无权直接开工、完成或驳回；"
        "请返回关联业务单据操作，或等待对方回传。"
    )
    if w.mode == "sandbox" and to_target in w.runtime.ontology.agent_interfaces and item_id:
        notice += "（当前为沙盘模式，可使用下方「沙盘模拟外部回执」演练对方反馈。）"
        if status == "OPEN":
            extras.append(
                CardActionIntent(
                    id=f"sim_start_{item_id}",
                    label=f"🧪 沙盘模拟「{to_target_disp}」接单开工",
                    style="secondary",
                    execution=CardExecution(
                        tool="work_items",
                        params={"session_id": w.session_id, "op": "sandbox_simulate_start", "item_id": item_id},
                    ),
                    fallback_prompt=f"在沙盘模式下模拟 {to_target} 接单开工 {item_id}",
                )
            )
        extras.append(
            CardActionIntent(
                id=f"sim_complete_{item_id}",
                label=f"🧪 沙盘模拟「{to_target}」回传完成回执",
                style="primary",
                execution=CardExecution(
                    tool="work_items",
                    params={"session_id": w.session_id, "op": "sandbox_simulate_complete", "item_id": item_id},
                ),
                fallback_prompt=f"在沙盘模式下模拟 {to_target} 回传完成回执 {item_id}",
                requires_confirm=True,
            )
        )
        extras.append(
            CardActionIntent(
                id=f"sim_reject_{item_id}",
                label=f"🧪 沙盘模拟「{to_target}」拒单",
                style="danger",
                execution=CardExecution(
                    tool="work_items",
                    params={"session_id": w.session_id, "op": "sandbox_simulate_reject", "item_id": item_id},
                ),
                fallback_prompt=f"在沙盘模式下模拟 {to_target} 拒单 {item_id}",
                requires_confirm=True,
            )
        )
    return notice, extras
