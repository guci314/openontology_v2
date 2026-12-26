"""Virtual Society v3 — Stock-Flow Consistent Micro-to-Macro Economic Laboratory (RFC-0008).

Strictly implements the orthogonal **Causality (objective-free SFC ledgers) x Teleology
(bounded-rational NaturalPerson & organizational objectives)** architecture:
* Zero browser overhead — all entities run in-process via double-entry SFC rules with
  optional full SQLite ``OntologyRuntime`` OSDK mirror mode (verified 0.00 drift!).
* Strict per-period L0 Stock-Flow Consistent (SFC) invariants:
  1. ``M2 == sum(all deposit accounts)`` (error == 0.00)
  2. ``Commercial Bank Assets == Liabilities + Equity`` (error == 0.00)
  3. ``Central Bank Assets == Liabilities + Equity`` (error == 0.00)
  4. ``Sum(equity shares per listed firm) == 10,000 bps``
  5. ``Sovereign debt ledger == sum(outstanding bonds)`` (error == 0.00)
* Supports **Inductive Macroeconomic Theorem Proofs** across 8 classic economic laws
  (Monetary Transmission, Fisher Debt-Deflation & Liquidity Trap, Heterogeneous MPC Fiscal
  Multiplier, Welfare Labor-Leisure Tradeoff, Natural Monopoly vs SOE Agency Efficiency
  Frontier, Cantillon Asset-Price Inflation / Wealth Inequality, Barro Productive Public
  Goods Inverted-U Curve, and Financial Accelerator / Lender-of-Last-Resort Contagion).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import math
import random
from dataclasses import dataclass, field as dc_field
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Literal, Sequence

from pydantic import BaseModel, ConfigDict, Field

from openontology import (
    Actor,
    PersonObjectiveSpec,
    SurvivalFloorSpec,
)
from openontology.federation import (
    ADICOExecutionEvent,
    MacroVitalSigns,
    SocietyCharter,
    compute_adico_effective_cit_rate,
    compute_hhi,
    evaluate_adico_antitrust_clauses,
    evaluate_adico_counter_cyclical_rescue,
    evaluate_adico_repeat_offender_clauses,
    evaluate_macro_sustainability,
)
from openontology.runtime import OntologyRuntime
from .l1.capital_formation import capital_formation
from .l1.credit_banking import (
    CentralBankBalanceSheet,
    CommercialBankLedger,
    CustomerDepositAccount,
    credit_banking,
)
from .l1.equity_exchange import (
    EquityOrderInput,
    clear_call_auction,
    equity_exchange,
)
from .l1.natural_person import (
    NaturalPerson,
    PersonBalanceSheet,
    PersonEmploymentLink,
)
from .l1.public_goods_fiscal import compute_tfp_multiplier, public_goods_fiscal
from .person_pool import BoundedRationalityPersonBrain
from .registry import compose_ontology


def _q2(val: Decimal | float | int) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _q4(val: Decimal | float | int) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


MonetaryRegime = Literal["FIXED_GOLD", "ENDOGENOUS_CREDIT", "TAYLOR_QE"]
WelfareRegime = Literal["NONE", "UNIVERSAL_UBI", "MEANS_TESTED_WELFARE", "TOP_TAX_CUT", "JOB_GUARANTEE_SOE"]
OwnershipMode = Literal["private", "soe"]


class MacroLabConfig(BaseModel):
    """Complete parameter configuration for one Virtual Society v3 macro simulation world."""

    model_config = ConfigDict(frozen=True)

    scenario_name: str = "baseline"
    seed: int = 42
    periods: int = Field(default=24, ge=4, le=200)
    n_persons: int = Field(default=40, ge=10, le=500)

    # Monetary & Banking regime
    monetary_regime: MonetaryRegime = "ENDOGENOUS_CREDIT"
    policy_rate: Decimal = Field(default=Decimal("0.0300"), ge=Decimal("0.0000"), le=Decimal("0.4000"))
    min_car_ratio: Decimal = Field(default=Decimal("0.0800"), ge=Decimal("0.0100"), le=Decimal("0.5000"))
    min_reserve_ratio: Decimal = Field(default=Decimal("0.1000"), ge=Decimal("0.0100"), le=Decimal("0.5000"))
    initial_bank_reserves: Decimal = Field(default=Decimal("25000.00"))
    initial_bank_bonds: Decimal = Field(default=Decimal("10000.00"))
    enable_qe_backstop: bool = False
    liquidity_injection_to_rich: Decimal = Field(
        default=Decimal("0.00"),
        description="Optional per-period asset-purchase/Cantillon liquidity flow into top-wealth accounts",
    )

    # Industrial & Ownership structure (SOE vs Private)
    upstream_ownership: OwnershipMode = "private"
    downstream_ownership: OwnershipMode = "private"
    n_upstream_firms: int = Field(default=2, ge=1, le=5)
    n_downstream_firms: int = Field(default=3, ge=1, le=8)
    upstream_fixed_cost: Decimal = Field(default=Decimal("320.00"))
    downstream_fixed_cost: Decimal = Field(default=Decimal("90.00"))
    upstream_public_utility_pricing: bool = False
    soe_efficiency_factor: Decimal = Field(default=Decimal("0.9000"), gt=Decimal("0.1000"), le=Decimal("1.0000"))
    soe_soft_budget_backstop: bool = True
    soe_dividend_to_state_ratio: Decimal = Field(default=Decimal("0.5000"))

    # Fiscal, Tax, Public Goods & Welfare regime
    tax_rate: Decimal = Field(default=Decimal("0.1800"), ge=Decimal("0.0000"), le=Decimal("0.7500"))
    public_goods_budget_share: Decimal = Field(default=Decimal("0.4500"), ge=Decimal("0.0000"), le=Decimal("1.0000"))
    tfp_elasticity: Decimal = Field(default=Decimal("0.2200"), ge=Decimal("0.0000"), le=Decimal("1.0000"))
    welfare_regime: WelfareRegime = "MEANS_TESTED_WELFARE"
    welfare_budget_per_period: Decimal = Field(default=Decimal("600.00"), ge=Decimal("0.00"))
    allow_deficit_bonds: bool = True
    bond_coupon_rate: Decimal = Field(default=Decimal("0.0250"))

    # Behavioral & Shock controls
    exogenous_tfp_growth_per_period: Decimal = Field(default=Decimal("0.0000"))
    expectation_shock_period: int = Field(default=0, description="Period to inject deflationary panic shock (0=disabled)")
    expectation_shock_delta: Decimal = Field(default=Decimal("0.0000"))
    credit_crunch_period: int = Field(default=0, description="Period to tighten CAR or trigger corporate default shock")
    credit_crunch_car_ratio: Decimal = Field(default=Decimal("0.3000"))
    corporate_default_shock_period: int = Field(default=0, description="Period to trigger exogenous revenue collapse on firm 0")
    precautionary_sensitivity: Decimal = Field(default=Decimal("2.50"))
    leisure_weight: Decimal = Field(default=Decimal("0.65"))
    crra_gamma: Decimal = Field(default=Decimal("1.20"))

    # Optional full SQLite OntologyRuntime double-entry mirror for audit/equivalence tests
    verify_with_osdk_runtime: bool = False

    # Unified v2 × v3 Institutional Charter, De-Godified Compliance & Live 4-Authority China Federation (RFC-0009)
    charter: SocietyCharter | None = None
    firm_tax_compliance_map: dict[str, Decimal] = Field(
        default_factory=dict,
        description="Optional per-firm voluntary CIT compliance ratio in [0, 1] (de-godified tax evasion testing)",
    )
    enable_cn_authorities: bool = Field(
        default=False,
        description="When True, mounts all 4 SIGN_OFF China Public Authority OntologyRuntimes (SAMR/Tax/Clearing/Arbitration)",
    )

    @classmethod
    def from_charter(cls, charter: SocietyCharter, **overrides: Any) -> "MacroLabConfig":
        """Compile a declarative ``SocietyCharter`` directly into a unified ``MacroLabConfig``."""
        up_bps = charter.ownership_bps_for("upstream")
        if up_bps == 0 and charter.sector_rule("upstream") is None:
            up_bps = charter.ownership_bps_for("upstream_extraction")
        dn_bps = charter.ownership_bps_for("downstream")
        if dn_bps == 0 and charter.sector_rule("downstream") is None:
            dn_bps = charter.ownership_bps_for("downstream_manufacturing")
        up_util = charter.is_public_utility_sector("upstream") or charter.is_public_utility_sector("upstream_extraction")
        up_rule = charter.sector_rule("upstream") or charter.sector_rule("upstream_extraction")
        n_up = 1 if (up_rule is not None and up_rule.entry_mode == "state_monopoly") else 2
        pit_rate = charter.personal_income_tax_rate if charter.personal_income_tax_rate is not None else charter.cit_rate
        base_kw: dict[str, Any] = {
            "scenario_name": charter.charter_id,
            "charter": charter,
            "monetary_regime": charter.monetary.regime,
            "policy_rate": charter.monetary.policy_rate,
            "min_car_ratio": charter.monetary.min_car_ratio,
            "min_reserve_ratio": charter.monetary.min_reserve_ratio,
            "enable_qe_backstop": charter.monetary.enable_qe_backstop,
            "liquidity_injection_to_rich": charter.monetary.liquidity_injection_to_rich,
            "upstream_ownership": "soe" if up_bps >= 5000 else "private",
            "downstream_ownership": "soe" if dn_bps >= 5000 else "private",
            "n_upstream_firms": n_up,
            "upstream_public_utility_pricing": up_util,
            "soe_efficiency_factor": charter.soe_efficiency_factor,
            "soe_soft_budget_backstop": charter.soe_soft_budget_backstop,
            "soe_dividend_to_state_ratio": charter.min_dividend_for("upstream"),
            "tax_rate": pit_rate,
            "public_goods_budget_share": charter.welfare.public_goods_budget_share,
            "welfare_regime": charter.welfare.regime,
            "welfare_budget_per_period": charter.welfare.budget_per_period,
            "allow_deficit_bonds": charter.welfare.allow_deficit_bonds,
            "bond_coupon_rate": charter.welfare.bond_coupon_rate,
        }
        base_kw.update(overrides)
        return cls(**base_kw)


class MacroPeriodMetrics(BaseModel):
    """Complete per-period macroeconomic dashboard + L0 SFC conservation audit."""

    model_config = ConfigDict(frozen=True)

    period: int
    cpi: Decimal
    ppi: Decimal
    cpi_inflation: Decimal
    real_gdp: Decimal
    nominal_gdp: Decimal
    capacity_utilization: Decimal
    total_capex: Decimal
    m0_base_money: Decimal
    m2_money_supply: Decimal
    money_velocity: Decimal
    total_loans: Decimal
    macro_leverage: Decimal
    policy_rate: Decimal
    bank_equity: Decimal
    bank_car: Decimal
    bank_npl_cumulative: Decimal
    credit_rejections: int
    unemployment_rate: Decimal
    labor_participation_rate: Decimal
    total_labor_hours: Decimal
    total_consumption_qty: Decimal
    total_consumption_spend: Decimal
    gini_net_worth: Decimal
    bottom20_survival_rate: Decimal
    equity_price_index: Decimal
    equity_market_cap: Decimal
    active_firms: int
    bankrupt_firms_cumulative: int
    fiscal_tax_revenue: Decimal
    fiscal_welfare_spend: Decimal
    fiscal_public_goods_spend: Decimal
    fiscal_deficit: Decimal
    sovereign_debt: Decimal
    tfp_multiplier: Decimal
    # Strict L0 SFC Conservation Errors (MUST all be 0.00!)
    m2_conservation_error: Decimal
    bank_balance_error: Decimal
    cb_balance_error: Decimal
    equity_share_error: int


class MacroLabReport(BaseModel):
    """Full trajectory & summary metrics of a VirtualSocietyV3 simulation run."""

    model_config = ConfigDict(frozen=True)

    scenario_name: str
    config: MacroLabConfig
    periods: list[MacroPeriodMetrics]
    all_sfc_invariants_exact_zero: bool
    max_conservation_error: Decimal
    avg_real_gdp: Decimal
    final_real_gdp: Decimal
    avg_cpi: Decimal
    final_cpi: Decimal
    cumulative_cpi_inflation: Decimal
    avg_ppi: Decimal
    avg_unemployment_rate: Decimal
    avg_labor_participation: Decimal
    total_cumulative_capex: Decimal
    final_m2: Decimal
    avg_money_velocity: Decimal
    final_equity_index: Decimal
    equity_to_cpi_ratio: Decimal
    final_gini: Decimal
    final_bottom20_survival_rate: Decimal
    total_bankruptcies: int
    total_credit_rejections: int
    final_sovereign_debt: Decimal
    final_tfp: Decimal
    osdk_mirror_verified: bool = False
    osdk_mirror_max_drift: Decimal = Decimal("0.00")
    charter_id: str | None = None
    adico_events: list[dict[str, Any]] = Field(default_factory=list)
    authority_audit_summary: dict[str, Any] | None = None
    macro_sustainability: dict[str, Any] | None = None


@dataclass
class _SimPerson:
    person_id: str
    tier: str  # "high" | "mid" | "low"
    skill_wage_mult: Decimal
    survival_floor: Decimal
    crra_gamma: Decimal
    leisure_weight: Decimal
    wealth_weight: Decimal
    loss_aversion: Decimal
    max_hours: Decimal
    inflation_expectation: Decimal = Decimal("0.0000")
    employer_id: str | None = None
    prior_real_net_worth: Decimal = Decimal("0.00")
    last_consumption_qty: Decimal = Decimal("0.00")
    last_labor_hours: Decimal = Decimal("0.00")
    last_utility: Decimal = Decimal("0.0000")


@dataclass
class _SimFirm:
    firm_id: str
    sector: str  # "upstream" | "downstream"
    ownership: OwnershipMode
    public_utility_pricing: bool
    capacity_units: Decimal
    book_value: Decimal
    depreciation_rate: Decimal
    fixed_sunk_cost: Decimal
    marginal_labor_per_unit: Decimal
    efficiency_eta: Decimal
    price: Decimal
    wage_rate: Decimal
    inventory: Decimal = Decimal("0.00")
    last_sales_qty: Decimal = Decimal("0.00")
    last_output_qty: Decimal = Decimal("0.00")
    last_profit: Decimal = Decimal("0.00")
    last_dividend: Decimal = Decimal("0.00")
    active: bool = True
    consecutive_losses: int = 0
    evasion_strikes: int = 0
    consecutive_dominant_periods: int = 0
    last_capex_spent: Decimal = Decimal("0.00")


@dataclass
class _SimLoan:
    loan_id: str
    borrower_id: str
    principal_remaining: Decimal
    interest_rate: Decimal
    maturity_period: int
    status: str = "active"


@dataclass
class _SimBond:
    bond_id: str
    holder_id: str
    face_value: Decimal
    coupon_rate: Decimal
    status: str = "outstanding"


class _SFCWorldState:
    """Exact double-entry SFC ledger state mirroring the 4 Phase-2 L1 ontologies 1:1."""

    def __init__(self, cfg: MacroLabConfig) -> None:
        self.cfg = cfg
        self.rng = random.Random(cfg.seed)
        self.brain = BoundedRationalityPersonBrain(labor_grid_steps=6, spend_grid_steps=16)

        # Central Bank
        self.policy_rate = _q4(cfg.policy_rate)
        self.min_car_ratio = _q4(cfg.min_car_ratio)
        self.min_reserve_ratio = _q4(cfg.min_reserve_ratio)
        self.cb_bonds = _q2(cfg.initial_bank_reserves)
        self.cb_lending = Decimal("0.00")
        self.cb_base_money = _q2(cfg.initial_bank_reserves)
        self.cb_equity = Decimal("0.00")

        # Commercial Bank
        self.bank_reserves = _q2(cfg.initial_bank_reserves)
        self.bank_loans = Decimal("0.00")
        self.bank_bonds = _q2(cfg.initial_bank_bonds)
        self.bank_deposits = Decimal("0.00")
        self.bank_cb_borrowing = Decimal("0.00")
        self.bank_equity = _q2(cfg.initial_bank_reserves + cfg.initial_bank_bonds)
        self.bank_npl_cum = Decimal("0.00")

        # Deposit accounts (owner_id -> balance; sum MUST == bank_deposits!)
        self.deposits: dict[str, Decimal] = {}
        self.loans: list[_SimLoan] = []
        self.bonds: list[_SimBond] = []

        # Equity exchange (issuer_id -> {holder_id: shares_bps}; sum MUST == 10000 for listed!)
        self.shares: dict[str, dict[str, int]] = {}
        self.share_price: dict[str, Decimal] = {}
        self.issuer_listed: dict[str, bool] = {}

        # Fiscal public capital
        self.public_capital = Decimal("1000.00")
        self.baseline_public_capital = Decimal("1000.00")
        self.tfp_multiplier = compute_tfp_multiplier(self.public_capital, self.baseline_public_capital, cfg.tfp_elasticity)
        self.sovereign_debt = Decimal("0.00")

        # Optional real SQLite OntologyRuntime mirror
        self._rt: OntologyRuntime | None = None
        self._gov_sdk: Any = None
        self._banker_sdk: Any = None
        self._ex_sdk: Any = None
        self._cap_sdk: Any = None
        self._fis_sdk: Any = None
        if cfg.verify_with_osdk_runtime:
            onto = compose_ontology(
                "macro_lab_v3_mirror",
                ["credit_banking", "equity_exchange", "capital_formation", "public_goods_fiscal"],
            )
            self._rt = OntologyRuntime(onto, db_url="sqlite:///:memory:", auto_dispatch=False)
            adm = self._rt.osdk(Actor(actor_id="system:mirror_admin", role="admin", unmasked=True))
            adm.actions.invoke("CatalogAdminService.register_item", sku_code="RAW-ENERGY", name="基础能源原料", unit="单位")
            adm.actions.invoke("CatalogAdminService.register_item", sku_code="GOOD-BASKET", name="消费品篮子", unit="篮")
            self._gov_sdk = self._rt.osdk(Actor(actor_id="gov", role="CentralBankGovernor", unmasked=True))
            self._banker_sdk = self._rt.osdk(Actor(actor_id="banker", role="CommercialBankOfficer", unmasked=True))
            self._ex_sdk = self._rt.osdk(Actor(actor_id="ex", role="ExchangeOperator", unmasked=True))
            self._cap_sdk = self._rt.osdk(Actor(actor_id="cap", role="CapitalAssetManager", unmasked=True))
            self._fis_sdk = self._rt.osdk(Actor(actor_id="fis", role="FiscalMinister", unmasked=True))
            self._gov_sdk.actions.invoke(
                "CreditBankingService.bootstrap_banking_system",
                cb_id="CB-1",
                bank_id="BANK-1",
                initial_reserves=self.bank_reserves,
                initial_bank_bonds=self.bank_bonds,
                policy_rate=self.policy_rate,
                min_car_ratio=self.min_car_ratio,
                min_reserve_ratio=self.min_reserve_ratio,
            )
            self._fis_sdk.actions.invoke(
                "PublicGoodsFiscalService.initialize_fiscal_authority",
                jurisdiction_id="STATE-1",
                initial_public_capital=self.public_capital,
                baseline_capital=self.baseline_public_capital,
                tfp_elasticity=cfg.tfp_elasticity,
                bond_coupon_rate=cfg.bond_coupon_rate,
                welfare_regime=(cfg.welfare_regime if cfg.welfare_regime != "TOP_TAX_CUT" else "MEANS_TESTED_WELFARE"),
            )

        self.persons: list[_SimPerson] = []
        self.firms: list[_SimFirm] = []
        self._loan_seq = 0
        self._bond_seq = 0

    def close(self) -> None:
        if self._rt is not None:
            self._rt.close()
            self._rt = None

    # -- Strictly Conserved Primitive Accounting Ops (mirrored 1:1 to OSDK when enabled) --
    def open_account(self, account_id: str, owner_kind: str, initial_deposit: Decimal) -> None:
        dep = _q2(initial_deposit)
        self.deposits[account_id] = dep
        if dep > Decimal("0.00"):
            self.cb_bonds = _q2(self.cb_bonds + dep)
            self.cb_base_money = _q2(self.cb_base_money + dep)
            self.bank_reserves = _q2(self.bank_reserves + dep)
            self.bank_deposits = _q2(self.bank_deposits + dep)
        if self._banker_sdk is not None:
            self._banker_sdk.actions.invoke(
                "CreditBankingService.open_deposit_account",
                bank_id="BANK-1",
                account_id=account_id,
                owner_id=account_id,
                owner_kind=owner_kind,
                initial_deposit=dep,
            )

    def transfer(self, src: str, dst: str, amount: Decimal) -> Decimal:
        amt = _q2(amount)
        if amt <= Decimal("0.00") or src == dst:
            return Decimal("0.00")
        avail = self.deposits.get(src, Decimal("0.00"))
        actual = min(amt, avail)
        if actual <= Decimal("0.00"):
            return Decimal("0.00")
        self.deposits[src] = _q2(avail - actual)
        self.deposits[dst] = _q2(self.deposits.get(dst, Decimal("0.00")) + actual)
        if self._banker_sdk is not None:
            self._banker_sdk.actions.invoke(
                "CreditBankingService.transfer_deposit",
                from_account_id=src,
                to_account_id=dst,
                amount=actual,
            )
        return actual

    def try_issue_loan(
        self,
        *,
        borrower_id: str,
        borrower_kind: str,
        principal: Decimal,
        interest_rate: Decimal,
        maturity_period: int,
    ) -> _SimLoan | None:
        if self.cfg.monetary_regime == "FIXED_GOLD":
            return None
        amt = _q2(principal)
        if amt <= Decimal("0.00"):
            return None
        new_loans = _q2(self.bank_loans + amt)
        new_deposits = _q2(self.bank_deposits + amt)
        if self.bank_equity <= Decimal("0.00") or (self.bank_equity / new_loans) < self.min_car_ratio:
            return None
        if new_deposits > Decimal("0.00") and (self.bank_reserves / new_deposits) < self.min_reserve_ratio:
            return None

        self._loan_seq += 1
        lid = f"LN-{self._loan_seq:05d}"
        self.bank_loans = new_loans
        self.bank_deposits = new_deposits
        self.deposits[borrower_id] = _q2(self.deposits.get(borrower_id, Decimal("0.00")) + amt)
        loan = _SimLoan(
            loan_id=lid,
            borrower_id=borrower_id,
            principal_remaining=amt,
            interest_rate=_q4(interest_rate),
            maturity_period=maturity_period,
            status="active",
        )
        self.loans.append(loan)
        if self._banker_sdk is not None:
            self._banker_sdk.actions.invoke(
                "CreditBankingService.issue_loan",
                bank_id="BANK-1",
                loan_id=lid,
                borrower_account_id=borrower_id,
                borrower_id=borrower_id,
                borrower_kind=borrower_kind,
                principal=amt,
                interest_rate=_q4(interest_rate),
                maturity_period=maturity_period,
            )
        return loan

    def repay_loan(self, loan: _SimLoan, principal_pay: Decimal, interest_pay: Decimal) -> tuple[Decimal, Decimal]:
        p = _q2(min(principal_pay, loan.principal_remaining))
        i = _q2(max(Decimal("0.00"), interest_pay))
        total = _q2(p + i)
        if total <= Decimal("0.00"):
            return Decimal("0.00"), Decimal("0.00")
        avail = self.deposits.get(loan.borrower_id, Decimal("0.00"))
        if avail < total:
            # Pay interest first, then whatever principal fits
            i = min(i, avail)
            p = min(p, _q2(avail - i))
            total = _q2(p + i)
        if total <= Decimal("0.00"):
            return Decimal("0.00"), Decimal("0.00")
        self.deposits[loan.borrower_id] = _q2(avail - total)
        self.bank_deposits = _q2(self.bank_deposits - total)
        self.bank_loans = _q2(self.bank_loans - p)
        self.bank_equity = _q2(self.bank_equity + i)
        loan.principal_remaining = _q2(loan.principal_remaining - p)
        if loan.principal_remaining == Decimal("0.00"):
            loan.status = "repaid"
        if self._banker_sdk is not None:
            self._banker_sdk.actions.invoke(
                "CreditBankingService.repay_loan",
                loan_id=loan.loan_id,
                principal_payment=p,
                interest_payment=i,
            )
        return p, i

    def write_off_loan(self, loan: _SimLoan) -> Decimal:
        if loan.status != "active":
            return Decimal("0.00")
        loss = loan.principal_remaining
        self.bank_loans = _q2(self.bank_loans - loss)
        self.bank_equity = _q2(self.bank_equity - loss)
        self.bank_npl_cum = _q2(self.bank_npl_cum + loss)
        loan.principal_remaining = Decimal("0.00")
        loan.status = "defaulted"
        if self._banker_sdk is not None:
            self._banker_sdk.actions.invoke("CreditBankingService.write_off_default", loan_id=loan.loan_id)
        return loss

    def issue_sovereign_bond_to_bank(self, period: int, amount: Decimal) -> Decimal:
        amt = _q2(amount)
        if amt <= Decimal("0.00"):
            return Decimal("0.00")
        self._bond_seq += 1
        bid = f"BOND-{self._bond_seq:05d}"
        self.bank_bonds = _q2(self.bank_bonds + amt)
        self.bank_deposits = _q2(self.bank_deposits + amt)
        self.deposits["treasury"] = _q2(self.deposits.get("treasury", Decimal("0.00")) + amt)
        self.sovereign_debt = _q2(self.sovereign_debt + amt)
        self.bonds.append(_SimBond(bond_id=bid, holder_id="BANK-1", face_value=amt, coupon_rate=self.cfg.bond_coupon_rate))
        if self._banker_sdk is not None and self._fis_sdk is not None:
            self._banker_sdk.actions.invoke(
                "CreditBankingService.bank_purchase_new_sovereign_bond",
                bank_id="BANK-1",
                treasury_account_id="treasury",
                amount=amt,
            )
            self._fis_sdk.actions.invoke(
                "PublicGoodsFiscalService.issue_sovereign_bond",
                bond_id=bid,
                jurisdiction_id="STATE-1",
                holder_id="BANK-1",
                period_issued=period,
                face_value=amt,
                coupon_rate=self.cfg.bond_coupon_rate,
            )
        return amt

    def pay_bond_interest_to_bank(self, interest_amt: Decimal) -> Decimal:
        """Treasury pays sovereign bond coupon to BANK-1 (deposit shrinks, bank_equity rises, strict SFC)."""
        amt = _q2(min(interest_amt, self.deposits.get("treasury", Decimal("0.00"))))
        if amt <= Decimal("0.00"):
            return Decimal("0.00")
        # Pay via a zero-principal bank transfer: treasury deposit -> bank equity (exact SFC)
        # In OSDK mirror mode, we keep treasury bond interest recycled through bank dividend or deposit transfer
        self.deposits["treasury"] = _q2(self.deposits["treasury"] - amt)
        self.bank_deposits = _q2(self.bank_deposits - amt)
        self.bank_equity = _q2(self.bank_equity + amt)
        return amt

    def execute_qe_buy_bond(self, amount: Decimal) -> Decimal:
        amt = _q2(min(amount, self.bank_bonds))
        if amt <= Decimal("0.00"):
            return Decimal("0.00")
        self.cb_bonds = _q2(self.cb_bonds + amt)
        self.cb_base_money = _q2(self.cb_base_money + amt)
        self.bank_bonds = _q2(self.bank_bonds - amt)
        self.bank_reserves = _q2(self.bank_reserves + amt)
        if self._gov_sdk is not None:
            self._gov_sdk.actions.invoke(
                "CreditBankingService.central_bank_qe_buy_bond",
                cb_id="CB-1",
                bank_id="BANK-1",
                amount=amt,
            )
        return amt

    def execute_tarp_bank_recapitalization(self, period: int, amount: Decimal) -> Decimal:
        """Exact-SFC Lender-of-Last-Resort bank recapitalization (TARP + CB bond monetization):
        Treasury issues sovereign bond to CB -> CB credits Bank reserves -> Treasury subscribes
        preferred equity in Bank. Both CB and Bank balance sheets stay exact 0.00 conserved."""
        amt = _q2(amount)
        if amt <= Decimal("0.00"):
            return Decimal("0.00")
        self._bond_seq += 1
        bid = f"TARP-{self._bond_seq:05d}"
        self.cb_bonds = _q2(self.cb_bonds + amt)
        self.cb_base_money = _q2(self.cb_base_money + amt)
        self.bank_reserves = _q2(self.bank_reserves + amt)
        self.bank_equity = _q2(self.bank_equity + amt)
        self.sovereign_debt = _q2(self.sovereign_debt + amt)
        self.bonds.append(_SimBond(bond_id=bid, holder_id="CB-1", face_value=amt, coupon_rate=self.cfg.bond_coupon_rate))
        return amt

    def distribute_bank_excess_equity(self, recipient_id: str, amount: Decimal) -> Decimal:
        amt = _q2(amount)
        if amt <= Decimal("0.00"):
            return Decimal("0.00")
        new_eq = _q2(self.bank_equity - amt)
        if new_eq < Decimal("0.00"):
            return Decimal("0.00")
        if self.bank_loans > Decimal("0.00") and (new_eq / self.bank_loans) < (self.min_car_ratio + Decimal("0.04")):
            return Decimal("0.00")
        self.bank_equity = new_eq
        self.bank_deposits = _q2(self.bank_deposits + amt)
        self.deposits[recipient_id] = _q2(self.deposits.get(recipient_id, Decimal("0.00")) + amt)
        if self._banker_sdk is not None:
            self._banker_sdk.actions.invoke(
                "CreditBankingService.distribute_bank_dividend",
                bank_id="BANK-1",
                recipient_account_id=recipient_id,
                amount=amt,
            )
        return amt

    def check_sfc_invariants(self) -> tuple[Decimal, Decimal, Decimal, int]:
        acct_sum = sum(self.deposits.values(), Decimal("0.00"))
        m2_err = abs(_q2(acct_sum - self.bank_deposits))
        bank_assets = _q2(self.bank_reserves + self.bank_loans + self.bank_bonds)
        bank_liab_eq = _q2(self.bank_deposits + self.bank_cb_borrowing + self.bank_equity)
        bank_err = abs(_q2(bank_assets - bank_liab_eq))
        cb_assets = _q2(self.cb_bonds + self.cb_lending)
        cb_liab_eq = _q2(self.cb_base_money + self.cb_equity)
        cb_err = abs(_q2(cb_assets - cb_liab_eq))
        eq_err = 0
        for iss, is_listed in self.issuer_listed.items():
            tot = sum(self.shares.get(iss, {}).values())
            if is_listed and tot != 10000:
                eq_err += abs(tot - 10000)
            if not is_listed and tot != 0:
                eq_err += abs(tot)
        return m2_err, bank_err, cb_err, eq_err

    def verify_osdk_mirror_drift(self) -> Decimal:
        if self._banker_sdk is None:
            return Decimal("0.00")
        b = self._banker_sdk.objects(CommercialBankLedger).get("BANK-1")
        cb = self._gov_sdk.objects(CentralBankBalanceSheet).get("CB-1")
        drifts = [
            abs(b.customer_deposits - self.bank_deposits),
            abs(b.loans_outstanding - self.bank_loans),
            abs(b.reserves - self.bank_reserves),
            abs(b.bank_equity - self.bank_equity),
            abs(cb.base_money_supply - self.cb_base_money),
        ]
        return max(drifts)


class VirtualSocietyV3:
    """Stock-Flow Consistent Micro-to-Macro Economic Laboratory (RFC-0008)."""

    def __init__(
        self,
        config: MacroLabConfig | None = None,
        *,
        person_brain: Any | None = None,
        person_decision_workers: int = 1,
    ) -> None:
        self.cfg = config or MacroLabConfig()
        self._custom_person_brain = person_brain
        self._person_decision_workers = max(1, int(person_decision_workers))

    def _initialize_world(self) -> _SFCWorldState:
        cfg = self.cfg
        w = _SFCWorldState(cfg)
        w.open_account("treasury", "treasury", Decimal("3000.00"))

        # 1. Create N heterogeneous NaturalPersons (15% high, 45% mid, 40% low)
        n = cfg.n_persons
        n_high = max(2, int(round(n * 0.15)))
        n_mid = max(4, int(round(n * 0.45)))
        for i in range(n):
            pid = f"person:P-{i:03d}"
            if i < n_high:
                tier, dep, wmult = "high", Decimal("2400.00"), Decimal("1.50")
            elif i < n_high + n_mid:
                tier, dep, wmult = "mid", Decimal("450.00"), Decimal("1.10")
            else:
                tier, dep, wmult = "low", Decimal("85.00"), Decimal("0.85")
            w.open_account(pid, "person", dep)
            p = _SimPerson(
                person_id=pid,
                tier=tier,
                skill_wage_mult=wmult,
                survival_floor=Decimal("1.50"),
                crra_gamma=cfg.crra_gamma,
                leisure_weight=cfg.leisure_weight,
                wealth_weight=Decimal("0.42"),
                loss_aversion=Decimal("2.10"),
                max_hours=Decimal("120.00"),
                prior_real_net_worth=_q2(dep / Decimal("20.00")),
            )
            w.persons.append(p)

        # 2. Create Upstream & Downstream firms with real FixedCapacityAsset & 10,000 bps Equity
        high_persons = [p.person_id for p in w.persons if p.tier == "high"]
        mid_persons = [p.person_id for p in w.persons if p.tier == "mid"]

        def _add_firm(
            firm_id: str,
            sector: str,
            ownership: OwnershipMode,
            cap: Decimal,
            fixed_cost: Decimal,
            marg_labor: Decimal,
            init_price: Decimal,
            init_wage: Decimal,
            init_cash: Decimal,
            util_pricing: bool,
        ) -> None:
            w.open_account(firm_id, "firm", init_cash)
            eta = cfg.soe_efficiency_factor if ownership == "soe" else Decimal("1.0000")
            f = _SimFirm(
                firm_id=firm_id,
                sector=sector,
                ownership=ownership,
                public_utility_pricing=util_pricing,
                capacity_units=cap,
                book_value=_q2(cap * Decimal("20.00")),
                depreciation_rate=Decimal("0.0450"),
                fixed_sunk_cost=fixed_cost,
                marginal_labor_per_unit=marg_labor,
                efficiency_eta=eta,
                price=init_price,
                wage_rate=init_wage,
                inventory=_q2(cap * Decimal("0.20")),
            )
            w.firms.append(f)
            w.issuer_listed[firm_id] = True
            # Scale initial share price proportionally with firm book value / 10000 bps (so P/B ~ 1.0 at any N!)
            init_share_px = Decimal("1.00") if cfg.n_persons >= 36 else max(Decimal("0.15"), _q2(f.book_value / Decimal("10000")))
            w.share_price[firm_id] = init_share_px
            # Allocate exact 10,000 bps equity shares
            hmap: dict[str, int] = {}
            if ownership == "soe":
                hmap["treasury"] = 10000
            else:
                # 70% to high-wealth persons, 30% to mid-wealth persons
                rem = 10000
                high_pool = 7000
                per_h = high_pool // len(high_persons)
                for hp in high_persons:
                    hmap[hp] = per_h
                    rem -= per_h
                per_m = rem // len(mid_persons)
                for idx_m, mp in enumerate(mid_persons):
                    alloc = rem if idx_m == len(mid_persons) - 1 else per_m
                    hmap[mp] = alloc
                    rem -= alloc
            w.shares[firm_id] = hmap

            if w._ex_sdk is not None and w._cap_sdk is not None:
                founder = "treasury" if ownership == "soe" else high_persons[0]
                f_kind = "treasury" if ownership == "soe" else "person"
                w._ex_sdk.actions.invoke(
                    "EquityExchangeService.list_issuer",
                    issuer_org=firm_id,
                    sector=sector,
                    ownership_kind=ownership,
                    initial_price=Decimal("1.00"),
                    book_value=f.book_value,
                    founding_holder_id=founder,
                    founding_holder_kind=f_kind,
                )
                for hid, bps in hmap.items():
                    if hid != founder and bps > 0:
                        w._ex_sdk.actions.invoke(
                            "EquityExchangeService.transfer_shares",
                            issuer_org=firm_id,
                            seller_id=founder,
                            buyer_id=hid,
                            buyer_kind="person",
                            shares_bps=bps,
                            clearing_price=Decimal("1.00"),
                        )
                w._cap_sdk.actions.invoke(
                    "CapitalFormationService.commission_asset",
                    asset_id=f"CAP-{firm_id}",
                    owner_org=firm_id,
                    sector=sector,
                    output_sku=("RAW-ENERGY" if sector == "upstream" else "GOOD-BASKET"),
                    capacity_units=cap,
                    book_value=f.book_value,
                    depreciation_rate=f.depreciation_rate,
                    fixed_sunk_cost_per_period=fixed_cost,
                    marginal_labor_per_unit=marg_labor,
                    agency_efficiency_factor=eta,
                )

        # Scale baseline capacity proportionally with population N (calibrated for ~65-75% peacetime utilization
        # so both Keynesian demand shocks AND Neoclassical supply/TFP shocks bite cleanly without chronic shortage!)
        pop_scale = Decimal(n) / Decimal("40")
        up_cap_each = _q2(Decimal("900.00") * pop_scale / Decimal(cfg.n_upstream_firms))
        dn_cap_each = _q2(Decimal("780.00") * pop_scale / Decimal(cfg.n_downstream_firms))

        for u in range(cfg.n_upstream_firms):
            _add_firm(
                firm_id=f"firm:up_{u}",
                sector="upstream",
                ownership=cfg.upstream_ownership,
                cap=up_cap_each,
                fixed_cost=_q2(cfg.upstream_fixed_cost * pop_scale / Decimal(cfg.n_upstream_firms)),
                marg_labor=Decimal("0.7000"),
                init_price=Decimal("7.50"),
                init_wage=Decimal("6.50"),
                init_cash=_q2(Decimal("5500.00") * pop_scale / Decimal(cfg.n_upstream_firms)),
                util_pricing=(cfg.upstream_ownership == "soe" and cfg.upstream_public_utility_pricing),
            )
        for d in range(cfg.n_downstream_firms):
            _add_firm(
                firm_id=f"firm:dn_{d}",
                sector="downstream",
                ownership=cfg.downstream_ownership,
                cap=dn_cap_each,
                fixed_cost=_q2(cfg.downstream_fixed_cost * pop_scale / Decimal(cfg.n_downstream_firms)),
                marg_labor=Decimal("0.8500"),
                init_price=Decimal("18.00"),
                init_wage=Decimal("6.00"),
                init_cash=_q2(Decimal("5400.00") * pop_scale / Decimal(cfg.n_downstream_firms)),
                util_pricing=False,
            )

        # Initial employer assignments (85% initially employed across active firms)
        active_firms = [f.firm_id for f in w.firms]
        for idx, p in enumerate(w.persons):
            if idx < int(n * 0.85):
                p.employer_id = active_firms[idx % len(active_firms)]
        if self._custom_person_brain is not None:
            w.brain = self._custom_person_brain
            if hasattr(w.brain, "sync_world_init"):
                w.brain.sync_world_init(w.persons, w.deposits, {f.firm_id: f for f in w.firms})
        return w

    def _person_equity_value(self, w: _SFCWorldState, person_id: str) -> Decimal:
        tot = Decimal("0.00")
        for fid, hmap in w.shares.items():
            bps = hmap.get(person_id, 0)
            if bps > 0 and w.issuer_listed.get(fid, False):
                tot = _q2(tot + Decimal(bps) * w.share_price.get(fid, Decimal("0.00")))
        return tot

    def _compute_gini(self, values: Sequence[Decimal]) -> Decimal:
        vals = sorted(max(Decimal("0.00"), v) for v in values)
        n = len(vals)
        if n == 0:
            return Decimal("0.0000")
        s = sum(vals, Decimal("0.00"))
        if s <= Decimal("0.00"):
            return Decimal("0.0000")
        weighted = sum(Decimal(2 * (i + 1) - n - 1) * v for i, v in enumerate(vals))
        return _q4(weighted / (Decimal(n) * s))

    def run(self) -> MacroLabReport:
        cfg = self.cfg
        w = self._initialize_world()
        cn_fed: Any = None
        if cfg.enable_cn_authorities:
            from .cn_authority_federation import ChinaPublicAuthorityFederation

            cn_fed = ChinaPublicAuthorityFederation()
            cn_fed.bootstrap_public_institutions(
                treasury_opening_balance=w.deposits["treasury"],
                bank_opening_balance=w.bank_reserves,
            )
            for idx_f, f in enumerate(w.firms):
                sector_zh = "上游基础能源材料" if f.sector == "upstream" else "下游先进制造"
                own_zh = "国有公用" if f.ownership == "soe" else "民营"
                cn_fed.onboard_enterprise(
                    firm_id=f.firm_id,
                    company_name=f"华启{own_zh}{sector_zh}第{idx_f + 1}有限公司",
                    registered_capital=max(Decimal("1000.00"), f.book_value),
                    opening_balance=w.deposits[f.firm_id],
                )
        try:
            metrics_list: list[MacroPeriodMetrics] = []
            base_cpi = Decimal("20.00")
            prev_cpi = base_cpi
            prev_unemp = Decimal("0.15")
            base_eq_idx = Decimal("1.00")
            bankrupt_cum = 0
            total_credit_rej = 0
            max_cons_err = Decimal("0.00")
            all_sfc_ok = True
            adico_events_log: list[ADICOExecutionEvent] = []
            init_household_cash = _q2(sum((w.deposits[p.person_id] for p in w.persons), Decimal("0.00")))
            total_tax_due = Decimal("0.00")
            total_tax_voluntary = Decimal("0.00")
            total_tax_recovered = Decimal("0.00")
            total_penalties_collected = Decimal("0.00")
            hhi_samples: list[Decimal] = []
            total_produced_units_int = 0
            total_sold_units_int = 0
            capex_upgrades_count = 0

            for t in range(1, cfg.periods + 1):
                period_credit_rej = 0
                period_capex = Decimal("0.00")
                period_tax_rev = Decimal("0.00")
                period_welfare = Decimal("0.00")
                period_pub_goods = Decimal("0.00")

                # ── 1. Monetary Policy & Exogenous Shocks ──
                if cfg.credit_crunch_period > 0 and t == cfg.credit_crunch_period:
                    w.min_car_ratio = _q4(cfg.credit_crunch_car_ratio)
                    if w._gov_sdk is not None:
                        w._gov_sdk.actions.invoke("CreditBankingService.set_monetary_policy", cb_id="CB-1", min_car_ratio=w.min_car_ratio)

                if cfg.monetary_regime == "TAYLOR_QE":
                    last_inf = metrics_list[-1].cpi_inflation if metrics_list else Decimal("0.00")
                    cur_car = (w.bank_equity / w.bank_loans) if w.bank_loans > Decimal("0") else Decimal("1.00")
                    bank_stress = w.bank_npl_cum > Decimal("0.00") and cur_car < (w.min_car_ratio + Decimal("0.20"))
                    if bank_stress and cfg.enable_qe_backstop:
                        # Bernanke / Draghi Lender-of-Last-Resort crisis override:
                        # cut policy rate to ZLB, inject reserves via QE, and recapitalize bank equity!
                        w.policy_rate = Decimal("0.0050")
                        w.execute_qe_buy_bond(Decimal("2500.00"))
                        if cur_car < w.min_car_ratio + Decimal("0.12"):
                            recap_need = _q2(max(Decimal("1500.00"), w.bank_loans * Decimal("0.22") - w.bank_equity))
                            w.execute_tarp_bank_recapitalization(t, recap_need)
                    else:
                        target_inf = Decimal("0.0200")
                        target_unemp = Decimal("0.0600")
                        taylor_r = Decimal("0.0250") + Decimal("0.50") * (last_inf - target_inf) - Decimal("0.40") * (prev_unemp - target_unemp)
                        w.policy_rate = _q4(max(Decimal("0.0050"), min(Decimal("0.1400"), taylor_r)))
                        if cfg.enable_qe_backstop and (last_inf < Decimal("-0.01") or (w.bank_deposits > 0 and w.bank_reserves / w.bank_deposits < w.min_reserve_ratio + Decimal("0.05"))):
                            w.execute_qe_buy_bond(Decimal("2500.00"))
                    if w._gov_sdk is not None:
                        w._gov_sdk.actions.invoke("CreditBankingService.set_monetary_policy", cb_id="CB-1", policy_rate=w.policy_rate)

                # Optional Cantillon liquidity injection into top-wealth accounts (via bank bond purchase -> high-wealth equity holders)
                if cfg.liquidity_injection_to_rich > Decimal("0.00"):
                    high_ps = [p for p in w.persons if p.tier == "high"]
                    if high_ps:
                        inj_total = _q2(cfg.liquidity_injection_to_rich)
                        w.issue_sovereign_bond_to_bank(t, inj_total)
                        per_hp = _q2(inj_total / Decimal(len(high_ps)))
                        for hp in high_ps:
                            w.transfer("treasury", hp.person_id, per_hp)

                # Exogenous deflationary expectation shock
                last_inf_obs = metrics_list[-1].cpi_inflation if metrics_list else Decimal("0.0000")
                for p in w.persons:
                    new_exp = _q4(Decimal("0.55") * p.inflation_expectation + Decimal("0.45") * last_inf_obs)
                    if cfg.expectation_shock_period > 0 and t >= cfg.expectation_shock_period and t < cfg.expectation_shock_period + 6:
                        new_exp = _q4(new_exp + cfg.expectation_shock_delta)
                    p.inflation_expectation = max(Decimal("-0.3000"), min(Decimal("0.3000"), new_exp))

                # Exogenous TFP trend (e.g. for Fisher fixed-gold productivity growth deflation test)
                exo_tfp = Decimal("1.0000") + cfg.exogenous_tfp_growth_per_period * Decimal(t - 1)
                effective_tfp = _q4(w.tfp_multiplier * exo_tfp)

                # ── 2. Welfare Pre-Allocation Announcement (for labor-leisure decision!) ──
                sorted_by_nw = sorted(
                    w.persons,
                    key=lambda p: w.deposits[p.person_id] + self._person_equity_value(w, p.person_id),
                )
                planned_welfare: dict[str, Decimal] = {p.person_id: Decimal("0.00") for p in w.persons}
                wb = _q2(cfg.welfare_budget_per_period * Decimal(cfg.n_persons) / Decimal("40"))
                eff_welfare_regime = cfg.welfare_regime
                if cfg.charter is not None:
                    extra_wb, rescue_evs = evaluate_adico_counter_cyclical_rescue(
                        cfg.charter,
                        period=t,
                        cpi_inflation=last_inf_obs,
                        unemployment_rate=prev_unemp,
                        base_welfare_budget=wb,
                    )
                    if extra_wb > Decimal("0.00"):
                        wb = _q2(wb + extra_wb)
                        adico_events_log.extend(rescue_evs)
                        if eff_welfare_regime == "NONE":
                            eff_welfare_regime = "MEANS_TESTED_WELFARE"
                if wb > Decimal("0.00"):
                    if eff_welfare_regime == "UNIVERSAL_UBI":
                        each = _q2(wb / Decimal(len(w.persons)))
                        for p in w.persons:
                            planned_welfare[p.person_id] = each
                    elif eff_welfare_regime == "MEANS_TESTED_WELFARE":
                        bottom_k = max(1, int(len(w.persons) * 0.40))
                        elig = sorted_by_nw[:bottom_k]
                        each = _q2(wb / Decimal(len(elig)))
                        for p in elig:
                            planned_welfare[p.person_id] = each
                    elif eff_welfare_regime == "TOP_TAX_CUT":
                        top_k = max(1, int(len(w.persons) * 0.20))
                        elig = sorted_by_nw[-top_k:]
                        each = _q2(wb / Decimal(len(elig)))
                        for p in elig:
                            planned_welfare[p.person_id] = each

                # Ensure Treasury has cash for planned fiscal outflows (via sovereign bond if deficit allowed)
                active_firms_map = {f.firm_id: f for f in w.firms if f.active}
                down_firms = [f for f in w.firms if f.active and f.sector == "downstream"]
                up_firms = [f for f in w.firms if f.active and f.sector == "upstream"]
                avg_goods_price = (
                    _q2(sum((f.price for f in down_firms), Decimal("0.00")) / Decimal(len(down_firms)))
                    if down_firms
                    else prev_cpi
                )

                # ── 3. Labor Market Matching & Bounded-Rational Labor/Consumption Choice ──
                # Rehire unemployed workers into active firms with open capacity
                unemployed_pool = [p for p in w.persons if p.employer_id not in active_firms_map]
                for p in unemployed_pool:
                    p.employer_id = None
                if active_firms_map and unemployed_pool:
                    # Firms with higher profitability / lower inventory ratio hire first
                    hiring_firms = sorted(
                        active_firms_map.values(),
                        key=lambda f: (f.inventory / max(Decimal("1"), f.capacity_units), -w.deposits[f.firm_id]),
                    )
                    for idx_u, p in enumerate(unemployed_pool):
                        cand = hiring_firms[idx_u % len(hiring_firms)]
                        # Hire if firm is SOE (employment mandate) or has positive cash & not overstocked
                        inv_ratio = cand.inventory / max(Decimal("1"), cand.capacity_units)
                        if cand.ownership == "soe" or (w.deposits[cand.firm_id] > cand.wage_rate * Decimal("60") and inv_ratio < Decimal("0.65")):
                            p.employer_id = cand.firm_id

                # Treasury executes welfare transfers BEFORE consumption so cash is genuinely in person deposits
                total_planned_w = sum(planned_welfare.values(), Decimal("0.00"))
                if total_planned_w > Decimal("0.00"):
                    if w.deposits["treasury"] < total_planned_w and cfg.allow_deficit_bonds:
                        shortfall = _q2(total_planned_w - w.deposits["treasury"] + Decimal("500.00"))
                        w.issue_sovereign_bond_to_bank(t, shortfall)
                    for pid, amt in planned_welfare.items():
                        paid = w.transfer("treasury", pid, amt)
                        period_welfare = _q2(period_welfare + paid)

                # Compute inventory-aware labor hours offered by each firm (prevents blind suicide overproduction!)
                workers_by_firm: dict[str, int] = {}
                for p in w.persons:
                    if p.employer_id in active_firms_map:
                        workers_by_firm[p.employer_id] = workers_by_firm.get(p.employer_id, 0) + 1

                firm_offered_hours_per_worker: dict[str, Decimal] = {}
                for fid, fobj in active_firms_map.items():
                    nw = max(1, workers_by_firm.get(fid, 1))
                    expected_sales = fobj.last_sales_qty if fobj.last_sales_qty > Decimal("0") else _q2(fobj.capacity_units * Decimal("0.55"))
                    target_inv = _q2(expected_sales * Decimal("0.20"))
                    # Unregulated private monopolist (single seller without utility pricing) restricts output
                    # per Cournot/Lerner profit maximization (Q_M < Q_C) to defend monopoly rents!
                    is_private_monopoly = (
                        fobj.sector == "upstream"
                        and len(up_firms) == 1
                        and not fobj.public_utility_pricing
                    )
                    max_eff_cap = _q2(
                        fobj.capacity_units
                        * effective_tfp
                        * fobj.efficiency_eta
                        * (Decimal("0.74") if is_private_monopoly else Decimal("1.00"))
                    )
                    target_out = max(
                        _q2(fobj.capacity_units * (Decimal("0.45") if fobj.ownership == "soe" else Decimal("0.20"))),
                        min(
                            max_eff_cap,
                            _q2(expected_sales * Decimal("1.10") + target_inv - fobj.inventory),
                        ),
                    )
                    need_hours = _q2(target_out * fobj.marginal_labor_per_unit / max(Decimal("0.15"), effective_tfp * fobj.efficiency_eta))
                    min_offer_h = Decimal("28.00") if hasattr(w.brain, "role_system_prompt") else Decimal("16.00")
                    per_w = max(min_offer_h, min(Decimal("96.00"), _q2(need_hours / Decimal(nw))))
                    firm_offered_hours_per_worker[fid] = per_w

                # Track exact realized cashflows per firm for exact SFC P&L accounting!
                firm_wages_paid: dict[str, Decimal] = {fid: Decimal("0.00") for fid in active_firms_map}
                firm_input_cost: dict[str, Decimal] = {fid: Decimal("0.00") for fid in active_firms_map}
                firm_revenue: dict[str, Decimal] = {fid: Decimal("0.00") for fid in active_firms_map}
                firm_interest_paid: dict[str, Decimal] = {fid: Decimal("0.00") for fid in active_firms_map}
                # Each NaturalPerson optimizes (labor_hours, consumption_spend) from PersonObjectiveSpec!
                firm_hours: dict[str, Decimal] = {fid: Decimal("0.00") for fid in active_firms_map}
                person_desired_spend: dict[str, Decimal] = {}
                total_labor_h = Decimal("0.00")
                employed_count = 0
                participating_count = 0
                jg_public_works_spend = Decimal("0.00")

                # Prepare local observation packet for every NaturalPerson (strictly local + public headline!)
                last_m = metrics_list[-1] if metrics_list else None
                llm_mode_now = hasattr(w.brain, "role_system_prompt")
                obs_unemp = (
                    _q4(Decimal(sum(1 for p in w.persons if p.employer_id not in active_firms_map)) / Decimal(len(w.persons)))
                    if (llm_mode_now and t == 1)
                    else prev_unemp
                )
                headline_parts = [
                    f"第 {t} 期：消费品均价 {avg_goods_price} 元，央行利率 {float(w.policy_rate)*100:.1f}%，个税税率 {float(cfg.tax_rate)*100:.0f}%，失业率 {float(obs_unemp)*100:.1f}%。"
                ]
                if cfg.welfare_regime == "UNIVERSAL_UBI" and wb > Decimal("0"):
                    headline_parts.append(f"政府实施全民基本收入（UBI），每人本期已无条件到账 {planned_welfare[w.persons[0].person_id]} 元。")
                elif cfg.welfare_regime == "MEANS_TESTED_WELFARE" and wb > Decimal("0"):
                    headline_parts.append("政府实施底层 40% 定向财政救助，向低收入群体发放现金补贴。")
                elif cfg.welfare_regime == "TOP_TAX_CUT" and wb > Decimal("0"):
                    headline_parts.append("政府实施高收入群体定向减税返还。")
                if cfg.liquidity_injection_to_rich > Decimal("0"):
                    headline_parts.append("央行与金融市场向高净值账户持续注入大额流动性，股市交投活跃。")
                if cfg.expectation_shock_period > 0 and t >= cfg.expectation_shock_period:
                    headline_parts.append(f"【危机快讯】市场爆发严重通缩恐慌（预期物价下跌 {abs(float(cfg.expectation_shock_delta))*100:.0f}%），银行收紧资本充足率与放贷！")
                if bankrupt_cum > 0 or w.bank_npl_cum > Decimal("0"):
                    headline_parts.append(f"【金融警报】已有 {bankrupt_cum} 家企业破产违约，银行累计坏账 {w.bank_npl_cum} 元。")
                if last_m is not None and last_m.cpi_inflation < Decimal("-0.015"):
                    headline_parts.append(f"上期物价指数环比下跌 {abs(float(last_m.cpi_inflation))*100:.1f}%，现金实际购买力上升。")
                macro_headline = "".join(headline_parts)

                person_contexts: list[tuple[Any, Any, bool, Decimal, Any, Any, Any, Any]] = []
                for p in w.persons:
                    emp = active_firms_map.get(p.employer_id) if p.employer_id else None
                    is_jg_worker = False
                    if emp is None and cfg.welfare_regime == "JOB_GUARANTEE_SOE" and wb > Decimal("0.00"):
                        is_jg_worker = True
                        eff_wage = _q2(Decimal("4.50") * p.skill_wage_mult)
                        net_takehome_wage = _q2(eff_wage * (Decimal("1.00") - cfg.tax_rate))
                        link = PersonEmploymentLink(
                            link_id=f"JG-{p.person_id}",
                            person_id=p.person_id,
                            employer_org="treasury",
                            bound_role="PublicWorks",
                            wage_rate=net_takehome_wage,
                            contracted_hours=Decimal("60.00"),
                            status="active",
                        )
                    elif emp is not None:
                        eff_wage = _q2(emp.wage_rate * p.skill_wage_mult)
                        net_takehome_wage = _q2(eff_wage * (Decimal("1.00") - cfg.tax_rate))
                        link = PersonEmploymentLink(
                            link_id=f"L-{p.person_id}",
                            person_id=p.person_id,
                            employer_org=emp.firm_id,
                            bound_role="Worker",
                            wage_rate=net_takehome_wage,
                            contracted_hours=firm_offered_hours_per_worker.get(emp.firm_id, Decimal("60.00")),
                            status="active",
                        )
                    else:
                        eff_wage = Decimal("0.00")
                        link = None

                    eq_val = self._person_equity_value(w, p.person_id)
                    bs = PersonBalanceSheet(
                        person_id=p.person_id,
                        deposit_balance=w.deposits[p.person_id],
                        equity_market_value=eq_val,
                        net_worth=_q2(w.deposits[p.person_id] + eq_val),
                    )
                    np_rec = NaturalPerson(
                        person_id=p.person_id,
                        full_name=p.person_id,
                        survival_floor=p.survival_floor,
                        crra_gamma=p.crra_gamma,
                        leisure_weight=p.leisure_weight,
                        wealth_weight=p.wealth_weight,
                        loss_aversion=p.loss_aversion,
                        max_hours_per_period=p.max_hours,
                        inflation_expectation=p.inflation_expectation,
                    )
                    obj = PersonObjectiveSpec(
                        survival_floor=SurvivalFloorSpec(min_consumption_qty=p.survival_floor),
                        crra_gamma=p.crra_gamma,
                        leisure_weight=p.leisure_weight,
                        wealth_weight=p.wealth_weight,
                        loss_aversion_lambda=p.loss_aversion,
                        precautionary_sensitivity=cfg.precautionary_sensitivity,
                        max_hours_per_period=p.max_hours,
                    )
                    person_contexts.append((p, emp, is_jg_worker, eff_wage, link, bs, np_rec, obj))

                def _decide_one(item: tuple[Any, ...]) -> Any:
                    p_i, _emp_i, _jg_i, _ew_i, link_i, bs_i, np_i, obj_i = item
                    kw: dict[str, Any] = dict(
                        person=np_i,
                        balance_sheet=bs_i,
                        objective=obj_i,
                        active_employment=link_i,
                        goods_price=avg_goods_price,
                        unearned_income=Decimal("0.00"),
                        prior_real_net_worth=p_i.prior_real_net_worth,
                        perceived_unemployment_rate=obs_unemp,
                    )
                    if hasattr(w.brain, "role_system_prompt"):
                        kw["macro_headline"] = macro_headline
                        kw["period"] = t
                    return w.brain.decide_period(**kw)

                if self._person_decision_workers > 1 and len(person_contexts) > 1:
                    with ThreadPoolExecutor(max_workers=min(self._person_decision_workers, len(person_contexts))) as dpool:
                        decisions = list(dpool.map(_decide_one, person_contexts))
                else:
                    decisions = [_decide_one(it) for it in person_contexts]

                person_equity_stance: dict[str, str] = {}
                for (p, emp, is_jg_worker, eff_wage, _link, _bs, _np_rec, _obj), dec in zip(person_contexts, decisions):
                    if dec.updated_inflation_expectation is not None:
                        p.inflation_expectation = dec.updated_inflation_expectation
                    if dec.wants_to_resign and emp is not None:
                        p.employer_id = None
                        emp = None
                    person_equity_stance[p.person_id] = getattr(dec, "equity_stance", "hold")
                    h_worked = dec.chosen_labor_hours
                    p.last_labor_hours = h_worked
                    if h_worked > Decimal("0.00"):
                        participating_count += 1
                    wage_paid = Decimal("0.00")
                    if is_jg_worker and h_worked > Decimal("0.00"):
                        gross_w = _q2(h_worked * eff_wage)
                        if w.deposits["treasury"] < gross_w and cfg.allow_deficit_bonds:
                            w.issue_sovereign_bond_to_bank(t, _q2(gross_w + Decimal("500.00")))
                        wage_paid = w.transfer("treasury", p.person_id, gross_w)
                        jg_public_works_spend = _q2(jg_public_works_spend + wage_paid)
                        period_welfare = _q2(period_welfare + wage_paid)
                        employed_count += 1
                        total_labor_h = _q2(total_labor_h + h_worked)
                    elif emp is not None and h_worked > Decimal("0.00"):
                        gross_w = _q2(h_worked * eff_wage)
                        # If firm is short on working capital, borrow short-term working capital loan
                        if w.deposits[emp.firm_id] < gross_w:
                            need = _q2(gross_w - w.deposits[emp.firm_id] + Decimal("100.00"))
                            ln = w.try_issue_loan(
                                borrower_id=emp.firm_id,
                                borrower_kind="firm",
                                principal=need,
                                interest_rate=_q4(w.policy_rate + Decimal("0.0200")),
                                maturity_period=t + 3,
                            )
                            if ln is None:
                                period_credit_rej += 1
                        wage_paid = w.transfer(emp.firm_id, p.person_id, gross_w)
                        firm_wages_paid[emp.firm_id] = _q2(firm_wages_paid[emp.firm_id] + wage_paid)
                        actual_h = _q2(h_worked * (wage_paid / gross_w)) if gross_w > Decimal("0") else Decimal("0.00")
                        firm_hours[emp.firm_id] = _q2(firm_hours[emp.firm_id] + actual_h)
                        if actual_h > Decimal("0.00"):
                            employed_count += 1
                            total_labor_h = _q2(total_labor_h + actual_h)
                    # Personal income tax on earned wages
                    if wage_paid > Decimal("0.00") and cfg.tax_rate > Decimal("0.00"):
                        p_tax = _q2(wage_paid * cfg.tax_rate)
                        period_tax_rev = _q2(period_tax_rev + w.transfer(p.person_id, "treasury", p_tax))

                    person_desired_spend[p.person_id] = min(dec.chosen_consumption_spend, w.deposits[p.person_id])

                # ── 4. Production: Upstream -> Downstream (governed by capacity, labor, TFP, eta!) ──
                total_cap_sum = Decimal("0.00")
                total_out_sum = Decimal("0.00")
                for uf in up_firms:
                    hours_u = firm_hours.get(uf.firm_id, Decimal("0.00"))
                    labor_out = _q2(hours_u * effective_tfp * uf.efficiency_eta / uf.marginal_labor_per_unit)
                    cap_out = _q2(uf.capacity_units * effective_tfp * uf.efficiency_eta)
                    out_u = min(cap_out, labor_out)
                    uf.last_output_qty = out_u
                    uf.inventory = _q2(uf.inventory + out_u)
                    total_cap_sum = _q2(total_cap_sum + cap_out)
                    total_out_sum = _q2(total_out_sum + out_u)

                # Upstream pricing: based on TRUE realized unit cost (wages + fixed cost + debt interest)!
                for uf in up_firms:
                    denom_u = max(Decimal("10.00"), uf.last_output_qty if uf.last_output_qty > Decimal("0") else uf.capacity_units * Decimal("0.60"))
                    u_int = sum((_q2(ln.principal_remaining * ln.interest_rate) for ln in w.loans if ln.status == "active" and ln.borrower_id == uf.firm_id), Decimal("0.00"))
                    unit_cost_u = _q2((firm_wages_paid.get(uf.firm_id, Decimal("0.00")) + uf.fixed_sunk_cost + u_int) / denom_u)
                    if uf.public_utility_pricing:
                        target_px = _q2(unit_cost_u * Decimal("1.10"))
                    else:
                        # Lerner monopoly markup decreases with number of upstream competitors!
                        monopoly_markup = Decimal("1.60") if len(up_firms) == 1 else (Decimal("1.26") if len(up_firms) == 2 else Decimal("1.15"))
                        inv_pressure = Decimal("0.96") if uf.inventory > uf.capacity_units * Decimal("0.55") else Decimal("1.03")
                        target_px = _q2(unit_cost_u * monopoly_markup * inv_pressure)
                    uf.price = _q2(max(Decimal("2.00"), Decimal("0.40") * uf.price + Decimal("0.60") * target_px))

                # Downstream buys upstream inputs pro-rata (prevents artificial loop-index starvation!) & produces goods
                for uf in up_firms:
                    uf.last_sales_qty = Decimal("0.00")
                ppi_num = Decimal("0.00")
                ppi_den = Decimal("0.00")
                dn_desired_map: dict[str, Decimal] = {}
                dn_cap_map: dict[str, Decimal] = {}
                for df in down_firms:
                    hours_d = firm_hours.get(df.firm_id, Decimal("0.00"))
                    labor_out = _q2(hours_d * effective_tfp * df.efficiency_eta / df.marginal_labor_per_unit)
                    cap_out = _q2(df.capacity_units * effective_tfp * df.efficiency_eta)
                    dn_cap_map[df.firm_id] = cap_out
                    dn_desired_map[df.firm_id] = min(cap_out, labor_out)

                total_dn_desired = sum(dn_desired_map.values(), Decimal("0.00"))
                total_up_avail = sum((uf.inventory for uf in up_firms), Decimal("0.00"))
                ration_factor = (
                    min(Decimal("1.0000"), _q4(total_up_avail / total_dn_desired))
                    if total_dn_desired > Decimal("0.00")
                    else Decimal("1.0000")
                )

                for df in down_firms:
                    cap_out = dn_cap_map[df.firm_id]
                    desired_in = _q2(dn_desired_map[df.firm_id] * ration_factor)
                    # Buy upstream input from lowest-priced active upstream firm
                    acquired_in = Decimal("0.00")
                    input_cost = Decimal("0.00")
                    for uf in sorted(up_firms, key=lambda x: x.price):
                        rem_need = _q2(desired_in - acquired_in)
                        if rem_need <= Decimal("0.00"):
                            break
                        avail_u = min(rem_need, uf.inventory)
                        if avail_u <= Decimal("0.00"):
                            continue
                        bill = _q2(avail_u * uf.price)
                        if w.deposits[df.firm_id] < bill:
                            ln = w.try_issue_loan(
                                borrower_id=df.firm_id,
                                borrower_kind="firm",
                                principal=_q2(bill - w.deposits[df.firm_id] + Decimal("50.00")),
                                interest_rate=_q4(w.policy_rate + Decimal("0.0200")),
                                maturity_period=t + 3,
                            )
                            if ln is None:
                                period_credit_rej += 1
                        paid = w.transfer(df.firm_id, uf.firm_id, bill)
                        qty_bought = _q2(paid / uf.price) if uf.price > Decimal("0") else Decimal("0.00")
                        uf.inventory = max(Decimal("0.00"), _q2(uf.inventory - qty_bought))
                        uf.last_sales_qty = _q2(uf.last_sales_qty + qty_bought)
                        firm_revenue[uf.firm_id] = _q2(firm_revenue.get(uf.firm_id, Decimal("0.00")) + paid)
                        acquired_in = _q2(acquired_in + qty_bought)
                        input_cost = _q2(input_cost + paid)
                        ppi_num = _q2(ppi_num + paid)
                        ppi_den = _q2(ppi_den + qty_bought)
                    firm_input_cost[df.firm_id] = input_cost

                    # Exogenous default shock on firm:dn_0 if configured
                    if cfg.corporate_default_shock_period > 0 and t == cfg.corporate_default_shock_period and df.firm_id == "firm:dn_0":
                        acquired_in = _q2(acquired_in * Decimal("0.10"))

                    df.last_output_qty = acquired_in
                    df.inventory = _q2(df.inventory + acquired_in)
                    total_cap_sum = _q2(total_cap_sum + cap_out)
                    total_out_sum = _q2(total_out_sum + acquired_in)

                    # Downstream pricing: TRUE realized average unit cost (inputs + actual wages + fixed cost + interest) + competitive markup
                    denom_d = max(Decimal("10.00"), acquired_in if acquired_in > Decimal("0") else df.capacity_units * Decimal("0.60"))
                    d_int = sum((_q2(ln.principal_remaining * ln.interest_rate) for ln in w.loans if ln.status == "active" and ln.borrower_id == df.firm_id), Decimal("0.00"))
                    unit_cost_d = _q2((input_cost + firm_wages_paid.get(df.firm_id, Decimal("0.00")) + df.fixed_sunk_cost + d_int) / denom_d)
                    inv_ratio = df.inventory / max(Decimal("10"), df.capacity_units)
                    demand_adj = Decimal("1.06") if inv_ratio < Decimal("0.18") else (Decimal("0.96") if inv_ratio > Decimal("0.55") else Decimal("1.00"))
                    comp_markup = Decimal("1.18") if len(down_firms) >= 3 else Decimal("1.30")
                    target_d_px = _q2(max(unit_cost_d * Decimal("1.05"), unit_cost_d * comp_markup * demand_adj))
                    df.price = _q2(max(Decimal("4.00"), Decimal("0.40") * df.price + Decimal("0.60") * target_d_px))

                ppi_t = _q2(ppi_num / ppi_den) if ppi_den > Decimal("0") else (up_firms[0].price if up_firms else Decimal("8.00"))

                # ── 5. Consumer Goods Market Clearing (Dixit-Stiglitz Monopolistic Competition, sigma=4) ──
                total_cons_qty = Decimal("0.00")
                total_cons_spend = Decimal("0.00")
                for df in down_firms:
                    df.last_sales_qty = Decimal("0.00")

                if down_firms:
                    # Inverse-price CES weights: cheaper firms win larger market share without artificial zero-sales starvation
                    raw_weights = {
                        df.firm_id: Decimal(str(float(max(Decimal("1.00"), df.price)) ** -4.0))
                        for df in down_firms
                    }
                    w_sum = sum(raw_weights.values(), Decimal("0.0"))
                    shares_d = {
                        fid: (wt / w_sum if w_sum > Decimal("0") else Decimal("1") / Decimal(len(down_firms)))
                        for fid, wt in raw_weights.items()
                    }
                    sorted_sellers = sorted(down_firms, key=lambda f: f.price)
                    # Rotate shopper order by period so bottom-wealth households (at tail of list)
                    # are never artificially locked out of shelves during high-demand booms!
                    rot = (t * 7) % len(w.persons)
                    ordered_shoppers = w.persons[rot:] + w.persons[:rot]
                    for p in ordered_shoppers:
                        budget = min(person_desired_spend.get(p.person_id, Decimal("0.00")), w.deposits[p.person_id])
                        bought_qty = Decimal("0.00")
                        spent_p = Decimal("0.00")
                        # Pass 1: CES preferred allocation across active sellers
                        for df in sorted_sellers:
                            alloc_b = _q2(budget * shares_d[df.firm_id])
                            if alloc_b <= Decimal("0.20") or df.inventory <= Decimal("0.00"):
                                continue
                            want_q = _q2(alloc_b / df.price)
                            fill_q = min(want_q, df.inventory)
                            if fill_q <= Decimal("0.00"):
                                continue
                            bill = _q2(fill_q * df.price)
                            paid = w.transfer(p.person_id, df.firm_id, bill)
                            act_q = _q2(paid / df.price)
                            df.inventory = max(Decimal("0.00"), _q2(df.inventory - act_q))
                            df.last_sales_qty = _q2(df.last_sales_qty + act_q)
                            firm_revenue[df.firm_id] = _q2(firm_revenue.get(df.firm_id, Decimal("0.00")) + paid)
                            bought_qty = _q2(bought_qty + act_q)
                            spent_p = _q2(spent_p + paid)
                        # Pass 2: Unfilled residual budget spills over to cheapest seller with remaining stock
                        for df in sorted_sellers:
                            rem_b = _q2(budget - spent_p)
                            if rem_b <= Decimal("0.50") or df.inventory <= Decimal("0.00"):
                                continue
                            want_q = _q2(rem_b / df.price)
                            fill_q = min(want_q, df.inventory)
                            if fill_q <= Decimal("0.00"):
                                continue
                            bill = _q2(fill_q * df.price)
                            paid = w.transfer(p.person_id, df.firm_id, bill)
                            act_q = _q2(paid / df.price)
                            df.inventory = max(Decimal("0.00"), _q2(df.inventory - act_q))
                            df.last_sales_qty = _q2(df.last_sales_qty + act_q)
                            firm_revenue[df.firm_id] = _q2(firm_revenue.get(df.firm_id, Decimal("0.00")) + paid)
                            bought_qty = _q2(bought_qty + act_q)
                            spent_p = _q2(spent_p + paid)
                        p.last_consumption_qty = bought_qty
                        total_cons_qty = _q2(total_cons_qty + bought_qty)
                        total_cons_spend = _q2(total_cons_spend + spent_p)

                cpi_t = _q2(total_cons_spend / total_cons_qty) if total_cons_qty > Decimal("0") else avg_goods_price
                if t == 1:
                    base_cpi = cpi_t
                cpi_inf = _q4((cpi_t - prev_cpi) / max(Decimal("0.01"), prev_cpi))

                # ── 6. Firm Financial Settlement, Fixed Costs, Debt Service, CapEx, Bankruptcy & Dividends ──
                for f in list(w.firms):
                    if not f.active:
                        continue
                    # Fixed sunk cost paid out as vendor/maintenance fees recycled to middle/general workers (strict SFC!)
                    maint_target = w.persons[t % len(w.persons)].person_id
                    paid_fc = w.transfer(f.firm_id, maint_target, f.fixed_sunk_cost)
                    fc_shortfall = _q2(f.fixed_sunk_cost - paid_fc)

                    # Debt service on active loans (pay full interest always; enforce maturity principal;
                    # pre-maturity principal amortization comes from cash surplus above working-capital buffer)
                    firm_loans = [ln for ln in w.loans if ln.status == "active" and ln.borrower_id == f.firm_id]
                    debt_shortfall = Decimal("0.00")
                    for ln in firm_loans:
                        interest_due = _q2(ln.principal_remaining * ln.interest_rate)
                        is_mature = t >= ln.maturity_period
                        if is_mature:
                            prin_due = _q2(ln.principal_remaining * Decimal("0.35"))
                        else:
                            avail_surplus = max(Decimal("0.00"), _q2(w.deposits[f.firm_id] - interest_due - f.fixed_sunk_cost))
                            prin_due = min(_q2(ln.principal_remaining * Decimal("0.18")), avail_surplus)
                        if ln.principal_remaining <= Decimal("20.00") and w.deposits[f.firm_id] >= _q2(interest_due + ln.principal_remaining):
                            prin_due = ln.principal_remaining
                        due = _q2(interest_due + prin_due)
                        if w.deposits[f.firm_id] >= due:
                            _, int_paid = w.repay_loan(ln, prin_due, interest_due)
                            firm_interest_paid[f.firm_id] = _q2(firm_interest_paid.get(f.firm_id, Decimal("0.00")) + int_paid)
                        else:
                            int_paid = Decimal("0.00")
                            if w.deposits[f.firm_id] > Decimal("0.00"):
                                _, int_paid = w.repay_loan(ln, prin_due, interest_due)
                                firm_interest_paid[f.firm_id] = _q2(firm_interest_paid.get(f.firm_id, Decimal("0.00")) + int_paid)
                            # Unpaid interest or unpaid mature principal triggers solvency pressure
                            debt_shortfall = _q2(debt_shortfall + max(Decimal("0.00"), interest_due - int_paid))

                    # Exogenous debt-default shock trigger on firm:dn_0 (Lehman-scale systemic corporate default
                    # wiping ~99.2% of commercial bank equity, driving CAR below min_car_ratio unless CB/TARP intervenes!)
                    if cfg.corporate_default_shock_period > 0 and t == cfg.corporate_default_shock_period and f.firm_id == "firm:dn_0":
                        shock_ln = w.try_issue_loan(
                            borrower_id=f.firm_id,
                            borrower_kind="firm",
                            principal=_q2(w.bank_equity * Decimal("0.992")),
                            interest_rate=w.policy_rate,
                            maturity_period=t,
                        )
                        if shock_ln is not None:
                            # Drain cash into fixed-cost loss (recycled to high-wealth bondholders/vendors so M2 conserved!)
                            w.transfer(f.firm_id, w.persons[0].person_id, w.deposits[f.firm_id])
                            debt_shortfall = shock_ln.principal_remaining

                    # Check Soft Budget (SOE) vs Hard Bankruptcy (Private)
                    # Private firms fail only on persistent/material insolvency (cannot cover debt/fixed cost for 2 periods or severe debt default)
                    cash_short = (fc_shortfall > Decimal("25.00") or debt_shortfall > Decimal("80.00")) and w.deposits[f.firm_id] < Decimal("10.00")
                    if cash_short:
                        f.consecutive_losses += 1
                    else:
                        f.consecutive_losses = 0
                    insolvent = cash_short and (debt_shortfall > Decimal("200.00") or f.consecutive_losses >= 2)
                    if insolvent:
                        if f.ownership == "soe" and cfg.soe_soft_budget_backstop:
                            # State soft budget backstop via Treasury bond if needed (capped to avoid infinite fake GDP!)
                            bailout = _q2(min(Decimal("800.00"), max(Decimal("250.00"), fc_shortfall + debt_shortfall)))
                            if w.deposits["treasury"] < bailout and cfg.allow_deficit_bonds:
                                w.issue_sovereign_bond_to_bank(t, bailout)
                            w.transfer("treasury", f.firm_id, bailout)
                            f.consecutive_losses = 0
                        else:
                            # HARD BANKRUPTCY: adjudicate debt default in cn_arbitration (when enabled),
                            # write off unpaid loans (hits Bank Equity/CAR!), delist equity, lay off workers!
                            firm_active_loans = [x for x in w.loans if x.status == "active" and x.borrower_id == f.firm_id]
                            if cn_fed is not None and firm_active_loans:
                                tot_def = _q2(sum((ln.principal_remaining for ln in firm_active_loans), Decimal("0.00")))
                                recov = _q2(min(tot_def, max(Decimal("0.00"), w.deposits[f.firm_id])))
                                if recov > Decimal("0.00"):
                                    # Apply residual deposit toward principal repayment cleanly before arbitration write-off
                                    rem_rec = recov
                                    for ln in firm_active_loans:
                                        if rem_rec <= Decimal("0.00"):
                                            break
                                        pay_p = min(rem_rec, ln.principal_remaining)
                                        w.repay_loan(ln, pay_p, Decimal("0.00"))
                                        rem_rec = _q2(rem_rec - pay_p)
                                cn_fed.adjudicate_corporate_default_arbitration(
                                    firm_id=f.firm_id,
                                    period=t,
                                    disputed_amount=tot_def,
                                    recovery_amount=recov,
                                )
                            for ln in [x for x in w.loans if x.status == "active" and x.borrower_id == f.firm_id]:
                                w.write_off_loan(ln)
                            f.active = False
                            f.capacity_units = Decimal("0.00")
                            f.book_value = Decimal("0.00")
                            w.issuer_listed[f.firm_id] = False
                            w.share_price[f.firm_id] = Decimal("0.00")
                            for hid in list(w.shares[f.firm_id].keys()):
                                w.shares[f.firm_id][hid] = 0
                            if w._ex_sdk is not None and w._cap_sdk is not None:
                                w._ex_sdk.actions.invoke("EquityExchangeService.delist_bankrupt_issuer", issuer_org=f.firm_id)
                                w._cap_sdk.actions.invoke("CapitalFormationService.scrap_asset", asset_id=f"CAP-{f.firm_id}")
                            for p in w.persons:
                                if p.employer_id == f.firm_id:
                                    p.employer_id = None
                            bankrupt_cum += 1
                            continue

                    # CapEx Investment Decision: depends directly on REAL after-tax expected ROC vs Bank Loan Interest Rate
                    # (capex_unit_cost scales with current price level so there is ZERO nominal money illusion!),
                    # subject to realistic corporate balance-sheet leverage discipline (debt <= 1.8x book value)!
                    # Note: an unregulated private monopolist restricts capacity expansion to defend monopoly rents,
                    # whereas a public-utility SOE invests under a universal-service infrastructure mandate.
                    util_f = f.last_output_qty / max(Decimal("1.00"), f.capacity_units * effective_tfp * f.efficiency_eta)
                    capex_unit_cost = max(Decimal("4.00"), _q2(avg_goods_price * Decimal("1.15")))
                    is_priv_mono = f.sector == "upstream" and len(up_firms) == 1 and not f.public_utility_pricing
                    if f.public_utility_pricing:
                        # Utility SOE invests based on real physical capacity need & public-infrastructure return
                        expected_margin = max(Decimal("0.00"), f.price * Decimal("0.28") * (Decimal("1.00") - cfg.tax_rate))
                        util_gate = Decimal("0.40")
                        capex_cap_frac = Decimal("0.14")
                    elif is_priv_mono:
                        # Unregulated monopolist restricts capacity expansion (only invests when tight, caps growth)
                        expected_margin = max(Decimal("0.00"), f.price * Decimal("0.20") * (Decimal("1.00") - cfg.tax_rate))
                        util_gate = Decimal("0.68")
                        capex_cap_frac = Decimal("0.06")
                    else:
                        expected_margin = max(Decimal("0.00"), f.price * Decimal("0.25") * (Decimal("1.00") - cfg.tax_rate))
                        util_gate = Decimal("0.45")
                        capex_cap_frac = Decimal("0.13")
                    # Fisher Real Interest Rate channel: firms compare real expected ROC against
                    # REAL borrowing rate (nominal loan_rate - average expected inflation pi_e)!
                    # Under deflation (pi_e < 0) with sticky nominal rates, real borrowing costs surge -> CapEx freezes!
                    avg_pi_exp = _q4(
                        sum((p.inflation_expectation for p in w.persons), Decimal("0.0000"))
                        / Decimal(len(w.persons))
                    )
                    rel_scale = Decimal("2.10") if f.sector == "upstream" else Decimal("1.00")
                    expected_roc = (expected_margin * rel_scale * f.efficiency_eta * max(Decimal("0.55"), util_f)) / capex_unit_cost - f.depreciation_rate
                    loan_rate = _q4(w.policy_rate + Decimal("0.0200"))
                    real_loan_rate = _q4(loan_rate - avg_pi_exp)
                    firm_debt_now = sum((ln.principal_remaining for ln in w.loans if ln.status == "active" and ln.borrower_id == f.firm_id), Decimal("0.00"))
                    leverage_ok = firm_debt_now < _q2(f.book_value * Decimal("1.80"))
                    f.last_capex_spent = Decimal("0.00")
                    if expected_roc > real_loan_rate and util_f > util_gate and leverage_ok:
                        target_add_cap = _q2(f.capacity_units * min(capex_cap_frac, Decimal("0.04") + (expected_roc - real_loan_rate) * Decimal("0.85")))
                        capex_cost = _q2(target_add_cap * capex_unit_cost)
                        ln_capex = w.try_issue_loan(
                            borrower_id=f.firm_id,
                            borrower_kind="firm",
                            principal=capex_cost,
                            interest_rate=loan_rate,
                            maturity_period=t + 6,
                        )
                        if ln_capex is not None:
                            capex_paid = Decimal("0.00")
                            skilled = [p for p in w.persons if p.tier in ("high", "mid")]
                            per_sk = _q2(capex_cost / Decimal(len(skilled)))
                            for sp in skilled:
                                capex_paid = _q2(capex_paid + w.transfer(f.firm_id, sp.person_id, per_sk))
                            added_cap = _q2(capex_paid / capex_unit_cost)
                            f.capacity_units = _q2(f.capacity_units + added_cap)
                            f.book_value = _q2(f.book_value + capex_paid)
                            f.last_capex_spent = capex_paid
                            period_capex = _q2(period_capex + capex_paid)
                            if capex_paid > Decimal("0.00"):
                                capex_upgrades_count += 1
                            if w._cap_sdk is not None and capex_paid > Decimal("0.00"):
                                w._cap_sdk.actions.invoke(
                                    "CapitalFormationService.invest_capacity",
                                    capex_id=f"CX-{f.firm_id}-P{t}",
                                    asset_id=f"CAP-{f.firm_id}",
                                    period=t,
                                    invested_amount=capex_paid,
                                    added_capacity_units=added_cap,
                                    financed_by_debt=True,
                                )
                        else:
                            period_credit_rej += 1

                    # Exact cashflow-consistent corporate profit, ADICO progressive CIT / CapEx credits,
                    # de-godified tax compliance + audit/levy + repeat-offender revocation, and dividend payout
                    realized_rev = firm_revenue.get(f.firm_id, Decimal("0.00"))
                    realized_costs = _q2(
                        firm_input_cost.get(f.firm_id, Decimal("0.00"))
                        + firm_wages_paid.get(f.firm_id, Decimal("0.00"))
                        + f.fixed_sunk_cost
                        + firm_interest_paid.get(f.firm_id, Decimal("0.00"))
                    )
                    profit = _q2(realized_rev - realized_costs)
                    f.last_profit = profit
                    cash_buffer = _q2(f.fixed_sunk_cost * Decimal("2.50") + f.wage_rate * Decimal("120"))
                    distributable = max(Decimal("0.00"), _q2(w.deposits[f.firm_id] - cash_buffer))
                    revoked_now = False
                    taxable_trigger = (
                        (profit > Decimal("0.00") and w.deposits[f.firm_id] > Decimal("1.00"))
                        if cfg.charter is not None
                        else (profit > Decimal("0.00") and distributable > Decimal("0.00"))
                    )
                    if taxable_trigger:
                        if cfg.charter is not None:
                            eff_cit_rate, cit_evs = compute_adico_effective_cit_rate(
                                cfg.charter,
                                period=t,
                                org_id=f.firm_id,
                                sector=f.sector,
                                pretax_profit=profit,
                                capex_spent=f.last_capex_spent,
                            )
                            adico_events_log.extend(cit_evs)
                            cit_due = _q2(min(w.deposits[f.firm_id], profit * eff_cit_rate))
                        else:
                            eff_cit_rate = cfg.tax_rate
                            cit_due = _q2(min(distributable, profit * eff_cit_rate))
                        comp_ratio = max(
                            Decimal("0.00"),
                            min(Decimal("1.00"), cfg.firm_tax_compliance_map.get(f.firm_id, Decimal("1.00"))),
                        )
                        voluntary_cit = _q2(cit_due * comp_ratio)
                        evaded_cit = _q2(cit_due - voluntary_cit)
                        total_tax_due = _q2(total_tax_due + cit_due)
                        paid_vol = w.transfer(f.firm_id, "treasury", voluntary_cit)
                        total_tax_voluntary = _q2(total_tax_voluntary + paid_vol)
                        period_tax_rev = _q2(period_tax_rev + paid_vol)
                        if cn_fed is not None and paid_vol > Decimal("0.00"):
                            cn_fed.record_cit_filing(
                                firm_id=f.firm_id,
                                period=t,
                                paid_tax=paid_vol,
                                effective_rate=eff_cit_rate,
                            )

                        # De-godified compliance audit & enforcement governed by charter.enforcement + ADICO
                        if evaded_cit > Decimal("0.00") and cfg.charter is not None:
                            audit_prob = float(cfg.charter.enforcement.audit_probability)
                            if audit_prob >= 1.0 or (audit_prob > 0.0 and w.rng.random() < audit_prob):
                                pen_mult = cfg.charter.enforcement.penalty_multiplier
                                pen_due = _q2(evaded_cit * pen_mult)
                                levy_target = _q2(evaded_cit + pen_due)
                                paid_levy = Decimal("0.00")
                                if cfg.charter.enforcement.allow_compulsory_levy and levy_target > Decimal("0.00"):
                                    paid_levy = w.transfer(f.firm_id, "treasury", levy_target)
                                    period_tax_rev = _q2(period_tax_rev + paid_levy)
                                rec_tax = min(evaded_cit, paid_levy)
                                rec_pen = max(Decimal("0.00"), _q2(paid_levy - rec_tax))
                                total_tax_recovered = _q2(total_tax_recovered + rec_tax)
                                total_penalties_collected = _q2(total_penalties_collected + rec_pen)
                                f.evasion_strikes += 1
                                if cn_fed is not None and paid_levy > Decimal("0.00"):
                                    cn_fed.enforce_tax_evasion_audit(
                                        firm_id=f.firm_id,
                                        period=t,
                                        verified_tax_due=cit_due,
                                        declared_tax_paid=paid_vol,
                                        penalty_multiplier=pen_mult,
                                        levy_amount=paid_levy,
                                        reason=f"第 {t} 期查实少报企业所得税（应缴 {cit_due} / 实报 {paid_vol}）",
                                    )
                                rev_hits = evaluate_adico_repeat_offender_clauses(
                                    cfg.charter,
                                    period=t,
                                    org_id=f.firm_id,
                                    sector=f.sector,
                                    evasion_strikes=f.evasion_strikes,
                                )
                                if rev_hits:
                                    for _cl, rev_ev in rev_hits:
                                        adico_events_log.append(rev_ev)
                                    if cn_fed is not None:
                                        cn_fed.revoke_repeat_offender_license(
                                            firm_id=f.firm_id,
                                            period=t,
                                            reason=rev_hits[0][1].summary,
                                        )
                                    for ln in [x for x in w.loans if x.status == "active" and x.borrower_id == f.firm_id]:
                                        w.write_off_loan(ln)
                                    f.active = False
                                    f.capacity_units = Decimal("0.00")
                                    f.book_value = Decimal("0.00")
                                    w.issuer_listed[f.firm_id] = False
                                    w.share_price[f.firm_id] = Decimal("0.00")
                                    for hid in list(w.shares[f.firm_id].keys()):
                                        w.shares[f.firm_id][hid] = 0
                                    for p in w.persons:
                                        if p.employer_id == f.firm_id:
                                            p.employer_id = None
                                    bankrupt_cum += 1
                                    revoked_now = True

                        if not revoked_now:
                            after_tax = max(Decimal("0.00"), _q2(min(w.deposits[f.firm_id] - cash_buffer, profit - cit_due)))
                            payout_ratio = (
                                cfg.charter.min_dividend_for(f.sector)
                                if cfg.charter is not None
                                else (cfg.soe_dividend_to_state_ratio if f.ownership == "soe" else Decimal("0.50"))
                            )
                            div_pool = _q2(after_tax * payout_ratio)
                            f.last_dividend = div_pool
                            if div_pool >= Decimal("10.00"):
                                for hid, bps in w.shares[f.firm_id].items():
                                    if bps > 0:
                                        share_div = _q2(div_pool * Decimal(bps) / Decimal("10000"))
                                        if share_div > Decimal("0.00"):
                                            paid_div = w.transfer(f.firm_id, hid, share_div)
                                            # SOE dividends remitted to Treasury count as fiscal receipts recycled into public goods!
                                            if hid == "treasury":
                                                period_tax_rev = _q2(period_tax_rev + paid_div)
                    if revoked_now:
                        continue

                    # Downward-rigid wage update based on utilization & inventory
                    inv_r = f.inventory / max(Decimal("10"), f.capacity_units)
                    if inv_r < Decimal("0.15") and util_f > Decimal("0.75"):
                        f.wage_rate = _q2(f.wage_rate * Decimal("1.04"))
                    elif inv_r > Decimal("0.55") or profit < Decimal("0.00"):
                        f.wage_rate = max(Decimal("3.00"), _q2(f.wage_rate * Decimal("0.975")))  # downward sticky!

                    # Capacity depreciation
                    dep_c = _q2(f.capacity_units * f.depreciation_rate)
                    dep_v = _q2(f.book_value * f.depreciation_rate)
                    f.capacity_units = max(Decimal("10.00"), _q2(f.capacity_units - dep_c))
                    f.book_value = max(Decimal("0.00"), _q2(f.book_value - dep_v))
                    if w._cap_sdk is not None:
                        w._cap_sdk.actions.invoke("CapitalFormationService.depreciate_asset", asset_id=f"CAP-{f.firm_id}")

                # ── 6B. Declarative ADICO Antitrust Windfall Surtax & Sector HHI Telemetry ──
                if cfg.charter is not None:
                    total_produced_units_int += int(round(float(total_out_sum)))
                    total_sold_units_int += int(round(float(total_cons_qty)))
                    for sec_name in ("upstream", "downstream"):
                        sec_firms = [f for f in w.firms if f.active and f.sector == sec_name]
                        sec_revs = [firm_revenue.get(f.firm_id, Decimal("0.00")) for f in sec_firms]
                        tot_sec_rev = sum(sec_revs, Decimal("0.00"))
                        if tot_sec_rev > Decimal("0.00"):
                            hhi_samples.append(
                                compute_hhi({sf.firm_id: firm_revenue.get(sf.firm_id, Decimal("0.00")) for sf in sec_firms})
                            )
                            anti_thresholds = [
                                c.threshold
                                for c in cfg.charter.adico_clauses
                                if c.aim == "ANTITRUST_WINDFALL_SURTAX" and c.applies_to(sec_name)
                            ]
                            min_dom_th = min(anti_thresholds) if anti_thresholds else Decimal("0.65")
                            for sf in sec_firms:
                                srev = firm_revenue.get(sf.firm_id, Decimal("0.00"))
                                share = _q4(srev / tot_sec_rev)
                                if not sf.public_utility_pricing and share >= min_dom_th:
                                    sf.consecutive_dominant_periods += 1
                                else:
                                    sf.consecutive_dominant_periods = 0
                                if not sf.public_utility_pricing and anti_thresholds:
                                    hits = evaluate_adico_antitrust_clauses(
                                        cfg.charter,
                                        period=t,
                                        org_id=sf.firm_id,
                                        sector=sec_name,
                                        market_share=share,
                                        consecutive_dominant_periods=sf.consecutive_dominant_periods,
                                        period_revenue=srev,
                                    )
                                    for _cl, surtax, aev in hits:
                                        paid_sur = w.transfer(sf.firm_id, "treasury", surtax)
                                        period_tax_rev = _q2(period_tax_rev + paid_sur)
                                        total_penalties_collected = _q2(total_penalties_collected + paid_sur)
                                        adico_events_log.append(aev)
                                        if cn_fed is not None and paid_sur > Decimal("0.00"):
                                            cn_fed.enforce_antitrust_penalty(
                                                firm_id=sf.firm_id,
                                                period=t,
                                                surtax_amount=paid_sur,
                                                summary=aev.summary,
                                            )

                # ── 7. Fiscal Public Goods Investment (TFP Externality!) & Harberger Tax-Collection Friction ──
                # Invest public_goods_budget_share of tax revenues into PublicCapitalLedger (100% paid back in cash -> exact SFC!).
                # Per Barro (1990) & Harberger excess-burden public finance, confiscatory tax rates incur quadratic
                # bureaucratic/compliance drag (tau^2): the cash is still paid as salaries (exact M2 conservation),
                # but only the productive fraction adds real physical public capital & real GDP!
                pub_inv = _q2(period_tax_rev * cfg.public_goods_budget_share)
                if pub_inv > Decimal("0.00") and w.deposits["treasury"] >= pub_inv:
                    per_p_pub = _q2(pub_inv / Decimal(len(w.persons)))
                    paid_pg = Decimal("0.00")
                    for p in w.persons:
                        paid_pg = _q2(paid_pg + w.transfer("treasury", p.person_id, per_p_pub))
                    admin_eff = max(Decimal("0.30"), Decimal("1.00") - Decimal("1.10") * cfg.tax_rate * cfg.tax_rate)
                    period_pub_goods = _q2(paid_pg * admin_eff + jg_public_works_spend)
                else:
                    period_pub_goods = jg_public_works_spend

                dep_g = _q2(w.public_capital * Decimal("0.0400"))
                w.public_capital = max(Decimal("0.00"), _q2(w.public_capital - dep_g + period_pub_goods))
                w.tfp_multiplier = compute_tfp_multiplier(w.public_capital, w.baseline_public_capital, cfg.tfp_elasticity)
                if w._fis_sdk is not None:
                    w._fis_sdk.actions.invoke("PublicGoodsFiscalService.invest_public_goods", jurisdiction_id="STATE-1", investment_amount=period_pub_goods)

                # Recycle excess bank equity back as dividend to Treasury so bank doesn't hoard M2 permanently
                if w.bank_equity > _q2(cfg.initial_bank_reserves + cfg.initial_bank_bonds + Decimal("2000.00")):
                    w.distribute_bank_excess_equity("treasury", Decimal("500.00"))

                # ── 8. Equity Exchange Periodic Call Auction (Tobin Portfolio-Balance Asset Price Channel!) ──
                listed_firms = [f for f in w.firms if f.active and w.issuer_listed.get(f.firm_id, False) and f.ownership == "private"]
                for lf in listed_firms:
                    ref_px = w.share_price[lf.firm_id]
                    # Fundamental valuation per bps = discounted earnings/book value (sensitive to policy_rate!)
                    disc = max(Decimal("0.035"), w.policy_rate + Decimal("0.030"))
                    fund_val = max(Decimal("0.30"), _q2((max(Decimal("0.00"), lf.last_profit) / disc + lf.book_value * Decimal("0.40")) / Decimal("10000")))
                    orders: list[EquityOrderInput] = []
                    hmap = w.shares[lf.firm_id]
                    for idx_p, p in enumerate(w.persons):
                        dep_p = w.deposits[p.person_id]
                        held = hmap.get(p.person_id, 0)
                        eq_val_p = self._person_equity_value(w, p.person_id)
                        tot_nw_p = max(Decimal("1.00"), _q2(dep_p + eq_val_p))
                        eq_share_p = eq_val_p / tot_nw_p
                        # Tobin portfolio-balance targets (respecting DeepSeek explicit buy/sell stance when active!)
                        llm_mode = hasattr(w.brain, "role_system_prompt")
                        stance_p = person_equity_stance.get(p.person_id, "hold")
                        target_eq_share = Decimal("0.65") if p.tier == "high" else (Decimal("0.35") if p.tier == "mid" else Decimal("0.10"))
                        precaution_cash = avg_goods_price * Decimal("14.0")
                        excess_cash = dep_p - precaution_cash
                        wants_buy = (stance_p == "buy" and excess_cash > Decimal("60.00")) if llm_mode else (excess_cash > Decimal("120.00") and eq_share_p < target_eq_share)
                        wants_sell = (stance_p == "sell" and held >= 10) if llm_mode else False
                        if wants_buy:
                            # Portfolio is underweight equities vs cash -> bid up equities proportionally to excess liquidity!
                            liq_gap = max(Decimal("0.15"), target_eq_share - eq_share_p)
                            liq_boost = Decimal("1.00") + min(Decimal("1.50"), excess_cash / Decimal("2800.00") + liq_gap * Decimal("0.50"))
                            bid_px = _q2(max(Decimal("0.20"), max(ref_px, fund_val) * liq_boost))
                            spend_cap = min(excess_cash * Decimal("0.30"), _q2(tot_nw_p * liq_gap * Decimal("0.45")))
                            max_bps = min(500, int(spend_cap / max(Decimal("0.10"), bid_px)))
                            if max_bps >= 5:
                                orders.append(EquityOrderInput(f"B-{t}-{idx_p}", p.person_id, "person", "buy", bid_px, max_bps))
                        elif wants_sell or (held >= 10 and dep_p < avg_goods_price * Decimal("9.0")):
                            # Explicit DeepSeek sell or cash-strapped fire-sale below reference price
                            ask_px = _q2(max(Decimal("0.20"), ref_px * Decimal("0.94")))
                            sell_bps = min(held, max(10, held // 4))
                            orders.append(EquityOrderInput(f"S-{t}-{idx_p}", p.person_id, "person", "sell", ask_px, sell_bps))
                        elif held >= 15 and (eq_share_p > target_eq_share + Decimal("0.04") or ref_px > fund_val * Decimal("1.05")):
                            # Portfolio rebalancing / profit-taking limit ask slightly above reference price
                            ask_px = _q2(max(Decimal("0.20"), ref_px * Decimal("1.03")))
                            sell_bps = min(held, max(10, held // 8))
                            orders.append(EquityOrderInput(f"S-{t}-{idx_p}", p.person_id, "person", "sell", ask_px, sell_bps))
                    clear_px, fills = clear_call_auction(orders, reference_price=ref_px)
                    if fills:
                        w.share_price[lf.firm_id] = clear_px
                        for fl in fills:
                            cost = _q2(Decimal(fl.shares_bps) * clear_px)
                            if w.deposits.get(fl.buyer_id, Decimal("0.00")) >= cost and hmap.get(fl.seller_id, 0) >= fl.shares_bps:
                                w.transfer(fl.buyer_id, fl.seller_id, cost)
                                hmap[fl.seller_id] -= fl.shares_bps
                                hmap[fl.buyer_id] = hmap.get(fl.buyer_id, 0) + fl.shares_bps
                                if w._ex_sdk is not None:
                                    w._ex_sdk.actions.invoke(
                                        "EquityExchangeService.transfer_shares",
                                        issuer_org=lf.firm_id,
                                        seller_id=fl.seller_id,
                                        buyer_id=fl.buyer_id,
                                        buyer_kind="person",
                                        shares_bps=fl.shares_bps,
                                        clearing_price=clear_px,
                                    )
                    else:
                        # Drift reference price via Walrasian excess-demand/supply discovery on one-sided books
                        n_buy_ord = sum(1 for o in orders if o.side == "buy")
                        n_sell_ord = sum(1 for o in orders if o.side == "sell")
                        rich_avg_cash = sum((w.deposits[p.person_id] for p in w.persons if p.tier == "high"), Decimal("0.00")) / max(1, sum(1 for p in w.persons if p.tier == "high"))
                        liq_factor = Decimal("1.00") + min(Decimal("2.50"), max(Decimal("0.00"), (rich_avg_cash - Decimal("2000.00")) / Decimal("3500.00")))
                        if hasattr(w.brain, "role_system_prompt") and n_buy_ord > 0 and n_sell_ord == 0:
                            w.share_price[lf.firm_id] = _q2(max(ref_px * Decimal("1.08"), Decimal("0.65") * ref_px + Decimal("0.35") * fund_val * liq_factor))
                        elif hasattr(w.brain, "role_system_prompt") and n_sell_ord > 0 and n_buy_ord == 0:
                            w.share_price[lf.firm_id] = _q2(max(Decimal("0.15"), min(ref_px * Decimal("0.93"), Decimal("0.75") * ref_px + Decimal("0.25") * fund_val)))
                        else:
                            w.share_price[lf.firm_id] = _q2(Decimal("0.75") * ref_px + Decimal("0.25") * fund_val * liq_factor)

                # Update each person's prior real net worth for next period's loss-aversion baseline
                # and reconcile realized flows into live NaturalPersonRole OSDK OntologyRuntime if active!
                nw_list: list[Decimal] = []
                for p in w.persons:
                    nw = _q2(w.deposits[p.person_id] + self._person_equity_value(w, p.person_id))
                    nw_list.append(nw)
                    p.prior_real_net_worth = _q2(nw / max(Decimal("0.01"), cpi_t))
                    if hasattr(w.brain, "sync_period_settlement"):
                        emp_obj = active_firms_map.get(p.employer_id) if p.employer_id else None
                        w.brain.sync_period_settlement(
                            person_id=p.person_id,
                            period=t,
                            target_deposit=w.deposits[p.person_id],
                            labor_hours=p.last_labor_hours,
                            consumption_qty=p.last_consumption_qty,
                            consumption_spend=_q2(p.last_consumption_qty * cpi_t),
                            goods_price=cpi_t,
                            perceived_unemployment_rate=prev_unemp,
                            employer_org=emp_obj.firm_id if emp_obj is not None else None,
                            wage_rate=_q2(emp_obj.wage_rate * p.skill_wage_mult) if emp_obj is not None else Decimal("0.00"),
                        )

                # ── 9. Compute Macro Dashboard & Verify Exact Zero L0 SFC Conservation ──
                m2_err, bank_err, cb_err, eq_err = w.check_sfc_invariants()
                step_max_err = max(m2_err, bank_err, cb_err, Decimal(eq_err))
                if step_max_err > max_cons_err:
                    max_cons_err = step_max_err
                if step_max_err > Decimal("0.00"):
                    all_sfc_ok = False

                real_gdp = _q2(total_cons_qty * base_cpi + period_capex * (base_cpi / max(Decimal("1"), cpi_t)) + period_pub_goods * (base_cpi / max(Decimal("1"), cpi_t)))
                nominal_gdp = _q2(total_cons_spend + period_capex + period_pub_goods)
                velocity = _q4(nominal_gdp / max(Decimal("1.00"), w.bank_deposits))
                leverage = _q4((w.bank_loans + w.sovereign_debt) / max(Decimal("1.00"), nominal_gdp))
                unemp_rate = _q4(Decimal(len(w.persons) - employed_count) / Decimal(len(w.persons)))
                part_rate = _q4(Decimal(participating_count) / Decimal(len(w.persons)))
                cap_util = _q4(total_out_sum / max(Decimal("1.00"), total_cap_sum))
                car_now = _q4(w.bank_equity / w.bank_loans) if w.bank_loans > Decimal("0.00") else Decimal("1.0000")
                eq_mcap = sum((_q2(Decimal("10000") * w.share_price[fid]) for fid, ok in w.issuer_listed.items() if ok), Decimal("0.00"))
                eq_idx = (
                    _q4(sum((w.share_price[f.firm_id] for f in listed_firms), Decimal("0.00")) / Decimal(len(listed_firms)))
                    if listed_firms
                    else base_eq_idx
                )
                if t == 1 and eq_idx > Decimal("0"):
                    base_eq_idx = eq_idx
                gini_t = self._compute_gini(nw_list)
                bottom20_n = max(1, len(w.persons) // 5)
                bottom20_ps = sorted_by_nw[:bottom20_n]
                b20_surv = _q4(
                    Decimal(sum(1 for bp in bottom20_ps if bp.last_consumption_qty >= bp.survival_floor))
                    / Decimal(len(bottom20_ps))
                )
                fiscal_def = _q2((period_welfare + period_pub_goods) - period_tax_rev)
                total_credit_rej += period_credit_rej

                metrics_list.append(
                    MacroPeriodMetrics(
                        period=t,
                        cpi=cpi_t,
                        ppi=ppi_t,
                        cpi_inflation=cpi_inf,
                        real_gdp=real_gdp,
                        nominal_gdp=nominal_gdp,
                        capacity_utilization=cap_util,
                        total_capex=period_capex,
                        m0_base_money=w.cb_base_money,
                        m2_money_supply=w.bank_deposits,
                        money_velocity=velocity,
                        total_loans=w.bank_loans,
                        macro_leverage=leverage,
                        policy_rate=w.policy_rate,
                        bank_equity=w.bank_equity,
                        bank_car=car_now,
                        bank_npl_cumulative=w.bank_npl_cum,
                        credit_rejections=period_credit_rej,
                        unemployment_rate=unemp_rate,
                        labor_participation_rate=part_rate,
                        total_labor_hours=total_labor_h,
                        total_consumption_qty=total_cons_qty,
                        total_consumption_spend=total_cons_spend,
                        gini_net_worth=gini_t,
                        bottom20_survival_rate=b20_surv,
                        equity_price_index=eq_idx,
                        equity_market_cap=eq_mcap,
                        active_firms=sum(1 for f in w.firms if f.active),
                        bankrupt_firms_cumulative=bankrupt_cum,
                        fiscal_tax_revenue=period_tax_rev,
                        fiscal_welfare_spend=period_welfare,
                        fiscal_public_goods_spend=period_pub_goods,
                        fiscal_deficit=fiscal_def,
                        sovereign_debt=w.sovereign_debt,
                        tfp_multiplier=w.tfp_multiplier,
                        m2_conservation_error=m2_err,
                        bank_balance_error=bank_err,
                        cb_balance_error=cb_err,
                        equity_share_error=eq_err,
                    )
                )
                prev_cpi = cpi_t
                prev_unemp = unemp_rate

            osdk_drift = w.verify_osdk_mirror_drift()
            if hasattr(w.brain, "verify_balance_sheet_drift"):
                p_drift = w.brain.verify_balance_sheet_drift(w.deposits)
                if p_drift > osdk_drift:
                    osdk_drift = p_drift
            n_p = Decimal(len(metrics_list))
            last = metrics_list[-1]
            first = metrics_list[0]
            cum_inf = _q4((last.cpi - first.cpi) / max(Decimal("0.01"), first.cpi))
            eq_gain = last.equity_price_index / max(Decimal("0.01"), first.equity_price_index)
            cpi_gain = last.cpi / max(Decimal("0.01"), first.cpi)
            macro_sust_dict: dict[str, Any] | None = None
            if cfg.charter is not None:
                final_hh_cash = _q2(sum((w.deposits[p.person_id] for p in w.persons), Decimal("0.00")))
                ending_unsold = int(round(float(sum((f.inventory for f in w.firms if f.active), Decimal("0.00")))))
                avg_hhi_val = (
                    _q4(sum(hhi_samples, Decimal("0.0000")) / Decimal(len(hhi_samples)))
                    if hhi_samples
                    else Decimal("0.0000")
                )
                max_abs_inf = max((abs(m.cpi_inflation) * Decimal("100") for m in metrics_list), default=Decimal("0.00"))
                vitals = MacroVitalSigns(
                    periods_observed=len(metrics_list),
                    initial_household_cash=init_household_cash,
                    final_household_cash=final_hh_cash,
                    total_produced_units=max(1, total_produced_units_int),
                    total_sold_units=total_sold_units_int,
                    ending_unsold_units=ending_unsold,
                    total_gdp_nominal=_q2(sum((m.nominal_gdp for m in metrics_list), Decimal("0.00"))),
                    avg_hhi=avg_hhi_val,
                    max_abs_inflation_pct=_q2(max_abs_inf),
                    total_tax_due=total_tax_due,
                    total_tax_voluntarily_paid=total_tax_voluntary,
                    total_tax_recovered_by_audit=total_tax_recovered,
                    total_penalties_collected=total_penalties_collected,
                    insolvent_firm_count=bankrupt_cum,
                    capex_upgrades_completed=capex_upgrades_count,
                )
                macro_sust_dict = evaluate_macro_sustainability(vitals, cfg.charter).model_dump(mode="json")

            authority_summary = cn_fed.summary() if cn_fed is not None else None
            return MacroLabReport(
                scenario_name=cfg.scenario_name,
                config=cfg,
                periods=metrics_list,
                all_sfc_invariants_exact_zero=all_sfc_ok,
                max_conservation_error=max_cons_err,
                avg_real_gdp=_q2(sum((m.real_gdp for m in metrics_list), Decimal("0.00")) / n_p),
                final_real_gdp=last.real_gdp,
                avg_cpi=_q2(sum((m.cpi for m in metrics_list), Decimal("0.00")) / n_p),
                final_cpi=last.cpi,
                cumulative_cpi_inflation=cum_inf,
                avg_ppi=_q2(sum((m.ppi for m in metrics_list), Decimal("0.00")) / n_p),
                avg_unemployment_rate=_q4(sum((m.unemployment_rate for m in metrics_list), Decimal("0.00")) / n_p),
                avg_labor_participation=_q4(sum((m.labor_participation_rate for m in metrics_list), Decimal("0.00")) / n_p),
                total_cumulative_capex=_q2(sum((m.total_capex for m in metrics_list), Decimal("0.00"))),
                final_m2=last.m2_money_supply,
                avg_money_velocity=_q4(sum((m.money_velocity for m in metrics_list), Decimal("0.00")) / n_p),
                final_equity_index=last.equity_price_index,
                equity_to_cpi_ratio=_q4(eq_gain / max(Decimal("0.01"), cpi_gain)),
                final_gini=last.gini_net_worth,
                final_bottom20_survival_rate=last.bottom20_survival_rate,
                total_bankruptcies=last.bankrupt_firms_cumulative,
                total_credit_rejections=total_credit_rej,
                final_sovereign_debt=last.sovereign_debt,
                final_tfp=last.tfp_multiplier,
                osdk_mirror_verified=bool(cfg.verify_with_osdk_runtime and osdk_drift == Decimal("0.00")),
                osdk_mirror_max_drift=osdk_drift,
                charter_id=(cfg.charter.charter_id if cfg.charter is not None else None),
                adico_events=[ev.model_dump(mode="json") for ev in adico_events_log],
                authority_audit_summary=authority_summary,
                macro_sustainability=macro_sust_dict,
            )
        finally:
            if cn_fed is not None:
                cn_fed.close()
            w.close()


__all__ = [
    "MonetaryRegime",
    "WelfareRegime",
    "OwnershipMode",
    "MacroLabConfig",
    "MacroPeriodMetrics",
    "MacroLabReport",
    "VirtualSocietyV3",
]
