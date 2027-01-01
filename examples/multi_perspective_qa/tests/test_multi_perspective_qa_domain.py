"""多视角并发软件验收委员会纯业务蓝图单测（Pure PIM 契约、红线与背靠背隔离）。"""

from __future__ import annotations

import pytest

from examples.multi_perspective_qa.domain.multi_perspective_qa_domain import (
    AcceptanceCampaign,
    ArchitectureInvariant,
    ArchitectureModule,
    DefectTicket,
    PerspectiveProbeWorkItem,
    ReleaseTarget,
    RemediationWorkItem,
    multi_perspective_qa,
)
from openontology import Actor, InvariantError, PermissionDeniedError, WorkItemGroup
from openontology.runtime import OntologyRuntime


def test_five_way_round_lifecycle_blind_isolation_and_signoff_invariants() -> None:
    rt = OntologyRuntime(multi_perspective_qa)
    coord = rt.osdk(Actor(actor_id="coord:1", role="ReleaseCoordinator"))
    auditor = rt.osdk(Actor(actor_id="aud:1", role="BlindSpotAuditor"))

    rel_id = coord.actions.invoke(
        "register_release_target",
        project_name="星辰协同中台",
        commit_sha="e54d6c6",
        entry_url="http://127.0.0.1:8080",
        max_rounds=2,
    ).return_value
    assert rel_id.startswith("REL-")

    # 1. Round 1: launch 5 parallel isolated perspectives
    cmp1 = coord.actions.invoke("launch_acceptance_round", target_id=rel_id).return_value
    assert cmp1.startswith("CMP-")
    assert coord.objects(ReleaseTarget).get(rel_id).status == "IN_REVIEW"

    # Premature SIGN_OFF blocked by @invariant while barrier is still OPEN
    with pytest.raises(InvariantError) as exc_premature:
        auditor.actions.invoke("AcceptanceCampaign.sign_off", campaign_id=cmp1)
    assert exc_premature.value.code == "BARRIER_NOT_SATISFIED"

    # Back-to-back blind isolation: biz cannot see ux's WorkItem or WorkItemGroup live counts
    biz = rt.osdk(Actor(actor_id="eval:biz", role="PerspectiveEvaluator", rls_tags={"perspective": "biz"}))
    ux = rt.osdk(Actor(actor_id="eval:ux", role="PerspectiveEvaluator", rls_tags={"perspective": "ux"}))
    assert [w.item_id for w in biz.objects(PerspectiveProbeWorkItem).all()] == [f"WI-{cmp1}-biz"]
    assert biz.objects(WorkItemGroup).all() == []

    # ux logs a P1 blocker defect -> biz cannot see it, auditor CAN see it
    def_id = ux.actions.invoke(
        "log_defect_ticket",
        campaign_id=cmp1,
        perspective="ux",
        severity="P1",
        title="列表页宽屏下操作按钮被截断",
        repro_evidence="1440px 下首页行尾按钮被裁切",
    ).return_value
    assert biz.objects(DefectTicket).all() == []
    assert auditor.objects(DefectTicket).get(def_id) is not None

    # P1 blocker cannot be waived
    with pytest.raises(InvariantError) as exc_waive:
        auditor.actions.invoke("DefectTicket.waive_non_blocker", defect_id=def_id, reason="想跳过")
    assert exc_waive.value.code == "BLOCKER_WAIVE_FORBIDDEN"

    # All 5 perspectives submit verdicts -> barrier seals SATISFIED
    for p in ("biz", "ux", "authz", "chaos", "arch"):
        psdk = rt.osdk(Actor(actor_id=f"eval:{p}", role="PerspectiveEvaluator", rls_tags={"perspective": p}))
        psdk.work_items.complete(
            f"WI-{cmp1}-{p}",
            resolution=f"{p} 完成探查",
            result_payload={
                "verdict": "FAIL" if p == "ux" else "PASS",
                "p0_count": 0,
                "p1_count": 1 if p == "ux" else 0,
                "evidence_summary": f"{p} 物理复现完成",
            },
        )
    assert auditor.objects(WorkItemGroup).get(f"GRP-{cmp1}").status == "SATISFIED"

    # Even with SATISFIED barrier, open P1 defect physically blocks SIGN_OFF!
    with pytest.raises(InvariantError) as exc_blocker:
        auditor.actions.invoke("AcceptanceCampaign.sign_off", campaign_id=cmp1)
    assert exc_blocker.value.code == "OPEN_BLOCKING_DEFECTS"

    # Auditor issues VETO_BACKFILL -> Coordinator verifies defect fix -> Round 2 clean SIGN_OFF
    auditor.actions.invoke("AcceptanceCampaign.veto_backfill", campaign_id=cmp1, summary="退回修复 P1 截断问题")
    coord.actions.invoke("DefectTicket.mark_verified", defect_id=def_id, note="已修复并补回归测试")

    cmp2 = coord.actions.invoke("launch_acceptance_round", target_id=rel_id, perspectives_csv="biz,ux").return_value
    for p in ("biz", "ux"):
        psdk = rt.osdk(Actor(actor_id=f"eval:{p}", role="PerspectiveEvaluator", rls_tags={"perspective": p}))
        psdk.work_items.complete(
            f"WI-{cmp2}-{p}",
            resolution="复测通过",
            result_payload={"verdict": "PASS", "p0_count": 0, "p1_count": 0, "evidence_summary": "复测 0 缺陷"},
        )
    auditor.actions.invoke("AcceptanceCampaign.sign_off", campaign_id=cmp2, summary="第 2 轮全绿，正式放行")
    assert coord.objects(ReleaseTarget).get(rel_id).status == "SIGNED_OFF"

    # Unauthorized evaluator cannot sign off
    with pytest.raises(PermissionDeniedError):
        biz.actions.invoke("AcceptanceCampaign.sign_off", campaign_id=cmp2)

    # Public readonly service reports verdict without leaking internal entities
    pub = rt.osdk(Actor(actor_id="guest:pm", role="__public__"))
    verdict = pub.services.invoke("QaCommitteeService", "check_release_verdict", target_id=rel_id)
    assert verdict["found"] is True and verdict["status"] == "SIGNED_OFF" and verdict["open_p1_count"] == 0
    assert verdict["pending_arch_review_count"] == 0
    rt.close()


def test_architecture_governance_module_injection_assertion_drift_and_review_gate() -> None:
    """验证轻量架构治理实体、派单自动注入、断言修改强制说理与 SIGN_OFF 架构复核硬闸门。"""
    rt = OntologyRuntime(multi_perspective_qa)
    coord = rt.osdk(Actor(actor_id="coord:1", role="ReleaseCoordinator"))
    auditor = rt.osdk(Actor(actor_id="aud:1", role="BlindSpotAuditor"))
    fixer = rt.osdk(Actor(actor_id="fix:m2", role="PlatformFixEngineer"))
    biz = rt.osdk(Actor(actor_id="eval:biz", role="PerspectiveEvaluator", rls_tags={"perspective": "biz"}))

    # 1. Seed default M2 architecture baseline + dual-memory docs & anti-pattern case (idempotent)
    seeded = coord.actions.invoke("seed_platform_architecture_baseline").return_value
    assert seeded["added_modules"] == 6 and seeded["added_invariants"] == 7
    assert seeded["added_docs"] == 2 and seeded["added_cases"] == 1
    seeded_again = coord.actions.invoke("seed_platform_architecture_baseline").return_value
    assert seeded_again == {"added_modules": 0, "added_invariants": 0, "added_docs": 0, "added_cases": 0}
    assert len(coord.objects(ArchitectureModule).all()) == 6
    assert len(coord.objects(ArchitectureInvariant).all()) == 7
    assert fixer.memory.read_doc("arch-constitution")["doc"]["status"] == "PUBLISHED"
    assert fixer.memory.search_cases(outcome_kind="ANTI_PATTERN")["count"] == 1

    # 2. PlatformFixEngineer is strictly forbidden from mutating architecture invariants or self-approving reviews
    with pytest.raises(PermissionDeniedError):
        fixer.actions.invoke("ArchitectureInvariant.supersede", invariant_id="INV-L0-PRIVACY-SANITATION", reason="越权尝试")

    # 3. Round 1 logs a P1 defect and dispatches remediation targeting MOD-RELAY (requires_arch_review=True)
    rel_id = coord.actions.invoke(
        "register_release_target",
        project_name="虚拟社会总控台",
        commit_sha="ae87727",
        max_rounds=3,
    ).return_value
    cmp1 = coord.actions.invoke("launch_acceptance_round", target_id=rel_id, perspectives_csv="biz").return_value
    def_id = biz.actions.invoke(
        "log_defect_ticket",
        campaign_id=cmp1,
        perspective="biz",
        severity="P1",
        title="非资金流水缺少事件类型字段",
        repro_evidence="汇总流水缺失 flow_kind",
    ).return_value
    biz.work_items.complete(
        f"WI-{cmp1}-biz",
        resolution="发现 P1 缺陷",
        result_payload={"verdict": "FAIL", "p0_count": 0, "p1_count": 1, "evidence_summary": "缺少 flow_kind"},
    )
    auditor.actions.invoke("AcceptanceCampaign.veto_backfill", campaign_id=cmp1, summary="退回修复")

    fix_id = coord.actions.invoke(
        "dispatch_remediation_order",
        campaign_id=cmp1,
        affected_modules_csv="MOD-RELAY",
    ).return_value
    fix_item = coord.objects(RemediationWorkItem).get(fix_id)
    assert fix_item is not None
    assert fix_item.arch_review_status == "PENDING"
    arch_ctx = fix_item.payload["architecture_context"]
    assert "docs/architecture.md" in arch_ctx["required_docs"]
    assert [m["module_id"] for m in arch_ctx["modules"]] == ["MOD-RELAY"]
    assert any(inv["invariant_id"] == "INV-L0-PRIVACY-SANITATION" for inv in arch_ctx["invariants"])

    # 4. Fixer CANNOT claim modified_existing_assertions=True with empty rationale!
    fixer.work_items.start(fix_id)
    with pytest.raises(Exception):
        fixer.work_items.complete(
            fix_id,
            resolution="完成修复",
            result_payload={
                "commit_sha": "75e5f4e",
                "files_changed": "openontology/runtime/relay.py,tests/test_virtual_society.py",
                "test_summary": "all green",
                "repack_verified": True,
                "touched_modules": "MOD-RELAY",
                "architecture_docs_reviewed": True,
                "modified_existing_assertions": True,
                "assertion_change_rationale": "",
            },
        )

    # Honest declaration with rationale succeeds, and pending arch review KPI increments to 1
    fixer.work_items.complete(
        fix_id,
        resolution="完成修复并如实说明白名单变更",
        result_payload={
            "commit_sha": "75e5f4e",
            "files_changed": "openontology/runtime/relay.py,tests/test_virtual_society.py",
            "test_summary": "29/29 passed",
            "repack_verified": True,
            "touched_modules": "MOD-RELAY",
            "architecture_docs_reviewed": True,
            "modified_existing_assertions": True,
            "assertion_change_rationale": "仅在允许键白名单新增结构化非敏感路由字段 interface_name 与 flow_kind，payload_json 仍严禁返回",
        },
    )
    assert auditor.services.invoke("QaCommitteeService", "kpi_pending_arch_reviews") == 1

    # Fixer still cannot self-approve architecture review
    with pytest.raises(PermissionDeniedError):
        fixer.actions.invoke("approve_remediation_architecture", item_id=fix_id, note="自己批自己")

    # 5. Round 2 passes all evaluators, YET SIGN_OFF is physically blocked until BlindSpotAuditor approves arch review!
    coord.actions.invoke("DefectTicket.mark_verified", defect_id=def_id, note="已修复")
    cmp2 = coord.actions.invoke("launch_acceptance_round", target_id=rel_id, perspectives_csv="biz").return_value
    biz.work_items.complete(
        f"WI-{cmp2}-biz",
        resolution="复测通过",
        result_payload={"verdict": "PASS", "p0_count": 0, "p1_count": 0, "evidence_summary": "复测全绿"},
    )
    with pytest.raises(InvariantError) as exc_arch:
        auditor.actions.invoke("AcceptanceCampaign.sign_off", campaign_id=cmp2, summary="试图跳过架构复核")
    assert exc_arch.value.code == "PENDING_ARCH_REVIEW"

    # Rejecting architecture review keeps SIGN_OFF blocked
    auditor.actions.invoke("reject_remediation_architecture", item_id=fix_id, reason="待复查白名单字段隐私边界")
    with pytest.raises(InvariantError) as exc_rej:
        auditor.actions.invoke("AcceptanceCampaign.sign_off", campaign_id=cmp2, summary="驳回态仍不得放行")
    assert exc_rej.value.code == "PENDING_ARCH_REVIEW"

    # Approving architecture review unblocks SIGN_OFF cleanly
    auditor.actions.invoke("approve_remediation_architecture", item_id=fix_id, note="经逐行核对仅新增非敏感结构字段，零载荷泄露")
    assert auditor.services.invoke("QaCommitteeService", "kpi_pending_arch_reviews") == 0
    auditor.actions.invoke("AcceptanceCampaign.sign_off", campaign_id=cmp2, summary="架构复核与全视角均通过，正式放行")
    assert coord.objects(ReleaseTarget).get(rel_id).status == "SIGNED_OFF"

    # 6. Implicit Trigger B test: even when coordinator omits affected_modules_csv, fixer declaring modified_existing_assertions=True still gates SIGN_OFF!
    rel2 = coord.actions.invoke("register_release_target", project_name="隐式触发验证", commit_sha="b2").return_value
    c2_1 = coord.actions.invoke("launch_acceptance_round", target_id=rel2, perspectives_csv="biz").return_value
    d2 = biz.actions.invoke(
        "log_defect_ticket", campaign_id=c2_1, perspective="biz", severity="P1", title="测试隐式触发"
    ).return_value
    biz.work_items.complete(
        f"WI-{c2_1}-biz",
        resolution="fail",
        result_payload={"verdict": "FAIL", "p0_count": 0, "p1_count": 1, "evidence_summary": "p1"},
    )
    auditor.actions.invoke("AcceptanceCampaign.veto_backfill", campaign_id=c2_1, summary="veto")
    fix2 = coord.actions.invoke("dispatch_remediation_order", campaign_id=c2_1).return_value
    fix2_obj = coord.objects(RemediationWorkItem).get(fix2)
    assert fix2_obj is not None and fix2_obj.arch_review_status == "NOT_REQUIRED"
    assert len(fix2_obj.payload["architecture_context"]["modules"]) == 6
    fixer.work_items.start(fix2)
    fixer.work_items.complete(
        fix2,
        resolution="done",
        result_payload={
            "commit_sha": "c3",
            "files_changed": "tests/test_virtual_society.py",
            "test_summary": "ok",
            "repack_verified": True,
            "modified_existing_assertions": True,
            "assertion_change_rationale": "同步更新合法输出字段集合",
        },
    )
    coord.actions.invoke("DefectTicket.mark_verified", defect_id=d2)
    c2_2 = coord.actions.invoke("launch_acceptance_round", target_id=rel2, perspectives_csv="biz").return_value
    biz.work_items.complete(
        f"WI-{c2_2}-biz",
        resolution="pass",
        result_payload={"verdict": "PASS", "p0_count": 0, "p1_count": 0, "evidence_summary": "ok"},
    )
    with pytest.raises(InvariantError) as exc_implicit:
        auditor.actions.invoke("AcceptanceCampaign.sign_off", campaign_id=c2_2)
    assert exc_implicit.value.code == "PENDING_ARCH_REVIEW"
    auditor.actions.invoke("approve_remediation_architecture", item_id=fix2, note="核验断言变更为合法增量字段")
    auditor.actions.invoke("AcceptanceCampaign.sign_off", campaign_id=c2_2, summary="放行")
    assert coord.objects(ReleaseTarget).get(rel2).status == "SIGNED_OFF"
    rt.close()
