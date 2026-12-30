"""Deterministic domain tests for ``examples._archive.clinical_rx.domain.clinical_rx_domain``.

Coverage:
* 2 x 2 matrix completeness (Entity / Role / ServiceInterface / AgentInterface trusts);
* normal prescription happy path and de-identified dispensing envelope;
* high-dose (>500mg) gate: WorkItem to ChiefPharmacistOrgan, direct approval blocked;
* chief-pharmacist rejection terminal path;
* Clock/System expiry from pending_review, approved and dispensing;
* allergy conflict and RBAC denial;
* audit-diff completeness (no autoflush-hidden FSM transitions);
* global invariant backstop against a rogue approval action.
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[4]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest

from examples._archive.clinical_rx.domain.clinical_rx_domain import (
    HIGH_RISK_DOSE_MG,
    ChiefPharmacistOrgan,
    DispensingEnvelope,
    DrugInteractionService,
    ExternalPharmacyCounterparty,
    Patient,
    PharmacistRole,
    Prescription,
    clinical_rx,
    create_patient,
    create_prescription,
)
from openontology import Actor, InvariantError, Ontology, PermissionDeniedError, TxContext, WorkItem
from openontology.runtime import OntologyRuntime


# ---------------------------------------------------------------------------
# Test-only rogue ontology: proves the global invariant is a real backstop.
# ---------------------------------------------------------------------------
ROGUE = Ontology("clinical_rx_rogue", extends=(clinical_rx,))


@ROGUE.action(roles=("admin",), description="Test-only bypass attempt that forges approval fields.")
def force_high_risk_approval(tx: TxContext, prescription_id: str) -> None:
    rx = tx.require(Prescription, prescription_id)
    rx.status = "approved"
    rx.chief_review_status = "approved"


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------
def _new_runtime() -> tuple[OntologyRuntime, object, object, object, object, object]:
    runtime = OntologyRuntime(clinical_rx, db_url="sqlite:///:memory:", auto_dispatch=False)
    admin = runtime.osdk(Actor(actor_id="admin:1", role="admin", unmasked=True))
    pharmacist = runtime.osdk(Actor(actor_id="u:pharm", role="PharmacistRole", unmasked=True))
    chief = runtime.osdk(Actor(actor_id="organ:chief", role="ChiefPharmacistOrgan", unmasked=True))
    clock = runtime.osdk(Actor(actor_id="clock:daemon", role="ClockDaemon", unmasked=True))
    pharmacy = runtime.osdk(
        Actor(actor_id="cp:pharmacy", role="ExternalPharmacyCounterparty", unmasked=True)
    )
    return runtime, admin, pharmacist, chief, clock, pharmacy


def _seed_patient(pharmacist, patient_id: str = "P-1", allergies: list[str] | None = None) -> None:
    pharmacist.actions.invoke(
        create_patient,
        patient_id=patient_id,
        name=f"Patient {patient_id}",
        allergies=allergies or [],
        id_card_no="110101199001011234",
        phone="13800000000",
    )


def _seed_prescription(
    pharmacist,
    prescription_id: str,
    drug_code: str,
    dose_mg: float,
    patient_id: str = "P-1",
) -> None:
    pharmacist.actions.invoke(
        create_prescription,
        prescription_id=prescription_id,
        patient_id=patient_id,
        drug_code=drug_code,
        dose_mg=dose_mg,
        prescribed_by="Dr. Wang",
        quantity=2,
        dosage_instruction="500mg BID",
    )


def _future_days(days: int = 30) -> datetime:
    return datetime.now(timezone.utc) + timedelta(days=days)


# ---------------------------------------------------------------------------
# 1. 2 x 2 matrix
# ---------------------------------------------------------------------------
def test_2x2_matrix_is_complete_and_declares_the_safety_gates() -> None:
    assert clinical_rx.name == "clinical_rx"
    assert {"Patient", "Prescription", "WorkItem"} <= set(clinical_rx.entities)
    assert set(clinical_rx.roles) == {"PharmacistRole"}
    assert set(clinical_rx.service_interfaces) == {"DrugInteractionService"}
    assert set(clinical_rx.agent_interfaces) == {
        "ChiefPharmacistOrgan",
        "ExternalPharmacyCounterparty",
    }
    assert clinical_rx.agent_interfaces["ChiefPharmacistOrgan"].trust == "organ"
    assert (
        clinical_rx.agent_interfaces["ExternalPharmacyCounterparty"].trust
        == "counterparty"
    )
    assert len(clinical_rx.roles["PharmacistRole"].sops) == 2
    assert {"HIGH_RISK_REQUIRES_CHIEF_REVIEW", "CHIEF_REVIEW_EVIDENCE_REQUIRED"} <= {
        spec.code for spec in clinical_rx.invariants.values()
    }
    assert {"name", "id_card_no", "phone"} <= Patient.__oo_masked__
    assert set(Prescription.__oo_transitions__) == {
        "draft",
        "pending_review",
        "approved",
        "dispensing",
        "dispensed",
        "rejected",
        "expired",
    }

    # Peripheral symbolic: read-only OpenAPI 3.1 GET.
    paths = clinical_rx.service_interfaces["DrugInteractionService"].to_openapi()["paths"]
    check_op = paths["/DrugInteractionService/check_interaction"]["get"]
    assert check_op["x-readonly"] is True
    assert "risk_level" in check_op["responses"]["200"]["content"]["application/json"]["schema"][
        "properties"
    ]

    # Peripheral connectionist: explicit trust boundaries and A2A skills.
    chief_card = clinical_rx.agent_interfaces["ChiefPharmacistOrgan"].to_agent_card()
    assert chief_card["trust"] == "organ"
    assert chief_card["ontologyAware"] is False
    assert chief_card["skills"][0]["inputModes"] == ["review_card", "clinical_summary"]

    pharmacy_card = clinical_rx.agent_interfaces[
        "ExternalPharmacyCounterparty"
    ].to_agent_card()
    assert pharmacy_card["trust"] == "counterparty"
    assert pharmacy_card["ontologyAware"] is False
    assert pharmacy_card["skills"][0]["inputModes"] == ["dispensing_envelope"]
    assert pharmacy_card["skills"][0]["outputModes"] == [
        "dispense_receipt",
        "dispense_rejection",
    ]


# ---------------------------------------------------------------------------
# 2. Normal happy path + de-identification
# ---------------------------------------------------------------------------
def test_normal_prescription_happy_path_emits_a_deidentified_envelope() -> None:
    runtime, admin, pharmacist, chief, clock, pharmacy = _new_runtime()
    _seed_patient(pharmacist, allergies=["penicillin"])
    _seed_prescription(pharmacist, "RX-1", "amoxicillin", 250.0)

    assert admin.objects(Prescription).get("RX-1").status == "draft"
    pharmacist.actions.invoke("Prescription.submit_review", prescription_id="RX-1")
    rx = admin.objects(Prescription).get("RX-1")
    assert rx.status == "pending_review"
    assert rx.chief_review_status == "not_required"

    pharmacist.actions.invoke(
        "Prescription.approve", prescription_id="RX-1", note="interaction clear"
    )
    pharmacist.actions.invoke(
        "Prescription.begin_dispensing", prescription_id="RX-1", envelope_id="ENV-1"
    )

    rx = admin.objects(Prescription).get("RX-1")
    assert rx.status == "dispensing"
    item = admin.objects(WorkItem).get(rx.pharmacy_work_item_id)
    assert item is not None
    assert item.to_target == "ExternalPharmacyCounterparty"
    assert item.operation == "receive_dispensing_envelope"

    envelope = item.payload["envelope"]
    assert envelope["envelope_id"] == "ENV-1"
    assert envelope["prescription_ref"] == "RXREF-RX-1"
    assert envelope["allergy_alerts"] == ["penicillin"]
    assert not ({"patient_id", "name", "id_card_no", "phone"} & set(envelope))
    serialized = str(item.payload)
    assert "P-1" not in serialized
    assert "110101199001011234" not in serialized
    assert "13800000000" not in serialized

    pharmacy.actions.invoke(
        "Prescription.confirm_dispensed", prescription_id="RX-1", receipt_id="RCPT-1"
    )
    rx = admin.objects(Prescription).get("RX-1")
    assert rx.status == "dispensed"
    assert rx.dispense_receipt_id == "RCPT-1"
    assert admin.objects(WorkItem).get(item.item_id).status == "COMPLETED"


# ---------------------------------------------------------------------------
# 3. High-dose gate
# ---------------------------------------------------------------------------
def test_high_risk_requires_chief_organ_work_item_before_approval() -> None:
    runtime, admin, pharmacist, chief, clock, pharmacy = _new_runtime()
    _seed_patient(pharmacist)
    _seed_prescription(pharmacist, "RX-HI", "morphine", 750.0)
    assert 750.0 > HIGH_RISK_DOSE_MG

    pharmacist.actions.invoke("Prescription.submit_review", prescription_id="RX-HI")
    rx = admin.objects(Prescription).get("RX-HI")
    assert rx.status == "pending_review"
    assert rx.chief_review_status == "pending"

    item = admin.objects(WorkItem).get(rx.review_work_item_id)
    assert item is not None
    assert item.to_target == "ChiefPharmacistOrgan"
    assert item.operation == "review_high_risk_prescription"
    assert item.payload["dose_mg"] == 750.0
    assert item.payload["risk"] == "high_dose_gt_500mg"

    with pytest.raises(InvariantError) as exc:
        pharmacist.actions.invoke("Prescription.approve", prescription_id="RX-HI")
    assert exc.value.code == "HIGH_RISK_REQUIRES_CHIEF_REVIEW"

    # The pharmacist cannot impersonate the organ action.
    with pytest.raises(PermissionDeniedError):
        pharmacist.actions.invoke(
            "Prescription.record_chief_review",
            prescription_id="RX-HI",
            decision="approved",
        )

    chief.actions.invoke(
        "Prescription.record_chief_review",
        prescription_id="RX-HI",
        decision="approved",
        comment="benefit outweighs risk",
    )
    rx = admin.objects(Prescription).get("RX-HI")
    assert rx.status == "pending_review"
    assert rx.chief_review_status == "approved"
    assert admin.objects(WorkItem).get(item.item_id).status == "COMPLETED"

    pharmacist.actions.invoke("Prescription.approve", prescription_id="RX-HI")
    assert admin.objects(Prescription).get("RX-HI").status == "approved"


# ---------------------------------------------------------------------------
# 4. Chief rejection terminal path
# ---------------------------------------------------------------------------
def test_chief_rejection_terminates_prescription_and_work_item() -> None:
    runtime, admin, pharmacist, chief, clock, pharmacy = _new_runtime()
    _seed_patient(pharmacist)
    _seed_prescription(pharmacist, "RX-REJ", "fentanyl", 600.0)
    pharmacist.actions.invoke("Prescription.submit_review", prescription_id="RX-REJ")
    item_id = admin.objects(Prescription).get("RX-REJ").review_work_item_id

    chief.actions.invoke(
        "Prescription.record_chief_review",
        prescription_id="RX-REJ",
        decision="rejected",
        comment="dose too high for outpatient setting",
    )
    rx = admin.objects(Prescription).get("RX-REJ")
    assert rx.status == "rejected"
    assert rx.chief_review_status == "rejected"
    assert rx.rejection_reason == "dose too high for outpatient setting"

    item = admin.objects(WorkItem).get(item_id)
    assert item.status == "REJECTED"
    assert item.result_payload["decision"] == "rejected"

    with pytest.raises(InvariantError) as exc:
        pharmacist.actions.invoke("Prescription.approve", prescription_id="RX-REJ")
    assert exc.value.code == "PRESCRIPTION_NOT_PENDING_REVIEW"


# ---------------------------------------------------------------------------
# 5. Clock expiry from pending_review and approved
# ---------------------------------------------------------------------------
def test_clock_expires_pending_review_and_approved_prescriptions() -> None:
    runtime, admin, pharmacist, chief, clock, pharmacy = _new_runtime()
    _seed_patient(pharmacist)

    _seed_prescription(pharmacist, "RX-REVIEW", "morphine", 750.0)
    pharmacist.actions.invoke("Prescription.submit_review", prescription_id="RX-REVIEW")
    review_item_id = admin.objects(Prescription).get("RX-REVIEW").review_work_item_id
    clock.actions.invoke(
        "Prescription.expire",
        prescription_id="RX-REVIEW",
        now=_future_days(),
        reason="review_timeout",
    )
    rx = admin.objects(Prescription).get("RX-REVIEW")
    assert rx.status == "expired"
    assert rx.expiry_reason == "review_timeout"
    assert admin.objects(WorkItem).get(review_item_id).status == "CANCELLED"

    _seed_prescription(pharmacist, "RX-APPROVED", "aspirin", 100.0)
    pharmacist.actions.invoke("Prescription.submit_review", prescription_id="RX-APPROVED")
    pharmacist.actions.invoke("Prescription.approve", prescription_id="RX-APPROVED")

    with pytest.raises(InvariantError) as exc:
        clock.actions.invoke("Prescription.expire", prescription_id="RX-APPROVED")
    assert exc.value.code == "PRESCRIPTION_NOT_YET_EXPIRED"

    clock.actions.invoke(
        "Prescription.expire",
        prescription_id="RX-APPROVED",
        now=_future_days(),
        reason="validity_window_elapsed",
    )
    assert admin.objects(Prescription).get("RX-APPROVED").status == "expired"


# ---------------------------------------------------------------------------
# 6. Clock expiry from dispensing cancels the pharmacy WorkItem
# ---------------------------------------------------------------------------
def test_clock_expires_dispensing_and_cancels_pharmacy_work_item() -> None:
    runtime, admin, pharmacist, chief, clock, pharmacy = _new_runtime()
    _seed_patient(pharmacist)
    _seed_prescription(pharmacist, "RX-DISP", "ibuprofen", 200.0)
    pharmacist.actions.invoke("Prescription.submit_review", prescription_id="RX-DISP")
    pharmacist.actions.invoke("Prescription.approve", prescription_id="RX-DISP")
    pharmacist.actions.invoke("Prescription.begin_dispensing", prescription_id="RX-DISP")
    item_id = admin.objects(Prescription).get("RX-DISP").pharmacy_work_item_id

    clock.actions.invoke(
        "Prescription.expire",
        prescription_id="RX-DISP",
        now=_future_days(),
        reason="dispensing_timeout",
    )
    rx = admin.objects(Prescription).get("RX-DISP")
    assert rx.status == "expired"
    assert admin.objects(WorkItem).get(item_id).status == "CANCELLED"

    with pytest.raises(InvariantError) as exc:
        pharmacy.actions.invoke(
            "Prescription.confirm_dispensed",
            prescription_id="RX-DISP",
            receipt_id="RCPT-LATE",
        )
    assert exc.value.code == "PRESCRIPTION_NOT_DISPENSING"


# ---------------------------------------------------------------------------
# 7. Allergy conflict + explicit clinical rejection
# ---------------------------------------------------------------------------
def test_allergy_conflict_blocks_approval_and_rejection_terminates() -> None:
    runtime, admin, pharmacist, chief, clock, pharmacy = _new_runtime()
    _seed_patient(pharmacist, allergies=["penicillin"])
    _seed_prescription(pharmacist, "RX-ALLERGY", "penicillin", 250.0)
    pharmacist.actions.invoke("Prescription.submit_review", prescription_id="RX-ALLERGY")

    with pytest.raises(InvariantError) as exc:
        pharmacist.actions.invoke("Prescription.approve", prescription_id="RX-ALLERGY")
    assert exc.value.code == "ALLERGY_CONFLICT"

    pharmacist.actions.invoke(
        "Prescription.reject",
        prescription_id="RX-ALLERGY",
        reason="documented penicillin allergy",
    )
    rx = admin.objects(Prescription).get("RX-ALLERGY")
    assert rx.status == "rejected"
    assert rx.rejection_reason == "documented penicillin allergy"


# ---------------------------------------------------------------------------
# 8. RBAC and FSM guards
# ---------------------------------------------------------------------------
def test_role_boundary_and_illegal_fsm_transition_are_rejected() -> None:
    runtime, admin, pharmacist, chief, clock, pharmacy = _new_runtime()
    _seed_patient(pharmacist)
    _seed_prescription(pharmacist, "RX-1", "amoxicillin", 250.0)

    with pytest.raises(InvariantError) as exc:
        pharmacist.actions.invoke("Prescription.begin_dispensing", prescription_id="RX-1")
    assert exc.value.code == "PRESCRIPTION_NOT_APPROVED"

    with pytest.raises(PermissionDeniedError):
        chief.actions.invoke("Prescription.approve", prescription_id="RX-1")


# ---------------------------------------------------------------------------
# 9. Audit diffs must contain the FSM transition (autoflush regression guard)
# ---------------------------------------------------------------------------
def test_high_risk_submit_reject_and_expiry_diffs_are_complete() -> None:
    runtime, admin, pharmacist, chief, clock, pharmacy = _new_runtime()
    _seed_patient(pharmacist)

    _seed_prescription(pharmacist, "RX-DIFF", "morphine", 750.0)
    result = pharmacist.actions.invoke("Prescription.submit_review", prescription_id="RX-DIFF")
    prescription_diff = next(d for d in result.diff if d.entity_type == "Prescription")
    assert prescription_diff.before["status"] == "draft"
    assert prescription_diff.after["status"] == "pending_review"
    assert prescription_diff.after["chief_review_status"] == "pending"

    result = pharmacist.actions.invoke(
        "Prescription.reject", prescription_id="RX-DIFF", reason="clinical hold"
    )
    prescription_diff = next(d for d in result.diff if d.entity_type == "Prescription")
    assert prescription_diff.before["status"] == "pending_review"
    assert prescription_diff.after["status"] == "rejected"
    assert prescription_diff.after["rejection_reason"] == "clinical hold"

    _seed_prescription(pharmacist, "RX-DIFF-2", "ibuprofen", 200.0)
    pharmacist.actions.invoke("Prescription.submit_review", prescription_id="RX-DIFF-2")
    pharmacist.actions.invoke("Prescription.approve", prescription_id="RX-DIFF-2")
    pharmacist.actions.invoke("Prescription.begin_dispensing", prescription_id="RX-DIFF-2")
    result = clock.actions.invoke(
        "Prescription.expire",
        prescription_id="RX-DIFF-2",
        now=_future_days(),
        reason="dispensing_timeout",
    )
    prescription_diff = next(d for d in result.diff if d.entity_type == "Prescription")
    assert prescription_diff.before["status"] == "dispensing"
    assert prescription_diff.after["status"] == "expired"
    assert prescription_diff.after["expiry_reason"] == "dispensing_timeout"


# ---------------------------------------------------------------------------
# 10. Global invariant backstop: forging the two fields is not enough
# ---------------------------------------------------------------------------
def test_evidence_invariant_blocks_a_rogue_approval_action() -> None:
    runtime = OntologyRuntime(ROGUE, db_url="sqlite:///:memory:", auto_dispatch=False)
    admin = runtime.osdk(Actor(actor_id="admin:rogue", role="admin", unmasked=True))

    admin.actions.invoke(
        create_patient,
        patient_id="P-ROGUE",
        name="Rogue Patient",
        allergies=[],
    )
    admin.actions.invoke(
        create_prescription,
        prescription_id="RX-ROGUE",
        patient_id="P-ROGUE",
        drug_code="morphine",
        dose_mg=750.0,
        prescribed_by="Dr. Rogue",
    )
    admin.actions.invoke("Prescription.submit_review", prescription_id="RX-ROGUE")

    with pytest.raises(InvariantError) as exc:
        admin.actions.invoke(force_high_risk_approval, prescription_id="RX-ROGUE")
    assert exc.value.code == "CHIEF_REVIEW_EVIDENCE_REQUIRED"

    # The failed transaction rolled back: the prescription is still pending review.
    assert admin.objects(Prescription).get("RX-ROGUE").status == "pending_review"
