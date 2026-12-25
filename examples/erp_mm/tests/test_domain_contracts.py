"""企业物料管理、采购与三单校验（ERP MM）纯 PIM 契约、法定红线与职责分离确定性回归套件。"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from examples.erp_mm.domain.erp_mm_domain import (
    DEFAULT_ORG_CODE,
    MmAuditAlertWorkItem,
    MmDirectorApprovalWorkItem,
    MmGoodsReceipt,
    MmGrIrLedger,
    MmInvoiceVerification,
    MmMaterial,
    MmPayableLedger,
    MmPolicy,
    MmProcurementService,
    MmPurchaseOrder,
    MmSupplier,
    MmSupplierPortalService,
    MmWarehouseStock,
    erp_mm,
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

DOMAIN_FILE = Path(__file__).resolve().parent.parent / "domain" / "erp_mm_domain.py"
ORG_RLS = {"org_code": DEFAULT_ORG_CODE}


def _actor(role: str, actor_id: str | None = None, *, org: str | None = DEFAULT_ORG_CODE) -> Actor:
    rls = {"org_code": org} if org is not None else {}
    return Actor(actor_id=actor_id or f"test:{role}", role=role, rls_tags=rls)


def test_pim_gates_and_anti_eav_clean() -> None:
    snap = evaluate_pim_gates(DOMAIN_FILE, strict_warnings=True, run_falsifier=True)
    assert snap.pim_gate_ok, f"PIM violations: {snap.pim_violations}"
    assert not snap.pim_warnings, f"PIM warnings: {snap.pim_warnings}"
    assert not snap.eav_violations, f"EAV violations: {snap.eav_violations}"
    assert snap.adversarial_escapes == 0
    assert snap.dirty_external_writes == 0
    assert snap.passed


def test_differential_falsifier_zero_unauthorized_escapes() -> None:
    rt = OntologyRuntime(erp_mm, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        rep = DifferentialFalsifier(max_bfs_waves=2, max_bfs_steps=25).evaluate(
            rt, run_bfs_exploration=True, run_adversarial=True
        )
        assert rep.adversarial_escapes == 0
        assert rep.dirty_external_writes == 0
        assert not [ce for ce in rep.counterexamples if ce.severity == "P0"]
    finally:
        rt.close()


def test_policy_statutory_redlines_and_retire() -> None:
    rt = OntologyRuntime(erp_mm, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        comp = rt.osdk(_actor("MmComplianceRole"))
        pol_id = comp.services.invoke(
            MmProcurementService,
            "create_policy",
            price_tolerance_pct=Decimal("2.00"),
            large_po_threshold=Decimal("500000.00"),
            split_po_window_days=30,
        ).return_value["内控政策编号"]

        with pytest.raises(InvariantError) as exc_price:
            comp.services.invoke(
                MmProcurementService, "update_policy", policy_id=pol_id, price_tolerance_pct=Decimal("6.50")
            )
        assert exc_price.value.code == "POLICY_PRICE_TOLERANCE_VIOLATION"

        with pytest.raises(InvariantError) as exc_qty:
            comp.services.invoke(
                MmProcurementService, "update_policy", policy_id=pol_id, qty_tolerance_pct=Decimal("1.00")
            )
        assert exc_qty.value.code == "POLICY_QTY_TOLERANCE_VIOLATION"

        with pytest.raises(InvariantError) as exc_thr:
            comp.services.invoke(
                MmProcurementService,
                "update_policy",
                policy_id=pol_id,
                large_po_threshold=Decimal("5000000.00"),
            )
        assert exc_thr.value.code == "POLICY_THRESHOLD_VIOLATION"

        with pytest.raises(InvariantError) as exc_dir:
            comp.services.invoke(
                MmProcurementService, "update_policy", policy_id=pol_id, require_director_approval=False
            )
        assert exc_dir.value.code == "POLICY_DIRECTOR_APPROVAL_LOCKED"

        with pytest.raises(InvariantError) as exc_neg:
            comp.services.invoke(
                MmProcurementService, "update_policy", policy_id=pol_id, allow_negative_stock=True
            )
        assert exc_neg.value.code == "POLICY_NEGATIVE_STOCK_FORBIDDEN"

        comp.services.invoke(MmProcurementService, "retire_policy", policy_id=pol_id)
        with pytest.raises(InvariantError) as exc_ret:
            comp.services.invoke(
                MmProcurementService, "update_policy", policy_id=pol_id, price_tolerance_pct=Decimal("1.00")
            )
        assert exc_ret.value.code == "POLICY_RETIRED"
    finally:
        rt.close()


def test_full_lifecycle_return_grir_conservation_and_stock_transfer() -> None:
    """覆盖采购退货冲减 GR/IR、分仓库存非负、分仓调拨、三单校验、应付暂挂与分期付款全周期。"""
    rt = OntologyRuntime(erp_mm, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        comp = rt.osdk(_actor("MmComplianceRole"))
        mgr = rt.osdk(_actor("MmProcurementManagerRole"))
        buyer = rt.osdk(_actor("MmBuyerRole"))
        wh = rt.osdk(_actor("MmWarehouseRole"))
        ap = rt.osdk(_actor("MmApAccountantRole"))

        pol_id = comp.services.invoke(MmProcurementService, "create_policy").return_value["内控政策编号"]
        sup_id = mgr.services.invoke(
            MmProcurementService,
            "register_supplier",
            name="华东精密铸造有限公司",
            credit_limit=Decimal("2000000.00"),
            bank_account="6222021001888877776",
        ).return_value["供应商编号"]
        mat_id = buyer.services.invoke(
            MmProcurementService,
            "register_material",
            material_code="RM-320",
            name="精密合金棒材",
            unit="件",
            standard_price=Decimal("30.00"),
        ).return_value["物料主档编号"]

        # Masked bank account & side-channel protection
        sup_row = buyer.objects(MmSupplier).get(sup_id)
        assert sup_row is not None and sup_row.bank_account_secret == "***"
        with pytest.raises(SideChannelViolationError):
            buyer.objects(MmSupplier).where(bank_account_secret__contains="6222").all()
        with pytest.raises(SideChannelViolationError):
            buyer.objects(MmSupplier).order_by("bank_account_secret").all()

        # Create & approve PO: 500 * 30.00 = 15,000.00
        po_id = buyer.services.invoke(
            MmProcurementService,
            "create_purchase_order",
            supplier_id=sup_id,
            material_id=mat_id,
            policy_id=pol_id,
            warehouse_code="W01",
            ordered_qty=500,
            unit_price=Decimal("30.00"),
        ).return_value["采购订单编号"]
        buyer.services.invoke(MmProcurementService, "submit_purchase_order", po_id=po_id)
        mgr.services.invoke(MmProcurementService, "approve_purchase_order", po_id=po_id)

        # QC gate blocks uninspected or defective receipt
        with pytest.raises(InvariantError) as exc_qc:
            wh.services.invoke(
                MmProcurementService,
                "post_goods_receipt",
                po_id=po_id,
                quantity=500,
                qc_passed=False,
                qc_certificate_no="",
            )
        assert exc_qc.value.code == "QC_GATE_FAILED"

        # MIGO receipt 500 -> W01 stock = 500, GR/IR = 15,000.00
        gr_res = wh.services.invoke(
            MmProcurementService,
            "post_goods_receipt",
            po_id=po_id,
            quantity=500,
            accounting_period="2026-11",
            qc_passed=True,
            qc_certificate_no="QC-20261120-01",
        ).return_value
        assert gr_res["分仓当前在库数量"] == 500
        assert gr_res["货到票未到暂估未清余额（元）"] == "15,000.00"

        # MIGO return 50 -> W01 stock = 450, GR/IR = 13,500.00
        ret_res = wh.services.invoke(
            MmProcurementService,
            "post_return_to_supplier",
            po_id=po_id,
            quantity=50,
            accounting_period="2026-11",
            reason="50件表面镀层缺陷退货",
        ).return_value
        assert ret_res["分仓当前在库数量"] == 450
        assert ret_res["货到票未到暂估未清余额（元）"] == "13,500.00"
        assert ret_res["采购订单状态"] == "部分收货"

        # Stock transfer W01 -> W02 (100 units) & non-negative guard (400 > 350 blocked!)
        trf_res = wh.services.invoke(
            MmProcurementService,
            "post_stock_transfer",
            material_id=mat_id,
            from_warehouse="W01",
            to_warehouse="W02",
            quantity=100,
        ).return_value
        assert trf_res["调出分仓剩余数量"] == 350
        assert trf_res["调入分仓当前数量"] == 100

        with pytest.raises(InvariantError) as exc_neg_stk:
            wh.services.invoke(
                MmProcurementService,
                "post_stock_transfer",
                material_id=mat_id,
                from_warehouse="W01",
                to_warehouse="W02",
                quantity=400,
            )
        assert exc_neg_stk.value.code == "STOCK_INSUFFICIENT"

        # Over-quantity invoice (460 > 450 net received) blocked!
        with pytest.raises(InvariantError) as exc_qty_over:
            ap.services.invoke(
                MmProcurementService,
                "verify_invoice",
                po_id=po_id,
                invoice_no="FP-20261202-BAD",
                invoice_qty=460,
                invoice_unit_price=Decimal("30.00"),
                accounting_period="2026-12",
            )
        assert exc_qty_over.value.code == "INVOICE_QTY_EXCEEDS_NET_GR"

        # Exact 450-unit MIRO invoice clears GR/IR to 0.00, PPV = 0.00, Payable = 13,500.00
        iv_res = ap.services.invoke(
            MmProcurementService,
            "verify_invoice",
            po_id=po_id,
            invoice_no="FP-20261202-001",
            invoice_qty=450,
            invoice_unit_price=Decimal("30.00"),
            accounting_period="2026-12",
        ).return_value
        assert iv_res["校验状态"] == "已过账清减"
        assert iv_res["采购价格差异（元）"] == "0.00"
        assert iv_res["货到票未到暂估未清余额（元）"] == "0.00"
        ap_id = iv_res["应付分录编号"]

        # Duplicate invoice_no blocked
        with pytest.raises(InvariantError) as exc_dup_inv:
            ap.services.invoke(
                MmProcurementService,
                "verify_invoice",
                po_id=po_id,
                invoice_no="FP-20261202-001",
                invoice_qty=1,
                invoice_unit_price=Decimal("30.00"),
            )
        assert exc_dup_inv.value.code == "DUPLICATE_INVOICE_NO"

        # Short-close PO after GR/IR is cleared
        mgr.services.invoke(MmProcurementService, "close_purchase_order", po_id=po_id)
        assert buyer.objects(MmPurchaseOrder).get(po_id).status == "CLOSED"
        assert buyer.objects(MmGrIrLedger).filter(po_id=po_id)[0].status == "CLOSED"

        # Cancel on closed PO is blocked
        with pytest.raises(InvariantError) as exc_cancel:
            buyer.services.invoke(MmProcurementService, "cancel_purchase_order", po_id=po_id)
        assert exc_cancel.value.code == "CANCEL_NOT_ALLOWED"

        # Compliance holds payable -> payment blocked -> release hold -> pay in 2 installments -> PAID
        comp.services.invoke(MmProcurementService, "hold_payable", payable_id=ap_id, reason="复核发票附件原件")
        with pytest.raises(InvariantError) as exc_hold:
            ap.services.invoke(MmProcurementService, "pay_payable", payable_id=ap_id, pay_amount=Decimal("5000.00"))
        assert exc_hold.value.code == "PAYABLE_ON_HOLD"

        comp.services.invoke(MmProcurementService, "release_payable_hold", payable_id=ap_id)
        part_pay = ap.services.invoke(
            MmProcurementService, "pay_payable", payable_id=ap_id, pay_amount=Decimal("5000.00")
        ).return_value
        assert part_pay["应付状态"] == "待付款"
        ap.services.invoke(MmProcurementService, "pay_payable", payable_id=ap_id, pay_amount=Decimal("8500.00"))
        assert ap.objects(MmPayableLedger).get(ap_id).status == "PAID"

        # Duplicate payment after PAID blocked
        with pytest.raises(InvariantError) as exc_repay:
            ap.services.invoke(MmProcurementService, "pay_payable", payable_id=ap_id, pay_amount=Decimal("1.00"))
        assert exc_repay.value.code == "PAYABLE_ALREADY_PAID"

        # Public portal works cleanly with empty rls_tags
        pub = rt.osdk(Actor(actor_id="public:sup_visitor", role="__public__", rls_tags={}))
        pub_orders = pub.services.invoke(MmSupplierPortalService, "list_supplier_orders", supplier_id=sup_id)
        pub_payables = pub.services.invoke(MmSupplierPortalService, "list_supplier_payables", supplier_id=sup_id)
        assert len(pub_orders) == 1 and pub_orders[0]["订单状态"] == "已清账关闭"
        assert len(pub_payables) == 1 and pub_payables[0]["状态"] == "已付讫"
    finally:
        rt.close()


def test_cross_period_partial_gr_and_partial_invoice_clearing() -> None:
    """覆盖跨期部分收货暂估与分次发票清减（保留剩余挂账余额且 11 月凭证不变）。"""
    rt = OntologyRuntime(erp_mm, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        comp = rt.osdk(_actor("MmComplianceRole"))
        mgr = rt.osdk(_actor("MmProcurementManagerRole"))
        buyer = rt.osdk(_actor("MmBuyerRole"))
        wh = rt.osdk(_actor("MmWarehouseRole"))
        ap = rt.osdk(_actor("MmApAccountantRole"))

        pol_id = comp.services.invoke(MmProcurementService, "create_policy").return_value["内控政策编号"]
        sup_id = mgr.services.invoke(MmProcurementService, "register_supplier", name="苏南包装科技有限公司").return_value["供应商编号"]
        mat_id = buyer.services.invoke(
            MmProcurementService, "register_material", material_code="PK-210", name="工业防潮包装箱", standard_price=Decimal("10.00")
        ).return_value["物料主档编号"]

        po_id = buyer.services.invoke(
            MmProcurementService,
            "create_purchase_order",
            supplier_id=sup_id,
            material_id=mat_id,
            policy_id=pol_id,
            warehouse_code="W02",
            ordered_qty=1000,
            unit_price=Decimal("10.00"),
        ).return_value["采购订单编号"]
        buyer.services.invoke(MmProcurementService, "submit_purchase_order", po_id=po_id)
        mgr.services.invoke(MmProcurementService, "approve_purchase_order", po_id=po_id)

        gr_id = wh.services.invoke(
            MmProcurementService,
            "post_goods_receipt",
            po_id=po_id,
            quantity=800,
            accounting_period="2026-11",
            qc_certificate_no="QC-1130-01",
        ).return_value["收货凭证编号"]

        # 12月部分开票 600 只 -> 清减 6,000，保留 2,000 挂账
        iv1 = ap.services.invoke(
            MmProcurementService,
            "verify_invoice",
            po_id=po_id,
            invoice_no="FP-20261205-01",
            invoice_qty=600,
            invoice_unit_price=Decimal("10.00"),
            accounting_period="2026-12",
        ).return_value
        assert iv1["货到票未到暂估未清余额（元）"] == "2,000.00"
        assert wh.objects(MmGoodsReceipt).get(gr_id).accounting_period == "2026-11"
        assert wh.objects(MmGrIrLedger).filter(po_id=po_id)[0].status == "OPEN"

        # 试图再开票 300 只 (> 剩余 200 只) -> 硬拦截
        with pytest.raises(InvariantError) as exc_over:
            ap.services.invoke(
                MmProcurementService,
                "verify_invoice",
                po_id=po_id,
                invoice_no="FP-20261206-BAD",
                invoice_qty=300,
                invoice_unit_price=Decimal("10.00"),
                accounting_period="2026-12",
            )
        assert exc_over.value.code == "INVOICE_QTY_EXCEEDS_NET_GR"

        # 再开票 200 只 -> 挂账清零
        iv2 = ap.services.invoke(
            MmProcurementService,
            "verify_invoice",
            po_id=po_id,
            invoice_no="FP-20261206-02",
            invoice_qty=200,
            invoice_unit_price=Decimal("10.00"),
            accounting_period="2026-12",
        ).return_value
        assert iv2["货到票未到暂估未清余额（元）"] == "0.00"
        assert wh.objects(MmGrIrLedger).filter(po_id=po_id)[0].status == "CLEARED"
    finally:
        rt.close()


def test_split_po_over_tolerance_invoice_director_personal_isolation_and_supplier_freeze() -> None:
    """覆盖拆单 30 日合并拦截、超容差发票冻结与总监实名隔离、供应商冻结四环节阻断与双人解冻。"""
    rt = OntologyRuntime(erp_mm, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        comp = rt.osdk(_actor("MmComplianceRole", "human:compliance_sun"))
        mgr = rt.osdk(_actor("MmProcurementManagerRole", "human:manager_wang"))
        buyer = rt.osdk(_actor("MmBuyerRole", "human:buyer_chen"))
        wh = rt.osdk(_actor("MmWarehouseRole", "human:warehouse_zhao"))
        ap = rt.osdk(_actor("MmApAccountantRole", "human:ap_li"))
        dir_zhou = rt.osdk(Actor(actor_id="organ:director_zhou", role="DirectorApprovalTerminal", rls_tags=ORG_RLS))
        dir_lin = rt.osdk(Actor(actor_id="organ:director_lin", role="DirectorApprovalTerminal", rls_tags=ORG_RLS))

        pol_id = comp.services.invoke(
            MmProcurementService,
            "create_policy",
            price_tolerance_pct=Decimal("2.00"),
            large_po_threshold=Decimal("500000.00"),
            split_po_window_days=30,
        ).return_value["内控政策编号"]
        sup_id = mgr.services.invoke(
            MmProcurementService,
            "register_supplier",
            name="长三角特种金属有限公司",
            credit_limit=Decimal("3000000.00"),
        ).return_value["供应商编号"]
        mat_id = buyer.services.invoke(
            MmProcurementService, "register_material", material_code="RM-710", name="高纯度特种钢锭", standard_price=Decimal("80.00")
        ).return_value["物料主档编号"]

        # 1) Split PO: first PO 300,000 (< 500,000) goes to manager; second PO 300,000 triggers SPLIT_PO!
        po1 = buyer.services.invoke(
            MmProcurementService,
            "create_purchase_order",
            supplier_id=sup_id,
            material_id=mat_id,
            policy_id=pol_id,
            ordered_qty=3750,
            unit_price=Decimal("80.00"),
        ).return_value["采购订单编号"]
        assert buyer.services.invoke(MmProcurementService, "submit_purchase_order", po_id=po1).return_value["订单状态"] == "待经理审批"
        mgr.services.invoke(MmProcurementService, "approve_purchase_order", po_id=po1)

        po2 = buyer.services.invoke(
            MmProcurementService,
            "create_purchase_order",
            supplier_id=sup_id,
            material_id=mat_id,
            policy_id=pol_id,
            ordered_qty=3750,
            unit_price=Decimal("80.00"),
        ).return_value["采购订单编号"]
        sub2 = buyer.services.invoke(
            MmProcurementService,
            "submit_purchase_order",
            po_id=po2,
            director_actor_id="organ:director_zhou",
        ).return_value
        assert sub2["订单状态"] == "待总监特批"
        assert sub2["特批类别"] == "疑似拆单合并超阈值特批"
        wi_po2 = sub2["总监特批工单号"]
        assert sub2["内控预警工单号"] is not None

        # Manager CANNOT bypass director approval
        with pytest.raises(InvariantError) as exc_mgr_bypass:
            mgr.services.invoke(MmProcurementService, "approve_purchase_order", po_id=po2)
        assert exc_mgr_bypass.value.code == "PO_NOT_SUBMITTED"

        # Personal real-name isolation: organ:director_lin CANNOT start organ:director_zhou's approval WorkItem!
        with pytest.raises(PermissionDeniedError):
            dir_lin.work_items.start(wi_po2)

        dir_zhou.work_items.start(wi_po2)
        dir_zhou.work_items.complete(
            wi_po2,
            resolution="拆单属实但生产急需，特批放行",
            result_payload={"approved": True, "comment": "核验产线计划属实，特批放行"},
        )
        comp.services.invoke(MmProcurementService, "apply_director_approval_receipt", item_id=wi_po2)
        po2_obj = buyer.objects(MmPurchaseOrder).get(po2)
        assert po2_obj.status == "APPROVED"
        assert po2_obj.approved_by == "organ:director_zhou"

        # 2) Over-tolerance invoice (+4% vs 2% limit): BLOCKED_FOR_PAYMENT, GR/IR untouched, 0 payables!
        wh.services.invoke(MmProcurementService, "post_goods_receipt", po_id=po1, quantity=200, qc_certificate_no="QC-710")
        iv_blk = ap.services.invoke(
            MmProcurementService,
            "verify_invoice",
            po_id=po1,
            invoice_no="FP-OVER-01",
            invoice_qty=200,
            invoice_unit_price=Decimal("83.20"),
            director_actor_id="organ:director_zhou",
        ).return_value
        assert iv_blk["校验状态"] == "超容差冻结待批"
        assert iv_blk["采购价格差异（元）"] == "640.00"
        assert ap.objects(MmPayableLedger).filter(po_id=po1) == []
        assert ap.objects(MmGrIrLedger).filter(po_id=po1)[0].open_balance == Decimal("16000.00")

        # Director approves blocked invoice -> compliance applies receipt -> GR/IR cleared & PPV booked!
        wi_iv = iv_blk["总监特批工单号"]
        dir_zhou.work_items.start(wi_iv)
        dir_zhou.work_items.complete(
            wi_iv,
            resolution="原料涨价属实，同意特批解冻",
            result_payload={"approved": True, "comment": "同意承担640元价格差异"},
        )
        app_res = comp.services.invoke(MmProcurementService, "apply_director_approval_receipt", item_id=wi_iv).return_value
        assert app_res["校验状态"] == "已过账清减"
        ap_id = app_res["应付分录编号"]
        assert ap.objects(MmGrIrLedger).filter(po_id=po1)[0].open_balance == Decimal("0.00")
        assert ap.objects(MmPayableLedger).get(ap_id).payable_amount == Decimal("16640.00")

        # 3) Supplier freeze blocks create PO, submit draft PO, GR receipt, MIRO invoice, AND payment!
        draft_po = buyer.services.invoke(
            MmProcurementService,
            "create_purchase_order",
            supplier_id=sup_id,
            material_id=mat_id,
            policy_id=pol_id,
            ordered_qty=10,
            unit_price=Decimal("80.00"),
        ).return_value["采购订单编号"]
        comp.services.invoke(MmProcurementService, "freeze_supplier", supplier_id=sup_id, reason="抽检重大质量事故冻结")

        with pytest.raises(InvariantError) as e1:
            buyer.services.invoke(
                MmProcurementService,
                "create_purchase_order",
                supplier_id=sup_id,
                material_id=mat_id,
                policy_id=pol_id,
                ordered_qty=10,
                unit_price=Decimal("80.00"),
            )
        assert e1.value.code == "SUPPLIER_FROZEN_OR_BLOCKED"

        with pytest.raises(InvariantError) as e2:
            buyer.services.invoke(MmProcurementService, "submit_purchase_order", po_id=draft_po)
        assert e2.value.code == "SUPPLIER_FROZEN_OR_BLOCKED"

        with pytest.raises(InvariantError) as e3:
            wh.services.invoke(MmProcurementService, "post_goods_receipt", po_id=po2, quantity=10, qc_certificate_no="QC-X")
        assert e3.value.code == "SUPPLIER_FROZEN_OR_BLOCKED"

        with pytest.raises(InvariantError) as e4:
            ap.services.invoke(MmProcurementService, "pay_payable", payable_id=ap_id, pay_amount=Decimal("100.00"))
        assert e4.value.code == "SUPPLIER_FROZEN_OR_BLOCKED"

        # Dual-person unfreeze: manager requests, same actor blocked, compliance approves -> ACTIVE!
        mgr.services.invoke(MmProcurementService, "request_supplier_unfreeze", supplier_id=sup_id, rectification_note="已完成全批次复检整改")
        same_actor_admin = rt.osdk(Actor(actor_id="human:manager_wang", role="admin", rls_tags=ORG_RLS))
        with pytest.raises(InvariantError) as exc_dual:
            same_actor_admin.services.invoke(MmProcurementService, "approve_supplier_unfreeze", supplier_id=sup_id, approve=True)
        assert exc_dual.value.code == "DUAL_UNFREEZE_REQUIRED"

        comp.services.invoke(MmProcurementService, "approve_supplier_unfreeze", supplier_id=sup_id, approve=True)
        assert comp.objects(MmSupplier).get(sup_id).status == "ACTIVE"
    finally:
        rt.close()


def test_strict_sod_and_org_rls_isolation() -> None:
    """验证一线与二道防线严格职责分离、制单人禁自审及跨组织收退货/发票行级隔离。"""
    rt = OntologyRuntime(erp_mm, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        comp = rt.osdk(_actor("MmComplianceRole"))
        mgr = rt.osdk(_actor("MmProcurementManagerRole"))
        buyer = rt.osdk(_actor("MmBuyerRole"))
        wh = rt.osdk(_actor("MmWarehouseRole"))
        ap = rt.osdk(_actor("MmApAccountantRole"))
        outsider_wh = rt.osdk(_actor("MmWarehouseRole", actor_id="outsider:wh", org="外部无关集团"))

        pol_id = comp.services.invoke(MmProcurementService, "create_policy").return_value["内控政策编号"]
        sup_id = mgr.services.invoke(MmProcurementService, "register_supplier", name="隔离测试供应商").return_value["供应商编号"]
        mat_id = buyer.services.invoke(
            MmProcurementService, "register_material", material_code="ISO-01", name="测试物料", standard_price=Decimal("50.00")
        ).return_value["物料主档编号"]

        po_id = buyer.services.invoke(
            MmProcurementService,
            "create_purchase_order",
            supplier_id=sup_id,
            material_id=mat_id,
            policy_id=pol_id,
            ordered_qty=10,
            unit_price=Decimal("50.00"),
        ).return_value["采购订单编号"]
        buyer.services.invoke(MmProcurementService, "submit_purchase_order", po_id=po_id)

        # Buyer cannot approve own PO (RBAC)
        with pytest.raises(PermissionDeniedError):
            buyer.services.invoke(MmProcurementService, "approve_purchase_order", po_id=po_id)

        # Even admin with same actor_id as created_by cannot self-approve
        same_creator_admin = rt.osdk(Actor(actor_id="test:MmBuyerRole", role="admin", rls_tags=ORG_RLS))
        with pytest.raises(InvariantError) as exc_self:
            same_creator_admin.services.invoke(MmProcurementService, "approve_purchase_order", po_id=po_id)
        assert exc_self.value.code == "SOD_SELF_APPROVAL_FORBIDDEN"

        # Second-line ComplianceRole strictly blocked from all first-line execution
        for forbidden_op, kwargs in (
            ("create_purchase_order", {"supplier_id": sup_id, "material_id": mat_id, "policy_id": pol_id, "ordered_qty": 1, "unit_price": Decimal("10.00")}),
            ("submit_purchase_order", {"po_id": po_id}),
            ("approve_purchase_order", {"po_id": po_id}),
            ("post_goods_receipt", {"po_id": po_id, "quantity": 1}),
            ("verify_invoice", {"po_id": po_id, "invoice_no": "X", "invoice_qty": 1, "invoice_unit_price": Decimal("50.00")}),
        ):
            with pytest.raises(PermissionDeniedError):
                comp.services.invoke(MmProcurementService, forbidden_op, **kwargs)

        # Approve -> GR -> verify RLS hides internal MIGO receipt from other org
        mgr.services.invoke(MmProcurementService, "approve_purchase_order", po_id=po_id)
        wh.services.invoke(MmProcurementService, "post_goods_receipt", po_id=po_id, quantity=10, qc_certificate_no="QC-ISO")
        ap.services.invoke(
            MmProcurementService,
            "verify_invoice",
            po_id=po_id,
            invoice_no="FP-ISO-01",
            invoice_qty=10,
            invoice_unit_price=Decimal("50.00"),
        )
        assert len(wh.objects(MmGoodsReceipt).filter(po_id=po_id)) == 1
        assert outsider_wh.objects(MmGoodsReceipt).filter(po_id=po_id) == []
        assert outsider_wh.objects(MmInvoiceVerification).filter(po_id=po_id) == []
    finally:
        rt.close()


def test_r1_ratchet_director_assignee_isolation_and_public_portal_effective_whitelist() -> None:
    """R1 棘轮回归：1) 严禁将总监特批派发给审计员或内部岗位；2) 对外公开服务台严禁泄露草稿、待批、已否决与已撤销订单。"""
    rt = OntologyRuntime(erp_mm, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        comp = rt.osdk(_actor("MmComplianceRole", "human:compliance_sun"))
        mgr = rt.osdk(_actor("MmProcurementManagerRole", "human:manager_wang"))
        buyer = rt.osdk(_actor("MmBuyerRole", "human:buyer_chen"))
        wh = rt.osdk(_actor("MmWarehouseRole", "human:warehouse_zhao"))
        ap = rt.osdk(_actor("MmApAccountantRole", "human:ap_li"))
        dir_zhou = rt.osdk(Actor(actor_id="organ:director_zhou", role="DirectorApprovalTerminal", rls_tags=ORG_RLS))
        pub = rt.osdk(Actor(actor_id="public:sup_visitor", role="__public__", rls_tags={}))

        pol_id = comp.services.invoke(
            MmProcurementService,
            "create_policy",
            price_tolerance_pct=Decimal("2.00"),
            large_po_threshold=Decimal("500000.00"),
        ).return_value["内控政策编号"]
        sup_id = mgr.services.invoke(
            MmProcurementService,
            "register_supplier",
            name="公开边界与路由测试供应商",
            credit_limit=Decimal("10000000.00"),
        ).return_value["供应商编号"]
        mat_id = buyer.services.invoke(
            MmProcurementService,
            "register_material",
            material_code="RT-001",
            name="高强度内六角螺栓M12",
            standard_price=Decimal("50.00"),
        ).return_value["物料主档编号"]

        def _make_po(qty: int, price: str = "50.00") -> str:
            return buyer.services.invoke(
                MmProcurementService,
                "create_purchase_order",
                supplier_id=sup_id,
                material_id=mat_id,
                policy_id=pol_id,
                ordered_qty=qty,
                unit_price=Decimal(price),
            ).return_value["采购订单编号"]

        # 1) 构造 6 类全状态订单：草稿、待经理审批、待总监特批、经理否决、总监否决、已撤销，以及已生效订单
        po_draft = _make_po(10)
        po_submitted = _make_po(10)
        buyer.services.invoke(MmProcurementService, "submit_purchase_order", po_id=po_submitted)

        po_mgr_rejected = _make_po(10)
        buyer.services.invoke(MmProcurementService, "submit_purchase_order", po_id=po_mgr_rejected)
        mgr.services.invoke(MmProcurementService, "reject_purchase_order", po_id=po_mgr_rejected, reason="报价偏高")

        po_cancelled = _make_po(10)
        buyer.services.invoke(MmProcurementService, "cancel_purchase_order", po_id=po_cancelled, reason="取消备货")

        po_large_bad = _make_po(11000)  # 550,000 >= 500,000
        # 红队对抗：故意将大额特批指派给审计员 organ:auditor_xu、内部采购员、不合规账号 -> 全部硬拦截！
        for bad_target, expected_code in (
            ("organ:auditor_xu", "INVALID_DIRECTOR_ASSIGNEE"),
            ("organ:auditsupervisionterminal_01", "INVALID_DIRECTOR_ASSIGNEE"),
            ("human:buyer_chen", "DIRECTOR_SELF_ASSIGN_FORBIDDEN"),
            ("human:compliance_sun", "INVALID_DIRECTOR_ASSIGNEE"),
            ("random_actor", "INVALID_DIRECTOR_ASSIGNEE"),
        ):
            with pytest.raises(InvariantError) as exc_bad:
                buyer.services.invoke(
                    MmProcurementService,
                    "submit_purchase_order",
                    po_id=po_large_bad,
                    director_actor_id=bad_target,
                )
            assert exc_bad.value.code == expected_code
        assert buyer.objects(MmDirectorApprovalWorkItem).filter(po_id=po_large_bad) == []

        # 合法派发给总监周志远并被总监否决（模拟 R1 55万 PO-008 被总监驳回场景）
        wi_rej = buyer.services.invoke(
            MmProcurementService,
            "submit_purchase_order",
            po_id=po_large_bad,
            director_actor_id="organ:director_zhou",
        ).return_value["总监特批工单号"]
        dir_zhou.work_items.start(wi_rej)
        dir_zhou.work_items.reject(wi_rej, reason="备货超预算，否决采购")
        comp.services.invoke(MmProcurementService, "apply_director_approval_receipt", item_id=wi_rej)
        assert buyer.objects(MmPurchaseOrder).get(po_large_bad).status == "REJECTED"

        # 先建 1 笔正常批准生效的订单（在提交 60 万在途订单之前，避免触发 30 日拆单合并），并压测超容差发票指派审计员也被硬拦截
        po_effective = _make_po(100)
        buyer.services.invoke(MmProcurementService, "submit_purchase_order", po_id=po_effective)
        mgr.services.invoke(MmProcurementService, "approve_purchase_order", po_id=po_effective)
        wh.services.invoke(MmProcurementService, "post_goods_receipt", po_id=po_effective, quantity=100, qc_certificate_no="QC-RT")

        # 另建 1 笔待总监特批在途订单
        po_awaiting = _make_po(12000)
        buyer.services.invoke(
            MmProcurementService,
            "submit_purchase_order",
            po_id=po_awaiting,
            director_actor_id="organ:director_zhou",
        )

        with pytest.raises(InvariantError) as exc_iv_bad:
            ap.services.invoke(
                MmProcurementService,
                "verify_invoice",
                po_id=po_effective,
                invoice_no="FP-BAD-ASSIGN",
                invoice_qty=100,
                invoice_unit_price=Decimal("55.00"),
                director_actor_id="organ:auditor_xu",
            )
        assert exc_iv_bad.value.code == "INVALID_DIRECTOR_ASSIGNEE"

        # 验证对外公开服务台严格仅返回已生效订单 po_effective，彻底隐藏草稿/待批/已否决/已撤销！
        pub_orders = pub.services.invoke(MmSupplierPortalService, "list_supplier_orders", supplier_id=sup_id)
        returned_ids = {row["采购订单编号"] for row in pub_orders}
        assert returned_ids == {po_effective}, f"Public portal leaked non-effective orders: {pub_orders}"
        for hidden_id in (po_draft, po_submitted, po_awaiting, po_mgr_rejected, po_large_bad, po_cancelled):
            assert hidden_id not in returned_ids
    finally:
        rt.close()
