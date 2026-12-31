"""Pure-PIM Advanced Mermaid Blueprint Views (RFC-0004 · ZERO SQLAlchemy / ZERO IO).

Provides cognitive-scale projections for all ontologies:
* ``is_sync_glue_action`` / ``is_master_only_action`` -- Deterministic denoising classifiers
* ``render_happy_path``                               -- Deterministic optimistic main-trunk swimlane + omitted branches
* ``render_master_data_governance``                   -- Dedicated master-data lifecycle view
* ``render_value_stream_overview``                    -- L1 Role x Core Document bird's-eye (<= 12 nodes)
* ``render_process_flows``                            -- L2 End-to-end scenario swimlanes (auto or @onto.flow)
* ``render_module_overview``                          -- L1 Static module dependency overview
* ``render_module_class_diagrams``                    -- L2 Per-module focused classDiagrams with stubs
"""

from __future__ import annotations

from collections import deque
from typing import TYPE_CHECKING, Any, Mapping

if TYPE_CHECKING:
    from .dsl import ActionSpec, Entity, Ontology


def _safe_id(onto: "Ontology", prefix: str, raw: str) -> str:
    return onto._mm_id(prefix, raw)


def is_sync_glue_action(onto: "Ontology", aname: str, aspec: "ActionSpec") -> bool:
    """Return True iff ``aspec`` is external-system-only sync glue (no internal Role/public/Clock access)."""
    from .dsl import WorkItem

    if aspec.entity_cls is not None and issubclass(aspec.entity_cls, WorkItem):
        return False
    if aname in onto.schedules or "ClockDaemon" in aspec.roles:
        return False
    if aspec.service_cls is not None and aspec.service_cls.__name__ in onto.public_services:
        return False
    has_internal_role = any(r in onto.roles for r in aspec.roles) or any(
        aname in rspec.allowed_actions for rspec in onto.roles.values()
    )
    if has_internal_role:
        return False
    has_ext_service_role = any(r in onto.service_interfaces for r in aspec.roles)
    return has_ext_service_role


def is_master_only_action(
    onto: "Ontology",
    aspec: "ActionSpec",
    sem: Mapping[str, Any],
    non_wi_entities: Mapping[str, type["Entity"]],
) -> bool:
    """Return True iff every entity created/transitioned/updated by ``aspec`` has kind == 'master'."""
    touched: set[str] = set()
    if aspec.entity_cls is not None and aspec.entity_cls.__name__ in non_wi_entities:
        touched.add(aspec.entity_cls.__name__)
    for ename, _ in sem.get("creates", ()):
        if ename in non_wi_entities:
            touched.add(ename)
    for ename, _, _ in sem.get("transitions", ()):
        if ename in non_wi_entities:
            touched.add(ename)
    for ename, _ in sem.get("updates", ()):
        if ename in non_wi_entities:
            touched.add(ename)
    if not touched:
        return False
    return all(onto.resolve_entity_kind(e) == "master" for e in touched)


def _is_webhook_action(onto: "Ontology", aspec: "ActionSpec") -> bool:
    if aspec.service_cls is None or not aspec.method_name:
        return False
    sspec = onto.services.get(aspec.service_cls.__name__)
    ospec = sspec.operations.get(aspec.method_name) if sspec is not None else None
    return bool(ospec is not None and ospec.is_webhook)


def _action_primary_entities(
    aspec: "ActionSpec",
    sem: Mapping[str, Any],
    non_wi_entities: Mapping[str, type["Entity"]],
) -> list[str]:
    out: list[str] = []
    if aspec.entity_cls is not None and aspec.entity_cls.__name__ in non_wi_entities:
        out.append(aspec.entity_cls.__name__)
    for ename, _ in sem.get("creates", ()):
        if ename in non_wi_entities and ename not in out:
            out.append(ename)
    for ename, _, _ in sem.get("transitions", ()):
        if ename in non_wi_entities and ename not in out:
            out.append(ename)
    for ename, _ in sem.get("updates", ()):
        if ename in non_wi_entities and ename not in out:
            out.append(ename)
    for ename, _ in sem.get("state_requires", ()):
        if ename in non_wi_entities and ename not in out:
            out.append(ename)
    return out


def _primary_parent_doc(
    ename: str,
    non_wi_entities: Mapping[str, type["Entity"]],
    stateful_docs: set[str],
) -> str:
    """Map subordinate line-item entities onto their parent stateful document."""
    if ename in stateful_docs:
        return ename
    ecls = non_wi_entities.get(ename)
    if ecls is None:
        return ename
    for tgt in ecls.__oo_refs__.values():
        if tgt in stateful_docs:
            return tgt
    return ename


def render_master_data_governance(
    onto: "Ontology",
    *,
    master_actions: Mapping[str, "ActionSpec"],
    semantics: Mapping[str, Mapping[str, Any]],
    non_wi_entities: Mapping[str, type["Entity"]],
) -> str:
    """Render a compact master-data governance view separated from transactional swimlanes."""
    from .dsl_mermaid import FLOWCHART_INIT, _compact_entity_title, _short_title_cjk, wrap_cjk

    if not master_actions:
        return ""

    by_entity: dict[str, list[tuple[str, str]]] = {}
    for aname, aspec in master_actions.items():
        sem = semantics.get(aname, {})
        ents = _action_primary_entities(aspec, sem, non_wi_entities)
        a_lbl = _short_title_cjk(onto, aspec.description, fallback=aspec.method_name or aname, max_cols=22)
        for ename in ents:
            by_entity.setdefault(ename, []).append((aname, a_lbl))

    if not by_entity:
        return ""

    direction = "TB" if len(by_entity) >= 3 else "LR"
    lines: list[str] = [FLOWCHART_INIT, f"flowchart {direction}"]
    lines.append('    subgraph MASTER_GOV["📚 主数据治理（独立于交易主干流）"]')
    for ename, acts in by_entity.items():
        ecls = non_wi_entities[ename]
        elbl = _compact_entity_title(onto, ecls, max_cols=20)
        act_preview = " · ".join(lbl for _, lbl in acts[:4])
        if len(acts) > 4:
            act_preview += f" 等{len(acts)}项"
        act_wrapped = wrap_cjk(act_preview, max_cols=26, max_lines=2)
        nid = _safe_id(onto, "MG", ename)
        lines.append(f'        {nid}["🗂 {elbl}<br/>{act_wrapped}"]')
    lines.append("    end")
    return "\n".join(lines)


def render_value_stream_overview(
    onto: "Ontology",
    *,
    active_actions: Mapping[str, "ActionSpec"],
    semantics: Mapping[str, Mapping[str, Any]],
    action_lane: Mapping[str, str],
    action_dispatches: Mapping[str, list[tuple[str, str]]],
    action_outbox_dispatches: Mapping[str, list[tuple[str, str]]],
    non_wi_entities: Mapping[str, type["Entity"]],
) -> str:
    """Render L1 Value Stream Overview (Role x Core Document coarse stages, <= 12 nodes)."""
    from .dsl_mermaid import FLOWCHART_INIT, _compact_entity_title, _short_title_cjk, wrap_cjk

    stateful_docs = {
        ename
        for ename, ecls in non_wi_entities.items()
        if onto.resolve_entity_kind(ename) == "document" and bool(ecls.__oo_transitions__)
    }
    doc_entities = {
        ename for ename in non_wi_entities if onto.resolve_entity_kind(ename) == "document"
    }
    if not doc_entities:
        return ""

    # Group actions into coarse (lane, root_doc) stages
    stage_actions: dict[tuple[str, str], list[str]] = {}
    action_to_stage: dict[str, tuple[str, str]] = {}
    for aname, aspec in active_actions.items():
        sem = semantics.get(aname, {})
        ents = _action_primary_entities(aspec, sem, non_wi_entities)
        doc_targets = [
            _primary_parent_doc(e, non_wi_entities, stateful_docs)
            for e in ents
            if e in doc_entities
        ]
        if not doc_targets:
            continue
        root_doc = doc_targets[0]
        lane = action_lane.get(aname, "CORE_FLOW")
        key = (lane, root_doc)
        stage_actions.setdefault(key, []).append(aname)
        action_to_stage[aname] = key

    if len(stage_actions) < 2:
        return ""

    def _lane_title(lid: str) -> str:
        if lid == "WEBHOOK_SVC":
            return "外部系统回调"
        if lid in onto.roles:
            return _short_title_cjk(onto, onto.roles[lid].description, fallback=lid, max_cols=16)
        if lid in onto.agent_interfaces:
            return _short_title_cjk(onto, onto.agent_interfaces[lid].description, fallback=lid, max_cols=16)
        if lid in onto.service_interfaces:
            return _short_title_cjk(onto, onto.service_interfaces[lid].description, fallback=lid, max_cols=16)
        return "核心流程"

    # Cap to <= 12 primary stages if an ontology is huge by merging minor stages onto main doc owner
    stage_keys = list(stage_actions.keys())
    if len(stage_keys) > 12:
        # Keep the dominant role per document (most actions) up to 12
        by_doc: dict[str, list[tuple[str, str]]] = {}
        for sk in stage_keys:
            by_doc.setdefault(sk[1], []).append(sk)
        kept: list[tuple[str, str]] = []
        remap: dict[tuple[str, str], tuple[str, str]] = {}
        for doc_n, sks in by_doc.items():
            sks_sorted = sorted(sks, key=lambda k: len(stage_actions[k]), reverse=True)
            primary = sks_sorted[0]
            kept.append(primary)
            for other in sks_sorted[1:]:
                if len(kept) < 12 and len(stage_actions[other]) >= 2:
                    kept.append(other)
                else:
                    remap[other] = primary
                    stage_actions[primary].extend(stage_actions[other])
        for aname, st in list(action_to_stage.items()):
            if st in remap:
                action_to_stage[aname] = remap[st]
        stage_keys = kept[:12]

    stage_nid: dict[tuple[str, str], str] = {
        sk: _safe_id(onto, "VS", f"{sk[0]}_{sk[1]}") for sk in stage_keys
    }

    lines: list[str] = [FLOWCHART_INIT, "flowchart LR"]
    for sk in stage_keys:
        lane, doc_n = sk
        ecls = non_wi_entities[doc_n]
        elbl = _compact_entity_title(onto, ecls, max_cols=18)
        rlbl = _lane_title(lane)
        act_titles = []
        for aname in stage_actions[sk][:3]:
            t = _short_title_cjk(onto, active_actions[aname].description, fallback=aname, max_cols=14)
            if t not in act_titles:
                act_titles.append(t)
        sub = wrap_cjk(" · ".join(act_titles), max_cols=24, max_lines=2)
        lane_icon = "🔗" if lane == "WEBHOOK_SVC" else "👤"
        lines.append(f'    {stage_nid[sk]}["{lane_icon} {rlbl}<br/>📄 {elbl}<br/>{sub}"]')

    ext_nodes_added: set[str] = set()
    edge_set: set[str] = set()

    def _add_edge(line: str) -> None:
        if line not in edge_set:
            edge_set.add(line)
            lines.append(line)

    # 1. Stage -> Stage via document create/require/transition flow
    doc_creators: dict[str, list[tuple[str, str]]] = {}
    for aname, st in action_to_stage.items():
        if st not in stage_nid:
            continue
        sem = semantics.get(aname, {})
        for c_ent, _ in sem.get("creates", ()):
            if c_ent in doc_entities:
                pdoc = _primary_parent_doc(c_ent, non_wi_entities, stateful_docs)
                if st not in doc_creators.setdefault(pdoc, []):
                    doc_creators[pdoc].append(st)

    for aname, st in action_to_stage.items():
        if st not in stage_nid:
            continue
        sem = semantics.get(aname, {})
        for req_ent in sem.get("requires", ()):
            if req_ent not in doc_entities:
                continue
            pdoc = _primary_parent_doc(req_ent, non_wi_entities, stateful_docs)
            if pdoc == st[1]:
                continue
            for src_st in doc_creators.get(pdoc, ()):
                if src_st != st and src_st in stage_nid:
                    _add_edge(f"    {stage_nid[src_st]} -->|流转| {stage_nid[st]}")

    # Same-document cross-role handoff (e.g. creator role -> auditor role)
    producers_by_state: dict[tuple[str, str], list[tuple[str, str]]] = {}
    consumers_by_state: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for aname, st in action_to_stage.items():
        if st not in stage_nid:
            continue
        sem = semantics.get(aname, {})
        for c_ent, init_st in sem.get("creates", ()):
            if init_st and c_ent in doc_entities:
                producers_by_state.setdefault((c_ent, init_st), []).append(st)
        for t_ent, f_sts, t_st in sem.get("transitions", ()):
            if t_ent in doc_entities:
                producers_by_state.setdefault((t_ent, t_st), []).append(st)
                for f_st in f_sts:
                    consumers_by_state.setdefault((t_ent, f_st), []).append(st)
        for r_ent, r_sts in sem.get("state_requires", ()):
            if r_ent in doc_entities:
                for r_st in r_sts:
                    if st not in consumers_by_state.setdefault((r_ent, r_st), []):
                        consumers_by_state[(r_ent, r_st)].append(st)

    for key, prods in producers_by_state.items():
        for src_st in prods:
            for dst_st in consumers_by_state.get(key, ()):
                if src_st != dst_st and src_st in stage_nid and dst_st in stage_nid:
                    _add_edge(f"    {stage_nid[src_st]} -->|交接| {stage_nid[dst_st]}")

    # 2. Async WorkItem & ServiceOutbox dispatches to external agents / business services
    for aname, st in action_to_stage.items():
        if st not in stage_nid:
            continue
        ob_set = set(action_outbox_dispatches.get(aname, []))
        for tgt, op_lbl in action_dispatches.get(aname, []):
            if tgt in onto.agent_interfaces:
                ext_id = _safe_id(onto, "VS_EXT", tgt)
                if ext_id not in ext_nodes_added:
                    ext_nodes_added.add(ext_id)
                    a_spec = onto.agent_interfaces[tgt]
                    icon = "🏢" if a_spec.trust == "organ" else ("🤝" if a_spec.trust == "counterparty" else "🤖")
                    lbl = _short_title_cjk(onto, a_spec.description, fallback=tgt, max_cols=18)
                    lines.append(f'    {ext_id}["{icon} {lbl}"]')
                _add_edge(f"    {stage_nid[st]} ==>|异步派单| {ext_id}")
            elif tgt in onto.service_interfaces and (tgt, op_lbl) in ob_set:
                ext_id = _safe_id(onto, "VS_EXT", tgt)
                if ext_id not in ext_nodes_added:
                    ext_nodes_added.add(ext_id)
                    s_spec = onto.service_interfaces[tgt]
                    lbl = _short_title_cjk(onto, s_spec.description, fallback=tgt, max_cols=18)
                    lines.append(f'    {ext_id}["🔌 {lbl}"]')
                _add_edge(f"    {stage_nid[st]} ==>|异步外发| {ext_id}")
            elif tgt in onto.roles:
                # Cross-role async WorkItem handoff
                for cand_st in stage_keys:
                    if cand_st[0] == tgt and cand_st != st:
                        _add_edge(f"    {stage_nid[st]} ==>|协作派单| {stage_nid[cand_st]}")
                        break

    return "\n".join(lines)


def _auto_discover_flow_specs(
    onto: "Ontology",
    *,
    active_actions: Mapping[str, "ActionSpec"],
    semantics: Mapping[str, Mapping[str, Any]],
    non_wi_entities: Mapping[str, type["Entity"]],
    restrict_docs: set[str] | None = None,
    min_flows: int = 2,
) -> list[dict[str, Any]]:
    """Discover clean end-to-end transaction value streams via strong document Ref chains."""
    from .dsl_mermaid import _compact_entity_title

    stateful_docs = {
        ename
        for ename, ecls in non_wi_entities.items()
        if onto.resolve_entity_kind(ename) == "document"
        and bool(ecls.__oo_transitions__)
        and (restrict_docs is None or ename in restrict_docs)
    }
    if len(stateful_docs) < min_flows:
        return []

    # Map each stateful doc to its creating Service(s) / module to distinguish intra-stream vs cross-stream optional Refs
    doc_owners: dict[str, set[str]] = {d: set() for d in stateful_docs}
    for aname, aspec in active_actions.items():
        owner_tag = (
            f"svc:{aspec.service_cls.__name__}"
            if aspec.service_cls is not None
            else (f"mod:{onto.action_modules[aname]}" if aname in onto.action_modules else "")
        )
        if not owner_tag:
            continue
        for c_ent, _ in semantics.get(aname, {}).get("creates", ()):
            if c_ent in doc_owners:
                doc_owners[c_ent].add(owner_tag)
    for d in stateful_docs:
        if d in onto.entity_modules:
            doc_owners[d].add(f"mod:{onto.entity_modules[d]}")

    strong_children: dict[str, set[str]] = {d: set() for d in stateful_docs}
    strong_parents: dict[str, set[str]] = {d: set() for d in stateful_docs}
    for doc_name in stateful_docs:
        ecls = non_wi_entities[doc_name]
        doc_ref_targets = {
            t for t in ecls.__oo_refs__.values() if t in stateful_docs and t != doc_name
        }
        for fname, tgt in ecls.__oo_refs__.items():
            if tgt not in stateful_docs or tgt == doc_name:
                continue
            fmeta = ecls.__oo_fields__.get(fname)
            is_optional_cross = bool(
                fmeta is not None
                and (
                    fmeta.nullable
                    or (isinstance(fmeta.default, str) and fmeta.default == "")
                )
            )
            same_owner = bool(doc_owners.get(doc_name) & doc_owners.get(tgt))
            if is_optional_cross and not same_owner and len(doc_ref_targets) == 1:
                continue
            strong_children[tgt].add(doc_name)
            strong_parents[doc_name].add(tgt)

    # Identify hub documents (referenced from >= 2 distinct stateful documents, like settlement/voucher)
    hub_docs = {d for d in stateful_docs if len(strong_parents[d]) >= 2}
    roots = [d for d in stateful_docs if not strong_parents[d]]
    if not roots:
        roots = sorted(stateful_docs)

    flows: list[dict[str, Any]] = []
    covered_non_hub: set[str] = set()
    for root in sorted(roots):
        if root in hub_docs:
            continue
        chain: list[str] = []
        queue = [root]
        seen: set[str] = set()
        while queue:
            cur = queue.pop(0)
            if cur in seen:
                continue
            seen.add(cur)
            chain.append(cur)
            if cur not in hub_docs:
                covered_non_hub.add(cur)
            for ch in sorted(strong_children.get(cur, ())):
                if ch not in seen:
                    queue.append(ch)
        root_title = _compact_entity_title(onto, non_wi_entities[root], max_cols=16)
        flows.append(
            {
                "name": f"flow_{root.lower()}",
                "title": f"{root_title}协同主流程",
                "description": f"围绕「{root_title}」展开的端到端跨岗位业务流",
                "entities": tuple(chain),
                "work_items": (),
                "roles": (),
                "hub_docs": hub_docs,
                "primary_docs": tuple(d for d in chain if d not in hub_docs),
            }
        )

    # Any remaining standalone hub actions (e.g. internal transfer not referencing any upstream doc)
    uncovered = [d for d in sorted(stateful_docs) if d not in covered_non_hub and d not in hub_docs]
    for u in uncovered:
        utitle = _compact_entity_title(onto, non_wi_entities[u], max_cols=16)
        flows.append(
            {
                "name": f"flow_{u.lower()}",
                "title": f"{utitle}业务流",
                "description": f"「{utitle}」端到端处理流",
                "entities": (u,),
                "work_items": (),
                "roles": (),
                "hub_docs": hub_docs,
                "primary_docs": (u,),
            }
        )

    # Merge tiny 1-entity flows that have <= 2 actions together if there are > 4 flows
    if len(flows) > 4:
        major = [f for f in flows if len(f["entities"]) >= 2]
        minor = [f for f in flows if len(f["entities"]) < 2]
        if major and len(minor) >= 2:
            merged_ents = tuple(dict.fromkeys(e for f in minor for e in f["entities"]))
            major.append(
                {
                    "name": "flow_other_ops",
                    "title": "其他独立单据协同流",
                    "description": "其他独立单据协同流程",
                    "entities": merged_ents,
                    "work_items": (),
                    "roles": (),
                    "hub_docs": hub_docs,
                    "primary_docs": merged_ents,
                }
            )
            flows = major

    return flows if len(flows) >= min_flows else []


def render_process_flows(
    onto: "Ontology",
    *,
    active_actions: Mapping[str, "ActionSpec"],
    semantics: Mapping[str, Mapping[str, Any]],
    action_lane: Mapping[str, str],
    action_dispatches: Mapping[str, list[tuple[str, str]]],
    action_outbox_dispatches: Mapping[str, list[tuple[str, str]]],
    non_wi_entities: Mapping[str, type["Entity"]],
    wi_names: set[str],
) -> dict[str, dict[str, Any]]:
    """Render L2 focused end-to-end business process swimlane diagrams (each <= ~15 nodes)."""
    from .dsl_mermaid import FLOWCHART_INIT, _short_title_cjk, wrap_cjk

    stateful_docs = {
        ename
        for ename, ecls in non_wi_entities.items()
        if onto.resolve_entity_kind(ename) == "document" and bool(ecls.__oo_transitions__)
    }

    if onto.flows:
        flow_defs = [
            {
                "name": fs.name,
                "title": fs.title,
                "description": fs.description,
                "entities": fs.entities,
                "work_items": fs.work_items,
                "roles": fs.roles,
                "hub_docs": set(),
                "primary_docs": fs.entities,
            }
            for fs in onto.flows.values()
        ]
        # Preserve any standalone stateful document entities NOT covered by explicit onto.flow(...) declarations
        explicit_covered: set[str] = {e for fd in flow_defs for e in fd["entities"]}
        remaining_docs = {d for d in stateful_docs if d not in explicit_covered}
        if remaining_docs:
            extra_flows = _auto_discover_flow_specs(
                onto,
                active_actions=active_actions,
                semantics=semantics,
                non_wi_entities=non_wi_entities,
                restrict_docs=remaining_docs,
                min_flows=1,
            )
            existing_names = {fd["name"] for fd in flow_defs}
            for ef in extra_flows:
                if ef["name"] not in existing_names:
                    flow_defs.append(ef)
                    existing_names.add(ef["name"])
    elif len(active_actions) > 12:
        flow_defs = _auto_discover_flow_specs(
            onto,
            active_actions=active_actions,
            semantics=semantics,
            non_wi_entities=non_wi_entities,
        )
    else:
        return {}

    if not flow_defs:
        return {}

    # Pre-compute entity -> flows and role -> flows for accurate cross-flow hop attribution
    entity_to_flow_titles: dict[str, list[str]] = {}
    all_flow_primary_entities: set[str] = set()
    for fd in flow_defs:
        for e in fd.get("primary_docs", fd["entities"]):
            all_flow_primary_entities.add(e)
            bucket = entity_to_flow_titles.setdefault(e, [])
            if fd["title"] not in bucket:
                bucket.append(fd["title"])

    def _action_ref_targets(aspec: "ActionSpec") -> set[str]:
        targets: set[str] = set()
        if aspec.params_model is None:
            return targets
        for pname, finfo in aspec.params_model.model_fields.items():
            for meta in getattr(finfo, "metadata", ()) or ():
                tgt = getattr(meta, "target", None)
                if tgt is not None:
                    tname = tgt.__name__ if isinstance(tgt, type) else str(tgt)
                    if tname in non_wi_entities:
                        targets.add(tname)
            for ename, ecls in non_wi_entities.items():
                if pname == ecls.__oo_pk__:
                    targets.add(ename)
        return targets

    def _role_allows_action(rname: str, aname: str, aspec: "ActionSpec") -> bool:
        rspec = onto.roles.get(rname)
        if rspec is None:
            return False
        if aname in rspec.allowed_actions or aspec.name in rspec.allowed_actions:
            return True
        return bool(aspec.roles and rname in aspec.roles)

    def _select_flow_actions(
        fd: Mapping[str, Any],
    ) -> tuple[dict[str, "ActionSpec"], set[str], set[str], dict[str, str]]:
        f_ents = set(fd["entities"])
        f_primary = set(fd.get("primary_docs", fd["entities"]))
        f_hubs = set(fd.get("hub_docs", ()))
        f_roles = list(fd.get("roles", ()))
        f_role_set = set(f_roles)
        expanded_ents = set(f_ents)
        for ename, ecls in non_wi_entities.items():
            if ename not in expanded_ents and any(t in f_ents for t in ecls.__oo_refs__.values()):
                if onto.resolve_entity_kind(ename) == "document" and not ecls.__oo_transitions__:
                    expanded_ents.add(ename)

        selected: dict[str, "ActionSpec"] = {}
        flow_lane: dict[str, str] = {}
        for aname, aspec in active_actions.items():
            eff_lane = action_lane.get(aname, "CORE_FLOW")
            is_wh = _is_webhook_action(onto, aspec)
            if f_role_set and eff_lane not in f_role_set and not is_wh:
                matched_role = next((r for r in f_roles if _role_allows_action(r, aname, aspec)), None)
                if matched_role is None:
                    continue
                eff_lane = matched_role
            sem = semantics.get(aname, {})
            touched = set(_action_primary_entities(aspec, sem, non_wi_entities))
            reqs = set(sem.get("requires", ()))
            ref_tgts = _action_ref_targets(aspec)
            other_flow_docs = (touched & all_flow_primary_entities) - f_primary
            if touched & f_primary:
                selected[aname] = aspec
                flow_lane[aname] = "WEBHOOK_SVC" if is_wh else eff_lane
            elif touched & expanded_ents:
                if touched & f_hubs:
                    if (reqs & f_primary) or (aspec.entity_cls is not None and aspec.method_name in ("audit", "approve", "confirm", "complete", "settle")):
                        selected[aname] = aspec
                        flow_lane[aname] = "WEBHOOK_SVC" if is_wh else eff_lane
                else:
                    selected[aname] = aspec
                    flow_lane[aname] = "WEBHOOK_SVC" if is_wh else eff_lane
            elif aspec.service_cls is not None and not other_flow_docs and ((reqs & f_primary) or (ref_tgts & f_primary)):
                # Include core Service.@ops (e.g. review/approve/apply_receipt) operating on this flow's primary docs
                selected[aname] = aspec
                flow_lane[aname] = "WEBHOOK_SVC" if is_wh else eff_lane
        return selected, f_primary, expanded_ents, flow_lane

    # Compute role -> flows map across all flows for exact cross-flow attribution
    preselected: dict[str, tuple[dict[str, "ActionSpec"], set[str], set[str], dict[str, str]]] = {}
    role_to_flow_titles: dict[str, list[str]] = {}
    for fd in flow_defs:
        sel, f_prim, exp_ents, f_lane = _select_flow_actions(fd)
        preselected[fd["name"]] = (sel, f_prim, exp_ents, f_lane)
        for aname in sel:
            r = f_lane.get(aname) or action_lane.get(aname)
            if r:
                rb = role_to_flow_titles.setdefault(r, [])
                if fd["title"] not in rb:
                    rb.append(fd["title"])

    results: dict[str, dict[str, Any]] = {}
    for fd in flow_defs:
        raw_flow_actions, f_primary, expanded_ents, flow_lane = preselected[fd["name"]]
        effective_action_lane = {**action_lane, **flow_lane}
        selected_actions = dict(raw_flow_actions)
        if not selected_actions:
            continue

        # Budget strict <= 15 total nodes (action nodes + external/hop receive nodes + optional start node)
        def _count_extra_nodes(acts: Mapping[str, "ActionSpec"]) -> int:
            lanes_in_flow = {effective_action_lane.get(a) for a in acts}
            ext_tgts: set[str] = set()
            for a in acts:
                ob_s = set(action_outbox_dispatches.get(a, []))
                for tgt, _ in action_dispatches.get(a, []):
                    if tgt in onto.agent_interfaces:
                        ext_tgts.add(f"A:{tgt}")
                    elif tgt in onto.service_interfaces and any(t == tgt for t, _ in ob_s):
                        ext_tgts.add(f"S:{tgt}")
                    elif tgt in onto.roles and tgt not in lanes_in_flow:
                        ext_tgts.add(f"R:{tgt}")
            return len(ext_tgts) + 1  # +1 reserve for FL_START

        max_action_budget = max(4, 15 - _count_extra_nodes(selected_actions))
        if len(selected_actions) > max_action_budget:
            _abort_tokens = ("cancel", "unaudit", "unapprove", "force_close", "archive", "disable", "reopen", "void", "reverse", "reject", "withdraw")
            pruned = {
                k: v
                for k, v in selected_actions.items()
                if not any(tok in (v.method_name or k).lower() for tok in _abort_tokens)
            }
            if pruned:
                selected_actions = pruned
            max_action_budget = max(4, 15 - _count_extra_nodes(selected_actions))
        if len(selected_actions) > max_action_budget:
            # Rank actions so core creators, approvals, transitions, and settlements are preserved first
            def _action_priority(item: tuple[str, "ActionSpec"]) -> tuple[int, int]:
                an, asp = item
                sem = semantics.get(an, {})
                score = 0
                if sem.get("creates"):
                    score += 4
                if sem.get("transitions"):
                    score += 3
                if asp.service_cls is not None:
                    score += 2
                if action_dispatches.get(an):
                    score += 2
                return (score, 0)

            ranked = sorted(selected_actions.items(), key=_action_priority, reverse=True)
            selected_actions = dict(ranked[:max_action_budget])

        # Build clean swimlane diagram for this flow
        lanes: dict[str, tuple[str, list[str], set[str]]] = {}

        def _ensure_lane(lid: str) -> None:
            if lid in lanes:
                return
            if lid == "WEBHOOK_SVC":
                title = "🔗 外部系统回调"
            elif lid in onto.roles:
                rs = onto.roles[lid]
                icon = "💬" if rs.public else "👤"
                title = f"{icon} {_short_title_cjk(onto, rs.description, fallback=lid, max_cols=18)}"
            elif lid in onto.agent_interfaces:
                as_a = onto.agent_interfaces[lid]
                icon = "🏢" if as_a.trust == "organ" else ("🤝" if as_a.trust == "counterparty" else "🤖")
                title = f"{icon} {_short_title_cjk(onto, as_a.description, fallback=lid, max_cols=18)}"
            elif lid in onto.service_interfaces:
                ss_i = onto.service_interfaces[lid]
                title = f"🔌 {_short_title_cjk(onto, ss_i.description, fallback=lid, max_cols=18)}"
            else:
                title = f"⚙ {_short_title_cjk(onto, onto.description, fallback=onto.name, max_cols=18)}"
            lanes[lid] = (title, [], set())

        def _add_node(lid: str, nid: str, decl: str) -> None:
            _ensure_lane(lid)
            _, decls, seen = lanes[lid]
            if nid not in seen:
                seen.add(nid)
                decls.append(decl)

        nids: dict[str, str] = {}
        for aname, aspec in selected_actions.items():
            lid = effective_action_lane.get(aname, "CORE_FLOW")
            nid = _safe_id(onto, "FL_OP", aname)
            nids[aname] = nid
            sem = semantics.get(aname, {})
            title = wrap_cjk(_short_title_cjk(onto, aspec.description, fallback=aname, max_cols=30), max_cols=26, max_lines=2)
            sub = ""
            if sem.get("transitions"):
                t_ent, f_sts, t_st = sem["transitions"][0]
                t_cls = non_wi_entities.get(t_ent)
                t_zh = onto._mm_state_label(t_st, t_cls)
                if f_sts and len(f_sts) == 1:
                    sub = f"{onto._mm_state_label(f_sts[0], t_cls)} → {t_zh}"
                else:
                    sub = f"→ {t_zh}"
            elif sem.get("creates"):
                c_ent, c_st = sem["creates"][0]
                c_cls = non_wi_entities.get(c_ent)
                if c_st:
                    sub = f"初始：{onto._mm_state_label(c_st, c_cls)}"
            lbl = f"⚡ {title}" + (f"<br/>{sub}" if sub else "")
            _add_node(lid, nid, f'{nid}["{lbl}"]')

        edges: list[str] = []
        edge_set: set[str] = set()
        in_deg: dict[str, int] = {nid: 0 for nid in nids.values()}

        def _add_edge(src: str, arrow: str, dst: str, *, count_in: bool = True) -> None:
            line = f"    {src} {arrow} {dst}"
            if line not in edge_set:
                edge_set.add(line)
                edges.append(line)
                if count_in and dst in in_deg:
                    in_deg[dst] += 1

        # 1. Document creator -> downstream document consumer (skip master/ledger AND state-guarded refs!)
        creators: dict[str, list[str]] = {}
        for aname in selected_actions:
            for c_ent, _ in semantics.get(aname, {}).get("creates", ()):
                if c_ent in expanded_ents:
                    creators.setdefault(c_ent, []).append(aname)
        for aname in selected_actions:
            sem = semantics.get(aname, {})
            created_here = {c for c, _ in sem.get("creates", ())}
            state_req_ents = {en for en, _ in sem.get("state_requires", ())}
            for req_ent in sem.get("requires", ()):
                if req_ent not in expanded_ents or req_ent in created_here or req_ent in state_req_ents:
                    continue
                if onto.resolve_entity_kind(req_ent) in ("master", "ledger"):
                    continue
                for cr in creators.get(req_ent, ()):
                    if cr != aname:
                        _add_edge(nids[cr], "-->", nids[aname])

        # 2. Same-document state producer -> consumer (suppress noisy reverse loops)
        producers: dict[tuple[str, str], list[str]] = {}
        consumers: dict[tuple[str, str], list[str]] = {}
        for aname in selected_actions:
            sem = semantics.get(aname, {})
            for c_ent, init_st in sem.get("creates", ()):
                if init_st and c_ent in expanded_ents:
                    producers.setdefault((c_ent, init_st), []).append(aname)
            for t_ent, f_sts, t_st in sem.get("transitions", ()):
                if t_ent in expanded_ents:
                    producers.setdefault((t_ent, t_st), []).append(aname)
                    for f_st in f_sts:
                        consumers.setdefault((t_ent, f_st), []).append(aname)
            for r_ent, r_sts in sem.get("state_requires", ()):
                if r_ent in expanded_ents:
                    for r_st in r_sts:
                        if aname not in consumers.setdefault((r_ent, r_st), []):
                            consumers[(r_ent, r_st)].append(aname)

        # Detect Outbox -> Webhook pairs on the same (entity, state) so webhook attaches to external callback instead of bypassing Outbox
        outbox_bridged_webhooks: dict[tuple[str, str], list[tuple[str, str]]] = {}
        for aname, aspec in selected_actions.items():
            ob_list = action_outbox_dispatches.get(aname, [])
            if not ob_list:
                continue
            for r_ent, r_sts in semantics.get(aname, {}).get("state_requires", ()):
                for r_st in r_sts:
                    for tgt, _ in ob_list:
                        if tgt in onto.service_interfaces:
                            outbox_bridged_webhooks.setdefault((r_ent, r_st), []).append((aname, tgt))

        for (ent_n, st), prods in producers.items():
            for pr in prods:
                for co in consumers.get((ent_n, st), ()):
                    if pr != co:
                        # Avoid reverse bounce edge back to draft/open from audited/approved
                        if st == "draft" and "unaudit" in (selected_actions[pr].method_name or pr).lower():
                            continue
                        if _is_webhook_action(onto, selected_actions[co]) and (ent_n, st) in outbox_bridged_webhooks:
                            continue
                        _add_edge(nids[pr], "-->", nids[co])

        # 2b. Guarded in-place updates (e.g. request_biosafety_clearance) attach to their legal preceding state producers
        for aname in selected_actions:
            sem = semantics.get(aname, {})
            for ent_n, g_sts in sem.get("updates", ()):
                if ent_n not in expanded_ents:
                    continue
                attached = False
                for g_st in g_sts:
                    for pr in producers.get((ent_n, g_st), ()):
                        if pr != aname:
                            _add_edge(nids[pr], "-.->|可选协作|", nids[aname])
                            attached = True
                if not attached:
                    for cr in creators.get(ent_n, ()):
                        if cr != aname:
                            _add_edge(nids[cr], "-.->|可选协作|", nids[aname])

        # 3. Async dispatches (WorkItem & Outbox) + accurate intra-flow vs cross-flow handoff
        lanes_with_actions: dict[str, list[str]] = {}
        for aname in selected_actions:
            lanes_with_actions.setdefault(effective_action_lane.get(aname, "CORE_FLOW"), []).append(aname)
        existing_lane_links: set[tuple[str, str]] = set()
        for ed in edges:
            parts = ed.strip().split()
            if len(parts) >= 3:
                existing_lane_links.add((parts[0], parts[-1]))

        outbox_recv_nids: dict[str, str] = {}
        for aname in selected_actions:
            ob_set = set(action_outbox_dispatches.get(aname, []))
            for tgt, op_lbl in action_dispatches.get(aname, []):
                is_ob = (tgt, op_lbl) in ob_set
                if tgt in onto.agent_interfaces:
                    rnid = _safe_id(onto, "FL_RECV", tgt)
                    as_a = onto.agent_interfaces[tgt]
                    icon = "🏢" if as_a.trust == "organ" else "🤖"
                    disp = _short_title_cjk(onto, as_a.description, fallback=tgt, max_cols=16)
                    _add_node(tgt, rnid, f'{rnid}["{icon} {disp}"]')
                    _add_edge(nids[aname], "==>|异步派单|", rnid)
                elif tgt in onto.service_interfaces and is_ob:
                    rnid = _safe_id(onto, "FL_RECV", tgt)
                    ss_i = onto.service_interfaces[tgt]
                    disp = _short_title_cjk(onto, ss_i.description, fallback=tgt, max_cols=16)
                    _add_node(tgt, rnid, f'{rnid}["🔌 {disp}"]')
                    _add_edge(nids[aname], "==>|异步外发|", rnid)
                    outbox_recv_nids[tgt] = rnid
                elif tgt in onto.roles:
                    # If target role ALREADY participates in this flow, link directly intra-flow (NEVER mislabel as cross-flow hop!)
                    tgt_actions = [a for a in lanes_with_actions.get(tgt, ()) if a != aname]
                    if tgt_actions:
                        if any((nids[aname], nids[ta]) in existing_lane_links for ta in tgt_actions):
                            continue
                        # Match by op_lbl stem or first action in target role's lane
                        op_low = (op_lbl or "").lower()
                        best_ta = next(
                            (ta for ta in tgt_actions if op_low and op_low in (selected_actions[ta].method_name or ta).lower()),
                            tgt_actions[0],
                        )
                        _add_edge(nids[aname], "==>|协作派单|", nids[best_ta])
                        existing_lane_links.add((nids[aname], nids[best_ta]))
                    else:
                        # Genuinely outside this flow -> look up flows where target role actually owns actions
                        other_flows = [ft for ft in role_to_flow_titles.get(tgt, ()) if ft != fd["title"]]
                        rnid = _safe_id(onto, "FL_HOP", tgt)
                        if len(other_flows) == 1:
                            hop_lbl = f"↗ 转交：{_short_title_cjk(onto, other_flows[0], fallback=other_flows[0], max_cols=16)}"
                        else:
                            hop_lbl = f"📨 {_short_title_cjk(onto, onto.roles[tgt].description, fallback=tgt, max_cols=16)}"
                        _add_node(tgt, rnid, f'{rnid}["{hop_lbl}"]')
                        _add_edge(nids[aname], "==>|异步协作|", rnid)

        # Bridge Outbox external ServiceInterface -> matching @webhook callback action
        for (r_ent, r_st), bridges in outbox_bridged_webhooks.items():
            for co in consumers.get((r_ent, r_st), ()):
                if _is_webhook_action(onto, selected_actions[co]):
                    for _src_a, tgt_svc in bridges:
                        rnid = outbox_recv_nids.get(tgt_svc)
                        if rnid:
                            _add_edge(rnid, "-.->|回调结算|", nids[co])

        # Order swimlanes topologically so external/downstream lanes stay adjacent to their callers (prevents arrows crossing cluster labels!)
        raw_non_empty = [lid for lid, (_, decls, _) in lanes.items() if decls]
        nid_to_lane: dict[str, str] = {}
        for lid, (_, _, seen_ids) in lanes.items():
            for sid in seen_ids:
                nid_to_lane[sid] = lid
        lane_rank: dict[str, int] = {lid: idx for idx, lid in enumerate(raw_non_empty)}
        # Place each external interface/agent lane right next to its primary caller lane
        caller_of_lane: dict[str, str] = {}
        for ed in edges:
            toks = ed.strip().split()
            if len(toks) >= 3:
                sl = nid_to_lane.get(toks[0])
                dl = nid_to_lane.get(toks[-1])
                if sl and dl and sl != dl and dl not in caller_of_lane:
                    caller_of_lane[dl] = sl
        internal_lanes = [l for l in raw_non_empty if l not in onto.service_interfaces and l not in onto.agent_interfaces]
        ext_lanes = [l for l in raw_non_empty if l in onto.service_interfaces or l in onto.agent_interfaces]
        ordered_lanes: list[str] = []
        for il in internal_lanes:
            ordered_lanes.append(il)
            for el in list(ext_lanes):
                if caller_of_lane.get(el) == il:
                    ordered_lanes.append(el)
                    ext_lanes.remove(el)
        ordered_lanes.extend(ext_lanes)
        non_empty = ordered_lanes

        # Use TB when >= 4 lanes so edges flow downward between adjacent horizontal lanes without piercing middle cluster titles
        direction = "TB" if len(non_empty) >= 4 else ("LR" if len(non_empty) >= 3 else "TB")
        lines: list[str] = [FLOWCHART_INIT, f"flowchart {direction}"]
        roots_here = [nid for nid, deg in in_deg.items() if deg == 0]
        total_lane_nodes = sum(len(decls) for _, (_, decls, _) in lanes.items())
        has_start = bool(roots_here) and total_lane_nodes < 15
        if has_start:
            lines.append('    FL_START(("●"))')
            for rn in roots_here[:4]:
                _add_edge("FL_START", "-->", rn, count_in=False)

        for lid in non_empty:
            title, decls, _ = lanes[lid]
            lines.append(f'    subgraph {_safe_id(onto, "FL_LANE", lid)}["{title}"]')
            for d in decls:
                lines.append(f"        {d}")
            lines.append("    end")
        lines.extend(edges)

        total_nodes = total_lane_nodes + (1 if has_start else 0)
        flow_happy_path = render_happy_path(
            onto,
            active_actions=raw_flow_actions,
            master_actions={},
            all_semantics=semantics,
            action_lane=effective_action_lane,
            action_dispatches=action_dispatches,
            action_outbox_dispatches=action_outbox_dispatches,
            non_wi_entities=non_wi_entities,
            scope_entities=expanded_ents,
            include_master_in_omitted=False,
        )
        results[fd["name"]] = {
            "title": fd["title"],
            "description": fd["description"],
            "entities": list(fd["entities"]),
            "node_count": total_nodes,
            "edge_count": len(edges),
            "mermaid": "\n".join(lines),
            "happy_path": flow_happy_path,
        }

    return results


def render_module_overview(onto: "Ontology", domain_entities: Mapping[str, type["Entity"]]) -> str:
    """Render L1 Static Module Dependency Overview when >= 2 modules are declared."""
    from .dsl_mermaid import FLOWCHART_INIT, _compact_entity_title, _san_cjk, wrap_cjk

    if len(onto.modules) < 2:
        return ""

    lines: list[str] = [FLOWCHART_INIT, "flowchart LR"]
    mod_nodes: dict[str, str] = {}
    for mname, mspec in onto.modules.items():
        ents = [e for e, m in onto.entity_modules.items() if m == mname and e in domain_entities]
        svcs = [s for s, m in onto.service_modules.items() if m == mname]
        preview = " · ".join(_compact_entity_title(onto, domain_entities[e], max_cols=20) for e in ents[:3])
        if len(ents) > 3:
            preview += f" 等{len(ents)}类"
        stats = f"{len(ents)} 实体" + (f" · {len(svcs)} 服务" if svcs else "")
        sub = f"<br/>{wrap_cjk(preview, max_cols=28, max_lines=3)}" if preview else ""
        nid = _safe_id(onto, "MOD", mname)
        mod_nodes[mname] = nid
        lines.append(f'    {nid}["📦 {_san_cjk(onto, mspec.label, max_cols=20)}<br/>({stats}){sub}"]')

    edge_set: set[tuple[str, str]] = set()
    for ename, ecls in domain_entities.items():
        src_mod = onto.entity_modules.get(ename)
        if not src_mod or src_mod not in mod_nodes:
            continue
        for tgt_name in ecls.__oo_refs__.values():
            dst_mod = onto.entity_modules.get(tgt_name)
            if dst_mod and dst_mod != src_mod and dst_mod in mod_nodes:
                if (src_mod, dst_mod) not in edge_set:
                    edge_set.add((src_mod, dst_mod))
                    lines.append(f"    {mod_nodes[src_mod]} -->|引用| {mod_nodes[dst_mod]}")

    return "\n".join(lines)


def render_module_class_diagrams(
    onto: "Ontology",
    domain_entities: Mapping[str, type["Entity"]],
    wi_names: set[str],
) -> dict[str, str]:
    """Render L2 Per-Module focused classDiagrams with compact external-module stubs."""
    from .dsl import WorkItem
    from .dsl_mermaid import _compact_entity_title, _san_cjk, _short_title_cjk

    if len(onto.modules) < 2:
        return {}

    out: dict[str, str] = {}
    for mname, mspec in onto.modules.items():
        mod_ents = {
            ename: ecls
            for ename, ecls in domain_entities.items()
            if onto.entity_modules.get(ename) == mname
        }
        if not mod_ents:
            continue

        dm: list[str] = ["classDiagram"]
        ext_stubs: dict[str, tuple[type["Entity"], str]] = {}

        for ename, ecls in mod_ents.items():
            zh_title = _compact_entity_title(onto, ecls, max_cols=24)
            dm.append(f'    class {ename}["{zh_title}"] {{')
            kind = onto.resolve_entity_kind(ename)
            if issubclass(ecls, WorkItem):
                dm.append("        <<协作待办>>")
            elif kind == "master":
                dm.append("        <<主数据>>")
            elif kind == "ledger":
                dm.append("        <<台账余额>>")
            elif kind == "document":
                dm.append("        <<业务单据>>")
            for fname, fmeta in ecls.__oo_own_fields__.items():
                tname = onto._mm_type_label(fmeta, domain_entities)
                flbl = onto._mm_class_member_name(fmeta.description, fallback=fname, max_len=14)
                tags: list[str] = []
                if fmeta.primary_key:
                    tags.append("主键")
                if fmeta.masked:
                    tags.append("脱敏")
                if fmeta.rls_tag:
                    tags.append("数据范围")
                tag_str = "".join(f" [{t}]" for t in tags)
                dm.append(f"        +{tname} {flbl}{tag_str}")
            for aspec in onto.actions.values():
                if aspec.entity_cls is ecls and aspec.method_name:
                    albl = onto._mm_class_member_name(aspec.description, fallback=aspec.method_name, max_len=16)
                    dm.append(f"        +{albl}()")
            dm.append("    }")

            for tgt_name in ecls.__oo_refs__.values():
                if tgt_name in domain_entities and tgt_name not in mod_ents and tgt_name not in ext_stubs:
                    tgt_mod = onto.entity_modules.get(tgt_name)
                    tgt_mod_lbl = onto.modules[tgt_mod].label if tgt_mod and tgt_mod in onto.modules else "公共域"
                    ext_stubs[tgt_name] = (domain_entities[tgt_name], tgt_mod_lbl)

        for stub_name, (stub_cls, mod_lbl) in ext_stubs.items():
            stitle = _compact_entity_title(onto, stub_cls, max_cols=22)
            dm.append(f'    class {stub_name}["{stitle}"] {{')
            dm.append(f"        <<外部模块 · {_san_cjk(onto, mod_lbl, max_cols=16)}>>")
            dm.append("    }")

        # Module-scoped invariants
        mod_invs = [
            ispec
            for iname, ispec in onto.invariants.items()
            if onto.invariant_modules.get(iname) == mname
        ]
        if mod_invs:
            dm.append('    class ModuleInvariants["模块红线"] {')
            dm.append("        <<业务红线>>")
            for idx, ispec in enumerate(mod_invs, start=1):
                inv_txt = _san_cjk(onto, ispec.description or ispec.name, max_cols=50).replace(":", "：")
                dm.append(f"        +红线{idx} {inv_txt}")
            dm.append("    }")

        for ename, ecls in mod_ents.items():
            for ref_field, tgt_name in ecls.__oo_refs__.items():
                if tgt_name in mod_ents or tgt_name in ext_stubs:
                    fmeta = ecls.__oo_fields__.get(ref_field)
                    rlbl = onto._mm_class_member_name(
                        fmeta.description if fmeta else None, fallback=ref_field, max_len=14
                    )
                    arrow = "-->" if tgt_name in mod_ents else "..>"
                    dm.append(f"    {ename} {arrow} {tgt_name} : {rlbl}")

        out[mname] = "\n".join(dm)

    return out


# =====================================================================
# Deterministic Optimistic Main-Trunk (Happy-Path) Swimlane Projection
# =====================================================================
_NEG_STATE_TOKENS: tuple[str, ...] = (
    "cancel",
    "void",
    "reject",
    "abort",
    "fail",
    "denied",
    "force_close",
    "terminat",
    "expir",
    "revok",
    "block",
    "suspend",
    "rolled_back",
    "disput",
    "forfeit",
    "confiscat",
    "overdue",
    "delayed",
    "breach",
    "defaulted",
    "escalat",
    "penalt",
    "exception",
    "isolat",
    "abnormal",
    "anomal",
    "quarantin",
    "excursion",
    "damage",
    "defect",
    "fault",
    "alarm",
    "scrap",
    "write_off",
    "written_off",
)
_ABORT_METHOD_TOKENS: tuple[str, ...] = (
    "cancel",
    "void",
    "abort",
    "force_close",
    "reject",
    "deny",
    "withdraw",
    "terminate",
    "revoke",
    "delete",
    "remove",
    "forfeit",
    "mark_overdue",
    "escalat",
    "exception",
    "isolat",
    "quarantin",
    "abnormal",
    "excursion",
    "scrap",
    "write_off",
    "damage",
)
_ROLLBACK_METHOD_TOKENS: tuple[str, ...] = (
    "unaudit",
    "unapprove",
    "revert",
    "rollback",
    "return_to",
    "reopen",
    "undo",
    "reverse",
    "recall",
    "release_back",
    "refund",
    "chargeback",
    "resubmit",
    "redispatch",
    "re_dispatch",
    "reissue",
    "re_issue",
)
_EDIT_METHOD_TOKENS: tuple[str, ...] = (
    "reassign",
    "update_",
    "edit_",
    "modify_",
    "revise_",
    "adjust_",
    "patch_",
    "amend_",
    "change_",
    "correct_",
)


def _compute_positive_fsm_ranks(
    ecls: type["Entity"],
) -> tuple[str | None, dict[str, int], set[str], int]:
    """Compute shortest positive hop distance from initial state on ``ecls.__oo_transitions__``."""
    trans = ecls.__oo_transitions__ or {}
    if not trans:
        return None, {}, set(), 0
    all_states: set[str] = set(trans.keys()) | {d for dsts in trans.values() for d in dsts}
    neg_states: set[str] = {
        s for s in all_states if any(tok in str(s).lower() for tok in _NEG_STATE_TOKENS)
    }

    st_field = ecls.__oo_fields__.get(ecls.__oo_status_field__)
    default_st = st_field.default if (st_field is not None and isinstance(st_field.default, str)) else None
    if default_st and default_st in all_states:
        init_st = default_st
    else:
        in_deg: dict[str, int] = {s: 0 for s in all_states}
        for src, dsts in trans.items():
            for d in dsts:
                if d != src:
                    in_deg[d] = in_deg.get(d, 0) + 1
        roots = [s for s in trans.keys() if in_deg.get(s, 0) == 0 and s not in neg_states]
        init_st = roots[0] if roots else next(iter(trans.keys()))

    dist: dict[str, int] = {init_st: 0}
    q: deque[str] = deque([init_st])
    while q:
        cur = q.popleft()
        for nxt in trans.get(cur, ()):
            if nxt in neg_states or nxt in dist:
                continue
            dist[nxt] = dist[cur] + 1
            q.append(nxt)
    max_pos = max(dist.values()) if dist else 0
    return init_st, dist, neg_states, max_pos


def _is_master_or_ledger_only_action(
    onto: "Ontology",
    aspec: "ActionSpec",
    sem: Mapping[str, Any],
    non_wi_entities: Mapping[str, type["Entity"]],
) -> bool:
    """Return True iff every entity touched by ``aspec`` is ``master`` or ``ledger`` (no ``document``)."""
    touched: set[str] = set()
    if aspec.entity_cls is not None and aspec.entity_cls.__name__ in non_wi_entities:
        touched.add(aspec.entity_cls.__name__)
    for ename, _ in sem.get("creates", ()):
        if ename in non_wi_entities:
            touched.add(ename)
    for ename, _, _ in sem.get("transitions", ()):
        if ename in non_wi_entities:
            touched.add(ename)
    for ename, _ in sem.get("updates", ()):
        if ename in non_wi_entities:
            touched.add(ename)
    if not touched:
        return False
    return all(onto.resolve_entity_kind(e) in ("master", "ledger") for e in touched)


def _classify_happy_path_action(
    onto: "Ontology",
    aname: str,
    aspec: "ActionSpec",
    sem: Mapping[str, Any],
    action_dispatches: Mapping[str, list[tuple[str, str]]],
    action_outbox_dispatches: Mapping[str, list[tuple[str, str]]],
    non_wi_entities: Mapping[str, type["Entity"]],
    fsm_info: Mapping[str, tuple[str | None, dict[str, int], set[str], int]],
    *,
    has_documents: bool,
) -> tuple[bool, str | None]:
    """Deterministically decide whether ``aspec`` belongs on the optimistic happy path.

    Returns ``(keep, omitted_category_zh)``.
    """
    if has_documents and _is_master_or_ledger_only_action(onto, aspec, sem, non_wi_entities):
        return False, "基础档案与台账维护"

    stem = (aspec.method_name or aname.split(".")[-1]).lower()
    creates = sem.get("creates", ())
    transitions = sem.get("transitions", ())
    updates = sem.get("updates", ())
    state_reqs = sem.get("state_requires", ())
    dispatches = action_dispatches.get(aname, ())
    outbox_dispatches = action_outbox_dispatches.get(aname, ())

    def _is_neg_init_entity(ename: str) -> bool:
        if ename not in fsm_info:
            return False
        e_init, _, e_neg, _ = fsm_info[ename]
        return bool(e_init and e_init in e_neg)

    # 1. Negative / abort / cancel / reject / force_close / overdue / exception / isolation transitions
    if transitions:
        all_neg = True
        for t_ent, _f_sts, t_st in transitions:
            _, _, neg_s, _ = fsm_info.get(t_ent, (None, {}, set(), 0))
            if t_st not in neg_s and not any(tok in str(t_st).lower() for tok in _NEG_STATE_TOKENS):
                all_neg = False
                break
        if all_neg:
            return False, "作废与异常分支"
    if creates:
        all_created_neg = True
        for c_ent, c_init in creates:
            _, _, c_neg, _ = fsm_info.get(c_ent, (None, {}, set(), 0))
            c_init_neg = bool(
                c_init
                and (c_init in c_neg or any(tok in str(c_init).lower() for tok in _NEG_STATE_TOKENS))
            )
            if not (c_init_neg or _is_neg_init_entity(c_ent)):
                all_created_neg = False
                break
        if all_created_neg:
            return False, "作废与异常分支"
    if any(tok in stem for tok in _ABORT_METHOD_TOKENS):
        if not transitions:
            return False, "作废与异常分支"

    # 2. Rollback / unaudit / revert / refund / recovery-from-rejected / exception-recovery transitions
    if any(tok in stem for tok in _ROLLBACK_METHOD_TOKENS):
        return False, "退回与反审"
    if transitions:
        # Actions owned by or operating exclusively on an exception-lifecycle entity (initial state itself is negative)
        if (aspec.entity_cls is not None and _is_neg_init_entity(aspec.entity_cls.__name__)) or all(
            _is_neg_init_entity(t_ent) for t_ent, _f_sts, _t_st in transitions
        ):
            return False, "退回与反审"
        # Recovery/resubmit actions whose ONLY source states are negative (e.g. rejected -> submitted)
        all_from_neg = True
        has_from_checked = False
        for t_ent, f_sts, _t_st in transitions:
            if not f_sts:
                continue
            has_from_checked = True
            _, _, neg_s, _ = fsm_info.get(t_ent, (None, {}, set(), 0))
            if not all(f in neg_s for f in f_sts):
                all_from_neg = False
                break
        if has_from_checked and all_from_neg:
            return False, "退回与反审"

        all_backward = True
        has_checked = False
        for t_ent, f_sts, t_st in transitions:
            _, dist_m, neg_s, _ = fsm_info.get(t_ent, (None, {}, set(), 0))
            if t_st in neg_s:
                continue
            valid_froms = [dist_m[f] for f in f_sts if f in dist_m]
            if valid_froms and t_st in dist_m:
                has_checked = True
                if dist_m[t_st] >= min(valid_froms):
                    all_backward = False
                    break
        if has_checked and all_backward:
            return False, "退回与反审"

    # 3. Side edits, self-loops (e.g. reassign / revise_*), and auxiliary-only dispatches
    if not creates:
        if any(stem == tok.rstrip("_") or stem.startswith(tok) for tok in _EDIT_METHOD_TOKENS) or stem in ("update", "edit", "modify", "revise"):
            return False, "修改与改派"
        if transitions:
            all_self_loop = all(bool(f_sts) and set(f_sts) == {t_st} for _, f_sts, t_st in transitions)
            # Also exclude non-advancing edits that only stay at or return to rank 0 (e.g. draft/rejected -> draft)
            all_non_advancing = True
            has_rank_chk = False
            for t_ent, f_sts, t_st in transitions:
                _, dist_m, neg_s, _ = fsm_info.get(t_ent, (None, {}, set(), 0))
                if t_st in neg_s:
                    continue
                valid_froms = [dist_m[f] for f in f_sts if f in dist_m]
                if valid_froms and t_st in dist_m:
                    has_rank_chk = True
                    if dist_m[t_st] > min(valid_froms):
                        all_non_advancing = False
                        break
            if all_self_loop or (has_rank_chk and all_non_advancing) or any(tok in stem for tok in ("reassign",)):
                return False, "修改与改派"
        else:
            # Preserve core ServiceOutbox value-stream steps (e.g. initiate_payment_clearance on completed booking)
            if outbox_dispatches and state_reqs:
                return True, None
            if dispatches:
                return False, "可选协作分支"
            # Preserve top-level / Service.@op progression actions that advance a document (e.g. complete_*, apply_*_receipt)
            doc_touched = {
                e for e in (set(sem.get("requires", ())) | {u[0] for u in updates})
                if e in non_wi_entities and onto.resolve_entity_kind(e) == "document"
            }
            if doc_touched and any(
                tok in stem
                for tok in (
                    "complete",
                    "finish",
                    "close",
                    "deliver",
                    "approve",
                    "confirm",
                    "audit",
                    "settle",
                    "fulfill",
                    "apply",
                    "receipt",
                    "accept",
                    "submit",
                    "dispatch",
                    "ship",
                    "receive",
                    "pay",
                    "award",
                    "publish",
                    "start",
                    "resolve",
                )
            ):
                return True, None
            return False, "修改与改派"

    return True, None


def _transitive_reduce(
    nodes: list[str],
    edges: list[tuple[str, str, str]],
) -> list[tuple[str, str, str]]:
    """Remove redundant shortcut edges (``-->`` and ``-.->|回执推进|``) when a longer directed path exists."""
    adj: dict[str, set[str]] = {n: set() for n in nodes}
    for u, _arrow, v in edges:
        adj.setdefault(u, set()).add(v)

    def _reachable_via_other_path(start: str, target: str) -> bool:
        visited: set[str] = {start}
        q: deque[str] = deque()
        for nxt in adj.get(start, ()):
            if nxt == target:
                continue
            visited.add(nxt)
            q.append(nxt)
        while q:
            cur = q.popleft()
            if cur == target:
                return True
            for nxt in adj.get(cur, ()):
                if nxt not in visited:
                    visited.add(nxt)
                    q.append(nxt)
        return False

    reduced: list[tuple[str, str, str]] = []
    for u, arrow, v in edges:
        if arrow in ("-->", "-.->|回执推进|") and _reachable_via_other_path(u, v):
            # Remove from live adjacency so two cyclic predecessors can NEVER mutually erase all bridges to v!
            adj.get(u, set()).discard(v)
            continue
        reduced.append((u, arrow, v))
    return reduced


def render_happy_path(
    onto: "Ontology",
    *,
    active_actions: Mapping[str, "ActionSpec"],
    master_actions: Mapping[str, "ActionSpec"],
    all_semantics: Mapping[str, Mapping[str, Any]],
    action_lane: Mapping[str, str],
    action_dispatches: Mapping[str, list[tuple[str, str]]],
    action_outbox_dispatches: Mapping[str, list[tuple[str, str]]],
    non_wi_entities: Mapping[str, type["Entity"]],
    scope_entities: set[str] | None = None,
    include_master_in_omitted: bool = True,
) -> dict[str, Any]:
    """Render a deterministic, ultra-low-cognitive-load optimistic main-trunk swimlane flowchart.

    Zero LLM hallucination:
    * Automatically filters master-data CRUD, side edits/reassignments, rollbacks/unaudits, and cancel/reject branches.
    * Connects document creation -> approval/submission -> downstream creation -> completion with transitive edge reduction.
    * Emits external WorkItem dispatches and return-receipt progression arrows faithfully.
    * Always reports an exact deterministic ``omitted_branches`` inventory alongside the diagram.
    """
    from .dsl_mermaid import FLOWCHART_INIT, _short_title_cjk, wrap_cjk

    fsm_info: dict[str, tuple[str | None, dict[str, int], set[str], int]] = {
        ename: _compute_positive_fsm_ranks(ecls)
        for ename, ecls in non_wi_entities.items()
        if ecls.__oo_transitions__
    }
    has_documents = any(onto.resolve_entity_kind(e) == "document" for e in non_wi_entities)

    kept_actions: dict[str, "ActionSpec"] = {}
    omitted_buckets: dict[str, list[str]] = {}

    def _record_omit(cat: str, aspec: "ActionSpec", fallback: str) -> None:
        lbl = _short_title_cjk(onto, aspec.description, fallback=fallback, max_cols=22)
        bucket = omitted_buckets.setdefault(cat, [])
        if lbl not in bucket:
            bucket.append(lbl)

    if include_master_in_omitted:
        for mname, mspec in master_actions.items():
            _record_omit("基础档案与台账维护", mspec, mname)

    for aname, aspec in active_actions.items():
        sem = all_semantics.get(aname, {})
        keep, cat = _classify_happy_path_action(
            onto,
            aname,
            aspec,
            sem,
            action_dispatches,
            action_outbox_dispatches,
            non_wi_entities,
            fsm_info,
            has_documents=has_documents,
        )
        if keep:
            kept_actions[aname] = aspec
        elif cat:
            _record_omit(cat, aspec, aname)

    # Graceful fallback if every action was filtered (e.g. pure WorkItem-only or master-only ontology)
    if not kept_actions and active_actions:
        kept_actions = dict(active_actions)
        omitted_buckets = {}

    if not kept_actions:
        return {
            "mermaid": "",
            "node_count": 0,
            "edge_count": 0,
            "omitted_branches": [],
            "omitted_summary": "",
        }

    eff_ents = scope_entities if scope_entities is not None else set(non_wi_entities.keys())

    # Map actions to clean node IDs & swimlanes
    lanes: dict[str, tuple[str, list[str], set[str]]] = {}

    def _ensure_lane(lid: str) -> None:
        if lid in lanes:
            return
        if lid == "PUB_SVC":
            title = "⚡ 公开服务"
        elif lid == "WEBHOOK_SVC":
            title = "🔗 外部系统回调"
        elif lid in onto.roles:
            rs = onto.roles[lid]
            icon = "💬" if rs.public else "👤"
            title = f"{icon} {_short_title_cjk(onto, rs.description, fallback=lid, max_cols=18)}"
        elif lid in onto.agent_interfaces:
            as_a = onto.agent_interfaces[lid]
            icon = "🏢" if as_a.trust == "organ" else ("🤝" if as_a.trust == "counterparty" else "🤖")
            title = f"{icon} {_short_title_cjk(onto, as_a.description, fallback=lid, max_cols=18)}"
        elif lid in onto.service_interfaces:
            ss_i = onto.service_interfaces[lid]
            title = f"🔌 {_short_title_cjk(onto, ss_i.description, fallback=lid, max_cols=18)}"
        else:
            title = f"⚙ {_short_title_cjk(onto, onto.description, fallback=onto.name, max_cols=18)}"
        lanes[lid] = (title, [], set())

    def _add_node(lid: str, nid: str, decl: str) -> None:
        _ensure_lane(lid)
        _, decls, seen = lanes[lid]
        if nid not in seen:
            seen.add(nid)
            decls.append(decl)

    nids: dict[str, str] = {}
    node_decls: dict[str, tuple[str, str]] = {}
    for aname, aspec in kept_actions.items():
        lid = action_lane.get(aname, "CORE_FLOW")
        nid = _safe_id(onto, "HP_OP", aname)
        nids[aname] = nid
        sem = all_semantics.get(aname, {})
        title = wrap_cjk(_short_title_cjk(onto, aspec.description, fallback=aname, max_cols=28), max_cols=24, max_lines=2)
        sub = ""
        # Pick the primary positive transition label for clean node subtitle
        pos_trans = [
            (t_ent, f_sts, t_st)
            for t_ent, f_sts, t_st in sem.get("transitions", ())
            if t_st not in fsm_info.get(t_ent, (None, {}, set(), 0))[2]
        ]
        if pos_trans:
            # Prefer non-pending optimistic target state when an action can either straight-through approve or wait
            best_tr = next(
                (tr for tr in pos_trans if "pending" not in str(tr[2]).lower() and "wait" not in str(tr[2]).lower()),
                pos_trans[0],
            )
            t_ent, f_sts, t_st = best_tr
            t_cls = non_wi_entities.get(t_ent)
            t_zh = onto._mm_state_label(t_st, t_cls)
            pos_froms = [f for f in f_sts if f not in fsm_info.get(t_ent, (None, {}, set(), 0))[2]]
            if len(pos_froms) == 1:
                sub = f"{onto._mm_state_label(pos_froms[0], t_cls)} → {t_zh}"
            elif len(pos_froms) > 1:
                # Pick highest-rank preceding state on the happy path for crisp linear readability
                dist_m = fsm_info.get(t_ent, (None, {}, set(), 0))[1]
                best_f = max(pos_froms, key=lambda s: dist_m.get(s, 0))
                sub = f"{onto._mm_state_label(best_f, t_cls)} → {t_zh}"
            else:
                sub = f"→ {t_zh}"
        elif sem.get("creates"):
            c_ent, c_st = sem["creates"][0]
            c_cls = non_wi_entities.get(c_ent)
            if c_st:
                sub = f"初始：{onto._mm_state_label(c_st, c_cls)}"
        lbl = f"⚡ {title}" + (f"<br/>{sub}" if sub else "")
        node_decls[nid] = (lid, f'{nid}["{lbl}"]')

    raw_edges: list[tuple[str, str, str]] = []
    seen_edges: set[tuple[str, str, str]] = set()

    def _push_edge(u: str, arrow: str, v: str) -> None:
        if u == v:
            return
        key = (u, arrow, v)
        if key not in seen_edges:
            seen_edges.add(key)
            raw_edges.append(key)

    # 1. Positive state producer -> consumer edges on each document
    producers: dict[tuple[str, str], list[str]] = {}
    consumers: dict[tuple[str, str], list[str]] = {}
    doc_ready_actions: dict[str, list[str]] = {}
    doc_creators: dict[str, list[str]] = {}

    for aname in kept_actions:
        sem = all_semantics.get(aname, {})
        for c_ent, init_st in sem.get("creates", ()):
            if c_ent in eff_ents:
                doc_creators.setdefault(c_ent, []).append(aname)
                if init_st:
                    producers.setdefault((c_ent, init_st), []).append(aname)
        for t_ent, f_sts, t_st in sem.get("transitions", ()):
            if t_ent not in eff_ents:
                continue
            _, dist_m, neg_s, _ = fsm_info.get(t_ent, (None, {}, set(), 0))
            if t_st in neg_s:
                continue
            producers.setdefault((t_ent, t_st), []).append(aname)
            for f_st in f_sts:
                if f_st not in neg_s:
                    consumers.setdefault((t_ent, f_st), []).append(aname)
            # Track forward-advancing actions on t_ent so downstream doc creators link AFTER approval/submission
            if dist_m.get(t_st, 0) >= 1:
                doc_ready_actions.setdefault(t_ent, []).append(aname)
        for r_ent, r_sts in sem.get("state_requires", ()):
            if r_ent not in eff_ents:
                continue
            _, _, neg_s, _ = fsm_info.get(r_ent, (None, {}, set(), 0))
            for r_st in r_sts:
                if r_st not in neg_s and aname not in consumers.setdefault((r_ent, r_st), []):
                    consumers[(r_ent, r_st)].append(aname)

    # Identify Outbox -> Webhook bridges on the same (entity, state)
    hp_outbox_bridges: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for aname in kept_actions:
        ob_list = action_outbox_dispatches.get(aname, [])
        if not ob_list:
            continue
        for r_ent, r_sts in all_semantics.get(aname, {}).get("state_requires", ()):
            for r_st in r_sts:
                for tgt, _ in ob_list:
                    if tgt in onto.service_interfaces:
                        hp_outbox_bridges.setdefault((r_ent, r_st), []).append((aname, tgt))

    # Identify external async dispatches so dispatch -> waiting_state -> receipt_action routes cleanly via external lane!
    external_dispatch_by_action: dict[str, list[tuple[str, str, bool]]] = {}
    for aname in kept_actions:
        ob_set = set(action_outbox_dispatches.get(aname, []))
        for tgt, op_lbl in action_dispatches.get(aname, ()):
            is_ob = (tgt, op_lbl) in ob_set
            if tgt in onto.agent_interfaces:
                external_dispatch_by_action.setdefault(aname, []).append((tgt, op_lbl, False))
            elif tgt in onto.service_interfaces and is_ob:
                external_dispatch_by_action.setdefault(aname, []).append((tgt, op_lbl, True))

    routed_via_external: set[tuple[str, str]] = set()
    ext_recv_nodes: dict[str, tuple[str, str]] = {}

    for (ent_n, st), prods in producers.items():
        _, dist_m, _, _ = fsm_info.get(ent_n, (None, {}, set(), 0))
        for pr in prods:
            for co in consumers.get((ent_n, st), ()):
                if pr == co:
                    continue
                # Ensure strictly forward or equal-rank non-cycling progress (avoid loop back to creator)
                co_sem = all_semantics.get(co, {})
                co_targets = [
                    t_st
                    for te, f_sts, t_st in co_sem.get("transitions", ())
                    if te == ent_n and st in f_sts and t_st not in fsm_info.get(ent_n, (None, {}, set(), 0))[2]
                ]
                co_is_state_req_only = (
                    not co_targets
                    and any(re_e == ent_n and st in re_sts for re_e, re_sts in co_sem.get("state_requires", ()))
                )
                if not co_targets and not co_is_state_req_only:
                    continue
                if co_is_state_req_only:
                    co_created = {c for c, _ in co_sem.get("creates", ())}
                    pr_sem = all_semantics.get(pr, {})
                    pr_handled = set(pr_sem.get("requires", ())) | {t[0] for t in pr_sem.get("transitions", ())}
                    if co_created and (co_created & pr_handled):
                        continue
                if co_targets and all(dist_m.get(ct, 0) < dist_m.get(st, 0) for ct in co_targets):
                    continue
                if _is_webhook_action(onto, kept_actions[co]) and (ent_n, st) in hp_outbox_bridges:
                    continue
                # If pr dispatched to an external AgentInterface, route pr ==> ext -.-> co instead of direct pr --> co
                ext_list = external_dispatch_by_action.get(pr, [])
                agent_tgts = [(t, op_l) for t, op_l, is_ob in ext_list if not is_ob]
                if agent_tgts:
                    for tgt, op_l in agent_tgts:
                        rnid = _safe_id(onto, "HP_RECV", tgt)
                        as_a = onto.agent_interfaces[tgt]
                        icon = "🏢" if as_a.trust == "organ" else "🤖"
                        disp = _short_title_cjk(onto, as_a.description, fallback=tgt, max_cols=16)
                        ext_recv_nodes[rnid] = (tgt, f'{rnid}["{icon} {disp}"]')
                        _push_edge(nids[pr], "==>|异步派单|", rnid)
                        _push_edge(rnid, "-.->|回执推进|", nids[co])
                        routed_via_external.add((pr, co))
                else:
                    _push_edge(nids[pr], "-->", nids[co])

    # Emit any remaining external dispatches that didn't have an explicit continuation action
    for pr, ext_list in external_dispatch_by_action.items():
        for tgt, op_l, is_ob in ext_list:
            rnid = _safe_id(onto, "HP_RECV", tgt)
            if not is_ob and tgt in onto.agent_interfaces:
                if rnid not in ext_recv_nodes:
                    as_a = onto.agent_interfaces[tgt]
                    icon = "🏢" if as_a.trust == "organ" else "🤖"
                    disp = _short_title_cjk(onto, as_a.description, fallback=tgt, max_cols=16)
                    ext_recv_nodes[rnid] = (tgt, f'{rnid}["{icon} {disp}"]')
                _push_edge(nids[pr], "==>|异步派单|", rnid)
            elif is_ob and tgt in onto.service_interfaces:
                if rnid not in ext_recv_nodes:
                    ss_i = onto.service_interfaces[tgt]
                    disp = _short_title_cjk(onto, ss_i.description, fallback=tgt, max_cols=16)
                    ext_recv_nodes[rnid] = (tgt, f'{rnid}["🔌 {disp}"]')
                _push_edge(nids[pr], "==>|异步外发|", rnid)

    # Bridge Outbox external ServiceInterface -> matching @webhook callback in happy path
    for (r_ent, r_st), bridges in hp_outbox_bridges.items():
        for co in consumers.get((r_ent, r_st), ()):
            if _is_webhook_action(onto, kept_actions[co]):
                for _src_a, tgt_svc in bridges:
                    rnid = _safe_id(onto, "HP_RECV", tgt_svc)
                    if rnid in ext_recv_nodes:
                        _push_edge(rnid, "-.->|回调结算|", nids[co])

    # 2. Upstream document -> downstream document creator / progression links
    def _required_ref_targets_of(aspec: "ActionSpec") -> set[str]:
        tgts: set[str] = set()
        if aspec.params_model is None:
            return tgts
        for pname, finfo in aspec.params_model.model_fields.items():
            if not finfo.is_required():
                continue
            for meta in getattr(finfo, "metadata", ()) or ():
                t = getattr(meta, "target", None)
                if t is not None:
                    tn = t.__name__ if isinstance(t, type) else str(t)
                    if tn in eff_ents:
                        tgts.add(tn)
            for en, ec in non_wi_entities.items():
                if en in eff_ents and pname == ec.__oo_pk__:
                    tgts.add(en)
        return tgts

    def _effective_req_docs(
        aspec: "ActionSpec",
        sem: Mapping[str, Any],
        created_here: set[str],
    ) -> set[str]:
        """Resolve upstream document dependencies while ignoring cross-module optional Ref links."""
        opt_cross_mod: set[str] = set()
        if scope_entities is None and created_here and aspec.params_model is not None and onto.entity_modules:
            created_mods = {onto.entity_modules.get(c) for c in created_here if onto.entity_modules.get(c)}
            if created_mods:
                for _pname, finfo in aspec.params_model.model_fields.items():
                    if finfo.is_required():
                        continue
                    for meta in getattr(finfo, "metadata", ()) or ():
                        t = getattr(meta, "target", None)
                        if t is not None:
                            tn = t.__name__ if isinstance(t, type) else str(t)
                            t_mod = onto.entity_modules.get(tn)
                            if t_mod and t_mod not in created_mods:
                                opt_cross_mod.add(tn)
        return ((set(sem.get("requires", ())) - opt_cross_mod) | _required_ref_targets_of(aspec)) & eff_ents

    # Link receipt/callback handlers (e.g. apply_approval_receipt) from dispatched external AgentInterfaces
    # even when they also directly mutate entity status (transitions non-empty).
    def _is_workitem_receipt_handler(aname_chk: str, aspec_chk: "ActionSpec") -> bool:
        if aname_chk in external_dispatch_by_action:
            return False
        stem_l = (aspec_chk.method_name or aname_chk.split(".")[-1]).lower()
        if any(tok in stem_l for tok in ("apply_approval", "approval_receipt", "apply_receipt", "workitem_receipt")):
            return True
        if aspec_chk.params_model is not None and any(
            k in ("work_item_id", "receipt_item_id")
            for k in aspec_chk.params_model.model_fields
        ):
            return True
        return False

    for aname, aspec in kept_actions.items():
        if _is_workitem_receipt_handler(aname, aspec) and ext_recv_nodes:
            for rnid, (ext_lid, _) in ext_recv_nodes.items():
                if ext_lid in onto.agent_interfaces:
                    _push_edge(rnid, "-.->|回执推进|", nids[aname])

    for aname, aspec in kept_actions.items():
        sem = all_semantics.get(aname, {})
        created_here = {c for c, _ in sem.get("creates", ())}
        req_docs = _effective_req_docs(aspec, sem, created_here)

        if created_here:
            for up_doc in req_docs:
                if up_doc in created_here or onto.resolve_entity_kind(up_doc) in ("master", "ledger"):
                    continue
                up_fsm = fsm_info.get(up_doc)
                up_neg = up_fsm[2] if up_fsm else set()
                up_state_reqs = [
                    st
                    for re_e, re_sts in sem.get("state_requires", ())
                    if re_e == up_doc
                    for st in re_sts
                    if st not in up_neg
                ]
                is_stateless_child = bool(up_fsm is not None and all(c not in fsm_info for c in created_here))

                # Prefer linking from the upstream doc's forward approval/submit actions rather than raw draft creation,
                # excluding any action that consumes/transitions the entity created right here (prevents inverted edges!).
                def _consumes_created(cand_act: str) -> bool:
                    c_sem = all_semantics.get(cand_act, {})
                    c_touched = set(c_sem.get("requires", ())) | {t[0] for t in c_sem.get("transitions", ())}
                    return bool(c_touched & created_here)

                already_linked_from_state_req = bool(
                    up_state_reqs
                    and any(
                        u in {nids[pr] for st in up_state_reqs for pr in producers.get((up_doc, st), ()) if pr in nids}
                        and v == nids[aname]
                        for u, _, v in raw_edges
                    )
                )

                if is_stateless_child:
                    # Stateless child/line-item action (e.g. add_cargo_item(parent_id: Ref[MainDoc])):
                    # NEVER chain after parent's terminal/later transitions! Link right after state_requires
                    # producer (already wired in Section 1) or parent creator, and feed into the parent's
                    # next forward transition out of that anchor state so chronological order stays faithful.
                    if not already_linked_from_state_req:
                        up_sources = [a for a in doc_creators.get(up_doc, ()) if a != aname and not _consumes_created(a)]
                        for src_act in up_sources:
                            if any(u == nids[aname] and v == nids[src_act] for u, _, v in raw_edges):
                                continue
                            _push_edge(nids[src_act], "-->", nids[aname])
                    has_child_consumer = any(
                        other_a != aname
                        and bool(
                            (set(all_semantics.get(other_a, {}).get("requires", ())) | {t[0] for t in all_semantics.get(other_a, {}).get("transitions", ())})
                            & created_here
                        )
                        for other_a in kept_actions
                    )
                    if not has_child_consumer and up_fsm is not None:
                        up_init, up_dist, _, _ = up_fsm
                        anchor_states = up_state_reqs or ([up_init] if up_init else [])
                        for st in anchor_states:
                            st_rank = up_dist.get(st, 0)
                            for co in consumers.get((up_doc, st), ()):
                                if co == aname or co not in nids:
                                    continue
                                co_sem = all_semantics.get(co, {})
                                advances_from_st = any(
                                    te == up_doc
                                    and st in f_sts
                                    and t_st not in up_neg
                                    and up_dist.get(t_st, 0) > st_rank
                                    for te, f_sts, t_st in co_sem.get("transitions", ())
                                )
                                if advances_from_st and not any(u == nids[co] and v == nids[aname] for u, _, v in raw_edges):
                                    _push_edge(nids[aname], "-->", nids[co])
                    continue

                if already_linked_from_state_req:
                    continue

                up_sources = [a for a in doc_ready_actions.get(up_doc, ()) if a != aname and not _consumes_created(a)]
                # If non-waiting ready actions exist (e.g. receipt handler producing 'approved'),
                # prefer them over actions that wait on external AgentInterface dispatch ('pending_approval').
                non_waiting = [a for a in up_sources if not any(not is_ob for _, _, is_ob in external_dispatch_by_action.get(a, ()))]
                if non_waiting:
                    up_sources = non_waiting
                if not up_sources:
                    up_sources = [a for a in doc_creators.get(up_doc, ()) if a != aname and not _consumes_created(a)]
                for src_act in up_sources:
                    if any(u == nids[aname] and v == nids[src_act] for u, _, v in raw_edges):
                        continue
                    _push_edge(nids[src_act], "-->", nids[aname])
        elif sem.get("transitions"):
            # For unguarded transitions on a created downstream doc (e.g. complete_delivery mutating Delivery -> done),
            # ensure its creator links forward into this completion action.
            for t_ent, f_sts, _t_st in sem.get("transitions", ()):
                if not f_sts and t_ent in eff_ents and onto.resolve_entity_kind(t_ent) == "document":
                    for cr_act in doc_creators.get(t_ent, ()):
                        if cr_act != aname and not _is_workitem_receipt_handler(aname, aspec):
                            _push_edge(nids[cr_act], "-->", nids[aname])
        elif not sem.get("state_requires"):
            # Top-level / Service.@op progression action (e.g. complete_delivery / apply_approval_receipt)
            # Link from the action's required document creator/ready step (or external organ if it is a receipt handler)
            is_receipt_handler = _is_workitem_receipt_handler(aname, aspec)
            linked_ext = False
            if is_receipt_handler and ext_recv_nodes:
                for rnid in ext_recv_nodes:
                    _push_edge(rnid, "-.->|回执推进|", nids[aname])
                    linked_ext = True
            for up_doc in req_docs:
                if onto.resolve_entity_kind(up_doc) in ("master", "ledger"):
                    continue
                if linked_ext:
                    # Also connect downstream doc creators of up_doc AFTER this receipt handler,
                    # strictly forbidding cycles back into creators of any doc handled by this receipt.
                    for other_a, other_spec in kept_actions.items():
                        if other_a == aname:
                            continue
                        other_sem = all_semantics.get(other_a, {})
                        other_created = {c for c, _ in other_sem.get("creates", ())}
                        if not other_created or (other_created & req_docs):
                            continue
                        other_reqs = _effective_req_docs(other_spec, other_sem, other_created)
                        if up_doc in other_reqs:
                            _push_edge(nids[aname], "-->", nids[other_a])
                    continue
                up_sources = [a for a in doc_creators.get(up_doc, ()) if a != aname]
                if not up_sources:
                    up_sources = [a for a in doc_ready_actions.get(up_doc, ()) if a != aname]
                for src_act in up_sources:
                    if any(u == nids[aname] and v == nids[src_act] for u, _, v in raw_edges):
                        continue
                    _push_edge(nids[src_act], "-->", nids[aname])

    # 3. Transitive reduction to eliminate redundant shortcut edges (keeps happy path crisp and linear!)
    all_node_ids = list(node_decls.keys()) + list(ext_recv_nodes.keys())
    reduced_edges = _transitive_reduce(all_node_ids, raw_edges)

    # Topological order of nodes for chronological swimlane & node layout
    in_deg: dict[str, int] = {nid: 0 for nid in all_node_ids}
    out_deg: dict[str, int] = {nid: 0 for nid in all_node_ids}
    adj_order: dict[str, list[str]] = {nid: [] for nid in all_node_ids}
    for u, _arrow, v in reduced_edges:
        if u in out_deg:
            out_deg[u] += 1
        if v in in_deg:
            in_deg[v] += 1
        if u in adj_order:
            adj_order[u].append(v)

    topo_order: list[str] = []
    q_topo: deque[str] = deque([nid for nid in all_node_ids if in_deg[nid] == 0])
    rem_in = dict(in_deg)
    while q_topo:
        cur = q_topo.popleft()
        topo_order.append(cur)
        for nxt in adj_order.get(cur, ()):
            rem_in[nxt] -= 1
            if rem_in[nxt] == 0:
                q_topo.append(nxt)
    for nid in all_node_ids:
        if nid not in topo_order:
            topo_order.append(nid)

    # Populate swimlanes in chronological topological order
    for nid in topo_order:
        if nid in node_decls:
            lid, decl = node_decls[nid]
            _add_node(lid, nid, decl)
        elif nid in ext_recv_nodes:
            lid, decl = ext_recv_nodes[nid]
            _add_node(lid, nid, decl)

    non_empty_lanes = [lid for lid, (_, decls, _) in lanes.items() if decls]
    roots = [nid for nid in topo_order if nid in node_decls and in_deg.get(nid, 0) == 0]
    sinks = [nid for nid in topo_order if nid in node_decls and out_deg.get(nid, 0) == 0]
    if not sinks:
        sinks = [nid for nid in topo_order if out_deg.get(nid, 0) == 0]

    total_inner_nodes = len(all_node_ids)
    direction = "LR" if (len(non_empty_lanes) <= 3 and total_inner_nodes <= 10) else "TB"

    lines: list[str] = [FLOWCHART_INIT, f"flowchart {direction}"]
    final_edges: list[str] = [f"    {u} {arrow} {v}" for u, arrow, v in reduced_edges]
    extra_markers = 0
    if roots:
        lines.append('    HP_START(("● 开始"))')
        extra_markers += 1
        for rn in roots[:6]:
            final_edges.insert(0, f"    HP_START --> {rn}")

    for lid in non_empty_lanes:
        title, decls, _ = lanes[lid]
        lines.append(f'    subgraph {_safe_id(onto, "HP_LANE", lid)}["{title}"]')
        for d in decls:
            lines.append(f"        {d}")
        lines.append("    end")

    if sinks:
        lines.append('    HP_END(("● 结束"))')
        extra_markers += 1
        for sn in sinks[:6]:
            final_edges.append(f"    {sn} --> HP_END")

    lines.extend(final_edges)
    if sinks:
        lines.append("    classDef hpEndNode stroke-width:3px;")
        lines.append("    class HP_END hpEndNode;")

    cat_order = ("修改与改派", "退回与反审", "作废与异常分支", "可选协作分支", "基础档案与台账维护")
    omitted_list: list[dict[str, Any]] = []
    for cat in cat_order:
        acts = omitted_buckets.get(cat)
        if acts:
            omitted_list.append({"category": cat, "actions": acts})
    for cat, acts in omitted_buckets.items():
        if cat not in cat_order and acts:
            omitted_list.append({"category": cat, "actions": acts})

    omitted_summary = (
        "已省略非主干分支：" + "；".join(f"{it['category']}（{'、'.join(it['actions'])}）" for it in omitted_list)
        if omitted_list
        else ""
    )
    return {
        "mermaid": "\n".join(lines),
        "node_count": total_inner_nodes + extra_markers,
        "edge_count": len(final_edges),
        "omitted_branches": omitted_list,
        "omitted_summary": omitted_summary,
    }
