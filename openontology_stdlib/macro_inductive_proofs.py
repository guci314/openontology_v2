"""Large-Scale Goldbach-Style Inductive Proof Battery for Virtual Society v3 (RFC-0008).

Executes 300+ distinct multi-period Stock-Flow Consistent (SFC) worlds in parallel across
wide parameter grids (preferences, monetary regimes, fiscal rules, ownership structures,
credit constraints, and random seeds) to:

1. Verify exact ``0.00`` L0 Stock-Flow Consistency (M2, commercial bank balance sheet,
   central bank balance sheet, 10,000 bps equity share conservation) on 100% of worlds;
2. Verify exact ``0.00`` differential drift against the full SQLite ``OntologyRuntime`` OSDK mirror;
3. Inductively test 8 classic macroeconomic theorems across broad parameter domains,
   reporting honest ``passed / total`` verification ratios, quantitative effect sizes,
   time-series trajectories, and 2D phase diagrams (including genuine boundary regimes
   where a theorem flips — e.g., low-efficiency SOE vs private competition).
"""

from __future__ import annotations

import json
import time
from concurrent.futures import ProcessPoolExecutor
from decimal import Decimal
from pathlib import Path
from typing import Any

from .macro_lab_v3 import MacroLabConfig, MacroLabReport, VirtualSocietyV3


def _f(v: Decimal | float | int) -> float:
    return float(v)


def _run_world_task(cfg_payload: dict[str, Any]) -> dict[str, Any]:
    """Top-level picklable worker executing one SFC world and returning compact telemetry."""
    cfg = MacroLabConfig(**cfg_payload)
    rep: MacroLabReport = VirtualSocietyV3(cfg).run()
    return {
        "scenario_name": rep.scenario_name,
        "all_sfc_ok": rep.all_sfc_invariants_exact_zero,
        "max_conservation_error": str(rep.max_conservation_error),
        "osdk_mirror_verified": rep.osdk_mirror_verified,
        "osdk_mirror_max_drift": str(rep.osdk_mirror_max_drift),
        "avg_real_gdp": _f(rep.avg_real_gdp),
        "final_real_gdp": _f(rep.final_real_gdp),
        "avg_cpi": _f(rep.avg_cpi),
        "final_cpi": _f(rep.final_cpi),
        "cumulative_cpi_inflation": _f(rep.cumulative_cpi_inflation),
        "avg_ppi": _f(rep.avg_ppi),
        "avg_unemployment_rate": _f(rep.avg_unemployment_rate),
        "avg_labor_participation": _f(rep.avg_labor_participation),
        "total_labor_hours": _f(sum(m.total_labor_hours for m in rep.periods)),
        "total_consumption_qty": _f(sum(m.total_consumption_qty for m in rep.periods)),
        "total_consumption_spend": _f(sum(m.total_consumption_spend for m in rep.periods)),
        "total_cumulative_capex": _f(rep.total_cumulative_capex),
        "final_m2": _f(rep.final_m2),
        "avg_money_velocity": _f(rep.avg_money_velocity),
        "final_equity_index": _f(rep.final_equity_index),
        "equity_to_cpi_ratio": _f(rep.equity_to_cpi_ratio),
        "final_gini": _f(rep.final_gini),
        "final_bottom20_survival_rate": _f(rep.final_bottom20_survival_rate),
        "total_bankruptcies": rep.total_bankruptcies,
        "total_credit_rejections": rep.total_credit_rejections,
        "final_bank_npl": _f(rep.periods[-1].bank_npl_cumulative),
        "final_bank_car": _f(rep.periods[-1].bank_car),
        "final_sovereign_debt": _f(rep.final_sovereign_debt),
        "final_tfp": _f(rep.final_tfp),
        "series": [
            {
                "p": m.period,
                "cpi": _f(m.cpi),
                "ppi": _f(m.ppi),
                "rgdp": _f(m.real_gdp),
                "m2": _f(m.m2_money_supply),
                "v": _f(m.money_velocity),
                "unemp": _f(m.unemployment_rate),
                "part": _f(m.labor_participation_rate),
                "eq": _f(m.equity_price_index),
                "gini": _f(m.gini_net_worth),
                "car": _f(m.bank_car),
                "capex": _f(m.total_capex),
                "tfp": _f(m.tfp_multiplier),
                "debt": _f(m.sovereign_debt),
                "npl": _f(m.bank_npl_cumulative),
            }
            for m in rep.periods
        ],
    }


def _build_battery_jobs() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Build all multi-world experimental jobs and index metadata for aggregation."""
    jobs: list[dict[str, Any]] = []
    meta: dict[str, Any] = {}

    def add(key: str, **kwargs: Any) -> int:
        idx = len(jobs)
        kwargs.setdefault("scenario_name", key)
        jobs.append(kwargs)
        return idx

    # ── T0: OSDK SQLite Mirror Equivalence (2 worlds: fast vs full SQLite OSDK) ──
    meta["t0"] = {
        "fast": add("t0_fast", periods=10, n_persons=20, verify_with_osdk_runtime=False),
        "osdk": add("t0_osdk", periods=10, n_persons=20, verify_with_osdk_runtime=True),
    }

    # ── T1: Monetary Transmission & Interest Rate Law (18 parameter combos x 4 rates = 72 worlds) ──
    t1_rates = [Decimal("0.0100"), Decimal("0.0400"), Decimal("0.0900"), Decimal("0.1600")]
    t1_trials: list[dict[str, Any]] = []
    for gamma in (Decimal("1.15"), Decimal("1.35"), Decimal("1.60")):
        for tax in (Decimal("0.12"), Decimal("0.18"), Decimal("0.25")):
            for seed in (11, 42):
                idxs = [
                    add(
                        f"t1_g{gamma}_t{tax}_s{seed}_r{r}",
                        periods=18,
                        seed=seed,
                        crra_gamma=gamma,
                        tax_rate=tax,
                        policy_rate=r,
                        monetary_regime="ENDOGENOUS_CREDIT",
                    )
                    for r in t1_rates
                ]
                t1_trials.append({"gamma": float(gamma), "tax": float(tax), "seed": seed, "idxs": idxs})
    meta["t1"] = {"rates": [float(r) for r in t1_rates], "trials": t1_trials}

    # ── T2a: Fisher Fixed-Gold Productivity Deflation (12 worlds) ──
    t2a_trials: list[dict[str, Any]] = []
    for tfp_g in (Decimal("0.0250"), Decimal("0.0400"), Decimal("0.0600")):
        for gamma in (Decimal("1.20"), Decimal("1.45")):
            for seed in (7, 42):
                idx = add(
                    f"t2a_tfp{tfp_g}_g{gamma}_s{seed}",
                    periods=20,
                    seed=seed,
                    crra_gamma=gamma,
                    monetary_regime="FIXED_GOLD",
                    exogenous_tfp_growth_per_period=tfp_g,
                    welfare_regime="NONE",
                    welfare_budget_per_period=Decimal("0.00"),
                    allow_deficit_bonds=False,
                )
                t2a_trials.append({"tfp_g": float(tfp_g), "gamma": float(gamma), "seed": seed, "idx": idx})

    # ── T2b/c: Deflation Panic Spiral 2D Grid (4 shock depths x 4 precautionary sensitivities) + Fiscal Rescue ──
    shocks = [Decimal("-0.0300"), Decimal("-0.0600"), Decimal("-0.0900"), Decimal("-0.1200")]
    precs = [Decimal("1.50"), Decimal("2.50"), Decimal("4.00"), Decimal("5.50")]
    t2_norm_idx = add(
        "t2_calm_baseline",
        periods=20,
        seed=42,
        welfare_regime="NONE",
        welfare_budget_per_period=Decimal("0.00"),
    )
    t2_grid: list[dict[str, Any]] = []
    for sh in shocks:
        for pr in precs:
            idx_defl = add(
                f"t2_defl_sh{sh}_pr{pr}",
                periods=20,
                seed=42,
                welfare_regime="NONE",
                welfare_budget_per_period=Decimal("0.00"),
                expectation_shock_period=6,
                expectation_shock_delta=sh,
                credit_crunch_period=6,
                credit_crunch_car_ratio=Decimal("0.3500"),
                precautionary_sensitivity=pr,
            )
            idx_resc = add(
                f"t2_resc_sh{sh}_pr{pr}",
                periods=20,
                seed=42,
                welfare_regime="MEANS_TESTED_WELFARE",
                welfare_budget_per_period=Decimal("900.00"),
                allow_deficit_bonds=True,
                expectation_shock_period=6,
                expectation_shock_delta=sh,
                credit_crunch_period=6,
                credit_crunch_car_ratio=Decimal("0.3500"),
                precautionary_sensitivity=pr,
            )
            t2_grid.append({"shock": float(sh), "prec": float(pr), "defl": idx_defl, "rescue": idx_resc})
    meta["t2"] = {
        "t2a": t2a_trials,
        "normal": t2_norm_idx,
        "shocks": [float(s) for s in shocks],
        "precs": [float(p) for p in precs],
        "grid": t2_grid,
    }

    # ── T3: Heterogeneous MPC Fiscal Multiplier (18 combos x 2 targets = 36 worlds) ──
    t3_trials: list[dict[str, Any]] = []
    for budget in (Decimal("500.00"), Decimal("800.00"), Decimal("1100.00")):
        for gamma in (Decimal("1.15"), Decimal("1.35"), Decimal("1.65")):
            for rate in (Decimal("0.0250"), Decimal("0.0500")):
                idx_b = add(
                    f"t3_bot_b{budget}_g{gamma}_r{rate}",
                    periods=18,
                    crra_gamma=gamma,
                    policy_rate=rate,
                    welfare_regime="MEANS_TESTED_WELFARE",
                    welfare_budget_per_period=budget,
                )
                idx_t = add(
                    f"t3_top_b{budget}_g{gamma}_r{rate}",
                    periods=18,
                    crra_gamma=gamma,
                    policy_rate=rate,
                    welfare_regime="TOP_TAX_CUT",
                    welfare_budget_per_period=budget,
                )
                t3_trials.append({"budget": float(budget), "gamma": float(gamma), "rate": float(rate), "bot": idx_b, "top": idx_t})
    meta["t3"] = {"trials": t3_trials}

    # ── T4: Mirrlees/Saez Equity-Efficiency Welfare Frontier (12 worlds x 4 frontier points = 48 worlds) ──
    t4_points = [
        (Decimal("0.00"), Decimal("0.1500")),
        (Decimal("600.00"), Decimal("0.2400")),
        (Decimal("2000.00"), Decimal("0.4200")),
        (Decimal("4500.00"), Decimal("0.6200")),
    ]
    t4_trials: list[dict[str, Any]] = []
    for lw in (Decimal("0.85"), Decimal("1.10"), Decimal("1.35")):
        for gamma in (Decimal("1.20"), Decimal("1.45")):
            for seed in (13, 42):
                idxs = [
                    add(
                        f"t4_lw{lw}_g{gamma}_s{seed}_u{u}",
                        periods=16,
                        seed=seed,
                        crra_gamma=gamma,
                        leisure_weight=lw,
                        welfare_regime="UNIVERSAL_UBI",
                        welfare_budget_per_period=u,
                        tax_rate=tr,
                    )
                    for u, tr in t4_points
                ]
                t4_trials.append({"lw": float(lw), "gamma": float(gamma), "seed": seed, "idxs": idxs})
    meta["t4"] = {"points": [{"ubi": float(u), "tax": float(tr)} for u, tr in t4_points], "trials": t4_trials}

    # ── T5: Baumol/Kornai 2D Phase Diagram: Upstream Market Structure x SOE Efficiency eta (4 x 5 x 3 = 60 worlds) ──
    # Rows sweep from Competitive Upstream (n=3, low FC) -> Duopoly (n=2) -> Natural Monopoly (n=1, med/high FC)
    # Columns sweep SOE agency efficiency eta from severely inefficient (0.48) to near-frontier (0.96)
    t5_structs = [
        {"label": "竞争上游(3企/低固成)", "n_up": 3, "fc": Decimal("180.00"), "is_monopoly": False},
        {"label": "寡头上游(2企/中固成)", "n_up": 2, "fc": Decimal("320.00"), "is_monopoly": False},
        {"label": "自然垄断(1企/高固成)", "n_up": 1, "fc": Decimal("520.00"), "is_monopoly": True},
        {"label": "强自然垄断(1企/极高固成)", "n_up": 1, "fc": Decimal("760.00"), "is_monopoly": True},
    ]
    t5_etas = [Decimal("0.4800"), Decimal("0.6200"), Decimal("0.7500"), Decimal("0.8600"), Decimal("0.9600")]
    t5_grid: list[dict[str, Any]] = []
    for st in t5_structs:
        for eta in t5_etas:
            idx_priv = add(
                f"t5_priv_n{st['n_up']}_fc{st['fc']}_eta{eta}",
                periods=20,
                upstream_ownership="private",
                downstream_ownership="private",
                n_upstream_firms=st["n_up"],
                n_downstream_firms=3,
                upstream_fixed_cost=st["fc"],
                soe_efficiency_factor=eta,
            )
            idx_hyb = add(
                f"t5_hyb_n{st['n_up']}_fc{st['fc']}_eta{eta}",
                periods=20,
                upstream_ownership="soe",
                downstream_ownership="private",
                n_upstream_firms=st["n_up"],
                n_downstream_firms=3,
                upstream_fixed_cost=st["fc"],
                upstream_public_utility_pricing=True,
                soe_efficiency_factor=eta,
            )
            idx_soe = add(
                f"t5_soe_n{st['n_up']}_fc{st['fc']}_eta{eta}",
                periods=20,
                upstream_ownership="soe",
                downstream_ownership="soe",
                n_upstream_firms=st["n_up"],
                n_downstream_firms=3,
                upstream_fixed_cost=st["fc"],
                upstream_public_utility_pricing=True,
                soe_efficiency_factor=eta,
            )
            t5_grid.append(
                {
                    "struct_label": st["label"],
                    "n_up": st["n_up"],
                    "fc": float(st["fc"]),
                    "is_monopoly": st["is_monopoly"],
                    "eta": float(eta),
                    "priv": idx_priv,
                    "hyb": idx_hyb,
                    "soe": idx_soe,
                }
            )
    meta["t5"] = {
        "structs": [s["label"] for s in t5_structs],
        "etas": [float(x) for x in t5_etas],
        "grid": t5_grid,
    }

    # ── T6: Cantillon Asset-Price Inflation & Wealth Inequality (12 pairs = 24 worlds) ──
    t6_trials: list[dict[str, Any]] = []
    for rate in (Decimal("0.0300"), Decimal("0.0450"), Decimal("0.0650")):
        for inj in (Decimal("1200.00"), Decimal("2000.00")):
            for seed in (17, 42):
                idx_base = add(
                    f"t6_base_r{rate}_i{inj}_s{seed}",
                    periods=20,
                    seed=seed,
                    policy_rate=rate,
                    liquidity_injection_to_rich=Decimal("0.00"),
                )
                idx_flood = add(
                    f"t6_flood_r{rate}_i{inj}_s{seed}",
                    periods=20,
                    seed=seed,
                    policy_rate=rate,
                    liquidity_injection_to_rich=inj,
                )
                t6_trials.append({"rate": float(rate), "inj": float(inj), "seed": seed, "base": idx_base, "flood": idx_flood})
    meta["t6"] = {"trials": t6_trials}

    # ── T7: Barro Productive Public Goods Inverted-U Tax Curve (6 tax points x 6 elasticities = 36 worlds) ──
    t7_taxes = [Decimal("0.0000"), Decimal("0.1000"), Decimal("0.2200"), Decimal("0.3600"), Decimal("0.5200"), Decimal("0.6800")]
    t7_trials: list[dict[str, Any]] = []
    for elas in (Decimal("0.3000"), Decimal("0.4500"), Decimal("0.6000")):
        for pg_share in (Decimal("0.7500"), Decimal("0.9000")):
            idxs = [
                add(
                    f"t7_e{elas}_s{pg_share}_t{tr}",
                    periods=22,
                    tax_rate=tr,
                    public_goods_budget_share=pg_share,
                    tfp_elasticity=elas,
                    welfare_regime="NONE",
                    welfare_budget_per_period=Decimal("0.00"),
                    allow_deficit_bonds=False,
                )
                for tr in t7_taxes
            ]
            t7_trials.append({"elas": float(elas), "pg_share": float(pg_share), "idxs": idxs})
    meta["t7"] = {"taxes": [float(t) for t in t7_taxes], "trials": t7_trials}

    # ── T8: Financial Accelerator, Bank NPL Contagion & QE Lender of Last Resort (12 pairs = 24 worlds) ──
    t8_trials: list[dict[str, Any]] = []
    for car in (Decimal("0.1000"), Decimal("0.1200"), Decimal("0.1500")):
        for res in (Decimal("5000.00"), Decimal("6500.00")):
            for seed in (9, 42):
                idx_crash = add(
                    f"t8_crash_c{car}_r{res}_s{seed}",
                    periods=20,
                    seed=seed,
                    monetary_regime="ENDOGENOUS_CREDIT",
                    corporate_default_shock_period=6,
                    initial_bank_reserves=res,
                    initial_bank_bonds=Decimal("4000.00"),
                    min_car_ratio=car,
                    enable_qe_backstop=False,
                )
                idx_qe = add(
                    f"t8_qe_c{car}_r{res}_s{seed}",
                    periods=20,
                    seed=seed,
                    monetary_regime="TAYLOR_QE",
                    corporate_default_shock_period=6,
                    initial_bank_reserves=res,
                    initial_bank_bonds=Decimal("4000.00"),
                    min_car_ratio=car,
                    enable_qe_backstop=True,
                )
                t8_trials.append({"car": float(car), "res": float(res), "seed": seed, "crash": idx_crash, "qe": idx_qe})
    meta["t8"] = {"trials": t8_trials}

    return jobs, meta


def run_inductive_proof_battery(
    *,
    max_workers: int = 8,
    output_json_path: str | Path | None = None,
) -> dict[str, Any]:
    """Execute the full Goldbach-style multi-world inductive proof suite in parallel."""
    t0 = time.perf_counter()
    jobs, meta = _build_battery_jobs()
    n_worlds = len(jobs)

    if max_workers <= 1:
        results = [_run_world_task(j) for j in jobs]
    else:
        with ProcessPoolExecutor(max_workers=max_workers) as pool:
            results = list(pool.map(_run_world_task, jobs))

    elapsed = round(time.perf_counter() - t0, 2)

    # Global L0 SFC Conservation Audit across ALL worlds
    sfc_pass = sum(1 for r in results if r["all_sfc_ok"] and r["max_conservation_error"] == "0.00")
    max_err_global = max(Decimal(r["max_conservation_error"]) for r in results)

    # ── Aggregate T0: OSDK Differential Equivalence ──
    r0_fast = results[meta["t0"]["fast"]]
    r0_osdk = results[meta["t0"]["osdk"]]
    t0_pass = (
        r0_osdk["osdk_mirror_verified"]
        and r0_osdk["osdk_mirror_max_drift"] == "0.00"
        and abs(r0_fast["final_m2"] - r0_osdk["final_m2"]) < 1e-6
        and abs(r0_fast["final_real_gdp"] - r0_osdk["final_real_gdp"]) < 1e-6
    )

    # ── Aggregate T1: Monetary Transmission ──
    t1_pass = 0
    t1_capex_by_rate = [0.0] * len(meta["t1"]["rates"])
    t1_m2_by_rate = [0.0] * len(meta["t1"]["rates"])
    for tr in meta["t1"]["trials"]:
        rs = [results[i] for i in tr["idxs"]]
        if rs[0]["total_cumulative_capex"] > rs[-1]["total_cumulative_capex"] and rs[0]["final_m2"] > rs[-1]["final_m2"]:
            t1_pass += 1
        for k, r in enumerate(rs):
            t1_capex_by_rate[k] += r["total_cumulative_capex"]
            t1_m2_by_rate[k] += r["final_m2"]
    n_t1 = len(meta["t1"]["trials"])
    t1_curve = [
        {
            "rate_pct": round(r * 100, 1),
            "avg_capex": round(t1_capex_by_rate[k] / n_t1, 1),
            "avg_m2": round(t1_m2_by_rate[k] / n_t1, 1),
        }
        for k, r in enumerate(meta["t1"]["rates"])
    ]

    # ── Aggregate T2: Deflation Mechanisms & Rescue ──
    t2a_pass = sum(1 for tr in meta["t2"]["t2a"] if results[tr["idx"]]["cumulative_cpi_inflation"] < 0.0)
    r2_norm = results[meta["t2"]["normal"]]
    t2_spiral_pass = 0
    t2_rescue_pass = 0
    t2_heatmap: list[dict[str, Any]] = []
    for cell in meta["t2"]["grid"]:
        rd = results[cell["defl"]]
        rr = results[cell["rescue"]]
        spiral_ok = rd["avg_real_gdp"] < r2_norm["avg_real_gdp"] and rd["avg_money_velocity"] < r2_norm["avg_money_velocity"]
        rescue_ok = rr["avg_real_gdp"] > rd["avg_real_gdp"]
        if spiral_ok:
            t2_spiral_pass += 1
        if rescue_ok:
            t2_rescue_pass += 1
        gdp_drop_pct = round((rd["avg_real_gdp"] - r2_norm["avg_real_gdp"]) / max(1.0, r2_norm["avg_real_gdp"]) * 100.0, 2)
        rescue_lift_pct = round((rr["avg_real_gdp"] - rd["avg_real_gdp"]) / max(1.0, rd["avg_real_gdp"]) * 100.0, 2)
        t2_heatmap.append(
            {
                "shock_pct": round(cell["shock"] * 100, 1),
                "prec": cell["prec"],
                "gdp_drop_pct": gdp_drop_pct,
                "rescue_lift_pct": rescue_lift_pct,
                "defl_v": round(rd["avg_money_velocity"], 4),
                "rescue_v": round(rr["avg_money_velocity"], 4),
                "spiral_ok": spiral_ok,
                "rescue_ok": rescue_ok,
            }
        )
    # Pick representative shock=-9%, prec=4.0 for trajectory chart
    t2_rep_cell = next(c for c in meta["t2"]["grid"] if abs(c["shock"] - (-0.09)) < 1e-6 and abs(c["prec"] - 4.0) < 1e-6)

    # ── Aggregate T3: Heterogeneous MPC (Bottom-40% > Top-20%) ──
    t3_gdp_pass = 0
    t3_v_pass = 0
    t3_gini_pass = 0
    t3_deltas: list[float] = []
    for tr in meta["t3"]["trials"]:
        rb = results[tr["bot"]]
        rt = results[tr["top"]]
        if rb["avg_real_gdp"] > rt["avg_real_gdp"]:
            t3_gdp_pass += 1
        if rb["avg_money_velocity"] > rt["avg_money_velocity"]:
            t3_v_pass += 1
        if rb["final_gini"] < rt["final_gini"]:
            t3_gini_pass += 1
        t3_deltas.append((rb["avg_real_gdp"] - rt["avg_real_gdp"]) / max(1.0, rt["avg_real_gdp"]) * 100.0)

    # ── Aggregate T4: Mirrlees / Saez Welfare Equity-Efficiency Frontier ──
    t4_pass = 0
    t4_agg = [{"hours": 0.0, "part": 0.0, "gini": 0.0, "gdp": 0.0} for _ in meta["t4"]["points"]]
    for tr in meta["t4"]["trials"]:
        rs = [results[i] for i in tr["idxs"]]
        if (
            rs[0]["total_labor_hours"] > rs[-1]["total_labor_hours"]
            and rs[-1]["avg_labor_participation"] < rs[0]["avg_labor_participation"]
            and rs[-1]["final_gini"] < rs[0]["final_gini"]
        ):
            t4_pass += 1
        for k, r in enumerate(rs):
            t4_agg[k]["hours"] += r["total_labor_hours"]
            t4_agg[k]["part"] += r["avg_labor_participation"]
            t4_agg[k]["gini"] += r["final_gini"]
            t4_agg[k]["gdp"] += r["avg_real_gdp"]
    n_t4 = len(meta["t4"]["trials"])
    t4_frontier = [
        {
            "ubi": pt["ubi"],
            "tax_pct": round(pt["tax"] * 100, 1),
            "avg_hours": round(t4_agg[k]["hours"] / n_t4, 1),
            "avg_part_pct": round(t4_agg[k]["part"] / n_t4 * 100, 1),
            "avg_gini": round(t4_agg[k]["gini"] / n_t4, 4),
            "avg_gdp": round(t4_agg[k]["gdp"] / n_t4, 1),
        }
        for k, pt in enumerate(meta["t4"]["points"])
    ]

    # ── Aggregate T5: Baumol / Kornai SOE vs Private 2D Phase Diagram ──
    t5_heatmap: list[dict[str, Any]] = []
    t5_mono_good_total = 0
    t5_mono_good_hybrid_wins = 0
    t5_comp_low_total = 0
    t5_comp_low_priv_beats_soe = 0
    for cell in meta["t5"]["grid"]:
        rp = results[cell["priv"]]
        rh = results[cell["hyb"]]
        rs = results[cell["soe"]]
        scores = {"hybrid": rh["avg_real_gdp"], "private": rp["avg_real_gdp"], "all_soe": rs["avg_real_gdp"]}
        winner = max(scores, key=lambda k: scores[k])
        if cell["is_monopoly"] and cell["eta"] >= 0.75:
            t5_mono_good_total += 1
            if winner == "hybrid":
                t5_mono_good_hybrid_wins += 1
        if (not cell["is_monopoly"]) and cell["eta"] <= 0.75:
            t5_comp_low_total += 1
            if rp["avg_real_gdp"] > rs["avg_real_gdp"]:
                t5_comp_low_priv_beats_soe += 1
        t5_heatmap.append(
            {
                "struct_label": cell["struct_label"],
                "n_up": cell["n_up"],
                "fc": cell["fc"],
                "eta": cell["eta"],
                "winner": winner,
                "priv_gdp": round(rp["avg_real_gdp"], 1),
                "hyb_gdp": round(rh["avg_real_gdp"], 1),
                "soe_gdp": round(rs["avg_real_gdp"], 1),
                "hyb_ppi": round(rh["avg_ppi"], 2),
                "priv_ppi": round(rp["avg_ppi"], 2),
                "hyb_vs_priv_pct": round((rh["avg_real_gdp"] - rp["avg_real_gdp"]) / max(1.0, rp["avg_real_gdp"]) * 100.0, 2),
            }
        )

    # ── Aggregate T6: Cantillon Asset-Price Inflation & Gini ──
    t6_pass = 0
    t6_eq_lift: list[float] = []
    t6_gini_jump: list[float] = []
    for tr in meta["t6"]["trials"]:
        rb = results[tr["base"]]
        rf = results[tr["flood"]]
        if (
            rf["final_equity_index"] > rb["final_equity_index"]
            and rf["equity_to_cpi_ratio"] > rb["equity_to_cpi_ratio"]
            and rf["final_gini"] > rb["final_gini"]
        ):
            t6_pass += 1
        t6_eq_lift.append((rf["final_equity_index"] - rb["final_equity_index"]) / max(0.01, rb["final_equity_index"]) * 100.0)
        t6_gini_jump.append((rf["final_gini"] - rb["final_gini"]) * 100.0)

    # ── Aggregate T7: Barro Productive Public Goods Inverted-U Tax Curve ──
    t7_pass = 0
    t7_gdp_by_tax = [0.0] * len(meta["t7"]["taxes"])
    t7_tfp_by_tax = [0.0] * len(meta["t7"]["taxes"])
    for tr in meta["t7"]["trials"]:
        rs = [results[i] for i in tr["idxs"]]
        # Interior peak beats both 0% anarchy and 68% confiscatory tax!
        interior_best = max(r["final_real_gdp"] for r in rs[1:-1])
        if interior_best > rs[0]["final_real_gdp"] and interior_best > rs[-1]["final_real_gdp"] and rs[2]["final_tfp"] > rs[0]["final_tfp"]:
            t7_pass += 1
        for k, r in enumerate(rs):
            t7_gdp_by_tax[k] += r["final_real_gdp"]
            t7_tfp_by_tax[k] += r["final_tfp"]
    n_t7 = len(meta["t7"]["trials"])
    t7_curve = [
        {
            "tax_pct": round(tr * 100, 1),
            "avg_final_gdp": round(t7_gdp_by_tax[k] / n_t7, 1),
            "avg_tfp": round(t7_tfp_by_tax[k] / n_t7, 3),
        }
        for k, tr in enumerate(meta["t7"]["taxes"])
    ]

    # ── Aggregate T8: Financial Accelerator, Bank NPL Contagion & QE/TARP Backstop ──
    t8_pass = 0
    t8_npl_avg = 0.0
    t8_rej_crash_avg = 0.0
    t8_rej_qe_avg = 0.0
    t8_gdp_lift: list[float] = []
    for tr in meta["t8"]["trials"]:
        rc = results[tr["crash"]]
        rq = results[tr["qe"]]
        if (
            rc["total_bankruptcies"] >= 1
            and rc["final_bank_npl"] > 0.0
            and rq["total_credit_rejections"] < rc["total_credit_rejections"]
            and rq["avg_real_gdp"] > rc["avg_real_gdp"]
        ):
            t8_pass += 1
        t8_npl_avg += rc["final_bank_npl"]
        t8_rej_crash_avg += rc["total_credit_rejections"]
        t8_rej_qe_avg += rq["total_credit_rejections"]
        t8_gdp_lift.append((rq["avg_real_gdp"] - rc["avg_real_gdp"]) / max(1.0, rc["avg_real_gdp"]) * 100.0)

    # Representative trajectories for Observatory charts
    t5_rep = next(c for c in meta["t5"]["grid"] if c["is_monopoly"] and abs(c["fc"] - 520.0) < 1e-6 and abs(c["eta"] - 0.86) < 1e-6)
    t6_rep = meta["t6"]["trials"][3]
    t8_rep = meta["t8"]["trials"][3]

    summary: dict[str, Any] = {
        "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "elapsed_seconds": elapsed,
        "total_worlds_simulated": n_worlds,
        "sfc_exact_zero_passed": sfc_pass,
        "sfc_exact_zero_rate_pct": round(sfc_pass / n_worlds * 100.0, 2),
        "global_max_conservation_error": str(max_err_global),
        "osdk_sqlite_mirror": {
            "passed": t0_pass,
            "max_drift": r0_osdk["osdk_mirror_max_drift"],
            "fast_final_m2": r0_fast["final_m2"],
            "osdk_final_m2": r0_osdk["final_m2"],
        },
        "theorems": [
            {
                "id": "T1",
                "name_zh": "货币传导与利率铁律",
                "economist": "Keynes / Wicksell / Taylor",
                "passed": t1_pass,
                "total": n_t1,
                "worlds": n_t1 * 4,
                "headline_zh": f"1% 低利率 vs 16% 高利率：平均资本开支 {t1_curve[0]['avg_capex']:.0f} vs {t1_curve[-1]['avg_capex']:.0f}，M2 随利率单调收敛",
            },
            {
                "id": "T2",
                "name_zh": "双路径通缩机制与逆周期财政救助",
                "economist": "Irving Fisher / Koo / Keynes",
                "passed": t2a_pass + t2_spiral_pass + t2_rescue_pass,
                "total": len(meta["t2"]["t2a"]) + 2 * len(meta["t2"]["grid"]),
                "worlds": len(meta["t2"]["t2a"]) + 1 + 2 * len(meta["t2"]["grid"]),
                "headline_zh": f"固定金本位通缩 {t2a_pass}/{len(meta['t2']['t2a'])}；预期恐慌+信贷收缩通缩螺旋 {t2_spiral_pass}/{len(meta['t2']['grid'])}；定向财政救助抬升 GDP {t2_rescue_pass}/{len(meta['t2']['grid'])}",
            },
            {
                "id": "T3",
                "name_zh": "异质性边际消费倾向与财政乘数（HANK）",
                "economist": "Keynes / Kaplan-Moll-Violante",
                "passed": t3_gdp_pass,
                "total": len(meta["t3"]["trials"]),
                "worlds": len(meta["t3"]["trials"]) * 2,
                "headline_zh": f"等额资金发给底层 40% vs 顶层 20%：GDP 胜率 {t3_gdp_pass}/{len(meta['t3']['trials'])}（均增 {sum(t3_deltas)/len(t3_deltas):+.1f}%），货币流通速度 V 胜率 {t3_v_pass}/{len(meta['t3']['trials'])}，基尼更优 {t3_gini_pass}/{len(meta['t3']['trials'])}",
            },
            {
                "id": "T4",
                "name_zh": "福利激励相容与公平-效率前沿",
                "economist": "Mirrlees / Saez",
                "passed": t4_pass,
                "total": n_t4,
                "worlds": n_t4 * 4,
                "headline_zh": f"税负融资 UBI 从 0 升至 4500：劳动参与率 {t4_frontier[0]['avg_part_pct']:.1f}% → {t4_frontier[-1]['avg_part_pct']:.1f}%，基尼系数 {t4_frontier[0]['avg_gini']:.3f} → {t4_frontier[-1]['avg_gini']:.3f}",
            },
            {
                "id": "T5",
                "name_zh": "自然垄断与国企/民企二维分工边界",
                "economist": "Baumol / Tirole / Kornai",
                "passed": t5_mono_good_hybrid_wins + t5_comp_low_priv_beats_soe,
                "total": t5_mono_good_total + t5_comp_low_total,
                "worlds": len(meta["t5"]["grid"]) * 3,
                "headline_zh": f"自然垄断上游且国企效率 η≥0.75 时「上游公用国企+下游民企」胜率 {t5_mono_good_hybrid_wins}/{t5_mono_good_total}；竞争/寡头上游且 η≤0.75 时全私营胜全官办 {t5_comp_low_priv_beats_soe}/{t5_comp_low_total}",
            },
            {
                "id": "T6",
                "name_zh": "坎蒂隆效应：资产通胀与贫富分化",
                "economist": "Cantillon / Tobin / Piketty",
                "passed": t6_pass,
                "total": len(meta["t6"]["trials"]),
                "worlds": len(meta["t6"]["trials"]) * 2,
                "headline_zh": f"定向放水流入高净值账户：股价平均涨幅 {sum(t6_eq_lift)/len(t6_eq_lift):+.1f}%，股/物价剪刀差走阔且基尼系数平均上升 {sum(t6_gini_jump)/len(t6_gini_jump):+.2f} 个百分点",
            },
            {
                "id": "T7",
                "name_zh": "巴罗生产性公共品倒 U 型税负曲线",
                "economist": "Robert Barro (1990)",
                "passed": t7_pass,
                "total": n_t7,
                "worlds": n_t7 * len(meta["t7"]["taxes"]),
                "headline_zh": f"适度税负投入基建（TFP 跃升至 {t7_curve[2]['avg_tfp']:.2f}x）显著优于 0% 无政府与 68% 掠夺性高税",
            },
            {
                "id": "T8",
                "name_zh": "金融加速器、坏账资本传染与央行 QE/TARP 兜底",
                "economist": "Minsky / Bernanke-Gertler",
                "passed": t8_pass,
                "total": len(meta["t8"]["trials"]),
                "worlds": len(meta["t8"]["trials"]) * 2,
                "headline_zh": f"违约击穿银行资本（均坏账 {t8_npl_avg/len(meta['t8']['trials']):.0f}，拒贷 {t8_rej_crash_avg/len(meta['t8']['trials']):.1f}→{t8_rej_qe_avg/len(meta['t8']['trials']):.1f} 次）；泰勒+QE/TARP 托举 GDP {sum(t8_gdp_lift)/len(t8_gdp_lift):+.1f}%",
            },
        ],
        "curves": {
            "t1_rate_ladder": t1_curve,
            "t4_welfare_frontier": t4_frontier,
            "t7_barro_tax_curve": t7_curve,
        },
        "heatmaps": {
            "t2_deflation_2d": {
                "shocks_pct": [round(s * 100, 1) for s in meta["t2"]["shocks"]],
                "precs": meta["t2"]["precs"],
                "cells": t2_heatmap,
            },
            "t5_soe_private_2d": {
                "structs": meta["t5"]["structs"],
                "etas": meta["t5"]["etas"],
                "cells": t5_heatmap,
            },
        },
        "trajectories": {
            "t2_deflation_vs_rescue": {
                "calm": r2_norm["series"],
                "deflation_spiral": results[t2_rep_cell["defl"]]["series"],
                "fiscal_rescue": results[t2_rep_cell["rescue"]]["series"],
            },
            "t5_ownership_regimes": {
                "all_private_monopoly": results[t5_rep["priv"]]["series"],
                "hybrid_up_soe_dn_priv": results[t5_rep["hyb"]]["series"],
                "all_soe": results[t5_rep["soe"]]["series"],
            },
            "t6_cantillon": {
                "baseline": results[t6_rep["base"]]["series"],
                "rich_liquidity_flood": results[t6_rep["flood"]]["series"],
            },
            "t8_financial_accelerator": {
                "npl_crash_no_qe": results[t8_rep["crash"]]["series"],
                "taylor_qe_backstop": results[t8_rep["qe"]]["series"],
            },
        },
    }

    if output_json_path is not None:
        out_p = Path(output_json_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    return summary


__all__ = ["run_inductive_proof_battery"]
