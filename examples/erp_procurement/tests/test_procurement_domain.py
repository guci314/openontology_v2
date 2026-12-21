"""Pure-PIM domain tests for erp_procurement (zero Docker/HTTP dependency)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from openontology import Actor, InvariantError
from openontology.runtime import OntologyRuntime
from openontology.mcp.builder_tools import check_pim_gates, inspect_ontology

from examples.erp_procurement.domain import procurement_domain as dom

DOMAIN_PATH = str(Path(dom.__file__).resolve())


def test_procurement_pim_gates_and_mermaid_projections() -> None:
    res = check_pim_gates(DOMAIN_PATH, check_subprocess_isolation=True)
    assert res["passed"] is True, res["violations"]
    ins = inspect_ontology(DOMAIN_PATH)
    assert "PurchaseOrder" in ins["entities"]
    assert "LegacyErpApi" in ins["service_interfaces"]
    assert "ApprovalMailboxOrgan" in ins["agent_interfaces"]
    assert "企业采购与库存协同" in ins["mermaid"]["service_boundary"]


def test_procurement_approval_threshold_and_invariants() -> None:
    rt = OntologyRuntime(dom.procurement, db_url="sqlite:///:memory:", auto_dispatch=False)
    erp_sdk = rt.osdk(Actor(actor_id="adapter:erp", role="LegacyErpApi"))
    buyer_sdk = rt.osdk(Actor(actor_id="human:buyer_lin", role="BuyerRole"))
    admin_sdk = rt.osdk(Actor(actor_id="human:admin_chen", role="ProcurementAdminRole"))
    organ_sdk = rt.osdk(Actor(actor_id="organ:director_wang", role="ApprovalMailboxOrgan"))

    erp_sdk.actions.invoke("upsert_supplier_from_erp", supplier_id="SUP-1", supplier_name="测试供应商", mobile="13800138000", bank_account="6222000011112222")
    erp_sdk.actions.invoke("upsert_warehouse_from_erp", warehouse_id="WH-1", warehouse_name="主仓库", is_default=True)
    erp_sdk.actions.invoke("upsert_sku_from_erp", sku_id="SKU-1", barcode="B100", product_name="A4打印纸", unit="箱", standard_purchase_price=Decimal("120.00"))

    # Masked fields hidden for BuyerRole
    sup_dict = buyer_sdk.objects(dom.Supplier).get("SUP-1").to_dict()
    assert sup_dict["mobile"] == "***"
    assert sup_dict["bank_account"] == "***"

    # Small PO (<= 5000) auto-approves
    small = buyer_sdk.services.invoke(
        dom.ProcurementService,
        "create_purchase_order",
        supplier_id="SUP-1",
        warehouse_id="WH-1",
        lines=[{"sku_id": "SKU-1", "qty": "10", "unit_price": "120.00"}],
        remark="日常补货",
    ).return_value
    assert small["total_amount"] == "1200.00"
    buyer_sdk.objects(dom.PurchaseOrder).call(small["po_id"], "submit")
    assert buyer_sdk.objects(dom.PurchaseOrder).get(small["po_id"]).status == "approved"

    # Large PO (> 5000) routes to ApprovalMailboxOrgan WorkItem
    large = buyer_sdk.services.invoke(
        dom.ProcurementService,
        "create_purchase_order",
        supplier_id="SUP-1",
        warehouse_id="WH-1",
        lines=[{"sku_id": "SKU-1", "qty": "50", "unit_price": "120.00"}],
        remark="季度大额囤货",
    ).return_value
    assert large["total_amount"] == "6000.00"
    task_id = buyer_sdk.objects(dom.PurchaseOrder).call(large["po_id"], "submit").return_value
    assert buyer_sdk.objects(dom.PurchaseOrder).get(large["po_id"]).status == "pending_approval"

    # Director approves in Mailbox with structured receipt -> admin applies receipt
    organ_sdk.work_items.start(task_id)
    organ_sdk.work_items.complete(
        task_id,
        resolution="同意采购",
        result_payload={"approved": True, "comment": "季度备货合理，同意下单"},
    )
    applied = admin_sdk.services.invoke(dom.ProcurementService, "apply_approval_receipt", task_id=task_id).return_value
    assert applied["status"] == "approved"

    # Suspended supplier cannot create PO
    admin_sdk.objects(dom.Supplier).call("SUP-1", "suspend")
    with pytest.raises(InvariantError) as exc_sup:
        buyer_sdk.services.invoke(
            dom.ProcurementService,
            "create_purchase_order",
            supplier_id="SUP-1",
            warehouse_id="WH-1",
            lines=[{"sku_id": "SKU-1", "qty": "1", "unit_price": "120.00"}],
        )
    assert exc_sup.value.code == "SUPPLIER_SUSPENDED"
    rt.close()
