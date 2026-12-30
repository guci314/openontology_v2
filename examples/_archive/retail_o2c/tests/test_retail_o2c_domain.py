"""Deterministic domain tests for ``examples._archive.retail_o2c.domain.retail_o2c_domain`` (Retail Order-to-Cash).

Coverage:
* 2x2 monotonic extension of the O2C base brain (no base concept redefined);
* governed happy path: customer -> order -> confirm -> invoice -> payment -> allocation -> cleared;
* Feishu approval collaboration as an explicit M1 ``RetailApprovalCard(WorkItem)``:
  credit override, large discount, large return refund, reject path;
* Clock-driven overdue receivables scan (idempotent dunning WorkItems);
* legacy CRM boundary: base ``sync_customer_from_crm`` / ``update_phone`` payload contract kept,
  new ``LegacyCrmOrderService.push_order_status`` pushed only through WorkItems;
* negative cases: over-credit, over-allocation (both wings), RBAC denial, FSM traps,
  RLS isolation and invariant drift protection.
"""

from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

# Make this test file importable no matter whether the checkout is the canonical v2 repo
# or a byte-identical staging copy (the module under test is a pure namespace-package sibling).
_ROOT = Path(__file__).resolve().parents[4]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest

from examples._archive.o2c.domain.o2c_domain import CustomerProfile, SalesOrder, create_order, sync_customer_from_crm
from examples._archive.retail_o2c.domain.retail_o2c_domain import (
    DISCOUNT_APPROVAL_THRESHOLD,
    RETURN_APPROVAL_THRESHOLD,
    Invoice,
    Payment,
    PaymentAllocation,
    RetailApprovalCard,
    RetailStore,
    SalesReturn,
    allocate_payment,
    apply_discount,
    create_return,
    issue_invoice,
    open_retail_store,
    register_payment,
    request_credit_override_approval,
    request_discount_approval,
    request_refund_approval,
    retail,
    scan_overdue_invoices,
)
from openontology import Actor, InvariantError, Ontology, PermissionDeniedError
from openontology.runtime import OSDK, OntologyRuntime

ORG = {"org": "HQ"}


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------
def _new_runtime() -> tuple[OntologyRuntime, OSDK, OSDK, OSDK, OSDK, OSDK]:
    """Build an isolated in-memory retail world with two seeded customers."""
    runtime = OntologyRuntime(retail)
    admin = runtime.osdk(Actor(actor_id="admin:1", role="admin", unmasked=True))
    accountant = runtime.osdk(Actor(actor_id="u:ar", role="ArAccountant", rls_tags=ORG))
    manager = runtime.osdk(Actor(actor_id="u:mgr", role="RetailStoreManager", rls_tags=ORG))
    rep = runtime.osdk(Actor(actor_id="u:rep", role="SalesRep", rls_tags=ORG))
    feishu = runtime.osdk(Actor(actor_id="organ:feishu", role="FeishuApprovalBot", rls_tags=ORG))
    clock = runtime.osdk(Actor(actor_id="clock:daemon", role="ClockDaemon", rls_tags=ORG))

    # Sole write gateway: seeding also goes through the governed base CRM sync action.
    admin.actions.invoke(
        sync_customer_from_crm,
        customer_id="CUST-1",
        name="Acme Retail",
        org="HQ",
        credit_limit=10000.0,
    )
    admin.actions.invoke(
        sync_customer_from_crm,
        customer_id="CUST-2",
        name="Other Retail",
        org="HQ",
        credit_limit=10000.0,
    )
    return runtime, admin, accountant, manager, rep, feishu, clock


def _confirmed_order(
    manager: OSDK,
    order_id: str = "RO-1",
    amount: float = 3000.0,
    customer_id: str = "CUST-1",
) -> None:
    manager.actions.invoke(create_order, order_id=order_id, customer_id=customer_id, amount_total=amount)
    manager.actions.invoke("SalesOrder.confirm", order_id=order_id)


def _issued_invoice(
    accountant: OSDK,
    order_id: str,
    invoice_id: str,
    amount: float = 0.0,
    due_days: int = 30,
) -> None:
    accountant.actions.invoke(
        issue_invoice,
        invoice_id=invoice_id,
        order_id=order_id,
        amount=amount,
        due_days=due_days,
    )


# ---------------------------------------------------------------------------
# 1. 2x2 matrix & monotonic extension
# ---------------------------------------------------------------------------
def test_retail_extends_base_o2c_monotonically_with_single_ontology_instance() -> None:
    import examples._archive.retail_o2c.domain.retail_o2c_domain as module

    # Builder MCP `_find_ontology` contract: exactly one Ontology instance in the namespace.
    ontologies = [v for v in vars(module).values() if isinstance(v, Ontology)]
    assert ontologies == [retail]
    assert retail.name == "retail_o2c"

    # Base quadrant is reused verbatim (no redefinition, only extension).
    for base_name in (
        "CustomerProfile",
        "SalesOrder",
        "ExportOrder",
        "Delivery",
        "CreditApprovalCard",
        "WorkItem",
    ):
        assert base_name in retail.entities, f"base entity {base_name} lost"
    for new_name in (
        "RetailStore",
        "Invoice",
        "Payment",
        "PaymentAllocation",
        "SalesReturn",
        "RetailApprovalCard",
    ):
        assert new_name in retail.entities, f"retail entity {new_name} missing"

    # Base actions preserved intact.
    assert "sync_customer_from_crm" in retail.actions
    assert "CustomerProfile.update_phone" in retail.actions
    assert "create_order" in retail.actions

    # Internal roles (CNS connectionist) + their natural-language SOPs.
    assert {"ArAccountant", "RetailStoreManager", "SalesRep", "SalesManager"} <= set(retail.roles)
    assert retail.roles["ArAccountant"].sops and retail.roles["RetailStoreManager"].sops

    # Peripheral symbolic: single side-effecting CRM order op, plus inherited read-only RAG.
    crm_openapi = retail.service_interfaces["LegacyCrmOrderService"].to_openapi()
    crm_paths = crm_openapi["paths"]
    assert list(crm_paths) == ["/LegacyCrmOrderService/push_order_status"]
    push_op = crm_paths["/LegacyCrmOrderService/push_order_status"]["post"]
    assert push_op["x-readonly"] is False
    # Real-CRM locator metadata must be part of the exported OpenAPI input schema.
    push_input = push_op["requestBody"]["content"]["application/json"]["schema"]
    assert {"order_id", "status", "changes", "customer_id", "amount_total"} <= set(push_input["properties"])
    assert push_input["required"] == ["order_id", "status", "changes"]

    # Legacy CRM invoice/payment sync contract (two side-effecting ops, OpenAPI 3.1).
    inv_paths = retail.service_interfaces["LegacyCrmInvoiceService"].to_openapi()["paths"]
    assert set(inv_paths) == {
        "/LegacyCrmInvoiceService/push_invoice",
        "/LegacyCrmInvoiceService/push_payment",
    }
    assert all(p["post"]["x-readonly"] is False for p in inv_paths.values())
    push_invoice_schema = inv_paths["/LegacyCrmInvoiceService/push_invoice"]["post"]["requestBody"]["content"][
        "application/json"
    ]["schema"]
    assert set(push_invoice_schema["properties"]) == {
        "invoice_id",
        "order_id",
        "customer_id",
        "amount",
        "paid_amount",
        "status",
        "due_date",
        "currency",
    }
    assert push_invoice_schema["required"] == [
        "invoice_id",
        "order_id",
        "customer_id",
        "amount",
        "paid_amount",
        "status",
    ]
    push_payment_schema = inv_paths["/LegacyCrmInvoiceService/push_payment"]["post"]["requestBody"]["content"][
        "application/json"
    ]["schema"]
    assert set(push_payment_schema["properties"]) == {
        "payment_id",
        "invoice_id",
        "customer_id",
        "amount",
        "allocation_id",
        "channel",
        "payment_date",
    }
    assert push_payment_schema["required"] == ["payment_id", "invoice_id", "customer_id", "amount"]
    assert retail.service_interfaces["LawRagService"].operations["search_policy"].readonly is True

    # Peripheral connectionist: explicit trust boundary for the Feishu approval organ.
    card = retail.agent_interfaces["FeishuApprovalBot"].to_agent_card()
    assert card["trust"] == "organ"
    assert card["protocol"] == "human/feishu"
    assert card["ontologyAware"] is False
    assert [sk["name"] for sk in card["skills"]] == ["review_retail_approval"]


def test_role_grants_only_reference_declared_actions() -> None:
    for role_name, role_spec in retail.roles.items():
        for action_name in role_spec.allowed_actions:
            assert action_name in retail.actions, f"{role_name} grants undeclared action {action_name!r}"
    # The retail actions that are deliberately restricted must not be granted to base roles.
    restricted = {
        "issue_invoice": "ArAccountant",
        "allocate_payment": "ArAccountant",
        "apply_discount": "RetailStoreManager",
        "scan_overdue_invoices": "ArAccountant",
    }
    for action_name, allowed_role in restricted.items():
        spec = retail.actions[action_name]
        assert allowed_role in spec.roles or "ClockDaemon" in spec.roles
        rep_grants = retail.roles["SalesRep"].allowed_actions
        assert action_name not in rep_grants


# ---------------------------------------------------------------------------
# 2. Governed happy path: order -> invoice -> payment -> allocation -> cleared
# ---------------------------------------------------------------------------
def test_positive_invoice_payment_allocation_settlement_flow() -> None:
    _runtime, admin, accountant, manager, _rep, _feishu, _clock = _new_runtime()

    manager.actions.invoke(open_retail_store, store_id="S-01", name="Acme 南京路店", org="HQ")
    store = admin.objects(RetailStore).get("S-01")
    assert store is not None and store.region == "" and store.channel == "OFFLINE"

    _confirmed_order(manager, "RO-1", 3000.0)
    assert manager.objects(SalesOrder).get("RO-1").status == "confirmed"

    # Invoice issue also enqueues a legacy-CRM write-back intent (never an in-tx IO call).
    accountant.actions.invoke(
        issue_invoice,
        invoice_id="INV-1",
        order_id="RO-1",
        due_days=30,
        sync_work_item_id="WI-CRM-ISSUE-1",
        crm_invoice_work_item_id="WI-CRM-INVOICE-1",
    )
    invoice = accountant.objects(Invoice).get("INV-1")
    assert invoice is not None and invoice.status == "issued" and invoice.amount == 3000.0
    assert invoice.due_date == (date.today() + timedelta(days=30)).isoformat()
    crm_issue = admin.work_items.get("WI-CRM-ISSUE-1")
    assert crm_issue is not None
    assert crm_issue.to_target == "LegacyCrmOrderService"
    assert crm_issue.operation == "push_order_status"
    assert crm_issue.payload["order_id"] == "RO-1"
    # Real-CRM locator metadata: the adapter needs account_id / total_amount.
    assert crm_issue.payload["customer_id"] == "CUST-1"
    assert crm_issue.payload["amount_total"] == 3000.0
    assert crm_issue.payload["changes"]["invoice_status"] == "issued"

    # Invoice -> real CRM invoice table write-back intent (Post-Commit push only).
    crm_invoice = admin.work_items.get("WI-CRM-INVOICE-1")
    assert crm_invoice is not None
    assert crm_invoice.to_target == "LegacyCrmInvoiceService"
    assert crm_invoice.operation == "push_invoice"
    assert crm_invoice.payload == {
        "invoice_id": "INV-1",
        "order_id": "RO-1",
        "customer_id": "CUST-1",
        "amount": 3000.0,
        "paid_amount": 0.0,
        "status": "issued",
        "due_date": (date.today() + timedelta(days=30)).isoformat(),
        "currency": "CNY",
    }

    accountant.actions.invoke(
        register_payment,
        payment_id="PAY-1",
        customer_id="CUST-1",
        amount=3000.0,
        channel="BANK",
    )
    assert accountant.objects(Payment).get("PAY-1").status == "received"

    # Clearing before allocation is denied (FSM+business guard, not silent).
    with pytest.raises(InvariantError) as exc_clear:
        accountant.actions.invoke("Payment.clear", payment_id="PAY-1")
    assert exc_clear.value.code == "PAYMENT_NOT_ALLOCATED"

    accountant.actions.invoke(
        allocate_payment,
        allocation_id="ALLOC-1",
        payment_id="PAY-1",
        invoice_id="INV-1",
        amount=3000.0,
        sync_work_item_id="WI-CRM-SETTLED-1",
        crm_payment_work_item_id="WI-CRM-PAYMENT-1",
    )
    allocation = accountant.objects(PaymentAllocation).get("ALLOC-1")
    assert allocation is not None and allocation.amount == 3000.0
    settled = accountant.objects(Invoice).get("INV-1")
    assert settled.status == "settled" and settled.paid_amount == 3000.0
    allocated = accountant.objects(Payment).get("PAY-1")
    assert allocated.status == "allocated" and allocated.allocated_amount == 3000.0

    accountant.actions.invoke("Payment.clear", payment_id="PAY-1")
    assert accountant.objects(Payment).get("PAY-1").status == "cleared"
    crm_settled = admin.work_items.get("WI-CRM-SETTLED-1")
    assert crm_settled.payload["changes"]["invoice_status"] == "settled"
    assert crm_settled.payload["customer_id"] == "CUST-1"
    assert crm_settled.payload["amount_total"] == 3000.0

    # Allocation -> real CRM payment table write-back intent.
    crm_payment = admin.work_items.get("WI-CRM-PAYMENT-1")
    assert crm_payment is not None
    assert crm_payment.to_target == "LegacyCrmInvoiceService"
    assert crm_payment.operation == "push_payment"
    assert crm_payment.payload == {
        "payment_id": "PAY-1",
        "invoice_id": "INV-1",
        "customer_id": "CUST-1",
        "amount": 3000.0,
        "allocation_id": "ALLOC-1",
        "channel": "BANK",
        "payment_date": date.today().isoformat(),
    }

    # Every write left a COMMITTED append-only ledger entry.
    latest = [row for row in admin.ledger(limit=20) if row["action_name"] == "Payment.clear"]
    assert latest and latest[0]["status"] == "COMMITTED"


# ---------------------------------------------------------------------------
# 3. Legacy CRM contract preservation (base O2C payload shape reused untouched)
# ---------------------------------------------------------------------------
def test_base_crm_sync_and_update_phone_payload_contract_is_preserved() -> None:
    runtime, admin, _accountant, _manager, _rep, _feishu, _clock = _new_runtime()
    sales_manager = runtime.osdk(Actor(actor_id="u:sm", role="SalesManager", rls_tags=ORG))

    sales_manager.actions.invoke(
        CustomerProfile.update_phone,
        customer_id="CUST-1",
        new_phone="13800000000",
        sync_work_item_id="WI-CRM-PHONE-1",
    )
    phone_item = admin.work_items.get("WI-CRM-PHONE-1")
    assert phone_item is not None
    assert phone_item.to_target == "LegacyCrmService"
    assert phone_item.operation == "patch_account"
    # BidirectionalSyncAdapter contract: expected_before / changes must stay intact.
    assert phone_item.payload["customer_id"] == "CUST-1"
    assert phone_item.payload["expected_before"] == {"phone": ""}
    assert phone_item.payload["changes"] == {"phone": "13800000000"}


# ---------------------------------------------------------------------------
# 4. Feishu approval: over-credit order needs an explicit M1 approval card
# ---------------------------------------------------------------------------
def test_over_credit_order_needs_feishu_approval_card() -> None:
    _runtime, _admin, accountant, manager, _rep, feishu, _clock = _new_runtime()

    manager.actions.invoke(create_order, order_id="RO-CR-1", customer_id="CUST-1", amount_total=20000.0)
    with pytest.raises(InvariantError) as exc_credit:
        manager.actions.invoke("SalesOrder.confirm", order_id="RO-CR-1")
    assert exc_credit.value.code == "CREDIT_LIMIT_EXCEEDED"

    manager.actions.invoke(
        request_credit_override_approval,
        card_id="CARD-CR-1",
        order_id="RO-CR-1",
        summary="信用超额 20000 审批",
    )
    card = accountant.objects(RetailApprovalCard).get("CARD-CR-1")
    assert card is not None
    assert card.approval_type == "credit_override"
    assert card.status == "OPEN"
    assert card.to_target == "FeishuApprovalBot"
    assert card.operation == "review_retail_approval"

    # Feishu human clicks "approve": the ONLY write-back path is the governed action.
    feishu.actions.invoke(
        RetailApprovalCard.apply_approval_decision,
        item_id="CARD-CR-1",
        decision="approved",
        comment="同意临时提额",
    )
    confirmed = manager.objects(SalesOrder).get("RO-CR-1")
    assert confirmed.status == "confirmed"
    assert manager.objects(CustomerProfile).get("CUST-1").credit_limit == 20000.0
    assert accountant.objects(RetailApprovalCard).get("CARD-CR-1").status == "COMPLETED"

    # Rejected branch: no business mutation, card terminates as REJECTED.
    manager.actions.invoke(create_order, order_id="RO-CR-2", customer_id="CUST-1", amount_total=30000.0)
    manager.actions.invoke(request_credit_override_approval, card_id="CARD-CR-2", order_id="RO-CR-2")
    feishu.actions.invoke(
        RetailApprovalCard.apply_approval_decision,
        item_id="CARD-CR-2",
        decision="rejected",
        comment="额度不足",
    )
    assert manager.objects(SalesOrder).get("RO-CR-2").status == "draft"
    assert accountant.objects(RetailApprovalCard).get("CARD-CR-2").status == "REJECTED"


# ---------------------------------------------------------------------------
# 5. Discount authority threshold + double-decision / FSM protection
# ---------------------------------------------------------------------------
def test_discount_threshold_and_approval_card_double_decision_protection() -> None:
    _runtime, _admin, accountant, manager, _rep, feishu, _clock = _new_runtime()
    _confirmed_order(manager, "RO-D-1", 2000.0)

    # Within manager authority: applied directly by the manager's governed action.
    manager.actions.invoke(apply_discount, order_id="RO-D-1", amount=200.0)
    assert manager.objects(SalesOrder).get("RO-D-1").amount_total == 1800.0

    # Above authority: direct discount is refused, Feishu card required.
    with pytest.raises(InvariantError) as exc_direct:
        manager.actions.invoke(apply_discount, order_id="RO-D-1", amount=DISCOUNT_APPROVAL_THRESHOLD + 300.0)
    assert exc_direct.value.code == "DISCOUNT_REQUIRES_APPROVAL"

    manager.actions.invoke(
        request_discount_approval,
        card_id="CARD-D-1",
        order_id="RO-D-1",
        amount=800.0,
    )
    feishu.actions.invoke(
        RetailApprovalCard.apply_approval_decision,
        item_id="CARD-D-1",
        decision="approved",
        comment="大额折扣批准",
    )
    assert manager.objects(SalesOrder).get("RO-D-1").amount_total == 1000.0

    # Double decision on a closed card must never double-apply the discount.
    with pytest.raises(InvariantError) as exc_closed:
        feishu.actions.invoke(
            RetailApprovalCard.apply_approval_decision,
            item_id="CARD-D-1",
            decision="approved",
        )
    assert exc_closed.value.code == "APPROVAL_CARD_ALREADY_CLOSED"
    assert manager.objects(SalesOrder).get("RO-D-1").amount_total == 1000.0


def test_illegal_fsm_transition_when_reviving_rejected_approval_card() -> None:
    _runtime, _admin, accountant, manager, _rep, feishu, _clock = _new_runtime()
    _confirmed_order(manager, "RO-FSM-1", 2000.0)
    manager.actions.invoke(request_discount_approval, card_id="CARD-FSM-1", order_id="RO-FSM-1", amount=600.0)
    feishu.actions.invoke(
        RetailApprovalCard.apply_approval_decision,
        item_id="CARD-FSM-1",
        decision="rejected",
        comment="折扣过大",
    )
    assert accountant.objects(RetailApprovalCard).get("CARD-FSM-1").status == "REJECTED"

    # REJECTED is a WorkItem terminal state: reviving it violates the M2 FSM gate.
    with pytest.raises(InvariantError) as exc_fsm:
        feishu.actions.invoke(
            RetailApprovalCard.apply_approval_decision,
            item_id="CARD-FSM-1",
            decision="approved",
        )
    assert exc_fsm.value.code == "ILLEGAL_FSM_TRANSITION"
    # Whole transaction rolled back: order untouched, card still REJECTED.
    assert manager.objects(SalesOrder).get("RO-FSM-1").amount_total == 2000.0
    assert accountant.objects(RetailApprovalCard).get("CARD-FSM-1").status == "REJECTED"


# ---------------------------------------------------------------------------
# 6. Return flow: small return direct, large return requires Feishu approval
# ---------------------------------------------------------------------------
def test_return_flow_small_direct_and_large_via_feishu_card() -> None:
    _runtime, _admin, accountant, manager, _rep, feishu, _clock = _new_runtime()
    _confirmed_order(manager, "RO-R-1", 3000.0)

    # Small return within manager authority.
    manager.actions.invoke(create_return, return_id="RET-S", order_id="RO-R-1", amount=300.0)
    manager.actions.invoke("SalesReturn.approve", return_id="RET-S")
    accountant.actions.invoke("SalesReturn.close", return_id="RET-S")
    assert accountant.objects(SalesReturn).get("RET-S").status == "closed"

    # Large return is blocked until an approved Feishu card exists.
    manager.actions.invoke(create_return, return_id="RET-L", order_id="RO-R-1", amount=RETURN_APPROVAL_THRESHOLD + 700.0)
    with pytest.raises(InvariantError) as exc_ret:
        manager.actions.invoke("SalesReturn.approve", return_id="RET-L")
    assert exc_ret.value.code == "RETURN_APPROVAL_REQUIRED"

    manager.actions.invoke(request_refund_approval, card_id="CARD-R-1", return_id="RET-L")
    card = accountant.objects(RetailApprovalCard).get("CARD-R-1")
    assert card.approval_type == "refund" and card.return_id == "RET-L"

    feishu.actions.invoke(
        RetailApprovalCard.apply_approval_decision,
        item_id="CARD-R-1",
        decision="approved",
        comment="同意退款",
    )
    # The governed decision itself wrote the return back to APPROVED.
    assert accountant.objects(SalesReturn).get("RET-L").status == "approved"
    accountant.actions.invoke("SalesReturn.mark_credited", return_id="RET-L")
    assert accountant.objects(SalesReturn).get("RET-L").status == "credited"


# ---------------------------------------------------------------------------
# 7. Allocation guards: both wings, customer mismatch, zero amount
# ---------------------------------------------------------------------------
def test_allocation_guards_reject_overallocation_and_mismatch() -> None:
    _runtime, _admin, accountant, manager, _rep, _feishu, _clock = _new_runtime()

    _confirmed_order(manager, "RO-G-1", 1000.0)
    _issued_invoice(accountant, "RO-G-1", "INV-G-1", amount=1000.0)
    accountant.actions.invoke(register_payment, payment_id="PAY-G-1", customer_id="CUST-1", amount=5000.0)

    # Wing 1: allocation larger than the payment remaining balance.
    with pytest.raises(InvariantError) as exc_pay:
        accountant.actions.invoke(
            allocate_payment,
            allocation_id="ALLOC-BAD-1",
            payment_id="PAY-G-1",
            invoice_id="INV-G-1",
            amount=5001.0,
        )
    assert exc_pay.value.code == "ALLOCATION_EXCEEDS_PAYMENT_BALANCE"

    # Wing 2: allocation larger than the invoice open balance.
    with pytest.raises(InvariantError) as exc_inv:
        accountant.actions.invoke(
            allocate_payment,
            allocation_id="ALLOC-BAD-2",
            payment_id="PAY-G-1",
            invoice_id="INV-G-1",
            amount=1200.0,
        )
    assert exc_inv.value.code == "ALLOCATION_EXCEEDS_INVOICE_BALANCE"

    # Cross-customer netting is refused.
    accountant.actions.invoke(register_payment, payment_id="PAY-G-2", customer_id="CUST-2", amount=1000.0)
    with pytest.raises(InvariantError) as exc_mix:
        accountant.actions.invoke(
            allocate_payment,
            allocation_id="ALLOC-BAD-3",
            payment_id="PAY-G-2",
            invoice_id="INV-G-1",
            amount=10.0,
        )
    assert exc_mix.value.code == "ALLOCATION_CUSTOMER_MISMATCH"

    # Zero amount is refused.
    with pytest.raises(InvariantError) as exc_zero:
        accountant.actions.invoke(
            allocate_payment,
            allocation_id="ALLOC-BAD-4",
            payment_id="PAY-G-1",
            invoice_id="INV-G-1",
            amount=0.0,
        )
    assert exc_zero.value.code == "ALLOCATION_AMOUNT_POSITIVE"

    # A partially allocated payment cannot be cleared; every successful allocation
    # also enqueues a CRM payment push carrying this allocation's amount.
    accountant.actions.invoke(
        allocate_payment,
        allocation_id="ALLOC-OK-1",
        payment_id="PAY-G-1",
        invoice_id="INV-G-1",
        amount=400.0,
        crm_payment_work_item_id="WI-CRM-PARTIAL-1",
    )
    crm_partial = _admin.work_items.get("WI-CRM-PARTIAL-1")
    assert crm_partial is not None
    assert crm_partial.to_target == "LegacyCrmInvoiceService"
    assert crm_partial.operation == "push_payment"
    assert crm_partial.payload["invoice_id"] == "INV-G-1"
    assert crm_partial.payload["payment_id"] == "PAY-G-1"
    assert crm_partial.payload["customer_id"] == "CUST-1"
    assert crm_partial.payload["amount"] == 400.0
    assert crm_partial.payload["allocation_id"] == "ALLOC-OK-1"
    assert crm_partial.payload["channel"] == "BANK"
    with pytest.raises(InvariantError) as exc_partial:
        accountant.actions.invoke("Payment.clear", payment_id="PAY-G-1")
    assert exc_partial.value.code == "PAYMENT_NOT_ALLOCATED"


# ---------------------------------------------------------------------------
# 8. Clock-driven receivables: overdue scan emits idempotent dunning WorkItems
# ---------------------------------------------------------------------------
def test_clock_driven_overdue_scan_emits_idempotent_dunning_work_items() -> None:
    runtime, admin, accountant, manager, _rep, _feishu, clock = _new_runtime()
    assert retail.actions["scan_overdue_invoices"].roles == ("ClockDaemon", "ArAccountant")

    _confirmed_order(manager, "RO-OD-1", 800.0)
    _issued_invoice(accountant, "RO-OD-1", "INV-OD-1", amount=800.0, due_days=0)
    future = date.today() + timedelta(days=1)

    scan = clock.actions.invoke(scan_overdue_invoices, as_of=future)
    assert scan.status == "COMMITTED"
    assert scan.return_value == 1
    dunning = admin.work_items.open(to_target="ArAccountant")
    assert len(dunning) == 1
    assert dunning[0].operation == "dunning"
    assert dunning[0].from_role == "ClockDaemon"
    assert dunning[0].payload["invoice_id"] == "INV-OD-1"
    assert dunning[0].payload["open_amount"] == 800.0

    # Idempotent: re-running the same scan period never duplicates the dunning WorkItem.
    assert clock.actions.invoke(scan_overdue_invoices, as_of=future).return_value == 0
    # ArAccountant closes the dunning item through the same governed OSDK gate.
    accountant.actions.invoke("WorkItem.complete", item_id=dunning[0].item_id, resolution="已电话催收")

    # Real Clock wiring (zero polling): a recurring job invokes the governed action.
    _confirmed_order(manager, "RO-OD-2", 600.0)
    _issued_invoice(accountant, "RO-OD-2", "INV-OD-2", amount=600.0, due_days=0)
    runtime.clock.schedule_every(
        timedelta(days=1),
        actor=Actor(actor_id="clock:daemon", role="ClockDaemon", rls_tags=ORG),
        action="scan_overdue_invoices",
        as_of=future,
    )
    results = runtime.clock.advance_to(runtime.clock.now + timedelta(days=1))
    assert len(results) == 1
    assert results[0].status == "COMMITTED"
    assert results[0].return_value == 1  # only the still-open INV-OD-2 gets a new dunning item


# ---------------------------------------------------------------------------
# 9. RBAC: the OSDK actor boundary denies out-of-role writes
# ---------------------------------------------------------------------------
def test_rbac_denies_out_of_role_retail_writes() -> None:
    _runtime, _admin, accountant, manager, rep, feishu, _clock = _new_runtime()
    _confirmed_order(manager, "RO-P-1", 500.0)

    with pytest.raises(PermissionDeniedError):
        rep.actions.invoke(issue_invoice, invoice_id="INV-P-1", order_id="RO-P-1")
    with pytest.raises(PermissionDeniedError):
        feishu.actions.invoke(issue_invoice, invoice_id="INV-P-1", order_id="RO-P-1")
    with pytest.raises(PermissionDeniedError):
        manager.actions.invoke(
            allocate_payment,
            allocation_id="ALLOC-P-1",
            payment_id="PAY-P-1",
            invoice_id="INV-P-1",
            amount=1.0,
        )
    with pytest.raises(PermissionDeniedError):
        rep.actions.invoke("scan_overdue_invoices")

    # RLS: an HQ-scoped actor can never read another org's customer row.
    _runtime.osdk(Actor(actor_id="admin:2", role="admin", unmasked=True)).actions.invoke(
        sync_customer_from_crm,
        customer_id="CUST-SH",
        name="Shanghai Branch",
        org="SH",
    )
    assert manager.objects(CustomerProfile).get("CUST-SH") is None
    assert [c.customer_id for c in manager.objects(CustomerProfile).all()] == ["CUST-1", "CUST-2"]
