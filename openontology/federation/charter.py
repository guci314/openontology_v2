"""First-Class Society Charter & 5th-Dimension Macro Sustainability Evaluator (RFC-0007).

Strictly domain-agnostic & pure M2 federation layer (ZERO M1 entity names, ZERO
``openontology_stdlib`` imports — Gate 2 & Gate 3 clean):
* ``EnforcementPolicy``          -- De-godified compliance audit probability, penalty multiplier,
  attestation sanctioning, and compulsory clearing levy authority.
* ``SocietyCharter``             -- Declarative, versioned, serializable institutional rulebook
  governing mandatory protocols/L2 overlays, property ownership, taxation, CapEx, and enforcement.
* ``MacroVitalSigns``            -- Objective, ideology-neutral macro vital signs observed over an
  epoch or multi-period trajectory.
* ``evaluate_macro_sustainability`` -- Maps observed macro vital signs into deterministic
  ``L_macro`` loss & causally attributed ``INSTITUTION_CHARTER`` gradient signals.
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Literal, Sequence

from pydantic import BaseModel, ConfigDict, Field


def _q4(val: Decimal | int | float | str) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


class EnforcementPolicy(BaseModel):
    """De-godified institutional compliance, audit, attestation sanction & levy rules."""

    model_config = ConfigDict(frozen=True)

    audit_probability: Decimal = Field(
        default=Decimal("0.50"),
        description="Per-period probability (or deterministic cadence ratio in [0, 1]) of auditing a firm's filings",
    )
    penalty_multiplier: Decimal = Field(
        default=Decimal("2.00"),
        description="Fine multiplier on top of evaded tax/obligation (total due = evaded * (1 + multiplier))",
    )
    sanction_blocks_trading: bool = Field(
        default=True,
        description="When True, counterparties check proto-attestation and refuse orders from sanctioned firms",
    )
    allow_compulsory_levy: bool = Field(
        default=True,
        description="When True, clearing authority executes court/audit-backed compulsory levy on confirmed evasion",
    )


class SocietyCharter(BaseModel):
    """First-class declarative specification of a Virtual Society's Institutions (RFC-0007)."""

    model_config = ConfigDict(frozen=True)

    charter_id: str
    version: str = "1.0.0"
    title: str = ""
    description: str = ""

    # 1. Admission & Constitutional Protocols / L2 Overlays
    mandatory_protocols: tuple[str, ...] = (
        "proto-exchange",
        "proto-custody",
        "proto-clearing",
        "proto-attestation",
        "proto-labor",
        "proto-fiscal",
    )
    mandatory_l2_overlays: tuple[str, ...] = ()

    # 2. Property, Taxation & Capital Return Rules
    state_ownership_bps: int = Field(
        default=0,
        ge=0,
        le=10000,
        description="Public/state equity share in basis points (0=private, 10000=SOE, 5000=mixed)",
    )
    vat_rate_default: Decimal = Decimal("0.13")
    cit_rate: Decimal = Decimal("0.20")
    enable_capital_return: bool = True
    min_dividend_payout_ratio: Decimal = Decimal("0.50")

    # 3. CapEx / Productivity Reinvestment Rules
    capex_enabled: bool = True
    capex_upgrade_cost: Decimal = Decimal("1200.00")
    capex_labor_reduction_ratio: Decimal = Decimal("0.15")

    # 4. De-Godified Compliance & Enforcement Code
    enforcement: EnforcementPolicy = Field(default_factory=EnforcementPolicy)

    # 5. Macro Sustainability Guardrail Thresholds (for L_macro gradient)
    max_household_cash_drain_ratio: Decimal = Decimal("0.35")
    max_unsold_inventory_ratio: Decimal = Decimal("0.25")
    max_hhi_threshold: Decimal = Decimal("0.75")
    min_tax_compliance_rate: Decimal = Decimal("0.85")
    max_price_swing_pct: Decimal = Decimal("35.00")


class MacroVitalSigns(BaseModel):
    """Ideology-neutral macroeconomic vital signs observed across a multi-period society run."""

    model_config = ConfigDict(frozen=True)

    periods_observed: int = 1
    initial_household_cash: Decimal = Decimal("0.00")
    final_household_cash: Decimal = Decimal("0.00")
    total_produced_units: int = 0
    total_sold_units: int = 0
    ending_unsold_units: int = 0
    total_gdp_nominal: Decimal = Decimal("0.00")
    cumulative_utility: Decimal = Decimal("0.00")
    avg_hhi: Decimal = Decimal("0.0000")
    max_abs_inflation_pct: Decimal = Decimal("0.00")
    total_tax_due: Decimal = Decimal("0.00")
    total_tax_voluntarily_paid: Decimal = Decimal("0.00")
    total_tax_recovered_by_audit: Decimal = Decimal("0.00")
    total_penalties_collected: Decimal = Decimal("0.00")
    insolvent_firm_count: int = 0
    capex_upgrades_completed: int = 0


class MacroIssueSignal(BaseModel):
    """Single deterministic macro-institutional gradient signal attributed to ``INSTITUTION_CHARTER``."""

    model_config = ConfigDict(frozen=True)

    code: str
    severity: Literal["P0", "P1", "P2"]
    magnitude: Decimal
    message: str
    charter_knob_hint: str = ""


class MacroSustainabilityReport(BaseModel):
    """Aggregated 5th-dimension ``L_macro`` loss & actionable ``INSTITUTION_CHARTER`` signals."""

    model_config = ConfigDict(frozen=True)

    healthy: bool
    l_macro: Decimal = Decimal("0.0000")
    household_cash_drain_ratio: Decimal = Decimal("0.0000")
    unsold_inventory_ratio: Decimal = Decimal("0.0000")
    tax_compliance_rate: Decimal = Decimal("1.0000")
    effective_tax_capture_rate: Decimal = Decimal("1.0000")
    issues: tuple[MacroIssueSignal, ...] = ()


def evaluate_macro_sustainability(
    vitals: MacroVitalSigns,
    charter: SocietyCharter | None = None,
) -> MacroSustainabilityReport:
    """Compute neutral 5th-dimension ``L_macro`` loss and ``INSTITUTION_CHARTER`` gradient signals."""
    ch = charter or SocietyCharter(charter_id="default_charter")
    issues: list[MacroIssueSignal] = []
    l_macro = Decimal("0.0000")

    # 1. Household liquidity sustainability (detects effective-demand drain)
    if vitals.initial_household_cash > Decimal("0.00"):
        drain = max(
            Decimal("0.0000"),
            _q4((vitals.initial_household_cash - vitals.final_household_cash) / vitals.initial_household_cash),
        )
    else:
        drain = Decimal("0.0000")
    if drain > ch.max_household_cash_drain_ratio:
        excess = _q4(drain - ch.max_household_cash_drain_ratio)
        l_macro += excess * Decimal("2.0")
        issues.append(
            MacroIssueSignal(
                code="EFFECTIVE_DEMAND_LIQUIDITY_DRAIN",
                severity="P1",
                magnitude=excess,
                message=(
                    f"Household cash drained by {drain * 100:.1f}% "
                    f"({vitals.initial_household_cash} -> {vitals.final_household_cash}), "
                    f"exceeding charter sustainability threshold {ch.max_household_cash_drain_ratio * 100:.1f}%"
                ),
                charter_knob_hint="Increase capital return (min_dividend_payout_ratio / cit_rate) or fiscal redistribution",
            )
        )

    # 2. Clearing & unsold inventory glut
    if vitals.total_produced_units > 0:
        unsold_ratio = _q4(Decimal(vitals.ending_unsold_units) / Decimal(vitals.total_produced_units))
    else:
        unsold_ratio = Decimal("1.0000")
    if unsold_ratio > ch.max_unsold_inventory_ratio:
        excess = _q4(unsold_ratio - ch.max_unsold_inventory_ratio)
        l_macro += excess * Decimal("1.5")
        issues.append(
            MacroIssueSignal(
                code="UNSOLD_INVENTORY_GLUT",
                severity="P1",
                magnitude=excess,
                message=(
                    f"Ending unsold inventory ratio {unsold_ratio * 100:.1f}% "
                    f"({vitals.ending_unsold_units}/{vitals.total_produced_units}) "
                    f"exceeds threshold {ch.max_unsold_inventory_ratio * 100:.1f}%"
                ),
                charter_knob_hint="Check household purchasing power or supply-side pricing rigidity",
            )
        )

    # 3. Market competition concentration (HHI)
    if vitals.avg_hhi > ch.max_hhi_threshold:
        excess = _q4(vitals.avg_hhi - ch.max_hhi_threshold)
        l_macro += excess
        issues.append(
            MacroIssueSignal(
                code="MONOPOLY_HHI_CONCENTRATION",
                severity="P2",
                magnitude=excess,
                message=f"Average market concentration HHI={vitals.avg_hhi} exceeds threshold {ch.max_hhi_threshold}",
                charter_knob_hint="Ensure multi-firm market entry or antitrust constraints",
            )
        )

    # 4. Price stability (extreme stagflation / deflation swings)
    if vitals.max_abs_inflation_pct > ch.max_price_swing_pct:
        excess = _q4((vitals.max_abs_inflation_pct - ch.max_price_swing_pct) / Decimal("100"))
        l_macro += excess
        issues.append(
            MacroIssueSignal(
                code="EXTREME_PRICE_INSTABILITY",
                severity="P2",
                magnitude=excess,
                message=(
                    f"Max period price swing {vitals.max_abs_inflation_pct}% "
                    f"exceeds stability ceiling {ch.max_price_swing_pct}%"
                ),
                charter_knob_hint="Tune counter-cyclical VAT / fiscal stabilizer or supply competition",
            )
        )

    # 5. Institutional compliance & enforcement deterrence (voluntary compliance + audit recovery)
    if vitals.total_tax_due > Decimal("0.00"):
        vol_rate = _q4(min(Decimal("1.0000"), vitals.total_tax_voluntarily_paid / vitals.total_tax_due))
        eff_capture = _q4(
            min(
                Decimal("1.0000"),
                (vitals.total_tax_voluntarily_paid + vitals.total_tax_recovered_by_audit) / vitals.total_tax_due,
            )
        )
    else:
        vol_rate = Decimal("1.0000")
        eff_capture = Decimal("1.0000")

    if eff_capture < ch.min_tax_compliance_rate:
        gap = _q4(ch.min_tax_compliance_rate - eff_capture)
        l_macro += gap * Decimal("3.0")
        issues.append(
            MacroIssueSignal(
                code="WEAK_ENFORCEMENT_TAX_EVASION",
                severity="P1",
                magnitude=gap,
                message=(
                    f"Effective tax capture {eff_capture * 100:.1f}% "
                    f"(voluntary={vol_rate * 100:.1f}%, recovered={vitals.total_tax_recovered_by_audit}) "
                    f"fell below charter compliance floor {ch.min_tax_compliance_rate * 100:.1f}%"
                ),
                charter_knob_hint="Increase enforcement.audit_probability, penalty_multiplier, or sanction_blocks_trading",
            )
        )

    # 6. Systemic firm insolvency
    if vitals.insolvent_firm_count > 0:
        pen = _q4(Decimal(vitals.insolvent_firm_count) * Decimal("0.50"))
        l_macro += pen
        issues.append(
            MacroIssueSignal(
                code="SYSTEMIC_FIRM_INSOLVENCY",
                severity="P1",
                magnitude=pen,
                message=f"{vitals.insolvent_firm_count} firm(s) became insolvent during simulation",
                charter_knob_hint="Rebalance tax burden, penalty proportionality, or shock buffers",
            )
        )

    return MacroSustainabilityReport(
        healthy=not any(i.severity in ("P0", "P1") for i in issues),
        l_macro=_q4(l_macro),
        household_cash_drain_ratio=drain,
        unsold_inventory_ratio=unsold_ratio,
        tax_compliance_rate=vol_rate,
        effective_tax_capture_rate=eff_capture,
        issues=tuple(issues),
    )


__all__ = [
    "EnforcementPolicy",
    "SocietyCharter",
    "MacroVitalSigns",
    "MacroIssueSignal",
    "MacroSustainabilityReport",
    "evaluate_macro_sustainability",
]
