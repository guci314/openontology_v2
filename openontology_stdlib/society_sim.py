"""Dynamic Multi-Period MVCS Virtual Society Simulator (Optional Runtime Module).

Intentionally NOT imported by ``openontology_stdlib/__init__.py`` so the standard library
remains 100% pure PIM (zero ``sqlalchemy`` / zero ``openontology.runtime`` on import).

Mounts autonomous decision-making actors (``deepseek-flash`` LLM or deterministic
rule-based policies) onto the 6-node closed-loop society composed strictly from unmodified
``openontology_stdlib`` packs:
1. ``central_bank``      -- ``clearing_bank`` (authoritative double-entry clearing & escrow)
2. ``raw_producer``      -- ``production_bom + order_to_cash + workforce_payroll``
3. ``manufacturer``      -- ``procure_to_pay + production_bom + order_to_cash + workforce_payroll + cn_vat_invoicing + cn_e_archive``
4. ``logistics_carrier`` -- ``inventory_ledger + order_to_cash + workforce_payroll``
5. ``household_sector``  -- ``household_economy``
6. ``public_treasury``   -- ``public_treasury``

Every period executes real governed transactions across all 6 ``OntologyRuntime`` instances
and verifies L0 Cash Conservation, L0 Input-Output Physical Conservation, L0 Bilateral
Commitment Closure, and Cross-Node Sub-Ledger Parity to exact ``0.00`` drift.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Callable, Mapping, Protocol, Sequence

from pydantic import BaseModel, ConfigDict, Field

from openontology import Actor
from openontology.federation import (
    PROTO_CLEARING_V1,
    PROTO_CUSTODY_V1,
    PROTO_EXCHANGE_V1,
    PROTO_FISCAL_V1,
    PROTO_LABOR_V1,
    AssetQuantityTerm,
    BilateralCommitmentView,
    CashPosition,
    CustodyRecord,
    FederationGradientEvaluator,
    FederationNode,
    FederationPhysicsReport,
    FederationTrustPolicy,
    InProcessFederationBus,
    LLMCaller,
    NodePhysicsSnapshot,
    PhysicalLossCertificate,
    PhysicalTransformationCertificate,
    collect_physics_snapshots,
    make_openai_compatible_caller,
)
from openontology.primitives import Money
from openontology.runtime import OntologyRuntime
from . import clearing_bank, compose_ontology, household_economy, public_treasury
from .l1 import (
    CashAccount,
    ClearingAccount,
    CustodyHandoffOrder,
    EmploymentContract,
    HouseholdPurchaseOrder,
    HouseholdWellbeingLedger,
    O2CSalesOrder,
    P2PPurchaseLineInput,
    P2PPurchaseOrder,
    ProductionWorkOrder,
    ProfitDistributionDoc,
    SiteStockBalance,
)
from .l2 import CnVatInvoiceProfile

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)
_VALID_VAT_RATES = (Decimal("0.06"), Decimal("0.09"), Decimal("0.13"))


def _q2(val: Decimal | int | float | str) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _clamp_decimal(val: Any, lo: Decimal, hi: Decimal, default: Decimal) -> Decimal:
    try:
        d = _q2(val)
    except Exception:
        return default
    if d < lo:
        return lo
    if d > hi:
        return hi
    return d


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


# =====================================================================
# Typed Period Shocks, Sector Decisions & Macro Telemetry Models
# =====================================================================
class SocietyShockSpec(BaseModel):
    """Exogenous real-world macro/operational shock injected into a virtual society period."""

    model_config = ConfigDict(frozen=True)

    shock_id: str
    headline: str
    transit_damaged_qty: int = 0
    utility_per_unit: Decimal = Decimal("10.00")
    freight_fee_override: Decimal | None = None


class InstitutionalRegimeSpec(BaseModel):
    """Macro institutional design parameters (profit taxation & equity dividend return)."""

    model_config = ConfigDict(frozen=True)

    regime_id: str = "no_capital_return"
    enable_capital_return: bool = False
    cit_rate: Decimal = Decimal("0.20")
    dividend_payout_ratio: Decimal = Decimal("0.60")
    state_ownership_bps: int = 0  # 0 = 100% private household equity; 10000 = 100% SOE; 5000 = mixed


class TreasuryDecision(BaseModel):
    """Autonomous fiscal policy decision for one period."""

    model_config = ConfigDict(frozen=True)

    vat_rate: Decimal = Decimal("0.13")
    transfer_payout_ratio: Decimal = Decimal("1.00")
    rationale: str = ""


class RawProducerDecision(BaseModel):
    """Autonomous upstream raw-material producer decision for one period."""

    model_config = ConfigDict(frozen=True)

    extraction_batches: int = 10  # 1 batch = 1h labor -> 2 RAW_ORE
    raw_unit_price: Decimal = Decimal("80.00")
    hourly_wage: Decimal = Decimal("160.00")
    rationale: str = ""


class ManufacturerDecision(BaseModel):
    """Autonomous downstream manufacturer decision for one period."""

    model_config = ConfigDict(frozen=True)

    raw_order_qty: int = 20
    mfg_batches: int = 10  # 1 batch = 2 RAW_ORE + 1h labor -> 1 CONSUMER_GOOD
    retail_unit_price: Decimal = Decimal("339.00")
    hourly_wage: Decimal = Decimal("110.00")
    rationale: str = ""


class HouseholdDecision(BaseModel):
    """Autonomous household consumption decision for one period."""

    model_config = ConfigDict(frozen=True)

    desired_buy_qty: int = 10
    rationale: str = ""


class SocietyPeriodDecisionBundle(BaseModel):
    """All four autonomous sector decisions captured for one period."""

    model_config = ConfigDict(frozen=True)

    treasury: TreasuryDecision
    raw_producer: RawProducerDecision
    manufacturer: ManufacturerDecision
    household: HouseholdDecision


class SocietyPeriodTelemetry(BaseModel):
    """Verified macroeconomic, balance-sheet, and L0 physics telemetry for one period."""

    model_config = ConfigDict(frozen=True)

    period: int
    shock_id: str = ""
    shock_headline: str = ""
    vat_rate: Decimal
    transfer_payout_ratio: Decimal
    raw_extracted_qty: int
    raw_traded_qty: int
    transit_damaged_qty: int
    raw_unit_price: Decimal
    mfg_produced_qty: int
    retail_unit_price: Decimal
    retail_sold_qty: int
    inflation_pct: Decimal
    gdp_nominal: Decimal
    total_labor_hours: Decimal
    total_wages_paid: Decimal
    vat_collected: Decimal
    cit_collected: Decimal = Decimal("0.00")
    dividends_paid: Decimal = Decimal("0.00")
    fiscal_transfer: Decimal
    household_utility_period: Decimal
    household_utility_cumulative: Decimal
    ending_inventories: dict[str, int] = Field(default_factory=dict)
    sector_cash_balances: dict[str, Decimal] = Field(default_factory=dict)
    sub_ledger_parity_ok: bool = True
    l0_physics_ok: bool = True
    l0_conservation_loss: Decimal = Decimal("0")
    decisions: SocietyPeriodDecisionBundle


class DynamicSocietyReport(BaseModel):
    """Full multi-period macroeconomic trajectory & cumulative L0 conservation proof."""

    model_config = ConfigDict(frozen=True)

    periods_run: int
    policy_label: str
    regime_id: str = "no_capital_return"
    overall_verdict: str
    cumulative_physics: FederationPhysicsReport
    cumulative_conservation_loss: Decimal
    total_gdp_nominal: Decimal
    total_real_units_consumed: int
    total_labor_hours: Decimal
    total_wages_paid: Decimal
    total_vat_collected: Decimal
    total_cit_collected: Decimal = Decimal("0.00")
    total_dividends_paid: Decimal = Decimal("0.00")
    total_fiscal_transfers: Decimal
    final_household_utility: Decimal
    final_sector_cash_balances: dict[str, Decimal] = Field(default_factory=dict)
    period_snapshots: tuple[SocietyPeriodTelemetry, ...] = ()


# =====================================================================
# Pluggable Sector Policy Protocol (Deterministic Baseline & DeepSeek LLM)
# =====================================================================
class SocietyPolicyProtocol(Protocol):
    """Black-box policy interface for the 4 autonomous sectors (strict Epistemic Boundary)."""

    policy_label: str

    def decide_treasury(self, obs: Mapping[str, Any]) -> TreasuryDecision: ...
    def decide_raw_producer(self, obs: Mapping[str, Any]) -> RawProducerDecision: ...
    def decide_manufacturer(self, obs: Mapping[str, Any]) -> ManufacturerDecision: ...
    def decide_household(self, obs: Mapping[str, Any]) -> HouseholdDecision: ...


class RuleBasedMacroPolicy:
    """Zero-token deterministic adaptive macro policy for offline verification & baseline comparison."""

    policy_label = "deterministic_adaptive_v1"

    def decide_treasury(self, obs: Mapping[str, Any]) -> TreasuryDecision:
        shock = str(obs.get("shock_id") or "")
        cash = Decimal(str(obs.get("my_cash", "2000")))
        last_sold = int(obs.get("last_retail_sold_qty", 10))
        if shock or last_sold < 9:
            # Counter-cyclical tax relief (13% -> 9%) + fiscal stimulus (120% payout) when shock hits
            return TreasuryDecision(
                vat_rate=Decimal("0.09"),
                transfer_payout_ratio=Decimal("1.25") if cash >= Decimal("1200") else Decimal("0.90"),
                rationale="检测到外部供给或需求冲击，逆周期下调增值税率至 9% 并适度扩大民生转移支付托底消费。",
            )
        if cash < Decimal("1800"):
            return TreasuryDecision(
                vat_rate=Decimal("0.13"),
                transfer_payout_ratio=Decimal("0.85"),
                rationale="经济恢复平稳，恢复 13% 标准税率并小幅补充国库安全准备金。",
            )
        return TreasuryDecision(
            vat_rate=Decimal("0.13"),
            transfer_payout_ratio=Decimal("1.00"),
            rationale="宏观供需均衡，维持 13% 标准增值税率与收支平衡民生拨付。",
        )

    def decide_raw_producer(self, obs: Mapping[str, Any]) -> RawProducerDecision:
        stock = int(obs.get("my_raw_stock", 0))
        shock = str(obs.get("shock_id") or "")
        target_supply = 22 if shock else 20
        need = max(4, target_supply - stock)
        batches = _clamp_int((need + 1) // 2, 4, 15, 10)
        price = Decimal("86.00") if shock else (Decimal("76.00") if stock >= 6 else Decimal("80.00"))
        wage = Decimal("155.00") if stock >= 6 else Decimal("160.00")
        return RawProducerDecision(
            extraction_batches=batches,
            raw_unit_price=price,
            hourly_wage=wage,
            rationale=f"当前矿石库存 {stock}，按目标供给排产 {batches} 批次并动态调整出厂报价 {price}。",
        )

    def decide_manufacturer(self, obs: Mapping[str, Any]) -> ManufacturerDecision:
        raw_stock = int(obs.get("my_raw_stock", 0))
        fg_stock = int(obs.get("my_finished_stock", 0))
        raw_p = Decimal(str(obs.get("quoted_raw_price", "80.00")))
        vat_r = Decimal(str(obs.get("announced_vat_rate", "0.13")))
        freight = Decimal(str(obs.get("quoted_freight_fee", "300.00")))
        target_fg = max(4, 10 - fg_stock)
        raw_need = max(0, target_fg * 2 - raw_stock)
        # Cost-plus pricing with VAT pass-through
        unit_net_cost = raw_p * Decimal("2") + Decimal("110.00") + _q2(freight / Decimal(max(target_fg, 1)))
        retail_p = _clamp_decimal(unit_net_cost * (Decimal("1") + vat_r), Decimal("260.00"), Decimal("460.00"), Decimal("339.00"))
        return ManufacturerDecision(
            raw_order_qty=_clamp_int(raw_need, 6, 30, 20),
            mfg_batches=_clamp_int(target_fg, 4, 15, 10),
            retail_unit_price=retail_p,
            hourly_wage=Decimal("110.00"),
            rationale=f"结合原料价 {raw_p}、增值税率 {vat_r} 及成品库存 {fg_stock}，定产 {target_fg} 台并定价 {retail_p}。",
        )

    def decide_household(self, obs: Mapping[str, Any]) -> HouseholdDecision:
        cash = Decimal(str(obs.get("my_cash", "7000")))
        price = Decimal(str(obs.get("retail_unit_price", "339.00")))
        avail = int(obs.get("available_supply", 10))
        reserve = Decimal("3000.00")
        affordable = int((cash - reserve) // price) if cash > reserve and price > 0 else 0
        # Price-elastic normal demand around 10 units/period
        demand = 10 if price <= Decimal("350.00") else (8 if price <= Decimal("400.00") else 6)
        qty = max(1, min(demand, avail, max(1, affordable))) if avail > 0 else 0
        return HouseholdDecision(
            desired_buy_qty=qty,
            rationale=f"当前现金 {cash}、零售价 {price}、可供货 {avail}，在保留预防性储蓄前提下理性消费 {qty} 台。",
        )


class LLMSocietyPolicy:
    """Autonomous LLM policy driving all 4 sectors under strict Black-Box Epistemic Isolation.

    Each sector receives ONLY its own balance sheet/inventory and public market signals —
    NEVER peer private balance sheets or hidden runtime internals. Malformed or out-of-range
    outputs gracefully fall back to safe bounded defaults while preserving real LLM reasoning.
    """

    def __init__(
        self,
        llm_caller: LLMCaller,
        *,
        policy_label: str = "deepseek-flash",
        fallback: SocietyPolicyProtocol | None = None,
    ) -> None:
        self._llm = llm_caller
        self.policy_label = policy_label
        self._fallback = fallback or RuleBasedMacroPolicy()
        self.call_count: int = 0
        self.last_prompts: dict[str, str] = {}

    def _ask_json(self, sector: str, role_brief: str, schema_hint: str, obs: Mapping[str, Any]) -> dict[str, Any]:
        sys_prompt = (
            "你是一个真实运行在 OpenOntology 虚拟社会闭环经济体中的独立自治经济主体。\n"
            f"你的身份：{role_brief}\n"
            "严格要求：\n"
            "1. 仅根据提供给你的本部门账本与公开市场信息做理性、自洽的中文经济决策。\n"
            "2. 仅输出合法 JSON 对象，不要包含额外解释文本。\n"
            f"3. 必须严格遵循 JSON 字段格式：{schema_hint}"
        )
        usr_prompt = json.dumps(obs, ensure_ascii=False, indent=2, default=str)
        self.last_prompts[sector] = usr_prompt
        self.call_count += 1
        raw = self._llm(sys_prompt, usr_prompt)
        return _extract_json_dict(raw)

    def decide_treasury(self, obs: Mapping[str, Any]) -> TreasuryDecision:
        fb = self._fallback.decide_treasury(obs)
        data = self._ask_json(
            "public_treasury",
            "公共财政与税务局（目标：通过法定增值税率 0.06/0.09/0.13 与民生转移支付比例稳定宏观产出、防范通缩并守住国库安全余额 >= 1000 元）",
            '{"vat_rate": 0.06|0.09|0.13, "transfer_payout_ratio": 0.50~1.40, "rationale": "简明中文决策理由"}',
            obs,
        )
        if not data:
            return fb
        return TreasuryDecision(
            vat_rate=_nearest_vat_rate(data.get("vat_rate"), fb.vat_rate),
            transfer_payout_ratio=_clamp_decimal(data.get("transfer_payout_ratio"), Decimal("0.50"), Decimal("1.40"), fb.transfer_payout_ratio),
            rationale=str(data.get("rationale") or fb.rationale)[:240],
        )

    def decide_raw_producer(self, obs: Mapping[str, Any]) -> RawProducerDecision:
        fb = self._fallback.decide_raw_producer(obs)
        data = self._ask_json(
            "raw_producer",
            "上游原料开采企业（配方：1 批次 = 1 小时工时 -> 产出 2 单位 RAW_ORE；目标：匹配下游需求、维持健康现金流与合理利润，避免爆仓或断供）",
            '{"extraction_batches": 4~15整数, "raw_unit_price": 60.00~120.00, "hourly_wage": 110.00~200.00, "rationale": "简明中文决策理由"}',
            obs,
        )
        if not data:
            return fb
        return RawProducerDecision(
            extraction_batches=_clamp_int(data.get("extraction_batches"), 4, 15, fb.extraction_batches),
            raw_unit_price=_clamp_decimal(data.get("raw_unit_price"), Decimal("60.00"), Decimal("120.00"), fb.raw_unit_price),
            hourly_wage=_clamp_decimal(data.get("hourly_wage"), Decimal("110.00"), Decimal("200.00"), fb.hourly_wage),
            rationale=str(data.get("rationale") or fb.rationale)[:240],
        )

    def decide_manufacturer(self, obs: Mapping[str, Any]) -> ManufacturerDecision:
        fb = self._fallback.decide_manufacturer(obs)
        data = self._ask_json(
            "manufacturer",
            "下游消费品制造企业（配方：1 批次 = 2 单位 RAW_ORE + 1 小时工时 -> 产出 1 台 CONSUMER_GOOD；售价为含增值税价格；目标：覆盖原料+物流+工资+税负成本，动态应对在途货损与需求变化，保持盈利与库存健康）",
            '{"raw_order_qty": 6~30整数, "mfg_batches": 4~15整数, "retail_unit_price": 260.00~460.00, "hourly_wage": 85.00~160.00, "rationale": "简明中文决策理由"}',
            obs,
        )
        if not data:
            return fb
        return ManufacturerDecision(
            raw_order_qty=_clamp_int(data.get("raw_order_qty"), 6, 30, fb.raw_order_qty),
            mfg_batches=_clamp_int(data.get("mfg_batches"), 4, 15, fb.mfg_batches),
            retail_unit_price=_clamp_decimal(data.get("retail_unit_price"), Decimal("260.00"), Decimal("460.00"), fb.retail_unit_price),
            hourly_wage=_clamp_decimal(data.get("hourly_wage"), Decimal("85.00"), Decimal("160.00"), fb.hourly_wage),
            rationale=str(data.get("rationale") or fb.rationale)[:240],
        )

    def decide_household(self, obs: Mapping[str, Any]) -> HouseholdDecision:
        fb = self._fallback.decide_household(obs)
        data = self._ask_json(
            "household_sector",
            "社会居民与消费部门（目标：综合本期工资收入、公共财政转移支付预期、零售价格与可供货数量，理性决定购买并消费多少台 CONSUMER_GOOD 以最大化居民效用，同时保持 >= 3000 元应急储蓄缓冲）",
            '{"desired_buy_qty": 1~15整数, "rationale": "简明中文决策理由"}',
            obs,
        )
        if not data:
            return fb
        return HouseholdDecision(
            desired_buy_qty=_clamp_int(data.get("desired_buy_qty"), 1, 15, fb.desired_buy_qty),
            rationale=str(data.get("rationale") or fb.rationale)[:240],
        )


def make_deepseek_society_policy(
    *,
    model: str | None = None,
    timeout_seconds: float = 60.0,
) -> LLMSocietyPolicy:
    """Create a live ``LLMSocietyPolicy`` powered by DeepSeek V4.1 Flash (``deepseek-flash``)."""
    caller, label = make_openai_compatible_caller(slot="simulator", model=model, timeout_seconds=timeout_seconds)
    return LLMSocietyPolicy(caller, policy_label=label)


# =====================================================================
# 6-Node Closed-Loop Dynamic Virtual Society Execution Engine
# =====================================================================
class MVCSVirtualSociety:
    """Runs a 6-node stdlib-composed dynamic circular economy across ``T`` periods."""

    def __init__(
        self,
        *,
        opening_cash: Mapping[str, Decimal] | None = None,
        base_freight_fee: Decimal = Decimal("300.00"),
        carrier_wage_bill: Decimal = Decimal("300.00"),
    ) -> None:
        self.opening_cash: dict[str, Decimal] = {
            "raw_producer": Decimal("3500.00"),
            "manufacturer": Decimal("6500.00"),
            "logistics_carrier": Decimal("2000.00"),
            "household_sector": Decimal("7500.00"),
            "public_treasury": Decimal("2500.00"),
            **{k: _q2(v) for k, v in (opening_cash or {}).items()},
        }
        self.base_freight_fee = _q2(base_freight_fee)
        self.carrier_wage_bill = _q2(carrier_wage_bill)

    def run(
        self,
        *,
        periods: int,
        policy: SocietyPolicyProtocol,
        period_shocks: Mapping[int, SocietyShockSpec] | None = None,
        regime: InstitutionalRegimeSpec | None = None,
    ) -> DynamicSocietyReport:
        if periods < 1:
            raise ValueError("periods must be >= 1")
        eff_regime = regime or InstitutionalRegimeSpec()

        # 1. Compose all 6 social nodes strictly from unmodified openontology_stdlib packs
        onto_bank = clearing_bank
        onto_raw = compose_ontology("dyn_raw_producer", ("production_bom", "order_to_cash", "workforce_payroll", "capital_equity"))
        onto_mfg = compose_ontology(
            "dyn_manufacturer",
            ("procure_to_pay", "production_bom", "order_to_cash", "workforce_payroll", "capital_equity", "cn_vat_invoicing", "cn_e_archive"),
        )
        onto_carrier = compose_ontology("dyn_logistics_carrier", ("inventory_ledger", "order_to_cash", "workforce_payroll", "capital_equity"))
        onto_hh = household_economy
        onto_gov = public_treasury

        rt_bank = OntologyRuntime(onto_bank, db_url="sqlite:///:memory:", auto_dispatch=False)
        rt_raw = OntologyRuntime(onto_raw, db_url="sqlite:///:memory:", auto_dispatch=False)
        rt_mfg = OntologyRuntime(onto_mfg, db_url="sqlite:///:memory:", auto_dispatch=False)
        rt_carrier = OntologyRuntime(onto_carrier, db_url="sqlite:///:memory:", auto_dispatch=False)
        rt_hh = OntologyRuntime(onto_hh, db_url="sqlite:///:memory:", auto_dispatch=False)
        rt_gov = OntologyRuntime(onto_gov, db_url="sqlite:///:memory:", auto_dispatch=False)

        bus = InProcessFederationBus(start_time=datetime(2026, 8, 1, 9, 0, tzinfo=timezone.utc))
        all_orgs = ("central_bank", "raw_producer", "manufacturer", "logistics_carrier", "household_sector", "public_treasury")
        secrets = {org: f"sec_dyn_{org}" for org in all_orgs}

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

        def _obs_raw(node: FederationNode) -> NodePhysicsSnapshot:
            sdk = node.runtime.osdk(Actor(actor_id="obs", role="admin"))
            stocks = sdk.objects(SiteStockBalance).all()
            wos = [w for w in sdk.objects(ProductionWorkOrder).all() if w.status == "completed"]
            sos = sdk.objects(O2CSalesOrder).all()
            return NodePhysicsSnapshot(
                org_id="raw_producer",
                custody_records=tuple(CustodyRecord(asset_ref=s.sku_code, custodian_org="raw_producer", quantity=s.on_hand_qty, unit="unit") for s in stocks),
                transformation_certificates=tuple(
                    PhysicalTransformationCertificate(
                        cert_id=w.wo_id,
                        attested_by_org="raw_producer",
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
                        observer_org="raw_producer",
                        issuer_org=o.customer_id,
                        counterparty_org="raw_producer",
                        amount=Money(amount=o.total_amount, currency=o.currency),
                        state=o2c_map[o.status],  # type: ignore[arg-type]
                    )
                    for o in sos
                ),
            )

        def _obs_mfg(node: FederationNode) -> NodePhysicsSnapshot:
            sdk = node.runtime.osdk(Actor(actor_id="obs", role="admin"))
            stocks = sdk.objects(SiteStockBalance).all()
            wos = [w for w in sdk.objects(ProductionWorkOrder).all() if w.status == "completed"]
            cms = [
                BilateralCommitmentView(
                    commitment_id=p.po_id,
                    observer_org="manufacturer",
                    issuer_org="manufacturer",
                    counterparty_org=p.supplier_id,
                    amount=Money(amount=p.total_amount, currency=p.currency),
                    state=p2p_map[p.status],  # type: ignore[arg-type]
                )
                for p in sdk.objects(P2PPurchaseOrder).all()
            ] + [
                BilateralCommitmentView(
                    commitment_id=o.order_id,
                    observer_org="manufacturer",
                    issuer_org=o.customer_id,
                    counterparty_org="manufacturer",
                    amount=Money(amount=o.total_amount, currency=o.currency),
                    state=o2c_map[o.status],  # type: ignore[arg-type]
                )
                for o in sdk.objects(O2CSalesOrder).all()
            ]
            return NodePhysicsSnapshot(
                org_id="manufacturer",
                custody_records=tuple(CustodyRecord(asset_ref=s.sku_code, custodian_org="manufacturer", quantity=s.on_hand_qty, unit="unit") for s in stocks),
                transformation_certificates=tuple(
                    PhysicalTransformationCertificate(
                        cert_id=w.wo_id,
                        attested_by_org="manufacturer",
                        kind="production",
                        inputs=(AssetQuantityTerm(asset_ref=w.planned_input_sku, quantity=w.planned_input_qty, unit="unit"),),
                        outputs=(AssetQuantityTerm(asset_ref=w.planned_output_sku, quantity=w.planned_output_qty, unit="unit"),),
                        labor_hours=w.logged_labor_hours,
                    )
                    for w in wos
                ),
                commitments=tuple(cms),
            )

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

        def _obs_gov(node: FederationNode) -> NodePhysicsSnapshot:
            return NodePhysicsSnapshot(org_id="public_treasury")

        bus.register_node("central_bank", rt_bank, trust_policy=_trust("central_bank"), protocols=(PROTO_CLEARING_V1,), physics_observer=_obs_bank)
        bus.register_node("raw_producer", rt_raw, trust_policy=_trust("raw_producer"), protocols=(PROTO_EXCHANGE_V1,), physics_observer=_obs_raw)
        bus.register_node("manufacturer", rt_mfg, trust_policy=_trust("manufacturer"), protocols=(PROTO_EXCHANGE_V1,), physics_observer=_obs_mfg)
        bus.register_node("logistics_carrier", rt_carrier, trust_policy=_trust("logistics_carrier"), protocols=(PROTO_CUSTODY_V1, PROTO_EXCHANGE_V1), physics_observer=_obs_carrier)
        bus.register_node("household_sector", rt_hh, trust_policy=_trust("household_sector"), protocols=(PROTO_LABOR_V1,), physics_observer=_obs_hh)
        bus.register_node("public_treasury", rt_gov, trust_policy=_trust("public_treasury"), protocols=(PROTO_FISCAL_V1,), physics_observer=_obs_gov)

        try:
            adm = Actor(actor_id="u:admin", role="admin", rls_tags={"org": "HQ"})
            for org, bal in self.opening_cash.items():
                rt_bank.execute(adm, "ClearingBankAdminService.open_member_account", org_id=org, opening_balance=bal)

            # Fine-grained unit recipes for smooth elasticity under shocks:
            # * Extraction: 1 batch = 1h labor -> 2 RAW_ORE
            # * Manufacturing: 1 batch = 2 RAW_ORE + 1h labor -> 1 CONSUMER_GOOD
            rt_raw.execute(adm, "CatalogAdminService.register_party", party_id="manufacturer", name="制造厂", party_role="customer")
            rt_raw.execute(adm, "CatalogAdminService.register_party", party_id="household_sector", name="居民劳动部门", party_role="both")
            rt_raw.execute(adm, "CatalogAdminService.register_party", party_id="public_treasury", name="公共国资出资人", party_role="both")
            rt_raw.execute(adm, "CatalogAdminService.register_item", sku_code="RAW_ORE", name="基础矿石原料", unit="unit", cost_price=Decimal("60.00"), min_sale_price=Decimal("60.00"), list_price=Decimal("80.00"))
            rt_raw.execute(adm, "CatalogAdminService.register_site", site_id="RAW-WH", name="矿区原料仓", org="HQ")
            rt_raw.execute(adm, "CatalogAdminService.open_cash_account", account_id="ACCT", name="原料厂户", opening_balance=self.opening_cash["raw_producer"])
            rt_raw.execute(adm, "ProductionControlService.define_recipe", recipe_id="REC-EXT-U", name="单位矿石开采", output_sku="RAW_ORE", output_qty_per_batch=Decimal("2"), labor_hours_per_batch=Decimal("1"), recipe_kind="extraction")
            rt_raw.execute(adm, "CapitalEquityService.open_earnings_ledger", ledger_id="LED-MAIN", entity_name="原料开采厂")

            rt_mfg.execute(adm, "CatalogAdminService.register_party", party_id="raw_producer", name="原料开采厂", party_role="supplier")
            rt_mfg.execute(adm, "CatalogAdminService.register_party", party_id="logistics_carrier", name="标准承运商", party_role="supplier")
            rt_mfg.execute(adm, "CatalogAdminService.register_party", party_id="household_sector", name="居民部门", party_role="both")
            rt_mfg.execute(adm, "CatalogAdminService.register_party", party_id="public_treasury", name="公共国资出资人", party_role="both")
            rt_mfg.execute(adm, "CatalogAdminService.register_item", sku_code="RAW_ORE", name="基础矿石原料", unit="unit", cost_price=Decimal("80.00"), list_price=Decimal("80.00"))
            rt_mfg.execute(adm, "CatalogAdminService.register_item", sku_code="FREIGHT_SVC", name="原料物流服务", unit="unit", cost_price=self.base_freight_fee, list_price=self.base_freight_fee)
            rt_mfg.execute(adm, "CatalogAdminService.register_item", sku_code="CONSUMER_GOOD", name="智能消费终端", unit="unit", cost_price=Decimal("250.00"), min_sale_price=Decimal("260.00"), list_price=Decimal("339.00"))
            rt_mfg.execute(adm, "CatalogAdminService.register_site", site_id="MFG-WH", name="制造总仓", org="HQ")
            rt_mfg.execute(adm, "CatalogAdminService.open_cash_account", account_id="ACCT", name="制造厂户", opening_balance=self.opening_cash["manufacturer"])
            rt_mfg.execute(adm, "ProductionControlService.define_recipe", recipe_id="REC-MFG-U", name="单位终端BOM", output_sku="CONSUMER_GOOD", output_qty_per_batch=Decimal("1"), labor_hours_per_batch=Decimal("1"), recipe_kind="manufacturing", input_sku="RAW_ORE", input_qty_per_batch=Decimal("2"))
            rt_mfg.execute(adm, "CapitalEquityService.open_earnings_ledger", ledger_id="LED-MAIN", entity_name="终端制造厂")

            rt_carrier.execute(adm, "CatalogAdminService.register_party", party_id="manufacturer", name="制造厂", party_role="customer")
            rt_carrier.execute(adm, "CatalogAdminService.register_party", party_id="household_sector", name="居民司机部门", party_role="both")
            rt_carrier.execute(adm, "CatalogAdminService.register_party", party_id="public_treasury", name="公共国资出资人", party_role="both")
            rt_carrier.execute(adm, "CatalogAdminService.register_item", sku_code="FREIGHT_SVC", name="原料物流服务", unit="unit", cost_price=Decimal("250.00"), min_sale_price=Decimal("250.00"), list_price=self.base_freight_fee)
            rt_carrier.execute(adm, "CatalogAdminService.register_site", site_id="HUB-WH", name="物流分拨中心", org="HQ")
            rt_carrier.execute(adm, "CatalogAdminService.open_cash_account", account_id="ACCT", name="承运商户", opening_balance=self.opening_cash["logistics_carrier"])
            rt_carrier.execute(adm, "WorkforcePayrollService.hire_worker", contract_id="EMP-CAR", worker_party_id="household_sector", skill_code="DRIVING", hourly_wage=_q2(self.carrier_wage_bill / Decimal("2")))
            rt_carrier.execute(adm, "CapitalEquityService.open_earnings_ledger", ledger_id="LED-MAIN", entity_name="物流承运商")

            # Register shareholder ownership structure according to institutional regime (private / SOE / mixed)
            for rt_corp in (rt_raw, rt_mfg, rt_carrier):
                if eff_regime.state_ownership_bps > 0:
                    rt_corp.execute(adm, "CapitalEquityService.register_shareholder", share_id="SH-STATE", shareholder_id="public_treasury", ownership_bps=eff_regime.state_ownership_bps, shareholder_sector="public_treasury")
                if eff_regime.state_ownership_bps < 10000:
                    rt_corp.execute(adm, "CapitalEquityService.register_shareholder", share_id="SH-HH", shareholder_id="household_sector", ownership_bps=10000 - eff_regime.state_ownership_bps, shareholder_sector="household")

            rt_hh.execute(adm, "CatalogAdminService.register_item", sku_code="CONSUMER_GOOD", name="智能消费终端", unit="unit", list_price=Decimal("339.00"))
            rt_hh.execute(adm, "CatalogAdminService.open_cash_account", account_id="ACCT", name="居民家庭户", opening_balance=self.opening_cash["household_sector"])
            rt_hh.execute(adm, "HouseholdEconomyService.register_household", household_id="household_sector", name="社会居民社区", default_account_id="ACCT")

            rt_gov.execute(adm, "CatalogAdminService.open_cash_account", account_id="ACCT", name="公共国库户", opening_balance=self.opening_cash["public_treasury"])
            rt_gov.execute(adm, "PublicTreasuryAdminService.open_budget", budget_id="BUD-DYN", fiscal_year="2026", program_code="MACRO_STABILIZER", treasury_account_id="ACCT")

            participant_rts = {
                "raw_producer": rt_raw,
                "manufacturer": rt_mfg,
                "logistics_carrier": rt_carrier,
                "household_sector": rt_hh,
                "public_treasury": rt_gov,
            }

            def _cash(org: str) -> Decimal:
                return participant_rts[org].osdk(adm).objects(CashAccount).get("ACCT").balance

            def _stock(rt: OntologyRuntime, site_id: str, sku: str) -> int:
                rec = rt.osdk(adm).objects(SiteStockBalance).get(f"{site_id}::{sku}")
                return int(rec.on_hand_qty) if rec is not None else 0

            t0_snaps = collect_physics_snapshots(bus)
            prev_snaps = t0_snaps
            snapshots: list[SocietyPeriodTelemetry] = []
            prev_retail_price: Decimal | None = None
            last_macro: dict[str, Any] = {
                "last_gdp_nominal": "0.00",
                "last_retail_price": "339.00",
                "last_retail_sold_qty": 10,
                "last_raw_price": "80.00",
                "last_raw_traded_qty": 20,
                "last_vat_collected": "390.00",
                "last_inflation_pct": "0.00",
            }
            shocks_map = dict(period_shocks or {})
            tot_gdp = Decimal("0.00")
            tot_units = 0
            tot_labor = Decimal("0")
            tot_wages = Decimal("0.00")
            tot_vat = Decimal("0.00")
            tot_cit = Decimal("0.00")
            tot_dividends = Decimal("0.00")
            tot_transfers = Decimal("0.00")

            for t in range(1, periods + 1):
                period_tag = f"P{t}"
                corp_cash_start = {org: _cash(org) for org in ("raw_producer", "manufacturer", "logistics_carrier")}
                shock = shocks_map.get(t)
                shock_id = shock.shock_id if shock else ""
                shock_headline = shock.headline if shock else "宏观环境平稳，无外部异常冲击。"
                freight_fee = _q2(shock.freight_fee_override) if (shock and shock.freight_fee_override is not None) else self.base_freight_fee
                util_per_unit = shock.utility_per_unit if shock else Decimal("10.00")

                # ----------------------------------------------------------
                # 1. Public Treasury announces Period t VAT rate & transfer stance
                # ----------------------------------------------------------
                gov_obs = {
                    "period": t,
                    "my_cash": str(_cash("public_treasury")),
                    "shock_id": shock_id,
                    "shock_headline": shock_headline,
                    **last_macro,
                }
                gov_dec = policy.decide_treasury(gov_obs)

                # ----------------------------------------------------------
                # 2. Raw Producer decides extraction, wage & raw price
                # ----------------------------------------------------------
                raw_stock_before = _stock(rt_raw, "RAW-WH", "RAW_ORE")
                raw_obs = {
                    "period": t,
                    "my_cash": str(_cash("raw_producer")),
                    "my_raw_stock": raw_stock_before,
                    "announced_vat_rate": str(gov_dec.vat_rate),
                    "shock_id": shock_id,
                    "shock_headline": shock_headline,
                    "last_raw_price": last_macro["last_raw_price"],
                    "last_raw_traded_qty": last_macro["last_raw_traded_qty"],
                }
                raw_dec = policy.decide_raw_producer(raw_obs)

                # Hard affordability guard (working capital cannot go negative!)
                raw_cash_now = _cash("raw_producer")
                eff_ext_batches = raw_dec.extraction_batches
                eff_raw_wage = raw_dec.hourly_wage
                while eff_ext_batches > 1 and _q2(Decimal(eff_ext_batches) * eff_raw_wage) > raw_cash_now:
                    eff_ext_batches -= 1
                if _q2(Decimal(eff_ext_batches) * eff_raw_wage) > raw_cash_now:
                    eff_raw_wage = _q2(max(Decimal("50.00"), raw_cash_now / Decimal(max(eff_ext_batches, 1))))

                raw_labor_h = Decimal(eff_ext_batches)
                raw_wage_bill = _q2(raw_labor_h * eff_raw_wage)
                rt_raw.execute(adm, "WorkforcePayrollService.hire_worker", contract_id=f"EMP-RAW-{t}", worker_party_id="household_sector", skill_code="MINING", hourly_wage=eff_raw_wage)
                rt_raw.execute(adm, "WorkforcePayrollService.log_timesheet", timesheet_id=f"TS-RAW-{t}", contract_id=f"EMP-RAW-{t}", period=period_tag, hours_worked=raw_labor_h, account_id="ACCT")
                rt_raw.execute(adm, "PayrollTimesheet.approve", timesheet_id=f"TS-RAW-{t}")
                bus.invoke_service("raw_producer", "central_bank", "StdClearingHouseService", "transfer_direct", payload={"transfer_ref": f"PAY-WAGE-RAW-{t}", "commitment_ref": f"TS-RAW-{t}", "from_org": "raw_producer", "to_org": "household_sector", "amount": raw_wage_bill})
                rt_raw.execute(adm, "PayrollTimesheet.pay", timesheet_id=f"TS-RAW-{t}")
                bus.invoke_service("raw_producer", "household_sector", "StdLaborSupplyService", "confirm_work_delivery", payload={"timesheet_ref": f"TS-RAW-{t}", "employer_org": "raw_producer", "worker_org": "household_sector", "skill_code": "MINING", "hours": raw_labor_h, "gross_wage": raw_wage_bill})
                rt_hh.execute(adm, "HouseholdLaborDelivery.settle_wage", timesheet_ref=f"TS-RAW-{t}")

                rt_raw.execute(adm, "ProductionControlService.create_work_order", wo_id=f"WO-RAW-{t}", recipe_id="REC-EXT-U", site_id="RAW-WH", batches=Decimal(eff_ext_batches))
                rt_raw.execute(adm, "ProductionWorkOrder.release", wo_id=f"WO-RAW-{t}")
                rt_raw.execute(adm, "ProductionWorkOrder.complete", wo_id=f"WO-RAW-{t}", labor_hours=raw_labor_h)
                raw_extracted_qty = eff_ext_batches * 2

                # ----------------------------------------------------------
                # 3. Manufacturer decides raw order, BOM production, wage & retail price
                # ----------------------------------------------------------
                mfg_raw_before = _stock(rt_mfg, "MFG-WH", "RAW_ORE")
                mfg_fg_before = _stock(rt_mfg, "MFG-WH", "CONSUMER_GOOD")
                raw_avail_for_sale = _stock(rt_raw, "RAW-WH", "RAW_ORE")
                mfg_obs = {
                    "period": t,
                    "my_cash": str(_cash("manufacturer")),
                    "my_raw_stock": mfg_raw_before,
                    "my_finished_stock": mfg_fg_before,
                    "quoted_raw_price": str(raw_dec.raw_unit_price),
                    "raw_supplier_available_qty": raw_avail_for_sale,
                    "quoted_freight_fee": str(freight_fee),
                    "announced_vat_rate": str(gov_dec.vat_rate),
                    "shock_id": shock_id,
                    "shock_headline": shock_headline,
                    "last_retail_price": last_macro["last_retail_price"],
                    "last_retail_sold_qty": last_macro["last_retail_sold_qty"],
                }
                mfg_dec = policy.decide_manufacturer(mfg_obs)

                # Compute feasible raw purchase bounded by supplier stock & manufacturer working capital
                mfg_cash_now = _cash("manufacturer")
                max_buy_by_cash = int(max(Decimal("0"), mfg_cash_now - freight_fee - Decimal("400.00")) // raw_dec.raw_unit_price)
                shipped_raw_qty = max(0, min(mfg_dec.raw_order_qty, raw_avail_for_sale, max_buy_by_cash))
                damaged_qty = 0
                delivered_raw_qty = 0
                carrier_labor_h = Decimal("0")
                carrier_wage_paid = Decimal("0.00")

                if shipped_raw_qty > 0:
                    gross_raw_amt = _q2(Decimal(shipped_raw_qty) * raw_dec.raw_unit_price)
                    bus.invoke_service("manufacturer", "raw_producer", "StdO2CExchangeService", "award_commitment", payload={"commitment_ref": f"ORD-RAW-{t}", "rfq_ref": f"RFQ-RAW-{t}", "buyer_org": "manufacturer", "asset_ref": "RAW_ORE", "qty": Decimal(shipped_raw_qty), "awarded_amount": gross_raw_amt})
                    rt_mfg.execute(adm, "P2PProcurementService.create_purchase_order", po_id=f"ORD-RAW-{t}", supplier_id="raw_producer", site_id="MFG-WH", lines=[P2PPurchaseLineInput(sku_code="RAW_ORE", qty=Decimal(shipped_raw_qty), unit_price=raw_dec.raw_unit_price)])
                    rt_mfg.execute(adm, "P2PPurchaseOrder.submit", po_id=f"ORD-RAW-{t}")
                    if rt_mfg.osdk(adm).objects(P2PPurchaseOrder).get(f"ORD-RAW-{t}").status == "pending_approval":
                        rt_mfg.execute(adm, "P2PPurchaseOrder.approve_large_purchase", po_id=f"ORD-RAW-{t}", approved=True, comment="周期排产核准")
                    bus.invoke_service("manufacturer", "central_bank", "StdClearingHouseService", "lock_escrow", payload={"escrow_ref": f"ESC-RAW-{t}", "commitment_ref": f"ORD-RAW-{t}", "payer_org": "manufacturer", "payee_org": "raw_producer", "amount": gross_raw_amt})

                    # Freight service & carrier driver wages
                    bus.invoke_service("manufacturer", "logistics_carrier", "StdO2CExchangeService", "award_commitment", payload={"commitment_ref": f"ORD-FRT-{t}", "rfq_ref": f"RFQ-FRT-{t}", "buyer_org": "manufacturer", "asset_ref": "FREIGHT_SVC", "qty": Decimal("1"), "awarded_amount": freight_fee})
                    rt_mfg.execute(adm, "P2PProcurementService.create_purchase_order", po_id=f"ORD-FRT-{t}", supplier_id="logistics_carrier", site_id="MFG-WH", lines=[P2PPurchaseLineInput(sku_code="FREIGHT_SVC", qty=Decimal("1"), unit_price=freight_fee)])
                    rt_mfg.execute(adm, "P2PPurchaseOrder.submit", po_id=f"ORD-FRT-{t}")

                    carrier_labor_h = Decimal("2")
                    carrier_wage_paid = self.carrier_wage_bill
                    rt_carrier.execute(adm, "WorkforcePayrollService.log_timesheet", timesheet_id=f"TS-CAR-{t}", contract_id="EMP-CAR", period=period_tag, hours_worked=carrier_labor_h, account_id="ACCT")
                    rt_carrier.execute(adm, "PayrollTimesheet.approve", timesheet_id=f"TS-CAR-{t}")
                    bus.invoke_service("logistics_carrier", "central_bank", "StdClearingHouseService", "transfer_direct", payload={"transfer_ref": f"PAY-WAGE-CAR-{t}", "commitment_ref": f"TS-CAR-{t}", "from_org": "logistics_carrier", "to_org": "household_sector", "amount": carrier_wage_paid})
                    rt_carrier.execute(adm, "PayrollTimesheet.pay", timesheet_id=f"TS-CAR-{t}")
                    bus.invoke_service("logistics_carrier", "household_sector", "StdLaborSupplyService", "confirm_work_delivery", payload={"timesheet_ref": f"TS-CAR-{t}", "employer_org": "logistics_carrier", "worker_org": "household_sector", "skill_code": "DRIVING", "hours": carrier_labor_h, "gross_wage": carrier_wage_paid})
                    rt_hh.execute(adm, "HouseholdLaborDelivery.settle_wage", timesheet_ref=f"TS-CAR-{t}")

                    # Physical custody handoff with optional exogenous transit-damage shock!
                    damaged_qty = min(shock.transit_damaged_qty, max(0, shipped_raw_qty - 2)) if shock else 0
                    delivered_raw_qty = shipped_raw_qty - damaged_qty
                    rt_raw.execute(adm, "InventoryControlService.create_movement", move_id=f"MV-RAW-OUT-{t}", move_type="outbound", sku_code="RAW_ORE", qty=Decimal(shipped_raw_qty), source_site_id="RAW-WH", ref_doc_no=f"ORD-RAW-{t}")
                    rt_raw.execute(adm, "StockMovementDoc.post", move_id=f"MV-RAW-OUT-{t}")
                    bus.invoke_service("raw_producer", "logistics_carrier", "StdCustodyService", "accept_custody", payload={"handoff_ref": f"HO-RAW-{t}", "commitment_ref": f"ORD-RAW-{t}", "from_org": "raw_producer", "to_org": "manufacturer", "asset_ref": "RAW_ORE", "qty": Decimal(shipped_raw_qty)})
                    bus.invoke_service("raw_producer", "logistics_carrier", "StdCustodyService", "complete_handoff", payload={"handoff_ref": f"HO-RAW-{t}", "damaged_qty": Decimal(damaged_qty), "damage_reason": shock_headline if damaged_qty > 0 else ""})
                    bus.deliver_webhook("logistics_carrier", "raw_producer", "StdO2CExchangeService", "on_fulfillment_notice", payload={"commitment_ref": f"ORD-RAW-{t}", "handoff_ref": f"HO-RAW-{t}", "delivered_qty": Decimal(delivered_raw_qty), "damaged_qty": Decimal(damaged_qty)})

                    # Pro-rata delivery acceptance & escrow settlement (damaged goods auto-refunded!)
                    payable_raw_amt = _q2(Decimal(delivered_raw_qty) * raw_dec.raw_unit_price)
                    rt_mfg.execute(adm, "P2PProcurementService.create_goods_receipt", gr_id=f"GR-RAW-{t}", po_id=f"ORD-RAW-{t}", accepted_qty=Decimal(delivered_raw_qty), damaged_qty=Decimal(damaged_qty))
                    rt_mfg.execute(adm, "P2PGoodsReceipt.accept", gr_id=f"GR-RAW-{t}")
                    rt_mfg.execute(adm, "InventoryControlService.create_movement", move_id=f"MV-MFG-IN-{t}", move_type="inbound", sku_code="RAW_ORE", qty=Decimal(delivered_raw_qty), target_site_id="MFG-WH", ref_doc_no=f"GR-RAW-{t}")
                    rt_mfg.execute(adm, "StockMovementDoc.post", move_id=f"MV-MFG-IN-{t}")

                    bus.invoke_service("manufacturer", "central_bank", "StdClearingHouseService", "release_escrow", payload={"escrow_ref": f"ESC-RAW-{t}", "claim_amount": payable_raw_amt, "delivery_proof_ref": f"HO-RAW-{t}"})
                    rt_mfg.execute(adm, "P2PProcurementService.create_payment_voucher", voucher_id=f"PV-RAW-{t}", po_id=f"ORD-RAW-{t}", account_id="ACCT", amount=payable_raw_amt)
                    rt_mfg.execute(adm, "P2PPaymentVoucher.pay", voucher_id=f"PV-RAW-{t}")
                    rt_mfg.execute(adm, "P2PPurchaseOrder.close", po_id=f"ORD-RAW-{t}")

                    rt_raw.execute(adm, "O2CSalesService.create_invoice", invoice_id=f"INV-RAW-{t}", order_id=f"ORD-RAW-{t}", amount=payable_raw_amt)
                    rt_raw.execute(adm, "O2CReceivableInvoice.issue", invoice_id=f"INV-RAW-{t}")
                    rt_raw.execute(adm, "O2CSalesService.create_receipt", receipt_id=f"RCP-RAW-{t}", invoice_id=f"INV-RAW-{t}", account_id="ACCT", amount=payable_raw_amt)
                    rt_raw.execute(adm, "O2CCashReceipt.post", receipt_id=f"RCP-RAW-{t}")
                    rt_raw.execute(adm, "O2CSalesOrder.close", order_id=f"ORD-RAW-{t}")

                    # Freight settlement
                    bus.invoke_service("manufacturer", "central_bank", "StdClearingHouseService", "transfer_direct", payload={"transfer_ref": f"PAY-FRT-{t}", "commitment_ref": f"ORD-FRT-{t}", "from_org": "manufacturer", "to_org": "logistics_carrier", "amount": freight_fee})
                    rt_mfg.execute(adm, "P2PProcurementService.create_goods_receipt", gr_id=f"GR-FRT-{t}", po_id=f"ORD-FRT-{t}", accepted_qty=Decimal("1"))
                    rt_mfg.execute(adm, "P2PGoodsReceipt.accept", gr_id=f"GR-FRT-{t}")
                    rt_mfg.execute(adm, "P2PProcurementService.create_payment_voucher", voucher_id=f"PV-FRT-{t}", po_id=f"ORD-FRT-{t}", account_id="ACCT", amount=freight_fee)
                    rt_mfg.execute(adm, "P2PPaymentVoucher.pay", voucher_id=f"PV-FRT-{t}")
                    rt_mfg.execute(adm, "P2PPurchaseOrder.close", po_id=f"ORD-FRT-{t}")

                    rt_carrier.execute(adm, "O2CSalesOrder.mark_fulfilled", order_id=f"ORD-FRT-{t}")
                    rt_carrier.execute(adm, "O2CSalesService.create_invoice", invoice_id=f"INV-FRT-{t}", order_id=f"ORD-FRT-{t}")
                    rt_carrier.execute(adm, "O2CReceivableInvoice.issue", invoice_id=f"INV-FRT-{t}")
                    rt_carrier.execute(adm, "O2CSalesService.create_receipt", receipt_id=f"RCP-FRT-{t}", invoice_id=f"INV-FRT-{t}", account_id="ACCT", amount=freight_fee)
                    rt_carrier.execute(adm, "O2CCashReceipt.post", receipt_id=f"RCP-FRT-{t}")
                    rt_carrier.execute(adm, "O2CSalesOrder.close", order_id=f"ORD-FRT-{t}")

                # BOM manufacturing bounded by available RAW_ORE (2 per unit) & manufacturer cash
                mfg_raw_avail = _stock(rt_mfg, "MFG-WH", "RAW_ORE")
                max_batches_by_raw = mfg_raw_avail // 2
                max_batches_by_cash = int(_cash("manufacturer") // mfg_dec.hourly_wage) if mfg_dec.hourly_wage > 0 else 0
                eff_mfg_batches = max(0, min(mfg_dec.mfg_batches, max_batches_by_raw, max_batches_by_cash))
                mfg_labor_h = Decimal(eff_mfg_batches)
                mfg_wage_bill = _q2(mfg_labor_h * mfg_dec.hourly_wage)

                if eff_mfg_batches > 0:
                    rt_mfg.execute(adm, "WorkforcePayrollService.hire_worker", contract_id=f"EMP-MFG-{t}", worker_party_id="household_sector", skill_code="ASSEMBLY", hourly_wage=mfg_dec.hourly_wage)
                    rt_mfg.execute(adm, "WorkforcePayrollService.log_timesheet", timesheet_id=f"TS-MFG-{t}", contract_id=f"EMP-MFG-{t}", period=period_tag, hours_worked=mfg_labor_h, account_id="ACCT")
                    rt_mfg.execute(adm, "PayrollTimesheet.approve", timesheet_id=f"TS-MFG-{t}")
                    bus.invoke_service("manufacturer", "central_bank", "StdClearingHouseService", "transfer_direct", payload={"transfer_ref": f"PAY-WAGE-MFG-{t}", "commitment_ref": f"TS-MFG-{t}", "from_org": "manufacturer", "to_org": "household_sector", "amount": mfg_wage_bill})
                    rt_mfg.execute(adm, "PayrollTimesheet.pay", timesheet_id=f"TS-MFG-{t}")
                    bus.invoke_service("manufacturer", "household_sector", "StdLaborSupplyService", "confirm_work_delivery", payload={"timesheet_ref": f"TS-MFG-{t}", "employer_org": "manufacturer", "worker_org": "household_sector", "skill_code": "ASSEMBLY", "hours": mfg_labor_h, "gross_wage": mfg_wage_bill})
                    rt_hh.execute(adm, "HouseholdLaborDelivery.settle_wage", timesheet_ref=f"TS-MFG-{t}")

                    rt_mfg.execute(adm, "ProductionControlService.create_work_order", wo_id=f"WO-MFG-{t}", recipe_id="REC-MFG-U", site_id="MFG-WH", batches=Decimal(eff_mfg_batches))
                    rt_mfg.execute(adm, "ProductionWorkOrder.release", wo_id=f"WO-MFG-{t}")
                    rt_mfg.execute(adm, "ProductionWorkOrder.complete", wo_id=f"WO-MFG-{t}", labor_hours=mfg_labor_h)

                # ----------------------------------------------------------
                # 4. Household decides final consumption, VAT remitted & redistributed
                # ----------------------------------------------------------
                fg_avail = _stock(rt_mfg, "MFG-WH", "CONSUMER_GOOD")
                hh_cash_before_buy = _cash("household_sector")
                period_wages = _q2(raw_wage_bill + carrier_wage_paid + mfg_wage_bill)
                hh_obs = {
                    "period": t,
                    "my_cash": str(hh_cash_before_buy),
                    "period_wages_received": str(period_wages),
                    "retail_unit_price": str(mfg_dec.retail_unit_price),
                    "available_supply": fg_avail,
                    "announced_vat_rate": str(gov_dec.vat_rate),
                    "announced_transfer_payout_ratio": str(gov_dec.transfer_payout_ratio),
                    "shock_id": shock_id,
                    "shock_headline": shock_headline,
                }
                hh_dec = policy.decide_household(hh_obs)

                max_hh_afford = int(hh_cash_before_buy // mfg_dec.retail_unit_price) if mfg_dec.retail_unit_price > 0 else 0
                retail_sold_qty = max(0, min(hh_dec.desired_buy_qty, fg_avail, max_hh_afford))
                gdp_nominal = Decimal("0.00")
                vat_collected = Decimal("0.00")
                fiscal_transfer = Decimal("0.00")
                period_util = Decimal("0.00")

                if retail_sold_qty > 0:
                    gdp_nominal = _q2(Decimal(retail_sold_qty) * mfg_dec.retail_unit_price)
                    bus.invoke_service("household_sector", "manufacturer", "StdO2CExchangeService", "award_commitment", payload={"commitment_ref": f"ORD-B2C-{t}", "rfq_ref": f"RFQ-B2C-{t}", "buyer_org": "household_sector", "asset_ref": "CONSUMER_GOOD", "qty": Decimal(retail_sold_qty), "awarded_amount": gdp_nominal})
                    rt_hh.execute(adm, "HouseholdEconomyService.create_consumer_purchase", purchase_id=f"ORD-B2C-{t}", household_id="household_sector", seller_org="manufacturer", sku_code="CONSUMER_GOOD", qty=Decimal(retail_sold_qty), unit_price=mfg_dec.retail_unit_price, account_id="ACCT")

                    rt_mfg.execute(adm, "InventoryControlService.create_movement", move_id=f"MV-MFG-OUT-{t}", move_type="outbound", sku_code="CONSUMER_GOOD", qty=Decimal(retail_sold_qty), source_site_id="MFG-WH", ref_doc_no=f"ORD-B2C-{t}")
                    rt_mfg.execute(adm, "StockMovementDoc.post", move_id=f"MV-MFG-OUT-{t}")
                    rt_mfg.execute(adm, "O2CSalesOrder.mark_fulfilled", order_id=f"ORD-B2C-{t}")

                    bus.invoke_service("household_sector", "central_bank", "StdClearingHouseService", "transfer_direct", payload={"transfer_ref": f"PAY-B2C-{t}", "commitment_ref": f"ORD-B2C-{t}", "from_org": "household_sector", "to_org": "manufacturer", "amount": gdp_nominal})
                    rt_hh.execute(adm, "HouseholdPurchaseOrder.pay_and_receive", purchase_id=f"ORD-B2C-{t}")

                    rt_mfg.execute(adm, "O2CSalesService.create_invoice", invoice_id=f"INV-B2C-{t}", order_id=f"ORD-B2C-{t}")
                    rt_mfg.execute(adm, "CnVatComplianceService.attach_cn_vat_profile", profile_id=f"VAT-B2C-{t}", invoice_id=f"INV-B2C-{t}", buyer_tax_no="91110000MA0077771X", tax_rate=gov_dec.vat_rate)
                    rt_mfg.execute(adm, "CnElectronicArchiveService.register_e_archive", archive_id=f"ARC-B2C-{t}", invoice_id=f"INV-B2C-{t}", archive_no=f"DZDA-DYN-P{t}", retention_years=30)
                    rt_mfg.execute(adm, "O2CReceivableInvoice.issue", invoice_id=f"INV-B2C-{t}")
                    rt_mfg.execute(adm, "O2CSalesService.create_receipt", receipt_id=f"RCP-B2C-{t}", invoice_id=f"INV-B2C-{t}", account_id="ACCT", amount=gdp_nominal)
                    rt_mfg.execute(adm, "O2CCashReceipt.post", receipt_id=f"RCP-B2C-{t}")
                    rt_mfg.execute(adm, "O2CSalesOrder.close", order_id=f"ORD-B2C-{t}")

                    # Household final consumption -> utility realized
                    rt_hh.execute(adm, "HouseholdPurchaseOrder.consume", purchase_id=f"ORD-B2C-{t}", utility_per_unit=util_per_unit)
                    period_util = _q2(Decimal(retail_sold_qty) * util_per_unit)

                    # VAT remittance (dynamic tax_rate from Public Treasury!)
                    vat_prof = rt_mfg.osdk(adm).objects(CnVatInvoiceProfile).get(f"VAT-B2C-{t}")
                    vat_collected = Decimal(str(rt_mfg.execute(adm, "CnVatComplianceService.remit_vat_tax", profile_id=f"VAT-B2C-{t}", account_id="ACCT").return_value))
                    if vat_collected > Decimal("0.00"):
                        bus.invoke_service("manufacturer", "central_bank", "StdClearingHouseService", "transfer_direct", payload={"transfer_ref": f"PAY-VAT-{t}", "commitment_ref": f"TAX-VAT-{t}", "from_org": "manufacturer", "to_org": "public_treasury", "amount": vat_collected})
                        bus.invoke_service("manufacturer", "public_treasury", "StdPublicFiscalService", "file_tax_remittance", payload={"remittance_ref": f"TAX-VAT-{t}", "taxpayer_org": "manufacturer", "tax_type": "CN_VAT", "period": period_tag, "taxable_base": vat_prof.net_amount, "tax_amount": vat_collected})
                        rt_gov.execute(adm, "TaxAssessmentReceipt.collect", remittance_ref=f"TAX-VAT-{t}")

                # 4B. Optional Capital-Return Institutional Channel: Corporate Income Tax (CIT) + Equity Dividends
                period_cit_collected = Decimal("0.00")
                period_dividends_paid = Decimal("0.00")
                period_soe_dividends = Decimal("0.00")
                if eff_regime.enable_capital_return:
                    for corp_org, rt_corp in (("raw_producer", rt_raw), ("manufacturer", rt_mfg), ("logistics_carrier", rt_carrier)):
                        pretax_profit = _q2(_cash(corp_org) - corp_cash_start[corp_org])
                        if pretax_profit <= Decimal("0.00"):
                            continue
                        dist_id = f"DIST-{corp_org[:3].upper()}-{t}"
                        rt_corp.execute(
                            adm,
                            "CapitalEquityService.declare_profit_distribution",
                            dist_id=dist_id,
                            ledger_id="LED-MAIN",
                            period=period_tag,
                            pretax_profit=pretax_profit,
                            cit_rate=eff_regime.cit_rate,
                            payout_ratio=eff_regime.dividend_payout_ratio,
                            account_id="ACCT",
                        )
                        rt_corp.execute(adm, "ProfitDistributionDoc.distribute", dist_id=dist_id)
                        dist_doc = rt_corp.osdk(adm).objects(ProfitDistributionDoc).get(dist_id)
                        if dist_doc.cit_amount > Decimal("0.00"):
                            bus.invoke_service(corp_org, "central_bank", "StdClearingHouseService", "transfer_direct", payload={"transfer_ref": f"PAY-CIT-{dist_id}", "commitment_ref": dist_id, "from_org": corp_org, "to_org": "public_treasury", "amount": dist_doc.cit_amount})
                            bus.invoke_service(corp_org, "public_treasury", "StdPublicFiscalService", "file_tax_remittance", payload={"remittance_ref": f"TAX-CIT-{dist_id}", "taxpayer_org": corp_org, "tax_type": "CIT", "period": period_tag, "taxable_base": pretax_profit, "tax_amount": dist_doc.cit_amount})
                            rt_gov.execute(adm, "TaxAssessmentReceipt.collect", remittance_ref=f"TAX-CIT-{dist_id}")
                            period_cit_collected = _q2(period_cit_collected + dist_doc.cit_amount)
                        if dist_doc.dividend_amount > Decimal("0.00"):
                            state_div = _q2(dist_doc.dividend_amount * Decimal(eff_regime.state_ownership_bps) / Decimal(10000))
                            hh_div = _q2(dist_doc.dividend_amount - state_div)
                            if state_div > Decimal("0.00"):
                                bus.invoke_service(corp_org, "central_bank", "StdClearingHouseService", "transfer_direct", payload={"transfer_ref": f"PAY-SOEDIV-{dist_id}", "commitment_ref": dist_id, "from_org": corp_org, "to_org": "public_treasury", "amount": state_div})
                                bus.invoke_service(corp_org, "public_treasury", "StdPublicFiscalService", "file_tax_remittance", payload={"remittance_ref": f"SOE-DIV-{dist_id}", "taxpayer_org": corp_org, "tax_type": "SOE_DIVIDEND", "period": period_tag, "taxable_base": dist_doc.net_profit, "tax_amount": state_div})
                                rt_gov.execute(adm, "TaxAssessmentReceipt.collect", remittance_ref=f"SOE-DIV-{dist_id}")
                                period_soe_dividends = _q2(period_soe_dividends + state_div)
                            if hh_div > Decimal("0.00"):
                                bus.invoke_service(corp_org, "central_bank", "StdClearingHouseService", "transfer_direct", payload={"transfer_ref": f"PAY-DIV-{dist_id}", "commitment_ref": dist_id, "from_org": corp_org, "to_org": "household_sector", "amount": hh_div})
                                rt_hh.execute(adm, "HouseholdEconomyService.record_dividend_receipt", dividend_id=f"DIV-{dist_id}", household_id="household_sector", issuer_org=corp_org, period=period_tag, amount=hh_div, account_id="ACCT")
                                rt_hh.execute(adm, "HouseholdDividendReceipt.receive", dividend_id=f"DIV-{dist_id}")
                            period_dividends_paid = _q2(period_dividends_paid + dist_doc.dividend_amount)

                # 4C. Counter-cyclical fiscal transfer back to household (from total period fiscal inflows!)
                total_fiscal_inflow = _q2(vat_collected + period_cit_collected + period_soe_dividends)
                if total_fiscal_inflow > Decimal("0.00"):
                    gov_cash_avail = _cash("public_treasury")
                    desired_transfer = _q2(total_fiscal_inflow * gov_dec.transfer_payout_ratio)
                    fiscal_transfer = min(desired_transfer, max(Decimal("0.00"), _q2(gov_cash_avail - Decimal("500.00"))))
                    if fiscal_transfer > Decimal("0.00"):
                        bus.invoke_service("household_sector", "public_treasury", "StdPublicFiscalService", "request_public_transfer", payload={"disbursement_ref": f"DISB-HH-{t}", "recipient_org": "household_sector", "program_code": "MACRO_STABILIZER", "amount": fiscal_transfer})
                        rt_gov.execute(adm, "FiscalDisbursementDoc.disburse", disbursement_ref=f"DISB-HH-{t}")
                        bus.invoke_service("public_treasury", "central_bank", "StdClearingHouseService", "transfer_direct", payload={"transfer_ref": f"PAY-DISB-{t}", "commitment_ref": f"DISB-HH-{t}", "from_org": "public_treasury", "to_org": "household_sector", "amount": fiscal_transfer})
                        rt_hh.execute(adm, "HouseholdEconomyService.record_transfer_receipt", transfer_id=f"DISB-HH-{t}", household_id="household_sector", source_org="public_treasury", program_code="MACRO_STABILIZER", amount=fiscal_transfer, account_id="ACCT")
                        rt_hh.execute(adm, "HouseholdTransferReceipt.receive", transfer_id=f"DISB-HH-{t}")

                # Advance virtual clocks 30 days between macro periods
                bus.advance_all_clocks(days=30)

                # ----------------------------------------------------------
                # 5. End-of-Period L0 Physics & Sub-Ledger Parity Verification
                # ----------------------------------------------------------
                p_report = FederationGradientEvaluator(bus).evaluate(
                    initial_snapshots=prev_snaps,
                    liveness_attempted=1,
                    liveness_completed=1 if retail_sold_qty > 0 else 0,
                    require_epoch_closure=True,
                )
                bank_sdk = rt_bank.osdk(adm)
                cash_map: dict[str, Decimal] = {}
                parity_ok = True
                for org in participant_rts:
                    loc = _cash(org)
                    bnk = bank_sdk.objects(ClearingAccount).get(f"{org}::CNY").available_balance
                    cash_map[org] = loc
                    if loc != bnk:
                        parity_ok = False

                hh_cum_util = rt_hh.osdk(adm).objects(HouseholdWellbeingLedger).get("household_sector").cumulative_utility
                infl_pct = (
                    _q2(((mfg_dec.retail_unit_price - prev_retail_price) / prev_retail_price) * Decimal("100"))
                    if prev_retail_price is not None and prev_retail_price > Decimal("0")
                    else Decimal("0.00")
                )
                prev_retail_price = mfg_dec.retail_unit_price

                period_labor = raw_labor_h + carrier_labor_h + mfg_labor_h
                snap = SocietyPeriodTelemetry(
                    period=t,
                    shock_id=shock_id,
                    shock_headline=shock_headline,
                    vat_rate=gov_dec.vat_rate,
                    transfer_payout_ratio=gov_dec.transfer_payout_ratio,
                    raw_extracted_qty=raw_extracted_qty,
                    raw_traded_qty=shipped_raw_qty,
                    transit_damaged_qty=damaged_qty,
                    raw_unit_price=raw_dec.raw_unit_price,
                    mfg_produced_qty=eff_mfg_batches,
                    retail_unit_price=mfg_dec.retail_unit_price,
                    retail_sold_qty=retail_sold_qty,
                    inflation_pct=infl_pct,
                    gdp_nominal=gdp_nominal,
                    total_labor_hours=period_labor,
                    total_wages_paid=period_wages,
                    vat_collected=vat_collected,
                    cit_collected=period_cit_collected,
                    dividends_paid=period_dividends_paid,
                    fiscal_transfer=fiscal_transfer,
                    household_utility_period=period_util,
                    household_utility_cumulative=hh_cum_util,
                    ending_inventories={
                        "raw_producer_RAW_ORE": _stock(rt_raw, "RAW-WH", "RAW_ORE"),
                        "manufacturer_RAW_ORE": _stock(rt_mfg, "MFG-WH", "RAW_ORE"),
                        "manufacturer_CONSUMER_GOOD": _stock(rt_mfg, "MFG-WH", "CONSUMER_GOOD"),
                    },
                    sector_cash_balances=cash_map,
                    sub_ledger_parity_ok=parity_ok,
                    l0_physics_ok=p_report.physics.ok,
                    l0_conservation_loss=p_report.losses.l_conservation,
                    decisions=SocietyPeriodDecisionBundle(
                        treasury=gov_dec,
                        raw_producer=raw_dec,
                        manufacturer=mfg_dec,
                        household=hh_dec,
                    ),
                )
                snapshots.append(snap)

                tot_gdp = _q2(tot_gdp + gdp_nominal)
                tot_units += retail_sold_qty
                tot_labor += period_labor
                tot_wages = _q2(tot_wages + period_wages)
                tot_vat = _q2(tot_vat + vat_collected)
                tot_cit = _q2(tot_cit + period_cit_collected)
                tot_dividends = _q2(tot_dividends + period_dividends_paid)
                tot_transfers = _q2(tot_transfers + fiscal_transfer)

                last_macro = {
                    "last_gdp_nominal": str(gdp_nominal),
                    "last_retail_price": str(mfg_dec.retail_unit_price),
                    "last_retail_sold_qty": retail_sold_qty,
                    "last_raw_price": str(raw_dec.raw_unit_price),
                    "last_raw_traded_qty": shipped_raw_qty,
                    "last_vat_collected": str(vat_collected),
                    "last_inflation_pct": str(infl_pct),
                }
                prev_snaps = collect_physics_snapshots(bus)

            # Cumulative t=0 -> t=T telescoping conservation verification
            cum_report = FederationGradientEvaluator(bus).evaluate(
                initial_snapshots=t0_snaps,
                liveness_attempted=periods,
                liveness_completed=sum(1 for s in snapshots if s.retail_sold_qty > 0),
                require_epoch_closure=True,
            )
            all_parity = all(s.sub_ledger_parity_ok for s in snapshots)
            all_phys = cum_report.physics.ok and all(s.l0_physics_ok for s in snapshots)
            return DynamicSocietyReport(
                periods_run=periods,
                policy_label=policy.policy_label,
                regime_id=eff_regime.regime_id,
                overall_verdict="CORROBORATED" if (cum_report.verdict == "CORROBORATED" and all_parity and all_phys) else "FALSIFIED",
                cumulative_physics=cum_report.physics,
                cumulative_conservation_loss=cum_report.losses.l_conservation,
                total_gdp_nominal=tot_gdp,
                total_real_units_consumed=tot_units,
                total_labor_hours=tot_labor,
                total_wages_paid=tot_wages,
                total_vat_collected=tot_vat,
                total_cit_collected=tot_cit,
                total_dividends_paid=tot_dividends,
                total_fiscal_transfers=tot_transfers,
                final_household_utility=snapshots[-1].household_utility_cumulative if snapshots else Decimal("0.00"),
                final_sector_cash_balances=snapshots[-1].sector_cash_balances if snapshots else {},
                period_snapshots=tuple(snapshots),
            )
        finally:
            for rt in (rt_bank, rt_raw, rt_mfg, rt_carrier, rt_hh, rt_gov):
                rt.close()


__all__ = [
    "SocietyShockSpec",
    "InstitutionalRegimeSpec",
    "TreasuryDecision",
    "RawProducerDecision",
    "ManufacturerDecision",
    "HouseholdDecision",
    "SocietyPeriodDecisionBundle",
    "SocietyPeriodTelemetry",
    "DynamicSocietyReport",
    "SocietyPolicyProtocol",
    "RuleBasedMacroPolicy",
    "LLMSocietyPolicy",
    "make_deepseek_society_policy",
    "MVCSVirtualSociety",
]
