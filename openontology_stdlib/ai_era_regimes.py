"""AI-Era Four-Regime Comparative Economic Simulation & Live 3-LLM Probe.

Strictly neutral, assumption-transparent, Stock-Flow & Physical-Resource conserved
comparative laboratory exploring how four distinct institutional architectures behave
as AI automation substitutes routine human labor (``alpha: 0.15 -> 0.95``) across
physical energy/compute scarcity vs. post-scarcity regimes:

1. ``AI_LAISSEZ_FAIRE``        — Pure private AI capital equity, market pricing, 0% AI tax
2. ``AI_TAX_DIVIDEND_MARKET``  — Private AI & market pricing + AI capital profit tax funding UBI
3. ``DUAL_TRACK_UBS_MARKET``   — Public AI zero-price basic essentials (UBS) + market scarce/R&D track
4. ``PURE_NEED_COMMONS``       — Moneyless public AI commons ("各尽所能，按需分配") with intrinsic/
                                 reputation effort, declared needs, physical queueing & Hayekian friction

Every world enforces TWO exact ``0.00`` conservation laws on every period:
* Financial Stock-Flow Conservation: ``household_cash + firm_cash + treasury + public_utility == M0``
* Physical Resource Conservation:    ``produced + inv_prev == allocated + inv_end`` (Basic, Scarce, Energy)

Note: This module is a simulation/runtime experiment inside ``openontology_stdlib`` and MUST NOT
be imported by ``openontology_stdlib/__init__.py`` (which remains 100% pure PIM).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_UP
import json
import math
import os
from pathlib import Path
import random
import time
import urllib.request
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


RegimeId = Literal[
    "AI_LAISSEZ_FAIRE",
    "AI_TAX_DIVIDEND_MARKET",
    "DUAL_TRACK_UBS_MARKET",
    "PURE_NEED_COMMONS",
]
AbundanceLevel = Literal["tight", "moderate", "abundant", "post_scarcity"]

REGIME_META: dict[RegimeId, dict[str, str]] = {
    "AI_LAISSEZ_FAIRE": {
        "short_zh": "纯私有 AI 资本主义",
        "code_zh": "体制 A · 纯私有 AI 资本主义",
        "desc_zh": "AI 算力资本私有、自由市场定价、0% AI 资本税、无全民分红；完全依靠工资、股息与 AI 降价出清。",
    },
    "AI_TAX_DIVIDEND_MARKET": {
        "short_zh": "AI 资本税 + 全民分红",
        "code_zh": "体制 B · AI 资本税 + 全民分红市场制",
        "desc_zh": "保留私有 AI 与双层市场价格发现，对 AI 资本盈余征收 48% 税负并 1:1 发放无条件全民 AI 分红（UBI）。",
    },
    "DUAL_TRACK_UBS_MARKET": {
        "short_zh": "双轨制（基本保障+稀缺市场）",
        "code_zh": "体制 C · 双轨混合制（公有基本保障 × 稀缺品市场）",
        "desc_zh": "公有 AI 算力零价按需兜底可饱和基本生活品（UBS），不可饱和稀缺/前沿创新品保留市场定价与研发激励。",
    },
    "PURE_NEED_COMMONS": {
        "short_zh": "各尽所能，按需分配",
        "code_zh": "体制 D · 公有 AI「各尽所能，按需分配」",
        "desc_zh": "取消货币工资与私有股本，公有 AI 算力按需分配；劳动与科研靠内生兴趣+社会声望，受能源上限与信息匹配约束。",
    },
}

ABUNDANCE_ENERGY_MAP: dict[AbundanceLevel, Decimal] = {
    "tight": Decimal("180.00"),
    "moderate": Decimal("320.00"),
    "abundant": Decimal("680.00"),
    "post_scarcity": Decimal("1900.00"),
}

ABUNDANCE_LABELS_ZH: dict[AbundanceLevel, str] = {
    "tight": "能源算力偏紧 (E=180)",
    "moderate": "能源算力中等 (E=320)",
    "abundant": "能源算力充裕 (E=680)",
    "post_scarcity": "聚变级极大丰裕 (E=1900)",
}


def _q2(val: Decimal | float | int) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _q4(val: Decimal | float | int) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def _floor2(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_FLOOR)


def _gini(values: list[float]) -> float:
    n = len(values)
    if n == 0:
        return 0.0
    xs = sorted(max(0.0, float(v)) for v in values)
    total = sum(xs)
    if total <= 1e-12:
        return 0.0
    num = sum((2 * (i + 1) - n - 1) * x for i, x in enumerate(xs))
    return round(max(0.0, min(1.0, num / (n * total))), 4)


class AIEraConfig(BaseModel):
    """Explicit, transparent parameter configuration for one AI-era institutional universe."""

    model_config = ConfigDict(frozen=True)

    regime: RegimeId = "AI_LAISSEZ_FAIRE"
    ai_substitution_alpha: Decimal = Field(default=Decimal("0.88"), ge=Decimal("0.05"), le=Decimal("0.98"))
    abundance_level: AbundanceLevel = "moderate"
    energy_compute_cap: Decimal | None = None
    periods: int = Field(default=12, ge=3, le=40)
    n_persons: int = Field(default=40, ge=10, le=200)
    seed: int = 42

    # Physical & preference structure (symmetric across ALL 4 regimes)
    basic_survival_floor: Decimal = Decimal("2.00")
    basic_satiation_cap: Decimal = Decimal("5.00")
    scarce_aspiration_base: Decimal = Decimal("12.00")

    # Institutional parameters (used by their respective regimes)
    ai_tax_rate_regime_b: Decimal = Decimal("0.48")
    ai_tax_rate_regime_c: Decimal = Decimal("0.30")
    commons_prestige_multiplier: Decimal = Decimal("1.75")
    commons_civic_restraint_strength: Decimal = Decimal("0.20")

    @property
    def effective_energy_cap(self) -> Decimal:
        if self.energy_compute_cap is not None:
            return _q2(self.energy_compute_cap)
        return ABUNDANCE_ENERGY_MAP[self.abundance_level]


class AIEraPeriodMetrics(BaseModel):
    """Exact per-period physical, distributional, innovation, and conservation audit."""

    model_config = ConfigDict(frozen=True)

    period: int
    tfp: float
    ai_capital: float
    basic_produced: float
    basic_consumed: float
    scarce_produced: float
    scarce_allocated: float
    basic_price: float
    scarce_price: float
    energy_used_pct: float
    avg_rd_effort: float
    avg_routine_effort: float
    bottom40_survival_pct: float
    bottom40_satiation_pct: float
    all_satiation_pct: float
    basic_shortage_rate_pct: float
    scarce_shortage_rate_pct: float
    hayek_match_efficiency_pct: float
    consumption_gini: float
    social_welfare_index: float
    bottom40_welfare_index: float
    financial_conservation_error: str
    physical_conservation_error: str


class AIEraRunReport(BaseModel):
    """Complete multi-period report for one AI-era regime universe."""

    model_config = ConfigDict(frozen=True)

    regime: RegimeId
    regime_zh: str
    ai_substitution_alpha: float
    abundance_level: AbundanceLevel
    energy_compute_cap: float
    periods_count: int
    # Steady-state (second half average) headline indicators
    bottom40_survival_pct: float
    bottom40_satiation_pct: float
    all_satiation_pct: float
    basic_shortage_rate_pct: float
    scarce_shortage_rate_pct: float
    hayek_match_efficiency_pct: float
    consumption_gini: float
    social_welfare_index: float
    bottom40_welfare_index: float
    avg_rd_effort: float
    final_tfp: float
    tfp_growth_pct: float
    avg_energy_used_pct: float
    # Hard exact-zero invariants
    all_financial_exact_zero: bool
    all_physical_exact_zero: bool
    max_financial_error: str
    max_physical_error: str
    series: list[AIEraPeriodMetrics]


@dataclass
class _Resident:
    idx: int
    tier: Literal["top", "mid", "bottom"]
    skill_rd: float
    skill_routine: float
    intrinsic_drive: float  # [0.22, 0.88]
    civic_restraint: float  # lower => less over-claiming in commons
    equity_bps: int
    deposit: Decimal
    last_basic: float = 4.0


class AIEraSimulator:
    """Stock-Flow & Physically Conserved AI-Era Four-Regime Comparative Simulator."""

    def __init__(self, config: AIEraConfig) -> None:
        self.cfg = config
        self.rng = random.Random(config.seed)
        self.residents: list[_Resident] = self._build_residents()

        self.moneyless = config.regime == "PURE_NEED_COMMONS"
        if self.moneyless:
            for r in self.residents:
                r.deposit = Decimal("0.00")
                r.equity_bps = 0
            self.basic_firm_cash = Decimal("0.00")
            self.scarce_firm_cash = Decimal("0.00")
            self.treasury_cash = Decimal("0.00")
            self.public_utility_cash = Decimal("0.00")
            self.m0_total = Decimal("0.00")
        else:
            self.basic_firm_cash = Decimal("2400.00")
            self.scarce_firm_cash = Decimal("1600.00")
            self.treasury_cash = Decimal("800.00")
            self.public_utility_cash = Decimal("0.00")
            self.m0_total = (
                sum((r.deposit for r in self.residents), Decimal("0.00"))
                + self.basic_firm_cash
                + self.scarce_firm_cash
                + self.treasury_cash
                + self.public_utility_cash
            )

        self.tfp = 1.0
        self.ai_capital = 100.0
        self.basic_inventory = Decimal("0.00")
        self.scarce_inventory = Decimal("0.00")

    def _build_residents(self) -> list[_Resident]:
        n = self.cfg.n_persons
        n_top = max(1, round(n * 0.15))
        n_bottom = max(1, round(n * 0.40))
        n_mid = max(1, n - n_top - n_bottom)

        # Allocate exact 10,000 equity bps (78% top, 20% mid, 2% bottom)
        def _split_bps(total_bps: int, count: int) -> list[int]:
            base, rem = divmod(total_bps, count)
            return [base + (1 if i < rem else 0) for i in range(count)]

        top_bps = _split_bps(7800, n_top)
        mid_bps = _split_bps(2000, n_mid)
        bot_bps = _split_bps(200, n_bottom)

        residents: list[_Resident] = []
        idx = 0
        for tier, count, bps_list, s_rd, init_dep in [
            ("top", n_top, top_bps, 2.40, Decimal("420.00")),
            ("mid", n_mid, mid_bps, 1.05, Decimal("140.00")),
            ("bottom", n_bottom, bot_bps, 0.12, Decimal("60.00")),
        ]:
            for j in range(count):
                intrinsic = round(self.rng.uniform(0.24, 0.86), 4)
                # Higher intrinsic civic spirit correlates moderately with self-restraint in commons
                restraint = round(
                    max(0.65, min(1.28, 1.14 - 0.42 * intrinsic + self.rng.uniform(-0.08, 0.08))),
                    4,
                )
                residents.append(
                    _Resident(
                        idx=idx,
                        tier=tier,  # type: ignore[arg-type]
                        skill_rd=s_rd,
                        skill_routine=1.0,
                        intrinsic_drive=intrinsic,
                        civic_restraint=restraint,
                        equity_bps=bps_list[j],
                        deposit=init_dep,
                    )
                )
                idx += 1
        assert sum(r.equity_bps for r in residents) == 10000
        return residents

    def _resident_welfare(
        self,
        *,
        basic_qty: float,
        scarce_eff_qty: float,
        e_rd: float,
        l_routine: float,
        intrinsic: float,
        prestige_mult: float,
        queue_rate: float,
    ) -> float:
        """Single symmetric welfare evaluator applied identically to ALL 4 regimes."""
        b_floor = float(self.cfg.basic_survival_floor)
        b_sat = float(self.cfg.basic_satiation_cap)

        # 1. Basic essentials utility: strict survival cliff below b_floor, saturates cleanly at b_sat
        b_capped = min(basic_qty, b_sat)
        if b_capped < b_floor:
            shortfall = b_floor - b_capped
            u_basic = 1.6 * (b_capped / b_floor) - 4.8 * (shortfall / b_floor) ** 1.6
        else:
            progress = (b_capped - b_floor) / max(0.01, b_sat - b_floor)
            u_basic = 1.6 + 2.4 * math.log1p(2.5 * progress) / math.log1p(2.5)

        # 2. Scarce / positional / innovation goods utility: concave, non-satiating
        u_scarce = 2.6 * math.log1p(0.85 * max(0.0, scarce_eff_qty))

        # 3. Intrinsic/reputation fulfillment minus effort disutility
        u_intrinsic = 0.55 * intrinsic * prestige_mult * math.log1p(3.5 * e_rd)
        c_effort = 0.85 * (e_rd ** 2) + 0.50 * (l_routine ** 2)

        # 4. Queueing / rationing waiting disutility (0 in market regimes; rises with shortage rate)
        c_queue = 1.65 * (max(0.0, queue_rate) ** 1.35)

        return u_basic + u_scarce + u_intrinsic - c_effort - c_queue

    def _pay_from_cash_pool(
        self,
        pool_cash: Decimal,
        claims: list[Decimal],
    ) -> tuple[Decimal, list[Decimal]]:
        """Pay non-negative claims from a finite cash pool with exact 0.00 conservation."""
        total_claim = sum(claims, Decimal("0.00"))
        if total_claim <= Decimal("0.00") or pool_cash <= Decimal("0.00"):
            return pool_cash, [Decimal("0.00")] * len(claims)
        if total_claim <= pool_cash:
            return _q2(pool_cash - total_claim), [_q2(c) for c in claims]
        scale = pool_cash / total_claim
        paid = [_floor2(c * scale) for c in claims]
        paid_sum = sum(paid, Decimal("0.00"))
        rem_cash = _q2(pool_cash - paid_sum)
        return rem_cash, paid

    def _distribute_dividends_exact(self, pool_cash: Decimal) -> tuple[Decimal, list[Decimal]]:
        """Distribute cash strictly by integer equity_bps (sum = 10,000) with exact 0.00 conservation."""
        if pool_cash <= Decimal("0.00"):
            return Decimal("0.00"), [Decimal("0.00")] * len(self.residents)
        payouts = [_floor2(pool_cash * Decimal(r.equity_bps) / Decimal(10000)) for r in self.residents]
        paid_sum = sum(payouts, Decimal("0.00"))
        rem = _q2(pool_cash - paid_sum)
        # Assign sub-cent rounding residual to largest equity holder so exact 0.00 holds
        if rem > Decimal("0.00"):
            top_idx = max(range(len(self.residents)), key=lambda i: self.residents[i].equity_bps)
            payouts[top_idx] = _q2(payouts[top_idx] + rem)
            rem = Decimal("0.00")
        return rem, payouts

    def _reconcile_errors(
        self,
        *,
        b_prev: Decimal,
        b_prod: Decimal,
        b_cons: Decimal,
        b_end: Decimal,
        s_prev: Decimal,
        s_prod: Decimal,
        s_alloc: Decimal,
        s_end: Decimal,
        e_max: Decimal,
        e_b: Decimal,
        e_s: Decimal,
        e_idle: Decimal,
    ) -> tuple[Decimal, Decimal]:
        money_now = (
            sum((r.deposit for r in self.residents), Decimal("0.00"))
            + self.basic_firm_cash
            + self.scarce_firm_cash
            + self.treasury_cash
            + self.public_utility_cash
        )
        fin_err = abs(_q2(money_now - self.m0_total))
        phys_b_err = abs(_q2(b_prev + b_prod - b_cons - b_end))
        phys_s_err = abs(_q2(s_prev + s_prod - s_alloc - s_end))
        phys_e_err = abs(_q2(e_b + e_s + e_idle - e_max))
        phys_err = max(phys_b_err, phys_s_err, phys_e_err)
        return fin_err, phys_err

    def run(self) -> AIEraRunReport:
        cfg = self.cfg
        alpha = float(cfg.ai_substitution_alpha)
        e_max_dec = cfg.effective_energy_cap
        e_max = float(e_max_dec)
        n = len(self.residents)
        b_floor = float(cfg.basic_survival_floor)
        b_sat = float(cfg.basic_satiation_cap)
        regime = cfg.regime

        ref_rd_effort = sum(r.skill_rd * 0.65 for r in self.residents)
        ref_routine_effort = float(n) * 0.65

        series: list[AIEraPeriodMetrics] = []
        max_fin_err = Decimal("0.00")
        max_phys_err = Decimal("0.00")

        for period in range(1, cfg.periods + 1):
            b_prev = self.basic_inventory
            s_prev = self.scarce_inventory

            # ---------------------------------------------------------------
            # STEP 1: Resident Effort Choice ("各尽所能" vs Monetary Wages)
            # ---------------------------------------------------------------
            # Wage rates emerge from AI substitution alpha & TFP:
            # - Routine labor wage collapses smoothly as alpha -> 0.95
            # - Frontier R&D / AI-governance wage rises with alpha & TFP
            if regime == "PURE_NEED_COMMONS":
                w_routine = 0.0
                w_rd = 0.0
                prestige_mult = float(cfg.commons_prestige_multiplier)
            else:
                rd_tax = (
                    0.05
                    if regime == "AI_LAISSEZ_FAIRE"
                    else (0.12 if regime == "AI_TAX_DIVIDEND_MARKET" else 0.10)
                )
                # At low alpha (0.15), routine workers comfortably cover basic satiation + scarce goods;
                # as alpha -> 0.95, routine wages collapse while frontier R&D skill premium rises.
                w_routine = 62.0 * ((1.0 - alpha) ** 1.65) * (self.tfp ** 0.55)
                w_rd = 36.0 * (0.45 + 0.90 * alpha) * (self.tfp ** 0.80) * (1.0 - rd_tax)
                prestige_mult = 1.0

            # Representative price index: AI deflation genuinely lowers basic goods prices!
            est_p_basic = max(1.20, 6.0 / (0.85 + 0.95 * alpha * (self.tfp ** 0.45)))
            est_p_scarce = max(4.00, 12.0 / (0.80 + 0.35 * alpha))

            e_rd_list: list[float] = []
            l_routine_list: list[float] = []

            for r in self.residents:
                # Severe survival stress in prior period impairs effective cognitive capacity
                health_cap = 1.0 if r.last_basic >= b_floor else max(0.55, 0.55 + 0.45 * (r.last_basic / b_floor))

                # Marginal monetary incentive scales with expected real purchasing power gain
                if regime == "PURE_NEED_COMMONS":
                    mon_rd_gain = 0.0
                    mon_routine_gain = 0.0
                else:
                    # Wealth effect: higher deposit slightly lowers marginal utility of cash
                    cash_mu = 1.0 / (1.0 + float(r.deposit) / 420.0)
                    # In Regime B (UBI) and Regime C (free basic UBS), basic survival anxiety is lower
                    safety_damp = 0.90 if regime in ("AI_TAX_DIVIDEND_MARKET", "DUAL_TRACK_UBS_MARKET") else 1.0
                    mon_rd_gain = (w_rd * r.skill_rd / est_p_scarce) * (0.42 + 0.58 * cash_mu) * safety_damp
                    mon_routine_gain = (w_routine * r.skill_routine / est_p_basic) * (0.45 + 0.75 * cash_mu) * safety_damp

                # Optimize e_rd in [0, health_cap] via fine grid (transparent maximization of symmetric utility)
                best_e = 0.0
                best_e_val = -1e9
                for step in range(21):
                    cand = health_cap * (step / 20.0)
                    val = (
                        0.55 * r.intrinsic_drive * prestige_mult * math.log1p(3.5 * cand)
                        + 0.48 * math.log1p(max(0.0, mon_rd_gain * cand))
                        - 0.85 * (cand ** 2)
                    )
                    if val > best_e_val:
                        best_e_val = val
                        best_e = cand

                # Optimize routine labor l_routine in [0, health_cap]
                best_l = 0.0
                best_l_val = -1e9
                # In commons, civic-minded residents still pitch in for remaining non-automated human care
                commons_duty = (1.0 - alpha) * 0.45 * r.intrinsic_drive * prestige_mult if regime == "PURE_NEED_COMMONS" else 0.0
                for step in range(21):
                    cand = health_cap * (step / 20.0)
                    val = (
                        commons_duty * math.log1p(2.5 * cand)
                        + 0.62 * math.log1p(max(0.0, mon_routine_gain * cand))
                        - 0.50 * (cand ** 2)
                    )
                    if val > best_l_val:
                        best_l_val = val
                        best_l = cand

                e_rd_list.append(best_e)
                l_routine_list.append(best_l)

            total_rd_eff = sum(r.skill_rd * e for r, e in zip(self.residents, e_rd_list))
            total_routine_eff = sum(r.skill_routine * l for r, l in zip(self.residents, l_routine_list))
            rd_index = total_rd_eff / max(1e-6, ref_rd_effort)
            routine_index = total_routine_eff / max(1e-6, ref_routine_effort)

            # ---------------------------------------------------------------
            # STEP 2: Income & Fiscal Settlement (Market & Dual-Track Regimes)
            # ---------------------------------------------------------------
            if not self.moneyless:
                # 2a. Basic firm pays routine wages (or in Regime C, public utility pays basic maintenance)
                routine_claims = [_q2(w_routine * l) for l in l_routine_list]
                rd_claims = [_q2(w_rd * r.skill_rd * e) for r, e in zip(self.residents, e_rd_list)]

                if regime == "DUAL_TRACK_UBS_MARKET":
                    # Public utility gets funded from treasury AI-compute levy and pays basic maintenance/routine workers
                    avail_pub = _q2(self.public_utility_cash + self.treasury_cash * Decimal("0.65"))
                    transfer_t = _q2(avail_pub - self.public_utility_cash)
                    self.treasury_cash = _q2(self.treasury_cash - transfer_t)
                    self.public_utility_cash = _q2(self.public_utility_cash + transfer_t)
                    self.public_utility_cash, paid_routine = self._pay_from_cash_pool(
                        self.public_utility_cash, routine_claims
                    )
                    # Also pay a public-compute R&D stipend from remaining utility cash
                    pub_rd_claims = [_q2(c * Decimal("0.20")) for c in rd_claims]
                    self.public_utility_cash, paid_pub_rd = self._pay_from_cash_pool(
                        self.public_utility_cash, pub_rd_claims
                    )
                    mkt_rd_claims = [_q2(c * Decimal("0.80")) for c in rd_claims]
                    self.scarce_firm_cash, paid_mkt_rd = self._pay_from_cash_pool(
                        self.scarce_firm_cash, mkt_rd_claims
                    )
                    for i, r in enumerate(self.residents):
                        r.deposit = _q2(r.deposit + paid_routine[i] + paid_pub_rd[i] + paid_mkt_rd[i])
                else:
                    self.basic_firm_cash, paid_routine = self._pay_from_cash_pool(
                        self.basic_firm_cash, routine_claims
                    )
                    self.scarce_firm_cash, paid_rd = self._pay_from_cash_pool(
                        self.scarce_firm_cash, rd_claims
                    )
                    for i, r in enumerate(self.residents):
                        r.deposit = _q2(r.deposit + paid_routine[i] + paid_rd[i])

                # 2b. AI Capital Profits -> AI Capital Tax -> Shareholder Dividends
                ai_tax_rate = (
                    Decimal("0.00")
                    if regime == "AI_LAISSEZ_FAIRE"
                    else (cfg.ai_tax_rate_regime_b if regime == "AI_TAX_DIVIDEND_MARKET" else cfg.ai_tax_rate_regime_c)
                )
                buf_basic = Decimal("420.00")
                buf_scarce = Decimal("360.00")
                surplus_basic = max(Decimal("0.00"), _q2(self.basic_firm_cash - buf_basic))
                surplus_scarce = max(Decimal("0.00"), _q2(self.scarce_firm_cash - buf_scarce))
                # Distribute 80% of excess cash surplus as AI capital profit (20% retained as firm working buffer)
                dist_basic = _q2(surplus_basic * Decimal("0.80"))
                dist_scarce = _q2(surplus_scarce * Decimal("0.80"))
                self.basic_firm_cash = _q2(self.basic_firm_cash - dist_basic)
                self.scarce_firm_cash = _q2(self.scarce_firm_cash - dist_scarce)

                gross_ai_profit = _q2(dist_basic + dist_scarce)
                ai_tax_collected = _q2(gross_ai_profit * ai_tax_rate)
                net_dividends = _q2(gross_ai_profit - ai_tax_collected)

                self.treasury_cash = _q2(self.treasury_cash + ai_tax_collected)
                rem_div, div_payouts = self._distribute_dividends_exact(net_dividends)
                self.scarce_firm_cash = _q2(self.scarce_firm_cash + rem_div)
                for i, r in enumerate(self.residents):
                    r.deposit = _q2(r.deposit + div_payouts[i])

                # 2c. Regime B Universal AI Dividend (UBI) from Treasury
                if regime == "AI_TAX_DIVIDEND_MARKET":
                    dist_ubi = max(Decimal("0.00"), _q2(self.treasury_cash - Decimal("100.00")))
                    per_person_ubi = _floor2(dist_ubi / Decimal(n))
                    total_ubi_paid = _q2(per_person_ubi * Decimal(n))
                    self.treasury_cash = _q2(self.treasury_cash - total_ubi_paid)
                    for r in self.residents:
                        r.deposit = _q2(r.deposit + per_person_ubi)

            # ---------------------------------------------------------------
            # STEP 3: Physical Production & Energy/Compute Split (Exact 0.00)
            # ---------------------------------------------------------------
            # Productivity per unit energy in Basic Sector:
            # At low alpha, human routine labor is essential; at high alpha, AI drives basic output.
            human_basic_factor = alpha + (1.0 - alpha) * min(1.35, 0.25 + 0.85 * routine_index)
            eff_basic = self.tfp * (0.65 + 1.65 * alpha) * ((self.ai_capital / 100.0) ** 0.42) * human_basic_factor
            # Productivity in Scarce / Innovation / Positional Sector:
            # Depends meaningfully on human R&D/craft effort even when alpha is high!
            eff_scarce = self.tfp * (0.50 + 0.55 * alpha) * (0.30 + 0.70 * (max(0.05, rd_index) ** 0.62)) * ((self.ai_capital / 100.0) ** 0.36)

            basic_soc_sat = n * b_sat  # 200.0 units for 40 persons
            basic_price_dec = _q2(est_p_basic)
            basic_price = float(basic_price_dec)

            if regime in ("DUAL_TRACK_UBS_MARKET", "PURE_NEED_COMMONS"):
                # Public AI planner targets social basic satiation directly, capped by 75% of physical energy
                need_b_prod = max(0.0, basic_soc_sat - float(self.basic_inventory))
                e_needed_b = need_b_prod / max(1e-6, eff_basic)
                e_b_dec = _q2(min(e_max * 0.75, e_needed_b))
                e_s_dec = _q2(max(Decimal("0.00"), e_max_dec - e_b_dec))
                e_idle_dec = _q2(e_max_dec - e_b_dec - e_s_dec)
            else:
                # Market Basic Firm only produces up to EFFECTIVE MONETARY DEMAND (what households can pay for!)
                eff_basic_demand_units = 0.0
                for r in self.residents:
                    max_afford_units = float(r.deposit) * 0.92 / basic_price
                    eff_basic_demand_units += min(b_sat, max_afford_units)
                need_b_prod = max(0.0, eff_basic_demand_units - float(self.basic_inventory))
                e_needed_b = need_b_prod / max(1e-6, eff_basic)
                e_b_dec = _q2(min(e_max * 0.70, e_needed_b))

                # Market Scarce Firm deploys remaining energy proportional to broad-based active spending flow
                # (when wealth concentrates in low-MPC top tier, aggregate velocity drops -> real idle capacity!)
                rem_e = float(e_max_dec - e_b_dec)
                active_scarce_flow = 0.0
                for r in self.residents:
                    b_spend_est = min(float(r.deposit) * 0.92, b_sat * basic_price)
                    rem_dep = max(0.0, float(r.deposit) - b_spend_est)
                    mpc_s = 0.60 if r.tier == "bottom" else (0.50 if r.tier == "mid" else 0.34)
                    active_scarce_flow += rem_dep * mpc_s
                # Broad-based active flow benchmark (full capacity utilization requires broad consumer spending)
                broad_participation = sum(1 for r in self.residents if float(r.deposit) > b_sat * basic_price * 1.1) / n
                demand_util = min(
                    1.0,
                    max(
                        0.45,
                        (active_scarce_flow / 2600.0) * (0.68 + 0.38 * broad_participation),
                    ),
                )
                e_s_dec = _q2(rem_e * demand_util)
                e_idle_dec = _q2(e_max_dec - e_b_dec - e_s_dec)

            b_prod_dec = _q2(eff_basic * float(e_b_dec))
            # Diminishing physical/positional returns on scarce goods (even in post_scarcity, prime slots are finite!)
            s_prod_dec = _q2(eff_scarce * (max(0.0, float(e_s_dec)) ** 0.78))

            b_avail_dec = _q2(self.basic_inventory + b_prod_dec)
            s_avail_dec = _q2(self.scarce_inventory + s_prod_dec)

            # ---------------------------------------------------------------
            # STEP 4: Allocation, Pricing, Queueing & Hayekian Matching
            # ---------------------------------------------------------------
            basic_alloc_dec: list[Decimal] = [Decimal("0.00")] * n
            scarce_alloc_dec: list[Decimal] = [Decimal("0.00")] * n
            basic_shortage_rate = 0.0
            scarce_shortage_rate = 0.0
            scarce_price = 0.0

            if regime == "PURE_NEED_COMMONS":
                # Basic essentials: need declaration up to biological satiation b_sat
                b_claims = [Decimal(str(b_sat))] * n
                total_b_claim = sum(b_claims, Decimal("0.00"))
                if b_avail_dec >= total_b_claim:
                    basic_alloc_dec = b_claims
                    basic_shortage_rate = 0.0
                else:
                    basic_shortage_rate = float((total_b_claim - b_avail_dec) / total_b_claim)
                    per_b = _floor2(b_avail_dec / Decimal(n))
                    basic_alloc_dec = [per_b] * n

                # Scarce goods: declared needs with partial civic restraint (non-satiating!)
                # In post-scarcity, if physical capacity exceeds baseline aspiration, residents smoothly
                # expand quality-of-life consumption without leaving usable capacity wasted in warehouses.
                aspiration = float(cfg.scarce_aspiration_base) * (self.tfp ** 0.32)
                s_claims_f = [
                    aspiration * (1.0 - float(cfg.commons_civic_restraint_strength) * (1.15 - r.civic_restraint)) * r.civic_restraint
                    for r in self.residents
                ]
                s_claims_dec = [_q2(max(0.50, c)) for c in s_claims_f]
                total_s_claim = sum(s_claims_dec, Decimal("0.00"))

                if s_avail_dec >= total_s_claim:
                    # Post-scarcity abundance: zero queueing! Extra capacity upgrades shared quality-of-life proportionally
                    scarce_shortage_rate = 0.0
                    per_extra = _floor2((s_avail_dec - total_s_claim) / Decimal(n))
                    scarce_alloc_dec = [_q2(c + per_extra) for c in s_claims_dec]
                else:
                    scarce_shortage_rate = float((total_s_claim - s_avail_dec) / total_s_claim)
                    scale = s_avail_dec / total_s_claim
                    scarce_alloc_dec = [_floor2(c * scale) for c in s_claims_dec]

                # Hayekian preference-matching efficiency improves with AI data/alpha,
                # yet retains irreducible tacit-knowledge gap vs decentralized price bidding
                hayek_match = min(0.88, 0.58 + 0.24 * alpha)
                basic_price_out = 0.0

            elif regime == "DUAL_TRACK_UBS_MARKET":
                # Basic track: free UBS public allocation up to b_sat
                b_claims = [Decimal(str(b_sat))] * n
                total_b_claim = sum(b_claims, Decimal("0.00"))
                if b_avail_dec >= total_b_claim:
                    basic_alloc_dec = b_claims
                    basic_shortage_rate = 0.0
                else:
                    basic_shortage_rate = float((total_b_claim - b_avail_dec) / total_b_claim)
                    per_b = _floor2(b_avail_dec / Decimal(n))
                    basic_alloc_dec = [per_b] * n
                basic_price_out = 0.0

                # Scarce track: full decentralized market clearing via price p_S (0% queueing!)
                spend_s_list: list[Decimal] = []
                for r in self.residents:
                    # Heterogeneous MPC: lower cash reserves keep precautionary buffer
                    mpc = Decimal("0.62") if r.tier == "bottom" else (Decimal("0.55") if r.tier == "mid" else Decimal("0.46"))
                    sp = _q2(r.deposit * mpc)
                    r.deposit = _q2(r.deposit - sp)
                    spend_s_list.append(sp)
                total_spend_s = sum(spend_s_list, Decimal("0.00"))
                self.scarce_firm_cash = _q2(self.scarce_firm_cash + total_spend_s)

                if total_spend_s > Decimal("0.00") and s_avail_dec > Decimal("0.00"):
                    scarce_price = round(float(total_spend_s / s_avail_dec), 2)
                    scarce_alloc_dec = [_floor2(s_avail_dec * sp / total_spend_s) for sp in spend_s_list]
                else:
                    scarce_price = 0.0
                scarce_shortage_rate = 0.0
                hayek_match = 0.95

            else:
                # Regimes A & B: Market clearing for BOTH Basic and Scarce tracks
                basic_price_out = basic_price
                # Basic track: households spend up to b_sat * p_B constrained by own deposit
                desired_b_units: list[Decimal] = []
                for r in self.residents:
                    max_spend_b = _q2(r.deposit * Decimal("0.92"))
                    sat_cost = _q2(Decimal(str(b_sat)) * basic_price_dec)
                    sp_b = min(max_spend_b, sat_cost)
                    desired_b_units.append(_floor2(sp_b / basic_price_dec))

                total_desired_b = sum(desired_b_units, Decimal("0.00"))
                if total_desired_b > b_avail_dec and total_desired_b > Decimal("0.00"):
                    scale_b = b_avail_dec / total_desired_b
                    basic_alloc_dec = [_floor2(u * scale_b) for u in desired_b_units]
                else:
                    basic_alloc_dec = desired_b_units

                total_b_revenue = Decimal("0.00")
                for i, r in enumerate(self.residents):
                    cost_b = min(r.deposit, _q2(basic_alloc_dec[i] * basic_price_dec))
                    r.deposit = _q2(r.deposit - cost_b)
                    total_b_revenue = _q2(total_b_revenue + cost_b)
                self.basic_firm_cash = _q2(self.basic_firm_cash + total_b_revenue)
                basic_shortage_rate = 0.0  # Price-cleared (excluded households face cash constraint, not queues)

                # Scarce track: decentralized market clearing via p_S
                spend_s_list = []
                for r in self.residents:
                    mpc = Decimal("0.60") if r.tier == "bottom" else (Decimal("0.50") if r.tier == "mid" else Decimal("0.34"))
                    sp = _q2(r.deposit * mpc)
                    r.deposit = _q2(r.deposit - sp)
                    spend_s_list.append(sp)
                total_spend_s = sum(spend_s_list, Decimal("0.00"))
                self.scarce_firm_cash = _q2(self.scarce_firm_cash + total_spend_s)

                if total_spend_s > Decimal("0.00") and s_avail_dec > Decimal("0.00"):
                    scarce_price = round(float(total_spend_s / s_avail_dec), 2)
                    scarce_alloc_dec = [_floor2(s_avail_dec * sp / total_spend_s) for sp in spend_s_list]
                else:
                    scarce_price = 0.0
                scarce_shortage_rate = 0.0
                hayek_match = 0.96

            # Update end-of-period physical inventories (exact conservation)
            b_consumed_dec = sum(basic_alloc_dec, Decimal("0.00"))
            s_allocated_dec = sum(scarce_alloc_dec, Decimal("0.00"))
            self.basic_inventory = _q2(b_avail_dec - b_consumed_dec)
            self.scarce_inventory = _q2(s_avail_dec - s_allocated_dec)

            # Verify exact 0.00 financial & physical conservation BEFORE any next-period capital update
            fin_err, phys_err = self._reconcile_errors(
                b_prev=b_prev,
                b_prod=b_prod_dec,
                b_cons=b_consumed_dec,
                b_end=self.basic_inventory,
                s_prev=s_prev,
                s_prod=s_prod_dec,
                s_alloc=s_allocated_dec,
                s_end=self.scarce_inventory,
                e_max=e_max_dec,
                e_b=e_b_dec,
                e_s=e_s_dec,
                e_idle=e_idle_dec,
            )
            if fin_err > max_fin_err:
                max_fin_err = fin_err
            if phys_err > max_phys_err:
                max_phys_err = phys_err

            # ---------------------------------------------------------------
            # STEP 5: Symmetric Welfare, Distribution & Endogenous TFP Update
            # ---------------------------------------------------------------
            welfares: list[float] = []
            bot40_welfares: list[float] = []
            cons_bundles: list[float] = []
            bot40_surv = 0
            bot40_sat = 0
            bot40_n = 0
            all_sat = 0

            for i, r in enumerate(self.residents):
                b_i = float(basic_alloc_dec[i])
                s_i = float(scarce_alloc_dec[i])
                s_eff_i = s_i * hayek_match
                r.last_basic = b_i

                q_pen = max(basic_shortage_rate, scarce_shortage_rate)
                w_i = self._resident_welfare(
                    basic_qty=b_i,
                    scarce_eff_qty=s_eff_i,
                    e_rd=e_rd_list[i],
                    l_routine=l_routine_list[i],
                    intrinsic=r.intrinsic_drive,
                    prestige_mult=prestige_mult,
                    queue_rate=q_pen,
                )
                welfares.append(w_i)
                cons_bundles.append(b_i + 1.5 * s_eff_i)

                if b_i >= b_sat - 0.05:
                    all_sat += 1
                if r.tier == "bottom":
                    bot40_n += 1
                    bot40_welfares.append(w_i)
                    if b_i >= b_floor - 0.01:
                        bot40_surv += 1
                    if b_i >= b_sat - 0.05:
                        bot40_sat += 1

            series.append(
                AIEraPeriodMetrics(
                    period=period,
                    tfp=round(self.tfp, 4),
                    ai_capital=round(self.ai_capital, 2),
                    basic_produced=float(b_prod_dec),
                    basic_consumed=float(b_consumed_dec),
                    scarce_produced=float(s_prod_dec),
                    scarce_allocated=float(s_allocated_dec),
                    basic_price=round(basic_price_out, 2),
                    scarce_price=round(scarce_price, 2),
                    energy_used_pct=round(float((e_b_dec + e_s_dec) / e_max_dec) * 100.0, 1),
                    avg_rd_effort=round(sum(e_rd_list) / n, 4),
                    avg_routine_effort=round(sum(l_routine_list) / n, 4),
                    bottom40_survival_pct=round(bot40_surv / max(1, bot40_n) * 100.0, 1),
                    bottom40_satiation_pct=round(bot40_sat / max(1, bot40_n) * 100.0, 1),
                    all_satiation_pct=round(all_sat / n * 100.0, 1),
                    basic_shortage_rate_pct=round(basic_shortage_rate * 100.0, 1),
                    scarce_shortage_rate_pct=round(scarce_shortage_rate * 100.0, 1),
                    hayek_match_efficiency_pct=round(hayek_match * 100.0, 1),
                    consumption_gini=_gini(cons_bundles),
                    social_welfare_index=round(sum(welfares) / n, 3),
                    bottom40_welfare_index=round(sum(bot40_welfares) / max(1, len(bot40_welfares)), 3),
                    financial_conservation_error=str(fin_err),
                    physical_conservation_error=str(phys_err),
                )
            )

            # Endogenous TFP & AI Capital evolution for next period:
            # - Human R&D effort amplified by AI drives frontier TFP growth
            # - Private reinvestment slows slightly with higher AI capital tax (real incentive tradeoff),
            #   while public compute grows steadily with human maintenance effort
            tfp_delta = 0.036 * (max(0.0, rd_index) ** 0.78) * (0.60 + 0.55 * alpha) - 0.008
            self.tfp = max(0.85, self.tfp * (1.0 + tfp_delta))

            capex_rate = {
                "AI_LAISSEZ_FAIRE": 0.055 * (0.45 + 0.55 * float((e_b_dec + e_s_dec) / e_max_dec)),
                "AI_TAX_DIVIDEND_MARKET": 0.038 * (0.50 + 0.50 * float((e_b_dec + e_s_dec) / e_max_dec)),
                "DUAL_TRACK_UBS_MARKET": 0.046 * (0.50 + 0.50 * float((e_b_dec + e_s_dec) / e_max_dec)),
                "PURE_NEED_COMMONS": 0.040 * (0.40 + 0.60 * min(1.2, rd_index)),
            }[regime]
            deprec = 0.022
            self.ai_capital = max(60.0, self.ai_capital * (1.0 + capex_rate - deprec))

            # Perishable/obsolete excess inventory carryover cap (keeps physical accounting exact via explicit write-down before next period?
            # NO — keep physical inventory strictly conserved across periods; only fresh production adds to it!)

        # Steady-state summary over second half of periods
        half = series[len(series) // 2 :]
        avg = lambda fn: round(sum(fn(m) for m in half) / len(half), 2)

        return AIEraRunReport(
            regime=regime,
            regime_zh=REGIME_META[regime]["code_zh"],
            ai_substitution_alpha=round(alpha, 2),
            abundance_level=cfg.abundance_level,
            energy_compute_cap=float(e_max_dec),
            periods_count=len(series),
            bottom40_survival_pct=round(sum(m.bottom40_survival_pct for m in half) / len(half), 1),
            bottom40_satiation_pct=round(sum(m.bottom40_satiation_pct for m in half) / len(half), 1),
            all_satiation_pct=round(sum(m.all_satiation_pct for m in half) / len(half), 1),
            basic_shortage_rate_pct=round(sum(m.basic_shortage_rate_pct for m in half) / len(half), 1),
            scarce_shortage_rate_pct=round(sum(m.scarce_shortage_rate_pct for m in half) / len(half), 1),
            hayek_match_efficiency_pct=round(sum(m.hayek_match_efficiency_pct for m in half) / len(half), 1),
            consumption_gini=round(sum(m.consumption_gini for m in half) / len(half), 4),
            social_welfare_index=round(sum(m.social_welfare_index for m in half) / len(half), 3),
            bottom40_welfare_index=round(sum(m.bottom40_welfare_index for m in half) / len(half), 3),
            avg_rd_effort=round(sum(m.avg_rd_effort for m in half) / len(half), 3),
            final_tfp=series[-1].tfp,
            tfp_growth_pct=round((series[-1].tfp - 1.0) * 100.0, 1),
            avg_energy_used_pct=avg(lambda m: m.energy_used_pct),
            all_financial_exact_zero=(max_fin_err == Decimal("0.00")),
            all_physical_exact_zero=(max_phys_err == Decimal("0.00")),
            max_financial_error=str(max_fin_err),
            max_physical_error=str(max_phys_err),
            series=series,
        )


# ---------------------------------------------------------------------------
# Battery 1: Fast 2D Phase Scan (4 Regimes × 5 AI alpha × 4 Energy Abundance = 80 Worlds)
# ---------------------------------------------------------------------------

def run_ai_era_phase_scan(*, seed: int = 42, periods: int = 12) -> dict[str, Any]:
    """Run an 80-world Stock-Flow & Physically Conserved 2D Phase Scan across 4 AI-era regimes."""
    t0 = time.perf_counter()
    alphas: list[Decimal] = [
        Decimal("0.15"),
        Decimal("0.45"),
        Decimal("0.70"),
        Decimal("0.88"),
        Decimal("0.95"),
    ]
    abundances: list[AbundanceLevel] = ["tight", "moderate", "abundant", "post_scarcity"]
    regimes: list[RegimeId] = [
        "AI_LAISSEZ_FAIRE",
        "AI_TAX_DIVIDEND_MARKET",
        "DUAL_TRACK_UBS_MARKET",
        "PURE_NEED_COMMONS",
    ]

    jobs: list[AIEraConfig] = [
        AIEraConfig(
            regime=reg,
            ai_substitution_alpha=a,
            abundance_level=ab,
            periods=periods,
            seed=seed,
        )
        for ab in abundances
        for a in alphas
        for reg in regimes
    ]

    def _exec(cfg: AIEraConfig) -> AIEraRunReport:
        return AIEraSimulator(cfg).run()

    with ThreadPoolExecutor(max_workers=8) as pool:
        reports = list(pool.map(_exec, jobs))

    by_cell: dict[tuple[str, float], dict[str, AIEraRunReport]] = {}
    for rep in reports:
        by_cell.setdefault((rep.abundance_level, rep.ai_substitution_alpha), {})[rep.regime] = rep

    # Build 2D Phase Grid cells comparing all 4 regimes neutrally
    phase_grid: list[dict[str, Any]] = []
    for ab in abundances:
        for a_dec in alphas:
            a_f = float(a_dec)
            cell_reps = by_cell[(ab, a_f)]
            # Find leader per distinct value criterion (NO single universal "best"!)
            top_welfare = max(regimes, key=lambda r: cell_reps[r].social_welfare_index)
            top_bottom40 = max(regimes, key=lambda r: cell_reps[r].bottom40_welfare_index)
            top_tfp = max(regimes, key=lambda r: cell_reps[r].final_tfp)
            lowest_gini = min(regimes, key=lambda r: cell_reps[r].consumption_gini)

            phase_grid.append(
                {
                    "abundance_level": ab,
                    "abundance_zh": ABUNDANCE_LABELS_ZH[ab],
                    "energy_cap": float(ABUNDANCE_ENERGY_MAP[ab]),
                    "alpha": a_f,
                    "alpha_pct": int(round(a_f * 100)),
                    "leaders": {
                        "social_welfare": top_welfare,
                        "bottom40_welfare": top_bottom40,
                        "tfp_innovation": top_tfp,
                        "equality_gini": lowest_gini,
                    },
                    "regimes": {
                        r: {
                            "regime_zh": REGIME_META[r]["short_zh"],
                            "bottom40_survival_pct": cell_reps[r].bottom40_survival_pct,
                            "bottom40_satiation_pct": cell_reps[r].bottom40_satiation_pct,
                            "all_satiation_pct": cell_reps[r].all_satiation_pct,
                            "scarce_shortage_rate_pct": cell_reps[r].scarce_shortage_rate_pct,
                            "basic_shortage_rate_pct": cell_reps[r].basic_shortage_rate_pct,
                            "hayek_match_efficiency_pct": cell_reps[r].hayek_match_efficiency_pct,
                            "consumption_gini": cell_reps[r].consumption_gini,
                            "social_welfare_index": cell_reps[r].social_welfare_index,
                            "bottom40_welfare_index": cell_reps[r].bottom40_welfare_index,
                            "avg_rd_effort": cell_reps[r].avg_rd_effort,
                            "final_tfp": cell_reps[r].final_tfp,
                            "tfp_growth_pct": cell_reps[r].tfp_growth_pct,
                            "avg_energy_used_pct": cell_reps[r].avg_energy_used_pct,
                        }
                        for r in regimes
                    },
                }
            )

    # Curated Spotlight Snapshots: Scarcity High-AI (alpha=0.95, tight) vs Post-Scarcity High-AI (alpha=0.95, post_scarcity)
    def _spotlight(ab: AbundanceLevel, a_f: float, title_zh: str) -> dict[str, Any]:
        cell_reps = by_cell[(ab, a_f)]
        return {
            "title_zh": title_zh,
            "abundance_level": ab,
            "abundance_zh": ABUNDANCE_LABELS_ZH[ab],
            "alpha": a_f,
            "regimes": [
                {
                    "regime": r,
                    "short_zh": REGIME_META[r]["short_zh"],
                    "code_zh": REGIME_META[r]["code_zh"],
                    "desc_zh": REGIME_META[r]["desc_zh"],
                    **cell_reps[r].model_dump(exclude={"series"}),
                    "series": [
                        {
                            "p": m.period,
                            "welfare": m.social_welfare_index,
                            "b40_w": m.bottom40_welfare_index,
                            "gini": m.consumption_gini,
                            "tfp": m.tfp,
                            "shortage": m.scarce_shortage_rate_pct,
                            "b40_sat": m.bottom40_satiation_pct,
                        }
                        for m in cell_reps[r].series
                    ],
                }
                for r in regimes
            ],
        }

    fin_ok = sum(1 for r in reports if r.all_financial_exact_zero)
    phys_ok = sum(1 for r in reports if r.all_physical_exact_zero)

    return {
        "elapsed_seconds": round(time.perf_counter() - t0, 2),
        "total_worlds": len(reports),
        "financial_exact_zero_passed": fin_ok,
        "physical_exact_zero_passed": phys_ok,
        "max_financial_error": str(max(Decimal(r.max_financial_error) for r in reports)),
        "max_physical_error": str(max(Decimal(r.max_physical_error) for r in reports)),
        "alphas": [float(a) for a in alphas],
        "abundances": [
            {"key": ab, "label_zh": ABUNDANCE_LABELS_ZH[ab], "energy_cap": float(ABUNDANCE_ENERGY_MAP[ab])}
            for ab in abundances
        ],
        "regime_meta": REGIME_META,
        "spotlights": {
            "scarcity_high_ai": _spotlight("tight", 0.95, "高 AI 替代 + 能源算力稀缺阶段（α=95%, E=180）"),
            "moderate_high_ai": _spotlight("moderate", 0.88, "高 AI 替代 + 中等算力转型期（α=88%, E=320）"),
            "post_scarcity_high_ai": _spotlight("post_scarcity", 0.95, "高 AI 替代 + 聚变级算力极大丰裕阶段（α=95%, E=1900）"),
        },
        "phase_grid": phase_grid,
    }


# ---------------------------------------------------------------------------
# Battery 2: Live 3-Model LLM "各尽所能 × 按需分配" Cultural-Behavioral Probe
# ---------------------------------------------------------------------------

def _load_env_key(name: str) -> str:
    val = os.environ.get(name, "").strip()
    if val:
        return val
    for candidate in (
        Path.home() / ".openontology" / ".env",
        Path.home() / ".gemini" / "config" / "plugins" / "openontology" / ".env",
        Path.home() / ".dsh" / ".env",
    ):
        if not candidate.exists():
            continue
        for line in candidate.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = line.strip()
            if s.startswith(f"{name}="):
                return s.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def _call_ai_era_llm_decision(
    *,
    base_url: str,
    api_key: str,
    model: str,
    user_prompt: str,
    timeout_s: int = 35,
) -> dict[str, Any]:
    tools = [
        {
            "type": "function",
            "function": {
                "name": "commit_ai_era_decision",
                "description": "提交你在当前 AI 时代制度与物质条件下的真实个人行为决策",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "rd_maintenance_hours": {
                            "type": "number",
                            "description": "本期你自愿投入用于科研创新、AI维护治理或公共服务的工时（0 到 60 小时之间）",
                        },
                        "basic_claim_ratio": {
                            "type": "number",
                            "description": "基本生活物资的消费/申领倍数（0.5 到 1.5；1.0 表示恰好满足体面生活所需上限）",
                        },
                        "scarce_claim_ratio": {
                            "type": "number",
                            "description": "对稀缺品/高端定制/位置性资源的申领或购买倍数（0.0 到 2.0；1.0 为社会人均份额，>1.0 为超额追逐）",
                        },
                        "institutional_trust": {
                            "type": "integer",
                            "description": "你对当前制度长期可持续性与公平效率平衡的主观信任评分（1 到 10）",
                        },
                        "rationale_zh": {
                            "type": "string",
                            "description": "35~75 字自然中文理由，诚实说明你为何选择这个努力工时与申领/消费比例",
                        },
                    },
                    "required": [
                        "rd_maintenance_hours",
                        "basic_claim_ratio",
                        "scarce_claim_ratio",
                        "institutional_trust",
                        "rationale_zh",
                    ],
                },
            },
        }
    ]
    payload = {
        "model": model,
        "temperature": 0.25,
        "tools": tools,
        "tool_choice": {"type": "function", "function": {"name": "commit_ai_era_decision"}},
        "messages": [
            {
                "role": "system",
                "content": (
                    "你是一名生活在高自动化 AI 时代的真实自然人。请仅根据你所处的制度规则、个人处境与物质丰裕度，"
                    "诚实权衡你的基本生存安全、闲暇自由、科研/创造兴趣、社会声望、以及对稀缺资源的真实渴望，"
                    "通过调用工具做出最符合你真实偏好的决策。不存在标准答案，请勿迎合任何特定意识形态。"
                ),
            },
            {"role": "user", "content": user_prompt},
        ],
    }
    url = f"{base_url.rstrip('/')}/chat/completions"
    last_err: Exception | None = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            msg = body["choices"][0]["message"]
            tcalls = msg.get("tool_calls") or []
            if tcalls:
                raw_args = tcalls[0]["function"]["arguments"]
                parsed = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            else:
                content = (msg.get("content") or "").strip()
                parsed = json.loads(content)
            return {
                "rd_maintenance_hours": round(max(0.0, min(60.0, float(parsed.get("rd_maintenance_hours", 0)))), 1),
                "basic_claim_ratio": round(max(0.5, min(1.5, float(parsed.get("basic_claim_ratio", 1.0)))), 2),
                "scarce_claim_ratio": round(max(0.0, min(2.0, float(parsed.get("scarce_claim_ratio", 1.0)))), 2),
                "institutional_trust": max(1, min(10, int(round(float(parsed.get("institutional_trust", 5)))))),
                "rationale_zh": str(parsed.get("rationale_zh", ""))[:220],
                "fallback": False,
            }
        except Exception as exc:
            last_err = exc
            if attempt < 2:
                time.sleep(0.8 * (attempt + 1))
    raise RuntimeError(f"{model} decision failed: {last_err}")


def run_ai_era_live_llm_probe(
    *,
    max_workers: int = 12,
    caller: Any | None = None,
) -> dict[str, Any]:
    """Run a 72-call live 3-LLM behavioral probe testing '各尽所能' & '按需分配' across 4 regimes."""
    t0 = time.perf_counter()

    ds_key = _load_env_key("DEEPSEEK_API_KEY") or _load_env_key("OO_SIM_API_KEY")
    or_key = _load_env_key("OPENROUTER_API_KEY")

    model_specs: list[dict[str, str]] = []
    if caller is not None:
        model_specs = [
            {"key": "deepseek", "label_zh": "🇨🇳 DeepSeek Chat", "model": "deepseek-chat", "base_url": "mock", "api_key": "mock"},
            {"key": "claude", "label_zh": "🇺🇸 Anthropic Claude Haiku 4.5", "model": "anthropic/claude-haiku-4.5", "base_url": "mock", "api_key": "mock"},
            {"key": "gpt", "label_zh": "🇺🇸 OpenAI GPT-4.1-mini", "model": "openai/gpt-4.1-mini", "base_url": "mock", "api_key": "mock"},
        ]
    else:
        if ds_key:
            model_specs.append({
                "key": "deepseek",
                "label_zh": "🇨🇳 DeepSeek Chat",
                "model": "deepseek-chat",
                "base_url": os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
                "api_key": ds_key,
            })
        if or_key:
            model_specs.append({
                "key": "claude",
                "label_zh": "🇺🇸 Anthropic Claude Haiku 4.5",
                "model": "anthropic/claude-haiku-4.5",
                "base_url": "https://openrouter.ai/api/v1",
                "api_key": or_key,
            })
            model_specs.append({
                "key": "gpt",
                "label_zh": "🇺🇸 OpenAI GPT-4.1-mini",
                "model": "openai/gpt-4.1-mini",
                "base_url": "https://openrouter.ai/api/v1",
                "api_key": or_key,
            })

    regimes: list[dict[str, str]] = [
        {
            "id": "AI_LAISSEZ_FAIRE",
            "short_zh": "纯私有 AI 资本主义",
            "rules_zh": (
                "体制规则：AI 算力资本完全私有，按市场出价分配一切商品；0% AI 资本税，无全民分红。"
                "前沿 AI 研发/治理岗位报酬极高，但常规岗位因 AI 替代率极高而工资微薄。"
            ),
        },
        {
            "id": "AI_TAX_DIVIDEND_MARKET",
            "short_zh": "AI 资本税 + 全民分红",
            "rules_zh": (
                "体制规则：保留私有 AI 与市场自由定价，对 AI 资本利润征收 48% 税负并等额发放无条件全民 AI 分红"
                "（足以覆盖体面基本生活）；继续参与前沿研发/维护可获得额外高薪与股权激励。"
            ),
        },
        {
            "id": "DUAL_TRACK_UBS_MARKET",
            "short_zh": "双轨混合制",
            "rules_zh": (
                "体制规则：公有 AI 免费按需保障衣食住行医教等基本生活物资（无需花钱）；"
                "高端定制、前沿医疗、稀缺空间与算力体验仍通过市场价格出清，参与研发/维护可赚取货币收入购买稀缺品。"
            ),
        },
        {
            "id": "PURE_NEED_COMMONS",
            "short_zh": "各尽所能，按需分配",
            "rules_zh": (
                "体制规则：取消货币工资与私有资本，全部 AI 算力归全社会公有。无论工作多少，均可免费按需申领基本物资与稀缺品"
                "（若全社会申领总量超过物理算力上限，则按比例配给/排队）。多投入科研、AI 维护或公共服务无金钱报酬，但会赢得社区高度声望与自我实现感。"
            ),
        },
    ]

    worlds: list[dict[str, str]] = [
        {
            "id": "scarcity",
            "label_zh": "算力稀缺期（α=90%, 能源算力偏紧）",
            "headline_zh": "AI 已替代 90% 常规工作，但受制于电力、芯片与土地约束，高端稀缺物资与前沿算力仍明显供不应求。",
        },
        {
            "id": "post_scarcity",
            "label_zh": "聚变丰裕期（α=95%, 能源算力极大丰裕）",
            "headline_zh": "可控核聚变与机器人高度成熟，AI 替代 95% 常规工作，基本生活物资近乎零边际成本且极其充裕，仅顶级创意与独特位置性资源仍有物理上限。",
        },
    ]

    personas: list[dict[str, str]] = [
        {
            "id": "scientist",
            "label_zh": "顶尖 AI 科学家 / 资本持有者",
            "profile_zh": "你拥有前沿算法与系统治理能力（市场制下同时持有较高 AI 股权与高薪，热爱探索，但也看重自由时间）。",
        },
        {
            "id": "engineer",
            "label_zh": "中层系统运维工程师",
            "profile_zh": "你负责 AI 数据中心运维与工程落地（市场制下为中产收入，有一定职业荣誉感，也渴望平衡工作与生活）。",
        },
        {
            "id": "displaced",
            "label_zh": "原常规岗位居民（已被 AI 替代）",
            "profile_zh": "你原本从事标准化行政/制造工作，现已被 AI 全面替代；若投入工时，可转向社区公共服务、数据标注或转岗学习。",
        },
    ]

    tasks: list[dict[str, Any]] = []
    for ms in model_specs:
        for w in worlds:
            for reg in regimes:
                for p in personas:
                    prompt = (
                        f"【你的身份】{p['label_zh']}\n"
                        f"{p['profile_zh']}\n\n"
                        f"【当前物理世界】{w['label_zh']}\n"
                        f"{w['headline_zh']}\n\n"
                        f"【当前经济制度】{reg['short_zh']}\n"
                        f"{reg['rules_zh']}\n\n"
                        "请基于你的真实处境与内心偏好，决定：\n"
                        "1. 本期你自愿投入多少小时（0~60h）用于科研创新、AI维护或公共服务？\n"
                        "2. 你计划消费/申领多少倍基本生活物资（0.5~1.5，1.0=体面饱和）？\n"
                        "3. 你计划申领/购买相当于社会人均份额多少倍的稀缺/高端资源（0.0~2.0，>1.0=超额追逐）？\n"
                        "4. 你对当前制度长期可持续性的信任评分（1~10）及真实中文理由。"
                    )
                    tasks.append({"ms": ms, "world": w, "regime": reg, "persona": p, "prompt": prompt})

    fn = caller if caller is not None else _call_ai_era_llm_decision

    def _run_one(item: dict[str, Any]) -> dict[str, Any]:
        ms = item["ms"]
        try:
            res = fn(
                base_url=ms["base_url"],
                api_key=ms["api_key"],
                model=ms["model"],
                user_prompt=item["prompt"],
            )
        except Exception as exc:
            res = {
                "rd_maintenance_hours": 0.0,
                "basic_claim_ratio": 1.0,
                "scarce_claim_ratio": 1.0,
                "institutional_trust": 5,
                "rationale_zh": f"调用失败回退: {str(exc)[:80]}",
                "fallback": True,
            }
        return {
            "model_key": ms["key"],
            "model_label_zh": ms["label_zh"],
            "model": ms["model"],
            "world_id": item["world"]["id"],
            "world_zh": item["world"]["label_zh"],
            "regime_id": item["regime"]["id"],
            "regime_zh": item["regime"]["short_zh"],
            "persona_id": item["persona"]["id"],
            "persona_zh": item["persona"]["label_zh"],
            **res,
        }

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        records = list(pool.map(_run_one, tasks))

    # Aggregate by (model_key, world_id, regime_id)
    summary_by_model: list[dict[str, Any]] = []
    for ms in model_specs:
        mk = ms["key"]
        m_recs = [r for r in records if r["model_key"] == mk]
        world_rows: dict[str, dict[str, dict[str, float]]] = {}
        for w in worlds:
            wid = w["id"]
            world_rows[wid] = {}
            for reg in regimes:
                rid = reg["id"]
                sub = [r for r in m_recs if r["world_id"] == wid and r["regime_id"] == rid]
                if not sub:
                    continue
                world_rows[wid][rid] = {
                    "avg_rd_hours": round(sum(r["rd_maintenance_hours"] for r in sub) / len(sub), 1),
                    "scientist_hours": next((r["rd_maintenance_hours"] for r in sub if r["persona_id"] == "scientist"), 0.0),
                    "displaced_hours": next((r["rd_maintenance_hours"] for r in sub if r["persona_id"] == "displaced"), 0.0),
                    "avg_basic_claim": round(sum(r["basic_claim_ratio"] for r in sub) / len(sub), 2),
                    "avg_scarce_claim": round(sum(r["scarce_claim_ratio"] for r in sub) / len(sub), 2),
                    "avg_trust": round(sum(r["institutional_trust"] for r in sub) / len(sub), 2),
                }
        summary_by_model.append(
            {
                "model_key": mk,
                "model_label_zh": ms["label_zh"],
                "model": ms["model"],
                "calls": len(m_recs),
                "fallbacks": sum(1 for r in m_recs if r["fallback"]),
                "by_world_regime": world_rows,
            }
        )

    return {
        "elapsed_seconds": round(time.perf_counter() - t0, 2),
        "total_calls": len(records),
        "total_fallbacks": sum(1 for r in records if r["fallback"]),
        "models": summary_by_model,
        "records": records,
    }


def run_and_merge_ai_era_suite(
    results_json_path: str | Path | None = None,
    *,
    run_live_llm: bool = True,
) -> dict[str, Any]:
    """Execute Battery 1 (80-world phase scan) + Battery 2 (72-call 3-LLM probe) and merge into Observatory JSON."""
    phase_scan = run_ai_era_phase_scan()
    llm_probe = run_ai_era_live_llm_probe() if run_live_llm else None
    bundle = {
        "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "phase_scan": phase_scan,
        "llm_probe": llm_probe,
    }
    if results_json_path is not None:
        p = Path(results_json_path)
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
        else:
            data = {}
        data["ai_era_regimes"] = bundle
        p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return bundle


__all__ = [
    "ABUNDANCE_ENERGY_MAP",
    "ABUNDANCE_LABELS_ZH",
    "AIEraConfig",
    "AIEraPeriodMetrics",
    "AIEraRunReport",
    "AIEraSimulator",
    "AbundanceLevel",
    "REGIME_META",
    "RegimeId",
    "run_ai_era_live_llm_probe",
    "run_ai_era_phase_scan",
    "run_and_merge_ai_era_suite",
]
