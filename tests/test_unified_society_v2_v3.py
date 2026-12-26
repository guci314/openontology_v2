"""End-to-End Verification Suite for Unified v2 × v3 Virtual Society (RFC-0009).

Verifies:
1. ``SocietyCharter`` unified macro rules (``MonetaryPolicyRule``, ``WelfarePolicyRule``,
   ``COUNTER_CYCLICAL_RESCUE_TRIGGER``) compile cleanly via ``MacroLabConfig.from_charter``.
2. ``ChinaPublicAuthorityFederation`` mounts ALL FOUR ``SIGN_OFF`` China Public Authority
   ontologies (``cn_aic_samr``, ``cn_tax_authority``, ``cn_clearing_settlement``,
   ``cn_arbitration``) into isolated SQLite ``OntologyRuntime``s with strict SoD, real-name
   WorkItem receipts, GB 32100 USCC verification, judicial freeze/debit, commercial default
   arbitration, and irreversible license revocation.
3. Full unified v2 × v3 3-charter showcase (Laissez-Faire vs Rule-of-Law Hybrid vs
   Antitrust Welfare) executes with exact ``0.00`` L0 SFC conservation, real declarative
   ADICO enforcement, real 4-authority OSDK ledgers, and 5D ``evaluate_macro_sustainability``
   institutional gradient attribution.
"""

from __future__ import annotations

from decimal import Decimal

from openontology.federation import (
    ADICOClause,
    EnforcementPolicy,
    MonetaryPolicyRule,
    SectorOwnershipRule,
    SocietyCharter,
    WelfarePolicyRule,
    evaluate_adico_counter_cyclical_rescue,
)
from openontology_stdlib.cn_authority_federation import ChinaPublicAuthorityFederation
from openontology_stdlib.macro_lab_v3 import MacroLabConfig
from openontology_stdlib.society_unified_demo import run_unified_society_showcase


def test_society_charter_from_charter_and_counter_cyclical_adico() -> None:
    charter = SocietyCharter(
        charter_id="unit_unified_charter",
        sector_ownership=(
            SectorOwnershipRule(
                sector="upstream",
                state_ownership_bps=10000,
                entry_mode="state_monopoly",
                public_utility_pricing=True,
                min_dividend_payout_ratio=Decimal("0.65"),
            ),
            SectorOwnershipRule(sector="downstream", state_ownership_bps=0, entry_mode="open_competition"),
        ),
        cit_rate=Decimal("0.2000"),
        personal_income_tax_rate=Decimal("0.1600"),
        monetary=MonetaryPolicyRule(
            regime="TAYLOR_QE",
            policy_rate=Decimal("0.0250"),
            enable_qe_backstop=True,
        ),
        welfare=WelfarePolicyRule(
            regime="MEANS_TESTED_WELFARE",
            budget_per_period=Decimal("800.00"),
            public_goods_budget_share=Decimal("0.5000"),
        ),
        enforcement=EnforcementPolicy(audit_probability=Decimal("0.90"), penalty_multiplier=Decimal("2.00")),
        adico_clauses=(
            ADICOClause(
                clause_id="RESCUE-DEFL",
                aim="COUNTER_CYCLICAL_RESCUE_TRIGGER",
                threshold=Decimal("-0.0150"),
                rate=Decimal("0.5000"),
            ),
        ),
    )

    cfg = MacroLabConfig.from_charter(charter, periods=8, n_persons=12)
    assert cfg.charter is charter
    assert cfg.monetary_regime == "TAYLOR_QE"
    assert cfg.enable_qe_backstop is True
    assert cfg.upstream_ownership == "soe"
    assert cfg.downstream_ownership == "private"
    assert cfg.upstream_public_utility_pricing is True
    assert cfg.n_upstream_firms == 1
    assert cfg.tax_rate == Decimal("0.1600")
    assert cfg.welfare_budget_per_period == Decimal("800.00")

    extra_calm, evs_calm = evaluate_adico_counter_cyclical_rescue(
        charter,
        period=1,
        cpi_inflation=Decimal("0.0100"),
        unemployment_rate=Decimal("0.0400"),
        base_welfare_budget=Decimal("800.00"),
    )
    assert extra_calm == Decimal("0.00") and evs_calm == []

    extra_defl, evs_defl = evaluate_adico_counter_cyclical_rescue(
        charter,
        period=3,
        cpi_inflation=Decimal("-0.0300"),
        unemployment_rate=Decimal("0.0800"),
        base_welfare_budget=Decimal("800.00"),
    )
    assert extra_defl == Decimal("400.00")
    assert len(evs_defl) == 1 and evs_defl[0].clause_id == "RESCUE-DEFL"


def test_four_cn_authorities_federation_end_to_end_lifecycle() -> None:
    fed = ChinaPublicAuthorityFederation()
    try:
        fed.bootstrap_public_institutions()
        rec_up = fed.onboard_enterprise(
            firm_id="firm:up_0",
            company_name="测试上游能源有限公司",
            registered_capital=Decimal("5000.00"),
            opening_balance=Decimal("2000.00"),
        )
        rec_dn = fed.onboard_enterprise(
            firm_id="firm:dn_0",
            company_name="测试下游制造有限公司",
            registered_capital=Decimal("2000.00"),
            opening_balance=Decimal("1500.00"),
        )
        assert len(rec_up.uscc) == 18 and len(rec_dn.uscc) == 18
        assert fed.verify_enterprise_standing("firm:up_0")["active"] is True

        fed.record_cit_filing(firm_id="firm:up_0", period=1, paid_tax=Decimal("150.00"), effective_rate=Decimal("0.20"))
        fed.enforce_tax_evasion_audit(
            firm_id="firm:dn_0",
            period=1,
            verified_tax_due=Decimal("200.00"),
            declared_tax_paid=Decimal("60.00"),
            penalty_multiplier=Decimal("1.50"),
            levy_amount=Decimal("350.00"),
            reason="查实少报企业所得税",
        )
        fed.enforce_antitrust_penalty(
            firm_id="firm:up_0",
            period=2,
            surtax_amount=Decimal("220.00"),
            summary="上游垄断暴利税处罚",
        )
        fed.adjudicate_corporate_default_arbitration(
            firm_id="firm:dn_0",
            period=3,
            disputed_amount=Decimal("600.00"),
            recovery_amount=Decimal("400.00"),
        )
        fed.revoke_repeat_offender_license(
            firm_id="firm:dn_0",
            period=4,
            reason="偷逃税累犯吊销执照",
        )

        s = fed.summary()
        assert s["total_authority_osdk_actions"] >= 50
        assert all(v > 0 for v in s["osdk_actions_by_authority"].values())
        assert s["samr_licenses_revoked"] == ["firm:dn_0"]
        assert s["arbitration_awards_issued"] == 1
        assert s["tax_audits_enforced"] == 1
        assert s["clearing_judicial_debits"] == 3
        st_dn = fed.verify_enterprise_standing("firm:dn_0")
        assert st_dn["standing"] == "revoked" and st_dn["active"] is False
    finally:
        fed.close()


def test_unified_v2_v3_three_regimes_exact_zero_sfc_and_authority_enforcement() -> None:
    rep = run_unified_society_showcase(use_live_llm=False)
    assert rep["total_regimes"] == 3
    assert rep["sfc_exact_zero_passed"] == 3
    assert rep["total_authority_osdk_actions"] >= 80
    assert rep["total_adico_events_fired"] > 0

    by_id = {r["regime_id"]: r for r in rep["regimes"]}
    r1 = by_id["R1_LAISSEZ_FAIRE"]
    r2 = by_id["R2_RULE_OF_LAW_HYBRID"]
    r3 = by_id["R3_ANTITRUST_WELFARE"]

    # Every regime must maintain exact 0.00 L0 SFC conservation
    for r in (r1, r2, r3):
        assert r["all_sfc_ok"] is True
        assert r["max_conservation_error"] == "0.00"
        assert r["authority_audit_summary"]["enterprises_registered"] >= 4

    # R1 Laissez-Faire: zero ADICO clauses, zero audits, tax evasion & monopoly HHI caught by L_macro
    assert r1["adico_events_count"] == 0
    assert r1["authority_audit_summary"]["tax_audits_enforced"] == 0
    assert r1["authority_audit_summary"]["samr_licenses_revoked"] == []
    r1_codes = {i["code"] for i in r1["macro_sustainability"]["issues"]}
    assert "MONOPOLY_HHI_CONCENTRATION" in r1_codes
    assert "WEAK_ENFORCEMENT_TAX_EVASION" in r1_codes

    # R2 Rule-of-Law Hybrid: ALL 5 ADICO clause kinds + 4 CN authorities + irreversible license revocation + arbitration!
    r2_aims = {ev["aim"] for ev in r2["adico_events"]}
    assert {
        "PROGRESSIVE_CIT_BRACKET",
        "CAPEX_TAX_CREDIT",
        "ANTITRUST_WINDFALL_SURTAX",
        "REPEAT_OFFENDER_REVOCATION",
        "COUNTER_CYCLICAL_RESCUE_TRIGGER",
    }.issubset(r2_aims)
    assert r2["authority_audit_summary"]["tax_audits_enforced"] >= 2
    assert r2["authority_audit_summary"]["samr_licenses_revoked"] == ["firm:dn_1"]
    assert r2["authority_audit_summary"]["arbitration_awards_issued"] >= 1
    assert r2["authority_audit_summary"]["clearing_judicial_debits"] >= 2
    r2_dn1 = next(x for x in r2["authority_audit_summary"]["enterprise_standings"] if x["firm_id"] == "firm:dn_1")
    assert r2_dn1["standing"] == "revoked" and r2_dn1["active"] is False

    # R3 Antitrust Welfare: upstream monopolist hit by ANTITRUST_WINDFALL_SURTAX + firm:dn_1 revoked + lower Gini
    r3_aims = {ev["aim"] for ev in r3["adico_events"]}
    assert "ANTITRUST_WINDFALL_SURTAX" in r3_aims
    assert "REPEAT_OFFENDER_REVOCATION" in r3_aims
    assert r3["authority_audit_summary"]["samr_penalties_issued"] >= 1
    assert r3["authority_audit_summary"]["clearing_judicial_debits"] >= 1
    assert r3["final_gini"] < r1["final_gini"]
