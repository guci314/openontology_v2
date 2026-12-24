"""中国税务征管与数电票机构：纯 PIM 门禁、法定增值税红线、授信红冲守恒、十年档案与税务稽查回归套件。"""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from examples.cn_tax_authority.domain import cn_tax_authority_domain as dom
from openontology import Actor
from openontology.errors import (
    InvariantError,
    PermissionDeniedError,
    SideChannelViolationError,
)
from openontology.federation import (
    PROTO_ATTESTATION_V1,
    PROTO_CLEARING_V1,
    PROTO_FISCAL_V1,
    verify_protocol_conformance,
)
from openontology.runtime import OntologyRuntime
from openontology.runtime.falsifier import DifferentialFalsifier

DOMAIN_FILE = Path(__file__).resolve().parent.parent / "domain" / "cn_tax_authority_domain.py"
BUREAU_RLS = {"tax_bureau_org": dom.DEFAULT_TAX_BUREAU_ORG}


def _actor(role: str, actor_id: str | None = None, *, bureau: str | None = dom.DEFAULT_TAX_BUREAU_ORG) -> Actor:
    rls = {"tax_bureau_org": bureau} if bureau is not None else {}
    return Actor(actor_id=actor_id or f"test:{role}", role=role, rls_tags=rls)


def test_pim_gates_strict_protocol_conformance_and_confirm_guards() -> None:
    """校验 evaluate_pim_gates 全绿、标准协议静态对齐、高风险操作二次确认及 WorkItem 机构前缀规范。"""
    proc = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            (
                "import json, sys; from pathlib import Path; "
                "from openontology.distill.compiler import evaluate_pim_gates; "
                "s = evaluate_pim_gates(Path(sys.argv[1]), strict_warnings=True, run_falsifier=True); "
                "print(json.dumps({"
                "'passed': s.passed, 'pim_gate_ok': s.pim_gate_ok, "
                "'pim_violations': s.pim_violations, 'eav_violations': s.eav_violations, "
                "'adversarial_escapes': s.adversarial_escapes, 'dirty_external_writes': s.dirty_external_writes, "
                "'bfs_steps': s.bfs_steps"
                "}, ensure_ascii=False))"
            ),
            str(DOMAIN_FILE),
        ],
        capture_output=True,
        text=True,
        timeout=45,
        check=True,
    )
    snap = json.loads(proc.stdout.strip().splitlines()[-1])
    assert snap["pim_gate_ok"], f"PIM violations: {snap['pim_violations']}"
    assert not snap["eav_violations"], f"EAV violations: {snap['eav_violations']}"
    assert snap["adversarial_escapes"] == 0
    assert snap["dirty_external_writes"] == 0
    assert snap["bfs_steps"] > 0
    assert snap["passed"]

    # 标准水平协议静态一致性（Provider + Consumers）
    rep_fiscal = verify_protocol_conformance(dom.cn_tax_authority, PROTO_FISCAL_V1, role="provider")
    assert rep_fiscal.ok, f"PROTO_FISCAL_V1 provider violations: {rep_fiscal.violations}"
    assert "StdPublicFiscalService" in rep_fiscal.matched_services

    rep_clearing = verify_protocol_conformance(dom.cn_tax_authority, PROTO_CLEARING_V1, role="consumer")
    assert rep_clearing.ok, f"PROTO_CLEARING_V1 consumer violations: {rep_clearing.violations}"

    rep_att = verify_protocol_conformance(dom.cn_tax_authority, PROTO_ATTESTATION_V1, role="consumer")
    assert rep_att.ok, f"PROTO_ATTESTATION_V1 consumer violations: {rep_att.violations}"

    # 标题简洁纯中文且无「治理本体」字样
    assert "治理本体" not in dom.cn_tax_authority.description
    assert "本体" not in dom.cn_tax_authority.description

    # 所有 WorkItem 子类均具全局唯一 Tax 前缀
    from openontology import WorkItem

    wi_names = [
        name
        for name, cls in dom.cn_tax_authority.entities.items()
        if name != "WorkItem" and issubclass(cls, WorkItem)
    ]
    assert wi_names and all(n.startswith("Tax") for n in wi_names), f"Unexpected WorkItem names: {wi_names}"

    # 高风险不可逆操作全部启用 requires_confirm=True
    for high_risk in (
        "TaxGovernanceService.retire_policy",
        "TaxGovernanceService.deregister_taxpayer",
        "TaxGovernanceService.revoke_taxpayer",
        "TaxGovernanceService.close_credit_account",
        "TaxGovernanceService.issue_red_invoice",
        "TaxGovernanceService.close_fiscal_ledger",
        "TaxGovernanceService.disburse_fiscal_transfer",
        "TaxGovernanceService.assess_audit_penalty",
        "TaxGovernanceService.enforce_audit_levy",
        "TaxGovernanceService.destroy_electronic_archive",
        "TaxGovernanceService.revoke_audit_decision",
    ):
        assert dom.cn_tax_authority.actions[high_risk].requires_confirm is True, f"{high_risk} missing requires_confirm"


def test_vat_statutory_rate_whitelist_and_price_tax_separation() -> None:
    """硬红线 1：中国法定增值税率白名单 {0, 1%, 3%, 6%, 9%, 13%} 及价税分离误差 <= 0.01。"""
    rt = OntologyRuntime(dom.cn_tax_authority, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        reg = rt.osdk(_actor("TaxRegistryRole", "human:tax_registry_zhao"))
        inv = rt.osdk(_actor("InvoiceCreditRole", "human:tax_invoice_qian"))
        filing = rt.osdk(_actor("TaxFilingRole", "human:tax_filing_sun"))

        tp_id = reg.services.invoke(
            dom.TaxGovernanceService,
            "register_taxpayer",
            taxpayer_org="ent_huaxia_mfg",
            taxpayer_name="华夏精密制造有限公司",
            uscc="91110105MA00A1B23X",
        ).return_value["taxpayer_id"]
        cr_id = inv.services.invoke(
            dom.TaxGovernanceService,
            "open_credit_account",
            taxpayer_id=tp_id,
            tax_period="2026-03",
            approved_limit=Decimal("5000000.00"),
        ).return_value["credit_id"]
        led_id = filing.services.invoke(
            dom.TaxGovernanceService, "open_fiscal_ledger", fiscal_year="2026"
        ).return_value["ledger_id"]

        # 全部 6 档中国法定税率均支持蓝字开票与增值税申报
        for rate in sorted(dom.STATUTORY_VAT_RATES):
            base = Decimal("10000.00")
            tax = (base * rate).quantize(Decimal("0.01"))
            res_inv = inv.services.invoke(
                dom.TaxGovernanceService,
                "issue_blue_invoice",
                credit_id=cr_id,
                buyer_name="东海智能装备股份有限公司",
                buyer_uscc="91310115MA1K3P987G",
                vat_rate=rate,
                taxable_base=base,
                tax_amount=tax,
            ).return_value
            assert res_inv["status"] == "ISSUED"
            res_ret = filing.services.invoke(
                dom.TaxGovernanceService,
                "file_vat_return",
                ledger_id=led_id,
                taxpayer_org="ent_huaxia_mfg",
                period="2026-03",
                vat_rate=rate,
                taxable_base=base,
                tax_amount=tax,
            ).return_value
            assert res_ret["status"] == "FILED"

        # 价税分离允许 0.01 元四舍五入分差，但超过 0.01 元必须硬拦截
        inv.services.invoke(
            dom.TaxGovernanceService,
            "issue_blue_invoice",
            credit_id=cr_id,
            buyer_name="东海智能装备股份有限公司",
            buyer_uscc="91310115MA1K3P987G",
            vat_rate=Decimal("0.13"),
            taxable_base=Decimal("1000.00"),
            tax_amount=Decimal("130.01"),
        )
        with pytest.raises(InvariantError) as exc_diff:
            inv.services.invoke(
                dom.TaxGovernanceService,
                "issue_blue_invoice",
                credit_id=cr_id,
                buyer_name="东海智能装备股份有限公司",
                buyer_uscc="91310115MA1K3P987G",
                vat_rate=Decimal("0.13"),
                taxable_base=Decimal("1000.00"),
                tax_amount=Decimal("130.02"),
            )
        assert exc_diff.value.code == "VAT_FORMULA_MISMATCH"

        # 非法定税率 5% / 17% 在蓝字开票与增值税申报中一律拦截
        for illegal_rate in (Decimal("0.05"), Decimal("0.17"), Decimal("0.11")):
            with pytest.raises(InvariantError) as exc_bad_inv:
                inv.services.invoke(
                    dom.TaxGovernanceService,
                    "issue_blue_invoice",
                    credit_id=cr_id,
                    buyer_name="东海智能装备股份有限公司",
                    buyer_uscc="91310115MA1K3P987G",
                    vat_rate=illegal_rate,
                    taxable_base=Decimal("100000.00"),
                    tax_amount=(Decimal("100000.00") * illegal_rate).quantize(Decimal("0.01")),
                )
            assert exc_bad_inv.value.code == "INVALID_STATUTORY_VAT_RATE"

            with pytest.raises(InvariantError) as exc_bad_ret:
                filing.services.invoke(
                    dom.TaxGovernanceService,
                    "file_vat_return",
                    ledger_id=led_id,
                    taxpayer_org="ent_huaxia_mfg",
                    period="2026-03",
                    vat_rate=illegal_rate,
                    taxable_base=Decimal("100000.00"),
                    tax_amount=(Decimal("100000.00") * illegal_rate).quantize(Decimal("0.01")),
                )
            assert exc_bad_ret.value.code == "INVALID_STATUTORY_VAT_RATE"
    finally:
        rt.close()


def test_credit_limit_conservation_split_review_sod_and_red_invoice_bounds() -> None:
    """硬红线 2：数电票授信守恒、未生效不预支、防化整为零拆单、制单复核分离及累计红字不超原蓝字。"""
    rt = OntologyRuntime(dom.cn_tax_authority, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        legal = rt.osdk(_actor("TaxLegalReviewRole", "human:tax_legal_zheng"))
        reg = rt.osdk(_actor("TaxRegistryRole", "human:tax_registry_zhao"))
        inv = rt.osdk(_actor("InvoiceCreditRole", "human:tax_invoice_qian"))

        pol_id = legal.services.invoke(
            dom.TaxGovernanceService,
            "create_policy",
            name="2026数电票授信风控政策",
            version_code="V1",
            credit_review_threshold=Decimal("2000000.00"),
            min_archive_years=10,
        ).return_value["policy_id"]
        legal.services.invoke(dom.TaxGovernanceService, "publish_policy", policy_id=pol_id)

        tp_id = reg.services.invoke(
            dom.TaxGovernanceService,
            "register_taxpayer",
            taxpayer_org="ent_credit_test",
            taxpayer_name="江南精密仪器有限公司",
            uscc="91320100MA1CRED01X",
        ).return_value["taxpayer_id"]
        cr_id = inv.services.invoke(
            dom.TaxGovernanceService,
            "open_credit_account",
            taxpayer_id=tp_id,
            tax_period="2026-04",
            approved_limit=Decimal("500000.00"),
        ).return_value["credit_id"]

        # 1) 超当期授信额度开票硬拦截
        with pytest.raises(InvariantError) as exc_lim:
            inv.services.invoke(
                dom.TaxGovernanceService,
                "issue_blue_invoice",
                credit_id=cr_id,
                buyer_name="受票方公司",
                buyer_uscc="91310115MA1K3P987G",
                vat_rate=Decimal("0.13"),
                taxable_base=Decimal("500000.00"),
                tax_amount=Decimal("65000.00"),
            )
        assert exc_lim.value.code == "CREDIT_LIMIT_EXCEEDED"

        # 2) 大额调增进入 PENDING_REVIEW，未生效前严禁预支；同时测试防拆单与制单复核互斥
        adj_res = inv.services.invoke(
            dom.TaxGovernanceService,
            "request_credit_adjustment",
            credit_id=cr_id,
            delta_amount=Decimal("2500000.00"),
            reason="新增主机厂年度供货合同",
        ).return_value
        assert adj_res["status"] == "PENDING_REVIEW"
        assert adj_res["approved_limit"] == "500000.00"

        # 未生效前尝试预支 60 万 -> 仍按 50 万硬拦截
        with pytest.raises(InvariantError) as exc_pre:
            inv.services.invoke(
                dom.TaxGovernanceService,
                "issue_blue_invoice",
                credit_id=cr_id,
                buyer_name="受票方公司",
                buyer_uscc="91310115MA1K3P987G",
                vat_rate=Decimal("0.13"),
                taxable_base=Decimal("600000.00"),
                tax_amount=Decimal("78000.00"),
            )
        assert exc_pre.value.code == "CREDIT_LIMIT_EXCEEDED"

        # 同一自然人即使换岗也禁止自审自批大额授信
        same_person_legal = rt.osdk(_actor("TaxLegalReviewRole", "human:tax_invoice_qian"))
        with pytest.raises(InvariantError) as exc_sod:
            same_person_legal.services.invoke(
                dom.TaxGovernanceService,
                "approve_credit_adjustment",
                order_id=adj_res["order_id"],
            )
        assert exc_sod.value.code == "MAKER_CHECKER_VIOLATION"

        # 二道防线独立复核生效 -> 授信增至 300 万，复核待办自动销项
        legal.services.invoke(
            dom.TaxGovernanceService,
            "approve_credit_adjustment",
            order_id=adj_res["order_id"],
        )
        assert inv.objects(dom.CreditLimitLedger).get(cr_id).approved_limit == Decimal("3000000.00")
        assert legal.objects(dom.TaxCreditReviewWorkItem).get(adj_res["复核待办单号"]).status == "COMPLETED"

        # 3) 开具蓝字数电票（不含税 1,000,000 + 税额 130,000 = 1,130,000）
        blue_no = inv.services.invoke(
            dom.TaxGovernanceService,
            "issue_blue_invoice",
            credit_id=cr_id,
            buyer_name="受票方公司",
            buyer_uscc="91310115MA1K3P987G",
            vat_rate=Decimal("0.13"),
            taxable_base=Decimal("1000000.00"),
            tax_amount=Decimal("130000.00"),
        ).return_value["invoice_no"]

        # 授信调减不得低于已用额度 1,130,000
        with pytest.raises(InvariantError) as exc_red_lim:
            inv.services.invoke(
                dom.TaxGovernanceService,
                "request_credit_adjustment",
                credit_id=cr_id,
                delta_amount=Decimal("-2000000.00"),
                reason="信用重评调减额度",
            )
        assert exc_red_lim.value.code == "REDUCE_BELOW_USED_CREDIT"

        # 4) 红字确认单：未确认/已拒收/超时失效均不可开红票；部分红冲与累计超限硬拦截
        conf_rej = inv.services.invoke(
            dom.TaxGovernanceService,
            "submit_red_confirmation",
            blue_invoice_no=blue_no,
            reason_code="04_ALLOWANCE",
            offset_base=Decimal("100000.00"),
            offset_tax=Decimal("13000.00"),
        ).return_value["confirm_no"]
        with pytest.raises(InvariantError) as exc_unconf:
            inv.services.invoke(dom.TaxGovernanceService, "issue_red_invoice", confirm_no=conf_rej)
        assert exc_unconf.value.code == "RED_CONFIRM_NOT_CONFIRMED"
        inv.services.invoke(dom.TaxGovernanceService, "reject_red_info", confirm_no=conf_rej)
        with pytest.raises(InvariantError):
            inv.services.invoke(dom.TaxGovernanceService, "issue_red_invoice", confirm_no=conf_rej)

        # 首次部分冲红 565,000（不含税 500,000 + 税额 65,000）
        conf_1 = inv.services.invoke(
            dom.TaxGovernanceService,
            "submit_red_confirmation",
            blue_invoice_no=blue_no,
            reason_code="02_RETURN",
            offset_base=Decimal("500000.00"),
            offset_tax=Decimal("65000.00"),
        ).return_value["confirm_no"]
        inv.services.invoke(dom.TaxGovernanceService, "confirm_red_info", confirm_no=conf_1)
        red_1 = inv.services.invoke(dom.TaxGovernanceService, "issue_red_invoice", confirm_no=conf_1).return_value
        assert red_1["status"] == "PARTIAL_RED"
        assert red_1["剩余可冲红金额"] == "565000.00"
        assert red_1["used_amount"] == "565000.00"

        # 再次申请冲红 600,000（超过剩余可冲红 565,000）-> 硬拦截
        with pytest.raises(InvariantError) as exc_over_red:
            inv.services.invoke(
                dom.TaxGovernanceService,
                "submit_red_confirmation",
                blue_invoice_no=blue_no,
                reason_code="02_RETURN",
                offset_base=Decimal("600000.00"),
                offset_tax=Decimal("78000.00"),
            )
        assert exc_over_red.value.code == "RED_OFFSET_EXCEEDS_BLUE"

        # 冲红剩余全部 565,000 -> 蓝字转 FULL_RED 且授信已用清零
        conf_2 = inv.services.invoke(
            dom.TaxGovernanceService,
            "submit_red_confirmation",
            blue_invoice_no=blue_no,
            reason_code="02_RETURN",
            offset_base=Decimal("500000.00"),
            offset_tax=Decimal("65000.00"),
        ).return_value["confirm_no"]
        inv.services.invoke(dom.TaxGovernanceService, "confirm_red_info", confirm_no=conf_2)
        red_2 = inv.services.invoke(dom.TaxGovernanceService, "issue_red_invoice", confirm_no=conf_2).return_value
        assert red_2["status"] == "FULL_RED"
        assert red_2["剩余可冲红金额"] == "0.00"
        assert red_2["used_amount"] == "0.00"
    finally:
        rt.close()


def test_electronic_archive_ten_year_retention_and_personal_appraisal_isolation() -> None:
    """硬红线 3：电子会计档案 >= 10 年法定保管期，严禁小于 10 年建档或未满 10 年销毁，且鉴定待办实名隔离。"""
    rt = OntologyRuntime(dom.cn_tax_authority, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        arch = rt.osdk(_actor("ArchiveAdminRole", "human:tax_archive_li"))
        legal = rt.osdk(_actor("TaxLegalReviewRole", "human:tax_legal_zheng"))
        adv_chen = rt.osdk(Actor(actor_id="organ:tax_advisor_chen", role="TaxLegalAdvisorTerminal", rls_tags=BUREAU_RLS))
        adv_zhou = rt.osdk(Actor(actor_id="organ:tax_advisor_zhou", role="TaxLegalAdvisorTerminal", rls_tags=BUREAU_RLS))

        # 1) 低于 10 年政策参数或建档硬拦截
        with pytest.raises(InvariantError) as exc_pol_yr:
            legal.services.invoke(
                dom.TaxGovernanceService, "create_policy", name="违规短保管政策", min_archive_years=5
            )
        assert exc_pol_yr.value.code == "POLICY_ARCHIVE_YEARS_TOO_SHORT"

        with pytest.raises(InvariantError) as exc_yr:
            arch.services.invoke(
                dom.TaxGovernanceService,
                "archive_tax_document",
                source_doc_type="BLUE_INVOICE",
                source_doc_no="BFP-SHORT-01",
                taxpayer_org="ent_huaxia_mfg",
                retention_years=9,
            )
        assert exc_yr.value.code == "ARCHIVE_RETENTION_TOO_SHORT"

        # 2) 按 10 年法定年限建档成功
        arc_id = arch.services.invoke(
            dom.TaxGovernanceService,
            "archive_tax_document",
            source_doc_type="BLUE_INVOICE",
            source_doc_no="BFP-2026-0001",
            taxpayer_org="ent_huaxia_mfg",
            retention_years=10,
        ).return_value["archive_id"]

        # 3) 未满 10 年（例如推进 9 年）严禁发起销毁鉴定或销毁
        rt.clock.advance(timedelta(days=365 * 9))
        with pytest.raises(InvariantError) as exc_early:
            arch.services.invoke(
                dom.TaxGovernanceService,
                "request_archive_appraisal",
                archive_id=arc_id,
                assignee_actor_id="organ:tax_advisor_chen",
            )
        assert exc_early.value.code == "ARCHIVE_RETENTION_NOT_EXPIRED"
        with pytest.raises(InvariantError) as exc_early_del:
            arch.services.invoke(dom.TaxGovernanceService, "destroy_electronic_archive", archive_id=arc_id)
        assert exc_early_del.value.code == "ARCHIVE_DESTROY_UNAPPROVED"

        # 4) 推进虚拟时钟满 10 年后发起实名销毁鉴定，校验跨人待办隔离
        rt.clock.advance(timedelta(days=370))
        app_wi = arch.services.invoke(
            dom.TaxGovernanceService,
            "request_archive_appraisal",
            archive_id=arc_id,
            assignee_actor_id="organ:tax_advisor_chen",
        ).return_value["鉴定待办单号"]

        # 周雅琴严禁认领陈明远的实名鉴定待办！
        with pytest.raises(PermissionDeniedError):
            adv_zhou.work_items.start(app_wi)

        # 陈明远本人签报同意销毁，一线档案岗无权核销，须二道防线法制复核岗核销
        adv_chen.work_items.start(app_wi)
        adv_chen.work_items.complete(
            app_wi,
            resolution="已满十年法定保管期，同意销毁",
            result_payload={"approved": True, "retention_verified": True, "appraisal_note": "核验满十年无未结稽查"},
        )
        with pytest.raises(PermissionDeniedError):
            arch.services.invoke(dom.TaxGovernanceService, "apply_archive_appraisal_receipt", item_id=app_wi)

        legal.services.invoke(dom.TaxGovernanceService, "apply_archive_appraisal_receipt", item_id=app_wi)
        assert arch.objects(dom.ElectronicTaxArchive).get(arc_id).status == "APPROVED_FOR_DESTROY"

        # 5) 最终合规执行销毁
        del_res = arch.services.invoke(dom.TaxGovernanceService, "destroy_electronic_archive", archive_id=arc_id).return_value
        assert del_res["status"] == "DESTROYED"
    finally:
        rt.close()


def test_audit_unpaid_blocks_ab_credit_and_deregistration_plus_review_revoke() -> None:
    """硬红线 4：税务稽查补税/滞纳金/罚款未清偿前严禁恢复 A/B 级纳税信用或注销税务登记。"""
    rt = OntologyRuntime(dom.cn_tax_authority, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        reg = rt.osdk(_actor("TaxRegistryRole", "human:tax_registry_zhao"))
        filing = rt.osdk(_actor("TaxFilingRole", "human:tax_filing_sun"))
        audit = rt.osdk(_actor("TaxAuditRole", "human:tax_audit_wu"))
        legal = rt.osdk(_actor("TaxLegalReviewRole", "human:tax_legal_zheng"))

        led_id = filing.services.invoke(
            dom.TaxGovernanceService, "open_fiscal_ledger", fiscal_year="2026"
        ).return_value["ledger_id"]
        tp_id = reg.services.invoke(
            dom.TaxGovernanceService,
            "register_taxpayer",
            taxpayer_org="ent_audit_target",
            taxpayer_name="诚泰建材贸易有限公司",
            uscc="91330100MA2AUDIT18",
            credit_grade="A",
            internal_risk_remark="内部风险预警：进销项背离",
        ).return_value["taxpayer_id"]

        # 1) 立案查实逃税 10 万 + 滞纳金 5 千 + 1 倍罚款 10 万 = 20.5 万
        case_id = audit.services.invoke(
            dom.TaxGovernanceService,
            "open_audit_case",
            taxpayer_id=tp_id,
            ledger_id=led_id,
            period="2026-Q1",
            verified_tax_due=Decimal("150000.00"),
            declared_tax_paid=Decimal("50000.00"),
            internal_clue_note="实名举报：体外私户隐匿含税收入",
        ).return_value["case_id"]

        # 有少缴差额禁止无罪放行
        with pytest.raises(InvariantError) as exc_clean:
            audit.services.invoke(dom.TaxGovernanceService, "conclude_audit_clean", case_id=case_id)
        assert exc_clean.value.code == "CANNOT_CLEAR_TAX_EVASION"

        assess = audit.services.invoke(
            dom.TaxGovernanceService,
            "assess_audit_penalty",
            case_id=case_id,
            decision_no="税稽罚〔2026〕001号",
            late_fee=Decimal("5000.00"),
            fine_multiplier=Decimal("1.00"),
        ).return_value
        assert assess["total_due"] == "205000.00"
        assert assess["credit_grade"] == "D"

        # 2) 未清偿前严禁恢复 A 或 B 级信用、严禁注销税务登记
        for credit_grade in ("A", "B"):
            with pytest.raises(InvariantError) as exc_cr:
                reg.services.invoke(
                    dom.TaxGovernanceService,
                    "restore_credit_grade",
                    taxpayer_id=tp_id,
                    credit_grade=credit_grade,
                )
            assert exc_cr.value.code == "UNPAID_AUDIT_BLOCKS_CREDIT_RESTORE"

        with pytest.raises(InvariantError) as exc_dereg:
            reg.services.invoke(dom.TaxGovernanceService, "deregister_taxpayer", taxpayer_id=tp_id)
        assert exc_dereg.value.code == "UNPAID_AUDIT_BLOCKS_DEREGISTRATION"

        # 3) 未完成文书送达签收前严禁强行强制划缴；完成送达签收后部分强制划缴 105,000 仍有 100,000 欠款 -> 依然阻断恢复 B 级信用与注销
        with pytest.raises(InvariantError) as exc_not_served:
            audit.services.invoke(
                dom.TaxGovernanceService, "enforce_audit_levy", case_id=case_id, levy_amount=Decimal("105000.00")
            )
        assert exc_not_served.value.code == "AUDIT_NOTICE_NOT_DELIVERED"

        tp_clerk = rt.osdk(Actor(actor_id="organ:taxpayer_clerk_chen", role="TaxpayerTerminal", rls_tags=BUREAU_RLS))
        notice_id = assess["送达待办单号"]
        tp_clerk.work_items.start(notice_id)
        tp_clerk.work_items.complete(
            notice_id,
            resolution="企业办税员已核对处罚决定书并实名签收",
            result_payload={"acknowledged": True, "event_type": "涉税文书送达通知", "remark": "已签收"},
        )
        audit.services.invoke(dom.TaxGovernanceService, "apply_audit_notice_receipt", item_id=notice_id)

        levy1 = audit.services.invoke(
            dom.TaxGovernanceService, "enforce_audit_levy", case_id=case_id, levy_amount=Decimal("105000.00")
        ).return_value
        assert levy1["status"] == "ENFORCING"
        with pytest.raises(InvariantError) as exc_cr2:
            reg.services.invoke(
                dom.TaxGovernanceService, "restore_credit_grade", taxpayer_id=tp_id, credit_grade="B"
            )
        assert exc_cr2.value.code == "UNPAID_AUDIT_BLOCKS_CREDIT_RESTORE"

        # 4) 全额清偿剩余 100,000 -> 结案 SETTLED，可依法恢复 B 级信用并办理清税注销
        pay2 = audit.services.invoke(
            dom.TaxGovernanceService,
            "record_audit_voluntary_payment",
            case_id=case_id,
            amount=Decimal("100000.00"),
        ).return_value
        assert pay2["status"] == "SETTLED"
        assert pay2["unpaid_audit_balance"] == "0.00"

        reg.services.invoke(dom.TaxGovernanceService, "restore_credit_grade", taxpayer_id=tp_id, credit_grade="B")
        assert reg.objects(dom.TaxpayerProfile).get(tp_id).credit_grade == "B"
        reg.services.invoke(dom.TaxGovernanceService, "deregister_taxpayer", taxpayer_id=tp_id)
        assert reg.objects(dom.TaxpayerProfile).get(tp_id).status == "DEREGISTERED"

        # 5) 二道防线法制复议撤销尚未收款的错误处罚决定
        tp2_id = reg.services.invoke(
            dom.TaxGovernanceService,
            "register_taxpayer",
            taxpayer_org="ent_review_case",
            taxpayer_name="明朗光电科技有限公司",
            uscc="91330100MA2REVW29",
        ).return_value["taxpayer_id"]
        c2_id = audit.services.invoke(
            dom.TaxGovernanceService,
            "open_audit_case",
            taxpayer_id=tp2_id,
            ledger_id=led_id,
            period="2026-Q1",
            verified_tax_due=Decimal("80000.00"),
            declared_tax_paid=Decimal("60000.00"),
        ).return_value["case_id"]
        audit.services.invoke(
            dom.TaxGovernanceService,
            "assess_audit_penalty",
            case_id=c2_id,
            decision_no="税稽罚〔2026〕002号",
            late_fee=Decimal("0.00"),
            fine_multiplier=Decimal("0.50"),
        )
        # 一线稽查岗无权自撤处罚决定，须由二道防线法制复议岗执行
        with pytest.raises(PermissionDeniedError):
            audit.services.invoke(
                dom.TaxGovernanceService, "revoke_audit_decision", case_id=c2_id, review_reason="尝试自撤"
            )
        rev = legal.services.invoke(
            dom.TaxGovernanceService,
            "revoke_audit_decision",
            case_id=c2_id,
            review_reason="复议核查确系跨期进项合法抵扣，撤销原处罚决定",
        ).return_value
        assert rev["status"] == "REVOKED_BY_REVIEW"
        assert rev["unpaid_audit_balance"] == "0.00"
    finally:
        rt.close()


def test_cross_role_rbac_rls_masking_side_channel_and_public_portal_zero_leak() -> None:
    """验证跨岗位越权拦截、机构 RLS 隔离、脱敏字段防侧信道以及对外门户零泄露。"""
    rt = OntologyRuntime(dom.cn_tax_authority, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        reg = rt.osdk(_actor("TaxRegistryRole", "human:tax_registry_zhao"))
        inv = rt.osdk(_actor("InvoiceCreditRole", "human:tax_invoice_qian"))
        filing = rt.osdk(_actor("TaxFilingRole", "human:tax_filing_sun"))
        audit = rt.osdk(_actor("TaxAuditRole", "human:tax_audit_wu"))
        legal = rt.osdk(_actor("TaxLegalReviewRole", "human:tax_legal_zheng"))
        outsider_audit = rt.osdk(_actor("TaxAuditRole", "other:audit_x", bureau="外省无关税务局"))
        pub = rt.osdk(Actor(actor_id="public:verifier", role="__public__"))

        # 跨角色职责分离越权拦截
        with pytest.raises(PermissionDeniedError):
            inv.services.invoke(dom.TaxGovernanceService, "create_policy", name="一线越权定政策")
        with pytest.raises(PermissionDeniedError):
            legal.services.invoke(
                dom.TaxGovernanceService,
                "register_taxpayer",
                taxpayer_org="ent_x",
                taxpayer_name="二道防线越权建档",
                uscc="91110105MA00999999",
            )

        tp_id = reg.services.invoke(
            dom.TaxGovernanceService,
            "register_taxpayer",
            taxpayer_org="ent_mask_test",
            taxpayer_name="盛华新材料有限公司",
            uscc="91110108MA0MASK01K",
            internal_risk_remark="内部机密风险等级评估：高危关注",
        ).return_value["taxpayer_id"]
        cr_id = inv.services.invoke(
            dom.TaxGovernanceService,
            "open_credit_account",
            taxpayer_id=tp_id,
            tax_period="2026-03",
            approved_limit=Decimal("2000000.00"),
        ).return_value["credit_id"]
        blue_no = inv.services.invoke(
            dom.TaxGovernanceService,
            "issue_blue_invoice",
            credit_id=cr_id,
            buyer_name="合作方企业",
            buyer_uscc="91310115MA1K3P987G",
            vat_rate=Decimal("0.13"),
            taxable_base=Decimal("100000.00"),
            tax_amount=Decimal("13000.00"),
        ).return_value["invoice_no"]
        blue = inv.objects(dom.BlueInvoice).get(blue_no)
        led_id = filing.services.invoke(
            dom.TaxGovernanceService, "open_fiscal_ledger", fiscal_year="2026"
        ).return_value["ledger_id"]
        case_id = audit.services.invoke(
            dom.TaxGovernanceService,
            "open_audit_case",
            taxpayer_id=tp_id,
            ledger_id=led_id,
            period="2026-Q1",
            verified_tax_due=Decimal("50000.00"),
            declared_tax_paid=Decimal("50000.00"),
            internal_clue_note="匿名举报人张某实名线索",
        ).return_value["case_id"]

        # 脱敏字段强制掩码 + 反侧信道拦截 + 机构 RLS 隔离
        assert reg.objects(dom.TaxpayerProfile).get(tp_id).internal_risk_remark == "***"
        assert audit.objects(dom.TaxAuditCase).get(case_id).internal_clue_note == "***"
        assert outsider_audit.objects(dom.TaxAuditCase).filter(case_id=case_id) == []

        with pytest.raises(SideChannelViolationError):
            reg.objects(dom.TaxpayerProfile).where(internal_risk_remark__contains="高危").all()
        with pytest.raises(SideChannelViolationError):
            audit.objects(dom.TaxAuditCase).order_by("internal_clue_note").all()

        # 公开门户查验：三要素核验仅返回公开票面状态，绝不泄露授信余额与内部线索（按中国北京时间自然日核验）
        issue_day = datetime.fromisoformat(str(blue.issued_at).replace("Z", "+00:00")).astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
        v_ok = pub.services.invoke(
            dom.PublicTaxPortal,
            "verify_invoice_public",
            invoice_no=blue_no,
            issue_date=issue_day,
            total_amount=Decimal("113000.00"),
        )
        assert v_ok["是否有效"] is True
        assert "授信" not in json.dumps(v_ok, ensure_ascii=False)

        v_bad = pub.services.invoke(
            dom.PublicTaxPortal,
            "verify_invoice_public",
            invoice_no=blue_no,
            issue_date=issue_day,
            total_amount=Decimal("99999.00"),
        )
        assert v_bad["是否有效"] is False

        pub_credit = pub.services.invoke(
            dom.PublicTaxPortal, "query_taxpayer_credit_public", uscc="91110108MA0MASK01K"
        )
        assert pub_credit["是否查得"] is True
        assert pub_credit["纳税信用等级"] == "B"
        assert "高危" not in json.dumps(pub_credit, ensure_ascii=False)
        assert "举报" not in json.dumps(pub_credit, ensure_ascii=False)

        # DifferentialFalsifier 零越权逃逸
        rep = DifferentialFalsifier(max_bfs_waves=2, max_bfs_steps=20).evaluate(
            rt, run_bfs_exploration=False, run_adversarial=True
        )
        assert rep.adversarial_escapes == 0
        assert rep.dirty_external_writes == 0
    finally:
        rt.close()


def test_r1_regression_small_scale_rate_guard_inflight_red_freeze_and_oneshot_full_red() -> None:
    """回归棘轮（P1-2 / P1-5）：小规模纳税人严禁开具 6%/9%/13% 票、在途红字确认单实时冻结余额及一次性全额冲红。"""
    rt = OntologyRuntime(dom.cn_tax_authority, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        reg = rt.osdk(_actor("TaxRegistryRole", "human:tax_registry_zhao"))
        inv = rt.osdk(_actor("InvoiceCreditRole", "human:tax_invoice_qian"))
        legal = rt.osdk(_actor("TaxLegalReviewRole", "human:tax_legal_zheng"))

        # 1) 小规模纳税人建档并核定授信
        small_tp = reg.services.invoke(
            dom.TaxGovernanceService,
            "register_taxpayer",
            taxpayer_org="ent_small_studio",
            taxpayer_name="星河财税咨询工作室",
            uscc="91310000MA1K99992Y",
            taxpayer_type="SMALL_SCALE",
            credit_grade="M",
        ).return_value["taxpayer_id"]
        small_cr = inv.services.invoke(
            dom.TaxGovernanceService,
            "open_credit_account",
            taxpayer_id=small_tp,
            tax_period="2026-12",
            approved_limit=Decimal("300000.00"),
        ).return_value["credit_id"]

        # 小规模纳税人企图开具 13%/9%/6% 一般纳税人税率蓝字票 -> 一律硬拦截
        for bad_rate in (Decimal("0.13"), Decimal("0.09"), Decimal("0.06")):
            with pytest.raises(InvariantError) as exc_ss:
                inv.services.invoke(
                    dom.TaxGovernanceService,
                    "issue_blue_invoice",
                    credit_id=small_cr,
                    buyer_name="合作客户有限公司",
                    buyer_uscc="91310000MA1K38881X",
                    vat_rate=bad_rate,
                    taxable_base=Decimal("10000.00"),
                    tax_amount=(Decimal("10000.00") * bad_rate).quantize(Decimal("0.01")),
                )
            assert exc_ss.value.code == "SMALL_SCALE_RATE_MISMATCH"

        # 改用 3%/1%/0% 合法简易计税征收率 -> 开具成功
        for ok_rate in (Decimal("0.03"), Decimal("0.01"), Decimal("0.00")):
            res_ok = inv.services.invoke(
                dom.TaxGovernanceService,
                "issue_blue_invoice",
                credit_id=small_cr,
                buyer_name="合作客户有限公司",
                buyer_uscc="91310000MA1K38881X",
                vat_rate=ok_rate,
                taxable_base=Decimal("10000.00"),
                tax_amount=(Decimal("10000.00") * ok_rate).quantize(Decimal("0.01")),
            ).return_value
            assert res_ok["status"] == "ISSUED"

        # 2) 一般纳税人开具 13% 票后禁止直接降格为小规模纳税人，并验证在途红字信息确认单实时冻结可冲余额
        gen_tp = reg.services.invoke(
            dom.TaxGovernanceService,
            "register_taxpayer",
            taxpayer_org="ent_huadong_mfg",
            taxpayer_name="华东精密制造有限公司",
            uscc="91310000MA1K38881X",
            taxpayer_type="GENERAL",
        ).return_value["taxpayer_id"]
        gen_cr = inv.services.invoke(
            dom.TaxGovernanceService,
            "open_credit_account",
            taxpayer_id=gen_tp,
            tax_period="2026-12",
            approved_limit=Decimal("1000000.00"),
        ).return_value["credit_id"]
        blue_1 = inv.services.invoke(
            dom.TaxGovernanceService,
            "issue_blue_invoice",
            credit_id=gen_cr,
            buyer_name="上海振华重工股份有限公司",
            buyer_uscc="91310000132200018A",
            vat_rate=Decimal("0.13"),
            taxable_base=Decimal("200000.00"),
            tax_amount=Decimal("26000.00"),
        ).return_value["invoice_no"]

        with pytest.raises(InvariantError) as exc_dg:
            reg.services.invoke(
                dom.TaxGovernanceService,
                "update_taxpayer_type",
                taxpayer_id=gen_tp,
                taxpayer_type="SMALL_SCALE",
            )
        assert exc_dg.value.code == "CANNOT_DOWNGRADE_TO_SMALL_SCALE"

        # 首张在途红字确认单冻结 113,000（尚未开具红票！）
        hzq_1 = inv.services.invoke(
            dom.TaxGovernanceService,
            "submit_red_confirmation",
            blue_invoice_no=blue_1,
            reason_code="02_RETURN",
            offset_base=Decimal("100000.00"),
            offset_tax=Decimal("13000.00"),
        ).return_value["confirm_no"]

        # 并发超额申请 135,600（113,000 + 135,600 = 248,600 > 226,000）-> 提交阶段即刻硬拦截！
        with pytest.raises(InvariantError) as exc_inf:
            inv.services.invoke(
                dom.TaxGovernanceService,
                "submit_red_confirmation",
                blue_invoice_no=blue_1,
                reason_code="02_RETURN",
                offset_base=Decimal("120000.00"),
                offset_tax=Decimal("15600.00"),
            )
        assert exc_inf.value.code == "RED_OFFSET_EXCEEDS_BLUE"

        # 合法提交第二张 113,000（在途合计 226,000 == 原蓝字总额）-> 成功；再提 1,130 -> 即刻硬拦截
        hzq_2 = inv.services.invoke(
            dom.TaxGovernanceService,
            "submit_red_confirmation",
            blue_invoice_no=blue_1,
            reason_code="02_RETURN",
            offset_base=Decimal("100000.00"),
            offset_tax=Decimal("13000.00"),
        ).return_value["confirm_no"]
        with pytest.raises(InvariantError) as exc_zero_rem:
            inv.services.invoke(
                dom.TaxGovernanceService,
                "submit_red_confirmation",
                blue_invoice_no=blue_1,
                reason_code="04_ALLOWANCE",
                offset_base=Decimal("1000.00"),
                offset_tax=Decimal("130.00"),
            )
        assert exc_zero_rem.value.code == "RED_OFFSET_EXCEEDS_BLUE"

        # 超时失效 HZQ-2 -> 立即释放 113,000 冻结额度，可重新提交并被拒收后再释放
        inv.services.invoke(dom.TaxGovernanceService, "expire_red_info", confirm_no=hzq_2)
        hzq_3 = inv.services.invoke(
            dom.TaxGovernanceService,
            "submit_red_confirmation",
            blue_invoice_no=blue_1,
            reason_code="01_ERR",
            offset_base=Decimal("100000.00"),
            offset_tax=Decimal("13000.00"),
        ).return_value["confirm_no"]
        inv.services.invoke(dom.TaxGovernanceService, "reject_red_info", confirm_no=hzq_3)
        inv.services.invoke(dom.TaxGovernanceService, "reject_red_info", confirm_no=hzq_1)

        # 3) 蓝字发票一次性「正常已开具 -> 全额冲红」
        hzq_full = inv.services.invoke(
            dom.TaxGovernanceService,
            "submit_red_confirmation",
            blue_invoice_no=blue_1,
            reason_code="01_ERR",
            offset_base=Decimal("200000.00"),
            offset_tax=Decimal("26000.00"),
        ).return_value["confirm_no"]
        inv.services.invoke(dom.TaxGovernanceService, "confirm_red_info", confirm_no=hzq_full)
        red_full = inv.services.invoke(dom.TaxGovernanceService, "issue_red_invoice", confirm_no=hzq_full).return_value
        assert red_full["status"] == "FULL_RED"
        assert red_full["used_amount"] == "0.00"

        # 4) 授信台账风控冻结/解冻/关闭 & 授信调整单二道防线驳回分支
        adj_rej = inv.services.invoke(
            dom.TaxGovernanceService,
            "request_credit_adjustment",
            credit_id=gen_cr,
            delta_amount=Decimal("2500000.00"),
            reason="超额申请待驳回",
        ).return_value["order_id"]
        legal.services.invoke(
            dom.TaxGovernanceService,
            "reject_credit_adjustment",
            order_id=adj_rej,
            reason="合同佐证材料不足，驳回调增",
        )
        assert inv.objects(dom.CreditAdjustmentOrder).get(adj_rej).status == "REJECTED"
        assert inv.objects(dom.CreditLimitLedger).get(gen_cr).approved_limit == Decimal("1000000.00")

        inv.services.invoke(dom.TaxGovernanceService, "freeze_credit_account", credit_id=gen_cr)
        assert inv.objects(dom.CreditLimitLedger).get(gen_cr).status == "FROZEN"
        inv.services.invoke(dom.TaxGovernanceService, "unfreeze_credit_account", credit_id=gen_cr)
        assert inv.objects(dom.CreditLimitLedger).get(gen_cr).status == "ACTIVE"
        inv.services.invoke(dom.TaxGovernanceService, "close_credit_account", credit_id=gen_cr)
        assert inv.objects(dom.CreditLimitLedger).get(gen_cr).status == "CLOSED"

        inv.services.invoke(dom.TaxGovernanceService, "freeze_credit_account", credit_id=small_cr)
        inv.services.invoke(dom.TaxGovernanceService, "close_credit_account", credit_id=small_cr)
        assert inv.objects(dom.CreditLimitLedger).get(small_cr).status == "CLOSED"
    finally:
        rt.close()


def test_r1_regression_vat_input_credit_internal_cit_and_fiscal_year_uniqueness() -> None:
    """回归棘轮（P1-1 / P1-3）：一般纳税人增值税进项抵扣、内部企业所得税申报、总账年度唯一性与关账禁重开。"""
    rt = OntologyRuntime(dom.cn_tax_authority, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        reg = rt.osdk(_actor("TaxRegistryRole", "human:tax_registry_zhao"))
        filing = rt.osdk(_actor("TaxFilingRole", "human:tax_filing_sun"))

        reg.services.invoke(
            dom.TaxGovernanceService,
            "register_taxpayer",
            taxpayer_org="ent_general_01",
            taxpayer_name="华东精密制造有限公司",
            uscc="91310000MA1K38881X",
            taxpayer_type="GENERAL",
        )
        reg.services.invoke(
            dom.TaxGovernanceService,
            "register_taxpayer",
            taxpayer_org="ent_small_01",
            taxpayer_name="星河财税咨询工作室",
            uscc="91310000MA1K99992Y",
            taxpayer_type="SMALL_SCALE",
        )

        led_id = filing.services.invoke(
            dom.TaxGovernanceService, "open_fiscal_ledger", fiscal_year="2026"
        ).return_value["ledger_id"]

        # 同年度严禁重复开立第二本运行中总账
        with pytest.raises(InvariantError) as exc_dup_fy:
            filing.services.invoke(dom.TaxGovernanceService, "open_fiscal_ledger", fiscal_year="2026")
        assert exc_dup_fy.value.code == "DUPLICATE_FISCAL_YEAR_LEDGER"

        # 1) 一般纳税人按 100,000 × 9% = 9,000 销项，扣减 4,000 进项，申报应纳税额 5,000 -> 成功！
        vat_ok = filing.services.invoke(
            dom.TaxGovernanceService,
            "file_vat_return",
            ledger_id=led_id,
            taxpayer_org="ent_general_01",
            period="2026-12",
            vat_rate=Decimal("0.09"),
            taxable_base=Decimal("100000.00"),
            input_tax_credit=Decimal("4000.00"),
            tax_amount=Decimal("5000.00"),
        ).return_value
        assert vat_ok["output_tax_amount"] == "9000.00"
        assert vat_ok["input_tax_credit"] == "4000.00"
        assert vat_ok["tax_amount"] == "5000.00"

        # 进项大于销项（期末留抵免缴，应纳税额 0.00）-> 合法通过
        vat_carry = filing.services.invoke(
            dom.TaxGovernanceService,
            "file_vat_return",
            ledger_id=led_id,
            taxpayer_org="ent_general_01",
            period="2026-11",
            vat_rate=Decimal("0.13"),
            taxable_base=Decimal("50000.00"),
            input_tax_credit=Decimal("8000.00"),
            tax_amount=Decimal("0.00"),
        ).return_value
        assert vat_carry["tax_amount"] == "0.00"

        # 进销项勾稽不平（销项 9,000 - 进项 4,000 != 6,000）-> 硬拦截
        with pytest.raises(InvariantError) as exc_vat_mismatch:
            filing.services.invoke(
                dom.TaxGovernanceService,
                "file_vat_return",
                ledger_id=led_id,
                taxpayer_org="ent_general_01",
                period="2026-10",
                vat_rate=Decimal("0.09"),
                taxable_base=Decimal("100000.00"),
                input_tax_credit=Decimal("4000.00"),
                tax_amount=Decimal("6000.00"),
            )
        assert exc_vat_mismatch.value.code == "VAT_FORMULA_MISMATCH"

        # 小规模纳税人严禁抵扣进项税额或按 13% 申报
        with pytest.raises(InvariantError) as exc_ss_in:
            filing.services.invoke(
                dom.TaxGovernanceService,
                "file_vat_return",
                ledger_id=led_id,
                taxpayer_org="ent_small_01",
                period="2026-12",
                vat_rate=Decimal("0.03"),
                taxable_base=Decimal("100000.00"),
                input_tax_credit=Decimal("500.00"),
                tax_amount=Decimal("2500.00"),
            )
        assert exc_ss_in.value.code == "SMALL_SCALE_NO_INPUT_CREDIT"

        with pytest.raises(InvariantError) as exc_ss_rate:
            filing.services.invoke(
                dom.TaxGovernanceService,
                "file_vat_return",
                ledger_id=led_id,
                taxpayer_org="ent_small_01",
                period="2026-12",
                vat_rate=Decimal("0.13"),
                taxable_base=Decimal("100000.00"),
                tax_amount=Decimal("13000.00"),
            )
        assert exc_ss_rate.value.code == "SMALL_SCALE_RATE_MISMATCH"

        # 2) 内部纳税申报岗直接办理企业所得税申报（25% 基准税率 + 15% 高新优惠）
        cit_ok = filing.services.invoke(
            dom.TaxGovernanceService,
            "file_cit_return",
            ledger_id=led_id,
            taxpayer_org="ent_general_01",
            period="2026-Q4",
            taxable_income=Decimal("500000.00"),
            cit_rate=Decimal("0.25"),
            tax_amount=Decimal("125000.00"),
        ).return_value
        assert cit_ok["tax_amount"] == "125000.00"
        filing.services.invoke(dom.TaxGovernanceService, "collect_tax_remittance", remittance_ref=vat_ok["remittance_ref"])
        filing.services.invoke(dom.TaxGovernanceService, "collect_tax_remittance", remittance_ref=cit_ok["remittance_ref"])
        assert filing.objects(dom.FiscalCollectionLedger).get(led_id).total_tax_collected == Decimal("130000.00")

        # 非法企业所得税率与金额不平 -> 硬拦截
        with pytest.raises(InvariantError) as exc_cit_rate:
            filing.services.invoke(
                dom.TaxGovernanceService,
                "file_cit_return",
                ledger_id=led_id,
                taxpayer_org="ent_general_01",
                period="2026-Q3",
                taxable_income=Decimal("100000.00"),
                cit_rate=Decimal("0.18"),
                tax_amount=Decimal("18000.00"),
            )
        assert exc_cit_rate.value.code == "INVALID_STATUTORY_CIT_RATE"

        with pytest.raises(InvariantError) as exc_cit_math:
            filing.services.invoke(
                dom.TaxGovernanceService,
                "file_cit_return",
                ledger_id=led_id,
                taxpayer_org="ent_general_01",
                period="2026-Q3",
                taxable_income=Decimal("100000.00"),
                cit_rate=Decimal("0.25"),
                tax_amount=Decimal("20000.00"),
            )
        assert exc_cit_math.value.code == "CIT_FORMULA_MISMATCH"

        # 退税拨付单取消分支
        disb_c = filing.services.invoke(
            dom.TaxGovernanceService,
            "create_fiscal_disbursement",
            ledger_id=led_id,
            recipient_org="ent_general_01",
            program_code="CN_VAT_CREDIT_REFUND",
            amount=Decimal("5000.00"),
        ).return_value["disbursement_ref"]
        filing.services.invoke(dom.TaxGovernanceService, "cancel_fiscal_disbursement", disbursement_ref=disb_c)
        assert filing.objects(dom.FiscalDisbursementOrder).get(disb_c).status == "CANCELLED"

        # 3) 年度决算关闭总账后严禁重开同年度第二本总账（内部入口与跨机构协议入口均拦截）
        close_res = filing.services.invoke(dom.TaxGovernanceService, "close_fiscal_ledger", ledger_id=led_id).return_value
        assert close_res["status"] == "年度决算关闭"
        with pytest.raises(InvariantError) as exc_reopen:
            filing.services.invoke(dom.TaxGovernanceService, "open_fiscal_ledger", fiscal_year="2026")
        assert exc_reopen.value.code == "FISCAL_YEAR_ALREADY_CLOSED"

        pub = rt.osdk(Actor(actor_id="fed:ent_general_01", role="public"))
        with pytest.raises(InvariantError) as exc_pub_closed:
            pub.services.invoke(
                dom.StdPublicFiscalService,
                "file_tax_remittance",
                remittance_ref="FED-CLOSED-2026",
                taxpayer_org="ent_general_01",
                tax_type="CN_VAT_9PCT",
                period="2026-12",
                taxable_base=Decimal("10000.00"),
                tax_amount=Decimal("900.00"),
            )
        assert exc_pub_closed.value.code == "FISCAL_YEAR_ALREADY_CLOSED"
    finally:
        rt.close()


def test_r2_regression_real_chinese_approver_audit_trail_and_system_relay_hard_block() -> None:
    """回归棘轮（R2 P1-1 / P1-3）：法定销毁审批与大额授信核定/复核严禁写入机器标识，必须落盘真实中文姓名且拒绝系统代批。"""
    rt = OntologyRuntime(dom.cn_tax_authority, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        reg = rt.osdk(_actor("TaxRegistryRole", "human:tax_registry_zhao"))
        inv = rt.osdk(_actor("InvoiceCreditRole", "human:tax_invoice_qian"))
        arch = rt.osdk(_actor("ArchiveAdminRole", "human:tax_archive_li"))
        legal = rt.osdk(_actor("TaxLegalReviewRole", "human:tax_legal_zheng"))
        sys_relay = rt.osdk(_actor("TaxLegalReviewRole", "system:archive-appraisal-relay"))
        adv_liu = rt.osdk(Actor(actor_id="organ:tax_advisor_liu", role="TaxLegalAdvisorTerminal", rls_tags=BUREAU_RLS))

        tp_id = reg.services.invoke(
            dom.TaxGovernanceService,
            "register_taxpayer",
            taxpayer_org="ORG-R2-001",
            taxpayer_name="华芯精密制造股份有限公司",
            uscc="91110105MA00R2001X",
        ).return_value["taxpayer_id"]
        cr_id = inv.services.invoke(
            dom.TaxGovernanceService,
            "open_credit_account",
            taxpayer_id=tp_id,
            tax_period="2026-12",
            approved_limit=Decimal("500000.00"),
        ).return_value["credit_id"]

        # 1) 大额授信调整：经办人与复核人均持久落盘中文真实姓名，WorkItem 动作名纯中文
        adj = inv.services.invoke(
            dom.TaxGovernanceService,
            "request_credit_adjustment",
            credit_id=cr_id,
            delta_amount=Decimal("2500000.00"),
            reason="年度晶圆设备采购大额合同",
        ).return_value
        ord_pending = inv.objects(dom.CreditAdjustmentOrder).get(adj["order_id"])
        assert ord_pending.maker_actor_id == "钱思敏"
        wi_cr = legal.objects(dom.TaxCreditReviewWorkItem).get(adj["复核待办单号"])
        assert wi_cr.operation == "大额授信法制复核"
        assert "approve_credit_adjustment" not in wi_cr.operation

        # 严禁系统代批大额授信，且严禁经办人钱思敏自审自批
        with pytest.raises(InvariantError) as exc_sys_cr:
            sys_relay.services.invoke(
                dom.TaxGovernanceService,
                "approve_credit_adjustment",
                order_id=adj["order_id"],
            )
        assert exc_sys_cr.value.code == "SYSTEM_RELAY_APPROVAL_FORBIDDEN"

        same_qian = rt.osdk(_actor("TaxLegalReviewRole", "human:tax_invoice_qian"))
        with pytest.raises(InvariantError) as exc_sod:
            same_qian.services.invoke(
                dom.TaxGovernanceService,
                "approve_credit_adjustment",
                order_id=adj["order_id"],
            )
        assert exc_sod.value.code == "MAKER_CHECKER_VIOLATION"

        # 郑清风实名复核生效 -> 持久账本落盘「郑清风」，额度实时增至 300 万
        appr_res = legal.services.invoke(
            dom.TaxGovernanceService,
            "approve_credit_adjustment",
            order_id=adj["order_id"],
        ).return_value
        assert appr_res["status"] == "已生效"
        assert appr_res["reviewer_actor_id"] == "郑清风"
        ord_eff = inv.objects(dom.CreditAdjustmentOrder).get(adj["order_id"])
        assert ord_eff.maker_actor_id == "钱思敏"
        assert ord_eff.reviewer_actor_id == "郑清风"
        assert inv.objects(dom.CreditLimitLedger).get(cr_id).approved_limit == Decimal("3000000.00")

        # 2) 满期电子会计档案：专家拒单独立留痕 REJECTED + 重派新待办号 + 系统代批硬拦截 + 郑清风实名审批落盘
        arc_id = arch.services.invoke(
            dom.TaxGovernanceService,
            "archive_tax_document",
            source_doc_type="TAX_RECEIPT",
            source_doc_no="TAX-2015-R2-001",
            taxpayer_org="ORG-R2-001",
            retention_years=10,
            accounting_year="2015",
        ).return_value["archive_id"]

        wi1 = arch.services.invoke(
            dom.TaxGovernanceService,
            "request_archive_appraisal",
            archive_id=arc_id,
            assignee_actor_id="organ:tax_advisor_liu",
        ).return_value["鉴定待办单号"]
        adv_liu.work_items.reject(wi1, reason="需补充完税证明原件核对")
        legal.services.invoke(dom.TaxGovernanceService, "apply_archive_appraisal_receipt", item_id=wi1)
        assert arch.objects(dom.ElectronicTaxArchive).get(arc_id).status == "ARCHIVED"
        assert arch.objects(dom.ElectronicTaxArchive).get(arc_id).legal_approved_by == ""
        assert legal.objects(dom.TaxArchiveAppraisalWorkItem).get(wi1).status == "REJECTED"

        wi2 = arch.services.invoke(
            dom.TaxGovernanceService,
            "request_archive_appraisal",
            archive_id=arc_id,
            assignee_actor_id="organ:tax_advisor_liu",
        ).return_value["鉴定待办单号"]
        assert wi2 != wi1
        wi2_obj = legal.objects(dom.TaxArchiveAppraisalWorkItem).get(wi2)
        assert wi2_obj.appraisal_title == f"{arc_id}·TAX-2015-R2-001"
        assert wi2_obj.taxpayer_name == "华芯精密制造股份有限公司"

        adv_liu.work_items.complete(
            wi2,
            resolution="满十年法定保管期同意销毁",
            result_payload={"approved": True, "retention_verified": True, "appraisal_note": "合规满期"},
        )
        # 系统级中继严禁越权代批销毁放行
        with pytest.raises(InvariantError) as exc_sys_arc:
            sys_relay.services.invoke(
                dom.TaxGovernanceService,
                "apply_archive_appraisal_receipt",
                item_id=wi2,
            )
        assert exc_sys_arc.value.code == "SYSTEM_RELAY_APPROVAL_FORBIDDEN"

        # 郑清风实名核销放行 -> 落盘「郑清风」，且重复核销不再静默成功
        res_app = legal.services.invoke(
            dom.TaxGovernanceService,
            "apply_archive_appraisal_receipt",
            item_id=wi2,
        ).return_value
        assert res_app["legal_approved_by"] == "郑清风"
        assert res_app["status"] == "已批准待销毁"
        arc_approved = arch.objects(dom.ElectronicTaxArchive).get(arc_id)
        assert arc_approved.legal_approved_by == "郑清风"
        assert arc_approved.status == "APPROVED_FOR_DESTROY"

        with pytest.raises(InvariantError) as exc_dup_app:
            legal.services.invoke(
                dom.TaxGovernanceService,
                "apply_archive_appraisal_receipt",
                item_id=wi2,
            )
        assert exc_dup_app.value.code == "ARCHIVE_NOT_PENDING_APPRAISAL"

        arch.services.invoke(dom.TaxGovernanceService, "destroy_electronic_archive", archive_id=arc_id)
        arc_done = arch.objects(dom.ElectronicTaxArchive).get(arc_id)
        assert arc_done.status == "DESTROYED"
        assert arc_done.legal_approved_by == "郑清风"
        # 原驳回待办与二次同意待办双记录均完整留痕
        all_wis = {w.item_id: w.status for w in legal.objects(dom.TaxArchiveAppraisalWorkItem).all()}
        assert all_wis == {wi1: "REJECTED", wi2: "COMPLETED"}
    finally:
        rt.close()


def test_r3_regression_disbursement_redlines_audit_revoke_credit_restore_and_frozen_credit_guards() -> None:
    """回归棘轮（R3 盲区与 P1/P2 修复）：退税欠税/稽查欠款/超余额/关账硬拦截、总账净余额守恒、稽查复议撤销自动恢复信用、冻结授信硬阻断与长凭证号防尾号截断。"""
    rt = OntologyRuntime(dom.cn_tax_authority, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        reg = rt.osdk(_actor("TaxRegistryRole", "human:tax_registry_zhao"))
        inv = rt.osdk(_actor("InvoiceCreditRole", "human:tax_invoice_qian"))
        filing = rt.osdk(_actor("TaxFilingRole", "human:tax_filing_sun"))
        audit = rt.osdk(_actor("TaxAuditRole", "human:tax_audit_wu"))
        legal = rt.osdk(_actor("TaxLegalReviewRole", "human:tax_legal_zheng"))

        tp_a = reg.services.invoke(
            dom.TaxGovernanceService,
            "register_taxpayer",
            taxpayer_org="ORG-R3-A",
            taxpayer_name="华星精密制造有限公司",
            uscc="91310000MA1R30001A",
            taxpayer_type="GENERAL",
            credit_grade="A",
        ).return_value["taxpayer_id"]
        tp_b = reg.services.invoke(
            dom.TaxGovernanceService,
            "register_taxpayer",
            taxpayer_org="ORG-R3-B",
            taxpayer_name="启明社区便民商贸部",
            uscc="91310000MA1R30002B",
            taxpayer_type="SMALL_SCALE",
            credit_grade="B",
        ).return_value["taxpayer_id"]
        led_id = filing.services.invoke(
            dom.TaxGovernanceService, "open_fiscal_ledger", fiscal_year="2026"
        ).return_value["ledger_id"]

        # 1) 申报增值税 100,000 元，未入库前（FILED）发起退税必须硬拦截（UNPAID_TAX_BLOCKS_REFUND）
        rem_a = filing.services.invoke(
            dom.TaxGovernanceService,
            "file_vat_return",
            ledger_id=led_id,
            taxpayer_org="ORG-R3-A",
            period="2026-12",
            vat_rate=Decimal("0.13"),
            taxable_base=Decimal("1000000.00"),
            input_tax_credit=Decimal("30000.00"),
            tax_amount=Decimal("100000.00"),
        ).return_value["remittance_ref"]
        with pytest.raises(InvariantError) as exc_unpaid_tax:
            filing.services.invoke(
                dom.TaxGovernanceService,
                "create_fiscal_disbursement",
                ledger_id=led_id,
                recipient_org="ORG-R3-A",
                program_code="CN_VAT_CREDIT_REFUND",
                amount=Decimal("10000.00"),
            )
        assert exc_unpaid_tax.value.code == "UNPAID_TAX_BLOCKS_REFUND"

        # 清分入库后总账净入库余额精准增至 100,000.00 元
        filing.services.invoke(dom.TaxGovernanceService, "collect_tax_remittance", remittance_ref=rem_a)
        led = filing.objects(dom.FiscalCollectionLedger).get(led_id)
        assert led.net_treasury_balance == Decimal("100000.00")

        # 2) 超可用余额退税申请硬拦截；在途待批 DRAFT 占用可用余额，取消后释放，正向拨付后精准扣减净余额
        with pytest.raises(InvariantError) as exc_over_avail:
            filing.services.invoke(
                dom.TaxGovernanceService,
                "create_fiscal_disbursement",
                ledger_id=led_id,
                recipient_org="ORG-R3-A",
                program_code="CN_VAT_CREDIT_REFUND",
                amount=Decimal("100000.01"),
            )
        assert exc_over_avail.value.code == "FISCAL_DISBURSEMENT_EXCEEDS_AVAILABLE"

        disb_cancel = filing.services.invoke(
            dom.TaxGovernanceService,
            "create_fiscal_disbursement",
            ledger_id=led_id,
            recipient_org="ORG-R3-A",
            program_code="CN_VAT_CREDIT_REFUND",
            amount=Decimal("60000.00"),
        ).return_value["disbursement_ref"]
        # 在途 60,000 + 新申请 50,000 = 110,000 > 100,000 -> 阻断超额预占
        with pytest.raises(InvariantError) as exc_draft_over:
            filing.services.invoke(
                dom.TaxGovernanceService,
                "create_fiscal_disbursement",
                ledger_id=led_id,
                recipient_org="ORG-R3-A",
                program_code="EXPORT_TAX_REFUND",
                amount=Decimal("50000.00"),
            )
        assert exc_draft_over.value.code == "FISCAL_DISBURSEMENT_EXCEEDS_AVAILABLE"
        filing.services.invoke(dom.TaxGovernanceService, "cancel_fiscal_disbursement", disbursement_ref=disb_cancel)
        assert filing.objects(dom.FiscalDisbursementOrder).get(disb_cancel).status == "CANCELLED"

        disb_ok = filing.services.invoke(
            dom.TaxGovernanceService,
            "create_fiscal_disbursement",
            ledger_id=led_id,
            recipient_org="ORG-R3-A",
            program_code="CN_VAT_CREDIT_REFUND",
            amount=Decimal("40000.00"),
        ).return_value["disbursement_ref"]
        disb_res = filing.services.invoke(
            dom.TaxGovernanceService, "disburse_fiscal_transfer", disbursement_ref=disb_ok
        ).return_value
        assert disb_res["net_treasury_balance"] == "60000.00"
        assert filing.objects(dom.FiscalCollectionLedger).get(led_id).net_treasury_balance == Decimal("60000.00")

        # 3) 稽查三条核心分支：合规结案不伤信用、双案复议撤销按序自动恢复处罚前信用、未清偿稽查阻断退税（含草稿后置阻断）
        clean_case = audit.services.invoke(
            dom.TaxGovernanceService,
            "open_audit_case",
            taxpayer_id=tp_a,
            ledger_id=led_id,
            period="2026-Q1",
            verified_tax_due=Decimal("50000.00"),
            declared_tax_paid=Decimal("50000.00"),
        ).return_value["case_id"]
        audit.services.invoke(dom.TaxGovernanceService, "conclude_audit_clean", case_id=clean_case)
        assert audit.objects(dom.TaxAuditCase).get(clean_case).status == "CLEARED"
        assert reg.objects(dom.TaxpayerProfile).get(tp_a).credit_grade == "A"
        assert reg.objects(dom.TaxpayerProfile).get(tp_a).unpaid_audit_balance == Decimal("0.00")

        # 先给 tp_b 建一笔待审批退税草稿，再下达稽查处罚 -> 拨付阶段必须被 UNPAID_AUDIT_BLOCKS_REFUND 拦死！
        disb_b_draft = filing.services.invoke(
            dom.TaxGovernanceService,
            "create_fiscal_disbursement",
            ledger_id=led_id,
            recipient_org="ORG-R3-B",
            program_code="OVERPAID_TAX_REFUND",
            amount=Decimal("5000.00"),
        ).return_value["disbursement_ref"]

        c1 = audit.services.invoke(
            dom.TaxGovernanceService,
            "open_audit_case",
            taxpayer_id=tp_b,
            ledger_id=led_id,
            period="2026-Q1",
            verified_tax_due=Decimal("20000.00"),
            declared_tax_paid=Decimal("10000.00"),
        ).return_value["case_id"]
        audit.services.invoke(
            dom.TaxGovernanceService,
            "assess_audit_penalty",
            case_id=c1,
            decision_no="税稽罚〔2026〕R301号",
            late_fee=Decimal("100.00"),
            fine_multiplier=Decimal("0.50"),
        )
        assert reg.objects(dom.TaxpayerProfile).get(tp_b).credit_grade == "D"
        assert audit.objects(dom.TaxAuditCase).get(c1).prior_credit_grade == "B"

        with pytest.raises(InvariantError) as exc_aud_ref_create:
            filing.services.invoke(
                dom.TaxGovernanceService,
                "create_fiscal_disbursement",
                ledger_id=led_id,
                recipient_org="ORG-R3-B",
                program_code="VAT_REFUND",
                amount=Decimal("1000.00"),
            )
        assert exc_aud_ref_create.value.code == "UNPAID_AUDIT_BLOCKS_REFUND"

        with pytest.raises(InvariantError) as exc_aud_ref_disb:
            filing.services.invoke(
                dom.TaxGovernanceService, "disburse_fiscal_transfer", disbursement_ref=disb_b_draft
            )
        assert exc_aud_ref_disb.value.code == "UNPAID_AUDIT_BLOCKS_REFUND"

        # 叠加第二起处罚 c2 -> 仅撤销 c2 时因 c1 仍在案欠款，严禁提前恢复信用；再撤销 c1 后自动恢复原 B 级信用！
        c2 = audit.services.invoke(
            dom.TaxGovernanceService,
            "open_audit_case",
            taxpayer_id=tp_b,
            ledger_id=led_id,
            period="2026-Q2",
            verified_tax_due=Decimal("15000.00"),
            declared_tax_paid=Decimal("10000.00"),
        ).return_value["case_id"]
        audit.services.invoke(
            dom.TaxGovernanceService,
            "assess_audit_penalty",
            case_id=c2,
            decision_no="税稽罚〔2026〕R302号",
            late_fee=Decimal("50.00"),
            fine_multiplier=Decimal("0.50"),
        )
        legal.services.invoke(
            dom.TaxGovernanceService,
            "revoke_audit_decision",
            case_id=c2,
            review_reason="第二起案件复议撤销",
        )
        assert reg.objects(dom.TaxpayerProfile).get(tp_b).credit_grade == "D"
        assert reg.objects(dom.TaxpayerProfile).get(tp_b).unpaid_audit_balance == Decimal("15100.00")

        rev1 = legal.services.invoke(
            dom.TaxGovernanceService,
            "revoke_audit_decision",
            case_id=c1,
            review_reason="首起案件复议查实无偷税行为，依法撤销",
        ).return_value
        assert rev1["status"] == "REVOKED_BY_REVIEW"
        assert rev1["unpaid_audit_balance"] == "0.00"
        assert rev1["credit_grade"] == "B级良好"
        assert reg.objects(dom.TaxpayerProfile).get(tp_b).credit_grade == "B"

        # 处罚撤销后，原被阻断的 5,000 元退税草稿立即放行并扣减总账净余额至 55,000.00 元
        filing.services.invoke(dom.TaxGovernanceService, "disburse_fiscal_transfer", disbursement_ref=disb_b_draft)
        assert filing.objects(dom.FiscalCollectionLedger).get(led_id).net_treasury_balance == Decimal("55000.00")

        # 4) 授信台账风控冻结严格阻断蓝字开票与调额，纳税人暂停态禁止解冻；大额授信驳回遵守制单复核分离
        cr_a = inv.services.invoke(
            dom.TaxGovernanceService,
            "open_credit_account",
            taxpayer_id=tp_a,
            tax_period="2026-12",
            approved_limit=Decimal("500000.00"),
        ).return_value["credit_id"]
        assert inv.objects(dom.CreditLimitLedger).get(cr_a).taxpayer_name == "华星精密制造有限公司"

        adj_id = inv.services.invoke(
            dom.TaxGovernanceService,
            "request_credit_adjustment",
            credit_id=cr_a,
            delta_amount=Decimal("2500000.00"),
            reason="测试二道防线驳回与职责分离",
        ).return_value["order_id"]
        same_qian_legal = rt.osdk(_actor("TaxLegalReviewRole", "human:tax_invoice_qian"))
        with pytest.raises(InvariantError) as exc_sod_rej:
            same_qian_legal.services.invoke(
                dom.TaxGovernanceService,
                "reject_credit_adjustment",
                order_id=adj_id,
                reason="尝试自驳",
            )
        assert exc_sod_rej.value.code == "MAKER_CHECKER_VIOLATION"
        legal.services.invoke(
            dom.TaxGovernanceService,
            "reject_credit_adjustment",
            order_id=adj_id,
            reason="业务合同原件缺页，驳回调增",
        )
        assert inv.objects(dom.CreditLimitLedger).get(cr_a).approved_limit == Decimal("500000.00")

        inv.services.invoke(dom.TaxGovernanceService, "freeze_credit_account", credit_id=cr_a)
        with pytest.raises(InvariantError) as exc_frz_inv:
            inv.services.invoke(
                dom.TaxGovernanceService,
                "issue_blue_invoice",
                credit_id=cr_a,
                buyer_name="买方有限公司",
                buyer_uscc="91310000MA1BUY001X",
                vat_rate=Decimal("0.13"),
                taxable_base=Decimal("10000.00"),
                tax_amount=Decimal("1300.00"),
            )
        assert exc_frz_inv.value.code == "CREDIT_NOT_ACTIVE"
        with pytest.raises(InvariantError) as exc_frz_adj:
            inv.services.invoke(
                dom.TaxGovernanceService,
                "request_credit_adjustment",
                credit_id=cr_a,
                delta_amount=Decimal("10000.00"),
                reason="冻结期调额试探",
            )
        assert exc_frz_adj.value.code == "CREDIT_NOT_ACTIVE"

        reg.services.invoke(dom.TaxGovernanceService, "suspend_taxpayer", taxpayer_id=tp_a)
        with pytest.raises(InvariantError) as exc_susp_unfrz:
            inv.services.invoke(dom.TaxGovernanceService, "unfreeze_credit_account", credit_id=cr_a)
        assert exc_susp_unfrz.value.code == "TAXPAYER_NOT_ACTIVE"
        reg.services.invoke(dom.TaxGovernanceService, "resume_taxpayer", taxpayer_id=tp_a)
        inv.services.invoke(dom.TaxGovernanceService, "unfreeze_credit_account", credit_id=cr_a)
        assert inv.services.invoke(
            dom.TaxGovernanceService,
            "issue_blue_invoice",
            credit_id=cr_a,
            buyer_name="买方有限公司",
            buyer_uscc="91310000MA1BUY001X",
            vat_rate=Decimal("0.13"),
            taxable_base=Decimal("10000.00"),
            tax_amount=Decimal("1300.00"),
        ).return_value["status"] == "ISSUED"

        # 5) 关账年度严禁发起退税拨付；长凭证号摘要防尾号截断
        filing.services.invoke(dom.TaxGovernanceService, "close_fiscal_ledger", ledger_id=led_id)
        with pytest.raises(InvariantError) as exc_closed_disb:
            filing.services.invoke(
                dom.TaxGovernanceService,
                "create_fiscal_disbursement",
                ledger_id=led_id,
                recipient_org="ORG-R3-A",
                program_code="CN_VAT_CREDIT_REFUND",
                amount=Decimal("1000.00"),
            )
        assert exc_closed_disb.value.code == "LEDGER_CLOSED"

        t_long = dom._format_appraisal_title("ARC-002", "TAX-2015-HIST-001")
        assert len(t_long) <= 24
        assert t_long.startswith("ARC-002·") and t_long.endswith("HIST-001")
    finally:
        rt.close()


def test_r4_regression_deregistration_credit_guard_ledger_close_guard_cit_rate_and_public_full_red() -> None:
    """回归棘轮（R4 Meta-Auditor 盲区与 P2 棘轮）：纳税人全生命周期管控与清税注销未闭授信红线、年度关账拦截在途拨付单、企业所得税税率显式落盘、公开门户全额冲红有效/抵扣语义区分、未入库申报作废与政策版本新旧切换废止。"""
    rt = OntologyRuntime(dom.cn_tax_authority, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        reg = rt.osdk(_actor("TaxRegistryRole", "human:tax_registry_zhao"))
        inv = rt.osdk(_actor("InvoiceCreditRole", "human:tax_invoice_qian"))
        filing = rt.osdk(_actor("TaxFilingRole", "human:tax_filing_sun"))
        arch = rt.osdk(_actor("ArchiveAdminRole", "human:tax_archive_li"))
        audit = rt.osdk(_actor("TaxAuditRole", "human:tax_audit_wu"))
        legal = rt.osdk(_actor("TaxLegalReviewRole", "human:tax_legal_zheng"))
        pub = rt.osdk(Actor(actor_id="public:r4_verifier", role="__public__"))

        # 1) 政策版本 V1 -> V2 新旧切换生效并将旧版 V1 废止（EFFECTIVE -> RETIRED）
        p1 = legal.services.invoke(
            dom.TaxGovernanceService,
            "create_policy",
            name="2025征管政策",
            version_code="V1",
            credit_review_threshold=Decimal("500000.00"),
            min_archive_years=10,
        ).return_value["policy_id"]
        legal.services.invoke(dom.TaxGovernanceService, "publish_policy", policy_id=p1)
        rt.clock.advance(timedelta(minutes=5))
        p2 = legal.services.invoke(
            dom.TaxGovernanceService,
            "create_policy",
            name="2026征管政策",
            version_code="V2",
            credit_review_threshold=Decimal("800000.00"),
            min_archive_years=10,
        ).return_value["policy_id"]
        legal.services.invoke(dom.TaxGovernanceService, "publish_policy", policy_id=p2)
        legal.services.invoke(dom.TaxGovernanceService, "retire_policy", policy_id=p1)
        assert legal.objects(dom.TaxPolicy).get(p1).status == "RETIRED"
        assert legal.objects(dom.TaxPolicy).get(p2).status == "EFFECTIVE"

        # 2) 纳税人状态管控：正常存续 -> 暂停开票（硬拦截蓝票）-> 恢复正常存续（恢复开票）-> 未关闭授信台账硬拦截注销 -> 关闭授信后顺利注销且注销后禁开票
        tp1 = reg.services.invoke(
            dom.TaxGovernanceService,
            "register_taxpayer",
            taxpayer_org="ORG-R4-001",
            taxpayer_name="青云精密科技有限公司",
            uscc="91310000MA1R40001A",
            taxpayer_type="GENERAL",
            credit_grade="A",
        ).return_value["taxpayer_id"]
        cr1 = inv.services.invoke(
            dom.TaxGovernanceService,
            "open_credit_account",
            taxpayer_id=tp1,
            tax_period="2026-12",
            approved_limit=Decimal("1000000.00"),
        ).return_value["credit_id"]

        # 暂停开票期间硬拦截新开蓝字数电票
        reg.services.invoke(dom.TaxGovernanceService, "suspend_taxpayer", taxpayer_id=tp1, reason="风险排查暂停开票")
        assert reg.objects(dom.TaxpayerProfile).get(tp1).status == "SUSPENDED"
        with pytest.raises(InvariantError) as exc_susp_inv:
            inv.services.invoke(
                dom.TaxGovernanceService,
                "issue_blue_invoice",
                credit_id=cr1,
                buyer_name="采购方企业",
                buyer_uscc="91310000MA1BUY009Z",
                vat_rate=Decimal("0.13"),
                taxable_base=Decimal("10000.00"),
                tax_amount=Decimal("1300.00"),
            )
        assert exc_susp_inv.value.code == "SELLER_INELIGIBLE"

        # 恢复正常存续后可正常开具蓝字数电票
        reg.services.invoke(dom.TaxGovernanceService, "resume_taxpayer", taxpayer_id=tp1)
        assert reg.objects(dom.TaxpayerProfile).get(tp1).status == "ACTIVE"
        bfp_no = inv.services.invoke(
            dom.TaxGovernanceService,
            "issue_blue_invoice",
            credit_id=cr1,
            buyer_name="采购方企业",
            buyer_uscc="91310000MA1BUY009Z",
            vat_rate=Decimal("0.13"),
            taxable_base=Decimal("100000.00"),
            tax_amount=Decimal("13000.00"),
        ).return_value["invoice_no"]
        issue_day = datetime.fromisoformat(str(inv.objects(dom.BlueInvoice).get(bfp_no).issued_at).replace("Z", "+00:00")).astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")

        # 3) 对外公开服务台三要素查验：正常票 -> 部分冲红 -> 全额冲红（严禁对全额冲红票展示「是否有效：True」）
        v_issued = pub.services.invoke(
            dom.PublicTaxPortal,
            "verify_invoice_public",
            invoice_no=bfp_no,
            issue_date=issue_day,
            total_amount=Decimal("113000.00"),
        )
        assert v_issued["票面真伪"] == "核验一致"
        assert v_issued["是否有效"] is True
        assert v_issued["是否可抵扣"] == "是（正常有效）"

        hzq_part = inv.services.invoke(
            dom.TaxGovernanceService,
            "submit_red_confirmation",
            blue_invoice_no=bfp_no,
            reason_code="04_ALLOWANCE",
            offset_base=Decimal("40000.00"),
            offset_tax=Decimal("5200.00"),
        ).return_value["confirm_no"]
        inv.services.invoke(dom.TaxGovernanceService, "confirm_red_info", confirm_no=hzq_part)
        inv.services.invoke(dom.TaxGovernanceService, "issue_red_invoice", confirm_no=hzq_part)
        v_part = pub.services.invoke(
            dom.PublicTaxPortal,
            "verify_invoice_public",
            invoice_no=bfp_no,
            issue_date=issue_day,
            total_amount=Decimal("113000.00"),
        )
        assert v_part["票面真伪"] == "核验一致"
        assert v_part["是否有效"] is True
        assert "剩余" in v_part["是否可抵扣"]

        hzq_rest = inv.services.invoke(
            dom.TaxGovernanceService,
            "submit_red_confirmation",
            blue_invoice_no=bfp_no,
            reason_code="02_RETURN",
            offset_base=Decimal("60000.00"),
            offset_tax=Decimal("7800.00"),
        ).return_value["confirm_no"]
        inv.services.invoke(dom.TaxGovernanceService, "confirm_red_info", confirm_no=hzq_rest)
        inv.services.invoke(dom.TaxGovernanceService, "issue_red_invoice", confirm_no=hzq_rest)
        v_full_red = pub.services.invoke(
            dom.PublicTaxPortal,
            "verify_invoice_public",
            invoice_no=bfp_no,
            issue_date=issue_day,
            total_amount=Decimal("113000.00"),
        )
        assert v_full_red["票面真伪"] == "核验一致"
        assert v_full_red["票面状态"] == "全额冲红"
        assert v_full_red["是否有效"] is False
        assert v_full_red["是否可抵扣"] == "否（已全额冲红）"

        # 4) 纳税申报凭证：企业所得税显式落盘 vat_rate=0.25；未入库凭证作废不入总账且不可再入库，已入库凭证禁止作废
        led_id = filing.services.invoke(
            dom.TaxGovernanceService, "open_fiscal_ledger", fiscal_year="2026"
        ).return_value["ledger_id"]
        cit_ref = filing.services.invoke(
            dom.TaxGovernanceService,
            "file_cit_return",
            ledger_id=led_id,
            taxpayer_org="ORG-R4-001",
            period="2026-Q4",
            taxable_income=Decimal("200000.00"),
            cit_rate=Decimal("0.25"),
            tax_amount=Decimal("50000.00"),
        ).return_value["remittance_ref"]
        cit_rec = filing.objects(dom.TaxRemittanceReceipt).get(cit_ref)
        assert cit_rec.vat_rate == Decimal("0.25")

        # 有已申报待入库税单时禁止注销税务登记
        with pytest.raises(InvariantError) as exc_unpaid_dereg:
            reg.services.invoke(dom.TaxGovernanceService, "deregister_taxpayer", taxpayer_id=tp1)
        assert exc_unpaid_dereg.value.code == "UNPAID_TAX_BLOCKS_DEREGISTRATION"

        # 清分入库后已入库凭证禁止作废
        filing.services.invoke(dom.TaxGovernanceService, "collect_tax_remittance", remittance_ref=cit_ref)
        with pytest.raises(InvariantError) as exc_void_col:
            filing.services.invoke(dom.TaxGovernanceService, "void_tax_remittance", remittance_ref=cit_ref)
        assert exc_void_col.value.code == "TAX_CANNOT_VOID"

        # 新增一笔待入库申报单并作废（FILED -> VOIDED），确认不计入总账且不可再次入库
        void_ref = filing.services.invoke(
            dom.TaxGovernanceService,
            "file_vat_return",
            ledger_id=led_id,
            taxpayer_org="ORG-R4-001",
            period="2026-12",
            vat_rate=Decimal("0.13"),
            taxable_base=Decimal("10000.00"),
            tax_amount=Decimal("1300.00"),
        ).return_value["remittance_ref"]
        filing.services.invoke(dom.TaxGovernanceService, "void_tax_remittance", remittance_ref=void_ref)
        assert filing.objects(dom.TaxRemittanceReceipt).get(void_ref).status == "VOIDED"
        assert filing.objects(dom.FiscalCollectionLedger).get(led_id).total_tax_collected == Decimal("50000.00")
        with pytest.raises(InvariantError) as exc_col_void:
            filing.services.invoke(dom.TaxGovernanceService, "collect_tax_remittance", remittance_ref=void_ref)
        assert exc_col_void.value.code == "TAX_NOT_FILED"

        # 5) 存在未期结关闭的授信台账时严禁注销税务登记；关闭授信台账后顺利注销且注销后禁开票/禁新开授信
        with pytest.raises(InvariantError) as exc_open_cr_dereg:
            reg.services.invoke(dom.TaxGovernanceService, "deregister_taxpayer", taxpayer_id=tp1)
        assert exc_open_cr_dereg.value.code == "OPEN_CREDIT_BLOCKS_DEREGISTRATION"

        inv.services.invoke(dom.TaxGovernanceService, "close_credit_account", credit_id=cr1)
        reg.services.invoke(dom.TaxGovernanceService, "deregister_taxpayer", taxpayer_id=tp1)
        assert reg.objects(dom.TaxpayerProfile).get(tp1).status == "DEREGISTERED"
        with pytest.raises(InvariantError) as exc_dereg_cr:
            inv.services.invoke(
                dom.TaxGovernanceService,
                "open_credit_account",
                taxpayer_id=tp1,
                tax_period="2027-01",
                approved_limit=Decimal("100000.00"),
            )
        assert exc_dereg_cr.value.code == "TAXPAYER_INELIGIBLE_FOR_CREDIT"

        # 6) 认定非正常户（ACTIVE -> REVOKED）：自动降级 D 级、公开查询同步反映、阻断开票与退税
        tp2 = reg.services.invoke(
            dom.TaxGovernanceService,
            "register_taxpayer",
            taxpayer_org="ORG-R4-002",
            taxpayer_name="失联商贸有限公司",
            uscc="91310000MA1R40002B",
            taxpayer_type="SMALL_SCALE",
            credit_grade="B",
        ).return_value["taxpayer_id"]
        cr2 = inv.services.invoke(
            dom.TaxGovernanceService,
            "open_credit_account",
            taxpayer_id=tp2,
            tax_period="2026-12",
            approved_limit=Decimal("100000.00"),
        ).return_value["credit_id"]
        reg.services.invoke(dom.TaxGovernanceService, "revoke_taxpayer", taxpayer_id=tp2, reason="走逃失联认定非正常户")
        assert reg.objects(dom.TaxpayerProfile).get(tp2).status == "REVOKED"
        assert reg.objects(dom.TaxpayerProfile).get(tp2).credit_grade == "D"
        pub_rev = pub.services.invoke(
            dom.PublicTaxPortal, "query_taxpayer_credit_public", uscc="91310000MA1R40002B"
        )
        assert pub_rev["纳税信用等级"] == "D"
        assert pub_rev["信用等级说明"] == "D级重大失信"
        assert pub_rev["税务登记状态"] == "已认定非正常户"
        with pytest.raises(InvariantError) as exc_rev_inv:
            inv.services.invoke(
                dom.TaxGovernanceService,
                "issue_blue_invoice",
                credit_id=cr2,
                buyer_name="购方企业",
                buyer_uscc="91310000MA1BUY009Z",
                vat_rate=Decimal("0.03"),
                taxable_base=Decimal("10000.00"),
                tax_amount=Decimal("300.00"),
            )
        assert exc_rev_inv.value.code == "SELLER_INELIGIBLE"
        with pytest.raises(InvariantError) as exc_rev_disb:
            filing.services.invoke(
                dom.TaxGovernanceService,
                "create_fiscal_disbursement",
                ledger_id=led_id,
                recipient_org="ORG-R4-002",
                program_code="OVERPAID_TAX_REFUND",
                amount=Decimal("1000.00"),
            )
        assert exc_rev_disb.value.code == "TAXPAYER_INELIGIBLE_FOR_REFUND"

        # 7) 国库年度决算关账前置红线：存在在途待审批拨付单时硬拦截关账，清理取消后顺利关账
        tp3 = reg.services.invoke(
            dom.TaxGovernanceService,
            "register_taxpayer",
            taxpayer_org="ORG-R4-003",
            taxpayer_name="合规退税企业有限公司",
            uscc="91310000MA1R40003C",
        ).return_value["taxpayer_id"]
        assert tp3
        d_draft = filing.services.invoke(
            dom.TaxGovernanceService,
            "create_fiscal_disbursement",
            ledger_id=led_id,
            recipient_org="ORG-R4-003",
            program_code="CN_VAT_CREDIT_REFUND",
            amount=Decimal("10000.00"),
        ).return_value["disbursement_ref"]
        with pytest.raises(InvariantError) as exc_close_pending:
            filing.services.invoke(dom.TaxGovernanceService, "close_fiscal_ledger", ledger_id=led_id)
        assert exc_close_pending.value.code == "PENDING_DISBURSEMENT_BLOCKS_LEDGER_CLOSE"
        filing.services.invoke(dom.TaxGovernanceService, "cancel_fiscal_disbursement", disbursement_ref=d_draft)
        filing.services.invoke(dom.TaxGovernanceService, "close_fiscal_ledger", ledger_id=led_id)
        assert filing.objects(dom.FiscalCollectionLedger).get(led_id).status == "CLOSED"

        # 8) 电子档案摘要长度为 16 位十六进制紧凑串（单行展示零折行）
        arc_id = arch.services.invoke(
            dom.TaxGovernanceService,
            "archive_tax_document",
            source_doc_type="BLUE_INVOICE",
            source_doc_no=bfp_no,
            taxpayer_org="ORG-R4-001",
            retention_years=10,
        ).return_value["archive_id"]
        assert len(arch.objects(dom.ElectronicTaxArchive).get(arc_id).content_digest) == 16
        assert audit is not None
    finally:
        rt.close()


def test_cross_midnight_beijing_timezone_invoice_public_verification() -> None:
    """回归棘轮（R2 P1）：北京时间凌晨 00:00~07:59 开具的数电票须按东八区自然日核验与回显，严禁按 UTC 误判假票。"""
    from datetime import datetime, timezone

    rt = OntologyRuntime(dom.cn_tax_authority, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        # 2026-12-24 16:47 UTC == 北京时间 2026-12-25 00:47 (+08:00)
        rt.clock.now = datetime(2026, 12, 24, 16, 47, 0, tzinfo=timezone.utc)
        reg = rt.osdk(_actor("TaxRegistryRole", "human:tax_registry_zhao"))
        inv_sdk = rt.osdk(_actor("InvoiceCreditRole", "human:invoice_credit_qian"))
        pub_sdk = rt.osdk(Actor(actor_id="public:visitor", role="__public__"))

        tp_id = reg.services.invoke(
            dom.TaxGovernanceService,
            "register_taxpayer",
            taxpayer_org="ORG-CST-001",
            taxpayer_name="凌晨开票测试科技有限公司",
            uscc="91310000MA1CST001X",
            taxpayer_type="GENERAL",
        ).return_value["taxpayer_id"]
        cr_id = inv_sdk.services.invoke(
            dom.TaxGovernanceService,
            "open_credit_account",
            taxpayer_id=tp_id,
            tax_period="2026-12",
            approved_limit=Decimal("500000.00"),
        ).return_value["credit_id"]
        bfp_no = inv_sdk.services.invoke(
            dom.TaxGovernanceService,
            "issue_blue_invoice",
            credit_id=cr_id,
            buyer_name="上海验证收票有限公司",
            buyer_uscc="91310000MA1CST002Y",
            vat_rate=Decimal("0.13"),
            taxable_base=Decimal("100000.00"),
            tax_amount=Decimal("13000.00"),
        ).return_value["invoice_no"]

        # 按北京时间自然日 2026-12-25 查验必须通过并回显 2026-12-25
        ok_res = pub_sdk.services.invoke(
            dom.PublicTaxPortal,
            "verify_invoice_public",
            invoice_no=bfp_no,
            issue_date="2026-12-25",
            total_amount=Decimal("113000.00"),
        )
        assert ok_res["票面真伪"] == "核验一致"
        assert ok_res["是否有效"] is True
        assert ok_res["开票日期"] == "2026-12-25"

        # 按 UTC 昨日 2026-12-24 查验必须判为未通过
        bad_res = pub_sdk.services.invoke(
            dom.PublicTaxPortal,
            "verify_invoice_public",
            invoice_no=bfp_no,
            issue_date="2026-12-24",
            total_amount=Decimal("113000.00"),
        )
        assert bad_res["票面真伪"] == "未通过三要素核验"
        assert bad_res["是否有效"] is False
    finally:
        rt.close()
