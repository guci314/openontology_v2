"""第 1 轮黑盒验收与 Meta-Auditor 缺陷修复永久棘轮回归测试（cn_clearing_settlement）。

覆盖全部领域与运行态修复项：
1. P0-1：匿名公众访客严禁经 StdClearingHouseService 查询任意企业存款余额或发起/预演划转与托管写操作，
   且跨机构联邦调用方严禁窥探他行企业余额；公开门户仅返回脱敏公开状态与人民币币种。
2. P0-2：司法与税务总对总待核验文书清单查询 + 全角/半角标点容错核验 + 伪造/机关不符文书硬拦截 +
   order_no 录入参数不再错绑 Ref 下拉框；完整跑通冻结 -> 解冻/强制扣划 -> 托管强制扣划 -> 执行官签收闭环。
3. P1-1：开户工商存续核验强绑定防伪摘要（严禁未登记/核查中/已吊销/失信黑名单靠勾选绕过开户，严禁跨企业复用摘要），
   工商状态下拉选项全 5 项纯中文，工商信用登记名录可只读检索。
4. P1-2：担保托管争议暂停期行内经办严禁未经裁决单方面直接退回余款（行内外规则完全一致且详情页自动隐藏退款按钮），
   打通「解除争议恢复锁定」「司法强制扣划」「凭生效司法/仲裁裁决退回托管」三条合法闭环并双世界对账 CORROBORATED。
5. P1-3 / P2-2：开户运营岗快捷办理纯中文化（无 AttestationRegistryProtocol·verify_standing 与 subject_ref），
   StdClearingHouseService 参数全中文（无 refund_amount），SETTLED 唯一映射「已清算过账」（不错译「已放款结清」），
   回执字段键名与人行外发报备指令全中文化，对公账户宽表前 8 列优先呈现三类核心余额。
6. Meta-Auditor 盲区补齐：账户风控止付冻结/冻结期禁划红线/解冻/冻后零余额销户、担保托管全额放款结清、
   放款复核驳回/作废与风控政策废止全路径覆盖。
"""

from __future__ import annotations

from decimal import Decimal
import json
from pathlib import Path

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
    SEED_USCC_HUATAI,
    SEED_USCC_JIANGNAN,
    SEED_USCC_KUNLUN,
    SEED_USCC_PUDONG_COURT,
    SEED_USCC_REVOKED,
    SEED_USCC_SANCTIONED,
    SEED_USCC_UNDER_AUDIT,
)
from openontology import Actor
from openontology.errors import InvariantError, PermissionDeniedError
from openontology.federation import (
    PROTO_CLEARING_V1,
    FederationTrustPolicy,
    InProcessFederationBus,
)
from openontology.mcp.m0_tools import create_m0_mcp_server
from openontology.protocols import AttestationRegistryProtocol
from openontology.runtime.falsifier import DifferentialFalsifier

RUNTIME_FILE = Path(__file__).resolve().parents[1] / "runtime" / "cn_clearing_settlement_runtime.py"


def _actor(role: str, actor_id: str) -> Actor:
    return Actor(actor_id=actor_id, role=role)


def _open_verified(
    onboarding,
    *,
    org_id: str,
    uscc: str,
    org_name: str,
    opening_balance: Decimal = Decimal("0.00"),
    account_type: str = "BASIC",
) -> str:
    st = onboarding.call_readonly_service(AttestationRegistryProtocol, "verify_standing", subject_ref=uscc)
    assert st.active is True and st.standing == "good_standing"
    digest = st.details["核验防伪摘要"]
    assert digest.startswith("STANDING:")
    return onboarding.services.invoke(
        dom.ClearingOperationsService,
        "open_corporate_account",
        org_id=org_id,
        uscc=uscc,
        org_name=org_name,
        account_type=account_type,
        opening_balance=opening_balance,
        standing_verified=True,
        standing_status="good_standing",
        standing_verify_digest=digest,
    ).return_value["account_id"]


def test_p0_1_public_visitor_cannot_read_balance_or_move_funds_via_clearing_protocol(tmp_path: Path) -> None:
    """P0-1 回归：匿名公众访客严禁调用 StdClearingHouseService 查询余额或预演/执行资金动账，且联邦跨机构严禁窥探余额。"""
    db_file = tmp_path / "p0_1.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        onboarding = rt.osdk(_actor("AccountOnboardingRole", "human:onboarding_zhou"))
        operator = rt.osdk(_actor("ClearingEscrowOperatorRole", "human:operator_chen"))
        acc_ht = _open_verified(
            onboarding,
            org_id="huatai_mfg",
            uscc=SEED_USCC_HUATAI,
            org_name="上海华泰精密制造有限公司",
            opening_balance=Decimal("3900000.00"),
        )
        acc_kl = _open_verified(
            onboarding,
            org_id="kunlun_equip",
            uscc=SEED_USCC_KUNLUN,
            org_name="北京昆仑智能装备股份有限公司",
            opening_balance=Decimal("500000.00"),
        )
        esc_ref = operator.services.invoke(
            dom.ClearingOperationsService,
            "lock_corporate_escrow",
            payer_account_id=acc_ht,
            payee_account_id=acc_kl,
            commitment_ref="HT-ESC-P01",
            deposit_receipt_no="BZ-P01-001",
            amount=Decimal("200000.00"),
        ).return_value["escrow_ref"]

        gw = build_gateway(rt)
        pub_ctx = {"client_id": "external:visitor_01"}

        # 1) 公开门户查询企业公开状态仍可用：零余额泄露、币种为纯中文「人民币」
        pub_status = gw.invoke_service(
            dom.PublicClearingPortal,
            "query_account_public_status",
            request_context=pub_ctx,
            org_id="huatai_mfg",
        ).result
        assert pub_status["是否已开户"] is True
        assert pub_status["结算币种"] == "人民币"
        assert "3900000" not in json.dumps(pub_status, ensure_ascii=False)
        assert "3700000" not in json.dumps(pub_status, ensure_ascii=False)

        # 2) 匿名访客调用 get_balance 被硬拦截（FEDERATION_AUTH_REQUIRED）
        with pytest.raises(PermissionDeniedError) as exc_bal:
            gw.invoke_service(
                dom.StdClearingHouseService,
                "get_balance",
                request_context=pub_ctx,
                org_id="huatai_mfg",
                currency="CNY",
            )
        assert exc_bal.value.code == "FEDERATION_AUTH_REQUIRED"

        # 3) 匿名访客调用 4 个资金写接口（含 dry_run 预演）全部被硬拦截
        pub_sdk = rt.osdk(Actor(actor_id="external:visitor_01", role="__public__", unmasked=False))
        for action_name, params in (
            (
                "StdClearingHouseService.transfer_direct",
                {
                    "transfer_ref": "TRF-ANON-01",
                    "commitment_ref": "STEAL",
                    "from_org": "huatai_mfg",
                    "to_org": "kunlun_equip",
                    "amount": Decimal("100.00"),
                },
            ),
            (
                "StdClearingHouseService.lock_escrow",
                {
                    "escrow_ref": "ESC-ANON-01",
                    "commitment_ref": "STEAL",
                    "payer_org": "huatai_mfg",
                    "payee_org": "kunlun_equip",
                    "amount": Decimal("100.00"),
                },
            ),
            (
                "StdClearingHouseService.release_escrow",
                {"escrow_ref": esc_ref, "claim_amount": Decimal("100.00"), "delivery_proof_ref": "POD-ANON"},
            ),
            (
                "StdClearingHouseService.refund_escrow",
                {"escrow_ref": esc_ref, "refund_amount": Decimal("100.00"), "reason": "匿名越权退款"},
            ),
        ):
            with pytest.raises(PermissionDeniedError) as exc_dry:
                pub_sdk.actions.dry_run(action_name, **params)
            assert exc_dry.value.code == "FEDERATION_AUTH_REQUIRED", f"{action_name} must reject anonymous dry_run"

            with pytest.raises(PermissionDeniedError) as exc_inv:
                pub_sdk.actions.invoke(action_name, **params)
            assert exc_inv.value.code == "FEDERATION_AUTH_REQUIRED", f"{action_name} must reject anonymous invoke"

        # 4) 联邦跨机构调用方仅允许查询本机构余额，严禁窥探其他机构余额
        bus = InProcessFederationBus()
        bus.register_node(
            "cn_clearing_settlement",
            rt,
            trust_policy=FederationTrustPolicy(
                org_actor_map={
                    "huatai_mfg": Actor(actor_id="fed:huatai_mfg", role="public"),
                    "kunlun_equip": Actor(actor_id="fed:kunlun_equip", role="public"),
                },
                shared_secrets={
                    "huatai_mfg": "sec::ht",
                    "kunlun_equip": "sec::kl",
                },
                require_signature=True,
            ),
            protocols=(PROTO_CLEARING_V1,),
        )
        own_bal = bus.invoke_service(
            caller_org="huatai_mfg",
            target_org="cn_clearing_settlement",
            service_name="StdClearingHouseService",
            operation="get_balance",
            payload={"org_id": "huatai_mfg", "currency": "CNY"},
            protocol_id=PROTO_CLEARING_V1.protocol_id,
        )
        assert Decimal(str(own_bal.result)) == Decimal("3700000.00")

        with pytest.raises(PermissionDeniedError) as exc_snoop:
            bus.invoke_service(
                caller_org="kunlun_equip",
                target_org="cn_clearing_settlement",
                service_name="StdClearingHouseService",
                operation="get_balance",
                payload={"org_id": "huatai_mfg", "currency": "CNY"},
                protocol_id=PROTO_CLEARING_V1.protocol_id,
            )
        assert exc_snoop.value.code == "UNAUTHORIZED_BALANCE_QUERY"

        # 5) 余额零变化
        assert onboarding.objects(dom.ClearingAccount).get(acc_ht).available_balance == Decimal("3700000.00")
        assert onboarding.objects(dom.ClearingAccount).get(acc_kl).available_balance == Decimal("500000.00")
    finally:
        rt.close()


def test_p0_2_judicial_pending_directory_bracket_normalization_and_full_loop(tmp_path: Path) -> None:
    """P0-2 回归：总对总待核验文书清单可查询、全角括号自动兼容、伪造/机关不符拦截、order_no 无错误下拉、完整协执闭环。"""
    db_file = tmp_path / "p0_2.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        onboarding = rt.osdk(_actor("AccountOnboardingRole", "human:onboarding_zhou"))
        judicial = rt.osdk(_actor("JudicialEnforcementRole", "human:judicial_liu"))
        officer_wu = rt.osdk(Actor(actor_id="organ:officer_wu", role="EnforcementOfficerTerminal"))
        officer_sun = rt.osdk(Actor(actor_id="organ:officer_sun", role="EnforcementOfficerTerminal"))

        # order_no 在新建冻结/扣划/裁决退回接口上不再误绑 Ref[JudicialEnforcementOrder]
        for act_name in (
            "ClearingOperationsService.register_judicial_freeze",
            "ClearingOperationsService.execute_escrow_judicial_debit",
            "ClearingOperationsService.execute_escrow_dispute_ruling_refund",
        ):
            hints = dom.cn_clearing_settlement.infer_action_param_hints(dom.cn_clearing_settlement.actions[act_name])
            assert "ref_entity" not in hints.get("order_no", {}), f"{act_name}.order_no must not be a Ref dropdown"

        # 1) 查询总对总待核验协助执行文书清单（同时覆盖法院、税务与仲裁）
        pending = judicial.call_readonly_service(
            dom.JudicialOrderVerifyApi, "list_pending_enforcement_orders", issuing_authority=""
        )
        order_nos = {p.order_no for p in pending}
        assert "沪税稽协冻〔2026〕第088号" in order_nos
        assert "(2026)沪0115执裁第618号" in order_nos
        assert "(2026)沪仲裁字第209号" in order_nos
        assert "(2026)苏05执恢12号" not in order_nos  # 伪造/已执行文书绝不出现在待执行清单

        # 2) 全角括号「（2026）沪0115执裁第618号」自动兼容并核验通过
        v_fullwidth = judicial.call_readonly_service(
            dom.JudicialOrderVerifyApi,
            "verify_enforcement_order",
            enforcement_doc_no="（2026）沪0115执裁第618号",
            issuing_authority="上海市浦东新区人民法院",
        )
        assert v_fullwidth.is_authentic is True
        assert v_fullwidth.verify_digest.startswith("VERIFIED:")

        # 3) 签发机关不符或未知文书号返回明确中文说明且摘要为空
        v_wrong_auth = judicial.call_readonly_service(
            dom.JudicialOrderVerifyApi,
            "verify_enforcement_order",
            enforcement_doc_no="(2026)沪0115执裁第618号",
            issuing_authority="北京市朝阳区人民法院",
        )
        assert v_wrong_auth.is_authentic is False and v_wrong_auth.verify_digest == ""
        assert "签发机关" in v_wrong_auth.remarks

        v_unknown = judicial.call_readonly_service(
            dom.JudicialOrderVerifyApi,
            "verify_enforcement_order",
            enforcement_doc_no="(2026)未知伪造第999号",
            issuing_authority="某法院",
        )
        assert v_unknown.is_authentic is False and v_unknown.verify_digest == ""
        assert "查询总对总待核验协助执行文书清单" in v_unknown.remarks

        # 4) 端到端跑通：税务冻结 -> 吴税官实名签收（孙法官隔离拦截）-> 强制扣划 -> 重复文书号拦截 -> 双世界对账
        acc_ht = _open_verified(
            onboarding,
            org_id="huatai_mfg",
            uscc=SEED_USCC_HUATAI,
            org_name="上海华泰精密制造有限公司",
            opening_balance=Decimal("2000000.00"),
        )
        acc_pd_court = _open_verified(
            onboarding,
            org_id="sh_pudong_court",
            uscc=SEED_USCC_PUDONG_COURT,
            org_name="上海市浦东新区人民法院执行案款专户",
            opening_balance=Decimal("0.00"),
        )

        v_tax = judicial.call_readonly_service(
            dom.JudicialOrderVerifyApi,
            "verify_enforcement_order",
            enforcement_doc_no="沪税稽协冻〔2026〕第088号",
            issuing_authority="国家税务总局上海市浦东新区税务局稽查局",
        )
        assert v_tax.is_authentic is True and v_tax.verify_digest.startswith("VERIFIED:")

        frz_res = judicial.services.invoke(
            dom.ClearingOperationsService,
            "register_judicial_freeze",
            order_no=v_tax.order_no,
            issuing_authority=v_tax.issuing_authority,
            target_account_id=acc_ht,
            freeze_amount=Decimal("500000.00"),
            verify_digest=v_tax.verify_digest,
            officer_actor_id="organ:officer_wu",
        ).return_value
        wi_id = frz_res["回执工单号"]

        # 孙法官严禁认领吴税官的定向回执待办
        with pytest.raises(PermissionDeniedError) as exc_iso:
            officer_sun.work_items.start(wi_id)
        assert exc_iso.value.code == "WORK_ITEM_ASSIGNED_TO_OTHER"

        officer_wu.work_items.start(wi_id)
        officer_wu.work_items.complete(
            wi_id,
            resolution="吴税官已核对冻结回执并签收",
            result_payload={"acknowledged": True, "officer_note": "税务冻结 50 万元金额无误"},
        )
        assert judicial.objects(dom.JudicialEnforcementOrder).get(v_tax.order_no).officer_ack_recorded is True

        # 强制扣划 35 万（余 15 万自动解冻释回可用余额）
        judicial.services.invoke(
            dom.ClearingOperationsService,
            "execute_judicial_debit",
            order_no=v_tax.order_no,
            recipient_account_id=acc_pd_court,
            debit_amount=Decimal("350000.00"),
        )
        assert onboarding.objects(dom.ClearingAccount).get(acc_ht).judicial_frozen_balance == Decimal("0.00")
        assert onboarding.objects(dom.ClearingAccount).get(acc_ht).available_balance == Decimal("1650000.00")
        assert onboarding.objects(dom.ClearingAccount).get(acc_pd_court).available_balance == Decimal("350000.00")
        assert judicial.objects(dom.JudicialEnforcementOrder).get(v_tax.order_no).status == "EXECUTED"

        # 再次核验已执行文书号应标示 already_executed=True 且不签发新摘要
        v_tax_again = judicial.call_readonly_service(
            dom.JudicialOrderVerifyApi,
            "verify_enforcement_order",
            enforcement_doc_no="沪税稽协冻〔2026〕第088号",
            issuing_authority="国家税务总局上海市浦东新区税务局稽查局",
        )
        assert v_tax_again.already_executed is True and v_tax_again.verify_digest == ""

        rep = DifferentialFalsifier().evaluate(
            rt, probe=build_reconciliation_probe(rt), run_bfs_exploration=False, run_adversarial=False
        )
        assert rep.verdict == "CORROBORATED", f"Reconciliation failed: {rep.counterexamples}"
    finally:
        rt.close()


def test_p1_1_standing_hard_binding_and_chinese_dropdown_options(tmp_path: Path) -> None:
    """P1-1 回归：工商核验防伪摘要强绑定，严禁未登记/核查中/吊销/失信靠勾选绕过，且下拉框 5 项全中文。"""
    db_file = tmp_path / "p1_1.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        onboarding = rt.osdk(_actor("AccountOnboardingRole", "human:onboarding_zhou"))

        # 1) 工商信用登记名录可查询正常与异常主体
        directory = onboarding.call_readonly_service(
            dom.BusinessRegistryDirectoryApi, "list_registered_enterprises", keyword=""
        )
        usccs = {d.uscc for d in directory}
        assert {SEED_USCC_HUADONG, SEED_USCC_HUATAI, SEED_USCC_UNDER_AUDIT, SEED_USCC_REVOKED, SEED_USCC_SANCTIONED} <= usccs

        # 2) open_corporate_account 的 standing_status 参数提示含全部 5 个中文选项
        hints = dom.cn_clearing_settlement.infer_action_param_hints(
            dom.cn_clearing_settlement.actions["ClearingOperationsService.open_corporate_account"]
        )
        st_hint = hints["standing_status"]
        assert set(st_hint["choices"]) == {"good_standing", "under_audit", "sanctioned", "revoked", "unregistered"}
        assert set(st_hint["choice_labels"].keys()) == set(st_hint["choices"])
        assert all(any("\u4e00" <= ch <= "\u9fff" for ch in lbl) for lbl in st_hint["choice_labels"].values())

        # 3) 核查中、已吊销、失信黑名单、未登记主体核验均返回 active=False 且无防伪摘要
        unreg_uscc = f"91310101MA1UNREG1{dom.compute_uscc_check_digit('91310101MA1UNREG1')}"
        for bad_uscc, expected_st in (
            (SEED_USCC_UNDER_AUDIT, "under_audit"),
            (SEED_USCC_REVOKED, "revoked"),
            (SEED_USCC_SANCTIONED, "sanctioned"),
            (unreg_uscc, "unregistered"),
        ):
            res = onboarding.call_readonly_service(
                AttestationRegistryProtocol, "verify_standing", subject_ref=bad_uscc
            )
            assert res.active is False
            assert res.standing == expected_st
            assert res.details.get("核验防伪摘要") == ""

        # 4) 未登记主体即使人工勾选 standing_verified=True + good_standing 也因无匹配防伪摘要被硬拦
        with pytest.raises(InvariantError) as exc_blank_dig:
            onboarding.services.invoke(
                dom.ClearingOperationsService,
                "open_corporate_account",
                org_id="unreg_corp",
                uscc=unreg_uscc,
                org_name="未登记测试有限公司",
                standing_verified=True,
                standing_status="good_standing",
                standing_verify_digest="",
            )
        assert exc_blank_dig.value.code == "STANDING_DIGEST_INVALID"

        # 5) 盗用其他正常企业的核验防伪摘要开户被硬拦（摘要与 USCC 强绑定）
        st_hd = onboarding.call_readonly_service(
            AttestationRegistryProtocol, "verify_standing", subject_ref=SEED_USCC_HUADONG
        )
        with pytest.raises(InvariantError) as exc_cross_dig:
            onboarding.services.invoke(
                dom.ClearingOperationsService,
                "open_corporate_account",
                org_id="unreg_corp",
                uscc=unreg_uscc,
                org_name="盗用摘要测试公司",
                standing_verified=True,
                standing_status="good_standing",
                standing_verify_digest=st_hd.details["核验防伪摘要"],
            )
        assert exc_cross_dig.value.code == "STANDING_DIGEST_INVALID"

        # 6) 选「核查中（under_audit）」即使带摘要仍被硬拦（STANDING_REJECTED）
        with pytest.raises(InvariantError) as exc_audit:
            onboarding.services.invoke(
                dom.ClearingOperationsService,
                "open_corporate_account",
                org_id="audit_corp",
                uscc=SEED_USCC_UNDER_AUDIT,
                org_name="某核查观察期供应链有限公司",
                standing_verified=True,
                standing_status="under_audit",
                standing_verify_digest=dom.compute_standing_verify_digest(SEED_USCC_UNDER_AUDIT),
            )
        assert exc_audit.value.code == "STANDING_REJECTED"
    finally:
        rt.close()


def test_p1_2_dispute_paused_escrow_blocks_unilateral_refund_and_supports_ruling_refund(tmp_path: Path) -> None:
    """P1-2 回归：争议暂停期严禁行内经办单方退款且详情页不展示退款按钮，仅可解除争议或凭生效裁决退回/扣划。"""
    db_file = tmp_path / "p1_2.sqlite3"
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "sessions.json")
    try:
        def _open(role: str, actor_id: str) -> str:
            r = srv.call_tool(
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
            assert r["ok"], r
            return r["data"]["session_id"]

        sid_onb = _open("AccountOnboardingRole", "human:onboarding_zhou")
        sid_op = _open("ClearingEscrowOperatorRole", "human:operator_xu")
        sid_jud = _open("JudicialEnforcementRole", "human:judicial_liu")
        sid_sun = srv.call_tool(
            "open_session",
            {
                "runtime_module": str(RUNTIME_FILE),
                "mode": "live",
                "db_path": str(db_file),
                "surface": "mailbox",
                "role": "EnforcementOfficerTerminal",
                "actor_id": "organ:officer_sun",
                "emit_cards": True,
            },
        )["data"]["session_id"]

        # 开立付款户与收款户
        v1 = srv.call_tool(
            "call_readonly_service",
            {
                "session_id": sid_onb,
                "service": "AttestationRegistryProtocol",
                "operation": "verify_standing",
                "params": {"subject_ref": SEED_USCC_HUATAI},
            },
        )["data"]["result"]
        v2 = srv.call_tool(
            "call_readonly_service",
            {
                "session_id": sid_onb,
                "service": "AttestationRegistryProtocol",
                "operation": "verify_standing",
                "params": {"subject_ref": SEED_USCC_KUNLUN},
            },
        )["data"]["result"]
        acc_ht_res = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_onb,
                "action": "ClearingOperationsService.open_corporate_account",
                "params": {
                    "org_id": "huatai_mfg",
                    "uscc": SEED_USCC_HUATAI,
                    "org_name": "上海华泰精密制造有限公司",
                    "opening_balance": "1000000.00",
                    "standing_verified": True,
                    "standing_status": "good_standing",
                    "standing_verify_digest": v1["details"]["核验防伪摘要"],
                },
            },
        )
        assert acc_ht_res["ok"], acc_ht_res
        acc_ht = acc_ht_res["data"]["result"]["return_value"]["account_id"]

        acc_kl_res = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_onb,
                "action": "ClearingOperationsService.open_corporate_account",
                "params": {
                    "org_id": "kunlun_equip",
                    "uscc": SEED_USCC_KUNLUN,
                    "org_name": "北京昆仑智能装备股份有限公司",
                    "opening_balance": "0.00",
                    "standing_verified": True,
                    "standing_status": "good_standing",
                    "standing_verify_digest": v2["details"]["核验防伪摘要"],
                },
            },
        )
        assert acc_kl_res["ok"], acc_kl_res
        acc_kl = acc_kl_res["data"]["result"]["return_value"]["account_id"]

        # 锁资 40 万并登记争议暂停
        esc_res = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_op,
                "action": "ClearingOperationsService.lock_corporate_escrow",
                "params": {
                    "payer_account_id": acc_ht,
                    "payee_account_id": acc_kl,
                    "commitment_ref": "HT-DISPUTE-01",
                    "deposit_receipt_no": "BZ-DISP-001",
                    "amount": "400000.00",
                },
            },
        )
        assert esc_res["ok"], esc_res
        esc_ref = esc_res["data"]["result"]["return_value"]["escrow_ref"]
        pause_res = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_op,
                "action": "ClearingOperationsService.pause_escrow_for_dispute",
                "params": {"escrow_ref": esc_ref, "dispute_note": "设备验收存在重大质量争议，申请仲裁"},
            },
        )
        assert pause_res["ok"], pause_res

        # 1) 行内经办详情页中「退回担保托管余款」按钮必须自动消失
        op_detail = srv.call_tool(
            "query_objects",
            {"session_id": sid_op, "entity": "ClearingEscrowHold", "where": {"escrow_ref": esc_ref}, "limit": 1},
        )["data"]["card"]
        op_actions = [a["action"] for a in op_detail["payload"]["available_actions"]]
        assert "ClearingOperationsService.refund_corporate_escrow" not in op_actions
        assert "ClearingOperationsService.resume_escrow_after_dispute" in op_actions

        # 2) 直接调用 dry_run 或 invoke 退回余款均被硬拦截（ESCROW_DISPUTE_PAUSED）
        bad_refund = srv.call_tool(
            "dry_run_action",
            {
                "session_id": sid_op,
                "action": "ClearingOperationsService.refund_corporate_escrow",
                "params": {"escrow_ref": esc_ref, "refund_amount": "100000.00", "reason": "未经裁决私自退款"},
            },
        )
        assert bad_refund["ok"] is False and bad_refund["error"] == "ESCROW_DISPUTE_PAUSED"

        # 3) 司法与税务协助执行岗先核验生效仲裁裁决文书，再经 dry_run 预演二次确认执行争议托管生效裁决退回 40 万 -> REFUNDED
        v_arb = srv.call_tool(
            "call_readonly_service",
            {
                "session_id": sid_jud,
                "service": "JudicialOrderVerifyApi",
                "operation": "verify_enforcement_order",
                "params": {
                    "enforcement_doc_no": "(2026)沪仲裁字第209号",
                    "issuing_authority": "上海国际经济贸易仲裁委员会",
                },
            },
        )["data"]["result"]
        assert v_arb["is_authentic"] is True and v_arb["verify_digest"].startswith("VERIFIED:")

        ruling_params = {
            "order_no": v_arb["order_no"],
            "issuing_authority": v_arb["issuing_authority"],
            "escrow_ref": esc_ref,
            "refund_amount": "400000.00",
            "verify_digest": v_arb["verify_digest"],
            "officer_actor_id": "organ:officer_sun",
            "ruling_note": "依据上海国际经济贸易仲裁委员会生效裁决退还买方全部托管资金",
        }
        dry_ruling = srv.call_tool(
            "dry_run_action",
            {
                "session_id": sid_jud,
                "action": "ClearingOperationsService.execute_escrow_dispute_ruling_refund",
                "params": ruling_params,
            },
        )
        assert dry_ruling["ok"], dry_ruling
        assert dry_ruling["data"]["card"]["payload"]["requires_confirm"] is True

        ruling_res = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_jud,
                "action": "ClearingOperationsService.execute_escrow_dispute_ruling_refund",
                "params": ruling_params,
                "expected_diff_hash": dry_ruling["data"]["result"]["diff_hash"],
            },
        )
        assert ruling_res["ok"], ruling_res
        wi_id = ruling_res["data"]["result"]["return_value"]["回执工单号"]

        # 孙法官签收裁决退回回执
        srv.call_tool("work_items", {"session_id": sid_sun, "op": "start", "item_id": wi_id})
        srv.call_tool(
            "work_items",
            {
                "session_id": sid_sun,
                "op": "complete",
                "item_id": wi_id,
                "resolution": "孙法官已签收裁决退回托管回执",
                "result_payload": {"acknowledged": True, "officer_note": "40 万元已退回付款方基本户"},
            },
        )
    finally:
        srv.session_manager.close_all()

    # 4) 持久化双世界同态对账 100% CORROBORATED
    rt_verify = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        hold = rt_verify.osdk(_actor("admin", "sys:chk")).objects(dom.ClearingEscrowHold).get(esc_ref)
        assert hold.status == "REFUNDED" and hold.refunded_amount == Decimal("400000.00")
        order = rt_verify.osdk(_actor("admin", "sys:chk")).objects(dom.JudicialEnforcementOrder).get("(2026)沪仲裁字第209号")
        assert order.status == "EXECUTED" and order.officer_ack_recorded is True
        rep = DifferentialFalsifier().evaluate(
            rt_verify, probe=build_reconciliation_probe(rt_verify), run_bfs_exploration=False, run_adversarial=False
        )
        assert rep.verdict == "CORROBORATED", f"Ruling refund reconciliation mismatch: {rep.counterexamples}"
    finally:
        rt_verify.close()


def test_p1_3_and_p2_2_chinese_labels_settled_unambiguous_and_account_columns(tmp_path: Path) -> None:
    """P1-3 & P2-2 回归：快捷办理与参数全中文、SETTLED 仅映射「已清算过账」、回执键名全中文、对公户关键余额列置前。"""
    db_file = tmp_path / "p1_3.sqlite3"
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "sessions.json")
    try:
        def _open(role: str, actor_id: str) -> str:
            r = srv.call_tool(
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
            assert r["ok"], r
            return r["data"]["session_id"]

        sid_onb = _open("AccountOnboardingRole", "human:onboarding_zhou")
        sid_op = _open("ClearingEscrowOperatorRole", "human:operator_chen")

        # 1) 开户运营岗快捷只读服务按钮纯中文，无 AttestationRegistryProtocol·verify_standing 与英文 subject_ref
        onb_card = srv.call_tool("get_role_handbook", {"session_id": sid_onb})["data"]["card"]
        ro_map = {f"{x['service']}.{x['operation']}": x for x in onb_card["payload"]["shortcuts"]["readonly_ops"]}
        att_op = ro_map["AttestationRegistryProtocol.verify_standing"]
        assert att_op["display_label"] == "核验企业工商存续状态"
        assert "AttestationRegistryProtocol" not in att_op["display_label"]
        assert att_op["input_schema"]["properties"]["subject_ref"]["description"] == "18位统一社会信用代码或标识"
        assert ro_map["BusinessRegistryDirectoryApi.list_registered_enterprises"]["display_label"] == "查询工商信用登记名录"

        # 2) StdClearingHouseService 所有参数均有中文描述（不再裸露 refund_amount 等英文名）
        for op_name, ospec in dom.cn_clearing_settlement.services["StdClearingHouseService"].operations.items():
            props = ospec.input_schema().get("properties", {})
            for pname, prop in props.items():
                desc = str(prop.get("description") or "")
                assert any("\u4e00" <= ch <= "\u9fff" for ch in desc), f"StdClearingHouseService.{op_name}.{pname} missing Chinese description"

        # 3) 对公账户开户预演：外发人行报备指令纯中文（基本存款账户 / 开户报备）且回执键 account_id 有中文标签
        v_hd = srv.call_tool(
            "call_readonly_service",
            {
                "session_id": sid_onb,
                "service": "AttestationRegistryProtocol",
                "operation": "verify_standing",
                "params": {"subject_ref": SEED_USCC_HUADONG},
            },
        )["data"]["result"]
        dry_open = srv.call_tool(
            "dry_run_action",
            {
                "session_id": sid_onb,
                "action": "ClearingOperationsService.open_corporate_account",
                "params": {
                    "org_id": "huadong_mfg",
                    "uscc": SEED_USCC_HUADONG,
                    "org_name": "华东智能制造股份有限公司",
                    "opening_balance": "1000000.00",
                    "standing_verified": True,
                    "standing_status": "good_standing",
                    "standing_verify_digest": v_hd["details"]["核验防伪摘要"],
                },
            },
        )["data"]["card"]["payload"]
        assert dry_open["return_field_labels"]["account_id"] == "对公清算账号"
        assert dry_open["return_field_labels"]["transfer_ref"] == "清算划转流水号"
        assert dry_open["return_field_labels"]["escrow_ref"] == "担保托管单号"
        assert dry_open["return_field_labels"]["release_id"] == "托管放款指令编号"
        assert dry_open["return_field_labels"]["order_no"] == "唯一协助执行文书号"
        assert dry_open["state_labels"]["SETTLED"] == "已清算过账"
        assert dry_open["state_labels"]["RELEASED_FULL"] == "已放款结清"
        assert dry_open["state_labels"]["APPROVED_RELEASED"] == "已复核放款"

        outbox_params = dry_open["staged_outbox"][0]["params"]
        assert outbox_params["account_type"] == "基本存款账户"
        assert outbox_params["filing_kind"] == "开户报备"

        # 4) 对公账户列表前 8 列优先呈现三类核心余额及「人民币」币种映射，防止 1440px 屏幕下核心余额被裁切
        tbl_card = srv.call_tool(
            "query_objects",
            {"session_id": sid_onb, "entity": "ClearingAccount", "view": "table"},
        )["data"]["card"]["payload"]
        col_names = [c["name"] for c in tbl_card["columns"]]
        assert col_names[:8] == [
            "account_id",
            "status",
            "org_name",
            "account_type",
            "available_balance",
            "escrow_locked_balance",
            "judicial_frozen_balance",
            "currency",
        ]
        ccy_col = next(c for c in tbl_card["columns"] if c["name"] == "currency")
        assert ccy_col["choice_labels"] == {"CNY": "人民币"}
        assert sid_op  # session opened cleanly
    finally:
        srv.session_manager.close_all()


def test_meta_auditor_coverage_gaps_freeze_unfreeze_close_and_full_escrow_release(tmp_path: Path) -> None:
    """补齐 Meta-Auditor X 光盲区：账户风控冻结/冻结禁划/解冻/冻后销户、托管全额放款结清、政策废止。"""
    db_file = tmp_path / "gaps.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        onboarding = rt.osdk(_actor("AccountOnboardingRole", "human:onboarding_zhou"))
        operator = rt.osdk(_actor("ClearingEscrowOperatorRole", "human:operator_chen"))
        reviewer = rt.osdk(_actor("ClearingReviewReversalRole", "human:reviewer_wang"))
        aml = rt.osdk(_actor("AmlComplianceRole", "human:aml_lin"))

        acc_a = _open_verified(
            onboarding,
            org_id="huadong_mfg",
            uscc=SEED_USCC_HUADONG,
            org_name="华东智能制造股份有限公司",
            opening_balance=Decimal("500000.00"),
        )
        acc_b = _open_verified(
            onboarding,
            org_id="jiangnan_equip",
            uscc=SEED_USCC_JIANGNAN,
            org_name="江南精密装备有限公司",
            opening_balance=Decimal("0.00"),
        )
        acc_idle = _open_verified(
            onboarding,
            org_id="huadong_mfg",
            uscc=SEED_USCC_HUADONG,
            org_name="华东智能制造股份有限公司",
            opening_balance=Decimal("0.00"),
            account_type="GENERAL",
        )

        # 1) 账户风控止付冻结 -> 冻结期严禁划转 -> 解冻恢复正常启用
        onboarding.services.invoke(
            dom.ClearingOperationsService,
            "freeze_account_risk",
            account_id=acc_a,
            reason="交易对手涉案临时止付排查",
        )
        assert onboarding.objects(dom.ClearingAccount).get(acc_a).status == "FROZEN"

        with pytest.raises(InvariantError) as exc_frz:
            operator.services.invoke(
                dom.ClearingOperationsService,
                "submit_internal_transfer",
                from_account_id=acc_a,
                to_account_id=acc_b,
                amount=Decimal("10000.00"),
                purpose="冻结期试探划转",
            )
        assert exc_frz.value.code == "ACCOUNT_NOT_ACTIVE"

        onboarding.services.invoke(
            dom.ClearingOperationsService,
            "unfreeze_account_risk",
            account_id=acc_a,
            reason="经排查排除风险恢复启用",
        )
        assert onboarding.objects(dom.ClearingAccount).get(acc_a).status == "ACTIVE"

        # 2) 风控止付冻结态零余额账户直接销户（FROZEN -> CLOSED）
        onboarding.services.invoke(
            dom.ClearingOperationsService,
            "freeze_account_risk",
            account_id=acc_idle,
            reason="长期不动户冻结待销",
        )
        onboarding.services.invoke(
            dom.ClearingOperationsService,
            "close_corporate_account",
            account_id=acc_idle,
            reason="冻结零余额不动户销户",
        )
        assert onboarding.objects(dom.ClearingAccount).get(acc_idle).status == "CLOSED"

        # 3) 担保托管全额放款结清（LOCKED -> RELEASED_FULL）
        esc_ref = operator.services.invoke(
            dom.ClearingOperationsService,
            "lock_corporate_escrow",
            payer_account_id=acc_a,
            payee_account_id=acc_b,
            commitment_ref="CONT-FULL-REL",
            deposit_receipt_no="BZ-FULL-REL-01",
            amount=Decimal("200000.00"),
        ).return_value["escrow_ref"]
        rel_id = operator.services.invoke(
            dom.ClearingOperationsService,
            "submit_escrow_release",
            escrow_ref=esc_ref,
            claim_amount=Decimal("200000.00"),
            delivery_proof_ref="POD-FULL-REL-01",
        ).return_value["release_id"]
        reviewer.services.invoke(dom.ClearingOperationsService, "approve_escrow_release", release_id=rel_id)
        assert operator.objects(dom.ClearingEscrowHold).get(esc_ref).status == "RELEASED_FULL"
        assert reviewer.objects(dom.EscrowReleaseInstruction).get(rel_id).status == "APPROVED_RELEASED"

        # 4) 风控政策发布 -> 废止（ACTIVE -> RETIRED）
        pol_id = aml.services.invoke(
            dom.ClearingOperationsService,
            "create_risk_policy",
            policy_name="阶段性风控政策",
            aml_large_threshold=Decimal("500000.00"),
        ).return_value["policy_id"]
        aml.services.invoke(dom.ClearingOperationsService, "activate_risk_policy", policy_id=pol_id)
        aml.services.invoke(dom.ClearingOperationsService, "retire_risk_policy", policy_id=pol_id)
        assert aml.objects(dom.ClearingRiskPolicy).get(pol_id).status == "RETIRED"

        # 5) 最终双世界对账 100% CORROBORATED
        rep = DifferentialFalsifier().evaluate(
            rt, probe=build_reconciliation_probe(rt), run_bfs_exploration=False, run_adversarial=False
        )
        assert rep.verdict == "CORROBORATED", f"Coverage gap test mismatch: {rep.counterexamples}"
    finally:
        rt.close()
