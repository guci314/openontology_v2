"""多视角并发软件验收委员会纯业务蓝图单测（Pure PIM 契约、红线与背靠背隔离）。"""

from __future__ import annotations

import pytest

from examples.multi_perspective_qa.domain.multi_perspective_qa_domain import (
    AcceptanceCampaign,
    DefectTicket,
    PerspectiveProbeWorkItem,
    ReleaseTarget,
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
    rt.close()
