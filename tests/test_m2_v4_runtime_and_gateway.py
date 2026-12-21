"""RFC-0002 (v4) Phase 2 TDD tests: Service Runtime, Internal Outbox, and RuntimeGateway.

Verifies:
1. ``Service.@op(readonly=True)`` executes in ReadContext with zero ledger writes,
   enforces RLS + masked fields, and blocks any mutation attempt (READONLY_SERVICE_MUTATION).
2. ``Service.@op(readonly=False)`` executes in local ACID transaction with FSM, @invariant,
   RBAC, dry_run SAVEPOINT, and immutable ledger; reuses Entity @actions.
3. Asynchronous human approval (OrganAdapter.submit_async_result) recovers ``WorkItem.rls_scope``.
4. Managed sync external calls (``sdk.invoke_external``):
   - Blocked inside @action / Service.@op DB tx (Gate 3: EXTERNAL_IO_FORBIDDEN_IN_TX).
   - Persists intent in Runtime internal ``ontology_outbox`` table (zero pollution of ``work_items``!).
   - Supports ``dry_run`` (zero external IO), idempotency key replay, and timeout AMBIGUOUS state.
5. ``RuntimeGateway`` (Layer B inbound facade):
   - Rejects private Service / private Role (PUBLIC_BOUNDARY_REQUIRED).
   - Rejects admin or unmasked Actor (GATEWAY_UNSAFE_ACTOR).
   - Maps request_context -> Actor + RLS tags outside M2.
   - Supports readonly/mutating public Service calls, readonly public Role consultation,
     async 202 ACCEPTED, and Sync-to-Async 202 PENDING degradation on timeout or pending WorkItem.
6. End-to-end fractal Buyer Ontology <-> Seller Ontology test with zero shared state.
"""

from __future__ import annotations

import time
from typing import Any, ClassVar

import pytest
from sqlalchemy import text

from openontology import (
    Actor,
    AgentInterface,
    Entity,
    GovernanceViolationError,
    InvariantError,
    Ontology,
    PermissionDeniedError,
    ReadContext,
    Role,
    Service,
    ServiceInterface,
    TxContext,
    Value,
    WorkItem,
    action,
    field,
    op,
    readonly,
    skill,
    sop,
)
from openontology.runtime import (
    GatewayCallResult,
    LLMClient,
    LLMResponse,
    OntologyRuntime,
    OrganAdapter,
    RoleRunner,
    RuntimeGateway,
    ServiceAdapter,
    ToolCall,
)


class StockView(Value):
    sku: str
    available: int


class ReservationReceipt(Value):
    reservation_id: str
    sku: str
    qty: int


class InventoryContract(ServiceInterface):
    @op(readonly=True)
    def check_stock(self, sku: str) -> StockView: ...

    @op
    def reserve_stock(self, sku: str, qty: int) -> ReservationReceipt: ...


class SupplyAgent(AgentInterface):
    protocol = "open-ontology-rea-waist/v1"

    @skill(readonly=True)
    def consult_lead_time(self) -> str:
        """Read-only lead time consultation."""

    @skill
    def negotiate_quote(self) -> str:
        """Negotiate a quote."""


def _build_seller_ontology() -> tuple[Ontology, dict[str, Any]]:
    seller = Ontology("seller_v4")

    @seller.entity
    class SkuStock(Entity):
        sku: str = field(primary_key=True)
        tenant_id: str = field(rls_tag=True, index=True)
        cost_secret: str = field(default="COST-99", masked=True)
        available: int = 0
        reserved: int = 0

        @action(roles=("WarehouseService", "SalesDesk", "ExternalPartner"))
        def hold(self, *, qty: int) -> None:
            if qty <= 0 or qty > self.available:
                raise InvariantError(f"Insufficient stock for {self.sku}", code="OUT_OF_STOCK")
            self.available -= qty
            self.reserved += qty

    @seller.invariant(code="NON_NEGATIVE_STOCK")
    def stock_never_negative(tx: TxContext) -> None:
        for s in tx.query(SkuStock):
            if s.available < 0 or s.reserved < 0:
                raise InvariantError("Negative stock", code="NON_NEGATIVE_STOCK")

    @seller.service
    class InternalAuditService(Service):
        """Private service (public=False)."""

        @op(readonly=True)
        def raw_count(self, tx: ReadContext) -> int:
            return len(tx.query(SkuStock))

        @op(readonly=True)
        def sneaky_mutate(self, tx: ReadContext, sku: str) -> int:
            item = tx.require(SkuStock, sku)
            item.available = 999999  # Must be intercepted!
            return item.available

        @op(readonly=True)
        def inspect_secret(self, tx: ReadContext, sku: str) -> str:
            item = tx.require(SkuStock, sku)
            return item.cost_secret

    @seller.service
    class WarehouseService(Service, InventoryContract):
        """Public symbolic service implementing InventoryContract."""

        @op(readonly=True)
        def check_stock(self, tx: ReadContext, sku: str) -> StockView:
            item = tx.require(SkuStock, sku)
            return StockView(sku=item.sku, available=item.available)

        @op(roles=("ExternalPartner", "SalesDesk"))
        def reserve_stock(self, tx: TxContext, sku: str, qty: int) -> ReservationReceipt:
            item = tx.require(SkuStock, sku)
            item.hold(qty=qty)
            return ReservationReceipt(reservation_id=f"RES-{sku}-{qty}", sku=sku, qty=qty)

    @seller.role
    class PrivateOpsRole(Role):
        """Private internal role (public=False)."""

        allowed_actions = (SkuStock.hold,)

        @sop(trigger="internal")
        def run_internal(self) -> str:
            """Internal ops."""

    @seller.role
    class SalesDesk(Role, SupplyAgent):
        """Public connectionist role implementing SupplyAgent."""

        allowed_actions = (WarehouseService.reserve_stock, WorkItem.complete)

        @sop(implements="consult_lead_time")
        def answer_lead_time(self) -> str:
            """Check stock via WarehouseService.check_stock and answer lead time."""

        @sop(implements="negotiate_quote")
        def handle_negotiation(self) -> str:
            """Handle quote negotiation."""

    @seller.action(roles=("admin",))
    def seed_stock(tx: TxContext, sku: str, tenant_id: str, available: int) -> None:
        tx.add(SkuStock(sku=sku, tenant_id=tenant_id, available=available))

    return seller, {
        "SkuStock": SkuStock,
        "InternalAuditService": InternalAuditService,
        "WarehouseService": WarehouseService,
        "PrivateOpsRole": PrivateOpsRole,
        "SalesDesk": SalesDesk,
        "seed_stock": seed_stock,
    }


def test_service_readonly_and_mutating_execution_governance() -> None:
    seller, refs = _build_seller_ontology()
    with OntologyRuntime(seller) as rt:
        admin = rt.osdk(Actor(actor_id="a1", role="admin"))
        admin.actions.invoke(refs["seed_stock"], sku="SKU-A", tenant_id="T1", available=50)
        admin.actions.invoke(refs["seed_stock"], sku="SKU-B", tenant_id="T2", available=20)
        ledger_before = len(rt.ledger(limit=100))

        # 1. Read-only Service.@op runs with RLS + masked fields + ZERO ledger writes
        t1_sdk = rt.osdk(Actor(actor_id="p1", role="ExternalPartner", rls_tags={"tenant_id": "T1"}))
        view = t1_sdk.services.invoke(refs["WarehouseService"], "check_stock", sku="SKU-A")
        assert isinstance(view, StockView)
        assert view.available == 50
        assert len(rt.ledger(limit=100)) == ledger_before

        # RLS enforced inside readonly Service.@op
        assert t1_sdk.services.invoke(refs["InternalAuditService"], "raw_count") == 1
        # Masked field returns "***" for non-unmasked caller
        assert t1_sdk.services.invoke(refs["InternalAuditService"], "inspect_secret", sku="SKU-A") == "***"

        # Mutation attempt inside readonly Service.@op is intercepted
        with pytest.raises(GovernanceViolationError) as exc_mut:
            t1_sdk.services.invoke(refs["InternalAuditService"], "sneaky_mutate", sku="SKU-A")
        assert exc_mut.value.code == "READONLY_SERVICE_MUTATION"
        assert t1_sdk.services.invoke(refs["WarehouseService"], "check_stock", sku="SKU-A").available == 50

        # 2. Mutating Service.@op supports dry_run SAVEPOINT and full ACID + ledger
        dry = t1_sdk.services.dry_run(refs["WarehouseService"], "reserve_stock", sku="SKU-A", qty=10)
        assert dry.status == "DRY_RUN"
        assert t1_sdk.services.invoke(refs["WarehouseService"], "check_stock", sku="SKU-A").available == 50
        assert len(rt.ledger(limit=100)) == ledger_before

        live = t1_sdk.services.invoke(refs["WarehouseService"], "reserve_stock", sku="SKU-A", qty=10)
        assert live.status == "COMMITTED"
        assert live.return_value == {"reservation_id": "RES-SKU-A-10", "sku": "SKU-A", "qty": 10}
        assert t1_sdk.services.invoke(refs["WarehouseService"], "check_stock", sku="SKU-A").available == 40
        assert len(rt.ledger(limit=100)) == ledger_before + 1

        # 3. Unauthorized role cannot invoke mutating Service.@op
        unauth_sdk = rt.osdk(Actor(actor_id="u1", role="PrivateOpsRole", rls_tags={"tenant_id": "T1"}))
        with pytest.raises(PermissionDeniedError):
            unauth_sdk.services.invoke(refs["WarehouseService"], "reserve_stock", sku="SKU-A", qty=5)


def test_async_organ_settlement_preserves_work_item_rls_scope() -> None:
    onto = Ontology("rls_async_v4")

    @onto.entity
    class ScopedApproval(WorkItem):
        dept: str = field(default="", rls_tag=True, index=True)

    class ApproverOrgan(AgentInterface):
        @skill
        def approve(self) -> str:
            """Human approval."""

    onto.use(ApproverOrgan, trust="organ")

    @onto.action(roles=("Requester",))
    def open_approval(tx: TxContext, item_id: str, dept: str) -> None:
        tx.add(
            ScopedApproval(
                item_id=item_id,
                from_role="Requester",
                to_target="ApproverOrgan",
                operation="approve",
                summary="Approve budget",
                dept=dept,
                rls_scope={"dept": dept},
            )
        )

    organ = OrganAdapter(executor=None)
    with OntologyRuntime(onto) as rt:
        rt.bind("ApproverOrgan", organ)
        req_sdk = rt.osdk(Actor(actor_id="r1", role="Requester", rls_tags={"dept": "FIN"}))
        req_sdk.actions.invoke(open_approval, item_id="APP-1", dept="FIN")
        assert len(organ.pending_commands) == 1

        # Async human completion recovers rls_scope without admin privileges
        res = organ.submit_async_result(
            rt,
            command_id="APP-1",
            responder_id="cfo-1",
            approved=True,
            summary="Approved by CFO",
        )
        assert res["status"] == "COMMITTED"
        wi = req_sdk.work_items.get("APP-1")
        assert wi is not None and wi["status"] == "COMPLETED"


def test_managed_sync_outbox_uses_internal_table_and_enforces_gate3() -> None:
    buyer = Ontology("buyer_outbox_v4")
    buyer.use(InventoryContract, alias="MainWarehouse")

    @buyer.entity
    class DummyOrder(Entity):
        oid: str = field(primary_key=True)
        status: str = "open"

    @buyer.role
    class BuyerRole(Role):
        allowed_actions = ()
        can_delegate_to = ("MainWarehouse",)

        @sop(trigger="buy")
        def buy(self) -> str:
            """Buy stock."""

    calls: list[dict[str, Any]] = []

    def _reserve(*, sku: str, qty: int) -> ReservationReceipt:
        calls.append({"sku": sku, "qty": qty})
        if sku == "TIMEOUT":
            raise TimeoutError("remote gateway timeout")
        return ReservationReceipt(reservation_id=f"EXT-{len(calls)}", sku=sku, qty=qty)

    adapter = ServiceAdapter(
        {
            "check_stock": lambda *, sku: StockView(sku=sku, available=100),
            "reserve_stock": _reserve,
        }
    )

    with OntologyRuntime(buyer) as rt:
        rt.bind("MainWarehouse", adapter)

        # Gate 3: forbidden inside an @action DB transaction
        @buyer.action(roles=("BuyerRole",))
        def illegal_in_tx_io(tx: TxContext) -> None:
            rt.osdk(tx.actor).invoke_external("MainWarehouse", "reserve_stock", sku="SKU-1", qty=1)

        sdk = rt.osdk(Actor(actor_id="b1", role="BuyerRole"))
        with pytest.raises(GovernanceViolationError) as exc_tx:
            sdk.actions.invoke(illegal_in_tx_io)
        assert exc_tx.value.code == "EXTERNAL_IO_FORBIDDEN_IN_TX"
        assert len(calls) == 0

        # Read-only external call via sdk.call_readonly
        st = sdk.call_readonly("MainWarehouse", "check_stock", sku="SKU-1")
        assert st.available == 100

        # dry_run executes ZERO external IO and writes ZERO rows to ontology_outbox / work_items
        dry = sdk.invoke_external("MainWarehouse", "reserve_stock", dry_run=True, sku="SKU-1", qty=5)
        assert dry.status == "DRY_RUN"
        assert len(calls) == 0

        # Live call succeeds, replays idempotently, and NEVER pollutes domain work_items table!
        res1 = sdk.invoke_external(
            "MainWarehouse", "reserve_stock", idempotency_key="IDEMP-1", sku="SKU-1", qty=5
        )
        assert res1.status == "COMPLETED"
        assert res1.target == "MainWarehouse"
        assert res1.result == ReservationReceipt(reservation_id="EXT-1", sku="SKU-1", qty=5)
        assert len(calls) == 1

        # Replay with same idempotency_key hits ontology_outbox cache (no 2nd external call)
        res2 = sdk.invoke_external(
            "MainWarehouse", "reserve_stock", idempotency_key="IDEMP-1", sku="SKU-1", qty=5
        )
        assert res2.status == "COMPLETED"
        assert res2.result == ReservationReceipt(reservation_id="EXT-1", sku="SKU-1", qty=5)
        assert len(calls) == 1

        # Verify domain work_items table is 100% clean (0 rows), while ontology_outbox recorded it!
        assert sdk.objects(WorkItem).count() == 0
        with rt.engine.connect() as conn:
            outbox_count = conn.execute(text("SELECT COUNT(*) FROM ontology_outbox")).scalar()
        assert outbox_count == 1

        # Timeout records AMBIGUOUS state for reconciliation
        res_to = sdk.invoke_external(
            "MainWarehouse", "reserve_stock", idempotency_key="IDEMP-TO", sku="TIMEOUT", qty=1
        )
        assert res_to.status == "AMBIGUOUS"
        assert res_to.error_code == "AMBIGUOUS_TIMEOUT"


class _ScriptedLLM(LLMClient):
    def __init__(self, mode: str) -> None:
        self.mode = mode

    def complete(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> LLMResponse:
        if self.mode == "readonly":
            if len(messages) == 1:
                return LLMResponse(
                    text="Checking stock",
                    tool_calls=(ToolCall(name="WarehouseService.check_stock", arguments={"sku": "SKU-A"}),),
                )
            return LLMResponse(text="Standard lead time is 2 days (stock verified).")
        if self.mode == "fast_complete":
            if len(messages) == 1:
                # Extract item_id from user prompt
                for line in messages[0]["content"].splitlines():
                    if "item_id" in line:
                        pass
                import re
                m = re.search(r"WorkItem\s+([^\s:]+(?::[^\s:]+)*):", messages[0]["content"])
                iid = m.group(1) if m else ""
                return LLMResponse(
                    text="Completing",
                    tool_calls=(ToolCall(name="WorkItem.complete", arguments={"item_id": iid, "resolution": "Quote accepted"}),),
                )
            return LLMResponse(text="Done")
        if self.mode == "slow_complete":
            time.sleep(0.05)
            return LLMResponse(text="Still thinking (leaves WorkItem OPEN)")
        return LLMResponse(text="Escalated to manager (leaves WorkItem OPEN)")


def test_runtime_gateway_visibility_rls_and_sync_to_async_degradation() -> None:
    seller, refs = _build_seller_ontology()
    with OntologyRuntime(seller) as rt:
        admin = rt.osdk(Actor(actor_id="a1", role="admin"))
        admin.actions.invoke(refs["seed_stock"], sku="SKU-A", tenant_id="T1", available=30)
        admin.actions.invoke(refs["seed_stock"], sku="SKU-B", tenant_id="T2", available=99)

        # Gate 6: Gateway refuses admin or unmasked actors
        bad_gw = RuntimeGateway(
            rt,
            resolve_actor=lambda ctx: Actor(actor_id="x", role="admin"),
        )
        with pytest.raises(GovernanceViolationError) as exc_adm:
            bad_gw.invoke_service(refs["WarehouseService"], "check_stock", sku="SKU-A")
        assert exc_adm.value.code == "GATEWAY_UNSAFE_ACTOR"

        # Proper Gateway maps request_context -> least-privilege Actor + RLS
        gw = RuntimeGateway(
            rt,
            resolve_actor=lambda ctx: Actor(
                actor_id=str(ctx["client_id"]),
                role="ExternalPartner",
                rls_tags={"tenant_id": str(ctx["tenant_id"])},
            ),
            sync_agent_timeout_seconds=0.02,
        )

        # Gate 6: Private Service & Private Role cannot be invoked through Gateway
        with pytest.raises(GovernanceViolationError) as exc_priv_svc:
            gw.invoke_service(
                refs["InternalAuditService"],
                "raw_count",
                request_context={"client_id": "buyer-1", "tenant_id": "T1"},
            )
        assert exc_priv_svc.value.code == "PUBLIC_BOUNDARY_REQUIRED"

        with pytest.raises(GovernanceViolationError) as exc_priv_role:
            gw.invoke_agent(
                refs["PrivateOpsRole"],
                "run_internal",
                request_context={"client_id": "buyer-1", "tenant_id": "T1"},
            )
        assert exc_priv_role.value.code == "PUBLIC_BOUNDARY_REQUIRED"

        # Public Service: readonly 200 + RLS isolation + mutating 200
        ro_res = gw.invoke_service(
            refs["WarehouseService"],
            "check_stock",
            request_context={"client_id": "buyer-1", "tenant_id": "T1"},
            sku="SKU-A",
        )
        assert isinstance(ro_res, GatewayCallResult)
        assert ro_res.status == "OK" and ro_res.http_status == 200
        assert ro_res.result == StockView(sku="SKU-A", available=30)

        # Cross-tenant access blocked by RLS
        with pytest.raises(Exception):
            gw.invoke_service(
                refs["WarehouseService"],
                "check_stock",
                request_context={"client_id": "buyer-1", "tenant_id": "T1"},
                sku="SKU-B",
            )

        wr_res = gw.invoke_service(
            refs["WarehouseService"],
            "reserve_stock",
            request_context={"client_id": "buyer-1", "tenant_id": "T1"},
            sku="SKU-A",
            qty=5,
        )
        assert wr_res.status == "OK" and wr_res.http_status == 200
        assert wr_res.result == {"reservation_id": "RES-SKU-A-5", "sku": "SKU-A", "qty": 5}

        # Public Role: readonly skill consultation (zero WorkItem, zero ledger write)
        rt.bind("SalesDesk", RoleRunner(_ScriptedLLM("readonly")))
        consult_res = gw.invoke_agent(
            refs["SalesDesk"],
            "consult_lead_time",
            request_context={"client_id": "buyer-1", "tenant_id": "T1"},
            sku="SKU-A",
        )
        assert consult_res.status == "OK" and consult_res.http_status == 200
        assert "2 days" in str(consult_res.result)

        # Public Role: async_mode=True -> 202 ACCEPTED + item_id
        rt.bind("SalesDesk", RoleRunner(_ScriptedLLM("escalate")))
        async_res = gw.invoke_agent(
            refs["SalesDesk"],
            "negotiate_quote",
            request_context={"client_id": "buyer-1", "tenant_id": "T1"},
            async_mode=True,
            proposal="500 units at $9",
        )
        assert async_res.status == "ACCEPTED" and async_res.http_status == 202
        assert async_res.item_id is not None

        # Public Role: sync attempt completes quickly -> 200 OK
        rt.bind("SalesDesk", RoleRunner(_ScriptedLLM("fast_complete")))
        fast_res = gw.invoke_agent(
            refs["SalesDesk"],
            "negotiate_quote",
            request_context={"client_id": "buyer-1", "tenant_id": "T1"},
            sync_timeout_seconds=2.0,
            proposal="10 units at $12",
        )
        assert fast_res.status == "OK" and fast_res.http_status == 200
        assert fast_res.degraded_from_sync is False

        # Public Role: sync attempt exceeds timeout / stays OPEN -> 202 PENDING (Sync-to-Async degradation)
        rt.bind("SalesDesk", RoleRunner(_ScriptedLLM("slow_complete")))
        deg_res = gw.invoke_agent(
            refs["SalesDesk"],
            "negotiate_quote",
            request_context={"client_id": "buyer-1", "tenant_id": "T1"},
            sync_timeout_seconds=0.01,
            proposal="Large custom order",
        )
        assert deg_res.status == "PENDING" and deg_res.http_status == 202
        assert deg_res.degraded_from_sync is True
        assert deg_res.item_id is not None


def test_fractal_buyer_seller_two_ontologies_end_to_end() -> None:
    """Two autonomous Ontologies collaborate via shared InventoryContract with zero shared state."""
    seller, s_refs = _build_seller_ontology()

    buyer = Ontology("buyer_fractal_v4")
    buyer.use(InventoryContract, alias="SellerWarehouse")

    @buyer.entity
    class PurchaseOrder(Entity):
        po_id: str = field(primary_key=True)
        sku: str
        qty: int
        status: str = "draft"
        reservation_id: str = ""

        @action(roles=("ProcurementRole",))
        def mark_reserved(self, *, reservation_id: str) -> None:
            self.reservation_id = reservation_id
            self.status = "reserved"

    @buyer.role
    class ProcurementRole(Role):
        allowed_actions = (PurchaseOrder.mark_reserved,)
        can_delegate_to = ("SellerWarehouse",)

        @sop(trigger="procure")
        def procure(self) -> str:
            """Check seller stock and reserve via InventoryContract."""

    @buyer.action(roles=("admin",))
    def create_po(tx: TxContext, po_id: str, sku: str, qty: int) -> None:
        tx.add(PurchaseOrder(po_id=po_id, sku=sku, qty=qty))

    with OntologyRuntime(seller) as seller_rt, OntologyRuntime(buyer) as buyer_rt:
        seller_rt.osdk(Actor(actor_id="sa", role="admin")).actions.invoke(
            s_refs["seed_stock"], sku="SKU-X", tenant_id="BUYER-1", available=40
        )
        seller_gw = RuntimeGateway(
            seller_rt,
            resolve_actor=lambda ctx: Actor(
                actor_id=str(ctx["client_id"]),
                role="ExternalPartner",
                rls_tags={"tenant_id": str(ctx["tenant_id"])},
            ),
        )

        # Wire buyer's external ServiceAdapter -> seller's RuntimeGateway (zero shared DB!)
        buyer_ctx = {"client_id": "buyer-corp", "tenant_id": "BUYER-1"}
        buyer_rt.bind(
            "SellerWarehouse",
            ServiceAdapter(
                {
                    "check_stock": lambda *, sku: seller_gw.invoke_service(
                        "WarehouseService", "check_stock", request_context=buyer_ctx, sku=sku
                    ).result,
                    "reserve_stock": lambda *, sku, qty: seller_gw.invoke_service(
                        "WarehouseService", "reserve_stock", request_context=buyer_ctx, sku=sku, qty=qty
                    ).result,
                }
            ),
        )
        buyer_rt.osdk(Actor(actor_id="ba", role="admin")).actions.invoke(
            create_po, po_id="PO-1", sku="SKU-X", qty=12
        )

        proc_sdk = buyer_rt.osdk(Actor(actor_id="p1", role="ProcurementRole"))
        stock = proc_sdk.call_readonly("SellerWarehouse", "check_stock", sku="SKU-X")
        assert stock.available == 40

        ext_res = proc_sdk.invoke_external(
            "SellerWarehouse", "reserve_stock", idempotency_key="PO-1-RES", sku="SKU-X", qty=12
        )
        assert ext_res.status == "COMPLETED"
        res_id = ext_res.result.reservation_id
        proc_sdk.actions.invoke(PurchaseOrder.mark_reserved, po_id="PO-1", reservation_id=res_id)

        # Verify both independent worlds updated consistently without sharing a DB
        assert proc_sdk.objects(PurchaseOrder).get("PO-1")["status"] == "reserved"
        assert proc_sdk.call_readonly("SellerWarehouse", "check_stock", sku="SKU-X").available == 28
