"""Orthogonal Teleological Layer: Objective Functions & Principal-Agent Incentive Contracts (RFC-0008).

Pure PIM (ZERO SQLAlchemy / ZERO Runtime imports):
* Strictly separates **Causality** (objective-free ``Ontology`` + L0 conservation + ADICO rules)
  from **Teleology / Will** (``PersonObjectiveSpec``, ``OrgObjectiveSpec``, ``IncentiveContract``).
* Rejects omniscient Homo Economicus in favor of **Boundedly Rational Natural Persons**:
  1. Lexicographic Survival Floor (eating & staying solvent strictly dominate wealth accumulation);
  2. Strictly Concave CRRA/Log Utility over surplus consumption, leisure, and real net wealth
     (naturally emerging high MPC for low-wealth persons, low MPC for high-wealth persons, and
     labor-leisure tradeoff under welfare without hardcoded class branches);
  3. Prospect-Theory Asymmetric Loss Aversion & Precautionary Saving under deflation/unemployment.
"""

from __future__ import annotations

from dataclasses import dataclass
import inspect
import math
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Callable, Literal, Mapping

from pydantic import BaseModel, ConfigDict, Field


def _q2(val: Decimal | float | int) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _q4(val: Decimal | float | int) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


class SurvivalFloorSpec(BaseModel):
    """Hard lexicographic survival and solvency constraints for a NaturalPerson."""

    model_config = ConfigDict(frozen=True)

    min_consumption_qty: Decimal = Field(default=Decimal("1.00"), ge=Decimal("0"))
    survival_penalty: Decimal = Field(default=Decimal("1000.00"), gt=Decimal("0"))
    bankruptcy_penalty: Decimal = Field(default=Decimal("500.00"), gt=Decimal("0"))


class UtilityEvaluation(BaseModel):
    """Deterministic breakdown of one period's evaluated utility for auditability."""

    model_config = ConfigDict(frozen=True)

    total_utility: Decimal
    consumption_utility: Decimal
    leisure_utility: Decimal
    wealth_utility: Decimal
    loss_aversion_penalty: Decimal
    survival_penalty_applied: Decimal
    survival_breached: bool
    bankrupt: bool
    effective_wealth_weight: Decimal


class PersonObjectiveSpec(BaseModel):
    """Three-layer bounded-rational life objective function for a ``NaturalPerson``."""

    model_config = ConfigDict(frozen=True)

    objective_id: str = Field(default="natural_person_life_v1")
    survival_floor: SurvivalFloorSpec = Field(default_factory=SurvivalFloorSpec)
    crra_gamma: Decimal = Field(
        default=Decimal("1.50"),
        ge=Decimal("0.20"),
        le=Decimal("5.00"),
        description="Relative risk aversion / diminishing marginal utility curvature (1.0 = log utility)",
    )
    leisure_weight: Decimal = Field(
        default=Decimal("0.65"),
        ge=Decimal("0.00"),
        description="Weight alpha on concave leisure utility ln(1 + leisure_hours)",
    )
    wealth_weight: Decimal = Field(
        default=Decimal("0.35"),
        ge=Decimal("0.00"),
        description="Baseline weight beta on precautionary real net wealth ln(1 + W / P)",
    )
    loss_aversion_lambda: Decimal = Field(
        default=Decimal("2.00"),
        ge=Decimal("1.00"),
        le=Decimal("5.00"),
        description="Prospect-theory loss aversion multiplier (losses hurt ~2x gains)",
    )
    precautionary_sensitivity: Decimal = Field(
        default=Decimal("2.50"),
        ge=Decimal("0.00"),
        description="Amplifier shifting preference toward precautionary saving under deflation/unemployment",
    )
    max_hours_per_period: Decimal = Field(default=Decimal("160.00"), gt=Decimal("0"))
    discount_factor: Decimal = Field(default=Decimal("0.96"), gt=Decimal("0"), le=Decimal("1.00"))

    def evaluate(
        self,
        *,
        consumption_qty: Decimal | float,
        labor_hours: Decimal | float,
        real_net_worth: Decimal | float,
        delta_real_wealth: Decimal | float = Decimal("0.00"),
        expected_inflation: Decimal | float = Decimal("0.00"),
        perceived_unemployment_rate: Decimal | float = Decimal("0.00"),
        bankrupt: bool = False,
    ) -> UtilityEvaluation:
        """Pure side-effect-free evaluation of single-period natural-person utility."""
        c = float(consumption_qty)
        c_min = float(self.survival_floor.min_consumption_qty)
        h = max(0.0, min(float(self.max_hours_per_period), float(labor_hours)))
        leisure = max(0.0, float(self.max_hours_per_period) - h)
        w_real = max(0.0, float(real_net_worth))
        dw_real = float(delta_real_wealth)
        pi_e = float(expected_inflation)
        unemp = max(0.0, min(1.0, float(perceived_unemployment_rate)))

        # Layer 1: Hard survival & solvency floor
        survival_breached = c < c_min - 1e-9
        surv_pen = 0.0
        if survival_breached:
            shortfall_ratio = (c_min - max(0.0, c)) / max(c_min, 1.0)
            surv_pen += float(self.survival_floor.survival_penalty) * (1.0 + shortfall_ratio)
        if bankrupt:
            surv_pen += float(self.survival_floor.bankruptcy_penalty)

        # Layer 2: Strictly concave CRRA/log utility over surplus consumption, leisure, real net wealth
        surplus_c = max(0.0, c - c_min)
        gamma = float(self.crra_gamma)
        if abs(gamma - 1.0) < 1e-6:
            u_cons = math.log1p(surplus_c)
        else:
            u_cons = (math.pow(1.0 + surplus_c, 1.0 - gamma) - 1.0) / (1.0 - gamma)
        # Scale consumption utility in the exact same real-goods units as real_net_worth
        u_cons *= 3.2

        u_leis = float(self.leisure_weight) * 1.10 * math.log1p(leisure / 12.0)

        # Deflation expectation (pi_e < 0) or higher unemployment raises precautionary saving desire.
        # Real net worth is scaled relative to a 6-period consumption buffer so normal households
        # spend ~75-85% of income while rich households exhibit lower MPC and panic surges saving.
        stress = max(0.0, -pi_e) * 5.0 + unemp * 1.8
        eff_beta = float(self.wealth_weight) * (1.0 + float(self.precautionary_sensitivity) * stress)
        u_wealth = eff_beta * math.log1p(w_real / 6.0)

        # Layer 3: Prospect-theory asymmetric loss aversion on negative real-wealth shocks
        loss_pen = 0.0
        if dw_real < 0.0:
            lam = float(self.loss_aversion_lambda)
            loss_pen = (lam - 1.0) * math.log1p(abs(dw_real) / 6.0)

        total = u_cons + u_leis + u_wealth - loss_pen - surv_pen
        return UtilityEvaluation(
            total_utility=_q4(total),
            consumption_utility=_q4(u_cons),
            leisure_utility=_q4(u_leis),
            wealth_utility=_q4(u_wealth),
            loss_aversion_penalty=_q4(loss_pen),
            survival_penalty_applied=_q4(surv_pen),
            survival_breached=survival_breached,
            bankrupt=bankrupt,
            effective_wealth_weight=_q4(eff_beta),
        )


OrgObjectiveKind = Literal["private_firm", "soe", "central_bank", "treasury", "custom"]


class OrgObjectiveSpec(BaseModel):
    """Macro fast-sweep proxy objective for an institutional or corporate shell (Mode A)."""

    model_config = ConfigDict(frozen=True)

    objective_id: str
    org_kind: OrgObjectiveKind = "private_firm"
    description: str = ""
    weights: dict[str, Decimal] = Field(default_factory=dict)

    def evaluate(self, kpis: Mapping[str, Decimal | float | int]) -> Decimal:
        """Compute weighted scalar score across observed KPI metrics."""
        score = Decimal("0.0000")
        for key, weight in self.weights.items():
            if key in kpis:
                score += Decimal(str(weight)) * Decimal(str(kpis[key]))
        return _q4(score)


class IncentivePayout(BaseModel):
    """Result of evaluating a Principal-Agent ``IncentiveContract`` for a hired NaturalPerson."""

    model_config = ConfigDict(frozen=True)

    contract_id: str
    base_salary: Decimal
    bonus: Decimal
    total_pay: Decimal
    kpi_breached: bool
    breached_kpis: tuple[str, ...] = ()
    should_terminate: bool = False
    reason: str = ""


class IncentiveContract(BaseModel):
    """Principal-Agent governance contract mapping organizational KPIs into personal incentives (Mode B).

    Organizations have no biological desires; organizational will emerges when hired
    ``NaturalPerson`` managers maximize personal utility under an explicit ``IncentiveContract``.
    """

    model_config = ConfigDict(frozen=True)

    contract_id: str
    employer_org: str
    role_name: str
    description: str = ""
    base_salary: Decimal = Field(ge=Decimal("0.00"))
    kpi_bonus_rates: dict[str, Decimal] = Field(
        default_factory=dict,
        description="Linear bonus payout per positive KPI unit (e.g. {'net_profit': Decimal('0.05')})",
    )
    max_bonus: Decimal = Field(default=Decimal("100000.00"), ge=Decimal("0.00"))
    min_kpi_thresholds: dict[str, Decimal] = Field(
        default_factory=dict,
        description="Minimum required KPI floor per period; falling below increments consecutive_misses",
    )
    consecutive_miss_limit: int = Field(default=2, ge=1)

    def evaluate_payout(
        self,
        kpis: Mapping[str, Decimal | float | int],
        *,
        prior_consecutive_misses: int = 0,
    ) -> IncentivePayout:
        """Evaluate compensation and termination trigger strictly from observed KPI outcomes."""
        raw_bonus = Decimal("0.00")
        for key, rate in self.kpi_bonus_rates.items():
            val = Decimal(str(kpis.get(key, 0)))
            if val > Decimal("0"):
                raw_bonus += val * Decimal(str(rate))
        bonus = _q2(min(self.max_bonus, max(Decimal("0.00"), raw_bonus)))

        breached: list[str] = []
        for key, floor in self.min_kpi_thresholds.items():
            val = Decimal(str(kpis.get(key, 0)))
            if val < Decimal(str(floor)):
                breached.append(key)

        kpi_breached = bool(breached)
        next_misses = (prior_consecutive_misses + 1) if kpi_breached else 0
        should_term = kpi_breached and next_misses >= self.consecutive_miss_limit
        reason = (
            f"连续 {next_misses} 期未达考核底线 ({', '.join(breached)})，触发解聘条款"
            if should_term
            else (f"本期未达考核底线 ({', '.join(breached)})" if kpi_breached else "考核达标")
        )
        return IncentivePayout(
            contract_id=self.contract_id,
            base_salary=_q2(self.base_salary),
            bonus=bonus,
            total_pay=_q2(self.base_salary + bonus),
            kpi_breached=kpi_breached,
            breached_kpis=tuple(breached),
            should_terminate=should_term,
            reason=reason,
        )


ObjectiveMode = Literal["utility", "incentive", "mandate"]


@dataclass(frozen=True)
class ObjectiveSpec:
    """First-class declarative Teleology / Will binding declared on a ``Role`` via ``@objective``."""

    name: str
    role_name: str
    goal: str
    metric: str = ""
    mode: ObjectiveMode = "utility"
    instructions: str = ""


def objective(
    _fn: Callable[..., Any] | None = None,
    *,
    goal: str = "",
    metric: str = "",
    mode: ObjectiveMode = "utility",
) -> Any:
    """Declare a first-class Teleology / Will objective on a ``Role`` method (pure PIM).

    Makes explicit *what desires / utility / incentives* drive a connectionist Role (e.g.
    DeepSeek operating ``NaturalPersonRole`` via OSDK), orthogonal to causal ``@invariant`` rules.
    """

    def _decorate(fn: Callable[..., Any]) -> Callable[..., Any]:
        doc = inspect.cleandoc(inspect.getdoc(fn) or "")
        first_line = doc.splitlines()[0] if doc else ""
        setattr(
            fn,
            "__oo_objective_meta__",
            {
                "name": fn.__name__,
                "goal": goal or first_line or fn.__name__,
                "metric": metric,
                "mode": mode,
                "instructions": doc,
            },
        )
        return fn

    if _fn is not None and callable(_fn):
        return _decorate(_fn)
    return _decorate


def collect_role_objectives(cls: type[Any]) -> tuple[ObjectiveSpec, ...]:
    """Harvest all ``@objective`` declarations along a ``Role`` MRO (pure PIM helper)."""
    objs: list[ObjectiveSpec] = []
    seen: set[str] = set()
    for base in cls.__mro__:
        if base is object:
            continue
        for attr_name, val in base.__dict__.items():
            meta = getattr(val, "__oo_objective_meta__", None)
            if meta and attr_name not in seen:
                seen.add(attr_name)
                objs.append(
                    ObjectiveSpec(
                        name=str(meta["name"]),
                        role_name=cls.__name__,
                        goal=str(meta.get("goal") or meta["name"]),
                        metric=str(meta.get("metric") or ""),
                        mode=meta.get("mode", "utility"),
                        instructions=str(meta.get("instructions") or ""),
                    )
                )
    return tuple(objs)


__all__ = [
    "SurvivalFloorSpec",
    "UtilityEvaluation",
    "PersonObjectiveSpec",
    "OrgObjectiveKind",
    "OrgObjectiveSpec",
    "IncentivePayout",
    "IncentiveContract",
    "ObjectiveMode",
    "ObjectiveSpec",
    "objective",
    "collect_role_objectives",
]
