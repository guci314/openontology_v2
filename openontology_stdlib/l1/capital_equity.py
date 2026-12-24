"""OpenOntology Standard Library — L1 Corporate Capital, Profit Tax & Equity Dividend Pack (``capital_equity``).

Extends ``party_catalog`` monotonically (diamond-safe). Closes the macro capital-return
channel uncovered by multi-period Virtual Society simulations (preventing corporate
profit hoarding from draining household effective demand):
* ``EquityShareRegister``    -- Shareholder ownership register in basis points (1..10000, supporting
  private household equity, state ownership / SOE, or mixed ownership)
* ``RetainedEarningsLedger`` -- Exact profit conservation ledger
  (``pretax_profit == cit_paid + dividends_paid + retained_earnings``)
* ``ProfitDistributionDoc``  -- Governed period profit appropriation debiting ``CashAccount`` for
  Corporate Income Tax (CIT) and shareholder dividend disbursement
"""

from __future__ import annotations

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
    action,
    field,
    op,
    sop,
)
from openontology.protocols import ClearingHouseProtocol, PublicFiscalProtocol
from .party_catalog import BusinessParty, CashAccount, party_catalog

_SHAREHOLDER_SECTORS = ("household", "public_treasury", "corporate")


def _q2(val: Decimal) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


capital_equity = Ontology(
    "std_capital_equity",
    description="标准企业资本、利润税与股权分红（Capital Equity）：股权名册、企业所得税核算与股息回流闭环",
    extends=(party_catalog,),
)
capital_equity.use(ClearingHouseProtocol)
capital_equity.use(PublicFiscalProtocol)

mod_cap = capital_equity.module(
    "capital_equity",
    label="企业资本与利润分配",
    description="股权比例治理、企业所得税计提、股东分红派发与留存收益守恒台账",
)


@mod_cap.entity(kind="master", archetype="policy")
class EquityShareRegister(Entity):
    """企业股权名册：以万分比（bps，合计不超过 10000）登记居民、国资或法人股东持股结构。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "active": ("retired",),
        "retired": (),
    }

    share_id: str = field(primary_key=True, description="股权登记号")
    shareholder_id: Ref[BusinessParty] = field(index=True, description="股东主体")
    shareholder_sector: str = field(default="household", index=True, description="股东部门类型")
    ownership_bps: int = field(description="持股比例（万分比 1~10000）")
    status: str = field(default="active", index=True, description="登记状态")

    @action(roles=("CapitalController", "admin"), description="注销退出历史股权登记")
    def retire(self) -> None:
        if self.status != "active":
            raise InvariantError(f"股权记录 {self.share_id} 已注销", code="SHARE_ALREADY_RETIRED")
        self.status = "retired"


@mod_cap.entity(kind="ledger")
class RetainedEarningsLedger(Entity):
    """企业利润分配与留存收益守恒台账：确保税前利润、所得税、分红与留存四项严格平账。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "active": ("closed",),
        "closed": (),
    }

    ledger_id: str = field(primary_key=True, description="利润台账编号")
    entity_name: str = field(description="核算主体名称")
    cumulative_pretax_profit: Decimal = field(default=Decimal("0.00"), description="累计税前利润")
    cumulative_cit_paid: Decimal = field(default=Decimal("0.00"), description="累计企业所得税")
    cumulative_dividends_paid: Decimal = field(default=Decimal("0.00"), description="累计股东分红")
    cumulative_retained_earnings: Decimal = field(default=Decimal("0.00"), description="累计留存收益")
    status: str = field(default="active", index=True, description="台账状态")

    @action(roles=("CapitalController", "admin"), description="清算关闭利润分配台账")
    def close_ledger(self) -> None:
        self.status = "closed"


@mod_cap.entity(kind="document")
class ProfitDistributionDoc(Entity):
    """会计期利润分配与缴税决议单：核算企业所得税与股东股息并从资金户拨付。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "draft": ("distributed", "cancelled"),
        "distributed": (),
        "cancelled": (),
    }

    dist_id: str = field(primary_key=True, description="分配决议单号")
    ledger_id: Ref[RetainedEarningsLedger] = field(index=True, description="归属利润台账")
    period: str = field(index=True, description="利润所属会计期")
    pretax_profit: Decimal = field(description="本期税前利润")
    cit_rate: Decimal = field(description="企业所得税税率")
    cit_amount: Decimal = field(description="应缴企业所得税")
    net_profit: Decimal = field(description="税后净利润")
    payout_ratio: Decimal = field(description="股东分红派息率")
    dividend_amount: Decimal = field(description="派发股东股息总额")
    retained_amount: Decimal = field(description="企业留存收益额")
    account_id: Ref[CashAccount] = field(index=True, description="拨付资金账户")
    status: str = field(default="draft", index=True, description="执行状态")

    @action(roles=("CapitalController", "admin"), description="执行企业所得税与股东股息拨付并记入留存收益台账")
    def distribute(self, tx: TxContext) -> None:
        if self.status != "draft":
            raise InvariantError(f"利润分配单 {self.dist_id} 仅草稿可执行", code="DIST_NOT_DRAFT")
        ledger = tx.require(RetainedEarningsLedger, self.ledger_id)
        if ledger.status != "active":
            raise InvariantError(f"利润台账 {ledger.ledger_id} 已关闭", code="LEDGER_CLOSED")
        acct = tx.require(CashAccount, self.account_id)
        if acct.status != "active":
            raise InvariantError(f"资金账户 {acct.account_id} 已冻结", code="ACCOUNT_FROZEN")
        outflow = _q2(self.cit_amount + self.dividend_amount)
        acct.balance = _q2(acct.balance - outflow)
        ledger.cumulative_pretax_profit = _q2(ledger.cumulative_pretax_profit + self.pretax_profit)
        ledger.cumulative_cit_paid = _q2(ledger.cumulative_cit_paid + self.cit_amount)
        ledger.cumulative_dividends_paid = _q2(ledger.cumulative_dividends_paid + self.dividend_amount)
        ledger.cumulative_retained_earnings = _q2(ledger.cumulative_retained_earnings + self.retained_amount)
        self.status = "distributed"

    @action(roles=("CapitalController", "admin"), description="取消未执行利润分配草稿单")
    def cancel(self) -> None:
        if self.status != "draft":
            raise InvariantError("仅草稿分配单可取消", code="DIST_NOT_DRAFT")
        self.status = "cancelled"


@mod_cap.invariant(
    code="STD_EQUITY_BPS_BOUNDS",
    description="活跃股东持股比例合计不得超过 10000 万分比（100%），且单户持股为正",
)
def inv_equity_register_bps(ctx: ReadContext) -> None:
    total_bps = 0
    for sh in ctx.query(EquityShareRegister):
        if sh.shareholder_sector not in _SHAREHOLDER_SECTORS:
            raise InvariantError(f"股权记录 {sh.share_id} 股东类型非法: {sh.shareholder_sector!r}", code="INVALID_SHAREHOLDER_SECTOR")
        if sh.ownership_bps <= 0 or sh.ownership_bps > 10000:
            raise InvariantError(f"股权记录 {sh.share_id} 持股万分比越界: {sh.ownership_bps}", code="INVALID_OWNERSHIP_BPS")
        if sh.status == "active":
            total_bps += sh.ownership_bps
    if total_bps > 10000:
        raise InvariantError(f"活跃股东合计持股 {total_bps} bps 超过 10000 bps (100%)", code="EQUITY_OVER_SUBSCRIBED")


@mod_cap.invariant(
    code="STD_RETAINED_EARNINGS_CONSERVATION",
    description="企业利润台账与分配单必须满足 税前利润 = 所得税 + 股息分红 + 留存收益 且各项非负",
)
def inv_retained_earnings_conservation(ctx: ReadContext) -> None:
    for led in ctx.query(RetainedEarningsLedger):
        if (
            led.cumulative_pretax_profit < Decimal("0.00")
            or led.cumulative_cit_paid < Decimal("0.00")
            or led.cumulative_dividends_paid < Decimal("0.00")
            or led.cumulative_retained_earnings < Decimal("0.00")
        ):
            raise InvariantError(f"利润台账 {led.ledger_id} 存在负值累计项", code="EARNINGS_LEDGER_NEGATIVE")
        rhs = _q2(led.cumulative_cit_paid + led.cumulative_dividends_paid + led.cumulative_retained_earnings)
        if _q2(led.cumulative_pretax_profit) != rhs:
            raise InvariantError(
                f"利润台账 {led.ledger_id} 守恒失衡: 税前 {led.cumulative_pretax_profit} != 分配合计 {rhs}",
                code="EARNINGS_CONSERVATION_DRIFT",
            )
    for d in ctx.query(ProfitDistributionDoc):
        if d.pretax_profit <= Decimal("0.00"):
            raise InvariantError(f"分配单 {d.dist_id} 税前利润必须大于零", code="INVALID_PRETAX_PROFIT")
        if d.cit_rate < Decimal("0.00") or d.cit_rate > Decimal("0.50"):
            raise InvariantError(f"分配单 {d.dist_id} 企业所得税率越界: {d.cit_rate}", code="INVALID_CIT_RATE")
        if d.payout_ratio < Decimal("0.00") or d.payout_ratio > Decimal("1.00"):
            raise InvariantError(f"分配单 {d.dist_id} 派息率越界: {d.payout_ratio}", code="INVALID_PAYOUT_RATIO")
        if _q2(d.cit_amount + d.dividend_amount + d.retained_amount) != _q2(d.pretax_profit):
            raise InvariantError(f"分配单 {d.dist_id} 税前利润拆分不平", code="PROFIT_SPLIT_MISMATCH")


@mod_cap.service
class CapitalEquityService(Service):
    """企业股权治理、利润分配与所得税申报服务"""

    @op(roles=("CapitalController", "admin"), description="开设企业留存收益与利润分配台账")
    def open_earnings_ledger(self, tx: TxContext, ledger_id: str, entity_name: str) -> str:
        tx.add(RetainedEarningsLedger(ledger_id=ledger_id, entity_name=entity_name, status="active"))
        return ledger_id

    @op(roles=("CapitalController", "admin"), description="登记企业股东及持股比例（万分比）")
    def register_shareholder(
        self,
        tx: TxContext,
        share_id: str,
        shareholder_id: Ref[BusinessParty],
        ownership_bps: int,
        shareholder_sector: str = "household",
    ) -> str:
        tx.require(BusinessParty, shareholder_id)
        tx.add(
            EquityShareRegister(
                share_id=share_id,
                shareholder_id=shareholder_id,
                shareholder_sector=shareholder_sector,
                ownership_bps=ownership_bps,
                status="active",
            )
        )
        return share_id

    @op(roles=("CapitalController", "admin"), description="申报会计期企业所得税与股东股息分配草稿单")
    def declare_profit_distribution(
        self,
        tx: TxContext,
        dist_id: str,
        ledger_id: Ref[RetainedEarningsLedger],
        period: str,
        pretax_profit: Decimal,
        cit_rate: Decimal,
        payout_ratio: Decimal,
        account_id: Ref[CashAccount],
    ) -> str:
        tx.require(RetainedEarningsLedger, ledger_id)
        tx.require(CashAccount, account_id)
        p = _q2(pretax_profit)
        if p <= Decimal("0.00"):
            raise InvariantError("税前利润必须大于零方可申报利润分配", code="INVALID_PRETAX_PROFIT")
        cit = _q2(p * Decimal(str(cit_rate)))
        net = _q2(p - cit)
        div = _q2(net * Decimal(str(payout_ratio)))
        ret = _q2(net - div)
        tx.add(
            ProfitDistributionDoc(
                dist_id=dist_id,
                ledger_id=ledger_id,
                period=period,
                pretax_profit=p,
                cit_rate=Decimal(str(cit_rate)),
                cit_amount=cit,
                net_profit=net,
                payout_ratio=Decimal(str(payout_ratio)),
                dividend_amount=div,
                retained_amount=ret,
                account_id=account_id,
                status="draft",
            )
        )
        return dist_id


@mod_cap.role
class CapitalController(Role):
    """资本与财务总监：负责股权登记、企业所得税申报及股东股息分配。"""

    allowed_actions = (
        CapitalEquityService.open_earnings_ledger,
        RetainedEarningsLedger.close_ledger,
        CapitalEquityService.register_shareholder,
        EquityShareRegister.retire,
        CapitalEquityService.declare_profit_distribution,
        ProfitDistributionDoc.distribute,
        ProfitDistributionDoc.cancel,
    )
    can_delegate_to = ("ClearingHouseProtocol", "PublicFiscalProtocol")

    @sop(trigger="会计期结账形成税前盈利，需计提企业所得税并向股东派发股息")
    def execute_profit_appropriation(self) -> str:
        """核验股权名册与现金流后计提企业所得税并派发股东股息，防止资本过度囤积抑制社会需求。"""
        return "核验盈利与股权比例后计提所得税并派发股息。"


capital_equity.flow(
    "capital_flow",
    title="企业利润计税与股权分红主流程",
    description="股权名册登记、企业所得税计提与股东股息回流及留存收益守恒闭环",
    entities=(EquityShareRegister, ProfitDistributionDoc, RetainedEarningsLedger),
    roles=(CapitalController,),
)

__all__ = [
    "capital_equity",
    "EquityShareRegister",
    "RetainedEarningsLedger",
    "ProfitDistributionDoc",
    "CapitalEquityService",
    "CapitalController",
]
