"""企业财务总账、管理会计与固定资产（ERP FI/CO/AA）运行态接线、双世界对账与越权隔离回归测试。"""

from __future__ import annotations

import time
from decimal import Decimal
from pathlib import Path

import pytest

from examples.erp_fi_co.domain import erp_fi_co_domain as dom
from examples.erp_fi_co.runtime import (
    build_gateway,
    build_reconciliation_probe,
    build_runtime,
)
from openontology import Actor
from openontology.errors import NotFoundError, PermissionDeniedError
from openontology.mcp._m0_worker_helpers import format_object_label, friendly_error
from openontology.runtime.falsifier import DifferentialFalsifier

SSC_RLS = {"ssc_group": dom.DEFAULT_SSC_GROUP}


def _actor(actor_id: str, role: str, rls: dict[str, str] | None = None) -> Actor:
    return Actor(actor_id=actor_id, role=role, rls_tags=dict(SSC_RLS if rls is None else rls))


def test_runtime_wiring_outbox_relays_gateway_and_dual_world_reconciliation(tmp_path: Path) -> None:
    db_file = tmp_path / "brain.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        steward = rt.osdk(_actor("human:steward_lin", "FiStewardRole"))
        gl = rt.osdk(_actor("human:gl_wang", "FiGlAccountantRole"))
        cashier = rt.osdk(_actor("human:cashier_chen", "FiCashierRole"))
        reviewer = rt.osdk(_actor("human:reviewer_li", "FiReviewerRole"))
        officer = rt.osdk(_actor("human:period_zhou", "FiPeriodOfficerRole"))
        compliance = rt.osdk(_actor("human:compliance_wu", "FiComplianceRole"))
        cfo_he = rt.osdk(_actor("organ:cfo_he", "CfoApprovalTerminal"))
        auditor_sun = rt.osdk(_actor("organ:auditor_sun", "ExternalAuditTerminal"))

        # 1) Master data setup
        pol_id = steward.services.invoke(
            dom.FiAccountingService,
            "create_policy",
            company_code="CN10",
            fiscal_year=2025,
            large_adjustment_threshold=Decimal("120000.00"),
        ).return_value["政策编号"]
        p1 = steward.services.invoke(
            dom.FiAccountingService, "open_accounting_period", company_code="CN10", fiscal_year=2025, period_no=1, policy_id=pol_id
        ).return_value["期间控制编号"]
        p2 = steward.services.invoke(
            dom.FiAccountingService, "open_accounting_period", company_code="CN10", fiscal_year=2025, period_no=2, policy_id=pol_id
        ).return_value["期间控制编号"]

        acc_bank = steward.services.invoke(
            dom.FiAccountingService, "create_account", company_code="CN10", account_code="100201", account_name="银行存款", ifrs_account_code="IFRS-1002", account_class="ASSET"
        ).return_value["科目主档编号"]
        acc_ar = steward.services.invoke(
            dom.FiAccountingService, "create_account", company_code="CN10", account_code="112201", account_name="应收账款", ifrs_account_code="IFRS-1122", account_class="ASSET"
        ).return_value["科目主档编号"]
        acc_rev = steward.services.invoke(
            dom.FiAccountingService, "create_account", company_code="CN10", account_code="600101", account_name="主营业务收入", ifrs_account_code="IFRS-6001", account_class="REVENUE", normal_side="CREDIT"
        ).return_value["科目主档编号"]
        acc_exp = steward.services.invoke(
            dom.FiAccountingService, "create_account", company_code="CN10", account_code="660201", account_name="管理费用", ifrs_account_code="IFRS-6602", account_class="EXPENSE", require_cost_center=True
        ).return_value["科目主档编号"]
        acc_ap = steward.services.invoke(
            dom.FiAccountingService, "create_account", company_code="CN10", account_code="220201", account_name="应付账款", ifrs_account_code="IFRS-2202", account_class="LIABILITY", normal_side="CREDIT"
        ).return_value["科目主档编号"]
        acc_fa = steward.services.invoke(
            dom.FiAccountingService, "create_account", company_code="CN10", account_code="160101", account_name="固定资产原值", ifrs_account_code="IFRS-1601", account_class="ASSET"
        ).return_value["科目主档编号"]
        acc_depr = steward.services.invoke(
            dom.FiAccountingService, "create_account", company_code="CN10", account_code="160201", account_name="累计折旧与减值", ifrs_account_code="IFRS-1602", account_class="ASSET", normal_side="CREDIT"
        ).return_value["科目主档编号"]
        acc_disp = steward.services.invoke(
            dom.FiAccountingService, "create_account", company_code="CN10", account_code="671101", account_name="资产处置损益", ifrs_account_code="IFRS-6711", account_class="EXPENSE"
        ).return_value["科目主档编号"]

        cc_it = steward.services.invoke(
            dom.FiAccountingService, "create_cost_center", company_code="CN10", cost_center_code="CC-IT-01", cost_center_name="IT共享中心", profit_center_code="PC-HQ"
        ).return_value["成本中心编号"]
        cc_a = steward.services.invoke(
            dom.FiAccountingService, "create_cost_center", company_code="CN10", cost_center_code="CC-A", cost_center_name="华东事业部", profit_center_code="PC-A"
        ).return_value["成本中心编号"]
        cc_b = steward.services.invoke(
            dom.FiAccountingService, "create_cost_center", company_code="CN10", cost_center_code="CC-B", cost_center_name="华南事业部", profit_center_code="PC-B"
        ).return_value["成本中心编号"]

        # 2) CO Allocation + OpenItem clearing + Clearing Reversal (triggers VoucherArchiveApi + BankClearingApi)
        gl.services.invoke(
            dom.FiAccountingService,
            "allocate_cost_center_expense",
            period_id=p1,
            posting_date="2025-01-12",
            expense_account_id=acc_exp,
            offset_account_id=acc_ap,
            source_cost_center_id=cc_it,
            target_cost_center_a_id=cc_a,
            ratio_a_pct=Decimal("60.00"),
            target_cost_center_b_id=cc_b,
            amount=Decimal("150000.00"),
            summary="IT费用跨利润中心分摊",
            source_doc_ref="CO-ALLOC-01",
        )
        oi_id = cashier.services.invoke(
            dom.FiAccountingService,
            "create_open_item",
            period_id=p1,
            posting_date="2025-01-14",
            item_type="AR",
            counterparty_name="中铁建设集团",
            control_account_id=acc_ar,
            offset_account_id=acc_rev,
            amount=Decimal("500000.00"),
            source_doc_ref="AR-INV-202501",
            summary="销售合同应收挂账",
        ).return_value["未清项编号"]

        clr1 = cashier.services.invoke(
            dom.FiAccountingService,
            "clear_open_item_with_bank_receipt",
            period_id=p1,
            posting_date="2025-01-16",
            open_item_id=oi_id,
            bank_account_id=acc_bank,
            bank_receipt_no="BK-202501-001",
            clearing_amount=Decimal("200000.00"),
            counterparty_bank_last4="8831",
        ).return_value
        # Reverse first clearing and re-clear full 500,000 -> exercises both record_clearing and reverse_clearing
        reviewer.services.invoke(
            dom.FiAccountingService,
            "reverse_journal_entry",
            original_entry_id=clr1["已生成清账凭证编号"],
            reversal_period_id=p1,
            posting_date="2025-01-17",
            reversal_amount=Decimal("200000.00"),
            reason="银行错账退回冲销",
        )
        cashier.services.invoke(
            dom.FiAccountingService,
            "clear_open_item_with_bank_receipt",
            period_id=p1,
            posting_date="2025-01-18",
            open_item_id=oi_id,
            bank_account_id=acc_bank,
            bank_receipt_no="BK-202501-002",
            clearing_amount=Decimal("500000.00"),
            counterparty_bank_last4="8831",
        )

        # 3) Fixed Asset acquire + depreciation + impairment (via Post-Commit CFO relay!) + retirement
        fa1 = gl.services.invoke(
            dom.FiAccountingService,
            "acquire_fixed_asset",
            period_id=p1,
            posting_date="2025-01-19",
            asset_name="高精密检测仪器",
            asset_category="MACHINERY",
            asset_account_id=acc_fa,
            accum_depr_account_id=acc_depr,
            expense_account_id=acc_exp,
            offset_account_id=acc_bank,
            cost_center_id=cc_a,
            original_cost=Decimal("1000000.00"),
            residual_rate=Decimal("0.05"),
            useful_life_years=Decimal("10.00"),
            source_doc_ref="FA-ACQ-2025-01",
        ).return_value["固定资产卡片号"]
        gl.services.invoke(
            dom.FiAccountingService,
            "run_asset_depreciation",
            period_id=p1,
            posting_date="2025-01-25",
            asset_id=fa1,
            depreciation_amount=Decimal("8000.00"),
        )
        imp_adj = gl.services.invoke(
            dom.FiAccountingService,
            "submit_manual_adjustment",
            period_id=p1,
            debit_account_id=acc_exp,
            credit_account_id=acc_depr,
            cost_center_id=cc_a,
            asset_id=fa1,
            counterparty_name="资产评估机构",
            amount=Decimal("200000.00"),
            adjustment_type="ASSET_IMPAIRMENT",
            summary="精密检测仪器减值准备",
            attachment_anchor="VAL-202501",
            ifrs_parallel_note="IAS 36 减值与递延税同步列报",
        ).return_value["手工调账单号"]
        imp_wi = reviewer.services.invoke(
            dom.FiAccountingService,
            "review_manual_adjustment",
            adjustment_id=imp_adj,
            cfo_assignee_actor_id="organ:cfo_he",
        ).return_value["总监审批工单号"]

        # Post-Commit relay automatically runs apply_approval_receipt upon CFO completion!
        cfo_he.work_items.start(imp_wi)
        cfo_he.work_items.complete(
            imp_wi,
            resolution="批准减值入账",
            result_payload={"decision": "APPROVED", "recusal_confirmed": True, "comment": "符合准则要求"},
        )
        adj_after = gl.objects(dom.FiManualAdjustment).get(imp_adj)
        assert adj_after is not None and adj_after.status == "APPROVED" and adj_after.cfo_approved is True

        gl.services.invoke(
            dom.FiAccountingService, "post_manual_adjustment", adjustment_id=imp_adj, posting_date="2025-01-28"
        )

        # Acquire + retire second asset in p2
        fa2 = gl.services.invoke(
            dom.FiAccountingService,
            "acquire_fixed_asset",
            period_id=p2,
            posting_date="2025-02-05",
            asset_name="旧款测试终端",
            asset_category="ELECTRONIC",
            asset_account_id=acc_fa,
            accum_depr_account_id=acc_depr,
            expense_account_id=acc_exp,
            offset_account_id=acc_bank,
            cost_center_id=cc_b,
            original_cost=Decimal("60000.00"),
            residual_rate=Decimal("0.05"),
            useful_life_years=Decimal("3.00"),
            source_doc_ref="FA-ACQ-2025-02",
        ).return_value["固定资产卡片号"]
        gl.services.invoke(dom.FiAccountingService, "mark_asset_physically_scrapped", asset_id=fa2, scrap_note="主板烧毁报废")
        gl.services.invoke(
            dom.FiAccountingService,
            "retire_fixed_asset",
            period_id=p2,
            posting_date="2025-02-10",
            asset_id=fa2,
            disposal_account_id=acc_disp,
            disposal_cert_no="DISP-202502-09",
        )

        # 4) Compliance Alert + Post-Commit audit relay
        alert_wi = compliance.services.invoke(
            dom.FiAccountingService,
            "raise_compliance_alert",
            company_code="CN10",
            alert_type="CLOSED_PERIOD_BLOCK",
            ref_doc_id=p1,
            detail_note="月结前完成全量试算核验留痕",
            auditor_assignee_actor_id="organ:auditor_sun",
        ).return_value["合规预警工单号"]
        auditor_sun.work_items.start(alert_wi)
        auditor_sun.work_items.complete(
            alert_wi,
            resolution="外审已阅知留痕",
            result_payload={"acknowledged": True, "audit_opinion": "抽检合规无异常"},
        )
        alert_after = compliance.objects(dom.FiComplianceAlertWorkItem).get(alert_wi)
        assert alert_after is not None and alert_after.audit_closed is True

        # 5) Close period 1 -> immutable trial balance + archive_trial_balance + CLEARED open item -> CLOSED
        close_res = officer.services.invoke(dom.FiAccountingService, "close_accounting_period", period_id=p1).return_value
        assert close_res["期间状态"] == "已关账（不可逆）"
        assert close_res["关账操作人"] == "周岚"
        oi_closed = cashier.objects(dom.FiOpenItem).get(oi_id)
        assert oi_closed is not None and oi_closed.status == "CLOSED"

        # 6) Read-only external service query + PublicTrialBalancePortal via RuntimeGateway
        archive_summary = compliance.call_readonly_service(dom.VoucherArchiveApi, "query_archive_summary", company_code="CN10")
        assert archive_summary["已归档关账试算快照数"] == 1
        assert archive_summary["归档凭证借方合计（元）"] == archive_summary["归档凭证贷方合计（元）"]

        gw = build_gateway(rt)
        pub_tbs = gw.invoke_service(dom.PublicTrialBalancePortal, "list_closed_trial_balances", company_code="CN10").result
        assert len(pub_tbs) == 1
        assert pub_tbs[0]["会计期间"] == "2025-01"
        assert pub_tbs[0]["借贷试算差额（元）"] == "0.00"
        # Open period 2025-02 MUST NOT appear in public closed vouchers portal
        assert gw.invoke_service(dom.PublicTrialBalancePortal, "query_closed_period_vouchers", company_code="CN10", period_key="2025-02").result == []
        closed_vouchers = gw.invoke_service(dom.PublicTrialBalancePortal, "query_closed_period_vouchers", company_code="CN10", period_key="2025-01").result
        assert len(closed_vouchers) == int(close_res["期间已过账凭证张数"])
        assert all("internal_audit_note" not in row for row in closed_vouchers)

        # 7) Popperian Dual-World Homomorphism & ΔS_ext verification (live runtime)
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
    finally:
        rt.close()

    # 8) Persisted db_path X-ray verification via openontology_fde (clones sibling adapters.sqlite3)
    from openontology.mcp.fde_tools import verify_differential_falsification as mcp_verify_df

    xray = mcp_verify_df(
        runtime_module=str(Path(__file__).resolve().parents[1] / "runtime" / "erp_fi_co_runtime.py"),
        db_path=str(db_file),
        require_probe=True,
        run_bfs_exploration=False,
        run_adversarial=False,
    )
    assert xray["verdict"] == "CORROBORATED", f"Persisted db_path X-ray mismatch: {xray['counterexamples']}"
    assert xray["coverage"]["homomorphism_mismatch_count"] == 0
    assert xray["coverage"]["outbox_failure_count"] == 0


def test_actor_roster_personal_isolation_rls_sod_rbac_and_toctou(tmp_path: Path) -> None:
    db_file = tmp_path / "brain_iso.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        # 1) Default actor roster covers all 6 roles + 2 CFOs + 2 Auditors
        for aid in (
            "human:steward_lin",
            "human:gl_wang",
            "human:cashier_chen",
            "human:reviewer_li",
            "human:period_zhou",
            "human:compliance_wu",
            "organ:cfo_he",
            "organ:cfo_xu",
            "organ:auditor_sun",
            "organ:auditor_qian",
        ):
            rec = rt.actors.get(aid)
            assert rec is not None, f"Missing default actor {aid}"

        steward = rt.osdk(_actor("human:steward_lin", "FiStewardRole"))
        gl = rt.osdk(_actor("human:gl_wang", "FiGlAccountantRole"))
        reviewer = rt.osdk(_actor("human:reviewer_li", "FiReviewerRole"))
        compliance = rt.osdk(_actor("human:compliance_wu", "FiComplianceRole"))
        cfo_xu = rt.osdk(_actor("organ:cfo_xu", "CfoApprovalTerminal"))
        other_group_steward = rt.osdk(_actor("human:south_steward", "FiStewardRole", rls={"ssc_group": "华南集团共享财务中心"}))

        # 2) TOCTOU regression: dry_run -> sleep -> commit with expected_diff_hash on timestamped ops
        dry_pol = steward.actions.dry_run("FiAccountingService.create_policy", company_code="CN10", fiscal_year=2025)
        time.sleep(0.02)
        pol_commit = steward.actions.invoke(
            "FiAccountingService.create_policy",
            expected_diff_hash=dry_pol.diff_hash,
            company_code="CN10",
            fiscal_year=2025,
        )
        assert pol_commit.status == "COMMITTED"
        pol_id = pol_commit.return_value["政策编号"]

        # 3) RLS multi-group isolation: another ssc_group cannot see East China SSC policies
        assert other_group_steward.objects(dom.FiPolicy).all() == []
        assert len(steward.objects(dom.FiPolicy).all()) == 1

        # 4) Personal real-name WorkItem isolation: item assigned to organ:cfo_he cannot be hijacked by organ:cfo_xu
        prd_id = steward.services.invoke(
            dom.FiAccountingService, "open_accounting_period", company_code="CN10", fiscal_year=2025, period_no=1, policy_id=pol_id
        ).return_value["期间控制编号"]
        acc_d = steward.services.invoke(
            dom.FiAccountingService, "create_account", company_code="CN10", account_code="660209", account_name="咨询费", account_class="EXPENSE"
        ).return_value["科目主档编号"]
        acc_c = steward.services.invoke(
            dom.FiAccountingService, "create_account", company_code="CN10", account_code="220209", account_name="应付暂估", account_class="LIABILITY", normal_side="CREDIT"
        ).return_value["科目主档编号"]
        adj_id = gl.services.invoke(
            dom.FiAccountingService,
            "submit_manual_adjustment",
            period_id=prd_id,
            debit_account_id=acc_d,
            credit_account_id=acc_c,
            counterparty_name="某外部顾问",
            amount=Decimal("300000.00"),
            summary="大额咨询费调账",
            attachment_anchor="CON-300K",
        ).return_value["手工调账单号"]
        wi_id = reviewer.services.invoke(
            dom.FiAccountingService,
            "review_manual_adjustment",
            adjustment_id=adj_id,
            cfo_assignee_actor_id="organ:cfo_he",
        ).return_value["总监审批工单号"]
        with pytest.raises(PermissionDeniedError):
            cfo_xu.work_items.start(wi_id)

        # 5) Strict 2nd-line Compliance SoD RBAC & 1st-line separation
        for forbidden_for_compliance in (
            "FiAccountingService.post_standard_journal",
            "FiAccountingService.allocate_cost_center_expense",
            "FiAccountingService.submit_manual_adjustment",
            "FiAccountingService.post_manual_adjustment",
            "FiAccountingService.create_open_item",
            "FiAccountingService.clear_open_item_with_bank_receipt",
            "FiAccountingService.acquire_fixed_asset",
            "FiAccountingService.run_asset_depreciation",
            "FiAccountingService.close_accounting_period",
        ):
            with pytest.raises(PermissionDeniedError):
                compliance.actions.invoke(forbidden_for_compliance)

        for forbidden_for_gl in (
            "FiAccountingService.review_manual_adjustment",
            "FiAccountingService.close_accounting_period",
            "FiAccountingService.apply_approval_receipt",
            "FiAccountingService.create_policy",
        ):
            with pytest.raises(PermissionDeniedError):
                gl.actions.invoke(forbidden_for_gl)

        # 6) Friendly Chinese error & object label check (no raw English class leaks or timestamp truncation)
        code, msg = friendly_error(
            NotFoundError("FiPeriodControl:PRD-999 not found"),
            entity_labels={"FiPeriodControl": "会计期间开关控制"},
        )
        assert code == "NOT_FOUND"
        assert "FiPeriodControl" not in msg and "not found" not in msg.lower()
        assert "PRD-999" in msg and "会计期间开关控制" in msg

        lbl = format_object_label(
            dom.FiPeriodControl,
            {
                "id": "PRD-001",
                "company_code": "CN10",
                "period_key": "2025-01",
                "closed_at": "2025-02-02T10:00:00+00:00",
                "status": "CLOSED",
            },
            {},
        )
        assert "PRD-001" in lbl and "+00:0" not in lbl
    finally:
        rt.close()
