"""第 1 轮真实浏览器黑盒验收与 Meta-Auditor 缺陷永久棘轮回归测试（Double Meta-Ratchet）。

固化以下全部 P1/P2 缺陷与盲区的确定性不变量：
1. P1-1（隐私入账硬拦截）：凭证、调账、未清项挂账与银行清账摘要/说明严禁夹带 11 位手机号、18 位身份证号、
   16-19 位银行卡号、邮箱或敏感词（含紧邻中文字符无空格场景）；同时正常业务摘要不误杀。
2. P1-1（对外公开服务台彻底脱敏）：已关账期间公开凭证链自动脱敏银行回单流水号、往来客户/供应商全称及简称，
   绝不泄露个人敏感信息，且表头为纯中文无下划线程序字段名。
3. P1-2（零后台账号代码与零英文键名外泄）：
   - 会计期间（开放/冻结/已关账）、试算快照、审批待办与合规预警待办的下拉标签均使用纯中文业务表述，
     绝不暴露 human:period_zhou、organ:*、FiReviewerRole、CfoApprovalTerminal 等内部代码；
   - 全部核心业务操作结果卡片返回纯中文键名与中文状态/人名，零 period_id/total_debit/trial_balance_id/
     adjustment_id/ref_doc_id/voided_unfinished_count 等英文键名外露；
   - 全部协作待办 operation 为纯中文业务动作，绝不暴露 review_audit_alert / review_major_accounting_item。
4. P1-3（表单与回执标签防截断门禁）：全量扫描所有动作入参、服务操作入参及回执值对象字段，按前端 renderer.js
   截断规则验证所有主标题严格 ≤ 16 字，杜绝高危合规选项语义残缺。
5. P2 与闭环专项：
   - 岗位名称统一为「内审与职责分离合规官」，无 SoD 英文缩写；
   - 往来未清项台账核心列「剩余未清余额（元）」前置在标准 1440px 首屏可视列范围；
   - 外部总监待办卡片长摘要截断保证括号成对闭合、不遗留残缺开括号；
   - 外部财务总监拒单退回与批准回执经 Post-Commit 中继精准落账至 REJECTED / COMPLETED 分支，
     且合规官二次手动核销保持幂等不报错。
"""

from __future__ import annotations

import re
from decimal import Decimal
from pathlib import Path

import pytest

from examples.erp_fi_co.domain import erp_fi_co_domain as dom
from examples.erp_fi_co.runtime import build_gateway, build_runtime
from openontology import Actor
from openontology.errors import InvariantError
from openontology.mcp._m0_worker_helpers import format_object_label

SSC_RLS = {"ssc_group": dom.DEFAULT_SSC_GROUP}
_ASCII_CODE_KEY_RE = re.compile(r"^[A-Za-z0-9_]+$")
_INTERNAL_ACCOUNT_RE = re.compile(r"\b(?:human|organ|agent_ext|mailbox|m0):[A-Za-z0-9_]+")
_RAW_MOBILE_RE = re.compile(r"(?<!\d)1[3-9]\d(?:[\s-]?\d{4}){2}(?!\d)")


def _actor(actor_id: str, role: str) -> Actor:
    return Actor(actor_id=actor_id, role=role, rls_tags=dict(SSC_RLS))


def _seed_cn10(rt) -> dict[str, str]:
    steward = rt.osdk(_actor("human:steward_lin", "FiStewardRole"))
    pol = steward.services.invoke(
        dom.FiAccountingService,
        "create_policy",
        company_code="CN10",
        fiscal_year=2026,
        large_adjustment_threshold=Decimal("120000.00"),
        clearing_tolerance_amount=Decimal("100.00"),
    ).return_value["政策编号"]
    prd = steward.services.invoke(
        dom.FiAccountingService,
        "open_accounting_period",
        company_code="CN10",
        fiscal_year=2026,
        period_no=12,
        policy_id=pol,
    ).return_value["期间控制编号"]
    acc_bank = steward.services.invoke(
        dom.FiAccountingService,
        "create_account",
        company_code="CN10",
        account_code="100201",
        account_name="银行存款",
        ifrs_account_code="IFRS-1002",
        account_class="ASSET",
    ).return_value["科目主档编号"]
    acc_ar = steward.services.invoke(
        dom.FiAccountingService,
        "create_account",
        company_code="CN10",
        account_code="112201",
        account_name="应收账款",
        ifrs_account_code="IFRS-1122",
        account_class="ASSET",
    ).return_value["科目主档编号"]
    acc_ap = steward.services.invoke(
        dom.FiAccountingService,
        "create_account",
        company_code="CN10",
        account_code="220201",
        account_name="应付账款",
        ifrs_account_code="IFRS-2202",
        account_class="LIABILITY",
        normal_side="CREDIT",
    ).return_value["科目主档编号"]
    acc_rev = steward.services.invoke(
        dom.FiAccountingService,
        "create_account",
        company_code="CN10",
        account_code="600101",
        account_name="主营业务收入",
        ifrs_account_code="IFRS-6001",
        account_class="REVENUE",
        normal_side="CREDIT",
    ).return_value["科目主档编号"]
    acc_exp = steward.services.invoke(
        dom.FiAccountingService,
        "create_account",
        company_code="CN10",
        account_code="660201",
        account_name="管理费用",
        ifrs_account_code="IFRS-6602",
        account_class="EXPENSE",
        require_cost_center=True,
    ).return_value["科目主档编号"]
    cc_hq = steward.services.invoke(
        dom.FiAccountingService,
        "create_cost_center",
        company_code="CN10",
        cost_center_code="CC-HQ-01",
        cost_center_name="集团行政管理中心",
        profit_center_code="PC-HQ",
    ).return_value["成本中心编号"]
    return {
        "pol": pol,
        "prd": prd,
        "bank": acc_bank,
        "ar": acc_ar,
        "ap": acc_ap,
        "rev": acc_rev,
        "exp": acc_exp,
        "cc": cc_hq,
    }


def _assert_pure_chinese_result_dict(res: dict) -> None:
    """断言操作结果字典不含任何英文程序键名、下划线字段名或后台内部账号代码。"""
    assert isinstance(res, dict) and res
    for k, v in res.items():
        ks = str(k)
        assert not _ASCII_CODE_KEY_RE.match(ks), f"结果键名裸露英文程序字段: {ks!r}"
        assert "_" not in ks, f"结果键名包含程序下划线: {ks!r}"
        if isinstance(v, str):
            assert not _INTERNAL_ACCOUNT_RE.search(v), f"结果值裸露后台账号代码: {ks}={v!r}"


# =====================================================================
# 1. P1-1: 个人敏感信息（手机号/身份证/银行卡/邮箱）入账全入口硬拦截
# =====================================================================
@pytest.mark.parametrize(
    "bad_summary",
    [
        "员工张伟差旅费报销，联系电话13812345678",
        "差旅报销13812345678",
        "项目报销 159-8765-4321 交通费",
        "员工实名认证31010119900101123X费用报销",
        "报销打款至卡6222021001123456789",
        "差旅报销回执发送至 zhangwei@example.com",
    ],
)
def test_r1_p1_pii_blocked_on_standard_journal_and_manual_adjustment(tmp_path: Path, bad_summary: str) -> None:
    rt = build_runtime(db_url=f"sqlite:///{tmp_path / 'pii.sqlite3'}", adapter_state_dir=tmp_path)
    try:
        ctx = _seed_cn10(rt)
        gl = rt.osdk(_actor("human:gl_wang", "FiGlAccountantRole"))

        with pytest.raises(InvariantError) as exc1:
            gl.services.invoke(
                dom.FiAccountingService,
                "post_standard_journal",
                period_id=ctx["prd"],
                posting_date="2026-12-05",
                debit_account_id=ctx["exp"],
                credit_account_id=ctx["bank"],
                cost_center_id=ctx["cc"],
                amount=Decimal("2000.00"),
                summary=bad_summary,
                source_doc_ref="EXP-202612-01",
            )
        assert exc1.value.code == "SENSITIVE_TEXT_LEAK"

        with pytest.raises(InvariantError) as exc2:
            gl.services.invoke(
                dom.FiAccountingService,
                "submit_manual_adjustment",
                period_id=ctx["prd"],
                debit_account_id=ctx["exp"],
                credit_account_id=ctx["ap"],
                cost_center_id=ctx["cc"],
                counterparty_name="某服务商",
                amount=Decimal("10000.00"),
                summary=bad_summary,
                attachment_anchor="ATT-01",
            )
        assert exc2.value.code == "SENSITIVE_TEXT_LEAK"
    finally:
        rt.close()


def test_r1_p1_pii_blocked_on_clearing_memo_and_clean_summary_allowed(tmp_path: Path) -> None:
    rt = build_runtime(db_url=f"sqlite:///{tmp_path / 'pii_clr.sqlite3'}", adapter_state_dir=tmp_path)
    try:
        ctx = _seed_cn10(rt)
        gl = rt.osdk(_actor("human:gl_wang", "FiGlAccountantRole"))
        cashier = rt.osdk(_actor("human:cashier_chen", "FiCashierRole"))

        # 正常员工差旅汇总摘要（无个人手机号/身份证/卡号）不得误杀
        ok = gl.services.invoke(
            dom.FiAccountingService,
            "post_standard_journal",
            period_id=ctx["prd"],
            posting_date="2026-12-05",
            debit_account_id=ctx["exp"],
            credit_account_id=ctx["bank"],
            cost_center_id=ctx["cc"],
            amount=Decimal("2000.00"),
            summary="12月华东区员工差旅费汇总报销",
            source_doc_ref="EXP-202612-02",
        ).return_value
        _assert_pure_chinese_result_dict(ok)

        oi = cashier.services.invoke(
            dom.FiAccountingService,
            "create_open_item",
            period_id=ctx["prd"],
            posting_date="2026-12-11",
            item_type="AR",
            counterparty_name="上海星辰智能科技有限公司",
            control_account_id=ctx["ar"],
            offset_account_id=ctx["rev"],
            amount=Decimal("300000.00"),
            source_doc_ref="AR-202612-01",
            summary="向上海星辰智能科技销售工业控制模组确认收入及应收账款",
        ).return_value["未清项编号"]

        with pytest.raises(InvariantError) as exc_clr:
            cashier.services.invoke(
                dom.FiAccountingService,
                "clear_open_item_with_bank_receipt",
                period_id=ctx["prd"],
                posting_date="2026-12-15",
                open_item_id=oi,
                bank_account_id=ctx["bank"],
                bank_receipt_no="BNK-REC-20261215-001",
                clearing_amount=Decimal("300000.00"),
                memo="客户财务联系人手机号13912345678确认到账",
            )
        assert exc_clr.value.code == "SENSITIVE_TEXT_LEAK"
    finally:
        rt.close()


# =====================================================================
# 2. P1-1 & P1-2: 对外公开服务台彻底脱敏 + 表头纯中文无下划线
# =====================================================================
def test_r1_p1_public_portal_desensitizes_bank_receipts_and_counterparties(tmp_path: Path) -> None:
    rt = build_runtime(db_url=f"sqlite:///{tmp_path / 'pub.sqlite3'}", adapter_state_dir=tmp_path)
    try:
        ctx = _seed_cn10(rt)
        cashier = rt.osdk(_actor("human:cashier_chen", "FiCashierRole"))
        officer = rt.osdk(_actor("human:period_zhou", "FiPeriodOfficerRole"))

        oi_ar = cashier.services.invoke(
            dom.FiAccountingService,
            "create_open_item",
            period_id=ctx["prd"],
            posting_date="2026-12-11",
            item_type="AR",
            counterparty_name="上海星辰智能科技有限公司",
            control_account_id=ctx["ar"],
            offset_account_id=ctx["rev"],
            amount=Decimal("300000.00"),
            source_doc_ref="AR-202612-01",
            summary="向上海星辰智能科技销售工业控制模组确认收入及应收账款",
        ).return_value["未清项编号"]
        oi_ap = cashier.services.invoke(
            dom.FiAccountingService,
            "create_open_item",
            period_id=ctx["prd"],
            posting_date="2026-12-12",
            item_type="AP",
            counterparty_name="苏州精工精密器件有限公司",
            control_account_id=ctx["ap"],
            offset_account_id=ctx["exp"],
            cost_center_id=ctx["cc"],
            amount=Decimal("150000.00"),
            source_doc_ref="AP-202612-02",
            summary="苏州精工精密器件采购发票三单匹配并转入应付账款",
        ).return_value["未清项编号"]

        cashier.services.invoke(
            dom.FiAccountingService,
            "clear_open_item_with_bank_receipt",
            period_id=ctx["prd"],
            posting_date="2026-12-15",
            open_item_id=oi_ar,
            bank_account_id=ctx["bank"],
            bank_receipt_no="BNK-REC-20261215-001",
            clearing_amount=Decimal("300000.00"),
        )
        cashier.services.invoke(
            dom.FiAccountingService,
            "clear_open_item_with_bank_receipt",
            period_id=ctx["prd"],
            posting_date="2026-12-16",
            open_item_id=oi_ap,
            bank_account_id=ctx["bank"],
            bank_receipt_no="BNK-PAY-20261216-002",
            clearing_amount=Decimal("60000.00"),
        )
        officer.services.invoke(dom.FiAccountingService, "close_accounting_period", period_id=ctx["prd"])

        gw = build_gateway(rt)
        rows = gw.invoke_service(
            dom.PublicTrialBalancePortal,
            "query_closed_period_vouchers",
            company_code="CN10",
            period_key="2026-12",
        ).result
        assert len(rows) == 4
        for row in rows:
            _assert_pure_chinese_result_dict(row)
            assert "CAS_IFRS双轨覆盖" not in row
            assert "双准则双轨覆盖" in row
            summary = row["脱敏凭证摘要"]
            for forbidden in (
                "BNK-REC-20261215-001",
                "BNK-PAY-20261216-002",
                "上海星辰智能科技",
                "苏州精工精密器件",
            ):
                assert forbidden not in summary, f"对外公开摘要泄露敏感内容 {forbidden!r}: {summary!r}"
            assert not _RAW_MOBILE_RE.search(summary)
    finally:
        rt.close()


# =====================================================================
# 3. P1-2: 已关账期间下拉标签、结果卡片纯中文键与 WorkItem 纯中文动作
# =====================================================================
def test_r1_p1_zero_internal_actor_codes_or_english_keys_in_ui_labels_and_results(tmp_path: Path) -> None:
    rt = build_runtime(db_url=f"sqlite:///{tmp_path / 'labels.sqlite3'}", adapter_state_dir=tmp_path)
    try:
        ctx = _seed_cn10(rt)
        gl = rt.osdk(_actor("human:gl_wang", "FiGlAccountantRole"))
        reviewer = rt.osdk(_actor("human:reviewer_li", "FiReviewerRole"))
        officer = rt.osdk(_actor("human:period_zhou", "FiPeriodOfficerRole"))
        compliance = rt.osdk(_actor("human:compliance_wu", "FiComplianceRole"))
        cfo_he = rt.osdk(_actor("organ:cfo_he", "CfoApprovalTerminal"))

        # 1) 开放期间下拉标签
        prd_open = officer.objects(dom.FiPeriodControl).get(ctx["prd"])
        lbl_open = format_object_label(dom.FiPeriodControl, prd_open.to_dict(), {})
        assert "开放记账" in lbl_open and "2026-12" in lbl_open and "human:" not in lbl_open

        # 2) 大额调账：1 笔批准 + 1 笔拒单退回，校验括号闭合、operation 纯中文、结果字典纯中文
        adj1_res = gl.services.invoke(
            dom.FiAccountingService,
            "submit_manual_adjustment",
            period_id=ctx["prd"],
            debit_account_id=ctx["exp"],
            credit_account_id=ctx["ap"],
            cost_center_id=ctx["cc"],
            counterparty_name="华策会计师事务所",
            amount=Decimal("150000.00"),
            summary="预提2026年度集团财务报表法定审计与IFRS转换咨询费",
            attachment_anchor="ENG-LETTER-2026-AUD-01",
        ).return_value
        _assert_pure_chinese_result_dict(adj1_res)

        adj2_res = gl.services.invoke(
            dom.FiAccountingService,
            "submit_manual_adjustment",
            period_id=ctx["prd"],
            debit_account_id=ctx["exp"],
            credit_account_id=ctx["ap"],
            cost_center_id=ctx["cc"],
            counterparty_name="某峰会主办机构",
            amount=Decimal("180000.00"),
            summary="拟预提2027年一季度品牌峰会赞助费（草案待补签）",
            attachment_anchor="DRAFT-PROP-202612-99",
        ).return_value
        _assert_pure_chinese_result_dict(adj2_res)

        rev1 = reviewer.services.invoke(
            dom.FiAccountingService,
            "review_manual_adjustment",
            adjustment_id=adj1_res["手工调账单号"],
            cfo_assignee_actor_id="organ:cfo_he",
        ).return_value
        _assert_pure_chinese_result_dict(rev1)
        rev2 = reviewer.services.invoke(
            dom.FiAccountingService,
            "review_manual_adjustment",
            adjustment_id=adj2_res["手工调账单号"],
            cfo_assignee_actor_id="organ:cfo_he",
        ).return_value
        _assert_pure_chinese_result_dict(rev2)

        # P2-3: 检查长摘要含括号截断后括号成对闭合 & 下拉标签无 FiReviewerRole / CfoApprovalTerminal
        wi2 = compliance.objects(dom.FiApprovalWorkItem).get(rev2["总监审批工单号"])
        assert wi2 is not None
        assert wi2.summary.count("（") == wi2.summary.count("）"), f"待办标题存在未闭合中文括号: {wi2.summary!r}"
        assert wi2.summary.count("(") == wi2.summary.count(")"), f"待办标题存在未闭合英文括号: {wi2.summary!r}"
        assert wi2.operation == "财务总监终审"
        wi2_lbl = format_object_label(dom.FiApprovalWorkItem, wi2.to_dict(), {})
        assert "FiReviewerRole" not in wi2_lbl and "CfoApprovalTerminal" not in wi2_lbl

        # 外部总监：1 笔完成批准（COMPLETED），1 笔拒单退回（REJECTED）
        cfo_he.work_items.start(rev1["总监审批工单号"])
        cfo_he.work_items.complete(
            rev1["总监审批工单号"],
            resolution="批准年度审计费预提",
            result_payload={"decision": "APPROVED", "recusal_confirmed": True, "comment": "凭证充分同意批准"},
        )
        cfo_he.work_items.reject(rev2["总监审批工单号"], reason="合同尚未正式签署，属跨期费用予以驳回")

        wi1_after = compliance.objects(dom.FiApprovalWorkItem).get(rev1["总监审批工单号"])
        wi2_after = compliance.objects(dom.FiApprovalWorkItem).get(rev2["总监审批工单号"])
        assert wi1_after.status == "COMPLETED" and wi1_after.decision == "APPROVED"
        assert wi2_after.status == "REJECTED" and wi2_after.decision == "REJECTED"

        # 合规官再次手动核销双回执：保持幂等且返回纯中文结果字典
        app1 = compliance.services.invoke(
            dom.FiAccountingService, "apply_approval_receipt", item_id=rev1["总监审批工单号"]
        ).return_value
        app2 = compliance.services.invoke(
            dom.FiAccountingService, "apply_approval_receipt", item_id=rev2["总监审批工单号"]
        ).return_value
        _assert_pure_chinese_result_dict(app1)
        _assert_pure_chinese_result_dict(app2)

        post1 = gl.services.invoke(
            dom.FiAccountingService,
            "post_manual_adjustment",
            adjustment_id=adj1_res["手工调账单号"],
            posting_date="2026-12-22",
        ).return_value
        _assert_pure_chinese_result_dict(post1)

        # 再次对已过账调账单的审批单重复核销也必须幂等安全（不可错误作废已过账单据）
        app1_again = compliance.services.invoke(
            dom.FiAccountingService, "apply_approval_receipt", item_id=rev1["总监审批工单号"]
        ).return_value
        _assert_pure_chinese_result_dict(app1_again)
        assert gl.objects(dom.FiManualAdjustment).get(adj1_res["手工调账单号"]).status == "POSTED"

        # 内审预警工单：operation 必须为纯中文，且标签不含英文类名
        alt_res = compliance.services.invoke(
            dom.FiAccountingService,
            "raise_compliance_alert",
            company_code="CN10",
            alert_type="SOD_CONFLICT",
            ref_doc_id=adj2_res["手工调账单号"],
            detail_note="跨期未签合同大额调账已被财务总监驳回留痕",
            auditor_assignee_actor_id="organ:auditor_sun",
        ).return_value
        _assert_pure_chinese_result_dict(alt_res)
        alt_wi = compliance.objects(dom.FiComplianceAlertWorkItem).get(alt_res["合规预警工单号"])
        assert alt_wi.operation == "外审合规预警阅知"
        alt_lbl = format_object_label(dom.FiComplianceAlertWorkItem, alt_wi.to_dict(), {})
        assert "FiComplianceRole" not in alt_lbl and "ExternalAuditTerminal" not in alt_lbl

        # 3) 关账结果与已关账期间下拉标签（严禁暴露 human:period_zhou 与英文键名）
        close_res = officer.services.invoke(
            dom.FiAccountingService, "close_accounting_period", period_id=ctx["prd"]
        ).return_value
        _assert_pure_chinese_result_dict(close_res)
        assert close_res["期间状态"] == "已关账（不可逆）"
        assert close_res["关账操作人"] == "周岚"

        prd_closed = officer.objects(dom.FiPeriodControl).get(ctx["prd"])
        lbl_closed = format_object_label(dom.FiPeriodControl, prd_closed.to_dict(), {})
        assert "已关账" in lbl_closed and "周岚" in lbl_closed
        assert "human:" not in lbl_closed and "period_zhou" not in lbl_closed

        tb_closed = officer.objects(dom.FiTrialBalance).get(close_res["关账试算快照编号"])
        lbl_tb = format_object_label(dom.FiTrialBalance, tb_closed.to_dict(), {})
        assert "周岚" in lbl_tb and "human:" not in lbl_tb
    finally:
        rt.close()


# =====================================================================
# 4. P1-3: 全量表单参数与回执字段主标题 ≤ 16 字门禁（杜绝硬截断）
# =====================================================================
def test_r1_p1_all_form_and_receipt_labels_within_16_char_ui_budget() -> None:
    def _clean_title(desc: str) -> str:
        head = re.split(r"[：:。，,\n]", desc or "")[0]
        return re.sub(r"[（(][^）)]*[）)]?", "", head).strip()

    offenders: list[str] = []
    for aname, aspec in dom.erp_fi_co.actions.items():
        props = (aspec.json_schema().get("properties") or {})
        for pname, prop in props.items():
            desc = str(prop.get("description") or "")
            cleaned = _clean_title(desc)
            if len(cleaned) > 16:
                offenders.append(f"{aname}.{pname}: {cleaned!r} ({len(cleaned)}字)")

    for sname, sspec in dom.erp_fi_co.services.items():
        for oname, ospec in sspec.operations.items():
            props = (ospec.input_schema().get("properties") or {})
            for pname, prop in props.items():
                desc = str(prop.get("description") or "")
                cleaned = _clean_title(desc)
                if len(cleaned) > 16:
                    offenders.append(f"{sname}.{oname}.{pname}: {cleaned!r} ({len(cleaned)}字)")

    for vcls in (dom.CfoApprovalReceipt, dom.ComplianceAlertReceipt):
        for fname, finfo in vcls.model_fields.items():
            cleaned = _clean_title(str(finfo.description or ""))
            if len(cleaned) > 16:
                offenders.append(f"{vcls.__name__}.{fname}: {cleaned!r} ({len(cleaned)}字)")

    assert not offenders, "存在会被前端 16 字上限硬截断的表单/回执标签:\n" + "\n".join(offenders)


# =====================================================================
# 5. P2-1 & P2-2: 岗位去 SoD 缩写 + 往来未清项剩余余额前置首屏可视
# =====================================================================
def test_r1_p2_compliance_role_pure_chinese_and_open_item_balance_column_front() -> None:
    role_doc = (dom.FiComplianceRole.__doc__ or "").strip()
    assert role_doc.startswith("内审与职责分离合规官")
    assert "SoD" not in role_doc

    oi_fields = list(dom.FiOpenItem.__oo_fields__.keys())
    # status 列会被表格渲染器自动提至第 2 列，remaining_amount 须落在前 8 列以确保 1440px 视口直接可见
    assert oi_fields.index("remaining_amount") <= 7, f"remaining_amount 排位过靠后: {oi_fields}"
