"""第 3 轮黑盒验收与 Meta-Auditor 永久防回归棘轮测试。

覆盖本轮修复的全部感官中文化、待办联动闭环、按状态按钮显隐、非税在途流程指引与宽表紧凑度契约：
1. [感官中文化破防项] 法制审核监督待办（列表/详情/企业主档关联子表）的「法制审核事项类别」全量中文化，杜绝 BLACKLIST/PENALTY 裸露；
2. [Meta-Auditor 盲区 1 联动闭环] 二道防线在待办中直接「驳回/完成」法制审核监督待办及驳回信用修复复核待办，自动联动处罚与黑名单正式业务服务并保持双世界零差额；
3. [P2-2 & P2-3① / Meta-Auditor 盲区 2] 未下达/未结清处罚详情页隐藏「退还非税超缴差额」按钮、工作台入口保留且仅筛选已结清案件；银行在途扣划凭证详情与拦截提示明确给出国库直连确认入口指引；完整验证国库直连一次性直缴与超缴退付；
4. [P2-3② / Meta-Auditor 盲区 3] 市场主体主档与登记申请单表头与列序紧凑优化防 1440×900 裁切；完整覆盖「待补正→初审通过→核准否决驳回」及法定代表人变更公开台联动。
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from examples.cn_aic_samr.domain import cn_aic_samr_domain as dom
from examples.cn_aic_samr.runtime import build_reconciliation_probe, build_runtime
from openontology import Actor
from openontology.errors import InvariantError
from openontology.mcp.m0_tools import create_m0_mcp_server
from openontology.runtime.falsifier import DifferentialFalsifier

RUNTIME_FILE = Path(__file__).resolve().parents[1] / "runtime" / "cn_aic_samr_runtime.py"


def _actor(role: str, actor_id: str) -> Actor:
    return Actor(actor_id=actor_id, role=role)


def _complete_verify(rt, *, item_id: str, legal_rep_actor_id: str) -> None:
    rep = rt.osdk(Actor(actor_id=legal_rep_actor_id, role="LegalRepTerminal"))
    rep.work_items.start(item_id)
    rep.work_items.complete(
        item_id,
        resolution="法定代表人实名核验通过",
        result_payload={"verified": True, "verify_note": "本人终端核验属实"},
    )


def _establish_subject(
    rt,
    *,
    company_name: str,
    legal_representative: str,
    legal_rep_actor_id: str = "organ:legal_rep_lin",
    capital: Decimal = Decimal("500.00"),
    decision_no: str = "沪市监设准〔2026〕R3-01号",
) -> dict[str, object]:
    intake = rt.osdk(_actor("RegistrationIntakeRole", "human:intake_lin"))
    approval = rt.osdk(_actor("RegistrationApprovalRole", "human:approval_zhou"))
    sub = intake.services.invoke(
        dom.SamrRegistryService,
        "submit_establishment_application",
        company_name=company_name,
        legal_representative=legal_representative,
        legal_rep_id_no="310115198506181234",
        legal_rep_phone="13800138333",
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


def test_ratchet_legal_review_workitem_zh_enum_and_subtable_localization(tmp_path: Path) -> None:
    """[感官本地化棘轮] 法制审核监督待办列表、详情及企业主档关联子表的 review_kind 均强制中文化，全本体零裸英文枚举。"""
    # 1) 全本体静态棘轮：凡声明 choices 的字段，全部必须有完整中文 choice_labels
    for ename, ecls in dom.cn_aic_samr.entities.items():
        for fname, fmeta in ecls.__oo_fields__.items():
            if fmeta.choices:
                assert fmeta.choice_labels, f"{ename}.{fname} 缺少 choice_labels 中文映射"
                for ch in fmeta.choices:
                    lbl = str(fmeta.choice_labels.get(ch) or "")
                    assert lbl and any("\u4e00" <= c <= "\u9fff" for c in lbl), (
                        f"{ename}.{fname} 选项 {ch!r} 缺少中文标签: {lbl!r}"
                    )

    db_file = tmp_path / "r3_legal_review_zh.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        credit = rt.osdk(_actor("CreditSupervisionRole", "human:credit_wu"))
        enforce = rt.osdk(_actor("EnforcementOfficerRole", "human:enforce_zheng"))

        est = _establish_subject(
            rt,
            company_name="上海清河智造科技有限公司",
            legal_representative="林嘉豪",
            legal_rep_actor_id="organ:legal_rep_lin",
            decision_no="沪市监设准〔2026〕R3-01号",
        )
        subj_id = str(est["subject_id"])
        pen_rec = enforce.services.invoke(
            dom.SamrRegistryService,
            "draft_administrative_penalty",
            subject_id=subj_id,
            decision_no="沪市监罚字〔2026〕R3-01号",
            violation_fact="未按规定公示产品执行标准",
            fine_principal=Decimal("10000.00"),
        ).return_value
        blk_rec = credit.services.invoke(
            dom.SamrRegistryService,
            "propose_blacklist",
            subject_id=subj_id,
            decision_no="沪市监严违列〔2026〕R3-01号",
            reason="达到严重违法失信列入条件",
        ).return_value
        pen_wi_id = str(pen_rec["review_item_id"])
        blk_wi_id = str(blk_rec["review_item_id"])
    finally:
        rt.close()

    expected_labels = {"PENALTY": "行政处罚法制审核", "BLACKLIST": "失信黑名单法制审核"}
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "sessions.json")
    try:
        sid_legal = srv.call_tool(
            "open_session",
            {
                "runtime_module": str(RUNTIME_FILE),
                "mode": "live",
                "db_path": str(db_file),
                "surface": "role",
                "role": "LegalSupervisionRole",
                "actor_id": "human:legal_shen",
                "emit_cards": True,
            },
        )["data"]["session_id"]

        # 2) 法制审核监督待办列表卡片：review_kind 列带中文 choice_labels 且快速筛选栏包含该枚举
        wi_tbl = srv.call_tool(
            "query_objects",
            {"session_id": sid_legal, "entity": "SamrLegalReviewWorkItem", "view_mode": "table"},
        )["data"]["card"]["payload"]
        rk_col = next(c for c in wi_tbl["columns"] if c["name"] == "review_kind")
        assert rk_col.get("choice_labels") == expected_labels
        rk_facet = next(f for f in wi_tbl["filter_facets"] if f["field"] == "review_kind")
        assert set(rk_facet["values"]) == {"PENALTY", "BLACKLIST"}

        # 3) 法制审核监督待办详情卡片：review_kind 字段带中文 choice_labels
        for wi_id in (pen_wi_id, blk_wi_id):
            wi_detail = srv.call_tool(
                "work_items",
                {"session_id": sid_legal, "op": "get", "item_id": wi_id},
            )["data"]["card"]["payload"]
            rk_fld = next(f for f in wi_detail["fields"] if f["name"] == "review_kind")
            assert rk_fld.get("choice_labels") == expected_labels

        # 4) 企业主档详情页关联子表「法制审核监督待办」：review_kind 列同样带中文 choice_labels
        ent_detail = srv.call_tool(
            "query_objects",
            {"session_id": sid_legal, "entity": "EnterpriseSubject", "where": {"subject_id": subj_id}},
        )["data"]["card"]["payload"]
        lr_subtable = next(
            t for t in ent_detail["related_tables"] if t["entity_type"] == "SamrLegalReviewWorkItem"
        )
        sub_rk_col = next(c for c in lr_subtable["columns"] if c["name"] == "review_kind")
        assert sub_rk_col.get("choice_labels") == expected_labels
        assert len(lr_subtable["rows"]) == 2
    finally:
        srv.session_manager.close_all()


def test_ratchet_legal_review_and_credit_repair_workitem_reject_complete_relay(tmp_path: Path) -> None:
    """[Meta-Auditor 盲区 1 联动闭环] 在待办直接驳回/办结法制审核监督待办与信用修复待办，自动联动正式业务状态与双世界对账。"""
    db_file = tmp_path / "r3_wi_relay.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        credit = rt.osdk(_actor("CreditSupervisionRole", "human:credit_wu"))
        enforce = rt.osdk(_actor("EnforcementOfficerRole", "human:enforce_zheng"))
        finance = rt.osdk(_actor("FineSettlementRole", "human:finance_sun"))
        legal_shen = rt.osdk(_actor("LegalSupervisionRole", "human:legal_shen"))
        legal_han = rt.osdk(_actor("LegalSupervisionRole", "human:legal_han"))
        public_sdk = rt.osdk(Actor(actor_id="public:visitor", role="__public__", unmasked=False))

        est = _establish_subject(
            rt,
            company_name="江南鸿运贸易有限公司",
            legal_representative="陈宏伟",
            legal_rep_actor_id="organ:legal_rep_chen",
            decision_no="沪市监设准〔2026〕R3-02号",
        )
        subj_id, uscc = str(est["subject_id"]), str(est["uscc"])

        # 1) 行政处罚待办直接驳回 -> 处罚自动转为「已撤销案件」，待清偿为 0 且禁止缴款
        pen_rej = enforce.services.invoke(
            dom.SamrRegistryService,
            "draft_administrative_penalty",
            subject_id=subj_id,
            decision_no="沪市监罚字〔2026〕驳回01号",
            violation_fact="初步核查疑点但证据链尚不闭环",
            fine_principal=Decimal("15000.00"),
        ).return_value
        legal_shen.work_items.start(pen_rej["review_item_id"])
        legal_shen.work_items.reject(
            pen_rej["review_item_id"],
            reason="证据链不完整，法制审核不予批准下达",
        )
        assert legal_shen.objects(dom.SamrLegalReviewWorkItem).get(pen_rej["review_item_id"]).status == "REJECTED"
        assert legal_shen.objects(dom.AdministrativePenalty).get(pen_rej["penalty_id"]).status == "REVOKED_CASE"
        assert legal_shen.objects(dom.EnterpriseSubject).get(subj_id).outstanding_fine_amount == Decimal("0.00")
        with pytest.raises(InvariantError) as exc_not_pay:
            public_sdk.services.invoke(
                dom.PublicCreditPortal,
                "pay_administrative_fine",
                decision_no="沪市监罚字〔2026〕驳回01号",
                paid_amount=Decimal("15000.00"),
                payment_code="NTX-REJ-001",
            )
        assert exc_not_pay.value.code == "PENALTY_NOT_PAYABLE"

        # 2) 失信黑名单待办直接驳回 -> 黑名单自动转为「法制审核不予列入」，企业信用与公开服务台不受污染
        blk_rej = credit.services.invoke(
            dom.SamrRegistryService,
            "propose_blacklist",
            subject_id=subj_id,
            decision_no="沪市监严违列〔2026〕驳回01号",
            reason="轻微程序瑕疵拟提请列入",
        ).return_value
        legal_shen.work_items.start(blk_rej["review_item_id"])
        legal_shen.work_items.reject(
            blk_rej["review_item_id"],
            reason="未达严重违法失信法定门槛，不予列入",
        )
        assert legal_shen.objects(dom.SamrLegalReviewWorkItem).get(blk_rej["review_item_id"]).status == "REJECTED"
        assert legal_shen.objects(dom.BlacklistRecord).get(blk_rej["blacklist_id"]).status == "REJECTED"
        ent_after_rej = legal_shen.objects(dom.EnterpriseSubject).get(subj_id)
        assert ent_after_rej.blacklist_status == "NORMAL"
        assert ent_after_rej.credit_grade == "A"
        pub_row = next(
            r
            for r in public_sdk.services.invoke(dom.PublicCreditPortal, "list_public_enterprises")
            if r["统一社会信用代码"] == uscc
        )
        assert pub_row["信用监管状态"] == "正常"
        assert pub_row["信用等级"] == "信用优秀"

        # 3) 行政处罚待办直接「标记完成(approved=True)」-> 自动下达并外发公示，再全额结清
        pen_ok = enforce.services.invoke(
            dom.SamrRegistryService,
            "draft_administrative_penalty",
            subject_id=subj_id,
            decision_no="沪市监罚字〔2026〕通02号",
            violation_fact="未按规定明码标价",
            fine_principal=Decimal("8000.00"),
        ).return_value
        legal_shen.work_items.start(pen_ok["review_item_id"])
        legal_shen.work_items.complete(
            pen_ok["review_item_id"],
            resolution="法制审核通过准予下达",
            result_payload={"approved": True, "review_note": "程序合法，准予下达"},
        )
        assert legal_shen.objects(dom.AdministrativePenalty).get(pen_ok["penalty_id"]).status == "ISSUED"
        assert legal_shen.objects(dom.EnterpriseSubject).get(subj_id).outstanding_fine_amount == Decimal("8000.00")

        public_sdk.services.invoke(
            dom.PublicCreditPortal,
            "pay_administrative_fine",
            decision_no="沪市监罚字〔2026〕通02号",
            paid_amount=Decimal("8000.00"),
            payment_code="NTX-R3-OK02",
        )
        finance.services.invoke(
            dom.SamrRegistryService,
            "settle_penalty_fine",
            penalty_id=pen_ok["penalty_id"],
            payment_code="NTX-R3-OK02",
            paid_amount=Decimal("8000.00"),
            reconciled_confirmed=True,
        )
        assert finance.objects(dom.AdministrativePenalty).get(pen_ok["penalty_id"]).status == "SETTLED"

        # 4) 失信黑名单待办直接「标记完成(approved=True)」-> 自动列入并记录列入复核人沈正平 -> 信用修复待办由异人韩明远直接驳回 -> 维持黑名单
        blk_ok = credit.services.invoke(
            dom.SamrRegistryService,
            "propose_blacklist",
            subject_id=subj_id,
            decision_no="沪市监严违列〔2026〕通02号",
            reason="多次虚假宣传情节严重",
        ).return_value
        legal_shen.work_items.start(blk_ok["review_item_id"])
        legal_shen.work_items.complete(
            blk_ok["review_item_id"],
            resolution="符合列入条件，准予列入",
            result_payload={"approved": True, "review_note": "事实清楚，准予列入黑名单"},
        )
        blk_obj = legal_shen.objects(dom.BlacklistRecord).get(blk_ok["blacklist_id"])
        assert blk_obj.status == "LISTED"
        assert blk_obj.listed_by_actor_id == "human:legal_shen"

        rep_sub = credit.services.invoke(
            dom.SamrRegistryService,
            "submit_credit_repair",
            blacklist_id=blk_ok["blacklist_id"],
            violation_rectified=True,
            remediation_summary="首次申请信用修复",
            assignee_actor_id="human:legal_han",
        ).return_value
        legal_han.work_items.start(rep_sub["repair_item_id"])
        legal_han.work_items.reject(
            rep_sub["repair_item_id"],
            reason="整改证明材料仍不充分，维持黑名单",
        )
        assert legal_han.objects(dom.BlacklistRecord).get(blk_ok["blacklist_id"]).status == "LISTED"

        # 双世界对账与对抗验证全绿
        rep = DifferentialFalsifier().evaluate(
            rt, probe=build_reconciliation_probe(rt), run_bfs_exploration=False, run_adversarial=True
        )
        assert rep.verdict == "CORROBORATED", f"双世界对账异常: {rep.counterexamples}"
        assert not rep.coverage.homomorphism_mismatches
        assert not rep.coverage.outbox_failures
        assert rep.adversarial_escapes == 0
    finally:
        rt.close()


def test_ratchet_refund_action_visibility_nontax_guidance_and_overpay_flow(tmp_path: Path) -> None:
    """[P2-2 & P2-3① / Meta-Auditor 盲区 2] 未结清处罚详情隐藏退费按钮、工作台仅筛选已结清案件、在途凭证与拦截含国库确认指引、完整直缴与超缴退付闭环。"""
    db_file = tmp_path / "r3_nontax_refund.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        enforce = rt.osdk(_actor("EnforcementOfficerRole", "human:enforce_zheng"))
        legal_shen = rt.osdk(_actor("LegalSupervisionRole", "human:legal_shen"))
        finance = rt.osdk(_actor("FineSettlementRole", "human:finance_sun"))
        public_sdk = rt.osdk(Actor(actor_id="public:payer", role="__public__", unmasked=False))

        est = _establish_subject(
            rt,
            company_name="华东智联精密制造有限公司",
            legal_representative="林嘉豪",
            legal_rep_actor_id="organ:legal_rep_lin",
            decision_no="沪市监设准〔2026〕R3-03号",
        )
        subj_id = str(est["subject_id"])

        # A) 待法制审核处罚（PENDING_LEGAL_REVIEW）
        pen_pending = enforce.services.invoke(
            dom.SamrRegistryService,
            "draft_administrative_penalty",
            subject_id=subj_id,
            decision_no="沪市监罚字〔2026〕待审01号",
            violation_fact="广告标语待法制复核",
            fine_principal=Decimal("10000.00"),
        ).return_value["penalty_id"]

        # 后端硬拦截：未下达处罚严禁退费
        with pytest.raises(InvariantError) as exc_stage:
            finance.services.invoke(
                dom.SamrRegistryService,
                "refund_overpaid_fine",
                penalty_id=pen_pending,
                payment_code="NTX-NONE",
                refund_amount=Decimal("100.00"),
            )
        assert exc_stage.value.code == "PENALTY_REFUND_STAGE_INVALID"

        # B) 已下达待缴款处罚（ISSUED）-> 银行在途扣划 -> 拦截并校验操作指引 -> 挂起（RECONCILING）
        pen_in_transit = enforce.services.invoke(
            dom.SamrRegistryService,
            "draft_administrative_penalty",
            subject_id=subj_id,
            decision_no="沪市监罚字〔2026〕在途02号",
            violation_fact="虚假宣传",
            fine_principal=Decimal("10000.00"),
        ).return_value["penalty_id"]
        legal_shen.services.invoke(dom.SamrRegistryService, "approve_administrative_penalty", penalty_id=pen_in_transit)

        vch_transit = public_sdk.services.invoke(
            dom.PublicCreditPortal,
            "pay_administrative_fine",
            decision_no="沪市监罚字〔2026〕在途02号",
            paid_amount=Decimal("4000.00"),
            payment_code="NTX-R3-TRANSIT",
            bank_channel="代收银行清算在途",
        ).return_value
        vch_obj = finance.objects(dom.NonTaxPaymentVoucher).get(vch_transit["voucher_id"])
        assert "对外公开服务台" in vch_obj.voucher_note
        assert "财政非税国库直连渠道" in vch_obj.voucher_note
        assert "同一缴款码" in vch_obj.voucher_note

        with pytest.raises(InvariantError) as exc_pend:
            finance.services.invoke(
                dom.SamrRegistryService,
                "settle_penalty_fine",
                penalty_id=pen_in_transit,
                payment_code="NTX-R3-TRANSIT",
                paid_amount=Decimal("4000.00"),
                reconciled_confirmed=True,
            )
        assert exc_pend.value.code == "NONTAX_VOUCHER_PENDING_CLEARING"
        assert "对外公开服务台" in str(exc_pend.value)
        assert "财政非税国库直连渠道" in str(exc_pend.value)

        pend_rec = finance.services.invoke(
            dom.SamrRegistryService, "mark_fine_reconciliation_pending", penalty_id=pen_in_transit
        ).return_value
        assert "对外公开服务台" in pend_rec["note"] and "财政非税国库直连渠道" in pend_rec["note"]

        # C) 已下达处罚 -> 国库直连超缴 12,000（本金 10,000）-> 一次性全额核销结清（SETTLED）
        pen_overpay = enforce.services.invoke(
            dom.SamrRegistryService,
            "draft_administrative_penalty",
            subject_id=subj_id,
            decision_no="沪市监罚字〔2026〕超缴03号",
            violation_fact="超范围经营",
            fine_principal=Decimal("10000.00"),
        ).return_value["penalty_id"]
        legal_shen.services.invoke(dom.SamrRegistryService, "approve_administrative_penalty", penalty_id=pen_overpay)
        public_sdk.services.invoke(
            dom.PublicCreditPortal,
            "pay_administrative_fine",
            decision_no="沪市监罚字〔2026〕超缴03号",
            paid_amount=Decimal("12000.00"),
            payment_code="NTX-R3-OVERPAY",
            bank_channel="财政非税国库直连渠道",
        )
        finance.services.invoke(
            dom.SamrRegistryService,
            "settle_penalty_fine",
            penalty_id=pen_overpay,
            payment_code="NTX-R3-OVERPAY",
            paid_amount=Decimal("12000.00"),
            reconciled_confirmed=True,
        )
        assert finance.objects(dom.AdministrativePenalty).get(pen_overpay).status == "SETTLED"

        # D) 精确等额直缴一次性结清（无超缴），验证无超缴退费被强拦
        pen_exact = enforce.services.invoke(
            dom.SamrRegistryService,
            "draft_administrative_penalty",
            subject_id=subj_id,
            decision_no="沪市监罚字〔2026〕直缴04号",
            violation_fact="未公示营业执照亮照信息",
            fine_principal=Decimal("5000.00"),
        ).return_value["penalty_id"]
        legal_shen.services.invoke(dom.SamrRegistryService, "approve_administrative_penalty", penalty_id=pen_exact)
        public_sdk.services.invoke(
            dom.PublicCreditPortal,
            "pay_administrative_fine",
            decision_no="沪市监罚字〔2026〕直缴04号",
            paid_amount=Decimal("5000.00"),
            payment_code="NTX-R3-EXACT",
            bank_channel="财政非税国库直连渠道",
        )
        finance.services.invoke(
            dom.SamrRegistryService,
            "settle_penalty_fine",
            penalty_id=pen_exact,
            payment_code="NTX-R3-EXACT",
            paid_amount=Decimal("5000.00"),
            reconciled_confirmed=True,
        )
        with pytest.raises(InvariantError) as exc_no_over:
            finance.services.invoke(
                dom.SamrRegistryService,
                "refund_overpaid_fine",
                penalty_id=pen_exact,
                payment_code="NTX-R3-EXACT",
                refund_amount=Decimal("1.00"),
            )
        assert exc_no_over.value.code == "FINE_REFUND_OVERFLOW"
    finally:
        rt.close()

    # 校验 M0 工作台与实体详情页按钮显隐及下拉过滤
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

        # 1) 待法制审核与待非税对账挂起处罚详情页，严禁露出「退还非税超缴差额」按钮
        for pid in (pen_pending, pen_in_transit):
            det = srv.call_tool(
                "query_objects",
                {"session_id": sid_fin, "entity": "AdministrativePenalty", "where": {"penalty_id": pid}},
            )["data"]["card"]["payload"]
            avail = {a["action"] for a in det["available_actions"]}
            assert "SamrRegistryService.refund_overpaid_fine" not in avail, (
                f"未结清处罚 {pid} 详情页不应露出退费按钮: {avail}"
            )

        # 2) 非税罚款核销岗工作台首页仍保留「退还非税超缴差额」快捷入口，且下拉框只过滤出 SETTLED 案件
        wb = srv.call_tool("get_role_handbook", {"session_id": sid_fin})["data"]["card"]["payload"]
        wb_ops = {op["name"] for op in wb["shortcuts"]["write_ops"]}
        assert "SamrRegistryService.refund_overpaid_fine" in wb_ops

        ref_form = srv.call_tool(
            "dry_run_action",
            {
                "session_id": sid_fin,
                "action": "SamrRegistryService.refund_overpaid_fine",
                "form_only": True,
            },
        )["data"]["card"]["payload"]["input_schema"]["properties"]
        opt_ids = {o["value"] for o in ref_form["penalty_id"]["x-oo-options"]}
        assert opt_ids == {pen_overpay, pen_exact}
        assert pen_pending not in opt_ids and pen_in_transit not in opt_ids

        # 3) 通过工作台正常退还超缴差额 2,000 元
        r_ref = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_fin,
                "action": "SamrRegistryService.refund_overpaid_fine",
                "params": {
                    "penalty_id": pen_overpay,
                    "payment_code": "NTX-R3-OVERPAY",
                    "refund_amount": "2000.00",
                },
            },
        )
        assert r_ref["ok"], r_ref
        assert r_ref["data"]["result"]["return_value"]["overpaid_refund_amount"] == "2000.00"
    finally:
        srv.session_manager.close_all()

    # 最终双世界对账零差额
    rt2 = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        rep = DifferentialFalsifier().evaluate(
            rt2, probe=build_reconciliation_probe(rt2), run_bfs_exploration=False, run_adversarial=False
        )
        assert rep.verdict == "CORROBORATED", f"双世界对账异常: {rep.counterexamples}"
        assert not rep.coverage.homomorphism_mismatches
        assert not rep.coverage.outbox_failures
    finally:
        rt2.close()


def test_ratchet_compact_table_headers_and_reg_secondary_reject_flow(tmp_path: Path) -> None:
    """[P2-3② / Meta-Auditor 盲区 3] 宽表表头紧凑防裁切、补正后初审→核准岗二级驳回、法定代表人变更公开台联动。"""
    db_file = tmp_path / "r3_tables_and_reg.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        intake = rt.osdk(_actor("RegistrationIntakeRole", "human:intake_lin"))
        approval = rt.osdk(_actor("RegistrationApprovalRole", "human:approval_zhou"))
        public_sdk = rt.osdk(Actor(actor_id="public:visitor", role="__public__", unmasked=False))

        est = _establish_subject(
            rt,
            company_name="上海领航精密仪器有限公司",
            legal_representative="林嘉豪",
            legal_rep_actor_id="organ:legal_rep_lin",
            decision_no="沪市监设准〔2026〕R3-04号",
        )
        subj_id, uscc = str(est["subject_id"]), str(est["uscc"])

        # 1) 登记申请单：SUBMITTED -> SUPPLEMENT_REQUIRED -> REVIEWED -> REJECTED（核准发照岗二级把关否决）
        sub_2nd = intake.services.invoke(
            dom.SamrRegistryService,
            "submit_establishment_application",
            company_name="二级把关驳回样本科技有限公司",
            legal_representative="陈宏伟",
            legal_rep_id_no="310115198206153219",
            legal_rep_phone="13800138999",
            legal_rep_actor_id="organ:legal_rep_chen",
            registered_capital=Decimal("200.00"),
            shareholders=[
                dom.ShareholderContributionInput(shareholder_name="陈宏伟", subscribed_capital=Decimal("200.00"))
            ],
        ).return_value
        intake.services.invoke(
            dom.SamrRegistryService,
            "request_supplement",
            app_id=sub_2nd["app_id"],
            supplement_notice="请补充法定代表人实名核验确认",
        )
        assert intake.objects(dom.RegistrationApplication).get(sub_2nd["app_id"]).status == "SUPPLEMENT_REQUIRED"
        _complete_verify(rt, item_id=sub_2nd["verify_item_id"], legal_rep_actor_id="organ:legal_rep_chen")
        intake.services.invoke(dom.SamrRegistryService, "complete_intake_review", app_id=sub_2nd["app_id"])
        assert intake.objects(dom.RegistrationApplication).get(sub_2nd["app_id"]).status == "REVIEWED"
        approval.services.invoke(
            dom.SamrRegistryService,
            "reject_registration_application",
            app_id=sub_2nd["app_id"],
            reason="核准复核发现企业名称涉嫌侵犯在先字号权，不予登记",
        )
        assert approval.objects(dom.RegistrationApplication).get(sub_2nd["app_id"]).status == "REJECTED"

        # 2) 法定代表人变更登记并核验主档与对外公开服务台联动更新
        chg_rep = intake.services.invoke(
            dom.SamrRegistryService,
            "submit_change_application",
            subject_id=subj_id,
            change_type="法定代表人变更",
            new_legal_representative="陈宏伟",
            new_legal_rep_id_no="310115198206153219",
            new_legal_rep_phone="13800138999",
            legal_rep_actor_id="organ:legal_rep_chen",
        ).return_value
        _complete_verify(rt, item_id=chg_rep["verify_item_id"], legal_rep_actor_id="organ:legal_rep_chen")
        intake.services.invoke(dom.SamrRegistryService, "complete_intake_review", app_id=chg_rep["app_id"])
        approval.services.invoke(
            dom.SamrRegistryService,
            "approve_registration",
            app_id=chg_rep["app_id"],
            decision_no="沪市监变准〔2026〕R3-05号",
        )
        assert approval.objects(dom.EnterpriseSubject).get(subj_id).legal_rep_name == "陈宏伟"
        pub_archive = public_sdk.services.invoke(
            dom.PublicCreditPortal, "query_enterprise_credit", subject_ref=uscc
        )
        assert pub_archive["法定代表人姓名"] == "陈宏伟"
        pub_row = next(
            r
            for r in public_sdk.services.invoke(dom.PublicCreditPortal, "list_public_enterprises")
            if r["统一社会信用代码"] == uscc
        )
        assert pub_row["法定代表人"] == "陈宏伟"
    finally:
        rt.close()

    # 3) 宽表表头紧凑度契约（防 1440×900 视口裁切右侧关键状态列）
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "sessions.json")
    try:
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

        ent_tbl = srv.call_tool(
            "query_objects",
            {"session_id": sid_ap, "entity": "EnterpriseSubject", "view_mode": "table"},
        )["data"]["card"]["payload"]
        ent_top11 = ent_tbl["columns"][:11]
        assert [c["name"] for c in ent_top11] == [
            "subject_id",
            "status",
            "uscc",
            "enterprise_name",
            "legal_rep_name",
            "registered_capital",
            "credit_grade",
            "outstanding_fine_amount",
            "license_status",
            "abnormal_status",
            "blacklist_status",
        ]
        # 精简紧凑表头：11 列总表头字符数 ≤ 60，杜绝单列 10+ 字挤出 1440px 视口
        assert sum(len(c["label"]) for c in ent_top11) <= 60, [c["label"] for c in ent_top11]

        app_tbl = srv.call_tool(
            "query_objects",
            {"session_id": sid_ap, "entity": "RegistrationApplication", "view_mode": "table"},
        )["data"]["card"]["payload"]
        app_top9 = app_tbl["columns"][:9]
        assert [c["name"] for c in app_top9] == [
            "app_id",
            "status",
            "app_type",
            "enterprise_name",
            "proposed_uscc",
            "legal_rep_name",
            "registered_capital",
            "identity_verified",
            "decision_no",
        ]
        assert sum(len(c["label"]) for c in app_top9) <= 48, [c["label"] for c in app_top9]
        assert [c["name"] for c in app_tbl["columns"][-3:]] == [
            "legal_rep_id_no",
            "legal_rep_phone",
            "internal_review_opinion",
        ]
    finally:
        srv.session_manager.close_all()
