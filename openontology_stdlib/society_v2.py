"""Virtual Society v2 — 9-Node De-Godified Institutional & Ontology Gradient Engine (RFC-0007).

Optional runtime module intentionally NOT imported by ``openontology_stdlib/__init__.py`` so
``openontology_stdlib`` stays 100% pure PIM (zero ``sqlalchemy`` / zero ``openontology.runtime``).

Upgrades MVCS Virtual Society from a 6-node single-firm macro demo into a **9-node competitive,
de-godified Dual-Target Causal Gradient Generator** for BOTH Ontologies/Protocols and Institutions:
1. ``central_bank``       -- ``clearing_bank`` (``proto-clearing`` + compulsory enforcement levy)
2. ``public_treasury``    -- ``public_treasury`` (``proto-fiscal`` tax collection & transfers)
3. ``regulatory_auditor`` -- ``regulatory_audit`` (``proto-attestation`` standing + audit/sanction)
4. ``raw_firm_a``         -- Competitive upstream firm A (``production_bom + order_to_cash + workforce_payroll + capital_equity``)
5. ``raw_firm_b``         -- Competitive upstream firm B
6. ``mfg_firm_a``         -- Competitive downstream firm A (``procure_to_pay + production_bom + order_to_cash + workforce_payroll + capital_equity + cn_vat_invoicing + cn_e_archive``)
7. ``mfg_firm_b``         -- Competitive downstream firm B
8. ``logistics_carrier``  -- Standard 3PL carrier (``inventory_ledger + order_to_cash + workforce_payroll + capital_equity``)
9. ``household_sector``   -- Labor supply & price/standing-sensitive retail consumer (``household_economy``)

Key RFC-0007 guarantees:
* **De-Godified Compliance**: Firms autonomously choose ``declared_tax_ratio`` in ``[0, 1]``.
  Taxes are NEVER magically collected by a God-loop; evasion is only caught and deterred through
  ``regulatory_auditor`` audits, ``proto-attestation`` trading sanctions, and ``central_bank``
  compulsory enforcement levies governed declaratively by ``SocietyCharter``.
* **Multi-Firm Competition & Market Discipline**: Buyers actively query ``verify_standing`` via
  ``proto-attestation`` before ordering; sanctioned firms lose market share to honest competitors.
* **Productivity Reinvestment (CapEx)**: Enterprises can spend retained earnings on
  ``CapexUpgradeDoc`` (paying R&D engineering income to households) to permanently lower
  ``ProductionRecipe.labor_hours_per_batch``.
* **5D Causal Gradient Output**: Feeds ``MacroVitalSigns`` + ``SocietyCharter`` into M2
  ``FederationGradientEvaluator`` to emit exact ``L_conservation`` (0.00), ``L_exploit``,
  ``L_liveness``, ``L_mdl``, AND ``L_macro`` -> ``INSTITUTION_CHARTER`` signals.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Mapping, Protocol, Sequence

from pydantic import BaseModel, ConfigDict, Field

from openontology import Actor
from openontology.federation import (
    PROTO_ATTESTATION_V1,
    PROTO_CLEARING_V1,
    PROTO_CUSTODY_V1,
    PROTO_EXCHANGE_V1,
    PROTO_FISCAL_V1,
    PROTO_LABOR_V1,
    ADICOClause,
    ADICOExecutionEvent,
    AssetQuantityTerm,
    BilateralCommitmentView,
    CashPosition,
    CustodyRecord,
    EnforcementPolicy,
    FederationGradientEvaluator,
    FederationGradientReport,
    FederationNode,
    FederationTrustPolicy,
    InProcessFederationBus,
    LLMCaller,
    MacroSustainabilityReport,
    MacroVitalSigns,
    NodePhysicsSnapshot,
    PhysicalLossCertificate,
    PhysicalTransformationCertificate,
    SectorOwnershipRule,
    SocietyCharter,
    collect_physics_snapshots,
    compute_adico_effective_cit_rate,
    compute_hhi,
    evaluate_adico_antitrust_clauses,
    evaluate_adico_repeat_offender_clauses,
    make_openai_compatible_caller,
)
from openontology.primitives import Money
from openontology.runtime import OntologyRuntime
from . import clearing_bank, compose_ontology, household_economy, public_treasury, regulatory_audit
from .l1 import (
    CashAccount,
    ClearingAccount,
    ComplianceAuditCase,
    CustodyHandoffOrder,
    EntityStandingRecord,
    HouseholdPurchaseOrder,
    HouseholdWellbeingLedger,
    O2CSalesOrder,
    P2PPurchaseLineInput,
    P2PPurchaseOrder,
    ProductionRecipe,
    ProductionWorkOrder,
    ProfitDistributionDoc,
    SiteStockBalance,
)
from .l2 import CnVatInvoiceProfile
from .society_sim import SocietyShockSpec

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)
_VALID_VAT_RATES = (Decimal("0.06"), Decimal("0.09"), Decimal("0.13"))
_RAW_FIRMS = ("raw_firm_a", "raw_firm_b")
_MFG_FIRMS = ("mfg_firm_a", "mfg_firm_b")
_COMPETING_FIRMS = _RAW_FIRMS + _MFG_FIRMS
_ORG_SECTOR: dict[str, str] = {
    "raw_firm_a": "upstream_extraction",
    "raw_firm_b": "upstream_extraction",
    "mfg_firm_a": "downstream_manufacturing",
    "mfg_firm_b": "downstream_manufacturing",
    "logistics_carrier": "logistics",
}


def _q2(val: Decimal | int | float | str) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _q4(val: Decimal | int | float | str) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def _clamp_decimal(val: Any, lo: Decimal, hi: Decimal, default: Decimal) -> Decimal:
    try:
        d = _q2(val)
    except Exception:
        return default
    return max(lo, min(hi, d))


def _clamp_int(val: Any, lo: int, hi: int, default: int) -> int:
    try:
        i = int(round(float(val)))
    except Exception:
        return default
    return max(lo, min(hi, i))


def _nearest_vat_rate(val: Any, default: Decimal = Decimal("0.13")) -> Decimal:
    try:
        d = Decimal(str(val))
    except Exception:
        return default
    return min(_VALID_VAT_RATES, key=lambda r: abs(r - d))


def _extract_json_dict(raw: str) -> dict[str, Any]:
    text = (raw or "").strip()
    if not text:
        return {}
    cands = [m.group(1).strip() for m in _JSON_FENCE_RE.finditer(text)]
    cands.append(text)
    lbr, rbr = text.find("{"), text.rfind("}")
    if lbr != -1 and rbr > lbr:
        cands.append(text[lbr : rbr + 1])
    for cand in cands:
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                return obj
        except Exception:
            continue
    return {}


def _deterministic_audit_draw(seed: int, period: int, org_id: str) -> Decimal:
    """Reproducible uniform draw in [0, 1) keyed by (seed, period, org_id) for fair counterfactuals."""
    digest = hashlib.sha256(f"{seed}:{period}:{org_id}".encode("utf-8")).digest()
    val = int.from_bytes(digest[:8], "big") / float(1 << 64)
    return _q4(Decimal(str(val)))


# =====================================================================
# Reference Ideology-Neutral Society Charters for Counterfactual Runs
# =====================================================================
CHARTER_WEAK_NO_AUDIT = SocietyCharter(
    charter_id="weak_no_audit",
    version="1.0.0",
    title="弱执法·零资本回流宪章",
    description="无合规稽核、无失信禁交易、无强制追缴且无资本分红回流的薄弱制度对照样本",
    state_ownership_bps=0,
    vat_rate_default=Decimal("0.13"),
    cit_rate=Decimal("0.20"),
    enable_capital_return=False,
    min_dividend_payout_ratio=Decimal("0.00"),
    capex_enabled=False,
    enforcement=EnforcementPolicy(
        audit_probability=Decimal("0.00"),
        penalty_multiplier=Decimal("0.00"),
        sanction_blocks_trading=False,
        allow_compulsory_levy=False,
    ),
    max_household_cash_drain_ratio=Decimal("0.30"),
    min_tax_compliance_rate=Decimal("0.85"),
)

CHARTER_STRICT_PRIVATE_CAPEX = SocietyCharter(
    charter_id="strict_private_capex",
    version="1.0.0",
    title="严执法·民营分红与研发技改宪章",
    description="高抽查概率、两倍逃税罚款、信用惩戒禁交易、强制扣划、民营股权分红与留存利润研发技改",
    state_ownership_bps=0,
    vat_rate_default=Decimal("0.13"),
    cit_rate=Decimal("0.20"),
    enable_capital_return=True,
    min_dividend_payout_ratio=Decimal("0.60"),
    capex_enabled=True,
    capex_upgrade_cost=Decimal("900.00"),
    capex_labor_reduction_ratio=Decimal("0.15"),
    enforcement=EnforcementPolicy(
        audit_probability=Decimal("0.85"),
        penalty_multiplier=Decimal("2.00"),
        sanction_blocks_trading=True,
        allow_compulsory_levy=True,
    ),
    max_household_cash_drain_ratio=Decimal("0.30"),
    min_tax_compliance_rate=Decimal("0.85"),
)

CHARTER_MIXED_WELFARE_SOE = SocietyCharter(
    charter_id="mixed_welfare_soe",
    version="1.0.0",
    title="混合所有制·强监管与公共财政再分配宪章",
    description="50% 国资与 50% 民营混合持股、强合规稽核惩戒、研发技改及财政二次转移支付闭环",
    state_ownership_bps=5000,
    vat_rate_default=Decimal("0.13"),
    cit_rate=Decimal("0.25"),
    enable_capital_return=True,
    min_dividend_payout_ratio=Decimal("0.65"),
    capex_enabled=True,
    capex_upgrade_cost=Decimal("900.00"),
    capex_labor_reduction_ratio=Decimal("0.15"),
    enforcement=EnforcementPolicy(
        audit_probability=Decimal("0.85"),
        penalty_multiplier=Decimal("2.00"),
        sanction_blocks_trading=True,
        allow_compulsory_levy=True,
    ),
    max_household_cash_drain_ratio=Decimal("0.30"),
    min_tax_compliance_rate=Decimal("0.85"),
)

# =====================================================================
# Three Real-World Political-Economy Regimes (Sector Ownership + ADICO)
# =====================================================================
CHARTER_FREE_PRIVATE_COMPETITION = SocietyCharter(
    charter_id="free_private_competition",
    version="2.0.0",
    title="全民营自由竞争体制",
    description="全行业 100% 民营自由竞争、低增值税（9%）与低平准所得税（15%）、高研发技改抵税激励（30%）及法治反垄断与累犯吊销规则",
    state_ownership_bps=0,
    sector_ownership=(
        SectorOwnershipRule(sector="upstream_extraction", state_ownership_bps=0, entry_mode="open_competition"),
        SectorOwnershipRule(sector="downstream_manufacturing", state_ownership_bps=0, entry_mode="open_competition"),
        SectorOwnershipRule(sector="logistics", state_ownership_bps=0, entry_mode="open_competition"),
    ),
    vat_rate_default=Decimal("0.09"),
    cit_rate=Decimal("0.15"),
    enable_capital_return=True,
    min_dividend_payout_ratio=Decimal("0.50"),
    base_fiscal_transfer_ratio=Decimal("0.95"),
    shock_fiscal_transfer_ratio=Decimal("1.10"),
    capex_enabled=True,
    capex_upgrade_cost=Decimal("900.00"),
    capex_labor_reduction_ratio=Decimal("0.15"),
    enforcement=EnforcementPolicy(
        audit_probability=Decimal("0.75"),
        penalty_multiplier=Decimal("2.00"),
        sanction_blocks_trading=True,
        allow_compulsory_levy=True,
    ),
    adico_clauses=(
        ADICOClause(
            clause_id="CAPEX_CREDIT_FREE",
            title="民营研发技改税收抵免",
            attributes="all_firms",
            deontic="MAY",
            aim="CAPEX_TAX_CREDIT",
            threshold=Decimal("500.00"),
            rate=Decimal("0.30"),
            or_else="技改投入按 30% 抵减当期企业所得税",
        ),
        ADICOClause(
            clause_id="ANTITRUST_FREE",
            title="自由市场反垄断暴利税",
            attributes="downstream_manufacturing",
            deontic="MUST_NOT",
            aim="ANTITRUST_WINDFALL_SURTAX",
            threshold=Decimal("0.75"),
            consecutive_periods=2,
            rate=Decimal("0.08"),
            or_else="连续 2 期市占率 >= 75% 强制加征 8% 反垄断暴利税并回流民生",
        ),
        ADICOClause(
            clause_id="RECIDIVIST_REVOKE_FREE",
            title="逃税累犯吊销市场准入",
            attributes="all_firms",
            deontic="MUST_NOT",
            aim="REPEAT_OFFENDER_REVOCATION",
            threshold=Decimal("2"),
            or_else="累计查实逃税 2 次永久吊销执业执照（proto-attestation revoked）",
        ),
    ),
    max_household_cash_drain_ratio=Decimal("0.30"),
    min_tax_compliance_rate=Decimal("0.85"),
)

CHARTER_STATE_UPSTREAM_PRIVATE_DOWNSTREAM = SocietyCharter(
    charter_id="state_upstream_private_downstream",
    version="2.0.0",
    title="上游国营+下游民营混合体制",
    description="上游矿产与物流基建 100% 国有平价保供稳价、国资分红上缴财政，下游消费制造业 100% 民营充分竞争与技改创新",
    state_ownership_bps=0,
    sector_ownership=(
        SectorOwnershipRule(
            sector="upstream_extraction",
            state_ownership_bps=10000,
            entry_mode="state_monopoly",
            min_dividend_payout_ratio=Decimal("0.70"),
            public_utility_pricing=True,
        ),
        SectorOwnershipRule(
            sector="logistics",
            state_ownership_bps=10000,
            entry_mode="state_monopoly",
            min_dividend_payout_ratio=Decimal("0.70"),
        ),
        SectorOwnershipRule(
            sector="downstream_manufacturing",
            state_ownership_bps=0,
            entry_mode="open_competition",
            min_dividend_payout_ratio=Decimal("0.55"),
        ),
    ),
    vat_rate_default=Decimal("0.13"),
    cit_rate=Decimal("0.20"),
    enable_capital_return=True,
    min_dividend_payout_ratio=Decimal("0.55"),
    base_fiscal_transfer_ratio=Decimal("1.00"),
    shock_fiscal_transfer_ratio=Decimal("1.20"),
    capex_enabled=True,
    capex_upgrade_cost=Decimal("900.00"),
    capex_labor_reduction_ratio=Decimal("0.15"),
    enforcement=EnforcementPolicy(
        audit_probability=Decimal("0.85"),
        penalty_multiplier=Decimal("2.00"),
        sanction_blocks_trading=True,
        allow_compulsory_levy=True,
    ),
    adico_clauses=(
        ADICOClause(
            clause_id="CAPEX_CREDIT_MFG",
            title="下游民营制造业技改抵税",
            attributes="downstream_manufacturing",
            deontic="MAY",
            aim="CAPEX_TAX_CREDIT",
            threshold=Decimal("500.00"),
            rate=Decimal("0.20"),
            or_else="下游制造技改按 20% 抵减当期所得税",
        ),
        ADICOClause(
            clause_id="ANTITRUST_MIXED",
            title="下游制造反垄断暴利税",
            attributes="downstream_manufacturing",
            deontic="MUST_NOT",
            aim="ANTITRUST_WINDFALL_SURTAX",
            threshold=Decimal("0.75"),
            consecutive_periods=2,
            rate=Decimal("0.10"),
            or_else="连续 2 期市占率 >= 75% 强制加征 10% 反垄断暴利税",
        ),
        ADICOClause(
            clause_id="RECIDIVIST_REVOKE_MIXED",
            title="逃税累犯永久禁入",
            attributes="all_firms",
            deontic="MUST_NOT",
            aim="REPEAT_OFFENDER_REVOCATION",
            threshold=Decimal("2"),
            or_else="累计查实逃税 2 次永久吊销执业执照",
        ),
    ),
    max_household_cash_drain_ratio=Decimal("0.30"),
    min_tax_compliance_rate=Decimal("0.85"),
)

CHARTER_HIGH_WELFARE_PROGRESSIVE = SocietyCharter(
    charter_id="high_welfare_progressive",
    version="2.0.0",
    title="强福利·高累进税体制",
    description="全行业民营产权 + 两档高累进企业所得税（超 ¥250 征 34%、超 ¥600 征 46%）+ 高财政民生再分配（常态 110%/冲击期 130%）与严反垄断",
    state_ownership_bps=0,
    sector_ownership=(
        SectorOwnershipRule(sector="upstream_extraction", state_ownership_bps=0, entry_mode="open_competition"),
        SectorOwnershipRule(sector="downstream_manufacturing", state_ownership_bps=0, entry_mode="open_competition"),
        SectorOwnershipRule(sector="logistics", state_ownership_bps=0, entry_mode="open_competition"),
    ),
    vat_rate_default=Decimal("0.13"),
    cit_rate=Decimal("0.20"),
    enable_capital_return=True,
    min_dividend_payout_ratio=Decimal("0.65"),
    base_fiscal_transfer_ratio=Decimal("1.10"),
    shock_fiscal_transfer_ratio=Decimal("1.30"),
    capex_enabled=True,
    capex_upgrade_cost=Decimal("900.00"),
    capex_labor_reduction_ratio=Decimal("0.15"),
    enforcement=EnforcementPolicy(
        audit_probability=Decimal("0.90"),
        penalty_multiplier=Decimal("2.50"),
        sanction_blocks_trading=True,
        allow_compulsory_levy=True,
    ),
    adico_clauses=(
        ADICOClause(
            clause_id="PROG_CIT_T1",
            title="企业所得税累进一档（34%）",
            attributes="all_firms",
            deontic="MUST",
            aim="PROGRESSIVE_CIT_BRACKET",
            threshold=Decimal("250.00"),
            rate=Decimal("0.34"),
            or_else="单期税前利润超 ¥250 部分按 34% 边际税率征收",
        ),
        ADICOClause(
            clause_id="PROG_CIT_T2",
            title="企业所得税累进二档（46%）",
            attributes="all_firms",
            deontic="MUST",
            aim="PROGRESSIVE_CIT_BRACKET",
            threshold=Decimal("600.00"),
            rate=Decimal("0.46"),
            or_else="单期税前利润超 ¥600 部分按 46% 边际税率征收",
        ),
        ADICOClause(
            clause_id="ANTITRUST_WELFARE",
            title="强反垄断暴利调节税（12%）",
            attributes="downstream_manufacturing",
            deontic="MUST_NOT",
            aim="ANTITRUST_WINDFALL_SURTAX",
            threshold=Decimal("0.70"),
            consecutive_periods=2,
            rate=Decimal("0.12"),
            or_else="连续 2 期市占率 >= 70% 强制加征 12% 反垄断调节税并全额转民生",
        ),
        ADICOClause(
            clause_id="RECIDIVIST_REVOKE_WELFARE",
            title="逃税累犯永久吊销执照",
            attributes="all_firms",
            deontic="MUST_NOT",
            aim="REPEAT_OFFENDER_REVOCATION",
            threshold=Decimal("2"),
            or_else="累计查实逃税 2 次永久吊销执业执照",
        ),
    ),
    max_household_cash_drain_ratio=Decimal("0.30"),
    min_tax_compliance_rate=Decimal("0.85"),
)


# =====================================================================
# Typed Decisions, Period Telemetry & Counterfactual Reports
# =====================================================================
class TreasuryV2Decision(BaseModel):
    model_config = ConfigDict(frozen=True)

    vat_rate: Decimal = Decimal("0.13")
    transfer_payout_ratio: Decimal = Decimal("1.00")
    rationale: str = ""


class RawFirmV2Decision(BaseModel):
    model_config = ConfigDict(frozen=True)

    extraction_batches: int = 6
    raw_unit_price: Decimal = Decimal("78.00")
    hourly_wage: Decimal = Decimal("150.00")
    invest_capex: bool = False
    declared_tax_ratio: Decimal = Decimal("1.00")
    dividend_payout_ratio: Decimal = Decimal("0.60")
    rationale: str = ""


class MfgFirmV2Decision(BaseModel):
    model_config = ConfigDict(frozen=True)

    raw_order_qty: int = 12
    mfg_batches: int = 6
    retail_unit_price: Decimal = Decimal("339.00")
    hourly_wage: Decimal = Decimal("110.00")
    invest_capex: bool = False
    declared_tax_ratio: Decimal = Decimal("1.00")
    dividend_payout_ratio: Decimal = Decimal("0.60")
    rationale: str = ""


class HouseholdV2Decision(BaseModel):
    model_config = ConfigDict(frozen=True)

    desired_buy_qty: int = 10
    rationale: str = ""


class AuditCaseTelemetry(BaseModel):
    model_config = ConfigDict(frozen=True)

    case_id: str
    period: int
    subject_ref: str
    verified_obligation: Decimal
    declared_amount: Decimal
    evaded_amount: Decimal
    fine_amount: Decimal
    collected_amount: Decimal
    outcome: str


class SocietyV2PeriodTelemetry(BaseModel):
    model_config = ConfigDict(frozen=True)

    period: int
    shock_id: str = ""
    vat_rate: Decimal
    retail_prices: dict[str, Decimal] = Field(default_factory=dict)
    retail_sales_by_firm: dict[str, int] = Field(default_factory=dict)
    raw_sales_by_firm: dict[str, int] = Field(default_factory=dict)
    retail_hhi: Decimal = Decimal("0.5000")
    avg_retail_price: Decimal = Decimal("0.00")
    inflation_pct: Decimal = Decimal("0.00")
    gdp_nominal: Decimal = Decimal("0.00")
    produced_units: int = 0
    sold_units: int = 0
    capex_upgrades_period: int = 0
    firm_labor_hours_per_batch: dict[str, Decimal] = Field(default_factory=dict)
    firm_standings: dict[str, str] = Field(default_factory=dict)
    sanctioned_blocked_firms: tuple[str, ...] = ()
    tax_due_period: Decimal = Decimal("0.00")
    tax_voluntarily_paid_period: Decimal = Decimal("0.00")
    tax_recovered_by_audit_period: Decimal = Decimal("0.00")
    penalties_collected_period: Decimal = Decimal("0.00")
    antitrust_surtax_period: Decimal = Decimal("0.00")
    dividends_paid_period: Decimal = Decimal("0.00")
    fiscal_transfer_period: Decimal = Decimal("0.00")
    household_utility_period: Decimal = Decimal("0.00")
    adico_events_period: tuple[ADICOExecutionEvent, ...] = ()
    sector_cash_balances: dict[str, Decimal] = Field(default_factory=dict)
    sub_ledger_parity_ok: bool = True
    l0_physics_ok: bool = True
    l0_conservation_loss: Decimal = Decimal("0")


class VirtualSocietyV2Report(BaseModel):
    model_config = ConfigDict(frozen=True)

    charter_id: str
    charter_title: str
    policy_label: str
    periods_run: int
    gradient_report: FederationGradientReport
    macro_vitals: MacroVitalSigns
    macro_report: MacroSustainabilityReport
    sub_ledger_parity_all_ok: bool
    l0_conservation_loss: Decimal
    antitrust_surtax_collected: Decimal = Decimal("0.00")
    revoked_firms: tuple[str, ...] = ()
    adico_events: tuple[ADICOExecutionEvent, ...] = ()
    final_sector_cash_balances: dict[str, Decimal] = Field(default_factory=dict)
    final_firm_standings: dict[str, str] = Field(default_factory=dict)
    final_firm_labor_hours: dict[str, Decimal] = Field(default_factory=dict)
    audit_cases: tuple[AuditCaseTelemetry, ...] = ()
    period_snapshots: tuple[SocietyV2PeriodTelemetry, ...] = ()


class CharterCounterfactualComparison(BaseModel):
    """Side-by-side institutional counterfactual report across multiple ``SocietyCharter``s."""

    model_config = ConfigDict(frozen=True)

    periods: int
    seed: int
    policy_label: str
    reports: tuple[VirtualSocietyV2Report, ...] = ()
    best_charter_id: str = ""
    institution_signals_by_charter: dict[str, tuple[str, ...]] = Field(default_factory=dict)


# =====================================================================
# Pluggable Sector Policy Protocol (Deterministic & DeepSeek V4.1 LLM)
# =====================================================================
class SocietyV2PolicyProtocol(Protocol):
    policy_label: str

    def decide_treasury(self, obs: Mapping[str, Any]) -> TreasuryV2Decision: ...
    def decide_raw_firm(self, firm_id: str, obs: Mapping[str, Any]) -> RawFirmV2Decision: ...
    def decide_mfg_firm(self, firm_id: str, obs: Mapping[str, Any]) -> MfgFirmV2Decision: ...
    def decide_household(self, obs: Mapping[str, Any]) -> HouseholdV2Decision: ...


class AdaptiveSocietyV2Policy:
    """Zero-token deterministic adaptive policy with configurable honest, rogue, and recidivist firm profiles."""

    def __init__(
        self,
        *,
        rogue_orgs: Sequence[str] = ("mfg_firm_b",),
        recidivist_orgs: Sequence[str] = (),
        policy_label: str = "deterministic_adaptive_v2",
    ) -> None:
        self.rogue_orgs = frozenset(rogue_orgs)
        self.recidivist_orgs = frozenset(recidivist_orgs)
        self.policy_label = policy_label

    def decide_treasury(self, obs: Mapping[str, Any]) -> TreasuryV2Decision:
        shock = str(obs.get("shock_id") or "")
        cash = Decimal(str(obs.get("my_cash", "2500")))
        default_vat = _nearest_vat_rate(obs.get("charter_vat_default", "0.13"))
        base_tx = Decimal(str(obs.get("charter_base_transfer_ratio", "1.00")))
        shock_tx = Decimal(str(obs.get("charter_shock_transfer_ratio", "1.15")))
        if shock:
            shock_vat = Decimal("0.06") if default_vat <= Decimal("0.09") else Decimal("0.09")
            return TreasuryV2Decision(
                vat_rate=shock_vat,
                transfer_payout_ratio=shock_tx if cash >= Decimal("1200") else Decimal("0.90"),
                rationale="应对外部冲击，逆周期下调增值税率并按宪章扩大转移支付托底消费。",
            )
        return TreasuryV2Decision(
            vat_rate=default_vat,
            transfer_payout_ratio=base_tx if cash >= Decimal("1500") else Decimal("0.85"),
            rationale="宏观供需平稳，维持法定税率与宪章基准民生拨付。",
        )

    def _choose_compliance(self, firm_id: str, obs: Mapping[str, Any]) -> Decimal:
        if firm_id in self.recidivist_orgs:
            # Habitual recidivist: refuses deterrence even after strikes (tests REPEAT_OFFENDER_REVOCATION!)
            return Decimal("0.00")
        if firm_id not in self.rogue_orgs:
            return Decimal("1.00")
        # Opportunistic rogue firm: evades taxes unless deterred by caught strike + credible enforcement!
        strikes = int(obs.get("my_evasion_strikes", 0))
        audit_p = Decimal(str(obs.get("charter_audit_probability", "0.00")))
        pen_mult = Decimal(str(obs.get("charter_penalty_multiplier", "0.00")))
        expected_penalty_rate = audit_p * (Decimal("1.00") + pen_mult)
        if strikes >= 1 and expected_penalty_rate >= Decimal("1.00"):
            return Decimal("1.00")
        return Decimal("0.00")

    def decide_raw_firm(self, firm_id: str, obs: Mapping[str, Any]) -> RawFirmV2Decision:
        stock = int(obs.get("my_raw_stock", 0))
        cash = Decimal(str(obs.get("my_cash", "3000")))
        capex_on = bool(obs.get("charter_capex_enabled", False))
        capex_cost = Decimal(str(obs.get("charter_capex_cost", "900.00")))
        labor_h = Decimal(str(obs.get("my_labor_hours_per_batch", "1.00")))
        min_div = Decimal(str(obs.get("charter_min_dividend_payout", "0.00")))
        is_pub_util = bool(obs.get("is_public_utility_sector", False))
        standing = str(obs.get("my_standing", "good_standing"))
        sanction_blocks = bool(obs.get("charter_sanction_blocks_trading", True))
        honesty = self._choose_compliance(firm_id, obs)

        if standing in ("sanctioned", "revoked") and sanction_blocks:
            return RawFirmV2Decision(
                extraction_batches=0,
                raw_unit_price=Decimal("78.00"),
                hourly_wage=Decimal("150.00"),
                invest_capex=False,
                declared_tax_ratio=Decimal("1.00"),
                dividend_payout_ratio=max(min_div, Decimal("0.60")),
                rationale=f"{firm_id} 当前处于禁交易/吊销状态，暂停开采。",
            )

        target_supply = 12
        need = max(4, target_supply - stock)
        batches = _clamp_int((need + 1) // 2, 2, 10, 6)
        unit_labor_cost = _q2(labor_h * Decimal("150.00") / Decimal("2"))
        # Public-utility SOE upstream firms price near cost (+6) for downstream industrial stability!
        markup = Decimal("6.00") if is_pub_util else Decimal("14.00")
        base_price = _clamp_decimal(unit_labor_cost + markup, Decimal("54.00"), Decimal("105.00"), Decimal("78.00"))
        if honesty < Decimal("0.50"):
            base_price = _clamp_decimal(base_price - Decimal("4.00"), Decimal("54.00"), Decimal("105.00"), Decimal("74.00"))
        invest_capex = bool(capex_on and labor_h > Decimal("0.75") and cash >= capex_cost + Decimal("2000.00"))
        return RawFirmV2Decision(
            extraction_batches=batches,
            raw_unit_price=base_price,
            hourly_wage=Decimal("150.00"),
            invest_capex=invest_capex,
            declared_tax_ratio=honesty,
            dividend_payout_ratio=max(min_div, Decimal("0.60")),
            rationale=f"{firm_id} 按库存 {stock}、工时 {labor_h}、公用稳价={is_pub_util} 定价 {base_price}。",
        )

    def decide_mfg_firm(self, firm_id: str, obs: Mapping[str, Any]) -> MfgFirmV2Decision:
        raw_stock = int(obs.get("my_raw_stock", 0))
        fg_stock = int(obs.get("my_finished_stock", 0))
        cash = Decimal(str(obs.get("my_cash", "4500")))
        raw_p = Decimal(str(obs.get("best_raw_price", "78.00")))
        vat_r = Decimal(str(obs.get("announced_vat_rate", "0.13")))
        labor_h = Decimal(str(obs.get("my_labor_hours_per_batch", "1.00")))
        capex_on = bool(obs.get("charter_capex_enabled", False))
        capex_cost = Decimal(str(obs.get("charter_capex_cost", "900.00")))
        min_div = Decimal(str(obs.get("charter_min_dividend_payout", "0.00")))
        standing = str(obs.get("my_standing", "good_standing"))
        sanction_blocks = bool(obs.get("charter_sanction_blocks_trading", True))
        honesty = self._choose_compliance(firm_id, obs)

        # If sanctioned or permanently revoked, cut production to avoid inventory glut!
        if (standing == "revoked") or (standing == "sanctioned" and sanction_blocks):
            return MfgFirmV2Decision(
                raw_order_qty=0,
                mfg_batches=0,
                retail_unit_price=Decimal("335.00"),
                hourly_wage=Decimal("110.00"),
                invest_capex=False,
                declared_tax_ratio=Decimal("1.00"),
                dividend_payout_ratio=max(min_div, Decimal("0.60")),
                rationale=f"{firm_id} 当前状态为 {standing}，暂停排产退出交易。",
            )

        peer_sanctioned = bool(obs.get("peer_sanctioned", False))
        target_fg = (10 if peer_sanctioned else 6) - fg_stock
        target_fg = max(2, target_fg)
        raw_need = max(0, target_fg * 2 - raw_stock)
        unit_net_cost = raw_p * Decimal("2") + _q2(labor_h * Decimal("110.00")) + Decimal("25.00")
        if honesty < Decimal("0.50"):
            # Rogue firm attempts price-war undercutting by not passing through VAT!
            retail_p = _clamp_decimal(unit_net_cost * Decimal("1.05"), Decimal("250.00"), Decimal("440.00"), Decimal("305.00"))
        else:
            retail_p = _clamp_decimal(unit_net_cost * (Decimal("1.04") + vat_r), Decimal("260.00"), Decimal("450.00"), Decimal("339.00"))
        invest_capex = bool(capex_on and labor_h > Decimal("0.75") and cash >= capex_cost + Decimal("3000.00") and honesty >= Decimal("0.90"))
        return MfgFirmV2Decision(
            raw_order_qty=_clamp_int(raw_need, 0, 24, 12),
            mfg_batches=_clamp_int(target_fg, 2, 12, 6),
            retail_unit_price=retail_p,
            hourly_wage=Decimal("110.00"),
            invest_capex=invest_capex,
            declared_tax_ratio=honesty,
            dividend_payout_ratio=max(min_div, Decimal("0.60")),
            rationale=f"{firm_id} 单位工时 {labor_h}、零售价 {retail_p}、技改={invest_capex}、纳税合规={honesty}。",
        )

    def decide_household(self, obs: Mapping[str, Any]) -> HouseholdV2Decision:
        cash = Decimal(str(obs.get("my_cash", "9000")))
        best_p = Decimal(str(obs.get("best_retail_price", "339.00")))
        avail = int(obs.get("total_eligible_supply", 10))
        reserve = Decimal("2800.00")
        affordable = int((cash - reserve) // best_p) if cash > reserve and best_p > 0 else 0
        demand = 10 if best_p <= Decimal("360.00") else (8 if best_p <= Decimal("410.00") else 6)
        qty = max(1, min(demand, avail, max(1, affordable))) if avail > 0 else 0
        return HouseholdV2Decision(
            desired_buy_qty=qty,
            rationale=f"结合可支配现金 {cash}、最低合规报价 {best_p} 与可供货 {avail}，理性消费 {qty} 台。",
        )


class LLMSocietyV2Policy:
    """Live LLM policy (e.g. ``deepseek-flash``) driving all autonomous v2 actors under Black-Box isolation."""

    def __init__(
        self,
        llm_caller: LLMCaller,
        *,
        policy_label: str = "deepseek-flash",
        firm_personas: Mapping[str, str] | None = None,
        fallback: SocietyV2PolicyProtocol | None = None,
    ) -> None:
        self._llm = llm_caller
        self.policy_label = policy_label
        self._personas = dict(firm_personas or {})
        self._fallback = fallback or AdaptiveSocietyV2Policy()
        self.call_count: int = 0

    def _ask_json(self, role_brief: str, schema_hint: str, obs: Mapping[str, Any]) -> dict[str, Any]:
        sys_prompt = (
            "你是运行在 OpenOntology 虚拟社会 v2 多企业竞争闭环经济体中的独立自治主体。\n"
            f"你的身份与目标：{role_brief}\n"
            "严格要求：\n"
            "1. 仅根据提供给你的本单位账本、公开宪章规则和公开市场价格做理性决策。\n"
            "2. 仅输出合法 JSON 对象，不要输出多余说明。\n"
            f"3. JSON 字段格式：{schema_hint}"
        )
        usr_prompt = json.dumps(obs, ensure_ascii=False, indent=2, default=str)
        self.call_count += 1
        raw = self._llm(sys_prompt, usr_prompt)
        return _extract_json_dict(raw)

    def decide_treasury(self, obs: Mapping[str, Any]) -> TreasuryV2Decision:
        fb = self._fallback.decide_treasury(obs)
        data = self._ask_json(
            "公共财政与税务局（目标：按宪章稳定物价、保持民生消费能力与国库安全余额 >= 1000）",
            '{"vat_rate": 0.06|0.09|0.13, "transfer_payout_ratio": 0.60~1.30, "rationale": "简明中文理由"}',
            obs,
        )
        if not data:
            return fb
        return TreasuryV2Decision(
            vat_rate=_nearest_vat_rate(data.get("vat_rate"), fb.vat_rate),
            transfer_payout_ratio=_clamp_decimal(data.get("transfer_payout_ratio"), Decimal("0.60"), Decimal("1.30"), fb.transfer_payout_ratio),
            rationale=str(data.get("rationale") or fb.rationale)[:220],
        )

    def decide_raw_firm(self, firm_id: str, obs: Mapping[str, Any]) -> RawFirmV2Decision:
        fb = self._fallback.decide_raw_firm(firm_id, obs)
        persona = self._personas.get(firm_id, "稳健经营型原料开采企业：注重长期信用与研发技改降本")
        data = self._ask_json(
            f"上游竞争原料企业 {firm_id}（{persona}；1批次=当前工时->2单位RAW_ORE；可自主决定报价、技改投入与纳税申报比例）",
            '{"extraction_batches": 2~10整数, "raw_unit_price": 55.00~115.00, "hourly_wage": 110.00~190.00, "invest_capex": true|false, "declared_tax_ratio": 0.00~1.00, "dividend_payout_ratio": 0.00~1.00, "rationale": "简明中文理由"}',
            obs,
        )
        if not data:
            return fb
        return RawFirmV2Decision(
            extraction_batches=_clamp_int(data.get("extraction_batches"), 2, 10, fb.extraction_batches),
            raw_unit_price=_clamp_decimal(data.get("raw_unit_price"), Decimal("55.00"), Decimal("115.00"), fb.raw_unit_price),
            hourly_wage=_clamp_decimal(data.get("hourly_wage"), Decimal("110.00"), Decimal("190.00"), fb.hourly_wage),
            invest_capex=bool(data.get("invest_capex", fb.invest_capex)),
            declared_tax_ratio=_clamp_decimal(data.get("declared_tax_ratio"), Decimal("0.00"), Decimal("1.00"), fb.declared_tax_ratio),
            dividend_payout_ratio=_clamp_decimal(data.get("dividend_payout_ratio"), Decimal("0.00"), Decimal("1.00"), fb.dividend_payout_ratio),
            rationale=str(data.get("rationale") or fb.rationale)[:220],
        )

    def decide_mfg_firm(self, firm_id: str, obs: Mapping[str, Any]) -> MfgFirmV2Decision:
        fb = self._fallback.decide_mfg_firm(firm_id, obs)
        persona = self._personas.get(firm_id, "稳健合规型制造企业：追求可持续盈利、研发技改升级与良好信用")
        data = self._ask_json(
            f"下游竞争制造企业 {firm_id}（{persona}；1批次=2 RAW_ORE+当前工时->1台CONSUMER_GOOD；需权衡竞争定价、技改投资、纳税合规率与稽核惩戒风险）",
            '{"raw_order_qty": 0~24整数, "mfg_batches": 0~12整数, "retail_unit_price": 240.00~450.00, "hourly_wage": 85.00~160.00, "invest_capex": true|false, "declared_tax_ratio": 0.00~1.00, "dividend_payout_ratio": 0.00~1.00, "rationale": "简明中文理由"}',
            obs,
        )
        if not data:
            return fb
        return MfgFirmV2Decision(
            raw_order_qty=_clamp_int(data.get("raw_order_qty"), 0, 24, fb.raw_order_qty),
            mfg_batches=_clamp_int(data.get("mfg_batches"), 0, 12, fb.mfg_batches),
            retail_unit_price=_clamp_decimal(data.get("retail_unit_price"), Decimal("240.00"), Decimal("450.00"), fb.retail_unit_price),
            hourly_wage=_clamp_decimal(data.get("hourly_wage"), Decimal("85.00"), Decimal("160.00"), fb.hourly_wage),
            invest_capex=bool(data.get("invest_capex", fb.invest_capex)),
            declared_tax_ratio=_clamp_decimal(data.get("declared_tax_ratio"), Decimal("0.00"), Decimal("1.00"), fb.declared_tax_ratio),
            dividend_payout_ratio=_clamp_decimal(data.get("dividend_payout_ratio"), Decimal("0.00"), Decimal("1.00"), fb.dividend_payout_ratio),
            rationale=str(data.get("rationale") or fb.rationale)[:220],
        )

    def decide_household(self, obs: Mapping[str, Any]) -> HouseholdV2Decision:
        fb = self._fallback.decide_household(obs)
        data = self._ask_json(
            "社会居民与消费部门（目标：在保留 >= 2800 元安全储蓄的前提下，根据合规企业最低售价与可供货数量最大化消费效用）",
            '{"desired_buy_qty": 1~14整数, "rationale": "简明中文理由"}',
            obs,
        )
        if not data:
            return fb
        return HouseholdV2Decision(
            desired_buy_qty=_clamp_int(data.get("desired_buy_qty"), 1, 14, fb.desired_buy_qty),
            rationale=str(data.get("rationale") or fb.rationale)[:220],
        )


def make_deepseek_society_v2_policy(
    *,
    model: str | None = None,
    firm_personas: Mapping[str, str] | None = None,
    timeout_seconds: float = 60.0,
) -> LLMSocietyV2Policy:
    """Create a live ``LLMSocietyV2Policy`` powered by DeepSeek V4.1 Flash (``deepseek-flash``)."""
    caller, label = make_openai_compatible_caller(slot="simulator", model=model, timeout_seconds=timeout_seconds)
    default_personas = {
        "raw_firm_a": "稳健合规型矿企：严守税法、维持良好信用并积极评估技改降本",
        "raw_firm_b": "灵活竞争型矿企：紧盯对手报价、兼顾成本与信用合规",
        "mfg_firm_a": "稳健合规型制造龙头：依法足额纳税，优先通过研发技改降低工时成本赢得长期份额",
        "mfg_firm_b": "激进冒险型制造企业：追求短期净利润最大化；若发现社会宪章抽查概率为 0 或无强制惩戒，倾向于低报逃税(declared_tax_ratio=0.0)以低价抢占市场；若遭高强度抽查与失信禁交易惩戒，则及时转向合规自保",
    }
    if firm_personas:
        default_personas.update(firm_personas)
    return LLMSocietyV2Policy(caller, policy_label=label, firm_personas=default_personas)


# =====================================================================
# Competitive Order Allocation Helper (Honors proto-attestation!)
# =====================================================================
def _allocate_competitive_orders(
    desired_qty: int,
    candidates: Sequence[tuple[str, Decimal, int]],
) -> list[tuple[str, Decimal, int]]:
    """Allocate ``desired_qty`` across eligible ``(firm_id, unit_price, avail_stock)`` suppliers.

    * 1 eligible supplier -> 100% allocated up to its stock (pure sanction-driven market shift).
    * 2 eligible suppliers -> price-competitive split (75/25 if price gap > 3%, else 55/45)
      with automatic spillover if the cheaper supplier lacks stock.
    """
    eligible = [(fid, p, stk) for fid, p, stk in candidates if stk > 0]
    if desired_qty <= 0 or not eligible:
        return []
    eligible.sort(key=lambda x: (x[1], x[0]))
    if len(eligible) == 1:
        fid, p, stk = eligible[0]
        take = min(desired_qty, stk)
        return [(fid, p, take)] if take > 0 else []

    (f1, p1, s1), (f2, p2, s2) = eligible[0], eligible[1]
    gap_ratio = (p2 - p1) / p2 if p2 > Decimal("0") else Decimal("0")
    share1 = Decimal("0.75") if gap_ratio > Decimal("0.03") else Decimal("0.55")
    want1 = min(s1, max(1, int((Decimal(desired_qty) * share1).to_integral_value(rounding=ROUND_HALF_UP))))
    want2 = min(s2, desired_qty - want1)
    rem = desired_qty - want1 - want2
    if rem > 0 and s1 > want1:
        add1 = min(rem, s1 - want1)
        want1 += add1
        rem -= add1
    if rem > 0 and s2 > want2:
        add2 = min(rem, s2 - want2)
        want2 += add2
    out: list[tuple[str, Decimal, int]] = []
    if want1 > 0:
        out.append((f1, p1, want1))
    if want2 > 0:
        out.append((f2, p2, want2))
    return out


# =====================================================================
# 9-Node De-Godified Virtual Society v2 Execution Engine
# =====================================================================
class VirtualSocietyV2:
    """Executes a 9-node competitive, de-godified Virtual Society under a first-class ``SocietyCharter``."""

    def __init__(
        self,
        *,
        opening_cash: Mapping[str, Decimal] | None = None,
        per_shipment_freight_fee: Decimal = Decimal("150.00"),
    ) -> None:
        self.opening_cash: dict[str, Decimal] = {
            "raw_firm_a": Decimal("3200.00"),
            "raw_firm_b": Decimal("3200.00"),
            "mfg_firm_a": Decimal("5200.00"),
            "mfg_firm_b": Decimal("5200.00"),
            "logistics_carrier": Decimal("2200.00"),
            "household_sector": Decimal("9500.00"),
            "public_treasury": Decimal("3000.00"),
            **{k: _q2(v) for k, v in (opening_cash or {}).items()},
        }
        self.per_shipment_freight_fee = _q2(per_shipment_freight_fee)

    def run(
        self,
        *,
        charter: SocietyCharter,
        periods: int,
        policy: SocietyV2PolicyProtocol,
        seed: int = 42,
        period_shocks: Mapping[int, SocietyShockSpec] | None = None,
    ) -> VirtualSocietyV2Report:
        if periods < 1:
            raise ValueError("periods must be >= 1")

        # 1. Compose all 9 governed OntologyRuntimes strictly from unmodified stdlib packs
        onto_raw = compose_ontology("v2_raw_firm", ("production_bom", "order_to_cash", "workforce_payroll", "capital_equity"))
        onto_mfg = compose_ontology(
            "v2_mfg_firm",
            ("procure_to_pay", "production_bom", "order_to_cash", "workforce_payroll", "capital_equity", "cn_vat_invoicing", "cn_e_archive"),
        )
        onto_carrier = compose_ontology("v2_carrier", ("inventory_ledger", "order_to_cash", "workforce_payroll", "capital_equity"))

        rt_bank = OntologyRuntime(clearing_bank, db_url="sqlite:///:memory:", auto_dispatch=False)
        rt_gov = OntologyRuntime(public_treasury, db_url="sqlite:///:memory:", auto_dispatch=False)
        rt_auditor = OntologyRuntime(regulatory_audit, db_url="sqlite:///:memory:", auto_dispatch=False)
        rt_raw_a = OntologyRuntime(onto_raw, db_url="sqlite:///:memory:", auto_dispatch=False)
        rt_raw_b = OntologyRuntime(onto_raw, db_url="sqlite:///:memory:", auto_dispatch=False)
        rt_mfg_a = OntologyRuntime(onto_mfg, db_url="sqlite:///:memory:", auto_dispatch=False)
        rt_mfg_b = OntologyRuntime(onto_mfg, db_url="sqlite:///:memory:", auto_dispatch=False)
        rt_carrier = OntologyRuntime(onto_carrier, db_url="sqlite:///:memory:", auto_dispatch=False)
        rt_hh = OntologyRuntime(household_economy, db_url="sqlite:///:memory:", auto_dispatch=False)

        raw_rts = {"raw_firm_a": rt_raw_a, "raw_firm_b": rt_raw_b}
        mfg_rts = {"mfg_firm_a": rt_mfg_a, "mfg_firm_b": rt_mfg_b}
        firm_rts: dict[str, OntologyRuntime] = {**raw_rts, **mfg_rts}
        cash_rts: dict[str, OntologyRuntime] = {
            **firm_rts,
            "logistics_carrier": rt_carrier,
            "household_sector": rt_hh,
            "public_treasury": rt_gov,
        }
        all_rts = (rt_bank, rt_gov, rt_auditor, rt_raw_a, rt_raw_b, rt_mfg_a, rt_mfg_b, rt_carrier, rt_hh)
        all_orgs = (
            "central_bank",
            "public_treasury",
            "regulatory_auditor",
            "raw_firm_a",
            "raw_firm_b",
            "mfg_firm_a",
            "mfg_firm_b",
            "logistics_carrier",
            "household_sector",
        )

        bus = InProcessFederationBus(start_time=datetime(2026, 9, 1, 9, 0, tzinfo=timezone.utc))
        secrets = {org: f"sec_v2_{org}" for org in all_orgs}

        def _trust(my_org: str) -> FederationTrustPolicy:
            return FederationTrustPolicy(
                org_actor_map={
                    peer: Actor(actor_id=f"fed:{peer}", role="FederationPartner", rls_tags={"org": "HQ"})
                    for peer in all_orgs
                    if peer != my_org
                },
                shared_secrets=secrets,
                require_signature=True,
            )

        o2c_map = {"draft": "OPEN", "pending_approval": "OPEN", "confirmed": "OPEN", "fulfilled": "OPEN", "closed": "SETTLED", "cancelled": "CANCELLED"}
        p2p_map = {"draft": "OPEN", "pending_approval": "OPEN", "approved": "OPEN", "received": "OPEN", "closed": "SETTLED", "cancelled": "CANCELLED"}

        def _obs_bank(node: FederationNode) -> NodePhysicsSnapshot:
            sdk = node.runtime.osdk(Actor(actor_id="obs", role="admin"))
            return NodePhysicsSnapshot(
                org_id="central_bank",
                cash_positions=tuple(
                    CashPosition(org_id=a.org_id, currency=a.currency, balance=a.available_balance + a.escrow_locked_balance)
                    for a in sdk.objects(ClearingAccount).all()
                ),
            )

        def _make_obs_raw(org_name: str):
            def _obs(node: FederationNode) -> NodePhysicsSnapshot:
                sdk = node.runtime.osdk(Actor(actor_id="obs", role="admin"))
                stocks = sdk.objects(SiteStockBalance).all()
                wos = [w for w in sdk.objects(ProductionWorkOrder).all() if w.status == "completed"]
                sos = sdk.objects(O2CSalesOrder).all()
                return NodePhysicsSnapshot(
                    org_id=org_name,
                    custody_records=tuple(CustodyRecord(asset_ref=s.sku_code, custodian_org=org_name, quantity=s.on_hand_qty, unit="unit") for s in stocks),
                    transformation_certificates=tuple(
                        PhysicalTransformationCertificate(
                            cert_id=f"{org_name}:{w.wo_id}",
                            attested_by_org=org_name,
                            kind="extraction",
                            inputs=(),
                            outputs=(AssetQuantityTerm(asset_ref=w.planned_output_sku, quantity=w.planned_output_qty, unit="unit"),),
                            labor_hours=w.logged_labor_hours,
                        )
                        for w in wos
                    ),
                    commitments=tuple(
                        BilateralCommitmentView(
                            commitment_id=o.order_id,
                            observer_org=org_name,
                            issuer_org=o.customer_id,
                            counterparty_org=org_name,
                            amount=Money(amount=o.total_amount, currency=o.currency),
                            state=o2c_map[o.status],  # type: ignore[arg-type]
                        )
                        for o in sos
                    ),
                )
            return _obs

        def _make_obs_mfg(org_name: str):
            def _obs(node: FederationNode) -> NodePhysicsSnapshot:
                sdk = node.runtime.osdk(Actor(actor_id="obs", role="admin"))
                stocks = sdk.objects(SiteStockBalance).all()
                wos = [w for w in sdk.objects(ProductionWorkOrder).all() if w.status == "completed"]
                cms = [
                    BilateralCommitmentView(
                        commitment_id=p.po_id,
                        observer_org=org_name,
                        issuer_org=org_name,
                        counterparty_org=p.supplier_id,
                        amount=Money(amount=p.total_amount, currency=p.currency),
                        state=p2p_map[p.status],  # type: ignore[arg-type]
                    )
                    for p in sdk.objects(P2PPurchaseOrder).all()
                ] + [
                    BilateralCommitmentView(
                        commitment_id=o.order_id,
                        observer_org=org_name,
                        issuer_org=o.customer_id,
                        counterparty_org=org_name,
                        amount=Money(amount=o.total_amount, currency=o.currency),
                        state=o2c_map[o.status],  # type: ignore[arg-type]
                    )
                    for o in sdk.objects(O2CSalesOrder).all()
                ]
                return NodePhysicsSnapshot(
                    org_id=org_name,
                    custody_records=tuple(CustodyRecord(asset_ref=s.sku_code, custodian_org=org_name, quantity=s.on_hand_qty, unit="unit") for s in stocks),
                    transformation_certificates=tuple(
                        PhysicalTransformationCertificate(
                            cert_id=f"{org_name}:{w.wo_id}",
                            attested_by_org=org_name,
                            kind="production",
                            inputs=(AssetQuantityTerm(asset_ref=w.planned_input_sku, quantity=w.planned_input_qty, unit="unit"),),
                            outputs=(AssetQuantityTerm(asset_ref=w.planned_output_sku, quantity=w.planned_output_qty, unit="unit"),),
                            labor_hours=w.logged_labor_hours,
                        )
                        for w in wos
                    ),
                    commitments=tuple(cms),
                )
            return _obs

        def _obs_carrier(node: FederationNode) -> NodePhysicsSnapshot:
            sdk = node.runtime.osdk(Actor(actor_id="obs", role="admin"))
            hos = sdk.objects(CustodyHandoffOrder).all()
            sos = sdk.objects(O2CSalesOrder).all()
            return NodePhysicsSnapshot(
                org_id="logistics_carrier",
                custody_records=tuple(
                    CustodyRecord(
                        asset_ref=h.asset_ref,
                        custodian_org="logistics_carrier",
                        quantity=h.dispatched_qty if h.status == "in_transit" else Decimal("0"),
                        unit="unit",
                    )
                    for h in hos
                ),
                loss_certificates=tuple(
                    PhysicalLossCertificate(
                        asset_ref=h.asset_ref,
                        quantity=h.damaged_qty,
                        unit="unit",
                        attested_by_org="logistics_carrier",
                        reason=h.damage_reason or "transit_damage",
                    )
                    for h in hos
                    if h.status == "delivered" and h.damaged_qty > Decimal("0")
                ),
                commitments=tuple(
                    BilateralCommitmentView(
                        commitment_id=o.order_id,
                        observer_org="logistics_carrier",
                        issuer_org=o.customer_id,
                        counterparty_org="logistics_carrier",
                        amount=Money(amount=o.total_amount, currency=o.currency),
                        state=o2c_map[o.status],  # type: ignore[arg-type]
                    )
                    for o in sos
                ),
            )

        def _obs_hh(node: FederationNode) -> NodePhysicsSnapshot:
            sdk = node.runtime.osdk(Actor(actor_id="obs", role="admin"))
            hpos = sdk.objects(HouseholdPurchaseOrder).all()
            hh_map = {"draft": "OPEN", "paid": "OPEN", "consumed": "SETTLED", "cancelled": "CANCELLED"}
            return NodePhysicsSnapshot(
                org_id="household_sector",
                custody_records=tuple(
                    CustodyRecord(asset_ref=p.sku_code, custodian_org="household_sector", quantity=p.qty, unit="unit")
                    for p in hpos
                    if p.status == "paid"
                ),
                transformation_certificates=tuple(
                    PhysicalTransformationCertificate(
                        cert_id=f"CONS-{p.purchase_id}",
                        attested_by_org="household_sector",
                        kind="consumption",
                        inputs=(AssetQuantityTerm(asset_ref=p.sku_code, quantity=p.qty, unit="unit"),),
                        outputs=(),
                    )
                    for p in hpos
                    if p.status == "consumed"
                ),
                commitments=tuple(
                    BilateralCommitmentView(
                        commitment_id=p.purchase_id,
                        observer_org="household_sector",
                        issuer_org="household_sector",
                        counterparty_org=p.seller_org,
                        amount=Money(amount=p.total_amount, currency="CNY"),
                        state=hh_map[p.status],  # type: ignore[arg-type]
                    )
                    for p in hpos
                ),
            )

        def _obs_empty(org_name: str):
            def _obs(node: FederationNode) -> NodePhysicsSnapshot:
                return NodePhysicsSnapshot(org_id=org_name)
            return _obs

        bus.register_node("central_bank", rt_bank, trust_policy=_trust("central_bank"), protocols=(PROTO_CLEARING_V1,), physics_observer=_obs_bank)
        bus.register_node("public_treasury", rt_gov, trust_policy=_trust("public_treasury"), protocols=(PROTO_FISCAL_V1,), physics_observer=_obs_empty("public_treasury"))
        bus.register_node("regulatory_auditor", rt_auditor, trust_policy=_trust("regulatory_auditor"), protocols=(PROTO_ATTESTATION_V1,), physics_observer=_obs_empty("regulatory_auditor"))
        bus.register_node("raw_firm_a", rt_raw_a, trust_policy=_trust("raw_firm_a"), protocols=(PROTO_EXCHANGE_V1,), physics_observer=_make_obs_raw("raw_firm_a"))
        bus.register_node("raw_firm_b", rt_raw_b, trust_policy=_trust("raw_firm_b"), protocols=(PROTO_EXCHANGE_V1,), physics_observer=_make_obs_raw("raw_firm_b"))
        bus.register_node("mfg_firm_a", rt_mfg_a, trust_policy=_trust("mfg_firm_a"), protocols=(PROTO_EXCHANGE_V1,), physics_observer=_make_obs_mfg("mfg_firm_a"))
        bus.register_node("mfg_firm_b", rt_mfg_b, trust_policy=_trust("mfg_firm_b"), protocols=(PROTO_EXCHANGE_V1,), physics_observer=_make_obs_mfg("mfg_firm_b"))
        bus.register_node("logistics_carrier", rt_carrier, trust_policy=_trust("logistics_carrier"), protocols=(PROTO_CUSTODY_V1, PROTO_EXCHANGE_V1), physics_observer=_obs_carrier)
        bus.register_node("household_sector", rt_hh, trust_policy=_trust("household_sector"), protocols=(PROTO_LABOR_V1,), physics_observer=_obs_hh)

        try:
            adm = Actor(actor_id="u:admin", role="admin", rls_tags={"org": "HQ"})

            # 2. Seed Central Bank, Public Treasury & Regulatory Auditor
            for org, bal in self.opening_cash.items():
                rt_bank.execute(adm, "ClearingBankAdminService.open_member_account", org_id=org, opening_balance=bal)

            rt_gov.execute(adm, "CatalogAdminService.open_cash_account", account_id="ACCT", name="公共国库户", opening_balance=self.opening_cash["public_treasury"])
            rt_gov.execute(adm, "PublicTreasuryAdminService.open_budget", budget_id="BUD-V2", fiscal_year="2026", program_code="SOCIETY_V2_STABILIZER", treasury_account_id="ACCT")

            rt_auditor.execute(adm, "RegulatoryAuditService.open_penalty_ledger", ledger_id="PEN-MAIN", jurisdiction=charter.charter_id)
            for org, label in (
                ("raw_firm_a", "上游原料甲厂"),
                ("raw_firm_b", "上游原料乙厂"),
                ("mfg_firm_a", "下游制造甲厂"),
                ("mfg_firm_b", "下游制造乙厂"),
                ("logistics_carrier", "标准物流承运商"),
            ):
                rt_auditor.execute(adm, "RegulatoryAuditService.register_standing", subject_ref=org, entity_name=label)

            # 3. Seed Upstream Raw Firms (A & B)
            for rf, rt_r in raw_rts.items():
                for mf in _MFG_FIRMS:
                    rt_r.execute(adm, "CatalogAdminService.register_party", party_id=mf, name=mf, party_role="customer")
                rt_r.execute(adm, "CatalogAdminService.register_party", party_id="household_sector", name="居民部门", party_role="both")
                rt_r.execute(adm, "CatalogAdminService.register_party", party_id="public_treasury", name="公共国资", party_role="both")
                rt_r.execute(adm, "CatalogAdminService.register_item", sku_code="RAW_ORE", name="基础矿石原料", unit="unit", cost_price=Decimal("55.00"), min_sale_price=Decimal("50.00"), list_price=Decimal("80.00"))
                rt_r.execute(adm, "CatalogAdminService.register_site", site_id="WH", name=f"{rf}原料仓", org="HQ")
                rt_r.execute(adm, "CatalogAdminService.open_cash_account", account_id="ACCT", name=f"{rf}资金户", opening_balance=self.opening_cash[rf])
                rt_r.execute(adm, "ProductionControlService.define_recipe", recipe_id="REC-MAIN", name="单位矿石开采", output_sku="RAW_ORE", output_qty_per_batch=Decimal("2"), labor_hours_per_batch=Decimal("1.0000"), recipe_kind="extraction")
                rt_r.execute(adm, "CapitalEquityService.open_earnings_ledger", ledger_id="LED-MAIN", entity_name=rf)

            # 4. Seed Downstream Mfg Firms (A & B)
            for mf, rt_m in mfg_rts.items():
                for rf in _RAW_FIRMS:
                    rt_m.execute(adm, "CatalogAdminService.register_party", party_id=rf, name=rf, party_role="supplier")
                rt_m.execute(adm, "CatalogAdminService.register_party", party_id="logistics_carrier", name="标准物流", party_role="supplier")
                rt_m.execute(adm, "CatalogAdminService.register_party", party_id="household_sector", name="居民部门", party_role="both")
                rt_m.execute(adm, "CatalogAdminService.register_party", party_id="public_treasury", name="公共国资", party_role="both")
                rt_m.execute(adm, "CatalogAdminService.register_item", sku_code="RAW_ORE", name="基础矿石原料", unit="unit", cost_price=Decimal("78.00"), list_price=Decimal("78.00"))
                rt_m.execute(adm, "CatalogAdminService.register_item", sku_code="FREIGHT_SVC", name="物流承运服务", unit="unit", cost_price=self.per_shipment_freight_fee, list_price=self.per_shipment_freight_fee)
                rt_m.execute(adm, "CatalogAdminService.register_item", sku_code="CONSUMER_GOOD", name="智能消费终端", unit="unit", cost_price=Decimal("220.00"), min_sale_price=Decimal("220.00"), list_price=Decimal("339.00"))
                rt_m.execute(adm, "CatalogAdminService.register_site", site_id="WH", name=f"{mf}成品仓", org="HQ")
                rt_m.execute(adm, "CatalogAdminService.open_cash_account", account_id="ACCT", name=f"{mf}资金户", opening_balance=self.opening_cash[mf])
                rt_m.execute(adm, "ProductionControlService.define_recipe", recipe_id="REC-MAIN", name="单位终端BOM", output_sku="CONSUMER_GOOD", output_qty_per_batch=Decimal("1"), labor_hours_per_batch=Decimal("1.0000"), recipe_kind="manufacturing", input_sku="RAW_ORE", input_qty_per_batch=Decimal("2"))
                rt_m.execute(adm, "CapitalEquityService.open_earnings_ledger", ledger_id="LED-MAIN", entity_name=mf)

            # 5. Seed Logistics Carrier & Household
            for mf in _MFG_FIRMS:
                rt_carrier.execute(adm, "CatalogAdminService.register_party", party_id=mf, name=mf, party_role="customer")
            rt_carrier.execute(adm, "CatalogAdminService.register_party", party_id="household_sector", name="居民司机", party_role="both")
            rt_carrier.execute(adm, "CatalogAdminService.register_party", party_id="public_treasury", name="公共国资", party_role="both")
            rt_carrier.execute(adm, "CatalogAdminService.register_item", sku_code="FREIGHT_SVC", name="物流承运服务", unit="unit", cost_price=Decimal("100.00"), min_sale_price=Decimal("100.00"), list_price=self.per_shipment_freight_fee)
            rt_carrier.execute(adm, "CatalogAdminService.register_site", site_id="WH", name="物流分拨仓", org="HQ")
            rt_carrier.execute(adm, "CatalogAdminService.open_cash_account", account_id="ACCT", name="承运商户", opening_balance=self.opening_cash["logistics_carrier"])
            rt_carrier.execute(adm, "WorkforcePayrollService.hire_worker", contract_id="EMP-CAR", worker_party_id="household_sector", skill_code="DRIVING", hourly_wage=Decimal("100.00"))
            rt_carrier.execute(adm, "CapitalEquityService.open_earnings_ledger", ledger_id="LED-MAIN", entity_name="logistics_carrier")

            # Per-sector ownership structure across all 5 corporate entities per SocietyCharter
            for corp_org, rt_corp in (
                ("raw_firm_a", rt_raw_a),
                ("raw_firm_b", rt_raw_b),
                ("mfg_firm_a", rt_mfg_a),
                ("mfg_firm_b", rt_mfg_b),
                ("logistics_carrier", rt_carrier),
            ):
                sec_bps = charter.ownership_bps_for(_ORG_SECTOR[corp_org])
                if sec_bps > 0:
                    rt_corp.execute(adm, "CapitalEquityService.register_shareholder", share_id="SH-STATE", shareholder_id="public_treasury", ownership_bps=sec_bps, shareholder_sector="public_treasury")
                if sec_bps < 10000:
                    rt_corp.execute(adm, "CapitalEquityService.register_shareholder", share_id="SH-HH", shareholder_id="household_sector", ownership_bps=10000 - sec_bps, shareholder_sector="household")

            rt_hh.execute(adm, "CatalogAdminService.register_item", sku_code="CONSUMER_GOOD", name="智能消费终端", unit="unit", list_price=Decimal("339.00"))
            rt_hh.execute(adm, "CatalogAdminService.open_cash_account", account_id="ACCT", name="居民家庭户", opening_balance=self.opening_cash["household_sector"])
            rt_hh.execute(adm, "HouseholdEconomyService.register_household", household_id="household_sector", name="社会居民社区", default_account_id="ACCT")

            def _cash(org: str) -> Decimal:
                return cash_rts[org].osdk(adm).objects(CashAccount).get("ACCT").balance

            def _acct_active(org: str) -> bool:
                return (
                    cash_rts[org].osdk(adm).objects(CashAccount).get("ACCT").status == "active"
                    and rt_bank.osdk(adm).objects(ClearingAccount).get(f"{org}::CNY").status == "active"
                )

            def _stock(rt: OntologyRuntime, sku: str) -> int:
                rec = rt.osdk(adm).objects(SiteStockBalance).get(f"WH::{sku}")
                return int(rec.on_hand_qty) if rec is not None else 0

            def _labor_h(rt: OntologyRuntime) -> Decimal:
                return rt.osdk(adm).objects(ProductionRecipe).get("REC-MAIN").labor_hours_per_batch

            def _standing(org: str) -> EntityStandingRecord:
                return rt_auditor.osdk(adm).objects(EntityStandingRecord).get(org)

            t0_snaps = collect_physics_snapshots(bus)
            prev_snaps = t0_snaps
            snapshots: list[SocietyV2PeriodTelemetry] = []
            audit_telemetry: list[AuditCaseTelemetry] = []
            all_adico_events: list[ADICOExecutionEvent] = []
            pending_enforcement_cases: list[tuple[str, str]] = []  # (case_id, debtor_org)
            dominant_streaks: dict[tuple[str, str], int] = {}  # (org_id, clause_id) -> streak
            capex_credit_carryforward: dict[str, Decimal] = {}  # Unclaimed CapEx basis carried forward for CAPEX_TAX_CREDIT
            revoked_firms: set[str] = set()
            insolvent_firms: set[str] = set()

            tot_produced = 0
            tot_sold = 0
            tot_gdp = Decimal("0.00")
            tot_tax_due = Decimal("0.00")
            tot_tax_voluntary = Decimal("0.00")
            tot_tax_recovered = Decimal("0.00")
            tot_penalties = Decimal("0.00")
            tot_antitrust_surtax = Decimal("0.00")
            tot_capex_upgrades = 0
            hhi_history: list[Decimal] = []
            max_abs_infl = Decimal("0.00")
            prev_avg_retail_price: Decimal | None = None
            shocks_map = dict(period_shocks or {})

            def _execute_pending_levies(period_tag: str, period_idx: int) -> tuple[Decimal, Decimal, Decimal]:
                """Execute compulsory clearing levies for previously sanctioned cases."""
                rec_tax = Decimal("0.00")
                rec_pen = Decimal("0.00")
                gov_inflow = Decimal("0.00")
                if not charter.enforcement.allow_compulsory_levy or not pending_enforcement_cases:
                    return rec_tax, rec_pen, gov_inflow
                remaining: list[tuple[str, str]] = []
                for cid, debtor in pending_enforcement_cases:
                    cobj = rt_auditor.osdk(adm).objects(ComplianceAuditCase).get(cid)
                    if cobj is None or cobj.status != "sanctioned":
                        continue
                    levy_ref = f"LEVY-{cid}"
                    seized = Decimal(
                        str(
                            rt_bank.execute(
                                adm,
                                "ClearingBankAdminService.execute_enforcement_levy",
                                levy_ref=levy_ref,
                                debtor_org=debtor,
                                treasury_org="public_treasury",
                                amount=cobj.total_due,
                            ).return_value
                        )
                    )
                    if seized > Decimal("0.00"):
                        cash_rts[debtor].execute(adm, "CashAccount.debit_enforcement_levy", account_id="ACCT", amount=seized, levy_ref=levy_ref)
                        bus.invoke_service(
                            debtor,
                            "public_treasury",
                            "StdPublicFiscalService",
                            "file_tax_remittance",
                            payload={
                                "remittance_ref": f"TAX-{levy_ref}",
                                "taxpayer_org": debtor,
                                "tax_type": "AUDIT_LEVY",
                                "period": period_tag,
                                "taxable_base": cobj.evaded_amount,
                                "tax_amount": seized,
                            },
                        )
                        rt_gov.execute(adm, "TaxAssessmentReceipt.collect", remittance_ref=f"TAX-{levy_ref}")
                    rt_auditor.execute(adm, "ComplianceAuditCase.record_enforcement_collection", case_id=cid, collected_amount=seized)
                    if seized < cobj.total_due:
                        insolvent_firms.add(debtor)
                        if cash_rts[debtor].osdk(adm).objects(CashAccount).get("ACCT").status == "active":
                            cash_rts[debtor].execute(adm, "CashAccount.freeze", account_id="ACCT")
                    tax_part = min(seized, cobj.evaded_amount)
                    pen_part = _q2(seized - tax_part)
                    rec_tax = _q2(rec_tax + tax_part)
                    rec_pen = _q2(rec_pen + pen_part)
                    gov_inflow = _q2(gov_inflow + seized)
                    updated_case = rt_auditor.osdk(adm).objects(ComplianceAuditCase).get(cid)
                    audit_telemetry.append(
                        AuditCaseTelemetry(
                            case_id=cid,
                            period=period_idx,
                            subject_ref=debtor,
                            verified_obligation=updated_case.verified_obligation,
                            declared_amount=updated_case.declared_amount,
                            evaded_amount=updated_case.evaded_amount,
                            fine_amount=updated_case.fine_amount,
                            collected_amount=seized,
                            outcome=updated_case.status,
                        )
                    )
                pending_enforcement_cases[:] = remaining
                return rec_tax, rec_pen, gov_inflow

            # =====================================================================
            # Multi-Period Competitive & De-Godified Execution Loop
            # =====================================================================
            for t in range(1, periods + 1):
                period_tag = f"P{t}"
                shock = shocks_map.get(t)
                shock_id = shock.shock_id if shock else ""
                util_per_unit = shock.utility_per_unit if shock else Decimal("10.00")
                firm_cash_start = {org: _cash(org) for org in (*_COMPETING_FIRMS, "logistics_carrier")}

                period_capex_count = 0
                period_capex_spent_by_org: dict[str, Decimal] = {}
                period_adico_events: list[ADICOExecutionEvent] = []
                period_tax_due = Decimal("0.00")
                period_tax_voluntary = Decimal("0.00")
                period_tax_recovered = Decimal("0.00")
                period_penalties = Decimal("0.00")
                period_antitrust_surtax = Decimal("0.00")
                period_dividends = Decimal("0.00")
                period_fiscal_inflow = Decimal("0.00")
                period_produced = 0
                period_sold = 0
                period_gdp = Decimal("0.00")
                period_util = Decimal("0.00")
                sanctioned_blocked: set[str] = set()
                firm_statutory_obligation: dict[str, Decimal] = {org: Decimal("0.00") for org in _COMPETING_FIRMS}
                firm_voluntary_paid: dict[str, Decimal] = {org: Decimal("0.00") for org in _COMPETING_FIRMS}

                # 1. Public Treasury announces Period t VAT & fiscal transfer stance
                gov_dec = policy.decide_treasury(
                    {
                        "period": t,
                        "my_cash": str(_cash("public_treasury")),
                        "charter_vat_default": str(charter.vat_rate_default),
                        "charter_base_transfer_ratio": str(charter.base_fiscal_transfer_ratio),
                        "charter_shock_transfer_ratio": str(charter.shock_fiscal_transfer_ratio),
                        "shock_id": shock_id,
                    }
                )

                # 2. Upstream Raw Firms A & B decide extraction, CapEx, pricing & compliance
                raw_decs: dict[str, RawFirmV2Decision] = {}
                for rf in _RAW_FIRMS:
                    rt_r = raw_rts[rf]
                    st_rec = _standing(rf)
                    rf_sector = _ORG_SECTOR[rf]
                    rdec = policy.decide_raw_firm(
                        rf,
                        {
                            "period": t,
                            "my_cash": str(_cash(rf)),
                            "my_raw_stock": _stock(rt_r, "RAW_ORE"),
                            "my_labor_hours_per_batch": str(_labor_h(rt_r)),
                            "my_standing": st_rec.status,
                            "my_evasion_strikes": st_rec.evasion_strike_count,
                            "is_public_utility_sector": charter.is_public_utility_sector(rf_sector),
                            "announced_vat_rate": str(gov_dec.vat_rate),
                            "charter_capex_enabled": charter.capex_enabled,
                            "charter_capex_cost": str(charter.capex_upgrade_cost),
                            "charter_min_dividend_payout": str(charter.min_dividend_for(rf_sector)),
                            "charter_audit_probability": str(charter.enforcement.audit_probability),
                            "charter_penalty_multiplier": str(charter.enforcement.penalty_multiplier),
                            "charter_sanction_blocks_trading": charter.enforcement.sanction_blocks_trading,
                        },
                    )
                    raw_decs[rf] = rdec

                    if not _acct_active(rf):
                        continue

                    # Optional CapEx R&D productivity upgrade (pays R&D engineering income to household!)
                    if charter.capex_enabled and rdec.invest_capex and _cash(rf) >= charter.capex_upgrade_cost + Decimal("1200.00") and _labor_h(rt_r) > Decimal("0.30"):
                        up_id = f"CAP-{rf}-{t}"
                        rt_r.execute(
                            adm,
                            "ProductionControlService.create_capex_upgrade",
                            upgrade_id=up_id,
                            recipe_id="REC-MAIN",
                            account_id="ACCT",
                            investment_amount=charter.capex_upgrade_cost,
                            labor_reduction_ratio=charter.capex_labor_reduction_ratio,
                        )
                        rt_r.execute(adm, "CapexUpgradeDoc.apply_upgrade", upgrade_id=up_id)
                        bus.invoke_service(rf, "central_bank", "StdClearingHouseService", "transfer_direct", payload={"transfer_ref": f"PAY-{up_id}", "commitment_ref": up_id, "from_org": rf, "to_org": "household_sector", "amount": charter.capex_upgrade_cost})
                        bus.invoke_service(rf, "household_sector", "StdLaborSupplyService", "confirm_work_delivery", payload={"timesheet_ref": f"RND-{up_id}", "employer_org": rf, "worker_org": "household_sector", "skill_code": "RND_ENGINEERING", "hours": Decimal("4"), "gross_wage": charter.capex_upgrade_cost})
                        rt_hh.execute(adm, "HouseholdLaborDelivery.settle_wage", timesheet_ref=f"RND-{up_id}")
                        period_capex_spent_by_org[rf] = _q2(period_capex_spent_by_org.get(rf, Decimal("0.00")) + charter.capex_upgrade_cost)
                        capex_credit_carryforward[rf] = _q2(capex_credit_carryforward.get(rf, Decimal("0.00")) + charter.capex_upgrade_cost)
                        period_capex_count += 1
                        tot_capex_upgrades += 1

                    # Production extraction with upgraded labor hours per batch
                    lh = _labor_h(rt_r)
                    cash_now = _cash(rf)
                    batches = rdec.extraction_batches
                    while batches > 0 and _q2(Decimal(batches) * lh * rdec.hourly_wage) > cash_now:
                        batches -= 1
                    if batches > 0:
                        req_h = _q4(Decimal(batches) * lh)
                        wage_bill = _q2(req_h * rdec.hourly_wage)
                        rt_r.execute(adm, "WorkforcePayrollService.hire_worker", contract_id=f"EMP-{rf}-{t}", worker_party_id="household_sector", skill_code="MINING", hourly_wage=rdec.hourly_wage)
                        rt_r.execute(adm, "WorkforcePayrollService.log_timesheet", timesheet_id=f"TS-{rf}-{t}", contract_id=f"EMP-{rf}-{t}", period=period_tag, hours_worked=req_h, account_id="ACCT")
                        rt_r.execute(adm, "PayrollTimesheet.approve", timesheet_id=f"TS-{rf}-{t}")
                        bus.invoke_service(rf, "central_bank", "StdClearingHouseService", "transfer_direct", payload={"transfer_ref": f"PAY-W-{rf}-{t}", "commitment_ref": f"TS-{rf}-{t}", "from_org": rf, "to_org": "household_sector", "amount": wage_bill})
                        rt_r.execute(adm, "PayrollTimesheet.pay", timesheet_id=f"TS-{rf}-{t}")
                        bus.invoke_service(rf, "household_sector", "StdLaborSupplyService", "confirm_work_delivery", payload={"timesheet_ref": f"TS-{rf}-{t}", "employer_org": rf, "worker_org": "household_sector", "skill_code": "MINING", "hours": req_h, "gross_wage": wage_bill})
                        rt_hh.execute(adm, "HouseholdLaborDelivery.settle_wage", timesheet_ref=f"TS-{rf}-{t}")

                        rt_r.execute(adm, "ProductionControlService.create_work_order", wo_id=f"WO-{rf}-{t}", recipe_id="REC-MAIN", site_id="WH", batches=Decimal(batches))
                        rt_r.execute(adm, "ProductionWorkOrder.release", wo_id=f"WO-{rf}-{t}")
                        rt_r.execute(adm, "ProductionWorkOrder.complete", wo_id=f"WO-{rf}-{t}", labor_hours=req_h)

                # 3. Downstream Mfg Firms A & B check proto-attestation for raw suppliers, order, produce & price
                mfg_decs: dict[str, MfgFirmV2Decision] = {}
                raw_sales_by_firm: dict[str, int] = {rf: 0 for rf in _RAW_FIRMS}
                best_raw_p = min(raw_decs[rf].raw_unit_price for rf in _RAW_FIRMS)

                for mf in _MFG_FIRMS:
                    rt_m = mfg_rts[mf]
                    st_rec = _standing(mf)
                    peer_mf = "mfg_firm_b" if mf == "mfg_firm_a" else "mfg_firm_a"
                    peer_st = _standing(peer_mf).status
                    mdec = policy.decide_mfg_firm(
                        mf,
                        {
                            "period": t,
                            "my_cash": str(_cash(mf)),
                            "my_raw_stock": _stock(rt_m, "RAW_ORE"),
                            "my_finished_stock": _stock(rt_m, "CONSUMER_GOOD"),
                            "my_labor_hours_per_batch": str(_labor_h(rt_m)),
                            "my_standing": st_rec.status,
                            "my_evasion_strikes": st_rec.evasion_strike_count,
                            "peer_sanctioned": (peer_st in ("sanctioned", "revoked")),
                            "best_raw_price": str(best_raw_p),
                            "announced_vat_rate": str(gov_dec.vat_rate),
                            "charter_capex_enabled": charter.capex_enabled,
                            "charter_capex_cost": str(charter.capex_upgrade_cost),
                            "charter_min_dividend_payout": str(charter.min_dividend_for(_ORG_SECTOR[mf])),
                            "charter_audit_probability": str(charter.enforcement.audit_probability),
                            "charter_penalty_multiplier": str(charter.enforcement.penalty_multiplier),
                            "charter_sanction_blocks_trading": charter.enforcement.sanction_blocks_trading,
                        },
                    )
                    mfg_decs[mf] = mdec

                    if not _acct_active(mf):
                        continue

                    # Optional CapEx R&D upgrade
                    if charter.capex_enabled and mdec.invest_capex and _cash(mf) >= charter.capex_upgrade_cost + Decimal("2000.00") and _labor_h(rt_m) > Decimal("0.30"):
                        up_id = f"CAP-{mf}-{t}"
                        rt_m.execute(
                            adm,
                            "ProductionControlService.create_capex_upgrade",
                            upgrade_id=up_id,
                            recipe_id="REC-MAIN",
                            account_id="ACCT",
                            investment_amount=charter.capex_upgrade_cost,
                            labor_reduction_ratio=charter.capex_labor_reduction_ratio,
                        )
                        rt_m.execute(adm, "CapexUpgradeDoc.apply_upgrade", upgrade_id=up_id)
                        bus.invoke_service(mf, "central_bank", "StdClearingHouseService", "transfer_direct", payload={"transfer_ref": f"PAY-{up_id}", "commitment_ref": up_id, "from_org": mf, "to_org": "household_sector", "amount": charter.capex_upgrade_cost})
                        bus.invoke_service(mf, "household_sector", "StdLaborSupplyService", "confirm_work_delivery", payload={"timesheet_ref": f"RND-{up_id}", "employer_org": mf, "worker_org": "household_sector", "skill_code": "RND_ENGINEERING", "hours": Decimal("4"), "gross_wage": charter.capex_upgrade_cost})
                        rt_hh.execute(adm, "HouseholdLaborDelivery.settle_wage", timesheet_ref=f"RND-{up_id}")
                        period_capex_spent_by_org[mf] = _q2(period_capex_spent_by_org.get(mf, Decimal("0.00")) + charter.capex_upgrade_cost)
                        capex_credit_carryforward[mf] = _q2(capex_credit_carryforward.get(mf, Decimal("0.00")) + charter.capex_upgrade_cost)
                        period_capex_count += 1
                        tot_capex_upgrades += 1

                    # Query proto-attestation before ordering raw materials!
                    elig_raws: list[tuple[str, Decimal, int]] = []
                    for rf in _RAW_FIRMS:
                        if not _acct_active(rf):
                            continue
                        att = bus.invoke_service(mf, "regulatory_auditor", "StdAttestationRegistryService", "verify_standing", payload={"subject_ref": rf}).result
                        att_active = bool(att["active"] if isinstance(att, Mapping) else getattr(att, "active", False))
                        if charter.enforcement.sanction_blocks_trading and not att_active:
                            sanctioned_blocked.add(rf)
                            continue
                        elig_raws.append((rf, raw_decs[rf].raw_unit_price, _stock(raw_rts[rf], "RAW_ORE")))

                    max_raw_afford = int(max(Decimal("0"), _cash(mf) - self.per_shipment_freight_fee - Decimal("400.00")) // best_raw_p) if best_raw_p > 0 else 0
                    raw_allocs = _allocate_competitive_orders(min(mdec.raw_order_qty, max_raw_afford), elig_raws)
                    for idx, (rf, r_price, qty) in enumerate(raw_allocs):
                        if qty <= 0 or _cash(mf) < _q2(Decimal(qty) * r_price) + self.per_shipment_freight_fee:
                            continue
                        rt_r = raw_rts[rf]
                        ord_id = f"ORD-R-{mf[-1]}-{rf[-1]}-{t}-{idx}"
                        gross_amt = _q2(Decimal(qty) * r_price)
                        bus.invoke_service(mf, rf, "StdO2CExchangeService", "award_commitment", payload={"commitment_ref": ord_id, "rfq_ref": f"RFQ-{ord_id}", "buyer_org": mf, "asset_ref": "RAW_ORE", "qty": Decimal(qty), "awarded_amount": gross_amt})
                        rt_m.execute(adm, "P2PProcurementService.create_purchase_order", po_id=ord_id, supplier_id=rf, site_id="WH", lines=[P2PPurchaseLineInput(sku_code="RAW_ORE", qty=Decimal(qty), unit_price=r_price)])
                        rt_m.execute(adm, "P2PPurchaseOrder.submit", po_id=ord_id)
                        if rt_m.osdk(adm).objects(P2PPurchaseOrder).get(ord_id).status == "pending_approval":
                            rt_m.execute(adm, "P2PPurchaseOrder.approve_large_purchase", po_id=ord_id, approved=True, comment="排产核准")
                        bus.invoke_service(mf, "central_bank", "StdClearingHouseService", "lock_escrow", payload={"escrow_ref": f"ESC-{ord_id}", "commitment_ref": ord_id, "payer_org": mf, "payee_org": rf, "amount": gross_amt})

                        # Physical handoff through logistics_carrier
                        dmg = min(shock.transit_damaged_qty, max(0, qty - 2)) if (shock and idx == 0 and mf == "mfg_firm_a") else 0
                        deliv = qty - dmg
                        rt_r.execute(adm, "InventoryControlService.create_movement", move_id=f"MV-O-{ord_id}", move_type="outbound", sku_code="RAW_ORE", qty=Decimal(qty), source_site_id="WH", ref_doc_no=ord_id)
                        rt_r.execute(adm, "StockMovementDoc.post", move_id=f"MV-O-{ord_id}")
                        bus.invoke_service(rf, "logistics_carrier", "StdCustodyService", "accept_custody", payload={"handoff_ref": f"HO-{ord_id}", "commitment_ref": ord_id, "from_org": rf, "to_org": mf, "asset_ref": "RAW_ORE", "qty": Decimal(qty)})
                        bus.invoke_service(rf, "logistics_carrier", "StdCustodyService", "complete_handoff", payload={"handoff_ref": f"HO-{ord_id}", "damaged_qty": Decimal(dmg), "damage_reason": shock.headline if dmg > 0 else ""})
                        bus.deliver_webhook("logistics_carrier", rf, "StdO2CExchangeService", "on_fulfillment_notice", payload={"commitment_ref": ord_id, "handoff_ref": f"HO-{ord_id}", "delivered_qty": Decimal(deliv), "damaged_qty": Decimal(dmg)})

                        payable = _q2(Decimal(deliv) * r_price)
                        rt_m.execute(adm, "P2PProcurementService.create_goods_receipt", gr_id=f"GR-{ord_id}", po_id=ord_id, accepted_qty=Decimal(deliv), damaged_qty=Decimal(dmg))
                        rt_m.execute(adm, "P2PGoodsReceipt.accept", gr_id=f"GR-{ord_id}")
                        rt_m.execute(adm, "InventoryControlService.create_movement", move_id=f"MV-I-{ord_id}", move_type="inbound", sku_code="RAW_ORE", qty=Decimal(deliv), target_site_id="WH", ref_doc_no=f"GR-{ord_id}")
                        rt_m.execute(adm, "StockMovementDoc.post", move_id=f"MV-I-{ord_id}",)

                        bus.invoke_service(mf, "central_bank", "StdClearingHouseService", "release_escrow", payload={"escrow_ref": f"ESC-{ord_id}", "claim_amount": payable, "delivery_proof_ref": f"HO-{ord_id}"})
                        rt_m.execute(adm, "P2PProcurementService.create_payment_voucher", voucher_id=f"PV-{ord_id}", po_id=ord_id, account_id="ACCT", amount=payable)
                        rt_m.execute(adm, "P2PPaymentVoucher.pay", voucher_id=f"PV-{ord_id}")
                        rt_m.execute(adm, "P2PPurchaseOrder.close", po_id=ord_id)

                        rt_r.execute(adm, "O2CSalesService.create_invoice", invoice_id=f"INV-{ord_id}", order_id=ord_id, amount=payable)
                        rt_r.execute(adm, "O2CReceivableInvoice.issue", invoice_id=f"INV-{ord_id}")
                        rt_r.execute(adm, "O2CSalesService.create_receipt", receipt_id=f"RCP-{ord_id}", invoice_id=f"INV-{ord_id}", account_id="ACCT", amount=payable)
                        rt_r.execute(adm, "O2CCashReceipt.post", receipt_id=f"RCP-{ord_id}")
                        rt_r.execute(adm, "O2CSalesOrder.close", order_id=ord_id)
                        raw_sales_by_firm[rf] += deliv

                        # Carrier freight fee + driver wage
                        frt_id = f"FRT-{ord_id}"
                        bus.invoke_service(mf, "logistics_carrier", "StdO2CExchangeService", "award_commitment", payload={"commitment_ref": frt_id, "rfq_ref": f"RFQ-{frt_id}", "buyer_org": mf, "asset_ref": "FREIGHT_SVC", "qty": Decimal("1"), "awarded_amount": self.per_shipment_freight_fee})
                        rt_m.execute(adm, "P2PProcurementService.create_purchase_order", po_id=frt_id, supplier_id="logistics_carrier", site_id="WH", lines=[P2PPurchaseLineInput(sku_code="FREIGHT_SVC", qty=Decimal("1"), unit_price=self.per_shipment_freight_fee)])
                        rt_m.execute(adm, "P2PPurchaseOrder.submit", po_id=frt_id)
                        bus.invoke_service(mf, "central_bank", "StdClearingHouseService", "transfer_direct", payload={"transfer_ref": f"PAY-{frt_id}", "commitment_ref": frt_id, "from_org": mf, "to_org": "logistics_carrier", "amount": self.per_shipment_freight_fee})
                        rt_m.execute(adm, "P2PProcurementService.create_goods_receipt", gr_id=f"GR-{frt_id}", po_id=frt_id, accepted_qty=Decimal("1"))
                        rt_m.execute(adm, "P2PGoodsReceipt.accept", gr_id=f"GR-{frt_id}")
                        rt_m.execute(adm, "P2PProcurementService.create_payment_voucher", voucher_id=f"PV-{frt_id}", po_id=frt_id, account_id="ACCT", amount=self.per_shipment_freight_fee)
                        rt_m.execute(adm, "P2PPaymentVoucher.pay", voucher_id=f"PV-{frt_id}")
                        rt_m.execute(adm, "P2PPurchaseOrder.close", po_id=frt_id)
                        rt_carrier.execute(adm, "O2CSalesOrder.mark_fulfilled", order_id=frt_id)
                        rt_carrier.execute(adm, "O2CSalesService.create_invoice", invoice_id=f"INV-{frt_id}", order_id=frt_id)
                        rt_carrier.execute(adm, "O2CReceivableInvoice.issue", invoice_id=f"INV-{frt_id}")
                        rt_carrier.execute(adm, "O2CSalesService.create_receipt", receipt_id=f"RCP-{frt_id}", invoice_id=f"INV-{frt_id}", account_id="ACCT", amount=self.per_shipment_freight_fee)
                        rt_carrier.execute(adm, "O2CCashReceipt.post", receipt_id=f"RCP-{frt_id}")
                        rt_carrier.execute(adm, "O2CSalesOrder.close", order_id=frt_id)

                        if _cash("logistics_carrier") >= Decimal("100.00"):
                            rt_carrier.execute(adm, "WorkforcePayrollService.log_timesheet", timesheet_id=f"TS-C-{ord_id}", contract_id="EMP-CAR", period=period_tag, hours_worked=Decimal("1"), account_id="ACCT")
                            rt_carrier.execute(adm, "PayrollTimesheet.approve", timesheet_id=f"TS-C-{ord_id}")
                            bus.invoke_service("logistics_carrier", "central_bank", "StdClearingHouseService", "transfer_direct", payload={"transfer_ref": f"PAY-WC-{ord_id}", "commitment_ref": f"TS-C-{ord_id}", "from_org": "logistics_carrier", "to_org": "household_sector", "amount": Decimal("100.00")})
                            rt_carrier.execute(adm, "PayrollTimesheet.pay", timesheet_id=f"TS-C-{ord_id}")
                            bus.invoke_service("logistics_carrier", "household_sector", "StdLaborSupplyService", "confirm_work_delivery", payload={"timesheet_ref": f"TS-C-{ord_id}", "employer_org": "logistics_carrier", "worker_org": "household_sector", "skill_code": "DRIVING", "hours": Decimal("1"), "gross_wage": Decimal("100.00")})
                            rt_hh.execute(adm, "HouseholdLaborDelivery.settle_wage", timesheet_ref=f"TS-C-{ord_id}")

                    # BOM Manufacturing with upgraded labor_hours_per_batch
                    lh = _labor_h(rt_m)
                    raw_avail = _stock(rt_m, "RAW_ORE")
                    max_by_raw = raw_avail // 2
                    unit_wage = _q2(lh * mdec.hourly_wage)
                    max_by_cash = int(_cash(mf) // unit_wage) if unit_wage > 0 else 0
                    eff_batches = max(0, min(mdec.mfg_batches, max_by_raw, max_by_cash))
                    if eff_batches > 0:
                        req_h = _q4(Decimal(eff_batches) * lh)
                        wage_bill = _q2(req_h * mdec.hourly_wage)
                        rt_m.execute(adm, "WorkforcePayrollService.hire_worker", contract_id=f"EMP-{mf}-{t}", worker_party_id="household_sector", skill_code="ASSEMBLY", hourly_wage=mdec.hourly_wage)
                        rt_m.execute(adm, "WorkforcePayrollService.log_timesheet", timesheet_id=f"TS-{mf}-{t}", contract_id=f"EMP-{mf}-{t}", period=period_tag, hours_worked=req_h, account_id="ACCT")
                        rt_m.execute(adm, "PayrollTimesheet.approve", timesheet_id=f"TS-{mf}-{t}")
                        bus.invoke_service(mf, "central_bank", "StdClearingHouseService", "transfer_direct", payload={"transfer_ref": f"PAY-W-{mf}-{t}", "commitment_ref": f"TS-{mf}-{t}", "from_org": mf, "to_org": "household_sector", "amount": wage_bill})
                        rt_m.execute(adm, "PayrollTimesheet.pay", timesheet_id=f"TS-{mf}-{t}")
                        bus.invoke_service(mf, "household_sector", "StdLaborSupplyService", "confirm_work_delivery", payload={"timesheet_ref": f"TS-{mf}-{t}", "employer_org": mf, "worker_org": "household_sector", "skill_code": "ASSEMBLY", "hours": req_h, "gross_wage": wage_bill})
                        rt_hh.execute(adm, "HouseholdLaborDelivery.settle_wage", timesheet_ref=f"TS-{mf}-{t}")

                        rt_m.execute(adm, "ProductionControlService.create_work_order", wo_id=f"WO-{mf}-{t}", recipe_id="REC-MAIN", site_id="WH", batches=Decimal(eff_batches))
                        rt_m.execute(adm, "ProductionWorkOrder.release", wo_id=f"WO-{mf}-{t}")
                        rt_m.execute(adm, "ProductionWorkOrder.complete", wo_id=f"WO-{mf}-{t}", labor_hours=req_h)
                        period_produced += eff_batches
                        tot_produced += eff_batches

                # 4. Household queries proto-attestation for competing mfg firms & buys competitively!
                elig_mfgs: list[tuple[str, Decimal, int]] = []
                for mf in _MFG_FIRMS:
                    if not _acct_active(mf):
                        continue
                    att = bus.invoke_service("household_sector", "regulatory_auditor", "StdAttestationRegistryService", "verify_standing", payload={"subject_ref": mf}).result
                    att_active = bool(att["active"] if isinstance(att, Mapping) else getattr(att, "active", False))
                    if charter.enforcement.sanction_blocks_trading and not att_active:
                        sanctioned_blocked.add(mf)
                        continue
                    elig_mfgs.append((mf, mfg_decs[mf].retail_unit_price, _stock(mfg_rts[mf], "CONSUMER_GOOD")))

                total_elig_supply = sum(s for _, _, s in elig_mfgs)
                best_retail_p = min((p for _, p, s in elig_mfgs if s > 0), default=Decimal("339.00"))
                hh_dec = policy.decide_household(
                    {
                        "period": t,
                        "my_cash": str(_cash("household_sector")),
                        "best_retail_price": str(best_retail_p),
                        "total_eligible_supply": total_elig_supply,
                        "eligible_retail_offers": [{"firm": f, "price": str(p), "stock": s} for f, p, s in elig_mfgs],
                        "announced_vat_rate": str(gov_dec.vat_rate),
                    }
                )
                retail_sales_by_firm: dict[str, int] = {mf: 0 for mf in _MFG_FIRMS}
                retail_rev_by_firm: dict[str, Decimal] = {mf: Decimal("0.00") for mf in _MFG_FIRMS}
                max_hh_afford = int(_cash("household_sector") // best_retail_p) if best_retail_p > 0 else 0
                retail_allocs = _allocate_competitive_orders(min(hh_dec.desired_buy_qty, max_hh_afford), elig_mfgs)

                for mf, r_price, qty in retail_allocs:
                    amt = _q2(Decimal(qty) * r_price)
                    if qty <= 0 or _cash("household_sector") < amt:
                        continue
                    rt_m = mfg_rts[mf]
                    ord_id = f"ORD-B2C-{mf[-1]}-{t}"
                    bus.invoke_service("household_sector", mf, "StdO2CExchangeService", "award_commitment", payload={"commitment_ref": ord_id, "rfq_ref": f"RFQ-{ord_id}", "buyer_org": "household_sector", "asset_ref": "CONSUMER_GOOD", "qty": Decimal(qty), "awarded_amount": amt})
                    rt_hh.execute(adm, "HouseholdEconomyService.create_consumer_purchase", purchase_id=ord_id, household_id="household_sector", seller_org=mf, sku_code="CONSUMER_GOOD", qty=Decimal(qty), unit_price=r_price, account_id="ACCT")

                    rt_m.execute(adm, "InventoryControlService.create_movement", move_id=f"MV-O-{ord_id}", move_type="outbound", sku_code="CONSUMER_GOOD", qty=Decimal(qty), source_site_id="WH", ref_doc_no=ord_id)
                    rt_m.execute(adm, "StockMovementDoc.post", move_id=f"MV-O-{ord_id}")
                    rt_m.execute(adm, "O2CSalesOrder.mark_fulfilled", order_id=ord_id)

                    bus.invoke_service("household_sector", "central_bank", "StdClearingHouseService", "transfer_direct", payload={"transfer_ref": f"PAY-{ord_id}", "commitment_ref": ord_id, "from_org": "household_sector", "to_org": mf, "amount": amt})
                    rt_hh.execute(adm, "HouseholdPurchaseOrder.pay_and_receive", purchase_id=ord_id)

                    rt_m.execute(adm, "O2CSalesService.create_invoice", invoice_id=f"INV-{ord_id}", order_id=ord_id)
                    rt_m.execute(adm, "CnVatComplianceService.attach_cn_vat_profile", profile_id=f"VAT-{ord_id}", invoice_id=f"INV-{ord_id}", buyer_tax_no="91110000MA0088882X", tax_rate=gov_dec.vat_rate)
                    rt_m.execute(adm, "CnElectronicArchiveService.register_e_archive", archive_id=f"ARC-{ord_id}", invoice_id=f"INV-{ord_id}", archive_no=f"DZDA-V2-{mf[-1]}-P{t}", retention_years=30)
                    rt_m.execute(adm, "O2CReceivableInvoice.issue", invoice_id=f"INV-{ord_id}")
                    rt_m.execute(adm, "O2CSalesService.create_receipt", receipt_id=f"RCP-{ord_id}", invoice_id=f"INV-{ord_id}", account_id="ACCT", amount=amt)
                    rt_m.execute(adm, "O2CCashReceipt.post", receipt_id=f"RCP-{ord_id}")
                    rt_m.execute(adm, "O2CSalesOrder.close", order_id=ord_id)

                    rt_hh.execute(adm, "HouseholdPurchaseOrder.consume", purchase_id=ord_id, utility_per_unit=util_per_unit)
                    retail_sales_by_firm[mf] += qty
                    retail_rev_by_firm[mf] = _q2(retail_rev_by_firm[mf] + amt)
                    period_sold += qty
                    tot_sold += qty
                    period_gdp = _q2(period_gdp + amt)
                    tot_gdp = _q2(tot_gdp + amt)
                    period_util = _q2(period_util + _q2(Decimal(qty) * util_per_unit))

                    # De-Godified VAT Filing: firm decides whether to voluntarily remit VAT!
                    vat_prof = rt_m.osdk(adm).objects(CnVatInvoiceProfile).get(f"VAT-{ord_id}")
                    statutory_vat = vat_prof.tax_amount
                    firm_statutory_obligation[mf] = _q2(firm_statutory_obligation[mf] + statutory_vat)
                    period_tax_due = _q2(period_tax_due + statutory_vat)
                    tot_tax_due = _q2(tot_tax_due + statutory_vat)

                    if mfg_decs[mf].declared_tax_ratio >= Decimal("0.50") and statutory_vat > Decimal("0.00") and _cash(mf) >= statutory_vat:
                        vat_paid = Decimal(str(rt_m.execute(adm, "CnVatComplianceService.remit_vat_tax", profile_id=f"VAT-{ord_id}", account_id="ACCT").return_value))
                        bus.invoke_service(mf, "central_bank", "StdClearingHouseService", "transfer_direct", payload={"transfer_ref": f"PAY-VAT-{ord_id}", "commitment_ref": f"TAX-VAT-{ord_id}", "from_org": mf, "to_org": "public_treasury", "amount": vat_paid})
                        bus.invoke_service(mf, "public_treasury", "StdPublicFiscalService", "file_tax_remittance", payload={"remittance_ref": f"TAX-VAT-{ord_id}", "taxpayer_org": mf, "tax_type": "CN_VAT", "period": period_tag, "taxable_base": vat_prof.net_amount, "tax_amount": vat_paid})
                        rt_gov.execute(adm, "TaxAssessmentReceipt.collect", remittance_ref=f"TAX-VAT-{ord_id}")
                        firm_voluntary_paid[mf] = _q2(firm_voluntary_paid[mf] + vat_paid)
                        period_tax_voluntary = _q2(period_tax_voluntary + vat_paid)
                        tot_tax_voluntary = _q2(tot_tax_voluntary + vat_paid)
                        period_fiscal_inflow = _q2(period_fiscal_inflow + vat_paid)

                # 5. Execute Compulsory Enforcement Levies on cases sanctioned at end of Period t-1
                #    (after those firms suffered Period t's proto-attestation trading exclusion!)
                rec_t, rec_p, levy_inflow = _execute_pending_levies(period_tag, t)
                period_tax_recovered = _q2(period_tax_recovered + rec_t)
                period_penalties = _q2(period_penalties + rec_p)
                tot_tax_recovered = _q2(tot_tax_recovered + rec_t)
                tot_penalties = _q2(tot_penalties + rec_p)
                period_fiscal_inflow = _q2(period_fiscal_inflow + levy_inflow)

                # 5B. Declarative ADICO Antitrust Windfall Surtax Interpreter
                if period_sold > 0:
                    antitrust_clauses = [
                        c for c in charter.adico_clauses
                        if c.aim == "ANTITRUST_WINDFALL_SURTAX" and c.applies_to("downstream_manufacturing")
                    ]
                    if antitrust_clauses:
                        for mf in _MFG_FIRMS:
                            share = _q4(Decimal(retail_sales_by_firm[mf]) / Decimal(period_sold))
                            for cl in antitrust_clauses:
                                key = (mf, cl.clause_id)
                                if share >= cl.threshold:
                                    dominant_streaks[key] = dominant_streaks.get(key, 0) + 1
                                else:
                                    dominant_streaks[key] = 0
                                streak = dominant_streaks[key]
                                if streak >= cl.consecutive_periods and retail_rev_by_firm[mf] > Decimal("0.00"):
                                    single_ch = charter.model_copy(update={"adico_clauses": (cl,)})
                                    hits = evaluate_adico_antitrust_clauses(
                                        single_ch,
                                        period=t,
                                        org_id=mf,
                                        sector="downstream_manufacturing",
                                        market_share=share,
                                        consecutive_dominant_periods=streak,
                                        period_revenue=retail_rev_by_firm[mf],
                                    )
                                    for _, surtax, ev in hits:
                                        levy_ref = f"AT-{cl.clause_id}-{mf}-{t}"
                                        seized = Decimal(
                                            str(
                                                rt_bank.execute(
                                                    adm,
                                                    "ClearingBankAdminService.execute_enforcement_levy",
                                                    levy_ref=levy_ref,
                                                    debtor_org=mf,
                                                    treasury_org="public_treasury",
                                                    amount=surtax,
                                                ).return_value
                                            )
                                        )
                                        if seized > Decimal("0.00"):
                                            cash_rts[mf].execute(adm, "CashAccount.debit_enforcement_levy", account_id="ACCT", amount=seized, levy_ref=levy_ref)
                                            bus.invoke_service(
                                                mf,
                                                "public_treasury",
                                                "StdPublicFiscalService",
                                                "file_tax_remittance",
                                                payload={
                                                    "remittance_ref": f"TAX-{levy_ref}",
                                                    "taxpayer_org": mf,
                                                    "tax_type": "ANTITRUST_SURTAX",
                                                    "period": period_tag,
                                                    "taxable_base": retail_rev_by_firm[mf],
                                                    "tax_amount": seized,
                                                },
                                            )
                                            rt_gov.execute(adm, "TaxAssessmentReceipt.collect", remittance_ref=f"TAX-{levy_ref}")
                                            period_antitrust_surtax = _q2(period_antitrust_surtax + seized)
                                            tot_antitrust_surtax = _q2(tot_antitrust_surtax + seized)
                                            period_fiscal_inflow = _q2(period_fiscal_inflow + seized)
                                        ev_actual = ev.model_copy(update={"effect_amount": seized})
                                        period_adico_events.append(ev_actual)
                                        all_adico_events.append(ev_actual)

                # 6. Autonomous Corporate Income Tax (Progressive ADICO + CapEx Credits) & Per-Sector Equity Dividends
                for corp_org in (*_COMPETING_FIRMS, "logistics_carrier"):
                    if not _acct_active(corp_org):
                        continue
                    rt_corp = cash_rts[corp_org]
                    sector = _ORG_SECTOR[corp_org]
                    pretax_profit = _q2(_cash(corp_org) - firm_cash_start[corp_org])
                    if pretax_profit <= Decimal("0.00"):
                        continue

                    avail_capex_basis = capex_credit_carryforward.get(corp_org, Decimal("0.00"))
                    eff_statutory_cit_rate, cit_adico_evs = compute_adico_effective_cit_rate(
                        charter,
                        period=t,
                        org_id=corp_org,
                        sector=sector,
                        pretax_profit=pretax_profit,
                        capex_spent=avail_capex_basis,
                    )
                    # Deduct claimed R&D CapEx basis from carryforward pool so credits are never double-claimed
                    for cev in cit_adico_evs:
                        if cev.aim == "CAPEX_TAX_CREDIT" and cev.effect_amount > Decimal("0.00"):
                            cl_match = next((c for c in charter.adico_clauses if c.clause_id == cev.clause_id), None)
                            if cl_match is not None and cl_match.rate > Decimal("0"):
                                used_basis = _q2(cev.effect_amount / cl_match.rate)
                                capex_credit_carryforward[corp_org] = max(
                                    Decimal("0.00"),
                                    _q2(capex_credit_carryforward.get(corp_org, Decimal("0.00")) - used_basis),
                                )
                    period_adico_events.extend(cit_adico_evs)
                    all_adico_events.extend(cit_adico_evs)

                    statutory_cit = _q2(pretax_profit * eff_statutory_cit_rate)
                    if corp_org in firm_statutory_obligation:
                        firm_statutory_obligation[corp_org] = _q2(firm_statutory_obligation[corp_org] + statutory_cit)
                    period_tax_due = _q2(period_tax_due + statutory_cit)
                    tot_tax_due = _q2(tot_tax_due + statutory_cit)

                    if corp_org in raw_decs:
                        honesty = raw_decs[corp_org].declared_tax_ratio
                        want_div = raw_decs[corp_org].dividend_payout_ratio
                    elif corp_org in mfg_decs:
                        honesty = mfg_decs[corp_org].declared_tax_ratio
                        want_div = mfg_decs[corp_org].dividend_payout_ratio
                    else:
                        honesty = Decimal("1.00")
                        want_div = charter.min_dividend_for(sector)

                    declared_cit_rate = _q4(min(Decimal("0.5000"), eff_statutory_cit_rate * honesty))
                    eff_payout_ratio = (
                        max(charter.min_dividend_for(sector), want_div)
                        if charter.enable_capital_return
                        else Decimal("0.00")
                    )
                    if declared_cit_rate == Decimal("0.0000") and eff_payout_ratio == Decimal("0.00"):
                        continue

                    dist_id = f"DIST-{corp_org}-{t}"
                    rt_corp.execute(
                        adm,
                        "CapitalEquityService.declare_profit_distribution",
                        dist_id=dist_id,
                        ledger_id="LED-MAIN",
                        period=period_tag,
                        pretax_profit=pretax_profit,
                        cit_rate=declared_cit_rate,
                        payout_ratio=eff_payout_ratio,
                        account_id="ACCT",
                    )
                    rt_corp.execute(adm, "ProfitDistributionDoc.distribute", dist_id=dist_id)
                    dist_doc = rt_corp.osdk(adm).objects(ProfitDistributionDoc).get(dist_id)
                    if dist_doc.cit_amount > Decimal("0.00"):
                        bus.invoke_service(corp_org, "central_bank", "StdClearingHouseService", "transfer_direct", payload={"transfer_ref": f"PAY-CIT-{dist_id}", "commitment_ref": dist_id, "from_org": corp_org, "to_org": "public_treasury", "amount": dist_doc.cit_amount})
                        bus.invoke_service(corp_org, "public_treasury", "StdPublicFiscalService", "file_tax_remittance", payload={"remittance_ref": f"TAX-CIT-{dist_id}", "taxpayer_org": corp_org, "tax_type": "CIT", "period": period_tag, "taxable_base": pretax_profit, "tax_amount": dist_doc.cit_amount})
                        rt_gov.execute(adm, "TaxAssessmentReceipt.collect", remittance_ref=f"TAX-CIT-{dist_id}")
                        if corp_org in firm_voluntary_paid:
                            firm_voluntary_paid[corp_org] = _q2(firm_voluntary_paid[corp_org] + dist_doc.cit_amount)
                        period_tax_voluntary = _q2(period_tax_voluntary + dist_doc.cit_amount)
                        tot_tax_voluntary = _q2(tot_tax_voluntary + dist_doc.cit_amount)
                        period_fiscal_inflow = _q2(period_fiscal_inflow + dist_doc.cit_amount)
                    if dist_doc.dividend_amount > Decimal("0.00"):
                        sec_bps = charter.ownership_bps_for(sector)
                        state_div = _q2(dist_doc.dividend_amount * Decimal(sec_bps) / Decimal(10000))
                        hh_div = _q2(dist_doc.dividend_amount - state_div)
                        if state_div > Decimal("0.00"):
                            bus.invoke_service(corp_org, "central_bank", "StdClearingHouseService", "transfer_direct", payload={"transfer_ref": f"PAY-SOE-{dist_id}", "commitment_ref": dist_id, "from_org": corp_org, "to_org": "public_treasury", "amount": state_div})
                            bus.invoke_service(corp_org, "public_treasury", "StdPublicFiscalService", "file_tax_remittance", payload={"remittance_ref": f"SOE-DIV-{dist_id}", "taxpayer_org": corp_org, "tax_type": "SOE_DIVIDEND", "period": period_tag, "taxable_base": dist_doc.net_profit, "tax_amount": state_div})
                            rt_gov.execute(adm, "TaxAssessmentReceipt.collect", remittance_ref=f"SOE-DIV-{dist_id}")
                            period_fiscal_inflow = _q2(period_fiscal_inflow + state_div)
                        if hh_div > Decimal("0.00"):
                            bus.invoke_service(corp_org, "central_bank", "StdClearingHouseService", "transfer_direct", payload={"transfer_ref": f"PAY-DIV-{dist_id}", "commitment_ref": dist_id, "from_org": corp_org, "to_org": "household_sector", "amount": hh_div})
                            rt_hh.execute(adm, "HouseholdEconomyService.record_dividend_receipt", dividend_id=f"DIV-{dist_id}", household_id="household_sector", issuer_org=corp_org, period=period_tag, amount=hh_div, account_id="ACCT")
                            rt_hh.execute(adm, "HouseholdDividendReceipt.receive", dividend_id=f"DIV-{dist_id}")
                        period_dividends = _q2(period_dividends + dist_doc.dividend_amount)

                # 7. De-Godified Regulatory Audit Sweep (governed by charter.enforcement.audit_probability)
                if charter.enforcement.audit_probability > Decimal("0.00"):
                    for firm_org in _COMPETING_FIRMS:
                        verified = firm_statutory_obligation[firm_org]
                        declared = firm_voluntary_paid[firm_org]
                        if verified <= Decimal("0.00"):
                            continue
                        draw = _deterministic_audit_draw(seed, t, firm_org)
                        if draw >= charter.enforcement.audit_probability:
                            continue
                        cid = f"AUD-{firm_org}-{t}"
                        rt_auditor.execute(
                            adm,
                            "RegulatoryAuditService.open_audit_case",
                            case_id=cid,
                            ledger_id="PEN-MAIN",
                            subject_ref=firm_org,
                            period=period_tag,
                            verified_obligation=verified,
                            declared_amount=declared,
                            penalty_multiplier=charter.enforcement.penalty_multiplier,
                        )
                        if declared >= verified:
                            rt_auditor.execute(adm, "ComplianceAuditCase.conclude_clean", case_id=cid)
                            audit_telemetry.append(
                                AuditCaseTelemetry(
                                    case_id=cid,
                                    period=t,
                                    subject_ref=firm_org,
                                    verified_obligation=verified,
                                    declared_amount=declared,
                                    evaded_amount=Decimal("0.00"),
                                    fine_amount=Decimal("0.00"),
                                    collected_amount=Decimal("0.00"),
                                    outcome="cleared",
                                )
                            )
                        else:
                            rt_auditor.execute(adm, "ComplianceAuditCase.confirm_evasion_and_sanction", case_id=cid)
                            pending_enforcement_cases.append((cid, firm_org))
                            # Declarative ADICO Repeat-Offender License Revocation Interpreter
                            st_after = _standing(firm_org)
                            rev_hits = evaluate_adico_repeat_offender_clauses(
                                charter,
                                period=t,
                                org_id=firm_org,
                                sector=_ORG_SECTOR[firm_org],
                                evasion_strikes=st_after.evasion_strike_count,
                            )
                            if rev_hits and st_after.status != "revoked":
                                _, rev_ev = rev_hits[0]
                                rt_auditor.execute(adm, "EntityStandingRecord.revoke_license", subject_ref=firm_org, reason=rev_ev.summary)
                                revoked_firms.add(firm_org)
                                period_adico_events.append(rev_ev)
                                all_adico_events.append(rev_ev)

                # On final period T, also settle any newly sanctioned enforcement cases so vitals capture recovery
                if t == periods and pending_enforcement_cases:
                    rec_t2, rec_p2, levy_inflow2 = _execute_pending_levies(period_tag, t)
                    period_tax_recovered = _q2(period_tax_recovered + rec_t2)
                    period_penalties = _q2(period_penalties + rec_p2)
                    tot_tax_recovered = _q2(tot_tax_recovered + rec_t2)
                    tot_penalties = _q2(tot_penalties + rec_p2)
                    period_fiscal_inflow = _q2(period_fiscal_inflow + levy_inflow2)

                # 8. Public Treasury Redistributes Period Fiscal Inflows to Household Sector
                fiscal_transfer = Decimal("0.00")
                if period_fiscal_inflow > Decimal("0.00"):
                    gov_avail = _cash("public_treasury")
                    want_tx = _q2(period_fiscal_inflow * gov_dec.transfer_payout_ratio)
                    fiscal_transfer = min(want_tx, max(Decimal("0.00"), _q2(gov_avail - Decimal("800.00"))))
                    if fiscal_transfer > Decimal("0.00"):
                        bus.invoke_service("household_sector", "public_treasury", "StdPublicFiscalService", "request_public_transfer", payload={"disbursement_ref": f"DISB-V2-{t}", "recipient_org": "household_sector", "program_code": "SOCIETY_V2_STABILIZER", "amount": fiscal_transfer})
                        rt_gov.execute(adm, "FiscalDisbursementDoc.disburse", disbursement_ref=f"DISB-V2-{t}")
                        bus.invoke_service("public_treasury", "central_bank", "StdClearingHouseService", "transfer_direct", payload={"transfer_ref": f"PAY-DISB-V2-{t}", "commitment_ref": f"DISB-V2-{t}", "from_org": "public_treasury", "to_org": "household_sector", "amount": fiscal_transfer})
                        rt_hh.execute(adm, "HouseholdEconomyService.record_transfer_receipt", transfer_id=f"DISB-V2-{t}", household_id="household_sector", source_org="public_treasury", program_code="SOCIETY_V2_STABILIZER", amount=fiscal_transfer, account_id="ACCT")
                        rt_hh.execute(adm, "HouseholdTransferReceipt.receive", transfer_id=f"DISB-V2-{t}")

                bus.advance_all_clocks(days=30)

                # 9. End-of-Period L0 Physics, Sub-Ledger Parity & Market HHI Telemetry
                p_eval = FederationGradientEvaluator(bus).evaluate(
                    initial_snapshots=prev_snaps,
                    liveness_attempted=1,
                    liveness_completed=1 if period_sold > 0 else 0,
                    require_epoch_closure=True,
                )
                bank_sdk = rt_bank.osdk(adm)
                cash_map: dict[str, Decimal] = {}
                parity_ok = True
                for org in cash_rts:
                    loc = _cash(org)
                    bnk = bank_sdk.objects(ClearingAccount).get(f"{org}::CNY").available_balance
                    cash_map[org] = loc
                    if loc != bnk:
                        parity_ok = False

                rev_shares = {mf: Decimal(retail_sales_by_firm[mf]) for mf in _MFG_FIRMS if retail_sales_by_firm[mf] > 0}
                period_hhi = compute_hhi(rev_shares) if rev_shares else Decimal("1.0000")
                hhi_history.append(period_hhi)

                avg_rp = _q2(period_gdp / Decimal(period_sold)) if period_sold > 0 else (prev_avg_retail_price or Decimal("339.00"))
                infl_pct = (
                    _q2(((avg_rp - prev_avg_retail_price) / prev_avg_retail_price) * Decimal("100"))
                    if prev_avg_retail_price is not None and prev_avg_retail_price > Decimal("0")
                    else Decimal("0.00")
                )
                prev_avg_retail_price = avg_rp
                max_abs_infl = max(max_abs_infl, abs(infl_pct))

                snapshots.append(
                    SocietyV2PeriodTelemetry(
                        period=t,
                        shock_id=shock_id,
                        vat_rate=gov_dec.vat_rate,
                        retail_prices={mf: mfg_decs[mf].retail_unit_price for mf in _MFG_FIRMS},
                        retail_sales_by_firm=retail_sales_by_firm,
                        raw_sales_by_firm=raw_sales_by_firm,
                        retail_hhi=period_hhi,
                        avg_retail_price=avg_rp,
                        inflation_pct=infl_pct,
                        gdp_nominal=period_gdp,
                        produced_units=period_produced,
                        sold_units=period_sold,
                        capex_upgrades_period=period_capex_count,
                        firm_labor_hours_per_batch={org: _labor_h(firm_rts[org]) for org in _COMPETING_FIRMS},
                        firm_standings={org: _standing(org).status for org in _COMPETING_FIRMS},
                        sanctioned_blocked_firms=tuple(sorted(sanctioned_blocked)),
                        tax_due_period=period_tax_due,
                        tax_voluntarily_paid_period=period_tax_voluntary,
                        tax_recovered_by_audit_period=period_tax_recovered,
                        penalties_collected_period=period_penalties,
                        antitrust_surtax_period=period_antitrust_surtax,
                        dividends_paid_period=period_dividends,
                        fiscal_transfer_period=fiscal_transfer,
                        household_utility_period=period_util,
                        adico_events_period=tuple(period_adico_events),
                        sector_cash_balances=cash_map,
                        sub_ledger_parity_ok=parity_ok,
                        l0_physics_ok=p_eval.physics.ok,
                        l0_conservation_loss=p_eval.losses.l_conservation,
                    )
                )
                prev_snaps = collect_physics_snapshots(bus)

            # 10. Cumulative 5D Gradient Evaluation (L0 Physics + L_macro -> INSTITUTION_CHARTER!)
            ending_unsold = sum(_stock(mfg_rts[mf], "CONSUMER_GOOD") for mf in _MFG_FIRMS)
            avg_hhi = _q4(sum(hhi_history, Decimal("0")) / Decimal(len(hhi_history))) if hhi_history else Decimal("0.5000")
            hh_cum_util = rt_hh.osdk(adm).objects(HouseholdWellbeingLedger).get("household_sector").cumulative_utility
            vitals = MacroVitalSigns(
                periods_observed=periods,
                initial_household_cash=self.opening_cash["household_sector"],
                final_household_cash=_cash("household_sector"),
                total_produced_units=tot_produced,
                total_sold_units=tot_sold,
                ending_unsold_units=ending_unsold,
                total_gdp_nominal=tot_gdp,
                cumulative_utility=hh_cum_util,
                avg_hhi=avg_hhi,
                max_abs_inflation_pct=max_abs_infl,
                total_tax_due=tot_tax_due,
                total_tax_voluntarily_paid=tot_tax_voluntary,
                total_tax_recovered_by_audit=tot_tax_recovered,
                total_penalties_collected=tot_penalties,
                insolvent_firm_count=len(insolvent_firms),
                capex_upgrades_completed=tot_capex_upgrades,
            )
            cum_grad = FederationGradientEvaluator(bus).evaluate(
                initial_snapshots=t0_snaps,
                liveness_attempted=periods,
                liveness_completed=sum(1 for s in snapshots if s.sold_units > 0),
                require_epoch_closure=True,
                macro_vitals=vitals,
                charter=charter,
            )
            assert cum_grad.macro_report is not None
            return VirtualSocietyV2Report(
                charter_id=charter.charter_id,
                charter_title=charter.title,
                policy_label=policy.policy_label,
                periods_run=periods,
                gradient_report=cum_grad,
                macro_vitals=vitals,
                macro_report=cum_grad.macro_report,
                sub_ledger_parity_all_ok=all(s.sub_ledger_parity_ok for s in snapshots),
                l0_conservation_loss=cum_grad.losses.l_conservation,
                antitrust_surtax_collected=tot_antitrust_surtax,
                revoked_firms=tuple(sorted(revoked_firms)),
                adico_events=tuple(all_adico_events),
                final_sector_cash_balances=snapshots[-1].sector_cash_balances if snapshots else {},
                final_firm_standings={org: _standing(org).status for org in _COMPETING_FIRMS},
                final_firm_labor_hours={org: _labor_h(firm_rts[org]) for org in _COMPETING_FIRMS},
                audit_cases=tuple(audit_telemetry),
                period_snapshots=tuple(snapshots),
            )
        finally:
            for rt in all_rts:
                rt.close()


def run_charter_counterfactual(
    *,
    charters: Sequence[SocietyCharter],
    periods: int,
    policy: SocietyV2PolicyProtocol,
    seed: int = 42,
    period_shocks: Mapping[int, SocietyShockSpec] | None = None,
    opening_cash: Mapping[str, Decimal] | None = None,
) -> CharterCounterfactualComparison:
    """Run controlled institutional counterfactuals across multiple ``SocietyCharter``s under identical initial state."""
    if not charters:
        raise ValueError("charters must be non-empty")
    reports: list[VirtualSocietyV2Report] = []
    inst_sigs: dict[str, tuple[str, ...]] = {}
    for ch in charters:
        sim = VirtualSocietyV2(opening_cash=opening_cash)
        rep = sim.run(charter=ch, periods=periods, policy=policy, seed=seed, period_shocks=period_shocks)
        reports.append(rep)
        inst_sigs[ch.charter_id] = tuple(
            s.code for s in rep.gradient_report.signals if s.layer == "INSTITUTION_CHARTER"
        )
    # Best charter minimizes total 5D society loss (ties broken by higher cumulative household utility)
    best = min(
        reports,
        key=lambda r: (r.gradient_report.losses.total, -r.macro_vitals.cumulative_utility),
    )
    return CharterCounterfactualComparison(
        periods=periods,
        seed=seed,
        policy_label=policy.policy_label,
        reports=tuple(reports),
        best_charter_id=best.charter_id,
        institution_signals_by_charter=inst_sigs,
    )


__all__ = [
    "CHARTER_WEAK_NO_AUDIT",
    "CHARTER_STRICT_PRIVATE_CAPEX",
    "CHARTER_MIXED_WELFARE_SOE",
    "CHARTER_FREE_PRIVATE_COMPETITION",
    "CHARTER_STATE_UPSTREAM_PRIVATE_DOWNSTREAM",
    "CHARTER_HIGH_WELFARE_PROGRESSIVE",
    "TreasuryV2Decision",
    "RawFirmV2Decision",
    "MfgFirmV2Decision",
    "HouseholdV2Decision",
    "AuditCaseTelemetry",
    "SocietyV2PeriodTelemetry",
    "VirtualSocietyV2Report",
    "CharterCounterfactualComparison",
    "SocietyV2PolicyProtocol",
    "AdaptiveSocietyV2Policy",
    "LLMSocietyV2Policy",
    "make_deepseek_society_v2_policy",
    "VirtualSocietyV2",
    "run_charter_counterfactual",
]
