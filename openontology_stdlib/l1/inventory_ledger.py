"""OpenOntology Standard Library — L1 Inventory & Custody Conservation Pack (``inventory_ledger``).

Extends ``party_catalog`` monotonically. Provides:
* ``SiteStockBalance``   -- Real-time per-warehouse conserved stock ledger (non-negative & reserved <= on_hand)
* ``StockMovementDoc``   -- Governed inbound/outbound/transfer/adjustment document with safe posting & reversal
* ``CustodyHandoffOrder``-- Cross-organization custody handoff implementing ``CustodyCarrierProtocol``
"""

from __future__ import annotations

from decimal import Decimal
from typing import ClassVar

from openontology import (
    Entity,
    InvariantError,
    Ontology,
    ReadContext,
    Ref,
    Role,
    Service,
    TxContext,
    WorkItem,
    action,
    field,
    op,
    sop,
)
from openontology.patterns import bind_non_negative_ledger_invariant
from openontology.protocols import CustodyCarrierProtocol, CustodyDisputeAgent, CustodyHandoffDTO
from .party_catalog import CatalogItem, StorageSite, party_catalog

inventory_ledger = Ontology(
    "std_inventory_ledger",
    description="标准库存与保管台账：多仓实物守恒、入出库调拨过账反审及跨企业物流交接",
    extends=(party_catalog,),
)

mod_inv = inventory_ledger.module(
    "inventory",
    label="库存与保管台账",
    description="分仓实时库存守恒台账、入出库调拨单据与跨组织物理保管交接",
)

_MOVE_TYPES = ("inbound", "outbound", "transfer", "adjustment", "red_reversal")


def _stock_key(site_id: str, sku_code: str) -> str:
    return f"{site_id}::{sku_code}"


def _get_or_init_stock(tx: TxContext, site_id: str, sku_code: str) -> "SiteStockBalance":
    key = _stock_key(site_id, sku_code)
    bal = tx.get(SiteStockBalance, key)
    if bal is None:
        bal = SiteStockBalance(stock_key=key, site_id=site_id, sku_code=sku_code, on_hand_qty=Decimal("0"), reserved_qty=Decimal("0"))
        tx.add(bal)
    return bal


@mod_inv.entity(kind="ledger")
class SiteStockBalance(Entity):
    """分仓库存守恒台账：按仓库与商品维度维护现存量与预占量。"""

    stock_key: str = field(primary_key=True, description="库位商品主键")
    site_id: Ref[StorageSite] = field(index=True, description="所属仓库")
    sku_code: Ref[CatalogItem] = field(index=True, description="商品编码")
    on_hand_qty: Decimal = field(default=Decimal("0"), description="现有库存数量")
    reserved_qty: Decimal = field(default=Decimal("0"), description="锁定预占数量")


@mod_inv.entity(kind="document")
class StockMovementDoc(Entity):
    """库存变动单：统一治理入库、出库、仓间调拨与盘点调整的过账及安全冲销。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "draft": ("posted", "cancelled"),
        "posted": ("reversed",),
        "reversed": (),
        "cancelled": (),
    }

    move_id: str = field(primary_key=True, description="库存单号")
    move_type: str = field(index=True, description="变动类型")
    source_site_id: str = field(default="", description="调出或出库仓库")
    target_site_id: str = field(default="", description="调入或入库仓库")
    sku_code: Ref[CatalogItem] = field(index=True, description="商品编码")
    qty: Decimal = field(description="变动数量")
    ref_doc_no: str = field(default="", description="来源业务单号")
    source_doc_id: str = field(default="", index=True, description="红字冲销关联原单号")
    remark: str = field(default="", description="备注说明")
    status: str = field(default="draft", index=True, description="单据状态")

    @action(roles=("WarehouseOperator", "admin"), description="审核过账库存变动单并更新实时库存")
    def post(self, tx: TxContext) -> None:
        if self.status != "draft":
            raise InvariantError(f"库存单 {self.move_id} 仅草稿状态可过账", code="MOVE_NOT_DRAFT")
        item = tx.require(CatalogItem, self.sku_code)
        if item.status != "active":
            raise InvariantError(f"商品 {self.sku_code} 已停用，禁止库存过账", code="SKU_INACTIVE")
        if self.move_type == "inbound":
            site = tx.require(StorageSite, self.target_site_id)
            if site.status != "active":
                raise InvariantError(f"入库仓库 {self.target_site_id} 已停用", code="SITE_INACTIVE")
            bal = _get_or_init_stock(tx, self.target_site_id, self.sku_code)
            bal.on_hand_qty = bal.on_hand_qty + self.qty
        elif self.move_type == "outbound":
            site = tx.require(StorageSite, self.source_site_id)
            if site.status != "active":
                raise InvariantError(f"出库仓库 {self.source_site_id} 已停用", code="SITE_INACTIVE")
            bal = _get_or_init_stock(tx, self.source_site_id, self.sku_code)
            bal.on_hand_qty = bal.on_hand_qty - self.qty
        elif self.move_type == "transfer":
            if self.source_site_id == self.target_site_id:
                raise InvariantError("调出仓库与调入仓库不得相同", code="SAME_TRANSFER_SITE")
            s_from = tx.require(StorageSite, self.source_site_id)
            s_to = tx.require(StorageSite, self.target_site_id)
            if s_from.status != "active" or s_to.status != "active":
                raise InvariantError("调拨双方仓库均须处于启用状态", code="SITE_INACTIVE")
            bal_from = _get_or_init_stock(tx, self.source_site_id, self.sku_code)
            bal_to = _get_or_init_stock(tx, self.target_site_id, self.sku_code)
            bal_from.on_hand_qty = bal_from.on_hand_qty - self.qty
            bal_to.on_hand_qty = bal_to.on_hand_qty + self.qty
        elif self.move_type == "adjustment":
            site = tx.require(StorageSite, self.target_site_id)
            if site.status != "active":
                raise InvariantError(f"盘点仓库 {self.target_site_id} 已停用", code="SITE_INACTIVE")
            bal = _get_or_init_stock(tx, self.target_site_id, self.sku_code)
            bal.on_hand_qty = bal.on_hand_qty + self.qty
        elif self.move_type == "red_reversal":
            raise InvariantError("红字冲销单须通过原单 reverse 动作自动生成过账，禁止手工重复过账", code="RED_REVERSAL_MANUAL_POST_FORBIDDEN")
        self.status = "posted"

    @action(roles=("WarehouseOperator", "admin"), description="红字冲销已过账库存变动单并生成独立红字审计凭证")
    def reverse(self, tx: TxContext, reason: str = "") -> str:
        if self.status != "posted":
            raise InvariantError(f"库存单 {self.move_id} 仅已过账状态可冲销", code="MOVE_NOT_POSTED")
        if self.move_type == "red_reversal":
            raise InvariantError("红字冲销凭证本身禁止再次冲销", code="RED_REVERSAL_CANNOT_REVERSE")
        if self.move_type == "inbound":
            bal = _get_or_init_stock(tx, self.target_site_id, self.sku_code)
            bal.on_hand_qty = bal.on_hand_qty - self.qty
        elif self.move_type == "outbound":
            bal = _get_or_init_stock(tx, self.source_site_id, self.sku_code)
            bal.on_hand_qty = bal.on_hand_qty + self.qty
        elif self.move_type == "transfer":
            bal_from = _get_or_init_stock(tx, self.source_site_id, self.sku_code)
            bal_to = _get_or_init_stock(tx, self.target_site_id, self.sku_code)
            bal_to.on_hand_qty = bal_to.on_hand_qty - self.qty
            bal_from.on_hand_qty = bal_from.on_hand_qty + self.qty
        elif self.move_type == "adjustment":
            bal = _get_or_init_stock(tx, self.target_site_id, self.sku_code)
            bal.on_hand_qty = bal.on_hand_qty - self.qty
        if reason:
            self.remark = f"{self.remark} [冲销:{reason}]".strip()
        self.status = "reversed"
        rev_id = f"REV-{self.move_id}"
        tx.add(
            StockMovementDoc(
                move_id=rev_id,
                move_type="red_reversal",
                source_site_id=self.source_site_id,
                target_site_id=self.target_site_id,
                sku_code=self.sku_code,
                qty=self.qty,
                ref_doc_no=self.ref_doc_no,
                source_doc_id=self.move_id,
                remark=f"红字冲销原单 {self.move_id}" + (f": {reason}" if reason else ""),
                status="posted",
            )
        )
        return rev_id

    @action(roles=("WarehouseOperator", "admin"), description="作废草稿库存变动单")
    def cancel(self, reason: str = "") -> None:
        if self.status != "draft":
            raise InvariantError(f"库存单 {self.move_id} 仅草稿状态可作废", code="MOVE_NOT_DRAFT")
        if reason:
            self.remark = f"{self.remark} [作废:{reason}]".strip()
        self.status = "cancelled"


@mod_inv.entity
class CustodyDisputeWorkItem(WorkItem):
    """在途货损核验与理赔调查待办：发生破损签收时自动派发至物流理赔协同窗口。"""

    handoff_ref: str = field(index=True, description="关联交接运单号")


@mod_inv.entity(kind="document")
class CustodyHandoffOrder(Entity):
    """跨组织物理保管交接单：追踪承运在途、签收交付、签收人与在途货损证明。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "in_transit": ("delivered",),
        "delivered": (),
    }

    handoff_ref: str = field(primary_key=True, description="交接运单号")
    commitment_ref: str = field(index=True, description="关联商业承诺号")
    asset_ref: str = field(index=True, description="商品或批次编号")
    from_org: str = field(description="发货机构")
    to_org: str = field(description="收货机构")
    custodian_org: str = field(description="当前物理保管方")
    dispatched_qty: Decimal = field(description="发运数量")
    delivered_qty: Decimal = field(default=Decimal("0"), description="完好签收数量")
    damaged_qty: Decimal = field(default=Decimal("0"), description="在途货损数量")
    damage_reason: str = field(default="", description="货损原因说明")
    signed_by: str = field(default="", description="签收经办人")
    loss_proof_ref: str = field(default="", description="货损证明或现场影像凭证号")
    status: str = field(default="in_transit", index=True, description="交接状态")

    @action(roles=("WarehouseOperator", "admin"), description="登记交接签收人与在途货损影像凭证号")
    def attach_delivery_proof(self, signed_by: str, loss_proof_ref: str = "") -> None:
        if not signed_by.strip():
            raise InvariantError("签收经办人不可为空", code="EMPTY_SIGNED_BY")
        if self.damaged_qty > Decimal("0") and not loss_proof_ref.strip():
            raise InvariantError("存在在途货损时必须登记货损证明或影像凭证号", code="MISSING_LOSS_PROOF_REF")
        self.signed_by = signed_by.strip()
        self.loss_proof_ref = loss_proof_ref.strip()


@mod_inv.invariant(
    code="STD_SITE_STOCK_CONSERVATION",
    description="分仓库存守恒红线：现存量与预占量均不可为负，且预占量不得超过现存量",
)
def inv_site_stock_conservation(ctx: ReadContext) -> None:
    for row in ctx.query(SiteStockBalance):
        if row.on_hand_qty < Decimal("0") or row.reserved_qty < Decimal("0"):
            raise InvariantError(
                f"分仓库存 {row.stock_key} 违反非负守恒红线 (on_hand={row.on_hand_qty}, reserved={row.reserved_qty})",
                code="SITE_STOCK_NEGATIVE",
            )
        if row.reserved_qty > row.on_hand_qty:
            raise InvariantError(
                f"分仓库存 {row.stock_key} 预占量 ({row.reserved_qty}) 超过现存量 ({row.on_hand_qty})",
                code="SITE_STOCK_RESERVED_EXCEEDS_ON_HAND",
            )


@mod_inv.service
class InventoryControlService(Service):
    """仓配库存控制服务：制单入库、出库、仓间调拨与盘点校准。"""

    @op(roles=("WarehouseOperator", "admin"), description="创建库存入出库或调拨草稿单")
    def create_movement(
        self,
        tx: TxContext,
        move_id: str,
        move_type: str,
        sku_code: Ref[CatalogItem],
        qty: Decimal,
        source_site_id: str = "",
        target_site_id: str = "",
        ref_doc_no: str = "",
        remark: str = "",
    ) -> str:
        if move_type not in _MOVE_TYPES:
            raise InvariantError(f"不支持的库存变动类型: {move_type!r}", code="INVALID_MOVE_TYPE")
        if move_type == "red_reversal":
            raise InvariantError("红字冲销单须通过原单 reverse 动作自动生成", code="RED_REVERSAL_MANUAL_CREATE_FORBIDDEN")
        if move_type != "adjustment" and qty <= Decimal("0"):
            raise InvariantError("入库、出库及调拨数量必须大于零", code="NON_POSITIVE_QTY")
        if move_type == "adjustment" and qty == Decimal("0"):
            raise InvariantError("盘点调整数量不可为零", code="ZERO_ADJUSTMENT")
        if move_type in ("inbound", "adjustment") and not target_site_id:
            raise InvariantError("入库或盘点单必须指定目标仓库", code="MISSING_TARGET_SITE")
        if move_type == "outbound" and not source_site_id:
            raise InvariantError("出库单必须指定出库仓库", code="MISSING_SOURCE_SITE")
        if move_type == "transfer" and (not source_site_id or not target_site_id):
            raise InvariantError("调拨单必须同时指定调出与调入仓库", code="MISSING_TRANSFER_SITES")
        tx.require(CatalogItem, sku_code)
        tx.add(
            StockMovementDoc(
                move_id=move_id,
                move_type=move_type,
                source_site_id=source_site_id,
                target_site_id=target_site_id,
                sku_code=sku_code,
                qty=qty,
                ref_doc_no=ref_doc_no,
                remark=remark,
                status="draft",
            )
        )
        return move_id


@mod_inv.service
class StdCustodyService(Service, CustodyCarrierProtocol):
    """标准跨组织保管交接公开服务（实现 proto-custody@1.0.0）。"""

    @op(description="接收外部托运并登记在途物理保管权")
    def accept_custody(
        self,
        tx: TxContext,
        handoff_ref: str,
        commitment_ref: str,
        from_org: str,
        to_org: str,
        asset_ref: str,
        qty: Decimal,
    ) -> CustodyHandoffDTO:
        existing = tx.get(CustodyHandoffOrder, handoff_ref)
        if existing is not None:
            return CustodyHandoffDTO(**{k: getattr(existing, k) for k in CustodyHandoffDTO.model_fields})
        if qty <= Decimal("0"):
            raise InvariantError("托运数量必须大于零", code="INVALID_CUSTODY_QTY")
        rec = CustodyHandoffOrder(
            handoff_ref=handoff_ref,
            commitment_ref=commitment_ref,
            asset_ref=asset_ref,
            from_org=from_org,
            to_org=to_org,
            custodian_org="carrier",
            dispatched_qty=qty,
            status="in_transit",
        )
        tx.add(rec)
        return CustodyHandoffDTO(**{k: getattr(rec, k) for k in CustodyHandoffDTO.model_fields})

    @op(description="完成签收交割并记录实收及在途货损证明（存在货损时强制校验原因并派发核验待办）")
    def complete_handoff(
        self,
        tx: TxContext,
        handoff_ref: str,
        damaged_qty: Decimal = Decimal("0"),
        damage_reason: str = "",
    ) -> CustodyHandoffDTO:
        rec = tx.require(CustodyHandoffOrder, handoff_ref)
        if rec.status == "delivered":
            return CustodyHandoffDTO(**{k: getattr(rec, k) for k in CustodyHandoffDTO.model_fields})
        if damaged_qty < Decimal("0") or damaged_qty > rec.dispatched_qty:
            raise InvariantError("在途货损数量超出合理范围", code="INVALID_DAMAGED_QTY")
        if damaged_qty > Decimal("0") and not damage_reason.strip():
            raise InvariantError(
                f"交接单 {handoff_ref} 申报在途货损 ({damaged_qty}) 必须提供明确货损原因或证明说明",
                code="MISSING_DAMAGE_PROOF",
            )
        rec.damaged_qty = damaged_qty
        rec.delivered_qty = rec.dispatched_qty - damaged_qty
        rec.damage_reason = damage_reason.strip()
        rec.custodian_org = rec.to_org
        rec.status = "delivered"
        if damaged_qty > Decimal("0"):
            tx.add(
                CustodyDisputeWorkItem(
                    item_id=f"WI-LOSS-{handoff_ref}",
                    handoff_ref=handoff_ref,
                    from_role="WarehouseOperator",
                    reply_role="WarehouseOperator",
                    to_target="CustodyServiceDesk",
                    operation="resolve_loss_claim",
                    summary=f"【在途货损核验】运单 {handoff_ref} 破损 {damaged_qty}（{rec.damage_reason}）",
                    payload={
                        "handoff_ref": handoff_ref,
                        "damaged_qty": str(damaged_qty),
                        "damage_reason": rec.damage_reason,
                    },
                )
            )
        return CustodyHandoffDTO(**{k: getattr(rec, k) for k in CustodyHandoffDTO.model_fields})

    @op(readonly=True, description="查询交接运单实时状态")
    def get_custody_status(self, tx: ReadContext, handoff_ref: str) -> CustodyHandoffDTO:
        rec = tx.require(CustodyHandoffOrder, handoff_ref)
        return CustodyHandoffDTO(**{k: getattr(rec, k) for k in CustodyHandoffDTO.model_fields})


@mod_inv.role
class WarehouseOperator(Role):
    """仓储管理员：负责入出库、调拨、盘点过账及异常冲销。"""

    allowed_actions = (
        InventoryControlService.create_movement,
        StockMovementDoc.post,
        StockMovementDoc.reverse,
        StockMovementDoc.cancel,
        CustodyHandoffOrder.attach_delivery_proof,
    )
    can_delegate_to = ("CustodyServiceDesk",)

    @sop(trigger="收到入库、出库、仓间调拨或库存盘点任务")
    def execute_stock_movement(self) -> str:
        """核对仓库启用状态与现存量后制单过账；若需更正则走红字冲销保持台账守恒。"""
        return "核对现存量后过账，异常更正走红字冲销。"


@mod_inv.role
class CustodyServiceDesk(Role, CustodyDisputeAgent):
    """公开物流理赔协同窗口（实现 proto-custody@1.0.0 A2A 技能）。"""

    public = True
    allowed_actions = ()

    @sop(trigger="收到合作方发起的在途货损核验与理赔协同请求")
    def resolve_loss_claim(self) -> str:
        """核对交接运单的发运量、签收量与货损证明后给出明确理赔答复。"""
        return "核对交接运单与货损证明后给出理赔协同结论。"


inventory_ledger.flow(
    "inventory_flow",
    title="库存入出库与调拨主流程",
    description="制单入出库或仓间调拨、审核过账更新分仓守恒台账及红字安全冲销闭环",
    entities=(StockMovementDoc, CustodyHandoffOrder),
    work_items=(CustodyDisputeWorkItem,),
    roles=(WarehouseOperator,),
)

__all__ = [
    "inventory_ledger",
    "SiteStockBalance",
    "StockMovementDoc",
    "CustodyDisputeWorkItem",
    "CustodyHandoffOrder",
    "InventoryControlService",
    "StdCustodyService",
    "WarehouseOperator",
    "CustodyServiceDesk",
]
