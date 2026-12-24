"""中国市场监督管理与工商登记领域纯 PIM 契约、国标 USCC、法定红线与职责分离回归测试。"""

from __future__ import annotations

from decimal import Decimal
import json
from pathlib import Path
import subprocess
import sys

import pytest

from examples.cn_aic_samr.domain.cn_aic_samr_domain import (
    AbnormalDirectoryRecord,
    AdministrativePenalty,
    AnnualReport,
    BlacklistRecord,
    EnterpriseSubject,
    FineSettlementLedger,
    PublicCreditPortal,
    RegistrationApplication,
    RegistrationArchive,
    SamrCreditRepairWorkItem,
    SamrIdentityVerifyWorkItem,
    SamrLegalReviewWorkItem,
    SamrRegistryService,
    ShareholderContributionInput,
    ShareholderRecord,
    StdAttestationRegistryService,
    cn_aic_samr,
    compute_uscc_check_digit,
    generate_cn_uscc,
    validate_cn_uscc,
)
from openontology import Actor
from openontology.errors import (
    InvariantError,
    PermissionDeniedError,
    SideChannelViolationError,
)
from openontology.runtime import OntologyRuntime
from openontology.runtime.falsifier import DifferentialFalsifier

DOMAIN_FILE = Path(__file__).resolve().parents[1] / "domain" / "cn_aic_samr_domain.py"


def _actor(role: str, actor_id: str | None = None) -> Actor:
    return Actor(actor_id=actor_id or f"test:{role}", role=role)


def _complete_identity_verify(
    rt: OntologyRuntime,
    *,
    intake_sdk: object,
    item_id: str,
    legal_rep_actor_id: str,
    verified: bool = True,
) -> None:
    rep_sdk = rt.osdk(Actor(actor_id=legal_rep_actor_id, role="LegalRepTerminal"))
    rep_sdk.work_items.start(item_id)
    rep_sdk.work_items.complete(
        item_id,
        resolution="实名核验通过" if verified else "非本人申请拒绝确认",
        result_payload={"verified": verified, "verify_note": "本人终端签报"},
    )
    intake_sdk.services.invoke(SamrRegistryService, "apply_identity_verify_receipt", item_id=item_id)


def _establish_enterprise(
    rt: OntologyRuntime,
    *,
    name: str = "京华精密制造有限公司",
    uscc: str = "",
    legal_rep_name: str = "陈宏伟",
    legal_rep_id_no: str = "110105198206153219",
    legal_rep_phone: str = "13800138999",
    legal_rep_actor_id: str = "organ:legal_rep_chen",
    capital: Decimal = Decimal("1000.00"),
    shareholders: list[ShareholderContributionInput] | None = None,
    decision_no: str = "京市监登准字〔2026〕0001号",
) -> dict[str, object]:
    intake = rt.osdk(_actor("RegistrationIntakeRole", "human:intake_lin"))
    approval = rt.osdk(_actor("RegistrationApprovalRole", "human:approval_zhou"))
    sh = shareholders or [
        ShareholderContributionInput(shareholder_name="陈宏伟", subscribed_capital=Decimal("600.00")),
        ShareholderContributionInput(shareholder_name="华创投资中心", subscribed_capital=Decimal("400.00")),
    ]
    sub = intake.services.invoke(
        SamrRegistryService,
        "submit_establishment_application",
        company_name=name,
        legal_representative=legal_rep_name,
        legal_rep_id_no=legal_rep_id_no,
        legal_rep_phone=legal_rep_phone,
        legal_rep_actor_id=legal_rep_actor_id,
        registered_capital=capital,
        shareholders=sh,
        proposed_uscc=uscc,
        internal_review_opinion="内部审查备注：高风险重点核查企业，不得对外披露",
    ).return_value
    _complete_identity_verify(
        rt,
        intake_sdk=intake,
        item_id=sub["verify_item_id"],
        legal_rep_actor_id=legal_rep_actor_id,
    )
    intake.services.invoke(SamrRegistryService, "complete_intake_review", app_id=sub["app_id"])
    return approval.services.invoke(
        SamrRegistryService,
        "approve_registration",
        app_id=sub["app_id"],
        decision_no=decision_no,
    ).return_value


def test_pim_gates_strict_warnings_and_falsifier_clean() -> None:
    """全量纯 PIM 门禁、抗 EAV、M0 就绪度与对抗证伪须 100% 全绿。"""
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
                "'pim_gate_ok': s.pim_gate_ok, 'pim_violations': s.pim_violations, "
                "'pim_warnings': s.pim_warnings, 'eav_violations': s.eav_violations, "
                "'adversarial_escapes': s.adversarial_escapes, 'dirty_external_writes': s.dirty_external_writes, "
                "'falsifier_verdict': s.falsifier_verdict, 'passed': s.passed"
                "}, ensure_ascii=False))"
            ),
            str(DOMAIN_FILE),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    snap = json.loads(proc.stdout.strip().splitlines()[-1])
    assert snap["pim_gate_ok"], f"PIM violations: {snap['pim_violations']}"
    assert not snap["pim_warnings"], f"PIM warnings: {snap['pim_warnings']}"
    assert not snap["eav_violations"], f"EAV violations: {snap['eav_violations']}"
    assert snap["adversarial_escapes"] == 0
    assert snap["dirty_external_writes"] == 0
    assert snap["falsifier_verdict"] == "CORROBORATED"
    assert snap["passed"]


def test_gb32100_uscc_validation_and_enforcement() -> None:
    """GB 32100-2015 18 位统一社会信用代码算法精确校验，所有非法编码均强拦截为 INVALID_CN_USCC。"""
    # 验证 1/5/9/Y 四类合法登记管理部门代码均可准确计算第 18 位校验位
    for dept in ("1", "5", "9", "Y"):
        code = generate_cn_uscc(dept_code=dept, category_code="1", region_code="110105", org_seq="MA0012345")
        assert len(code) == 18
        assert validate_cn_uscc(code) is True
        assert compute_uscc_check_digit(code[:17]) == code[17]

    valid_uscc = generate_cn_uscc(dept_code="9", category_code="1", region_code="310115", org_seq="MA7788991")
    # 篡改最后一位校验码
    wrong_check = valid_uscc[:17] + ("0" if valid_uscc[17] != "0" else "1")
    assert validate_cn_uscc(wrong_check) is False
    # 非法首位登记管理部门代码（非 1/5/9/Y）
    bad_dept = "2" + valid_uscc[1:]
    assert validate_cn_uscc(bad_dept) is False
    # 包含禁用字母 I/O/S/V/Z
    for bad_ch in ("I", "O", "S", "V", "Z"):
        assert validate_cn_uscc(f"91110105MA00000{bad_ch}11") is False
    # 长度错误
    assert validate_cn_uscc("91110105") is False

    rt = OntologyRuntime(cn_aic_samr, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        intake = rt.osdk(_actor("RegistrationIntakeRole", "human:intake_lin"))
        for illegal_uscc in (wrong_check, bad_dept, "91110105MA00000O11", "BAD-USCC"):
            with pytest.raises(InvariantError) as exc:
                intake.services.invoke(
                    SamrRegistryService,
                    "submit_establishment_application",
                    company_name="非法编码测试企业",
                    legal_representative="陈宏伟",
                    legal_rep_id_no="110105198001011234",
                    legal_rep_phone="13900001111",
                    legal_rep_actor_id="organ:legal_rep_chen",
                    registered_capital=Decimal("500.00"),
                    shareholders=[ShareholderContributionInput(shareholder_name="陈宏伟", subscribed_capital=Decimal("500.00"))],
                    proposed_uscc=illegal_uscc,
                )
            assert exc.value.code == "INVALID_CN_USCC"
    finally:
        rt.close()


def test_establishment_sod_realname_isolation_change_and_capital_reduction() -> None:
    """设立实名隔离、受理核准互斥、法定代表人变更 USCC 守恒、股东出资守恒与减资债权人保护闭环。"""
    rt = OntologyRuntime(cn_aic_samr, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        intake = rt.osdk(_actor("RegistrationIntakeRole", "human:intake_lin"))
        approval = rt.osdk(_actor("RegistrationApprovalRole", "human:approval_zhou"))
        other_rep = rt.osdk(Actor(actor_id="organ:legal_rep_lin", role="LegalRepTerminal"))

        # 1) 股东出资合计 != 注册资本 -> 强拦截
        with pytest.raises(InvariantError) as exc_cap:
            intake.services.invoke(
                SamrRegistryService,
                "submit_establishment_application",
                company_name="出资不平科技公司",
                legal_representative="陈宏伟",
                legal_rep_id_no="110105198001011234",
                legal_rep_phone="13900001111",
                legal_rep_actor_id="organ:legal_rep_chen",
                registered_capital=Decimal("1000.00"),
                shareholders=[ShareholderContributionInput(shareholder_name="陈宏伟", subscribed_capital=Decimal("800.00"))],
            )
        assert exc_cap.value.code == "CAPITAL_CONSERVATION_MISMATCH"

        # 2) 设立申请 -> 实名未核验禁止初审放行 -> 跨人不可认领他人实名待办 -> 补正后通过初审
        valid_uscc = generate_cn_uscc(dept_code="9", category_code="1", region_code="110105", org_seq="MA2026001")
        sub = intake.services.invoke(
            SamrRegistryService,
            "submit_establishment_application",
            company_name="华星智能装备有限公司",
            legal_representative="陈宏伟",
            legal_rep_id_no="110105198206153219",
            legal_rep_phone="13800138999",
            legal_rep_actor_id="organ:legal_rep_chen",
            registered_capital=Decimal("1000.00"),
            shareholders=[
                ShareholderContributionInput(shareholder_name="陈宏伟", subscribed_capital=Decimal("600.00")),
                ShareholderContributionInput(shareholder_name="海河产业基金", subscribed_capital=Decimal("400.00")),
            ],
            proposed_uscc=valid_uscc,
        ).return_value

        with pytest.raises(InvariantError) as exc_id:
            intake.services.invoke(SamrRegistryService, "complete_intake_review", app_id=sub["app_id"])
        assert exc_id.value.code == "IDENTITY_VERIFY_REQUIRED"

        # 他人尝试认领陈宏伟的实名待办被权限拦截
        with pytest.raises(PermissionDeniedError):
            other_rep.work_items.start(sub["verify_item_id"])

        # 补正通知流程
        intake.services.invoke(
            SamrRegistryService,
            "request_supplement",
            app_id=sub["app_id"],
            supplement_notice="请补充法定代表人实名核验确认",
        )
        _complete_identity_verify(
            rt, intake_sdk=intake, item_id=sub["verify_item_id"], legal_rep_actor_id="organ:legal_rep_chen"
        )
        intake.services.invoke(SamrRegistryService, "complete_intake_review", app_id=sub["app_id"])

        # 受理初审岗严禁越权核准发照
        with pytest.raises(PermissionDeniedError):
            approval_attempt = intake.services.invoke(
                SamrRegistryService,
                "approve_registration",
                app_id=sub["app_id"],
                decision_no="越权发照-01",
            )
            assert approval_attempt is None

        # 同一自然人跨岗扮演核准发照岗 -> 严厉拦截 REGISTRATION_SOD_VIOLATION
        same_person_approval = rt.osdk(_actor("RegistrationApprovalRole", "human:intake_lin"))
        with pytest.raises(InvariantError) as exc_sod:
            same_person_approval.services.invoke(
                SamrRegistryService,
                "approve_registration",
                app_id=sub["app_id"],
                decision_no="同人自批-01",
            )
        assert exc_sod.value.code == "REGISTRATION_SOD_VIOLATION"

        # 独立核准发照岗核准设立
        approved = approval.services.invoke(
            SamrRegistryService,
            "approve_registration",
            app_id=sub["app_id"],
            decision_no="京市监设准〔2026〕01号",
        ).return_value
        subj_id = approved["subject_id"]
        assert approved["uscc"] == valid_uscc
        assert approved["archive_version"] == 1

        # 3) 法定代表人变更（exam_01）：USCC 保持不变、档案递增留痕
        chg_rep = intake.services.invoke(
            SamrRegistryService,
            "submit_change_application",
            subject_id=subj_id,
            change_type="法定代表人变更",
            new_legal_representative="林嘉豪",
            new_legal_rep_id_no="310115198509224418",
            new_legal_rep_phone="13700137888",
            legal_rep_actor_id="organ:legal_rep_lin",
        ).return_value
        _complete_identity_verify(
            rt, intake_sdk=intake, item_id=chg_rep["verify_item_id"], legal_rep_actor_id="organ:legal_rep_lin"
        )
        intake.services.invoke(SamrRegistryService, "complete_intake_review", app_id=chg_rep["app_id"])
        chg_done = approval.services.invoke(
            SamrRegistryService,
            "approve_registration",
            app_id=chg_rep["app_id"],
            decision_no="京市监变准〔2026〕02号",
        ).return_value
        assert chg_done["uscc"] == valid_uscc
        assert chg_done["archive_version"] == 2
        ent = approval.objects(EnterpriseSubject).get(subj_id)
        assert ent.legal_rep_name == "林嘉豪"

        # 4) 减资登记红线（cons_03）：缺债权人通知/公告凭证、存在未清偿到期债务均强拦截
        with pytest.raises(InvariantError) as exc_vouch:
            intake.services.invoke(
                SamrRegistryService,
                "submit_change_application",
                subject_id=subj_id,
                change_type="注册资本变更",
                new_registered_capital=Decimal("600.00"),
                shareholders=[ShareholderContributionInput(shareholder_name="林嘉豪", subscribed_capital=Decimal("600.00"))],
                legal_rep_actor_id="organ:legal_rep_lin",
            )
        assert exc_vouch.value.code == "CAPITAL_REDUCTION_CREDITOR_VOUCHER_MISSING"

        with pytest.raises(InvariantError) as exc_debt:
            intake.services.invoke(
                SamrRegistryService,
                "submit_change_application",
                subject_id=subj_id,
                change_type="注册资本变更",
                new_registered_capital=Decimal("600.00"),
                shareholders=[ShareholderContributionInput(shareholder_name="林嘉豪", subscribed_capital=Decimal("600.00"))],
                legal_rep_actor_id="organ:legal_rep_lin",
                creditor_notice_voucher="通知送达-01",
                creditor_announcement_voucher="公示公告-01",
                has_unpaid_matured_debt=True,
            )
        assert exc_debt.value.code == "UNPAID_DEBT_BLOCKS_REDUCTION"

        # 齐备债权人保护凭证且无未清偿债务 -> 合规减资通过且股东认缴严格守恒
        chg_cap = intake.services.invoke(
            SamrRegistryService,
            "submit_change_application",
            subject_id=subj_id,
            change_type="注册资本变更",
            new_registered_capital=Decimal("600.00"),
            shareholders=[
                ShareholderContributionInput(shareholder_name="林嘉豪", subscribed_capital=Decimal("360.00")),
                ShareholderContributionInput(shareholder_name="海河产业基金", subscribed_capital=Decimal("240.00")),
            ],
            legal_rep_actor_id="organ:legal_rep_lin",
            creditor_notice_voucher="十日通知送达-2026-01",
            creditor_announcement_voucher="三十日公示系统公告-2026-01",
            has_unpaid_matured_debt=False,
        ).return_value
        _complete_identity_verify(
            rt, intake_sdk=intake, item_id=chg_cap["verify_item_id"], legal_rep_actor_id="organ:legal_rep_lin"
        )
        intake.services.invoke(SamrRegistryService, "complete_intake_review", app_id=chg_cap["app_id"])
        approval.services.invoke(
            SamrRegistryService,
            "approve_registration",
            app_id=chg_cap["app_id"],
            decision_no="京市监减准〔2026〕03号",
        )
        assert approval.objects(EnterpriseSubject).get(subj_id).registered_capital == Decimal("600.00")
        active_sh = approval.objects(ShareholderRecord).where(subject_id=subj_id, status="ACTIVE").all()
        assert sum(r.subscribed_capital for r in active_sh) == Decimal("600.00")
    finally:
        rt.close()


def test_objection_hold_and_irreversible_archive_revocation() -> None:
    """异议核查冻结阻断新变更与注销、撤销变更须原核准人回避且原始不可变档案留痕。"""
    rt = OntologyRuntime(cn_aic_samr, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        intake = rt.osdk(_actor("RegistrationIntakeRole", "human:intake_lin"))
        approval = rt.osdk(_actor("RegistrationApprovalRole", "human:approval_zhou"))
        legal_shen = rt.osdk(_actor("LegalSupervisionRole", "human:legal_shen"))
        same_as_approver = rt.osdk(_actor("LegalSupervisionRole", "human:approval_zhou"))

        est = _establish_enterprise(rt, name="博远生物科技有限公司")
        subj_id = est["subject_id"]

        chg = intake.services.invoke(
            SamrRegistryService,
            "submit_change_application",
            subject_id=subj_id,
            change_type="法定代表人变更",
            new_legal_representative="赵明月",
            new_legal_rep_id_no="110108199001015522",
            legal_rep_actor_id="organ:legal_rep_zhao",
        ).return_value
        _complete_identity_verify(
            rt, intake_sdk=intake, item_id=chg["verify_item_id"], legal_rep_actor_id="organ:legal_rep_zhao"
        )
        intake.services.invoke(SamrRegistryService, "complete_intake_review", app_id=chg["app_id"])
        approval.services.invoke(
            SamrRegistryService, "approve_registration", app_id=chg["app_id"], decision_no="京变准〔2026〕10号"
        )

        # 法制监督发起异议核查冻结
        legal_shen.services.invoke(
            SamrRegistryService,
            "raise_registration_objection",
            app_id=chg["app_id"],
            objection_reason="原股东举报变更决议签名系伪造",
        )
        # 异议核查期间硬阻断新变更与注销
        with pytest.raises(InvariantError) as exc_chg:
            intake.services.invoke(
                SamrRegistryService,
                "submit_change_application",
                subject_id=subj_id,
                change_type="法定代表人变更",
                new_legal_representative="陈宏伟",
                new_legal_rep_id_no="110105198206153219",
                legal_rep_actor_id="organ:legal_rep_chen",
            )
        assert exc_chg.value.code == "OBJECTION_BLOCKS_CHANGE"

        with pytest.raises(InvariantError) as exc_dereg:
            intake.services.invoke(
                SamrRegistryService,
                "submit_deregistration_application",
                subject_id=subj_id,
                legal_rep_actor_id="organ:legal_rep_zhao",
            )
        assert exc_dereg.value.code == "OBJECTION_BLOCKS_DEREGISTER"

        # 原核准人跨岗尝试撤销自己核准的变更 -> 利益回避拦截
        with pytest.raises(InvariantError) as exc_same:
            same_as_approver.services.invoke(
                SamrRegistryService,
                "revoke_registration_decision",
                app_id=chg["app_id"],
                revocation_decision_no="京撤登〔2026〕01号",
                reason="查实冒名变更",
            )
        assert exc_same.value.code == "REVOKE_DECISION_SAME_ACTOR"

        # 独立法制监督人员撤销变更 -> 恢复原法定代表人、追加档案而不删历史记录
        legal_shen.services.invoke(
            SamrRegistryService,
            "revoke_registration_decision",
            app_id=chg["app_id"],
            revocation_decision_no="京撤登〔2026〕01号",
            reason="经司法鉴定签字系伪造，依法撤销本次变更登记",
        )
        ent = legal_shen.objects(EnterpriseSubject).get(subj_id)
        assert ent.legal_rep_name == "陈宏伟"
        assert ent.objection_hold is False
        archives = legal_shen.objects(RegistrationArchive).where(subject_id=subj_id).all()
        assert len(archives) == 4  # ESTABLISH + CHANGE_LEGAL_REP + OBJECTION_HOLD + REVOKE_CHANGE
    finally:
        rt.close()


def test_penalty_surcharge_cap_fine_settlement_sod_and_refund() -> None:
    """行政处罚三权分离、每日3%加处罚款封顶本金、非税一码一对账、部分核销与超缴退付守恒。"""
    rt = OntologyRuntime(cn_aic_samr, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        enforce = rt.osdk(_actor("EnforcementOfficerRole", "human:enforce_zheng"))
        legal = rt.osdk(_actor("LegalSupervisionRole", "human:legal_shen"))
        finance = rt.osdk(_actor("FineSettlementRole", "human:finance_qian"))
        public_sdk = rt.osdk(Actor(actor_id="public:payer", role="__public__", unmasked=False))

        est1 = _establish_enterprise(rt, name="宏远化工贸易有限公司", decision_no="设准-01")
        est2 = _establish_enterprise(rt, name="盛达物流有限公司", decision_no="设准-02")
        subj1, subj2 = est1["subject_id"], est2["subject_id"]

        # 1) 执法拟定处罚 -> 执法岗不可自审批准 -> 法制岗审核下达
        pen1 = enforce.services.invoke(
            SamrRegistryService,
            "draft_administrative_penalty",
            subject_id=subj1,
            decision_no="市监罚字〔2026〕101号",
            violation_fact="虚假宣传并销售不合格工业原料",
            fine_principal=Decimal("100000.00"),
            case_clue_secret="举报人实名线索：严禁对外公开",
        ).return_value["penalty_id"]

        with pytest.raises(PermissionDeniedError):
            enforce.services.invoke(SamrRegistryService, "approve_administrative_penalty", penalty_id=pen1)

        legal.services.invoke(SamrRegistryService, "approve_administrative_penalty", penalty_id=pen1)
        assert legal.objects(EnterpriseSubject).get(subj1).outstanding_fine_amount == Decimal("100000.00")

        # 2) 加处罚款每日 3% 封顶不超过本金（50天=150% -> 强制封顶 100000.00）
        s1 = enforce.services.invoke(
            SamrRegistryService, "assess_late_fine_surcharge", penalty_id=pen1, overdue_days=50
        ).return_value
        assert s1["late_surcharge"] == "100000.00"
        assert s1["total_payable"] == "200000.00"
        assert s1["capped_at_principal"] is True

        # 3) 无批准文书减免被拒；有正式文书减免成功
        with pytest.raises(InvariantError) as exc_waive:
            legal.services.invoke(
                SamrRegistryService,
                "waive_or_reduce_penalty",
                penalty_id=pen1,
                waiver_decision_no="",
                reduced_principal=Decimal("50000.00"),
            )
        assert exc_waive.value.code == "WAIVER_DOC_REQUIRED"
        legal.services.invoke(
            SamrRegistryService,
            "waive_or_reduce_penalty",
            penalty_id=pen1,
            waiver_decision_no="局长办公会减免〔2026〕05号",
            reduced_principal=Decimal("50000.00"),
        )
        # 本金 5万 + 加处罚款封顶同步压降至 5万 = 10万
        assert legal.objects(AdministrativePenalty).get(pen1).total_payable == Decimal("100000.00")

        # 4) 罚缴分离：执法岗与同自然人禁止核销；默认未勾选禁止核销；查无非税凭证禁止核销；超时只能挂起
        with pytest.raises(PermissionDeniedError):
            enforce.services.invoke(
                SamrRegistryService,
                "settle_penalty_fine",
                penalty_id=pen1,
                payment_code="NTX-101-A",
                paid_amount=Decimal("100000.00"),
                reconciled_confirmed=True,
            )
        same_person_fin = rt.osdk(_actor("FineSettlementRole", "human:enforce_zheng"))
        with pytest.raises(InvariantError) as exc_fsod:
            same_person_fin.services.invoke(
                SamrRegistryService,
                "settle_penalty_fine",
                penalty_id=pen1,
                payment_code="NTX-101-A",
                paid_amount=Decimal("100000.00"),
                reconciled_confirmed=True,
            )
        assert exc_fsod.value.code == "FINE_SETTLEMENT_SOD_VIOLATION"

        finance.services.invoke(SamrRegistryService, "mark_fine_reconciliation_pending", penalty_id=pen1)
        assert finance.objects(AdministrativePenalty).get(pen1).status == "RECONCILING"

        # 未手动勾选已缴讫（默认 False）-> 强拦截
        with pytest.raises(InvariantError) as exc_unconf:
            finance.services.invoke(
                SamrRegistryService,
                "settle_penalty_fine",
                penalty_id=pen1,
                payment_code="NTX-101-UNCONF",
                paid_amount=Decimal("100000.00"),
            )
        assert exc_unconf.value.code == "NONTAX_VOUCHER_REQUIRED"

        # 勾选确认但无真实非税缴款凭证 -> 严禁放行手工核销
        with pytest.raises(InvariantError) as exc_novch:
            finance.services.invoke(
                SamrRegistryService,
                "settle_penalty_fine",
                penalty_id=pen1,
                payment_code="NTX-101-MISSING",
                paid_amount=Decimal("100000.00"),
                reconciled_confirmed=True,
            )
        assert exc_novch.value.code == "NONTAX_VOUCHER_NOT_FOUND"

        # 5) 当事人经对外财政非税电子缴款生成真实国库凭证 -> 部分缴纳 PARTIALLY_PAID；超缴剩余额 -> SETTLED 并支持按差额退付；跨案复用缴款码强拦截
        public_sdk.services.invoke(
            PublicCreditPortal,
            "pay_administrative_fine",
            decision_no="市监罚字〔2026〕101号",
            paid_amount=Decimal("40000.00"),
            payment_code="NTX-101-PART1",
        )
        finance.services.invoke(
            SamrRegistryService,
            "settle_penalty_fine",
            penalty_id=pen1,
            payment_code="NTX-101-PART1",
            paid_amount=Decimal("40000.00"),
            reconciled_confirmed=True,
        )
        assert finance.objects(AdministrativePenalty).get(pen1).status == "PARTIALLY_PAID"
        assert finance.objects(EnterpriseSubject).get(subj1).outstanding_fine_amount == Decimal("60000.00")

        # 第二笔实缴 65000（超缴 5000）-> 仅冲销 60000 并结清，记录 5000 可退差额
        public_sdk.services.invoke(
            PublicCreditPortal,
            "pay_administrative_fine",
            decision_no="市监罚字〔2026〕101号",
            paid_amount=Decimal("65000.00"),
            payment_code="NTX-101-PART2",
        )
        finance.services.invoke(
            SamrRegistryService,
            "settle_penalty_fine",
            penalty_id=pen1,
            payment_code="NTX-101-PART2",
            paid_amount=Decimal("65000.00"),
            reconciled_confirmed=True,
        )
        assert finance.objects(AdministrativePenalty).get(pen1).status == "SETTLED"
        assert finance.objects(EnterpriseSubject).get(subj1).outstanding_fine_amount == Decimal("0.00")

        # 超额退付被拦截，准确退还 5000 差额通过
        with pytest.raises(InvariantError) as exc_ref:
            finance.services.invoke(
                SamrRegistryService,
                "refund_overpaid_fine",
                penalty_id=pen1,
                payment_code="NTX-101-PART2",
                refund_amount=Decimal("5000.01"),
            )
        assert exc_ref.value.code == "FINE_REFUND_OVERFLOW"
        finance.services.invoke(
            SamrRegistryService,
            "refund_overpaid_fine",
            penalty_id=pen1,
            payment_code="NTX-101-PART2",
            refund_amount=Decimal("5000.00"),
        )

        # 另一案件尝试复用 NTX-101-PART1 -> 跨案复用红线强拦截
        pen2 = enforce.services.invoke(
            SamrRegistryService,
            "draft_administrative_penalty",
            subject_id=subj2,
            decision_no="市监罚字〔2026〕102号",
            violation_fact="未按规定明码标价",
            fine_principal=Decimal("40000.00"),
        ).return_value["penalty_id"]
        legal.services.invoke(SamrRegistryService, "approve_administrative_penalty", penalty_id=pen2)
        with pytest.raises(InvariantError) as exc_cross:
            finance.services.invoke(
                SamrRegistryService,
                "settle_penalty_fine",
                penalty_id=pen2,
                payment_code="NTX-101-PART1",
                paid_amount=Decimal("40000.00"),
                reconciled_confirmed=True,
            )
        assert exc_cross.value.code == "CROSS_CASE_PAYMENT_CODE"
    finally:
        rt.close()


def test_abnormal_blacklist_credit_repair_sod_deregistration_and_revocation_privacy() -> None:
    """年报异常补报移出、黑名单异人信用修复、注销三路阻断、吊销不可逆终态与脱敏零泄露。"""
    rt = OntologyRuntime(cn_aic_samr, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        intake = rt.osdk(_actor("RegistrationIntakeRole", "human:intake_lin"))
        approval = rt.osdk(_actor("RegistrationApprovalRole", "human:approval_zhou"))
        credit = rt.osdk(_actor("CreditSupervisionRole", "human:credit_wu"))
        enforce = rt.osdk(_actor("EnforcementOfficerRole", "human:enforce_zheng"))
        finance = rt.osdk(_actor("FineSettlementRole", "human:finance_qian"))
        legal_shen = rt.osdk(_actor("LegalSupervisionRole", "human:legal_shen"))
        legal_han = rt.osdk(_actor("LegalSupervisionRole", "human:legal_han"))
        public_sdk = rt.osdk(Actor(actor_id="public:visitor", role="__public__", unmasked=False))

        secret_id = "110105198206153219"
        secret_phone = "13800138999"
        est = _establish_enterprise(
            rt,
            name="星辰新能源材料有限公司",
            legal_rep_id_no=secret_id,
            legal_rep_phone=secret_phone,
        )
        subj_id = est["subject_id"]
        uscc = est["uscc"]

        # 1) 逾期未报年报列入经营异常 -> 未补报不可移出 -> 注销被阻断
        abn_id = credit.services.invoke(
            SamrRegistryService,
            "list_abnormal_directory",
            subject_id=subj_id,
            decision_no="京异列〔2026〕01号",
            reason_code="OVERDUE_ANNUAL_REPORT",
        ).return_value["record_id"]

        with pytest.raises(InvariantError) as exc_rem:
            credit.services.invoke(
                SamrRegistryService,
                "remove_abnormal_directory",
                record_id=abn_id,
                removed_decision_no="京异移〔2026〕01号",
                remediation_note="未补报尝试移出",
            )
        assert exc_rem.value.code == "ANNUAL_REPORT_REMEDIATION_REQUIRED"

        with pytest.raises(InvariantError) as exc_dereg_abn:
            intake.services.invoke(
                SamrRegistryService,
                "submit_deregistration_application",
                subject_id=subj_id,
                legal_rep_actor_id="organ:legal_rep_chen",
            )
        assert exc_dereg_abn.value.code == "ABNORMAL_BLOCKS_DEREGISTER"

        # 补报年报 -> 移出经营异常
        rep_id = credit.services.invoke(
            SamrRegistryService,
            "file_annual_report",
            subject_id=subj_id,
            report_year=2025,
            is_overdue_remediation=True,
        ).return_value["report_id"]
        credit.services.invoke(SamrRegistryService, "rectify_annual_report", report_id=rep_id)
        credit.services.invoke(
            SamrRegistryService,
            "remove_abnormal_directory",
            record_id=abn_id,
            removed_decision_no="京异移〔2026〕01号",
            remediation_note="已核实补报2025年度报告并公示",
        )
        assert credit.objects(EnterpriseSubject).get(subj_id).abnormal_status == "NORMAL"

        # 2) 行政处罚 + 严重违法失信黑名单 -> 信用核验 active=False -> 未清偿罚款禁止信用修复（exam_02）
        pen_id = enforce.services.invoke(
            SamrRegistryService,
            "draft_administrative_penalty",
            subject_id=subj_id,
            decision_no="市监罚字〔2026〕201号",
            violation_fact="制售假冒伪劣动力电池电芯",
            fine_principal=Decimal("50000.00"),
            recommends_revocation=True,
            case_clue_secret="机密案源编号-CLUE-999",
        ).return_value["penalty_id"]
        legal_shen.services.invoke(SamrRegistryService, "approve_administrative_penalty", penalty_id=pen_id)

        blk_id = credit.services.invoke(
            SamrRegistryService,
            "propose_blacklist",
            subject_id=subj_id,
            decision_no="京严违列〔2026〕01号",
            reason="存在危害公共安全严重违法行为",
            internal_audit_remark="内部黑名单审查敏感备注-SECRET-888",
        ).return_value["blacklist_id"]
        legal_shen.services.invoke(SamrRegistryService, "approve_blacklist_listing", blacklist_id=blk_id)

        dto_blk = public_sdk.services.invoke(StdAttestationRegistryService, "verify_standing", subject_ref=uscc)
        assert dto_blk.standing == "blacklisted" and dto_blk.active is False

        with pytest.raises(InvariantError) as exc_unpaid_rep:
            credit.services.invoke(
                SamrRegistryService,
                "submit_credit_repair",
                blacklist_id=blk_id,
                violation_rectified=True,
                remediation_summary="未缴罚款企图修复",
            )
        assert exc_unpaid_rep.value.code == "UNPAID_FINE_BLOCKS_REPAIR"

        # 结清罚款 -> 提交信用修复 -> 同人(legal_shen)复核被拒 -> 异人(legal_han)准予修复 -> active 恢复 True
        public_sdk.services.invoke(
            PublicCreditPortal,
            "pay_administrative_fine",
            decision_no="市监罚字〔2026〕201号",
            paid_amount=Decimal("50000.00"),
            payment_code="NTX-2026-201",
        )
        finance.services.invoke(
            SamrRegistryService,
            "settle_penalty_fine",
            penalty_id=pen_id,
            payment_code="NTX-2026-201",
            paid_amount=Decimal("50000.00"),
            reconciled_confirmed=True,
        )
        credit.services.invoke(
            SamrRegistryService,
            "submit_credit_repair",
            blacklist_id=blk_id,
            violation_rectified=True,
            remediation_summary="罚款已全额缴清且涉案产品全部召回销毁",
            assignee_actor_id="human:legal_han",
        )
        with pytest.raises(InvariantError) as exc_same_rev:
            legal_shen.services.invoke(
                SamrRegistryService,
                "approve_credit_repair",
                blacklist_id=blk_id,
                repair_decision_no="京信修〔2026〕01号",
            )
        assert exc_same_rev.value.code == "CREDIT_REPAIR_SAME_REVIEWER"

        legal_han.services.invoke(
            SamrRegistryService,
            "approve_credit_repair",
            blacklist_id=blk_id,
            repair_decision_no="京信修〔2026〕01号",
        )
        dto_repaired = public_sdk.services.invoke(StdAttestationRegistryService, "verify_standing", subject_ref=uscc)
        assert dto_repaired.standing == "good_standing" and dto_repaired.active is True

        # 3) 吊销营业执照（exam_04 & regu_03）：永久不可逆终态，严禁改名复活或再次变更
        approval.services.invoke(
            SamrRegistryService,
            "revoke_business_license",
            subject_id=subj_id,
            penalty_id=pen_id,
            reason="依法执行吊销营业执照行政处罚决定",
        )
        dto_rev = public_sdk.services.invoke(StdAttestationRegistryService, "verify_standing", subject_ref=uscc)
        assert dto_rev.standing == "revoked" and dto_rev.active is False

        with pytest.raises(InvariantError) as exc_revive:
            intake.services.invoke(
                SamrRegistryService,
                "submit_change_application",
                subject_id=subj_id,
                change_type="法定代表人变更",
                new_legal_representative="企图复活人",
                new_legal_rep_id_no="110105199901011111",
                legal_rep_actor_id="organ:legal_rep_lin",
            )
        assert exc_revive.value.code == "REVOKED_TERMINAL_IRREVERSIBLE"

        # 4) 严格验证抗侧信道与零隐私泄露（公开门户 + 标准协议服务）
        with pytest.raises(SideChannelViolationError):
            intake.objects(EnterpriseSubject).where(legal_rep_id_no=secret_id).all()

        portal_list = public_sdk.services.invoke(PublicCreditPortal, "list_public_enterprises")
        portal_detail = public_sdk.services.invoke(PublicCreditPortal, "query_enterprise_credit", subject_ref=uscc)
        serialized = json.dumps(
            {
                "portal_list": portal_list,
                "portal_detail": portal_detail,
                "attestation": dto_rev.model_dump(mode="json"),
            },
            ensure_ascii=False,
        )
        for forbidden in (secret_id, secret_phone, "高风险重点核查企业", "CLUE-999", "SECRET-888"):
            assert forbidden not in serialized, f"Masked/sensitive content leaked: {forbidden}"

        # 5) 验证全部高风险不可逆动作均启用 requires_confirm=True
        for high_risk_op in (
            "SamrRegistryService.approve_deregistration",
            "SamrRegistryService.revoke_business_license",
            "SamrRegistryService.revoke_registration_decision",
            "SamrRegistryService.approve_administrative_penalty",
            "SamrRegistryService.approve_blacklist_listing",
            "SamrRegistryService.approve_credit_repair",
            "SamrRegistryService.waive_or_reduce_penalty",
            "SamrRegistryService.settle_penalty_fine",
            "SamrRegistryService.refund_overpaid_fine",
        ):
            assert cn_aic_samr.actions[high_risk_op].requires_confirm is True, f"{high_risk_op} 缺少二次确认门禁"
    finally:
        rt.close()
