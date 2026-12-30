"""Deterministic M0 DSH 3-Card JSON Protocol builders (RFC-0003 · ``oo.card/v1``).

Pure Layer 1 projection builders:
* Consumes ONLY governed runtime/OSDK data (never LLM-fabricated numbers or states).
* Produces validated ``CardEnvelope`` JSON payloads for the 3 M0 human-operator cards:
  1. ``role``    -- Human Role workbench (identity, RLS tags, SOPs, WorkItem inbox, shortcuts)
  2. ``entity``  -- Entity detail (FSM + masked badges + refs + available actions) / table / aggregate
  3. ``service`` -- Readonly Service results, forms, dry_run Before/After Diff preview, commit/reject receipts
"""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any, Literal, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field

from ..dsl import compute_diff_hash


CARD_SCHEMA_VERSION = "oo.card/v1"


class CardActor(BaseModel):
    model_config = ConfigDict(frozen=True)

    actor_id: str
    role: str
    display_name: str = ""
    actor_type: Literal["human", "agent"] = "human"
    rls_tags: dict[str, str] = Field(default_factory=dict)
    rls_labels: dict[str, str] = Field(default_factory=dict)
    rls_value_labels: dict[str, str] = Field(default_factory=dict)


class CardExecution(BaseModel):
    model_config = ConfigDict(frozen=True)

    tool: str
    params: dict[str, Any] = Field(default_factory=dict)
    params_hash: str | None = None


class CardActionIntent(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    label: str
    style: Literal["primary", "secondary", "danger"] = "secondary"
    execution: CardExecution | None = None
    fallback_prompt: str = ""
    requires_confirm: bool = False


class CardEnvelope(BaseModel):
    """Unified RFC-0003 ``oo.card/v1`` card envelope."""

    model_config = ConfigDict(frozen=True, populate_by_name=True)

    schema_version: Literal["oo.card/v1"] = Field(default=CARD_SCHEMA_VERSION, alias="schema")
    card_type: Literal["role", "entity", "service", "mailbox"]
    card_id: str
    ontology: str
    session_id: str
    mode: Literal["live", "sandbox"]
    clock_now: str
    actor: CardActor
    title: str
    subtitle: str = ""
    payload: dict[str, Any]
    interactions: list[CardActionIntent] = Field(default_factory=list)

    def to_card_dict(self) -> dict[str, Any]:
        return self.model_dump(by_alias=True, mode="json")


def compute_params_hash(action_name: str, params: Mapping[str, Any]) -> str:
    """Compute a deterministic SHA-256 digest binding an action name and its exact parameters."""
    canonical = json.dumps(
        {"action": str(action_name), "params": dict(params)},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    return f"sha256:{digest}"


def _format_rls_subtitle(ontology: str, rls_tags: Mapping[str, str], mode: str) -> str:
    parts = [ontology]
    if rls_tags:
        parts.append(", ".join(f"{k}={v}" for k, v in sorted(rls_tags.items())))
    parts.append("SANDBOX" if mode == "sandbox" else "LIVE")
    return " · ".join(parts)


_FILTER_VALUE_ZH: dict[str, str] = {
    "open": "待处理",
    "in_progress": "处理中",
    "completed": "已完成",
    "rejected": "已驳回",
    "cancelled": "已取消",
    "draft": "草稿",
    "pending": "待处理",
    "confirmed": "已确认",
    "approved": "已批准",
    "active": "生效中",
    "urgent": "紧急",
    "normal": "普通",
    "low": "低",
    "high": "高",
    "OPEN": "待处理",
    "IN_PROGRESS": "处理中",
    "COMPLETED": "已完成",
    "REJECTED": "已退回",
    "CANCELLED": "已取消",
}


def _clean_actor_label(actor_id: str, display_name: str = "", role_labels: Mapping[str, str] | None = None) -> str:
    if display_name and display_name.strip():
        return display_name.strip()
    raw = str(actor_id or "").strip()
    if not raw:
        return ""
    r_lbls = role_labels or {}
    if raw.startswith("agent:"):
        tail = raw.split(":", 1)[1]
        return f"{r_lbls.get(tail, tail)}（智能助手）"
    for pfx in ("m0:", "human:", "organ:", "mailbox:", "agent_ext:"):
        if raw.startswith(pfx):
            tail = raw.split(":", 1)[1]
            return str(r_lbls.get(tail, tail))
    return raw


def _short_zh_action_label(target_name: str, description: str | None) -> str:
    desc = str(description or "").strip()
    if desc and any("\u4e00" <= ch <= "\u9fff" for ch in desc):
        head = desc.splitlines()[0].strip()
        for sep in ("：", ":", "。", "，", ",", "；", ";"):
            if sep in head:
                head = head.split(sep, 1)[0].strip()
        if head:
            return head[:18] + ("…" if len(head) > 18 else "")
    return target_name


def build_role_card(
    *,
    ontology: str,
    session_id: str,
    mode: Literal["live", "sandbox"],
    clock_now: str,
    actor: CardActor,
    role_info: Mapping[str, Any],
    inbox_items: Sequence[Mapping[str, Any]],
    in_progress_count: int | None = None,
    reply_items: Sequence[Mapping[str, Any]] = (),
    write_ops: Sequence[Mapping[str, Any]] = (),
    readonly_ops: Sequence[Mapping[str, Any]] = (),
    entities: Sequence[str] = (),
    entity_labels: Mapping[str, str] | None = None,
    entity_counts: Mapping[str, int] | None = None,
    entity_kinds: Mapping[str, str] | None = None,
    entity_modules: Mapping[str, str] | None = None,
    module_labels: Mapping[str, str] | None = None,
    pending_summary: Sequence[Mapping[str, Any]] = (),
    role_display_name: str = "",
    actor_labels: Mapping[str, str] | None = None,
    role_labels: Mapping[str, str] | None = None,
    field_labels: Mapping[str, str] | None = None,
    ontology_label: str = "",
    dashboard: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a ``role`` human-operator workbench card (RFC-0003 §3.1)."""
    formatted_items: list[dict[str, Any]] = []
    open_seen = 0
    in_prog_seen = 0
    for wi in inbox_items:
        iid = str(wi.get("item_id") or "")
        st = str(wi.get("status") or "OPEN")
        if st == "OPEN":
            open_seen += 1
        elif st == "IN_PROGRESS":
            in_prog_seen += 1
        wi_actions = [
            CardActionIntent(
                id=f"get_{iid}",
                label="查看详情",
                style="secondary",
                execution=CardExecution(
                    tool="work_items",
                    params={"session_id": session_id, "op": "get", "item_id": iid},
                ),
                fallback_prompt=f"查看待办 {iid} 详情",
            ).model_dump(mode="json"),
        ]
        claimed_by = str(wi.get("claimed_by") or "")
        assignee_actor_id = str(wi.get("assignee_actor_id") or "")
        is_owner = (
            actor.role == "admin"
            or (not claimed_by)
            or (claimed_by == actor.actor_id)
            or (claimed_by.startswith("agent:") and not actor.actor_id.startswith("agent:"))
        )
        can_claim = (
            actor.role == "admin"
            or (not assignee_actor_id)
            or (assignee_actor_id == actor.actor_id)
        )
        if st == "OPEN" and can_claim:
            wi_actions.append(
                CardActionIntent(
                    id=f"start_{iid}",
                    label="开始处理",
                    style="primary",
                    execution=CardExecution(
                        tool="work_items",
                        params={"session_id": session_id, "op": "start", "item_id": iid},
                    ),
                    fallback_prompt=f"开始处理待办 {iid}",
                ).model_dump(mode="json")
            )
        elif st == "IN_PROGRESS" and is_owner:
            wi_actions.append(
                CardActionIntent(
                    id=f"complete_{iid}",
                    label="标记完成",
                    style="primary",
                    execution=CardExecution(
                        tool="work_items",
                        params={"session_id": session_id, "op": "complete", "item_id": iid},
                    ),
                    fallback_prompt=f"完成待办 {iid} 并填写处理说明",
                    requires_confirm=True,
                ).model_dump(mode="json")
            )
            wi_actions.append(
                CardActionIntent(
                    id=f"reject_{iid}",
                    label="驳回",
                    style="danger",
                    execution=CardExecution(
                        tool="work_items",
                        params={"session_id": session_id, "op": "reject", "item_id": iid},
                    ),
                    fallback_prompt=f"驳回待办 {iid} 并填写驳回原因",
                    requires_confirm=True,
                ).model_dump(mode="json")
            )
            if claimed_by:
                wi_actions.append(
                    CardActionIntent(
                        id=f"release_{iid}",
                        label="释放待办",
                        style="secondary",
                        execution=CardExecution(
                            tool="work_items",
                            params={"session_id": session_id, "op": "release", "item_id": iid},
                        ),
                        fallback_prompt=f"释放已认领待办 {iid} 回到岗位队列",
                    ).model_dump(mode="json")
                )
        if isinstance(wi.get("_extra_actions"), list):
            wi_actions.extend(wi["_extra_actions"])
        act_lbls = actor_labels or {}
        r_lbls = role_labels or {}
        from_r = str(wi.get("from_role") or "")
        formatted_items.append(
            {
                "item_id": iid,
                "from_role": from_r,
                "from_role_label": str(r_lbls.get(from_r) or ""),
                "assignee_actor_id": assignee_actor_id,
                "assignee_label": str(act_lbls.get(assignee_actor_id) or _clean_actor_label(assignee_actor_id, "", r_lbls)),
                "claimed_by": claimed_by,
                "claimed_by_label": str(act_lbls.get(claimed_by) or _clean_actor_label(claimed_by, "", r_lbls)),
                "operation": str(wi.get("operation") or ""),
                **({"operation_label": str(wi["operation_label"])} if wi.get("operation_label") else {}),
                "summary": str(wi.get("summary") or ""),
                "status": st,
                "created_at": str(wi.get("created_at") or ""),
                "payload": dict(wi.get("payload") or {}),
                "result_schema": wi.get("_result_schema"),
                "actions": wi_actions,
            }
        )

    formatted_replies: list[dict[str, Any]] = []
    act_lbls = actor_labels or {}
    r_lbls = role_labels or {}
    for rwi in reply_items:
        riid = str(rwi.get("item_id") or "")
        r_claimed = str(rwi.get("claimed_by") or "")
        r_target = str(rwi.get("to_target") or "")
        r_actions: list[dict[str, Any]] = [
            CardActionIntent(
                id=f"get_reply_{riid}",
                label="查看回执详情",
                style="secondary",
                execution=CardExecution(
                    tool="work_items",
                    params={"session_id": session_id, "op": "get", "item_id": riid},
                ),
                fallback_prompt=f"查看待办回执 {riid}",
            ).model_dump(mode="json")
        ]
        if isinstance(rwi.get("_extra_actions"), list):
            r_actions.extend(rwi["_extra_actions"])
        formatted_replies.append(
            {
                "item_id": riid,
                "to_target": r_target,
                "to_target_label": str(r_lbls.get(r_target) or ""),
                "claimed_by": r_claimed,
                "claimed_by_label": str(act_lbls.get(r_claimed) or _clean_actor_label(r_claimed, "", r_lbls)),
                "operation": str(rwi.get("operation") or ""),
                "summary": str(rwi.get("summary") or ""),
                "status": str(rwi.get("status") or ""),
                "resolution": str(rwi.get("resolution") or ""),
                "result_payload": dict(rwi.get("result_payload") or {}),
                "result_field_labels": dict(rwi.get("_result_field_labels") or {}),
                "payload": dict(rwi.get("payload") or {}),
                "actions": r_actions,
            }
        )

    eff_in_progress = in_prog_seen if in_progress_count is None else max(int(in_progress_count), in_prog_seen)
    disp_role = str(role_display_name or role_info.get("display_name") or actor.role).strip()
    actor_disp = _clean_actor_label(actor.actor_id, actor.display_name, role_labels)
    env = CardEnvelope(
        card_type="role",
        card_id=f"card_role_{uuid.uuid4().hex[:8]}",
        ontology=ontology,
        session_id=session_id,
        mode=mode,
        clock_now=clock_now,
        actor=actor,
        title=f"{disp_role} · 上岗工作台",
        subtitle=f"操作员：{actor_disp}",
        payload={
            "ontology_label": ontology_label,
            "role_labels": dict(r_lbls),
            "field_labels": dict(field_labels or {}),
            "role": dict(role_info),
            "pending_summary": [dict(x) for x in pending_summary],
            "inbox": {
                "open_count": open_seen,
                "in_progress_count": eff_in_progress,
                "items": formatted_items,
            },
            "replies": formatted_replies,
            "shortcuts": {
                "write_ops": list(write_ops),
                "readonly_ops": list(readonly_ops),
                "entities": list(entities),
                "entity_labels": dict(entity_labels or {}),
                "entity_counts": dict(entity_counts or {}),
                **({"entity_kinds": dict(entity_kinds)} if entity_kinds else {}),
                **({"entity_modules": dict(entity_modules)} if entity_modules else {}),
                **({"module_labels": dict(module_labels)} if module_labels else {}),
            },
            **({"dashboard": dict(dashboard)} if dashboard else {}),
        },
        interactions=[],
    )
    return env.to_card_dict()


def build_mailbox_card(
    *,
    ontology: str,
    session_id: str,
    mode: Literal["live", "sandbox"],
    clock_now: str,
    actor: CardActor,
    target_info: Mapping[str, Any],
    inbox_items: Sequence[Mapping[str, Any]],
    history_items: Sequence[Mapping[str, Any]] = (),
    field_labels: Mapping[str, str] | None = None,
    actor_labels: Mapping[str, str] | None = None,
    role_labels: Mapping[str, str] | None = None,
    ontology_label: str = "",
) -> dict[str, Any]:
    """Build the 4th M0 card: ontology-unaware ``mailbox`` card for ``AgentInterface(organ)`` (A2A Task).

    Strictly encapsulates internal domain entities/actions: exposes ONLY pure A2A ``WorkItem`` envelopes
    (summary, payload, optional ``__result_model__`` receipt schema) and claim/release/complete/reject controls.
    """
    formatted_active: list[dict[str, Any]] = []
    open_seen = 0
    in_prog_seen = 0
    for wi in inbox_items:
        iid = str(wi.get("item_id") or "")
        st = str(wi.get("status") or "OPEN")
        if st == "OPEN":
            open_seen += 1
        elif st == "IN_PROGRESS":
            in_prog_seen += 1
        claimed_by = str(wi.get("claimed_by") or "")
        assignee_actor_id = str(wi.get("assignee_actor_id") or "")
        is_owner = (
            (not claimed_by)
            or (claimed_by == actor.actor_id)
            or (claimed_by.startswith("agent:") and not actor.actor_id.startswith("agent:"))
        )
        can_claim = (not assignee_actor_id) or (assignee_actor_id == actor.actor_id)
        wi_actions: list[dict[str, Any]] = []
        if st == "OPEN" and can_claim:
            wi_actions.append(
                CardActionIntent(
                    id=f"mb_start_{iid}",
                    label="认领开始",
                    style="primary",
                    execution=CardExecution(
                        tool="work_items",
                        params={"session_id": session_id, "op": "start", "item_id": iid},
                    ),
                    fallback_prompt=f"认领并开始处理任务 {iid}",
                ).model_dump(mode="json")
            )
            wi_actions.append(
                CardActionIntent(
                    id=f"mb_reject_open_{iid}",
                    label="拒单退回",
                    style="danger",
                    execution=CardExecution(
                        tool="work_items",
                        params={"session_id": session_id, "op": "reject", "item_id": iid},
                    ),
                    fallback_prompt=f"拒单退回任务 {iid}",
                    requires_confirm=True,
                ).model_dump(mode="json")
            )
        elif st == "IN_PROGRESS" and is_owner:
            wi_actions.append(
                CardActionIntent(
                    id=f"mb_complete_{iid}",
                    label="提交处理回执",
                    style="primary",
                    execution=CardExecution(
                        tool="work_items",
                        params={"session_id": session_id, "op": "complete", "item_id": iid},
                    ),
                    fallback_prompt=f"提交任务 {iid} 的完成回执",
                    requires_confirm=True,
                ).model_dump(mode="json")
            )
            wi_actions.append(
                CardActionIntent(
                    id=f"mb_reject_{iid}",
                    label="拒单退回",
                    style="danger",
                    execution=CardExecution(
                        tool="work_items",
                        params={"session_id": session_id, "op": "reject", "item_id": iid},
                    ),
                    fallback_prompt=f"拒单退回任务 {iid}",
                    requires_confirm=True,
                ).model_dump(mode="json")
            )
            if claimed_by:
                wi_actions.append(
                    CardActionIntent(
                        id=f"mb_release_{iid}",
                        label="释放回池",
                        style="secondary",
                        execution=CardExecution(
                            tool="work_items",
                            params={"session_id": session_id, "op": "release", "item_id": iid},
                        ),
                        fallback_prompt=f"释放任务 {iid} 回到公共派单池",
                    ).model_dump(mode="json")
                )
        mb_act_lbls = actor_labels or {}
        mb_role_lbls = role_labels or {}
        mb_from = str(wi.get("from_role") or "")
        formatted_active.append(
            {
                "item_id": iid,
                "from_role": mb_from,
                "from_role_label": str(mb_role_lbls.get(mb_from) or ""),
                "assignee_actor_id": assignee_actor_id,
                "assignee_label": str(mb_act_lbls.get(assignee_actor_id) or ""),
                "claimed_by": claimed_by,
                "claimed_by_label": str(mb_act_lbls.get(claimed_by) or ""),
                "bucket": str(wi.get("_bucket") or "mine"),
                "urgent": bool(wi.get("_urgent", False)),
                "operation": str(wi.get("operation") or ""),
                **({"operation_label": str(wi["operation_label"])} if wi.get("operation_label") else {}),
                "summary": str(wi.get("summary") or ""),
                "status": st,
                "created_at": str(wi.get("created_at") or ""),
                "payload": dict(wi.get("payload") or {}),
                "payload_field_labels": dict(wi.get("_payload_field_labels") or {}),
                "result_schema": wi.get("_result_schema"),
                "result_field_labels": dict(wi.get("_result_field_labels") or {}),
                "actions": wi_actions,
            }
        )

    mb_role_lbls = role_labels or {}
    formatted_history: list[dict[str, Any]] = [
        {
            "item_id": str(h.get("item_id") or ""),
            "from_role": str(h.get("from_role") or ""),
            "from_role_label": str(mb_role_lbls.get(str(h.get("from_role") or "")) or ""),
            "claimed_by": str(h.get("claimed_by") or ""),
            "operation": str(h.get("operation") or ""),
            "summary": str(h.get("summary") or ""),
            "status": str(h.get("status") or ""),
            "resolution": str(h.get("resolution") or ""),
            "result_payload": dict(h.get("result_payload") or {}),
            "result_field_labels": dict(h.get("_result_field_labels") or {}),
            "payload": dict(h.get("payload") or {}),
            "payload_field_labels": dict(h.get("_payload_field_labels") or {}),
            "created_at": str(h.get("created_at") or ""),
        }
        for h in history_items
    ]

    disp_target = str(target_info.get("display_name") or target_info.get("name") or actor.role).strip()
    actor_disp = _clean_actor_label(actor.actor_id, actor.display_name, role_labels)
    env = CardEnvelope(
        card_type="mailbox",
        card_id=f"card_mailbox_{uuid.uuid4().hex[:8]}",
        ontology=ontology,
        session_id=session_id,
        mode=mode,
        clock_now=clock_now,
        actor=actor,
        title=f"{disp_target} · 任务收件箱",
        subtitle=f"经办人：{actor_disp}",
        payload={
            "ontology_label": ontology_label,
            "role_labels": dict(mb_role_lbls),
            "target": dict(target_info),
            "ontology_aware": False,
            "inbox": {
                "open_count": open_seen,
                "in_progress_count": in_prog_seen,
                "items": formatted_active,
            },
            "history": {
                "count": len(formatted_history),
                "items": formatted_history,
            },
            "field_labels": dict(field_labels or {}),
        },
        interactions=[],
    )
    return env.to_card_dict()


def build_entity_detail_card(
    *,
    ontology: str,
    session_id: str,
    mode: Literal["live", "sandbox"],
    clock_now: str,
    actor: CardActor,
    entity_type: str,
    primary_key_field: str,
    item: Mapping[str, Any],
    field_specs: Mapping[str, Mapping[str, Any]],
    transitions: Mapping[str, Sequence[str]],
    status_field: str = "status",
    available_actions: Sequence[Mapping[str, Any]] = (),
    ref_pk_map: Mapping[str, str] | None = None,
    ref_labels: Mapping[str, Mapping[str, str]] | None = None,
    related_tables: Sequence[Mapping[str, Any]] = (),
    notice: str | None = None,
    extra_interactions: Sequence[CardActionIntent] = (),
    entity_label: str = "",
    entity_labels: Mapping[str, str] | None = None,
    state_labels: Mapping[str, str] | None = None,
    work_item_receipts: Sequence[Mapping[str, Any]] = (),
    role_labels: Mapping[str, str] | None = None,
    actor_labels: Mapping[str, str] | None = None,
    ontology_label: str = "",
    unmasked: bool = False,
    row_actions: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    create_actions: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Build an ``entity`` detail card with FSM progress, masked badges, Ref links, child tables & available actions."""
    pk_val = item.get(primary_key_field)
    actual_type = str(item.get("_entity_type") or entity_type)
    disp_entity = entity_label or (entity_labels or {}).get(actual_type) or actual_type

    fields_list: list[dict[str, Any]] = []
    interactions: list[CardActionIntent] = []

    for fname, fmeta in field_specs.items():
        is_masked = bool(fmeta.get("masked", False))
        hide_val = is_masked and (not unmasked)
        raw_val = item.get(fname)
        val = "***" if (hide_val and raw_val is not None) else raw_val
        ref_target = fmeta.get("ref_target")
        disp_val: str | None = None
        if ref_target and val is not None and not hide_val and ref_labels:
            disp_val = (ref_labels.get(fname) or {}).get(str(val))
        field_entry: dict[str, Any] = {
            "name": fname,
            "label": str(fmeta.get("description") or "").strip() or fname,
            "value": val,
            "type": str(fmeta.get("type") or "Any"),
            "masked": is_masked,
            "rls": bool(fmeta.get("rls", False)),
            "ref_target": ref_target,
            "ref_target_label": ((entity_labels or {}).get(str(ref_target)) if ref_target else None),
        }
        if fmeta.get("choice_labels"):
            field_entry["choice_labels"] = dict(fmeta["choice_labels"])
        if disp_val:
            field_entry["display_value"] = disp_val
        fields_list.append(field_entry)
        if ref_target and val is not None and str(val) != "" and not hide_val:
            target_pk = (ref_pk_map or {}).get(str(ref_target))
            where_clause = {target_pk: val} if target_pk else {}
            raw_ref_text = disp_val or str(val)
            btn_ref_text = str(val) if len(raw_ref_text) > 32 else raw_ref_text
            ref_disp_type = (entity_labels or {}).get(str(ref_target)) or str(ref_target)
            interactions.append(
                CardActionIntent(
                    id=f"follow_{fname}_{val}",
                    label=f"查看关联 {ref_disp_type} ({btn_ref_text})",
                    style="secondary",
                    execution=CardExecution(
                        tool="query_objects",
                        params={"session_id": session_id, "entity": str(ref_target), "where": where_clause, "limit": 1},
                    ),
                    fallback_prompt=f"查看关联 {ref_disp_type} 主键 {val} 的详情",
                )
            )

    fsm_block: dict[str, Any] | None = None
    if transitions:
        cur_status = str(item.get(status_field) or "")
        legal_next = list(transitions.get(cur_status, ()))
        fsm_block = {
            "status_field": status_field,
            "current": cur_status,
            "legal_next": legal_next,
            "transitions": {str(k): list(v) for k, v in transitions.items()},
        }

    st_lbls = state_labels or {}
    cur_st = fsm_block["current"] if fsm_block is not None else ""
    cur_st_disp = str(st_lbls.get(cur_st) or _FILTER_VALUE_ZH.get(cur_st) or _FILTER_VALUE_ZH.get(cur_st.lower()) or cur_st)
    subtitle = (
        f"当前状态：{cur_st_disp}"
        if cur_st
        else f"编号：{pk_val}"
    )

    if extra_interactions:
        interactions.extend(extra_interactions)

    payload_dict: dict[str, Any] = {
        "view": "detail",
        "ontology_label": ontology_label,
        "role_labels": dict(role_labels or {}),
        "actor_labels": dict(actor_labels or {}),
        "entity_labels": dict(entity_labels or {}),
        "entity_type": actual_type,
        "entity_label": disp_entity,
        "primary_key_field": primary_key_field,
        "primary_key": pk_val,
        "fields": fields_list,
        "fsm": fsm_block,
        "available_actions": list(available_actions),
    }
    if work_item_receipts:
        payload_dict["work_item_receipts"] = [dict(r) for r in work_item_receipts]
    if related_tables:
        payload_dict["related_tables"] = [dict(t) for t in related_tables]
    if notice:
        payload_dict["notice"] = notice
    if state_labels:
        payload_dict["state_labels"] = dict(state_labels)
    if row_actions:
        payload_dict["row_actions"] = {str(k): list(v) for k, v in row_actions.items()}
    if create_actions:
        payload_dict["create_actions"] = [dict(a) for a in create_actions]

    env = CardEnvelope(
        card_type="entity",
        card_id=f"card_ent_{uuid.uuid4().hex[:8]}",
        ontology=ontology,
        session_id=session_id,
        mode=mode,
        clock_now=clock_now,
        actor=actor,
        title=f"{disp_entity} · {pk_val}",
        subtitle=subtitle,
        payload=payload_dict,
        interactions=interactions,
    )
    return env.to_card_dict()


def build_entity_table_card(
    *,
    ontology: str,
    session_id: str,
    mode: Literal["live", "sandbox"],
    clock_now: str,
    actor: CardActor,
    entity_type: str,
    primary_key_field: str,
    field_specs: Mapping[str, Mapping[str, Any]],
    rows: Sequence[Mapping[str, Any]],
    applied_filters: Mapping[str, Any],
    limit: int,
    offset: int,
    ref_labels: Mapping[str, Mapping[str, str]] | None = None,
    filter_facets: Sequence[Mapping[str, Any]] = (),
    search: str = "",
    order_by: Sequence[str] = (),
    total_count: int | None = None,
    has_more: bool | None = None,
    entity_label: str = "",
    state_labels: Mapping[str, str] | None = None,
    role_labels: Mapping[str, str] | None = None,
    actor_labels: Mapping[str, str] | None = None,
    ontology_label: str = "",
    unmasked: bool = False,
    row_actions: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    create_actions: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Build an ``entity`` table card for multi-row, searched, filtered, or empty ``query_objects`` results."""
    disp_entity = entity_label or entity_type
    columns = [
        {
            "name": fname,
            "label": str(fmeta.get("description") or "").strip() or fname,
            "type": str(fmeta.get("type") or "Any"),
            "masked": bool(fmeta.get("masked", False)),
            "ref_target": fmeta.get("ref_target"),
            **({"choice_labels": dict(fmeta["choice_labels"])} if fmeta.get("choice_labels") else {}),
        }
        for fname, fmeta in field_specs.items()
    ]
    # Place status column right after primary key so business users immediately see record state without scrolling
    status_idx = next((i for i, c in enumerate(columns) if c["name"] == "status"), None)
    if status_idx is not None and status_idx > 1:
        columns.insert(1, columns.pop(status_idx))
    # For wide enterprise tables (> 8 columns), hoist up to 3 core non-masked numeric/monetary columns right after
    # PK + status + primary subject so key totals/balances/exposures appear on the first 1440px viewport without scrolling
    if len(columns) > 8:
        _KEY_NUM_HINTS = (
            "total", "amount", "gross", "net", "tax", "balance", "open", "exposure",
            "payable", "receivable", "credit", "limit", "price", "qty", "quantity",
            "额", "价", "税", "余额", "敞口", "核销", "数量",
        )
        anchor = 2 if (status_idx is not None) else 1
        if len(columns) > anchor:
            # Keep 1 primary Ref/name/title subject column right after PK/status if present
            subj_idx = next(
                (
                    i
                    for i in range(anchor, len(columns))
                    if not columns[i]["masked"]
                    and (
                        columns[i].get("ref_target")
                        or any(tok in columns[i]["name"].lower() for tok in ("name", "title", "label"))
                    )
                    and not columns[i]["name"].lower().endswith(("_org", "_company", "_unit", "_group"))
                ),
                None,
            )
            if subj_idx is not None and subj_idx > anchor:
                columns.insert(anchor, columns.pop(subj_idx))
            anchor += 1
        key_num_indices = [
            i
            for i in range(anchor, len(columns))
            if not columns[i]["masked"]
            and (
                "decimal" in columns[i]["type"].lower()
                or any(tok in f"{columns[i]['name'].lower()} {columns[i]['label']}" for tok in _KEY_NUM_HINTS)
            )
            and not any(tok in columns[i]["name"].lower() for tok in ("rate", "pct", "ratio", "days", "seq", "id"))
        ]
        # Prefer explicit Decimal monetary/total fields first
        key_num_indices.sort(
            key=lambda i: (
                0 if "decimal" in columns[i]["type"].lower() else 1,
                0 if any(tok in columns[i]["name"].lower() for tok in ("total", "gross", "amount", "balance", "open", "exposure")) else 1,
                i,
            )
        )
        hoisted = [columns[i] for i in key_num_indices[:3]]
        hoisted_names = {c["name"] for c in hoisted}
        if hoisted:
            rest = [c for c in columns[anchor:] if c["name"] not in hoisted_names]
            columns = columns[:anchor] + hoisted + rest
    masked_cols = {c["name"] for c in columns if c["masked"]}
    safe_rows = [
        dict(r) if unmasked else {k: ("***" if k in masked_cols else v) for k, v in dict(r).items()}
        for r in rows
    ]

    eff_total = total_count if total_count is not None else len(safe_rows)
    eff_has_more = has_more if has_more is not None else (len(safe_rows) >= limit)
    col_label_map = {c["name"]: c["label"] for c in columns}
    st_lbls = state_labels or {}
    subtitle_parts: list[str] = []
    if search:
        subtitle_parts.append(f"搜索：{search}")
    if applied_filters:
        f_parts = []
        for fk, fv in sorted(applied_filters.items()):
            f_lbl = col_label_map.get(fk) or fk
            fv_s = str(fv)
            fv_disp = str(st_lbls.get(fv_s) or _FILTER_VALUE_ZH.get(fv_s) or _FILTER_VALUE_ZH.get(fv_s.lower()) or fv_s)
            f_parts.append(f"{f_lbl}：{fv_disp}")
        subtitle_parts.append("筛选：" + "，".join(f_parts))
    if not subtitle_parts:
        subtitle_parts.append(f"共 {eff_total} 条记录" if total_count is not None else f"当前显示 {len(safe_rows)} 条记录")
    filter_summary = " · ".join(subtitle_parts)

    payload_dict: dict[str, Any] = {
        "view": "table",
        "ontology_label": ontology_label,
        "role_labels": dict(role_labels or {}),
        "actor_labels": dict(actor_labels or {}),
        "entity_type": entity_type,
        "entity_label": disp_entity,
        "primary_key_field": primary_key_field,
        "applied_filters": dict(applied_filters),
        "search": search,
        "order_by": list(order_by),
        "filter_facets": [dict(f) for f in filter_facets],
        "ref_labels": {str(k): dict(v) for k, v in (ref_labels or {}).items()},
        "columns": columns,
        "rows": safe_rows,
        "count": len(safe_rows),
        "total_count": total_count,
        "limit": limit,
        "offset": offset,
        "has_more": eff_has_more,
    }
    if state_labels:
        payload_dict["state_labels"] = dict(state_labels)
    if row_actions:
        payload_dict["row_actions"] = {str(k): list(v) for k, v in row_actions.items()}
    if create_actions:
        payload_dict["create_actions"] = [dict(a) for a in create_actions]
    env = CardEnvelope(
        card_type="entity",
        card_id=f"card_tbl_{uuid.uuid4().hex[:8]}",
        ontology=ontology,
        session_id=session_id,
        mode=mode,
        clock_now=clock_now,
        actor=actor,
        title=f"{disp_entity} 列表（{eff_total if total_count is not None else len(safe_rows)} 条）",
        subtitle=filter_summary,
        payload=payload_dict,
        interactions=[],
    )
    return env.to_card_dict()


def build_entity_aggregate_card(
    *,
    ontology: str,
    session_id: str,
    mode: Literal["live", "sandbox"],
    clock_now: str,
    actor: CardActor,
    entity_type: str,
    applied_filters: Mapping[str, Any],
    aggregate_specs: Mapping[str, tuple[str, str]],
    aggregate_result: Mapping[str, Any],
    entity_label: str = "",
) -> dict[str, Any]:
    """Build an ``entity`` aggregate KPI card."""
    disp_entity = entity_label or entity_type
    metrics = [
        {
            "key": key,
            "field": spec[0],
            "op": spec[1],
            "value": aggregate_result.get(key),
        }
        for key, spec in aggregate_specs.items()
    ]
    agg_filter = (
        "筛选：" + ", ".join(f"{k}={v}" for k, v in sorted(applied_filters.items()))
        if applied_filters
        else "聚合统计视图"
    )
    env = CardEnvelope(
        card_type="entity",
        card_id=f"card_agg_{uuid.uuid4().hex[:8]}",
        ontology=ontology,
        session_id=session_id,
        mode=mode,
        clock_now=clock_now,
        actor=actor,
        title=f"{disp_entity} 汇总指标",
        subtitle=agg_filter,
        payload={
            "view": "aggregate",
            "entity_type": entity_type,
            "entity_label": disp_entity,
            "applied_filters": dict(applied_filters),
            "metrics": metrics,
        },
        interactions=[],
    )
    return env.to_card_dict()


def _format_entity_diffs(
    raw_diffs: Sequence[Mapping[str, Any]],
    masked_fields: set[str],
    *,
    unmasked: bool = False,
    entity_labels: Mapping[str, str] | None = None,
    field_labels: Mapping[str, Mapping[str, str]] | None = None,
    state_labels_by_entity: Mapping[str, Mapping[str, str]] | None = None,
    choice_labels_by_entity: Mapping[str, Mapping[str, Mapping[str, str]]] | None = None,
) -> list[dict[str, Any]]:
    formatted: list[dict[str, Any]] = []
    for d in raw_diffs:
        et = str(d.get("entity_type") or "")
        et_field_map = (field_labels or {}).get(et) or {}
        et_state_map = dict((state_labels_by_entity or {}).get(et) or {})
        et_choice_map = {
            k: dict(v) for k, v in ((choice_labels_by_entity or {}).get(et) or {}).items()
        }
        before_map = dict(d.get("before") or {})
        after_map = dict(d.get("after") or {})
        op = str(d.get("op") or "UPDATE")
        keys = sorted(set(before_map.keys()) | set(after_map.keys()))
        changes: list[dict[str, Any]] = []
        for k in keys:
            if k in ("_entity_type", "rls_scope"):
                continue
            is_masked = (not unmasked) and (k in masked_fields)
            b_val = "***" if (is_masked and k in before_map) else before_map.get(k)
            a_val = "***" if (is_masked and k in after_map) else after_map.get(k)
            if op == "UPDATE" and b_val == a_val:
                continue
            if k in ("payload", "result_payload") and isinstance(a_val, dict):
                continue
            if op == "CREATE" and a_val in (None, "", {}, []):
                continue
            changes.append(
                {
                    "field": k,
                    "label": et_field_map.get(k) or k,
                    "before": b_val,
                    "after": a_val,
                    "masked": is_masked,
                }
            )
        entry: dict[str, Any] = {
            "entity_type": et,
            "entity_label": (entity_labels or {}).get(et) or et,
            "entity_id": str(d.get("entity_id") or ""),
            "op": op,
            "changes": changes,
        }
        if et_state_map:
            entry["state_labels"] = et_state_map
        if et_choice_map and changes:
            pruned_choice_map: dict[str, dict[str, str]] = {}
            for ch in changes:
                cf = str(ch.get("field") or "")
                cmap = et_choice_map.get(cf)
                if not cmap:
                    continue
                matched_kv: dict[str, str] = {}
                for raw_v in (ch.get("before"), ch.get("after")):
                    if raw_v is None:
                        continue
                    sv = str(raw_v)
                    if sv in cmap:
                        matched_kv[sv] = cmap[sv]
                if matched_kv:
                    pruned_choice_map.setdefault(cf, {}).update(matched_kv)
            if pruned_choice_map:
                entry["choice_labels"] = pruned_choice_map
        formatted.append(entry)
    op_order = {"UPDATE": 0, "CREATE": 1, "DELETE": 2}
    formatted.sort(key=lambda item: (op_order.get(item["op"], 9), item["entity_type"], item["entity_id"]))
    return formatted


def _redact_card_value(obj: Any, masked_fields: set[str]) -> Any:
    if not masked_fields:
        return obj
    if isinstance(obj, dict):
        return {
            k: ("***" if str(k) in masked_fields else _redact_card_value(v, masked_fields))
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [_redact_card_value(item, masked_fields) for item in obj]
    return obj


def build_service_card(
    *,
    ontology: str,
    session_id: str,
    mode: Literal["live", "sandbox"],
    clock_now: str,
    actor: CardActor,
    phase: Literal["readonly_result", "form", "dry_run_preview", "committed", "rejected"],
    target_name: str,
    target_kind: Literal["service_op", "entity_action", "external_readonly"],
    readonly: bool,
    description: str,
    params: Mapping[str, Any],
    return_value: Any = None,
    run_id: str | None = None,
    raw_diffs: Sequence[Mapping[str, Any]] = (),
    dispatched: Sequence[Mapping[str, Any]] = (),
    error: Mapping[str, Any] | None = None,
    input_schema: Mapping[str, Any] | None = None,
    masked_fields: set[str] | None = None,
    unmasked: bool = False,
    ref_pk_map: Mapping[str, str] | None = None,
    work_item_types: set[str] | None = None,
    entity_labels: Mapping[str, str] | None = None,
    field_labels: Mapping[str, Mapping[str, str]] | None = None,
    return_field_labels: Mapping[str, str] | None = None,
    return_choice_labels: Mapping[str, Mapping[str, str]] | None = None,
    role_labels: Mapping[str, str] | None = None,
    actor_labels: Mapping[str, str] | None = None,
    ontology_label: str = "",
    diff_hash: str | None = None,
    staged_outbox: Sequence[Mapping[str, Any]] = (),
    requires_confirm: bool = False,
    action_style: Literal["primary", "danger"] | None = None,
    state_labels: Mapping[str, str] | None = None,
    state_labels_by_entity: Mapping[str, Mapping[str, str]] | None = None,
    choice_labels_by_entity: Mapping[str, Mapping[str, Mapping[str, str]]] | None = None,
) -> dict[str, Any]:
    """Build a ``service`` card covering readonly results, editable forms, dry_run Diff previews, commits & rejections."""
    m_set = masked_fields or set()
    p_hash = None if (readonly or phase == "form") else compute_params_hash(target_name, params)
    if not readonly and phase in ("dry_run_preview", "committed"):
        d_hash = diff_hash or compute_diff_hash(raw_diffs, staged_outbox=staged_outbox)
    else:
        d_hash = None
    safe_params = dict(params) if unmasked else _redact_card_value(dict(params), m_set)
    safe_return = return_value if unmasked else _redact_card_value(return_value, m_set)
    safe_outbox = [
        (dict(item) if unmasked else _redact_card_value(dict(item), m_set))
        for item in staged_outbox
    ]
    diffs = _format_entity_diffs(
        raw_diffs,
        m_set,
        unmasked=unmasked,
        entity_labels=entity_labels,
        field_labels=field_labels,
        state_labels_by_entity=state_labels_by_entity,
        choice_labels_by_entity=choice_labels_by_entity,
    )

    sync_reject_summary = ""
    if phase == "committed":
        for _ob in safe_outbox:
            _ores = _ob.get("outbox_result") if isinstance(_ob, Mapping) else None
            if isinstance(_ores, Mapping) and (
                bool(_ores.get("rejected")) or str(_ores.get("outcome") or "").startswith("rejected")
            ):
                sync_reject_summary = str(_ores.get("summary") or _ores.get("处理结果") or "对端明确拒收，已完成本地回滚/关单")
                break

    nice_target = _short_zh_action_label(target_name, description)
    phase_titles = {
        "readonly_result": f"只读查询 · {nice_target}",
        "form": f"填写表单 · {nice_target}",
        "dry_run_preview": f"变更预演 · {nice_target}",
        "committed": f"对端拒收已处理 · {nice_target}" if sync_reject_summary else f"执行成功 · {nice_target}",
        "rejected": f"校验未通过 · {nice_target}",
    }
    phase_subtitles = {
        "readonly_result": "查询（不修改业务数据）",
        "form": "请填写业务参数后提交",
        "dry_run_preview": (
            "沙盘演练确认核对（确认后不会向真实外部系统写入，外部指令将自动熔断）"
            if (mode == "sandbox" and safe_outbox)
            else (
                "提交前确认核对（尚未生效，含待发送外部系统指令，请核对后确认）"
                if safe_outbox
                else "提交前确认核对（尚未生效，请核对以下变动明细）"
            )
        ),
        "committed": (
            sync_reject_summary
            if sync_reject_summary
            else (
                "沙盘演练已生效（已自动熔断外部系统真实写入）"
                if (mode == "sandbox" and safe_outbox)
                else "已提交生效"
            )
        ),
        "rejected": "未通过业务规则校验",
    }

    interactions: list[CardActionIntent] = []
    if phase == "dry_run_preview":
        exec_params: dict[str, Any] = {
            "session_id": session_id,
            "action": target_name,
            "params": safe_params,
            "expected_params_hash": p_hash,
        }
        if d_hash is not None:
            exec_params["expected_diff_hash"] = d_hash
        interactions.append(
            CardActionIntent(
                id=f"commit_{target_name}",
                label="确认提交执行",
                style="primary",
                execution=CardExecution(
                    tool="invoke_action",
                    params=exec_params,
                    params_hash=p_hash,
                ),
                fallback_prompt=(
                    f"已核对 Diff，请正式执行 {target_name}（params_hash={p_hash}, diff_hash={d_hash}）"
                    if d_hash
                    else f"已核对 Diff，请正式执行 {target_name}（params_hash={p_hash}）"
                ),
            )
        )
        interactions.append(
            CardActionIntent(
                id=f"cancel_{target_name}",
                label="取消",
                style="secondary",
                execution=None,
                fallback_prompt=f"取消执行 {target_name}",
            )
        )
    elif phase == "committed" and actor.role != "__public__":
        wi_types = work_item_types or {"WorkItem"}
        pk_map = ref_pk_map or {}
        touched_domain: list[tuple[str, str, str]] = []
        touched_wi: list[tuple[str, str, str]] = []
        seen_links: set[tuple[str, str]] = set()
        for d in diffs:
            if d.get("op") not in ("CREATE", "UPDATE"):
                continue
            et = str(d.get("entity_type") or "")
            eid = str(d.get("entity_id") or "")
            if not et or not eid or (et, eid) in seen_links:
                continue
            seen_links.add((et, eid))
            if et in wi_types:
                touched_wi.append((et, eid, str(d.get("op"))))
            else:
                touched_domain.append((et, eid, str(d.get("op"))))
        # Fallback for entity actions whose side effect runs Post-Commit via ServiceOutbox (diffs may be empty!)
        if not touched_domain and target_kind == "entity_action" and "." in target_name:
            t_ent = target_name.split(".", 1)[0]
            t_pk_col = pk_map.get(t_ent)
            t_pk_val = str(safe_params.get(t_pk_col) or "").strip() if t_pk_col else ""
            if t_ent and t_pk_val:
                touched_domain.append((t_ent, t_pk_val, "UPDATE"))
        # Prioritize primary parent entity explicitly anchored by params or return_value (e.g. po_id -> PurchaseOrder),
        # then newly created domain objects, then updated domain objects.
        ret_map = safe_return if isinstance(safe_return, Mapping) else {}

        def _is_anchor(et: str, eid: str) -> bool:
            pk_col = pk_map.get(et)
            if not pk_col:
                return False
            return str(safe_params.get(pk_col) or "") == eid or str(ret_map.get(pk_col) or "") == eid

        touched_domain.sort(
            key=lambda item: (0 if _is_anchor(item[0], item[1]) else 1, 0 if item[2] == "CREATE" else 1, item[0], item[1])
        )
        primary_targets = touched_domain[:2] if touched_domain else touched_wi[:1]
        for idx, (et, eid, _op) in enumerate(primary_targets):
            pk_field = pk_map.get(et)
            if not pk_field:
                continue
            disp_et = (entity_labels or {}).get(et) or et
            interactions.append(
                CardActionIntent(
                    id=f"view_after_{et}_{eid}",
                    label=f"查看 {disp_et} ({eid}) 详情",
                    style="primary" if idx == 0 else "secondary",
                    execution=CardExecution(
                        tool="query_objects",
                        params={"session_id": session_id, "entity": et, "where": {pk_field: eid}},
                    ),
                    fallback_prompt=f"查看 {disp_et} ({eid}) 的最新详情",
                )
            )
        if touched_domain and touched_wi:
            et, eid, _op = touched_wi[0]
            interactions.append(
                CardActionIntent(
                    id=f"view_wi_{eid}",
                    label=f"查看派发任务 ({eid})",
                    style="secondary",
                    execution=CardExecution(
                        tool="work_items",
                        params={"session_id": session_id, "op": "get", "item_id": eid},
                    ),
                    fallback_prompt=f"查看协作待办 {eid} 的详情",
                )
            )

    invariants_passed: bool | None
    if phase in ("dry_run_preview", "committed"):
        invariants_passed = True
    elif phase == "rejected":
        invariants_passed = False
    else:
        invariants_passed = None

    env = CardEnvelope(
        card_type="service",
        card_id=f"card_svc_{uuid.uuid4().hex[:8]}",
        ontology=ontology,
        session_id=session_id,
        mode=mode,
        clock_now=clock_now,
        actor=actor,
        title=phase_titles[phase],
        subtitle=phase_subtitles[phase],
        payload={
            "phase": phase,
            "ontology_label": ontology_label,
            "role_labels": dict(role_labels or {}),
            "actor_labels": dict(actor_labels or {}),
            "state_labels": dict(state_labels or {}),
            "requires_confirm": bool(requires_confirm),
            "target": {
                "name": target_name,
                "kind": target_kind,
                "readonly": readonly,
                "description": description,
                **({"style": action_style} if action_style in ("primary", "danger") else {}),
            },
            "params": safe_params,
            "input_schema": dict(input_schema) if input_schema is not None else None,
            "params_hash": p_hash,
            "diff_hash": d_hash,
            "run_id": run_id,
            "invariants_passed": invariants_passed,
            "return_value": safe_return,
            "return_field_labels": dict(return_field_labels or {}),
            **({"return_choice_labels": {str(k): dict(v) for k, v in return_choice_labels.items()}} if return_choice_labels else {}),
            "diffs": diffs,
            "dispatched": list(dispatched),
            "staged_outbox": safe_outbox,
            "error": dict(error) if error is not None else None,
        },
        interactions=interactions,
    )
    return env.to_card_dict()
