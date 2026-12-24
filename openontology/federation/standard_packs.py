"""Reusable Standard Horizontal Protocol Pack Catalog (re-exports pure-PIM ``openontology.protocols``).

Ships four domain-agnostic, thin-waist cross-organization Protocol Packs registered in
``default_protocol_registry()``:

1. ``proto-exchange@1.0.0``    -- Bilateral RFQ / quoting / award / cancellation & A2A negotiation
2. ``proto-custody@1.0.0``     -- Physical custody acceptance, handoff, transit-loss attestation & A2A claims
3. ``proto-clearing@1.0.0``    -- Atomic escrow lock / delivery-gated release / refund / balance inquiry
4. ``proto-attestation@1.0.0`` -- External credential & standing verification
"""

from __future__ import annotations

from ..protocols import (
    AlignmentCandidateDiff,
    AlignmentMessage,
    AttestationRegistryProtocol,
    AttestationStandingDTO,
    BilateralEntityAlignmentProtocol,
    ClearingHouseProtocol,
    ClearingTransferDTO,
    CustodyCarrierProtocol,
    CustodyDisputeAgent,
    CustodyHandoffDTO,
    CustodyLossDTO,
    EscrowLockDTO,
    ExchangeCommitmentDTO,
    ExchangeCounterpartyProtocol,
    ExchangeNegotiationAgent,
    ExchangeQuoteDTO,
    FiscalDisbursementDTO,
    LaborSupplyProtocol,
    LaborTimesheetDTO,
    PublicFiscalProtocol,
    REACommitmentProposal,
    REAEconomicEventDTO,
    REAResourceTerm,
    SemanticCollapseResult,
    TaxRemittanceDTO,
    collapse_rea_proposal,
)
from .contracts import ProtocolPackSpec
from .registry import ProtocolPackRegistry

PROTO_EXCHANGE_V1 = ProtocolPackSpec(
    protocol_id="proto-exchange",
    version="1.0.0",
    description="Standard bilateral RFQ quoting, awarding, fulfillment notice, and A2A negotiation",
    service_interfaces=(ExchangeCounterpartyProtocol,),
    agent_interfaces=(ExchangeNegotiationAgent,),
    family="rea_exchange",
    rea_aspect="commitment",
)

PROTO_CUSTODY_V1 = ProtocolPackSpec(
    protocol_id="proto-custody",
    version="1.0.0",
    description="Standard physical custody handoff, delivery proof, and attested transit-loss protocol",
    service_interfaces=(CustodyCarrierProtocol,),
    agent_interfaces=(CustodyDisputeAgent,),
    family="rea_exchange",
    rea_aspect="physical_event",
)

PROTO_CLEARING_V1 = ProtocolPackSpec(
    protocol_id="proto-clearing",
    version="1.0.0",
    description="Standard atomic double-entry clearing and delivery-gated escrow protocol",
    service_interfaces=(ClearingHouseProtocol,),
    family="rea_exchange",
    rea_aspect="monetary_event",
)

PROTO_ATTESTATION_V1 = ProtocolPackSpec(
    protocol_id="proto-attestation",
    version="1.0.0",
    description="Standard read-only counterparty standing and compliance attestation protocol",
    service_interfaces=(AttestationRegistryProtocol,),
    family="general",
    rea_aspect="",
)

PROTO_LABOR_V1 = ProtocolPackSpec(
    protocol_id="proto-labor",
    version="1.0.0",
    description="Standard household labor delivery confirmation and wage settlement protocol",
    service_interfaces=(LaborSupplyProtocol,),
    family="rea_exchange",
    rea_aspect="labor_event",
)

PROTO_FISCAL_V1 = ProtocolPackSpec(
    protocol_id="proto-fiscal",
    version="1.0.0",
    description="Standard public-finance tax remittance and fiscal transfer redistribution protocol",
    service_interfaces=(PublicFiscalProtocol,),
    family="rea_exchange",
    rea_aspect="statutory_transfer",
)

PROTO_ENTITY_ALIGNMENT_V1 = ProtocolPackSpec(
    protocol_id="proto-entity-alignment",
    version="1.0.0",
    description="Lazy 4-primitive A2A bilateral master-data entity alignment sub-protocol",
    agent_interfaces=(BilateralEntityAlignmentProtocol,),
    family="general",
    rea_aspect="",
)


def default_protocol_registry() -> ProtocolPackRegistry:
    """Create a ``ProtocolPackRegistry`` pre-populated with all standard horizontal packs."""
    reg = ProtocolPackRegistry()
    reg.register(PROTO_EXCHANGE_V1, tags=("rea", "exchange", "trade", "rfq", "a2a"), stability="stable")
    reg.register(PROTO_CUSTODY_V1, tags=("rea", "custody", "logistics", "handoff", "a2a"), stability="stable")
    reg.register(PROTO_CLEARING_V1, tags=("rea", "clearing", "escrow", "settlement", "finance"), stability="stable")
    reg.register(PROTO_ATTESTATION_V1, tags=("general", "attestation", "compliance", "standing"), stability="stable")
    reg.register(PROTO_LABOR_V1, tags=("rea", "labor", "workforce", "payroll", "household"), stability="stable")
    reg.register(PROTO_FISCAL_V1, tags=("rea", "fiscal", "tax", "treasury", "public"), stability="stable")
    reg.register(
        PROTO_ENTITY_ALIGNMENT_V1,
        tags=("general", "identity", "entity-alignment", "grounding", "a2a"),
        stability="stable",
    )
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
    "LaborTimesheetDTO",
    "LaborSupplyProtocol",
    "PROTO_LABOR_V1",
    "TaxRemittanceDTO",
    "FiscalDisbursementDTO",
    "PublicFiscalProtocol",
    "PROTO_FISCAL_V1",
    "AlignmentCandidateDiff",
    "AlignmentMessage",
    "BilateralEntityAlignmentProtocol",
    "PROTO_ENTITY_ALIGNMENT_V1",
    "REAResourceTerm",
    "REACommitmentProposal",
    "REAEconomicEventDTO",
    "SemanticCollapseResult",
    "collapse_rea_proposal",
    "default_protocol_registry",
]
