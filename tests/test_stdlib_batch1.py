"""OpenOntology Standard Library (``openontology_stdlib``) Batch-1 Verification Suite.

Proves the Civil-Law / STL standard-library architecture end-to-end:
1. Pure PIM Purity (zero SQLAlchemy / zero Runtime on import) + ``check_pim_gates`` +
   deterministic Mermaid ``happy_path`` & complete flow projections on all 6 packs.
2. One-Line Diamond Composition (``compose_ontology("acme_trading", (...))``): combines
   ``order_to_cash`` + ``procure_to_pay`` + ``inventory_ledger`` + ``cn_vat_invoicing`` +
   ``cn_e_archive`` with ZERO name conflicts and executes a full governed ERP + VAT +
   e-Archive lifecycle inside ``OntologyRuntime``.
3. Cooperative Cross-Enterprise Federation using unmodified ``openontology_stdlib`` packs:
   Buyer (``procure_to_pay`` + ``inventory_ledger``) x Seller (``order_to_cash`` +
   ``inventory_ledger`` + ``cn_vat_invoicing`` + ``cn_e_archive``) x Carrier
   (``inventory_ledger``) communicating strictly via standard ``PROTO_EXCHANGE_V1`` &
   ``PROTO_CUSTODY_V1`` with zero L0 conservation drift.
4. Registry certification promotion gate (``promote_with_certificate``) and
   ``stdlib_prompt_catalog()`` reuse export.
"""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from openontology import Actor, InvariantError
from openontology.federation import (
    PROTO_ATTESTATION_V1,
    PROTO_CLEARING_V1,
    PROTO_CUSTODY_V1,
    PROTO_EXCHANGE_V1,
    PROTO_FISCAL_V1,
    PROTO_LABOR_V1,
    BilateralCommitmentView,
    CashPosition,
    CustodyRecord,
    FederationGradientEvaluator,
    FederationNode,
    FederationTrustPolicy,
    InProcessFederationBus,
    NodePhysicsSnapshot,
    collect_physics_snapshots,
    verify_protocol_conformance,
)
from openontology.mcp.builder_tools import check_pim_gates
from openontology.primitives import Money
from openontology.runtime import OntologyRuntime
from openontology_stdlib import (
    capital_equity,
    clearing_bank,
    cn_e_archive,
    cn_vat_invoicing,
    compose_ontology,
    default_stdlib_registry,
    household_economy,
    inventory_ledger,
    order_to_cash,
    party_catalog,
    procure_to_pay,
    production_bom,
    public_treasury,
    regulatory_audit,
    stdlib_prompt_catalog,
    workforce_payroll,
)
from openontology_stdlib.l1 import (
    BusinessParty,
    CashAccount,
    CatalogItem,
    CustodyHandoffOrder,
    O2CCashReceipt,
    O2CReceivableInvoice,
    O2CSalesLineInput,
    O2CSalesOrder,
    P2PGoodsReceipt,
    P2PPaymentVoucher,
    P2PPurchaseLineInput,
    P2PPurchaseOrder,
    SiteStockBalance,
    StockMovementDoc,
    StorageSite,
)
from openontology_stdlib.l2 import CnElectronicArchiveRecord, CnVatInvoiceProfile

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_stdlib_pure_pim_isolation_gates_and_mermaid_dual_views() -> None:
    """Importing openontology_stdlib MUST load ZERO sqlalchemy/runtime, and all 6 packs pass PIM gates."""
    proc = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            (
                "import sys, openontology_stdlib; "
                "assert 'sqlalchemy' not in sys.modules, 'sqlalchemy leaked into stdlib'; "
                "assert 'openontology.runtime' not in sys.modules, 'runtime leaked into stdlib'; "
                "print('STDLIB_PIM_CLEAN')"
            ),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    assert "STDLIB_PIM_CLEAN" in proc.stdout

    reg = default_stdlib_registry()
    entries = reg.list_packs()
    assert len(entries) == 22
    assert {e.pack_id for e in entries} == {
        "party_catalog",
        "inventory_ledger",
        "order_to_cash",
        "procure_to_pay",
        "clearing_bank",
        "credit_banking",
        "equity_exchange",
        "capital_formation",
        "production_bom",
        "workforce_payroll",
        "household_economy",
        "natural_person",
        "public_treasury",
        "public_goods_fiscal",
        "capital_equity",
        "regulatory_audit",
        "service_dispatch",
        "general_ledger",
        "org_authority",
        "crm_pipeline",
        "cn_vat_invoicing",
        "cn_e_archive",
    }

    for entry in entries:
        gate_res = check_pim_gates(entry.module_path)
        assert gate_res["passed"] is True, f"{entry.pack_id} failed PIM gates: {gate_res}"
        assert not gate_res.get("violations"), f"{entry.pack_id} violations: {gate_res.get('violations')}"
        assert not gate_res.get("warnings"), f"{entry.pack_id} warnings: {gate_res.get('warnings')}"

        mm = entry.ontology.to_mermaid()
        assert mm["service_boundary"]
        assert mm["domain_model"]
        assert "happy_path" in mm
        assert mm["business_process"]

    # Standard horizontal protocol conformance across all L1 MVCS packs!
    assert verify_protocol_conformance(order_to_cash, PROTO_EXCHANGE_V1, role="provider").ok
    assert verify_protocol_conformance(inventory_ledger, PROTO_CUSTODY_V1, role="provider").ok
    assert verify_protocol_conformance(clearing_bank, PROTO_CLEARING_V1, role="provider").ok
    assert verify_protocol_conformance(household_economy, PROTO_LABOR_V1, role="provider").ok
    assert verify_protocol_conformance(public_treasury, PROTO_FISCAL_V1, role="provider").ok
    assert verify_protocol_conformance(regulatory_audit, PROTO_ATTESTATION_V1, role="provider").ok
    assert verify_protocol_conformance(regulatory_audit, PROTO_CLEARING_V1, role="consumer").ok
    assert verify_protocol_conformance(regulatory_audit, PROTO_FISCAL_V1, role="consumer").ok
    assert verify_protocol_conformance(procure_to_pay, PROTO_EXCHANGE_V1, role="consumer").ok
    assert verify_protocol_conformance(procure_to_pay, PROTO_CLEARING_V1, role="consumer").ok
    assert verify_protocol_conformance(order_to_cash, PROTO_CLEARING_V1, role="consumer").ok
    assert verify_protocol_conformance(workforce_payroll, PROTO_LABOR_V1, role="consumer").ok
    assert verify_protocol_conformance(workforce_payroll, PROTO_CLEARING_V1, role="consumer").ok
    assert verify_protocol_conformance(cn_vat_invoicing, PROTO_FISCAL_V1, role="consumer").ok
    assert verify_protocol_conformance(capital_equity, PROTO_CLEARING_V1, role="consumer").ok
    assert verify_protocol_conformance(capital_equity, PROTO_FISCAL_V1, role="consumer").ok


def test_one_line_diamond_composition_full_enterprise_erp_with_cn_vat_and_e_archive() -> None:
    """One-line STL composition: O2C + P2P + Inventory + CN VAT + CN e-Archive run cleanly with zero conflict."""
    acme = compose_ontology(
        "acme_trading_erp",
        ("order_to_cash", "procure_to_pay", "inventory_ledger", "cn_vat_invoicing", "cn_e_archive"),
    )
    # All 6 modules and all 3 core value-stream flows cleanly inherited via diamond extends!
    assert {"master_catalog", "inventory", "o2c", "p2p", "cn_vat", "cn_e_archive"} <= set(acme.modules.keys())
    assert {"inventory_flow", "o2c_flow", "p2p_flow"} <= set(acme.flows.keys())

    mm = acme.to_mermaid()
    assert mm["module_overview"]
    assert mm["value_stream_overview"]
    for flow_k in ("inventory_flow", "o2c_flow", "p2p_flow"):
        assert flow_k in mm["process_flows"]
        assert mm["process_flows"][flow_k]["happy_path"]["mermaid"]

    rt = OntologyRuntime(acme, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        steward = Actor(actor_id="u:steward", role="CatalogSteward", rls_tags={"org": "HQ"})
        wh_op = Actor(actor_id="u:wh", role="WarehouseOperator", rls_tags={"org": "HQ"})
        proc_op = Actor(actor_id="u:proc", role="ProcurementOperator", rls_tags={"org": "HQ"})
        ap_acc = Actor(actor_id="u:ap", role="PayablesAccountant", rls_tags={"org": "HQ"})
        sales_op = Actor(actor_id="u:sales", role="SalesOperator", rls_tags={"org": "HQ"})
        ar_acc = Actor(actor_id="u:ar", role="ReceivablesAccountant", rls_tags={"org": "HQ"})

        # 1. Master data setup (party_catalog)
        rt.execute(steward, "CatalogAdminService.register_party", party_id="SUP-01", name="华东芯片厂", party_role="supplier")
        rt.execute(steward, "CatalogAdminService.register_party", party_id="CUS-01", name="星河终端客户", party_role="customer")
        rt.execute(
            steward,
            "CatalogAdminService.register_item",
            sku_code="SKU-A1",
            name="工业控制板",
            unit="块",
            cost_price=Decimal("80.00"),
            min_sale_price=Decimal("100.00"),
            list_price=Decimal("120.00"),
        )
        rt.execute(steward, "CatalogAdminService.register_site", site_id="WH-MAIN", name="主成品仓", org="HQ")
        rt.execute(steward, "CatalogAdminService.register_site", site_id="WH-SOUTH", name="华南分仓", org="HQ")
        rt.execute(steward, "CatalogAdminService.open_cash_account", account_id="BANK-CNY", name="工行基本户", opening_balance=Decimal("5000.00"))

        # 2. P2P purchase + receive + pay (procure_to_pay)
        rt.execute(
            proc_op,
            "P2PProcurementService.create_purchase_order",
            po_id="PO-001",
            supplier_id="SUP-01",
            site_id="WH-MAIN",
            lines=[P2PPurchaseLineInput(sku_code="SKU-A1", qty=Decimal("20"), unit_price=Decimal("80.00"))],
        )
        rt.execute(proc_op, "P2PPurchaseOrder.submit", po_id="PO-001")
        rt.execute(proc_op, "P2PProcurementService.create_goods_receipt", gr_id="GR-001", po_id="PO-001", accepted_qty=Decimal("20"))
        rt.execute(proc_op, "P2PGoodsReceipt.accept", gr_id="GR-001")
        rt.execute(ap_acc, "P2PProcurementService.create_payment_voucher", voucher_id="PAY-001", po_id="PO-001", account_id="BANK-CNY", amount=Decimal("1600.00"))
        rt.execute(ap_acc, "P2PPaymentVoucher.pay", voucher_id="PAY-001")
        rt.execute(proc_op, "P2PPurchaseOrder.close", po_id="PO-001")

        # 3. Inventory inbound + inter-warehouse transfer + conservation guard (inventory_ledger)
        rt.execute(wh_op, "InventoryControlService.create_movement", move_id="MV-IN-1", move_type="inbound", sku_code="SKU-A1", qty=Decimal("20"), target_site_id="WH-MAIN", ref_doc_no="GR-001")
        rt.execute(wh_op, "StockMovementDoc.post", move_id="MV-IN-1")
        rt.execute(wh_op, "InventoryControlService.create_movement", move_id="MV-TR-1", move_type="transfer", sku_code="SKU-A1", qty=Decimal("8"), source_site_id="WH-MAIN", target_site_id="WH-SOUTH")
        rt.execute(wh_op, "StockMovementDoc.post", move_id="MV-TR-1")
        assert rt.osdk(wh_op).objects(SiteStockBalance).get("WH-MAIN::SKU-A1").on_hand_qty == Decimal("12")
        assert rt.osdk(wh_op).objects(SiteStockBalance).get("WH-SOUTH::SKU-A1").on_hand_qty == Decimal("8")

        # 4. O2C sales order (below floor price triggers special approval -> approve -> fulfill)
        rt.execute(
            sales_op,
            "O2CSalesService.create_sales_order",
            order_id="SO-001",
            customer_id="CUS-01",
            site_id="WH-MAIN",
            lines=[O2CSalesLineInput(sku_code="SKU-A1", qty=Decimal("10"), unit_price=Decimal("95.00"))],
        )
        rt.execute(sales_op, "O2CSalesOrder.submit", order_id="SO-001")
        assert rt.osdk(sales_op).objects(O2CSalesOrder).get("SO-001").status == "pending_approval"
        rt.execute(sales_op, "O2CSalesOrder.approve_special_price", order_id="SO-001", approved=True, comment="大客户首单特批")
        rt.execute(sales_op, "O2CSalesOrder.mark_fulfilled", order_id="SO-001")

        # 5. L2 China VAT + L2 China e-Archive overlays BOTH enforce hard invariants on O2CReceivableInvoice.issue!
        rt.execute(ar_acc, "O2CSalesService.create_invoice", invoice_id="INV-001", order_id="SO-001")
        with pytest.raises(InvariantError) as exc1:
            rt.execute(ar_acc, "O2CReceivableInvoice.issue", invoice_id="INV-001")
        assert exc1.value.code in ("CN_VAT_PROFILE_REQUIRED", "CN_ARCHIVE_RECORD_REQUIRED")

        # Attach VAT profile only -> e-Archive overlay STILL blocks issuing!
        rt.execute(
            ar_acc,
            "CnVatComplianceService.attach_cn_vat_profile",
            profile_id="VAT-001",
            invoice_id="INV-001",
            buyer_tax_no="91310000MA1K88889X",
            tax_rate=Decimal("0.13"),
        )
        with pytest.raises(InvariantError) as exc2:
            rt.execute(ar_acc, "O2CReceivableInvoice.issue", invoice_id="INV-001")
        assert exc2.value.code == "CN_ARCHIVE_RECORD_REQUIRED"

        # Attach e-Archive record -> BOTH overlays satisfied -> issue succeeds cleanly!
        rt.execute(
            ar_acc,
            "CnElectronicArchiveService.register_e_archive",
            archive_id="ARC-001",
            invoice_id="INV-001",
            archive_no="DZDA-2026-0001",
            voucher_digest="sha256:abcd1234",
            retention_years=30,
        )
        rt.execute(ar_acc, "O2CReceivableInvoice.issue", invoice_id="INV-001")

        # 6. Customer receipt settles invoice & updates CashAccount (5000 - 1600 + 950 = 4350)
        rt.execute(ar_acc, "O2CSalesService.create_receipt", receipt_id="RCP-001", invoice_id="INV-001", account_id="BANK-CNY", amount=Decimal("950.00"))
        rt.execute(ar_acc, "O2CCashReceipt.post", receipt_id="RCP-001")
        rt.execute(sales_op, "O2CSalesOrder.close", order_id="SO-001")

        assert rt.osdk(ar_acc).objects(O2CReceivableInvoice).get("INV-001").status == "settled"
        assert rt.osdk(ar_acc).objects(CnVatInvoiceProfile).get("VAT-001").tax_amount == Decimal("109.29")
        assert rt.osdk(ar_acc).objects(CnElectronicArchiveRecord).get("ARC-001").retention_years == 30
        assert rt.osdk(steward).objects(CashAccount).get("BANK-CNY").balance == Decimal("4350.00")
    finally:
        rt.close()


def test_cooperative_cross_enterprise_federation_using_unmodified_stdlib_packs() -> None:
    """Three autonomous cooperative enterprises built directly from openontology_stdlib packs:
    * buyer_org   = compose(procure_to_pay, inventory_ledger)
    * seller_org  = compose(order_to_cash, inventory_ledger, cn_vat_invoicing, cn_e_archive)
    * carrier_org = inventory_ledger
    Interconnected over InProcessFederationBus via standard proto-exchange + proto-custody."""
    buyer_onto = compose_ontology("coop_buyer", ("procure_to_pay", "inventory_ledger"))
    seller_onto = compose_ontology("coop_seller", ("order_to_cash", "inventory_ledger", "cn_vat_invoicing", "cn_e_archive"))
    carrier_onto = inventory_ledger

    bus = InProcessFederationBus(start_time=datetime(2026, 6, 1, 9, 0, tzinfo=timezone.utc))
    rt_buyer = OntologyRuntime(buyer_onto, db_url="sqlite:///:memory:", auto_dispatch=False)
    rt_seller = OntologyRuntime(seller_onto, db_url="sqlite:///:memory:", auto_dispatch=False)
    rt_carrier = OntologyRuntime(carrier_onto, db_url="sqlite:///:memory:", auto_dispatch=False)

    secrets = {"buyer_org": "sec_coop_b", "seller_org": "sec_coop_s", "carrier_org": "sec_coop_c"}

    def _obs_buyer(node: FederationNode) -> NodePhysicsSnapshot:
        sdk = node.runtime.osdk(Actor(actor_id="obs", role="admin"))
        accts = sdk.objects(CashAccount).all()
        stocks = sdk.objects(SiteStockBalance).all()
        pos = sdk.objects(P2PPurchaseOrder).all()
        st_map = {"draft": "OPEN", "pending_approval": "OPEN", "approved": "OPEN", "received": "OPEN", "closed": "SETTLED", "cancelled": "CANCELLED"}
        return NodePhysicsSnapshot(
            org_id="buyer_org",
            cash_positions=tuple(CashPosition(org_id="buyer_org", currency=a.currency, balance=a.balance) for a in accts),
            custody_records=tuple(CustodyRecord(asset_ref=s.sku_code, custodian_org="buyer_org", quantity=s.on_hand_qty, unit="件") for s in stocks),
            commitments=tuple(
                BilateralCommitmentView(
                    commitment_id=p.po_id,
                    observer_org="buyer_org",
                    issuer_org="buyer_org",
                    counterparty_org="seller_org",
                    amount=Money(amount=p.total_amount, currency=p.currency),
                    state=st_map.get(p.status, "OPEN"),  # type: ignore[arg-type]
                )
                for p in pos
            ),
        )

    def _obs_seller(node: FederationNode) -> NodePhysicsSnapshot:
        sdk = node.runtime.osdk(Actor(actor_id="obs", role="admin"))
        accts = sdk.objects(CashAccount).all()
        stocks = sdk.objects(SiteStockBalance).all()
        sos = sdk.objects(O2CSalesOrder).all()
        st_map = {"draft": "OPEN", "pending_approval": "OPEN", "confirmed": "OPEN", "fulfilled": "OPEN", "closed": "SETTLED", "cancelled": "CANCELLED"}
        return NodePhysicsSnapshot(
            org_id="seller_org",
            cash_positions=tuple(CashPosition(org_id="seller_org", currency=a.currency, balance=a.balance) for a in accts),
            custody_records=tuple(CustodyRecord(asset_ref=s.sku_code, custodian_org="seller_org", quantity=s.on_hand_qty, unit="件") for s in stocks),
            commitments=tuple(
                BilateralCommitmentView(
                    commitment_id=o.order_id,
                    observer_org="seller_org",
                    issuer_org="buyer_org",
                    counterparty_org="seller_org",
                    amount=Money(amount=o.total_amount, currency=o.currency),
                    state=st_map.get(o.status, "OPEN"),  # type: ignore[arg-type]
                )
                for o in sos
            ),
        )

    def _obs_carrier(node: FederationNode) -> NodePhysicsSnapshot:
        sdk = node.runtime.osdk(Actor(actor_id="obs", role="admin"))
        hos = sdk.objects(CustodyHandoffOrder).all()
        return NodePhysicsSnapshot(
            org_id="carrier_org",
            custody_records=tuple(
                CustodyRecord(
                    asset_ref=h.asset_ref,
                    custodian_org="carrier_org",
                    quantity=h.dispatched_qty if h.status == "in_transit" else Decimal("0"),
                    unit="件",
                )
                for h in hos
            ),
        )

    bus.register_node(
        "buyer_org",
        rt_buyer,
        trust_policy=FederationTrustPolicy(
            org_actor_map={o: Actor(actor_id=f"fed:{o}", role="FederationPartner", rls_tags={"org": "HQ"}) for o in ("seller_org", "carrier_org")},
            shared_secrets=secrets,
            require_signature=True,
        ),
        physics_observer=_obs_buyer,
    )
    bus.register_node(
        "seller_org",
        rt_seller,
        trust_policy=FederationTrustPolicy(
            org_actor_map={o: Actor(actor_id=f"fed:{o}", role="FederationPartner", rls_tags={"org": "HQ"}) for o in ("buyer_org", "carrier_org")},
            shared_secrets=secrets,
            require_signature=True,
        ),
        protocols=(PROTO_EXCHANGE_V1,),
        physics_observer=_obs_seller,
    )
    bus.register_node(
        "carrier_org",
        rt_carrier,
        trust_policy=FederationTrustPolicy(
            org_actor_map={o: Actor(actor_id=f"fed:{o}", role="FederationPartner", rls_tags={"org": "HQ"}) for o in ("buyer_org", "seller_org")},
            shared_secrets=secrets,
            require_signature=True,
        ),
        protocols=(PROTO_CUSTODY_V1,),
        physics_observer=_obs_carrier,
    )

    try:
        b_admin = Actor(actor_id="adm:b", role="admin", rls_tags={"org": "HQ"})
        s_admin = Actor(actor_id="adm:s", role="admin", rls_tags={"org": "HQ"})

        # Seed cooperative Buyer & Seller master data + opening balances & stock
        rt_buyer.execute(b_admin, "CatalogAdminService.register_party", party_id="seller_org", name="标准卖方企业", party_role="supplier")
        rt_buyer.execute(b_admin, "CatalogAdminService.register_item", sku_code="SKU-STD-1", name="标准伺服电机", unit="件", cost_price=Decimal("200.00"), list_price=Decimal("250.00"))
        rt_buyer.execute(b_admin, "CatalogAdminService.register_site", site_id="B-WH", name="买方收货仓", org="HQ")
        rt_buyer.execute(b_admin, "CatalogAdminService.open_cash_account", account_id="B-BANK", name="买方户", opening_balance=Decimal("10000.00"))

        rt_seller.execute(s_admin, "CatalogAdminService.register_party", party_id="buyer_org", name="标准买方企业", party_role="customer")
        rt_seller.execute(s_admin, "CatalogAdminService.register_item", sku_code="SKU-STD-1", name="标准伺服电机", unit="件", cost_price=Decimal("180.00"), min_sale_price=Decimal("220.00"), list_price=Decimal("250.00"))
        rt_seller.execute(s_admin, "CatalogAdminService.register_site", site_id="S-WH", name="卖方成品仓", org="HQ")
        rt_seller.execute(s_admin, "CatalogAdminService.open_cash_account", account_id="S-BANK", name="卖方户", opening_balance=Decimal("2000.00"))
        rt_seller.execute(s_admin, "InventoryControlService.create_movement", move_id="S-OPEN-1", move_type="inbound", sku_code="SKU-STD-1", qty=Decimal("20"), target_site_id="S-WH")
        rt_seller.execute(s_admin, "StockMovementDoc.post", move_id="S-OPEN-1")

        init_snaps = collect_physics_snapshots(bus)

        # 1. Cooperative quote & award via standard proto-exchange (Buyer P2P -> Seller O2C)
        quote = bus.invoke_service(
            "buyer_org",
            "seller_org",
            "StdO2CExchangeService",
            "submit_quote",
            payload={"rfq_ref": "RFQ-COOP-1", "buyer_org": "buyer_org", "asset_ref": "SKU-STD-1", "qty": Decimal("10"), "unit_price": Decimal("240.00")},
        ).result
        assert Decimal(str(quote["total_amount"])) == Decimal("2400.00")

        award = bus.invoke_service(
            "buyer_org",
            "seller_org",
            "StdO2CExchangeService",
            "award_commitment",
            payload={
                "commitment_ref": "COOP-ORD-01",
                "rfq_ref": "RFQ-COOP-1",
                "buyer_org": "buyer_org",
                "asset_ref": "SKU-STD-1",
                "qty": Decimal("10"),
                "awarded_amount": Decimal("2400.00"),
            },
        ).result
        assert award["status"] == "confirmed"

        # Buyer records local P2P PO symmetrically
        rt_buyer.execute(
            b_admin,
            "P2PProcurementService.create_purchase_order",
            po_id="COOP-ORD-01",
            supplier_id="seller_org",
            site_id="B-WH",
            lines=[P2PPurchaseLineInput(sku_code="SKU-STD-1", qty=Decimal("10"), unit_price=Decimal("240.00"))],
        )
        rt_buyer.execute(b_admin, "P2PPurchaseOrder.submit", po_id="COOP-ORD-01")

        # 2. Seller ships stock out & hands custody to Carrier via standard proto-custody
        rt_seller.execute(s_admin, "InventoryControlService.create_movement", move_id="S-OUT-1", move_type="outbound", sku_code="SKU-STD-1", qty=Decimal("10"), source_site_id="S-WH", ref_doc_no="COOP-ORD-01")
        rt_seller.execute(s_admin, "StockMovementDoc.post", move_id="S-OUT-1")
        bus.invoke_service(
            "seller_org",
            "carrier_org",
            "StdCustodyService",
            "accept_custody",
            payload={
                "handoff_ref": "HO-COOP-01",
                "commitment_ref": "COOP-ORD-01",
                "from_org": "seller_org",
                "to_org": "buyer_org",
                "asset_ref": "SKU-STD-1",
                "qty": Decimal("10"),
            },
        )
        bus.invoke_service(
            "seller_org",
            "carrier_org",
            "StdCustodyService",
            "complete_handoff",
            payload={"handoff_ref": "HO-COOP-01", "damaged_qty": Decimal("0")},
        )
        # Signed fulfillment webhook updates Seller's O2C order to fulfilled
        bus.deliver_webhook(
            "carrier_org",
            "seller_org",
            "StdO2CExchangeService",
            "on_fulfillment_notice",
            payload={"commitment_ref": "COOP-ORD-01", "handoff_ref": "HO-COOP-01", "delivered_qty": Decimal("10")},
        )

        # Buyer inspects & posts inbound inventory
        rt_buyer.execute(b_admin, "P2PProcurementService.create_goods_receipt", gr_id="GR-COOP-01", po_id="COOP-ORD-01", accepted_qty=Decimal("10"))
        rt_buyer.execute(b_admin, "P2PGoodsReceipt.accept", gr_id="GR-COOP-01")
        rt_buyer.execute(b_admin, "InventoryControlService.create_movement", move_id="B-IN-1", move_type="inbound", sku_code="SKU-STD-1", qty=Decimal("10"), target_site_id="B-WH", ref_doc_no="GR-COOP-01")
        rt_buyer.execute(b_admin, "StockMovementDoc.post", move_id="B-IN-1")

        # 3. Seller issues CN-VAT + CN-eArchive compliant invoice, Buyer pays, Seller books cash receipt -> both close!
        rt_seller.execute(s_admin, "O2CSalesService.create_invoice", invoice_id="INV-COOP-01", order_id="COOP-ORD-01")
        rt_seller.execute(s_admin, "CnVatComplianceService.attach_cn_vat_profile", profile_id="VAT-COOP-01", invoice_id="INV-COOP-01", buyer_tax_no="91110000MA0099998A")
        rt_seller.execute(s_admin, "CnElectronicArchiveService.register_e_archive", archive_id="ARC-COOP-01", invoice_id="INV-COOP-01", archive_no="DZDA-COOP-01", retention_years=30)
        rt_seller.execute(s_admin, "O2CReceivableInvoice.issue", invoice_id="INV-COOP-01")

        rt_buyer.execute(b_admin, "P2PProcurementService.create_payment_voucher", voucher_id="PAY-COOP-01", po_id="COOP-ORD-01", account_id="B-BANK", amount=Decimal("2400.00"))
        rt_buyer.execute(b_admin, "P2PPaymentVoucher.pay", voucher_id="PAY-COOP-01")
        rt_buyer.execute(b_admin, "P2PPurchaseOrder.close", po_id="COOP-ORD-01")

        rt_seller.execute(s_admin, "O2CSalesService.create_receipt", receipt_id="RCP-COOP-01", invoice_id="INV-COOP-01", account_id="S-BANK", amount=Decimal("2400.00"))
        rt_seller.execute(s_admin, "O2CCashReceipt.post", receipt_id="RCP-COOP-01")
        rt_seller.execute(s_admin, "O2CSalesOrder.close", order_id="COOP-ORD-01")

        # 4. Verify all 3 universal L0 Physics Laws hold to 0.00 across all 3 stdlib-powered enterprises!
        report = FederationGradientEvaluator(bus).evaluate(
            initial_snapshots=init_snaps,
            liveness_attempted=1,
            liveness_completed=1,
            require_epoch_closure=True,
        )
        assert report.verdict == "CORROBORATED", report.signals
        assert report.physics.ok
        assert report.losses.l_conservation == Decimal("0")
    finally:
        rt_buyer.close()
        rt_seller.close()
        rt_carrier.close()


def test_stdlib_registry_promotion_gate_and_prompt_catalog(tmp_path: Path) -> None:
    reg = default_stdlib_registry()
    assert reg.get("party_catalog").stability == "root"
    assert reg.get("order_to_cash").stability == "draft"

    # Failing certificate must be rejected by promotion gate
    bad_cert = tmp_path / "bad_cert.json"
    bad_cert.write_text(json.dumps({"passed": False, "verdict": "FAIL"}), encoding="utf-8")
    with pytest.raises(ValueError, match="did not pass certification"):
        reg.promote_with_certificate("order_to_cash", bad_cert)

    # Valid passing certificate promotes draft -> certified
    good_cert = tmp_path / "good_cert.json"
    good_cert.write_text(json.dumps({"passed": True, "sealed_exam_sha256": "sha256_demo_ok"}), encoding="utf-8")
    promoted = reg.promote_with_certificate("order_to_cash", good_cert)
    assert promoted.stability == "certified"
    assert promoted.certificate_sha256 == "sha256_demo_ok"

    # Prompt catalog exposes root import, protocol imports, and all packs for oo-distill reuse
    cat = stdlib_prompt_catalog(reg)
    assert cat["root_pack"] == "party_catalog"
    assert "openontology_stdlib.l1.party_catalog" in cat["root_import"]
    assert "openontology.protocols" in cat["protocol_import"]
    assert len(cat["packs"]) == 22


def test_service_dispatch_and_inventory_partial_receipt_and_red_reversal_audit() -> None:
    """Verify service_dispatch lifecycle & hardened inventory_ledger partial receipt + red-reversal audit doc."""
    from openontology_stdlib import service_dispatch
    from openontology_stdlib.l1 import ServiceDispatchOrder, ServiceTicket

    # 1. service_dispatch full dispatch -> reassign -> redispatch -> accept -> complete -> close
    rt_sd = OntologyRuntime(service_dispatch, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        adm = Actor(actor_id="u:admin", role="admin")
        coord = Actor(actor_id="u:coord", role="DispatchCoordinator")
        rt_sd.execute(adm, "CatalogAdminService.register_party", party_id="CUS-01", name="园区租户A", party_role="customer")
        rt_sd.execute(adm, "CatalogAdminService.register_site", site_id="PARK-A", name="东区1号楼")
        rt_sd.execute(coord, "ServiceDispatchService.register_service_asset", asset_id="ELEV-01", name="客梯1号", site_id="PARK-A", category="elevator")
        rt_sd.execute(coord, "ServiceDispatchService.submit_ticket", ticket_id="TK-001", asset_id="ELEV-01", reporter_party_id="CUS-01", issue_summary="门机异响", priority="urgent", sla_hours=4)
        rt_sd.execute(coord, "ServiceTicket.dispatch", ticket_id="TK-001", work_order_id="WO-1", technician_name="张师傅")
        rt_sd.execute(coord, "ServiceDispatchOrder.reassign", work_order_id="WO-1", reason="张师傅在修另一台电梯")
        assert rt_sd.osdk(coord).objects(ServiceTicket).get("TK-001").status == "open"
        rt_sd.execute(coord, "ServiceTicket.dispatch", ticket_id="TK-001", work_order_id="WO-2", technician_name="李师傅")
        rt_sd.execute(coord, "ServiceDispatchOrder.accept_assignment", work_order_id="WO-2")
        rt_sd.execute(coord, "ServiceDispatchOrder.complete_order", work_order_id="WO-2", completion_note="已更换门机滚轮并试运行正常")
        rt_sd.execute(coord, "ServiceTicket.close", ticket_id="TK-001")
        assert rt_sd.osdk(coord).objects(ServiceTicket).get("TK-001").status == "closed"
        assert rt_sd.osdk(coord).objects(ServiceDispatchOrder).get("WO-2").status == "completed"
    finally:
        rt_sd.close()

    # 2. inventory_ledger partial receipt (remaining_in_transit_qty) + audit red-reversal doc!
    rt_inv = OntologyRuntime(inventory_ledger, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        adm = Actor(actor_id="u:admin", role="admin")
        wh = Actor(actor_id="u:wh", role="WarehouseOperator")
        rt_inv.execute(adm, "CatalogAdminService.register_item", sku_code="SKU-P1", name="精密轴承", unit="套")
        rt_inv.execute(adm, "CatalogAdminService.register_site", site_id="WH-1", name="华东主仓")
        rt_inv.execute(adm, "StdCustodyService.accept_custody", handoff_ref="HO-P1", commitment_ref="PO-P1", from_org="sup", to_org="me", asset_ref="SKU-P1", qty=Decimal("100"))

        # Batch 1 partial receipt: 60 intact -> 40 remain in transit, status stays in_transit!
        rt_inv.execute(wh, "CustodyHandoffOrder.receive_into_site", handoff_ref="HO-P1", target_site_id="WH-1", accepted_qty=Decimal("60"), signed_by="王仓管")
        ho = rt_inv.osdk(wh).objects(CustodyHandoffOrder).get("HO-P1")
        assert ho.status == "in_transit"
        assert ho.delivered_qty == Decimal("60")
        assert ho.remaining_in_transit_qty == Decimal("40")
        assert rt_inv.osdk(wh).objects(SiteStockBalance).get("WH-1::SKU-P1").on_hand_qty == Decimal("60")

        # Batch 2 final receipt with 5 damaged (must provide reason/proof!) -> closes handoff & creates dispute WorkItem!
        with pytest.raises(InvariantError) as exc_dmg:
            rt_inv.execute(wh, "CustodyHandoffOrder.receive_into_site", handoff_ref="HO-P1", target_site_id="WH-1", accepted_qty=Decimal("35"), damaged_qty=Decimal("5"))
        assert exc_dmg.value.code == "MISSING_DAMAGE_PROOF"

        rt_inv.execute(wh, "CustodyHandoffOrder.receive_into_site", handoff_ref="HO-P1", target_site_id="WH-1", accepted_qty=Decimal("35"), damaged_qty=Decimal("5"), damage_reason="外箱受潮压损", signed_by="王仓管", loss_proof_ref="IMG-2026-009")
        ho2 = rt_inv.osdk(wh).objects(CustodyHandoffOrder).get("HO-P1")
        assert ho2.status == "delivered"
        assert ho2.remaining_in_transit_qty == Decimal("0")
        assert ho2.delivered_qty == Decimal("95")
        assert ho2.damaged_qty == Decimal("5")
        assert rt_inv.osdk(wh).objects(SiteStockBalance).get("WH-1::SKU-P1").on_hand_qty == Decimal("95")

        # Red-reversal MUST require reason and emit independent linked red_reversal audit doc!
        rev_res = rt_inv.execute(wh, "StockMovementDoc.reverse", move_id="IN-HO-P1-B1", reason="批次错录重录")
        assert rev_res.return_value == "REV-IN-HO-P1-B1"
        rev_doc = rt_inv.osdk(wh).objects(StockMovementDoc).get("REV-IN-HO-P1-B1")
        assert rev_doc.move_type == "red_reversal"
        assert rev_doc.source_doc_id == "IN-HO-P1-B1"
        assert rt_inv.osdk(wh).objects(SiteStockBalance).get("WH-1::SKU-P1").on_hand_qty == Decimal("35")

        # Stock reservation & available-stock guard (35 on_hand, reserve 20 -> outbound 20 MUST be rejected!)
        rt_inv.execute(wh, "InventoryControlService.reserve_stock", site_id="WH-1", sku_code="SKU-P1", qty=Decimal("20"))
        rt_inv.execute(wh, "InventoryControlService.create_movement", move_id="OUT-OVER", move_type="outbound", sku_code="SKU-P1", qty=Decimal("20"), source_site_id="WH-1")
        with pytest.raises(InvariantError) as exc_avail:
            rt_inv.execute(wh, "StockMovementDoc.post", move_id="OUT-OVER")
        assert exc_avail.value.code == "INSUFFICIENT_AVAILABLE_STOCK"
        rt_inv.execute(wh, "InventoryControlService.release_reservation", site_id="WH-1", sku_code="SKU-P1", qty=Decimal("20"))
        rt_inv.execute(wh, "StockMovementDoc.post", move_id="OUT-OVER")
        assert rt_inv.osdk(wh).objects(SiteStockBalance).get("WH-1::SKU-P1").on_hand_qty == Decimal("15")
    finally:
        rt_inv.close()
