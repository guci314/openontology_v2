"""基础档案与分仓库存台账模块（master_data）。

包含 4 类主数据对象（kind="master"）与 1 类库存余额台账（kind="ledger"），
提供纯业务建档、资料维护与库存盘点校准服务（零外部同步字段与孪生动作）。
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, ClassVar

from openontology import (
    Entity,
    InvariantError,
    ReadContext,
    Ref,
    Service,
    TxContext,
    action,
    field,
    op,
)

from ._onto import PartnerTypeLiteral, _q2, _stock_key, m_master


@m_master.entity(kind="master")
class Product(Entity):
    """商品档案：维护商品条码、规格型号、计量单位、销售参考价、最低售价、采购参考成本与启停状态。"""

    product_id: str = field(primary_key=True, auto_generate=True, id_prefix="PRD-", description="商品编号")
    barcode: str = field(index=True, description="商品条码")
    name: str = field(description="商品名称")
    spec: str = field(default="", description="规格型号")
    unit: str = field(default="件", description="计量单位")
    # ref_sale_price 排在价格字段首位，采购成本命名为 ref_purchase_cost，避免销售开单误带采购成本。
    ref_sale_price: Decimal = field(default=Decimal("0.00"), description="参考销售价（元）")
    min_sale_price: Decimal = field(default=Decimal("0.00"), description="最低售价（元）")
    ref_purchase_cost: Decimal = field(default=Decimal("0.00"), description="参考采购成本（元）")
    status: str = field(
        default="active",
        choices=("active", "disabled", "archived"),
        choice_labels={"active": "启用", "disabled": "停用", "archived": "已归档"},
        description="启用状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "active": ("disabled", "archived"),
        "disabled": ("active", "archived"),
        "archived": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "active": "启用",
        "disabled": "停用",
        "archived": "已归档",
    }

    @action(roles=("OperationsManager", "admin"))
    def update_profile(
        self,
        tx: TxContext,
        *,
        barcode: Annotated[str, field(default="", description="商品条码（留空不改）")] = "",
        name: Annotated[str, field(default="", description="商品名称（留空不改）")] = "",
        spec: Annotated[str | None, field(default=None, description="规格型号")] = None,
        unit: Annotated[str, field(default="", description="计量单位（留空不改）")] = "",
        ref_sale_price: Annotated[Decimal | None, field(default=None, description="参考销售价（元）")] = None,
        min_sale_price: Annotated[Decimal | None, field(default=None, description="最低售价（元）")] = None,
        ref_purchase_cost: Annotated[Decimal | None, field(default=None, description="参考采购成本（元）")] = None,
        status: Annotated[str, field(default="", description="启用状态（留空不改）")] = "",
    ) -> None:
        """维护商品基础档案：更新条码、名称、规格、单位、指导价与启停状态。"""
        if self.status == "archived":
            raise InvariantError("已归档商品不允许修改资料", code="PRODUCT_ARCHIVED")
        if barcode.strip():
            self.barcode = barcode.strip()
        if name.strip():
            self.name = name.strip()
        if spec is not None:
            self.spec = spec.strip()
        if unit.strip():
            self.unit = unit.strip()
        sp = _q2(ref_sale_price) if ref_sale_price is not None else _q2(self.ref_sale_price)
        mp = _q2(min_sale_price) if min_sale_price is not None else _q2(self.min_sale_price)
        pc = _q2(ref_purchase_cost) if ref_purchase_cost is not None else _q2(self.ref_purchase_cost)
        if pc < Decimal("0.00") or sp < Decimal("0.00") or mp < Decimal("0.00"):
            raise InvariantError("商品价格与成本不能为负数", code="INVALID_PRODUCT_PRICE")
        if sp > Decimal("0.00") and mp > sp:
            raise InvariantError("最低售价不能高于参考销售价", code="MIN_PRICE_EXCEEDS_SALE_PRICE")
        self.ref_sale_price = sp
        self.min_sale_price = mp
        self.ref_purchase_cost = pc
        if status in ("active", "disabled"):
            self.status = status

    @action(roles=("OperationsManager", "admin"))
    def update_pricing(
        self,
        tx: TxContext,
        *,
        ref_sale_price: Annotated[Decimal, field(description="参考销售价（元）")],
        min_sale_price: Annotated[Decimal, field(description="最低售价（元）")],
        ref_purchase_cost: Annotated[Decimal, field(description="参考采购成本（元）")],
    ) -> None:
        """调整商品指导价与采购参考成本：更新销售参考价、最低售价红线与采购参考成本。"""
        if self.status == "archived":
            raise InvariantError("已归档商品不允许调整价格", code="PRODUCT_ARCHIVED")
        sp = _q2(ref_sale_price)
        mp = _q2(min_sale_price)
        pc = _q2(ref_purchase_cost)
        if pc < Decimal("0.00") or sp < Decimal("0.00") or mp < Decimal("0.00"):
            raise InvariantError("商品价格与成本不能为负数", code="INVALID_PRODUCT_PRICE")
        if sp > Decimal("0.00") and mp > sp:
            raise InvariantError("最低售价不能高于参考销售价", code="MIN_PRICE_EXCEEDS_SALE_PRICE")
        self.ref_sale_price = sp
        self.min_sale_price = mp
        self.ref_purchase_cost = pc

    @action(roles=("OperationsManager", "admin"), requires_confirm=True)
    def disable(self, tx: TxContext) -> None:
        """停用商品：停用后禁止在新单据中选用该商品。"""
        if self.status != "active":
            raise InvariantError("仅启用状态的商品可停用", code="PRODUCT_NOT_ACTIVE")
        self.status = "disabled"

    @action(roles=("OperationsManager", "admin"))
    def enable(self, tx: TxContext) -> None:
        """恢复启用商品：将已停用商品重新设为启用。"""
        if self.status != "disabled":
            raise InvariantError("仅停用状态的商品可恢复启用", code="PRODUCT_NOT_DISABLED")
        self.status = "active"

    @action(roles=("OperationsManager", "admin"), requires_confirm=True)
    def archive(self, tx: TxContext) -> None:
        """归档商品：永久封存该商品档案，不可逆转。"""
        if self.status == "archived":
            raise InvariantError("商品已归档", code="PRODUCT_ALREADY_ARCHIVED")
        self.status = "archived"


@m_master.entity(kind="master")
class Warehouse(Entity):
    """仓库档案：维护仓库编码、名称、地址、默认仓标记与启停状态。"""

    warehouse_id: str = field(primary_key=True, auto_generate=True, id_prefix="WH-", description="仓库编号")
    code: str = field(index=True, description="仓库编码")
    name: str = field(description="仓库名称")
    address: str = field(default="", description="仓库地址")
    is_default: bool = field(default=False, description="是否默认仓库")
    status: str = field(
        default="active",
        choices=("active", "disabled", "archived"),
        choice_labels={"active": "启用", "disabled": "停用", "archived": "已归档"},
        description="启用状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "active": ("disabled", "archived"),
        "disabled": ("active", "archived"),
        "archived": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "active": "启用",
        "disabled": "停用",
        "archived": "已归档",
    }

    @action(roles=("OperationsManager", "admin"))
    def update_profile(
        self,
        tx: TxContext,
        *,
        code: Annotated[str, field(default="", description="仓库编码（留空不改）")] = "",
        name: Annotated[str, field(default="", description="仓库名称（留空不改）")] = "",
        address: Annotated[str | None, field(default=None, description="仓库地址")] = None,
        is_default: Annotated[bool | None, field(default=None, description="是否默认仓库")] = None,
        status: Annotated[str, field(default="", description="启用状态（留空不改）")] = "",
    ) -> None:
        """维护仓库基础档案：更新仓库编码、名称、地址、默认标记与启停状态。"""
        if self.status == "archived":
            raise InvariantError("已归档仓库不允许修改资料", code="WAREHOUSE_ARCHIVED")
        if code.strip():
            self.code = code.strip()
        if name.strip():
            self.name = name.strip()
        if address is not None:
            self.address = address.strip()
        if is_default is not None:
            self.is_default = bool(is_default)
        if status in ("active", "disabled"):
            self.status = status

    @action(roles=("OperationsManager", "admin"), requires_confirm=True)
    def disable(self, tx: TxContext) -> None:
        """停用仓库：停用后禁止作为新单据的出入库仓库。"""
        if self.status != "active":
            raise InvariantError("仅启用状态的仓库可停用", code="WAREHOUSE_NOT_ACTIVE")
        self.status = "disabled"

    @action(roles=("OperationsManager", "admin"))
    def enable(self, tx: TxContext) -> None:
        """恢复启用仓库：将已停用仓库重新设为启用。"""
        if self.status != "disabled":
            raise InvariantError("仅停用状态的仓库可恢复启用", code="WAREHOUSE_NOT_DISABLED")
        self.status = "active"

    @action(roles=("OperationsManager", "admin"), requires_confirm=True)
    def archive(self, tx: TxContext) -> None:
        """归档仓库：永久封存该仓库档案，不可逆转。"""
        if self.status == "archived":
            raise InvariantError("仓库已归档", code="WAREHOUSE_ALREADY_ARCHIVED")
        self.status = "archived"


@m_master.entity(kind="master")
class Partner(Entity):
    """往来单位：统一管理供应商、客户与兼营单位档案及累计应收应付欠款。"""

    partner_id: str = field(primary_key=True, auto_generate=True, id_prefix="PRT-", description="往来单位编号")
    code: str = field(index=True, description="单位编码")
    name: str = field(description="单位名称")
    partner_type: PartnerTypeLiteral = field(
        default="customer",
        choices=("supplier", "customer", "both"),
        choice_labels={"supplier": "供应商", "customer": "客户", "both": "兼营"},
        description="单位类型",
    )
    contact_name: str = field(default="", description="联系人")
    contact_phone: str = field(default="", masked=True, description="联系电话")
    receivable_balance: Decimal = field(default=Decimal("0.00"), description="累计应收欠款（元）")
    payable_balance: Decimal = field(default=Decimal("0.00"), description="累计应付欠款（元）")
    status: str = field(
        default="active",
        choices=("active", "disabled", "archived"),
        choice_labels={"active": "启用", "disabled": "停用", "archived": "已归档"},
        description="启用状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "active": ("disabled", "archived"),
        "disabled": ("active", "archived"),
        "archived": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "active": "启用",
        "disabled": "停用",
        "archived": "已归档",
    }

    @action(roles=("OperationsManager", "admin"))
    def update_profile(
        self,
        tx: TxContext,
        *,
        code: Annotated[str, field(default="", description="单位编码（留空不改）")] = "",
        name: Annotated[str, field(default="", description="单位名称（留空不改）")] = "",
        partner_type: Annotated[PartnerTypeLiteral | None, field(default=None, description="单位类型")] = None,
        contact_name: Annotated[str | None, field(default=None, description="联系人")] = None,
        contact_phone: Annotated[str, field(default="", description="联系电话（留空不改）")] = "",
        receivable_balance: Annotated[Decimal | None, field(default=None, description="累计应收欠款（元）")] = None,
        payable_balance: Annotated[Decimal | None, field(default=None, description="累计应付欠款（元）")] = None,
        status: Annotated[str, field(default="", description="启用状态（留空不改）")] = "",
    ) -> None:
        """维护往来单位基础档案：更新编码、名称、类型、联络信息与往来余额。"""
        if self.status == "archived":
            raise InvariantError("已归档往来单位不可修改资料", code="PARTNER_ARCHIVED")
        if code.strip():
            self.code = code.strip()
        if name.strip():
            self.name = name.strip()
        if partner_type is not None:
            if partner_type not in ("supplier", "customer", "both"):
                raise InvariantError("往来单位类型无效", code="INVALID_PARTNER_TYPE")
            self.partner_type = partner_type
        if contact_name is not None:
            self.contact_name = contact_name.strip()
        if contact_phone.strip():
            self.contact_phone = contact_phone.strip()
        if receivable_balance is not None:
            self.receivable_balance = _q2(receivable_balance)
        if payable_balance is not None:
            self.payable_balance = _q2(payable_balance)
        if status in ("active", "disabled"):
            self.status = status

    @action(roles=("ProcurementSpecialist", "SalesSpecialist", "OperationsManager", "admin"))
    def update_contact(
        self,
        tx: TxContext,
        *,
        contact_name: Annotated[str, field(description="联系人姓名")],
        contact_phone: Annotated[str, field(default="", description="联系电话（留空不改）")] = "",
    ) -> None:
        """更新往来单位联系人：维护客户或供应商最新对接人信息。"""
        if self.status == "archived":
            raise InvariantError("已归档往来单位不可修改联系人", code="PARTNER_ARCHIVED")
        clean_name = contact_name.strip()
        if not clean_name:
            raise InvariantError("联系人姓名不能为空", code="EMPTY_CONTACT_NAME")
        self.contact_name = clean_name
        if contact_phone.strip():
            self.contact_phone = contact_phone.strip()

    @action(roles=("OperationsManager", "admin"), requires_confirm=True)
    def disable(self, tx: TxContext) -> None:
        """停用往来单位：停用后禁止为其开具新单据。"""
        if self.status != "active":
            raise InvariantError("仅启用状态的往来单位可停用", code="PARTNER_NOT_ACTIVE")
        self.status = "disabled"

    @action(roles=("OperationsManager", "admin"))
    def enable(self, tx: TxContext) -> None:
        """恢复启用往来单位：将已停用往来单位重新设为启用。"""
        if self.status != "disabled":
            raise InvariantError("仅停用状态的往来单位可恢复启用", code="PARTNER_NOT_DISABLED")
        self.status = "active"

    @action(roles=("OperationsManager", "admin"), requires_confirm=True)
    def archive(self, tx: TxContext) -> None:
        """归档往来单位：永久停止业务往来并归档，不可逆转。"""
        if self.status == "archived":
            raise InvariantError("往来单位已归档", code="PARTNER_ALREADY_ARCHIVED")
        self.status = "archived"


@m_master.entity(kind="master")
class SettlementAccount(Entity):
    """结算账户：维护资金结算账户编号、名称、当前余额与启停状态。"""

    account_id: str = field(primary_key=True, auto_generate=True, id_prefix="ACC-", description="账户编号")
    account_no: str = field(index=True, description="账户编码")
    name: str = field(description="账户名称")
    current_balance: Decimal = field(default=Decimal("0.00"), description="当前余额（元）")
    is_default: bool = field(default=False, description="是否默认账户")
    status: str = field(
        default="active",
        choices=("active", "disabled", "archived"),
        choice_labels={"active": "启用", "disabled": "停用", "archived": "已归档"},
        description="启用状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "active": ("disabled", "archived"),
        "disabled": ("active", "archived"),
        "archived": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "active": "启用",
        "disabled": "停用",
        "archived": "已归档",
    }

    @action(roles=("FinanceAccountant", "OperationsManager", "admin"))
    def update_profile(
        self,
        tx: TxContext,
        *,
        account_no: Annotated[str, field(default="", description="账户编码（留空不改）")] = "",
        name: Annotated[str, field(default="", description="账户名称（留空不改）")] = "",
        current_balance: Annotated[Decimal | None, field(default=None, description="当前余额（元）")] = None,
        is_default: Annotated[bool | None, field(default=None, description="是否默认账户")] = None,
        status: Annotated[str, field(default="", description="启用状态（留空不改）")] = "",
    ) -> None:
        """维护结算账户资料：更新编码、名称、余额、默认标记与启停状态。"""
        if self.status == "archived":
            raise InvariantError("已归档结算账户不允许修改资料", code="ACCOUNT_ARCHIVED")
        if account_no.strip():
            self.account_no = account_no.strip()
        if name.strip():
            self.name = name.strip()
        if current_balance is not None:
            bal = _q2(current_balance)
            if bal < Decimal("0.00"):
                raise InvariantError("结算账户余额不能为负数", code="NEGATIVE_ACCOUNT_BALANCE")
            self.current_balance = bal
        if is_default is not None:
            self.is_default = bool(is_default)
        if status in ("active", "disabled"):
            self.status = status

    @action(roles=("FinanceAccountant", "OperationsManager", "admin"), requires_confirm=True)
    def disable(self, tx: TxContext) -> None:
        """停用结算账户：停用后禁止在新财务单据中选用该账户。"""
        if self.status != "active":
            raise InvariantError("仅启用状态的结算账户可停用", code="ACCOUNT_NOT_ACTIVE")
        self.status = "disabled"

    @action(roles=("FinanceAccountant", "OperationsManager", "admin"))
    def enable(self, tx: TxContext) -> None:
        """恢复启用结算账户：将已停用账户重新设为启用。"""
        if self.status != "disabled":
            raise InvariantError("仅停用状态的结算账户可恢复启用", code="ACCOUNT_NOT_DISABLED")
        self.status = "active"

    @action(roles=("FinanceAccountant", "OperationsManager", "admin"), requires_confirm=True)
    def archive(self, tx: TxContext) -> None:
        """归档结算账户：永久封存结算账户，不可逆转。"""
        if self.status == "archived":
            raise InvariantError("结算账户已归档", code="ACCOUNT_ALREADY_ARCHIVED")
        self.status = "archived"


@m_master.entity(kind="ledger")
class WarehouseStock(Entity):
    """分仓库存台账：记录各商品在指定仓库的当前可用库存数量与参考单位成本。"""

    stock_id: str = field(primary_key=True, description="库存台账编号")
    product_id: Ref[Product] = field(index=True, description="商品")
    warehouse_id: Ref[Warehouse] = field(index=True, description="仓库")
    available_qty: Decimal = field(default=Decimal("0.00"), description="当前可用库存数量")
    ref_unit_cost: Decimal = field(default=Decimal("0.00"), description="参考单位成本（元）")
    updated_at: datetime | None = field(default=None, nullable=True, description="最近变动时间")


# =====================================================================
# 共享库存与采购参考成本纯领域辅助函数
# =====================================================================
def _adjust_stock(
    tx: TxContext,
    *,
    warehouse_id: str,
    product_id: str,
    delta_qty: Decimal,
    unit_cost: Decimal | None = None,
    negative_error_code: str = "INSUFFICIENT_STOCK",
    negative_error_prefix: str = "库存不足",
) -> WarehouseStock:
    """原子增减指定仓库的商品可用库存，严守非负库存红线。"""
    key = _stock_key(warehouse_id, product_id)
    stock = tx.get(WarehouseStock, key)
    current = _q2(stock.available_qty) if stock is not None else Decimal("0.00")
    next_qty = _q2(current + _q2(delta_qty))
    if next_qty < Decimal("0.00"):
        product = tx.get(Product, product_id)
        warehouse = tx.get(Warehouse, warehouse_id)
        p_name = product.name if product is not None else product_id
        w_name = warehouse.name if warehouse is not None else warehouse_id
        raise InvariantError(
            f"{negative_error_prefix}：仓库「{w_name}」商品「{p_name}」当前可用库存 {current}，变动量 {_q2(delta_qty)}，变动后将低于零",
            code=negative_error_code,
        )
    if stock is None:
        product = tx.require(Product, product_id)
        stock = WarehouseStock(
            stock_id=key,
            product_id=product_id,
            warehouse_id=warehouse_id,
            available_qty=next_qty,
            ref_unit_cost=_q2(unit_cost) if unit_cost is not None else _q2(product.ref_purchase_cost),
            updated_at=tx.now,
        )
        tx.add(stock)
    else:
        stock.available_qty = next_qty
        if unit_cost is not None and _q2(unit_cost) > Decimal("0.00"):
            stock.ref_unit_cost = _q2(unit_cost)
        stock.updated_at = tx.now
    return stock


def _get_available_qty(ctx: ReadContext, warehouse_id: str, product_id: str) -> Decimal:
    stock = ctx.get(WarehouseStock, _stock_key(warehouse_id, product_id))
    return _q2(stock.available_qty) if stock is not None else Decimal("0.00")


def _resolve_purchase_rate(product: Product, buy_rate: Decimal | None) -> Decimal:
    """解析采购明细单价：手填时校验大于零；留空时自动沿用商品参考采购成本。"""
    if buy_rate is not None:
        rate = _q2(buy_rate)
        if rate <= Decimal("0.00"):
            raise InvariantError(f"商品「{product.name}」的采购单价必须大于零", code="INVALID_LINE_VALUE")
        return rate
    fallback = _q2(product.ref_purchase_cost)
    if fallback <= Decimal("0.00"):
        raise InvariantError(
            f"商品「{product.name}」未维护有效的参考采购成本，请手动填写采购单价",
            code="MISSING_REF_PURCHASE_COST",
        )
    return fallback


@m_master.service
class MasterDataService(Service):
    """基础档案与库存台账服务：负责商品、仓库、往来单位、结算账户建档及库存盘点校准。"""

    @op(readonly=False, roles=("OperationsManager", "admin"))
    def register_product(
        self,
        tx: TxContext,
        *,
        barcode: Annotated[str, field(description="商品条码")],
        name: Annotated[str, field(description="商品名称")],
        spec: Annotated[str, field(default="", description="规格型号")] = "",
        unit: Annotated[str, field(default="件", description="计量单位")] = "件",
        ref_sale_price: Annotated[Decimal, field(default=Decimal("0.00"), description="参考销售价（元）")] = Decimal("0.00"),
        min_sale_price: Annotated[Decimal, field(default=Decimal("0.00"), description="最低售价（元）")] = Decimal("0.00"),
        ref_purchase_cost: Annotated[Decimal, field(default=Decimal("0.00"), description="参考采购成本（元）")] = Decimal("0.00"),
        status: Annotated[str, field(default="active", description="启用状态")] = "active",
        product_id: Annotated[str, field(default="", description="商品编号（留空自动生成）")] = "",
    ) -> str:
        """登记商品档案：新增基础商品信息、参考售价、最低售价红线与采购参考成本。"""
        clean_name = name.strip()
        if not clean_name:
            raise InvariantError("商品名称不能为空", code="EMPTY_PRODUCT_NAME")
        sp, mp, pc = _q2(ref_sale_price), _q2(min_sale_price), _q2(ref_purchase_cost)
        if pc < Decimal("0.00") or sp < Decimal("0.00") or mp < Decimal("0.00"):
            raise InvariantError("商品价格与成本不能为负数", code="INVALID_PRODUCT_PRICE")
        if sp > Decimal("0.00") and mp > sp:
            raise InvariantError("最低售价不能高于参考销售价", code="MIN_PRICE_EXCEEDS_SALE_PRICE")
        norm_status = "active" if status == "active" else "disabled"
        resolved_id = product_id.strip() or tx.generate_id(Product)
        tx.add(
            Product(
                product_id=resolved_id,
                barcode=barcode.strip() or resolved_id,
                name=clean_name,
                spec=spec.strip(),
                unit=unit.strip() or "件",
                ref_sale_price=sp,
                min_sale_price=mp,
                ref_purchase_cost=pc,
                status=norm_status,
            )
        )
        return resolved_id

    @op(readonly=False, roles=("OperationsManager", "admin"))
    def register_warehouse(
        self,
        tx: TxContext,
        *,
        code: Annotated[str, field(description="仓库编码")],
        name: Annotated[str, field(description="仓库名称")],
        address: Annotated[str, field(default="", description="仓库地址")] = "",
        is_default: Annotated[bool, field(default=False, description="是否默认仓库")] = False,
        status: Annotated[str, field(default="active", description="启用状态")] = "active",
        warehouse_id: Annotated[str, field(default="", description="仓库编号（留空自动生成）")] = "",
    ) -> str:
        """登记仓库档案：新增启用状态的仓库信息。"""
        clean_name = name.strip()
        if not clean_name:
            raise InvariantError("仓库名称不能为空", code="EMPTY_WAREHOUSE_NAME")
        norm_status = "active" if status == "active" else "disabled"
        resolved_id = warehouse_id.strip() or tx.generate_id(Warehouse)
        tx.add(
            Warehouse(
                warehouse_id=resolved_id,
                code=code.strip() or resolved_id,
                name=clean_name,
                address=address.strip(),
                is_default=bool(is_default),
                status=norm_status,
            )
        )
        return resolved_id

    @op(readonly=False, roles=("OperationsManager", "admin"))
    def register_partner(
        self,
        tx: TxContext,
        *,
        code: Annotated[str, field(description="单位编码")],
        name: Annotated[str, field(description="单位名称")],
        partner_type: Annotated[PartnerTypeLiteral, field(description="单位类型")],
        contact_name: Annotated[str, field(default="", description="联系人")] = "",
        contact_phone: Annotated[str, field(default="", description="联系电话")] = "",
        receivable_balance: Annotated[Decimal, field(default=Decimal("0.00"), description="期初应收欠款（元）")] = Decimal("0.00"),
        payable_balance: Annotated[Decimal, field(default=Decimal("0.00"), description="期初应付欠款（元）")] = Decimal("0.00"),
        status: Annotated[str, field(default="active", description="启用状态")] = "active",
        partner_id: Annotated[str, field(default="", description="往来单位编号（留空自动生成）")] = "",
    ) -> str:
        """登记往来单位档案：新增供应商、客户或兼营单位。"""
        clean_name = name.strip()
        if not clean_name:
            raise InvariantError("往来单位名称不能为空", code="EMPTY_PARTNER_NAME")
        if partner_type not in ("supplier", "customer", "both"):
            raise InvariantError("往来单位类型无效", code="INVALID_PARTNER_TYPE")
        norm_status = "active" if status == "active" else "disabled"
        resolved_id = partner_id.strip() or tx.generate_id(Partner)
        tx.add(
            Partner(
                partner_id=resolved_id,
                code=code.strip() or resolved_id,
                name=clean_name,
                partner_type=partner_type,
                contact_name=contact_name.strip(),
                contact_phone=contact_phone.strip(),
                receivable_balance=_q2(receivable_balance),
                payable_balance=_q2(payable_balance),
                status=norm_status,
            )
        )
        return resolved_id

    @op(readonly=False, roles=("OperationsManager", "admin"))
    def register_settlement_account(
        self,
        tx: TxContext,
        *,
        account_no: Annotated[str, field(description="账户编码")],
        name: Annotated[str, field(description="账户名称")],
        opening_balance: Annotated[Decimal | None, field(default=None, description="期初余额（元）")] = None,
        current_balance: Annotated[Decimal | None, field(default=None, description="当前余额（元）")] = None,
        is_default: Annotated[bool, field(default=False, description="是否默认账户")] = False,
        status: Annotated[str, field(default="active", description="启用状态")] = "active",
        account_id: Annotated[str, field(default="", description="账户编号（留空自动生成）")] = "",
    ) -> str:
        """登记结算账户档案：新增资金账户并录入非负期初余额。"""
        clean_name = name.strip()
        if not clean_name:
            raise InvariantError("结算账户名称不能为空", code="EMPTY_ACCOUNT_NAME")
        raw_bal = current_balance if current_balance is not None else (opening_balance if opening_balance is not None else Decimal("0.00"))
        bal = _q2(raw_bal)
        if bal < Decimal("0.00"):
            raise InvariantError("结算账户期初余额不能为负数", code="NEGATIVE_ACCOUNT_BALANCE")
        norm_status = "active" if status == "active" else "disabled"
        resolved_id = account_id.strip() or tx.generate_id(SettlementAccount)
        tx.add(
            SettlementAccount(
                account_id=resolved_id,
                account_no=account_no.strip() or resolved_id,
                name=clean_name,
                current_balance=bal,
                is_default=bool(is_default),
                status=norm_status,
            )
        )
        return resolved_id

    @op(readonly=False, roles=("OperationsManager", "WarehouseKeeper", "admin"))
    def record_stock_count(
        self,
        tx: TxContext,
        *,
        warehouse_id: Annotated[Ref[Warehouse], field(description="仓库")],
        product_id: Annotated[Ref[Product], field(description="商品")],
        available_qty: Annotated[Decimal, field(description="盘点可用库存数量")],
        ref_unit_cost: Annotated[Decimal, field(default=Decimal("0.00"), description="参考单位成本（元）")] = Decimal("0.00"),
    ) -> str:
        """登记分仓库存盘点校准：初始化或按实盘结果校准指定仓库商品可用库存。"""
        tx.require(Warehouse, warehouse_id)
        tx.require(Product, product_id)
        qty = _q2(available_qty)
        if qty < Decimal("0.00"):
            raise InvariantError("库存数量不能为负数", code="NEGATIVE_STOCK")
        key = _stock_key(warehouse_id, product_id)
        existing = tx.get(WarehouseStock, key)
        if existing is None:
            tx.add(
                WarehouseStock(
                    stock_id=key,
                    product_id=product_id,
                    warehouse_id=warehouse_id,
                    available_qty=qty,
                    ref_unit_cost=_q2(ref_unit_cost),
                    updated_at=tx.now,
                )
            )
        else:
            existing.available_qty = qty
            if _q2(ref_unit_cost) > Decimal("0.00"):
                existing.ref_unit_cost = _q2(ref_unit_cost)
            existing.updated_at = tx.now
        return key


@m_master.invariant(code="NEGATIVE_STOCK")
def check_stock_non_negative(tx: ReadContext) -> None:
    """所有仓库中任意商品的可用库存数量严禁为负数。"""
    for st in tx.query(WarehouseStock):
        if _q2(st.available_qty) < Decimal("0.00"):
            raise InvariantError(
                f"库存台账 {st.stock_id} 可用库存为负（{st.available_qty}），违反严禁负库存红线",
                code="NEGATIVE_STOCK",
            )


@m_master.invariant(code="NEGATIVE_ACCOUNT_BALANCE")
def check_account_balance_non_negative(tx: ReadContext) -> None:
    """所有结算账户的当前余额严禁透支为负数。"""
    for acc in tx.query(SettlementAccount):
        if _q2(acc.current_balance) < Decimal("0.00"):
            raise InvariantError(
                f"结算账户「{acc.name}」余额为负（{acc.current_balance}），违反严禁透支红线",
                code="NEGATIVE_ACCOUNT_BALANCE",
            )
