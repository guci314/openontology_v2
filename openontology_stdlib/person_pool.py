"""In-Process Natural Person World Pool & Dual-Handle OSDK + @sop Clock-In Engine (RFC-0008 Phase 1).

Zero-browser, sub-millisecond multi-person runtime substrate:
* **Logical Fractal Sovereignty**: Every ``NaturalPerson`` is strictly RLS-isolated by
  ``person_id`` (zero cross-person reads or writes of deposits, equities, jobs, or expectations).
* **Physical Multi-Tenant Pooling**: Hosts 100–1,000+ autonomous persons inside a single
  in-process ``OntologyRuntime(natural_person)`` without spawning per-person OS processes or browsers.
* **Dual-Handle OSDK + @sop Clock-In**: Hiring a person into an employer ``OntologyRuntime``
  registers ``person:<id>`` in the employer's ``ActorDirectory`` and hands the person a
  ``PersonWorkContext`` carrying BOTH ``person_osdk`` (personal balance sheet) AND
  ``employer_osdk`` + compiled ``@sop`` instructions (governed enterprise role execution).
  Layoff/resignation atomically disables the employer ``Actor`` (immediate ``ACTOR_DISABLED``).
* **Bounded-Rationality Fast Brain**: Optimizes each person's pure-PIM ``PersonObjectiveSpec``
  directly over feasible ``(labor_hours, consumption_qty)`` — emerging heterogeneous MPC,
  welfare labor-leisure tradeoffs, and deflationary precautionary saving with zero hardcoded rules.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import json
import os
import threading
import urllib.request
from typing import Any, Literal, Mapping, Protocol, Sequence

from openontology import (
    Actor,
    IncentiveContract,
    IncentivePayout,
    ObjectiveSpec,
    PersonObjectiveSpec,
    SopSpec,
    UtilityEvaluation,
)
from openontology.runtime import OSDK, OntologyRuntime

from .l1.natural_person import (
    NaturalPerson,
    NaturalPersonRole,
    PersonBalanceSheet,
    PersonEmploymentLink,
    PersonEquityPosition,
    PersonPeriodLedger,
    PersonRegistrySteward,
    build_natural_person_objective,
    natural_person,
)


def _q2(val: Decimal | float | int) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _q4(val: Decimal | float | int) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class PersonWorkContext:
    """Dual in-process OSDK + @sop execution surface handed to a NaturalPerson (ZERO browser)."""

    person_id: str
    full_name: str
    person_osdk: OSDK
    personal_sops: tuple[SopSpec, ...]
    personal_objectives: tuple[ObjectiveSpec, ...] = ()
    employer_org: str | None = None
    employer_role: str | None = None
    employer_actor_id: str | None = None
    employer_osdk: OSDK | None = None
    employer_sops: tuple[SopSpec, ...] = ()
    employment_link_id: str | None = None
    incentive_contract: IncentiveContract | None = None

    def employer_sop_handbook_text(self) -> str:
        """Render the employer Role's @sop text for direct injection into an LLM or rule worker."""
        if not self.employer_sops:
            return ""
        parts = [f"[{s.trigger or s.name}] {s.instructions}" for s in self.employer_sops]
        return "\n".join(parts)

    def employer_tool_schemas(self) -> list[dict[str, Any]]:
        """Expose governed OSDK tool schemas authorized for this person's employer Role."""
        if self.employer_osdk is None:
            return []
        return list(self.employer_osdk.tools())


@dataclass(frozen=True)
class PersonPeriodDecision:
    """Bounded-rational personal choice for one period before executing via ``person_osdk``."""

    person_id: str
    chosen_labor_hours: Decimal
    chosen_consumption_qty: Decimal
    chosen_consumption_spend: Decimal
    expected_utility: UtilityEvaluation
    wants_to_resign: bool = False
    target_equity_spend: Decimal = Decimal("0.00")
    equity_stance: Literal["hold", "buy", "sell"] = "hold"
    rationale_zh: str = ""
    osdk_tools_called: tuple[str, ...] = ()
    updated_inflation_expectation: Decimal | None = None


class PersonDecisionBrain(Protocol):
    """Pluggable fast-brain or LLM-brain interface operating strictly on local observation."""

    def decide_period(
        self,
        *,
        person: NaturalPerson,
        balance_sheet: PersonBalanceSheet,
        objective: PersonObjectiveSpec,
        active_employment: PersonEmploymentLink | None,
        goods_price: Decimal,
        unearned_income: Decimal,
        prior_real_net_worth: Decimal,
        perceived_unemployment_rate: Decimal,
    ) -> PersonPeriodDecision: ...


class BoundedRationalityPersonBrain:
    """Fast in-process bounded-rational optimizer over a person's own ``PersonObjectiveSpec``.

    Produces heterogeneous MPC (poor > rich), welfare labor-supply elasticity, and
    deflationary precautionary saving purely from concave utility maximization — zero hacks.
    """

    def __init__(self, *, labor_grid_steps: int = 8, spend_grid_steps: int = 24) -> None:
        self._labor_steps = max(2, int(labor_grid_steps))
        self._spend_steps = max(6, int(spend_grid_steps))

    def decide_period(
        self,
        *,
        person: NaturalPerson,
        balance_sheet: PersonBalanceSheet,
        objective: PersonObjectiveSpec,
        active_employment: PersonEmploymentLink | None,
        goods_price: Decimal,
        unearned_income: Decimal = Decimal("0.00"),
        prior_real_net_worth: Decimal | None = None,
        perceived_unemployment_rate: Decimal = Decimal("0.00"),
    ) -> PersonPeriodDecision:
        px = max(Decimal("0.01"), _q2(goods_price))
        max_h = person.max_hours_per_period
        if active_employment is not None and active_employment.status == "active":
            max_work_h = min(max_h, active_employment.contracted_hours)
            wage_rate = active_employment.wage_rate
            hour_candidates = [
                _q2(max_work_h * Decimal(i) / Decimal(self._labor_steps))
                for i in range(self._labor_steps + 1)
            ]
        else:
            wage_rate = Decimal("0.00")
            hour_candidates = [Decimal("0.00")]

        base_deposit = balance_sheet.deposit_balance + _q2(unearned_income)
        non_deposit_net = balance_sheet.equity_market_value + balance_sheet.bond_holding_value - balance_sheet.loan_principal
        prev_real_nw = (
            prior_real_net_worth
            if prior_real_net_worth is not None
            else _q2(balance_sheet.net_worth / px)
        )
        surv_spend = _q2(person.survival_floor * px)

        best_dec: PersonPeriodDecision | None = None
        best_util: Decimal | None = None

        for h in hour_candidates:
            wage = _q2(h * wage_rate)
            cash_avail = max(Decimal("0.00"), _q2(base_deposit + wage))
            spend_candidates: set[Decimal] = {Decimal("0.00"), cash_avail}
            if surv_spend <= cash_avail:
                spend_candidates.add(surv_spend)
            for j in range(1, self._spend_steps):
                frac = Decimal(j) / Decimal(self._spend_steps)
                spend_candidates.add(_q2(cash_avail * frac))
            # Fine resolution right above survival floor so poor agents allocate cleanly
            if cash_avail > surv_spend:
                extra = cash_avail - surv_spend
                for k in (Decimal("0.10"), Decimal("0.25"), Decimal("0.50"), Decimal("0.75"), Decimal("0.90")):
                    spend_candidates.add(_q2(surv_spend + extra * k))

            for spend in sorted(spend_candidates):
                qty = _q4(spend / px)
                end_deposit = _q2(cash_avail - spend)
                end_nw = _q2(end_deposit + non_deposit_net)
                real_nw = _q2(end_nw / px)
                delta_rw = _q2(real_nw - prev_real_nw)
                ev = objective.evaluate(
                    consumption_qty=qty,
                    labor_hours=h,
                    real_net_worth=real_nw,
                    delta_real_wealth=delta_rw,
                    expected_inflation=person.inflation_expectation,
                    perceived_unemployment_rate=perceived_unemployment_rate,
                    bankrupt=(person.status == "insolvent"),
                )
                if best_util is None or ev.total_utility > best_util:
                    best_util = ev.total_utility
                    best_dec = PersonPeriodDecision(
                        person_id=person.person_id,
                        chosen_labor_hours=h,
                        chosen_consumption_qty=qty,
                        chosen_consumption_spend=spend,
                        expected_utility=ev,
                        wants_to_resign=bool(active_employment is not None and h == Decimal("0.00") and wage_rate > Decimal("0")),
                    )

        assert best_dec is not None
        return best_dec


class PersonWorldPool:
    """Multi-tenant in-process runtime hosting N autonomous ``NaturalPerson`` world models."""

    def __init__(self, *, db_url: str = "sqlite:///:memory:") -> None:
        self.runtime = OntologyRuntime(natural_person, db_url=db_url, auto_dispatch=False)
        self.runtime.bind_human_role(NaturalPersonRole)
        self.runtime.bind_human_role(PersonRegistrySteward)
        # Pool infrastructure steward operates across all pooled person_id tenants (each person's own OSDK is strictly RLS-locked)
        self._steward_actor = Actor(actor_id="system:person_pool_steward", role="admin", unmasked=True)
        self._steward_sdk = self.runtime.osdk(self._steward_actor)
        self._person_sdks: dict[str, OSDK] = {}
        self._employments: dict[tuple[str, str], PersonWorkContext] = {}
        self._employer_runtimes: dict[str, OntologyRuntime] = {}

    def close(self) -> None:
        self.runtime.close()

    def register_person(
        self,
        *,
        person_id: str,
        full_name: str,
        skill_tier: str = "general",
        initial_deposit: Decimal = Decimal("0.00"),
        survival_floor: Decimal = Decimal("1.00"),
        crra_gamma: Decimal = Decimal("1.50"),
        leisure_weight: Decimal = Decimal("0.65"),
        wealth_weight: Decimal = Decimal("0.35"),
        loss_aversion: Decimal = Decimal("2.00"),
        max_hours_per_period: Decimal = Decimal("160.00"),
    ) -> OSDK:
        """Create a new sovereign NaturalPerson with strict per-person RLS OSDK handle."""
        self._steward_sdk.actions.invoke(
            "NaturalPersonService.register_person",
            person_id=person_id,
            full_name=full_name,
            skill_tier=skill_tier,
            initial_deposit=_q2(initial_deposit),
            survival_floor=_q2(survival_floor),
            crra_gamma=_q2(crra_gamma),
            leisure_weight=_q2(leisure_weight),
            wealth_weight=_q2(wealth_weight),
            loss_aversion=_q2(loss_aversion),
            max_hours_per_period=_q2(max_hours_per_period),
        )
        actor_id = f"person:{person_id}"
        self.runtime.actors.register(
            actor_id=actor_id,
            display_name=full_name,
            target_name="NaturalPersonRole",
            actor_type="human",
            rls_tags={"person_id": person_id},
            external_identity=person_id,
        )
        p_actor = Actor(
            actor_id=actor_id,
            role="NaturalPersonRole",
            rls_tags={"person_id": person_id},
            unmasked=False,
        )
        sdk = self.runtime.osdk(p_actor)
        self._person_sdks[person_id] = sdk
        return sdk

    def person_osdk(self, person_id: str) -> OSDK:
        """Return the person's strictly RLS-isolated personal world OSDK handle."""
        if person_id not in self._person_sdks:
            raise KeyError(f"Unknown person_id {person_id!r} in PersonWorldPool")
        return self._person_sdks[person_id]

    def list_person_ids(self) -> list[str]:
        return sorted(self._person_sdks.keys())

    def get_person(self, person_id: str) -> NaturalPerson:
        return self.person_osdk(person_id).objects(NaturalPerson).get(person_id)

    def get_balance_sheet(self, person_id: str) -> PersonBalanceSheet:
        return self.person_osdk(person_id).objects(PersonBalanceSheet).get(person_id)

    def get_objective(self, person_id: str) -> PersonObjectiveSpec:
        return build_natural_person_objective(self.get_person(person_id))

    def hire_person_into_enterprise(
        self,
        *,
        person_id: str,
        employer_org: str,
        employer_rt: OntologyRuntime,
        role_name: str,
        wage_rate: Decimal,
        contracted_hours: Decimal = Decimal("80.00"),
        rls_tags: Mapping[str, str] | None = None,
        actor_type: Literal["human", "agent"] = "human",
        incentive_contract: IncentiveContract | None = None,
    ) -> PersonWorkContext:
        """Clock a NaturalPerson into an employer World-Model Instance via in-process OSDK + @sop."""
        person = self.get_person(person_id)
        if role_name not in employer_rt.ontology.roles:
            raise ValueError(f"Employer {employer_org!r} has no declared Role {role_name!r}")

        emp_actor_id = f"person:{person_id}"
        clean_rls = {str(k): str(v) for k, v in dict(rls_tags or {}).items() if v}
        existing = employer_rt.actors.get(emp_actor_id)
        if existing is None:
            employer_rt.actors.register(
                actor_id=emp_actor_id,
                display_name=person.full_name,
                target_name=role_name,
                actor_type=actor_type,
                rls_tags=clean_rls,
                external_identity=person_id,
            )
        else:
            if existing.target_name != role_name:
                raise ValueError(
                    f"Actor {emp_actor_id!r} is already bound to role {existing.target_name!r} in {employer_org!r}"
                )
            employer_rt.actors.update(emp_actor_id, status="active", rls_tags=clean_rls)

        res = self._steward_sdk.actions.invoke(
            "NaturalPersonService.bind_employment",
            person_id=person_id,
            employer_org=employer_org,
            bound_role=role_name,
            wage_rate=_q2(wage_rate),
            contracted_hours=_q2(contracted_hours),
        )
        link_id = str(res.return_value)

        emp_actor = Actor(actor_id=emp_actor_id, role=role_name, rls_tags=clean_rls, unmasked=False)
        emp_osdk = employer_rt.osdk(emp_actor)
        role_sops = tuple(employer_rt.ontology.roles[role_name].sops)
        personal_sops = tuple(natural_person.roles["NaturalPersonRole"].sops)
        personal_objectives = tuple(natural_person.roles["NaturalPersonRole"].objectives)

        ctx = PersonWorkContext(
            person_id=person_id,
            full_name=person.full_name,
            person_osdk=self.person_osdk(person_id),
            personal_sops=personal_sops,
            personal_objectives=personal_objectives,
            employer_org=employer_org,
            employer_role=role_name,
            employer_actor_id=emp_actor_id,
            employer_osdk=emp_osdk,
            employer_sops=role_sops,
            employment_link_id=link_id,
            incentive_contract=incentive_contract,
        )
        self._employments[(person_id, employer_org)] = ctx
        self._employer_runtimes[employer_org] = employer_rt
        return ctx

    def get_work_context(self, person_id: str, employer_org: str | None = None) -> PersonWorkContext:
        """Return active dual-handle work context (or standalone personal context if unemployed)."""
        if employer_org is not None and (person_id, employer_org) in self._employments:
            return self._employments[(person_id, employer_org)]
        for (pid, _org), ctx in self._employments.items():
            if pid == person_id:
                return ctx
        person = self.get_person(person_id)
        return PersonWorkContext(
            person_id=person_id,
            full_name=person.full_name,
            person_osdk=self.person_osdk(person_id),
            personal_sops=tuple(natural_person.roles["NaturalPersonRole"].sops),
        )

    def active_employment_link(self, person_id: str) -> PersonEmploymentLink | None:
        links = self.person_osdk(person_id).objects(PersonEmploymentLink).where(status="active").all()
        return links[0] if links else None

    def terminate_employment(
        self,
        *,
        person_id: str,
        employer_org: str,
        mode: Literal["laid_off", "resigned"] = "laid_off",
    ) -> None:
        """Atomically terminate personal employment link AND revoke employer ActorDirectory access."""
        ctx = self._employments.pop((person_id, employer_org), None)
        if ctx is None:
            raise KeyError(f"No active employment binding for person {person_id!r} at {employer_org!r}")

        if ctx.employment_link_id:
            if mode == "resigned":
                self.person_osdk(person_id).actions.invoke(
                    "PersonEmploymentLink.resign",
                    link_id=ctx.employment_link_id,
                )
            else:
                self._steward_sdk.actions.invoke(
                    "PersonEmploymentLink.lay_off",
                    link_id=ctx.employment_link_id,
                )

        emp_rt = self._employer_runtimes.get(employer_org)
        if emp_rt is not None and ctx.employer_actor_id:
            emp_rt.actors.disable(ctx.employer_actor_id)

    def evaluate_manager_incentive(
        self,
        *,
        person_id: str,
        employer_org: str,
        kpis: Mapping[str, Decimal | float | int],
        prior_consecutive_misses: int = 0,
        auto_terminate_on_breach: bool = True,
    ) -> IncentivePayout:
        """Evaluate an active Principal-Agent IncentiveContract, pay bonus, and optionally fire."""
        ctx = self._employments.get((person_id, employer_org))
        if ctx is None or ctx.incentive_contract is None:
            raise KeyError(f"No IncentiveContract bound for person {person_id!r} at {employer_org!r}")
        payout = ctx.incentive_contract.evaluate_payout(kpis, prior_consecutive_misses=prior_consecutive_misses)
        if payout.total_pay > Decimal("0.00"):
            self.person_osdk(person_id).actions.invoke(
                "NaturalPersonService.credit_income",
                person_id=person_id,
                amount=payout.total_pay,
                income_kind="wage",
            )
        if payout.should_terminate and auto_terminate_on_breach:
            self.terminate_employment(person_id=person_id, employer_org=employer_org, mode="laid_off")
        return payout

    def run_person_period_step(
        self,
        *,
        person_id: str,
        period: int,
        goods_price: Decimal,
        brain: PersonDecisionBrain,
        dividend_income: Decimal = Decimal("0.00"),
        welfare_income: Decimal = Decimal("0.00"),
        tax_rate: Decimal = Decimal("0.00"),
        perceived_unemployment_rate: Decimal = Decimal("0.00"),
        prior_real_net_worth: Decimal | None = None,
    ) -> PersonPeriodDecision:
        """Execute one governed period for a NaturalPerson strictly via in-process ``person_osdk``."""
        psdk = self.person_osdk(person_id)
        person = psdk.objects(NaturalPerson).get(person_id)
        bs = psdk.objects(PersonBalanceSheet).get(person_id)
        obj = build_natural_person_objective(person)
        link = self.active_employment_link(person_id)

        unearned = _q2(Decimal(str(dividend_income)) + Decimal(str(welfare_income)))
        decision = brain.decide_period(
            person=person,
            balance_sheet=bs,
            objective=obj,
            active_employment=link,
            goods_price=goods_price,
            unearned_income=unearned,
            prior_real_net_worth=prior_real_net_worth,
            perceived_unemployment_rate=perceived_unemployment_rate,
        )

        # Credit unearned inflows (dividends & welfare)
        if dividend_income > Decimal("0.00"):
            psdk.actions.invoke(
                "NaturalPersonService.credit_income",
                person_id=person_id,
                amount=_q2(dividend_income),
                income_kind="dividend",
            )
        if welfare_income > Decimal("0.00"):
            psdk.actions.invoke(
                "NaturalPersonService.credit_income",
                person_id=person_id,
                amount=_q2(welfare_income),
                income_kind="welfare",
            )

        # Credit earned wages from active employment
        wage_gross = Decimal("0.00")
        if link is not None and decision.chosen_labor_hours > Decimal("0.00"):
            wage_gross = _q2(decision.chosen_labor_hours * link.wage_rate)
            if wage_gross > Decimal("0.00"):
                psdk.actions.invoke(
                    "NaturalPersonService.credit_income",
                    person_id=person_id,
                    amount=wage_gross,
                    income_kind="wage",
                )

        # Deduct income tax on gross taxable income (wages + dividends)
        tax_paid = _q2((wage_gross + _q2(dividend_income)) * Decimal(str(tax_rate)))
        bs_now = psdk.objects(PersonBalanceSheet).get(person_id)
        tax_paid = min(tax_paid, bs_now.deposit_balance)
        if tax_paid > Decimal("0.00"):
            psdk.actions.invoke(
                "NaturalPersonService.debit_expense",
                person_id=person_id,
                amount=tax_paid,
            )

        # Pay final consumption spend
        bs_after_tax = psdk.objects(PersonBalanceSheet).get(person_id)
        actual_spend = min(decision.chosen_consumption_spend, bs_after_tax.deposit_balance)
        actual_qty = _q4(actual_spend / max(Decimal("0.01"), _q2(goods_price)))
        if actual_spend > Decimal("0.00"):
            psdk.actions.invoke(
                "NaturalPersonService.debit_expense",
                person_id=person_id,
                amount=actual_spend,
            )

        # Settle period utility ledger atomically
        bs_end = psdk.objects(PersonBalanceSheet).get(person_id)
        px = max(Decimal("0.01"), _q2(goods_price))
        real_nw_end = _q2(bs_end.net_worth / px)
        prev_rnw = prior_real_net_worth if prior_real_net_worth is not None else real_nw_end
        psdk.actions.invoke(
            "NaturalPersonService.settle_period_utility",
            person_id=person_id,
            period=period,
            labor_hours=decision.chosen_labor_hours,
            consumption_qty=actual_qty,
            consumption_spend=actual_spend,
            price_level=px,
            wage_income=wage_gross,
            dividend_income=_q2(dividend_income),
            welfare_income=_q2(welfare_income),
            tax_paid=tax_paid,
            delta_real_wealth=_q2(real_nw_end - prev_rnw),
            perceived_unemployment_rate=_q4(perceived_unemployment_rate),
        )
        return decision

    def gini_coefficient_net_worth(self) -> Decimal:
        """Compute exact net-worth Gini coefficient across all pooled natural persons."""
        vals = sorted(
            max(Decimal("0.00"), self._steward_sdk.objects(PersonBalanceSheet).get(pid).net_worth)
            for pid in self.list_person_ids()
        )
        n = len(vals)
        if n == 0:
            return Decimal("0.0000")
        total = sum(vals, Decimal("0.00"))
        if total <= Decimal("0.00"):
            return Decimal("0.0000")
        weighted = sum(Decimal(2 * (i + 1) - n - 1) * v for i, v in enumerate(vals))
        return _q4(weighted / (Decimal(n) * total))


class DeepSeekOSDKPersonBrain:
    """True Open-Teleology Natural Person Brain powered by DeepSeek over ``NaturalPersonRole`` OSDK.

    Unlike the fast mathematical grid optimizer (System 1), this System-2 brain:
    1. Boots a real in-memory ``PersonWorldPool`` (``OntologyRuntime(natural_person)``);
    2. Compiles ``NaturalPersonRole``'s live ``@sop`` AND ``@objective`` declarations into DeepSeek's
       system prompt alongside each individual's strictly RLS-isolated private balance sheet;
    3. Lets DeepSeek natively call real ``NaturalPersonRole`` OSDK tools
       (``update_inflation_expectation``, ``submit_life_plan`` -> ``PersonEmploymentLink.resign``),
       and reconciles realized period flows through ``NaturalPersonService`` OSDK under full
       double-entry balance-sheet invariants and RLS isolation — ZERO browser, 100% in-process OSDK!
    """

    def __init__(
        self,
        *,
        model: str = "deepseek-chat",
        base_url: str | None = None,
        api_key: str | None = None,
        timeout_seconds: int = 30,
        temperature: float = 0.2,
    ) -> None:
        self.model = model
        try:
            from openontology.runtime.llm_provider import load_llm_env

            _llm_env = load_llm_env()
        except Exception:
            _llm_env = dict(os.environ)
        self.base_url = (base_url or _llm_env.get("DEEPSEEK_BASE_URL") or "https://api.deepseek.com").rstrip("/")
        self.api_key = api_key or _llm_env.get("OO_SIM_API_KEY") or _llm_env.get("DEEPSEEK_API_KEY") or ""
        self.timeout_seconds = timeout_seconds
        self.temperature = temperature
        self._fallback = BoundedRationalityPersonBrain(labor_grid_steps=6, spend_grid_steps=16)

        self._pool = PersonWorldPool(db_url="sqlite:///:memory:")
        self._lock = threading.Lock()
        self._active_link_ids: dict[str, str] = {}

        # Compile live NaturalPersonRole @sop + @objective directly from pure PIM ontology metadata!
        role_spec = natural_person.roles["NaturalPersonRole"]
        sop_text = "\n".join(f"- [{s.trigger or s.name}] {s.instructions}" for s in role_spec.sops)
        obj_text = "\n".join(
            f"- [{o.mode}/{o.metric or o.name}] 目标：{o.goal}\n  细则：{o.instructions}"
            for o in role_spec.objectives
        )
        self.role_system_prompt = (
            "你是一个虚拟社会中拥有独立主权与私产的自然人，合法担任「自然人自主岗（NaturalPersonRole）」，"
            "严格受本体论复式记账红线与行级隐私隔离约束。\n\n"
            f"【岗位操作指引（@sop）】\n{sop_text}\n\n"
            f"【意志律目标函数（@objective）】\n{obj_text}\n\n"
            "【行动要求】\n"
            "你必须通过函数工具 `commit_life_decision` 提交本期的真实 OSDK 业务决策（包括根据快讯更新你的主观通胀预期 "
            "`updated_inflation_expectation`、工时 `labor_hours`、消费金额 `consumption_spend`、股市态度 `equity_stance` 与是否辞职 `resign_job`）。"
            "严禁超出可用现金透支消费；若税后报酬过低且有充足保障/闲暇更划算，可减少工时或将 `resign_job` 设为 true 主动辞职。"
        )

        # Auditable telemetry counters
        self.llm_calls: int = 0
        self.llm_fallbacks: int = 0
        self.osdk_actions_committed: int = 0
        self.osdk_rejections_caught: int = 0
        self.voluntary_resignations: int = 0
        self.expectation_updates: int = 0
        self.equity_buy_signals: int = 0
        self.equity_sell_signals: int = 0
        self.last_balance_sheet_drift: Decimal = Decimal("0.00")
        self.sample_rationales: list[dict[str, Any]] = []

    def close(self) -> None:
        with self._lock:
            self._pool.close()

    def sync_world_init(
        self,
        persons: Sequence[Any],
        deposits: Mapping[str, Decimal],
        firms_by_id: Mapping[str, Any],
    ) -> None:
        """Register all simulated natural persons & initial jobs into the live OSDK OntologyRuntime."""
        with self._lock:
            for p in persons:
                pid = p.person_id
                dep = _q2(deposits.get(pid, Decimal("0.00")))
                tier_map = {"high": "executive", "mid": "skilled", "low": "general"}
                self._pool.register_person(
                    person_id=pid,
                    full_name=f"{pid}({p.tier})",
                    skill_tier=tier_map.get(p.tier, "general"),
                    initial_deposit=dep,
                    survival_floor=p.survival_floor,
                    crra_gamma=p.crra_gamma,
                    leisure_weight=p.leisure_weight,
                    wealth_weight=p.wealth_weight,
                    loss_aversion=p.loss_aversion,
                    max_hours_per_period=p.max_hours,
                )
                self.osdk_actions_committed += 1
                if getattr(p, "employer_id", None) and p.employer_id in firms_by_id:
                    emp = firms_by_id[p.employer_id]
                    res = self._pool._steward_sdk.actions.invoke(
                        "NaturalPersonService.bind_employment",
                        person_id=pid,
                        employer_org=emp.firm_id,
                        bound_role="Worker",
                        wage_rate=_q2(emp.wage_rate * p.skill_wage_mult),
                        contracted_hours=Decimal("60.00"),
                    )
                    self._active_link_ids[pid] = str(res.return_value)
                    self.osdk_actions_committed += 1

    def sync_period_settlement(
        self,
        *,
        person_id: str,
        period: int,
        target_deposit: Decimal,
        labor_hours: Decimal,
        consumption_qty: Decimal,
        consumption_spend: Decimal,
        goods_price: Decimal,
        perceived_unemployment_rate: Decimal,
        employer_org: str | None = None,
        wage_rate: Decimal = Decimal("0.00"),
    ) -> None:
        """Reconcile realized period flows into the real SQLite ``OntologyRuntime`` via ``NaturalPersonRole`` OSDK."""
        with self._lock:
            psdk = self._pool.person_osdk(person_id)
            bs = psdk.objects(PersonBalanceSheet).get(person_id)
            if bs is None:
                return
            # Ensure employment link mirrors current employer if rehired
            if employer_org and person_id not in self._active_link_ids:
                res = self._pool._steward_sdk.actions.invoke(
                    "NaturalPersonService.bind_employment",
                    person_id=person_id,
                    employer_org=employer_org,
                    bound_role="Worker",
                    wage_rate=max(Decimal("1.00"), _q2(wage_rate)),
                    contracted_hours=Decimal("60.00"),
                )
                self._active_link_ids[person_id] = str(res.return_value)
                self.osdk_actions_committed += 1
            elif not employer_org and person_id in self._active_link_ids:
                self._active_link_ids.pop(person_id, None)

            # Reconcile exact deposit delta via governed credit_income / debit_expense (strictly non-negative!)
            delta = _q2(target_deposit - bs.deposit_balance)
            if delta > Decimal("0.00"):
                psdk.actions.invoke(
                    "NaturalPersonService.credit_income",
                    person_id=person_id,
                    amount=delta,
                    income_kind="wage",
                )
                self.osdk_actions_committed += 1
            elif delta < Decimal("0.00"):
                psdk.actions.invoke(
                    "NaturalPersonService.debit_expense",
                    person_id=person_id,
                    amount=abs(delta),
                )
                self.osdk_actions_committed += 1

            psdk.actions.invoke(
                "NaturalPersonService.settle_period_utility",
                person_id=person_id,
                period=period,
                labor_hours=_q2(labor_hours),
                consumption_qty=_q2(consumption_qty),
                consumption_spend=_q2(consumption_spend),
                price_level=max(Decimal("0.01"), _q2(goods_price)),
                perceived_unemployment_rate=_q4(perceived_unemployment_rate),
            )
            self.osdk_actions_committed += 1

    def verify_balance_sheet_drift(self, deposits: Mapping[str, Decimal]) -> Decimal:
        """Verify max exact drift between macro SFC bank ledger and live SQLite PersonBalanceSheet."""
        with self._lock:
            max_d = Decimal("0.00")
            for pid in self._pool.list_person_ids():
                bs = self._pool._steward_sdk.objects(PersonBalanceSheet).get(pid)
                d = abs(_q2(bs.deposit_balance - deposits.get(pid, Decimal("0.00"))))
                if d > max_d:
                    max_d = d
            self.last_balance_sheet_drift = max_d
            return max_d

    def _call_deepseek_tools(self, user_prompt: str) -> list[dict[str, Any]]:
        if not self.api_key:
            raise RuntimeError("DEEPSEEK_API_KEY not configured")
        tools = [
            {
                "type": "function",
                "function": {
                    "name": "commit_life_decision",
                    "description": "提交本期自然人自主岗（NaturalPersonRole）的真实 OSDK 业务决策：更新主观通胀预期、工时、消费金额、股市操作、是否主动辞职与中文理由",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "updated_inflation_expectation": {"type": "number", "description": "基于本期宏观快讯更新后的主观通胀预期（小数，如 -0.10 表示通缩 10%，+0.02 表示通胀 2%）"},
                            "labor_hours": {"type": "number", "description": "本期决定工作的工时（0 到雇主提供的上限；若高额UBI/高税下不愿多工作可减少工时或设 0）"},
                            "consumption_spend": {"type": "number", "description": "本期计划用于购买消费品的现金金额（元，不得超过存款+税后工资）"},
                            "equity_stance": {"type": "string", "enum": ["buy", "hold", "sell"], "description": "本期对企业股票的态度：有闲置资金/放水看好时加仓(buy)、常态观望(hold)、危机恐慌避险时减仓变现(sell)"},
                            "resign_job": {"type": "boolean", "description": "是否调用 PersonEmploymentLink.resign 主动辞职离岗（若高税负且有充足无条件 UBI 或报酬过低可选 true，常规为 false）"},
                            "rationale_zh": {"type": "string", "description": "30~60 字自然中文理由，说明为何做此工时、消费与资产决策"},
                        },
                        "required": [
                            "updated_inflation_expectation",
                            "labor_hours",
                            "consumption_spend",
                            "equity_stance",
                            "resign_job",
                            "rationale_zh",
                        ],
                    },
                },
            },
        ]
        payload = {
            "model": self.model,
            "temperature": self.temperature,
            "tools": tools,
            "tool_choice": {"type": "function", "function": {"name": "commit_life_decision"}},
            "messages": [
                {"role": "system", "content": self.role_system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        url = f"{self.base_url}/chat/completions"
        last_err: Exception | None = None
        for attempt in range(2):
            try:
                req = urllib.request.Request(
                    url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                msg = body["choices"][0]["message"]
                tcalls = msg.get("tool_calls") or []
                if tcalls:
                    return tcalls
                # Fallback if model returned JSON text instead of tool_calls
                content = (msg.get("content") or "").strip()
                if content.startswith("{"):
                    return [{"function": {"name": "commit_life_decision", "arguments": content}}]
                raise RuntimeError(f"No tool_calls in DeepSeek response: {content[:120]}")
            except Exception as exc:
                last_err = exc
                if attempt == 0:
                    continue
        raise RuntimeError(f"DeepSeek tool call failed: {last_err}")

    def decide_period(
        self,
        *,
        person: NaturalPerson,
        balance_sheet: PersonBalanceSheet,
        objective: PersonObjectiveSpec,
        active_employment: PersonEmploymentLink | None,
        goods_price: Decimal,
        unearned_income: Decimal = Decimal("0.00"),
        prior_real_net_worth: Decimal | None = None,
        perceived_unemployment_rate: Decimal = Decimal("0.00"),
        macro_headline: str = "",
        period: int = 1,
    ) -> PersonPeriodDecision:
        px = max(Decimal("0.01"), _q2(goods_price))
        max_offer_h = (
            min(person.max_hours_per_period, active_employment.contracted_hours)
            if active_employment is not None and active_employment.status == "active"
            else Decimal("0.00")
        )
        net_wage = active_employment.wage_rate if active_employment is not None else Decimal("0.00")
        surv_spend = _q2(person.survival_floor * px)
        tier_label = "高净值投资者" if balance_sheet.net_worth >= Decimal("1500") else ("中产家庭" if balance_sheet.net_worth >= Decimal("350") else "底层工薪家庭")

        user_prompt = (
            f"【第 {period} 期 · 你的私有账本与岗位信息】\n"
            f"- 身份：{person.person_id}（{tier_label}）\n"
            f"- 银行存款：{balance_sheet.deposit_balance} 元；股票市值：{balance_sheet.equity_market_value} 元；个人净资产：{balance_sheet.net_worth} 元\n"
            f"- 当前偏好参数：风险厌恶 γ={person.crra_gamma}，闲暇权重={person.leisure_weight}，预防性储蓄权重={person.wealth_weight}，损失厌恶 λ={person.loss_aversion}\n"
            f"- 在岗状态：{'在岗（雇主 ' + active_employment.employer_org + '，税后时薪 ' + str(net_wage) + ' 元/小时，本期最高可工作 ' + str(max_offer_h) + ' 小时；总时间上限 ' + str(person.max_hours_per_period) + ' 小时）' if active_employment else '当前无业（工时上限 0）'}\n"
            f"- 消费品单价：{px} 元/篮；刚性生存底线：{person.survival_floor} 篮（约 {surv_spend} 元）\n"
            f"- 你当前的主观通胀预期：{float(person.inflation_expectation) * 100:+.1f}%；感知全社会失业率：{float(perceived_unemployment_rate) * 100:.1f}%\n"
            f"- 本期公开宏观快讯：{macro_headline or '经济平稳运行，信用与物价无重大突发异常。'}\n\n"
            "请依据你的 @objective 效用目标，权衡消费满足感、闲暇时间、预防性现金安全垫与股票收益，调用工具完成本期决策。"
        )

        called_tools: list[str] = []
        updated_pi: Decimal | None = None
        chosen_h = Decimal("0.00")
        chosen_spend = Decimal("0.00")
        stance: Literal["hold", "buy", "sell"] = "hold"
        resign_flag = False
        rationale = ""

        try:
            tcalls = self._call_deepseek_tools(user_prompt)
            with self._lock:
                self.llm_calls += 1
            parsed_commit: dict[str, Any] | None = None
            for tc in tcalls:
                fn = tc.get("function") or {}
                fname = str(fn.get("name") or "")
                raw_args = fn.get("arguments") or "{}"
                fargs = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                if fname == "update_inflation_expectation":
                    raw_pi = max(-0.30, min(0.30, float(fargs.get("inflation_expectation", 0.0))))
                    updated_pi = _q4(raw_pi)
                    with self._lock:
                        try:
                            psdk = self._pool.person_osdk(person.person_id)
                            psdk.actions.invoke(
                                "NaturalPerson.update_inflation_expectation",
                                person_id=person.person_id,
                                inflation_expectation=updated_pi,
                            )
                            self.osdk_actions_committed += 1
                            self.expectation_updates += 1
                            called_tools.append("NaturalPerson.update_inflation_expectation")
                        except Exception:
                            self.osdk_rejections_caught += 1
                elif fname == "commit_life_decision":
                    parsed_commit = fargs

            if parsed_commit is None:
                raise RuntimeError("DeepSeek did not invoke commit_life_decision")

            if "updated_inflation_expectation" in parsed_commit and parsed_commit["updated_inflation_expectation"] is not None:
                raw_pi = max(-0.30, min(0.30, float(parsed_commit["updated_inflation_expectation"])))
                cand_pi = _q4(raw_pi)
                if cand_pi != person.inflation_expectation:
                    updated_pi = cand_pi
                    with self._lock:
                        try:
                            psdk = self._pool.person_osdk(person.person_id)
                            psdk.actions.invoke(
                                "NaturalPerson.update_inflation_expectation",
                                person_id=person.person_id,
                                inflation_expectation=updated_pi,
                            )
                            self.osdk_actions_committed += 1
                            self.expectation_updates += 1
                            called_tools.append("NaturalPerson.update_inflation_expectation")
                        except Exception:
                            self.osdk_rejections_caught += 1

            raw_h = max(0.0, min(float(max_offer_h), float(parsed_commit.get("labor_hours", 0.0))))
            resign_flag = bool(parsed_commit.get("resign_job", False)) and (active_employment is not None)
            if resign_flag:
                raw_h = 0.0
                with self._lock:
                    lid = self._active_link_ids.get(person.person_id)
                    if lid:
                        try:
                            psdk = self._pool.person_osdk(person.person_id)
                            psdk.actions.invoke("PersonEmploymentLink.resign", link_id=lid)
                            self._active_link_ids.pop(person.person_id, None)
                            self.osdk_actions_committed += 1
                            self.voluntary_resignations += 1
                            called_tools.append("PersonEmploymentLink.resign")
                        except Exception:
                            self.osdk_rejections_caught += 1

            chosen_h = _q2(raw_h)
            max_cash = _q2(balance_sheet.deposit_balance + _q2(unearned_income) + _q2(chosen_h * net_wage))
            raw_spend = max(0.0, min(float(max_cash), float(parsed_commit.get("consumption_spend", 0.0))))
            chosen_spend = _q2(raw_spend)
            raw_stance = str(parsed_commit.get("equity_stance") or "hold").strip().lower()
            stance = raw_stance if raw_stance in ("buy", "hold", "sell") else "hold"  # type: ignore[assignment]
            rationale = str(parsed_commit.get("rationale_zh") or "")[:120]
            called_tools.append("NaturalPersonRole.commit_life_decision")

            with self._lock:
                if stance == "buy":
                    self.equity_buy_signals += 1
                elif stance == "sell":
                    self.equity_sell_signals += 1
                if (
                    rationale
                    and len(self.sample_rationales) < 24
                    and sum(1 for r in self.sample_rationales if r["period"] == period) < 3
                ):
                    self.sample_rationales.append(
                        {
                            "period": period,
                            "person_id": person.person_id,
                            "tier": tier_label,
                            "labor_hours": float(chosen_h),
                            "consumption_spend": float(chosen_spend),
                            "equity_stance": stance,
                            "resign_job": resign_flag,
                            "updated_inflation_expectation": float(updated_pi) if updated_pi is not None else float(person.inflation_expectation),
                            "rationale_zh": rationale,
                            "osdk_tools": list(called_tools),
                        }
                    )

            qty = _q4(chosen_spend / px)
            end_dep = max(Decimal("0.00"), _q2(max_cash - chosen_spend))
            end_nw = _q2(end_dep + balance_sheet.equity_market_value + balance_sheet.bond_holding_value - balance_sheet.loan_principal)
            real_nw = _q2(end_nw / px)
            prev_rnw = prior_real_net_worth if prior_real_net_worth is not None else _q2(balance_sheet.net_worth / px)
            ev = objective.evaluate(
                consumption_qty=qty,
                labor_hours=chosen_h,
                real_net_worth=real_nw,
                delta_real_wealth=_q2(real_nw - prev_rnw),
                expected_inflation=(updated_pi if updated_pi is not None else person.inflation_expectation),
                perceived_unemployment_rate=perceived_unemployment_rate,
                bankrupt=(person.status == "insolvent"),
            )
            return PersonPeriodDecision(
                person_id=person.person_id,
                chosen_labor_hours=chosen_h,
                chosen_consumption_qty=qty,
                chosen_consumption_spend=chosen_spend,
                expected_utility=ev,
                wants_to_resign=resign_flag,
                equity_stance=stance,
                rationale_zh=rationale,
                osdk_tools_called=tuple(called_tools),
                updated_inflation_expectation=updated_pi,
            )
        except Exception:
            with self._lock:
                self.llm_fallbacks += 1
            return self._fallback.decide_period(
                person=person,
                balance_sheet=balance_sheet,
                objective=objective,
                active_employment=active_employment,
                goods_price=goods_price,
                unearned_income=unearned_income,
                prior_real_net_worth=prior_real_net_worth,
                perceived_unemployment_rate=perceived_unemployment_rate,
            )


__all__ = [
    "PersonWorkContext",
    "PersonPeriodDecision",
    "PersonDecisionBrain",
    "BoundedRationalityPersonBrain",
    "DeepSeekOSDKPersonBrain",
    "PersonWorldPool",
]
