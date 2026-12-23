"""招投标领域纯 PIM 契约、红线、暗标隔离与角色职责分离确定性回归套件。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from examples.public_bidding.domain.public_bidding_domain import (
    BidBondLedger,
    BiddingPolicy,
    BiddingService,
    BondShortageNotice,
    Complaint,
    ComplaintReviewWorkItem,
    DEFAULT_AGENCY_ORG,
    ExpertAssignment,
    ExpertScore,
    OpenedBid,
    PublicBiddingPortal,
    RecusalDeclarationWorkItem,
    SealedBid,
    SupervisionAlertWorkItem,
    TenderProject,
    public_bidding,
)
from openontology import Actor
from openontology.distill.compiler import evaluate_pim_gates
from openontology.errors import (
    InvariantError,
    PermissionDeniedError,
    SideChannelViolationError,
)
from openontology.runtime.engine import OntologyRuntime
from openontology.runtime.falsifier import DifferentialFalsifier

DOMAIN_FILE = Path(__file__).resolve().parent.parent / "domain" / "public_bidding_domain.py"
AGENCY_RLS = {"agency_org": DEFAULT_AGENCY_ORG}


def _actor(role: str, actor_id: str | None = None, *, agency: str | None = DEFAULT_AGENCY_ORG) -> Actor:
    rls = {"agency_org": agency} if agency is not None else {}
    return Actor(actor_id=actor_id or f"test:{role}", role=role, rls_tags=rls)


def test_pim_gates_and_anti_eav_clean() -> None:
    snap = evaluate_pim_gates(DOMAIN_FILE, strict_warnings=True, run_falsifier=True)
    assert snap.pim_gate_ok, f"PIM violations: {snap.pim_violations}"
    assert not snap.eav_violations, f"EAV violations: {snap.eav_violations}"
    assert snap.adversarial_escapes == 0
    assert snap.dirty_external_writes == 0
    assert snap.passed


def test_differential_falsifier_zero_unauthorized_escapes() -> None:
    rt = OntologyRuntime(public_bidding, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        rep = DifferentialFalsifier(max_bfs_waves=2, max_bfs_steps=25).evaluate(
            rt, run_bfs_exploration=True, run_adversarial=True
        )
        assert rep.adversarial_escapes == 0
        assert rep.dirty_external_writes == 0
        assert not [ce for ce in rep.counterexamples if ce.severity == "P0"]
    finally:
        rt.close()


def test_policy_statutory_floor_and_retire() -> None:
    rt = OntologyRuntime(public_bidding, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        owner = rt.osdk(_actor("TenderOwnerRole"))
        r = owner.services.invoke(BiddingService, "create_policy", min_valid_bidders=3, min_evaluation_committee_members=5)
        pol_id = r.return_value["policy_id"]

        with pytest.raises(InvariantError) as exc_floor:
            owner.services.invoke(BiddingService, "update_policy", policy_id=pol_id, min_valid_bidders=2)
        assert exc_floor.value.code == "POLICY_FLOOR"

        with pytest.raises(InvariantError) as exc_even:
            owner.services.invoke(
                BiddingService,
                "update_policy",
                policy_id=pol_id,
                min_valid_bidders=3,
                min_evaluation_committee_members=6,
            )
        assert exc_even.value.code == "POLICY_COMMITTEE_PARITY"

        with pytest.raises(InvariantError) as exc_manual:
            owner.services.invoke(
                BiddingService,
                "update_policy",
                policy_id=pol_id,
                min_valid_bidders=3,
                min_evaluation_committee_members=5,
                allow_manual_continue_open=True,
            )
        assert exc_manual.value.code == "POLICY_MANUAL_OPEN"

        owner.services.invoke(BiddingService, "retire_policy", policy_id=pol_id)
        with pytest.raises(InvariantError) as exc_ret:
            owner.services.invoke(BiddingService, "update_policy", policy_id=pol_id, min_valid_bidders=5)
        assert exc_ret.value.code == "POLICY_RETIRED"
    finally:
        rt.close()


def test_full_g2b_lifecycle_dark_bid_isolation_recusal_complaint_and_bonds() -> None:
    rt = OntologyRuntime(public_bidding, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        owner = rt.osdk(_actor("TenderOwnerRole"))
        bidder = rt.osdk(_actor("BidderAgentRole"))
        custodian = rt.osdk(_actor("BondCustodianRole"))
        open_host = rt.osdk(_actor("OpenHostRole"))
        clerk = rt.osdk(_actor("ComplaintOfficerRole"))
        compliance = rt.osdk(_actor("ComplianceRole"))
        outsider = rt.osdk(_actor("BidderAgentRole", actor_id="outsider:x", agency="外部无关单位"))

        pol_id = owner.services.invoke(BiddingService, "create_policy").return_value["policy_id"]
        # Use naive datetime to verify UTC normalization never throws TypeError
        past_open = (datetime.now(timezone.utc) - timedelta(hours=1)).replace(tzinfo=None)
        proj_id = owner.services.invoke(
            BiddingService,
            "create_project",
            name="市政雨污分流改造一期工程",
            control_price=Decimal("10000000.00"),
            open_at=past_open,
            policy_id=pol_id,
        ).return_value["project_id"]

        # Public portal hides DRAFT projects
        pub = rt.osdk(Actor(actor_id="public:visitor", role="__public__"))
        assert pub.services.invoke(PublicBiddingPortal, "list_public_notices") == []

        owner.services.invoke(BiddingService, "publish_project", proj_id=proj_id)
        owner.services.invoke(BiddingService, "start_bidding", proj_id=proj_id)
        assert len(pub.services.invoke(PublicBiddingPortal, "list_public_notices")) == 1

        # Deposit 3 bonds (2 CASH + 1 E_GUARANTEE) & block duplicate
        b1 = custodian.services.invoke(
            BiddingService, "deposit_bond", proj_id=proj_id, bidder_org="中建一局", amount=Decimal("200000.00"), instrument_type="CASH"
        ).return_value["ledger_id"]
        b2 = custodian.services.invoke(
            BiddingService, "deposit_bond", proj_id=proj_id, bidder_org="中铁二局", amount=Decimal("200000.00"), instrument_type="E_GUARANTEE"
        ).return_value["ledger_id"]
        b3 = custodian.services.invoke(
            BiddingService, "deposit_bond", proj_id=proj_id, bidder_org="华建三公司", amount=Decimal("200000.00"), instrument_type="CASH"
        ).return_value["ledger_id"]
        with pytest.raises(InvariantError) as exc_dup_b:
            custodian.services.invoke(
                BiddingService, "deposit_bond", proj_id=proj_id, bidder_org="中建一局", amount=Decimal("200000.00")
            )
        assert exc_dup_b.value.code == "DUPLICATE_ACTIVE_BOND"

        # Submit 3 sealed bids (one exceeds control price!) + duplicate bidder blocked
        bidder.services.invoke(BiddingService, "submit_sealed_bid", proj_id=proj_id, submitter_org="中建一局", quote=Decimal("9200000.00"))
        with pytest.raises(InvariantError) as exc_dup_bid:
            bidder.services.invoke(BiddingService, "submit_sealed_bid", proj_id=proj_id, submitter_org="中建一局", quote=Decimal("9100000.00"))
        assert exc_dup_bid.value.code == "DUPLICATE_SEALED_BID"
        bidder.services.invoke(BiddingService, "submit_sealed_bid", proj_id=proj_id, submitter_org="中铁二局", quote=Decimal("9500000.00"))
        bidder.services.invoke(BiddingService, "submit_sealed_bid", proj_id=proj_id, submitter_org="华建三公司", quote=Decimal("10800000.00"))

        # Dark-bid double protection: masked envelope shows '***' AND outsider agency gets 0 rows AND side-channel filter/order blocked
        visible_to_owner = owner.objects(SealedBid).filter(proj_id=proj_id)
        assert len(visible_to_owner) == 3
        for row in visible_to_owner:
            assert row.sealed_payload == "***"
        assert outsider.objects(SealedBid).filter(proj_id=proj_id) == []
        with pytest.raises(SideChannelViolationError):
            owner.objects(SealedBid).where(sealed_payload__contains="中建一局").all()
        with pytest.raises(SideChannelViolationError):
            owner.objects(SealedBid).order_by("sealed_payload").all()

        # TenderOwnerRole cannot open bids (SoD)
        with pytest.raises(PermissionDeniedError):
            owner.services.invoke(BiddingService, "open_bids", proj_id=proj_id, dual_token="DUAL-OK")

        # OpenHostRole opens bids atomically
        open_res = open_host.services.invoke(BiddingService, "open_bids", proj_id=proj_id, dual_token="DUAL-2026-OK").return_value
        assert open_res["opened_count"] == 3
        assert open_res["over_control_price_count"] == 1
        opened_public = pub.services.invoke(PublicBiddingPortal, "list_opened_bids", proj_id=proj_id)
        assert len(opened_public) == 3
        assert {row["投标人"] for row in opened_public} == {"中建一局", "中铁二局", "华建三公司"}

        # Start evaluation -> invite -> decline -> reassign -> accept
        owner.services.invoke(BiddingService, "start_evaluation", proj_id=proj_id)
        ea1 = owner.services.invoke(BiddingService, "invite_expert", proj_id=proj_id, expert_id="李专家").return_value["assignment_id"]
        clerk.services.invoke(BiddingService, "decline_expert_invitation", assignment_id=ea1, reason="临时出差")
        re_res = owner.services.invoke(
            BiddingService, "reassign_expert", assignment_id=ea1, new_expert_id="孙教授", reason="替补原拒单专家"
        ).return_value
        assert re_res["status"] == "INVITED"
        clerk.services.invoke(BiddingService, "accept_expert_invitation", assignment_id=re_res["new_assignment_id"])

        # Scoring before recusal completion MUST fail
        with pytest.raises(InvariantError) as exc_rec:
            clerk.services.invoke(BiddingService, "submit_score", proj_id=proj_id, expert_id="孙教授", bidder_org="中建一局", score=Decimal("92.50"))
        assert exc_rec.value.code == "RECUSAL_WORKITEM_REQUIRED"

        # Create recusal declaration WorkItem requires ACCEPTED assignment + explicit expert assignee!
        with pytest.raises(InvariantError) as exc_not_acc:
            clerk.services.invoke(
                BiddingService,
                "create_recusal_declaration",
                assignment_id=ea1,
                assignee_actor_id="organ:expert_sun",
            )
        assert exc_not_acc.value.code == "EXPERT_NOT_ACCEPTED"

        rec_wi = clerk.services.invoke(
            BiddingService,
            "create_recusal_declaration",
            assignment_id=re_res["new_assignment_id"],
            assignee_actor_id="organ:expert_sun",
        ).return_value["work_item_id"]

        # Another expert (organ:expert_wu) CANNOT claim or sign 孙教授's recusal declaration!
        other_expert_sdk = rt.osdk(Actor(actor_id="organ:expert_wu", role="ExpertTerminal", rls_tags=AGENCY_RLS))
        with pytest.raises(PermissionDeniedError):
            other_expert_sdk.work_items.start(rec_wi)

        expert_sdk = rt.osdk(Actor(actor_id="organ:expert_sun", role="ExpertTerminal", rls_tags=AGENCY_RLS))
        expert_sdk.work_items.start(rec_wi)
        expert_sdk.work_items.complete(
            rec_wi,
            resolution="核查无利害关系",
            result_payload={"declared_clear": True, "relation_hit": False, "relation_note": "无亲属及业务关联"},
        )
        compliance.services.invoke(BiddingService, "apply_recusal_receipt", item_id=rec_wi)

        # Scoring over-control-price bidder is blocked
        with pytest.raises(InvariantError) as exc_over:
            clerk.services.invoke(BiddingService, "submit_score", proj_id=proj_id, expert_id="孙教授", bidder_org="华建三公司", score=Decimal("70.00"))
        assert exc_over.value.code == "BID_EXCEEDS_CONTROL_PRICE"

        # Valid score for 中建一局 succeeds, BUT start_public_notice & award MUST be blocked:
        # (a) committee has only 1 expert (< 5 statutory floor -> INSUFFICIENT_COMMITTEE_MEMBERS)
        clerk.services.invoke(BiddingService, "submit_score", proj_id=proj_id, expert_id="孙教授", bidder_org="中建一局", score=Decimal("94.50"))
        with pytest.raises(InvariantError) as exc_comm:
            owner.services.invoke(BiddingService, "start_public_notice", proj_id=proj_id, winner_org="中建一局", award_price=Decimal("9200000.00"))
        assert exc_comm.value.code == "INSUFFICIENT_COMMITTEE_MEMBERS"

        # Enroll 4 more accepted experts to reach statutory 5-person odd committee
        for exp_name in ("吴专家", "张高工", "陈高工", "林教授"):
            ea_more = owner.services.invoke(BiddingService, "invite_expert", proj_id=proj_id, expert_id=exp_name).return_value["assignment_id"]
            clerk.services.invoke(BiddingService, "accept_expert_invitation", assignment_id=ea_more)

        # (b) Even with 5 experts, leaving valid bidder 中铁二局 unscored MUST block start_public_notice & award!
        with pytest.raises(InvariantError) as exc_unscored:
            owner.services.invoke(BiddingService, "start_public_notice", proj_id=proj_id, winner_org="中建一局", award_price=Decimal("9200000.00"))
        assert exc_unscored.value.code == "UNSCORED_VALID_BIDDERS"

        with pytest.raises(InvariantError) as exc_unscored_award:
            owner.services.invoke(BiddingService, "award", proj_id=proj_id, winner_org="中建一局", award_price=Decimal("9200000.00"))
        assert exc_unscored_award.value.code == "UNSCORED_VALID_BIDDERS"

        # Test negative recusal: 6th expert 吴专家 honestly reports relation_hit=True -> excluded from committee & scoring blocked!
        ea_extra = owner.services.invoke(BiddingService, "invite_expert", proj_id=proj_id, expert_id="钱专家").return_value["assignment_id"]
        clerk.services.invoke(BiddingService, "accept_expert_invitation", assignment_id=ea_extra)
        # With 6 active experts (even), COMMITTEE_PARITY_VIOLATION triggers before recusal excludes one!
        clerk.services.invoke(BiddingService, "submit_score", proj_id=proj_id, expert_id="孙教授", bidder_org="中铁二局", score=Decimal("88.00"))
        with pytest.raises(InvariantError) as exc_even_c:
            owner.services.invoke(BiddingService, "start_public_notice", proj_id=proj_id, winner_org="中建一局", award_price=Decimal("9200000.00"))
        assert exc_even_c.value.code == "COMMITTEE_PARITY_VIOLATION"

        # 钱专家 declares relation_hit=True -> scoring blocked AND auto-excluded from committee (bringing active count back to 5 odd!)
        rec_hit_id = clerk.services.invoke(
            BiddingService,
            "create_recusal_declaration",
            assignment_id=ea_extra,
            assignee_actor_id="organ:expert_wu",
        ).return_value["work_item_id"]
        other_expert_sdk.work_items.start(rec_hit_id)
        other_expert_sdk.work_items.complete(
            rec_hit_id,
            resolution="存在亲属持股关系需回避",
            result_payload={"declared_clear": False, "relation_hit": True, "relation_note": "直系亲属在投标方任职"},
        )
        compliance.services.invoke(BiddingService, "apply_recusal_receipt", item_id=rec_hit_id)
        with pytest.raises(InvariantError) as exc_conflict:
            clerk.services.invoke(BiddingService, "submit_score", proj_id=proj_id, expert_id="钱专家", bidder_org="中建一局", score=Decimal("80.00"))
        assert exc_conflict.value.code == "EXPERT_RECUSAL_CONFLICT"

        # Public notice now passes with 5 active non-conflicted odd experts + ALL valid bidders scored!
        owner.services.invoke(BiddingService, "start_public_notice", proj_id=proj_id, winner_org="中建一局", award_price=Decimal("9200000.00"))
        cp_res = bidder.services.invoke(BiddingService, "file_complaint", proj_id=proj_id, complainant_org="中铁二局", reason="对业绩评分项存在异议").return_value
        cp_id = cp_res["complaint_id"]
        crw_id = cp_res["review_work_item_id"]
        assert owner.objects(TenderProject).get(proj_id).status == "DISPUTE_PAUSE"
        assert len(compliance.objects(SupervisionAlertWorkItem).filter(proj_id=proj_id)) == 1

        # Award & bond refund blocked during DISPUTE_PAUSE
        with pytest.raises(InvariantError):
            owner.services.invoke(BiddingService, "award", proj_id=proj_id, winner_org="中建一局", award_price=Decimal("9200000.00"))
        with pytest.raises(InvariantError) as exc_ref_pause:
            custodian.services.invoke(BiddingService, "refund_bond", ledger_id=b2)
        assert exc_ref_pause.value.code == "REFUND_LOCKED_BY_DISPUTE"

        # Cannot close complaint before start_review
        with pytest.raises(InvariantError) as exc_not_rev:
            clerk.services.invoke(BiddingService, "close_complaint", complaint_id=cp_id)
        assert exc_not_rev.value.code == "CLOSE_NOT_REVIEWING"

        clerk.services.invoke(BiddingService, "start_review", complaint_id=cp_id)
        close_res = compliance.services.invoke(
            BiddingService, "close_complaint", complaint_id=cp_id, conclusion="复核业绩有效，异议不成立", upheld=False
        ).return_value
        assert close_res["project_status"] == "PUBLIC_NOTICE"
        # Meta-Auditor Ratchet: linked ComplaintReviewWorkItem auto-completes (zero zombie OPEN task!)
        crw_after = compliance.objects(ComplaintReviewWorkItem).get(crw_id)
        assert crw_after is not None and crw_after.status == "COMPLETED"

        # Award succeeds
        owner.services.invoke(BiddingService, "award", proj_id=proj_id, winner_org="中建一局", award_price=Decimal("9200000.00"))
        proj = owner.objects(TenderProject).get(proj_id)
        assert proj.status == "AWARDED"
        assert proj.winner_org == "中建一局"

        # Lock -> blocks refund -> unlock -> refund -> duplicate refund rejected
        compliance.services.invoke(BiddingService, "lock_bond", ledger_id=b2, reason="核查电子保函有效性")
        with pytest.raises(InvariantError) as exc_lock:
            custodian.services.invoke(BiddingService, "refund_bond", ledger_id=b2)
        assert exc_lock.value.code == "REFUND_LOCKED_BY_COMPLIANCE"
        compliance.services.invoke(BiddingService, "unlock_bond", ledger_id=b2, reason="保函有效，同意解锁")
        custodian.services.invoke(BiddingService, "refund_bond", ledger_id=b2)
        with pytest.raises(InvariantError) as exc_dup_ref:
            custodian.services.invoke(BiddingService, "refund_bond", ledger_id=b2)
        assert exc_dup_ref.value.code == "REFUND_DUPLICATE"

        # Shortage notice when required_amount > available, then full forfeit
        sh_res = compliance.services.invoke(
            BiddingService,
            "forfeit_bond_with_shortage",
            ledger_id=b3,
            required_amount=Decimal("250000.00"),
            voucher="认定书-2026-008",
        ).return_value
        assert sh_res["shortfall_amount"] == "50000.00"
        assert compliance.objects(BondShortageNotice).get(sh_res["shortage_notice_id"]) is not None
        compliance.services.invoke(BiddingService, "forfeit_bond", ledger_id=b3, voucher="认定书-2026-008")
        assert compliance.objects(BidBondLedger).get(b3).status == "FORFEITED"
    finally:
        rt.close()


def test_early_open_blocked_and_insufficient_bidders_streams_with_auto_refund() -> None:
    rt = OntologyRuntime(public_bidding, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        owner = rt.osdk(_actor("TenderOwnerRole"))
        bidder = rt.osdk(_actor("BidderAgentRole"))
        custodian = rt.osdk(_actor("BondCustodianRole"))
        open_host = rt.osdk(_actor("OpenHostRole"))

        pol_id = owner.services.invoke(BiddingService, "create_policy").return_value["policy_id"]
        future_open = datetime.now(timezone.utc) + timedelta(days=3)
        p_future = owner.services.invoke(
            BiddingService,
            "create_project",
            name="未来开标测试项目",
            control_price=Decimal("5000000.00"),
            open_at=future_open,
            policy_id=pol_id,
        ).return_value["project_id"]
        owner.services.invoke(BiddingService, "publish_project", proj_id=p_future)
        owner.services.invoke(BiddingService, "start_bidding", proj_id=p_future)
        sb_id = bidder.services.invoke(BiddingService, "submit_sealed_bid", proj_id=p_future, submitter_org="中建一局", quote=Decimal("4800000.00")).return_value["sealed_bid_id"]
        # Wrong org cannot withdraw someone else's sealed bid
        with pytest.raises(InvariantError) as exc_mm:
            bidder.services.invoke(BiddingService, "withdraw_sealed_bid", sealed_bid_id=sb_id, submitter_org="冒充单位")
        assert exc_mm.value.code == "WITHDRAW_ORG_MISMATCH"
        bidder.services.invoke(BiddingService, "withdraw_sealed_bid", sealed_bid_id=sb_id, submitter_org="中建一局")

        # Re-submit 2 bids and try early open -> OPEN_TOO_EARLY
        bidder.services.invoke(BiddingService, "submit_sealed_bid", proj_id=p_future, submitter_org="中建一局", quote=Decimal("4800000.00"))
        bidder.services.invoke(BiddingService, "submit_sealed_bid", proj_id=p_future, submitter_org="中铁二局", quote=Decimal("4900000.00"))
        with pytest.raises(InvariantError) as exc_early:
            open_host.services.invoke(BiddingService, "open_bids", proj_id=p_future, dual_token="DUAL-EARLY")
        assert exc_early.value.code == "OPEN_TOO_EARLY"

        # Past-due project with only 2 bidders -> INSUFFICIENT_BIDDERS -> stream auto-refunds bonds
        p_short = owner.services.invoke(
            BiddingService,
            "create_project",
            name="不足三家流标测试项目",
            control_price=Decimal("3000000.00"),
            open_at=datetime.now(timezone.utc) - timedelta(hours=2),
            policy_id=pol_id,
        ).return_value["project_id"]
        owner.services.invoke(BiddingService, "publish_project", proj_id=p_short)
        owner.services.invoke(BiddingService, "start_bidding", proj_id=p_short)
        b1 = custodian.services.invoke(BiddingService, "deposit_bond", proj_id=p_short, bidder_org="中建一局", amount=Decimal("60000.00")).return_value["ledger_id"]
        bidder.services.invoke(BiddingService, "submit_sealed_bid", proj_id=p_short, submitter_org="中建一局", quote=Decimal("2800000.00"))
        bidder.services.invoke(BiddingService, "submit_sealed_bid", proj_id=p_short, submitter_org="中铁二局", quote=Decimal("2900000.00"))

        with pytest.raises(InvariantError) as exc_ins:
            open_host.services.invoke(BiddingService, "open_bids", proj_id=p_short, dual_token="DUAL-OK")
        assert exc_ins.value.code == "INSUFFICIENT_BIDDERS"

        st_res = open_host.services.invoke(BiddingService, "stream_project", proj_id=p_short, reason="有效投标人不足3家依法流标").return_value
        assert st_res["status"] == "STREAMED"
        assert st_res["refunded_bonds"] == 1
        assert custodian.objects(BidBondLedger).get(b1).status == "REFUNDED"
    finally:
        rt.close()
