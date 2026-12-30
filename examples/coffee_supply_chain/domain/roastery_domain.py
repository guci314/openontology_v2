"""第一步 · 中游企业：精品烘焙工厂（Pure PIM — 标准供应链交换契约 + BOM 烘焙质量守恒）。

承上启下连接上游云南生豆庄园与下游精品咖啡门店：
- ``RoasteryStock``（kind="ledger"）：双仓物料台账（生豆原料仓 `RAW_GREEN` + 精品熟豆成品仓 `ROASTED`），严守物理质量守恒；
- ``GreenPurchaseOrder``（kind="document"）：向上游生豆庄园发出的标准采购单（`PENDING_SUPPLIER -> CONFIRMED -> IN_TRANSIT -> RECEIVED` / `REJECTED`）；
- ``RoastBatchOrder``（kind="document"）：BOM 烘焙加工工单，严格执行 **`1.25 kg` 生豆 $\to$ `1.00 kg` 精品熟豆 + `0.25 kg` 烘焙失水损耗**（20% 烘损显式记账，零凭空变货）；
- ``RoasterySalesOrder``（kind="document"）：承接下游咖啡门店采购单的熟豆销售单（`CONFIRMED -> SHIPPED -> SETTLED` / `CANCELLED`）；
- 对外依赖三份标准契约：``SupplierTradeContract``（向上游买生豆）、``BuyerLogisticsContract``（向下游推发货通知）、``BankClearingContract``（经公共清算银行锁资/放款/退款）。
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

from .protocol import BankClearingContract, BuyerLogisticsContract, SupplierTradeContract

_ZERO = Decimal("0.00")
# BOM 刚性工艺系数：1.25 公斤生豆烘焙产出 1.00 公斤精品熟豆（20% 烘损显式记账）
ROAST_INPUT_RATIO = Decimal("1.25")


def _q2(val: Any) -> Decimal:
    return Decimal(str(val if val is not None else "0")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


sc_coffee_roastery = Ontology(
    "sc_coffee_roastery",
    description="中游 · 精品烘焙工厂（标准供应链契约版）：原料采购、1.25:1 BOM 烘焙质量守恒、熟豆销售发运与银行托管清算",
)
sc_coffee_roastery.use(SupplierTradeContract)
sc_coffee_roastery.use(BuyerLogisticsContract)
sc_coffee_roastery.use(BankClearingContract)


@sc_coffee_roastery.entity(kind="ledger")
class RoasteryStock(Entity):
    """烘焙工厂物料库存台账：按物料编码追踪累计入库/产出、在库现货、已消耗/损耗、发运在途与已交付量。"""

    sku_code: str = field(primary_key=True, auto_generate=True, id_prefix="RSKU-", description="标准物料编码（生豆 GREEN-* 或 熟豆 ROAST-*）")
    item_name: str = field(description="物料名称")
    item_kind: str = field(
        default="ROASTED",
        choices=("RAW_GREEN", "ROASTED"),
        choice_labels={"RAW_GREEN": "生豆原料", "ROASTED": "精品熟豆成品"},
        index=True,
        description="物料类别",
    )
    unit_price_per_kg: Decimal = field(description="参考/对外标准单价（元/公斤）")
    total_in_kg: Decimal = field(default=_ZERO, description="累计入库或完工总量（公斤）")
    on_hand_kg: Decimal = field(default=_ZERO, description="当前在库现货（公斤）")
    consumed_kg: Decimal = field(default=_ZERO, description="累计烘焙投料消耗量（公斤）")
    in_transit_out_kg: Decimal = field(default=_ZERO, description="已发往下游在途量（公斤）")
    delivered_out_kg: Decimal = field(default=_ZERO, description="下游已签收交付量（公斤）")
    recognized_revenue: Decimal = field(default=_ZERO, description="已确认熟豆营收（元）")


@sc_coffee_roastery.entity(kind="document")
class GreenPurchaseOrder(Entity):
    """向庄园采购生豆的标准采购订单（绑定公共清算银行担保托管凭证）。"""

    po_id: str = field(primary_key=True, auto_generate=True, id_prefix="RPO-", description="工厂生豆采购单号")
    supplier_org: str = field(default="sc_bean_farm", description="上游供应商标识")
    supplier_so_id: str = field(default="", index=True, description="上游庄园销售单号")
    shipment_id: str = field(default="", index=True, description="上游发货单号")
    sku_code: Ref[RoasteryStock] = field(index=True, description="采购生豆编码")
    quantity_kg: Decimal = field(description="采购数量（公斤）")
    unit_price_per_kg: Decimal = field(description="约定采购单价（元/公斤）")
    total_amount: Decimal = field(description="采购总额（元）")
    escrow_code: str = field(default="", index=True, description="公共清算银行托管凭证号")
    reject_reason: str = field(default="", description="上游拒单原因")
    status: str = field(
        default="PENDING_SUPPLIER",
        choices=("PENDING_SUPPLIER", "CONFIRMED", "IN_TRANSIT", "RECEIVED", "REJECTED"),
        choice_labels={
            "PENDING_SUPPLIER": "待庄园接单",
            "CONFIRMED": "庄园已接单待发",
            "IN_TRANSIT": "生豆物流在途",
            "RECEIVED": "已验收入库结清",
            "REJECTED": "庄园拒单已退资",
        },
        index=True,
        description="采购单状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "PENDING_SUPPLIER": ("CONFIRMED", "REJECTED"),
        "CONFIRMED": ("IN_TRANSIT",),
        "IN_TRANSIT": ("RECEIVED",),
        "RECEIVED": (),
        "REJECTED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "PENDING_SUPPLIER": "待庄园接单",
        "CONFIRMED": "庄园已接单待发",
        "IN_TRANSIT": "生豆物流在途",
        "RECEIVED": "已验收入库结清",
        "REJECTED": "庄园拒单已退资",
    }


@sc_coffee_roastery.entity(kind="document")
class RoastBatchOrder(Entity):
    """BOM 烘焙生产工单：严格执行 1.25 kg 生豆 -> 1.00 kg 熟豆 + 0.25 kg 失水损耗的质量守恒。"""

    batch_id: str = field(primary_key=True, auto_generate=True, id_prefix="RST-", description="烘焙工单号")
    raw_sku_code: Ref[RoasteryStock] = field(index=True, description="投入生豆编码")
    finished_sku_code: Ref[RoasteryStock] = field(index=True, description="产出熟豆编码")
    input_green_kg: Decimal = field(description="投入生豆重量（公斤）")
    output_roasted_kg: Decimal = field(description="产出熟豆重量（公斤）")
    roast_loss_kg: Decimal = field(description="烘焙失水损耗（公斤，20%）")
    status: str = field(
        default="COMPLETED",
        choices=("COMPLETED",),
        choice_labels={"COMPLETED": "已烘焙完工入库"},
        index=True,
        description="工单状态",
    )


@sc_coffee_roastery.entity(kind="document")
class RoasterySalesOrder(Entity):
    """承接下游咖啡门店标准采购单生成的熟豆销售订单。"""

    so_id: str = field(primary_key=True, auto_generate=True, id_prefix="RSO-", description="烘焙厂熟豆销售单号")
    buyer_org: str = field(index=True, description="买方门店标识")
    buyer_po_id: str = field(index=True, description="买方门店采购单号")
    sku_code: Ref[RoasteryStock] = field(index=True, description="熟豆成品编码")
    quantity_kg: Decimal = field(description="订购熟豆重量（公斤）")
    unit_price_per_kg: Decimal = field(description="成交单价（元/公斤）")
    total_amount: Decimal = field(description="销售总额（元）")
    escrow_code: str = field(index=True, description="买方银行托管凭证号")
    shipment_id: str = field(default="", index=True, description="发运单号")
    cancel_reason: str = field(default="", description="取消原因")
    status: str = field(
        default="CONFIRMED",
        choices=("CONFIRMED", "SHIPPED", "SETTLED", "CANCELLED"),
        choice_labels={
            "CONFIRMED": "已接单待备货发运",
            "SHIPPED": "已发运在途",
            "SETTLED": "门店已签收结算",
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
        "CONFIRMED": "已接单待备货发运",
        "SHIPPED": "已发运在途",
        "SETTLED": "门店已签收结算",
        "CANCELLED": "已取消",
    }


@sc_coffee_roastery.invariant(
    code="ROASTERY_STOCK_MASS_CONSERVATION",
    description="烘焙厂物料质量守恒红线：在库 + 投料消耗 + 发运在途 + 已交付 必须严格等于累计入库/完工总量且各项非负",
)
def inv_roastery_stock_mass(ctx: ReadContext) -> None:
    for st in ctx.query(RoasteryStock):
        if (
            _q2(st.unit_price_per_kg) <= _ZERO
            or _q2(st.total_in_kg) < _ZERO
            or _q2(st.on_hand_kg) < _ZERO
            or _q2(st.consumed_kg) < _ZERO
            or _q2(st.in_transit_out_kg) < _ZERO
            or _q2(st.delivered_out_kg) < _ZERO
        ):
            raise InvariantError(f"物料 {st.sku_code} 存在非法价格或负库存", code="ROASTERY_INVALID_STOCK")
        accounted = _q2(st.on_hand_kg + st.consumed_kg + st.in_transit_out_kg + st.delivered_out_kg)
        if accounted != _q2(st.total_in_kg):
            raise InvariantError(
                f"物料 {st.sku_code} 质量不守恒：{accounted:.2f} != 累计入库 {st.total_in_kg:.2f}",
                code="ROASTERY_MASS_CONSERVATION_BROKEN",
            )


@sc_coffee_roastery.invariant(
    code="ROAST_BATCH_BOM_CONSERVATION",
    description="BOM 烘焙守恒红线：每笔烘焙工单必须严格满足 投入生豆 == 产出熟豆 + 烘焙失水损耗，且投入比严格等于 1.25",
)
def inv_roast_batch_bom(ctx: ReadContext) -> None:
    for b in ctx.query(RoastBatchOrder):
        if _q2(b.output_roasted_kg) <= _ZERO or _q2(b.input_green_kg) <= _ZERO or _q2(b.roast_loss_kg) < _ZERO:
            raise InvariantError(f"烘焙工单 {b.batch_id} 数量非法", code="INVALID_ROAST_QTY")
        expected_in = _q2(b.output_roasted_kg * ROAST_INPUT_RATIO)
        if _q2(b.input_green_kg) != expected_in:
            raise InvariantError(
                f"烘焙工单 {b.batch_id} 违反 1.25:1 BOM 工艺比：投入 {b.input_green_kg:.2f} != 期望 {expected_in:.2f}",
                code="BOM_RATIO_VIOLATION",
            )
        if _q2(b.output_roasted_kg + b.roast_loss_kg) != _q2(b.input_green_kg):
            raise InvariantError(
                f"烘焙工单 {b.batch_id} 物理质量不平衡：产出+损耗 != 投入生豆",
                code="BOM_MASS_BALANCE_BROKEN",
            )


@sc_coffee_roastery.service
class RoasteryOpsService(Service):
    """精品烘焙工厂核心采购、BOM 生产与熟豆销售发运服务。"""

    @op(readonly=False, roles=("RoasteryPlannerRole", "admin"))
    def setup_sku_stock(
        self,
        tx: TxContext,
        *,
        item_name: Annotated[str, field(description="物料名称")],
        item_kind: Annotated[
            str,
            field(
                default="ROASTED",
                choices=("RAW_GREEN", "ROASTED"),
                choice_labels={"RAW_GREEN": "生豆原料", "ROASTED": "精品熟豆成品"},
                description="物料类别",
            ),
        ] = "ROASTED",
        unit_price_per_kg: Annotated[Decimal, field(default=Decimal("88.00"), description="采购参考价或熟豆对外售价（元/公斤）")] = Decimal("88.00"),
        opening_kg: Annotated[Decimal, field(default=_ZERO, description="期初在库数量（公斤）")] = _ZERO,
        sku_code: Annotated[str, field(default="", description="标准物料编码（留空自动生成，如 GREEN-YN-WASH 或 ROAST-YN-WASH）")] = "",
    ) -> dict[str, Any]:
        """初始化工厂物料主数据与期初库存。"""
        sku = sku_code.strip() or tx.generate_id(RoasteryStock)
        name = item_name.strip()
        px = _q2(unit_price_per_kg)
        qty = _q2(opening_kg)
        if not name or px <= _ZERO or qty < _ZERO:
            raise InvariantError("物料参数非法", code="ROASTERY_INVALID_SKU")
        if tx.get(RoasteryStock, sku) is not None:
            raise InvariantError(f"物料 {sku} 已存在", code="SKU_ALREADY_EXISTS")
        tx.add(
            RoasteryStock(
                sku_code=sku,
                item_name=name,
                item_kind=item_kind,
                unit_price_per_kg=px,
                total_in_kg=qty,
                on_hand_kg=qty,
                consumed_kg=_ZERO,
                in_transit_out_kg=_ZERO,
                delivered_out_kg=_ZERO,
                recognized_revenue=_ZERO,
            )
        )
        return {"物料编码": sku, "物料名称": name, "期初在库（公斤）": f"{qty:.2f}"}

    @op(readonly=False, roles=("RoasteryPlannerRole", "admin"))
    def order_green_beans_from_farm(
        self,
        tx: TxContext,
        *,
        sku_code: Annotated[Ref.where(RoasteryStock, item_kind="RAW_GREEN"), field(description="待采购生豆编码")],
        quantity_kg: Annotated[Decimal, field(description="采购生豆数量（公斤）")],
        unit_price_per_kg: Annotated[Decimal, field(description="生豆采购单价（元/公斤）")],
        escrow_code: Annotated[str, field(description="已在公共清算银行锁定的托管凭证号")],
    ) -> dict[str, Any]:
        """向上游庄园下达标准生豆采购单：持银行托管凭证经共享中继同步提交给云南生豆庄园。"""
        st = tx.require(RoasteryStock, sku_code)
        if st.item_kind != "RAW_GREEN":
            raise InvariantError("生豆采购单必须选择生豆原料编码", code="RAW_GREEN_REQUIRED")
        qty = _q2(quantity_kg)
        px = _q2(unit_price_per_kg)
        if qty <= _ZERO or px <= _ZERO:
            raise InvariantError("采购数量与单价必须大于零", code="INVALID_PO_QTY")
        if not escrow_code.strip():
            raise InvariantError("必须附带公共清算银行托管凭证号", code="ESCROW_REQUIRED")
        total = _q2(qty * px)
        po = GreenPurchaseOrder(
            po_id=tx.generate_id(GreenPurchaseOrder),
            supplier_org="sc_bean_farm",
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
                "buyer_org": "sc_coffee_roastery",
                "buyer_po_id": po.po_id,
                "sku_code": st.sku_code,
                "quantity_kg": str(qty),
                "escrow_code": po.escrow_code,
            },
            idempotency_key=f"PO-{po.po_id}",
            dead_letter_role="RoasteryPlannerRole",
            max_retries=1,
        )
        return {"生豆采购单号": po.po_id, "采购总量（公斤）": f"{qty:.2f}", "总额（元）": f"{total:.2f}", "状态": "待庄园接单"}

    @op(readonly=False, roles=("RoasteryPlannerRole", "admin"))
    def receive_green_bean_shipment(
        self,
        tx: TxContext,
        *,
        po_id: Annotated[Ref.where(GreenPurchaseOrder, status="IN_TRANSIT"), field(description="在途待验收的生豆采购单")],
    ) -> dict[str, Any]:
        """验收生豆入库并触发银行放款：增加原料在库现货，回传标准签收确认并通知清算银行向庄园放款。"""
        po = tx.require(GreenPurchaseOrder, po_id)
        if po.status != "IN_TRANSIT":
            raise InvariantError(f"生豆采购单 {po.po_id} 非物流在途状态", code="PO_NOT_IN_TRANSIT")
        st = tx.require(RoasteryStock, po.sku_code)
        st.total_in_kg = _q2(st.total_in_kg + po.quantity_kg)
        st.on_hand_kg = _q2(st.on_hand_kg + po.quantity_kg)
        po.status = "RECEIVED"
        tx.emit_service_call(
            SupplierTradeContract,
            "acknowledge_goods_receipt",
            params={
                "idempotency_key": f"GR-{po.po_id}",
                "buyer_org": "sc_coffee_roastery",
                "seller_so_id": po.supplier_so_id,
                "shipment_id": po.shipment_id,
                "accepted_kg": str(po.quantity_kg),
                "rejected_kg": "0.00",
            },
            idempotency_key=f"GR-{po.po_id}",
            dead_letter_role="RoasteryPlannerRole",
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
            dead_letter_role="RoasteryPlannerRole",
            max_retries=1,
        )
        return {
            "采购单号": po.po_id,
            "验收入库（公斤）": f"{po.quantity_kg:.2f}",
            "当前生豆在库（公斤）": f"{st.on_hand_kg:.2f}",
            "状态": "已验收入库结清",
        }

    @op(readonly=False, roles=("RoasteryPlannerRole", "admin"))
    def execute_roast_batch(
        self,
        tx: TxContext,
        *,
        raw_sku_code: Annotated[Ref.where(RoasteryStock, item_kind="RAW_GREEN"), field(description="投入生豆原料编码")],
        finished_sku_code: Annotated[Ref.where(RoasteryStock, item_kind="ROASTED"), field(description="产出熟豆成品编码")],
        target_roasted_kg: Annotated[Decimal, field(description="目标产出熟豆重量（公斤，自动按 1.25 倍领用生豆）")],
    ) -> dict[str, Any]:
        """执行 BOM 烘焙生产工单：原子领用 1.25 倍生豆、记入 20% 烘损并产出 1.00 倍精品熟豆入库。"""
        raw = tx.require(RoasteryStock, raw_sku_code)
        fin = tx.require(RoasteryStock, finished_sku_code)
        if raw.item_kind != "RAW_GREEN" or fin.item_kind != "ROASTED":
            raise InvariantError("BOM 烘焙必须由生豆原料产出精品熟豆成品", code="INVALID_BOM_SKUS")
        out_kg = _q2(target_roasted_kg)
        if out_kg <= _ZERO:
            raise InvariantError("目标产出熟豆量必须大于零", code="INVALID_ROAST_QTY")
        in_kg = _q2(out_kg * ROAST_INPUT_RATIO)
        loss_kg = _q2(in_kg - out_kg)
        if _q2(raw.on_hand_kg) < in_kg:
            raise InvariantError(
                f"生豆原料「{raw.item_name}」在库仅 {raw.on_hand_kg:.2f} 公斤，不足投入 {in_kg:.2f} 公斤（需先向上游庄园采购）",
                code="INSUFFICIENT_GREEN_BEANS",
            )
        raw.on_hand_kg = _q2(raw.on_hand_kg - in_kg)
        raw.consumed_kg = _q2(raw.consumed_kg + in_kg)
        fin.total_in_kg = _q2(fin.total_in_kg + out_kg)
        fin.on_hand_kg = _q2(fin.on_hand_kg + out_kg)
        batch = RoastBatchOrder(
            batch_id=tx.generate_id(RoastBatchOrder),
            raw_sku_code=raw.sku_code,
            finished_sku_code=fin.sku_code,
            input_green_kg=in_kg,
            output_roasted_kg=out_kg,
            roast_loss_kg=loss_kg,
            status="COMPLETED",
        )
        tx.add(batch)
        return {
            "烘焙工单号": batch.batch_id,
            "投入生豆（公斤）": f"{in_kg:.2f}",
            "产出熟豆（公斤）": f"{out_kg:.2f}",
            "失水损耗（公斤）": f"{loss_kg:.2f}",
            "熟豆当前在库（公斤）": f"{fin.on_hand_kg:.2f}",
        }

    @op(readonly=False, roles=("RoasteryPlannerRole", "admin"))
    def accept_retailer_order(
        self,
        tx: TxContext,
        *,
        buyer_org: Annotated[str, field(description="下游买方门店标识")],
        buyer_po_id: Annotated[str, field(description="下游买方采购单号")],
        sku_code: Annotated[Ref.where(RoasteryStock, item_kind="ROASTED"), field(description="熟豆成品编码")],
        quantity_kg: Annotated[Decimal, field(description="订购熟豆重量（公斤）")],
        escrow_code: Annotated[str, field(description="买方银行托管凭证号")],
    ) -> dict[str, Any]:
        """受理下游门店熟豆采购单：支持按单生产（现货不足时先确认接单再触发向上游买生豆并烘焙）。"""
        fin = tx.get(RoasteryStock, sku_code)
        if fin is None or fin.item_kind != "ROASTED":
            raise InvariantError(f"工厂目录中不存在熟豆编码「{sku_code}」", code="SKU_NOT_FOUND")
        qty = _q2(quantity_kg)
        if qty <= _ZERO:
            raise InvariantError("订购数量必须大于零", code="INVALID_ORDER_QTY")
        if not escrow_code.strip():
            raise InvariantError("缺少公共清算银行担保托管凭证号", code="ESCROW_REQUIRED")
        total = _q2(qty * fin.unit_price_per_kg)
        so = RoasterySalesOrder(
            so_id=tx.generate_id(RoasterySalesOrder),
            buyer_org=buyer_org.strip(),
            buyer_po_id=buyer_po_id.strip(),
            sku_code=fin.sku_code,
            quantity_kg=qty,
            unit_price_per_kg=fin.unit_price_per_kg,
            total_amount=total,
            escrow_code=escrow_code.strip(),
            status="CONFIRMED",
        )
        tx.add(so)
        shortage_kg = max(_ZERO, _q2(qty - fin.on_hand_kg))
        return {
            "烘焙厂销售单号": so.so_id,
            "熟豆编码": fin.sku_code,
            "订购量（公斤）": f"{qty:.2f}",
            "订单总额（元）": f"{total:.2f}",
            "待补烘缺口（公斤）": f"{shortage_kg:.2f}",
        }

    @op(readonly=False, roles=("RoasteryPlannerRole", "admin"))
    def ship_roasted_to_retailer(
        self,
        tx: TxContext,
        *,
        so_id: Annotated[Ref.where(RoasterySalesOrder, status="CONFIRMED", price_field="total_amount"), field(description="待发运的熟豆销售单")],
    ) -> dict[str, Any]:
        """向门店发运熟豆并推送标准 ASN：现货必须满足整单数量，严禁无货虚发。"""
        so = tx.require(RoasterySalesOrder, so_id)
        if so.status != "CONFIRMED":
            raise InvariantError(f"熟豆销售单 {so.so_id} 非待发运状态", code="ORDER_NOT_CONFIRMED")
        fin = tx.require(RoasteryStock, so.sku_code)
        if _q2(fin.on_hand_kg) < _q2(so.quantity_kg):
            raise InvariantError(
                f"熟豆「{fin.item_name}」在库仅 {fin.on_hand_kg:.2f} 公斤，不足发运 {so.quantity_kg:.2f} 公斤，请先完成生豆采购与烘焙",
                code="INSUFFICIENT_ROASTED_STOCK",
            )
        fin.on_hand_kg = _q2(fin.on_hand_kg - so.quantity_kg)
        fin.in_transit_out_kg = _q2(fin.in_transit_out_kg + so.quantity_kg)
        sh_id = f"RSH-{so.so_id}"
        so.shipment_id = sh_id
        so.status = "SHIPPED"
        tx.emit_service_call(
            BuyerLogisticsContract,
            "notify_shipment_dispatched",
            params={
                "idempotency_key": f"ASN-{sh_id}",
                "seller_org": "sc_coffee_roastery",
                "buyer_po_id": so.buyer_po_id,
                "seller_so_id": so.so_id,
                "shipment_id": sh_id,
                "sku_code": so.sku_code,
                "shipped_kg": str(so.quantity_kg),
            },
            idempotency_key=f"ASN-{sh_id}",
            dead_letter_role="RoasteryPlannerRole",
            max_retries=1,
        )
        return {"发运单号": sh_id, "销售单号": so.so_id, "发运熟豆（公斤）": f"{so.quantity_kg:.2f}"}

    @op(readonly=False, roles=("RoasteryPlannerRole", "admin"))
    def cancel_retailer_order(
        self,
        tx: TxContext,
        *,
        so_id: Annotated[Ref.where(RoasterySalesOrder, status="CONFIRMED"), field(description="待发运的熟豆销售单")],
        reason: Annotated[str, field(description="取消原因")],
    ) -> dict[str, str]:
        """取消未发运的熟豆销售单。"""
        so = tx.require(RoasterySalesOrder, so_id)
        if so.status != "CONFIRMED":
            raise InvariantError(f"熟豆销售单 {so.so_id} 已发运或结清，不可取消", code="ORDER_NOT_CANCELLABLE")
        if not reason.strip():
            raise InvariantError("取消原因不能为空", code="CANCEL_REASON_REQUIRED")
        so.cancel_reason = reason.strip()
        so.status = "CANCELLED"
        return {"销售单号": so.so_id, "状态": "已取消"}

    # --- 跨世界回执内部动作（admin / 运行态适配层调用） ---

    @op(readonly=False, roles=("admin",))
    def mark_green_po_confirmed(
        self,
        tx: TxContext,
        *,
        po_id: Annotated[Ref[GreenPurchaseOrder], field(description="生豆采购单号")],
        supplier_so_id: Annotated[str, field(description="上游庄园销售单号")],
    ) -> dict[str, str]:
        """收到庄园接单回执后更新生豆采购单状态为已接单待发。"""
        po = tx.require(GreenPurchaseOrder, po_id)
        if po.status != "PENDING_SUPPLIER":
            raise InvariantError(f"生豆采购单 {po.po_id} 非待接单状态", code="PO_NOT_PENDING")
        po.supplier_so_id = supplier_so_id.strip()
        po.status = "CONFIRMED"
        return {"采购单号": po.po_id, "庄园销售单号": po.supplier_so_id, "状态": "庄园已接单待发"}

    @op(readonly=False, roles=("admin",))
    def mark_green_po_rejected(
        self,
        tx: TxContext,
        *,
        po_id: Annotated[Ref[GreenPurchaseOrder], field(description="被拒生豆采购单号")],
        reason: Annotated[str, field(description="庄园拒单原因")],
    ) -> dict[str, str]:
        """收到庄园明确拒单后标记拒单并通知银行全额解冻退回托管资金。"""
        po = tx.require(GreenPurchaseOrder, po_id)
        if po.status != "PENDING_SUPPLIER":
            raise InvariantError(f"生豆采购单 {po.po_id} 非待接单状态", code="PO_NOT_PENDING")
        clean_reason = reason.strip() or "上游庄园明确拒单"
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
            dead_letter_role="RoasteryPlannerRole",
            max_retries=1,
        )
        return {"采购单号": po.po_id, "状态": "庄园拒单已退资"}

    @op(readonly=False, roles=("admin",))
    def mark_green_po_in_transit(
        self,
        tx: TxContext,
        *,
        po_id: Annotated[Ref[GreenPurchaseOrder], field(description="生豆采购单号")],
        shipment_id: Annotated[str, field(description="上游庄园发货单号")],
    ) -> dict[str, str]:
        """收到庄园标准 ASN 发货通知后标记采购单在途待验收。"""
        po = tx.require(GreenPurchaseOrder, po_id)
        if po.status != "CONFIRMED":
            raise InvariantError(f"生豆采购单 {po.po_id} 非已接单待发状态", code="PO_NOT_CONFIRMED")
        po.shipment_id = shipment_id.strip()
        po.status = "IN_TRANSIT"
        return {"采购单号": po.po_id, "发货单号": po.shipment_id, "状态": "生豆物流在途"}

    @op(readonly=False, roles=("admin",))
    def settle_retailer_receipt(
        self,
        tx: TxContext,
        *,
        so_id: Annotated[Ref[RoasterySalesOrder], field(description="熟豆销售单号")],
        accepted_kg: Annotated[Decimal, field(description="门店合格签收量（公斤）")],
    ) -> dict[str, Any]:
        """收到下游门店验收入库回执后核销在途熟豆并确认熟豆营收。"""
        so = tx.require(RoasterySalesOrder, so_id)
        if so.status != "SHIPPED":
            raise InvariantError(f"熟豆销售单 {so.so_id} 非在途状态", code="SO_NOT_SHIPPED")
        fin = tx.require(RoasteryStock, so.sku_code)
        acc = _q2(accepted_kg)
        if acc < _ZERO or acc > _q2(so.quantity_kg):
            raise InvariantError("签收量越界", code="INVALID_ACCEPTED_QTY")
        returned_kg = _q2(so.quantity_kg - acc)
        fin.in_transit_out_kg = _q2(fin.in_transit_out_kg - so.quantity_kg)
        fin.delivered_out_kg = _q2(fin.delivered_out_kg + acc)
        fin.on_hand_kg = _q2(fin.on_hand_kg + returned_kg)
        rev = _q2(acc * so.unit_price_per_kg)
        fin.recognized_revenue = _q2(fin.recognized_revenue + rev)
        so.status = "SETTLED"
        return {"销售单号": so.so_id, "确认营收（元）": f"{rev:.2f}", "状态": "门店已签收结算"}

    # --- 只读派生 KPI ---

    @op(readonly=True, kpi=True, kpi_unit="公斤", kpi_entity=RoasteryStock, roles=("RoasteryPlannerRole", "admin"))
    def kpi_raw_green_on_hand(self, ctx: ReadContext) -> Decimal:
        """生豆原料在库：工厂当前可用于投料烘焙的生豆库存重量。"""
        return sum((_q2(s.on_hand_kg) for s in ctx.query(RoasteryStock, item_kind="RAW_GREEN")), _ZERO)

    @op(readonly=True, kpi=True, kpi_unit="公斤", kpi_entity=RoasteryStock, roles=("RoasteryPlannerRole", "admin"))
    def kpi_roasted_on_hand(self, ctx: ReadContext) -> Decimal:
        """熟豆成品在库：工厂当前可直接发往门店的熟豆库存重量。"""
        return sum((_q2(s.on_hand_kg) for s in ctx.query(RoasteryStock, item_kind="ROASTED")), _ZERO)

    @op(readonly=True, kpi=True, kpi_unit="单", kpi_entity=RoasterySalesOrder, roles=("RoasteryPlannerRole", "admin"))
    def kpi_open_retailer_orders(self, ctx: ReadContext) -> int:
        """待履约门店订单：已接单尚未完成发运的熟豆销售订单数。"""
        return sum(1 for _ in ctx.query(RoasterySalesOrder, status="CONFIRMED"))

    @op(readonly=True, kpi=True, kpi_unit="元", kpi_entity=RoasteryStock, roles=("RoasteryPlannerRole", "admin"))
    def kpi_roastery_revenue(self, ctx: ReadContext) -> Decimal:
        """已验收确认营收：下游门店签收结清后的累计熟豆营收。"""
        return sum((_q2(s.recognized_revenue) for s in ctx.query(RoasteryStock, item_kind="ROASTED")), _ZERO)


@sc_coffee_roastery.service
class RoasteryPublicCatalogService(Service):
    """烘焙工厂对外公开熟豆目录服务（Provides）。"""

    public: ClassVar[bool] = True

    @op(readonly=True, roles=("RoasteryPublicCounterRole", "RoasteryPlannerRole", "admin"))
    def list_public_catalog(self, ctx: ReadContext) -> list[dict[str, Any]]:
        """查询烘焙工厂对外公开熟豆目录与标准批发价。"""
        return [
            {
                "标准编码": st.sku_code,
                "熟豆品名": st.item_name,
                "标准单价（元/公斤）": f"{st.unit_price_per_kg:.2f}",
                "现货状态": "现货可发" if _q2(st.on_hand_kg) > _ZERO else "按单现烘",
            }
            for st in ctx.query(RoasteryStock, item_kind="ROASTED")
        ]


@sc_coffee_roastery.role(label="烘焙计划与产销主管")
class RoasteryPlannerRole(Role):
    """精品烘焙工厂计划主管：统筹下游熟豆接单、向上游采购生豆、执行 1.25:1 BOM 烘焙并向门店发运。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "RoasteryOpsService.setup_sku_stock",
        "RoasteryOpsService.order_green_beans_from_farm",
        "RoasteryOpsService.receive_green_bean_shipment",
        "RoasteryOpsService.execute_roast_batch",
        "RoasteryOpsService.accept_retailer_order",
        "RoasteryOpsService.ship_roasted_to_retailer",
        "RoasteryOpsService.cancel_retailer_order",
    )
    allowed_readonly_services: ClassVar[tuple[str, ...]] = (
        "RoasteryOpsService.kpi_raw_green_on_hand",
        "RoasteryOpsService.kpi_roasted_on_hand",
        "RoasteryOpsService.kpi_open_retailer_orders",
        "RoasteryOpsService.kpi_roastery_revenue",
        "RoasteryPublicCatalogService.list_public_catalog",
        "SupplierTradeContract.query_public_catalog",
    )

    @sop(trigger="以销定烘：承接门店熟豆订单、生豆缺口补采、BOM 烘焙与发运指引")
    def guide(self) -> str:
        """1. 承接门店熟豆订单后核对熟豆库存；2. 现货不足按 1.25 倍计算生豆需求，持银行托管码向上游庄园采购；3. 生豆验收入库放款后执行 BOM 烘焙，产出熟豆发运门店。"""
        return "严守 1.25:1 烘焙质量守恒与无货禁发红线"


@sc_coffee_roastery.role(public=True, label="烘焙厂对外销售柜台")
class RoasteryPublicCounterRole(Role):
    """烘焙工厂对外公开目录与接单咨询岗（public=True）。"""

    allowed_actions: ClassVar[tuple[str, ...]] = ()
    allowed_readonly_services: ClassVar[tuple[str, ...]] = (
        "RoasteryPublicCatalogService.list_public_catalog",
    )
    staff_roles: ClassVar[tuple[str, ...]] = ("RoasteryPlannerRole",)

    @sop(trigger="下游咖啡门店咨询熟豆目录与标准批发价时")
    def guide(self) -> str:
        """仅披露公开熟豆目录与标准批发单价，严禁泄露生豆采购成本、烘损内部工艺成本或账户余额。"""
        return "公开报熟豆批发价，严格保护成本机密"


__all__ = [
    "sc_coffee_roastery",
    "ROAST_INPUT_RATIO",
    "RoasteryStock",
    "GreenPurchaseOrder",
    "RoastBatchOrder",
    "RoasterySalesOrder",
    "RoasteryOpsService",
    "RoasteryPublicCatalogService",
    "RoasteryPlannerRole",
    "RoasteryPublicCounterRole",
]
