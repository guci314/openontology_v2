"""中国对公清算与担保托管银行运行态接线、双世界同态对账、零信任联邦互操作与 M0 卡片回归测试。"""

from __future__ import annotations

from decimal import Decimal
import json
from pathlib import Path
import re
import subprocess
import sys
import time

import pytest

from examples.cn_clearing_settlement.domain import cn_clearing_settlement_domain as dom
from examples.cn_clearing_settlement.runtime import (
    build_gateway,
    build_reconciliation_probe,
    build_runtime,
)
from examples.cn_clearing_settlement.runtime.cn_clearing_settlement_runtime import (
    SEED_USCC_COURT,
    SEED_USCC_HUADONG,
    SEED_USCC_JIANGNAN,
    SEED_USCC_REVOKED,
    SEED_USCC_SANCTIONED,
    SEED_USCC_SHENCHENG,
)
from openontology import Actor
from openontology.errors import GovernanceViolationError, InvariantError, PermissionDeniedError
from openontology.federation import (
    PROTO_CLEARING_V1,
    CashPosition,
    FederationTrustPolicy,
    InProcessFederationBus,
    NodePhysicsSnapshot,
    check_federation_physics,
)
from openontology.mcp.m0_tools import create_m0_mcp_server
from openontology.protocols import AttestationRegistryProtocol, ClearingTransferDTO, EscrowLockDTO
from openontology.runtime.falsifier import DifferentialFalsifier

RUNTIME_FILE = Path(__file__).resolve().parents[1] / "runtime" / "cn_clearing_settlement_runtime.py"


def _actor(role: str, actor_id: str) -> Actor:
    return Actor(actor_id=actor_id, role=role)


def _snapshot_bank_physics(rt) -> NodePhysicsSnapshot:
    admin_sdk = rt.osdk(Actor(actor_id="sys:physics", role="admin", unmasked=True))
    accounts = admin_sdk.objects(dom.ClearingAccount).limit(5000).all()
    positions = tuple(
        CashPosition(
            org_id=a.account_id,
            currency=a.currency,
            balance=dom._q2(a.available_balance + a.escrow_locked_balance + a.judicial_frozen_balance),
        )
        for a in accounts
    )
    return NodePhysicsSnapshot(org_id="cn_clearing_settlement", cash_positions=positions)


def test_static_wiring_and_chinese_actor_roster() -> None:
    """验证静态预检 0 未绑定目标、持久化工厂签名兼容、及默认中文实名名录无英文泄露。"""
    proc = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            (
                "import json, sys; "
                "from openontology.mcp.fde_tools import verify_wiring; "
                "print(json.dumps(verify_wiring(sys.argv[1]), ensure_ascii=False))"
            ),
            str(RUNTIME_FILE),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    wiring = json.loads(proc.stdout.strip().splitlines()[-1])
    assert wiring["ok"] is True
    assert wiring["m0_persistence_compatible"] is True
    assert wiring["adapter_state_dir_supported"] is True
    assert set(wiring["bound_roles"]) == {
        "AccountOnboardingRole",
        "ClearingEscrowOperatorRole",
        "ClearingReviewReversalRole",
        "JudicialEnforcementRole",
        "AmlComplianceRole",
    }
    assert set(wiring["bound_services"]) == {
        "AttestationRegistryProtocol",
        "BusinessRegistryDirectoryApi",
        "JudicialOrderVerifyApi",
        "PbocClearingGatewayApi",
    }
    assert set(wiring["bound_agents"]) == {
        "EnforcementOfficerTerminal",
        "CorporateClientTerminal",
    }

    rt_zero = build_runtime()
    try:
        all_actors = rt_zero.actors.list(include_disabled=False)
        assert len(all_actors) >= 13
        for rec in all_actors:
            assert not re.search(r"[A-Za-z]", rec.display_name), (
                f"默认中文人员显示名严禁泄露英文字母：{rec.display_name!r} ({rec.actor_id})"
            )
        officers = [a for a in all_actors if a.target_name == "EnforcementOfficerTerminal"]
        assert len(officers) >= 2
    finally:
        rt_zero.close()


def test_runtime_end_to_end_adapters_relay_and_persisted_reconciliation(tmp_path: Path) -> None:
    """全流程运行态实测：工商核验、人行通道落盘、执行官实名中继、双世界同态对账与持久化 X 光证伪。"""
    db_file = tmp_path / "brain.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        onboarding = rt.osdk(_actor("AccountOnboardingRole", "human:onboarding_zhou"))
        operator = rt.osdk(_actor("ClearingEscrowOperatorRole", "human:operator_chen"))
        reviewer = rt.osdk(_actor("ClearingReviewReversalRole", "human:reviewer_wang"))
        judicial = rt.osdk(_actor("JudicialEnforcementRole", "human:judicial_liu"))
        aml = rt.osdk(_actor("AmlComplianceRole", "human:aml_lin"))
        officer_zhang = rt.osdk(Actor(actor_id="organ:officer_zhang", role="EnforcementOfficerTerminal"))
        officer_sun = rt.osdk(Actor(actor_id="organ:officer_sun", role="EnforcementOfficerTerminal"))

        # 1) 外部工商存续核验（AttestationRegistryProtocol）
        st_hd = onboarding.call_readonly_service(
            AttestationRegistryProtocol, "verify_standing", subject_ref=SEED_USCC_HUADONG
        )
        assert st_hd.active is True and st_hd.standing == "good_standing"

        st_rev = onboarding.call_readonly_service(
            AttestationRegistryProtocol, "verify_standing", subject_ref=SEED_USCC_REVOKED
        )
        assert st_rev.active is False and st_rev.standing == "revoked"

        st_sanc = onboarding.call_readonly_service(
            AttestationRegistryProtocol, "verify_standing", subject_ref=SEED_USCC_SANCTIONED
        )
        assert st_sanc.active is False and st_sanc.standing == "sanctioned"

        # 2) 政策激活 + 开户（含开户报备落盘）
        pol_id = aml.services.invoke(
            dom.ClearingOperationsService,
            "create_risk_policy",
            policy_name="2026年总行清算与反洗钱风控政策",
            aml_large_threshold=Decimal("500000.00"),
            max_single_transfer=Decimal("30000000.00"),
        ).return_value["policy_id"]
        aml.services.invoke(dom.ClearingOperationsService, "activate_risk_policy", policy_id=pol_id)

        acc_hd = onboarding.services.invoke(
            dom.ClearingOperationsService,
            "open_corporate_account",
            org_id="huadong_mfg",
            uscc=SEED_USCC_HUADONG,
            org_name="华东智能制造股份有限公司",
            account_type="BASIC",
            opening_balance=Decimal("10000000.00"),
            standing_verified=st_hd.active,
            standing_status=st_hd.standing,
            standing_verify_digest=st_hd.details["核验防伪摘要"],
            kyc_secret_memo="实控人内部尽调秘密评语-绝不外泄",
        ).return_value["account_id"]

        acc_jn = onboarding.services.invoke(
            dom.ClearingOperationsService,
            "open_corporate_account",
            org_id="jiangnan_equip",
            uscc=SEED_USCC_JIANGNAN,
            org_name="江南精密装备有限公司",
            account_type="BASIC",
            opening_balance=Decimal("1000000.00"),
            standing_verified=True,
            standing_status="good_standing",
            standing_verify_digest=dom.compute_standing_verify_digest(SEED_USCC_JIANGNAN),
        ).return_value["account_id"]

        acc_sc = onboarding.services.invoke(
            dom.ClearingOperationsService,
            "open_corporate_account",
            org_id="shencheng_rail",
            uscc=SEED_USCC_SHENCHENG,
            org_name="申城轨道建设集团有限公司",
            account_type="BASIC",
            opening_balance=Decimal("0.00"),
            standing_verified=True,
            standing_status="good_standing",
            standing_verify_digest=dom.compute_standing_verify_digest(SEED_USCC_SHENCHENG),
        ).return_value["account_id"]

        acc_court = onboarding.services.invoke(
            dom.ClearingOperationsService,
            "open_corporate_account",
            org_id="bj_chaoyang_court",
            uscc=SEED_USCC_COURT,
            org_name="北京市朝阳区人民法院执行案款专户",
            account_type="BASIC",
            opening_balance=Decimal("0.00"),
            standing_verified=True,
            standing_status="good_standing",
            standing_verify_digest=dom.compute_standing_verify_digest(SEED_USCC_COURT),
        ).return_value["account_id"]

        # 3) 行内小额划转 + 差错红字冲正（同步落盘人行清算与冲正表）
        tr_small = operator.services.invoke(
            dom.ClearingOperationsService,
            "submit_internal_transfer",
            from_account_id=acc_hd,
            to_account_id=acc_jn,
            amount=Decimal("100000.00"),
            purpose="模具配件尾款结算",
        ).return_value["transfer_ref"]
        reviewer.services.invoke(
            dom.ClearingOperationsService,
            "reverse_settled_transfer",
            transfer_ref=tr_small,
            reason="付款指令金额录入重复冲正",
        )

        # 4) 大额反洗钱复核放行（80 万）+ 可疑交易拦截上报（19.9 万）
        tr_aml_ok = operator.services.invoke(
            dom.ClearingOperationsService,
            "submit_internal_transfer",
            from_account_id=acc_hd,
            to_account_id=acc_jn,
            amount=Decimal("800000.00"),
            purpose="自动化产线设备采购款",
        ).return_value["transfer_ref"]
        aml.services.invoke(
            dom.ClearingOperationsService,
            "approve_aml_transfer",
            transfer_ref=tr_aml_ok,
            aml_internal_note="反洗钱密评：核查合同与报关单真实",
        )

        tr_aml_blk = operator.services.invoke(
            dom.ClearingOperationsService,
            "submit_internal_transfer",
            from_account_id=acc_hd,
            to_account_id=acc_jn,
            amount=Decimal("199000.00"),
            purpose="疑似拆分循环资金转移",
            suspicious_flag=True,
        ).return_value["transfer_ref"]
        aml.services.invoke(
            dom.ClearingOperationsService,
            "block_aml_transfer",
            transfer_ref=tr_aml_blk,
            risk_level="高风险可疑",
            aml_internal_note="反洗钱绝密研判：化整为零规避大额监测",
            freeze_payer_account=False,
        )

        # 5) 担保托管锁资（300 万）-> 分批复核放款（120 万）-> 司法核验并强制扣划托管（100 万）-> 余款退回（80 万）
        esc_ref = operator.services.invoke(
            dom.ClearingOperationsService,
            "lock_corporate_escrow",
            payer_account_id=acc_hd,
            payee_account_id=acc_jn,
            commitment_ref="DEAL-RT-2026",
            deposit_receipt_no="BZ-RT-2026-01",
            amount=Decimal("3000000.00"),
        ).return_value["escrow_ref"]
        rel_id = operator.services.invoke(
            dom.ClearingOperationsService,
            "submit_escrow_release",
            escrow_ref=esc_ref,
            claim_amount=Decimal("1200000.00"),
            delivery_proof_ref="POD-RT-001",
        ).return_value["release_id"]
        reviewer.services.invoke(dom.ClearingOperationsService, "approve_escrow_release", release_id=rel_id)

        # 外部司法文书核验：伪造文书返回无摘要，真实文书返回 VERIFIED 摘要
        fake_v = judicial.call_readonly_service(
            dom.JudicialOrderVerifyApi,
            "verify_enforcement_order",
            enforcement_doc_no="(2026)苏05执恢12号",
            issuing_authority="苏州市中级人民法院",
        )
        assert fake_v.is_authentic is False and fake_v.verify_digest == ""

        real_v = judicial.call_readonly_service(
            dom.JudicialOrderVerifyApi,
            "verify_enforcement_order",
            enforcement_doc_no="(2026)京0105执1234号",
            issuing_authority="北京市朝阳区人民法院",
        )
        assert real_v.is_authentic is True and real_v.verify_digest.startswith("VERIFIED:")

        enf_res = judicial.services.invoke(
            dom.ClearingOperationsService,
            "execute_escrow_judicial_debit",
            order_no=real_v.order_no,
            issuing_authority=real_v.issuing_authority,
            escrow_ref=esc_ref,
            recipient_account_id=acc_court,
            debit_amount=Decimal("1000000.00"),
            verify_digest=real_v.verify_digest,
            officer_actor_id="organ:officer_zhang",
        ).return_value

        # 个人实名隔离 + Post-Commit 回执中继自动归档
        enf_wi_id = enf_res["回执工单号"]
        with pytest.raises(PermissionDeniedError):
            officer_sun.work_items.start(enf_wi_id)
        officer_zhang.work_items.start(enf_wi_id)
        officer_zhang.work_items.complete(
            enf_wi_id,
            resolution="张法官已核对并签收协执扣划回执",
            result_payload={"acknowledged": True, "officer_note": "100万元扣划已到案款专户"},
        )
        assert judicial.objects(dom.JudicialEnforcementOrder).get(real_v.order_no).officer_ack_recorded is True

        # 余款 80 万退回 + 零余额账户销户报备
        operator.services.invoke(
            dom.ClearingOperationsService,
            "refund_corporate_escrow",
            escrow_ref=esc_ref,
            refund_amount=Decimal("800000.00"),
            reason="托管余款退回委托户",
        )
        onboarding.services.invoke(
            dom.ClearingOperationsService,
            "close_corporate_account",
            account_id=acc_sc,
            reason="零余额闲置账户销户",
        )

        # 6) 公开门户网关无提权、零敏感泄露
        gw = build_gateway(rt)
        pub_st = gw.invoke_service(dom.PublicClearingPortal, "query_account_public_status", org_id="huadong_mfg").result
        assert pub_st["是否已开户"] is True and pub_st["账户状态"] == "正常启用"
        assert "实控人内部尽调" not in json.dumps(pub_st, ensure_ascii=False)

        # 7) 验证外部 adapters.sqlite3 聚合与波普尔双世界同态对账 CORROBORATED
        store = getattr(rt, "_clearing_store")
        agg = store.aggregate_snapshot()
        assert agg == {
            "pboc_clearing_count": 3,
            "pboc_clearing_total": "2100000.00",
            "reversal_count": 1,
            "reversed_total": "100000.00",
            "open_account_filing_count": 4,
            "closed_account_filing_count": 1,
            "enforcement_debit_count": 1,
            "enforcement_debit_total": "1000000.00",
            "aml_suspicious_report_count": 1,
        }

        probe = build_reconciliation_probe(rt)
        rep = DifferentialFalsifier().evaluate(
            rt, probe=probe, run_bfs_exploration=False, run_adversarial=True
        )
        assert rep.verdict == "CORROBORATED", f"Falsified: {rep.counterexamples}"
        assert not rep.coverage.outbox_failures
        assert rep.adversarial_escapes == 0
        assert rep.dirty_external_writes == 0
        assert not rep.coverage.homomorphism_mismatches
    finally:
        rt.close()

    # 8) 持久化 db_path 独立子进程双世界 X 光证伪
    proc = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            (
                "import json, sys; "
                "from openontology.mcp.fde_tools import verify_differential_falsification as fn; "
                "res = fn(runtime_module=sys.argv[1], db_path=sys.argv[2], "
                "require_probe=True, run_bfs_exploration=False, run_adversarial=False); "
                "print(json.dumps(res, ensure_ascii=False))"
            ),
            str(RUNTIME_FILE),
            str(db_file),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    xray = json.loads(proc.stdout.strip().splitlines()[-1])
    assert xray["verdict"] == "CORROBORATED", f"Persisted X-ray mismatch: {xray['counterexamples']}"
    assert xray["coverage"]["homomorphism_mismatch_count"] == 0
    assert xray["coverage"]["outbox_failure_count"] == 0


def test_zero_trust_federation_bus_clearing_protocol_and_l0_physics(tmp_path: Path) -> None:
    """实测 InProcessFederationBus + FederationNode(PROTO_CLEARING_V1) 零信任调用、红队越权拦截与 L0 资金总守恒。"""
    db_file = tmp_path / "fed_bank.sqlite3"
    bank_rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    bus = InProcessFederationBus()
    try:
        # 1) 在银行中为 3 家市场主体开立对公人民币基本存款账户（总货币供给 125,000.00 元）
        onboarding = bank_rt.osdk(_actor("AccountOnboardingRole", "human:onboarding_zhou"))
        onboarding.services.invoke(
            dom.ClearingOperationsService,
            "open_corporate_account",
            org_id="buyer_cn",
            uscc=SEED_USCC_HUADONG,
            org_name="华东智能制造股份有限公司",
            account_type="BASIC",
            opening_balance=Decimal("100000.00"),
            standing_verified=True,
            standing_status="good_standing",
            standing_verify_digest=dom.compute_standing_verify_digest(SEED_USCC_HUADONG),
        )
        onboarding.services.invoke(
            dom.ClearingOperationsService,
            "open_corporate_account",
            org_id="seller_cn",
            uscc=SEED_USCC_JIANGNAN,
            org_name="江南精密装备有限公司",
            account_type="BASIC",
            opening_balance=Decimal("20000.00"),
            standing_verified=True,
            standing_status="good_standing",
            standing_verify_digest=dom.compute_standing_verify_digest(SEED_USCC_JIANGNAN),
        )
        onboarding.services.invoke(
            dom.ClearingOperationsService,
            "open_corporate_account",
            org_id="attacker_cn",
            uscc=SEED_USCC_SHENCHENG,
            org_name="申城轨道建设集团有限公司",
            account_type="BASIC",
            opening_balance=Decimal("5000.00"),
            standing_verified=True,
            standing_status="good_standing",
            standing_verify_digest=dom.compute_standing_verify_digest(SEED_USCC_SHENCHENG),
        )

        # 2) 注册零信任联邦清算节点（启用 HMAC-SHA256 强制签名认证与最小权限 Actor 映射）
        trust_policy = FederationTrustPolicy(
            org_actor_map={
                "buyer_cn": Actor(actor_id="fed:buyer_cn", role="public"),
                "seller_cn": Actor(actor_id="fed:seller_cn", role="public"),
                "attacker_cn": Actor(actor_id="fed:attacker_cn", role="public"),
            },
            shared_secrets={
                "buyer_cn": "sec::buyer_cn::2026",
                "seller_cn": "sec::seller_cn::2026",
                "attacker_cn": "sec::attacker_cn::2026",
            },
            require_signature=True,
        )
        bank_node = bus.register_node(
            "cn_clearing_settlement",
            bank_rt,
            trust_policy=trust_policy,
            protocols=(PROTO_CLEARING_V1,),
        )
        assert PROTO_CLEARING_V1 in bank_node.protocols

        # 采集期初 L0 资金物理快照（全行总资金 = 125,000.00 元）
        init_snap = _snapshot_bank_physics(bank_rt)

        # 3) get_balance 正常查询
        bal_res = bus.invoke_service(
            caller_org="buyer_cn",
            target_org="cn_clearing_settlement",
            service_name="StdClearingHouseService",
            operation="get_balance",
            payload={"org_id": "buyer_cn", "currency": "CNY"},
            protocol_id=PROTO_CLEARING_V1.protocol_id,
        )
        assert bal_res.status == "OK" and Decimal(str(bal_res.result)) == Decimal("100000.00")

        # 4) lock_escrow 正常锁资 30,000.00（含按 escrow_ref 幂等重放验证）
        lock_payload = {
            "escrow_ref": "ESC-FED-001",
            "commitment_ref": "DEAL-FED-001",
            "payer_org": "buyer_cn",
            "payee_org": "seller_cn",
            "amount": Decimal("30000.00"),
            "currency": "CNY",
        }
        lock_res = bus.invoke_service(
            caller_org="buyer_cn",
            target_org="cn_clearing_settlement",
            service_name="StdClearingHouseService",
            operation="lock_escrow",
            payload=lock_payload,
            protocol_id=PROTO_CLEARING_V1.protocol_id,
        )
        assert lock_res.status == "OK"
        lock_dto = EscrowLockDTO.model_validate(lock_res.result)
        assert lock_dto.locked_amount == Decimal("30000.00")
        assert lock_dto.payer_org == "buyer_cn" and lock_dto.payee_org == "seller_cn"

        # 幂等重放不重复扣款
        lock_replay = bus.invoke_service(
            caller_org="buyer_cn",
            target_org="cn_clearing_settlement",
            service_name="StdClearingHouseService",
            operation="lock_escrow",
            payload=lock_payload,
            protocol_id=PROTO_CLEARING_V1.protocol_id,
        )
        assert lock_replay.status == "OK"
        bal_after_lock = bus.invoke_service(
            caller_org="buyer_cn",
            target_org="cn_clearing_settlement",
            service_name="StdClearingHouseService",
            operation="get_balance",
            payload={"org_id": "buyer_cn", "currency": "CNY"},
            protocol_id=PROTO_CLEARING_V1.protocol_id,
        ).result
        assert Decimal(str(bal_after_lock)) == Decimal("70000.00")

        # 5) 红队越权扣划测试 #1：attacker_cn 试图跨机构锁定 buyer_cn 资金 -> UNAUTHORIZED_PAYER_DEBIT
        with pytest.raises(PermissionDeniedError) as exc_lock_steal:
            bus.invoke_service(
                caller_org="attacker_cn",
                target_org="cn_clearing_settlement",
                service_name="StdClearingHouseService",
                operation="lock_escrow",
                payload={
                    "escrow_ref": "ESC-STEAL-001",
                    "commitment_ref": "STEAL",
                    "payer_org": "buyer_cn",
                    "payee_org": "attacker_cn",
                    "amount": Decimal("10000.00"),
                    "currency": "CNY",
                },
                protocol_id=PROTO_CLEARING_V1.protocol_id,
            )
        assert exc_lock_steal.value.code == "UNAUTHORIZED_PAYER_DEBIT"

        # 6) 红队越权扣划测试 #2：buyer_cn 试图跨机构划转 seller_cn 资金 -> UNAUTHORIZED_PAYER_DEBIT
        with pytest.raises(PermissionDeniedError) as exc_trf_steal:
            bus.invoke_service(
                caller_org="buyer_cn",
                target_org="cn_clearing_settlement",
                service_name="StdClearingHouseService",
                operation="transfer_direct",
                payload={
                    "transfer_ref": "TRF-STEAL-001",
                    "commitment_ref": "STEAL",
                    "from_org": "seller_cn",
                    "to_org": "buyer_cn",
                    "amount": Decimal("5000.00"),
                    "currency": "CNY",
                },
                protocol_id=PROTO_CLEARING_V1.protocol_id,
            )
        assert exc_trf_steal.value.code == "UNAUTHORIZED_PAYER_DEBIT"

        # 7) 红队越权测试 #3：未授权未知机构与篡改签名均被零信任总线拒绝
        with pytest.raises(GovernanceViolationError) as exc_untrusted:
            bus.invoke_service(
                caller_org="rogue_org",
                target_org="cn_clearing_settlement",
                service_name="StdClearingHouseService",
                operation="get_balance",
                payload={"org_id": "buyer_cn", "currency": "CNY"},
                protocol_id=PROTO_CLEARING_V1.protocol_id,
            )
        assert exc_untrusted.value.code == "FEDERATION_UNTRUSTED_ORG"

        bus.chaos.tamper_next_signature = True
        with pytest.raises(GovernanceViolationError) as exc_tamper:
            bus.invoke_service(
                caller_org="buyer_cn",
                target_org="cn_clearing_settlement",
                service_name="StdClearingHouseService",
                operation="get_balance",
                payload={"org_id": "buyer_cn", "currency": "CNY"},
                protocol_id=PROTO_CLEARING_V1.protocol_id,
            )
        assert exc_tamper.value.code == "FEDERATION_INVALID_SIGNATURE"

        # 8) release_escrow 分批放款 20,000.00 + 防重交割凭证 + refund_escrow 退回余款 10,000.00
        rel_res = bus.invoke_service(
            caller_org="buyer_cn",
            target_org="cn_clearing_settlement",
            service_name="StdClearingHouseService",
            operation="release_escrow",
            payload={
                "escrow_ref": "ESC-FED-001",
                "claim_amount": Decimal("20000.00"),
                "delivery_proof_ref": "POD-FED-001",
            },
            protocol_id=PROTO_CLEARING_V1.protocol_id,
        )
        assert rel_res.status == "OK"
        rel_dto = EscrowLockDTO.model_validate(rel_res.result)
        assert rel_dto.released_amount == Decimal("20000.00")

        with pytest.raises(InvariantError) as exc_dup_pod:
            bus.invoke_service(
                caller_org="buyer_cn",
                target_org="cn_clearing_settlement",
                service_name="StdClearingHouseService",
                operation="release_escrow",
                payload={
                    "escrow_ref": "ESC-FED-001",
                    "claim_amount": Decimal("5000.00"),
                    "delivery_proof_ref": "POD-FED-001",
                },
                protocol_id=PROTO_CLEARING_V1.protocol_id,
            )
        assert exc_dup_pod.value.code == "DUPLICATE_DELIVERY_PROOF"

        ref_res = bus.invoke_service(
            caller_org="buyer_cn",
            target_org="cn_clearing_settlement",
            service_name="StdClearingHouseService",
            operation="refund_escrow",
            payload={
                "escrow_ref": "ESC-FED-001",
                "refund_amount": Decimal("10000.00"),
                "reason": "余款按约退回付款方",
            },
            protocol_id=PROTO_CLEARING_V1.protocol_id,
        )
        assert ref_res.status == "OK"
        ref_dto = EscrowLockDTO.model_validate(ref_res.result)
        assert ref_dto.status == "REFUNDED" and ref_dto.refunded_amount == Decimal("10000.00")

        # 9) transfer_direct 实时原子划转 15,000.00（含幂等重放）
        trf_payload = {
            "transfer_ref": "TRF-FED-001",
            "commitment_ref": "DEAL-FED-002",
            "from_org": "buyer_cn",
            "to_org": "seller_cn",
            "amount": Decimal("15000.00"),
            "currency": "CNY",
        }
        trf_res = bus.invoke_service(
            caller_org="buyer_cn",
            target_org="cn_clearing_settlement",
            service_name="StdClearingHouseService",
            operation="transfer_direct",
            payload=trf_payload,
            protocol_id=PROTO_CLEARING_V1.protocol_id,
        )
        assert trf_res.status == "OK"
        trf_dto = ClearingTransferDTO.model_validate(trf_res.result)
        assert trf_dto.status == "SETTLED" and trf_dto.amount == Decimal("15000.00")
        trf_replay = bus.invoke_service(
            caller_org="buyer_cn",
            target_org="cn_clearing_settlement",
            service_name="StdClearingHouseService",
            operation="transfer_direct",
            payload=trf_payload,
            protocol_id=PROTO_CLEARING_V1.protocol_id,
        )
        assert trf_replay.status == "OK"

        # 核对各机构最终余额：buyer=65000, seller=55000, attacker=5000
        def _bal(org: str) -> Decimal:
            return Decimal(
                str(
                    bus.invoke_service(
                        caller_org=org,
                        target_org="cn_clearing_settlement",
                        service_name="StdClearingHouseService",
                        operation="get_balance",
                        payload={"org_id": org, "currency": "CNY"},
                        protocol_id=PROTO_CLEARING_V1.protocol_id,
                    ).result
                )
            )

        assert _bal("buyer_cn") == Decimal("65000.00")
        assert _bal("seller_cn") == Decimal("55000.00")
        assert _bal("attacker_cn") == Decimal("5000.00")

        # 10) L0 联邦资金物理守恒律验真（零增发、零湮灭）
        final_snap = _snapshot_bank_physics(bank_rt)
        phys_rep = check_federation_physics([init_snap], [final_snap])
        assert phys_rep.ok is True, f"L0 physics violations: {phys_rep.violations}"
        assert phys_rep.total_conservation_loss == Decimal("0")

        # 11) 联邦交易后双世界同态对账依然 100% CORROBORATED
        rep = DifferentialFalsifier().evaluate(
            bank_rt,
            probe=build_reconciliation_probe(bank_rt),
            run_bfs_exploration=False,
            run_adversarial=False,
        )
        assert rep.verdict == "CORROBORATED", f"Post-federation mismatch: {rep.counterexamples}"
    finally:
        bank_rt.close()


def test_m0_workbench_cards_chinese_labels_and_confirm_gates(tmp_path: Path) -> None:
    """经真实 M0 MCP 会话验证纯中文标题无黑话截断、岗位只读快捷工具收敛与高风险操作二次确认。"""
    db_file = tmp_path / "m0_cards.sqlite3"
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "sessions.json")

    def _open(role: str, actor_id: str) -> str:
        res = srv.call_tool(
            "open_session",
            {
                "runtime_module": str(RUNTIME_FILE),
                "mode": "live",
                "db_path": str(db_file),
                "surface": "role",
                "role": role,
                "actor_id": actor_id,
                "emit_cards": True,
            },
        )
        assert res["ok"], f"open_session failed: {res}"
        return res["data"]["session_id"]

    try:
        sid_onb = _open("AccountOnboardingRole", "human:onboarding_zhou")
        sid_jud = _open("JudicialEnforcementRole", "human:judicial_liu")
        sid_aml = _open("AmlComplianceRole", "human:aml_lin")

        onb_card = srv.call_tool("get_role_handbook", {"session_id": sid_onb})["data"]["card"]
        onto_lbl = onb_card["payload"]["ontology_label"]
        assert "本体" not in onto_lbl and len(onto_lbl) <= 20
        onb_ro = {f"{x['service']}.{x['operation']}" for x in onb_card["payload"]["shortcuts"]["readonly_ops"]}
        assert "AttestationRegistryProtocol.verify_standing" in onb_ro

        aml_card = srv.call_tool("get_role_handbook", {"session_id": sid_aml})["data"]["card"]
        aml_ro = {f"{x['service']}.{x['operation']}" for x in aml_card["payload"]["shortcuts"]["readonly_ops"]}
        assert "AttestationRegistryProtocol.verify_standing" not in aml_ro
        assert "JudicialOrderVerifyApi.verify_enforcement_order" not in aml_ro

        jud_ro_res = srv.call_tool(
            "call_readonly_service",
            {
                "session_id": sid_jud,
                "service": "JudicialOrderVerifyApi",
                "operation": "verify_enforcement_order",
                "params": {
                    "enforcement_doc_no": "(2026)京0105执1234号",
                    "issuing_authority": "北京市朝阳区人民法院",
                },
            },
        )
        assert jud_ro_res["ok"]
        ret_lbls = jud_ro_res["data"]["card"]["payload"]["return_field_labels"]
        for k in ("order_no", "issuing_authority", "is_authentic", "authorized_amount", "verify_digest"):
            assert k in ret_lbls and any("\u4e00" <= ch <= "\u9fff" for ch in ret_lbls[k])

        close_form = srv.call_tool(
            "dry_run_action",
            {"session_id": sid_onb, "action": "ClearingOperationsService.close_corporate_account", "form_only": True},
        )
        assert close_form["ok"] and close_form["data"]["card"]["payload"]["requires_confirm"] is True

        debit_form = srv.call_tool(
            "dry_run_action",
            {"session_id": sid_jud, "action": "ClearingOperationsService.execute_judicial_debit", "form_only": True},
        )
        assert debit_form["ok"] and debit_form["data"]["card"]["payload"]["requires_confirm"] is True
    finally:
        srv.session_manager.close_all()


def test_toctou_diff_hash_safety_and_remaining_edge_coverage(tmp_path: Path) -> None:
    """验证 dry_run -> sleep -> commit 零时间戳漂移（TOCTOU）及驳回/作废/废止/全景看板全边覆盖。"""
    db_file = tmp_path / "toctou.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        onboarding = rt.osdk(_actor("AccountOnboardingRole", "human:onboarding_zhou"))
        operator = rt.osdk(_actor("ClearingEscrowOperatorRole", "human:operator_chen"))
        reviewer = rt.osdk(_actor("ClearingReviewReversalRole", "human:reviewer_wang"))
        aml = rt.osdk(_actor("AmlComplianceRole", "human:aml_lin"))

        pol_id = aml.services.invoke(
            dom.ClearingOperationsService,
            "create_risk_policy",
            policy_name="TOCTOU回归政策",
            aml_large_threshold=Decimal("500000.00"),
        ).return_value["policy_id"]
        dry_act = aml.actions.dry_run("ClearingOperationsService.activate_risk_policy", policy_id=pol_id)
        time.sleep(0.02)
        act_res = aml.actions.invoke(
            "ClearingOperationsService.activate_risk_policy",
            expected_diff_hash=dry_act.diff_hash,
            policy_id=pol_id,
        )
        assert act_res.status == "COMMITTED"

        # 公开门户查询限额公示 + 废止政策
        gw = build_gateway(rt)
        pub_lim = gw.invoke_service(dom.PublicClearingPortal, "query_published_clearing_limits").result
        assert pub_lim["反洗钱大额复核阈值（元）"] == "500000.00"
        aml.services.invoke(dom.ClearingOperationsService, "retire_risk_policy", policy_id=pol_id)
        assert aml.objects(dom.ClearingRiskPolicy).get(pol_id).status == "RETIRED"

        # 托管放款驳回 + 作废边 + 账户全景只读看板
        acc_a = onboarding.services.invoke(
            dom.ClearingOperationsService,
            "open_corporate_account",
            org_id="huadong_mfg",
            uscc=SEED_USCC_HUADONG,
            org_name="华东智能制造股份有限公司",
            account_type="BASIC",
            opening_balance=Decimal("1000000.00"),
            standing_verified=True,
            standing_status="good_standing",
            standing_verify_digest=dom.compute_standing_verify_digest(SEED_USCC_HUADONG),
        ).return_value["account_id"]
        acc_b = onboarding.services.invoke(
            dom.ClearingOperationsService,
            "open_corporate_account",
            org_id="jiangnan_equip",
            uscc=SEED_USCC_JIANGNAN,
            org_name="江南精密装备有限公司",
            account_type="BASIC",
            opening_balance=Decimal("0.00"),
            standing_verified=True,
            standing_status="good_standing",
            standing_verify_digest=dom.compute_standing_verify_digest(SEED_USCC_JIANGNAN),
        ).return_value["account_id"]

        esc = operator.services.invoke(
            dom.ClearingOperationsService,
            "lock_corporate_escrow",
            payer_account_id=acc_a,
            payee_account_id=acc_b,
            commitment_ref="DEAL-EDGE-01",
            deposit_receipt_no="BZ-EDGE-01",
            amount=Decimal("600000.00"),
        ).return_value["escrow_ref"]

        rel_rej = operator.services.invoke(
            dom.ClearingOperationsService,
            "submit_escrow_release",
            escrow_ref=esc,
            claim_amount=Decimal("200000.00"),
            delivery_proof_ref="POD-EDGE-REJ",
        ).return_value["release_id"]
        reviewer.services.invoke(
            dom.ClearingOperationsService,
            "reject_escrow_release",
            release_id=rel_rej,
            reason="交割验收单缺少买方公章",
        )
        assert reviewer.objects(dom.EscrowReleaseInstruction).get(rel_rej).status == "REJECTED"

        rel_can = operator.services.invoke(
            dom.ClearingOperationsService,
            "submit_escrow_release",
            escrow_ref=esc,
            claim_amount=Decimal("200000.00"),
            delivery_proof_ref="POD-EDGE-CAN",
        ).return_value["release_id"]
        operator.services.invoke(
            dom.ClearingOperationsService,
            "cancel_escrow_release",
            release_id=rel_can,
            reason="企业主动撤回重报",
        )
        assert operator.objects(dom.EscrowReleaseInstruction).get(rel_can).status == "CANCELLED"

        overview = reviewer.services.invoke(
            dom.ClearingOperationsService, "inspect_account_overview", account_id=acc_a
        )
        assert overview["可用资金余额（元）"] == "400000.00"
        assert overview["担保托管冻结余额（元）"] == "600000.00"
        assert overview["账户资金合计（元）"] == "1000000.00"
        assert overview["活跃未结托管单数"] == 1
    finally:
        rt.close()
