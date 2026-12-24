"""第 2 轮黑盒验收与 Meta-Auditor 永久防回归棘轮测试。

覆盖本轮修复的全部领域与卡片契约项：
1. [P1-1] 合法核准注销不得将信用等级改写为「严重失信」，对照惩戒性吊销保持「严重失信」；
2. [P1-2B / P2-3] 黑名单、行政处罚、经营异常及年报下拉选项展示「企业全称 · 决定书编号 (编号)」，绝不裸露英文内部账号；
3. [P2-1] 吊销营业执照处罚下拉框按 recommends_revocation=True 自动过滤无关及非吊销处罚单据；
4. [P2-2] 市场主体登记主档宽屏首屏前置核心监管列，强制脱敏星号列后置至表尾且保持脱敏；
5. [Meta-Auditor 盲区闭环] 异议核查解除与撤销双分支、已下达处罚撤销、核准阶段不予登记驳回及双世界对账零差额。
"""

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
_RAW_ACTOR_PREFIX_RE = re.compile(r"\b(?:human|organ|agent_ext|mailbox|m0):[A-Za-z0-9_.-]+")


def _actor(role: str, actor_id: str) -> Actor:
    return Actor(actor_id=actor_id, role=role)


def _complete_verify(rt, *, item_id: str, legal_rep_actor_id: str) -> None:
    rep = rt.osdk(Actor(actor_id=legal_rep_actor_id, role="LegalRepTerminal"))
    rep.work_items.start(item_id)
    rep.work_items.complete(
        item_id,
        resolution="法定代表人实名核验通过",
        result_payload={"verified": True, "verify_note": "本人终端确认无误"},
    )


def _establish_subject(
    rt,
    *,
    company_name: str,
    legal_representative: str,
    legal_rep_actor_id: str,
    capital: Decimal = Decimal("500.00"),
    decision_no: str = "沪市监设准〔2026〕R2-01号",
) -> dict[str, object]:
    intake = rt.osdk(_actor("RegistrationIntakeRole", "human:intake_lin"))
    approval = rt.osdk(_actor("RegistrationApprovalRole", "human:approval_zhou"))
    sub = intake.services.invoke(
        dom.SamrRegistryService,
        "submit_establishment_application",
        company_name=company_name,
        legal_representative=legal_representative,
        legal_rep_id_no="310115198506181234",
        legal_rep_phone="13800138222",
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


def test_ratchet_p1_1_legal_deregistration_preserves_credit_grade_vs_revocation_d(tmp_path: Path) -> None:
    """[P1-1] 合法核准注销企业保留信用优秀/信用良好（绝非严重失信），惩戒性吊销营业执照准确标示严重失信。"""
    db_file = tmp_path / "p1_1_dereg_credit.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        intake = rt.osdk(_actor("RegistrationIntakeRole", "human:intake_lin"))
        approval = rt.osdk(_actor("RegistrationApprovalRole", "human:approval_zhou"))
        credit = rt.osdk(_actor("CreditSupervisionRole", "human:credit_wu"))
        enforce = rt.osdk(_actor("EnforcementOfficerRole", "human:enforce_zheng"))
        finance = rt.osdk(_actor("FineSettlementRole", "human:finance_sun"))
        legal_shen = rt.osdk(_actor("LegalSupervisionRole", "human:legal_shen"))
        legal_han = rt.osdk(_actor("LegalSupervisionRole", "human:legal_han"))
        public_sdk = rt.osdk(Actor(actor_id="public:visitor", role="__public__", unmasked=False))

        # 场景 A：历史清白企业合法注销 -> 信用等级保持「A / 信用优秀」
        est_clean = _establish_subject(
            rt,
            company_name="上海清朗科技发展有限公司",
            legal_representative="林嘉豪",
            legal_rep_actor_id="organ:legal_rep_lin",
            decision_no="沪市监设准〔2026〕A01号",
        )
        subj_clean, uscc_clean = str(est_clean["subject_id"]), str(est_clean["uscc"])
        dereg_a = intake.services.invoke(
            dom.SamrRegistryService,
            "submit_deregistration_application",
            subject_id=subj_clean,
            legal_rep_actor_id="organ:legal_rep_lin",
        ).return_value
        _complete_verify(rt, item_id=dereg_a["verify_item_id"], legal_rep_actor_id="organ:legal_rep_lin")
        intake.services.invoke(dom.SamrRegistryService, "complete_intake_review", app_id=dereg_a["app_id"])
        approval.services.invoke(
            dom.SamrRegistryService,
            "approve_deregistration",
            app_id=dereg_a["app_id"],
            decision_no="沪市监注准〔2026〕A01号",
        )
        ent_clean = approval.objects(dom.EnterpriseSubject).get(subj_clean)
        assert ent_clean.status == "DEREGISTERED"
        assert ent_clean.credit_grade == "A"

        # 场景 B：完整复现第 1 轮 UAT 路径（罚款结清 + 异常移出 + 异人信用修复恢复信用良好 -> 核准注销）
        est_rep = _establish_subject(
            rt,
            company_name="上海华辰精密制造有限公司",
            legal_representative="陈宏伟",
            legal_rep_actor_id="organ:legal_rep_chen",
            decision_no="沪市监设准〔2026〕B01号",
        )
        subj_rep, uscc_rep = str(est_rep["subject_id"]), str(est_rep["uscc"])

        abn_id = credit.services.invoke(
            dom.SamrRegistryService,
            "list_abnormal_directory",
            subject_id=subj_rep,
            decision_no="沪市监异列字〔2026〕0001号",
            reason_code="UNREACHABLE_ADDRESS",
            reason_detail="实地核查通过登记住所无法联系",
        ).return_value["record_id"]
        credit.services.invoke(
            dom.SamrRegistryService,
            "remove_abnormal_directory",
            record_id=abn_id,
            removed_decision_no="沪市监异移字〔2026〕0001号",
            remediation_note="已办理住所变更并核实恢复联系",
        )

        pen_id = enforce.services.invoke(
            dom.SamrRegistryService,
            "draft_administrative_penalty",
            subject_id=subj_rep,
            decision_no="沪市监处罚〔2026〕0002号",
            violation_fact="虚假商业宣传且未明码标价",
            fine_principal=Decimal("50000.00"),
        ).return_value["penalty_id"]
        legal_shen.services.invoke(dom.SamrRegistryService, "approve_administrative_penalty", penalty_id=pen_id)

        blk_id = credit.services.invoke(
            dom.SamrRegistryService,
            "propose_blacklist",
            subject_id=subj_rep,
            decision_no="沪市监严违列字〔2026〕0001号",
            reason="因虚假商业宣传受到较重行政处罚",
        ).return_value["blacklist_id"]
        legal_shen.services.invoke(dom.SamrRegistryService, "approve_blacklist_listing", blacklist_id=blk_id)
        assert approval.objects(dom.EnterpriseSubject).get(subj_rep).credit_grade == "D"

        public_sdk.services.invoke(
            dom.PublicCreditPortal,
            "pay_administrative_fine",
            decision_no="沪市监处罚〔2026〕0002号",
            paid_amount=Decimal("50000.00"),
            payment_code="NTX-R2-50000",
        )
        finance.services.invoke(
            dom.SamrRegistryService,
            "settle_penalty_fine",
            penalty_id=pen_id,
            payment_code="NTX-R2-50000",
            paid_amount=Decimal("50000.00"),
            reconciled_confirmed=True,
        )
        credit.services.invoke(
            dom.SamrRegistryService,
            "submit_credit_repair",
            blacklist_id=blk_id,
            violation_rectified=True,
            remediation_summary="罚款已缴清且整改到位",
            assignee_actor_id="human:legal_han",
        )
        legal_han.services.invoke(
            dom.SamrRegistryService,
            "approve_credit_repair",
            blacklist_id=blk_id,
            repair_decision_no="沪市监信修字〔2026〕0001号",
        )
        assert approval.objects(dom.EnterpriseSubject).get(subj_rep).credit_grade == "B"

        dereg_b = intake.services.invoke(
            dom.SamrRegistryService,
            "submit_deregistration_application",
            subject_id=subj_rep,
            legal_rep_actor_id="organ:legal_rep_chen",
        ).return_value
        _complete_verify(rt, item_id=dereg_b["verify_item_id"], legal_rep_actor_id="organ:legal_rep_chen")
        intake.services.invoke(dom.SamrRegistryService, "complete_intake_review", app_id=dereg_b["app_id"])
        approval.services.invoke(
            dom.SamrRegistryService,
            "approve_deregistration",
            app_id=dereg_b["app_id"],
            decision_no="沪市监注准〔2026〕B01号",
        )
        ent_rep = approval.objects(dom.EnterpriseSubject).get(subj_rep)
        assert ent_rep.status == "DEREGISTERED"
        assert ent_rep.credit_grade == "B", f"合法注销后信用等级不得被改写为严重失信，实际为 {ent_rep.credit_grade}"

        # 场景 C：对照验证惩戒性吊销营业执照 -> 信用等级准确为「D / 严重失信」
        est_rev = _establish_subject(
            rt,
            company_name="深圳星海智能科技有限公司",
            legal_representative="赵明月",
            legal_rep_actor_id="organ:legal_rep_zhao",
            decision_no="沪市监设准〔2026〕C01号",
        )
        subj_rev, uscc_rev = str(est_rev["subject_id"]), str(est_rev["uscc"])
        pen_rev = enforce.services.invoke(
            dom.SamrRegistryService,
            "draft_administrative_penalty",
            subject_id=subj_rev,
            decision_no="沪市监处罚〔2026〕0003号",
            violation_fact="严重违法生产假冒产品并拒不整改",
            fine_principal=Decimal("100000.00"),
            recommends_revocation=True,
        ).return_value["penalty_id"]
        legal_shen.services.invoke(dom.SamrRegistryService, "approve_administrative_penalty", penalty_id=pen_rev)
        approval.services.invoke(
            dom.SamrRegistryService,
            "revoke_business_license",
            subject_id=subj_rev,
            penalty_id=pen_rev,
            reason="依据生效处罚决定依法吊销营业执照",
        )
        ent_rev = approval.objects(dom.EnterpriseSubject).get(subj_rev)
        assert ent_rev.status == "REVOKED"
        assert ent_rev.credit_grade == "D"

        # 核验对外公开信用档案、公开名录及跨组织核验三处一致正确
        archive_clean = public_sdk.services.invoke(
            dom.PublicCreditPortal, "query_enterprise_credit", subject_ref=uscc_clean
        )
        assert archive_clean["登记状态"] == "已注销"
        assert archive_clean["信用等级"] == "信用优秀"

        archive_rep = public_sdk.services.invoke(
            dom.PublicCreditPortal, "query_enterprise_credit", subject_ref=uscc_rep
        )
        assert archive_rep["登记状态"] == "已注销"
        assert archive_rep["黑名单状态"] == "已完成信用修复"
        assert archive_rep["待清偿罚款额·元"] == "0.00"
        assert archive_rep["信用等级"] == "信用良好"

        archive_rev = public_sdk.services.invoke(
            dom.PublicCreditPortal, "query_enterprise_credit", subject_ref=uscc_rev
        )
        assert archive_rev["登记状态"] == "已吊销"
        assert archive_rev["信用等级"] == "严重失信"

        pub_list = {
            row["统一社会信用代码"]: row
            for row in public_sdk.services.invoke(dom.PublicCreditPortal, "list_public_enterprises")
        }
        assert pub_list[uscc_clean]["信用等级"] == "信用优秀"
        assert pub_list[uscc_rep]["信用等级"] == "信用良好"
        assert pub_list[uscc_rev]["信用等级"] == "严重失信"

        dto_rep = public_sdk.services.invoke(
            dom.StdAttestationRegistryService, "verify_standing", subject_ref=uscc_rep
        )
        assert dto_rep.standing == "deregistered" and dto_rep.active is False
        assert dto_rep.details["信用等级"] == "信用良好"

        # 直接验证领域不变量棘轮：若强行将已注销主体标为 D/C 或已吊销主体标为非 D，必被红线阻断
        class _StubCtx:
            def __init__(self, subjects: list[dom.EnterpriseSubject]) -> None:
                self._subjects = subjects

            def query(self, ecls: type, **_where: object) -> list[object]:
                return list(self._subjects) if ecls is dom.EnterpriseSubject else []

            def get(self, _ecls: type, _pk: str) -> object | None:
                return None

        bad_dereg = dom.EnterpriseSubject(
            subject_id="ENT-BAD-DEREG",
            uscc=uscc_clean,
            enterprise_name="测试误标注销企业",
            legal_rep_name="林嘉豪",
            registered_capital=Decimal("100.00"),
            credit_grade="D",
            status="DEREGISTERED",
        )
        with pytest.raises(InvariantError) as exc_dereg_grade:
            dom.inv_deregistration_and_credit_sod_gates(_StubCtx([bad_dereg]))
        assert exc_dereg_grade.value.code == "DEREGISTERED_CREDIT_GRADE_INVALID"

        bad_revoked = dom.EnterpriseSubject(
            subject_id="ENT-BAD-REV",
            uscc=uscc_rev,
            enterprise_name="测试误标吊销企业",
            legal_rep_name="赵明月",
            registered_capital=Decimal("100.00"),
            credit_grade="B",
            status="REVOKED",
        )
        with pytest.raises(InvariantError) as exc_rev_grade:
            dom.inv_deregistration_and_credit_sod_gates(_StubCtx([bad_revoked]))
        assert exc_rev_grade.value.code == "REVOKED_CREDIT_GRADE_INVALID"

        # 双世界对账全绿
        rep = DifferentialFalsifier().evaluate(
            rt, probe=build_reconciliation_probe(rt), run_bfs_exploration=False, run_adversarial=False
        )
        assert rep.verdict == "CORROBORATED", f"双世界对账异常: {rep.counterexamples}"
        assert not rep.coverage.homomorphism_mismatches
        assert not rep.coverage.outbox_failures
    finally:
        rt.close()


def test_ratchet_p1_2b_p2_1_p2_2_p2_3_dropdowns_and_table_column_layout(tmp_path: Path) -> None:
    """[P1-2B / P2-1 / P2-2 / P2-3] 下拉选项展示企业全称且零英文账号、吊销过滤非吊销处罚、主档列表核心列前置脱敏列后置。"""
    db_file = tmp_path / "p2_ux_ratchet.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        credit = rt.osdk(_actor("CreditSupervisionRole", "human:credit_wu"))
        enforce = rt.osdk(_actor("EnforcementOfficerRole", "human:enforce_zheng"))
        legal_shen = rt.osdk(_actor("LegalSupervisionRole", "human:legal_shen"))
        finance = rt.osdk(_actor("FineSettlementRole", "human:finance_sun"))
        public_sdk = rt.osdk(Actor(actor_id="public:payer", role="__public__", unmasked=False))

        est1 = _establish_subject(
            rt,
            company_name="上海华辰精密制造有限公司",
            legal_representative="陈宏伟",
            legal_rep_actor_id="organ:legal_rep_chen",
            decision_no="沪设准〔2026〕01号",
        )
        est2 = _establish_subject(
            rt,
            company_name="深圳星海智能科技有限公司",
            legal_representative="赵明月",
            legal_rep_actor_id="organ:legal_rep_zhao",
            decision_no="沪设准〔2026〕02号",
        )
        subj1, subj2 = str(est1["subject_id"]), str(est2["subject_id"])

        # 年报与经营异常
        credit.services.invoke(dom.SamrRegistryService, "file_annual_report", subject_id=subj1, report_year=2025)
        credit.services.invoke(
            dom.SamrRegistryService,
            "list_abnormal_directory",
            subject_id=subj1,
            decision_no="沪异列〔2026〕0001号",
            reason_code="UNREACHABLE_ADDRESS",
            reason_detail="住所失联",
        )

        # 三份处罚：PEN-001 已撤案（非吊销）、PEN-002 已结清（非吊销）、PEN-003 生效并处吊销
        pen1 = enforce.services.invoke(
            dom.SamrRegistryService,
            "draft_administrative_penalty",
            subject_id=subj1,
            decision_no="沪罚〔2026〕0001号",
            violation_fact="轻微标签瑕疵",
            fine_principal=Decimal("5000.00"),
            recommends_revocation=False,
        ).return_value["penalty_id"]
        legal_shen.services.invoke(
            dom.SamrRegistryService, "revoke_administrative_penalty", penalty_id=pen1, reason="不构成违法予以撤案"
        )

        pen2 = enforce.services.invoke(
            dom.SamrRegistryService,
            "draft_administrative_penalty",
            subject_id=subj1,
            decision_no="沪罚〔2026〕0002号",
            violation_fact="虚假宣传",
            fine_principal=Decimal("20000.00"),
            recommends_revocation=False,
        ).return_value["penalty_id"]
        legal_shen.services.invoke(dom.SamrRegistryService, "approve_administrative_penalty", penalty_id=pen2)
        public_sdk.services.invoke(
            dom.PublicCreditPortal,
            "pay_administrative_fine",
            decision_no="沪罚〔2026〕0002号",
            paid_amount=Decimal("20000.00"),
            payment_code="NTX-UX-002",
        )
        finance.services.invoke(
            dom.SamrRegistryService,
            "settle_penalty_fine",
            penalty_id=pen2,
            payment_code="NTX-UX-002",
            paid_amount=Decimal("20000.00"),
            reconciled_confirmed=True,
        )

        pen3 = enforce.services.invoke(
            dom.SamrRegistryService,
            "draft_administrative_penalty",
            subject_id=subj2,
            decision_no="沪罚〔2026〕0003号",
            violation_fact="严重侵害消费者安全并处吊销执照",
            fine_principal=Decimal("100000.00"),
            recommends_revocation=True,
        ).return_value["penalty_id"]
        legal_shen.services.invoke(dom.SamrRegistryService, "approve_administrative_penalty", penalty_id=pen3)

        # 黑名单列入 -> 信用修复初审
        blk_id = credit.services.invoke(
            dom.SamrRegistryService,
            "propose_blacklist",
            subject_id=subj1,
            decision_no="沪市监严违列字〔2026〕第0001号",
            reason="达到严重违法失信列入标准",
        ).return_value["blacklist_id"]
        legal_shen.services.invoke(dom.SamrRegistryService, "approve_blacklist_listing", blacklist_id=blk_id)
    finally:
        rt.close()

    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "sessions.json")
    try:
        sid_credit = srv.call_tool(
            "open_session",
            {
                "runtime_module": str(RUNTIME_FILE),
                "mode": "live",
                "db_path": str(db_file),
                "surface": "role",
                "role": "CreditSupervisionRole",
                "actor_id": "human:credit_wu",
                "emit_cards": True,
            },
        )["data"]["session_id"]
        sid_approval = srv.call_tool(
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

        # 1) [P1-2B & P2-3] 失信记录下拉选项必须包含企业全称与决定书号，且严禁出现 human:/organ: 内部账号
        repair_form = srv.call_tool(
            "dry_run_action",
            {
                "session_id": sid_credit,
                "action": "SamrRegistryService.submit_credit_repair",
                "form_only": True,
            },
        )["data"]["card"]["payload"]["input_schema"]["properties"]
        blk_opts = repair_form["blacklist_id"]["x-oo-options"]
        assert len(blk_opts) == 1
        blk_label = blk_opts[0]["label"]
        assert "上海华辰精密制造有限公司" in blk_label
        assert "沪市监严违列字〔2026〕第0001号" in blk_label
        assert not _RAW_ACTOR_PREFIX_RE.search(blk_label), f"失信记录下拉框裸露内部账号: {blk_label}"

        # 异常名录与年报更正下拉框同样包含企业全称且零内部账号
        for act_name, fld_name in (
            ("SamrRegistryService.remove_abnormal_directory", "record_id"),
            ("SamrRegistryService.rectify_annual_report", "report_id"),
        ):
            opts = srv.call_tool(
                "dry_run_action",
                {"session_id": sid_credit, "action": act_name, "form_only": True},
            )["data"]["card"]["payload"]["input_schema"]["properties"][fld_name]["x-oo-options"]
            assert len(opts) == 1
            assert "上海华辰精密制造有限公司" in opts[0]["label"]
            assert not _RAW_ACTOR_PREFIX_RE.search(opts[0]["label"])

        # 2) [P2-1] 吊销营业执照表单中的处罚决定下拉框自动过滤掉非吊销处罚 PEN-001/PEN-002，仅保留 PEN-003 且带企业全称
        rev_form = srv.call_tool(
            "dry_run_action",
            {
                "session_id": sid_approval,
                "action": "SamrRegistryService.revoke_business_license",
                "form_only": True,
            },
        )["data"]["card"]["payload"]["input_schema"]["properties"]
        pen_opts = rev_form["penalty_id"]["x-oo-options"]
        assert [o["value"] for o in pen_opts] == [pen3], f"应仅列出并处吊销的处罚案件，实际为: {pen_opts}"
        assert "深圳星海智能科技有限公司" in pen_opts[0]["label"]
        assert "沪罚〔2026〕0003号" in pen_opts[0]["label"]
        assert not _RAW_ACTOR_PREFIX_RE.search(pen_opts[0]["label"])

        # 3) [P2-2] 市场主体登记主档列表：前 8 列均为核心非脱敏监管字段，脱敏列后置至最后两列且保持 ***
        tbl_card = srv.call_tool(
            "query_objects",
            {"session_id": sid_approval, "entity": "EnterpriseSubject", "view_mode": "table"},
        )["data"]["card"]["payload"]
        col_names = [c["name"] for c in tbl_card["columns"]]
        assert col_names[:8] == [
            "subject_id",
            "status",
            "uscc",
            "enterprise_name",
            "legal_rep_name",
            "registered_capital",
            "credit_grade",
            "outstanding_fine_amount",
        ]
        assert all(not c["masked"] for c in tbl_card["columns"][:8])
        assert col_names[-2:] == ["legal_rep_id_no", "legal_rep_phone"]
        assert all(row["legal_rep_id_no"] == "***" and row["legal_rep_phone"] == "***" for row in tbl_card["rows"])

        # 4) 字段标签规范中文化：不再残留生硬的「账号」称谓
        for ecls in (
            dom.EnterpriseSubject,
            dom.RegistrationApplication,
            dom.RegistrationArchive,
            dom.BlacklistRecord,
            dom.AdministrativePenalty,
            dom.FineSettlementLedger,
        ):
            for fname, fmeta in ecls.__oo_fields__.items():
                assert "账号" not in (fmeta.description or ""), f"{ecls.__name__}.{fname} 仍含「账号」: {fmeta.description}"
    finally:
        srv.session_manager.close_all()


def test_ratchet_meta_auditor_backfill_paths_objection_clear_revoke_and_issued_penalty_revoke(tmp_path: Path) -> None:
    """[Meta-Auditor 盲区补测棘轮] 异议核查恢复与撤销双分支、已下达处罚撤销、核准阶段驳回及双世界同态对账。"""
    db_file = tmp_path / "meta_backfill.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        intake = rt.osdk(_actor("RegistrationIntakeRole", "human:intake_lin"))
        approval = rt.osdk(_actor("RegistrationApprovalRole", "human:approval_zhou"))
        enforce = rt.osdk(_actor("EnforcementOfficerRole", "human:enforce_zheng"))
        legal_shen = rt.osdk(_actor("LegalSupervisionRole", "human:legal_shen"))
        public_sdk = rt.osdk(Actor(actor_id="public:visitor", role="__public__", unmasked=False))

        est = _establish_subject(
            rt,
            company_name="苏州光启精密光学有限公司",
            legal_representative="林嘉豪",
            legal_rep_actor_id="organ:legal_rep_lin",
            decision_no="苏市监设准〔2026〕01号",
        )
        subj_id, uscc = str(est["subject_id"]), str(est["uscc"])

        # 1) 变更登记 -> 异议核查 -> 核查无误解除恢复（APPROVED -> OBJECTION_CHECKING -> APPROVED）
        chg1 = intake.services.invoke(
            dom.SamrRegistryService,
            "submit_change_application",
            subject_id=subj_id,
            change_type="法定代表人变更",
            new_legal_representative="陈宏伟",
            new_legal_rep_id_no="310115198206153219",
            new_legal_rep_phone="13800138999",
            legal_rep_actor_id="organ:legal_rep_chen",
        ).return_value
        _complete_verify(rt, item_id=chg1["verify_item_id"], legal_rep_actor_id="organ:legal_rep_chen")
        intake.services.invoke(dom.SamrRegistryService, "complete_intake_review", app_id=chg1["app_id"])
        approval.services.invoke(
            dom.SamrRegistryService, "approve_registration", app_id=chg1["app_id"], decision_no="苏市监变准〔2026〕01号"
        )

        legal_shen.services.invoke(
            dom.SamrRegistryService,
            "raise_registration_objection",
            app_id=chg1["app_id"],
            objection_reason="股东质疑决议送达程序",
        )
        assert approval.objects(dom.EnterpriseSubject).get(subj_id).credit_grade == "C"
        legal_shen.services.invoke(
            dom.SamrRegistryService,
            "clear_registration_objection",
            app_id=chg1["app_id"],
            conclusion="经核查股东会决议程序合法有效，异议不成立",
        )
        assert approval.objects(dom.RegistrationApplication).get(chg1["app_id"]).status == "APPROVED"
        assert approval.objects(dom.EnterpriseSubject).get(subj_id).objection_hold is False
        assert approval.objects(dom.EnterpriseSubject).get(subj_id).credit_grade == "A"

        # 2) 二次变更 -> 异议核查 -> 核查属实撤销登记决定（APPROVED -> OBJECTION_CHECKING -> REVOKED_DECISION）
        chg2 = intake.services.invoke(
            dom.SamrRegistryService,
            "submit_change_application",
            subject_id=subj_id,
            change_type="法定代表人变更",
            new_legal_representative="赵明月",
            new_legal_rep_id_no="310115199001015522",
            new_legal_rep_phone="13600136666",
            legal_rep_actor_id="organ:legal_rep_zhao",
        ).return_value
        _complete_verify(rt, item_id=chg2["verify_item_id"], legal_rep_actor_id="organ:legal_rep_zhao")
        intake.services.invoke(dom.SamrRegistryService, "complete_intake_review", app_id=chg2["app_id"])
        approval.services.invoke(
            dom.SamrRegistryService, "approve_registration", app_id=chg2["app_id"], decision_no="苏市监变准〔2026〕02号"
        )
        legal_shen.services.invoke(
            dom.SamrRegistryService,
            "raise_registration_objection",
            app_id=chg2["app_id"],
            objection_reason="司法鉴定发现签字伪造",
        )
        legal_shen.services.invoke(
            dom.SamrRegistryService,
            "revoke_registration_decision",
            app_id=chg2["app_id"],
            revocation_decision_no="苏市监撤登〔2026〕01号",
            reason="查实冒名签字，依法撤销变更登记并回退法定代表人",
        )
        assert approval.objects(dom.RegistrationApplication).get(chg2["app_id"]).status == "REVOKED_DECISION"
        assert approval.objects(dom.EnterpriseSubject).get(subj_id).legal_rep_name == "陈宏伟"

        # 3) 初审通过后由核准发照岗作不予登记驳回（REVIEWED -> REJECTED）
        sub_rev_rej = intake.services.invoke(
            dom.SamrRegistryService,
            "submit_establishment_application",
            company_name="核准驳回测试有限公司",
            legal_representative="林嘉豪",
            legal_rep_id_no="310115198506181234",
            legal_rep_phone="13800138222",
            legal_rep_actor_id="organ:legal_rep_lin",
            registered_capital=Decimal("100.00"),
            shareholders=[dom.ShareholderContributionInput(shareholder_name="林嘉豪", subscribed_capital=Decimal("100.00"))],
        ).return_value
        _complete_verify(rt, item_id=sub_rev_rej["verify_item_id"], legal_rep_actor_id="organ:legal_rep_lin")
        intake.services.invoke(dom.SamrRegistryService, "complete_intake_review", app_id=sub_rev_rej["app_id"])
        approval.services.invoke(
            dom.SamrRegistryService,
            "reject_registration_application",
            app_id=sub_rev_rej["app_id"],
            reason="核准复审发现名称涉嫌与驰名商标冲突，不予登记",
        )
        assert approval.objects(dom.RegistrationApplication).get(sub_rev_rej["app_id"]).status == "REJECTED"

        # 4) 已下达生效处罚经法制监督撤销（ISSUED -> REVOKED_CASE），待清偿罚款清零且对外公开档案隐藏已撤案
        pen_issued = enforce.services.invoke(
            dom.SamrRegistryService,
            "draft_administrative_penalty",
            subject_id=subj_id,
            decision_no="苏市监罚字〔2026〕撤02号",
            violation_fact="行政复议发现适用法律条款有误",
            fine_principal=Decimal("15000.00"),
        ).return_value["penalty_id"]
        legal_shen.services.invoke(dom.SamrRegistryService, "approve_administrative_penalty", penalty_id=pen_issued)
        assert approval.objects(dom.EnterpriseSubject).get(subj_id).outstanding_fine_amount == Decimal("15000.00")

        legal_shen.services.invoke(
            dom.SamrRegistryService,
            "revoke_administrative_penalty",
            penalty_id=pen_issued,
            reason="行政复议决定撤销该处罚决定",
        )
        assert approval.objects(dom.AdministrativePenalty).get(pen_issued).status == "REVOKED_CASE"
        assert approval.objects(dom.EnterpriseSubject).get(subj_id).outstanding_fine_amount == Decimal("0.00")
        pub_archive = public_sdk.services.invoke(
            dom.PublicCreditPortal, "query_enterprise_credit", subject_ref=uscc
        )
        assert pub_archive["行政处罚公示"] == []

        # 双世界对账零差额
        rep = DifferentialFalsifier().evaluate(
            rt, probe=build_reconciliation_probe(rt), run_bfs_exploration=False, run_adversarial=True
        )
        assert rep.verdict == "CORROBORATED", f"双世界对账失败: {rep.counterexamples}"
        assert not rep.coverage.homomorphism_mismatches
        assert not rep.coverage.outbox_failures
        assert rep.adversarial_escapes == 0
    finally:
        rt.close()
