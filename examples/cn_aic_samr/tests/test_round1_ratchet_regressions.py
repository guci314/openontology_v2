"""第 1 轮黑盒验收与 Meta-Auditor 永久防回归棘轮测试（覆盖 P0-1、P1-1~P1-4、P2-1/P2-2/P2-4 与负向分支）。"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import re

import pytest

from examples.cn_aic_samr.domain import cn_aic_samr_domain as dom
from examples.cn_aic_samr.runtime import build_reconciliation_probe, build_runtime
from openontology import Actor
from openontology.errors import InvariantError
from openontology.mcp.m0_tools import create_m0_mcp_server
from openontology.runtime.falsifier import DifferentialFalsifier

RUNTIME_FILE = Path(__file__).resolve().parents[1] / "runtime" / "cn_aic_samr_runtime.py"
_ASCII_IDENT_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.:-]*$")


def _actor(role: str, actor_id: str) -> Actor:
    return Actor(actor_id=actor_id, role=role)


def _complete_verify(rt, *, item_id: str, legal_rep_actor_id: str) -> None:
    rep = rt.osdk(Actor(actor_id=legal_rep_actor_id, role="LegalRepTerminal"))
    rep.work_items.start(item_id)
    rep.work_items.complete(
        item_id,
        resolution="法定代表人实名核验通过",
        result_payload={"verified": True, "verify_note": "本人核对确认"},
    )


def _establish_free_text(
    rt,
    *,
    company_name: str,
    legal_representative: str,
    legal_rep_actor_id: str = "organ:legal_rep_lin",
    capital: Decimal = Decimal("100.00"),
    decision_no: str = "京市监设准〔2026〕R2-01号",
) -> dict[str, object]:
    intake = rt.osdk(_actor("RegistrationIntakeRole", "human:intake_lin"))
    approval = rt.osdk(_actor("RegistrationApprovalRole", "human:approval_zhou"))
    sub = intake.services.invoke(
        dom.SamrRegistryService,
        "submit_establishment_application",
        company_name=company_name,
        legal_representative=legal_representative,
        legal_rep_id_no="110108198605121234",
        legal_rep_phone="13800138111",
        legal_rep_actor_id=legal_rep_actor_id,
        registered_capital=capital,
        shareholders=[
            dom.ShareholderContributionInput(shareholder_name=legal_representative, subscribed_capital=capital)
        ],
    ).return_value
    _complete_verify(rt, item_id=sub["verify_item_id"], legal_rep_actor_id=legal_rep_actor_id)
    intake.services.invoke(dom.SamrRegistryService, "complete_intake_review", app_id=sub["app_id"])
    return approval.services.invoke(
        dom.SamrRegistryService,
        "approve_registration",
        app_id=sub["app_id"],
        decision_no=decision_no,
    ).return_value


def test_ratchet_p0_1_and_p1_4_free_text_company_and_legal_rep_inputs(tmp_path: Path) -> None:
    """[P0-1 / P1-4 / P2-4(a)(b)] 拟设立企业名称与法定代表人姓名须为自由文本框，且设立申请单不露无关注销按钮。"""
    db_file = tmp_path / "ratchet_p0.sqlite3"
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "sessions.json")
    try:
        sid_in = srv.call_tool(
            "open_session",
            {
                "runtime_module": str(RUNTIME_FILE),
                "mode": "live",
                "db_path": str(db_file),
                "surface": "role",
                "role": "RegistrationIntakeRole",
                "actor_id": "human:intake_lin",
                "emit_cards": True,
            },
        )["data"]["session_id"]
        sid_ap = srv.call_tool(
            "open_session",
            {
                "runtime_module": str(RUNTIME_FILE),
                "mode": "live",
                "db_path": str(db_file),
                "surface": "role",
                "role": "RegistrationApprovalRole",
                "actor_id": "human:approval_zhou",
                "emit_cards": True,
            },
        )["data"]["session_id"]
        sid_mb = srv.call_tool(
            "open_session",
            {
                "runtime_module": str(RUNTIME_FILE),
                "mode": "live",
                "db_path": str(db_file),
                "surface": "mailbox",
                "role": "LegalRepTerminal",
                "actor_id": "organ:legal_rep_lin",
                "emit_cards": True,
            },
        )["data"]["session_id"]

        # 1) 设立登记表单：拟设立企业名称与法定代表人姓名严禁绑定 __actor__ 下拉框或枚举
        est_form = srv.call_tool(
            "dry_run_action",
            {
                "session_id": sid_in,
                "action": "SamrRegistryService.submit_establishment_application",
                "form_only": True,
            },
        )["data"]["card"]["payload"]["input_schema"]
        est_props = est_form["properties"]
        for free_field in ("company_name", "legal_representative"):
            assert free_field in est_props
            assert est_props[free_field].get("x-oo-ref-entity") is None, f"{free_field} 误绑人员下拉框"
            assert "x-oo-options" not in est_props[free_field], f"{free_field} 误注入固定下拉选项"
            assert "enum" not in est_props[free_field]
        # 单位「万元」不使用易被剥离的末尾括号，确保表单与表头始终展示单位
        assert "万元" in est_props["registered_capital"]["description"]
        assert "（" not in est_props["registered_capital"]["description"]
        sh_def = est_form["$defs"]["ShareholderContributionInput"]["properties"]
        assert "万元" in sh_def["subscribed_capital"]["description"]
        assert "（" not in sh_def["subscribed_capital"]["description"]

        # 2) 变更登记表单：变更后法定代表人姓名须为自由文本，变更类型须为纯中文枚举
        chg_form = srv.call_tool(
            "dry_run_action",
            {
                "session_id": sid_in,
                "action": "SamrRegistryService.submit_change_application",
                "form_only": True,
            },
        )["data"]["card"]["payload"]["input_schema"]["properties"]
        assert chg_form["new_legal_representative"].get("x-oo-ref-entity") is None
        assert "x-oo-options" not in chg_form["new_legal_representative"]
        assert chg_form["change_type"]["enum"] == ["法定代表人变更", "注册资本变更"]

        # 3) 使用真实合规企业全称与自由录入法定代表人姓名（非预置三人）完整走通设立至初审通过
        r_sub = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_in,
                "action": "SamrRegistryService.submit_establishment_application",
                "params": {
                    "company_name": "北京中科星河量子科技有限公司",
                    "legal_representative": "王建国",
                    "legal_rep_id_no": "110108198605121234",
                    "legal_rep_phone": "13800138111",
                    "legal_rep_actor_id": "organ:legal_rep_lin",
                    "registered_capital": "200.00",
                    "shareholders": [
                        {"shareholder_name": "王建国", "subscribed_capital": "120.00"},
                        {"shareholder_name": "星河产投合伙企业", "subscribed_capital": "80.00"},
                    ],
                },
            },
        )
        assert r_sub["ok"], r_sub
        app_id = r_sub["data"]["result"]["return_value"]["app_id"]
        wi_id = r_sub["data"]["result"]["return_value"]["verify_item_id"]

        # 检查外部实名终端待办卡片：股东出资明细为纯中文可读摘要（非原始 JSON 数组），operation 为纯中文
        mb_card = srv.call_tool("get_role_handbook", {"session_id": sid_mb})["data"]["card"]
        wi_card = next(it for it in mb_card["payload"]["inbox"]["items"] if it["item_id"] == wi_id)
        assert isinstance(wi_card["payload"]["股东出资明细"], str)
        assert "王建国（认缴 120.00 万元）" in wi_card["payload"]["股东出资明细"]
        assert not _ASCII_IDENT_RE.match(wi_card["operation"])

        # 完成实名核验与初审送审
        srv.call_tool("work_items", {"session_id": sid_mb, "op": "start", "item_id": wi_id})
        srv.call_tool(
            "work_items",
            {
                "session_id": sid_mb,
                "op": "complete",
                "item_id": wi_id,
                "resolution": "本人确认设立登记信息属实",
                "result_payload": {"verified": True, "verify_note": "已核验"},
            },
        )
        srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_in,
                "action": "SamrRegistryService.complete_intake_review",
                "params": {"app_id": app_id},
            },
        )

        # 4) [P2-4(b) & 冗余字段] 核准发照岗查看「设立登记」申请单详情：不得露出无关的「核准注销登记」按钮，且变更前注册资本为空
        app_detail = srv.call_tool(
            "query_objects",
            {"session_id": sid_ap, "entity": "RegistrationApplication", "where": {"app_id": app_id}},
        )["data"]["card"]["payload"]
        avail_actions = {a["action"] for a in app_detail["available_actions"]}
        assert "SamrRegistryService.approve_registration" in avail_actions
        assert "SamrRegistryService.approve_deregistration" not in avail_actions
        prev_cap = next(f["value"] for f in app_detail["fields"] if f["name"] == "previous_registered_capital")
        assert prev_cap is None

        # 5) 核准发照并验证主档精确落库真实企业全称与自由录入法定代表人姓名
        r_ok = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_ap,
                "action": "SamrRegistryService.approve_registration",
                "params": {"app_id": app_id, "decision_no": "京市监设准〔2026〕9001号"},
            },
        )
        assert r_ok["ok"], r_ok
        subj_id = r_ok["data"]["result"]["return_value"]["subject_id"]
        ent_card = srv.call_tool(
            "query_objects",
            {"session_id": sid_ap, "entity": "EnterpriseSubject", "where": {"subject_id": subj_id}},
        )["data"]["items"][0]
        assert ent_card["enterprise_name"] == "北京中科星河量子科技有限公司"
        assert ent_card["legal_rep_name"] == "王建国"
    finally:
        srv.session_manager.close_all()


def test_ratchet_p1_2_nontax_fine_settlement_hard_voucher_gate_and_paths(tmp_path: Path) -> None:
    """[P1-2] 非税核销确认框默认不勾选、查无凭证与在途扣划硬拦截、挂起转部分核销再全额结清及双世界对账零差额。"""
    db_file = tmp_path / "ratchet_p1_2.sqlite3"
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "sessions.json")
    try:
        sid_fin = srv.call_tool(
            "open_session",
            {
                "runtime_module": str(RUNTIME_FILE),
                "mode": "live",
                "db_path": str(db_file),
                "surface": "role",
                "role": "FineSettlementRole",
                "actor_id": "human:finance_sun",
                "emit_cards": True,
            },
        )["data"]["session_id"]
        settle_card = srv.call_tool(
            "dry_run_action",
            {
                "session_id": sid_fin,
                "action": "SamrRegistryService.settle_penalty_fine",
                "form_only": True,
            },
        )["data"]["card"]["payload"]
        assert settle_card["requires_confirm"] is True
        rc_prop = settle_card["input_schema"]["properties"]["reconciled_confirmed"]
        assert rc_prop["default"] is False, "高危资金核销确认框严禁默认勾选"
        assert len(rc_prop["description"]) <= 16, "确认框标签不应超过 16 字避免截断"
    finally:
        srv.session_manager.close_all()

    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        enforce = rt.osdk(_actor("EnforcementOfficerRole", "human:enforce_zheng"))
        legal = rt.osdk(_actor("LegalSupervisionRole", "human:legal_shen"))
        finance = rt.osdk(_actor("FineSettlementRole", "human:finance_sun"))
        public_sdk = rt.osdk(Actor(actor_id="public:payer", role="__public__", unmasked=False))

        est = _establish_free_text(
            rt,
            company_name="上海沪江医疗器械股份有限公司",
            legal_representative="周海峰",
            decision_no="沪市监设准〔2026〕01号",
        )
        subj_id = est["subject_id"]
        pen_id = enforce.services.invoke(
            dom.SamrRegistryService,
            "draft_administrative_penalty",
            subject_id=subj_id,
            decision_no="沪市监罚字〔2026〕5001号",
            violation_fact="未按规定明示医疗器械注册证编号",
            fine_principal=Decimal("50000.00"),
        ).return_value["penalty_id"]
        legal.services.invoke(dom.SamrRegistryService, "approve_administrative_penalty", penalty_id=pen_id)

        # 路径 1：查无非税凭证 -> 查询返回未查得且核销硬拦截 -> 挂起待对账
        q_empty = finance.call_readonly_service(
            dom.NonTaxPaymentApi,
            "query_payment_voucher",
            decision_no="沪市监罚字〔2026〕5001号",
            payment_code="NTX-FAKE-0001",
        )
        assert q_empty.matched is False and "未查询到" in q_empty.voucher_status
        with pytest.raises(InvariantError) as exc_nf:
            finance.services.invoke(
                dom.SamrRegistryService,
                "settle_penalty_fine",
                penalty_id=pen_id,
                payment_code="NTX-FAKE-0001",
                paid_amount=Decimal("50000.00"),
                reconciled_confirmed=True,
            )
        assert exc_nf.value.code == "NONTAX_VOUCHER_NOT_FOUND"

        # 路径 2：银行已扣划清算在途（PENDING_CLEARING）-> 严禁提前核销 -> 置为待非税对账挂起 -> 国库确认到账后部分核销
        public_sdk.services.invoke(
            dom.PublicCreditPortal,
            "pay_administrative_fine",
            decision_no="沪市监罚字〔2026〕5001号",
            paid_amount=Decimal("20000.00"),
            payment_code="NTX-5001-P1",
            bank_channel="代收银行清算在途",
        )
        q_pending = finance.call_readonly_service(
            dom.NonTaxPaymentApi,
            "query_payment_voucher",
            decision_no="沪市监罚字〔2026〕5001号",
            payment_code="NTX-5001-P1",
        )
        assert q_pending.matched is False and "待对账" in q_pending.voucher_status
        with pytest.raises(InvariantError) as exc_pend:
            finance.services.invoke(
                dom.SamrRegistryService,
                "settle_penalty_fine",
                penalty_id=pen_id,
                payment_code="NTX-5001-P1",
                paid_amount=Decimal("20000.00"),
                reconciled_confirmed=True,
            )
        assert exc_pend.value.code == "NONTAX_VOUCHER_PENDING_CLEARING"

        finance.services.invoke(dom.SamrRegistryService, "mark_fine_reconciliation_pending", penalty_id=pen_id)
        assert finance.objects(dom.AdministrativePenalty).get(pen_id).status == "RECONCILING"

        # 国库清算确认到账 -> 篡改金额拦截 -> 精准金额部分核销（RECONCILING -> PARTIALLY_PAID）
        public_sdk.services.invoke(
            dom.PublicCreditPortal,
            "pay_administrative_fine",
            decision_no="沪市监罚字〔2026〕5001号",
            paid_amount=Decimal("20000.00"),
            payment_code="NTX-5001-P1",
            bank_channel="财政非税国库直连渠道",
        )
        with pytest.raises(InvariantError) as exc_amt:
            finance.services.invoke(
                dom.SamrRegistryService,
                "settle_penalty_fine",
                penalty_id=pen_id,
                payment_code="NTX-5001-P1",
                paid_amount=Decimal("50000.00"),
                reconciled_confirmed=True,
            )
        assert exc_amt.value.code == "NONTAX_AMOUNT_MISMATCH"

        finance.services.invoke(
            dom.SamrRegistryService,
            "settle_penalty_fine",
            penalty_id=pen_id,
            payment_code="NTX-5001-P1",
            paid_amount=Decimal("20000.00"),
            reconciled_confirmed=True,
        )
        assert finance.objects(dom.AdministrativePenalty).get(pen_id).status == "PARTIALLY_PAID"
        assert finance.objects(dom.EnterpriseSubject).get(subj_id).outstanding_fine_amount == Decimal("30000.00")

        # 路径 3：补缴剩余 30,000 元 -> 全额核销结清（PARTIALLY_PAID -> SETTLED）
        public_sdk.services.invoke(
            dom.PublicCreditPortal,
            "pay_administrative_fine",
            decision_no="沪市监罚字〔2026〕5001号",
            paid_amount=Decimal("30000.00"),
            payment_code="NTX-5001-P2",
            bank_channel="财政非税国库直连渠道",
        )
        finance.services.invoke(
            dom.SamrRegistryService,
            "settle_penalty_fine",
            penalty_id=pen_id,
            payment_code="NTX-5001-P2",
            paid_amount=Decimal("30000.00"),
            reconciled_confirmed=True,
        )
        assert finance.objects(dom.AdministrativePenalty).get(pen_id).status == "SETTLED"
        assert finance.objects(dom.EnterpriseSubject).get(subj_id).outstanding_fine_amount == Decimal("0.00")

        rep = DifferentialFalsifier().evaluate(
            rt, probe=build_reconciliation_probe(rt), run_bfs_exploration=False, run_adversarial=False
        )
        assert rep.verdict == "CORROBORATED", f"双世界对账异常: {rep.counterexamples}"
        assert not rep.coverage.outbox_failures
        assert not rep.coverage.homomorphism_mismatches
    finally:
        rt.close()


def test_ratchet_p1_1_p1_3_p2_1_p2_2_chinese_cards_outbox_receipts_and_public_portal(tmp_path: Path) -> None:
    """[P1-1 / P1-3 / P2-1 / P2-2] 纯中文待办/外发指令/回执标签、年报年份无千分位、公开名录列紧凑无裁切。"""
    db_file = tmp_path / "ratchet_zh.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        credit = rt.osdk(_actor("CreditSupervisionRole", "human:credit_wu"))
        enforce = rt.osdk(_actor("EnforcementOfficerRole", "human:enforce_zheng"))
        legal_shen = rt.osdk(_actor("LegalSupervisionRole", "human:legal_shen"))

        est = _establish_free_text(
            rt,
            company_name="深圳华创半导体设备有限公司",
            legal_representative="林志远",
            decision_no="深市监设准〔2026〕01号",
        )
        subj_id, uscc = est["subject_id"], est["uscc"]

        # 年报公示：报告年度为字符串「2025年」（杜绝 2,025 千分位逗号）
        rep_rec = credit.services.invoke(
            dom.SamrRegistryService, "file_annual_report", subject_id=subj_id, report_year=2025
        ).return_value
        assert rep_rec["report_year"] == "2025年"
        assert rep_rec["status"] == "已公示"

        # 处罚与黑名单待办：operation 全中文，无英文动作名；黑名单回执状态精准为「已列入黑名单」
        pen_rec = enforce.services.invoke(
            dom.SamrRegistryService,
            "draft_administrative_penalty",
            subject_id=subj_id,
            decision_no="深市监罚字〔2026〕001号",
            violation_fact="严重违法生产不合格芯片封装材料",
            fine_principal=Decimal("60000.00"),
            recommends_revocation=True,
        ).return_value
        pen_wi = legal_shen.objects(dom.SamrLegalReviewWorkItem).get(pen_rec["review_item_id"])
        assert pen_wi.operation == "行政处罚法制审核"
        legal_shen.services.invoke(
            dom.SamrRegistryService, "approve_administrative_penalty", penalty_id=pen_rec["penalty_id"]
        )

        blk_rec = credit.services.invoke(
            dom.SamrRegistryService,
            "propose_blacklist",
            subject_id=subj_id,
            decision_no="深严违列〔2026〕001号",
            reason="达到严重违法失信名单列入条件",
        ).return_value
        blk_wi = legal_shen.objects(dom.SamrLegalReviewWorkItem).get(blk_rec["review_item_id"])
        assert blk_wi.operation == "失信黑名单法制审核"
        blk_ok = legal_shen.services.invoke(
            dom.SamrRegistryService, "approve_blacklist_listing", blacklist_id=blk_rec["blacklist_id"]
        ).return_value
        assert blk_ok["status"] == "已列入黑名单"
        assert blk_ok["blacklist_status"] == "严重违法失信黑名单"
    finally:
        rt.close()

    # 通过 M0 工作台卡片检验公开服务台卡片与吊销预演卡片纯中文化
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "sessions.json")
    try:
        sid_pub = srv.call_tool(
            "open_session",
            {
                "runtime_module": str(RUNTIME_FILE),
                "mode": "live",
                "db_path": str(db_file),
                "surface": "public",
                "role": "__public__",
                "emit_cards": True,
            },
        )["data"]["session_id"]
        sid_ap = srv.call_tool(
            "open_session",
            {
                "runtime_module": str(RUNTIME_FILE),
                "mode": "live",
                "db_path": str(db_file),
                "surface": "role",
                "role": "RegistrationApprovalRole",
                "actor_id": "human:approval_zhou",
                "emit_cards": True,
            },
        )["data"]["session_id"]

        # 1) 公开名录：紧凑 ≤10 列防止 1440px 右侧裁切
        dir_res = srv.call_tool(
            "call_readonly_service",
            {
                "session_id": sid_pub,
                "service": "PublicCreditPortal",
                "operation": "list_public_enterprises",
                "params": {},
            },
        )
        rows = dir_res["data"]["result"]
        assert len(rows) == 1 and len(rows[0]) <= 10

        # 2) 公开信用档案：年报报告年度为「2025年」（非整数 2025）
        cr_res = srv.call_tool(
            "call_readonly_service",
            {
                "session_id": sid_pub,
                "service": "PublicCreditPortal",
                "operation": "query_enterprise_credit",
                "params": {"subject_ref": uscc},
            },
        )
        assert cr_res["data"]["result"]["年度报告公示"][0]["报告年度"] == "2025年"

        # 3) 对外公开状态核验卡片：5 个返回字段标签全中文且明确解释黑名单存续企业准入受限语义
        vs_card = srv.call_tool(
            "call_readonly_service",
            {
                "session_id": sid_pub,
                "service": "StdAttestationRegistryService",
                "operation": "verify_standing",
                "params": {"subject_ref": uscc},
            },
        )["data"]["card"]["payload"]
        for k in ("subject_ref", "standing", "active", "issuer_org", "details"):
            lbl = vs_card["return_field_labels"].get(k, "")
            assert lbl and any("\u4e00" <= ch <= "\u9fff" for ch in lbl), f"缺少中文标签: {k}"
        assert "商事信用准入" in vs_card["return_field_labels"]["active"]
        assert vs_card["return_value"]["details"]["登记状态"] == "存续"
        assert "存续" in vs_card["return_value"]["details"]["准入资格说明"]

        # 4) 吊销预演卡片：执行结果全部字段有中文标签且无英文状态，外发指令 license_action 为纯中文
        dry_rev = srv.call_tool(
            "dry_run_action",
            {
                "session_id": sid_ap,
                "action": "SamrRegistryService.revoke_business_license",
                "params": {
                    "subject_id": subj_id,
                    "penalty_id": pen_rec["penalty_id"],
                    "reason": "依法吊销营业执照",
                },
            },
        )["data"]["card"]["payload"]
        for k in dry_rev["return_value"]:
            lbl = dry_rev["return_field_labels"].get(k, "")
            assert lbl and any("\u4e00" <= ch <= "\u9fff" for ch in lbl), f"吊销回执缺少中文标签: {k}"
        assert dry_rev["return_value"]["status"] == "已吊销"
        lic_call = next(c for c in dry_rev["staged_outbox"] if c["operation"] == "issue_or_update_license")
        assert lic_call["params"]["license_action"] == "吊销营业执照"
    finally:
        srv.session_manager.close_all()


def test_ratchet_negative_branches_and_full_deregistration_lifecycle(tmp_path: Path) -> None:
    """覆盖 Meta-Auditor 要求补测的全部负向驳回/撤案/年报更正分支及完整存续至已注销生命周期。"""
    db_file = tmp_path / "ratchet_neg.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        intake = rt.osdk(_actor("RegistrationIntakeRole", "human:intake_lin"))
        approval = rt.osdk(_actor("RegistrationApprovalRole", "human:approval_zhou"))
        credit = rt.osdk(_actor("CreditSupervisionRole", "human:credit_wu"))
        enforce = rt.osdk(_actor("EnforcementOfficerRole", "human:enforce_zheng"))
        finance = rt.osdk(_actor("FineSettlementRole", "human:finance_sun"))
        legal_shen = rt.osdk(_actor("LegalSupervisionRole", "human:legal_shen"))
        legal_han = rt.osdk(_actor("LegalSupervisionRole", "human:legal_han"))
        public_sdk = rt.osdk(Actor(actor_id="public:payer", role="__public__", unmasked=False))

        # 1) 设立退回补正 -> 驳回申请（自动取消待办）
        sub_rej = intake.services.invoke(
            dom.SamrRegistryService,
            "submit_establishment_application",
            company_name="补正驳回样本科技有限公司",
            legal_representative="李强",
            legal_rep_id_no="110105199001012222",
            legal_rep_phone="13900139000",
            legal_rep_actor_id="organ:legal_rep_chen",
            registered_capital=Decimal("50.00"),
            shareholders=[dom.ShareholderContributionInput(shareholder_name="李强", subscribed_capital=Decimal("50.00"))],
        ).return_value
        intake.services.invoke(
            dom.SamrRegistryService,
            "request_supplement",
            app_id=sub_rej["app_id"],
            supplement_notice="请补充住所使用证明",
        )
        assert intake.objects(dom.RegistrationApplication).get(sub_rej["app_id"]).status == "SUPPLEMENT_REQUIRED"
        intake.services.invoke(
            dom.SamrRegistryService,
            "reject_registration_application",
            app_id=sub_rej["app_id"],
            reason="逾期未提交补正材料，不予登记",
        )
        assert intake.objects(dom.RegistrationApplication).get(sub_rej["app_id"]).status == "REJECTED"
        assert intake.objects(dom.SamrIdentityVerifyWorkItem).get(sub_rej["verify_item_id"]).status == "CANCELLED"

        # 2) 新设市场主体 -> 年报公示与更正公示
        est = _establish_free_text(
            rt,
            company_name="杭州钱塘数智科技有限公司",
            legal_representative="张敏",
            decision_no="杭市监设准〔2026〕01号",
        )
        subj_id = est["subject_id"]
        anr = credit.services.invoke(
            dom.SamrRegistryService, "file_annual_report", subject_id=subj_id, report_year=2025
        ).return_value
        credit.services.invoke(dom.SamrRegistryService, "rectify_annual_report", report_id=anr["report_id"])
        assert credit.objects(dom.AnnualReport).get(anr["report_id"]).status == "RECTIFIED"

        # 3) 法制审核撤销行政处罚案件（PENDING_LEGAL_REVIEW -> REVOKED_CASE 且待办置为 REJECTED）
        pen_cancel = enforce.services.invoke(
            dom.SamrRegistryService,
            "draft_administrative_penalty",
            subject_id=subj_id,
            decision_no="杭市监罚字〔2026〕撤01号",
            violation_fact="初步疑点经核查不构成违法",
            fine_principal=Decimal("10000.00"),
        ).return_value
        legal_shen.services.invoke(
            dom.SamrRegistryService,
            "revoke_administrative_penalty",
            penalty_id=pen_cancel["penalty_id"],
            reason="证据不足，法制审核决定撤销立案",
        )
        assert legal_shen.objects(dom.AdministrativePenalty).get(pen_cancel["penalty_id"]).status == "REVOKED_CASE"
        assert legal_shen.objects(dom.SamrLegalReviewWorkItem).get(pen_cancel["review_item_id"]).status == "REJECTED"

        # 4) 法制审核不予列入严重违法失信名单（PENDING_LEGAL_REVIEW -> REJECTED）
        blk_rej = credit.services.invoke(
            dom.SamrRegistryService,
            "propose_blacklist",
            subject_id=subj_id,
            decision_no="杭严违列〔2026〕不予01号",
            reason="一般轻微违规不达严重失信标准",
        ).return_value
        legal_shen.services.invoke(
            dom.SamrRegistryService,
            "reject_blacklist_listing",
            blacklist_id=blk_rej["blacklist_id"],
            reason="未达到严重违法失信列入法定门槛，不予列入",
        )
        assert legal_shen.objects(dom.BlacklistRecord).get(blk_rej["blacklist_id"]).status == "REJECTED"
        assert legal_shen.objects(dom.SamrLegalReviewWorkItem).get(blk_rej["review_item_id"]).status == "REJECTED"

        # 5) 生效处罚阻断注销 -> 缴清罚款 -> 列入黑名单 -> 信用修复复核驳回（维持 LISTED） -> 二次异人复核准予修复 -> 注销全闭环
        pen_real = enforce.services.invoke(
            dom.SamrRegistryService,
            "draft_administrative_penalty",
            subject_id=subj_id,
            decision_no="杭市监罚字〔2026〕002号",
            violation_fact="夸大产品功效宣传",
            fine_principal=Decimal("30000.00"),
        ).return_value["penalty_id"]
        legal_shen.services.invoke(dom.SamrRegistryService, "approve_administrative_penalty", penalty_id=pen_real)

        with pytest.raises(InvariantError) as exc_dereg_fine:
            intake.services.invoke(
                dom.SamrRegistryService,
                "submit_deregistration_application",
                subject_id=subj_id,
                legal_rep_actor_id="organ:legal_rep_lin",
            )
        assert exc_dereg_fine.value.code == "UNPAID_FINE_BLOCKS_DEREGISTER"

        public_sdk.services.invoke(
            dom.PublicCreditPortal,
            "pay_administrative_fine",
            decision_no="杭市监罚字〔2026〕002号",
            paid_amount=Decimal("30000.00"),
            payment_code="NTX-HZ-002",
        )
        # 已有实缴凭证的处罚案件严禁直接撤销
        with pytest.raises(InvariantError) as exc_rev_vch:
            legal_shen.services.invoke(
                dom.SamrRegistryService,
                "revoke_administrative_penalty",
                penalty_id=pen_real,
                reason="企图撤销已缴款处罚",
            )
        assert exc_rev_vch.value.code == "PENALTY_HAS_NONTAX_VOUCHER"

        finance.services.invoke(
            dom.SamrRegistryService,
            "settle_penalty_fine",
            penalty_id=pen_real,
            payment_code="NTX-HZ-002",
            paid_amount=Decimal("30000.00"),
            reconciled_confirmed=True,
        )

        # 列入黑名单 -> 提交信用修复 -> 同人驳回被拦 -> 异人韩明远驳回维持 LISTED -> 再次提交并准予修复
        blk_live = credit.services.invoke(
            dom.SamrRegistryService,
            "propose_blacklist",
            subject_id=subj_id,
            decision_no="杭严违列〔2026〕002号",
            reason="屡教不改严重侵害消费者权益",
        ).return_value["blacklist_id"]
        legal_shen.services.invoke(dom.SamrRegistryService, "approve_blacklist_listing", blacklist_id=blk_live)
        rep1 = credit.services.invoke(
            dom.SamrRegistryService,
            "submit_credit_repair",
            blacklist_id=blk_live,
            violation_rectified=True,
            remediation_summary="首次提交整改报告",
            assignee_actor_id="human:legal_han",
        ).return_value
        assert legal_han.objects(dom.SamrCreditRepairWorkItem).get(rep1["repair_item_id"]).operation == "严重违法失信信用修复复核"
        with pytest.raises(InvariantError) as exc_same_rej:
            legal_shen.services.invoke(
                dom.SamrRegistryService,
                "reject_credit_repair",
                blacklist_id=blk_live,
                reason="原列入复核人越权驳回",
            )
        assert exc_same_rej.value.code == "CREDIT_REPAIR_SAME_REVIEWER"

        legal_han.services.invoke(
            dom.SamrRegistryService,
            "reject_credit_repair",
            blacklist_id=blk_live,
            reason="整改凭证尚不完备，维持严重违法失信黑名单",
        )
        assert legal_han.objects(dom.BlacklistRecord).get(blk_live).status == "LISTED"
        assert legal_han.objects(dom.SamrCreditRepairWorkItem).get(rep1["repair_item_id"]).status == "REJECTED"

        credit.services.invoke(
            dom.SamrRegistryService,
            "submit_credit_repair",
            blacklist_id=blk_live,
            violation_rectified=True,
            remediation_summary="补充全部整改凭证并经核查属实",
            assignee_actor_id="human:legal_han",
        )
        legal_han.services.invoke(
            dom.SamrRegistryService,
            "approve_credit_repair",
            blacklist_id=blk_live,
            repair_decision_no="杭信修〔2026〕002号",
        )

        # 完整存续 -> 已注销闭环
        dereg = intake.services.invoke(
            dom.SamrRegistryService,
            "submit_deregistration_application",
            subject_id=subj_id,
            legal_rep_actor_id="organ:legal_rep_lin",
        ).return_value
        _complete_verify(rt, item_id=dereg["verify_item_id"], legal_rep_actor_id="organ:legal_rep_lin")
        intake.services.invoke(dom.SamrRegistryService, "complete_intake_review", app_id=dereg["app_id"])
        term = approval.services.invoke(
            dom.SamrRegistryService,
            "approve_deregistration",
            app_id=dereg["app_id"],
            decision_no="杭市监注准〔2026〕01号",
        ).return_value
        assert term["status"] == "已注销"
        assert approval.objects(dom.EnterpriseSubject).get(subj_id).status == "DEREGISTERED"

        rep = DifferentialFalsifier().evaluate(
            rt, probe=build_reconciliation_probe(rt), run_bfs_exploration=False, run_adversarial=True
        )
        assert rep.verdict == "CORROBORATED", f"双世界对账失败: {rep.counterexamples}"
        assert not rep.coverage.outbox_failures
        assert not rep.coverage.homomorphism_mismatches
        assert rep.adversarial_escapes == 0
    finally:
        rt.close()
