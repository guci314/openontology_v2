"""OpenOntology Standard Library — v1 Standard Enterprise World Model Superset Verification Suite.

Proves that v2 ``openontology_stdlib`` (17 pure-PIM packs) is a strict superset of
OpenOntology v1's Standard Enterprise World Model (``std_core``, ``std_crm``, ``std_o2c``,
``std_p2p``, ``std_p2m``, ``std_r2r``, ``std_h2r``, ``std_enterprise_world_model``):
1. ``general_ledger`` (R2R): multi-entity isolation, self-balancing prevention, manual
   journal >= ¥5,000 approval WorkItem, red reversal, irreversible period closing with
   verified ``TrialBalanceSnapshot`` (``ASSET + EXPENSE == LIABILITY + EQUITY + REVENUE``).
2. ``org_authority`` (H2R): acyclic department DAG, cross-entity department guard, SoD
   self-grant block, grantor approval-ceiling guard, atomic same-tx revocation of both
   granted & received mandates on employee offboarding (zero ghost approvers!).
3. ``crm_pipeline`` (CRM/L2O): full sales funnel, unresolved critical support ticket
   blocking ``CrmDeal.win``, ticket resolution unblocking win, mandatory loss reason.
4. Hardened ``procure_to_pay`` (P2P): shortage / failed inspection moving GR + PO to
   ``disputed`` + ``P2PDisputeWorkItem``, hard-blocking vendor bill & payment voucher,
   ``resolve_dispute`` settling via ``settled_amount`` while preserving header-line sum,
   3-way match ``P2PVendorBill.reconcile_to_po`` & partial installment settlement.
5. Hardened ``production_bom`` (P2M): ``MaterialConsumptionDoc`` cost accumulation,
   cancel-after-issue block, hard cost conservation (``absorbed_output_cost <= issued_material_cost``),
   over-scrap ratio routing to ``ProductionScrapWorkItem`` + plant manager approval,
   and ``diagnose_work_order_conservation`` readonly diagnostic.
6. One-line 12-pack Enterprise World Model diamond composition (``std_enterprise_world_v2``)
   with zero name conflicts and end-to-end cross-module enterprise execution.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from openontology import Actor, InvariantError
from openontology.runtime import OntologyRuntime
from openontology_stdlib import (
    compose_ontology,
    crm_pipeline,
    general_ledger,
    org_authority,
    procure_to_pay,
    production_bom,
)
from openontology_stdlib.l1 import (
    AccountingEntity,
    AuthorityAuditLedger,
    AuthorityMandate,
    CashAccount,
    CrmAccount,
    CrmDeal,
    CrmSupportTicket,
    EmployeeRecord,
    FiscalPeriod,
    GlAccount,
    GlManualApprovalWorkItem,
    JournalEntry,
    MaterialConsumptionDoc,
    O2CCashReceipt,
    O2CReceivableInvoice,
    O2CSalesLineInput,
    O2CSalesOrder,
    OrgDepartment,
    P2PDisputeWorkItem,
    P2PGoodsReceipt,
    P2PPurchaseLineInput,
    P2PPurchaseOrder,
    P2PVendorBill,
    ProductionOutputDoc,
    ProductionScrapWorkItem,
    ProductionWorkOrder,
    SiteStockBalance,
    TrialBalanceSnapshot,
)


def test_general_ledger_r2r_double_entry_approval_reversal_and_irreversible_close() -> None:
    """Verify v1 std_r2r superset: multi-entity isolation, manual threshold WorkItem, red reversal & irreversible close."""
    rt = OntologyRuntime(general_ledger, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        steward = Actor(actor_id="u:steward", role="CatalogSteward")
        chief = Actor(actor_id="u:chief", role="ChiefAccountant")

        # Register two legal accounting entities
        rt.execute(steward, "CatalogAdminService.register_accounting_entity", entity_id="ENT-HQ", name="华夏总部股份", base_currency="CNY")
        rt.execute(steward, "CatalogAdminService.register_accounting_entity", entity_id="ENT-SUB", name="华南子公司", base_currency="CNY")

        # Open fiscal periods & 5-category GL accounts
        rt.execute(chief, "GeneralLedgerService.open_fiscal_period", period_id="2026-06", entity_id="ENT-HQ", start_date="2026-06-01", end_date="2026-06-30")
        rt.execute(chief, "GeneralLedgerService.open_fiscal_period", period_id="SUB-2026-06", entity_id="ENT-SUB", start_date="2026-06-01", end_date="2026-06-30")

        rt.execute(chief, "GeneralLedgerService.create_gl_account", account_code="1001", entity_id="ENT-HQ", name="银行存款", category="ASSET", normal_side="DEBIT")
        rt.execute(chief, "GeneralLedgerService.create_gl_account", account_code="2202", entity_id="ENT-HQ", name="应付账款", category="LIABILITY", normal_side="CREDIT")
        rt.execute(chief, "GeneralLedgerService.create_gl_account", account_code="3001", entity_id="ENT-HQ", name="实收资本", category="EQUITY", normal_side="CREDIT")
        rt.execute(chief, "GeneralLedgerService.create_gl_account", account_code="6001", entity_id="ENT-HQ", name="主营业务收入", category="REVENUE", normal_side="CREDIT")
        rt.execute(chief, "GeneralLedgerService.create_gl_account", account_code="6401", entity_id="ENT-HQ", name="主营业务成本", category="EXPENSE", normal_side="DEBIT")
        rt.execute(chief, "GeneralLedgerService.create_gl_account", account_code="SUB-1001", entity_id="ENT-SUB", name="子公司银行存款", category="ASSET", normal_side="DEBIT")

        # 1. Self-balancing same-account journal MUST be blocked by invariant
        with pytest.raises(InvariantError) as exc_self:
            rt.execute(
                chief,
                "GeneralLedgerService.create_journal_entry",
                entry_id="JE-BAD-SELF",
                entity_id="ENT-HQ",
                period_id="2026-06",
                debit_account_code="1001",
                credit_account_code="1001",
                amount=Decimal("100.00"),
            )
        assert exc_self.value.code == "SELF_BALANCING_ACCOUNT_FORBIDDEN"

        # 2. Cross-entity journal posting MUST be blocked
        rt.execute(
            chief,
            "GeneralLedgerService.create_journal_entry",
            entry_id="JE-CROSS",
            entity_id="ENT-HQ",
            period_id="2026-06",
            debit_account_code="1001",
            credit_account_code="SUB-1001",
            amount=Decimal("200.00"),
            source_event_ref="SYS-1",
        )
        with pytest.raises(InvariantError) as exc_cross:
            rt.execute(chief, "JournalEntry.post", entry_id="JE-CROSS")
        assert exc_cross.value.code == "CROSS_ENTITY_JOURNAL_FORBIDDEN"
        rt.execute(chief, "JournalEntry.cancel", entry_id="JE-CROSS", reason="误跨主体")

        # 3. Automated event journal >= ¥5,000 posts directly without manual approval gate
        rt.execute(
            chief,
            "GeneralLedgerService.create_journal_entry",
            entry_id="JE-AUTO-01",
            entity_id="ENT-HQ",
            period_id="2026-06",
            debit_account_code="1001",
            credit_account_code="6001",
            amount=Decimal("12000.00"),
            source_event_ref="INV-2026-001",
            memo="销售回款入账",
        )
        rt.execute(chief, "JournalEntry.post", entry_id="JE-AUTO-01")
        assert rt.osdk(chief).objects(JournalEntry).get("JE-AUTO-01").status == "posted"

        # 4. Manual journal (empty source_event_ref) >= ¥5,000 routes to pending_approval + WorkItem!
        rt.execute(
            chief,
            "GeneralLedgerService.create_journal_entry",
            entry_id="JE-MAN-BIG",
            entity_id="ENT-HQ",
            period_id="2026-06",
            debit_account_code="6401",
            credit_account_code="2202",
            amount=Decimal("8000.00"),
            memo="大额手工暂估成本",
        )
        wid = rt.execute(chief, "JournalEntry.post", entry_id="JE-MAN-BIG").return_value
        assert wid == "WI-GL-JE-MAN-BIG"
        assert rt.osdk(chief).objects(JournalEntry).get("JE-MAN-BIG").status == "pending_approval"
        assert rt.osdk(chief).objects(GlManualApprovalWorkItem).get(wid).status == "OPEN"

        # CFO approves manual journal -> transitions to posted & closes WorkItem
        rt.execute(chief, "JournalEntry.approve_manual_journal", entry_id="JE-MAN-BIG", approved=True, comment="财务总监核准")
        assert rt.osdk(chief).objects(JournalEntry).get("JE-MAN-BIG").status == "posted"
        assert rt.osdk(chief).objects(GlManualApprovalWorkItem).get(wid).status == "COMPLETED"

        # 5. Red reversal of posted entry -> creates reversal voucher, blocks double-reverse & reverse-of-reversal
        rt.execute(
            chief,
            "GeneralLedgerService.create_journal_entry",
            entry_id="JE-ERR-01",
            entity_id="ENT-HQ",
            period_id="2026-06",
            debit_account_code="6401",
            credit_account_code="1001",
            amount=Decimal("500.00"),
            memo="误记零星费用",
        )
        rt.execute(chief, "JournalEntry.post", entry_id="JE-ERR-01")
        rev_id = rt.execute(chief, "JournalEntry.reverse", entry_id="JE-ERR-01", memo="红字冲销误记").return_value
        assert rev_id == "REV-JE-ERR-01"
        assert rt.osdk(chief).objects(JournalEntry).get("JE-ERR-01").status == "reversed"
        rev_je = rt.osdk(chief).objects(JournalEntry).get(rev_id)
        assert rev_je.reversal_of == "JE-ERR-01"
        assert rev_je.debit_account_code == "1001"
        assert rev_je.credit_account_code == "6401"

        with pytest.raises(InvariantError) as exc_dbl:
            rt.execute(chief, "JournalEntry.reverse", entry_id="JE-ERR-01")
        assert exc_dbl.value.code == "ENTRY_ALREADY_REVERSED"

        with pytest.raises(InvariantError) as exc_rev2:
            rt.execute(chief, "JournalEntry.reverse", entry_id=rev_id)
        assert exc_rev2.value.code == "CANNOT_REVERSE_REVERSAL_ENTRY"

        # 6. Verify real-time Trial Balance accounting equation: ASSET + EXPENSE == LIABILITY + EQUITY + REVENUE
        tb = rt.execute_service(chief, "GeneralLedgerService.compute_trial_balance", entity_id="ENT-HQ", period_id="2026-06")
        assert tb["is_balanced"] is True
        assert tb["accounting_equation_holds"] is True
        assert Decimal(tb["asset_plus_expense"]) == Decimal("20000.00")
        assert Decimal(tb["liability_equity_revenue"]) == Decimal("20000.00")

        # 7. Irreversible period close -> creates TrialBalanceSnapshot & blocks subsequent posting!
        rt.execute(chief, "FiscalPeriod.start_closing", period_id="2026-06")
        snap_id = rt.execute(chief, "FiscalPeriod.close_period", period_id="2026-06").return_value
        snap = rt.osdk(chief).objects(TrialBalanceSnapshot).get(snap_id)
        assert snap.is_balanced is True
        assert snap.total_debit == snap.total_credit == Decimal("21000.00")
        assert rt.osdk(chief).objects(FiscalPeriod).get("2026-06").status == "closed"

        rt.execute(
            chief,
            "GeneralLedgerService.create_journal_entry",
            entry_id="JE-AFTER-CLOSE",
            entity_id="ENT-HQ",
            period_id="2026-06",
            debit_account_code="1001",
            credit_account_code="6001",
            amount=Decimal("100.00"),
            source_event_ref="LATE-1",
        )
        with pytest.raises(InvariantError) as exc_closed:
            rt.execute(chief, "JournalEntry.post", entry_id="JE-AFTER-CLOSE")
        assert exc_closed.value.code == "PERIOD_CLOSED_POSTING_FORBIDDEN"
    finally:
        rt.close()


def test_org_authority_h2r_dag_sod_ceiling_and_zero_ghost_approvers_on_offboarding() -> None:
    """Verify v1 std_h2r superset: acyclic DAG, SoD no-self-grant, ceiling guard & atomic offboard revocation."""
    rt = OntologyRuntime(org_authority, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        steward = Actor(actor_id="u:steward", role="CatalogSteward")
        hr = Actor(actor_id="u:hr", role="OrgHrAdmin")

        rt.execute(steward, "CatalogAdminService.register_accounting_entity", entity_id="ENT-HQ", name="华夏集团")
        rt.execute(steward, "CatalogAdminService.register_accounting_entity", entity_id="ENT-OTHER", name="独立法人B")
        rt.execute(hr, "OrgAuthorityService.open_audit_ledger", ledger_id="AUD-HQ", entity_id="ENT-HQ")

        # 1. Acyclic department tree & cross-entity guard
        rt.execute(hr, "OrgAuthorityService.create_department", department_id="DEPT-ROOT", entity_id="ENT-HQ", name="集团总部", scope_tag="HQ")
        rt.execute(hr, "OrgAuthorityService.create_department", department_id="DEPT-FIN", entity_id="ENT-HQ", name="财务中心", parent_department_id="DEPT-ROOT", scope_tag="FIN")
        rt.execute(hr, "OrgAuthorityService.create_department", department_id="DEPT-AP", entity_id="ENT-HQ", name="应付结算组", parent_department_id="DEPT-FIN", scope_tag="AP")

        with pytest.raises(InvariantError) as exc_cyc:
            rt.execute(hr, "OrgDepartment.reparent", department_id="DEPT-ROOT", new_parent_id="DEPT-AP")
        assert exc_cyc.value.code == "DEPARTMENT_CYCLE_DETECTED"

        with pytest.raises(InvariantError) as exc_xent:
            rt.execute(hr, "OrgAuthorityService.create_department", department_id="DEPT-BAD", entity_id="ENT-OTHER", name="跨法人部", parent_department_id="DEPT-ROOT")
        assert exc_xent.value.code == "CROSS_ENTITY_DEPARTMENT_FORBIDDEN"

        # 2. Positions & employees
        rt.execute(hr, "OrgAuthorityService.create_job_position", position_id="POS-CFO", department_id="DEPT-ROOT", title="首席财务官", role_name="ChiefAccountant", approval_ceiling=Decimal("100000.00"))
        rt.execute(hr, "OrgAuthorityService.create_job_position", position_id="POS-MGR", department_id="DEPT-FIN", title="财务经理", role_name="PayablesAccountant", approval_ceiling=Decimal("20000.00"))
        rt.execute(hr, "OrgAuthorityService.create_job_position", position_id="POS-AP", department_id="DEPT-AP", title="应付专员", role_name="PayablesAccountant", approval_ceiling=Decimal("5000.00"))

        rt.execute(hr, "OrgAuthorityService.onboard_employee", employee_id="EMP-CFO", department_id="DEPT-ROOT", position_id="POS-CFO", full_name="张总", actor_id="u:cfo")
        rt.execute(hr, "OrgAuthorityService.onboard_employee", employee_id="EMP-MGR", department_id="DEPT-FIN", position_id="POS-MGR", full_name="李经理", actor_id="u:mgr")
        rt.execute(hr, "OrgAuthorityService.onboard_employee", employee_id="EMP-AP", department_id="DEPT-AP", position_id="POS-AP", full_name="王专员", actor_id="u:ap")

        # 3. SoD self-grant MUST be blocked
        with pytest.raises(InvariantError) as exc_sod:
            rt.execute(
                hr,
                "OrgAuthorityService.grant_authority_mandate",
                mandate_id="MND-SELF",
                grantor_id="EMP-MGR",
                grantee_id="EMP-MGR",
                role_name="PayablesAccountant",
                ceiling_amount=Decimal("10000.00"),
            )
        assert exc_sod.value.code == "MANDATE_SELF_GRANT_FORBIDDEN"

        # 4. Ceiling escalation above grantor's position ceiling MUST be blocked
        with pytest.raises(InvariantError) as exc_ceil:
            rt.execute(
                hr,
                "OrgAuthorityService.grant_authority_mandate",
                mandate_id="MND-OVER",
                grantor_id="EMP-MGR",
                grantee_id="EMP-AP",
                role_name="PayablesAccountant",
                ceiling_amount=Decimal("50000.00"),
            )
        assert exc_ceil.value.code == "MANDATE_EXCEEDS_GRANTOR_CEILING"

        # 5. Valid 2-tier authority delegation chain: CFO -> MGR (¥50k), MGR -> AP (¥15k)
        rt.execute(
            hr,
            "OrgAuthorityService.grant_authority_mandate",
            mandate_id="MND-1",
            grantor_id="EMP-CFO",
            grantee_id="EMP-MGR",
            role_name="PayablesAccountant",
            ceiling_amount=Decimal("50000.00"),
            scope_tag="FIN",
        )
        rt.execute(
            hr,
            "OrgAuthorityService.grant_authority_mandate",
            mandate_id="MND-2",
            grantor_id="EMP-MGR",
            grantee_id="EMP-AP",
            role_name="PayablesAccountant",
            ceiling_amount=Decimal("15000.00"),
            scope_tag="AP",
        )

        auth_ap_before = rt.execute_service(hr, "OrgAuthorityService.resolve_employee_authority", employee_id="EMP-AP")
        assert auth_ap_before["department_ancestry"] == ["DEPT-AP", "DEPT-FIN", "DEPT-ROOT"]
        assert auth_ap_before["effective_ceilings_by_role"]["PayablesAccountant"] == "15000.00"

        # 6. CRITICAL: Offboarding EMP-MGR MUST atomically revoke BOTH MND-1 (received) AND MND-2 (granted) — ZERO ghost approvers!
        revoked_cnt = rt.execute(hr, "EmployeeRecord.offboard", employee_id="EMP-MGR", reason="个人离职").return_value
        assert revoked_cnt == 2
        assert rt.osdk(hr).objects(EmployeeRecord).get("EMP-MGR").status == "offboarded"
        assert rt.osdk(hr).objects(AuthorityMandate).get("MND-1").status == "revoked"
        assert rt.osdk(hr).objects(AuthorityMandate).get("MND-2").status == "revoked"

        auth_mgr_after = rt.execute_service(hr, "OrgAuthorityService.resolve_employee_authority", employee_id="EMP-MGR")
        assert auth_mgr_after["effective_ceilings_by_role"] == {}
        assert auth_mgr_after["active_mandates"] == []

        auth_ap_after = rt.execute_service(hr, "OrgAuthorityService.resolve_employee_authority", employee_id="EMP-AP")
        assert auth_ap_after["active_mandates"] == []
        assert auth_ap_after["effective_ceilings_by_role"]["PayablesAccountant"] == "5000.00"

        ledger = rt.osdk(hr).objects(AuthorityAuditLedger).get("AUD-HQ")
        assert ledger.total_mandates_granted == 2
        assert ledger.total_mandates_revoked == 2
        assert ledger.total_offboardings == 1

        # Reassignment of offboarded employee MUST be blocked
        with pytest.raises(InvariantError) as exc_off:
            rt.execute(hr, "EmployeeRecord.assign_position", employee_id="EMP-MGR", department_id="DEPT-FIN", position_id="POS-MGR")
        assert exc_off.value.code == "EMPLOYEE_OFFBOARDED"
    finally:
        rt.close()


def test_crm_pipeline_funnel_critical_ticket_win_blocker_and_support_lifecycle() -> None:
    """Verify v1 std_crm superset: deal funnel, open critical ticket win blocker & support lifecycle."""
    rt = OntologyRuntime(crm_pipeline, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        steward = Actor(actor_id="u:steward", role="CatalogSteward")
        sales = Actor(actor_id="u:sales", role="CrmSalesManager")
        support = Actor(actor_id="u:support", role="CrmSupportSpecialist")

        rt.execute(steward, "CatalogAdminService.register_accounting_entity", entity_id="ENT-HQ", name="华夏科技")
        rt.execute(steward, "CatalogAdminService.register_party", party_id="PTY-STAR", name="星海精密制造", party_role="customer")
        rt.execute(sales, "CrmPipelineService.register_crm_account", account_id="ACC-STAR", party_id="PTY-STAR", entity_id="ENT-HQ", name="星海精密大客户", industry="智能制造", owner_name="陈经理")

        # Advance deal through funnel
        rt.execute(sales, "CrmPipelineService.create_deal", deal_id="DEAL-01", account_id="ACC-STAR", title="年度工业视觉系统采购", expected_amount=Decimal("280000.00"))
        rt.execute(sales, "CrmDeal.advance_stage", deal_id="DEAL-01", next_stage="qualification")
        rt.execute(sales, "CrmDeal.advance_stage", deal_id="DEAL-01", next_stage="proposal")
        rt.execute(sales, "CrmDeal.advance_stage", deal_id="DEAL-01", next_stage="negotiation", expected_amount=Decimal("300000.00"))

        # Open critical support ticket -> MUST block deal win!
        rt.execute(support, "CrmPipelineService.open_support_ticket", ticket_id="TK-CRIT-1", account_id="ACC-STAR", subject="产线样机停机故障", priority="critical")
        with pytest.raises(InvariantError) as exc_win:
            rt.execute(sales, "CrmDeal.win", deal_id="DEAL-01", converted_order_ref="SO-STAR-01")
        assert exc_win.value.code == "OPEN_CRITICAL_TICKET_BLOCKS_WIN"

        # Resolve critical ticket -> deal win now succeeds cleanly!
        rt.execute(support, "CrmSupportTicket.start_work", ticket_id="TK-CRIT-1")
        rt.execute(support, "CrmSupportTicket.resolve", ticket_id="TK-CRIT-1", resolution_summary="现场更换伺服驱动板并连续烤机24小时无异常")
        rt.execute(sales, "CrmDeal.win", deal_id="DEAL-01", converted_order_ref="SO-STAR-01")
        deal = rt.osdk(sales).objects(CrmDeal).get("DEAL-01")
        assert deal.status == "closed_won"
        assert deal.converted_order_ref == "SO-STAR-01"

        # Support ticket reopen -> re-resolve -> close
        rt.execute(support, "CrmSupportTicket.reopen", ticket_id="TK-CRIT-1", reason="客户复查日志")
        rt.execute(support, "CrmSupportTicket.resolve", ticket_id="TK-CRIT-1", resolution_summary="已导出完整日志并获客户签字确认")
        rt.execute(support, "CrmSupportTicket.close", ticket_id="TK-CRIT-1")
        assert rt.osdk(support).objects(CrmSupportTicket).get("TK-CRIT-1").status == "closed"

        # Lost deal requires non-empty loss_reason
        rt.execute(sales, "CrmPipelineService.create_deal", deal_id="DEAL-02", account_id="ACC-STAR", title="备件二期", expected_amount=Decimal("50000.00"))
        with pytest.raises(InvariantError) as exc_loss:
            rt.execute(sales, "CrmDeal.lose", deal_id="DEAL-02", loss_reason="   ")
        assert exc_loss.value.code == "MISSING_LOSS_REASON"
        rt.execute(sales, "CrmDeal.lose", deal_id="DEAL-02", loss_reason="客户预算推迟至明年")
        assert rt.osdk(sales).objects(CrmDeal).get("DEAL-02").status == "closed_lost"

        summary = rt.execute_service(sales, "CrmPipelineService.get_account_pipeline_summary", account_id="ACC-STAR")
        assert Decimal(summary["closed_won_amount"]) == Decimal("300000.00")
        assert summary["open_critical_tickets"] == []
    finally:
        rt.close()


def test_p2p_dispute_three_way_match_and_settled_amount_resolution() -> None:
    """Verify hardened P2P: shortage/failure dispute gate, 3-way match bill, settled_amount cap & header-line preservation."""
    rt = OntologyRuntime(procure_to_pay, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        steward = Actor(actor_id="u:steward", role="CatalogSteward")
        proc = Actor(actor_id="u:proc", role="ProcurementOperator")
        ap = Actor(actor_id="u:ap", role="PayablesAccountant")

        rt.execute(steward, "CatalogAdminService.register_party", party_id="SUP-1", name="华北精密厂", party_role="supplier")
        rt.execute(steward, "CatalogAdminService.register_item", sku_code="SKU-GEAR", name="行星减速器", unit="台", cost_price=Decimal("200.00"))
        rt.execute(steward, "CatalogAdminService.register_site", site_id="WH-1", name="原料主仓")
        rt.execute(steward, "CatalogAdminService.open_cash_account", account_id="BANK-1", name="付款基本户", opening_balance=Decimal("5000.00"))

        # PO: 10 units @ ¥200 = ¥2,000
        rt.execute(
            proc,
            "P2PProcurementService.create_purchase_order",
            po_id="PO-DISP-1",
            supplier_id="SUP-1",
            site_id="WH-1",
            lines=[P2PPurchaseLineInput(sku_code="SKU-GEAR", qty=Decimal("10"), unit_price=Decimal("200.00"))],
        )
        rt.execute(proc, "P2PPurchaseOrder.submit", po_id="PO-DISP-1")

        # Shortage receipt: expected 10, accepted 7, damaged 3 -> triggers DISPUTED + P2PDisputeWorkItem!
        rt.execute(
            proc,
            "P2PProcurementService.create_goods_receipt",
            gr_id="GR-DISP-1",
            po_id="PO-DISP-1",
            expected_qty=Decimal("10"),
            accepted_qty=Decimal("7"),
            damaged_qty=Decimal("3"),
            inspection_status="passed",
        )
        wid = rt.execute(proc, "P2PGoodsReceipt.accept", gr_id="GR-DISP-1").return_value
        assert wid == "WI-P2P-DISP-GR-DISP-1"
        assert rt.osdk(proc).objects(P2PGoodsReceipt).get("GR-DISP-1").status == "disputed"
        assert rt.osdk(proc).objects(P2PPurchaseOrder).get("PO-DISP-1").status == "disputed"
        assert rt.osdk(proc).objects(P2PDisputeWorkItem).get(wid).status == "OPEN"

        # Both VendorBill.post AND PaymentVoucher.pay MUST be hard-blocked while PO is disputed!
        rt.execute(ap, "P2PProcurementService.create_vendor_bill", bill_id="BILL-1", po_id="PO-DISP-1", amount_total=Decimal("2000.00"))
        with pytest.raises(InvariantError) as exc_bill:
            rt.execute(ap, "P2PVendorBill.post", bill_id="BILL-1")
        assert exc_bill.value.code == "PO_DISPUTED_BLOCKED"

        rt.execute(ap, "P2PProcurementService.create_payment_voucher", voucher_id="PAY-BLK", po_id="PO-DISP-1", account_id="BANK-1", amount=Decimal("1400.00"))
        with pytest.raises(InvariantError) as exc_pay:
            rt.execute(ap, "P2PPaymentVoucher.pay", voucher_id="PAY-BLK")
        assert exc_pay.value.code == "PO_DISPUTED_BLOCKED"
        rt.execute(ap, "P2PPaymentVoucher.cancel", voucher_id="PAY-BLK")

        # Resolve dispute at ¥1,400 (7 good units) -> preserves header-line sum total_amount=2000 while capping payable at settled_amount=1400!
        rt.execute(
            proc,
            "P2PPurchaseOrder.resolve_dispute",
            po_id="PO-DISP-1",
            gr_id="GR-DISP-1",
            settled_amount=Decimal("1400.00"),
            resolution_note="按实收7台良品核定折让结算",
        )
        po = rt.osdk(proc).objects(P2PPurchaseOrder).get("PO-DISP-1")
        assert po.status == "received"
        assert po.total_amount == Decimal("2000.00")
        assert po.settled_amount == Decimal("1400.00")
        assert rt.osdk(proc).objects(P2PDisputeWorkItem).get(wid).status == "COMPLETED"

        # Posting un-reconciled ¥2,000 bill exceeds settled cap -> blocked!
        with pytest.raises(InvariantError) as exc_over:
            rt.execute(ap, "P2PVendorBill.post", bill_id="BILL-1")
        assert exc_over.value.code == "BILL_EXCEEDS_PO_AMOUNT"

        # Reconcile bill to PO settled_amount -> post -> settle in 2 installments!
        rt.execute(ap, "P2PVendorBill.reconcile_to_po", bill_id="BILL-1")
        rt.execute(ap, "P2PVendorBill.post", bill_id="BILL-1")
        rt.execute(ap, "P2PVendorBill.record_payment", bill_id="BILL-1", account_id="BANK-1", payment_amount=Decimal("600.00"))
        assert rt.osdk(ap).objects(P2PVendorBill).get("BILL-1").amount_residual == Decimal("800.00")
        rt.execute(ap, "P2PVendorBill.record_payment", bill_id="BILL-1", account_id="BANK-1", payment_amount=Decimal("800.00"))
        rt.execute(proc, "P2PPurchaseOrder.close", po_id="PO-DISP-1")

        assert rt.osdk(ap).objects(P2PVendorBill).get("BILL-1").status == "settled"
        assert rt.osdk(proc).objects(P2PPurchaseOrder).get("PO-DISP-1").paid_amount == Decimal("1400.00")
        assert rt.osdk(steward).objects(CashAccount).get("BANK-1").balance == Decimal("3600.00")
    finally:
        rt.close()


def test_p2m_cost_conservation_over_scrap_approval_and_cancel_guard() -> None:
    """Verify hardened P2M: cost conservation invariant, over-scrap WorkItem approval, cancel guard & readonly diagnostic."""
    rt = OntologyRuntime(production_bom, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        steward = Actor(actor_id="u:steward", role="CatalogSteward")
        wh = Actor(actor_id="u:wh", role="WarehouseOperator")
        planner = Actor(actor_id="u:planner", role="ProductionPlanner")

        rt.execute(steward, "CatalogAdminService.register_item", sku_code="RAW-AL", name="航空铝锭", unit="kg", cost_price=Decimal("50.00"))
        rt.execute(steward, "CatalogAdminService.register_item", sku_code="FG-FRAME", name="精密机架", unit="件", cost_price=Decimal("80.00"))
        rt.execute(steward, "CatalogAdminService.register_site", site_id="PLANT-1", name="一号车间仓")

        # Stock 15 kg of raw aluminum
        rt.execute(wh, "InventoryControlService.create_movement", move_id="IN-RAW-1", move_type="inbound", sku_code="RAW-AL", qty=Decimal("15"), target_site_id="PLANT-1")
        rt.execute(wh, "StockMovementDoc.post", move_id="IN-RAW-1")

        # Define BOM: 10 kg RAW-AL -> 10 FG-FRAME per batch, max scrap 5%
        rt.execute(
            planner,
            "ProductionControlService.define_recipe",
            recipe_id="BOM-FRAME",
            name="精密机架加工配方",
            recipe_kind="manufacturing",
            input_sku="RAW-AL",
            input_qty_per_batch=Decimal("10"),
            output_sku="FG-FRAME",
            output_qty_per_batch=Decimal("10"),
            labor_hours_per_batch=Decimal("8"),
            max_scrap_ratio=Decimal("0.05"),
        )
        rt.execute(planner, "ProductionControlService.create_work_order", wo_id="WO-P2M-1", recipe_id="BOM-FRAME", site_id="PLANT-1", batches=Decimal("1"))
        rt.execute(planner, "ProductionWorkOrder.release", wo_id="WO-P2M-1")

        # 1. Record material consumption: 10 kg @ ¥50 = ¥500 issued material cost
        rt.execute(
            planner,
            "ProductionControlService.record_material_consumption",
            consumption_id="MC-01",
            wo_id="WO-P2M-1",
            sku_code="RAW-AL",
            qty=Decimal("10"),
            unit_cost=Decimal("50.00"),
        )
        assert rt.osdk(planner).objects(MaterialConsumptionDoc).get("MC-01").total_cost == Decimal("500.00")
        raw_bal = rt.osdk(wh).objects(SiteStockBalance).get("PLANT-1::RAW-AL")
        assert raw_bal.on_hand_qty == Decimal("5")
        assert raw_bal.reserved_qty == Decimal("0")

        # 2. Cancelling WO after material consumption MUST be blocked!
        with pytest.raises(InvariantError) as exc_can:
            rt.execute(planner, "ProductionWorkOrder.cancel", wo_id="WO-P2M-1", reason="尝试强退")
        assert exc_can.value.code == "CANNOT_CANCEL_ISSUED_WO"

        # 3. Over-absorbing output cost > ¥500 issued MUST be blocked (Cost Conservation Law)!
        with pytest.raises(InvariantError) as exc_cost:
            rt.execute(
                planner,
                "ProductionControlService.record_production_output",
                output_id="OUT-OVER",
                wo_id="WO-P2M-1",
                good_qty=Decimal("5"),
                absorbed_cost=Decimal("550.00"),
            )
        assert exc_cost.value.code == "COST_CONSERVATION_VIOLATION"

        # 4. Normal output within 5% scrap cap -> immediately recorded!
        rt.execute(
            planner,
            "ProductionControlService.record_production_output",
            output_id="OUT-01",
            wo_id="WO-P2M-1",
            good_qty=Decimal("5"),
            scrap_qty=Decimal("0"),
            absorbed_cost=Decimal("250.00"),
        )
        assert rt.osdk(planner).objects(ProductionOutputDoc).get("OUT-01").status == "recorded"
        assert rt.osdk(wh).objects(SiteStockBalance).get("PLANT-1::FG-FRAME").on_hand_qty == Decimal("5")

        # 5. Over-scrap output (good=3, scrap=2 -> 40% > 5%) -> pending_scrap_approval + WorkItem!
        rt.execute(
            planner,
            "ProductionControlService.record_production_output",
            output_id="OUT-SCRAP",
            wo_id="WO-P2M-1",
            good_qty=Decimal("3"),
            scrap_qty=Decimal("2"),
            absorbed_cost=Decimal("200.00"),
            reason="新刀具首件调机报废",
        )
        assert rt.osdk(planner).objects(ProductionOutputDoc).get("OUT-SCRAP").status == "pending_scrap_approval"
        assert rt.osdk(planner).objects(ProductionScrapWorkItem).get("WI-PROD-SCRAP-OUT-SCRAP").status == "OPEN"
        # Stock & absorbed cost NOT yet incremented prior to plant manager approval
        assert rt.osdk(wh).objects(SiteStockBalance).get("PLANT-1::FG-FRAME").on_hand_qty == Decimal("5")

        # Plant manager approves variance -> recorded, stock +3 (total 8), WorkItem COMPLETED
        rt.execute(planner, "ProductionOutputDoc.approve_scrap_variance", output_id="OUT-SCRAP", approved=True, comment="确认属首件调机损耗，准予入账")
        assert rt.osdk(planner).objects(ProductionOutputDoc).get("OUT-SCRAP").status == "recorded"
        assert rt.osdk(planner).objects(ProductionScrapWorkItem).get("WI-PROD-SCRAP-OUT-SCRAP").status == "COMPLETED"
        assert rt.osdk(wh).objects(SiteStockBalance).get("PLANT-1::FG-FRAME").on_hand_qty == Decimal("8")

        # 6. Readonly conservation diagnostic
        diag = rt.execute_service(planner, "ProductionControlService.diagnose_work_order_conservation", wo_id="WO-P2M-1")
        assert diag["cost_conserved"] is True
        assert diag["issued_material_cost"] == "500.00"
        assert diag["absorbed_output_cost"] == "450.00"
        assert diag["wip_unabsorbed_cost"] == "50.00"
        assert diag["good_output_qty"] == "8"
        assert diag["scrap_output_qty"] == "2"

        # 7. Complete WO -> must NOT double-deduct raw aluminum already consumed!
        rt.execute(planner, "ProductionWorkOrder.complete", wo_id="WO-P2M-1", labor_hours=Decimal("8"))
        assert rt.osdk(planner).objects(ProductionWorkOrder).get("WO-P2M-1").status == "completed"
        assert rt.osdk(wh).objects(SiteStockBalance).get("PLANT-1::RAW-AL").on_hand_qty == Decimal("5")
        assert rt.osdk(wh).objects(SiteStockBalance).get("PLANT-1::FG-FRAME").on_hand_qty == Decimal("10")
    finally:
        rt.close()


def test_full_enterprise_world_model_one_line_diamond_composition() -> None:
    """One-line diamond composition of ALL 12 enterprise + CN compliance stdlib packs into a unified Enterprise World Model."""
    ent_world = compose_ontology(
        "std_enterprise_world_v2",
        (
            "crm_pipeline",
            "order_to_cash",
            "procure_to_pay",
            "inventory_ledger",
            "production_bom",
            "workforce_payroll",
            "general_ledger",
            "org_authority",
            "capital_equity",
            "service_dispatch",
            "cn_vat_invoicing",
            "cn_e_archive",
        ),
    )

    expected_modules = {
        "master_catalog",
        "crm_pipeline",
        "o2c",
        "p2p",
        "inventory",
        "production",
        "workforce_payroll",
        "general_ledger",
        "org_authority",
        "capital_equity",
        "service_dispatch",
        "cn_vat",
        "cn_e_archive",
    }
    assert expected_modules <= set(ent_world.modules.keys())

    expected_flows = {
        "crm_flow",
        "o2c_flow",
        "p2p_flow",
        "inventory_flow",
        "production_flow",
        "r2r_flow",
        "h2r_flow",
    }
    assert expected_flows <= set(ent_world.flows.keys())

    mm = ent_world.to_mermaid()
    assert mm["module_overview"]
    assert mm["value_stream_overview"]

    # Boot unified SQLite runtime and run an integrated H2R + CRM + O2C(CN VAT/eArchive) + R2R enterprise flow!
    rt = OntologyRuntime(ent_world, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        adm = Actor(actor_id="u:admin", role="admin", rls_tags={"org": "HQ"})

        # Master & H2R setup
        rt.execute(adm, "CatalogAdminService.register_accounting_entity", entity_id="ENT-01", name="华宇实业集团")
        rt.execute(adm, "CatalogAdminService.register_party", party_id="CUS-01", name="华东整车厂", party_role="customer")
        rt.execute(adm, "CatalogAdminService.register_item", sku_code="SKU-EV-MCU", name="电控总成", unit="套", cost_price=Decimal("1000.00"), min_sale_price=Decimal("1400.00"), list_price=Decimal("1600.00"))
        rt.execute(adm, "CatalogAdminService.register_site", site_id="WH-HQ", name="集团成品仓", org="HQ")
        rt.execute(adm, "CatalogAdminService.open_cash_account", account_id="BANK-HQ", name="集团基本户", opening_balance=Decimal("10000.00"))

        rt.execute(adm, "OrgAuthorityService.create_department", department_id="D-SALES", entity_id="ENT-01", name="大客户销售部")
        rt.execute(adm, "OrgAuthorityService.create_job_position", position_id="P-DIR", department_id="D-SALES", title="销售总监", role_name="SalesOperator", approval_ceiling=Decimal("500000.00"))
        rt.execute(adm, "OrgAuthorityService.onboard_employee", employee_id="E-001", department_id="D-SALES", position_id="P-DIR", full_name="周总监", actor_id="u:zhou")

        # CRM Deal -> Win
        rt.execute(adm, "CrmPipelineService.register_crm_account", account_id="CRM-EV", party_id="CUS-01", entity_id="ENT-01", name="华东整车厂")
        rt.execute(adm, "CrmPipelineService.create_deal", deal_id="D-EV-01", account_id="CRM-EV", title="首批电控总成订单", expected_amount=Decimal("16000.00"))
        rt.execute(adm, "CrmDeal.advance_stage", deal_id="D-EV-01", next_stage="qualification")
        rt.execute(adm, "CrmDeal.advance_stage", deal_id="D-EV-01", next_stage="proposal")
        rt.execute(adm, "CrmDeal.win", deal_id="D-EV-01", converted_order_ref="SO-EV-01")

        # O2C Order -> Invoice (with CN VAT + CN e-Archive) -> Cash Receipt
        rt.execute(adm, "O2CSalesService.create_sales_order", order_id="SO-EV-01", customer_id="CUS-01", site_id="WH-HQ", lines=[O2CSalesLineInput(sku_code="SKU-EV-MCU", qty=Decimal("10"), unit_price=Decimal("1600.00"))])
        rt.execute(adm, "O2CSalesOrder.submit", order_id="SO-EV-01")
        rt.execute(adm, "O2CSalesOrder.mark_fulfilled", order_id="SO-EV-01")
        rt.execute(adm, "O2CSalesService.create_invoice", invoice_id="INV-EV-01", order_id="SO-EV-01")
        rt.execute(adm, "CnVatComplianceService.attach_cn_vat_profile", profile_id="VAT-EV-01", invoice_id="INV-EV-01", buyer_tax_no="91310000MA1EV0001X")
        rt.execute(adm, "CnElectronicArchiveService.register_e_archive", archive_id="ARC-EV-01", invoice_id="INV-EV-01", archive_no="DZDA-EV-2026-01", retention_years=30)
        rt.execute(adm, "O2CReceivableInvoice.issue", invoice_id="INV-EV-01")
        rt.execute(adm, "O2CSalesService.create_receipt", receipt_id="RCP-EV-01", invoice_id="INV-EV-01", account_id="BANK-HQ", amount=Decimal("16000.00"))
        rt.execute(adm, "O2CCashReceipt.post", receipt_id="RCP-EV-01")
        rt.execute(adm, "O2CSalesOrder.close", order_id="SO-EV-01")

        # R2R General Ledger Double-Entry & Period Close
        rt.execute(adm, "GeneralLedgerService.open_fiscal_period", period_id="2026-06", entity_id="ENT-01", start_date="2026-06-01", end_date="2026-06-30")
        rt.execute(adm, "GeneralLedgerService.create_gl_account", account_code="1002", entity_id="ENT-01", name="银行存款", category="ASSET", normal_side="DEBIT")
        rt.execute(adm, "GeneralLedgerService.create_gl_account", account_code="6001", entity_id="ENT-01", name="主营业务收入", category="REVENUE", normal_side="CREDIT")
        rt.execute(
            adm,
            "GeneralLedgerService.create_journal_entry",
            entry_id="JE-EV-01",
            entity_id="ENT-01",
            period_id="2026-06",
            debit_account_code="1002",
            credit_account_code="6001",
            amount=Decimal("16000.00"),
            source_event_ref="RCP-EV-01",
            memo="电控总成销售收款确认收入",
        )
        rt.execute(adm, "JournalEntry.post", entry_id="JE-EV-01")
        snap_id = rt.execute(adm, "FiscalPeriod.close_period", period_id="2026-06").return_value

        assert rt.osdk(adm).objects(AccountingEntity).get("ENT-01").status == "active"
        assert rt.osdk(adm).objects(OrgDepartment).get("D-SALES").status == "active"
        assert rt.osdk(adm).objects(CrmAccount).get("CRM-EV").status == "active"
        assert rt.osdk(adm).objects(O2CSalesOrder).get("SO-EV-01").status == "closed"
        assert rt.osdk(adm).objects(O2CReceivableInvoice).get("INV-EV-01").status == "settled"
        assert rt.osdk(adm).objects(O2CCashReceipt).get("RCP-EV-01").status == "posted"
        assert rt.osdk(adm).objects(CashAccount).get("BANK-HQ").balance == Decimal("26000.00")
        assert rt.osdk(adm).objects(GlAccount).get("1002").debit_total == Decimal("16000.00")
        assert rt.osdk(adm).objects(TrialBalanceSnapshot).get(snap_id).is_balanced is True
    finally:
        rt.close()
