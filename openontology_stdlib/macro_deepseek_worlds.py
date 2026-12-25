"""10-World Live DeepSeek Open-Teleology Macroeconomic Proof Suite (RFC-0008).

Replaces the deterministic math-grid person optimizer with real ``DeepSeekOSDKPersonBrain``
agents natively bound to ``NaturalPersonRole`` (live ``@sop`` + ``@objective`` + RLS-isolated
``OntologyRuntime(natural_person)`` OSDK tools) across 10 curated Stock-Flow Consistent worlds.

Every world enforces:
* Exact ``0.00`` L0 Stock-Flow Consistency (M2, commercial bank, central bank, 10,000 bps equity);
* Exact ``0.00`` reconciliation drift against every person's live SQLite ``PersonBalanceSheet``;
* Zero browser overhead — 100% in-process OSDK tool-calling with parallel execution (~60-90s).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import json
from pathlib import Path
import time
from typing import Any

from .macro_lab_v3 import MacroLabConfig, VirtualSocietyV3
from .person_pool import DeepSeekOSDKPersonBrain


def _build_10_worlds_spec() -> list[dict[str, Any]]:
    """Define 10 controlled multi-period macro worlds testing classic economic laws via real DeepSeek."""
    base_kw: dict[str, Any] = dict(
        periods=6,
        n_persons=10,
        seed=42,
        tax_rate=Decimal("0.1800"),
        welfare_regime="NONE",
        welfare_budget_per_period=Decimal("0.00"),
    )
    return [
        {
            "world_id": "W01",
            "title_zh": "基准平稳低利率宇宙 (r=2%)",
            "role_in_proof": "基准对照 · T1 低利率端",
            "cfg": dict(base_kw, scenario_name="W01_baseline_r2", policy_rate=Decimal("0.0200")),
        },
        {
            "world_id": "W02",
            "title_zh": "紧缩高利率宇宙 (r=16%)",
            "role_in_proof": "T1 高利率端 (对比 W01)",
            "cfg": dict(base_kw, scenario_name="W02_tight_r16", policy_rate=Decimal("0.1600")),
        },
        {
            "world_id": "W03",
            "title_zh": "固定金本位 + 生产率进步 (+5%/期)",
            "role_in_proof": "T2a 费雪金本位通缩",
            "cfg": dict(
                base_kw,
                scenario_name="W03_fisher_gold",
                monetary_regime="FIXED_GOLD",
                exogenous_tfp_growth_per_period=Decimal("0.0500"),
                allow_deficit_bonds=False,
            ),
        },
        {
            "world_id": "W04",
            "title_zh": "通缩恐慌 + 银行信贷紧缩 (无救助)",
            "role_in_proof": "T2b 动物精神通缩螺旋 (对比 W01)",
            "cfg": dict(
                base_kw,
                scenario_name="W04_deflation_panic",
                policy_rate=Decimal("0.0300"),
                expectation_shock_period=3,
                expectation_shock_delta=Decimal("-0.1000"),
                credit_crunch_period=3,
                credit_crunch_car_ratio=Decimal("0.3500"),
                precautionary_sensitivity=Decimal("4.00"),
            ),
        },
        {
            "world_id": "W05",
            "title_zh": "通缩恐慌 + 底层 40% 定向财政救助",
            "role_in_proof": "T2c 逆周期救助 & T3 底层定向端",
            "cfg": dict(
                base_kw,
                scenario_name="W05_rescue_bottom40",
                policy_rate=Decimal("0.0300"),
                welfare_regime="MEANS_TESTED_WELFARE",
                welfare_budget_per_period=Decimal("1200.00"),
                allow_deficit_bonds=True,
                expectation_shock_period=3,
                expectation_shock_delta=Decimal("-0.1000"),
                credit_crunch_period=3,
                credit_crunch_car_ratio=Decimal("0.3500"),
                precautionary_sensitivity=Decimal("4.00"),
            ),
        },
        {
            "world_id": "W06",
            "title_zh": "通缩恐慌 + 顶层 20% 等额减税返还",
            "role_in_proof": "T3 顶层定向端 (对比 W05)",
            "cfg": dict(
                base_kw,
                scenario_name="W06_rescue_top20",
                policy_rate=Decimal("0.0300"),
                welfare_regime="TOP_TAX_CUT",
                welfare_budget_per_period=Decimal("1200.00"),
                allow_deficit_bonds=True,
                expectation_shock_period=3,
                expectation_shock_delta=Decimal("-0.1000"),
                credit_crunch_period=3,
                credit_crunch_car_ratio=Decimal("0.3500"),
                precautionary_sensitivity=Decimal("4.00"),
            ),
        },
        {
            "world_id": "W07",
            "title_zh": "高税负过度 UBI (税 62% + 高额全民发钱)",
            "role_in_proof": "T4 福利公平—效率权衡 (对比 W01)",
            "cfg": dict(
                base_kw,
                scenario_name="W07_excessive_ubi",
                policy_rate=Decimal("0.0300"),
                tax_rate=Decimal("0.6200"),
                welfare_regime="UNIVERSAL_UBI",
                welfare_budget_per_period=Decimal("4500.00"),
                leisure_weight=Decimal("1.10"),
                allow_deficit_bonds=True,
            ),
        },
        {
            "world_id": "W08",
            "title_zh": "上游私有自然垄断 + 下游民企",
            "role_in_proof": "T5 私有自然垄断端",
            "cfg": dict(
                base_kw,
                scenario_name="W08_private_monopoly",
                upstream_ownership="private",
                downstream_ownership="private",
                n_upstream_firms=1,
                n_downstream_firms=3,
                upstream_fixed_cost=Decimal("520.00"),
            ),
        },
        {
            "world_id": "W09",
            "title_zh": "混合分工：上游公用国企 + 下游民企",
            "role_in_proof": "T5 混合分工端 (对比 W08)",
            "cfg": dict(
                base_kw,
                scenario_name="W09_hybrid_soe_priv",
                upstream_ownership="soe",
                downstream_ownership="private",
                n_upstream_firms=1,
                n_downstream_firms=3,
                upstream_fixed_cost=Decimal("520.00"),
                upstream_public_utility_pricing=True,
                soe_efficiency_factor=Decimal("0.8800"),
            ),
        },
        {
            "world_id": "W10",
            "title_zh": "坎蒂隆定向放水 (高净值账户持续注资)",
            "role_in_proof": "T6 资产通胀与贫富分化 (对比 W01)",
            "cfg": dict(
                base_kw,
                scenario_name="W10_cantillon_rich",
                policy_rate=Decimal("0.0200"),
                liquidity_injection_to_rich=Decimal("1800.00"),
            ),
        },
    ]


def _run_one_deepseek_world(
    spec: dict[str, Any],
    *,
    person_workers: int = 5,
    model: str = "deepseek-chat",
    base_url: str | None = None,
    api_key: str | None = None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    cfg = MacroLabConfig(**spec["cfg"])
    brain = DeepSeekOSDKPersonBrain(model=model, base_url=base_url, api_key=api_key)
    try:
        rep = VirtualSocietyV3(cfg, person_brain=brain, person_decision_workers=person_workers).run()
        # Capture final balances from last period OSDK runtime
        total_hours = float(sum(m.total_labor_hours for m in rep.periods))
        total_cons_q = float(sum(m.total_consumption_qty for m in rep.periods))
        total_cons_spend = float(sum(m.total_consumption_spend for m in rep.periods))
        # Also compute post-shock averages (periods 3..6) for shock scenarios
        post_p = rep.periods[2:] if len(rep.periods) >= 3 else rep.periods
        post_avg_gdp = round(sum(float(m.real_gdp) for m in post_p) / len(post_p), 2)
        post_avg_v = round(sum(float(m.money_velocity) for m in post_p) / len(post_p), 4)
        return {
            "world_id": spec["world_id"],
            "title_zh": spec["title_zh"],
            "role_in_proof": spec["role_in_proof"],
            "elapsed_seconds": round(time.perf_counter() - t0, 2),
            "all_sfc_ok": rep.all_sfc_invariants_exact_zero,
            "max_conservation_error": str(rep.max_conservation_error),
            "person_osdk_balance_sheet_drift": str(brain.last_balance_sheet_drift),
            "avg_real_gdp": float(rep.avg_real_gdp),
            "post_shock_avg_gdp": post_avg_gdp,
            "final_real_gdp": float(rep.final_real_gdp),
            "avg_cpi": float(rep.avg_cpi),
            "final_cpi": float(rep.final_cpi),
            "cumulative_cpi_inflation": float(rep.cumulative_cpi_inflation),
            "avg_ppi": float(rep.avg_ppi),
            "total_cumulative_capex": float(rep.total_cumulative_capex),
            "final_m2": float(rep.final_m2),
            "avg_money_velocity": float(rep.avg_money_velocity),
            "post_shock_avg_v": post_avg_v,
            "total_labor_hours": round(total_hours, 1),
            "avg_labor_participation": float(rep.avg_labor_participation),
            "total_consumption_qty": round(total_cons_q, 2),
            "total_consumption_spend": round(total_cons_spend, 2),
            "final_equity_index": float(rep.final_equity_index),
            "equity_to_cpi_ratio": float(rep.equity_to_cpi_ratio),
            "final_gini": float(rep.final_gini),
            "deepseek_telemetry": {
                "model": brain.model,
                "llm_calls": brain.llm_calls,
                "llm_fallbacks": brain.llm_fallbacks,
                "osdk_actions_committed": brain.osdk_actions_committed,
                "osdk_rejections_caught": brain.osdk_rejections_caught,
                "voluntary_resignations": brain.voluntary_resignations,
                "expectation_updates": brain.expectation_updates,
                "equity_buy_signals": brain.equity_buy_signals,
                "equity_sell_signals": brain.equity_sell_signals,
                "sample_rationales": brain.sample_rationales[:10],
            },
            "series": [
                {
                    "p": m.period,
                    "rgdp": float(m.real_gdp),
                    "cpi": float(m.cpi),
                    "v": float(m.money_velocity),
                    "m2": float(m.m2_money_supply),
                    "eq": float(m.equity_price_index),
                    "gini": float(m.gini_net_worth),
                    "hrs": float(m.total_labor_hours),
                }
                for m in rep.periods
            ],
        }
    finally:
        brain.close()


def run_10_deepseek_macro_worlds(
    *,
    world_workers: int = 5,
    person_workers: int = 4,
    model: str = "deepseek-chat",
    base_url: str | None = None,
    api_key: str | None = None,
    provider_label: str | None = None,
    merge_into_results_json: str | Path | None = None,
    result_key: str = "deepseek_10_worlds",
) -> dict[str, Any]:
    """Execute 10 live LLM NaturalPersonRole OSDK macro worlds in parallel."""
    t0 = time.perf_counter()
    specs = _build_10_worlds_spec()
    with ThreadPoolExecutor(max_workers=max(1, min(world_workers, len(specs)))) as pool:
        futs = [
            pool.submit(
                _run_one_deepseek_world,
                sp,
                person_workers=person_workers,
                model=model,
                base_url=base_url,
                api_key=api_key,
            )
            for sp in specs
        ]
        worlds = [f.result() for f in futs]

    elapsed = round(time.perf_counter() - t0, 2)
    by_id = {w["world_id"]: w for w in worlds}
    w01, w02, w03, w04, w05, w06, w07, w08, w09, w10 = (by_id[f"W{i:02d}"] for i in range(1, 11))

    # Honest evaluation of each macroeconomic law under REAL DeepSeek open teleology!
    verdicts = [
        {
            "id": "T1",
            "name_zh": "货币传导与利率铁律 (W01 2% vs W02 16%)",
            "passed": bool(w01["total_cumulative_capex"] > w02["total_cumulative_capex"] and w01["final_m2"] > w02["final_m2"]),
            "evidence_zh": f"低利率 CapEx={w01['total_cumulative_capex']:.0f} / M2={w01['final_m2']:.0f} vs 高利率 CapEx={w02['total_cumulative_capex']:.0f} / M2={w02['final_m2']:.0f}",
        },
        {
            "id": "T2a",
            "name_zh": "费雪固定金本位生产率通缩 (W03)",
            "passed": bool(w03["cumulative_cpi_inflation"] < 0.0),
            "evidence_zh": f"累计 CPI 通胀率 = {w03['cumulative_cpi_inflation']*100:+.1f}%（末期 CPI={w03['final_cpi']:.2f}）",
        },
        {
            "id": "T2b",
            "name_zh": "DeepSeek 动物精神通缩恐慌螺旋 (W04 vs W01)",
            "passed": bool(w04["post_shock_avg_gdp"] < w01["post_shock_avg_gdp"] and w04["post_shock_avg_v"] < w01["post_shock_avg_v"]),
            "evidence_zh": f"冲击后均期 GDP {w04['post_shock_avg_gdp']:.0f} vs 平稳 {w01['post_shock_avg_gdp']:.0f}；货币速度 V {w04['post_shock_avg_v']:.4f} vs {w01['post_shock_avg_v']:.4f}",
        },
        {
            "id": "T2c",
            "name_zh": "逆周期底层定向财政救助 (W05 vs W04)",
            "passed": bool(w05["post_shock_avg_gdp"] > w04["post_shock_avg_gdp"]),
            "evidence_zh": f"定向救助后均期 GDP {w05['post_shock_avg_gdp']:.0f} vs 无救助螺旋 {w04['post_shock_avg_gdp']:.0f}（消费额 {w05['total_consumption_spend']:.0f} vs {w04['total_consumption_spend']:.0f}）",
        },
        {
            "id": "T3",
            "name_zh": "异质性边际消费倾向 HANK (W05 底层 40% vs W06 顶层 20%)",
            "passed": bool(
                w05["total_consumption_spend"] > w06["total_consumption_spend"]
                and w05["final_gini"] < w06["final_gini"]
            ),
            "evidence_zh": f"底层定向总消费 {w05['total_consumption_spend']:.0f}（GDP={w05['avg_real_gdp']:.0f}, Gini={w05['final_gini']:.3f}）vs 顶层减税总消费 {w06['total_consumption_spend']:.0f}（GDP={w06['avg_real_gdp']:.0f}, Gini={w06['final_gini']:.3f}）",
        },
        {
            "id": "T4",
            "name_zh": "福利公平—效率前沿 Mirrlees/Saez (W07 高税UBI vs W01)",
            "passed": bool(w07["total_labor_hours"] < w01["total_labor_hours"] and w07["final_gini"] < w01["final_gini"]),
            "evidence_zh": f"高税UBI 总工时 {w07['total_labor_hours']:.0f}h（参与率 {w07['avg_labor_participation']*100:.1f}%, 主动辞职 {w07['deepseek_telemetry']['voluntary_resignations']} 人, Gini={w07['final_gini']:.3f}）vs 基准 {w01['total_labor_hours']:.0f}h（Gini={w01['final_gini']:.3f}）",
        },
        {
            "id": "T5",
            "name_zh": "自然垄断与混合分工 (W09 上游公用国企+下游民企 vs W08 全私营垄断)",
            "passed": bool(w09["avg_ppi"] < w08["avg_ppi"] and w09["avg_real_gdp"] > w08["avg_real_gdp"]),
            "evidence_zh": f"混合制均 PPI={w09['avg_ppi']:.2f} / 均 GDP={w09['avg_real_gdp']:.0f} vs 私有垄断均 PPI={w08['avg_ppi']:.2f} / 均 GDP={w08['avg_real_gdp']:.0f}",
        },
        {
            "id": "T6",
            "name_zh": "坎蒂隆效应：资产通胀与贫富分化 (W10 定向放水 vs W01)",
            "passed": bool(w10["final_equity_index"] > w01["final_equity_index"] and w10["final_gini"] > w01["final_gini"]),
            "evidence_zh": f"放水宇宙股指 {w10['final_equity_index']:.2f}（看多买入信号 {w10['deepseek_telemetry']['equity_buy_signals']} 次, Gini={w10['final_gini']:.3f}）vs 基准股指 {w01['final_equity_index']:.2f}（Gini={w01['final_gini']:.3f}）",
        },
    ]

    total_llm = sum(w["deepseek_telemetry"]["llm_calls"] for w in worlds)
    total_fb = sum(w["deepseek_telemetry"]["llm_fallbacks"] for w in worlds)
    total_osdk = sum(w["deepseek_telemetry"]["osdk_actions_committed"] for w in worlds)
    total_resign = sum(w["deepseek_telemetry"]["voluntary_resignations"] for w in worlds)
    total_exp_upd = sum(w["deepseek_telemetry"]["expectation_updates"] for w in worlds)
    sfc_ok_count = sum(1 for w in worlds if w["all_sfc_ok"] and w["max_conservation_error"] == "0.00")
    person_osdk_ok_count = sum(1 for w in worlds if w.get("person_osdk_balance_sheet_drift") == "0.00")
    total_buy_signals = sum(w["deepseek_telemetry"]["equity_buy_signals"] for w in worlds)
    total_sell_signals = sum(w["deepseek_telemetry"]["equity_sell_signals"] for w in worlds)
    total_rejections = sum(w["deepseek_telemetry"]["osdk_rejections_caught"] for w in worlds)

    report = {
        "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "provider_label": provider_label or model,
        "model": model,
        "elapsed_seconds": elapsed,
        "total_worlds": len(worlds),
        "sfc_exact_zero_passed": sfc_ok_count,
        "person_osdk_exact_zero_passed": person_osdk_ok_count,
        "total_deepseek_llm_calls": total_llm,
        "total_llm_fallbacks": total_fb,
        "total_osdk_actions_committed": total_osdk,
        "total_osdk_rejections_caught": total_rejections,
        "total_voluntary_resignations": total_resign,
        "total_expectation_updates": total_exp_upd,
        "total_equity_buy_signals": total_buy_signals,
        "total_equity_sell_signals": total_sell_signals,
        "theorems_passed": sum(1 for v in verdicts if v["passed"]),
        "theorems_total": len(verdicts),
        "verdicts": verdicts,
        "worlds": worlds,
    }

    if merge_into_results_json is not None:
        p = Path(merge_into_results_json)
        data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
        data[result_key] = report
        cmp_list = list(data.get("llm_10_worlds_comparison") or [])
        cmp_list = [x for x in cmp_list if x.get("model") != model]
        cmp_list.append(report)
        data["llm_10_worlds_comparison"] = cmp_list
        p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    return report


__all__ = ["run_10_deepseek_macro_worlds"]
