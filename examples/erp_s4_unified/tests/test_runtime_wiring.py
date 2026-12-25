"""SAP S/4HANA 级业财一体化总装运行态接线、四域 Post-Commit 中继、公开网关脱敏与双世界对账回归测试。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from examples.erp_fi_co.domain import erp_fi_co_domain as fi_dom
from examples.erp_mm.domain import erp_mm_domain as mm_dom
from examples.erp_pp_qm.domain import erp_pp_qm_domain as pp_dom
from examples.erp_s4_unified.domain import erp_s4_unified_domain as dom
from examples.erp_s4_unified.runtime import (
    build_gateway,
    build_reconciliation_probe,
    build_runtime,
)
from examples.erp_sd.domain import erp_sd_domain as sd_dom
from openontology import Actor
from openontology.errors import PermissionDeniedError
from openontology.mcp.fde_tools import verify_differential_falsification, verify_wiring
from openontology.runtime.falsifier import DifferentialFalsifier

UNIFIED_RLS = {
    "ssc_group": fi_dom.DEFAULT_SSC_GROUP,
    "org_code": mm_dom.DEFAULT_ORG_CODE,
    "sales_org": sd_dom.DEFAULT_SALES_ORG,
    "plant_code": pp_dom.DEFAULT_PLANT_CODE,
}


def test_static_wiring_and_differential_falsifier_zero_unbound() -> None:
    rf = str(Path(__file__).resolve().parents[1] / "runtime" / "erp_s4_unified_runtime.py")
    w = verify_wiring(rf)
    assert w["ok"] is True, w
    assert not w.get("unbound_targets")
    df = verify_differential_falsification(rf, require_probe=True)
    assert df["passed"] is True and df["verdict"] == "CORROBORATED", df


def test_persisted_four_world_e2e_relays_gateway_and_reconciliation_corroborated(tmp_path: Path) -> None:
    """持久化四域外部账本联调：全链路产供销业财闭环 + 真实外部收件箱 Post-Commit 中继 + 公开网关脱敏 + 波普尔四库对账 CORROBORATED。"""
    db_file = tmp_path / "brain.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        ctrl = rt.osdk(Actor(actor_id="human:s4_controller_lu", role="S4IntegrationControllerRole", rls_tags=dict(UNIFIED_RLS)))
        mm_comp = rt.osdk(Actor(actor_id="human:mm_compliance_sun", role="MmComplianceRole", rls_tags={"org_code": mm_dom.DEFAULT_ORG_CODE}))
        mm_mgr = rt.osdk(Actor(actor_id="human:mm_manager_wang", role="MmProcurementManagerRole", rls_tags={"org_code": mm_dom.DEFAULT_ORG_CODE}))
        mm_buyer = rt.osdk(Actor(actor_id="human:mm_buyer_chen", role="MmBuyerRole", rls_tags={"org_code": mm_dom.DEFAULT_ORG_CODE}))
        mm_wh = rt.osdk(Actor(actor_id="human:mm_warehouse_zhao", role="MmWarehouseRole", rls_tags={"org_code": mm_dom.DEFAULT_ORG_CODE}))
        mm_ap = rt.osdk(Actor(actor_id="human:mm_ap_li", role="MmApAccountantRole", rls_tags={"org_code": mm_dom.DEFAULT_ORG_CODE}))
        mm_dir_zhou = rt.osdk(Actor(actor_id="organ:mm_director_zhou", role="DirectorApprovalTerminal", rls_tags={"org_code": mm_dom.DEFAULT_ORG_CODE}))
        mm_dir_lin = rt.osdk(Actor(actor_id="organ:mm_director_lin", role="DirectorApprovalTerminal", rls_tags={"org_code": mm_dom.DEFAULT_ORG_CODE}))

        pp_comp = rt.osdk(Actor(actor_id="human:pp_compliance_wu", role="ComplianceQualityRole", rls_tags={"plant_code": pp_dom.DEFAULT_PLANT_CODE}))
        pp_md = rt.osdk(Actor(actor_id="human:pp_masterdata_zhou", role="MasterDataAdminRole", rls_tags={"plant_code": pp_dom.DEFAULT_PLANT_CODE}))
        pp_plan = rt.osdk(Actor(actor_id="human:pp_planner_chen", role="PlannerRole", rls_tags={"plant_code": pp_dom.DEFAULT_PLANT_CODE}))
        pp_shop = rt.osdk(Actor(actor_id="human:pp_shopfloor_zhao", role="ShopfloorSupervisorRole", rls_tags={"plant_code": pp_dom.DEFAULT_PLANT_CODE}))
        pp_qc = rt.osdk(Actor(actor_id="human:pp_qc_coord_sun", role="QualityCoordinatorRole", rls_tags={"plant_code": pp_dom.DEFAULT_PLANT_CODE}))
        pp_wh = rt.osdk(Actor(actor_id="human:pp_warehouse_wang", role="WarehouseSupervisorRole", rls_tags={"plant_code": pp_dom.DEFAULT_PLANT_CODE}))
        pp_cost = rt.osdk(Actor(actor_id="human:pp_cost_li", role="CostAccountantRole", rls_tags={"plant_code": pp_dom.DEFAULT_PLANT_CODE}))
        qm_insp_lin = rt.osdk(Actor(actor_id="organ:inspector_lin", role="IndependentInspectorTerminal", rls_tags={"plant_code": pp_dom.DEFAULT_PLANT_CODE}))
        qm_insp_xu = rt.osdk(Actor(actor_id="organ:inspector_xu", role="IndependentInspectorTerminal", rls_tags={"plant_code": pp_dom.DEFAULT_PLANT_CODE}))

        sd_steward = rt.osdk(Actor(actor_id="human:sd_steward_shen", role="SdStewardRole", rls_tags={"sales_org": sd_dom.DEFAULT_SALES_ORG}))
        sd_comp = rt.osdk(Actor(actor_id="human:sd_compliance_zheng", role="SdComplianceRole", rls_tags={"sales_org": sd_dom.DEFAULT_SALES_ORG}))
        sd_sales = rt.osdk(Actor(actor_id="human:sd_sales_zhang", role="SdSalesRepRole", rls_tags={"sales_org": sd_dom.DEFAULT_SALES_ORG}))
        sd_ful = rt.osdk(Actor(actor_id="human:sd_fulfill_zhao", role="SdFulfillmentRole", rls_tags={"sales_org": sd_dom.DEFAULT_SALES_ORG}))
        sd_bil = rt.osdk(Actor(actor_id="human:sd_billing_he", role="SdBillingClerkRole", rls_tags={"sales_org": sd_dom.DEFAULT_SALES_ORG}))

        # 1) 启用 S/4 标准科目表与 OBYC 自动科目方案
        cfg_id = ctrl.services.invoke(
            dom.S4UnifiedIntegrationService, "initialize_standard_s4_coa_and_obyc"
        ).return_value["id"]

        # 2) MM 大额 PO 触发 DirectorApprovalTerminal 实名隔离 + Post-Commit 自动放行中继
        mm_pol = mm_comp.services.invoke(
            mm_dom.MmProcurementService,
            "create_policy",
            price_tolerance_pct=Decimal("2.00"),
            large_po_threshold=Decimal("10000.00"),
        ).return_value["内控政策编号"]
        sup_id = mm_mgr.services.invoke(
            mm_dom.MmProcurementService,
            "register_supplier",
            name="华东特种金属材料公司",
            credit_limit=Decimal("3000000.00"),
            bank_account="6222021001555544441",
        ).return_value["供应商编号"]
        mm_mat = mm_buyer.services.invoke(
            mm_dom.MmProcurementService,
            "register_material",
            material_code="RM-ALLOY-99",
            name="高强特种合金锭",
            standard_price=Decimal("200.00"),
        ).return_value["物料主档编号"]
        po_id = mm_buyer.services.invoke(
            mm_dom.MmProcurementService,
            "create_purchase_order",
            supplier_id=sup_id,
            material_id=mm_mat,
            policy_id=mm_pol,
            warehouse_code="W01",
            ordered_qty=100,
            unit_price=Decimal("200.00"),
        ).return_value["采购订单编号"]
        wi_po = mm_buyer.services.invoke(
            mm_dom.MmProcurementService,
            "submit_purchase_order",
            po_id=po_id,
            director_actor_id="organ:mm_director_zhou",
        ).return_value["总监特批工单号"]

        # 跨人实名隔离：林海峰不可越权认领周志远的特批工单
        with pytest.raises(PermissionDeniedError):
            mm_dir_lin.work_items.start(wi_po)

        mm_dir_zhou.work_items.start(wi_po)
        mm_dir_zhou.work_items.complete(
            wi_po,
            resolution="同意大额合金采购放行",
            result_payload={"approved": True, "comment": "已核对产能计划"},
        )
        assert mm_buyer.objects(mm_dom.MmPurchaseOrder).get(po_id).status == "APPROVED"

        gr_id = mm_wh.services.invoke(
            mm_dom.MmProcurementService,
            "post_goods_receipt",
            po_id=po_id,
            quantity=100,
            accounting_period="2026-12",
            qc_certificate_no="QC-RT-99",
        ).return_value["收货凭证编号"]

        # 3) PP 主数据 + MM->FI/PP 联账
        pp_pol = pp_comp.services.invoke(pp_dom.PpQmService, "create_policy").return_value["policy_id"]
        pp_rm = pp_md.services.invoke(
            pp_dom.PpQmService,
            "create_material",
            material_code="RM-ALLOY-99",
            material_name="高强特种合金锭",
            material_type="MAT_RAW",
            standard_unit_cost=Decimal("200.00"),
            on_hand_qty=Decimal("0.00"),
        ).return_value["material_id"]
        pp_fg = pp_md.services.invoke(
            pp_dom.PpQmService,
            "create_material",
            material_code="FG-TURBINE-01",
            material_name="精密涡轮主轴组件",
            material_type="MAT_FINISHED",
            standard_unit_cost=Decimal("600.00"),
            on_hand_qty=Decimal("0.00"),
        ).return_value["material_id"]
        bom_id = pp_md.services.invoke(
            pp_dom.PpQmService,
            "create_bom",
            bom_code="BOM-TURBINE-01",
            parent_material_id=pp_fg,
            version="V1.0",
            base_qty=Decimal("1.00"),
            std_labor_cost_per_unit=Decimal("120.00"),
            std_overhead_cost_per_unit=Decimal("80.00"),
        ).return_value["bom_id"]
        pp_md.services.invoke(
            pp_dom.PpQmService,
            "add_bom_line",
            bom_id=bom_id,
            component_material_id=pp_rm,
            qty_per_base=Decimal("2.00"),
            scrap_rate=Decimal("0.00"),
        )
        pp_md.services.invoke(pp_dom.PpQmService, "activate_bom", bom_id=bom_id)

        ctrl.services.invoke(
            dom.S4UnifiedIntegrationService,
            "bridge_mm_goods_receipt_to_fi_and_pp",
            config_id=cfg_id,
            goods_receipt_id=gr_id,
            pp_material_id=pp_rm,
        )

        # 4) PP/QM 生产 + IndependentInspectorTerminal 实名隔离 + Post-Commit 自动放行中继
        plo_id = pp_plan.services.invoke(
            pp_dom.PpQmService,
            "run_mrp_net_requirement",
            material_id=pp_fg,
            bom_id=bom_id,
            policy_id=pp_pol,
            demand_source="SO-RT-S4-01",
            gross_requirement_qty=Decimal("50.00"),
        ).return_value["planned_order_id"]
        mo_id = pp_plan.services.invoke(
            pp_dom.PpQmService,
            "convert_planned_to_production_order",
            planned_order_id=plo_id,
            batch_no="LOT-S4-RT-01",
            accounting_period="2026-12",
        ).return_value["order_id"]
        rsv_id = pp_plan.services.invoke(pp_dom.PpQmService, "release_production_order", order_id=mo_id).return_value[
            "reservation_ids"
        ][0]
        pp_shop.services.invoke(
            pp_dom.PpQmService, "issue_material", order_id=mo_id, reservation_id=rsv_id, qty=Decimal("100.00")
        )
        pp_shop.services.invoke(
            pp_dom.PpQmService,
            "report_operation",
            order_id=mo_id,
            reported_qty=Decimal("50.00"),
            labor_hours=Decimal("100.00"),
            labor_cost=Decimal("6000.00"),
            overhead_cost=Decimal("4000.00"),
            accounting_period="2026-12",
        )
        lot_id = pp_shop.services.invoke(
            pp_dom.PpQmService,
            "complete_production_order",
            order_id=mo_id,
            completed_qty=Decimal("50.00"),
            device_calibrated_until=datetime.now(timezone.utc) + timedelta(days=120),
            requires_lab_report=False,
        ).return_value["lot_id"]
        qiw_id = pp_qc.services.invoke(
            pp_dom.PpQmService, "dispatch_inspection_lot", lot_id=lot_id, inspector_actor_id="organ:inspector_lin"
        ).return_value["work_item_id"]

        with pytest.raises(PermissionDeniedError):
            qm_insp_xu.work_items.start(qiw_id)

        qm_insp_lin.work_items.start(qiw_id)
        qm_insp_lin.work_items.complete(
            qiw_id,
            resolution="50件涡轮组件全检放行",
            result_payload={
                "conflict_free_declared": True,
                "relation_hit": False,
                "electronic_signature": "ESIG-LIN-RT-S4",
                "release_qty": "50.00",
                "concession_qty": "0.00",
                "scrap_qty": "0.00",
                "conclusion": "尺寸与动平衡全项合格",
            },
        )
        # Post-Commit 中继必须已自动放行 QmInspectionLot！
        assert pp_comp.objects(pp_dom.QmInspectionLot).get(lot_id).status == "LOT_RELEASED"

        pp_wh.services.invoke(
            pp_dom.PpQmService, "post_finished_goods_receipt", lot_id=lot_id, qty=Decimal("50.00"), receipt_type="RECEIPT_RELEASED"
        )
        cst_rv = pp_cost.services.invoke(
            pp_dom.PpQmService, "settle_order_cost", order_id=mo_id, accounting_period="2026-12"
        ).return_value
        cst_id = cst_rv.settlement_id if hasattr(cst_rv, "settlement_id") else cst_rv["settlement_id"]

        # 5) SD 主数据 + PP->FI/SD 联账 + 销售订单 -> 案卷 -> PGI -> 开票 -> SD->FI 联账
        sd_pol = sd_steward.services.invoke(sd_dom.SdSalesService, "create_policy").return_value["政策编号"]
        cust_id = sd_steward.services.invoke(
            sd_dom.SdSalesService,
            "create_customer",
            customer_name="南方航空动力有限公司",
            credit_code="91440300MA5S4001X2",
            bank_account_name="南方航空动力有限公司",
            requested_credit_limit=Decimal("1000000.00"),
            customer_scale="KEY_AUDIT",
        ).return_value["客户编号"]
        sd_comp.services.invoke(
            sd_dom.SdSalesService,
            "approve_customer_credit",
            customer_id=cust_id,
            approved_credit_limit=Decimal("1000000.00"),
        )
        sd_prod = sd_steward.services.invoke(
            sd_dom.SdSalesService,
            "create_product",
            sku_code="FG-TURBINE-01",
            product_name="精密涡轮主轴组件",
            list_price=Decimal("1000.00"),
            floor_price=Decimal("900.00"),
            unit_cost=Decimal("600.00"),
            initial_stock=0,
        ).return_value["商品编号"]

        ctrl.services.invoke(
            dom.S4UnifiedIntegrationService,
            "bridge_pp_settlement_to_fi_and_sd",
            config_id=cfg_id,
            cost_settlement_id=cst_id,
            sd_product_id=sd_prod,
        )
        so_id = sd_sales.services.invoke(
            sd_dom.SdSalesService,
            "create_sales_order",
            policy_id=sd_pol,
            customer_id=cust_id,
            product_id=sd_prod,
            ordered_qty=50,
            unit_price=Decimal("1000.00"),
        ).return_value["销售订单号"]
        case_id = ctrl.services.invoke(
            dom.S4UnifiedIntegrationService,
            "open_value_chain_case",
            config_id=cfg_id,
            sales_order_id=so_id,
            purchase_order_id=po_id,
            production_order_id=mo_id,
        ).return_value["全链案卷号"]
        dn_id = sd_ful.services.invoke(
            sd_dom.SdSalesService, "create_delivery", order_id=so_id, planned_qty=50
        ).return_value["交货单号"]
        sd_ful.services.invoke(sd_dom.SdSalesService, "confirm_wms_pick", delivery_id=dn_id, picked_qty=50)
        pgi_id = sd_ful.services.invoke(sd_dom.SdSalesService, "post_goods_issue", delivery_id=dn_id).return_value[
            "发货过账凭证号"
        ]
        sd_inv_id = sd_bil.services.invoke(
            sd_dom.SdSalesService, "create_invoice", pgi_id=pgi_id, invoice_qty=50
        ).return_value["蓝字发票号"]

        ar_oi_id = ctrl.services.invoke(
            dom.S4UnifiedIntegrationService,
            "bridge_sd_pgi_and_billing_to_fi_ar",
            config_id=cfg_id,
            delivery_id=dn_id,
            invoice_id=sd_inv_id,
            case_id=case_id,
        ).return_value["生成FI应收未清项"]

        # 6) MM 三单发票校验 + 联账 FI AP + 银行清账 AR/AP + 结案
        iv_id = mm_ap.services.invoke(
            mm_dom.MmProcurementService,
            "verify_invoice",
            po_id=po_id,
            invoice_no="FP-S4-RT-01",
            invoice_qty=100,
            invoice_unit_price=Decimal("200.00"),
            accounting_period="2026-12",
        ).return_value["发票校验单号"]
        ap_oi_id = ctrl.services.invoke(
            dom.S4UnifiedIntegrationService,
            "bridge_mm_invoice_to_fi_ap",
            config_id=cfg_id,
            invoice_verification_id=iv_id,
            case_id=case_id,
        ).return_value["生成FI应付未清项"]

        ctrl.services.invoke(
            dom.S4UnifiedIntegrationService,
            "clear_unified_open_item_with_bank",
            config_id=cfg_id,
            open_item_id=ar_oi_id,
            bank_receipt_no="BR-RT-AR-01",
            clearing_amount=Decimal("50000.00"),
        )
        ctrl.services.invoke(
            dom.S4UnifiedIntegrationService,
            "clear_unified_open_item_with_bank",
            config_id=cfg_id,
            open_item_id=ap_oi_id,
            bank_receipt_no="BR-RT-AP-01",
            clearing_amount=Decimal("20000.00"),
        )
        ctrl.services.invoke(dom.S4UnifiedIntegrationService, "close_value_chain_case", case_id=case_id)

        # 7) 对外公开审计门户脱敏核验
        gw = build_gateway(rt)
        pub_cons = gw.invoke_service(
            dom.S4ExecutiveAuditPortal, "verify_enterprise_conservation_status", company_code="CN10"
        ).result
        assert pub_cons["统一日记账借贷平衡"] is True
        assert pub_cons["试算差额（元）"] == "0.00"
        assert pub_cons["GR/IR是否全部清零"] is True
        assert pub_cons["已财务结案全链案卷数"] == 1
        pub_case = gw.invoke_service(dom.S4ExecutiveAuditPortal, "track_value_chain_case_public", case_id=case_id).result
        assert pub_case["当前状态"] == "业财清账已结案"
        assert pub_case["生产工单状态"] == "已成本结算"
        assert pub_case["批次质检放行状态"] == "全批合格放行"
        assert pub_case["已完成生产完工联账"] is True

        # 验证总分台账全部同步结清（无滞留待收/待付黄牌）
        assert sd_bil.objects(sd_dom.SdInvoice).get(sd_inv_id).status == "CLOSED"
        assert sd_steward.objects(sd_dom.SdCustomer).get(cust_id).billed_exposure == Decimal("0.00")
        ap_ledgers = mm_ap.objects(mm_dom.MmPayableLedger).where(invoice_id=iv_id).all()
        assert len(ap_ledgers) == 1 and ap_ledgers[0].status == "PAID" and ap_ledgers[0].balance == Decimal("0.00")
        assert ctrl.objects(fi_dom.FiOpenItem).get(ar_oi_id).status == "CLOSED"
        assert ctrl.objects(fi_dom.FiOpenItem).get(ap_oi_id).status == "CLOSED"
        assert pp_plan.objects(pp_dom.PpReservation).get(rsv_id).status == "RSV_CLEARED"
        assert pub_cons["在制品科目无倒挂"] is True
        assert pub_cons["总账与分仓原材料账实一致"] is True
        mm_stks = mm_wh.objects(mm_dom.MmWarehouseStock).all()
        assert all(s.on_hand_qty == 0 and s.stock_value == Decimal("0.00") for s in mm_stks)

        # 8) 波普尔四库统一双世界同态对账（0 死信、0 差额、4 库物理表全有 ΔS_ext 写入！）
        rt.dispatch_pending()
        probe = build_reconciliation_probe(rt)
        report = DifferentialFalsifier().evaluate(
            rt,
            probe=probe,
            run_bfs_exploration=False,
            run_adversarial=True,
        )
        assert report.verdict == "CORROBORATED", f"Reconciliation failed: {report.counterexamples}"
        assert len(report.coverage.outbox_failures) == 0
        assert len(report.coverage.homomorphism_mismatches) == 0
        assert report.adversarial_escapes == 0
        # 确认 4 套独立外部物理账本库全部真实存在且非空！
        for fname in ("adapters_fi_co.sqlite3", "adapters_mm.sqlite3", "adapters_sd.sqlite3", "adapters_pp_qm.sqlite3"):
            assert (tmp_path / fname).is_file(), f"Missing external adapter DB {fname}"
    finally:
        rt.close()


def test_r1_p0_external_organ_actor_ids_match_all_domain_dispatch_targets_and_lab_inbox(tmp_path: Path) -> None:
    """R1-P0 棘轮回归：全部外部协同终端派单候选/默认账号与运行态注册名录 100% 一致，质检官与外部实验室收件箱跨人严格隔离且零英文账号外露。"""
    import inspect
    from openontology.errors import InvariantError
    from openontology.mcp.m0_tools import create_m0_mcp_server

    db_file = tmp_path / "r1_p0_brain.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        # 1) 静态棘轮：核查所有领域服务参数默认/候选 organ:* 账号全部在运行态在职名录中匹配对应终端！
        reg_by_id = {a.actor_id: a for a in rt.actors.list() if a.status == "active"}
        expected_target_by_op_param = {
            ("FiAccountingService", "raise_compliance_alert", "auditor_assignee_actor_id"): "ExternalAuditTerminal",
            ("FiAccountingService", "reassign_approval_workitem", "new_assignee_actor_id"): "CfoApprovalTerminal",
            ("FiAccountingService", "request_depreciation_estimate_change", "cfo_assignee_actor_id"): "CfoApprovalTerminal",
            ("FiAccountingService", "review_manual_adjustment", "cfo_assignee_actor_id"): "CfoApprovalTerminal",
            ("PpQmService", "dispatch_inspection_lot", "inspector_actor_id"): "IndependentInspectorTerminal",
            ("PpQmService", "reassign_timeout_inspector", "backup_inspector_actor_id"): "IndependentInspectorTerminal",
            ("PpQmService", "resolve_disputed_lot", "new_inspector_actor_id"): "IndependentInspectorTerminal",
            ("PpQmService", "create_lab_order", "lab_signer_actor_id"): "LabSignerTerminal",
            ("SdSalesService", "create_sales_order", "approver_actor_id"): "CreditApprovalTerminal",
            ("SdSalesService", "escalate_approval_work_item", "new_assignee_actor_id"): "CreditApprovalTerminal",
            ("SdSalesService", "split_partial_approved_order", "approver_actor_id"): "CreditApprovalTerminal",
        }
        for (sname, oname, pname), exp_target in expected_target_by_op_param.items():
            ospec = dom.erp_s4_unified.services[sname].operations[oname]
            sig = inspect.signature(ospec.fn)
            default_val = sig.parameters[pname].default
            assert isinstance(default_val, str) and default_val.startswith("organ:")
            assert default_val in reg_by_id, f"{sname}.{oname}.{pname} 默认账号 {default_val} 未在运行态注册！"
            assert reg_by_id[default_val].target_name == exp_target
            # 也检查所有 Annotated field choices/choice_labels 中的 organ:* 账号
            ann = sig.parameters[pname].annotation
            for meta in getattr(ann, "__metadata__", ()):
                for cand in tuple(getattr(meta, "choices", None) or ()) + tuple((getattr(meta, "choice_labels", None) or {}).keys()):
                    if isinstance(cand, str) and cand.startswith("organ:"):
                        assert cand in reg_by_id, f"{sname}.{oname}.{pname} 候选账号 {cand} 未在运行态注册！"
                        assert reg_by_id[cand].target_name == exp_target

        # 2) 实盘收件箱闭环：派发质检批给徐明哲(organ:inspector_xu) 与 实验室委托给何婉清(organ:lab_he)
        pp_comp = rt.osdk(Actor(actor_id="human:pp_compliance_wu", role="ComplianceQualityRole", rls_tags=dict(UNIFIED_RLS)))
        pp_md = rt.osdk(Actor(actor_id="human:pp_masterdata_zhou", role="MasterDataAdminRole", rls_tags=dict(UNIFIED_RLS)))
        pp_plan = rt.osdk(Actor(actor_id="human:pp_planner_chen", role="PlannerRole", rls_tags=dict(UNIFIED_RLS)))
        pp_shop = rt.osdk(Actor(actor_id="human:pp_shopfloor_zhao", role="ShopfloorSupervisorRole", rls_tags=dict(UNIFIED_RLS)))
        pp_qc = rt.osdk(Actor(actor_id="human:pp_qc_coord_sun", role="QualityCoordinatorRole", rls_tags=dict(UNIFIED_RLS)))

        pp_pol = pp_comp.services.invoke(pp_dom.PpQmService, "create_policy").return_value["policy_id"]
        pp_rm = pp_md.services.invoke(
            pp_dom.PpQmService,
            "create_material",
            material_code="RM-P0-01",
            material_name="精密特种毛坯",
            material_type="MAT_RAW",
            standard_unit_cost=Decimal("100.00"),
            on_hand_qty=Decimal("20.00"),
        ).return_value["material_id"]
        pp_fg = pp_md.services.invoke(
            pp_dom.PpQmService,
            "create_material",
            material_code="FG-P0-01",
            material_name="精密涡轮叶片",
            material_type="MAT_FINISHED",
            standard_unit_cost=Decimal("300.00"),
            on_hand_qty=Decimal("0.00"),
        ).return_value["material_id"]
        bom_id = pp_md.services.invoke(
            pp_dom.PpQmService,
            "create_bom",
            bom_code="BOM-P0-01",
            parent_material_id=pp_fg,
            version="V1.0",
            base_qty=Decimal("1.00"),
            std_labor_cost_per_unit=Decimal("100.00"),
            std_overhead_cost_per_unit=Decimal("100.00"),
        ).return_value["bom_id"]
        pp_md.services.invoke(pp_dom.PpQmService, "add_bom_line", bom_id=bom_id, component_material_id=pp_rm, qty_per_base=Decimal("1.00"))
        pp_md.services.invoke(pp_dom.PpQmService, "activate_bom", bom_id=bom_id)
        plo_id = pp_plan.services.invoke(
            pp_dom.PpQmService,
            "run_mrp_net_requirement",
            material_id=pp_fg,
            bom_id=bom_id,
            policy_id=pp_pol,
            demand_source="SO-P0-TEST",
            gross_requirement_qty=Decimal("10.00"),
        ).return_value["planned_order_id"]
        mo_id = pp_plan.services.invoke(
            pp_dom.PpQmService,
            "convert_planned_to_production_order",
            planned_order_id=plo_id,
            batch_no="BATCH-P0-01",
            accounting_period="2026-12",
        ).return_value["order_id"]
        rsv_id = pp_plan.services.invoke(pp_dom.PpQmService, "release_production_order", order_id=mo_id).return_value["reservation_ids"][0]
        pp_shop.services.invoke(pp_dom.PpQmService, "issue_material", order_id=mo_id, reservation_id=rsv_id, qty=Decimal("10.00"))
        pp_shop.services.invoke(
            pp_dom.PpQmService,
            "report_operation",
            order_id=mo_id,
            reported_qty=Decimal("10.00"),
            labor_hours=Decimal("10.00"),
            labor_cost=Decimal("1000.00"),
            overhead_cost=Decimal("1000.00"),
            accounting_period="2026-12",
        )
        lot_id = pp_shop.services.invoke(
            pp_dom.PpQmService,
            "complete_production_order",
            order_id=mo_id,
            completed_qty=Decimal("10.00"),
            device_calibrated_until=datetime.now(timezone.utc) + timedelta(days=90),
            requires_lab_report=True,
        ).return_value["lot_id"]

        # 无效错位账号（如旧版 organ:qm_inspector_xu）必须被运行态守卫拒绝！
        with pytest.raises(InvariantError) as exc_bad:
            pp_qc.services.invoke(
                pp_dom.PpQmService, "dispatch_inspection_lot", lot_id=lot_id, inspector_actor_id="organ:qm_inspector_xu"
            )
        assert exc_bad.value.code == "INVALID_INSPECTOR_ASSIGNEE"

        # 正常派发外部实验室给何婉清 (organ:lab_he)
        lab_res = pp_qc.services.invoke(
            pp_dom.PpQmService, "create_lab_order", lot_id=lot_id, lab_signer_actor_id="organ:lab_he"
        ).return_value
        qlw_id = lab_res["work_item_id"]

        # 验证通过 M0 会话：何婉清收件箱可见 1 条，宋知行收件箱严格隔离为 0 条！
        rt_path = str(Path(__file__).resolve().parents[1] / "runtime" / "erp_s4_unified_runtime.py")
        srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "sessions_p0.json")
        try:
            s_lab_he = srv.call_tool(
                "open_session",
                {"runtime_module": rt_path, "db_path": str(db_file), "surface": "mailbox", "role": "LabSignerTerminal", "actor_id": "organ:lab_he", "emit_cards": True},
            )["data"]["session_id"]
            s_lab_song = srv.call_tool(
                "open_session",
                {"runtime_module": rt_path, "db_path": str(db_file), "surface": "mailbox", "role": "LabSignerTerminal", "actor_id": "organ:lab_song", "emit_cards": True},
            )["data"]["session_id"]
            ib_he = srv.call_tool("work_items", {"session_id": s_lab_he, "op": "inbox"})
            ib_song = srv.call_tool("work_items", {"session_id": s_lab_song, "op": "inbox"})
            assert ib_he["data"]["count"] == 1 and ib_he["data"]["items"][0]["item_id"] == qlw_id
            assert ib_song["data"]["count"] == 0

            # 何婉清签发实验室合格报告（Post-Commit 中继自动回写检验批实验室合格）
            srv.call_tool("work_items", {"session_id": s_lab_he, "op": "start", "item_id": qlw_id})
            srv.call_tool(
                "work_items",
                {
                    "session_id": s_lab_he,
                    "op": "complete",
                    "item_id": qlw_id,
                    "resolution": "光谱与探伤合格",
                    "result_payload": {
                        "passed": True,
                        "signer_signature": "ESIG-LAB-HE-01",
                        "measurement_summary": "化学成分与金相全项达标",
                    },
                },
            )

            # 质量协调员派发独立质检批给徐明哲 (organ:inspector_xu)
            qiw_id = pp_qc.services.invoke(
                pp_dom.PpQmService, "dispatch_inspection_lot", lot_id=lot_id, inspector_actor_id="organ:inspector_xu"
            ).return_value["work_item_id"]

            s_insp_xu = srv.call_tool(
                "open_session",
                {"runtime_module": rt_path, "db_path": str(db_file), "surface": "mailbox", "role": "IndependentInspectorTerminal", "actor_id": "organ:inspector_xu", "emit_cards": True},
            )["data"]["session_id"]
            s_insp_lin = srv.call_tool(
                "open_session",
                {"runtime_module": rt_path, "db_path": str(db_file), "surface": "mailbox", "role": "IndependentInspectorTerminal", "actor_id": "organ:inspector_lin", "emit_cards": True},
            )["data"]["session_id"]
            ib_xu = srv.call_tool("work_items", {"session_id": s_insp_xu, "op": "inbox"})
            ib_lin = srv.call_tool("work_items", {"session_id": s_insp_lin, "op": "inbox"})
            assert ib_xu["data"]["count"] == 1 and ib_xu["data"]["items"][0]["item_id"] == qiw_id
            assert ib_lin["data"]["count"] == 0

            # 徐明哲认领并放行质检批（Post-Commit 中继自动放行 QmInspectionLot！）
            srv.call_tool("work_items", {"session_id": s_insp_xu, "op": "start", "item_id": qiw_id})
            srv.call_tool(
                "work_items",
                {
                    "session_id": s_insp_xu,
                    "op": "complete",
                    "item_id": qiw_id,
                    "resolution": "10件涡轮叶片全检放行",
                    "result_payload": {
                        "conflict_free_declared": True,
                        "relation_hit": False,
                        "electronic_signature": "ESIG-XU-P0-01",
                        "release_qty": "10.00",
                        "concession_qty": "0.00",
                        "scrap_qty": "0.00",
                        "conclusion": "尺寸与金相全项达标",
                    },
                },
            )

            # 核验详情卡片 actor_labels 精准映射为中文「徐明哲」，且实验室与独立质检均已自动中继生效！
            s_qc = srv.call_tool(
                "open_session",
                {"runtime_module": rt_path, "db_path": str(db_file), "surface": "role", "role": "QualityCoordinatorRole", "actor_id": "human:pp_qc_coord_sun", "emit_cards": True},
            )["data"]["session_id"]
            lot_res = srv.call_tool("query_objects", {"session_id": s_qc, "entity": "QmInspectionLot", "where": {"id": lot_id}, "limit": 1})
            lot_card = lot_res.get("card") or lot_res["data"]["card"]
            lot_row = lot_res["data"]["items"][0]
            assert lot_card["payload"]["actor_labels"].get("organ:inspector_xu") == "徐明哲"
            assert lot_card["payload"]["actor_labels"].get("organ:lab_he") == "何婉清"
            assert lot_row["status"] == "LOT_RELEASED"
            assert lot_row["lab_report_signed"] is True

            # 顺便验证 SD 内控预警默认 organ:auditor_sun 自动路由至销售稽核官 organ:sd_auditor_sun（孙明远），避免与 FI 外审撞号！
            sd_steward = rt.osdk(Actor(actor_id="human:sd_steward_shen", role="SdStewardRole", rls_tags=dict(UNIFIED_RLS)))
            sd_comp = rt.osdk(Actor(actor_id="human:sd_compliance_zheng", role="SdComplianceRole", rls_tags=dict(UNIFIED_RLS)))
            sd_c = sd_steward.services.invoke(
                sd_dom.SdSalesService,
                "create_customer",
                customer_name="撞号路由测试客户",
                credit_code="91310000MA1SD009X9",
                bank_account_name="撞号路由测试客户",
                requested_credit_limit=Decimal("100000.00"),
            ).return_value["客户编号"]
            sd_comp.services.invoke(sd_dom.SdSalesService, "approve_customer_credit", customer_id=sd_c, approved_credit_limit=Decimal("100000.00"))
            sd_comp.services.invoke(
                sd_dom.SdSalesService, "freeze_customer_credit", customer_id=sd_c, reason="测试稽核官路由", auditor_actor_id="organ:auditor_sun"
            )
            s_sd_aud = srv.call_tool(
                "open_session",
                {"runtime_module": rt_path, "db_path": str(db_file), "surface": "mailbox", "role": "AuditTerminal", "actor_id": "organ:sd_auditor_sun", "emit_cards": True},
            )["data"]["session_id"]
            ib_sd_aud = srv.call_tool("work_items", {"session_id": s_sd_aud, "op": "inbox"})
            assert ib_sd_aud["data"]["count"] == 1
        finally:
            srv.session_manager.close_all()
    finally:
        rt.close()


def test_r1_p1_p2_ui_cards_dropdowns_anchor_and_cross_module_roster(tmp_path: Path) -> None:
    """R1-P1/P2 棘轮回归：首岗目录全量可见四域同事、启用科目自动落页 S4CFG-001、收货与红冲下拉展示总额及来源单号、总控红冲与清账双世界零差额。"""
    from openontology.mcp.m0_tools import create_m0_mcp_server

    rt_path = str(Path(__file__).resolve().parents[1] / "runtime" / "erp_s4_unified_runtime.py")
    db_file = tmp_path / "r1_ui_brain.sqlite3"
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "sessions_ui.json")
    try:
        # 1) 本体展示标题不含技术词「总装本体」
        assert "总装本体" not in dom.erp_s4_unified.description

        # 2) 首岗 FiStewardRole(林晓梅) 拉取 identity_directory 必须覆盖采购/销售/生产全部外部终端实名同事！
        s_fi = srv.call_tool(
            "open_session",
            {"runtime_module": rt_path, "db_path": str(db_file), "surface": "role", "role": "FiStewardRole", "actor_id": "human:fi_steward_lin", "emit_cards": True},
        )["data"]["session_id"]
        dir_res = srv.call_tool("world_ops", {"session_id": s_fi, "op": "identity_directory"})
        assert dir_res["ok"] is True
        organs = {o["role"]: [a["display_name"] for a in o["actors"]] for o in dir_res["data"]["roster"]["external_organs"]}
        assert set(organs["DirectorApprovalTerminal"]) == {"周志远", "林海峰"}
        assert set(organs["IndependentInspectorTerminal"]) == {"林致远", "徐明哲"}
        assert set(organs["LabSignerTerminal"]) == {"宋知行", "何婉清"}
        assert set(organs["CreditApprovalTerminal"]) == {"李涛", "王建国"}

        # 3) 一键启用 S/4 科目方案后，提交卡片主落页交互指向 S4AccountDeterminationPolicy (S4CFG-001)，而非 CoCostCenter (CC-001)！
        s_ctrl = srv.call_tool(
            "open_session",
            {"runtime_module": rt_path, "db_path": str(db_file), "surface": "role", "role": "S4IntegrationControllerRole", "actor_id": "human:s4_controller_lu", "emit_cards": True},
        )["data"]["session_id"]
        inv_res = srv.call_tool(
            "invoke_action",
            {
                "session_id": s_ctrl,
                "action": "S4UnifiedIntegrationService.initialize_standard_s4_coa_and_obyc",
                "params": {"company_code": "CN10", "fiscal_year": 2026, "period_no": 12},
            },
        )
        assert inv_res["ok"] is True
        cfg_id = inv_res["data"]["result"]["return_value"]["id"]
        inv_card = inv_res.get("card") or inv_res["data"]["card"]
        first_nav = inv_card["interactions"][0]
        assert first_nav["id"] == f"view_after_S4AccountDeterminationPolicy_{cfg_id}", f"Unexpected primary landing: {first_nav}"

        # 4) 建一笔 MM 采购收货（100件 @ 6000 = 600,000）验证联账下拉展示总额 ¥600,000 而非单价 ¥6000，并验证红冲下拉展示来源单号与金额！
        rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
        try:
            mm_comp = rt.osdk(Actor(actor_id="human:mm_compliance_sun", role="MmComplianceRole", rls_tags=dict(UNIFIED_RLS)))
            mm_mgr = rt.osdk(Actor(actor_id="human:mm_manager_wang", role="MmProcurementManagerRole", rls_tags=dict(UNIFIED_RLS)))
            mm_buyer = rt.osdk(Actor(actor_id="human:mm_buyer_chen", role="MmBuyerRole", rls_tags=dict(UNIFIED_RLS)))
            mm_wh = rt.osdk(Actor(actor_id="human:mm_warehouse_zhao", role="MmWarehouseRole", rls_tags=dict(UNIFIED_RLS)))
            mm_pol = mm_comp.services.invoke(
                mm_dom.MmProcurementService, "create_policy", price_tolerance_pct=Decimal("2.00"), large_po_threshold=Decimal("1000000.00")
            ).return_value["内控政策编号"]
            sup_id = mm_mgr.services.invoke(
                mm_dom.MmProcurementService, "register_supplier", name="苏州精工精密合金材料有限公司", credit_limit=Decimal("5000000.00"), bank_account="6222021001888899991"
            ).return_value["供应商编号"]
            mat_id = mm_buyer.services.invoke(
                mm_dom.MmProcurementService, "register_material", material_code="RM-UI-01", name="航空级精密铝合金坯料", standard_price=Decimal("6000.00")
            ).return_value["物料主档编号"]
            po_id = mm_buyer.services.invoke(
                mm_dom.MmProcurementService, "create_purchase_order", supplier_id=sup_id, material_id=mat_id, policy_id=mm_pol, warehouse_code="W01", ordered_qty=100, unit_price=Decimal("6000.00")
            ).return_value["采购订单编号"]
            mm_buyer.services.invoke(mm_dom.MmProcurementService, "submit_purchase_order", po_id=po_id)
            mm_mgr.services.invoke(mm_dom.MmProcurementService, "approve_purchase_order", po_id=po_id)
            gr_id = mm_wh.services.invoke(
                mm_dom.MmProcurementService, "post_goods_receipt", po_id=po_id, quantity=100, accounting_period="2026-12", qc_certificate_no="QC-UI-01"
            ).return_value["收货凭证编号"]
        finally:
            rt.close()

        gr_form = srv.call_tool(
            "dry_run_action",
            {"session_id": s_ctrl, "action": "S4UnifiedIntegrationService.bridge_mm_goods_receipt_to_fi_and_pp", "form_only": True},
        )
        gr_card = gr_form.get("card") or gr_form["data"]["card"]
        gr_opts = gr_card["payload"]["input_schema"]["properties"]["goods_receipt_id"]["x-oo-options"]
        gr_opt = next(o for o in gr_opts if o["value"] == gr_id)
        assert "600000" in gr_opt["label"] or "600,000" in gr_opt["label"], f"收货联账下拉未展示总额: {gr_opt}"

        # 执行收货联账后核验红冲下拉展示来源收货单号与金额
        br_res = srv.call_tool(
            "invoke_action",
            {
                "session_id": s_ctrl,
                "action": "S4UnifiedIntegrationService.bridge_mm_goods_receipt_to_fi_and_pp",
                "params": {"config_id": cfg_id, "goods_receipt_id": gr_id},
            },
        )
        assert br_res["ok"] is True
        lnk_id = br_res["data"]["result"]["return_value"]["联账流水号"]

        rev_form = srv.call_tool(
            "dry_run_action",
            {"session_id": s_ctrl, "action": "S4UnifiedIntegrationService.reverse_integration_link", "form_only": True},
        )
        rev_card = rev_form.get("card") or rev_form["data"]["card"]
        rev_opts = rev_card["payload"]["input_schema"]["properties"]["link_id"]["x-oo-options"]
        rev_opt = next(o for o in rev_opts if o["value"] == lnk_id)
        assert gr_id in rev_opt["label"], f"红冲下拉缺少来源收货单号 {gr_id}: {rev_opt}"
        assert "600000" in rev_opt["label"] or "600,000" in rev_opt["label"], f"红冲下拉缺少金额: {rev_opt}"

        # 执行红字冲销并通过双世界探针验证 MM 暂估台账同步清零且四库 CORROBORATED！
        rev_exec = srv.call_tool(
            "invoke_action",
            {
                "session_id": s_ctrl,
                "action": "S4UnifiedIntegrationService.reverse_integration_link",
                "params": {"link_id": lnk_id, "reason": "测试暂估联账红字冲销"},
            },
        )
        assert rev_exec["ok"] is True
    finally:
        srv.session_manager.close_all()

    rt_chk = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        rt_chk.dispatch_pending()
        probe = build_reconciliation_probe(rt_chk)
        rep = DifferentialFalsifier().evaluate(rt_chk, probe=probe, run_bfs_exploration=False, run_adversarial=False)
        assert rep.verdict == "CORROBORATED", f"Red-reversal reconciliation drift: {rep.counterexamples}"
        assert len(rep.coverage.outbox_failures) == 0
        assert len(rep.coverage.homomorphism_mismatches) == 0
    finally:
        rt_chk.close()


def test_r2_p1_p2_m0_verify_invoice_dropdown_filter_pure_chinese_error_and_public_uscc_card(tmp_path: Path) -> None:
    """R2-P1/P2 运行态与 M0 卡片棘轮回归：红冲采购收货后三单校验/退货/关单下拉自动剔除已冲销订单、直填返回纯中文拦截、公开台纯数字信用尾号不走金额参数、四库+跨模块探针 CORROBORATED。"""
    from openontology.mcp.m0_tools import create_m0_mcp_server

    rt_path = str(Path(__file__).resolve().parents[1] / "runtime" / "erp_s4_unified_runtime.py")
    db_file = tmp_path / "r2_m0_brain.sqlite3"
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "sessions_r2.json")
    try:
        s_ctrl = srv.call_tool(
            "open_session",
            {"runtime_module": rt_path, "db_path": str(db_file), "surface": "role", "role": "S4IntegrationControllerRole", "actor_id": "human:s4_controller_lu", "emit_cards": True},
        )["data"]["session_id"]
        cfg_id = srv.call_tool(
            "invoke_action",
            {
                "session_id": s_ctrl,
                "action": "S4UnifiedIntegrationService.initialize_standard_s4_coa_and_obyc",
                "params": {"company_code": "CN10", "fiscal_year": 2026, "period_no": 12},
            },
        )["data"]["result"]["return_value"]["id"]

        # 搭建采购订单 PO-001（10 件 @ 1000 = 10,000）并收货、搭建带数字尾号 8877 的销售客户
        rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
        try:
            mm_comp = rt.osdk(Actor(actor_id="human:mm_compliance_sun", role="MmComplianceRole", rls_tags=dict(UNIFIED_RLS)))
            mm_mgr = rt.osdk(Actor(actor_id="human:mm_manager_wang", role="MmProcurementManagerRole", rls_tags=dict(UNIFIED_RLS)))
            mm_buyer = rt.osdk(Actor(actor_id="human:mm_buyer_chen", role="MmBuyerRole", rls_tags=dict(UNIFIED_RLS)))
            mm_wh = rt.osdk(Actor(actor_id="human:mm_warehouse_zhao", role="MmWarehouseRole", rls_tags=dict(UNIFIED_RLS)))
            sd_steward = rt.osdk(Actor(actor_id="human:sd_steward_shen", role="SdStewardRole", rls_tags=dict(UNIFIED_RLS)))
            sd_comp = rt.osdk(Actor(actor_id="human:sd_compliance_zheng", role="SdComplianceRole", rls_tags=dict(UNIFIED_RLS)))

            mm_pol = mm_comp.services.invoke(
                mm_dom.MmProcurementService, "create_policy", price_tolerance_pct=Decimal("2.00"), large_po_threshold=Decimal("1000000.00")
            ).return_value["内控政策编号"]
            sup_id = mm_mgr.services.invoke(
                mm_dom.MmProcurementService, "register_supplier", name="长三角精密组件厂", credit_limit=Decimal("3000000.00"), bank_account="6222021001777788881"
            ).return_value["供应商编号"]
            mat_id = mm_buyer.services.invoke(
                mm_dom.MmProcurementService, "register_material", material_code="RM-R2-M0", name="高性能功率模块", standard_price=Decimal("1000.00")
            ).return_value["物料主档编号"]
            po_id = mm_buyer.services.invoke(
                mm_dom.MmProcurementService, "create_purchase_order", supplier_id=sup_id, material_id=mat_id, policy_id=mm_pol, warehouse_code="W01", ordered_qty=10, unit_price=Decimal("1000.00")
            ).return_value["采购订单编号"]
            mm_buyer.services.invoke(mm_dom.MmProcurementService, "submit_purchase_order", po_id=po_id)
            mm_mgr.services.invoke(mm_dom.MmProcurementService, "approve_purchase_order", po_id=po_id)
            gr_id = mm_wh.services.invoke(
                mm_dom.MmProcurementService, "post_goods_receipt", po_id=po_id, quantity=10, accounting_period="2026-12", qc_certificate_no="QC-R2-M0"
            ).return_value["收货凭证编号"]

            cust_id = sd_steward.services.invoke(
                sd_dom.SdSalesService,
                "create_customer",
                customer_name="华东智能装备客户",
                credit_code="91310000MA1XYZ8877",
                bank_account_name="华东智能装备客户",
                requested_credit_limit=Decimal("500000.00"),
            ).return_value["客户编号"]
            sd_comp.services.invoke(sd_dom.SdSalesService, "approve_customer_credit", customer_id=cust_id, approved_credit_limit=Decimal("500000.00"))
        finally:
            rt.close()

        # 联账收货并立即执行跨模块红字冲销
        lnk_id = srv.call_tool(
            "invoke_action",
            {
                "session_id": s_ctrl,
                "action": "S4UnifiedIntegrationService.bridge_mm_goods_receipt_to_fi_and_pp",
                "params": {"config_id": cfg_id, "goods_receipt_id": gr_id},
            },
        )["data"]["result"]["return_value"]["联账流水号"]
        rev_out = srv.call_tool(
            "invoke_action",
            {
                "session_id": s_ctrl,
                "action": "S4UnifiedIntegrationService.reverse_integration_link",
                "params": {"link_id": lnk_id, "reason": "R2 黑盒复现红字冲销一致性"},
            },
        )
        assert rev_out["ok"] is True

        # 1) 财务应付会计表单下拉必须已自动过滤被红冲回滚的采购订单，且直填预演返回纯中文业务拦截（零英文类名/FSM异常）
        s_ap = srv.call_tool(
            "open_session",
            {"runtime_module": rt_path, "db_path": str(db_file), "surface": "role", "role": "MmApAccountantRole", "actor_id": "human:mm_ap_li", "emit_cards": True},
        )["data"]["session_id"]
        iv_form = srv.call_tool(
            "dry_run_action",
            {"session_id": s_ap, "action": "MmProcurementService.verify_invoice", "form_only": True},
        )
        iv_card = iv_form.get("card") or iv_form["data"]["card"]
        iv_opts = iv_card["payload"]["input_schema"]["properties"]["po_id"].get("x-oo-options") or []
        assert all(o["value"] != po_id for o in iv_opts), f"已红冲订单 {po_id} 仍残留于三单发票下拉: {iv_opts}"

        iv_preview = srv.call_tool(
            "dry_run_action",
            {
                "session_id": s_ap,
                "action": "MmProcurementService.verify_invoice",
                "params": {
                    "po_id": po_id,
                    "invoice_no": "VAT-2026-PO002-CHK",
                    "invoice_qty": 10,
                    "invoice_unit_price": "1000.00",
                    "accounting_period": "2026-12",
                },
            },
        )
        assert iv_preview["ok"] is False or iv_preview.get("data", {}).get("ok") is False
        iv_err_card = iv_preview.get("card") or iv_preview.get("data", {}).get("card") or {}
        err_blob = str(iv_preview.get("error") or "") + str(iv_err_card)
        assert "仅已收货且未关闭的采购订单可执行发票三单校验" in err_blob
        for bad_tok in ("MmGrIrLedger", "illegal FSM transition", "'CLOSED' -> 'OPEN'"):
            assert bad_tok not in err_blob, f"向财务人员暴露英文底层技术异常: {err_blob}"

        # 2) 仓库收货员退货下拉 & 采购经理关单下拉也已自动剔除已红冲回滚订单
        s_wh = srv.call_tool(
            "open_session",
            {"runtime_module": rt_path, "db_path": str(db_file), "surface": "role", "role": "MmWarehouseRole", "actor_id": "human:mm_warehouse_zhao", "emit_cards": True},
        )["data"]["session_id"]
        ret_form = srv.call_tool(
            "dry_run_action",
            {"session_id": s_wh, "action": "MmProcurementService.post_return_to_supplier", "form_only": True},
        )
        ret_opts = (ret_form.get("card") or ret_form["data"]["card"])["payload"]["input_schema"]["properties"]["po_id"].get("x-oo-options") or []
        assert all(o["value"] != po_id for o in ret_opts)

        s_mgr = srv.call_tool(
            "open_session",
            {"runtime_module": rt_path, "db_path": str(db_file), "surface": "role", "role": "MmProcurementManagerRole", "actor_id": "human:mm_manager_wang", "emit_cards": True},
        )["data"]["session_id"]
        cls_form = srv.call_tool(
            "dry_run_action",
            {"session_id": s_mgr, "action": "MmProcurementService.close_purchase_order", "form_only": True},
        )
        cls_opts = (cls_form.get("card") or cls_form["data"]["card"])["payload"]["input_schema"]["properties"]["po_id"].get("x-oo-options") or []
        assert all(o["value"] != po_id for o in cls_opts)

        # 3) 对外公开服务台使用 uscc_tail_code="8877" 查询，校验参数名不碰撞金额正则
        s_pub = srv.call_tool(
            "open_session",
            {"runtime_module": rt_path, "db_path": str(db_file), "surface": "public", "actor_id": "external:r2_guest", "emit_cards": True},
        )["data"]["session_id"]
        pub_res = srv.call_tool(
            "call_readonly_service",
            {
                "session_id": s_pub,
                "service": "PublicCustomerOrderPortal",
                "operation": "list_customer_orders",
                "params": {"customer_id": cust_id, "uscc_tail_code": "8877"},
            },
        )
        assert pub_res["ok"] is True
        pub_card = pub_res.get("card") or pub_res["data"]["card"]
        assert pub_card["payload"]["params"].get("uscc_tail_code") == "8877"
        assert "credit_code_last4" not in pub_card["payload"]["params"]
    finally:
        srv.session_manager.close_all()

    # 4) 波普尔四库 + 跨子模块内部账实守恒探针 0 差额 CORROBORATED（大脑与外部 WMS 分仓库存同步归零）
    rt_chk = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        rt_chk.dispatch_pending()
        probe = build_reconciliation_probe(rt_chk)
        rep = DifferentialFalsifier().evaluate(rt_chk, probe=probe, run_bfs_exploration=False, run_adversarial=True)
        assert rep.verdict == "CORROBORATED", f"R2 probe drift: {rep.counterexamples}"
        assert len(rep.coverage.outbox_failures) == 0
        assert len(rep.coverage.homomorphism_mismatches) == 0
        assert rep.adversarial_escapes == 0
        aggs = probe.brain_aggregates(rt_chk)
        assert aggs["mm_wms_stock_qty_total"] == 0
        assert aggs["s4_po_grir_qty_drift_count"] == 0
        assert aggs["s4_wip_credit_inversion_count"] == 0
        assert aggs["s4_bridged_raw_inventory_drift"] == "0.00"
    finally:
        rt_chk.close()
