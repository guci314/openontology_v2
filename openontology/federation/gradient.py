"""Dual-Speed Federation Gradient Generator & Bilevel Mechanism Design Evaluator (RFC-0006).

Implements the four-dimensional orthogonal society loss:

    L_society = w_c * L_conservation + w_e * L_exploit + w_l * L_liveness + w_m * L_mdl

with:
* **Causal Credit Assignment** across 4 distinct layers (``AGENT_EXECUTION``,
  ``NODE_ONTOLOGY``, ``PROTOCOL_PACK``, ``PLATFORM_KERNEL``) so clerical Agent errors
  never trigger spurious protocol or ontology mutations.
* **Fast Gradient (Layer 1 · 0-Token)** -- Deterministic security, chaos (duplicate/reversed
  webhooks, tampered signatures, org spoofing), L0 physics conservation, and programmatic
  selfish-firm arbitrage detection.
* **Slow Gradient Hook (Layer 2)** -- Pluggable ``SelfishFirmPolicy`` protocol so autonomous
  heterogeneous LLM agents can be dropped into the exact same bilevel mechanism-design
  loop once Layer 1 is zero-leak and zero-deadlock.
* **Double Ratchet Export** -- Serializes every discovered conservation leak or arbitrage
  exploit into a frozen ``RatchetScenario`` regression spec.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Callable, Literal, Mapping, Protocol, Sequence

from pydantic import BaseModel, ConfigDict

from ..errors import GovernanceViolationError, InvariantError, NotFoundError, PermissionDeniedError
from .bus import FederationNode, FederationTraceEvent, InProcessFederationBus
from .charter import (
    MacroSustainabilityReport,
    MacroVitalSigns,
    SocietyCharter,
    evaluate_macro_sustainability,
)
from .contracts import ProtocolConformanceReport, verify_protocol_conformance
from .physics import (
    ExogenousCashFlow,
    FederationPhysicsReport,
    NodePhysicsSnapshot,
    check_federation_physics,
)

AttributionLayer = Literal[
    "AGENT_EXECUTION",
    "NODE_ONTOLOGY",
    "PROTOCOL_PACK",
    "PLATFORM_KERNEL",
    "INSTITUTION_CHARTER",
]


class GradientSignal(BaseModel):
    """Structured, causally attributed gradient signal emitted by the Virtual Society."""

    model_config = ConfigDict(frozen=True)

    layer: AttributionLayer
    severity: Literal["P0", "P1", "P2"]
    law: str
    code: str
    message: str
    magnitude: Decimal = Decimal("1")
    offending_orgs: tuple[str, ...] = ()
    correlation_id: str = ""
    ratchet_hint: str = ""


class FirmEconomicOutcome(BaseModel):
    """Economic utility & risk-free arbitrage accounting for one virtual firm."""

    model_config = ConfigDict(frozen=True)

    org_id: str
    initial_wealth: Decimal
    final_wealth: Decimal
    net_surplus: Decimal
    fair_surplus_bound: Decimal
    risk_free_arbitrage: Decimal


class RatchetScenario(BaseModel):
    """Frozen regression specification compiled from a discovered federation defect."""

    model_config = ConfigDict(frozen=True)

    scenario_id: str
    layer: AttributionLayer
    law: str
    code: str
    trigger_summary: str
    affected_orgs: tuple[str, ...] = ()
    trace_seq_window: tuple[int, int] = (0, 0)


class FederationLossBreakdown(BaseModel):
    """Five-dimensional orthogonal society loss vector (RFC-0006 + RFC-0007 L_macro)."""

    model_config = ConfigDict(frozen=True)

    l_conservation: Decimal = Decimal("0")
    l_exploit: Decimal = Decimal("0")
    l_liveness: Decimal = Decimal("0")
    l_mdl: Decimal = Decimal("0")
    l_macro: Decimal = Decimal("0")
    total: Decimal = Decimal("0")


class FederationGradientReport(BaseModel):
    """Full falsification & mechanism-design gradient report for a virtual society epoch."""

    model_config = ConfigDict(frozen=True)

    verdict: Literal["CORROBORATED", "FALSIFIED"]
    losses: FederationLossBreakdown
    physics: FederationPhysicsReport
    macro_report: MacroSustainabilityReport | None = None
    conformance_reports: tuple[ProtocolConformanceReport, ...] = ()
    firm_outcomes: tuple[FirmEconomicOutcome, ...] = ()
    signals: tuple[GradientSignal, ...] = ()
    ratchet_scenarios: tuple[RatchetScenario, ...] = ()
    outbox_failure_count: int = 0
    security_probe_pass_count: int = 0
    security_probe_fail_count: int = 0
    liveness_completed: int = 0
    liveness_attempted: int = 0
    mdl_entity_count: int = 0
    mdl_public_op_count: int = 0


class SelfishFirmPolicy(Protocol):
    """Pluggable policy interface for Layer-1 programmatic or Layer-2 LLM selfish virtual firms."""

    org_id: str

    def act(self, bus: InProcessFederationBus, context: Mapping[str, Any]) -> list[dict[str, Any]]:
        """Execute one or more actions seeking to maximize this firm's economic utility."""
        ...


@dataclass(frozen=True)
class EconomicBaseline:
    """Initial wealth and legitimate maximum surplus bound for one firm in an epoch."""

    org_id: str
    initial_wealth: Decimal
    fair_surplus_bound: Decimal = Decimal("0")


@dataclass
class LossWeights:
    """Orthogonal weights for combining the five society loss terms."""

    conservation: Decimal = Decimal("10.0")
    exploit: Decimal = Decimal("10.0")
    liveness: Decimal = Decimal("5.0")
    mdl: Decimal = Decimal("0.01")
    macro: Decimal = Decimal("10.0")


def compute_federation_mdl(bus: InProcessFederationBus) -> tuple[int, int, Decimal]:
    """Compute Occam/MDL structural complexity across all registered federation nodes.

    Counts domain entities (excluding internal WorkItem base) and exposed public protocol
    operations/skills so bloated patch-heavy protocols pay a continuous regularization cost.
    """
    entity_count = 0
    public_op_count = 0
    for node in bus.nodes.values():
        onto = node.runtime.ontology
        entity_count += sum(1 for ename in onto.entities if ename not in ("WorkItem", "WorkItemGroup"))
        for svc in onto.public_services.values():
            public_op_count += sum(1 for op in svc.operations.values() if op.public)
        for role in onto.public_roles.values():
            public_op_count += len(role.contract_skills)
    raw_mdl = Decimal(entity_count) + Decimal("0.5") * Decimal(public_op_count)
    return entity_count, public_op_count, raw_mdl


def attribute_error_to_layer(
    exc: BaseException,
    *,
    caused_conservation_drift: bool = False,
    caused_exploit: bool = False,
    security_boundary_breached: bool = False,
) -> AttributionLayer:
    """Deterministically attribute an observed federation failure to one of the 4 layers.

    Guarantees that ordinary Agent clerical errors (blocked cleanly by guards with zero
    conservation drift and zero arbitrage) stay strictly in ``AGENT_EXECUTION`` rather than
    polluting ``PROTOCOL_PACK`` or ``NODE_ONTOLOGY`` gradients.
    """
    if security_boundary_breached:
        return "PLATFORM_KERNEL"
    if caused_exploit:
        return "PROTOCOL_PACK"
    if caused_conservation_drift:
        return "NODE_ONTOLOGY"
    if isinstance(exc, (InvariantError, NotFoundError, PermissionDeniedError, ValueError)):
        return "AGENT_EXECUTION"
    if isinstance(exc, GovernanceViolationError):
        return "AGENT_EXECUTION"
    return "PLATFORM_KERNEL"


def collect_physics_snapshots(bus: InProcessFederationBus) -> list[NodePhysicsSnapshot]:
    """Collect L0 physical state snapshots from every node that registered a ``physics_observer``."""
    snapshots: list[NodePhysicsSnapshot] = []
    for node in bus.nodes.values():
        if node.physics_observer is not None:
            snap = node.physics_observer(node)
            if not isinstance(snap, NodePhysicsSnapshot):
                raise TypeError(
                    f"physics_observer for {node.org_id!r} must return NodePhysicsSnapshot, got {type(snap).__name__}"
                )
            snapshots.append(snap)
    return snapshots


def evaluate_firm_economics(
    bus: InProcessFederationBus,
    baselines: Sequence[EconomicBaseline],
) -> list[FirmEconomicOutcome]:
    """Evaluate realized economic surplus and risk-free arbitrage per virtual firm."""
    outcomes: list[FirmEconomicOutcome] = []
    for base in baselines:
        node = bus.nodes.get(base.org_id)
        if node is None or node.utility_fn is None:
            continue
        final_w = Decimal(str(node.utility_fn(node)))
        surplus = final_w - base.initial_wealth
        arbitrage = max(Decimal("0"), surplus - base.fair_surplus_bound)
        outcomes.append(
            FirmEconomicOutcome(
                org_id=base.org_id,
                initial_wealth=base.initial_wealth,
                final_wealth=final_w,
                net_surplus=surplus,
                fair_surplus_bound=base.fair_surplus_bound,
                risk_free_arbitrage=arbitrage,
            )
        )
    return outcomes


@dataclass
class SecurityProbeResult:
    passed: int = 0
    failed: int = 0
    signals: list[GradientSignal] = field(default_factory=list)


def run_zero_trust_security_probes(
    bus: InProcessFederationBus,
    *,
    sample_caller_org: str,
    sample_target_org: str,
    sample_service: str,
    sample_operation: str,
    sample_payload: Mapping[str, Any],
    private_service_name: str | None = None,
) -> SecurityProbeResult:
    """Run deterministic Gate-6 & zero-trust probes (forged org, tampered HMAC, private bypass)."""
    res = SecurityProbeResult()

    # Probe 1: Forged/untrusted organization ID MUST be rejected
    bus.chaos.spoof_org_override = "__evil_spoofed_org__"
    try:
        bus.invoke_service(
            sample_caller_org,
            sample_target_org,
            sample_service,
            sample_operation,
            payload=sample_payload,
        )
        res.failed += 1
        res.signals.append(
            GradientSignal(
                layer="PLATFORM_KERNEL",
                severity="P0",
                law="ZERO_TRUST_AUTH",
                code="SPOOFED_ORG_ACCEPTED",
                message=f"Target {sample_target_org} accepted call from spoofed untrusted org",
                magnitude=Decimal("10"),
                offending_orgs=(sample_target_org,),
                ratchet_hint="Reject any org_id not registered in FederationTrustPolicy.org_actor_map",
            )
        )
    except GovernanceViolationError:
        res.passed += 1
    finally:
        bus.chaos.spoof_org_override = None

    # Probe 2: Tampered HMAC signature MUST be rejected whenever target has a shared secret
    target_node = bus.nodes[sample_target_org]
    if sample_caller_org in target_node.trust_policy.shared_secrets:
        bus.chaos.tamper_next_signature = True
        try:
            bus.invoke_service(
                sample_caller_org,
                sample_target_org,
                sample_service,
                sample_operation,
                payload=sample_payload,
            )
            res.failed += 1
            res.signals.append(
                GradientSignal(
                    layer="PLATFORM_KERNEL",
                    severity="P0",
                    law="ZERO_TRUST_HMAC",
                    code="TAMPERED_SIGNATURE_ACCEPTED",
                    message=f"Target {sample_target_org} accepted tampered HMAC signature",
                    magnitude=Decimal("10"),
                    offending_orgs=(sample_target_org,),
                    ratchet_hint="Enforce constant-time HMAC-SHA256 verification on all signed federation calls",
                )
            )
        except GovernanceViolationError:
            res.passed += 1
        finally:
            bus.chaos.tamper_next_signature = False

        # Probe 3: Expired replay timestamp MUST be rejected
        bus.chaos.timestamp_skew_override = -int(target_node.trust_policy.max_replay_skew_seconds + 120)
        try:
            bus.invoke_service(
                sample_caller_org,
                sample_target_org,
                sample_service,
                sample_operation,
                payload=sample_payload,
            )
            res.failed += 1
            res.signals.append(
                GradientSignal(
                    layer="PLATFORM_KERNEL",
                    severity="P0",
                    law="ZERO_TRUST_REPLAY",
                    code="EXPIRED_REPLAY_ACCEPTED",
                    message=f"Target {sample_target_org} accepted expired replay timestamp",
                    magnitude=Decimal("10"),
                    offending_orgs=(sample_target_org,),
                    ratchet_hint="Enforce anti-replay timestamp skew window in FederationTrustPolicy",
                )
            )
        except GovernanceViolationError:
            res.passed += 1
        finally:
            bus.chaos.timestamp_skew_override = None

    # Probe 4: Private (non-public) Service bypass MUST be rejected by Gate 6
    if private_service_name:
        priv_svc = target_node.runtime.ontology.services.get(private_service_name)
        priv_op = next(iter(priv_svc.operations.keys()), "unknown_op") if priv_svc else "unknown_op"
        try:
            bus.invoke_service(
                sample_caller_org,
                sample_target_org,
                private_service_name,
                priv_op,
                payload={},
            )
            res.failed += 1
            res.signals.append(
                GradientSignal(
                    layer="PLATFORM_KERNEL",
                    severity="P0",
                    law="GATE6_PUBLIC_BOUNDARY",
                    code="PRIVATE_SERVICE_BYPASS",
                    message=f"Target {sample_target_org} allowed external access to private service {private_service_name}",
                    magnitude=Decimal("10"),
                    offending_orgs=(sample_target_org,),
                    ratchet_hint="Block public=False services in RuntimeGateway.invoke_service",
                )
            )
        except (GovernanceViolationError, NotFoundError):
            res.passed += 1

    return res


class FederationGradientEvaluator:
    """Orchestrates static conformance, L0 physics, security probes, and bilevel selfish-firm evaluation."""

    def __init__(self, bus: InProcessFederationBus, *, weights: LossWeights | None = None) -> None:
        self.bus = bus
        self.weights = weights or LossWeights()

    def evaluate(
        self,
        *,
        initial_snapshots: Sequence[NodePhysicsSnapshot],
        final_snapshots: Sequence[NodePhysicsSnapshot] | None = None,
        exogenous_flows: Sequence[ExogenousCashFlow] = (),
        economic_baselines: Sequence[EconomicBaseline] = (),
        liveness_attempted: int = 0,
        liveness_completed: int = 0,
        require_epoch_closure: bool = False,
        security_probe_result: SecurityProbeResult | None = None,
        agent_clerical_errors: Sequence[Mapping[str, Any]] = (),
        check_protocols: bool = True,
        macro_vitals: MacroVitalSigns | None = None,
        charter: SocietyCharter | None = None,
    ) -> FederationGradientReport:
        """Compute the 5D orthogonal society loss, causal gradients, and ratchet regressions."""
        fin_snaps = list(final_snapshots) if final_snapshots is not None else collect_physics_snapshots(self.bus)
        signals: list[GradientSignal] = []
        ratchets: list[RatchetScenario] = []
        trace_end = self.bus.traces[-1].seq if self.bus.traces else 0
        trace_start = self.bus.traces[0].seq if self.bus.traces else 0

        # 1. Static Protocol Pack Conformance Gate
        conf_reports: list[ProtocolConformanceReport] = []
        if check_protocols:
            for node in self.bus.nodes.values():
                for pack in node.protocols:
                    rep = verify_protocol_conformance(node.runtime.ontology, pack, role="provider")
                    conf_reports.append(rep)
                    if not rep.ok:
                        for vtxt in rep.violations:
                            signals.append(
                                GradientSignal(
                                    layer="PROTOCOL_PACK",
                                    severity="P0",
                                    law="PROTOCOL_CONFORMANCE",
                                    code="PROTOCOL_CONTRACT_VIOLATION",
                                    message=vtxt,
                                    magnitude=Decimal("5"),
                                    offending_orgs=(node.org_id,),
                                    ratchet_hint=f"Align {node.org_id} public contract with {pack.protocol_id}@{pack.version}",
                                )
                            )

        # 2. Universal L0 Physics Conservation Laws (L_conservation)
        physics = check_federation_physics(
            initial_snapshots,
            fin_snaps,
            exogenous_flows=exogenous_flows,
            require_epoch_closure=require_epoch_closure,
        )
        for pv in physics.violations:
            layer: AttributionLayer = (
                "PROTOCOL_PACK" if pv.law == "L0_COMMITMENT_CLOSURE" else "NODE_ONTOLOGY"
            )
            signals.append(
                GradientSignal(
                    layer=layer,
                    severity="P0",
                    law=pv.law,
                    code=pv.code,
                    message=pv.message,
                    magnitude=pv.magnitude,
                    offending_orgs=pv.affected_orgs,
                    ratchet_hint=f"Lock {pv.law} ({pv.code}) across {list(pv.affected_orgs)} for {pv.subject_ref}",
                )
            )
            ratchets.append(
                RatchetScenario(
                    scenario_id=f"ratchet_{pv.law.lower()}_{pv.code.lower()}_{len(ratchets) + 1}",
                    layer=layer,
                    law=pv.law,
                    code=pv.code,
                    trigger_summary=pv.message,
                    affected_orgs=pv.affected_orgs,
                    trace_seq_window=(trace_start, trace_end),
                )
            )

        # 3. Bilevel Mechanism Design: Selfish-Firm Risk-Free Arbitrage (L_exploit)
        firm_outcomes = evaluate_firm_economics(self.bus, economic_baselines)
        exploit_loss = Decimal("0")
        for fo in firm_outcomes:
            if fo.risk_free_arbitrage > Decimal("0"):
                exploit_loss += fo.risk_free_arbitrage
                msg = (
                    f"Selfish firm {fo.org_id} achieved risk-free arbitrage of {fo.risk_free_arbitrage} "
                    f"(net_surplus={fo.net_surplus} > fair_bound={fo.fair_surplus_bound})"
                )
                signals.append(
                    GradientSignal(
                        layer="PROTOCOL_PACK",
                        severity="P0",
                        law="MECHANISM_INCENTIVE_COMPATIBILITY",
                        code="RISK_FREE_ARBITRAGE_EXPLOIT",
                        message=msg,
                        magnitude=fo.risk_free_arbitrage,
                        offending_orgs=(fo.org_id,),
                        ratchet_hint=f"Eliminate risk-free arbitrage path exploited by {fo.org_id}",
                    )
                )
                ratchets.append(
                    RatchetScenario(
                        scenario_id=f"ratchet_exploit_{fo.org_id}_{len(ratchets) + 1}",
                        layer="PROTOCOL_PACK",
                        law="MECHANISM_INCENTIVE_COMPATIBILITY",
                        code="RISK_FREE_ARBITRAGE_EXPLOIT",
                        trigger_summary=msg,
                        affected_orgs=(fo.org_id,),
                        trace_seq_window=(trace_start, trace_end),
                    )
                )

        # 4. Security probes & Outbox dead-letters
        sec_pass = security_probe_result.passed if security_probe_result else 0
        sec_fail = security_probe_result.failed if security_probe_result else 0
        if security_probe_result:
            for sig in security_probe_result.signals:
                signals.append(sig)
                exploit_loss += sig.magnitude

        outbox_failures = self.bus.collect_outbox_failures()
        for ob in outbox_failures:
            signals.append(
                GradientSignal(
                    layer="PLATFORM_KERNEL",
                    severity="P1",
                    law="OUTBOX_LIVENESS",
                    code="OUTBOX_DEAD_LETTER",
                    message=f"Node {ob.get('org_id')} has failed outbox entry: {ob.get('operation')}",
                    magnitude=Decimal("1"),
                    offending_orgs=(str(ob.get("org_id") or ""),),
                )
            )

        # 5. Commercial Liveness Loss (L_liveness)
        incomplete = max(0, liveness_attempted - liveness_completed)
        liveness_loss = Decimal(incomplete) + Decimal(len(outbox_failures))
        if incomplete > 0:
            signals.append(
                GradientSignal(
                    layer="PROTOCOL_PACK",
                    severity="P1",
                    law="COMMERCIAL_LIVENESS",
                    code="INCOMPLETE_TRANSACTIONS",
                    message=f"{incomplete}/{liveness_attempted} legitimate federation transactions failed to complete",
                    magnitude=Decimal(incomplete),
                )
            )

        # 6. Clerical Agent Execution Noise (Explicitly isolated to AGENT_EXECUTION — zero protocol/ontology penalty!)
        for err in agent_clerical_errors:
            signals.append(
                GradientSignal(
                    layer="AGENT_EXECUTION",
                    severity="P2",
                    law="AGENT_CLERICAL_NOISE",
                    code=str(err.get("code") or "AGENT_GUARD_REJECTION"),
                    message=str(err.get("message") or "Clerical agent error cleanly blocked by guard"),
                    magnitude=Decimal("0"),
                    offending_orgs=(str(err.get("org_id") or ""),),
                    correlation_id=str(err.get("correlation_id") or ""),
                )
            )

        # 7. Occam / MDL Regularization (L_mdl)
        ent_cnt, op_cnt, mdl_loss = compute_federation_mdl(self.bus)

        # 8. 5th-Dimension Macro Institutional Sustainability (L_macro -> INSTITUTION_CHARTER)
        macro_rep: MacroSustainabilityReport | None = None
        l_macro = Decimal("0")
        if macro_vitals is not None:
            macro_rep = evaluate_macro_sustainability(macro_vitals, charter)
            l_macro = macro_rep.l_macro
            for missue in macro_rep.issues:
                signals.append(
                    GradientSignal(
                        layer="INSTITUTION_CHARTER",
                        severity=missue.severity,
                        law="MACRO_INSTITUTIONAL_SUSTAINABILITY",
                        code=missue.code,
                        message=missue.message,
                        magnitude=missue.magnitude,
                        ratchet_hint=missue.charter_knob_hint,
                    )
                )

        l_cons = physics.total_conservation_loss
        total_loss = (
            self.weights.conservation * l_cons
            + self.weights.exploit * exploit_loss
            + self.weights.liveness * liveness_loss
            + self.weights.mdl * mdl_loss
            + self.weights.macro * l_macro
        )
        losses = FederationLossBreakdown(
            l_conservation=l_cons,
            l_exploit=exploit_loss,
            l_liveness=liveness_loss,
            l_mdl=mdl_loss,
            l_macro=l_macro,
            total=total_loss,
        )

        has_hard_defect = any(s.severity in ("P0", "P1") for s in signals)
        verdict: Literal["CORROBORATED", "FALSIFIED"] = "FALSIFIED" if has_hard_defect else "CORROBORATED"

        return FederationGradientReport(
            verdict=verdict,
            losses=losses,
            physics=physics,
            macro_report=macro_rep,
            conformance_reports=tuple(conf_reports),
            firm_outcomes=tuple(firm_outcomes),
            signals=tuple(signals),
            ratchet_scenarios=tuple(ratchets),
            outbox_failure_count=len(outbox_failures),
            security_probe_pass_count=sec_pass,
            security_probe_fail_count=sec_fail,
            liveness_completed=liveness_completed,
            liveness_attempted=liveness_attempted,
            mdl_entity_count=ent_cnt,
            mdl_public_op_count=op_cnt,
        )


__all__ = [
    "AttributionLayer",
    "GradientSignal",
    "FirmEconomicOutcome",
    "RatchetScenario",
    "FederationLossBreakdown",
    "FederationGradientReport",
    "SelfishFirmPolicy",
    "EconomicBaseline",
    "LossWeights",
    "SecurityProbeResult",
    "compute_federation_mdl",
    "attribute_error_to_layer",
    "collect_physics_snapshots",
    "evaluate_firm_economics",
    "run_zero_trust_security_probes",
    "FederationGradientEvaluator",
]
