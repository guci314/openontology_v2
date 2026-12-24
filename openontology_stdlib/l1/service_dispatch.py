"""OpenOntology Standard Library — L1 Field Service & Operations Dispatch Pack (``service_dispatch``).

Extends ``party_catalog`` monotonically (diamond-safe). Reusable SLA-governed dispatch
backbone for Facility Maintenance, IT Helpdesk, After-Sales Service, and Field Ops:
* ``ServiceAssetUnit``        -- Managed equipment/asset registered at a ``StorageSite``
* ``ServiceTicket``           -- Customer/site service request with full dispatch, rework & closure FSM
* ``ServiceDispatchOrder``    -- Field technician dispatch order with accept, reassign & completion lifecycle
* ``ServiceDispatchWorkItem`` -- Routed dispatch task to external ``FieldTechnicianOrgan``
"""

from __future__ import annotations

from typing import ClassVar

from openontology import (
    Actor,
    AgentInterface,
    Entity,
    InvariantError,
    Ontology,
    ReadContext,
    Ref,
    Role,
    Service,
    TxContext,
    WorkItem,
    action,
    field,
    op,
    skill,
    sop,
)
from .party_catalog import BusinessParty, StorageSite, party_catalog

_PRIORITIES = ("normal", "urgent", "critical")


class FieldTechnicianOrgan(AgentInterface):
    """外勤工程师 / 运维技师外部终端"""

    @skill
    def execute_field_service(self) -> str: ...


service_dispatch = Ontology(
    "std_service_dispatch",
    description="标准服务派单与运维闭环（Service Dispatch）：设备建档、工单受理、外勤派单改派、验收关单与 SLA 治理",
    extends=(party_catalog,),
)
service_dispatch.use(FieldTechnicianOrgan, trust="organ")

mod_disp = service_dispatch.module(
    "service_dispatch",
    label="服务派单与现场运维",
    description="设备资产档案、服务报修工单、外勤派工单与改派验收闭环",
)


@mod_disp.entity
class ServiceDispatchWorkItem(WorkItem):
    """外勤派工待办：派单后自动推送给外勤工程师终端接单处置。"""

    ticket_id: str = field(index=True, description="关联服务工单号")
    work_order_id: str = field(index=True, description="关联派工单号")


@mod_disp.entity(kind="master", archetype="asset")
class ServiceAssetUnit(Entity):
    """运维服务设备档案：挂接所属场站/仓库，追踪正常运行、检修中与报废状态。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "operational": ("maintenance", "retired"),
        "maintenance": ("operational", "retired"),
        "retired": (),
    }

    asset_id: str = field(primary_key=True, description="设备编号")
    name: str = field(description="设备名称")
    site_id: Ref[StorageSite] = field(index=True, description="所在场站或仓库")
    category: str = field(default="general", description="设备类别")
    status: str = field(default="operational", index=True, description="运行状态")

    @action(roles=("DispatchCoordinator", "admin"), description="将设备转入检修维护状态")
    def mark_maintenance(self) -> None:
        if self.status != "operational":
            raise InvariantError(f"设备 {self.asset_id} 当前非正常运行状态", code="ASSET_NOT_OPERATIONAL")
        self.status = "maintenance"

    @action(roles=("DispatchCoordinator", "admin"), description="检修完毕恢复设备正常运行")
    def restore_operational(self) -> None:
        if self.status != "maintenance":
            raise InvariantError(f"设备 {self.asset_id} 当前非检修状态", code="ASSET_NOT_IN_MAINTENANCE")
        self.status = "operational"

    @action(roles=("DispatchCoordinator", "admin"), description="报废下线服务设备")
    def retire(self) -> None:
        self.status = "retired"


@mod_disp.entity(kind="document")
class ServiceTicket(Entity):
    """标准服务与报修工单：覆盖受理、派单、处理中、已完工、退回返工、关单与取消全状态机。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "open": ("dispatched", "cancelled"),
        "dispatched": ("in_progress", "open", "cancelled"),
        "in_progress": ("resolved", "dispatched"),
        "resolved": ("closed", "in_progress"),
        "closed": (),
        "cancelled": (),
    }

    ticket_id: str = field(primary_key=True, description="服务工单号")
    asset_id: Ref[ServiceAssetUnit] = field(index=True, description="关联设备")
    reporter_party_id: Ref[BusinessParty] = field(index=True, description="报修客户或发起主体")
    priority: str = field(default="normal", index=True, description="紧急等级")
    issue_summary: str = field(description="故障或服务需求摘要")
    sla_hours: int = field(default=24, description="服务响应时限（小时）")
    resolution_note: str = field(default="", description="完工处理说明")
    status: str = field(default="open", index=True, description="工单状态")

    @action(roles=("DispatchCoordinator", "admin"), description="向指定外勤工程师派发服务工单并推送待办")
    def dispatch(
        self,
        tx: TxContext,
        actor: Actor,
        work_order_id: str,
        technician_name: str,
    ) -> str:
        if self.status != "open":
            raise InvariantError(f"工单 {self.ticket_id} 仅待派单状态可派工", code="TICKET_NOT_OPEN")
        if not technician_name.strip():
            raise InvariantError("派工工程师姓名不可为空", code="EMPTY_TECHNICIAN_NAME")
        asset = tx.require(ServiceAssetUnit, self.asset_id)
        if asset.status == "retired":
            raise InvariantError(f"设备 {asset.asset_id} 已报废，禁止派工", code="ASSET_RETIRED")
        tx.add(
            ServiceDispatchOrder(
                work_order_id=work_order_id,
                ticket_id=self.ticket_id,
                technician_name=technician_name.strip(),
                status="assigned",
            )
        )
        tx.add(
            ServiceDispatchWorkItem(
                item_id=f"WI-DISP-{work_order_id}",
                ticket_id=self.ticket_id,
                work_order_id=work_order_id,
                from_role=actor.role,
                reply_role="DispatchCoordinator",
                to_target="FieldTechnicianOrgan",
                operation="execute_field_service",
                summary=f"【现场派工】{self.ticket_id} · {self.issue_summary}（指派:{technician_name.strip()}）",
                payload={
                    "ticket_id": self.ticket_id,
                    "work_order_id": work_order_id,
                    "technician_name": technician_name.strip(),
                    "priority": self.priority,
                },
            )
        )
        self.status = "dispatched"
        return work_order_id

    @action(roles=("DispatchCoordinator", "admin"), description="确认外勤已到场开始施工处理")
    def start_work(self) -> None:
        if self.status != "dispatched":
            raise InvariantError(f"工单 {self.ticket_id} 仅已派单状态可进入处理中", code="TICKET_NOT_DISPATCHED")
        self.status = "in_progress"

    @action(roles=("DispatchCoordinator", "admin"), description="登记现场维修完工并提交验收")
    def mark_resolved(self, resolution_note: str) -> None:
        if self.status != "in_progress":
            raise InvariantError(f"工单 {self.ticket_id} 仅处理中状态可标记完工", code="TICKET_NOT_IN_PROGRESS")
        if not resolution_note.strip():
            raise InvariantError("完工处理说明不可为空", code="EMPTY_RESOLUTION_NOTE")
        self.resolution_note = resolution_note.strip()
        self.status = "resolved"

    @action(roles=("DispatchCoordinator", "admin"), description="验收不通过退回继续处理")
    def reopen(self, reason: str) -> None:
        if self.status != "resolved":
            raise InvariantError(f"工单 {self.ticket_id} 仅已完工状态可退回返工", code="TICKET_NOT_RESOLVED")
        self.resolution_note = f"{self.resolution_note} [退回:{reason.strip()}]".strip()
        self.status = "in_progress"

    @action(roles=("DispatchCoordinator", "admin"), description="客户验收确认并正式关单")
    def close(self, tx: TxContext) -> None:
        if self.status != "resolved":
            raise InvariantError(f"工单 {self.ticket_id} 仅已完工状态可关单", code="TICKET_NOT_RESOLVED")
        active_wos = [
            w for w in tx.query(ServiceDispatchOrder, ticket_id=self.ticket_id)
            if w.status in ("assigned", "accepted")
        ]
        if active_wos:
            raise InvariantError("工单仍有未完结的外勤派工单，禁止直接关单", code="TICKET_HAS_ACTIVE_DISPATCH")
        self.status = "closed"

    @action(roles=("DispatchCoordinator", "admin"), description="取消未开始施工的服务工单")
    def cancel(self, tx: TxContext, reason: str = "") -> None:
        if self.status not in ("open", "dispatched"):
            raise InvariantError(f"工单 {self.ticket_id} 当前状态不可取消", code="TICKET_CANNOT_CANCEL")
        for w in tx.query(ServiceDispatchOrder, ticket_id=self.ticket_id):
            if w.status == "assigned":
                w.status = "cancelled"
        if reason.strip():
            self.resolution_note = f"[取消:{reason.strip()}]"
        self.status = "cancelled"


@mod_disp.entity(kind="document")
class ServiceDispatchOrder(Entity):
    """外勤派工执行单：追踪指派、接单、退单改派与完工回执。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "assigned": ("accepted", "reassigned", "cancelled"),
        "accepted": ("completed", "reassigned"),
        "reassigned": (),
        "completed": (),
        "cancelled": (),
    }

    work_order_id: str = field(primary_key=True, description="派工单号")
    ticket_id: Ref[ServiceTicket] = field(index=True, description="所属服务工单")
    technician_name: str = field(description="指派外勤工程师")
    completion_note: str = field(default="", description="现场处置结果")
    status: str = field(default="assigned", index=True, description="派工状态")

    @action(roles=("DispatchCoordinator", "admin"), description="确认外勤接单并推进工单至处理中")
    def accept_assignment(self, tx: TxContext) -> None:
        if self.status != "assigned":
            raise InvariantError(f"派工单 {self.work_order_id} 仅已指派状态可接单", code="WO_NOT_ASSIGNED")
        ticket = tx.require(ServiceTicket, self.ticket_id)
        if ticket.status == "dispatched":
            ticket.status = "in_progress"
        self.status = "accepted"

    @action(roles=("DispatchCoordinator", "admin"), description="退单改派并将服务工单退回待派单队列")
    def reassign(self, tx: TxContext, reason: str) -> None:
        if self.status not in ("assigned", "accepted"):
            raise InvariantError(f"派工单 {self.work_order_id} 当前状态不可退单改派", code="WO_CANNOT_REASSIGN")
        ticket = tx.require(ServiceTicket, self.ticket_id)
        if ticket.status == "dispatched":
            ticket.status = "open"
        elif ticket.status == "in_progress":
            ticket.status = "dispatched"
        self.completion_note = f"[改派:{reason.strip()}]"
        self.status = "reassigned"

    @action(roles=("DispatchCoordinator", "admin"), description="登记派工单现场完工并同步推进主工单至已完工")
    def complete_order(self, tx: TxContext, completion_note: str) -> None:
        if self.status != "accepted":
            raise InvariantError(f"派工单 {self.work_order_id} 仅已接单状态可完工", code="WO_NOT_ACCEPTED")
        if not completion_note.strip():
            raise InvariantError("派工完工说明不可为空", code="EMPTY_COMPLETION_NOTE")
        ticket = tx.require(ServiceTicket, self.ticket_id)
        self.completion_note = completion_note.strip()
        self.status = "completed"
        if ticket.status == "in_progress":
            ticket.resolution_note = completion_note.strip()
            ticket.status = "resolved"

    @action(roles=("DispatchCoordinator", "admin"), description="作废未接单的派工单")
    def cancel(self, tx: TxContext, reason: str = "") -> None:
        if self.status != "assigned":
            raise InvariantError("仅未接单派工单可作废", code="WO_CANNOT_CANCEL")
        if reason.strip():
            self.completion_note = f"[作废:{reason.strip()}]"
        self.status = "cancelled"


@mod_disp.invariant(
    code="STD_SERVICE_DISPATCH_INTEGRITY",
    description="服务工单 SLA 必须大于零、紧急等级合法，且已关单工单不得存在未完结外勤派工单",
)
def inv_service_dispatch_integrity(ctx: ReadContext) -> None:
    orders_by_ticket: dict[str, list[ServiceDispatchOrder]] = {}
    for wo in ctx.query(ServiceDispatchOrder):
        orders_by_ticket.setdefault(wo.ticket_id, []).append(wo)
    for t in ctx.query(ServiceTicket):
        if t.sla_hours <= 0:
            raise InvariantError(f"工单 {t.ticket_id} SLA 时限必须大于零", code="INVALID_SLA_HOURS")
        if t.priority not in _PRIORITIES:
            raise InvariantError(f"工单 {t.ticket_id} 紧急等级非法: {t.priority!r}", code="INVALID_PRIORITY")
        if t.status == "closed":
            active = [w for w in orders_by_ticket.get(t.ticket_id, []) if w.status in ("assigned", "accepted")]
            if active:
                raise InvariantError(f"已关单工单 {t.ticket_id} 仍挂有活跃派工单", code="CLOSED_TICKET_ACTIVE_WO")


@mod_disp.service
class ServiceDispatchService(Service):
    """服务资产建档与工单受理服务"""

    @op(roles=("DispatchCoordinator", "admin"), description="登记场站运维服务设备档案")
    def register_service_asset(
        self,
        tx: TxContext,
        asset_id: str,
        name: str,
        site_id: Ref[StorageSite],
        category: str = "general",
    ) -> str:
        tx.require(StorageSite, site_id)
        tx.add(
            ServiceAssetUnit(
                asset_id=asset_id,
                name=name,
                site_id=site_id,
                category=category,
                status="operational",
            )
        )
        return asset_id

    @op(roles=("DispatchCoordinator", "admin"), description="受理客户或场站报修服务工单")
    def submit_ticket(
        self,
        tx: TxContext,
        ticket_id: str,
        asset_id: Ref[ServiceAssetUnit],
        reporter_party_id: Ref[BusinessParty],
        issue_summary: str,
        priority: str = "normal",
        sla_hours: int = 24,
    ) -> str:
        asset = tx.require(ServiceAssetUnit, asset_id)
        if asset.status == "retired":
            raise InvariantError(f"设备 {asset_id} 已报废，无法受理报修工单", code="ASSET_RETIRED")
        tx.require(BusinessParty, reporter_party_id)
        if not issue_summary.strip():
            raise InvariantError("工单故障摘要不可为空", code="EMPTY_ISSUE_SUMMARY")
        tx.add(
            ServiceTicket(
                ticket_id=ticket_id,
                asset_id=asset_id,
                reporter_party_id=reporter_party_id,
                priority=priority,
                issue_summary=issue_summary.strip(),
                sla_hours=sla_hours,
                status="open",
            )
        )
        return ticket_id


@mod_disp.role
class DispatchCoordinator(Role):
    """运维调度员：负责设备档案维护、工单受理、外勤派单改派与完工验收关单。"""

    allowed_actions = (
        ServiceDispatchService.register_service_asset,
        ServiceAssetUnit.mark_maintenance,
        ServiceAssetUnit.restore_operational,
        ServiceAssetUnit.retire,
        ServiceDispatchService.submit_ticket,
        ServiceTicket.dispatch,
        ServiceTicket.start_work,
        ServiceTicket.mark_resolved,
        ServiceTicket.reopen,
        ServiceTicket.close,
        ServiceTicket.cancel,
        ServiceDispatchOrder.accept_assignment,
        ServiceDispatchOrder.reassign,
        ServiceDispatchOrder.complete_order,
        ServiceDispatchOrder.cancel,
    )
    can_delegate_to = ("FieldTechnicianOrgan",)

    @sop(trigger="收到设备报修、运维工单请求或外勤完工改派回执")
    def coordinate_field_service(self) -> str:
        """核验设备状态后受理建单并向合适外勤工程师派工，跟踪接单、改派与客户验收关单。"""
        return "核验设备与 SLA 后派发外勤工单，跟踪完工验收后闭环关单。"


service_dispatch.flow(
    "service_dispatch_flow",
    title="服务报修、外勤派单与验收关单主流程",
    description="服务工单受理、外勤工程师派工接单、退单改派、现场完工与客户验收关单全闭环",
    entities=(ServiceTicket, ServiceDispatchOrder),
    work_items=(ServiceDispatchWorkItem,),
    roles=(DispatchCoordinator,),
)

__all__ = [
    "service_dispatch",
    "FieldTechnicianOrgan",
    "ServiceDispatchWorkItem",
    "ServiceAssetUnit",
    "ServiceTicket",
    "ServiceDispatchOrder",
    "ServiceDispatchService",
    "DispatchCoordinator",
]
