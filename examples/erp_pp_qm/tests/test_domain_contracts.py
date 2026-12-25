"""ERP PP/QM 纯 PIM 领域契约、法定红线、多层无环 BOM、质检放行、成本守恒与角色职责分离确定性回归套件。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from examples.erp_pp_qm.domain.erp_pp_qm_domain import (
    DEFAULT_PLANT_CODE,
    PpBomHeader,
    PpCostSettlement,
    PpGoodsReceipt,
    PpMaterialIssue,
    PpMaterialSpec,
    PpOperationConfirmation,
    PpProductionOrder,
    PpQmService,
    PpReservation,
    PpScrapLoss,
    PublicBatchTracePortal,
    QmComplianceAlertWorkItem,
    QmConcessionRequest,
    QmInspectionLot,
    QmInspectionWorkItem,
    QmLabOrder,
    QmLabSignWorkItem,
    erp_pp_qm,
)
from openontology import Actor
from openontology.distill.compiler import evaluate_pim_gates
from openontology.errors import (
    InvariantError,
    PermissionDeniedError,
    SideChannelViolationError,
)
from openontology.runtime.engine import OntologyRuntime
from openontology.runtime.falsifier import DifferentialFalsifier

DOMAIN_FILE = Path(__file__).resolve().parent.parent / "domain" / "erp_pp_qm_domain.py"
PLANT_RLS = {"plant_code": DEFAULT_PLANT_CODE}


def _actor(role: str, actor_id: str | None = None, *, plant: str | None = DEFAULT_PLANT_CODE) -> Actor:
    rls = {"plant_code": plant} if plant is not None else {}
    return Actor(actor_id=actor_id or f"test:{role}", role=role, rls_tags=rls)


def _setup_basic_bom_and_stock(rt: OntologyRuntime) -> dict[str, str]:
    """创建默认政策、原材料、产成品及已激活单层 BOM。"""
    comp = rt.osdk(_actor("ComplianceQualityRole"))
    md = rt.osdk(_actor("MasterDataAdminRole"))
    pol_id = comp.services.invoke(PpQmService, "create_policy").return_value["policy_id"]
    rm_id = md.services.invoke(
        PpQmService,
        "create_material",
        material_code="RM-STEEL-01",
        material_name="精密合金钢坯",
        material_type="MAT_RAW",
        standard_unit_cost=Decimal("100.00"),
        on_hand_qty=Decimal("500.00"),
    ).return_value["material_id"]
    fg_id = md.services.invoke(
        PpQmService,
        "create_material",
        material_code="FG-PUMP-100",
        material_name="高压柱塞泵总成",
        material_type="MAT_FINISHED",
        standard_unit_cost=Decimal("300.00"),
        on_hand_qty=Decimal("0.00"),
    ).return_value["material_id"]
    bom_id = md.services.invoke(
        PpQmService,
        "create_bom",
        bom_code="BOM-PUMP-100",
        parent_material_id=fg_id,
        version="V1.0",
        base_qty=Decimal("1.00"),
        std_labor_cost_per_unit=Decimal("60.00"),
        std_overhead_cost_per_unit=Decimal("40.00"),
    ).return_value["bom_id"]
    md.services.invoke(
        PpQmService,
        "add_bom_line",
        bom_id=bom_id,
        component_material_id=rm_id,
        qty_per_base=Decimal("2.00"),
        scrap_rate=Decimal("0.10"),
        is_critical_component=True,
    )
    md.services.invoke(PpQmService, "activate_bom", bom_id=bom_id)
    return {"policy_id": pol_id, "rm_id": rm_id, "fg_id": fg_id, "bom_id": bom_id}


def test_pim_gates_and_anti_eav_clean() -> None:
    snap = evaluate_pim_gates(DOMAIN_FILE, strict_warnings=True, run_falsifier=True)
    assert snap.pim_gate_ok, f"PIM violations: {snap.pim_violations}"
    assert not snap.eav_violations, f"EAV violations: {snap.eav_violations}"
    assert snap.adversarial_escapes == 0
    assert snap.dirty_external_writes == 0
    assert snap.passed


def test_differential_falsifier_zero_unauthorized_escapes() -> None:
    rt = OntologyRuntime(erp_pp_qm, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        rep = DifferentialFalsifier(max_bfs_waves=2, max_bfs_steps=25).evaluate(
            rt, run_bfs_exploration=True, run_adversarial=True
        )
        assert rep.adversarial_escapes == 0
        assert rep.dirty_external_writes == 0
        assert not [ce for ce in rep.counterexamples if ce.severity == "P0"]
    finally:
        rt.close()


def test_policy_statutory_locks_and_retire() -> None:
    rt = OntologyRuntime(erp_pp_qm, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        comp = rt.osdk(_actor("ComplianceQualityRole"))
        pol_id = comp.services.invoke(PpQmService, "create_policy").return_value["policy_id"]

        with pytest.raises(InvariantError) as exc_q:
            comp.services.invoke(PpQmService, "update_policy", policy_id=pol_id, mandatory_quality_release=False)
        assert exc_q.value.code == "POLICY_QUALITY_LOCK"

        with pytest.raises(InvariantError) as exc_c:
            comp.services.invoke(PpQmService, "update_policy", policy_id=pol_id, strict_cost_conservation=False)
        assert exc_c.value.code == "POLICY_COST_LOCK"

        with pytest.raises(InvariantError) as exc_aql:
            comp.services.invoke(PpQmService, "update_policy", policy_id=pol_id, default_aql=Decimal("2.50"))
        assert exc_aql.value.code == "POLICY_AQL_INVALID"

        with pytest.raises(InvariantError) as exc_g:
            comp.services.invoke(PpQmService, "update_policy", policy_id=pol_id, calibration_grace_days=45)
        assert exc_g.value.code == "POLICY_CALIBRATION_GRACE_INVALID"

        comp.services.invoke(PpQmService, "retire_policy", policy_id=pol_id)
        with pytest.raises(InvariantError) as exc_ret:
            comp.services.invoke(PpQmService, "update_policy", policy_id=pol_id, default_aql=Decimal("0.40"))
        assert exc_ret.value.code == "POLICY_RETIRED"
    finally:
        rt.close()


def test_multilevel_bom_cycle_detection_mrp_blocked_stock_and_plant_rls() -> None:
    rt = OntologyRuntime(erp_pp_qm, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        comp = rt.osdk(_actor("ComplianceQualityRole"))
        md = rt.osdk(_actor("MasterDataAdminRole"))
        planner = rt.osdk(_actor("PlannerRole"))
        outsider = rt.osdk(_actor("MasterDataAdminRole", actor_id="outsider:plant2", plant="华南精密制造二厂"))

        pol_id = comp.services.invoke(PpQmService, "create_policy").return_value["policy_id"]
        mat_a = md.services.invoke(
            PpQmService, "create_material", material_code="FG-A-100", material_name="成品A", material_type="MAT_FINISHED",
            on_hand_qty=Decimal("100.00"), quality_blocked_qty=Decimal("40.00"),
        ).return_value["material_id"]
        mat_b = md.services.invoke(
            PpQmService, "create_material", material_code="SA-B-200", material_name="半成品B", material_type="MAT_SEMI",
            on_hand_qty=Decimal("100.00"), quality_blocked_qty=Decimal("50.00"),
        ).return_value["material_id"]
        mat_c = md.services.invoke(
            PpQmService, "create_material", material_code="SA-C-300", material_name="半成品C", material_type="MAT_SEMI",
            on_hand_qty=Decimal("80.00"),
        ).return_value["material_id"]

        # Finished goods cannot bypass quality release via raw stock replenishment
        with pytest.raises(InvariantError) as exc_fg_rep:
            md.services.invoke(PpQmService, "replenish_raw_stock", material_id=mat_a, add_qty=Decimal("10.00"))
        assert exc_fg_rep.value.code == "FINISHED_DIRECT_STOCK_FORBIDDEN"

        # A -> B (activated), B -> C (activated)
        bom_a = md.services.invoke(PpQmService, "create_bom", bom_code="BOM-A", parent_material_id=mat_a).return_value["bom_id"]
        # Direct self-loop A -> A blocked immediately
        with pytest.raises(InvariantError) as exc_self:
            md.services.invoke(PpQmService, "add_bom_line", bom_id=bom_a, component_material_id=mat_a, qty_per_base=Decimal("1.00"))
        assert exc_self.value.code == "BOM_CYCLE_DETECTED"
        md.services.invoke(PpQmService, "add_bom_line", bom_id=bom_a, component_material_id=mat_b, qty_per_base=Decimal("1.00"))
        md.services.invoke(PpQmService, "activate_bom", bom_id=bom_a)

        bom_b = md.services.invoke(PpQmService, "create_bom", bom_code="BOM-B", parent_material_id=mat_b).return_value["bom_id"]
        md.services.invoke(PpQmService, "add_bom_line", bom_id=bom_b, component_material_id=mat_c, qty_per_base=Decimal("1.00"))
        md.services.invoke(PpQmService, "activate_bom", bom_id=bom_b)

        # Multi-level 3-hop cycle C -> A MUST be blocked at activate_bom!
        bom_c = md.services.invoke(PpQmService, "create_bom", bom_code="BOM-C", parent_material_id=mat_c).return_value["bom_id"]
        md.services.invoke(PpQmService, "add_bom_line", bom_id=bom_c, component_material_id=mat_a, qty_per_base=Decimal("1.00"))
        with pytest.raises(InvariantError) as exc_cycle:
            md.services.invoke(PpQmService, "activate_bom", bom_id=bom_c)
        assert exc_cycle.value.code == "BOM_CYCLE_DETECTED"

        # Plant RLS isolation: outsider plant sees 0 BOM headers
        assert len(md.objects(PpBomHeader).all()) == 3
        assert outsider.objects(PpBomHeader).all() == []

        # MRP net requirement excludes quality_blocked_qty (100 - 40 = 60 available; gross 130 => net 70)
        mrp = planner.services.invoke(
            PpQmService,
            "run_mrp_net_requirement",
            material_id=mat_a,
            bom_id=bom_a,
            policy_id=pol_id,
            demand_source="SO-2026-9001",
            gross_requirement_qty=Decimal("130.00"),
        ).return_value
        assert mrp["available_base_qty"] == "60.00"
        assert mrp["net_requirement_qty"] == "70.00"

        # Converting to order (qty 70) & releasing needs 70 of SA-B, but SA-B only has 50 non-blocked (100 - 50) -> BLOCKED!
        mo_id = planner.services.invoke(
            PpQmService,
            "convert_planned_to_production_order",
            planned_order_id=mrp["planned_order_id"],
            batch_no="LOT-BLK-001",
        ).return_value["order_id"]
        with pytest.raises(InvariantError) as exc_blk:
            planner.services.invoke(PpQmService, "release_production_order", order_id=mo_id)
        assert exc_blk.value.code == "INSUFFICIENT_AVAILABLE_INVENTORY"
        assert planner.objects(PpMaterialSpec).get(mat_b).reserved_qty == Decimal("0.00")
    finally:
        rt.close()


def test_full_lifecycle_wip_carry_forward_quality_gate_cost_conservation_and_public_trace() -> None:
    rt = OntologyRuntime(erp_pp_qm, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        ids = _setup_basic_bom_and_stock(rt)
        planner = rt.osdk(_actor("PlannerRole"))
        shop = rt.osdk(_actor("ShopfloorSupervisorRole"))
        qc_coord = rt.osdk(_actor("QualityCoordinatorRole"))
        wh = rt.osdk(_actor("WarehouseSupervisorRole"))
        cost = rt.osdk(_actor("CostAccountantRole"))
        comp = rt.osdk(_actor("ComplianceQualityRole"))
        insp_lin = rt.osdk(Actor(actor_id="organ:inspector_lin", role="IndependentInspectorTerminal", rls_tags=PLANT_RLS))
        insp_xu = rt.osdk(Actor(actor_id="organ:inspector_xu", role="IndependentInspectorTerminal", rls_tags=PLANT_RLS))
        pub = rt.osdk(Actor(actor_id="public:auditor", role="__public__"))

        # 1) MRP -> Convert -> Release (100 pumps => 220 steel reserved incl. 10% scrap allowance)
        plo_id = planner.services.invoke(
            PpQmService,
            "run_mrp_net_requirement",
            material_id=ids["fg_id"],
            bom_id=ids["bom_id"],
            policy_id=ids["policy_id"],
            demand_source="SO-2026-8801",
            gross_requirement_qty=Decimal("100.00"),
        ).return_value["planned_order_id"]
        mo_id = planner.services.invoke(
            PpQmService,
            "convert_planned_to_production_order",
            planned_order_id=plo_id,
            batch_no="LOT-202612-001",
            accounting_period="2026-12",
        ).return_value["order_id"]
        rel_res = planner.services.invoke(PpQmService, "release_production_order", order_id=mo_id).return_value
        rsv_id = rel_res["reservation_ids"][0]
        assert planner.objects(PpMaterialSpec).get(ids["rm_id"]).reserved_qty == Decimal("220.00")

        # 2) Issue 200 steel (leaving 20 unused!) + month-1 operation + cross-month WIP carry-forward + month-2 op
        shop.services.invoke(PpQmService, "issue_material", order_id=mo_id, reservation_id=rsv_id, qty=Decimal("200.00"))
        shop.services.invoke(
            PpQmService,
            "report_operation",
            order_id=mo_id,
            operation_seq=10,
            reported_qty=Decimal("60.00"),
            labor_hours=Decimal("100.00"),
            labor_cost=Decimal("4000.00"),
            overhead_cost=Decimal("2500.00"),
            accounting_period="2026-12",
        )
        wip_res = shop.services.invoke(
            PpQmService, "carry_forward_wip", order_id=mo_id, next_accounting_period="2027-01"
        ).return_value
        assert wip_res["wip_carried_amount"] == "26500.00"
        assert wip_res["accounting_period"] == "2027-01"

        shop.services.invoke(
            PpQmService,
            "report_operation",
            order_id=mo_id,
            operation_seq=20,
            reported_qty=Decimal("40.00"),
            labor_hours=Decimal("50.00"),
            labor_cost=Decimal("2000.00"),
            overhead_cost=Decimal("1500.00"),
            accounting_period="2027-01",
        )

        # Fresh order cannot cheat via finish_reopened_cost_adjustment
        with pytest.raises(InvariantError) as exc_skip:
            shop.services.invoke(PpQmService, "finish_reopened_cost_adjustment", order_id=mo_id)
        assert exc_skip.value.code == "QUALITY_INSPECTION_CANNOT_SKIP"

        # 3) Complete order -> locks GB/T 2828.1 sampling on QmInspectionLot
        comp_res = shop.services.invoke(
            PpQmService,
            "complete_production_order",
            order_id=mo_id,
            completed_qty=Decimal("100.00"),
            device_calibrated_until=datetime.now(timezone.utc) + timedelta(days=90),
        ).return_value
        lot_id = comp_res["lot_id"]
        assert comp_res["locked_sample_size"] == 20
        assert comp_res["locked_ac"] == 1 and comp_res["locked_re"] == 2

        # Warehouse receipt BEFORE independent release MUST fail!
        with pytest.raises(InvariantError) as exc_unrel:
            wh.services.invoke(PpQmService, "post_finished_goods_receipt", lot_id=lot_id, qty=Decimal("100.00"))
        assert exc_unrel.value.code == "QUALITY_RELEASE_REQUIRED"

        # 4) Dispatch to organ:inspector_lin -> organ:inspector_xu CANNOT hijack!
        qiw_id = qc_coord.services.invoke(
            PpQmService, "dispatch_inspection_lot", lot_id=lot_id, inspector_actor_id="organ:inspector_lin"
        ).return_value["work_item_id"]
        with pytest.raises(PermissionDeniedError):
            insp_xu.work_items.start(qiw_id)

        insp_lin.work_items.start(qiw_id)
        insp_lin.work_items.complete(
            qiw_id,
            resolution="抽检 20 件零缺陷，全批合格放行",
            result_payload={
                "conflict_free_declared": True,
                "relation_hit": False,
                "electronic_signature": "ESIG-LIN-20261225-OK",
                "release_qty": "100.00",
                "concession_qty": "0.00",
                "scrap_qty": "0.00",
                "conclusion": "按 GB/T 2828.1 水平 II 检验合格放行",
            },
        )
        verdict_res = comp.services.invoke(PpQmService, "apply_inspection_verdict", item_id=qiw_id).return_value
        assert verdict_res["status"] == "LOT_RELEASED"
        assert verdict_res["order_status"] == "质检已判定"

        # Masked PII vault protection + anti-side-channel filter/order block
        lot_view = qc_coord.objects(QmInspectionLot).get(lot_id)
        assert lot_view.inspector_pii_vault == "***"
        with pytest.raises(SideChannelViolationError):
            qc_coord.objects(QmInspectionLot).where(inspector_pii_vault__contains="ESIG-LIN").all()
        with pytest.raises(SideChannelViolationError):
            qc_coord.objects(QmInspectionLot).order_by("inspector_pii_vault").all()

        # 5) Warehouse posts finished goods receipt (100 * 300 = 30000.00 std cost == 20000 mat + 6000 lab + 4000 ovh!)
        wh.services.invoke(PpQmService, "post_finished_goods_receipt", lot_id=lot_id, qty=Decimal("100.00"))
        assert wh.objects(PpMaterialSpec).get(ids["fg_id"]).on_hand_qty == Decimal("100.00")

        # 6) Cost settlement negative checks: imbalance / missing explanation / closed period
        with pytest.raises(InvariantError) as exc_imb:
            cost.services.invoke(
                PpQmService, "settle_order_cost", order_id=mo_id, accounting_period="2027-01",
                price_variance=Decimal("10.00"), variance_explanation="测试不平",
            )
        assert exc_imb.value.code == "COST_CONSERVATION_BROKEN"

        with pytest.raises(InvariantError) as exc_closed:
            cost.services.invoke(PpQmService, "settle_order_cost", order_id=mo_id, accounting_period="2026-01")
        assert exc_closed.value.code == "ACCOUNTING_PERIOD_CLOSED"

        # Valid 0.00 conservation settlement -> automatically releases unused 20.00 steel reservation!
        settle_res = cost.services.invoke(
            PpQmService, "settle_order_cost", order_id=mo_id, accounting_period="2027-01"
        ).return_value
        assert settle_res["total_input_cost"] == "30000.00"
        assert settle_res["finished_standard_cost"] == "30000.00"
        assert settle_res["released_reservation_qty"] == "20.00"
        rm_after = planner.objects(PpMaterialSpec).get(ids["rm_id"])
        assert rm_after.on_hand_qty == Decimal("300.00")
        assert rm_after.reserved_qty == Decimal("0.00")
        rsv_after = planner.objects(PpReservation).get(rsv_id)
        assert rsv_after.status == "RSV_CLEARED" and rsv_after.consumed_qty == Decimal("200.00") and rsv_after.released_qty == Decimal("20.00")

        # Settled order blocks retroactive material issue & operation report!
        with pytest.raises(InvariantError) as exc_retro_mi:
            shop.services.invoke(PpQmService, "issue_material", order_id=mo_id, reservation_id=rsv_id, qty=Decimal("1.00"))
        assert exc_retro_mi.value.code == "SETTLED_ORDER_ISSUE_FORBIDDEN"
        with pytest.raises(InvariantError) as exc_retro_op:
            shop.services.invoke(
                PpQmService, "report_operation", order_id=mo_id, reported_qty=Decimal("1.00"),
                labor_hours=Decimal("1.00"), labor_cost=Decimal("50.00"), overhead_cost=Decimal("50.00"),
                accounting_period="2027-01",
            )
        assert exc_retro_op.value.code == "SETTLED_ORDER_REPORT_FORBIDDEN"

        # 7) Public batch trace portal returns strictly minimized whitelist (zero costs/BOM/PII)
        trace = pub.services.invoke(PublicBatchTracePortal, "query_batch_trace", batch_no="LOT-202612-001")
        assert trace["已查到"] is True
        assert trace["放行状态"] == "全批合格放行"
        assert trace["质检官资质校验码"].startswith("CERT-")
        trace_str = str(trace)
        assert "30000" not in trace_str and "ESIG-LIN" not in trace_str and "BOM-PUMP" not in trace_str
    finally:
        rt.close()


def test_split_disposition_tiered_concessions_restricted_customer_and_scrap_isolation() -> None:
    rt = OntologyRuntime(erp_pp_qm, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        ids = _setup_basic_bom_and_stock(rt)
        planner = rt.osdk(_actor("PlannerRole"))
        shop = rt.osdk(_actor("ShopfloorSupervisorRole"))
        qc_coord = rt.osdk(_actor("QualityCoordinatorRole"))
        wh = rt.osdk(_actor("WarehouseSupervisorRole"))
        cost = rt.osdk(_actor("CostAccountantRole"))
        comp = rt.osdk(_actor("ComplianceQualityRole"))
        insp_lin = rt.osdk(Actor(actor_id="organ:inspector_lin", role="IndependentInspectorTerminal", rls_tags=PLANT_RLS))

        plo_id = planner.services.invoke(
            PpQmService, "run_mrp_net_requirement", material_id=ids["fg_id"], bom_id=ids["bom_id"],
            policy_id=ids["policy_id"], demand_source="SO-SPLIT-01", gross_requirement_qty=Decimal("100.00"),
        ).return_value["planned_order_id"]
        mo_id = planner.services.invoke(
            PpQmService, "convert_planned_to_production_order", planned_order_id=plo_id, batch_no="LOT-SPLIT-01"
        ).return_value["order_id"]
        rsv_id = planner.services.invoke(PpQmService, "release_production_order", order_id=mo_id).return_value["reservation_ids"][0]
        shop.services.invoke(PpQmService, "issue_material", order_id=mo_id, reservation_id=rsv_id, qty=Decimal("200.00"))
        shop.services.invoke(
            PpQmService, "report_operation", order_id=mo_id, reported_qty=Decimal("100.00"),
            labor_hours=Decimal("120.00"), labor_cost=Decimal("6000.00"), overhead_cost=Decimal("4000.00"),
        )
        lot_id = shop.services.invoke(
            PpQmService, "complete_production_order", order_id=mo_id, completed_qty=Decimal("100.00"),
            device_calibrated_until=datetime.now(timezone.utc) + timedelta(days=60),
        ).return_value["lot_id"]

        qiw_id = qc_coord.services.invoke(
            PpQmService, "dispatch_inspection_lot", lot_id=lot_id, inspector_actor_id="organ:inspector_lin"
        ).return_value["work_item_id"]
        insp_lin.work_items.start(qiw_id)
        insp_lin.work_items.complete(
            qiw_id,
            resolution="拆分判定：70放行、20特采、10报废",
            result_payload={
                "conflict_free_declared": True,
                "relation_hit": False,
                "electronic_signature": "ESIG-LIN-SPLIT",
                "release_qty": "70.00",
                "concession_qty": "20.00",
                "scrap_qty": "10.00",
                "conclusion": "表面微划痕20件申请让步特采，尺寸超差10件拒收报废",
            },
        )
        res_v = comp.services.invoke(PpQmService, "apply_inspection_verdict", item_id=qiw_id).return_value
        assert res_v["status"] == "LOT_CONCESSION_PENDING"

        # Under-reporting batch_std_cost=0 blocked!
        with pytest.raises(InvariantError) as exc_under:
            qc_coord.services.invoke(
                PpQmService, "create_concession_request", lot_id=lot_id,
                batch_std_cost=Decimal("0.00"), rework_sorting_cost=Decimal("800.00"),
                characteristic_class="CHAR_GENERAL", restriction_customer="上海航发有限公司", restriction_scope="限备件测试用",
            )
        assert exc_under.value.code == "CONCESSION_COST_UNDERREPORTED"

        # TIER2_JOINT (total = 6000 + 1000 + 500 = 7500 > 5000) requires Cost + Planner countersign!
        cnc_res = qc_coord.services.invoke(
            PpQmService, "create_concession_request", lot_id=lot_id,
            batch_std_cost=Decimal("6000.00"), rework_sorting_cost=Decimal("1000.00"), downgrade_loss=Decimal("500.00"),
            characteristic_class="CHAR_GENERAL", restriction_customer="上海航发有限公司", restriction_scope="限非关键备件使用，90天内有效",
        ).return_value
        assert cnc_res["required_tier"] == "TIER2_JOINT"
        cnc_id = cnc_res["concession_id"]

        with pytest.raises(InvariantError) as exc_joint:
            comp.services.invoke(PpQmService, "approve_concession_qa", concession_id=cnc_id)
        assert exc_joint.value.code == "CONCESSION_JOINT_SIGN_REQUIRED"

        cost.services.invoke(PpQmService, "approve_concession_cost", concession_id=cnc_id)
        planner.services.invoke(PpQmService, "approve_concession_planner", concession_id=cnc_id)
        comp.services.invoke(PpQmService, "approve_concession_qa", concession_id=cnc_id)
        assert comp.objects(QmInspectionLot).get(lot_id).status == "LOT_PARTIAL_RELEASED"

        # Concession receipt to non-permitted customer BLOCKED!
        with pytest.raises(InvariantError) as exc_cust:
            wh.services.invoke(
                PpQmService, "post_finished_goods_receipt", lot_id=lot_id, qty=Decimal("20.00"),
                receipt_type="RECEIPT_CONCESSION", target_customer="未授权第三方客户",
            )
        assert exc_cust.value.code == "CONCESSION_CUSTOMER_RESTRICTED"

        # Over-qty receipt BLOCKED!
        with pytest.raises(InvariantError) as exc_over_rel:
            wh.services.invoke(
                PpQmService, "post_finished_goods_receipt", lot_id=lot_id, qty=Decimal("71.00"), receipt_type="RECEIPT_RELEASED"
            )
        assert exc_over_rel.value.code == "RECEIPT_EXCEEDS_RELEASED_QTY"

        # Valid receipts (70 released + 20 concession) + scrap quarantine (10 units -> 3000 scrap loss)
        wh.services.invoke(PpQmService, "post_finished_goods_receipt", lot_id=lot_id, qty=Decimal("70.00"), receipt_type="RECEIPT_RELEASED")
        wh.services.invoke(
            PpQmService, "post_finished_goods_receipt", lot_id=lot_id, qty=Decimal("20.00"),
            receipt_type="RECEIPT_CONCESSION", target_customer="上海航发有限公司",
        )
        # Settling before scrap quarantine MUST fail!
        with pytest.raises(InvariantError) as exc_unq:
            cost.services.invoke(PpQmService, "settle_order_cost", order_id=mo_id)
        assert exc_unq.value.code == "UNQUARANTINED_SCRAP_PENDING"

        wh.services.invoke(
            PpQmService, "quarantine_scrap_stock", lot_id=lot_id,
            scrap_qty=Decimal("10.00"), scrap_loss_amount=Decimal("3000.00"),
        )
        # Good stock = 90 (scrap 10 NEVER enters good stock!)
        assert wh.objects(PpMaterialSpec).get(ids["fg_id"]).on_hand_qty == Decimal("90.00")

        # 30000 input == 27000 fg std cost + 3000 scrap loss + 0 variance => 0.00 conservation!
        settle = cost.services.invoke(PpQmService, "settle_order_cost", order_id=mo_id).return_value
        assert settle["finished_standard_cost"] == "27000.00"
        assert settle["scrap_loss_cost"] == "3000.00"
        assert settle["status"] == "MO_SETTLED"
    finally:
        rt.close()


def test_timeout_48h_lab_96h_escalation_calibration_grace_and_tier3_cc_concession() -> None:
    rt = OntologyRuntime(erp_pp_qm, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        ids = _setup_basic_bom_and_stock(rt)
        planner = rt.osdk(_actor("PlannerRole"))
        shop = rt.osdk(_actor("ShopfloorSupervisorRole"))
        qc_coord = rt.osdk(_actor("QualityCoordinatorRole"))
        comp = rt.osdk(_actor("ComplianceQualityRole"))
        insp_lin = rt.osdk(Actor(actor_id="organ:inspector_lin", role="IndependentInspectorTerminal", rls_tags=PLANT_RLS))
        insp_xu = rt.osdk(Actor(actor_id="organ:inspector_xu", role="IndependentInspectorTerminal", rls_tags=PLANT_RLS))
        lab_song = rt.osdk(Actor(actor_id="organ:lab_song", role="LabSignerTerminal", rls_tags=PLANT_RLS))
        lab_he = rt.osdk(Actor(actor_id="organ:lab_he", role="LabSignerTerminal", rls_tags=PLANT_RLS))

        plo_id = planner.services.invoke(
            PpQmService, "run_mrp_net_requirement", material_id=ids["fg_id"], bom_id=ids["bom_id"],
            policy_id=ids["policy_id"], demand_source="SO-LAB-01", gross_requirement_qty=Decimal("10.00"),
        ).return_value["planned_order_id"]
        mo_id = planner.services.invoke(
            PpQmService, "convert_planned_to_production_order", planned_order_id=plo_id, batch_no="LOT-LAB-01"
        ).return_value["order_id"]
        rsv_id = planner.services.invoke(PpQmService, "release_production_order", order_id=mo_id).return_value["reservation_ids"][0]
        shop.services.invoke(PpQmService, "issue_material", order_id=mo_id, reservation_id=rsv_id, qty=Decimal("20.00"))
        shop.services.invoke(
            PpQmService, "report_operation", order_id=mo_id, reported_qty=Decimal("10.00"),
            labor_hours=Decimal("10.00"), labor_cost=Decimal("600.00"), overhead_cost=Decimal("400.00"),
        )
        # Device calibration expired 10 days ago (inside 30d grace period, but NO grace reviewer cert yet!)
        lot_id = shop.services.invoke(
            PpQmService, "complete_production_order", order_id=mo_id, completed_qty=Decimal("10.00"),
            device_calibrated_until=rt.clock.now - timedelta(days=10),
            requires_lab_report=True,
        ).return_value["lot_id"]

        # Create lab order -> resend -> early 96h cancel blocked -> advance 97h -> escalate & cancel
        lab1 = qc_coord.services.invoke(
            PpQmService, "create_lab_order", lot_id=lot_id, lab_signer_actor_id="organ:lab_song"
        ).return_value
        qc_coord.services.invoke(PpQmService, "resend_lab_order", lab_order_id=lab1["lab_order_id"])
        with pytest.raises(InvariantError) as exc_early_lab:
            comp.services.invoke(PpQmService, "escalate_and_cancel_lab_order", lab_order_id=lab1["lab_order_id"])
        assert exc_early_lab.value.code == "LAB_ESCALATION_TOO_EARLY"

        rt.clock.advance(timedelta(hours=97))
        esc_res = comp.services.invoke(PpQmService, "escalate_and_cancel_lab_order", lab_order_id=lab1["lab_order_id"]).return_value
        assert esc_res["status"] == "LAB_CANCELLED"
        assert comp.objects(QmLabSignWorkItem).get(lab1["work_item_id"]).status == "REJECTED"
        comp.services.invoke(PpQmService, "close_compliance_alert", item_id=esc_res["alert_work_item_id"])

        # Replacement lab order -> personal isolation check -> lab_song signs passed
        lab2 = qc_coord.services.invoke(
            PpQmService, "create_lab_order", lot_id=lot_id, lab_name="上海机电第三方检测院", lab_signer_actor_id="organ:lab_song"
        ).return_value
        with pytest.raises(PermissionDeniedError):
            lab_he.work_items.start(lab2["work_item_id"])
        lab_song.work_items.start(lab2["work_item_id"])
        lab_song.work_items.complete(
            lab2["work_item_id"],
            resolution="实验室检测全部合格",
            result_payload={"passed": True, "signer_signature": "LAB-SONG-SIG-01", "measurement_summary": "耐压及金相均合格"},
        )
        lab_apply = comp.services.invoke(PpQmService, "apply_lab_report_receipt", item_id=lab2["work_item_id"]).return_value
        assert lab_apply["lab_report_signed"] is True

        # Dispatch inspector -> early 48h reassign blocked -> advance 49h -> reassign to backup organ:inspector_xu
        qiw1 = qc_coord.services.invoke(
            PpQmService, "dispatch_inspection_lot", lot_id=lot_id, inspector_actor_id="organ:inspector_lin"
        ).return_value["work_item_id"]
        with pytest.raises(InvariantError) as exc_sla:
            qc_coord.services.invoke(
                PpQmService, "reassign_timeout_inspector", lot_id=lot_id, backup_inspector_actor_id="organ:inspector_xu"
            )
        assert exc_sla.value.code == "INSPECTOR_SLA_NOT_EXPIRED"

        rt.clock.advance(timedelta(hours=49))
        re_res = qc_coord.services.invoke(
            PpQmService, "reassign_timeout_inspector", lot_id=lot_id, backup_inspector_actor_id="organ:inspector_xu"
        ).return_value
        assert comp.objects(QmInspectionWorkItem).get(qiw1).status == "REJECTED"
        qiw2 = re_res["new_work_item_id"]

        # Missing calibration grace reviewer cert freezes lot into DISPUTED!
        insp_xu.work_items.start(qiw2)
        insp_xu.work_items.complete(
            qiw2,
            resolution="抽检合格拟放行",
            result_payload={
                "conflict_free_declared": True,
                "relation_hit": False,
                "electronic_signature": "ESIG-XU-01",
                "release_qty": "10.00",
                "concession_qty": "0.00",
                "scrap_qty": "0.00",
            },
        )
        disp_res = comp.services.invoke(PpQmService, "apply_inspection_verdict", item_id=qiw2).return_value
        assert disp_res["status"] == "LOT_DISPUTED"
        assert "宽限期" in disp_res["dispute_reason"]
        comp.services.invoke(PpQmService, "close_compliance_alert", item_id=disp_res["alert_work_item_id"])

        # Compliance resolves disputed lot supplying certified grace reviewer cert & re-dispatches to organ:inspector_lin
        qiw3 = comp.services.invoke(
            PpQmService, "resolve_disputed_lot", lot_id=lot_id,
            new_inspector_actor_id="organ:inspector_lin", grace_reviewer_cert_no="CERT-CAL-REV-2026",
        ).return_value["work_item_id"]
        insp_lin.work_items.start(qiw3)
        insp_lin.work_items.complete(
            qiw3,
            resolution="申请关键特性让步特采",
            result_payload={
                "conflict_free_declared": True,
                "relation_hit": False,
                "electronic_signature": "ESIG-LIN-CC",
                "release_qty": "0.00",
                "concession_qty": "10.00",
                "scrap_qty": "0.00",
            },
        )
        v3 = comp.services.invoke(PpQmService, "apply_inspection_verdict", item_id=qiw3).return_value
        assert v3["status"] == "LOT_CONCESSION_PENDING"

        # CC critical characteristic triggers TIER3_EXTERNAL even when total_impact <= 5000!
        cnc = qc_coord.services.invoke(
            PpQmService, "create_concession_request", lot_id=lot_id,
            batch_std_cost=Decimal("2000.00"), characteristic_class="CHAR_CC",
            restriction_customer="中航动力集团", restriction_scope="限试车台架使用",
        ).return_value
        assert cnc["required_tier"] == "TIER3_EXTERNAL"
        with pytest.raises(InvariantError) as exc_t3:
            comp.services.invoke(PpQmService, "approve_concession_qa", concession_id=cnc["concession_id"])
        assert exc_t3.value.code == "CONCESSION_EXTERNAL_PERMIT_REQUIRED"

        # Rejecting concession converts concession qty to scrap -> lot becomes irreversible LOT_REJECTED
        rej = comp.services.invoke(PpQmService, "reject_concession", concession_id=cnc["concession_id"]).return_value
        assert rej["lot_status"] == "全批拒收报废"
        lot_final = comp.objects(QmInspectionLot).get(lot_id)
        assert lot_final.status == "LOT_REJECTED"
        assert lot_final.scrap_qty == Decimal("10.00") and lot_final.concession_qty == Decimal("0.00")
    finally:
        rt.close()


def test_reopen_3party_countersign_red_reversal_closed_immutability_and_strict_sod() -> None:
    rt = OntologyRuntime(erp_pp_qm, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        ids = _setup_basic_bom_and_stock(rt)
        planner = rt.osdk(_actor("PlannerRole"))
        shop = rt.osdk(_actor("ShopfloorSupervisorRole"))
        qc_coord = rt.osdk(_actor("QualityCoordinatorRole"))
        wh = rt.osdk(_actor("WarehouseSupervisorRole"))
        cost = rt.osdk(_actor("CostAccountantRole"))
        comp = rt.osdk(_actor("ComplianceQualityRole"))
        insp_lin = rt.osdk(Actor(actor_id="organ:inspector_lin", role="IndependentInspectorTerminal", rls_tags=PLANT_RLS))

        # Strict 2nd-line Compliance SoD: ComplianceQualityRole CANNOT perform frontline planning/shopfloor/warehouse/cost ops
        for forbidden_op in (
            "create_material",
            "create_bom",
            "run_mrp_net_requirement",
            "release_production_order",
            "issue_material",
            "report_operation",
            "complete_production_order",
            "post_finished_goods_receipt",
            "settle_order_cost",
        ):
            with pytest.raises(PermissionDeniedError):
                comp.services.invoke(PpQmService, forbidden_op)

        # QualityCoordinatorRole has ZERO release or receipt power
        for forbidden_qc in ("apply_inspection_verdict", "approve_concession_qa", "post_finished_goods_receipt"):
            with pytest.raises(PermissionDeniedError):
                qc_coord.services.invoke(PpQmService, forbidden_qc)

        # Drive order to SETTLED
        plo_id = planner.services.invoke(
            PpQmService, "run_mrp_net_requirement", material_id=ids["fg_id"], bom_id=ids["bom_id"],
            policy_id=ids["policy_id"], demand_source="SO-REOPEN-01", gross_requirement_qty=Decimal("10.00"),
        ).return_value["planned_order_id"]
        mo_id = planner.services.invoke(
            PpQmService, "convert_planned_to_production_order", planned_order_id=plo_id, batch_no="LOT-REOPEN-01"
        ).return_value["order_id"]
        rsv_id = planner.services.invoke(PpQmService, "release_production_order", order_id=mo_id).return_value["reservation_ids"][0]
        shop.services.invoke(PpQmService, "issue_material", order_id=mo_id, reservation_id=rsv_id, qty=Decimal("20.00"))
        shop.services.invoke(
            PpQmService, "report_operation", order_id=mo_id, reported_qty=Decimal("10.00"),
            labor_hours=Decimal("10.00"), labor_cost=Decimal("600.00"), overhead_cost=Decimal("400.00"),
        )
        lot_id = shop.services.invoke(
            PpQmService, "complete_production_order", order_id=mo_id, completed_qty=Decimal("10.00"),
            device_calibrated_until=datetime.now(timezone.utc) + timedelta(days=90),
        ).return_value["lot_id"]
        qiw_id = qc_coord.services.invoke(
            PpQmService, "dispatch_inspection_lot", lot_id=lot_id, inspector_actor_id="organ:inspector_lin"
        ).return_value["work_item_id"]
        insp_lin.work_items.start(qiw_id)
        insp_lin.work_items.complete(
            qiw_id,
            resolution="合格放行",
            result_payload={
                "conflict_free_declared": True,
                "relation_hit": False,
                "electronic_signature": "ESIG-LIN-R",
                "release_qty": "10.00",
                "concession_qty": "0.00",
                "scrap_qty": "0.00",
            },
        )
        comp.services.invoke(PpQmService, "apply_inspection_verdict", item_id=qiw_id)
        wh.services.invoke(PpQmService, "post_finished_goods_receipt", lot_id=lot_id, qty=Decimal("10.00"))
        cost.services.invoke(PpQmService, "settle_order_cost", order_id=mo_id)

        # Request reopen -> red reversal blocked until all 3 roles countersign!
        reopen_req = shop.services.invoke(PpQmService, "request_order_reopen", order_id=mo_id, reason="补录漏报热处理工时 200 元").return_value
        with pytest.raises(InvariantError) as exc_cs:
            cost.services.invoke(PpQmService, "execute_red_reversal_and_reopen", order_id=mo_id)
        assert exc_cs.value.code == "REOPEN_COUNTERSIGN_INCOMPLETE"

        planner.services.invoke(PpQmService, "countersign_order_reopen", order_id=mo_id)
        cost.services.invoke(PpQmService, "countersign_order_reopen", order_id=mo_id)
        rev = cost.services.invoke(PpQmService, "execute_red_reversal_and_reopen", order_id=mo_id).return_value
        assert rev["order_status"] == "车间生产中"
        assert rev["reversal_amount"] == "3000.00"
        comp.services.invoke(PpQmService, "close_compliance_alert", item_id=reopen_req["alert_work_item_id"])

        # Post supplemental labor 200.00 -> finish adjustment -> re-settle with efficiency_variance=200.00 & explanation -> CLOSE!
        shop.services.invoke(
            PpQmService, "report_operation", order_id=mo_id, operation_seq=30,
            reported_qty=Decimal("0.00"), labor_hours=Decimal("2.00"),
            labor_cost=Decimal("150.00"), overhead_cost=Decimal("50.00"),
        )
        shop.services.invoke(PpQmService, "finish_reopened_cost_adjustment", order_id=mo_id)
        # Missing explanation with non-zero variance blocked!
        with pytest.raises(InvariantError) as exc_exp:
            cost.services.invoke(
                PpQmService, "settle_order_cost", order_id=mo_id, efficiency_variance=Decimal("200.00"),
            )
        assert exc_exp.value.code == "VARIANCE_EXPLANATION_REQUIRED"
        cost.services.invoke(
            PpQmService, "settle_order_cost", order_id=mo_id,
            efficiency_variance=Decimal("200.00"), variance_explanation="补录热处理工序超时人工及制费差异 200 元",
        )
        cost.services.invoke(PpQmService, "close_production_order", order_id=mo_id)
        assert cost.objects(PpProductionOrder).get(mo_id).status == "MO_CLOSED"

        # CLOSED order is permanently immutable!
        with pytest.raises(InvariantError) as exc_imm:
            shop.services.invoke(PpQmService, "request_order_reopen", order_id=mo_id, reason="试图重开已关单工单")
        assert exc_imm.value.code == "CLOSED_ORDER_IMMUTABLE"
    finally:
        rt.close()
