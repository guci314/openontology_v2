"""ERP PP/QM 第 1 轮真实浏览器黑盒验收 & Meta-Auditor 全量 P1/P2 缺陷双层棘轮永久回归套件。

通过真实隔离进程 ``M0SessionManager`` 端到端校验前端卡片协议（``oo.card/v1``），
逐项锁死第 1 轮暴露的全部 P1/P2 缺陷与 Meta-Auditor 补测盲区，防止任何语义回退：
- P1-1: 全部 41 个写服务执行结果零未翻译英文字段名、零裸露内部账号，成本结算/合规核销/改派/入库/领料下拉框纯中文且带单据号+批次号+当前状态；
- P1-2: 核销全批拒收报废检验批后执行结果状态精确显示「全批拒收报废」（严禁被 WorkItem 覆盖显示「已退回」）；
- P1-3: 循环 BOM 拦截报错原样保真企业真实物料编码（如 SEMI-CYC-A -> SEMI-CYC-B -> SEMI-CYC-A），严禁被机械替换成「半成品-CYC-A」；
- P1-4 + Meta-Auditor 盲区: 仓库成品入库表单特采客户字段清晰标示为「限定收货客户名称」，检验批下拉完整展示检验批号+批次号+当前放行状态，并端到端走通让步特采分级审批与限定客户特采入库控制；
- P1-5: 未委托外部实验室复检的检验批，内部台账、详情与完工返回强制显示「不适用（免检）」且 ``lab_report_signed`` 恒为 False（严禁误标为「是」）；
- P2-1 / P2-2 / P2-3 / P2-4 + Meta-Auditor 盲区: 政策表单零截断且保留单位、全站零 DFS/PII/SLA 缩写、按钮标题 ≤18 字零省略号截断、BOM 下拉无重复版本号、外部实验室双人实名收件箱零串单隔离且禁用未认领「⚡ 一键同意」。
"""

from __future__ import annotations

import inspect
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from examples.erp_pp_qm.domain import erp_pp_qm_domain as dom
from openontology import Actor, WorkItem
from openontology.errors import InvariantError, OpenOntologyError
from openontology.mcp._m0_worker_helpers import (
    extract_return_field_labels,
    format_object_label,
    friendly_error,
)
from openontology.mcp.cards import _short_zh_action_label
from openontology.mcp.m0_tools import M0SessionManager, OpenSessionParams
from openontology.runtime.engine import OntologyRuntime

RUNTIME_MODULE = str(Path(__file__).resolve().parents[1] / "runtime" / "erp_pp_qm_runtime.py")
PLANT_RLS = {"plant_code": dom.DEFAULT_PLANT_CODE}
_APPROVAL_BOOL_KEYS = frozenset(
    {"approved", "is_approved", "pass", "passed", "agree", "accepted", "accept", "confirmed"}
)


def _open_sess(
    mgr: M0SessionManager,
    db_file: Path,
    *,
    role: str,
    actor_id: str = "",
    surface: str = "role",
) -> str:
    res = mgr.open_session(
        OpenSessionParams(
            runtime_module=RUNTIME_MODULE,
            mode="live",
            surface=surface,  # type: ignore[arg-type]
            role=role,
            actor_id=actor_id or None,
            db_path=str(db_file),
            rls_tags={} if surface == "public" else dict(PLANT_RLS),
            emit_cards=True,
        )
    )
    return str(res["session_id"])


def _extract_ui_form_field_label(raw_desc: str) -> str:
    """精确复刻 plugins/antigravity-openontology/ui/src/renderer.js:445-448 表单字段标签提取逻辑。"""
    head = re.split(r"[：:。，,\n]", raw_desc)[0]
    cleaned = re.sub(r"[（(][^）)]*[）)]?", "", head).strip()
    return cleaned[:16]


def _find_quick_approval_bool_key(result_schema: dict[str, Any] | None) -> str | None:
    """精确复刻 plugins/antigravity-openontology/ui/src/focus_sync.js:347-360 一键同意判定逻辑。"""
    if not isinstance(result_schema, dict) or not isinstance(result_schema.get("properties"), dict):
        return None
    props = result_schema["properties"]
    req = set(result_schema.get("required") or [])
    bool_key: str | None = None
    for k, s in props.items():
        if isinstance(s, dict) and s.get("type") == "boolean" and k.lower() in _APPROVAL_BOOL_KEYS:
            bool_key = k
        elif k in req and (not isinstance(s, dict) or s.get("default") is None):
            return None
    return bool_key


def _assert_all_return_keys_chinese(card_payload: dict[str, Any], ctx_name: str) -> None:
    ret = card_payload.get("return_value")
    ret_lbls = card_payload.get("return_field_labels") or {}
    assert isinstance(ret, dict) and ret, f"{ctx_name} 返回值应为非空字典"
    for k in ret.keys():
        lbl = str(ret_lbls.get(k) or "")
        assert any("\u4e00" <= ch <= "\u9fff" for ch in lbl), (
            f"{ctx_name} 执行结果裸露未翻译英文字段 {k!r} (label={lbl!r})"
        )


def test_r1_p1_1_all_service_ops_have_chinese_return_labels_and_clean_dropdowns() -> None:
    """P1-1 + P2-3：全部 41 个写服务声明强类型中文返回模型，核销/改派/入库/预占/BOM 下拉选项纯中文零重名零内部账号。"""
    svc_spec = dom.erp_pp_qm.services["PpQmService"]
    write_op_count = 0
    for op_name, ospec in svc_spec.operations.items():
        if ospec.readonly:
            continue
        write_op_count += 1
        extracted = extract_return_field_labels(ospec.return_type)
        assert extracted, f"{ospec.full_name} 必须声明强类型中文 Value 返回模型，禁止裸 dict[str, Any]"
        for rk, rlbl in extracted.items():
            assert any("\u4e00" <= ch <= "\u9fff" for ch in rlbl), f"{ospec.full_name}.{rk} 缺少中文标签: {rlbl!r}"
    assert write_op_count == 41

    # Explicitly verify zero state-code collision with WorkItem or across entities with different Chinese labels
    wi_states = dict(getattr(WorkItem, "__oo_state_labels__", {}) or {})
    seen: dict[str, tuple[str, str]] = {k: ("WorkItem", v) for k, v in wi_states.items()}
    for ename, ecls in dom.erp_pp_qm.entities.items():
        if issubclass(ecls, WorkItem):
            continue
        for st_code, st_zh in (getattr(ecls, "__state_labels__", {}) or {}).items():
            if st_code in seen:
                prev_ent, prev_zh = seen[st_code]
                assert prev_zh == st_zh, (
                    f"状态码碰撞导致前端语义覆盖：{ename}.{st_code}={st_zh!r} 与 {prev_ent}.{st_code}={prev_zh!r}"
                )
            seen[st_code] = (ename, st_zh)

    # Dropdown option formatting checks across WorkItems, InspectionLot, Reservation, and BOM
    qiw_label = format_object_label(
        dom.QmInspectionWorkItem,
        {
            "item_id": "QIW-004",
            "lot_label": "QLOT-002·林致远",
            "batch_title": "LOT-202612-002·全批拒收报废",
            "from_role": "QualityCoordinatorRole",
            "reply_role": "ComplianceQualityRole",
            "inspector_id": "organ:inspector_lin",
        },
        {},
    )
    assert "QualityCoordinatorRole" not in qiw_label and "ComplianceQualityRole" not in qiw_label
    assert "organ:" not in qiw_label
    assert all(tok in qiw_label for tok in ("QLOT-002", "林致远", "LOT-202612-002", "全批拒收报废", "QIW-004"))

    qlw_label = format_object_label(
        dom.QmLabSignWorkItem,
        {
            "item_id": "QLW-001",
            "lab_label": "QLOT-001/LAB-001",
            "batch_title": "LOT-202612-001·已签署合格",
            "from_role": "QualityCoordinatorRole",
            "reply_role": "ComplianceQualityRole",
            "signer_id": "organ:lab_he",
        },
        {},
    )
    assert "QualityCoordinatorRole" not in qlw_label and "ComplianceQualityRole" not in qlw_label
    assert "organ:" not in qlw_label
    assert all(tok in qlw_label for tok in ("QLOT-001/LAB-001", "LOT-202612-001", "已签署合格", "QLW-001"))

    lot_label = format_object_label(
        dom.QmInspectionLot,
        {
            "id": "QLOT-002",
            "lot_title": "批次 LOT-202612-002",
            "lot_status_label": "全批拒收报废",
            "batch_no": "LOT-202612-002",
            "assigned_inspector_id": "organ:inspector_xu",
            "conclusion": "原质检官未签署无利益关联声明...",
        },
        {},
    )
    assert "organ:" not in lot_label and "原质检官" not in lot_label
    assert all(tok in lot_label for tok in ("QLOT-002", "LOT-202612-002", "全批拒收报废"))

    bom_label = format_object_label(
        dom.PpBomHeader,
        {"id": "BOM-004", "bom_code": "BOM-CYC-B", "bom_name": "循环测试组件B BOM-CYC-B", "version": "V1.0"},
        {},
    )
    assert "V1.0 · V1.0" not in bom_label
    assert bom_label == "循环测试组件B BOM-CYC-B · V1.0 (BOM-004)"

    rsv_label = format_object_label(
        dom.PpReservation,
        {"id": "RSV-001", "summary_title": "MO-001·精密油封×20.00", "status": "RSV_ACTIVE"},
        {},
    )
    assert rsv_label == "MO-001·精密油封×20.00 (RSV-001)"


def test_r1_end_to_end_m0_cards_all_p1_p2_and_auditor_backfills(tmp_path: Path) -> None:
    """全量 M0 隔离会话端到端棘轮：真实验证 P1-1~P1-5、双实验室收件箱隔离、特采受限入库与成本结算卡全中文渲染。"""
    db_file = tmp_path / "r1_uat_e2e.sqlite3"
    mgr = M0SessionManager(allow_admin=False)
    try:
        comp_s = _open_sess(mgr, db_file, role="ComplianceQualityRole", actor_id="human:compliance_wu")
        md_s = _open_sess(mgr, db_file, role="MasterDataAdminRole", actor_id="human:masterdata_zhou")
        plan_s = _open_sess(mgr, db_file, role="PlannerRole", actor_id="human:planner_chen")
        shop_s = _open_sess(mgr, db_file, role="ShopfloorSupervisorRole", actor_id="human:shopfloor_zhao")
        qc_s = _open_sess(mgr, db_file, role="QualityCoordinatorRole", actor_id="human:qc_coord_sun")
        wh_s = _open_sess(mgr, db_file, role="WarehouseSupervisorRole", actor_id="human:warehouse_wang")
        cost_s = _open_sess(mgr, db_file, role="CostAccountantRole", actor_id="human:cost_li")
        insp_xu_s = _open_sess(mgr, db_file, role="IndependentInspectorTerminal", actor_id="organ:inspector_xu", surface="mailbox")
        insp_lin_s = _open_sess(mgr, db_file, role="IndependentInspectorTerminal", actor_id="organ:inspector_lin", surface="mailbox")
        lab_he_s = _open_sess(mgr, db_file, role="LabSignerTerminal", actor_id="organ:lab_he", surface="mailbox")
        lab_song_s = _open_sess(mgr, db_file, role="LabSignerTerminal", actor_id="organ:lab_song", surface="mailbox")
        pub_s = _open_sess(mgr, db_file, role="__public__", actor_id="ext:guest_01", surface="public")

        # 1) Policy + Materials + Legal BOM + Circular BOM (P1-3 verbatim codes!)
        pol_id = mgr.call(comp_s, "invoke_action", {"action": "PpQmService.create_policy", "params": {}})["result"]["return_value"]["policy_id"]
        rm_id = mgr.call(
            md_s,
            "invoke_action",
            {
                "action": "PpQmService.create_material",
                "params": {
                    "material_code": "RAW-SEAL-01",
                    "material_name": "精密油封",
                    "material_type": "MAT_RAW",
                    "standard_unit_cost": "100.00",
                    "on_hand_qty": "200.00",
                },
            },
        )["result"]["return_value"]["material_id"]
        fg_id = mgr.call(
            md_s,
            "invoke_action",
            {
                "action": "PpQmService.create_material",
                "params": {
                    "material_code": "FG-SPINDLE-01",
                    "material_name": "精密电主轴",
                    "material_type": "MAT_FINISHED",
                    "standard_unit_cost": "300.00",
                    "on_hand_qty": "0.00",
                },
            },
        )["result"]["return_value"]["material_id"]
        bom_id = mgr.call(
            md_s,
            "invoke_action",
            {"action": "PpQmService.create_bom", "params": {"bom_code": "BOM-SPD-01", "parent_material_id": fg_id}},
        )["result"]["return_value"]["bom_id"]
        mgr.call(
            md_s,
            "invoke_action",
            {"action": "PpQmService.add_bom_line", "params": {"bom_id": bom_id, "component_material_id": rm_id, "qty_per_base": "2.00"}},
        )
        mgr.call(md_s, "invoke_action", {"action": "PpQmService.activate_bom", "params": {"bom_id": bom_id}})

        # P1-3: 2-hop circular BOM SEMI-CYC-A -> SEMI-CYC-B -> SEMI-CYC-A MUST preserve verbatim material codes!
        mat_a = mgr.call(
            md_s,
            "invoke_action",
            {
                "action": "PpQmService.create_material",
                "params": {
                    "material_code": "SEMI-CYC-A",
                    "material_name": "循环测试组件A",
                    "material_type": "MAT_SEMI",
                    "standard_unit_cost": "100.00",
                },
            },
        )["result"]["return_value"]["material_id"]
        mat_b = mgr.call(
            md_s,
            "invoke_action",
            {
                "action": "PpQmService.create_material",
                "params": {
                    "material_code": "SEMI-CYC-B",
                    "material_name": "循环测试组件B",
                    "material_type": "MAT_SEMI",
                    "standard_unit_cost": "100.00",
                },
            },
        )["result"]["return_value"]["material_id"]
        bom_a = mgr.call(
            md_s, "invoke_action", {"action": "PpQmService.create_bom", "params": {"bom_code": "BOM-CYC-A", "parent_material_id": mat_a}}
        )["result"]["return_value"]["bom_id"]
        mgr.call(
            md_s,
            "invoke_action",
            {"action": "PpQmService.add_bom_line", "params": {"bom_id": bom_a, "component_material_id": mat_b, "qty_per_base": "1.00"}},
        )
        mgr.call(md_s, "invoke_action", {"action": "PpQmService.activate_bom", "params": {"bom_id": bom_a}})
        bom_b = mgr.call(
            md_s, "invoke_action", {"action": "PpQmService.create_bom", "params": {"bom_code": "BOM-CYC-B", "parent_material_id": mat_b}}
        )["result"]["return_value"]["bom_id"]
        mgr.call(
            md_s,
            "invoke_action",
            {"action": "PpQmService.add_bom_line", "params": {"bom_id": bom_b, "component_material_id": mat_a, "qty_per_base": "1.00"}},
        )
        with pytest.raises(OpenOntologyError) as exc_cyc:
            mgr.call(md_s, "invoke_action", {"action": "PpQmService.activate_bom", "params": {"bom_id": bom_b}})
        cyc_card = getattr(exc_cyc.value, "_oo_card", None)
        assert isinstance(cyc_card, dict)
        cyc_msg = cyc_card["payload"]["error"]["message"]
        assert "SEMI-CYC-A" in cyc_msg and "SEMI-CYC-B" in cyc_msg, f"真实物料编码被篡改: {cyc_msg!r}"
        assert "半成品-CYC-A" not in cyc_msg and "半成品-CYC-B" not in cyc_msg

        # 2) Order 1 (requires_lab_report=True): Lab dual-person isolation + no quick-approve + Dispute -> Reassign -> Concession + Restricted Receipt -> 0.00 Cost Settlement!
        plo1 = mgr.call(
            plan_s,
            "invoke_action",
            {
                "action": "PpQmService.run_mrp_net_requirement",
                "params": {
                    "material_id": fg_id,
                    "bom_id": bom_id,
                    "policy_id": pol_id,
                    "demand_source": "SO-UAT-01",
                    "gross_requirement_qty": "10.00",
                },
            },
        )["result"]["return_value"]["planned_order_id"]
        mo1 = mgr.call(
            plan_s,
            "invoke_action",
            {
                "action": "PpQmService.convert_planned_to_production_order",
                "params": {"planned_order_id": plo1, "batch_no": "LOT-202612-001", "accounting_period": "2026-12"},
            },
        )["result"]["return_value"]["order_id"]
        rsv1 = mgr.call(plan_s, "invoke_action", {"action": "PpQmService.release_production_order", "params": {"order_id": mo1}})[
            "result"
        ]["return_value"]["reservation_ids"][0]
        # Verify reservation dropdown has zero mid-parenthesis truncation
        mi_form = mgr.call(shop_s, "dry_run_action", {"action": "PpQmService.issue_material", "form_only": True})
        rsv_opts = mi_form["input_schema"]["properties"]["reservation_id"]["x-oo-options"]
        assert any(o["value"] == rsv1 and "精密油封×20.00" in o["label"] and f"({rsv1})" in o["label"] for o in rsv_opts), rsv_opts

        mgr.call(shop_s, "invoke_action", {"action": "PpQmService.issue_material", "params": {"order_id": mo1, "reservation_id": rsv1, "qty": "20.00"}})
        mgr.call(
            shop_s,
            "invoke_action",
            {
                "action": "PpQmService.report_operation",
                "params": {
                    "order_id": mo1,
                    "reported_qty": "10.00",
                    "labor_hours": "12.00",
                    "labor_cost": "600.00",
                    "overhead_cost": "450.00",
                    "accounting_period": "2026-12",
                },
            },
        )
        lot1 = mgr.call(
            shop_s,
            "invoke_action",
            {
                "action": "PpQmService.complete_production_order",
                "params": {
                    "order_id": mo1,
                    "completed_qty": "10.00",
                    "device_calibrated_until": (datetime.now(timezone.utc) + timedelta(days=90)).isoformat(),
                    "requires_lab_report": True,
                },
            },
        )["result"]["return_value"]["lot_id"]

        # Meta-Auditor Backfill Clue #3 + P2-4: External Lab dual-person isolation & NO ⚡ 一键同意
        lab_out = mgr.call(
            qc_s,
            "invoke_action",
            {"action": "PpQmService.create_lab_order", "params": {"lot_id": lot1, "lab_signer_actor_id": "organ:lab_he"}},
        )["result"]["return_value"]
        qlw1 = lab_out["work_item_id"]

        he_inbox = mgr.call(lab_he_s, "work_items", {"op": "inbox"})
        song_inbox = mgr.call(lab_song_s, "work_items", {"op": "inbox"})
        he_card_items = he_inbox["card"]["payload"]["inbox"]["items"]
        song_card_items = song_inbox["card"]["payload"]["inbox"]["items"]
        assert len([i for i in he_card_items if i.get("bucket") != "others"]) == 1
        assert len([i for i in song_card_items if i.get("bucket") != "others"]) == 0, "同终端另一实验室签署人必须 0 待办隔离"
        qlw_item = next(i for i in he_card_items if i["item_id"] == qlw1)
        assert _find_quick_approval_bool_key(qlw_item.get("result_schema")) is None, "外部实验室未认领卡片严禁暴露「⚡ 一键同意」"

        mgr.call(lab_he_s, "work_items", {"op": "start", "item_id": qlw1})
        mgr.call(
            lab_he_s,
            "work_items",
            {
                "op": "complete",
                "item_id": qlw1,
                "resolution": "实验室检测全部合格",
                "result_payload": {
                    "passed": True,
                    "signer_signature": "LAB-HE-SIG-001",
                    "measurement_summary": "耐压、温升与动平衡检验合格",
                },
            },
        )
        # P1-1②: Lab receipt apply dropdown & committed card purely Chinese with lot+lab+batch+status
        lab_form = mgr.call(comp_s, "dry_run_action", {"action": "PpQmService.apply_lab_report_receipt", "form_only": True})
        qlw_opts = lab_form["input_schema"]["properties"]["item_id"]["x-oo-options"]
        assert any(
            o["value"] == qlw1
            and lot1 in o["label"]
            and "LOT-202612-001" in o["label"]
            and "已签署合格" in o["label"]
            and "QualityCoordinatorRole" not in o["label"]
            and "organ:" not in o["label"]
            for o in qlw_opts
        ), qlw_opts
        lab_apply_card = mgr.call(comp_s, "invoke_action", {"action": "PpQmService.apply_lab_report_receipt", "params": {"item_id": qlw1}})["card"]["payload"]
        _assert_all_return_keys_chinese(lab_apply_card, "apply_lab_report_receipt")

        # Dispute freeze -> check resolve_disputed_lot dropdown (P1-1③ zero organ: leak!) -> Reassign to Lin -> Concession split!
        qiw_xu = mgr.call(
            qc_s,
            "invoke_action",
            {"action": "PpQmService.dispatch_inspection_lot", "params": {"lot_id": lot1, "inspector_actor_id": "organ:inspector_xu"}},
        )["result"]["return_value"]["work_item_id"]
        mgr.call(insp_xu_s, "work_items", {"op": "start", "item_id": qiw_xu})
        mgr.call(
            insp_xu_s,
            "work_items",
            {
                "op": "complete",
                "item_id": qiw_xu,
                "resolution": "申报利益回避",
                "result_payload": {"conflict_free_declared": False, "relation_hit": True, "electronic_signature": ""},
            },
        )
        dispute_form = mgr.call(comp_s, "dry_run_action", {"action": "PpQmService.resolve_disputed_lot", "form_only": True})
        disp_opts = dispute_form["input_schema"]["properties"]["lot_id"]["x-oo-options"]
        assert any(
            o["value"] == lot1
            and "LOT-202612-001" in o["label"]
            and "争议冻结待改派" in o["label"]
            and lot1 in o["label"]
            and "organ:" not in o["label"]
            for o in disp_opts
        ), f"争议检验批下拉框不合格或泄露内部账号: {disp_opts}"

        qiw_lin = mgr.call(
            comp_s,
            "invoke_action",
            {"action": "PpQmService.resolve_disputed_lot", "params": {"lot_id": lot1, "new_inspector_actor_id": "organ:inspector_lin"}},
        )["result"]["return_value"]["work_item_id"]
        mgr.call(insp_lin_s, "work_items", {"op": "start", "item_id": qiw_lin})
        mgr.call(
            insp_lin_s,
            "work_items",
            {
                "op": "complete",
                "item_id": qiw_lin,
                "resolution": "8台放行、1台申请让步特采、1台报废",
                "result_payload": {
                    "conflict_free_declared": True,
                    "relation_hit": False,
                    "electronic_signature": "ESIG-LIN-SPLIT-01",
                    "release_qty": "8.00",
                    "concession_qty": "1.00",
                    "scrap_qty": "1.00",
                    "conclusion": "8台合格放行，1台外壳微划痕申请让步特采，1台尺寸超差报废",
                },
            },
        )

        # Meta-Auditor Backfill Clue #2 + P1-4: Tier-1 Concession approval -> Restricted customer receipt!
        cnc_id = mgr.call(
            qc_s,
            "invoke_action",
            {
                "action": "PpQmService.create_concession_request",
                "params": {
                    "lot_id": lot1,
                    "batch_std_cost": "300.00",
                    "rework_sorting_cost": "50.00",
                    "characteristic_class": "CHAR_GENERAL",
                    "restriction_customer": "华东重工装备有限公司",
                    "restriction_scope": "限非核心工装验证台架使用，60天内有效",
                },
            },
        )["result"]["return_value"]["concession_id"]
        cnc_approve_card = mgr.call(
            comp_s, "invoke_action", {"action": "PpQmService.approve_concession_qa", "params": {"concession_id": cnc_id}}
        )["card"]["payload"]
        _assert_all_return_keys_chinese(cnc_approve_card, "approve_concession_qa")

        # Wrong customer for concession receipt MUST be blocked!
        with pytest.raises(OpenOntologyError):
            mgr.call(
                wh_s,
                "invoke_action",
                {
                    "action": "PpQmService.post_finished_goods_receipt",
                    "params": {
                        "lot_id": lot1,
                        "qty": "1.00",
                        "receipt_type": "RECEIPT_CONCESSION",
                        "target_customer": "未授权客户乙",
                    },
                },
            )
        # Valid released receipt (8) + valid restricted-customer concession receipt (1) + scrap quarantine (1)
        mgr.call(
            wh_s,
            "invoke_action",
            {"action": "PpQmService.post_finished_goods_receipt", "params": {"lot_id": lot1, "qty": "8.00", "receipt_type": "RECEIPT_RELEASED"}},
        )
        mgr.call(
            wh_s,
            "invoke_action",
            {
                "action": "PpQmService.post_finished_goods_receipt",
                "params": {
                    "lot_id": lot1,
                    "qty": "1.00",
                    "receipt_type": "RECEIPT_CONCESSION",
                    "target_customer": "华东重工装备有限公司",
                },
            },
        )
        mgr.call(
            wh_s,
            "invoke_action",
            {
                "action": "PpQmService.quarantine_scrap_stock",
                "params": {"lot_id": lot1, "scrap_qty": "1.00", "scrap_loss_amount": "300.00"},
            },
        )

        # P1-1①: Real committed Service Card of settle_order_cost MUST have 100% Chinese return field labels!
        settle_out = mgr.call(
            cost_s,
            "invoke_action",
            {
                "action": "PpQmService.settle_order_cost",
                "params": {
                    "order_id": mo1,
                    "accounting_period": "2026-12",
                    "efficiency_variance": "50.00",
                    "variance_explanation": "首批次复校多耗制费 50 元",
                },
            },
        )
        settle_card = settle_out["card"]["payload"]
        _assert_all_return_keys_chinese(settle_card, "settle_order_cost")
        assert settle_card["return_choice_labels"]["status"][settle_card["return_value"]["status"]] == "已成本结算"

        # 3) Order 2 (requires_lab_report=False -> full rejection LOT_REJECTED): P1-2 + P1-5!
        plo2 = mgr.call(
            plan_s,
            "invoke_action",
            {
                "action": "PpQmService.run_mrp_net_requirement",
                "params": {
                    "material_id": fg_id,
                    "bom_id": bom_id,
                    "policy_id": pol_id,
                    "demand_source": "SO-UAT-02",
                    "gross_requirement_qty": "11.00",
                },
            },
        )["result"]["return_value"]["planned_order_id"]
        mo2 = mgr.call(
            plan_s,
            "invoke_action",
            {
                "action": "PpQmService.convert_planned_to_production_order",
                "params": {"planned_order_id": plo2, "batch_no": "LOT-202612-002", "accounting_period": "2026-12"},
            },
        )["result"]["return_value"]["order_id"]
        rsv2 = mgr.call(plan_s, "invoke_action", {"action": "PpQmService.release_production_order", "params": {"order_id": mo2}})[
            "result"
        ]["return_value"]["reservation_ids"][0]
        mgr.call(shop_s, "invoke_action", {"action": "PpQmService.issue_material", "params": {"order_id": mo2, "reservation_id": rsv2, "qty": "4.00"}})
        mgr.call(
            shop_s,
            "invoke_action",
            {
                "action": "PpQmService.report_operation",
                "params": {
                    "order_id": mo2,
                    "reported_qty": "2.00",
                    "labor_hours": "4.00",
                    "labor_cost": "120.00",
                    "overhead_cost": "80.00",
                    "accounting_period": "2026-12",
                },
            },
        )
        comp2 = mgr.call(
            shop_s,
            "invoke_action",
            {
                "action": "PpQmService.complete_production_order",
                "params": {
                    "order_id": mo2,
                    "completed_qty": "2.00",
                    "device_calibrated_until": (datetime.now(timezone.utc) + timedelta(days=90)).isoformat(),
                    "requires_lab_report": False,
                },
            },
        )
        comp2_card = comp2["card"]["payload"]
        _assert_all_return_keys_chinese(comp2_card, "complete_production_order")
        lot2 = comp2_card["return_value"]["lot_id"]
        assert comp2_card["return_value"]["lab_report_status"] == "LOT_LAB_EXEMPT"
        assert comp2_card["return_choice_labels"]["lab_report_status"]["LOT_LAB_EXEMPT"] == "不适用（免检）"

        # P1-5: Entity detail card for exempt QmInspectionLot MUST show 不适用（免检） and lab_report_signed=False!
        lot2_q = mgr.call(comp_s, "query_objects", {"entity": "QmInspectionLot", "where": {"id": lot2}, "limit": 1})
        lot2_row = lot2_q["items"][0]
        assert lot2_row["requires_lab_report"] is False
        assert lot2_row["lab_report_signed"] is False, "免外部实验室复检批次严禁把 lab_report_signed 误标为 True"
        assert lot2_row["lab_report_status"] == "LOT_LAB_EXEMPT"
        pub_trace2 = mgr.call(
            pub_s,
            "call_readonly_service",
            {"service": "PublicBatchTracePortal", "operation": "query_batch_trace", "params": {"batch_no": "LOT-202612-002"}},
        )["result"]
        assert pub_trace2["实验室检测状态"] == "免外部实验室复检"

        # Dispatch & inspector submits full rejection (2 units scrap) -> P1-2 check!
        qiw2 = mgr.call(
            qc_s,
            "invoke_action",
            {"action": "PpQmService.dispatch_inspection_lot", "params": {"lot_id": lot2, "inspector_actor_id": "organ:inspector_lin"}},
        )["result"]["return_value"]["work_item_id"]
        mgr.call(insp_lin_s, "work_items", {"op": "start", "item_id": qiw2})
        mgr.call(
            insp_lin_s,
            "work_items",
            {
                "op": "complete",
                "item_id": qiw2,
                "resolution": "动平衡严重超差，2台全批拒收报废",
                "result_payload": {
                    "conflict_free_declared": True,
                    "relation_hit": False,
                    "electronic_signature": "ESIG-LIN-REJ-02",
                    "release_qty": "0.00",
                    "concession_qty": "0.00",
                    "scrap_qty": "2.00",
                    "conclusion": "动平衡严重超差，2台全批拒收报废",
                },
            },
        )
        # Compliance manually invokes apply_inspection_verdict -> verify REAL card!
        apply2_card = mgr.call(
            comp_s, "invoke_action", {"action": "PpQmService.apply_inspection_verdict", "params": {"item_id": qiw2}}
        )["card"]["payload"]
        _assert_all_return_keys_chinese(apply2_card, "apply_inspection_verdict")
        assert apply2_card["return_value"]["status"] == "LOT_REJECTED"
        assert apply2_card["return_choice_labels"]["status"]["LOT_REJECTED"] == "全批拒收报废"
        assert apply2_card["state_labels"]["LOT_REJECTED"] == "全批拒收报废"

        # P1-1② + P1-4 + Meta-Auditor: Check real dropdown options on compliance verdict form AND warehouse receipt form!
        comp_form = mgr.call(comp_s, "dry_run_action", {"action": "PpQmService.apply_inspection_verdict", "form_only": True})
        qiw_opts = comp_form["input_schema"]["properties"]["item_id"]["x-oo-options"]
        assert any(
            o["value"] == qiw2
            and lot2 in o["label"]
            and "LOT-202612-002" in o["label"]
            and "全批拒收报废" in o["label"]
            and "QualityCoordinatorRole" not in o["label"]
            and "organ:" not in o["label"]
            for o in qiw_opts
        ), qiw_opts

        wh_form = mgr.call(wh_s, "dry_run_action", {"action": "PpQmService.post_finished_goods_receipt", "form_only": True})
        wh_props = wh_form["input_schema"]["properties"]
        assert _extract_ui_form_field_label(wh_props["target_customer"]["description"]) == "限定收货客户名称"
        lot_opts = wh_props["lot_id"]["x-oo-options"]
        assert any(
            o["value"] == lot2 and "LOT-202612-002" in o["label"] and "全批拒收报废" in o["label"] and lot2 in o["label"]
            for o in lot_opts
        ), lot_opts
    finally:
        mgr.close_all()


def test_r1_p1_3_friendly_error_preserves_material_code_prefixes() -> None:
    """P1-3 单元测试：状态标签词典绝不得把 RAW-/SEMI-/FINISHED- 物料编码前缀替换成中文假编码。"""
    st_lbls = {
        k: v
        for c in dom.erp_pp_qm.entities.values()
        for k, v in (getattr(c, "__oo_state_labels__", None) or {}).items()
    }
    _, msg = friendly_error(
        InvariantError("检测到多层 BOM 循环依赖（SEMI-CYC-A -> SEMI-CYC-B -> RAW-STEEL-01 -> FINISHED-01 -> SEMI-CYC-A）"),
        state_labels=st_lbls,
    )
    assert "SEMI-CYC-A" in msg and "SEMI-CYC-B" in msg and "RAW-STEEL-01" in msg and "FINISHED-01" in msg
    assert "原材料-" not in msg and "半成品-" not in msg and "产成品-" not in msg


def test_r1_p1_4_p2_1_p2_2_p2_4_form_labels_jargon_titles_and_mailbox_safety() -> None:
    """P1-4 + P2-1 + P2-2 + P2-4：表单字段无错标/无截断/含单位、全站零技术缩写、标题零省略号、外部实验室禁用一键同意。"""
    fgr_schema = dom.erp_pp_qm.actions["PpQmService.post_finished_goods_receipt"].json_schema()
    assert _extract_ui_form_field_label(fgr_schema["properties"]["target_customer"]["description"]) == "限定收货客户名称"

    qa_schema = dom.erp_pp_qm.actions["PpQmService.approve_concession_qa"].json_schema()
    assert _extract_ui_form_field_label(qa_schema["properties"]["customer_permit_no"]["description"]) == "客户或监管书面许可编号"
    assert _extract_ui_form_field_label(qa_schema["properties"]["inspector_countersign"]["description"]) == "独立质检官复签凭证"

    pol_schema = dom.erp_pp_qm.actions["PpQmService.create_policy"].json_schema()["properties"]
    assert _extract_ui_form_field_label(pol_schema["default_inspection_level"]["description"]) == "国标抽样检验水平"
    assert "/小时" in _extract_ui_form_field_label(pol_schema["inspector_sla_hours"]["description"])
    assert "/小时" in _extract_ui_form_field_label(pol_schema["lab_reminding_hours"]["description"])
    assert "/小时" in _extract_ui_form_field_label(pol_schema["lab_escalation_hours"]["description"])
    assert "/元" in _extract_ui_form_field_label(pol_schema["concession_tier1_limit"]["description"])
    assert "/元" in _extract_ui_form_field_label(pol_schema["concession_tier2_limit"]["description"])
    assert "/天" in _extract_ui_form_field_label(pol_schema["calibration_grace_days"]["description"])

    jargon_re = re.compile(r"\b(DFS|PII|SLA|Pure PIM)\b")
    for aname, aspec in dom.erp_pp_qm.actions.items():
        if aspec.service_cls is None:
            continue
        short_title = _short_zh_action_label(aname, aspec.description)
        assert not short_title.endswith("…"), f"动作标题超长被省略号截断: {aname} -> {short_title!r}"
        assert not jargon_re.search(aspec.description or ""), f"动作说明残留技术缩写: {aname} -> {aspec.description!r}"
        for pname, pschema in (aspec.json_schema().get("properties") or {}).items():
            raw_d = str(pschema.get("description") or "")
            head = re.split(r"[：:。，,\n]", raw_d)[0]
            clean = re.sub(r"[（(][^）)]*[）)]?", "", head).strip()
            assert len(clean) <= 16, f"表单字段标签将被截断: {aname}.{pname} -> {clean!r} ({len(clean)} chars)"
            assert not jargon_re.search(raw_d), f"字段说明残留技术缩写: {aname}.{pname} -> {raw_d!r}"

    assert "PII" not in (inspect.getdoc(dom.PublicBatchTracePortal.query_batch_trace) or "")
    assert "PII" not in (inspect.getdoc(dom.QmInspectionLot) or "")

    lab_schema = dom.QmLabSignWorkItem.__result_model__.model_json_schema()
    assert "signer_signature" in (lab_schema.get("required") or [])
    assert "measurement_summary" in (lab_schema.get("required") or [])
    assert _find_quick_approval_bool_key(lab_schema) is None

    insp_schema = dom.QmInspectionWorkItem.__result_model__.model_json_schema()
    assert _find_quick_approval_bool_key(insp_schema) is None


def test_r1_p1_5_invariant_blocks_exempt_lot_lab_signed_tampering() -> None:
    """P1-5 业务红线棘轮：免外部实验室复检的检验批严禁将 lab_report_signed 置为 True，强行篡改须被红线拦截。"""
    rt = OntologyRuntime(dom.erp_pp_qm, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        comp = rt.osdk(Actor(actor_id="test:comp", role="ComplianceQualityRole", rls_tags=PLANT_RLS))
        md = rt.osdk(Actor(actor_id="test:md", role="MasterDataAdminRole", rls_tags=PLANT_RLS))
        planner = rt.osdk(Actor(actor_id="test:plan", role="PlannerRole", rls_tags=PLANT_RLS))
        shop = rt.osdk(Actor(actor_id="test:shop", role="ShopfloorSupervisorRole", rls_tags=PLANT_RLS))
        pub = rt.osdk(Actor(actor_id="public:check", role="__public__"))

        pol_id = comp.services.invoke(dom.PpQmService, "create_policy").return_value["policy_id"]
        rm_id = md.services.invoke(
            dom.PpQmService,
            "create_material",
            material_code="RM-EX-01",
            material_name="标准钢件",
            material_type="MAT_RAW",
            standard_unit_cost=Decimal("50.00"),
            on_hand_qty=Decimal("100.00"),
        ).return_value["material_id"]
        fg_id = md.services.invoke(
            dom.PpQmService,
            "create_material",
            material_code="FG-EX-01",
            material_name="标准装配体",
            material_type="MAT_FINISHED",
            standard_unit_cost=Decimal("150.00"),
        ).return_value["material_id"]
        bom_id = md.services.invoke(
            dom.PpQmService, "create_bom", bom_code="BOM-EX-01", parent_material_id=fg_id
        ).return_value["bom_id"]
        md.services.invoke(
            dom.PpQmService, "add_bom_line", bom_id=bom_id, component_material_id=rm_id, qty_per_base=Decimal("1.00")
        )
        md.services.invoke(dom.PpQmService, "activate_bom", bom_id=bom_id)
        plo_id = planner.services.invoke(
            dom.PpQmService,
            "run_mrp_net_requirement",
            material_id=fg_id,
            bom_id=bom_id,
            policy_id=pol_id,
            demand_source="SO-EX-01",
            gross_requirement_qty=Decimal("5.00"),
        ).return_value["planned_order_id"]
        mo_id = planner.services.invoke(
            dom.PpQmService, "convert_planned_to_production_order", planned_order_id=plo_id, batch_no="LOT-EXEMPT-01"
        ).return_value["order_id"]
        rsv_id = planner.services.invoke(dom.PpQmService, "release_production_order", order_id=mo_id).return_value["reservation_ids"][0]
        shop.services.invoke(dom.PpQmService, "issue_material", order_id=mo_id, reservation_id=rsv_id, qty=Decimal("5.00"))
        shop.services.invoke(
            dom.PpQmService,
            "report_operation",
            order_id=mo_id,
            reported_qty=Decimal("5.00"),
            labor_hours=Decimal("5.00"),
            labor_cost=Decimal("300.00"),
            overhead_cost=Decimal("200.00"),
        )
        comp_res = shop.services.invoke(
            dom.PpQmService,
            "complete_production_order",
            order_id=mo_id,
            completed_qty=Decimal("5.00"),
            device_calibrated_until=datetime.now(timezone.utc) + timedelta(days=90),
            requires_lab_report=False,
        ).return_value
        assert comp_res["lab_report_status"] == "LOT_LAB_EXEMPT"

        lot = comp.objects(dom.QmInspectionLot).get(comp_res["lot_id"])
        assert lot is not None and lot.requires_lab_report is False and lot.lab_report_signed is False

        trace = pub.services.invoke(dom.PublicBatchTracePortal, "query_batch_trace", batch_no="LOT-EXEMPT-01")
        assert trace["实验室检测状态"] == "免外部实验室复检"

        # Direct invariant verification: tampering lab_report_signed=True on an exempt lot MUST raise InvariantError!
        class _FakeCtx:
            def __init__(self, obj: Any) -> None:
                self._obj = obj

            def query(self, cls: Any, **kw: Any) -> list[Any]:
                return [self._obj] if cls is dom.QmInspectionLot else []

        tampered = dom.QmInspectionLot(
            id="QLOT-TAMPER",
            order_id=mo_id,
            material_id=fg_id,
            policy_id=pol_id,
            batch_no="LOT-TAMPER",
            lot_qty=Decimal("5.00"),
            requires_lab_report=False,
            lab_report_status="LOT_LAB_EXEMPT",
            lab_report_signed=True,
        )
        with pytest.raises(InvariantError) as exc_tamp:
            dom.inv_inspection_lot_conservation(_FakeCtx(tampered))  # type: ignore[arg-type]
        assert exc_tamp.value.code == "LAB_STATUS_EXEMPT_MISMATCH"
    finally:
        rt.close()
