"""Deterministic Optimistic Happy-Path Mermaid projection regression tests.

Verifies that ``onto.to_mermaid()`` and ``inspect_ontology(...)`` deterministically emit:
1. Top-level ``mermaid["happy_path"]`` alongside complete ``mermaid["business_process"]``.
2. Per-flow ``mermaid["process_flows"][flow_name]["happy_path"]`` alongside each complete sub-flow.
3. Strict filtering of master/ledger CRUD, side edits/reassignments, rollbacks/unaudits, and
   abort/cancel/overdue branches, paired with an exact deterministic ``omitted_branches`` inventory.
4. Clean external WorkItem dispatch/receipt round-trips, zero redundant transitive shortcuts,
   zero cycles, and graceful fallback on master-only or stateless ontologies.
"""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

from openontology import Entity, Ontology, ReadContext, Service, ServiceInterface, TxContext, action, field, op
from openontology.mcp.builder_tools import inspect_ontology


def test_facility_repair_happy_path_is_linear_and_reports_exact_omitted_branches() -> None:
    from examples.facility.domain.facility_domain import facility

    mm = facility.to_mermaid()
    assert "happy_path" in mm
    assert "business_process" in mm  # Complete process diagram remains intact

    hp = mm["happy_path"]
    diag = hp["mermaid"]
    assert "flowchart LR" in diag
    assert 'HP_START(("● 开始"))' in diag
    assert 'HP_END(("● 结束"))' in diag
    assert hp["node_count"] == 8
    assert hp["edge_count"] == 7

    # Exact linear positive main trunk with external async round-trip
    assert "HP_START --> HP_OP_create_repair_ticket" in diag
    assert "HP_OP_create_repair_ticket --> HP_OP_RepairTicket_dispatch" in diag
    assert "HP_OP_RepairTicket_dispatch ==>|异步派单| HP_RECV_FieldTechnicianOrgan" in diag
    assert "HP_RECV_FieldTechnicianOrgan -.->|回执推进| HP_OP_RepairTicket_start_repair" in diag
    assert "HP_OP_RepairTicket_start_repair --> HP_OP_RepairTicket_resolve" in diag
    assert "HP_OP_RepairTicket_resolve --> HP_OP_RepairTicket_close" in diag
    assert "HP_OP_RepairTicket_close --> HP_END" in diag

    # Transitive reduction must remove redundant receipt shortcut directly to resolve
    assert "HP_RECV_FieldTechnicianOrgan -.->|回执推进| HP_OP_RepairTicket_resolve" not in diag

    # Non-happy-path actions must be excluded from diagram
    for excluded in (
        "HP_OP_register_asset_unit",
        "HP_OP_RepairTicket_update_ticket",
        "HP_OP_RepairTicket_reassign",
        "HP_OP_RepairTicket_return_to_open",
        "HP_OP_RepairTicket_reopen_from_receipt",
        "HP_OP_RepairTicket_reject_from_receipt",
        "HP_OP_RepairTicket_cancel",
    ):
        assert excluded not in diag

    # Complete business_process still preserves all branches
    bp = mm["business_process"]
    assert "BP_OP_RepairTicket_cancel" in bp
    assert "BP_OP_register_asset_unit" in bp

    # Exact deterministic omitted_branches inventory
    cats = {it["category"]: it["actions"] for it in hp["omitted_branches"]}
    assert set(cats.keys()) == {"修改与改派", "退回与反审", "作废与异常分支", "基础档案与台账维护"}
    assert "取消报修" in cats["作废与异常分支"]
    assert any("退回" in a for a in cats["退回与反审"])
    assert any("改派" in a for a in cats["修改与改派"])
    assert hp["omitted_summary"].startswith("已省略非主干分支：")


def test_o2c_happy_path_filters_negative_and_master_actions_while_preserving_completion() -> None:
    from examples._archive.o2c.domain.o2c_domain import o2c

    mm = o2c.to_mermaid()
    hp = mm["happy_path"]
    diag = hp["mermaid"]

    # Main positive pipeline preserved end-to-end
    assert "HP_OP_create_order --> HP_OP_SalesOrder_confirm" in diag
    assert "HP_OP_SalesOrder_confirm --> HP_OP_create_delivery" in diag
    assert "HP_OP_create_delivery --> HP_OP_complete_delivery" in diag
    assert "HP_OP_complete_delivery --> HP_END" in diag

    # Negative / exception / master actions filtered out
    for excluded in (
        "HP_OP_SalesOrder_cancel",
        "HP_OP_SalesOrder_mark_overdue",
        "HP_OP_escalate_credit_approval",
        "HP_OP_CustomerProfile_update_credit_limit",
        "HP_OP_sync_customer_from_crm",
    ):
        assert excluded not in diag

    cats = {it["category"] for it in hp["omitted_branches"]}
    assert "作废与异常分支" in cats
    assert "基础档案与台账维护" in cats


def test_huaxia_erp_top_level_and_all_four_process_flows_have_connected_happy_paths() -> None:
    from examples.huaxia_erp.domain import huaxia_erp

    mm = huaxia_erp.to_mermaid()

    # 1. Top-level happy_path: zero master/ledger noise, both SO & PO dispatch to ApprovalDirectorOrgan, zero cycles
    top_hp = mm["happy_path"]
    top_diag = top_hp["mermaid"]
    assert "HP_OP_MasterDataService_record_stock_count" not in top_diag
    assert "HP_OP_SalesService_revise_sales_order" not in top_diag
    assert "HP_OP_ProcurementService_revise_purchase_order" not in top_diag
    assert "HP_OP_SalesOrder_unaudit" not in top_diag
    assert "HP_OP_PurchaseOrder_cancel" not in top_diag
    assert "HP_OP_SalesOrder_request_replenishment" not in top_diag
    # Both sales & procurement orders dispatch to ApprovalDirectorOrgan
    assert "HP_OP_SalesOrder_submit ==>|异步派单| HP_RECV_ApprovalDirectorOrgan" in top_diag
    assert "HP_OP_PurchaseOrder_submit ==>|异步派单| HP_RECV_ApprovalDirectorOrgan" in top_diag
    assert "HP_RECV_ApprovalDirectorOrgan -.->|回执推进| HP_OP_OperationsService_apply_approval_receipt" in top_diag
    # Receipt advances downstream stock docs only (NEVER cycles back into PO creators)
    assert "HP_OP_OperationsService_apply_approval_receipt --> HP_OP_SalesService_create_sales_stock_doc" in top_diag
    assert "HP_OP_OperationsService_apply_approval_receipt --> HP_OP_ProcurementService_create_purchase_stock_doc" in top_diag
    assert "HP_OP_OperationsService_apply_approval_receipt --> HP_OP_ProcurementService_create_purchase_order" not in top_diag
    assert (
        "HP_OP_OperationsService_apply_approval_receipt --> HP_OP_ProcurementService_create_purchase_from_sales_order"
        not in top_diag
    )
    assert "HP_OP_PurchaseOrder_submit --> HP_END" not in top_diag

    # 2. Every process flow exposes BOTH complete flow and strictly simpler connected happy_path
    assert set(mm["process_flows"].keys()) == {"purchase_flow", "sales_flow", "transfer_flow", "finance_flow"}
    for fk, fv in mm["process_flows"].items():
        assert "happy_path" in fv
        fhp = fv["happy_path"]
        assert fhp["mermaid"].startswith("%%{init:")
        assert fhp["node_count"] < fv["node_count"], f"{fk}: happy_path should have fewer nodes than complete flow"
        assert fhp["edge_count"] <= fv["edge_count"], f"{fk}: happy_path should not exceed complete flow edges"
        assert fhp["omitted_branches"], f"{fk}: expected deterministic omitted_branches inventory"

    # 3. sales_flow happy_path is a single connected end-to-end linear pipeline (8 nodes, 7 edges)
    sales_hp = mm["process_flows"]["sales_flow"]["happy_path"]
    sdiag = sales_hp["mermaid"]
    assert sales_hp["node_count"] == 8
    assert sales_hp["edge_count"] == 7
    assert "HP_START --> HP_OP_SalesService_create_sales_order" in sdiag
    assert "HP_START --> HP_OP_SalesService_create_sales_stock_doc" not in sdiag
    assert "HP_OP_SalesService_create_sales_order --> HP_OP_SalesOrder_submit" in sdiag
    assert "HP_OP_SalesOrder_submit ==>|异步派单| HP_RECV_ApprovalDirectorOrgan" in sdiag
    assert "HP_RECV_ApprovalDirectorOrgan -.->|回执推进| HP_OP_OperationsService_apply_approval_receipt" in sdiag
    assert "HP_OP_OperationsService_apply_approval_receipt --> HP_OP_SalesService_create_sales_stock_doc" in sdiag
    assert "HP_OP_SalesService_create_sales_stock_doc --> HP_OP_SalesStockDoc_audit" in sdiag
    assert "HP_OP_SalesStockDoc_audit --> HP_END" in sdiag

    # 4. purchase_flow happy_path connects PO creation -> submit -> approval receipt -> stock doc -> audit -> END
    purch_hp = mm["process_flows"]["purchase_flow"]["happy_path"]
    pdiag = purch_hp["mermaid"]
    assert "HP_OP_ProcurementService_create_purchase_order --> HP_OP_PurchaseOrder_submit" in pdiag
    assert "HP_OP_PurchaseOrder_submit ==>|异步派单| HP_RECV_ApprovalDirectorOrgan" in pdiag
    assert "HP_RECV_ApprovalDirectorOrgan -.->|回执推进| HP_OP_OperationsService_apply_approval_receipt" in pdiag
    assert "HP_OP_OperationsService_apply_approval_receipt --> HP_OP_ProcurementService_create_purchase_stock_doc" in pdiag
    assert "HP_OP_ProcurementService_create_purchase_stock_doc --> HP_OP_PurchaseStockDoc_audit" in pdiag
    assert "HP_OP_PurchaseStockDoc_audit --> HP_END" in pdiag


def test_happy_path_graceful_fallback_on_master_only_and_stateless_ontologies(tmp_path: Path) -> None:
    # Master-only ontology should fall back cleanly without crashing
    master_onto = Ontology("catalog_only")

    @master_onto.entity(kind="master")
    class CatalogItem(Entity):
        """目录档案"""

        sku: str = field(primary_key=True, description="编号")
        status: str = field(default="active", description="状态")
        __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
            "active": ("disabled",),
            "disabled": ("active",),
        }

        @action(roles=("admin",))
        def disable(self) -> None:
            """停用档案"""
            self.status = "disabled"

    @master_onto.action(roles=("admin",))
    def register_item(tx: TxContext, sku: str) -> str:
        """登记档案"""
        tx.add(CatalogItem(sku=sku))
        return sku

    m_hp = master_onto.to_mermaid()["happy_path"]
    assert isinstance(m_hp, dict)
    assert "mermaid" in m_hp and "omitted_branches" in m_hp
    assert "HP_OP_register_item" in m_hp["mermaid"]

    # Stateless public service via inspect_ontology also exposes happy_path key cleanly
    dom_file = tmp_path / "stateless_demo.py"
    dom_file.write_text(
        """from openontology import Ontology, ReadContext, Service, ServiceInterface, op

onto = Ontology("stateless_quote")

class QuoteApi(ServiceInterface):
    @op(readonly=True)
    def quote(self, sku: str) -> int: ...

@onto.service
class QuoteService(Service, QuoteApi):
    @op(readonly=True)
    def quote(self, tx: ReadContext, sku: str) -> int:
        return 42
""",
        encoding="utf-8",
    )
    info = inspect_ontology(str(dom_file))
    assert "happy_path" in info["mermaid"]
    assert info["mermaid"]["happy_path"]["mermaid"] == ""
    assert info["mermaid"]["happy_path"]["node_count"] == 0
    assert "QuoteService.quote" in info["mermaid"]["business_process"]


def test_attachment_ref_chinese_label_and_happy_path_exception_and_child_item_ordering() -> None:
    """Ratchet for Swarm #188 M2 Bugs 1 & 2:
    1. AttachmentRef | None on both Entity fields and WorkItem Value result models maps cleanly to '附件'.
    2. Exception/isolation entities & redispatch recovery actions are filtered out of happy_path.
    3. Stateless child-item creators never chain after parent's terminal sign-off action.
    """
    from pydantic import Field as PydanticField
    from openontology import AgentInterface, AttachmentRef, Ref, Role, Value, WorkItem, sop

    onto = Ontology("dispatch_ratchet")

    @onto.entity
    class DispatchDoc(Entity):
        """履约主单"""

        doc_id: str = field(primary_key=True, description="主单号")
        proof_file: AttachmentRef | None = field(default=None, description="发车合规附件")
        status: str = field(default="draft", description="主单状态")
        __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
            "draft": ("dispatched",),
            "dispatched": ("in_transit",),
            "in_transit": ("delivered", "exception_isolated"),
            "exception_isolated": ("dispatched", "claimed_voided"),
            "delivered": (),
            "claimed_voided": (),
        }
        __state_labels__: ClassVar[dict[str, str]] = {
            "draft": "草稿",
            "dispatched": "已派单",
            "in_transit": "执行中",
            "delivered": "已签收",
            "exception_isolated": "异常隔离",
            "claimed_voided": "作废理赔",
        }

        @action(roles=("Dispatcher",))
        def dispatch(self) -> None:
            """调度派发"""
            if self.status != "draft":
                raise ValueError("仅草稿可派发")
            self.status = "dispatched"

        @action(roles=("Dispatcher",))
        def start_transit(self) -> None:
            """发车启运"""
            if self.status != "dispatched":
                raise ValueError("仅已派单可启运")
            self.status = "in_transit"

        @action(roles=("Dispatcher",))
        def sign_off(self) -> None:
            """质检签收完工"""
            if self.status != "in_transit":
                raise ValueError("仅执行中可签收")
            self.status = "delivered"

    @onto.entity
    class DocItem(Entity):
        """履约明细"""

        item_id: str = field(primary_key=True, description="明细号")
        doc_id: Ref[DispatchDoc] = field(description="关联主单")
        title: str = field(description="明细品名")

    @onto.entity
    class ExceptionRecord(Entity):
        """异常隔离单"""

        case_id: str = field(primary_key=True, description="异常单号")
        doc_id: Ref[DispatchDoc] = field(description="关联主单")
        status: str = field(default="isolated", description="异常状态")
        __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
            "isolated": ("redispatched", "claimed_voided"),
            "redispatched": (),
            "claimed_voided": (),
        }

    class ReceiptPayload(Value):
        """回执凭证"""

        summary: str = PydanticField(description="回执说明")
        photo: AttachmentRef | None = PydanticField(default=None, description="现场凭证照片")

    class FieldExecutor(AgentInterface):
        """外勤执行端"""

        trust: ClassVar[str] = "organ"

    @onto.entity
    class ExecuteTask(WorkItem):
        """外勤任务"""

        __result_model__: ClassVar[type[Value]] = ReceiptPayload

    @onto.service
    class DispatchService(Service):
        """主流程服务"""

        @op(roles=("Dispatcher",))
        def create_doc(self, tx: TxContext, doc_id: str) -> str:
            """创建主单"""
            tx.add(DispatchDoc(doc_id=doc_id, status="draft"))
            return doc_id

        @op(roles=("Dispatcher",))
        def add_doc_item(self, tx: TxContext, item_id: str, doc_id: Ref[DispatchDoc], title: str) -> str:
            """补录明细"""
            doc = tx.get(DispatchDoc, doc_id)
            if doc is None or doc.status != "draft":
                raise ValueError("仅草稿主单可补录明细")
            tx.add(DocItem(item_id=item_id, doc_id=doc_id, title=title))
            return item_id

        @op(roles=("Dispatcher",))
        def report_exception(self, tx: TxContext, case_id: str, doc_id: Ref[DispatchDoc]) -> str:
            """上报异常隔离"""
            doc = tx.get(DispatchDoc, doc_id)
            if doc is None or doc.status != "in_transit":
                raise ValueError("仅执行中可上报异常")
            doc.status = "exception_isolated"
            tx.add(ExceptionRecord(case_id=case_id, doc_id=doc_id, status="isolated"))
            return case_id

        @op(roles=("Dispatcher",))
        def approve_redispatch(self, tx: TxContext, case_id: Ref[ExceptionRecord]) -> str:
            """核准退单重派"""
            case = tx.get(ExceptionRecord, case_id)
            if case is None or case.status != "isolated":
                raise ValueError("仅隔离单可核准重派")
            case.status = "redispatched"
            return case_id

    @onto.role
    class Dispatcher(Role):
        """调度员"""

        allowed_actions: ClassVar[tuple[str, ...]] = (
            "DispatchService.create_doc",
            "DispatchService.add_doc_item",
            "DispatchDoc.dispatch",
            "DispatchDoc.start_transit",
            "DispatchDoc.sign_off",
            "DispatchService.report_exception",
            "DispatchService.approve_redispatch",
        )

        @sop(trigger="日常调度")
        def work(self) -> str:
            return "受理主单、补录明细并跟进派发签收"

    mm = onto.to_mermaid()
    dm = mm["domain_model"]
    # Bug 1: AttachmentRef | None renders as Chinese '附件' on BOTH Entity and Value result models!
    assert "AttachmentRef" not in dm
    assert "+附件 发车合规附件" in dm
    assert "+附件 现场凭证照片" in dm
    assert "+文本 现场凭证照片" not in dm

    # Bug 2A: Exception reporting & redispatch recovery are completely excluded from happy_path
    hp = mm["happy_path"]
    diag = hp["mermaid"]
    assert "HP_OP_DispatchService_report_exception" not in diag
    assert "HP_OP_DispatchService_approve_redispatch" not in diag
    cats = {it["category"]: it["actions"] for it in hp["omitted_branches"]}
    assert "上报异常隔离" in cats.get("作废与异常分支", [])
    assert "核准退单重派" in cats.get("退回与反审", [])

    # Bug 2B: Stateless child-item creator sits cleanly between create_doc and dispatch (NEVER after sign_off!)
    assert "HP_OP_DispatchDoc_sign_off --> HP_OP_DispatchService_add_doc_item" not in diag
    assert "HP_OP_DispatchService_add_doc_item --> HP_END" not in diag
    assert "HP_OP_DispatchService_create_doc --> HP_OP_DispatchService_add_doc_item" in diag
    assert "HP_OP_DispatchService_add_doc_item --> HP_OP_DispatchDoc_dispatch" in diag
    assert "HP_OP_DispatchDoc_sign_off --> HP_END" in diag


def test_entity_action_cross_entity_creates_transitions_and_business_boundary_label() -> None:
    """Ratchet for Swarm #192 M2 Bugs 4 & 5:
    1. Entity.@action(tx) calling tx.add(OtherEntity) and mutating parent via tx.require(Parent)
       must populate creates & transitions so business_process never orphans exception actions at BP_START
       and parent state_diagrams carry exact Chinese action labels on cross-entity edges.
    2. service_boundary uses plain Chinese business wording ('核心单据与台账') instead of jargon ('领域模型').
    """
    from openontology import Ref, Role, sop

    onto = Ontology("cross_entity_action_ratchet")

    @onto.entity
    class MainOrder(Entity):
        """履约主单"""

        order_id: str = field(primary_key=True, description="主单号")
        status: str = field(default="pending_audit", description="主单状态")
        __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
            "pending_audit": ("in_transit",),
            "in_transit": ("delivered", "exception_isolated"),
            "exception_isolated": ("pending_audit", "claimed_voided"),
            "delivered": (),
            "claimed_voided": (),
        }

        @action(roles=("Dispatcher",))
        def dispatch(self) -> None:
            """审核派单"""
            if self.status != "pending_audit":
                raise ValueError("仅待审核可派单")
            self.status = "in_transit"

        @action(roles=("Dispatcher",))
        def sign_off(self) -> None:
            """签收完工"""
            if self.status != "in_transit":
                raise ValueError("仅在途可签收")
            self.status = "delivered"

        @action(roles=("Dispatcher",))
        def report_exception(self, tx: TxContext, case_id: str) -> str:
            """上报异常隔离"""
            if self.status != "in_transit":
                raise ValueError("仅在途可报异常")
            self.status = "exception_isolated"
            tx.add(AnomalyCase(case_id=case_id, order_id=self.order_id, status="isolated"))
            return case_id

    @onto.entity
    class AnomalyCase(Entity):
        """异常隔离单"""

        case_id: str = field(primary_key=True, description="异常单号")
        order_id: Ref[MainOrder] = field(description="关联主单")
        status: str = field(default="isolated", description="异常状态")
        __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
            "isolated": ("redispatched", "claimed_voided"),
            "redispatched": (),
            "claimed_voided": (),
        }

        @action(roles=("Dispatcher",))
        def approve_redispatch(self, tx: TxContext) -> None:
            """核准退单重派"""
            if self.status != "isolated":
                raise ValueError("仅隔离中可重派")
            self.status = "redispatched"
            parent = tx.require(MainOrder, self.order_id)
            if parent.status != "exception_isolated":
                raise ValueError("主单未处于异常隔离")
            parent.status = "pending_audit"

        @action(roles=("HQDirector",))
        def settle_claim_and_void(self, tx: TxContext) -> None:
            """核定理赔作废"""
            if self.status != "isolated":
                raise ValueError("仅隔离中可理赔作废")
            self.status = "claimed_voided"
            parent = tx.require(MainOrder, self.order_id)
            parent.status = "claimed_voided"

    @onto.action(roles=("Dispatcher",))
    def create_order(tx: TxContext, order_id: str) -> str:
        """创建主单"""
        tx.add(MainOrder(order_id=order_id, status="pending_audit"))
        return order_id

    @onto.role
    class Dispatcher(Role):
        """调度员"""

        allowed_actions: ClassVar[tuple[str, ...]] = (
            "create_order",
            "MainOrder.dispatch",
            "MainOrder.sign_off",
            "MainOrder.report_exception",
            "AnomalyCase.approve_redispatch",
        )

        @sop(trigger="日常调度")
        def work(self) -> str:
            return "跟进履约主单"

    @onto.role
    class HQDirector(Role):
        """总部总监"""

        allowed_actions: ClassVar[tuple[str, ...]] = ("AnomalyCase.settle_claim_and_void",)

        @sop(trigger="异常终审")
        def work(self) -> str:
            return "审批理赔作废"

    mm = onto.to_mermaid()
    bp = mm["business_process"]
    assert "BP_OP_MainOrder_report_exception --> BP_OP_AnomalyCase_approve_redispatch" in bp
    assert "BP_OP_MainOrder_report_exception --> BP_OP_AnomalyCase_settle_claim_and_void" in bp
    assert "BP_OP_AnomalyCase_approve_redispatch --> BP_OP_MainOrder_dispatch" in bp
    assert "BP_START --> BP_OP_AnomalyCase_approve_redispatch" not in bp
    assert "BP_START --> BP_OP_AnomalyCase_settle_claim_and_void" not in bp

    sd_main = mm["state_diagrams"]["MainOrder"]
    assert "exception_isolated --> pending_audit : 核准退单重派" in sd_main
    assert "exception_isolated --> claimed_voided : 核定理赔作废" in sd_main

    hp_diag = mm["happy_path"]["mermaid"]
    assert "HP_OP_MainOrder_report_exception" not in hp_diag
    assert "HP_OP_AnomalyCase_approve_redispatch" not in hp_diag
    assert "HP_OP_AnomalyCase_settle_claim_and_void" not in hp_diag

    sb = mm["service_boundary"]
    assert "核心单据与台账" in sb
    assert "📦 领域模型" not in sb
