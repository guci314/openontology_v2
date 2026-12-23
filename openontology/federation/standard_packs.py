"""Reusable Standard Horizontal Protocol Pack Catalog (Pure Value DTOs, Zero Entity).

Ships four domain-agnostic, thin-waist cross-organization Protocol Packs registered in
``default_protocol_registry()``:

1. ``proto-exchange@1.0.0``    -- Bilateral RFQ / quoting / award / cancellation & A2A negotiation
2. ``proto-custody@1.0.0``     -- Physical custody acceptance, handoff, transit-loss attestation & A2A claims
3. ``proto-clearing@1.0.0``    -- Atomic escrow lock / delivery-gated release / refund / balance inquiry
4. ``proto-attestation@1.0.0`` -- External credential & standing verification
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from ..dsl import AgentInterface, ServiceInterface, Value, op, skill, webhook
from .contracts import ProtocolPackSpec
from .registry import ProtocolPackRegistry


# =====================================================================
# 1. proto-exchange@1.0.0 — Bilateral Commercial Exchange & Quoting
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


PROTO_EXCHANGE_V1 = ProtocolPackSpec(
    protocol_id="proto-exchange",
    version="1.0.0",
    description="Standard bilateral RFQ quoting, awarding, fulfillment notice, and A2A negotiation",
    service_interfaces=(ExchangeCounterpartyProtocol,),
    agent_interfaces=(ExchangeNegotiationAgent,),
)


# =====================================================================
# 2. proto-custody@1.0.0 — Physical Custody Transfer & Transit Loss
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


PROTO_CUSTODY_V1 = ProtocolPackSpec(
    protocol_id="proto-custody",
    version="1.0.0",
    description="Standard physical custody handoff, delivery proof, and attested transit-loss protocol",
    service_interfaces=(CustodyCarrierProtocol,),
    agent_interfaces=(CustodyDisputeAgent,),
)


# =====================================================================
# 3. proto-clearing@1.0.0 — Atomic Escrow & Double-Entry Clearing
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


PROTO_CLEARING_V1 = ProtocolPackSpec(
    protocol_id="proto-clearing",
    version="1.0.0",
    description="Standard atomic double-entry clearing and delivery-gated escrow protocol",
    service_interfaces=(ClearingHouseProtocol,),
)


# =====================================================================
# 4. proto-attestation@1.0.0 — External Standing & Credential Check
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


PROTO_ATTESTATION_V1 = ProtocolPackSpec(
    protocol_id="proto-attestation",
    version="1.0.0",
    description="Standard read-only counterparty standing and compliance attestation protocol",
    service_interfaces=(AttestationRegistryProtocol,),
)


def default_protocol_registry() -> ProtocolPackRegistry:
    """Create a ``ProtocolPackRegistry`` pre-populated with the 4 standard horizontal packs."""
    reg = ProtocolPackRegistry()
    reg.register(PROTO_EXCHANGE_V1, tags=("exchange", "trade", "rfq", "a2a"), stability="stable")
    reg.register(PROTO_CUSTODY_V1, tags=("custody", "logistics", "handoff", "a2a"), stability="stable")
    reg.register(PROTO_CLEARING_V1, tags=("clearing", "escrow", "settlement", "finance"), stability="stable")
    reg.register(PROTO_ATTESTATION_V1, tags=("attestation", "compliance", "standing"), stability="stable")
    return reg


__all__ = [
    "ExchangeQuoteDTO",
    "ExchangeCommitmentDTO",
    "ExchangeCounterpartyProtocol",
    "ExchangeNegotiationAgent",
    "PROTO_EXCHANGE_V1",
    "CustodyHandoffDTO",
    "CustodyLossDTO",
    "CustodyCarrierProtocol",
    "CustodyDisputeAgent",
    "PROTO_CUSTODY_V1",
    "EscrowLockDTO",
    "ClearingTransferDTO",
    "ClearingHouseProtocol",
    "PROTO_CLEARING_V1",
    "AttestationStandingDTO",
    "AttestationRegistryProtocol",
    "PROTO_ATTESTATION_V1",
    "default_protocol_registry",
]
