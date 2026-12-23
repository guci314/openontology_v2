"""OpenOntology Standard Library — L1 Household & Final Consumption Pack (``household_economy``).

Extends ``party_catalog`` monotonically and implements ``LaborSupplyProtocol``
(``proto-labor@1.0.0``). Closes the macroeconomic circular flow of value & income:
* Supplies labor to enterprises (``StdLaborSupplyService`` -> ``HouseholdLaborDelivery``)
* Receives wages and public fiscal transfers (``HouseholdTransferReceipt``)
* Purchases finished consumer goods and performs **final consumption**
  (``HouseholdPurchaseOrder.consume`` -> ``HouseholdWellbeingLedger.cumulative_utility``),
  retiring physical stock and naturally regenerating demand for subsequent periods!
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
from openontology.protocols import (
    ClearingHouseProtocol,
    ExchangeCounterpartyProtocol,
    LaborSupplyProtocol,
    LaborTimesheetDTO,
    PublicFiscalProtocol,
)
from .party_catalog import CashAccount, CatalogItem, party_catalog


def _q2(val: Decimal) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


household_economy = Ontology(
    "std_household_economy",
    description="标准居民与最终消费（Household Economy）：劳动供给、工资与转移支付入账及消费效用核销闭环",
    extends=(party_catalog,),
)
household_economy.use(ExchangeCounterpartyProtocol)
household_economy.use(ClearingHouseProtocol)
household_economy.use(PublicFiscalProtocol)

mod_hh = household_economy.module(
    "household_economy",
    label="居民劳动与最终消费",
    description="居民劳动供给确认、工资与民生补贴入账及最终消费核销转化为效用闭环",
)


@mod_hh.entity(kind="ledger")
class HouseholdWellbeingLedger(Entity):
    """居民福利与收支累计台账：追踪劳动供给工时、工资与转移支付收入、消费支出及累计生活效用。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "active": ("archived",),
        "archived": (),
    }

    household_id: str = field(primary_key=True, description="居民账户编号")
    name: str = field(description="居民户或社区名称")
    default_account_id: Ref[CashAccount] = field(index=True, description="默认收支资金账户")
    total_labor_hours_supplied: Decimal = field(default=Decimal("0"), description="累计供给工时")
    total_wages_earned: Decimal = field(default=Decimal("0.00"), description="累计实收工资")
    total_dividends_received: Decimal = field(default=Decimal("0.00"), description="累计实收股权股息")
    total_transfers_received: Decimal = field(default=Decimal("0.00"), description="累计公共转移支付")
    total_consumption_spend: Decimal = field(default=Decimal("0.00"), description="累计消费支出")
    cumulative_utility: Decimal = field(default=Decimal("0.00"), description="累计最终消费效用")
    status: str = field(default="active", index=True, description="居民档案状态")

    @action(roles=("HouseholdMember", "admin"), description="归档居民福利台账")
    def archive(self) -> None:
        self.status = "archived"


@mod_hh.entity(kind="document")
class HouseholdLaborDelivery(Entity):
    """居民劳动交付凭证：记录企业验收的工时，工资清分到账后核销入账。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "recorded": ("settled",),
        "settled": (),
    }

    timesheet_ref: str = field(primary_key=True, description="工时凭证号")
    household_id: Ref[HouseholdWellbeingLedger] = field(index=True, description="所属居民户")
    employer_org: str = field(index=True, description="用工企业")
    skill_code: str = field(description="提供工种")
    hours: Decimal = field(description="验收工时")
    gross_wage: Decimal = field(description="应收工资")
    currency: str = field(default="CNY", description="币种")
    status: str = field(default="recorded", index=True, description="结算状态")

    @action(roles=("HouseholdMember", "admin"), description="确认工资到账并计入居民资金账户与福利台账")
    def settle_wage(self, tx: TxContext) -> None:
        if self.status != "recorded":
            raise InvariantError(f"劳动凭证 {self.timesheet_ref} 仅已登记状态可确认到账", code="LABOR_NOT_RECORDED")
        hh = tx.require(HouseholdWellbeingLedger, self.household_id)
        acct = tx.require(CashAccount, hh.default_account_id)
        if acct.status != "active":
            raise InvariantError(f"居民资金户 {acct.account_id} 已冻结", code="ACCOUNT_FROZEN")
        acct.balance = _q2(acct.balance + self.gross_wage)
        hh.total_labor_hours_supplied = hh.total_labor_hours_supplied + self.hours
        hh.total_wages_earned = _q2(hh.total_wages_earned + self.gross_wage)
        self.status = "settled"


@mod_hh.entity(kind="document")
class HouseholdPurchaseOrder(Entity):
    """居民最终消费采购单：付款提货后执行最终消费核销，将实物转化为居民效用。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "draft": ("paid", "cancelled"),
        "paid": ("consumed",),
        "consumed": (),
        "cancelled": (),
    }

    purchase_id: str = field(primary_key=True, description="消费订单号")
    household_id: Ref[HouseholdWellbeingLedger] = field(index=True, description="消费居民户")
    seller_org: str = field(index=True, description="卖方企业")
    sku_code: Ref[CatalogItem] = field(index=True, description="消费品编码")
    qty: Decimal = field(description="购买数量")
    unit_price: Decimal = field(description="成交单价")
    total_amount: Decimal = field(description="消费总金额")
    account_id: Ref[CashAccount] = field(index=True, description="付款资金账户")
    utility_realized: Decimal = field(default=Decimal("0.00"), description="核销实现效用")
    status: str = field(default="draft", index=True, description="消费单状态")

    @action(roles=("HouseholdMember", "admin"), description="支付消费货款并签收消费品")
    def pay_and_receive(self, tx: TxContext) -> None:
        if self.status != "draft":
            raise InvariantError(f"消费单 {self.purchase_id} 仅草稿可付款", code="HH_PO_NOT_DRAFT")
        hh = tx.require(HouseholdWellbeingLedger, self.household_id)
        acct = tx.require(CashAccount, self.account_id)
        if acct.status != "active":
            raise InvariantError(f"居民资金户 {acct.account_id} 已冻结", code="ACCOUNT_FROZEN")
        acct.balance = _q2(acct.balance - self.total_amount)
        hh.total_consumption_spend = _q2(hh.total_consumption_spend + self.total_amount)
        self.status = "paid"

    @action(roles=("HouseholdMember", "admin"), description="执行最终消费核销并转化为生活效用")
    def consume(self, tx: TxContext, utility_per_unit: Decimal = Decimal("1.00")) -> None:
        if self.status != "paid":
            raise InvariantError(f"消费单 {self.purchase_id} 仅已付款收货状态可消费核销", code="HH_PO_NOT_PAID")
        if utility_per_unit <= Decimal("0"):
            raise InvariantError("单位消费效用必须大于零", code="INVALID_UTILITY_VALUE")
        hh = tx.require(HouseholdWellbeingLedger, self.household_id)
        util = _q2(self.qty * utility_per_unit)
        self.utility_realized = util
        hh.cumulative_utility = _q2(hh.cumulative_utility + util)
        self.status = "consumed"

    @action(roles=("HouseholdMember", "admin"), description="取消未付款消费草稿单")
    def cancel(self) -> None:
        if self.status != "draft":
            raise InvariantError(f"消费单 {self.purchase_id} 仅草稿可取消", code="HH_PO_NOT_DRAFT")
        self.status = "cancelled"


@mod_hh.entity(kind="document")
class HouseholdTransferReceipt(Entity):
    """公共转移支付与民生补贴入账单：承接公共财政回流资金。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "draft": ("received", "cancelled"),
        "received": (),
        "cancelled": (),
    }

    transfer_id: str = field(primary_key=True, description="转移支付单号")
    household_id: Ref[HouseholdWellbeingLedger] = field(index=True, description="收款居民户")
    source_org: str = field(index=True, description="拨付机构")
    program_code: str = field(description="财政项目编码")
    amount: Decimal = field(description="补贴金额")
    account_id: Ref[CashAccount] = field(index=True, description="收款资金账户")
    status: str = field(default="draft", index=True, description="入账状态")

    @action(roles=("HouseholdMember", "admin"), description="确认公共转移支付到账")
    def receive(self, tx: TxContext) -> None:
        if self.status != "draft":
            raise InvariantError(f"转移支付单 {self.transfer_id} 仅草稿可确认到账", code="TRANSFER_NOT_DRAFT")
        hh = tx.require(HouseholdWellbeingLedger, self.household_id)
        acct = tx.require(CashAccount, self.account_id)
        if acct.status != "active":
            raise InvariantError(f"居民资金户 {acct.account_id} 已冻结", code="ACCOUNT_FROZEN")
        acct.balance = _q2(acct.balance + self.amount)
        hh.total_transfers_received = _q2(hh.total_transfers_received + self.amount)
        self.status = "received"

    @action(roles=("HouseholdMember", "admin"), description="取消转移支付草稿单")
    def cancel(self) -> None:
        if self.status != "draft":
            raise InvariantError("仅草稿转移支付单可取消", code="TRANSFER_NOT_DRAFT")
        self.status = "cancelled"


@mod_hh.entity(kind="document")
class HouseholdDividendReceipt(Entity):
    """企业股权股息分红入账单：承接企业向居民股东派发的资本回报。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "draft": ("received", "cancelled"),
        "received": (),
        "cancelled": (),
    }

    dividend_id: str = field(primary_key=True, description="股息入账单号")
    household_id: Ref[HouseholdWellbeingLedger] = field(index=True, description="收款居民户")
    issuer_org: str = field(index=True, description="分红企业")
    period: str = field(index=True, description="分红会计期")
    amount: Decimal = field(description="股息金额")
    account_id: Ref[CashAccount] = field(index=True, description="收款资金账户")
    status: str = field(default="draft", index=True, description="入账状态")

    @action(roles=("HouseholdMember", "admin"), description="确认企业股权股息分红到账")
    def receive(self, tx: TxContext) -> None:
        if self.status != "draft":
            raise InvariantError(f"股息单 {self.dividend_id} 仅草稿可确认到账", code="DIVIDEND_NOT_DRAFT")
        hh = tx.require(HouseholdWellbeingLedger, self.household_id)
        acct = tx.require(CashAccount, self.account_id)
        if acct.status != "active":
            raise InvariantError(f"居民资金户 {acct.account_id} 已冻结", code="ACCOUNT_FROZEN")
        acct.balance = _q2(acct.balance + self.amount)
        hh.total_dividends_received = _q2(hh.total_dividends_received + self.amount)
        self.status = "received"

    @action(roles=("HouseholdMember", "admin"), description="取消未入账股息草稿单")
    def cancel(self) -> None:
        if self.status != "draft":
            raise InvariantError("仅草稿股息单可取消", code="DIVIDEND_NOT_DRAFT")
        self.status = "cancelled"


@mod_hh.invariant(
    code="STD_HOUSEHOLD_WELLBEING_NON_NEGATIVE",
    description="居民福利台账所有累计劳动、收入、股息、消费与效用指标均不得为负",
)
def inv_household_wellbeing_non_negative(ctx: ReadContext) -> None:
    for hh in ctx.query(HouseholdWellbeingLedger):
        if (
            hh.total_labor_hours_supplied < Decimal("0")
            or hh.total_wages_earned < Decimal("0.00")
            or hh.total_dividends_received < Decimal("0.00")
            or hh.total_transfers_received < Decimal("0.00")
            or hh.total_consumption_spend < Decimal("0.00")
            or hh.cumulative_utility < Decimal("0.00")
        ):
            raise InvariantError(f"居民台账 {hh.household_id} 出现负值累计项", code="HOUSEHOLD_LEDGER_NEGATIVE")


@mod_hh.service
class HouseholdEconomyService(Service):
    """居民部门收支与消费管理服务"""

    @op(roles=("HouseholdMember", "admin"), description="登记居民部门福利与资金台账")
    def register_household(
        self,
        tx: TxContext,
        household_id: str,
        name: str,
        default_account_id: Ref[CashAccount],
    ) -> str:
        tx.require(CashAccount, default_account_id)
        tx.add(
            HouseholdWellbeingLedger(
                household_id=household_id,
                name=name,
                default_account_id=default_account_id,
                status="active",
            )
        )
        return household_id

    @op(roles=("HouseholdMember", "admin"), description="创建居民最终消费采购草稿单")
    def create_consumer_purchase(
        self,
        tx: TxContext,
        purchase_id: str,
        household_id: Ref[HouseholdWellbeingLedger],
        seller_org: str,
        sku_code: Ref[CatalogItem],
        qty: Decimal,
        unit_price: Decimal,
        account_id: Ref[CashAccount],
    ) -> str:
        tx.require(HouseholdWellbeingLedger, household_id)
        tx.require(CatalogItem, sku_code)
        tx.require(CashAccount, account_id)
        if qty <= Decimal("0") or unit_price <= Decimal("0.00"):
            raise InvariantError("消费数量与单价必须大于零", code="INVALID_PURCHASE_TERMS")
        tx.add(
            HouseholdPurchaseOrder(
                purchase_id=purchase_id,
                household_id=household_id,
                seller_org=seller_org,
                sku_code=sku_code,
                qty=qty,
                unit_price=_q2(unit_price),
                total_amount=_q2(qty * unit_price),
                account_id=account_id,
                status="draft",
            )
        )
        return purchase_id

    @op(roles=("HouseholdMember", "admin"), description="登记公共转移支付或民生补贴草稿单")
    def record_transfer_receipt(
        self,
        tx: TxContext,
        transfer_id: str,
        household_id: Ref[HouseholdWellbeingLedger],
        source_org: str,
        program_code: str,
        amount: Decimal,
        account_id: Ref[CashAccount],
    ) -> str:
        tx.require(HouseholdWellbeingLedger, household_id)
        tx.require(CashAccount, account_id)
        if amount <= Decimal("0.00"):
            raise InvariantError("转移支付金额必须大于零", code="INVALID_TRANSFER_AMOUNT")
        tx.add(
            HouseholdTransferReceipt(
                transfer_id=transfer_id,
                household_id=household_id,
                source_org=source_org,
                program_code=program_code,
                amount=_q2(amount),
                account_id=account_id,
                status="draft",
            )
        )
        return transfer_id

    @op(roles=("HouseholdMember", "admin"), description="登记企业股权分红股息草稿单")
    def record_dividend_receipt(
        self,
        tx: TxContext,
        dividend_id: str,
        household_id: Ref[HouseholdWellbeingLedger],
        issuer_org: str,
        period: str,
        amount: Decimal,
        account_id: Ref[CashAccount],
    ) -> str:
        tx.require(HouseholdWellbeingLedger, household_id)
        tx.require(CashAccount, account_id)
        if amount <= Decimal("0.00"):
            raise InvariantError("股息金额必须大于零", code="INVALID_DIVIDEND_AMOUNT")
        tx.add(
            HouseholdDividendReceipt(
                dividend_id=dividend_id,
                household_id=household_id,
                issuer_org=issuer_org,
                period=period,
                amount=_q2(amount),
                account_id=account_id,
                status="draft",
            )
        )
        return dividend_id


@mod_hh.service
class StdLaborSupplyService(Service, LaborSupplyProtocol):
    """标准跨组织劳动供给公开服务（实现 proto-labor@1.0.0）。"""

    @op(description="接收用工企业工时验收确认并登记应收工资凭证（幂等）")
    def confirm_work_delivery(
        self,
        tx: TxContext,
        timesheet_ref: str,
        employer_org: str,
        worker_org: str,
        skill_code: str,
        hours: Decimal,
        gross_wage: Decimal,
        currency: str = "CNY",
    ) -> LaborTimesheetDTO:
        existing = tx.get(HouseholdLaborDelivery, timesheet_ref)
        if existing is not None:
            return LaborTimesheetDTO(
                timesheet_ref=existing.timesheet_ref,
                employer_org=existing.employer_org,
                worker_org=existing.household_id,
                skill_code=existing.skill_code,
                hours=existing.hours,
                gross_wage=existing.gross_wage,
                currency=existing.currency,
                status=existing.status,
            )
        if hours <= Decimal("0") or gross_wage <= Decimal("0.00"):
            raise InvariantError("验收工时与工资必须大于零", code="INVALID_LABOR_DELIVERY")
        tx.require(HouseholdWellbeingLedger, worker_org)
        rec = HouseholdLaborDelivery(
            timesheet_ref=timesheet_ref,
            household_id=worker_org,
            employer_org=employer_org,
            skill_code=skill_code,
            hours=hours,
            gross_wage=_q2(gross_wage),
            currency=currency.upper(),
            status="recorded",
        )
        tx.add(rec)
        return LaborTimesheetDTO(
            timesheet_ref=rec.timesheet_ref,
            employer_org=rec.employer_org,
            worker_org=rec.household_id,
            skill_code=rec.skill_code,
            hours=rec.hours,
            gross_wage=rec.gross_wage,
            currency=rec.currency,
            status=rec.status,
        )

    @op(readonly=True, description="查询劳动交付凭证状态")
    def get_labor_record(self, tx: ReadContext, timesheet_ref: str) -> LaborTimesheetDTO:
        rec = tx.require(HouseholdLaborDelivery, timesheet_ref)
        return LaborTimesheetDTO(
            timesheet_ref=rec.timesheet_ref,
            employer_org=rec.employer_org,
            worker_org=rec.household_id,
            skill_code=rec.skill_code,
            hours=rec.hours,
            gross_wage=rec.gross_wage,
            currency=rec.currency,
            status=rec.status,
        )


@mod_hh.role
class HouseholdMember(Role):
    """居民代表：负责确认劳动工资入账、领取公共转移支付、采购消费品并完成最终消费核销。"""

    allowed_actions = (
        HouseholdEconomyService.register_household,
        HouseholdWellbeingLedger.archive,
        HouseholdLaborDelivery.settle_wage,
        HouseholdEconomyService.create_consumer_purchase,
        HouseholdPurchaseOrder.pay_and_receive,
        HouseholdPurchaseOrder.consume,
        HouseholdPurchaseOrder.cancel,
        HouseholdEconomyService.record_transfer_receipt,
        HouseholdTransferReceipt.receive,
        HouseholdTransferReceipt.cancel,
        HouseholdEconomyService.record_dividend_receipt,
        HouseholdDividendReceipt.receive,
        HouseholdDividendReceipt.cancel,
    )
    can_delegate_to = ("ExchangeCounterpartyProtocol", "ClearingHouseProtocol", "PublicFiscalProtocol")

    @sop(trigger="收到企业工资、公共转移支付或需要采购消费品满足生活需求")
    def manage_household_cycle(self) -> str:
        """确认工资与补贴入账后按预算采购生活消费品并执行消费核销。"""
        return "确认工资与转移支付入账后，采购生活消费品并执行最终消费核销。"


household_economy.flow(
    "household_flow",
    title="居民劳动供给与最终消费主流程",
    description="劳动交付确认、工资与民生补贴入账、采购消费品及最终消费效用核销闭环",
    entities=(HouseholdLaborDelivery, HouseholdDividendReceipt, HouseholdTransferReceipt, HouseholdPurchaseOrder, HouseholdWellbeingLedger),
    roles=(HouseholdMember,),
)

__all__ = [
    "household_economy",
    "HouseholdWellbeingLedger",
    "HouseholdLaborDelivery",
    "HouseholdPurchaseOrder",
    "HouseholdTransferReceipt",
    "HouseholdDividendReceipt",
    "HouseholdEconomyService",
    "StdLaborSupplyService",
    "HouseholdMember",
]
