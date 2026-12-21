"""Hospital outpatient prescription & dispensing domain (pure PIM · 2 x 2 matrix).

Core workflow::

    draft -> pending_review -> approved -> dispensing -> dispensed
                      |-> rejected
    pending_review / approved / dispensing -> expired (Clock or system action)

Safety rules encoded here:
* A high-risk prescription (``dose_mg > 500``) cannot reach ``approved`` until the
  internal ``ChiefPharmacistOrgan`` has completed an organ review WorkItem.
* The external partner pharmacy receives ONLY a standardized, de-identified
  ``DispensingEnvelope``: no patient name, ID card, phone or internal ``patient_id``.
* ``DrugInteractionService`` is a read-only peripheral contract.  The
  ``PharmacistRole`` queries it directly through the OSDK read-only path
  (zero side effects, zero WorkItem), exactly as the architecture prescribes.
* Clock/System expiry cancels any still-open review or dispensing WorkItem.

This module is 100% pure PIM: ZERO SQLAlchemy, ZERO runtime imports, ZERO IO.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import ClassVar, Literal

from openontology import (
    AgentInterface,
    Entity,
    InvariantError,
    Ontology,
    Ref,
    Role,
    ServiceInterface,
    TxContext,
    Value,
    WorkItem,
    action,
    field,
    readonly,
    skill,
    sop,
)

clinical_rx = Ontology("clinical_rx")

#: Doses strictly above this threshold require an internal chief-pharmacist review.
HIGH_RISK_DOSE_MG = 500.0

#: Default prescription validity window (review + dispensing must finish inside it).
DEFAULT_VALIDITY_HOURS = 72


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_utc(value: datetime) -> datetime:
    """Normalize a datetime to UTC (SQLite may return naive datetimes)."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


# =====================================================================
# Immutable Value objects (cross-boundary payload contracts)
# =====================================================================
class InteractionReport(Value):
    """Deterministic drug-drug / drug-allergy screening result."""

    risk_level: str
    contraindicated: bool = False
    findings: list[str] = []


class DispensingEnvelope(Value):
    """Standardized de-identified envelope for an external partner pharmacy.

    Deliberately excludes every direct patient identifier.  ``prescription_ref``
    is a pseudonymous operational reference, not a patient identity.
    """

    envelope_id: str
    prescription_ref: str
    drug_code: str
    dose_mg: float
    quantity: int
    valid_until: datetime
    schema_version: str = "dispensing-envelope/v1"
    dosage_instruction: str = ""
    allergy_alerts: list[str] = []


# =====================================================================
# Quadrant 1 (CNS · Symbolic): Entities
# =====================================================================
@clinical_rx.entity
class Patient(Entity):
    """Outpatient master data.  Direct identifiers are masked at the OSDK boundary."""

    patient_id: str = field(primary_key=True)
    name: str = field(masked=True)
    allergies: list[str] = field(default_factory=list)
    id_card_no: str = field(default="", masked=True)
    phone: str = field(default="", masked=True)


@clinical_rx.entity
class Prescription(Entity):
    """Outpatient prescription with an explicit FSM and high-dose safety gate."""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "draft": ("pending_review",),
        "pending_review": ("approved", "rejected", "expired"),
        "approved": ("dispensing", "expired"),
        "dispensing": ("dispensed", "expired"),
        "dispensed": (),
        "rejected": (),
        "expired": (),
    }

    prescription_id: str = field(primary_key=True)
    patient_id: Ref[Patient] = field(index=True)
    drug_code: str = field(index=True)
    dose_mg: float
    prescribed_by: str
    quantity: int = 1
    dosage_instruction: str = ""
    status: str = field(default="draft", index=True)
    chief_review_status: str = "not_required"
    chief_review_note: str = ""
    approval_note: str = ""
    review_work_item_id: str = ""
    pharmacy_work_item_id: str = ""
    rejection_reason: str = ""
    expiry_reason: str = ""
    dispense_receipt_id: str = ""
    expires_at: datetime = field(
        default_factory=lambda: _utcnow() + timedelta(hours=DEFAULT_VALIDITY_HOURS)
    )
    dispensed_at: datetime | None = None

    @property
    def is_high_risk(self) -> bool:
        return self.dose_mg > HIGH_RISK_DOSE_MG

    # -- Review lifecycle ------------------------------------------------
    @action(
        roles=("PharmacistRole",),
        description=(
            "Submit a draft prescription for pharmacist review; high-dose prescriptions "
            "also dispatch a review WorkItem to the internal ChiefPharmacistOrgan."
        ),
    )
    def submit_review(self, tx: TxContext) -> str:
        if self.status != "draft":
            raise InvariantError(
                f"Prescription {self.prescription_id} must be draft to submit, got {self.status!r}",
                code="PRESCRIPTION_NOT_DRAFT",
            )

        # Query BEFORE mutating: a runtime that autoflushes pending changes would
        # otherwise flush the status change early and hide it from the audit diff.
        patient = tx.follow(self, "patient_id")

        self.status = "pending_review"
        if not self.is_high_risk:
            return ""

        item_id = f"WI-CHIEF-RX-{self.prescription_id}"
        self.chief_review_status = "pending"
        self.review_work_item_id = item_id
        tx.add(
            WorkItem(
                item_id=item_id,
                from_role=tx.actor.role,
                to_target="ChiefPharmacistOrgan",
                operation="review_high_risk_prescription",
                summary=(
                    f"High-dose prescription {self.prescription_id} "
                    f"({self.drug_code} {self.dose_mg}mg) requires chief pharmacist review"
                ),
                payload={
                    "prescription_id": self.prescription_id,
                    "patient_id": self.patient_id,
                    "drug_code": self.drug_code,
                    "dose_mg": self.dose_mg,
                    "prescribed_by": self.prescribed_by,
                    "allergies": list(patient.allergies),
                    "risk": "high_dose_gt_500mg",
                },
                status="OPEN",
            )
        )
        return item_id

    @action(
        roles=("ChiefPharmacistOrgan",),
        description=(
            "Record the chief pharmacist organ review decision for a high-dose prescription "
            "and close its review WorkItem in the same governed transaction."
        ),
    )
    def record_chief_review(
        self,
        tx: TxContext,
        *,
        decision: Literal["approved", "rejected"],
        comment: str = "",
        work_item_id: str = "",
    ) -> str:
        if self.status != "pending_review" or not self.is_high_risk:
            raise InvariantError(
                f"Prescription {self.prescription_id} is not a high-dose pending review",
                code="PRESCRIPTION_NOT_AWAITING_CHIEF_REVIEW",
            )
        if self.chief_review_status != "pending":
            raise InvariantError(
                f"Prescription {self.prescription_id} chief review is "
                f"{self.chief_review_status!r}, not 'pending'",
                code="CHIEF_REVIEW_NOT_PENDING",
            )

        target_item_id = work_item_id or self.review_work_item_id
        if self.review_work_item_id and target_item_id != self.review_work_item_id:
            raise InvariantError(
                f"WorkItem {target_item_id!r} does not belong to prescription "
                f"{self.prescription_id}",
                code="REVIEW_WORK_ITEM_MISMATCH",
            )
        item = tx.get(WorkItem, target_item_id) if target_item_id else None
        if self.review_work_item_id and item is None:
            raise InvariantError(
                f"Review WorkItem {self.review_work_item_id!r} not found",
                code="REVIEW_WORK_ITEM_NOT_FOUND",
            )
        if item is not None and item.status not in ("OPEN", "IN_PROGRESS"):
            raise InvariantError(
                f"Review WorkItem {item.item_id} is already {item.status!r}",
                code="REVIEW_WORK_ITEM_CLOSED",
            )

        self.chief_review_status = decision
        self.chief_review_note = comment
        if decision == "rejected":
            self.status = "rejected"
            self.rejection_reason = comment or "chief_pharmacist_rejected"

        if item is not None:
            if decision == "approved":
                item.complete(
                    resolution=comment or "chief_pharmacist_approved_high_dose",
                    result_payload={"decision": decision, "comment": comment},
                )
            else:
                item.reject(
                    reason=comment or "chief_pharmacist_rejected_high_dose",
                    result_payload={"decision": decision, "comment": comment},
                )
        return decision

    @action(
        roles=("PharmacistRole",),
        description=(
            "Approve a screened prescription. A high-dose prescription requires a prior "
            "ChiefPharmacistOrgan approval; an allergy conflict always blocks approval."
        ),
    )
    def approve(self, tx: TxContext, *, note: str = "") -> str:
        if self.status != "pending_review":
            raise InvariantError(
                f"Prescription {self.prescription_id} must be pending_review to approve, "
                f"got {self.status!r}",
                code="PRESCRIPTION_NOT_PENDING_REVIEW",
            )
        if _utcnow() >= _ensure_utc(self.expires_at):
            raise InvariantError(
                f"Prescription {self.prescription_id} validity window has elapsed",
                code="PRESCRIPTION_EXPIRED",
            )
        if self.is_high_risk and self.chief_review_status != "approved":
            raise InvariantError(
                f"High-dose prescription {self.prescription_id} "
                f"({self.dose_mg}mg > {HIGH_RISK_DOSE_MG}mg) requires a prior "
                "ChiefPharmacistOrgan approval",
                code="HIGH_RISK_REQUIRES_CHIEF_REVIEW",
            )

        patient = tx.follow(self, "patient_id")
        normalized_allergies = {str(a).strip().lower() for a in patient.allergies}
        if self.drug_code.strip().lower() in normalized_allergies:
            raise InvariantError(
                f"Patient {self.patient_id} is allergic to {self.drug_code}",
                code="ALLERGY_CONFLICT",
            )

        self.status = "approved"
        self.approval_note = note
        return f"approved:{self.prescription_id}"

    @action(
        roles=("PharmacistRole",),
        description=(
            "Reject a prescription during review with a clinical reason and cancel any "
            "still-open chief-pharmacist review WorkItem."
        ),
    )
    def reject(self, tx: TxContext, *, reason: str) -> None:
        if self.status != "pending_review":
            raise InvariantError(
                f"Prescription {self.prescription_id} must be pending_review to reject, "
                f"got {self.status!r}",
                code="PRESCRIPTION_NOT_PENDING_REVIEW",
            )
        if not reason.strip():
            raise InvariantError(
                "A rejection reason is required", code="REJECTION_REASON_REQUIRED"
            )

        # Query BEFORE mutating (see the autoflush note in submit_review).
        review_item = (
            tx.get(WorkItem, self.review_work_item_id)
            if self.review_work_item_id
            else None
        )

        self.status = "rejected"
        self.rejection_reason = reason
        if review_item is not None and review_item.status in ("OPEN", "IN_PROGRESS"):
            review_item.cancel(reason=reason)

    # -- Dispensing lifecycle -------------------------------------------
    @action(
        roles=("PharmacistRole",),
        description=(
            "Release an approved prescription to the external partner pharmacy as a "
            "standardized de-identified dispensing envelope WorkItem."
        ),
    )
    def begin_dispensing(self, tx: TxContext, *, envelope_id: str = "") -> str:
        if self.status != "approved":
            raise InvariantError(
                f"Prescription {self.prescription_id} must be approved to dispense, "
                f"got {self.status!r}",
                code="PRESCRIPTION_NOT_APPROVED",
            )
        if _utcnow() >= _ensure_utc(self.expires_at):
            raise InvariantError(
                f"Prescription {self.prescription_id} validity window has elapsed",
                code="PRESCRIPTION_EXPIRED",
            )

        patient = tx.follow(self, "patient_id")
        envelope = DispensingEnvelope(
            envelope_id=envelope_id or f"ENV-{self.prescription_id}",
            prescription_ref=f"RXREF-{self.prescription_id}",
            drug_code=self.drug_code,
            dose_mg=self.dose_mg,
            quantity=self.quantity,
            valid_until=_ensure_utc(self.expires_at),
            dosage_instruction=self.dosage_instruction,
            allergy_alerts=list(patient.allergies),
        )
        item_id = f"WI-PHARMACY-RX-{self.prescription_id}"
        self.pharmacy_work_item_id = item_id
        self.status = "dispensing"
        tx.add(
            WorkItem(
                item_id=item_id,
                from_role=tx.actor.role,
                to_target="ExternalPharmacyCounterparty",
                operation="receive_dispensing_envelope",
                summary=(
                    f"Standardized de-identified dispensing envelope "
                    f"{envelope.envelope_id} for {envelope.prescription_ref}"
                ),
                payload={
                    "schema_version": envelope.schema_version,
                    "envelope": envelope.model_dump(mode="json"),
                },
                status="OPEN",
            )
        )
        return item_id

    @action(
        roles=("PharmacistRole", "ExternalPharmacyCounterparty"),
        description=(
            "Confirm that the partner pharmacy dispensed the prescription and close the "
            "dispensing WorkItem with the pharmacy receipt."
        ),
    )
    def confirm_dispensed(self, tx: TxContext, *, receipt_id: str) -> None:
        if self.status != "dispensing":
            raise InvariantError(
                f"Prescription {self.prescription_id} must be dispensing to confirm, "
                f"got {self.status!r}",
                code="PRESCRIPTION_NOT_DISPENSING",
            )
        if not receipt_id.strip():
            raise InvariantError(
                "A pharmacy receipt_id is required", code="RECEIPT_ID_REQUIRED"
            )

        item = (
            tx.get(WorkItem, self.pharmacy_work_item_id)
            if self.pharmacy_work_item_id
            else None
        )
        if item is not None and item.status == "REJECTED":
            raise InvariantError(
                f"Partner pharmacy rejected dispensing WorkItem {item.item_id}: "
                f"{item.resolution}",
                code="PHARMACY_DISPENSING_REJECTED",
            )
        if item is not None and item.status == "CANCELLED":
            raise InvariantError(
                f"Dispensing WorkItem {item.item_id} was cancelled",
                code="PHARMACY_DISPENSING_CANCELLED",
            )

        self.status = "dispensed"
        self.dispensed_at = _utcnow()
        self.dispense_receipt_id = receipt_id
        if item is not None and item.status in ("OPEN", "IN_PROGRESS"):
            item.complete(
                resolution=f"dispensed:{receipt_id}",
                result_payload={"receipt_id": receipt_id},
            )

    # -- Clock / system expiry ------------------------------------------
    @action(
        roles=("ClockDaemon", "PharmacistRole"),
        description=(
            "Expire a review-pending, approved or dispensing prescription after its "
            "validity deadline and cancel any still-open WorkItem."
        ),
    )
    def expire(
        self,
        tx: TxContext,
        *,
        now: datetime | None = None,
        reason: str = "dispensing_timeout",
    ) -> None:
        if self.status not in ("pending_review", "approved", "dispensing"):
            raise InvariantError(
                f"Prescription {self.prescription_id} cannot expire from {self.status!r}",
                code="PRESCRIPTION_NOT_EXPIRABLE",
            )
        current = _ensure_utc(now) if now is not None else _utcnow()
        deadline = _ensure_utc(self.expires_at)
        if current < deadline:
            raise InvariantError(
                f"Prescription {self.prescription_id} is valid until "
                f"{deadline.isoformat()}",
                code="PRESCRIPTION_NOT_YET_EXPIRED",
            )

        # Query BEFORE mutating (see the autoflush note in submit_review).
        review_item = (
            tx.get(WorkItem, self.review_work_item_id)
            if self.review_work_item_id
            else None
        )
        dispensing_item = (
            tx.get(WorkItem, self.pharmacy_work_item_id)
            if self.pharmacy_work_item_id
            else None
        )

        self.status = "expired"
        self.expiry_reason = reason
        if review_item is not None and review_item.status in ("OPEN", "IN_PROGRESS"):
            review_item.cancel(
                reason=f"{reason} (review WorkItem {review_item.item_id})"
            )
        if dispensing_item is not None and dispensing_item.status in (
            "OPEN",
            "IN_PROGRESS",
        ):
            dispensing_item.cancel(
                reason=f"{reason} (dispensing WorkItem {dispensing_item.item_id})"
            )


# =====================================================================
# Quadrant 3 (Peripheral · Symbolic): ServiceInterface (OpenAPI 3.1)
# =====================================================================
@clinical_rx.service_interface
class DrugInteractionService(ServiceInterface):
    """Deterministic external drug-drug / drug-allergy screening service (read-only)."""

    @readonly
    def check_interaction(
        self,
        patient_allergies: list[str],
        drug_code: str,
        dose_mg: float,
    ) -> InteractionReport: ...


# =====================================================================
# Quadrant 4 (Peripheral · Connectionist): AgentInterfaces (A2A Cards)
# =====================================================================
@clinical_rx.agent_interface
class ChiefPharmacistOrgan(AgentInterface):
    """Internal chief pharmacist human approval terminal (trusted organ)."""

    trust = "organ"
    protocol = "human/his-terminal"

    @skill(
        input_modes=("review_card", "clinical_summary"),
        output_modes=("approval_decision", "review_note"),
    )
    def review_high_risk_prescription(self) -> str:
        """Review a high-dose (>500mg) prescription card and return approved/rejected
        with a clinical rationale.  The decision is written back through
        ``Prescription.record_chief_review``; the organ never receives a raw OSDK."""


@clinical_rx.agent_interface
class ExternalPharmacyCounterparty(AgentInterface):
    """Independent partner pharmacy (zero-trust counterparty).

    It accepts ONLY a standardized de-identified ``DispensingEnvelope`` and returns
    a dispense receipt or rejection.  It never receives patient identity.
    """

    trust = "counterparty"
    protocol = "open-ontology-rea-waist/v1"

    @skill(
        input_modes=("dispensing_envelope",),
        output_modes=("dispense_receipt", "dispense_rejection"),
    )
    def receive_dispensing_envelope(self) -> str:
        """Accept a standardized de-identified dispensing envelope, dispense the drug,
        and return a receipt (or a reasoned rejection)."""


# =====================================================================
# Governed entry actions (sole write gateway)
# =====================================================================
@clinical_rx.action(
    roles=("PharmacistRole",),
    description="Register an outpatient with allergy history; direct PII stays inside the brain.",
)
def create_patient(
    tx: TxContext,
    patient_id: str,
    name: str,
    allergies: list[str] | None = None,
    id_card_no: str = "",
    phone: str = "",
) -> str:
    if tx.get(Patient, patient_id) is not None:
        raise InvariantError(
            f"Patient {patient_id!r} already exists", code="PATIENT_ALREADY_EXISTS"
        )
    if not name.strip():
        raise InvariantError("Patient name is required", code="PATIENT_NAME_REQUIRED")
    tx.add(
        Patient(
            patient_id=patient_id,
            name=name,
            allergies=list(allergies or []),
            id_card_no=id_card_no,
            phone=phone,
        )
    )
    return patient_id


@clinical_rx.action(
    roles=("PharmacistRole",),
    description="Create a draft prescription for a registered outpatient.",
)
def create_prescription(
    tx: TxContext,
    prescription_id: str,
    patient_id: str,
    drug_code: str,
    dose_mg: float,
    prescribed_by: str,
    quantity: int = 1,
    dosage_instruction: str = "",
    expires_at: datetime | None = None,
) -> str:
    tx.require(Patient, patient_id)
    if tx.get(Prescription, prescription_id) is not None:
        raise InvariantError(
            f"Prescription {prescription_id!r} already exists",
            code="PRESCRIPTION_ALREADY_EXISTS",
        )
    if dose_mg <= 0:
        raise InvariantError("dose_mg must be > 0", code="PRESCRIPTION_DOSE_POSITIVE")
    if quantity <= 0:
        raise InvariantError(
            "quantity must be > 0", code="PRESCRIPTION_QUANTITY_POSITIVE"
        )
    if not drug_code.strip():
        raise InvariantError("drug_code is required", code="DRUG_CODE_REQUIRED")
    if not prescribed_by.strip():
        raise InvariantError("prescribed_by is required", code="PRESCRIBER_REQUIRED")

    deadline = (
        _ensure_utc(expires_at)
        if expires_at is not None
        else _utcnow() + timedelta(hours=DEFAULT_VALIDITY_HOURS)
    )
    tx.add(
        Prescription(
            prescription_id=prescription_id,
            patient_id=patient_id,
            drug_code=drug_code,
            dose_mg=dose_mg,
            prescribed_by=prescribed_by,
            quantity=quantity,
            dosage_instruction=dosage_instruction,
            status="draft",
            expires_at=deadline,
        )
    )
    return prescription_id


# =====================================================================
# Quadrant 2 (CNS · Connectionist): Internal Role + natural-language SOP
# =====================================================================
@clinical_rx.role
class PharmacistRole(Role):
    """Internal reviewing pharmacist (审方药师).

    Screens drug interactions, enforces the high-dose chief-pharmacist gate, and
    releases only de-identified dispensing envelopes to the external pharmacy.
    """

    allowed_actions = (
        create_patient,
        create_prescription,
        Prescription.submit_review,
        Prescription.approve,
        Prescription.reject,
        Prescription.begin_dispensing,
        Prescription.confirm_dispensed,
        Prescription.expire,
        WorkItem.start,
        WorkItem.complete,
        WorkItem.cancel,
    )
    can_delegate_to = (ChiefPharmacistOrgan, ExternalPharmacyCounterparty)

    @sop(trigger="A prescription enters pending_review in the PharmacistRole inbox")
    def review_prescription(self) -> str:
        """
        1. Call DrugInteractionService.check_interaction through the read-only OSDK path
           (sdk.call_readonly_service) with the patient's allergy history, drug_code and
           dose_mg. This is a pure query: never create a WorkItem for it.
        2. If the report is contraindicated, or the patient's allergy history contains
           drug_code, call Prescription.reject with a concrete clinical reason and stop.
        3. If dose_mg > 500mg, verify that Prescription.submit_review already dispatched
           the review_high_risk_prescription WorkItem to ChiefPharmacistOrgan. Never call
           Prescription.approve until chief_review_status == "approved".
        4. For normal prescriptions, or high-dose prescriptions whose chief review is
           approved, call Prescription.approve.
        5. When the prescription is to be released, call Prescription.begin_dispensing so
           a standardized de-identified DispensingEnvelope WorkItem is pushed to
           ExternalPharmacyCounterparty.
        """

    @sop(trigger="ExternalPharmacyCounterparty returns a dispense receipt or rejection WorkItem")
    def reconcile_dispensing_receipt(self) -> str:
        """
        1. Read the pharmacy WorkItem and verify its prescription_ref maps to a
           prescription currently in "dispensing".
        2. On a successful receipt, call Prescription.confirm_dispensed with receipt_id;
           this closes the pharmacy WorkItem in the same governed transaction.
        3. On a pharmacy rejection, do NOT mark the prescription dispensed. Keep the
           rejection reason on the WorkItem and let the ClockDaemon expire the
           prescription after its validity deadline.
        4. Never ask the counterparty for patient identity: the dispensing envelope is
           de-identified by design and contains no name, ID card, phone or patient_id.
        """


# =====================================================================
# Global invariants (backstops that cannot be bypassed by method overrides)
# =====================================================================
@clinical_rx.invariant(code="HIGH_RISK_REQUIRES_CHIEF_REVIEW")
def high_risk_requires_chief_review(tx: TxContext) -> None:
    for rx in tx.query(Prescription):
        if (
            rx.dose_mg > HIGH_RISK_DOSE_MG
            and rx.status in ("approved", "dispensing", "dispensed")
            and rx.chief_review_status != "approved"
        ):
            raise InvariantError(
                f"Prescription {rx.prescription_id} is {rx.status!r} with dose "
                f"{rx.dose_mg}mg but has no approved ChiefPharmacistOrgan review",
                code="HIGH_RISK_REQUIRES_CHIEF_REVIEW",
            )


@clinical_rx.invariant(code="CHIEF_REVIEW_EVIDENCE_REQUIRED")
def chief_review_evidence_required(tx: TxContext) -> None:
    for rx in tx.query(Prescription):
        if rx.chief_review_status != "approved":
            continue
        item = (
            tx.get(WorkItem, rx.review_work_item_id)
            if rx.review_work_item_id
            else None
        )
        if (
            item is None
            or item.status != "COMPLETED"
            or item.result_payload.get("decision") != "approved"
        ):
            raise InvariantError(
                f"Prescription {rx.prescription_id} claims chief approval without a "
                "completed review WorkItem carrying decision='approved'",
                code="CHIEF_REVIEW_EVIDENCE_REQUIRED",
            )


@clinical_rx.invariant(code="PRESCRIPTION_DOSE_POSITIVE")
def prescription_dose_positive(tx: TxContext) -> None:
    for rx in tx.query(Prescription):
        if rx.dose_mg <= 0:
            raise InvariantError(
                f"Prescription {rx.prescription_id} has non-positive dose {rx.dose_mg}",
                code="PRESCRIPTION_DOSE_POSITIVE",
            )


@clinical_rx.invariant(code="DISPENSED_RECEIPT_REQUIRED")
def dispensed_receipt_required(tx: TxContext) -> None:
    for rx in tx.query(Prescription):
        if rx.status == "dispensed" and not rx.dispense_receipt_id.strip():
            raise InvariantError(
                f"Prescription {rx.prescription_id} is dispensed without a pharmacy receipt",
                code="DISPENSED_RECEIPT_REQUIRED",
            )
