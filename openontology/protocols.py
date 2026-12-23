"""OpenOntology v4 Standard Horizontal Protocol Contracts (Pure PIM, Zero Runtime/IO).

Defines domain-agnostic, thin-waist cross-organization ``Value`` DTOs, ``ServiceInterface``
(OpenAPI 3.1 + ``@webhook``) contracts, and ``AgentInterface`` (A2A skills) contracts so
any pure-PIM ontology or ``openontology_stdlib`` package can implement or consume standard
protocols without pulling in runtime or transport dependencies (Gate 1 & Gate 2).
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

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
    """Standard atomic clearing & delivery-gated escrow protocol."""

    @op
    def lock_escrow(
        self,
        escrow_ref: str,
        commitment_ref: str,
        payer_org: str,
        payee_org: str,
        amount: Decimal,
        currency: str = "CNY",
    ) -> EscrowLockDTO: ...

    @op
    def release_escrow(
        self,
        escrow_ref: str,
        claim_amount: Decimal,
        delivery_proof_ref: str = "",
    ) -> EscrowLockDTO: ...

    @op
    def refund_escrow(
        self,
        escrow_ref: str,
        refund_amount: Decimal,
        reason: str = "",
    ) -> EscrowLockDTO: ...

    @op
    def transfer_direct(
        self,
        transfer_ref: str,
        commitment_ref: str,
        from_org: str,
        to_org: str,
        amount: Decimal,
        currency: str = "CNY",
    ) -> ClearingTransferDTO: ...

    @op(readonly=True)
    def get_balance(self, org_id: str, currency: str = "CNY") -> Decimal: ...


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
]
