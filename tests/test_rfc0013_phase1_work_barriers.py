"""TDD contract & concurrency falsification tests for RFC-0013 Phase 1:
WorkItemGroup (ALL / QUORUM / FIRST_SUCCESS), persistent ontology_work_dispatch,
true concurrent fan-out, atomic exactly-once barrier sealing, clock-driven timeout,
crash recovery, and back-to-back RLS blind isolation.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from openontology import (
    Actor,
    Entity,
    InvariantError,
    Ontology,
    ReadContext,
    Role,
    TxContext,
    WorkItem,
    WorkItemGroup,
    action,
    field,
)
from openontology.runtime import OntologyRuntime
from openontology.runtime.adapters import AgentAdapter, AgentRequest, AgentResult
from openontology.runtime.runner import LLMResponse, RoleRunner


def _build_committee_ontology() -> tuple[Ontology, type[Entity], type[Entity]]:
    onto = Ontology("rfc0013_committee_test")

    @onto.entity
    class ReviewCampaign(Entity):
        __transitions__ = {
            "OPEN": ("SIGNED_OFF", "VETOED"),
            "SIGNED_OFF": (),
            "VETOED": (),
        }
        campaign_id: str = field(primary_key=True)
        group_id: str = field(default="")
        status: str = field(default="OPEN")
        verdict_note: str = field(default="")

        @action(roles=("Auditor",))
        def sign_off(self, *, note: str = "approved") -> None:
            self.status = "SIGNED_OFF"
            self.verdict_note = note

        @action(roles=("Auditor",))
        def veto(self, *, note: str = "vetoed") -> None:
            self.status = "VETOED"
            self.verdict_note = note

    @onto.entity
    class BlindFinding(Entity):
        finding_id: str = field(primary_key=True)
        campaign_id: str = field(default="")
        slot: str = field(rls_tag=True, default="")
        summary: str = field(default="")

    @onto.role
    class Coordinator(Role):
        allowed_actions = ("launch_campaign", "WorkItem.cancel", "WorkItemGroup.cancel")
        rls_unscoped = True

    @onto.role
    class Panelist(Role):
        allowed_actions = (
            "record_finding",
            "WorkItem.start",
            "WorkItem.complete",
            "WorkItem.reject",
        )

    @onto.role
    class Auditor(Role):
        allowed_actions = ("ReviewCampaign.sign_off", "ReviewCampaign.veto")
        rls_unscoped = True

    @onto.action(roles=("Coordinator",))
    def launch_campaign(
        tx: TxContext,
        *,
        campaign_id: str,
        slots: list[str],
        policy: str = "ALL",
        quorum_count: int = 0,
        require_all_completed: bool = True,
        fail_fast: bool = False,
        cancel_remaining_on_seal: bool = False,
        ttl_minutes: int = 30,
    ) -> str:
        gid = f"GRP-{campaign_id}"
        deadline = tx.now + timedelta(minutes=ttl_minutes) if ttl_minutes > 0 else None
        tx.add(ReviewCampaign(campaign_id=campaign_id, group_id=gid, status="OPEN"))
        tx.add(
            WorkItemGroup(
                group_id=gid,
                reply_role="Auditor",
                operation="final_audit",
                policy=policy,
                quorum_count=quorum_count,
                require_all_completed=require_all_completed,
                fail_fast=fail_fast,
                cancel_remaining_on_seal=cancel_remaining_on_seal,
                suppress_member_replies=True,
                total_items=len(slots),
                deadline_at=deadline,
            )
        )
        for slot in slots:
            tx.add(
                WorkItem(
                    item_id=f"WI-{campaign_id}-{slot}",
                    group_id=gid,
                    from_role="Coordinator",
                    reply_role="Auditor",
                    to_target="Panelist",
                    assignee_actor_id=f"agent:{slot}",
                    operation="independent_review",
                    summary=f"Review {campaign_id} from {slot}",
                    payload={"campaign_id": campaign_id, "slot": slot},
                    rls_scope={"slot": slot},
                    deadline_at=deadline,
                )
            )
        return gid

    @onto.action(roles=("Panelist",))
    def record_finding(
        tx: TxContext,
        *,
        finding_id: str,
        campaign_id: str,
        slot: str,
        summary: str,
    ) -> str:
        tx.add(BlindFinding(finding_id=finding_id, campaign_id=campaign_id, slot=slot, summary=summary))
        return finding_id

    @onto.invariant(code="BARRIER_NOT_SATISFIED")
    def signoff_requires_satisfied_barrier(tx: ReadContext) -> None:
        for camp in tx.query(ReviewCampaign, status="SIGNED_OFF"):
            grp = tx.get(WorkItemGroup, camp.group_id)
            if grp is None or grp.status != "SATISFIED":
                raise InvariantError(
                    f"Campaign {camp.campaign_id} cannot sign off while barrier is {getattr(grp, 'status', None)!r}",
                    code="BARRIER_NOT_SATISFIED",
                )

    return onto, ReviewCampaign, BlindFinding


_COMMITTEE_ONTO, ReviewCampaign, BlindFinding = _build_committee_ontology()


class _RecordingAuditorHandler:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.member_replies: list[dict[str, Any]] = []
        self.barrier_events: list[dict[str, Any]] = []

    def handle_work_item_reply(self, runtime: OntologyRuntime, work_item: dict[str, Any]) -> None:
        with self.lock:
            self.member_replies.append(dict(work_item))

    def handle_barrier_sealed(self, runtime: OntologyRuntime, barrier_event: dict[str, Any]) -> None:
        with self.lock:
            self.barrier_events.append(dict(barrier_event))


def test_all_policy_suppresses_member_replies_and_wakes_once_and_enforces_invariant() -> None:
    rt = OntologyRuntime(_COMMITTEE_ONTO)
    auditor_handler = _RecordingAuditorHandler()
    rt.bind("Auditor", auditor_handler)

    coord = rt.osdk(Actor(actor_id="human:coord", role="Coordinator"))
    auditor = rt.osdk(Actor(actor_id="human:auditor", role="Auditor"))
    slots = ["biz", "ux", "authz", "chaos", "arch"]
    coord.actions.invoke("launch_campaign", campaign_id="C1", slots=slots, policy="ALL")

    # Premature sign-off MUST be blocked by @invariant while barrier is OPEN
    with pytest.raises(InvariantError) as exc_info:
        auditor.actions.invoke("ReviewCampaign.sign_off", campaign_id="C1")
    assert exc_info.value.code == "BARRIER_NOT_SATISFIED"

    # First 4 completions must NOT wake Auditor
    for slot in slots[:4]:
        p = rt.osdk(Actor(actor_id=f"agent:{slot}", role="Panelist", rls_tags={"slot": slot}))
        p.work_items.complete(f"WI-C1-{slot}", resolution=f"{slot} ok", result_payload={"slot": slot, "p0": 0})
        assert len(auditor_handler.member_replies) == 0
        assert len(auditor_handler.barrier_events) == 0
        grp = auditor.objects(WorkItemGroup).get("GRP-C1")
        assert grp is not None and grp.status == "OPEN"

    # 5th completion atomically seals barrier SATISFIED and wakes Auditor EXACTLY ONCE
    p5 = rt.osdk(Actor(actor_id="agent:arch", role="Panelist", rls_tags={"slot": "arch"}))
    p5.work_items.complete("WI-C1-arch", resolution="arch ok", result_payload={"slot": "arch", "p0": 0})

    assert len(auditor_handler.member_replies) == 0
    assert len(auditor_handler.barrier_events) == 1
    ev = auditor_handler.barrier_events[0]
    assert ev["group_id"] == "GRP-C1"
    assert ev["status"] == "SATISFIED"
    assert ev["completed_count"] == 5
    assert len(ev["members"]) == 5

    grp = auditor.objects(WorkItemGroup).get("GRP-C1")
    assert grp is not None
    assert grp.status == "SATISFIED"
    assert grp.completed_count == 5
    assert grp.sealed_at is not None

    # Now sign-off succeeds
    auditor.actions.invoke("ReviewCampaign.sign_off", campaign_id="C1", note="all 5 passed")
    camp = auditor.objects(ReviewCampaign).get("C1")
    assert camp is not None and camp.status == "SIGNED_OFF"
    rt.close()


def test_quorum_policy_and_fail_fast_with_auto_cancel() -> None:
    rt = OntologyRuntime(_COMMITTEE_ONTO)
    auditor_handler = _RecordingAuditorHandler()
    rt.bind("Auditor", auditor_handler)
    coord = rt.osdk(Actor(actor_id="human:coord", role="Coordinator"))
    auditor = rt.osdk(Actor(actor_id="human:auditor", role="Auditor"))

    # Case 1: 3-of-5 QUORUM satisfied + cancel remaining
    slots = ["m1", "m2", "m3", "m4", "m5"]
    coord.actions.invoke(
        "launch_campaign",
        campaign_id="Q-OK",
        slots=slots,
        policy="QUORUM",
        quorum_count=3,
        fail_fast=True,
        cancel_remaining_on_seal=True,
    )
    for slot in ("m1", "m2", "m3"):
        p = rt.osdk(Actor(actor_id=f"agent:{slot}", role="Panelist", rls_tags={"slot": slot}))
        p.work_items.complete(f"WI-Q-OK-{slot}", resolution="approve")

    assert len(auditor_handler.barrier_events) == 1
    assert auditor_handler.barrier_events[0]["status"] == "SATISFIED"
    grp_ok = auditor.objects(WorkItemGroup).get("GRP-Q-OK")
    assert grp_ok is not None
    assert grp_ok.status == "SATISFIED"
    assert grp_ok.completed_count == 3
    assert grp_ok.cancelled_count == 2
    for rem in ("m4", "m5"):
        wi = auditor.work_items.get(f"WI-Q-OK-{rem}")
        assert wi is not None and wi.status == "CANCELLED"

    # Case 2: 3-of-5 QUORUM fail-fast when 3 reject (max remaining possible = 2 < 3)
    coord.actions.invoke(
        "launch_campaign",
        campaign_id="Q-FAIL",
        slots=slots,
        policy="QUORUM",
        quorum_count=3,
        fail_fast=True,
        cancel_remaining_on_seal=True,
    )
    for slot in ("m1", "m2"):
        p = rt.osdk(Actor(actor_id=f"agent:{slot}", role="Panelist", rls_tags={"slot": slot}))
        p.work_items.reject(f"WI-Q-FAIL-{slot}", reason="no")
    # After 2 rejects, 3 open remain -> still mathematically possible
    assert auditor.objects(WorkItemGroup).get("GRP-Q-FAIL").status == "OPEN"
    assert len(auditor_handler.barrier_events) == 1

    # 3rd reject makes quorum mathematically impossible -> instant FAILED + cancel remaining 2
    p3 = rt.osdk(Actor(actor_id="agent:m3", role="Panelist", rls_tags={"slot": "m3"}))
    p3.work_items.reject("WI-Q-FAIL-m3", reason="no")
    assert len(auditor_handler.barrier_events) == 2
    assert auditor_handler.barrier_events[1]["status"] == "FAILED"
    grp_fail = auditor.objects(WorkItemGroup).get("GRP-Q-FAIL")
    assert grp_fail is not None and grp_fail.status == "FAILED"
    assert grp_fail.rejected_count == 3
    assert grp_fail.cancelled_count == 2
    rt.close()


def test_first_success_policy_and_late_reply_does_not_rewake() -> None:
    rt = OntologyRuntime(_COMMITTEE_ONTO)
    auditor_handler = _RecordingAuditorHandler()
    rt.bind("Auditor", auditor_handler)
    coord = rt.osdk(Actor(actor_id="human:coord", role="Coordinator"))
    auditor = rt.osdk(Actor(actor_id="human:auditor", role="Auditor"))

    coord.actions.invoke(
        "launch_campaign",
        campaign_id="FS1",
        slots=["a", "b", "c"],
        policy="FIRST_SUCCESS",
        cancel_remaining_on_seal=False,
    )
    rt.osdk(Actor(actor_id="agent:a", role="Panelist", rls_tags={"slot": "a"})).work_items.complete("WI-FS1-a", resolution="won")
    assert len(auditor_handler.barrier_events) == 1
    assert auditor.objects(WorkItemGroup).get("GRP-FS1").status == "SATISFIED"

    # Late sibling completing MUST NOT wake Auditor a second time
    rt.osdk(Actor(actor_id="agent:b", role="Panelist", rls_tags={"slot": "b"})).work_items.complete("WI-FS1-b", resolution="late")
    assert len(auditor_handler.barrier_events) == 1
    assert len(auditor_handler.member_replies) == 0
    rt.close()


def test_concurrent_completions_seal_exactly_once_on_file_sqlite(tmp_path: Path) -> None:
    db_file = tmp_path / "barrier_race.sqlite3"
    rt = OntologyRuntime(_COMMITTEE_ONTO, db_url=f"sqlite:///{db_file}")
    auditor_handler = _RecordingAuditorHandler()
    rt.bind("Auditor", auditor_handler)
    coord = rt.osdk(Actor(actor_id="human:coord", role="Coordinator"))
    auditor = rt.osdk(Actor(actor_id="human:auditor", role="Auditor"))

    slots = [f"s{i}" for i in range(5)]
    for round_idx in range(4):
        cid = f"RACE-{round_idx}"
        coord.actions.invoke("launch_campaign", campaign_id=cid, slots=slots, policy="ALL")
        start_gate = threading.Barrier(len(slots))
        errors: list[Exception] = []

        def _worker(sl: str) -> None:
            try:
                p = rt.osdk(Actor(actor_id=f"agent:{sl}", role="Panelist", rls_tags={"slot": sl}))
                start_gate.wait()
                p.work_items.complete(f"WI-{cid}-{sl}", resolution="done")
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=_worker, args=(sl,)) for sl in slots]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors, f"Unexpected concurrent completion errors: {errors}"
        grp = auditor.objects(WorkItemGroup).get(f"GRP-{cid}")
        assert grp is not None
        assert grp.status == "SATISFIED"
        assert grp.completed_count == 5

    # Exactly 1 wakeup per barrier across all 4 concurrent rounds!
    assert len(auditor_handler.barrier_events) == 4
    assert {ev["group_id"] for ev in auditor_handler.barrier_events} == {f"GRP-RACE-{i}" for i in range(4)}
    rt.close()


def test_concurrent_fanout_executes_handlers_in_parallel(tmp_path: Path) -> None:
    db_file = tmp_path / "fanout_parallel.sqlite3"
    rt = OntologyRuntime(_COMMITTEE_ONTO, db_url=f"sqlite:///{db_file}", dispatch_mode="concurrent", max_dispatch_workers=5)
    auditor_handler = _RecordingAuditorHandler()
    rt.bind("Auditor", auditor_handler)

    active_lock = threading.Lock()
    in_flight = 0
    max_concurrent = 0

    class _SlowPanelist:
        def handle_work_item(self, runtime: OntologyRuntime, work_item: dict[str, Any]) -> None:
            nonlocal in_flight, max_concurrent
            with active_lock:
                in_flight += 1
                max_concurrent = max(max_concurrent, in_flight)
            try:
                time.sleep(0.15)
                slot = str((work_item.get("payload") or {}).get("slot") or "")
                p = runtime.osdk(Actor(actor_id=f"agent:{slot}", role="Panelist", rls_tags={"slot": slot}))
                p.work_items.complete(str(work_item["item_id"]), resolution="parallel done")
            finally:
                with active_lock:
                    in_flight -= 1

    rt.bind("Panelist", _SlowPanelist())
    coord = rt.osdk(Actor(actor_id="human:coord", role="Coordinator"))

    t0 = time.monotonic()
    coord.actions.invoke("launch_campaign", campaign_id="PAR1", slots=["p1", "p2", "p3", "p4", "p5"], policy="ALL")
    assert rt.wait_for_dispatches(timeout=5.0)
    elapsed = time.monotonic() - t0

    assert max_concurrent >= 2, f"Expected true parallel fan-out, max_concurrent={max_concurrent}"
    assert elapsed < 0.65, f"Expected parallel completion (<0.65s), took {elapsed:.2f}s"
    assert len(auditor_handler.barrier_events) == 1
    assert auditor_handler.barrier_events[0]["status"] == "SATISFIED"
    rt.close()


def test_persistent_dispatch_queue_survives_restart_without_duplicate_delivery(tmp_path: Path) -> None:
    db_file = tmp_path / "crash_recover.sqlite3"

    # Boot 1: enqueue with auto_dispatch=False (simulates crash right after COMMIT before dispatch)
    rt1 = OntologyRuntime(_COMMITTEE_ONTO, db_url=f"sqlite:///{db_file}", auto_dispatch=False)
    coord1 = rt1.osdk(Actor(actor_id="human:coord", role="Coordinator"))
    coord1.actions.invoke("launch_campaign", campaign_id="REC1", slots=["x1", "x2"], policy="ALL")
    pending_before = rt1.work_dispatch_records(status="PENDING")
    assert len(pending_before) == 2
    rt1.close()

    # Boot 2: fresh process reopens DB, binds handlers, replays durable queue
    rt2 = OntologyRuntime(_COMMITTEE_ONTO, db_url=f"sqlite:///{db_file}", auto_dispatch=True)
    auditor_handler = _RecordingAuditorHandler()
    rt2.bind("Auditor", auditor_handler)
    delivered: list[str] = []

    class _CountingPanelist:
        def handle_work_item(self, runtime: OntologyRuntime, work_item: dict[str, Any]) -> None:
            delivered.append(str(work_item["item_id"]))
            slot = str((work_item.get("payload") or {}).get("slot") or "")
            runtime.osdk(Actor(actor_id=f"agent:{slot}", role="Panelist", rls_tags={"slot": slot})).work_items.complete(
                str(work_item["item_id"]), resolution="recovered"
            )

    rt2.bind("Panelist", _CountingPanelist())
    replayed = rt2.dispatch_pending_work_queue()
    assert len(replayed) == 2
    assert sorted(delivered) == ["WI-REC1-x1", "WI-REC1-x2"]
    assert len(auditor_handler.barrier_events) == 1
    assert auditor_handler.barrier_events[0]["status"] == "SATISFIED"

    # Re-calling replay MUST NOT double-deliver
    assert rt2.dispatch_pending_work_queue() == []
    assert len(delivered) == 2
    rt2.close()


def test_deterministic_clock_deadline_sweeps_barrier_to_timed_out() -> None:
    t0 = datetime(2026, 6, 1, 10, 0, tzinfo=timezone.utc)
    rt = OntologyRuntime(_COMMITTEE_ONTO, start_time=t0)
    auditor_handler = _RecordingAuditorHandler()
    rt.bind("Auditor", auditor_handler)
    coord = rt.osdk(Actor(actor_id="human:coord", role="Coordinator"))
    auditor = rt.osdk(Actor(actor_id="human:auditor", role="Auditor"))

    coord.actions.invoke(
        "launch_campaign",
        campaign_id="TMO1",
        slots=["s1", "s2", "s3"],
        policy="ALL",
        cancel_remaining_on_seal=True,
        ttl_minutes=15,
    )
    # 1 completes before deadline
    rt.osdk(Actor(actor_id="agent:s1", role="Panelist", rls_tags={"slot": "s1"})).work_items.complete("WI-TMO1-s1", resolution="early")
    assert rt.sweep_expired_barriers() == []
    assert len(auditor_handler.barrier_events) == 0

    # Advance deterministic clock past 15 min deadline
    rt.clock.advance(minutes=16)
    expired = rt.sweep_expired_barriers()
    assert len(expired) == 1
    assert expired[0]["group_id"] == "GRP-TMO1"
    assert expired[0]["status"] == "TIMED_OUT"

    grp = auditor.objects(WorkItemGroup).get("GRP-TMO1")
    assert grp is not None and grp.status == "TIMED_OUT"
    assert grp.completed_count == 1
    assert grp.cancelled_count == 2
    assert len(auditor_handler.barrier_events) == 1
    assert auditor_handler.barrier_events[0]["status"] == "TIMED_OUT"
    # Second sweep is a no-op
    assert rt.sweep_expired_barriers() == []
    assert len(auditor_handler.barrier_events) == 1
    rt.close()


def test_back_to_back_rls_blind_isolation_and_role_runner_barrier_wakeup() -> None:
    rt = OntologyRuntime(_COMMITTEE_ONTO)
    coord = rt.osdk(Actor(actor_id="human:coord", role="Coordinator"))
    auditor = rt.osdk(Actor(actor_id="human:auditor", role="Auditor"))

    # Bind Auditor to a deterministic RoleRunner to verify built-in handle_barrier_sealed
    seen_prompts: list[str] = []

    class _FakeAuditorLLM:
        def complete(self, *, system_prompt: str, messages: Any, tools: Any) -> LLMResponse:
            seen_prompts.append(str(messages[-1]["content"]))
            return LLMResponse(text="Barrier reviewed.")

    rt.bind("Auditor", RoleRunner(_FakeAuditorLLM()))
    coord.actions.invoke("launch_campaign", campaign_id="BLIND1", slots=["biz", "ux"], policy="ALL")

    p_biz = rt.osdk(Actor(actor_id="agent:biz", role="Panelist", rls_tags={"slot": "biz"}))
    p_ux = rt.osdk(Actor(actor_id="agent:ux", role="Panelist", rls_tags={"slot": "ux"}))
    p_biz.actions.invoke("record_finding", finding_id="F-BIZ", campaign_id="BLIND1", slot="biz", summary="biz secret")
    p_ux.actions.invoke("record_finding", finding_id="F-UX", campaign_id="BLIND1", slot="ux", summary="ux secret")

    # Physical blind isolation: biz cannot see ux's finding or WorkItem, and vice versa
    assert [f.finding_id for f in p_biz.objects(BlindFinding).all()] == ["F-BIZ"]
    assert [f.finding_id for f in p_ux.objects(BlindFinding).all()] == ["F-UX"]
    assert [w.item_id for w in p_biz.work_items.open()] == ["WI-BLIND1-biz"]
    assert [w.item_id for w in p_ux.work_items.open()] == ["WI-BLIND1-ux"]

    # Both complete -> RoleRunner wakes once with consolidated barrier receipt
    p_biz.work_items.complete("WI-BLIND1-biz", resolution="biz done")
    assert len(seen_prompts) == 0
    p_ux.work_items.complete("WI-BLIND1-ux", resolution="ux done")
    assert len(seen_prompts) == 1
    assert "GRP-BLIND1" in seen_prompts[0]
    assert "WI-BLIND1-biz" in seen_prompts[0] and "WI-BLIND1-ux" in seen_prompts[0]

    # Unscoped Auditor sees both independent findings
    assert sorted(f.finding_id for f in auditor.objects(BlindFinding).all()) == ["F-BIZ", "F-UX"]
    rt.close()
