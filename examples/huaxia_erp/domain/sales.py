"""销售管理模块（sales）。

纯业务建模：承载销售订单、最低售价红线与破价特批、以销定购发起及销售出入库闭环，
零外部单号与同步技术字段。
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, ClassVar, Optional

from openontology import (
    Actor,
    Entity,
    InvariantError,
    ReadContext,
    Ref,
    Service,
    TxContext,
    Value,
    action,
    field,
    op,
)

from ._onto import (
    APPROVER_ORGAN,
    OrderCreatedResult,
    SalesDocTypeLiteral,
    StockDocCreatedResult,
    _clean_opt_ref,
    _q2,
    m_sales,
)
from .collaboration import ApprovalTask, ReplenishmentTask
from .master_data import (
    Partner,
    Product,
    Warehouse,
    _adjust_stock,
    _get_available_qty,
)


class SalesLineInput(Value):
    """销售订单或销售出入库单明细行入参。"""

    product_id: Ref[Product] = field(description="商品")
    qty: Decimal = field(description="数量")
    unit_price: Decimal = field(description="销售单价（元）")
    remark: str = field(default="", description="行备注")


@m_sales.entity(kind="document")
class SalesOrder(Entity):
    """销售订单：承载客户订货、最低售价红线管控、破价特批、以销定购协同与出库进度。"""

    so_id: str = field(primary_key=True, auto_generate=True, id_prefix="SO-{YYYY}-", description="销售订单号")
    customer_id: Ref[Partner] = field(index=True, description="客户")
    warehouse_id: Ref[Warehouse] = field(index=True, description="默认出库仓库")
    total_qty: Decimal = field(default=Decimal("0.00"), description="订单总数量")
    shipped_qty: Decimal = field(default=Decimal("0.00"), description="已出库数量")
    total_amount: Decimal = field(default=Decimal("0.00"), description="订单合计金额（元）")
    shipped_amount: Decimal = field(default=Decimal("0.00"), description="已出库金额（元）")
    # 不得以 _price 结尾，避免界面误渲染为金额字段。
    needs_special_approval: bool = field(default=False, description="是否需要破价特批")
    special_price_approved: bool = field(default=False, description="是否已获破价特批")
    approval_comment: str = field(default="", description="审批意见")
    remark: str = field(default="", description="备注说明")
    created_at: datetime | None = field(default=None, nullable=True, description="制单时间")
    status: str = field(
        default="draft",
        choices=(
            "draft",
            "pending_approval",
            "rejected",
            "approved",
            "partially_shipped",
            "completed",
            "force_closed",
            "cancelled",
        ),
        choice_labels={
            "draft": "草稿",
            "pending_approval": "待特批",
            "rejected": "已驳回",
            "approved": "已审核",
            "partially_shipped": "部分出库",
            "completed": "已完成",
            "force_closed": "已强制结单",
            "cancelled": "已作废",
        },
        description="单据状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "draft": ("pending_approval", "approved", "cancelled"),
        "pending_approval": ("approved", "rejected", "cancelled"),
        "rejected": ("draft", "cancelled"),
        "approved": ("draft", "partially_shipped", "completed", "force_closed"),
        "partially_shipped": ("approved", "completed", "force_closed"),
        "completed": ("partially_shipped", "approved"),
        "force_closed": (),
        "cancelled": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "draft": "草稿",
        "pending_approval": "待特批",
        "rejected": "已驳回",
        "approved": "已审核",
        "partially_shipped": "部分出库",
        "completed": "已完成",
        "force_closed": "已强制结单",
        "cancelled": "已作废",
    }

    @action(roles=("SalesSpecialist", "OperationsManager", "admin"))
    def submit(self, tx: TxContext, actor: Actor) -> str:
        """提交销售订单：售价均不低于商品最低售价时自动审核生效；存在低于最低售价明细时送交外部审批主管特批。"""
        if self.status != "draft":
            raise InvariantError("仅草稿状态的销售订单允许提交", code="SO_NOT_DRAFT")
        customer = tx.require(Partner, self.customer_id)
        if customer.status != "active" or customer.partner_type not in ("customer", "both"):
            raise InvariantError(f"客户「{customer.name}」当前不可开具销售订单", code="CUSTOMER_UNAVAILABLE")
        warehouse = tx.require(Warehouse, self.warehouse_id)
        if warehouse.status != "active":
            raise InvariantError(f"仓库「{warehouse.name}」已停用，不可提交销售订单", code="WAREHOUSE_UNAVAILABLE")
        lines = tx.query(SalesOrderLine, so_id=self.so_id)
        if not lines:
            raise InvariantError("销售订单缺少商品明细，无法提交", code="SO_NO_LINES")

        below_texts: list[str] = []
        for ln in lines:
            product = tx.require(Product, ln.product_id)
            if product.status != "active":
                raise InvariantError(f"商品「{product.name}」已停用，不可提交销售订单", code="PRODUCT_UNAVAILABLE")
            if _q2(ln.unit_price) < _q2(product.min_sale_price):
                below_texts.append(
                    f"{product.name}：申报价 {_q2(ln.unit_price)} 元（低于最低售价 {_q2(product.min_sale_price)} 元，数量 {_q2(ln.qty)}）"
                )

        self.needs_special_approval = bool(below_texts)
        if self.needs_special_approval:
            self.status = "pending_approval"
            self.special_price_approved = False
            task_id = tx.generate_id(ApprovalTask)
            tx.add(
                ApprovalTask(
                    item_id=task_id,
                    doc_category="sales_order",
                    target_doc_id=self.so_id,
                    from_role=actor.role,
                    reply_role="OperationsManager",
                    to_target=APPROVER_ORGAN,
                    operation="review_order_approval",
                    summary=f"【销售破价特批】{self.so_id} · 客户「{customer.name}」· 金额 {self.total_amount} 元",
                    payload={
                        "审批类型": "销售订单破价特批",
                        "销售订单号": self.so_id,
                        "往来单位": customer.name,
                        "出库仓库": warehouse.name,
                        "订单金额": f"{self.total_amount} 元",
                        "破价明细说明": "；".join(below_texts),
                        "备注说明": self.remark or "无",
                    },
                )
            )
            return task_id

        self.status = "approved"
        self.special_price_approved = False
        self.approval_comment = "符合售价标准，自动审核通过"
        return self.so_id

    @action(roles=("SalesSpecialist", "OperationsManager", "admin"))
    def request_replenishment(
        self,
        tx: TxContext,
        actor: Actor,
        *,
        note: Annotated[str, field(default="", description="给采购专员的补货说明")] = "",
    ) -> str:
        """发起以销定购补货协作：核查销售订单在默认出库仓的现货缺口，生成补货待办通知采购专员下单。"""
        if self.status not in ("approved", "partially_shipped"):
            raise InvariantError("仅已审核或部分出库的销售订单允许发起以销定购补货协作", code="SO_NOT_REPLENISHABLE")
        warehouse = tx.require(Warehouse, self.warehouse_id)
        lines = tx.query(SalesOrderLine, so_id=self.so_id)
        demand_by_product: dict[str, Decimal] = {}
        for ln in lines:
            unshipped = _q2(ln.qty - ln.shipped_qty)
            if unshipped > Decimal("0.00"):
                demand_by_product[ln.product_id] = _q2(
                    demand_by_product.get(ln.product_id, Decimal("0.00")) + unshipped
                )

        shortage_texts: list[str] = []
        for pid, need_qty in demand_by_product.items():
            avail = _get_available_qty(tx, self.warehouse_id, pid)
            if avail < need_qty:
                product = tx.require(Product, pid)
                gap = _q2(need_qty - avail)
                shortage_texts.append(
                    f"{product.name}：待发 {need_qty}，现货 {avail}，缺口 {gap}（参考采购成本 {_q2(product.ref_purchase_cost)} 元）"
                )
        if not shortage_texts:
            raise InvariantError("当前默认出库仓现货充足，无需发起以销定购补货", code="NO_SHORTAGE_FOR_REPLENISHMENT")

        task_id = tx.generate_id(ReplenishmentTask)
        tx.add(
            ReplenishmentTask(
                item_id=task_id,
                so_id=self.so_id,
                warehouse_id=self.warehouse_id,
                from_role=actor.role,
                reply_role="SalesSpecialist",
                to_target="ProcurementSpecialist",
                operation="以销定购补货下单",
                summary=f"【以销定购补货】销售单 {self.so_id} 在「{warehouse.name}」存在 {len(shortage_texts)} 项商品缺货，请及时采购补货",
                payload={
                    "协作类型": "以销定购缺货补货",
                    "关联销售订单": self.so_id,
                    "缺货仓库": warehouse.name,
                    "缺货明细说明": "；".join(shortage_texts),
                    "补货说明": note.strip() or "无",
                },
            )
        )
        return task_id

    @action(roles=("OperationsManager", "admin"), requires_confirm=True)
    def unaudit(self, tx: TxContext) -> None:
        """反审核销售订单：仅尚未发生出库的已审核销售订单允许退回草稿修改。"""
        if self.status != "approved":
            raise InvariantError("仅已审核且尚未出库的销售订单允许反审核", code="SO_CANNOT_UNAUDIT")
        if _q2(self.shipped_qty) > Decimal("0.00"):
            raise InvariantError("该销售订单已有出库记录，请先反审核对应销售出库单", code="SO_ALREADY_SHIPPED")
        self.status = "draft"
        self.special_price_approved = False
        self.approval_comment = ""

    @action(roles=("OperationsManager", "admin"), requires_confirm=True)
    def force_close(
        self,
        tx: TxContext,
        *,
        reason: Annotated[str, field(description="强制结单原因")],
    ) -> None:
        """强制结单：提前终止已审核或部分出库销售订单的剩余发货计划。"""
        if self.status not in ("approved", "partially_shipped"):
            raise InvariantError("仅已审核或部分出库的销售订单允许强制结单", code="SO_CANNOT_FORCE_CLOSE")
        clean = reason.strip()
        if not clean:
            raise InvariantError("强制结单必须填写原因", code="CLOSE_REASON_REQUIRED")
        self.status = "force_closed"
        self.remark = f"{self.remark}；强制结单：{clean}".strip("；")

    @action(roles=("SalesSpecialist", "OperationsManager", "admin"), requires_confirm=True)
    def cancel(
        self,
        tx: TxContext,
        *,
        reason: Annotated[str, field(description="作废原因")],
    ) -> None:
        """作废销售订单：未审核生效的草稿、待特批或已驳回销售订单可作废，并同步取消在途审批待办。"""
        if self.status not in ("draft", "pending_approval", "rejected"):
            raise InvariantError("已审核生效的销售订单不可直接作废，请先反审核或强制结单", code="SO_CANNOT_CANCEL")
        clean = reason.strip()
        if not clean:
            raise InvariantError("作废单据必须填写原因", code="CANCEL_REASON_REQUIRED")
        self.status = "cancelled"
        self.approval_comment = f"已作废：{clean}"
        for task in tx.query(ApprovalTask, target_doc_id=self.so_id):
            if task.doc_category == "sales_order" and task.status in ("OPEN", "IN_PROGRESS"):
                task.cancel(reason=clean)


@m_sales.entity(kind="document")
class SalesOrderLine(Entity):
    """销售订单明细行：记录销售商品、订购数量、已出库数量与约定售价。"""

    line_id: str = field(primary_key=True, auto_generate=True, id_prefix="SOL-", description="明细编号")
    so_id: Ref[SalesOrder] = field(index=True, description="所属销售订单")
    product_id: Ref[Product] = field(index=True, description="商品")
    qty: Decimal = field(description="销售数量")
    shipped_qty: Decimal = field(default=Decimal("0.00"), description="已出库数量")
    unit_price: Decimal = field(description="销售单价（元）")
    line_amount: Decimal = field(description="明细金额（元）")
    remark: str = field(default="", description="行备注")


@m_sales.entity(kind="document")
class SalesStockDoc(Entity):
    """销售出入库单：统一承载销售出库单与销售退货单的防负库存出库、价格红线、应收账款及反审核防线。"""

    sales_doc_id: str = field(primary_key=True, auto_generate=True, id_prefix="SOUT-{YYYY}-", description="销售出入库单号")
    sales_doc_type: SalesDocTypeLiteral = field(
        default="sales_out",
        choices=("sales_out", "sales_return"),
        choice_labels={"sales_out": "销售出库", "sales_return": "销售退货"},
        description="销售单据类型",
    )
    customer_id: Ref[Partner] = field(index=True, description="客户")
    warehouse_id: Ref[Warehouse] = field(index=True, description="出入库仓库")
    so_id: Ref[SalesOrder] | None = field(default=None, nullable=True, index=True, description="关联销售订单")
    total_qty: Decimal = field(default=Decimal("0.00"), description="合计数量")
    total_amount: Decimal = field(default=Decimal("0.00"), description="合计金额（元）")
    settled_amount: Decimal = field(default=Decimal("0.00"), description="已收款核销金额（元）")
    remark: str = field(default="", description="备注说明")
    created_at: datetime | None = field(default=None, nullable=True, description="制单时间")
    audited_at: datetime | None = field(default=None, nullable=True, description="审核时间")
    status: str = field(
        default="draft",
        choices=("draft", "audited", "cancelled"),
        choice_labels={"draft": "草稿", "audited": "已审核", "cancelled": "已作废"},
        description="单据状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "draft": ("audited", "cancelled"),
        "audited": ("draft",),
        "cancelled": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "draft": "草稿",
        "audited": "已审核",
        "cancelled": "已作废",
    }

    @action(roles=("WarehouseKeeper", "OperationsManager", "admin"))
    def audit(self, tx: TxContext) -> None:
        """审核销售出入库单：销售出库严禁负库存与未经特批的破价出库，扣库存增应收并推进订单进度；销售退货回补库存冲减应收。"""
        if self.status != "draft":
            raise InvariantError("仅草稿状态的销售出入库单允许审核", code="STOCK_DOC_NOT_DRAFT")
        customer = tx.require(Partner, self.customer_id)
        if customer.status != "active" or customer.partner_type not in ("customer", "both"):
            raise InvariantError(f"客户「{customer.name}」当前不可用", code="CUSTOMER_UNAVAILABLE")
        warehouse = tx.require(Warehouse, self.warehouse_id)
        if warehouse.status != "active":
            raise InvariantError(f"仓库「{warehouse.name}」已停用，禁止审核", code="WAREHOUSE_UNAVAILABLE")
        lines = tx.query(SalesStockLine, sales_doc_id=self.sales_doc_id)
        if not lines:
            raise InvariantError("销售出入库单缺少明细行，无法审核", code="STOCK_DOC_NO_LINES")

        if self.sales_doc_type == "sales_out":
            so: SalesOrder | None = None
            so_lines: list[SalesOrderLine] = []
            linked_so_id = _clean_opt_ref(self.so_id)
            if linked_so_id:
                so = tx.require(SalesOrder, linked_so_id)
                if so.status not in ("approved", "partially_shipped"):
                    raise InvariantError("关联销售订单当前状态不允许继续出库", code="SO_NOT_SHIPPABLE")
                if so.customer_id != self.customer_id:
                    raise InvariantError("销售出库单客户与关联销售订单不一致", code="SO_CUSTOMER_MISMATCH")
                so_lines = tx.query(SalesOrderLine, so_id=so.so_id)

            for ln in lines:
                product = tx.require(Product, ln.product_id)
                if product.status != "active":
                    raise InvariantError(f"商品「{product.name}」已停用，禁止出库", code="PRODUCT_UNAVAILABLE")
                unit_price = _q2(ln.unit_price)
                min_price = _q2(product.min_sale_price)
                if so is not None:
                    matching = [sl for sl in so_lines if sl.product_id == ln.product_id]
                    if not matching:
                        raise InvariantError(f"商品「{product.name}」不在关联销售订单明细中", code="PRODUCT_NOT_IN_SO")
                    approved_floor = min(_q2(sl.unit_price) for sl in matching)
                    if unit_price < min_price:
                        if not so.special_price_approved or unit_price < approved_floor:
                            raise InvariantError(
                                f"商品「{product.name}」出库单价 {unit_price} 低于最低售价 {min_price} 且未获匹配破价特批",
                                code="BELOW_MIN_SALE_PRICE",
                            )
                    remaining = _q2(ln.qty)
                    total_can_ship = sum((_q2(sl.qty - sl.shipped_qty) for sl in matching), Decimal("0.00"))
                    if remaining > total_can_ship:
                        raise InvariantError(
                            f"商品「{product.name}」本次出库数量 {remaining} 超过销售订单剩余待出库数量 {total_can_ship}",
                            code="EXCEEDS_SO_QTY",
                        )
                    for sl in matching:
                        if remaining <= Decimal("0.00"):
                            break
                        avail = _q2(sl.qty - sl.shipped_qty)
                        take = min(avail, remaining)
                        sl.shipped_qty = _q2(sl.shipped_qty + take)
                        remaining = _q2(remaining - take)
                else:
                    if unit_price < min_price:
                        raise InvariantError(
                            f"商品「{product.name}」出库单价 {unit_price} 低于最低售价 {min_price}，请先通过销售订单走破价特批",
                            code="BELOW_MIN_SALE_PRICE",
                        )

                _adjust_stock(
                    tx,
                    warehouse_id=self.warehouse_id,
                    product_id=ln.product_id,
                    delta_qty=-_q2(ln.qty),
                    negative_error_code="INSUFFICIENT_STOCK",
                    negative_error_prefix="销售出库库存不足",
                )

            customer.receivable_balance = _q2(customer.receivable_balance + _q2(self.total_amount))
            if so is not None:
                so.shipped_qty = _q2(so.shipped_qty + _q2(self.total_qty))
                so.shipped_amount = _q2(so.shipped_amount + _q2(self.total_amount))
                if so.shipped_qty >= so.total_qty:
                    so.status = "completed"
                else:
                    so.status = "partially_shipped"
        else:
            for ln in lines:
                product = tx.require(Product, ln.product_id)
                if product.status != "active":
                    raise InvariantError(f"商品「{product.name}」已停用，禁止退货入库", code="PRODUCT_UNAVAILABLE")
                _adjust_stock(
                    tx,
                    warehouse_id=self.warehouse_id,
                    product_id=ln.product_id,
                    delta_qty=_q2(ln.qty),
                )
            customer.receivable_balance = _q2(customer.receivable_balance - _q2(self.total_amount))

        self.status = "audited"
        self.audited_at = tx.now

    @action(roles=("WarehouseKeeper", "OperationsManager", "admin"), requires_confirm=True)
    def unaudit(self, tx: TxContext) -> None:
        """反审核销售出入库单：已被财务收款单核销时严禁反审核；否则完整回滚库存与应收至草稿。"""
        if self.status != "audited":
            raise InvariantError("仅已审核的销售出入库单允许反审核", code="STOCK_DOC_NOT_AUDITED")
        if _q2(self.settled_amount) > Decimal("0.00"):
            raise InvariantError(
                "该销售出库单已被财务收款单核销，严禁反审核；请先反审核对应客户收款单",
                code="DOC_ALREADY_SETTLED",
            )
        customer = tx.require(Partner, self.customer_id)
        lines = tx.query(SalesStockLine, sales_doc_id=self.sales_doc_id)

        if self.sales_doc_type == "sales_out":
            so: SalesOrder | None = None
            so_lines: list[SalesOrderLine] = []
            linked_so_id = _clean_opt_ref(self.so_id)
            if linked_so_id:
                so = tx.require(SalesOrder, linked_so_id)
                if so.status == "force_closed":
                    raise InvariantError("关联销售订单已强制结单，不允许反审核出库单", code="ORDER_ALREADY_FORCE_CLOSED")
                so_lines = tx.query(SalesOrderLine, so_id=so.so_id)

            for ln in lines:
                _adjust_stock(
                    tx,
                    warehouse_id=self.warehouse_id,
                    product_id=ln.product_id,
                    delta_qty=_q2(ln.qty),
                )
                if so is not None:
                    remaining = _q2(ln.qty)
                    matching = [sl for sl in reversed(so_lines) if sl.product_id == ln.product_id]
                    for sl in matching:
                        if remaining <= Decimal("0.00"):
                            break
                        take = min(_q2(sl.shipped_qty), remaining)
                        sl.shipped_qty = _q2(sl.shipped_qty - take)
                        remaining = _q2(remaining - take)

            customer.receivable_balance = _q2(customer.receivable_balance - _q2(self.total_amount))
            if so is not None:
                so.shipped_qty = _q2(so.shipped_qty - _q2(self.total_qty))
                so.shipped_amount = _q2(so.shipped_amount - _q2(self.total_amount))
                if so.shipped_qty <= Decimal("0.00"):
                    so.shipped_qty = Decimal("0.00")
                    so.shipped_amount = Decimal("0.00")
                    so.status = "approved"
                else:
                    so.status = "partially_shipped"
        else:
            for ln in lines:
                _adjust_stock(
                    tx,
                    warehouse_id=self.warehouse_id,
                    product_id=ln.product_id,
                    delta_qty=-_q2(ln.qty),
                    negative_error_code="UNAUDIT_NEGATIVE_STOCK",
                    negative_error_prefix="反审核销售退货将导致库存变负",
                )
            customer.receivable_balance = _q2(customer.receivable_balance + _q2(self.total_amount))

        self.status = "draft"
        self.audited_at = None

    @action(roles=("WarehouseKeeper", "SalesSpecialist", "OperationsManager", "admin"), requires_confirm=True)
    def cancel(
        self,
        tx: TxContext,
        *,
        reason: Annotated[str, field(description="作废原因")],
    ) -> None:
        """作废销售出入库单：仅草稿态单据允许作废。"""
        if self.status != "draft":
            raise InvariantError("仅草稿状态的销售出入库单允许作废，已审核单据请先反审核", code="STOCK_DOC_CANNOT_CANCEL")
        clean = reason.strip()
        if not clean:
            raise InvariantError("作废单据必须填写原因", code="CANCEL_REASON_REQUIRED")
        self.status = "cancelled"
        self.remark = f"{self.remark}；作废：{clean}".strip("；")


@m_sales.entity(kind="document")
class SalesStockLine(Entity):
    """销售出入库明细行：记录出库或退货商品、数量与结算单价。"""

    line_id: str = field(primary_key=True, auto_generate=True, id_prefix="SOUTL-", description="明细编号")
    sales_doc_id: Ref[SalesStockDoc] = field(index=True, description="所属销售出入库单")
    product_id: Ref[Product] = field(index=True, description="商品")
    qty: Decimal = field(description="数量")
    unit_price: Decimal = field(description="单价（元）")
    line_amount: Decimal = field(description="明细金额（元）")
    remark: str = field(default="", description="行备注")


@m_sales.service
class SalesService(Service):
    """销售业务服务：提供多行销售建单、改单及销售出入库制单。"""

    @op(readonly=False, roles=("SalesSpecialist", "OperationsManager", "admin"))
    def create_sales_order(
        self,
        tx: TxContext,
        *,
        customer_id: Annotated[Ref.where(Partner, status="active"), field(description="客户")],
        warehouse_id: Annotated[Ref.where(Warehouse, status="active"), field(description="默认出库仓库")],
        lines: Annotated[list[SalesLineInput], field(description="销售商品明细行")],
        remark: Annotated[str, field(default="", description="销售备注")] = "",
        so_id: Annotated[str, field(default="", description="销售单号（留空自动生成）")] = "",
    ) -> OrderCreatedResult:
        """创建销售订单草稿：自动识别是否存在低于最低售价明细，提示是否需要破价特批。"""
        customer = tx.require(Partner, customer_id)
        if customer.status != "active" or customer.partner_type not in ("customer", "both"):
            raise InvariantError(f"客户「{customer.name}」当前不可开具销售订单", code="CUSTOMER_UNAVAILABLE")
        warehouse = tx.require(Warehouse, warehouse_id)
        if warehouse.status != "active":
            raise InvariantError(f"仓库「{warehouse.name}」已停用", code="WAREHOUSE_UNAVAILABLE")
        if not lines:
            raise InvariantError("销售订单至少需要一条商品明细", code="SO_NO_LINES")

        resolved_id = so_id.strip() or tx.generate_id(SalesOrder)
        total_qty = Decimal("0.00")
        total_amt = Decimal("0.00")
        has_below_min = False
        created_lines: list[SalesOrderLine] = []
        for row in lines:
            product = tx.require(Product, row.product_id)
            if product.status != "active":
                raise InvariantError(f"商品「{product.name}」已停用", code="PRODUCT_UNAVAILABLE")
            qty = _q2(row.qty)
            price = _q2(row.unit_price)
            if qty <= Decimal("0.00") or price <= Decimal("0.00"):
                raise InvariantError("销售数量与单价均必须大于零", code="INVALID_LINE_VALUE")
            if price < _q2(product.min_sale_price):
                has_below_min = True
            amt = _q2(qty * price)
            total_qty = _q2(total_qty + qty)
            total_amt = _q2(total_amt + amt)
            created_lines.append(
                SalesOrderLine(
                    line_id=tx.generate_id(SalesOrderLine),
                    so_id=resolved_id,
                    product_id=row.product_id,
                    qty=qty,
                    shipped_qty=Decimal("0.00"),
                    unit_price=price,
                    line_amount=amt,
                    remark=row.remark.strip(),
                )
            )

        tx.add(
            SalesOrder(
                so_id=resolved_id,
                customer_id=customer_id,
                warehouse_id=warehouse_id,
                total_qty=total_qty,
                shipped_qty=Decimal("0.00"),
                total_amount=total_amt,
                shipped_amount=Decimal("0.00"),
                needs_special_approval=has_below_min,
                special_price_approved=False,
                remark=remark.strip(),
                created_at=tx.now,
                status="draft",
            )
        )
        for ln in created_lines:
            tx.add(ln)
        return OrderCreatedResult(
            doc_id=resolved_id,
            status="draft",
            total_qty=str(total_qty),
            total_amount=str(total_amt),
            line_count=len(created_lines),
            note="存在低于最低售价明细，提交时将送交外部审批主管特批" if has_below_min else "售价符合标准，提交后自动审核生效",
        )

    @op(readonly=False, roles=("SalesSpecialist", "OperationsManager", "admin"))
    def revise_sales_order(
        self,
        tx: TxContext,
        *,
        so_id: Annotated[Ref[SalesOrder], field(description="销售订单号")],
        lines: Annotated[list[SalesLineInput], field(description="修改后的销售明细行")],
        customer_id: Annotated[Optional[Ref.where(Partner, status="active")], field(default=None, description="客户（留空保持不变）")] = None,
        warehouse_id: Annotated[Optional[Ref.where(Warehouse, status="active")], field(default=None, description="默认出库仓库（留空保持不变）")] = None,
        remark: Annotated[str, field(default="", description="备注（留空保持不变）")] = "",
    ) -> OrderCreatedResult:
        """修改销售订单并重回草稿：支持调整草稿或已驳回销售订单的明细与售价后重新提交。"""
        so = tx.require(SalesOrder, so_id)
        if so.status not in ("draft", "rejected"):
            raise InvariantError("仅草稿或已驳回状态的销售订单允许修改", code="SO_NOT_REVISABLE")
        if not lines:
            raise InvariantError("销售订单至少需要一条商品明细", code="SO_NO_LINES")

        next_customer_id = _clean_opt_ref(customer_id) or so.customer_id
        customer = tx.require(Partner, next_customer_id)
        if customer.status != "active" or customer.partner_type not in ("customer", "both"):
            raise InvariantError(f"客户「{customer.name}」当前不可开具销售订单", code="CUSTOMER_UNAVAILABLE")
        next_warehouse_id = _clean_opt_ref(warehouse_id) or so.warehouse_id
        warehouse = tx.require(Warehouse, next_warehouse_id)
        if warehouse.status != "active":
            raise InvariantError(f"仓库「{warehouse.name}」已停用", code="WAREHOUSE_UNAVAILABLE")

        old_lines = tx.query(SalesOrderLine, so_id=so_id)
        if old_lines:
            tx.delete(*old_lines)

        total_qty = Decimal("0.00")
        total_amt = Decimal("0.00")
        has_below_min = False
        new_lines: list[SalesOrderLine] = []
        for row in lines:
            product = tx.require(Product, row.product_id)
            if product.status != "active":
                raise InvariantError(f"商品「{product.name}」已停用", code="PRODUCT_UNAVAILABLE")
            qty = _q2(row.qty)
            price = _q2(row.unit_price)
            if qty <= Decimal("0.00") or price <= Decimal("0.00"):
                raise InvariantError("销售数量与单价均必须大于零", code="INVALID_LINE_VALUE")
            if price < _q2(product.min_sale_price):
                has_below_min = True
            amt = _q2(qty * price)
            total_qty = _q2(total_qty + qty)
            total_amt = _q2(total_amt + amt)
            new_lines.append(
                SalesOrderLine(
                    line_id=tx.generate_id(SalesOrderLine),
                    so_id=so_id,
                    product_id=row.product_id,
                    qty=qty,
                    shipped_qty=Decimal("0.00"),
                    unit_price=price,
                    line_amount=amt,
                    remark=row.remark.strip(),
                )
            )
        for ln in new_lines:
            tx.add(ln)

        so.customer_id = next_customer_id
        so.warehouse_id = next_warehouse_id
        so.total_qty = total_qty
        so.total_amount = total_amt
        so.needs_special_approval = has_below_min
        so.special_price_approved = False
        if remark.strip():
            so.remark = remark.strip()
        so.approval_comment = ""
        so.status = "draft"
        return OrderCreatedResult(
            doc_id=so.so_id,
            status="draft",
            total_qty=str(total_qty),
            total_amount=str(total_amt),
            line_count=len(new_lines),
            note="已重回草稿，可重新提交",
        )

    @op(readonly=False, roles=("WarehouseKeeper", "SalesSpecialist", "OperationsManager", "admin"))
    def create_sales_stock_doc(
        self,
        tx: TxContext,
        *,
        sales_doc_type: Annotated[SalesDocTypeLiteral, field(description="销售单据类型")],
        customer_id: Annotated[Ref.where(Partner, status="active"), field(description="客户")],
        warehouse_id: Annotated[Ref.where(Warehouse, status="active"), field(description="出入库仓库")],
        so_id: Annotated[Optional[Ref[SalesOrder]], field(default=None, description="关联销售订单（销售出库可选）")] = None,
        lines: Annotated[list[SalesLineInput], field(description="出入库商品明细行")],
        remark: Annotated[str, field(default="", description="备注说明")] = "",
        sales_doc_id: Annotated[str, field(default="", description="销售出入库单号（留空自动生成）")] = "",
    ) -> StockDocCreatedResult:
        """创建销售出库单或销售退货单草稿：支持关联销售订单发货或办理客户销售退货。"""
        if sales_doc_type not in ("sales_out", "sales_return"):
            raise InvariantError("销售出入库单类型必须为销售出库或销售退货", code="INVALID_STOCK_DOC_TYPE")
        customer = tx.require(Partner, customer_id)
        if customer.status != "active" or customer.partner_type not in ("customer", "both"):
            raise InvariantError(f"客户「{customer.name}」当前不可用", code="CUSTOMER_UNAVAILABLE")
        warehouse = tx.require(Warehouse, warehouse_id)
        if warehouse.status != "active":
            raise InvariantError(f"仓库「{warehouse.name}」已停用", code="WAREHOUSE_UNAVAILABLE")
        if not lines:
            raise InvariantError("销售出入库单至少需要一条商品明细", code="STOCK_DOC_NO_LINES")
        clean_so = _clean_opt_ref(so_id)
        if clean_so:
            if sales_doc_type != "sales_out":
                raise InvariantError("仅销售出库单可关联销售订单推进发货进度", code="RETURN_CANNOT_LINK_SO")
            so = tx.require(SalesOrder, clean_so)
            if so.status not in ("approved", "partially_shipped"):
                raise InvariantError("关联销售订单当前状态不允许出库", code="SO_NOT_SHIPPABLE")
            if so.customer_id != customer_id:
                raise InvariantError("销售出库单客户与关联销售订单不一致", code="SO_CUSTOMER_MISMATCH")

        resolved_id = sales_doc_id.strip() or tx.generate_id(SalesStockDoc)
        total_qty = Decimal("0.00")
        total_amt = Decimal("0.00")
        created_lines: list[SalesStockLine] = []
        for row in lines:
            product = tx.require(Product, row.product_id)
            if product.status != "active":
                raise InvariantError(f"商品「{product.name}」已停用", code="PRODUCT_UNAVAILABLE")
            qty = _q2(row.qty)
            price = _q2(row.unit_price)
            if qty <= Decimal("0.00") or price <= Decimal("0.00"):
                raise InvariantError("数量与单价均必须大于零", code="INVALID_LINE_VALUE")
            amt = _q2(qty * price)
            total_qty = _q2(total_qty + qty)
            total_amt = _q2(total_amt + amt)
            created_lines.append(
                SalesStockLine(
                    line_id=tx.generate_id(SalesStockLine),
                    sales_doc_id=resolved_id,
                    product_id=row.product_id,
                    qty=qty,
                    unit_price=price,
                    line_amount=amt,
                    remark=row.remark.strip(),
                )
            )

        tx.add(
            SalesStockDoc(
                sales_doc_id=resolved_id,
                sales_doc_type=sales_doc_type,
                customer_id=customer_id,
                warehouse_id=warehouse_id,
                so_id=clean_so,
                total_qty=total_qty,
                total_amount=total_amt,
                settled_amount=Decimal("0.00"),
                remark=remark.strip(),
                created_at=tx.now,
                status="draft",
            )
        )
        for ln in created_lines:
            tx.add(ln)
        return StockDocCreatedResult(
            doc_id=resolved_id,
            doc_type=sales_doc_type,
            status="draft",
            total_qty=str(total_qty),
            total_amount=str(total_amt),
            line_count=len(created_lines),
        )


@m_sales.invariant(code="SALES_SPECIAL_PRICE_APPROVAL_REQUIRED")
def check_sales_below_min_price_approval(tx: ReadContext) -> None:
    """包含低于最低售价明细的销售订单，进入已审核及后续状态前必须已获破价特批并具备审批意见。"""
    for so in tx.query(SalesOrder):
        if so.status in ("approved", "partially_shipped", "completed", "force_closed") and so.needs_special_approval:
            if not so.special_price_approved or not so.approval_comment.strip():
                raise InvariantError(
                    f"销售订单 {so.so_id} 存在低于最低售价明细但未获破价特批，违反价格红线",
                    code="SALES_SPECIAL_PRICE_APPROVAL_REQUIRED",
                )
