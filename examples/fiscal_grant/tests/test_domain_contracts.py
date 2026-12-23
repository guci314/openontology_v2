"""政府财政专项资金领域纯 PIM 契约、法定红线、暗标双人开标、实名回避与二道防线职责分离回归套件。"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
import json
from pathlib import Path
import subprocess
import sys

import pytest

from examples.fiscal_grant.domain.fiscal_grant_domain import (
    BudgetLedger,
    DEFAULT_AGENCY_ORG,
    ExpertAssignment,
    ExpertRecusalWorkItem,
    ExpertScore,
    GrantPolicy,
    GrantService,
    OpenedBid,
    PaymentInstruction,
    PaymentReviewWorkItem,
    PublicPortal,
    RecoveryCase,
    SealedBid,
    TenderProject,
    fiscal_grant,
)
from openontology import Actor
from openontology.errors import (
    InvariantError,
    PermissionDeniedError,
    SideChannelViolationError,
)
from openontology.runtime.engine import OntologyRuntime
from openontology.runtime.falsifier import DifferentialFalsifier

DOMAIN_FILE = Path(__file__).resolve().parent.parent / "domain" / "fiscal_grant_domain.py"
AGENCY_RLS = {"agency_org": DEFAULT_AGENCY_ORG}

EXPERT_ROSTER: tuple[tuple[str, str], ...] = (
    ("孙教授", "organ:expert_sun"),
    ("吴专家", "organ:expert_wu"),
    ("张高工", "organ:expert_zhang"),
    ("陈高工", "organ:expert_chen"),
    ("林教授", "organ:expert_lin"),
    ("何研究员", "organ:expert_he"),
    ("高教授", "organ:expert_gao"),
)


def _actor(role: str, actor_id: str | None = None, *, agency: str | None = DEFAULT_AGENCY_ORG) -> Actor:
    rls = {"agency_org": agency} if agency is not None else {}
    return Actor(actor_id=actor_id or f"test:{role}", role=role, rls_tags=rls)


def _clear_and_score_expert(
    rt: OntologyRuntime,
    *,
    organizer: Any,
    compliance: Any,
    proj_id: str,
    assignment_id: str,
    expert_id: str,
    expert_actor_id: str,
    score: Decimal = Decimal("92.00"),
) -> str:
    """让指定实名专家本人完成回避声明签报、经合规岗核销并由评审组织岗录入有效评分。"""
    rec_id = organizer.services.invoke(
        GrantService,
        "create_recusal_workitem",
        assignment_id=assignment_id,
        assignee_actor_id=expert_actor_id,
    ).return_value["item_id"]
    exp_sdk = rt.osdk(Actor(actor_id=expert_actor_id, role="ExpertTerminal", rls_tags=AGENCY_RLS))
    exp_sdk.work_items.start(rec_id)
    exp_sdk.work_items.complete(
        rec_id,
        resolution="经本人自查与申报单位无利害关系",
        result_payload={"declared_clear": True, "relation_hit": False, "relation_note": "自查清白"},
    )
    compliance.services.invoke(GrantService, "apply_recusal_receipt", item_id=rec_id)
    return organizer.services.invoke(
        GrantService,
        "record_score",
        proj_id=proj_id,
        expert_id=expert_id,
        score=score,
    ).return_value["score_id"]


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
                "'eav_violations': s.eav_violations, 'adversarial_escapes': s.adversarial_escapes, "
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
    assert not snap["eav_violations"], f"EAV violations: {snap['eav_violations']}"
    assert snap["adversarial_escapes"] == 0
    assert snap["dirty_external_writes"] == 0
    assert snap["passed"]


def test_differential_falsifier_zero_unauthorized_escapes() -> None:
    rt = OntologyRuntime(fiscal_grant, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        rep = DifferentialFalsifier(max_bfs_waves=2, max_bfs_steps=25).evaluate(
            rt, run_bfs_exploration=True, run_adversarial=True
        )
        assert rep.adversarial_escapes == 0
        assert rep.dirty_external_writes == 0
        assert not [ce for ce in rep.counterexamples if ce.severity == "P0"]
    finally:
        rt.close()


def test_policy_statutory_floor_immutability_and_retire() -> None:
    """ATK-01 永久回归：法定专家人数、单笔上限与配套比例受红线约束，且政策生效后永久锁定防篡改。"""
    rt = OntologyRuntime(fiscal_grant, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        policy_admin = rt.osdk(_actor("PolicyAdminRole"))
        acceptance = rt.osdk(_actor("AcceptanceRole"))

        with pytest.raises(InvariantError) as exc_floor:
            policy_admin.services.invoke(GrantService, "create_policy", name="低门槛违规政策", min_experts=3)
        assert exc_floor.value.code == "POLICY_MIN_EXPERTS_FLOOR"

        with pytest.raises(InvariantError) as exc_parity:
            policy_admin.services.invoke(GrantService, "create_policy", name="偶数专家政策", min_experts=6)
        assert exc_parity.value.code == "POLICY_EXPERTS_PARITY"

        with pytest.raises(InvariantError) as exc_ratio:
            policy_admin.services.invoke(
                GrantService, "create_policy", name="非法配套比例", matching_ratio=Decimal("1.00")
            )
        assert exc_ratio.value.code == "POLICY_MATCHING_RATIO_INVALID"

        pol_id = policy_admin.services.invoke(
            GrantService,
            "create_policy",
            name="2026年市级产业升级专项政策",
            min_experts=5,
            max_single_payment=Decimal("5000000.00"),
            matching_ratio=Decimal("0.30"),
        ).return_value["policy_id"]

        # 草稿期可修订参数
        policy_admin.services.invoke(
            GrantService,
            "update_threshold",
            policy_id=pol_id,
            min_experts=5,
            max_single_payment=Decimal("4000000.00"),
            matching_ratio=Decimal("0.30"),
        )

        # 草稿政策不可用于立项申报
        with pytest.raises(InvariantError) as exc_draft:
            acceptance.services.invoke(
                GrantService,
                "create_project",
                policy_id=pol_id,
                applicant_org="某市智能制造有限公司",
                title="草稿政策测试项目",
                requested_amount=Decimal("2000000.00"),
                matching_amount=Decimal("1000000.00"),
            )
        assert exc_draft.value.code == "POLICY_NOT_EFFECTIVE"

        # 发布生效后参数永久锁定（防 ATK-01 溯及篡改）
        policy_admin.services.invoke(GrantService, "publish_policy", policy_id=pol_id)
        with pytest.raises(InvariantError) as exc_locked:
            policy_admin.services.invoke(
                GrantService,
                "update_threshold",
                policy_id=pol_id,
                min_experts=5,
                max_single_payment=Decimal("999999999.99"),
            )
        assert exc_locked.value.code == "POLICY_THRESHOLD_LOCKED"

        # 在途项目登记后政策废止：在途项目仍可依法受理，但新建项目严禁继续引用已废止政策
        in_flight_proj = acceptance.services.invoke(
            GrantService,
            "create_project",
            policy_id=pol_id,
            applicant_org="某市智能制造有限公司",
            title="废止前在途立项项目",
            requested_amount=Decimal("2000000.00"),
            matching_amount=Decimal("1000000.00"),
        ).return_value["proj_id"]

        policy_admin.services.invoke(GrantService, "retire_policy", policy_id=pol_id)
        acceptance.services.invoke(GrantService, "accept_project", proj_id=in_flight_proj)
        assert acceptance.objects(TenderProject).get(in_flight_proj).status == "ACCEPTED"

        with pytest.raises(InvariantError) as exc_ret_lock:
            policy_admin.services.invoke(
                GrantService,
                "update_threshold",
                policy_id=pol_id,
                min_experts=7,
                max_single_payment=Decimal("5000000.00"),
            )
        assert exc_ret_lock.value.code == "POLICY_THRESHOLD_LOCKED"
        with pytest.raises(InvariantError) as exc_ret_use:
            acceptance.services.invoke(
                GrantService,
                "create_project",
                policy_id=pol_id,
                applicant_org="某市智能制造有限公司",
                title="废止政策新建项目",
                requested_amount=Decimal("2000000.00"),
                matching_amount=Decimal("1000000.00"),
            )
        assert exc_ret_use.value.code == "POLICY_NOT_EFFECTIVE"
    finally:
        rt.close()


def test_matching_ratio_statutory_enforcement_and_reject() -> None:
    """exam_04 回归：政策声明的法定配套比例在初审受理中真实强校验。"""
    rt = OntologyRuntime(fiscal_grant, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        policy_admin = rt.osdk(_actor("PolicyAdminRole"))
        acceptance = rt.osdk(_actor("AcceptanceRole"))

        pol_id = policy_admin.services.invoke(
            GrantService,
            "create_policy",
            name="学前教育普惠专项政策",
            min_experts=5,
            max_single_payment=Decimal("8000000.00"),
            matching_ratio=Decimal("0.30"),
        ).return_value["policy_id"]
        policy_admin.services.invoke(GrantService, "publish_policy", policy_id=pol_id)

        # 配套仅 20% (< 30%) -> 受理硬拦截，退回成功
        p_bad = acceptance.services.invoke(
            GrantService,
            "create_project",
            policy_id=pol_id,
            applicant_org="某县教育局",
            title="配套不足申报项目",
            requested_amount=Decimal("8000000.00"),
            matching_amount=Decimal("2000000.00"),
        ).return_value["proj_id"]
        with pytest.raises(InvariantError) as exc_mr:
            acceptance.services.invoke(GrantService, "accept_project", proj_id=p_bad)
        assert exc_mr.value.code == "MATCHING_RATIO_INSUFFICIENT"
        acceptance.services.invoke(GrantService, "reject_project", proj_id=p_bad, reason="配套资金比例不足30%")
        assert acceptance.objects(TenderProject).get(p_bad).status == "REJECTED"

        # 配套 40% (>= 30%) -> 初审通过
        p_ok = acceptance.services.invoke(
            GrantService,
            "create_project",
            policy_id=pol_id,
            applicant_org="某县教育局",
            title="学前教育普惠专项项目",
            requested_amount=Decimal("6000000.00"),
            matching_amount=Decimal("4000000.00"),
        ).return_value["proj_id"]
        acceptance.services.invoke(GrantService, "accept_project", proj_id=p_ok)
        assert acceptance.objects(TenderProject).get(p_ok).status == "ACCEPTED"
    finally:
        rt.close()


def test_dual_authorization_bid_opening_blocks_single_user_and_fake_token() -> None:
    """R1-P1#3 永久回归：暗标解封取消明文默认预填，必须经合规岗独立监标授权且口令一致方可双人解封。"""
    aspec = fiscal_grant.actions["GrantService.open_bids"]
    dual_field = aspec.params_model.model_fields["dual_token"]
    assert dual_field.is_required(), "open_bids.dual_token 不得预填默认明文令牌"

    rt = OntologyRuntime(fiscal_grant, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        policy_admin = rt.osdk(_actor("PolicyAdminRole"))
        acceptance = rt.osdk(_actor("AcceptanceRole"))
        organizer = rt.osdk(_actor("ReviewOrganizerRole", actor_id="human:organizer_chen"))
        compliance = rt.osdk(_actor("ComplianceRole", actor_id="human:compliance_lin"))

        pol_id = policy_admin.services.invoke(GrantService, "create_policy", name="暗标双人解封政策").return_value["policy_id"]
        policy_admin.services.invoke(GrantService, "publish_policy", policy_id=pol_id)
        proj_id = acceptance.services.invoke(
            GrantService,
            "create_project",
            policy_id=pol_id,
            applicant_org="市新能源公交集团有限公司",
            title="纯电动公交充换电基础设施升级专项",
            requested_amount=Decimal("8000000.00"),
            matching_amount=Decimal("4000000.00"),
        ).return_value["proj_id"]
        acceptance.services.invoke(GrantService, "accept_project", proj_id=proj_id)
        organizer.services.invoke(
            GrantService,
            "seal_bid",
            proj_id=proj_id,
            submitter_org="市新能源公交集团有限公司",
            quote_amount=Decimal("7600000.00"),
        )

        # 1) 未获合规监标授权时，单人填任意假字符或旧默认值均被硬拦截
        for fake in ("SINGLE-USER-FAKE", "DUAL-FISCAL-OK"):
            with pytest.raises(InvariantError) as exc_unauth:
                organizer.services.invoke(GrantService, "open_bids", proj_id=proj_id, dual_token=fake)
            assert exc_unauth.value.code == "DUAL_AUTH_NOT_GRANTED"

        # 2) 一线评审组织岗无权越权自签监标授权
        with pytest.raises(PermissionDeniedError):
            organizer.services.invoke(
                GrantService,
                "authorize_bid_opening",
                proj_id=proj_id,
                supervisor_token="SELF-SIGN-9999",
            )

        # 3) 合规监标岗输入弱口令(<8位)被拦截
        with pytest.raises(InvariantError) as exc_weak:
            compliance.services.invoke(
                GrantService,
                "authorize_bid_opening",
                proj_id=proj_id,
                supervisor_token="12345",
            )
        assert exc_weak.value.code == "SUPERVISOR_TOKEN_WEAK"

        # 4) 合规监标岗签发强口令后，摘要强制脱敏不可窥探，且伪造口令被硬拦截
        compliance.services.invoke(
            GrantService,
            "authorize_bid_opening",
            proj_id=proj_id,
            supervisor_token="SUP-FISCAL-2026-88",
        )
        proj_view = organizer.objects(TenderProject).get(proj_id)
        assert proj_view.opening_auth_status == "AUTHORIZED"
        assert proj_view.opening_auth_hash == "***"

        with pytest.raises(InvariantError) as exc_bad:
            organizer.services.invoke(GrantService, "open_bids", proj_id=proj_id, dual_token="SINGLE-USER-FAKE")
        assert exc_bad.value.code == "DUAL_TOKEN_INVALID"

        # 5) 同一自然人账号即使换岗也禁止自签自解
        same_actor_org = rt.osdk(_actor("ReviewOrganizerRole", actor_id="human:compliance_lin"))
        with pytest.raises(InvariantError) as exc_same:
            same_actor_org.services.invoke(GrantService, "open_bids", proj_id=proj_id, dual_token="SUP-FISCAL-2026-88")
        assert exc_same.value.code == "DUAL_OPEN_SAME_ACTOR"

        # 6) 真实双人会签口令一致 -> 原子解封成功并一次性销毁授权摘要
        open_res = organizer.services.invoke(
            GrantService, "open_bids", proj_id=proj_id, dual_token="SUP-FISCAL-2026-88"
        ).return_value
        assert len(open_res["已解封开标记录"]) == 1
        assert organizer.objects(TenderProject).get(proj_id).status == "REVIEWING"
        assert organizer.objects(TenderProject).get(proj_id).opening_auth_status == "CONSUMED"
        admin_sdk = rt.osdk(Actor(actor_id="admin:audit", role="admin", unmasked=True))
        assert admin_sdk.objects(TenderProject).get(proj_id).opening_auth_hash is None
    finally:
        rt.close()


def test_quorum_requires_all_five_experts_cleared_and_scored_plus_realname_binding() -> None:
    """R1-P1#1 & R1-P1#2 永久回归：全员 5 名单数专家须本人实名核销回避并独立评分，严禁挂名凑数与跨人代签。"""
    rt = OntologyRuntime(fiscal_grant, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        policy_admin = rt.osdk(_actor("PolicyAdminRole"))
        acceptance = rt.osdk(_actor("AcceptanceRole"))
        organizer = rt.osdk(_actor("ReviewOrganizerRole", actor_id="human:organizer_chen"))
        approval = rt.osdk(_actor("ApprovalRole", actor_id="human:approval_zhou"))
        compliance = rt.osdk(_actor("ComplianceRole", actor_id="human:compliance_lin"))

        pol_id = policy_admin.services.invoke(GrantService, "create_policy", name="法定全员评分与实名回避政策").return_value["policy_id"]
        policy_admin.services.invoke(GrantService, "publish_policy", policy_id=pol_id)
        proj_id = acceptance.services.invoke(
            GrantService,
            "create_project",
            policy_id=pol_id,
            applicant_org="某市交通局",
            title="智慧公交调度专项",
            requested_amount=Decimal("5000000.00"),
            matching_amount=Decimal("2500000.00"),
        ).return_value["proj_id"]
        acceptance.services.invoke(GrantService, "accept_project", proj_id=proj_id)
        organizer.services.invoke(
            GrantService, "seal_bid", proj_id=proj_id, submitter_org="某市交通局", quote_amount=Decimal("5000000.00")
        )
        compliance.services.invoke(GrantService, "authorize_bid_opening", proj_id=proj_id, supervisor_token="AUTH-QUORUM-2026")
        organizer.services.invoke(GrantService, "open_bids", proj_id=proj_id, dual_token="AUTH-QUORUM-2026")

        # 内部财政岗位人员严禁充当外部独立评审专家
        with pytest.raises(InvariantError) as exc_internal:
            organizer.services.invoke(
                GrantService,
                "invite_expert",
                proj_id=proj_id,
                expert_id="周明华",
                expert_actor_id="human:approval_zhou",
            )
        assert exc_internal.value.code == "EXPERT_ACTOR_NOT_EXTERNAL"

        # 邀请并确认 5 名独立实名专家
        ea_map: dict[str, tuple[str, str]] = {}
        for exp_name, exp_actor in EXPERT_ROSTER[:5]:
            ea_id = organizer.services.invoke(
                GrantService,
                "invite_expert",
                proj_id=proj_id,
                expert_id=exp_name,
                expert_actor_id=exp_actor,
            ).return_value["assignment_id"]
            organizer.services.invoke(GrantService, "accept_expert_invitation", assignment_id=ea_id)
            ea_map[exp_name] = (ea_id, exp_actor)

        # 严禁同一实名账号冒充另一名专家挂名凑数
        with pytest.raises(InvariantError) as exc_dup_actor:
            organizer.services.invoke(
                GrantService,
                "invite_expert",
                proj_id=proj_id,
                expert_id="何研究员",
                expert_actor_id="organ:expert_wu",
            )
        assert exc_dup_actor.value.code == "DUPLICATE_EXPERT_ACTOR"

        # 严禁将孙教授的实名回避待办派发给吴专家代签！
        ea_sun_id, _ = ea_map["孙教授"]
        with pytest.raises(InvariantError) as exc_cross_assign:
            organizer.services.invoke(
                GrantService,
                "create_recusal_workitem",
                assignment_id=ea_sun_id,
                assignee_actor_id="organ:expert_wu",
            )
        assert exc_cross_assign.value.code == "EXPERT_ACTOR_MISMATCH"

        # 仅 1 名专家完成回避核销并评分（其余 4 人挂名凑数）-> 批复被 RECUSAL_QUORUM_INSUFFICIENT 坚决拦截！
        _clear_and_score_expert(
            rt,
            organizer=organizer,
            compliance=compliance,
            proj_id=proj_id,
            assignment_id=ea_sun_id,
            expert_id="孙教授",
            expert_actor_id="organ:expert_sun",
            score=Decimal("93.00"),
        )
        with pytest.raises(InvariantError) as exc_rec_quorum:
            approval.services.invoke(GrantService, "approve_project", proj_id=proj_id, approved_amount=Decimal("5000000.00"))
        assert exc_rec_quorum.value.code == "RECUSAL_QUORUM_INSUFFICIENT"

        # 其余 4 名专家全员完成实名回避核销，但仅其中 3 人评分（共 4/5 评分）-> 被 SCORE_QUORUM_INSUFFICIENT 拦截！
        for exp_name, exp_actor in EXPERT_ROSTER[1:5]:
            ea_i, _ = ea_map[exp_name]
            rec_i = organizer.services.invoke(
                GrantService,
                "create_recusal_workitem",
                assignment_id=ea_i,
                assignee_actor_id=exp_actor,
            ).return_value["item_id"]
            exp_sdk = rt.osdk(Actor(actor_id=exp_actor, role="ExpertTerminal", rls_tags=AGENCY_RLS))
            exp_sdk.work_items.start(rec_i)
            exp_sdk.work_items.complete(
                rec_i,
                resolution="无利害关系",
                result_payload={"declared_clear": True, "relation_hit": False, "relation_note": "自查清白"},
            )
            compliance.services.invoke(GrantService, "apply_recusal_receipt", item_id=rec_i)

        for exp_name, _ in EXPERT_ROSTER[1:4]:
            organizer.services.invoke(
                GrantService, "record_score", proj_id=proj_id, expert_id=exp_name, score=Decimal("90.00")
            )
        with pytest.raises(InvariantError) as exc_score_quorum:
            approval.services.invoke(GrantService, "approve_project", proj_id=proj_id, approved_amount=Decimal("5000000.00"))
        assert exc_score_quorum.value.code == "SCORE_QUORUM_INSUFFICIENT"

        # 第 5 名已核销专家提交独立评分 -> 批复与公示放行成功！
        sc5_id = organizer.services.invoke(
            GrantService, "record_score", proj_id=proj_id, expert_id="林教授", score=Decimal("91.50")
        ).return_value["score_id"]
        approval.services.invoke(GrantService, "approve_project", proj_id=proj_id, approved_amount=Decimal("5000000.00"))
        approval.services.invoke(GrantService, "publish_project", proj_id=proj_id)
        assert approval.objects(TenderProject).get(proj_id).status == "PUBLISHED"

        # 合规岗作废第 5 条评分 -> 有效评分跌至 4 条 -> 自动触发合规暂停！
        compliance.services.invoke(GrantService, "void_score", score_id=sc5_id, reason="评分明细核验异常作废")
        assert compliance.objects(TenderProject).get(proj_id).status == "SUSPENDED"
        with pytest.raises(InvariantError) as exc_res_fail:
            compliance.services.invoke(GrantService, "resume_project", proj_id=proj_id, conclusion="尝试未补评分恢复")
        assert exc_res_fail.value.code == "SCORE_QUORUM_INSUFFICIENT"

        # 暂停状态下补录有效评分恢复满额 5 票 -> 解除暂停恢复公示成功！
        organizer.services.invoke(
            GrantService, "record_score", proj_id=proj_id, expert_id="林教授", score=Decimal("92.00")
        )
        compliance.services.invoke(GrantService, "resume_project", proj_id=proj_id, conclusion="已复评补足法定有效票数")
        assert compliance.objects(TenderProject).get(proj_id).status == "PUBLISHED"
    finally:
        rt.close()


def test_full_lifecycle_dark_bid_recusal_payment_freeze_recovery_and_sod() -> None:
    """全生命周期合同、暗标脱敏隔离、专家实名回避、二道防线合规与制单复核/结项分离综合回归。"""
    rt = OntologyRuntime(fiscal_grant, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        policy_admin = rt.osdk(_actor("PolicyAdminRole"))
        acceptance = rt.osdk(_actor("AcceptanceRole"))
        organizer = rt.osdk(_actor("ReviewOrganizerRole", actor_id="human:organizer_chen"))
        approval = rt.osdk(_actor("ApprovalRole", actor_id="human:approval_zhou"))
        maker = rt.osdk(_actor("TreasuryMakerRole", actor_id="human:maker_li"))
        reviewer = rt.osdk(_actor("TreasuryReviewerRole", actor_id="human:reviewer_wang"))
        perf = rt.osdk(_actor("PerformanceRole", actor_id="human:perf_liu"))
        recovery = rt.osdk(_actor("RecoveryRole", actor_id="human:recovery_zheng"))
        compliance = rt.osdk(_actor("ComplianceRole", actor_id="human:compliance_lin"))
        outsider = rt.osdk(_actor("ReviewOrganizerRole", actor_id="outsider:x", agency="外部无关单位"))
        pub = rt.osdk(Actor(actor_id="public:citizen", role="__public__"))

        pol_id = policy_admin.services.invoke(
            GrantService,
            "create_policy",
            name="环保与节能专项资金政策",
            min_experts=5,
            max_single_payment=Decimal("3000000.00"),
            matching_ratio=Decimal("0.30"),
        ).return_value["policy_id"]
        policy_admin.services.invoke(GrantService, "publish_policy", policy_id=pol_id)

        proj_id = acceptance.services.invoke(
            GrantService,
            "create_project",
            policy_id=pol_id,
            applicant_org="某市环保局",
            title="流域水环境综合治理专项",
            requested_amount=Decimal("5000000.00"),
            matching_amount=Decimal("2500000.00"),
            payee_account="某市环保局-专户001",
        ).return_value["proj_id"]
        acceptance.services.invoke(GrantService, "accept_project", proj_id=proj_id)

        # 未公示项目不对公众可见且零英文键名
        assert pub.services.invoke(PublicPortal, "list_public_projects") == []
        q_unpub = pub.services.invoke(PublicPortal, "query_project", proj_id=proj_id)
        assert q_unpub["是否已公开公示"] is False
        assert "found" not in q_unpub

        # 暗标双层隔离：脱敏 + RLS + 防侧信道 + 禁重封
        organizer.services.invoke(
            GrantService, "seal_bid", proj_id=proj_id, submitter_org="某市环保局", quote_amount=Decimal("5000000.00")
        )
        with pytest.raises(InvariantError) as exc_dup_sb:
            organizer.services.invoke(
                GrantService, "seal_bid", proj_id=proj_id, submitter_org="某市环保局", quote_amount=Decimal("4900000.00")
            )
        assert exc_dup_sb.value.code == "DUPLICATE_SEALED_BID"

        sealed_rows = organizer.objects(SealedBid).filter(proj_id=proj_id)
        assert len(sealed_rows) == 1 and sealed_rows[0].sealed_payload == "***"
        assert outsider.objects(SealedBid).filter(proj_id=proj_id) == []
        with pytest.raises(SideChannelViolationError):
            organizer.objects(SealedBid).where(sealed_payload__contains="环保").all()
        with pytest.raises(SideChannelViolationError):
            organizer.objects(SealedBid).order_by("sealed_payload").all()

        # 双人监标授权与原子解封
        with pytest.raises(InvariantError) as exc_tok:
            organizer.services.invoke(GrantService, "open_bids", proj_id=proj_id, dual_token="  ")
        assert exc_tok.value.code == "DUAL_TOKEN_REQUIRED"
        compliance.services.invoke(GrantService, "authorize_bid_opening", proj_id=proj_id, supervisor_token="DUAL-2026-01")
        organizer.services.invoke(GrantService, "open_bids", proj_id=proj_id, dual_token="DUAL-2026-01")
        assert len(organizer.objects(OpenedBid).filter(proj_id=proj_id)) == 1

        # 伪造未在册专家打分硬拦截（防 ATK-01）
        with pytest.raises(InvariantError) as exc_fake:
            organizer.services.invoke(
                GrantService, "record_score", proj_id=proj_id, expert_id="EXP-FAKE-01", score=Decimal("95.00")
            )
        assert exc_fake.value.code == "EXPERT_NOT_ACCEPTED"

        # 专家抽取、拒单改派与 5 人在岗
        ea_dec = organizer.services.invoke(
            GrantService, "invite_expert", proj_id=proj_id, expert_id="高教授", expert_actor_id="organ:expert_gao"
        ).return_value["assignment_id"]
        organizer.services.invoke(GrantService, "decline_expert_invitation", assignment_id=ea_dec, reason="出差无法参评")
        ea_sun = organizer.services.invoke(
            GrantService,
            "reassign_expert",
            assignment_id=ea_dec,
            new_expert_id="孙教授",
            new_expert_actor_id="organ:expert_sun",
            reason="替补拒单专家",
        ).return_value["替补专家抽取编号"]
        organizer.services.invoke(GrantService, "accept_expert_invitation", assignment_id=ea_sun)

        # 未办结回避声明打分硬拦截（防 ATK-01）
        with pytest.raises(InvariantError) as exc_rec_req:
            organizer.services.invoke(
                GrantService, "record_score", proj_id=proj_id, expert_id="孙教授", score=Decimal("92.00")
            )
        assert exc_rec_req.value.code == "RECUSAL_WORKITEM_REQUIRED"

        # 定向派发回避待办，验证个人实名隔离：吴专家不可代签孙教授的待办！
        rec_id = organizer.services.invoke(
            GrantService, "create_recusal_workitem", assignment_id=ea_sun, assignee_actor_id="organ:expert_sun"
        ).return_value["item_id"]
        expert_wu = rt.osdk(Actor(actor_id="organ:expert_wu", role="ExpertTerminal", rls_tags=AGENCY_RLS))
        expert_sun = rt.osdk(Actor(actor_id="organ:expert_sun", role="ExpertTerminal", rls_tags=AGENCY_RLS))
        with pytest.raises(PermissionDeniedError):
            expert_wu.work_items.start(rec_id)

        expert_sun.work_items.start(rec_id)
        expert_sun.work_items.complete(
            rec_id,
            resolution="无利害关系",
            result_payload={"declared_clear": True, "relation_hit": False, "relation_note": "自查清白"},
        )
        # 一线评审组织岗无权越权核销回避回执，必须由二道防线合规岗核销
        with pytest.raises(PermissionDeniedError):
            organizer.services.invoke(GrantService, "apply_recusal_receipt", item_id=rec_id)
        compliance.services.invoke(GrantService, "apply_recusal_receipt", item_id=rec_id)

        organizer.services.invoke(
            GrantService, "record_score", proj_id=proj_id, expert_id="孙教授", score=Decimal("93.50")
        )
        with pytest.raises(InvariantError) as exc_dup_sc:
            organizer.services.invoke(
                GrantService, "record_score", proj_id=proj_id, expert_id="孙教授", score=Decimal("94.00")
            )
        assert exc_dup_sc.value.code == "DUPLICATE_EXPERT_SCORE"

        # 仅 1 名在岗专家 (< 5) -> 批复硬拦截
        with pytest.raises(InvariantError) as exc_q:
            approval.services.invoke(
                GrantService, "approve_project", proj_id=proj_id, approved_amount=Decimal("5000000.00")
            )
        assert exc_q.value.code == "EXPERT_INSUFFICIENT"

        # 补足至 5 名在岗实名专家，且全部完成本人回避核销与独立评分
        ea_zhang = ""
        for exp_name, exp_actor in (
            ("吴专家", "organ:expert_wu"),
            ("张高工", "organ:expert_zhang"),
            ("陈高工", "organ:expert_chen"),
            ("林教授", "organ:expert_lin"),
        ):
            ea_i = organizer.services.invoke(
                GrantService, "invite_expert", proj_id=proj_id, expert_id=exp_name, expert_actor_id=exp_actor
            ).return_value["assignment_id"]
            organizer.services.invoke(GrantService, "accept_expert_invitation", assignment_id=ea_i)
            _clear_and_score_expert(
                rt,
                organizer=organizer,
                compliance=compliance,
                proj_id=proj_id,
                assignment_id=ea_i,
                expert_id=exp_name,
                expert_actor_id=exp_actor,
                score=Decimal("91.00"),
            )
            if exp_name == "张高工":
                ea_zhang = ea_i

        # 批复金额超过申报额 -> 硬拦截
        with pytest.raises(InvariantError) as exc_ex_req:
            approval.services.invoke(
                GrantService, "approve_project", proj_id=proj_id, approved_amount=Decimal("5500000.00")
            )
        assert exc_ex_req.value.code == "APPROVED_EXCEEDS_REQUESTED"

        # 正常批复 500 万并公示
        approval.services.invoke(
            GrantService, "approve_project", proj_id=proj_id, approved_amount=Decimal("5000000.00")
        )
        approval.services.invoke(GrantService, "publish_project", proj_id=proj_id)
        assert len(pub.services.invoke(PublicPortal, "list_public_projects")) == 1
        assert approval.objects(TenderProject).get(proj_id).version_no == "V2"

        # exam_02 回归：合规岗查实张高工存在隐藏利害关系 -> 退席、评分作废、自动合规暂停！
        dq_res = compliance.services.invoke(
            GrantService,
            "disqualify_expert_conflict",
            proj_id=proj_id,
            expert_id="张高工",
            evidence_note="工商核查发现近三年曾在申报关联单位任职",
        ).return_value
        assert dq_res["是否自动合规暂停"] is True
        assert compliance.objects(TenderProject).get(proj_id).status == "SUSPENDED"

        # 补抽前尝试恢复公示 -> EXPERT_INSUFFICIENT 拦截
        with pytest.raises(InvariantError) as exc_res_q:
            compliance.services.invoke(GrantService, "resume_project", proj_id=proj_id, conclusion="尝试提前恢复")
        assert exc_res_q.value.code == "EXPERT_INSUFFICIENT"

        # 补抽替补专家、完成本人回避核销与补录评分后恢复公示
        ea_sub = organizer.services.invoke(
            GrantService,
            "reassign_expert",
            assignment_id=ea_zhang,
            new_expert_id="何研究员",
            new_expert_actor_id="organ:expert_he",
            reason="替补利害回避专家",
        ).return_value["替补专家抽取编号"]
        organizer.services.invoke(GrantService, "accept_expert_invitation", assignment_id=ea_sub)
        _clear_and_score_expert(
            rt,
            organizer=organizer,
            compliance=compliance,
            proj_id=proj_id,
            assignment_id=ea_sub,
            expert_id="何研究员",
            expert_actor_id="organ:expert_he",
            score=Decimal("90.50"),
        )
        compliance.services.invoke(GrantService, "resume_project", proj_id=proj_id, conclusion="已完成专家补抽与复评")
        assert compliance.objects(TenderProject).get(proj_id).status == "PUBLISHED"

        # 国库支付：单笔上限、收款人/专户防骗补（frau_03）、发票防重（exam_01）、制单复核分离
        with pytest.raises(InvariantError) as exc_cap:
            maker.services.invoke(
                GrantService,
                "submit_payment",
                proj_id=proj_id,
                amount=Decimal("3500000.00"),
                batch_no="BATCH-CAP",
                invoice_no="INV-CAP",
            )
        assert exc_cap.value.code == "SINGLE_LIMIT_EXCEEDED"

        with pytest.raises(InvariantError) as exc_payee:
            maker.services.invoke(
                GrantService,
                "submit_payment",
                proj_id=proj_id,
                amount=Decimal("1500000.00"),
                batch_no="BATCH-FRAUD",
                invoice_no="INV-FRAUD",
                payee="外部冒名空壳公司",
            )
        assert exc_payee.value.code == "PAYEE_MISMATCH"

        with pytest.raises(InvariantError) as exc_acct:
            maker.services.invoke(
                GrantService,
                "submit_payment",
                proj_id=proj_id,
                amount=Decimal("1500000.00"),
                batch_no="BATCH-ACCT",
                invoice_no="INV-ACCT",
                payee_account="未经审批外部账户-999",
            )
        assert exc_acct.value.code == "PAYEE_ACCOUNT_MISMATCH"

        # 第一期 150 万制单 -> 复核确认
        p1 = maker.services.invoke(
            GrantService,
            "submit_payment",
            proj_id=proj_id,
            amount=Decimal("1500000.00"),
            batch_no="BATCH-001",
            invoice_no="INV-2026-001",
        ).return_value
        assert maker.objects(TenderProject).get(proj_id).paid_amount == Decimal("0.00")

        # 重复发票硬拦截（exam_01）
        with pytest.raises(InvariantError) as exc_inv:
            maker.services.invoke(
                GrantService,
                "submit_payment",
                proj_id=proj_id,
                amount=Decimal("500000.00"),
                batch_no="BATCH-001B",
                invoice_no="INV-2026-001",
            )
        assert exc_inv.value.code == "DUPLICATE_INVOICE_NO"

        # 制单岗不可越权复核
        with pytest.raises(PermissionDeniedError):
            maker.services.invoke(GrantService, "confirm_payment", payment_id=p1["payment_id"])

        reviewer.services.invoke(GrantService, "confirm_payment", payment_id=p1["payment_id"])
        assert reviewer.objects(TenderProject).get(proj_id).paid_amount == Decimal("1500000.00")
        assert reviewer.objects(PaymentReviewWorkItem).get(p1["支付复核工单号"]).status == "COMPLETED"

        # 退回分支：退回后不扣额度且复核待办自动销项
        p_rej = maker.services.invoke(
            GrantService,
            "submit_payment",
            proj_id=proj_id,
            amount=Decimal("1000000.00"),
            batch_no="BATCH-REJ",
            invoice_no="INV-REJ",
        ).return_value
        reviewer.services.invoke(GrantService, "reject_payment", payment_id=p_rej["payment_id"], reason="附件验收单不清晰")
        assert reviewer.objects(PaymentInstruction).get(p_rej["payment_id"]).status == "REJECTED"
        assert reviewer.objects(PaymentReviewWorkItem).get(p_rej["支付复核工单号"]).status == "REJECTED"
        assert reviewer.objects(TenderProject).get(proj_id).paid_amount == Decimal("1500000.00")

        # exam_03 回归：中期绩效冻结 200 万 -> 跨期整改部分解冻 180 万（保留 20 万冻结）-> 拨付 180 万累计 330 万
        perf.services.invoke(
            GrantService,
            "freeze_budget",
            proj_id=proj_id,
            amount=Decimal("2000000.00"),
            report_no="PERF-2026-01",
        )
        with pytest.raises(InvariantError) as exc_frz_pay:
            maker.services.invoke(
                GrantService,
                "submit_payment",
                proj_id=proj_id,
                amount=Decimal("500000.00"),
                batch_no="BATCH-FRZ",
                invoice_no="INV-FRZ",
            )
        assert exc_frz_pay.value.code == "PAYMENT_BLOCKED"

        perf.services.invoke(
            GrantService,
            "unfreeze_budget",
            proj_id=proj_id,
            amount=Decimal("1800000.00"),
            report_no="PERF-2027-02",
            rectification_note="第二阶段整改核查通过，按合规支出180万解冻",
            carryover_year="2027",
        )
        proj_mid = perf.objects(TenderProject).get(proj_id)
        assert proj_mid.frozen_amount == Decimal("200000.00")
        assert proj_mid.carryover_year == "2027"

        p2 = maker.services.invoke(
            GrantService,
            "submit_payment",
            proj_id=proj_id,
            amount=Decimal("1800000.00"),
            batch_no="BATCH-002",
            invoice_no="INV-2027-002",
        ).return_value
        reviewer.services.invoke(GrantService, "confirm_payment", payment_id=p2["payment_id"])
        assert reviewer.objects(TenderProject).get(proj_id).paid_amount == Decimal("3300000.00")

        # 财政内控三权分立：国库支付复核岗无权越权办理结项归档，仅批复与公示管理岗可结项！
        with pytest.raises(PermissionDeniedError):
            reviewer.services.invoke(GrantService, "close_project", proj_id=proj_id)

        # 有未解冻金额时禁止结项
        with pytest.raises(InvariantError) as exc_cl_frz:
            approval.services.invoke(GrantService, "close_project", proj_id=proj_id)
        assert exc_cl_frz.value.code == "CLOSE_HAS_FROZEN_BUDGET"

        # 违规追缴案件（状态 RECOVERING 不污染 WorkItem.OPEN + 唯一处罚决定书 + 阻断新支付 + 唯一银行回单）
        rc_id = recovery.services.invoke(
            GrantService,
            "open_recovery_case",
            proj_id=proj_id,
            decision_no="CF-2027-08",
            target_amount=Decimal("500000.00"),
            reason="审计核查发现50万元违规列支",
        ).return_value["case_id"]
        assert recovery.objects(RecoveryCase).get(rc_id).status == "RECOVERING"
        with pytest.raises(InvariantError) as exc_dup_dec:
            recovery.services.invoke(
                GrantService,
                "open_recovery_case",
                proj_id=proj_id,
                decision_no="CF-2027-08",
                target_amount=Decimal("100000.00"),
                reason="重复立案测试",
            )
        assert exc_dup_dec.value.code == "DUPLICATE_DECISION_NO"

        with pytest.raises(InvariantError) as exc_rcv_blk:
            maker.services.invoke(
                GrantService,
                "submit_payment",
                proj_id=proj_id,
                amount=Decimal("100000.00"),
                batch_no="BATCH-BLK",
                invoice_no="INV-BLK",
            )
        assert exc_rcv_blk.value.code == "RECOVERY_BLOCKS_PAYMENT"

        recovery.services.invoke(
            GrantService, "recover_funds", case_id=rc_id, amount=Decimal("500000.00"), bank_receipt_no="BK-2027-005"
        )
        assert recovery.objects(RecoveryCase).get(rc_id).status == "RECOVERED"
        assert recovery.objects(TenderProject).get(proj_id).paid_amount == Decimal("2800000.00")
        with pytest.raises(InvariantError) as exc_dup_rcv:
            recovery.services.invoke(
                GrantService, "recover_funds", case_id=rc_id, amount=Decimal("100000.00"), bank_receipt_no="BK-2027-006"
            )
        assert exc_dup_rcv.value.code == "RECOVERY_ALREADY_CLOSED"

        # 预算台账版本号与时间戳单调非递减检查
        ledgers = sorted(
            reviewer.objects(BudgetLedger).filter(proj_id=proj_id),
            key=lambda x: int(x.version_no.removeprefix("V")),
        )
        versions = [int(lg.version_no.removeprefix("V")) for lg in ledgers]
        assert len(versions) >= 5 and len(set(versions)) == len(versions)
        for i in range(1, len(ledgers)):
            assert ledgers[i].created_at >= ledgers[i - 1].created_at

        # 二道防线合规岗严格职责分离：禁止调用一线政策、受理、封装/解封、评审记分、批复、结项或资金拨付动作
        for forbidden_act in (
            "GrantService.create_policy",
            "GrantService.publish_policy",
            "GrantService.create_project",
            "GrantService.accept_project",
            "GrantService.seal_bid",
            "GrantService.open_bids",
            "GrantService.invite_expert",
            "GrantService.record_score",
            "GrantService.approve_project",
            "GrantService.publish_project",
            "GrantService.submit_payment",
            "GrantService.confirm_payment",
            "GrantService.close_project",
            "GrantService.open_recovery_case",
            "GrantService.recover_funds",
        ):
            with pytest.raises(PermissionDeniedError):
                compliance.actions.invoke(forbidden_act)
    finally:
        rt.close()


def test_ledger_monotonic_timestamp_guard_and_approved_cancel_release() -> None:
    """R1-P1#4 领域单调兜底 + Meta-Auditor 流标预算释放 + 高危操作确认门禁回归。"""
    # 验证高危不可逆操作均声明 requires_confirm=True，且 RecoveryCase 不占用 OPEN 状态键
    for act_name in (
        "GrantService.shred_bid",
        "GrantService.cancel_review",
        "GrantService.retire_policy",
        "GrantService.close_project",
        "GrantService.authorize_bid_opening",
    ):
        assert fiscal_grant.actions[act_name].requires_confirm is True
    assert "OPEN" not in RecoveryCase.__oo_state_labels__
    assert PaymentReviewWorkItem.__oo_state_labels__["OPEN"] == "待处理"
    assert ExpertRecusalWorkItem.__oo_state_labels__["OPEN"] == "待处理"
    assert "ExpertPoolApi" in fiscal_grant.roles["ReviewOrganizerRole"].can_delegate_to

    rt = OntologyRuntime(fiscal_grant, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        policy_admin = rt.osdk(_actor("PolicyAdminRole"))
        acceptance = rt.osdk(_actor("AcceptanceRole"))
        organizer = rt.osdk(_actor("ReviewOrganizerRole", actor_id="human:organizer_chen"))
        approval = rt.osdk(_actor("ApprovalRole", actor_id="human:approval_zhou"))
        perf = rt.osdk(_actor("PerformanceRole", actor_id="human:perf_liu"))
        compliance = rt.osdk(_actor("ComplianceRole", actor_id="human:compliance_lin"))

        pol_id = policy_admin.services.invoke(GrantService, "create_policy", name="流标释放与时序回归政策").return_value["policy_id"]
        policy_admin.services.invoke(GrantService, "publish_policy", policy_id=pol_id)
        proj_id = acceptance.services.invoke(
            GrantService,
            "create_project",
            policy_id=pol_id,
            applicant_org="流标释放测试单位",
            title="已批复流标预算释放项目",
            requested_amount=Decimal("4000000.00"),
            matching_amount=Decimal("2000000.00"),
        ).return_value["proj_id"]
        acceptance.services.invoke(GrantService, "accept_project", proj_id=proj_id)
        organizer.services.invoke(
            GrantService, "seal_bid", proj_id=proj_id, submitter_org="流标释放测试单位", quote_amount=Decimal("4000000.00")
        )
        compliance.services.invoke(GrantService, "authorize_bid_opening", proj_id=proj_id, supervisor_token="AUTH-REL-2026")
        organizer.services.invoke(GrantService, "open_bids", proj_id=proj_id, dual_token="AUTH-REL-2026")
        for exp_name, exp_actor in EXPERT_ROSTER[:5]:
            ea_i = organizer.services.invoke(
                GrantService, "invite_expert", proj_id=proj_id, expert_id=exp_name, expert_actor_id=exp_actor
            ).return_value["assignment_id"]
            organizer.services.invoke(GrantService, "accept_expert_invitation", assignment_id=ea_i)
            _clear_and_score_expert(
                rt,
                organizer=organizer,
                compliance=compliance,
                proj_id=proj_id,
                assignment_id=ea_i,
                expert_id=exp_name,
                expert_actor_id=exp_actor,
            )
        approval.services.invoke(GrantService, "approve_project", proj_id=proj_id, approved_amount=Decimal("4000000.00"))
        approval.services.invoke(GrantService, "publish_project", proj_id=proj_id)

        # 推进时钟记一笔冻结，再模拟滞后会话旧时钟倒退 5 分钟执行解冻 -> 领域保底防止台账时间倒流！
        rt.clock.advance(minutes=5)
        perf.services.invoke(GrantService, "freeze_budget", proj_id=proj_id, amount=Decimal("1000000.00"), report_no="PERF-T1")
        rt.clock.now = rt.clock.now - timedelta(minutes=5)
        perf.services.invoke(GrantService, "unfreeze_budget", proj_id=proj_id, amount=Decimal("1000000.00"), report_no="PERF-T2")

        # 已批复未拨付项目流标取消 -> 自动释放批复总额归零并记入 RELEASE 台账
        cancel_res = organizer.services.invoke(GrantService, "cancel_review", proj_id=proj_id, reason="项目单位放弃实施流标").return_value
        assert cancel_res["释放批复额度"] == "4000000.00"
        proj_end = organizer.objects(TenderProject).get(proj_id)
        assert proj_end.status == "CANCELLED"
        assert proj_end.approved_amount == Decimal("0.00")
        ledgers = sorted(
            organizer.objects(BudgetLedger).filter(proj_id=proj_id),
            key=lambda x: int(x.version_no.removeprefix("V")),
        )
        assert ledgers[-1].entry_type == "RELEASE"
        for i in range(1, len(ledgers)):
            assert ledgers[i].created_at >= ledgers[i - 1].created_at
    finally:
        rt.close()


def test_cancel_review_blocks_post_cancel_scoring() -> None:
    """ATK-04 永久回归：项目流标中止后所有评分作废、密文销毁且严禁再次录入评分。"""
    rt = OntologyRuntime(fiscal_grant, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        policy_admin = rt.osdk(_actor("PolicyAdminRole"))
        acceptance = rt.osdk(_actor("AcceptanceRole"))
        organizer = rt.osdk(_actor("ReviewOrganizerRole", actor_id="human:organizer_chen"))
        compliance = rt.osdk(_actor("ComplianceRole", actor_id="human:compliance_lin"))

        pol_id = policy_admin.services.invoke(GrantService, "create_policy", name="流标回归政策").return_value["policy_id"]
        policy_admin.services.invoke(GrantService, "publish_policy", policy_id=pol_id)
        proj_id = acceptance.services.invoke(
            GrantService,
            "create_project",
            policy_id=pol_id,
            applicant_org="流标测试单位",
            title="流标中止测试项目",
            requested_amount=Decimal("2000000.00"),
            matching_amount=Decimal("1000000.00"),
        ).return_value["proj_id"]
        acceptance.services.invoke(GrantService, "accept_project", proj_id=proj_id)
        bid_id = organizer.services.invoke(
            GrantService, "seal_bid", proj_id=proj_id, submitter_org="流标测试单位", quote_amount=Decimal("2000000.00")
        ).return_value["bid_id"]
        compliance.services.invoke(GrantService, "authorize_bid_opening", proj_id=proj_id, supervisor_token="DUAL-CANCEL-01")
        organizer.services.invoke(GrantService, "open_bids", proj_id=proj_id, dual_token="DUAL-CANCEL-01")
        organizer.services.invoke(GrantService, "cancel_review", proj_id=proj_id, reason="有效专家不足流标")

        assert organizer.objects(TenderProject).get(proj_id).status == "CANCELLED"
        assert organizer.objects(SealedBid).get(bid_id).status == "SHREDDED"

        with pytest.raises(InvariantError) as exc_sc:
            organizer.services.invoke(
                GrantService, "record_score", proj_id=proj_id, expert_id="孙教授", score=Decimal("90.00")
            )
        assert exc_sc.value.code == "SCORE_STAGE_INVALID"
    finally:
        rt.close()
