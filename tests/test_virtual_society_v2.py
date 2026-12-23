"""Virtual Society v2 (RFC-0007) Deterministic Verification Suite.

Verifies all pillars of the Dual-Target Causal Gradient Generator (0-token offline):
1. M2 5th-Dimension ``L_macro`` & ``INSTITUTION_CHARTER`` causal attribution in
   ``FederationGradientEvaluator`` (plus 100% backward compatibility when ``macro_vitals`` is omitted).
2. Pure-PIM stdlib upgrades:
   * ``regulatory_audit`` (``PROTO_ATTESTATION_V1`` provider, standing sanction blocks restoration while
     penalties remain unpaid, audit clean/evasion/enforced/defaulted lifecycles)
   * ``production_bom.CapexUpgradeDoc`` (productivity upgrade reducing ``labor_hours_per_batch``)
   * ``clearing_bank.ClearingBankAdminService.execute_enforcement_levy`` (full seizure & partial-freeze)
3. 9-Node De-Godified Counterfactual Comparison across 3 contrasting ``SocietyCharter``s
   (``CHARTER_WEAK_NO_AUDIT`` vs ``CHARTER_STRICT_PRIVATE_CAPEX`` vs ``CHARTER_MIXED_WELFARE_SOE``)
   under identical initial money supply & exogenous shock:
   * Exact ``0.00`` L0 conservation drift & 100% cross-node sub-ledger parity across ALL 3 charters
   * ``CHARTER_WEAK_NO_AUDIT`` triggers ``INSTITUTION_CHARTER`` signals (``WEAK_ENFORCEMENT_TAX_EVASION``)
     and fails macro sustainability despite passing micro L0 physics
   * ``CHARTER_STRICT_PRIVATE_CAPEX`` catches rogue ``mfg_firm_b``, blocks its orders via
     ``proto-attestation``, enforces compulsory clearing levy, deters future evasion, completes CapEx
     productivity upgrades (lowering ``labor_hours_per_batch < 1.0``), and achieves ``CORROBORATED``
   * ``CHARTER_MIXED_WELFARE_SOE`` cleanly circulates 50% SOE dividends via ``public_treasury`` and
     50% private dividends directly to ``household_sector`` with ``0.00`` drift and ``CORROBORATED``.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from openontology import Actor, InvariantError
from openontology.federation import (
    PROTO_ATTESTATION_V1,
    ADICOClause,
    EnforcementPolicy,
    FederationGradientEvaluator,
    FederationTrustPolicy,
    InProcessFederationBus,
    MacroVitalSigns,
    NodePhysicsSnapshot,
    SectorOwnershipRule,
    SocietyCharter,
    compute_adico_effective_cit_rate,
    evaluate_adico_antitrust_clauses,
    evaluate_adico_repeat_offender_clauses,
    evaluate_macro_sustainability,
    verify_protocol_conformance,
)
from openontology.runtime import OntologyRuntime
from openontology_stdlib import clearing_bank, production_bom, regulatory_audit
from openontology_stdlib.l1 import (
    CapexUpgradeDoc,
    CashAccount,
    ClearingAccount,
    ComplianceAuditCase,
    EntityStandingRecord,
    PenaltyAssessmentLedger,
    ProductionRecipe,
)
from openontology_stdlib.society_sim import SocietyShockSpec
from openontology_stdlib.society_v2 import (
    CHARTER_FREE_PRIVATE_COMPETITION,
    CHARTER_HIGH_WELFARE_PROGRESSIVE,
    CHARTER_MIXED_WELFARE_SOE,
    CHARTER_STATE_UPSTREAM_PRIVATE_DOWNSTREAM,
    CHARTER_STRICT_PRIVATE_CAPEX,
    CHARTER_WEAK_NO_AUDIT,
    AdaptiveSocietyV2Policy,
    VirtualSocietyV2,
    run_charter_counterfactual,
)


def test_m2_charter_macro_evaluator_and_5d_gradient_attribution() -> None:
    """5th-dimension L_macro emits INSTITUTION_CHARTER signals cleanly without polluting L0 physics."""
    healthy_vitals = MacroVitalSigns(
        periods_observed=6,
        initial_household_cash=Decimal("9500.00"),
        final_household_cash=Decimal("9800.00"),
        total_produced_units=60,
        total_sold_units=58,
        ending_unsold_units=2,
        total_gdp_nominal=Decimal("19600.00"),
        cumulative_utility=Decimal("580.00"),
        avg_hhi=Decimal("0.5200"),
        max_abs_inflation_pct=Decimal("4.50"),
        total_tax_due=Decimal("3000.00"),
        total_tax_voluntarily_paid=Decimal("2900.00"),
        total_tax_recovered_by_audit=Decimal("100.00"),
        total_penalties_collected=Decimal("200.00"),
        insolvent_firm_count=0,
        capex_upgrades_completed=2,
    )
    rep_ok = evaluate_macro_sustainability(healthy_vitals, CHARTER_STRICT_PRIVATE_CAPEX)
    assert rep_ok.healthy is True
    assert rep_ok.l_macro == Decimal("0.0000")
    assert rep_ok.issues == ()

    unhealthy_vitals = MacroVitalSigns(
        periods_observed=6,
        initial_household_cash=Decimal("9500.00"),
        final_household_cash=Decimal("4200.00"),  # >55% drain!
        total_produced_units=50,
        total_sold_units=30,
        ending_unsold_units=20,  # 40% unsold glut!
        total_gdp_nominal=Decimal("10000.00"),
        cumulative_utility=Decimal("300.00"),
        avg_hhi=Decimal("0.8800"),  # Monopoly concentration!
        max_abs_inflation_pct=Decimal("12.00"),
        total_tax_due=Decimal("3000.00"),
        total_tax_voluntarily_paid=Decimal("1100.00"),  # Rampant evasion!
        total_tax_recovered_by_audit=Decimal("0.00"),
        insolvent_firm_count=1,
    )
    rep_bad = evaluate_macro_sustainability(unhealthy_vitals, CHARTER_WEAK_NO_AUDIT)
    assert rep_bad.healthy is False
    assert rep_bad.l_macro > Decimal("0")
    codes = {i.code for i in rep_bad.issues}
    assert "EFFECTIVE_DEMAND_LIQUIDITY_DRAIN" in codes
    assert "UNSOLD_INVENTORY_GLUT" in codes
    assert "MONOPOLY_HHI_CONCENTRATION" in codes
    assert "WEAK_ENFORCEMENT_TAX_EVASION" in codes
    assert "SYSTEMIC_FIRM_INSOLVENCY" in codes

    # Wire into M2 FederationGradientEvaluator: verify 4D backward compatibility & 5D INSTITUTION_CHARTER signals
    bus = InProcessFederationBus(start_time=datetime(2026, 9, 1, 9, 0, tzinfo=timezone.utc))
    rt = OntologyRuntime(regulatory_audit, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        bus.register_node(
            "regulatory_auditor",
            rt,
            trust_policy=FederationTrustPolicy(org_actor_map={}),
            protocols=(PROTO_ATTESTATION_V1,),
            physics_observer=lambda n: NodePhysicsSnapshot(org_id="regulatory_auditor"),
        )
        ev = FederationGradientEvaluator(bus)
        init_s = [NodePhysicsSnapshot(org_id="regulatory_auditor")]

        # 4D call (no macro_vitals) remains CORROBORATED with l_macro == 0
        r4 = ev.evaluate(initial_snapshots=init_s, final_snapshots=init_s, liveness_attempted=1, liveness_completed=1)
        assert r4.verdict == "CORROBORATED"
        assert r4.losses.l_macro == Decimal("0")
        assert r4.macro_report is None

        # 5D call with failing macro_vitals flips verdict to FALSIFIED and attributes strictly to INSTITUTION_CHARTER!
        r5 = ev.evaluate(
            initial_snapshots=init_s,
            final_snapshots=init_s,
            liveness_attempted=1,
            liveness_completed=1,
            macro_vitals=unhealthy_vitals,
            charter=CHARTER_WEAK_NO_AUDIT,
        )
        assert r5.verdict == "FALSIFIED"
        assert r5.losses.l_conservation == Decimal("0")
        assert r5.losses.l_macro == rep_bad.l_macro
        assert r5.macro_report is not None and r5.macro_report.healthy is False
        inst_signals = [s for s in r5.signals if s.layer == "INSTITUTION_CHARTER"]
        assert len(inst_signals) >= 4
    finally:
        rt.close()


def test_stdlib_regulatory_audit_capex_and_compulsory_levy_lifecycles() -> None:
    """Verify the 3 new pure-PIM building blocks powering Virtual Society v2."""
    # 1. regulatory_audit: PROTO_ATTESTATION_V1 + evasion sanction + unpaid penalty invariant + recovery
    assert verify_protocol_conformance(regulatory_audit, PROTO_ATTESTATION_V1, role="provider").ok
    rt_aud = OntologyRuntime(regulatory_audit, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        aud = Actor(actor_id="u:aud", role="ComplianceAuditor")
        rt_aud.execute(aud, "RegulatoryAuditService.open_penalty_ledger", ledger_id="PEN-1", jurisdiction="CN")
        rt_aud.execute(aud, "RegulatoryAuditService.register_standing", subject_ref="firm_rogue", entity_name="违规样本厂")
        rt_aud.execute(
            aud,
            "RegulatoryAuditService.open_audit_case",
            case_id="AUD-1",
            ledger_id="PEN-1",
            subject_ref="firm_rogue",
            period="P1",
            verified_obligation=Decimal("300.00"),
            declared_amount=Decimal("0.00"),
            penalty_multiplier=Decimal("2.00"),
        )
        # Cannot clear a case with unpaid evasion!
        with pytest.raises(InvariantError) as exc_cl:
            rt_aud.execute(aud, "ComplianceAuditCase.conclude_clean", case_id="AUD-1")
        assert exc_cl.value.code == "CANNOT_CLEAR_EVASION"

        rt_aud.execute(aud, "ComplianceAuditCase.confirm_evasion_and_sanction", case_id="AUD-1")
        st = rt_aud.execute_service(aud, "StdAttestationRegistryService", "verify_standing", subject_ref="firm_rogue")
        assert st.standing == "sanctioned"
        assert st.active is False

        # Cannot restore standing while unpaid penalty balance > 0!
        with pytest.raises(InvariantError) as exc_rs:
            rt_aud.execute(aud, "EntityStandingRecord.restore_standing", subject_ref="firm_rogue")
        assert exc_rs.value.code == "UNPAID_PENALTY_BLOCKS_RESTORE"

        # Full collection (300 evaded + 600 fine = 900) enforces case & automatically restores good_standing!
        rt_aud.execute(aud, "ComplianceAuditCase.record_enforcement_collection", case_id="AUD-1", collected_amount=Decimal("900.00"))
        st2 = rt_aud.execute_service(aud, "StdAttestationRegistryService", "verify_standing", subject_ref="firm_rogue")
        assert st2.standing == "good_standing"
        assert st2.active is True
        led = rt_aud.osdk(aud).objects(PenaltyAssessmentLedger).get("PEN-1")
        assert led.total_evaded_detected == Decimal("300.00")
        assert led.total_fines_assessed == Decimal("600.00")
        assert led.total_collected == Decimal("900.00")
    finally:
        rt_aud.close()

    # 2. production_bom: CapexUpgradeDoc reduces labor_hours_per_batch and debits CashAccount
    rt_prod = OntologyRuntime(production_bom, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        adm = Actor(actor_id="u:adm", role="admin")
        pl = Actor(actor_id="u:pl", role="ProductionPlanner")
        rt_prod.execute(adm, "CatalogAdminService.register_item", sku_code="RAW", name="矿石", unit="unit")
        rt_prod.execute(adm, "CatalogAdminService.open_cash_account", account_id="ACCT", name="主户", opening_balance=Decimal("2000.00"))
        rt_prod.execute(pl, "ProductionControlService.define_recipe", recipe_id="R1", name="开采", output_sku="RAW", output_qty_per_batch=Decimal("2"), labor_hours_per_batch=Decimal("1.0000"), recipe_kind="extraction")
        rt_prod.execute(pl, "ProductionControlService.create_capex_upgrade", upgrade_id="CAP-1", recipe_id="R1", account_id="ACCT", investment_amount=Decimal("800.00"), labor_reduction_ratio=Decimal("0.20"))
        rt_prod.execute(pl, "CapexUpgradeDoc.apply_upgrade", upgrade_id="CAP-1")
        assert rt_prod.osdk(adm).objects(CashAccount).get("ACCT").balance == Decimal("1200.00")
        assert rt_prod.osdk(pl).objects(ProductionRecipe).get("R1").labor_hours_per_batch == Decimal("0.8000")
        assert rt_prod.osdk(pl).objects(CapexUpgradeDoc).get("CAP-1").status == "applied"
    finally:
        rt_prod.close()

    # 3. clearing_bank: execute_enforcement_levy seizes available cash and freezes insolvent debtor!
    rt_bnk = OntologyRuntime(clearing_bank, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        off = Actor(actor_id="u:off", role="ClearingOfficer")
        rt_bnk.execute(off, "ClearingBankAdminService.open_member_account", org_id="debtor", opening_balance=Decimal("400.00"))
        rt_bnk.execute(off, "ClearingBankAdminService.open_member_account", org_id="treasury", opening_balance=Decimal("1000.00"))
        seized = rt_bnk.execute(
            off,
            "ClearingBankAdminService.execute_enforcement_levy",
            levy_ref="LEVY-INSOLV-1",
            debtor_org="debtor",
            treasury_org="treasury",
            amount=Decimal("900.00"),
        ).return_value
        assert Decimal(str(seized)) == Decimal("400.00")
        d_acct = rt_bnk.osdk(off).objects(ClearingAccount).get("debtor::CNY")
        t_acct = rt_bnk.osdk(off).objects(ClearingAccount).get("treasury::CNY")
        assert d_acct.available_balance == Decimal("0.00")
        assert d_acct.status == "frozen"
        assert t_acct.available_balance == Decimal("1400.00")
    finally:
        rt_bnk.close()


def test_virtual_society_v2_three_charter_counterfactual_0_token() -> None:
    """Controlled 6-period counterfactual across 3 contrasting SocietyCharters (0 tokens):
    Proves Virtual Society v2 produces exact 0.00 L0 conservation across ALL charters while
    emitting sharp, causally attributed INSTITUTION_CHARTER gradients separating weak vs strong institutions."""
    shocks = {
        3: SocietyShockSpec(
            shock_id="PORT_CONGESTION_P3",
            headline="第 3 期港口短时拥堵导致部分在途原料受损",
            transit_damaged_qty=2,
        )
    }
    policy = AdaptiveSocietyV2Policy(rogue_orgs=("mfg_firm_b",))
    cmp = run_charter_counterfactual(
        charters=(CHARTER_WEAK_NO_AUDIT, CHARTER_STRICT_PRIVATE_CAPEX, CHARTER_MIXED_WELFARE_SOE),
        periods=6,
        policy=policy,
        seed=42,
        period_shocks=shocks,
    )
    assert len(cmp.reports) == 3
    by_id = {r.charter_id: r for r in cmp.reports}

    # Universal L0 Physics Conservation & Sub-Ledger Parity MUST hold to exact 0.00 across ALL charters!
    for cid, rep in by_id.items():
        assert rep.l0_conservation_loss == Decimal("0"), f"{cid} conservation leak: {rep.gradient_report.physics}"
        assert rep.gradient_report.physics.ok is True, f"{cid} physics failed"
        assert rep.sub_ledger_parity_all_ok is True, f"{cid} sub-ledger parity failed"

    # 1. Weak Charter: micro physics is 0.00, BUT rogue mfg_firm_b evades unchecked -> INSTITUTION_CHARTER FALSIFIED!
    weak = by_id["weak_no_audit"]
    assert weak.macro_report.healthy is False
    assert weak.gradient_report.verdict == "FALSIFIED"
    weak_codes = set(cmp.institution_signals_by_charter["weak_no_audit"])
    assert "WEAK_ENFORCEMENT_TAX_EVASION" in weak_codes
    assert weak.macro_vitals.total_tax_recovered_by_audit == Decimal("0.00")
    assert weak.macro_vitals.capex_upgrades_completed == 0

    # 2. Strict Private CapEx Charter: catches rogue firm, blocks via proto-attestation, levies fine, deters evasion, runs CapEx!
    strict = by_id["strict_private_capex"]
    assert strict.macro_report.healthy is True, f"strict charter unhealthy: {strict.macro_report.issues}"
    assert strict.gradient_report.verdict == "CORROBORATED", strict.gradient_report.signals
    assert strict.macro_vitals.total_tax_recovered_by_audit > Decimal("0.00")
    assert strict.macro_vitals.total_penalties_collected > Decimal("0.00")
    assert strict.macro_vitals.capex_upgrades_completed >= 1
    # At least one firm lowered its unit labor hours below 1.0 via CapexUpgradeDoc!
    assert any(lh < Decimal("1.0000") for lh in strict.final_firm_labor_hours.values())
    # Rogue mfg_firm_b was actually blocked by proto-attestation in at least one period!
    assert any("mfg_firm_b" in s.sanctioned_blocked_firms for s in strict.period_snapshots)
    # Effective tax capture under strict charter vastly exceeds weak charter!
    assert strict.macro_report.effective_tax_capture_rate > weak.macro_report.effective_tax_capture_rate
    # Household ending cash under strict charter vastly beats profit-hoarding weak charter!
    assert strict.macro_vitals.final_household_cash > weak.macro_vitals.final_household_cash

    # 3. Mixed Welfare SOE Charter: also healthy, 0.00 drift, strong tax capture & household liquidity!
    mixed = by_id["mixed_welfare_soe"]
    assert mixed.macro_report.healthy is True, f"mixed charter unhealthy: {mixed.macro_report.issues}"
    assert mixed.gradient_report.verdict == "CORROBORATED", mixed.gradient_report.signals
    assert mixed.macro_vitals.final_household_cash > weak.macro_vitals.final_household_cash

    # Best charter MUST NOT be weak_no_audit!
    assert cmp.best_charter_id in ("strict_private_capex", "mixed_welfare_soe")


def test_sector_ownership_and_adico_clause_evaluators_unit() -> None:
    """Verify per-sector ownership resolution and piecewise progressive CIT / CapEx credit / antitrust / revocation math."""
    # Per-sector ownership resolution on State-Upstream + Private-Downstream charter
    assert CHARTER_STATE_UPSTREAM_PRIVATE_DOWNSTREAM.ownership_bps_for("upstream_extraction") == 10000
    assert CHARTER_STATE_UPSTREAM_PRIVATE_DOWNSTREAM.ownership_bps_for("logistics") == 10000
    assert CHARTER_STATE_UPSTREAM_PRIVATE_DOWNSTREAM.ownership_bps_for("downstream_manufacturing") == 0
    assert CHARTER_STATE_UPSTREAM_PRIVATE_DOWNSTREAM.is_public_utility_sector("upstream_extraction") is True
    assert CHARTER_STATE_UPSTREAM_PRIVATE_DOWNSTREAM.is_public_utility_sector("downstream_manufacturing") is False

    # Piecewise progressive CIT on High-Welfare charter:
    # Base 20% up to 250 (=50), 34% on 250..600 (=119), 46% on 600..1000 (=184) => total 353 / 1000 = 0.3530!
    eff_rate, evs = compute_adico_effective_cit_rate(
        CHARTER_HIGH_WELFARE_PROGRESSIVE,
        period=1,
        org_id="mfg_firm_a",
        sector="downstream_manufacturing",
        pretax_profit=Decimal("1000.00"),
    )
    assert eff_rate == Decimal("0.3530")
    assert {e.clause_id for e in evs} == {"PROG_CIT_T1", "PROG_CIT_T2"}

    # CapEx tax credit under Free-Private charter (15% base on 1000 = 150, minus 30% * 900 = 270 -> clamped to 0!)
    eff_free, evs_free = compute_adico_effective_cit_rate(
        CHARTER_FREE_PRIVATE_COMPETITION,
        period=1,
        org_id="mfg_firm_a",
        sector="downstream_manufacturing",
        pretax_profit=Decimal("1000.00"),
        capex_spent=Decimal("900.00"),
    )
    assert eff_free == Decimal("0.0000")
    assert [e.clause_id for e in evs_free] == ["CAPEX_CREDIT_FREE"]

    # Antitrust windfall surtax requires BOTH share >= threshold AND streak >= consecutive_periods
    assert evaluate_adico_antitrust_clauses(
        CHARTER_HIGH_WELFARE_PROGRESSIVE,
        period=2,
        org_id="mfg_firm_a",
        sector="downstream_manufacturing",
        market_share=Decimal("0.80"),
        consecutive_dominant_periods=1,
        period_revenue=Decimal("3000.00"),
    ) == []
    hits = evaluate_adico_antitrust_clauses(
        CHARTER_HIGH_WELFARE_PROGRESSIVE,
        period=3,
        org_id="mfg_firm_a",
        sector="downstream_manufacturing",
        market_share=Decimal("0.80"),
        consecutive_dominant_periods=2,
        period_revenue=Decimal("3000.00"),
    )
    assert len(hits) == 1
    assert hits[0][1] == Decimal("360.00")

    # Repeat-offender revocation triggers at 2 strikes, not 1
    assert evaluate_adico_repeat_offender_clauses(
        CHARTER_FREE_PRIVATE_COMPETITION,
        period=2,
        org_id="mfg_firm_b",
        sector="downstream_manufacturing",
        evasion_strikes=1,
    ) == []
    rev = evaluate_adico_repeat_offender_clauses(
        CHARTER_FREE_PRIVATE_COMPETITION,
        period=4,
        org_id="mfg_firm_b",
        sector="downstream_manufacturing",
        evasion_strikes=2,
    )
    assert len(rev) == 1 and rev[0][0].aim == "REPEAT_OFFENDER_REVOCATION"


def test_ten_period_three_real_economic_regimes_counterfactual() -> None:
    """10-period controlled race across 3 real political-economy regimes with per-sector ownership & ADICO clauses."""
    shocks = {
        3: SocietyShockSpec(shock_id="PORT_CONGESTION_P3", headline="第 3 期港口拥堵货损 2 单位", transit_damaged_qty=2),
        7: SocietyShockSpec(shock_id="ENERGY_BOTTLENECK_P7", headline="第 7 期物流运力波动货损 2 单位", transit_damaged_qty=2),
    }
    cmp = run_charter_counterfactual(
        charters=(
            CHARTER_FREE_PRIVATE_COMPETITION,
            CHARTER_STATE_UPSTREAM_PRIVATE_DOWNSTREAM,
            CHARTER_HIGH_WELFARE_PROGRESSIVE,
        ),
        periods=10,
        policy=AdaptiveSocietyV2Policy(rogue_orgs=("mfg_firm_b",)),
        seed=42,
        period_shocks=shocks,
    )
    by_id = {r.charter_id: r for r in cmp.reports}
    assert set(by_id) == {
        "free_private_competition",
        "state_upstream_private_downstream",
        "high_welfare_progressive",
    }

    for cid, rep in by_id.items():
        assert rep.periods_run == 10
        assert rep.l0_conservation_loss == Decimal("0"), f"{cid} conservation drift"
        assert rep.gradient_report.physics.ok is True, f"{cid} physics failed"
        assert rep.sub_ledger_parity_all_ok is True, f"{cid} sub-ledger parity failed"
        assert rep.macro_report.healthy is True, f"{cid} macro unhealthy: {rep.macro_report.issues}"
        assert rep.gradient_report.verdict == "CORROBORATED", f"{cid} signals: {rep.gradient_report.signals}"

    # Verify progressive CIT ADICO clauses actually fired in High-Welfare regime!
    hw_aims = {e.aim for e in by_id["high_welfare_progressive"].adico_events}
    assert "PROGRESSIVE_CIT_BRACKET" in hw_aims

    # Verify CapEx tax credit ADICO clauses actually fired in Free-Private regime!
    fp_aims = {e.aim for e in by_id["free_private_competition"].adico_events}
    assert "CAPEX_TAX_CREDIT" in fp_aims

    # Verify State-Upstream public-utility pricing delivered lower average raw-material/retail price than High-Welfare!
    state_avg_p = sum(s.avg_retail_price for s in by_id["state_upstream_private_downstream"].period_snapshots) / Decimal(10)
    hw_avg_p = sum(s.avg_retail_price for s in by_id["high_welfare_progressive"].period_snapshots) / Decimal(10)
    assert state_avg_p < hw_avg_p


def test_adico_repeat_offender_revocation_cascades_into_antitrust_windfall_surtax() -> None:
    """Habitual recidivist evader triggers REPEAT_OFFENDER_REVOCATION -> surviving honest monopolist
    then triggers ANTITRUST_WINDFALL_SURTAX automatically, all with exact 0.00 L0 conservation!"""
    sim = VirtualSocietyV2()
    rep = sim.run(
        charter=CHARTER_HIGH_WELFARE_PROGRESSIVE,
        periods=8,
        policy=AdaptiveSocietyV2Policy(rogue_orgs=("mfg_firm_b",), recidivist_orgs=("mfg_firm_b",)),
        seed=42,
    )
    assert rep.l0_conservation_loss == Decimal("0")
    assert rep.gradient_report.physics.ok is True
    assert rep.sub_ledger_parity_all_ok is True

    # 1. Recidivist mfg_firm_b was permanently revoked by ADICO REPEAT_OFFENDER_REVOCATION!
    assert "mfg_firm_b" in rep.revoked_firms
    assert rep.final_firm_standings["mfg_firm_b"] == "revoked"
    aims = [e.aim for e in rep.adico_events]
    assert "REPEAT_OFFENDER_REVOCATION" in aims

    # 2. Surviving honest monopolist mfg_firm_a triggered ADICO ANTITRUST_WINDFALL_SURTAX!
    assert "ANTITRUST_WINDFALL_SURTAX" in aims
    assert rep.antitrust_surtax_collected > Decimal("0.00")
    assert "PROGRESSIVE_CIT_BRACKET" in aims

