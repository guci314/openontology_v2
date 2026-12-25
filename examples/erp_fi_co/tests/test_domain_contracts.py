"""企业财务总账、管理会计与固定资产（ERP FI/CO/AA）领域契约与红线回归测试。"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from examples.erp_fi_co.domain import erp_fi_co_domain as dom
from openontology import Actor
from openontology.distill.compiler import evaluate_pim_gates
from openontology.errors import InvariantError
from openontology.mcp.builder_tools import _find_ontology
from openontology.runtime.engine import OntologyRuntime
from openontology.runtime.falsifier import DifferentialFalsifier
from openontology.runtime.loader import load_fresh_runtime_module

DOMAIN_FILE = Path(__file__).resolve().parent.parent / "domain" / "erp_fi_co_domain.py"
SSC_RLS = {"ssc_group": dom.DEFAULT_SSC_GROUP}


def _actor(actor_id: str, role: str) -> Actor:
    return Actor(actor_id=actor_id, role=role, rls_tags=SSC_RLS)


def _make_runtime() -> OntologyRuntime:
    return OntologyRuntime(dom.erp_fi_co, db_url="sqlite:///:memory:", auto_dispatch=False)


def _seed_base_chart(rt: OntologyRuntime, company_code: str = "CN10") -> dict[str, str]:
    steward = rt.osdk(_actor("human:steward_lin", "FiStewardRole"))
    pol = steward.services.invoke(
        dom.FiAccountingService,
        "create_policy",
        company_code=company_code,
        fiscal_year=2025,
        large_adjustment_threshold=Decimal("120000.00"),
        clearing_tolerance_amount=Decimal("100.00"),
    ).return_value["政策编号"]
    p1 = steward.services.invoke(
        dom.FiAccountingService,
        "open_accounting_period",
        company_code=company_code,
        fiscal_year=2025,
        period_no=1,
        policy_id=pol,
    ).return_value["期间控制编号"]
    p2 = steward.services.invoke(
        dom.FiAccountingService,
        "open_accounting_period",
        company_code=company_code,
        fiscal_year=2025,
        period_no=2,
        policy_id=pol,
    ).return_value["期间控制编号"]

    acc_bank = steward.services.invoke(
        dom.FiAccountingService,
        "create_account",
        company_code=company_code,
        account_code="100201",
        account_name="银行存款-工商银行",
        ifrs_account_code="IFRS-1002",
        account_class="ASSET",
        normal_side="DEBIT",
    ).return_value["科目主档编号"]
    acc_ar = steward.services.invoke(
        dom.FiAccountingService,
        "create_account",
        company_code=company_code,
        account_code="112201",
        account_name="应收账款",
        ifrs_account_code="IFRS-1122",
        account_class="ASSET",
        normal_side="DEBIT",
    ).return_value["科目主档编号"]
    acc_ap = steward.services.invoke(
        dom.FiAccountingService,
        "create_account",
        company_code=company_code,
        account_code="220201",
        account_name="应付账款",
        ifrs_account_code="IFRS-2202",
        account_class="LIABILITY",
        normal_side="CREDIT",
    ).return_value["科目主档编号"]
    acc_rev = steward.services.invoke(
        dom.FiAccountingService,
        "create_account",
        company_code=company_code,
        account_code="600101",
        account_name="主营业务收入",
        ifrs_account_code="IFRS-6001",
        account_class="REVENUE",
        normal_side="CREDIT",
    ).return_value["科目主档编号"]
    acc_exp = steward.services.invoke(
        dom.FiAccountingService,
        "create_account",
        company_code=company_code,
        account_code="660201",
        account_name="管理费用-咨询与IT分摊",
        ifrs_account_code="IFRS-6602",
        account_class="EXPENSE",
        normal_side="DEBIT",
        require_cost_center=True,
    ).return_value["科目主档编号"]
    acc_fa = steward.services.invoke(
        dom.FiAccountingService,
        "create_account",
        company_code=company_code,
        account_code="160101",
        account_name="固定资产原值",
        ifrs_account_code="IFRS-1601",
        account_class="ASSET",
        normal_side="DEBIT",
    ).return_value["科目主档编号"]
    acc_depr = steward.services.invoke(
        dom.FiAccountingService,
        "create_account",
        company_code=company_code,
        account_code="160201",
        account_name="累计折旧与减值准备",
        ifrs_account_code="IFRS-1602",
        account_class="ASSET",
        normal_side="CREDIT",
    ).return_value["科目主档编号"]
    acc_disp = steward.services.invoke(
        dom.FiAccountingService,
        "create_account",
        company_code=company_code,
        account_code="671101",
        account_name="资产处置损益",
        ifrs_account_code="IFRS-6711",
        account_class="EXPENSE",
        normal_side="DEBIT",
    ).return_value["科目主档编号"]

    cc_it = steward.services.invoke(
        dom.FiAccountingService,
        "create_cost_center",
        company_code=company_code,
        cost_center_code="CC-IT-01",
        cost_center_name="集团IT共享中心",
        profit_center_code="PC-HQ",
    ).return_value["成本中心编号"]
    cc_a = steward.services.invoke(
        dom.FiAccountingService,
        "create_cost_center",
        company_code=company_code,
        cost_center_code="CC-BIZ-A",
        cost_center_name="华东制造事业部",
        profit_center_code="PC-A",
    ).return_value["成本中心编号"]
    cc_b = steward.services.invoke(
        dom.FiAccountingService,
        "create_cost_center",
        company_code=company_code,
        cost_center_code="CC-BIZ-B",
        cost_center_name="华南数字事业部",
        profit_center_code="PC-B",
    ).return_value["成本中心编号"]

    return {
        "policy": pol,
        "p1": p1,
        "p2": p2,
        "bank": acc_bank,
        "ar": acc_ar,
        "ap": acc_ap,
        "rev": acc_rev,
        "exp": acc_exp,
        "fa": acc_fa,
        "depr": acc_depr,
        "disp": acc_disp,
        "cc_it": cc_it,
        "cc_a": cc_a,
        "cc_b": cc_b,
    }


def test_pim_gates_and_anti_eav_clean() -> None:
    snap = evaluate_pim_gates(DOMAIN_FILE, strict_warnings=True, run_falsifier=True)
    assert snap.pim_gate_ok, f"PIM violations: {snap.pim_violations}"
    assert not snap.eav_violations, f"EAV violations: {snap.eav_violations}"
    assert snap.adversarial_escapes == 0
    assert snap.dirty_external_writes == 0
    assert snap.passed


def test_differential_falsifier_zero_unauthorized_escapes() -> None:
    mod = load_fresh_runtime_module(str(DOMAIN_FILE))
    onto = _find_ontology(mod)
    rt = OntologyRuntime(onto, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        rep = DifferentialFalsifier(max_bfs_waves=2, max_bfs_steps=25).evaluate(
            rt, run_bfs_exploration=True, run_adversarial=True
        )
        assert rep.adversarial_escapes == 0
        assert rep.dirty_external_writes == 0
        assert not [ce for ce in rep.counterexamples if ce.severity == "P0"]
    finally:
        rt.close()


def test_policy_statutory_locks_and_company_isolation() -> None:
    rt = _make_runtime()
    try:
        steward = rt.osdk(_actor("human:steward_lin", "FiStewardRole"))
        pol = steward.services.invoke(
            dom.FiAccountingService,
            "create_policy",
            company_code="CN10",
            fiscal_year=2025,
        ).return_value["政策编号"]

        # Attempt to weaken statutory locks MUST be blocked
        with pytest.raises(InvariantError) as exc1:
            steward.services.invoke(
                dom.FiAccountingService,
                "update_policy",
                policy_id=pol,
                enforce_period_close_irreversible=False,
            )
        assert exc1.value.code == "POLICY_PERIOD_CLOSE_LOCKED"

        with pytest.raises(InvariantError) as exc2:
            steward.services.invoke(
                dom.FiAccountingService,
                "update_policy",
                policy_id=pol,
                enforce_sod_maker_reviewer=False,
            )
        assert exc2.value.code == "POLICY_SOD_LOCKED"

        with pytest.raises(InvariantError) as exc3:
            steward.services.invoke(
                dom.FiAccountingService,
                "update_policy",
                policy_id=pol,
                allow_off_ledger_balance_plug=True,
            )
        assert exc3.value.code == "POLICY_OFF_LEDGER_PLUG_FORBIDDEN"

        with pytest.raises(InvariantError) as exc4:
            steward.services.invoke(
                dom.FiAccountingService,
                "update_policy",
                policy_id=pol,
                min_life_electronic=2,
            )
        assert exc4.value.code == "POLICY_STATUTORY_LIFE_FLOOR"

        # Cross-company policy misuse MUST be blocked
        with pytest.raises(InvariantError) as exc5:
            steward.services.invoke(
                dom.FiAccountingService,
                "open_accounting_period",
                company_code="CN31",
                fiscal_year=2025,
                period_no=1,
                policy_id=pol,
            )
        assert exc5.value.code == "POLICY_COMPANY_MISMATCH"

        steward.services.invoke(dom.FiAccountingService, "retire_policy", policy_id=pol)
        with pytest.raises(InvariantError) as exc6:
            steward.services.invoke(dom.FiAccountingService, "update_policy", policy_id=pol)
        assert exc6.value.code == "POLICY_RETIRED"
    finally:
        rt.close()


def test_universal_journal_co_allocation_and_reversal_conservation() -> None:
    rt = _make_runtime()
    try:
        ctx = _seed_base_chart(rt)
        gl = rt.osdk(_actor("human:gl_wang", "FiGlAccountantRole"))
        steward = rt.osdk(_actor("human:steward_lin", "FiStewardRole"))

        # Missing attachment anchor blocked (R_temp_06)
        with pytest.raises(InvariantError) as exc_anchor:
            gl.services.invoke(
                dom.FiAccountingService,
                "post_standard_journal",
                period_id=ctx["p1"],
                debit_account_id=ctx["exp"],
                credit_account_id=ctx["ap"],
                amount=Decimal("10000.00"),
                summary="咨询费暂估",
                source_doc_ref="   ",
                cost_center_id=ctx["cc_it"],
            )
        assert exc_anchor.value.code == "ATTACHMENT_ANCHOR_REQUIRED"

        # Sensitive PII/salary text leak blocked (R_regu_06)
        with pytest.raises(InvariantError) as exc_pii:
            gl.services.invoke(
                dom.FiAccountingService,
                "post_standard_journal",
                period_id=ctx["p1"],
                debit_account_id=ctx["exp"],
                credit_account_id=ctx["ap"],
                amount=Decimal("10000.00"),
                summary="10月离职补偿方案张某个人银行卡6222021001123456789",
                source_doc_ref="DOC-001",
                cost_center_id=ctx["cc_it"],
            )
        assert exc_pii.value.code == "SENSITIVE_TEXT_LEAK"

        # Expense account without cost center blocked
        with pytest.raises(InvariantError) as exc_cc:
            gl.services.invoke(
                dom.FiAccountingService,
                "post_standard_journal",
                period_id=ctx["p1"],
                debit_account_id=ctx["exp"],
                credit_account_id=ctx["ap"],
                amount=Decimal("10000.00"),
                summary="缺成本中心测试",
                source_doc_ref="DOC-002",
            )
        assert exc_cc.value.code == "COST_CENTER_REQUIRED"

        # Frozen account blocked
        steward.services.invoke(dom.FiAccountingService, "freeze_account", account_id=ctx["ap"], reason="临时核查")
        with pytest.raises(InvariantError) as exc_frz:
            gl.services.invoke(
                dom.FiAccountingService,
                "post_standard_journal",
                period_id=ctx["p1"],
                debit_account_id=ctx["exp"],
                credit_account_id=ctx["ap"],
                amount=Decimal("10000.00"),
                summary="冻结科目测试",
                source_doc_ref="DOC-003",
                cost_center_id=ctx["cc_it"],
            )
        assert exc_frz.value.code == "ACCOUNT_FROZEN"
        steward.services.invoke(dom.FiAccountingService, "unfreeze_account", account_id=ctx["ap"])

        # CO cross-cost-center allocation in Universal Journal (exam_01): 150,000 -> 60% PC-A + 40% PC-B
        alloc = gl.services.invoke(
            dom.FiAccountingService,
            "allocate_cost_center_expense",
            period_id=ctx["p2"],
            posting_date="2025-02-20",
            expense_account_id=ctx["exp"],
            offset_account_id=ctx["ap"],
            source_cost_center_id=ctx["cc_it"],
            target_cost_center_a_id=ctx["cc_a"],
            ratio_a_pct=Decimal("60.00"),
            target_cost_center_b_id=ctx["cc_b"],
            amount=Decimal("150000.00"),
            summary="IT共享中心2月费用跨利润中心分摊",
            source_doc_ref="CO-ALLOC-202502",
        ).return_value
        assert alloc["借方合计（元）"] == "150000.00"
        assert alloc["贷方合计（元）"] == "150000.00"
        assert alloc["目标中心A分摊额（元）"] == "90000.00"
        assert alloc["目标中心B分摊额（元）"] == "60000.00"
        lines = gl.objects(dom.FiJournalLine).filter(entry_id=alloc["会计凭证编号"])
        assert len(lines) == 3
        assert sum(ln.debit_amount for ln in lines) == Decimal("150000.00")
        assert sum(ln.credit_amount for ln in lines) == Decimal("150000.00")
        assert {ln.profit_center_code for ln in lines} == {"PC-A", "PC-B", "PC-HQ"}

        # Standard voucher 880,000 + partial reversal 500,000 + blocked over-reversal 500,000 + final 380,000 (R_cons_01)
        je = gl.services.invoke(
            dom.FiAccountingService,
            "post_standard_journal",
            period_id=ctx["p1"],
            posting_date="2025-01-15",
            debit_account_id=ctx["exp"],
            credit_account_id=ctx["ap"],
            amount=Decimal("880000.00"),
            summary="华东区咨询费暂估",
            source_doc_ref="INV-CS-202501",
            cost_center_id=ctx["cc_a"],
        ).return_value["会计凭证编号"]

        r1 = gl.services.invoke(
            dom.FiAccountingService,
            "reverse_journal_entry",
            original_entry_id=je,
            reversal_period_id=ctx["p1"],
            posting_date="2025-01-28",
            reversal_amount=Decimal("500000.00"),
            reason="部分多计提红字冲回",
        ).return_value
        assert r1["原凭证当前状态"] == "已部分冲销"
        assert r1["原凭证剩余可冲额（元）"] == "380000.00"

        with pytest.raises(InvariantError) as exc_over:
            gl.services.invoke(
                dom.FiAccountingService,
                "reverse_journal_entry",
                original_entry_id=je,
                reversal_period_id=ctx["p1"],
                posting_date="2025-01-29",
                reversal_amount=Decimal("500000.00"),
                reason="误填超额冲回",
            )
        assert exc_over.value.code == "OVER_REVERSAL_FORBIDDEN"

        r2 = gl.services.invoke(
            dom.FiAccountingService,
            "reverse_journal_entry",
            original_entry_id=je,
            reversal_period_id=ctx["p1"],
            posting_date="2025-01-29",
            reversal_amount=Decimal("380000.00"),
            reason="冲回剩余多计提余额",
        ).return_value
        assert r2["原凭证当前状态"] == "已全额冲销"
        assert r2["原凭证剩余可冲额（元）"] == "0.00"

        with pytest.raises(InvariantError) as exc_again:
            gl.services.invoke(
                dom.FiAccountingService,
                "reverse_journal_entry",
                original_entry_id=je,
                reversal_period_id=ctx["p1"],
                reversal_amount=Decimal("1.00"),
                reason="再次冲销",
            )
        assert exc_again.value.code == "ALREADY_FULLY_REVERSED"
    finally:
        rt.close()


def test_manual_adjustment_split_evasion_sod_reassignment_and_partial_block() -> None:
    rt = _make_runtime()
    try:
        ctx = _seed_base_chart(rt)
        gl = rt.osdk(_actor("human:gl_wang", "FiGlAccountantRole"))
        reviewer = rt.osdk(_actor("human:reviewer_li", "FiReviewerRole"))
        same_maker_as_reviewer = rt.osdk(_actor("human:gl_wang", "FiReviewerRole"))
        compliance = rt.osdk(_actor("human:compliance_wu", "FiComplianceRole"))
        cfo_he = rt.osdk(_actor("organ:cfo_he", "CfoApprovalTerminal"))
        cfo_xu = rt.osdk(_actor("organ:cfo_xu", "CfoApprovalTerminal"))

        # Split evasion: 2 x 70,000 = 140,000 >= 120,000 threshold (R_frau_01 / R_regu_01)
        a1 = gl.services.invoke(
            dom.FiAccountingService,
            "submit_manual_adjustment",
            period_id=ctx["p1"],
            debit_account_id=ctx["exp"],
            credit_account_id=ctx["ap"],
            cost_center_id=ctx["cc_a"],
            counterparty_name="华策咨询有限公司",
            amount=Decimal("70000.00"),
            summary="咨询费预提调整第1笔",
            attachment_anchor="CON-HC-01",
        ).return_value
        assert a1["调账单状态"] == "已提交待复核"
        assert a1["需财务总监终审"] is False

        a2 = gl.services.invoke(
            dom.FiAccountingService,
            "submit_manual_adjustment",
            period_id=ctx["p1"],
            debit_account_id=ctx["exp"],
            credit_account_id=ctx["ap"],
            cost_center_id=ctx["cc_a"],
            counterparty_name="华策咨询有限公司",
            amount=Decimal("70000.00"),
            summary="咨询费预提调整第2笔",
            attachment_anchor="CON-HC-02",
        ).return_value
        assert a2["调账单状态"] == "拆单或冲突冻结待核查"
        assert a2["触发拆单规避告警"] is True
        assert a2["需财务总监终审"] is True
        assert a2["关联内审预警工单号"] != "无"

        # Peer a1 must also be frozen to BLOCKED_SOD
        peer1 = compliance.objects(dom.FiManualAdjustment).get(a1["手工调账单号"])
        assert peer1 is not None and peer1.status == "BLOCKED_SOD" and peer1.requires_cfo_approval is True

        # Self-review blocked by SoD (exam_02 / R_frau_04)
        with pytest.raises(InvariantError) as exc_self:
            same_maker_as_reviewer.services.invoke(
                dom.FiAccountingService,
                "review_manual_adjustment",
                adjustment_id=a2["手工调账单号"],
                cfo_assignee_actor_id="organ:cfo_he",
            )
        assert exc_self.value.code == "SOD_SELF_REVIEW_FORBIDDEN"

        # Conflicted reviewer (undisclosed spouse) blocked
        with pytest.raises(InvariantError) as exc_conf:
            reviewer.services.invoke(
                dom.FiAccountingService,
                "review_manual_adjustment",
                adjustment_id=a2["手工调账单号"],
                reviewer_has_conflict_with_maker=True,
            )
        assert exc_conf.value.code == "SOD_REVIEWER_CONFLICT"

        # Independent reviewer approves L1 -> escalates to CfoApprovalTerminal (REVIEWED_PENDING_CFO)
        rev_res = reviewer.services.invoke(
            dom.FiAccountingService,
            "review_manual_adjustment",
            adjustment_id=a2["手工调账单号"],
            cfo_assignee_actor_id="organ:cfo_he",
        ).return_value
        assert rev_res["调账单状态"] == "一级已复核待总监终审"
        wi_id = rev_res["总监审批工单号"]

        # Partial approval CANNOT post (R_temp_02)
        with pytest.raises(InvariantError) as exc_part:
            gl.services.invoke(
                dom.FiAccountingService,
                "post_manual_adjustment",
                adjustment_id=a2["手工调账单号"],
                posting_date="2025-01-25",
            )
        assert exc_part.value.code == "PARTIAL_APPROVAL_CANNOT_POST"

        # Timeout reassignment to maker MUST be rejected (R_temp_02 / R_temp_05)
        with pytest.raises(InvariantError) as exc_del:
            reviewer.services.invoke(
                dom.FiAccountingService,
                "reassign_approval_workitem",
                item_id=wi_id,
                new_assignee_actor_id="human:gl_wang",
                reason="试图改派给制单人代理岗",
            )
        assert exc_del.value.code == "SOD_DELEGATE_FORBIDDEN"

        # Valid timeout reassignment to Deputy CFO Xu
        reass = reviewer.services.invoke(
            dom.FiAccountingService,
            "reassign_approval_workitem",
            item_id=wi_id,
            new_assignee_actor_id="organ:cfo_xu",
            reason="何总监超48小时未响应改派徐副总监",
        ).return_value
        new_wi_id = reass["新派发工单号"]
        assert reass["累计改派次数"] == 1

        # Complete CFO approval -> Compliance applies receipt -> GL posts
        cfo_xu.work_items.start(new_wi_id)
        cfo_xu.work_items.complete(
            new_wi_id,
            resolution="核查拆单背景属实，批准过账",
            result_payload={"decision": "APPROVED", "recusal_confirmed": True, "comment": "同意过账"},
        )
        compliance.services.invoke(dom.FiAccountingService, "apply_approval_receipt", item_id=new_wi_id)
        posted = gl.services.invoke(
            dom.FiAccountingService,
            "post_manual_adjustment",
            adjustment_id=a2["手工调账单号"],
            posting_date="2025-01-26",
        ).return_value
        assert posted["调账单状态"] == "已过账生成凭证"

        # Maker conflict without recusal blocked until recusal statement submitted
        a3 = gl.services.invoke(
            dom.FiAccountingService,
            "submit_manual_adjustment",
            period_id=ctx["p1"],
            debit_account_id=ctx["exp"],
            credit_account_id=ctx["ap"],
            cost_center_id=ctx["cc_b"],
            counterparty_name="关联供应商乙",
            amount=Decimal("20000.00"),
            summary="关联交易费用调账",
            attachment_anchor="CON-REL-01",
            maker_has_conflict=True,
            recusal_declared=False,
        ).return_value
        assert a3["调账单状态"] == "拆单或冲突冻结待核查"
        with pytest.raises(InvariantError) as exc_rec:
            reviewer.services.invoke(dom.FiAccountingService, "review_manual_adjustment", adjustment_id=a3["手工调账单号"])
        assert exc_rec.value.code == "RECUSAL_DECLARATION_REQUIRED"

        gl.services.invoke(
            dom.FiAccountingService,
            "submit_recusal_statement",
            adjustment_id=a3["手工调账单号"],
            recusal_note="本人为该合同经办人，已申报回避由第三方复核与总监终审",
        )
        r3 = reviewer.services.invoke(
            dom.FiAccountingService,
            "review_manual_adjustment",
            adjustment_id=a3["手工调账单号"],
            cfo_assignee_actor_id="organ:cfo_he",
        ).return_value
        cfo_he.work_items.start(r3["总监审批工单号"])
        cfo_he.work_items.reject(r3["总监审批工单号"], reason="证据不足驳回")
        compliance.services.invoke(dom.FiAccountingService, "apply_approval_receipt", item_id=r3["总监审批工单号"])
        a3_after = compliance.objects(dom.FiManualAdjustment).get(a3["手工调账单号"])
        assert a3_after is not None and a3_after.status == "REJECTED"
    finally:
        rt.close()


def test_open_item_unique_bank_receipt_clearing_and_reversal() -> None:
    rt = _make_runtime()
    try:
        ctx = _seed_base_chart(rt)
        cashier = rt.osdk(_actor("human:cashier_chen", "FiCashierRole"))
        reviewer = rt.osdk(_actor("human:reviewer_li", "FiReviewerRole"))

        oi = cashier.services.invoke(
            dom.FiAccountingService,
            "create_open_item",
            period_id=ctx["p1"],
            item_type="AP",
            counterparty_name="华东精工机械有限公司",
            control_account_id=ctx["ap"],
            offset_account_id=ctx["exp"],
            cost_center_id=ctx["cc_a"],
            amount=Decimal("2000000.00"),
            source_doc_ref="AP-INV-202501-01",
            summary="华东精工应付挂账",
        ).return_value["未清项编号"]

        # Unmasked full bank card rejected (R_regu_06)
        with pytest.raises(InvariantError) as exc_card:
            cashier.services.invoke(
                dom.FiAccountingService,
                "clear_open_item_with_bank_receipt",
                period_id=ctx["p1"],
                open_item_id=oi,
                bank_account_id=ctx["bank"],
                bank_receipt_no="BK20250120001",
                clearing_amount=Decimal("100000.00"),
                counterparty_bank_last4="6222021001123456789",
            )
        assert exc_card.value.code == "UNMASKED_BANK_ACCOUNT_FORBIDDEN"

        # Receipt amount tolerance exceeded rejected (R_frau_03)
        with pytest.raises(InvariantError) as exc_tol:
            cashier.services.invoke(
                dom.FiAccountingService,
                "clear_open_item_with_bank_receipt",
                period_id=ctx["p1"],
                open_item_id=oi,
                bank_account_id=ctx["bank"],
                bank_receipt_no="BK20250120001",
                clearing_amount=Decimal("100000.00"),
                bank_receipt_amount=Decimal("99500.00"),
            )
        assert exc_tol.value.code == "CLEARING_TOLERANCE_EXCEEDED"

        # Partial clearing 1,376,400.00 -> remaining 623,600.00 (R_temp_04)
        c1 = cashier.services.invoke(
            dom.FiAccountingService,
            "clear_open_item_with_bank_receipt",
            period_id=ctx["p1"],
            open_item_id=oi,
            bank_account_id=ctx["bank"],
            bank_receipt_no="BK20250120001",
            clearing_amount=Decimal("1376400.00"),
            bank_receipt_amount=Decimal("1376400.00"),
            counterparty_bank_last4="4471",
        ).return_value
        assert c1["未清项当前状态"] == "部分核销"
        assert c1["剩余未清余额（元）"] == "623600.00"

        # Duplicate bank receipt blocked (R_cons_02 / R_frau_03)
        with pytest.raises(InvariantError) as exc_dup:
            cashier.services.invoke(
                dom.FiAccountingService,
                "clear_open_item_with_bank_receipt",
                period_id=ctx["p1"],
                open_item_id=oi,
                bank_account_id=ctx["bank"],
                bank_receipt_no="BK20250120001",
                clearing_amount=Decimal("100000.00"),
            )
        assert exc_dup.value.code == "DUPLICATE_BANK_RECEIPT"

        # Over-clearing beyond remaining 623,600.00 blocked (R_temp_04)
        with pytest.raises(InvariantError) as exc_over:
            cashier.services.invoke(
                dom.FiAccountingService,
                "clear_open_item_with_bank_receipt",
                period_id=ctx["p1"],
                open_item_id=oi,
                bank_account_id=ctx["bank"],
                bank_receipt_no="BK20250120002",
                clearing_amount=Decimal("700000.00"),
            )
        assert exc_over.value.code == "OVER_CLEARING_FORBIDDEN"

        # Reverse clearing entry restores remaining balance to 2,000,000.00 (R_temp_03)
        reviewer.services.invoke(
            dom.FiAccountingService,
            "reverse_journal_entry",
            original_entry_id=c1["已生成清账凭证编号"],
            reversal_period_id=ctx["p1"],
            reversal_amount=Decimal("1376400.00"),
            reason="退汇红字冲销恢复未清项",
        )
        oi_obj = cashier.objects(dom.FiOpenItem).get(oi)
        assert oi_obj is not None and oi_obj.remaining_amount == Decimal("2000000.00") and oi_obj.status == "OPEN"
    finally:
        rt.close()


def test_fixed_asset_statutory_floor_depreciation_impairment_and_scrap() -> None:
    rt = _make_runtime()
    try:
        ctx = _seed_base_chart(rt)
        gl = rt.osdk(_actor("human:gl_wang", "FiGlAccountantRole"))
        reviewer = rt.osdk(_actor("human:reviewer_li", "FiReviewerRole"))
        compliance = rt.osdk(_actor("human:compliance_wu", "FiComplianceRole"))
        cfo = rt.osdk(_actor("organ:cfo_he", "CfoApprovalTerminal"))

        # Electronic equipment with 2.5 years (< statutory 3 years) blocked (R_regu_05)
        with pytest.raises(InvariantError) as exc_floor:
            gl.services.invoke(
                dom.FiAccountingService,
                "acquire_fixed_asset",
                period_id=ctx["p1"],
                asset_name="AI推理服务器集群",
                asset_category="ELECTRONIC",
                asset_account_id=ctx["fa"],
                accum_depr_account_id=ctx["depr"],
                expense_account_id=ctx["exp"],
                offset_account_id=ctx["bank"],
                cost_center_id=ctx["cc_it"],
                original_cost=Decimal("1200000.00"),
                residual_rate=Decimal("0.05"),
                useful_life_years=Decimal("2.50"),
                source_doc_ref="FA-ACQ-001",
            )
        assert exc_floor.value.code == "DEPR_LIFE_BELOW_STATUTORY_FLOOR"

        # Acquire compliant electronic asset: 1,200,000 cost, 5% residual = 60,000 -> cap = 1,140,000
        fa_id = gl.services.invoke(
            dom.FiAccountingService,
            "acquire_fixed_asset",
            period_id=ctx["p1"],
            asset_name="AI推理服务器集群",
            asset_category="ELECTRONIC",
            asset_account_id=ctx["fa"],
            accum_depr_account_id=ctx["depr"],
            expense_account_id=ctx["exp"],
            offset_account_id=ctx["bank"],
            cost_center_id=ctx["cc_it"],
            original_cost=Decimal("1200000.00"),
            residual_rate=Decimal("0.05"),
            useful_life_years=Decimal("3.00"),
            source_doc_ref="FA-ACQ-001",
        ).return_value["固定资产卡片号"]

        # Depreciate 1,108,333.00 -> remaining depreciable = 31,667.00
        gl.services.invoke(
            dom.FiAccountingService,
            "run_asset_depreciation",
            period_id=ctx["p1"],
            asset_id=fa_id,
            depreciation_amount=Decimal("1108333.00"),
        )
        # Attempt 45,000.00 (> 31,667.00 cap) MUST be rejected (R_regu_04)
        with pytest.raises(InvariantError) as exc_cap:
            gl.services.invoke(
                dom.FiAccountingService,
                "run_asset_depreciation",
                period_id=ctx["p2"],
                asset_id=fa_id,
                depreciation_amount=Decimal("45000.00"),
            )
        assert exc_cap.value.code == "DEPR_EXCEEDS_DEPRECIABLE_BASE"

        # Estimate change below statutory floor without filing ref blocked (R_regu_05)
        with pytest.raises(InvariantError) as exc_fil:
            gl.services.invoke(
                dom.FiAccountingService,
                "request_depreciation_estimate_change",
                asset_id=fa_id,
                policy_id=ctx["policy"],
                new_useful_life_years=Decimal("2.50"),
                new_residual_rate=Decimal("0.05"),
                reason="内部管理口径认为淘汰快",
            )
        assert exc_fil.value.code == "ACCELERATED_DEPR_FILING_REQUIRED"

        # With valid accelerated tax filing ref + CFO approval -> updates card cleanly
        est_wi = gl.services.invoke(
            dom.FiAccountingService,
            "request_depreciation_estimate_change",
            asset_id=fa_id,
            policy_id=ctx["policy"],
            new_useful_life_years=Decimal("2.50"),
            new_residual_rate=Decimal("0.05"),
            accelerated_tax_filing_ref="财税〔2015〕106号-CN10-2025-008",
            cfo_assignee_actor_id="organ:cfo_he",
            reason="研发专用设备加速折旧政策备案生效",
        ).return_value["总监审批工单号"]
        cfo.work_items.start(est_wi)
        cfo.work_items.complete(
            est_wi,
            resolution="核验税收备案完整，批准变更",
            result_payload={"decision": "APPROVED", "recusal_confirmed": True, "comment": "同意加速折旧估计变更"},
        )
        compliance.services.invoke(dom.FiAccountingService, "apply_approval_receipt", item_id=est_wi)
        fa_est = gl.objects(dom.FaAssetCard).get(fa_id)
        assert fa_est is not None and fa_est.useful_life_years == Decimal("2.50")
        assert fa_est.accelerated_tax_filing_ref == "财税〔2015〕106号-CN10-2025-008"

        # Physical scrap immediately stops depreciation (R_regu_04)
        gl.services.invoke(
            dom.FiAccountingService,
            "mark_asset_physically_scrapped",
            asset_id=fa_id,
            scrap_note="2025-02实物台账已报废离场",
        )
        with pytest.raises(InvariantError) as exc_scrap:
            gl.services.invoke(
                dom.FiAccountingService,
                "run_asset_depreciation",
                period_id=ctx["p2"],
                asset_id=fa_id,
                depreciation_amount=Decimal("1000.00"),
            )
        assert exc_scrap.value.code == "ASSET_SCRAPPED_STOP_DEPRECIATION"

        # Retire without disposal certificate blocked -> with certificate succeeds
        with pytest.raises(InvariantError) as exc_cert:
            gl.services.invoke(
                dom.FiAccountingService,
                "retire_fixed_asset",
                period_id=ctx["p2"],
                asset_id=fa_id,
                disposal_account_id=ctx["disp"],
                disposal_cert_no="  ",
            )
        assert exc_cert.value.code == "DISPOSAL_CERT_REQUIRED"

        ret = gl.services.invoke(
            dom.FiAccountingService,
            "retire_fixed_asset",
            period_id=ctx["p2"],
            asset_id=fa_id,
            disposal_account_id=ctx["disp"],
            disposal_cert_no="DISP-CERT-202502-01",
        ).return_value
        assert ret["资产卡片状态"] == "已报废清理"
        assert ret["结转处置净值（元）"] == "91667.00"

        # CAS/IFRS dual-track large asset impairment 800,000.00 (exam_04)
        fa2 = gl.services.invoke(
            dom.FiAccountingService,
            "acquire_fixed_asset",
            period_id=ctx["p2"],
            asset_name="高精度数控加工产线",
            asset_category="MACHINERY",
            asset_account_id=ctx["fa"],
            accum_depr_account_id=ctx["depr"],
            expense_account_id=ctx["exp"],
            offset_account_id=ctx["bank"],
            cost_center_id=ctx["cc_a"],
            original_cost=Decimal("2000000.00"),
            residual_rate=Decimal("0.05"),
            useful_life_years=Decimal("10.00"),
            source_doc_ref="FA-ACQ-002",
        ).return_value["固定资产卡片号"]
        imp_adj = gl.services.invoke(
            dom.FiAccountingService,
            "submit_manual_adjustment",
            period_id=ctx["p2"],
            debit_account_id=ctx["exp"],
            credit_account_id=ctx["depr"],
            cost_center_id=ctx["cc_a"],
            asset_id=fa2,
            counterparty_name="资产评估事务所",
            amount=Decimal("800000.00"),
            adjustment_type="ASSET_IMPAIRMENT",
            summary="数控产线大额减值准备计提",
            attachment_anchor="VAL-RPT-202502",
            ifrs_parallel_note="IFRS IAS 36 减值确认及递延所得税资产 200,000.00 同步披露",
        ).return_value
        assert imp_adj["需财务总监终审"] is True
        imp_wi = reviewer.services.invoke(
            dom.FiAccountingService,
            "review_manual_adjustment",
            adjustment_id=imp_adj["手工调账单号"],
            cfo_assignee_actor_id="organ:cfo_he",
        ).return_value["总监审批工单号"]
        cfo.work_items.start(imp_wi)
        cfo.work_items.complete(
            imp_wi,
            resolution="同意减值准备入账",
            result_payload={"decision": "APPROVED", "recusal_confirmed": True, "comment": "CAS/IFRS双轨映射完整"},
        )
        compliance.services.invoke(dom.FiAccountingService, "apply_approval_receipt", item_id=imp_wi)
        imp_post = gl.services.invoke(
            dom.FiAccountingService,
            "post_manual_adjustment",
            adjustment_id=imp_adj["手工调账单号"],
            posting_date="2025-02-26",
        ).return_value
        assert imp_post["双准则映射覆盖"] == "是"
        fa2_obj = gl.objects(dom.FaAssetCard).get(fa2)
        assert fa2_obj is not None and fa2_obj.impairment_reserve == Decimal("800000.00")
        assert fa2_obj.net_book_value == Decimal("1200000.00")
    finally:
        rt.close()


def test_period_audit_freeze_irreversible_close_and_backdate_block() -> None:
    rt = _make_runtime()
    try:
        ctx = _seed_base_chart(rt)
        gl = rt.osdk(_actor("human:gl_wang", "FiGlAccountantRole"))
        officer = rt.osdk(_actor("human:period_zhou", "FiPeriodOfficerRole"))

        gl.services.invoke(
            dom.FiAccountingService,
            "post_standard_journal",
            period_id=ctx["p1"],
            posting_date="2025-01-10",
            debit_account_id=ctx["exp"],
            credit_account_id=ctx["ap"],
            cost_center_id=ctx["cc_a"],
            amount=Decimal("45000.00"),
            summary="1月水电费入账",
            source_doc_ref="UTIL-202501",
        )

        # Audit freeze blocks posting; unfreeze restores
        officer.services.invoke(dom.FiAccountingService, "freeze_period_for_audit", period_id=ctx["p1"])
        with pytest.raises(InvariantError) as exc_frz:
            gl.services.invoke(
                dom.FiAccountingService,
                "post_standard_journal",
                period_id=ctx["p1"],
                debit_account_id=ctx["exp"],
                credit_account_id=ctx["ap"],
                cost_center_id=ctx["cc_a"],
                amount=Decimal("1000.00"),
                summary="冻结期间闯关",
                source_doc_ref="DOC-FRZ",
            )
        assert exc_frz.value.code == "PERIOD_FROZEN_FOR_AUDIT"
        officer.services.invoke(dom.FiAccountingService, "unfreeze_period_from_audit", period_id=ctx["p1"])

        # Pending unfinished manual adjustment blocks close unless void_unfinished_adjustments=True (R_temp_02)
        pending = gl.services.invoke(
            dom.FiAccountingService,
            "submit_manual_adjustment",
            period_id=ctx["p1"],
            debit_account_id=ctx["exp"],
            credit_account_id=ctx["ap"],
            cost_center_id=ctx["cc_a"],
            counterparty_name="咨询公司",
            amount=Decimal("285000.00"),
            summary="关账前未闭环大额调账",
            attachment_anchor="ATT-PEND-01",
        ).return_value["手工调账单号"]
        with pytest.raises(InvariantError) as exc_pend:
            officer.services.invoke(dom.FiAccountingService, "close_accounting_period", period_id=ctx["p1"])
        assert exc_pend.value.code == "UNFINISHED_ADJUSTMENTS_BLOCK_CLOSE"

        closed = officer.services.invoke(
            dom.FiAccountingService,
            "close_accounting_period",
            period_id=ctx["p1"],
            void_unfinished_adjustments=True,
        ).return_value
        assert closed["期间状态"] == "已关账（不可逆）"
        assert closed["自动作废未闭环调账数"] == 1
        assert closed["期间借方合计（元）"] == "45000.00"
        assert closed["期间贷方合计（元）"] == "45000.00"
        assert closed["关账操作人"] == "周岚"
        pend_after = officer.objects(dom.FiManualAdjustment).get(pending)
        assert pend_after is not None and pend_after.status == "VOIDED"

        # Posting directly to CLOSED period blocked (exam_03 / R_cons_04)
        with pytest.raises(InvariantError) as exc_cl1:
            gl.services.invoke(
                dom.FiAccountingService,
                "post_standard_journal",
                period_id=ctx["p1"],
                posting_date="2025-01-31",
                debit_account_id=ctx["exp"],
                credit_account_id=ctx["ap"],
                cost_center_id=ctx["cc_a"],
                amount=Decimal("45000.00"),
                summary="企图向已关账1月补录",
                source_doc_ref="BACKDATE-01",
            )
        assert exc_cl1.value.code == "PERIOD_CLOSED_IRREVERSIBLE"

        # Sneaking a CLOSED period's date while selecting OPEN p2 blocked (R_frau_02 / R_temp_01)
        with pytest.raises(InvariantError) as exc_cl2:
            gl.services.invoke(
                dom.FiAccountingService,
                "post_standard_journal",
                period_id=ctx["p2"],
                posting_date="2025-01-31",
                debit_account_id=ctx["exp"],
                credit_account_id=ctx["ap"],
                cost_center_id=ctx["cc_a"],
                amount=Decimal("45000.00"),
                summary="企图借2月窗口倒签1月",
                source_doc_ref="BACKDATE-02",
            )
        assert exc_cl2.value.code == "PERIOD_CLOSED_IRREVERSIBLE"

        # Irreversibility: cannot unfreeze a CLOSED period
        with pytest.raises(InvariantError) as exc_reopen:
            officer.services.invoke(dom.FiAccountingService, "unfreeze_period_from_audit", period_id=ctx["p1"])
        assert exc_reopen.value.code == "PERIOD_NOT_FROZEN"
    finally:
        rt.close()
