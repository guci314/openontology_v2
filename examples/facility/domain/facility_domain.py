"""Commercial-park facility repair-ticket domain — pure PIM (2 x 2 matrix).

ZERO SQLAlchemy, ZERO runtime imports, ZERO IO, ZERO overlay/Automation.

Matrix layout
-------------
* CNS Symbolic — ``Entity``:
    ``AssetUnit``          shop / equipment unit master data (unit_code, building, tenant_name)
    ``RepairTicket``       governed repair ticket with an explicit FSM
    ``DispatchWorkOrder``  M1 specialization of ``WorkItem``: the collaboration signal
                           pushed to the field-technician organ
* CNS Connectionist — ``Role``:
    ``DispatcherRole``     property dispatcher (@sop): triage, dispatch, resolve relay, close
* Peripheral Symbolic — ``ServiceInterface``:
    (none — the ontology has no outbound external service contract)
* Peripheral Connectionist — ``AgentInterface``:
    ``FieldTechnicianOrgan`` field technician terminal (``trust="organ"``, ontology-unaware)

RepairTicket FSM
----------------
``open -> dispatched -> in_progress -> resolved -> closed``
plus ``dispatched -> open`` (return to open for re-dispatch) and ``cancelled``
from ``open`` / ``dispatched`` / ``in_progress``.

Governed dynamics (every write is a ledgered ``@action``)
---------------------------------------------------------
1. ``create_repair_ticket`` only creates an ``open`` ticket against a registered
   ``AssetUnit``; the priority must be one of ``low / normal / urgent``.
2. ``update_ticket`` is the *only* way to change priority or description. It is
   rejected on terminal/resolved tickets.
3. ``dispatch`` requires an ``open`` ticket and a named technician, flips the ticket
   to ``dispatched`` and always emits a ``DispatchWorkOrder`` WorkItem targeted at
   ``FieldTechnicianOrgan`` (urgent dispatch is marked ``【紧急】`` in the summary).
   ``FieldTechnicianOrgan`` owns starting/completing/rejecting the ``DispatchWorkOrder``.
4. ``start_repair`` and ``resolve`` are **system-only** receipt-gated transitions
   (not exposed on ``DispatcherRole``):
   - ``start_repair`` requires an ``IN_PROGRESS`` ``DispatchWorkOrder`` receipt.
   - ``resolve`` requires a ``COMPLETED`` ``DispatchWorkOrder`` receipt and a non-empty
     technician note (evidence, not a bare status flip).
   - ``close`` is only legal from ``resolved`` and is still owned by ``DispatcherRole``.
   Global ``@invariant`` rules enforce the same receipt-gating invariants on every write.
"""

from __future__ import annotations

from typing import ClassVar

from openontology import (
    AgentInterface,
    Entity,
    InvariantError,
    Ontology,
    Ref,
    Role,
    TxContext,
    Value,
    WorkItem,
    action,
    field,
    skill,
    sop,
)

facility = Ontology("facility_repair", description="园区设施报修")

PRIORITIES = ("low", "normal", "urgent")
UNIT_TYPES = ("shop", "equipment")

_TECH_TARGET = "FieldTechnicianOrgan"


# =====================================================================
# Quadrant 1 (CNS · Symbolic): Entities
# =====================================================================
@facility.entity
class AssetUnit(Entity):
    """商铺与设备单元：商业园区内的商铺或公共设备主数据。"""

    unit_code: str = field(primary_key=True, description="单元编号")
    building: str = field(description="楼栋")
    tenant_name: str = field(description="租户名称")
    floor: str = field(default="", description="楼层")
    unit_type: str = field(default="shop", description="单元类型")


@facility.entity
class RepairTicket(Entity):
    """报修工单：受状态流转约束的设施维修工单。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "open": ("dispatched", "cancelled"),
        "dispatched": ("open", "in_progress", "resolved", "cancelled"),
        "in_progress": ("resolved", "cancelled"),
        "resolved": ("closed",),
        "closed": (),
        "cancelled": (),
    }

    ticket_id: str = field(primary_key=True, description="工单编号")
    unit_id: Ref[AssetUnit] = field(description="所属单元")
    description: str = field(description="故障描述")
    priority: str = field(default="normal", index=True, description="优先级")
    technician_note: str = field(default="", description="维修说明")
    technician_name: str = field(default="", description="指派维修工")
    cancel_reason: str = field(default="", description="取消原因")
    status: str = field(default="open", index=True, description="工单状态")

    @action(
        roles=("DispatcherRole",),
        description="受控修改报修描述与优先级（仅 open/dispatched/in_progress 可改）。",
    )
    def update_ticket(
        self,
        tx: TxContext,
        *,
        priority: str | None = None,
        description: str | None = None,
    ) -> None:
        if self.status not in ("open", "dispatched", "in_progress"):
            raise InvariantError(
                f"Ticket {self.ticket_id} in status {self.status!r} is not updatable",
                code="TICKET_NOT_UPDATABLE",
            )
        if priority is None and description is None:
            raise InvariantError(
                "update_ticket requires priority and/or description",
                code="TICKET_UPDATE_EMPTY",
            )

        change_parts: list[str] = []
        if priority is not None:
            normalized = priority.strip().lower()
            if normalized not in PRIORITIES:
                raise InvariantError(
                    f"Invalid priority {priority!r}; expected one of {PRIORITIES}",
                    code="INVALID_TICKET_PRIORITY",
                )
            if normalized != self.priority:
                change_parts.append(f"priority:{self.priority}->{normalized}")
                self.priority = normalized
        if description is not None:
            normalized_description = description.strip()
            if not normalized_description:
                raise InvariantError(
                    "description must not be blank",
                    code="TICKET_DESCRIPTION_REQUIRED",
                )
            if normalized_description != self.description:
                change_parts.append("description")
                self.description = normalized_description

        if not change_parts:
            return

    @action(
        roles=("DispatcherRole",),
        description="派单给外勤维修工：open -> dispatched，并向 FieldTechnicianOrgan 投递 WorkItem。",
    )
    def dispatch(
        self,
        tx: TxContext,
        *,
        technician_name: str,
        work_item_id: str = "",
    ) -> str:
        if self.status != "open":
            raise InvariantError(
                f"Ticket {self.ticket_id} must be open to dispatch (now {self.status!r})",
                code="TICKET_NOT_DISPATCHABLE",
            )
        technician = technician_name.strip()
        if not technician:
            raise InvariantError(
                "dispatch requires a non-empty technician_name",
                code="TECHNICIAN_REQUIRED",
            )

        unit = tx.follow(self, "unit_id")
        explicit_id = work_item_id.strip()
        if explicit_id:
            item_id = explicit_id
            _ensure_work_items_available(tx, item_id)
        else:
            item_id = _next_dispatch_work_item_id(tx, self.ticket_id)

        self.technician_name = technician
        self.status = "dispatched"

        urgent_prefix = "【紧急】" if self.priority == "urgent" else ""
        tx.add(
            DispatchWorkOrder(
                item_id=item_id,
                from_role=tx.actor.role,
                to_target=_TECH_TARGET,
                operation="receive_dispatch",
                summary=(
                    f"{urgent_prefix}维修派单 {self.ticket_id} / "
                    f"{unit.building} {unit.unit_code} / {self.description}"
                ),
                payload={
                    "ticket_id": self.ticket_id,
                    "unit_code": unit.unit_code,
                    "building": unit.building,
                    "tenant_name": unit.tenant_name,
                    "priority": self.priority,
                    "description": self.description,
                    "technician_name": technician,
                },
                ticket_id=self.ticket_id,
                unit_code=unit.unit_code,
                priority=self.priority,
                technician_name=technician,
            )
        )
        return item_id

    @action(
        roles=("DispatcherRole",),
        description="退回待派：dispatched -> open，取消未完结派单 WorkItem 并清空维修工以便改派。",
    )
    def return_to_open(
        self,
        tx: TxContext,
        *,
        reason: str,
    ) -> None:
        if self.status != "dispatched":
            raise InvariantError(
                f"Ticket {self.ticket_id} must be dispatched to return to open "
                f"(now {self.status!r})",
                code="TICKET_NOT_DISPATCHED",
            )
        normalized_reason = reason.strip()
        if not normalized_reason:
            raise InvariantError(
                "return_to_open requires a non-empty reason",
                code="RETURN_REASON_REQUIRED",
            )
        open_orders = _open_dispatch_orders(tx, self.ticket_id)

        self.status = "open"
        self.technician_name = ""
        for item in open_orders:
            item.cancel(reason=f"退回待派：{normalized_reason}")

    @action(
        roles=("system",),
        description="系统回执推进到场开工：dispatched -> in_progress（必须已收到外勤 IN_PROGRESS 回执）。",
    )
    def start_repair(
        self,
        tx: TxContext,
        *,
        arrival_note: str = "",
    ) -> None:
        if self.status != "dispatched":
            raise InvariantError(
                f"Ticket {self.ticket_id} must be dispatched before repair starts "
                f"(now {self.status!r})",
                code="TICKET_NOT_DISPATCHED",
            )
        if not _has_in_progress_dispatch_order(tx, self.ticket_id):
            raise InvariantError(
                f"Ticket {self.ticket_id} requires an IN_PROGRESS DispatchWorkOrder receipt "
                f"from {_TECH_TARGET} before starting repair",
                code="DISPATCH_START_RECEIPT_REQUIRED",
            )

        self.status = "in_progress"
        note = arrival_note.strip()
        if note:
            self.technician_note = note

    @action(
        roles=("system",),
        description="系统回执推进完工：dispatched/in_progress -> resolved（必须已收到外勤 COMPLETED 回执与维修说明）。",
    )
    def resolve(
        self,
        tx: TxContext,
        *,
        technician_note: str = "",
    ) -> None:
        if self.status not in ("dispatched", "in_progress"):
            raise InvariantError(
                f"Ticket {self.ticket_id} must be dispatched or in_progress to resolve (now {self.status!r})",
                code="TICKET_NOT_IN_PROGRESS",
            )
        completed_orders = _completed_dispatch_orders(tx, self.ticket_id)
        if not completed_orders:
            raise InvariantError(
                f"Ticket {self.ticket_id} requires a COMPLETED DispatchWorkOrder receipt "
                f"from {_TECH_TARGET} before resolving",
                code="DISPATCH_COMPLETION_RECEIPT_REQUIRED",
            )
        note = technician_note.strip()
        if not note:
            note = _extract_completion_note(completed_orders[-1])
        if not note:
            raise InvariantError(
                "resolve requires a non-empty technician_note",
                code="TECHNICIAN_NOTE_REQUIRED",
            )

        self.technician_note = note
        self.status = "resolved"

    @action(roles=("DispatcherRole",), description="关单：resolved -> closed（终态）。")
    def close(self, tx: TxContext) -> None:
        if self.status != "resolved":
            raise InvariantError(
                f"Ticket {self.ticket_id} must be resolved before closing (now {self.status!r})",
                code="TICKET_NOT_RESOLVED",
            )
        self.status = "closed"

    @action(
        roles=("DispatcherRole",),
        description="取消报修：open/dispatched/in_progress -> cancelled，并取消未完结派单 WorkItem。",
    )
    def cancel(
        self,
        tx: TxContext,
        *,
        reason: str,
    ) -> None:
        if self.status not in ("open", "dispatched", "in_progress"):
            raise InvariantError(
                f"Ticket {self.ticket_id} in status {self.status!r} cannot be cancelled",
                code="TICKET_NOT_CANCELLABLE",
            )
        normalized_reason = reason.strip()
        if not normalized_reason:
            raise InvariantError(
                "cancel requires a non-empty reason",
                code="CANCELLATION_REASON_REQUIRED",
            )
        open_orders = _open_dispatch_orders(tx, self.ticket_id)

        self.status = "cancelled"
        self.cancel_reason = normalized_reason
        for item in open_orders:
            item.cancel(reason=f"工单取消：{normalized_reason}")


class DispatchCompletionReceipt(Value):
    """外勤完工结构化回执（A2A DataPart，供 Mailbox 卡片与飞书卡片平级渲染）。"""

    technician_note: str = field(description="维修说明")
    parts_replaced: str = field(default="", description="更换配件")


@facility.entity
class DispatchWorkOrder(WorkItem):
    """外勤派单任务：推送至外勤维修工终端的异步协作工单。"""

    __result_model__ = DispatchCompletionReceipt

    ticket_id: Ref[RepairTicket] = field(description="关联报修单")
    unit_code: str = field(default="", description="单元编号")
    priority: str = field(default="normal", description="优先级")
    technician_name: str = field(default="", description="指派维修工")


def _dispatch_orders_for_ticket(tx: TxContext, ticket_id: str) -> list[DispatchWorkOrder]:
    """Return all dispatch orders linked to a ticket (read-only helper)."""
    return list(tx.query(DispatchWorkOrder, ticket_id=ticket_id))


def _open_dispatch_orders(tx: TxContext, ticket_id: str) -> list[DispatchWorkOrder]:
    """Return dispatch orders still OPEN/IN_PROGRESS for a ticket (read-only helper)."""
    return [
        item
        for item in _dispatch_orders_for_ticket(tx, ticket_id)
        if item.status in ("OPEN", "IN_PROGRESS")
    ]


def _has_in_progress_dispatch_order(tx: TxContext, ticket_id: str) -> bool:
    """Return True if at least one dispatch order for the ticket is IN_PROGRESS."""
    return any(
        item.status == "IN_PROGRESS"
        for item in _dispatch_orders_for_ticket(tx, ticket_id)
    )


def _completed_dispatch_orders(tx: TxContext, ticket_id: str) -> list[DispatchWorkOrder]:
    """Return COMPLETED dispatch orders for a ticket (read-only helper)."""
    return [
        item
        for item in _dispatch_orders_for_ticket(tx, ticket_id)
        if item.status == "COMPLETED"
    ]


def _extract_completion_note(order: DispatchWorkOrder) -> str:
    """Extract technician note from a completed DispatchWorkOrder receipt."""
    payload = getattr(order, "result_payload", None)
    if isinstance(payload, dict):
        note = str(payload.get("technician_note") or "").strip()
        if note:
            return note
    return str(getattr(order, "resolution", "") or "").strip()


def _next_dispatch_work_item_id(tx: TxContext, ticket_id: str) -> str:
    """Pick an unused WorkItem id for a ticket before mutating entity state."""
    base = f"WI-{ticket_id}"
    if tx.get(WorkItem, base) is None:
        return base
    seq = 2
    while tx.get(WorkItem, f"{base}-{seq}") is not None:
        seq += 1
    return f"{base}-{seq}"


def _ensure_work_items_available(tx: TxContext, *item_ids: str) -> None:
    """Preflight WorkItem id uniqueness *before* mutating the ticket.

    Every external query can trigger SQLAlchemy autoflush; doing this check before any
    field/status mutation keeps the mutation visible to the runtime diff extractor (and
    therefore to the FSM validator and the audit ledger).
    """
    seen: set[str] = set()
    for item_id in item_ids:
        key = item_id.strip()
        if not key:
            continue
        if key in seen:
            raise InvariantError(
                f"WorkItem id {key!r} is used twice in one action",
                code="WORK_ITEM_ID_COLLISION",
            )
        seen.add(key)
        if tx.get(WorkItem, key) is not None:
            raise InvariantError(
                f"WorkItem {key} already exists",
                code="WORK_ITEM_ALREADY_EXISTS",
            )


# =====================================================================
# Governed cross-entity @actions (sole write gateway for creation)
# =====================================================================
@facility.action(roles=("DispatcherRole",), description="登记园区商铺/设备单元主数据。")
def register_asset_unit(
    tx: TxContext,
    unit_code: str,
    building: str,
    tenant_name: str,
    floor: str = "",
    unit_type: str = "shop",
) -> str:
    code = unit_code.strip()
    if not code:
        raise InvariantError("unit_code must not be blank", code="UNIT_CODE_REQUIRED")
    if tx.get(AssetUnit, code) is not None:
        raise InvariantError(f"AssetUnit {code} already exists", code="UNIT_ALREADY_EXISTS")
    normalized_type = unit_type.strip().lower()
    if normalized_type not in UNIT_TYPES:
        raise InvariantError(
            f"Invalid unit_type {unit_type!r}; expected one of {UNIT_TYPES}",
            code="INVALID_UNIT_TYPE",
        )
    normalized_building = building.strip()
    normalized_tenant = tenant_name.strip()
    if not normalized_building:
        raise InvariantError("building must not be blank", code="BUILDING_REQUIRED")
    if not normalized_tenant:
        raise InvariantError("tenant_name must not be blank", code="TENANT_NAME_REQUIRED")
    tx.add(
        AssetUnit(
            unit_code=code,
            building=normalized_building,
            tenant_name=normalized_tenant,
            floor=floor.strip(),
            unit_type=normalized_type,
        )
    )
    return code


@facility.action(roles=("DispatcherRole",), description="受理新报修并创建待处理工单。")
def create_repair_ticket(
    tx: TxContext,
    ticket_id: str,
    unit_id: str,
    description: str,
    priority: str = "normal",
) -> str:
    ticket_key = ticket_id.strip()
    if not ticket_key:
        raise InvariantError("ticket_id must not be blank", code="TICKET_ID_REQUIRED")
    if tx.get(RepairTicket, ticket_key) is not None:
        raise InvariantError(f"RepairTicket {ticket_key} already exists", code="TICKET_ALREADY_EXISTS")
    tx.require(AssetUnit, unit_id)

    normalized_description = description.strip()
    if not normalized_description:
        raise InvariantError(
            "description must not be blank",
            code="TICKET_DESCRIPTION_REQUIRED",
        )
    normalized_priority = priority.strip().lower()
    if normalized_priority not in PRIORITIES:
        raise InvariantError(
            f"Invalid priority {priority!r}; expected one of {PRIORITIES}",
            code="INVALID_TICKET_PRIORITY",
        )
    tx.add(
        RepairTicket(
            ticket_id=ticket_key,
            unit_id=unit_id,
            description=normalized_description,
            priority=normalized_priority,
            status="open",
        )
    )
    return ticket_key


# =====================================================================
# Quadrant 2 (CNS · Connectionist): Internal Role (ontology-aware, OSDK only)
# =====================================================================
@facility.role
class DispatcherRole(Role):
    """物业调度员：受理、定级、派单、退回改派、验收关单、取消。"""

    allowed_actions = (
        register_asset_unit,
        create_repair_ticket,
        RepairTicket.update_ticket,
        RepairTicket.dispatch,
        RepairTicket.return_to_open,
        RepairTicket.close,
        RepairTicket.cancel,
        WorkItem.cancel,
    )
    can_delegate_to = (_TECH_TARGET,)

    @sop(trigger="收到新报修 / 紧急工单升级 / 外勤完工回执 / 拒单或超时异常")
    def triage_and_dispatch(self) -> str:
        """1. 核对 AssetUnit 后调用 create_repair_ticket 建单；priority 只允许 low/normal/urgent。
           按工单编号查询派单任务时，必须查 DispatchWorkOrder（勿用 ticket_id 查通用 WorkItem）。
        2. 需要改描述或升级优先级时只调用 RepairTicket.update_ticket，严禁直接改字段。
        3. 调用 RepairTicket.dispatch 指定 technician_name；该动作自动向 FieldTechnicianOrgan
           投递 DispatchWorkOrder（urgent 工单摘要带【紧急】标记），不得绕开 WorkItem 私自派活。
           严禁在 dispatched 状态下直接再次调用 dispatch。
        4. 到场开工与维修完工由外勤维修工终端（FieldTechnicianOrgan）通过 DispatchWorkOrder
           回执自主推进（系统收到 IN_PROGRESS / COMPLETED 回执后自动校验并推进工单状态），
           调度员不手动执行到场开工或完工动作。
        5. 收到外勤完工回执、工单自动进入 resolved 后，核对维修说明并调用 RepairTicket.close 关单。
        6. 外勤拒单（WorkItem.REJECTED）：若需改派他人，必须先调用 return_to_open(reason=...)
           退回 open，再重新调用 dispatch 指派新维修工（不传 work_item_id 会自动生成不冲突序号；
           若已明确替补维修工，应在同一轮立即完成退回与重新派单）；
           若确认取消受理，则调用 cancel(reason=...)。
        7. 外勤超时无响应（timeout）：严禁绕过回执直接关单，也严禁在 dispatched 状态下直接再次调用
           dispatch；可向值班人工确认催办，或直接调用 return_to_open(reason=...) 退回待派后重新
           dispatch 改派（可按需先 update_ticket 升级优先级）。
        8. 需撤回时调用 cancel 并填写原因；未完结的派单 WorkItem 会在同一事务内取消。
        """


# =====================================================================
# Quadrant 3 (Peripheral · Symbolic): ServiceInterface
# (none — the ontology declares no outbound external service contract)
# =====================================================================


# =====================================================================
# Quadrant 4 (Peripheral · Connectionist): AgentInterface (A2A Card)
# =====================================================================
@facility.agent_interface
class FieldTechnicianOrgan(AgentInterface):
    """外勤维修工终端（自家受控器官）：只接收普通派单 JSON，不理解本体论实体。"""

    trust = "organ"
    protocol = "a2a/mobile-terminal"

    @skill(
        input_modes=("dispatch_order",),
        output_modes=("arrival_ack", "technician_note", "completion_report"),
    )
    def receive_dispatch(self) -> str:
        """接收外勤派单：回传到场确认、维修说明与完工报告。"""


# =====================================================================
# Global @invariants (M2 axioms, enforced on every governed write)
# =====================================================================
@facility.invariant(code="REPAIR_TICKET_PRIORITY_INVALID")
def check_ticket_priority_domain(tx: TxContext) -> None:
    """工单优先级必须属于低/普通/紧急范围内。"""
    for ticket in tx.query(RepairTicket):
        if ticket.priority not in PRIORITIES:
            raise InvariantError(
                f"Ticket {ticket.ticket_id} has invalid priority {ticket.priority!r}",
                code="REPAIR_TICKET_PRIORITY_INVALID",
            )


@facility.invariant(code="ACTIVE_TICKET_TECHNICIAN_REQUIRED")
def check_active_ticket_has_technician(tx: TxContext) -> None:
    """已派单及之后阶段的工单必须指派具体维修工。"""
    for ticket in tx.query(RepairTicket):
        if ticket.status in ("dispatched", "in_progress", "resolved", "closed"):
            if not ticket.technician_name.strip():
                raise InvariantError(
                    f"Ticket {ticket.ticket_id} is {ticket.status} without a technician",
                    code="ACTIVE_TICKET_TECHNICIAN_REQUIRED",
                )


@facility.invariant(code="RESOLVED_TICKET_NOTE_REQUIRED")
def check_resolved_ticket_has_note(tx: TxContext) -> None:
    """已完工或已关单的工单必须留存外勤维修说明。"""
    for ticket in tx.query(RepairTicket):
        if ticket.status in ("resolved", "closed") and not ticket.technician_note.strip():
            raise InvariantError(
                f"Ticket {ticket.ticket_id} is {ticket.status} without a technician note",
                code="RESOLVED_TICKET_NOTE_REQUIRED",
            )


@facility.invariant(code="IN_PROGRESS_REQUIRES_START_RECEIPT")
def check_in_progress_has_start_receipt(tx: TxContext) -> None:
    """处理中的工单必须存在已开工（IN_PROGRESS）或刚完工（COMPLETED）的外勤派单回执。"""
    for ticket in tx.query(RepairTicket):
        if ticket.status == "in_progress":
            orders = _dispatch_orders_for_ticket(tx, ticket.ticket_id)
            if not any(item.status in ("IN_PROGRESS", "COMPLETED") for item in orders):
                raise InvariantError(
                    f"Ticket {ticket.ticket_id} is in_progress without an IN_PROGRESS dispatch receipt",
                    code="IN_PROGRESS_REQUIRES_START_RECEIPT",
                )


@facility.invariant(code="RESOLVED_REQUIRES_COMPLETION_RECEIPT")
def check_resolved_has_completion_receipt(tx: TxContext) -> None:
    """已完工或已关单的工单必须存在已完工（COMPLETED）的外勤派单回执。"""
    for ticket in tx.query(RepairTicket):
        if ticket.status in ("resolved", "closed"):
            orders = _dispatch_orders_for_ticket(tx, ticket.ticket_id)
            if not any(item.status == "COMPLETED" for item in orders):
                raise InvariantError(
                    f"Ticket {ticket.ticket_id} is {ticket.status} without a COMPLETED dispatch receipt",
                    code="RESOLVED_REQUIRES_COMPLETION_RECEIPT",
                )
