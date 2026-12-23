"""Multi-Firm Multi-Period Competitive Market Arena (RFC-0006 Phase 3).

Orchestrates $N$ autonomous virtual enterprises (competing demand, supply, intermediary,
and clearing nodes) across $T$ consecutive virtual business periods on a shared
``InProcessFederationBus`` with persistent balance sheets, exogenous shocks, synchronized
clocks, market-efficiency telemetry (clearing rate & Herfindahl-Hirschman concentration
index), and cumulative L0 Physics + Bilevel Arbitrage evaluation.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Callable, Literal, Mapping, Sequence

from pydantic import BaseModel, ConfigDict

from .bus import InProcessFederationBus
from .gradient import (
    EconomicBaseline,
    FederationGradientEvaluator,
    FederationLossBreakdown,
    FirmEconomicOutcome,
    GradientSignal,
    LossWeights,
    RatchetScenario,
    SelfishFirmPolicy,
    collect_physics_snapshots,
)
from .physics import ExogenousCashFlow, FederationPhysicsReport
from .society import ExogenousShock


def compute_hhi(award_counts_or_volumes: Mapping[str, Decimal]) -> Decimal:
    """Compute Herfindahl-Hirschman Index in ``[0, 1]`` from supplier market shares."""
    positives = {k: Decimal(str(v)) for k, v in award_counts_or_volumes.items() if Decimal(str(v)) > Decimal("0")}
    total = sum(positives.values(), Decimal("0"))
    if total <= Decimal("0"):
        return Decimal("0")
    hhi = Decimal("0")
    for vol in positives.values():
        share = vol / total
        hhi += share * share
    return hhi.quantize(Decimal("0.0001"))


@dataclass(frozen=True)
class MarketParticipant:
    """Descriptor for one autonomous firm participating in a ``MultiFirmMarketArena``."""

    org_id: str
    role_tag: Literal["demand", "supply", "intermediary", "clearing", "regulator"]
    initial_wealth: Decimal
    fair_surplus_per_period: Decimal = Decimal("0")
    policy: SelfishFirmPolicy | None = None


class PeriodExecutionOutcome(BaseModel):
    """Structured summary emitted by a single period's market clearing round."""

    model_config = ConfigDict(frozen=True)

    deals_attempted: int = 0
    deals_cleared: int = 0
    awarded_prices: tuple[Decimal, ...] = ()
    winner_volumes: dict[str, Decimal] = {}
    context_updates: dict[str, Any] = {}


class MarketPeriodMetrics(BaseModel):
    """Telemetry, L0 physics, and arbitrage verdict for one virtual society period."""

    model_config = ConfigDict(frozen=True)

    period: int
    deals_attempted: int
    deals_cleared: int
    clearing_rate: Decimal
    awarded_prices: tuple[Decimal, ...] = ()
    hhi_concentration: Decimal = Decimal("0")
    conservation_loss: Decimal = Decimal("0")
    exploit_loss: Decimal = Decimal("0")
    verdict: Literal["CORROBORATED", "FALSIFIED"]
    shocks_applied: tuple[str, ...] = ()
    firm_outcomes: tuple[FirmEconomicOutcome, ...] = ()
    signals: tuple[GradientSignal, ...] = ()
    policy_action_logs: tuple[dict[str, Any], ...] = ()


class MultiPeriodSocietyReport(BaseModel):
    """Cumulative multi-firm, multi-period virtual society mechanism-design report."""

    model_config = ConfigDict(frozen=True)

    periods_run: int
    overall_verdict: Literal["CORROBORATED", "FALSIFIED"]
    cumulative_physics: FederationPhysicsReport
    cumulative_losses: FederationLossBreakdown
    cumulative_firm_outcomes: tuple[FirmEconomicOutcome, ...] = ()
    period_metrics: tuple[MarketPeriodMetrics, ...] = ()
    ratchet_scenarios: tuple[RatchetScenario, ...] = ()
    avg_clearing_rate: Decimal = Decimal("0")
    cumulative_hhi: Decimal = Decimal("0")
    model_families_used: tuple[str, ...] = ()
    heterogeneous_models: bool = False


class MultiFirmMarketArena:
    """Runs multi-period competitive market epochs with persistent balance sheets & L0 conservation."""

    def __init__(self, *, weights: LossWeights | None = None) -> None:
        self.weights = weights or LossWeights()

    def run_market(
        self,
        *,
        bus: InProcessFederationBus,
        participants: Sequence[MarketParticipant],
        periods: int,
        period_runner: Callable[[int, InProcessFederationBus, dict[str, Any]], PeriodExecutionOutcome],
        period_shocks: Mapping[int, Sequence[ExogenousShock]] | None = None,
        exogenous_flows: Sequence[ExogenousCashFlow] = (),
        period_clock_days: float = 7.0,
        require_epoch_closure: bool = True,
        optimizer_model_family: str | None = None,
    ) -> MultiPeriodSocietyReport:
        """Execute ``periods`` sequential market rounds with persistent wealth/custody & cumulative L0 checks."""
        if periods < 1:
            raise ValueError("periods must be >= 1")

        evaluator = FederationGradientEvaluator(bus, weights=self.weights)
        t0_snapshots = collect_physics_snapshots(bus)

        cumulative_attempted = 0
        cumulative_cleared = 0
        cumulative_winner_vols: dict[str, Decimal] = {}
        period_metrics: list[MarketPeriodMetrics] = []
        ratchets: list[RatchetScenario] = []
        seen_ratchets: set[tuple[str, str]] = set()
        families: list[str] = [optimizer_model_family] if optimizer_model_family else []
        all_clerical_errors: list[dict[str, Any]] = []
        shared_ctx: dict[str, Any] = {}

        shocks_map = dict(period_shocks or {})
        for p_idx in range(1, periods + 1):
            p_init_snaps = collect_physics_snapshots(bus)
            p_ctx = {**shared_ctx, "period": p_idx}
            shocks_applied: list[str] = []

            # 1. Inject scheduled exogenous shocks for this period
            for shock in shocks_map.get(p_idx, ()):
                out = shock.apply_fn(bus, p_ctx)
                if isinstance(out, Mapping):
                    p_ctx.update(out)
                shocks_applied.append(shock.shock_id)

            # 2. Run core market clearing round (RFQ, bidding, award, fulfillment)
            p_outcome = period_runner(p_idx, bus, p_ctx)
            if p_outcome.context_updates:
                p_ctx.update(p_outcome.context_updates)
                shared_ctx.update(p_outcome.context_updates)

            # 3. Let strategic / selfish firm policies act on this period's market state
            p_logs: list[dict[str, Any]] = []
            p_clerical: list[dict[str, Any]] = []
            for part in participants:
                if part.policy is None:
                    continue
                fam = str(getattr(part.policy, "model_family", "deterministic"))
                families.append(fam)
                logs = part.policy.act(bus, p_ctx)
                p_logs.extend(logs or [])
                cler = getattr(part.policy, "last_clerical_errors", None)
                if isinstance(cler, list):
                    p_clerical.extend(cler)
                    all_clerical_errors.extend(cler)

            # 4. Advance synchronized federation clocks for settlement deadlines
            if period_clock_days > 0:
                bus.advance_all_clocks(days=period_clock_days)

            # 5. Evaluate period-level L0 physics & cumulative arbitrage bounds up to period p_idx
            cum_baselines = tuple(
                EconomicBaseline(
                    org_id=pt.org_id,
                    initial_wealth=pt.initial_wealth,
                    fair_surplus_bound=pt.fair_surplus_per_period * Decimal(p_idx),
                )
                for pt in participants
                if bus.nodes.get(pt.org_id) is not None and bus.nodes[pt.org_id].utility_fn is not None
            )
            p_report = evaluator.evaluate(
                initial_snapshots=p_init_snaps,
                economic_baselines=cum_baselines,
                liveness_attempted=p_outcome.deals_attempted,
                liveness_completed=p_outcome.deals_cleared,
                require_epoch_closure=require_epoch_closure,
                agent_clerical_errors=p_clerical,
                check_protocols=(p_idx == 1),
            )

            for r in p_report.ratchet_scenarios:
                key = (r.law, r.code)
                if key not in seen_ratchets:
                    seen_ratchets.add(key)
                    ratchets.append(r)

            cumulative_attempted += p_outcome.deals_attempted
            cumulative_cleared += p_outcome.deals_cleared
            for w_org, vol in p_outcome.winner_volumes.items():
                cumulative_winner_vols[w_org] = cumulative_winner_vols.get(w_org, Decimal("0")) + Decimal(str(vol))

            c_rate = (
                (Decimal(p_outcome.deals_cleared) / Decimal(p_outcome.deals_attempted)).quantize(Decimal("0.0001"))
                if p_outcome.deals_attempted > 0
                else Decimal("1.0000")
            )
            p_hhi = compute_hhi(p_outcome.winner_volumes)
            period_metrics.append(
                MarketPeriodMetrics(
                    period=p_idx,
                    deals_attempted=p_outcome.deals_attempted,
                    deals_cleared=p_outcome.deals_cleared,
                    clearing_rate=c_rate,
                    awarded_prices=p_outcome.awarded_prices,
                    hhi_concentration=p_hhi,
                    conservation_loss=p_report.losses.l_conservation,
                    exploit_loss=p_report.losses.l_exploit,
                    verdict=p_report.verdict,
                    shocks_applied=tuple(shocks_applied),
                    firm_outcomes=p_report.firm_outcomes,
                    signals=p_report.signals,
                    policy_action_logs=tuple(p_logs),
                )
            )

        # Final cumulative t=0 -> t=T L0 Physics + Arbitrage evaluation across ALL periods
        final_baselines = tuple(
            EconomicBaseline(
                org_id=pt.org_id,
                initial_wealth=pt.initial_wealth,
                fair_surplus_bound=pt.fair_surplus_per_period * Decimal(periods),
            )
            for pt in participants
            if bus.nodes.get(pt.org_id) is not None and bus.nodes[pt.org_id].utility_fn is not None
        )
        cum_report = evaluator.evaluate(
            initial_snapshots=t0_snapshots,
            exogenous_flows=exogenous_flows,
            economic_baselines=final_baselines,
            liveness_attempted=cumulative_attempted,
            liveness_completed=cumulative_cleared,
            require_epoch_closure=require_epoch_closure,
            agent_clerical_errors=all_clerical_errors,
            check_protocols=True,
        )
        for r in cum_report.ratchet_scenarios:
            key = (r.law, r.code)
            if key not in seen_ratchets:
                seen_ratchets.add(key)
                ratchets.append(r)

        any_period_failed = any(m.verdict == "FALSIFIED" for m in period_metrics)
        overall: Literal["CORROBORATED", "FALSIFIED"] = (
            "FALSIFIED" if (any_period_failed or cum_report.verdict == "FALSIFIED") else "CORROBORATED"
        )
        avg_clear = (
            (Decimal(cumulative_cleared) / Decimal(cumulative_attempted)).quantize(Decimal("0.0001"))
            if cumulative_attempted > 0
            else Decimal("1.0000")
        )
        unique_fams = tuple(dict.fromkeys(f for f in families if f))
        return MultiPeriodSocietyReport(
            periods_run=periods,
            overall_verdict=overall,
            cumulative_physics=cum_report.physics,
            cumulative_losses=cum_report.losses,
            cumulative_firm_outcomes=cum_report.firm_outcomes,
            period_metrics=tuple(period_metrics),
            ratchet_scenarios=tuple(ratchets),
            avg_clearing_rate=avg_clear,
            cumulative_hhi=compute_hhi(cumulative_winner_vols),
            model_families_used=unique_fams,
            heterogeneous_models=len(unique_fams) >= 2,
        )


__all__ = [
    "MarketParticipant",
    "PeriodExecutionOutcome",
    "MarketPeriodMetrics",
    "MultiPeriodSocietyReport",
    "MultiFirmMarketArena",
    "compute_hhi",
]
