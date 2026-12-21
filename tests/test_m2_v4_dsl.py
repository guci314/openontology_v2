"""RFC-0002 (v4) Phase 1 TDD tests: Clean M2 Metamodel.

Verifies:
1. ``Service`` is a first-class M2 citizen (private by default, ``public = True`` or
   explicit ``class Impl(Service, SomeServiceInterface)``).
2. ``Role`` supports ``public = True`` and explicit ``class Desk(Role, SomeAgentInterface)``,
   plus MRO permission merging (``__inherit_permissions__``).
3. Gate 6 compile-time enforcement:
   - ``public Service`` cannot leak internal ``Entity`` or ``Ref[T]`` in params/return types.
   - Explicit ``Service`` / ``Role`` contract realization verifies complete matching ops/skills.
   - Implementing a contract with ``public = False`` is forbidden.
4. External dependencies use ``onto.use(...)`` (with edge-level ``trust`` on ``AgentInterface``),
   zero ``ProvidedPort`` / ``RequiredPort`` / standalone ``@query`` / ``WorkItem.dispatch_mode``.
5. Deterministic projections: ``export_public_openapi()``, ``export_public_agent_cards()``,
   ``export_openapi()``, ``export_agent_cards()``, ``describe()``, ``to_mermaid()``.
6. Gate 1: pure PIM import isolation (zero sqlalchemy / runtime imports).
"""

from __future__ import annotations

import subprocess
import sys
from typing import ClassVar

import pytest

import openontology
from openontology import (
    AgentInterface,
    Entity,
    GovernanceViolationError,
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
    readonly,
    skill,
    sop,
)


class StockView(Value):
    sku: str
    available: int


class ReservationReceipt(Value):
    reservation_id: str
    sku: str
    qty: int


class InventoryContract(ServiceInterface):
    """Direction-agnostic symbolic inventory contract."""

    @op(readonly=True)
    def check_stock(self, sku: str) -> StockView: ...

    @op
    def reserve_stock(self, sku: str, qty: int) -> ReservationReceipt: ...


class SupplyAgent(AgentInterface):
    """Direction- and trust-agnostic connectionist supply contract."""

    protocol = "open-ontology-rea-waist/v1"

    @skill(readonly=True, input_modes=("text",), output_modes=("text",))
    def consult_lead_time(self) -> str:
        """Read-only lead time consultation."""

    @skill(input_modes=("rea_offer",), output_modes=("rea_acceptance", "rea_rejection"))
    def negotiate_quote(self) -> str:
        """Negotiate a purchase quote."""


def test_removed_v3_port_and_query_grime_absent_from_m2() -> None:
    """RFC-0002 cleanly eliminates ProvidedPort, RequiredPort, standalone @query, and WorkItem.dispatch_mode."""
    for removed in (
        "ProvidedPort",
        "RequiredPort",
        "QuerySpec",
        "query",
        "ProvidedCallResult",
        "InteractionMode",
        "PortKind",
        "PortTrust",
        "ProvidedBindingKind",
    ):
        assert not hasattr(openontology, removed), f"{removed} should be removed from M2 exports"

    onto = Ontology("clean_check")
    assert not hasattr(onto, "provide")
    assert not hasattr(onto, "require")
    assert not hasattr(onto, "provided_ports")
    assert not hasattr(onto, "required_ports")
    assert not hasattr(onto, "queries")
    assert "dispatch_mode" not in WorkItem.__oo_fields__
    assert not hasattr(WorkItem, "for_port")
    assert "rls_scope" in WorkItem.__oo_fields__


def test_service_and_role_public_and_explicit_implements_projections() -> None:
    seller = Ontology("seller_corp")

    @seller.entity
    class SkuStock(Entity):
        sku: str = field(primary_key=True)
        tenant_id: str = field(rls_tag=True, index=True)
        available: int = 0

        @action(roles=("WarehouseService",))
        def hold(self, *, qty: int) -> None:
            self.available -= qty

    @seller.service
    class InternalHelperService(Service):
        """Private internal service (public=False by default)."""

        @op(readonly=True)
        def count_skus(self, tx: ReadContext) -> int:
            return len(tx.query(SkuStock))

    @seller.service
    class WarehouseService(Service, InventoryContract):
        """Explicitly implements InventoryContract -> automatically public."""

        @op(readonly=True)
        def check_stock(self, tx: ReadContext, sku: str) -> StockView:
            item = tx.require(SkuStock, sku)
            return StockView(sku=item.sku, available=item.available)

        @op(roles=("ExternalPartner", "SalesDesk"))
        def reserve_stock(self, tx: TxContext, sku: str, qty: int) -> ReservationReceipt:
            item = tx.require(SkuStock, sku)
            item.hold(qty=qty)
            return ReservationReceipt(reservation_id=f"RES-{sku}", sku=sku, qty=qty)

    @seller.service
    class CatalogService(Service):
        """Implicitly public service via public=True (like Java public class)."""

        public = True

        @readonly
        def list_skus(self, tx: ReadContext) -> list[str]:
            return [s.sku for s in tx.query(SkuStock)]

    @seller.role
    class BackOfficeRole(Role):
        """Private internal role."""

        allowed_actions = (SkuStock.hold,)

        @sop(trigger="internal")
        def do_internal(self) -> str:
            """Internal back-office task."""

    @seller.role
    class SalesDesk(Role, SupplyAgent):
        """Explicitly implements SupplyAgent -> automatically public."""

        allowed_actions = (WarehouseService.reserve_stock, WorkItem.complete)

        @sop(implements="consult_lead_time")
        def answer_lead_time(self) -> str:
            """Answer standard lead time."""

        @sop(implements="negotiate_quote")
        def handle_negotiation(self) -> str:
            """Negotiate quote."""

    # Visibility & contract metadata
    assert seller.services["InternalHelperService"].public is False
    assert seller.services["WarehouseService"].public is True
    assert seller.services["WarehouseService"].implements == ("InventoryContract",)
    assert seller.services["CatalogService"].public is True
    assert seller.services["CatalogService"].implements == ()

    assert seller.roles["BackOfficeRole"].public is False
    assert seller.roles["SalesDesk"].public is True
    assert seller.roles["SalesDesk"].implements == ("SupplyAgent",)
    assert seller.roles["SalesDesk"].skill_bindings == {
        "consult_lead_time": "answer_lead_time",
        "negotiate_quote": "handle_negotiation",
    }

    # Mutating Service.@op registered in actions; readonly Service.@op is NOT in actions
    assert "WarehouseService.reserve_stock" in seller.actions
    assert "WarehouseService.check_stock" not in seller.actions
    assert "InternalHelperService.count_skus" not in seller.actions

    # Public OpenAPI exports ONLY public Services (private InternalHelperService excluded)
    pub_oa = seller.export_public_openapi()
    assert "InternalHelperService" not in pub_oa
    assert "WarehouseService" in pub_oa
    assert "CatalogService" in pub_oa
    wh_paths = pub_oa["WarehouseService"]["paths"]
    assert "get" in wh_paths["/WarehouseService/check_stock"]
    assert "post" in wh_paths["/WarehouseService/reserve_stock"]
    assert wh_paths["/WarehouseService/check_stock"]["get"]["x-readonly"] is True

    # Public A2A Agent Cards export ONLY public Roles, ontologyAware=False, NO trust
    pub_cards = seller.export_public_agent_cards()
    assert "BackOfficeRole" not in pub_cards
    assert "SalesDesk" in pub_cards
    card = pub_cards["SalesDesk"]
    assert card["ontologyAware"] is False
    assert "trust" not in card
    assert card["protocol"] == "open-ontology-rea-waist/v1"
    skills_by_name = {sk["name"]: sk for sk in card["skills"]}
    assert skills_by_name["consult_lead_time"]["readOnly"] is True
    assert skills_by_name["negotiate_quote"]["readOnly"] is False

    # Describe & Mermaid stay clean
    desc = seller.describe()
    assert "provided_ports" not in desc
    assert "required_ports" not in desc
    assert "queries" not in desc
    assert "WarehouseService" in desc["services"]
    assert desc["services"]["WarehouseService"]["public"] is True
    assert desc["roles"]["SalesDesk"]["public"] is True
    mm = seller.to_mermaid()
    assert "WarehouseService" in mm["overview"]
    assert "SalesDesk" in mm["overview"]


def test_onto_use_mounts_external_contracts_with_edge_trust() -> None:
    buyer = Ontology("buyer_corp")
    svc_spec = buyer.use(InventoryContract, alias="MainWarehouse")
    ag_spec = buyer.use(SupplyAgent, trust="counterparty", alias="MainSupplier")

    assert svc_spec.name == "InventoryContract"
    assert "MainWarehouse" in buyer.service_interfaces
    assert ag_spec.trust == "counterparty"
    assert "MainSupplier" in buyer.agent_interfaces

    # External dependency cards carry edge trust
    req_cards = buyer.export_agent_cards()
    assert req_cards["MainSupplier"]["trust"] == "counterparty"
    assert buyer.export_public_agent_cards() == {}
    assert buyer.export_public_openapi() == {}

    # Same AgentInterface used as 'organ' in a group HQ ontology
    hq = Ontology("group_hq")
    hq.use(SupplyAgent, trust="organ", alias="SubsidiaryDesk")
    assert hq.export_agent_cards()["SubsidiaryDesk"]["trust"] == "organ"

    # Unified AgentInterface: omitting trust succeeds cleanly (trust=None), while invalid trust still fails
    unified = Ontology("unified_partner")
    u_spec = unified.use(SupplyAgent)
    assert u_spec.trust is None
    assert "trust" not in unified.export_agent_cards()["SupplyAgent"]

    bad = Ontology("invalid_trust")
    with pytest.raises(ValueError, match="trust"):
        bad.use(SupplyAgent, trust="invalid_mode")


def test_gate6_compile_time_public_service_and_role_enforcement() -> None:
    onto = Ontology("gate6_test")

    @onto.entity
    class SecretOrder(Entity):
        order_id: str = field(primary_key=True)
        total: int = 0

    # Gate 6a: public Service CANNOT return an internal Entity
    with pytest.raises(GovernanceViolationError) as exc_ret:
        @onto.service
        class LeakyReturnService(Service):
            public = True

            @op(readonly=True)
            def get_raw(self, tx: ReadContext, order_id: str) -> SecretOrder:
                return tx.require(SecretOrder, order_id)

    assert exc_ret.value.code == "PUBLIC_SERVICE_ENTITY_LEAK"

    # Gate 6b: public Service CANNOT accept Ref[Entity] in params
    with pytest.raises(GovernanceViolationError) as exc_param:
        @onto.service
        class LeakyParamService(Service):
            public = True

            @op(readonly=True)
            def inspect_ref(self, tx: ReadContext, order_id: Ref[SecretOrder]) -> int:
                return 0

    assert exc_param.value.code == "PUBLIC_SERVICE_ENTITY_LEAK"

    # Private Service CAN return internal Entity (same-ontology strong coupling)
    @onto.service
    class PrivateHelper(Service):
        @op(readonly=True)
        def fetch(self, tx: ReadContext, order_id: str) -> SecretOrder:
            return tx.require(SecretOrder, order_id)

    assert PrivateHelper.__name__ in onto.services

    # Gate 6c: explicit implements with missing op fails
    with pytest.raises(GovernanceViolationError) as exc_missing:
        @onto.service
        class IncompleteWarehouse(Service, InventoryContract):
            @op(readonly=True)
            def check_stock(self, tx: ReadContext, sku: str) -> StockView:
                return StockView(sku=sku, available=0)

    assert exc_missing.value.code == "INCOMPLETE_SERVICE_IMPLEMENTATION"

    # Gate 6d: explicit implements with readonly mismatch fails
    with pytest.raises(GovernanceViolationError) as exc_ro:
        @onto.service
        class MismatchedReadonlyWarehouse(Service, InventoryContract):
            @op(readonly=False)  # Contract requires readonly=True!
            def check_stock(self, tx: TxContext, sku: str) -> StockView:
                return StockView(sku=sku, available=0)

            @op
            def reserve_stock(self, tx: TxContext, sku: str, qty: int) -> ReservationReceipt:
                return ReservationReceipt(reservation_id="R", sku=sku, qty=qty)

    assert exc_ro.value.code == "CONTRACT_SIGNATURE_MISMATCH"

    # Gate 6e: explicit implements with public=False fails
    with pytest.raises(GovernanceViolationError) as exc_priv:
        @onto.service
        class PrivateImplWarehouse(Service, InventoryContract):
            public = False

            @op(readonly=True)
            def check_stock(self, tx: ReadContext, sku: str) -> StockView:
                return StockView(sku=sku, available=0)

            @op
            def reserve_stock(self, tx: TxContext, sku: str, qty: int) -> ReservationReceipt:
                return ReservationReceipt(reservation_id="R", sku=sku, qty=qty)

    assert exc_priv.value.code == "CONTRACT_IMPL_MUST_BE_PUBLIC"

    # Gate 6f: Role implementing AgentInterface with missing skill fails
    with pytest.raises(GovernanceViolationError) as exc_role:
        @onto.role
        class IncompleteDesk(Role, SupplyAgent):
            @sop(implements="consult_lead_time")
            def only_one(self) -> str:
                """Only implements one of two skills."""

    assert exc_role.value.code == "INCOMPLETE_AGENT_IMPLEMENTATION"


def test_role_mro_permission_merge_preserved() -> None:
    onto = Ontology("mro_test")

    @onto.entity
    class Ticket(Entity):
        tid: str = field(primary_key=True)
        status: str = "open"

        @action(roles=("BaseAgent",))
        def assign(self) -> None:
            self.status = "assigned"

        @action(roles=("SeniorAgent",))
        def escalate(self) -> None:
            self.status = "escalated"

    @onto.role
    class BaseAgent(Role):
        allowed_actions = (Ticket.assign,)
        can_delegate_to = ("EscalationTeam",)

        @sop(trigger="new ticket")
        def triage(self) -> str:
            """Triage ticket."""

    @onto.role
    class SeniorAgent(BaseAgent):
        allowed_actions = (Ticket.escalate,)
        can_delegate_to = ("VPDesk",)

    @onto.role
    class RestrictedAgent(SeniorAgent):
        __inherit_permissions__ = False
        allowed_actions = (Ticket.assign,)

    senior_spec = onto.roles["SeniorAgent"]
    assert "Ticket.assign" in senior_spec.allowed_actions
    assert "Ticket.escalate" in senior_spec.allowed_actions
    assert senior_spec.can_delegate_to == ("EscalationTeam", "VPDesk")

    restricted_spec = onto.roles["RestrictedAgent"]
    assert restricted_spec.allowed_actions == ("Ticket.assign",)
    assert restricted_spec.can_delegate_to == ()


def test_gate1_pure_pim_zero_sqlalchemy_or_runtime_leakage() -> None:
    code = (
        "import sys, openontology; "
        "assert 'sqlalchemy' not in sys.modules; "
        "assert 'openontology.runtime' not in sys.modules; "
        "assert hasattr(openontology, 'Service'); "
        "print('GATE1_V4_OK')"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert "GATE1_V4_OK" in proc.stdout
