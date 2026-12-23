"""仓储调拨模块（warehouse）。

纯业务建模：承载跨仓库商品原子调拨与安全反审核，零外部单号与同步技术字段。
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, ClassVar

from openontology import Entity, InvariantError, Ref, Service, TxContext, action, field, op

from ._onto import TransferCreatedResult, _q2, m_wh
from .master_data import Product, Warehouse, _adjust_stock


@m_wh.entity(kind="document")
class StockTransferDoc(Entity):
    """仓间调拨单：在两个不同仓库之间原子调拨商品库存，支持安全反审核回滚。"""

    transfer_id: str = field(primary_key=True, auto_generate=True, id_prefix="TRF-{YYYY}-", description="调拨单号")
    from_warehouse_id: Ref[Warehouse] = field(index=True, description="调出仓库")
    to_warehouse_id: Ref[Warehouse] = field(index=True, description="调入仓库")
    product_id: Ref[Product] = field(index=True, description="调拨商品")
    qty: Decimal = field(description="调拨数量")
    remark: str = field(default="", description="调拨备注")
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
        """审核仓间调拨单：校验调出与调入仓库不同且调出仓库存充足，原子扣减调出仓并增加调入仓库存。"""
        if self.status != "draft":
            raise InvariantError("仅草稿状态的调拨单允许审核", code="TRANSFER_NOT_DRAFT")
        if self.from_warehouse_id == self.to_warehouse_id:
            raise InvariantError("调出仓库与调入仓库不能相同", code="SAME_WAREHOUSE_TRANSFER")
        from_wh = tx.require(Warehouse, self.from_warehouse_id)
        to_wh = tx.require(Warehouse, self.to_warehouse_id)
        product = tx.require(Product, self.product_id)
        if from_wh.status != "active" or to_wh.status != "active":
            raise InvariantError("调出仓库或调入仓库已停用，禁止调拨", code="WAREHOUSE_UNAVAILABLE")
        if product.status != "active":
            raise InvariantError(f"商品「{product.name}」已停用，禁止调拨", code="PRODUCT_UNAVAILABLE")
        qty = _q2(self.qty)
        if qty <= Decimal("0.00"):
            raise InvariantError("调拨数量必须大于零", code="INVALID_TRANSFER_QTY")

        from_stock = _adjust_stock(
            tx,
            warehouse_id=self.from_warehouse_id,
            product_id=self.product_id,
            delta_qty=-qty,
            negative_error_code="INSUFFICIENT_STOCK",
            negative_error_prefix="调出仓库库存不足",
        )
        _adjust_stock(
            tx,
            warehouse_id=self.to_warehouse_id,
            product_id=self.product_id,
            delta_qty=qty,
            unit_cost=from_stock.ref_unit_cost,
        )
        self.status = "audited"
        self.audited_at = tx.now

    @action(roles=("WarehouseKeeper", "OperationsManager", "admin"), requires_confirm=True)
    def unaudit(self, tx: TxContext) -> None:
        """反审核仓间调拨单：校验调入仓库存充足后原子回滚至调出仓库。"""
        if self.status != "audited":
            raise InvariantError("仅已审核的调拨单允许反审核", code="TRANSFER_NOT_AUDITED")
        qty = _q2(self.qty)
        _adjust_stock(
            tx,
            warehouse_id=self.to_warehouse_id,
            product_id=self.product_id,
            delta_qty=-qty,
            negative_error_code="UNAUDIT_NEGATIVE_STOCK",
            negative_error_prefix="反审核调拨将导致调入仓库库存变负",
        )
        _adjust_stock(
            tx,
            warehouse_id=self.from_warehouse_id,
            product_id=self.product_id,
            delta_qty=qty,
        )
        self.status = "draft"
        self.audited_at = None

    @action(roles=("WarehouseKeeper", "OperationsManager", "admin"), requires_confirm=True)
    def cancel(
        self,
        tx: TxContext,
        *,
        reason: Annotated[str, field(description="作废原因")],
    ) -> None:
        """作废仓间调拨单：仅草稿态调拨单允许作废。"""
        if self.status != "draft":
            raise InvariantError("仅草稿状态的调拨单允许作废，已审核单据请先反审核", code="TRANSFER_CANNOT_CANCEL")
        clean = reason.strip()
        if not clean:
            raise InvariantError("作废单据必须填写原因", code="CANCEL_REASON_REQUIRED")
        self.status = "cancelled"
        self.remark = f"{self.remark}；作废：{clean}".strip("；")


@m_wh.service
class WarehouseService(Service):
    """仓储作业服务：处理仓间调拨制单。"""

    @op(readonly=False, roles=("WarehouseKeeper", "OperationsManager", "admin"))
    def create_stock_transfer(
        self,
        tx: TxContext,
        *,
        from_warehouse_id: Annotated[Ref.where(Warehouse, status="active"), field(description="调出仓库")],
        to_warehouse_id: Annotated[Ref.where(Warehouse, status="active"), field(description="调入仓库")],
        product_id: Annotated[Ref.where(Product, status="active"), field(description="调拨商品")],
        qty: Annotated[Decimal, field(description="调拨数量")],
        remark: Annotated[str, field(default="", description="调拨备注")] = "",
        transfer_id: Annotated[str, field(default="", description="调拨单号（留空自动生成）")] = "",
    ) -> TransferCreatedResult:
        """创建仓间调拨单草稿：校验调出仓与调入仓不得相同、仓库商品启用且数量大于零。"""
        if from_warehouse_id == to_warehouse_id:
            raise InvariantError("调出仓库与调入仓库不能相同", code="SAME_WAREHOUSE_TRANSFER")
        from_wh = tx.require(Warehouse, from_warehouse_id)
        to_wh = tx.require(Warehouse, to_warehouse_id)
        product = tx.require(Product, product_id)
        if from_wh.status != "active" or to_wh.status != "active":
            raise InvariantError("调出仓库或调入仓库已停用", code="WAREHOUSE_UNAVAILABLE")
        if product.status != "active":
            raise InvariantError(f"商品「{product.name}」已停用", code="PRODUCT_UNAVAILABLE")
        norm_qty = _q2(qty)
        if norm_qty <= Decimal("0.00"):
            raise InvariantError("调拨数量必须大于零", code="INVALID_TRANSFER_QTY")

        resolved_id = transfer_id.strip() or tx.generate_id(StockTransferDoc)
        tx.add(
            StockTransferDoc(
                transfer_id=resolved_id,
                from_warehouse_id=from_warehouse_id,
                to_warehouse_id=to_warehouse_id,
                product_id=product_id,
                qty=norm_qty,
                remark=remark.strip(),
                created_at=tx.now,
                status="draft",
            )
        )
        return TransferCreatedResult(
            transfer_id=resolved_id,
            status="draft",
            qty=str(norm_qty),
        )
