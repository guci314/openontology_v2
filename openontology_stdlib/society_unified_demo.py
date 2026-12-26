"""Unified v2 × v3 Virtual Society Showcase Runner (RFC-0009).

Runs 3 contrasting declarative ``SocietyCharter`` constitutions through the SINGLE
unified engine combining:
* **Declarative Institutions (v2)**: ``SocietyCharter``, ``SectorOwnershipRule``,
  ``EnforcementPolicy``, all 5 Ostrom ``ADICOClause`` rules (progressive CIT, CapEx R&D
  tax credit, antitrust windfall surtax, repeat-offender license revocation, counter-
  cyclical rescue trigger), and 5D ``evaluate_macro_sustainability`` gradient evaluation;
* **4 Real China Public Authority Ontologies (SIGN_OFF)**: live isolated SQLite
  ``OntologyRuntime`` instances for ``cn_aic_samr`` (市监), ``cn_tax_authority`` (税务),
  ``cn_clearing_settlement`` (清算), and ``cn_arbitration`` (仲裁);
* **Endogenous Macro-Finance & Open Teleology (v3)**: Stock-Flow Consistent M2 banking,
  call-auction equity exchange, public-goods TFP, and ``NaturalPersonRole`` OSDK agents
  (pluggable between fast ``BoundedRationalityPersonBrain`` and live DeepSeek/Claude/GPT).
"""

from __future__ import annotations

from decimal import Decimal
import json
from pathlib import Path
import time
from typing import Any

from openontology.federation import (
    ADICOClause,
    EnforcementPolicy,
    MonetaryPolicyRule,
    SectorOwnershipRule,
    SocietyCharter,
    WelfarePolicyRule,
)
from .macro_lab_v3 import MacroLabConfig, VirtualSocietyV3
from .person_pool import DeepSeekOSDKPersonBrain


def build_unified_charters() -> list[dict[str, Any]]:
    """Build 3 contrasting declarative ``SocietyCharter`` regimes for unified v2 × v3 comparison."""
    charter_laissez_faire = SocietyCharter(
        charter_id="charter_laissez_faire",
        title="体制 A · 自由放任无监管宪章（弱执法 · 无反垄断 · 无救助）",
        description="全私营上游自然垄断，稽查率为 0%，无反垄断暴利税、无累犯吊销、无财政救助。",
        state_ownership_bps=0,
        sector_ownership=(
            SectorOwnershipRule(
                sector="upstream",
                state_ownership_bps=0,
                entry_mode="state_monopoly",  # 1 dominant private natural monopolist
                public_utility_pricing=False,
            ),
            SectorOwnershipRule(
                sector="downstream",
                state_ownership_bps=0,
                entry_mode="open_competition",
            ),
        ),
        cit_rate=Decimal("0.1500"),
        personal_income_tax_rate=Decimal("0.1500"),
        min_dividend_payout_ratio=Decimal("0.50"),
        monetary=MonetaryPolicyRule(
            regime="ENDOGENOUS_CREDIT",
            policy_rate=Decimal("0.0300"),
            enable_qe_backstop=False,
        ),
        welfare=WelfarePolicyRule(
            regime="NONE",
            budget_per_period=Decimal("0.00"),
            public_goods_budget_share=Decimal("0.2000"),
            allow_deficit_bonds=False,
        ),
        enforcement=EnforcementPolicy(
            audit_probability=Decimal("0.00"),
            penalty_multiplier=Decimal("0.50"),
            sanction_blocks_trading=False,
            allow_compulsory_levy=False,
        ),
        adico_clauses=(),
        max_hhi_threshold=Decimal("0.65"),
        min_tax_compliance_rate=Decimal("0.85"),
    )

    charter_rule_of_law = SocietyCharter(
        charter_id="charter_rule_of_law_hybrid",
        title="体制 B · 现代法治混合宪章（公用上游 + 五维 ADICO + 四威权强执法）",
        description=(
            "上游公用国企平抑成本 + 下游民企自由竞争；启用累进税、研发技改抵免、反垄断暴利税、"
            "二次逃税吊销执照与反通缩自动救助 5 项声明式 ADICO 法条，全程联动工商/税务/清算/仲裁四机关。"
        ),
        state_ownership_bps=0,
        sector_ownership=(
            SectorOwnershipRule(
                sector="upstream",
                state_ownership_bps=10000,
                entry_mode="state_monopoly",
                min_dividend_payout_ratio=Decimal("0.60"),
                public_utility_pricing=True,
            ),
            SectorOwnershipRule(
                sector="downstream",
                state_ownership_bps=0,
                entry_mode="open_competition",
                min_dividend_payout_ratio=Decimal("0.50"),
                public_utility_pricing=False,
            ),
        ),
        soe_efficiency_factor=Decimal("0.9000"),
        cit_rate=Decimal("0.1800"),
        personal_income_tax_rate=Decimal("0.1800"),
        min_dividend_payout_ratio=Decimal("0.50"),
        monetary=MonetaryPolicyRule(
            regime="TAYLOR_QE",
            policy_rate=Decimal("0.0250"),
            enable_qe_backstop=True,
        ),
        welfare=WelfarePolicyRule(
            regime="MEANS_TESTED_WELFARE",
            budget_per_period=Decimal("900.00"),
            public_goods_budget_share=Decimal("0.4500"),
            allow_deficit_bonds=True,
        ),
        enforcement=EnforcementPolicy(
            audit_probability=Decimal("1.00"),
            penalty_multiplier=Decimal("1.50"),
            sanction_blocks_trading=True,
            allow_compulsory_levy=True,
        ),
        adico_clauses=(
            ADICOClause(
                clause_id="ADICO-CIT-PROG",
                title="高利润累进企业所得税",
                attributes="all_firms",
                deontic="MUST",
                aim="PROGRESSIVE_CIT_BRACKET",
                threshold=Decimal("150.00"),
                rate=Decimal("0.3200"),
                or_else="超额利润按 32% 边际税率申报缴纳",
            ),
            ADICOClause(
                clause_id="ADICO-CAPEX-CREDIT",
                title="实体产能研发技改税额抵免",
                attributes="all_firms",
                deontic="MAY",
                aim="CAPEX_TAX_CREDIT",
                threshold=Decimal("50.00"),
                rate=Decimal("0.2000"),
                or_else="符合条件的资本开支可抵免 20% 应纳企业所得税",
            ),
            ADICOClause(
                clause_id="ADICO-ANTITRUST-DN",
                title="下游市场支配地位反垄断暴利税",
                attributes="downstream",
                deontic="MUST_NOT",
                aim="ANTITRUST_WINDFALL_SURTAX",
                threshold=Decimal("0.4500"),
                consecutive_periods=2,
                rate=Decimal("0.0600"),
                or_else="市场监管局下达反垄断处罚并经清算中心强扣 6% 暴利税",
            ),
            ADICOClause(
                clause_id="ADICO-REPEAT-REVOKE",
                title="偷逃税累犯永久吊销营业执照",
                attributes="all_firms",
                deontic="MUST_NOT",
                aim="REPEAT_OFFENDER_REVOCATION",
                threshold=Decimal("2"),
                rate=Decimal("0.00"),
                or_else="累计查实逃税 2 次，由市场监管局永久吊销营业执照并认定税务非正常户",
            ),
            ADICOClause(
                clause_id="ADICO-COUNTER-RESCUE",
                title="通缩期逆周期自动财政救助",
                attributes="all_firms",
                deontic="MUST",
                aim="COUNTER_CYCLICAL_RESCUE_TRIGGER",
                threshold=Decimal("-0.0100"),
                rate=Decimal("0.5000"),
                or_else="CPI 环比跌幅超 1% 自动向底层 40% 追加 50% 救助预算",
            ),
        ),
        max_hhi_threshold=Decimal("0.75"),
        min_tax_compliance_rate=Decimal("0.85"),
    )

    charter_antitrust_welfare = SocietyCharter(
        charter_id="charter_antitrust_welfare",
        title="体制 C · 强反垄断强福利宪章（私营上游严管 · 暴利重税 · 底层强兜底）",
        description=(
            "允许私营企业经营上游基础设施，但通过声明式 ADICO 反垄断暴利税（10%）+ 高累进税（38%）"
            "+ 强执法稽查对垄断租金再分配，定向反哺底层 40% 与公共基建。"
        ),
        state_ownership_bps=0,
        sector_ownership=(
            SectorOwnershipRule(
                sector="upstream",
                state_ownership_bps=0,
                entry_mode="state_monopoly",
                public_utility_pricing=False,
            ),
            SectorOwnershipRule(
                sector="downstream",
                state_ownership_bps=0,
                entry_mode="open_competition",
            ),
        ),
        cit_rate=Decimal("0.2200"),
        personal_income_tax_rate=Decimal("0.2200"),
        min_dividend_payout_ratio=Decimal("0.55"),
        monetary=MonetaryPolicyRule(
            regime="TAYLOR_QE",
            policy_rate=Decimal("0.0250"),
            enable_qe_backstop=True,
        ),
        welfare=WelfarePolicyRule(
            regime="MEANS_TESTED_WELFARE",
            budget_per_period=Decimal("1400.00"),
            public_goods_budget_share=Decimal("0.5000"),
            allow_deficit_bonds=True,
        ),
        enforcement=EnforcementPolicy(
            audit_probability=Decimal("1.00"),
            penalty_multiplier=Decimal("2.00"),
            sanction_blocks_trading=True,
            allow_compulsory_levy=True,
        ),
        adico_clauses=(
            ADICOClause(
                clause_id="ADICO-CIT-HIGH",
                title="高利润累进企业所得税",
                attributes="all_firms",
                deontic="MUST",
                aim="PROGRESSIVE_CIT_BRACKET",
                threshold=Decimal("120.00"),
                rate=Decimal("0.3800"),
                or_else="高额利润适用 38% 累进税率",
            ),
            ADICOClause(
                clause_id="ADICO-ANTITRUST-UP",
                title="上游私有自然垄断反垄断暴利税",
                attributes="upstream",
                deontic="MUST_NOT",
                aim="ANTITRUST_WINDFALL_SURTAX",
                threshold=Decimal("0.6500"),
                consecutive_periods=2,
                rate=Decimal("0.1000"),
                or_else="上游份额持续超 65% 由市监局处罚并经清算中心强扣 10% 暴利税",
            ),
            ADICOClause(
                clause_id="ADICO-REPEAT-REVOKE",
                title="偷逃税累犯永久吊销营业执照",
                attributes="all_firms",
                deontic="MUST_NOT",
                aim="REPEAT_OFFENDER_REVOCATION",
                threshold=Decimal("2"),
                rate=Decimal("0.00"),
                or_else="累计查实逃税 2 次永久吊销营业执照",
            ),
            ADICOClause(
                clause_id="ADICO-COUNTER-RESCUE",
                title="通缩期逆周期自动财政救助",
                attributes="all_firms",
                deontic="MUST",
                aim="COUNTER_CYCLICAL_RESCUE_TRIGGER",
                threshold=Decimal("-0.0100"),
                rate=Decimal("0.5000"),
                or_else="CPI 跌破 -1% 自动追加 50% 定向救助",
            ),
        ),
        max_hhi_threshold=Decimal("0.75"),
        min_tax_compliance_rate=Decimal("0.85"),
    )

    return [
        {
            "regime_id": "R1_LAISSEZ_FAIRE",
            "charter": charter_laissez_faire,
            "overrides": dict(
                periods=6,
                n_persons=10,
                seed=42,
                n_downstream_firms=3,
                upstream_fixed_cost=Decimal("420.00"),
                downstream_fixed_cost=Decimal("40.00"),
                firm_tax_compliance_map={"firm:up_0": Decimal("0.30"), "firm:dn_1": Decimal("0.30")},
                enable_cn_authorities=True,
                expectation_shock_period=3,
                expectation_shock_delta=Decimal("-0.0800"),
            ),
        },
        {
            "regime_id": "R2_RULE_OF_LAW_HYBRID",
            "charter": charter_rule_of_law,
            "overrides": dict(
                periods=6,
                n_persons=10,
                seed=42,
                n_downstream_firms=3,
                upstream_fixed_cost=Decimal("420.00"),
                downstream_fixed_cost=Decimal("40.00"),
                firm_tax_compliance_map={"firm:dn_1": Decimal("0.30")},
                corporate_default_shock_period=5,
                enable_cn_authorities=True,
                expectation_shock_period=3,
                expectation_shock_delta=Decimal("-0.0800"),
            ),
        },
        {
            "regime_id": "R3_ANTITRUST_WELFARE",
            "charter": charter_antitrust_welfare,
            "overrides": dict(
                periods=6,
                n_persons=10,
                seed=42,
                n_downstream_firms=3,
                upstream_fixed_cost=Decimal("420.00"),
                downstream_fixed_cost=Decimal("40.00"),
                firm_tax_compliance_map={"firm:dn_1": Decimal("0.30")},
                enable_cn_authorities=True,
                expectation_shock_period=3,
                expectation_shock_delta=Decimal("-0.0800"),
            ),
        },
    ]


def run_unified_society_showcase(
    *,
    use_live_llm: bool = True,
    model: str = "deepseek-chat",
    base_url: str | None = None,
    api_key: str | None = None,
    person_workers: int = 5,
    merge_into_results_json: str | Path | None = None,
) -> dict[str, Any]:
    """Run all 3 unified v2 × v3 institutional regimes with 4 live CN authorities & optional live LLM."""
    t0 = time.perf_counter()
    specs = build_unified_charters()
    regime_results: list[dict[str, Any]] = []

    for sp in specs:
        t_r = time.perf_counter()
        charter: SocietyCharter = sp["charter"]
        cfg = MacroLabConfig.from_charter(charter, **sp["overrides"])
        brain = (
            DeepSeekOSDKPersonBrain(model=model, base_url=base_url, api_key=api_key)
            if use_live_llm
            else None
        )
        try:
            rep = VirtualSocietyV3(
                cfg,
                person_brain=brain,
                person_decision_workers=(person_workers if use_live_llm else 1),
            ).run()
            auth = rep.authority_audit_summary or {}
            sust = rep.macro_sustainability or {}
            entry: dict[str, Any] = {
                "regime_id": sp["regime_id"],
                "charter_id": charter.charter_id,
                "title_zh": charter.title,
                "description_zh": charter.description,
                "adico_clause_count": len(charter.adico_clauses),
                "elapsed_seconds": round(time.perf_counter() - t_r, 2),
                "all_sfc_ok": rep.all_sfc_invariants_exact_zero,
                "max_conservation_error": str(rep.max_conservation_error),
                "person_osdk_balance_sheet_drift": str(brain.last_balance_sheet_drift) if brain is not None else "0.00",
                "avg_real_gdp": float(rep.avg_real_gdp),
                "final_real_gdp": float(rep.final_real_gdp),
                "avg_ppi": float(rep.avg_ppi),
                "final_cpi": float(rep.final_cpi),
                "total_cumulative_capex": float(rep.total_cumulative_capex),
                "final_m2": float(rep.final_m2),
                "final_gini": float(rep.final_gini),
                "final_bottom20_survival_rate": float(rep.final_bottom20_survival_rate),
                "total_bankruptcies": rep.total_bankruptcies,
                "adico_events_count": len(rep.adico_events),
                "adico_events": rep.adico_events[:25],
                "authority_audit_summary": auth,
                "macro_sustainability": sust,
                "llm_telemetry": (
                    {
                        "model": brain.model,
                        "llm_calls": brain.llm_calls,
                        "llm_fallbacks": brain.llm_fallbacks,
                        "osdk_actions_committed": brain.osdk_actions_committed,
                        "expectation_updates": brain.expectation_updates,
                        "voluntary_resignations": brain.voluntary_resignations,
                        "equity_buy_signals": brain.equity_buy_signals,
                        "equity_sell_signals": brain.equity_sell_signals,
                        "sample_rationales": brain.sample_rationales[:4],
                    }
                    if brain is not None
                    else None
                ),
            }
            regime_results.append(entry)
        finally:
            if brain is not None:
                brain.close()

    total_auth_actions = sum(
        r["authority_audit_summary"].get("total_authority_osdk_actions", 0) for r in regime_results
    )
    total_adico_events = sum(r["adico_events_count"] for r in regime_results)
    total_llm_calls = sum((r["llm_telemetry"]["llm_calls"] if r["llm_telemetry"] else 0) for r in regime_results)
    total_llm_fallbacks = sum((r["llm_telemetry"]["llm_fallbacks"] if r["llm_telemetry"] else 0) for r in regime_results)

    report = {
        "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "use_live_llm": use_live_llm,
        "model": model if use_live_llm else "BoundedRationalityPersonBrain",
        "elapsed_seconds": round(time.perf_counter() - t0, 2),
        "total_regimes": len(regime_results),
        "sfc_exact_zero_passed": sum(1 for r in regime_results if r["all_sfc_ok"] and r["max_conservation_error"] == "0.00"),
        "total_authority_osdk_actions": total_auth_actions,
        "total_adico_events_fired": total_adico_events,
        "total_llm_calls": total_llm_calls,
        "total_llm_fallbacks": total_llm_fallbacks,
        "regimes": regime_results,
    }

    if merge_into_results_json is not None:
        p = Path(merge_into_results_json)
        data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
        data["unified_v2_v3_society"] = report
        p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    return report


__all__ = ["build_unified_charters", "run_unified_society_showcase"]
