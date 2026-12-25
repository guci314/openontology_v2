"""企业销售分销、信用控制与发货开票（ERP SD）运行态接线、双世界对账、零死信与 M0 交互安全回归测试。"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from examples.erp_sd.domain import erp_sd_domain as dom
from examples.erp_sd.runtime import (
    ErpSdExternalLedgerStore,
    build_gateway,
    build_reconciliation_probe,
    build_runtime,
)
from openontology import Actor
from openontology.errors import InvariantError, NotFoundError, PermissionDeniedError
from openontology.runtime.falsifier import DifferentialFalsifier

ORG_RLS = {"sales_org": dom.DEFAULT_SALES_ORG}
RUNTIME_FILE = str(Path(__file__).resolve().parents[1] / "runtime" / "erp_sd_runtime.py")


def _actor(role: str, actor_id: str | None = None) -> Actor:
    return Actor(actor_id=actor_id or f"test:{role}", role=role, rls_tags=ORG_RLS)


def test_runtime_wiring_full_o2c_outbox_push_and_reconciliation(tmp_path: Path) -> None:
    """Full O2C + post-payment return refund + bounce + audit terminal relay + Popperian dual-world reconciliation."""
    db_file = tmp_path / "brain.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        steward = rt.osdk(_actor("SdStewardRole", "human:steward_lin"))
        sales = rt.osdk(_actor("SdSalesRepRole", "human:sales_zhang"))
        fulfill = rt.osdk(_actor("SdFulfillmentRole", "human:fulfill_zhao"))
        billing = rt.osdk(_actor("SdBillingClerkRole", "human:billing_he"))
        cash = rt.osdk(_actor("SdCashApplierRole", "human:cash_chen"))
        compliance = rt.osdk(_actor("SdComplianceRole", "human:compliance_zhou"))
        credit_li = rt.osdk(Actor(actor_id="organ:credit_li", role="CreditApprovalTerminal", rls_tags=ORG_RLS))
        auditor_sun = rt.osdk(Actor(actor_id="organ:auditor_sun", role="AuditTerminal", rls_tags=ORG_RLS))
        auditor_qiu = rt.osdk(Actor(actor_id="organ:auditor_qiu", role="AuditTerminal", rls_tags=ORG_RLS))

        # 1) Policy + Customer (KEY_AUDIT) + Product
        pol_id = steward.services.invoke(
            dom.SdSalesService,
            "create_policy",
            high_value_credit_memo_threshold=Decimal("50000.00"),
        ).return_value["政策编号"]
        cust_id = steward.services.invoke(
            dom.SdSalesService,
            "create_customer",
            customer_name="华东重工股份有限公司",
            credit_code="91310000MA1RT001X9",
            bank_account_name="华东重工股份有限公司",
            requested_credit_limit=Decimal("500000.00"),
            customer_scale="KEY_AUDIT",
        ).return_value["客户编号"]
        compliance.services.invoke(
            dom.SdSalesService,
            "approve_customer_credit",
            customer_id=cust_id,
            approved_credit_limit=Decimal("500000.00"),
        )
        prod_id = steward.services.invoke(
            dom.SdSalesService,
            "create_product",
            sku_code="HP-500",
            product_name="重载工业柱塞泵",
            list_price=Decimal("10000.00"),
            floor_price=Decimal("9000.00"),
            unit_cost=Decimal("6200.00"),
            initial_stock=120,
        ).return_value["商品编号"]

        # 2) Order 1 triggers Credit Freeze (600,000 > 500,000) -> CreditApprovalTerminal Post-Commit relay releases!
        so1_res = sales.services.invoke(
            dom.SdSalesService,
            "create_sales_order",
            policy_id=pol_id,
            customer_id=cust_id,
            product_id=prod_id,
            ordered_qty=60,
            unit_price=Decimal("10000.00"),
            approver_actor_id="organ:credit_li",
        ).return_value
        so1_id = so1_res["销售订单号"]
        wi1_id = so1_res["审批待办号"]
        assert so1_res["订单状态"] == "冻结待审批"

        credit_li.work_items.start(wi1_id)
        credit_li.work_items.complete(
            wi1_id,
            resolution="核查战略大客户信用可控，全额批准放行",
            result_payload={"decision": "APPROVED", "approved_amount": "600000.00", "comment": "同意全额放行"},
        )
        so1_after = sales.objects(dom.SdSalesOrder).get(so1_id)
        assert so1_after is not None and so1_after.status == "RELEASED" and so1_after.atp_locked_qty == 60

        # 3) Delivery -> WMS short-pick (55 picked, 5 short) -> PGI -> System tax timeout -> Reconcile Blue Invoice
        dn1_id = fulfill.services.invoke(
            dom.SdSalesService, "create_delivery", order_id=so1_id, planned_qty=60
        ).return_value["交货单号"]
        fulfill.services.invoke(
            dom.SdSalesService,
            "confirm_wms_pick",
            delivery_id=dn1_id,
            picked_qty=55,
            shortage_reason="库位5台包装划伤释放",
            shortage_is_quality_hold=False,
        )
        pgi1_id = fulfill.services.invoke(dom.SdSalesService, "post_goods_issue", delivery_id=dn1_id).return_value["发货过账凭证号"]
        fulfill.services.invoke(
            dom.SdSalesService,
            "record_customer_signoff",
            delivery_id=dn1_id,
            waybill_no="WB-2026-8801",
            receipt_no="SD-2026-8801",
            signed_qty=55,
        )

        # Pre-invoice return of 5 units (tests GeneralLedgerApi.post_pre_invoice_return + WmsFulfillmentApi.restock_return)
        ret_pre = billing.services.invoke(
            dom.SdSalesService, "create_return_order", pgi_id=pgi1_id, return_qty=5, reason="验货外观不良退回5台"
        ).return_value["退货授权单号"]
        billing.services.invoke(
            dom.SdSalesService, "inspect_return_disposition", return_order_id=ret_pre, qualified_qty=3, scrap_qty=2
        )
        billing.services.invoke(dom.SdSalesService, "settle_pre_invoice_return", return_order_id=ret_pre)

        # Bill remaining 50 units via suspended -> reconciled flow (500,000.00)
        inv1_id = billing.services.invoke(
            dom.SdSalesService,
            "register_tax_timeout_suspension",
            pgi_id=pgi1_id,
            invoice_qty=50,
        ).return_value["蓝字发票号"]
        billing.services.invoke(dom.SdSalesService, "reconcile_suspended_invoice", invoice_id=inv1_id, tax_confirmed=True)

        # 4) Post-invoice high-value return (10 units = 100,000 > 50,000 threshold) -> Compliance clear -> Directed AuditTerminal isolation & Post-Commit relay!
        ret_post = billing.services.invoke(
            dom.SdSalesService, "create_return_order", pgi_id=pgi1_id, return_qty=10, reason="批量质量复检退回10台"
        ).return_value["退货授权单号"]
        billing.services.invoke(
            dom.SdSalesService, "inspect_return_disposition", return_order_id=ret_post, qualified_qty=8, scrap_qty=2
        )
        clr_res = compliance.services.invoke(
            dom.SdSalesService, "clear_return_for_credit", return_order_id=ret_post, auditor_actor_id="organ:auditor_sun"
        ).return_value
        alt1_id = clr_res["稽核预警单号"]
        # Cross-person isolation on AuditTerminal: auditor_qiu cannot claim auditor_sun's alert!
        with pytest.raises(PermissionDeniedError):
            auditor_qiu.work_items.start(alt1_id)
        auditor_sun.work_items.start(alt1_id)
        auditor_sun.work_items.complete(
            alt1_id,
            resolution="大额红冲已核查备案",
            result_payload={"acknowledged": True, "remediation_note": "复核链路完整"},
        )
        assert compliance.objects(dom.SdControlAlertWorkItem).get(alt1_id).audit_closed is True

        billing.services.invoke(
            dom.SdSalesService,
            "issue_credit_memo",
            return_order_id=ret_post,
            invoice_id=inv1_id,
            credit_qty=10,
            credit_unit_price=Decimal("10000.00"),
        )
        # INV-001 now has 0 cash paid and 100,000 red-credited -> status MUST be PARTIAL_CREDITED!
        assert billing.objects(dom.SdInvoice).get(inv1_id).status == "PARTIAL_CREDITED"

        # 5) Bank receipts: br1 clears 400,000 (full remaining balance -> INV-001 CLEARED), then post-payment return 2 units (20,000 -> refund payout!), br2 bounces!
        past_4d = datetime.now(timezone.utc) - timedelta(days=4)
        br1_id = cash.services.invoke(
            dom.SdSalesService,
            "register_bank_receipt",
            customer_id=cust_id,
            bank_receipt_no="BO-2026-RT01",
            payer_name="华东重工股份有限公司",
            receipt_amount=Decimal("400000.00"),
            received_at=past_4d,
        ).return_value["收款回单编号"]
        cash.services.invoke(dom.SdSalesService, "confirm_receipt_finality", receipt_id=br1_id, policy_id=pol_id)
        cash.services.invoke(
            dom.SdSalesService,
            "allocate_bank_receipt",
            receipt_id=br1_id,
            invoice_id=inv1_id,
            allocate_amount=Decimal("400000.00"),
        )
        assert cash.objects(dom.SdInvoice).get(inv1_id).status == "CLEARED"

        # Post-payment return of 2 units (20,000 <= 50k threshold) -> PENDING_REFUND -> bank refund payout!
        ret_paid = billing.services.invoke(
            dom.SdSalesService, "create_return_order", pgi_id=pgi1_id, return_qty=2, reason="已收款发票异议期退回2台"
        ).return_value["退货授权单号"]
        billing.services.invoke(
            dom.SdSalesService, "inspect_return_disposition", return_order_id=ret_paid, qualified_qty=1, scrap_qty=1
        )
        cm_paid_id = billing.services.invoke(
            dom.SdSalesService,
            "issue_credit_memo",
            return_order_id=ret_paid,
            invoice_id=inv1_id,
            credit_qty=2,
            credit_unit_price=Decimal("10000.00"),
        ).return_value["红字贷项凭证号"]
        assert cash.objects(dom.SdCustomer).get(cust_id).refund_payable_balance == Decimal("20000.00")
        cash.services.invoke(
            dom.SdSalesService,
            "settle_customer_refund",
            credit_memo_id=cm_paid_id,
            refund_voucher_no="RF-2026-RT01",
            refund_amount=Decimal("20000.00"),
        )
        assert cash.objects(dom.SdCustomer).get(cust_id).refund_payable_balance == Decimal("0.00")
        assert cash.objects(dom.SdCreditMemo).get(cm_paid_id).status == "REFUNDED"

        # Register a second receipt and bounce it (triggers AuditTerminal alert -> reject branch too!)
        br2_id = cash.services.invoke(
            dom.SdSalesService,
            "register_bank_receipt",
            customer_id=cust_id,
            bank_receipt_no="BO-2026-RT02",
            payer_name="华东重工股份有限公司",
            receipt_amount=Decimal("50000.00"),
            received_at=past_4d,
        ).return_value["收款回单编号"]
        bounce_res = cash.services.invoke(
            dom.SdSalesService,
            "bounce_bank_receipt",
            receipt_id=br2_id,
            bounce_code="R03 退汇测试",
            auditor_actor_id="organ:auditor_sun",
        ).return_value
        alt2_id = bounce_res["稽核预警单号"]
        auditor_sun.work_items.start(alt2_id)
        auditor_sun.work_items.reject(alt2_id, reason="退回补充银行退汇原件影印件")
        assert compliance.objects(dom.SdControlAlertWorkItem).get(alt2_id).audit_closed is True

        # Unfreeze customer after verification
        compliance.services.invoke(
            dom.SdSalesService, "unfreeze_customer_credit", customer_id=cust_id, policy_id=pol_id, reason="已核实无实际资金缺口，准予解冻"
        )

        # 6) Public RuntimeGateway enforces secondary credit_code_last4 check & returns zero secret leakage
        gw = build_gateway(rt)
        with pytest.raises(InvariantError) as exc_gw_bad:
            gw.invoke_service(dom.PublicCustomerOrderPortal, "list_customer_orders", customer_id=cust_id, credit_code_last4="0000")
        assert exc_gw_bad.value.code == "PUBLIC_VERIFY_FAILED"

        pub_orders = gw.invoke_service(
            dom.PublicCustomerOrderPortal, "list_customer_orders", customer_id=cust_id, credit_code_last4="01X9"
        ).result
        pub_invs = gw.invoke_service(
            dom.PublicCustomerOrderPortal, "list_customer_invoices", customer_id=cust_id, credit_code_last4="01X9"
        ).result
        assert len(pub_orders) == 1 and pub_orders[0]["已发货数量"] == 55
        assert len(pub_invs) == 1 and pub_invs[0]["未结应收余额"] == "0.00"
        assert pub_invs[0]["红冲转待退款"] == "20000.00"
        assert "6200" not in str(pub_orders) and "9000" not in str(pub_orders)

        # 7) Verify physical external SQLite store populated ALL 6 expected tables
        store: ErpSdExternalLedgerStore = getattr(rt, "_ext_ledger_store")
        phys = store.physical_tables_snapshot()
        for tbl in ErpSdExternalLedgerStore.EXPECTED_TABLES:
            assert tbl in phys and phys[tbl]["row_count"] >= 1, f"Expected populated table {tbl}, got {phys.get(tbl)}"

        # 8) Popperian Dual-World Homomorphism & ΔS_ext zero-mismatch check (including refund payable & net COGS!)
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
        assert sorted(rep.coverage.work_item_branches["SdControlAlertWorkItem"]) == ["COMPLETED", "REJECTED"]
    finally:
        rt.close()

    # 9) Persisted db_path X-ray via fde_tools clones sibling adapters.sqlite3 and stays CORROBORATED!
    from openontology.mcp.fde_tools import verify_differential_falsification as mcp_verify_df

    xray = mcp_verify_df(
        runtime_module=RUNTIME_FILE,
        db_path=str(db_file),
        require_probe=True,
        run_bfs_exploration=False,
        run_adversarial=False,
    )
    assert xray["verdict"] == "CORROBORATED", f"Persisted db_path X-ray mismatch: {xray['counterexamples']}"
    assert xray["coverage"]["homomorphism_mismatch_count"] == 0


def test_m0_ergonomics_toctou_sod_actors_and_friendly_labels(tmp_path: Path) -> None:
    """Verify TOCTOU dry_run->commit stability, 2nd-line SoD, actor roster, and Chinese M0 labels."""
    from openontology.mcp._m0_worker_helpers import format_object_label, friendly_error

    db_file = tmp_path / "brain_m0.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        steward = rt.osdk(_actor("SdStewardRole", "human:steward_lin"))
        compliance = rt.osdk(_actor("SdComplianceRole", "human:compliance_zhou"))

        # 1) TOCTOU regression: dry_run -> sleep -> invoke(expected_diff_hash) succeeds with auto-stamped effective_from
        dry_pol = steward.actions.dry_run(
            "SdSalesService.create_policy",
            policy_name="防TOCTOU误报回归政策",
        )
        time.sleep(0.02)
        committed = steward.actions.invoke(
            "SdSalesService.create_policy",
            expected_diff_hash=dry_pol.diff_hash,
            policy_name="防TOCTOU误报回归政策",
        )
        assert committed.status == "COMMITTED"
        pol_id = committed.return_value["政策编号"]

        dry_ret = steward.actions.dry_run("SdSalesService.retire_policy", policy_id=pol_id)
        time.sleep(0.02)
        retired = steward.actions.invoke(
            "SdSalesService.retire_policy",
            expected_diff_hash=dry_ret.diff_hash,
            policy_id=pol_id,
        )
        assert retired.status == "COMMITTED"

        # 2) Strict 2nd-line SoD: SdComplianceRole cannot execute any 1st-line sales/ops/billing/cash action
        for forbidden_act in (
            "SdSalesService.create_policy",
            "SdSalesService.create_customer",
            "SdSalesService.create_product",
            "SdSalesService.create_sales_order",
            "SdSalesService.create_delivery",
            "SdSalesService.post_goods_issue",
            "SdSalesService.create_invoice",
            "SdSalesService.issue_credit_memo",
            "SdSalesService.allocate_bank_receipt",
            "SdSalesService.settle_customer_refund",
        ):
            with pytest.raises(PermissionDeniedError):
                compliance.actions.invoke(forbidden_act)

        # 3) Registered Chinese actors: all 6 internal roles + >=2 actors per trust='organ' terminal
        actors = rt.actors.list()
        actor_ids = {a.actor_id for a in actors}
        assert {
            "human:steward_lin",
            "human:sales_zhang",
            "human:fulfill_zhao",
            "human:billing_he",
            "human:cash_chen",
            "human:compliance_zhou",
            "organ:credit_li",
            "organ:director_wang",
            "organ:auditor_qiu",
            "organ:auditor_sun",
        } <= actor_ids

        # 4) M0 friendly labels & Chinese error rendering (zero English role/actor leaks!)
        so_lbl = format_object_label(
            dom.SdSalesOrder,
            {
                "id": "SO-002",
                "customer_name": "苏州智控精密设备有限公司",
                "order_title": "[待发]工业伺服控制器×10台",
                "created_by_actor": "human:sales_zhang",
                "sales_org": dom.DEFAULT_SALES_ORG,
                "status": "RELEASED",
            },
            {},
        )
        assert "苏州智控精密设备有限公司" in so_lbl and "SO-002" in so_lbl
        assert "human:sales_zhang" not in so_lbl

        apr_lbl = format_object_label(
            dom.SdOrderApprovalWorkItem,
            {
                "item_id": "APR-001",
                "customer_name": "苏州智控精密设备有限公司",
                "approval_title": "SO-001·信用超限冻结",
                "from_role": "SdSalesRepRole",
                "reply_role": "SdComplianceRole",
                "status": "OPEN",
            },
            {},
        )
        assert "苏州智控精密设备有限公司" in apr_lbl and "SO-001" in apr_lbl
        assert "SdSalesRepRole" not in apr_lbl and "SdComplianceRole" not in apr_lbl

        code, msg = friendly_error(
            NotFoundError("SdSalesOrder:SO-999 not found"),
            entity_labels={"SdSalesOrder": "销售订单主单"},
        )
        assert code == "NOT_FOUND"
        assert "SdSalesOrder" not in msg and "SO-999" in msg and "销售订单主单" in msg
    finally:
        rt.close()


def test_ratchet_m0_worker_forms_dropdowns_cogs_masking_and_audit_isolation(tmp_path: Path) -> None:
    """Double Meta-Ratchet for P1-2, P1-3, P1-4, P2-2, P2-3 & AuditTerminal isolation via real isolated M0 subprocesses."""
    from openontology.mcp.m0_tools import M0SessionManager, OpenSessionParams

    db_file = tmp_path / "brain_ratchet.sqlite3"
    mgr = M0SessionManager(session_store_path=tmp_path / "sessions.json")

    def _open(role: str, actor_id: str, *, surface: str = "role") -> str:
        res = mgr.open_session(
            OpenSessionParams(
                runtime_module=RUNTIME_FILE,
                role=role,
                actor_id=actor_id,
                surface=surface,  # type: ignore[arg-type]
                mode="live",
                db_path=str(db_file),
                emit_cards=True,
            )
        )
        return str(res["session_id"])

    try:
        s_steward = _open("SdStewardRole", "human:steward_lin")
        s_sales = _open("SdSalesRepRole", "human:sales_zhang")
        s_fulfill = _open("SdFulfillmentRole", "human:fulfill_zhao")
        s_billing = _open("SdBillingClerkRole", "human:billing_he")
        s_cash = _open("SdCashApplierRole", "human:cash_chen")
        s_comp = _open("SdComplianceRole", "human:compliance_zhou")
        s_sun = _open("AuditTerminal", "organ:auditor_sun", surface="mailbox")
        s_qiu = _open("AuditTerminal", "organ:auditor_qiu", surface="mailbox")

        # --- Ratchet P2-3: Zero truncated entity labels (every entity label <= 20 chars & no '…') ---
        steward_hb = mgr.call(s_steward, "get_role_handbook", {})
        ent_labels = steward_hb["card"]["payload"]["shortcuts"]["entity_labels"]
        for ename, elbl in ent_labels.items():
            assert "…" not in elbl and len(elbl) <= 20, f"Entity label truncated for {ename}: {elbl!r}"

        # --- Ratchet P1-4: Production billing form has ZERO simulate_tax_timeout toggle & ui_hidden op hidden ---
        billing_wb = mgr.call(s_billing, "get_role_handbook", {})["card"]["payload"]["shortcuts"]["write_ops"]
        billing_op_names = {op["name"] for op in billing_wb}
        assert "SdSalesService.create_invoice" in billing_op_names
        assert "SdSalesService.register_tax_timeout_suspension" not in billing_op_names
        inv_form = mgr.call(s_billing, "dry_run_action", {"action": "SdSalesService.create_invoice", "form_only": True})
        inv_props = inv_form["input_schema"]["properties"]
        assert set(inv_props.keys()) == {"pgi_id", "invoice_qty"}
        assert "simulate_tax_timeout" not in inv_props

        # --- Build real business records through isolated M0 subprocesses ---
        pol_id = mgr.call(s_steward, "invoke_action", {"action": "SdSalesService.create_policy", "params": {}})["result"]["return_value"]["政策编号"]
        cust_id = mgr.call(
            s_steward,
            "invoke_action",
            {
                "action": "SdSalesService.create_customer",
                "params": {
                    "customer_name": "苏州智控精密设备有限公司",
                    "credit_code": "91320500MA21X8890P",
                    "bank_account_name": "苏州智控精密设备有限公司",
                    "requested_credit_limit": "200000.00",
                },
            },
        )["result"]["return_value"]["客户编号"]
        mgr.call(
            s_comp,
            "invoke_action",
            {
                "action": "SdSalesService.approve_customer_credit",
                "params": {"customer_id": cust_id, "approved_credit_limit": "200000.00"},
            },
        )
        prod_id = mgr.call(
            s_steward,
            "invoke_action",
            {
                "action": "SdSalesService.create_product",
                "params": {
                    "sku_code": "SV-200",
                    "product_name": "工业伺服控制器 SV-200",
                    "list_price": "10000.00",
                    "floor_price": "9000.00",
                    "unit_cost": "6200.00",
                    "initial_stock": 30,
                },
            },
        )["result"]["return_value"]["商品编号"]

        # Create 1 FROZEN order (SO-001, 500k) and 1 RELEASED order (SO-002, 100k)
        so_frz_dry = mgr.call(
            s_sales,
            "dry_run_action",
            {
                "action": "SdSalesService.create_sales_order",
                "params": {
                    "policy_id": pol_id,
                    "customer_id": cust_id,
                    "product_id": prod_id,
                    "ordered_qty": 50,
                    "unit_price": "10000.00",
                    "approver_actor_id": "organ:credit_li",
                },
            },
        )
        # Ratchet P2-2: dry_run return_value uses pure Chinese keys & Chinese actor/status labels!
        frz_ret = so_frz_dry["card"]["payload"]["return_value"]
        assert "销售订单号" in frz_ret and frz_ret["指派审批人"] == "李涛（信控审批）"
        assert "order_id" not in frz_ret and "organ:credit_li" not in json.dumps(frz_ret, ensure_ascii=False)
        assert "review_frozen_order" not in json.dumps(so_frz_dry["card"]["payload"]["diffs"], ensure_ascii=False)

        so_frz_commit = mgr.call(
            s_sales,
            "invoke_action",
            {
                "action": "SdSalesService.create_sales_order",
                "params": {
                    "policy_id": pol_id,
                    "customer_id": cust_id,
                    "product_id": prod_id,
                    "ordered_qty": 50,
                    "unit_price": "10000.00",
                    "approver_actor_id": "organ:credit_li",
                },
            },
        )
        apr_id = so_frz_commit["result"]["return_value"]["审批待办号"]

        so_ok_id = mgr.call(
            s_sales,
            "invoke_action",
            {
                "action": "SdSalesService.create_sales_order",
                "params": {
                    "policy_id": pol_id,
                    "customer_id": cust_id,
                    "product_id": prod_id,
                    "ordered_qty": 10,
                    "unit_price": "10000.00",
                },
            },
        )["result"]["return_value"]["销售订单号"]

        # --- Ratchet P1-3 (create_delivery dropdown): excludes FROZEN SO-001, shows ¥100000.00 (NOT ¥10000.00), ZERO human:sales_zhang ---
        del_form = mgr.call(s_fulfill, "dry_run_action", {"action": "SdSalesService.create_delivery", "form_only": True})
        del_opts = del_form["input_schema"]["properties"]["order_id"]["x-oo-options"]
        assert len(del_opts) == 1 and del_opts[0]["value"] == so_ok_id
        assert "¥100000.00" in del_opts[0]["label"] and "¥10000.00" not in del_opts[0]["label"]
        assert "苏州智控精密设备有限公司" in del_opts[0]["label"]
        assert "human:sales_zhang" not in del_opts[0]["label"]

        # --- Ratchet P1-3 (apply_approval_receipt dropdown): shows customer + order + ¥500000.00, ZERO English role names ---
        apr_form = mgr.call(s_comp, "dry_run_action", {"action": "SdSalesService.apply_approval_receipt", "form_only": True})
        apr_opts = apr_form["input_schema"]["properties"]["item_id"]["x-oo-options"]
        apr_opt = next(o for o in apr_opts if o["value"] == apr_id)
        assert "苏州智控精密设备有限公司" in apr_opt["label"] and "¥500000.00" in apr_opt["label"]
        assert "SdSalesRepRole" not in apr_opt["label"] and "SdComplianceRole" not in apr_opt["label"]

        # Complete Delivery -> Pick -> PGI -> Invoice
        dn_id = mgr.call(
            s_fulfill,
            "invoke_action",
            {"action": "SdSalesService.create_delivery", "params": {"order_id": so_ok_id, "planned_qty": 10}},
        )["result"]["return_value"]["交货单号"]
        mgr.call(
            s_fulfill,
            "invoke_action",
            {"action": "SdSalesService.confirm_wms_pick", "params": {"delivery_id": dn_id, "picked_qty": 10}},
        )
        pgi_id = mgr.call(
            s_fulfill,
            "invoke_action",
            {"action": "SdSalesService.post_goods_issue", "params": {"delivery_id": dn_id}},
        )["result"]["return_value"]["发货过账凭证号"]

        # --- Ratchet P1-2 & P1-3: Sales Rep PGI/Order cards zero plaintext COGS, zero human:sales_zhang in fields/interactions, '0.00' NOT redacted! ---
        pgi_card_sales = mgr.call(s_sales, "query_objects", {"entity": "SdPgiVoucher", "where": {"id": pgi_id}})["card"]
        pgi_fields_and_links = json.dumps(
            {"fields": pgi_card_sales["payload"]["fields"], "interactions": pgi_card_sales["interactions"]},
            ensure_ascii=False,
        )
        assert "human:sales_zhang" not in pgi_fields_and_links
        assert "苏州智控精密设备有限公司" in pgi_fields_and_links
        pgi_card_json = json.dumps(pgi_card_sales, ensure_ascii=False)
        assert "62000" not in pgi_card_json and "6200" not in pgi_card_json
        so_card_sales = mgr.call(s_sales, "query_objects", {"entity": "SdSalesOrder", "where": {"id": so_ok_id}})["card"]
        so_card_json = json.dumps(so_card_sales, ensure_ascii=False)
        assert "62000" not in so_card_json and "6200" not in so_card_json
        assert '"0.00"' in so_card_json

        # Role-gated GeneralLedgerApi COGS query: Compliance succeeds, Sales Rep does not see it!
        cogs_res = mgr.call(
            s_comp,
            "call_readonly_service",
            {"service": "GeneralLedgerApi", "operation": "query_customer_cogs_summary", "params": {"customer_id": cust_id}},
        )
        assert cogs_res["result"]["累计发货结转成本（元）"] == "62000.00"
        sales_ro = mgr.call(s_sales, "get_role_handbook", {})["card"]["payload"]["shortcuts"]["readonly_ops"]
        assert not any(op["service"] == "GeneralLedgerApi" for op in sales_ro)

        inv_form_live = mgr.call(s_billing, "dry_run_action", {"action": "SdSalesService.create_invoice", "form_only": True})
        pgi_opt = next(o for o in inv_form_live["input_schema"]["properties"]["pgi_id"]["x-oo-options"] if o["value"] == pgi_id)
        assert "¥100000.00" in pgi_opt["label"] and "¥10000.00" not in pgi_opt["label"]

        inv_id = mgr.call(
            s_billing,
            "invoke_action",
            {"action": "SdSalesService.create_invoice", "params": {"pgi_id": pgi_id, "invoice_qty": 10}},
        )["result"]["return_value"]["蓝字发票号"]

        # --- Ratchet P1-3 (allocate_bank_receipt invoice dropdown shows ¥100000.00, NOT ¥10000.00!) ---
        alloc_form = mgr.call(s_cash, "dry_run_action", {"action": "SdSalesService.allocate_bank_receipt", "form_only": True})
        inv_opt = next(o for o in alloc_form["input_schema"]["properties"]["invoice_id"]["x-oo-options"] if o["value"] == inv_id)
        assert "¥100000.00" in inv_opt["label"] and "¥10000.00" not in inv_opt["label"]
        assert "苏州智控精密设备有限公司" in inv_opt["label"]

        # --- Ratchet AuditTerminal cross-person 0-pending isolation & receipt closure ---
        frz_cust_res = mgr.call(
            s_comp,
            "invoke_action",
            {
                "action": "SdSalesService.freeze_customer_credit",
                "params": {
                    "customer_id": cust_id,
                    "reason": "抽检核验内控稽核预警收件箱",
                    "auditor_actor_id": "organ:auditor_sun",
                },
            },
        )
        alt_id = frz_cust_res["result"]["return_value"]["稽核预警单号"]

        sun_inbox = mgr.call(s_sun, "work_items", {"op": "inbox"})["card"]["payload"]["inbox"]["items"]
        qiu_inbox = mgr.call(s_qiu, "work_items", {"op": "inbox"})["card"]["payload"]["inbox"]["items"]
        assert any(it["item_id"] == alt_id and it["bucket"] == "mine" for it in sun_inbox)
        assert not any(it["bucket"] != "others" for it in qiu_inbox)

        mgr.call(s_sun, "work_items", {"op": "start", "item_id": alt_id})
        mgr.call(
            s_sun,
            "work_items",
            {
                "op": "complete",
                "item_id": alt_id,
                "resolution": "已阅知并归档",
                "result_payload": {"acknowledged": True, "remediation_note": "稽核留痕通过"},
            },
        )
        alt_form = mgr.call(s_comp, "dry_run_action", {"action": "SdSalesService.acknowledge_control_alert_receipt", "form_only": True})
        alt_opt = next(o for o in alt_form["input_schema"]["properties"]["item_id"]["x-oo-options"] if o["value"] == alt_id)
        assert "SdComplianceRole" not in alt_opt["label"] and "AuditTerminal" not in alt_opt["label"]
        alt_detail = mgr.call(s_comp, "query_objects", {"entity": "SdControlAlertWorkItem", "where": {"item_id": alt_id}})["items"][0]
        assert alt_detail["audit_closed"] is True
    finally:
        mgr.close_all()
