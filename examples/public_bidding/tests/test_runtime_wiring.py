"""招投标运行态接线、双世界银行托管对账与零死信回归测试。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from examples.public_bidding.domain import public_bidding_domain as dom
from examples.public_bidding.runtime import (
    build_gateway,
    build_reconciliation_probe,
    build_runtime,
)
from openontology import Actor
from openontology.runtime.falsifier import DifferentialFalsifier

AGENCY_RLS = {"agency_org": dom.DEFAULT_AGENCY_ORG}


def _actor(role: str) -> Actor:
    return Actor(actor_id=f"test:{role}", role=role, rls_tags=AGENCY_RLS)


def test_runtime_wiring_outbox_push_and_reconciliation(tmp_path: Path) -> None:
    db_file = tmp_path / "brain.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        owner = rt.osdk(_actor("TenderOwnerRole"))
        bidder = rt.osdk(_actor("BidderAgentRole"))
        custodian = rt.osdk(_actor("BondCustodianRole"))
        open_host = rt.osdk(_actor("OpenHostRole"))
        clerk = rt.osdk(_actor("ComplaintOfficerRole"))
        compliance = rt.osdk(_actor("ComplianceRole"))
        expert = rt.osdk(Actor(actor_id="organ:expert_sun", role="ExpertTerminal", rls_tags=AGENCY_RLS))

        # 1) Full end-to-end flow triggering BankEscrowApi (freeze/refund/forfeit), GuaranteeApi (cancel),
        #    PublicPlatformApi (publish), ExpertTerminal (Post-Commit recusal relay), and SupervisorTerminal.
        pol_id = owner.services.invoke(dom.BiddingService, "create_policy").return_value["policy_id"]
        proj_id = owner.services.invoke(
            dom.BiddingService,
            "create_project",
            name="轨道交通站厅机电总承包项目",
            control_price=Decimal("20000000.00"),
            open_at=datetime.now(timezone.utc) - timedelta(hours=1),
            policy_id=pol_id,
        ).return_value["project_id"]
        owner.services.invoke(dom.BiddingService, "publish_project", proj_id=proj_id)
        owner.services.invoke(dom.BiddingService, "start_bidding", proj_id=proj_id)

        b1 = custodian.services.invoke(
            dom.BiddingService, "deposit_bond", proj_id=proj_id, bidder_org="中建一局", amount=Decimal("400000.00"), instrument_type="CASH"
        ).return_value["ledger_id"]
        b2 = custodian.services.invoke(
            dom.BiddingService, "deposit_bond", proj_id=proj_id, bidder_org="中铁二局", amount=Decimal("400000.00"), instrument_type="E_GUARANTEE"
        ).return_value["ledger_id"]
        b3 = custodian.services.invoke(
            dom.BiddingService, "deposit_bond", proj_id=proj_id, bidder_org="华建三公司", amount=Decimal("400000.00"), instrument_type="CASH"
        ).return_value["ledger_id"]

        bidder.services.invoke(dom.BiddingService, "submit_sealed_bid", proj_id=proj_id, submitter_org="中建一局", quote=Decimal("18500000.00"))
        bidder.services.invoke(dom.BiddingService, "submit_sealed_bid", proj_id=proj_id, submitter_org="中铁二局", quote=Decimal("19100000.00"))
        bidder.services.invoke(dom.BiddingService, "submit_sealed_bid", proj_id=proj_id, submitter_org="华建三公司", quote=Decimal("19300000.00"))

        open_host.services.invoke(dom.BiddingService, "open_bids", proj_id=proj_id, dual_token="DUAL-TOKEN-99")
        owner.services.invoke(dom.BiddingService, "start_evaluation", proj_id=proj_id)

        # Invite & accept 5 odd experts to satisfy statutory evaluation committee quorum
        ea_id = owner.services.invoke(dom.BiddingService, "invite_expert", proj_id=proj_id, expert_id="孙教授").return_value["assignment_id"]
        clerk.services.invoke(dom.BiddingService, "accept_expert_invitation", assignment_id=ea_id)
        for extra_exp in ("吴专家", "张高工", "陈高工", "林教授"):
            ex_ea = owner.services.invoke(dom.BiddingService, "invite_expert", proj_id=proj_id, expert_id=extra_exp).return_value["assignment_id"]
            clerk.services.invoke(dom.BiddingService, "accept_expert_invitation", assignment_id=ex_ea)

        # ExpertTerminal Post-Commit relay automatically updates declared_clear!
        rec_id = clerk.services.invoke(
            dom.BiddingService,
            "create_recusal_declaration",
            assignment_id=ea_id,
            assignee_actor_id="organ:expert_sun",
        ).return_value["work_item_id"]
        expert.work_items.start(rec_id)
        expert.work_items.complete(
            rec_id,
            resolution="无利害关系",
            result_payload={"declared_clear": True, "relation_hit": False, "relation_note": "自查清白"},
        )
        rec_after = compliance.objects(dom.RecusalDeclarationWorkItem).get(rec_id)
        assert rec_after is not None and rec_after.declared_clear is True and rec_after.relation_hit is False

        # Score ALL 3 valid opened bids (none exceed 20M control price)
        clerk.services.invoke(dom.BiddingService, "submit_score", proj_id=proj_id, expert_id="孙教授", bidder_org="中建一局", score=Decimal("95.00"))
        clerk.services.invoke(dom.BiddingService, "submit_score", proj_id=proj_id, expert_id="孙教授", bidder_org="中铁二局", score=Decimal("90.00"))
        clerk.services.invoke(dom.BiddingService, "submit_score", proj_id=proj_id, expert_id="孙教授", bidder_org="华建三公司", score=Decimal("87.50"))
        owner.services.invoke(dom.BiddingService, "start_public_notice", proj_id=proj_id, winner_org="中建一局", award_price=Decimal("18500000.00"))
        owner.services.invoke(dom.BiddingService, "award", proj_id=proj_id, winner_org="中建一局", award_price=Decimal("18500000.00"))

        custodian.services.invoke(dom.BiddingService, "refund_bond", ledger_id=b1)
        custodian.services.invoke(dom.BiddingService, "refund_bond", ledger_id=b2)
        compliance.services.invoke(dom.BiddingService, "forfeit_bond", ledger_id=b3, voucher="弃标认定书-2026-01")

        # 2) Public RuntimeGateway returns notices & opened bids without privilege escalation
        gw = build_gateway(rt)
        pub_notices = gw.invoke_service(dom.PublicBiddingPortal, "list_public_notices").result
        assert len(pub_notices) == 1
        assert pub_notices[0]["中标单位"] == "中建一局"
        assert len(gw.invoke_service(dom.PublicBiddingPortal, "list_opened_bids", proj_id=proj_id).result) == 3

        # 3) Popperian Dual-World Homomorphism & ΔS_ext zero-mismatch check
        probe = build_reconciliation_probe(rt)
        rep = DifferentialFalsifier().evaluate(
            rt,
            probe=probe,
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

    # 4) P0/P1 Ratchet: persisted db_path X-ray via fde_tools clones sibling adapters.sqlite3 and stays CORROBORATED!
    from openontology.mcp.fde_tools import verify_differential_falsification as mcp_verify_df

    xray = mcp_verify_df(
        runtime_module=str(Path(__file__).resolve().parents[1] / "runtime" / "public_bidding_runtime.py"),
        db_path=str(db_file),
        require_probe=True,
        run_bfs_exploration=False,
        run_adversarial=False,
    )
    assert xray["verdict"] == "CORROBORATED", f"Persisted db_path X-ray mismatch: {xray['counterexamples']}"
    assert xray["coverage"]["homomorphism_mismatch_count"] == 0


def test_uat_r1_regressions_toctou_timestamps_sod_and_friendly_errors(tmp_path: Path) -> None:
    """Double Meta-Ratchet permanent regression for UAT Round 1 P0/P1/P2 defects."""
    import time
    import pytest
    from openontology.errors import NotFoundError, PermissionDeniedError
    from openontology.mcp._m0_worker_helpers import friendly_error

    db_file = tmp_path / "brain_reg.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        owner = rt.osdk(_actor("TenderOwnerRole"))
        compliance = rt.osdk(_actor("ComplianceRole"))

        # P0 Regression: dry_run -> sleep -> commit with expected_diff_hash MUST succeed
        # despite auto-stamped effective_from / effective_to wall-clock ticks.
        dry_create = owner.actions.dry_run(
            "BiddingService.create_policy",
            policy_name="防TOCTOU误报回归政策",
            min_valid_bidders=3,
            min_evaluation_committee_members=5,
        )
        time.sleep(0.02)
        committed = owner.actions.invoke(
            "BiddingService.create_policy",
            expected_diff_hash=dry_create.diff_hash,
            policy_name="防TOCTOU误报回归政策",
            min_valid_bidders=3,
            min_evaluation_committee_members=5,
        )
        assert committed.status == "COMMITTED"
        pol_id = committed.return_value["policy_id"]

        # Also verify UPDATE with auto-stamped effective_to (retire_policy)
        dry_retire = owner.actions.dry_run("BiddingService.retire_policy", policy_id=pol_id)
        time.sleep(0.02)
        retired = owner.actions.invoke(
            "BiddingService.retire_policy",
            expected_diff_hash=dry_retire.diff_hash,
            policy_id=pol_id,
        )
        assert retired.status == "COMMITTED"

        # P1 Regression: NotFoundError renders clean Chinese message without raw English class name
        code, msg = friendly_error(
            NotFoundError("BiddingPolicy:POL-999 not found"),
            entity_labels={"BiddingPolicy": "招标评标政策参数"},
        )
        assert code == "NOT_FOUND"
        assert "BiddingPolicy" not in msg
        assert "not found" not in msg.lower()
        assert "POL-999" in msg and "招标评标政策参数" in msg

        # P2 Regression: ComplianceRole strict 2nd-line SoD
        for forbidden_act in (
            "BiddingService.invite_expert",
            "BiddingService.accept_expert_invitation",
            "BiddingService.decline_expert_invitation",
            "BiddingService.reassign_expert",
            "BiddingService.submit_score",
            "BiddingService.award",
        ):
            with pytest.raises(PermissionDeniedError):
                compliance.actions.invoke(forbidden_act)

        # P1 Regression: format_object_label skips ISO datetime fields (no '+00:0' truncation)
        from openontology.mcp._m0_worker_helpers import format_object_label

        lbl = format_object_label(
            dom.TenderProject,
            {
                "id": "PRJ-001",
                "name": "市政雨污管网改造一期工程",
                "open_at": "2028-06-01T01:00:00+00:00",
                "status": "BIDDING",
            },
            {},
        )
        assert "市政雨污管网改造一期工程" in lbl
        assert "+00:0" not in lbl
        assert "T01:00" not in lbl
    finally:
        rt.close()
