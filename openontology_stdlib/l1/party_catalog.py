"""OpenOntology Standard Library — L1 Root Master Data Pack (``party_catalog``).

Pure PIM root master-data ontology shared via diamond-safe ``extends`` across all
commercial L1 standard packs (``inventory_ledger``, ``order_to_cash``, ``procure_to_pay``).
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import ClassVar

from openontology import (
    Entity,
    InvariantError,
    Ontology,
    ReadContext,
    Role,
    Service,
    TxContext,
    action,
    field,
    op,
    sop,
)
from openontology.patterns import bind_non_negative_ledger_invariant

party_catalog = Ontology(
    "std_party_catalog",
    description="标准主数据目录：往来主体、商品服务目录、作业仓位与企业结算账户",
)

mod_catalog = party_catalog.module(
    "master_catalog",
    label="基础主数据目录",
    description="全企业复用的往来单位、商品服务目录、仓库场地与结算账户基础档案",
)

_PARTY_ROLES = ("customer", "supplier", "carrier", "both")


@mod_catalog.entity(kind="master", archetype="party")
class AccountingEntity(Entity):
    """法人核算主体档案：界定集团多法人财务核算边界与本位币。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "active": ("archived",),
        "archived": (),
    }

    entity_id: str = field(primary_key=True, description="法人核算主体编号")
    name: str = field(description="法人主体名称")
    base_currency: str = field(default="CNY", description="本位币种")
    status: str = field(default="active", index=True, description="主体状态")

    @action(roles=("CatalogSteward", "admin"), description="归档停用法核算主体")
    def archive(self) -> None:
        if self.status != "active":
            raise InvariantError(f"核算主体 {self.entity_id} 已归档", code="ACCOUNTING_ENTITY_ALREADY_ARCHIVED")
        self.status = "archived"


@mod_catalog.entity(kind="master", archetype="party")
class BusinessParty(Entity):
    """往来主体档案：统一管理客户、供应商与第三方承运方基础资料。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "active": ("suspended", "archived"),
        "suspended": ("active", "archived"),
        "archived": (),
    }

    party_id: str = field(primary_key=True, description="主体编号")
    name: str = field(description="主体名称")
    party_role: str = field(default="both", index=True, description="往来类型")
    credit_code: str = field(default="", description="统一社会信用代码")
    contact_name: str = field(default="", description="主联系人")
    contact_phone: str = field(default="", masked=True, description="联系电话")
    credit_limit: Decimal = field(default=Decimal("0.00"), description="授信额度")
    status: str = field(default="active", index=True, description="合作状态")

    @action(roles=("CatalogSteward", "admin"), description="暂停往来主体合作")
    def suspend(self, reason: str = "") -> None:
        if self.status != "active":
            raise InvariantError(f"主体 {self.party_id} 当前非启用状态，无法停用", code="PARTY_NOT_ACTIVE")
        self.status = "suspended"

    @action(roles=("CatalogSteward", "admin"), description="恢复往来主体合作")
    def reactivate(self) -> None:
        if self.status != "suspended":
            raise InvariantError(f"主体 {self.party_id} 当前非暂停状态，无法恢复", code="PARTY_NOT_SUSPENDED")
        self.status = "active"

    @action(roles=("CatalogSteward", "admin"), description="归档往来主体")
    def archive(self) -> None:
        self.status = "archived"


@mod_catalog.entity(kind="master", archetype="spec")
class CatalogItem(Entity):
    """标准商品与服务目录：统一维护计量单位、成本价、指导售价与最低控价红线。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "active": ("disabled", "archived"),
        "disabled": ("active", "archived"),
        "archived": (),
    }

    sku_code: str = field(primary_key=True, description="商品编码")
    name: str = field(description="商品名称")
    unit: str = field(default="件", description="计量单位")
    cost_price: Decimal = field(default=Decimal("0.00"), description="参考成本价")
    min_sale_price: Decimal = field(default=Decimal("0.00"), description="最低售价红线")
    list_price: Decimal = field(default=Decimal("0.00"), description="标准指导售价")
    status: str = field(default="active", index=True, description="目录状态")

    @action(roles=("CatalogSteward", "admin"), description="调整商品标准指导价与最低售价")
    def update_prices(
        self,
        *,
        cost_price: Decimal | None = None,
        min_sale_price: Decimal | None = None,
        list_price: Decimal | None = None,
    ) -> None:
        if cost_price is not None:
            self.cost_price = cost_price
        if min_sale_price is not None:
            self.min_sale_price = min_sale_price
        if list_price is not None:
            self.list_price = list_price

    @action(roles=("CatalogSteward", "admin"), description="停用商品目录项")
    def disable(self) -> None:
        self.status = "disabled"

    @action(roles=("CatalogSteward", "admin"), description="恢复启用商品目录项")
    def enable(self) -> None:
        self.status = "active"

    @action(roles=("CatalogSteward", "admin"), description="归档商品目录项")
    def archive(self) -> None:
        self.status = "archived"


@mod_catalog.entity(kind="master", archetype="asset")
class StorageSite(Entity):
    """作业仓库与库位档案：支持按组织分域隔离。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "active": ("disabled", "archived"),
        "disabled": ("active", "archived"),
        "archived": (),
    }

    site_id: str = field(primary_key=True, description="仓库编号")
    name: str = field(description="仓库名称")
    org: str = field(default="HQ", index=True, description="所属组织")
    status: str = field(default="active", index=True, description="仓库状态")

    @action(roles=("CatalogSteward", "admin"), description="停用仓库")
    def disable(self) -> None:
        self.status = "disabled"

    @action(roles=("CatalogSteward", "admin"), description="恢复启用仓库")
    def enable(self) -> None:
        self.status = "active"

    @action(roles=("CatalogSteward", "admin"), description="归档仓库")
    def archive(self) -> None:
        self.status = "archived"


@mod_catalog.entity(kind="ledger")
class CashAccount(Entity):
    """企业资金结算账户台账：维护各币种实有资金余额。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "active": ("frozen", "closed"),
        "frozen": ("active", "closed"),
        "closed": (),
    }

    account_id: str = field(primary_key=True, description="账户编号")
    name: str = field(description="账户名称")
    currency: str = field(default="CNY", description="结算币种")
    balance: Decimal = field(default=Decimal("0.00"), description="账户余额")
    status: str = field(default="active", index=True, description="账户状态")

    @action(roles=("CatalogSteward", "admin"), description="冻结资金结算账户")
    def freeze(self) -> None:
        self.status = "frozen"

    @action(roles=("CatalogSteward", "admin"), description="解冻资金结算账户")
    def unfreeze(self) -> None:
        self.status = "active"

    @action(roles=("CatalogSteward", "admin"), description="登记监管或司法强制执行扣划银行出账")
    def debit_enforcement_levy(self, amount: Decimal, levy_ref: str) -> None:
        if self.status == "closed":
            raise InvariantError(f"资金账户 {self.account_id} 已销户，不可扣划", code="ACCOUNT_CLOSED")
        if not levy_ref.strip():
            raise InvariantError("登记强制扣划必须提供执行文书编号", code="MISSING_LEVY_REF")
        amt = Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if amt <= Decimal("0.00"):
            raise InvariantError("强制扣划金额必须大于零", code="INVALID_LEVY_AMOUNT")
        if self.balance < amt:
            raise InvariantError(
                f"资金账户 {self.account_id} 余额 ({self.balance}) 不足扣划 ({amt})",
                code="INSUFFICIENT_ACCOUNT_BALANCE",
            )
        self.balance = (self.balance - amt).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    @action(roles=("CatalogSteward", "admin"), description="销户关闭余额为零的资金账户")
    def close_account(self) -> None:
        if self.balance != Decimal("0.00"):
            raise InvariantError(f"资金账户 {self.account_id} 仍有余额 {self.balance}，禁止销户", code="ACCOUNT_NON_ZERO_BALANCE")
        self.status = "closed"


@mod_catalog.invariant(code="STD_CASH_ACCOUNT_NON_NEGATIVE", description="企业资金结算账户余额不得为负且销户时必须归零")
def inv_cash_account_non_negative(ctx: ReadContext) -> None:
    for acct in ctx.query(CashAccount):
        if acct.balance < Decimal("0.00"):
            raise InvariantError(f"资金账户 {acct.account_id} 余额不可为负: {acct.balance}", code="CASH_ACCOUNT_NEGATIVE")
        if acct.status == "closed" and acct.balance != Decimal("0.00"):
            raise InvariantError(f"已销户资金账户 {acct.account_id} 余额必须为零", code="CLOSED_ACCOUNT_NON_ZERO")


@mod_catalog.invariant(code="STD_CATALOG_PRICE_ORDER", description="商品成本价、最低售价与指导售价必须非负且最低售价不得高于指导售价")
def inv_catalog_price_order(ctx: ReadContext) -> None:
    for item in ctx.query(CatalogItem):
        if item.cost_price < Decimal("0") or item.min_sale_price < Decimal("0") or item.list_price < Decimal("0"):
            raise InvariantError(f"商品 {item.sku_code} 价格不可为负", code="NEGATIVE_CATALOG_PRICE")
        if item.list_price > Decimal("0") and item.min_sale_price > item.list_price:
            raise InvariantError(
                f"商品 {item.sku_code} 最低售价 ({item.min_sale_price}) 不得高于指导售价 ({item.list_price})",
                code="MIN_PRICE_EXCEEDS_LIST_PRICE",
            )


@mod_catalog.service
class CatalogAdminService(Service):
    """主数据治理服务：统一登记法人主体、往来单位、商品、仓库与资金账户。"""

    @op(roles=("CatalogSteward", "admin"), description="登记法人核算主体档案")
    def register_accounting_entity(
        self,
        tx: TxContext,
        entity_id: str,
        name: str,
        base_currency: str = "CNY",
    ) -> str:
        tx.add(
            AccountingEntity(
                entity_id=entity_id,
                name=name,
                base_currency=base_currency.upper(),
                status="active",
            )
        )
        return entity_id

    @op(roles=("CatalogSteward", "admin"), description="登记往来主体基础档案")
    def register_party(
        self,
        tx: TxContext,
        party_id: str,
        name: str,
        party_role: str = "both",
        credit_code: str = "",
        contact_name: str = "",
        contact_phone: str = "",
        credit_limit: Decimal = Decimal("0.00"),
    ) -> str:
        if party_role not in _PARTY_ROLES:
            raise InvariantError(f"不支持的往来类型: {party_role!r}", code="INVALID_PARTY_ROLE")
        if credit_limit < Decimal("0.00"):
            raise InvariantError("授信额度不可为负", code="NEGATIVE_CREDIT_LIMIT")
        tx.add(
            BusinessParty(
                party_id=party_id,
                name=name,
                party_role=party_role,
                credit_code=credit_code,
                contact_name=contact_name,
                contact_phone=contact_phone,
                credit_limit=credit_limit,
                status="active",
            )
        )
        return party_id

    @op(roles=("CatalogSteward", "admin"), description="登记标准商品目录档案")
    def register_item(
        self,
        tx: TxContext,
        sku_code: str,
        name: str,
        unit: str = "件",
        cost_price: Decimal = Decimal("0.00"),
        min_sale_price: Decimal = Decimal("0.00"),
        list_price: Decimal = Decimal("0.00"),
    ) -> str:
        tx.add(
            CatalogItem(
                sku_code=sku_code,
                name=name,
                unit=unit,
                cost_price=cost_price,
                min_sale_price=min_sale_price,
                list_price=list_price,
                status="active",
            )
        )
        return sku_code

    @op(roles=("CatalogSteward", "admin"), description="登记作业仓库档案")
    def register_site(self, tx: TxContext, site_id: str, name: str, org: str = "HQ") -> str:
        tx.add(StorageSite(site_id=site_id, name=name, org=org, status="active"))
        return site_id

    @op(roles=("CatalogSteward", "admin"), description="开立企业资金结算账户")
    def open_cash_account(
        self,
        tx: TxContext,
        account_id: str,
        name: str,
        currency: str = "CNY",
        opening_balance: Decimal = Decimal("0.00"),
    ) -> str:
        tx.add(
            CashAccount(
                account_id=account_id,
                name=name,
                currency=currency.upper(),
                balance=opening_balance,
                status="active",
            )
        )
        return account_id


@mod_catalog.role
class CatalogSteward(Role):
    """主数据管理员：负责企业往来主体、商品价格、仓库与结算账户档案治理。"""

    allowed_actions = (
        CatalogAdminService.register_accounting_entity,
        CatalogAdminService.register_party,
        CatalogAdminService.register_item,
        CatalogAdminService.register_site,
        CatalogAdminService.open_cash_account,
        AccountingEntity.archive,
        BusinessParty.suspend,
        BusinessParty.reactivate,
        BusinessParty.archive,
        CatalogItem.update_prices,
        CatalogItem.disable,
        CatalogItem.enable,
        CatalogItem.archive,
        StorageSite.disable,
        StorageSite.enable,
        StorageSite.archive,
        CashAccount.freeze,
        CashAccount.unfreeze,
        CashAccount.debit_enforcement_levy,
        CashAccount.close_account,
    )

    @sop(trigger="新增或变更往来主体、商品指导价、仓库与结算账户")
    def maintain_master_data(self) -> str:
        """核验基础档案编码唯一性、价格上下限与状态后执行登记或调整。"""
        return "核验编码唯一性与价格上下限后执行主数据维护。"


__all__ = [
    "party_catalog",
    "AccountingEntity",
    "BusinessParty",
    "CatalogItem",
    "StorageSite",
    "CashAccount",
    "CatalogAdminService",
    "CatalogSteward",
]
