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
plus ``dispatched -> open`` (return to open or system revert after pre-start rejection),
``in_progress -> open`` (system revert after post-start technician rejection),
``in_progress -> dispatched`` (system revert after post-start technician release back to pool),
and ``cancelled`` from ``open`` / ``dispatched`` / ``in_progress``.

Governed dynamics (every write is a ledgered ``@action``)
---------------------------------------------------------
1. ``create_repair_ticket`` only creates an ``open`` ticket against a registered
   ``AssetUnit``; the priority must be one of ``low / normal / urgent``.
   ``register_asset_unit`` requires a non-empty ``tenant_name`` for ``shop`` units,
   while ``equipment`` units default an empty ``tenant_name`` to ``"物业公区"``.
2. ``update_ticket`` is the *only* way to change priority or description. It is
   rejected on terminal/resolved tickets.
3. ``dispatch`` requires an ``open`` ticket and a named technician, flips the ticket
   to ``dispatched`` and always emits a ``DispatchWorkOrder`` WorkItem targeted at
   ``FieldTechnicianOrgan`` (urgent dispatch is marked ``【紧急】`` in the summary).
   ``reassign`` allows one-step technician replacement while ``dispatched`` (blocking
   any ``IN_PROGRESS`` order and rejecting reassigning to the same technician).
   ``return_to_open`` also blocks ``IN_PROGRESS`` orders.
   ``FieldTechnicianOrgan`` owns starting/releasing/completing/rejecting the ``DispatchWorkOrder``.
4. ``start_repair``, ``revert_after_rejection``, ``revert_after_release``, and ``resolve``
   are **system-only** receipt-gated transitions (not exposed on ``DispatcherRole``):
   - ``start_repair`` requires an ``IN_PROGRESS`` ``DispatchWorkOrder`` receipt.
   - ``revert_after_rejection`` reverts ``dispatched / in_progress -> open`` and clears
     ``technician_name`` after a technician rejects the order (pre-start or post-start)
     and no active ``OPEN`` / ``IN_PROGRESS`` order remains.
   - ``revert_after_release`` reverts ``in_progress -> dispatched`` after a claimed
     order is released back to ``OPEN`` and no ``IN_PROGRESS`` order remains.
   - ``resolve`` requires a ``COMPLETED`` ``DispatchWorkOrder`` receipt and a non-empty
     technician note (evidence, not a bare status flip).
   - ``close`` is only legal from ``resolved`` and is still owned by ``DispatcherRole``.
   Global ``@invariant`` rules enforce the same receipt-gating invariants on every write.
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import ClassVar

from openontology import (
    AgentInterface,
    Entity,
    InvariantError,
    Ontology,
    ReadContext,
    Ref,
    Role,
    Service,
    TxContext,
    Value,
    WorkItem,
    action,
    field,
    op,
    skill,
    sop,
)

facility = Ontology("facility_repair", description="园区设施报修")

PRIORITIES = ("low", "normal", "urgent")
UNIT_TYPES = ("shop", "equipment")
PRIORITY_LABELS: dict[str, str] = {"low": "低", "normal": "普通", "urgent": "紧急"}
UNIT_TYPE_LABELS: dict[str, str] = {"shop": "商铺", "equipment": "设备"}
TICKET_STATE_LABELS: dict[str, str] = {
    "open": "待处理",
    "dispatched": "已派单",
    "in_progress": "处理中",
    "resolved": "已完工待验收",
    "closed": "已关单",
    "cancelled": "已取消",
}

_TECH_TARGET = "FieldTechnicianOrgan"


def _status_label(status: str) -> str:
    return TICKET_STATE_LABELS.get(status, status)


# =====================================================================
# Quadrant 1 (CNS · Symbolic): Entities
# =====================================================================
@facility.entity
class AssetUnit(Entity):
    """商铺与设备单元：商业园区内的商铺或公共设备主数据。"""

    unit_code: str = field(primary_key=True, description="单元编号")
    building: str = field(description="楼栋")
    tenant_name: str = field(description="租户/管理部门")
    floor: str = field(default="", description="楼层")
    unit_type: str = field(
        default="shop",
        description="单元类型",
        choice_labels=UNIT_TYPE_LABELS,
    )


@facility.entity
class RepairTicket(Entity):
    """报修工单：受状态流转约束的设施维修工单。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "open": ("dispatched", "cancelled"),
        "dispatched": ("open", "in_progress", "resolved", "cancelled"),
        "in_progress": ("open", "dispatched", "resolved", "cancelled"),
        "resolved": ("closed",),
        "closed": (),
        "cancelled": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "open": "待处理",
        "dispatched": "已派单",
        "in_progress": "处理中",
        "resolved": "已完工待验收",
        "closed": "已关单",
        "cancelled": "已取消",
    }

    ticket_id: str = field(primary_key=True, description="工单编号")
    unit_id: Ref[AssetUnit] = field(description="所属单元")
    description: str = field(description="故障描述")
    priority: str = field(
        default="normal",
        index=True,
        description="优先级",
        choice_labels=PRIORITY_LABELS,
    )
    technician_note: str = field(default="", description="维修说明")
    technician_name: str = field(default="", description="指派维修工")
    cancel_reason: str = field(default="", description="取消原因")
    status: str = field(default="open", index=True, description="工单状态")

    @action(
        roles=("DispatcherRole",),
        description="派单：将待处理工单分派给指定外勤维修工并推送任务。",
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
                f"工单 {self.ticket_id} 当前为「{_status_label(self.status)}」，只有待处理工单才可直接派单；如需更换师傅请使用改派功能。",
                code="TICKET_NOT_DISPATCHABLE",
            )
        technician = technician_name.strip()
        if not technician:
            raise InvariantError(
                "请填写指派的维修师傅姓名。",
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
        description="改派：更换外勤维修工并推送新派单任务（无需先退回）。",
    )
    def reassign(
        self,
        tx: TxContext,
        *,
        technician_name: str,
        reason: str,
        work_item_id: str = "",
    ) -> str:
        if self.status != "dispatched":
            raise InvariantError(
                f"工单 {self.ticket_id} 当前为「{_status_label(self.status)}」，只有已派单状态的工单才可改派维修工。",
                code="TICKET_NOT_DISPATCHED",
            )
        technician = technician_name.strip()
        if not technician:
            raise InvariantError(
                "请填写指派的维修师傅姓名。",
                code="TECHNICIAN_REQUIRED",
            )
        normalized_reason = reason.strip()
        if not normalized_reason:
            raise InvariantError(
                "请填写改派原因，不能为空。",
                code="REASSIGN_REASON_REQUIRED",
            )
        if _has_in_progress_dispatch_order(tx, self.ticket_id):
            raise InvariantError(
                "外勤维修工已到场开工，不可直接改派；请先联系外勤确认，或按取消报修流程处理。",
                code="TICKET_REPAIR_IN_PROGRESS",
            )
        if technician == self.technician_name.strip():
            raise InvariantError(
                f"当前工单已指派给「{technician}」，改派请填写其他维修师傅姓名。",
                code="REASSIGN_SAME_TECHNICIAN",
            )

        unit = tx.follow(self, "unit_id")
        pending_orders = _pending_dispatch_orders(tx, self.ticket_id)
        explicit_id = work_item_id.strip()
        if explicit_id:
            item_id = explicit_id
            _ensure_work_items_available(tx, item_id)
        else:
            item_id = _next_dispatch_work_item_id(tx, self.ticket_id)

        for item in pending_orders:
            item.cancel(reason=f"改派他人：{normalized_reason}")

        self.technician_name = technician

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

    @action(roles=("DispatcherRole",), description="验收关单：确认维修结果无误后正式结案。")
    def close(self, tx: TxContext) -> None:
        if self.status != "resolved":
            raise InvariantError(
                f"工单 {self.ticket_id} 当前为「{_status_label(self.status)}」，只有已完工待验收的工单才可验收关单。",
                code="TICKET_NOT_RESOLVED",
            )
        self.status = "closed"

    @action(
        roles=("DispatcherRole",),
        description="修改报修：调整未完工工单的故障描述或优先级。",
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
                f"工单 {self.ticket_id} 当前为「{_status_label(self.status)}」，不可修改报修信息。",
                code="TICKET_NOT_UPDATABLE",
            )
        if priority is None and description is None:
            raise InvariantError(
                "请至少填写需要修改的优先级或故障描述。",
                code="TICKET_UPDATE_EMPTY",
            )

        change_parts: list[str] = []
        if priority is not None:
            normalized = priority.strip().lower()
            if normalized not in PRIORITIES:
                raise InvariantError(
                    f"工单优先级「{priority}」无效，请选择：低、普通或紧急。",
                    code="INVALID_TICKET_PRIORITY",
                )
            if normalized != self.priority:
                change_parts.append(f"priority:{self.priority}->{normalized}")
                self.priority = normalized
        if description is not None:
            normalized_description = description.strip()
            if not normalized_description:
                raise InvariantError(
                    "请填写故障描述，不能为空。",
                    code="TICKET_DESCRIPTION_REQUIRED",
                )
            if normalized_description != self.description:
                change_parts.append("description")
                self.description = normalized_description

        if not change_parts:
            return

    @action(
        roles=("DispatcherRole",),
        description="退回待派：将已派单工单退回待处理池以便重新分配。",
    )
    def return_to_open(
        self,
        tx: TxContext,
        *,
        reason: str,
    ) -> None:
        if self.status != "dispatched":
            raise InvariantError(
                f"工单 {self.ticket_id} 当前为「{_status_label(self.status)}」，只有已派单状态的工单才可退回待派。",
                code="TICKET_NOT_DISPATCHED",
            )
        if _has_in_progress_dispatch_order(tx, self.ticket_id):
            raise InvariantError(
                "外勤维修工已到场开工，不可直接退回待派；请先联系外勤确认，或按取消报修流程处理。",
                code="TICKET_REPAIR_IN_PROGRESS",
            )
        normalized_reason = reason.strip()
        if not normalized_reason:
            raise InvariantError(
                "请填写退回待派原因，不能为空。",
                code="RETURN_REASON_REQUIRED",
            )
        open_orders = _pending_dispatch_orders(tx, self.ticket_id)

        self.status = "open"
        self.technician_name = ""
        for item in open_orders:
            item.cancel(reason=f"退回待派：{normalized_reason}")

    @action(
        roles=("DispatcherRole",),
        description="取消报修：作废未完工工单并同步撤销关联外勤任务。",
    )
    def cancel(
        self,
        tx: TxContext,
        *,
        reason: str,
    ) -> None:
        if self.status not in ("open", "dispatched", "in_progress"):
            raise InvariantError(
                f"工单 {self.ticket_id} 当前为「{_status_label(self.status)}」，不可取消。",
                code="TICKET_NOT_CANCELLABLE",
            )
        normalized_reason = reason.strip()
        if not normalized_reason:
            raise InvariantError(
                "请填写取消报修原因，不能为空。",
                code="CANCELLATION_REASON_REQUIRED",
            )
        open_orders = _open_dispatch_orders(tx, self.ticket_id)

        self.status = "cancelled"
        self.cancel_reason = normalized_reason
        for item in open_orders:
            item.cancel(reason=f"工单取消：{normalized_reason}")

    @action(
        roles=("system",),
        description="系统回执推进到场开工：收到外勤已开工回执后，工单进入处理中。",
    )
    def start_repair(
        self,
        tx: TxContext,
        *,
        arrival_note: str = "",
    ) -> None:
        if self.status != "dispatched":
            raise InvariantError(
                f"工单 {self.ticket_id} 当前为「{_status_label(self.status)}」，只有已派单状态的工单才可标记到场开工。",
                code="TICKET_NOT_DISPATCHED",
            )
        if not _has_in_progress_dispatch_order(tx, self.ticket_id):
            raise InvariantError(
                f"工单 {self.ticket_id} 尚未收到外勤维修工到场开工回执，不可推进为处理中。",
                code="DISPATCH_START_RECEIPT_REQUIRED",
            )

        self.status = "in_progress"
        note = arrival_note.strip()
        if note:
            self.technician_note = note

    @action(
        roles=("system",),
        description="系统回执退回待处理：外勤拒单退回后，工单回退为待处理并清空当前指派师傅。",
    )
    def revert_after_rejection(
        self,
        tx: TxContext,
        *,
        reason: str = "",
    ) -> None:
        if self.status not in ("dispatched", "in_progress"):
            raise InvariantError(
                f"工单 {self.ticket_id} 当前为「{_status_label(self.status)}」，只有已派单或处理中的工单才可因外勤拒单退回待处理。",
                code="TICKET_NOT_REVERTABLE",
            )
        if _has_in_progress_dispatch_order(tx, self.ticket_id):
            raise InvariantError(
                "外勤维修工仍在场施工，不可因拒单退回待处理。",
                code="TICKET_REPAIR_IN_PROGRESS",
            )
        if _pending_dispatch_orders(tx, self.ticket_id):
            raise InvariantError(
                "当前仍存在待接单的外勤派单，不可因历史拒单退回待处理。",
                code="DISPATCH_ORDER_STILL_OPEN",
            )
        if not _rejected_dispatch_orders(tx, self.ticket_id):
            raise InvariantError(
                f"工单 {self.ticket_id} 尚未收到外勤拒单退回回执，不可退回待处理。",
                code="DISPATCH_REJECTION_RECEIPT_REQUIRED",
            )

        self.status = "open"
        self.technician_name = ""

    @action(
        roles=("system",),
        description="系统回执退回待接单：外勤释放已认领派单回池后，工单回退为已派单待重新认领或改派。",
    )
    def revert_after_release(
        self,
        tx: TxContext,
    ) -> None:
        if self.status != "in_progress":
            raise InvariantError(
                f"工单 {self.ticket_id} 当前为「{_status_label(self.status)}」，只有处理中的工单才可因外勤释放回池退回已派单。",
                code="TICKET_NOT_IN_PROGRESS",
            )
        if _has_in_progress_dispatch_order(tx, self.ticket_id):
            raise InvariantError(
                "外勤维修工仍在场施工，不可回退为已派单待接单。",
                code="TICKET_REPAIR_IN_PROGRESS",
            )
        if not _pending_dispatch_orders(tx, self.ticket_id):
            raise InvariantError(
                f"工单 {self.ticket_id} 尚未存在待接单的外勤派单，不可因释放回池退回已派单。",
                code="DISPATCH_OPEN_ORDER_REQUIRED",
            )

        self.status = "dispatched"

    @action(
        roles=("system",),
        description="系统回执推进完工：收到外勤完工回执与维修说明后，工单进入已完工待验收。",
    )
    def resolve(
        self,
        tx: TxContext,
        *,
        technician_note: str = "",
    ) -> None:
        if self.status not in ("dispatched", "in_progress"):
            raise InvariantError(
                f"工单 {self.ticket_id} 当前为「{_status_label(self.status)}」，只有已派单或处理中的工单才可推进为已完工待验收。",
                code="TICKET_NOT_IN_PROGRESS",
            )
        completed_orders = _completed_dispatch_orders(tx, self.ticket_id)
        if not completed_orders:
            raise InvariantError(
                f"工单 {self.ticket_id} 尚未收到外勤完工回执，不可推进为已完工待验收。",
                code="DISPATCH_COMPLETION_RECEIPT_REQUIRED",
            )
        note = technician_note.strip()
        if not note:
            note = _extract_completion_note(completed_orders[-1])
        if not note:
            raise InvariantError(
                "请填写外勤维修说明，不能为空。",
                code="TECHNICIAN_NOTE_REQUIRED",
            )

        self.technician_note = note
        self.status = "resolved"


class DispatchCompletionReceipt(Value):
    """外勤完工回执：记录维修说明与更换配件明细。"""

    technician_note: str = field(description="维修说明")
    parts_replaced: str = field(default="", description="更换配件")


@facility.entity
class DispatchWorkOrder(WorkItem):
    """外勤派单任务：推送至外勤维修工终端的异步协作工单。"""

    __result_model__ = DispatchCompletionReceipt

    ticket_id: Ref[RepairTicket] = field(description="关联报修单")
    unit_code: str = field(default="", description="单元编号")
    priority: str = field(
        default="normal",
        description="优先级",
        choice_labels=PRIORITY_LABELS,
    )
    technician_name: str = field(default="", description="指派维修工")


def _dispatch_orders_for_ticket(tx: TxContext, ticket_id: str) -> list[DispatchWorkOrder]:
    """Return all dispatch orders linked to a ticket (read-only helper)."""
    return list(tx.query(DispatchWorkOrder, ticket_id=ticket_id))


def _pending_dispatch_orders(tx: TxContext, ticket_id: str) -> list[DispatchWorkOrder]:
    """Return dispatch orders still OPEN (not yet started) for a ticket."""
    return [
        item
        for item in _dispatch_orders_for_ticket(tx, ticket_id)
        if item.status == "OPEN"
    ]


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


def _rejected_dispatch_orders(tx: TxContext, ticket_id: str) -> list[DispatchWorkOrder]:
    """Return REJECTED dispatch orders for a ticket (read-only helper)."""
    return [
        item
        for item in _dispatch_orders_for_ticket(tx, ticket_id)
        if item.status == "REJECTED"
    ]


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
                f"外勤派单编号「{key}」在本次操作中重复，请更换编号。",
                code="WORK_ITEM_ID_COLLISION",
            )
        seen.add(key)
        if tx.get(WorkItem, key) is not None:
            raise InvariantError(
                f"外勤派单编号「{key}」已存在，请更换其他编号或留空自动生成。",
                code="WORK_ITEM_ALREADY_EXISTS",
            )


# =====================================================================
# Governed cross-entity @actions (sole write gateway for creation)
# =====================================================================
@facility.action(roles=("DispatcherRole",), description="登记单元：新增园区商铺或公区设备主数据档案。")
def register_asset_unit(
    tx: TxContext,
    unit_code: str,
    building: str,
    tenant_name: str = "",
    floor: str = "",
    unit_type: str = "shop",
) -> str:
    code = unit_code.strip()
    if not code:
        raise InvariantError("请填写商铺或设备单元编号，不能为空。", code="UNIT_CODE_REQUIRED")
    if tx.get(AssetUnit, code) is not None:
        raise InvariantError(f"单元编号「{code}」已登记，请勿重复创建。", code="UNIT_ALREADY_EXISTS")
    normalized_type = unit_type.strip().lower()
    if normalized_type not in UNIT_TYPES:
        raise InvariantError(
            f"单元类型「{unit_type}」无效，请选择：商铺或设备。",
            code="INVALID_UNIT_TYPE",
        )
    normalized_building = building.strip()
    normalized_tenant = tenant_name.strip()
    if not normalized_building:
        raise InvariantError("请填写所属楼栋，不能为空。", code="BUILDING_REQUIRED")
    if not normalized_tenant:
        if normalized_type == "equipment":
            normalized_tenant = "物业公区"
        else:
            raise InvariantError("请填写商铺租户名称，不能为空。", code="TENANT_NAME_REQUIRED")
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


@facility.action(roles=("DispatcherRole",), description="新建报修：受理园区商铺或设备报修并创建待处理工单。")
def create_repair_ticket(
    tx: TxContext,
    ticket_id: str,
    unit_id: str,
    description: str,
    priority: str = "normal",
) -> str:
    ticket_key = ticket_id.strip()
    if not ticket_key:
        raise InvariantError("请填写报修工单编号，不能为空。", code="TICKET_ID_REQUIRED")
    if tx.get(RepairTicket, ticket_key) is not None:
        raise InvariantError(f"报修工单编号「{ticket_key}」已存在，请勿重复建单。", code="TICKET_ALREADY_EXISTS")
    tx.require(AssetUnit, unit_id)

    normalized_description = description.strip()
    if not normalized_description:
        raise InvariantError(
            "请填写故障描述，不能为空。",
            code="TICKET_DESCRIPTION_REQUIRED",
        )
    normalized_priority = priority.strip().lower()
    if normalized_priority not in PRIORITIES:
        raise InvariantError(
            f"工单优先级「{priority}」无效，请选择：低、普通或紧急。",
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
# Governed read-only KPI metrics service (pure state projections)
# =====================================================================
@facility.service
class FacilityMetricsService(Service):
    """园区报修运营指标服务：纯只读派生 KPI，严禁修改任何业务状态。"""

    @op(
        readonly=True,
        kpi=True,
        kpi_unit="单",
        kpi_entity=RepairTicket,
        roles=("DispatcherRole",),
    )
    def kpi_pending_dispatch_tickets(self, ctx: ReadContext) -> int:
        """待派报修：尚未分派维修师傅的待处理报修工单数。"""
        return sum(1 for _ in ctx.query(RepairTicket, status="open"))

    @op(
        readonly=True,
        kpi=True,
        kpi_unit="单",
        kpi_entity=RepairTicket,
        roles=("DispatcherRole",),
    )
    def kpi_active_tickets(self, ctx: ReadContext) -> int:
        """在办工单：已派单、处理中及已完工待验收的未闭环工单数。"""
        return sum(
            1
            for t in ctx.query(RepairTicket)
            if t.status in ("dispatched", "in_progress", "resolved")
        )

    @op(
        readonly=True,
        kpi=True,
        kpi_unit="单",
        kpi_entity=RepairTicket,
        roles=("DispatcherRole",),
    )
    def kpi_closed_tickets(self, ctx: ReadContext) -> int:
        """已验收关单：完成维修并经调度员验收结案的工单数。"""
        return sum(1 for _ in ctx.query(RepairTicket, status="closed"))

    @op(
        readonly=True,
        kpi=True,
        kpi_unit="%",
        roles=("DispatcherRole",),
    )
    def kpi_closure_rate(self, ctx: ReadContext) -> Decimal:
        """闭环关单率：已验收关单占全部非取消报修工单的百分比。"""
        valid = [t for t in ctx.query(RepairTicket) if t.status != "cancelled"]
        if not valid:
            return Decimal("0")
        closed = sum(1 for t in valid if t.status == "closed")
        return ((Decimal(closed) * Decimal("100")) / Decimal(len(valid))).quantize(
            Decimal("0.1"), rounding=ROUND_HALF_UP
        )


# =====================================================================
# Quadrant 2 (CNS · Connectionist): Internal Role (ontology-aware, OSDK only)
# =====================================================================
@facility.role
class DispatcherRole(Role):
    """物业调度员：负责受理报修、定级派单、一键改派、退回重派、验收关单与取消报修。"""

    allowed_actions = (
        register_asset_unit,
        create_repair_ticket,
        RepairTicket.dispatch,
        RepairTicket.reassign,
        RepairTicket.close,
        RepairTicket.update_ticket,
        RepairTicket.return_to_open,
        RepairTicket.cancel,
        WorkItem.cancel,
    )
    allowed_readonly_services = (
        "FacilityMetricsService.kpi_pending_dispatch_tickets",
        "FacilityMetricsService.kpi_active_tickets",
        "FacilityMetricsService.kpi_closed_tickets",
        "FacilityMetricsService.kpi_closure_rate",
    )
    can_delegate_to = (_TECH_TARGET,)

    @sop(trigger="收到新报修 / 紧急工单升级 / 外勤完工回执 / 外勤拒单或超时未响应")
    def triage_and_dispatch(self) -> str:
        """1. 受理建单：先核对商铺或公区设备单元是否已登记（公区设备留空管理部门时系统自动填为「物业公区」），再新建报修工单；按故障影响程度选择优先级（低、普通、紧急）。
        2. 信息更正与升级：工单完工前如需补充故障描述或升级优先级，请使用「修改报修」功能，不要私下口头变更。
        3. 首次派单：对待处理工单执行「派单」指派具体维修师傅；系统会自动向对应外勤终端推送维修任务（紧急报修会自动标注【紧急】），请勿线下私自派活。已派单工单不可重复执行首次派单。
        4. 施工进度跟踪：外勤到场开工与维修完工均由外勤师傅在终端提交回执，系统核验后会自动推进工单状态；调度员无需也不可手动代填开工或完工。
        5. 验收关单：收到外勤完工回执、工单变为「已完工待验收」后，核对维修说明与更换配件无误，执行「验收关单」。
        6. 外勤拒单、释放回池或临时换人：
           - 若外勤未开工直接拒单或开工后拒单退回，系统会自动将工单回退为「待处理」并清空当前指派师傅（历史退单记录完整保留），调度员可直接重新执行「派单」分派新师傅；
           - 若外勤尚未开工或释放已认领任务回池（工单处于「已派单」），可直接执行「改派」一步指派其他师傅（无需先退回待派），也可执行「退回待派」并填写原因，待确定人选后再重新派单；
           - 注意：外勤已经到场施工中时，严禁直接退回待派或直接改派，必须先联系现场师傅确认，或按取消报修流程处理。
        7. 外勤超时未响应：严禁在无完工回执的情况下直接关单；可先电话催办，必要时升级优先级后直接「改派」或「退回待派」重新安排。
        8. 取消报修：租户撤回或确认无需维修时，执行「取消报修」并如实填写取消原因，系统会同步撤回未完结的外勤派单。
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
    """外勤维修工终端：接收派单任务并回传到场、施工、完工或拒单结果。"""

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
                f"工单 {ticket.ticket_id} 的优先级「{ticket.priority}」无效，只能为低、普通或紧急。",
                code="REPAIR_TICKET_PRIORITY_INVALID",
            )


@facility.invariant(code="ACTIVE_TICKET_TECHNICIAN_REQUIRED")
def check_active_ticket_has_technician(tx: TxContext) -> None:
    """已派单及之后阶段的工单必须指派具体维修工。"""
    for ticket in tx.query(RepairTicket):
        if ticket.status in ("dispatched", "in_progress", "resolved", "closed"):
            if not ticket.technician_name.strip():
                raise InvariantError(
                    f"工单 {ticket.ticket_id} 已处于「{_status_label(ticket.status)}」，必须指派具体维修师傅。",
                    code="ACTIVE_TICKET_TECHNICIAN_REQUIRED",
                )


@facility.invariant(code="RESOLVED_TICKET_NOTE_REQUIRED")
def check_resolved_ticket_has_note(tx: TxContext) -> None:
    """已完工或已关单的工单必须留存外勤维修说明。"""
    for ticket in tx.query(RepairTicket):
        if ticket.status in ("resolved", "closed") and not ticket.technician_note.strip():
            raise InvariantError(
                f"工单 {ticket.ticket_id} 已处于「{_status_label(ticket.status)}」，必须留存外勤维修说明。",
                code="RESOLVED_TICKET_NOTE_REQUIRED",
            )


@facility.invariant(code="IN_PROGRESS_REQUIRES_START_RECEIPT")
def check_in_progress_has_start_receipt(tx: TxContext) -> None:
    """处理中的工单必须存在未取消的外勤派单记录。"""
    for ticket in tx.query(RepairTicket):
        if ticket.status == "in_progress":
            orders = _dispatch_orders_for_ticket(tx, ticket.ticket_id)
            if not any(
                item.status in ("OPEN", "IN_PROGRESS", "COMPLETED", "REJECTED")
                for item in orders
            ):
                raise InvariantError(
                    f"工单 {ticket.ticket_id} 当前处于处理中，必须保留有效的外勤派单记录。",
                    code="IN_PROGRESS_REQUIRES_START_RECEIPT",
                )


@facility.invariant(code="RESOLVED_REQUIRES_COMPLETION_RECEIPT")
def check_resolved_has_completion_receipt(tx: TxContext) -> None:
    """已完工待验收或已关单的工单必须存在已完工的外勤派单回执。"""
    for ticket in tx.query(RepairTicket):
        if ticket.status in ("resolved", "closed"):
            orders = _dispatch_orders_for_ticket(tx, ticket.ticket_id)
            if not any(item.status == "COMPLETED" for item in orders):
                raise InvariantError(
                    f"工单 {ticket.ticket_id} 已处于「{_status_label(ticket.status)}」，必须存在外勤完工回执。",
                    code="RESOLVED_REQUIRES_COMPLETION_RECEIPT",
                )
