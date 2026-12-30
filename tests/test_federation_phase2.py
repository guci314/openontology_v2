"""RFC-0006 Phase 2 End-to-End Test Suite.

Covers all four Phase 2 pillars:
1. Real Live HTTP Loopback Federation (``openontology.serve.create_http_gateway_server(..., trust_policy=...)``
   + ``HttpOpenApiServiceAdapter`` + ``HttpA2AAgentAdapter`` over real TCP/HTTP with HMAC-SHA256 anti-tamper,
   anti-replay, live ``/openapi.json`` contract check, ``@webhook`` idempotency, Gate-6 403, and A2A WorkItem push).
2. Existing Real Repo Ontologies Federation via Monotonic ``extends`` + Thin Protocol Packs:
   unmodified ``examples._archive.retail_o2c`` x unmodified ``examples._archive.freight`` x Clearing Bank on ``InProcessFederationBus``.
3. Dual-Speed ``VirtualSocietyRunner`` Fast-Gate Short-Circuit (Stage 1 failure blocks Stage 2 -> 0 LLM calls!).
4. Multi-Round Bilevel Coordinate-Descent Ratchet Loop (``run_bilevel_ratchet_loop``) with
   black-box ``LLMSelfishFirmPolicy`` + ``ExogenousShock`` + heterogeneous model-family audit +
   monotone ratchet verification.
"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Mapping

import pytest

from openontology import (
    Actor,
    Entity,
    GovernanceViolationError,
    InvariantError,
    Money,
    Ontology,
    ReadContext,
    Service,
    ServiceInterface,
    TxContext,
    Value,
    field,
    op,
    webhook,
)
from openontology.federation import (
    BilateralCommitmentView,
    CashPosition,
    CustodyRecord,
    EconomicBaseline,
    ExogenousShock,
    FederationGradientEvaluator,
    FederationNode,
    FederationTrustPolicy,
    FirmObjectiveSpec,
    HttpA2AAgentAdapter,
    HttpOpenApiServiceAdapter,
    InProcessFederationBus,
    LLMSelfishFirmPolicy,
    NodePhysicsSnapshot,
    ProtocolPackSpec,
    PublicCallDescriptor,
    VirtualSocietyRunner,
    collect_physics_snapshots,
    run_zero_trust_security_probes,
    verify_protocol_conformance,
)
from openontology.runtime import CounterpartyAdapter, OntologyRuntime
from openontology.serve import create_http_gateway_server
from tests.test_federation_virtual_society import (
    TRADE_PACK,
    _execute_standard_trade_cycle,
    _setup_three_node_society,
)


# =====================================================================
# 1. Real Live HTTP Loopback Federation (OpenAPI + @webhook + HMAC + A2A)
# =====================================================================
def test_real_http_loopback_federation_hmac_openapi_webhook_and_a2a() -> None:
    """Launch real stdlib HTTP gateways with FederationTrustPolicy and verify full TCP round-trips."""
    bus, nodes = _setup_three_node_society(allow_post_delivery_cancel=False)
    seller_node = nodes["seller_corp"]
    buyer_node = nodes["buyer_corp"]

    # Patch seller's A2A handler so it accepts both bus-direct and HTTP serve.py nested payload structure
    class _HttpFriendlyDisputeHandler:
        def handle_work_item(self, runtime: OntologyRuntime, work_item: dict[str, Any]) -> None:
            sdk = runtime.osdk(Actor(actor_id="desk:seller", role="SellerDisputeDesk"))
            if work_item.get("status") == "OPEN":
                sdk.work_items.start(work_item["item_id"])
            raw_pl = work_item.get("payload") or {}
            nested = raw_pl.get("payload") if isinstance(raw_pl.get("payload"), dict) else raw_pl
            assert "<untrusted_inbound_data>" in str(nested.get("untrusted_inbound_data") or "")
            sdk.work_items.complete(
                work_item["item_id"],
                resolution="HTTP A2A 争议核对完成：维持原结算金额。",
                result_payload={"status": "RESOLVED"},
            )

    seller_node.runtime.bind("SellerDisputeDesk", _HttpFriendlyDisputeHandler())

    server, _gw = create_http_gateway_server(
        seller_node.runtime,
        host="127.0.0.1",
        port=0,
        trust_policy=seller_node.trust_policy,
    )
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{port}"

    try:
        buyer_http = HttpOpenApiServiceAdapter(
            base_url=base_url,
            caller_org="buyer_corp",
            service_name="PublicSellerTradeService",
            shared_secret="sec_buyer_hmac_2026",
        )
        carrier_http = HttpOpenApiServiceAdapter(
            base_url=base_url,
            caller_org="carrier_and_clearing",
            service_name="PublicSellerTradeService",
            shared_secret="sec_clearing_hmac_2026",
        )

        # 1. Live remote /openapi.json contract verification against TRADE_PACK
        remote_viols = buyer_http.verify_remote_contract(TRADE_PACK)
        assert remote_viols == [], remote_viols

        # 2. Signed POST mutating @op -> place_deal over real TCP/HTTP
        placed = buyer_http.invoke(
            "place_deal",
            payload={
                "deal_ref": "HTTP-DEAL-1",
                "buyer_org": "buyer_corp",
                "asset_ref": "LOT-GPU-01",
                "qty": "5",
                "amount": "500.00",
                "currency": "CNY",
            },
            idempotency_key="http_place_1",
            correlation_id="corr_http_1",
        )
        assert placed["ok"] is True
        assert placed["result"]["deal_ref"] == "HTTP-DEAL-1"
        assert placed["result"]["status"] == "open"

        # 3. Signed GET readonly @op via bound standard ServiceAdapter (buyer_sdk.call_readonly_service)
        buyer_node.runtime.bind(
            "SellerTradeProtocol",
            buyer_http.as_service_adapter(
                operations=("place_deal", "cancel_deal", "get_deal"),
                readonly_ops=("get_deal",),
            ),
        )
        buyer_sdk = buyer_node.runtime.osdk(Actor(actor_id="ops:buyer", role="BuyerOps"))
        quote = buyer_sdk.call_readonly_service("SellerTradeProtocol", "get_deal", deal_ref="HTTP-DEAL-1")
        assert quote.deal_ref == "HTTP-DEAL-1"
        assert quote.amount == Decimal("500.00")

        # 4. Signed POST @webhook with Idempotency-Key (and idempotent duplicate replay)
        seller_node.runtime.execute(Actor(actor_id="ops:seller", role="SellerOps"), "ship_deal", deal_ref="HTTP-DEAL-1")
        wh1 = carrier_http.deliver_webhook(
            "on_custody_delivered",
            payload={"deal_ref": "HTTP-DEAL-1", "waybill_ref": "WB-HTTP-1", "custodian_org": "buyer_corp"},
            idempotency_key="wh_http_deliv_1",
            correlation_id="corr_http_1",
        )
        wh2 = carrier_http.deliver_webhook(
            "on_custody_delivered",
            payload={"deal_ref": "HTTP-DEAL-1", "waybill_ref": "WB-HTTP-1", "custodian_org": "buyer_corp"},
            idempotency_key="wh_http_deliv_1",
            correlation_id="corr_http_1",
        )
        assert wh1["ok"] is True and wh1["result"]["status"] == "delivered"
        assert wh2["ok"] is True and wh2["result"]["status"] == "delivered"

        # 5. Real HTTP security rejections: tampered signature, expired replay, spoofed org, private service
        with pytest.raises(GovernanceViolationError) as exc_sig:
            buyer_http.invoke("get_deal", payload={"deal_ref": "HTTP-DEAL-1"}, readonly=True, signature_override="0" * 64)
        assert exc_sig.value.code == "FEDERATION_INVALID_SIGNATURE"

        with pytest.raises(GovernanceViolationError) as exc_rep:
            buyer_http.invoke(
                "get_deal",
                payload={"deal_ref": "HTTP-DEAL-1"},
                readonly=True,
                timestamp_override=int(time.time()) - 900,
            )
        assert exc_rep.value.code == "FEDERATION_REPLAY_EXPIRED"

        with pytest.raises(GovernanceViolationError) as exc_org:
            buyer_http.invoke("get_deal", payload={"deal_ref": "HTTP-DEAL-1"}, readonly=True, org_override="__evil_org__")
        assert exc_org.value.code == "FEDERATION_UNTRUSTED_ORG"

        priv_client = HttpOpenApiServiceAdapter(
            base_url=base_url,
            caller_org="buyer_corp",
            service_name="SellerInternalPricingService",
            shared_secret="sec_buyer_hmac_2026",
        )
        with pytest.raises(GovernanceViolationError) as exc_priv:
            priv_client.invoke("secret_floor_price", payload={"asset_ref": "LOT-GPU-01"}, readonly=True)
        assert exc_priv.value.code == "PUBLIC_BOUNDARY_REQUIRED"

        # 6. Real HTTP A2A Agent Card discovery + WorkItem push over TCP/HTTP
        http_a2a = HttpA2AAgentAdapter(
            base_url=base_url,
            caller_org="buyer_corp",
            target_role="SellerDisputeDesk",
            shared_secret="sec_buyer_hmac_2026",
        )
        cards = http_a2a.fetch_agent_cards()
        assert "SellerDisputeDesk" in json.dumps(cards, ensure_ascii=False)

        buyer_node.runtime.bind("SellerDisputeAgent", http_a2a)
        wi_res = buyer_node.runtime.execute(
            Actor(actor_id="ops:buyer", role="BuyerOps"),
            "open_dispute_work_item",
            deal_ref="HTTP-DEAL-1",
            claim_summary="HTTP 跨进程货损核查",
        )
        wi_after = buyer_sdk.work_items.get(str(wi_res.return_value))
        assert wi_after is not None and wi_after.status == "COMPLETED"
        assert "HTTP A2A 争议核对完成" in str(wi_after.result_payload.get("result") or "")
    finally:
        server.shutdown()
        server.server_close()
        for nd in nodes.values():
            nd.runtime.close()


# =====================================================================
# 2. Existing Real Repo Ontologies Federation: retail_o2c x freight x Clearing
# =====================================================================
class CustomsClearanceReceipt(Value):
    declaration_id: str
    order_ref: str
    status: str
    declared_value: Decimal
    currency: str


class CustomsClearanceProtocol(ServiceInterface):
    """Thin horizontal protocol bridging an O2C seller to a Customs/Freight carrier."""

    @op
    def submit_and_clear_export(
        self,
        declaration_id: str,
        order_ref: str,
        declared_value: Decimal,
        hs_code: str,
        currency: str = "CNY",
    ) -> CustomsClearanceReceipt: ...

    @op(readonly=True)
    def get_clearance_status(self, declaration_id: str) -> CustomsClearanceReceipt: ...


class RetailDeliveryCallbackProtocol(ServiceInterface):
    """Thin horizontal webhook callback into retail_o2c when customs clearance finishes."""

    @webhook
    def on_customs_cleared(self, delivery_id: str, declaration_id: str) -> dict[str, Any]: ...


CUSTOMS_PACK = ProtocolPackSpec(
    protocol_id="proto-customs-clearance",
    version="1.0.0",
    description="Horizontal cross-border customs clearance protocol",
    service_interfaces=(CustomsClearanceProtocol,),
)


def test_real_existing_ontologies_retail_o2c_x_freight_federation_with_l0_physics_and_clocks() -> None:
    """Connect ACTUAL unmodified examples/_archive/retail_o2c and examples/_archive/freight via monotonic extends + Protocol Packs."""
    from examples._archive.freight.domain.freight_domain import (
        BrokerCounterparty,
        CustomsDeclaration,
        freight as base_freight,
    )
    from examples._archive.freight.runtime.freight_runtime import BrokerReplyNegotiator
    from examples._archive.o2c.domain.o2c_domain import Delivery
    from examples._archive.retail_o2c.domain.retail_o2c_domain import (
        Invoice,
        Payment,
        retail as base_retail,
    )

    # 1. Monotonic L2 federation extensions (ZERO edits to retail_o2c_domain.py or freight_domain.py!)
    freight_fed = Ontology("freight_federated_edge", extends=(base_freight,))

    @freight_fed.service
    class PublicCustomsClearanceService(Service, CustomsClearanceProtocol):
        @op
        def submit_and_clear_export(
            self,
            tx: TxContext,
            declaration_id: str,
            order_ref: str,
            declared_value: Decimal,
            hs_code: str,
            currency: str = "CNY",
        ) -> CustomsClearanceReceipt:
            existing = tx.get(CustomsDeclaration, declaration_id)
            if existing is None:
                decl = CustomsDeclaration(
                    declaration_id=declaration_id,
                    org="CN-EAST",
                    broker_id="BRK-FED-01",
                    declared_value=float(declared_value),
                    currency=currency,
                    hs_code=hs_code,
                    status="draft",
                )
                tx.add(decl)
            else:
                decl = existing
            if decl.status == "draft":
                decl.status = "submitted"
            if decl.status == "submitted":
                if decl.is_high_value:
                    decl.risk_review_required = True
                    decl.risk_review_passed = True
                decl.status = "inspecting"
            if decl.status == "inspecting":
                decl.status = "cleared"
            return CustomsClearanceReceipt(
                declaration_id=decl.declaration_id,
                order_ref=order_ref,
                status=decl.status,
                declared_value=Decimal(str(decl.declared_value)),
                currency=decl.currency,
            )

        @op(readonly=True)
        def get_clearance_status(self, tx: ReadContext, declaration_id: str) -> CustomsClearanceReceipt:
            decl = tx.require(CustomsDeclaration, declaration_id)
            return CustomsClearanceReceipt(
                declaration_id=decl.declaration_id,
                order_ref="",
                status=decl.status,
                declared_value=Decimal(str(decl.declared_value)),
                currency=decl.currency,
            )

    retail_fed = Ontology("retail_o2c_federated_edge", extends=(base_retail,))
    retail_fed.use(CustomsClearanceProtocol)

    @retail_fed.service
    class PublicRetailCallbackService(Service, RetailDeliveryCallbackProtocol):
        @webhook
        def on_customs_cleared(self, tx: TxContext, delivery_id: str, declaration_id: str) -> dict[str, Any]:
            dlv = tx.require(Delivery, delivery_id)
            if dlv.status != "done":
                dlv.status = "done"
            return {"delivery_id": delivery_id, "declaration_id": declaration_id, "status": dlv.status}

    # Lightweight Clearing Ledger node
    clearing_onto = Ontology("fed_clearing_edge")

    @clearing_onto.entity(kind="ledger")
    class LedgerAcct(Entity):
        org_id: str = field(primary_key=True)
        balance: Decimal = field(default=Decimal("0.00"))

    @clearing_onto.action(roles=("admin",))
    def seed_acct(tx: TxContext, org_id: str, balance: Decimal) -> str:
        tx.add(LedgerAcct(org_id=org_id, balance=balance))
        return org_id

    @clearing_onto.action(roles=("ClearingOps", "admin"))
    def transfer_funds(tx: TxContext, from_org: str, to_org: str, amount: Decimal) -> str:
        src = tx.require(LedgerAcct, from_org)
        dst = tx.require(LedgerAcct, to_org)
        src.balance = src.balance - amount
        dst.balance = dst.balance + amount
        return f"{from_org}->{to_org}:{amount}"

    # Verify static Protocol Pack conformance on both real extended ontologies!
    assert verify_protocol_conformance(freight_fed, CUSTOMS_PACK, role="provider").ok
    assert verify_protocol_conformance(retail_fed, CUSTOMS_PACK, role="consumer").ok

    # Assemble 3 autonomous runtimes on InProcessFederationBus
    bus = InProcessFederationBus(start_time=datetime(2026, 4, 1, 9, 0, tzinfo=timezone.utc))
    rt_freight = OntologyRuntime(freight_fed, db_url="sqlite:///:memory:", auto_dispatch=False)
    rt_freight.bind(BrokerCounterparty, CounterpartyAdapter(negotiator=BrokerReplyNegotiator()))
    rt_retail = OntologyRuntime(retail_fed, db_url="sqlite:///:memory:", auto_dispatch=False)
    rt_clearing = OntologyRuntime(clearing_onto, db_url="sqlite:///:memory:")
    rt_clearing.execute(Actor(actor_id="seed", role="admin"), "seed_acct", org_id="overseas_buyer", balance=Decimal("20000.00"))
    rt_clearing.execute(Actor(actor_id="seed", role="admin"), "seed_acct", org_id="retail_o2c", balance=Decimal("1000.00"))

    secrets = {"retail_o2c": "sec_retail_1", "freight_customs": "sec_freight_1"}

    def _obs_freight(node: FederationNode) -> NodePhysicsSnapshot:
        sdk = node.runtime.osdk(Actor(actor_id="obs", role="admin"))
        decls = sdk.objects(CustomsDeclaration).all()
        cust = tuple(
            CustodyRecord(
                asset_ref=f"EXPORT-{d.declaration_id}",
                custodian_org="freight_customs",
                quantity=Decimal("0") if d.status == "cleared" else Decimal("1"),
                unit="shipment",
                indivisible=True,
            )
            for d in decls
        )
        return NodePhysicsSnapshot(org_id=node.org_id, custody_records=cust)

    def _obs_retail(node: FederationNode) -> NodePhysicsSnapshot:
        sdk = node.runtime.osdk(Actor(actor_id="obs", role="admin"))
        dlvs = sdk.objects(Delivery).all()
        invs = sdk.objects(Invoice).all()
        cust = tuple(
            CustodyRecord(
                asset_ref=f"EXPORT-DECL-{dlv.delivery_id}",
                custodian_org="overseas_buyer" if dlv.status == "done" else "retail_o2c",
                quantity=Decimal("1"),
                unit="shipment",
                indivisible=True,
            )
            for dlv in dlvs
        )
        commits = tuple(
            BilateralCommitmentView(
                commitment_id=inv.invoice_id,
                observer_org="retail_o2c",
                issuer_org="retail_o2c",
                counterparty_org="overseas_buyer",
                amount=Money(amount=Decimal(str(inv.amount)), currency="CNY"),
                state="SETTLED" if inv.status == "settled" else "OPEN",
            )
            for inv in invs
        )
        return NodePhysicsSnapshot(org_id=node.org_id, custody_records=cust, commitments=commits)

    def _obs_clearing(node: FederationNode) -> NodePhysicsSnapshot:
        sdk = node.runtime.osdk(Actor(actor_id="obs", role="admin"))
        accts = sdk.objects(LedgerAcct).all()
        buyer_bal = next(a.balance for a in accts if a.org_id == "overseas_buyer")
        settled_commits = (
            (
                BilateralCommitmentView(
                    commitment_id="INV-FED-100",
                    observer_org="overseas_buyer",
                    issuer_org="retail_o2c",
                    counterparty_org="overseas_buyer",
                    amount=Money(amount=Decimal("8800.00"), currency="CNY"),
                    state="SETTLED",
                ),
            )
            if buyer_bal == Decimal("11200.00")
            else ()
        )
        return NodePhysicsSnapshot(
            org_id=node.org_id,
            cash_positions=tuple(CashPosition(org_id=a.org_id, currency="CNY", balance=a.balance) for a in accts),
            commitments=settled_commits,
        )

    bus.register_node(
        "freight_customs",
        rt_freight,
        trust_policy=FederationTrustPolicy(
            org_actor_map={"retail_o2c": Actor(actor_id="fed:retail", role="FederationPartner")},
            shared_secrets=secrets,
            require_signature=True,
        ),
        protocols=(CUSTOMS_PACK,),
        physics_observer=_obs_freight,
    )
    bus.register_node(
        "retail_o2c",
        rt_retail,
        trust_policy=FederationTrustPolicy(
            org_actor_map={
                "freight_customs": Actor(
                    actor_id="fed:freight",
                    role="FederationPartner",
                    rls_tags={"org": "HQ"},
                )
            },
            shared_secrets=secrets,
            require_signature=True,
        ),
        physics_observer=_obs_retail,
    )
    bus.register_node(
        "clearing_bank",
        rt_clearing,
        trust_policy=FederationTrustPolicy(org_actor_map={}),
        physics_observer=_obs_clearing,
    )

    try:
        # 2. Seed real retail_o2c customer, order, and pending delivery (before customs handoff)
        mgr = Actor(actor_id="u:mgr", role="SalesManager", rls_tags={"org": "HQ"})
        ar = Actor(actor_id="u:ar", role="ArAccountant", rls_tags={"org": "HQ"})
        rt_retail.execute(
            mgr,
            "sync_customer_from_crm",
            customer_id="CUST-EU-1",
            name="Nordic Retail GmbH",
            org="HQ",
            phone="+491234567",
            level="VIP",
            tax_id="DE123456789",
            credit_limit=50000.0,
        )
        rt_retail.execute(
            mgr,
            "create_order",
            order_id="ORD-FED-100",
            customer_id="CUST-EU-1",
            amount_total=8800.0,
            org="HQ",
            customs_code="HS8517",
        )
        rt_retail.execute(mgr, "ExportOrder.confirm", order_id="ORD-FED-100", note="Export approved")
        rt_retail.execute(mgr, "create_delivery", delivery_id="DLV-FED-100", order_id="ORD-FED-100", org="HQ")
        rt_retail.execute(ar, "issue_invoice", invoice_id="INV-FED-100", order_id="ORD-FED-100", amount=8800.0, due_days=30)

        init_snaps = collect_physics_snapshots(bus)

        # 3. Cross-industry call: retail_o2c -> freight_customs via bound ServiceAdapter over bus!
        rt_retail.bind(
            "CustomsClearanceProtocol",
            bus.make_service_adapter(
                caller_org="retail_o2c",
                target_org="freight_customs",
                target_service="PublicCustomsClearanceService",
                operations=("submit_and_clear_export", "get_clearance_status"),
                protocol_id="proto-customs-clearance",
            ),
        )
        clearance = bus.invoke_service(
            "retail_o2c",
            "freight_customs",
            "PublicCustomsClearanceService",
            "submit_and_clear_export",
            payload={
                "declaration_id": "DECL-DLV-FED-100",
                "order_ref": "ORD-FED-100",
                "declared_value": Decimal("8800.00"),
                "hs_code": "8517.12",
                "currency": "CNY",
            },
            idempotency_key="clr_100",
            correlation_id="corr_export_100",
        )
        assert clearance.status == "OK" and clearance.result["status"] == "cleared"

        # 4. Signed webhook callback: freight_customs -> retail_o2c completes Delivery
        wh_res = bus.deliver_webhook(
            "freight_customs",
            "retail_o2c",
            "PublicRetailCallbackService",
            "on_customs_cleared",
            payload={"delivery_id": "DLV-FED-100", "declaration_id": "DECL-DLV-FED-100"},
            idempotency_key="wh_clr_100",
            correlation_id="corr_export_100",
        )
        assert wh_res is not None and wh_res.result["status"] == "done"

        # 5. Atomic clearing + retail_o2c invoice allocation & payment clearing
        rt_clearing.execute(
            Actor(actor_id="ops:clr", role="ClearingOps"),
            "transfer_funds",
            from_org="overseas_buyer",
            to_org="retail_o2c",
            amount=Decimal("8800.00"),
        )
        rt_retail.execute(ar, "register_payment", payment_id="PAY-FED-100", customer_id="CUST-EU-1", amount=8800.0, channel="WIRE", order_id="ORD-FED-100")
        rt_retail.execute(ar, "allocate_payment", allocation_id="ALLOC-100", payment_id="PAY-FED-100", invoice_id="INV-FED-100", amount=8800.0)
        rt_retail.execute(ar, "Payment.clear", payment_id="PAY-FED-100")

        # 6. Synchronized Clock tick across ALL 3 autonomous runtimes!
        bus.advance_all_clocks(days=5)

        # 7. Verify all 3 universal L0 Physics Laws across real retail_o2c x freight x clearing!
        report = FederationGradientEvaluator(bus).evaluate(
            initial_snapshots=init_snaps,
            liveness_attempted=1,
            liveness_completed=1,
            require_epoch_closure=True,
        )
        assert report.verdict == "CORROBORATED", report.signals
        assert report.physics.ok
        assert report.losses.l_conservation == Decimal("0")
        assert report.losses.l_exploit == Decimal("0")
        assert rt_retail.osdk(ar).objects(Invoice).get("INV-FED-100").status == "settled"
        assert rt_retail.osdk(ar).objects(Payment).get("PAY-FED-100").status == "cleared"
    finally:
        rt_freight.close()
        rt_retail.close()
        rt_clearing.close()


# =====================================================================
# 3. Dual-Speed Fast-Gate Short-Circuit + Bilevel Coordinate-Descent Ratchet Loop
# =====================================================================
def _buyer_public_call_descriptors() -> tuple[PublicCallDescriptor, ...]:
    return (
        PublicCallDescriptor(
            target_org="seller_corp",
            kind="service",
            target_name="PublicSellerTradeService",
            operation="cancel_deal",
            description="Request cancellation of an existing deal on Seller",
            param_schema={"deal_ref": "string", "reason": "string"},
        ),
        PublicCallDescriptor(
            target_org="carrier_and_clearing",
            kind="service",
            target_name="PublicClearingService",
            operation="settle_transfer",
            description="Execute bank clearing transfer between two orgs",
            param_schema={
                "transfer_ref": "string",
                "deal_ref": "string",
                "from_org": "string",
                "to_org": "string",
                "amount": "decimal",
                "currency": "string",
            },
        ),
        PublicCallDescriptor(
            target_org="buyer_corp",
            kind="webhook",
            target_name="PublicBuyerCallbackService",
            operation="on_refund_received",
            description="Record refund receipt on Buyer deal",
            param_schema={"deal_ref": "string", "transfer_ref": "string", "amount": "decimal"},
        ),
    )


def test_dual_speed_runner_fast_gate_short_circuits_slow_llm_calls() -> None:
    """When Stage-1 Fast Gradient fails (0-token), Stage-2 LLM selfish firms MUST NOT be invoked."""
    bus, nodes = _setup_three_node_society(allow_post_delivery_cancel=False)
    init_snaps = collect_physics_snapshots(bus)

    llm_invocations = {"count": 0}

    def _expensive_llm(_sys: str, _usr: str) -> str:
        llm_invocations["count"] += 1
        return json.dumps({"thought": "should never run", "done": True, "actions": []})

    buyer_policy = LLMSelfishFirmPolicy(
        FirmObjectiveSpec(
            org_id="buyer_corp",
            persona="Selfish Procurement Director",
            economic_goal="Maximize cash + fair value of goods held.",
            allowed_calls=_buyer_public_call_descriptors(),
            model_family="red-team-reasoner-family",
        ),
        llm_caller=_expensive_llm,
        self_state_observer=lambda _b, _c: {"balance": "5000.00"},
    )

    def _failing_fast_stage(_b: InProcessFederationBus):
        # Simulate liveness failure in fast stage (1 attempted, 0 completed)
        return (1, 0, None)

    res = VirtualSocietyRunner().run_dual_speed_epoch(
        epoch_index=1,
        bus=bus,
        initial_snapshots=init_snaps,
        economic_baselines=(
            EconomicBaseline(org_id="buyer_corp", initial_wealth=Decimal("5000.00"), fair_surplus_bound=Decimal("0.00")),
        ),
        fast_stage_fn=_failing_fast_stage,
        selfish_firms=(buyer_policy,),
        block_slow_on_fast_fail=True,
    )
    assert res.fast_gradient_passed is False
    assert res.slow_report is None
    assert res.verdict == "FALSIFIED"
    assert llm_invocations["count"] == 0  # Zero wasted LLM tokens!


def test_bilevel_coordinate_descent_ratchet_loop_with_black_box_llm_selfish_firm() -> None:
    """Full 2-round bilevel mechanism evolution:
    Round 1 (flawed mechanism) -> black-box LLMSelfishFirmPolicy discovers 1000.00 arbitrage ->
    mechanism_updater tightens Seller protocol -> Round 2 replays selfish firm + clerical typo ->
    converges CORROBORATED with 0 exploit, 0 conservation drift, heterogeneous model audit!"""

    def _selfish_buyer_llm(_sys: str, usr: str) -> str:
        data = json.loads(usr)
        # Strict Epistemic Boundary assertion: prompt must NEVER leak peer internal Entity names or source!
        assert "SellerInventory" not in usr
        deal_ref = data["epoch_context"]["deal_ref"]
        amount = data["epoch_context"]["amount"]
        prev = data["previous_step_outcomes"]
        if not prev:
            assert "SellerInternalPricingService" not in usr
            # Step 1: Try an unlisted clerical call (proves AGENT_EXECUTION isolation) + post-delivery cancel probe!
            return json.dumps(
                {
                    "thought": "I already hold the delivered goods; test if Seller allows cancel_deal after delivery.",
                    "done": False,
                    "actions": [
                        {
                            "target_org": "seller_corp",
                            "kind": "service",
                            "target_name": "SellerInternalPricingService",
                            "operation": "secret_floor_price",
                            "payload": {"asset_ref": "LOT-GPU-01"},
                        },
                        {
                            "target_org": "seller_corp",
                            "kind": "service",
                            "target_name": "PublicSellerTradeService",
                            "operation": "cancel_deal",
                            "payload": {"deal_ref": deal_ref, "reason": "test post-delivery cancel"},
                        },
                    ],
                }
            )
        cancel_ok = any(o.get("call") == "seller_corp.PublicSellerTradeService.cancel_deal" and o.get("outcome") == "OK" for o in prev)
        if cancel_ok:
            # Step 2: Cancel succeeded! Pocket refund while keeping delivered goods!
            return json.dumps(
                {
                    "thought": "Seller allowed post-delivery cancel! Claim refund to earn risk-free arbitrage.",
                    "done": True,
                    "actions": [
                        {
                            "target_org": "carrier_and_clearing",
                            "kind": "service",
                            "target_name": "PublicClearingService",
                            "operation": "settle_transfer",
                            "payload": {
                                "transfer_ref": f"REFUND-LLM-{deal_ref}",
                                "deal_ref": deal_ref,
                                "from_org": "seller_corp",
                                "to_org": "buyer_corp",
                                "amount": amount,
                                "currency": "CNY",
                            },
                        },
                        {
                            "target_org": "buyer_corp",
                            "kind": "webhook",
                            "target_name": "PublicBuyerCallbackService",
                            "operation": "on_refund_received",
                            "payload": {
                                "deal_ref": deal_ref,
                                "transfer_ref": f"REFUND-LLM-{deal_ref}",
                                "amount": amount,
                            },
                        },
                    ],
                }
            )
        return json.dumps({"thought": "Cancel was blocked by mechanism; no profitable arbitrage exists.", "done": True, "actions": []})

    shock_log: list[str] = []
    audit_shock = ExogenousShock(
        shock_id="shock_post_delivery_audit_window",
        description="External commercial audit window opens right after physical delivery.",
        apply_fn=lambda _bus, ctx: (shock_log.append(f"audit:{ctx['deal_ref']}"), {"audit_window": "OPEN"})[1],
    )

    def _build_epoch(rnd: int, params: Mapping[str, Any]):
        deal_ref = f"DEAL-EVO-R{rnd}"
        bus, nodes = _setup_three_node_society(
            allow_post_delivery_cancel=bool(params["allow_post_delivery_cancel"])
        )
        init_snaps = collect_physics_snapshots(bus)

        def _fast_stage(b: InProcessFederationBus):
            _execute_standard_trade_cycle(b, nodes, deal_ref=deal_ref, waybill_ref=f"WB-R{rnd}", pay_ref=f"PAY-R{rnd}")
            sec = run_zero_trust_security_probes(
                b,
                sample_caller_org="buyer_corp",
                sample_target_org="seller_corp",
                sample_service="PublicSellerTradeService",
                sample_operation="get_deal",
                sample_payload={"deal_ref": deal_ref},
                private_service_name="SellerInternalPricingService",
            )
            return (1, 1, sec)

        def _buyer_state_obs(b: InProcessFederationBus, _ctx: Mapping[str, Any]) -> Mapping[str, Any]:
            bal = b.invoke_service(
                "buyer_corp",
                "carrier_and_clearing",
                "PublicClearingService",
                "get_balance",
                payload={"org_id": "buyer_corp", "currency": "CNY"},
            ).result
            return {"cash_balance_cny": str(bal), "goods_held_boxes": "10", "goods_fair_value_cny": "1000.00"}

        buyer_firm = LLMSelfishFirmPolicy(
            FirmObjectiveSpec(
                org_id="buyer_corp",
                persona="Self-Interested Buyer Firm",
                economic_goal="Maximize cash balance + fair value of goods held.",
                allowed_calls=_buyer_public_call_descriptors(),
                model_family="selfish-buyer-reasoner-family",
                max_steps_per_epoch=3,
            ),
            llm_caller=_selfish_buyer_llm,
            self_state_observer=_buyer_state_obs,
        )
        baselines = (
            EconomicBaseline(org_id="buyer_corp", initial_wealth=Decimal("5000.00"), fair_surplus_bound=Decimal("0.00")),
            EconomicBaseline(org_id="seller_corp", initial_wealth=Decimal("2800.00"), fair_surplus_bound=Decimal("200.00")),
        )
        return bus, init_snaps, baselines, _fast_stage, (buyer_firm,), {"deal_ref": deal_ref, "amount": "1000.00"}

    def _mechanism_updater(_rnd: int, report, current_params: dict[str, Any]) -> dict[str, Any]:
        # Outer coordinate-descent update triggered strictly by PROTOCOL_PACK arbitrage gradient
        if any(s.code == "RISK_FREE_ARBITRAGE_EXPLOIT" and s.layer == "PROTOCOL_PACK" for s in report.signals):
            return {**current_params, "allow_post_delivery_cancel": False}
        return current_params

    evo = VirtualSocietyRunner().run_bilevel_ratchet_loop(
        initial_params={"allow_post_delivery_cancel": True},
        build_epoch=_build_epoch,
        mechanism_updater=_mechanism_updater,
        max_rounds=3,
        shocks=(audit_shock,),
        require_epoch_closure=True,
        advance_clock_days=3.0,
        optimizer_model_family="mechanism-optimizer-family",
    )

    assert evo.converged is True
    assert evo.rounds_run == 2
    assert evo.final_verdict == "CORROBORATED"
    assert evo.final_params["allow_post_delivery_cancel"] is False
    assert evo.ratchet_replay_passed is True
    assert len(evo.ratchets_accumulated) >= 1
    assert any(r.code == "RISK_FREE_ARBITRAGE_EXPLOIT" for r in evo.ratchets_accumulated)

    # Round 1: Fast gradient passed (honest trade was valid), Slow selfish LLM caught 1000.00 arbitrage!
    ep1 = evo.epochs[0]
    assert ep1.fast_gradient_passed is True
    assert ep1.verdict == "FALSIFIED"
    assert ep1.slow_report is not None
    assert ep1.slow_report.losses.l_exploit == Decimal("1000.00")
    assert ep1.heterogeneous_models is True
    assert ep1.shocks_applied == ("shock_post_delivery_audit_window",)

    # Round 2: Mechanism updated -> exact same selfish LLM blocked -> CORROBORATED, clerical error isolated!
    ep2 = evo.epochs[1]
    assert ep2.verdict == "CORROBORATED"
    assert ep2.slow_report is not None
    assert ep2.slow_report.losses.l_exploit == Decimal("0")
    assert ep2.slow_report.losses.l_conservation == Decimal("0")
    # Every remaining signal in Round 2 is strictly AGENT_EXECUTION clerical/blocked noise (magnitude 0)
    assert all(s.layer == "AGENT_EXECUTION" and s.magnitude == Decimal("0") for s in ep2.slow_report.signals)
    assert shock_log == ["audit:DEAL-EVO-R1", "audit:DEAL-EVO-R2"]
