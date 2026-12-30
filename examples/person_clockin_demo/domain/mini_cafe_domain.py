"""极简咖啡店业务本体（Pure PIM）—— 最小权限双岗位、打卡考勤班次、跨世界发薪清算与对外公开自助点单。

包含 6 个核心业务对象 + 2 个正交外部依赖接口 + 1 个内部核心服务 + 1 个对外公开自助服务 + 3 个最小权限岗位 + 4 条业务红线：
- ``DrinkMenuItem``（kind="master"）：门店常备饮品菜单，支持上架在售与售罄下架；
- ``CafeRegister``（kind="ledger"）：门店收银台账，严守现金余额守恒且永不为负；
- ``CoffeeOrder``（kind="document"）：咖啡销售订单，支持出杯前撤单与已出杯误操作退单退款；
- ``BaristaAssignment``（kind="document"）：自然人跨世界上岗聘任单（不再硬编码世界地址或雇主标识）；
- ``WageRemittance``（kind="document"）：跨世界发薪清算凭证（在途待清算 → 已入账清算 / 拒收已退回）；
- ``ClockInShift``（kind="document"）：咖啡师考勤班次单（当班中 → 已下班待核薪 → 已提交发薪清算），严格绑定当班出杯红线与工时提成核薪；
- ``WorkerDirectoryInterface``（Requires）：外部主体名录检索与上岗/停岗握手通知；
- ``PayrollSettlementInterface``（Requires）：跨世界幂等薪酬入账清算；
- ``CafeCounterService``（内部服务）：拆分店长管理动作与咖啡师执业动作，彻底移除本地直接发薪双轨；
- ``CafePublicService``（public=True，Provides）：对外公开自助点单、在售菜单与订单状态查询，严禁泄露收银/发薪/聘任等内部数据；
- ``StoreManagerRole``（店长 · 内部管理岗位）、``BaristaRole``（咖啡师 · 对内入驻岗位）、``CustomerSelfServiceRole``（顾客自助 · public=True 公开岗位）。

零数据库、零网络、零运行态耦合，可独立验证与运行。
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
_DEFAULT_SHIFT_HOURS = Decimal("8.00")
_DEFAULT_COMMISSION_PER_CUP = Decimal("5.00")

_DEFAULT_MENU_ITEMS: tuple[tuple[str, Decimal], ...] = (
    ("冰美式", Decimal("22.00")),
    ("热拿铁", Decimal("28.00")),
    ("燕麦拿铁", Decimal("35.00")),
    ("澳白咖啡", Decimal("42.00")),
    ("手冲瑰夏", Decimal("68.00")),
)


def _q2(val: Any) -> Decimal:
    return Decimal(str(val if val is not None else "0")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _extract_person_id(actor_id: str) -> str | None:
    if actor_id.startswith("person:"):
        pid = actor_id[len("person:") :].strip()
        return pid or None
    return None


mini_cafe = Ontology(
    "mini_cafe",
    description="极简咖啡店门店收银与考勤系统：最小权限双岗位、打卡班次核薪、跨世界发薪清算与顾客公开自助点单",
)


@mini_cafe.entity(kind="master")
class DrinkMenuItem(Entity):
    """门店饮品菜单：维护常备饮品名称、标准售价与在售状态。"""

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
    """门店收银台账：追踪备用金、营业收入、退单退款、已清算工资、在途待清算工资与实时现金余额。"""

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
        "PENDING": ("SERVED", "CANCELLED"), "SERVED": ("REFUNDED",), "CANCELLED": (), "REFUNDED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "PENDING": "待制作", "SERVED": "已出杯收银", "CANCELLED": "已取消", "REFUNDED": "已退单退款",
    }


@mini_cafe.entity(kind="document")
class BaristaAssignment(Entity):
    """门店联邦上岗聘任单：记录外部自然人世界实例绑定至门店咖啡师岗位的在岗状态与累计发薪。"""

    assignment_id: str = field(primary_key=True, auto_generate=True, id_prefix="EMP-", description="聘任单编号")
    barista_name: str = field(description="咖啡师姓名")
    person_id: str = field(index=True, description="自然人编号")
    person_world_uri: str = field(default="", index=True, description="自然人世界标识（由运行态接线层注入）")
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
        "PENDING": ("ACTIVE", "REJECTED", "REVOKED"), "ACTIVE": ("REVOKED",), "REJECTED": (), "REVOKED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "PENDING": "待对端确认", "ACTIVE": "在岗履职", "REJECTED": "对端拒收", "REVOKED": "已离岗解绑",
    }


@mini_cafe.entity(kind="document")
class WageRemittance(Entity):
    """跨世界发薪清算凭证：追踪发薪资金从在途待清算到明确入账或明确拒收退回的完整守恒闭环。"""

    remittance_id: str = field(primary_key=True, auto_generate=True, id_prefix="PAY-", description="发薪清算单号")
    register_id: Ref[CafeRegister] = field(index=True, description="付款收银台")
    assignment_id: Ref[BaristaAssignment] = field(index=True, description="对应在岗聘任单")
    shift_id: str = field(default="", index=True, description="关联考勤班次单号（按班次核薪时记录）")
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
        "IN_TRANSIT": ("SETTLED", "REJECTED_REFUNDED"), "SETTLED": (), "REJECTED_REFUNDED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "IN_TRANSIT": "在途待清算", "SETTLED": "已入账清算", "REJECTED_REFUNDED": "拒收已退回",
    }


@mini_cafe.entity(kind="document")
class WalletOrderSettlement(Entity):
    """跨世界自然人钱包消费清算单：追踪顾客凭个人付款授权码跨世界扣款与退单原路退款的完整闭环。"""

    settlement_id: str = field(primary_key=True, auto_generate=True, id_prefix="WSET-", description="钱包清算单号")
    register_id: Ref[CafeRegister] = field(index=True, description="收款收银台")
    order_id: Ref[CoffeeOrder] = field(index=True, description="关联咖啡订单")
    payer_person_id: str = field(index=True, description="付款自然人编号")
    payment_auth_code: str = field(description="个人消费付款授权码")
    amount: Decimal = field(description="清算金额（元）")
    idempotency_key: str = field(index=True, description="跨世界幂等清算键")
    fail_reason: str = field(default="", description="扣款失败原因")
    status: str = field(
        default="IN_TRANSIT",
        choices=("IN_TRANSIT", "SETTLED", "PAYMENT_FAILED", "REFUNDED"),
        choice_labels={
            "IN_TRANSIT": "在途扣款中",
            "SETTLED": "已入账收款",
            "PAYMENT_FAILED": "扣款被拒",
            "REFUNDED": "已原路退回钱包",
        },
        index=True,
        description="钱包清算状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "IN_TRANSIT": ("SETTLED", "PAYMENT_FAILED"),
        "SETTLED": ("REFUNDED",),
        "PAYMENT_FAILED": (),
        "REFUNDED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "IN_TRANSIT": "在途扣款中",
        "SETTLED": "已入账收款",
        "PAYMENT_FAILED": "扣款被拒",
        "REFUNDED": "已原路退回钱包",
    }


@mini_cafe.entity(kind="document")
class ClockInShift(Entity):
    """咖啡师考勤班次单：记录上下班打卡、本班有效出杯数、核定工时、提成与应发工资核算结果。"""

    shift_id: str = field(primary_key=True, auto_generate=True, id_prefix="SHF-", description="考勤班次单号")
    register_id: Ref[CafeRegister] = field(index=True, description="当班收银台")
    assignment_id: Ref[BaristaAssignment] = field(index=True, description="对应在岗聘任单")
    person_id: str = field(index=True, description="自然人编号")
    barista_name: str = field(description="咖啡师姓名")
    hourly_wage: Decimal = field(description="班次约定小时工资（元）")
    orders_served: int = field(default=0, description="本班出杯数")
    clocked_in_hours: Decimal = field(default=_DEFAULT_SHIFT_HOURS, description="核定工时（小时）")
    commission_per_cup: Decimal = field(default=_DEFAULT_COMMISSION_PER_CUP, description="单杯提成（元）")
    computed_wage: Decimal = field(default=_ZERO, description="核算应发工资（元）")
    remittance_id: Optional[Ref[WageRemittance]] = field(default=None, index=True, description="关联发薪清算单号")
    status: str = field(
        default="CLOCKED_IN",
        choices=("CLOCKED_IN", "CLOCKED_OUT", "PAID_REQUESTED"),
        choice_labels={
            "CLOCKED_IN": "当班中",
            "CLOCKED_OUT": "已下班待核薪",
            "PAID_REQUESTED": "已提交发薪清算",
        },
        index=True,
        description="班次状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "CLOCKED_IN": ("CLOCKED_OUT",), "CLOCKED_OUT": ("PAID_REQUESTED",), "PAID_REQUESTED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "CLOCKED_IN": "当班中", "CLOCKED_OUT": "已下班待核薪", "PAID_REQUESTED": "已提交发薪清算",
    }


@mini_cafe.service_interface
class WorkerDirectoryInterface(ServiceInterface):
    """外部主体名录与上岗握手接口（Requires）：只读检索公开名片，并投递聘任与解聘通知。"""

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
        employer_org: Annotated[str, field(description="雇主机构标识（留空由运行态接线层填充）")],
        role_name: Annotated[str, field(description="上岗岗位")],
        hourly_wage: Annotated[Decimal, field(description="小时工资（元）")],
        contracted_hours: Annotated[Decimal, field(description="约定工时")],
    ) -> dict[str, Any]:
        """向外部主体世界投递上岗绑定通知。"""
        ...

    def notify_binding_revoked(
        self,
        person_id: Annotated[str, field(description="自然人编号")],
        employer_org: Annotated[str, field(description="雇主机构标识（留空由运行态接线层填充）")],
        role_name: Annotated[str, field(description="上岗岗位")],
        reason: Annotated[str, field(description="解绑原因")],
        binding_id: Annotated[str, field(default="", description="聘任单编号")] = "",
    ) -> dict[str, Any]:
        """向外部主体世界投递解聘停岗通知。"""
        ...


@mini_cafe.service_interface
class PayrollSettlementInterface(ServiceInterface):
    """跨世界双向资金清算接口（Requires）：纯 DTO 幂等发薪入账、凭授权码消费扣款与退单原路退款。"""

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

    def collect_customer_payment(
        self,
        idempotency_key: Annotated[str, field(description="幂等清算键")],
        person_id: Annotated[str, field(description="付款自然人编号")],
        payment_auth_code: Annotated[str, field(description="个人消费付款授权码")],
        amount: Annotated[Decimal, field(description="实付金额（元）")],
        memo: Annotated[str, field(description="消费摘要")],
        settlement_id: Annotated[str, field(default="", description="钱包清算单号")] = "",
        order_id: Annotated[str, field(default="", description="关联咖啡订单号")] = "",
        register_id: Annotated[str, field(default="", description="收款收银台")] = "",
    ) -> dict[str, Any]:
        """凭自然人签发的消费付款授权码，经跨世界中继实时核销并扣减自然人存款。"""
        ...

    def refund_customer_payment(
        self,
        idempotency_key: Annotated[str, field(description="幂等清算键")],
        person_id: Annotated[str, field(description="退款收款自然人编号")],
        amount: Annotated[Decimal, field(description="退款金额（元）")],
        memo: Annotated[str, field(description="退款摘要")],
        settlement_id: Annotated[str, field(default="", description="原钱包清算单号")] = "",
        order_id: Annotated[str, field(default="", description="关联咖啡订单号")] = "",
    ) -> dict[str, Any]:
        """钱包付款订单取消或退单后，将款项经跨世界中继原路退回自然人存款账户。"""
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


@mini_cafe.invariant(
    code="WALLET_ORDER_SETTLEMENT_POSITIVE",
    description="跨世界钱包消费清算红线：每笔钱包清算金额必须大于零且绑定付款自然人与授权码",
)
def inv_wallet_order_settlement_positive(ctx: ReadContext) -> None:
    for ws in ctx.query(WalletOrderSettlement):
        if _q2(ws.amount) <= _ZERO:
            raise InvariantError(f"钱包清算单 {ws.settlement_id} 金额必须大于零", code="INVALID_WALLET_SETTLEMENT_AMOUNT")
        if not str(ws.payer_person_id or "").strip() or not str(ws.payment_auth_code or "").strip():
            raise InvariantError(f"钱包清算单 {ws.settlement_id} 缺少付款自然人或授权码", code="WALLET_SETTLEMENT_AUTH_REQUIRED")


@mini_cafe.invariant(
    code="CLOCK_IN_SHIFT_CONSISTENCY",
    description="考勤班次红线：同一自然人同时最多只能有 1 个当班中班次，且已下班班次核算工资严格等于工时工资加出杯提成",
)
def inv_clock_in_shift_consistency(ctx: ReadContext) -> None:
    active_by_person: dict[str, str] = {}
    for shf in ctx.query(ClockInShift):
        if _q2(shf.hourly_wage) <= _ZERO:
            raise InvariantError(f"班次 {shf.shift_id} 小时工资必须大于零", code="INVALID_SHIFT_WAGE")
        if shf.orders_served < 0:
            raise InvariantError(f"班次 {shf.shift_id} 出杯数不得为负", code="INVALID_SHIFT_ORDERS")
        if _q2(shf.clocked_in_hours) < _ZERO or _q2(shf.commission_per_cup) < _ZERO or _q2(shf.computed_wage) < _ZERO:
            raise InvariantError(f"班次 {shf.shift_id} 工时、提成或应发工资不得为负", code="INVALID_SHIFT_AMOUNT")
        if shf.status == "CLOCKED_IN":
            if shf.person_id in active_by_person:
                raise InvariantError(
                    f"自然人 {shf.person_id} 存在重复当班班次（{active_by_person[shf.person_id]} 与 {shf.shift_id}）",
                    code="DUPLICATE_ACTIVE_SHIFT",
                )
            active_by_person[shf.person_id] = shf.shift_id
        else:
            expected_wage = _q2(shf.hourly_wage * shf.clocked_in_hours + shf.commission_per_cup * Decimal(shf.orders_served))
            if _q2(shf.computed_wage) != expected_wage:
                raise InvariantError(
                    f"班次 {shf.shift_id} 核算应发工资不平：{shf.computed_wage:.2f} != 期望 {expected_wage:.2f}",
                    code="SHIFT_WAGE_MISMATCH",
                )


def _create_coffee_order(
    tx: TxContext,
    *,
    register_id: str,
    customer_name: str,
    menu_item_id: str | None = None,
    drink_name: str = "",
    price: Decimal | None = None,
) -> dict[str, Any]:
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


def _find_active_shift(tx: TxContext, person_id: str) -> ClockInShift | None:
    for shf in tx.query(ClockInShift, person_id=person_id, status="CLOCKED_IN"):
        return shf
    return None


def _require_active_barista_shift(tx: TxContext, *, action_label: str) -> ClockInShift | None:
    """校验非管理员咖啡师操作员必须绑定在岗自然人且处于已打卡当班状态。"""
    if tx.actor.role == "admin":
        return None
    actor_pid = _extract_person_id(tx.actor.actor_id)
    if actor_pid is None:
        raise InvariantError(
            f"当前身份尚未打卡当班（需绑定在岗雇员并先打卡上班），禁止{action_label}",
            code="SHIFT_CLOCK_IN_REQUIRED",
        )
    has_active_asgn = any(
        True for _ in tx.query(BaristaAssignment, person_id=actor_pid, status="ACTIVE")
    )
    if not has_active_asgn:
        raise InvariantError(
            f"自然人 {actor_pid} 当前无在岗聘任单，禁止{action_label}",
            code="BARISTA_NOT_ACTIVE",
        )
    active_shift = _find_active_shift(tx, actor_pid)
    if active_shift is None:
        raise InvariantError(
            f"咖啡师 {actor_pid} 尚未打卡上班，禁止{action_label}",
            code="SHIFT_CLOCK_IN_REQUIRED",
        )
    return active_shift


def _emit_payroll_remittance(
    tx: TxContext,
    *,
    reg: CafeRegister,
    asgn: BaristaAssignment,
    amount: Decimal,
    memo_prefix: str,
    shift_id: str = "",
) -> tuple[str, Decimal]:
    amt = _q2(amount)
    if amt <= _ZERO:
        raise InvariantError("发薪金额必须大于零", code="INVALID_WAGE_AMOUNT")
    if amt > _q2(reg.cash_balance):
        raise InvariantError(
            f"收银台现金余额 {reg.cash_balance:.2f} 元不足以支付工资 {amt:.2f} 元",
            code="INSUFFICIENT_REGISTER_CASH",
        )
    rem_id = tx.generate_id(WageRemittance)
    idem = f"PAY-{rem_id}"
    reg.cash_balance = _q2(reg.cash_balance - amt)
    reg.wages_in_transit = _q2(reg.wages_in_transit + amt)
    tx.add(
        WageRemittance(
            remittance_id=rem_id, register_id=reg.register_id, assignment_id=asgn.assignment_id,
            shift_id=shift_id, person_id=asgn.person_id, barista_name=asgn.barista_name,
            amount=amt, idempotency_key=idem, status="IN_TRANSIT",
        )
    )
    tx.emit_service_call(
        PayrollSettlementInterface,
        "receive_payroll_credit",
        params={
            "idempotency_key": idem, "person_id": asgn.person_id, "amount": str(amt),
            "memo": f"{reg.shop_name}{memo_prefix}（{rem_id}）",
            "remittance_id": rem_id, "register_id": reg.register_id, "assignment_id": asgn.assignment_id,
        },
        idempotency_key=idem, dead_letter_role="StoreManagerRole", max_retries=1,
    )
    return rem_id, amt


@mini_cafe.service
class CafeCounterService(Service):
    """咖啡店吧台核心服务：严格拆分店长管理动作与咖啡师执业动作，通过班次核薪与跨世界清算闭环管理资金。"""

    # ------------------------------------------------------------------
    # 店长（StoreManagerRole）管理动作
    # ------------------------------------------------------------------

    @op(readonly=False, roles=("StoreManagerRole", "admin"))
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
            register_id=tx.generate_id(CafeRegister), shop_name=clean_shop, opening_cash=amt,
            total_revenue=_ZERO, total_refunds=_ZERO, total_wages_paid=_ZERO, wages_in_transit=_ZERO,
            cash_balance=amt, orders_served=0,
        )
        tx.add(reg)
        existing_menu = list(tx.query(DrinkMenuItem))
        if not existing_menu:
            for d_name, d_price in _DEFAULT_MENU_ITEMS:
                tx.add(DrinkMenuItem(item_id=tx.generate_id(DrinkMenuItem), drink_name=d_name, unit_price=d_price, status="ON_SALE"))
            menu_count = len(_DEFAULT_MENU_ITEMS)
        else:
            menu_count = len(existing_menu)
        return {"收银台编号": reg.register_id, "当前现金余额（元）": f"{reg.cash_balance:.2f}", "常备饮品数": menu_count}

    @op(readonly=False, roles=("StoreManagerRole", "admin"))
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

    @op(readonly=False, roles=("StoreManagerRole", "admin"))
    def set_menu_item_status(
        self, tx: TxContext, *,
        item_id: Annotated[Ref.with_price(DrinkMenuItem, "unit_price"), field(description="菜单饮品")],
        target_status: Annotated[str, field(choices=("ON_SALE", "SOLD_OUT"), choice_labels={"ON_SALE": "恢复在售", "SOLD_OUT": "标记暂售罄"}, description="调整后的售卖状态")],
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

    @op(readonly=False, roles=("StoreManagerRole", "admin"))
    def hire_federated_barista(
        self,
        tx: TxContext,
        *,
        person_id: Annotated[str, field(description="自然人编号（如 P-ZHANG）")],
        barista_name: Annotated[str, field(description="自然人姓名（如 张三）")],
        hourly_wage: Annotated[Decimal, field(default=Decimal("25.00"), description="约定小时工资（元）")] = Decimal("25.00"),
        person_world_uri: Annotated[str, field(default="", description="自然人世界标识（可选，由运行态接线层注入）")] = "",
        employer_org: Annotated[str, field(default="", description="雇主机构标识（可选，由运行态接线层注入）")] = "",
    ) -> dict[str, Any]:
        """发起自然人上岗绑定：先登记为待对端确认，收到自然人世界接受回执后自动转为在岗并颁发工牌。"""
        pid = person_id.strip()
        name = barista_name.strip()
        if not pid or not name:
            raise InvariantError("自然人编号与姓名均不能为空", code="WORKER_INFO_REQUIRED")
        wage = _q2(hourly_wage)
        if wage <= _ZERO:
            raise InvariantError("约定小时工资必须大于零", code="INVALID_HOURLY_WAGE")
        for existing in tx.query(BaristaAssignment, person_id=pid):
            if existing.status in ("PENDING", "ACTIVE"):
                raise InvariantError(
                    f"自然人「{existing.barista_name}」已有在途或在岗聘任单（{existing.assignment_id}），请勿重复聘任",
                    code="BARISTA_ALREADY_ACTIVE",
                )
        rec = BaristaAssignment(
            assignment_id=tx.generate_id(BaristaAssignment), person_world_uri=person_world_uri.strip(),
            person_id=pid, barista_name=name, hourly_wage=wage, total_wages_remitted=_ZERO, status="PENDING",
        )
        tx.add(rec)
        tx.emit_service_call(
            WorkerDirectoryInterface, "accept_role_binding",
            params={
                "binding_id": rec.assignment_id, "person_id": pid, "employer_org": employer_org.strip(),
                "role_name": "BaristaRole", "hourly_wage": str(wage), "contracted_hours": str(_DEFAULT_SHIFT_HOURS),
            },
            idempotency_key=f"BIND-{rec.assignment_id}-{pid}", dead_letter_role="StoreManagerRole", max_retries=1,
        )
        return {"聘任单编号": rec.assignment_id, "自然人编号": pid, "咖啡师姓名": name, "上岗状态": "待对端确认"}

    @op(readonly=False, roles=("StoreManagerRole", "admin"))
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

    @op(readonly=False, roles=("StoreManagerRole", "admin"))
    def dismiss_barista(
        self,
        tx: TxContext,
        *,
        assignment_id: Annotated[Ref.where(BaristaAssignment, status="ACTIVE"), field(description="待解绑的在岗聘任单")],
        reason: Annotated[str, field(description="离岗或解聘原因")],
        employer_org: Annotated[str, field(default="", description="雇主机构标识（可选，由运行态接线层注入）")] = "",
    ) -> dict[str, Any]:
        """门店主动解除自然人上岗绑定：结束聘任单、回收工牌并幂等通知自然人世界结束聘任。"""
        asgn = tx.require(BaristaAssignment, assignment_id)
        if asgn.status != "ACTIVE":
            raise InvariantError(f"聘任单 {asgn.assignment_id} 已是离岗解绑状态", code="BARISTA_ALREADY_REVOKED")
        clean_reason = reason.strip()
        if not clean_reason:
            raise InvariantError("离岗或解聘原因不能为空", code="DISMISS_REASON_REQUIRED")
        active_shift = _find_active_shift(tx, asgn.person_id)
        if active_shift is not None:
            raise InvariantError(
                f"咖啡师「{asgn.barista_name}」当前仍有当班中班次（{active_shift.shift_id}），请先完成下班打卡后再解聘",
                code="SHIFT_STILL_ACTIVE",
            )
        asgn.dismiss_reason = clean_reason
        asgn.status = "REVOKED"
        tx.emit_service_call(
            WorkerDirectoryInterface, "notify_binding_revoked",
            params={
                "person_id": asgn.person_id, "employer_org": employer_org.strip(),
                "role_name": "BaristaRole", "reason": clean_reason, "binding_id": asgn.assignment_id,
            },
            idempotency_key=f"DISMISS-{asgn.assignment_id}", dead_letter_role="StoreManagerRole", max_retries=1,
        )
        return {"聘任单编号": asgn.assignment_id, "咖啡师姓名": asgn.barista_name, "上岗状态": "已离岗解绑"}

    @op(readonly=False, roles=("StoreManagerRole", "admin"))
    def remit_shift_wage(
        self,
        tx: TxContext,
        *,
        shift_id: Annotated[Ref.where(ClockInShift, status="CLOCKED_OUT", price_field="computed_wage"), field(description="已下班待核薪的考勤班次")],
        register_id: Annotated[Optional[Ref.with_price(CafeRegister, "cash_balance")], field(default=None, description="付款收银台（留空则按班次当班收银台）")] = None,
    ) -> dict[str, Any]:
        """审核已下班考勤班次并发起跨世界发薪清算：冻结对应金额至在途待清算工资并推进班次状态。"""
        shf = tx.require(ClockInShift, shift_id)
        if shf.status != "CLOCKED_OUT":
            raise InvariantError(f"班次 {shf.shift_id} 非已下班待核薪状态，不可重复发薪", code="SHIFT_NOT_CLOCKED_OUT")
        reg = tx.require(CafeRegister, register_id or shf.register_id)
        asgn = tx.require(BaristaAssignment, shf.assignment_id)
        rem_id, amt = _emit_payroll_remittance(
            tx, reg=reg, asgn=asgn, amount=shf.computed_wage, memo_prefix=f"班次核薪发薪({shf.shift_id})", shift_id=shf.shift_id,
        )
        shf.remittance_id = rem_id
        shf.status = "PAID_REQUESTED"
        return {
            "考勤班次单号": shf.shift_id, "发薪清算单号": rem_id, "收款自然人": shf.barista_name,
            "本班出杯数": shf.orders_served, "在途金额（元）": f"{amt:.2f}", "当前现金余额（元）": f"{reg.cash_balance:.2f}",
        }

    @op(readonly=False, roles=("StoreManagerRole", "admin"))
    def remit_barista_wage(
        self,
        tx: TxContext,
        *,
        register_id: Annotated[Ref.with_price(CafeRegister, "cash_balance"), field(description="付款收银台")],
        assignment_id: Annotated[Ref.where(BaristaAssignment, status="ACTIVE"), field(description="在岗自然人聘任单")],
        amount: Annotated[Decimal, field(description="本次联动实发工资（元）")],
    ) -> dict[str, Any]:
        """发起跨世界联动发薪（零星补贴/预支）：先转入在途待清算工资，收到入账回执核销，仅明确拒收才退回现金。"""
        reg = tx.require(CafeRegister, register_id)
        asgn = tx.require(BaristaAssignment, assignment_id)
        if asgn.status != "ACTIVE":
            raise InvariantError(f"聘任单 {asgn.assignment_id} 非在岗状态，不可继续发薪", code="BARISTA_NOT_ACTIVE")
        rem_id, amt = _emit_payroll_remittance(tx, reg=reg, asgn=asgn, amount=amount, memo_prefix="发薪")
        return {
            "发薪清算单号": rem_id, "聘任单编号": asgn.assignment_id, "收款自然人": asgn.barista_name,
            "在途金额（元）": f"{amt:.2f}", "当前现金余额（元）": f"{reg.cash_balance:.2f}",
        }

    @op(readonly=False, roles=("StoreManagerRole", "admin"))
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
            PayrollSettlementInterface, "receive_payroll_credit",
            params={
                "idempotency_key": rem.idempotency_key, "person_id": rem.person_id, "amount": str(rem.amount),
                "memo": f"{reg.shop_name}发薪幂等重试（{rem.remittance_id}）",
                "remittance_id": rem.remittance_id, "register_id": rem.register_id, "assignment_id": rem.assignment_id,
            },
            idempotency_key=f"RETRY-{rem.remittance_id}-{tx.generate_id(WageRemittance)}",
            dead_letter_role="StoreManagerRole", max_retries=1,
        )
        return {"发薪清算单号": rem.remittance_id, "原幂等键": rem.idempotency_key, "清算状态": "已触发幂等重试"}

    # ------------------------------------------------------------------
    # 咖啡师（BaristaRole）执业动作（打卡考勤 + 接单出杯 + 撤单退单）
    # ------------------------------------------------------------------

    @op(readonly=False, roles=("BaristaRole", "admin"))
    def clock_in(
        self,
        tx: TxContext,
        *,
        register_id: Annotated[Ref.with_price(CafeRegister, "cash_balance"), field(description="当班收银台")],
        person_id: Annotated[str, field(default="", description="自然人编号（自然人本人打卡可留空自动识别）")] = "",
        commission_per_cup: Annotated[Decimal, field(default=_DEFAULT_COMMISSION_PER_CUP, description="单杯提成（元）")] = _DEFAULT_COMMISSION_PER_CUP,
    ) -> dict[str, Any]:
        """咖啡师打卡上班：校验在岗聘任单且无重复当班班次后，开启当班考勤单。"""
        tx.require(CafeRegister, register_id)
        actor_pid = _extract_person_id(tx.actor.actor_id)
        req_pid = person_id.strip()
        if actor_pid is not None:
            if req_pid and req_pid != actor_pid:
                raise InvariantError("咖啡师只能为本人打卡上班，不可代他人打卡", code="FORBIDDEN_OTHER_PERSON_SHIFT")
            eff_pid = actor_pid
        elif tx.actor.role != "admin":
            raise InvariantError("当前身份尚未绑定在岗雇员，无法打卡上班（请使用已入职的自然人账号打卡）", code="BARISTA_NOT_ACTIVE")
        else:
            eff_pid = req_pid
        if not eff_pid:
            raise InvariantError("请提供要打卡上班的自然人编号", code="WORKER_INFO_REQUIRED")

        asgn: BaristaAssignment | None = None
        for rec in tx.query(BaristaAssignment, person_id=eff_pid, status="ACTIVE"):
            asgn = rec
            break
        if asgn is None:
            raise InvariantError(f"自然人 {eff_pid} 当前无在岗聘任单，无法打卡上班", code="BARISTA_NOT_ACTIVE")
        if _find_active_shift(tx, eff_pid) is not None:
            raise InvariantError(f"咖啡师「{asgn.barista_name}」已有当班中班次，请勿重复打卡上班", code="DUPLICATE_ACTIVE_SHIFT")
        comm = _q2(commission_per_cup)
        if comm < _ZERO:
            raise InvariantError("单杯提成不得为负数", code="INVALID_COMMISSION")
        shf = ClockInShift(
            shift_id=tx.generate_id(ClockInShift), register_id=register_id, assignment_id=asgn.assignment_id,
            person_id=asgn.person_id, barista_name=asgn.barista_name, hourly_wage=_q2(asgn.hourly_wage),
            orders_served=0, clocked_in_hours=_ZERO, commission_per_cup=comm, computed_wage=_ZERO, status="CLOCKED_IN",
        )
        tx.add(shf)
        return {"考勤班次单号": shf.shift_id, "咖啡师姓名": shf.barista_name, "班次状态": "当班中"}

    @op(readonly=False, roles=("BaristaRole", "admin"))
    def clock_out(
        self,
        tx: TxContext,
        *,
        clocked_in_hours: Annotated[Decimal, field(description="本班核定工时（小时，必填，须大于 0 且不超过 24）")],
        shift_id: Annotated[Optional[Ref.where(ClockInShift, status="CLOCKED_IN")], field(default=None, description="待下班打卡的班次单（自然人本人可留空自动匹配）")] = None,
    ) -> dict[str, Any]:
        """咖啡师打卡下班：固化本班有效工时与出杯数，自动核算应发工资并流转至待店长核薪状态。"""
        actor_pid = _extract_person_id(tx.actor.actor_id)
        if actor_pid is None and tx.actor.role != "admin":
            raise InvariantError("当前身份尚未绑定在岗雇员，无法操作下班打卡", code="BARISTA_NOT_ACTIVE")
        shf: ClockInShift | None = None
        if shift_id:
            shf = tx.require(ClockInShift, shift_id)
        elif actor_pid is not None:
            shf = _find_active_shift(tx, actor_pid)
        if shf is None:
            raise InvariantError("未找到处于当班中的考勤班次", code="ACTIVE_SHIFT_REQUIRED")
        if actor_pid is not None and shf.person_id != actor_pid:
            raise InvariantError("咖啡师只能结束本人当班班次，不可代他人打卡下班", code="FORBIDDEN_OTHER_PERSON_SHIFT")
        if shf.status != "CLOCKED_IN":
            raise InvariantError(f"班次 {shf.shift_id} 非当班中状态，不可重复下班打卡", code="SHIFT_NOT_CLOCKED_IN")
        hrs = _q2(clocked_in_hours)
        if hrs <= _ZERO or hrs > Decimal("24.00"):
            raise InvariantError("核定工时必须大于 0 且不超过 24 小时", code="INVALID_SHIFT_HOURS")
        shf.clocked_in_hours = hrs
        shf.computed_wage = _q2(shf.hourly_wage * hrs + shf.commission_per_cup * Decimal(shf.orders_served))
        shf.status = "CLOCKED_OUT"
        return {
            "考勤班次单号": shf.shift_id, "咖啡师姓名": shf.barista_name, "核定工时": f"{hrs:.2f}",
            "本班出杯数": shf.orders_served, "核算应发工资（元）": f"{shf.computed_wage:.2f}", "班次状态": "已下班待核薪",
        }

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
        """代客接单：可直接点选常备饮品快速下单，也支持手填定制饮品与售价。"""
        if tx.actor.role != "admin" and _extract_person_id(tx.actor.actor_id) is None:
            raise InvariantError(
                "当前身份尚未打卡当班（需绑定在岗雇员并先打卡上班），禁止代客接单",
                code="SHIFT_CLOCK_IN_REQUIRED",
            )
        return _create_coffee_order(
            tx,
            register_id=register_id,
            customer_name=customer_name,
            menu_item_id=menu_item_id,
            drink_name=drink_name,
            price=price,
        )

    @op(readonly=False, roles=("BaristaRole", "admin"))
    def brew_and_serve(
        self,
        tx: TxContext,
        *,
        order_id: Annotated[Ref.where(CoffeeOrder, status="PENDING", price_field="price"), field(description="待制作订单")],
    ) -> dict[str, Any]:
        """制作出杯并收银：所有非管理员咖啡师操作员必须绑定在岗雇员并已打卡当班；钱包已清算订单不重复入账，现金订单同步入账。"""
        order = tx.require(CoffeeOrder, order_id)
        if order.status != "PENDING":
            raise InvariantError(f"订单 {order.order_id} 当前不是待制作状态，不可重复出杯", code="ORDER_NOT_PENDING")
        active_shift = _require_active_barista_shift(tx, action_label="出杯收银")
        wset: WalletOrderSettlement | None = None
        for ws in tx.query(WalletOrderSettlement, order_id=order.order_id):
            wset = ws
            break
        if wset is not None:
            if wset.status == "IN_TRANSIT":
                raise InvariantError(
                    f"订单 {order.order_id} 仍在跨世界钱包扣款清算中，请等待收款确认后再出杯",
                    code="WALLET_PAYMENT_IN_TRANSIT",
                )
            if wset.status == "PAYMENT_FAILED":
                raise InvariantError(
                    f"订单 {order.order_id} 跨世界钱包扣款被拒，禁止制作出杯",
                    code="WALLET_PAYMENT_FAILED",
                )
        reg = tx.require(CafeRegister, order.register_id)
        order.served_by_actor = tx.actor.actor_id
        order.status = "SERVED"
        if wset is None:
            reg.total_revenue = _q2(reg.total_revenue + order.price)
            reg.cash_balance = _q2(reg.cash_balance + order.price)
        reg.orders_served += 1
        if active_shift is not None:
            active_shift.orders_served += 1
        return {
            "订单编号": order.order_id,
            "出杯咖啡师": order.served_by_actor,
            "收银台余额（元）": f"{reg.cash_balance:.2f}",
            "累计出杯数": reg.orders_served,
            "结算方式": "自然人钱包已清算" if wset is not None else "门店现收",
        }

    @op(readonly=False, roles=("BaristaRole", "admin"))
    def cancel_order(
        self,
        tx: TxContext,
        *,
        order_id: Annotated[Ref.where(CoffeeOrder, status="PENDING", price_field="price"), field(description="待取消订单")],
        reason: Annotated[str, field(description="取消原因")],
    ) -> dict[str, Any]:
        """取消未出杯订单：现金订单不影响收银台余额；已通过自然人钱包扣款清算的订单自动原路退款回自然人账户。"""
        if tx.actor.role != "admin" and _extract_person_id(tx.actor.actor_id) is None:
            raise InvariantError(
                "当前身份尚未打卡当班（需绑定在岗雇员并先打卡上班），禁止取消订单",
                code="SHIFT_CLOCK_IN_REQUIRED",
            )
        order = tx.require(CoffeeOrder, order_id)
        if order.status != "PENDING":
            raise InvariantError(f"订单 {order.order_id} 已出杯、已取消或已退单，不可直接撤销", code="ORDER_NOT_CANCELLABLE")
        if not reason.strip():
            raise InvariantError("取消原因不能为空", code="CANCEL_REASON_REQUIRED")
        wallet_refunded = False
        for wset in tx.query(WalletOrderSettlement, order_id=order.order_id):
            if wset.status == "IN_TRANSIT":
                raise InvariantError("钱包扣款尚在途，请待清算落定后再办理撤单", code="WALLET_PAYMENT_IN_TRANSIT")
            if wset.status == "SETTLED":
                reg = tx.require(CafeRegister, order.register_id)
                amt = _q2(wset.amount)
                if amt > _q2(reg.cash_balance):
                    raise InvariantError(
                        f"收银台现金余额 {reg.cash_balance:.2f} 元不足以原路退回钱包款项 {amt:.2f} 元",
                        code="INSUFFICIENT_REGISTER_CASH",
                    )
                reg.total_refunds = _q2(reg.total_refunds + amt)
                reg.cash_balance = _q2(reg.cash_balance - amt)
                wset.status = "REFUNDED"
                wallet_refunded = True
                tx.emit_service_call(
                    PayrollSettlementInterface,
                    "refund_customer_payment",
                    params={
                        "idempotency_key": f"WREF-{wset.settlement_id}",
                        "person_id": wset.payer_person_id,
                        "amount": str(amt),
                        "memo": f"{reg.shop_name}撤单原路退款（{order.order_id}）",
                        "settlement_id": wset.settlement_id,
                        "order_id": order.order_id,
                    },
                    idempotency_key=f"WREF-{wset.settlement_id}",
                    dead_letter_role="StoreManagerRole",
                    max_retries=1,
                )
            break
        order.cancel_reason = reason.strip()
        order.status = "CANCELLED"
        res: dict[str, Any] = {"订单编号": order.order_id, "订单状态": "已取消"}
        if wallet_refunded:
            res["钱包原路退款"] = f"{order.price:.2f} 元"
        return res

    @op(readonly=False, roles=("BaristaRole", "admin"), requires_confirm=True)
    def refund_order(
        self,
        tx: TxContext,
        *,
        order_id: Annotated[Ref.where(CoffeeOrder, status="SERVED", price_field="price"), field(description="需退单退款的已出杯订单")],
        reason: Annotated[str, field(description="退单退款原因（如 误点出杯、顾客退单）")],
    ) -> dict[str, Any]:
        """已出杯订单退单退款：冲红退款，同步扣减收银台现金与有效出杯数；钱包结算订单自动跨世界原路退回自然人存款。"""
        _require_active_barista_shift(tx, action_label="办理退单退款")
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
        served_pid = _extract_person_id(order.served_by_actor)
        if served_pid is not None:
            active_shift = _find_active_shift(tx, served_pid)
            if active_shift is not None and active_shift.orders_served > 0:
                active_shift.orders_served -= 1
        wallet_refunded_pid = ""
        for wset in tx.query(WalletOrderSettlement, order_id=order.order_id):
            if wset.status == "SETTLED":
                wset.status = "REFUNDED"
                wallet_refunded_pid = wset.payer_person_id
                tx.emit_service_call(
                    PayrollSettlementInterface,
                    "refund_customer_payment",
                    params={
                        "idempotency_key": f"WREF-{wset.settlement_id}",
                        "person_id": wset.payer_person_id,
                        "amount": str(_q2(wset.amount)),
                        "memo": f"{reg.shop_name}退单原路退款（{order.order_id}）",
                        "settlement_id": wset.settlement_id,
                        "order_id": order.order_id,
                    },
                    idempotency_key=f"WREF-{wset.settlement_id}",
                    dead_letter_role="StoreManagerRole",
                    max_retries=1,
                )
            break
        res: dict[str, Any] = {
            "订单编号": order.order_id, "订单状态": "已退单退款", "退款金额（元）": f"{order.price:.2f}",
            "收银台余额（元）": f"{reg.cash_balance:.2f}", "累计出杯数": reg.orders_served,
        }
        if wallet_refunded_pid:
            res["钱包原路退款"] = f"已原路退回自然人 {wallet_refunded_pid}"
        return res

    # ------------------------------------------------------------------
    # 系统/对端回执内部动作（仅 admin / 运行态适配器可调用）
    # ------------------------------------------------------------------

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
        """仅当收到自然人世界明确业务拒收时，将在途资金原路退回门店收银现金。"""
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
    def settle_wallet_order_payment(
        self,
        tx: TxContext,
        *,
        settlement_id: Annotated[Ref[WalletOrderSettlement], field(description="已收到自然人钱包扣款回执的清算单")],
    ) -> dict[str, Any]:
        """收到自然人世界明确扣款入账回执后，确认收款并同步计入门店收银台账（四式记账守恒）。"""
        ws = tx.require(WalletOrderSettlement, settlement_id)
        if ws.status != "IN_TRANSIT":
            raise InvariantError(f"钱包清算单 {ws.settlement_id} 非在途状态", code="WALLET_SETTLEMENT_NOT_IN_TRANSIT")
        reg = tx.require(CafeRegister, ws.register_id)
        amt = _q2(ws.amount)
        reg.total_revenue = _q2(reg.total_revenue + amt)
        reg.cash_balance = _q2(reg.cash_balance + amt)
        ws.status = "SETTLED"
        return {
            "钱包清算单号": ws.settlement_id,
            "清算状态": "已入账收款",
            "实收金额（元）": f"{amt:.2f}",
            "当前现金余额（元）": f"{reg.cash_balance:.2f}",
        }

    @op(readonly=False, roles=("admin",))
    def fail_wallet_order_payment(
        self,
        tx: TxContext,
        *,
        settlement_id: Annotated[Ref[WalletOrderSettlement], field(description="被对端明确拒扣的钱包清算单")],
        reason: Annotated[str, field(description="扣款失败原因")],
    ) -> dict[str, Any]:
        """自然人世界明确拒扣（如余额不足或付款码无效/撤销）时，关闭清算单并同步取消关联未出杯订单，严禁虚增门店现金。"""
        ws = tx.require(WalletOrderSettlement, settlement_id)
        if ws.status != "IN_TRANSIT":
            raise InvariantError(f"钱包清算单 {ws.settlement_id} 非在途状态", code="WALLET_SETTLEMENT_NOT_IN_TRANSIT")
        clean_reason = reason.strip() or "自然人钱包扣款被拒"
        ws.fail_reason = clean_reason
        ws.status = "PAYMENT_FAILED"
        order = tx.get(CoffeeOrder, ws.order_id)
        if order is not None and order.status == "PENDING":
            order.cancel_reason = f"钱包扣款失败：{clean_reason}"
            order.status = "CANCELLED"
        return {
            "钱包清算单号": ws.settlement_id,
            "关联订单号": ws.order_id,
            "清算状态": "扣款被拒",
            "失败原因": clean_reason,
        }

    @op(readonly=False, roles=("admin",))
    def record_voluntary_resignation(
        self,
        tx: TxContext,
        *,
        assignment_id: Annotated[Ref[BaristaAssignment], field(description="已主动辞职的在岗聘任单")],
        reason: Annotated[str, field(default="自然人已在个人世界主动辞职", description="离职说明")] = "自然人已在个人世界主动辞职",
    ) -> dict[str, Any]:
        """本地记账受聘方主动辞职（绝不反向回调对端，杜绝解绑回环），并自动结算其未关闭的当班班次。"""
        asgn = tx.require(BaristaAssignment, assignment_id)
        if asgn.status != "ACTIVE":
            raise InvariantError(f"聘任单 {asgn.assignment_id} 非在岗状态", code="BARISTA_ALREADY_REVOKED")
        asgn.dismiss_reason = reason.strip() or "自然人已在个人世界主动辞职"
        asgn.status = "REVOKED"
        closed_shifts: list[str] = []
        for sh in tx.query(ClockInShift, assignment_id=asgn.assignment_id):
            if sh.status == "CLOCKED_IN":
                sh.computed_wage = _q2(sh.hourly_wage * sh.clocked_in_hours + sh.commission_per_cup * sh.orders_served)
                sh.status = "CLOCKED_OUT"
                closed_shifts.append(sh.shift_id)
        res: dict[str, Any] = {"聘任单编号": asgn.assignment_id, "上岗状态": "已离岗解绑"}
        if closed_shifts:
            res["自动结班班次"] = closed_shifts
        return res

    # ------------------------------------------------------------------
    # 只读 KPI 派生指标（纯状态投影，零副作用，受岗位权限约束）
    # ------------------------------------------------------------------

    @op(
        readonly=True,
        kpi=True,
        kpi_unit="元",
        kpi_entity=CafeRegister,
        roles=("StoreManagerRole", "admin"),
    )
    def kpi_cash_balance(self, ctx: ReadContext) -> Decimal:
        """当前现金余额：汇总门店全部收银台的实时现金余额。"""
        return sum((_q2(reg.cash_balance) for reg in ctx.query(CafeRegister)), _ZERO)

    @op(
        readonly=True,
        kpi=True,
        kpi_unit="元",
        kpi_entity=CoffeeOrder,
        roles=("StoreManagerRole", "admin"),
    )
    def kpi_net_revenue(self, ctx: ReadContext) -> Decimal:
        """净营业收入：累计营业收入扣除累计退单退款后的门店净营收。"""
        return sum(
            (_q2(reg.total_revenue - reg.total_refunds) for reg in ctx.query(CafeRegister)),
            _ZERO,
        )

    @op(
        readonly=True,
        kpi=True,
        kpi_unit="人",
        kpi_entity=BaristaAssignment,
        roles=("StoreManagerRole", "admin"),
    )
    def kpi_active_baristas(self, ctx: ReadContext) -> int:
        """在岗咖啡师：当前处于在岗履职状态的自然人聘任数。"""
        return sum(1 for _ in ctx.query(BaristaAssignment, status="ACTIVE"))

    @op(
        readonly=True,
        kpi=True,
        kpi_unit="班",
        kpi_entity=ClockInShift,
        roles=("StoreManagerRole", "admin"),
    )
    def kpi_pending_payroll_shifts(self, ctx: ReadContext) -> int:
        """待核薪班次：已下班待店长审核并发起跨世界发薪清算的考勤班次数。"""
        return sum(1 for _ in ctx.query(ClockInShift, status="CLOCKED_OUT"))

    @op(
        readonly=True,
        kpi=True,
        kpi_unit="单",
        kpi_entity=CoffeeOrder,
        roles=("BaristaRole", "admin"),
    )
    def kpi_pending_orders(self, ctx: ReadContext) -> int:
        """待制作订单：当前排队等待咖啡师制作出杯的咖啡订单数。"""
        return sum(1 for _ in ctx.query(CoffeeOrder, status="PENDING"))

    @op(
        readonly=True,
        kpi=True,
        kpi_unit="杯",
        kpi_entity=CoffeeOrder,
        roles=("BaristaRole", "admin"),
    )
    def kpi_served_cups(self, ctx: ReadContext) -> int:
        """有效出杯数：累计已完成出杯收银且未发生退单退款的咖啡杯数。"""
        return sum(1 for _ in ctx.query(CoffeeOrder, status="SERVED"))

    @op(
        readonly=True,
        kpi=True,
        kpi_unit="%",
        roles=("BaristaRole", "admin"),
    )
    def kpi_order_fulfillment_rate(self, ctx: ReadContext) -> Decimal:
        """出杯履约率：已出杯收银订单占全部已完结订单（出杯/取消/退单）的百分比。"""
        finalized = [
            o for o in ctx.query(CoffeeOrder) if o.status in ("SERVED", "CANCELLED", "REFUNDED")
        ]
        if not finalized:
            return Decimal("0")
        served = sum(1 for o in finalized if o.status == "SERVED")
        return ((Decimal(served) * Decimal("100")) / Decimal(len(finalized))).quantize(
            Decimal("0.1"), rounding=ROUND_HALF_UP
        )

    # ------------------------------------------------------------------
    # 只读查询
    # ------------------------------------------------------------------

    @op(readonly=True, roles=("StoreManagerRole", "admin"))
    def query_shop_summary(
        self,
        ctx: ReadContext,
        *,
        register_id: Annotated[Ref.with_price(CafeRegister, "cash_balance"), field(description="收银台编号")],
    ) -> dict[str, Any]:
        """查询门店当日经营与现金汇总（仅店长与管理员可见）。"""
        reg = ctx.get(CafeRegister, register_id)
        if reg is None:
            return {"提示": "未找到收银台"}
        return {
            "门店名称": reg.shop_name, "期初备用金（元）": f"{reg.opening_cash:.2f}",
            "累计营业收入（元）": f"{reg.total_revenue:.2f}", "累计退单退款（元）": f"{reg.total_refunds:.2f}",
            "净营业收入（元）": f"{_q2(reg.total_revenue - reg.total_refunds):.2f}",
            "累计已发工资（元）": f"{reg.total_wages_paid:.2f}", "在途待清算工资（元）": f"{reg.wages_in_transit:.2f}",
            "当前现金余额（元）": f"{reg.cash_balance:.2f}", "累计出杯单数": reg.orders_served,
        }

    @op(readonly=True, roles=("StoreManagerRole", "BaristaRole", "admin"))
    def list_shift_records(
        self,
        ctx: ReadContext,
        *,
        person_id: Annotated[str, field(default="", description="按自然人编号筛选（咖啡师本人调用自动限定本人）")] = "",
        status: Annotated[str, field(default="", description="按班次状态筛选（留空查全部）")] = "",
    ) -> list[dict[str, Any]]:
        """查询考勤班次单：店长可查看全部班次用于核薪，咖啡师本人仅查看自己的班次记录。"""
        label_map = ClockInShift.__state_labels__
        filters: dict[str, Any] = {}
        clean_pid = person_id.strip()
        if clean_pid:
            filters["person_id"] = clean_pid
        clean_status = status.strip()
        if clean_status:
            filters["status"] = clean_status
        rows: list[dict[str, Any]] = []
        for shf in ctx.query(ClockInShift, **filters):
            rows.append({
                "考勤班次单号": shf.shift_id, "自然人编号": shf.person_id, "咖啡师姓名": shf.barista_name,
                "班次状态": label_map.get(shf.status, shf.status), "本班出杯数": shf.orders_served,
                "核定工时": f"{shf.clocked_in_hours:.2f}", "核算应发工资（元）": f"{shf.computed_wage:.2f}",
                "发薪清算单号": shf.remittance_id or "",
            })
        return rows


@mini_cafe.service
class CafePublicService(Service):
    """对外公开顾客自助服务（Provides）：仅开放菜单浏览、自助点单与订单状态查询，严禁泄露收银/发薪/聘任等内部信息。"""

    public: ClassVar[bool] = True

    @op(readonly=True, roles=("CustomerSelfServiceRole", "admin"))
    def list_public_menu(self, ctx: ReadContext) -> list[dict[str, str]]:
        """只读查询门店当前在售饮品菜单（不含售罄品或任何门店财务数据）。"""
        return [
            {"饮品编号": item.item_id, "饮品名称": item.drink_name, "标准售价（元）": f"{item.unit_price:.2f}"}
            for item in ctx.query(DrinkMenuItem, status="ON_SALE")
        ]

    @op(readonly=False, roles=("CustomerSelfServiceRole", "admin"))
    def self_place_order(
        self,
        tx: TxContext,
        *,
        drink_name: Annotated[str, field(description="在售饮品名称（例如：冰美式、热拿铁、燕麦拿铁、澳白咖啡、手冲瑰夏）")],
        customer_name: Annotated[str, field(default="自助顾客", description="顾客称呼")] = "自助顾客",
    ) -> dict[str, Any]:
        """顾客自助或柜台代客提交点单：自动定位本店收银台并强制按官方菜单价计费，不暴露内部台账。"""
        regs = list(tx.query(CafeRegister))
        if not regs:
            raise InvariantError("门店尚未开台，暂无法受理自助点单", code="REGISTER_NOT_OPEN")
        eff_reg_id = regs[0].register_id
        clean_drink = drink_name.strip()
        matched_item: DrinkMenuItem | None = None
        if clean_drink:
            for item in tx.query(DrinkMenuItem):
                if item.drink_name.strip() == clean_drink:
                    if item.status != "ON_SALE":
                        raise InvariantError(
                            f"饮品「{item.drink_name}」当前已暂售罄，请选择其他在售饮品",
                            code="MENU_ITEM_SOLD_OUT",
                        )
                    matched_item = item
                    break
        if matched_item is None:
            raise InvariantError(
                "请选择当前在售菜单中的饮品进行自助或柜台点单",
                code="PUBLIC_MENU_ITEM_REQUIRED",
            )
        return _create_coffee_order(
            tx,
            register_id=eff_reg_id,
            customer_name=customer_name,
            menu_item_id=matched_item.item_id,
            drink_name=matched_item.drink_name,
            price=matched_item.unit_price,
        )

    @op(readonly=False, roles=("CustomerSelfServiceRole", "admin"))
    def self_place_wallet_order(
        self,
        tx: TxContext,
        *,
        drink_name: Annotated[str, field(description="在售饮品名称（例如：冰美式、热拿铁、燕麦拿铁、澳白咖啡、手冲瑰夏）")],
        payer_person_id: Annotated[str, field(description="付款自然人编号（如 P-ZHANG）")],
        payment_auth_code: Annotated[str, field(description="个人钱包消费付款授权码（在自然人世界本人签发，如 PAYAUTH-001）")],
        customer_name: Annotated[str, field(default="", description="顾客称呼（留空则自动记为自然人编号）")] = "",
    ) -> dict[str, Any]:
        """自然人钱包跨世界付款点单：凭本人签发的消费付款授权码实时从自然人存款扣款并入账门店（零凭空造币、严格四式记账守恒）。"""
        regs = list(tx.query(CafeRegister))
        if not regs:
            raise InvariantError("门店尚未开台，暂无法受理自助点单", code="REGISTER_NOT_OPEN")
        reg = regs[0]
        clean_pid = payer_person_id.strip()
        clean_code = payment_auth_code.strip()
        if not clean_pid or not clean_code:
            raise InvariantError("请提供付款自然人编号与本人签发的消费付款授权码", code="WALLET_PAYMENT_AUTH_REQUIRED")
        clean_drink = drink_name.strip()
        matched_item: DrinkMenuItem | None = None
        if clean_drink:
            for item in tx.query(DrinkMenuItem):
                if item.drink_name.strip() == clean_drink:
                    if item.status != "ON_SALE":
                        raise InvariantError(
                            f"饮品「{item.drink_name}」当前已暂售罄，请选择其他在售饮品",
                            code="MENU_ITEM_SOLD_OUT",
                        )
                    matched_item = item
                    break
        if matched_item is None:
            raise InvariantError(
                "请选择当前在售菜单中的饮品进行钱包付款点单",
                code="PUBLIC_MENU_ITEM_REQUIRED",
            )
        ord_res = _create_coffee_order(
            tx,
            register_id=reg.register_id,
            customer_name=customer_name.strip() or clean_pid,
            menu_item_id=matched_item.item_id,
            drink_name=matched_item.drink_name,
            price=matched_item.unit_price,
        )
        order_id = str(ord_res["订单编号"])
        amt = _q2(matched_item.unit_price)
        settle_id = tx.generate_id(WalletOrderSettlement)
        idem = f"WSET-{settle_id}"
        tx.add(
            WalletOrderSettlement(
                settlement_id=settle_id,
                register_id=reg.register_id,
                order_id=order_id,
                payer_person_id=clean_pid,
                payment_auth_code=clean_code,
                amount=amt,
                idempotency_key=idem,
                status="IN_TRANSIT",
            )
        )
        tx.emit_service_call(
            PayrollSettlementInterface,
            "collect_customer_payment",
            params={
                "idempotency_key": idem,
                "person_id": clean_pid,
                "payment_auth_code": clean_code,
                "amount": str(amt),
                "memo": f"{reg.shop_name}消费点单：{matched_item.drink_name}（{order_id}）",
                "settlement_id": settle_id,
                "order_id": order_id,
                "register_id": reg.register_id,
            },
            idempotency_key=idem,
            dead_letter_role="StoreManagerRole",
            max_retries=1,
        )
        return {
            "订单编号": order_id,
            "钱包清算单号": settle_id,
            "付款自然人": clean_pid,
            "饮品名称": matched_item.drink_name,
            "金额（元）": f"{amt:.2f}",
            "订单状态": "待制作（跨世界钱包扣款清算）",
        }

    @op(readonly=True, roles=("CustomerSelfServiceRole", "admin"))
    def query_order_status(
        self,
        ctx: ReadContext,
        *,
        order_id: Annotated[str, field(description="订单编号")],
    ) -> dict[str, str]:
        """查询指定订单的制作状态（仅返回订单公开信息，不含收银与内部员工数据）。"""
        order = ctx.get(CoffeeOrder, order_id)
        if order is None:
            return {"提示": "未找到对应订单"}
        status_zh = CoffeeOrder.__state_labels__.get(order.status, order.status)
        return {
            "订单编号": order.order_id, "顾客称呼": order.customer_name, "饮品名称": order.drink_name,
            "金额（元）": f"{order.price:.2f}", "订单状态": status_zh,
        }


@mini_cafe.role(label="店长")
class StoreManagerRole(Role):
    """店长岗位（内部管理）：负责开台、菜单维护、外部自然人聘任与解聘、审核已下班考勤班次并发起跨世界发薪清算。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "CafeCounterService.open_register",
        "CafeCounterService.add_menu_item",
        "CafeCounterService.set_menu_item_status",
        "CafeCounterService.hire_federated_barista",
        "CafeCounterService.withdraw_pending_assignment",
        "CafeCounterService.dismiss_barista",
        "CafeCounterService.remit_shift_wage",
        "CafeCounterService.remit_barista_wage",
        "CafeCounterService.retry_in_transit_wage",
    )
    allowed_readonly_services: ClassVar[tuple[str, ...]] = (
        "CafeCounterService.kpi_cash_balance",
        "CafeCounterService.kpi_net_revenue",
        "CafeCounterService.kpi_active_baristas",
        "CafeCounterService.kpi_pending_payroll_shifts",
        "CafeCounterService.query_shop_summary",
        "CafeCounterService.list_shift_records",
        "WorkerDirectoryInterface.list_available_workers",
    )

    @sop(trigger="门店开台、聘任管理与考勤核薪清算指引")
    def guide(self) -> str:
        """1. 确认当日收银台已开台并维护好在售饮品菜单；2. 从外部公开名录挑选自然人发起聘任，待对端确认后自动上岗；3. 咖啡师下班打卡后核对班次出杯数与应发工资，发起跨世界发薪清算；遇未知超时单仅持原幂等键重试核验，严禁重复扣款。"""
        return "严守最小权限与跨世界清算闭环，确保现金账实守恒"


@mini_cafe.role(label="咖啡师")
class BaristaRole(Role):
    """咖啡师岗位（对内入驻岗位）：负责打卡上班/下班、代客接单、出杯收银、未出杯撤单与误单退单退款。严禁开台、改菜单、招退自己或给自己发薪。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "CafeCounterService.clock_in",
        "CafeCounterService.clock_out",
        "CafeCounterService.place_order",
        "CafeCounterService.brew_and_serve",
        "CafeCounterService.cancel_order",
        "CafeCounterService.refund_order",
    )
    allowed_readonly_services: ClassVar[tuple[str, ...]] = (
        "CafeCounterService.kpi_pending_orders",
        "CafeCounterService.kpi_served_cups",
        "CafeCounterService.kpi_order_fulfillment_rate",
        "CafeCounterService.list_shift_records",
    )

    @sop(trigger="咖啡师打卡执业与接单出杯指引")
    def guide(self) -> str:
        """1. 当班前必须先打卡上班建立考勤班次；2. 受理顾客点单并及时出杯收银（未打卡禁止出杯收银）；3. 未出杯可撤单，误点出杯或顾客退单须填原因办理退单退款；4. 当班结束后及时打卡下班，等待店长审核班次并发起跨世界发薪清算。"""
        return "先打卡再出杯，准确履约，下班待核薪"

    @objective(goal="高效完成当班出杯并确保考勤与收银记录零差错", metric="orders_served", mode="kpi")
    def shift_mandate(self) -> str:
        """在遵守打卡上班红线与每笔订单账实一致前提下，尽量多出杯以获得更多当班提成。"""
        return "先打卡上岗，多出杯拿提成，确保账目准确无误"


@mini_cafe.role(public=True, label="门店柜台接待")
class CustomerSelfServiceRole(Role):
    """门店对外柜台接待岗位（public=True · 联结主义对话窗口）：负责自然语言饮品导购、确认后代为点单与订单进度查询；支持咖啡师与店长接管会话，严禁接触收银余额、发薪或聘任等内部数据。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "CafePublicService.self_place_order",
        "CafePublicService.self_place_wallet_order",
    )
    allowed_readonly_services: ClassVar[tuple[str, ...]] = (
        "CafePublicService.list_public_menu",
        "CafePublicService.query_order_status",
    )
    staff_roles: ClassVar[tuple[str, ...]] = ("BaristaRole", "StoreManagerRole")

    @sop(trigger="顾客在门店柜台咨询饮品、自然语言点单或查询订单进度时")
    def guide(self) -> str:
        """1. 顾客咨询菜单或价格时，先查询当前在售饮品菜单与标准售价；
        2. 顾客用自然语言点单时，核对饮品名称、售价与顾客称呼；信息不全先礼貌追问，涉及下单前先向顾客复述确认，确认后再提交点单（只需饮品名称与顾客称呼）并告知订单编号；
        3. 顾客查单时，查询订单进度并返回订单制作状态；
        4. 严格隔离内部信息：任何情况下不得透露或编造收银台现金余额、员工工资、聘任合同或他人订单隐私。"""
        return "自然语言导购、复述确认后代下单、查订单进度，严格隔离内部经营数据"
