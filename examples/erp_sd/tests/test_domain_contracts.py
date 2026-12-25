"""企业销售分销、信用控制与发货开票（ERP SD）纯 PIM 契约、守恒红线、职责分离与双层棘轮回归套件。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from examples.erp_sd.domain.erp_sd_domain import (
    DEFAULT_SALES_ORG,
    GeneralLedgerApi,
    PublicCustomerOrderPortal,
    SdBankReceipt,
    SdControlAlertWorkItem,
    SdControlPolicy,
    SdCreditMemo,
    SdCustomer,
    SdDelivery,
    SdInvoice,
    SdOrderApprovalWorkItem,
    SdPgiVoucher,
    SdProduct,
    SdReturnOrder,
    SdSalesOrder,
    SdSalesService,
    erp_sd,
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

DOMAIN_FILE = Path(__file__).resolve().parent.parent / "domain" / "erp_sd_domain.py"
ORG_RLS = {"sales_org": DEFAULT_SALES_ORG}


def _actor(role: str, actor_id: str | None = None, *, sales_org: str | None = DEFAULT_SALES_ORG) -> Actor:
    rls = {"sales_org": sales_org} if sales_org is not None else {}
    return Actor(actor_id=actor_id or f"test:{role}", role=role, rls_tags=rls)


def test_pim_gates_and_anti_eav_clean() -> None:
    snap = evaluate_pim_gates(DOMAIN_FILE, strict_warnings=True, run_falsifier=True)
    assert snap.pim_gate_ok, f"PIM violations: {snap.pim_violations}"
    assert not snap.eav_violations, f"EAV violations: {snap.eav_violations}"
    assert snap.adversarial_escapes == 0
    assert snap.dirty_external_writes == 0
    assert snap.passed


def test_differential_falsifier_zero_unauthorized_escapes() -> None:
    rt = OntologyRuntime(erp_sd, db_url="sqlite:///:memory:", auto_dispatch=False)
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
    rt = OntologyRuntime(erp_sd, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        steward = rt.osdk(_actor("SdStewardRole"))
        pol_id = steward.services.invoke(SdSalesService, "create_policy").return_value["政策编号"]

        with pytest.raises(InvariantError) as exc_sod:
            steward.services.invoke(
                SdSalesService,
                "update_policy",
                policy_id=pol_id,
                enforce_sod_no_self_approve=False,
            )
        assert exc_sod.value.code == "POLICY_SOD_LOCKED"

        with pytest.raises(InvariantError) as exc_over_pgi:
            steward.services.invoke(
                SdSalesService,
                "update_policy",
                policy_id=pol_id,
                allow_over_pgi_billing=True,
            )
        assert exc_over_pgi.value.code == "POLICY_OVER_PGI_LOCKED"

        with pytest.raises(InvariantError) as exc_disc:
            steward.services.invoke(
                SdSalesService,
                "update_policy",
                policy_id=pol_id,
                max_self_discount_pct=Decimal("12.00"),
            )
        assert exc_disc.value.code == "POLICY_DISCOUNT_BOUNDS"

        steward.services.invoke(SdSalesService, "retire_policy", policy_id=pol_id)
        with pytest.raises(InvariantError) as exc_ret:
            steward.services.invoke(SdSalesService, "update_policy", policy_id=pol_id)
        assert exc_ret.value.code == "POLICY_RETIRED"
    finally:
        rt.close()


def test_full_o2c_lifecycle_credit_two_slot_migration_and_secret_masking() -> None:
    rt = OntologyRuntime(erp_sd, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        steward = rt.osdk(_actor("SdStewardRole", "human:steward_lin"))
        sales = rt.osdk(_actor("SdSalesRepRole", "human:sales_zhang"))
        fulfill = rt.osdk(_actor("SdFulfillmentRole", "human:fulfill_zhao"))
        billing = rt.osdk(_actor("SdBillingClerkRole", "human:billing_he"))
        cash = rt.osdk(_actor("SdCashApplierRole", "human:cash_chen"))
        compliance = rt.osdk(_actor("SdComplianceRole", "human:compliance_zhou"))
        outsider = rt.osdk(_actor("SdSalesRepRole", "outsider:x", sales_org="华南无关分公司"))
        pub = rt.osdk(Actor(actor_id="public:visitor", role="__public__"))

        pol_id = steward.services.invoke(SdSalesService, "create_policy").return_value["政策编号"]
        cust_id = steward.services.invoke(
            SdSalesService,
            "create_customer",
            customer_name="华东重工股份有限公司",
            credit_code="91310000MA1FL001X1",
            bank_account_name="华东重工股份有限公司",
            requested_credit_limit=Decimal("2000000.00"),
            contact_phone="13912345678",
        ).return_value["客户编号"]

        # P2-3 ratchet: Pending customer has requested_credit_limit=2M and active credit_limit=0.00 until approved!
        pending_cust = steward.objects(SdCustomer).get(cust_id)
        assert pending_cust is not None
        assert pending_cust.requested_credit_limit == Decimal("2000000.00")
        assert pending_cust.credit_limit == Decimal("0.00")

        # SoD: Steward cannot self-approve customer credit limit
        with pytest.raises(PermissionDeniedError):
            steward.services.invoke(
                SdSalesService,
                "approve_customer_credit",
                customer_id=cust_id,
                approved_credit_limit=Decimal("2000000.00"),
            )
        compliance.services.invoke(
            SdSalesService,
            "approve_customer_credit",
            customer_id=cust_id,
            approved_credit_limit=Decimal("2000000.00"),
        )
        assert compliance.objects(SdCustomer).get(cust_id).credit_limit == Decimal("2000000.00")

        prod_id = steward.services.invoke(
            SdSalesService,
            "create_product",
            sku_code="M-BJ-330",
            product_name="工业液压泵",
            list_price=Decimal("5000.00"),
            floor_price=Decimal("4500.00"),
            unit_cost=Decimal("3000.00"),
            initial_stock=250,
        ).return_value["商品编号"]

        # Secret masking, RLS isolation, and side-channel blocking
        prod_seen = sales.objects(SdProduct).get(prod_id)
        assert prod_seen is not None
        assert prod_seen.pricing_secret_envelope == "***"
        cust_seen = sales.objects(SdCustomer).get(cust_id)
        assert cust_seen is not None and cust_seen.contact_phone == "***"
        assert outsider.objects(SdCustomer).filter(id=cust_id) == []
        with pytest.raises(SideChannelViolationError):
            sales.objects(SdProduct).where(pricing_secret_envelope__contains="3000").all()
        with pytest.raises(SideChannelViolationError):
            sales.objects(SdProduct).order_by("pricing_secret_envelope").all()

        # Sensitive leak in customer-facing note MUST be blocked (R_regu_03)
        with pytest.raises(InvariantError) as exc_leak:
            sales.services.invoke(
                SdSalesService,
                "create_sales_order",
                policy_id=pol_id,
                customer_id=cust_id,
                product_id=prod_id,
                ordered_qty=10,
                unit_price=Decimal("5000.00"),
                customer_note="成本3000底价4500请加快审批",
            )
        assert exc_leak.value.code == "SENSITIVE_LEAK_BLOCKED"

        # Insufficient ATP blocked (anti-overselling)
        with pytest.raises(InvariantError) as exc_atp:
            sales.services.invoke(
                SdSalesService,
                "create_sales_order",
                policy_id=pol_id,
                customer_id=cust_id,
                product_id=prod_id,
                ordered_qty=300,
                unit_price=Decimal("5000.00"),
            )
        assert exc_atp.value.code == "INSUFFICIENT_ATP"

        # Normal order: 200 units @ 5000 = 1,000,000 -> auto RELEASED, ATP locked=200, committed=1,000,000
        so_res = sales.services.invoke(
            SdSalesService,
            "create_sales_order",
            policy_id=pol_id,
            customer_id=cust_id,
            product_id=prod_id,
            ordered_qty=200,
            unit_price=Decimal("5000.00"),
        ).return_value
        so_id = so_res["销售订单号"]
        assert so_res["订单状态"] == "已放行待发货"
        assert sales.objects(SdCustomer).get(cust_id).committed_order_exposure == Decimal("1000000.00")
        assert sales.objects(SdProduct).get(prod_id).reserved_atp_qty == 200

        # Delivery -> WMS Pick -> Atomic PGI -> Signoff
        dn_id = fulfill.services.invoke(
            SdSalesService, "create_delivery", order_id=so_id, planned_qty=200
        ).return_value["交货单号"]
        fulfill.services.invoke(SdSalesService, "confirm_wms_pick", delivery_id=dn_id, picked_qty=200)
        pgi_id = fulfill.services.invoke(SdSalesService, "post_goods_issue", delivery_id=dn_id).return_value["发货过账凭证号"]

        # Duplicate PGI blocked
        with pytest.raises(InvariantError) as exc_dup_pgi:
            fulfill.services.invoke(SdSalesService, "post_goods_issue", delivery_id=dn_id)
        assert exc_dup_pgi.value.code == "PGI_NOT_PICKED"

        # After PGI: committed=0, unbilled=1,000,000, billed=0, on_hand=50, reserved=0
        cust_pgi = fulfill.objects(SdCustomer).get(cust_id)
        assert cust_pgi.committed_order_exposure == Decimal("0.00")
        assert cust_pgi.unbilled_exposure == Decimal("1000000.00")
        assert cust_pgi.billed_exposure == Decimal("0.00")
        prod_pgi = fulfill.objects(SdProduct).get(prod_id)
        assert prod_pgi.on_hand_qty == 50 and prod_pgi.reserved_atp_qty == 0

        fulfill.services.invoke(
            SdSalesService,
            "record_customer_signoff",
            delivery_id=dn_id,
            waybill_no="WB-2026-001",
            receipt_no="SD-2026-001",
            signed_qty=200,
        )

        # Over-PGI billing blocked (exam_04 / R_frau_04)
        with pytest.raises(InvariantError) as exc_over_bill:
            billing.services.invoke(SdSalesService, "create_invoice", pgi_id=pgi_id, invoice_qty=201)
        assert exc_over_bill.value.code == "BILL_QTY_EXCEEDS_PGI"

        # Issue blue invoice for 200 units -> exact two-slot migration: unbilled -1M, billed +1M (0 double-count!)
        inv_id = billing.services.invoke(SdSalesService, "create_invoice", pgi_id=pgi_id, invoice_qty=200).return_value["蓝字发票号"]
        cust_inv = billing.objects(SdCustomer).get(cust_id)
        assert cust_inv.unbilled_exposure == Decimal("0.00")
        assert cust_inv.billed_exposure == Decimal("1000000.00")

        # Duplicate billing after fully invoiced blocked
        with pytest.raises(InvariantError) as exc_over_bill2:
            billing.services.invoke(SdSalesService, "create_invoice", pgi_id=pgi_id, invoice_qty=1)
        assert exc_over_bill2.value.code == "BILL_QTY_EXCEEDS_PGI"

        # P2-4 ratchet: Public portal MUST enforce secondary verification (credit_code_last4) against sequential ID probing!
        with pytest.raises(InvariantError) as exc_pub_bad:
            pub.services.invoke(
                PublicCustomerOrderPortal, "list_customer_orders", customer_id=cust_id, credit_code_last4="9999"
            )
        assert exc_pub_bad.value.code == "PUBLIC_VERIFY_FAILED"
        with pytest.raises(InvariantError) as exc_pub_bad2:
            pub.services.invoke(
                PublicCustomerOrderPortal, "list_customer_invoices", customer_id=cust_id, credit_code_last4="00"
            )
        assert exc_pub_bad2.value.code == "PUBLIC_VERIFY_FAILED"

        # Valid credit_code_last4 returns customer-safe view ONLY (zero unit_cost / floor_price / internal_audit_note)
        pub_orders = pub.services.invoke(
            PublicCustomerOrderPortal, "list_customer_orders", customer_id=cust_id, credit_code_last4="01X1"
        )
        assert len(pub_orders) == 1 and pub_orders[0]["订单编号"] == so_id
        assert "unit_cost" not in str(pub_orders) and "3000" not in str(pub_orders) and "4500" not in str(pub_orders)
        pub_invs = pub.services.invoke(
            PublicCustomerOrderPortal, "list_customer_invoices", customer_id=cust_id, credit_code_last4="01X1"
        )
        assert len(pub_invs) == 1 and pub_invs[0]["未结应收余额"] == "1000000.00"

        # Bank receipt T+3 clearing window enforcement & third-party payer authorization check
        br_today = cash.services.invoke(
            SdSalesService,
            "register_bank_receipt",
            customer_id=cust_id,
            bank_receipt_no="BO-2026-EARLY",
            payer_name="华东重工股份有限公司",
            receipt_amount=Decimal("1000000.00"),
        ).return_value["收款回单编号"]
        with pytest.raises(InvariantError) as exc_win:
            cash.services.invoke(SdSalesService, "confirm_receipt_finality", receipt_id=br_today, policy_id=pol_id)
        assert exc_win.value.code == "CLEARING_WINDOW_NOT_ELAPSED"
        with pytest.raises(InvariantError) as exc_unfinal:
            cash.services.invoke(
                SdSalesService,
                "allocate_bank_receipt",
                receipt_id=br_today,
                invoice_id=inv_id,
                allocate_amount=Decimal("500000.00"),
            )
        assert exc_unfinal.value.code == "RECEIPT_NOT_FINAL_CLEARED"

        # Duplicate receipt number blocked
        with pytest.raises(InvariantError) as exc_dup_br:
            cash.services.invoke(
                SdSalesService,
                "register_bank_receipt",
                customer_id=cust_id,
                bank_receipt_no="BO-2026-EARLY",
                payer_name="华东重工股份有限公司",
                receipt_amount=Decimal("100.00"),
            )
        assert exc_dup_br.value.code == "DUPLICATE_BANK_RECEIPT"

        # Third-party payer receipt from 4 days ago -> blocked until Steward authorizes payer
        past_4d = datetime.now(timezone.utc) - timedelta(days=4)
        br_tp = cash.services.invoke(
            SdSalesService,
            "register_bank_receipt",
            customer_id=cust_id,
            bank_receipt_no="BO-2026-TP01",
            payer_name="华东重工集团财务结算中心",
            receipt_amount=Decimal("1000000.00"),
            received_at=past_4d,
        ).return_value["收款回单编号"]
        cash.services.invoke(SdSalesService, "confirm_receipt_finality", receipt_id=br_tp, policy_id=pol_id)

        with pytest.raises(InvariantError) as exc_tp:
            cash.services.invoke(
                SdSalesService,
                "allocate_bank_receipt",
                receipt_id=br_tp,
                invoice_id=inv_id,
                allocate_amount=Decimal("1000000.00"),
            )
        assert exc_tp.value.code == "THIRD_PARTY_PAYER_UNAUTHORIZED"

        steward.services.invoke(
            SdSalesService,
            "authorize_third_party_payer",
            customer_id=cust_id,
            authorized_payer_name="华东重工集团财务结算中心",
        )

        # Negative clearing forbidden (disputes cannot reduce exposure directly)
        with pytest.raises(InvariantError) as exc_neg:
            cash.services.invoke(
                SdSalesService,
                "allocate_bank_receipt",
                receipt_id=br_tp,
                invoice_id=inv_id,
                allocate_amount=Decimal("-100.00"),
            )
        assert exc_neg.value.code == "NEGATIVE_CLEARING_FORBIDDEN"

        # Allocate full 1,000,000 -> exposure back to 0.00, invoice CLEARED -> archived CLOSED
        cash.services.invoke(
            SdSalesService,
            "allocate_bank_receipt",
            receipt_id=br_tp,
            invoice_id=inv_id,
            allocate_amount=Decimal("1000000.00"),
        )
        cust_final = cash.objects(SdCustomer).get(cust_id)
        assert cust_final.billed_exposure == Decimal("0.00")
        assert cash.objects(SdInvoice).get(inv_id).status == "CLEARED"
        billing.services.invoke(SdSalesService, "close_cleared_invoice", invoice_id=inv_id)
        assert billing.objects(SdInvoice).get(inv_id).status == "CLOSED"

        # Customer with 0 exposure & 0 refund payable can be cleanly deactivated by Compliance
        compliance.services.invoke(SdSalesService, "deactivate_customer", customer_id=cust_id)
        assert compliance.objects(SdCustomer).get(cust_id).status == "INACTIVE"
    finally:
        rt.close()


def test_frozen_order_sod_isolation_escalation_partial_approval_and_limit_change() -> None:
    rt = OntologyRuntime(erp_sd, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        steward = rt.osdk(_actor("SdStewardRole", "human:steward_lin"))
        sales = rt.osdk(_actor("SdSalesRepRole", "human:sales_zhang"))
        fulfill = rt.osdk(_actor("SdFulfillmentRole", "human:fulfill_zhao"))
        compliance = rt.osdk(_actor("SdComplianceRole", "human:compliance_zhou"))
        director_wang = rt.osdk(Actor(actor_id="organ:director_wang", role="CreditApprovalTerminal", rls_tags=ORG_RLS))

        pol_id = steward.services.invoke(SdSalesService, "create_policy").return_value["政策编号"]
        cust_id = steward.services.invoke(
            SdSalesService,
            "create_customer",
            customer_name="苏州锐科自动化有限公司",
            credit_code="91320500MA20001Y2",
            bank_account_name="苏州锐科自动化有限公司",
            requested_credit_limit=Decimal("500000.00"),
        ).return_value["客户编号"]
        compliance.services.invoke(
            SdSalesService,
            "approve_customer_credit",
            customer_id=cust_id,
            approved_credit_limit=Decimal("500000.00"),
        )
        prod_id = steward.services.invoke(
            SdSalesService,
            "create_product",
            sku_code="HP-200",
            product_name="精密伺服电机",
            list_price=Decimal("10000.00"),
            floor_price=Decimal("9000.00"),
            unit_cost=Decimal("6000.00"),
            initial_stock=200,
        ).return_value["商品编号"]

        # Split-order anti-bypass: Order 1 uses 400k (<= 500k -> RELEASED), Order 2 asks 200k (total 600k > 500k -> FROZEN!)
        so1 = sales.services.invoke(
            SdSalesService,
            "create_sales_order",
            policy_id=pol_id,
            customer_id=cust_id,
            product_id=prod_id,
            ordered_qty=40,
            unit_price=Decimal("10000.00"),
        ).return_value
        assert so1["订单状态"] == "已放行待发货"

        # Self-assigning approver_actor_id to sales rep self blocked with SOD_SELF_APPROVE
        with pytest.raises(InvariantError) as exc_self:
            sales.services.invoke(
                SdSalesService,
                "create_sales_order",
                policy_id=pol_id,
                customer_id=cust_id,
                product_id=prod_id,
                ordered_qty=20,
                unit_price=Decimal("10000.00"),
                approver_actor_id="human:sales_zhang",
            )
        assert exc_self.value.code == "SOD_SELF_APPROVE"

        so2_res = sales.services.invoke(
            SdSalesService,
            "create_sales_order",
            policy_id=pol_id,
            customer_id=cust_id,
            product_id=prod_id,
            ordered_qty=20,
            unit_price=Decimal("10000.00"),
            approver_actor_id="organ:credit_li",
        ).return_value
        so2_id = so2_res["销售订单号"]
        wi_id = so2_res["审批待办号"]
        assert so2_res["订单状态"] == "冻结待审批"
        assert sales.objects(SdSalesOrder).get(so2_id).atp_locked_qty == 0
        assert sales.objects(SdSalesOrder).get(so2_id).deliverable is False

        # R_frau_05: Raising credit_limit MUST NOT auto-unfreeze already frozen order!
        compliance.services.invoke(
            SdSalesService,
            "adjust_customer_credit_limit",
            customer_id=cust_id,
            new_credit_limit=Decimal("900000.00"),
        )
        assert sales.objects(SdSalesOrder).get(so2_id).status == "FROZEN"
        with pytest.raises(InvariantError) as exc_del_frz:
            fulfill.services.invoke(SdSalesService, "create_delivery", order_id=so2_id, planned_qty=5)
        assert exc_del_frz.value.code == "ORDER_NOT_RELEASED"

        # Personal real-name isolation & SoD on approval WorkItem:
        with pytest.raises(PermissionDeniedError):
            sales.work_items.start(wi_id)
        with pytest.raises(PermissionDeniedError):
            director_wang.work_items.start(wi_id)

        # SLA timeout escalation: Compliance escalates wi_id -> director_wang (level 1)
        esc1 = compliance.services.invoke(
            SdSalesService,
            "escalate_approval_work_item",
            item_id=wi_id,
            new_assignee_actor_id="organ:director_wang",
        ).return_value
        wi2_id = esc1["新审批待办号"]
        assert esc1["改派级别"] == 1
        assert compliance.objects(SdOrderApprovalWorkItem).get(wi_id).status == "CANCELLED"

        # Director partially approves 120,000 (12 units @ 10,000) -> Compliance applies receipt
        director_wang.work_items.start(wi2_id)
        director_wang.work_items.complete(
            wi2_id,
            resolution="部分批准 120,000 元",
            result_payload={"decision": "PARTIAL_APPROVED", "approved_amount": "120000.00", "comment": "先放行12台，余量待回款"},
        )
        app_res = compliance.services.invoke(SdSalesService, "apply_approval_receipt", item_id=wi2_id).return_value
        assert app_res["订单状态"] == "已放行待发货"
        assert app_res["批准可执行数量"] == 12
        assert app_res["批准可执行金额（元）"] == "120000.00"
        assert sales.objects(SdSalesOrder).get(so2_id).atp_locked_qty == 12
        assert sales.objects(SdSalesOrder).get(so2_id).deliverable is True

        # Split unapproved remainder (8 units) into frozen child order
        split_res = sales.services.invoke(SdSalesService, "split_partial_approved_order", order_id=so2_id).return_value
        assert split_res["余量数量"] == 8
        child_id = split_res["拆分余量子单号"]
        assert sales.objects(SdSalesOrder).get(child_id).parent_order_id == so2_id
        assert sales.objects(SdSalesOrder).get(child_id).status == "FROZEN"

        # Rejecting child order's approval WorkItem cancels child order cleanly
        child_wi = split_res["审批待办号"]
        director_wang.work_items.start(child_wi)
        director_wang.work_items.reject(child_wi, reason="暂不放行余量")
        compliance.services.invoke(SdSalesService, "apply_approval_receipt", item_id=child_wi)
        assert sales.objects(SdSalesOrder).get(child_id).status == "CANCELLED"

        # High-risk >15% price break auto-routes to organ:director_wang (even if credit_li passed!)
        deep_disc = sales.services.invoke(
            SdSalesService,
            "create_sales_order",
            policy_id=pol_id,
            customer_id=cust_id,
            product_id=prod_id,
            ordered_qty=5,
            unit_price=Decimal("7800.00"),  # 22% discount > 15% dual_sign_discount_pct
            approver_actor_id="organ:credit_li",
        ).return_value
        assert deep_disc["订单状态"] == "冻结待审批"
        assert deep_disc["指派审批人"] == "王建国（销售总监）"
        assert sales.objects(SdSalesOrder).get(deep_disc["销售订单号"]).requires_dual_sign is True
    finally:
        rt.close()


def test_short_pick_tax_timeout_pre_and_post_invoice_returns_and_receipt_bounce() -> None:
    rt = OntologyRuntime(erp_sd, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        steward = rt.osdk(_actor("SdStewardRole", "human:steward_lin"))
        sales = rt.osdk(_actor("SdSalesRepRole", "human:sales_zhang"))
        fulfill = rt.osdk(_actor("SdFulfillmentRole", "human:fulfill_zhao"))
        billing = rt.osdk(_actor("SdBillingClerkRole", "human:billing_he"))
        cash = rt.osdk(_actor("SdCashApplierRole", "human:cash_chen"))
        compliance = rt.osdk(_actor("SdComplianceRole", "human:compliance_zhou"))

        pol_id = steward.services.invoke(SdSalesService, "create_policy").return_value["政策编号"]
        cust_id = steward.services.invoke(
            SdSalesService,
            "create_customer",
            customer_name="北方重装制造有限公司",
            credit_code="91120000MA30001Z3",
            bank_account_name="北方重装制造有限公司",
            requested_credit_limit=Decimal("3000000.00"),
            customer_scale="KEY_AUDIT",
        ).return_value["客户编号"]
        compliance.services.invoke(
            SdSalesService,
            "approve_customer_credit",
            customer_id=cust_id,
            approved_credit_limit=Decimal("3000000.00"),
        )
        prod_id = steward.services.invoke(
            SdSalesService,
            "create_product",
            sku_code="VALVE-800",
            product_name="高压控制阀",
            list_price=Decimal("10000.00"),
            floor_price=Decimal("9000.00"),
            unit_cost=Decimal("6500.00"),
            initial_stock=100,
        ).return_value["商品编号"]

        # 1) Short-pick with quality hold (50 ordered, 45 picked, 5 quality hold NOT returned to ATP!)
        so_id = sales.services.invoke(
            SdSalesService,
            "create_sales_order",
            policy_id=pol_id,
            customer_id=cust_id,
            product_id=prod_id,
            ordered_qty=50,
            unit_price=Decimal("10000.00"),
        ).return_value["销售订单号"]
        dn_id = fulfill.services.invoke(SdSalesService, "create_delivery", order_id=so_id, planned_qty=50).return_value["交货单号"]
        fulfill.services.invoke(
            SdSalesService,
            "confirm_wms_pick",
            delivery_id=dn_id,
            picked_qty=45,
            shortage_reason="库位5台包装破损质量冻结",
            shortage_is_quality_hold=True,
        )
        pgi_id = fulfill.services.invoke(SdSalesService, "post_goods_issue", delivery_id=dn_id).return_value["发货过账凭证号"]
        p_after = fulfill.objects(SdProduct).get(prod_id)
        assert p_after.on_hand_qty == 55 and p_after.quality_hold_qty == 5 and p_after.reserved_atp_qty == 0

        # 2) Pre-invoice return of 5 units (exam_03): 3 qualified + 2 scrap -> billable converges to 40!
        ret_pre = billing.services.invoke(
            SdSalesService, "create_return_order", pgi_id=pgi_id, return_qty=5, reason="开票前外观不良退回5台"
        ).return_value["退货授权单号"]
        billing.services.invoke(
            SdSalesService, "inspect_return_disposition", return_order_id=ret_pre, qualified_qty=3, scrap_qty=2
        )
        billing.services.invoke(SdSalesService, "settle_pre_invoice_return", return_order_id=ret_pre)
        with pytest.raises(InvariantError) as exc_pre_bill:
            billing.services.invoke(SdSalesService, "create_invoice", pgi_id=pgi_id, invoice_qty=41)
        assert exc_pre_bill.value.code == "BILL_QTY_EXCEEDS_PGI"

        # 3) System-channel tax timeout suspension (ui_hidden) blocks duplicate billing (BILL_DUP_SUSPENDED), then reconciles to ISSUED
        inv_susp = billing.services.invoke(
            SdSalesService,
            "register_tax_timeout_suspension",
            pgi_id=pgi_id,
            invoice_qty=40,
        ).return_value["蓝字发票号"]
        with pytest.raises(InvariantError) as exc_dup_susp:
            billing.services.invoke(SdSalesService, "create_invoice", pgi_id=pgi_id, invoice_qty=40)
        assert exc_dup_susp.value.code == "BILL_DUP_SUSPENDED"

        billing.services.invoke(SdSalesService, "reconcile_suspended_invoice", invoice_id=inv_susp, tax_confirmed=True)
        assert billing.objects(SdInvoice).get(inv_susp).status == "ISSUED"
        assert billing.objects(SdCustomer).get(cust_id).unbilled_exposure == Decimal("0.00")
        assert billing.objects(SdCustomer).get(cust_id).billed_exposure == Decimal("400000.00")

        # 4) Dispute tagging does NOT reduce billed_exposure, sends AuditTerminal alert
        cash.services.invoke(
            SdSalesService,
            "record_invoice_dispute",
            invoice_id=inv_susp,
            dispute_amount=Decimal("20000.00"),
            reason="客户提出质量扣款争议",
        )
        assert cash.objects(SdCustomer).get(cust_id).billed_exposure == Decimal("400000.00")

        # 5) Partial clearing 150,000 + Bank Receipt Bounce -> reverses clearing, freezes customer, sends AuditTerminal alert
        past_5d = datetime.now(timezone.utc) - timedelta(days=5)
        br_id = cash.services.invoke(
            SdSalesService,
            "register_bank_receipt",
            customer_id=cust_id,
            bank_receipt_no="BO-2026-BOUNCE",
            payer_name="北方重装制造有限公司",
            receipt_amount=Decimal("150000.00"),
            received_at=past_5d,
        ).return_value["收款回单编号"]
        cash.services.invoke(SdSalesService, "confirm_receipt_finality", receipt_id=br_id, policy_id=pol_id)
        cash.services.invoke(
            SdSalesService,
            "allocate_bank_receipt",
            receipt_id=br_id,
            invoice_id=inv_susp,
            allocate_amount=Decimal("150000.00"),
        )
        assert cash.objects(SdCustomer).get(cust_id).billed_exposure == Decimal("250000.00")

        bounce_res = cash.services.invoke(
            SdSalesService, "bounce_bank_receipt", receipt_id=br_id, bounce_code="R03 户名不符退汇"
        ).return_value
        assert bounce_res["红字冲销金额（元）"] == "150000.00"
        assert bounce_res["客户授信状态"] == "信用冻结禁入"
        assert cash.objects(SdCustomer).get(cust_id).billed_exposure == Decimal("400000.00")
        assert cash.objects(SdInvoice).get(inv_susp).status == "ISSUED"
        assert len(compliance.objects(SdControlAlertWorkItem).filter(customer_id=cust_id)) >= 2

        # 6) Overdue days > 31 blocks unfreeze until cleared
        steward.services.invoke(
            SdSalesService, "update_overdue_days", customer_id=cust_id, policy_id=pol_id, overdue_days=35
        )
        with pytest.raises(InvariantError) as exc_unf:
            compliance.services.invoke(
                SdSalesService,
                "unfreeze_customer_credit",
                customer_id=cust_id,
                policy_id=pol_id,
                reason="尝试带逾期解冻",
            )
        assert exc_unf.value.code == "UNFREEZE_OVERDUE_BLOCKED"

        # 7) Sign off 10 days ago (> 7 day objection period) -> new return blocked!
        fulfill.services.invoke(
            SdSalesService,
            "record_customer_signoff",
            delivery_id=dn_id,
            waybill_no="WB-999",
            receipt_no="RC-999",
            signed_qty=45,
            signed_at=datetime.now(timezone.utc) - timedelta(days=10),
        )
        with pytest.raises(InvariantError) as exc_obj:
            billing.services.invoke(
                SdSalesService, "create_return_order", pgi_id=pgi_id, return_qty=2, reason="超异议期退货"
            )
        assert exc_obj.value.code == "OBJECTION_PERIOD_EXPIRED"
    finally:
        rt.close()


def test_ratchet_p1_1_and_p2_1_post_payment_return_refund_closure_and_partial_credited_status() -> None:
    """Ratchet P1-1 & P2-1: paid invoice return never deadlocks (converts to refund payable + bank payout),
    partial-paid return splits cleanly between AR offset and refund payable, archived invoice blocks return up-front,
    and unpaid partial-credit invoice shows PARTIAL_CREDITED ('部分红冲待收款') rather than PARTIAL_CLEARED."""
    rt = OntologyRuntime(erp_sd, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        steward = rt.osdk(_actor("SdStewardRole", "human:steward_lin"))
        sales = rt.osdk(_actor("SdSalesRepRole", "human:sales_zhang"))
        fulfill = rt.osdk(_actor("SdFulfillmentRole", "human:fulfill_zhao"))
        billing = rt.osdk(_actor("SdBillingClerkRole", "human:billing_he"))
        cash = rt.osdk(_actor("SdCashApplierRole", "human:cash_chen"))
        compliance = rt.osdk(_actor("SdComplianceRole", "human:compliance_zhou"))
        pub = rt.osdk(Actor(actor_id="public:visitor", role="__public__"))

        pol_id = steward.services.invoke(SdSalesService, "create_policy").return_value["政策编号"]
        cust_id = steward.services.invoke(
            SdSalesService,
            "create_customer",
            customer_name="苏州智控精密设备有限公司",
            credit_code="91320500MA21X8890P",
            bank_account_name="苏州智控精密设备有限公司",
            requested_credit_limit=Decimal("500000.00"),
        ).return_value["客户编号"]
        compliance.services.invoke(
            SdSalesService, "approve_customer_credit", customer_id=cust_id, approved_credit_limit=Decimal("500000.00")
        )
        prod_id = steward.services.invoke(
            SdSalesService,
            "create_product",
            sku_code="SV-200",
            product_name="工业伺服控制器",
            list_price=Decimal("10000.00"),
            floor_price=Decimal("9000.00"),
            unit_cost=Decimal("6200.00"),
            initial_stock=50,
        ).return_value["商品编号"]

        # --- Case A (P1-1 exact UAT reproduction): Fully paid invoice INV-001 (10 units = 100k) -> return 2 units within 7d ---
        so1 = sales.services.invoke(
            SdSalesService, "create_sales_order", policy_id=pol_id, customer_id=cust_id, product_id=prod_id, ordered_qty=10, unit_price=Decimal("10000.00")
        ).return_value["销售订单号"]
        dn1 = fulfill.services.invoke(SdSalesService, "create_delivery", order_id=so1, planned_qty=10).return_value["交货单号"]
        fulfill.services.invoke(SdSalesService, "confirm_wms_pick", delivery_id=dn1, picked_qty=10)
        pgi1 = fulfill.services.invoke(SdSalesService, "post_goods_issue", delivery_id=dn1).return_value["发货过账凭证号"]
        fulfill.services.invoke(SdSalesService, "record_customer_signoff", delivery_id=dn1, waybill_no="SF-001", receipt_no="POD-001", signed_qty=10)
        inv1 = billing.services.invoke(SdSalesService, "create_invoice", pgi_id=pgi1, invoice_qty=10).return_value["蓝字发票号"]

        past_4d = datetime.now(timezone.utc) - timedelta(days=4)
        br1 = cash.services.invoke(
            SdSalesService, "register_bank_receipt", customer_id=cust_id, bank_receipt_no="BO-2026-001", payer_name="苏州智控精密设备有限公司", receipt_amount=Decimal("100000.00"), received_at=past_4d
        ).return_value["收款回单编号"]
        cash.services.invoke(SdSalesService, "confirm_receipt_finality", receipt_id=br1, policy_id=pol_id)
        cash.services.invoke(SdSalesService, "allocate_bank_receipt", receipt_id=br1, invoice_id=inv1, allocate_amount=Decimal("100000.00"))
        assert cash.objects(SdInvoice).get(inv1).status == "CLEARED"
        assert cash.objects(SdCustomer).get(cust_id).billed_exposure == Decimal("0.00")

        # Return 2 units against fully paid INV-001 (1 qualified + 1 scrap) -> MUST succeed into PENDING_REFUND!
        ret1 = billing.services.invoke(SdSalesService, "create_return_order", pgi_id=pgi1, return_qty=2, reason="签收7日异议期内退回2台").return_value["退货授权单号"]
        billing.services.invoke(SdSalesService, "inspect_return_disposition", return_order_id=ret1, qualified_qty=1, scrap_qty=1)
        cm1_res = billing.services.invoke(
            SdSalesService, "issue_credit_memo", return_order_id=ret1, invoice_id=inv1, credit_qty=2, credit_unit_price=Decimal("10000.00")
        ).return_value
        cm1_id = cm1_res["红字贷项凭证号"]
        assert cm1_res["冲减未结应收（元）"] == "0.00"
        assert cm1_res["转应付客户退款（元）"] == "20000.00"
        assert cm1_res["贷项结算状态"] == "待退客户货款"

        cm1 = billing.objects(SdCreditMemo).get(cm1_id)
        assert cm1.status == "PENDING_REFUND" and cm1.refund_payable_amount == Decimal("20000.00")
        assert billing.objects(SdReturnOrder).get(ret1).status == "CREDITED"
        cust_mid = billing.objects(SdCustomer).get(cust_id)
        assert cust_mid.billed_exposure == Decimal("0.00")  # Zero negative AR!
        assert cust_mid.refund_payable_balance == Decimal("20000.00")

        # Cannot deactivate customer while refund payable balance is still owed!
        with pytest.raises(InvariantError) as exc_deact:
            compliance.services.invoke(SdSalesService, "deactivate_customer", customer_id=cust_id)
        assert exc_deact.value.code == "DEACTIVATE_WITH_OPEN_EXPOSURE"

        # Cash applier settles customer refund -> REFUNDED, customer refund payable back to 0.00
        with pytest.raises(InvariantError) as exc_over_rf:
            cash.services.invoke(
                SdSalesService, "settle_customer_refund", credit_memo_id=cm1_id, refund_voucher_no="RF-ERR", refund_amount=Decimal("25000.00")
            )
        assert exc_over_rf.value.code == "REFUND_AMOUNT_INVALID"

        rf_res = cash.services.invoke(
            SdSalesService, "settle_customer_refund", credit_memo_id=cm1_id, refund_voucher_no="RF-2026-001", refund_amount=Decimal("20000.00")
        ).return_value
        assert rf_res["贷项结算状态"] == "已退款结清"
        assert cash.objects(SdCreditMemo).get(cm1_id).status == "REFUNDED"
        assert cash.objects(SdCustomer).get(cust_id).refund_payable_balance == Decimal("0.00")

        # Archiving INV-001 blocks any new physical return up-front (zero dead-end return!)
        billing.services.invoke(SdSalesService, "close_cleared_invoice", invoice_id=inv1)
        with pytest.raises(InvariantError) as exc_arch:
            billing.services.invoke(SdSalesService, "create_return_order", pgi_id=pgi1, return_qty=1, reason="已归档发票尝试退货")
        assert exc_arch.value.code == "INVOICE_ARCHIVED_RETURN_BLOCKED"

        # --- Case B (P2-1): Unpaid invoice INV-002 (5 units = 50k) -> partial return 2 units (20k) -> PARTIAL_CREDITED! ---
        so2 = sales.services.invoke(
            SdSalesService, "create_sales_order", policy_id=pol_id, customer_id=cust_id, product_id=prod_id, ordered_qty=5, unit_price=Decimal("10000.00")
        ).return_value["销售订单号"]
        dn2 = fulfill.services.invoke(SdSalesService, "create_delivery", order_id=so2, planned_qty=5).return_value["交货单号"]
        fulfill.services.invoke(SdSalesService, "confirm_wms_pick", delivery_id=dn2, picked_qty=5)
        pgi2 = fulfill.services.invoke(SdSalesService, "post_goods_issue", delivery_id=dn2).return_value["发货过账凭证号"]
        inv2 = billing.services.invoke(SdSalesService, "create_invoice", pgi_id=pgi2, invoice_qty=5).return_value["蓝字发票号"]

        ret2 = billing.services.invoke(SdSalesService, "create_return_order", pgi_id=pgi2, return_qty=2, reason="未收款部分退货").return_value["退货授权单号"]
        billing.services.invoke(SdSalesService, "inspect_return_disposition", return_order_id=ret2, qualified_qty=2, scrap_qty=0)
        cm2_res = billing.services.invoke(
            SdSalesService, "issue_credit_memo", return_order_id=ret2, invoice_id=inv2, credit_qty=2, credit_unit_price=Decimal("10000.00")
        ).return_value
        assert cm2_res["冲减未结应收（元）"] == "20000.00"
        assert cm2_res["转应付客户退款（元）"] == "0.00"
        assert cm2_res["贷项结算状态"] == "已冲减应收结清"
        assert cm2_res["原蓝字发票状态"] == "部分红冲待收款"
        assert billing.objects(SdInvoice).get(inv2).status == "PARTIAL_CREDITED"
        assert billing.objects(SdCustomer).get(cust_id).billed_exposure == Decimal("30000.00")

        # Public portal ALSO displays '部分红冲待收款' (never '部分收款核销')!
        pub_invs = pub.services.invoke(
            PublicCustomerOrderPortal, "list_customer_invoices", customer_id=cust_id, credit_code_last4="890P"
        )
        inv2_row = next(r for r in pub_invs if r["发票编号"] == inv2)
        assert inv2_row["发票状态"] == "部分红冲待收款"
        assert inv2_row["已收款核销"] == "0.00"
        assert inv2_row["已红字冲减"] == "20000.00"
        assert inv2_row["未结应收余额"] == "30000.00"

        # --- Case C: Mixed split on partially paid invoice (paid 25k of 30k remaining, then return 1 unit = 10k -> 5k AR offset + 5k refund payable!) ---
        br2 = cash.services.invoke(
            SdSalesService, "register_bank_receipt", customer_id=cust_id, bank_receipt_no="BO-2026-002", payer_name="苏州智控精密设备有限公司", receipt_amount=Decimal("25000.00"), received_at=past_4d
        ).return_value["收款回单编号"]
        cash.services.invoke(SdSalesService, "confirm_receipt_finality", receipt_id=br2, policy_id=pol_id)
        cash.services.invoke(SdSalesService, "allocate_bank_receipt", receipt_id=br2, invoice_id=inv2, allocate_amount=Decimal("25000.00"))
        assert cash.objects(SdInvoice).get(inv2).status == "PARTIAL_CLEARED"
        assert cash.objects(SdCustomer).get(cust_id).billed_exposure == Decimal("5000.00")

        ret3 = billing.services.invoke(SdSalesService, "create_return_order", pgi_id=pgi2, return_qty=1, reason="部分收款后再退1台").return_value["退货授权单号"]
        billing.services.invoke(SdSalesService, "inspect_return_disposition", return_order_id=ret3, qualified_qty=1, scrap_qty=0)
        cm3_res = billing.services.invoke(
            SdSalesService, "issue_credit_memo", return_order_id=ret3, invoice_id=inv2, credit_qty=1, credit_unit_price=Decimal("10000.00")
        ).return_value
        assert cm3_res["冲减未结应收（元）"] == "5000.00"
        assert cm3_res["转应付客户退款（元）"] == "5000.00"
        assert cm3_res["贷项结算状态"] == "待退客户货款"
        assert cash.objects(SdInvoice).get(inv2).status == "CLEARED"
        assert cash.objects(SdCustomer).get(cust_id).billed_exposure == Decimal("0.00")
        assert cash.objects(SdCustomer).get(cust_id).refund_payable_balance == Decimal("5000.00")
    finally:
        rt.close()


def test_ratchet_p1_2_cogs_side_channel_sealed_for_sales_rep() -> None:
    """Ratchet P1-2: Sales Rep cannot observe unit cost OR derived total COGS on PGI/CreditMemo/ReturnOrder
    or via side-channel queries/services, while Finance/Compliance can audit COGS via role-gated readonly service."""
    rt = OntologyRuntime(erp_sd, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        steward = rt.osdk(_actor("SdStewardRole", "human:steward_lin"))
        sales = rt.osdk(_actor("SdSalesRepRole", "human:sales_zhang"))
        fulfill = rt.osdk(_actor("SdFulfillmentRole", "human:fulfill_zhao"))
        billing = rt.osdk(_actor("SdBillingClerkRole", "human:billing_he"))
        compliance = rt.osdk(_actor("SdComplianceRole", "human:compliance_zhou"))

        pol_id = steward.services.invoke(SdSalesService, "create_policy").return_value["政策编号"]
        cust_id = steward.services.invoke(
            SdSalesService,
            "create_customer",
            customer_name="苏州智控精密设备有限公司",
            credit_code="91320500MA21X8891Q",
            bank_account_name="苏州智控精密设备有限公司",
            requested_credit_limit=Decimal("300000.00"),
        ).return_value["客户编号"]
        compliance.services.invoke(
            SdSalesService, "approve_customer_credit", customer_id=cust_id, approved_credit_limit=Decimal("300000.00")
        )
        prod_id = steward.services.invoke(
            SdSalesService,
            "create_product",
            sku_code="SV-200",
            product_name="工业伺服控制器",
            list_price=Decimal("10000.00"),
            floor_price=Decimal("9000.00"),
            unit_cost=Decimal("6200.00"),
            initial_stock=30,
        ).return_value["商品编号"]

        so_id = sales.services.invoke(
            SdSalesService, "create_sales_order", policy_id=pol_id, customer_id=cust_id, product_id=prod_id, ordered_qty=10, unit_price=Decimal("10000.00")
        ).return_value["销售订单号"]
        dn_id = fulfill.services.invoke(SdSalesService, "create_delivery", order_id=so_id, planned_qty=10).return_value["交货单号"]
        fulfill.services.invoke(SdSalesService, "confirm_wms_pick", delivery_id=dn_id, picked_qty=10)
        pgi_id = fulfill.services.invoke(SdSalesService, "post_goods_issue", delivery_id=dn_id).return_value["发货过账凭证号"]

        # Pre-invoice return of 1 unit (6,200 COGS reversal) + invoice 9 + post-invoice return 2 (12,400 COGS reversal)
        ret_pre = billing.services.invoke(SdSalesService, "create_return_order", pgi_id=pgi_id, return_qty=1, reason="开票前退1台").return_value["退货授权单号"]
        billing.services.invoke(SdSalesService, "inspect_return_disposition", return_order_id=ret_pre, qualified_qty=1, scrap_qty=0)
        billing.services.invoke(SdSalesService, "settle_pre_invoice_return", return_order_id=ret_pre)

        inv_id = billing.services.invoke(SdSalesService, "create_invoice", pgi_id=pgi_id, invoice_qty=9).return_value["蓝字发票号"]
        ret_post = billing.services.invoke(SdSalesService, "create_return_order", pgi_id=pgi_id, return_qty=2, reason="开票后退2台").return_value["退货授权单号"]
        billing.services.invoke(SdSalesService, "inspect_return_disposition", return_order_id=ret_post, qualified_qty=2, scrap_qty=0)
        cm_id = billing.services.invoke(
            SdSalesService, "issue_credit_memo", return_order_id=ret_post, invoice_id=inv_id, credit_qty=2, credit_unit_price=Decimal("10000.00")
        ).return_value["红字贷项凭证号"]

        # Sales rep sees '***' on ALL cost envelopes across Product, PGI, CreditMemo, and ReturnOrder!
        assert sales.objects(SdProduct).get(prod_id).pricing_secret_envelope == "***"
        assert sales.objects(SdPgiVoucher).get(pgi_id).cogs_secret_envelope == "***"
        assert sales.objects(SdCreditMemo).get(cm_id).cogs_reversal_secret_envelope == "***"
        assert sales.objects(SdReturnOrder).get(ret_pre).pre_invoice_cogs_secret_envelope == "***"
        assert "62000" not in str(sales.objects(SdPgiVoucher).get(pgi_id).to_dict())
        assert "12400" not in str(sales.objects(SdCreditMemo).get(cm_id).to_dict())
        assert "6200" not in str(sales.objects(SdReturnOrder).get(ret_pre).to_dict())

        # Anti-side-channel filter/order/aggregate blocked on COGS envelopes
        with pytest.raises(SideChannelViolationError):
            sales.objects(SdPgiVoucher).where(cogs_secret_envelope__contains="62000").all()
        with pytest.raises(SideChannelViolationError):
            sales.objects(SdCreditMemo).order_by("cogs_reversal_secret_envelope").all()

        # Role-gated GeneralLedgerApi COGS query blocks SalesRep (EXTERNAL_TARGET_FORBIDDEN)
        with pytest.raises(PermissionDeniedError) as exc_gl:
            sales.call_readonly(GeneralLedgerApi, "query_customer_cogs_summary", customer_id=cust_id)
        assert exc_gl.value.code == "EXTERNAL_TARGET_FORBIDDEN"
        # Meanwhile admin (unmasked) or reconciliation probe can unpack exact net COGS
        admin_sdk = rt.osdk(Actor(actor_id="test:admin", role="admin", unmasked=True))
        pgi_raw = admin_sdk.objects(SdPgiVoucher).get(pgi_id)
        cm_raw = admin_sdk.objects(SdCreditMemo).get(cm_id)
        ret_pre_raw = admin_sdk.objects(SdReturnOrder).get(ret_pre)
        assert "AMT=62000.00" in pgi_raw.cogs_secret_envelope
        assert "AMT=12400.00" in cm_raw.cogs_reversal_secret_envelope
        assert "AMT=6200.00" in ret_pre_raw.pre_invoice_cogs_secret_envelope
    finally:
        rt.close()
