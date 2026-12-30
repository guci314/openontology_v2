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
