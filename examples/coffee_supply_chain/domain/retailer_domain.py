"""第一步 · 下游企业：巷口咖啡馆·供应链门店（Pure PIM — 标准供应链契约 + 熟豆耗用守恒）。

连接中游精品烘焙工厂与终端消费：
- ``RetailBeanStock``（kind="ledger"）：门店熟豆台账，严守质量守恒 `total_received_kg == on_hand_kg + brewed_consumed_kg`；
- ``RoastedPurchaseOrder``（kind="document"）：向中游烘焙工厂下达的标准熟豆采购补货单（`PENDING_SUPPLIER -> CONFIRMED -> IN_TRANSIT -> RECEIVED` / `REJECTED`）；
- ``RetailBrewSale``（kind="document"）：门店零售出杯记录（每杯精确消耗 `0.02 kg` 熟豆，杜绝零豆虚出杯）；
- 外部依赖两份标准契约：``SupplierTradeContract``（向中游烘焙厂买熟豆与回传签收）、``BankClearingContract``（经公共清算银行验收放款或拒单退资）。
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

from .protocol import BankClearingContract, SupplierTradeContract

_ZERO = Decimal("0.00")
# 每杯手冲精确消耗 0.02 kg（20 克）精品熟豆
BEANS_PER_CUP_KG = Decimal("0.02")


def _q2(val: Any) -> Decimal:
    return Decimal(str(val if val is not None else "0")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


sc_coffee_retailer = Ontology(
    "sc_coffee_retailer",
    description="下游 · 巷口咖啡馆（标准供应链契约版）：熟豆补货采购、在途验收放款与出杯耗豆守恒",
)
sc_coffee_retailer.use(SupplierTradeContract)
sc_coffee_retailer.use(BankClearingContract)


@sc_coffee_retailer.entity(kind="ledger")
class RetailBeanStock(Entity):
    """门店熟豆库存台账：记录累计入库熟豆、当前在库熟豆、出杯消耗熟豆与零售营收。"""

    sku_code: str = field(primary_key=True, auto_generate=True, id_prefix="CSKU-", description="标准熟豆编码（如 ROAST-YN-WASH）")
    bean_name: str = field(description="熟豆品名")
    safety_stock_kg: Decimal = field(default=Decimal("5.00"), description="安全库存预警线（公斤）")
    total_received_kg: Decimal = field(default=_ZERO, description="累计入库总量（公斤）")
    on_hand_kg: Decimal = field(default=_ZERO, description="当前在库熟豆（公斤）")
    brewed_consumed_kg: Decimal = field(default=_ZERO, description="累计出杯耗豆量（公斤）")
    cups_sold: int = field(default=0, description="累计出杯数")
    retail_revenue: Decimal = field(default=_ZERO, description="累计零售营收（元）")


@sc_coffee_retailer.entity(kind="document")
class RoastedPurchaseOrder(Entity):
    """门店向中游烘焙工厂发出的标准熟豆补货采购单。"""

    po_id: str = field(primary_key=True, auto_generate=True, id_prefix="CPO-", description="门店熟豆采购单号")
    supplier_org: str = field(default="sc_coffee_roastery", description="中游烘焙厂标识")
    supplier_so_id: str = field(default="", index=True, description="烘焙厂销售单号")
    shipment_id: str = field(default="", index=True, description="烘焙厂发运单号")
    sku_code: Ref[RetailBeanStock] = field(index=True, description="熟豆编码")
    quantity_kg: Decimal = field(description="采购熟豆重量（公斤）")
    unit_price_per_kg: Decimal = field(description="约定单价（元/公斤）")
    total_amount: Decimal = field(description="采购总额（元）")
    escrow_code: str = field(index=True, description="公共清算银行托管凭证号")
    reject_reason: str = field(default="", description="供应商拒单原因")
    status: str = field(
        default="PENDING_SUPPLIER",
        choices=("PENDING_SUPPLIER", "CONFIRMED", "IN_TRANSIT", "RECEIVED", "REJECTED"),
        choice_labels={
            "PENDING_SUPPLIER": "待烘焙厂接单",
            "CONFIRMED": "烘焙厂已接单备货",
            "IN_TRANSIT": "熟豆物流在途",
            "RECEIVED": "已验收入库结清",
            "REJECTED": "烘焙厂拒单已退资",
        },
        index=True,
        description="补货单状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "PENDING_SUPPLIER": ("CONFIRMED", "REJECTED"),
        "CONFIRMED": ("IN_TRANSIT",),
        "IN_TRANSIT": ("RECEIVED",),
        "RECEIVED": (),
        "REJECTED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "PENDING_SUPPLIER": "待烘焙厂接单",
        "CONFIRMED": "烘焙厂已接单备货",
        "IN_TRANSIT": "熟豆物流在途",
        "RECEIVED": "已验收入库结清",
        "REJECTED": "烘焙厂拒单已退资",
    }


@sc_coffee_retailer.entity(kind="document")
class RetailBrewSale(Entity):
    """门店零售手冲销售单：严格扣减对应熟豆消耗量。"""

    sale_id: str = field(primary_key=True, auto_generate=True, id_prefix="SALE-", description="门店销售单号")
    sku_code: Ref[RetailBeanStock] = field(index=True, description="耗用熟豆编码")
    customer_name: str = field(description="顾客称呼")
    cups: int = field(description="出杯数量")
    beans_used_kg: Decimal = field(description="实际耗豆量（公斤）")
    sale_amount: Decimal = field(description="实收金额（元）")
    status: str = field(
        default="SERVED",
        choices=("SERVED",),
        choice_labels={"SERVED": "已出杯收银"},
        index=True,
        description="销售状态",
    )


@sc_coffee_retailer.invariant(
    code="RETAILER_BEAN_MASS_CONSERVATION",
    description="门店熟豆质量守恒红线：在库熟豆 + 出杯耗豆量 必须严格等于累计入库总量且非负",
)
def inv_retailer_bean_mass(ctx: ReadContext) -> None:
    for st in ctx.query(RetailBeanStock):
        if _q2(st.total_received_kg) < _ZERO or _q2(st.on_hand_kg) < _ZERO or _q2(st.brewed_consumed_kg) < _ZERO:
            raise InvariantError(f"门店熟豆 {st.sku_code} 出现负库存", code="RETAILER_NEGATIVE_STOCK")
        if _q2(st.on_hand_kg + st.brewed_consumed_kg) != _q2(st.total_received_kg):
            raise InvariantError(
                f"门店熟豆 {st.sku_code} 质量不守恒：在库+耗用 != 累计入库",
                code="RETAILER_MASS_CONSERVATION_BROKEN",
            )


@sc_coffee_retailer.service
class RetailerSupplyService(Service):
    """咖啡门店熟豆补货采购、验收放款与出杯耗豆服务。"""

    @op(readonly=False, roles=("RetailBuyerRole", "admin"))
    def register_bean_sku(
        self,
        tx: TxContext,
        *,
        bean_name: Annotated[str, field(description="熟豆品名")],
        safety_stock_kg: Annotated[Decimal, field(default=Decimal("5.00"), description="安全库存线（公斤）")] = Decimal("5.00"),
        opening_kg: Annotated[Decimal, field(default=_ZERO, description="期初在库熟豆（公斤）")] = _ZERO,
        sku_code: Annotated[str, field(default="", description="标准熟豆编码（留空自动生成，如 ROAST-YN-WASH）")] = "",
    ) -> dict[str, Any]:
        """登记门店使用的熟豆品类与安全库存线。"""
        sku = sku_code.strip() or tx.generate_id(RetailBeanStock)
        name = bean_name.strip()
        qty = _q2(opening_kg)
        safe = _q2(safety_stock_kg)
        if not name or qty < _ZERO or safe < _ZERO:
            raise InvariantError("熟豆品类参数非法", code="INVALID_SKU_INFO")
        if tx.get(RetailBeanStock, sku) is not None:
            raise InvariantError(f"熟豆 {sku} 已登记", code="SKU_ALREADY_EXISTS")
        tx.add(
            RetailBeanStock(
                sku_code=sku,
                bean_name=name,
                safety_stock_kg=safe,
                total_received_kg=qty,
                on_hand_kg=qty,
                brewed_consumed_kg=_ZERO,
                cups_sold=0,
                retail_revenue=_ZERO,
            )
        )
        return {"熟豆编码": sku, "期初在库（公斤）": f"{qty:.2f}", "安全库存线（公斤）": f"{safe:.2f}"}

    @op(readonly=False, roles=("RetailBuyerRole", "admin"))
    def place_restock_order(
        self,
        tx: TxContext,
        *,
        sku_code: Annotated[Ref[RetailBeanStock], field(description="待补货熟豆编码")],
        quantity_kg: Annotated[Decimal, field(description="采购熟豆重量（公斤）")],
        unit_price_per_kg: Annotated[Decimal, field(description="约定批发单价（元/公斤）")],
        escrow_code: Annotated[str, field(description="已在公共清算银行锁定的托管凭证号")],
    ) -> dict[str, Any]:
        """向中游烘焙工厂下达标准熟豆采购单（持银行托管凭证经中继直达）。"""
        st = tx.require(RetailBeanStock, sku_code)
        qty = _q2(quantity_kg)
        px = _q2(unit_price_per_kg)
        if qty <= _ZERO or px <= _ZERO:
            raise InvariantError("采购数量与单价必须大于零", code="INVALID_PO_QTY")
        if not escrow_code.strip():
            raise InvariantError("缺少公共清算银行托管凭证号", code="ESCROW_REQUIRED")
        total = _q2(qty * px)
        po = RoastedPurchaseOrder(
            po_id=tx.generate_id(RoastedPurchaseOrder),
            supplier_org="sc_coffee_roastery",
            sku_code=st.sku_code,
            quantity_kg=qty,
            unit_price_per_kg=px,
            total_amount=total,
            escrow_code=escrow_code.strip(),
            status="PENDING_SUPPLIER",
        )
        tx.add(po)
        tx.emit_service_call(
            SupplierTradeContract,
            "submit_purchase_order",
            params={
                "idempotency_key": f"PO-{po.po_id}",
                "buyer_org": "sc_coffee_retailer",
                "buyer_po_id": po.po_id,
                "sku_code": st.sku_code,
                "quantity_kg": str(qty),
                "escrow_code": po.escrow_code,
            },
            idempotency_key=f"PO-{po.po_id}",
            dead_letter_role="RetailBuyerRole",
            max_retries=1,
        )
        return {"门店采购单号": po.po_id, "熟豆数量（公斤）": f"{qty:.2f}", "总额（元）": f"{total:.2f}", "状态": "待烘焙厂接单"}

    @op(readonly=False, roles=("RetailBuyerRole", "admin"))
    def receive_roasted_shipment(
        self,
        tx: TxContext,
        *,
        po_id: Annotated[Ref.where(RoastedPurchaseOrder, status="IN_TRANSIT"), field(description="在途待验收的熟豆采购单")],
    ) -> dict[str, Any]:
        """验收熟豆入库并通知银行向烘焙厂放款：同步回传签收确认，闭合门店补货环。"""
        po = tx.require(RoastedPurchaseOrder, po_id)
        if po.status != "IN_TRANSIT":
            raise InvariantError(f"门店采购单 {po.po_id} 非物流在途状态", code="PO_NOT_IN_TRANSIT")
        st = tx.require(RetailBeanStock, po.sku_code)
        st.total_received_kg = _q2(st.total_received_kg + po.quantity_kg)
        st.on_hand_kg = _q2(st.on_hand_kg + po.quantity_kg)
        po.status = "RECEIVED"
        tx.emit_service_call(
            SupplierTradeContract,
            "acknowledge_goods_receipt",
            params={
                "idempotency_key": f"GR-{po.po_id}",
                "buyer_org": "sc_coffee_retailer",
                "seller_so_id": po.supplier_so_id,
                "shipment_id": po.shipment_id,
                "accepted_kg": str(po.quantity_kg),
                "rejected_kg": "0.00",
            },
            idempotency_key=f"GR-{po.po_id}",
            dead_letter_role="RetailBuyerRole",
            max_retries=1,
        )
        tx.emit_service_call(
            BankClearingContract,
            "release_escrow_voucher",
            params={
                "idempotency_key": f"PAYREL-{po.po_id}",
                "escrow_code": po.escrow_code,
                "release_amount": str(po.total_amount),
                "delivery_proof": f"GR-{po.po_id}/{po.shipment_id}",
            },
            idempotency_key=f"PAYREL-{po.po_id}",
            dead_letter_role="RetailBuyerRole",
            max_retries=1,
        )
        return {"采购单号": po.po_id, "验收入库（公斤）": f"{po.quantity_kg:.2f}", "门店熟豆现货（公斤）": f"{st.on_hand_kg:.2f}"}

    @op(readonly=False, roles=("RetailBuyerRole", "admin"))
    def brew_and_sell_cups(
        self,
        tx: TxContext,
        *,
        sku_code: Annotated[Ref[RetailBeanStock], field(description="使用熟豆编码")],
        customer_name: Annotated[str, field(default="门店顾客", description="顾客称呼")] = "门店顾客",
        cups: Annotated[int, field(default=1, description="出杯数量（每杯耗豆 0.02 公斤）")] = 1,
        price_per_cup: Annotated[Decimal, field(default=Decimal("38.00"), description="单杯售价（元）")] = Decimal("38.00"),
    ) -> dict[str, Any]:
        """门店出杯销售：按每杯 0.02 公斤扣减在库熟豆，库存不足时拒绝虚出杯。"""
        st = tx.require(RetailBeanStock, sku_code)
        if cups <= 0 or _q2(price_per_cup) <= _ZERO:
            raise InvariantError("出杯数与单价必须大于零", code="INVALID_SALE_PARAMS")
        beans_needed = _q2(Decimal(cups) * BEANS_PER_CUP_KG)
        if _q2(st.on_hand_kg) < beans_needed:
            raise InvariantError(
                f"门店熟豆「{st.bean_name}」现货仅 {st.on_hand_kg:.2f} 公斤，不足制作 {cups} 杯（需 {beans_needed:.2f} 公斤）",
                code="INSUFFICIENT_RETAIL_BEANS",
            )
        amt = _q2(Decimal(cups) * _q2(price_per_cup))
        st.on_hand_kg = _q2(st.on_hand_kg - beans_needed)
        st.brewed_consumed_kg = _q2(st.brewed_consumed_kg + beans_needed)
        st.cups_sold += cups
        st.retail_revenue = _q2(st.retail_revenue + amt)
        sale = RetailBrewSale(
            sale_id=tx.generate_id(RetailBrewSale),
            sku_code=st.sku_code,
            customer_name=customer_name.strip() or "门店顾客",
            cups=cups,
            beans_used_kg=beans_needed,
            sale_amount=amt,
            status="SERVED",
        )
        tx.add(sale)
        return {
            "销售单号": sale.sale_id,
            "出杯数": cups,
            "耗豆量（公斤）": f"{beans_needed:.2f}",
            "剩余熟豆（公斤）": f"{st.on_hand_kg:.2f}",
        }

    # --- 跨世界回执内部动作 ---

    @op(readonly=False, roles=("admin",))
    def mark_po_confirmed(
        self,
        tx: TxContext,
        *,
        po_id: Annotated[Ref[RoastedPurchaseOrder], field(description="门店采购单号")],
        supplier_so_id: Annotated[str, field(description="烘焙厂销售单号")],
    ) -> dict[str, str]:
        """收到烘焙厂接单回执后更新补货单为备货中。"""
        po = tx.require(RoastedPurchaseOrder, po_id)
        if po.status != "PENDING_SUPPLIER":
            raise InvariantError(f"采购单 {po.po_id} 非待接单状态", code="PO_NOT_PENDING")
        po.supplier_so_id = supplier_so_id.strip()
        po.status = "CONFIRMED"
        return {"采购单号": po.po_id, "烘焙厂销售单号": po.supplier_so_id, "状态": "烘焙厂已接单备货"}

    @op(readonly=False, roles=("admin",))
    def mark_po_rejected(
        self,
        tx: TxContext,
        *,
        po_id: Annotated[Ref[RoastedPurchaseOrder], field(description="被拒门店采购单号")],
        reason: Annotated[str, field(description="拒单原因")],
    ) -> dict[str, str]:
        """收到烘焙厂明确拒单后关闭补货单并通知银行全额解冻退资。"""
        po = tx.require(RoastedPurchaseOrder, po_id)
        if po.status != "PENDING_SUPPLIER":
            raise InvariantError(f"采购单 {po.po_id} 非待接单状态", code="PO_NOT_PENDING")
        clean_reason = reason.strip() or "烘焙厂明确拒单"
        po.reject_reason = clean_reason
        po.status = "REJECTED"
        tx.emit_service_call(
            BankClearingContract,
            "refund_escrow_voucher",
            params={
                "idempotency_key": f"ESC-REF-{po.po_id}",
                "escrow_code": po.escrow_code,
                "reason": clean_reason,
            },
            idempotency_key=f"ESC-REF-{po.po_id}",
            dead_letter_role="RetailBuyerRole",
            max_retries=1,
        )
        return {"采购单号": po.po_id, "状态": "烘焙厂拒单已退资"}

    @op(readonly=False, roles=("admin",))
    def mark_po_in_transit(
        self,
        tx: TxContext,
        *,
        po_id: Annotated[Ref[RoastedPurchaseOrder], field(description="门店采购单号")],
        shipment_id: Annotated[str, field(description="烘焙厂发运单号")],
    ) -> dict[str, str]:
        """收到烘焙厂标准 ASN 发货通知后更新补货单为在途待验收。"""
        po = tx.require(RoastedPurchaseOrder, po_id)
        if po.status != "CONFIRMED":
            raise InvariantError(f"采购单 {po.po_id} 非已接单备货状态", code="PO_NOT_CONFIRMED")
        po.shipment_id = shipment_id.strip()
        po.status = "IN_TRANSIT"
        return {"采购单号": po.po_id, "发运单号": po.shipment_id, "状态": "熟豆物流在途"}

    # --- 只读派生 KPI ---

    @op(readonly=True, kpi=True, kpi_unit="公斤", kpi_entity=RetailBeanStock, roles=("RetailBuyerRole", "admin"))
    def kpi_retail_beans_on_hand(self, ctx: ReadContext) -> Decimal:
        """门店熟豆现货：当前在库可供出杯的精品熟豆重量。"""
        return sum((_q2(s.on_hand_kg) for s in ctx.query(RetailBeanStock)), _ZERO)

    @op(readonly=True, kpi=True, kpi_unit="单", kpi_entity=RoastedPurchaseOrder, roles=("RetailBuyerRole", "admin"))
    def kpi_open_restock_orders(self, ctx: ReadContext) -> int:
        """在途补货单：尚未完成验收入库的熟豆采购单数。"""
        return sum(
            1 for p in ctx.query(RoastedPurchaseOrder) if p.status in ("PENDING_SUPPLIER", "CONFIRMED", "IN_TRANSIT")
        )

    @op(readonly=True, kpi=True, kpi_unit="杯", kpi_entity=RetailBrewSale, roles=("RetailBuyerRole", "admin"))
    def kpi_cups_sold(self, ctx: ReadContext) -> int:
        """累计出杯数：门店已完成的精品手冲出杯总数。"""
        return sum(s.cups_sold for s in ctx.query(RetailBeanStock))

    @op(readonly=True, kpi=True, kpi_unit="元", kpi_entity=RetailBrewSale, roles=("RetailBuyerRole", "admin"))
    def kpi_retail_revenue(self, ctx: ReadContext) -> Decimal:
        """门店累计营收：出杯销售实现的零售营业收入总额。"""
        return sum((_q2(s.retail_revenue) for s in ctx.query(RetailBeanStock)), _ZERO)


@sc_coffee_retailer.role(label="门店采购与店长")
class RetailBuyerRole(Role):
    """咖啡门店采购与店长岗位：监控熟豆安全库存、持银行托管码向烘焙厂补货、验收入库放款与门店出杯。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "RetailerSupplyService.register_bean_sku",
        "RetailerSupplyService.place_restock_order",
        "RetailerSupplyService.receive_roasted_shipment",
        "RetailerSupplyService.brew_and_sell_cups",
    )
    allowed_readonly_services: ClassVar[tuple[str, ...]] = (
        "RetailerSupplyService.kpi_retail_beans_on_hand",
        "RetailerSupplyService.kpi_open_restock_orders",
        "RetailerSupplyService.kpi_cups_sold",
        "RetailerSupplyService.kpi_retail_revenue",
        "SupplierTradeContract.query_public_catalog",
    )

    @sop(trigger="门店熟豆安全库存监控、向烘焙厂补货采购与出杯耗豆指引")
    def guide(self) -> str:
        """1. 关注熟豆现货与安全库存线；2. 缺豆时先向银行申请托管凭证再下标准补货单；3. 熟豆到货验收后自动触发银行放款，再出杯售卖。"""
        return "先验货放款，再按 0.02 公斤/杯精准出杯"


__all__ = [
    "sc_coffee_retailer",
    "BEANS_PER_CUP_KG",
    "RetailBeanStock",
    "RoastedPurchaseOrder",
    "RetailBrewSale",
    "RetailerSupplyService",
    "RetailBuyerRole",
]
