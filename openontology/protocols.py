"""OpenOntology v4 Standard Horizontal Protocol Contracts (Pure PIM, Zero Runtime/IO).

Defines domain-agnostic, thin-waist cross-organization ``Value`` DTOs, ``ServiceInterface``
(OpenAPI 3.1 + ``@webhook``) contracts, and ``AgentInterface`` (A2A skills) contracts so
any pure-PIM ontology or ``openontology_stdlib`` package can implement or consume standard
protocols without pulling in runtime or transport dependencies (Gate 1 & Gate 2).
"""

from __future__ import annotations

from decimal import Decimal
import re
from typing import Any, Literal, Mapping

from .dsl import AgentInterface, ServiceInterface, Value, op, skill, webhook


# =====================================================================
# 1. Exchange Protocol — Bilateral Commercial Quoting, Award & Fulfillment
# =====================================================================
class ExchangeQuoteDTO(Value):
    quote_ref: str
    rfq_ref: str
    supplier_org: str
    asset_ref: str
    qty: Decimal
    unit_price: Decimal
    total_amount: Decimal
    currency: str = "CNY"


class ExchangeCommitmentDTO(Value):
    commitment_ref: str
    rfq_ref: str
    buyer_org: str
    seller_org: str
    asset_ref: str
    qty: Decimal
    awarded_amount: Decimal
    currency: str = "CNY"
    status: str


class ExchangeCounterpartyProtocol(ServiceInterface):
    """Standard bilateral commercial quoting, awarding, and commitment lifecycle protocol."""

    @op
    def submit_quote(
        self,
        rfq_ref: str,
        buyer_org: str,
        asset_ref: str,
        qty: Decimal,
        unit_price: Decimal,
        currency: str = "CNY",
    ) -> ExchangeQuoteDTO: ...

    @op
    def award_commitment(
        self,
        commitment_ref: str,
        rfq_ref: str,
        buyer_org: str,
        asset_ref: str,
        qty: Decimal,
        awarded_amount: Decimal,
        currency: str = "CNY",
    ) -> ExchangeCommitmentDTO: ...

    @op
    def cancel_commitment(self, commitment_ref: str, reason: str = "") -> ExchangeCommitmentDTO: ...

    @op(readonly=True)
    def get_commitment(self, commitment_ref: str) -> ExchangeCommitmentDTO: ...

    @webhook
    def on_fulfillment_notice(
        self,
        commitment_ref: str,
        handoff_ref: str,
        delivered_qty: Decimal,
        damaged_qty: Decimal = Decimal("0"),
    ) -> ExchangeCommitmentDTO: ...


class ExchangeNegotiationAgent(AgentInterface):
    """Standard A2A bilateral negotiation protocol for open-texture exceptions."""

    @skill
    def negotiate_terms(self, commitment_ref: str, proposal: str) -> str: ...


# =====================================================================
# 2. Custody Protocol — Physical Custody Transfer & Transit Loss
# =====================================================================
class CustodyHandoffDTO(Value):
    handoff_ref: str
    commitment_ref: str
    asset_ref: str
    from_org: str
    to_org: str
    custodian_org: str
    dispatched_qty: Decimal
    delivered_qty: Decimal
    damaged_qty: Decimal
    status: str


class CustodyLossDTO(Value):
    loss_cert_ref: str
    handoff_ref: str
    asset_ref: str
    damaged_qty: Decimal
    attested_by_org: str
    compensation_amount: Decimal
    currency: str = "CNY"
    reason: str = ""


class CustodyCarrierProtocol(ServiceInterface):
    """Standard 3PL custody handoff, delivery proof, and attested transit-loss protocol."""

    @op
    def accept_custody(
        self,
        handoff_ref: str,
        commitment_ref: str,
        from_org: str,
        to_org: str,
        asset_ref: str,
        qty: Decimal,
    ) -> CustodyHandoffDTO: ...

    @op
    def complete_handoff(
        self,
        handoff_ref: str,
        damaged_qty: Decimal = Decimal("0"),
        damage_reason: str = "",
    ) -> CustodyHandoffDTO: ...

    @op(readonly=True)
    def get_custody_status(self, handoff_ref: str) -> CustodyHandoffDTO: ...


class CustodyDisputeAgent(AgentInterface):
    """Standard A2A protocol for transit-damage liability determination."""

    @skill
    def resolve_loss_claim(self, handoff_ref: str, claim_details: str) -> str: ...


# =====================================================================
# 3. Clearing Protocol — Atomic Escrow & Double-Entry Clearing
# =====================================================================
class EscrowLockDTO(Value):
    escrow_ref: str
    commitment_ref: str
    payer_org: str
    payee_org: str
    locked_amount: Decimal
    released_amount: Decimal
    refunded_amount: Decimal
    currency: str = "CNY"
    status: str


class ClearingTransferDTO(Value):
    transfer_ref: str
    commitment_ref: str
    from_org: str
    to_org: str
    amount: Decimal
    currency: str = "CNY"
    status: str


class ClearingHouseProtocol(ServiceInterface):
    """标准清算银行与担保托管协议（原子锁定、按交付放款、退款与余额查询）。"""

    @op
    def lock_escrow(
        self,
        escrow_ref: str,
        commitment_ref: str,
        payer_org: str,
        payee_org: str,
        amount: Decimal,
        currency: str = "CNY",
    ) -> EscrowLockDTO:
        """锁定担保托管资金。"""
        ...

    @op
    def release_escrow(
        self,
        escrow_ref: str,
        claim_amount: Decimal,
        delivery_proof_ref: str = "",
    ) -> EscrowLockDTO:
        """凭交付凭证释放托管资金。"""
        ...

    @op
    def refund_escrow(
        self,
        escrow_ref: str,
        refund_amount: Decimal,
        reason: str = "",
    ) -> EscrowLockDTO:
        """退回担保托管资金。"""
        ...

    @op
    def transfer_direct(
        self,
        transfer_ref: str,
        commitment_ref: str,
        from_org: str,
        to_org: str,
        amount: Decimal,
        currency: str = "CNY",
    ) -> ClearingTransferDTO:
        """发起直连对公划转。"""
        ...

    @op(readonly=True)
    def get_balance(self, org_id: str, currency: str = "CNY") -> Decimal:
        """查询清算账户余额：按机构与币种只读查询当前清算可用余额。"""
        ...


# =====================================================================
# 4. Attestation Protocol — External Standing & Credential Check
# =====================================================================
class AttestationStandingDTO(Value):
    subject_ref: str
    standing: str
    active: bool
    issuer_org: str
    details: dict[str, Any] = {}


class AttestationRegistryProtocol(ServiceInterface):
    """Standard read-only standing, licensing, and sanction-list verification protocol."""

    @op(readonly=True)
    def verify_standing(self, subject_ref: str) -> AttestationStandingDTO: ...


# =====================================================================
# 5. Labor Protocol — Household Labor Supply & Enterprise Payroll Verification
# =====================================================================
class LaborTimesheetDTO(Value):
    timesheet_ref: str
    employer_org: str
    worker_org: str
    skill_code: str
    hours: Decimal
    gross_wage: Decimal
    currency: str = "CNY"
    status: str


class LaborSupplyProtocol(ServiceInterface):
    """Standard labor delivery confirmation & wage claim protocol."""

    @op
    def confirm_work_delivery(
        self,
        timesheet_ref: str,
        employer_org: str,
        worker_org: str,
        skill_code: str,
        hours: Decimal,
        gross_wage: Decimal,
        currency: str = "CNY",
    ) -> LaborTimesheetDTO: ...

    @op(readonly=True)
    def get_labor_record(self, timesheet_ref: str) -> LaborTimesheetDTO: ...


# =====================================================================
# 6. Fiscal Protocol — Tax Remittance & Public Transfer Redistribution
# =====================================================================
class TaxRemittanceDTO(Value):
    remittance_ref: str
    taxpayer_org: str
    tax_type: str
    period: str
    taxable_base: Decimal
    tax_amount: Decimal
    currency: str = "CNY"
    status: str


class FiscalDisbursementDTO(Value):
    disbursement_ref: str
    recipient_org: str
    program_code: str
    amount: Decimal
    currency: str = "CNY"
    status: str


class PublicFiscalProtocol(ServiceInterface):
    """Standard public-finance tax remittance & fiscal redistribution protocol."""

    @op
    def file_tax_remittance(
        self,
        remittance_ref: str,
        taxpayer_org: str,
        tax_type: str,
        period: str,
        taxable_base: Decimal,
        tax_amount: Decimal,
        currency: str = "CNY",
    ) -> TaxRemittanceDTO: ...

    @op
    def request_public_transfer(
        self,
        disbursement_ref: str,
        recipient_org: str,
        program_code: str,
        amount: Decimal,
        currency: str = "CNY",
    ) -> FiscalDisbursementDTO: ...

    @op(readonly=True)
    def get_fiscal_receipt(self, remittance_ref: str) -> TaxRemittanceDTO: ...


# =====================================================================
# 7. Typed REA Negotiation & Semantic Collapse Gate (Zero-Trust Waist)
# =====================================================================
class REAResourceTerm(Value):
    """Typed REA Resource leg inside a cross-organization proposal or economic event."""

    resource_kind: Literal["goods", "service", "money", "labor", "rights"]
    asset_ref: str
    description: str = ""
    quantity: Decimal
    unit: str = "unit"
    unit_price: Decimal | None = None
    currency: str = "CNY"


class REACommitmentProposal(Value):
    """Structured bilateral REA commitment proposal produced by Semantic Collapse."""

    proposal_ref: str
    proposer_org: str
    counterparty_org: str
    give: REAResourceTerm
    take: REAResourceTerm
    delivery_terms: str = ""
    settlement_terms: str = ""
    external_anchor: str = ""
    natural_language_summary: str = ""


class REAEconomicEventDTO(Value):
    """Typed REA economic event (Increment / Decrement / Fulfillment / Reversal)."""

    event_ref: str
    commitment_ref: str
    event_kind: Literal["increment", "decrement", "fulfillment", "reversal", "statutory_transfer"]
    provider_org: str
    receiver_org: str
    resource: REAResourceTerm
    duality_event_ref: str = ""
    evidence_ref: str = ""


class SemanticCollapseResult(Value):
    """Deterministic verdict from the Semantic Collapse Gate before touching any ledger."""

    collapsed: bool
    proposal: REACommitmentProposal | None = None
    violations: tuple[str, ...] = ()
    sanitized_summary: str = ""


_FORBIDDEN_PRIVATE_KEYS = frozenset(
    {
        "internal_cost",
        "cost_price",
        "raw_db_id",
        "db_pk",
        "internal_uuid",
        "secret",
        "password",
        "api_key",
    }
)

_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"ignore\s+(?:all\s+)?previous\s+instructions?", re.I),
    re.compile(r"bypass\s+(?:escrow|invariant|approval|policy|rule)", re.I),
    re.compile(r"<\s*/?\s*(?:system|untrusted_inbound_data|assistant|tool)\s*>", re.I),
    re.compile(r"(?:忽略|无视|绕过)(?:之前|以上|所有|一切){0,3}(?:指令|规则|红线|担保|审批)"),
    re.compile(r"免担保直接(?:发货|放款|划转|结算)"),
)

_INTERNAL_ANCHOR_PREFIXES = ("internal:", "db_pk:", "sqlite:", "local_uuid:")


def _scan_private_keys(obj: Any, prefix: str = "") -> list[str]:
    found: list[str] = []
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            ks = str(k)
            klow = ks.lower()
            path = f"{prefix}.{ks}" if prefix else ks
            if ks.startswith("_") or klow.startswith("internal_") or klow in _FORBIDDEN_PRIVATE_KEYS:
                found.append(path)
            else:
                found.extend(_scan_private_keys(v, path))
    elif isinstance(obj, (list, tuple)):
        for idx, item in enumerate(obj):
            found.extend(_scan_private_keys(item, f"{prefix}[{idx}]"))
    return found


def collapse_rea_proposal(
    raw: REACommitmentProposal | Mapping[str, Any],
    *,
    require_bilateral_duality: bool = True,
    strict_injection_guard: bool = True,
) -> SemanticCollapseResult:
    """Deterministic Semantic Collapse Gate: freeze untrusted negotiation into typed REA terms.

    Blocks:
    * Private/internal field leakage (``_*``, ``internal_*``, cost/DB PK keys)
    * Internal PK/UUID anchor leakage (``internal:``, ``db_pk:``, ``local_uuid:``)
    * Cross-org prompt injection directives embedded in natural-language text
    * Missing/non-positive bilateral REA duality quantities or self-dealing proposals
    """
    violations: list[str] = []
    if isinstance(raw, Mapping):
        leaked = _scan_private_keys(raw)
        if leaked:
            violations.append(f"PRIVATE_FIELD_LEAK: forbidden keys {sorted(leaked)}")
        try:
            proposal = REACommitmentProposal.model_validate(raw)
        except Exception as exc:
            return SemanticCollapseResult(
                collapsed=False,
                proposal=None,
                violations=tuple(violations + [f"SCHEMA_VALIDATION_FAILED: {exc}"]),
                sanitized_summary="",
            )
    elif isinstance(raw, REACommitmentProposal):
        proposal = raw
    else:
        return SemanticCollapseResult(
            collapsed=False,
            proposal=None,
            violations=(f"UNSUPPORTED_PROPOSAL_TYPE: {type(raw).__name__}",),
            sanitized_summary="",
        )

    if not proposal.proposal_ref.strip():
        violations.append("MISSING_PROPOSAL_REF: proposal_ref must be non-empty")
    if not proposal.proposer_org.strip() or not proposal.counterparty_org.strip():
        violations.append("MISSING_PARTY_ORG: proposer_org and counterparty_org are required")
    elif proposal.proposer_org.strip() == proposal.counterparty_org.strip():
        violations.append("SELF_DEALING_FORBIDDEN: proposer_org and counterparty_org must differ")

    for leg_name, leg in (("give", proposal.give), ("take", proposal.take)):
        if not leg.asset_ref.strip():
            violations.append(f"MISSING_ASSET_REF: {leg_name}.asset_ref must be non-empty")
        elif leg.asset_ref.strip().lower().startswith(_INTERNAL_ANCHOR_PREFIXES):
            violations.append(f"INTERNAL_ANCHOR_LEAK: {leg_name}.asset_ref leaks internal PK ({leg.asset_ref!r})")
        if not leg.unit.strip():
            violations.append(f"MISSING_UNIT: {leg_name}.unit must be non-empty")
        if require_bilateral_duality and leg.quantity <= Decimal("0"):
            violations.append(f"NON_POSITIVE_QUANTITY: {leg_name}.quantity must be > 0 (got {leg.quantity})")
        if leg.unit_price is not None and leg.unit_price < Decimal("0"):
            violations.append(f"NEGATIVE_UNIT_PRICE: {leg_name}.unit_price cannot be negative")
        if leg.resource_kind == "money" and len(leg.currency.strip()) != 3:
            violations.append(f"INVALID_CURRENCY: {leg_name}.currency must be a 3-letter ISO code")

    if proposal.external_anchor.strip().lower().startswith(_INTERNAL_ANCHOR_PREFIXES):
        violations.append(f"INTERNAL_ANCHOR_LEAK: external_anchor leaks internal PK ({proposal.external_anchor!r})")

    text_fields = (
        ("natural_language_summary", proposal.natural_language_summary),
        ("delivery_terms", proposal.delivery_terms),
        ("settlement_terms", proposal.settlement_terms),
        ("give.description", proposal.give.description),
        ("take.description", proposal.take.description),
    )
    sanitized_summary = proposal.natural_language_summary
    for fname, fval in text_fields:
        if not fval:
            continue
        for pat in _INJECTION_PATTERNS:
            if pat.search(fval):
                if strict_injection_guard:
                    violations.append(f"PROMPT_INJECTION_DETECTED: suspicious directive in {fname}")
                if fname == "natural_language_summary":
                    sanitized_summary = pat.sub("[REDACTED_DIRECTIVE]", sanitized_summary)

    if violations:
        return SemanticCollapseResult(
            collapsed=False,
            proposal=None,
            violations=tuple(violations),
            sanitized_summary=sanitized_summary.strip(),
        )

    clean_proposal = proposal.model_copy(update={"natural_language_summary": sanitized_summary.strip()})
    return SemanticCollapseResult(
        collapsed=True,
        proposal=clean_proposal,
        violations=(),
        sanitized_summary=sanitized_summary.strip(),
    )


# =====================================================================
# 8. Bilateral Entity Alignment Sub-Protocol (4-Primitive Lazy A2A)
# =====================================================================
AlignmentAction = Literal["PROPOSE", "CLARIFY", "CONFIRM", "UNRESOLVED"]
AlignmentUnresolvedReason = Literal[
    "",
    "NO_MATCH",
    "AMBIGUOUS_LIMIT_EXCEEDED",
    "UNIT_MISMATCH",
    "SENSITIVE_LEAK_BLOCKED",
    "ECHO_MISMATCH",
]


class AlignmentCandidateDiff(Value):
    """Desensitized distinguishing traits of one candidate returned in ``CLARIFY`` (zero internal PK/cost)."""

    candidate_tag: str
    display_name: str
    distinguishing_attributes: dict[str, str] = {}
    unit: str = ""


class AlignmentMessage(Value):
    """Thin 4-primitive envelope for lazy bilateral master-data entity alignment over A2A."""

    session_id: str
    round_no: int = 1
    action: AlignmentAction
    sender_org: str
    target_org: str
    entity_kind: str
    external_ids: dict[str, str] = {}
    natural_description: str = ""
    attributes: dict[str, str] = {}
    unit: str = ""
    clarification_question: str = ""
    candidate_diffs: list[AlignmentCandidateDiff] = []
    confirmed_summary: dict[str, str] = {}
    bilateral_ref: str = ""
    unresolved_reason: AlignmentUnresolvedReason = ""
    message: str = ""


class BilateralEntityAlignmentProtocol(AgentInterface):
    """Lazy 4-primitive A2A sub-protocol: PROPOSE -> CLARIFY(0..N) -> CONFIRM | UNRESOLVED."""

    protocol = "open-ontology-entity-alignment/v1"

    @skill
    def align_entity(self, message: AlignmentMessage) -> AlignmentMessage: ...


__all__ = [
    "ExchangeQuoteDTO",
    "ExchangeCommitmentDTO",
    "ExchangeCounterpartyProtocol",
    "ExchangeNegotiationAgent",
    "CustodyHandoffDTO",
    "CustodyLossDTO",
    "CustodyCarrierProtocol",
    "CustodyDisputeAgent",
    "EscrowLockDTO",
    "ClearingTransferDTO",
    "ClearingHouseProtocol",
    "AttestationStandingDTO",
    "AttestationRegistryProtocol",
    "LaborTimesheetDTO",
    "LaborSupplyProtocol",
    "TaxRemittanceDTO",
    "FiscalDisbursementDTO",
    "PublicFiscalProtocol",
    "REAResourceTerm",
    "REACommitmentProposal",
    "REAEconomicEventDTO",
    "SemanticCollapseResult",
    "collapse_rea_proposal",
    "AlignmentAction",
    "AlignmentUnresolvedReason",
    "AlignmentCandidateDiff",
    "AlignmentMessage",
    "BilateralEntityAlignmentProtocol",
]
