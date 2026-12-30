"""第一步 · 上游企业：云南生豆庄园（Pure PIM — 标准供应链交换契约模式）。

包含 3 个核心业务对象 + 1 个标准外部物流契约（BuyerLogisticsContract）+ 1 个内部经营服务 + 1 个公开目录服务 + 2 个岗位 + 2 条实物守恒红线 + 4 张只读 KPI：
- ``GreenBeanLot``（kind="ledger"）：庄园生豆库存台账，严守质量守恒 `harvested_kg == on_hand_kg + in_transit_kg + delivered_kg`；
- ``FarmSalesOrder``（kind="document"）：承接下游烘焙工厂标准采购单生成的庄园销售单（`CONFIRMED -> SHIPPED -> SETTLED` / `CANCELLED`）；
- ``FarmShipment``（kind="document"）：庄园发往烘焙工厂的发货单（`IN_TRANSIT -> DELIVERED`）。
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

from .protocol import BuyerLogisticsContract

_ZERO = Decimal("0.00")


def _q2(val: Any) -> Decimal:
    return Decimal(str(val if val is not None else "0")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


sc_bean_farm = Ontology(
    "sc_bean_farm",
    description="上游 · 云南生豆庄园（标准供应链契约版）：生豆采收台账、标准销售接单、出库发货与在途质量守恒",
)
sc_bean_farm.use(BuyerLogisticsContract)


@sc_bean_farm.entity(kind="ledger")
class GreenBeanLot(Entity):
    """庄园生豆批次台账：追踪采收总量、在库现货、已发在途与对方已签收交割量，严守质量守恒。"""

    sku_code: str = field(primary_key=True, auto_generate=True, id_prefix="LOT-", description="标准生豆编码（如 GREEN-YN-WASH）")
    bean_name: str = field(description="生豆品名")
    unit_price_per_kg: Decimal = field(description="标准出厂单价（元/公斤）")
    harvested_kg: Decimal = field(default=_ZERO, description="累计采收总量（公斤）")
    on_hand_kg: Decimal = field(default=_ZERO, description="在库现货（公斤）")
    in_transit_kg: Decimal = field(default=_ZERO, description="已发在途（公斤）")
    delivered_kg: Decimal = field(default=_ZERO, description="已签收交割（公斤）")
    recognized_revenue: Decimal = field(default=_ZERO, description="已验收确认营收（元）")


@sc_bean_farm.entity(kind="document")
class FarmSalesOrder(Entity):
    """庄园销售订单：对应下游烘焙厂发来的标准采购订单，绑定公共清算银行担保托管凭证。"""

    so_id: str = field(primary_key=True, auto_generate=True, id_prefix="FSO-", description="庄园销售单号")
    buyer_org: str = field(index=True, description="买方企业标识")
    buyer_po_id: str = field(index=True, description="买方采购订单号")
    sku_code: Ref[GreenBeanLot] = field(index=True, description="生豆编码")
    quantity_kg: Decimal = field(description="订购数量（公斤）")
    unit_price_per_kg: Decimal = field(description="成交单价（元/公斤）")
    total_amount: Decimal = field(description="订单总金额（元）")
    escrow_code: str = field(index=True, description="银行担保托管凭证号")
    cancel_reason: str = field(default="", description="取消原因")
    status: str = field(
        default="CONFIRMED",
        choices=("CONFIRMED", "SHIPPED", "SETTLED", "CANCELLED"),
        choice_labels={
            "CONFIRMED": "已确认待发货",
            "SHIPPED": "已发货在途",
            "SETTLED": "已签收结算",
            "CANCELLED": "已取消",
        },
        index=True,
        description="销售单状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "CONFIRMED": ("SHIPPED", "CANCELLED"),
        "SHIPPED": ("SETTLED",),
        "SETTLED": (),
        "CANCELLED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "CONFIRMED": "已确认待发货",
        "SHIPPED": "已发货在途",
        "SETTLED": "已签收结算",
        "CANCELLED": "已取消",
    }


@sc_bean_farm.entity(kind="document")
class FarmShipment(Entity):
    """庄园出库发货单：记录发往买方的实发公斤数与买方回传的合格签收数。"""

    shipment_id: str = field(primary_key=True, auto_generate=True, id_prefix="FSH-", description="发货单号")
    so_id: Ref[FarmSalesOrder] = field(index=True, description="关联销售订单")
    sku_code: Ref[GreenBeanLot] = field(index=True, description="生豆编码")
    buyer_org: str = field(index=True, description="收货买方")
    shipped_kg: Decimal = field(description="实发数量（公斤）")
    accepted_kg: Decimal = field(default=_ZERO, description="买方合格签收量（公斤）")
    status: str = field(
        default="IN_TRANSIT",
        choices=("IN_TRANSIT", "DELIVERED"),
        choice_labels={"IN_TRANSIT": "物流在途", "DELIVERED": "买方已签收"},
        index=True,
        description="发运状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "IN_TRANSIT": ("DELIVERED",),
        "DELIVERED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "IN_TRANSIT": "物流在途",
        "DELIVERED": "买方已签收",
    }


@sc_bean_farm.invariant(
    code="FARM_GREEN_BEAN_MASS_CONSERVATION",
    description="庄园生豆质量守恒红线：在库现货 + 已发在途 + 已签收交割 必须严格等于累计采收总量且各项非负",
)
def inv_farm_mass_conservation(ctx: ReadContext) -> None:
    for lot in ctx.query(GreenBeanLot):
        if (
            _q2(lot.unit_price_per_kg) <= _ZERO
            or _q2(lot.harvested_kg) < _ZERO
            or _q2(lot.on_hand_kg) < _ZERO
            or _q2(lot.in_transit_kg) < _ZERO
            or _q2(lot.delivered_kg) < _ZERO
        ):
            raise InvariantError(f"生豆批次 {lot.sku_code} 存在非法价格或负库存", code="FARM_INVALID_LOT")
        total = _q2(lot.on_hand_kg + lot.in_transit_kg + lot.delivered_kg)
        if total != _q2(lot.harvested_kg):
            raise InvariantError(
                f"生豆批次 {lot.sku_code} 质量不守恒：在库+在途+已交付={total:.2f} != 采收总量 {lot.harvested_kg:.2f}",
                code="FARM_MASS_CONSERVATION_BROKEN",
            )


@sc_bean_farm.invariant(
    code="FARM_SALES_ORDER_AMOUNT_CONSISTENCY",
    description="庄园销售订单金额一致性红线：订单总金额必须严格等于数量乘以单价且大于零",
)
def inv_farm_sales_order_amount(ctx: ReadContext) -> None:
    for so in ctx.query(FarmSalesOrder):
        if _q2(so.quantity_kg) <= _ZERO or _q2(so.unit_price_per_kg) <= _ZERO:
            raise InvariantError(f"销售单 {so.so_id} 数量或单价必须大于零", code="INVALID_ORDER_QTY")
        expected = _q2(so.quantity_kg * so.unit_price_per_kg)
        if _q2(so.total_amount) != expected:
            raise InvariantError(
                f"销售单 {so.so_id} 金额计算不平：{so.total_amount:.2f} != {expected:.2f}",
                code="ORDER_AMOUNT_MISMATCH",
            )


@sc_bean_farm.service
class FarmOperationsService(Service):
    """云南生豆庄园核心产销与发运服务。"""

    @op(readonly=False, roles=("FarmManagerRole", "admin"))
    def register_harvest_lot(
        self,
        tx: TxContext,
        *,
        bean_name: Annotated[str, field(description="生豆品名（如 云南保山一级水洗生豆）")],
        unit_price_per_kg: Annotated[Decimal, field(default=Decimal("40.00"), description="标准出厂单价（元/公斤）")] = Decimal("40.00"),
        harvest_kg: Annotated[Decimal, field(default=Decimal("50.00"), description="采收入库重量（公斤）")] = Decimal("50.00"),
        sku_code: Annotated[str, field(default="", description="标准生豆编码（留空自动生成，如 GREEN-YN-WASH）")] = "",
    ) -> dict[str, Any]:
        """登记生豆采收入库：新建生豆批次或追加采收现货。"""
        sku = sku_code.strip() or tx.generate_id(GreenBeanLot)
        name = bean_name.strip()
        px = _q2(unit_price_per_kg)
        qty = _q2(harvest_kg)
        if not name:
            raise InvariantError("生豆品名不能为空", code="SKU_INFO_REQUIRED")
        if px <= _ZERO or qty <= _ZERO:
            raise InvariantError("单价与采收重量必须大于零", code="INVALID_HARVEST_QTY")
        lot = tx.get(GreenBeanLot, sku)
        if lot is None:
            lot = GreenBeanLot(
                sku_code=sku,
                bean_name=name,
                unit_price_per_kg=px,
                harvested_kg=qty,
                on_hand_kg=qty,
                in_transit_kg=_ZERO,
                delivered_kg=_ZERO,
                recognized_revenue=_ZERO,
            )
            tx.add(lot)
        else:
            lot.unit_price_per_kg = px
            lot.harvested_kg = _q2(lot.harvested_kg + qty)
            lot.on_hand_kg = _q2(lot.on_hand_kg + qty)
        return {"生豆编码": lot.sku_code, "当前在库（公斤）": f"{lot.on_hand_kg:.2f}", "标准单价（元/公斤）": f"{lot.unit_price_per_kg:.2f}"}

    @op(readonly=False, roles=("FarmManagerRole", "admin"))
    def accept_purchase_order(
        self,
        tx: TxContext,
        *,
        buyer_org: Annotated[str, field(description="买方企业标识")],
        buyer_po_id: Annotated[str, field(description="买方采购订单号")],
        sku_code: Annotated[Ref[GreenBeanLot], field(description="标准生豆编码")],
        quantity_kg: Annotated[Decimal, field(description="订购数量（公斤）")],
        escrow_code: Annotated[str, field(description="买方银行担保托管凭证号")],
    ) -> dict[str, Any]:
        """受理下游标准采购单：校验在库可供量并锁定生成庄园销售订单。"""
        lot = tx.get(GreenBeanLot, sku_code)
        if lot is None:
            raise InvariantError(f"庄园目录中不存在生豆编码「{sku_code}」", code="SKU_NOT_FOUND")
        qty = _q2(quantity_kg)
        if qty <= _ZERO:
            raise InvariantError("订购数量必须大于零", code="INVALID_ORDER_QTY")
        if qty > _q2(lot.on_hand_kg):
            raise InvariantError(
                f"生豆「{lot.bean_name}」在库现货仅剩 {lot.on_hand_kg:.2f} 公斤，不足满足 {qty:.2f} 公斤订单",
                code="INSUFFICIENT_FARM_STOCK",
            )
        if not escrow_code.strip():
            raise InvariantError("缺少公共清算银行担保托管凭证号，拒收无担保订单", code="ESCROW_REQUIRED")
        total = _q2(qty * lot.unit_price_per_kg)
        so = FarmSalesOrder(
            so_id=tx.generate_id(FarmSalesOrder),
            buyer_org=buyer_org.strip(),
            buyer_po_id=buyer_po_id.strip(),
            sku_code=lot.sku_code,
            quantity_kg=qty,
            unit_price_per_kg=lot.unit_price_per_kg,
            total_amount=total,
            escrow_code=escrow_code.strip(),
            status="CONFIRMED",
        )
        tx.add(so)
        return {
            "庄园销售单号": so.so_id,
            "生豆编码": lot.sku_code,
            "数量（公斤）": f"{qty:.2f}",
            "单价（元/公斤）": f"{lot.unit_price_per_kg:.2f}",
            "订单总额（元）": f"{total:.2f}",
            "状态": "已确认待发货",
        }

    @op(readonly=False, roles=("FarmManagerRole", "admin"))
    def dispatch_sales_order(
        self,
        tx: TxContext,
        *,
        so_id: Annotated[Ref.where(FarmSalesOrder, status="CONFIRMED", price_field="total_amount"), field(description="待发货的庄园销售单")],
    ) -> dict[str, Any]:
        """出库发货并推送标准 ASN：扣减在库现货转入已发在途，经中继通知买方验收入库。"""
        so = tx.require(FarmSalesOrder, so_id)
        if so.status != "CONFIRMED":
            raise InvariantError(f"销售单 {so.so_id} 非待发货状态", code="ORDER_NOT_CONFIRMED")
        lot = tx.require(GreenBeanLot, so.sku_code)
        if _q2(lot.on_hand_kg) < _q2(so.quantity_kg):
            raise InvariantError(f"生豆 {lot.sku_code} 现货不足发货", code="INSUFFICIENT_FARM_STOCK")
        lot.on_hand_kg = _q2(lot.on_hand_kg - so.quantity_kg)
        lot.in_transit_kg = _q2(lot.in_transit_kg + so.quantity_kg)
        so.status = "SHIPPED"
        sh = FarmShipment(
            shipment_id=tx.generate_id(FarmShipment),
            so_id=so.so_id,
            sku_code=so.sku_code,
            buyer_org=so.buyer_org,
            shipped_kg=so.quantity_kg,
            accepted_kg=_ZERO,
            status="IN_TRANSIT",
        )
        tx.add(sh)
        tx.emit_service_call(
            BuyerLogisticsContract,
            "notify_shipment_dispatched",
            params={
                "idempotency_key": f"ASN-{sh.shipment_id}",
                "seller_org": "sc_bean_farm",
                "buyer_po_id": so.buyer_po_id,
                "seller_so_id": so.so_id,
                "shipment_id": sh.shipment_id,
                "sku_code": so.sku_code,
                "shipped_kg": str(so.quantity_kg),
            },
            idempotency_key=f"ASN-{sh.shipment_id}",
            dead_letter_role="FarmManagerRole",
            max_retries=1,
        )
        return {
            "发货单号": sh.shipment_id,
            "销售单号": so.so_id,
            "发运数量（公斤）": f"{so.quantity_kg:.2f}",
            "剩余在库（公斤）": f"{lot.on_hand_kg:.2f}",
        }

    @op(readonly=False, roles=("FarmManagerRole", "admin"))
    def cancel_sales_order(
        self,
        tx: TxContext,
        *,
        so_id: Annotated[Ref.where(FarmSalesOrder, status="CONFIRMED"), field(description="待发货的销售单")],
        reason: Annotated[str, field(description="取消原因")],
    ) -> dict[str, str]:
        """取消未发货的销售单。"""
        so = tx.require(FarmSalesOrder, so_id)
        if so.status != "CONFIRMED":
            raise InvariantError(f"销售单 {so.so_id} 已发货或结案，不可取消", code="ORDER_NOT_CANCELLABLE")
        if not reason.strip():
            raise InvariantError("取消原因不能为空", code="CANCEL_REASON_REQUIRED")
        so.cancel_reason = reason.strip()
        so.status = "CANCELLED"
        return {"销售单号": so.so_id, "状态": "已取消"}

    @op(readonly=False, roles=("admin",))
    def confirm_buyer_receipt(
        self,
        tx: TxContext,
        *,
        shipment_id: Annotated[Ref[FarmShipment], field(description="买方已签收的发货单")],
        accepted_kg: Annotated[Decimal, field(description="买方实收合格公斤数")],
    ) -> dict[str, Any]:
        """收到买方验收入库确认后核销在途生豆、计入已交付量与确认营收（质量守恒闭环）。"""
        sh = tx.require(FarmShipment, shipment_id)
        if sh.status != "IN_TRANSIT":
            raise InvariantError(f"发货单 {sh.shipment_id} 非物流在途状态", code="SHIPMENT_NOT_IN_TRANSIT")
        so = tx.require(FarmSalesOrder, sh.so_id)
        lot = tx.require(GreenBeanLot, sh.sku_code)
        acc = _q2(accepted_kg)
        if acc < _ZERO or acc > _q2(sh.shipped_kg):
            raise InvariantError("签收数量越界", code="INVALID_ACCEPTED_QTY")
        returned_kg = _q2(sh.shipped_kg - acc)
        lot.in_transit_kg = _q2(lot.in_transit_kg - sh.shipped_kg)
        lot.delivered_kg = _q2(lot.delivered_kg + acc)
        lot.on_hand_kg = _q2(lot.on_hand_kg + returned_kg)
        lot.recognized_revenue = _q2(lot.recognized_revenue + _q2(acc * so.unit_price_per_kg))
        sh.accepted_kg = acc
        sh.status = "DELIVERED"
        so.status = "SETTLED"
        return {
            "发货单号": sh.shipment_id,
            "销售单号": so.so_id,
            "合格签收（公斤）": f"{acc:.2f}",
            "确认营收（元）": f"{_q2(acc * so.unit_price_per_kg):.2f}",
        }

    @op(readonly=True, kpi=True, kpi_unit="公斤", kpi_entity=GreenBeanLot, roles=("FarmManagerRole", "admin"))
    def kpi_green_on_hand(self, ctx: ReadContext) -> Decimal:
        """生豆在库现货：庄园当前可供发运的生豆总重量。"""
        return sum((_q2(lot.on_hand_kg) for lot in ctx.query(GreenBeanLot)), _ZERO)

    @op(readonly=True, kpi=True, kpi_unit="公斤", kpi_entity=FarmShipment, roles=("FarmManagerRole", "admin"))
    def kpi_green_in_transit(self, ctx: ReadContext) -> Decimal:
        """发往工厂在途生豆：已出库尚未收到买方验收入库确认的生豆重量。"""
        return sum((_q2(lot.in_transit_kg) for lot in ctx.query(GreenBeanLot)), _ZERO)

    @op(readonly=True, kpi=True, kpi_unit="单", kpi_entity=FarmSalesOrder, roles=("FarmManagerRole", "admin"))
    def kpi_pending_farm_orders(self, ctx: ReadContext) -> int:
        """待发货订单：已接单等待庄园装车发运的销售订单数。"""
        return sum(1 for _ in ctx.query(FarmSalesOrder, status="CONFIRMED"))

    @op(readonly=True, kpi=True, kpi_unit="元", kpi_entity=GreenBeanLot, roles=("FarmManagerRole", "admin"))
    def kpi_farm_revenue(self, ctx: ReadContext) -> Decimal:
        """已验收确认营收：下游签收并完成银行托管放款后的累计销售营收。"""
        return sum((_q2(lot.recognized_revenue) for lot in ctx.query(GreenBeanLot)), _ZERO)


@sc_bean_farm.service
class FarmPublicCatalogService(Service):
    """上游庄园对外公开目录服务（Provides）：仅开放品名、标准价与可供档位，绝不泄露库存总量或内部成本。"""

    public: ClassVar[bool] = True

    @op(readonly=True, roles=("FarmPublicCounterRole", "FarmManagerRole", "admin"))
    def list_public_catalog(self, ctx: ReadContext) -> list[dict[str, Any]]:
        """查询庄园对外公开在售生豆目录。"""
        return [
            {
                "标准编码": lot.sku_code,
                "生豆品名": lot.bean_name,
                "标准单价（元/公斤）": f"{lot.unit_price_per_kg:.2f}",
                "供应状态": "现货可发" if _q2(lot.on_hand_kg) > _ZERO else "暂缺货",
            }
            for lot in ctx.query(GreenBeanLot)
        ]


@sc_bean_farm.role(label="庄园产销经理")
class FarmManagerRole(Role):
    """云南生豆庄园经理：负责生豆采收入库、受理下游标准采购单、出库发运及追踪交割结算。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "FarmOperationsService.register_harvest_lot",
        "FarmOperationsService.accept_purchase_order",
        "FarmOperationsService.dispatch_sales_order",
        "FarmOperationsService.cancel_sales_order",
    )
    allowed_readonly_services: ClassVar[tuple[str, ...]] = (
        "FarmOperationsService.kpi_green_on_hand",
        "FarmOperationsService.kpi_green_in_transit",
        "FarmOperationsService.kpi_pending_farm_orders",
        "FarmOperationsService.kpi_farm_revenue",
        "FarmPublicCatalogService.list_public_catalog",
    )

    @sop(trigger="生豆采收入库、标准采购接单与装车发运指引")
    def guide(self) -> str:
        """1. 登记生豆采收批次与标准单价；2. 核对下游采购单与托管凭证后接单发运；3. 严守生豆在库+在途+已交付的质量守恒红线。"""
        return "准确记账采收、发运与买方签收，确保生豆质量守恒"


@sc_bean_farm.role(public=True, label="庄园对外接单柜台")
class FarmPublicCounterRole(Role):
    """庄园对外公开目录查询岗（public=True）。"""

    allowed_actions: ClassVar[tuple[str, ...]] = ()
    allowed_readonly_services: ClassVar[tuple[str, ...]] = (
        "FarmPublicCatalogService.list_public_catalog",
    )
    staff_roles: ClassVar[tuple[str, ...]] = ("FarmManagerRole",)

    @sop(trigger="外部客户查询庄园在售生豆目录与标准报价时")
    def guide(self) -> str:
        """仅提供公开生豆品名、编码与标准单价，严禁泄露内部总库存或历史客户报价。"""
        return "公开报目录价，严格隔离内部库存机密"


__all__ = [
    "sc_bean_farm",
    "GreenBeanLot",
    "FarmSalesOrder",
    "FarmShipment",
    "FarmOperationsService",
    "FarmPublicCatalogService",
    "FarmManagerRole",
    "FarmPublicCounterRole",
]
