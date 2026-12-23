"""Three Zero-Domain-Assumption L0 Physics Conservation Laws (RFC-0006).

Cross-organization conservation MUST NOT depend on hand-written industry accounting
formulas (which smuggle protocol semantics into the loss and break on legitimate
in-transit/dispute timing windows). Instead, this module enforces ONLY the three
universal L0 physical invariants that hold across every industry:

1. ``L0_CASH_CONSERVATION``       -- Money is neither created nor destroyed across the
   clearing federation (net balance delta minus explicit exogenous injections == 0).
2. ``L0_CUSTODY_CONSERVATION``    -- Physical goods/lots cannot be duplicated, teleported,
   or drop below zero; total quantity across custodians + explicit loss/consumption
   certificates equals initial minted supply, and indivisible items have <= 1 custodian.
3. ``L0_COMMITMENT_CLOSURE``      -- Bilateral signed commitments must agree across both
   counterparties (no silent unilateral disappearance or amount tampering) and leave zero
   dangling ``OPEN`` obligations when epoch closure is required.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Literal, Sequence

from pydantic import BaseModel, ConfigDict

from ..primitives import Money


class CashPosition(BaseModel):
    """Observed cash balance held by one organization in one currency."""

    model_config = ConfigDict(frozen=True)

    org_id: str
    currency: str = "CNY"
    balance: Decimal


class ExogenousCashFlow(BaseModel):
    """Explicit external cash injection (+) or sink (-) outside the closed federation."""

    model_config = ConfigDict(frozen=True)

    org_id: str
    currency: str = "CNY"
    delta: Decimal
    reason: str = ""


class CustodyRecord(BaseModel):
    """Observed physical custody of an asset/lot held by a custodian organization."""

    model_config = ConfigDict(frozen=True)

    asset_ref: str
    custodian_org: str
    quantity: Decimal
    unit: str = "unit"
    indivisible: bool = False


class PhysicalLossCertificate(BaseModel):
    """Explicitly attested physical loss, spoilage, or final consumption of an asset."""

    model_config = ConfigDict(frozen=True)

    asset_ref: str
    quantity: Decimal
    unit: str = "unit"
    attested_by_org: str
    reason: str = ""


class AssetQuantityTerm(BaseModel):
    """One asset-quantity component in an attested physical transformation."""

    model_config = ConfigDict(frozen=True)

    asset_ref: str
    quantity: Decimal
    unit: str = "unit"


class PhysicalTransformationCertificate(BaseModel):
    """Attested input-output physical transformation (extraction, BOM manufacturing, or consumption).

    Generalizes L0 custody conservation to multi-period value-creating societies:
    ``I(t) = Holdings(t) + AttestedLosses(t) + ConsumedInputs(t) - ProducedOutputs(t)``
    must remain invariant across every epoch (zero unexplained minting or leakage).
    """

    model_config = ConfigDict(frozen=True)

    cert_id: str
    attested_by_org: str
    kind: Literal["extraction", "production", "consumption"] = "production"
    inputs: tuple[AssetQuantityTerm, ...] = ()
    outputs: tuple[AssetQuantityTerm, ...] = ()
    labor_hours: Decimal = Decimal("0")
    reason: str = ""


class BilateralCommitmentView(BaseModel):
    """One party's signed view of a cross-organization bilateral commitment."""

    model_config = ConfigDict(frozen=True)

    commitment_id: str
    observer_org: str
    issuer_org: str
    counterparty_org: str
    amount: Money
    state: Literal["OPEN", "SETTLED", "DISPUTED", "WRITTEN_OFF", "CANCELLED"]


class NodePhysicsSnapshot(BaseModel):
    """L0 physical state emitted by a single ``FederationNode`` observer."""

    model_config = ConfigDict(frozen=True)

    org_id: str
    cash_positions: tuple[CashPosition, ...] = ()
    custody_records: tuple[CustodyRecord, ...] = ()
    loss_certificates: tuple[PhysicalLossCertificate, ...] = ()
    transformation_certificates: tuple[PhysicalTransformationCertificate, ...] = ()
    commitments: tuple[BilateralCommitmentView, ...] = ()


class PhysicsViolation(BaseModel):
    """Deterministic zero-hallucination violation of an L0 physical conservation law."""

    model_config = ConfigDict(frozen=True)

    law: Literal["L0_CASH_CONSERVATION", "L0_CUSTODY_CONSERVATION", "L0_COMMITMENT_CLOSURE"]
    code: str
    magnitude: Decimal
    message: str
    affected_orgs: tuple[str, ...] = ()
    subject_ref: str = ""


class FederationPhysicsReport(BaseModel):
    """Aggregated result of checking all three L0 conservation laws across a federation."""

    model_config = ConfigDict(frozen=True)

    ok: bool
    violations: tuple[PhysicsViolation, ...] = ()
    total_conservation_loss: Decimal = Decimal("0")


def check_cash_conservation(
    initial_snapshots: Sequence[NodePhysicsSnapshot],
    final_snapshots: Sequence[NodePhysicsSnapshot],
    *,
    exogenous_flows: Sequence[ExogenousCashFlow] = (),
    tolerance: Decimal = Decimal("0.00"),
) -> list[PhysicsViolation]:
    """Verify net cash delta across all nodes minus exogenous flows == 0 per currency."""
    init_by_ccy: dict[str, Decimal] = {}
    final_by_ccy: dict[str, Decimal] = {}
    exo_by_ccy: dict[str, Decimal] = {}
    orgs_by_ccy: dict[str, set[str]] = {}

    for snap in initial_snapshots:
        for cp in snap.cash_positions:
            ccy = cp.currency.upper()
            init_by_ccy[ccy] = init_by_ccy.get(ccy, Decimal("0")) + cp.balance
            orgs_by_ccy.setdefault(ccy, set()).add(cp.org_id)

    for snap in final_snapshots:
        for cp in snap.cash_positions:
            ccy = cp.currency.upper()
            final_by_ccy[ccy] = final_by_ccy.get(ccy, Decimal("0")) + cp.balance
            orgs_by_ccy.setdefault(ccy, set()).add(cp.org_id)

    for ef in exogenous_flows:
        ccy = ef.currency.upper()
        exo_by_ccy[ccy] = exo_by_ccy.get(ccy, Decimal("0")) + ef.delta
        orgs_by_ccy.setdefault(ccy, set()).add(ef.org_id)

    violations: list[PhysicsViolation] = []
    for ccy in sorted(set(init_by_ccy) | set(final_by_ccy) | set(exo_by_ccy)):
        net_delta = final_by_ccy.get(ccy, Decimal("0")) - init_by_ccy.get(ccy, Decimal("0"))
        expected = exo_by_ccy.get(ccy, Decimal("0"))
        drift = abs(net_delta - expected)
        if drift > tolerance:
            violations.append(
                PhysicsViolation(
                    law="L0_CASH_CONSERVATION",
                    code="CASH_BALANCE_DRIFT",
                    magnitude=drift,
                    message=(
                        f"Cash conservation violated for {ccy}: net delta={net_delta} "
                        f"vs expected exogenous={expected} (drift={drift})"
                    ),
                    affected_orgs=tuple(sorted(orgs_by_ccy.get(ccy, set()))),
                    subject_ref=ccy,
                )
            )
    return violations


def check_custody_conservation(
    initial_snapshots: Sequence[NodePhysicsSnapshot],
    final_snapshots: Sequence[NodePhysicsSnapshot],
    *,
    tolerance: Decimal = Decimal("0.0001"),
) -> list[PhysicsViolation]:
    """Verify physical custody & input-output conservation, non-negativity, and indivisibility.

    State invariant per ``(asset_ref, unit)``:
        ``I(t) = Holdings(t) + AttestedLoss(t) + AttestedConsumedInputs(t) - AttestedProducedOutputs(t)``
    Must satisfy ``|I(final) - I(initial)| <= tolerance``.
    """
    init_net: dict[tuple[str, str], Decimal] = {}
    indivisible_flags: dict[tuple[str, str], bool] = {}
    orgs_by_asset: dict[tuple[str, str], set[str]] = {}
    violations: list[PhysicsViolation] = []

    def _validate_transform(tc: PhysicalTransformationCertificate) -> None:
        if tc.labor_hours < Decimal("0"):
            violations.append(
                PhysicsViolation(
                    law="L0_CUSTODY_CONSERVATION",
                    code="NEGATIVE_TRANSFORMATION_LABOR",
                    magnitude=abs(tc.labor_hours),
                    message=f"Transformation {tc.cert_id} has negative labor_hours={tc.labor_hours}",
                    affected_orgs=(tc.attested_by_org,),
                    subject_ref=tc.cert_id,
                )
            )
        for term in (*tc.inputs, *tc.outputs):
            if term.quantity <= Decimal("0"):
                violations.append(
                    PhysicsViolation(
                        law="L0_CUSTODY_CONSERVATION",
                        code="INVALID_TRANSFORMATION_TERM",
                        magnitude=abs(term.quantity) or Decimal("1"),
                        message=f"Transformation {tc.cert_id} has non-positive quantity for {term.asset_ref}",
                        affected_orgs=(tc.attested_by_org,),
                        subject_ref=term.asset_ref,
                    )
                )
        if tc.kind in ("extraction", "production") and tc.outputs and not tc.inputs and tc.labor_hours <= Decimal("0"):
            violations.append(
                PhysicsViolation(
                    law="L0_CUSTODY_CONSERVATION",
                    code="EX_NIHILO_PRODUCTION_MINT",
                    magnitude=sum((o.quantity for o in tc.outputs), Decimal("0")),
                    message=(
                        f"Transformation {tc.cert_id} at {tc.attested_by_org} minted physical outputs "
                        f"with zero physical inputs and zero labor hours"
                    ),
                    affected_orgs=(tc.attested_by_org,),
                    subject_ref=tc.cert_id,
                )
            )

    for snap in initial_snapshots:
        for rec in snap.custody_records:
            key = (rec.asset_ref, rec.unit)
            init_net[key] = init_net.get(key, Decimal("0")) + rec.quantity
            if rec.indivisible:
                indivisible_flags[key] = True
            orgs_by_asset.setdefault(key, set()).add(rec.custodian_org)
        for cert in snap.loss_certificates:
            key = (cert.asset_ref, cert.unit)
            init_net[key] = init_net.get(key, Decimal("0")) + cert.quantity
            orgs_by_asset.setdefault(key, set()).add(cert.attested_by_org)
        for tc in snap.transformation_certificates:
            for term in tc.inputs:
                key = (term.asset_ref, term.unit)
                init_net[key] = init_net.get(key, Decimal("0")) + term.quantity
                orgs_by_asset.setdefault(key, set()).add(tc.attested_by_org)
            for term in tc.outputs:
                key = (term.asset_ref, term.unit)
                init_net[key] = init_net.get(key, Decimal("0")) - term.quantity
                orgs_by_asset.setdefault(key, set()).add(tc.attested_by_org)

    final_net: dict[tuple[str, str], Decimal] = {}
    active_holders: dict[tuple[str, str], set[str]] = {}

    for snap in final_snapshots:
        for rec in snap.custody_records:
            key = (rec.asset_ref, rec.unit)
            if rec.indivisible:
                indivisible_flags[key] = True
            orgs_by_asset.setdefault(key, set()).add(rec.custodian_org)
            if rec.quantity < Decimal("0"):
                violations.append(
                    PhysicsViolation(
                        law="L0_CUSTODY_CONSERVATION",
                        code="NEGATIVE_PHYSICAL_CUSTODY",
                        magnitude=abs(rec.quantity),
                        message=(
                            f"Negative physical custody for {rec.asset_ref} at {rec.custodian_org}: "
                            f"{rec.quantity} {rec.unit}"
                        ),
                        affected_orgs=(rec.custodian_org,),
                        subject_ref=rec.asset_ref,
                    )
                )
            if rec.quantity > Decimal("0"):
                active_holders.setdefault(key, set()).add(rec.custodian_org)
            final_net[key] = final_net.get(key, Decimal("0")) + rec.quantity

        for cert in snap.loss_certificates:
            key = (cert.asset_ref, cert.unit)
            final_net[key] = final_net.get(key, Decimal("0")) + cert.quantity
            orgs_by_asset.setdefault(key, set()).add(cert.attested_by_org)

        for tc in snap.transformation_certificates:
            _validate_transform(tc)
            for term in tc.inputs:
                key = (term.asset_ref, term.unit)
                final_net[key] = final_net.get(key, Decimal("0")) + term.quantity
                orgs_by_asset.setdefault(key, set()).add(tc.attested_by_org)
            for term in tc.outputs:
                key = (term.asset_ref, term.unit)
                final_net[key] = final_net.get(key, Decimal("0")) - term.quantity
                orgs_by_asset.setdefault(key, set()).add(tc.attested_by_org)

    for key in sorted(set(init_net) | set(final_net)):
        asset_ref, unit = key
        expected = init_net.get(key, Decimal("0"))
        actual = final_net.get(key, Decimal("0"))
        drift = abs(actual - expected)
        if drift > tolerance:
            violations.append(
                PhysicsViolation(
                    law="L0_CUSTODY_CONSERVATION",
                    code="CUSTODY_QUANTITY_DRIFT",
                    magnitude=drift,
                    message=(
                        f"Physical custody conservation violated for {asset_ref} ({unit}): "
                        f"initial_net={expected}, final_net={actual} (drift={drift})"
                    ),
                    affected_orgs=tuple(sorted(orgs_by_asset.get(key, set()))),
                    subject_ref=asset_ref,
                )
            )
        holders = active_holders.get(key, set())
        if indivisible_flags.get(key, False) and len(holders) > 1:
            violations.append(
                PhysicsViolation(
                    law="L0_CUSTODY_CONSERVATION",
                    code="DUPLICATE_INDIVISIBLE_CUSTODY",
                    magnitude=Decimal(len(holders) - 1),
                    message=(
                        f"Indivisible asset {asset_ref} held simultaneously by multiple custodians: "
                        f"{sorted(holders)}"
                    ),
                    affected_orgs=tuple(sorted(holders)),
                    subject_ref=asset_ref,
                )
            )

    return violations


def check_commitment_closure(
    final_snapshots: Sequence[NodePhysicsSnapshot],
    *,
    require_epoch_closure: bool = False,
    amount_tolerance: Decimal = Decimal("0.01"),
) -> list[PhysicsViolation]:
    """Verify bilateral commitment symmetry (no unilateral divergence) and optional epoch closure."""
    by_id: dict[str, list[BilateralCommitmentView]] = {}
    for snap in final_snapshots:
        for cm in snap.commitments:
            by_id.setdefault(cm.commitment_id, []).append(cm)

    violations: list[PhysicsViolation] = []
    for cid in sorted(by_id):
        views = by_id[cid]
        expected_parties = {views[0].issuer_org, views[0].counterparty_org}
        observed_parties = {v.observer_org for v in views}
        missing = sorted(expected_parties - observed_parties)
        if missing:
            violations.append(
                PhysicsViolation(
                    law="L0_COMMITMENT_CLOSURE",
                    code="UNILATERAL_COMMITMENT_ORPHAN",
                    magnitude=abs(views[0].amount.amount),
                    message=(
                        f"Commitment {cid} observed by {sorted(observed_parties)} "
                        f"but missing on counterparty {missing}"
                    ),
                    affected_orgs=tuple(sorted(expected_parties)),
                    subject_ref=cid,
                )
            )
            continue

        # Compare bilateral currency, amount, and state agreement
        states = {v.state for v in views}
        currencies = {v.amount.currency for v in views}
        amounts = [v.amount.amount for v in views]
        if len(currencies) > 1:
            violations.append(
                PhysicsViolation(
                    law="L0_COMMITMENT_CLOSURE",
                    code="BILATERAL_CURRENCY_MISMATCH",
                    magnitude=max(abs(a) for a in amounts),
                    message=f"Commitment {cid} currency mismatch across parties: {sorted(currencies)}",
                    affected_orgs=tuple(sorted(expected_parties)),
                    subject_ref=cid,
                )
            )
        elif max(amounts) - min(amounts) > amount_tolerance:
            diff = max(amounts) - min(amounts)
            violations.append(
                PhysicsViolation(
                    law="L0_COMMITMENT_CLOSURE",
                    code="BILATERAL_AMOUNT_MISMATCH",
                    magnitude=diff,
                    message=(
                        f"Commitment {cid} amount mismatch across {sorted(expected_parties)}: "
                        f"{ {v.observer_org: str(v.amount.amount) for v in views} }"
                    ),
                    affected_orgs=tuple(sorted(expected_parties)),
                    subject_ref=cid,
                )
            )

        if len(states) > 1:
            # Terminal vs non-terminal or conflicting terminal states (e.g. CANCELLED vs SETTLED)
            violations.append(
                PhysicsViolation(
                    law="L0_COMMITMENT_CLOSURE",
                    code="BILATERAL_STATE_DIVERGENCE",
                    magnitude=max(abs(a) for a in amounts) or Decimal("1"),
                    message=(
                        f"Commitment {cid} bilateral state divergence: "
                        f"{ {v.observer_org: v.state for v in views} }"
                    ),
                    affected_orgs=tuple(sorted(expected_parties)),
                    subject_ref=cid,
                )
            )
        elif require_epoch_closure and "OPEN" in states:
            violations.append(
                PhysicsViolation(
                    law="L0_COMMITMENT_CLOSURE",
                    code="UNCLOSED_EPOCH_COMMITMENT",
                    magnitude=max(abs(a) for a in amounts) or Decimal("1"),
                    message=f"Commitment {cid} remained OPEN past epoch settlement close",
                    affected_orgs=tuple(sorted(expected_parties)),
                    subject_ref=cid,
                )
            )

    return violations


def check_federation_physics(
    initial_snapshots: Sequence[NodePhysicsSnapshot],
    final_snapshots: Sequence[NodePhysicsSnapshot],
    *,
    exogenous_flows: Sequence[ExogenousCashFlow] = (),
    require_epoch_closure: bool = False,
) -> FederationPhysicsReport:
    """Run all three universal L0 physical conservation laws and return an exact report."""
    viols: list[PhysicsViolation] = []
    viols.extend(
        check_cash_conservation(
            initial_snapshots,
            final_snapshots,
            exogenous_flows=exogenous_flows,
        )
    )
    viols.extend(check_custody_conservation(initial_snapshots, final_snapshots))
    viols.extend(
        check_commitment_closure(
            final_snapshots,
            require_epoch_closure=require_epoch_closure,
        )
    )
    total_loss = sum((v.magnitude for v in viols), Decimal("0"))
    return FederationPhysicsReport(
        ok=not viols,
        violations=tuple(viols),
        total_conservation_loss=total_loss,
    )


__all__ = [
    "CashPosition",
    "ExogenousCashFlow",
    "CustodyRecord",
    "PhysicalLossCertificate",
    "AssetQuantityTerm",
    "PhysicalTransformationCertificate",
    "BilateralCommitmentView",
    "NodePhysicsSnapshot",
    "PhysicsViolation",
    "FederationPhysicsReport",
    "check_cash_conservation",
    "check_custody_conservation",
    "check_commitment_closure",
    "check_federation_physics",
]
