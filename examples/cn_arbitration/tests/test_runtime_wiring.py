"""中国商事仲裁与托管争议裁决运行态接线、Post-Commit 回执中继、双世界对账、零信任联邦互操作与 M0 卡片防回归测试。"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from examples.cn_arbitration.domain import cn_arbitration_domain as dom
from examples.cn_arbitration.runtime import (
    build_gateway,
    build_reconciliation_probe,
    build_runtime,
)
from openontology import Actor
from openontology.errors import GovernanceViolationError, PermissionDeniedError
from openontology.federation import (
    PROTO_ATTESTATION_V1,
    PROTO_CLEARING_V1,
    CashPosition,
    FederationTrustPolicy,
    InProcessFederationBus,
    NodePhysicsSnapshot,
    check_federation_physics,
)
from openontology.mcp.m0_tools import create_m0_mcp_server
from openontology.protocols import (
    AttestationRegistryProtocol,
    AttestationStandingDTO,
    ClearingHouseProtocol,
)
from openontology.runtime import OntologyRuntime
from openontology.runtime.falsifier import DifferentialFalsifier
from openontology_stdlib.l1.clearing_bank import ClearingAccount, clearing_bank
from openontology_stdlib.l1.regulatory_audit import regulatory_audit

COMMISSION_RLS = {"commission_org": dom.DEFAULT_COMMISSION_ORG}
RUNTIME_FILE = Path(__file__).resolve().parents[1] / "runtime" / "cn_arbitration_runtime.py"

_ASCII_LETTER_RE = re.compile(r"[A-Za-z]")


def _actor(role: str, actor_id: str | None = None) -> Actor:
    return Actor(actor_id=actor_id or f"test:{role}", role=role, rls_tags=COMMISSION_RLS)


def test_runtime_wiring_full_arbitration_recusal_replacement_outbox_and_reconciliation(tmp_path: Path) -> None:
    """完整端到端实测：立案主体核验 -> 3人合议庭实名回避与替补 -> 裁决签发 -> ClearingHouseProtocol 外发 -> 双世界对账 CORROBORATED -> 公开门户零隐私泄露。"""
    db_file = tmp_path / "brain.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        # 1) 验证预置 5 个内部治理岗位与 6 名独立中文实名仲裁员（零英文显示名泄露）
        expected_actors = (
            "human:intake_song",
            "human:secretariat_chen",
            "human:issuance_lu",
            "human:execution_tang",
            "human:supervision_fang",
            "organ:arb_zhou",
            "organ:arb_shen",
            "organ:arb_lin",
            "organ:arb_xu",
            "organ:arb_he",
            "organ:arb_gu",
        )
        for aid in expected_actors:
            rec = rt.actors.get(aid)
            assert rec is not None, f"Missing default actor: {aid}"
            assert not _ASCII_LETTER_RE.search(rec.display_name), f"English leaked into display_name: {rec.display_name}"
            assert rec.rls_tags.get("commission_org") == dom.DEFAULT_COMMISSION_ORG

        intake = rt.osdk(_actor("IntakeRole", "human:intake_song"))
        sec = rt.osdk(_actor("SecretariatRole", "human:secretariat_chen"))
        issuance = rt.osdk(_actor("TribunalIssuanceRole", "human:issuance_lu"))
        execution = rt.osdk(_actor("ExecutionRole", "human:execution_tang"))
        sup = rt.osdk(_actor("SupervisionRole", "human:supervision_fang"))
        arb_zhou = rt.osdk(Actor(actor_id="organ:arb_zhou", role="ArbitratorTerminal", rls_tags=COMMISSION_RLS))
        arb_shen = rt.osdk(Actor(actor_id="organ:arb_shen", role="ArbitratorTerminal", rls_tags=COMMISSION_RLS))
        arb_lin = rt.osdk(Actor(actor_id="organ:arb_lin", role="ArbitratorTerminal", rls_tags=COMMISSION_RLS))
        arb_xu = rt.osdk(Actor(actor_id="organ:arb_xu", role="ArbitratorTerminal", rls_tags=COMMISSION_RLS))

        # 2) 立案前通过 AttestationRegistryProtocol.verify_standing 核验申请人、被申请人及异常吊销主体
        st_claimant = intake.call_readonly_service(AttestationRegistryProtocol, "verify_standing", subject_ref="91310115MA1H7X8K2W")
        st_respondent = intake.call_readonly_service(AttestationRegistryProtocol, "verify_standing", subject_ref="91320594MA1W3R6T95")
        st_revoked = intake.call_readonly_service(AttestationRegistryProtocol, "verify_standing", subject_ref="91330106MA2C9K4E78")
        assert isinstance(st_claimant, AttestationStandingDTO) and st_claimant.active is True
        assert isinstance(st_respondent, AttestationStandingDTO) and st_respondent.active is True
        assert isinstance(st_revoked, AttestationStandingDTO) and st_revoked.active is False

        # 3) 规则生效 -> 争议立案（600万超阈值强制普通3人合议庭）-> 缴费受理 -> 启动组庭
        pol_id = intake.services.invoke(
            dom.ArbitrationService,
            "create_rule_policy",
            name="2026年商事托管争议仲裁规则",
            ordinary_threshold=Decimal("5000000.00"),
            ordinary_panel_size=3,
        ).return_value["policy_id"]
        intake.services.invoke(dom.ArbitrationService, "publish_rule_policy", policy_id=pol_id)

        secret_phone = "隐私电话-13688887777"
        secret_idcard = "隐私证号-310101197801019999"
        secret_dissent = "秘密评议少数意见-许景行保留不同意见"
        secret_summary = "秘密合议纪要-合议庭内部二比一评议笔录"

        case_id = intake.services.invoke(
            dom.ArbitrationService,
            "file_arbitration_case",
            policy_id=pol_id,
            escrow_ref="ESC-RT-2026-01",
            commitment_ref="CMT-RT-2026-01",
            arbitration_clause_ref="HT-RT-2026-14",
            claimant_org="华辰供应链管理有限公司",
            claimant_uscc="91310115MA1H7X8K2W",
            respondent_org="鑫远仓储物流有限公司",
            respondent_uscc="91320594MA1W3R6T95",
            payer_org="鑫远仓储物流有限公司",
            payee_org="华辰供应链管理有限公司",
            disputed_escrow_amount=Decimal("6000000.00"),
            claimant_contact_secret=secret_phone,
            respondent_contact_secret=secret_idcard,
        ).return_value["case_id"]
        intake.services.invoke(
            dom.ArbitrationService,
            "verify_parties_standing",
            case_id=case_id,
            claimant_active=st_claimant.active,
            respondent_active=st_respondent.active,
        )
        intake.services.invoke(
            dom.ArbitrationService,
            "confirm_fee_and_accept_case",
            case_id=case_id,
            fee_paid=Decimal("60000.00"),
            fee_receipt_no="FEE-RT-01",
        )
        sec.services.invoke(dom.ArbitrationService, "begin_tribunal_formation", case_id=case_id)

        # 4) 3人合议庭实名组庭 + 跨人回避隔离 + 第3人命中利害回避（Post-Commit中继自动退席）+ 第4人替补清白核销
        s1 = sec.services.invoke(
            dom.ArbitrationService,
            "designate_arbitrator",
            case_id=case_id,
            seat_role="PRESIDING",
            arbitrator_name="周明远",
            arbitrator_actor_id="organ:arb_zhou",
        ).return_value["seat_id"]
        s2 = sec.services.invoke(
            dom.ArbitrationService,
            "designate_arbitrator",
            case_id=case_id,
            seat_role="CO_ARBITRATOR",
            arbitrator_name="沈知微",
            arbitrator_actor_id="organ:arb_shen",
        ).return_value["seat_id"]
        s3 = sec.services.invoke(
            dom.ArbitrationService,
            "designate_arbitrator",
            case_id=case_id,
            seat_role="CO_ARBITRATOR",
            arbitrator_name="林致远",
            arbitrator_actor_id="organ:arb_lin",
        ).return_value["seat_id"]

        rec1 = sec.services.invoke(dom.ArbitrationService, "dispatch_recusal_declaration", seat_id=s1, arbitrator_actor_id="organ:arb_zhou").return_value["item_id"]
        rec2 = sec.services.invoke(dom.ArbitrationService, "dispatch_recusal_declaration", seat_id=s2, arbitrator_actor_id="organ:arb_shen").return_value["item_id"]
        rec3 = sec.services.invoke(dom.ArbitrationService, "dispatch_recusal_declaration", seat_id=s3, arbitrator_actor_id="organ:arb_lin").return_value["item_id"]

        # 沈知微严禁代签周明远的实名回避待办
        with pytest.raises(PermissionDeniedError):
            arb_shen.work_items.start(rec1)

        # 周明远、沈知微清白签报 -> Post-Commit 回执中继自动置席位 ACTIVE！
        for sdk_a, rid in ((arb_zhou, rec1), (arb_shen, rec2)):
            sdk_a.work_items.start(rid)
            sdk_a.work_items.complete(
                rid,
                resolution="自查无利害关系",
                result_payload={"declared_clear": True, "conflict_hit": False, "declaration_note": "自查清白"},
            )
        assert sup.objects(dom.TribunalSeat).get(s1).status == "ACTIVE"
        assert sup.objects(dom.TribunalSeat).get(s2).status == "ACTIVE"

        # 林致远如实申报利害关系命中 -> Post-Commit 回执中继自动置席位 RECUSED！
        arb_lin.work_items.start(rec3)
        arb_lin.work_items.complete(
            rec3,
            resolution="曾在被申请人关联企业任职需回避",
            result_payload={"declared_clear": False, "conflict_hit": True, "declaration_note": "命中法定回避情形"},
        )
        assert sup.objects(dom.TribunalSeat).get(s3).status == "RECUSED"

        # 替补改派许景行并完成实名回避清白核销
        s4 = sec.services.invoke(
            dom.ArbitrationService,
            "replace_arbitrator",
            seat_id=s3,
            new_arbitrator_name="许景行",
            arbitrator_actor_id="organ:arb_xu",
            reason="林致远利害回避退席，替补改派许景行",
        ).return_value["替补席位编号"]
        rec4 = sec.services.invoke(dom.ArbitrationService, "dispatch_recusal_declaration", seat_id=s4, arbitrator_actor_id="organ:arb_xu").return_value["item_id"]
        arb_xu.work_items.start(rec4)
        arb_xu.work_items.complete(
            rec4,
            resolution="自查清白",
            result_payload={"declared_clear": True, "conflict_hit": False, "declaration_note": "自查清白"},
        )
        assert sup.objects(dom.TribunalSeat).get(s4).status == "ACTIVE"

        # 5) 证据封存 -> 开庭 -> 3人合议表决（2:1，Post-Commit 中继自动核销表决）-> 拟稿 -> 独立签发终局裁决书
        sec.services.invoke(
            dom.ArbitrationService,
            "seal_evidence",
            case_id=case_id,
            evidence_kind="DELIVERY_PROOF",
            submitted_by_org="华辰供应链管理有限公司",
            document_ref="YD-RT-2026-01",
            content_digest="SHA256-YD-RT-01",
        )
        sec.services.invoke(dom.ArbitrationService, "open_hearing", case_id=case_id)
        delib_wis = sec.services.invoke(
            dom.ArbitrationService,
            "dispatch_deliberation_vote",
            case_id=case_id,
            proposed_award_to_payee=Decimal("3800000.00"),
            proposed_refund_to_payer=Decimal("2200000.00"),
        ).return_value["已派发合议签认工单"]
        assert len(delib_wis) == 3

        actor_to_sdk = {
            "organ:arb_zhou": arb_zhou,
            "organ:arb_shen": arb_shen,
            "organ:arb_xu": arb_xu,
        }
        for wi_id in delib_wis:
            wi_obj = sec.objects(dom.ArbDeliberationWorkItem).get(wi_id)
            is_dissent = wi_obj.assignee_actor_id == "organ:arb_xu"
            a_sdk = actor_to_sdk[wi_obj.assignee_actor_id]
            a_sdk.work_items.start(wi_id)
            a_sdk.work_items.complete(
                wi_id,
                resolution="已完成实名表决签认",
                result_payload={
                    "support_majority": not is_dissent,
                    "award_to_payee": "3800000.00" if not is_dissent else "3000000.00",
                    "refund_to_payer": "2200000.00" if not is_dissent else "3000000.00",
                    "deliberation_secret_notes": secret_dissent if is_dissent else "同意多数意见",
                },
            )
        assert len(sec.objects(dom.DeliberationVote).where(case_id=case_id, status="RECORDED").all()) == 3

        award_ref = sec.services.invoke(
            dom.ArbitrationService,
            "draft_final_award",
            case_id=case_id,
            award_to_payee=Decimal("3800000.00"),
            refund_to_payer=Decimal("2200000.00"),
            deliberation_secret_summary=secret_summary,
        ).return_value["award_ref"]
        issued = issuance.services.invoke(dom.ArbitrationService, "issue_final_award", award_ref=award_ref).return_value
        assert issued["裁决效力状态"] == "一裁终局已生效"
        assert issuance.objects(dom.ArbitrationAward).get(award_ref).status == "EFFECTIVE"

        # 6) 向 ClearingHouseProtocol 事务发件箱异步外发强制划扣（380万）与原路退款（220万）
        pushed = execution.services.invoke(dom.ArbitrationService, "push_execution_instruction", award_ref=award_ref).return_value
        rel_inst_id, ref_inst_id = pushed["执行指令列表"]

        # 独立回读 adapters.sqlite3 验证清算行防伪回执已落盘并由二道防线监督岗完成三方对账
        store = getattr(rt, "_external_store")
        rel_rcpt = store.get_execution_receipt("ESC-RT-2026-01", "RELEASE")
        ref_rcpt = store.get_execution_receipt("ESC-RT-2026-01", "REFUND")
        assert rel_rcpt is not None and Decimal(rel_rcpt["amount"]) == Decimal("3800000.00")
        assert ref_rcpt is not None and Decimal(ref_rcpt["amount"]) == Decimal("2200000.00")

        sup.services.invoke(
            dom.ArbitrationService,
            "reconcile_execution_receipt",
            instruction_id=rel_inst_id,
            clearing_receipt_ref=rel_rcpt["clearing_receipt_ref"],
            receipt_digest=rel_rcpt["receipt_digest"],
            verified_amount=Decimal(rel_rcpt["amount"]),
        )
        sup.services.invoke(
            dom.ArbitrationService,
            "reconcile_execution_receipt",
            instruction_id=ref_inst_id,
            clearing_receipt_ref=ref_rcpt["clearing_receipt_ref"],
            receipt_digest=ref_rcpt["receipt_digest"],
            verified_amount=Decimal(ref_rcpt["amount"]),
        )
        closed = execution.services.invoke(dom.ArbitrationService, "close_arbitration_case", case_id=case_id).return_value
        assert closed["status"] == "CLOSED"

        # 7) 公开门户核验裁决书（经 RuntimeGateway）且零隐私与评议秘密泄露
        gw = build_gateway(rt)
        pub_list = gw.invoke_service(dom.ArbitrationPublicPortal, "list_public_awards").result
        assert len(pub_list) == 1
        cert = gw.invoke_service(dom.ArbitrationPublicPortal, "verify_award_certificate", award_ref=award_ref).result
        assert cert.verified is True
        assert cert.award_ref == award_ref
        assert cert.escrow_ref == "ESC-RT-2026-01"
        assert cert.commitment_ref == "CMT-RT-2026-01"
        assert cert.award_to_payee == Decimal("3800000.00")
        assert cert.refund_to_payer == Decimal("2200000.00")
        assert cert.award_status == "已执行结案"
        assert cert.seal_digest == issued["seal_digest"]
        dumped = json.dumps(cert.model_dump(mode="json"), ensure_ascii=False)
        for hidden in (secret_phone, secret_idcard, secret_dissent, secret_summary, "许景行", "周明远"):
            assert hidden not in dumped

        # 8) 波普尔双世界同态对账 CORROBORATED
        assert store.aggregate_snapshot() == {
            "dispatched_release_count": 1,
            "dispatched_release_total": "3800000.00",
            "dispatched_refund_count": 1,
            "dispatched_refund_total": "2200000.00",
            "total_enforced_amount": "6000000.00",
            "enforced_escrow_count": 1,
        }
        rep = DifferentialFalsifier().evaluate(
            rt,
            probe=build_reconciliation_probe(rt),
            run_bfs_exploration=False,
            run_adversarial=True,
        )
        assert rep.verdict == "CORROBORATED", f"Falsified: {rep.counterexamples}"
        assert not rep.coverage.outbox_failures
        assert rep.adversarial_escapes == 0
        assert rep.dirty_external_writes == 0
        assert not rep.coverage.homomorphism_mismatches
    finally:
        rt.close()

    # 9) 持久化 db_path 的 verify_wiring 与 verify_differential_falsification(require_probe=True) 独立子进程验真
    proc = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            (
                "import json, sys; "
                "from openontology.mcp.fde_tools import verify_wiring, verify_differential_falsification; "
                "w = verify_wiring(sys.argv[1]); "
                "f = verify_differential_falsification(runtime_module=sys.argv[1], db_path=sys.argv[2], "
                "require_probe=True, run_bfs_exploration=False, run_adversarial=True); "
                "print(json.dumps({'wiring': w, 'falsify': f}, ensure_ascii=False))"
            ),
            str(RUNTIME_FILE),
            str(db_file),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["wiring"]["ok"] is True
    assert out["wiring"]["m0_persistence_compatible"] is True
    assert out["falsify"]["verdict"] == "CORROBORATED", f"Persisted X-ray failed: {out['falsify']['counterexamples']}"
    assert out["falsify"]["adversarial_escapes"] == 0
    assert out["falsify"]["dirty_external_writes"] == 0
    assert out["falsify"]["coverage"]["outbox_failure_count"] == 0
    assert out["falsify"]["coverage"]["homomorphism_mismatch_count"] == 0


def test_zero_trust_federation_interop_with_aic_and_clearing_bank(tmp_path: Path) -> None:
    """标准水平协议零信任联邦互操作测试：InProcessFederationBus + FederationNode 联动工商核验节点、清算银行托管节点与仲裁公开核验门户。"""
    bus = InProcessFederationBus(start_time=datetime(2026, 6, 1, 9, 0, tzinfo=timezone.utc))

    aic_rt = OntologyRuntime(regulatory_audit, db_url="sqlite:///:memory:")
    aic_rt.bind_human_role(regulatory_audit.roles["ComplianceAuditor"].cls)
    bank_rt = OntologyRuntime(clearing_bank, db_url="sqlite:///:memory:")
    bank_rt.bind_human_role(clearing_bank.roles["ClearingOfficer"].cls)
    arb_rt = build_runtime(db_url=f"sqlite:///{tmp_path / 'arb_fed.sqlite3'}", adapter_state_dir=tmp_path)

    try:
        # 1) 初始化工商主体登记与清算银行账户（买方 1000 万、卖方 200 万）
        aic_admin = aic_rt.osdk(Actor(actor_id="sys:aic", role="admin"))
        aic_admin.actions.invoke("RegulatoryAuditService.register_standing", subject_ref="91110108MA01G8B45L", entity_name="江苏恒泰仓储有限公司", issuer_org="cn_aic_registry")
        aic_admin.actions.invoke("RegulatoryAuditService.register_standing", subject_ref="91440300MA5F2N9C18", entity_name="山东鲁源贸易有限公司", issuer_org="cn_aic_registry")

        bank_admin = bank_rt.osdk(Actor(actor_id="sys:bank", role="admin"))
        bank_admin.actions.invoke("ClearingBankAdminService.open_member_account", org_id="buyer_luyuan", currency="CNY", opening_balance=Decimal("10000000.00"))
        bank_admin.actions.invoke("ClearingBankAdminService.open_member_account", org_id="seller_hengtai", currency="CNY", opening_balance=Decimal("2000000.00"))

        def _snap_bank() -> NodePhysicsSnapshot:
            accts = bank_admin.objects(ClearingAccount).all()
            return NodePhysicsSnapshot(
                org_id="cn_clearing_bank",
                cash_positions=tuple(
                    CashPosition(org_id=a.org_id, currency=a.currency, balance=a.available_balance + a.escrow_locked_balance)
                    for a in accts
                ),
            )

        initial_physics = [_snap_bank()]

        # 2) 注册三方零信任联邦节点（强制 HMAC-SHA256 签名认证）
        bus.register_node(
            "cn_aic_registry",
            aic_rt,
            trust_policy=FederationTrustPolicy(
                org_actor_map={"cn_arbitration": Actor(actor_id="fed:cn_arbitration", role="public")},
                shared_secrets={"cn_arbitration": "sec_arb_to_aic_2026"},
                require_signature=True,
            ),
            protocols=(PROTO_ATTESTATION_V1,),
        )
        bus.register_node(
            "cn_clearing_bank",
            bank_rt,
            trust_policy=FederationTrustPolicy(
                org_actor_map={
                    "buyer_luyuan": Actor(actor_id="fed:buyer_luyuan", role="public"),
                    "cn_arbitration": Actor(actor_id="fed:cn_arbitration", role="public"),
                },
                shared_secrets={
                    "buyer_luyuan": "sec_buyer_to_bank_2026",
                    "cn_arbitration": "sec_arb_to_bank_2026",
                },
                require_signature=True,
            ),
            protocols=(PROTO_CLEARING_V1,),
        )
        bus.register_node(
            "cn_arbitration",
            arb_rt,
            trust_policy=FederationTrustPolicy(
                org_actor_map={
                    "cn_clearing_bank": Actor(actor_id="fed:cn_clearing_bank", role="__public__"),
                    "buyer_luyuan": Actor(actor_id="fed:buyer_luyuan", role="__public__"),
                },
                shared_secrets={
                    "cn_clearing_bank": "sec_bank_to_arb_2026",
                    "buyer_luyuan": "sec_buyer_to_arb_2026",
                },
                require_signature=True,
            ),
        )

        # 3) 零 PIM 改动：将仲裁机构的标准水平协议热切换至真实联邦节点！
        arb_rt.bind(
            AttestationRegistryProtocol,
            bus.make_service_adapter(
                caller_org="cn_arbitration",
                target_org="cn_aic_registry",
                target_service="StdAttestationRegistryService",
                operations=("verify_standing",),
                protocol_id=PROTO_ATTESTATION_V1.protocol_id,
            ),
        )
        arb_rt.bind(
            ClearingHouseProtocol,
            bus.make_service_adapter(
                caller_org="cn_arbitration",
                target_org="cn_clearing_bank",
                target_service="StdClearingHouseService",
                operations=("lock_escrow", "release_escrow", "refund_escrow", "transfer_direct", "get_balance"),
                protocol_id=PROTO_CLEARING_V1.protocol_id,
            ),
        )

        # 4) 买方在清算银行锁定 480 万担保托管单 ESC-FED-2026-01
        lock_res = bus.invoke_service(
            caller_org="buyer_luyuan",
            target_org="cn_clearing_bank",
            service_name="StdClearingHouseService",
            operation="lock_escrow",
            payload={
                "escrow_ref": "ESC-FED-2026-01",
                "commitment_ref": "CMT-FED-2026-01",
                "payer_org": "buyer_luyuan",
                "payee_org": "seller_hengtai",
                "amount": Decimal("4800000.00"),
                "currency": "CNY",
            },
            protocol_id=PROTO_CLEARING_V1.protocol_id,
        )
        assert lock_res.status == "OK" and lock_res.result["status"] == "locked"

        # 5) 仲裁机构跨联邦核验工商主体存续 -> 独任审理 -> 签发终局裁决书（判付卖方 316 万，退回买方 164 万）-> 跨联邦强制清算！
        intake = arb_rt.osdk(_actor("IntakeRole", "human:intake_song"))
        sec = arb_rt.osdk(_actor("SecretariatRole", "human:secretariat_chen"))
        issuance = arb_rt.osdk(_actor("TribunalIssuanceRole", "human:issuance_lu"))
        execution = arb_rt.osdk(_actor("ExecutionRole", "human:execution_tang"))
        arb_zhou = arb_rt.osdk(Actor(actor_id="organ:arb_zhou", role="ArbitratorTerminal", rls_tags=COMMISSION_RLS))

        s_c = intake.call_readonly_service(AttestationRegistryProtocol, "verify_standing", subject_ref="91110108MA01G8B45L")
        s_r = intake.call_readonly_service(AttestationRegistryProtocol, "verify_standing", subject_ref="91440300MA5F2N9C18")
        assert s_c.active is True and s_r.active is True

        pol_id = intake.services.invoke(dom.ArbitrationService, "create_rule_policy").return_value["policy_id"]
        intake.services.invoke(dom.ArbitrationService, "publish_rule_policy", policy_id=pol_id)
        case_id = intake.services.invoke(
            dom.ArbitrationService,
            "file_arbitration_case",
            policy_id=pol_id,
            escrow_ref="ESC-FED-2026-01",
            commitment_ref="CMT-FED-2026-01",
            arbitration_clause_ref="HT-FED-2026-01",
            claimant_org="江苏恒泰仓储有限公司",
            claimant_uscc="91110108MA01G8B45L",
            respondent_org="山东鲁源贸易有限公司",
            respondent_uscc="91440300MA5F2N9C18",
            payer_org="buyer_luyuan",
            payee_org="seller_hengtai",
            disputed_escrow_amount=Decimal("4800000.00"),
            requested_procedure="简易程序（独任1人）",
            claimant_contact_secret="联邦脱敏手机号-13500001111",
        ).return_value["case_id"]
        intake.services.invoke(dom.ArbitrationService, "verify_parties_standing", case_id=case_id, claimant_active=True, respondent_active=True)
        intake.services.invoke(dom.ArbitrationService, "confirm_fee_and_accept_case", case_id=case_id, fee_paid=Decimal("48000.00"), fee_receipt_no="FEE-FED-01")
        sec.services.invoke(dom.ArbitrationService, "begin_tribunal_formation", case_id=case_id)
        seat = sec.services.invoke(
            dom.ArbitrationService,
            "designate_arbitrator",
            case_id=case_id,
            seat_role="SOLE",
            arbitrator_name="周明远",
            arbitrator_actor_id="organ:arb_zhou",
        ).return_value["seat_id"]
        rec_id = sec.services.invoke(dom.ArbitrationService, "dispatch_recusal_declaration", seat_id=seat, arbitrator_actor_id="organ:arb_zhou").return_value["item_id"]
        arb_zhou.work_items.start(rec_id)
        arb_zhou.work_items.complete(rec_id, resolution="无利害关系", result_payload={"declared_clear": True, "conflict_hit": False})
        sec.services.invoke(dom.ArbitrationService, "open_hearing", case_id=case_id)
        delib_id = sec.services.invoke(
            dom.ArbitrationService,
            "dispatch_deliberation_vote",
            case_id=case_id,
            proposed_award_to_payee=Decimal("3160000.00"),
            proposed_refund_to_payer=Decimal("1640000.00"),
        ).return_value["已派发合议签认工单"][0]
        arb_zhou.work_items.start(delib_id)
        arb_zhou.work_items.complete(
            delib_id,
            resolution="实名签认",
            result_payload={
                "support_majority": True,
                "award_to_payee": "3160000.00",
                "refund_to_payer": "1640000.00",
                "deliberation_secret_notes": "联邦绝密独任评议细节",
            },
        )
        award_ref = sec.services.invoke(
            dom.ArbitrationService,
            "draft_final_award",
            case_id=case_id,
            award_to_payee=Decimal("3160000.00"),
            refund_to_payer=Decimal("1640000.00"),
            deliberation_secret_summary="联邦绝密合议纪要",
        ).return_value["award_ref"]
        issued = issuance.services.invoke(dom.ArbitrationService, "issue_final_award", award_ref=award_ref).return_value

        # 触发同事务发件箱异步外发至联邦清算银行 cn_clearing_bank！
        execution.services.invoke(dom.ArbitrationService, "push_execution_instruction", award_ref=award_ref)

        # 验证清算银行真账原子完成划扣与退款，且 L0 现金物理守恒 100% 成立！
        seller_bal = bus.invoke_service(
            caller_org="cn_arbitration",
            target_org="cn_clearing_bank",
            service_name="StdClearingHouseService",
            operation="get_balance",
            payload={"org_id": "seller_hengtai", "currency": "CNY"},
            protocol_id=PROTO_CLEARING_V1.protocol_id,
        ).result
        buyer_bal = bus.invoke_service(
            caller_org="cn_arbitration",
            target_org="cn_clearing_bank",
            service_name="StdClearingHouseService",
            operation="get_balance",
            payload={"org_id": "buyer_luyuan", "currency": "CNY"},
            protocol_id=PROTO_CLEARING_V1.protocol_id,
        ).result
        assert Decimal(str(seller_bal)) == Decimal("5160000.00")
        assert Decimal(str(buyer_bal)) == Decimal("6840000.00")
        phys_report = check_federation_physics(initial_physics, [_snap_bank()])
        assert phys_report.ok, f"L0 cash conservation broken: {phys_report.violations}"

        # 6) 外部清算银行通过零信任联邦调用 ArbitrationPublicPortal 核验生效裁决书并断言零隐私泄露
        verify_res = bus.invoke_service(
            caller_org="cn_clearing_bank",
            target_org="cn_arbitration",
            service_name="ArbitrationPublicPortal",
            operation="verify_award_certificate",
            payload={"award_ref": award_ref},
        )
        assert verify_res.status == "OK"
        cert_dict = verify_res.result.model_dump(mode="json") if hasattr(verify_res.result, "model_dump") else dict(verify_res.result)
        assert cert_dict["verified"] is True
        assert cert_dict["escrow_ref"] == "ESC-FED-2026-01"
        assert Decimal(str(cert_dict["award_to_payee"])) == Decimal("3160000.00")
        assert Decimal(str(cert_dict["refund_to_payer"])) == Decimal("1640000.00")
        assert cert_dict["seal_digest"] == issued["seal_digest"]
        raw_cert_str = json.dumps(cert_dict, ensure_ascii=False)
        assert "联邦绝密" not in raw_cert_str and "13500001111" not in raw_cert_str

        # 7) 零信任联邦安全越权拦截验证：未授权机构、篡改签名、访问私有内部服务全部拦截
        with pytest.raises(GovernanceViolationError) as exc_untrusted:
            bus.invoke_service(
                caller_org="rogue_shell_org",
                target_org="cn_arbitration",
                service_name="ArbitrationPublicPortal",
                operation="list_public_awards",
                payload={},
            )
        assert exc_untrusted.value.code == "FEDERATION_UNTRUSTED_ORG"

        bus.chaos.tamper_next_signature = True
        with pytest.raises(GovernanceViolationError) as exc_sig:
            bus.invoke_service(
                caller_org="cn_clearing_bank",
                target_org="cn_arbitration",
                service_name="ArbitrationPublicPortal",
                operation="list_public_awards",
                payload={},
            )
        assert exc_sig.value.code == "FEDERATION_INVALID_SIGNATURE"

        with pytest.raises(GovernanceViolationError) as exc_priv:
            bus.invoke_service(
                caller_org="cn_clearing_bank",
                target_org="cn_arbitration",
                service_name="ArbitrationService",
                operation="issue_final_award",
                payload={"award_ref": award_ref},
            )
        assert exc_priv.value.code == "PUBLIC_BOUNDARY_REQUIRED"
    finally:
        arb_rt.close()
        bank_rt.close()
        aic_rt.close()


def test_m0_card_sensory_ratchets_and_confirm_gates(tmp_path: Path) -> None:
    """M0 工作台感官防回归：中文短标题无本体黑话、只读协议按岗位精准收敛、高风险动作二次确认门禁与待办标签汉化。"""
    db_file = tmp_path / "m0_arb_ratchet.sqlite3"
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "sessions.json")

    def _open(role: str, actor_id: str, *, surface: str = "role") -> str:
        res = srv.call_tool(
            "open_session",
            {
                "runtime_module": str(RUNTIME_FILE),
                "mode": "live",
                "db_path": str(db_file),
                "surface": surface,
                "role": role,
                "actor_id": actor_id,
                "emit_cards": True,
            },
        )
        assert res["ok"], f"open_session failed for {role}/{actor_id}: {res}"
        return res["data"]["session_id"]

    try:
        sid_intake = _open("IntakeRole", "human:intake_song")
        sid_issuance = _open("TribunalIssuanceRole", "human:issuance_lu")
        sid_exec = _open("ExecutionRole", "human:execution_tang")
        sid_sup = _open("SupervisionRole", "human:supervision_fang")

        # 1) 标题简洁纯中文（<=20字、不含「本体」），外部只读协议按岗位最小权限收敛
        intake_card = srv.call_tool("get_role_handbook", {"session_id": sid_intake})["data"]["card"]
        onto_lbl = intake_card["payload"]["ontology_label"]
        assert "本体" not in onto_lbl and len(onto_lbl) <= 20
        intake_ro = {f"{x['service']}.{x['operation']}" for x in intake_card["payload"]["shortcuts"]["readonly_ops"]}
        assert "AttestationRegistryProtocol.verify_standing" in intake_ro
        assert "ClearingHouseProtocol.get_balance" not in intake_ro

        exec_card = srv.call_tool("get_role_handbook", {"session_id": sid_exec})["data"]["card"]
        exec_ro = {f"{x['service']}.{x['operation']}" for x in exec_card["payload"]["shortcuts"]["readonly_ops"]}
        assert "ClearingHouseProtocol.get_balance" in exec_ro
        assert "AttestationRegistryProtocol.verify_standing" not in exec_ro

        # 2) 高风险不可逆操作强制开启 requires_confirm=True
        for sid, act_name in (
            (sid_issuance, "ArbitrationService.issue_final_award"),
            (sid_exec, "ArbitrationService.push_execution_instruction"),
            (sid_exec, "ArbitrationService.close_arbitration_case"),
            (sid_sup, "ArbitrationService.disqualify_arbitrator"),
        ):
            form_res = srv.call_tool("dry_run_action", {"session_id": sid, "action": act_name, "form_only": True})
            assert form_res["ok"], f"form_only failed for {act_name}: {form_res}"
            assert form_res["data"]["card"]["payload"]["requires_confirm"] is True

        # 3) 公开门户只读返回字段标签全部汉化
        pub_res = srv.call_tool(
            "call_readonly_service",
            {
                "session_id": sid_intake,
                "service": "ArbitrationPublicPortal",
                "operation": "verify_award_certificate",
                "params": {"award_ref": "AWD-NOT-EXIST"},
            },
        )
        assert pub_res["ok"]
        ret_lbls = pub_res["data"]["card"]["payload"]["return_field_labels"]
        for en_k in ("verified", "award_ref", "escrow_ref", "award_to_payee", "refund_to_payer", "award_status", "seal_digest"):
            assert en_k in ret_lbls and any("\u4e00" <= ch <= "\u9fff" for ch in ret_lbls[en_k])

        # 4) 验证回避工单下拉选项与执行回执对账预演卡片的纯中文状态标签（无英文岗位名泄露）
        sid_sec = _open("SecretariatRole", "human:secretariat_chen")
        pol_id = srv.call_tool(
            "invoke_action",
            {"session_id": sid_intake, "action": "ArbitrationService.create_rule_policy", "params": {"name": "感官回归仲裁规则"}},
        )["data"]["result"]["return_value"]["policy_id"]
        assert srv.call_tool(
            "invoke_action",
            {"session_id": sid_intake, "action": "ArbitrationService.publish_rule_policy", "params": {"policy_id": pol_id}},
        )["ok"]
        case_id = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_intake,
                "action": "ArbitrationService.file_arbitration_case",
                "params": {
                    "policy_id": pol_id,
                    "escrow_ref": "ESC-M0-CARD-01",
                    "commitment_ref": "CMT-M0-CARD-01",
                    "arbitration_clause_ref": "HT-M0-01",
                    "claimant_org": "华辰供应链管理有限公司",
                    "claimant_uscc": "91310115MA1H7X8K2W",
                    "respondent_org": "鑫远仓储物流有限公司",
                    "respondent_uscc": "91320594MA1W3R6T95",
                    "payer_org": "鑫远仓储物流有限公司",
                    "payee_org": "华辰供应链管理有限公司",
                    "disputed_escrow_amount": "1200000.00",
                    "requested_procedure": "简易程序（独任1人）",
                },
            },
        )["data"]["result"]["return_value"]["case_id"]
        assert srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_intake,
                "action": "ArbitrationService.verify_parties_standing",
                "params": {"case_id": case_id, "claimant_active": True, "respondent_active": True},
            },
        )["ok"]
        assert srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_intake,
                "action": "ArbitrationService.confirm_fee_and_accept_case",
                "params": {"case_id": case_id, "fee_paid": "12000.00", "fee_receipt_no": "FEE-M0-01"},
            },
        )["ok"]
        assert srv.call_tool(
            "invoke_action",
            {"session_id": sid_sec, "action": "ArbitrationService.begin_tribunal_formation", "params": {"case_id": case_id}},
        )["ok"]
        seat_id = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_sec,
                "action": "ArbitrationService.designate_arbitrator",
                "params": {
                    "case_id": case_id,
                    "seat_role": "SOLE",
                    "arbitrator_name": "周明远",
                    "arbitrator_actor_id": "organ:arb_zhou",
                },
            },
        )["data"]["result"]["return_value"]["seat_id"]
        rec_id = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_sec,
                "action": "ArbitrationService.dispatch_recusal_declaration",
                "params": {"seat_id": seat_id, "arbitrator_actor_id": "organ:arb_zhou"},
            },
        )["data"]["result"]["return_value"]["item_id"]
        sid_arb = _open("ArbitratorTerminal", "organ:arb_zhou", surface="mailbox")
        assert srv.call_tool("work_items", {"session_id": sid_arb, "op": "start", "item_id": rec_id})["ok"]
        assert srv.call_tool(
            "work_items",
            {
                "session_id": sid_arb,
                "op": "complete",
                "item_id": rec_id,
                "resolution": "无利害关系",
                "result_payload": {"declared_clear": True, "conflict_hit": False, "declaration_note": "自查清白"},
            },
        )["ok"]
        rec_form = srv.call_tool(
            "dry_run_action",
            {"session_id": sid_sup, "action": "ArbitrationService.apply_recusal_receipt", "form_only": True},
        )
        assert rec_form["ok"]
        rec_opts = rec_form["data"]["card"]["payload"]["input_schema"]["properties"]["item_id"]["x-oo-options"]
        assert len(rec_opts) == 1
        assert "周明远" in rec_opts[0]["label"]
        assert "SecretariatRole" not in rec_opts[0]["label"] and "SupervisionRole" not in rec_opts[0]["label"]
    finally:
        srv.session_manager.close_all()


def test_toctou_timestamp_safety_and_zero_arg_factory(tmp_path: Path) -> None:
    """验证 dry_run -> commit 时间戳防误报以及零参 build_runtime() 离线隔离冒烟。"""
    db_file = tmp_path / "toctou.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        intake = rt.osdk(_actor("IntakeRole", "human:intake_song"))
        pol_id = intake.services.invoke(dom.ArbitrationService, "create_rule_policy", name="TOCTOU回归规则").return_value["policy_id"]
        dry_pub = intake.actions.dry_run("ArbitrationService.publish_rule_policy", policy_id=pol_id)
        time.sleep(0.02)
        res = intake.actions.invoke(
            "ArbitrationService.publish_rule_policy",
            expected_diff_hash=dry_pub.diff_hash,
            policy_id=pol_id,
        )
        assert res.status == "COMMITTED"
    finally:
        rt.close()

    rt_zero = build_runtime()
    try:
        for aid in (
            "human:intake_song",
            "human:secretariat_chen",
            "human:issuance_lu",
            "human:execution_tang",
            "human:supervision_fang",
            "organ:arb_zhou",
            "organ:arb_shen",
            "organ:arb_lin",
            "organ:arb_xu",
            "organ:arb_he",
            "organ:arb_gu",
        ):
            assert rt_zero.actors.get(aid) is not None
    finally:
        rt_zero.close()


def test_r1_regression_m0_cards_zero_secret_leak_chinese_ui_and_dropdown_filters(tmp_path: Path) -> None:
    """第1轮全量感官与保密棘轮回归：待办回执脱敏、快捷入口与预演全中文、独立主体核验栏、选人/撤案前置过滤与人工复核留痕。"""
    db_file = tmp_path / "m0_r1_regression.sqlite3"
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "sessions_r1.json")

    def _open(role: str, actor_id: str, *, surface: str = "role") -> str:
        res = srv.call_tool(
            "open_session",
            {
                "runtime_module": str(RUNTIME_FILE),
                "mode": "live",
                "db_path": str(db_file),
                "surface": surface,
                "role": role,
                "actor_id": actor_id,
                "emit_cards": True,
            },
        )
        assert res["ok"], f"open_session failed: {res}"
        return res["data"]["session_id"]

    try:
        sid_in = _open("IntakeRole", "human:intake_song")
        sid_sec = _open("SecretariatRole", "human:secretariat_chen")
        sid_iss = _open("TribunalIssuanceRole", "human:issuance_lu")
        sid_exe = _open("ExecutionRole", "human:execution_tang")
        sid_sup = _open("SupervisionRole", "human:supervision_fang")

        # 1) P1-2: 快捷入口与外部只读查询表单全中文（消除 AttestationRegistryProtocol·verify_standing / ClearingHouseProtocol·get_balance / subject_ref / org_id / currency）
        in_hb = srv.call_tool("get_role_handbook", {"session_id": sid_in})["data"]["card"]
        in_ro_labels = {x["display_label"] for x in in_hb["payload"]["shortcuts"]["readonly_ops"]}
        assert "核验企业工商存续状态" in in_ro_labels
        assert all("AttestationRegistryProtocol" not in lbl and "verify_standing" not in lbl for lbl in in_ro_labels)

        exe_hb = srv.call_tool("get_role_handbook", {"session_id": sid_exe})["data"]["card"]
        exe_ro_labels = {x["display_label"] for x in exe_hb["payload"]["shortcuts"]["readonly_ops"]}
        assert "查询担保托管清算账户余额" in exe_ro_labels
        assert all("ClearingHouseProtocol" not in lbl and "get_balance" not in lbl for lbl in exe_ro_labels)

        vs_form = srv.call_tool(
            "call_readonly_service",
            {"session_id": sid_in, "service": "AttestationRegistryProtocol", "operation": "verify_standing", "form_only": True},
        )["data"]["card"]
        assert "统一社会信用代码" in vs_form["payload"]["input_schema"]["properties"]["subject_ref"]["description"]

        gb_form = srv.call_tool(
            "call_readonly_service",
            {"session_id": sid_exe, "service": "ClearingHouseProtocol", "operation": "get_balance", "form_only": True},
        )["data"]["card"]
        gb_props = gb_form["payload"]["input_schema"]["properties"]
        assert "托管机构" in gb_props["org_id"]["description"]
        assert "币种" in gb_props["currency"]["description"]

        vs_res = srv.call_tool(
            "call_readonly_service",
            {
                "session_id": sid_in,
                "service": "AttestationRegistryProtocol",
                "operation": "verify_standing",
                "params": {"subject_ref": "91310115MA1H7X8K2W"},
            },
        )["data"]["card"]
        assert vs_res["payload"]["return_value"]["standing"] == "正常存续"
        assert vs_res["payload"]["return_value"]["issuer_org"] == "市场监管工商主体信用公示系统"
        assert all(
            any("\u4e00" <= ch <= "\u9fff" for ch in str(vs_res["payload"]["return_field_labels"].get(k, "")))
            for k in vs_res["payload"]["return_value"]
        )

        # 2) P1-2: 立案表单“申请适用程序”为中文下拉框且无英文默认值 AUTO
        filing_form = srv.call_tool(
            "dry_run_action",
            {"session_id": sid_in, "action": "ArbitrationService.file_arbitration_case", "form_only": True},
        )["data"]["card"]
        proc_prop = filing_form["payload"]["input_schema"]["properties"]["requested_procedure"]
        assert proc_prop["default"] == "按争议金额自动判定"
        assert proc_prop["enum"] == ["按争议金额自动判定", "简易程序（独任1人）", "普通程序（合议庭3人）"]
        assert "AUTO" not in json.dumps(proc_prop, ensure_ascii=False)

        # 3) P2-1: 选人表单前置过滤内部人员，且严禁出现误标“空闲”
        for act_name in (
            "ArbitrationService.designate_arbitrator",
            "ArbitrationService.dispatch_recusal_declaration",
            "ArbitrationService.replace_arbitrator",
        ):
            fm = srv.call_tool("dry_run_action", {"session_id": sid_sec, "action": act_name, "form_only": True})["data"]["card"]
            p = fm["payload"]["input_schema"]["properties"]["arbitrator_actor_id"]
            assert set(p["enum"]) == set(dom.ARBITRATOR_ACTOR_IDS)
            lbls = p["x-oo-choice-labels"]
            assert all("空闲" not in v for v in lbls.values())
            for internal_name in ("宋明理", "陈书文", "陆审正", "唐执远", "方清廉"):
                assert all(internal_name not in v for v in lbls.values())

        # 4) 跑通独任审理全流程并验证 P1-1 / P1-2 / P1-3 / P2-1 / P2-2 / P2-3
        pol_id = srv.call_tool(
            "invoke_action",
            {"session_id": sid_in, "action": "ArbitrationService.create_rule_policy", "params": {"name": "第1轮回归测试规则"}},
        )["data"]["result"]["return_value"]["policy_id"]
        assert srv.call_tool("invoke_action", {"session_id": sid_in, "action": "ArbitrationService.publish_rule_policy", "params": {"policy_id": pol_id}})["ok"]
        cid = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_in,
                "action": "ArbitrationService.file_arbitration_case",
                "params": {
                    "policy_id": pol_id,
                    "escrow_ref": "ESC-M0-R1-01",
                    "commitment_ref": "CMT-M0-R1-01",
                    "arbitration_clause_ref": "HT-M0-R1-01",
                    "claimant_org": "华辰供应链管理有限公司",
                    "claimant_uscc": "91310115MA1H7X8K2W",
                    "respondent_org": "鑫远仓储物流有限公司",
                    "respondent_uscc": "91320594MA1W3R6T95",
                    "payer_org": "鑫远仓储物流有限公司",
                    "payee_org": "华辰供应链管理有限公司",
                    "disputed_escrow_amount": "1000000.00",
                    "requested_procedure": "简易程序（独任1人）",
                },
            },
        )["data"]["result"]["return_value"]["case_id"]
        assert srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_in,
                "action": "ArbitrationService.verify_parties_standing",
                "params": {
                    "case_id": cid,
                    "claimant_active": True,
                    "respondent_active": True,
                    "standing_note": "工商核验双方企业正常存续",
                },
            },
        )["ok"]
        assert srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_in,
                "action": "ArbitrationService.confirm_fee_and_accept_case",
                "params": {"case_id": cid, "fee_paid": "10000.00", "fee_receipt_no": "FEE-M0-R1-01"},
            },
        )["ok"]
        assert srv.call_tool("invoke_action", {"session_id": sid_sec, "action": "ArbitrationService.begin_tribunal_formation", "params": {"case_id": cid}})["ok"]
        seat_id = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_sec,
                "action": "ArbitrationService.designate_arbitrator",
                "params": {
                    "case_id": cid,
                    "seat_role": "SOLE",
                    "arbitrator_name": "何承志",
                    "arbitrator_actor_id": "organ:arb_he",
                },
            },
        )["data"]["result"]["return_value"]["seat_id"]
        rec_id = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_sec,
                "action": "ArbitrationService.dispatch_recusal_declaration",
                "params": {"seat_id": seat_id, "arbitrator_actor_id": "organ:arb_he"},
            },
        )["data"]["result"]["return_value"]["item_id"]
        sid_arb = _open("ArbitratorTerminal", "organ:arb_he", surface="mailbox")
        assert srv.call_tool("work_items", {"session_id": sid_arb, "op": "start", "item_id": rec_id})["ok"]
        assert srv.call_tool(
            "work_items",
            {
                "session_id": sid_arb,
                "op": "complete",
                "item_id": rec_id,
                "resolution": "无利害关系",
                "result_payload": {"declared_clear": True, "conflict_hit": False, "declaration_note": "自查清白"},
            },
        )["ok"]
        assert srv.call_tool("invoke_action", {"session_id": sid_sec, "action": "ArbitrationService.open_hearing", "params": {"case_id": cid}})["ok"]
        delib_id = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_sec,
                "action": "ArbitrationService.dispatch_deliberation_vote",
                "params": {
                    "case_id": cid,
                    "proposed_award_to_payee": "720000.00",
                    "proposed_refund_to_payer": "280000.00",
                },
            },
        )["data"]["result"]["return_value"]["已派发合议签认工单"][0]

        secret_phrase = "【秘密评议绝密文本-严禁非评议岗位查看】"
        secret_res_phrase = "【绝密处理结论文本】"
        assert srv.call_tool("work_items", {"session_id": sid_arb, "op": "start", "item_id": delib_id})["ok"]
        assert srv.call_tool(
            "work_items",
            {
                "session_id": sid_arb,
                "op": "complete",
                "item_id": delib_id,
                "resolution": secret_res_phrase,
                "result_payload": {
                    "support_majority": True,
                    "award_to_payee": "720000.00",
                    "refund_to_payer": "280000.00",
                    "deliberation_secret_notes": secret_phrase,
                },
            },
        )["ok"]

        # P1-1 & P1-3: 非评议岗位（立案岗宋明理、执行岗唐执远）查看案件详情及原始数据：零秘密评议泄露 + 暂停原因为空 + 主体核验结论完整
        for non_delib_sid in (sid_in, sid_exe):
            case_card = srv.call_tool(
                "query_objects",
                {"session_id": non_delib_sid, "entity": "ArbitrationCase", "where": {"case_id": cid}},
            )["data"]["card"]
            raw_card_str = json.dumps(case_card, ensure_ascii=False)
            assert secret_phrase not in raw_card_str
            assert secret_res_phrase not in raw_card_str
            fields_map = {f["name"]: f["value"] for f in case_card["payload"]["fields"]}
            assert fields_map["standing_verify_note"] == "工商核验双方企业正常存续"
            assert fields_map["suspend_reason"] == ""
            delib_tbl = next(t for t in case_card["payload"]["related_tables"] if t["entity_type"] == "ArbDeliberationWorkItem")
            assert len(delib_tbl["rows"]) == 1
            assert "***" in delib_tbl["rows"][0]["_receipt_summary"]
            assert delib_tbl["rows"][0]["result_payload"]["deliberation_secret_notes"] == "***"
            assert "720000" not in delib_tbl["rows"][0]["_receipt_summary"]

        # P2-2: 案件秘书手动点击核销表决回执 -> 升级为陈书文实名复核且无 idempotent_hit
        man_card = srv.call_tool(
            "invoke_action",
            {"session_id": sid_sec, "action": "ArbitrationService.record_deliberation_vote", "params": {"item_id": delib_id}},
        )["data"]["card"]
        assert "idempotent_hit" not in man_card["payload"]["return_value"]
        assert man_card["payload"]["return_value"]["表决核销记录人"] == "陈书文"
        assert man_card["payload"]["return_value"]["复核状态"] == "已人工复核确认归档"

        # P1-2: 终局裁决签发变更预演页执行结果键名与经办人显示名全部纯中文
        aw_ref = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_sec,
                "action": "ArbitrationService.draft_final_award",
                "params": {"case_id": cid, "award_to_payee": "720000.00", "refund_to_payer": "280000.00"},
            },
        )["data"]["result"]["return_value"]["award_ref"]
        dry_iss_card = srv.call_tool(
            "dry_run_action",
            {"session_id": sid_iss, "action": "ArbitrationService.issue_final_award", "params": {"award_ref": aw_ref}},
        )["data"]["card"]
        iss_ret = dry_iss_card["payload"]["return_value"]
        iss_lbls = dry_iss_card["payload"]["return_field_labels"]
        assert iss_ret["裁决效力状态"] == "一裁终局已生效"
        for k in iss_ret:
            is_zh_key = any("\u4e00" <= ch <= "\u9fff" for ch in k)
            assert is_zh_key or (k in iss_lbls and any("\u4e00" <= ch <= "\u9fff" for ch in iss_lbls[k])), (
                f"Unlocalized return key: {k}"
            )
        iss_changes = {c["field"]: c["after"] for d in dry_iss_card["payload"]["diffs"] for c in d["changes"]}
        assert iss_changes["issuer_reviewer_actor_id"] == "陆审正"
        assert "human:issuance_lu" not in json.dumps(dry_iss_card["payload"]["diffs"], ensure_ascii=False)

        assert srv.call_tool("invoke_action", {"session_id": sid_iss, "action": "ArbitrationService.issue_final_award", "params": {"award_ref": aw_ref}})["ok"]

        # P1-2: 执行推送预演与返回结果全中文（无 ClearingHouseProtocol/award_status/ENFORCING）
        dry_push = srv.call_tool(
            "dry_run_action",
            {"session_id": sid_exe, "action": "ArbitrationService.push_execution_instruction", "params": {"award_ref": aw_ref}},
        )["data"]["card"]
        assert "award_status" not in dry_push["payload"]["return_value"]
        assert "case_status" not in dry_push["payload"]["return_value"]
        assert dry_push["payload"]["return_value"]["裁决效力状态"] == "强制执行中"
        for ob in dry_push["payload"]["staged_outbox"]:
            assert ob["service_label"] == "担保托管清算行服务"
            assert any("\u4e00" <= ch <= "\u9fff" for ch in ob["operation_label"])

        # P2-1: 已签发终局裁决案件不再出现在“裁决前撤案终结”下拉列表中
        wd_form = srv.call_tool(
            "dry_run_action",
            {"session_id": sid_in, "action": "ArbitrationService.withdraw_case", "form_only": True},
        )["data"]["card"]
        assert wd_form["payload"]["input_schema"]["properties"]["case_id"]["x-oo-options"] == []

        # P2-3: 案件列表前 7 列前置展示核心办案列（案件编号、状态、托管单号、申请人、被申请人、争议总额、适用程序）
        tbl_card = srv.call_tool(
            "query_objects",
            {"session_id": sid_in, "entity": "ArbitrationCase", "order_by": ["-case_id"]},
        )["data"]["card"]
        assert tbl_card["payload"]["view"] == "table"
        first7 = [c["name"] for c in tbl_card["payload"]["columns"][:7]]
        assert first7 == [
            "case_id",
            "status",
            "escrow_ref",
            "claimant_org",
            "respondent_org",
            "disputed_escrow_amount",
            "procedure_type",
        ]
    finally:
        srv.session_manager.close_all()


def test_r2_regression_ui_action_reachability_prereq_deadlock_and_p2_sensory_fixes(tmp_path: Path) -> None:
    """第2轮棘轮回归：
    1) P0 阻断门禁：全部 5 个内部岗位声明的 33 项业务操作在工作台快捷入口与实体详情页 100% 可达（零死锁）；
    2) P0 全链路详情卡片验证：PANEL_FORMING 必现「实名指定组庭仲裁员/证据封存/延期/开庭」，TribunalSeat 必现「派发回避/拒单/强制退席/替补改派」，
       HEARING/DELIBERATING 必现「派发合议表决/回避异议暂停/拟稿」，SUSPENDED 必现「解除暂停/指定仲裁员」；
    3) P2-1 感官门禁：verify_standing 查询已登记与未登记主体均零原始 JSON 花括号与英文布尔值泄露；
    4) P2-2 感官门禁：reject_arbitration_case 与裁决书各节点结果状态文案与主档状态严格统一（不予受理而非已退回），不予受理理由独立写入 termination_reason。
    """
    from openontology.mcp._m0_worker import M0SessionWorker
    from openontology.mcp._m0_worker_helpers import available_entity_actions

    db_file = tmp_path / "m0_r2_regression.sqlite3"

    # 1) 硬门禁：5 岗位 × 全实体全 FSM 状态 100% UI 操作可达性巡检（防 Ref.where(status__in=...) 静默隐身死锁）
    role_roster = (
        ("IntakeRole", "human:intake_song"),
        ("SecretariatRole", "human:secretariat_chen"),
        ("TribunalIssuanceRole", "human:issuance_lu"),
        ("ExecutionRole", "human:execution_tang"),
        ("SupervisionRole", "human:supervision_fang"),
    )
    all_entities = (
        "ArbitrationRulePolicy",
        "ArbitrationCase",
        "TribunalSeat",
        "EvidenceRecord",
        "DeliberationVote",
        "ArbitrationAward",
        "ExecutionInstruction",
        "ArbRecusalWorkItem",
        "ArbDeliberationWorkItem",
        "ArbExecutionReconWorkItem",
    )
    for role_name, aid in role_roster:
        w = M0SessionWorker(
            {
                "session_id": f"audit_{role_name}",
                "runtime_module": str(RUNTIME_FILE),
                "mode": "live",
                "db_url": f"sqlite:///{db_file}",
                "adapter_state_dir": str(tmp_path),
                "surface": "role",
                "role": role_name,
                "actor_id": aid,
                "allow_admin": True,
            }
        )
        try:
            hb = w.get_role_handbook()
            reachable = {x["name"] for x in hb["card"]["payload"]["shortcuts"]["write_ops"]}
            for ename in all_entities:
                ecls = dom.cn_arbitration.entities[ename]
                states = list(ecls.__oo_transitions__.keys()) if ecls.__oo_transitions__ else [""]
                for st in states:
                    for flags in (
                        {"claimant_standing_verified": False, "respondent_standing_verified": False, "hearing_held": False},
                        {"claimant_standing_verified": True, "respondent_standing_verified": True, "hearing_held": True},
                    ):
                        fake_item = {ecls.primary_key_name(): "DUMMY-1", "status": st}
                        if ename == "ArbitrationCase":
                            fake_item.update(flags)
                        for act in available_entity_actions(w, ecls, "DUMMY-1", fake_item):
                            reachable.add(act["action"])
            declared = set(dom.cn_arbitration.roles[role_name].allowed_actions)
            unreachable = sorted(declared - reachable)
            assert not unreachable, f"Role {role_name} has UI-unreachable actions: {unreachable}"
        finally:
            w.runtime.close()

    # 2) 真实 M0 会话端到端验证详情页按钮可见性、P2-1 工商查询无 JSON 与 P2-2 状态文案统一
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "sessions_r2.json")

    def _open(role: str, actor_id: str, *, surface: str = "role") -> str:
        res = srv.call_tool(
            "open_session",
            {
                "runtime_module": str(RUNTIME_FILE),
                "mode": "live",
                "db_path": str(db_file),
                "surface": surface,
                "role": role,
                "actor_id": actor_id,
                "emit_cards": True,
            },
        )
        assert res["ok"], f"open_session failed: {res}"
        return res["data"]["session_id"]

    def _detail_actions(sid: str, entity: str, pk_field: str, pk_val: str) -> set[str]:
        card = srv.call_tool(
            "query_objects",
            {"session_id": sid, "entity": entity, "where": {pk_field: pk_val}},
        )["data"]["card"]
        assert card["payload"]["view"] == "detail"
        return {a["action"] for a in card["payload"]["available_actions"]}

    try:
        sid_in = _open("IntakeRole", "human:intake_song")
        sid_sec = _open("SecretariatRole", "human:secretariat_chen")
        sid_iss = _open("TribunalIssuanceRole", "human:issuance_lu")
        sid_exe = _open("ExecutionRole", "human:execution_tang")
        sid_sup = _open("SupervisionRole", "human:supervision_fang")

        # P2-1: 工商存续查询（未登记 & 已登记）零原始花括号 JSON 与英文 false/true 文本
        for probe_uscc, expect_active in (("91310115MA1K38881X", False), ("91310115MA1H7X8K2W", True)):
            vs_card = srv.call_tool(
                "call_readonly_service",
                {
                    "session_id": sid_in,
                    "service": "AttestationRegistryProtocol",
                    "operation": "verify_standing",
                    "params": {"subject_ref": probe_uscc},
                },
            )["data"]["card"]
            rv = vs_card["payload"]["return_value"]
            assert rv["active"] is expect_active
            assert rv["details"] == {}
            assert rv["entity_name"] and any("\u4e00" <= ch <= "\u9fff" for ch in rv["entity_name"])
            assert "{" not in str(rv["verification_note"]) and "false" not in str(rv["verification_note"]).lower()
            assert "entity_name" in vs_card["payload"]["return_field_labels"]

        pol_id = srv.call_tool(
            "invoke_action",
            {"session_id": sid_in, "action": "ArbitrationService.create_rule_policy", "params": {"name": "第2轮全链路回归规则"}},
        )["data"]["result"]["return_value"]["policy_id"]
        assert srv.call_tool("invoke_action", {"session_id": sid_in, "action": "ArbitrationService.publish_rule_policy", "params": {"policy_id": pol_id}})["ok"]

        # P2-2: 不予受理执行结果卡片状态严格展示「不予受理」（非「已退回」），理由独立落入 termination_reason
        rej_cid = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_in,
                "action": "ArbitrationService.file_arbitration_case",
                "params": {
                    "policy_id": pol_id,
                    "escrow_ref": "ESC-R2-UI-REJ",
                    "commitment_ref": "CMT-R2-UI-REJ",
                    "arbitration_clause_ref": "HT-R2-REJ",
                    "claimant_org": "华辰供应链管理有限公司",
                    "claimant_uscc": "91310115MA1H7X8K2W",
                    "respondent_org": "启航异常空壳贸易有限公司",
                    "respondent_uscc": "91330106MA2C9K4E78",
                    "payer_org": "启航异常空壳贸易有限公司",
                    "payee_org": "华辰供应链管理有限公司",
                    "disputed_escrow_amount": "500000.00",
                },
            },
        )["data"]["result"]["return_value"]["case_id"]
        rej_card = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_in,
                "action": "ArbitrationService.reject_arbitration_case",
                "params": {"case_id": rej_cid, "reason": "被申请人已吊销，依法不予受理"},
            },
        )["data"]["card"]
        assert rej_card["payload"]["return_value"]["案件状态"] == "不予受理"
        assert "已退回" not in json.dumps(rej_card["payload"]["return_value"], ensure_ascii=False)
        rej_diff_fields = {c["field"] for d in rej_card["payload"]["diffs"] for c in d["changes"]}
        assert "termination_reason" in rej_diff_fields
        assert "suspend_reason" not in rej_diff_fields

        # P0 关键实景路径：主案进入 PANEL_FORMING -> 详情页必现 designate_arbitrator / seal_evidence / open_hearing / approve_deadline_extension
        cid = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_in,
                "action": "ArbitrationService.file_arbitration_case",
                "params": {
                    "policy_id": pol_id,
                    "escrow_ref": "ESC-R2-UI-MAIN",
                    "commitment_ref": "CMT-R2-UI-MAIN",
                    "arbitration_clause_ref": "HT-R2-MAIN",
                    "claimant_org": "华辰供应链管理有限公司",
                    "claimant_uscc": "91310115MA1H7X8K2W",
                    "respondent_org": "鑫远仓储物流有限公司",
                    "respondent_uscc": "91320594MA1W3R6T95",
                    "payer_org": "鑫远仓储物流有限公司",
                    "payee_org": "华辰供应链管理有限公司",
                    "disputed_escrow_amount": "2000000.00",
                    "requested_procedure": "普通程序（合议庭3人）",
                },
            },
        )["data"]["result"]["return_value"]["case_id"]
        assert srv.call_tool(
            "invoke_action",
            {"session_id": sid_in, "action": "ArbitrationService.verify_parties_standing", "params": {"case_id": cid, "claimant_active": True, "respondent_active": True}},
        )["ok"]
        assert srv.call_tool(
            "invoke_action",
            {"session_id": sid_in, "action": "ArbitrationService.confirm_fee_and_accept_case", "params": {"case_id": cid, "fee_paid": "20000.00", "fee_receipt_no": "FEE-R2-MAIN"}},
        )["ok"]
        assert srv.call_tool("invoke_action", {"session_id": sid_sec, "action": "ArbitrationService.begin_tribunal_formation", "params": {"case_id": cid}})["ok"]

        pf_sec_acts = _detail_actions(sid_sec, "ArbitrationCase", "case_id", cid)
        assert {
            "ArbitrationService.designate_arbitrator",
            "ArbitrationService.seal_evidence",
            "ArbitrationService.open_hearing",
            "ArbitrationService.approve_deadline_extension",
        } <= pf_sec_acts
        assert "ArbitrationService.suspend_case_for_review" in _detail_actions(sid_sup, "ArbitrationCase", "case_id", cid)

        # 指定 3 人合议庭并在席位详情页验证派发回避、强制退席与替补改派按钮可达
        seats = []
        for srole, aname, aactor in (
            ("PRESIDING", "周明远", "organ:arb_zhou"),
            ("CO_ARBITRATOR", "沈知微", "organ:arb_shen"),
            ("CO_ARBITRATOR", "林致远", "organ:arb_lin"),
        ):
            sid_seat = srv.call_tool(
                "invoke_action",
                {
                    "session_id": sid_sec,
                    "action": "ArbitrationService.designate_arbitrator",
                    "params": {"case_id": cid, "seat_role": srole, "arbitrator_name": aname, "arbitrator_actor_id": aactor},
                },
            )["data"]["result"]["return_value"]["seat_id"]
            seats.append((sid_seat, aactor))
            assert "ArbitrationService.dispatch_recusal_declaration" in _detail_actions(sid_sec, "TribunalSeat", "seat_id", sid_seat)
            assert "ArbitrationService.disqualify_arbitrator" in _detail_actions(sid_sup, "TribunalSeat", "seat_id", sid_seat)

        # 完成前 2 人回避核销，第 3 人由监督岗在详情页查实退席后由秘书岗替补第 4 人
        for sid_seat, aactor in seats[:2]:
            rec_id = srv.call_tool(
                "invoke_action",
                {"session_id": sid_sec, "action": "ArbitrationService.dispatch_recusal_declaration", "params": {"seat_id": sid_seat, "arbitrator_actor_id": aactor}},
            )["data"]["result"]["return_value"]["item_id"]
            sid_a = _open("ArbitratorTerminal", aactor, surface="mailbox")
            assert srv.call_tool("work_items", {"session_id": sid_a, "op": "start", "item_id": rec_id})["ok"]
            assert srv.call_tool(
                "work_items",
                {"session_id": sid_a, "op": "complete", "item_id": rec_id, "resolution": "无利害关系", "result_payload": {"declared_clear": True, "conflict_hit": False}},
            )["ok"]

        assert srv.call_tool(
            "invoke_action",
            {"session_id": sid_sup, "action": "ArbitrationService.disqualify_arbitrator", "params": {"seat_id": seats[2][0], "evidence_note": "查实存在利害关系"}},
        )["ok"]
        assert "ArbitrationService.replace_arbitrator" in _detail_actions(sid_sec, "TribunalSeat", "seat_id", seats[2][0])
        seat4 = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_sec,
                "action": "ArbitrationService.replace_arbitrator",
                "params": {"seat_id": seats[2][0], "new_arbitrator_name": "许景行", "arbitrator_actor_id": "organ:arb_xu", "reason": "利害回避替补"},
            },
        )["data"]["result"]["return_value"]["替补席位编号"]
        rec4 = srv.call_tool(
            "invoke_action",
            {"session_id": sid_sec, "action": "ArbitrationService.dispatch_recusal_declaration", "params": {"seat_id": seat4, "arbitrator_actor_id": "organ:arb_xu"}},
        )["data"]["result"]["return_value"]["item_id"]
        sid_xu = _open("ArbitratorTerminal", "organ:arb_xu", surface="mailbox")
        assert srv.call_tool("work_items", {"session_id": sid_xu, "op": "start", "item_id": rec4})["ok"]
        assert srv.call_tool(
            "work_items",
            {"session_id": sid_xu, "op": "complete", "item_id": rec4, "resolution": "无利害关系", "result_payload": {"declared_clear": True, "conflict_hit": False}},
        )["ok"]

        # 开庭 -> 验证 HEARING 详情页必现 dispatch_deliberation_vote 与 suspend_case_for_review -> 暂停/恢复 -> 合议 -> 拟稿作废/重拟/签发 -> 推送/对账/结案
        assert srv.call_tool("invoke_action", {"session_id": sid_sec, "action": "ArbitrationService.open_hearing", "params": {"case_id": cid}})["ok"]
        assert "ArbitrationService.dispatch_deliberation_vote" in _detail_actions(sid_sec, "ArbitrationCase", "case_id", cid)
        assert "ArbitrationService.suspend_case_for_review" in _detail_actions(sid_sup, "ArbitrationCase", "case_id", cid)

        assert srv.call_tool(
            "invoke_action",
            {"session_id": sid_sup, "action": "ArbitrationService.suspend_case_for_review", "params": {"case_id": cid, "reason": "当事人提交回避异议暂停审查"}},
        )["ok"]
        assert "ArbitrationService.resume_suspended_case" in _detail_actions(sid_sup, "ArbitrationCase", "case_id", cid)
        assert srv.call_tool(
            "invoke_action",
            {"session_id": sid_sup, "action": "ArbitrationService.resume_suspended_case", "params": {"case_id": cid, "conclusion": "核查无利害冲突恢复开庭"}},
        )["ok"]

        delib_wis = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_sec,
                "action": "ArbitrationService.dispatch_deliberation_vote",
                "params": {"case_id": cid, "proposed_award_to_payee": "1200000.00", "proposed_refund_to_payer": "800000.00"},
            },
        )["data"]["result"]["return_value"]["已派发合议签认工单"]
        for wi_id in delib_wis:
            wi_row = srv.call_tool("query_objects", {"session_id": sid_sec, "entity": "ArbDeliberationWorkItem", "where": {"item_id": wi_id}})["data"]["items"][0]
            sid_a = _open("ArbitratorTerminal", wi_row["assignee_actor_id"], surface="mailbox")
            assert srv.call_tool("work_items", {"session_id": sid_a, "op": "start", "item_id": wi_id})["ok"]
            assert srv.call_tool(
                "work_items",
                {
                    "session_id": sid_a,
                    "op": "complete",
                    "item_id": wi_id,
                    "resolution": "同意多数意见",
                    "result_payload": {
                        "support_majority": True,
                        "award_to_payee": "1200000.00",
                        "refund_to_payer": "800000.00",
                        "deliberation_secret_notes": "第2轮秘密评议内部意见",
                    },
                },
            )["ok"]

        assert "ArbitrationService.draft_final_award" in _detail_actions(sid_sec, "ArbitrationCase", "case_id", cid)
        draft1_card = srv.call_tool(
            "invoke_action",
            {"session_id": sid_sec, "action": "ArbitrationService.draft_final_award", "params": {"case_id": cid, "award_to_payee": "1200000.00", "refund_to_payer": "800000.00"}},
        )["data"]["card"]
        assert draft1_card["payload"]["return_value"]["裁决效力状态"] == "拟稿待复核签发"
        aw1 = draft1_card["payload"]["return_value"]["award_ref"]
        assert {"ArbitrationService.void_draft_award", "ArbitrationService.issue_final_award"} <= _detail_actions(sid_iss, "ArbitrationAward", "award_ref", aw1)

        void_card = srv.call_tool(
            "invoke_action",
            {"session_id": sid_iss, "action": "ArbitrationService.void_draft_award", "params": {"award_ref": aw1, "reason": "拟稿措辞瑕疵退回作废"}},
        )["data"]["card"]
        assert void_card["payload"]["return_value"]["裁决效力状态"] == "签发前已作废"

        aw2 = srv.call_tool(
            "invoke_action",
            {"session_id": sid_sec, "action": "ArbitrationService.draft_final_award", "params": {"case_id": cid, "award_to_payee": "1200000.00", "refund_to_payer": "800000.00"}},
        )["data"]["result"]["return_value"]["award_ref"]
        iss_card = srv.call_tool(
            "invoke_action",
            {"session_id": sid_iss, "action": "ArbitrationService.issue_final_award", "params": {"award_ref": aw2}},
        )["data"]["card"]
        assert iss_card["payload"]["return_value"]["裁决效力状态"] == "一裁终局已生效"
        assert "ArbitrationService.push_execution_instruction" in _detail_actions(sid_exe, "ArbitrationAward", "award_ref", aw2)

        inst_ids = srv.call_tool(
            "invoke_action",
            {"session_id": sid_exe, "action": "ArbitrationService.push_execution_instruction", "params": {"award_ref": aw2}},
        )["data"]["result"]["return_value"]["执行指令列表"]
        assert len(inst_ids) == 2
        for idx, inst_id in enumerate(inst_ids):
            assert "ArbitrationService.reconcile_execution_receipt" in _detail_actions(sid_sup, "ExecutionInstruction", "instruction_id", inst_id)
            inst_row = srv.call_tool("query_objects", {"session_id": sid_sup, "entity": "ExecutionInstruction", "where": {"instruction_id": inst_id}})["data"]["items"][0]
            if idx == 0:
                assert srv.call_tool(
                    "invoke_action",
                    {
                        "session_id": sid_sup,
                        "action": "ArbitrationService.reconcile_execution_receipt",
                        "params": {
                            "instruction_id": inst_id,
                            "clearing_receipt_ref": f"CLR-R2-UI-{idx + 1}",
                            "receipt_digest": f"CLR-SIG-R2-UI-{idx + 1}",
                            "verified_amount": str(inst_row["amount"]),
                        },
                    },
                )["ok"]
            else:
                # 同步验证监督岗直接从待办收件箱办结 ArbExecutionReconWorkItem 也能自动中继核销对应执行指令
                recon_wi = srv.call_tool(
                    "query_objects",
                    {"session_id": sid_sup, "entity": "ArbExecutionReconWorkItem", "where": {"instruction_id": inst_id}},
                )["data"]["items"][0]
                assert srv.call_tool("work_items", {"session_id": sid_sup, "op": "start", "item_id": recon_wi["item_id"]})["ok"]
                assert srv.call_tool(
                    "work_items",
                    {
                        "session_id": sid_sup,
                        "op": "complete",
                        "item_id": recon_wi["item_id"],
                        "resolution": "收件箱三方对账核验通过",
                        "result_payload": {
                            "reconciled": True,
                            "clearing_receipt_ref": f"CLR-R2-UI-{idx + 1}",
                            "receipt_digest": f"CLR-SIG-R2-UI-{idx + 1}",
                            "recon_note": "收件箱三方对账核验通过",
                        },
                    },
                )["ok"]

        assert "ArbitrationService.close_arbitration_case" in _detail_actions(sid_exe, "ArbitrationCase", "case_id", cid)
        assert srv.call_tool("invoke_action", {"session_id": sid_exe, "action": "ArbitrationService.close_arbitration_case", "params": {"case_id": cid}})["ok"]
    finally:
        srv.session_manager.close_all()
