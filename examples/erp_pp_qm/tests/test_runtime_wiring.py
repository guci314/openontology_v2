"""ERP PP/QM 运行态接线、Post-Commit 实名回执中继、双世界对账与持久化 X 光回归测试。"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from examples.erp_pp_qm.domain import erp_pp_qm_domain as dom
from examples.erp_pp_qm.runtime import (
    build_gateway,
    build_reconciliation_probe,
    build_runtime,
)
from openontology import Actor
from openontology.errors import NotFoundError, PermissionDeniedError
from openontology.runtime.falsifier import DifferentialFalsifier

PLANT_RLS = {"plant_code": dom.DEFAULT_PLANT_CODE}


def _actor(role: str) -> Actor:
    return Actor(actor_id=f"test:{role}", role=role, rls_tags=PLANT_RLS)


def test_runtime_wiring_outbox_push_relays_and_persisted_reconciliation(tmp_path: Path) -> None:
    db_file = tmp_path / "brain.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        md = rt.osdk(_actor("MasterDataAdminRole"))
        planner = rt.osdk(_actor("PlannerRole"))
        shop = rt.osdk(_actor("ShopfloorSupervisorRole"))
        qc_coord = rt.osdk(_actor("QualityCoordinatorRole"))
        wh = rt.osdk(_actor("WarehouseSupervisorRole"))
        cost = rt.osdk(_actor("CostAccountantRole"))
        comp = rt.osdk(_actor("ComplianceQualityRole"))
        insp_lin = rt.osdk(Actor(actor_id="organ:inspector_lin", role="IndependentInspectorTerminal", rls_tags=PLANT_RLS))
        lab_song = rt.osdk(Actor(actor_id="organ:lab_song", role="LabSignerTerminal", rls_tags=PLANT_RLS))

        # 1) Master data + active multi-level BOM
        pol_id = comp.services.invoke(dom.PpQmService, "create_policy").return_value["policy_id"]
        rm_id = md.services.invoke(
            dom.PpQmService,
            "create_material",
            material_code="RM-ALLOY-01",
            material_name="航天级钛合金棒材",
            material_type="MAT_RAW",
            standard_unit_cost=Decimal("200.00"),
            on_hand_qty=Decimal("1000.00"),
        ).return_value["material_id"]
        fg_id = md.services.invoke(
            dom.PpQmService,
            "create_material",
            material_code="FG-VALVE-900",
            material_name="超高压伺服液压阀",
            material_type="MAT_FINISHED",
            standard_unit_cost=Decimal("600.00"),
            on_hand_qty=Decimal("0.00"),
        ).return_value["material_id"]
        bom_id = md.services.invoke(
            dom.PpQmService,
            "create_bom",
            bom_code="BOM-VALVE-900",
            parent_material_id=fg_id,
            version="V1.0",
            base_qty=Decimal("1.00"),
            std_labor_cost_per_unit=Decimal("120.00"),
            std_overhead_cost_per_unit=Decimal("80.00"),
        ).return_value["bom_id"]
        md.services.invoke(
            dom.PpQmService,
            "add_bom_line",
            bom_id=bom_id,
            component_material_id=rm_id,
            qty_per_base=Decimal("2.00"),
            scrap_rate=Decimal("0.05"),
        )
        md.services.invoke(dom.PpQmService, "activate_bom", bom_id=bom_id)

        # 2) MRP -> Convert -> Release -> Material issue (triggers PpWmsWarehouseApi.issue_material) -> Operation -> Complete
        plo_id = planner.services.invoke(
            dom.PpQmService,
            "run_mrp_net_requirement",
            material_id=fg_id,
            bom_id=bom_id,
            policy_id=pol_id,
            demand_source="SO-2026-RT-001",
            gross_requirement_qty=Decimal("50.00"),
        ).return_value["planned_order_id"]
        mo_id = planner.services.invoke(
            dom.PpQmService,
            "convert_planned_to_production_order",
            planned_order_id=plo_id,
            batch_no="LOT-RT-202612-01",
            accounting_period="2026-12",
        ).return_value["order_id"]
        rsv_id = planner.services.invoke(dom.PpQmService, "release_production_order", order_id=mo_id).return_value["reservation_ids"][0]
        shop.services.invoke(dom.PpQmService, "issue_material", order_id=mo_id, reservation_id=rsv_id, qty=Decimal("100.00"))
        shop.services.invoke(
            dom.PpQmService,
            "report_operation",
            order_id=mo_id,
            reported_qty=Decimal("50.00"),
            labor_hours=Decimal("100.00"),
            labor_cost=Decimal("6000.00"),
            overhead_cost=Decimal("4000.00"),
            accounting_period="2026-12",
        )
        lot_id = shop.services.invoke(
            dom.PpQmService,
            "complete_production_order",
            order_id=mo_id,
            completed_qty=Decimal("50.00"),
            device_calibrated_until=datetime.now(timezone.utc) + timedelta(days=120),
            requires_lab_report=True,
        ).return_value["lot_id"]

        # 3) External LIMS flow: submit -> idempotent resend -> 96h cancel -> replacement -> Post-Commit lab relay!
        lab1 = qc_coord.services.invoke(
            dom.PpQmService, "create_lab_order", lot_id=lot_id, lab_signer_actor_id="organ:lab_song"
        ).return_value
        qc_coord.services.invoke(dom.PpQmService, "resend_lab_order", lab_order_id=lab1["lab_order_id"])
        rt.clock.advance(timedelta(hours=97))
        esc = comp.services.invoke(dom.PpQmService, "escalate_and_cancel_lab_order", lab_order_id=lab1["lab_order_id"]).return_value
        comp.services.invoke(dom.PpQmService, "close_compliance_alert", item_id=esc["alert_work_item_id"])

        lab2 = qc_coord.services.invoke(
            dom.PpQmService, "create_lab_order", lot_id=lot_id, lab_name="中科院上海精测院", lab_signer_actor_id="organ:lab_song"
        ).return_value
        lab_song.work_items.start(lab2["work_item_id"])
        lab_song.work_items.complete(
            lab2["work_item_id"],
            resolution="实验室检测合格",
            result_payload={"passed": True, "signer_signature": "LAB-SONG-RT-88", "measurement_summary": "压力密封与金相全部合格"},
        )
        # Post-Commit relay MUST automatically set lab_report_signed=True on QmInspectionLot!
        lot_after_lab = comp.objects(dom.QmInspectionLot).get(lot_id)
        assert lot_after_lab is not None and lot_after_lab.lab_report_signed is True
        assert lot_after_lab.lab_report_status == "LOT_LAB_PASSED"
        assert comp.objects(dom.QmLabOrder).get(lab2["lab_order_id"]).status == "LAB_SIGNED_PASSED"

        # 4) Independent Inspector Terminal split verdict -> Post-Commit relay automatically transitions lot!
        qiw_id = qc_coord.services.invoke(
            dom.PpQmService, "dispatch_inspection_lot", lot_id=lot_id, inspector_actor_id="organ:inspector_lin"
        ).return_value["work_item_id"]
        insp_lin.work_items.start(qiw_id)
        insp_lin.work_items.complete(
            qiw_id,
            resolution="拆分判定：40放行、5特采、5报废",
            result_payload={
                "conflict_free_declared": True,
                "relation_hit": False,
                "electronic_signature": "ESIG-LIN-RT-99",
                "release_qty": "40.00",
                "concession_qty": "5.00",
                "scrap_qty": "5.00",
                "conclusion": "40件合格放行，5件表面微痕特采，5件拒收报废",
            },
        )
        lot_after_insp = comp.objects(dom.QmInspectionLot).get(lot_id)
        assert lot_after_insp is not None and lot_after_insp.status == "LOT_CONCESSION_PENDING"

        # 5) Tier-1 concession approval -> WMS finished receipts (RELEASED + CONCESSION) + WMS scrap quarantine
        cnc_id = qc_coord.services.invoke(
            dom.PpQmService,
            "create_concession_request",
            lot_id=lot_id,
            batch_std_cost=Decimal("3000.00"),
            rework_sorting_cost=Decimal("200.00"),
            characteristic_class="CHAR_GENERAL",
            restriction_customer="华东重工装备有限公司",
            restriction_scope="限非承压工装验证使用",
        ).return_value["concession_id"]
        comp.services.invoke(dom.PpQmService, "approve_concession_qa", concession_id=cnc_id)

        wh.services.invoke(
            dom.PpQmService, "post_finished_goods_receipt", lot_id=lot_id, qty=Decimal("40.00"), receipt_type="RECEIPT_RELEASED"
        )
        wh.services.invoke(
            dom.PpQmService,
            "post_finished_goods_receipt",
            lot_id=lot_id,
            qty=Decimal("5.00"),
            receipt_type="RECEIPT_CONCESSION",
            target_customer="华东重工装备有限公司",
        )
        wh.services.invoke(
            dom.PpQmService,
            "quarantine_scrap_stock",
            lot_id=lot_id,
            scrap_qty=Decimal("5.00"),
            scrap_loss_amount=Decimal("3000.00"),
        )

        # 6) GL settlement -> 3-party reopen + GL red reversal -> supplemental op -> re-settle -> CLOSE
        cost.services.invoke(dom.PpQmService, "settle_order_cost", order_id=mo_id, accounting_period="2026-12")
        reopen = shop.services.invoke(dom.PpQmService, "request_order_reopen", order_id=mo_id, reason="补录清洗工时费 150 元").return_value
        planner.services.invoke(dom.PpQmService, "countersign_order_reopen", order_id=mo_id)
        cost.services.invoke(dom.PpQmService, "countersign_order_reopen", order_id=mo_id)
        cost.services.invoke(dom.PpQmService, "execute_red_reversal_and_reopen", order_id=mo_id, reversal_period="2026-12")
        comp.services.invoke(dom.PpQmService, "close_compliance_alert", item_id=reopen["alert_work_item_id"])

        shop.services.invoke(
            dom.PpQmService,
            "report_operation",
            order_id=mo_id,
            operation_seq=30,
            reported_qty=Decimal("0.00"),
            labor_hours=Decimal("1.50"),
            labor_cost=Decimal("100.00"),
            overhead_cost=Decimal("50.00"),
            accounting_period="2026-12",
        )
        shop.services.invoke(dom.PpQmService, "finish_reopened_cost_adjustment", order_id=mo_id)
        cost.services.invoke(
            dom.PpQmService,
            "settle_order_cost",
            order_id=mo_id,
            accounting_period="2026-12",
            efficiency_variance=Decimal("150.00"),
            variance_explanation="补录超声波清洗工时及能耗效率差异 150 元",
        )
        cost.services.invoke(dom.PpQmService, "close_production_order", order_id=mo_id)

        # 7) Public RuntimeGateway returns sanitized batch trace without privilege escalation
        gw = build_gateway(rt)
        pub_trace = gw.invoke_service(dom.PublicBatchTracePortal, "query_batch_trace", batch_no="LOT-RT-202612-01").result
        assert pub_trace["已查到"] is True
        assert pub_trace["放行状态"] == "拆分放行生效"
        assert pub_trace["实验室检测状态"] == "外部实验室已签署合格"
        assert "ESIG-LIN-RT-99" not in str(pub_trace)
        assert "30150" not in str(pub_trace)

        # 8) Popperian Dual-World Homomorphism & ΔS_ext zero-mismatch check across ALL 5 external tables!
        probe = build_reconciliation_probe(rt)
        rep = DifferentialFalsifier().evaluate(
            rt,
            probe=probe,
            run_bfs_exploration=False,
            run_adversarial=True,
        )
        assert rep.verdict == "CORROBORATED", f"Falsified: {rep.counterexamples}"
        assert not rep.coverage.outbox_failures
        assert rep.adversarial_escapes == 0
        assert rep.dirty_external_writes == 0
        assert not rep.coverage.homomorphism_mismatches

        # Confirm all 5 external SQLite tables actually received real persisted rows
        phys = getattr(rt, "_pp_qm_store").physical_tables_snapshot()
        for tbl in (
            "wms_material_issues",
            "wms_finished_receipts",
            "wms_scrap_quarantines",
            "lims_lab_orders",
            "gl_cost_vouchers",
        ):
            assert phys[tbl]["row_count"] >= 1, f"External table {tbl} had 0 rows!"
    finally:
        rt.close()

    # 9) Persisted db_path X-ray via fde_tools clones sibling adapters.sqlite3 and stays CORROBORATED!
    from openontology.mcp.fde_tools import verify_differential_falsification as mcp_verify_df

    xray = mcp_verify_df(
        runtime_module=str(Path(__file__).resolve().parents[1] / "runtime" / "erp_pp_qm_runtime.py"),
        db_path=str(db_file),
        require_probe=True,
        run_bfs_exploration=False,
        run_adversarial=False,
    )
    assert xray["verdict"] == "CORROBORATED", f"Persisted db_path X-ray mismatch: {xray['counterexamples']}"
    assert xray["coverage"]["homomorphism_mismatch_count"] == 0


def test_runtime_toctou_timestamps_default_actors_and_m0_friendly_ux(tmp_path: Path) -> None:
    """回归防线：dry_run->commit TOCTOU 防误报、全员中文名录与实名隔离、友好中文报错与下拉标签。"""
    from openontology.mcp._m0_worker_helpers import format_object_label, friendly_error

    db_file = tmp_path / "brain_ux.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        # 1) Verify all 11 default Chinese actors registered (7 internal roles + 2+2 personal organ terminals)
        expected_actors = {
            "human:masterdata_zhou": ("MasterDataAdminRole", "role"),
            "human:planner_chen": ("PlannerRole", "role"),
            "human:shopfloor_zhao": ("ShopfloorSupervisorRole", "role"),
            "human:qc_coord_sun": ("QualityCoordinatorRole", "role"),
            "human:warehouse_wang": ("WarehouseSupervisorRole", "role"),
            "human:cost_li": ("CostAccountantRole", "role"),
            "human:compliance_wu": ("ComplianceQualityRole", "role"),
            "organ:inspector_lin": ("IndependentInspectorTerminal", "organ"),
            "organ:inspector_xu": ("IndependentInspectorTerminal", "organ"),
            "organ:lab_song": ("LabSignerTerminal", "organ"),
            "organ:lab_he": ("LabSignerTerminal", "organ"),
        }
        for aid, (tgt, kind) in expected_actors.items():
            rec = rt.actors.get(aid)
            assert rec is not None, f"Missing registered actor {aid}"
            assert rec.target_name == tgt and rec.target_kind == kind
            assert rec.rls_tags.get("plant_code") == dom.DEFAULT_PLANT_CODE

        # 2) dry_run -> sleep -> commit with expected_diff_hash MUST succeed despite wall-clock timestamps
        comp = rt.osdk(_actor("ComplianceQualityRole"))
        dry_create = comp.actions.dry_run(
            "PpQmService.create_policy",
            policy_name="防TOCTOU回归政策",
            default_aql=Decimal("0.65"),
        )
        time.sleep(0.02)
        committed = comp.actions.invoke(
            "PpQmService.create_policy",
            expected_diff_hash=dry_create.diff_hash,
            policy_name="防TOCTOU回归政策",
            default_aql=Decimal("0.65"),
        )
        assert committed.status == "COMMITTED"
        pol_id = committed.return_value["policy_id"]

        dry_retire = comp.actions.dry_run("PpQmService.retire_policy", policy_id=pol_id)
        time.sleep(0.02)
        retired = comp.actions.invoke(
            "PpQmService.retire_policy",
            expected_diff_hash=dry_retire.diff_hash,
            policy_id=pol_id,
        )
        assert retired.status == "COMMITTED"

        # 3) Friendly Chinese error formatting without leaking raw English class names
        code, msg = friendly_error(
            NotFoundError("QmInspectionLot:QLOT-999 not found"),
            entity_labels={"QmInspectionLot": "强制质量检验批"},
        )
        assert code == "NOT_FOUND"
        assert "QmInspectionLot" not in msg and "not found" not in msg.lower()
        assert "QLOT-999" in msg and "强制质量检验批" in msg

        # 4) M0 dropdown labels show readable Chinese names rather than raw ISO timestamps or duplicate versions
        bom_lbl = format_object_label(
            dom.PpBomHeader,
            {"id": "BOM-001", "bom_code": "BOM-MOTOR-100", "bom_name": "伺服电机总成 BOM-MOTOR-100", "version": "V1.0", "status": "BOM_ACTIVE"},
            {},
        )
        assert "伺服电机总成" in bom_lbl
        assert "V1.0 · V1.0" not in bom_lbl
        rsv_lbl = format_object_label(
            dom.PpReservation,
            {"id": "RSV-001", "summary_title": "MO-001·精密合金钢坯×200.00", "status": "RSV_ACTIVE"},
            {},
        )
        assert "精密合金钢坯" in rsv_lbl and "×200.00" in rsv_lbl and "(RSV-001)" in rsv_lbl

        # 5) Second-line ComplianceQualityRole strict SoD enforced through runtime actions
        with pytest.raises(PermissionDeniedError):
            comp.actions.invoke("PpQmService.settle_order_cost")
    finally:
        rt.close()
