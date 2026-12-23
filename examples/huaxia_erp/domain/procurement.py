"""采购管理模块（procurement）。

纯业务建模：承载采购订单、以销定购补货与采购出入库闭环，零外部单号与同步技术字段。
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
    PURCHASE_APPROVAL_THRESHOLD,
    OrderCreatedResult,
    PurchaseDocTypeLiteral,
    StockDocCreatedResult,
    _clean_opt_ref,
    _q2,
    m_proc,
)
from .collaboration import ApprovalTask
from .master_data import (
    Partner,
    Product,
    Warehouse,
    _adjust_stock,
    _get_available_qty,
    _resolve_purchase_rate,
)
from .sales import SalesOrder, SalesOrderLine


class PurchaseLineInput(Value):
    """采购订单或采购出入库单明细行入参（采购单价留空时自动按商品参考采购成本计价）。"""

    product_id: Ref[Product] = field(description="商品")
    qty: Decimal = field(description="数量")
    buy_rate: Optional[Decimal] = field(
        default=None,
        description="采购单价（元，留空则按商品参考采购成本自动计价）",
    )
    remark: str = field(default="", description="行备注")


@m_proc.entity(kind="document")
class PurchaseOrder(Entity):
    """采购订单：承载供应商采购计划、大额审批、以销定购关联及入库进度全生命周期。"""

    po_id: str = field(primary_key=True, auto_generate=True, id_prefix="PO-{YYYY}-", description="采购订单号")
    supplier_id: Ref[Partner] = field(index=True, description="供应商")
    warehouse_id: Ref[Warehouse] = field(index=True, description="默认入库仓库")
    deposit_amount: Decimal = field(default=Decimal("0.00"), description="订金金额（元）")
    source_sales_order_id: Ref[SalesOrder] | None = field(
        default=None,
        nullable=True,
        index=True,
        description="关联销售订单（以销定购）",
    )
    total_qty: Decimal = field(default=Decimal("0.00"), description="订单总数量")
    received_qty: Decimal = field(default=Decimal("0.00"), description="已入库数量")
    total_amount: Decimal = field(default=Decimal("0.00"), description="订单合计金额（元）")
    received_amount: Decimal = field(default=Decimal("0.00"), description="已入库金额（元）")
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
            "partially_received",
            "completed",
            "force_closed",
            "cancelled",
        ),
        choice_labels={
            "draft": "草稿",
            "pending_approval": "待审批",
            "rejected": "已驳回",
            "approved": "已审核",
            "partially_received": "部分入库",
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
        "approved": ("draft", "partially_received", "completed", "force_closed"),
        "partially_received": ("approved", "completed", "force_closed"),
        "completed": ("partially_received", "approved"),
        "force_closed": (),
        "cancelled": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "draft": "草稿",
        "pending_approval": "待审批",
        "rejected": "已驳回",
        "approved": "已审核",
        "partially_received": "部分入库",
        "completed": "已完成",
        "force_closed": "已强制结单",
        "cancelled": "已作废",
    }

    @action(roles=("ProcurementSpecialist", "OperationsManager", "admin"))
    def submit(self, tx: TxContext, actor: Actor) -> str:
        """提交采购订单：低于 5,000 元直接审核生效；达到或超过 5,000 元自动送交外部审批主管审批。"""
        if self.status != "draft":
            raise InvariantError("仅草稿状态的采购订单允许提交", code="PO_NOT_DRAFT")
        supplier = tx.require(Partner, self.supplier_id)
        if supplier.status != "active" or supplier.partner_type not in ("supplier", "both"):
            raise InvariantError(f"供应商「{supplier.name}」当前不可采购", code="SUPPLIER_UNAVAILABLE")
        warehouse = tx.require(Warehouse, self.warehouse_id)
        if warehouse.status != "active":
            raise InvariantError(f"仓库「{warehouse.name}」已停用，不可提交采购订单", code="WAREHOUSE_UNAVAILABLE")
        lines = tx.query(PurchaseOrderLine, po_id=self.po_id)
        if not lines:
            raise InvariantError("采购订单缺少商品明细，无法提交", code="PO_NO_LINES")
        if _q2(self.total_amount) <= Decimal("0.00"):
            raise InvariantError("采购订单合计金额必须大于零", code="INVALID_PO_AMOUNT")

        if _q2(self.total_amount) >= PURCHASE_APPROVAL_THRESHOLD:
            self.status = "pending_approval"
            task_id = tx.generate_id(ApprovalTask)
            line_summary = "；".join(
                f"{tx.require(Product, ln.product_id).name}：数量 {_q2(ln.qty)}，采购单价 {_q2(ln.unit_price)} 元，小计 {_q2(ln.line_amount)} 元"
                for ln in lines
            )
            tx.add(
                ApprovalTask(
                    item_id=task_id,
                    doc_category="purchase_order",
                    target_doc_id=self.po_id,
                    from_role=actor.role,
                    reply_role="OperationsManager",
                    to_target=APPROVER_ORGAN,
                    operation="review_order_approval",
                    summary=f"【大额采购审批】{self.po_id} · 供应商「{supplier.name}」· 金额 {self.total_amount} 元",
                    payload={
                        "审批类型": "采购订单大额审批",
                        "采购订单号": self.po_id,
                        "往来单位": supplier.name,
                        "入库仓库": warehouse.name,
                        "订单金额": f"{self.total_amount} 元",
                        "采购明细说明": line_summary,
                        "关联销售订单": self.source_sales_order_id or "无",
                        "备注说明": self.remark or "无",
                    },
                )
            )
            return task_id

        self.status = "approved"
        self.approval_comment = "未达大额审批门槛，自动审核通过"
        return self.po_id

    @action(roles=("OperationsManager", "admin"), requires_confirm=True)
    def unaudit(self, tx: TxContext) -> None:
        """反审核采购订单：仅未发生任何入库的已审核采购订单可退回草稿修改。"""
        if self.status != "approved":
            raise InvariantError("仅已审核且尚未入库的采购订单允许反审核", code="PO_CANNOT_UNAUDIT")
        if _q2(self.received_qty) > Decimal("0.00"):
            raise InvariantError("该采购订单已有入库记录，请先反审核对应采购入库单", code="PO_ALREADY_RECEIVED")
        self.status = "draft"
        self.approval_comment = ""

    @action(roles=("OperationsManager", "admin"), requires_confirm=True)
    def force_close(
        self,
        tx: TxContext,
        *,
        reason: Annotated[str, field(description="强制结单原因")],
    ) -> None:
        """强制结单：提前结束已审核或部分入库采购订单的剩余收货计划，不再继续入库。"""
        if self.status not in ("approved", "partially_received"):
            raise InvariantError("仅已审核或部分入库的采购订单允许强制结单", code="PO_CANNOT_FORCE_CLOSE")
        clean = reason.strip()
        if not clean:
            raise InvariantError("强制结单必须填写原因", code="CLOSE_REASON_REQUIRED")
        self.status = "force_closed"
        self.remark = f"{self.remark}；强制结单：{clean}".strip("；")

    @action(roles=("ProcurementSpecialist", "OperationsManager", "admin"), requires_confirm=True)
    def cancel(
        self,
        tx: TxContext,
        *,
        reason: Annotated[str, field(description="作废原因")],
    ) -> None:
        """作废采购订单：未审核生效的草稿、待审批或已驳回采购订单可作废，并自动取消在途审批待办。"""
        if self.status not in ("draft", "pending_approval", "rejected"):
            raise InvariantError("已审核生效的采购订单不可直接作废，请先反审核或使用强制结单", code="PO_CANNOT_CANCEL")
        clean = reason.strip()
        if not clean:
            raise InvariantError("作废单据必须填写原因", code="CANCEL_REASON_REQUIRED")
        self.status = "cancelled"
        self.approval_comment = f"已作废：{clean}"
        for task in tx.query(ApprovalTask, target_doc_id=self.po_id):
            if task.doc_category == "purchase_order" and task.status in ("OPEN", "IN_PROGRESS"):
                task.cancel(reason=clean)


@m_proc.entity(kind="document")
class PurchaseOrderLine(Entity):
    """采购订单明细行：记录采购商品、订购数量、已入库数量与采购单价。"""

    line_id: str = field(primary_key=True, auto_generate=True, id_prefix="POL-", description="明细编号")
    po_id: Ref[PurchaseOrder] = field(index=True, description="所属采购订单")
    product_id: Ref[Product] = field(index=True, description="商品")
    qty: Decimal = field(description="采购数量")
    received_qty: Decimal = field(default=Decimal("0.00"), description="已入库数量")
    unit_price: Decimal = field(description="采购单价（元）")
    line_amount: Decimal = field(description="明细金额（元）")
    remark: str = field(default="", description="行备注")


@m_proc.entity(kind="document")
class PurchaseStockDoc(Entity):
    """采购出入库单：统一承载采购入库单与采购退货单的库存变动、应付账款核算及反审核防线。"""

    purchase_doc_id: str = field(primary_key=True, auto_generate=True, id_prefix="PIN-{YYYY}-", description="采购出入库单号")
    purchase_doc_type: PurchaseDocTypeLiteral = field(
        default="purchase_in",
        choices=("purchase_in", "purchase_return"),
        choice_labels={"purchase_in": "采购入库", "purchase_return": "采购退货"},
        description="采购单据类型",
    )
    supplier_id: Ref[Partner] = field(index=True, description="供应商")
    warehouse_id: Ref[Warehouse] = field(index=True, description="出入库仓库")
    po_id: Ref[PurchaseOrder] | None = field(default=None, nullable=True, index=True, description="关联采购订单")
    total_qty: Decimal = field(default=Decimal("0.00"), description="合计数量")
    total_amount: Decimal = field(default=Decimal("0.00"), description="合计金额（元）")
    settled_amount: Decimal = field(default=Decimal("0.00"), description="已付款核销金额（元）")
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
        """审核采购出入库单：采购入库增库存、增应付并推进订单进度；采购退货校验库存充足后减库存、冲应付。"""
        if self.status != "draft":
            raise InvariantError("仅草稿状态的采购出入库单允许审核", code="STOCK_DOC_NOT_DRAFT")
        supplier = tx.require(Partner, self.supplier_id)
        if supplier.status != "active" or supplier.partner_type not in ("supplier", "both"):
            raise InvariantError(f"供应商「{supplier.name}」当前不可用", code="SUPPLIER_UNAVAILABLE")
        warehouse = tx.require(Warehouse, self.warehouse_id)
        if warehouse.status != "active":
            raise InvariantError(f"仓库「{warehouse.name}」已停用，禁止审核", code="WAREHOUSE_UNAVAILABLE")
        lines = tx.query(PurchaseStockLine, purchase_doc_id=self.purchase_doc_id)
        if not lines:
            raise InvariantError("采购出入库单缺少明细行，无法审核", code="STOCK_DOC_NO_LINES")

        if self.purchase_doc_type == "purchase_in":
            po: PurchaseOrder | None = None
            po_lines: list[PurchaseOrderLine] = []
            linked_po_id = _clean_opt_ref(self.po_id)
            if linked_po_id:
                po = tx.require(PurchaseOrder, linked_po_id)
                if po.status not in ("approved", "partially_received"):
                    raise InvariantError("关联采购订单当前状态不允许继续入库", code="PO_NOT_RECEIVABLE")
                if po.supplier_id != self.supplier_id:
                    raise InvariantError("采购入库单供应商与关联采购订单不一致", code="PO_SUPPLIER_MISMATCH")
                po_lines = tx.query(PurchaseOrderLine, po_id=po.po_id)

            for ln in lines:
                product = tx.require(Product, ln.product_id)
                if product.status != "active":
                    raise InvariantError(f"商品「{product.name}」已停用，禁止入库", code="PRODUCT_UNAVAILABLE")
                _adjust_stock(
                    tx,
                    warehouse_id=self.warehouse_id,
                    product_id=ln.product_id,
                    delta_qty=_q2(ln.qty),
                    unit_cost=_q2(ln.unit_price),
                )
                if po is not None:
                    remaining = _q2(ln.qty)
                    matching = [pl for pl in po_lines if pl.product_id == ln.product_id]
                    if not matching:
                        raise InvariantError(f"商品「{product.name}」不在关联采购订单明细中", code="PRODUCT_NOT_IN_PO")
                    total_can_receive = sum((_q2(pl.qty - pl.received_qty) for pl in matching), Decimal("0.00"))
                    if remaining > total_can_receive:
                        raise InvariantError(
                            f"商品「{product.name}」本次入库数量 {remaining} 超过采购订单剩余待入库数量 {total_can_receive}",
                            code="EXCEEDS_PO_QTY",
                        )
                    for pl in matching:
                        if remaining <= Decimal("0.00"):
                            break
                        avail = _q2(pl.qty - pl.received_qty)
                        take = min(avail, remaining)
                        pl.received_qty = _q2(pl.received_qty + take)
                        remaining = _q2(remaining - take)

            supplier.payable_balance = _q2(supplier.payable_balance + _q2(self.total_amount))
            if po is not None:
                po.received_qty = _q2(po.received_qty + _q2(self.total_qty))
                po.received_amount = _q2(po.received_amount + _q2(self.total_amount))
                if po.received_qty >= po.total_qty:
                    po.status = "completed"
                else:
                    po.status = "partially_received"
        else:
            for ln in lines:
                product = tx.require(Product, ln.product_id)
                if product.status != "active":
                    raise InvariantError(f"商品「{product.name}」已停用，禁止退货", code="PRODUCT_UNAVAILABLE")
                _adjust_stock(
                    tx,
                    warehouse_id=self.warehouse_id,
                    product_id=ln.product_id,
                    delta_qty=-_q2(ln.qty),
                    negative_error_code="INSUFFICIENT_STOCK",
                    negative_error_prefix="采购退货库存不足",
                )
            supplier.payable_balance = _q2(supplier.payable_balance - _q2(self.total_amount))

        self.status = "audited"
        self.audited_at = tx.now

    @action(roles=("WarehouseKeeper", "OperationsManager", "admin"), requires_confirm=True)
    def unaudit(self, tx: TxContext) -> None:
        """反审核采购出入库单：已被财务付款核销或反审核将导致库存变负时严禁反审核；否则完整回滚至草稿。"""
        if self.status != "audited":
            raise InvariantError("仅已审核的采购出入库单允许反审核", code="STOCK_DOC_NOT_AUDITED")
        if _q2(self.settled_amount) > Decimal("0.00"):
            raise InvariantError(
                "该采购入库单已被财务付款单核销，严禁反审核；请先反审核对应供应商付款单",
                code="DOC_ALREADY_SETTLED",
            )
        supplier = tx.require(Partner, self.supplier_id)
        lines = tx.query(PurchaseStockLine, purchase_doc_id=self.purchase_doc_id)

        if self.purchase_doc_type == "purchase_in":
            po: PurchaseOrder | None = None
            po_lines: list[PurchaseOrderLine] = []
            linked_po_id = _clean_opt_ref(self.po_id)
            if linked_po_id:
                po = tx.require(PurchaseOrder, linked_po_id)
                if po.status == "force_closed":
                    raise InvariantError("关联采购订单已强制结单，不允许反审核入库单", code="ORDER_ALREADY_FORCE_CLOSED")
                po_lines = tx.query(PurchaseOrderLine, po_id=po.po_id)

            for ln in lines:
                _adjust_stock(
                    tx,
                    warehouse_id=self.warehouse_id,
                    product_id=ln.product_id,
                    delta_qty=-_q2(ln.qty),
                    negative_error_code="UNAUDIT_NEGATIVE_STOCK",
                    negative_error_prefix="反审核采购入库将导致库存变负",
                )
                if po is not None:
                    remaining = _q2(ln.qty)
                    matching = [pl for pl in reversed(po_lines) if pl.product_id == ln.product_id]
                    for pl in matching:
                        if remaining <= Decimal("0.00"):
                            break
                        take = min(_q2(pl.received_qty), remaining)
                        pl.received_qty = _q2(pl.received_qty - take)
                        remaining = _q2(remaining - take)

            supplier.payable_balance = _q2(supplier.payable_balance - _q2(self.total_amount))
            if po is not None:
                po.received_qty = _q2(po.received_qty - _q2(self.total_qty))
                po.received_amount = _q2(po.received_amount - _q2(self.total_amount))
                if po.received_qty <= Decimal("0.00"):
                    po.received_qty = Decimal("0.00")
                    po.received_amount = Decimal("0.00")
                    po.status = "approved"
                else:
                    po.status = "partially_received"
        else:
            for ln in lines:
                _adjust_stock(
                    tx,
                    warehouse_id=self.warehouse_id,
                    product_id=ln.product_id,
                    delta_qty=_q2(ln.qty),
                )
            supplier.payable_balance = _q2(supplier.payable_balance + _q2(self.total_amount))

        self.status = "draft"
        self.audited_at = None

    @action(roles=("WarehouseKeeper", "ProcurementSpecialist", "OperationsManager", "admin"), requires_confirm=True)
    def cancel(
        self,
        tx: TxContext,
        *,
        reason: Annotated[str, field(description="作废原因")],
    ) -> None:
        """作废采购出入库单：仅草稿态单据允许作废。"""
        if self.status != "draft":
            raise InvariantError("仅草稿状态的采购出入库单允许作废，已审核单据请先反审核", code="STOCK_DOC_CANNOT_CANCEL")
        clean = reason.strip()
        if not clean:
            raise InvariantError("作废单据必须填写原因", code="CANCEL_REASON_REQUIRED")
        self.status = "cancelled"
        self.remark = f"{self.remark}；作废：{clean}".strip("；")


@m_proc.entity(kind="document")
class PurchaseStockLine(Entity):
    """采购出入库明细行：记录入库或退货商品、数量与结算单价。"""

    line_id: str = field(primary_key=True, auto_generate=True, id_prefix="PINL-", description="明细编号")
    purchase_doc_id: Ref[PurchaseStockDoc] = field(index=True, description="所属采购出入库单")
    product_id: Ref[Product] = field(index=True, description="商品")
    qty: Decimal = field(description="数量")
    unit_price: Decimal = field(description="单价（元）")
    line_amount: Decimal = field(description="明细金额（元）")
    remark: str = field(default="", description="行备注")


@m_proc.service
class ProcurementService(Service):
    """采购业务服务：提供多行采购建单、改单、以销定购生单及采购出入库制单。"""

    @op(readonly=False, roles=("ProcurementSpecialist", "OperationsManager", "admin"))
    def create_purchase_order(
        self,
        tx: TxContext,
        *,
        supplier_id: Annotated[Ref.where(Partner, status="active"), field(description="供应商")],
        warehouse_id: Annotated[Ref.where(Warehouse, status="active"), field(description="默认入库仓库")],
        lines: Annotated[list[PurchaseLineInput], field(description="采购商品明细行")],
        deposit_amount: Annotated[Decimal, field(default=Decimal("0.00"), description="订金金额（元）")] = Decimal("0.00"),
        source_sales_order_id: Annotated[
            Optional[Ref[SalesOrder]],
            field(default=None, description="关联销售订单（以销定购可选）"),
        ] = None,
        remark: Annotated[str, field(default="", description="采购备注")] = "",
        po_id: Annotated[str, field(default="", description="采购单号（留空自动生成）")] = "",
    ) -> OrderCreatedResult:
        """创建采购订单草稿：校验供应商与仓库状态、精确汇总数量与金额，采购单价留空时自动按商品参考采购成本计价。"""
        supplier = tx.require(Partner, supplier_id)
        if supplier.status != "active" or supplier.partner_type not in ("supplier", "both"):
            raise InvariantError(f"供应商「{supplier.name}」当前不可采购", code="SUPPLIER_UNAVAILABLE")
        warehouse = tx.require(Warehouse, warehouse_id)
        if warehouse.status != "active":
            raise InvariantError(f"仓库「{warehouse.name}」已停用，禁止下单", code="WAREHOUSE_UNAVAILABLE")
        if not lines:
            raise InvariantError("采购订单至少需要一条商品明细", code="PO_NO_LINES")
        clean_so = _clean_opt_ref(source_sales_order_id)
        if clean_so:
            tx.require(SalesOrder, clean_so)

        resolved_id = po_id.strip() or tx.generate_id(PurchaseOrder)
        total_qty = Decimal("0.00")
        total_amt = Decimal("0.00")
        created_lines: list[PurchaseOrderLine] = []
        for row in lines:
            product = tx.require(Product, row.product_id)
            if product.status != "active":
                raise InvariantError(f"商品「{product.name}」已停用，禁止采购", code="PRODUCT_UNAVAILABLE")
            qty = _q2(row.qty)
            if qty <= Decimal("0.00"):
                raise InvariantError("采购数量必须大于零", code="INVALID_LINE_VALUE")
            price = _resolve_purchase_rate(product, row.buy_rate)
            amt = _q2(qty * price)
            total_qty = _q2(total_qty + qty)
            total_amt = _q2(total_amt + amt)
            created_lines.append(
                PurchaseOrderLine(
                    line_id=tx.generate_id(PurchaseOrderLine),
                    po_id=resolved_id,
                    product_id=row.product_id,
                    qty=qty,
                    received_qty=Decimal("0.00"),
                    unit_price=price,
                    line_amount=amt,
                    remark=row.remark.strip(),
                )
            )

        dep = _q2(deposit_amount)
        if dep < Decimal("0.00") or dep > total_amt:
            raise InvariantError("订金金额必须在零至订单总额之间", code="INVALID_DEPOSIT_AMOUNT")

        tx.add(
            PurchaseOrder(
                po_id=resolved_id,
                supplier_id=supplier_id,
                warehouse_id=warehouse_id,
                deposit_amount=dep,
                source_sales_order_id=clean_so,
                total_qty=total_qty,
                received_qty=Decimal("0.00"),
                total_amount=total_amt,
                received_amount=Decimal("0.00"),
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
            note="达到或超过 5,000 元提交时将自动送交外部审批主管审批" if total_amt >= PURCHASE_APPROVAL_THRESHOLD else "提交后自动审核生效",
        )

    @op(readonly=False, roles=("ProcurementSpecialist", "OperationsManager", "admin"))
    def revise_purchase_order(
        self,
        tx: TxContext,
        *,
        po_id: Annotated[Ref[PurchaseOrder], field(description="采购订单号")],
        lines: Annotated[list[PurchaseLineInput], field(description="修改后的采购明细行")],
        supplier_id: Annotated[Optional[Ref.where(Partner, status="active")], field(default=None, description="供应商（留空保持不变）")] = None,
        warehouse_id: Annotated[Optional[Ref.where(Warehouse, status="active")], field(default=None, description="默认入库仓库（留空保持不变）")] = None,
        deposit_amount: Annotated[Decimal | None, field(default=None, description="订金金额（留空保持不变）")] = None,
        remark: Annotated[str, field(default="", description="备注（留空保持不变）")] = "",
    ) -> OrderCreatedResult:
        """修改采购订单并重回草稿：支持调整草稿或已驳回采购订单的供应商、仓库、明细、单价与订金后重新提交。"""
        po = tx.require(PurchaseOrder, po_id)
        if po.status not in ("draft", "rejected"):
            raise InvariantError("仅草稿或已驳回状态的采购订单允许修改", code="PO_NOT_REVISABLE")
        if not lines:
            raise InvariantError("采购订单至少需要一条商品明细", code="PO_NO_LINES")

        next_supplier_id = _clean_opt_ref(supplier_id) or po.supplier_id
        supplier = tx.require(Partner, next_supplier_id)
        if supplier.status != "active" or supplier.partner_type not in ("supplier", "both"):
            raise InvariantError(f"供应商「{supplier.name}」当前不可采购", code="SUPPLIER_UNAVAILABLE")
        next_warehouse_id = _clean_opt_ref(warehouse_id) or po.warehouse_id
        warehouse = tx.require(Warehouse, next_warehouse_id)
        if warehouse.status != "active":
            raise InvariantError(f"仓库「{warehouse.name}」已停用", code="WAREHOUSE_UNAVAILABLE")

        old_lines = tx.query(PurchaseOrderLine, po_id=po_id)
        if old_lines:
            tx.delete(*old_lines)

        total_qty = Decimal("0.00")
        total_amt = Decimal("0.00")
        new_lines: list[PurchaseOrderLine] = []
        for row in lines:
            product = tx.require(Product, row.product_id)
            if product.status != "active":
                raise InvariantError(f"商品「{product.name}」已停用", code="PRODUCT_UNAVAILABLE")
            qty = _q2(row.qty)
            if qty <= Decimal("0.00"):
                raise InvariantError("采购数量必须大于零", code="INVALID_LINE_VALUE")
            price = _resolve_purchase_rate(product, row.buy_rate)
            amt = _q2(qty * price)
            total_qty = _q2(total_qty + qty)
            total_amt = _q2(total_amt + amt)
            new_lines.append(
                PurchaseOrderLine(
                    line_id=tx.generate_id(PurchaseOrderLine),
                    po_id=po_id,
                    product_id=row.product_id,
                    qty=qty,
                    received_qty=Decimal("0.00"),
                    unit_price=price,
                    line_amount=amt,
                    remark=row.remark.strip(),
                )
            )
        for ln in new_lines:
            tx.add(ln)

        next_dep = _q2(deposit_amount) if deposit_amount is not None else _q2(po.deposit_amount)
        if next_dep < Decimal("0.00") or next_dep > total_amt:
            raise InvariantError("订金金额必须在零至订单总额之间", code="INVALID_DEPOSIT_AMOUNT")

        po.supplier_id = next_supplier_id
        po.warehouse_id = next_warehouse_id
        po.deposit_amount = next_dep
        po.total_qty = total_qty
        po.total_amount = total_amt
        if remark.strip():
            po.remark = remark.strip()
        po.approval_comment = ""
        po.status = "draft"
        return OrderCreatedResult(
            doc_id=po.po_id,
            status="draft",
            total_qty=str(total_qty),
            total_amount=str(total_amt),
            line_count=len(new_lines),
            note="已重回草稿，可重新提交审核",
        )

    @op(readonly=False, roles=("ProcurementSpecialist", "OperationsManager", "admin"))
    def create_purchase_from_sales_order(
        self,
        tx: TxContext,
        *,
        so_id: Annotated[Ref[SalesOrder], field(description="来源销售订单")],
        supplier_id: Annotated[Ref.where(Partner, status="active"), field(description="采购供应商")],
        warehouse_id: Annotated[Optional[Ref.where(Warehouse, status="active")], field(default=None, description="入库仓库（留空沿用销售单默认仓）")] = None,
        remark: Annotated[str, field(default="", description="以销定购备注")] = "",
    ) -> OrderCreatedResult:
        """以销定购生成采购订单：按销售订单在目标仓的实时缺货数量与商品参考采购成本自动生成关联采购订单草稿。"""
        so = tx.require(SalesOrder, so_id)
        if so.status not in ("approved", "partially_shipped"):
            raise InvariantError("仅已审核或部分出库的销售订单支持以销定购生单", code="SO_NOT_REPLENISHABLE")
        supplier = tx.require(Partner, supplier_id)
        if supplier.status != "active" or supplier.partner_type not in ("supplier", "both"):
            raise InvariantError(f"供应商「{supplier.name}」当前不可采购", code="SUPPLIER_UNAVAILABLE")
        target_wh_id = _clean_opt_ref(warehouse_id) or so.warehouse_id
        warehouse = tx.require(Warehouse, target_wh_id)
        if warehouse.status != "active":
            raise InvariantError(f"仓库「{warehouse.name}」已停用", code="WAREHOUSE_UNAVAILABLE")

        so_lines = tx.query(SalesOrderLine, so_id=so_id)
        demand_by_product: dict[str, Decimal] = {}
        for sl in so_lines:
            unshipped = _q2(sl.qty - sl.shipped_qty)
            if unshipped > Decimal("0.00"):
                demand_by_product[sl.product_id] = _q2(
                    demand_by_product.get(sl.product_id, Decimal("0.00")) + unshipped
                )

        po_inputs: list[PurchaseLineInput] = []
        for pid, need_qty in demand_by_product.items():
            avail = _get_available_qty(tx, target_wh_id, pid)
            shortage = _q2(need_qty - avail)
            if shortage > Decimal("0.00"):
                product = tx.require(Product, pid)
                unit_price = _q2(product.ref_purchase_cost)
                if unit_price <= Decimal("0.00"):
                    raise InvariantError(f"商品「{product.name}」未维护有效参考采购成本，无法自动以销定购", code="MISSING_REF_PURCHASE_COST")
                po_inputs.append(
                    PurchaseLineInput(
                        product_id=pid,
                        qty=shortage,
                        buy_rate=unit_price,
                        remark=f"响应销售单 {so_id} 缺口补货",
                    )
                )
        if not po_inputs:
            raise InvariantError("该销售订单在目标仓库无现货缺口，无需以销定购", code="NO_SHORTAGE_FOR_REPLENISHMENT")

        resolved_id = tx.generate_id(PurchaseOrder)
        total_qty = Decimal("0.00")
        total_amt = Decimal("0.00")
        created_lines: list[PurchaseOrderLine] = []
        for row in po_inputs:
            rate = _q2(row.buy_rate or Decimal("0.00"))
            amt = _q2(row.qty * rate)
            total_qty = _q2(total_qty + row.qty)
            total_amt = _q2(total_amt + amt)
            created_lines.append(
                PurchaseOrderLine(
                    line_id=tx.generate_id(PurchaseOrderLine),
                    po_id=resolved_id,
                    product_id=row.product_id,
                    qty=row.qty,
                    received_qty=Decimal("0.00"),
                    unit_price=rate,
                    line_amount=amt,
                    remark=row.remark,
                )
            )
        tx.add(
            PurchaseOrder(
                po_id=resolved_id,
                supplier_id=supplier_id,
                warehouse_id=target_wh_id,
                deposit_amount=Decimal("0.00"),
                source_sales_order_id=so_id,
                total_qty=total_qty,
                received_qty=Decimal("0.00"),
                total_amount=total_amt,
                received_amount=Decimal("0.00"),
                remark=remark.strip() or f"以销定购，关联销售单 {so_id}",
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
            note=f"已按销售单 {so_id} 缺口生成以销定购采购草稿",
        )

    @op(readonly=False, roles=("WarehouseKeeper", "ProcurementSpecialist", "OperationsManager", "admin"))
    def create_purchase_stock_doc(
        self,
        tx: TxContext,
        *,
        purchase_doc_type: Annotated[PurchaseDocTypeLiteral, field(description="采购单据类型")],
        supplier_id: Annotated[Ref.where(Partner, status="active"), field(description="供应商")],
        warehouse_id: Annotated[Ref.where(Warehouse, status="active"), field(description="出入库仓库")],
        po_id: Annotated[Optional[Ref[PurchaseOrder]], field(default=None, description="关联采购订单（采购入库可选）")] = None,
        lines: Annotated[list[PurchaseLineInput], field(description="出入库商品明细行")],
        remark: Annotated[str, field(default="", description="备注说明")] = "",
        purchase_doc_id: Annotated[str, field(default="", description="采购出入库单号（留空自动生成）")] = "",
    ) -> StockDocCreatedResult:
        """创建采购入库单或采购退货单草稿：支持关联采购订单收货或独立采购退货，采购单价留空时自动按商品参考采购成本计价。"""
        if purchase_doc_type not in ("purchase_in", "purchase_return"):
            raise InvariantError("采购出入库单类型必须为采购入库或采购退货", code="INVALID_STOCK_DOC_TYPE")
        supplier = tx.require(Partner, supplier_id)
        if supplier.status != "active" or supplier.partner_type not in ("supplier", "both"):
            raise InvariantError(f"供应商「{supplier.name}」当前不可用", code="SUPPLIER_UNAVAILABLE")
        warehouse = tx.require(Warehouse, warehouse_id)
        if warehouse.status != "active":
            raise InvariantError(f"仓库「{warehouse.name}」已停用", code="WAREHOUSE_UNAVAILABLE")
        if not lines:
            raise InvariantError("采购出入库单至少需要一条商品明细", code="STOCK_DOC_NO_LINES")
        clean_po = _clean_opt_ref(po_id)
        if clean_po:
            if purchase_doc_type != "purchase_in":
                raise InvariantError("仅采购入库单可关联采购订单推进收货进度", code="RETURN_CANNOT_LINK_PO")
            po = tx.require(PurchaseOrder, clean_po)
            if po.status not in ("approved", "partially_received"):
                raise InvariantError("关联采购订单当前状态不允许入库", code="PO_NOT_RECEIVABLE")
            if po.supplier_id != supplier_id:
                raise InvariantError("采购入库单供应商与关联采购订单不一致", code="PO_SUPPLIER_MISMATCH")

        resolved_id = purchase_doc_id.strip() or tx.generate_id(PurchaseStockDoc)
        total_qty = Decimal("0.00")
        total_amt = Decimal("0.00")
        created_lines: list[PurchaseStockLine] = []
        for row in lines:
            product = tx.require(Product, row.product_id)
            if product.status != "active":
                raise InvariantError(f"商品「{product.name}」已停用", code="PRODUCT_UNAVAILABLE")
            qty = _q2(row.qty)
            if qty <= Decimal("0.00"):
                raise InvariantError("数量必须大于零", code="INVALID_LINE_VALUE")
            price = _resolve_purchase_rate(product, row.buy_rate)
            amt = _q2(qty * price)
            total_qty = _q2(total_qty + qty)
            total_amt = _q2(total_amt + amt)
            created_lines.append(
                PurchaseStockLine(
                    line_id=tx.generate_id(PurchaseStockLine),
                    purchase_doc_id=resolved_id,
                    product_id=row.product_id,
                    qty=qty,
                    unit_price=price,
                    line_amount=amt,
                    remark=row.remark.strip(),
                )
            )

        tx.add(
            PurchaseStockDoc(
                purchase_doc_id=resolved_id,
                purchase_doc_type=purchase_doc_type,
                supplier_id=supplier_id,
                warehouse_id=warehouse_id,
                po_id=clean_po,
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
            doc_type=purchase_doc_type,
            status="draft",
            total_qty=str(total_qty),
            total_amount=str(total_amt),
            line_count=len(created_lines),
        )


@m_proc.invariant(code="LARGE_PURCHASE_APPROVAL_REQUIRED")
def check_purchase_approval_threshold(tx: ReadContext) -> None:
    """合计金额达到或超过 5,000 元的采购订单进入已审核及后续状态前必须具备审批意见。"""
    for po in tx.query(PurchaseOrder):
        if (
            po.status in ("approved", "partially_received", "completed", "force_closed")
            and _q2(po.total_amount) >= PURCHASE_APPROVAL_THRESHOLD
            and not po.approval_comment.strip()
        ):
            raise InvariantError(
                f"大额采购订单 {po.po_id}（{po.total_amount} 元）缺少外部审批意见，违反审批红线",
                code="LARGE_PURCHASE_APPROVAL_REQUIRED",
            )
