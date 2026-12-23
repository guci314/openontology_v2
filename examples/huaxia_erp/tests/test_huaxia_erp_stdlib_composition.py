"""Verification of the Stdlib-Composed Huaxia ERP Reference Blueprint (Zero Boilerplate Reuse)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from openontology import Actor, InvariantError
from openontology.distill.compiler import evaluate_pim_gates
from openontology.runtime import OntologyRuntime
from openontology_stdlib.l1 import (
    O2CSalesLineInput,
    P2PPurchaseLineInput,
    SiteStockBalance,
)
from openontology_stdlib.l2 import CnElectronicArchiveRecord, CnVatInvoiceProfile
from examples.huaxia_erp.domain.huaxia_erp_stdlib_domain import huaxia_erp_stdlib

DOMAIN_FILE = Path(__file__).resolve().parent.parent / "domain" / "huaxia_erp_stdlib_domain.py"


def test_huaxia_erp_stdlib_passes_strict_gates_and_enforces_enterprise_quota_overlay() -> None:
    """~100-line enterprise extension over 5 stdlib packs passes strict Gate 1 + full ERP lifecycle."""
    snap = evaluate_pim_gates(DOMAIN_FILE, strict_warnings=True, run_falsifier=True)
    assert snap.passed is True, f"Strict gates failed: viols={snap.pim_violations}, warns={snap.pim_warnings}"
    assert snap.eav_violations == []
    assert snap.adversarial_escapes == 0

    mm = huaxia_erp_stdlib.to_mermaid()
    assert mm["module_overview"]
    assert mm["value_stream_overview"]
    assert {"master_catalog", "inventory", "o2c", "p2p", "cn_vat", "cn_e_archive", "huaxia_policy"} <= set(
        huaxia_erp_stdlib.modules.keys()
    )

    rt = OntologyRuntime(huaxia_erp_stdlib, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        adm = Actor(actor_id="u:admin", role="admin")
        ctrl = Actor(actor_id="u:ctrl", role="HuaxiaFinanceController")
        proc = Actor(actor_id="u:proc", role="ProcurementOperator")
        wh = Actor(actor_id="u:wh", role="WarehouseOperator")
        sales = Actor(actor_id="u:sales", role="SalesOperator")
        ar = Actor(actor_id="u:ar", role="ReceivablesAccountant")

        # Seed master data + Huaxia enterprise quota cap (¥20,000)
        rt.execute(adm, "CatalogAdminService.register_party", party_id="SUP-HX", name="华东优选供应商", party_role="supplier")
        rt.execute(adm, "CatalogAdminService.register_party", party_id="CUS-HX", name="华南核心渠道商", party_role="customer")
        rt.execute(adm, "CatalogAdminService.register_item", sku_code="SKU-HX-01", name="工业物联网网关", unit="台", cost_price=Decimal("400.00"), min_sale_price=Decimal("520.00"), list_price=Decimal("600.00"))
        rt.execute(adm, "CatalogAdminService.register_site", site_id="HX-WH1", name="华夏主仓")
        rt.execute(adm, "CatalogAdminService.open_cash_account", account_id="HX-BANK", name="华夏基本户", opening_balance=Decimal("50000.00"))
        rt.execute(ctrl, "HuaxiaPolicyService.set_purchase_quota", policy_id="QUOTA-2026", max_single_po_amount=Decimal("20000.00"), remark="2026财务红线")

        # Enterprise quota invariant MUST block an oversized ¥24,000 PO on submit!
        rt.execute(proc, "P2PProcurementService.create_purchase_order", po_id="PO-OVER", supplier_id="SUP-HX", site_id="HX-WH1", lines=[P2PPurchaseLineInput(sku_code="SKU-HX-01", qty=Decimal("60"), unit_price=Decimal("400.00"))])
        with pytest.raises(InvariantError) as exc:
            rt.execute(proc, "P2PPurchaseOrder.submit", po_id="PO-OVER")
        assert exc.value.code == "HUAXIA_PO_EXCEEDS_QUOTA"

        # Normal ¥4,000 PO succeeds -> receive -> inbound stock -> O2C sale -> CN VAT + e-Archive -> settle!
        rt.execute(proc, "P2PProcurementService.create_purchase_order", po_id="PO-OK", supplier_id="SUP-HX", site_id="HX-WH1", lines=[P2PPurchaseLineInput(sku_code="SKU-HX-01", qty=Decimal("10"), unit_price=Decimal("400.00"))])
        rt.execute(proc, "P2PPurchaseOrder.submit", po_id="PO-OK")
        rt.execute(proc, "P2PProcurementService.create_goods_receipt", gr_id="GR-OK", po_id="PO-OK", accepted_qty=Decimal("10"))
        rt.execute(proc, "P2PGoodsReceipt.accept", gr_id="GR-OK")
        rt.execute(wh, "InventoryControlService.create_movement", move_id="MV-IN", move_type="inbound", sku_code="SKU-HX-01", qty=Decimal("10"), target_site_id="HX-WH1", ref_doc_no="GR-OK")
        rt.execute(wh, "StockMovementDoc.post", move_id="MV-IN")
        assert rt.osdk(wh).objects(SiteStockBalance).get("HX-WH1::SKU-HX-01").on_hand_qty == Decimal("10")

        rt.execute(sales, "O2CSalesService.create_sales_order", order_id="SO-OK", customer_id="CUS-HX", site_id="HX-WH1", lines=[O2CSalesLineInput(sku_code="SKU-HX-01", qty=Decimal("5"), unit_price=Decimal("565.00"))])
        rt.execute(sales, "O2CSalesOrder.submit", order_id="SO-OK")
        rt.execute(sales, "O2CSalesOrder.mark_fulfilled", order_id="SO-OK")
        rt.execute(ar, "O2CSalesService.create_invoice", invoice_id="INV-OK", order_id="SO-OK")
        rt.execute(ar, "CnVatComplianceService.attach_cn_vat_profile", profile_id="VAT-OK", invoice_id="INV-OK", buyer_tax_no="91440300MA5D99991K", tax_rate=Decimal("0.13"))
        rt.execute(ar, "CnElectronicArchiveService.register_e_archive", archive_id="ARC-OK", invoice_id="INV-OK", archive_no="DZDA-HX-001", retention_years=30)
        rt.execute(ar, "O2CReceivableInvoice.issue", invoice_id="INV-OK")
        assert rt.osdk(ar).objects(CnVatInvoiceProfile).get("VAT-OK").tax_amount == Decimal("325.00")
        assert rt.osdk(ar).objects(CnElectronicArchiveRecord).get("ARC-OK").retention_years == 30
    finally:
        rt.close()
