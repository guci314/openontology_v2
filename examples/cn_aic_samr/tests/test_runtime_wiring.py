"""中国市场监督管理与工商登记运行态接线、零信任联邦标准协议互操作、双世界对账与 M0 卡片防回归测试。"""

from __future__ import annotations

from decimal import Decimal
import json
from pathlib import Path
import re
import subprocess
import sys
import time

import pytest

from examples.cn_aic_samr.domain import cn_aic_samr_domain as dom
from examples.cn_aic_samr.runtime import (
    build_gateway,
    build_reconciliation_probe,
    build_runtime,
)
from openontology import Actor
from openontology.errors import GovernanceViolationError, PermissionDeniedError
from openontology.federation import (
    PROTO_ATTESTATION_V1,
    FederationNode,
    FederationTrustPolicy,
    InProcessFederationBus,
)
from openontology.mcp.m0_tools import create_m0_mcp_server
from openontology.protocols import AttestationStandingDTO
from openontology.runtime.falsifier import DifferentialFalsifier

RUNTIME_FILE = Path(__file__).resolve().parents[1] / "runtime" / "cn_aic_samr_runtime.py"
_ASCII_LETTER_RE = re.compile(r"[A-Za-z]")


def _actor(role: str, actor_id: str) -> Actor:
    return Actor(actor_id=actor_id, role=role)


def _complete_verify_via_mailbox(rt, *, item_id: str, legal_rep_actor_id: str) -> None:
    rep_sdk = rt.osdk(Actor(actor_id=legal_rep_actor_id, role="LegalRepTerminal"))
    rep_sdk.work_items.start(item_id)
    rep_sdk.work_items.complete(
        item_id,
        resolution="法定代表人本人实名核验通过",
        result_payload={"verified": True, "verify_note": "经本人核对登记事项属实"},
    )


def test_zero_arg_build_runtime_default_chinese_actors_and_verify_wiring() -> None:
    """验证零参 build_runtime()、纯中文实名人员名录与 AI-FDE 静态接线体检全绿。"""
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
    assert "StdAttestationRegistryService" in wiring["public_services"]
    assert "PublicCreditPortal" in wiring["public_services"]

    rt = build_runtime()
    try:
        expected_actors = (
            "human:intake_lin",
            "human:intake_xu",
            "human:approval_zhou",
            "human:approval_gu",
            "human:credit_wu",
            "human:credit_fang",
            "human:enforce_zheng",
            "human:enforce_ma",
            "human:finance_qian",
            "human:finance_sun",
            "human:legal_shen",
            "human:legal_han",
            "organ:legal_rep_chen",
            "organ:legal_rep_lin",
            "organ:legal_rep_zhao",
        )
        for aid in expected_actors:
            rec = rt.actors.get(aid)
            assert rec is not None, f"缺少预置实名人员: {aid}"
            assert rec.display_name and not _ASCII_LETTER_RE.search(rec.display_name), (
                f"中文显示名严禁泄露英文字母: {rec.display_name!r}"
            )
    finally:
        rt.close()


def test_zero_trust_federation_attestation_protocol_full_lifecycle() -> None:
    """硬要求验证：经 InProcessFederationBus + FederationNode(PROTO_ATTESTATION_V1) 零信任核验全生命周期与隐私零泄露。"""
    rt = build_runtime()
    bus = InProcessFederationBus()
    try:
        trust = FederationTrustPolicy(
            org_actor_map={
                "partner_clearing_bank": Actor(actor_id="fed:partner_clearing_bank", role="public", unmasked=False),
            },
            shared_secrets={"partner_clearing_bank": "samr-fed-hmac-secret-2026"},
            require_signature=True,
        )
        node = bus.register_node(
            "cn_aic_samr",
            rt,
            trust_policy=trust,
            protocols=(PROTO_ATTESTATION_V1,),
        )
        assert isinstance(node, FederationNode)
        assert PROTO_ATTESTATION_V1 in node.protocols

        def _verify_over_bus(ref: str) -> AttestationStandingDTO:
            res = bus.invoke_service(
                caller_org="partner_clearing_bank",
                target_org="cn_aic_samr",
                service_name="StdAttestationRegistryService",
                operation="verify_standing",
                payload={"subject_ref": ref},
                protocol_id=PROTO_ATTESTATION_V1.protocol_id,
            )
            assert res.status == "OK" and res.http_status == 200
            assert isinstance(res.result, AttestationStandingDTO)
            return res.result

        # 1) 未登记主体 -> standing="unregistered", active=False
        uscc_valid = dom.generate_cn_uscc(dept_code="9", category_code="1", region_code="110105", org_seq="MA8899001")
        dto_unreg = _verify_over_bus(uscc_valid)
        assert dto_unreg.standing == "unregistered"
        assert dto_unreg.active is False

        # 2) 合法设立登记（含脱敏隐私身份证、手机号、内部审批意见）-> 存续 active=True
        secret_id_no = "11010519830512889X"
        secret_phone = "13911112222"
        secret_opinion = "内部密评：重点关注资金来源"

        intake = rt.osdk(_actor("RegistrationIntakeRole", "human:intake_lin"))
        approval = rt.osdk(_actor("RegistrationApprovalRole", "human:approval_zhou"))
        credit = rt.osdk(_actor("CreditSupervisionRole", "human:credit_wu"))
        enforce = rt.osdk(_actor("EnforcementOfficerRole", "human:enforce_zheng"))
        finance = rt.osdk(_actor("FineSettlementRole", "human:finance_qian"))
        legal_shen = rt.osdk(_actor("LegalSupervisionRole", "human:legal_shen"))
        legal_han = rt.osdk(_actor("LegalSupervisionRole", "human:legal_han"))

        sub = intake.services.invoke(
            dom.SamrRegistryService,
            "submit_establishment_application",
            company_name="华夏芯片精密科技有限公司",
            legal_representative="陈宏伟",
            legal_rep_id_no=secret_id_no,
            legal_rep_phone=secret_phone,
            legal_rep_actor_id="organ:legal_rep_chen",
            registered_capital=Decimal("2000.00"),
            shareholders=[dom.ShareholderContributionInput(shareholder_name="陈宏伟", subscribed_capital=Decimal("2000.00"))],
            proposed_uscc=uscc_valid,
            internal_review_opinion=secret_opinion,
        ).return_value
        # 法定代表人终端完成核验 -> Post-Commit 回执中继自动回写 identity_verified=True
        _complete_verify_via_mailbox(rt, item_id=sub["verify_item_id"], legal_rep_actor_id="organ:legal_rep_chen")
        intake.services.invoke(dom.SamrRegistryService, "complete_intake_review", app_id=sub["app_id"])
        est = approval.services.invoke(
            dom.SamrRegistryService,
            "approve_registration",
            app_id=sub["app_id"],
            decision_no="京市监设准〔2026〕8801号",
        ).return_value
        subj_id = est["subject_id"]

        # 按 18 位 USCC 与企业主体编号均可零信任查询
        for ref_key in (uscc_valid, subj_id):
            dto_ok = _verify_over_bus(ref_key)
            assert dto_ok.subject_ref == uscc_valid
            assert dto_ok.standing == "good_standing"
            assert dto_ok.active is True
            assert dto_ok.details["企业名称"] == "华夏芯片精密科技有限公司"
            assert dto_ok.details["统一社会信用代码"] == uscc_valid
            assert dto_ok.details["登记状态"] == "存续"
            assert dto_ok.details["待清偿罚款额"] == "0.00"
            raw_json = json.dumps(dto_ok.model_dump(mode="json"), ensure_ascii=False)
            for secret_val in (secret_id_no, secret_phone, secret_opinion):
                assert secret_val not in raw_json

        # 3) 行政处罚 + 列入严重违法失信黑名单 -> 联邦核验立即返回 active=False
        pen_id = enforce.services.invoke(
            dom.SamrRegistryService,
            "draft_administrative_penalty",
            subject_id=subj_id,
            decision_no="市监罚字〔2026〕8801号",
            violation_fact="严重侵害消费者权益并虚假宣传",
            fine_principal=Decimal("80000.00"),
            recommends_revocation=True,
            case_clue_secret="绝密线索-FED-777",
        ).return_value["penalty_id"]
        legal_shen.services.invoke(dom.SamrRegistryService, "approve_administrative_penalty", penalty_id=pen_id)

        blk_id = credit.services.invoke(
            dom.SamrRegistryService,
            "propose_blacklist",
            subject_id=subj_id,
            decision_no="京严违列〔2026〕8801号",
            reason="达到严重违法失信列入标准",
            internal_audit_remark="内部敏感复核意见-FED-666",
        ).return_value["blacklist_id"]
        legal_shen.services.invoke(dom.SamrRegistryService, "approve_blacklist_listing", blacklist_id=blk_id)

        dto_blk = _verify_over_bus(uscc_valid)
        assert dto_blk.standing == "blacklisted"
        assert dto_blk.active is False
        assert dto_blk.details["待清偿罚款额"] == "80000.00"
        assert "FED-777" not in json.dumps(dto_blk.model_dump(mode="json"), ensure_ascii=False)
        assert "FED-666" not in json.dumps(dto_blk.model_dump(mode="json"), ensure_ascii=False)

        # 4) 结清罚款 + 异人法制复核信用修复 -> 联邦核验恢复 active=True
        pub_payer = rt.osdk(Actor(actor_id="public:payer", role="__public__", unmasked=False))
        pub_payer.services.invoke(
            dom.PublicCreditPortal,
            "pay_administrative_fine",
            decision_no="市监罚字〔2026〕8801号",
            paid_amount=Decimal("80000.00"),
            payment_code="NTX-FED-8801",
        )
        finance.services.invoke(
            dom.SamrRegistryService,
            "settle_penalty_fine",
            penalty_id=pen_id,
            payment_code="NTX-FED-8801",
            paid_amount=Decimal("80000.00"),
            reconciled_confirmed=True,
        )
        credit.services.invoke(
            dom.SamrRegistryService,
            "submit_credit_repair",
            blacklist_id=blk_id,
            violation_rectified=True,
            remediation_summary="已完成整改并全额缴清罚款",
            assignee_actor_id="human:legal_han",
        )
        legal_han.services.invoke(
            dom.SamrRegistryService,
            "approve_credit_repair",
            blacklist_id=blk_id,
            repair_decision_no="京信修〔2026〕8801号",
        )

        dto_restored = _verify_over_bus(uscc_valid)
        assert dto_restored.standing == "good_standing"
        assert dto_restored.active is True
        assert dto_restored.details["待清偿罚款额"] == "0.00"

        # 5) 吊销营业执照 -> 联邦核验永久 active=False 且零隐私字段泄露
        approval.services.invoke(
            dom.SamrRegistryService,
            "revoke_business_license",
            subject_id=subj_id,
            penalty_id=pen_id,
            reason="执行生效吊销处罚决定书",
        )
        dto_rev = _verify_over_bus(uscc_valid)
        assert dto_rev.standing == "revoked"
        assert dto_rev.active is False
        rev_json = json.dumps(dto_rev.model_dump(mode="json"), ensure_ascii=False)
        for secret_val in (secret_id_no, secret_phone, secret_opinion, "FED-777", "FED-666"):
            assert secret_val not in rev_json

        # 6) 零信任越权拦截：未授信机构、篡改签名、越权调用私有业务服务全部强阻断
        with pytest.raises(GovernanceViolationError) as exc_untrusted:
            bus.invoke_service(
                caller_org="rogue_external_org",
                target_org="cn_aic_samr",
                service_name="StdAttestationRegistryService",
                operation="verify_standing",
                payload={"subject_ref": uscc_valid},
                protocol_id=PROTO_ATTESTATION_V1.protocol_id,
            )
        assert exc_untrusted.value.code == "FEDERATION_UNTRUSTED_ORG"

        bus.chaos.tamper_next_signature = True
        with pytest.raises(GovernanceViolationError) as exc_sig:
            bus.invoke_service(
                caller_org="partner_clearing_bank",
                target_org="cn_aic_samr",
                service_name="StdAttestationRegistryService",
                operation="verify_standing",
                payload={"subject_ref": uscc_valid},
                protocol_id=PROTO_ATTESTATION_V1.protocol_id,
            )
        assert exc_sig.value.code == "FEDERATION_INVALID_SIGNATURE"

        with pytest.raises(GovernanceViolationError) as exc_priv:
            bus.invoke_service(
                caller_org="partner_clearing_bank",
                target_org="cn_aic_samr",
                service_name="SamrRegistryService",
                operation="inspect_enterprise_overview",
                payload={"subject_id": subj_id},
                protocol_id=PROTO_ATTESTATION_V1.protocol_id,
            )
        assert exc_priv.value.code == "PUBLIC_BOUNDARY_REQUIRED"

        # 7) 验证标准协议 ServiceAdapter（可供外部企业本体直接绑定 AttestationRegistryProtocol）
        att_adapter = bus.make_service_adapter(
            caller_org="partner_clearing_bank",
            target_org="cn_aic_samr",
            target_service="StdAttestationRegistryService",
            operations=("verify_standing",),
            protocol_id=PROTO_ATTESTATION_V1.protocol_id,
        )
        via_adapter = AttestationStandingDTO.model_validate(
            att_adapter.invoke_readonly("verify_standing", subject_ref=uscc_valid)
        )
        assert via_adapter.standing == "revoked" and via_adapter.active is False
    finally:
        rt.close()


def test_runtime_wiring_relay_dual_world_reconciliation_and_persisted_falsifier(tmp_path: Path) -> None:
    """持久化 db_path 全链路实盘：Post-Commit 中继、外置 adapters.sqlite3 与波普尔双世界对账 CORROBORATED。"""
    db_file = tmp_path / "brain.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        intake = rt.osdk(_actor("RegistrationIntakeRole", "human:intake_lin"))
        approval = rt.osdk(_actor("RegistrationApprovalRole", "human:approval_zhou"))
        credit = rt.osdk(_actor("CreditSupervisionRole", "human:credit_wu"))
        enforce = rt.osdk(_actor("EnforcementOfficerRole", "human:enforce_zheng"))
        finance = rt.osdk(_actor("FineSettlementRole", "human:finance_qian"))
        legal_shen = rt.osdk(_actor("LegalSupervisionRole", "human:legal_shen"))
        legal_han = rt.osdk(_actor("LegalSupervisionRole", "human:legal_han"))
        rep_lin = rt.osdk(Actor(actor_id="organ:legal_rep_lin", role="LegalRepTerminal"))
        pub_payer = rt.osdk(Actor(actor_id="public:payer", role="__public__", unmasked=False))

        # 1) 未缴款前查询非税凭证应明确返回未查得
        v_none = finance.call_readonly_service(
            dom.NonTaxPaymentApi,
            "query_payment_voucher",
            decision_no="市监罚字〔2026〕001号",
            payment_code="NTX-2026-0001",
        )
        assert isinstance(v_none, dom.NonTaxVoucherResult)
        assert v_none.matched is False and "未查询到" in v_none.voucher_status

        # 2) 企业甲全生命周期：设立 -> 变更 -> 年报 -> 异常列入/移出 -> 处罚 -> 财政非税缴款 -> 超缴核销与退付 -> 黑名单/修复 -> 合法注销
        sub1 = intake.services.invoke(
            dom.SamrRegistryService,
            "submit_establishment_application",
            company_name="明德智能装备股份有限公司",
            legal_representative="陈宏伟",
            legal_rep_id_no="110105198206153219",
            legal_rep_phone="13800138999",
            legal_rep_actor_id="organ:legal_rep_chen",
            registered_capital=Decimal("1500.00"),
            shareholders=[dom.ShareholderContributionInput(shareholder_name="陈宏伟", subscribed_capital=Decimal("1500.00"))],
        ).return_value
        # 实名待办个人隔离：林嘉豪不可代签陈宏伟的待办
        with pytest.raises(PermissionDeniedError):
            rep_lin.work_items.start(sub1["verify_item_id"])
        _complete_verify_via_mailbox(rt, item_id=sub1["verify_item_id"], legal_rep_actor_id="organ:legal_rep_chen")
        # 验证 Post-Commit 回执中继已自动将 identity_verified 置为 True
        assert intake.objects(dom.RegistrationApplication).get(sub1["app_id"]).identity_verified is True

        intake.services.invoke(dom.SamrRegistryService, "complete_intake_review", app_id=sub1["app_id"])
        ent1 = approval.services.invoke(
            dom.SamrRegistryService,
            "approve_registration",
            app_id=sub1["app_id"],
            decision_no="京设准〔2026〕RT01号",
        ).return_value["subject_id"]

        # 法定代表人变更
        chg1 = intake.services.invoke(
            dom.SamrRegistryService,
            "submit_change_application",
            subject_id=ent1,
            change_type="法定代表人变更",
            new_legal_representative="林嘉豪",
            new_legal_rep_id_no="310115198509224418",
            legal_rep_actor_id="organ:legal_rep_lin",
        ).return_value
        _complete_verify_via_mailbox(rt, item_id=chg1["verify_item_id"], legal_rep_actor_id="organ:legal_rep_lin")
        intake.services.invoke(dom.SamrRegistryService, "complete_intake_review", app_id=chg1["app_id"])
        approval.services.invoke(
            dom.SamrRegistryService,
            "approve_registration",
            app_id=chg1["app_id"],
            decision_no="京变准〔2026〕RT02号",
        )

        # 异常列入 -> 补报年报 -> 异常移出
        abn1 = credit.services.invoke(
            dom.SamrRegistryService,
            "list_abnormal_directory",
            subject_id=ent1,
            decision_no="京异列〔2026〕RT01号",
        ).return_value["record_id"]
        credit.services.invoke(
            dom.SamrRegistryService,
            "file_annual_report",
            subject_id=ent1,
            report_year=2025,
            is_overdue_remediation=True,
        )
        credit.services.invoke(
            dom.SamrRegistryService,
            "remove_abnormal_directory",
            record_id=abn1,
            removed_decision_no="京异移〔2026〕RT01号",
            remediation_note="补报完成准予移出",
        )

        # 处罚 -> 法制审批 -> 超缴核销 + 差额退付 -> 黑名单列入 + 异人信用修复 -> 合法注销
        pen1 = enforce.services.invoke(
            dom.SamrRegistryService,
            "draft_administrative_penalty",
            subject_id=ent1,
            decision_no="市监罚字〔2026〕001号",
            violation_fact="广告宣传用语不规范",
            fine_principal=Decimal("48000.00"),
        ).return_value["penalty_id"]
        legal_shen.services.invoke(dom.SamrRegistryService, "approve_administrative_penalty", penalty_id=pen1)
        pub_payer.services.invoke(
            dom.PublicCreditPortal,
            "pay_administrative_fine",
            decision_no="市监罚字〔2026〕001号",
            paid_amount=Decimal("50000.00"),
            payment_code="NTX-2026-0001",
        )
        v_ok = finance.call_readonly_service(
            dom.NonTaxPaymentApi,
            "query_payment_voucher",
            decision_no="市监罚字〔2026〕001号",
            payment_code="NTX-2026-0001",
        )
        assert isinstance(v_ok, dom.NonTaxVoucherResult)
        assert v_ok.matched is True and v_ok.paid_amount == Decimal("50000.00")

        v_mismatch = finance.call_readonly_service(
            dom.NonTaxPaymentApi,
            "query_payment_voucher",
            decision_no="市监罚字〔2026〕999号",
            payment_code="NTX-2026-0001",
        )
        assert v_mismatch.matched is False and "不匹配" in v_mismatch.voucher_status

        finance.services.invoke(
            dom.SamrRegistryService,
            "settle_penalty_fine",
            penalty_id=pen1,
            payment_code="NTX-2026-0001",
            paid_amount=Decimal("50000.00"),
            reconciled_confirmed=True,
        )
        finance.services.invoke(
            dom.SamrRegistryService,
            "refund_overpaid_fine",
            penalty_id=pen1,
            payment_code="NTX-2026-0001",
            refund_amount=Decimal("2000.00"),
        )
        blk1 = credit.services.invoke(
            dom.SamrRegistryService,
            "propose_blacklist",
            subject_id=ent1,
            decision_no="京严违列〔2026〕RT01号",
            reason="历史严重违法记录",
        ).return_value["blacklist_id"]
        legal_shen.services.invoke(dom.SamrRegistryService, "approve_blacklist_listing", blacklist_id=blk1)
        credit.services.invoke(
            dom.SamrRegistryService,
            "submit_credit_repair",
            blacklist_id=blk1,
            violation_rectified=True,
            remediation_summary="罚款已清偿且彻底整改",
            assignee_actor_id="human:legal_han",
        )
        legal_han.services.invoke(
            dom.SamrRegistryService,
            "approve_credit_repair",
            blacklist_id=blk1,
            repair_decision_no="京信修〔2026〕RT01号",
        )

        dereg = intake.services.invoke(
            dom.SamrRegistryService,
            "submit_deregistration_application",
            subject_id=ent1,
            legal_rep_actor_id="organ:legal_rep_lin",
        ).return_value
        _complete_verify_via_mailbox(rt, item_id=dereg["verify_item_id"], legal_rep_actor_id="organ:legal_rep_lin")
        intake.services.invoke(dom.SamrRegistryService, "complete_intake_review", app_id=dereg["app_id"])
        approval.services.invoke(
            dom.SamrRegistryService,
            "approve_deregistration",
            app_id=dereg["app_id"],
            decision_no="京注准〔2026〕RT03号",
        )

        # 3) 企业乙：设立 -> 吊销营业执照
        sub2 = intake.services.invoke(
            dom.SamrRegistryService,
            "submit_establishment_application",
            company_name="恒通假冒食品有限公司",
            legal_representative="赵明月",
            legal_rep_id_no="110108199001015522",
            legal_rep_phone="13600136666",
            legal_rep_actor_id="organ:legal_rep_zhao",
            registered_capital=Decimal("300.00"),
            shareholders=[dom.ShareholderContributionInput(shareholder_name="赵明月", subscribed_capital=Decimal("300.00"))],
        ).return_value
        _complete_verify_via_mailbox(rt, item_id=sub2["verify_item_id"], legal_rep_actor_id="organ:legal_rep_zhao")
        intake.services.invoke(dom.SamrRegistryService, "complete_intake_review", app_id=sub2["app_id"])
        ent2 = approval.services.invoke(
            dom.SamrRegistryService,
            "approve_registration",
            app_id=sub2["app_id"],
            decision_no="京设准〔2026〕RT04号",
        ).return_value["subject_id"]
        pen2 = enforce.services.invoke(
            dom.SamrRegistryService,
            "draft_administrative_penalty",
            subject_id=ent2,
            decision_no="市监罚字〔2026〕002号",
            violation_fact="生产有毒有害食品",
            fine_principal=Decimal("200000.00"),
            recommends_revocation=True,
        ).return_value["penalty_id"]
        legal_shen.services.invoke(dom.SamrRegistryService, "approve_administrative_penalty", penalty_id=pen2)
        approval.services.invoke(
            dom.SamrRegistryService,
            "revoke_business_license",
            subject_id=ent2,
            penalty_id=pen2,
            reason="依法吊销营业执照",
        )

        # 4) 验证公开查询网关与独立外部库 adapters.sqlite3 对账 100% 同态一致
        gw = build_gateway(rt)
        pub_all = gw.invoke_service(dom.PublicCreditPortal, "list_public_enterprises").result
        assert len(pub_all) == 2

        store = getattr(rt, "_samr_store")
        agg = store.aggregate_snapshot()
        assert agg["issued_enterprise_count"] == 2
        assert agg["deregistered_enterprise_count"] == 1
        assert agg["revoked_enterprise_count"] == 1
        assert agg["fine_settlement_count"] == 1
        assert agg["fine_settled_total"] == "48000.00"
        assert agg["fine_refund_count"] == 1
        assert agg["fine_refund_total"] == "2000.00"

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

    # 5) 持久化 db_path 的 verify_differential_falsification(require_probe=True) 独立进程 X 光验真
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
    assert xray["verdict"] == "CORROBORATED", f"Persisted db_path X-ray mismatch: {xray['counterexamples']}"
    assert xray["coverage"]["homomorphism_mismatch_count"] == 0
    assert xray["coverage"]["outbox_failure_count"] == 0
    assert xray["adversarial_escapes"] == 0


def test_m0_workbench_cards_chinese_ux_and_confirm_gates(tmp_path: Path) -> None:
    """验证 M0 业务工作台卡片纯中文标题、只读接口收敛、汉化返回列与不可逆动作二次确认门禁。"""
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
        sid_intake = _open("RegistrationIntakeRole", "human:intake_lin")
        sid_approval = _open("RegistrationApprovalRole", "human:approval_zhou")
        sid_fin = _open("FineSettlementRole", "human:finance_qian")

        # 标题简洁纯中文无“本体”字样，非税查询快捷入口仅向非税核销岗呈现
        intake_card = srv.call_tool("get_role_handbook", {"session_id": sid_intake})["data"]["card"]
        onto_lbl = intake_card["payload"]["ontology_label"]
        assert "本体" not in onto_lbl and len(onto_lbl) <= 20
        intake_ro = {f"{x['service']}.{x['operation']}" for x in intake_card["payload"]["shortcuts"]["readonly_ops"]}
        assert "NonTaxPaymentApi.query_payment_voucher" not in intake_ro

        fin_card = srv.call_tool("get_role_handbook", {"session_id": sid_fin})["data"]["card"]
        fin_ro = {f"{x['service']}.{x['operation']}" for x in fin_card["payload"]["shortcuts"]["readonly_ops"]}
        assert "NonTaxPaymentApi.query_payment_voucher" in fin_ro

        # 非税查询只读卡片返回字段标签全部汉化
        ro_res = srv.call_tool(
            "call_readonly_service",
            {
                "session_id": sid_fin,
                "service": "NonTaxPaymentApi",
                "operation": "query_payment_voucher",
                "params": {"decision_no": "市监罚字〔2026〕001号", "payment_code": "NTX-2026-0001"},
            },
        )
        assert ro_res["ok"]
        ret_lbls = ro_res["data"]["card"]["payload"]["return_field_labels"]
        for k in ("decision_no", "payment_code", "matched", "paid_amount", "voucher_status", "bank_channel"):
            assert k in ret_lbls and any("\u4e00" <= ch <= "\u9fff" for ch in ret_lbls[k])

        # 不可逆高风险动作（吊销营业执照 / 核准注销登记）开启二次确认门禁
        for act_name in ("SamrRegistryService.revoke_business_license", "SamrRegistryService.approve_deregistration"):
            form_res = srv.call_tool(
                "dry_run_action",
                {"session_id": sid_approval, "action": act_name, "form_only": True},
            )
            assert form_res["ok"]
            assert form_res["data"]["card"]["payload"]["requires_confirm"] is True
    finally:
        srv.session_manager.close_all()


def test_negative_identity_verify_relay_and_dry_run_toctou_safety(tmp_path: Path) -> None:
    """验证法定代表人拒绝实名核验后 Post-Commit 中继阻断初审，以及 dry_run -> commit 时间戳防误报。"""
    db_file = tmp_path / "toctou.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        intake = rt.osdk(_actor("RegistrationIntakeRole", "human:intake_lin"))
        approval = rt.osdk(_actor("RegistrationApprovalRole", "human:approval_zhou"))
        rep_chen = rt.osdk(Actor(actor_id="organ:legal_rep_chen", role="LegalRepTerminal"))

        # 1) 负向实名回执：本人拒绝核验 -> 中继维持 identity_verified=False -> 初审被强拦截
        sub_bad = intake.services.invoke(
            dom.SamrRegistryService,
            "submit_establishment_application",
            company_name="疑似冒名登记企业",
            legal_representative="陈宏伟",
            legal_rep_id_no="110105198206153219",
            legal_rep_phone="13800138999",
            legal_rep_actor_id="organ:legal_rep_chen",
            registered_capital=Decimal("500.00"),
            shareholders=[dom.ShareholderContributionInput(shareholder_name="陈宏伟", subscribed_capital=Decimal("500.00"))],
        ).return_value
        rep_chen.work_items.start(sub_bad["verify_item_id"])
        rep_chen.work_items.reject(
            sub_bad["verify_item_id"],
            reason="本人未申请设立该企业，疑遭冒用身份",
            result_payload={"verified": False, "verify_note": "非本人申请"},
        )
        assert intake.objects(dom.RegistrationApplication).get(sub_bad["app_id"]).identity_verified is False
        with pytest.raises(dom.InvariantError) as exc_blk:
            intake.services.invoke(dom.SamrRegistryService, "complete_intake_review", app_id=sub_bad["app_id"])
        assert exc_blk.value.code == "IDENTITY_VERIFY_REQUIRED"

        # 2) dry_run -> sleep -> commit with expected_diff_hash 不因时间字段漂移触发 TOCTOU 误报
        sub_ok = intake.services.invoke(
            dom.SamrRegistryService,
            "submit_establishment_application",
            company_name="清风合规科技有限公司",
            legal_representative="陈宏伟",
            legal_rep_id_no="110105198206153219",
            legal_rep_phone="13800138999",
            legal_rep_actor_id="organ:legal_rep_chen",
            registered_capital=Decimal("500.00"),
            shareholders=[dom.ShareholderContributionInput(shareholder_name="陈宏伟", subscribed_capital=Decimal("500.00"))],
        ).return_value
        _complete_verify_via_mailbox(rt, item_id=sub_ok["verify_item_id"], legal_rep_actor_id="organ:legal_rep_chen")
        intake.services.invoke(dom.SamrRegistryService, "complete_intake_review", app_id=sub_ok["app_id"])
        dry = approval.actions.dry_run(
            "SamrRegistryService.approve_registration",
            app_id=sub_ok["app_id"],
            decision_no="京设准〔2026〕TOCTOU01号",
        )
        time.sleep(0.02)
        commit_res = approval.actions.invoke(
            "SamrRegistryService.approve_registration",
            expected_diff_hash=dry.diff_hash,
            app_id=sub_ok["app_id"],
            decision_no="京设准〔2026〕TOCTOU01号",
        )
        assert commit_res.status == "COMMITTED"
    finally:
        rt.close()
