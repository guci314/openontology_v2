"""中国对公清算与担保托管银行纯 PIM 领域契约、资金守恒、唯一基本户、反洗钱二道防线与司法协执回归套件。"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
import json
from pathlib import Path
import subprocess
import sys

import pytest

from examples.cn_clearing_settlement.domain.cn_clearing_settlement_domain import (
    AccountOnboardingRole,
    AmlComplianceRole,
    ClearingAccount,
    ClearingAmlReviewWorkItem,
    ClearingEnforcementNoticeWorkItem,
    ClearingEscrowHold,
    ClearingEscrowOperatorRole,
    ClearingEscrowReviewWorkItem,
    ClearingJournalEntry,
    ClearingOperationsService,
    ClearingReviewReversalRole,
    ClearingRiskPolicy,
    ClearingTransferOrder,
    EscrowDeliveryProofLog,
    EscrowReleaseInstruction,
    JudicialEnforcementOrder,
    JudicialEnforcementRole,
    PublicClearingPortal,
    StdClearingHouseService,
    cn_clearing_settlement,
    compute_standing_verify_digest,
    compute_uscc_check_digit,
    validate_cn_uscc,
)
from openontology import Actor
from openontology.errors import InvariantError, PermissionDeniedError
from openontology.federation import (
    PROTO_ATTESTATION_V1,
    PROTO_CLEARING_V1,
    verify_protocol_conformance,
)
from openontology.runtime.engine import OntologyRuntime
from openontology.runtime.falsifier import DifferentialFalsifier

DOMAIN_FILE = Path(__file__).resolve().parent.parent / "domain" / "cn_clearing_settlement_domain.py"


def _uscc(prefix17: str) -> str:
    return f"{prefix17}{compute_uscc_check_digit(prefix17)}"


USCC_A = _uscc("91310115MA1K4X2Y3")
USCC_B = _uscc("91320500MA1MB8C92")
USCC_C = _uscc("91310104MA1FR6Q51")
USCC_COURT = _uscc("11110105000088123")


def _actor(role: str, actor_id: str | None = None) -> Actor:
    return Actor(actor_id=actor_id or f"test:{role}", role=role)


def _open_basic(
    sdk,
    *,
    org_id: str,
    uscc: str,
    org_name: str,
    opening_balance: Decimal = Decimal("0.00"),
    kyc_secret_memo: str = "",
) -> str:
    return sdk.services.invoke(
        ClearingOperationsService,
        "open_corporate_account",
        org_id=org_id,
        uscc=uscc,
        org_name=org_name,
        account_type="BASIC",
        opening_balance=opening_balance,
        standing_verified=True,
        standing_status="good_standing",
        standing_verify_digest=compute_standing_verify_digest(uscc),
        kyc_secret_memo=kyc_secret_memo,
    ).return_value["account_id"]


def test_pim_gates_strict_and_protocol_conformance() -> None:
    """严审纯 PIM 静态/子进程门禁、Anti-EAV、BFS/红队证伪与水平标准协议一致性。"""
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
                "'pim_violations': s.pim_violations, 'pim_warnings': s.pim_warnings, "
                "'eav_violations': s.eav_violations, 'bfs_steps': s.bfs_steps, "
                "'adversarial_escapes': s.adversarial_escapes, "
                "'dirty_external_writes': s.dirty_external_writes, "
                "'dead_end_states': s.dead_end_states"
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
    assert snap["bfs_steps"] > 0
    assert snap["adversarial_escapes"] == 0
    assert snap["dirty_external_writes"] == 0
    assert not snap["dead_end_states"]
    assert snap["passed"]

    prov_rep = verify_protocol_conformance(cn_clearing_settlement, PROTO_CLEARING_V1, role="provider")
    assert prov_rep.ok, f"PROTO_CLEARING_V1 provider violations: {prov_rep.violations}"
    assert "StdClearingHouseService" in prov_rep.matched_services

    cons_rep = verify_protocol_conformance(cn_clearing_settlement, PROTO_ATTESTATION_V1, role="consumer")
    assert cons_rep.ok, f"PROTO_ATTESTATION_V1 consumer violations: {cons_rep.violations}"


def test_differential_falsifier_zero_unauthorized_escapes() -> None:
    rt = OntologyRuntime(cn_clearing_settlement, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        rep = DifferentialFalsifier(max_bfs_waves=2, max_bfs_steps=25).evaluate(
            rt, run_bfs_exploration=True, run_adversarial=True
        )
        assert rep.adversarial_escapes == 0
        assert rep.dirty_external_writes == 0
        assert not [ce for ce in rep.counterexamples if ce.severity == "P0"]
    finally:
        rt.close()


def test_uscc_standing_unique_basic_account_and_zero_balance_closure() -> None:
    """验证 GB 32100 18 位 USCC 校验、工商存续核验、唯一基本户红线及零余额销户红线。"""
    assert validate_cn_uscc(USCC_A) is True
    assert validate_cn_uscc("91310115MA1K4X2Y3Z") is False
    assert validate_cn_uscc("SHORT") is False

    rt = OntologyRuntime(cn_clearing_settlement, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        onboarding = rt.osdk(_actor("AccountOnboardingRole", "human:onboarding_zhou"))
        operator = rt.osdk(_actor("ClearingEscrowOperatorRole", "human:operator_chen"))

        # 非法 USCC 拦截
        with pytest.raises(InvariantError) as bad_uscc:
            onboarding.services.invoke(
                ClearingOperationsService,
                "open_corporate_account",
                org_id="org_bad",
                uscc="91310115MA1K4X2Y30",
                org_name="非法代码测试公司",
                standing_verified=True,
                standing_status="good_standing",
            )
        assert bad_uscc.value.code == "INVALID_CN_USCC"

        # 未完成工商核验拦截
        with pytest.raises(InvariantError) as unverified:
            onboarding.services.invoke(
                ClearingOperationsService,
                "open_corporate_account",
                org_id="org_a",
                uscc=USCC_A,
                org_name="华东智能制造股份有限公司",
                standing_verified=False,
            )
        assert unverified.value.code == "STANDING_NOT_VERIFIED"

        # 已吊销、失信黑名单、核查中与未登记主体一律拦截
        for bad_st in ("under_audit", "revoked", "sanctioned", "unregistered"):
            with pytest.raises(InvariantError) as rej_st:
                onboarding.services.invoke(
                    ClearingOperationsService,
                    "open_corporate_account",
                    org_id="org_bad_st",
                    uscc=USCC_A,
                    org_name="失信测试公司",
                    standing_verified=True,
                    standing_status=bad_st,
                    standing_verify_digest=compute_standing_verify_digest(USCC_A),
                )
            assert rej_st.value.code == "STANDING_REJECTED"

        # 正常开立基本存款账户 + 同一企业再开一般存款账户允许
        acc_basic = _open_basic(
            onboarding,
            org_id="org_a",
            uscc=USCC_A,
            org_name="华东智能制造股份有限公司",
            opening_balance=Decimal("10000.00"),
            kyc_secret_memo="实控人穿透核查通过·高管身份证号密档",
        )
        acc_general = onboarding.services.invoke(
            ClearingOperationsService,
            "open_corporate_account",
            org_id="org_a",
            uscc=USCC_A,
            org_name="华东智能制造股份有限公司",
            account_type="GENERAL",
            opening_balance=Decimal("0.00"),
            standing_verified=True,
            standing_status="good_standing",
            standing_verify_digest=compute_standing_verify_digest(USCC_A),
        ).return_value["account_id"]
        assert acc_general != acc_basic

        # 同一企业（同 USCC 或同 org_id）严禁开立第二个未销户基本存款账户
        with pytest.raises(InvariantError) as dup_uscc:
            _open_basic(onboarding, org_id="org_a_alias", uscc=USCC_A, org_name="华东智能制造股份有限公司")
        assert dup_uscc.value.code == "DUPLICATE_BASIC_ACCOUNT"

        with pytest.raises(InvariantError) as dup_org:
            _open_basic(onboarding, org_id="org_a", uscc=USCC_B, org_name="华东智能制造股份有限公司")
        assert dup_org.value.code == "DUPLICATE_BASIC_ACCOUNT"

        # 余额非零严禁销户
        with pytest.raises(InvariantError) as non_zero:
            onboarding.services.invoke(
                ClearingOperationsService, "close_corporate_account", account_id=acc_basic
            )
        assert non_zero.value.code == "CLOSE_ACCOUNT_NON_ZERO"

        # 跨角色越权拦截：清算经办岗无权销户或开户
        with pytest.raises(PermissionDeniedError):
            operator.services.invoke(
                ClearingOperationsService, "close_corporate_account", account_id=acc_general
            )

        # 清空余额后销户成功，且销户后可重新开立基本户
        operator.services.invoke(
            ClearingOperationsService,
            "submit_internal_transfer",
            from_account_id=acc_basic,
            to_account_id=acc_general,
            amount=Decimal("10000.00"),
            purpose="销户前归集资金至一般户",
        )
        onboarding.services.invoke(
            ClearingOperationsService, "close_corporate_account", account_id=acc_basic
        )
        assert onboarding.objects(ClearingAccount).get(acc_basic).status == "CLOSED"

        reopened_basic = _open_basic(
            onboarding, org_id="org_a", uscc=USCC_A, org_name="华东智能制造股份有限公司"
        )
        assert reopened_basic != acc_basic
    finally:
        rt.close()


def test_double_entry_aml_second_line_separation_and_reversal_sod() -> None:
    """验证全行双录借贷平衡、时间单调递增、反洗钱二道防线拦截/放行及差错红字冲正职责分离。"""
    rt = OntologyRuntime(cn_clearing_settlement, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        onboarding = rt.osdk(_actor("AccountOnboardingRole", "human:onboarding_zhou"))
        operator = rt.osdk(_actor("ClearingEscrowOperatorRole", "human:operator_chen"))
        reviewer = rt.osdk(_actor("ClearingReviewReversalRole", "human:reviewer_wang"))
        aml = rt.osdk(_actor("AmlComplianceRole", "human:aml_lin"))

        # 1) 二道防线发布风控政策（大额阈值 50 万）
        pol_id = aml.services.invoke(
            ClearingOperationsService,
            "create_risk_policy",
            policy_name="2026年对公反洗钱风控政策",
            aml_large_threshold=Decimal("500000.00"),
            max_single_transfer=Decimal("20000000.00"),
        ).return_value["policy_id"]
        aml.services.invoke(ClearingOperationsService, "activate_risk_policy", policy_id=pol_id)

        # 二道防线越权尝试直接开户/划转被硬拦截
        with pytest.raises(PermissionDeniedError):
            _open_basic(aml, org_id="illegal", uscc=USCC_A, org_name="越权测试")

        acc_a = _open_basic(
            onboarding,
            org_id="huadong",
            uscc=USCC_A,
            org_name="华东智能制造股份有限公司",
            opening_balance=Decimal("3000000.00"),
        )
        acc_b = _open_basic(
            onboarding,
            org_id="jiangnan",
            uscc=USCC_B,
            org_name="江南精密装备有限公司",
            opening_balance=Decimal("500000.00"),
        )

        # 2) 小额划转（20 万 < 50 万阈值）直接过账并生成借贷平衡双录分录
        rt.clock.advance(timedelta(minutes=5))
        tr_small = operator.services.invoke(
            ClearingOperationsService,
            "submit_internal_transfer",
            from_account_id=acc_a,
            to_account_id=acc_b,
            amount=Decimal("200000.00"),
            purpose="标准件采购首付款",
        ).return_value["transfer_ref"]
        assert operator.objects(ClearingTransferOrder).get(tr_small).status == "SETTLED"
        assert onboarding.objects(ClearingAccount).get(acc_a).available_balance == Decimal("2800000.00")
        assert onboarding.objects(ClearingAccount).get(acc_b).available_balance == Decimal("700000.00")

        # 3) 大额划转（80 万 >= 50 万阈值）强制进入 PENDING_AML 并派发反洗钱复核待办
        rt.clock.advance(timedelta(minutes=5))
        tr_large_res = operator.services.invoke(
            ClearingOperationsService,
            "submit_internal_transfer",
            from_account_id=acc_a,
            to_account_id=acc_b,
            amount=Decimal("800000.00"),
            purpose="工业母机整机设备款",
        ).return_value
        tr_large = tr_large_res["transfer_ref"]
        assert operator.objects(ClearingTransferOrder).get(tr_large).status == "PENDING_AML"
        assert onboarding.objects(ClearingAccount).get(acc_a).available_balance == Decimal("2800000.00")

        # 一线清算经办严禁自批（角色越权 + 同人自批双保险）
        with pytest.raises(PermissionDeniedError):
            operator.services.invoke(
                ClearingOperationsService, "approve_aml_transfer", transfer_ref=tr_large
            )
        same_person_aml = rt.osdk(_actor("AmlComplianceRole", "human:operator_chen"))
        with pytest.raises(InvariantError) as self_aml:
            same_person_aml.services.invoke(
                ClearingOperationsService, "approve_aml_transfer", transfer_ref=tr_large
            )
        assert self_aml.value.code == "AML_SELF_APPROVAL_FORBIDDEN"

        # 独立二道防线审批放行 -> 过账并闭环反洗钱复核待办
        aml.services.invoke(
            ClearingOperationsService,
            "approve_aml_transfer",
            transfer_ref=tr_large,
            aml_internal_note="内部研判密档：已穿透核实增值税发票与购销合同真实性",
        )
        assert aml.objects(ClearingTransferOrder).get(tr_large).status == "SETTLED"
        assert onboarding.objects(ClearingAccount).get(acc_a).available_balance == Decimal("2000000.00")
        assert onboarding.objects(ClearingAccount).get(acc_b).available_balance == Decimal("1500000.00")
        aml_wi = aml.objects(ClearingAmlReviewWorkItem).get(tr_large_res["反洗钱复核工单号"])
        assert aml_wi is not None and aml_wi.status == "COMPLETED"

        # 4) 可疑化整为零拆分交易（19.9 万 + suspicious_flag=True）被二道防线拦截并止付冻结
        tr_sus_res = operator.services.invoke(
            ClearingOperationsService,
            "submit_internal_transfer",
            from_account_id=acc_a,
            to_account_id=acc_b,
            amount=Decimal("199000.00"),
            purpose="无贸易合同循环转款",
            suspicious_flag=True,
        ).return_value
        tr_sus = tr_sus_res["transfer_ref"]
        aml.services.invoke(
            ClearingOperationsService,
            "block_aml_transfer",
            transfer_ref=tr_sus,
            risk_level="高风险洗钱预警",
            aml_internal_note="内部绝密研判：同实控人化整为零循环划转",
            freeze_payer_account=True,
        )
        assert aml.objects(ClearingTransferOrder).get(tr_sus).status == "AML_BLOCKED"
        assert onboarding.objects(ClearingAccount).get(acc_a).status == "FROZEN"
        assert onboarding.objects(ClearingAccount).get(acc_a).available_balance == Decimal("2000000.00")
        onboarding.services.invoke(
            ClearingOperationsService,
            "unfreeze_account_risk",
            account_id=acc_a,
            reason="经合规复核确认解除止付冻结",
        )

        # 5) 差错红字冲正（原经办严禁自冲，由清算复核与冲正岗独立登记反向凭证）
        same_maker_rev = rt.osdk(_actor("ClearingReviewReversalRole", "human:operator_chen"))
        with pytest.raises(InvariantError) as self_rev:
            same_maker_rev.services.invoke(
                ClearingOperationsService,
                "reverse_settled_transfer",
                transfer_ref=tr_small,
                reason="试图自冲",
            )
        assert self_rev.value.code == "REVERSAL_SOD_VIOLATION"

        reviewer.services.invoke(
            ClearingOperationsService,
            "reverse_settled_transfer",
            transfer_ref=tr_small,
            reason="收款方账号信息差错红字冲正",
        )
        assert reviewer.objects(ClearingTransferOrder).get(tr_small).status == "REVERSED"
        assert onboarding.objects(ClearingAccount).get(acc_a).available_balance == Decimal("2200000.00")
        assert onboarding.objects(ClearingAccount).get(acc_b).available_balance == Decimal("1300000.00")

        # 核验全行所有双录分录借贷严格相等且时间单调非递减
        admin_sdk = rt.osdk(_actor("admin", "sys:audit"))
        entries = sorted(admin_sdk.objects(ClearingJournalEntry).all(), key=lambda x: x.sequence_no)
        assert len(entries) >= 5
        assert sum((e.debit_amount for e in entries), Decimal("0.00")) == sum(
            (e.credit_amount for e in entries), Decimal("0.00")
        )
        for i in range(1, len(entries)):
            assert entries[i].posted_at >= entries[i - 1].posted_at
    finally:
        rt.close()


def test_escrow_conservation_partial_release_duplicate_proof_and_sod() -> None:
    """验证担保托管 1:1 冻结守恒、禁止同一回单重复质押、分批放款、交割凭证唯一性、SoD 与余款退回。"""
    rt = OntologyRuntime(cn_clearing_settlement, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        onboarding = rt.osdk(_actor("AccountOnboardingRole", "human:onboarding_zhou"))
        operator = rt.osdk(_actor("ClearingEscrowOperatorRole", "human:operator_chen"))
        reviewer = rt.osdk(_actor("ClearingReviewReversalRole", "human:reviewer_wang"))

        acc_a = _open_basic(
            onboarding,
            org_id="buyer_ent",
            uscc=USCC_A,
            org_name="申城轨道建设集团有限公司",
            opening_balance=Decimal("10000000.00"),
        )
        acc_b = _open_basic(
            onboarding,
            org_id="seller_ent",
            uscc=USCC_B,
            org_name="江南精密装备有限公司",
            opening_balance=Decimal("0.00"),
        )

        # 锁资 1000 万绑定唯一回单 BZ-001
        esc_ref = operator.services.invoke(
            ClearingOperationsService,
            "lock_corporate_escrow",
            payer_account_id=acc_a,
            payee_account_id=acc_b,
            commitment_ref="CONT-2026-01",
            deposit_receipt_no="BZ-2026-001",
            amount=Decimal("10000000.00"),
        ).return_value["escrow_ref"]
        assert onboarding.objects(ClearingAccount).get(acc_a).available_balance == Decimal("0.00")
        assert onboarding.objects(ClearingAccount).get(acc_a).escrow_locked_balance == Decimal("10000000.00")

        # 严禁同一保证金回单重复质押（先补入金排除余额不足干扰）
        onboarding.services.invoke(
            ClearingOperationsService,
            "deposit_funds",
            account_id=acc_a,
            amount=Decimal("2000000.00"),
            voucher_no="DEP-002",
        )
        with pytest.raises(InvariantError) as dup_rcpt:
            operator.services.invoke(
                ClearingOperationsService,
                "lock_corporate_escrow",
                payer_account_id=acc_a,
                payee_account_id=acc_b,
                commitment_ref="CONT-2026-02",
                deposit_receipt_no="BZ-2026-001",
                amount=Decimal("1000000.00"),
            )
        assert dup_rcpt.value.code == "DUPLICATE_DEPOSIT_RECEIPT"

        # 里程碑一：分批放款 600 万（制单 -> 独立复核）
        rel1_res = operator.services.invoke(
            ClearingOperationsService,
            "submit_escrow_release",
            escrow_ref=esc_ref,
            claim_amount=Decimal("6000000.00"),
            delivery_proof_ref="PROOF-SHA256-M1",
        ).return_value
        rel1 = rel1_res["release_id"]

        # 制单人同人复核被拒
        same_rev = rt.osdk(_actor("ClearingReviewReversalRole", "human:operator_chen"))
        with pytest.raises(InvariantError) as sod_err:
            same_rev.services.invoke(ClearingOperationsService, "approve_escrow_release", release_id=rel1)
        assert sod_err.value.code == "MAKER_CHECKER_VIOLATION"

        reviewer.services.invoke(ClearingOperationsService, "approve_escrow_release", release_id=rel1)
        assert onboarding.objects(ClearingAccount).get(acc_a).escrow_locked_balance == Decimal("4000000.00")
        assert onboarding.objects(ClearingAccount).get(acc_b).available_balance == Decimal("6000000.00")
        assert operator.objects(ClearingEscrowHold).get(esc_ref).status == "LOCKED"
        assert reviewer.objects(ClearingEscrowReviewWorkItem).get(rel1_res["复核工单号"]).status == "COMPLETED"

        # 重复使用已核销交割凭证被硬拦截
        with pytest.raises(InvariantError) as dup_proof:
            operator.services.invoke(
                ClearingOperationsService,
                "submit_escrow_release",
                escrow_ref=esc_ref,
                claim_amount=Decimal("2000000.00"),
                delivery_proof_ref="PROOF-SHA256-M1",
            )
        assert dup_proof.value.code == "DUPLICATE_DELIVERY_PROOF"

        # 超额放款（450 万 > 剩余 400 万）被硬拦截
        with pytest.raises(InvariantError) as over_claim:
            operator.services.invoke(
                ClearingOperationsService,
                "submit_escrow_release",
                escrow_ref=esc_ref,
                claim_amount=Decimal("4500000.00"),
                delivery_proof_ref="PROOF-SHA256-M2",
            )
        assert over_claim.value.code == "ESCROW_CLAIM_OUT_OF_RANGE"

        # 争议暂停阻断放款但不改变托管冻结额，解除后退回余款 400 万归零核销
        operator.services.invoke(
            ClearingOperationsService,
            "pause_escrow_for_dispute",
            escrow_ref=esc_ref,
            dispute_note="设备调试验收存在质量异议",
        )
        with pytest.raises(InvariantError) as paused_err:
            operator.services.invoke(
                ClearingOperationsService,
                "submit_escrow_release",
                escrow_ref=esc_ref,
                claim_amount=Decimal("1000000.00"),
                delivery_proof_ref="PROOF-SHA256-M2",
            )
        assert paused_err.value.code == "ESCROW_NOT_LOCKED"

        operator.services.invoke(
            ClearingOperationsService,
            "resume_escrow_after_dispute",
            escrow_ref=esc_ref,
            resolution_note="双方签署终止协议确认退回余款",
        )
        operator.services.invoke(
            ClearingOperationsService,
            "refund_corporate_escrow",
            escrow_ref=esc_ref,
            refund_amount=Decimal("4000000.00"),
            reason="调试失败协议解除退回余款",
        )
        assert onboarding.objects(ClearingAccount).get(acc_a).escrow_locked_balance == Decimal("0.00")
        assert onboarding.objects(ClearingAccount).get(acc_a).available_balance == Decimal("6000000.00")
        assert operator.objects(ClearingEscrowHold).get(esc_ref).status == "REFUNDED"
    finally:
        rt.close()


def test_judicial_enforcement_priority_personal_isolation_and_escrow_seizure() -> None:
    """验证司法文书唯一性、无核验拦截、冻结优先中止在途放款、执行官个人待办隔离及托管强制扣划。"""
    rt = OntologyRuntime(cn_clearing_settlement, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        onboarding = rt.osdk(_actor("AccountOnboardingRole", "human:onboarding_zhou"))
        operator = rt.osdk(_actor("ClearingEscrowOperatorRole", "human:operator_chen"))
        judicial = rt.osdk(_actor("JudicialEnforcementRole", "human:judicial_liu"))
        officer_zhang = rt.osdk(Actor(actor_id="organ:officer_zhang", role="EnforcementOfficerTerminal"))
        officer_sun = rt.osdk(Actor(actor_id="organ:officer_sun", role="EnforcementOfficerTerminal"))

        acc_debtor = _open_basic(
            onboarding,
            org_id="debtor_ent",
            uscc=USCC_A,
            org_name="华东智能制造股份有限公司",
            opening_balance=Decimal("5000000.00"),
        )
        acc_payee = _open_basic(
            onboarding,
            org_id="payee_ent",
            uscc=USCC_B,
            org_name="江南精密装备有限公司",
            opening_balance=Decimal("0.00"),
        )
        acc_court = _open_basic(
            onboarding,
            org_id="bj_court",
            uscc=USCC_COURT,
            org_name="北京市朝阳区人民法院执行案款专户",
            opening_balance=Decimal("0.00"),
        )

        # 先锁定 200 万托管并提交一笔待复核放款指令
        esc_ref = operator.services.invoke(
            ClearingOperationsService,
            "lock_corporate_escrow",
            payer_account_id=acc_debtor,
            payee_account_id=acc_payee,
            commitment_ref="CONT-ENF-01",
            deposit_receipt_no="BZ-ENF-001",
            amount=Decimal("2000000.00"),
        ).return_value["escrow_ref"]
        pending_rel = operator.services.invoke(
            ClearingOperationsService,
            "submit_escrow_release",
            escrow_ref=esc_ref,
            claim_amount=Decimal("1000000.00"),
            delivery_proof_ref="PROOF-ENF-01",
        ).return_value["release_id"]

        # 伪造/未核验摘要严禁冻结
        with pytest.raises(InvariantError) as unv:
            judicial.services.invoke(
                ClearingOperationsService,
                "register_judicial_freeze",
                order_no="(2026)伪造001号",
                issuing_authority="某法院",
                target_account_id=acc_debtor,
                freeze_amount=Decimal("1200000.00"),
                verify_digest="FAKE_DIGEST",
                officer_actor_id="organ:officer_zhang",
            )
        assert unv.value.code == "ENFORCEMENT_UNVERIFIED"

        # 合法法院冻结 120 万 -> 即时中止该户待复核托管放款指令 + 定向派发张法官回执待办
        frz_res = judicial.services.invoke(
            ClearingOperationsService,
            "register_judicial_freeze",
            order_no="TAX-2026-0417-0001",
            issuing_authority="国家税务总局上海市税务局",
            target_account_id=acc_debtor,
            freeze_amount=Decimal("1200000.00"),
            verify_digest="VERIFIED:abc1234567890def",
            officer_actor_id="organ:officer_zhang",
            secret_case_note="协查密档：重点税务稽查专案涉密摘要",
        ).return_value
        assert operator.objects(EscrowReleaseInstruction).get(pending_rel).status == "CANCELLED"
        assert onboarding.objects(ClearingAccount).get(acc_debtor).judicial_frozen_balance == Decimal("1200000.00")

        # 个人实名待办隔离：孙法官严禁认领张法官的送达回执待办
        wi_id = frz_res["回执工单号"]
        with pytest.raises(PermissionDeniedError) as other_off:
            officer_sun.work_items.start(wi_id)
        assert other_off.value.code == "WORK_ITEM_ASSIGNED_TO_OTHER"

        officer_zhang.work_items.start(wi_id)
        officer_zhang.work_items.complete(
            wi_id,
            resolution="张法官已本人签收冻结回执",
            result_payload={"acknowledged": True, "officer_note": "金额与冻结回执一致"},
        )
        judicial.services.invoke(ClearingOperationsService, "record_enforcement_ack", item_id=wi_id)
        assert judicial.objects(JudicialEnforcementOrder).get("TAX-2026-0417-0001").officer_ack_recorded is True

        # 同一唯一执行文书号禁止重复使用
        with pytest.raises(InvariantError) as dup_ord:
            judicial.services.invoke(
                ClearingOperationsService,
                "register_judicial_freeze",
                order_no="TAX-2026-0417-0001",
                issuing_authority="国家税务总局上海市税务局",
                target_account_id=acc_debtor,
                freeze_amount=Decimal("100000.00"),
                verify_digest="VERIFIED:abc1234567890def",
                officer_actor_id="organ:officer_zhang",
            )
        assert dup_ord.value.code == "DUPLICATE_ENFORCEMENT_ORDER"

        # 部分解冻 80 万 -> 剩余 40 万冻结 -> 强制扣划 30 万（余 10 万自动释回可用余额）
        judicial.services.invoke(
            ClearingOperationsService,
            "unfreeze_judicial_order",
            order_no="TAX-2026-0417-0001",
            unfreeze_amount=Decimal("800000.00"),
            notice_ref="解冻通知01",
        )
        assert onboarding.objects(ClearingAccount).get(acc_debtor).judicial_frozen_balance == Decimal("400000.00")

        judicial.services.invoke(
            ClearingOperationsService,
            "execute_judicial_debit",
            order_no="TAX-2026-0417-0001",
            recipient_account_id=acc_court,
            debit_amount=Decimal("300000.00"),
        )
        assert onboarding.objects(ClearingAccount).get(acc_debtor).judicial_frozen_balance == Decimal("0.00")
        assert onboarding.objects(ClearingAccount).get(acc_court).available_balance == Decimal("300000.00")

        # 直接对未结托管单执行唯一文书强制扣划 150 万（剩余 50 万保持 1:1 守恒）
        judicial.services.invoke(
            ClearingOperationsService,
            "execute_escrow_judicial_debit",
            order_no="(2026)京0105执1234号",
            issuing_authority="北京市朝阳区人民法院",
            escrow_ref=esc_ref,
            recipient_account_id=acc_court,
            debit_amount=Decimal("1500000.00"),
            verify_digest="VERIFIED:9988776655443322",
            officer_actor_id="organ:officer_sun",
        )
        assert onboarding.objects(ClearingAccount).get(acc_debtor).escrow_locked_balance == Decimal("500000.00")
        assert onboarding.objects(ClearingAccount).get(acc_court).available_balance == Decimal("1800000.00")

        # 同一文书号二次扣划或超剩余冻结额扣划均被拒绝
        with pytest.raises(InvariantError) as dup_esc_ord:
            judicial.services.invoke(
                ClearingOperationsService,
                "execute_escrow_judicial_debit",
                order_no="(2026)京0105执1234号",
                issuing_authority="北京市朝阳区人民法院",
                escrow_ref=esc_ref,
                recipient_account_id=acc_court,
                debit_amount=Decimal("100000.00"),
                verify_digest="VERIFIED:9988776655443322",
                officer_actor_id="organ:officer_sun",
            )
        assert dup_esc_ord.value.code == "DUPLICATE_ENFORCEMENT_ORDER"

        with pytest.raises(InvariantError) as over_esc:
            judicial.services.invoke(
                ClearingOperationsService,
                "execute_escrow_judicial_debit",
                order_no="(2026)京0105执9999号",
                issuing_authority="北京市朝阳区人民法院",
                escrow_ref=esc_ref,
                recipient_account_id=acc_court,
                debit_amount=Decimal("600000.00"),
                verify_digest="VERIFIED:1122334455667788",
                officer_actor_id="organ:officer_sun",
            )
        assert over_esc.value.code == "ENFORCEMENT_OVER_DEBIT"
    finally:
        rt.close()


def test_masked_fields_zero_leakage_and_confirm_gates() -> None:
    """验证所有敏感密评字段强制脱敏零泄露，且高风险不可逆操作全部启用 requires_confirm=True。"""
    for high_risk in (
        "ClearingOperationsService.close_corporate_account",
        "ClearingOperationsService.retire_risk_policy",
        "ClearingOperationsService.block_aml_transfer",
        "ClearingOperationsService.reverse_settled_transfer",
        "ClearingOperationsService.execute_judicial_debit",
        "ClearingOperationsService.execute_escrow_judicial_debit",
        "ClearingOperationsService.execute_escrow_dispute_ruling_refund",
    ):
        assert cn_clearing_settlement.actions[high_risk].requires_confirm is True

    rt = OntologyRuntime(cn_clearing_settlement, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        onboarding = rt.osdk(_actor("AccountOnboardingRole", "human:onboarding_zhou"))
        operator = rt.osdk(_actor("ClearingEscrowOperatorRole", "human:operator_chen"))
        aml = rt.osdk(_actor("AmlComplianceRole", "human:aml_lin"))

        secret_kyc = "TOPSECRET-KYC-UBO-ID-998877"
        secret_aml = "TOPSECRET-AML-INVESTIGATION-MEMO"

        acc_a = _open_basic(
            onboarding,
            org_id="secret_corp",
            uscc=USCC_A,
            org_name="华东智能制造股份有限公司",
            opening_balance=Decimal("1000000.00"),
            kyc_secret_memo=secret_kyc,
        )
        acc_b = _open_basic(
            onboarding,
            org_id="partner_corp",
            uscc=USCC_B,
            org_name="江南精密装备有限公司",
        )
        tr_ref = operator.services.invoke(
            ClearingOperationsService,
            "submit_internal_transfer",
            from_account_id=acc_a,
            to_account_id=acc_b,
            amount=Decimal("600000.00"),
            purpose="大额货款测试脱敏",
        ).return_value["transfer_ref"]
        aml.services.invoke(
            ClearingOperationsService,
            "approve_aml_transfer",
            transfer_ref=tr_ref,
            aml_internal_note=secret_aml,
        )

        # 普通受控视图必须脱敏为 "***"
        masked_acct = operator.objects(ClearingAccount).get(acc_a)
        assert masked_acct.kyc_secret_memo == "***"
        masked_tr = operator.objects(ClearingTransferOrder).get(tr_ref)
        assert masked_tr.aml_internal_note == "***"

        # 对外公开门户与标准协议接口绝不泄露任何脱敏密评明文
        pub_sdk = rt.osdk(Actor(actor_id="ext:visitor", role="__public__"))
        pub_info = pub_sdk.services.invoke(
            PublicClearingPortal, "query_account_public_status", org_id="secret_corp"
        )
        pub_json = json.dumps(pub_info, ensure_ascii=False)
        assert secret_kyc not in pub_json and secret_aml not in pub_json
        assert pub_info["是否已开户"] is True
        assert "可用资金余额" not in pub_json
    finally:
        rt.close()
