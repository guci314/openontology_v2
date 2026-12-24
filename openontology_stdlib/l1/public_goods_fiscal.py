"""OpenOntology Standard Library — L1 Public Goods, Sovereign Bonds & Welfare Regimes Pack (``public_goods_fiscal``).

Pure PIM (ZERO SQLAlchemy / ZERO Runtime coupling) implementing RFC-0008 §3.4:
* ``PublicCapitalLedger`` -- Accumulates public infrastructure/education capital ``G_t`` boosting
  economy-wide Total Factor Productivity ``TFP(G_t) = 1 + kappa * ln(1 + G_t / G_0)``, tracks
  sovereign debt outstanding, and configures pluggable welfare regimes (``NONE``, ``UNIVERSAL_UBI``,
  ``MEANS_TESTED_WELFARE``, ``JOB_GUARANTEE_SOE``).
* ``SovereignBondIssue``  -- Governed sovereign debt instruments (``outstanding -> redeemed``).
* ``FiscalPeriodRecord``  -- Per-period fiscal revenue, deficit, public goods, and welfare ledger.
"""

from __future__ import annotations

import math
from decimal import Decimal, ROUND_HALF_UP
from typing import ClassVar

from openontology import (
    Entity,
    InvariantError,
    Ontology,
    ReadContext,
    Ref,
    Role,
    Service,
    TxContext,
    field,
    op,
    sop,
)
from .party_catalog import party_catalog


def _q2(val: Decimal | int | float) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _q4(val: Decimal | int | float) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


public_goods_fiscal = Ontology(
    "std_public_goods_fiscal",
    description="标准主权国债、公共品 TFP 外部性与分层福利财政包（Public Goods & Fiscal）",
    extends=(party_catalog,),
)

mod_pgf = public_goods_fiscal.module(
    "public_goods_fiscal",
    label="公共品投资、国债与福利财政",
    description="公共基建资本存量对全社会生产率的正外部性、主权国债发行兑付及四套可插拔福利机制",
)


def compute_tfp_multiplier(
    public_capital_stock: Decimal,
    baseline_capital: Decimal,
    tfp_elasticity: Decimal,
) -> Decimal:
    g = max(0.0, float(public_capital_stock))
    g0 = max(1.0, float(baseline_capital))
    k = max(0.0, float(tfp_elasticity))
    return _q4(1.0 + k * math.log1p(g / g0))


@mod_pgf.entity(kind="ledger")
class PublicCapitalLedger(Entity):
    """公共资本、主权债务与福利制度总账：衡量公共品投资对全社会全要素生产率（TFP）的正向增益。"""

    jurisdiction_id: str = field(primary_key=True, description="财政管辖区编号")
    public_capital_stock: Decimal = field(default=Decimal("1000.00"), description="公共基建与教育资本存量 G_t")
    baseline_capital: Decimal = field(default=Decimal("1000.00"), description="基准公共资本规模 G_0")
    tfp_elasticity: Decimal = field(default=Decimal("0.1800"), description="公共品 TFP 弹性系数 kappa")
    depreciation_rate: Decimal = field(default=Decimal("0.0400"), description="公共资本折旧率")
    sovereign_debt_outstanding: Decimal = field(default=Decimal("0.00"), description="存续主权国债总额")
    bond_coupon_rate: Decimal = field(default=Decimal("0.0250"), description="每期国债票面利率")
    welfare_regime: str = field(
        default="MEANS_TESTED_WELFARE",
        choices=("NONE", "UNIVERSAL_UBI", "MEANS_TESTED_WELFARE", "JOB_GUARANTEE_SOE"),
        choice_labels={
            "NONE": "无转移支付",
            "UNIVERSAL_UBI": "全民无条件基本收入",
            "MEANS_TESTED_WELFARE": "底层精准救助",
            "JOB_GUARANTEE_SOE": "国企/公共工程以工代赈",
        },
        description="福利分配机制",
    )
    current_tfp_multiplier: Decimal = field(default=Decimal("1.1248"), description="当前全社会 TFP 乘数")


@mod_pgf.entity(kind="document")
class SovereignBondIssue(Entity):
    """主权国债发行凭证：记录债券持有人、面值、票面利率与兑付状态。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "outstanding": ("redeemed",),
        "redeemed": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "outstanding": "存续付息中",
        "redeemed": "已到期兑付",
    }

    bond_id: str = field(primary_key=True, description="国债编号")
    jurisdiction_id: Ref[PublicCapitalLedger] = field(index=True, description="发行财政区")
    holder_id: str = field(index=True, description="债券持有人编号")
    period_issued: int = field(description="发行周期")
    face_value: Decimal = field(description="债券面值")
    coupon_rate: Decimal = field(description="每期票面利率")
    status: str = field(default="outstanding", index=True, description="兑付状态")


@mod_pgf.entity(kind="ledger")
class FiscalPeriodRecord(Entity):
    """分期财政决算台账：记录税收、国企上缴、发债融资、福利支出、公共品投资与赤字率。"""

    record_id: str = field(primary_key=True, description="财政决算单号")
    jurisdiction_id: Ref[PublicCapitalLedger] = field(index=True, description="财政区编号")
    period: int = field(index=True, description="财政周期")
    tax_revenue: Decimal = field(default=Decimal("0.00"), description="税收收入")
    soe_dividend_revenue: Decimal = field(default=Decimal("0.00"), description="国企利润上缴收入")
    bond_issuance: Decimal = field(default=Decimal("0.00"), description="当期新发国债")
    welfare_spend: Decimal = field(default=Decimal("0.00"), description="当期福利转移支出")
    public_goods_spend: Decimal = field(default=Decimal("0.00"), description="当期公共品投资支出")
    debt_interest_paid: Decimal = field(default=Decimal("0.00"), description="当期国债付息支出")
    fiscal_deficit: Decimal = field(default=Decimal("0.00"), description="当期财政赤字（支出-经常收入）")
    tfp_multiplier: Decimal = field(default=Decimal("1.0000"), description="期末 TFP 乘数")


@public_goods_fiscal.invariant(
    code="PUBLIC_CAPITAL_AND_DEBT_BOUNDS",
    description="公共资本存量与存续国债不得为负，TFP 乘数不得低于 1.0 且与存续国债明细一致",
)
def check_public_capital_and_debt_bounds(tx: ReadContext) -> None:
    bonds = tx.query(SovereignBondIssue)
    debt_by_jur: dict[str, Decimal] = {}
    for b in bonds:
        if b.face_value <= Decimal("0.00"):
            raise InvariantError(f"国债 {b.bond_id} 面值必须为正", code="INVALID_BOND_FACE")
        if b.status == "outstanding":
            debt_by_jur[b.jurisdiction_id] = _q2(debt_by_jur.get(b.jurisdiction_id, Decimal("0.00")) + b.face_value)
    for led in tx.query(PublicCapitalLedger):
        if led.public_capital_stock < Decimal("0.00") or led.sovereign_debt_outstanding < Decimal("0.00"):
            raise InvariantError(f"财政区 {led.jurisdiction_id} 存在负公共资本或负债务", code="PUBLIC_CAPITAL_NEGATIVE")
        if led.current_tfp_multiplier < Decimal("1.0000"):
            raise InvariantError(f"财政区 {led.jurisdiction_id} TFP 乘数不得低于 1.0", code="INVALID_TFP")
        expected_debt = debt_by_jur.get(led.jurisdiction_id, Decimal("0.00"))
        if led.sovereign_debt_outstanding != expected_debt:
            raise InvariantError(
                f"财政区 {led.jurisdiction_id} 国债总账 {led.sovereign_debt_outstanding} != 存续国债明细之和 {expected_debt}",
                code="SOVEREIGN_DEBT_CONSERVATION",
            )


@public_goods_fiscal.invariant(
    code="FISCAL_PERIOD_NON_NEGATIVE_FLOWS",
    description="财政决算台账各项单项收支流量不得为负",
)
def check_fiscal_period_flows(tx: ReadContext) -> None:
    for r in tx.query(FiscalPeriodRecord):
        if (
            r.tax_revenue < Decimal("0.00")
            or r.welfare_spend < Decimal("0.00")
            or r.public_goods_spend < Decimal("0.00")
            or r.debt_interest_paid < Decimal("0.00")
        ):
            raise InvariantError(f"财政决算 {r.record_id} 存在非法负流量", code="FISCAL_NEGATIVE_FLOW")


@mod_pgf.service
class PublicGoodsFiscalService(Service):
    """公共品投资、主权国债发行兑付及福利决算服务。"""

    @op(roles=("FiscalMinister", "admin"), description="初始化财政管辖区公共资本与福利制度")
    def initialize_fiscal_authority(
        self,
        tx: TxContext,
        jurisdiction_id: str = "STATE-1",
        initial_public_capital: Decimal = Decimal("1000.00"),
        baseline_capital: Decimal = Decimal("1000.00"),
        tfp_elasticity: Decimal = Decimal("0.1800"),
        depreciation_rate: Decimal = Decimal("0.0400"),
        bond_coupon_rate: Decimal = Decimal("0.0250"),
        welfare_regime: str = "MEANS_TESTED_WELFARE",
    ) -> str:
        if tx.get(PublicCapitalLedger, jurisdiction_id) is not None:
            raise InvariantError(f"财政区 {jurisdiction_id} 已初始化", code="FISCAL_ALREADY_INIT")
        g = _q2(initial_public_capital)
        g0 = _q2(baseline_capital)
        k = _q4(tfp_elasticity)
        tfp = compute_tfp_multiplier(g, g0, k)
        tx.add(
            PublicCapitalLedger(
                jurisdiction_id=jurisdiction_id,
                public_capital_stock=g,
                baseline_capital=g0,
                tfp_elasticity=k,
                depreciation_rate=_q4(depreciation_rate),
                sovereign_debt_outstanding=Decimal("0.00"),
                bond_coupon_rate=_q4(bond_coupon_rate),
                welfare_regime=welfare_regime,
                current_tfp_multiplier=tfp,
            )
        )
        return jurisdiction_id

    @op(roles=("FiscalMinister", "admin"), description="发行主权国债并同步增加财政存续债务总账")
    def issue_sovereign_bond(
        self,
        tx: TxContext,
        bond_id: str,
        jurisdiction_id: Ref[PublicCapitalLedger],
        holder_id: str,
        period_issued: int,
        face_value: Decimal,
        coupon_rate: Decimal | None = None,
    ) -> str:
        fv = _q2(face_value)
        if fv <= Decimal("0.00"):
            raise InvariantError("国债发行面值必须为正", code="INVALID_BOND_FACE")
        led = tx.require(PublicCapitalLedger, jurisdiction_id)
        rate = _q4(coupon_rate) if coupon_rate is not None else led.bond_coupon_rate
        tx.add(
            SovereignBondIssue(
                bond_id=bond_id,
                jurisdiction_id=jurisdiction_id,
                holder_id=holder_id,
                period_issued=period_issued,
                face_value=fv,
                coupon_rate=rate,
                status="outstanding",
            )
        )
        led.sovereign_debt_outstanding = _q2(led.sovereign_debt_outstanding + fv)
        return bond_id

    @op(roles=("FiscalMinister", "admin"), description="到期兑付主权国债并扣减存续债务总账")
    def redeem_sovereign_bond(self, tx: TxContext, bond_id: Ref[SovereignBondIssue]) -> Decimal:
        b = tx.require(SovereignBondIssue, bond_id)
        if b.status != "outstanding":
            raise InvariantError(f"国债 {bond_id} 已兑付", code="BOND_ALREADY_REDEEMED")
        led = tx.require(PublicCapitalLedger, b.jurisdiction_id)
        b.status = "redeemed"
        led.sovereign_debt_outstanding = _q2(led.sovereign_debt_outstanding - b.face_value)
        return b.face_value

    @op(roles=("FiscalMinister", "admin"), description="计提公共资本折旧、投入新公共品并重算全社会 TFP 乘数")
    def invest_public_goods(
        self,
        tx: TxContext,
        jurisdiction_id: Ref[PublicCapitalLedger],
        investment_amount: Decimal,
    ) -> Decimal:
        inv = _q2(investment_amount)
        if inv < Decimal("0.00"):
            raise InvariantError("公共品投资额不得为负", code="FISCAL_NEGATIVE_FLOW")
        led = tx.require(PublicCapitalLedger, jurisdiction_id)
        dep = _q2(led.public_capital_stock * led.depreciation_rate)
        led.public_capital_stock = max(Decimal("0.00"), _q2(led.public_capital_stock - dep + inv))
        led.current_tfp_multiplier = compute_tfp_multiplier(
            led.public_capital_stock, led.baseline_capital, led.tfp_elasticity
        )
        return led.current_tfp_multiplier

    @op(roles=("FiscalMinister", "admin"), description="登记当期财政决算台账")
    def record_fiscal_period(
        self,
        tx: TxContext,
        record_id: str,
        jurisdiction_id: Ref[PublicCapitalLedger],
        period: int,
        tax_revenue: Decimal,
        soe_dividend_revenue: Decimal,
        bond_issuance: Decimal,
        welfare_spend: Decimal,
        public_goods_spend: Decimal,
        debt_interest_paid: Decimal,
    ) -> str:
        led = tx.require(PublicCapitalLedger, jurisdiction_id)
        deficit = _q2((welfare_spend + public_goods_spend + debt_interest_paid) - (tax_revenue + soe_dividend_revenue))
        tx.add(
            FiscalPeriodRecord(
                record_id=record_id,
                jurisdiction_id=jurisdiction_id,
                period=period,
                tax_revenue=_q2(tax_revenue),
                soe_dividend_revenue=_q2(soe_dividend_revenue),
                bond_issuance=_q2(bond_issuance),
                welfare_spend=_q2(welfare_spend),
                public_goods_spend=_q2(public_goods_spend),
                debt_interest_paid=_q2(debt_interest_paid),
                fiscal_deficit=deficit,
                tfp_multiplier=led.current_tfp_multiplier,
            )
        )
        return record_id


@mod_pgf.role(label="财政部长岗")
class FiscalMinister(Role):
    """负责主权国债发行兑付、公共品基建投资及按社会宪章执行福利再分配。"""

    allowed_actions = (
        PublicGoodsFiscalService.initialize_fiscal_authority,
        PublicGoodsFiscalService.issue_sovereign_bond,
        PublicGoodsFiscalService.redeem_sovereign_bond,
        PublicGoodsFiscalService.invest_public_goods,
        PublicGoodsFiscalService.record_fiscal_period,
    )

    @sop(trigger="每期财政预算决算、逆周期发债与福利发放")
    def execute_fiscal_policy(self) -> str:
        """平衡公共品生产率投资、社会福利托底与主权债务可持续性。"""


__all__ = [
    "public_goods_fiscal",
    "compute_tfp_multiplier",
    "PublicCapitalLedger",
    "SovereignBondIssue",
    "FiscalPeriodRecord",
    "PublicGoodsFiscalService",
    "FiscalMinister",
]
