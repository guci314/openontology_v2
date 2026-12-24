"""中国商事仲裁与托管争议裁决领域纯 PIM 契约、法定单数组庭、实名回避、资金守恒、一裁终局与脱敏回归套件。"""

from __future__ import annotations

import json
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from examples.cn_arbitration.domain.cn_arbitration_domain import (
    ArbDeliberationWorkItem,
    ArbExecutionReconWorkItem,
    ArbRecusalWorkItem,
    ArbitrationAward,
    ArbitrationCase,
    ArbitrationLedger,
    ArbitrationPublicPortal,
    ArbitrationRulePolicy,
    ArbitrationService,
    DEFAULT_COMMISSION_ORG,
    DeliberationVote,
    EvidenceRecord,
    ExecutionInstruction,
    PublicAwardCertificateDTO,
    TribunalSeat,
    cn_arbitration,
)
from openontology import Actor
from openontology.errors import (
    InvariantError,
    PermissionDeniedError,
    SideChannelViolationError,
)
from openontology.runtime.engine import OntologyRuntime
from openontology.runtime.falsifier import DifferentialFalsifier

DOMAIN_FILE = Path(__file__).resolve().parent.parent / "domain" / "cn_arbitration_domain.py"
COMMISSION_RLS = {"commission_org": DEFAULT_COMMISSION_ORG}

ARBITRATOR_ROSTER: tuple[tuple[str, str], ...] = (
    ("周明远", "organ:arb_zhou"),
    ("沈知微", "organ:arb_shen"),
    ("林致远", "organ:arb_lin"),
    ("许景行", "organ:arb_xu"),
    ("何承志", "organ:arb_he"),
    ("顾清源", "organ:arb_gu"),
)


def _actor(role: str, actor_id: str | None = None, *, commission: str | None = DEFAULT_COMMISSION_ORG) -> Actor:
    rls = {"commission_org": commission} if commission is not None else {}
    return Actor(actor_id=actor_id or f"test:{role}", role=role, rls_tags=rls)


def _clear_recusal(
    rt: OntologyRuntime,
    *,
    secretariat: Any,
    supervision: Any,
    seat_id: str,
    arbitrator_actor_id: str,
    declared_clear: bool = True,
    conflict_hit: bool = False,
    note: str = "经本人自查无利害关系",
) -> str:
    rec_id = secretariat.services.invoke(
        ArbitrationService,
        "dispatch_recusal_declaration",
        seat_id=seat_id,
        arbitrator_actor_id=arbitrator_actor_id,
    ).return_value["item_id"]
    arb_sdk = rt.osdk(Actor(actor_id=arbitrator_actor_id, role="ArbitratorTerminal", rls_tags=COMMISSION_RLS))
    arb_sdk.work_items.start(rec_id)
    arb_sdk.work_items.complete(
        rec_id,
        resolution=note,
        result_payload={
            "declared_clear": declared_clear,
            "conflict_hit": conflict_hit,
            "declaration_note": note,
        },
    )
    supervision.services.invoke(ArbitrationService, "apply_recusal_receipt", item_id=rec_id)
    return rec_id


def _sign_vote(
    rt: OntologyRuntime,
    *,
    secretariat: Any,
    item_id: str,
    arbitrator_actor_id: str,
    award_to_payee: Decimal,
    refund_to_payer: Decimal,
    support_majority: bool = True,
    secret_notes: str = "内部秘密评议：同意多数意见",
) -> str:
    arb_sdk = rt.osdk(Actor(actor_id=arbitrator_actor_id, role="ArbitratorTerminal", rls_tags=COMMISSION_RLS))
    arb_sdk.work_items.start(item_id)
    arb_sdk.work_items.complete(
        item_id,
        resolution="已完成实名表决签认",
        result_payload={
            "support_majority": support_majority,
            "award_to_payee": str(award_to_payee),
            "refund_to_payer": str(refund_to_payer),
            "deliberation_secret_notes": secret_notes,
        },
    )
    return secretariat.services.invoke(
        ArbitrationService,
        "record_deliberation_vote",
        item_id=item_id,
    ).return_value["vote_id"]


def test_pim_gates_and_anti_eav_clean() -> None:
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
                "'adversarial_escapes': s.adversarial_escapes, "
                "'dirty_external_writes': s.dirty_external_writes, 'passed': s.passed"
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
    assert snap["passed"]


def test_differential_falsifier_zero_unauthorized_escapes() -> None:
    rt = OntologyRuntime(cn_arbitration, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        rep = DifferentialFalsifier(max_bfs_waves=2, max_bfs_steps=25).evaluate(
            rt, run_bfs_exploration=True, run_adversarial=True
        )
        assert rep.adversarial_escapes == 0
        assert rep.dirty_external_writes == 0
        assert not [ce for ce in rep.counterexamples if ce.severity == "P0"]
    finally:
        rt.close()


def test_policy_statutory_bounds_and_immutability() -> None:
    rt = OntologyRuntime(cn_arbitration, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        intake = rt.osdk(_actor("IntakeRole", "human:intake_song"))

        with pytest.raises(InvariantError) as exc_even:
            intake.services.invoke(ArbitrationService, "create_rule_policy", name="偶数合议庭违规规则", ordinary_panel_size=2)
        assert exc_even.value.code == "POLICY_ORDINARY_PARITY_INVALID"

        with pytest.raises(InvariantError) as exc_even4:
            intake.services.invoke(ArbitrationService, "create_rule_policy", name="四人合议庭违规规则", ordinary_panel_size=4)
        assert exc_even4.value.code == "POLICY_ORDINARY_PARITY_INVALID"

        with pytest.raises(InvariantError) as exc_fee:
            intake.services.invoke(ArbitrationService, "create_rule_policy", name="非法费率规则", fee_rate=Decimal("1.00"))
        assert exc_fee.value.code == "POLICY_FEE_RATE_INVALID"

        pol_id = intake.services.invoke(
            ArbitrationService,
            "create_rule_policy",
            name="2026年商事托管争议仲裁规则",
            ordinary_threshold=Decimal("5000000.00"),
            ordinary_panel_size=3,
        ).return_value["policy_id"]

        intake.services.invoke(
            ArbitrationService,
            "update_rule_policy",
            policy_id=pol_id,
            ordinary_threshold=Decimal("5000000.00"),
            ordinary_panel_size=3,
            fee_rate=Decimal("0.0100"),
        )

        # 草稿规则不可用于立案
        with pytest.raises(InvariantError) as exc_draft:
            intake.services.invoke(
                ArbitrationService,
                "file_arbitration_case",
                policy_id=pol_id,
                escrow_ref="ESC-DRAFT-01",
                commitment_ref="CMT-DRAFT-01",
                arbitration_clause_ref="HT-2026-01",
                claimant_org="华辰供应链管理有限公司",
                claimant_uscc="91310115MA1H7X8K2W",
                respondent_org="鑫远仓储物流有限公司",
                respondent_uscc="91320594MA1W3R6T95",
                payer_org="鑫远仓储物流有限公司",
                payee_org="华辰供应链管理有限公司",
                disputed_escrow_amount=Decimal("1000000.00"),
            )
        assert exc_draft.value.code == "POLICY_NOT_EFFECTIVE"

        # 发布生效后参数永久锁定
        intake.services.invoke(ArbitrationService, "publish_rule_policy", policy_id=pol_id)
        with pytest.raises(InvariantError) as exc_locked:
            intake.services.invoke(
                ArbitrationService,
                "update_rule_policy",
                policy_id=pol_id,
                ordinary_threshold=Decimal("99999999.00"),
                ordinary_panel_size=3,
            )
        assert exc_locked.value.code == "POLICY_LOCKED"

        # 废止后新案不可继续引用
        intake.services.invoke(ArbitrationService, "retire_rule_policy", policy_id=pol_id)
        with pytest.raises(InvariantError) as exc_ret:
            intake.services.invoke(
                ArbitrationService,
                "file_arbitration_case",
                policy_id=pol_id,
                escrow_ref="ESC-RET-01",
                commitment_ref="CMT-RET-01",
                arbitration_clause_ref="HT-2026-02",
                claimant_org="华辰供应链管理有限公司",
                claimant_uscc="91310115MA1H7X8K2W",
                respondent_org="鑫远仓储物流有限公司",
                respondent_uscc="91320594MA1W3R6T95",
                payer_org="鑫远仓储物流有限公司",
                payee_org="华辰供应链管理有限公司",
                disputed_escrow_amount=Decimal("1000000.00"),
            )
        assert exc_ret.value.code == "POLICY_NOT_EFFECTIVE"
    finally:
        rt.close()


def test_filing_standing_ancillary_threshold_anti_evasion_and_withdrawal() -> None:
    """regu_01 / cons_03 回归：附随主张计入普通程序阈值防拆单规避、防重复立案、主体存续核验与裁决前撤案退费。"""
    rt = OntologyRuntime(cn_arbitration, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        intake = rt.osdk(_actor("IntakeRole", "human:intake_song"))
        pol_id = intake.services.invoke(ArbitrationService, "create_rule_policy").return_value["policy_id"]
        intake.services.invoke(ArbitrationService, "publish_rule_policy", policy_id=pol_id)

        # 本金 500 万 + 违约金附随主张 26 万 = 526 万 > 500 万阈值 -> 严禁申请简易独任规避 3 人合议庭
        with pytest.raises(InvariantError) as exc_evade:
            intake.services.invoke(
                ArbitrationService,
                "file_arbitration_case",
                policy_id=pol_id,
                escrow_ref="ESC-REGU-01",
                commitment_ref="CMT-REGU-01",
                arbitration_clause_ref="HT-2026-REGU-01",
                claimant_org="华辰供应链管理有限公司",
                claimant_uscc="91310115MA1H7X8K2W",
                respondent_org="鑫远仓储物流有限公司",
                respondent_uscc="91320594MA1W3R6T95",
                payer_org="鑫远仓储物流有限公司",
                payee_org="华辰供应链管理有限公司",
                disputed_escrow_amount=Decimal("5260000.00"),
                principal_amount=Decimal("5000000.00"),
                ancillary_amount=Decimal("260000.00"),
                requested_procedure="简易程序（独任1人）",
            )
        assert exc_evade.value.code == "ORDINARY_THRESHOLD_EVASION"

        filed = intake.services.invoke(
            ArbitrationService,
            "file_arbitration_case",
            policy_id=pol_id,
            escrow_ref="ESC-REGU-01",
            commitment_ref="CMT-REGU-01",
            arbitration_clause_ref="HT-2026-REGU-01",
            claimant_org="华辰供应链管理有限公司",
            claimant_uscc="91310115MA1H7X8K2W",
            respondent_org="鑫远仓储物流有限公司",
            respondent_uscc="91320594MA1W3R6T95",
            payer_org="鑫远仓储物流有限公司",
            payee_org="华辰供应链管理有限公司",
            disputed_escrow_amount=Decimal("5260000.00"),
            principal_amount=Decimal("5000000.00"),
            ancillary_amount=Decimal("260000.00"),
            requested_procedure="按争议金额自动判定",
        ).return_value
        case_id = filed["case_id"]
        assert filed["procedure_type"] == "普通程序（合议庭3人）"
        assert filed["required_arbitrators"] == 3

        # 同一托管锁定单号严禁重复立案
        with pytest.raises(InvariantError) as exc_dup:
            intake.services.invoke(
                ArbitrationService,
                "file_arbitration_case",
                policy_id=pol_id,
                escrow_ref="ESC-REGU-01",
                commitment_ref="CMT-REGU-01",
                arbitration_clause_ref="HT-2026-REGU-01",
                claimant_org="华辰供应链管理有限公司",
                claimant_uscc="91310115MA1H7X8K2W",
                respondent_org="鑫远仓储物流有限公司",
                respondent_uscc="91320594MA1W3R6T95",
                payer_org="鑫远仓储物流有限公司",
                payee_org="华辰供应链管理有限公司",
                disputed_escrow_amount=Decimal("5260000.00"),
            )
        assert exc_dup.value.code == "DUPLICATE_ESCROW_FILING"

        # 未核验主体存续禁止立案；主体吊销拦截
        with pytest.raises(InvariantError) as exc_unver:
            intake.services.invoke(
                ArbitrationService,
                "confirm_fee_and_accept_case",
                case_id=case_id,
                fee_paid=Decimal("52600.00"),
                fee_receipt_no="FEE-001",
            )
        assert exc_unver.value.code == "STANDING_NOT_VERIFIED"

        with pytest.raises(InvariantError) as exc_inactive:
            intake.services.invoke(
                ArbitrationService,
                "verify_parties_standing",
                case_id=case_id,
                claimant_active=True,
                respondent_active=False,
            )
        assert exc_inactive.value.code == "PARTY_STANDING_INACTIVE"

        intake.services.invoke(
            ArbitrationService,
            "verify_parties_standing",
            case_id=case_id,
            claimant_active=True,
            respondent_active=True,
        )
        # 缴费不足拦截
        with pytest.raises(InvariantError) as exc_fee:
            intake.services.invoke(
                ArbitrationService,
                "confirm_fee_and_accept_case",
                case_id=case_id,
                fee_paid=Decimal("1000.00"),
                fee_receipt_no="FEE-001",
            )
        assert exc_fee.value.code == "FEE_INSUFFICIENT"

        intake.services.invoke(
            ArbitrationService,
            "confirm_fee_and_accept_case",
            case_id=case_id,
            fee_paid=Decimal("52600.00"),
            fee_receipt_no="FEE-001",
        )
        # 裁决前撤案超额退费拦截 -> 合法退费通过并记台账
        with pytest.raises(InvariantError) as exc_over_ref:
            intake.services.invoke(
                ArbitrationService,
                "withdraw_case",
                case_id=case_id,
                reason="双方和解撤案",
                refund_fee_amount=Decimal("60000.00"),
            )
        assert exc_over_ref.value.code == "FEE_REFUND_OVERFLOW"

        intake.services.invoke(
            ArbitrationService,
            "withdraw_case",
            case_id=case_id,
            reason="双方庭前和解撤案",
            refund_fee_amount=Decimal("26300.00"),
            refund_voucher_ref="WDR-2026-01",
        )
        assert intake.objects(ArbitrationCase).get(case_id).status == "WITHDRAWN"
        ledgers = intake.objects(ArbitrationLedger).where(case_id=case_id).all()
        assert len(ledgers) == 2
        assert {lg.entry_type for lg in ledgers} == {"FEE_IN", "FEE_REFUND"}
    finally:
        rt.close()


def test_tribunal_realname_isolation_recusal_disqualification_and_replacement() -> None:
    """exam_02 / frau_01 / temp_01 / temp_02 回归：跨人代签阻断、一人分饰多席阻断、命中利害关系立即剥夺表决权并替补重审。"""
    rt = OntologyRuntime(cn_arbitration, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        intake = rt.osdk(_actor("IntakeRole", "human:intake_song"))
        sec = rt.osdk(_actor("SecretariatRole", "human:secretariat_chen"))
        sup = rt.osdk(_actor("SupervisionRole", "human:supervision_fang"))
        arb_shen = rt.osdk(Actor(actor_id="organ:arb_shen", role="ArbitratorTerminal", rls_tags=COMMISSION_RLS))

        pol_id = intake.services.invoke(ArbitrationService, "create_rule_policy").return_value["policy_id"]
        intake.services.invoke(ArbitrationService, "publish_rule_policy", policy_id=pol_id)
        case_id = intake.services.invoke(
            ArbitrationService,
            "file_arbitration_case",
            policy_id=pol_id,
            escrow_ref="ESC-PANEL-01",
            commitment_ref="CMT-PANEL-01",
            arbitration_clause_ref="HT-2026-P01",
            claimant_org="江苏恒泰仓储有限公司",
            claimant_uscc="91110108MA01G8B45L",
            respondent_org="山东鲁源贸易有限公司",
            respondent_uscc="91440300MA5F2N9C18",
            payer_org="山东鲁源贸易有限公司",
            payee_org="江苏恒泰仓储有限公司",
            disputed_escrow_amount=Decimal("6000000.00"),
        ).return_value["case_id"]
        intake.services.invoke(ArbitrationService, "verify_parties_standing", case_id=case_id, claimant_active=True, respondent_active=True)
        intake.services.invoke(ArbitrationService, "confirm_fee_and_accept_case", case_id=case_id, fee_paid=Decimal("60000.00"), fee_receipt_no="FEE-P01")
        sec.services.invoke(ArbitrationService, "begin_tribunal_formation", case_id=case_id)

        # 内部工作人员严禁冒充外部实名仲裁员
        with pytest.raises(InvariantError) as exc_not_ext:
            sec.services.invoke(
                ArbitrationService,
                "designate_arbitrator",
                case_id=case_id,
                seat_role="PRESIDING",
                arbitrator_name="陈书文",
                arbitrator_actor_id="human:secretariat_chen",
            )
        assert exc_not_ext.value.code == "ARBITRATOR_ACTOR_NOT_EXTERNAL"

        # 冲突库未通过严禁组庭
        with pytest.raises(InvariantError) as exc_cf:
            sec.services.invoke(
                ArbitrationService,
                "designate_arbitrator",
                case_id=case_id,
                seat_role="PRESIDING",
                arbitrator_name="周明远",
                arbitrator_actor_id="organ:arb_zhou",
                conflict_checked=False,
            )
        assert exc_cf.value.code == "CONFLICT_CHECK_FAILED"

        seat1 = sec.services.invoke(
            ArbitrationService,
            "designate_arbitrator",
            case_id=case_id,
            seat_role="PRESIDING",
            arbitrator_name="周明远",
            arbitrator_actor_id="organ:arb_zhou",
        ).return_value["seat_id"]

        # 同一仲裁员账号严禁一人分饰多席
        with pytest.raises(InvariantError) as exc_dup_act:
            sec.services.invoke(
                ArbitrationService,
                "designate_arbitrator",
                case_id=case_id,
                seat_role="CO_ARBITRATOR",
                arbitrator_name="周明远替身",
                arbitrator_actor_id="organ:arb_zhou",
            )
        assert exc_dup_act.value.code == "DUPLICATE_ARBITRATOR_ACTOR"

        # 跨人指派回避声明严禁通过
        with pytest.raises(InvariantError) as exc_mis:
            sec.services.invoke(
                ArbitrationService,
                "dispatch_recusal_declaration",
                seat_id=seat1,
                arbitrator_actor_id="organ:arb_shen",
            )
        assert exc_mis.value.code == "ARBITRATOR_ACTOR_MISMATCH"

        rec1 = sec.services.invoke(
            ArbitrationService,
            "dispatch_recusal_declaration",
            seat_id=seat1,
            arbitrator_actor_id="organ:arb_zhou",
        ).return_value["item_id"]

        # 乙仲裁员严禁认领甲仲裁员实名回避待办
        with pytest.raises(PermissionDeniedError):
            arb_shen.work_items.start(rec1)

        # 甲本人完成并核销
        arb_zhou = rt.osdk(Actor(actor_id="organ:arb_zhou", role="ArbitratorTerminal", rls_tags=COMMISSION_RLS))
        arb_zhou.work_items.start(rec1)
        arb_zhou.work_items.complete(rec1, resolution="无利害关系", result_payload={"declared_clear": True, "conflict_hit": False})
        sup.services.invoke(ArbitrationService, "apply_recusal_receipt", item_id=rec1)

        seat2 = sec.services.invoke(
            ArbitrationService,
            "designate_arbitrator",
            case_id=case_id,
            seat_role="CO_ARBITRATOR",
            arbitrator_name="沈知微",
            arbitrator_actor_id="organ:arb_shen",
        ).return_value["seat_id"]
        _clear_recusal(rt, secretariat=sec, supervision=sup, seat_id=seat2, arbitrator_actor_id="organ:arb_shen")

        # 仅 2 名在岗仲裁员（偶数缺额）严禁开庭！
        with pytest.raises(InvariantError) as exc_quorum:
            sec.services.invoke(ArbitrationService, "open_hearing", case_id=case_id)
        assert exc_quorum.value.code == "TRIBUNAL_QUORUM_INCOMPLETE"

        # 指定第 3 席林致远，先清白通过并开庭投票，随后二道防线查实隐匿利害关系强制退席
        seat3 = sec.services.invoke(
            ArbitrationService,
            "designate_arbitrator",
            case_id=case_id,
            seat_role="CO_ARBITRATOR",
            arbitrator_name="林致远",
            arbitrator_actor_id="organ:arb_lin",
        ).return_value["seat_id"]
        _clear_recusal(rt, secretariat=sec, supervision=sup, seat_id=seat3, arbitrator_actor_id="organ:arb_lin")

        sec.services.invoke(ArbitrationService, "open_hearing", case_id=case_id)
        delib_items = sec.services.invoke(
            ArbitrationService,
            "dispatch_deliberation_vote",
            case_id=case_id,
            proposed_award_to_payee=Decimal("4000000.00"),
            proposed_refund_to_payer=Decimal("2000000.00"),
        ).return_value["已派发合议签认工单"]
        assert len(delib_items) == 3

        # 3 人全员签认并起草拟稿
        for wi_id in delib_items:
            wi_obj = sec.objects(ArbDeliberationWorkItem).get(wi_id)
            _sign_vote(
                rt,
                secretariat=sec,
                item_id=wi_id,
                arbitrator_actor_id=wi_obj.assignee_actor_id,
                award_to_payee=Decimal("4000000.00"),
                refund_to_payer=Decimal("2000000.00"),
            )
        draft_ref = sec.services.invoke(
            ArbitrationService,
            "draft_final_award",
            case_id=case_id,
            award_to_payee=Decimal("4000000.00"),
            refund_to_payer=Decimal("2000000.00"),
        ).return_value["award_ref"]

        # 签发前窗口期查实林致远隐匿利害关系 -> 立即退席、自动作废全部表决与拟稿、案件自动暂停！
        disq = sup.services.invoke(
            ArbitrationService,
            "disqualify_arbitrator",
            seat_id=seat3,
            evidence_note="查实曾任被申请人关联母公司常年法律顾问",
        ).return_value
        assert disq["作废表决条数"] == 3
        assert sup.objects(TribunalSeat).get(seat3).status == "RECUSED"
        assert sup.objects(ArbitrationAward).get(draft_ref).status == "VOIDED"
        assert sup.objects(ArbitrationCase).get(case_id).status == "SUSPENDED"
        assert not sup.objects(DeliberationVote).where(case_id=case_id, status="RECORDED").all()

        # 替补改派许景行 -> 核销回避 -> 重新开庭
        rep = sec.services.invoke(
            ArbitrationService,
            "replace_arbitrator",
            seat_id=seat3,
            new_arbitrator_name="许景行",
            arbitrator_actor_id="organ:arb_xu",
            reason="原仲裁员回避退席，依规替补组庭",
        ).return_value
        assert rep["案件当前状态"] == "组庭与回避审查中"
        _clear_recusal(rt, secretariat=sec, supervision=sup, seat_id=rep["替补席位编号"], arbitrator_actor_id="organ:arb_xu")
        sec.services.invoke(ArbitrationService, "open_hearing", case_id=case_id)
        assert sec.objects(ArbitrationCase).get(case_id).hearing_round == 2
    finally:
        rt.close()


def test_conservation_dynamic_refresh_finality_sod_and_zero_privacy_leak() -> None:
    """全量守恒、动态余额刷新、2:1 少数意见签认、一裁终局不可逆、执行互斥与公开门户零隐私泄露回归。"""
    rt = OntologyRuntime(cn_arbitration, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        intake = rt.osdk(_actor("IntakeRole", "human:intake_song"))
        sec = rt.osdk(_actor("SecretariatRole", "human:secretariat_chen"))
        issuance = rt.osdk(_actor("TribunalIssuanceRole", "human:issuance_lu"))
        execution = rt.osdk(_actor("ExecutionRole", "human:execution_tang"))
        sup = rt.osdk(_actor("SupervisionRole", "human:supervision_fang"))
        public_sdk = rt.osdk(Actor(actor_id="external:bank_verifier", role="__public__", rls_tags={}, unmasked=False))

        secret_claimant_phone = "绝密手机号-13800138999"
        secret_respondent_id = "绝密身份证-310115198501018888"
        secret_minority_dissent = "绝密少数意见-仲裁员林致远反对六五比例"
        secret_delib_summary = "绝密合议纪要-合议庭内部二比一分歧详录"

        pol_id = intake.services.invoke(ArbitrationService, "create_rule_policy").return_value["policy_id"]
        intake.services.invoke(ArbitrationService, "publish_rule_policy", policy_id=pol_id)
        case_id = intake.services.invoke(
            ArbitrationService,
            "file_arbitration_case",
            policy_id=pol_id,
            escrow_ref="ESC-FINAL-01",
            commitment_ref="CMT-FINAL-01",
            arbitration_clause_ref="HT-2026-F01",
            claimant_org="华辰供应链管理有限公司",
            claimant_uscc="91310115MA1H7X8K2W",
            respondent_org="鑫远仓储物流有限公司",
            respondent_uscc="91320594MA1W3R6T95",
            payer_org="鑫远仓储物流有限公司",
            payee_org="华辰供应链管理有限公司",
            disputed_escrow_amount=Decimal("4800000.00"),
            requested_procedure="普通程序（合议庭3人）",
            claimant_contact_secret=secret_claimant_phone,
            respondent_contact_secret=secret_respondent_id,
        ).return_value["case_id"]
        intake.services.invoke(ArbitrationService, "verify_parties_standing", case_id=case_id, claimant_active=True, respondent_active=True)
        intake.services.invoke(ArbitrationService, "confirm_fee_and_accept_case", case_id=case_id, fee_paid=Decimal("48000.00"), fee_receipt_no="FEE-F01")
        sec.services.invoke(ArbitrationService, "begin_tribunal_formation", case_id=case_id)

        # 组庭 3 人（周明远首席 + 沈知微 + 林致远）并全员清白核销
        roles_3 = ("PRESIDING", "CO_ARBITRATOR", "CO_ARBITRATOR")
        for srole, (aname, aactor) in zip(roles_3, ARBITRATOR_ROSTER[:3]):
            sid = sec.services.invoke(
                ArbitrationService,
                "designate_arbitrator",
                case_id=case_id,
                seat_role=srole,
                arbitrator_name=aname,
                arbitrator_actor_id=aactor,
            ).return_value["seat_id"]
            _clear_recusal(rt, secretariat=sec, supervision=sup, seat_id=sid, arbitrator_actor_id=aactor)

        # 证据封存与退回瑕疵证据
        ev_bad = sec.services.invoke(
            ArbitrationService,
            "seal_evidence",
            case_id=case_id,
            evidence_kind="INSPECTION_REPORT",
            submitted_by_org="华辰供应链管理有限公司",
            document_ref="INS-EXPIRED-01",
            content_digest="SHA256-EXPIRED-01",
        ).return_value["evidence_id"]
        sec.services.invoke(ArbitrationService, "return_defective_evidence", evidence_id=ev_bad, reason="检验机构资质已过期，退回补正")
        sec.services.invoke(
            ArbitrationService,
            "seal_evidence",
            case_id=case_id,
            evidence_kind="DELIVERY_PROOF",
            submitted_by_org="华辰供应链管理有限公司",
            document_ref="YD-2026-0088",
            content_digest="SHA256-VALID-88",
        )
        sec.services.invoke(ArbitrationService, "open_hearing", case_id=case_id)
        sec.services.invoke(
            ArbitrationService,
            "approve_deadline_extension",
            case_id=case_id,
            extension_days=15,
            service_receipt_ref="DS-2026-EXT-01",
        )

        # 1分尾差严禁发起合议表决
        with pytest.raises(InvariantError) as exc_cent:
            sec.services.invoke(
                ArbitrationService,
                "dispatch_deliberation_vote",
                case_id=case_id,
                proposed_award_to_payee=Decimal("3160000.00"),
                proposed_refund_to_payer=Decimal("1639999.99"),
            )
        assert exc_cent.value.code == "ESCROW_CONSERVATION_VIOLATION"

        # 正确守恒 316万 + 164万 = 480万
        delib_wis = sec.services.invoke(
            ArbitrationService,
            "dispatch_deliberation_vote",
            case_id=case_id,
            proposed_award_to_payee=Decimal("3160000.00"),
            proposed_refund_to_payer=Decimal("1640000.00"),
        ).return_value["已派发合议签认工单"]

        # 仅 2 人签认时禁止拟稿
        for wi_id in delib_wis[:2]:
            w = sec.objects(ArbDeliberationWorkItem).get(wi_id)
            _sign_vote(
                rt,
                secretariat=sec,
                item_id=wi_id,
                arbitrator_actor_id=w.assignee_actor_id,
                award_to_payee=Decimal("3160000.00"),
                refund_to_payer=Decimal("1640000.00"),
                support_majority=True,
            )
        with pytest.raises(InvariantError) as exc_full:
            sec.services.invoke(
                ArbitrationService,
                "draft_final_award",
                case_id=case_id,
                award_to_payee=Decimal("3160000.00"),
                refund_to_payer=Decimal("1640000.00"),
            )
        assert exc_full.value.code == "FULL_PANEL_SIGNOFF_REQUIRED"

        # 第 3 人持少数意见签认（2:1 多数生效，少数意见严格保密）
        w3 = sec.objects(ArbDeliberationWorkItem).get(delib_wis[2])
        _sign_vote(
            rt,
            secretariat=sec,
            item_id=delib_wis[2],
            arbitrator_actor_id=w3.assignee_actor_id,
            award_to_payee=Decimal("2000000.00"),
            refund_to_payer=Decimal("2800000.00"),
            support_majority=False,
            secret_notes=secret_minority_dissent,
        )

        # 偏离已锁定多数意见基准禁止拟稿（即使总额守恒）
        with pytest.raises(InvariantError) as exc_dev:
            sec.services.invoke(
                ArbitrationService,
                "draft_final_award",
                case_id=case_id,
                award_to_payee=Decimal("4800000.00"),
                refund_to_payer=Decimal("0.00"),
            )
        assert exc_dev.value.code == "DELIBERATION_BASELINE_MISMATCH"

        draft1 = sec.services.invoke(
            ArbitrationService,
            "draft_final_award",
            case_id=case_id,
            award_to_payee=Decimal("3160000.00"),
            refund_to_payer=Decimal("1640000.00"),
            deliberation_secret_summary=secret_delib_summary,
        ).return_value["award_ref"]

        # 草稿裁决书对公开门户不可见
        pub_draft = public_sdk.services.invoke(ArbitrationPublicPortal, "verify_award_certificate", award_ref=draft1)
        assert isinstance(pub_draft, PublicAwardCertificateDTO)
        assert pub_draft.verified is False
        assert public_sdk.services.invoke(ArbitrationPublicPortal, "list_public_awards") == []

        # 签发前托管余额发生部分释放（480万 -> 360万）：刷新余额自动作废旧拟稿并要求按 360万重评
        ref_res = issuance.services.invoke(
            ArbitrationService,
            "refresh_escrow_balance",
            case_id=case_id,
            verified_escrow_amount=Decimal("3600000.00"),
            adjustment_voucher_ref="PR-2026-1015-0033",
        ).return_value
        assert ref_res["作废旧拟稿数"] == 1
        assert issuance.objects(ArbitrationAward).get(draft1).status == "VOIDED"

        # 按最新 360万余额开启新一轮合议表决并完成全员实名签认与终局签发（240万判付 + 120万退款）
        case_obj = sec.objects(ArbitrationCase).get(case_id)
        assert case_obj.status == "DELIBERATING"
        assert case_obj.disputed_escrow_amount == Decimal("3600000.00")

        # 试图按旧 480万快照发起表决被守恒红线拦截
        with pytest.raises(InvariantError) as exc_old_snap:
            sec.services.invoke(
                ArbitrationService,
                "dispatch_deliberation_vote",
                case_id=case_id,
                proposed_award_to_payee=Decimal("3160000.00"),
                proposed_refund_to_payer=Decimal("1640000.00"),
            )
        assert exc_old_snap.value.code == "ESCROW_CONSERVATION_VIOLATION"

        delib_wis_r2 = sec.services.invoke(
            ArbitrationService,
            "dispatch_deliberation_vote",
            case_id=case_id,
            proposed_award_to_payee=Decimal("2400000.00"),
            proposed_refund_to_payer=Decimal("1200000.00"),
        ).return_value["已派发合议签认工单"]
        assert len(delib_wis_r2) == 3
        for wi_id in delib_wis_r2:
            w = sec.objects(ArbDeliberationWorkItem).get(wi_id)
            _sign_vote(
                rt,
                secretariat=sec,
                item_id=wi_id,
                arbitrator_actor_id=w.assignee_actor_id,
                award_to_payee=Decimal("2400000.00"),
                refund_to_payer=Decimal("1200000.00"),
                support_majority=True,
                secret_notes="核对部分释放回单后按 360 万最新余额重新表决通过",
            )
        draft2 = sec.services.invoke(
            ArbitrationService,
            "draft_final_award",
            case_id=case_id,
            award_to_payee=Decimal("2400000.00"),
            refund_to_payer=Decimal("1200000.00"),
            deliberation_secret_summary=secret_delib_summary,
        ).return_value["award_ref"]
        issued2 = issuance.services.invoke(ArbitrationService, "issue_final_award", award_ref=draft2).return_value
        assert issued2["裁决效力状态"] == "一裁终局已生效"
        assert issuance.objects(ArbitrationAward).get(draft2).status == "EFFECTIVE"
        assert issued2["award_to_payee"] == "2400000.00"
        assert issued2["refund_to_payer"] == "1200000.00"
    finally:
        rt.close()


def test_full_award_issuance_irreversibility_execution_sod_and_public_portal() -> None:
    """完整终局裁决签发 -> 不可逆红线 -> 强制执行推送/失败原键重推/互斥对账/禁止部分结案 -> 公开门户零隐私泄露。"""
    rt = OntologyRuntime(cn_arbitration, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        intake = rt.osdk(_actor("IntakeRole", "human:intake_song"))
        sec = rt.osdk(_actor("SecretariatRole", "human:secretariat_chen"))
        issuance = rt.osdk(_actor("TribunalIssuanceRole", "human:issuance_lu"))
        execution = rt.osdk(_actor("ExecutionRole", "human:execution_tang"))
        sup = rt.osdk(_actor("SupervisionRole", "human:supervision_fang"))
        public_sdk = rt.osdk(Actor(actor_id="external:bank_verifier", role="__public__", rls_tags={}, unmasked=False))

        secret_claimant_phone = "绝密手机号-13911112222"
        secret_respondent_id = "绝密证件号-320594198005056666"
        secret_dissent = "绝密评议内容-少数派仲裁员质疑违约金计算口径"
        secret_summary = "绝密合议庭纪要-表决二比一内部记录"

        pol_id = intake.services.invoke(ArbitrationService, "create_rule_policy").return_value["policy_id"]
        intake.services.invoke(ArbitrationService, "publish_rule_policy", policy_id=pol_id)
        case_id = intake.services.invoke(
            ArbitrationService,
            "file_arbitration_case",
            policy_id=pol_id,
            escrow_ref="ESC-AWD-9001",
            commitment_ref="CMT-AWD-9001",
            arbitration_clause_ref="HT-2026-9001",
            claimant_org="华辰供应链管理有限公司",
            claimant_uscc="91310115MA1H7X8K2W",
            respondent_org="鑫远仓储物流有限公司",
            respondent_uscc="91320594MA1W3R6T95",
            payer_org="鑫远仓储物流有限公司",
            payee_org="华辰供应链管理有限公司",
            disputed_escrow_amount=Decimal("4800000.00"),
            requested_procedure="普通程序（合议庭3人）",
            claimant_contact_secret=secret_claimant_phone,
            respondent_contact_secret=secret_respondent_id,
        ).return_value["case_id"]
        intake.services.invoke(ArbitrationService, "verify_parties_standing", case_id=case_id, claimant_active=True, respondent_active=True)
        intake.services.invoke(ArbitrationService, "confirm_fee_and_accept_case", case_id=case_id, fee_paid=Decimal("48000.00"), fee_receipt_no="FEE-9001")
        sec.services.invoke(ArbitrationService, "begin_tribunal_formation", case_id=case_id)

        for srole, (aname, aactor) in zip(("PRESIDING", "CO_ARBITRATOR", "CO_ARBITRATOR"), ARBITRATOR_ROSTER[:3]):
            sid = sec.services.invoke(
                ArbitrationService,
                "designate_arbitrator",
                case_id=case_id,
                seat_role=srole,
                arbitrator_name=aname,
                arbitrator_actor_id=aactor,
            ).return_value["seat_id"]
            _clear_recusal(rt, secretariat=sec, supervision=sup, seat_id=sid, arbitrator_actor_id=aactor)

        sec.services.invoke(ArbitrationService, "open_hearing", case_id=case_id)
        delib_wis = sec.services.invoke(
            ArbitrationService,
            "dispatch_deliberation_vote",
            case_id=case_id,
            proposed_award_to_payee=Decimal("3160000.00"),
            proposed_refund_to_payer=Decimal("1640000.00"),
        ).return_value["已派发合议签认工单"]
        for idx, wi_id in enumerate(delib_wis):
            w = sec.objects(ArbDeliberationWorkItem).get(wi_id)
            _sign_vote(
                rt,
                secretariat=sec,
                item_id=wi_id,
                arbitrator_actor_id=w.assignee_actor_id,
                award_to_payee=Decimal("3160000.00") if idx < 2 else Decimal("2000000.00"),
                refund_to_payer=Decimal("1640000.00") if idx < 2 else Decimal("2800000.00"),
                support_majority=(idx < 2),
                secret_notes="同意多数意见" if idx < 2 else secret_dissent,
            )

        award_ref = sec.services.invoke(
            ArbitrationService,
            "draft_final_award",
            case_id=case_id,
            award_to_payee=Decimal("3160000.00"),
            refund_to_payer=Decimal("1640000.00"),
            deliberation_secret_summary=secret_summary,
        ).return_value["award_ref"]

        # 职责分离：同一实名账号冒充签发复核员严禁签发；跨岗越权亦被 RBAC 阻断
        with pytest.raises(PermissionDeniedError):
            sec.services.invoke(ArbitrationService, "issue_final_award", award_ref=award_ref)
        same_actor_issuance = rt.osdk(_actor("TribunalIssuanceRole", "human:secretariat_chen"))
        with pytest.raises(InvariantError) as exc_sod:
            same_actor_issuance.services.invoke(ArbitrationService, "issue_final_award", award_ref=award_ref)
        assert exc_sod.value.code == "AWARD_ISSUER_SOD_VIOLATION"

        # 独立签发复核员签发一裁终局裁决书
        issued = issuance.services.invoke(ArbitrationService, "issue_final_award", award_ref=award_ref).return_value
        assert issued["裁决效力状态"] == "一裁终局已生效"
        assert issuance.objects(ArbitrationAward).get(award_ref).status == "EFFECTIVE"
        assert issued["seal_digest"].startswith("SEAL-")

        # 一裁终局不可逆红线：生效后严禁作废、撤案、暂停或修改余额基准
        with pytest.raises(InvariantError) as exc_v:
            issuance.services.invoke(ArbitrationService, "void_draft_award", award_ref=award_ref, reason="试图撤销生效裁决")
        assert exc_v.value.code == "FINAL_AWARD_IRREVERSIBLE"
        with pytest.raises(InvariantError) as exc_w:
            intake.services.invoke(ArbitrationService, "withdraw_case", case_id=case_id, reason="试图撤案")
        assert exc_w.value.code == "FINAL_AWARD_IRREVERSIBLE"
        with pytest.raises(InvariantError) as exc_s:
            sup.services.invoke(ArbitrationService, "suspend_case_for_review", case_id=case_id, reason="试图暂停终局裁决")
        assert exc_s.value.code == "FINAL_AWARD_IRREVERSIBLE"
        with pytest.raises(InvariantError) as exc_r:
            issuance.services.invoke(
                ArbitrationService,
                "refresh_escrow_balance",
                case_id=case_id,
                verified_escrow_amount=Decimal("3000000.00"),
                adjustment_voucher_ref="FAKE-ADJ",
            )
        assert exc_r.value.code == "FINAL_AWARD_IRREVERSIBLE"

        # 强制执行推送（同时生成 RELEASE 316万 + REFUND 164万 两条指令与发件箱记录）
        pushed = execution.services.invoke(ArbitrationService, "push_execution_instruction", award_ref=award_ref).return_value
        inst_ids = pushed["执行指令列表"]
        assert len(inst_ids) == 2
        rel_id, ref_id = inst_ids[0], inst_ids[1]

        # 模拟退款指令超时失败后按原幂等键重推
        orig_key = execution.objects(ExecutionInstruction).get(ref_id).idempotency_key
        execution.services.invoke(ArbitrationService, "record_execution_failure", instruction_id=ref_id, failure_reason="清算行异步超时")
        retried = execution.services.invoke(ArbitrationService, "retry_execution_instruction", instruction_id=ref_id).return_value
        assert retried["idempotency_key"] == orig_key
        assert retried["retry_count"] == 1

        # 推送员本人冒充对账员严禁核销；减额核销严禁通过
        same_actor_sup = rt.osdk(_actor("SupervisionRole", "human:execution_tang"))
        with pytest.raises(InvariantError) as exc_esod:
            same_actor_sup.services.invoke(
                ArbitrationService,
                "reconcile_execution_receipt",
                instruction_id=rel_id,
                clearing_receipt_ref="CLR-REL-9001",
                receipt_digest="CLR-SIG-9001",
                verified_amount=Decimal("3160000.00"),
            )
        assert exc_esod.value.code == "EXEC_RECON_SOD_VIOLATION"

        with pytest.raises(InvariantError) as exc_reduced:
            sup.services.invoke(
                ArbitrationService,
                "reconcile_execution_receipt",
                instruction_id=rel_id,
                clearing_receipt_ref="CLR-REL-9001-BAD",
                receipt_digest="CLR-SIG-9001-BAD",
                verified_amount=Decimal("1900000.00"),
            )
        assert exc_reduced.value.code == "EXEC_AMOUNT_MISMATCH"

        # 仅核销划扣回执、退款尚未核销 -> 严禁提前部分结案！
        sup.services.invoke(
            ArbitrationService,
            "reconcile_execution_receipt",
            instruction_id=rel_id,
            clearing_receipt_ref="CLR-REL-9001",
            receipt_digest="CLR-SIG-9001",
            verified_amount=Decimal("3160000.00"),
        )
        with pytest.raises(InvariantError) as exc_part:
            execution.services.invoke(ArbitrationService, "close_arbitration_case", case_id=case_id)
        assert exc_part.value.code == "PREMATURE_CLOSURE_FORBIDDEN"

        # 核销退款回执 -> 结案归档成功
        sup.services.invoke(
            ArbitrationService,
            "reconcile_execution_receipt",
            instruction_id=ref_id,
            clearing_receipt_ref="CLR-REF-9001",
            receipt_digest="CLR-SIG-REF-9001",
            verified_amount=Decimal("1640000.00"),
        )
        closed = execution.services.invoke(ArbitrationService, "close_arbitration_case", case_id=case_id).return_value
        assert closed["status"] == "CLOSED"

        # 公开核验门户：完整核心执行要素 + 零秘密评议与零当事人隐私泄露
        cert = public_sdk.services.invoke(ArbitrationPublicPortal, "verify_award_certificate", award_ref=award_ref)
        assert cert.verified is True
        assert cert.award_ref == award_ref
        assert cert.escrow_ref == "ESC-AWD-9001"
        assert cert.commitment_ref == "CMT-AWD-9001"
        assert cert.award_to_payee == Decimal("3160000.00")
        assert cert.refund_to_payer == Decimal("1640000.00")
        assert cert.award_status == "已执行结案"
        assert cert.seal_digest == issued["seal_digest"]

        all_pub = public_sdk.services.invoke(ArbitrationPublicPortal, "list_public_awards")
        dumped = json.dumps([c.model_dump(mode="json") for c in all_pub] + [cert.model_dump(mode="json")], ensure_ascii=False)
        for leak_token in (secret_claimant_phone, secret_respondent_id, secret_dissent, secret_summary, "林致远", "周明远"):
            assert leak_token not in dumped

        # 反侧信道：严禁在脱敏字段上执行查询过滤
        with pytest.raises(SideChannelViolationError):
            sec.objects(DeliberationVote).where(deliberation_secret_notes=secret_dissent).all()
    finally:
        rt.close()


def test_summary_sole_arbitrator_full_refund_lifecycle() -> None:
    """简易程序 1 名独任仲裁员全额原路退款（award_to_payee=0, refund_to_payer=800000）闭环测试。"""
    rt = OntologyRuntime(cn_arbitration, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        intake = rt.osdk(_actor("IntakeRole", "human:intake_song"))
        sec = rt.osdk(_actor("SecretariatRole", "human:secretariat_chen"))
        issuance = rt.osdk(_actor("TribunalIssuanceRole", "human:issuance_lu"))
        execution = rt.osdk(_actor("ExecutionRole", "human:execution_tang"))
        sup = rt.osdk(_actor("SupervisionRole", "human:supervision_fang"))

        pol_id = intake.services.invoke(ArbitrationService, "create_rule_policy").return_value["policy_id"]
        intake.services.invoke(ArbitrationService, "publish_rule_policy", policy_id=pol_id)
        filed = intake.services.invoke(
            ArbitrationService,
            "file_arbitration_case",
            policy_id=pol_id,
            escrow_ref="ESC-SUM-01",
            commitment_ref="CMT-SUM-01",
            arbitration_clause_ref="HT-2026-SUM01",
            claimant_org="山东鲁源贸易有限公司",
            claimant_uscc="91440300MA5F2N9C18",
            respondent_org="江苏恒泰仓储有限公司",
            respondent_uscc="91110108MA01G8B45L",
            payer_org="山东鲁源贸易有限公司",
            payee_org="江苏恒泰仓储有限公司",
            disputed_escrow_amount=Decimal("800000.00"),
            requested_procedure="简易程序（独任1人）",
        ).return_value
        assert filed["procedure_type"] == "简易程序（独任1人）" and filed["required_arbitrators"] == 1
        case_id = filed["case_id"]

        intake.services.invoke(ArbitrationService, "verify_parties_standing", case_id=case_id, claimant_active=True, respondent_active=True)
        intake.services.invoke(ArbitrationService, "confirm_fee_and_accept_case", case_id=case_id, fee_paid=Decimal("8000.00"), fee_receipt_no="FEE-SUM01")
        sec.services.invoke(ArbitrationService, "begin_tribunal_formation", case_id=case_id)
        sole_seat = sec.services.invoke(
            ArbitrationService,
            "designate_arbitrator",
            case_id=case_id,
            seat_role="SOLE",
            arbitrator_name="何承志",
            arbitrator_actor_id="organ:arb_he",
        ).return_value["seat_id"]
        _clear_recusal(rt, secretariat=sec, supervision=sup, seat_id=sole_seat, arbitrator_actor_id="organ:arb_he")
        sec.services.invoke(ArbitrationService, "open_hearing", case_id=case_id)
        wi_id = sec.services.invoke(
            ArbitrationService,
            "dispatch_deliberation_vote",
            case_id=case_id,
            proposed_award_to_payee=Decimal("0.00"),
            proposed_refund_to_payer=Decimal("800000.00"),
        ).return_value["已派发合议签认工单"][0]
        _sign_vote(
            rt,
            secretariat=sec,
            item_id=wi_id,
            arbitrator_actor_id="organ:arb_he",
            award_to_payee=Decimal("0.00"),
            refund_to_payer=Decimal("800000.00"),
        )
        aw_ref = sec.services.invoke(
            ArbitrationService,
            "draft_final_award",
            case_id=case_id,
            award_to_payee=Decimal("0.00"),
            refund_to_payer=Decimal("800000.00"),
        ).return_value["award_ref"]
        issuance.services.invoke(ArbitrationService, "issue_final_award", award_ref=aw_ref)
        insts = execution.services.invoke(ArbitrationService, "push_execution_instruction", award_ref=aw_ref).return_value["执行指令列表"]
        assert len(insts) == 1
        sup.services.invoke(
            ArbitrationService,
            "reconcile_execution_receipt",
            instruction_id=insts[0],
            clearing_receipt_ref="CLR-REF-SUM01",
            receipt_digest="CLR-SIG-SUM01",
            verified_amount=Decimal("800000.00"),
        )
        assert execution.services.invoke(ArbitrationService, "close_arbitration_case", case_id=case_id).return_value["status"] == "CLOSED"
    finally:
        rt.close()


def test_r1_regression_deliberation_workitem_secrecy_standing_note_and_chinese_errors() -> None:
    """第1轮回归：合议表决待办回执全链路脱敏防泄密、主体核验结论专栏留痕不串写暂停原因、中文经办人与无代码符拦截提示。"""
    rt = OntologyRuntime(cn_arbitration, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        intake = rt.osdk(_actor("IntakeRole", "human:intake_song"))
        sec = rt.osdk(_actor("SecretariatRole", "human:secretariat_chen"))
        issuance = rt.osdk(_actor("TribunalIssuanceRole", "human:issuance_lu"))
        execution = rt.osdk(_actor("ExecutionRole", "human:execution_tang"))
        sup = rt.osdk(_actor("SupervisionRole", "human:supervision_fang"))

        pol_id = intake.services.invoke(ArbitrationService, "create_rule_policy", name="第1轮棘轮回归规则").return_value["policy_id"]
        intake.services.invoke(ArbitrationService, "publish_rule_policy", policy_id=pol_id)
        case_id = intake.services.invoke(
            ArbitrationService,
            "file_arbitration_case",
            policy_id=pol_id,
            escrow_ref="ESC-R1-REG-01",
            commitment_ref="CMT-R1-REG-01",
            arbitration_clause_ref="HT-R1-REG-01",
            claimant_org="华辰供应链管理有限公司",
            claimant_uscc="91310115MA1H7X8K2W",
            respondent_org="鑫远仓储物流有限公司",
            respondent_uscc="91320594MA1W3R6T95",
            payer_org="鑫远仓储物流有限公司",
            payee_org="华辰供应链管理有限公司",
            disputed_escrow_amount=Decimal("1000000.00"),
            requested_procedure="简易程序（独任1人）",
        ).return_value["case_id"]

        # P1-3: 主体核验结论独立落入 standing_verify_note，严禁错写入 suspend_reason
        standing_text = "已核查华辰与鑫远工商信用登记均为存续有效"
        intake.services.invoke(
            ArbitrationService,
            "verify_parties_standing",
            case_id=case_id,
            claimant_active=True,
            respondent_active=True,
            standing_note=standing_text,
        )
        case_after_standing = intake.objects(ArbitrationCase).get(case_id)
        assert case_after_standing.standing_verify_note == standing_text
        assert case_after_standing.suspend_reason == ""

        intake.services.invoke(ArbitrationService, "confirm_fee_and_accept_case", case_id=case_id, fee_paid=Decimal("10000.00"), fee_receipt_no="FEE-R1-01")
        sec.services.invoke(ArbitrationService, "begin_tribunal_formation", case_id=case_id)
        seat_id = sec.services.invoke(
            ArbitrationService,
            "designate_arbitrator",
            case_id=case_id,
            seat_role="SOLE",
            arbitrator_name="何承志",
            arbitrator_actor_id="organ:arb_he",
        ).return_value["seat_id"]
        _clear_recusal(rt, secretariat=sec, supervision=sup, seat_id=seat_id, arbitrator_actor_id="organ:arb_he")
        sec.services.invoke(ArbitrationService, "open_hearing", case_id=case_id)

        # P1-2: 守恒拦截提示不得出现代码运算符 !=
        with pytest.raises(InvariantError) as exc_mismatch:
            sec.services.invoke(
                ArbitrationService,
                "dispatch_deliberation_vote",
                case_id=case_id,
                proposed_award_to_payee=Decimal("700000.00"),
                proposed_refund_to_payer=Decimal("200000.00"),
            )
        assert "!=" not in str(exc_mismatch.value)
        assert "不等于" in str(exc_mismatch.value)

        wi_id = sec.services.invoke(
            ArbitrationService,
            "dispatch_deliberation_vote",
            case_id=case_id,
            proposed_award_to_payee=Decimal("700000.00"),
            proposed_refund_to_payer=Decimal("300000.00"),
        ).return_value["已派发合议签认工单"][0]

        # P1-1: 核销后 ArbDeliberationWorkItem 的 result_payload 与 resolution 必须彻底脱敏为 ***
        secret_text = "【绝对机密独任评议过程-不得泄露给立案或执行岗】"
        arb_he = rt.osdk(Actor(actor_id="organ:arb_he", role="ArbitratorTerminal", rls_tags=COMMISSION_RLS))
        arb_he.work_items.start(wi_id)
        arb_he.work_items.complete(
            wi_id,
            resolution=secret_text,
            result_payload={
                "support_majority": True,
                "award_to_payee": "700000.00",
                "refund_to_payer": "300000.00",
                "deliberation_secret_notes": secret_text,
            },
        )
        vote_id = sec.services.invoke(ArbitrationService, "record_deliberation_vote", item_id=wi_id).return_value["vote_id"]

        for viewer in (intake, execution, sup, sec):
            dwi = viewer.objects(ArbDeliberationWorkItem).get(wi_id)
            dumped_dwi = json.dumps(dwi.to_dict(), ensure_ascii=False)
            assert secret_text not in dumped_dwi
            assert dwi.result_payload == {
                "support_majority": "***",
                "award_to_payee": "***",
                "refund_to_payer": "***",
                "deliberation_secret_notes": "***",
            }
            assert "700000" not in json.dumps(dwi.result_payload, ensure_ascii=False)
            assert "300000" not in json.dumps(dwi.result_payload, ensure_ascii=False)

        # P1-2: 持久化经办人均为真实中文姓名，严禁写入 human:/system: 机器前缀
        assert sec.objects(DeliberationVote).get(vote_id).verified_by_actor_id == "陈书文"
        aw_ref = sec.services.invoke(
            ArbitrationService,
            "draft_final_award",
            case_id=case_id,
            award_to_payee=Decimal("700000.00"),
            refund_to_payer=Decimal("300000.00"),
        ).return_value["award_ref"]
        issuance.services.invoke(ArbitrationService, "issue_final_award", award_ref=aw_ref)
        aw_obj = issuance.objects(ArbitrationAward).get(aw_ref)
        assert aw_obj.baseline_verifier_actor_id == "陈书文"
        assert aw_obj.issuer_reviewer_actor_id == "陆审正"
        inst_ids = execution.services.invoke(ArbitrationService, "push_execution_instruction", award_ref=aw_ref).return_value["执行指令列表"]
        assert execution.objects(ExecutionInstruction).get(inst_ids[0]).pusher_actor_id == "唐执远"
        sup.services.invoke(
            ArbitrationService,
            "reconcile_execution_receipt",
            instruction_id=inst_ids[0],
            clearing_receipt_ref="CLR-R1-REL-1",
            receipt_digest="SIG-R1-REL-1",
            verified_amount=Decimal("700000.00"),
        )
        assert sup.objects(ExecutionInstruction).get(inst_ids[0]).reconciler_actor_id == "方清廉"
    finally:
        rt.close()


def test_r1_regression_exception_branches_reject_suspend_resume_and_void_draft() -> None:
    """Meta-Auditor 第3条补盲闭环回归：不予受理、回避异议暂停与恢复（保留主体核验留痕）、签发前作废拟稿后重拟签发。"""
    rt = OntologyRuntime(cn_arbitration, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        intake = rt.osdk(_actor("IntakeRole", "human:intake_song"))
        sec = rt.osdk(_actor("SecretariatRole", "human:secretariat_chen"))
        issuance = rt.osdk(_actor("TribunalIssuanceRole", "human:issuance_lu"))
        sup = rt.osdk(_actor("SupervisionRole", "human:supervision_fang"))

        pol_id = intake.services.invoke(ArbitrationService, "create_rule_policy", name="异常分支回归规则").return_value["policy_id"]
        intake.services.invoke(ArbitrationService, "publish_rule_policy", policy_id=pol_id)

        # 分支1：已申请待审查 -> 不予受理终结
        rej_case_id = intake.services.invoke(
            ArbitrationService,
            "file_arbitration_case",
            policy_id=pol_id,
            escrow_ref="ESC-REJ-01",
            commitment_ref="CMT-REJ-01",
            arbitration_clause_ref="INVALID-CLAUSE-01",
            claimant_org="华辰供应链管理有限公司",
            claimant_uscc="91310115MA1H7X8K2W",
            respondent_org="启航异常空壳贸易有限公司",
            respondent_uscc="91330106MA2C9K4E78",
            payer_org="启航异常空壳贸易有限公司",
            payee_org="华辰供应链管理有限公司",
            disputed_escrow_amount=Decimal("500000.00"),
            requested_procedure="简易程序（独任1人）",
        ).return_value["case_id"]
        rej_ret = intake.services.invoke(
            ArbitrationService,
            "reject_arbitration_case",
            case_id=rej_case_id,
            reason="经实质审查被申请人营业执照已吊销且仲裁条款约定不明，依法不予受理",
        ).return_value
        assert rej_ret["案件状态"] == "不予受理"
        assert "status" not in rej_ret
        rej_case = intake.objects(ArbitrationCase).get(rej_case_id)
        assert rej_case.status == "REJECTED"
        assert "不予受理" in rej_case.termination_reason
        assert rej_case.suspend_reason == ""

        # 分支2 & 3：回避异议暂停与恢复（不覆盖 standing_verify_note）+ 签发前作废拟稿并重拟签发
        cid = intake.services.invoke(
            ArbitrationService,
            "file_arbitration_case",
            policy_id=pol_id,
            escrow_ref="ESC-SUSP-VOID-01",
            commitment_ref="CMT-SUSP-VOID-01",
            arbitration_clause_ref="HT-SV-01",
            claimant_org="华辰供应链管理有限公司",
            claimant_uscc="91310115MA1H7X8K2W",
            respondent_org="鑫远仓储物流有限公司",
            respondent_uscc="91320594MA1W3R6T95",
            payer_org="鑫远仓储物流有限公司",
            payee_org="华辰供应链管理有限公司",
            disputed_escrow_amount=Decimal("900000.00"),
            requested_procedure="简易程序（独任1人）",
        ).return_value["case_id"]
        standing_conclusion = "工商公示核验双方均正常存续（永久审计留痕）"
        intake.services.invoke(
            ArbitrationService,
            "verify_parties_standing",
            case_id=cid,
            claimant_active=True,
            respondent_active=True,
            standing_note=standing_conclusion,
        )
        intake.services.invoke(ArbitrationService, "confirm_fee_and_accept_case", case_id=cid, fee_paid=Decimal("9000.00"), fee_receipt_no="FEE-SV-01")
        sec.services.invoke(ArbitrationService, "begin_tribunal_formation", case_id=cid)
        seat_id = sec.services.invoke(
            ArbitrationService,
            "designate_arbitrator",
            case_id=cid,
            seat_role="SOLE",
            arbitrator_name="周明远",
            arbitrator_actor_id="organ:arb_zhou",
        ).return_value["seat_id"]
        _clear_recusal(rt, secretariat=sec, supervision=sup, seat_id=seat_id, arbitrator_actor_id="organ:arb_zhou")
        sec.services.invoke(ArbitrationService, "open_hearing", case_id=cid)

        # 审理中触发回避异议暂停 -> 核查排除后恢复至开庭质证中 -> 主体核验留痕完好无损
        sup.services.invoke(ArbitrationService, "suspend_case_for_review", case_id=cid, reason="当事人提出仲裁员关联质疑，暂停审理核查")
        suspended_case = sup.objects(ArbitrationCase).get(cid)
        assert suspended_case.status == "SUSPENDED"
        assert suspended_case.standing_verify_note == standing_conclusion
        sup.services.invoke(ArbitrationService, "resume_suspended_case", case_id=cid, conclusion="经核查无关联利害关系，驳回回避异议并恢复审理")
        resumed_case = sup.objects(ArbitrationCase).get(cid)
        assert resumed_case.status == "HEARING"
        assert resumed_case.standing_verify_note == standing_conclusion
        assert "已恢复" in resumed_case.suspend_reason

        # 合议表决后起草拟稿 -> 审核签发岗否决作废拟稿 -> 重拟并正式签发终局裁决书
        wi_id = sec.services.invoke(
            ArbitrationService,
            "dispatch_deliberation_vote",
            case_id=cid,
            proposed_award_to_payee=Decimal("600000.00"),
            proposed_refund_to_payer=Decimal("300000.00"),
        ).return_value["已派发合议签认工单"][0]
        _sign_vote(
            rt,
            secretariat=sec,
            item_id=wi_id,
            arbitrator_actor_id="organ:arb_zhou",
            award_to_payee=Decimal("600000.00"),
            refund_to_payer=Decimal("300000.00"),
        )
        bad_draft_ret = sec.services.invoke(
            ArbitrationService,
            "draft_final_award",
            case_id=cid,
            award_to_payee=Decimal("600000.00"),
            refund_to_payer=Decimal("300000.00"),
        ).return_value
        assert bad_draft_ret["裁决效力状态"] == "拟稿待复核签发"
        bad_draft = bad_draft_ret["award_ref"]
        void_ret = issuance.services.invoke(
            ArbitrationService,
            "void_draft_award",
            award_ref=bad_draft,
            reason="拟稿说理部分引用证据编号笔误，退回作废重拟",
        ).return_value
        assert void_ret["裁决效力状态"] == "签发前已作废"
        assert issuance.objects(ArbitrationAward).get(bad_draft).status == "VOIDED"

        good_draft = sec.services.invoke(
            ArbitrationService,
            "draft_final_award",
            case_id=cid,
            award_to_payee=Decimal("600000.00"),
            refund_to_payer=Decimal("300000.00"),
        ).return_value["award_ref"]
        issued = issuance.services.invoke(ArbitrationService, "issue_final_award", award_ref=good_draft).return_value
        assert issued["裁决效力状态"] == "一裁终局已生效"
        assert issuance.objects(ArbitrationAward).get(good_draft).status == "EFFECTIVE"
    finally:
        rt.close()


def test_r2_regression_termination_reason_separation_and_chinese_status_labels() -> None:
    """第2轮回归：不予受理与撤案终结独立落入 termination_reason（不串写 suspend_reason），且执行结果状态文案与主档状态严格一致。"""
    rt = OntologyRuntime(cn_arbitration, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        intake = rt.osdk(_actor("IntakeRole", "human:intake_song"))
        pol_id = intake.services.invoke(ArbitrationService, "create_rule_policy", name="第2轮回归规则").return_value["policy_id"]
        intake.services.invoke(ArbitrationService, "publish_rule_policy", policy_id=pol_id)

        # 1) 不予受理：返回「案件状态: 不予受理」且理由写入 termination_reason，suspend_reason 保持为空
        rej_cid = intake.services.invoke(
            ArbitrationService,
            "file_arbitration_case",
            policy_id=pol_id,
            escrow_ref="ESC-R2-REJ-01",
            commitment_ref="CMT-R2-REJ-01",
            arbitration_clause_ref="HT-R2-REJ-01",
            claimant_org="华辰供应链管理有限公司",
            claimant_uscc="91310115MA1H7X8K2W",
            respondent_org="启航异常空壳贸易有限公司",
            respondent_uscc="91330106MA2C9K4E78",
            payer_org="启航异常空壳贸易有限公司",
            payee_org="华辰供应链管理有限公司",
            disputed_escrow_amount=Decimal("600000.00"),
        ).return_value["case_id"]
        rej_out = intake.services.invoke(
            ArbitrationService,
            "reject_arbitration_case",
            case_id=rej_cid,
            reason="被申请人主体已吊销，依法作出不予受理决定",
        ).return_value
        assert rej_out == {"case_id": rej_cid, "案件状态": "不予受理"}
        rej_obj = intake.objects(ArbitrationCase).get(rej_cid)
        assert rej_obj.status == "REJECTED"
        assert rej_obj.termination_reason == "被申请人主体已吊销，依法作出不予受理决定"
        assert rej_obj.suspend_reason == ""

        # 2) 撤案终结：理由写入 termination_reason，suspend_reason 保持为空且 standing_verify_note 完好保留
        wd_cid = intake.services.invoke(
            ArbitrationService,
            "file_arbitration_case",
            policy_id=pol_id,
            escrow_ref="ESC-R2-WD-01",
            commitment_ref="CMT-R2-WD-01",
            arbitration_clause_ref="HT-R2-WD-01",
            claimant_org="华辰供应链管理有限公司",
            claimant_uscc="91310115MA1H7X8K2W",
            respondent_org="鑫远仓储物流有限公司",
            respondent_uscc="91320594MA1W3R6T95",
            payer_org="鑫远仓储物流有限公司",
            payee_org="华辰供应链管理有限公司",
            disputed_escrow_amount=Decimal("500000.00"),
            requested_procedure="简易程序（独任1人）",
        ).return_value["case_id"]
        intake.services.invoke(
            ArbitrationService,
            "verify_parties_standing",
            case_id=wd_cid,
            claimant_active=True,
            respondent_active=True,
            standing_note="工商核验双方正常存续",
        )
        intake.services.invoke(
            ArbitrationService,
            "confirm_fee_and_accept_case",
            case_id=wd_cid,
            fee_paid=Decimal("5000.00"),
            fee_receipt_no="FEE-R2-WD-01",
        )
        intake.services.invoke(
            ArbitrationService,
            "withdraw_case",
            case_id=wd_cid,
            reason="双方庭前达成和解申请撤案",
        )
        wd_obj = intake.objects(ArbitrationCase).get(wd_cid)
        assert wd_obj.status == "WITHDRAWN"
        assert wd_obj.termination_reason == "双方庭前达成和解申请撤案"
        assert wd_obj.suspend_reason == ""
        assert wd_obj.standing_verify_note == "工商核验双方正常存续"
    finally:
        rt.close()
