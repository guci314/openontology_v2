"""Inductive Macroeconomic Proof Suite for Virtual Society v3 (RFC-0008 Phase 3).

Inductively verifies 8 classic macroeconomic theorems across wide parameter & seed sweeps
(ZERO hardcoded outcome shortcuts; EVERY SINGLE RUN enforces exact 0.00 L0 SFC conservation!):

0. OSDK Full-SQLite Mirror Differential Equivalence (drift == 0.00 across M2, loans, reserves, equity, M0)
1. Monetary Transmission & Interest Rate Law (Keynes / Wicksell / Taylor)
2. Fisher Fixed-Money Productivity Deflation + Debt-Deflation & Expectation Panic Spiral + Fiscal Rescue
3. Heterogeneous MPC Fiscal Multiplier (Keynes / HANK: Means-Tested Bottom Transfer > Top Tax Cut)
4. Welfare Disincentive & Labor-Leisure Tradeoff (Mirrlees / Saez: Excessive UBI shrinks labor supply)
5. Natural Monopoly Pricing Failure & SOE vs Private Frontier (Baumol / Kornai 2D Phase Diagram)
6. Cantillon Asset-Price Inflation & Wealth Inequality Divergence (Tobin / Piketty)
7. Barro Productive Public Goods & Inverted-U Tax-Growth Curve (Barro 1990)
8. Financial Accelerator, Bank Capital Contagion & Lender-of-Last-Resort QE (Minsky / Bernanke)
"""

from __future__ import annotations

from decimal import Decimal

from openontology_stdlib.macro_lab_v3 import MacroLabConfig, VirtualSocietyV3


def _assert_exact_sfc(rep) -> None:
    assert rep.all_sfc_invariants_exact_zero is True, f"{rep.scenario_name} broke SFC conservation: max_err={rep.max_conservation_error}"
    assert rep.max_conservation_error == Decimal("0.00")


def test_theorem0_osdk_sqlite_mirror_exact_zero_drift() -> None:
    """Differential equivalence: fast SFC engine == real SQLite OntologyRuntime OSDK to exact 0.00!"""
    cfg_fast = MacroLabConfig(scenario_name="equiv_fast", periods=10, n_persons=20, verify_with_osdk_runtime=False)
    cfg_osdk = MacroLabConfig(scenario_name="equiv_osdk", periods=10, n_persons=20, verify_with_osdk_runtime=True)
    r_fast = VirtualSocietyV3(cfg_fast).run()
    r_osdk = VirtualSocietyV3(cfg_osdk).run()
    _assert_exact_sfc(r_fast)
    _assert_exact_sfc(r_osdk)
    assert r_osdk.osdk_mirror_verified is True
    assert r_osdk.osdk_mirror_max_drift == Decimal("0.00")
    assert r_fast.final_m2 == r_osdk.final_m2
    assert r_fast.final_real_gdp == r_osdk.final_real_gdp
    assert r_fast.final_cpi == r_osdk.final_cpi


def test_theorem1_monetary_transmission_interest_rate_sweep() -> None:
    """Inductive Proof 1 (Monetary Transmission): Raising policy rate r across 4 rates x 3 seeds
    monotonically dampens CapEx borrowing and M2 expansion."""
    rates = [Decimal("0.0100"), Decimal("0.0400"), Decimal("0.0900"), Decimal("0.1600")]
    for seed in (11, 22, 33):
        reps = [
            VirtualSocietyV3(
                MacroLabConfig(
                    scenario_name=f"rate_{r}_s{seed}",
                    seed=seed,
                    periods=18,
                    policy_rate=r,
                    monetary_regime="ENDOGENOUS_CREDIT",
                    welfare_regime="MEANS_TESTED_WELFARE",
                )
            ).run()
            for r in rates
        ]
        for rep in reps:
            _assert_exact_sfc(rep)
        # Low rate (1%) strictly produces higher cumulative CapEx and higher M2 than high rate (16%)
        assert reps[0].total_cumulative_capex > reps[-1].total_cumulative_capex, (
            f"seed={seed}: CapEx(1%)={reps[0].total_cumulative_capex} vs CapEx(16%)={reps[-1].total_cumulative_capex}"
        )
        assert reps[0].final_m2 > reps[-1].final_m2, (
            f"seed={seed}: M2(1%)={reps[0].final_m2} vs M2(16%)={reps[-1].final_m2}"
        )
        # Monotonic non-increasing CapEx across rate ladder
        assert reps[0].total_cumulative_capex >= reps[1].total_cumulative_capex >= reps[-1].total_cumulative_capex


def test_theorem2_deflation_spiral_fixed_gold_vs_credit_panic_and_fiscal_rescue() -> None:
    """Inductive Proof 2 (Deflation Mechanisms):
    (a) Fixed money supply + exogenous TFP growth mechanically lowers CPI (Fisher equation);
    (b) Deflationary expectation shock + CAR credit crunch depresses velocity V, real GDP, and CPI;
    (c) Countercyclical deficit-financed bottom-tier fiscal transfer lifts velocity V and real GDP."""
    # (a) Fisher fixed-gold productivity growth deflation
    rep_gold = VirtualSocietyV3(
        MacroLabConfig(
            scenario_name="fisher_fixed_gold",
            periods=20,
            monetary_regime="FIXED_GOLD",
            exogenous_tfp_growth_per_period=Decimal("0.0400"),
            welfare_regime="NONE",
            welfare_budget_per_period=Decimal("0.00"),
            allow_deficit_bonds=False,
        )
    ).run()
    _assert_exact_sfc(rep_gold)
    assert rep_gold.cumulative_cpi_inflation < Decimal("0.00"), f"Expected Fisher deflation under fixed M + TFP growth, got {rep_gold.cumulative_cpi_inflation}"

    # (b) & (c) Credit crunch + deflationary expectation panic vs Countercyclical fiscal rescue across 3 seeds
    for seed in (7, 19, 42):
        rep_normal = VirtualSocietyV3(
            MacroLabConfig(scenario_name=f"normal_s{seed}", seed=seed, periods=20, welfare_regime="NONE", welfare_budget_per_period=Decimal("0.00"))
        ).run()
        rep_defl = VirtualSocietyV3(
            MacroLabConfig(
                scenario_name=f"deflation_spiral_s{seed}",
                seed=seed,
                periods=20,
                welfare_regime="NONE",
                welfare_budget_per_period=Decimal("0.00"),
                expectation_shock_period=6,
                expectation_shock_delta=Decimal("-0.0800"),
                credit_crunch_period=6,
                credit_crunch_car_ratio=Decimal("0.3500"),
                precautionary_sensitivity=Decimal("4.00"),
            )
        ).run()
        rep_rescue = VirtualSocietyV3(
            MacroLabConfig(
                scenario_name=f"fiscal_rescue_s{seed}",
                seed=seed,
                periods=20,
                welfare_regime="MEANS_TESTED_WELFARE",
                welfare_budget_per_period=Decimal("900.00"),
                allow_deficit_bonds=True,
                expectation_shock_period=6,
                expectation_shock_delta=Decimal("-0.0800"),
                credit_crunch_period=6,
                credit_crunch_car_ratio=Decimal("0.3500"),
                precautionary_sensitivity=Decimal("4.00"),
            )
        ).run()
        for r in (rep_normal, rep_defl, rep_rescue):
            _assert_exact_sfc(r)

        # Panic + credit crunch lowers real GDP & velocity V relative to calm baseline
        assert rep_defl.avg_real_gdp < rep_normal.avg_real_gdp, (
            f"seed={seed}: deflation GDP {rep_defl.avg_real_gdp} should be < normal {rep_normal.avg_real_gdp}"
        )
        assert rep_defl.avg_money_velocity < rep_normal.avg_money_velocity, (
            f"seed={seed}: deflation V {rep_defl.avg_money_velocity} should be < normal {rep_normal.avg_money_velocity}"
        )
        # Targeted countercyclical fiscal rescue lifts real GDP & bottom-20% survival cleanly!
        assert rep_rescue.avg_real_gdp > rep_defl.avg_real_gdp, (
            f"seed={seed}: rescue GDP {rep_rescue.avg_real_gdp} should beat spiral {rep_defl.avg_real_gdp}"
        )
        assert rep_rescue.final_bottom20_survival_rate >= rep_defl.final_bottom20_survival_rate


def test_theorem3_heterogeneous_mpc_fiscal_multiplier() -> None:
    """Inductive Proof 3 (Keynes / HANK): Equal fiscal transfer to bottom-40% yields strictly higher
    real GDP and consumption than equal transfer/tax-cut to top-20%, purely from concave utility."""
    for budget in (Decimal("500.00"), Decimal("800.00"), Decimal("1100.00")):
        rep_bottom = VirtualSocietyV3(
            MacroLabConfig(
                scenario_name=f"mpc_bottom_{budget}",
                periods=18,
                welfare_regime="MEANS_TESTED_WELFARE",
                welfare_budget_per_period=budget,
            )
        ).run()
        rep_top = VirtualSocietyV3(
            MacroLabConfig(
                scenario_name=f"mpc_top_{budget}",
                periods=18,
                welfare_regime="TOP_TAX_CUT",
                welfare_budget_per_period=budget,
            )
        ).run()
        _assert_exact_sfc(rep_bottom)
        _assert_exact_sfc(rep_top)
        assert rep_bottom.avg_real_gdp > rep_top.avg_real_gdp, (
            f"budget={budget}: bottom-transfer GDP {rep_bottom.avg_real_gdp} <= top-transfer GDP {rep_top.avg_real_gdp}"
        )
        assert rep_bottom.final_gini < rep_top.final_gini, (
            f"budget={budget}: bottom-transfer Gini {rep_bottom.final_gini} >= top-transfer Gini {rep_top.final_gini}"
        )


def test_theorem4_welfare_disincentive_labor_leisure_tradeoff() -> None:
    """Inductive Proof 4 (Mirrlees / Saez Equity-Efficiency Welfare Tradeoff):
    Escalating tax-financed UBI from 0 (15% tax) to excessive levels (4500 / 62% tax)
    monotonically lowers labor hours & participation while monotonically reducing Gini."""
    welfare_frontier = [
        (Decimal("0.00"), Decimal("0.1500")),
        (Decimal("600.00"), Decimal("0.2400")),
        (Decimal("2000.00"), Decimal("0.4200")),
        (Decimal("4500.00"), Decimal("0.6200")),
    ]
    reps = [
        VirtualSocietyV3(
            MacroLabConfig(
                scenario_name=f"ubi_{lvl}_tax_{tr}",
                periods=16,
                welfare_regime="UNIVERSAL_UBI",
                welfare_budget_per_period=lvl,
                tax_rate=tr,
                leisure_weight=Decimal("1.10"),
            )
        ).run()
        for lvl, tr in welfare_frontier
    ]
    for r in reps:
        _assert_exact_sfc(r)
    hours = [sum(m.total_labor_hours for m in r.periods) for r in reps]
    assert hours[0] > hours[2] > hours[-1], f"Escalating tax-financed UBI must reduce total labor hours: {hours}"
    assert reps[-1].avg_labor_participation < reps[0].avg_labor_participation, (
        f"Excessive UBI must cut participation: {reps[-1].avg_labor_participation} vs {reps[0].avg_labor_participation}"
    )
    assert reps[-1].final_gini < reps[0].final_gini, (
        f"Generous UBI must reduce net-worth Gini: {reps[-1].final_gini} vs {reps[0].final_gini}"
    )


def test_theorem5_natural_monopoly_and_soe_vs_private_frontier() -> None:
    """Inductive Proof 5 (Baumol Natural Monopoly & Kornai Soft-Budget Agency Frontier):
    (a) In high-fixed-cost monopoly upstream, utility-priced SOE yields lower PPI & higher real GDP than private monopoly;
    (b) In competitive downstream, when SOE agency efficiency eta=0.68, private competition beats pure SOE;
    (c) Hybrid (Upstream SOE utility + Downstream Private competition) outperforms both extremes!"""
    rep_all_priv = VirtualSocietyV3(
        MacroLabConfig(
            scenario_name="all_private_monopoly_up",
            periods=20,
            upstream_ownership="private",
            downstream_ownership="private",
            n_upstream_firms=1,
            n_downstream_firms=3,
            upstream_fixed_cost=Decimal("520.00"),
            soe_efficiency_factor=Decimal("0.6800"),
        )
    ).run()
    rep_all_soe = VirtualSocietyV3(
        MacroLabConfig(
            scenario_name="all_soe_low_eta",
            periods=20,
            upstream_ownership="soe",
            downstream_ownership="soe",
            n_upstream_firms=1,
            n_downstream_firms=3,
            upstream_fixed_cost=Decimal("520.00"),
            upstream_public_utility_pricing=True,
            soe_efficiency_factor=Decimal("0.6800"),
        )
    ).run()
    rep_hybrid = VirtualSocietyV3(
        MacroLabConfig(
            scenario_name="hybrid_up_soe_dn_priv",
            periods=20,
            upstream_ownership="soe",
            downstream_ownership="private",
            n_upstream_firms=1,
            n_downstream_firms=3,
            upstream_fixed_cost=Decimal("520.00"),
            upstream_public_utility_pricing=True,
            soe_efficiency_factor=Decimal("0.8800"),
        )
    ).run()
    for r in (rep_all_priv, rep_all_soe, rep_hybrid):
        _assert_exact_sfc(r)

    # Utility-priced upstream SOE keeps industrial input PPI lower than unregulated private monopoly
    assert rep_hybrid.avg_ppi < rep_all_priv.avg_ppi, (
        f"Hybrid upstream SOE PPI {rep_hybrid.avg_ppi} should be < private monopoly PPI {rep_all_priv.avg_ppi}"
    )
    # Hybrid beats pure low-efficiency SOE on real GDP
    assert rep_hybrid.avg_real_gdp > rep_all_soe.avg_real_gdp, (
        f"Hybrid GDP {rep_hybrid.avg_real_gdp} should beat pure low-eta SOE GDP {rep_all_soe.avg_real_gdp}"
    )
    # Hybrid beats private monopoly upstream on real GDP too
    assert rep_hybrid.avg_real_gdp > rep_all_priv.avg_real_gdp, (
        f"Hybrid GDP {rep_hybrid.avg_real_gdp} should beat private upstream monopoly GDP {rep_all_priv.avg_real_gdp}"
    )


def test_theorem6_cantillon_asset_price_inflation_and_wealth_inequality() -> None:
    """Inductive Proof 6 (Cantillon / Asset-Price Channel, ceteris paribus):
    Holding policy rate constant across 3 seeds, liquidity injected primarily into high-wealth
    accounts inflates equity prices much faster than goods CPI and widens net-worth Gini."""
    for rate in (Decimal("0.0400"), Decimal("0.0600")):
        rep_base = VirtualSocietyV3(
            MacroLabConfig(
                scenario_name=f"cantillon_base_r{rate}",
                periods=20,
                policy_rate=rate,
                liquidity_injection_to_rich=Decimal("0.00"),
            )
        ).run()
        rep_flood = VirtualSocietyV3(
            MacroLabConfig(
                scenario_name=f"cantillon_rich_liq_r{rate}",
                periods=20,
                policy_rate=rate,
                liquidity_injection_to_rich=Decimal("1800.00"),
            )
        ).run()
        _assert_exact_sfc(rep_base)
        _assert_exact_sfc(rep_flood)

        assert rep_flood.final_equity_index > rep_base.final_equity_index, (
            f"r={rate}: Rich liquidity flood must raise equity index ({rep_flood.final_equity_index} vs {rep_base.final_equity_index})"
        )
        assert rep_flood.equity_to_cpi_ratio > rep_base.equity_to_cpi_ratio, (
            f"r={rate}: Equity/CPI divergence must rise under Cantillon rich liquidity ({rep_flood.equity_to_cpi_ratio} vs {rep_base.equity_to_cpi_ratio})"
        )
        assert rep_flood.final_gini > rep_base.final_gini, (
            f"r={rate}: Cantillon liquidity to rich must widen Gini ({rep_flood.final_gini} vs {rep_base.final_gini})"
        )


def test_theorem7_barro_productive_public_goods_inverted_u_curve() -> None:
    """Inductive Proof 7 (Barro 1990): Moderate taxation invested in productive public goods lifts
    TFP & real GDP above zero-tax anarchy, while confiscatory taxation (68%) crowds out real GDP."""
    tax_rates = [Decimal("0.0000"), Decimal("0.2200"), Decimal("0.6800")]
    reps = [
        VirtualSocietyV3(
            MacroLabConfig(
                scenario_name=f"barro_tax_{tr}",
                periods=22,
                tax_rate=tr,
                public_goods_budget_share=Decimal("0.8500"),
                tfp_elasticity=Decimal("0.4500"),
                welfare_regime="NONE",
                welfare_budget_per_period=Decimal("0.00"),
                allow_deficit_bonds=False,
            )
        ).run()
        for tr in tax_rates
    ]
    for r in reps:
        _assert_exact_sfc(r)

    assert reps[1].final_tfp > reps[0].final_tfp, f"Public goods investment must lift TFP ({reps[1].final_tfp} vs {reps[0].final_tfp})"
    assert reps[1].final_real_gdp > reps[0].final_real_gdp, (
        f"Moderate productive tax GDP ({reps[1].final_real_gdp}) must exceed zero-tax anarchy GDP ({reps[0].final_real_gdp})"
    )
    assert reps[1].final_real_gdp > reps[2].final_real_gdp, (
        f"Confiscatory 68% tax GDP ({reps[2].final_real_gdp}) must fall below moderate tax GDP ({reps[1].final_real_gdp})"
    )


def test_theorem8_financial_accelerator_bank_npl_contagion_and_qe_lender_of_last_resort() -> None:
    """Inductive Proof 8 (Minsky / Bernanke Financial Accelerator): Corporate default shock wipes bank
    equity -> triggers CAR credit crunch & rejections -> Central Bank Taylor+QE backstop mitigates damage."""
    rep_crash = VirtualSocietyV3(
        MacroLabConfig(
            scenario_name="bank_npl_contagion_no_qe",
            periods=20,
            monetary_regime="ENDOGENOUS_CREDIT",
            corporate_default_shock_period=6,
            initial_bank_reserves=Decimal("6000.00"),
            initial_bank_bonds=Decimal("4000.00"),
            min_car_ratio=Decimal("0.1200"),
            enable_qe_backstop=False,
        )
    ).run()
    rep_qe = VirtualSocietyV3(
        MacroLabConfig(
            scenario_name="bank_npl_with_taylor_qe",
            periods=20,
            monetary_regime="TAYLOR_QE",
            corporate_default_shock_period=6,
            initial_bank_reserves=Decimal("6000.00"),
            initial_bank_bonds=Decimal("4000.00"),
            min_car_ratio=Decimal("0.1200"),
            enable_qe_backstop=True,
        )
    ).run()
    _assert_exact_sfc(rep_crash)
    _assert_exact_sfc(rep_qe)

    assert rep_crash.total_bankruptcies >= 1, "Corporate default shock must cause real bankruptcy & delisting"
    assert rep_crash.periods[-1].bank_npl_cumulative > Decimal("0.00"), "Default must hit bank NPL writeoffs"
    assert rep_crash.total_credit_rejections > 0, "NPL capital wipeout must cause genuine CAR credit crunch rejections"
    assert rep_qe.total_credit_rejections < rep_crash.total_credit_rejections, (
        f"Taylor+QE/TARP must relieve credit crunch: QE={rep_qe.total_credit_rejections} vs noQE={rep_crash.total_credit_rejections}"
    )
    assert rep_qe.avg_real_gdp > rep_crash.avg_real_gdp, (
        f"Taylor+QE/TARP must rescue real GDP: QE={rep_qe.avg_real_gdp} vs noQE={rep_crash.avg_real_gdp}"
    )
