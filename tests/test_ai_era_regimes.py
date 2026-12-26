"""Deterministic tests for AI-Era Four-Regime Comparative Economic Simulation."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from openontology_stdlib.ai_era_regimes import (
    AIEraConfig,
    AIEraSimulator,
    run_ai_era_live_llm_probe,
    run_ai_era_phase_scan,
)
from openontology_stdlib.macro_observatory_v3 import render_macro_observatory_html


def test_all_four_regimes_exact_zero_financial_and_physical_conservation() -> None:
    for regime in (
        "AI_LAISSEZ_FAIRE",
        "AI_TAX_DIVIDEND_MARKET",
        "DUAL_TRACK_UBS_MARKET",
        "PURE_NEED_COMMONS",
    ):
        for abundance in ("tight", "post_scarcity"):
            rep = AIEraSimulator(
                AIEraConfig(
                    regime=regime,  # type: ignore[arg-type]
                    ai_substitution_alpha=Decimal("0.92"),
                    abundance_level=abundance,  # type: ignore[arg-type]
                    periods=8,
                    seed=42,
                )
            ).run()
            assert rep.all_financial_exact_zero is True, f"{regime}/{abundance} fin err={rep.max_financial_error}"
            assert rep.all_physical_exact_zero is True, f"{regime}/{abundance} phys err={rep.max_physical_error}"
            assert rep.max_financial_error == "0.00"
            assert rep.max_physical_error == "0.00"


def test_ai_laissez_faire_pre_ai_healthy_then_high_ai_displacement_paradox() -> None:
    pre_ai = AIEraSimulator(
        AIEraConfig(
            regime="AI_LAISSEZ_FAIRE",
            ai_substitution_alpha=Decimal("0.15"),
            abundance_level="moderate",
            periods=10,
            seed=42,
        )
    ).run()
    high_ai = AIEraSimulator(
        AIEraConfig(
            regime="AI_LAISSEZ_FAIRE",
            ai_substitution_alpha=Decimal("0.95"),
            abundance_level="moderate",
            periods=10,
            seed=42,
        )
    ).run()

    # Pre-AI capitalism is healthy with 100% survival & low inequality
    assert pre_ai.bottom40_survival_pct == 100.0
    assert pre_ai.consumption_gini < 0.25
    # Under 95% AI substitution without redistribution, bottom-40% purchasing power collapses & Gini spikes
    assert high_ai.bottom40_survival_pct < 30.0
    assert high_ai.consumption_gini > pre_ai.consumption_gini + 0.25
    assert high_ai.final_tfp > pre_ai.final_tfp


def test_redistribution_and_dual_track_preserve_survival_and_zero_queues() -> None:
    lf = AIEraSimulator(
        AIEraConfig(regime="AI_LAISSEZ_FAIRE", ai_substitution_alpha=Decimal("0.95"), abundance_level="moderate")
    ).run()
    ubi = AIEraSimulator(
        AIEraConfig(regime="AI_TAX_DIVIDEND_MARKET", ai_substitution_alpha=Decimal("0.95"), abundance_level="moderate")
    ).run()
    dual = AIEraSimulator(
        AIEraConfig(regime="DUAL_TRACK_UBS_MARKET", ai_substitution_alpha=Decimal("0.95"), abundance_level="moderate")
    ).run()

    for r in (ubi, dual):
        assert r.bottom40_survival_pct == 100.0
        assert r.bottom40_satiation_pct == 100.0
        assert r.scarce_shortage_rate_pct == 0.0
        assert r.social_welfare_index > lf.social_welfare_index
        assert r.consumption_gini < lf.consumption_gini


def test_pure_need_commons_scarcity_queueing_vs_post_scarcity_phase_transition() -> None:
    # Under tight scarcity, PURE_NEED_COMMONS exhibits real queueing shortage & lags market+UBI in total welfare
    commons_tight = AIEraSimulator(
        AIEraConfig(regime="PURE_NEED_COMMONS", ai_substitution_alpha=Decimal("0.95"), abundance_level="tight")
    ).run()
    ubi_tight = AIEraSimulator(
        AIEraConfig(regime="AI_TAX_DIVIDEND_MARKET", ai_substitution_alpha=Decimal("0.95"), abundance_level="tight")
    ).run()
    assert commons_tight.scarce_shortage_rate_pct > 70.0
    assert commons_tight.social_welfare_index < ubi_tight.social_welfare_index

    # Under post-scarcity fusion-scale abundance + 95% AI, queueing drops sharply & commons overtakes on welfare/equality,
    # while private AI capitalism still leads on endogenous TFP growth (genuine Pareto tradeoff, no strawman!)
    commons_post = AIEraSimulator(
        AIEraConfig(regime="PURE_NEED_COMMONS", ai_substitution_alpha=Decimal("0.95"), abundance_level="post_scarcity")
    ).run()
    ubi_post = AIEraSimulator(
        AIEraConfig(regime="AI_TAX_DIVIDEND_MARKET", ai_substitution_alpha=Decimal("0.95"), abundance_level="post_scarcity")
    ).run()
    lf_post = AIEraSimulator(
        AIEraConfig(regime="AI_LAISSEZ_FAIRE", ai_substitution_alpha=Decimal("0.95"), abundance_level="post_scarcity")
    ).run()

    assert commons_post.scarce_shortage_rate_pct < 25.0
    assert commons_post.consumption_gini < 0.08
    assert commons_post.bottom40_welfare_index > ubi_post.bottom40_welfare_index
    assert commons_post.social_welfare_index > ubi_post.social_welfare_index
    assert lf_post.final_tfp > commons_post.final_tfp


def test_phase_scan_80_worlds_and_mocked_llm_probe(tmp_path: Path) -> None:
    scan = run_ai_era_phase_scan(periods=6, seed=7)
    assert scan["total_worlds"] == 80
    assert scan["financial_exact_zero_passed"] == 80
    assert scan["physical_exact_zero_passed"] == 80
    assert scan["max_financial_error"] == "0.00"
    assert scan["max_physical_error"] == "0.00"
    assert len(scan["phase_grid"]) == 20
    assert set(scan["spotlights"].keys()) == {"scarcity_high_ai", "moderate_high_ai", "post_scarcity_high_ai"}

    def _mock_caller(*, base_url: str, api_key: str, model: str, user_prompt: str) -> dict:
        is_commons = "各尽所能，按需分配" in user_prompt
        return {
            "rd_maintenance_hours": 24.0 if is_commons else 36.0,
            "basic_claim_ratio": 1.0,
            "scarce_claim_ratio": 1.15 if is_commons else 0.9,
            "institutional_trust": 7,
            "rationale_zh": f"测试模型 {model} 在当前制度下的模拟决策理由。",
            "fallback": False,
        }

    probe = run_ai_era_live_llm_probe(max_workers=4, caller=_mock_caller)
    assert probe["total_calls"] == 72
    assert probe["total_fallbacks"] == 0
    assert len(probe["models"]) == 3
    for m in probe["models"]:
        assert m["calls"] == 24
        assert m["fallbacks"] == 0
        assert set(m["by_world_regime"].keys()) == {"scarcity", "post_scarcity"}

    # Verify Observatory HTML renders cleanly with Section 8 payload
    minimal_payload = {
        "generated_at_utc": "2026-12-26T00:00:00Z",
        "elapsed_seconds": 0.5,
        "total_worlds_simulated": 80,
        "sfc_exact_zero_passed": 80,
        "sfc_exact_zero_rate_pct": 100.0,
        "global_max_conservation_error": "0.00",
        "osdk_sqlite_mirror": {"max_drift": "0.00", "fast_final_m2": "0", "osdk_final_m2": "0"},
        "theorems": [],
        "curves": {"t1_monetary_rate": [], "t4_welfare_frontier": [], "t7_barro_tax_curve": []},
        "heatmaps": {"t5_ownership": [], "t2_deflation_rescue": []},
        "trajectories": {},
        "ai_era_regimes": {"generated_at_utc": "2026-12-26T00:00:00Z", "phase_scan": scan, "llm_probe": probe},
    }
    out_html = render_macro_observatory_html(minimal_payload, tmp_path / "obs.html")
    text = out_html.read_text(encoding="utf-8")
    assert "ai-era-section" in text
    assert "PURE_NEED_COMMONS" in text
