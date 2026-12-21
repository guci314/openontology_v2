"""企业采销与库存治理（纯 PIM 领域模型）。

严守 OpenOntology v4 两层分离原则：
- 100% 厂商无关、零 SQLAlchemy、零 HTTP/IO、零运行时依赖；
- 所有外部 ERP（如华夏 ERP、Odoo 等）均通过抽象的 ``LegacyErpApi`` 契约与外周适配器接入。
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Annotated, Any, ClassVar

from pydantic import Field

from openontology import (
    Actor,
    AgentInterface,
    Entity,
    InvariantError,
    Ontology,
    ReadContext,
    Ref,
    Role,
    Service,
    ServiceInterface,
    TxContext,
    Value,
    WorkItem,
    action,
    field,
    op,
    skill,
    sop,
)

procurement = Ontology(
    "erp_procurement",
    description="企业采购与库存协同",
)

APPROVAL_THRESHOLD = Decimal("5000.00")
_TWO_DP = Decimal("0.01")
_APPROVER_ORGAN = "ApprovalMailboxOrgan"
_ERP_TARGET = "LegacyErpApi"


def _q2(val: Decimal | str | int | float) -> Decimal:
    return Decimal(str(val)).quantize(_TWO_DP, rounding=ROUND_HALF_UP)


# =====================================================================
# 1. 值对象（Value Objects）
# =====================================================================
class PurchaseLineInput(Value):
    """采购订单明细入参。"""

    sku_id: Ref["ProductSku"] = Field(description="商品")
    qty: Decimal = Field(gt=Decimal("0"), description="采购数量")
    unit_price: Decimal = Field(gt=Decimal("0"), description="含税单价（元）")
    remark: str = Field(default="", description="明细备注")


class PurchaseApprovalReceipt(Value):
    """采购总监审批回执结构。"""

    approved: bool = Field(description="是否同意采购")
    comment: str = Field(min_length=2, description="审批意见")


class LiveStockItem(Value):
    """实时商品库存明细项。"""

    barcode: str = Field(description="商品条码")
    product_name: str = Field(description="商品名称")
    unit: str = Field(description="计量单位")
    stock: str = Field(description="全仓总库存")
    purchase_price: str = Field(description="采购参考价（元）")


class LiveStockResult(Value):
    """ERP 实时库存查询结果。"""

    query_scope: str = Field(description="库存统计口径")
    total_skus: int = Field(description="命中商品数")
    items: list[LiveStockItem] = Field(description="实时库存明细")


class AccountItem(Value):
    """ERP 资金结算账户项。"""

    account_id: str = Field(description="账户编号")
    name: str = Field(description="账户名称")
    current_amount: str = Field(description="当前余额（元）")
    enabled: bool = Field(description="是否启用")


class AccountSummaryResult(Value):
    """ERP 资金账户查询结果。"""

    account_count: int = Field(description="资金账户数")
    accounts: list[AccountItem] = Field(description="资金结算账户明细")


class ProcurementSummaryResult(Value):
    """本地采销总览统计结果。"""

    supplier_count: int = Field(description="供应商数量")
    warehouse_count: int = Field(description="仓库数量")
    sku_count: int = Field(description="商品数量")
    po_count: int = Field(description="采购单总数")
    synced_po_count: int = Field(description="已落单至 ERP 数")


class PurchaseOrderCreatedResult(Value):
    """新建采购单回执。"""

    po_id: str = Field(description="采购单号")
    total_amount: str = Field(description="采购总额（元）")
    line_count: int = Field(description="明细行数")
    status: str = Field(description="单据状态")


class MasterDataSyncTriggeredResult(Value):
    """主数据同步执行结果。"""

    sync_status: str = Field(description="同步状态")
    tip: str = Field(description="后续提示")


# =====================================================================
# 2. 外部系统契约（ServiceInterface）与外周协作者（AgentInterface）
# =====================================================================
class LegacyErpApi(ServiceInterface):
    """企业进销存 ERP 外部系统接口（纯业务契约，厂商无关）。"""

    @op(readonly=True, description="查询 ERP 实时库存：按全仓汇总口径直查外部 ERP 商品库存快照")
    def query_live_stock(self, barcode: Annotated[str, Field(default="", description="商品条码（留空查全部）")] = "") -> LiveStockResult: ...

    @op(readonly=True, description="查询 ERP 资金账户：直查外部 ERP 资金结算账户与当前余额")
    def query_accounts(self) -> AccountSummaryResult: ...

    @op(readonly=False, description="创建 ERP 采购订单：向外部 ERP 推送并审核正式采购订单")
    def create_purchase_order(
        self,
        po_id: str,
        supplier_id: str,
        warehouse_id: str,
        total_amount: str,
        lines: list[dict[str, Any]],
        remark: str = "",
        idempotency_key: str = "",
    ) -> dict[str, Any]: ...

    @op(readonly=False, description="同步供应商联系人：向外部 ERP 写回供应商联系人或备注变更")
    def sync_supplier_patch(
        self,
        supplier_id: str,
        contact_name: str,
        description: str = "",
    ) -> dict[str, Any]: ...

    @op(readonly=False, description="刷新 ERP 主数据：从外部 ERP 拉取最新供应商、仓库与商品档案")
    def sync_master_data(self) -> dict[str, Any]: ...


class ApprovalMailboxOrgan(AgentInterface):
    """采购总监审批终端（外部协同收件箱，对内部本体无知）。"""

    @skill()
    def review_purchase_order(self, summary: str, payload: dict[str, Any]) -> dict[str, Any]:
        """审批超额采购订单并返回结构化意见。"""
        ...


procurement.use(LegacyErpApi)
procurement.use(ApprovalMailboxOrgan, trust="organ")


# =====================================================================
# 3. 核心业务对象（Entities）与协作待办（WorkItem）
# =====================================================================
@procurement.entity
class Supplier(Entity):
    """供应商档案：承接外部 ERP 同步的合格供应商主数据与脱敏联络/收款信息。"""

    supplier_id: str = field(primary_key=True, auto_generate=True, id_prefix="SUP-", description="供应商编号")
    supplier_name: str = field(description="供应商名称")
    contact_name: str = field(default="", description="联系人")
    mobile: str = field(default="", masked=True, description="联系电话")
    bank_account: str = field(default="", masked=True, description="对公银行账号")
    tax_id: str = field(default="", description="纳税人识别号")
    payable_balance: Decimal = field(default=Decimal("0.00"), description="应付欠款（元）")
    description: str = field(default="", description="备注说明")
    status: str = field(
        default="active",
        choices=("active", "suspended", "archived"),
        choice_labels={"active": "合作中", "suspended": "已停用", "archived": "已归档"},
        description="合作状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "active": ("suspended", "archived"),
        "suspended": ("active", "archived"),
        "archived": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "active": "合作中",
        "suspended": "已停用",
        "archived": "已归档",
    }

    @action(roles=("BuyerRole", "ProcurementAdminRole", "admin"))
    def update_contact(
        self,
        tx: TxContext,
        *,
        contact_name: Annotated[str, Field(description="联系人姓名")],
        description: Annotated[str, Field(default="", description="备注说明")] = "",
    ) -> None:
        """更新联系人并同步写回 ERP：修改供应商联系人与备注，提交后自动同步至外部 ERP。"""
        clean_contact = contact_name.strip()
        if not clean_contact:
            raise InvariantError("联系人姓名不能为空", code="EMPTY_CONTACT_NAME")
        self.contact_name = clean_contact
        self.description = description.strip()
        tx.emit_service_call(
            LegacyErpApi,
            "sync_supplier_patch",
            params={
                "supplier_id": self.supplier_id,
                "contact_name": self.contact_name,
                "description": self.description,
            },
            idempotency_key=f"sup-patch:{self.supplier_id}:{self.contact_name}:{self.description}",
            dead_letter_role="ProcurementAdminRole",
        )

    @action(roles=("ProcurementAdminRole", "admin"), requires_confirm=True)
    def suspend(self, tx: TxContext) -> None:
        """停用供应商：停用后禁止新建或审批通过其采购订单。"""
        if self.status != "active":
            raise InvariantError("仅合作中供应商可停用", code="SUPPLIER_NOT_ACTIVE")
        self.status = "suspended"

    @action(roles=("ProcurementAdminRole", "admin"))
    def reactivate(self, tx: TxContext) -> None:
        """恢复合作：将已停用供应商恢复为合作中。"""
        if self.status != "suspended":
            raise InvariantError("仅已停用供应商可恢复合作", code="SUPPLIER_NOT_SUSPENDED")
        self.status = "active"

    @action(roles=("ProcurementAdminRole", "admin"), requires_confirm=True)
    def archive(self, tx: TxContext) -> None:
        """归档供应商：永久停止合作并归档（不可逆终态）。"""
        if self.status == "archived":
            raise InvariantError("供应商已归档", code="SUPPLIER_ALREADY_ARCHIVED")
        self.status = "archived"


@procurement.entity
class Warehouse(Entity):
    """仓库档案：承接外部 ERP 仓库主数据。"""

    warehouse_id: str = field(primary_key=True, auto_generate=True, id_prefix="WH-", description="仓库编号")
    warehouse_name: str = field(description="仓库名称")
    address: str = field(default="", description="仓库地址")
    is_default: bool = field(default=False, description="是否默认仓库")
    remark: str = field(default="", description="备注")


@procurement.entity
class ProductSku(Entity):
    """商品主数据：承接外部 ERP 商品条码、计量单位、采购参考价与库存快照。"""

    sku_id: str = field(primary_key=True, auto_generate=True, id_prefix="SKU-", description="商品编号")
    barcode: str = field(index=True, description="商品条码")
    product_name: str = field(description="商品名称")
    unit: str = field(default="件", description="计量单位")
    spec_text: str = field(default="", description="规格属性")
    standard_purchase_price: Decimal = field(default=Decimal("0.00"), description="标准采购单价（元）")
    erp_stock_snapshot: Decimal = field(default=Decimal("0.00"), description="ERP 库存快照")


@procurement.entity
class PurchaseOrder(Entity):
    """采购订单主表：承载多行商品采购的审批治理与外部 ERP 异步落单闭环。"""

    po_id: str = field(primary_key=True, auto_generate=True, id_prefix="PO-{YYYY}-", description="采购单号")
    supplier_id: Ref[Supplier] = field(index=True, description="供应商")
    warehouse_id: Ref[Warehouse] = field(index=True, description="收货仓库")
    total_amount: Decimal = field(default=Decimal("0.00"), description="采购总金额（元）")
    remark: str = field(default="", description="采购事由与备注")
    erp_order_no: str = field(default="", index=True, description="外部 ERP 单号")
    approval_comment: str = field(default="", description="审批意见")
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc), description="创建时间")
    status: str = field(
        default="draft",
        choices=("draft", "pending_approval", "approved", "synced_to_erp", "rejected", "cancelled"),
        choice_labels={
            "draft": "草稿",
            "pending_approval": "待总监审批",
            "approved": "已批准待推单",
            "synced_to_erp": "已落单至 ERP",
            "rejected": "已驳回",
            "cancelled": "已作废",
        },
        description="单据状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "draft": ("pending_approval", "approved", "cancelled"),
        "pending_approval": ("approved", "rejected", "cancelled"),
        "approved": ("synced_to_erp", "cancelled"),
        "synced_to_erp": (),
        "rejected": ("draft", "cancelled"),
        "cancelled": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "draft": "草稿",
        "pending_approval": "待总监审批",
        "approved": "已批准待推单",
        "synced_to_erp": "已落单至 ERP",
        "rejected": "已驳回",
        "cancelled": "已作废",
    }

    @action(roles=("BuyerRole", "ProcurementAdminRole", "admin"))
    def submit(self, tx: TxContext) -> str:
        """提交采购单：不超过 5,000 元自动批准，超过 5,000 元自动派发采购总监审批。"""
        if self.status != "draft":
            raise InvariantError(f"仅草稿态采购单可提交（当前 {self.status}）", code="PO_NOT_DRAFT")
        sup = tx.require(Supplier, self.supplier_id)
        if sup.status != "active":
            raise InvariantError(f"供应商 {sup.supplier_name} 已停用，禁止提交采购单", code="SUPPLIER_SUSPENDED")
        if self.total_amount <= Decimal("0.00"):
            raise InvariantError("采购总金额必须大于 0", code="EMPTY_PO_AMOUNT")
        if self.total_amount > APPROVAL_THRESHOLD:
            self.status = "pending_approval"
            wi_id = tx.generate_id(PurchaseApprovalTask)
            tx.add(
                PurchaseApprovalTask(
                    item_id=wi_id,
                    po_id=self.po_id,
                    from_role="BuyerRole",
                    reply_role="ProcurementAdminRole",
                    to_target=_APPROVER_ORGAN,
                    operation="review_purchase_order",
                    summary=f"【超额采购审批】{self.po_id} · {sup.supplier_name} · ¥{self.total_amount}",
                    payload={
                        "po_id": self.po_id,
                        "supplier_name": sup.supplier_name,
                        "total_amount": str(self.total_amount),
                        "remark": self.remark,
                    },
                )
            )
            return wi_id
        self.status = "approved"
        self.approval_comment = "小额采购自动核准"
        return self.po_id

    @action(roles=("ProcurementAdminRole", "admin"), requires_confirm=True)
    def push_to_erp(self, tx: TxContext) -> str:
        """推送至外部 ERP 下单：将已批准采购单异步外发到外部 ERP 生成正式采购订单。"""
        if self.status != "approved":
            raise InvariantError(f"仅已批准采购单可推送至 ERP（当前 {self.status}）", code="PO_NOT_APPROVED")
        sup = tx.require(Supplier, self.supplier_id)
        if sup.status != "active":
            raise InvariantError(f"供应商 {sup.supplier_name} 已停用，禁止推单", code="SUPPLIER_SUSPENDED")
        lines = [ln for ln in tx.query(PurchaseOrderLine) if ln.po_id == self.po_id]
        if not lines:
            raise InvariantError("采购单无明细行，禁止推单", code="PO_NO_LINES")
        serialized_lines: list[dict[str, Any]] = []
        for ln in lines:
            sku = tx.require(ProductSku, ln.sku_id)
            serialized_lines.append(
                {
                    "line_id": ln.line_id,
                    "sku_id": ln.sku_id,
                    "barcode": sku.barcode,
                    "product_name": sku.product_name,
                    "unit": sku.unit,
                    "qty": str(ln.qty),
                    "unit_price": str(ln.unit_price),
                    "line_amount": str(ln.line_amount),
                    "remark": ln.remark,
                }
            )
        call_id = tx.emit_service_call(
            LegacyErpApi,
            "create_purchase_order",
            params={
                "po_id": self.po_id,
                "supplier_id": self.supplier_id,
                "warehouse_id": self.warehouse_id,
                "total_amount": str(self.total_amount),
                "lines": serialized_lines,
                "remark": self.remark,
                "idempotency_key": f"po-push:{self.po_id}",
            },
            idempotency_key=f"po-push:{self.po_id}",
            dead_letter_role="ProcurementAdminRole",
        )
        return call_id

    @action(roles=("system", "admin", "LegacyErpApi"))
    def record_erp_sync(
        self,
        tx: TxContext,
        *,
        erp_order_no: Annotated[str, Field(description="外部 ERP 生成的采购单号")],
    ) -> None:
        """回写 ERP 正式单号：外部 ERP 落单成功后记录单号并置为已落单。"""
        if self.status not in ("approved", "synced_to_erp"):
            raise InvariantError(f"采购单状态 {self.status} 不允许回写 ERP 单号", code="INVALID_PO_STATE_FOR_SYNC")
        clean_no = erp_order_no.strip()
        if not clean_no:
            raise InvariantError("ERP 单号不能为空", code="EMPTY_ERP_ORDER_NO")
        self.erp_order_no = clean_no
        self.status = "synced_to_erp"

    @action(roles=("BuyerRole", "ProcurementAdminRole", "admin"), requires_confirm=True)
    def cancel(
        self,
        tx: TxContext,
        *,
        reason: Annotated[str, Field(description="作废原因")],
    ) -> None:
        """作废采购单：尚未落单至 ERP 的采购单可作废，并同步取消未完结审批任务。"""
        if self.status in ("synced_to_erp", "cancelled"):
            raise InvariantError(f"当前状态 {self.status} 不可作废", code="PO_CANNOT_CANCEL")
        clean = reason.strip()
        if not clean:
            raise InvariantError("作废必须填写原因", code="CANCEL_REASON_REQUIRED")
        self.status = "cancelled"
        self.approval_comment = f"已作废：{clean}"
        for task in tx.query(PurchaseApprovalTask):
            if task.po_id == self.po_id and task.status in ("OPEN", "IN_PROGRESS"):
                task.cancel(reason=clean)


@procurement.entity
class PurchaseOrderLine(Entity):
    """采购订单明细行。"""

    line_id: str = field(primary_key=True, auto_generate=True, id_prefix="POL-", description="明细编号")
    po_id: Ref[PurchaseOrder] = field(index=True, description="采购单号")
    sku_id: Ref[ProductSku] = field(index=True, description="商品")
    qty: Decimal = field(description="采购数量")
    unit_price: Decimal = field(description="含税单价（元）")
    line_amount: Decimal = field(description="明细小计（元）")
    remark: str = field(default="", description="明细备注")


@procurement.entity
class PurchaseApprovalTask(WorkItem):
    """超额采购审批待办：由采购总监通过外部协同收件箱填报结构化审批意见。"""

    __result_model__ = PurchaseApprovalReceipt
    po_id: Ref[PurchaseOrder] = field(index=True, description="关联采购单")


# =====================================================================
# 4. 顶层同步写入动作（供双向同步适配器与日常建单调用）
# =====================================================================
@procurement.action(roles=("admin", "system", "LegacyErpApi"))
def upsert_supplier_from_erp(
    tx: TxContext,
    *,
    supplier_id: Annotated[str, Field(description="供应商编号")],
    supplier_name: Annotated[str, Field(description="供应商名称")],
    contact_name: Annotated[str, Field(default="", description="联系人")] = "",
    mobile: Annotated[str, Field(default="", description="联系电话")] = "",
    bank_account: Annotated[str, Field(default="", description="银行账号")] = "",
    tax_id: Annotated[str, Field(default="", description="纳税人识别号")] = "",
    payable_balance: Annotated[Decimal, Field(default=Decimal("0.00"), description="应付欠款")] = Decimal("0.00"),
    description: Annotated[str, Field(default="", description="备注")] = "",
    status: Annotated[str, Field(default="active", description="状态")] = "active",
) -> str:
    """从外部 ERP 同步写入或更新供应商档案。"""
    name = supplier_name.strip()
    if not name:
        raise InvariantError("供应商名称不能为空", code="EMPTY_SUPPLIER_NAME")
    existing = tx.get(Supplier, supplier_id)
    bal = _q2(payable_balance)
    norm_status = "active" if status == "active" else "suspended"
    if existing is None:
        tx.add(
            Supplier(
                supplier_id=supplier_id,
                supplier_name=name,
                contact_name=contact_name.strip(),
                mobile=mobile.strip(),
                bank_account=bank_account.strip(),
                tax_id=tax_id.strip(),
                payable_balance=bal,
                description=description.strip(),
                status=norm_status,
            )
        )
    else:
        existing.supplier_name = name
        existing.contact_name = contact_name.strip()
        if mobile.strip():
            existing.mobile = mobile.strip()
        if bank_account.strip():
            existing.bank_account = bank_account.strip()
        existing.tax_id = tax_id.strip()
        existing.payable_balance = bal
        existing.description = description.strip()
        existing.status = norm_status
    return supplier_id


@procurement.action(roles=("admin", "system", "LegacyErpApi"))
def upsert_warehouse_from_erp(
    tx: TxContext,
    *,
    warehouse_id: Annotated[str, Field(description="仓库编号")],
    warehouse_name: Annotated[str, Field(description="仓库名称")],
    address: Annotated[str, Field(default="", description="仓库地址")] = "",
    is_default: Annotated[bool, Field(default=False, description="是否默认仓库")] = False,
    remark: Annotated[str, Field(default="", description="备注")] = "",
) -> str:
    """从外部 ERP 同步写入或更新仓库档案。"""
    existing = tx.get(Warehouse, warehouse_id)
    if existing is None:
        tx.add(
            Warehouse(
                warehouse_id=warehouse_id,
                warehouse_name=warehouse_name.strip(),
                address=address.strip(),
                is_default=bool(is_default),
                remark=remark.strip(),
            )
        )
    else:
        existing.warehouse_name = warehouse_name.strip()
        existing.address = address.strip()
        existing.is_default = bool(is_default)
        existing.remark = remark.strip()
    return warehouse_id


@procurement.action(roles=("admin", "system", "LegacyErpApi"))
def upsert_sku_from_erp(
    tx: TxContext,
    *,
    sku_id: Annotated[str, Field(description="商品编号")],
    barcode: Annotated[str, Field(description="商品条码")],
    product_name: Annotated[str, Field(description="商品名称")],
    unit: Annotated[str, Field(default="件", description="计量单位")] = "件",
    spec_text: Annotated[str, Field(default="", description="规格属性")] = "",
    standard_purchase_price: Annotated[Decimal, Field(default=Decimal("0.00"), description="标准采购价")] = Decimal("0.00"),
    erp_stock_snapshot: Annotated[Decimal, Field(default=Decimal("0.00"), description="库存快照")] = Decimal("0.00"),
) -> str:
    """从外部 ERP 同步写入或更新商品主数据。"""
    existing = tx.get(ProductSku, sku_id)
    price = _q2(standard_purchase_price)
    stock = _q2(erp_stock_snapshot)
    if existing is None:
        tx.add(
            ProductSku(
                sku_id=sku_id,
                barcode=barcode.strip() or sku_id,
                product_name=product_name.strip(),
                unit=unit.strip() or "件",
                spec_text=spec_text.strip(),
                standard_purchase_price=price,
                erp_stock_snapshot=stock,
            )
        )
    else:
        existing.barcode = barcode.strip() or existing.barcode
        existing.product_name = product_name.strip()
        existing.unit = unit.strip() or existing.unit
        existing.spec_text = spec_text.strip()
        existing.standard_purchase_price = price
        existing.erp_stock_snapshot = stock
    return sku_id


# =====================================================================
# 5. 业务服务（ProcurementService）
# =====================================================================
@procurement.service
class ProcurementService(Service):
    """采销协同服务：提供多行采购建单、审批回执核销与 ERP 实时库存查询。"""

    @op(readonly=False, roles=("BuyerRole", "ProcurementAdminRole", "admin"))
    def create_purchase_order(
        self,
        tx: TxContext,
        *,
        supplier_id: Annotated[Ref[Supplier], Field(description="供应商")],
        warehouse_id: Annotated[Ref[Warehouse], Field(description="收货仓库")],
        lines: Annotated[list[PurchaseLineInput], Field(min_length=1, description="采购明细行")],
        remark: Annotated[str, Field(default="", description="采购事由与备注")] = "",
        po_id: Annotated[str, Field(default="", description="采购单号（留空自动生成）")] = "",
    ) -> PurchaseOrderCreatedResult:
        """创建多行采购订单：校验供应商合作状态与商品主数据，精确汇总采购总额。"""
        sup = tx.require(Supplier, supplier_id)
        if sup.status != "active":
            raise InvariantError(f"供应商 {sup.supplier_name} 已停用，禁止新建采购单", code="SUPPLIER_SUSPENDED")
        tx.require(Warehouse, warehouse_id)

        resolved_po_id = po_id.strip() or tx.generate_id(PurchaseOrder)
        total = Decimal("0.00")
        created_lines: list[PurchaseOrderLine] = []
        for row in lines:
            tx.require(ProductSku, row.sku_id)
            qty = _q2(row.qty)
            price = _q2(row.unit_price)
            amt = _q2(qty * price)
            total += amt
            created_lines.append(
                PurchaseOrderLine(
                    line_id=tx.generate_id(PurchaseOrderLine),
                    po_id=resolved_po_id,
                    sku_id=row.sku_id,
                    qty=qty,
                    unit_price=price,
                    line_amount=amt,
                    remark=row.remark.strip(),
                )
            )

        tx.add(
            PurchaseOrder(
                po_id=resolved_po_id,
                supplier_id=supplier_id,
                warehouse_id=warehouse_id,
                total_amount=_q2(total),
                remark=remark.strip(),
                status="draft",
            )
        )
        for ln in created_lines:
            tx.add(ln)
        return {
            "po_id": resolved_po_id,
            "total_amount": str(_q2(total)),
            "line_count": len(created_lines),
            "status": "draft",
        }

    @op(readonly=False, roles=("BuyerRole", "ProcurementAdminRole", "admin"))
    def revise_purchase_order(
        self,
        tx: TxContext,
        *,
        po_id: Annotated[Ref[PurchaseOrder], Field(description="采购单号")],
        lines: Annotated[list[PurchaseLineInput], Field(min_length=1, description="修改后的采购明细行")],
        supplier_id: Annotated[Ref[Supplier], Field(default="", description="供应商（留空保持原供应商）")] = "",
        warehouse_id: Annotated[Ref[Warehouse], Field(default="", description="收货仓库（留空保持原仓库）")] = "",
        remark: Annotated[str, Field(default="", description="修改说明与备注（留空保持原备注）")] = "",
    ) -> PurchaseOrderCreatedResult:
        """修改采购单明细并重回草稿：支持调整草稿或已驳回采购单的供应商、仓库、明细与单价后重新提交。"""
        po = tx.require(PurchaseOrder, po_id)
        if po.status not in ("draft", "rejected"):
            raise InvariantError(f"仅草稿或已驳回采购单支持修改（当前 {po.status}）", code="PO_NOT_REVISABLE")
        next_supplier_id = supplier_id.strip() or po.supplier_id
        sup = tx.require(Supplier, next_supplier_id)
        if sup.status != "active":
            raise InvariantError(f"供应商 {sup.supplier_name} 已停用，禁止作为采购供应商", code="SUPPLIER_SUSPENDED")
        next_warehouse_id = warehouse_id.strip() or po.warehouse_id
        tx.require(Warehouse, next_warehouse_id)

        old_lines = tx.query(PurchaseOrderLine, po_id=po_id)
        if old_lines:
            tx.delete(*old_lines)

        total = Decimal("0.00")
        created_lines: list[PurchaseOrderLine] = []
        for row in lines:
            tx.require(ProductSku, row.sku_id)
            qty = _q2(row.qty)
            price = _q2(row.unit_price)
            amt = _q2(qty * price)
            total += amt
            created_lines.append(
                PurchaseOrderLine(
                    line_id=tx.generate_id(PurchaseOrderLine),
                    po_id=po_id,
                    sku_id=row.sku_id,
                    qty=qty,
                    unit_price=price,
                    line_amount=amt,
                    remark=row.remark.strip(),
                )
            )
        for ln in created_lines:
            tx.add(ln)
        po.supplier_id = next_supplier_id
        po.warehouse_id = next_warehouse_id
        po.total_amount = _q2(total)
        if remark.strip():
            po.remark = remark.strip()
        po.approval_comment = ""
        po.status = "draft"
        return {
            "po_id": po.po_id,
            "total_amount": str(_q2(total)),
            "line_count": len(created_lines),
            "status": "draft",
        }

    @op(readonly=False, roles=("ProcurementAdminRole", "system", "admin"), ui_hidden=True)
    def apply_approval_receipt(
        self,
        tx: TxContext,
        *,
        task_id: Annotated[str, Field(description="审批待办编号")],
    ) -> dict[str, Any]:
        """消费采购总监审批回执：根据已完成或已退回的审批待办将采购单推进至已批准或已驳回。"""
        task = tx.require(PurchaseApprovalTask, task_id)
        if task.status not in ("COMPLETED", "REJECTED"):
            raise InvariantError(f"审批待办 {task_id} 尚未处理完毕（当前 {task.status}）", code="TASK_NOT_COMPLETED")
        po = tx.require(PurchaseOrder, task.po_id)
        if po.status != "pending_approval":
            return {"po_id": po.po_id, "status": po.status, "applied": False}
        if task.status == "REJECTED":
            reason = str(task.resolution or "").strip() or "总监已拒单退回"
            po.approval_comment = f"总监拒单退回：{reason}"
            po.status = "rejected"
            return {"po_id": po.po_id, "status": po.status, "applied": True}
        receipt = task.result_payload or {}
        approved = bool(receipt.get("approved"))
        comment = str(receipt.get("comment") or task.resolution or "").strip()
        po.approval_comment = comment
        po.status = "approved" if approved else "rejected"
        return {"po_id": po.po_id, "status": po.status, "applied": True}

    @op(readonly=False, roles=("ProcurementAdminRole", "admin"))
    def sync_master_data_from_erp(self, tx: TxContext) -> MasterDataSyncTriggeredResult:
        """从外部 ERP 同步最新主数据：一键拉取最新供应商、仓库与商品档案及参考采购价。"""
        tx.emit_service_call(
            _ERP_TARGET,
            "sync_master_data",
            params={},
            dead_letter_role="ProcurementAdminRole",
        )
        return {
            "sync_status": "已向外部 ERP 发起主数据同步",
            "tip": "正式环境下已自动刷新供应商、仓库与商品档案（含最新参考采购价与库存快照）；沙盘演练模式下已自动熔断拦截，不访问外部系统。",
        }

    @op(readonly=True, roles=("BuyerRole", "ProcurementAdminRole", "admin"))
    def inspect_local_summary(self, ctx: ReadContext) -> ProcurementSummaryResult:
        """采销总览统计：汇总当前供应商、仓库、商品与各态采购单数量。"""
        suppliers = ctx.query(Supplier)
        warehouses = ctx.query(Warehouse)
        skus = ctx.query(ProductSku)
        pos = ctx.query(PurchaseOrder)
        return {
            "supplier_count": len(suppliers),
            "warehouse_count": len(warehouses),
            "sku_count": len(skus),
            "po_count": len(pos),
            "synced_po_count": sum(1 for p in pos if p.status == "synced_to_erp"),
        }


# =====================================================================
# 6. 业务岗位（Roles）
# =====================================================================
@procurement.role
class BuyerRole(Role):
    """采购专员：负责新建与修改多行采购单、提交审批、维护供应商联系人及查询 ERP 实时库存。"""

    allowed_actions = (
        ProcurementService.create_purchase_order,
        ProcurementService.revise_purchase_order,
        PurchaseOrder.submit,
        PurchaseOrder.cancel,
        Supplier.update_contact,
    )
    can_delegate_to = (_ERP_TARGET, _APPROVER_ORGAN)

    @sop(trigger="日常补货建单、驳回后改单重报、维护供应商联系人")
    def handle_procurement(self) -> str:
        """1. 建单前可先点「查询 ERP 实时库存」核实各商品全仓库存与参考采购价；
        2. 点「创建多行采购订单」选定供应商、收货仓库并录入商品明细（选品时会自动参考当前采购价，也可按议价手工调整）；
        3. 在采购单详情页点「提交采购单」：5,000 元以内自动核准，超过 5,000 元自动转交采购总监审批；
        4. 若采购单在草稿阶段填错或被总监驳回，直接在单据详情页点「修改采购单明细并重回草稿」调整后重新提交即可，无需作废重录。"""


@procurement.role
class ProcurementAdminRole(Role):
    """采购主管：负责复核高危推单至外部 ERP、按需从老 ERP 刷新主数据、以及供应商启停治理。"""

    allowed_actions = (
        ProcurementService.create_purchase_order,
        ProcurementService.revise_purchase_order,
        ProcurementService.apply_approval_receipt,
        ProcurementService.sync_master_data_from_erp,
        PurchaseOrder.submit,
        PurchaseOrder.push_to_erp,
        PurchaseOrder.cancel,
        Supplier.update_contact,
        Supplier.suspend,
        Supplier.reactivate,
        Supplier.archive,
    )
    can_delegate_to = (_ERP_TARGET, _APPROVER_ORGAN)

    @sop(trigger="已批准单据推送至老 ERP、老 ERP 新增商品或调价后同步档案、供应商启停治理")
    def govern_erp_sync(self) -> str:
        """1. 采购总监在审批终端通过或退回后，采购单状态会自动同步更新，无需人工二次核销；
        2. 对「已批准待推单」的采购单，打开详情点「推送采购单至外部 ERP」，先核对金额与明细预演再确认落单；
        3. 若仓管或财务在老 ERP 中新增了商品、调整了参考采购价或新增了仓库/供应商，点首页「从外部 ERP 同步最新主数据」即可一键刷新；
        4. 停用供应商前请先确认无在途采购风险，停用后系统会自动拦阻新建该供应商的采购单。"""


# =====================================================================
# 7. 全局业务红线（@invariant）
# =====================================================================
@procurement.invariant(code="PO_AMOUNT_MISMATCH")
def check_po_total_matches_lines(tx: TxContext) -> None:
    """采购订单主表总额必须与全部明细行 Decimal 金额之和严格相等。"""
    lines_by_po: dict[str, Decimal] = {}
    for ln in tx.query(PurchaseOrderLine):
        expected_line = _q2(ln.qty * ln.unit_price)
        if _q2(ln.line_amount) != expected_line:
            raise InvariantError(
                f"明细行 {ln.line_id} 小计 {ln.line_amount} 与 数量×单价({expected_line}) 不一致",
                code="PO_LINE_AMOUNT_MISMATCH",
            )
        lines_by_po[ln.po_id] = lines_by_po.get(ln.po_id, Decimal("0.00")) + _q2(ln.line_amount)
    for po in tx.query(PurchaseOrder):
        if po.po_id in lines_by_po and _q2(po.total_amount) != _q2(lines_by_po[po.po_id]):
            raise InvariantError(
                f"采购单 {po.po_id} 总额 {po.total_amount} 与明细合计 {lines_by_po[po.po_id]} 不一致",
                code="PO_AMOUNT_MISMATCH",
            )


@procurement.invariant(code="LARGE_PO_APPROVAL_REQUIRED")
def check_large_po_has_approval(tx: TxContext) -> None:
    """超过 5,000 元的采购单进入已批准或已落单状态前必须存在审批意见。"""
    for po in tx.query(PurchaseOrder):
        if po.status in ("approved", "synced_to_erp") and po.total_amount > APPROVAL_THRESHOLD:
            if not po.approval_comment.strip():
                raise InvariantError(
                    f"超额采购单 {po.po_id}（¥{po.total_amount}）缺少审批意见",
                    code="LARGE_PO_APPROVAL_REQUIRED",
                )
