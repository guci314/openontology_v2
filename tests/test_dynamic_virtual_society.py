"""Offline Deterministic Verification of the Dynamic Multi-Period MVCS Virtual Society.

Proves without external network tokens:
1. 4-period dynamic closed-loop society with a Period-2 20% transit-damage shock:
   - Counter-cyclical VAT tax cut (13% -> 9%) & fiscal stimulus (125% payout) react to shock
   - Pro-rata escrow refund + attested ``PhysicalLossCertificate`` preserve L0 conservation
   - All 4 periods AND cumulative t=0->t=4 maintain exact ``0.00`` L0 cash/physical drift &
     ``0.00`` cross-node sub-ledger parity
2. ``LLMSocietyPolicy`` contract: parses fenced JSON decisions, enforces strict Black-Box
   Epistemic Isolation (each sector sees ONLY its own balance sheet & public market signals),
   and gracefully falls back on malformed LLM replies.
"""

from __future__ import annotations

import json
from decimal import Decimal

from openontology_stdlib.society_sim import (
    InstitutionalRegimeSpec,
    LLMSocietyPolicy,
    MVCSVirtualSociety,
    RuleBasedMacroPolicy,
    SocietyShockSpec,
)


def test_four_period_dynamic_society_adapts_to_transit_damage_shock_with_zero_l0_drift() -> None:
    """4-period dynamic simulation: Baseline -> P2 Transit-Damage Shock -> P3 Adaptation -> P4 Recovery."""
    shocks = {
        2: SocietyShockSpec(
            shock_id="STORM_TRANSIT_LOSS",
            headline="极端暴雨导致干线物流在途货损 4 单位 RAW_ORE，运费临时上浮至 340 元",
            transit_damaged_qty=4,
            freight_fee_override=Decimal("340.00"),
        ),
    }
    sim = MVCSVirtualSociety()
    report = sim.run(periods=4, policy=RuleBasedMacroPolicy(), period_shocks=shocks)

    assert report.overall_verdict == "CORROBORATED", report.cumulative_physics.violations
    assert report.cumulative_physics.ok is True
    assert report.cumulative_conservation_loss == Decimal("0")
    assert report.periods_run == 4
    assert len(report.period_snapshots) == 4

    # Verify total money supply conserved identically across all 4 periods!
    m0 = sum(sim.opening_cash.values(), Decimal("0.00"))
    for snap in report.period_snapshots:
        assert snap.l0_physics_ok is True
        assert snap.l0_conservation_loss == Decimal("0")
        assert snap.sub_ledger_parity_ok is True
        assert sum(snap.sector_cash_balances.values(), Decimal("0.00")) == m0

    p1, p2, p3, p4 = report.period_snapshots
    # Period 1: baseline 13% VAT, zero transit loss
    assert p1.vat_rate == Decimal("0.13")
    assert p1.transit_damaged_qty == 0
    assert p1.retail_sold_qty >= 8

    # Period 2: shock triggers 4 units attested transit loss, counter-cyclical VAT cut (9%) & stimulus!
    assert p2.shock_id == "STORM_TRANSIT_LOSS"
    assert p2.transit_damaged_qty == 4
    assert p2.vat_rate == Decimal("0.09")
    assert p2.transfer_payout_ratio > Decimal("1.00")
    assert p2.fiscal_transfer > p2.vat_collected

    # Period 3 & 4: economy recovers smoothly, cumulative utility & real output grow every period!
    assert p3.household_utility_cumulative > p2.household_utility_cumulative > p1.household_utility_cumulative
    assert p4.household_utility_cumulative > p3.household_utility_cumulative
    assert report.total_real_units_consumed >= 30
    assert report.total_gdp_nominal > Decimal("10000.00")


def test_llm_society_policy_json_parsing_fallback_and_epistemic_isolation() -> None:
    """Verify LLMSocietyPolicy parses real LLM JSON, falls back safely on malformed text, and isolates peer state."""
    calls: list[tuple[str, str]] = []

    def _mock_llm(sys_prompt: str, usr_prompt: str) -> str:
        calls.append((sys_prompt, usr_prompt))
        if "公共财政" in sys_prompt:
            return '```json\n{"vat_rate": 0.09, "transfer_payout_ratio": 1.15, "rationale": "温和减税促消费"}\n```'
        if "上游原料开采" in sys_prompt:
            return '{"extraction_batches": 11, "raw_unit_price": 82.5, "hourly_wage": 155, "rationale": "略增开采供给"}'
        if "下游消费品制造" in sys_prompt:
            # Malformed reply on period 1 -> must gracefully fall back without crashing!
            if '"period": 1' in usr_prompt:
                return "not valid json at all"
            return '{"raw_order_qty": 20, "mfg_batches": 10, "retail_unit_price": 328.0, "hourly_wage": 112.0, "rationale": "减税后让利稳销量"}'
        return '{"desired_buy_qty": 10, "rationale": "价格合理按需消费"}'

    policy = LLMSocietyPolicy(_mock_llm, policy_label="mock-deepseek-flash")
    report = MVCSVirtualSociety().run(periods=2, policy=policy)

    assert report.overall_verdict == "CORROBORATED"
    assert report.cumulative_physics.ok is True
    assert report.cumulative_conservation_loss == Decimal("0")
    assert policy.call_count == 8  # 4 sectors * 2 periods

    # Period 1 & 2 reflect LLM JSON choices (VAT 9%, raw price 82.50, P2 retail price 328.00)
    assert report.period_snapshots[0].vat_rate == Decimal("0.09")
    assert report.period_snapshots[0].raw_unit_price == Decimal("82.50")
    assert report.period_snapshots[1].retail_unit_price == Decimal("328.00")

    # Strict Black-Box Epistemic Isolation check: household prompt MUST NOT expose manufacturer cash or raw stock!
    hh_obs = json.loads(policy.last_prompts["household_sector"])
    assert "my_cash" in hh_obs
    assert "my_raw_stock" not in hh_obs
    assert "manufacturer_cash" not in hh_obs
    assert "public_treasury_cash" not in hh_obs


def test_ab_institutional_regime_capital_return_prevents_household_cash_drain() -> None:
    """Compare Regime A (No CIT / No Dividends) vs Regime B (20% CIT + 60% Dividends) under identical profit margins."""

    class _StickyHighMarginPolicy(RuleBasedMacroPolicy):
        """Reproduces profit-hoarding high-margin corporate pricing observed in live LLM runs."""

        policy_label = "sticky_high_margin_ab"

        def decide_raw_producer(self, obs):
            dec = super().decide_raw_producer(obs)
            return dec.model_copy(update={"raw_unit_price": Decimal("98.00"), "hourly_wage": Decimal("125.00")})

        def decide_manufacturer(self, obs):
            dec = super().decide_manufacturer(obs)
            return dec.model_copy(update={"retail_unit_price": Decimal("420.00"), "hourly_wage": Decimal("100.00")})

        def decide_household(self, obs):
            cash = Decimal(str(obs.get("my_cash", "7500")))
            price = Decimal(str(obs.get("retail_unit_price", "420.00")))
            avail = int(obs.get("available_supply", 10))
            affordable = int((cash - Decimal("3000.00")) // price) if cash > Decimal("3000.00") else 0
            qty = max(1, min(10, avail, max(1, affordable))) if avail > 0 else 0
            return super().decide_household(obs).model_copy(update={"desired_buy_qty": qty})

    sim = MVCSVirtualSociety()
    rep_no_return = sim.run(
        periods=5,
        policy=_StickyHighMarginPolicy(),
        regime=InstitutionalRegimeSpec(regime_id="no_capital_return", enable_capital_return=False),
    )
    rep_with_return = sim.run(
        periods=5,
        policy=_StickyHighMarginPolicy(),
        regime=InstitutionalRegimeSpec(
            regime_id="cit_20_dividend_60_private",
            enable_capital_return=True,
            cit_rate=Decimal("0.20"),
            dividend_payout_ratio=Decimal("0.60"),
            state_ownership_bps=0,
        ),
    )

    assert rep_no_return.overall_verdict == "CORROBORATED"
    assert rep_with_return.overall_verdict == "CORROBORATED"
    assert rep_no_return.cumulative_conservation_loss == Decimal("0")
    assert rep_with_return.cumulative_conservation_loss == Decimal("0")

    # Regime B collects real CIT & pays real equity dividends back to households!
    assert rep_no_return.total_cit_collected == Decimal("0.00")
    assert rep_no_return.total_dividends_paid == Decimal("0.00")
    assert rep_with_return.total_cit_collected > Decimal("0.00")
    assert rep_with_return.total_dividends_paid > Decimal("0.00")

    # Capital return materially sustains household purchasing power, real consumption & utility!
    hh_cash_a = rep_no_return.final_sector_cash_balances["household_sector"]
    hh_cash_b = rep_with_return.final_sector_cash_balances["household_sector"]
    assert hh_cash_b > hh_cash_a + Decimal("1500.00")
    assert rep_with_return.total_real_units_consumed > rep_no_return.total_real_units_consumed
    assert rep_with_return.final_household_utility > rep_no_return.final_household_utility

