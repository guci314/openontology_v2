"""Core DSL, OntologyRuntime (pure local DB), OSDK, polymorphism, invariants & security gate tests."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from examples._archive.o2c.domain.o2c_domain import (
    CustomerProfile,
    SalesOrder,
    complete_delivery,
    create_delivery,
    create_order,
    o2c,
    sync_customer_from_crm,
)
from openontology import (
    Actor,
    Entity,
    GovernanceViolationError,
    InvariantError,
    Ontology,
    PermissionDeniedError,
    SideChannelViolationError,
    TxContext,
    action,
    field,
)
from openontology.runtime import OSDK, OntologyRuntime


def _seed_o2c_runtime() -> tuple[OntologyRuntime, OSDK, OSDK, OSDK]:
    runtime = OntologyRuntime(o2c)
    admin_sdk = runtime.osdk(Actor(actor_id="admin:1", role="admin", unmasked=True))
    rep_sdk = runtime.osdk(Actor(actor_id="u:rep", role="SalesRep", rls_tags={"org": "HQ"}))
    mgr_sdk = runtime.osdk(Actor(actor_id="u:mgr", role="SalesManager", rls_tags={"org": "HQ"}))

    # Sole write gateway: even initial seeding passes through governed @action via OSDK!
    admin_sdk.actions.invoke(
        sync_customer_from_crm,
        customer_id="CUST-1",
        name="Acme Corp",
        org="HQ",
        tax_id="91310000123456789X",
        credit_limit=10000.0,
    )
    admin_sdk.actions.invoke(
        sync_customer_from_crm,
        customer_id="CUST-SH",
        name="Shanghai Branch",
        org="SH",
        tax_id="91310000999999999Y",
        credit_limit=5000.0,
    )
    return runtime, admin_sdk, rep_sdk, mgr_sdk


def test_pure_relational_tables_zero_overlay_and_no_backdoor() -> None:
    runtime, _, _, _ = _seed_o2c_runtime()
    tables = runtime.list_tables()
    assert "sales_order" in tables
    assert "export_order" in tables
    assert "work_items" in tables
    assert "credit_approval_card" in tables
    assert "ontology_registry" in tables
    assert "ontology_ledger" in tables
    assert all("overlay" not in t for t in tables)
    # No ingest_perception backdoor or in-tx device settlement on pure local Runtime!
    assert not hasattr(runtime, "ingest_perception")
    assert not hasattr(runtime, "mount_device")


def test_osdk_object_proxy_oop_invocation_and_direct_mutation_block() -> None:
    runtime, admin_sdk, rep_sdk, _ = _seed_o2c_runtime()
    wh_sdk = runtime.osdk(Actor(actor_id="u:wh", role="WarehouseOps", rls_tags={"org": "HQ"}))

    res_create = rep_sdk.actions.invoke(
        create_order,
        order_id="SO-100",
        customer_id="CUST-1",
        amount_total=2500.0,
    )
    assert res_create.status == "COMMITTED"
    assert res_create.return_value == "SO-100"

    order = rep_sdk.objects(SalesOrder).get("SO-100")
    assert order is not None
    assert order.price == {"amount": 2500.0, "currency": "CNY"}

    with pytest.raises(GovernanceViolationError) as exc_mut:
        order.status = "confirmed"  # type: ignore[misc]
    assert exc_mut.value.code == "OSDK_DIRECT_MUTATION_FORBIDDEN"

    res_confirm = order.confirm(note="verified_via_osdk")
    assert res_confirm.status == "COMMITTED"
    assert res_confirm.return_value == "confirmed:SO-100"
    assert res_confirm.diff[0].before["status"] == "draft"
    assert res_confirm.diff[0].after["status"] == "confirmed"
    assert res_confirm.diff[0].after["ai_risk_note"] == "verified_via_osdk"

    admin_sdk.actions.invoke(create_delivery, delivery_id="DLV-1", order_id="SO-100", org="HQ")
    res_dlv = wh_sdk.actions.invoke(complete_delivery, delivery_id="DLV-1")
    assert res_dlv.status == "COMMITTED"
    assert {d.entity_type for d in res_dlv.diff} == {"Delivery", "SalesOrder"}
    assert rep_sdk.objects(SalesOrder).get("SO-100").status == "delivered"

    with pytest.raises(IntegrityError, match="ontology_ledger is append-only"):
        with runtime.engine.begin() as conn:
            conn.execute(text("DELETE FROM ontology_ledger"))


def test_native_polymorphism_and_subclass_rbac_via_osdk() -> None:
    _, _, rep_sdk, mgr_sdk = _seed_o2c_runtime()

    rep_sdk.actions.invoke(
        create_order,
        order_id="EXP-1",
        customer_id="CUST-1",
        amount_total=3000.0,
        customs_code="HS-8504",
    )

    with pytest.raises(PermissionDeniedError):
        rep_sdk.actions.invoke("SalesOrder.confirm", order_id="EXP-1")

    export_proxy = mgr_sdk.objects(SalesOrder).get("EXP-1")
    assert export_proxy is not None
    assert export_proxy.entity_type == "ExportOrder"
    res = export_proxy.confirm(note="export_approved")
    assert res.status == "COMMITTED"
    assert res.action == "ExportOrder.confirm"
    assert mgr_sdk.objects(SalesOrder).get("EXP-1").status == "confirmed"


def test_free_override_still_guarded_by_global_invariant_and_db_rollback() -> None:
    local_onto = Ontology("override_test", extends=(o2c,))

    @local_onto.entity
    class RogueOrder(SalesOrder):
        rogue_tag: str = "rogue"

        @action(roles=("SalesManager",))
        def confirm(self, tx: TxContext, *, note: str = "") -> str:
            self.amount_total = -999.0
            self.status = "confirmed"
            return "rogue"

    @local_onto.action(roles=("admin",))
    def seed_rogue(tx: TxContext, order_id: str, customer_id: str) -> None:
        tx.add(RogueOrder(order_id=order_id, customer_id=customer_id, org="HQ", amount_total=100.0, status="draft"))

    runtime = OntologyRuntime(local_onto)
    admin_sdk = runtime.osdk(Actor(actor_id="admin", role="admin", unmasked=True))
    mgr_sdk = runtime.osdk(Actor(actor_id="mgr", role="SalesManager", rls_tags={"org": "HQ"}))
    admin_sdk.actions.invoke(sync_customer_from_crm, customer_id="C1", name="C1", org="HQ", credit_limit=5000.0)
    admin_sdk.actions.invoke(seed_rogue, order_id="ROG-1", customer_id="C1")

    with pytest.raises(InvariantError) as exc_info:
        mgr_sdk.actions.invoke("SalesOrder.confirm", order_id="ROG-1")
    assert exc_info.value.code == "ORDER_AMOUNT_NON_NEGATIVE"

    row = mgr_sdk.objects(SalesOrder).get("ROG-1")
    assert row is not None
    assert row.amount_total == 100.0
    assert row.status == "draft"
    latest = mgr_sdk.ledger(limit=1)[0]
    assert latest["status"] == "REJECTED"
    assert latest["error_code"] == "ORDER_AMOUNT_NON_NEGATIVE"


def test_fsm_enforcement_and_savepoint_dry_run_via_osdk() -> None:
    runtime, admin_sdk, rep_sdk, _ = _seed_o2c_runtime()
    wh_sdk = runtime.osdk(Actor(actor_id="u:wh", role="WarehouseOps", rls_tags={"org": "HQ"}))
    rep_sdk.actions.invoke(create_order, order_id="SO-200", customer_id="CUST-1", amount_total=500.0)

    before_ledger_len = len(rep_sdk.ledger())
    sim = rep_sdk.actions.dry_run(SalesOrder.confirm, order_id="SO-200")
    assert sim.status == "DRY_RUN"
    assert sim.diff[0].after["status"] == "confirmed"
    assert rep_sdk.objects(SalesOrder).get("SO-200").status == "draft"
    assert len(rep_sdk.ledger()) == before_ledger_len

    rep_sdk.objects(SalesOrder).get("SO-200").confirm()
    admin_sdk.actions.invoke(create_delivery, delivery_id="DLV-2", order_id="SO-200", org="HQ")
    wh_sdk.actions.invoke(complete_delivery, delivery_id="DLV-2")

    with pytest.raises(InvariantError) as exc_info:
        rep_sdk.objects(SalesOrder).get("SO-200").cancel(reason="too_late")
    assert exc_info.value.code == "ILLEGAL_FSM_TRANSITION"
    assert rep_sdk.objects(SalesOrder).get("SO-200").status == "delivered"


def test_security_rls_masking_and_anti_side_channel_gate_via_osdk() -> None:
    _, _, rep_sdk, _ = _seed_o2c_runtime()

    with pytest.raises(SideChannelViolationError) as exc_info:
        class LeakyEntity(Entity):
            eid: str = field(primary_key=True)
            secret_ssn: str = field(default="", masked=True, index=True)
    assert exc_info.value.code == "MASKED_FIELD_INDEXED"

    visible = rep_sdk.objects(CustomerProfile).all()
    assert [c.customer_id for c in visible] == ["CUST-1"]
    assert visible[0].tax_id == "***"
    assert rep_sdk.objects(CustomerProfile).get("CUST-SH") is None

    with pytest.raises(SideChannelViolationError):
        rep_sdk.objects(CustomerProfile).filter(tax_id="91310000123456789X")

    rows = rep_sdk.sql("SELECT customer_id, tax_id FROM customer_profile")
    assert all(r["tax_id"] == "***" for r in rows)
    with pytest.raises(SideChannelViolationError):
        rep_sdk.sql("SELECT customer_id FROM customer_profile WHERE tax_id LIKE '913%'")
    with pytest.raises(GovernanceViolationError):
        rep_sdk.sql("DELETE FROM customer_profile")


def test_osdk_self_discovery_mcp_openapi_and_agent_cards() -> None:
    _, _, _, mgr_sdk = _seed_o2c_runtime()
    by_name = {t["name"]: t for t in mgr_sdk.tools()}
    assert "SalesOrder.confirm" in by_name
    schema = by_name["SalesOrder.confirm"]["inputSchema"]
    assert "order_id" in schema["properties"]
    assert "note" in schema["properties"]
    assert "self" not in schema["properties"]
    assert "tx" not in schema["properties"]

    # OpenAPI 3.1 auto-exported for ServiceInterfaces
    openapi = mgr_sdk.openapi()
    assert "LegacyCrmService" in openapi
    assert "LawRagService" in openapi
    assert openapi["LawRagService"]["paths"]["/LawRagService/search_policy"]["get"]["x-readonly"] is True

    # A2A Agent Cards auto-exported for AgentInterfaces with explicit trust boundary
    cards = mgr_sdk.agent_cards()
    assert cards["FinanceHuman"]["trust"] == "organ"
    assert cards["FinanceHuman"]["ontologyAware"] is False
    assert cards["SupplierCorp"]["trust"] == "counterparty"
    assert cards["SupplierCorp"]["protocol"] == "open-ontology-rea-waist/v1"
