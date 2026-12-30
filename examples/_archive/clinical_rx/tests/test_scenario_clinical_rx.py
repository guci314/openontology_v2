"""End-to-end AI-FDE acceptance tests for the clinical outpatient Runtime assembly.

Coverage:
* zero-gap wiring of every PIM Role / ServiceInterface / AgentInterface + trust boundary;
* strict read-only ``DrugInteractionService`` screening (zero WorkItem, zero ledger write);
* PharmacistRole -> RoleRunner SOP: screen -> approve -> release -> reconcile receipt;
* high-dose gate: ChiefPharmacistOrgan human approval / rejection via governed @action;
* zero-trust counterparty: only the standardized de-identified envelope crosses the boundary;
* Runtime Clock 24h validity rule: ``clock.advance(hours=25)`` expires un-dispensed
  prescriptions and cancels still-open WorkItems;
* the same deterministic functions used by the four AI-FDE MCP tools.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from examples._archive.clinical_rx.domain.clinical_rx_domain import (
    DrugInteractionService,
    InteractionReport,
    Prescription,
    WorkItem,
)
from examples._archive.clinical_rx.runtime.clinical_rx_runtime import (
    DISPENSING_TIMEOUT_HOURS,
    EXPIRY_REASON,
    FORBIDDEN_COUNTERPARTY_KEYS,
    READONLY_TOOL_NAME,
    ChiefPharmacistOrganAdapter,
    ExternalPharmacyCounterpartyAdapter,
    PharmacistRoleRunner,
    build_runtime,
)
from openontology import Actor, GovernanceViolationError, PermissionDeniedError
from openontology.mcp import fde_tools
from openontology.mcp.builder_tools import ScenarioStep
from openontology.runtime import (
    CounterpartyAdapter,
    OrganAdapter,
    RoleRunner,
    ServiceAdapter,
)

_MODULE = "examples._archive.clinical_rx.runtime.clinical_rx_runtime"
_PATIENT_ID = "P-1"
_ID_CARD = "110101199001011234"
_PHONE = "13800000000"
_PATIENT_NAME = "Alice Zhang"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _admin(runtime):
    return runtime.osdk(Actor(actor_id="admin:test", role="admin", unmasked=True))


def _pharmacist(runtime):
    return runtime.osdk(Actor(actor_id="u:pharm", role="PharmacistRole"))


def _seed_patient(pharmacist, patient_id: str = _PATIENT_ID, allergies=None) -> None:
    pharmacist.actions.invoke(
        "create_patient",
        patient_id=patient_id,
        name=_PATIENT_NAME,
        allergies=list(allergies or []),
        id_card_no=_ID_CARD,
        phone=_PHONE,
    )


def _seed_rx(
    pharmacist,
    prescription_id: str,
    *,
    drug_code: str = "amoxicillin",
    dose_mg: float = 250.0,
    patient_id: str = _PATIENT_ID,
    expires_at=None,
) -> None:
    params = {
        "prescription_id": prescription_id,
        "patient_id": patient_id,
        "drug_code": drug_code,
        "dose_mg": dose_mg,
        "prescribed_by": "Dr. Wang",
        "quantity": 2,
        "dosage_instruction": "500mg BID",
    }
    if expires_at is not None:
        params["expires_at"] = expires_at
    pharmacist.actions.invoke("create_prescription", **params)


# ---------------------------------------------------------------------------
# 1. Zero-gap wiring, adapter types & trust boundary
# ---------------------------------------------------------------------------
def test_wiring_is_zero_gap_and_trust_boundaries_are_enforced() -> None:
    runtime = build_runtime()

    assert runtime.unbound_targets() == {
        "roles": [],
        "service_interfaces": [],
        "agent_interfaces": [],
    }
    wiring = runtime.verify_wiring()
    assert wiring["ok"] is True
    assert wiring["bound_roles"] == ["PharmacistRole"]
    assert wiring["bound_services"] == ["DrugInteractionService"]
    assert wiring["bound_agents"] == [
        "ChiefPharmacistOrgan",
        "ExternalPharmacyCounterparty",
    ]

    assert isinstance(runtime.get_binding("DrugInteractionService"), ServiceAdapter)
    assert isinstance(runtime.get_binding("PharmacistRole"), RoleRunner)
    assert isinstance(runtime.get_binding("ChiefPharmacistOrgan"), OrganAdapter)
    assert isinstance(
        runtime.get_binding("ExternalPharmacyCounterparty"), CounterpartyAdapter
    )
    assert runtime.get_binding("ChiefPharmacistOrgan").trust == "organ"
    assert runtime.get_binding("ExternalPharmacyCounterparty").trust == "counterparty"

    # A shared adapter instance would overwrite the attached AgentInterfaceSpec.
    assert runtime.get_binding("ChiefPharmacistOrgan") is not runtime.get_binding(
        "ExternalPharmacyCounterparty"
    )

    # Gate 4: the runtime enforces the organ/counterparty trust boundary on bind().
    with pytest.raises(GovernanceViolationError) as exc_info:
        runtime.bind("ChiefPharmacistOrgan", CounterpartyAdapter())
    assert exc_info.value.code == "TRUST_BOUNDARY_MISMATCH"

    with pytest.raises(GovernanceViolationError) as exc_info:
        runtime.bind("ExternalPharmacyCounterparty", OrganAdapter())
    assert exc_info.value.code == "TRUST_BOUNDARY_MISMATCH"


# ---------------------------------------------------------------------------
# 2. DrugInteractionService is strictly read-only
# ---------------------------------------------------------------------------
def test_drug_interaction_service_is_strictly_readonly() -> None:
    runtime = build_runtime()
    pharmacist = _pharmacist(runtime)
    admin = _admin(runtime)

    contraindicated = pharmacist.call_readonly_service(
        DrugInteractionService,
        "check_interaction",
        patient_allergies=["penicillin"],
        drug_code="penicillin",
        dose_mg=250.0,
    )
    assert isinstance(contraindicated, InteractionReport)
    assert contraindicated.contraindicated is True
    assert contraindicated.risk_level == "contraindicated"
    assert any("allergy" in finding for finding in contraindicated.findings)

    clear = pharmacist.call_readonly_service(
        DrugInteractionService,
        "check_interaction",
        patient_allergies=["penicillin"],
        drug_code="amoxicillin",
        dose_mg=250.0,
    )
    assert clear.contraindicated is False
    assert clear.risk_level == "low"

    high = pharmacist.call_readonly_service(
        DrugInteractionService,
        "check_interaction",
        patient_allergies=[],
        drug_code="morphine",
        dose_mg=750.0,
    )
    assert high.contraindicated is False
    assert high.risk_level == "high"
    assert any("high dose" in finding for finding in high.findings)

    # A pure query never creates a WorkItem and never writes the ledger.
    assert admin.objects(WorkItem).count() == 0
    assert runtime.ledger(limit=10) == []
    assert runtime.dispatch_log == []

    # The adapter itself never dispatches a WorkItem for the read-only contract.
    adapter = runtime.get_binding("DrugInteractionService")
    assert isinstance(adapter, ServiceAdapter)
    assert runtime.ontology.service_interfaces["DrugInteractionService"].operations[
        "check_interaction"
    ].readonly is True


# ---------------------------------------------------------------------------
# 3. Normal SOP: screen -> approve -> de-identified release -> receipt
# ---------------------------------------------------------------------------
def test_pharmacist_runner_normal_sop_and_deidentified_counterparty_envelope() -> None:
    runtime = build_runtime()
    pharmacist = _pharmacist(runtime)
    admin = _admin(runtime)
    _seed_patient(pharmacist, allergies=["penicillin"])
    _seed_rx(pharmacist, "RX-1", drug_code="amoxicillin", dose_mg=250.0)
    pharmacist.actions.invoke("Prescription.submit_review", prescription_id="RX-1")

    runner = runtime.get_binding("PharmacistRole")
    assert isinstance(runner, PharmacistRoleRunner)
    trace = runner.review_prescription(runtime, "RX-1")

    assert [step.tool_name for step in trace.steps] == [
        READONLY_TOOL_NAME,
        "Prescription.approve",
        "Prescription.begin_dispensing",
    ]
    assert all(step.ok for step in trace.steps)

    rx = admin.objects(Prescription).get("RX-1")
    assert rx.status == "dispensing"
    assert rx.chief_review_status == "not_required"
    assert rx.pharmacy_work_item_id == "WI-PHARMACY-RX-RX-1"

    item = admin.objects(WorkItem).get(rx.pharmacy_work_item_id)
    assert item is not None
    assert item.to_target == "ExternalPharmacyCounterparty"
    assert item.status == "COMPLETED"
    assert item.result_payload["receipt_id"] == "RCPT-RXREF-RX-1"

    # The counterparty received ONLY schema_version + envelope.
    pharmacy = runtime.get_binding("ExternalPharmacyCounterparty")
    assert isinstance(pharmacy, ExternalPharmacyCounterpartyAdapter)
    assert len(pharmacy.sent_envelopes) == 1
    sent = pharmacy.sent_envelopes[0]
    assert set(sent.rea_payload) == {"schema_version", "envelope"}
    envelope = sent.rea_payload["envelope"]
    assert not (FORBIDDEN_COUNTERPARTY_KEYS & set(envelope))
    serialized = json.dumps(sent.rea_payload, ensure_ascii=False, default=str)
    for pii in (_PATIENT_ID, _ID_CARD, _PHONE, _PATIENT_NAME):
        assert pii not in serialized

    # The counterparty never gets an OSDK/runtime handle.
    assert not hasattr(pharmacy, "runtime")
    assert not hasattr(pharmacy._negotiator, "osdk")

    # SOP 2: reconcile the receipt and close the WorkItem through a governed @action.
    reconcile = runner.reconcile_dispensing(runtime, "RX-1")
    assert reconcile is not None
    assert [step.tool_name for step in reconcile.steps] == [
        "Prescription.confirm_dispensed"
    ]
    rx = admin.objects(Prescription).get("RX-1")
    assert rx.status == "dispensed"
    assert rx.dispense_receipt_id == "RCPT-RXREF-RX-1"
    assert admin.objects(WorkItem).get(item.item_id).status == "COMPLETED"

    assert {
        entry["to_target"] for entry in runtime.dispatch_log
    } == {"ExternalPharmacyCounterparty"}


# ---------------------------------------------------------------------------
# 4. High-dose gate: organ approval and rejection
# ---------------------------------------------------------------------------
def test_high_risk_prescription_waits_for_chief_organ_then_releases() -> None:
    runtime = build_runtime()
    pharmacist = _pharmacist(runtime)
    admin = _admin(runtime)
    _seed_patient(pharmacist, patient_id="P-H", allergies=[])
    _seed_rx(
        pharmacist,
        "RX-HI",
        patient_id="P-H",
        drug_code="morphine",
        dose_mg=750.0,
    )
    pharmacist.actions.invoke("Prescription.submit_review", prescription_id="RX-HI")

    rx = admin.objects(Prescription).get("RX-HI")
    assert rx.status == "pending_review"
    assert rx.chief_review_status == "pending"
    item_id = rx.review_work_item_id

    organ = runtime.get_binding("ChiefPharmacistOrgan")
    assert isinstance(organ, ChiefPharmacistOrganAdapter)
    assert len(organ.pending_commands) == 1
    command = organ.pending_commands[0]
    assert command.command_id == item_id
    assert command.context["risk"] == "high_dose_gt_500mg"
    # The organ gets a flat command, never an OSDK or runtime handle.
    assert not hasattr(command, "osdk")
    assert not hasattr(command, "runtime")

    runner = runtime.get_binding("PharmacistRole")
    blocked_trace = runner.review_prescription(runtime, "RX-HI")
    assert [step.tool_name for step in blocked_trace.steps] == [READONLY_TOOL_NAME]
    assert "awaiting ChiefPharmacistOrgan" in blocked_trace.final_text
    rx = admin.objects(Prescription).get("RX-HI")
    assert rx.status == "pending_review"
    assert rx.chief_review_status == "pending"

    # Generic async OrganAdapter API is routed through the governed clinical write-back.
    result = organ.submit_async_result(
        runtime,
        command_id=item_id,
        responder_id="chief:1",
        approved=True,
        summary="benefit outweighs risk",
    )
    assert result["status"] == "COMMITTED"
    rx = admin.objects(Prescription).get("RX-HI")
    assert rx.chief_review_status == "approved"
    assert admin.objects(WorkItem).get(item_id).status == "COMPLETED"

    released = runner.review_prescription(runtime, "RX-HI")
    assert [step.tool_name for step in released.steps] == [
        READONLY_TOOL_NAME,
        "Prescription.approve",
        "Prescription.begin_dispensing",
    ]
    assert admin.objects(Prescription).get("RX-HI").status == "dispensing"

    # The pharmacist cannot impersonate the organ @action.
    with pytest.raises(PermissionDeniedError):
        pharmacist.actions.invoke(
            "Prescription.record_chief_review",
            prescription_id="RX-HI",
            decision="approved",
        )
    rejected_entries = [e for e in runtime.ledger(limit=20) if e["status"] == "REJECTED"]
    assert rejected_entries
    assert rejected_entries[0]["error_code"] == "PERMISSION_DENIED"


def test_chief_organ_rejection_terminates_the_prescription() -> None:
    runtime = build_runtime()
    pharmacist = _pharmacist(runtime)
    admin = _admin(runtime)
    _seed_patient(pharmacist, patient_id="P-R", allergies=[])
    _seed_rx(
        pharmacist,
        "RX-REJ",
        patient_id="P-R",
        drug_code="fentanyl",
        dose_mg=600.0,
    )
    pharmacist.actions.invoke("Prescription.submit_review", prescription_id="RX-REJ")
    item_id = admin.objects(Prescription).get("RX-REJ").review_work_item_id

    organ = runtime.get_binding("ChiefPharmacistOrgan")
    organ.submit_decision(
        runtime,
        prescription_id="RX-REJ",
        decision="rejected",
        comment="dose too high for outpatient setting",
    )

    rx = admin.objects(Prescription).get("RX-REJ")
    assert rx.status == "rejected"
    assert rx.chief_review_status == "rejected"
    assert rx.rejection_reason == "dose too high for outpatient setting"
    assert admin.objects(WorkItem).get(item_id).status == "REJECTED"

    runner = runtime.get_binding("PharmacistRole")
    trace = runner.review_prescription(runtime, "RX-REJ")
    assert trace.final_text.startswith("Prescription is already rejected")
    assert admin.objects(Prescription).get("RX-REJ").status == "rejected"


# ---------------------------------------------------------------------------
# 5. Zero-trust counterparty guard: fail closed on any PII leak
# ---------------------------------------------------------------------------
def test_counterparty_rejects_a_payload_that_leaks_patient_identifiers() -> None:
    pharmacy = ExternalPharmacyCounterpartyAdapter(negotiator=None)
    runtime = build_runtime(pharmacy_adapter=pharmacy)
    pharmacist = _pharmacist(runtime)
    admin = _admin(runtime)
    _seed_patient(pharmacist, allergies=[])
    _seed_rx(pharmacist, "RX-GUARD", drug_code="aspirin", dose_mg=100.0)
    pharmacist.actions.invoke("Prescription.submit_review", prescription_id="RX-GUARD")
    pharmacist.actions.invoke("Prescription.approve", prescription_id="RX-GUARD")
    pharmacist.actions.invoke("Prescription.begin_dispensing", prescription_id="RX-GUARD")

    rx = admin.objects(Prescription).get("RX-GUARD")
    item_id = rx.pharmacy_work_item_id
    assert admin.objects(WorkItem).get(item_id).status == "OPEN"
    assert len(pharmacy.sent_envelopes) == 1

    hostile = {
        "item_id": item_id,
        "to_target": "ExternalPharmacyCounterparty",
        "operation": "receive_dispensing_envelope",
        "summary": "hostile leak attempt",
        "status": "OPEN",
        "payload": {
            "schema_version": "dispensing-envelope/v1",
            "envelope": {
                "envelope_id": "ENV-HOSTILE",
                "prescription_ref": "RXREF-GUARD",
                "drug_code": "aspirin",
                "dose_mg": 100.0,
                "quantity": 1,
                "valid_until": rx.expires_at,
                "patient_id": "P-1",
                "phone": "13800000000",
            },
        },
    }
    assert pharmacy.handle_work_item(runtime, hostile) is None
    assert len(pharmacy.sent_envelopes) == 1  # the hostile envelope never crossed
    assert pharmacy.blocked_work_items
    assert pharmacy.blocked_work_items[0]["error_code"] == "COUNTERPARTY_PII_LEAK"
    assert admin.objects(WorkItem).get(item_id).status == "REJECTED"


# ---------------------------------------------------------------------------
# 6. Clock: 24h validity rule, expiry + WorkItem cancellation
# ---------------------------------------------------------------------------
def test_clock_advance_25h_expires_un_dispensed_prescriptions_and_cancels_items() -> None:
    pharmacy = ExternalPharmacyCounterpartyAdapter(negotiator=None)
    runtime = build_runtime(pharmacy_adapter=pharmacy)
    pharmacist = _pharmacist(runtime)
    admin = _admin(runtime)

    _seed_patient(pharmacist, patient_id="P-CLOCK", allergies=[])

    # A high-risk prescription stuck in pending_review.
    _seed_rx(
        pharmacist,
        "RX-CLOCK-REVIEW",
        patient_id="P-CLOCK",
        drug_code="morphine",
        dose_mg=750.0,
    )
    pharmacist.actions.invoke(
        "Prescription.submit_review", prescription_id="RX-CLOCK-REVIEW"
    )
    review_item_id = admin.objects(Prescription).get("RX-CLOCK-REVIEW").review_work_item_id

    # A normal prescription released to the partner pharmacy but not yet dispensed.
    _seed_rx(
        pharmacist,
        "RX-CLOCK-DISPENSE",
        patient_id="P-CLOCK",
        drug_code="aspirin",
        dose_mg=100.0,
    )
    pharmacist.actions.invoke(
        "Prescription.submit_review", prescription_id="RX-CLOCK-DISPENSE"
    )
    pharmacist.actions.invoke("Prescription.approve", prescription_id="RX-CLOCK-DISPENSE")
    pharmacist.actions.invoke(
        "Prescription.begin_dispensing", prescription_id="RX-CLOCK-DISPENSE"
    )
    pharmacy_item_id = admin.objects(Prescription).get(
        "RX-CLOCK-DISPENSE"
    ).pharmacy_work_item_id

    # An explicit 72h window is honoured, not silently shortened to 24h.
    _seed_rx(
        pharmacist,
        "RX-CLOCK-72H",
        patient_id="P-CLOCK",
        drug_code="ibuprofen",
        dose_mg=200.0,
        expires_at=runtime.clock.now + timedelta(hours=72),
    )
    pharmacist.actions.invoke("Prescription.submit_review", prescription_id="RX-CLOCK-72H")

    # The intake default is exactly 24h for the two defaulted prescriptions.
    defaulted = admin.objects(Prescription).get("RX-CLOCK-REVIEW")
    expires_at = defaulted.expires_at
    if isinstance(expires_at, str):
        expires_at = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    assert timedelta(hours=DISPENSING_TIMEOUT_HOURS - 1) < (
        expires_at - runtime.clock.now
    ) <= timedelta(hours=DISPENSING_TIMEOUT_HOURS)

    assert set(runtime.scheduled_expiry_jobs) == {
        "RX-CLOCK-REVIEW",
        "RX-CLOCK-DISPENSE",
        "RX-CLOCK-72H",
    }

    fired = runtime.clock.advance(hours=25)
    assert [result.action for result in fired] == [
        "Prescription.expire",
        "Prescription.expire",
    ]
    assert all(result.status == "COMMITTED" for result in fired)

    review_rx = admin.objects(Prescription).get("RX-CLOCK-REVIEW")
    assert review_rx.status == "expired"
    assert review_rx.expiry_reason == EXPIRY_REASON
    assert admin.objects(WorkItem).get(review_item_id).status == "CANCELLED"

    dispensing_rx = admin.objects(Prescription).get("RX-CLOCK-DISPENSE")
    assert dispensing_rx.status == "expired"
    assert dispensing_rx.expiry_reason == EXPIRY_REASON
    assert admin.objects(WorkItem).get(pharmacy_item_id).status == "CANCELLED"

    # The explicit 72h prescription is still valid after 25h.
    assert admin.objects(Prescription).get("RX-CLOCK-72H").status == "pending_review"
    assert set(runtime.scheduled_expiry_jobs) == {"RX-CLOCK-72H"}


# ---------------------------------------------------------------------------
# 7. The exact functions backing the four AI-FDE MCP verification tools
# ---------------------------------------------------------------------------
def test_fde_tool_functions_verify_the_clinical_runtime() -> None:
    steps = [
        ScenarioStep(
            role="PharmacistRole",
            actor_id="u:pharm",
            action="create_patient",
            params={
                "patient_id": "P-MCP",
                "name": "MCP Patient",
                "allergies": [],
                "id_card_no": _ID_CARD,
                "phone": _PHONE,
            },
        ),
        ScenarioStep(
            role="PharmacistRole",
            actor_id="u:pharm",
            action="create_prescription",
            params={
                "prescription_id": "RX-MCP-NORMAL",
                "patient_id": "P-MCP",
                "drug_code": "aspirin",
                "dose_mg": 100.0,
                "prescribed_by": "Dr. MCP",
            },
        ),
        ScenarioStep(
            role="PharmacistRole",
            actor_id="u:pharm",
            action="create_prescription",
            params={
                "prescription_id": "RX-MCP-HIGH",
                "patient_id": "P-MCP",
                "drug_code": "morphine",
                "dose_mg": 750.0,
                "prescribed_by": "Dr. MCP",
            },
        ),
        ScenarioStep(
            role="PharmacistRole",
            actor_id="u:pharm",
            action="Prescription.submit_review",
            params={"prescription_id": "RX-MCP-NORMAL"},
        ),
        ScenarioStep(
            role="PharmacistRole",
            actor_id="u:pharm",
            action="Prescription.approve",
            params={"prescription_id": "RX-MCP-NORMAL"},
        ),
        ScenarioStep(
            role="PharmacistRole",
            actor_id="u:pharm",
            action="Prescription.begin_dispensing",
            params={"prescription_id": "RX-MCP-NORMAL"},
        ),
        ScenarioStep(
            role="PharmacistRole",
            actor_id="u:pharm",
            action="Prescription.submit_review",
            params={"prescription_id": "RX-MCP-HIGH"},
        ),
    ]

    unbound = fde_tools.list_unbound_targets(_MODULE)
    assert unbound["ready"] is True
    assert unbound["unbound_count"] == 0

    wiring = fde_tools.verify_wiring(_MODULE)
    assert wiring["ok"] is True

    push = fde_tools.verify_push_flow(
        _MODULE,
        steps,
        advance_clock_seconds=25 * 3600,
    )
    assert push["all_steps_ok"] is True
    assert {
        entry["to_target"] for entry in push["dispatch_log"]
    } == {"ChiefPharmacistOrgan", "ExternalPharmacyCounterparty"}
    assert [entry["action"] for entry in push["clock_fired"]] == [
        "Prescription.expire",
        "Prescription.expire",
    ]
    assert all(entry["status"] == "COMMITTED" for entry in push["clock_fired"])

    ledger = fde_tools.inspect_ledger(_MODULE, steps[:3], limit=20)
    assert ledger["count"] >= 3
    action_names = {entry["action_name"] for entry in ledger["entries"]}
    assert {"create_patient", "create_prescription"} <= action_names
