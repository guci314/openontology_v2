"""SAP S/4HANA 级业财一体化总装纯 PIM 契约与四模块全链路守恒回归测试。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from examples.erp_fi_co.domain import erp_fi_co_domain as fi_dom
from examples.erp_mm.domain import erp_mm_domain as mm_dom
from examples.erp_pp_qm.domain import erp_pp_qm_domain as pp_dom
from examples.erp_s4_unified.domain import erp_s4_unified_domain as dom
from examples.erp_sd.domain import erp_sd_domain as sd_dom
from openontology import Actor
from openontology.distill.compiler import evaluate_pim_gates
from openontology.errors import InvariantError, PermissionDeniedError
from openontology.runtime.engine import OntologyRuntime

UNIFIED_RLS = {
    "ssc_group": fi_dom.DEFAULT_SSC_GROUP,
    "org_code": mm_dom.DEFAULT_ORG_CODE,
    "sales_org": sd_dom.DEFAULT_SALES_ORG,
    "plant_code": pp_dom.DEFAULT_PLANT_CODE,
}


def _sdk(rt: OntologyRuntime, role: str, actor_id: str | None = None) -> any:
    return rt.osdk(Actor(actor_id=actor_id or f"test:{role}", role=role, rls_tags=dict(UNIFIED_RLS)))


def test_pim_gates_and_zero_conflicts_across_all_four_extended_modules() -> None:
    df = Path(__file__).resolve().parents[1] / "domain" / "erp_s4_unified_domain.py"
    snap = evaluate_pim_gates(df, strict_warnings=True, run_falsifier=True)
    assert snap.passed, f"PIM gates failed: violations={snap.pim_violations}, eav={snap.eav_violations}"
    assert snap.pim_violations == []
    assert snap.pim_warnings == []
    assert snap.eav_violations == []
    assert snap.adversarial_escapes == 0
    assert snap.entity_count >= 57
    assert snap.invariant_count >= 31
    assert snap.role_count >= 25


def test_full_s4_end_to_end_make_to_order_procure_produce_deliver_and_clear_zero_drift() -> None:
    """全链路穿行测试：YCOA启用 -> MM采购收货(联账FI+PP) -> PP/QM生产质检结算(联账FI+SD) -> SD发货开票(联账FI) -> MM三单校验(清GR/IR+PPV) -> 银行清账 -> 案卷结案 0.00 守恒。"""
    rt = OntologyRuntime(dom.erp_s4_unified, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        ctrl = _sdk(rt, "S4IntegrationControllerRole", "human:s4_controller_lu")
        mm_comp = _sdk(rt, "MmComplianceRole", "human:mm_compliance_sun")
        mm_mgr = _sdk(rt, "MmProcurementManagerRole", "human:mm_manager_wang")
        mm_buyer = _sdk(rt, "MmBuyerRole", "human:mm_buyer_chen")
        mm_wh = _sdk(rt, "MmWarehouseRole", "human:mm_warehouse_zhao")
        mm_ap = _sdk(rt, "MmApAccountantRole", "human:mm_ap_li")

        pp_comp = _sdk(rt, "ComplianceQualityRole", "human:pp_compliance_wu")
        pp_md = _sdk(rt, "MasterDataAdminRole", "human:pp_masterdata_zhou")
        pp_plan = _sdk(rt, "PlannerRole", "human:pp_planner_chen")
        pp_shop = _sdk(rt, "ShopfloorSupervisorRole", "human:pp_shopfloor_zhao")
        pp_qc = _sdk(rt, "QualityCoordinatorRole", "human:pp_qc_coord_sun")
        pp_wh = _sdk(rt, "WarehouseSupervisorRole", "human:pp_warehouse_wang")
        pp_cost = _sdk(rt, "CostAccountantRole", "human:pp_cost_li")
        qm_insp = _sdk(rt, "IndependentInspectorTerminal", "organ:inspector_lin")

        sd_steward = _sdk(rt, "SdStewardRole", "human:sd_steward_shen")
        sd_comp = _sdk(rt, "SdComplianceRole", "human:sd_compliance_zheng")
        sd_sales = _sdk(rt, "SdSalesRepRole", "human:sd_sales_zhang")
        sd_ful = _sdk(rt, "SdFulfillmentRole", "human:sd_fulfill_zhao")
        sd_bil = _sdk(rt, "SdBillingClerkRole", "human:sd_billing_he")

        # 1) 启用 S/4 标准科目表与 OBYC 自动过账方案（公司 CN10，期间 2026-12）
        init_res = ctrl.services.invoke(
            dom.S4UnifiedIntegrationService,
            "initialize_standard_s4_coa_and_obyc",
            company_code="CN10",
            fiscal_year=2026,
            period_no=12,
        ).return_value
        cfg_id = init_res["id"]
        assert init_res["mapped_account_count"] == 11

        # 2) MM 采购：建政策、供应商、原料、PO（100件 @ 200 = 20,000）-> 批准 -> MIGO收货
        mm_pol = mm_comp.services.invoke(
            mm_dom.MmProcurementService,
            "create_policy",
            price_tolerance_pct=Decimal("2.00"),
            large_po_threshold=Decimal("500000.00"),
        ).return_value["内控政策编号"]
        sup_id = mm_mgr.services.invoke(
            mm_dom.MmProcurementService,
            "register_supplier",
            name="华东特钢供应链有限公司",
            credit_limit=Decimal("5000000.00"),
            bank_account="6222021001888877771",
        ).return_value["供应商编号"]
        mm_mat = mm_buyer.services.invoke(
            mm_dom.MmProcurementService,
            "register_material",
            material_code="RM-TITAN-01",
            name="航天级钛合金坯料",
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
        mm_buyer.services.invoke(mm_dom.MmProcurementService, "submit_purchase_order", po_id=po_id)
        mm_mgr.services.invoke(mm_dom.MmProcurementService, "approve_purchase_order", po_id=po_id)
        gr_id = mm_wh.services.invoke(
            mm_dom.MmProcurementService,
            "post_goods_receipt",
            po_id=po_id,
            quantity=100,
            accounting_period="2026-12",
            qc_certificate_no="QC-RM-001",
        ).return_value["收货凭证编号"]

        # 3) PP 主数据（原料初始库存为 0.00，等待 MM 收货联账同步补库！）
        pp_pol = pp_comp.services.invoke(pp_dom.PpQmService, "create_policy").return_value["policy_id"]
        pp_rm = pp_md.services.invoke(
            pp_dom.PpQmService,
            "create_material",
            material_code="RM-TITAN-01",
            material_name="航天级钛合金坯料",
            material_type="MAT_RAW",
            standard_unit_cost=Decimal("200.00"),
            on_hand_qty=Decimal("0.00"),
        ).return_value["material_id"]
        pp_fg = pp_md.services.invoke(
            pp_dom.PpQmService,
            "create_material",
            material_code="FG-PUMP-900",
            material_name="超高压伺服柱塞泵",
            material_type="MAT_FINISHED",
            standard_unit_cost=Decimal("580.00"),
            on_hand_qty=Decimal("0.00"),
        ).return_value["material_id"]
        bom_id = pp_md.services.invoke(
            pp_dom.PpQmService,
            "create_bom",
            bom_code="BOM-PUMP-900",
            parent_material_id=pp_fg,
            version="V1.0",
            base_qty=Decimal("1.00"),
            std_labor_cost_per_unit=Decimal("100.00"),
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

        # 4) ACID 联账 MM 收货 -> FI (Dr 原材料 20,000 / Cr GR/IR 20,000) + PP 原料库存 0 -> 100！
        mm_br = ctrl.services.invoke(
            dom.S4UnifiedIntegrationService,
            "bridge_mm_goods_receipt_to_fi_and_pp",
            config_id=cfg_id,
            goods_receipt_id=gr_id,
            pp_material_id=pp_rm,
        ).return_value
        assert mm_br["GR/IR暂估变动（元）"] == "20000.00"
        assert pp_md.objects(pp_dom.PpMaterialSpec).get(pp_rm).on_hand_qty == Decimal("100.00")

        # 防重入账红线
        with pytest.raises(InvariantError) as exc_dup:
            ctrl.services.invoke(
                dom.S4UnifiedIntegrationService,
                "bridge_mm_goods_receipt_to_fi_and_pp",
                config_id=cfg_id,
                goods_receipt_id=gr_id,
                pp_material_id=pp_rm,
            )
        assert exc_dup.value.code == "S4_DUPLICATE_INTEGRATION_POSTING"

        # 5) PP/QM 生产闭环：MRP(50台) -> 工单 -> 领料(100件=20,000) -> 报工(人工6,000+制费4,000) -> 独立质检放行50 -> 成品入库(标准29,000) -> 成本结算(差异1,000)
        plo_id = pp_plan.services.invoke(
            pp_dom.PpQmService,
            "run_mrp_net_requirement",
            material_id=pp_fg,
            bom_id=bom_id,
            policy_id=pp_pol,
            demand_source="SO-S4-MTO-001",
            gross_requirement_qty=Decimal("50.00"),
        ).return_value["planned_order_id"]
        mo_id = pp_plan.services.invoke(
            pp_dom.PpQmService,
            "convert_planned_to_production_order",
            planned_order_id=plo_id,
            batch_no="LOT-S4-202512-01",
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
        qm_insp.work_items.start(qiw_id)
        qm_insp.work_items.complete(
            qiw_id,
            resolution="50台全部检验合格放行",
            result_payload={
                "conflict_free_declared": True,
                "relation_hit": False,
                "electronic_signature": "ESIG-LIN-S4-01",
                "release_qty": "50.00",
                "concession_qty": "0.00",
                "scrap_qty": "0.00",
                "conclusion": "50台压力测试与外观全检合格",
            },
        )
        pp_comp.services.invoke(pp_dom.PpQmService, "apply_inspection_verdict", item_id=qiw_id)
        pp_wh.services.invoke(
            pp_dom.PpQmService, "post_finished_goods_receipt", lot_id=lot_id, qty=Decimal("50.00"), receipt_type="RECEIPT_RELEASED"
        )
        cst_rv = pp_cost.services.invoke(
            pp_dom.PpQmService,
            "settle_order_cost",
            order_id=mo_id,
            accounting_period="2026-12",
            efficiency_variance=Decimal("1000.00"),
            variance_explanation="首批次夹具调试效率差异 1000 元",
        ).return_value
        cst_id = cst_rv.settlement_id if hasattr(cst_rv, "settlement_id") else cst_rv["settlement_id"]

        # 6) SD 主数据（可售成品初始库存为 0，等待 PP 完工联账补库！）
        sd_pol = sd_steward.services.invoke(
            sd_dom.SdSalesService, "create_policy", high_value_credit_memo_threshold=Decimal("50000.00")
        ).return_value["政策编号"]
        cust_id = sd_steward.services.invoke(
            sd_dom.SdSalesService,
            "create_customer",
            customer_name="东方重工装备集团",
            credit_code="91310000MA1S4001X8",
            bank_account_name="东方重工装备集团",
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
            sku_code="FG-PUMP-900",
            product_name="超高压伺服柱塞泵",
            list_price=Decimal("1000.00"),
            floor_price=Decimal("900.00"),
            unit_cost=Decimal("580.00"),
            initial_stock=0,
        ).return_value["商品编号"]

        # 7) ACID 联账 PP 完工结算 -> FI (Dr 产成品 29,000 + Dr 差异 1,000 / Cr WIP 30,000) + SD 可售库存 0 -> 50！
        pp_br = ctrl.services.invoke(
            dom.S4UnifiedIntegrationService,
            "bridge_pp_settlement_to_fi_and_sd",
            config_id=cfg_id,
            cost_settlement_id=cst_id,
            sd_product_id=sd_prod,
        ).return_value
        assert pp_br["产成品标准入库（元）"] == "29000.00"
        assert pp_br["生产差异及废损（元）"] == "1000.00"
        assert pp_br["同步SD可售库存数量"] == 50
        assert sd_steward.objects(sd_dom.SdProduct).get(sd_prod).on_hand_qty == 50

        # 8) SD 销售订单(50台 @ 1,000 = 50,000) -> 立项全链案卷 -> 交货拣配 -> PGI(成本29,000) -> 开蓝票(50,000)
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

        # ACID 联账 SD 发货与开票 -> FI (Dr COGS 29,000 / Cr 产成品 29,000; Dr 应收 50,000 / Cr 收入 50,000) + FI AR 未清项
        sd_br = ctrl.services.invoke(
            dom.S4UnifiedIntegrationService,
            "bridge_sd_pgi_and_billing_to_fi_ar",
            config_id=cfg_id,
            delivery_id=dn_id,
            invoice_id=sd_inv_id,
            case_id=case_id,
        ).return_value
        ar_oi_id = sd_br["生成FI应收未清项"]
        assert sd_br["结转主营成本（元）"] == "29000.00"
        assert sd_br["确认含税应收（元）"] == "50000.00"

        # 9) MM 三单发票校验（100件 @ 202.00 = 20,200，+1% 在2%容差内，PPV=+200）-> ACID 联账 FI AP 并清零 GR/IR！
        iv_id = mm_ap.services.invoke(
            mm_dom.MmProcurementService,
            "verify_invoice",
            po_id=po_id,
            invoice_no="FP-S4-20251201",
            invoice_qty=100,
            invoice_unit_price=Decimal("202.00"),
            accounting_period="2026-12",
        ).return_value["发票校验单号"]
        iv_br = ctrl.services.invoke(
            dom.S4UnifiedIntegrationService,
            "bridge_mm_invoice_to_fi_ap",
            config_id=cfg_id,
            invoice_verification_id=iv_id,
            case_id=case_id,
        ).return_value
        ap_oi_id = iv_br["生成FI应付未清项"]
        assert iv_br["清减GR/IR金额（元）"] == "20000.00"
        assert iv_br["采购价差PPV（元）"] == "200.00"
        assert iv_br["确认应付金额（元）"] == "20200.00"

        # 10) 红线验证：应收/应付尚未清账前，严禁提前结案全链案卷！
        with pytest.raises(InvariantError) as exc_early:
            ctrl.services.invoke(dom.S4UnifiedIntegrationService, "close_value_chain_case", case_id=case_id)
        assert exc_early.value.code == "S4_CASE_AR_NOT_CLEARED"

        # 11) 银行回单清账 AR(50,000) 与 AP(20,200) -> 结案全链案卷！
        ctrl.services.invoke(
            dom.S4UnifiedIntegrationService,
            "clear_unified_open_item_with_bank",
            config_id=cfg_id,
            open_item_id=ar_oi_id,
            bank_receipt_no="BR-S4-AR-001",
            clearing_amount=Decimal("50000.00"),
        )
        # 仅清完 AR、AP 未清时仍严禁结案
        with pytest.raises(InvariantError) as exc_ap:
            ctrl.services.invoke(dom.S4UnifiedIntegrationService, "close_value_chain_case", case_id=case_id)
        assert exc_ap.value.code == "S4_CASE_AP_NOT_CLEARED"

        ctrl.services.invoke(
            dom.S4UnifiedIntegrationService,
            "clear_unified_open_item_with_bank",
            config_id=cfg_id,
            open_item_id=ap_oi_id,
            bank_receipt_no="BR-S4-AP-001",
            clearing_amount=Decimal("20200.00"),
        )
        cls_res = ctrl.services.invoke(dom.S4UnifiedIntegrationService, "close_value_chain_case", case_id=case_id).return_value
        assert cls_res["案卷状态"] == "业财清账已结案"

        # 12) 终极守恒核对：全公司借贷差额 == 0.00，GR/IR == 0.00，原材料与在制品双平衡，累计差异 == 1200.00，7 笔联账全闭环且事件名全中文！
        audit = ctrl.services.invoke(
            dom.S4UnifiedIntegrationService, "query_s4_trial_balance_and_chain_audit", company_code="CN10"
        )
        assert audit["借贷试算差额（元）"] == "0.00"
        assert audit["跨模块GR/IR暂估净余额（元）"] == "0.00"
        assert audit["总账原材料存货净额（元）"] == "0.00"
        assert audit["采购分仓库存账面总值（元）"] == "0.00"
        assert audit["总账与分仓原材料差额（元）"] == "0.00"
        assert audit["在制品科目借贷净余额（元）"] == "0.00"
        assert "账实完全一致" in audit["跨模块库存与在制品守恒状态"]
        assert audit["累计采购及生产差异（元）"] == "1200.00"
        assert audit["生效业财联账总笔数"] == 7
        assert audit["已结案全链案卷数"] == 1
        # 核验联账台账同步库存物料编号完整回填（采购收货、生产完工、销售发货、销售开票）
        all_links = {x.event_type: x for x in ctrl.objects(dom.S4IntegrationPostingLink).where(status="POSTED").all()}
        assert all_links["MM_MIGO_GR"].synced_material_id == pp_rm
        assert all_links["PP_SETTLEMENT_101"].synced_material_id == sd_prod
        assert all_links["SD_PGI_COGS"].synced_material_id == sd_prod
        assert all_links["SD_BILLING_AR"].synced_material_id == sd_prod
        # 核验采购分仓库存已随生产领料清零，总账在制品借贷相等无倒挂
        mm_stocks = mm_wh.objects(mm_dom.MmWarehouseStock).all()
        assert all(s.on_hand_qty == 0 and s.stock_value == Decimal("0.00") for s in mm_stocks)
        wip_acc = ctrl.objects(fi_dom.FiAccount).where(company_code="CN10", account_code="500101").all()[0]
        assert wip_acc.debit_balance == Decimal("30000.00") and wip_acc.credit_balance == Decimal("30000.00")
        by_ev = audit["各事件联账笔数"]
        assert "生产完工与差异结算" in by_ev and by_ev["生产完工与差异结算"] == 1
        for raw_code in (
            "MM_MIGO_GR",
            "MM_MIRO_IV",
            "PP_SETTLEMENT_101",
            "SD_PGI_COGS",
            "SD_BILLING_AR",
            "SD_AR_BANK_CLEAR",
            "MM_AP_BANK_CLEAR",
        ):
            assert raw_code not in by_ev, f"英文事件代码 {raw_code} 泄露至试算汇总页"
        # 子模块台账同步结清断言
        assert sd_bil.objects(sd_dom.SdInvoice).get(sd_inv_id).status == "CLOSED"
        assert sd_steward.objects(sd_dom.SdCustomer).get(cust_id).billed_exposure == Decimal("0.00")
        mm_ap_rows = mm_ap.objects(mm_dom.MmPayableLedger).where(invoice_id=iv_id).all()
        assert len(mm_ap_rows) == 1 and mm_ap_rows[0].status == "PAID" and mm_ap_rows[0].balance == Decimal("0.00")
        assert ctrl.objects(fi_dom.FiOpenItem).get(ar_oi_id).status == "CLOSED"
        assert ctrl.objects(fi_dom.FiOpenItem).get(ap_oi_id).status == "CLOSED"
        assert pp_plan.objects(pp_dom.PpReservation).get(rsv_id).status == "RSV_CLEARED"

        # 13) 越权隔离：一线销售员严禁调用业财总装联账服务
        with pytest.raises(PermissionDeniedError):
            sd_sales.services.invoke(dom.S4UnifiedIntegrationService, "initialize_standard_s4_coa_and_obyc")
    finally:
        rt.close()


def test_s4_negative_guards_red_reversal_cancel_and_retire() -> None:
    """逆向红线测试：超容差冻结发票禁入账、红字冲销联账镜像守恒、案卷取消与方案废止。"""
    rt = OntologyRuntime(dom.erp_s4_unified, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        ctrl = _sdk(rt, "S4IntegrationControllerRole", "human:s4_controller_lu")
        mm_comp = _sdk(rt, "MmComplianceRole", "human:mm_compliance_sun")
        mm_mgr = _sdk(rt, "MmProcurementManagerRole", "human:mm_manager_wang")
        mm_buyer = _sdk(rt, "MmBuyerRole", "human:mm_buyer_chen")
        mm_wh = _sdk(rt, "MmWarehouseRole", "human:mm_warehouse_zhao")
        mm_ap = _sdk(rt, "MmApAccountantRole", "human:mm_ap_li")

        cfg_id = ctrl.services.invoke(
            dom.S4UnifiedIntegrationService, "initialize_standard_s4_coa_and_obyc"
        ).return_value["id"]

        mm_pol = mm_comp.services.invoke(
            mm_dom.MmProcurementService, "create_policy", price_tolerance_pct=Decimal("2.00")
        ).return_value["内控政策编号"]
        sup_id = mm_mgr.services.invoke(
            mm_dom.MmProcurementService,
            "register_supplier",
            name="华南精密配件厂",
            credit_limit=Decimal("2000000.00"),
            bank_account="6222021001777766661",
        ).return_value["供应商编号"]
        mat_id = mm_buyer.services.invoke(
            mm_dom.MmProcurementService,
            "register_material",
            material_code="RM-BOLT-02",
            name="高强钛螺栓",
            standard_price=Decimal("100.00"),
        ).return_value["物料主档编号"]
        po_id = mm_buyer.services.invoke(
            mm_dom.MmProcurementService,
            "create_purchase_order",
            supplier_id=sup_id,
            material_id=mat_id,
            policy_id=mm_pol,
            warehouse_code="W01",
            ordered_qty=50,
            unit_price=Decimal("100.00"),
        ).return_value["采购订单编号"]
        mm_buyer.services.invoke(mm_dom.MmProcurementService, "submit_purchase_order", po_id=po_id)
        mm_mgr.services.invoke(mm_dom.MmProcurementService, "approve_purchase_order", po_id=po_id)
        gr_id = mm_wh.services.invoke(
            mm_dom.MmProcurementService,
            "post_goods_receipt",
            po_id=po_id,
            quantity=50,
            accounting_period="2026-12",
            qc_certificate_no="QC-NEG-01",
        ).return_value["收货凭证编号"]

        # 超容差发票（+10% > 2%）被 MM 冻结 -> 强行联账 FI 必须被拒！
        iv_blk = mm_ap.services.invoke(
            mm_dom.MmProcurementService,
            "verify_invoice",
            po_id=po_id,
            invoice_no="FP-OVER-TOL-01",
            invoice_qty=50,
            invoice_unit_price=Decimal("110.00"),
            accounting_period="2026-12",
            director_actor_id="organ:mm_director_zhou",
        ).return_value["发票校验单号"]
        with pytest.raises(InvariantError) as exc_blk:
            ctrl.services.invoke(
                dom.S4UnifiedIntegrationService,
                "bridge_mm_invoice_to_fi_ap",
                config_id=cfg_id,
                invoice_verification_id=iv_blk,
            )
        assert exc_blk.value.code == "S4_MM_INVOICE_NOT_POSTED"

        # 联账收货后再红字冲销 -> GR/IR 恢复 0.00 且总账试算仍 0.00！
        lnk_id = ctrl.services.invoke(
            dom.S4UnifiedIntegrationService,
            "bridge_mm_goods_receipt_to_fi_and_pp",
            config_id=cfg_id,
            goods_receipt_id=gr_id,
        ).return_value["联账流水号"]
        rev_res = ctrl.services.invoke(
            dom.S4UnifiedIntegrationService,
            "reverse_integration_link",
            link_id=lnk_id,
            reason="收货批次错挂公司代码，红字冲销重录",
        ).return_value
        assert rev_res["联账状态"] == "已红字冲销"
        # 对应 MM 货到票未到暂估台账、采购订单与分仓库存原子级同步回滚，无残留挂账与虚增库存
        grir_rows = mm_ap.objects(mm_dom.MmGrIrLedger).where(po_id=po_id).all()
        assert len(grir_rows) == 1
        assert grir_rows[0].open_balance == Decimal("0.00")
        assert grir_rows[0].status == "CLEARED"
        po_after = mm_buyer.objects(mm_dom.MmPurchaseOrder).get(po_id)
        assert po_after.status == "APPROVED" and po_after.returned_qty == 50
        stk_rows = mm_wh.objects(mm_dom.MmWarehouseStock).where(material_id=mat_id).all()
        assert len(stk_rows) == 1 and stk_rows[0].on_hand_qty == 0 and stk_rows[0].stock_value == Decimal("0.00")

        audit = ctrl.services.invoke(
            dom.S4UnifiedIntegrationService, "query_s4_trial_balance_and_chain_audit", company_code="CN10"
        )
        assert audit["借贷试算差额（元）"] == "0.00"
        assert audit["跨模块GR/IR暂估净余额（元）"] == "0.00"

        # 废止旧方案后禁止再用于过账
        ret = ctrl.services.invoke(
            dom.S4UnifiedIntegrationService, "retire_account_determination", config_id=cfg_id
        ).return_value
        assert ret["方案状态"] == "已废止"
    finally:
        rt.close()


def test_r1_p1_mto_case_closure_blocks_unsettled_or_unlinked_production_order() -> None:
    """R1-P1 棘轮回归：绑定生产工单的全链案卷，在工单未质检放行结算、或已结算但未完成 PP→FI/SD 联账前，严禁提前财务结案。"""
    rt = OntologyRuntime(dom.erp_s4_unified, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        ctrl = _sdk(rt, "S4IntegrationControllerRole", "human:s4_controller_lu")
        pp_comp = _sdk(rt, "ComplianceQualityRole", "human:pp_compliance_wu")
        pp_md = _sdk(rt, "MasterDataAdminRole", "human:pp_masterdata_zhou")
        pp_plan = _sdk(rt, "PlannerRole", "human:pp_planner_chen")
        pp_shop = _sdk(rt, "ShopfloorSupervisorRole", "human:pp_shopfloor_zhao")
        pp_qc = _sdk(rt, "QualityCoordinatorRole", "human:pp_qc_coord_sun")
        pp_wh = _sdk(rt, "WarehouseSupervisorRole", "human:pp_warehouse_wang")
        pp_cost = _sdk(rt, "CostAccountantRole", "human:pp_cost_li")
        qm_insp = _sdk(rt, "IndependentInspectorTerminal", "organ:inspector_xu")

        sd_steward = _sdk(rt, "SdStewardRole", "human:sd_steward_shen")
        sd_comp = _sdk(rt, "SdComplianceRole", "human:sd_compliance_zheng")
        sd_sales = _sdk(rt, "SdSalesRepRole", "human:sd_sales_zhang")
        sd_ful = _sdk(rt, "SdFulfillmentRole", "human:sd_fulfill_zhao")
        sd_bil = _sdk(rt, "SdBillingClerkRole", "human:sd_billing_he")

        cfg_id = ctrl.services.invoke(
            dom.S4UnifiedIntegrationService, "initialize_standard_s4_coa_and_obyc"
        ).return_value["id"]

        # 搭建生产工单至「已完工待检」但未质检放行结算
        pp_pol = pp_comp.services.invoke(pp_dom.PpQmService, "create_policy").return_value["policy_id"]
        pp_rm = pp_md.services.invoke(
            pp_dom.PpQmService,
            "create_material",
            material_code="RM-R1-01",
            material_name="精密合金毛坯",
            material_type="MAT_RAW",
            standard_unit_cost=Decimal("100.00"),
            on_hand_qty=Decimal("20.00"),
        ).return_value["material_id"]
        pp_fg = pp_md.services.invoke(
            pp_dom.PpQmService,
            "create_material",
            material_code="FG-R1-01",
            material_name="航空涡轮叶片",
            material_type="MAT_FINISHED",
            standard_unit_cost=Decimal("300.00"),
            on_hand_qty=Decimal("0.00"),
        ).return_value["material_id"]
        bom_id = pp_md.services.invoke(
            pp_dom.PpQmService,
            "create_bom",
            bom_code="BOM-R1-01",
            parent_material_id=pp_fg,
            version="V1.0",
            base_qty=Decimal("1.00"),
            std_labor_cost_per_unit=Decimal("100.00"),
            std_overhead_cost_per_unit=Decimal("100.00"),
        ).return_value["bom_id"]
        pp_md.services.invoke(
            pp_dom.PpQmService, "add_bom_line", bom_id=bom_id, component_material_id=pp_rm, qty_per_base=Decimal("1.00")
        )
        pp_md.services.invoke(pp_dom.PpQmService, "activate_bom", bom_id=bom_id)
        plo_id = pp_plan.services.invoke(
            pp_dom.PpQmService,
            "run_mrp_net_requirement",
            material_id=pp_fg,
            bom_id=bom_id,
            policy_id=pp_pol,
            demand_source="SO-R1-GUARD",
            gross_requirement_qty=Decimal("10.00"),
        ).return_value["planned_order_id"]
        mo_id = pp_plan.services.invoke(
            pp_dom.PpQmService,
            "convert_planned_to_production_order",
            planned_order_id=plo_id,
            batch_no="BATCH-R1-GUARD-01",
            accounting_period="2026-12",
        ).return_value["order_id"]
        rsv_id = pp_plan.services.invoke(pp_dom.PpQmService, "release_production_order", order_id=mo_id).return_value[
            "reservation_ids"
        ][0]
        pp_shop.services.invoke(
            pp_dom.PpQmService, "issue_material", order_id=mo_id, reservation_id=rsv_id, qty=Decimal("10.00")
        )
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
            requires_lab_report=False,
        ).return_value["lot_id"]

        # 销售侧绕过生产先建期初库存发货、开票并全额清账应收（复现 R1-P1 漏洞路径）
        sd_pol = sd_steward.services.invoke(sd_dom.SdSalesService, "create_policy").return_value["政策编号"]
        cust_id = sd_steward.services.invoke(
            sd_dom.SdSalesService,
            "create_customer",
            customer_name="上海航发测试集团",
            credit_code="91310000MA1R1001X1",
            bank_account_name="上海航发测试集团",
            requested_credit_limit=Decimal("500000.00"),
        ).return_value["客户编号"]
        sd_comp.services.invoke(
            sd_dom.SdSalesService, "approve_customer_credit", customer_id=cust_id, approved_credit_limit=Decimal("500000.00")
        )
        sd_prod = sd_steward.services.invoke(
            sd_dom.SdSalesService,
            "create_product",
            sku_code="FG-R1-01",
            product_name="航空涡轮叶片",
            list_price=Decimal("500.00"),
            floor_price=Decimal("450.00"),
            unit_cost=Decimal("300.00"),
            initial_stock=10,
        ).return_value["商品编号"]
        so_id = sd_sales.services.invoke(
            sd_dom.SdSalesService,
            "create_sales_order",
            policy_id=sd_pol,
            customer_id=cust_id,
            product_id=sd_prod,
            ordered_qty=10,
            unit_price=Decimal("500.00"),
        ).return_value["销售订单号"]
        case_id = ctrl.services.invoke(
            dom.S4UnifiedIntegrationService,
            "open_value_chain_case",
            config_id=cfg_id,
            sales_order_id=so_id,
            production_order_id=mo_id,
        ).return_value["全链案卷号"]
        dn_id = sd_ful.services.invoke(sd_dom.SdSalesService, "create_delivery", order_id=so_id, planned_qty=10).return_value["交货单号"]
        sd_ful.services.invoke(sd_dom.SdSalesService, "confirm_wms_pick", delivery_id=dn_id, picked_qty=10)
        pgi_id = sd_ful.services.invoke(sd_dom.SdSalesService, "post_goods_issue", delivery_id=dn_id).return_value["发货过账凭证号"]
        sd_inv_id = sd_bil.services.invoke(sd_dom.SdSalesService, "create_invoice", pgi_id=pgi_id, invoice_qty=10).return_value["蓝字发票号"]
        ar_oi_id = ctrl.services.invoke(
            dom.S4UnifiedIntegrationService,
            "bridge_sd_pgi_and_billing_to_fi_ar",
            config_id=cfg_id,
            delivery_id=dn_id,
            invoice_id=sd_inv_id,
            case_id=case_id,
        ).return_value["生成FI应收未清项"]
        ctrl.services.invoke(
            dom.S4UnifiedIntegrationService,
            "clear_unified_open_item_with_bank",
            config_id=cfg_id,
            open_item_id=ar_oi_id,
            bank_receipt_no="BR-R1-GUARD-01",
            clearing_amount=Decimal("5000.00"),
        )

        # 红线 1：关联工单仍在「已完工待检」时强行结案，必须坚决拦截！
        with pytest.raises(InvariantError) as exc_mo:
            ctrl.services.invoke(dom.S4UnifiedIntegrationService, "close_value_chain_case", case_id=case_id)
        assert exc_mo.value.code == "S4_CASE_MO_NOT_SETTLED"
        assert "已完工待检" in str(exc_mo.value)

        # 完成独立质检放行、成品入库与工单成本结算，但尚未执行 PP->FI/SD 联账
        qiw_id = pp_qc.services.invoke(
            pp_dom.PpQmService, "dispatch_inspection_lot", lot_id=lot_id, inspector_actor_id="organ:inspector_xu"
        ).return_value["work_item_id"]
        qm_insp.work_items.start(qiw_id)
        qm_insp.work_items.complete(
            qiw_id,
            resolution="全检合格放行",
            result_payload={
                "conflict_free_declared": True,
                "relation_hit": False,
                "electronic_signature": "ESIG-XU-R1-01",
                "release_qty": "10.00",
                "concession_qty": "0.00",
                "scrap_qty": "0.00",
                "conclusion": "尺寸与金相合格",
            },
        )
        pp_comp.services.invoke(pp_dom.PpQmService, "apply_inspection_verdict", item_id=qiw_id)
        pp_wh.services.invoke(
            pp_dom.PpQmService, "post_finished_goods_receipt", lot_id=lot_id, qty=Decimal("10.00"), receipt_type="RECEIPT_RELEASED"
        )
        cst_rv = pp_cost.services.invoke(
            pp_dom.PpQmService, "settle_order_cost", order_id=mo_id, accounting_period="2026-12"
        ).return_value
        cst_id = cst_rv.settlement_id if hasattr(cst_rv, "settlement_id") else cst_rv["settlement_id"]

        # 红线 2：工单已成本结算但尚未执行「生产完工与差异结算」跨模块联账时，仍须拦截！
        with pytest.raises(InvariantError) as exc_unlinked:
            ctrl.services.invoke(dom.S4UnifiedIntegrationService, "close_value_chain_case", case_id=case_id)
        assert exc_unlinked.value.code == "S4_CASE_MO_SETTLEMENT_NOT_LINKED"

        # 执行 PP->FI/SD 联账后准予结案，且产成品存货科目 140501 借贷守恒无负余额
        ctrl.services.invoke(
            dom.S4UnifiedIntegrationService,
            "bridge_pp_settlement_to_fi_and_sd",
            config_id=cfg_id,
            cost_settlement_id=cst_id,
            sd_product_id=sd_prod,
        )
        cls_res = ctrl.services.invoke(dom.S4UnifiedIntegrationService, "close_value_chain_case", case_id=case_id).return_value
        assert cls_res["案卷状态"] == "业财清账已结案"
        fg_acc = ctrl.objects(fi_dom.FiAccount).where(company_code="CN10", account_code="140501").all()[0]
        assert fg_acc.debit_balance >= fg_acc.credit_balance
    finally:
        rt.close()


def test_r2_p1_mm_gr_red_reversal_atomic_sync_zero_split_brain_and_no_english_fsm_error() -> None:
    """R2-P1 棘轮回归：跨模块红冲采购收货联账原子回滚总账/暂估/分仓库存/采购订单/车间原料池，阻断重复退货与违规关单，且三单发票校验零英文底层状态机报错。"""
    rt = OntologyRuntime(dom.erp_s4_unified, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        ctrl = _sdk(rt, "S4IntegrationControllerRole", "human:s4_controller_lu")
        mm_comp = _sdk(rt, "MmComplianceRole", "human:mm_compliance_sun")
        mm_mgr = _sdk(rt, "MmProcurementManagerRole", "human:mm_manager_wang")
        mm_buyer = _sdk(rt, "MmBuyerRole", "human:mm_buyer_chen")
        mm_wh = _sdk(rt, "MmWarehouseRole", "human:mm_warehouse_zhao")
        mm_ap = _sdk(rt, "MmApAccountantRole", "human:mm_ap_li")
        pp_md = _sdk(rt, "MasterDataAdminRole", "human:pp_masterdata_zhou")

        cfg_id = ctrl.services.invoke(
            dom.S4UnifiedIntegrationService, "initialize_standard_s4_coa_and_obyc"
        ).return_value["id"]
        mm_pol = mm_comp.services.invoke(
            mm_dom.MmProcurementService,
            "create_policy",
            price_tolerance_pct=Decimal("2.00"),
            large_po_threshold=Decimal("1000000.00"),
        ).return_value["内控政策编号"]
        sup_id = mm_mgr.services.invoke(
            mm_dom.MmProcurementService,
            "register_supplier",
            name="华东精密伺服核心材料厂",
            credit_limit=Decimal("5000000.00"),
            bank_account="6222021001999900001",
        ).return_value["供应商编号"]
        mm_mat = mm_buyer.services.invoke(
            mm_dom.MmProcurementService,
            "register_material",
            material_code="RM-SERVO-R2",
            name="高性能功率模块",
            standard_price=Decimal("1000.00"),
        ).return_value["物料主档编号"]
        pp_rm = pp_md.services.invoke(
            pp_dom.PpQmService,
            "create_material",
            material_code="RM-SERVO-R2",
            material_name="高性能功率模块",
            material_type="MAT_RAW",
            standard_unit_cost=Decimal("1000.00"),
            on_hand_qty=Decimal("0.00"),
        ).return_value["material_id"]

        # 1) PO-001 收货 600 件（60万）并联账
        po1 = mm_buyer.services.invoke(
            mm_dom.MmProcurementService,
            "create_purchase_order",
            supplier_id=sup_id,
            material_id=mm_mat,
            policy_id=mm_pol,
            warehouse_code="W01",
            ordered_qty=600,
            unit_price=Decimal("1000.00"),
        ).return_value["采购订单编号"]
        mm_buyer.services.invoke(mm_dom.MmProcurementService, "submit_purchase_order", po_id=po1)
        mm_mgr.services.invoke(mm_dom.MmProcurementService, "approve_purchase_order", po_id=po1)
        gr1 = mm_wh.services.invoke(
            mm_dom.MmProcurementService,
            "post_goods_receipt",
            po_id=po1,
            quantity=600,
            accounting_period="2026-12",
            qc_certificate_no="QC-R2-001",
        ).return_value["收货凭证编号"]
        ctrl.services.invoke(
            dom.S4UnifiedIntegrationService,
            "bridge_mm_goods_receipt_to_fi_and_pp",
            config_id=cfg_id,
            goods_receipt_id=gr1,
            pp_material_id=pp_rm,
        )

        # 2) PO-002 收货 10 件（1万）并联账 -> 总分仓库存 610 件 / 610,000.00 元
        po2 = mm_buyer.services.invoke(
            mm_dom.MmProcurementService,
            "create_purchase_order",
            supplier_id=sup_id,
            material_id=mm_mat,
            policy_id=mm_pol,
            warehouse_code="W01",
            ordered_qty=10,
            unit_price=Decimal("1000.00"),
        ).return_value["采购订单编号"]
        mm_buyer.services.invoke(mm_dom.MmProcurementService, "submit_purchase_order", po_id=po2)
        mm_mgr.services.invoke(mm_dom.MmProcurementService, "approve_purchase_order", po_id=po2)
        gr2 = mm_wh.services.invoke(
            mm_dom.MmProcurementService,
            "post_goods_receipt",
            po_id=po2,
            quantity=10,
            accounting_period="2026-12",
            qc_certificate_no="QC-R2-002",
        ).return_value["收货凭证编号"]
        lnk2 = ctrl.services.invoke(
            dom.S4UnifiedIntegrationService,
            "bridge_mm_goods_receipt_to_fi_and_pp",
            config_id=cfg_id,
            goods_receipt_id=gr2,
            pp_material_id=pp_rm,
        ).return_value["联账流水号"]

        # 3) 红字冲销 PO-002 收货联账 -> 五方（总账/暂估/分仓库存/采购订单/车间原料池）原子同步回滚
        rev_res = ctrl.services.invoke(
            dom.S4UnifiedIntegrationService,
            "reverse_integration_link",
            link_id=lnk2,
            reason="测试红字冲销采购收货联账原子同步回滚",
        ).return_value
        assert rev_res["联账状态"] == "已红字冲销"
        assert "同步回滚采购订单" in rev_res and "同步扣减分仓库存" in rev_res

        po2_obj = mm_buyer.objects(mm_dom.MmPurchaseOrder).get(po2)
        assert po2_obj.status == "APPROVED"
        assert po2_obj.received_qty == 10 and po2_obj.returned_qty == 10 and po2_obj.invoiced_qty == 0

        grir2 = mm_ap.objects(mm_dom.MmGrIrLedger).where(po_id=po2).all()[0]
        assert grir2.status == "CLEARED"
        assert grir2.returned_qty == 10 and grir2.open_balance == Decimal("0.00")

        stk = mm_wh.objects(mm_dom.MmWarehouseStock).where(warehouse_code="W01", material_id=mm_mat).all()[0]
        assert stk.on_hand_qty == 600 and stk.stock_value == Decimal("600000.00")
        assert pp_md.objects(pp_dom.PpMaterialSpec).get(pp_rm).on_hand_qty == Decimal("600.00")

        raw_acc = ctrl.objects(fi_dom.FiAccount).where(company_code="CN10", account_code="140301").all()[0]
        assert raw_acc.debit_balance - raw_acc.credit_balance == Decimal("600000.00")

        audit = ctrl.services.invoke(
            dom.S4UnifiedIntegrationService, "query_s4_trial_balance_and_chain_audit", company_code="CN10"
        )
        assert audit["借贷试算差额（元）"] == "0.00"
        assert audit["总账原材料存货净额（元）"] == "600000.00"
        assert audit["采购分仓库存账面总值（元）"] == "600000.00"
        assert audit["总账与分仓原材料差额（元）"] == "0.00"

        # 4) 对已红冲的 PO-002 发起三单发票校验 -> 必须纯中文拦截，严禁暴露英文类名或 FSM 异常！
        with pytest.raises(InvariantError) as exc_iv:
            mm_ap.services.invoke(
                mm_dom.MmProcurementService,
                "verify_invoice",
                po_id=po2,
                invoice_no="VAT-2026-PO002-CHK",
                invoice_qty=10,
                invoice_unit_price=Decimal("1000.00"),
                accounting_period="2026-12",
            )
        assert exc_iv.value.code == "IV_PO_STAGE_INVALID"
        err_msg = str(exc_iv.value)
        for forbidden in ("MmGrIrLedger", "illegal FSM transition", "CLOSED", "OPEN"):
            assert forbidden not in err_msg, f"泄露底层英文技术报错: {err_msg}"

        # 5) 仓库退货与采购经理关单均清晰中文拦截，不再出现「订单显示0退货却报超退货」的矛盾死锁
        with pytest.raises(InvariantError) as exc_ret:
            mm_wh.services.invoke(
                mm_dom.MmProcurementService,
                "post_return_to_supplier",
                po_id=po2,
                quantity=1,
                reason="尝试二次退货",
            )
        assert exc_ret.value.code == "RETURN_PO_STAGE_INVALID"
        with pytest.raises(InvariantError) as exc_cls:
            mm_mgr.services.invoke(mm_dom.MmProcurementService, "close_purchase_order", po_id=po2)
        assert exc_cls.value.code == "CLOSE_PO_STAGE_INVALID"

        # 6) 已红冲的原收货单 GR-002 严禁被再次联账制造账实分裂
        with pytest.raises(InvariantError) as exc_rebridge:
            ctrl.services.invoke(
                dom.S4UnifiedIntegrationService,
                "bridge_mm_goods_receipt_to_fi_and_pp",
                config_id=cfg_id,
                goods_receipt_id=gr2,
                pp_material_id=pp_rm,
            )
        assert exc_rebridge.value.code == "S4_GR_ALREADY_REVERSED"

        # 7) PO-002 已恢复为「已批准执行」，重新办理收货过账可无缝闭环（CLEARED -> OPEN 合法跃迁）
        gr2_new = mm_wh.services.invoke(
            mm_dom.MmProcurementService,
            "post_goods_receipt",
            po_id=po2,
            quantity=10,
            accounting_period="2026-12",
            qc_certificate_no="QC-R2-002-RE",
        ).return_value["收货凭证编号"]
        assert mm_buyer.objects(mm_dom.MmPurchaseOrder).get(po2).status == "FULLY_RECEIVED"
        assert mm_ap.objects(mm_dom.MmGrIrLedger).where(po_id=po2).all()[0].status == "OPEN"
        ctrl.services.invoke(
            dom.S4UnifiedIntegrationService,
            "bridge_mm_goods_receipt_to_fi_and_pp",
            config_id=cfg_id,
            goods_receipt_id=gr2_new,
            pp_material_id=pp_rm,
        )
        assert mm_wh.objects(mm_dom.MmWarehouseStock).where(warehouse_code="W01", material_id=mm_mat).all()[0].on_hand_qty == 610

        # 8) 分次收货场景：PO-003 订购 20，分两次各收 10，前 10 已开票，红冲后 10 后订单回到部分收货、再开票被纯中文拦截！
        po3 = mm_buyer.services.invoke(
            mm_dom.MmProcurementService,
            "create_purchase_order",
            supplier_id=sup_id,
            material_id=mm_mat,
            policy_id=mm_pol,
            warehouse_code="W01",
            ordered_qty=20,
            unit_price=Decimal("1000.00"),
        ).return_value["采购订单编号"]
        mm_buyer.services.invoke(mm_dom.MmProcurementService, "submit_purchase_order", po_id=po3)
        mm_mgr.services.invoke(mm_dom.MmProcurementService, "approve_purchase_order", po_id=po3)
        gr3a = mm_wh.services.invoke(
            mm_dom.MmProcurementService, "post_goods_receipt", po_id=po3, quantity=10, accounting_period="2026-12", qc_certificate_no="QC-3A"
        ).return_value["收货凭证编号"]
        gr3b = mm_wh.services.invoke(
            mm_dom.MmProcurementService, "post_goods_receipt", po_id=po3, quantity=10, accounting_period="2026-12", qc_certificate_no="QC-3B"
        ).return_value["收货凭证编号"]
        ctrl.services.invoke(dom.S4UnifiedIntegrationService, "bridge_mm_goods_receipt_to_fi_and_pp", config_id=cfg_id, goods_receipt_id=gr3a)
        lnk3b = ctrl.services.invoke(dom.S4UnifiedIntegrationService, "bridge_mm_goods_receipt_to_fi_and_pp", config_id=cfg_id, goods_receipt_id=gr3b).return_value["联账流水号"]
        mm_ap.services.invoke(
            mm_dom.MmProcurementService,
            "verify_invoice",
            po_id=po3,
            invoice_no="VAT-PO3-PART1",
            invoice_qty=10,
            invoice_unit_price=Decimal("1000.00"),
            accounting_period="2026-12",
        )
        ctrl.services.invoke(dom.S4UnifiedIntegrationService, "reverse_integration_link", link_id=lnk3b, reason="第二批多收红冲")
        assert mm_buyer.objects(mm_dom.MmPurchaseOrder).get(po3).status == "PARTIALLY_RECEIVED"
        assert mm_ap.objects(mm_dom.MmGrIrLedger).where(po_id=po3).all()[0].status == "CLEARED"
        with pytest.raises(InvariantError) as exc_p3:
            mm_ap.services.invoke(
                mm_dom.MmProcurementService,
                "verify_invoice",
                po_id=po3,
                invoice_no="VAT-PO3-OVER",
                invoice_qty=1,
                invoice_unit_price=Decimal("1000.00"),
                accounting_period="2026-12",
            )
        assert exc_p3.value.code == "INVOICE_QTY_EXCEEDS_NET_GR"
        assert "MmGrIrLedger" not in str(exc_p3.value) and "illegal FSM" not in str(exc_p3.value)
    finally:
        rt.close()


def test_r2_p2_wip_absorption_cross_code_mm_stock_sync_and_public_uscc_param_guard() -> None:
    """R2-P2 棘轮回归：MM/PP 物料编码命名不同时仍沿联账图谱同步扣减分仓库存并归集 WIP 消除贷方倒挂；公开查询校验码参数名免疫金额正则。"""
    import inspect
    import re

    # 1) 静态护栏：PublicCustomerOrderPortal 参数名不得触发前端金额正则，必须命中编码文本正则
    money_re = re.compile(r"(?:amount|price|credit|balance|limit|fee|cost|paid|allocated|subtotal|revenue|tariff|refund|budget|debit)", re.I)
    code_re = re.compile(r"(?:^id$|_id$|^code$|_code$|^no$|_no$|account|phone|mobile|iban|card|zip|postal)", re.I)
    svc_spec = dom.erp_s4_unified.services["PublicCustomerOrderPortal"]
    for op_name in ("list_customer_orders", "list_customer_invoices"):
        sig = inspect.signature(svc_spec.operations[op_name].fn)
        assert "credit_code_last4" not in sig.parameters
        assert "uscc_tail_code" in sig.parameters
        assert not money_re.search("uscc_tail_code")
        assert code_re.search("uscc_tail_code")

    # 2) 动态验证：MM 编码与 PP 编码不同，领料与报工后联账仍精确扣减 MM 分仓库存且原材料/在制品净额均为 0.00
    rt = OntologyRuntime(dom.erp_s4_unified, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        ctrl = _sdk(rt, "S4IntegrationControllerRole", "human:s4_controller_lu")
        mm_comp = _sdk(rt, "MmComplianceRole", "human:mm_compliance_sun")
        mm_mgr = _sdk(rt, "MmProcurementManagerRole", "human:mm_manager_wang")
        mm_buyer = _sdk(rt, "MmBuyerRole", "human:mm_buyer_chen")
        mm_wh = _sdk(rt, "MmWarehouseRole", "human:mm_warehouse_zhao")
        pp_comp = _sdk(rt, "ComplianceQualityRole", "human:pp_compliance_wu")
        pp_md = _sdk(rt, "MasterDataAdminRole", "human:pp_masterdata_zhou")
        pp_plan = _sdk(rt, "PlannerRole", "human:pp_planner_chen")
        pp_shop = _sdk(rt, "ShopfloorSupervisorRole", "human:pp_shopfloor_zhao")
        pp_qc = _sdk(rt, "QualityCoordinatorRole", "human:pp_qc_coord_sun")
        pp_wh = _sdk(rt, "WarehouseSupervisorRole", "human:pp_warehouse_wang")
        pp_cost = _sdk(rt, "CostAccountantRole", "human:pp_cost_li")
        qm_insp = _sdk(rt, "IndependentInspectorTerminal", "organ:inspector_xu")
        sd_steward = _sdk(rt, "SdStewardRole", "human:sd_steward_shen")
        sd_comp = _sdk(rt, "SdComplianceRole", "human:sd_compliance_zheng")

        cfg_id = ctrl.services.invoke(
            dom.S4UnifiedIntegrationService, "initialize_standard_s4_coa_and_obyc"
        ).return_value["id"]
        mm_pol = mm_comp.services.invoke(mm_dom.MmProcurementService, "create_policy").return_value["内控政策编号"]
        sup_id = mm_mgr.services.invoke(
            mm_dom.MmProcurementService, "register_supplier", name="苏南特材", credit_limit=Decimal("2000000.00")
        ).return_value["供应商编号"]
        mm_mat = mm_buyer.services.invoke(
            mm_dom.MmProcurementService, "register_material", material_code="MM-RAW-DIFF-01", name="特种功率芯片", standard_price=Decimal("500.00")
        ).return_value["物料主档编号"]
        po_id = mm_buyer.services.invoke(
            mm_dom.MmProcurementService,
            "create_purchase_order",
            supplier_id=sup_id,
            material_id=mm_mat,
            policy_id=mm_pol,
            warehouse_code="W01",
            ordered_qty=40,
            unit_price=Decimal("500.00"),
        ).return_value["采购订单编号"]
        mm_buyer.services.invoke(mm_dom.MmProcurementService, "submit_purchase_order", po_id=po_id)
        mm_mgr.services.invoke(mm_dom.MmProcurementService, "approve_purchase_order", po_id=po_id)
        gr_id = mm_wh.services.invoke(
            mm_dom.MmProcurementService, "post_goods_receipt", po_id=po_id, quantity=40, accounting_period="2026-12", qc_certificate_no="QC-DIFF"
        ).return_value["收货凭证编号"]

        pp_pol = pp_comp.services.invoke(pp_dom.PpQmService, "create_policy").return_value["policy_id"]
        pp_rm = pp_md.services.invoke(
            pp_dom.PpQmService,
            "create_material",
            material_code="PP-CHIP-ALIAS-99",
            material_name="车间功率芯片料号",
            material_type="MAT_RAW",
            standard_unit_cost=Decimal("500.00"),
            on_hand_qty=Decimal("0.00"),
        ).return_value["material_id"]
        pp_fg = pp_md.services.invoke(
            pp_dom.PpQmService,
            "create_material",
            material_code="PP-FG-DRIVE-01",
            material_name="伺服驱动器整机",
            material_type="MAT_FINISHED",
            standard_unit_cost=Decimal("1200.00"),
            on_hand_qty=Decimal("0.00"),
        ).return_value["material_id"]
        bom_id = pp_md.services.invoke(
            pp_dom.PpQmService,
            "create_bom",
            bom_code="BOM-DRV-01",
            parent_material_id=pp_fg,
            version="V1.0",
            base_qty=Decimal("1.00"),
            std_labor_cost_per_unit=Decimal("120.00"),
            std_overhead_cost_per_unit=Decimal("80.00"),
        ).return_value["bom_id"]
        pp_md.services.invoke(pp_dom.PpQmService, "add_bom_line", bom_id=bom_id, component_material_id=pp_rm, qty_per_base=Decimal("2.00"))
        pp_md.services.invoke(pp_dom.PpQmService, "activate_bom", bom_id=bom_id)

        ctrl.services.invoke(
            dom.S4UnifiedIntegrationService,
            "bridge_mm_goods_receipt_to_fi_and_pp",
            config_id=cfg_id,
            goods_receipt_id=gr_id,
            pp_material_id=pp_rm,
        )

        plo = pp_plan.services.invoke(
            pp_dom.PpQmService,
            "run_mrp_net_requirement",
            material_id=pp_fg,
            bom_id=bom_id,
            policy_id=pp_pol,
            demand_source="SO-DIFF",
            gross_requirement_qty=Decimal("20.00"),
        ).return_value["planned_order_id"]
        mo = pp_plan.services.invoke(
            pp_dom.PpQmService, "convert_planned_to_production_order", planned_order_id=plo, batch_no="LOT-DIFF-01", accounting_period="2026-12"
        ).return_value["order_id"]
        rsv = pp_plan.services.invoke(pp_dom.PpQmService, "release_production_order", order_id=mo).return_value["reservation_ids"][0]
        pp_shop.services.invoke(pp_dom.PpQmService, "issue_material", order_id=mo, reservation_id=rsv, qty=Decimal("40.00"))
        pp_shop.services.invoke(
            pp_dom.PpQmService,
            "report_operation",
            order_id=mo,
            reported_qty=Decimal("20.00"),
            labor_hours=Decimal("40.00"),
            labor_cost=Decimal("2400.00"),
            overhead_cost=Decimal("1600.00"),
            accounting_period="2026-12",
        )
        lot = pp_shop.services.invoke(
            pp_dom.PpQmService,
            "complete_production_order",
            order_id=mo,
            completed_qty=Decimal("20.00"),
            device_calibrated_until=datetime.now(timezone.utc) + timedelta(days=90),
            requires_lab_report=False,
        ).return_value["lot_id"]
        qiw = pp_qc.services.invoke(pp_dom.PpQmService, "dispatch_inspection_lot", lot_id=lot, inspector_actor_id="organ:inspector_xu").return_value["work_item_id"]
        qm_insp.work_items.start(qiw)
        qm_insp.work_items.complete(
            qiw,
            resolution="合格放行",
            result_payload={
                "conflict_free_declared": True,
                "relation_hit": False,
                "electronic_signature": "ESIG-XU-DIFF",
                "release_qty": "20.00",
                "concession_qty": "0.00",
                "scrap_qty": "0.00",
                "conclusion": "全检通过",
            },
        )
        pp_comp.services.invoke(pp_dom.PpQmService, "apply_inspection_verdict", item_id=qiw)
        pp_wh.services.invoke(pp_dom.PpQmService, "post_finished_goods_receipt", lot_id=lot, qty=Decimal("20.00"), receipt_type="RECEIPT_RELEASED")
        cst_rv = pp_cost.services.invoke(pp_dom.PpQmService, "settle_order_cost", order_id=mo, accounting_period="2026-12").return_value
        cst_id = cst_rv.settlement_id if hasattr(cst_rv, "settlement_id") else cst_rv["settlement_id"]

        sd_prod = sd_steward.services.invoke(
            sd_dom.SdSalesService,
            "create_product",
            sku_code="PP-FG-DRIVE-01",
            product_name="伺服驱动器整机",
            list_price=Decimal("1800.00"),
            floor_price=Decimal("1500.00"),
            unit_cost=Decimal("1200.00"),
            initial_stock=0,
        ).return_value["商品编号"]
        pp_br = ctrl.services.invoke(
            dom.S4UnifiedIntegrationService,
            "bridge_pp_settlement_to_fi_and_sd",
            config_id=cfg_id,
            cost_settlement_id=cst_id,
            sd_product_id=sd_prod,
        ).return_value
        assert pp_br["同步扣减MM分仓原料数量"] == 40
        assert pp_br["同步SD可售库存数量"] == 20

        # 验证不同物料编码仍被精准扣减至 0，且原材料、在制品、人工制费三方守恒
        stk = mm_wh.objects(mm_dom.MmWarehouseStock).where(material_id=mm_mat).all()[0]
        assert stk.on_hand_qty == 0 and stk.stock_value == Decimal("0.00")
        raw_acc = ctrl.objects(fi_dom.FiAccount).where(company_code="CN10", account_code="140301").all()[0]
        wip_acc = ctrl.objects(fi_dom.FiAccount).where(company_code="CN10", account_code="500101").all()[0]
        mfg_acc = ctrl.objects(fi_dom.FiAccount).where(company_code="CN10", account_code="221101").all()[0]
        assert raw_acc.debit_balance == Decimal("20000.00") and raw_acc.credit_balance == Decimal("20000.00")
        assert wip_acc.debit_balance == Decimal("24000.00") and wip_acc.credit_balance == Decimal("24000.00")
        assert mfg_acc.credit_balance == Decimal("4000.00")

        # 顺便验证公开客户查询台凭纯数字尾号 8877 正常查验
        cust_id = sd_steward.services.invoke(
            sd_dom.SdSalesService,
            "create_customer",
            customer_name="数字尾号核验测试客户",
            credit_code="91310000MA1ABC8877",
            bank_account_name="数字尾号核验测试客户",
            requested_credit_limit=Decimal("100000.00"),
        ).return_value["客户编号"]
        sd_comp.services.invoke(sd_dom.SdSalesService, "approve_customer_credit", customer_id=cust_id, approved_credit_limit=Decimal("100000.00"))
        pub_sdk = rt.osdk(Actor(actor_id="external:guest", role="__public__", rls_tags={}, unmasked=False))
        orders = pub_sdk.services.invoke(
            dom.PublicCustomerOrderPortal,
            "list_customer_orders",
            customer_id=cust_id,
            uscc_tail_code="8877",
        )
        assert isinstance(orders, list)
    finally:
        rt.close()
