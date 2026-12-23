"""TDD suite for human-centric Ontology Overview projections.

Verifies the 3 orthogonal human-facing Mermaid views + structured ``overview_brief``:
1. ``service_boundary``  -- Left (Inbound public Service + counter Role) | Center (Core internal Service/Role/Domain) | Right (Outbound ServiceInterface + organ/counterparty AgentInterface)
2. ``domain_model``      -- Pure Entity classDiagram (with [PK]/[masked]/[RLS] + BusinessInvariants, zero Service clutter; empty string for stateless service-only ontologies)
3. ``business_process``  -- Deterministic collaboration flow (external entry, Role + @sop trigger, AST-extracted WorkItem dispatches vs dashed SOP delegation)
4. ``overview_brief``    -- Concise structured brief & ``recommended_views`` returned by ``describe()`` & ``inspect_ontology``
5. Full backward compatibility of legacy ``overview`` / ``class_diagram`` / ``state_diagrams``.
"""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

from openontology import (
    AgentInterface,
    Entity,
    Ontology,
    ReadContext,
    Ref,
    Role,
    Service,
    ServiceInterface,
    TxContext,
    Value,
    WorkItem,
    action,
    field,
    op,
    skill,
    sop,
)
from openontology.mcp.builder_tools import inspect_ontology


def _build_coldchain_sample() -> Ontology:
    onto = Ontology("coldchain_med")

    class LotStockView(Value):
        lot_id: str
        available_boxes: int

    class ColdChainApi(ServiceInterface):
        @op(readonly=True)
        def check_lot(self, lot_id: str) -> LotStockView: ...

    class ErpSyncApi(ServiceInterface):
        @op(readonly=True)
        def lookup_sku(self, sku: str) -> dict: ...

    class FeishuApprovalOrgan(AgentInterface):
        @skill
        def approve_dispatch(self) -> str: ...

    class CarrierAgent(AgentInterface):
        @skill
        def book_cold_truck(self) -> str: ...

    onto.use(ErpSyncApi)
    onto.use(FeishuApprovalOrgan, trust="organ")
    onto.use(CarrierAgent, trust="counterparty")

    @onto.entity
    class LotInventory(Entity):
        lot_id: str = field(primary_key=True)
        warehouse_id: str = field(rls_tag=True, index=True)
        supplier_phone: str = field(masked=True)
        available_boxes: int = field(default=100)

        @action(roles=("WarehouseOperator", "ColdChainService"))
        def deduct(self, boxes: int) -> None:
            self.available_boxes -= boxes

    @onto.entity
    class DispatchOrder(Entity):
        order_id: str = field(primary_key=True)
        warehouse_id: str = field(rls_tag=True, index=True)
        lot_id: Ref[LotInventory]
        status: str = field(default="draft", index=True)
        __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
            "draft": ("approved", "cancelled"),
            "approved": ("dispatched", "cancelled"),
            "dispatched": ("delivered",),
            "delivered": (),
            "cancelled": (),
        }

        @action(roles=("CustomerDesk",))
        def approve(self) -> None:
            self.status = "approved"

        @action(roles=("ColdChainService",))
        def mark_dispatched(self) -> None:
            self.status = "dispatched"

    @onto.invariant(code="NON_NEGATIVE_STOCK", description='可用库存不能小于 0（含"引号"与\n换行）')
    def check_stock_non_negative(tx: TxContext) -> None:
        for lot in tx.all(LotInventory):
            assert lot.available_boxes >= 0

    @onto.service
    class ColdChainService(Service, ColdChainApi):
        @op(readonly=True)
        def check_lot(self, tx: ReadContext, lot_id: str) -> LotStockView:
            lot = tx.require(LotInventory, lot_id)
            return LotStockView(lot_id=lot.lot_id, available_boxes=lot.available_boxes)

    @onto.service
    class InternalDispatchService(Service):
        @op(roles=("WarehouseOperator",))
        def dispatch_lot(self, tx: TxContext, order_id: str, boxes: int) -> LotStockView:
            order = tx.require(DispatchOrder, order_id)
            lot = tx.require(LotInventory, order.lot_id)
            lot.deduct(boxes=boxes)
            order.mark_dispatched()
            tx.add(
                WorkItem(
                    item_id=f"WI-{order.order_id}",
                    from_role=tx.actor.role,
                    to_target="CarrierAgent",
                    operation="book_cold_truck",
                    summary="预约冷链车",
                    payload={"order_id": order.order_id},
                )
            )
            return LotStockView(lot_id=lot.lot_id, available_boxes=lot.available_boxes)

    @onto.role
    class CustomerDesk(Role):
        """对外客户服务柜台"""

        public = True
        allowed_actions = (DispatchOrder.approve,)
        can_delegate_to = ("WarehouseOperator", "FeishuApprovalOrgan")

        @sop(trigger="收到客户紧急发运咨询")
        def triage_request(self) -> str:
            """核验资质后审批订单并委派库房发运。"""
            return "核验资质后审批订单并委派库房发运。"

    @onto.role
    class WarehouseOperator(Role):
        """内部冷链库房管理员"""

        allowed_actions = (InternalDispatchService.dispatch_lot, LotInventory.deduct)
        can_delegate_to = ("CarrierAgent", "ErpSyncApi")

        @sop(trigger="收到已审批发运单")
        def execute_dispatch(self) -> str:
            """查库存、预演并执行发运。"""
            return "查库存、预演并执行发运。"

    return onto


def test_human_centric_three_views_on_full_ontology() -> None:
    onto = _build_coldchain_sample()
    mm = onto.to_mermaid()
    desc = onto.describe()

    # 1. Service & Boundary Model (Left Inbound | Center Core | Right Outbound)
    sb = mm["service_boundary"]
    assert "flowchart LR" in sb
    assert "subGraphTitleMargin" in sb
    assert 'subgraph INBOUND["对外提供 · 服务窗口"]' in sb
    assert 'subgraph CORE["业务系统核心 · coldchain_med"]' in sb
    assert 'subgraph OUTBOUND["外部依赖 · 系统与协作者"]' in sb
    # Public Service + Public Counter Role are BOTH in INBOUND
    assert "PUB_S_ColdChainService" in sb
    assert "PUB_R_CustomerDesk" in sb
    assert "柜台" in sb
    # Internal Service + Internal Role + Domain summary in CORE
    assert "INT_S_InternalDispatchService" in sb
    assert "INT_R_WarehouseOperator" in sb
    assert "DOM_CORE" in sb
    # Outbound ServiceInterface + Organ + Counterparty cleanly distinguished
    assert "EXT_S_ErpSyncApi" in sb
    assert "EXT_A_FeishuApprovalOrgan" in sb and "自有外部终端" in sb
    assert "EXT_A_CarrierAgent" in sb and "外部对手方" in sb
    # No M2 meta-jargon leaking into human-centric service_boundary
    for jargon in ("强耦合", "符号主体", "联结主体"):
        assert jargon not in sb
    # AST-detected WorkItem edge from InternalDispatchService -> CarrierAgent (localized Chinese)
    assert "INT_S_InternalDispatchService -->|协作任务：book_cold_truck| EXT_A_CarrierAgent" in sb

    # 2. Pure Domain Model (Entities + [主键]/[脱敏]/[数据范围] + BusinessInvariants, ZERO Service classes)
    dm = mm["domain_model"]
    assert dm.startswith("classDiagram")
    assert "class LotInventory {" in dm
    assert "class DispatchOrder {" in dm
    assert "[主键]" in dm
    assert "[脱敏]" in dm
    assert "[数据范围]" in dm
    assert "DispatchOrder --> LotInventory : lot_id" in dm
    assert 'class BusinessInvariants["业务红线"] {' in dm
    assert "可用库存不能小于 0" in dm
    # Services must NOT clutter pure domain_model
    assert "class ColdChainService" not in dm
    assert "class InternalDispatchService" not in dm

    # 3. Deterministic Business Process UML Swimlane Activity Diagram
    bp = mm["business_process"]
    assert "flowchart " in bp
    assert "subGraphTitleMargin" in bp
    assert "EXT_USER" in bp
    # Swimlanes per participant
    assert "subgraph LANE_CustomerDesk" in bp
    assert "subgraph LANE_WarehouseOperator" in bp
    assert "subgraph LANE_CarrierAgent" in bp
    # External user reaches public service op & public counter role
    assert "EXT_USER -->" in bp
    assert "CustomerDesk" in bp
    assert "收到客户紧急发运咨询" in bp
    assert "收到已审批发运单" in bp
    # AST-followed FSM chain: CustomerDesk approves (draft->approved) -> WarehouseOperator dispatches (approved->dispatched)
    assert "BP_OP_DispatchOrder_approve --> BP_OP_InternalDispatchService_dispatch_lot" in bp
    # Solid deterministic AST-extracted async handoff edge (localized Chinese)
    assert "==>|异步派单" in bp
    # Dashed SOP-level delegation edge for targets not hard-coded in an op
    assert "-.->|可委派 / SOP|" in bp
    assert "ErpSyncApi (外部只读)" in bp
    # Chinese state transition labels visible on action nodes
    assert "草稿 → 已审批" in bp
    assert "已审批 → 已派单" in bp
    # Chinese role descriptions used in swimlane headers
    assert "💬 对外客户服务柜台" in bp
    assert "👤 内部冷链库房管理员" in bp

    # 4. Structured overview_brief in describe()
    brief = desc["overview_brief"]
    assert brief["name"] == "coldchain_med"
    assert "coldchain_med" in brief["headline"]
    assert [s["name"] for s in brief["inbound"]["public_services"]] == ["ColdChainService"]
    assert [r["name"] for r in brief["inbound"]["public_roles"]] == ["CustomerDesk"]
    assert [s["name"] for s in brief["internal"]["private_services"]] == ["InternalDispatchService"]
    assert [r["name"] for r in brief["internal"]["private_roles"]] == ["WarehouseOperator"]
    assert len(brief["internal"]["invariants"]) == 1
    assert brief["recommended_views"] == [
        "service_boundary",
        "domain_model",
        "business_process",
        "state_diagrams",
    ]

    # 5. Legacy views remain fully intact
    assert "flowchart LR" in mm["overview"]
    assert mm["class_diagram"].startswith("classDiagram")
    assert "DispatchOrder" in mm["state_diagrams"]


def test_stateless_public_service_ontology_omits_empty_domain_model() -> None:
    onto = Ontology("quick_quote")

    class QuoteApi(ServiceInterface):
        @op(readonly=True)
        def calc_price(self, sku: str, qty: int) -> dict: ...

    @onto.service
    class QuoteService(Service, QuoteApi):
        @op(readonly=True)
        def calc_price(self, tx: ReadContext, sku: str, qty: int) -> dict:
            return {"sku": sku, "qty": qty, "total": qty * 100}

    mm = onto.to_mermaid()
    desc = onto.describe()

    assert mm["domain_model"] == ""
    assert mm["state_diagrams"] == {}
    assert "PUB_S_QuoteService" in mm["service_boundary"]
    assert "DOM_CORE" not in mm["service_boundary"]
    assert "OUTBOUND" not in mm["service_boundary"]
    assert "EXT_USER" in mm["business_process"]
    assert "QuoteService.calc_price" in mm["business_process"]
    assert desc["overview_brief"]["recommended_views"] == [
        "service_boundary",
        "business_process",
    ]


def test_inspect_ontology_exposes_human_centric_views_and_brief(tmp_path: Path) -> None:
    dom_file = tmp_path / "mini_domain.py"
    dom_file.write_text(
        """from openontology import Ontology, ReadContext, Service, ServiceInterface, op

onto = Ontology("mini_quote")

class MiniApi(ServiceInterface):
    @op(readonly=True)
    def ping(self, msg: str) -> str: ...

@onto.service
class MiniService(Service, MiniApi):
    @op(readonly=True)
    def ping(self, tx: ReadContext, msg: str) -> str:
        return msg
""",
        encoding="utf-8",
    )
    res = inspect_ontology(str(dom_file))
    assert "overview_brief" in res
    assert res["overview_brief"]["name"] == "mini_quote"
    assert set(res["mermaid"].keys()) >= {
        "service_boundary",
        "domain_model",
        "business_process",
        "overview",
        "class_diagram",
        "state_diagrams",
    }
    assert res["mermaid"]["domain_model"] == ""
    assert "PUB_S_MiniService" in res["mermaid"]["service_boundary"]


def test_o2c_entity_action_workitem_surfaces_in_service_boundary() -> None:
    from examples.o2c.domain.o2c_domain import o2c

    mm = o2c.to_mermaid()
    assert "DOM_CORE -->|协作任务：patch_account| EXT_S_LegacyCrmService" in mm["service_boundary"]
    assert "BusinessInvariants" in mm["domain_model"]
    assert "ORDER_AMOUNT_NON_NEGATIVE" in mm["domain_model"]
    # Inherited unchanged ExportOrder actions should not clutter business_process
    assert "BP_OP_SalesOrder_cancel" in mm["business_process"]
    assert "BP_OP_ExportOrder_cancel" not in mm["business_process"]
    assert "BP_OP_ExportOrder_mark_overdue" not in mm["business_process"]


def test_facility_repair_deterministic_uml_swimlane_activity_diagram() -> None:
    from examples.facility.domain.facility_domain import facility

    mm = facility.to_mermaid()
    # WorkItem subclass (DispatchWorkOrder) + module constant (_TECH_TARGET) resolved deterministically in Chinese!
    assert "DOM_CORE -->|派单：接收外勤派单| EXT_A_FieldTechnicianOrgan" in mm["service_boundary"]
    assert "物业调度员（内部岗位 · 1 条指引）" in mm["service_boundary"]
    assert "商铺与设备单元" in mm["service_boundary"]
    assert "报修工单" in mm["service_boundary"]
    assert "外勤派单任务" in mm["service_boundary"]
    # Pure Chinese domain_model & state_diagrams
    assert 'class AssetUnit["商铺与设备单元"]' in mm["domain_model"]
    assert 'class RepairTicket["报修工单"]' in mm["domain_model"]
    assert 'class DispatchWorkOrder["外勤派单任务"] {\n        <<协作待办>>' in mm["domain_model"]
    assert "class DispatchWorkOrder {\n        <<WorkItem>>" in mm["class_diagram"]
    brief = facility.describe()["overview_brief"]
    assert brief["internal"]["entities"] == ["AssetUnit", "RepairTicket"]
    assert brief["internal"]["work_items"] == ["DispatchWorkOrder"]
    assert "2 个核心实体" in brief["headline"] and "1 类协作待办" in brief["headline"]
    assert "+关联_商铺与设备单元 所属单元" in mm["domain_model"]
    assert "+开始处理待办()" in mm["domain_model"]
    assert "+红线1 工单优先级必须属于低/普通/紧急范围内。" in mm["domain_model"]
    assert 'state "待处理" as open' in mm["state_diagrams"]["RepairTicket"]
    assert 'state "已派单" as dispatched' in mm["state_diagrams"]["RepairTicket"]
    assert 'state "已完成" as COMPLETED' in mm["state_diagrams"]["DispatchWorkOrder"]

    bp = mm["business_process"]
    assert "flowchart " in bp
    assert 'BP_START(("●"))' in bp
    assert "BP_START --> BP_OP_register_asset_unit" in bp
    # Chinese swimlane titles from PIM docstrings (zero raw English class names in visible labels!)
    assert 'subgraph LANE_DispatcherRole["👤 物业调度员"]' in bp
    assert 'subgraph LANE_FieldTechnicianOrgan["🏢 外勤维修工终端"]' in bp
    # Chinese action descriptions on nodes
    assert "登记园区商铺或设备单元主数据" in bp
    assert "派单给外勤维修工" in bp
    assert "系统回执推进到场开工" in bp
    assert "系统回执推进完工" in bp
    assert "关单" in bp
    assert "取消报修" in bp
    # Chinese state labels & end circles
    assert "待处理 → 已派单" in bp
    assert "已派单 → 处理中" in bp
    assert "处理中 → 已完工" in bp
    assert "已完工待验收 → 已关单" in bp
    assert 'BP_END_RepairTicket_closed(("结束<br/>已关单"))' in bp
    assert 'BP_END_RepairTicket_cancelled(("结束<br/>已取消"))' in bp
    # Prerequisite entity chain & cross-swimlane lifecycle chain
    assert "BP_OP_register_asset_unit --> BP_OP_create_repair_ticket" in bp
    assert "BP_OP_create_repair_ticket --> BP_OP_RepairTicket_dispatch" in bp
    assert "BP_OP_RepairTicket_dispatch ==>|异步派单：接收外勤派单| BP_RECV_FieldTechnicianOrgan_receive_dispatch" in bp
    assert "BP_RECV_FieldTechnicianOrgan_receive_dispatch -.->|回执回报|" in bp
    assert "BP_OP_RepairTicket_start_repair --> BP_OP_RepairTicket_resolve" in bp
    assert "BP_OP_RepairTicket_resolve --> BP_OP_RepairTicket_close" in bp
    assert "classDef finalNode" in bp
    # External FieldTechnicianOrgan is ontology-unaware: receives A2A dispatch only (never invokes RepairTicket actions)
    tech_lane = bp.split("subgraph LANE_FieldTechnicianOrgan")[1].split("    end")[0]
    assert "BP_RECV_FieldTechnicianOrgan_receive_dispatch" in tech_lane
    assert "BP_OP_RepairTicket_start_repair" not in tech_lane
    assert "BP_OP_RepairTicket_resolve" not in tech_lane
