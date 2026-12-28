"""极简咖啡店业务本体（Pure PIM）—— 用于演示自然人跨世界双句柄上岗。

包含 3 个核心业务对象 + 1 个吧台核心服务 + 1 个咖啡师岗位 + 2 条业务红线：
- ``DrinkMenuItem``（kind="master"）：门店常备饮品菜单，支持上架在售与售罄下架；
- ``CafeRegister``（kind="ledger"）：门店收银台账，严守「现金余额 == 期初备用金 + 累计营收 - 累计退单退款 - 累计已发工资」且永不为负；
- ``CoffeeOrder``（kind="document"）：咖啡点单凭证，支持出杯前撤单与已出杯误操作退单退款（``PENDING -> SERVED -> REFUNDED`` / ``PENDING -> CANCELLED``）；
- ``CafeCounterService``：开台、维护饮品菜单、接单、出杯收银、撤单、已出杯退单退款、支取当班工资与经营汇总查询；
- ``BaristaRole``：咖啡师岗位，同时声明岗位操作指引与绩效目标。

零数据库、零网络、零运行态耦合，可独立运行，也可接受任意 ``NaturalPerson`` 跨世界上岗履职。
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Annotated, Any, ClassVar, Optional

from openontology import (
    Entity,
    InvariantError,
    Ontology,
    ReadContext,
    Ref,
    Role,
    Service,
    ServiceInterface,
    TxContext,
    field,
    objective,
    op,
    readonly,
    sop,
)

_ZERO = Decimal("0.00")

_DEFAULT_MENU_ITEMS: tuple[tuple[str, Decimal], ...] = (
    ("冰美式", Decimal("22.00")),
    ("热拿铁", Decimal("28.00")),
    ("燕麦拿铁", Decimal("35.00")),
    ("澳白咖啡", Decimal("42.00")),
    ("手冲瑰夏", Decimal("68.00")),
)


def _q2(val: Any) -> Decimal:
    return Decimal(str(val if val is not None else "0")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


mini_cafe = Ontology(
    "mini_cafe",
    description="极简咖啡店门店收银系统：开台、菜单点单、出杯收银、误单退款与当班发薪",
)


@mini_cafe.entity(kind="master")
class DrinkMenuItem(Entity):
    """门店饮品菜单：维护常备饮品名称、标准售价与在售状态，点单时可直接勾选。"""

    item_id: str = field(primary_key=True, auto_generate=True, id_prefix="MENU-", description="饮品编号")
    drink_name: str = field(description="饮品名称")
    unit_price: Decimal = field(description="标准售价（元）")
    status: str = field(
        default="ON_SALE",
        choices=("ON_SALE", "SOLD_OUT"),
        choice_labels={"ON_SALE": "在售", "SOLD_OUT": "暂售罄"},
        index=True,
        description="售卖状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "ON_SALE": ("SOLD_OUT",),
        "SOLD_OUT": ("ON_SALE",),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "ON_SALE": "在售",
        "SOLD_OUT": "暂售罄",
    }


@mini_cafe.entity(kind="ledger")
class CafeRegister(Entity):
    """门店收银台账：追踪备用金、营业收入、退单退款、已发工资与实时现金余额。"""

    register_id: str = field(primary_key=True, auto_generate=True, id_prefix="REG-", description="收银台编号")
    shop_name: str = field(default="巷口极简咖啡店", description="门店名称")
    opening_cash: Decimal = field(default=_ZERO, description="期初备用金（元）")
    total_revenue: Decimal = field(default=_ZERO, description="累计营业收入（元）")
    total_refunds: Decimal = field(default=_ZERO, description="累计退单退款（元）")
    total_wages_paid: Decimal = field(default=_ZERO, description="累计已清算工资（元）")
    wages_in_transit: Decimal = field(default=_ZERO, description="在途待清算工资（元）")
    cash_balance: Decimal = field(default=_ZERO, description="当前现金余额（元）")
    orders_served: int = field(default=0, description="累计有效出杯单数")


@mini_cafe.entity(kind="document")
class CoffeeOrder(Entity):
    """咖啡销售订单：记录饮品、售价与制作履约状态。"""

    order_id: str = field(primary_key=True, auto_generate=True, id_prefix="CUP-", description="订单编号")
    register_id: Ref[CafeRegister] = field(index=True, description="所属收银台")
    menu_item_id: Optional[Ref[DrinkMenuItem]] = field(default=None, index=True, description="所选菜单饮品")
    customer_name: str = field(description="顾客称呼")
    drink_name: str = field(description="饮品名称")
    price: Decimal = field(description="单价（元）")
    served_by_actor: str = field(default="", description="出杯咖啡师")
    cancel_reason: str = field(default="", description="取消原因")
    refund_reason: str = field(default="", description="退单退款原因")
    status: str = field(
        default="PENDING",
        choices=("PENDING", "SERVED", "CANCELLED", "REFUNDED"),
        choice_labels={
            "PENDING": "待制作",
            "SERVED": "已出杯收银",
            "CANCELLED": "已取消",
            "REFUNDED": "已退单退款",
        },
        index=True,
        description="订单状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "PENDING": ("SERVED", "CANCELLED"),
        "SERVED": ("REFUNDED",),
        "CANCELLED": (),
        "REFUNDED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "PENDING": "待制作",
        "SERVED": "已出杯收银",
        "CANCELLED": "已取消",
        "REFUNDED": "已退单退款",
    }


@mini_cafe.entity(kind="document")
class BaristaAssignment(Entity):
    """门店联邦上岗聘任单：记录外部自然人世界实例绑定至门店咖啡师岗位的在岗状态与累计发薪。"""

    assignment_id: str = field(primary_key=True, auto_generate=True, id_prefix="EMP-", description="聘任单编号")
    barista_name: str = field(description="咖啡师姓名")
    person_id: str = field(index=True, description="自然人编号")
    person_world_uri: str = field(index=True, description="自然人世界标识")
    hourly_wage: Decimal = field(default=Decimal("25.00"), description="约定小时工资（元）")
    total_wages_remitted: Decimal = field(default=_ZERO, description="累计联动实发工资（元）")
    dismiss_reason: str = field(default="", description="解绑或离岗原因")
    status: str = field(
        default="PENDING",
        choices=("PENDING", "ACTIVE", "REJECTED", "REVOKED"),
        choice_labels={
            "PENDING": "待对端确认",
            "ACTIVE": "在岗履职",
            "REJECTED": "对端拒收",
            "REVOKED": "已离岗解绑",
        },
        index=True,
        description="上岗状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "PENDING": ("ACTIVE", "REJECTED", "REVOKED"),
        "ACTIVE": ("REVOKED",),
        "REJECTED": (),
        "REVOKED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "PENDING": "待对端确认",
        "ACTIVE": "在岗履职",
        "REJECTED": "对端拒收",
        "REVOKED": "已离岗解绑",
    }


@mini_cafe.entity(kind="document")
class WageRemittance(Entity):
    """跨世界发薪清算凭证：追踪发薪资金从在途待清算到明确入账或明确拒收退回的完整守恒闭环。"""

    remittance_id: str = field(primary_key=True, auto_generate=True, id_prefix="PAY-", description="发薪清算单号")
    register_id: Ref[CafeRegister] = field(index=True, description="付款收银台")
    assignment_id: Ref[BaristaAssignment] = field(index=True, description="对应在岗聘任单")
    person_id: str = field(index=True, description="收款自然人编号")
    barista_name: str = field(description="收款自然人姓名")
    amount: Decimal = field(description="发薪金额（元）")
    idempotency_key: str = field(index=True, description="跨世界幂等清算键")
    reject_reason: str = field(default="", description="明确拒收退回原因")
    status: str = field(
        default="IN_TRANSIT",
        choices=("IN_TRANSIT", "SETTLED", "REJECTED_REFUNDED"),
        choice_labels={
            "IN_TRANSIT": "在途待清算",
            "SETTLED": "已入账清算",
            "REJECTED_REFUNDED": "拒收已退回",
        },
        index=True,
        description="清算状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "IN_TRANSIT": ("SETTLED", "REJECTED_REFUNDED"),
        "SETTLED": (),
        "REJECTED_REFUNDED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "IN_TRANSIT": "在途待清算",
        "SETTLED": "已入账清算",
        "REJECTED_REFUNDED": "拒收已退回",
    }


@mini_cafe.service_interface
class WorkerDirectoryInterface(ServiceInterface):
    """外部主体名录与薪酬结算接口（Service Slot · RFC-0010）：只读检索公开名片，并经事务发件箱完成聘任、发薪与停岗通知。"""

    @readonly
    def list_available_workers(
        self,
        query: Annotated[str, field(default="", description="姓名或编号关键词（留空查全部）")] = "",
    ) -> list[dict[str, str]]:
        """查询可聘任外部主体：只读检索公开非敏感名片（不含个人存款或隐私资产）。"""
        ...

    def accept_role_binding(
        self,
        binding_id: Annotated[str, field(description="聘任单编号")],
        person_id: Annotated[str, field(description="自然人编号")],
        employer_org: Annotated[str, field(description="雇主机构")],
        role_name: Annotated[str, field(description="上岗岗位")],
        hourly_wage: Annotated[Decimal, field(description="小时工资（元）")],
        contracted_hours: Annotated[Decimal, field(description="约定工时")],
    ) -> dict[str, Any]:
        """向外部主体世界投递上岗绑定通知。"""
        ...

    def receive_payroll_credit(
        self,
        idempotency_key: Annotated[str, field(description="幂等清算键")],
        person_id: Annotated[str, field(description="收款自然人编号")],
        amount: Annotated[Decimal, field(description="发薪金额（元）")],
        memo: Annotated[str, field(description="发薪摘要")],
        remittance_id: Annotated[str, field(default="", description="发薪清算单号")] = "",
        register_id: Annotated[str, field(default="", description="付款收银台")] = "",
        assignment_id: Annotated[str, field(default="", description="对应聘任单")] = "",
    ) -> dict[str, Any]:
        """向外部主体世界幂等投递薪酬入账凭证。"""
        ...

    def notify_binding_revoked(
        self,
        person_id: Annotated[str, field(description="自然人编号")],
        employer_org: Annotated[str, field(description="雇主机构")],
        role_name: Annotated[str, field(description="上岗岗位")],
        reason: Annotated[str, field(description="解绑原因")],
        binding_id: Annotated[str, field(default="", description="聘任单编号")] = "",
    ) -> dict[str, Any]:
        """向外部主体世界投递解聘停岗通知。"""
        ...


@mini_cafe.invariant(
    code="BARISTA_ASSIGNMENT_VALID_WAGE",
    description="门店上岗聘任单红线：小时工资必须大于零且累计实发工资非负",
)
def inv_barista_assignment_valid_wage(ctx: ReadContext) -> None:
    for rec in ctx.query(BaristaAssignment):
        if _q2(rec.hourly_wage) <= _ZERO:
            raise InvariantError(f"聘任单 {rec.assignment_id} 小时工资必须大于零", code="INVALID_HOURLY_WAGE")
        if _q2(rec.total_wages_remitted) < _ZERO:
            raise InvariantError(f"聘任单 {rec.assignment_id} 累计发薪不得为负", code="INVALID_REMITTED_WAGE")


@mini_cafe.invariant(
    code="CAFE_REGISTER_CASH_CONSERVATION",
    description="门店收银账目平衡规则：现金余额非负，且等于期初备用金加累计营收减退单退款、已清算工资与在途待清算工资",
)
def inv_cafe_register_cash_conservation(ctx: ReadContext) -> None:
    for reg in ctx.query(CafeRegister):
        if _q2(reg.cash_balance) < _ZERO or _q2(reg.wages_in_transit) < _ZERO:
            raise InvariantError(f"收银台 {reg.register_id} 现金或在途工资余额不得为负", code="CAFE_NEGATIVE_CASH")
        if _q2(reg.total_refunds) < _ZERO or _q2(reg.total_refunds) > _q2(reg.total_revenue):
            raise InvariantError(
                f"收银台 {reg.register_id} 累计退单退款异常（不得为负或超过累计营收）",
                code="CAFE_INVALID_REFUND_TOTAL",
            )
        expected = _q2(reg.opening_cash + reg.total_revenue - reg.total_refunds - reg.total_wages_paid - reg.wages_in_transit)
        if _q2(reg.cash_balance) != expected:
            raise InvariantError(
                f"收银台 {reg.register_id} 账实不平：余额 {reg.cash_balance:.2f} != 期望 {expected:.2f}",
                code="CAFE_REGISTER_CASH_CONSERVATION",
            )


@mini_cafe.invariant(
    code="DRINK_MENU_POSITIVE_PRICE",
    description="门店饮品菜单定价规则：每款饮品的标准售价必须大于零",
)
def inv_drink_menu_positive_price(ctx: ReadContext) -> None:
    for item in ctx.query(DrinkMenuItem):
        if _q2(item.unit_price) <= _ZERO:
            raise InvariantError(f"菜单饮品「{item.drink_name}」售价必须大于零", code="INVALID_MENU_PRICE")


@mini_cafe.service
class CafeCounterService(Service):
    """咖啡店吧台核心服务：处理开台、菜单管理、点单、出杯收银、撤单、退单退款与发薪记账。"""

    @op(readonly=False, roles=("BaristaRole", "admin"))
    def open_register(
        self,
        tx: TxContext,
        *,
        shop_name: Annotated[str, field(default="巷口极简咖啡店", description="门店名称")] = "巷口极简咖啡店",
        opening_cash: Annotated[Decimal, field(default=Decimal("1000.00"), description="期初备用金（元）")] = Decimal("1000.00"),
    ) -> dict[str, Any]:
        """开启门店收银台：录入期初备用金，并在首次开台时自动备好常备饮品菜单。"""
        amt = _q2(opening_cash)
        if amt < _ZERO:
            raise InvariantError("期初备用金不得为负数", code="INVALID_OPENING_CASH")
        clean_shop = shop_name.strip() or "巷口极简咖啡店"
        for existing_reg in tx.query(CafeRegister):
            if existing_reg.shop_name.strip() == clean_shop:
                raise InvariantError(
                    f"门店「{clean_shop}」已存在收银台（{existing_reg.register_id}），请勿重复开台",
                    code="DUPLICATE_SHOP_REGISTER",
                )
        reg = CafeRegister(
            register_id=tx.generate_id(CafeRegister),
            shop_name=clean_shop,
            opening_cash=amt,
            total_revenue=_ZERO,
            total_refunds=_ZERO,
            total_wages_paid=_ZERO,
            wages_in_transit=_ZERO,
            cash_balance=amt,
            orders_served=0,
        )
        tx.add(reg)
        existing_menu = list(tx.query(DrinkMenuItem))
        if not existing_menu:
            for d_name, d_price in _DEFAULT_MENU_ITEMS:
                tx.add(
                    DrinkMenuItem(
                        item_id=tx.generate_id(DrinkMenuItem),
                        drink_name=d_name,
                        unit_price=d_price,
                        status="ON_SALE",
                    )
                )
            menu_count = len(_DEFAULT_MENU_ITEMS)
        else:
            menu_count = len(existing_menu)
        return {
            "收银台编号": reg.register_id,
            "当前现金余额（元）": f"{reg.cash_balance:.2f}",
            "常备饮品数": menu_count,
        }

    @op(readonly=False, roles=("BaristaRole", "admin"))
    def add_menu_item(
        self,
        tx: TxContext,
        *,
        drink_name: Annotated[str, field(description="饮品名称（如 生椰拿铁）")],
        unit_price: Annotated[Decimal, field(description="标准售价（元，须大于零）")],
    ) -> dict[str, Any]:
        """新增常备饮品到菜单：上架后点单时可直接点选并带出标准售价。"""
        clean_name = drink_name.strip()
        if not clean_name:
            raise InvariantError("饮品名称不能为空", code="MENU_NAME_REQUIRED")
        px = _q2(unit_price)
        if px <= _ZERO:
            raise InvariantError("饮品标准售价必须大于零", code="INVALID_MENU_PRICE")
        for existing in tx.query(DrinkMenuItem):
            if existing.drink_name == clean_name:
                raise InvariantError(f"菜单中已存在饮品「{clean_name}」，请勿重复添加", code="DUPLICATE_MENU_ITEM")
        item = DrinkMenuItem(
            item_id=tx.generate_id(DrinkMenuItem),
            drink_name=clean_name,
            unit_price=px,
            status="ON_SALE",
        )
        tx.add(item)
        return {"饮品编号": item.item_id, "饮品名称": item.drink_name, "标准售价（元）": f"{px:.2f}", "售卖状态": "在售"}

    @op(readonly=False, roles=("BaristaRole", "admin"))
    def set_menu_item_status(
        self,
        tx: TxContext,
        *,
        item_id: Annotated[Ref.with_price(DrinkMenuItem, "unit_price"), field(description="菜单饮品")],
        target_status: Annotated[
            str,
            field(
                choices=("ON_SALE", "SOLD_OUT"),
                choice_labels={"ON_SALE": "恢复在售", "SOLD_OUT": "标记暂售罄"},
                description="调整后的售卖状态",
            ),
        ],
    ) -> dict[str, Any]:
        """调整菜单饮品在售状态：原料用完可标记暂售罄，补货后再恢复在售。"""
        item = tx.require(DrinkMenuItem, item_id)
        if target_status not in ("ON_SALE", "SOLD_OUT"):
            raise InvariantError("仅支持切换为「在售」或「暂售罄」", code="INVALID_MENU_STATUS")
        if item.status == target_status:
            label = "在售" if target_status == "ON_SALE" else "暂售罄"
            raise InvariantError(f"饮品「{item.drink_name}」当前已经是{label}状态", code="MENU_STATUS_UNCHANGED")
        item.status = target_status
        label = "在售" if target_status == "ON_SALE" else "暂售罄"
        return {"饮品编号": item.item_id, "饮品名称": item.drink_name, "当前售卖状态": label}

    @op(readonly=False, roles=("BaristaRole", "admin"))
    def place_order(
        self,
        tx: TxContext,
        *,
        register_id: Annotated[Ref.with_price(CafeRegister, "cash_balance"), field(description="所属收银台")],
        customer_name: Annotated[str, field(default="散客", description="顾客称呼（默认散客）")] = "散客",
        menu_item_id: Annotated[
            Optional[Ref.where(DrinkMenuItem, status="ON_SALE", price_field="unit_price")],
            field(default=None, description="点选常备饮品（选好后可不填下方自定义饮品与单价）"),
        ] = None,
        drink_name: Annotated[str, field(default="", description="自定义饮品名称（未点选菜单时填写）")] = "",
        price: Annotated[Optional[Decimal], field(default=None, description="单价（元，点选菜单时留空则自动按菜单价）")] = None,
    ) -> dict[str, Any]:
        """受理顾客点单：可直接点选常备饮品快速下单，也支持手填定制饮品与售价。"""
        tx.require(CafeRegister, register_id)
        clean_customer = customer_name.strip()
        if not clean_customer:
            raise InvariantError("顾客称呼不能为空", code="ORDER_INPUT_REQUIRED")

        resolved_menu_id: str | None = None
        if menu_item_id:
            menu_item = tx.require(DrinkMenuItem, menu_item_id)
            if menu_item.status != "ON_SALE":
                raise InvariantError(
                    f"饮品「{menu_item.drink_name}」当前已暂售罄，请选择其他在售饮品",
                    code="MENU_ITEM_SOLD_OUT",
                )
            resolved_menu_id = menu_item.item_id
            resolved_drink = drink_name.strip() or menu_item.drink_name
            resolved_price = _q2(price) if price is not None else _q2(menu_item.unit_price)
        else:
            resolved_drink = drink_name.strip()
            if not resolved_drink:
                raise InvariantError("请点选一款常备饮品，或填写自定义饮品名称", code="ORDER_INPUT_REQUIRED")
            if price is None:
                raise InvariantError("填写自定义饮品时必须输入售价（须大于零）", code="INVALID_DRINK_PRICE")
            resolved_price = _q2(price)

        if resolved_price <= _ZERO:
            raise InvariantError("咖啡售价必须大于零", code="INVALID_DRINK_PRICE")

        order = CoffeeOrder(
            order_id=tx.generate_id(CoffeeOrder),
            register_id=register_id,
            menu_item_id=resolved_menu_id,
            customer_name=clean_customer,
            drink_name=resolved_drink,
            price=resolved_price,
            status="PENDING",
        )
        tx.add(order)
        return {
            "订单编号": order.order_id,
            "饮品名称": order.drink_name,
            "订单状态": "待制作",
            "金额（元）": f"{resolved_price:.2f}",
        }

    @op(readonly=False, roles=("BaristaRole", "admin"))
    def brew_and_serve(
        self,
        tx: TxContext,
        *,
        order_id: Annotated[Ref.where(CoffeeOrder, status="PENDING", price_field="price"), field(description="待制作订单")],
    ) -> dict[str, Any]:
        """制作出杯并收银：确认交付饮品，将本单收款计入收银台营收并登记经手咖啡师。"""
        order = tx.require(CoffeeOrder, order_id)
        if order.status != "PENDING":
            raise InvariantError(f"订单 {order.order_id} 当前不是待制作状态，不可重复出杯", code="ORDER_NOT_PENDING")
        reg = tx.require(CafeRegister, order.register_id)
        order.served_by_actor = tx.actor.actor_id
        order.status = "SERVED"
        reg.total_revenue = _q2(reg.total_revenue + order.price)
        reg.cash_balance = _q2(reg.cash_balance + order.price)
        reg.orders_served += 1
        return {
            "订单编号": order.order_id,
            "出杯咖啡师": order.served_by_actor,
            "收银台余额（元）": f"{reg.cash_balance:.2f}",
            "累计出杯数": reg.orders_served,
        }

    @op(readonly=False, roles=("BaristaRole", "admin"))
    def cancel_order(
        self,
        tx: TxContext,
        *,
        order_id: Annotated[Ref.where(CoffeeOrder, status="PENDING", price_field="price"), field(description="待取消订单")],
        reason: Annotated[str, field(description="取消原因")],
    ) -> dict[str, Any]:
        """取消未出杯订单：顾客在出杯前改主意时撤销点单，不影响收银台余额。"""
        order = tx.require(CoffeeOrder, order_id)
        if order.status != "PENDING":
            raise InvariantError(f"订单 {order.order_id} 已出杯、已取消或已退单，不可直接撤销", code="ORDER_NOT_CANCELLABLE")
        if not reason.strip():
            raise InvariantError("取消原因不能为空", code="CANCEL_REASON_REQUIRED")
        order.cancel_reason = reason.strip()
        order.status = "CANCELLED"
        return {"订单编号": order.order_id, "订单状态": "已取消"}

    @op(readonly=False, roles=("BaristaRole", "admin"), requires_confirm=True)
    def refund_order(
        self,
        tx: TxContext,
        *,
        order_id: Annotated[Ref.where(CoffeeOrder, status="SERVED", price_field="price"), field(description="需退单退款的已出杯订单")],
        reason: Annotated[str, field(description="退单退款原因（如 误点出杯、顾客退单）")],
    ) -> dict[str, Any]:
        """已出杯订单退单退款：误点出杯或顾客退单时冲红退款，并同步扣减收银台现金与有效出杯数。"""
        order = tx.require(CoffeeOrder, order_id)
        if order.status != "SERVED":
            raise InvariantError(f"订单 {order.order_id} 当前不是已出杯收银状态，无法办理退单退款", code="ORDER_NOT_REFUNDABLE")
        if not reason.strip():
            raise InvariantError("退单退款原因不能为空", code="REFUND_REASON_REQUIRED")
        reg = tx.require(CafeRegister, order.register_id)
        if _q2(order.price) > _q2(reg.cash_balance):
            raise InvariantError(
                f"收银台当前现金余额 {reg.cash_balance:.2f} 元不足以办理本笔退单退款（{order.price:.2f} 元）",
                code="INSUFFICIENT_REGISTER_CASH",
            )
        order.refund_reason = reason.strip()
        order.status = "REFUNDED"
        reg.total_refunds = _q2(reg.total_refunds + order.price)
        reg.cash_balance = _q2(reg.cash_balance - order.price)
        reg.orders_served = max(0, reg.orders_served - 1)
        return {
            "订单编号": order.order_id,
            "订单状态": "已退单退款",
            "退款金额（元）": f"{order.price:.2f}",
            "收银台余额（元）": f"{reg.cash_balance:.2f}",
            "累计出杯数": reg.orders_served,
        }

    @op(readonly=False, roles=("BaristaRole", "admin"))
    def pay_barista_wage(
        self,
        tx: TxContext,
        *,
        register_id: Annotated[Ref.with_price(CafeRegister, "cash_balance"), field(description="付款收银台")],
        amount: Annotated[Decimal, field(description="本次支取工资（元）")],
    ) -> dict[str, Any]:
        """支取当班工资：确认收银台现金足够后发放工资，并同步扣减收银台现金余额。"""
        reg = tx.require(CafeRegister, register_id)
        amt = _q2(amount)
        if amt <= _ZERO:
            raise InvariantError("工资金额必须大于零", code="INVALID_WAGE_AMOUNT")
        if amt > _q2(reg.cash_balance):
            raise InvariantError(
                f"收银台现金余额 {reg.cash_balance:.2f} 元不足以支付工资 {amt:.2f} 元",
                code="INSUFFICIENT_REGISTER_CASH",
            )
        reg.total_wages_paid = _q2(reg.total_wages_paid + amt)
        reg.cash_balance = _q2(reg.cash_balance - amt)
        return {
            "收银台编号": reg.register_id,
            "本次发薪（元）": f"{amt:.2f}",
            "剩余现金余额（元）": f"{reg.cash_balance:.2f}",
        }

    @op(readonly=False, roles=("BaristaRole", "admin"))
    def hire_federated_barista(
        self,
        tx: TxContext,
        *,
        person_id: Annotated[str, field(description="自然人编号（如 P-ZHANG）")],
        barista_name: Annotated[str, field(description="自然人姓名（如 张三）")],
        hourly_wage: Annotated[Decimal, field(default=Decimal("25.00"), description="约定小时工资（元）")] = Decimal("25.00"),
    ) -> dict[str, Any]:
        """发起自然人上岗绑定：先登记为待对端确认（PENDING），收到自然人世界接受回执后自动转为在岗并颁发工牌。"""
        pid = person_id.strip()
        name = barista_name.strip()
        if not pid or not name:
            raise InvariantError("自然人编号与姓名均不能为空", code="WORKER_INFO_REQUIRED")
        wage = _q2(hourly_wage)
        if wage <= _ZERO:
            raise InvariantError("约定小时工资必须大于零", code="INVALID_HOURLY_WAGE")
        world_uri = f"world://std_natural_person/{pid}"
        for existing in tx.query(BaristaAssignment, person_id=pid):
            if existing.status in ("PENDING", "ACTIVE"):
                raise InvariantError(
                    f"自然人「{existing.barista_name}」已有在途或在岗聘任单（{existing.assignment_id}），请勿重复聘任",
                    code="BARISTA_ALREADY_ACTIVE",
                )
        rec = BaristaAssignment(
            assignment_id=tx.generate_id(BaristaAssignment),
            person_world_uri=world_uri,
            person_id=pid,
            barista_name=name,
            hourly_wage=wage,
            total_wages_remitted=_ZERO,
            status="PENDING",
        )
        tx.add(rec)
        tx.emit_service_call(
            WorkerDirectoryInterface,
            "accept_role_binding",
            params={
                "binding_id": rec.assignment_id,
                "person_id": pid,
                "employer_org": "mini_cafe",
                "role_name": "BaristaRole",
                "hourly_wage": str(wage),
                "contracted_hours": "8.00",
            },
            idempotency_key=f"BIND-{rec.assignment_id}-{pid}",
            dead_letter_role="BaristaRole",
            max_retries=1,
        )
        return {
            "聘任单编号": rec.assignment_id,
            "自然人编号": pid,
            "咖啡师姓名": name,
            "上岗状态": "待对端确认",
        }

    @op(readonly=False, roles=("admin",))
    def activate_barista_assignment(
        self,
        tx: TxContext,
        *,
        assignment_id: Annotated[Ref[BaristaAssignment], field(description="待确认聘任单")],
    ) -> dict[str, Any]:
        """收到自然人世界明确接受回执后，正式激活上岗聘任单。"""
        asgn = tx.require(BaristaAssignment, assignment_id)
        if asgn.status != "PENDING":
            raise InvariantError(f"聘任单 {asgn.assignment_id} 非待确认状态", code="ASSIGNMENT_NOT_PENDING")
        asgn.status = "ACTIVE"
        return {"聘任单编号": asgn.assignment_id, "上岗状态": "在岗履职"}

    @op(readonly=False, roles=("admin",))
    def reject_barista_assignment(
        self,
        tx: TxContext,
        *,
        assignment_id: Annotated[Ref[BaristaAssignment], field(description="被拒收的待确认聘任单")],
        reason: Annotated[str, field(description="对端明确拒收原因")],
    ) -> dict[str, Any]:
        """收到自然人世界明确拒收后关闭待确认聘任单。"""
        asgn = tx.require(BaristaAssignment, assignment_id)
        if asgn.status != "PENDING":
            raise InvariantError(f"聘任单 {asgn.assignment_id} 非待确认状态", code="ASSIGNMENT_NOT_PENDING")
        asgn.dismiss_reason = reason.strip() or "对端拒收"
        asgn.status = "REJECTED"
        return {"聘任单编号": asgn.assignment_id, "上岗状态": "对端拒收"}

    @op(readonly=False, roles=("BaristaRole", "admin"))
    def remit_barista_wage(
        self,
        tx: TxContext,
        *,
        register_id: Annotated[Ref.with_price(CafeRegister, "cash_balance"), field(description="付款收银台")],
        assignment_id: Annotated[Ref.where(BaristaAssignment, status="ACTIVE"), field(description="在岗自然人聘任单")],
        amount: Annotated[Decimal, field(description="本次联动实发工资（元）")],
    ) -> dict[str, Any]:
        """发起跨世界联动发薪：先将现金转入在途待清算工资（每微秒 0.00 守恒），收到入账回执核销，仅明确拒收才退回现金。"""
        reg = tx.require(CafeRegister, register_id)
        asgn = tx.require(BaristaAssignment, assignment_id)
        if asgn.status != "ACTIVE":
            raise InvariantError(f"聘任单 {asgn.assignment_id} 非在岗状态，不可继续发薪", code="BARISTA_NOT_ACTIVE")
        amt = _q2(amount)
        if amt <= _ZERO:
            raise InvariantError("发薪金额必须大于零", code="INVALID_WAGE_AMOUNT")
        if amt > _q2(reg.cash_balance):
            raise InvariantError(
                f"收银台现金余额 {reg.cash_balance:.2f} 元不足以联动发薪 {amt:.2f} 元",
                code="INSUFFICIENT_REGISTER_CASH",
            )
        rem_id = tx.generate_id(WageRemittance)
        idem = f"PAY-{rem_id}"
        reg.cash_balance = _q2(reg.cash_balance - amt)
        reg.wages_in_transit = _q2(reg.wages_in_transit + amt)
        tx.add(
            WageRemittance(
                remittance_id=rem_id,
                register_id=reg.register_id,
                assignment_id=asgn.assignment_id,
                person_id=asgn.person_id,
                barista_name=asgn.barista_name,
                amount=amt,
                idempotency_key=idem,
                status="IN_TRANSIT",
            )
        )
        tx.emit_service_call(
            WorkerDirectoryInterface,
            "receive_payroll_credit",
            params={
                "idempotency_key": idem,
                "person_id": asgn.person_id,
                "amount": str(amt),
                "memo": f"{reg.shop_name}发薪（{rem_id}）",
                "remittance_id": rem_id,
                "register_id": reg.register_id,
                "assignment_id": asgn.assignment_id,
            },
            idempotency_key=idem,
            dead_letter_role="BaristaRole",
            max_retries=1,
        )
        return {
            "发薪清算单号": rem_id,
            "聘任单编号": asgn.assignment_id,
            "收款自然人": asgn.barista_name,
            "在途金额（元）": f"{amt:.2f}",
            "当前现金余额（元）": f"{reg.cash_balance:.2f}",
        }

    @op(readonly=False, roles=("BaristaRole", "admin"))
    def retry_in_transit_wage(
        self,
        tx: TxContext,
        *,
        remittance_id: Annotated[Ref.where(WageRemittance, status="IN_TRANSIT", price_field="amount"), field(description="在途待清算发薪单")],
    ) -> dict[str, Any]:
        """对结果未知/超时的在途发薪单持原幂等键重试核验（严禁重复扣款或盲目退款）。"""
        rem = tx.require(WageRemittance, remittance_id)
        if rem.status != "IN_TRANSIT":
            raise InvariantError(f"发薪清算单 {rem.remittance_id} 非在途状态，无需重试", code="REMITTANCE_NOT_IN_TRANSIT")
        reg = tx.require(CafeRegister, rem.register_id)
        tx.emit_service_call(
            WorkerDirectoryInterface,
            "receive_payroll_credit",
            params={
                "idempotency_key": rem.idempotency_key,
                "person_id": rem.person_id,
                "amount": str(rem.amount),
                "memo": f"{reg.shop_name}发薪幂等重试（{rem.remittance_id}）",
                "remittance_id": rem.remittance_id,
                "register_id": rem.register_id,
                "assignment_id": rem.assignment_id,
            },
            idempotency_key=f"RETRY-{rem.remittance_id}-{tx.generate_id(WageRemittance)}",
            dead_letter_role="BaristaRole",
            max_retries=1,
        )
        return {"发薪清算单号": rem.remittance_id, "原幂等键": rem.idempotency_key, "清算状态": "已触发幂等重试"}

    @op(readonly=False, roles=("admin",))
    def settle_wage_remittance(
        self,
        tx: TxContext,
        *,
        remittance_id: Annotated[Ref[WageRemittance], field(description="已收到入账确认的在途发薪单")],
    ) -> dict[str, Any]:
        """收到自然人世界明确入账回执后，核销在途工资并计入累计已清算工资。"""
        rem = tx.require(WageRemittance, remittance_id)
        if rem.status != "IN_TRANSIT":
            raise InvariantError(f"发薪清算单 {rem.remittance_id} 非在途状态", code="REMITTANCE_NOT_IN_TRANSIT")
        reg = tx.require(CafeRegister, rem.register_id)
        asgn = tx.require(BaristaAssignment, rem.assignment_id)
        amt = _q2(rem.amount)
        if amt > _q2(reg.wages_in_transit):
            raise InvariantError("在途工资余额不足核销", code="INSUFFICIENT_IN_TRANSIT")
        reg.wages_in_transit = _q2(reg.wages_in_transit - amt)
        reg.total_wages_paid = _q2(reg.total_wages_paid + amt)
        asgn.total_wages_remitted = _q2(asgn.total_wages_remitted + amt)
        rem.status = "SETTLED"
        return {"发薪清算单号": rem.remittance_id, "清算状态": "已入账清算", "金额（元）": f"{amt:.2f}"}

    @op(readonly=False, roles=("admin",))
    def compensate_rejected_wage_remittance(
        self,
        tx: TxContext,
        *,
        remittance_id: Annotated[Ref[WageRemittance], field(description="明确拒收的在途发薪单")],
        reason: Annotated[str, field(description="明确拒收原因")],
    ) -> dict[str, Any]:
        """仅当收到自然人世界明确业务拒收（DEFINITE_REJECT）时，将在途资金原路退回门店收银现金。"""
        rem = tx.require(WageRemittance, remittance_id)
        if rem.status != "IN_TRANSIT":
            raise InvariantError(f"发薪清算单 {rem.remittance_id} 非在途状态", code="REMITTANCE_NOT_IN_TRANSIT")
        reg = tx.require(CafeRegister, rem.register_id)
        amt = _q2(rem.amount)
        if amt > _q2(reg.wages_in_transit):
            raise InvariantError("在途工资余额不足冲正退回", code="INSUFFICIENT_IN_TRANSIT")
        reg.wages_in_transit = _q2(reg.wages_in_transit - amt)
        reg.cash_balance = _q2(reg.cash_balance + amt)
        rem.reject_reason = reason.strip() or "对端明确拒收"
        rem.status = "REJECTED_REFUNDED"
        return {"冲正退回（元）": f"{amt:.2f}", "恢复后收银现金（元）": f"{reg.cash_balance:.2f}"}

    @op(readonly=False, roles=("admin",))
    def record_voluntary_resignation(
        self,
        tx: TxContext,
        *,
        assignment_id: Annotated[Ref[BaristaAssignment], field(description="已主动辞职的在岗聘任单")],
        reason: Annotated[str, field(default="自然人已在个人世界主动辞职", description="离职说明")] = "自然人已在个人世界主动辞职",
    ) -> dict[str, Any]:
        """本地记账受聘方主动辞职（绝不反向回调对端，杜绝解绑回环 · RFC-0010 v2 P1-8）。"""
        asgn = tx.require(BaristaAssignment, assignment_id)
        if asgn.status != "ACTIVE":
            raise InvariantError(f"聘任单 {asgn.assignment_id} 非在岗状态", code="BARISTA_ALREADY_REVOKED")
        asgn.dismiss_reason = reason.strip() or "自然人已在个人世界主动辞职"
        asgn.status = "REVOKED"
        return {"聘任单编号": asgn.assignment_id, "上岗状态": "已离岗解绑"}

    @op(readonly=False, roles=("BaristaRole", "admin"))
    def withdraw_pending_assignment(
        self,
        tx: TxContext,
        *,
        assignment_id: Annotated[Ref.where(BaristaAssignment, status="PENDING"), field(description="待对端确认的聘任单")],
        reason: Annotated[str, field(default="主动撤回待确认聘任申请", description="撤回原因")] = "主动撤回待确认聘任申请",
    ) -> dict[str, Any]:
        """撤回尚未收到对端回执的待确认聘任单，释放该自然人的重复发起限制。"""
        asgn = tx.require(BaristaAssignment, assignment_id)
        if asgn.status != "PENDING":
            raise InvariantError(f"聘任单 {asgn.assignment_id} 非待对端确认状态，无法撤回", code="ASSIGNMENT_NOT_PENDING")
        asgn.dismiss_reason = reason.strip() or "主动撤回待确认聘任申请"
        asgn.status = "REVOKED"
        return {
            "聘任单编号": asgn.assignment_id,
            "咖啡师姓名": asgn.barista_name,
            "上岗状态": "已离岗解绑",
        }

    @op(readonly=False, roles=("BaristaRole", "admin"))
    def dismiss_barista(
        self,
        tx: TxContext,
        *,
        assignment_id: Annotated[Ref.where(BaristaAssignment, status="ACTIVE"), field(description="待解绑的在岗聘任单")],
        reason: Annotated[str, field(description="离岗或解聘原因")],
    ) -> dict[str, Any]:
        """门店主动解除自然人上岗绑定：结束聘任单、写入吊销表回收工牌并幂等通知自然人世界结束聘任。"""
        asgn = tx.require(BaristaAssignment, assignment_id)
        if asgn.status != "ACTIVE":
            raise InvariantError(f"聘任单 {asgn.assignment_id} 已是离岗解绑状态", code="BARISTA_ALREADY_REVOKED")
        clean_reason = reason.strip()
        if not clean_reason:
            raise InvariantError("离岗或解聘原因不能为空", code="DISMISS_REASON_REQUIRED")
        asgn.dismiss_reason = clean_reason
        asgn.status = "REVOKED"
        tx.emit_service_call(
            WorkerDirectoryInterface,
            "notify_binding_revoked",
            params={
                "person_id": asgn.person_id,
                "employer_org": "mini_cafe",
                "role_name": "BaristaRole",
                "reason": clean_reason,
                "binding_id": asgn.assignment_id,
            },
            idempotency_key=f"DISMISS-{asgn.assignment_id}",
            dead_letter_role="BaristaRole",
            max_retries=1,
        )
        return {"聘任单编号": asgn.assignment_id, "咖啡师姓名": asgn.barista_name, "上岗状态": "已离岗解绑"}

    @op(readonly=True, roles=("BaristaRole", "admin"))
    def query_shop_summary(
        self,
        ctx: ReadContext,
        *,
        register_id: Annotated[Ref.with_price(CafeRegister, "cash_balance"), field(description="收银台编号")],
    ) -> dict[str, Any]:
        """查询门店当日经营与现金汇总。"""
        reg = ctx.get(CafeRegister, register_id)
        if reg is None:
            return {"提示": "未找到收银台"}
        return {
            "门店名称": reg.shop_name,
            "期初备用金（元）": f"{reg.opening_cash:.2f}",
            "累计营业收入（元）": f"{reg.total_revenue:.2f}",
            "累计退单退款（元）": f"{reg.total_refunds:.2f}",
            "净营业收入（元）": f"{_q2(reg.total_revenue - reg.total_refunds):.2f}",
            "累计已发工资（元）": f"{reg.total_wages_paid:.2f}",
            "在途待清算工资（元）": f"{reg.wages_in_transit:.2f}",
            "当前现金余额（元）": f"{reg.cash_balance:.2f}",
            "累计出杯单数": reg.orders_served,
        }


@mini_cafe.role(label="咖啡师")
class BaristaRole(Role):
    """咖啡师岗位：负责门店开台、饮品菜单维护、接单出杯、误单退单退款与交班核账。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "CafeCounterService.open_register",
        "CafeCounterService.add_menu_item",
        "CafeCounterService.set_menu_item_status",
        "CafeCounterService.place_order",
        "CafeCounterService.brew_and_serve",
        "CafeCounterService.cancel_order",
        "CafeCounterService.refund_order",
        "CafeCounterService.pay_barista_wage",
        "CafeCounterService.hire_federated_barista",
        "CafeCounterService.withdraw_pending_assignment",
        "CafeCounterService.remit_barista_wage",
        "CafeCounterService.retry_in_transit_wage",
        "CafeCounterService.dismiss_barista",
    )
    allowed_readonly_services: ClassVar[tuple[str, ...]] = (
        "CafeCounterService.query_shop_summary",
        "WorkerDirectoryInterface.list_available_workers",
    )

    @sop(trigger="咖啡师接单出杯与收银交班指引")
    def guide(self) -> str:
        """1. 确认当日收银台已开台（首次开台会自动备好常备饮品菜单）；2. 受理顾客点单时可直接点选菜单饮品，也支持手填定制饮品；3. 做好后及时办理出杯收银；未出杯可随时撤单，若误点出杯或顾客退单可填写原因办理退单退款；4. 交班前先核对经营与现金汇总，账实相符后再支取当班工资。"""
        return "准确点单出杯，误单及时冲红，确保收银账目准确无误"

    @objective(goal="高效完成当班出杯并确保收银账目零差错", metric="orders_served", mode="kpi")
    def shift_mandate(self) -> str:
        """在保证每笔订单账实一致前提下，尽量多出杯以获得更多当班提成。"""
        return "多出杯拿提成，确保收银账目准确不出错"
