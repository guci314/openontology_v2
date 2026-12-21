"""Appliance after-sales repair (dispatch -> completion) domain — pure PIM 2 x 2 ontology.

This module is the *brain layer* (M1 · PIM) of household-appliance after-sales repair:

    intake -> schedule -> dispatch -> on-site diagnosis -> repair -> completion

Strict 2 x 2 neuro-symbolic matrix (ZERO SQLAlchemy, ZERO DB driver, ZERO HTTP/IO,
ZERO ``overlay`` / ``Automation`` concepts):

* CNS Symbolic — ``Entity``:
    ``ApplianceUnit``        appliance asset master data (serial / model / brand / purchase date /
                             warranty expiry / customer reference)
    ``RepairTicket``         repair ticket with an explicit state machine
                             reported -> scheduled -> dispatched -> diagnosing -> repairing -> completed
                             (branches: rejected / cancelled)
    ``ServiceVisit``         on-site service record (check-in / diagnosis findings / repair findings /
                             completion duration / warranty claim flag)
    ``RepairDispatchOrder``  M1 specialization of ``WorkItem``: the dispatch order
                             (engineer / slot / priority), dispatched -> accepted -> arrived -> done
                             (branch: cancelled)
* CNS Connectionist — ``Role`` (@sop):
    ``CallCenterAgent``  intake + dispatch scheduling
    ``FieldEngineer``    accept / arrive / diagnose / repair / report completion
    ``ServiceManager``   exception arbitration (re-dispatch, cancellation, completion disputes)
* Peripheral Symbolic — ``ServiceInterface``: ``LegacyRepairSystemService``
    (one-way ticket-status push ``push_ticket_status`` + read-only unit service history,
    exported as OpenAPI 3.1)
* Peripheral Connectionist — ``AgentInterface``:
    ``FeishuRepairBot``  (``trust="organ"``)       dispatch cards / completion notices
    ``CustomerContact``  (``trust="counterparty"``) visit-time confirmation / completion acceptance
                          (A2A, zero trust)

The cross-boundary neural signal is always a ``WorkItem``: ``RepairDispatchOrder`` is this domain's
only M1 specialization; every other collaboration (customer confirmation, Feishu notification,
legacy-system write-back) is a plain ``WorkItem`` pushed by the Runtime *after* the DB COMMIT
(zero polling, zero in-transaction IO).

Governed invariants enforced here (every state change goes through a governed ``@action``):

1. no dispatch order => ticket must not be in a dispatched state: entering ``dispatched`` creates
   the ``RepairDispatchOrder`` in the *same* transaction, and the global ``@invariant``
   ``DISPATCHED_TICKET_NEEDS_DISPATCH_ORDER`` backstops any bypass write. ``start_diagnosis``
   additionally requires the dispatch order to be ``accepted`` (or already ``arrived``).
2. the dispatch order must be ``done`` before the ticket reaches ``completed``.
3. completion requires a ``ServiceVisit`` repair conclusion, and its warranty claim flag must match
   the ticket's warranty coverage (action-level double check + global ``@invariant``
   ``WARRANTY_FLAG_CONSISTENCY``).
4. illegal FSM transitions raise ``ILLEGAL_FSM_TRANSITION``: the Runtime M2 gate validates every
   declared ``__transitions__`` table, so no ``@action`` can fake a state jump.
5. duplicate dispatch is rejected: a ticket may only have one *active* dispatch order at a time
   (local ``DUPLICATE_ACTIVE_DISPATCH_ORDER`` plus global ``@invariant``
   ``SINGLE_ACTIVE_DISPATCH_ORDER``).

Naming is channel-agnostic: no vendor / manufacturer name is hard-coded — ``brand`` is plain data.

Builder MCP note: this module imports only ``openontology`` + the standard library, so
``check_pim_gates`` (Gate 1 subprocess isolation), ``inspect_ontology`` and ``run_domain_tests``
can load it with zero side effects.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import ClassVar

from openontology import (
    AgentInterface,
    Entity,
    InvariantError,
    Ontology,
    Ref,
    Role,
    ServiceInterface,
    TxContext,
    WorkItem,
    action,
    field,
    readonly,
    skill,
    sop,
)

appliance_repair = Ontology("appliance_repair")

# ---------------------------------------------------------------------------
# Policy constants (plain data — no vendor names, no channel assumptions)
# ---------------------------------------------------------------------------
DEFAULT_ORG = "HQ"
DEFAULT_WARRANTY_MONTHS = 12
DEFAULT_WARRANTY_DAYS_PER_MONTH = 30
PRIORITIES = ("low", "normal", "high", "urgent")

#: Dispatch order statuses that still occupy the engineer / ticket (exactly one allowed per ticket).
ACTIVE_DISPATCH_STATUSES = ("dispatched", "accepted", "arrived")
#: Dispatch order status considered part of "dispatch exists" for the ticket-side backstop invariant.
KNOWN_DISPATCH_STATUSES = ("dispatched", "accepted", "arrived", "done", "cancelled")
#: Ticket statuses that must always be backed by a ``RepairDispatchOrder``.
DISPATCHED_TICKET_STATUSES = ("dispatched", "diagnosing", "repairing")

_FEISHU_ORGAN = "FeishuRepairBot"
_CUSTOMER_COUNTERPARTY = "CustomerContact"
_LEGACY_REPAIR_SYSTEM = "LegacyRepairSystemService"
_ENGINEER_ROLE = "FieldEngineer"


def _now() -> datetime:
    """UTC "now" (single time source helper for deterministic, timezone-aware stamps)."""
    return datetime.now(timezone.utc)


# =====================================================================
# Quadrant 1 (CNS · Symbolic): Entities
# =====================================================================
@appliance_repair.entity
class ApplianceUnit(Entity):
    """Appliance asset master data (serial number / model / brand / warranty period / customer)."""

    unit_id: str = field(primary_key=True)
    serial_no: str = field(index=True)
    model_code: str
    customer_id: str = field(index=True)
    org: str = field(default=DEFAULT_ORG, index=True, rls_tag=True)
    brand: str = ""
    install_address: str = ""
    purchase_date: date = field(default_factory=date.today)
    warranty_expiry: date = field(default_factory=date.today)

    @property
    def under_warranty(self) -> bool:
        """Whether the manufacturer warranty is still in force *today* (pure local computation)."""
        return date.today() <= self.warranty_expiry


@appliance_repair.entity
class RepairTicket(Entity):
    """Repair ticket — the backbone state machine of the after-sales repair flow."""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "reported": ("scheduled", "cancelled"),
        "scheduled": ("dispatched", "cancelled"),
        "dispatched": ("diagnosing", "cancelled"),
        "diagnosing": ("repairing", "rejected", "cancelled"),
        "repairing": ("completed", "cancelled"),
        "completed": (),
        "rejected": (),
        "cancelled": (),
    }

    ticket_id: str = field(primary_key=True)
    unit_id: Ref[ApplianceUnit]
    customer_id: str = field(index=True)
    org: str = field(default=DEFAULT_ORG, index=True, rls_tag=True)
    symptom: str = ""
    priority: str = "normal"
    status: str = field(default="reported", index=True)
    # Warranty snapshot taken at intake (never re-derived later: the ticket is a historical fact).
    warranty_covered: bool = False
    warranty_expiry: date | None = None
    # Scheduling / dispatch context.
    appointment_window: str = ""
    customer_time_confirmed: bool = False
    customer_time_note: str = ""
    engineer_id: str = ""
    active_dispatch_order_id: str = ""
    # Completion / closure context.
    completion_accepted: bool = False
    completion_note: str = ""
    reject_reason: str = ""
    cancel_reason: str = ""
    reported_at: datetime = field(default_factory=_now)
    completed_at: datetime | None = None

    # -- scheduling --------------------------------------------------------
    @action(
        roles=("CallCenterAgent",),
        description="受理后为工单安排上门时段，并向客户（counterparty）下发上门时间确认卡。",
    )
    def schedule(self, tx: TxContext, *, appointment_window: str, card_id: str = "") -> str:
        if self.status != "reported":
            raise InvariantError(
                f"Ticket {self.ticket_id} in status {self.status!r} cannot be re-scheduled",
                code="TICKET_NOT_REPORTED",
            )
        if not appointment_window.strip():
            raise InvariantError(
                f"Ticket {self.ticket_id} scheduling requires a non-empty appointment_window",
                code="APPOINTMENT_WINDOW_REQUIRED",
            )
        self.appointment_window = appointment_window
        self.status = "scheduled"
        item_id = card_id or f"CONTACT-TIME-{self.ticket_id}"
        _enqueue(
            tx,
            item_id=item_id,
            from_role=tx.actor.role,
            to_target=_CUSTOMER_COUNTERPARTY,
            operation="confirm_visit_time",
            summary=f"客户确认上门时间：工单 {self.ticket_id} / {appointment_window}",
            payload={
                "ticket_id": self.ticket_id,
                "unit_id": self.unit_id,
                "customer_id": self.customer_id,
                "appointment_window": appointment_window,
                "priority": self.priority,
            },
        )
        return item_id

    @action(
        roles=("CallCenterAgent",),
        description="登记客户（counterparty）经 A2A 回传的上门时间确认结论（零信任：仅内部岗位可写入）。",
    )
    def record_customer_time_response(self, *, accepted: bool, note: str = "") -> None:
        if self.status != "scheduled":
            raise InvariantError(
                f"Ticket {self.ticket_id} in status {self.status!r} is not awaiting a customer time response",
                code="TICKET_NOT_SCHEDULED",
            )
        self.customer_time_confirmed = accepted
        if note:
            self.customer_time_note = note

    # -- dispatch ----------------------------------------------------------
    @action(
        roles=("CallCenterAgent",),
        description="派工：创建派工单（RepairDispatchOrder）与上门服务记录，并推送飞书派工卡片。",
    )
    def dispatch(
        self,
        tx: TxContext,
        *,
        engineer_id: str,
        slot: str = "",
        priority: str = "normal",
        dispatch_order_id: str = "",
        feishu_card_id: str = "",
        legacy_sync_work_item_id: str = "",
    ) -> str:
        if not engineer_id.strip():
            raise InvariantError(
                f"Ticket {self.ticket_id} dispatch requires an engineer_id",
                code="ENGINEER_REQUIRED",
            )
        if priority not in PRIORITIES:
            raise InvariantError(
                f"Unknown priority {priority!r}; expected one of {PRIORITIES}",
                code="INVALID_PRIORITY",
            )
        if not self.customer_time_confirmed:
            raise InvariantError(
                f"Ticket {self.ticket_id} cannot be dispatched before the customer confirms the visit time",
                code="CUSTOMER_TIME_NOT_CONFIRMED",
            )
        order_id, visit_id = _create_dispatch_bundle(
            tx,
            ticket=self,
            engineer_id=engineer_id,
            slot=slot or self.appointment_window,
            priority=priority,
            dispatch_order_id=dispatch_order_id,
        )
        self.engineer_id = engineer_id
        self.active_dispatch_order_id = order_id
        self.status = "dispatched"
        _enqueue(
            tx,
            item_id=feishu_card_id or f"FEISHU-DISPATCH-{order_id}",
            from_role=tx.actor.role,
            to_target=_FEISHU_ORGAN,
            operation="push_dispatch_card",
            summary=f"飞书派工卡片：工单 {self.ticket_id} -> 工程师 {engineer_id}",
            payload={
                "ticket_id": self.ticket_id,
                "dispatch_order_id": order_id,
                "service_visit_id": visit_id,
                "unit_id": self.unit_id,
                "engineer_id": engineer_id,
                "priority": priority,
                "appointment_window": slot or self.appointment_window,
                "warranty_covered": self.warranty_covered,
            },
        )
        if legacy_sync_work_item_id:
            _enqueue_legacy_status_push(
                tx, work_item_id=legacy_sync_work_item_id, ticket=self, status="dispatched"
            )
        return order_id

    @action(
        roles=("ServiceManager",),
        description="仲裁改派：旧派遣单已撤销时，为仍处于 dispatched 的工单重新创建派遣单（禁止重复活动派遣单）。",
    )
    def reassign_engineer(
        self,
        tx: TxContext,
        *,
        engineer_id: str,
        slot: str = "",
        reason: str = "",
        priority: str = "normal",
        dispatch_order_id: str = "",
        feishu_card_id: str = "",
    ) -> str:
        if self.status != "dispatched":
            raise InvariantError(
                f"Ticket {self.ticket_id} in status {self.status!r} is not awaiting dispatch arbitration",
                code="TICKET_NOT_AWAITING_DISPATCH",
            )
        if not engineer_id.strip():
            raise InvariantError(
                f"Ticket {self.ticket_id} reassignment requires an engineer_id",
                code="ENGINEER_REQUIRED",
            )
        if priority not in PRIORITIES:
            raise InvariantError(
                f"Unknown priority {priority!r}; expected one of {PRIORITIES}",
                code="INVALID_PRIORITY",
            )
        live = _active_dispatch_orders(tx, self.ticket_id)
        if live:
            raise InvariantError(
                f"Ticket {self.ticket_id} already has active dispatch order {live[0].item_id}; "
                "cancel it before re-dispatching",
                code="DUPLICATE_ACTIVE_DISPATCH_ORDER",
            )
        order_id, visit_id = _create_dispatch_bundle(
            tx,
            ticket=self,
            engineer_id=engineer_id,
            slot=slot or self.appointment_window,
            priority=priority,
            dispatch_order_id=dispatch_order_id or f"DO-{self.ticket_id}-REASSIGN",
            reuse_pending_visit=True,
        )
        self.engineer_id = engineer_id
        self.active_dispatch_order_id = order_id
        _enqueue(
            tx,
            item_id=feishu_card_id or f"FEISHU-DISPATCH-{order_id}",
            from_role=tx.actor.role,
            to_target=_FEISHU_ORGAN,
            operation="push_dispatch_card",
            summary=f"飞书改派卡片：工单 {self.ticket_id} -> 工程师 {engineer_id}",
            payload={
                "ticket_id": self.ticket_id,
                "dispatch_order_id": order_id,
                "service_visit_id": visit_id,
                "engineer_id": engineer_id,
                "priority": priority,
                "reason": reason,
                "warranty_covered": self.warranty_covered,
            },
        )
        return order_id

    # -- on-site execution -------------------------------------------------
    @action(
        roles=(_ENGINEER_ROLE,),
        description="工程师到场开始诊断（要求派工单已被接单/已到场，且上门记录已签到）。",
    )
    def start_diagnosis(self, tx: TxContext, *, note: str = "") -> None:
        order = _require_dispatch_order(tx, self)
        if order.status not in ("accepted", "arrived"):
            raise InvariantError(
                f"Dispatch order {order.item_id} is still {order.status!r}; "
                "the engineer must accept it before diagnosis",
                code="DISPATCH_NOT_ACCEPTED",
            )
        visit = _require_visit(tx, self)
        if visit.status != "checked_in":
            raise InvariantError(
                f"ServiceVisit {visit.visit_id} is {visit.status!r}; the engineer must check in on site first",
                code="VISIT_NOT_CHECKED_IN",
            )
        self.status = "diagnosing"

    @action(
        roles=(_ENGINEER_ROLE,),
        description="诊断完成、开始维修（要求上门记录已登记诊断结论）。",
    )
    def begin_repair(self, tx: TxContext, *, plan: str = "") -> None:
        visit = _require_visit(tx, self)
        if visit.status != "diagnosed":
            raise InvariantError(
                f"ServiceVisit {visit.visit_id} is {visit.status!r}; record a diagnosis conclusion first",
                code="VISIT_NOT_DIAGNOSED",
            )
        if plan:
            visit.repair_findings = plan
        self.status = "repairing"

    @action(
        roles=(_ENGINEER_ROLE,),
        description="完工上报：要求派遣单 done、上门记录已完工且结论齐全、保修标记与工单一致。",
    )
    def complete_repair(
        self,
        tx: TxContext,
        *,
        summary: str = "",
        legacy_sync_work_item_id: str = "",
        feishu_card_id: str = "",
        acceptance_card_id: str = "",
    ) -> None:
        order = _require_dispatch_order(tx, self)
        if order.status != "done":
            raise InvariantError(
                f"Dispatch order {order.item_id} is {order.status!r}; it must be done before completion",
                code="DISPATCH_NOT_DONE",
            )
        visit = _require_visit(tx, self)
        if visit.status != "completed":
            raise InvariantError(
                f"ServiceVisit {visit.visit_id} is {visit.status!r}; the visit must be completed first",
                code="VISIT_NOT_COMPLETED",
            )
        if not visit.repair_findings.strip():
            raise InvariantError(
                f"ServiceVisit {visit.visit_id} has no repair conclusion; completion is forbidden",
                code="VISIT_CONCLUSION_MISSING",
            )
        if visit.warranty_claim != self.warranty_covered:
            raise InvariantError(
                f"ServiceVisit {visit.visit_id} warranty_claim={visit.warranty_claim} disagrees with "
                f"ticket {self.ticket_id} warranty_covered={self.warranty_covered}",
                code="WARRANTY_FLAG_MISMATCH",
            )
        if summary:
            self.completion_note = summary
        self.completed_at = _now()
        self.status = "completed"
        _enqueue(
            tx,
            item_id=acceptance_card_id or f"CONTACT-ACCEPT-{self.ticket_id}",
            from_role=tx.actor.role,
            to_target=_CUSTOMER_COUNTERPARTY,
            operation="confirm_completion",
            summary=f"客户完工验收确认：工单 {self.ticket_id}",
            payload={
                "ticket_id": self.ticket_id,
                "unit_id": self.unit_id,
                "engineer_id": self.engineer_id,
                "dispatch_order_id": order.item_id,
                "warranty_covered": self.warranty_covered,
                "repair_findings": visit.repair_findings,
                "duration_minutes": visit.duration_minutes,
            },
        )
        _enqueue(
            tx,
            item_id=feishu_card_id or f"FEISHU-DONE-{self.ticket_id}",
            from_role=tx.actor.role,
            to_target=_FEISHU_ORGAN,
            operation="notify_completion",
            summary=f"飞书完工通知：工单 {self.ticket_id}",
            payload={
                "ticket_id": self.ticket_id,
                "engineer_id": self.engineer_id,
                "duration_minutes": visit.duration_minutes,
                "warranty_covered": self.warranty_covered,
            },
        )
        if legacy_sync_work_item_id:
            _enqueue_legacy_status_push(
                tx, work_item_id=legacy_sync_work_item_id, ticket=self, status="completed"
            )

    # -- closure / arbitration --------------------------------------------
    @action(
        roles=("CallCenterAgent", "ServiceManager"),
        description="登记客户（counterparty）经 A2A 回传的完工验收结论；客户异议升级给服务经理仲裁。",
    )
    def record_completion_acceptance(
        self,
        tx: TxContext,
        *,
        accepted: bool,
        note: str = "",
        dispute_card_id: str = "",
    ) -> str:
        if self.status != "completed":
            raise InvariantError(
                f"Ticket {self.ticket_id} in status {self.status!r} is not awaiting completion acceptance",
                code="TICKET_NOT_COMPLETED",
            )
        self.completion_accepted = accepted
        self.completion_note = note
        if accepted:
            return ""
        item_id = dispute_card_id or f"ARBITRATE-{self.ticket_id}"
        _enqueue(
            tx,
            item_id=item_id,
            from_role=tx.actor.role,
            to_target="ServiceManager",
            operation="arbitrate_completion_dispute",
            summary=f"完工验收争议仲裁：工单 {self.ticket_id}",
            payload={
                "ticket_id": self.ticket_id,
                "unit_id": self.unit_id,
                "engineer_id": self.engineer_id,
                "note": note,
            },
        )
        return item_id

    @action(
        roles=("CallCenterAgent", "ServiceManager"),
        description="客户拒绝维修方案：工单转入 rejected 分支，并撤销进行中的派工单与上门记录。",
    )
    def reject_repair(self, tx: TxContext, *, reason: str) -> None:
        if not reason.strip():
            raise InvariantError(
                f"Ticket {self.ticket_id} rejection requires a non-empty reason",
                code="REJECT_REASON_REQUIRED",
            )
        self.reject_reason = reason
        self.status = "rejected"
        _cancel_live_execution(tx, self)

    @action(
        roles=("CallCenterAgent", "ServiceManager"),
        description="客户撤单/工单作废：工单转入 cancelled 分支，并撤销进行中的派工单与上门记录。",
    )
    def cancel(self, tx: TxContext, *, reason: str = "", legacy_sync_work_item_id: str = "") -> None:
        if not reason.strip():
            raise InvariantError(
                f"Ticket {self.ticket_id} cancellation requires a non-empty reason",
                code="CANCEL_REASON_REQUIRED",
            )
        self.cancel_reason = reason
        self.status = "cancelled"
        _cancel_live_execution(tx, self)
        if legacy_sync_work_item_id:
            _enqueue_legacy_status_push(
                tx, work_item_id=legacy_sync_work_item_id, ticket=self, status="cancelled"
            )


@appliance_repair.entity
class ServiceVisit(Entity):
    """On-site service record: check-in, diagnosis conclusion, repair conclusion, completion duration."""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "pending": ("checked_in", "cancelled"),
        "checked_in": ("diagnosed", "cancelled"),
        "diagnosed": ("completed", "cancelled"),
        "completed": (),
        "cancelled": (),
    }

    visit_id: str = field(primary_key=True)
    ticket_id: Ref[RepairTicket]
    dispatch_order_id: Ref[RepairDispatchOrder]
    engineer_id: str = field(index=True)
    org: str = field(default=DEFAULT_ORG, index=True, rls_tag=True)
    status: str = field(default="pending", index=True)
    check_in_at: datetime | None = None
    check_out_at: datetime | None = None
    diagnosis_findings: str = ""
    repair_findings: str = ""
    duration_minutes: int = 0
    warranty_claim: bool = False

    @action(
        roles=(_ENGINEER_ROLE,),
        description="登记诊断结论（上门记录 checked_in -> diagnosed）。",
    )
    def record_diagnosis(self, tx: TxContext, *, diagnosis: str, note: str = "") -> None:
        ticket = tx.require(RepairTicket, self.ticket_id)
        if ticket.status != "diagnosing":
            raise InvariantError(
                f"Ticket {ticket.ticket_id} is {ticket.status!r}; diagnosis can only be recorded while diagnosing",
                code="TICKET_NOT_DIAGNOSING",
            )
        if not diagnosis.strip():
            raise InvariantError(
                f"ServiceVisit {self.visit_id} requires a non-empty diagnosis conclusion",
                code="DIAGNOSIS_CONCLUSION_REQUIRED",
            )
        self.diagnosis_findings = diagnosis
        self.status = "diagnosed"

    @action(
        roles=(_ENGINEER_ROLE,),
        description="登记维修结论与完工时长（上门记录 diagnosed -> completed），保修标记必须与工单一致。",
    )
    def complete_visit(
        self,
        tx: TxContext,
        *,
        repair_findings: str,
        duration_minutes: int,
        warranty_claim: bool,
        note: str = "",
    ) -> None:
        if not repair_findings.strip():
            raise InvariantError(
                f"ServiceVisit {self.visit_id} requires a non-empty repair conclusion",
                code="VISIT_CONCLUSION_MISSING",
            )
        if duration_minutes < 0:
            raise InvariantError(
                f"ServiceVisit {self.visit_id} duration {duration_minutes} must be >= 0",
                code="VISIT_DURATION_NEGATIVE",
            )
        ticket = tx.require(RepairTicket, self.ticket_id)
        if ticket.status != "repairing":
            raise InvariantError(
                f"Ticket {ticket.ticket_id} is {ticket.status!r}; the visit can only be completed while repairing",
                code="TICKET_NOT_REPAIRING",
            )
        if bool(warranty_claim) != bool(ticket.warranty_covered):
            raise InvariantError(
                f"ServiceVisit {self.visit_id} warranty_claim={warranty_claim} disagrees with "
                f"ticket {ticket.ticket_id} warranty_covered={ticket.warranty_covered}",
                code="WARRANTY_FLAG_MISMATCH",
            )
        self.repair_findings = repair_findings
        self.duration_minutes = duration_minutes
        self.warranty_claim = warranty_claim
        self.check_out_at = _now()
        if note:
            self.diagnosis_findings = f"{self.diagnosis_findings}\n{note}".strip()
        self.status = "completed"


@appliance_repair.entity
class RepairDispatchOrder(WorkItem):
    """M1 specialization of the M2 ``WorkItem`` neural signal: the dispatch order.

    ``to_target="FieldEngineer"``: the Post-Commit bus only ever pushes this item to the engineer's
    inbox, and the Runtime ``WorkItem`` guard therefore only lets ``FieldEngineer`` drive its FSM
    (``dispatched -> accepted -> arrived -> done``, branch ``cancelled``). Business context
    (ticket / engineer / slot / priority) travels with the item so the peripheral adapter never needs
    to read brain entities.
    """

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "dispatched": ("accepted", "cancelled"),
        "accepted": ("arrived", "cancelled"),
        "arrived": ("done", "cancelled"),
        "done": (),
        "cancelled": (),
    }

    ticket_id: Ref[RepairTicket]
    engineer_id: str = field(index=True)
    appointment_slot: str = ""
    priority: str = "normal"
    org: str = field(default=DEFAULT_ORG, index=True, rls_tag=True)
    accepted_at: datetime | None = None
    arrived_at: datetime | None = None
    done_at: datetime | None = None
    note: str = ""

    @action(roles=(_ENGINEER_ROLE,), description="工程师接单（派工单 dispatched -> accepted）。")
    def accept_dispatch(self, *, note: str = "") -> None:
        self.accepted_at = _now()
        self.note = note
        self.status = "accepted"

    @action(
        roles=(_ENGINEER_ROLE,),
        description="工程师到场签到（派工单 accepted -> arrived，同时把上门记录置为 checked_in）。",
    )
    def arrive_on_site(self, tx: TxContext, *, note: str = "") -> None:
        self.arrived_at = _now()
        self.note = note
        self.status = "arrived"
        visit = _require_visit_by_ticket_id(tx, self.ticket_id)
        if visit.status != "pending":
            raise InvariantError(
                f"ServiceVisit {visit.visit_id} is {visit.status!r}; cannot check in twice",
                code="SERVICE_VISIT_ALREADY_CHECKED_IN",
            )
        visit.check_in_at = self.arrived_at
        visit.status = "checked_in"

    @action(
        roles=(_ENGINEER_ROLE,),
        description="现场作业结束结单（派工单 arrived -> done，要求上门记录已完工）。",
    )
    def mark_done(self, tx: TxContext, *, note: str = "") -> None:
        visit = _require_visit_by_ticket_id(tx, self.ticket_id)
        if visit.status != "completed":
            raise InvariantError(
                f"ServiceVisit {visit.visit_id} is {visit.status!r}; complete the visit before closing the order",
                code="VISIT_NOT_COMPLETED",
            )
        self.done_at = _now()
        self.note = note
        self.status = "done"

    @action(
        roles=(_ENGINEER_ROLE,),
        description="工程师拒单（派工单 dispatched -> cancelled），工单仍留在 dispatched 等待服务经理改派。",
    )
    def decline_dispatch(self, tx: TxContext, *, reason: str = "") -> None:
        if not reason.strip():
            raise InvariantError(
                f"Dispatch order {self.item_id} decline requires a non-empty reason",
                code="DECLINE_REASON_REQUIRED",
            )
        self.note = reason
        self.status = "cancelled"
        ticket = tx.require(RepairTicket, self.ticket_id)
        if ticket.active_dispatch_order_id == self.item_id:
            ticket.active_dispatch_order_id = ""


# =====================================================================
# Cross-entity helpers (pure local computation, zero IO)
# =====================================================================
def _enqueue(
    tx: TxContext,
    *,
    item_id: str,
    from_role: str,
    to_target: str,
    operation: str,
    summary: str,
    payload: dict,
) -> str:
    """Create one OPEN ``WorkItem`` inside the current transaction (the only outbound signal)."""
    tx.add(
        WorkItem(
            item_id=item_id,
            from_role=from_role,
            to_target=to_target,
            operation=operation,
            summary=summary,
            payload=dict(payload),
            status="OPEN",
        )
    )
    return item_id


def _active_dispatch_orders(tx: TxContext, ticket_id: str) -> list:
    """Return the ticket's currently *active* dispatch orders (at most one is ever allowed)."""
    return [
        order
        for order in tx.query(RepairDispatchOrder, ticket_id=ticket_id)
        if order.status in ACTIVE_DISPATCH_STATUSES
    ]


def _require_dispatch_order(tx: TxContext, ticket: "RepairTicket"):
    """Resolve the ticket's live dispatch order, or raise the governed 'not dispatched' error."""
    if ticket.active_dispatch_order_id:
        order = tx.get(RepairDispatchOrder, ticket.active_dispatch_order_id)
        if order is not None:
            return order
    live = _active_dispatch_orders(tx, ticket.ticket_id)
    if live:
        return live[0]
    raise InvariantError(
        f"Ticket {ticket.ticket_id} is {ticket.status!r} but has no live RepairDispatchOrder "
        "(未派工不得进入派工/维修态)",
        code="DISPATCH_ORDER_REQUIRED",
    )


def _visit_by_ticket(tx: TxContext, ticket_id: str):
    """Return the single service visit of a ticket (by construction exactly one per ticket)."""
    visits = tx.query(ServiceVisit, ticket_id=ticket_id)
    return visits[0] if visits else None


def _require_visit(tx: TxContext, ticket: "RepairTicket"):
    visit = _visit_by_ticket(tx, ticket.ticket_id)
    if visit is None:
        raise InvariantError(
            f"Ticket {ticket.ticket_id} has no ServiceVisit record",
            code="SERVICE_VISIT_NOT_FOUND",
        )
    return visit


def _require_visit_by_ticket_id(tx: TxContext, ticket_id: str):
    visit = _visit_by_ticket(tx, ticket_id)
    if visit is None:
        raise InvariantError(
            f"Ticket {ticket_id} has no ServiceVisit record",
            code="SERVICE_VISIT_NOT_FOUND",
        )
    return visit


def _create_dispatch_bundle(
    tx: TxContext,
    *,
    ticket: "RepairTicket",
    engineer_id: str,
    slot: str,
    priority: str,
    dispatch_order_id: str,
    reuse_pending_visit: bool = False,
) -> tuple[str, str]:
    """Create the dispatch order + service visit pair atomically (the only dispatch write path)."""
    order_id = dispatch_order_id or f"DO-{ticket.ticket_id}"
    if tx.get(RepairDispatchOrder, order_id) is not None:
        raise InvariantError(
            f"Dispatch order {order_id} already exists",
            code="DISPATCH_ORDER_ALREADY_EXISTS",
        )
    tx.add(
        RepairDispatchOrder(
            item_id=order_id,
            from_role=tx.actor.role,
            to_target=_ENGINEER_ROLE,
            operation="accept_dispatch",
            summary=f"派工单：工单 {ticket.ticket_id} -> 工程师 {engineer_id}",
            payload={
                "ticket_id": ticket.ticket_id,
                "unit_id": ticket.unit_id,
                "engineer_id": engineer_id,
                "priority": priority,
                "appointment_slot": slot,
                "warranty_covered": ticket.warranty_covered,
            },
            status="dispatched",
            ticket_id=ticket.ticket_id,
            engineer_id=engineer_id,
            appointment_slot=slot,
            priority=priority,
            org=ticket.org,
        )
    )
    visit = _visit_by_ticket(tx, ticket.ticket_id)
    if visit is None:
        visit_id = f"VISIT-{ticket.ticket_id}"
        tx.add(
            ServiceVisit(
                visit_id=visit_id,
                ticket_id=ticket.ticket_id,
                dispatch_order_id=order_id,
                engineer_id=engineer_id,
                org=ticket.org,
                status="pending",
            )
        )
        return order_id, visit_id
    if not reuse_pending_visit or visit.status != "pending":
        raise InvariantError(
            f"ServiceVisit {visit.visit_id} is {visit.status!r}; cannot re-dispatch an already started visit",
            code="SERVICE_VISIT_ALREADY_STARTED",
        )
    visit.dispatch_order_id = order_id
    visit.engineer_id = engineer_id
    return order_id, visit.visit_id


def _cancel_live_execution(tx: TxContext, ticket: "RepairTicket") -> None:
    """Cascade a terminal ticket outcome onto its in-flight dispatch order / service visit."""
    order = None
    if ticket.active_dispatch_order_id:
        order = tx.get(RepairDispatchOrder, ticket.active_dispatch_order_id)
    if order is not None and order.status in ACTIVE_DISPATCH_STATUSES:
        order.status = "cancelled"
        order.note = order.note or "cancelled with ticket"
    ticket.active_dispatch_order_id = ""
    for visit in tx.query(ServiceVisit, ticket_id=ticket.ticket_id):
        if visit.status in ("pending", "checked_in", "diagnosed"):
            visit.status = "cancelled"


def _enqueue_legacy_status_push(
    tx: TxContext,
    *,
    work_item_id: str,
    ticket: "RepairTicket",
    status: str,
) -> None:
    """Enqueue (never perform!) a legacy repair-system status write-back intent.

    The physical HTTP/SOAP/DB write happens in the bound ``LegacyRepairSystemService`` adapter
    *after* COMMIT — this method only records the intent inside the transaction (Gate 3).
    """
    _enqueue(
        tx,
        item_id=work_item_id,
        from_role=tx.actor.role,
        to_target=_LEGACY_REPAIR_SYSTEM,
        operation="push_ticket_status",
        summary=f"向存量维修系统单向下推工单 {ticket.ticket_id} 状态 {status}",
        payload={
            "ticket_id": ticket.ticket_id,
            "unit_id": ticket.unit_id,
            "status": status,
            "engineer_id": ticket.engineer_id,
            "warranty_covered": ticket.warranty_covered,
            "org": ticket.org,
        },
    )


# =====================================================================
# Governed cross-entity @actions (sole write gateway for master data)
# =====================================================================
@appliance_repair.action(
    roles=("CallCenterAgent",),
    description="登记家电资产主数据（序列号/型号/品牌/购买日/保修月数 -> 保修到期日）。",
)
def register_appliance(
    tx: TxContext,
    unit_id: str,
    serial_no: str,
    model_code: str,
    customer_id: str,
    org: str = DEFAULT_ORG,
    brand: str = "",
    install_address: str = "",
    purchase_date: date | None = None,
    warranty_months: int = DEFAULT_WARRANTY_MONTHS,
) -> str:
    if tx.get(ApplianceUnit, unit_id) is not None:
        raise InvariantError(
            f"ApplianceUnit {unit_id} already exists",
            code="APPLIANCE_UNIT_ALREADY_EXISTS",
        )
    if not serial_no.strip():
        raise InvariantError(
            "ApplianceUnit serial_no must be non-empty",
            code="SERIAL_NO_REQUIRED",
        )
    if warranty_months < 0:
        raise InvariantError(
            f"warranty_months {warranty_months} must be >= 0",
            code="WARRANTY_MONTHS_NEGATIVE",
        )
    duplicated = tx.query(ApplianceUnit, serial_no=serial_no)
    if duplicated:
        raise InvariantError(
            f"ApplianceUnit serial_no {serial_no!r} is already registered as {duplicated[0].unit_id}",
            code="APPLIANCE_SERIAL_ALREADY_REGISTERED",
        )
    purchased = purchase_date or date.today()
    tx.add(
        ApplianceUnit(
            unit_id=unit_id,
            serial_no=serial_no,
            model_code=model_code,
            customer_id=customer_id,
            org=org,
            brand=brand,
            install_address=install_address,
            purchase_date=purchased,
            warranty_expiry=purchased
            + timedelta(days=DEFAULT_WARRANTY_DAYS_PER_MONTH * warranty_months),
        )
    )
    return unit_id


@appliance_repair.action(
    roles=("CallCenterAgent",),
    description="受理报修：基于家电资产创建维修工单（reported），并按保修到期日快照保修覆盖标记。",
)
def report_repair(
    tx: TxContext,
    ticket_id: str,
    unit_id: str,
    symptom: str,
    priority: str = "normal",
    org: str = "",
    legacy_sync_work_item_id: str = "",
) -> str:
    unit = tx.require(ApplianceUnit, unit_id)
    if tx.get(RepairTicket, ticket_id) is not None:
        raise InvariantError(
            f"RepairTicket {ticket_id} already exists",
            code="REPAIR_TICKET_ALREADY_EXISTS",
        )
    if not symptom.strip():
        raise InvariantError(
            "RepairTicket symptom must be non-empty",
            code="SYMPTOM_REQUIRED",
        )
    if priority not in PRIORITIES:
        raise InvariantError(
            f"Unknown priority {priority!r}; expected one of {PRIORITIES}",
            code="INVALID_PRIORITY",
        )
    ticket = RepairTicket(
        ticket_id=ticket_id,
        unit_id=unit_id,
        customer_id=unit.customer_id,
        org=org or unit.org,
        symptom=symptom,
        priority=priority,
        status="reported",
        warranty_covered=date.today() <= unit.warranty_expiry,
        warranty_expiry=unit.warranty_expiry,
    )
    tx.add(ticket)
    if legacy_sync_work_item_id:
        _enqueue_legacy_status_push(
            tx, work_item_id=legacy_sync_work_item_id, ticket=ticket, status="reported"
        )
    return ticket_id


@appliance_repair.action(
    roles=("CallCenterAgent", _ENGINEER_ROLE, "ServiceManager"),
    description="向任意 Role / ServiceInterface / AgentInterface 投递一条 WorkItem 神经信号。",
)
def send_work_item(
    tx: TxContext,
    item_id: str,
    to_target: str,
    summary: str,
    operation: str = "",
    payload: dict | None = None,
) -> str:
    _enqueue(
        tx,
        item_id=item_id,
        from_role=tx.actor.role,
        to_target=to_target,
        operation=operation,
        summary=summary,
        payload=dict(payload or {}),
    )
    return item_id


# =====================================================================
# Quadrant 2 (CNS · Connectionist): Internal Roles (@sop)
# =====================================================================
@appliance_repair.role
class CallCenterAgent(Role):
    """After-sales intake agent: receives the fault report, schedules the visit, dispatches the engineer."""

    allowed_actions = (
        register_appliance,
        report_repair,
        send_work_item,
        RepairTicket.schedule,
        RepairTicket.record_customer_time_response,
        RepairTicket.dispatch,
        RepairTicket.record_completion_acceptance,
        RepairTicket.reject_repair,
        RepairTicket.cancel,
    )
    can_delegate_to = (_CUSTOMER_COUNTERPARTY, _FEISHU_ORGAN)

    @sop(trigger="客户报修来电/在线报修单落地，工单处于 reported")
    def intake_and_dispatch(self) -> str:
        """
        1. 若家电资产尚未登记，先用 register_appliance 建立 ApplianceUnit（保修到期日决定免单口径）。
        2. 用 report_repair 创建 RepairTicket（reported）。
        3. 用 RepairTicket.schedule 安排上门时段，系统自动向 CustomerContact 下发时间确认卡。
        4. 收到客户 A2A 回复后，用 RepairTicket.record_customer_time_response 登记确认结论。
        5. 客户确认后，用 RepairTicket.dispatch 创建 RepairDispatchOrder（派工单）与 ServiceVisit，
           飞书派工卡片自动推送给 FeishuRepairBot；若客户改期/撤单，用 RepairTicket.cancel 并说明原因。
        """


@appliance_repair.role
class FieldEngineer(Role):
    """Field engineer: accepts the dispatch, checks in on site, diagnoses, repairs, reports completion."""

    allowed_actions = (
        send_work_item,
        RepairDispatchOrder.accept_dispatch,
        RepairDispatchOrder.arrive_on_site,
        RepairDispatchOrder.mark_done,
        RepairDispatchOrder.decline_dispatch,
        RepairTicket.start_diagnosis,
        RepairTicket.begin_repair,
        RepairTicket.complete_repair,
        ServiceVisit.record_diagnosis,
        ServiceVisit.complete_visit,
    )
    can_delegate_to = (_CUSTOMER_COUNTERPARTY, _FEISHU_ORGAN)

    @sop(trigger="FieldEngineer 收件箱出现 RepairDispatchOrder（派工单）")
    def execute_service_visit(self) -> str:
        """
        1. 先读派工单（工程师/时段/优先级）；不能上门时用 RepairDispatchOrder.decline_dispatch 说明拒单原因。
        2. 接单：RepairDispatchOrder.accept_dispatch（dispatched -> accepted）。
        3. 到场：RepairDispatchOrder.arrive_on_site（accepted -> arrived），上门记录自动签到。
        4. 诊断：RepairTicket.start_diagnosis 后调用 ServiceVisit.record_diagnosis 登记诊断结论。
        5. 报价/客户同意后 RepairTicket.begin_repair 开始维修，完成后 ServiceVisit.complete_visit
           登记维修结论、完工时长与保修标记（必须与工单保修标记一致）。
        6. 结单：RepairDispatchOrder.mark_done（arrived -> done），最后 RepairTicket.complete_repair
           上报完工；系统自动向 CustomerContact 下发验收确认卡、向 FeishuRepairBot 推送完工通知。
        """


@appliance_repair.role
class ServiceManager(Role):
    """Service manager: arbitrates stalls and disputes (re-dispatch, cancellation, completion disputes)."""

    allowed_actions = (
        send_work_item,
        RepairTicket.reassign_engineer,
        RepairTicket.record_completion_acceptance,
        RepairTicket.reject_repair,
        RepairTicket.cancel,
    )
    can_delegate_to = (_FEISHU_ORGAN, _ENGINEER_ROLE)

    @sop(trigger="出现派工超时/工程师拒单/完工验收争议的 WorkItem")
    def arbitrate_exceptions(self) -> str:
        """
        1. 工程师拒单（派遣单 cancelled）后，工单仍在 dispatched：用 RepairTicket.reassign_engineer 改派新工程师；
           若该工单仍存在活动派遣单，改派必须被 DUPLICATE_ACTIVE_DISPATCH_ORDER 拒绝，不得重复派工。
        2. 完工验收争议：用 RepairTicket.record_completion_acceptance(accepted=False) 记录异议，
           系统向 ServiceManager 投递仲裁 WorkItem；必要时用 RepairTicket.reject_repair 结束工单。
        3. 客户撤单/工单作废：RepairTicket.cancel 会级联撤销进行中的派遣单与上门记录。
        """


# =====================================================================
# Quadrant 3 (Peripheral · Symbolic): ServiceInterfaces (OpenAPI 3.1)
# =====================================================================
@appliance_repair.service_interface
class LegacyRepairSystemService(ServiceInterface):
    """Legacy repair system contract (one-way ticket status push + read-only unit service history)."""

    def push_ticket_status(
        self,
        ticket_id: str,
        status: str,
        engineer_id: str = "",
        note: str = "",
    ) -> dict:
        """Push one ticket status change to the legacy repair system (side effect, outbox only)."""

    @readonly
    def get_unit_service_history(self, serial_no: str) -> list[str]:
        """Read the legacy system's historical service records of one appliance (pure read-only)."""


# =====================================================================
# Quadrant 4 (Peripheral · Connectionist): AgentInterfaces (A2A Cards)
# =====================================================================
@appliance_repair.agent_interface
class FeishuRepairBot(AgentInterface):
    """Enterprise Feishu repair collaboration organ (trust="organ"): dispatch cards / completion notices."""

    trust = "organ"
    protocol = "human/feishu"

    @skill(input_modes=("dispatch_card",), output_modes=("acknowledgement",))
    def push_dispatch_card(self) -> str:
        """Render a RepairDispatchOrder as a Feishu card for the engineer and the intake agent."""

    @skill(input_modes=("completion_notice",), output_modes=("acknowledgement",))
    def notify_completion(self) -> str:
        """Notify the intake agent that the ticket is completed so customer acceptance can follow up."""


@appliance_repair.agent_interface
class CustomerContact(AgentInterface):
    """Customer side with independent will (trust="counterparty", A2A): visit-time & completion acceptance."""

    trust = "counterparty"
    protocol = "a2a/v1"

    @skill(
        input_modes=("appointment_offer",),
        output_modes=("appointment_acceptance", "appointment_rejection"),
    )
    def confirm_visit_time(self) -> str:
        """Confirm, decline or reschedule the proposed appliance repair visit window."""

    @skill(
        input_modes=("completion_acceptance_request",),
        output_modes=("completion_acceptance", "completion_dispute"),
    )
    def confirm_completion(self) -> str:
        """Accept the finished repair or raise a dispute for the service manager to arbitrate."""


# =====================================================================
# Global @invariants (never bypassable, even by a rogue @action)
# =====================================================================
@appliance_repair.invariant(code="DISPATCHED_TICKET_NEEDS_DISPATCH_ORDER")
def require_dispatch_order_for_dispatched_ticket(tx: TxContext) -> None:
    """Invariant 1: a dispatched/diagnosing/repairing ticket must always be backed by a dispatch order."""
    orders_by_ticket: dict[str, list] = {}
    for order in tx.query(RepairDispatchOrder):
        orders_by_ticket.setdefault(order.ticket_id, []).append(order)
    for ticket in tx.query(RepairTicket):
        if ticket.status in DISPATCHED_TICKET_STATUSES and not orders_by_ticket.get(ticket.ticket_id):
            raise InvariantError(
                f"Ticket {ticket.ticket_id} is {ticket.status!r} without any RepairDispatchOrder "
                "(未派工不得进入派工/维修态)",
                code="DISPATCHED_TICKET_NEEDS_DISPATCH_ORDER",
            )


@appliance_repair.invariant(code="SINGLE_ACTIVE_DISPATCH_ORDER")
def only_one_active_dispatch_order_per_ticket(tx: TxContext) -> None:
    """Invariant 5: the same ticket may never hold two active dispatch orders concurrently."""
    active: dict[str, list[str]] = {}
    for order in tx.query(RepairDispatchOrder):
        if order.status in ACTIVE_DISPATCH_STATUSES:
            active.setdefault(order.ticket_id, []).append(order.item_id)
    for ticket_id, order_ids in active.items():
        if len(order_ids) > 1:
            raise InvariantError(
                f"Ticket {ticket_id} has {len(order_ids)} active dispatch orders {sorted(order_ids)}; "
                "duplicate dispatch is forbidden",
                code="SINGLE_ACTIVE_DISPATCH_ORDER",
            )


@appliance_repair.invariant(code="WARRANTY_FLAG_CONSISTENCY")
def completed_visit_warranty_flag_matches_ticket(tx: TxContext) -> None:
    """Invariant 3 backstop: a completed visit's warranty claim must match the ticket warranty snapshot."""
    tickets = {ticket.ticket_id: ticket for ticket in tx.query(RepairTicket)}
    for visit in tx.query(ServiceVisit):
        if visit.status != "completed":
            continue
        ticket = tickets.get(visit.ticket_id)
        if ticket is not None and bool(visit.warranty_claim) != bool(ticket.warranty_covered):
            raise InvariantError(
                f"ServiceVisit {visit.visit_id} warranty_claim={visit.warranty_claim} disagrees with "
                f"ticket {ticket.ticket_id} warranty_covered={ticket.warranty_covered}",
                code="WARRANTY_FLAG_CONSISTENCY",
            )
