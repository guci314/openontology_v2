"""Minimum Viable Value-Closing Society (MVCS) Multi-Period Verification Suite.

Proves that ``openontology_stdlib`` forms a **self-sustaining, closed-loop social value
circulation** in the Virtual Society with ZERO exogenous cash refills and ZERO free
inventory minting across ``T = 3`` consecutive full economic cycles:

6 Autonomous Social Nodes composed 100% from unmodified ``openontology_stdlib`` packs:
1. ``central_bank``      = ``clearing_bank`` (double-entry clearing & escrow authority)
2. ``raw_producer``      = ``compose(production_bom, order_to_cash, workforce_payroll)``
3. ``manufacturer``      = ``compose(procure_to_pay, production_bom, order_to_cash, workforce_payroll, cn_vat_invoicing, cn_e_archive)``
4. ``logistics_carrier`` = ``compose(inventory_ledger, order_to_cash, workforce_payroll)``
5. ``household_sector``  = ``household_economy`` (labor supply + wage/transfer income + final consumption)
6. ``public_treasury``   = ``public_treasury`` (VAT collection + livelihood fiscal redistribution)

Verifies EVERY period (t=1, 2, 3) and cumulatively (t=0 -> t=3):
* L0 Cash Conservation: total society money supply == M_0 (drift == 0.00)
* Cross-Node Sub-Ledger Reconciliation: every org's local ``CashAccount`` == ``central_bank.get_balance`` (0.00)
* L0 Input-Output Physical Conservation: extraction, BOM transformation, 3PL custody, and
  household final consumption reconcile to exact 0 drift (zero leak / zero ex-nihilo minting)
* L0 Bilateral Commitment Closure: all cross-org commitments SETTLED at every period close
* Walrasian Circular Sustainability: zero working-capital depletion, cumulative real utility,
  labor hours, VAT collected & redistributed grow monotonically across all 3 periods!
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from openontology import Actor
from openontology.federation import (
    PROTO_CLEARING_V1,
    PROTO_CUSTODY_V1,
    PROTO_EXCHANGE_V1,
    PROTO_FISCAL_V1,
    PROTO_LABOR_V1,
    AssetQuantityTerm,
    BilateralCommitmentView,
    CashPosition,
    CustodyRecord,
    FederationGradientEvaluator,
    FederationNode,
    FederationTrustPolicy,
    InProcessFederationBus,
    NodePhysicsSnapshot,
    PhysicalTransformationCertificate,
    check_custody_conservation,
    collect_physics_snapshots,
)
from openontology.primitives import Money
from openontology.runtime import OntologyRuntime
from openontology_stdlib import (
    clearing_bank,
    compose_ontology,
    household_economy,
    public_treasury,
)
from openontology_stdlib.l1 import (
    CashAccount,
    ClearingAccount,
    CustodyHandoffOrder,
    FiscalBudgetLedger,
    HouseholdPurchaseOrder,
    HouseholdWellbeingLedger,
    O2CSalesOrder,
    P2PPurchaseLineInput,
    P2PPurchaseOrder,
    ProductionWorkOrder,
    SiteStockBalance,
)
from openontology_stdlib.l2 import CnVatInvoiceProfile


def test_six_node_three_period_closed_value_loop_virtual_society() -> None:
    """Run a 6-node stdlib-composed society for T=3 consecutive periods with zero exogenous refills."""
    # Compose all 6 social actors strictly from openontology_stdlib packs (zero custom entities!)
    onto_bank = clearing_bank
    onto_raw = compose_ontology("mvcs_raw_producer", ("production_bom", "order_to_cash", "workforce_payroll"))
    onto_mfg = compose_ontology(
        "mvcs_manufacturer",
        ("procure_to_pay", "production_bom", "order_to_cash", "workforce_payroll", "cn_vat_invoicing", "cn_e_archive"),
    )
    onto_carrier = compose_ontology("mvcs_logistics_carrier", ("inventory_ledger", "order_to_cash", "workforce_payroll"))
    onto_hh = household_economy
    onto_gov = public_treasury

    rt_bank = OntologyRuntime(onto_bank, db_url="sqlite:///:memory:", auto_dispatch=False)
    rt_raw = OntologyRuntime(onto_raw, db_url="sqlite:///:memory:", auto_dispatch=False)
    rt_mfg = OntologyRuntime(onto_mfg, db_url="sqlite:///:memory:", auto_dispatch=False)
    rt_carrier = OntologyRuntime(onto_carrier, db_url="sqlite:///:memory:", auto_dispatch=False)
    rt_hh = OntologyRuntime(onto_hh, db_url="sqlite:///:memory:", auto_dispatch=False)
    rt_gov = OntologyRuntime(onto_gov, db_url="sqlite:///:memory:", auto_dispatch=False)

    bus = InProcessFederationBus(start_time=datetime(2026, 7, 1, 9, 0, tzinfo=timezone.utc))
    all_orgs = ("central_bank", "raw_producer", "manufacturer", "logistics_carrier", "household_sector", "public_treasury")
    secrets = {org: f"sec_mvcs_{org}" for org in all_orgs}

    def _trust(my_org: str) -> FederationTrustPolicy:
        return FederationTrustPolicy(
            org_actor_map={
                peer: Actor(actor_id=f"fed:{peer}", role="FederationPartner", rls_tags={"org": "HQ"})
                for peer in all_orgs
                if peer != my_org
            },
            shared_secrets=secrets,
            require_signature=True,
        )

    # ------------------------------------------------------------------
    # L0 Physics Observers (strictly reading governed entity ledgers)
    # ------------------------------------------------------------------
    o2c_map = {"draft": "OPEN", "pending_approval": "OPEN", "confirmed": "OPEN", "fulfilled": "OPEN", "closed": "SETTLED", "cancelled": "CANCELLED"}
    p2p_map = {"draft": "OPEN", "pending_approval": "OPEN", "approved": "OPEN", "received": "OPEN", "closed": "SETTLED", "cancelled": "CANCELLED"}

    def _obs_bank(node: FederationNode) -> NodePhysicsSnapshot:
        """Central Clearing Bank is the authoritative L0 cash ledger for all 5 participants."""
        sdk = node.runtime.osdk(Actor(actor_id="obs", role="admin"))
        accts = sdk.objects(ClearingAccount).all()
        return NodePhysicsSnapshot(
            org_id="central_bank",
            cash_positions=tuple(
                CashPosition(
                    org_id=a.org_id,
                    currency=a.currency,
                    balance=a.available_balance + a.escrow_locked_balance,
                )
                for a in accts
            ),
        )

    def _obs_raw(node: FederationNode) -> NodePhysicsSnapshot:
        sdk = node.runtime.osdk(Actor(actor_id="obs", role="admin"))
        stocks = sdk.objects(SiteStockBalance).all()
        wos = [w for w in sdk.objects(ProductionWorkOrder).all() if w.status == "completed"]
        sos = sdk.objects(O2CSalesOrder).all()
        return NodePhysicsSnapshot(
            org_id="raw_producer",
            custody_records=tuple(CustodyRecord(asset_ref=s.sku_code, custodian_org="raw_producer", quantity=s.on_hand_qty, unit="unit") for s in stocks),
            transformation_certificates=tuple(
                PhysicalTransformationCertificate(
                    cert_id=w.wo_id,
                    attested_by_org="raw_producer",
                    kind="extraction",
                    inputs=(),
                    outputs=(AssetQuantityTerm(asset_ref=w.planned_output_sku, quantity=w.planned_output_qty, unit="unit"),),
                    labor_hours=w.logged_labor_hours,
                    reason="primary_extraction",
                )
                for w in wos
            ),
            commitments=tuple(
                BilateralCommitmentView(
                    commitment_id=o.order_id,
                    observer_org="raw_producer",
                    issuer_org=o.customer_id,
                    counterparty_org="raw_producer",
                    amount=Money(amount=o.total_amount, currency=o.currency),
                    state=o2c_map[o.status],  # type: ignore[arg-type]
                )
                for o in sos
            ),
        )

    def _obs_mfg(node: FederationNode) -> NodePhysicsSnapshot:
        sdk = node.runtime.osdk(Actor(actor_id="obs", role="admin"))
        stocks = sdk.objects(SiteStockBalance).all()
        wos = [w for w in sdk.objects(ProductionWorkOrder).all() if w.status == "completed"]
        pos = sdk.objects(P2PPurchaseOrder).all()
        sos = sdk.objects(O2CSalesOrder).all()
        cms: list[BilateralCommitmentView] = [
            BilateralCommitmentView(
                commitment_id=p.po_id,
                observer_org="manufacturer",
                issuer_org="manufacturer",
                counterparty_org=p.supplier_id,
                amount=Money(amount=p.total_amount, currency=p.currency),
                state=p2p_map[p.status],  # type: ignore[arg-type]
            )
            for p in pos
        ]
        cms.extend(
            BilateralCommitmentView(
                commitment_id=o.order_id,
                observer_org="manufacturer",
                issuer_org=o.customer_id,
                counterparty_org="manufacturer",
                amount=Money(amount=o.total_amount, currency=o.currency),
                state=o2c_map[o.status],  # type: ignore[arg-type]
            )
            for o in sos
        )
        return NodePhysicsSnapshot(
            org_id="manufacturer",
            custody_records=tuple(CustodyRecord(asset_ref=s.sku_code, custodian_org="manufacturer", quantity=s.on_hand_qty, unit="unit") for s in stocks),
            transformation_certificates=tuple(
                PhysicalTransformationCertificate(
                    cert_id=w.wo_id,
                    attested_by_org="manufacturer",
                    kind="production",
                    inputs=(AssetQuantityTerm(asset_ref=w.planned_input_sku, quantity=w.planned_input_qty, unit="unit"),),
                    outputs=(AssetQuantityTerm(asset_ref=w.planned_output_sku, quantity=w.planned_output_qty, unit="unit"),),
                    labor_hours=w.logged_labor_hours,
                    reason="bom_manufacturing",
                )
                for w in wos
            ),
            commitments=tuple(cms),
        )

    def _obs_carrier(node: FederationNode) -> NodePhysicsSnapshot:
        sdk = node.runtime.osdk(Actor(actor_id="obs", role="admin"))
        hos = sdk.objects(CustodyHandoffOrder).all()
        sos = sdk.objects(O2CSalesOrder).all()
        return NodePhysicsSnapshot(
            org_id="logistics_carrier",
            custody_records=tuple(
                CustodyRecord(
                    asset_ref=h.asset_ref,
                    custodian_org="logistics_carrier",
                    quantity=h.dispatched_qty if h.status == "in_transit" else Decimal("0"),
                    unit="unit",
                )
                for h in hos
            ),
            commitments=tuple(
                BilateralCommitmentView(
                    commitment_id=o.order_id,
                    observer_org="logistics_carrier",
                    issuer_org=o.customer_id,
                    counterparty_org="logistics_carrier",
                    amount=Money(amount=o.total_amount, currency=o.currency),
                    state=o2c_map[o.status],  # type: ignore[arg-type]
                )
                for o in sos
            ),
        )

    def _obs_hh(node: FederationNode) -> NodePhysicsSnapshot:
        sdk = node.runtime.osdk(Actor(actor_id="obs", role="admin"))
        hpos = sdk.objects(HouseholdPurchaseOrder).all()
        hh_map = {"draft": "OPEN", "paid": "OPEN", "consumed": "SETTLED", "cancelled": "CANCELLED"}
        return NodePhysicsSnapshot(
            org_id="household_sector",
            # Paid-but-not-yet-consumed consumer goods are in physical household custody
            custody_records=tuple(
                CustodyRecord(asset_ref=p.sku_code, custodian_org="household_sector", quantity=p.qty, unit="unit")
                for p in hpos
                if p.status == "paid"
            ),
            # Consumed goods emit attested final-consumption certificates
            transformation_certificates=tuple(
                PhysicalTransformationCertificate(
                    cert_id=f"CONS-{p.purchase_id}",
                    attested_by_org="household_sector",
                    kind="consumption",
                    inputs=(AssetQuantityTerm(asset_ref=p.sku_code, quantity=p.qty, unit="unit"),),
                    outputs=(),
                    reason="household_final_consumption",
                )
                for p in hpos
                if p.status == "consumed"
            ),
            commitments=tuple(
                BilateralCommitmentView(
                    commitment_id=p.purchase_id,
                    observer_org="household_sector",
                    issuer_org="household_sector",
                    counterparty_org=p.seller_org,
                    amount=Money(amount=p.total_amount, currency="CNY"),
                    state=hh_map[p.status],  # type: ignore[arg-type]
                )
                for p in hpos
            ),
        )

    def _obs_gov(node: FederationNode) -> NodePhysicsSnapshot:
        return NodePhysicsSnapshot(org_id="public_treasury")

    bus.register_node("central_bank", rt_bank, trust_policy=_trust("central_bank"), protocols=(PROTO_CLEARING_V1,), physics_observer=_obs_bank)
    bus.register_node("raw_producer", rt_raw, trust_policy=_trust("raw_producer"), protocols=(PROTO_EXCHANGE_V1,), physics_observer=_obs_raw)
    bus.register_node("manufacturer", rt_mfg, trust_policy=_trust("manufacturer"), protocols=(PROTO_EXCHANGE_V1,), physics_observer=_obs_mfg)
    bus.register_node("logistics_carrier", rt_carrier, trust_policy=_trust("logistics_carrier"), protocols=(PROTO_CUSTODY_V1, PROTO_EXCHANGE_V1), physics_observer=_obs_carrier)
    bus.register_node("household_sector", rt_hh, trust_policy=_trust("household_sector"), protocols=(PROTO_LABOR_V1,), physics_observer=_obs_hh)
    bus.register_node("public_treasury", rt_gov, trust_policy=_trust("public_treasury"), protocols=(PROTO_FISCAL_V1,), physics_observer=_obs_gov)

    try:
        adm = Actor(actor_id="u:admin", role="admin", rls_tags={"org": "HQ"})

        # ------------------------------------------------------------------
        # Initial Society Endowment (t = 0):
        # M_0 = 3000 + 6000 + 2000 + 7000 + 2000 = 20,000.00 CNY
        # Initial Physical Goods = 0 (EVERY unit produced via real labor!)
        # ------------------------------------------------------------------
        opening_cash = {
            "raw_producer": Decimal("3000.00"),
            "manufacturer": Decimal("6000.00"),
            "logistics_carrier": Decimal("2000.00"),
            "household_sector": Decimal("7000.00"),
            "public_treasury": Decimal("2000.00"),
        }
        for org, bal in opening_cash.items():
            rt_bank.execute(adm, "ClearingBankAdminService.open_member_account", org_id=org, opening_balance=bal)

        # Seed Raw Producer master data + primary extraction recipe (10h labor -> 20 RAW_ORE)
        rt_raw.execute(adm, "CatalogAdminService.register_party", party_id="manufacturer", name="制造厂", party_role="customer")
        rt_raw.execute(adm, "CatalogAdminService.register_party", party_id="household_sector", name="居民劳动部门", party_role="both")
        rt_raw.execute(adm, "CatalogAdminService.register_item", sku_code="RAW_ORE", name="基础矿石原料", unit="unit", cost_price=Decimal("70.00"), min_sale_price=Decimal("75.00"), list_price=Decimal("80.00"))
        rt_raw.execute(adm, "CatalogAdminService.register_site", site_id="RAW-WH", name="矿区原料仓", org="HQ")
        rt_raw.execute(adm, "CatalogAdminService.open_cash_account", account_id="ACCT", name="原料厂户", opening_balance=opening_cash["raw_producer"])
        rt_raw.execute(adm, "ProductionControlService.define_recipe", recipe_id="REC-EXTRACT", name="矿石初级开采", output_sku="RAW_ORE", output_qty_per_batch=Decimal("20"), labor_hours_per_batch=Decimal("10"), recipe_kind="extraction")
        rt_raw.execute(adm, "WorkforcePayrollService.hire_worker", contract_id="EMP-RAW", worker_party_id="household_sector", skill_code="MINING", hourly_wage=Decimal("160.00"))

        # Seed Manufacturer master data + BOM recipe (20 RAW_ORE + 10h labor -> 10 CONSUMER_GOOD)
        rt_mfg.execute(adm, "CatalogAdminService.register_party", party_id="raw_producer", name="原料开采厂", party_role="supplier")
        rt_mfg.execute(adm, "CatalogAdminService.register_party", party_id="logistics_carrier", name="标准承运商", party_role="supplier")
        rt_mfg.execute(adm, "CatalogAdminService.register_party", party_id="household_sector", name="居民消费与劳动部门", party_role="both")
        rt_mfg.execute(adm, "CatalogAdminService.register_item", sku_code="RAW_ORE", name="基础矿石原料", unit="unit", cost_price=Decimal("80.00"), list_price=Decimal("80.00"))
        rt_mfg.execute(adm, "CatalogAdminService.register_item", sku_code="FREIGHT_SVC", name="原料干线物流服务", unit="unit", cost_price=Decimal("300.00"), list_price=Decimal("300.00"))
        rt_mfg.execute(adm, "CatalogAdminService.register_item", sku_code="CONSUMER_GOOD", name="智能消费终端", unit="unit", cost_price=Decimal("280.00"), min_sale_price=Decimal("320.00"), list_price=Decimal("339.00"))
        rt_mfg.execute(adm, "CatalogAdminService.register_site", site_id="MFG-WH", name="制造总仓", org="HQ")
        rt_mfg.execute(adm, "CatalogAdminService.open_cash_account", account_id="ACCT", name="制造厂户", opening_balance=opening_cash["manufacturer"])
        rt_mfg.execute(adm, "ProductionControlService.define_recipe", recipe_id="REC-MFG", name="终端制造BOM", output_sku="CONSUMER_GOOD", output_qty_per_batch=Decimal("10"), labor_hours_per_batch=Decimal("10"), recipe_kind="manufacturing", input_sku="RAW_ORE", input_qty_per_batch=Decimal("20"))
        rt_mfg.execute(adm, "WorkforcePayrollService.hire_worker", contract_id="EMP-MFG", worker_party_id="household_sector", skill_code="ASSEMBLY", hourly_wage=Decimal("110.00"))

        # Seed Logistics Carrier master data
        rt_carrier.execute(adm, "CatalogAdminService.register_party", party_id="manufacturer", name="制造厂", party_role="customer")
        rt_carrier.execute(adm, "CatalogAdminService.register_party", party_id="household_sector", name="居民司机劳动部门", party_role="both")
        rt_carrier.execute(adm, "CatalogAdminService.register_item", sku_code="FREIGHT_SVC", name="原料干线物流服务", unit="unit", cost_price=Decimal("250.00"), min_sale_price=Decimal("280.00"), list_price=Decimal("300.00"))
        rt_carrier.execute(adm, "CatalogAdminService.register_site", site_id="HUB-WH", name="物流分拨中心", org="HQ")
        rt_carrier.execute(adm, "CatalogAdminService.open_cash_account", account_id="ACCT", name="承运商户", opening_balance=opening_cash["logistics_carrier"])
        rt_carrier.execute(adm, "WorkforcePayrollService.hire_worker", contract_id="EMP-CAR", worker_party_id="household_sector", skill_code="DRIVING", hourly_wage=Decimal("150.00"))

        # Seed Household Sector master data
        rt_hh.execute(adm, "CatalogAdminService.register_item", sku_code="CONSUMER_GOOD", name="智能消费终端", unit="unit", list_price=Decimal("339.00"))
        rt_hh.execute(adm, "CatalogAdminService.open_cash_account", account_id="ACCT", name="居民家庭户", opening_balance=opening_cash["household_sector"])
        rt_hh.execute(adm, "HouseholdEconomyService.register_household", household_id="household_sector", name="社会居民社区", default_account_id="ACCT")

        # Seed Public Treasury master data
        rt_gov.execute(adm, "CatalogAdminService.open_cash_account", account_id="ACCT", name="公共国库户", opening_balance=opening_cash["public_treasury"])
        rt_gov.execute(adm, "PublicTreasuryAdminService.open_budget", budget_id="BUD-2026", fiscal_year="2026", program_code="LIVELIHOOD_DIVIDEND", treasury_account_id="ACCT")

        t0_snaps = collect_physics_snapshots(bus)
        prev_snaps = t0_snaps
        participant_rts = {
            "raw_producer": rt_raw,
            "manufacturer": rt_mfg,
            "logistics_carrier": rt_carrier,
            "household_sector": rt_hh,
            "public_treasury": rt_gov,
        }

        # ------------------------------------------------------------------
        # Execute T = 3 Consecutive Self-Sustaining Circular Periods
        # ZERO exogenous cash injections, ZERO free inventory refills!
        # ------------------------------------------------------------------
        for t in (1, 2, 3):
            period_tag = f"P{t}"

            # 1. Primary Extraction: raw_producer hires 10h labor (¥1,600) -> produces 20 RAW_ORE
            rt_raw.execute(adm, "WorkforcePayrollService.log_timesheet", timesheet_id=f"TS-RAW-{t}", contract_id="EMP-RAW", period=period_tag, hours_worked=Decimal("10"), account_id="ACCT")
            rt_raw.execute(adm, "PayrollTimesheet.approve", timesheet_id=f"TS-RAW-{t}")
            bus.invoke_service("raw_producer", "central_bank", "StdClearingHouseService", "transfer_direct", payload={"transfer_ref": f"PAY-WAGE-RAW-{t}", "commitment_ref": f"TS-RAW-{t}", "from_org": "raw_producer", "to_org": "household_sector", "amount": Decimal("1600.00")})
            rt_raw.execute(adm, "PayrollTimesheet.pay", timesheet_id=f"TS-RAW-{t}")
            bus.invoke_service("raw_producer", "household_sector", "StdLaborSupplyService", "confirm_work_delivery", payload={"timesheet_ref": f"TS-RAW-{t}", "employer_org": "raw_producer", "worker_org": "household_sector", "skill_code": "MINING", "hours": Decimal("10"), "gross_wage": Decimal("1600.00")})
            rt_hh.execute(adm, "HouseholdLaborDelivery.settle_wage", timesheet_ref=f"TS-RAW-{t}")

            rt_raw.execute(adm, "ProductionControlService.create_work_order", wo_id=f"WO-RAW-{t}", recipe_id="REC-EXTRACT", site_id="RAW-WH", batches=Decimal("1"))
            rt_raw.execute(adm, "ProductionWorkOrder.release", wo_id=f"WO-RAW-{t}")
            rt_raw.execute(adm, "ProductionWorkOrder.complete", wo_id=f"WO-RAW-{t}", labor_hours=Decimal("10"))

            # 2. B2B Trade (20 RAW_ORE = ¥1,600 via Escrow) + 3PL Custody + Freight Service (¥300)
            bus.invoke_service("manufacturer", "raw_producer", "StdO2CExchangeService", "award_commitment", payload={"commitment_ref": f"ORD-RAW-{t}", "rfq_ref": f"RFQ-RAW-{t}", "buyer_org": "manufacturer", "asset_ref": "RAW_ORE", "qty": Decimal("20"), "awarded_amount": Decimal("1600.00")})
            rt_mfg.execute(adm, "P2PProcurementService.create_purchase_order", po_id=f"ORD-RAW-{t}", supplier_id="raw_producer", site_id="MFG-WH", lines=[P2PPurchaseLineInput(sku_code="RAW_ORE", qty=Decimal("20"), unit_price=Decimal("80.00"))])
            rt_mfg.execute(adm, "P2PPurchaseOrder.submit", po_id=f"ORD-RAW-{t}")
            bus.invoke_service("manufacturer", "central_bank", "StdClearingHouseService", "lock_escrow", payload={"escrow_ref": f"ESC-RAW-{t}", "commitment_ref": f"ORD-RAW-{t}", "payer_org": "manufacturer", "payee_org": "raw_producer", "amount": Decimal("1600.00")})

            # Freight service order (¥300) + carrier hires 2h driver labor (¥300)
            bus.invoke_service("manufacturer", "logistics_carrier", "StdO2CExchangeService", "award_commitment", payload={"commitment_ref": f"ORD-FRT-{t}", "rfq_ref": f"RFQ-FRT-{t}", "buyer_org": "manufacturer", "asset_ref": "FREIGHT_SVC", "qty": Decimal("1"), "awarded_amount": Decimal("300.00")})
            rt_mfg.execute(adm, "P2PProcurementService.create_purchase_order", po_id=f"ORD-FRT-{t}", supplier_id="logistics_carrier", site_id="MFG-WH", lines=[P2PPurchaseLineInput(sku_code="FREIGHT_SVC", qty=Decimal("1"), unit_price=Decimal("300.00"))])
            rt_mfg.execute(adm, "P2PPurchaseOrder.submit", po_id=f"ORD-FRT-{t}")

            rt_carrier.execute(adm, "WorkforcePayrollService.log_timesheet", timesheet_id=f"TS-CAR-{t}", contract_id="EMP-CAR", period=period_tag, hours_worked=Decimal("2"), account_id="ACCT")
            rt_carrier.execute(adm, "PayrollTimesheet.approve", timesheet_id=f"TS-CAR-{t}")
            bus.invoke_service("logistics_carrier", "central_bank", "StdClearingHouseService", "transfer_direct", payload={"transfer_ref": f"PAY-WAGE-CAR-{t}", "commitment_ref": f"TS-CAR-{t}", "from_org": "logistics_carrier", "to_org": "household_sector", "amount": Decimal("300.00")})
            rt_carrier.execute(adm, "PayrollTimesheet.pay", timesheet_id=f"TS-CAR-{t}")
            bus.invoke_service("logistics_carrier", "household_sector", "StdLaborSupplyService", "confirm_work_delivery", payload={"timesheet_ref": f"TS-CAR-{t}", "employer_org": "logistics_carrier", "worker_org": "household_sector", "skill_code": "DRIVING", "hours": Decimal("2"), "gross_wage": Decimal("300.00")})
            rt_hh.execute(adm, "HouseholdLaborDelivery.settle_wage", timesheet_ref=f"TS-CAR-{t}")

            # Physical shipment via proto-custody & delivery-gated escrow release
            rt_raw.execute(adm, "InventoryControlService.create_movement", move_id=f"MV-RAW-OUT-{t}", move_type="outbound", sku_code="RAW_ORE", qty=Decimal("20"), source_site_id="RAW-WH", ref_doc_no=f"ORD-RAW-{t}")
            rt_raw.execute(adm, "StockMovementDoc.post", move_id=f"MV-RAW-OUT-{t}")
            bus.invoke_service("raw_producer", "logistics_carrier", "StdCustodyService", "accept_custody", payload={"handoff_ref": f"HO-RAW-{t}", "commitment_ref": f"ORD-RAW-{t}", "from_org": "raw_producer", "to_org": "manufacturer", "asset_ref": "RAW_ORE", "qty": Decimal("20")})
            bus.invoke_service("raw_producer", "logistics_carrier", "StdCustodyService", "complete_handoff", payload={"handoff_ref": f"HO-RAW-{t}", "damaged_qty": Decimal("0")})
            bus.deliver_webhook("logistics_carrier", "raw_producer", "StdO2CExchangeService", "on_fulfillment_notice", payload={"commitment_ref": f"ORD-RAW-{t}", "handoff_ref": f"HO-RAW-{t}", "delivered_qty": Decimal("20")})

            # Manufacturer receives 20 RAW_ORE & releases ¥1,600 escrow + pays ¥300 freight
            rt_mfg.execute(adm, "P2PProcurementService.create_goods_receipt", gr_id=f"GR-RAW-{t}", po_id=f"ORD-RAW-{t}", accepted_qty=Decimal("20"))
            rt_mfg.execute(adm, "P2PGoodsReceipt.accept", gr_id=f"GR-RAW-{t}")
            rt_mfg.execute(adm, "InventoryControlService.create_movement", move_id=f"MV-MFG-IN-{t}", move_type="inbound", sku_code="RAW_ORE", qty=Decimal("20"), target_site_id="MFG-WH", ref_doc_no=f"GR-RAW-{t}")
            rt_mfg.execute(adm, "StockMovementDoc.post", move_id=f"MV-MFG-IN-{t}")

            bus.invoke_service("manufacturer", "central_bank", "StdClearingHouseService", "release_escrow", payload={"escrow_ref": f"ESC-RAW-{t}", "claim_amount": Decimal("1600.00"), "delivery_proof_ref": f"HO-RAW-{t}"})
            rt_mfg.execute(adm, "P2PProcurementService.create_payment_voucher", voucher_id=f"PV-RAW-{t}", po_id=f"ORD-RAW-{t}", account_id="ACCT", amount=Decimal("1600.00"))
            rt_mfg.execute(adm, "P2PPaymentVoucher.pay", voucher_id=f"PV-RAW-{t}")
            rt_mfg.execute(adm, "P2PPurchaseOrder.close", po_id=f"ORD-RAW-{t}")

            rt_raw.execute(adm, "O2CSalesService.create_invoice", invoice_id=f"INV-RAW-{t}", order_id=f"ORD-RAW-{t}")
            rt_raw.execute(adm, "O2CReceivableInvoice.issue", invoice_id=f"INV-RAW-{t}")
            rt_raw.execute(adm, "O2CSalesService.create_receipt", receipt_id=f"RCP-RAW-{t}", invoice_id=f"INV-RAW-{t}", account_id="ACCT", amount=Decimal("1600.00"))
            rt_raw.execute(adm, "O2CCashReceipt.post", receipt_id=f"RCP-RAW-{t}")
            rt_raw.execute(adm, "O2CSalesOrder.close", order_id=f"ORD-RAW-{t}")

            # Settle freight service order (¥300)
            bus.invoke_service("manufacturer", "central_bank", "StdClearingHouseService", "transfer_direct", payload={"transfer_ref": f"PAY-FRT-{t}", "commitment_ref": f"ORD-FRT-{t}", "from_org": "manufacturer", "to_org": "logistics_carrier", "amount": Decimal("300.00")})
            rt_mfg.execute(adm, "P2PProcurementService.create_goods_receipt", gr_id=f"GR-FRT-{t}", po_id=f"ORD-FRT-{t}", accepted_qty=Decimal("1"))
            rt_mfg.execute(adm, "P2PGoodsReceipt.accept", gr_id=f"GR-FRT-{t}")
            rt_mfg.execute(adm, "P2PProcurementService.create_payment_voucher", voucher_id=f"PV-FRT-{t}", po_id=f"ORD-FRT-{t}", account_id="ACCT", amount=Decimal("300.00"))
            rt_mfg.execute(adm, "P2PPaymentVoucher.pay", voucher_id=f"PV-FRT-{t}")
            rt_mfg.execute(adm, "P2PPurchaseOrder.close", po_id=f"ORD-FRT-{t}")

            rt_carrier.execute(adm, "O2CSalesOrder.mark_fulfilled", order_id=f"ORD-FRT-{t}")
            rt_carrier.execute(adm, "O2CSalesService.create_invoice", invoice_id=f"INV-FRT-{t}", order_id=f"ORD-FRT-{t}")
            rt_carrier.execute(adm, "O2CReceivableInvoice.issue", invoice_id=f"INV-FRT-{t}")
            rt_carrier.execute(adm, "O2CSalesService.create_receipt", receipt_id=f"RCP-FRT-{t}", invoice_id=f"INV-FRT-{t}", account_id="ACCT", amount=Decimal("300.00"))
            rt_carrier.execute(adm, "O2CCashReceipt.post", receipt_id=f"RCP-FRT-{t}")
            rt_carrier.execute(adm, "O2CSalesOrder.close", order_id=f"ORD-FRT-{t}")

            # 3. BOM Manufacturing: manufacturer hires 10h labor (¥1,100) + transforms 20 RAW_ORE -> 10 CONSUMER_GOOD
            rt_mfg.execute(adm, "WorkforcePayrollService.log_timesheet", timesheet_id=f"TS-MFG-{t}", contract_id="EMP-MFG", period=period_tag, hours_worked=Decimal("10"), account_id="ACCT")
            rt_mfg.execute(adm, "PayrollTimesheet.approve", timesheet_id=f"TS-MFG-{t}")
            bus.invoke_service("manufacturer", "central_bank", "StdClearingHouseService", "transfer_direct", payload={"transfer_ref": f"PAY-WAGE-MFG-{t}", "commitment_ref": f"TS-MFG-{t}", "from_org": "manufacturer", "to_org": "household_sector", "amount": Decimal("1100.00")})
            rt_mfg.execute(adm, "PayrollTimesheet.pay", timesheet_id=f"TS-MFG-{t}")
            bus.invoke_service("manufacturer", "household_sector", "StdLaborSupplyService", "confirm_work_delivery", payload={"timesheet_ref": f"TS-MFG-{t}", "employer_org": "manufacturer", "worker_org": "household_sector", "skill_code": "ASSEMBLY", "hours": Decimal("10"), "gross_wage": Decimal("1100.00")})
            rt_hh.execute(adm, "HouseholdLaborDelivery.settle_wage", timesheet_ref=f"TS-MFG-{t}")

            rt_mfg.execute(adm, "ProductionControlService.create_work_order", wo_id=f"WO-MFG-{t}", recipe_id="REC-MFG", site_id="MFG-WH", batches=Decimal("1"))
            rt_mfg.execute(adm, "ProductionWorkOrder.release", wo_id=f"WO-MFG-{t}")
            rt_mfg.execute(adm, "ProductionWorkOrder.complete", wo_id=f"WO-MFG-{t}", labor_hours=Decimal("10"))

            # 4. B2C Retail (with L2 China VAT 13% + L2 e-Archive) & Household Final Consumption
            bus.invoke_service("household_sector", "manufacturer", "StdO2CExchangeService", "award_commitment", payload={"commitment_ref": f"ORD-B2C-{t}", "rfq_ref": f"RFQ-B2C-{t}", "buyer_org": "household_sector", "asset_ref": "CONSUMER_GOOD", "qty": Decimal("10"), "awarded_amount": Decimal("3390.00")})
            rt_hh.execute(adm, "HouseholdEconomyService.create_consumer_purchase", purchase_id=f"ORD-B2C-{t}", household_id="household_sector", seller_org="manufacturer", sku_code="CONSUMER_GOOD", qty=Decimal("10"), unit_price=Decimal("339.00"), account_id="ACCT")

            # Goods ship out of manufacturer & household pays ¥3,390.00 via clearing bank
            rt_mfg.execute(adm, "InventoryControlService.create_movement", move_id=f"MV-MFG-OUT-{t}", move_type="outbound", sku_code="CONSUMER_GOOD", qty=Decimal("10"), source_site_id="MFG-WH", ref_doc_no=f"ORD-B2C-{t}")
            rt_mfg.execute(adm, "StockMovementDoc.post", move_id=f"MV-MFG-OUT-{t}")
            rt_mfg.execute(adm, "O2CSalesOrder.mark_fulfilled", order_id=f"ORD-B2C-{t}")

            bus.invoke_service("household_sector", "central_bank", "StdClearingHouseService", "transfer_direct", payload={"transfer_ref": f"PAY-B2C-{t}", "commitment_ref": f"ORD-B2C-{t}", "from_org": "household_sector", "to_org": "manufacturer", "amount": Decimal("3390.00")})
            rt_hh.execute(adm, "HouseholdPurchaseOrder.pay_and_receive", purchase_id=f"ORD-B2C-{t}")

            # Manufacturer issues China VAT (13% -> net ¥3,000, tax ¥390) + China e-Archive compliant invoice & books receipt
            rt_mfg.execute(adm, "O2CSalesService.create_invoice", invoice_id=f"INV-B2C-{t}", order_id=f"ORD-B2C-{t}")
            rt_mfg.execute(adm, "CnVatComplianceService.attach_cn_vat_profile", profile_id=f"VAT-B2C-{t}", invoice_id=f"INV-B2C-{t}", buyer_tax_no="91110000MA0077771X", tax_rate=Decimal("0.13"))
            rt_mfg.execute(adm, "CnElectronicArchiveService.register_e_archive", archive_id=f"ARC-B2C-{t}", invoice_id=f"INV-B2C-{t}", archive_no=f"DZDA-2026-P{t}", retention_years=30)
            rt_mfg.execute(adm, "O2CReceivableInvoice.issue", invoice_id=f"INV-B2C-{t}")
            rt_mfg.execute(adm, "O2CSalesService.create_receipt", receipt_id=f"RCP-B2C-{t}", invoice_id=f"INV-B2C-{t}", account_id="ACCT", amount=Decimal("3390.00"))
            rt_mfg.execute(adm, "O2CCashReceipt.post", receipt_id=f"RCP-B2C-{t}")
            rt_mfg.execute(adm, "O2CSalesOrder.close", order_id=f"ORD-B2C-{t}")

            # Household performs FINAL CONSUMPTION -> +100.00 real utility & closes physical lifecycle!
            rt_hh.execute(adm, "HouseholdPurchaseOrder.consume", purchase_id=f"ORD-B2C-{t}", utility_per_unit=Decimal("10.00"))

            # 5. VAT Tax Remittance (¥390) -> Public Treasury -> Livelihood Transfer back to Household (¥390)!
            vat_prof = rt_mfg.osdk(adm).objects(CnVatInvoiceProfile).get(f"VAT-B2C-{t}")
            assert vat_prof.net_amount == Decimal("3000.00")
            assert vat_prof.tax_amount == Decimal("390.00")
            tax_amt = Decimal(str(rt_mfg.execute(adm, "CnVatComplianceService.remit_vat_tax", profile_id=f"VAT-B2C-{t}", account_id="ACCT").return_value))
            assert tax_amt == Decimal("390.00")

            bus.invoke_service("manufacturer", "central_bank", "StdClearingHouseService", "transfer_direct", payload={"transfer_ref": f"PAY-VAT-{t}", "commitment_ref": f"TAX-VAT-{t}", "from_org": "manufacturer", "to_org": "public_treasury", "amount": tax_amt})
            bus.invoke_service("manufacturer", "public_treasury", "StdPublicFiscalService", "file_tax_remittance", payload={"remittance_ref": f"TAX-VAT-{t}", "taxpayer_org": "manufacturer", "tax_type": "CN_VAT", "period": period_tag, "taxable_base": vat_prof.net_amount, "tax_amount": tax_amt})
            rt_gov.execute(adm, "TaxAssessmentReceipt.collect", remittance_ref=f"TAX-VAT-{t}")

            # Public Treasury redistributes ¥390 back to Household via proto-fiscal + clearing bank
            bus.invoke_service("household_sector", "public_treasury", "StdPublicFiscalService", "request_public_transfer", payload={"disbursement_ref": f"DISB-HH-{t}", "recipient_org": "household_sector", "program_code": "LIVELIHOOD_DIVIDEND", "amount": tax_amt})
            rt_gov.execute(adm, "FiscalDisbursementDoc.disburse", disbursement_ref=f"DISB-HH-{t}")
            bus.invoke_service("public_treasury", "central_bank", "StdClearingHouseService", "transfer_direct", payload={"transfer_ref": f"PAY-DISB-{t}", "commitment_ref": f"DISB-HH-{t}", "from_org": "public_treasury", "to_org": "household_sector", "amount": tax_amt})
            rt_hh.execute(adm, "HouseholdEconomyService.record_transfer_receipt", transfer_id=f"DISB-HH-{t}", household_id="household_sector", source_org="public_treasury", program_code="LIVELIHOOD_DIVIDEND", amount=tax_amt, account_id="ACCT")
            rt_hh.execute(adm, "HouseholdTransferReceipt.receive", transfer_id=f"DISB-HH-{t}")

            # ------------------------------------------------------------------
            # End-of-Period Verification (Per-Period L0 Physics + Sub-Ledger Parity)
            # ------------------------------------------------------------------
            period_report = FederationGradientEvaluator(bus).evaluate(
                initial_snapshots=prev_snaps,
                liveness_attempted=1,
                liveness_completed=1,
                require_epoch_closure=True,
            )
            assert period_report.verdict == "CORROBORATED", f"Period {t} falsified: {period_report.signals}"
            assert period_report.physics.ok, f"Period {t} physics violations: {period_report.physics.violations}"
            assert period_report.losses.l_conservation == Decimal("0")

            # Cross-node sub-ledger reconciliation: EVERY org's local CashAccount == central_bank.get_balance!
            bank_sdk = rt_bank.osdk(adm)
            for org, rt_org in participant_rts.items():
                local_bal = rt_org.osdk(adm).objects(CashAccount).get("ACCT").balance
                bank_bal = bank_sdk.objects(ClearingAccount).get(f"{org}::CNY").available_balance
                assert local_bal == bank_bal == opening_cash[org], (
                    f"Period {t} sub-ledger or equilibrium drift for {org}: local={local_bal}, bank={bank_bal}, eq={opening_cash[org]}"
                )

            prev_snaps = collect_physics_snapshots(bus)

        # ------------------------------------------------------------------
        # Cumulative 3-Period Verification (t = 0 -> t = 3 Telescoping Check)
        # ------------------------------------------------------------------
        full_report = FederationGradientEvaluator(bus).evaluate(
            initial_snapshots=t0_snaps,
            liveness_attempted=3,
            liveness_completed=3,
            require_epoch_closure=True,
        )
        assert full_report.verdict == "CORROBORATED", full_report.signals
        assert full_report.physics.ok
        assert full_report.losses.l_conservation == Decimal("0")

        # Verify cumulative real macroeconomic growth across 3 self-sustaining cycles!
        hh_ledger = rt_hh.osdk(adm).objects(HouseholdWellbeingLedger).get("household_sector")
        assert hh_ledger.total_labor_hours_supplied == Decimal("66")         # (10 + 2 + 10) * 3
        assert hh_ledger.total_wages_earned == Decimal("9000.00")            # (1600 + 300 + 1100) * 3
        assert hh_ledger.total_transfers_received == Decimal("1170.00")      # 390 * 3
        assert hh_ledger.total_consumption_spend == Decimal("10170.00")      # 3390 * 3
        assert hh_ledger.cumulative_utility == Decimal("300.00")             # 100 * 3

        gov_budget = rt_gov.osdk(adm).objects(FiscalBudgetLedger).get("BUD-2026")
        assert gov_budget.total_tax_collected == Decimal("1170.00")
        assert gov_budget.total_disbursed == Decimal("1170.00")
    finally:
        for rt in (rt_bank, rt_raw, rt_mfg, rt_carrier, rt_hh, rt_gov):
            rt.close()


def test_l0_physics_catches_ex_nihilo_minting_and_unattested_inventory_leak() -> None:
    """Negative falsification: L0 Input-Output Conservation MUST catch free minting and silent stock theft."""
    init = (NodePhysicsSnapshot(org_id="rogue_factory", custody_records=(CustodyRecord(asset_ref="RAW_ORE", custodian_org="rogue_factory", quantity=Decimal("10"), unit="unit"),)),)

    # 1. Ex-nihilo minting (outputs with zero inputs and zero labor_hours) MUST be flagged!
    ex_nihilo_final = (
        NodePhysicsSnapshot(
            org_id="rogue_factory",
            custody_records=(
                CustodyRecord(asset_ref="RAW_ORE", custodian_org="rogue_factory", quantity=Decimal("10"), unit="unit"),
                CustodyRecord(asset_ref="FAKE_GOLD", custodian_org="rogue_factory", quantity=Decimal("100"), unit="unit"),
            ),
            transformation_certificates=(
                PhysicalTransformationCertificate(
                    cert_id="FAKE-MINT-1",
                    attested_by_org="rogue_factory",
                    kind="extraction",
                    inputs=(),
                    outputs=(AssetQuantityTerm(asset_ref="FAKE_GOLD", quantity=Decimal("100"), unit="unit"),),
                    labor_hours=Decimal("0"),
                ),
            ),
        ),
    )
    viols_mint = check_custody_conservation(init, ex_nihilo_final)
    assert any(v.code == "EX_NIHILO_PRODUCTION_MINT" for v in viols_mint)

    # 2. Silent inventory theft (RAW_ORE drops from 10 to 3 with no BOM/consumption certificate) MUST be flagged!
    leak_final = (NodePhysicsSnapshot(org_id="rogue_factory", custody_records=(CustodyRecord(asset_ref="RAW_ORE", custodian_org="rogue_factory", quantity=Decimal("3"), unit="unit"),)),)
    viols_leak = check_custody_conservation(init, leak_final)
    assert any(v.code == "CUSTODY_QUANTITY_DRIFT" and v.magnitude == Decimal("7") for v in viols_leak)
