"""Pure-PIM Mermaid Blueprint Projection for OpenOntology v4 (ZERO SQLAlchemy / ZERO IO).

Projects any ``Ontology`` deterministically into collision-free, Chinese-first Mermaid views:
* ``service_boundary``  -- Left (Inbound) | Center (Core) | Right (Outbound, incl. ServiceOutbox & Sync)
* ``domain_model``      -- Pure Entity classDiagram (+ [主键]/[脱敏]/[数据范围], WorkItem __result_model__, BusinessInvariants)
* ``business_process``  -- Deterministic UML Swimlane Activity Diagram (strict __state_labels__, CJK wrapping, zero overlap)
* ``overview``          -- Localized architecture overview with zero island contracts
* ``class_diagram``     -- Full technical classDiagram (Entities + Services)
* ``state_diagrams``    -- Per-Entity FSM ``stateDiagram-v2`` with localized state names & action transition labels
"""

from __future__ import annotations

import re
import unicodedata
from typing import TYPE_CHECKING, Any, Mapping

from pydantic import BaseModel

if TYPE_CHECKING:
    from .dsl import ActionSpec, AgentInterfaceSpec, Entity, FieldMeta, Ontology, RoleSpec, ServiceSpec, SkillSpec


FLOWCHART_INIT = (
    "%%{init: {'flowchart': {'subGraphTitleMargin': {'top': 6, 'bottom': 10}, "
    "'nodeSpacing': 84, 'rankSpacing': 68, 'padding': 18, 'htmlLabels': true}}}%%"
)


def cjk_display_cols(text: str) -> int:
    """Measure visual column width using Unicode East Asian Width (CJK full-width = 2 cols)."""
    total = 0
    for ch in text:
        total += 2 if unicodedata.east_asian_width(ch) in ("F", "W") else 1
    return total


def truncate_cjk(text: str, *, max_cols: int = 36) -> str:
    """Truncate text cleanly by visual column width rather than raw character count."""
    if cjk_display_cols(text) <= max_cols:
        return text
    out: list[str] = []
    cols = 0
    budget = max(2, max_cols - 2)
    for ch in text:
        w = 2 if unicodedata.east_asian_width(ch) in ("F", "W") else 1
        if cols + w > budget:
            break
        out.append(ch)
        cols += w
    return "".join(out).rstrip(" ，,、.-—") + "…"


def wrap_cjk(text: str, *, max_cols: int = 24, max_lines: int = 3) -> str:
    """Wrap long CJK/mixed labels into ``<br/>`` lines using visual column widths."""
    clean = str(text or "").strip()
    if not clean or cjk_display_cols(clean) <= max_cols:
        return clean
    lines: list[str] = []
    cur: list[str] = []
    cols = 0
    consumed = 0
    for idx, ch in enumerate(clean):
        w = 2 if unicodedata.east_asian_width(ch) in ("F", "W") else 1
        if cols + w > max_cols and cur:
            lines.append("".join(cur).strip())
            cur = []
            cols = 0
            if len(lines) >= max_lines - 1:
                consumed = idx
                break
        cur.append(ch)
        cols += w
        consumed = idx + 1
    if cur:
        lines.append("".join(cur).strip())
    if consumed < len(clean):
        rem = clean[consumed:].strip()
        if rem:
            if len(lines) < max_lines:
                lines.append(truncate_cjk(rem, max_cols=max_cols))
            else:
                lines[-1] = truncate_cjk(lines[-1] + rem, max_cols=max_cols)
    return "<br/>".join(l for l in lines if l)


def _san_cjk(onto: "Ontology", text: str, *, max_cols: int = 36) -> str:
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    clean = clean.replace('"', "'").replace("<", "‹").replace(">", "›").replace("|", "/")
    clean = clean.replace("[", "(").replace("]", ")").replace("{", "(").replace("}", ")")
    return truncate_cjk(clean, max_cols=max_cols)


def _short_title_cjk(onto: "Ontology", desc: str | None, *, fallback: str, max_cols: int = 34) -> str:
    raw = re.sub(r"\s+", " ", str(desc or "")).strip()
    if not raw:
        return _san_cjk(onto, fallback, max_cols=max_cols)
    first = re.split(r"[：:。；;！!?\n（(]", raw, maxsplit=1)[0].strip(" ，,.-—")
    if not first:
        first = raw
    has_cjk = onto._has_cjk(first)
    if not has_cjk and cjk_display_cols(first) > max_cols:
        return _san_cjk(onto, fallback, max_cols=max_cols)
    return _san_cjk(onto, first, max_cols=max_cols)


def _compact_entity_title(onto: "Ontology", ecls: type["Entity"], *, max_cols: int = 20) -> str:
    doc = getattr(ecls, "__doc__", None)
    if doc and onto._has_cjk(doc):
        return _short_title_cjk(onto, doc, fallback=ecls.__name__, max_cols=max_cols)
    return ecls.__name__


def _find_service_uplink_entities(onto: "Ontology", domain_entities: Mapping[str, type["Entity"]]) -> dict[str, list[str]]:
    """Detect ServiceInterfaces authorized as sync-uplink actors on entity/service @actions."""
    uplinks: dict[str, list[str]] = {}
    for sname in onto.service_interfaces:
        targets: list[str] = []
        for aspec in onto.actions.values():
            if sname in aspec.roles:
                if aspec.entity_cls is not None and aspec.entity_cls.__name__ in domain_entities:
                    ename = aspec.entity_cls.__name__
                    if ename not in targets:
                        targets.append(ename)
                else:
                    touched = onto._extract_touched_entities(aspec.fn, set(domain_entities.keys()))
                    for ename in touched:
                        if ename not in targets:
                            targets.append(ename)
        if targets:
            uplinks[sname] = targets
    return uplinks


def render_ontology_mermaid(onto: "Ontology") -> dict[str, Any]:
    """Deterministically project ``onto`` into 6 clean Mermaid views (zero hallucination)."""
    from .dsl import BUILTIN_KERNEL_ENTITIES, WorkItem

    domain_entities = {k: v for k, v in onto.entities.items() if k not in BUILTIN_KERNEL_ENTITIES}
    domain_entity_names = set(domain_entities.keys())
    wi_names = onto._workitem_class_names()
    svc_uplinks = _find_service_uplink_entities(onto, domain_entities)

    # Precompute AST WorkItem vs ServiceOutbox dispatches separately so edges carry accurate semantics
    action_wi_dispatches: dict[str, list[tuple[str, str]]] = {}
    action_outbox_dispatches: dict[str, list[tuple[str, str]]] = {}
    action_dispatches: dict[str, list[tuple[str, str]]] = {}
    for aname, aspec in onto.actions.items():
        wi_d = list(onto._extract_workitem_dispatches(aspec.fn))
        ob_d = list(onto._extract_service_outbox_dispatches(aspec.fn))
        action_wi_dispatches[aname] = wi_d
        action_outbox_dispatches[aname] = ob_d
        merged = list(wi_d)
        for pair in ob_d:
            if pair not in merged:
                merged.append(pair)
        action_dispatches[aname] = merged

    # ------------------------------------------------------------------
    # 1. Localized Architecture Overview (flowchart LR + CJK + zero islands)
    # ------------------------------------------------------------------
    ov: list[str] = [FLOWCHART_INIT, "flowchart LR"]
    if domain_entities:
        ov.append('    subgraph ENT["核心业务实体"]')
        for ename, ecls in domain_entities.items():
            elbl = _compact_entity_title(onto, ecls, max_cols=22)
            tag = "协作待办" if issubclass(ecls, WorkItem) else "实体"
            ov.append(f'        E_{ename}["{elbl}<br/>({tag})"]')
        ov.append("    end")
    if onto.services:
        ov.append('    subgraph SRVS["业务服务"]')
        for sname, sspec in onto.services.items():
            slbl = _short_title_cjk(onto, sspec.description, fallback=sname, max_cols=22)
            vis = "公开服务" if sspec.public else "内部服务"
            ov.append(f'        SV_{sname}["{slbl}<br/>({vis})"]')
        ov.append("    end")
    if onto.roles:
        ov.append('    subgraph ROLES["组织岗位"]')
        for rname, rspec in onto.roles.items():
            rlbl = _short_title_cjk(onto, rspec.description, fallback=rname, max_cols=20)
            vis = "柜台岗位" if rspec.public else "内部岗位"
            ov.append(f'        R_{rname}["{rlbl}<br/>({vis} · {len(rspec.sops)}指引)"]')
        ov.append("    end")
    if onto.service_interfaces:
        ov.append('    subgraph SVCS["外部系统接口"]')
        for sname, sspec in onto.service_interfaces.items():
            slbl = _short_title_cjk(onto, sspec.description, fallback=sname, max_cols=22)
            ops = list(sspec.operations.values())
            ro_tag = (
                "只读接口"
                if (ops and all(op.readonly for op in ops))
                else ("读写/只读接口" if any(op.readonly for op in ops) else "系统接口")
            )
            ov.append(f'        S_{sname}["{slbl}<br/>({ro_tag})"]')
        ov.append("    end")
    if onto.agent_interfaces:
        ov.append('    subgraph AGENTS["外部协作者终端"]')
        for aname, aspec in onto.agent_interfaces.items():
            albl = _short_title_cjk(onto, aspec.description, fallback=aname, max_cols=22)
            t_zh = "自有终端" if aspec.trust == "organ" else ("外部对手方" if aspec.trust == "counterparty" else "协作者")
            ov.append(f'        A_{aname}["{albl}<br/>({t_zh})"]')
        ov.append("    end")

    ov_edge_set: set[str] = set()

    def _add_ov_edge(line: str) -> None:
        if line not in ov_edge_set:
            ov_edge_set.add(line)
            ov.append(line)

    for ename, ecls in domain_entities.items():
        parent = ecls.__oo_parent_entity__
        if parent is not None and parent.__name__ in domain_entities:
            _add_ov_edge(f"    E_{ename} -.->|继承| E_{parent.__name__}")
        for ref_field, tgt_name in ecls.__oo_refs__.items():
            if tgt_name in domain_entities:
                fmeta = ecls.__oo_fields__.get(ref_field)
                rlbl = _short_title_cjk(onto, fmeta.description if fmeta else "", fallback=ref_field, max_cols=14)
                _add_ov_edge(f"    E_{ename} -->|{rlbl}| E_{tgt_name}")

    for rname, rspec in onto.roles.items():
        governed_entities: set[str] = set()
        governed_services: set[str] = set()
        for aspec in onto.actions.values():
            if aspec.entity_cls is not None:
                ename = aspec.entity_cls.__name__
                if ename in domain_entities and (rname in aspec.roles or aspec.name in rspec.allowed_actions):
                    governed_entities.add(ename)
            elif aspec.service_cls is not None:
                sname = aspec.service_cls.__name__
                if sname in onto.services and (rname in aspec.roles or aspec.name in rspec.allowed_actions):
                    governed_services.add(sname)
        for ename in sorted(governed_entities):
            _add_ov_edge(f"    R_{rname} -->|治理| E_{ename}")
        for sname in sorted(governed_services):
            _add_ov_edge(f"    R_{rname} -->|调用| SV_{sname}")
        for tgt in rspec.can_delegate_to:
            if tgt in onto.roles:
                _add_ov_edge(f"    R_{rname} -->|派单协作| R_{tgt}")
            elif tgt in onto.service_interfaces:
                sspec = onto.service_interfaces[tgt]
                ops = list(sspec.operations.values())
                if ops and all(op.readonly for op in ops):
                    _add_ov_edge(f"    R_{rname} -.->|只读查询| S_{tgt}")
                else:
                    _add_ov_edge(f"    R_{rname} -->|调用外设| S_{tgt}")
            elif tgt in onto.agent_interfaces:
                _add_ov_edge(f"    R_{rname} -->|派单协作| A_{tgt}")

    # Wire Service -> Outbox / WorkItem / Entity edges + ServiceInterface sync uplinks so ZERO islands exist
    for sname, sspec in onto.services.items():
        for oname, ospec in sspec.operations.items():
            for tgt, _ in onto._extract_service_outbox_dispatches(ospec.fn):
                if tgt in onto.service_interfaces:
                    _add_ov_edge(f"    SV_{sname} ==>|异步外发| S_{tgt}")
            for tgt, _ in onto._extract_workitem_dispatches(ospec.fn):
                if tgt in onto.agent_interfaces:
                    _add_ov_edge(f"    SV_{sname} -->|派单协作| A_{tgt}")
                elif tgt in onto.service_interfaces:
                    _add_ov_edge(f"    SV_{sname} -->|同步任务| S_{tgt}")
    for sname, tgt_entities in svc_uplinks.items():
        for ename in tgt_entities:
            _add_ov_edge(f"    S_{sname} -.->|主数据同步| E_{ename}")

    # ------------------------------------------------------------------
    # 2. Legacy Technical Class Diagram
    # ------------------------------------------------------------------
    cd: list[str] = ["classDiagram"]
    for ename, ecls in domain_entities.items():
        cd.append(f"    class {ename} {{")
        if issubclass(ecls, WorkItem):
            cd.append("        <<WorkItem>>")
        for fname, fmeta in ecls.__oo_own_fields__.items():
            tname = f"Ref_{fmeta.ref_target}" if fmeta.ref_target else getattr(fmeta.base_type, "__name__", "Any")
            tag = " [masked]" if fmeta.masked else (" [PK]" if fmeta.primary_key else "")
            cd.append(f"        +{tname} {fname}{tag}")
        for aspec in onto.actions.values():
            if aspec.entity_cls is ecls and aspec.method_name:
                cd.append(f"        +{aspec.method_name}()")
        cd.append("    }")
    for sname, sspec in onto.services.items():
        cd.append(f"    class {sname} {{")
        cd.append(f"        <<{'public Service' if sspec.public else 'Service'}>>")
        for oname, ospec in sspec.operations.items():
            ro = " [readonly]" if ospec.readonly else ""
            cd.append(f"        +{oname}(){ro}")
        cd.append("    }")
    top_level_actions = sorted(
        aspec.name for aspec in onto.actions.values() if aspec.entity_cls is None and aspec.service_cls is None
    )
    if top_level_actions:
        cd.append("    class DomainActions {")
        cd.append("        <<actions>>")
        for aname in top_level_actions:
            cd.append(f"        +{aname}()")
        cd.append("    }")
    for ename, ecls in domain_entities.items():
        parent = ecls.__oo_parent_entity__
        if parent is not None and parent.__name__ in onto.entities:
            cd.append(f"    {parent.__name__} <|-- {ename}")
        for ref_field, tgt_name in ecls.__oo_refs__.items():
            if tgt_name in domain_entities:
                cd.append(f"    {ename} --> {tgt_name} : {ref_field}")

    # ------------------------------------------------------------------
    # 3. Per-Entity FSM State Diagrams (with localized state aliases & action trigger labels!)
    # ------------------------------------------------------------------
    # Build (entity_name, src, dst) -> [short Chinese action titles] from AST semantics
    trans_action_labels: dict[tuple[str, str, str], list[str]] = {}
    for aname, aspec in onto.actions.items():
        sem = onto._extract_action_semantics(aspec, domain_entities)
        a_lbl = _short_title_cjk(onto, aspec.description, fallback=aspec.method_name or aname, max_cols=16)
        for ent_n, from_sts, to_st in sem.get("transitions", ()):
            ecls_t = domain_entities.get(ent_n)
            if ecls_t is None or not ecls_t.__oo_transitions__:
                continue
            cand_froms = list(from_sts) if from_sts else [
                s for s, dsts in ecls_t.__oo_transitions__.items() if to_st in dsts
            ]
            for f_st in cand_froms:
                if to_st in ecls_t.__oo_transitions__.get(f_st, ()):
                    bucket = trans_action_labels.setdefault((ent_n, f_st, to_st), [])
                    if a_lbl not in bucket:
                        bucket.append(a_lbl)

    state_diagrams: dict[str, str] = {}
    for ename, ecls in domain_entities.items():
        trans = ecls.__oo_transitions__
        if not trans:
            continue
        sd: list[str] = ["stateDiagram-v2"]
        seen_states: list[str] = []
        dst_in_count: dict[str, int] = {}
        for src, dsts in trans.items():
            if src not in seen_states:
                seen_states.append(src)
            for dst in dsts:
                if dst not in seen_states:
                    seen_states.append(dst)
                dst_in_count[dst] = dst_in_count.get(dst, 0) + 1
        for st in seen_states:
            zh_st = onto._mm_state_label(st, ecls)
            if zh_st != st:
                sd.append(f'    state "{_san_cjk(onto, zh_st, max_cols=24)}" as {st}')
        all_targets = {d for dsts in trans.values() for d in dsts}
        inits = [st for st in trans if st not in all_targets] or [next(iter(trans))]
        ent_zh_title = _compact_entity_title(onto, ecls, max_cols=18)
        for st in inits:
            sd.append(f"    [*] --> {st}")
        for src, dsts in trans.items():
            if not dsts:
                sd.append(f"    {src} --> [*]")
            else:
                for dst in dsts:
                    act_lbls = trans_action_labels.get((ename, src, dst), [])
                    if act_lbls:
                        # Shorten converging labels onto shared targets (e.g. multiple -> cancelled) to prevent overlap
                        if dst_in_count.get(dst, 0) >= 2:
                            compact_lbls = []
                            for lb in act_lbls[:1]:
                                c = lb.replace(ent_zh_title, "").strip(" ·_-") if ent_zh_title and len(lb) > len(ent_zh_title) else lb
                                compact_lbls.append(c or lb)
                            edge_txt = _san_cjk(onto, compact_lbls[0], max_cols=10)
                        else:
                            edge_txt = _san_cjk(onto, " / ".join(act_lbls[:2]), max_cols=20)
                        sd.append(f"    {src} --> {dst} : {edge_txt}")
                    else:
                        sd.append(f"    {src} --> {dst}")
        state_diagrams[ename] = "\n".join(sd)

    # ------------------------------------------------------------------
    # 4. Human-Centric View 1: Service & Boundary Model (L1 <= 12 nodes, zero raw English edge labels)
    # ------------------------------------------------------------------
    sb: list[str] = [FLOWCHART_INIT, "flowchart LR"]
    pub_services = {k: v for k, v in onto.services.items() if v.public}
    priv_services = {k: v for k, v in onto.services.items() if not v.public}
    pub_roles = {k: v for k, v in onto.roles.items() if v.public}
    priv_roles = {k: v for k, v in onto.roles.items() if not v.public}

    raw_sb_count = (
        len(pub_services)
        + len(pub_roles)
        + len(priv_services)
        + len(priv_roles)
        + (1 if domain_entities else 0)
        + len(onto.service_interfaces)
        + len(onto.agent_interfaces)
    )
    collapse_priv_services = raw_sb_count > 12 and len(priv_services) >= 2
    effective_sb_count = raw_sb_count - (len(priv_services) - 1 if collapse_priv_services else 0)
    collapsed_priv_roles: set[str] = set()
    if effective_sb_count > 12 and len(priv_roles) > 2:
        # Keep roles with most actions/SOPs visible individually and fold overflow into a compact group node
        keep_n = max(1, len(priv_roles) - (effective_sb_count - 12) - 1)
        role_ranked = sorted(
            priv_roles.keys(),
            key=lambda rn: (len(priv_roles[rn].allowed_actions) + len(priv_roles[rn].sops)),
            reverse=True,
        )
        collapsed_priv_roles = set(role_ranked[keep_n:])

    def _sb_node_text(icon: str, disp: str, tag_text: str) -> str:
        single = f"{icon} {disp}（{tag_text}）"
        # Keep short labels single-line (backward-compatible), wrap long labels so foreignObject never overflows 200px
        disp_cols = sum(2 if ord(ch) > 127 else 1 for ch in single)
        if disp_cols <= 38:
            return single
        return f"{icon} {wrap_cjk(disp, max_cols=16, max_lines=2)}<br/>（{tag_text}）"

    if pub_services or pub_roles:
        sb.append('    subgraph INBOUND["对外提供 · 服务窗口"]')
        for sname, sspec in pub_services.items():
            ops = list(sspec.operations.values())
            is_wh_only = bool(ops) and all(op.is_webhook for op in ops)
            has_wh = any(op.is_webhook for op in ops)
            if is_wh_only:
                icon, tag = "🔗", "系统回调"
            elif ops and all(op.readonly for op in ops):
                icon, tag = "⚡", "只读服务"
            elif has_wh:
                icon, tag = "⚡", "公开服务/回调"
            else:
                icon, tag = "⚡", "公开服务"
            s_disp = _short_title_cjk(onto, sspec.description, fallback=sname, max_cols=22)
            op_labels = [
                _short_title_cjk(onto, ospec.description, fallback=oname, max_cols=14)
                for oname, ospec in list(sspec.operations.items())[:2]
            ]
            op_names = "、".join(op_labels)
            if len(sspec.operations) > 2:
                op_names += "…"
            op_suffix = f"<br/>{wrap_cjk(_san_cjk(onto, op_names, max_cols=32), max_cols=16, max_lines=2)}" if op_names else ""
            sb.append(f'        PUB_S_{sname}["{_sb_node_text(icon, s_disp, tag)}{op_suffix}"]')
        for rname, rspec in pub_roles.items():
            r_disp = _short_title_cjk(onto, rspec.description, fallback=rname, max_cols=22)
            sop_cnt = f" · {len(rspec.sops)} 条指引" if rspec.sops else ""
            obj_cnt = f" · {len(rspec.objectives)} 项意志目标" if getattr(rspec, "objectives", ()) else ""
            sb.append(f'        PUB_R_{rname}["{_sb_node_text("💬", r_disp, f"柜台岗位{sop_cnt}{obj_cnt}")}"]')
        sb.append("    end")

    has_core = bool(priv_services or priv_roles or domain_entities)
    if has_core:
        core_name = (
            _short_title_cjk(onto, onto.description, fallback=onto.name, max_cols=24)
            if onto.description and onto._has_cjk(onto.description)
            else _san_cjk(onto, onto.name, max_cols=24)
        )
        sb.append(f'    subgraph CORE["业务系统核心 · {core_name}"]')
        if collapse_priv_services:
            svc_titles = [
                _short_title_cjk(onto, sspec.description, fallback=sname, max_cols=14)
                for sname, sspec in list(priv_services.items())[:3]
            ]
            svc_preview = " · ".join(svc_titles) + (f" 等{len(priv_services)}项" if len(priv_services) > 3 else "")
            sb.append(f'        INT_S_GROUP["⚙ 内部业务服务（{len(priv_services)}个）<br/>{wrap_cjk(svc_preview, max_cols=18, max_lines=2)}"]')
        else:
            for sname, sspec in priv_services.items():
                s_disp = _short_title_cjk(onto, sspec.description, fallback=sname, max_cols=20)
                sb.append(f'        INT_S_{sname}["{_sb_node_text("⚙", s_disp, "内部服务")}"]')
        for rname, rspec in priv_roles.items():
            if rname in collapsed_priv_roles:
                continue
            r_disp = _short_title_cjk(onto, rspec.description, fallback=rname, max_cols=20)
            sop_cnt = f" · {len(rspec.sops)} 条指引" if rspec.sops else ""
            obj_cnt = f" · {len(rspec.objectives)} 项意志目标" if getattr(rspec, "objectives", ()) else ""
            sb.append(f'        INT_R_{rname}["{_sb_node_text("👤", r_disp, f"内部岗位{sop_cnt}{obj_cnt}")}"]')
        if collapsed_priv_roles:
            gr_names = " · ".join(
                _short_title_cjk(onto, priv_roles[rn].description, fallback=rn, max_cols=12)
                for rn in sorted(collapsed_priv_roles)[:3]
            )
            sb.append(f'        INT_R_GROUP["👤 其他业务岗位（{len(collapsed_priv_roles)}个）<br/>{wrap_cjk(gr_names, max_cols=18, max_lines=2)}"]')
        if domain_entities:
            ent_labels = [onto._mm_entity_label(ecls) for ecls in domain_entities.values()]
            shown = ent_labels[:4]
            if len(shown) <= 2:
                ent_preview = " · ".join(shown)
            else:
                ent_preview = " · ".join(shown[:2]) + "<br/>" + " · ".join(shown[2:])
            if len(ent_labels) > 4:
                ent_preview += f" 等{len(ent_labels)}类"
            inv_line = f"<br/>{len(onto.invariants)} 条业务红线" if onto.invariants else ""
            sb.append(f'        DOM_CORE[("📦 核心单据与台账<br/>{ent_preview}{inv_line}")]')
        sb.append("    end")

    if onto.service_interfaces or onto.agent_interfaces:
        sb.append('    subgraph OUTBOUND["外部依赖 · 系统与协作者"]')
        for sname, sspec in onto.service_interfaces.items():
            ops = list(sspec.operations.values())
            ro_tag = "外部只读" if (ops and all(op.readonly for op in ops)) else "外部系统"
            s_disp = _short_title_cjk(onto, sspec.description, fallback=sname, max_cols=20)
            sb.append(f'        EXT_S_{sname}["{_sb_node_text("🔌", s_disp, ro_tag)}"]')
        for aname, aspec in onto.agent_interfaces.items():
            a_disp = _short_title_cjk(onto, aspec.description, fallback=aname, max_cols=20)
            if aspec.trust == "organ":
                sb.append(f'        EXT_A_{aname}["{_sb_node_text("🏢", a_disp, "自有外部终端")}"]')
            elif aspec.trust == "counterparty":
                sb.append(f'        EXT_A_{aname}["{_sb_node_text("🤝", a_disp, "外部对手方")}"]')
            else:
                sb.append(f'        EXT_A_{aname}["{_sb_node_text("🤖", a_disp, "外部协作者")}"]')
        sb.append("    end")

    _GENERIC_OP_ZH_HINTS: tuple[tuple[str, str], ...] = (
        ("sla", "超时升级处置"),
        ("escalat", "超时升级处置"),
        ("timeout", "超时异常处理"),
        ("dead_letter", "异常死信处置"),
        ("failure", "失败异常处理"),
        ("fail", "失败异常处理"),
        ("review", "审核复核"),
        ("approve", "审批核准"),
        ("reject", "驳回处置"),
        ("accept", "接单确认"),
        ("confirm", "确认反馈"),
        ("settle", "资金结算"),
        ("transfer", "资金划转"),
        ("pay", "资金支付"),
        ("issue", "发料出库执行"),
        ("dispatch", "派发执行"),
        ("deliver", "交付履约"),
        ("inspect", "核验放行"),
        ("notify", "通知提醒"),
        ("alert", "风险告警"),
    )

    def _sb_op_label(target: str, op_name: str, *, is_outbox: bool = False) -> str:
        if not op_name:
            return "异步外发" if is_outbox else "派单协作"
        if target in onto.agent_interfaces:
            sk = next((s for s in onto.agent_interfaces[target].skills if s.name == op_name), None)
            if sk is not None and onto._has_cjk(sk.description):
                return f"派单：{_short_title_cjk(onto, sk.description, fallback='', max_cols=14)}"
        if target in onto.service_interfaces:
            ospec = onto.service_interfaces[target].operations.get(op_name)
            if ospec is not None and onto._has_cjk(ospec.description):
                prefix = "异步外发" if is_outbox else "同步"
                return f"{prefix}：{_short_title_cjk(onto, ospec.description, fallback='', max_cols=14)}"
        # Search declared @actions / @ops / Role @sops for matching Chinese description
        op_low = op_name.lower()
        for aspec in onto.actions.values():
            mlow = (aspec.method_name or "").lower()
            if (mlow == op_low or (op_low and mlow and (op_low in mlow or mlow in op_low))) and onto._has_cjk(aspec.description):
                short_a = _short_title_cjk(onto, aspec.description, fallback="", max_cols=14)
                if short_a:
                    prefix = "异步外发" if is_outbox else "协作"
                    return f"{prefix}：{short_a}"
        if target in onto.roles:
            for sp in onto.roles[target].sops:
                if (sp.name.lower() == op_low or op_low in sp.name.lower()) and onto._has_cjk(sp.trigger or sp.description):
                    short_s = _short_title_cjk(onto, sp.trigger or sp.description, fallback="", max_cols=14)
                    if short_s:
                        return f"协作：{short_s}"
        if onto._has_cjk(op_name):
            return f"{'异步外发' if is_outbox else '协作'}：{_san_cjk(onto, op_name, max_cols=14)}"
        for tok, zh in _GENERIC_OP_ZH_HINTS:
            if tok in op_low:
                return f"{'异步外发' if is_outbox else '协作'}：{zh}"
        if is_outbox:
            return f"异步外发：{_san_cjk(onto, op_name, max_cols=22)}"
        return f"协作任务：{_san_cjk(onto, op_name, max_cols=24)}"

    def _sb_service_node(sname: str) -> str:
        if sname in pub_services:
            return f"PUB_S_{sname}"
        return "INT_S_GROUP" if collapse_priv_services else f"INT_S_{sname}"

    def _sb_role_node(rname: str) -> str:
        if rname in pub_roles:
            return f"PUB_R_{rname}"
        return "INT_R_GROUP" if rname in collapsed_priv_roles else f"INT_R_{rname}"

    def _sb_target_node(target: str) -> str | None:
        if target in pub_roles or target in priv_roles:
            return _sb_role_node(target)
        if target in pub_services or target in priv_services:
            return _sb_service_node(target)
        if target in onto.service_interfaces:
            return f"EXT_S_{target}"
        if target in onto.agent_interfaces:
            return f"EXT_A_{target}"
        return None

    sb_edges: list[str] = []
    sb_edge_set: set[str] = set()

    def _add_sb_edge(line: str) -> None:
        if line not in sb_edge_set:
            sb_edge_set.add(line)
            sb_edges.append(line)

    for sname, sspec in onto.services.items():
        snode = _sb_service_node(sname)
        touches_dom = False
        for oname, ospec in sspec.operations.items():
            for tgt, op_lbl in onto._extract_workitem_dispatches(ospec.fn):
                tnode = _sb_target_node(tgt)
                if tnode:
                    _add_sb_edge(f"    {snode} -->|{_sb_op_label(tgt, op_lbl, is_outbox=False)}| {tnode}")
            for tgt, op_lbl in onto._extract_service_outbox_dispatches(ospec.fn):
                tnode = _sb_target_node(tgt)
                if tnode:
                    _add_sb_edge(f"    {snode} ==>|{_sb_op_label(tgt, op_lbl, is_outbox=True)}| {tnode}")
            if onto._extract_touched_entities(ospec.fn, domain_entity_names):
                touches_dom = True
        if domain_entities and touches_dom:
            _add_sb_edge(f"    {snode} --> DOM_CORE")

    if domain_entities:
        for aname, aspec in onto.actions.items():
            if aspec.service_cls is not None:
                continue
            for tgt, op_lbl in action_wi_dispatches.get(aname, ()):
                tnode = _sb_target_node(tgt)
                if tnode:
                    _add_sb_edge(f"    DOM_CORE -->|{_sb_op_label(tgt, op_lbl, is_outbox=False)}| {tnode}")
            for tgt, op_lbl in action_outbox_dispatches.get(aname, ()):
                tnode = _sb_target_node(tgt)
                if tnode:
                    _add_sb_edge(f"    DOM_CORE ==>|{_sb_op_label(tgt, op_lbl, is_outbox=True)}| {tnode}")
        # Inbound sync-uplink edges from ServiceInterfaces (eliminates disconnected sync islands like LegacyErpApi)
        for sname in svc_uplinks:
            _add_sb_edge(f"    EXT_S_{sname} -.->|主数据同步| DOM_CORE")

    for rname, rspec in onto.roles.items():
        rnode = _sb_role_node(rname)
        gov_dom = False
        gov_svcs: set[str] = set()
        for aspec in onto.actions.values():
            if aspec.entity_cls is not None:
                ename = aspec.entity_cls.__name__
                if ename in domain_entities and (rname in aspec.roles or aspec.name in rspec.allowed_actions):
                    gov_dom = True
            elif aspec.service_cls is not None:
                sname = aspec.service_cls.__name__
                if sname in onto.services and (rname in aspec.roles or aspec.name in rspec.allowed_actions):
                    gov_svcs.add(sname)
            elif domain_entities and (rname in aspec.roles or aspec.name in rspec.allowed_actions):
                gov_dom = True
        for sname in sorted(gov_svcs):
            snode = _sb_service_node(sname)
            _add_sb_edge(f"    {rnode} -->|调用| {snode}")
        if gov_dom and domain_entities:
            _add_sb_edge(f"    {rnode} -->|操作| DOM_CORE")
        for tgt in rspec.can_delegate_to:
            tnode = _sb_target_node(tgt)
            if not tnode:
                continue
            if tgt in onto.service_interfaces:
                ops = list(onto.service_interfaces[tgt].operations.values())
                if ops and all(op.readonly for op in ops):
                    _add_sb_edge(f"    {rnode} -.->|只读查询| {tnode}")
                    continue
            _add_sb_edge(f"    {rnode} -.->|委派| {tnode}")

    sb.extend(sb_edges)

    # ------------------------------------------------------------------
    # 5. Human-Centric View 2: Pure Domain Model (incl. WorkItem __result_model__)
    # ------------------------------------------------------------------
    if not domain_entities and not onto.invariants and not top_level_actions:
        domain_model_str = ""
    else:
        dm: list[str] = ["classDiagram"]
        projected_result_models: dict[str, type[BaseModel]] = {}
        result_links: list[tuple[str, str]] = []
        for ename, ecls in domain_entities.items():
            ent_lbl = onto._mm_entity_label(ecls)
            if ent_lbl != ename:
                dm.append(f'    class {ename}["{ent_lbl}"] {{')
            else:
                dm.append(f"    class {ename} {{")
            if issubclass(ecls, WorkItem):
                dm.append("        <<协作待办>>")
                rm = getattr(ecls, "__result_model__", None)
                if isinstance(rm, type) and issubclass(rm, BaseModel):
                    projected_result_models[rm.__name__] = rm
                    result_links.append((ename, rm.__name__))
            for fname, fmeta in ecls.__oo_own_fields__.items():
                tname = onto._mm_type_label(fmeta, domain_entities)
                f_disp = onto._mm_class_member_name(fmeta.description, fallback=fname, max_len=14)
                tags: list[str] = []
                if fmeta.primary_key:
                    tags.append("主键")
                if fmeta.masked:
                    tags.append("脱敏")
                if fmeta.rls_tag:
                    tags.append("数据范围")
                tag_str = "".join(f" [{t}]" for t in tags)
                dm.append(f"        +{tname} {f_disp}{tag_str}")
            for aspec in onto.actions.values():
                if aspec.entity_cls is ecls and aspec.method_name:
                    m_disp = onto._mm_class_member_name(
                        aspec.description, fallback=aspec.method_name, max_len=16
                    )
                    dm.append(f"        +{m_disp}()")
            dm.append("    }")
        for rm_name, rm_cls in projected_result_models.items():
            rm_doc = getattr(rm_cls, "__doc__", None)
            rm_lbl = _short_title_cjk(onto, rm_doc, fallback=rm_name, max_cols=22) if (rm_doc and onto._has_cjk(rm_doc)) else rm_name
            if rm_lbl != rm_name:
                dm.append(f'    class {rm_name}["{rm_lbl}"] {{')
            else:
                dm.append(f"    class {rm_name} {{")
            dm.append("        <<回执契约>>")
            for fname, finfo in rm_cls.model_fields.items():
                ft_zh = onto._mm_annotation_type_label(finfo.annotation, domain_entities)
                f_disp = onto._mm_class_member_name(finfo.description, fallback=fname, max_len=14)
                dm.append(f"        +{ft_zh} {f_disp}")
            dm.append("    }")
        if top_level_actions:
            dm.append('    class DomainActions["领域动作"] {')
            dm.append("        <<领域动作>>")
            for aname in top_level_actions:
                aspec_t = onto.actions.get(aname)
                a_disp = onto._mm_class_member_name(
                    aspec_t.description if aspec_t else None, fallback=aname, max_len=18
                )
                dm.append(f"        +{a_disp}()")
            dm.append("    }")
        if onto.invariants:
            dm.append('    class BusinessInvariants["业务红线"] {')
            dm.append("        <<业务红线>>")
            for idx, (iname, ispec) in enumerate(onto.invariants.items(), start=1):
                if onto._has_cjk(ispec.description):
                    safe_desc = _san_cjk(onto, ispec.description, max_cols=60).replace(":", "：")
                    dm.append(f"        +红线{idx} {safe_desc}")
                else:
                    safe_code = re.sub(r"[^A-Za-z0-9_]", "_", ispec.code or iname)
                    safe_desc = _san_cjk(onto, ispec.description, max_cols=60).replace(":", "：")
                    dm.append(f"        +{safe_code} {safe_desc}")
            dm.append("    }")
        for ename, ecls in domain_entities.items():
            parent = ecls.__oo_parent_entity__
            if parent is not None and parent.__name__ in domain_entities:
                dm.append(f"    {parent.__name__} <|-- {ename}")
            for ref_field, tgt_name in ecls.__oo_refs__.items():
                if tgt_name in domain_entities:
                    ref_meta = ecls.__oo_fields__.get(ref_field)
                    ref_lbl = onto._mm_class_member_name(
                        ref_meta.description if ref_meta else None, fallback=ref_field, max_len=14
                    )
                    dm.append(f"    {ename} --> {tgt_name} : {ref_lbl}")
        for wi_name, rm_name in result_links:
            dm.append(f"    {wi_name} ..> {rm_name} : 回执契约")
        domain_model_str = "\n".join(dm)

    # ------------------------------------------------------------------
    # 6. Human-Centric View 3: Deterministic Swimlane Activity Diagram + RFC-0004 L1/L2 & Module Views
    # ------------------------------------------------------------------
    from .dsl_mermaid_views import (
        render_happy_path,
        render_master_data_governance,
        render_module_class_diagrams,
        render_module_overview,
        render_process_flows,
        render_value_stream_overview,
    )

    bp_str, bp_meta = _build_business_process_swimlane_with_meta(
        onto,
        domain_entities=domain_entities,
        wi_names=wi_names,
        action_dispatches=action_dispatches,
        action_outbox_dispatches=action_outbox_dispatches,
        pub_services=pub_services,
        pub_roles=pub_roles,
    )
    non_wi_entities = {k: v for k, v in domain_entities.items() if k not in wi_names}
    master_gov_str = render_master_data_governance(
        onto,
        master_actions=bp_meta["master_actions"],
        semantics=bp_meta["all_semantics"],
        non_wi_entities=non_wi_entities,
    )
    should_emit_zoom = bool(
        onto.flows
        or len(bp_meta["active_actions"]) > 12
        or sum(1 for e in non_wi_entities if onto.resolve_entity_kind(e) == "document") >= 4
    )
    value_stream_str = (
        render_value_stream_overview(
            onto,
            active_actions=bp_meta["active_actions"],
            semantics=bp_meta["semantics"],
            action_lane=bp_meta["action_lane"],
            action_dispatches=action_dispatches,
            action_outbox_dispatches=action_outbox_dispatches,
            non_wi_entities=non_wi_entities,
        )
        if should_emit_zoom
        else ""
    )
    process_flows = render_process_flows(
        onto,
        active_actions=bp_meta["active_actions"],
        semantics=bp_meta["semantics"],
        action_lane=bp_meta["action_lane"],
        action_dispatches=action_dispatches,
        action_outbox_dispatches=action_outbox_dispatches,
        non_wi_entities=non_wi_entities,
        wi_names=wi_names,
    )
    mod_overview_str = render_module_overview(onto, domain_entities)
    mod_class_diagrams = render_module_class_diagrams(onto, domain_entities, wi_names)
    happy_path_obj = render_happy_path(
        onto,
        active_actions=bp_meta["active_actions"],
        master_actions=bp_meta["master_actions"],
        all_semantics=bp_meta["all_semantics"],
        action_lane=bp_meta["action_lane"],
        action_dispatches=action_dispatches,
        action_outbox_dispatches=action_outbox_dispatches,
        non_wi_entities=non_wi_entities,
    )

    return {
        "service_boundary": "\n".join(sb),
        "domain_model": domain_model_str,
        "happy_path": happy_path_obj,
        "business_process": bp_str,
        "overview": "\n".join(ov),
        "class_diagram": "\n".join(cd),
        "state_diagrams": state_diagrams,
        "value_stream_overview": value_stream_str,
        "process_flows": process_flows,
        "master_data_governance": master_gov_str,
        "module_overview": mod_overview_str,
        "module_class_diagrams": mod_class_diagrams,
    }


def _build_business_process_swimlane(
    onto: "Ontology",
    *,
    domain_entities: Mapping[str, type["Entity"]],
    wi_names: set[str],
    action_dispatches: Mapping[str, list[tuple[str, str]]],
    action_outbox_dispatches: Mapping[str, list[tuple[str, str]]],
    pub_services: Mapping[str, "ServiceSpec"],
    pub_roles: Mapping[str, "RoleSpec"],
) -> str:
    bp_str, _ = _build_business_process_swimlane_with_meta(
        onto,
        domain_entities=domain_entities,
        wi_names=wi_names,
        action_dispatches=action_dispatches,
        action_outbox_dispatches=action_outbox_dispatches,
        pub_services=pub_services,
        pub_roles=pub_roles,
    )
    return bp_str


def _build_business_process_swimlane_with_meta(
    onto: "Ontology",
    *,
    domain_entities: Mapping[str, type["Entity"]],
    wi_names: set[str],
    action_dispatches: Mapping[str, list[tuple[str, str]]],
    action_outbox_dispatches: Mapping[str, list[tuple[str, str]]],
    pub_services: Mapping[str, "ServiceSpec"],
    pub_roles: Mapping[str, "RoleSpec"],
) -> tuple[str, dict[str, Any]]:
    """Build a collision-free, CJK-localized, denoised UML Swimlane Activity Diagram from PIM + AST."""
    from .dsl_mermaid_views import is_master_only_action, is_sync_glue_action

    non_wi_entities = {k: v for k, v in domain_entities.items() if k not in wi_names}

    from .dsl import BUILTIN_KERNEL_ENTITIES
    from .memory import BUILTIN_MEMORY_ACTIONS

    raw_actions: dict[str, "ActionSpec"] = {}
    for aname, aspec in onto.actions.items():
        if aname in BUILTIN_MEMORY_ACTIONS:
            continue
        if aspec.entity_cls is not None:
            if aspec.entity_cls.__name__ in wi_names or aspec.entity_cls.__name__ in BUILTIN_KERNEL_ENTITIES:
                continue
            parent = aspec.entity_cls.__oo_parent_entity__
            if parent is not None and aspec.method_name:
                p_key = f"{parent.__name__}.{aspec.method_name}"
                p_spec = onto.actions.get(p_key)
                if p_spec is not None and getattr(p_spec.fn, "__code__", None) is getattr(aspec.fn, "__code__", None):
                    continue
            if aspec.roles and all(r in onto.services for r in aspec.roles):
                any_role_allows = any(aname in rspec.allowed_actions for rspec in onto.roles.values())
                if not any_role_allows:
                    continue
        # RFC-0004 Denoising Rule 3: exclude external-sync-only technical glue from business swimlanes
        if onto.roles and is_sync_glue_action(onto, aname, aspec):
            continue
        raw_actions[aname] = aspec

    all_semantics: dict[str, dict[str, Any]] = {
        aname: onto._extract_action_semantics(aspec, domain_entities)
        for aname, aspec in raw_actions.items()
    }

    has_documents = any(onto.resolve_entity_kind(e) == "document" for e in non_wi_entities)
    is_large_or_typed = bool(
        len(non_wi_entities) >= 5
        or len(raw_actions) > 12
        or onto.entity_kinds
        or onto.modules
        or onto.flows
    )

    # RFC-0004 Denoising Rule 2: separate pure master-data CRUD out of transaction swimlanes on medium/large ontologies
    active_actions: dict[str, "ActionSpec"] = {}
    master_actions: dict[str, "ActionSpec"] = {}
    for aname, aspec in raw_actions.items():
        if has_documents and is_large_or_typed and is_master_only_action(onto, aspec, all_semantics[aname], non_wi_entities):
            master_actions[aname] = aspec
        else:
            active_actions[aname] = aspec
    if not active_actions:
        active_actions = dict(raw_actions)
        master_actions = {}

    semantics: dict[str, dict[str, Any]] = {aname: all_semantics[aname] for aname in active_actions}
    large_graph = len(active_actions) > 12

    lanes: dict[str, tuple[str, list[str], set[str]]] = {}

    def _ensure_lane(lane_id: str) -> str:
        if lane_id in lanes:
            return lane_id
        if lane_id == "PUB_SVC":
            title = "⚡ 公开服务"
        elif lane_id == "WEBHOOK_SVC":
            title = "🔗 外部系统回调"
        elif lane_id == "CORE_FLOW":
            core_lbl = (
                _short_title_cjk(onto, onto.description, fallback=onto.name, max_cols=20)
                if onto.description and onto._has_cjk(onto.description)
                else _san_cjk(onto, onto.name, max_cols=20)
            )
            title = f"⚙ {core_lbl}"
        elif lane_id in onto.roles:
            rspec = onto.roles[lane_id]
            icon = "💬" if rspec.public else "👤"
            disp = _short_title_cjk(onto, rspec.description, fallback=lane_id, max_cols=18)
            title = f"{icon} {disp}"
        elif lane_id in onto.agent_interfaces:
            aspec_a = onto.agent_interfaces[lane_id]
            icon = "🏢" if aspec_a.trust == "organ" else ("🤝" if aspec_a.trust == "counterparty" else "🤖")
            disp = _short_title_cjk(onto, aspec_a.description, fallback=lane_id, max_cols=18)
            title = f"{icon} {disp}"
        elif lane_id in onto.service_interfaces:
            sspec_i = onto.service_interfaces[lane_id]
            disp = _short_title_cjk(onto, sspec_i.description, fallback=lane_id, max_cols=18)
            title = f"🔌 {disp}"
        else:
            title = _san_cjk(onto, lane_id, max_cols=18)
        lanes[lane_id] = (title, [], set())
        return lane_id

    def _add_lane_node(lane_id: str, nid: str, decl: str) -> None:
        _ensure_lane(lane_id)
        _, decls, seen_ids = lanes[lane_id]
        if nid not in seen_ids:
            seen_ids.add(nid)
            decls.append(decl)

    action_lane: dict[str, str] = {}
    action_nid: dict[str, str] = {}
    action_roles_map: dict[str, list[str]] = {}
    pub_role_assigned_counts: dict[str, int] = {r: 0 for r in pub_roles}
    for aname, aspec in active_actions.items():
        sem = semantics[aname]
        ext_actor = next((r for r in aspec.roles if r in onto.agent_interfaces), None)
        matching_roles = [
            rname
            for rname, rspec in onto.roles.items()
            if rname in aspec.roles or aname in rspec.allowed_actions
        ]
        action_roles_map[aname] = matching_roles
        if ext_actor:
            lane = ext_actor
        elif matching_roles:
            matching_pub = [r for r in matching_roles if r in pub_roles]
            is_entry_create = bool(sem["creates"]) and not bool(sem["transitions"])
            if matching_pub and (
                is_entry_create
                or any(pub_role_assigned_counts.get(r, 0) == 0 for r in matching_pub)
            ):
                lane = next(
                    (r for r in matching_pub if pub_role_assigned_counts.get(r, 0) == 0),
                    matching_pub[0],
                )
                pub_role_assigned_counts[lane] = pub_role_assigned_counts.get(lane, 0) + 1
            else:
                lane = matching_roles[0]
        elif aspec.service_cls is not None and aspec.service_cls.__name__ in pub_services:
            svc_s_lane = onto.services.get(aspec.service_cls.__name__)
            op_s_lane = svc_s_lane.operations.get(aspec.method_name or "") if svc_s_lane else None
            lane = "WEBHOOK_SVC" if (op_s_lane is not None and op_s_lane.is_webhook) else "PUB_SVC"
        else:
            lane = "CORE_FLOW"

        action_lane[aname] = lane
        nid = onto._mm_id("BP_OP", aname)
        action_nid[aname] = nid

        action_title = wrap_cjk(_short_title_cjk(onto, aspec.description, fallback=aname, max_cols=34), max_cols=30, max_lines=2)
        sub_parts: list[str] = []
        if sem["transitions"]:
            t_ent, f_sts, t_st = sem["transitions"][0]
            t_cls = domain_entities.get(t_ent)
            t_zh = onto._mm_state_label(t_st, t_cls)
            if f_sts and len(f_sts) == 1:
                sub_parts.append(f"{onto._mm_state_label(f_sts[0], t_cls)} → {t_zh}")
            elif f_sts and len(f_sts) > 1:
                f_zhs = [onto._mm_state_label(s, t_cls) for s in f_sts[:2]]
                sub_parts.append(f"{'/'.join(f_zhs)}{'…' if len(f_sts) > 2 else ''} → {t_zh}")
            else:
                sub_parts.append(f"→ {t_zh}")
        elif sem["creates"]:
            c_ent, c_st = sem["creates"][0]
            c_cls = domain_entities.get(c_ent)
            if c_st:
                sub_parts.append(f"初始：{onto._mm_state_label(c_st, c_cls)}")
            elif not onto._has_cjk(action_title):
                sub_parts.append(f"创建 {c_ent}")
        label = f"⚡ {action_title}" + (f"<br/>{' · '.join(sub_parts)}" if sub_parts else "")
        _add_lane_node(lane, nid, f'{nid}["{label}"]')

    pub_ro_nids: list[str] = []
    for sname, sspec in pub_services.items():
        for oname, ospec in sspec.operations.items():
            if not ospec.readonly:
                continue
            full_name = f"{sname}.{oname}"
            nid = onto._mm_id("BP_OP", full_name)
            ro_desc = ospec.description if (ospec.description and ospec.description.strip() != oname) else ""
            ro_title = _short_title_cjk(onto, ro_desc, fallback=full_name, max_cols=28)
            _add_lane_node("PUB_SVC", nid, f'{nid}["⚡ {ro_title} (只读)"]')
            pub_ro_nids.append(nid)

    role_sop_nid: dict[str, str] = {}
    for rname, rspec in onto.roles.items():
        _ensure_lane(rname)
        if rspec.sops:
            first_trigger = wrap_cjk(_san_cjk(onto, rspec.sops[0].trigger or rspec.sops[0].name, max_cols=36), max_cols=20, max_lines=2)
            sop_id = onto._mm_id("BP_SOP", rname)
            _add_lane_node(rname, sop_id, f'{sop_id}["📋 指引：{first_trigger}"]')
            role_sop_nid[rname] = sop_id

    bp_edges: list[str] = []
    bp_edge_set: set[str] = set()
    in_degree: dict[str, int] = {nid: 0 for nid in action_nid.values()}
    dispatched_lane_pairs: set[tuple[str, str]] = set()
    final_nodes: list[str] = []

    def _add_bp_edge(src: str, arrow: str, dst: str, *, count_in_degree: bool = True) -> None:
        line = f"    {src} {arrow} {dst}"
        if line not in bp_edge_set:
            bp_edge_set.add(line)
            bp_edges.append(line)
            if count_in_degree and dst in in_degree:
                in_degree[dst] += 1

    creators_by_entity: dict[str, list[str]] = {}
    for aname, sem in semantics.items():
        for ent_name, _ in sem["creates"]:
            creators_by_entity.setdefault(ent_name, []).append(aname)
    for aname, sem in semantics.items():
        state_req_ents = {en for en, _ in sem.get("state_requires", ())}
        for req_ent in sem["requires"]:
            if req_ent in state_req_ents:
                continue
            if any(c_ent == req_ent for c_ent, _ in sem["creates"]):
                continue
            # RFC-0004 Denoising Rule 1: cut master/ledger -> document Cartesian tx.require reference edges
            if has_documents and is_large_or_typed and onto.resolve_entity_kind(req_ent) in ("master", "ledger"):
                continue
            for creator in creators_by_entity.get(req_ent, ()):
                if creator != aname and not semantics[creator]["transitions"]:
                    _add_bp_edge(action_nid[creator], "-->", action_nid[aname])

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
        for ent_name, req_sts in sem.get("state_requires", ()):
            for r_st in req_sts:
                if aname not in consumers.setdefault((ent_name, r_st), []):
                    consumers[(ent_name, r_st)].append(aname)

    def _find_agent_skill(aspec_a: "AgentInterfaceSpec", op_lbl: str) -> "SkillSpec | None":
        return next((s for s in aspec_a.skills if s.name == op_lbl), None)

    def _wi_handoff_label(target: str, op_lbl: str, *, is_outbox: bool = False) -> str:
        if target in onto.agent_interfaces:
            sk = _find_agent_skill(onto.agent_interfaces[target], op_lbl)
            if sk and sk.description:
                short = _short_title_cjk(onto, sk.description, fallback="", max_cols=14)
                if short and onto._has_cjk(short) and not re.search(r"[A-Za-z_]{4,}", short):
                    return f"异步派单：{short}"
            return "异步派单"
        if target in onto.service_interfaces:
            op_s = onto.service_interfaces[target].operations.get(op_lbl)
            prefix = "异步外发" if is_outbox else "异步通知"
            if op_s and op_s.description:
                short = _short_title_cjk(onto, op_s.description, fallback="", max_cols=14)
                if short and onto._has_cjk(short):
                    return f"{prefix}：{short}"
            return prefix
        return "异步交接"

    for (ent_name, state), prod_list in producers.items():
        cons_list = consumers.get((ent_name, state), [])
        for prod in prod_list:
            prod_disps = action_dispatches.get(prod, [])
            prod_ob = set(action_outbox_dispatches.get(prod, []))
            for cons in cons_list:
                if prod == cons:
                    continue
                # RFC-0004 Denoising Rule 4: suppress noisy reverse-loop edges on large diagrams (details live in FSM)
                if large_graph and state == "draft" and "unaudit" in (active_actions[prod].method_name or prod).lower():
                    continue
                cons_lane = action_lane[cons]
                matching_wi = next((op_lbl for tgt, op_lbl in prod_disps if tgt == cons_lane), None)
                if matching_wi is not None:
                    lbl = _wi_handoff_label(cons_lane, matching_wi, is_outbox=(cons_lane, matching_wi) in prod_ob)
                    _add_bp_edge(action_nid[prod], f"==>|{lbl}|", action_nid[cons])
                    dispatched_lane_pairs.add((prod, cons_lane))
                else:
                    _add_bp_edge(action_nid[prod], "-->", action_nid[cons])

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

    _negative_terminals = frozenset({"cancelled", "canceled", "archived", "force_closed", "voided", "aborted"})
    for aname, sem in semantics.items():
        for ent_name, _, to_st in sem["transitions"]:
            ecls = non_wi_entities.get(ent_name)
            if ecls is not None and ecls.__oo_transitions__ and to_st in ecls.__oo_transitions__:
                if len(ecls.__oo_transitions__[to_st]) == 0:
                    if large_graph and to_st in _negative_terminals:
                        continue
                    end_nid = onto._mm_id("BP_END", f"{ent_name}_{to_st}")
                    end_zh = onto._mm_state_label(to_st, ecls)
                    _add_lane_node(action_lane[aname], end_nid, f'{end_nid}(("结束<br/>{end_zh}"))')
                    _add_bp_edge(action_nid[aname], "-->", end_nid)
                    if end_nid not in final_nodes:
                        final_nodes.append(end_nid)

    role_hard_targets: dict[str, set[str]] = {}
    for aname, disps in action_dispatches.items():
        if aname not in action_nid:
            continue
        src_lane = action_lane[aname]
        ob_set = set(action_outbox_dispatches.get(aname, []))
        for tgt, op_lbl in disps:
            role_hard_targets.setdefault(src_lane, set()).add(tgt)
            if (aname, tgt) in dispatched_lane_pairs:
                continue
            if tgt in onto.roles or tgt in onto.agent_interfaces or tgt in onto.service_interfaces:
                recv_nid = onto._mm_id("BP_RECV", f"{tgt}_{op_lbl or 'workitem'}")
                is_ob = (tgt, op_lbl) in ob_set
                if tgt in onto.service_interfaces:
                    sspec_i = onto.service_interfaces[tgt]
                    disp_t = _short_title_cjk(onto, sspec_i.description, fallback=tgt, max_cols=18)
                    op_s = sspec_i.operations.get(op_lbl)
                    op_disp = _short_title_cjk(onto, op_s.description if op_s else "", fallback=op_lbl, max_cols=18) if op_lbl else ""
                    recv_lbl = f"🔌 {disp_t}" + (f"<br/>{op_disp}" if op_disp else "")
                elif tgt in onto.agent_interfaces:
                    aspec_a = onto.agent_interfaces[tgt]
                    a_icon = "🏢" if aspec_a.trust == "organ" else ("🤝" if aspec_a.trust == "counterparty" else "🤖")
                    disp_t = _short_title_cjk(onto, aspec_a.description, fallback=tgt, max_cols=18)
                    sk = _find_agent_skill(aspec_a, op_lbl)
                    raw_sk_desc = sk.description if (sk and onto._has_cjk(sk.description)) else ""
                    sk_disp = _short_title_cjk(onto, raw_sk_desc, fallback="", max_cols=18) if raw_sk_desc else ""
                    recv_lbl = f"{a_icon} {disp_t}" + (f"<br/>{sk_disp}" if sk_disp else "")
                else:
                    disp_t = _short_title_cjk(onto, onto.roles[tgt].description, fallback=tgt, max_cols=18)
                    recv_lbl = f"📨 {disp_t}" + (f"<br/>{_san_cjk(onto, op_lbl, max_cols=18)}" if op_lbl else "")
                _add_lane_node(tgt, recv_nid, f'{recv_nid}["{recv_lbl}"]')
                lbl = _wi_handoff_label(tgt, op_lbl, is_outbox=is_ob)
                _add_bp_edge(action_nid[aname], f"==>|{lbl}|", recv_nid)
                if tgt in onto.agent_interfaces and src_lane in onto.roles:
                    reply_target_nid = role_sop_nid.get(src_lane) or action_nid[aname]
                    _add_bp_edge(recv_nid, "-.->|回执回报|", reply_target_nid, count_in_degree=False)

    def _lane_anchor(lane_id: str) -> str:
        if lane_id in role_sop_nid:
            return role_sop_nid[lane_id]
        if lane_id in lanes and lanes[lane_id][2]:
            return next(iter(lanes[lane_id][2]))
        nid = onto._mm_id("BP_EXT", lane_id)
        if lane_id in onto.service_interfaces:
            sspec_i = onto.service_interfaces[lane_id]
            ops = list(sspec_i.operations.values())
            s_tag = "外部只读" if (ops and all(op.readonly for op in ops)) else "外部服务"
            disp = _short_title_cjk(onto, sspec_i.description, fallback=lane_id, max_cols=18)
            _add_lane_node(lane_id, nid, f'{nid}["🔌 {disp} ({s_tag})"]')
        elif lane_id in onto.agent_interfaces:
            aspec_a = onto.agent_interfaces[lane_id]
            a_icon = "🏢" if aspec_a.trust == "organ" else ("🤝" if aspec_a.trust == "counterparty" else "🤖")
            disp = _short_title_cjk(onto, aspec_a.description, fallback=lane_id, max_cols=18)
            _add_lane_node(lane_id, nid, f'{nid}["{a_icon} {disp}"]')
        else:
            disp = _short_title_cjk(onto, onto.roles[lane_id].description, fallback=lane_id, max_cols=18) if lane_id in onto.roles else lane_id
            _add_lane_node(lane_id, nid, f'{nid}["👤 {disp}"]')
        return nid

    for rname, rspec in onto.roles.items():
        lane_root_ops = [
            action_nid[aname]
            for aname, lname in action_lane.items()
            if lname == rname and in_degree.get(action_nid[aname], 0) == 0
        ]
        if rname in role_sop_nid:
            if lane_root_ops:
                _add_bp_edge(role_sop_nid[rname], "-.->", lane_root_ops[0], count_in_degree=False)
            else:
                own_lane_ops = [
                    action_nid[aname]
                    for aname, lname in action_lane.items()
                    if lname == rname
                ]
                if own_lane_ops:
                    _add_bp_edge(role_sop_nid[rname], "-.->", own_lane_ops[0], count_in_degree=False)
                else:
                    # Shared-action fallback: connect Role SOP to its authorized active actions in other lanes
                    # so no Role with active allowed_actions ever becomes a dead-end island!
                    shared_ops = [
                        action_nid[aname]
                        for aname, rlist in action_roles_map.items()
                        if rname in rlist and aname in action_nid
                    ]
                    for snid in shared_ops[:3]:
                        _add_bp_edge(role_sop_nid[rname], "-.->|可执行|", snid, count_in_degree=False)

        r_anchor = _lane_anchor(rname)
        hard_tgts = role_hard_targets.get(rname, set())
        for tgt in rspec.can_delegate_to:
            if tgt in hard_tgts:
                continue
            if tgt not in onto.roles and tgt not in onto.service_interfaces and tgt not in onto.agent_interfaces:
                continue
            t_anchor = _lane_anchor(tgt)
            if tgt in onto.service_interfaces:
                ops = list(onto.service_interfaces[tgt].operations.values())
                if ops and all(op.readonly for op in ops):
                    _add_bp_edge(r_anchor, "-.->|只读参考|", t_anchor)
                    continue
            _add_bp_edge(r_anchor, "-.->|可委派 / SOP|", t_anchor)

    # Use horizontal swimlanes (flowchart LR) when >= 4 non-empty swimlanes so aspect ratio stays balanced (not 4.4:1!)
    non_empty_lanes = [lid for lid, (_t, decls, _) in lanes.items() if decls]
    direction = "LR" if len(non_empty_lanes) >= 4 else "TB"
    top_lines: list[str] = [FLOWCHART_INIT, f"flowchart {direction}"]
    if pub_services or pub_roles:
        top_lines.append('    EXT_USER(["🌐 外部调用方 / 客户"])')
        for ro_nid in pub_ro_nids:
            _add_bp_edge("EXT_USER", "-->", ro_nid)
        for aname, aspec in active_actions.items():
            if aspec.service_cls is not None and aspec.service_cls.__name__ in pub_services:
                svc_s = onto.services.get(aspec.service_cls.__name__)
                op_s = svc_s.operations.get(aspec.method_name or "") if svc_s else None
                if op_s is not None and op_s.public and not op_s.is_webhook:
                    _add_bp_edge("EXT_USER", "-->", action_nid[aname])
        for rname in pub_roles:
            _add_bp_edge("EXT_USER", "-->", _lane_anchor(rname))
    else:
        root_nids = [nid for nid, deg in in_degree.items() if deg == 0]
        if root_nids:
            top_lines.append('    BP_START(("●"))')
            for rnid in root_nids:
                _add_bp_edge("BP_START", "-->", rnid)

    ordered_lane_ids: list[str] = []
    if "PUB_SVC" in lanes:
        ordered_lane_ids.append("PUB_SVC")
    for rname in onto.roles:
        if rname in lanes and onto.roles[rname].public:
            ordered_lane_ids.append(rname)
    for rname in onto.roles:
        if rname in lanes and not onto.roles[rname].public:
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
        top_lines.append(f'    subgraph {onto._mm_id("LANE", lid)}["{title}"]')
        for decl in decls:
            top_lines.append(f"        {decl}")
        top_lines.append("    end")

    top_lines.extend(bp_edges)
    if final_nodes:
        top_lines.append("    classDef finalNode stroke-width:3px;")
        top_lines.append(f"    class {','.join(final_nodes)} finalNode;")

    return "\n".join(top_lines), {
        "active_actions": active_actions,
        "master_actions": master_actions,
        "semantics": semantics,
        "all_semantics": all_semantics,
        "action_lane": action_lane,
    }
