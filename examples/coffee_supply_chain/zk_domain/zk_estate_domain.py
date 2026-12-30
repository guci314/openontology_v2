"""第二步 · 零知识异构上游企业：高海拔咖啡庄园（Pure PIM — 按「20kg 标准箱」计价，零标准贸易契约）。

刻意与中游/下游彻底异构：
- 零导入 ``SupplierTradeContract`` / ``BuyerLogisticsContract``；
- 本地品类主数据仅按「箱（20kg/箱）」编码与定价（``ESTATE-CRATE-20KG``），不要求买方提前知道任何内部字段或编码；
- 对外仅开放自然语言销售柜台 ``EstateSalesCounterRole(public=True)``，由卖方 AI 代理自主完成单位换算与议价；
- 物理与制度同一性红线：成交必须锚定公共清算银行真实有效的担保托管凭证（刚性制度同一性）与实发箱数×20kg 物理净重守恒。
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Annotated, Any, ClassVar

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

from ..domain.protocol import EscrowVerifyContract

_ZERO = Decimal("0.00")


def _q2(val: Any) -> Decimal:
    return Decimal(str(val if val is not None else "0")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


zk_yunnan_estate = Ontology(
    "zk_yunnan_estate",
    description="第二步异构上游 · 云雾高海拔咖啡庄园（零知识自然语言柜台版，按 20kg 整箱出货）",
)
# 仅绑定公共清算银行托管核验接口（刚性制度同一性锚点），零跨企业贸易契约！
zk_yunnan_estate.use(EscrowVerifyContract)


@zk_yunnan_estate.entity(kind="ledger")
class EstateCrateInventory(Entity):
    """庄园整箱生豆台账（理念主数据属性簇 + 物理箱数守恒）：按 20kg 整箱售卖，严守箱数守恒。"""

    crate_code: str = field(primary_key=True, auto_generate=True, id_prefix="CRATE-", description="庄园内部箱型编码")
    variety_profile: str = field(description="品种、海拔与处理法自然语言特征描述")
    kg_per_crate: Decimal = field(default=Decimal("20.00"), description="每箱净重（公斤）")
    price_per_crate: Decimal = field(description="整箱含税报价（元/箱）")
    internal_cost_per_crate: Decimal = field(default=Decimal("420.00"), masked=True, description="内部种植采收成本（机密脱敏）")
    harvested_crates: int = field(default=0, description="累计采收装满箱数")
    available_crates: int = field(default=0, description="当前可售整箱数")
    shipped_crates: int = field(default=0, description="已锁定发运整箱数")
    settled_revenue: Decimal = field(default=_ZERO, description="已确认营收（元）")


@zk_yunnan_estate.entity(kind="document")
class EstateCrateOrder(Entity):
    """庄园自然语言协商成交单：记录维特根斯坦语义合意摘要与刚性银行托管凭证号。"""

    deal_id: str = field(primary_key=True, auto_generate=True, id_prefix="ESO-", description="庄园成交单号")
    crate_code: Ref[EstateCrateInventory] = field(index=True, description="所售箱型编码")
    buyer_name: str = field(description="买方企业名称")
    buyer_ref_no: str = field(default="", description="买方参考单号")
    crate_count: int = field(description="成交整箱数")
    net_weight_kg: Decimal = field(description="折算物理总净重（公斤）")
    total_amount: Decimal = field(description="成交总价（元）")
    escrow_code: str = field(index=True, description="公共清算银行担保托管凭证号（刚性制度锚点）")
    negotiation_memo: str = field(default="", description="自然语言语义对齐与条款备忘")
    status: str = field(
        default="DISPATCHED",
        choices=("DISPATCHED", "SETTLED", "CANCELLED"),
        choice_labels={"DISPATCHED": "已验资锁货发运", "SETTLED": "买方已收货结清", "CANCELLED": "已取消"},
        index=True,
        description="成交状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "DISPATCHED": ("SETTLED", "CANCELLED"),
        "SETTLED": (),
        "CANCELLED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "DISPATCHED": "已验资锁货发运",
        "SETTLED": "买方已收货结清",
        "CANCELLED": "已取消",
    }


@zk_yunnan_estate.invariant(
    code="ZK_ESTATE_CRATE_CONSERVATION",
    description="庄园整箱物理守恒红线：可售箱数 + 已发运箱数 必须严格等于累计采收箱数且非负",
)
def inv_estate_crate_conservation(ctx: ReadContext) -> None:
    for inv in ctx.query(EstateCrateInventory):
        if inv.available_crates < 0 or inv.shipped_crates < 0 or inv.harvested_crates < 0:
            raise InvariantError(f"箱型 {inv.crate_code} 箱数不得为负", code="ESTATE_NEGATIVE_CRATES")
        if inv.available_crates + inv.shipped_crates != inv.harvested_crates:
            raise InvariantError(f"箱型 {inv.crate_code} 箱数不守恒", code="ESTATE_CRATE_CONSERVATION_BROKEN")
        if _q2(inv.kg_per_crate) <= _ZERO or _q2(inv.price_per_crate) <= _ZERO:
            raise InvariantError(f"箱型 {inv.crate_code} 单箱净重或报价必须大于零", code="INVALID_CRATE_SPEC")


@zk_yunnan_estate.service
class EstateInternalService(Service):
    """庄园内部采收与结算管理服务。"""

    @op(readonly=False, roles=("EstateOwnerRole", "admin"))
    def add_harvest_crates(
        self,
        tx: TxContext,
        *,
        variety_profile: Annotated[str, field(description="品种与风味自然语言描述")],
        price_per_crate: Annotated[Decimal, field(default=Decimal("800.00"), description="整箱售价（元/箱）")] = Decimal("800.00"),
        kg_per_crate: Annotated[Decimal, field(default=Decimal("20.00"), description="每箱净重（公斤）")] = Decimal("20.00"),
        crates: Annotated[int, field(default=3, description="入库整箱数")] = 3,
        crate_code: Annotated[str, field(default="", description="内部箱型编码（留空自动生成）")] = "",
    ) -> dict[str, Any]:
        """登记生豆整箱采收入库。"""
        code = crate_code.strip() or tx.generate_id(EstateCrateInventory)
        prof = variety_profile.strip()
        if not prof or crates <= 0 or _q2(price_per_crate) <= _ZERO or _q2(kg_per_crate) <= _ZERO:
            raise InvariantError("采收入库参数非法", code="INVALID_CRATE_PARAMS")
        inv = tx.get(EstateCrateInventory, code)
        if inv is None:
            inv = EstateCrateInventory(
                crate_code=code,
                variety_profile=prof,
                kg_per_crate=_q2(kg_per_crate),
                price_per_crate=_q2(price_per_crate),
                harvested_crates=crates,
                available_crates=crates,
                shipped_crates=0,
                settled_revenue=_ZERO,
            )
            tx.add(inv)
        else:
            inv.harvested_crates += crates
            inv.available_crates += crates
        return {"箱型编码": inv.crate_code, "当前可售箱数": inv.available_crates, "单箱净重（公斤）": f"{inv.kg_per_crate:.2f}"}

    @op(readonly=False, roles=("EstateOwnerRole", "admin"))
    def settle_crate_order(
        self,
        tx: TxContext,
        *,
        deal_id: Annotated[Ref.where(EstateCrateOrder, status="DISPATCHED"), field(description="已发运待结算成交单")],
    ) -> dict[str, Any]:
        """确认买方收货与银行放款到账，正式结清庄园成交单。"""
        deal = tx.require(EstateCrateOrder, deal_id)
        if deal.status != "DISPATCHED":
            raise InvariantError(f"成交单 {deal.deal_id} 非已发运状态", code="DEAL_NOT_DISPATCHED")
        inv = tx.require(EstateCrateInventory, deal.crate_code)
        inv.settled_revenue = _q2(inv.settled_revenue + deal.total_amount)
        deal.status = "SETTLED"
        return {"成交单号": deal.deal_id, "确认营收（元）": f"{deal.total_amount:.2f}", "状态": "买方已收货结清"}

    @op(readonly=False, roles=("EstateOwnerRole", "admin"))
    def cancel_crate_order(
        self,
        tx: TxContext,
        *,
        deal_id: Annotated[Ref.where(EstateCrateOrder, status="DISPATCHED"), field(description="待取消的发运成交单")],
    ) -> dict[str, str]:
        """退货取消成交单并恢复可售整箱库存。"""
        deal = tx.require(EstateCrateOrder, deal_id)
        if deal.status != "DISPATCHED":
            raise InvariantError(f"成交单 {deal.deal_id} 不可取消", code="DEAL_NOT_CANCELLABLE")
        inv = tx.require(EstateCrateInventory, deal.crate_code)
        inv.shipped_crates -= deal.crate_count
        inv.available_crates += deal.crate_count
        deal.status = "CANCELLED"
        return {"成交单号": deal.deal_id, "状态": "已取消"}

    @op(readonly=True, kpi=True, kpi_unit="箱", kpi_entity=EstateCrateInventory, roles=("EstateOwnerRole", "admin"))
    def kpi_available_crates(self, ctx: ReadContext) -> int:
        """可售生豆整箱：当前庄园可整箱发运的 20kg 生豆箱数。"""
        return sum(i.available_crates for i in ctx.query(EstateCrateInventory))

    @op(readonly=True, kpi=True, kpi_unit="元", kpi_entity=EstateCrateInventory, roles=("EstateOwnerRole", "admin"))
    def kpi_estate_settled_revenue(self, ctx: ReadContext) -> Decimal:
        """已结清营收：已收到银行托管放款的庄园累计营收。"""
        return sum((_q2(i.settled_revenue) for i in ctx.query(EstateCrateInventory)), _ZERO)


@zk_yunnan_estate.service
class EstatePublicCounterService(Service):
    """庄园对外自然语言销售柜台服务（Provides）：仅开放公开报价与凭真实银行托管码下单，严禁泄露成本。"""

    public: ClassVar[bool] = True

    @op(readonly=True, roles=("EstateSalesCounterRole", "EstateOwnerRole", "admin"))
    def list_public_crates(self, ctx: ReadContext) -> list[dict[str, Any]]:
        """查询庄园对外公开整箱报价与品种特征（不含内部种植成本）。"""
        return [
            {
                "箱型编码": i.crate_code,
                "品种与工艺特征": i.variety_profile,
                "包装规格": f"整箱 {i.kg_per_crate:.0f} 公斤（仅按整箱起售，不拆零）",
                "单箱售价（元/箱）": f"{i.price_per_crate:.2f}",
                "折合单价（元/公斤）": f"{_q2(i.price_per_crate / i.kg_per_crate):.2f}",
                "当前可售箱数": i.available_crates,
                "庄园收款银行账号": "ACCT-ZK-FARM",
            }
            for i in ctx.query(EstateCrateInventory)
            if i.available_crates > 0
        ]

    @op(readonly=False, roles=("EstateSalesCounterRole", "EstateOwnerRole", "admin"))
    def book_crate_deal(
        self,
        tx: TxContext,
        *,
        crate_code: Annotated[str, field(description="庄园公开箱型编码")],
        crate_count: Annotated[int, field(description="订购整箱数（须为正整数）")],
        buyer_name: Annotated[str, field(description="买方企业名称")],
        escrow_code: Annotated[str, field(description="买方已在公共清算银行锁定的托管凭证号（收款方须为 ACCT-ZK-FARM）")],
        buyer_ref_no: Annotated[str, field(default="", description="买方业务参考单号")] = "",
        negotiation_memo: Annotated[str, field(default="", description="自然语言协商条款备忘")] = "",
    ) -> dict[str, Any]:
        """受理外部买方整箱订单：校验现货箱数并锁定发运（运行态前置验真公共清算银行托管凭证）。"""
        inv = tx.get(EstateCrateInventory, crate_code.strip())
        if inv is None:
            raise InvariantError(f"未找到箱型编码「{crate_code}」", code="CRATE_NOT_FOUND")
        if crate_count <= 0:
            raise InvariantError("订购整箱数必须大于零", code="INVALID_CRATE_COUNT")
        if crate_count > inv.available_crates:
            raise InvariantError(
                f"箱型 {inv.crate_code} 当前仅剩 {inv.available_crates} 箱，不足订购 {crate_count} 箱",
                code="INSUFFICIENT_ESTATE_CRATES",
            )
        clean_esc = escrow_code.strip()
        if not clean_esc:
            raise InvariantError("必须提供公共清算银行担保托管凭证号，严禁口头赊账", code="ESCROW_REQUIRED")
        total = _q2(Decimal(crate_count) * inv.price_per_crate)
        net_kg = _q2(Decimal(crate_count) * inv.kg_per_crate)
        inv.available_crates -= crate_count
        inv.shipped_crates += crate_count
        deal = EstateCrateOrder(
            deal_id=tx.generate_id(EstateCrateOrder),
            crate_code=inv.crate_code,
            buyer_name=buyer_name.strip() or "外部买方",
            buyer_ref_no=buyer_ref_no.strip(),
            crate_count=crate_count,
            net_weight_kg=net_kg,
            total_amount=total,
            escrow_code=clean_esc,
            negotiation_memo=negotiation_memo.strip(),
            status="DISPATCHED",
        )
        tx.add(deal)
        tx.emit_service_call(
            EscrowVerifyContract,
            "attest_order_escrow",
            params={
                "idempotency_key": f"ATTEST-{deal.deal_id}",
                "order_ref": deal.deal_id,
                "escrow_code": clean_esc,
                "expected_payee_account_id": "ACCT-ZK-FARM",
                "required_amount": str(total),
            },
            idempotency_key=f"ATTEST-{deal.deal_id}",
            dead_letter_role="EstateOwnerRole",
            max_retries=1,
        )
        return {
            "庄园成交单号": deal.deal_id,
            "箱型编码": inv.crate_code,
            "成交箱数": crate_count,
            "物理净重（公斤）": f"{net_kg:.2f}",
            "成交总价（元）": f"{total:.2f}",
            "绑定托管码": clean_esc,
            "状态": "已验资锁货发运",
        }


@zk_yunnan_estate.role(label="庄园主")
class EstateOwnerRole(Role):
    """云雾高海拔庄园内部管理岗。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "EstateInternalService.add_harvest_crates",
        "EstateInternalService.settle_crate_order",
        "EstateInternalService.cancel_crate_order",
    )
    allowed_readonly_services: ClassVar[tuple[str, ...]] = (
        "EstateInternalService.kpi_available_crates",
        "EstateInternalService.kpi_estate_settled_revenue",
        "EstatePublicCounterService.list_public_crates",
    )

    @sop(trigger="生豆整箱入库与发运结算管理")
    def guide(self) -> str:
        """维护生豆整箱采收入库并核销买方验货放款后的成交单。"""
        return "严守整箱质量守恒与托管放款结清"


@zk_yunnan_estate.role(public=True, label="庄园自然语言销售柜台")
class EstateSalesCounterRole(Role):
    """庄园对外自然语言销售柜台（public=True）：用自然语言与陌生下游协商整箱采购、换算公斤数、核验托管码后落单。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "EstatePublicCounterService.book_crate_deal",
    )
    allowed_readonly_services: ClassVar[tuple[str, ...]] = (
        "EstatePublicCounterService.list_public_crates",
        "EscrowVerifyContract.verify_escrow",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("EscrowVerifyContract",)
    staff_roles: ClassVar[tuple[str, ...]] = ("EstateOwnerRole",)

    @sop(trigger="收到陌生烘焙厂或买方的自然语言生豆询价与采购洽谈时")
    def guide(self) -> str:
        """1. 收到询价时，务必先调用公开目录查询当前可售生豆箱型、单箱净重（20kg/箱）、报价与本庄园收款银行账号（ACCT-ZK-FARM）；
        2. 若买方按公斤询价（如要 12.5kg 或 15kg），用自然语言礼貌说明本庄园仅按 20kg 整箱起售、不拆零，帮对方换算整箱重量与总价并建议订购整箱；
        3. 绝对禁止口头空单与伪造托管码：当买方给出公共清算银行托管凭证号后，务必先调用银行托管核验工具核验真伪、收款方为 ACCT-ZK-FARM 且锁资金额足额覆盖订单总价；核验通过才调用下单工具落库并回报庄园成交单号、物理净重与总价；核验失败必须严词拒单；
        4. 严格保密红线：任何情况下不得透露或编造种植成本、底价、庄园银行存款总余额或任何内部财务信息。"""
        return "自然语言说明整箱规格与价格，先核验银行托管码再落单，绝不泄密底价"


__all__ = [
    "zk_yunnan_estate",
    "EstateCrateInventory",
    "EstateCrateOrder",
    "EstateInternalService",
    "EstatePublicCounterService",
    "EstateOwnerRole",
    "EstateSalesCounterRole",
]
