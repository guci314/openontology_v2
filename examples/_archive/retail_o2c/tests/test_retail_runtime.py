"""Deterministic AI-FDE acceptance tests for the retail O2C Runtime assembly.

Everything here is offline & deterministic: fake legacy systems are in-memory, the Role LLM is a
scripted stub, and Clock time is advanced explicitly. Tests cover:

1. Zero-gap wiring (every Role / ServiceInterface / AgentInterface bound, correct adapter types,
   strict organ-vs-counterparty trust boundary, one adapter instance per organ).
2. Zero-overlay bidirectional legacy-CRM customer sync: Crosswalk, heterogeneous field codec,
   echo suppression idempotence, CAS conflict protection, Observe-Before-Retry reconciliation.
3. Feishu approval organ: Post-Commit WorkItem auto-push -> pending card -> human decision ->
   governed ``RetailApprovalCard.apply_approval_decision`` write-back (never a direct mutation).
4. Generic ``OrganAdapter.submit_async_result`` async human回填 path (plain WorkItem).
5. Clock-driven AR aging: recurring ``scan_overdue_invoices`` + one-shot dunning job, whose
   dunning WorkItem is pushed to the ArAccountant RoleRunner with ZERO polling.
6. AI-FDE acceptance via the very same deterministic functions the 5 FDE MCP tools call.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest

from examples._archive.o2c.domain.o2c_domain import CustomerProfile, SalesManager, SalesOrder
from examples._archive.retail_o2c.domain.retail_o2c_domain import Payment, RetailApprovalCard
from examples._archive.retail_o2c.runtime.retail_runtime import (
    CLOCK_SCAN_ACTION,
    LEGACY_CRM_SAMPLE_ROWS,
    FeishuOrganAdapter,
    _LegacyCrmInvoiceMirror,
    _LegacyCrmMirror,
    _LegacyCrmOrderMirror,
    build_runtime,
)
from openontology import Actor, GovernanceViolationError
from openontology.mcp import fde_tools
from openontology.mcp.builder_tools import ScenarioStep
from openontology.runtime import (
    BidirectionalSyncAdapter,
    CounterpartyAdapter,
    OrganAdapter,
    ServiceAdapter,
)

_ADMIN = Actor(actor_id="admin", role="admin", unmasked=True)


def _sdk(runtime: Any, role: str, *, org: str = "HQ") -> Any:
    return runtime.osdk(Actor(actor_id=f"u:{role.lower()}", role=role, rls_tags={"org": org}))


def _adapter_sdk(runtime: Any, role: str) -> Any:
    return runtime.osdk(Actor(actor_id=f"adapter:{role}", role=role, rls_tags={"org": "HQ"}, unmasked=True))


# ---------------------------------------------------------------------------
# 1. Zero-gap wiring, adapter types & trust boundary
# ---------------------------------------------------------------------------
def test_wiring_zero_gap_and_adapter_types() -> None:
    runtime = build_runtime()

    assert runtime.unbound_targets() == {
        "roles": [],
        "service_interfaces": [],
        "agent_interfaces": [],
    }
    wiring = runtime.verify_wiring()
    assert wiring["ok"] is True
    assert wiring["bound_roles"] == ["ArAccountant", "RetailStoreManager", "SalesManager", "SalesRep"]
    assert wiring["bound_services"] == [
        "LawRagService",
        "LegacyCrmInvoiceService",
        "LegacyCrmOrderService",
        "LegacyCrmService",
    ]
    assert wiring["bound_agents"] == ["FeishuApprovalBot", "FinanceHuman", "SupplierCorp"]

    assert isinstance(runtime.get_binding("LegacyCrmService"), BidirectionalSyncAdapter)
    assert isinstance(runtime.get_binding("LegacyCrmOrderService"), ServiceAdapter)
    assert isinstance(runtime.get_binding("LawRagService"), ServiceAdapter)

    finance_human = runtime.get_binding("FinanceHuman")
    feishu_bot = runtime.get_binding("FeishuApprovalBot")
    assert isinstance(finance_human, OrganAdapter) and isinstance(feishu_bot, OrganAdapter)
    # One adapter INSTANCE per organ: a shared instance would overwrite the attached AgentInterfaceSpec.
    assert finance_human is not feishu_bot
    assert finance_human.channel == "feishu" and feishu_bot.channel == "feishu"
    assert isinstance(runtime.get_binding("SupplierCorp"), CounterpartyAdapter)

    # Gate 4: organ AgentInterface can never be bound to a zero-trust counterparty adapter.
    with pytest.raises(GovernanceViolationError) as exc_info:
        runtime.bind("SupplierCorp", OrganAdapter())
    assert exc_info.value.code == "TRUST_BOUNDARY_MISMATCH"

    # The brain is read-only from the body: proxies forbid direct mutation.
    _sdk(runtime, "SalesManager").actions.invoke(
        "sync_customer_from_crm", customer_id="CUST-RLS", name="Acme", org="HQ"
    )
    with pytest.raises(GovernanceViolationError):
        _sdk(runtime, "SalesManager").objects(CustomerProfile).get("CUST-RLS").phone = "hacked"


# ---------------------------------------------------------------------------
# 2. Legacy CRM customer master: uplink delta / downlink CAS / echo suppression
# ---------------------------------------------------------------------------
def test_legacy_crm_bidirectional_sync_echo_suppression_and_cas() -> None:
    mirror = _LegacyCrmMirror(LEGACY_CRM_SAMPLE_ROWS)
    runtime = build_runtime(crm_mirror=mirror)
    adapter = runtime.get_binding("LegacyCrmService")
    admin = runtime.osdk(_ADMIN)
    manager = _sdk(runtime, "SalesManager")

    # A. Uplink (legacy CRM -> brain) via governed @action only.
    first = adapter.sync_from_external(runtime, list(mirror.rows.values()), external_id_field="acct_id")
    assert first.pushed_to_brain == 2
    customer = manager.objects(CustomerProfile).get("CUST-101")
    assert customer is not None
    assert customer.phone == "13811112222"  # heterogeneous codec: "138-1111-2222" -> digits
    assert customer.level == "GOLD"  # tier_code 1 -> GOLD
    assert customer.credit_limit == 20000.0  # initial_credit -> credit_limit

    # Brain-owned field must never be clobbered by a later CRM uplink.
    admin.actions.invoke("sync_customer_from_crm", customer_id="CUST-101", ai_churn_risk=0.82)
    mirror.write("101", {"tier_code": 3})
    second = adapter.sync_from_external(runtime, list(mirror.rows.values()), external_id_field="acct_id")
    assert second.deltas == {"CUST-101": {"level": "BRONZE"}}
    customer = manager.objects(CustomerProfile).get("CUST-101")
    assert customer.credit_limit == 20000.0 and customer.ai_churn_risk == 0.82

    # B. Downlink (brain -> legacy CRM) is a Post-Commit WorkItem, NOT in-tx network IO.
    manager.objects(CustomerProfile).get("CUST-101").update_phone(
        new_phone="13911112222", sync_work_item_id="WI-CRM-SYNC-1"
    )
    assert mirror.read("101")["phone_num"] == "13911112222"
    sync_wi = _adapter_sdk(runtime, "CrmSyncBot").work_items.get("WI-CRM-SYNC-1")
    assert sync_wi is not None and sync_wi.status == "COMPLETED"

    # C. Echo suppression: the CRM echo of our own write is skipped (no ping-pong loop).
    echo = adapter.sync_from_external(runtime, list(mirror.rows.values()), external_id_field="acct_id")
    assert echo.pushed_to_brain == 0
    assert echo.skipped_echo_or_unchanged == 2

    # D. CAS: someone edits the legacy CRM behind the brain's back -> conflict, CRM never clobbered.
    mirror.write("101", {"phone_num": "13999998888"})
    manager.objects(CustomerProfile).get("CUST-101").update_phone(
        new_phone="13977776666", sync_work_item_id="WI-CRM-CONFLICT"
    )
    conflict_wi = _adapter_sdk(runtime, "CrmSyncBot").work_items.get("WI-CRM-CONFLICT")
    assert conflict_wi is not None
    assert conflict_wi.status == "REJECTED"
    assert conflict_wi.result_payload["error_code"] == "CAS_CONFLICT"
    assert mirror.read("101")["phone_num"] == "13999998888"

    # E. Observe-Before-Retry: physical state already matches the intended write -> CONFIRM_COMMITTED.
    reconciled = adapter.reconcile_after_timeout(
        "CUST-101",
        expected_before={"phone": "13911112222"},
        expected_after={"phone": "13999998888"},
    )
    assert reconciled.physical_already_matched is True
    assert reconciled.recommended_action == "CONFIRM_COMMITTED"


# ---------------------------------------------------------------------------
# 3. Feishu approval card: push -> human click -> governed write-back
# ---------------------------------------------------------------------------
def test_feishu_approval_card_push_and_governed_writeback() -> None:
    runtime = build_runtime()
    feishu = runtime.get_binding("FeishuApprovalBot")
    assert isinstance(feishu, FeishuOrganAdapter)
    admin = runtime.osdk(_ADMIN)
    manager = _sdk(runtime, "RetailStoreManager")

    admin.actions.invoke("sync_customer_from_crm", customer_id="C1", name="Acme Retail", org="HQ", credit_limit=5000.0)
    manager.actions.invoke("create_order", order_id="SO-1", customer_id="C1", amount_total=2000.0)

    # Post-Commit push: the approval card lands in the Feishu organ WITHOUT any polling.
    manager.actions.invoke("request_discount_approval", card_id="CARD-1", order_id="SO-1", amount=700.0)
    assert [cmd.command_id for cmd in feishu.pending_commands] == ["CARD-1"]
    assert runtime.dispatch_log[-1]["to_target"] == "FeishuApprovalBot"
    pending = admin.work_items.get("CARD-1")
    assert pending is not None and pending.status == "OPEN"
    assert admin.objects(SalesOrder).get("SO-1").amount_total == 2000.0  # business untouched yet

    # Human clicks Approve in Feishu -> governed @action write-back (never a raw mutation).
    result = feishu.submit_decision(runtime, card_id="CARD-1", decision="approved", comment="CFO approved")
    assert result["status"] == "COMMITTED"
    card = admin.objects(RetailApprovalCard).get("CARD-1")
    assert card is not None and card.status == "COMPLETED" and card.decision == "approved"
    assert admin.objects(SalesOrder).get("SO-1").amount_total == 1300.0
    assert feishu.pending_commands == []
    assert runtime.ledger(limit=1)[0]["action_name"] == "RetailApprovalCard.apply_approval_decision"
    assert runtime.ledger(limit=1)[0]["status"] == "COMMITTED"


# ---------------------------------------------------------------------------
# 4. Generic OrganAdapter async human call-back path (plain WorkItem)
# ---------------------------------------------------------------------------
def test_organ_generic_async_result_path() -> None:
    runtime = build_runtime()
    feishu = runtime.get_binding("FeishuApprovalBot")
    manager = _sdk(runtime, "SalesManager")
    admin = runtime.osdk(_ADMIN)

    manager.actions.invoke(
        "send_work_item",
        item_id="WI-FEISHU-1",
        to_target="FeishuApprovalBot",
        operation="review_retail_approval",
        summary="Please review this retail case",
        payload={"case": "manual-review"},
    )
    assert [cmd.command_id for cmd in feishu.pending_commands] == ["WI-FEISHU-1"]
    assert admin.work_items.get("WI-FEISHU-1").status == "OPEN"

    feishu.submit_async_result(
        runtime,
        command_id="WI-FEISHU-1",
        responder_id="cfo_zhang",
        approved=True,
        summary="Approved in Feishu",
        artifacts={"decision": "approve"},
    )
    closed = admin.work_items.get("WI-FEISHU-1")
    assert closed is not None and closed.status == "COMPLETED"
    assert closed.result_payload == {"decision": "approve"}
    assert feishu.pending_commands == []


# ---------------------------------------------------------------------------
# 5. Clock-driven AR aging -> dunning WorkItem pushed to ArAccountant (zero polling)
# ---------------------------------------------------------------------------
def test_clock_driven_ar_aging_dunning_post_commit_push() -> None:
    runtime = build_runtime()
    admin = runtime.osdk(_ADMIN)
    manager = _sdk(runtime, "RetailStoreManager")
    accountant = _sdk(runtime, "ArAccountant")

    # The recurring ClockDaemon scan is part of the wiring itself.
    assert any(job.action_ref == CLOCK_SCAN_ACTION for job in runtime.clock._jobs)

    admin.actions.invoke("sync_customer_from_crm", customer_id="C1", name="Acme Retail", org="HQ", credit_limit=10000.0)
    manager.actions.invoke("create_order", order_id="SO-CLOCK-1", customer_id="C1", amount_total=1000.0)
    manager.actions.invoke("SalesOrder.confirm", order_id="SO-CLOCK-1")
    accountant.actions.invoke("issue_invoice", invoice_id="INV-CLOCK-1", order_id="SO-CLOCK-1", due_days=0)

    # One-shot Clock job simulating "one day later" (the scan compares as_of against invoice due_date).
    as_of = date.today() + timedelta(days=1)
    runtime.clock.schedule_at(
        runtime.clock.now + timedelta(days=1),
        actor=Actor(actor_id="system:clock", role="ClockDaemon", rls_tags={"org": "HQ"}),
        action=CLOCK_SCAN_ACTION,
        as_of=as_of,
    )
    fired = runtime.clock.advance_to(runtime.clock.now + timedelta(days=1))
    assert any(result.action == CLOCK_SCAN_ACTION and result.status == "COMMITTED" for result in fired)

    dunning_id = f"DUN-INV-CLOCK-1-{as_of.isoformat()}"
    dunning = admin.work_items.get(dunning_id)
    assert dunning is not None
    assert dunning.to_target == "ArAccountant" and dunning.operation == "dunning"
    # Post-Commit push happened inside the Clock advance — no polling, no scheduler thread.
    assert {"item_id": dunning_id, "to_target": "ArAccountant", "handler": "RoleRunner"} in [
        {key: entry[key] for key in ("item_id", "to_target", "handler")} for entry in runtime.dispatch_log
    ]

    # Ledger stays append-only & governed for every Clock-triggered transition.
    assert {entry["status"] for entry in runtime.ledger(limit=20)} <= {"COMMITTED", "REJECTED"}


# ---------------------------------------------------------------------------
# 5b. Legacy CRM invoice/payment mirror: real WorkItem push -> idempotent upsert
# ---------------------------------------------------------------------------
def test_legacy_crm_invoice_payment_mirror_via_work_items() -> None:
    mirror = _LegacyCrmInvoiceMirror()
    runtime = build_runtime(invoice_mirror=mirror)
    admin = runtime.osdk(_ADMIN)
    manager = _sdk(runtime, "RetailStoreManager")
    accountant = _sdk(runtime, "ArAccountant")

    admin.actions.invoke("sync_customer_from_crm", customer_id="C1", name="Acme Retail", org="HQ", credit_limit=5000.0)
    manager.actions.invoke("create_order", order_id="SO-INV-1", customer_id="C1", amount_total=888.0)
    manager.actions.invoke("SalesOrder.confirm", order_id="SO-INV-1")

    # Invoice push (Post-Commit WorkItem -> _LegacyCrmInvoiceMirror)
    accountant.actions.invoke(
        "issue_invoice",
        invoice_id="INV-M-1",
        order_id="SO-INV-1",
        crm_invoice_work_item_id="WI-BC-INVOICE-1",
    )
    invoice_row = mirror.read_invoice("INV-M-1")
    assert invoice_row is not None
    assert invoice_row["status"] == "Sent" and invoice_row["amount_paid"] == 0.0
    assert admin.work_items.get("WI-BC-INVOICE-1").status == "COMPLETED"

    # Payment push (idempotent by payment_id:allocation_id) then invoice status recomputation
    accountant.actions.invoke("register_payment", payment_id="PAY-M-1", customer_id="C1", amount=888.0)
    accountant.actions.invoke(
        "allocate_payment",
        allocation_id="ALLOC-M-1",
        payment_id="PAY-M-1",
        invoice_id="INV-M-1",
        amount=888.0,
        crm_payment_work_item_id="WI-BC-PAYMENT-1",
    )
    invoice_row = mirror.read_invoice("INV-M-1")
    assert invoice_row["amount_paid"] == 888.0 and invoice_row["amount_due"] == 0.0
    assert invoice_row["status"] == "Paid"
    assert admin.work_items.get("WI-BC-PAYMENT-1").status == "COMPLETED"

    # Replaying the same payment push (real Post-Commit WorkItem) is idempotent: no duplicate row.
    sales_manager = runtime.osdk(Actor(actor_id="u:sm", role="SalesManager", rls_tags={"org": "HQ"}))
    sales_manager.actions.invoke(
        "send_work_item",
        item_id="WI-BC-PAYMENT-1-REPLAY",
        to_target="LegacyCrmInvoiceService",
        operation="push_payment",
        summary="replay payment write-back",
        payload={
            "payment_id": "PAY-M-1",
            "invoice_id": "INV-M-1",
            "customer_id": "C1",
            "amount": 888.0,
            "allocation_id": "ALLOC-M-1",
            "channel": "BANK",
            "payment_date": "2026-01-01",
        },
    )
    assert admin.work_items.get("WI-BC-PAYMENT-1-REPLAY").status == "COMPLETED"
    assert len(mirror.payments) == 1
    assert mirror.read_invoice("INV-M-1")["amount_paid"] == 888.0


# ---------------------------------------------------------------------------
# 6. AI-FDE acceptance: the exact deterministic functions behind the 5 FDE MCP tools
# ---------------------------------------------------------------------------
_RETAIL_STEPS: list[ScenarioStep] = [
    ScenarioStep(
        role="admin",
        unmasked=True,
        action="sync_customer_from_crm",
        params={"customer_id": "C1", "name": "Acme Retail", "org": "HQ", "credit_limit": 5000.0},
    ),
    ScenarioStep(
        role="RetailStoreManager",
        rls_tags={"org": "HQ"},
        action="create_order",
        params={"order_id": "SO-1", "customer_id": "C1", "amount_total": 1200.0, "org": "HQ"},
    ),
    ScenarioStep(
        role="RetailStoreManager",
        rls_tags={"org": "HQ"},
        action="request_discount_approval",
        params={"card_id": "CARD-1", "order_id": "SO-1", "amount": 600.0, "summary": "大额折扣审批"},
    ),
    ScenarioStep(
        role="RetailStoreManager",
        rls_tags={"org": "HQ"},
        action="SalesOrder.confirm",
        params={"order_id": "SO-1"},
    ),
    ScenarioStep(
        role="ArAccountant",
        rls_tags={"org": "HQ"},
        action="issue_invoice",
        params={"invoice_id": "INV-1", "order_id": "SO-1", "sync_work_item_id": "WI-CRM-1"},
    ),
    ScenarioStep(
        role="ArAccountant",
        rls_tags={"org": "HQ"},
        action="register_payment",
        params={"payment_id": "PAY-1", "customer_id": "C1", "amount": 1200.0},
    ),
    ScenarioStep(
        role="ArAccountant",
        rls_tags={"org": "HQ"},
        action="allocate_payment",
        params={"allocation_id": "ALLOC-1", "payment_id": "PAY-1", "invoice_id": "INV-1", "amount": 1200.0},
    ),
    ScenarioStep(
        role="ArAccountant",
        rls_tags={"org": "HQ"},
        action="Payment.clear",
        params={"payment_id": "PAY-1"},
    ),
]


def test_fde_tools_acceptance_zero_gap_sync_push_and_ledger() -> None:
    module = "examples._archive.retail_o2c.runtime.retail_runtime"

    unbound = fde_tools.list_unbound_targets(module)
    assert unbound["ready"] is True
    assert unbound["unbound_count"] == 0

    wiring = fde_tools.verify_wiring(module)
    assert wiring["ok"] is True

    sync = fde_tools.verify_sync_adapter(
        module,
        "LegacyCrmService",
        LEGACY_CRM_SAMPLE_ROWS,
        "acct_id",
    )
    assert sync["passed"] is True
    assert sync["initial_pushed"] == 2
    assert sync["replay_pushed"] == 0
    assert sync["idempotent_echo_suppression_ok"] is True

    flow = fde_tools.verify_push_flow(module, _RETAIL_STEPS, advance_clock_seconds=86_400)
    assert flow["all_steps_ok"] is True, [step for step in flow["steps"] if not step["ok"]]
    dispatched = {entry["to_target"] for entry in flow["dispatch_log"]}
    assert {"FeishuApprovalBot", "LegacyCrmOrderService"} <= dispatched
    assert flow["clock_fired"] and flow["clock_fired"][0]["action"] == CLOCK_SCAN_ACTION
    assert flow["clock_fired"][0]["status"] == "COMMITTED"

    ledger = fde_tools.inspect_ledger(module, _RETAIL_STEPS, limit=50)
    assert ledger["count"] >= 1
    assert {entry["status"] for entry in ledger["entries"]} <= {"COMMITTED", "REJECTED"}

    # Falsification: an over-credit confirmation is REJECTED with a stable error code in the ledger.
    rejected = fde_tools.inspect_ledger(
        module,
        [
            ScenarioStep(
                role="admin",
                unmasked=True,
                action="sync_customer_from_crm",
                params={"customer_id": "C-OVER", "name": "Threadbare", "org": "HQ", "credit_limit": 100.0},
            ),
            ScenarioStep(
                role="RetailStoreManager",
                rls_tags={"org": "HQ"},
                action="create_order",
                params={"order_id": "SO-OVER", "customer_id": "C-OVER", "amount_total": 200.0},
            ),
            ScenarioStep(
                role="RetailStoreManager",
                rls_tags={"org": "HQ"},
                action="SalesOrder.confirm",
                params={"order_id": "SO-OVER"},
            ),
        ],
        limit=10,
    )
    assert any(
        entry["status"] == "REJECTED" and entry["error_code"] == "CREDIT_LIMIT_EXCEEDED"
        for entry in rejected["entries"]
    )

    # The same factory is deterministic & isolated: two calls never share adapter state.
    assert Payment is not None and RetailApprovalCard is not None  # imported domain symbols stay intact
    assert build_runtime() is not build_runtime()
