"""First-Class Society Charter, Sector Ownership, ADICO Institutional Clauses & 5D Macro Evaluator (RFC-0007).

Strictly domain-agnostic & pure M2 federation layer (ZERO M1 entity names, ZERO
``openontology_stdlib`` imports — Gate 2 & Gate 3 clean):
* ``EnforcementPolicy``          -- De-godified compliance audit probability, penalty multiplier,
  attestation sanctioning, and compulsory clearing levy authority.
* ``SectorOwnershipRule``        -- Per-sector property ownership (SOE / private / mixed), entry
  mode, and sector-specific dividend payout overrides.
* ``ADICOClause``                -- Ostrom Institutional Grammar (Attributes, Deontic, Aim,
  Conditions, Or-Else) declarative institutional rules (progressive CIT brackets, antitrust
  windfall surtax, repeat-offender license revocation, CapEx R&D tax credits).
* ``SocietyCharter``             -- Declarative, versioned, serializable institutional rulebook.
* ``MacroVitalSigns``            -- Objective, ideology-neutral macro vital signs.
* ``evaluate_macro_sustainability`` -- Maps observed macro vital signs into deterministic
  ``L_macro`` loss & causally attributed ``INSTITUTION_CHARTER`` gradient signals.
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Literal, Sequence

from pydantic import BaseModel, ConfigDict, Field


def _q2(val: Decimal | int | float | str) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _q4(val: Decimal | int | float | str) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


ADICODeontic = Literal["MUST", "MUST_NOT", "MAY"]
ADICOClauseKind = Literal[
    "PROGRESSIVE_CIT_BRACKET",
    "ANTITRUST_WINDFALL_SURTAX",
    "REPEAT_OFFENDER_REVOCATION",
    "CAPEX_TAX_CREDIT",
    "COUNTER_CYCLICAL_RESCUE_TRIGGER",
]
SectorEntryMode = Literal["open_competition", "state_monopoly", "licensed_oligopoly"]
MonetaryRegimeKind = Literal["FIXED_GOLD", "ENDOGENOUS_CREDIT", "TAYLOR_QE"]
WelfareRegimeKind = Literal[
    "NONE",
    "UNIVERSAL_UBI",
    "MEANS_TESTED_WELFARE",
    "TOP_TAX_CUT",
    "JOB_GUARANTEE_SOE",
]


class MonetaryPolicyRule(BaseModel):
    """Declarative monetary & macroprudential banking regime attached to a ``SocietyCharter``."""

    model_config = ConfigDict(frozen=True)

    regime: MonetaryRegimeKind = "ENDOGENOUS_CREDIT"
    policy_rate: Decimal = Field(default=Decimal("0.0300"), ge=Decimal("0.0000"), le=Decimal("0.4000"))
    min_car_ratio: Decimal = Field(default=Decimal("0.0800"), ge=Decimal("0.0100"), le=Decimal("0.5000"))
    min_reserve_ratio: Decimal = Field(default=Decimal("0.1000"), ge=Decimal("0.0100"), le=Decimal("0.5000"))
    enable_qe_backstop: bool = False
    liquidity_injection_to_rich: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0.00"))


class WelfarePolicyRule(BaseModel):
    """Declarative fiscal redistribution, public goods & sovereign debt policy on a ``SocietyCharter``."""

    model_config = ConfigDict(frozen=True)

    regime: WelfareRegimeKind = "MEANS_TESTED_WELFARE"
    budget_per_period: Decimal = Field(default=Decimal("600.00"), ge=Decimal("0.00"))
    public_goods_budget_share: Decimal = Field(default=Decimal("0.4500"), ge=Decimal("0.0000"), le=Decimal("1.0000"))
    allow_deficit_bonds: bool = True
    bond_coupon_rate: Decimal = Field(default=Decimal("0.0250"), ge=Decimal("0.0000"), le=Decimal("0.3000"))


class SectorOwnershipRule(BaseModel):
    """Per-sector property ownership, market entry mode, and profit-return override."""

    model_config = ConfigDict(frozen=True)

    sector: str = Field(description="Logical sector key (e.g. 'upstream_extraction', 'downstream_manufacturing', 'logistics')")
    state_ownership_bps: int = Field(
        default=0,
        ge=0,
        le=10000,
        description="Public/state equity share in basis points (0=private, 10000=SOE, 5000=mixed)",
    )
    entry_mode: SectorEntryMode = Field(
        default="open_competition",
        description="Sector market structure / entry regime",
    )
    min_dividend_payout_ratio: Decimal | None = Field(
        default=None,
        description="Optional sector-specific minimum dividend payout ratio override",
    )
    public_utility_pricing: bool = Field(
        default=False,
        description="When True, state-owned sector prioritizes cost-plus stable supply over profit-maximizing markups",
    )


class ADICOClause(BaseModel):
    """Declarative institutional rule following Elinor Ostrom's ADICO Institutional Grammar.

    * **A (Attributes)**  -- Scope of economic actors/sectors bound (``"all_firms"`` or sector key).
    * **D (Deontic)**     -- Normative operator: ``"MUST"``, ``"MUST_NOT"``, or ``"MAY"``.
    * **I (Aim)**         -- Executable institutional rule kind.
    * **C (Conditions)**  -- Quantitative threshold & persistence window (``threshold``, ``consecutive_periods``).
    * **O (Or-Else)**     -- Explicit consequence or rate parameter (``rate``, ``or_else``).
    """

    model_config = ConfigDict(frozen=True)

    clause_id: str
    title: str = ""
    attributes: str = Field(default="all_firms", description="Target scope: 'all_firms' or a specific sector key")
    deontic: ADICODeontic = "MUST"
    aim: ADICOClauseKind
    threshold: Decimal = Field(default=Decimal("0.00"), description="Trigger threshold (profit, market share, or strike count)")
    consecutive_periods: int = Field(default=1, ge=1, description="Required consecutive periods meeting threshold")
    rate: Decimal = Field(default=Decimal("0.00"), description="Marginal tax rate, surtax rate, or CapEx credit ratio")
    or_else: str = Field(default="", description="Human-readable institutional sanction/consequence description")

    def applies_to(self, sector: str) -> bool:
        return self.attributes in ("all_firms", "*", sector)


class ADICOExecutionEvent(BaseModel):
    """Auditable record emitted whenever a declarative ``ADICOClause`` fires in a Virtual Society."""

    model_config = ConfigDict(frozen=True)

    period: int
    clause_id: str
    aim: ADICOClauseKind
    subject_org: str
    sector: str
    observed_value: Decimal
    threshold: Decimal
    effect_amount: Decimal = Decimal("0.00")
    summary: str = ""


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

    # 2. Property, Taxation & Capital Return Rules (Global defaults + Per-Sector Overrides)
    state_ownership_bps: int = Field(
        default=0,
        ge=0,
        le=10000,
        description="Default public/state equity share in basis points (0=private, 10000=SOE, 5000=mixed)",
    )
    sector_ownership: tuple[SectorOwnershipRule, ...] = Field(
        default=(),
        description="Optional per-sector ownership & entry overrides (e.g. SOE upstream + private downstream)",
    )
    soe_efficiency_factor: Decimal = Field(
        default=Decimal("0.9000"),
        gt=Decimal("0.1000"),
        le=Decimal("1.0000"),
        description="Institutional agency-efficiency factor for state-owned enterprises",
    )
    soe_soft_budget_backstop: bool = True
    vat_rate_default: Decimal = Decimal("0.13")
    cit_rate: Decimal = Decimal("0.20")
    personal_income_tax_rate: Decimal | None = Field(
        default=None,
        description="Optional personal income tax rate override (defaults to cit_rate when omitted)",
    )
    enable_capital_return: bool = True
    min_dividend_payout_ratio: Decimal = Decimal("0.50")
    base_fiscal_transfer_ratio: Decimal = Field(
        default=Decimal("1.00"),
        description="Baseline fiscal transfer payout ratio in normal periods (higher in welfare regimes)",
    )
    shock_fiscal_transfer_ratio: Decimal = Field(
        default=Decimal("1.15"),
        description="Counter-cyclical fiscal transfer ratio during exogenous shocks",
    )

    # 2B. Unified Macro Monetary & Fiscal Welfare Rules (v2 + v3 Unified Charter, RFC-0009)
    monetary: MonetaryPolicyRule = Field(default_factory=MonetaryPolicyRule)
    welfare: WelfarePolicyRule = Field(default_factory=WelfarePolicyRule)

    # 3. CapEx / Productivity Reinvestment Rules
    capex_enabled: bool = True
    capex_upgrade_cost: Decimal = Decimal("1200.00")
    capex_labor_reduction_ratio: Decimal = Decimal("0.15")

    # 4. De-Godified Compliance & Enforcement Code
    enforcement: EnforcementPolicy = Field(default_factory=EnforcementPolicy)

    # 4B. Declarative ADICO Institutional Clauses (Progressive Tax, Antitrust, Repeat-Offender Revocation, CapEx Credits)
    adico_clauses: tuple[ADICOClause, ...] = Field(
        default=(),
        description="First-class declarative ADICO clauses interpreted dynamically by the society engine",
    )

    # 5. Macro Sustainability Guardrail Thresholds (for L_macro gradient)
    max_household_cash_drain_ratio: Decimal = Decimal("0.35")
    max_unsold_inventory_ratio: Decimal = Decimal("0.25")
    max_hhi_threshold: Decimal = Decimal("0.75")
    min_tax_compliance_rate: Decimal = Decimal("0.85")
    max_price_swing_pct: Decimal = Decimal("35.00")

    def sector_rule(self, sector: str) -> SectorOwnershipRule | None:
        for rule in self.sector_ownership:
            if rule.sector == sector:
                return rule
        return None

    def ownership_bps_for(self, sector: str) -> int:
        rule = self.sector_rule(sector)
        return rule.state_ownership_bps if rule is not None else self.state_ownership_bps

    def min_dividend_for(self, sector: str) -> Decimal:
        rule = self.sector_rule(sector)
        if rule is not None and rule.min_dividend_payout_ratio is not None:
            return rule.min_dividend_payout_ratio
        return self.min_dividend_payout_ratio

    def is_public_utility_sector(self, sector: str) -> bool:
        rule = self.sector_rule(sector)
        return bool(rule.public_utility_pricing) if rule is not None else False


def compute_adico_effective_cit_rate(
    charter: SocietyCharter,
    *,
    period: int,
    org_id: str,
    sector: str,
    pretax_profit: Decimal,
    capex_spent: Decimal = Decimal("0.00"),
) -> tuple[Decimal, list[ADICOExecutionEvent]]:
    """Evaluate declarative ``PROGRESSIVE_CIT_BRACKET`` and ``CAPEX_TAX_CREDIT`` ADICO clauses.

    Computes exact piecewise marginal progressive corporate income tax over sorted profit
    thresholds, applies any CapEx tax credit, and returns the blended effective CIT rate
    clamped safely to ``[0.0000, 0.5000]`` along with auditable ``ADICOExecutionEvent``s.
    """
    profit = _q2(pretax_profit)
    if profit <= Decimal("0.00"):
        return _q4(charter.cit_rate), []

    events: list[ADICOExecutionEvent] = []
    brackets = sorted(
        (c for c in charter.adico_clauses if c.aim == "PROGRESSIVE_CIT_BRACKET" and c.applies_to(sector)),
        key=lambda c: c.threshold,
    )

    if not brackets:
        total_tax = _q2(profit * charter.cit_rate)
    else:
        total_tax = Decimal("0.00")
        prev_floor = Decimal("0.00")
        cur_rate = charter.cit_rate
        for br in brackets:
            if profit <= br.threshold:
                break
            slice_amt = _q2(br.threshold - prev_floor)
            if slice_amt > Decimal("0.00"):
                total_tax = _q2(total_tax + _q2(slice_amt * cur_rate))
            prev_floor = br.threshold
            cur_rate = br.rate
            top_slice = _q2(profit - br.threshold)
            events.append(
                ADICOExecutionEvent(
                    period=period,
                    clause_id=br.clause_id,
                    aim="PROGRESSIVE_CIT_BRACKET",
                    subject_org=org_id,
                    sector=sector,
                    observed_value=profit,
                    threshold=br.threshold,
                    effect_amount=_q2(top_slice * max(Decimal("0.00"), br.rate - charter.cit_rate)),
                    summary=f"利润 {profit} 超过累进档线 {br.threshold}，超额部分适用边际税率 {br.rate * 100:.1f}%",
                )
            )
        rem_slice = _q2(profit - prev_floor)
        if rem_slice > Decimal("0.00"):
            total_tax = _q2(total_tax + _q2(rem_slice * cur_rate))

    # Apply CapEx R&D Tax Credit clauses (incentivizing genuine productivity investment)
    capex = _q2(capex_spent)
    if capex > Decimal("0.00"):
        for cr in charter.adico_clauses:
            if cr.aim != "CAPEX_TAX_CREDIT" or not cr.applies_to(sector):
                continue
            if capex >= cr.threshold:
                credit = min(total_tax, _q2(capex * cr.rate))
                if credit > Decimal("0.00"):
                    total_tax = _q2(total_tax - credit)
                    events.append(
                        ADICOExecutionEvent(
                            period=period,
                            clause_id=cr.clause_id,
                            aim="CAPEX_TAX_CREDIT",
                            subject_org=org_id,
                            sector=sector,
                            observed_value=capex,
                            threshold=cr.threshold,
                            effect_amount=credit,
                            summary=f"研发技改投入 {capex} 触发研发税抵免 {credit}（抵免比例 {cr.rate * 100:.1f}%）",
                        )
                    )

    eff_rate = _q4(min(Decimal("0.5000"), max(Decimal("0.0000"), total_tax / profit)))
    return eff_rate, events


def evaluate_adico_antitrust_clauses(
    charter: SocietyCharter,
    *,
    period: int,
    org_id: str,
    sector: str,
    market_share: Decimal,
    consecutive_dominant_periods: int,
    period_revenue: Decimal,
) -> list[tuple[ADICOClause, Decimal, ADICOExecutionEvent]]:
    """Evaluate declarative ``ANTITRUST_WINDFALL_SURTAX`` clauses against sustained market dominance."""
    triggered: list[tuple[ADICOClause, Decimal, ADICOExecutionEvent]] = []
    rev = _q2(period_revenue)
    if rev <= Decimal("0.00"):
        return triggered
    for cl in charter.adico_clauses:
        if cl.aim != "ANTITRUST_WINDFALL_SURTAX" or not cl.applies_to(sector):
            continue
        if market_share >= cl.threshold and consecutive_dominant_periods >= cl.consecutive_periods:
            surtax = _q2(rev * cl.rate)
            if surtax > Decimal("0.00"):
                ev = ADICOExecutionEvent(
                    period=period,
                    clause_id=cl.clause_id,
                    aim="ANTITRUST_WINDFALL_SURTAX",
                    subject_org=org_id,
                    sector=sector,
                    observed_value=_q4(market_share),
                    threshold=cl.threshold,
                    effect_amount=surtax,
                    summary=(
                        f"{org_id} 市场份额 {market_share * 100:.1f}% 连续 {consecutive_dominant_periods} 期达到反垄断阈值 "
                        f"{cl.threshold * 100:.1f}%，触发反垄断暴利税 {surtax}（税率 {cl.rate * 100:.1f}%）"
                    ),
                )
                triggered.append((cl, surtax, ev))
    return triggered


def evaluate_adico_repeat_offender_clauses(
    charter: SocietyCharter,
    *,
    period: int,
    org_id: str,
    sector: str,
    evasion_strikes: int,
) -> list[tuple[ADICOClause, ADICOExecutionEvent]]:
    """Evaluate declarative ``REPEAT_OFFENDER_REVOCATION`` clauses against cumulative evasion strikes."""
    triggered: list[tuple[ADICOClause, ADICOExecutionEvent]] = []
    for cl in charter.adico_clauses:
        if cl.aim != "REPEAT_OFFENDER_REVOCATION" or not cl.applies_to(sector):
            continue
        if Decimal(evasion_strikes) >= cl.threshold:
            ev = ADICOExecutionEvent(
                period=period,
                clause_id=cl.clause_id,
                aim="REPEAT_OFFENDER_REVOCATION",
                subject_org=org_id,
                sector=sector,
                observed_value=Decimal(evasion_strikes),
                threshold=cl.threshold,
                effect_amount=Decimal("0.00"),
                summary=f"{org_id} 累计查实逃税 {evasion_strikes} 次达到累犯红线 ({int(cl.threshold)} 次)，依法永久吊销市场准入执照",
            )
            triggered.append((cl, ev))
    return triggered


def evaluate_adico_counter_cyclical_rescue(
    charter: SocietyCharter,
    *,
    period: int,
    cpi_inflation: Decimal,
    unemployment_rate: Decimal,
    base_welfare_budget: Decimal,
) -> tuple[Decimal, list[ADICOExecutionEvent]]:
    """Evaluate declarative ``COUNTER_CYCLICAL_RESCUE_TRIGGER`` clauses (deflation / unemployment backstop).

    * If ``threshold <= 0``: fires when ``cpi_inflation <= threshold`` (deflation rescue trigger).
    * If ``threshold > 0``: fires when ``unemployment_rate >= threshold`` (unemployment rescue trigger).
    Returns ``(extra_welfare_budget, events)``.
    """
    extra = Decimal("0.00")
    events: list[ADICOExecutionEvent] = []
    anchor = base_welfare_budget if base_welfare_budget > Decimal("0.00") else Decimal("400.00")
    for cl in charter.adico_clauses:
        if cl.aim != "COUNTER_CYCLICAL_RESCUE_TRIGGER":
            continue
        fired = False
        obs = Decimal("0.0000")
        reason = ""
        if cl.threshold <= Decimal("0.0000"):
            obs = _q4(cpi_inflation)
            if obs <= cl.threshold:
                fired = True
                reason = f"通胀率 {obs * 100:.1f}% 跌破反通缩救助阈值 {cl.threshold * 100:.1f}%"
        else:
            obs = _q4(unemployment_rate)
            if obs >= cl.threshold:
                fired = True
                reason = f"失业率 {obs * 100:.1f}% 突破稳就业救助阈值 {cl.threshold * 100:.1f}%"
        if fired:
            boost = _q2(anchor * cl.rate)
            if boost > Decimal("0.00"):
                extra = _q2(extra + boost)
                events.append(
                    ADICOExecutionEvent(
                        period=period,
                        clause_id=cl.clause_id,
                        aim="COUNTER_CYCLICAL_RESCUE_TRIGGER",
                        subject_org="treasury",
                        sector="public_fiscal",
                        observed_value=obs,
                        threshold=cl.threshold,
                        effect_amount=boost,
                        summary=f"{reason}，自动触发逆周期财政救助追加预算 {boost}（比例 {cl.rate * 100:.0f}%）",
                    )
                )
    return extra, events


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
    "ADICODeontic",
    "ADICOClauseKind",
    "SectorEntryMode",
    "MonetaryRegimeKind",
    "WelfareRegimeKind",
    "MonetaryPolicyRule",
    "WelfarePolicyRule",
    "EnforcementPolicy",
    "SectorOwnershipRule",
    "ADICOClause",
    "ADICOExecutionEvent",
    "SocietyCharter",
    "MacroVitalSigns",
    "MacroIssueSignal",
    "MacroSustainabilityReport",
    "compute_adico_effective_cit_rate",
    "evaluate_adico_antitrust_clauses",
    "evaluate_adico_repeat_offender_clauses",
    "evaluate_adico_counter_cyclical_rescue",
    "evaluate_macro_sustainability",
]
