"""Clinical outpatient prescription Runtime assembly (PSM body for the pure-PIM brain).

AI-FDE deliverable for ``examples/_archive/clinical_rx/domain/clinical_rx_domain.py``.  It provides the
zero-argument factory ``build_runtime() -> OntologyRuntime`` used by the AI-FDE MCP tools
and wires the untouched PIM brain to a concrete hospital body:

* ``DrugInteractionService``       -> ``ServiceAdapter`` (pure ``@readonly`` screening)
* ``PharmacistRole``               -> ``RoleRunner``  (deterministic SOP execution via OSDK)
* ``ChiefPharmacistOrgan``         -> ``OrganAdapter`` (trust="organ", human approval terminal)
* ``ExternalPharmacyCounterparty`` -> ``CounterpartyAdapter`` (trust="counterparty")
* Runtime ``Clock``                -> 24h dispensing-validity expiry rule

Hard architectural red lines honoured here
------------------------------------------
* The pure PIM file is read-only: not a single byte of business logic is duplicated or altered.
* Downlink (Brain -> organ / partner pharmacy) is ALWAYS a Post-Commit ``WorkItem`` push.
  There is no network IO inside a DB transaction and no polling loop / timer thread.
* Uplink (organ / partner pharmacy -> Brain) is ALWAYS an Actor-scoped ``OSDK`` call to a
  governed ``@action``.  Neither the organ nor the counterparty ever receives an ``OSDK``.
* The counterparty sees only the standardized, de-identified ``DispensingEnvelope`` -- never
  ``name``, ``id_card_no``, ``phone``, ``patient_id`` or any internal ontology handle.
* The 24h validity policy is applied at the Runtime intake seam; the PIM's 72h default is only
  a fallback for callers that explicitly set ``expires_at`` themselves.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Sequence

from pydantic import BaseModel

from examples._archive.clinical_rx.domain.clinical_rx_domain import (
    HIGH_RISK_DOSE_MG,
    ChiefPharmacistOrgan,
    DrugInteractionService,
    ExternalPharmacyCounterparty,
    InteractionReport,
    Patient,
    PharmacistRole,
    Prescription,
    clinical_rx,
)
from openontology import Actor, Value, WorkItem
from openontology.errors import (
    GovernanceViolationError,
    NotFoundError,
)
from openontology.runtime import (
    Clock,
    CounterpartyAdapter,
    CounterpartyEnvelope,
    CounterpartyResponse,
    LLMResponse,
    OntologyRuntime,
    OrganAdapter,
    OrganCommand,
    RoleRunner,
    RunnerTrace,
    ServiceAdapter,
    StepRecord,
    ToolCall,
)
from openontology.runtime.runner import build_role_system_prompt

# ---------------------------------------------------------------------------
# Enterprise policy constants
# ---------------------------------------------------------------------------
#: Outpatient prescriptions must be reviewed + dispensed inside this window.
DISPENSING_TIMEOUT_HOURS = 24
DISPENSING_TIMEOUT = timedelta(hours=DISPENSING_TIMEOUT_HOURS)
EXPIRY_REASON = "dispensing_timeout"

#: Direct patient identifiers that must never cross the counterparty boundary.
FORBIDDEN_COUNTERPARTY_KEYS: frozenset[str] = frozenset(
    {
        "patient_id",
        "patient_name",
        "name",
        "id_card_no",
        "phone",
        "mobile",
        "allergies",  # only the standardized ``allergy_alerts`` field is allowed
    }
)

_EXPIRABLE_STATUSES = frozenset({"pending_review", "approved", "dispensing"})
_TERMINAL_STATUSES = frozenset({"dispensed", "rejected", "expired"})


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _parse_dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return _utc(value)
    if isinstance(value, str):
        try:
            return _utc(datetime.fromisoformat(value.replace("Z", "+00:00")))
        except ValueError:
            return None
    return None


def _jsonable(value: Any) -> Any:
    if isinstance(value, (Value, BaseModel)):
        return value.model_dump(mode="json")
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(v) for v in value]
    return value


def _parse_json(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if not isinstance(value, str):
        return {}
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return dict(parsed) if isinstance(parsed, Mapping) else {}


def _tool_messages(messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [dict(m) for m in messages if m.get("role") == "tool"]


def _tool_called(messages: Sequence[Mapping[str, Any]], name: str) -> bool:
    return any(str(m.get("name") or "") == name for m in _tool_messages(messages))


# =====================================================================
# 1. Peripheral Symbolic: DrugInteractionService -> ServiceAdapter
# =====================================================================
class DrugInteractionScreener:
    """Deterministic offline stand-in for the hospital's drug-interaction engine.

    The implementation is intentionally pure and read-only: it only inspects its arguments
    and returns an :class:`InteractionReport`.  It never creates a ``WorkItem``, never opens
    a DB session and never calls the network.  In production this class is replaced by the
    vendor SDK behind the *same* ``ServiceAdapter`` seam.
    """

    #: Narrow-therapeutic-index drugs whose high dose needs an explicit chief review.
    NARROW_THERAPEUTIC_LIMITS_MG: Mapping[str, float] = {
        "morphine": HIGH_RISK_DOSE_MG,
        "fentanyl": 0.2,
        "warfarin": 10.0,
        "digoxin": 0.25,
    }

    def check_interaction(
        self,
        patient_allergies: list[str],
        drug_code: str,
        dose_mg: float,
    ) -> InteractionReport:
        drug = str(drug_code or "").strip().lower()
        normalized_allergies = {str(a).strip().lower() for a in patient_allergies if str(a).strip()}
        findings: list[str] = []

        if drug and drug in normalized_allergies:
            findings.append(f"documented allergy to {drug_code}")
            return InteractionReport(
                risk_level="contraindicated",
                contraindicated=True,
                findings=findings,
            )

        if float(dose_mg) > HIGH_RISK_DOSE_MG:
            findings.append(
                f"high dose {dose_mg}mg exceeds the {HIGH_RISK_DOSE_MG}mg chief-review threshold"
            )

        therapeutic_limit = self.NARROW_THERAPEUTIC_LIMITS_MG.get(drug)
        if therapeutic_limit is not None and float(dose_mg) > therapeutic_limit:
            findings.append(
                f"narrow-therapeutic-index limit for {drug_code} is {therapeutic_limit}mg"
            )

        risk_level = "high" if findings else "low"
        return InteractionReport(
            risk_level=risk_level,
            contraindicated=False,
            findings=findings,
        )


# =====================================================================
# 2. Peripheral Connectionist: ChiefPharmacistOrgan -> OrganAdapter
# =====================================================================
class ChiefPharmacistOrganAdapter(OrganAdapter):
    """Human chief-pharmacist approval terminal (``trust="organ"``).

    The organ is deliberately ontology-oblivious: it receives a flat :class:`OrganCommand`
    with a clinical summary, and has no ``OSDK``, runtime handle or entity reference.  The
    human decision is written back by this adapter through the governed
    ``Prescription.record_chief_review`` @action, which closes the review ``WorkItem`` and is
    audited in the immutable ledger.
    """

    def __init__(self) -> None:
        super().__init__(executor=None, channel="human/his-terminal")
        self.decisions: list[dict[str, Any]] = []

    # -- inbox helpers ---------------------------------------------------
    def pending_for(self, prescription_id: str) -> OrganCommand | None:
        for command in self.pending_commands:
            if str(command.context.get("prescription_id") or "") == str(prescription_id):
                return command
        return None

    def _resolve_command(
        self,
        *,
        command_id: str | None,
        prescription_id: str | None,
    ) -> OrganCommand:
        if command_id:
            for command in self.pending_commands:
                if command.command_id == command_id:
                    return command
            raise NotFoundError(
                f"No pending chief-pharmacist command {command_id!r}",
                code="ORGAN_COMMAND_NOT_FOUND",
            )
        if prescription_id:
            command = self.pending_for(prescription_id)
            if command is not None:
                return command
        raise NotFoundError(
            f"No pending chief-pharmacist review for prescription {prescription_id!r}",
            code="ORGAN_COMMAND_NOT_FOUND",
        )

    # -- human decision write-back --------------------------------------
    def submit_decision(
        self,
        runtime: OntologyRuntime,
        *,
        decision: str,
        command_id: str | None = None,
        prescription_id: str | None = None,
        comment: str = "",
        responder_id: str = "chief:pharmacist",
    ) -> dict[str, Any]:
        """Simulate the HIS human click and write the conclusion via a governed @action."""
        if decision not in ("approved", "rejected"):
            raise ValueError("decision must be 'approved' or 'rejected'")
        command = self._resolve_command(command_id=command_id, prescription_id=prescription_id)
        rx_id = str(command.context.get("prescription_id") or prescription_id or "")

        sdk = runtime.osdk(
            Actor(
                actor_id=f"organ:chief:{responder_id}",
                role="ChiefPharmacistOrgan",
                # The organ sees the clinical summary, not the patient's masked PII.
                unmasked=False,
            )
        )
        result = sdk.actions.invoke(
            "Prescription.record_chief_review",
            prescription_id=rx_id,
            decision=decision,
            comment=comment,
            work_item_id=command.command_id,
        )
        self.pending_commands = [
            c for c in self.pending_commands if c.command_id != command.command_id
        ]
        self.decisions.append(
            {
                "command_id": command.command_id,
                "prescription_id": rx_id,
                "decision": decision,
                "comment": comment,
            }
        )
        return result.model_dump(mode="json")

    # -- generic OrganAdapter async API compatibility --------------------
    def submit_async_result(
        self,
        runtime: OntologyRuntime,
        *,
        command_id: str,
        responder_id: str,
        approved: bool,
        summary: str = "",
        artifacts: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Route the generic async-human API through the governed clinical write-back."""
        return self.submit_decision(
            runtime,
            command_id=command_id,
            decision="approved" if approved else "rejected",
            comment=summary,
            responder_id=responder_id,
        )


# =====================================================================
# 3. Peripheral Connectionist: ExternalPharmacyCounterparty -> CounterpartyAdapter
# =====================================================================
class DispensingNegotiator:
    """In-memory stand-in for the partner pharmacy's own dispensing robot.

    It receives **only** a :class:`CounterpartyEnvelope`; it has no runtime, no ``OSDK`` and
    no DB session.  It dispenses the standardized envelope and returns a receipt (or a
    reasoned rejection) as plain data.
    """

    def __call__(self, envelope: CounterpartyEnvelope) -> CounterpartyResponse:
        payload = dict(envelope.rea_payload.get("envelope") or {})
        prescription_ref = str(payload.get("prescription_ref") or "")
        if not prescription_ref or not payload.get("drug_code"):
            return CounterpartyResponse(
                accepted=False,
                message="Rejected malformed dispensing envelope",
                counter_terms={"reason": "MALFORMED_ENVELOPE"},
            )
        receipt_id = f"RCPT-{prescription_ref}"
        return CounterpartyResponse(
            accepted=True,
            message=f"Partner pharmacy dispensed envelope {envelope.envelope_id}",
            counter_terms={
                "receipt_id": receipt_id,
                "prescription_ref": prescription_ref,
                "dispensed": True,
            },
        )


_DEFAULT_NEGOTIATOR = object()


class ExternalPharmacyCounterpartyAdapter(CounterpartyAdapter):
    """Zero-trust partner-pharmacy adapter (``trust="counterparty"``).

    The adapter enforces the standardized, de-identified envelope contract *before* any
    external call: only ``schema_version`` + ``envelope`` cross the boundary, and any direct
    patient identifier is rejected as a governance violation.  The partner pharmacy never
    receives an ``OSDK``, a runtime object or an internal entity.
    """

    def __init__(self, negotiator: Any = _DEFAULT_NEGOTIATOR) -> None:
        resolved = DispensingNegotiator() if negotiator is _DEFAULT_NEGOTIATOR else negotiator
        super().__init__(negotiator=resolved)  # type: ignore[arg-type]
        self.responses: dict[str, CounterpartyResponse] = {}
        self.blocked_work_items: list[dict[str, Any]] = []

    # -- strict boundary validation --------------------------------------
    @staticmethod
    def _find_forbidden_keys(value: Any, *, path: str = "envelope") -> list[str]:
        found: list[str] = []
        if isinstance(value, Mapping):
            for key, child in value.items():
                key_str = str(key)
                if key_str in FORBIDDEN_COUNTERPARTY_KEYS:
                    found.append(f"{path}.{key_str}")
                found.extend(ExternalPharmacyCounterpartyAdapter._find_forbidden_keys(child, path=f"{path}.{key_str}"))
        elif isinstance(value, (list, tuple)):
            for idx, child in enumerate(value):
                found.extend(
                    ExternalPharmacyCounterpartyAdapter._find_forbidden_keys(
                        child, path=f"{path}[{idx}]"
                    )
                )
        return found

    @classmethod
    def _extract_standard_envelope(cls, work_item: Mapping[str, Any]) -> dict[str, Any]:
        raw = dict(work_item.get("payload") or {})
        schema_version = str(raw.get("schema_version") or "")
        envelope = raw.get("envelope")
        if schema_version != "dispensing-envelope/v1":
            raise GovernanceViolationError(
                f"Counterparty payload schema_version {schema_version!r} is not "
                "'dispensing-envelope/v1'",
                code="NON_STANDARD_ENVELOPE",
            )
        if not isinstance(envelope, Mapping):
            raise GovernanceViolationError(
                "Counterparty payload must contain a single standardized 'envelope' object",
                code="NON_STANDARD_ENVELOPE",
            )
        clean = dict(envelope)
        envelope_schema = str(clean.get("schema_version") or schema_version)
        if envelope_schema != "dispensing-envelope/v1":
            raise GovernanceViolationError(
                f"Envelope schema_version {envelope_schema!r} is not standardized",
                code="NON_STANDARD_ENVELOPE",
            )
        forbidden = cls._find_forbidden_keys(clean)
        if forbidden:
            raise GovernanceViolationError(
                "De-identification violation: counterparty envelope exposes "
                f"{', '.join(sorted(forbidden))}",
                code="COUNTERPARTY_PII_LEAK",
            )
        return {"schema_version": "dispensing-envelope/v1", "envelope": clean}

    # -- Post-Commit dispatch -------------------------------------------
    def handle_work_item(
        self,
        runtime: OntologyRuntime,
        work_item: dict[str, Any],
    ) -> CounterpartyEnvelope | None:
        item_id = str(work_item["item_id"])
        cp_name = str(work_item["to_target"])

        try:
            rea_payload = self._extract_standard_envelope(work_item)
        except Exception as exc:
            entry = {
                "item_id": item_id,
                "error_code": getattr(exc, "code", type(exc).__name__),
                "message": str(exc),
            }
            self.blocked_work_items.append(entry)
            self._reject_work_item(runtime, work_item, str(exc))
            return None

        envelope = CounterpartyEnvelope(
            protocol=self.spec.protocol if self.spec else self.PROTOCOL,
            envelope_id=item_id,
            counterparty=cp_name,
            skill=str(work_item.get("operation") or ""),
            proposal=str(work_item.get("summary") or ""),
            rea_payload=rea_payload,
        )
        self.sent_envelopes.append(envelope)

        if self._negotiator is None:
            return envelope

        sdk = runtime.osdk(
            Actor(
                actor_id=f"counterparty:{cp_name}",
                role="admin",
                unmasked=True,
            )
        )
        if work_item.get("status") == "OPEN":
            sdk.work_items.start(item_id)
        response = self._negotiator(envelope)
        self.responses[item_id] = response
        if response.accepted:
            receipt_id = str(dict(response.counter_terms or {}).get("receipt_id") or "")
            sdk.work_items.complete(
                item_id,
                resolution=response.message,
                result_payload={
                    "accepted": True,
                    "receipt_id": receipt_id,
                    "terms": dict(response.counter_terms),
                },
            )
        else:
            sdk.work_items.reject(
                item_id,
                reason=response.message,
                result_payload={
                    "accepted": False,
                    "counter_terms": dict(response.counter_terms),
                },
            )
        return envelope

    def _reject_work_item(
        self,
        runtime: OntologyRuntime,
        work_item: Mapping[str, Any],
        reason: str,
    ) -> None:
        """Fail closed: reject the offending WorkItem without leaking its payload."""
        item_id = str(work_item.get("item_id") or "")
        if not item_id:
            return
        try:
            sdk = runtime.osdk(
                Actor(actor_id="adapter:counterparty-guard", role="admin", unmasked=True)
            )
            if work_item.get("status") == "OPEN":
                sdk.work_items.start(item_id)
            sdk.work_items.reject(
                item_id,
                reason=f"De-identification guard blocked the envelope: {reason}",
                result_payload={"error_code": "COUNTERPARTY_PII_LEAK"},
            )
        except Exception:
            # The guard must never break the Post-Commit bus; the block is recorded above.
            return


# =====================================================================
# 4. Internal CNS Role: PharmacistRole -> RoleRunner (SOP orchestration)
# =====================================================================
READONLY_TOOL_NAME = "DrugInteractionService.check_interaction"


class PharmacistSOPLLM:
    """Deterministic ``LLMClient`` that executes the two PIM @sop procedures.

    The stub is intentionally stateless: it derives the next governed step from the
    conversation (initial clinical context + tool results).  It performs **no** IO itself;
    every action is executed by :class:`PharmacistRoleRunner` through an Actor-scoped OSDK.
    """

    def complete(
        self,
        *,
        system_prompt: str,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]],
    ) -> LLMResponse:
        context = _parse_json(messages[0].get("content") if messages else "")
        action = str(context.get("action") or "review")

        if action == "reconcile":
            if not _tool_called(messages, "Prescription.confirm_dispensed"):
                return LLMResponse(
                    text="Recording the partner-pharmacy receipt per SOP.",
                    tool_calls=(
                        ToolCall(
                            "Prescription.confirm_dispensed",
                            {
                                "prescription_id": context.get("prescription_id", ""),
                                "receipt_id": context.get("receipt_id", ""),
                            },
                        ),
                    ),
                )
            return LLMResponse(text="Dispensing receipt reconciled.")

        # ---- review_prescription SOP ----------------------------------
        if not _tool_called(messages, READONLY_TOOL_NAME):
            return LLMResponse(
                text="Step 1: screening drug interactions through the read-only OSDK path.",
                tool_calls=(
                    ToolCall(
                        READONLY_TOOL_NAME,
                        {
                            "patient_allergies": list(context.get("allergies") or []),
                            "drug_code": context.get("drug_code", ""),
                            "dose_mg": float(context.get("dose_mg") or 0.0),
                        },
                    ),
                ),
            )

        screen_message = next(
            m for m in reversed(_tool_messages(messages)) if m.get("name") == READONLY_TOOL_NAME
        )
        report = _parse_json(screen_message.get("content"))
        if "error" in report:
            return LLMResponse(text=f"Screening failed: {report.get('message') or report['error']}")

        drug = str(context.get("drug_code") or "").strip().lower()
        allergies = {str(a).strip().lower() for a in (context.get("allergies") or [])}
        contraindicated = bool(report.get("contraindicated")) or (drug and drug in allergies)
        if contraindicated:
            if not _tool_called(messages, "Prescription.reject"):
                findings = ", ".join(str(f) for f in (report.get("findings") or []))
                return LLMResponse(
                    text="Contraindication detected: rejecting the prescription.",
                    tool_calls=(
                        ToolCall(
                            "Prescription.reject",
                            {
                                "prescription_id": context.get("prescription_id", ""),
                                "reason": (
                                    "DrugInteractionService contraindication"
                                    + (f": {findings}" if findings else "")
                                ),
                            },
                        ),
                    ),
                )
            return LLMResponse(text="Prescription rejected on clinical grounds.")

        status = str(context.get("status") or "")
        chief_status = str(context.get("chief_review_status") or "not_required")
        dose = float(context.get("dose_mg") or 0.0)

        if status == "draft":
            return LLMResponse(text="Prescription is still a draft; submit it for review first.")
        if status in _TERMINAL_STATUSES:
            return LLMResponse(text=f"Prescription is already {status}.")
        if status == "dispensing":
            return LLMResponse(text="Prescription is already dispensed to the partner pharmacy.")

        # Step 3: high-dose gate - never approve before the organ's positive decision.
        if dose > HIGH_RISK_DOSE_MG and chief_status != "approved" and status == "pending_review":
            return LLMResponse(
                text=(
                    "High-dose prescription is awaiting ChiefPharmacistOrgan approval; "
                    "no approval is issued by the pharmacist."
                )
            )

        if status == "pending_review":
            if not _tool_called(messages, "Prescription.approve"):
                return LLMResponse(
                    text="Step 4: interaction screen clear, approving the prescription.",
                    tool_calls=(
                        ToolCall(
                            "Prescription.approve",
                            {
                                "prescription_id": context.get("prescription_id", ""),
                                "note": (
                                    "DrugInteractionService: "
                                    f"risk_level={report.get('risk_level', 'low')}"
                                ),
                            },
                        ),
                    ),
                )
            approve_message = next(
                m for m in reversed(_tool_messages(messages)) if m.get("name") == "Prescription.approve"
            )
            approve_result = _parse_json(approve_message.get("content"))
            if "error" in approve_result:
                return LLMResponse(
                    text=(
                        "Approval was blocked by a governed invariant: "
                        f"{approve_result.get('message') or approve_result['error']}"
                    )
                )

        # Step 5: release only the standardized de-identified envelope.
        if not _tool_called(messages, "Prescription.begin_dispensing"):
            return LLMResponse(
                text="Releasing a de-identified dispensing envelope to the partner pharmacy.",
                tool_calls=(
                    ToolCall(
                        "Prescription.begin_dispensing",
                        {"prescription_id": context.get("prescription_id", "")},
                    ),
                ),
            )
        return LLMResponse(text="Prescription released to the partner pharmacy.")


class PharmacistRoleRunner(RoleRunner):
    """``RoleRunner`` variant that also exposes pure ``@readonly`` services to the SOP.

    The base runner only knows governed ``@action`` tools.  The clinical SOP explicitly asks
    the pharmacist to call ``DrugInteractionService.check_interaction`` through
    ``sdk.call_readonly_service`` (zero side effects, zero ``WorkItem``), so this subclass
    handles that one synthetic tool name while delegating every mutation to the Actor-scoped
    OSDK exactly like the base class.
    """

    def _run_with_sdk(
        self,
        *,
        runtime: OntologyRuntime,
        role_spec: Any,
        sdk: Any,
        user_prompt: str,
        work_item_id: str | None,
    ) -> RunnerTrace:
        system_prompt = build_role_system_prompt(role_spec)
        tools = list(sdk.tools())
        tools.append(
            {
                "name": READONLY_TOOL_NAME,
                "description": (
                    "Pure read-only drug-allergy / drug-interaction screening. "
                    "No side effects, no WorkItem."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "patient_allergies": {"type": "array", "items": {"type": "string"}},
                        "drug_code": {"type": "string"},
                        "dose_mg": {"type": "number"},
                    },
                    "required": ["patient_allergies", "drug_code", "dose_mg"],
                },
            }
        )
        messages: list[dict[str, Any]] = [{"role": "user", "content": user_prompt}]
        steps: list[StepRecord] = []
        final_text = ""

        for _ in range(self.max_steps):
            response = self.llm.complete(
                system_prompt=system_prompt,
                messages=messages,
                tools=tools,
            )
            final_text = response.text
            if not response.tool_calls:
                break

            messages.append(
                {
                    "role": "assistant",
                    "content": response.text,
                    "tool_calls": [
                        {"name": tc.name, "arguments": tc.arguments}
                        for tc in response.tool_calls
                    ],
                }
            )
            for tool_call in response.tool_calls:
                try:
                    if tool_call.name == READONLY_TOOL_NAME:
                        operation = tool_call.name.split(".", 1)[1]
                        raw = sdk.call_readonly_service(
                            DrugInteractionService,
                            operation,
                            **tool_call.arguments,
                        )
                        payload = _jsonable(raw)
                    else:
                        result = sdk.actions.invoke(tool_call.name, **tool_call.arguments)
                        payload = result.model_dump(mode="json")
                    steps.append(
                        StepRecord(
                            tool_name=tool_call.name,
                            arguments=dict(tool_call.arguments),
                            ok=True,
                            result=payload,
                        )
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "name": tool_call.name,
                            "content": json.dumps(payload, ensure_ascii=False, default=str),
                        }
                    )
                except Exception as exc:
                    error_payload = {
                        "error": getattr(exc, "code", type(exc).__name__),
                        "message": str(exc),
                    }
                    steps.append(
                        StepRecord(
                            tool_name=tool_call.name,
                            arguments=dict(tool_call.arguments),
                            ok=False,
                            result=error_payload,
                        )
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "name": tool_call.name,
                            "content": json.dumps(error_payload, ensure_ascii=False),
                        }
                    )

        final_status: str | None = None
        if work_item_id is not None:
            admin_sdk = runtime.osdk(Actor(actor_id="__runner__", role="admin", unmasked=True))
            work_item = admin_sdk.work_items.get(work_item_id)
            if work_item is not None:
                final_status = str(work_item["status"])

        return RunnerTrace(
            role=role_spec.name,
            actor_id=sdk.actor.actor_id,
            work_item_id=work_item_id,
            final_text=final_text,
            steps=tuple(steps),
            work_item_status=final_status,
        )

    # -- high-level SOP entry points ------------------------------------
    def review_prescription(
        self,
        runtime: OntologyRuntime,
        prescription_id: str,
        *,
        actor_id: str = "agent:PharmacistRole",
    ) -> RunnerTrace:
        """Wake the pharmacist SOP for one prescription, exclusively via OSDK."""
        sdk = runtime.osdk(Actor(actor_id=actor_id, role="PharmacistRole"))
        rx = sdk.objects(Prescription).get(prescription_id)
        if rx is None:
            raise NotFoundError(
                f"Prescription {prescription_id!r} not found",
                code="PRESCRIPTION_NOT_FOUND",
            )
        patient = sdk.objects(Patient).get(str(rx.get("patient_id") or ""))
        context = {
            "action": "review",
            "prescription_id": prescription_id,
            "patient_id": rx.get("patient_id"),
            "drug_code": rx.get("drug_code"),
            "dose_mg": rx.get("dose_mg"),
            "quantity": rx.get("quantity"),
            "allergies": list(patient.get("allergies") or []) if patient is not None else [],
            "status": rx.get("status"),
            "chief_review_status": rx.get("chief_review_status"),
            "review_work_item_id": rx.get("review_work_item_id"),
            "pharmacy_work_item_id": rx.get("pharmacy_work_item_id"),
        }
        return self.run_direct(
            runtime,
            "PharmacistRole",
            json.dumps(context, ensure_ascii=False, default=str),
            actor_id=actor_id,
        )

    def reconcile_dispensing(
        self,
        runtime: OntologyRuntime,
        prescription_id: str,
        *,
        actor_id: str = "agent:PharmacistRole",
    ) -> RunnerTrace | None:
        """Reconcile the partner-pharmacy receipt (SOP 2) and close the WorkItem."""
        sdk = runtime.osdk(Actor(actor_id=actor_id, role="PharmacistRole"))
        rx = sdk.objects(Prescription).get(prescription_id)
        if rx is None:
            raise NotFoundError(
                f"Prescription {prescription_id!r} not found",
                code="PRESCRIPTION_NOT_FOUND",
            )
        item_id = str(rx.get("pharmacy_work_item_id") or "")
        if not item_id:
            return None
        item = sdk.objects(WorkItem).get(item_id)
        if item is None:
            return None
        if str(item.get("status")) == "REJECTED":
            return None

        result_payload = dict(item.get("result_payload") or {})
        receipt_id = str(result_payload.get("receipt_id") or "")
        if not receipt_id:
            terms = dict(result_payload.get("terms") or {})
            receipt_id = str(terms.get("receipt_id") or "")
        if not receipt_id:
            match = re.search(r"dispensed:([^\s,;]+)", str(item.get("resolution") or ""))
            receipt_id = match.group(1) if match else ""
        if not receipt_id:
            return None

        context = {
            "action": "reconcile",
            "prescription_id": prescription_id,
            "receipt_id": receipt_id,
            "status": rx.get("status"),
            "work_item_status": item.get("status"),
        }
        return self.run_direct(
            runtime,
            "PharmacistRole",
            json.dumps(context, ensure_ascii=False, default=str),
            actor_id=actor_id,
        )


# =====================================================================
# 5. Runtime Clock: 24h dispensing-validity expiry rule
# =====================================================================
class ClinicalClock(Clock):
    """First-class Clock with the concise ``clock.advance(hours=...)`` convenience API."""

    def advance(
        self,
        *,
        days: float = 0,
        hours: float = 0,
        minutes: float = 0,
        seconds: float = 0,
    ) -> list[Any]:
        """Advance logical time and execute every due governed job in order."""
        delta = timedelta(days=days, hours=hours, minutes=minutes, seconds=seconds)
        if delta.total_seconds() < 0:
            raise ValueError("Clock cannot move backwards")
        return self.advance_to(self.now + delta)


class ClinicalRxRuntime(OntologyRuntime):
    """Runtime with the hospital's 24h dispensing-validity policy on the Clock.

    * At the governed ``create_prescription`` intake seam, an omitted ``expires_at`` is
      defaulted to ``clock.now + 24h`` (the PIM's 72h fallback stays untouched and is still
      honoured when a caller passes an explicit value).
    * When a prescription enters ``pending_review`` the runtime registers a one-shot Clock
      deadline.  At the deadline the governed ``Prescription.expire`` @action runs through
      the OSDK as the ``ClockDaemon`` actor, cancelling any still-open review or dispensing
      WorkItem.  Terminal prescriptions cancel their job, so no polling and no dead jobs.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # Preserve the assembled clock instant but expose the concise ``advance(...)`` API.
        self.clock = ClinicalClock(self, start_time=self.clock.now)
        self._expiry_jobs: dict[str, str] = {}
        self.expiry_errors: list[dict[str, Any]] = []
        self.on_commit(self._schedule_expiry_on_commit)

    @property
    def scheduled_expiry_jobs(self) -> dict[str, str]:
        return dict(self._expiry_jobs)

    def execute(
        self,
        actor: Actor,
        action_ref: Any,
        *,
        dry_run: bool = False,
        **kwargs: Any,
    ):
        """Apply the enterprise 24h validity policy at the prescription intake seam."""
        try:
            spec = self.ontology.resolve_action(action_ref)
        except KeyError:
            return super().execute(actor, action_ref, dry_run=dry_run, **kwargs)

        if spec.name == "create_prescription" and kwargs.get("expires_at") is None:
            kwargs = dict(kwargs)
            kwargs["expires_at"] = _utc(self.clock.now) + DISPENSING_TIMEOUT
        return super().execute(actor, action_ref, dry_run=dry_run, **kwargs)

    # -- post-commit scheduling -----------------------------------------
    def _schedule_expiry_on_commit(self, result: Any) -> None:
        try:
            for diff in result.diff:
                if diff.entity_type != "Prescription":
                    continue
                status_after = str(diff.after.get("status") or "")
                if status_after in _TERMINAL_STATUSES:
                    self._cancel_expiry_job(diff.entity_id)
                elif status_after in _EXPIRABLE_STATUSES:
                    self._ensure_expiry_job(diff.entity_id)
        except Exception as exc:  # pragma: no cover - defensive: never break a committed action
            self.expiry_errors.append(
                {"stage": "schedule", "error": type(exc).__name__, "message": str(exc)}
            )

    def _ensure_expiry_job(self, prescription_id: str) -> None:
        if prescription_id in self._expiry_jobs:
            return
        sdk = self.osdk(Actor(actor_id="system:expiry-scheduler", role="admin", unmasked=True))
        prescription = sdk.objects(Prescription).get(prescription_id)
        if prescription is None:
            return
        deadline = _parse_dt(prescription.get("expires_at"))
        if deadline is None:
            self.expiry_errors.append(
                {
                    "stage": "schedule",
                    "prescription_id": prescription_id,
                    "error": "INVALID_EXPIRES_AT",
                }
            )
            return
        try:
            job_id = self.clock.schedule_at(
                deadline,
                actor=Actor(
                    actor_id="system:clock:clinical-rx",
                    role="ClockDaemon",
                    unmasked=True,
                ),
                action=Prescription.expire,
                prescription_id=prescription_id,
                now=deadline,
                reason=EXPIRY_REASON,
            )
        except Exception as exc:
            self.expiry_errors.append(
                {
                    "stage": "schedule",
                    "prescription_id": prescription_id,
                    "error": type(exc).__name__,
                    "message": str(exc),
                }
            )
            return
        self._expiry_jobs[prescription_id] = job_id

    def _cancel_expiry_job(self, prescription_id: str) -> None:
        job_id = self._expiry_jobs.pop(prescription_id, None)
        if job_id:
            self.clock.cancel(job_id)

    def bootstrap_expiry_jobs(self) -> None:
        """One-time startup scan: resume Clock deadlines for a pre-existing database.

        This is *not* polling: it runs once when the Runtime is assembled, then the Clock
        owns every deadline.  A fresh in-memory runtime has nothing to scan.
        """
        sdk = self.osdk(
            Actor(actor_id="system:expiry-bootstrap", role="admin", unmasked=True)
        )
        for status in sorted(_EXPIRABLE_STATUSES):
            for prescription in sdk.objects(Prescription).where(status=status).all():
                self._ensure_expiry_job(str(prescription.get("prescription_id") or ""))


# =====================================================================
# Factory
# =====================================================================
def build_runtime(
    *,
    db_url: str = "sqlite:///:memory:",
    start_time: datetime | None = None,
    pharmacist_llm: Any | None = None,
    organ_adapter: ChiefPharmacistOrganAdapter | None = None,
    pharmacy_adapter: ExternalPharmacyCounterpartyAdapter | None = None,
) -> OntologyRuntime:
    """Assemble the complete clinical outpatient Runtime.

    Calling ``build_runtime()`` with no arguments is the supported production/factory entry
    point used by the AI-FDE MCP tools.  Keyword seams exist only so deterministic tests can
    inject their own LLM / adapter instances.
    """
    runtime = ClinicalRxRuntime(
        clinical_rx,
        db_url=db_url,
        auto_dispatch=True,
        start_time=start_time,
    )

    # 1) Peripheral symbolic: pure read-only interaction screening.  The ServiceAdapter is
    #    only ever queried through sdk.call_readonly_service; it never creates a WorkItem.
    runtime.bind(
        DrugInteractionService,
        ServiceAdapter(DrugInteractionScreener(), actor_role="admin"),
    )

    # 2) Internal CNS Role: deterministic RoleRunner executing both @sop procedures.
    pharmacist_runner = PharmacistRoleRunner(pharmacist_llm or PharmacistSOPLLM())
    runtime.bind(PharmacistRole, pharmacist_runner)

    # 3) Controlled organ: human chief pharmacist terminal (trust="organ").
    chief_organ = organ_adapter or ChiefPharmacistOrganAdapter()
    runtime.bind(ChiefPharmacistOrgan, chief_organ)

    # 4) Zero-trust counterparty: partner pharmacy receiving only the de-identified envelope.
    pharmacy = pharmacy_adapter or ExternalPharmacyCounterpartyAdapter()
    runtime.bind(ExternalPharmacyCounterparty, pharmacy)

    # Convenience handles for tests / operations (the bindings remain the source of truth).
    runtime.pharmacist_runner = pharmacist_runner  # type: ignore[attr-defined]
    runtime.chief_pharmacist_organ = chief_organ  # type: ignore[attr-defined]
    runtime.external_pharmacy = pharmacy  # type: ignore[attr-defined]

    # Resume any deadlines already present in a persistent database (one-time scan only).
    runtime.bootstrap_expiry_jobs()
    return runtime
