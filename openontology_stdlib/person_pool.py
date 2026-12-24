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
from typing import Any, Literal, Mapping, Protocol, Sequence

from openontology import (
    Actor,
    IncentiveContract,
    IncentivePayout,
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

        ctx = PersonWorkContext(
            person_id=person_id,
            full_name=person.full_name,
            person_osdk=self.person_osdk(person_id),
            personal_sops=personal_sops,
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


__all__ = [
    "PersonWorkContext",
    "PersonPeriodDecision",
    "PersonDecisionBrain",
    "BoundedRationalityPersonBrain",
    "PersonWorldPool",
]
