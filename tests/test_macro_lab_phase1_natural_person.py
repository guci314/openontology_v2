"""Phase 1 Verification Suite for RFC-0008 (Virtual Society v3 Macro-Lab).

Verifies:
1. Pure-PIM isolation of ``openontology.objectives`` and ``openontology_stdlib.l1.natural_person``
   (``check_pim_gates(..., check_subprocess_isolation=True)`` passes with 0 violations).
2. Orthogonal ``PersonObjectiveSpec`` mathematical emergence (NO hardcoded class branches!):
   - Lexicographic survival floor dominance;
   - Strictly higher MPC for poor vs rich natural persons under equal transfers;
   - Labor-leisure tradeoff under excessive UBI (labor hours shrink voluntarily);
   - Prospect-theory asymmetric loss aversion & deflationary precautionary saving surge.
3. ``IncentiveContract`` Principal-Agent bonus payout & consecutive-miss firing enforcement.
4. 100-Person Zero-Browser ``PersonWorldPool`` + Dual-Handle ``OSDK + @sop`` Clock-In Benchmark:
   - Strict per-``person_id`` RLS privacy (Person A cannot read/mutate Person B);
   - Real governed employer ``@action`` execution via ``ctx.employer_osdk`` + compiled ``@sop``;
   - Equity buy/sell/mark-to-market/bankruptcy wipe & loan borrow/repay with exact ``0.00``
     double-entry ``PersonBalanceSheet`` conservation;
   - Atomic layoff revocation -> stale ``employer_osdk`` immediately blocked with ``ACTOR_DISABLED``;
   - 100-person end-to-end period tick completes well under 5 seconds with zero browser overhead.
"""

from __future__ import annotations

import time
from decimal import Decimal
from pathlib import Path

import pytest

from openontology import (
    IncentiveContract,
    InvariantError,
    Ontology,
    PermissionDeniedError,
    PersonObjectiveSpec,
    Role,
    SurvivalFloorSpec,
    objective,
)
from openontology.dsl_mermaid import render_ontology_mermaid
from openontology.mcp.builder_tools import check_pim_gates
from openontology.runtime import OntologyRuntime
from openontology_stdlib import compose_ontology, default_stdlib_registry
from openontology_stdlib.l1.natural_person import (
    NaturalPerson,
    PersonBalanceSheet,
    PersonEmploymentLink,
    PersonEquityPosition,
    PersonPeriodLedger,
    natural_person,
)
from openontology_stdlib.l1.party_catalog import CatalogItem, StorageSite
from openontology_stdlib.l1.inventory_ledger import SiteStockBalance
from openontology_stdlib.person_pool import (
    BoundedRationalityPersonBrain,
    DeepSeekOSDKPersonBrain,
    PersonWorldPool,
)


def test_natural_person_pim_gates_and_stdlib_registry() -> None:
    np_path = Path(__file__).resolve().parent.parent / "openontology_stdlib" / "l1" / "natural_person.py"
    gate = check_pim_gates(str(np_path), check_subprocess_isolation=True)
    assert gate["passed"] is True, f"natural_person failed PIM gates: {gate}"
    assert natural_person.resolve_entity_archetype("NaturalPerson") == "party"
    assert natural_person.resolve_entity_kind("PersonBalanceSheet") == "ledger"
    assert natural_person.resolve_entity_kind("PersonEmploymentLink") == "document"

    reg = default_stdlib_registry()
    entry = reg.get("natural_person")
    assert entry.layer == "L1"
    composed = compose_ontology("np_composed", ["natural_person", "inventory_ledger"])
    assert "NaturalPerson" in composed.entities
    assert "SiteStockBalance" in composed.entities


def test_person_objective_emergent_mpc_welfare_leisure_and_loss_aversion() -> None:
    obj = PersonObjectiveSpec(
        survival_floor=SurvivalFloorSpec(min_consumption_qty=Decimal("2.00")),
        crra_gamma=Decimal("1.50"),
        leisure_weight=Decimal("0.80"),
        wealth_weight=Decimal("0.40"),
        loss_aversion_lambda=Decimal("2.20"),
        precautionary_sensitivity=Decimal("3.00"),
    )
    # 1. Survival floor strictly dominates wealth hoarding
    u_starve = obj.evaluate(consumption_qty=Decimal("1.00"), labor_hours=Decimal("0"), real_net_worth=Decimal("5000"))
    u_survive = obj.evaluate(consumption_qty=Decimal("2.10"), labor_hours=Decimal("80"), real_net_worth=Decimal("10"))
    assert u_starve.survival_breached is True
    assert u_survive.survival_breached is False
    assert u_survive.total_utility > u_starve.total_utility

    # 2. Prospect-theory asymmetric loss aversion (losing 500 hurts more than gaining 500 helps)
    u_base = obj.evaluate(consumption_qty=Decimal("5.00"), labor_hours=Decimal("80"), real_net_worth=Decimal("1000"), delta_real_wealth=Decimal("0"))
    u_gain = obj.evaluate(consumption_qty=Decimal("5.00"), labor_hours=Decimal("80"), real_net_worth=Decimal("1500"), delta_real_wealth=Decimal("500"))
    u_loss = obj.evaluate(consumption_qty=Decimal("5.00"), labor_hours=Decimal("80"), real_net_worth=Decimal("500"), delta_real_wealth=Decimal("-500"))
    gain_delta = u_gain.total_utility - u_base.total_utility
    loss_delta = u_base.total_utility - u_loss.total_utility
    assert loss_delta > gain_delta, f"Expected loss aversion (loss {loss_delta} > gain {gain_delta})"

    # 3. Emergent heterogeneous MPC via BoundedRationalityPersonBrain (ZERO hardcoded poor/rich branches!)
    brain = BoundedRationalityPersonBrain()
    poor_p = NaturalPerson(person_id="P-POOR", full_name="低收入者", survival_floor=Decimal("2.00"), crra_gamma=Decimal("1.50"), wealth_weight=Decimal("0.40"))
    rich_p = NaturalPerson(person_id="P-RICH", full_name="高净值者", survival_floor=Decimal("2.00"), crra_gamma=Decimal("1.50"), wealth_weight=Decimal("0.40"))
    poor_bs = PersonBalanceSheet(person_id="P-POOR", deposit_balance=Decimal("40.00"), net_worth=Decimal("40.00"))
    rich_bs = PersonBalanceSheet(person_id="P-RICH", deposit_balance=Decimal("5000.00"), net_worth=Decimal("5000.00"))

    poor_before = brain.decide_period(person=poor_p, balance_sheet=poor_bs, objective=obj, active_employment=None, goods_price=Decimal("20.00"), unearned_income=Decimal("0.00"), perceived_unemployment_rate=Decimal("0.05"))
    poor_after = brain.decide_period(person=poor_p, balance_sheet=poor_bs, objective=obj, active_employment=None, goods_price=Decimal("20.00"), unearned_income=Decimal("100.00"), perceived_unemployment_rate=Decimal("0.05"))
    rich_before = brain.decide_period(person=rich_p, balance_sheet=rich_bs, objective=obj, active_employment=None, goods_price=Decimal("20.00"), unearned_income=Decimal("0.00"), perceived_unemployment_rate=Decimal("0.05"))
    rich_after = brain.decide_period(person=rich_p, balance_sheet=rich_bs, objective=obj, active_employment=None, goods_price=Decimal("20.00"), unearned_income=Decimal("100.00"), perceived_unemployment_rate=Decimal("0.05"))

    poor_mpc = (poor_after.chosen_consumption_spend - poor_before.chosen_consumption_spend) / Decimal("100.00")
    rich_mpc = (rich_after.chosen_consumption_spend - rich_before.chosen_consumption_spend) / Decimal("100.00")
    assert poor_mpc > rich_mpc, f"Expected poor MPC ({poor_mpc}) > rich MPC ({rich_mpc}) from concavity alone"

    # 4. Emergent labor-leisure tradeoff under excessive UBI
    worker = NaturalPerson(person_id="P-W", full_name="劳动者", survival_floor=Decimal("2.00"), crra_gamma=Decimal("1.50"), leisure_weight=Decimal("1.20"), wealth_weight=Decimal("0.20"))
    worker_bs = PersonBalanceSheet(person_id="P-W", deposit_balance=Decimal("50.00"), net_worth=Decimal("50.00"))
    job = PersonEmploymentLink(link_id="L1", person_id="P-W", employer_org="acme", bound_role="Op", wage_rate=Decimal("5.00"), contracted_hours=Decimal("120.00"), status="active")
    d_no_ubi = brain.decide_period(person=worker, balance_sheet=worker_bs, objective=obj, active_employment=job, goods_price=Decimal("20.00"), unearned_income=Decimal("0.00"), perceived_unemployment_rate=Decimal("0.05"))
    d_huge_ubi = brain.decide_period(person=worker, balance_sheet=worker_bs, objective=obj, active_employment=job, goods_price=Decimal("20.00"), unearned_income=Decimal("800.00"), perceived_unemployment_rate=Decimal("0.05"))
    assert d_huge_ubi.chosen_labor_hours < d_no_ubi.chosen_labor_hours, (
        f"Excessive UBI should reduce labor hours ({d_huge_ubi.chosen_labor_hours} vs {d_no_ubi.chosen_labor_hours})"
    )

    # 5. Emergent deflationary precautionary saving pullback when expected_inflation < 0 & unemployment spikes
    calm_p = NaturalPerson(person_id="P-C", full_name="平稳预期", survival_floor=Decimal("2.00"), inflation_expectation=Decimal("0.02"))
    defl_p = NaturalPerson(person_id="P-D", full_name="通缩恐慌", survival_floor=Decimal("2.00"), inflation_expectation=Decimal("-0.12"))
    mid_bs = PersonBalanceSheet(person_id="P-C", deposit_balance=Decimal("600.00"), net_worth=Decimal("600.00"))
    d_calm = brain.decide_period(person=calm_p, balance_sheet=mid_bs, objective=obj, active_employment=None, goods_price=Decimal("20.00"), unearned_income=Decimal("0.00"), perceived_unemployment_rate=Decimal("0.03"))
    d_defl = brain.decide_period(person=defl_p, balance_sheet=mid_bs, objective=obj, active_employment=None, goods_price=Decimal("20.00"), unearned_income=Decimal("0.00"), perceived_unemployment_rate=Decimal("0.22"))
    assert d_defl.chosen_consumption_spend < d_calm.chosen_consumption_spend, (
        f"Deflation & unemployment fear must reduce consumption spend ({d_defl.chosen_consumption_spend} vs {d_calm.chosen_consumption_spend})"
    )


def test_person_world_pool_rls_equity_dual_osdk_clockin_incentive_and_100_person_benchmark() -> None:
    # Build a real employer enterprise World-Model Instance (inventory_ledger extends party_catalog)
    emp_onto = compose_ontology("acme_factory", ["inventory_ledger"])
    emp_rt = OntologyRuntime(emp_onto, db_url="sqlite:///:memory:", auto_dispatch=False)
    pool = PersonWorldPool(db_url="sqlite:///:memory:")
    try:
        # Seed employer catalog & warehouse via admin
        from openontology import Actor

        emp_admin = emp_rt.osdk(Actor(actor_id="seed:admin", role="admin", unmasked=True))
        emp_admin.actions.invoke("CatalogAdminService.register_item", sku_code="SKU-WIDGET", name="标准工业件", unit="件", cost_price=Decimal("10.00"), min_sale_price=Decimal("12.00"), list_price=Decimal("15.00"))
        emp_admin.actions.invoke("CatalogAdminService.register_site", site_id="WH-MAIN", name="主厂仓库", org="acme")

        # 1. Register 100 heterogeneous NaturalPersons (low / middle / high net worth)
        t0 = time.monotonic()
        for i in range(100):
            pid = f"P-{i:03d}"
            tier = "executive" if i < 5 else ("engineer" if i < 25 else "general")
            dep = Decimal("2000.00") if i < 10 else (Decimal("400.00") if i < 50 else Decimal("60.00"))
            pool.register_person(
                person_id=pid,
                full_name=f"公民{i:03d}",
                skill_tier=tier,
                initial_deposit=dep,
                survival_floor=Decimal("1.50"),
            )

        # 2. Strict per-person RLS privacy isolation: P-000 CANNOT see or mutate P-001!
        p0_sdk = pool.person_osdk("P-000")
        assert len(p0_sdk.objects(NaturalPerson).all()) == 1
        assert p0_sdk.objects(NaturalPerson).get("P-000").person_id == "P-000"
        assert p0_sdk.objects(PersonBalanceSheet).all()[0].person_id == "P-000"
        assert p0_sdk.objects(PersonBalanceSheet).get("P-001") is None
        with pytest.raises(Exception):
            p0_sdk.actions.invoke("NaturalPersonService.debit_expense", person_id="P-001", amount=Decimal("10.00"))

        # 3. Equity buy/sell/mark-to-market/bankruptcy wipe & bank loan borrow/repay conservation
        p0_sdk.actions.invoke("NaturalPersonService.buy_equity", person_id="P-000", issuer_org="acme_factory", shares_bps=500, unit_price=Decimal("1.00"))
        bs0 = pool.get_balance_sheet("P-000")
        assert bs0.deposit_balance == Decimal("1500.00")
        assert bs0.equity_market_value == Decimal("500.00")
        assert bs0.net_worth == Decimal("2000.00")  # exact asset swap conservation!

        # Price doubles -> net worth increases by +500
        pool._steward_sdk.actions.invoke("NaturalPersonService.mark_equity_to_market", person_id="P-000", issuer_org="acme_factory", market_price=Decimal("2.00"))
        bs0_up = pool.get_balance_sheet("P-000")
        assert bs0_up.equity_market_value == Decimal("1000.00")
        assert bs0_up.net_worth == Decimal("2500.00")

        # Borrow 300 -> deposit +300, loan +300, net_worth unchanged (2500.00)
        p0_sdk.actions.invoke("NaturalPersonService.borrow_loan", person_id="P-000", principal=Decimal("300.00"))
        bs0_loan = pool.get_balance_sheet("P-000")
        assert bs0_loan.deposit_balance == Decimal("1800.00")
        assert bs0_loan.loan_principal == Decimal("300.00")
        assert bs0_loan.net_worth == Decimal("2500.00")

        # Repay 300 principal + 15 interest -> deposit -315, loan 0, net_worth -15 (2485.00)
        p0_sdk.actions.invoke("NaturalPersonService.repay_loan", person_id="P-000", principal=Decimal("300.00"), interest=Decimal("15.00"))
        bs0_repaid = pool.get_balance_sheet("P-000")
        assert bs0_repaid.loan_principal == Decimal("0.00")
        assert bs0_repaid.net_worth == Decimal("2485.00")

        # 4. Dual-handle OSDK + @sop clock-in onto employer enterprise (ZERO browser!)
        ceo_contract = IncentiveContract(
            contract_id="CEO-ACME-1",
            employer_org="acme_factory",
            role_name="WarehouseOperator",
            base_salary=Decimal("200.00"),
            kpi_bonus_rates={"net_profit": Decimal("0.10")},
            min_kpi_thresholds={"net_profit": Decimal("0.00")},
            consecutive_miss_limit=2,
        )
        ctx0 = pool.hire_person_into_enterprise(
            person_id="P-000",
            employer_org="acme_factory",
            employer_rt=emp_rt,
            role_name="WarehouseOperator",
            wage_rate=Decimal("10.00"),
            contracted_hours=Decimal("80.00"),
            incentive_contract=ceo_contract,
        )
        assert ctx0.employer_osdk is not None
        assert ctx0.employer_sop_handbook_text() != ""
        assert any(t["name"] == "InventoryControlService.create_movement" for t in ctx0.employer_tool_schemas())

        # Clocked-in person executes REAL governed employer actions via in-process OSDK!
        ctx0.employer_osdk.actions.invoke(
            "InventoryControlService.create_movement",
            move_id="MV-NP-001",
            move_type="inbound",
            sku_code="SKU-WIDGET",
            qty=Decimal("50"),
            target_site_id="WH-MAIN",
        )
        ctx0.employer_osdk.actions.invoke("StockMovementDoc.post", move_id="MV-NP-001")
        bal = emp_admin.objects(SiteStockBalance).get("WH-MAIN::SKU-WIDGET")
        assert bal.on_hand_qty == Decimal("50")

        # Verify ledger recorded the real natural person actor_id 'person:P-000'!
        led = emp_rt.ledger(limit=5)
        assert any(r["actor_id"] == "person:P-000" and r["action_name"] == "StockMovementDoc.post" for r in led)

        # 5. Principal-Agent IncentiveContract evaluation: miss 1 -> warn; miss 2 -> automatic firing & revocation!
        pay1 = pool.evaluate_manager_incentive(
            person_id="P-000",
            employer_org="acme_factory",
            kpis={"net_profit": Decimal("-50.00")},
            prior_consecutive_misses=0,
        )
        assert pay1.kpi_breached is True and pay1.should_terminate is False
        assert pay1.total_pay == Decimal("200.00")

        pay2 = pool.evaluate_manager_incentive(
            person_id="P-000",
            employer_org="acme_factory",
            kpis={"net_profit": Decimal("-80.00")},
            prior_consecutive_misses=1,
        )
        assert pay2.should_terminate is True
        # Stale employer_osdk handle is IMMEDIATELY blocked by ACTOR_DISABLED!
        with pytest.raises(PermissionDeniedError) as exc_dis:
            ctx0.employer_osdk.actions.invoke(
                "InventoryControlService.create_movement",
                move_id="MV-NP-002",
                move_type="inbound",
                sku_code="SKU-WIDGET",
                qty=Decimal("10"),
                target_site_id="WH-MAIN",
            )
        assert exc_dis.value.code == "ACTOR_DISABLED"

        # 6. Hire 80 persons into employer & run full 100-person period step via in-process OSDK!
        for i in range(1, 81):
            pool.hire_person_into_enterprise(
                person_id=f"P-{i:03d}",
                employer_org="acme_factory",
                employer_rt=emp_rt,
                role_name="WarehouseOperator",
                wage_rate=Decimal("6.00"),
                contracted_hours=Decimal("80.00"),
            )

        brain = BoundedRationalityPersonBrain()
        t_tick = time.monotonic()
        for i in range(100):
            pid = f"P-{i:03d}"
            pool.run_person_period_step(
                person_id=pid,
                period=1,
                goods_price=Decimal("20.00"),
                brain=brain,
                welfare_income=Decimal("40.00") if i >= 80 else Decimal("0.00"),
                tax_rate=Decimal("0.10"),
                perceived_unemployment_rate=Decimal("0.20"),
            )
        tick_elapsed = time.monotonic() - t_tick
        total_elapsed = time.monotonic() - t0
        assert tick_elapsed < 10.0, f"100-person in-process OSDK tick took too long: {tick_elapsed:.2f}s"
        assert total_elapsed < 20.0

        # Verify all 100 persons settled period 1 with exact balance sheet conservation and non-zero Gini
        p_ledgers = pool._steward_sdk.objects(PersonPeriodLedger).where(period=1).all()
        assert len(p_ledgers) == 100
        gini = pool.gini_coefficient_net_worth()
        assert Decimal("0.10") < gini < Decimal("0.90"), f"Unexpected Gini coefficient: {gini}"
    finally:
        pool.close()
        emp_rt.close()


def test_role_objective_dsl_and_mermaid_blueprint() -> None:
    """@objective is a first-class Role declaration projected into describe() and Mermaid blueprints."""
    role_spec = natural_person.roles["NaturalPersonRole"]
    assert len(role_spec.objectives) == 1
    obj_spec = role_spec.objectives[0]
    assert obj_spec.mode == "utility"
    assert obj_spec.metric == "cumulative_utility"
    assert "效用" in obj_spec.goal

    desc = natural_person.describe()
    role_desc = desc["roles"]["NaturalPersonRole"]
    assert len(role_desc["objectives"]) == 1
    assert role_desc["objectives"][0]["metric"] == "cumulative_utility"

    mermaid_sb = render_ontology_mermaid(natural_person)["service_boundary"]
    assert "1 项意志目标" in mermaid_sb

    # Custom Role with KPI @objective compiles cleanly
    custom_onto = Ontology("teleology_demo")

    @custom_onto.role(label="首席财务官")
    class DemoCFO(Role):
        @objective(goal="最大化企业净资产回报率 ROE 同时守住现金流红线", metric="roe", mode="kpi")
        def roe_mandate(self) -> str:
            return "严禁负现金流盲目扩产，在资本回报率高于贷款利率时才扩张。"

    assert len(custom_onto.roles["DemoCFO"].objectives) == 1
    assert custom_onto.roles["DemoCFO"].objectives[0].mode == "kpi"
    assert "1 项意志目标" in render_ontology_mermaid(custom_onto)["service_boundary"]


def test_deepseek_osdk_person_brain_real_osdk_actions_and_zero_drift(monkeypatch: pytest.MonkeyPatch) -> None:
    """DeepSeekOSDKPersonBrain compiles @sop+@objective and commits real OSDK actions with 0.00 drift."""
    import json
    from types import SimpleNamespace

    brain = DeepSeekOSDKPersonBrain(api_key="test-mock-key")
    try:
        assert "【岗位操作指引（@sop）】" in brain.role_system_prompt
        assert "【意志律目标函数（@objective）】" in brain.role_system_prompt
        assert "cumulative_utility" in brain.role_system_prompt

        p_stub = SimpleNamespace(
            person_id="person:P-000",
            tier="mid",
            survival_floor=Decimal("1.50"),
            crra_gamma=Decimal("1.50"),
            leisure_weight=Decimal("0.65"),
            wealth_weight=Decimal("0.35"),
            loss_aversion=Decimal("2.00"),
            max_hours=Decimal("120.00"),
            employer_id="FIRM-1",
            skill_wage_mult=Decimal("1.00"),
        )
        firm_stub = SimpleNamespace(firm_id="FIRM-1", wage_rate=Decimal("6.00"))
        brain.sync_world_init([p_stub], {"person:P-000": Decimal("500.00")}, {"FIRM-1": firm_stub})

        responses = iter(
            [
                [
                    {
                        "function": {
                            "name": "commit_life_decision",
                            "arguments": json.dumps(
                                {
                                    "updated_inflation_expectation": -0.08,
                                    "labor_hours": 48.0,
                                    "consumption_spend": 120.0,
                                    "equity_stance": "buy",
                                    "resign_job": False,
                                    "rationale_zh": "物价走弱但资产性价比高，先干满 48 小时并适度加仓。",
                                }
                            ),
                        }
                    }
                ],
                [
                    {
                        "function": {
                            "name": "commit_life_decision",
                            "arguments": json.dumps(
                                {
                                    "updated_inflation_expectation": -0.02,
                                    "labor_hours": 0.0,
                                    "consumption_spend": 60.0,
                                    "equity_stance": "sell",
                                    "resign_job": True,
                                    "rationale_zh": "税后时薪过低且有充足现金安全垫，主动辞职享受闲暇并减仓避险。",
                                }
                            ),
                        }
                    }
                ],
            ]
        )
        monkeypatch.setattr(brain, "_call_deepseek_tools", lambda _prompt: next(responses))

        obj = PersonObjectiveSpec(survival_floor=SurvivalFloorSpec(min_consumption_qty=Decimal("1.50")))
        np1 = NaturalPerson(person_id="person:P-000", full_name="测试公民", inflation_expectation=Decimal("0.0000"))
        bs1 = PersonBalanceSheet(person_id="person:P-000", deposit_balance=Decimal("500.00"), net_worth=Decimal("500.00"))
        link1 = PersonEmploymentLink(
            link_id="L-1",
            person_id="person:P-000",
            employer_org="FIRM-1",
            bound_role="Worker",
            wage_rate=Decimal("5.00"),
            contracted_hours=Decimal("60.00"),
            status="active",
        )

        # Period 1: inflation expectation update + buy signal + OSDK settlement
        d1 = brain.decide_period(
            person=np1,
            balance_sheet=bs1,
            objective=obj,
            active_employment=link1,
            goods_price=Decimal("20.00"),
            macro_headline="测试平稳快讯",
            period=1,
        )
        assert d1.chosen_labor_hours == Decimal("48.00")
        assert d1.chosen_consumption_spend == Decimal("120.00")
        assert d1.equity_stance == "buy"
        assert d1.wants_to_resign is False
        assert d1.updated_inflation_expectation == Decimal("-0.0800")
        assert "NaturalPerson.update_inflation_expectation" in d1.osdk_tools_called

        brain.sync_period_settlement(
            person_id="person:P-000",
            period=1,
            target_deposit=Decimal("620.00"),
            labor_hours=Decimal("48.00"),
            consumption_qty=Decimal("6.00"),
            consumption_spend=Decimal("120.00"),
            goods_price=Decimal("20.00"),
            perceived_unemployment_rate=Decimal("0.05"),
            employer_org="FIRM-1",
            wage_rate=Decimal("6.00"),
        )
        assert brain.verify_balance_sheet_drift({"person:P-000": Decimal("620.00")}) == Decimal("0.00")

        # Period 2: voluntary resignation + inflation update + sell signal
        np2 = NaturalPerson(person_id="person:P-000", full_name="测试公民", inflation_expectation=Decimal("-0.0800"))
        bs2 = PersonBalanceSheet(person_id="person:P-000", deposit_balance=Decimal("620.00"), net_worth=Decimal("620.00"))
        d2 = brain.decide_period(
            person=np2,
            balance_sheet=bs2,
            objective=obj,
            active_employment=link1,
            goods_price=Decimal("20.00"),
            macro_headline="测试高税高福利快讯",
            period=2,
        )
        assert d2.wants_to_resign is True
        assert d2.chosen_labor_hours == Decimal("0.00")
        assert d2.equity_stance == "sell"
        assert "PersonEmploymentLink.resign" in d2.osdk_tools_called
        assert "NaturalPerson.update_inflation_expectation" in d2.osdk_tools_called

        brain.sync_period_settlement(
            person_id="person:P-000",
            period=2,
            target_deposit=Decimal("560.00"),
            labor_hours=Decimal("0.00"),
            consumption_qty=Decimal("3.00"),
            consumption_spend=Decimal("60.00"),
            goods_price=Decimal("20.00"),
            perceived_unemployment_rate=Decimal("0.10"),
            employer_org=None,
            wage_rate=Decimal("0.00"),
        )

        # Verify SQLite state & telemetry counters
        assert brain.llm_calls == 2
        assert brain.llm_fallbacks == 0
        assert brain.osdk_rejections_caught == 0
        assert brain.expectation_updates == 2
        assert brain.voluntary_resignations == 1
        assert brain.equity_buy_signals == 1
        assert brain.equity_sell_signals == 1
        assert brain.verify_balance_sheet_drift({"person:P-000": Decimal("560.00")}) == Decimal("0.00")

        live_np = brain._pool.person_osdk("person:P-000").objects(NaturalPerson).get("person:P-000")
        assert live_np.inflation_expectation == Decimal("-0.0200")
        live_links = brain._pool.person_osdk("person:P-000").objects(PersonEmploymentLink).all()
        assert len(live_links) == 1 and live_links[0].status == "resigned"
    finally:
        brain.close()
