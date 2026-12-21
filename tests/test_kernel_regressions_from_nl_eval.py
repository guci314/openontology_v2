"""Regression tests for real kernel defects surfaced during natural-language Builder/FDE scenarios.

Bugs locked down here:
1. Mid-action SQLAlchemy ``autoflush`` (e.g., mutating an entity or calling ``tx.add(WorkItem)``
   and then running ``tx.query(...)``) previously wiped ``session.dirty``/``history`` and
   ``session.new`` before ``_extract_session_diffs`` ran — silently bypassing FSM validation,
   dropping ledger/ActionResult diffs, and losing Post-Commit WorkItem pushes.
2. ``WorkItem`` sender (``from_role``) could invoke ``WorkItem.complete`` / ``start`` / ``reject``
   on a task targeting a different organ/role (violating separation of duties); only ``cancel``
   should be allowed for ``from_role``, while ``start``/``complete``/``reject`` require ``to_target``
   (or ``admin``).
3. ``OrganAdapter``, ``CounterpartyAdapter``, and ``ServiceAdapter`` previously logged
   ``actor_role='admin'`` into ``ontology_ledger`` when settling WorkItems instead of using
   least-privilege target roles (and preserving RLS compatibility for WorkItem subclasses).
4. ``Clock.advance(...)`` and ``Clock.schedule_after(...)`` convenience methods for time-driven rules.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from openontology import (
    Actor,
    AgentInterface,
    Entity,
    Ontology,
    ServiceInterface,
    TxContext,
    WorkItem,
    action,
    field,
    skill,
)
from openontology.errors import InvariantError, PermissionDeniedError
from openontology.runtime import (
    CounterpartyAdapter,
    CounterpartyEnvelope,
    CounterpartyResponse,
    OntologyRuntime,
    OrganAdapter,
    OrganArtifact,
    OrganCommand,
    ServiceAdapter,
)


def _build_regression_ontology() -> tuple[Ontology, type[Entity], type[Entity], type[AgentInterface], type[AgentInterface], type[ServiceInterface]]:
    onto = Ontology("kernel_regression_eval")

    @onto.entity
    class Note(Entity):
        note_id: str = field(primary_key=True)
        tag: str = "general"

    @onto.entity
    class Ticket(Entity):
        ticket_id: str = field(primary_key=True)
        status: str = "draft"
        summary: str = ""
        __transitions__ = {
            "draft": ("review",),
            "review": ("done", "cancelled"),
            "done": (),
            "cancelled": (),
        }

        @action(roles=("Requester", "admin"))
        def illegal_jump_then_query(self, tx: TxContext) -> None:
            """Mutate status illegally AND query afterwards (triggers autoflush!)."""
            self.status = "done"  # Illegal: draft -> done
            _ = tx.query(Note, tag="general")

        @action(roles=("Requester", "admin"))
        def legal_transition_and_dispatch_then_query(self, tx: TxContext, work_item_id: str, target: str) -> None:
            """Mutate status + create WorkItem AND query afterwards (triggers autoflush!)."""
            self.status = "review"
            self.summary = "needs review"
            tx.add(
                WorkItem(
                    item_id=work_item_id,
                    from_role=tx.actor.role,
                    to_target=target,
                    operation="approve",
                    summary=f"Review {self.ticket_id}",
                    payload={"ticket_id": self.ticket_id},
                )
            )
            # Interleaved query triggers SQLAlchemy autoflush mid-action!
            _ = tx.query(Note, tag="general")

        @action(roles=("ClockDaemon", "admin"))
        def expire_ticket(self, tx: TxContext) -> None:
            if self.status == "review":
                self.status = "cancelled"

    @onto.action(roles=("Requester", "admin"))
    def create_ticket(tx: TxContext, ticket_id: str) -> str:
        tx.add(Ticket(ticket_id=ticket_id))
        return ticket_id

    @onto.agent_interface
    class ApprovalOrgan(AgentInterface):
        trust = "organ"
        protocol = "a2a/internal"

        @skill
        def approve(self, ticket_id: str) -> dict: ...

    @onto.agent_interface
    class PartnerCorp(AgentInterface):
        trust = "counterparty"
        protocol = "open-ontology-rea-waist/v1"

        @skill
        def approve(self, ticket_id: str) -> dict: ...

    @onto.service_interface
    class AuditService(ServiceInterface):
        protocol = "openapi/3.1"

        def approve(self, ticket_id: str) -> dict: ...

    return onto, Note, Ticket, ApprovalOrgan, PartnerCorp, AuditService


_REG_ONTO, _REG_NOTE, _REG_TICKET, _REG_ORGAN, _REG_PARTNER, _REG_SVC = _build_regression_ontology()


def test_autoflush_cannot_bypass_fsm_transition() -> None:
    """Bug #1a: illegal FSM jump followed by tx.query() must STILL raise ILLEGAL_FSM_TRANSITION."""
    rt = OntologyRuntime(_REG_ONTO)
    req = rt.osdk(Actor(actor_id="u1", role="Requester"))
    req.actions.invoke("create_ticket", ticket_id="T-1")

    with pytest.raises(InvariantError) as exc_info:
        req.actions.invoke("Ticket.illegal_jump_then_query", ticket_id="T-1")
    assert exc_info.value.code == "ILLEGAL_FSM_TRANSITION"
    assert req.objects(_REG_TICKET).get("T-1").status == "draft"


def test_autoflush_preserves_diff_ledger_and_work_item_push() -> None:
    """Bug #1b: mutation + WorkItem creation followed by tx.query() must keep diff, ledger & push."""
    rt = OntologyRuntime(_REG_ONTO)
    received: list[OrganCommand] = []
    rt.bind(
        _REG_ORGAN,
        OrganAdapter(executor=lambda cmd: (received.append(cmd) or OrganArtifact(True, "ok", {"ok": True}))),
    )

    req = rt.osdk(Actor(actor_id="u1", role="Requester"))
    req.actions.invoke("create_ticket", ticket_id="T-2")
    res = req.actions.invoke(
        "Ticket.legal_transition_and_dispatch_then_query",
        ticket_id="T-2",
        work_item_id="WI-AUTOFLUSH-1",
        target="ApprovalOrgan",
    )

    # ActionResult.diff MUST still contain both the Ticket UPDATE and WorkItem CREATE!
    ticket_updates = [d for d in res.diff if d.entity_type == "Ticket" and d.op == "UPDATE"]
    assert len(ticket_updates) == 1
    assert ticket_updates[0].before["status"] == "draft"
    assert ticket_updates[0].after["status"] == "review"

    wi_creates = [d for d in res.diff if d.entity_type == "WorkItem" and d.op == "CREATE"]
    assert len(wi_creates) == 1
    assert wi_creates[0].entity_id == "WI-AUTOFLUSH-1"

    # Post-Commit push MUST have fired!
    assert len(received) == 1
    assert received[0].command_id == "WI-AUTOFLUSH-1"

    # Ledger MUST record the non-empty diff!
    ledger = rt.ledger(limit=20)
    action_entry = next(e for e in ledger if e["action_name"] == "Ticket.legal_transition_and_dispatch_then_query")
    assert any(d["entity_type"] == "Ticket" and d["after"].get("status") == "review" for d in action_entry["diff"])


def test_work_item_sender_cannot_complete_or_reject_target_task_but_can_cancel() -> None:
    """Bug #2: from_role cannot start/complete/reject a task targeting another organ, but CAN cancel."""
    rt = OntologyRuntime(_REG_ONTO, auto_dispatch=False)
    req = rt.osdk(Actor(actor_id="u1", role="Requester"))
    organ = rt.osdk(Actor(actor_id="o1", role="ApprovalOrgan"))

    req.actions.invoke("create_ticket", ticket_id="T-3")
    req.actions.invoke(
        "Ticket.legal_transition_and_dispatch_then_query",
        ticket_id="T-3",
        work_item_id="WI-SOD-1",
        target="ApprovalOrgan",
    )

    # Sender (Requester) MUST NOT be able to start, complete, or reject ApprovalOrgan's task!
    with pytest.raises(PermissionDeniedError):
        req.work_items.start("WI-SOD-1")
    with pytest.raises(PermissionDeniedError):
        req.work_items.complete("WI-SOD-1", resolution="self-approved!")
    with pytest.raises(PermissionDeniedError):
        req.work_items.reject("WI-SOD-1", reason="self-rejected!")

    # Target (ApprovalOrgan) CAN start and complete it.
    organ.work_items.start("WI-SOD-1")
    organ.work_items.complete("WI-SOD-1", resolution="legitimate organ approval")
    assert organ.objects(WorkItem).get("WI-SOD-1").status == "COMPLETED"

    # Sender (Requester) CAN still cancel a pending WorkItem it dispatched.
    req.actions.invoke("create_ticket", ticket_id="T-4")
    req.actions.invoke(
        "Ticket.legal_transition_and_dispatch_then_query",
        ticket_id="T-4",
        work_item_id="WI-SOD-2",
        target="ApprovalOrgan",
    )
    req.actions.invoke("WorkItem.cancel", item_id="WI-SOD-2", reason="requester withdrew")
    assert req.objects(WorkItem).get("WI-SOD-2").status == "CANCELLED"


def test_adapters_use_least_privilege_actor_role_in_ledger() -> None:
    """Bug #3: OrganAdapter, CounterpartyAdapter & ServiceAdapter must not log actor_role='admin'."""
    rt = OntologyRuntime(_REG_ONTO)
    rt.bind(_REG_ORGAN, OrganAdapter(executor=lambda cmd: OrganArtifact(True, "approved", {"ok": True})))
    rt.bind(
        _REG_PARTNER,
        CounterpartyAdapter(negotiator=lambda env: CounterpartyResponse(True, "accepted", {"ack": True})),
    )
    rt.bind(_REG_SVC, ServiceAdapter({"approve": lambda ticket_id: {"logged": ticket_id}}))

    req = rt.osdk(Actor(actor_id="u1", role="Requester"))
    for idx, target in enumerate(("ApprovalOrgan", "PartnerCorp", "AuditService"), start=1):
        tid = f"T-LP-{idx}"
        req.actions.invoke("create_ticket", ticket_id=tid)
        req.actions.invoke(
            "Ticket.legal_transition_and_dispatch_then_query",
            ticket_id=tid,
            work_item_id=f"WI-LP-{idx}",
            target=target,
        )

    ledger = rt.ledger(limit=50)
    organ_rows = [r for r in ledger if r["actor_id"] == "organ:ApprovalOrgan"]
    cp_rows = [r for r in ledger if r["actor_id"] == "counterparty:PartnerCorp"]
    svc_rows = [r for r in ledger if r["actor_id"] == "adapter:service:AuditService"]

    assert organ_rows and all(r["actor_role"] == "ApprovalOrgan" for r in organ_rows)
    assert cp_rows and all(r["actor_role"] == "PartnerCorp" for r in cp_rows)
    assert svc_rows and all(r["actor_role"] == "AuditService" for r in svc_rows)


def test_clock_schedule_after_and_advance_ergonomics() -> None:
    """DX #4: Clock.schedule_after and Clock.advance(hours=...) work cleanly."""
    t0 = datetime(2026, 12, 12, 0, 0, tzinfo=timezone.utc)
    rt = OntologyRuntime(_REG_ONTO, auto_dispatch=False, start_time=t0)
    req = rt.osdk(Actor(actor_id="u1", role="Requester"))
    req.actions.invoke("create_ticket", ticket_id="T-CLK")
    req.actions.invoke(
        "Ticket.legal_transition_and_dispatch_then_query",
        ticket_id="T-CLK",
        work_item_id="WI-CLK-1",
        target="ApprovalOrgan",
    )

    rt.clock.schedule_after(
        timedelta(hours=24),
        actor=Actor(actor_id="clock", role="ClockDaemon"),
        action="Ticket.expire_ticket",
        ticket_id="T-CLK",
    )
    assert rt.clock.advance(hours=23) == []
    assert req.objects(_REG_TICKET).get("T-CLK").status == "review"

    fired = rt.clock.advance(hours=2)
    assert len(fired) == 1
    assert fired[0].status == "COMMITTED"
    assert req.objects(_REG_TICKET).get("T-CLK").status == "cancelled"
