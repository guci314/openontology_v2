"""企业物料管理、采购执行、库存计价与三单校验（ERP MM · 纯业务领域模型 Pure PIM）。

本模块严守纯领域蓝图边界：零数据库驱动、零网络 IO、零外部系统同步技术字段。
覆盖中国境内中大型制造与流通企业采购到付款（P2P）核心自治域：
- 物料采购内控政策法定红线锁定（价格容差、数量超收禁止、大额/拆单特批、非负库存）；
- 供应商准入、脱敏结算账户保护、冻结全链路拦截与双人复核解冻；
- 采购订单承诺、授信控制、大额与 30 日拆单合并外部总监特批；
- MIGO 收货过账、采购退货冲减与分仓调拨（实时重算 MAP 与分仓库存非负）；
- GR/IR 暂估台账四项守恒与跨期部分发票三单校验（MIRO）；
- 超容差发票自动冻结待批、PPV 价格差异核算、应付台账守恒与二道防线职责分离。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Annotated, Any, ClassVar

from openontology import (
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
    field,
    op,
    skill,
    sop,
)

DEFAULT_ORG_CODE = "华东制造采购中心"
_ZERO = Decimal("0.00")
_TWO_DP = Decimal("0.01")
_HUNDRED = Decimal("100.00")
_STATUTORY_MAX_PRICE_TOLERANCE_PCT = Decimal("5.00")
_STATUTORY_MAX_LARGE_PO_THRESHOLD = Decimal("1000000.00")
_PUBLIC_EFFECTIVE_PO_STATUSES = frozenset(
    {"APPROVED", "PARTIALLY_RECEIVED", "FULLY_RECEIVED", "CLOSED"}
)


def _q2(val: Decimal | int | str) -> Decimal:
    return Decimal(str(val)).quantize(_TWO_DP, rounding=ROUND_HALF_UP)


def _fmt_amt(val: Decimal | int | str) -> str:
    return f"{_q2(val):,.2f}"


def _st_label(entity_cls: type[Entity], status: str) -> str:
    return entity_cls.__state_labels__.get(status, status)


def _normalize_director_assignee(director_actor_id: str, caller_actor_id: str) -> str | None:
    """纯 PIM 采购总监指派红线校验：严禁自审或跨终端派发给内控审计监管员及非总监人员。"""
    assignee = director_actor_id.strip()
    if not assignee:
        return None
    if caller_actor_id and assignee == caller_actor_id:
        raise InvariantError(
            "经办人严禁指定本人作为采购总监特批人",
            code="DIRECTOR_SELF_ASSIGN_FORBIDDEN",
        )
    low = assignee.lower()
    if (
        low.startswith(("human:", "m0:", "agent:", "ext:", "public:", "guest:"))
        or any(tok in low for tok in ("audit", "supplier", "compliance", "buyer", "manager", "warehouse", "accountant"))
        or not (low.startswith("organ:") or assignee == "mailbox:DirectorApprovalTerminal")
    ):
        raise InvariantError(
            "所选特批账号不属于「采购总监特批终端」，严禁将大额或超容差特批工单派发给内控审计监管员或非采购总监岗位",
            code="INVALID_DIRECTOR_ASSIGNEE",
        )
    return assignee


def _emit_audit_alert(
    tx: TxContext,
    *,
    alert_type: str,
    target_ref_id: str,
    title: str,
    target_label: str,
    detail_note: str,
    summary: str,
    payload: dict[str, Any],
) -> MmAuditAlertWorkItem:
    """向内控审计监管终端派发合规预警工单（与总监特批派单隔离，避免选人下拉混入审计人员）。"""
    aud = MmAuditAlertWorkItem(
        item_id=tx.generate_id(MmAuditAlertWorkItem),
        title=title,
        target_label=target_label,
        alert_type=alert_type,
        target_ref_id=target_ref_id,
        detail_note=detail_note,
        from_role=tx.actor.role,
        reply_role="MmComplianceRole",
        to_target="AuditSupervisionTerminal",
        operation="内控合规预警备案",
        summary=summary,
        payload=payload,
    )
    tx.add(aud)
    return aud


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _rolling_window_amount(
    tx: TxContext,
    *,
    supplier_id: str,
    material_id: str,
    window_days: int,
    exclude_po_id: str,
    current_amount: Decimal,
) -> Decimal:
    """计算同一供应商同一物料在政策统计窗口内的累计有效采购订单金额（含当前订单）。"""
    cutoff = _as_utc(tx.now) - timedelta(days=window_days)
    total = _q2(current_amount)
    for other in tx.query(MmPurchaseOrder, supplier_id=supplier_id, material_id=material_id):
        if other.id == exclude_po_id:
            continue
        if other.status in ("DRAFT", "REJECTED", "CANCELLED"):
            continue
        if other.submitted_at is not None and _as_utc(other.submitted_at) >= cutoff:
            total = _q2(total + _q2(other.total_amount))
    return total


def _active_supplier_committed_amount(
    tx: TxContext,
    *,
    supplier_id: str,
    exclude_po_id: str,
    current_amount: Decimal,
) -> Decimal:
    """计算同一供应商当前未关闭采购订单的敞口总额（含当前订单）。"""
    total = _q2(current_amount)
    for other in tx.query(MmPurchaseOrder, supplier_id=supplier_id):
        if other.id == exclude_po_id:
            continue
        if other.status in ("DRAFT", "REJECTED", "CANCELLED", "CLOSED"):
            continue
        total = _q2(total + _q2(other.total_amount))
    return total


def _post_verified_invoice_accounting(
    tx: TxContext,
    *,
    po: MmPurchaseOrder,
    inv: MmInvoiceVerification,
    grir: MmGrIrLedger,
) -> tuple[MmPayableLedger, bool, bool]:
    """将已通过校验或总监特批放行的发票原子写入 GR/IR 清减、应付台账与外部财务总账发件箱。"""
    net_received = po.received_qty - po.returned_qty
    remaining_unbilled = net_received - po.invoiced_qty
    if inv.invoice_qty > remaining_unbilled:
        raise InvariantError(
            f"发票数量 {inv.invoice_qty} 超过订单剩余未开票净收货数量 {remaining_unbilled}，禁止超量核销",
            code="INVOICE_QTY_EXCEEDS_NET_GR",
        )
    gr_ir_cleared = _q2(po.unit_price * inv.invoice_qty)
    ppv_amount = _q2(inv.invoice_amount - gr_ir_cleared)
    now = _as_utc(tx.now)

    inv.po_expected_amount = gr_ir_cleared
    inv.ppv_amount = ppv_amount
    inv.posted_at = now

    po.invoiced_qty += inv.invoice_qty

    grir.cleared_qty += inv.invoice_qty
    grir.cleared_amount = _q2(grir.cleared_amount + gr_ir_cleared)
    grir.open_balance = _q2(grir.accrued_amount - grir.reversed_amount - grir.cleared_amount)

    grir_cleared = grir.open_balance == _ZERO and grir.cleared_qty == (grir.accrued_qty - grir.returned_qty)
    po_fully_closed = (
        (po.received_qty - po.returned_qty) == po.ordered_qty
        and po.invoiced_qty == po.ordered_qty
        and grir.open_balance == _ZERO
    )

    ap = MmPayableLedger(
        po_id=po.id,
        invoice_id=inv.id,
        supplier_id=po.supplier_id,
        payable_amount=inv.invoice_amount,
        paid_amount=_ZERO,
        balance=inv.invoice_amount,
        status="OPEN",
        posted_at=now,
    )
    tx.add(ap)

    tx.emit_service_call(
        FinanceGlApi,
        "post_invoice_clearing",
        params={
            "invoice_id": inv.id,
            "po_id": po.id,
            "supplier_id": po.supplier_id,
            "gr_ir_cleared_amount": gr_ir_cleared,
            "ppv_amount": ppv_amount,
            "payable_amount": inv.invoice_amount,
            "idem_key": f"gl-iv-{inv.id}",
        },
        idempotency_key=f"gl-iv-{inv.id}",
        dead_letter_role="MmComplianceRole",
    )
    return ap, grir_cleared, po_fully_closed


erp_mm = Ontology(
    "erp_mm",
    description="企业物料管理、采购与三单校验（ERP MM）",
)


# =====================================================================
# 1. 外部确定性系统接口（由系统接线层绑定，领域层保持纯声明）
# =====================================================================
class FinanceGlApi(ServiceInterface):
    """财务总账与应付集成接口：同步 MIGO 收退货 GR/IR 暂估及 MIRO 发票清减与价格差异 PPV。"""

    @op(readonly=False, description="推送收货暂估分录")
    def post_gr_accrual(
        self,
        gr_id: Annotated[str, field(description="收货凭证编号")],
        po_id: Annotated[str, field(description="采购订单编号")],
        supplier_id: Annotated[str, field(description="供应商编号")],
        amount: Annotated[Decimal, field(description="收货暂估金额（元）")],
        idem_key: Annotated[str, field(description="防重记账流水号")],
    ) -> dict[str, Any]: ...

    @op(readonly=False, description="推送采购退货暂估冲减分录")
    def reverse_gr_accrual(
        self,
        return_id: Annotated[str, field(description="退货凭证编号")],
        po_id: Annotated[str, field(description="采购订单编号")],
        supplier_id: Annotated[str, field(description="供应商编号")],
        amount: Annotated[Decimal, field(description="冲减暂估金额（元）")],
        idem_key: Annotated[str, field(description="防重记账流水号")],
    ) -> dict[str, Any]: ...

    @op(readonly=False, description="推送发票校验清减与应付凭证")
    def post_invoice_clearing(
        self,
        invoice_id: Annotated[str, field(description="发票校验单编号")],
        po_id: Annotated[str, field(description="采购订单编号")],
        supplier_id: Annotated[str, field(description="供应商编号")],
        gr_ir_cleared_amount: Annotated[Decimal, field(description="清减 GR/IR 金额（元）")],
        ppv_amount: Annotated[Decimal, field(description="采购价格差异 PPV（元）")],
        payable_amount: Annotated[Decimal, field(description="入账应付金额（元）")],
        idem_key: Annotated[str, field(description="防重记账流水号")],
    ) -> dict[str, Any]: ...


class WmsWarehouseApi(ServiceInterface):
    """仓储管理系统（WMS）实物接口：同步分仓收货入库、采购退货出库与分仓调拨库存。"""

    @op(readonly=False, description="同步分仓收货入库")
    def record_receipt(
        self,
        movement_id: Annotated[str, field(description="收货凭证编号")],
        warehouse_code: Annotated[str, field(description="收货分仓编码")],
        material_code: Annotated[str, field(description="物料编码")],
        qty: Annotated[int, field(description="入库数量")],
        idem_key: Annotated[str, field(description="防重仓储流水号")],
    ) -> dict[str, Any]: ...

    @op(readonly=False, description="同步分仓采购退货出库")
    def record_return(
        self,
        movement_id: Annotated[str, field(description="退货凭证编号")],
        warehouse_code: Annotated[str, field(description="退货分仓编码")],
        material_code: Annotated[str, field(description="物料编码")],
        qty: Annotated[int, field(description="退货出库数量")],
        idem_key: Annotated[str, field(description="防重仓储流水号")],
    ) -> dict[str, Any]: ...

    @op(readonly=False, description="同步分仓调拨移库")
    def record_transfer(
        self,
        movement_id: Annotated[str, field(description="调拨流水编号")],
        from_warehouse: Annotated[str, field(description="调出分仓编码")],
        to_warehouse: Annotated[str, field(description="调入分仓编码")],
        material_code: Annotated[str, field(description="物料编码")],
        qty: Annotated[int, field(description="调拨数量")],
        idem_key: Annotated[str, field(description="防重仓储流水号")],
    ) -> dict[str, Any]: ...


class PaymentGatewayApi(ServiceInterface):
    """银企直连付款接口：向外部结算通道推送已核验应付账款付款指令。"""

    @op(readonly=False, description="提交应付付款指令")
    def submit_payment(
        self,
        payable_id: Annotated[str, field(description="应付台账编号")],
        supplier_id: Annotated[str, field(description="供应商编号")],
        amount: Annotated[Decimal, field(description="本次付款金额（元）")],
        idem_key: Annotated[str, field(description="防重支付流水号")],
    ) -> dict[str, Any]: ...


# =====================================================================
# 2. 外部协作者与人工终端（收件箱与零信任对手方）
# =====================================================================
class DirectorApprovalTerminal(AgentInterface):
    """采购总监特批终端：接收大额订单、疑似拆单合并超阈值订单与超容差发票特批待办。"""

    @skill()
    def review_procurement_exception(self, summary: str, detail: dict[str, Any]) -> dict[str, Any]:
        """审批采购大额订单或超容差冻结发票并提交签批回执。"""
        ...


class AuditSupervisionTerminal(AgentInterface):
    """内控审计监管终端：接收供应商冻结、拆单拦截、超容差发票冻结与应付暂挂预警工单。"""

    @skill()
    def review_compliance_alert(self, summary: str, detail: dict[str, Any]) -> dict[str, Any]:
        """阅知并登记采购与物料内控重大合规风险事项。"""
        ...


class SupplierPortalTerminal(AgentInterface):
    """外部供应商协同终端：仅接收公开业务状态通知，物理隔离内部核心账套。"""

    @skill()
    def notify_supplier_event(self, order_id: str, event_type: str, message: str) -> dict[str, Any]:
        """向外部供应商发送采购订单、退货或结算通知。"""
        ...


erp_mm.use(FinanceGlApi)
erp_mm.use(WmsWarehouseApi)
erp_mm.use(PaymentGatewayApi)
erp_mm.use(DirectorApprovalTerminal, trust="organ")
erp_mm.use(AuditSupervisionTerminal, trust="organ")
erp_mm.use(SupplierPortalTerminal, trust="counterparty")


# =====================================================================
# 3. 结构化回执值对象（用于收件箱协作表单）
# =====================================================================
class DirectorApprovalReceipt(Value):
    """采购总监特批回执。"""

    approved: bool = field(default=True, description="是否批准放行")
    comment: str = field(default="经核查商业背景真实合规，批准特批放行", description="总监审批意见")


class AuditSupervisionReceipt(Value):
    """内控审计阅知回执。"""

    acknowledged: bool = field(default=True, description="已阅知并记入内控审计台账")
    directive: str = field(default="持续跟踪内控留痕并复核完整凭证链", description="审计督导意见")


# =====================================================================
# 4. 核心业务对象（主档 / 单据 / 台账 / 协作待办）
# =====================================================================
@erp_mm.entity(kind="master")
class MmPolicy(Entity):
    """物料采购内控政策：锁定价格容差、数量超收禁止、大额与拆单特批及非负库存红线。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="MMP-", description="内控政策编号")
    policy_name: str = field(default="中国制造企业标准采购三单校验政策", description="政策名称")
    valuation_method: str = field(
        default="MAP",
        choices=("MAP", "STANDARD"),
        choice_labels={"MAP": "移动加权平均价", "STANDARD": "标准价核算"},
        description="库存计价方式",
    )
    price_tolerance_pct: Decimal = field(default=Decimal("2.00"), description="发票价格容差上限（百分比，法定不超过5%）")
    qty_tolerance_pct: Decimal = field(default=Decimal("0.00"), description="发票数量超收容差上限（法定锁定0%）")
    large_po_threshold: Decimal = field(default=Decimal("500000.00"), description="大额订单总监特批阈值（元，法定不超过100万）")
    split_po_window_days: int = field(default=30, description="拆分订单合并统计窗口天数（7-90天）")
    require_director_approval: bool = field(default=True, description="启用大额及超容差总监特批（法定锁定）")
    allow_negative_stock: bool = field(default=False, description="允许分仓负库存出库（法定禁止）")
    effective_from: datetime | None = field(default=None, nullable=True, description="生效时间")
    effective_to: datetime | None = field(default=None, nullable=True, description="废止时间")
    status: str = field(
        default="ACTIVE",
        choices=("ACTIVE", "RETIRED"),
        choice_labels={"ACTIVE": "生效中", "RETIRED": "已废止"},
        description="政策状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "ACTIVE": ("RETIRED",),
        "RETIRED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {"ACTIVE": "生效中", "RETIRED": "已废止"}


@erp_mm.entity(kind="master")
class MmSupplier(Entity):
    """供应商主档：管理授信额度、脱敏结算银行账户与冻结双人解冻全生命周期。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="SUP-", description="供应商编号")
    name: str = field(description="供应商全称")
    credit_limit: Decimal = field(default=Decimal("2000000.00"), description="采购授信额度（元）")
    bank_account_secret: str | None = field(
        default=None,
        nullable=True,
        masked=True,
        description="结算银行账户（强制脱敏保护，禁止明文检索与排序）",
    )
    freeze_reason: str = field(default="", description="冻结或解冻原因说明")
    unfreeze_requester_tag: str | None = field(default=None, nullable=True, description="解冻申请发起人")
    status: str = field(
        default="ACTIVE",
        choices=("ACTIVE", "FROZEN", "UNFREEZE_PENDING", "BLACKLISTED"),
        choice_labels={
            "ACTIVE": "正常合作",
            "FROZEN": "已冻结",
            "UNFREEZE_PENDING": "解冻待复核",
            "BLACKLISTED": "永久黑名单",
        },
        description="供应商状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "ACTIVE": ("FROZEN", "BLACKLISTED"),
        "FROZEN": ("UNFREEZE_PENDING", "BLACKLISTED"),
        "UNFREEZE_PENDING": ("ACTIVE", "FROZEN", "BLACKLISTED"),
        "BLACKLISTED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "ACTIVE": "正常合作",
        "FROZEN": "已冻结",
        "UNFREEZE_PENDING": "解冻待复核",
        "BLACKLISTED": "永久黑名单",
    }


@erp_mm.entity(kind="master")
class MmMaterial(Entity):
    """物料主档：维护物料编码、名称、计量单位与标准计划单价。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="MAT-", description="物料主档编号")
    material_code: str = field(index=True, description="物料编码")
    name: str = field(description="物料名称")
    unit: str = field(default="件", description="基本计量单位")
    standard_price: Decimal = field(default=Decimal("0.00"), description="标准计划单价（元）")
    status: str = field(
        default="ACTIVE",
        choices=("ACTIVE", "RETIRED"),
        choice_labels={"ACTIVE": "启用", "RETIRED": "已停用"},
        description="物料状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "ACTIVE": ("RETIRED",),
        "RETIRED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {"ACTIVE": "启用", "RETIRED": "已停用"}


@erp_mm.entity(kind="ledger")
class MmWarehouseStock(Entity):
    """分仓库存与计价台账：实时维护各分仓在库数量、移动加权平均价与账面总值，严守非负红线。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="STK-", description="库存台账编号")
    warehouse_code: str = field(index=True, description="分仓编码")
    material_id: Ref[MmMaterial] = field(index=True, description="物料主档")
    material_code: str = field(index=True, description="物料编码")
    material_name: str = field(default="", description="物料名称")
    on_hand_qty: int = field(default=0, description="当前在库数量")
    moving_avg_price: Decimal = field(default=_ZERO, description="移动加权平均单价（元）")
    stock_value: Decimal = field(default=_ZERO, description="库存账面总值（元）")
    transfer_seq: int = field(default=0, description="调拨流水序号")
    updated_at: datetime | None = field(default=None, nullable=True, description="最后异动时间")


@erp_mm.entity(kind="document")
class MmPurchaseOrder(Entity):
    """采购订单单据：承载采购承诺、大额与拆单合并特批路由及收退货与开票累计进度。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="PO-", description="采购订单编号")
    material_name: str = field(description="采购物料名称")
    order_label: str = field(default="", description="订单金额摘要")
    supplier_id: Ref[MmSupplier] = field(index=True, description="供应商")
    material_id: Ref[MmMaterial] = field(index=True, description="采购物料")
    policy_id: Ref[MmPolicy] = field(index=True, description="适用内控政策")
    warehouse_code: str = field(default="W01", description="指定收货分仓")
    ordered_qty: int = field(default=1, description="订购数量")
    unit_price: Decimal = field(default=_ZERO, description="不含税采购单价（元）")
    total_amount: Decimal = field(default=_ZERO, description="订单不含税总额（元）")
    received_qty: int = field(default=0, description="累计收货数量")
    returned_qty: int = field(default=0, description="累计退货数量")
    invoiced_qty: int = field(default=0, description="累计已核销发票数量")
    created_by: str = field(default="", description="制单采购员")
    submitted_at: datetime | None = field(default=None, nullable=True, description="提交送审时间")
    approved_by: str | None = field(default=None, nullable=True, description="审批放行人")
    approved_at: datetime | None = field(default=None, nullable=True, description="审批通过时间")
    director_approval_note: str = field(default="", description="总监特批或审批备注")
    status: str = field(
        default="DRAFT",
        choices=(
            "DRAFT",
            "SUBMITTED",
            "AWAITING_DIRECTOR",
            "APPROVED",
            "PARTIALLY_RECEIVED",
            "FULLY_RECEIVED",
            "CLOSED",
            "REJECTED",
            "CANCELLED",
        ),
        choice_labels={
            "DRAFT": "草稿",
            "SUBMITTED": "待经理审批",
            "AWAITING_DIRECTOR": "待总监特批",
            "APPROVED": "已批准执行",
            "PARTIALLY_RECEIVED": "部分收货",
            "FULLY_RECEIVED": "全部收货",
            "CLOSED": "已清账关闭",
            "REJECTED": "已否决",
            "CANCELLED": "已撤销",
        },
        description="订单状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "DRAFT": ("SUBMITTED", "AWAITING_DIRECTOR", "CANCELLED"),
        "SUBMITTED": ("APPROVED", "REJECTED", "CANCELLED"),
        "AWAITING_DIRECTOR": ("APPROVED", "REJECTED", "CANCELLED"),
        "APPROVED": ("PARTIALLY_RECEIVED", "FULLY_RECEIVED", "CANCELLED"),
        "PARTIALLY_RECEIVED": ("APPROVED", "FULLY_RECEIVED", "CLOSED"),
        "FULLY_RECEIVED": ("APPROVED", "PARTIALLY_RECEIVED", "CLOSED"),
        "CLOSED": (),
        "REJECTED": (),
        "CANCELLED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "DRAFT": "草稿",
        "SUBMITTED": "待经理审批",
        "AWAITING_DIRECTOR": "待总监特批",
        "APPROVED": "已批准执行",
        "PARTIALLY_RECEIVED": "部分收货",
        "FULLY_RECEIVED": "全部收货",
        "CLOSED": "已清账关闭",
        "REJECTED": "已否决",
        "CANCELLED": "已撤销",
    }


@erp_mm.entity(kind="document")
class MmGoodsReceipt(Entity):
    """物料收货与退货凭证：不可变记录 MIGO 分仓收货入库与采购退货冲减及质检放行依据。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="GR-", description="收退货凭证编号")
    warehouse_code: str = field(description="作业分仓编码")
    po_id: Ref[MmPurchaseOrder] = field(index=True, description="来源采购订单")
    supplier_id: Ref[MmSupplier] = field(index=True, description="供应商")
    material_id: Ref[MmMaterial] = field(index=True, description="物料主档")
    org_code: str = field(default=DEFAULT_ORG_CODE, rls_tag=True, description="所属采购组织")
    movement_type: str = field(
        default="RECEIPT",
        choices=("RECEIPT", "RETURN"),
        choice_labels={"RECEIPT": "采购收货入库", "RETURN": "采购退货出库"},
        description="移动类型",
    )
    quantity: int = field(description="本次收退货数量")
    unit_price: Decimal = field(default=_ZERO, description="暂估不含税单价（元）")
    amount: Decimal = field(default=_ZERO, description="凭证暂估金额（元）")
    accounting_period: str = field(default="2026-12", description="记账会计期间")
    qc_passed: bool = field(default=True, description="质检是否合格放行")
    qc_certificate_no: str = field(default="", description="质检放行单号")
    note: str = field(default="", description="收退货及差异说明")
    posted_at: datetime | None = field(default=None, nullable=True, description="过账时间")


@erp_mm.entity(kind="ledger")
class MmGrIrLedger(Entity):
    """货到票未到暂估台账（GR/IR）：严格守恒累计暂估、退货冲减、发票清减与未清挂账余额。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="GRIR-", description="暂估台账编号")
    po_id: Ref[MmPurchaseOrder] = field(index=True, description="采购订单")
    supplier_id: Ref[MmSupplier] = field(index=True, description="供应商")
    accrued_qty: int = field(default=0, description="累计收货暂估数量")
    returned_qty: int = field(default=0, description="累计退货冲减数量")
    cleared_qty: int = field(default=0, description="累计发票清减数量")
    accrued_amount: Decimal = field(default=_ZERO, description="累计收货暂估金额（元）")
    reversed_amount: Decimal = field(default=_ZERO, description="累计退货冲减金额（元）")
    cleared_amount: Decimal = field(default=_ZERO, description="累计发票清减金额（元）")
    open_balance: Decimal = field(default=_ZERO, description="当前未清暂估挂账余额（元）")
    status: str = field(
        default="OPEN",
        choices=("OPEN", "CLEARED", "CLOSED"),
        choice_labels={"OPEN": "暂估挂账中", "CLEARED": "已阶段清零", "CLOSED": "已终结关闭"},
        description="暂估状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "OPEN": ("CLEARED", "CLOSED"),
        "CLEARED": ("OPEN", "CLOSED"),
        "CLOSED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {"OPEN": "暂估挂账中", "CLEARED": "已阶段清零", "CLOSED": "已终结关闭"}


@erp_mm.entity(kind="document")
class MmInvoiceVerification(Entity):
    """供应商发票三单校验单（MIRO）：核对订单、净收货与发票价量容差，超容差自动冻结待批。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="IV-", description="发票校验单号")
    invoice_no: str = field(index=True, description="增值税专用发票号码")
    po_id: Ref[MmPurchaseOrder] = field(index=True, description="来源采购订单")
    supplier_id: Ref[MmSupplier] = field(index=True, description="开票供应商")
    org_code: str = field(default=DEFAULT_ORG_CODE, rls_tag=True, description="所属采购组织")
    accounting_period: str = field(default="2026-12", description="发票记账期间")
    invoice_qty: int = field(description="发票开票数量")
    invoice_unit_price: Decimal = field(default=_ZERO, description="发票不含税单价（元）")
    invoice_amount: Decimal = field(default=_ZERO, description="发票不含税总额（元）")
    po_expected_amount: Decimal = field(default=_ZERO, description="按订单单价折算金额（元）")
    ppv_amount: Decimal = field(default=_ZERO, description="采购价格差异 PPV（元）")
    variance_pct: Decimal = field(default=_ZERO, description="单价偏差幅度（%）")
    block_reason: str = field(default="", description="容差冻结或特批说明")
    status: str = field(
        default="POSTED",
        choices=("BLOCKED_FOR_PAYMENT", "POSTED", "REJECTED"),
        choice_labels={
            "BLOCKED_FOR_PAYMENT": "超容差冻结待批",
            "POSTED": "已过账清减",
            "REJECTED": "特批驳回作废",
        },
        description="校验状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "BLOCKED_FOR_PAYMENT": ("POSTED", "REJECTED"),
        "POSTED": (),
        "REJECTED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "BLOCKED_FOR_PAYMENT": "超容差冻结待批",
        "POSTED": "已过账清减",
        "REJECTED": "特批驳回作废",
    }
    posted_at: datetime | None = field(default=None, nullable=True, description="校验过账时间")


@erp_mm.entity(kind="ledger")
class MmPayableLedger(Entity):
    """应付账款台账分录：由过账发票校验单生成，严格遵守应付、已付与余额三项守恒。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="AP-", description="应付分录编号")
    po_id: Ref[MmPurchaseOrder] = field(index=True, description="来源采购订单")
    invoice_id: Ref[MmInvoiceVerification] = field(index=True, description="来源发票校验单")
    supplier_id: Ref[MmSupplier] = field(index=True, description="供应商")
    payable_amount: Decimal = field(default=_ZERO, description="入账应付金额（元）")
    paid_amount: Decimal = field(default=_ZERO, description="累计已付金额（元）")
    balance: Decimal = field(default=_ZERO, description="当前应付余额（元）")
    payment_seq: int = field(default=0, description="付款批次序号")
    hold_reason: str = field(default="", description="暂挂或付款备注")
    status: str = field(
        default="OPEN",
        choices=("OPEN", "ON_HOLD", "PAID"),
        choice_labels={"OPEN": "待付款", "ON_HOLD": "合规暂挂", "PAID": "已付讫"},
        description="应付状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "OPEN": ("ON_HOLD", "PAID"),
        "ON_HOLD": ("OPEN",),
        "PAID": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "OPEN": "待付款",
        "ON_HOLD": "合规暂挂",
        "PAID": "已付讫",
    }
    posted_at: datetime | None = field(default=None, nullable=True, description="入账时间")
    paid_at: datetime | None = field(default=None, nullable=True, description="最后付款时间")


# =====================================================================
# 5. 跨岗位与外部终端协作待办（WorkItem 子类）
# =====================================================================
@erp_mm.entity
class MmDirectorApprovalWorkItem(WorkItem):
    """采购总监特批待办：承载大额订单、拆单超阈值订单及超容差冻结发票特批。"""

    __result_model__ = DirectorApprovalReceipt
    item_id: str = field(primary_key=True, auto_generate=True, id_prefix="DAW-", description="总监特批工单号")
    title: str = field(default="", description="特批事项摘要")
    amount_label: str = field(default="", description="特批金额摘要")
    approval_kind: str = field(
        default="LARGE_PO",
        choices=("LARGE_PO", "SPLIT_PO", "INVOICE_TOLERANCE"),
        choice_labels={
            "LARGE_PO": "大额采购订单特批",
            "SPLIT_PO": "疑似拆单合并超阈值特批",
            "INVOICE_TOLERANCE": "超容差发票解冻特批",
        },
        description="特批类别",
    )
    po_id: Ref[MmPurchaseOrder] = field(index=True, description="关联采购订单")
    invoice_id: str | None = field(default=None, nullable=True, index=True, description="关联冻结发票校验单")
    trigger_amount: Decimal = field(default=_ZERO, description="触发特批金额（元）")
    applied: bool = field(default=False, description="特批回执是否已核销")


@erp_mm.entity
class MmAuditAlertWorkItem(WorkItem):
    """内控审计预警待办：抄送供应商冻结、拆单拦截、超容差发票冻结与应付暂挂事项。"""

    __result_model__ = AuditSupervisionReceipt
    item_id: str = field(primary_key=True, auto_generate=True, id_prefix="AUD-", description="内控预警工单号")
    title: str = field(default="", description="预警事项摘要")
    target_label: str = field(default="", description="关联对象摘要")
    alert_type: str = field(
        default="SUPPLIER_FROZEN",
        choices=("SUPPLIER_FROZEN", "SPLIT_PO_DETECTED", "INVOICE_BLOCKED", "PAYABLE_HELD"),
        choice_labels={
            "SUPPLIER_FROZEN": "供应商冻结备案",
            "SPLIT_PO_DETECTED": "拆单超阈值拦截预警",
            "INVOICE_BLOCKED": "超容差发票冻结预警",
            "PAYABLE_HELD": "应付账款暂挂核查",
        },
        description="预警类别",
    )
    target_ref_id: str = field(description="关联业务单据或主档编号")
    detail_note: str = field(default="", description="内控风险详情")


# =====================================================================
# 6. 全局业务红线（@invariant）
# =====================================================================
@erp_mm.invariant
def inv_mm_policy_statutory_redlines(ctx: ReadContext) -> None:
    """内控政策法定红线：严禁放宽容差越界、关闭总监特批或允许负库存。"""
    for p in ctx.query(MmPolicy):
        if p.price_tolerance_pct < _ZERO or p.price_tolerance_pct > _STATUTORY_MAX_PRICE_TOLERANCE_PCT:
            raise InvariantError(
                "发票价格容差必须在 0% 至 5% 法定上限之间，严禁调高绕过容差拦截",
                code="POLICY_PRICE_TOLERANCE_VIOLATION",
            )
        if p.qty_tolerance_pct != _ZERO:
            raise InvariantError(
                "法定红线锁定发票数量超收容差为 0%，严禁允许开票数量超过净收货数量",
                code="POLICY_QTY_TOLERANCE_VIOLATION",
            )
        if p.large_po_threshold <= _ZERO or p.large_po_threshold > _STATUTORY_MAX_LARGE_PO_THRESHOLD:
            raise InvariantError(
                "大额订单总监特批阈值必须大于 0 元且不得高于 100 万元法定上限",
                code="POLICY_THRESHOLD_VIOLATION",
            )
        if p.split_po_window_days < 7 or p.split_po_window_days > 90:
            raise InvariantError(
                "拆单合并统计窗口天数必须在 7 至 90 天之间",
                code="POLICY_SPLIT_WINDOW_VIOLATION",
            )
        if not p.require_director_approval:
            raise InvariantError(
                "法定内控红线禁止关闭大额订单及超容差发票的外部总监特批开关",
                code="POLICY_DIRECTOR_APPROVAL_LOCKED",
            )
        if p.allow_negative_stock:
            raise InvariantError(
                "法定内控红线禁止开启分仓负库存出库开关",
                code="POLICY_NEGATIVE_STOCK_FORBIDDEN",
            )


@erp_mm.invariant
def inv_stock_non_negative_and_consistent(ctx: ReadContext) -> None:
    """分仓库存非负与计价自洽红线：任一分仓在库数量、移动均价与账面总值不得为负。"""
    for s in ctx.query(MmWarehouseStock):
        if s.on_hand_qty < 0:
            raise InvariantError(f"分仓 {s.warehouse_code} 物料 {s.material_code} 出现负库存", code="STOCK_NEGATIVE")
        if s.moving_avg_price < _ZERO or s.stock_value < _ZERO:
            raise InvariantError("库存移动均价与账面总值不得为负", code="STOCK_VALUE_NEGATIVE")
        if s.on_hand_qty == 0 and s.stock_value != _ZERO:
            raise InvariantError("在库数量为零时库存账面总值必须归零", code="STOCK_ZERO_QTY_NONZERO_VALUE")


@erp_mm.invariant
def inv_gr_ir_conservation(ctx: ReadContext) -> None:
    """GR/IR 暂估台账守恒红线：退货不得超收货、发票清减不得超净收货且挂账余额严格自洽。"""
    for g in ctx.query(MmGrIrLedger):
        if g.accrued_qty < 0 or g.returned_qty < 0 or g.cleared_qty < 0:
            raise InvariantError("GR/IR 台账数量不得为负", code="GRIR_QTY_NEGATIVE")
        if g.returned_qty > g.accrued_qty:
            raise InvariantError("累计退货数量不得超过累计收货数量", code="GRIR_RETURN_EXCEEDS_RECEIPT")
        if g.cleared_qty > (g.accrued_qty - g.returned_qty):
            raise InvariantError("累计发票核销数量不得超过净收货数量", code="GRIR_CLEARED_EXCEEDS_NET_GR")
        if g.accrued_amount < _ZERO or g.reversed_amount < _ZERO or g.cleared_amount < _ZERO or g.open_balance < _ZERO:
            raise InvariantError("GR/IR 台账金额与余额不得为负", code="GRIR_AMOUNT_NEGATIVE")
        expected_open = _q2(g.accrued_amount - g.reversed_amount - g.cleared_amount)
        if g.open_balance != expected_open:
            raise InvariantError("GR/IR 未清余额必须等于暂估减退货冲减减发票清减", code="GRIR_BALANCE_MISMATCH")
        if g.status in ("CLEARED", "CLOSED") and (g.open_balance != _ZERO or g.cleared_qty != (g.accrued_qty - g.returned_qty)):
            raise InvariantError("已清零或关闭状态的 GR/IR 台账必须余额与未开票数量均为零", code="GRIR_CLEARED_INCONSISTENT")


@erp_mm.invariant
def inv_payable_ledger_conservation(ctx: ReadContext) -> None:
    """应付账款守恒红线：入账金额为正、已付不超入账、余额等于入账减已付，且不得对应冻结发票。"""
    for ap in ctx.query(MmPayableLedger):
        if ap.payable_amount <= _ZERO or ap.paid_amount < _ZERO or ap.balance < _ZERO:
            raise InvariantError("应付台账入账必须为正且已付与余额不得为负", code="PAYABLE_AMOUNT_INVALID")
        if ap.paid_amount > ap.payable_amount:
            raise InvariantError("累计已付金额不得超过应付入账金额", code="PAYABLE_OVERPAID")
        if ap.balance != _q2(ap.payable_amount - ap.paid_amount):
            raise InvariantError("应付余额必须等于入账金额减去已付金额", code="PAYABLE_BALANCE_MISMATCH")
        if ap.status == "PAID" and ap.balance != _ZERO:
            raise InvariantError("已付讫状态的应付分录余额必须为零", code="PAYABLE_PAID_BALANCE_NONZERO")
        inv = ctx.get(MmInvoiceVerification, ap.invoice_id)
        if inv is None or inv.status != "POSTED":
            raise InvariantError("未经三单校验过账或处于冻结状态的发票严禁生成应付台账", code="PAYABLE_UNPOSTED_INVOICE")


@erp_mm.invariant
def inv_po_approval_and_qty_consistency(ctx: ReadContext) -> None:
    """采购订单审批与收票守恒红线：审批人与制单人必须职责分离，且退货与开票不得超净收货。"""
    for po in ctx.query(MmPurchaseOrder):
        if po.ordered_qty <= 0 or po.unit_price <= _ZERO:
            raise InvariantError("采购订单数量与单价必须为正", code="PO_LINE_INVALID")
        if po.total_amount != _q2(po.unit_price * po.ordered_qty):
            raise InvariantError("采购订单总额必须等于数量乘以单价", code="PO_TOTAL_MISMATCH")
        if po.returned_qty < 0 or po.received_qty < 0 or po.invoiced_qty < 0:
            raise InvariantError("订单收退货与开票数量不得为负", code="PO_PROGRESS_NEGATIVE")
        if po.returned_qty > po.received_qty:
            raise InvariantError("订单累计退货数量不得超过累计收货数量", code="PO_RETURN_EXCEEDS_RECEIPT")
        net_recv = po.received_qty - po.returned_qty
        if net_recv > po.ordered_qty:
            raise InvariantError("订单净收货数量不得超过订购数量", code="PO_OVER_RECEIVED")
        if po.invoiced_qty > net_recv:
            raise InvariantError("订单已核销发票数量不得超过净收货数量", code="PO_INVOICED_EXCEEDS_NET_GR")
        if po.status in ("APPROVED", "PARTIALLY_RECEIVED", "FULLY_RECEIVED", "CLOSED"):
            if not po.approved_by:
                raise InvariantError("已批准执行订单必须留存审批放行人", code="APPROVER_REQUIRED")
            if po.created_by and po.approved_by == po.created_by:
                raise InvariantError("制单采购员严禁自审本人创建的采购订单", code="SOD_SELF_APPROVAL_FORBIDDEN")


# =====================================================================
# 7. 内部业务岗位（一线经办与二道防线合规严格职责分离）
# =====================================================================
@erp_mm.role
class MmBuyerRole(Role):
    """采购员：负责维护物料主档、创建草稿采购订单、提交送审及撤销未收货订单。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "MmProcurementService.register_material",
        "MmProcurementService.retire_material",
        "MmProcurementService.create_purchase_order",
        "MmProcurementService.submit_purchase_order",
        "MmProcurementService.cancel_purchase_order",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("MmProcurementManagerRole",)

    @sop(trigger="采购员建档与采购下单操作指引")
    def guide(self) -> str:
        """1）先登记采购物料编码与标准单价；2）选择正常合作供应商与生效内控政策创建采购订单草稿；3）提交送审时系统自动核验供应商冻结状态、授信额度与30日拆单合并金额，达大额阈值自动派发采购总监特批待办；4）未发生收货前可撤销订单。本岗位严禁自审订单、冻结解冻供应商、收货或过账发票。"""
        return "规范建档并提交采购订单，严守授信、冻结与大额拆单送审红线。"


@erp_mm.role
class MmProcurementManagerRole(Role):
    """采购经理：负责供应商准入建档、发起冻结供应商解冻申请、审批阈值内订单及清账关闭订单。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "MmProcurementService.register_supplier",
        "MmProcurementService.request_supplier_unfreeze",
        "MmProcurementService.approve_purchase_order",
        "MmProcurementService.reject_purchase_order",
        "MmProcurementService.close_purchase_order",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("MmBuyerRole", "MmComplianceRole")

    @sop(trigger="采购经理供应商准入与订单审批指引")
    def guide(self) -> str:
        """1）登记供应商主档、授信额度与脱敏受保护结算账户；2）仅审批阈值内且非本人制单的采购订单，超阈值或疑似拆单订单必须等待外部采购总监特批；3）冻结供应商需恢复合作时仅可发起解冻申请，须由内控合规岗双人复核生效；4）净收货已全部开票且暂估清零后可关闭短交订单。"""
        return "把关供应商准入与阈值内订单审批，配合二道防线执行双人解冻。"


@erp_mm.role
class MmWarehouseRole(Role):
    """仓库收货员：负责 MIGO 质检合格收货入库、采购退货冲减及分仓调拨移库。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "MmProcurementService.post_goods_receipt",
        "MmProcurementService.post_return_to_supplier",
        "MmProcurementService.post_stock_transfer",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("MmComplianceRole",)

    @sop(trigger="仓库收货员收退货与分仓调拨操作指引")
    def guide(self) -> str:
        """1）仅对已批准且供应商未冻结的采购订单办理收货入库，必须填报有效质检放行单号且质检合格，系统同步更新分仓库存、MAP 均价与 GR/IR 暂估；2）质量缺陷退货执行退货过账，同步扣减库存与冲减 GR/IR 暂估，严禁出现负库存或冲减已开票数量；3）分仓调拨严格校验调出仓充足库存。本岗位严禁修改采购单价或录入发票。"""
        return "凭质检合格单据执行收退货与分仓调拨，严守分仓库存非负红线。"


@erp_mm.role
class MmApAccountantRole(Role):
    """财务应付会计：负责 MIRO 供应商发票三单校验、GR/IR 清减及已核验应付账款付款执行。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "MmProcurementService.verify_invoice",
        "MmProcurementService.pay_payable",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("MmComplianceRole",)

    @sop(trigger="财务应付会计三单校验与付款过账指引")
    def guide(self) -> str:
        """1）支持跨期与分次核销发票，系统严格校验发票数量不得超过未开票净收货数量，且供应商不得处于冻结状态；2）单价偏差在政策容差内自动清减 GR/IR、核算 PPV 并入账应付；超价格容差时整单自动冻结并转外部采购总监特批，严禁绕过审批直接入账；3）仅对未暂挂且正常合作供应商的应付分录执行付款。"""
        return "严守三单数量与价格容差红线，合规办理发票校验与应付付款。"


@erp_mm.role
class MmComplianceRole(Role):
    """内控合规复核专员：独立二道防线，负责内控政策治理、供应商冻结与双人解冻复核、总监特批核销及应付暂挂。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "MmProcurementService.create_policy",
        "MmProcurementService.update_policy",
        "MmProcurementService.retire_policy",
        "MmProcurementService.freeze_supplier",
        "MmProcurementService.approve_supplier_unfreeze",
        "MmProcurementService.blacklist_supplier",
        "MmProcurementService.apply_director_approval_receipt",
        "MmProcurementService.hold_payable",
        "MmProcurementService.release_payable_hold",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("MmProcurementManagerRole", "MmApAccountantRole")

    @sop(trigger="内控合规复核专员二道防线治理指引")
    def guide(self) -> str:
        """与采购制单、订单审批、仓库收货和财务付款严格职责分离（二道防线）：1）维护采购内控政策，严守容差与大额阈值法定上限；2）发现资信或质量风险立即冻结或拉黑供应商并抄送审计监管终端，双人复核解冻申请；3）核销采购总监特批终端返回的审批回执；4）对存疑应付账款执行合规暂挂或核查后解挂。"""
        return "独立履行二道防线政策治理、风险冻结与特批核销职责，不兼办一线交易。"


# =====================================================================
# 8. 核心业务服务（中文表单描述 + Ref 下拉选择器）
# =====================================================================
@erp_mm.service
class MmProcurementService(Service):
    """企业物料采购、仓储计价与三单校验核心受控服务。"""

    # ---------- 政策治理（二道防线合规岗） ----------
    @op(readonly=False, roles=("MmComplianceRole", "admin"))
    def create_policy(
        self,
        tx: TxContext,
        *,
        policy_name: Annotated[str, field(default="中国制造企业标准采购三单校验政策", description="内控政策名称")] = "中国制造企业标准采购三单校验政策",
        valuation_method: Annotated[
            str,
            field(
                default="MAP",
                choices=("MAP", "STANDARD"),
                choice_labels={"MAP": "移动加权平均价", "STANDARD": "标准价核算"},
                description="库存计价方式",
            ),
        ] = "MAP",
        price_tolerance_pct: Annotated[Decimal, field(default=Decimal("2.00"), description="发票价格容差上限百分比（0至5之间）")] = Decimal("2.00"),
        large_po_threshold: Annotated[Decimal, field(default=Decimal("500000.00"), description="大额订单总监特批阈值（元，不超过100万）")] = Decimal("500000.00"),
        split_po_window_days: Annotated[int, field(default=30, description="拆单合并统计窗口天数（7至90天）")] = 30,
    ) -> dict[str, Any]:
        """创建采购内控政策：建立容差与大额特批法定红线参数档。"""
        p = MmPolicy(
            policy_name=policy_name.strip() or "中国制造企业标准采购三单校验政策",
            valuation_method=valuation_method,
            price_tolerance_pct=_q2(price_tolerance_pct),
            qty_tolerance_pct=_ZERO,
            large_po_threshold=_q2(large_po_threshold),
            split_po_window_days=split_po_window_days,
            require_director_approval=True,
            allow_negative_stock=False,
            effective_from=_as_utc(tx.now),
        )
        tx.add(p)
        return {
            "内控政策编号": p.id,
            "政策名称": p.policy_name,
            "政策状态": _st_label(MmPolicy, p.status),
        }

    @op(readonly=False, roles=("MmComplianceRole", "admin"))
    def update_policy(
        self,
        tx: TxContext,
        *,
        policy_id: Annotated[Ref.where(MmPolicy, status="ACTIVE"), field(description="生效中的内控政策")],
        price_tolerance_pct: Annotated[Decimal, field(default=Decimal("2.00"), description="调整后价格容差上限百分比")] = Decimal("2.00"),
        qty_tolerance_pct: Annotated[Decimal, field(default=Decimal("0.00"), description="调整后数量超收容差百分比（法定锁定0）")] = Decimal("0.00"),
        large_po_threshold: Annotated[Decimal, field(default=Decimal("500000.00"), description="调整后大额订单特批阈值（元）")] = Decimal("500000.00"),
        require_director_approval: Annotated[bool, field(default=True, description="启用外部总监特批开关（法定锁定）")] = True,
        allow_negative_stock: Annotated[bool, field(default=False, description="允许分仓负库存开关（法定禁止）")] = False,
    ) -> dict[str, Any]:
        """调整采购内控政策：违规突破法定红线参数将被系统硬拦截。"""
        p = tx.require(MmPolicy, policy_id)
        if p.status != "ACTIVE":
            raise InvariantError("已废止的内控政策禁止修改", code="POLICY_RETIRED")
        p.price_tolerance_pct = _q2(price_tolerance_pct)
        p.qty_tolerance_pct = _q2(qty_tolerance_pct)
        p.large_po_threshold = _q2(large_po_threshold)
        p.require_director_approval = require_director_approval
        p.allow_negative_stock = allow_negative_stock
        return {
            "内控政策编号": p.id,
            "价格容差上限（%）": f"{p.price_tolerance_pct:.2f}",
            "大额订单特批阈值（元）": _fmt_amt(p.large_po_threshold),
        }

    @op(readonly=False, roles=("MmComplianceRole", "admin"))
    def retire_policy(
        self,
        tx: TxContext,
        *,
        policy_id: Annotated[Ref.where(MmPolicy, status="ACTIVE"), field(description="待废止的内控政策")],
    ) -> dict[str, Any]:
        """废止历史内控政策：废止后禁止新采购订单继续引用。"""
        p = tx.require(MmPolicy, policy_id)
        if p.status != "ACTIVE":
            raise InvariantError("该政策已处于废止状态", code="POLICY_ALREADY_RETIRED")
        p.status = "RETIRED"
        p.effective_to = _as_utc(tx.now)
        return {"内控政策编号": p.id, "政策状态": _st_label(MmPolicy, p.status)}

    # ---------- 供应商主档与冻结/双人解冻治理 ----------
    @op(readonly=False, roles=("MmProcurementManagerRole", "admin"))
    def register_supplier(
        self,
        tx: TxContext,
        *,
        name: Annotated[str, field(description="供应商全称")],
        credit_limit: Annotated[Decimal, field(default=Decimal("2000000.00"), description="采购授信额度（元）")] = Decimal("2000000.00"),
        bank_account: Annotated[str, field(default="6222021001123456789", description="供应商结算银行账户（入库自动脱敏隐藏）")] = "6222021001123456789",
    ) -> dict[str, Any]:
        """登记供应商主档：建档授信额度并对结算银行账户实施脱敏保护。"""
        clean_name = name.strip()
        if not clean_name:
            raise InvariantError("供应商名称不能为空", code="SUPPLIER_NAME_REQUIRED")
        limit = _q2(credit_limit)
        if limit <= _ZERO:
            raise InvariantError("供应商授信额度必须大于零", code="CREDIT_LIMIT_INVALID")
        sup = MmSupplier(
            name=clean_name,
            credit_limit=limit,
            bank_account_secret=bank_account.strip() or None,
            status="ACTIVE",
        )
        tx.add(sup)
        return {
            "供应商编号": sup.id,
            "供应商全称": sup.name,
            "供应商状态": _st_label(MmSupplier, sup.status),
        }

    @op(readonly=False, roles=("MmComplianceRole", "admin"))
    def freeze_supplier(
        self,
        tx: TxContext,
        *,
        supplier_id: Annotated[Ref.where(MmSupplier, status="ACTIVE"), field(description="待冻结供应商")],
        reason: Annotated[str, field(description="冻结原因说明")],
    ) -> dict[str, Any]:
        """冻结风险供应商：全链路阻断下单、收货、发票校验与付款并抄送审计预警。"""
        sup = tx.require(MmSupplier, supplier_id)
        if sup.status != "ACTIVE":
            raise InvariantError("仅正常合作状态的供应商可执行冻结", code="SUPPLIER_NOT_ACTIVE")
        if not reason.strip():
            raise InvariantError("冻结供应商必须填写明确原因", code="FREEZE_REASON_REQUIRED")
        sup.status = "FROZEN"
        sup.freeze_reason = reason.strip()
        sup.unfreeze_requester_tag = None
        aud = MmAuditAlertWorkItem(
            item_id=tx.generate_id(MmAuditAlertWorkItem),
            title=f"供应商冻结备案·{sup.id}",
            target_label=sup.name,
            alert_type="SUPPLIER_FROZEN",
            target_ref_id=sup.id,
            detail_note=f"供应商「{sup.name}」({sup.id}) 已执行风险冻结：{sup.freeze_reason}",
            from_role=tx.actor.role,
            reply_role="MmComplianceRole",
            to_target="AuditSupervisionTerminal",
            operation="内控合规预警备案",
            summary=f"【供应商冻结备案】{sup.id} · {sup.name}",
            payload={"供应商编号": sup.id, "供应商名称": sup.name, "冻结原因": sup.freeze_reason},
        )
        tx.add(aud)
        return {
            "供应商编号": sup.id,
            "供应商全称": sup.name,
            "供应商状态": _st_label(MmSupplier, sup.status),
            "内控预警工单号": aud.item_id,
        }

    @op(readonly=False, roles=("MmProcurementManagerRole", "admin"))
    def request_supplier_unfreeze(
        self,
        tx: TxContext,
        *,
        supplier_id: Annotated[Ref.where(MmSupplier, status="FROZEN"), field(description="已冻结供应商")],
        rectification_note: Annotated[str, field(description="供应商整改验收说明")],
    ) -> dict[str, Any]:
        """发起供应商解冻申请：记录一线发起人并提交二道防线合规岗双人复核。"""
        sup = tx.require(MmSupplier, supplier_id)
        if sup.status != "FROZEN":
            raise InvariantError("仅已冻结状态的供应商可申请解冻", code="SUPPLIER_NOT_FROZEN")
        if not rectification_note.strip():
            raise InvariantError("申请解冻必须填写整改验收说明", code="RECTIFICATION_NOTE_REQUIRED")
        sup.status = "UNFREEZE_PENDING"
        sup.unfreeze_requester_tag = tx.actor.actor_id
        sup.freeze_reason = f"申请解冻：{rectification_note.strip()}"
        return {
            "供应商编号": sup.id,
            "供应商全称": sup.name,
            "供应商状态": _st_label(MmSupplier, sup.status),
        }

    @op(readonly=False, roles=("MmComplianceRole", "admin"))
    def approve_supplier_unfreeze(
        self,
        tx: TxContext,
        *,
        supplier_id: Annotated[Ref.where(MmSupplier, status="UNFREEZE_PENDING"), field(description="待复核解冻的供应商")],
        approve: Annotated[bool, field(default=True, description="是否批准恢复正常合作")] = True,
        review_note: Annotated[str, field(default="整改复核通过，准予恢复合作", description="合规双人复核意见")] = "整改复核通过，准予恢复合作",
    ) -> dict[str, Any]:
        """双人复核供应商解冻：强制校验复核人与发起人职责分离。"""
        sup = tx.require(MmSupplier, supplier_id)
        if sup.status != "UNFREEZE_PENDING":
            raise InvariantError("仅解冻待复核状态的供应商可执行复核", code="SUPPLIER_NOT_UNFREEZE_PENDING")
        if sup.unfreeze_requester_tag and sup.unfreeze_requester_tag == tx.actor.actor_id:
            raise InvariantError("解冻复核人与发起人不得为同一人，严禁单人自审解冻", code="DUAL_UNFREEZE_REQUIRED")
        if approve:
            sup.status = "ACTIVE"
            sup.freeze_reason = f"已解冻：{review_note.strip()}"
        else:
            sup.status = "FROZEN"
            sup.freeze_reason = f"解冻驳回：{review_note.strip()}"
        sup.unfreeze_requester_tag = None
        return {
            "供应商编号": sup.id,
            "供应商全称": sup.name,
            "供应商状态": _st_label(MmSupplier, sup.status),
        }

    @op(readonly=False, roles=("MmComplianceRole", "admin"))
    def blacklist_supplier(
        self,
        tx: TxContext,
        *,
        supplier_id: Annotated[
            Ref.where(MmSupplier, status__in=("ACTIVE", "FROZEN", "UNFREEZE_PENDING")),
            field(description="待列入永久黑名单的供应商"),
        ],
        reason: Annotated[str, field(description="永久拉黑事实依据")],
    ) -> dict[str, Any]:
        """列入供应商永久黑名单：不可逆阻断一切后续采购、收货与结算交易。"""
        sup = tx.require(MmSupplier, supplier_id)
        if sup.status == "BLACKLISTED":
            raise InvariantError("该供应商已在永久黑名单中", code="SUPPLIER_ALREADY_BLACKLISTED")
        if not reason.strip():
            raise InvariantError("列入永久黑名单必须填写事实依据", code="BLACKLIST_REASON_REQUIRED")
        sup.status = "BLACKLISTED"
        sup.freeze_reason = f"永久黑名单：{reason.strip()}"
        sup.unfreeze_requester_tag = None
        return {
            "供应商编号": sup.id,
            "供应商全称": sup.name,
            "供应商状态": _st_label(MmSupplier, sup.status),
        }

    # ---------- 物料主档与采购订单生命周期 ----------
    @op(readonly=False, roles=("MmBuyerRole", "admin"))
    def register_material(
        self,
        tx: TxContext,
        *,
        material_code: Annotated[str, field(description="物料编码（如 RM-320）")],
        name: Annotated[str, field(description="物料名称")],
        unit: Annotated[str, field(default="件", description="基本计量单位")] = "件",
        standard_price: Annotated[Decimal, field(default=Decimal("30.00"), description="标准计划单价（元）")] = Decimal("30.00"),
    ) -> dict[str, Any]:
        """登记物料主档：维护物料编码、计量单位与标准计划单价。"""
        code = material_code.strip().upper()
        clean_name = name.strip()
        if not code or not clean_name:
            raise InvariantError("物料编码与物料名称均不能为空", code="MATERIAL_INPUT_REQUIRED")
        if tx.query(MmMaterial, material_code=code):
            raise InvariantError(f"物料编码「{code}」已存在，请勿重复建档", code="DUPLICATE_MATERIAL_CODE")
        std_p = _q2(standard_price)
        if std_p <= _ZERO:
            raise InvariantError("标准计划单价必须大于零", code="STANDARD_PRICE_INVALID")
        mat = MmMaterial(material_code=code, name=clean_name, unit=unit.strip() or "件", standard_price=std_p)
        tx.add(mat)
        return {
            "物料主档编号": mat.id,
            "物料编码": mat.material_code,
            "物料名称": mat.name,
        }

    @op(readonly=False, roles=("MmBuyerRole", "admin"))
    def retire_material(
        self,
        tx: TxContext,
        *,
        material_id: Annotated[Ref.where(MmMaterial, status="ACTIVE"), field(description="待停用的物料主档")],
    ) -> dict[str, Any]:
        """停用过期物料主档：停用后禁止新采购订单继续选用。"""
        mat = tx.require(MmMaterial, material_id)
        if mat.status != "ACTIVE":
            raise InvariantError("该物料已处于停用状态", code="MATERIAL_ALREADY_RETIRED")
        mat.status = "RETIRED"
        return {
            "物料主档编号": mat.id,
            "物料状态": _st_label(MmMaterial, mat.status),
        }

    @op(readonly=False, roles=("MmBuyerRole", "admin"))
    def create_purchase_order(
        self,
        tx: TxContext,
        *,
        supplier_id: Annotated[Ref.where(MmSupplier, status="ACTIVE"), field(description="正常合作供应商")],
        material_id: Annotated[Ref.where(MmMaterial, status="ACTIVE"), field(description="采购物料")],
        policy_id: Annotated[Ref.where(MmPolicy, status="ACTIVE"), field(description="适用内控政策")],
        warehouse_code: Annotated[str, field(default="W01", description="指定收货分仓编码（如 W01）")] = "W01",
        ordered_qty: Annotated[int, field(description="采购数量（正整数）")],
        unit_price: Annotated[Decimal, field(description="采购不含税单价（元）")],
    ) -> dict[str, Any]:
        """创建采购订单草稿：校验供应商与政策有效性并计算订单总额。"""
        sup = tx.require(MmSupplier, supplier_id)
        if sup.status != "ACTIVE":
            raise InvariantError("供应商已冻结或列入黑名单，严禁创建采购订单", code="SUPPLIER_FROZEN_OR_BLOCKED")
        mat = tx.require(MmMaterial, material_id)
        if mat.status != "ACTIVE":
            raise InvariantError("所选物料已停用，禁止下单", code="MATERIAL_INACTIVE")
        pol = tx.require(MmPolicy, policy_id)
        if pol.status != "ACTIVE":
            raise InvariantError("所选内控政策已废止，禁止引用", code="POLICY_NOT_ACTIVE")
        wh = warehouse_code.strip().upper()
        if not wh:
            raise InvariantError("必须指定收货分仓编码", code="WAREHOUSE_REQUIRED")
        price = _q2(unit_price)
        if ordered_qty <= 0 or price <= _ZERO:
            raise InvariantError("采购数量与单价必须大于零", code="PO_LINE_INVALID")
        total = _q2(price * ordered_qty)
        po = MmPurchaseOrder(
            supplier_id=sup.id,
            material_id=mat.id,
            policy_id=pol.id,
            material_name=mat.name,
            order_label=f"总额¥{total:,.2f}",
            warehouse_code=wh,
            ordered_qty=ordered_qty,
            unit_price=price,
            total_amount=total,
            created_by=tx.actor.actor_id,
            status="DRAFT",
        )
        tx.add(po)
        return {
            "采购订单编号": po.id,
            "订单不含税总额（元）": _fmt_amt(po.total_amount),
            "订单状态": _st_label(MmPurchaseOrder, po.status),
        }

    @op(readonly=False, roles=("MmBuyerRole", "admin"))
    def submit_purchase_order(
        self,
        tx: TxContext,
        *,
        po_id: Annotated[
            Ref.where(MmPurchaseOrder, status="DRAFT", price_field=""),
            field(description="草稿采购订单"),
        ],
        director_actor_id: Annotated[
            str,
            field(
                default="",
                description="指定特批采购总监（选填，仅限采购总监特批终端人员；留空派发至采购总监公共池）",
            ),
        ] = "",
    ) -> dict[str, Any]:
        """提交采购订单送审：拦截冻结供应商与超授信，并按大额或拆单合并金额路由总监特批。"""
        po = tx.require(MmPurchaseOrder, po_id)
        if po.status != "DRAFT":
            raise InvariantError("仅草稿状态的采购订单可提交送审", code="PO_NOT_DRAFT")
        sup = tx.require(MmSupplier, po.supplier_id)
        if sup.status != "ACTIVE":
            raise InvariantError("供应商已冻结或列入黑名单，严禁提交采购订单", code="SUPPLIER_FROZEN_OR_BLOCKED")
        pol = tx.require(MmPolicy, po.policy_id)
        if pol.status != "ACTIVE":
            raise InvariantError("关联内控政策已废止，请重新建单引用生效政策", code="POLICY_NOT_ACTIVE")
        assignee = _normalize_director_assignee(director_actor_id, tx.actor.actor_id)
        exposure = _active_supplier_committed_amount(
            tx,
            supplier_id=sup.id,
            exclude_po_id=po.id,
            current_amount=po.total_amount,
        )
        if exposure > sup.credit_limit:
            raise InvariantError(
                f"供应商「{sup.name}」在途采购敞口 {exposure} 元超过授信额度 {sup.credit_limit} 元，禁止提交",
                code="CREDIT_LIMIT_EXCEEDED",
            )
        rolling_total = _rolling_window_amount(
            tx,
            supplier_id=sup.id,
            material_id=po.material_id,
            window_days=pol.split_po_window_days,
            exclude_po_id=po.id,
            current_amount=po.total_amount,
        )
        po.submitted_at = _as_utc(tx.now)
        is_single_large = po.total_amount >= pol.large_po_threshold
        is_split_large = (not is_single_large) and (rolling_total >= pol.large_po_threshold)
        if pol.require_director_approval and (is_single_large or is_split_large):
            kind = "LARGE_PO" if is_single_large else "SPLIT_PO"
            trigger_amt = po.total_amount if is_single_large else rolling_total
            wi = MmDirectorApprovalWorkItem(
                item_id=tx.generate_id(MmDirectorApprovalWorkItem),
                title=(f"大额采购特批·{po.id}" if is_single_large else f"拆单合并特批·{po.id}"),
                amount_label=f"总额¥{trigger_amt:,.2f}",
                approval_kind=kind,
                po_id=po.id,
                trigger_amount=trigger_amt,
                from_role=tx.actor.role,
                reply_role="MmComplianceRole",
                to_target="DirectorApprovalTerminal",
                assignee_actor_id=assignee,
                operation="采购例外特批签审",
                summary=(
                    f"【大额订单特批】{po.id} · {po.material_name} · {po.total_amount:,.2f} 元"
                    if is_single_large
                    else f"【拆单合并超阈值特批】{po.id} · {pol.split_po_window_days}日累计 {rolling_total:,.2f} 元"
                ),
                payload={
                    "采购订单编号": po.id,
                    "供应商名称": sup.name,
                    "物料名称": po.material_name,
                    "本单金额（元）": _fmt_amt(po.total_amount),
                    "窗口累计金额（元）": _fmt_amt(rolling_total),
                    "特批阈值（元）": _fmt_amt(pol.large_po_threshold),
                },
            )
            tx.add(wi)
            po.status = "AWAITING_DIRECTOR"
            audit_id: str | None = None
            if is_split_large:
                aud = _emit_audit_alert(
                    tx,
                    alert_type="SPLIT_PO_DETECTED",
                    target_ref_id=po.id,
                    title=f"拆单超阈值预警·{po.id}",
                    target_label=f"累计¥{rolling_total:,.2f}",
                    detail_note=(
                        f"供应商「{sup.name}」物料「{po.material_name}」在 {pol.split_po_window_days} 天内"
                        f"拆分订单累计达 {rolling_total:,.2f} 元（阈值 {pol.large_po_threshold:,.2f} 元），已自动拦截并转采购总监特批"
                    ),
                    summary=f"【拆单超阈值拦截】{po.id} · 累计 {rolling_total:,.2f} 元",
                    payload={
                        "采购订单编号": po.id,
                        "供应商名称": sup.name,
                        "窗口累计金额（元）": _fmt_amt(rolling_total),
                    },
                )
                audit_id = aud.item_id
            out: dict[str, Any] = {
                "采购订单编号": po.id,
                "订单状态": _st_label(MmPurchaseOrder, po.status),
                "特批类别": MmDirectorApprovalWorkItem.__oo_fields__["approval_kind"].choice_labels.get(kind, kind),
                "总监特批工单号": wi.item_id,
            }
            if audit_id:
                out["内控预警工单号"] = audit_id
            return out
        po.status = "SUBMITTED"
        return {
            "采购订单编号": po.id,
            "订单状态": _st_label(MmPurchaseOrder, po.status),
        }

    @op(readonly=False, roles=("MmProcurementManagerRole", "admin"))
    def approve_purchase_order(
        self,
        tx: TxContext,
        *,
        po_id: Annotated[
            Ref.where(MmPurchaseOrder, status="SUBMITTED", price_field=""),
            field(description="待经理审批采购订单"),
        ],
        note: Annotated[str, field(default="单价与交期合理，同意采购执行", description="审批意见")] = "单价与交期合理，同意采购执行",
    ) -> dict[str, Any]:
        """审批阈值内采购订单：强制校验职责分离、供应商状态与大额拆单红线。"""
        po = tx.require(MmPurchaseOrder, po_id)
        if po.status != "SUBMITTED":
            raise InvariantError("仅待经理审批状态的订单可由采购经理直接审批", code="PO_NOT_SUBMITTED")
        if po.created_by and po.created_by == tx.actor.actor_id:
            raise InvariantError("制单采购员严禁自审本人创建的采购订单", code="SOD_SELF_APPROVAL_FORBIDDEN")
        sup = tx.require(MmSupplier, po.supplier_id)
        if sup.status != "ACTIVE":
            raise InvariantError("供应商已冻结或列入黑名单，禁止批准订单", code="SUPPLIER_FROZEN_OR_BLOCKED")
        pol = tx.require(MmPolicy, po.policy_id)
        rolling_total = _rolling_window_amount(
            tx,
            supplier_id=sup.id,
            material_id=po.material_id,
            window_days=pol.split_po_window_days,
            exclude_po_id=po.id,
            current_amount=po.total_amount,
        )
        if pol.require_director_approval and (
            po.total_amount >= pol.large_po_threshold or rolling_total >= pol.large_po_threshold
        ):
            raise InvariantError("订单或窗口累计金额已达大额阈值，必须由外部采购总监特批", code="DIRECTOR_APPROVAL_REQUIRED")
        po.status = "APPROVED"
        po.approved_by = tx.actor.actor_id
        po.approved_at = _as_utc(tx.now)
        po.director_approval_note = note.strip()
        return {
            "采购订单编号": po.id,
            "订单状态": _st_label(MmPurchaseOrder, po.status),
            "审批意见": po.director_approval_note,
        }

    @op(readonly=False, roles=("MmProcurementManagerRole", "admin"))
    def reject_purchase_order(
        self,
        tx: TxContext,
        *,
        po_id: Annotated[
            Ref.where(MmPurchaseOrder, status="SUBMITTED", price_field=""),
            field(description="待经理审批采购订单"),
        ],
        reason: Annotated[str, field(default="报价偏高，退回重新议价", description="否决原因")] = "报价偏高，退回重新议价",
    ) -> dict[str, Any]:
        """否决待审批采购订单：终止执行并留存审批驳回意见。"""
        po = tx.require(MmPurchaseOrder, po_id)
        if po.status != "SUBMITTED":
            raise InvariantError("仅待经理审批状态的订单可否决", code="PO_NOT_SUBMITTED")
        po.status = "REJECTED"
        po.director_approval_note = f"经理否决：{reason.strip()}"
        return {
            "采购订单编号": po.id,
            "订单状态": _st_label(MmPurchaseOrder, po.status),
        }

    @op(readonly=False, roles=("MmBuyerRole", "admin"))
    def cancel_purchase_order(
        self,
        tx: TxContext,
        *,
        po_id: Annotated[
            Ref.where(
                MmPurchaseOrder,
                status__in=("DRAFT", "SUBMITTED", "AWAITING_DIRECTOR", "APPROVED"),
                price_field="",
            ),
            field(description="待撤销采购订单"),
        ],
        reason: Annotated[str, field(default="业务需求取消", description="撤销原因")] = "业务需求取消",
    ) -> dict[str, Any]:
        """撤销未收货采购订单：同步取消在途总监特批待办并禁止撤销已收货或已关闭订单。"""
        po = tx.require(MmPurchaseOrder, po_id)
        if po.status not in ("DRAFT", "SUBMITTED", "AWAITING_DIRECTOR", "APPROVED"):
            raise InvariantError("当前订单状态不允许撤销（已收货或已终态订单不可撤销）", code="CANCEL_NOT_ALLOWED")
        if po.received_qty > 0 or po.invoiced_qty > 0:
            raise InvariantError("已发生收货或开票的订单严禁直接撤销，请走采购退货流程", code="CANCEL_HAS_MOVEMENTS")
        for wi in tx.query(MmDirectorApprovalWorkItem, po_id=po.id):
            if wi.status in ("OPEN", "IN_PROGRESS"):
                wi.status = "CANCELLED"
                wi.resolution = f"关联订单已撤销：{reason.strip()}"
                wi.applied = True
        po.status = "CANCELLED"
        po.director_approval_note = f"已撤销：{reason.strip()}"
        return {
            "采购订单编号": po.id,
            "订单状态": _st_label(MmPurchaseOrder, po.status),
        }

    @op(readonly=False, roles=("MmComplianceRole", "admin"))
    def apply_director_approval_receipt(
        self,
        tx: TxContext,
        *,
        item_id: Annotated[
            Ref.where(MmDirectorApprovalWorkItem, status__in=("COMPLETED", "REJECTED"), applied=False),
            field(description="已办结待核销的总监特批工单"),
        ],
    ) -> dict[str, Any]:
        """核销采购总监特批回执：按外部总监签批结论放行或驳回大额订单与超容差发票。"""
        wi = tx.require(MmDirectorApprovalWorkItem, item_id)
        if wi.status not in ("COMPLETED", "REJECTED"):
            raise InvariantError("采购总监特批工单尚未在终端办结，无法核销", code="APPROVAL_WORKITEM_NOT_DONE")
        if wi.applied:
            raise InvariantError("该总监特批回执已完成核销，严禁重复过账", code="APPROVAL_ALREADY_APPLIED")
        res = wi.result_payload if isinstance(wi.result_payload, dict) else {}
        is_approved = (wi.status == "COMPLETED") and bool(res.get("approved", True))
        comment = str(res.get("comment") or wi.resolution or ("总监批准放行" if is_approved else "总监驳回")).strip()
        approver_tag = wi.claimed_by or wi.assignee_actor_id or "organ:directorapprovalterminal_01"
        po = tx.require(MmPurchaseOrder, wi.po_id)
        sup = tx.require(MmSupplier, po.supplier_id)

        if wi.approval_kind in ("LARGE_PO", "SPLIT_PO"):
            if po.status != "AWAITING_DIRECTOR":
                wi.applied = True
                return {
                    "总监特批工单号": wi.item_id,
                    "采购订单编号": po.id,
                    "订单状态": _st_label(MmPurchaseOrder, po.status),
                    "已核销": True,
                }
            if is_approved and sup.status == "ACTIVE":
                po.status = "APPROVED"
                po.approved_by = approver_tag
                po.approved_at = _as_utc(tx.now)
                po.director_approval_note = f"总监特批放行：{comment}"
            else:
                po.status = "REJECTED"
                reason_prefix = "供应商特批期间已冻结自动否决" if (is_approved and sup.status != "ACTIVE") else "总监驳回"
                po.director_approval_note = f"{reason_prefix}：{comment}"
            wi.applied = True
            return {
                "总监特批工单号": wi.item_id,
                "采购订单编号": po.id,
                "订单状态": _st_label(MmPurchaseOrder, po.status),
                "已核销": True,
            }

        # INVOICE_TOLERANCE approval path
        if not wi.invoice_id:
            raise InvariantError("超容差发票特批工单缺少关联发票编号", code="INVOICE_REF_MISSING")
        inv = tx.require(MmInvoiceVerification, wi.invoice_id)
        if inv.status != "BLOCKED_FOR_PAYMENT":
            wi.applied = True
            return {
                "总监特批工单号": wi.item_id,
                "发票校验单号": inv.id,
                "校验状态": _st_label(MmInvoiceVerification, inv.status),
                "已核销": True,
            }
        grir_list = tx.query(MmGrIrLedger, po_id=po.id)
        if not is_approved or sup.status != "ACTIVE" or not grir_list:
            inv.status = "REJECTED"
            reason_prefix = "供应商已冻结自动作废" if (is_approved and sup.status != "ACTIVE") else "总监驳回超容差发票"
            inv.block_reason = f"{reason_prefix}：{comment}"
            wi.applied = True
            return {
                "总监特批工单号": wi.item_id,
                "发票校验单号": inv.id,
                "校验状态": _st_label(MmInvoiceVerification, inv.status),
                "已核销": True,
            }
        grir = grir_list[0]
        remaining_unbilled = (po.received_qty - po.returned_qty) - po.invoiced_qty
        if inv.invoice_qty > remaining_unbilled:
            inv.status = "REJECTED"
            inv.block_reason = f"特批放行时净收货余额不足（剩余 {remaining_unbilled}），自动作废"
            wi.applied = True
            return {
                "总监特批工单号": wi.item_id,
                "发票校验单号": inv.id,
                "校验状态": _st_label(MmInvoiceVerification, inv.status),
                "已核销": True,
            }
        inv.block_reason = f"总监特批解冻放行：{comment}"
        inv.status = "POSTED"
        ap, grir_cleared, po_fully_closed = _post_verified_invoice_accounting(tx, po=po, inv=inv, grir=grir)
        if po_fully_closed:
            po.status = "CLOSED"
            grir.status = "CLOSED"
        elif grir_cleared:
            grir.status = "CLEARED"
        else:
            grir.status = "OPEN"
        wi.applied = True
        return {
            "总监特批工单号": wi.item_id,
            "发票校验单号": inv.id,
            "校验状态": _st_label(MmInvoiceVerification, inv.status),
            "应付分录编号": ap.id,
            "已核销": True,
        }

    # ---------- 仓库收货、退货冲减与分仓调拨（MIGO） ----------
    @op(readonly=False, roles=("MmWarehouseRole", "admin"))
    def post_goods_receipt(
        self,
        tx: TxContext,
        *,
        po_id: Annotated[
            Ref.where(MmPurchaseOrder, status__in=("APPROVED", "PARTIALLY_RECEIVED"), price_field=""),
            field(description="已批准或部分收货采购订单"),
        ],
        quantity: Annotated[int, field(description="本次实收数量（正整数）")],
        accounting_period: Annotated[str, field(default="2026-12", description="收货记账期间（如 2026-11）")] = "2026-12",
        qc_passed: Annotated[bool, field(default=True, description="到货质检是否合格")] = True,
        qc_certificate_no: Annotated[str, field(default="QC-2026-001", description="质检放行单号（合格入库必填）")] = "QC-2026-001",
        note: Annotated[str, field(default="到货点验合格入库", description="收货备注")] = "到货点验合格入库",
    ) -> dict[str, Any]:
        """执行采购收货过账：校验质检放行与供应商未冻结，同步更新分仓 MAP 库存与 GR/IR 暂估。"""
        po = tx.require(MmPurchaseOrder, po_id)
        if po.status not in ("APPROVED", "PARTIALLY_RECEIVED"):
            raise InvariantError("仅已批准执行或部分收货的采购订单允许收货过账", code="GR_PO_STAGE_INVALID")
        sup = tx.require(MmSupplier, po.supplier_id)
        if sup.status != "ACTIVE":
            raise InvariantError("供应商已冻结或列入黑名单，严禁执行收货过账", code="SUPPLIER_FROZEN_OR_BLOCKED")
        if quantity <= 0:
            raise InvariantError("收货数量必须为正整数", code="GR_QTY_INVALID")
        if not qc_passed or not qc_certificate_no.strip():
            raise InvariantError("未经质检合格或缺少有效质检放行单号，严禁强行入库", code="QC_GATE_FAILED")
        net_received = po.received_qty - po.returned_qty
        if net_received + quantity > po.ordered_qty:
            raise InvariantError(
                f"本次收货 {quantity} 将导致净收货 {net_received + quantity} 超过订单数量 {po.ordered_qty}",
                code="GR_OVER_RECEIPT",
            )
        mat = tx.require(MmMaterial, po.material_id)
        pol = tx.require(MmPolicy, po.policy_id)
        now = _as_utc(tx.now)
        gr_amount = _q2(po.unit_price * quantity)

        org = str(tx.actor.rls_tags.get("org_code") or DEFAULT_ORG_CODE)
        gr = MmGoodsReceipt(
            org_code=org,
            po_id=po.id,
            supplier_id=po.supplier_id,
            material_id=mat.id,
            warehouse_code=po.warehouse_code,
            movement_type="RECEIPT",
            quantity=quantity,
            unit_price=po.unit_price,
            amount=gr_amount,
            accounting_period=accounting_period.strip() or "2026-12",
            qc_passed=True,
            qc_certificate_no=qc_certificate_no.strip(),
            note=note.strip(),
            posted_at=now,
        )
        tx.add(gr)

        # 更新分仓库存与计价（MAP 或标准价）
        val_unit_price = mat.standard_price if pol.valuation_method == "STANDARD" else po.unit_price
        stock_add_value = _q2(val_unit_price * quantity)
        existing_stocks = tx.query(MmWarehouseStock, warehouse_code=po.warehouse_code, material_id=mat.id)
        if existing_stocks:
            stk = existing_stocks[0]
            new_qty = stk.on_hand_qty + quantity
            new_val = _q2(stk.stock_value + stock_add_value)
            stk.on_hand_qty = new_qty
            stk.stock_value = new_val
            stk.moving_avg_price = _q2(new_val / Decimal(new_qty))
            stk.updated_at = now
        else:
            stk = MmWarehouseStock(
                warehouse_code=po.warehouse_code,
                material_id=mat.id,
                material_code=mat.material_code,
                material_name=mat.name,
                on_hand_qty=quantity,
                moving_avg_price=_q2(val_unit_price),
                stock_value=stock_add_value,
                updated_at=now,
            )
            tx.add(stk)

        # 更新或新建 GR/IR 暂估台账
        grirs = tx.query(MmGrIrLedger, po_id=po.id)
        if grirs:
            grir = grirs[0]
            grir.accrued_qty += quantity
            grir.accrued_amount = _q2(grir.accrued_amount + gr_amount)
            grir.open_balance = _q2(grir.accrued_amount - grir.reversed_amount - grir.cleared_amount)
            grir.status = "OPEN"
        else:
            grir = MmGrIrLedger(
                po_id=po.id,
                supplier_id=po.supplier_id,
                accrued_qty=quantity,
                returned_qty=0,
                cleared_qty=0,
                accrued_amount=gr_amount,
                reversed_amount=_ZERO,
                cleared_amount=_ZERO,
                open_balance=gr_amount,
                status="OPEN",
            )
            tx.add(grir)

        po.received_qty += quantity
        po.status = "FULLY_RECEIVED" if (po.received_qty - po.returned_qty) == po.ordered_qty else "PARTIALLY_RECEIVED"

        tx.emit_service_call(
            FinanceGlApi,
            "post_gr_accrual",
            params={
                "gr_id": gr.id,
                "po_id": po.id,
                "supplier_id": po.supplier_id,
                "amount": gr_amount,
                "idem_key": f"gl-gr-{gr.id}",
            },
            idempotency_key=f"gl-gr-{gr.id}",
            dead_letter_role="MmComplianceRole",
        )
        tx.emit_service_call(
            WmsWarehouseApi,
            "record_receipt",
            params={
                "movement_id": gr.id,
                "warehouse_code": po.warehouse_code,
                "material_code": mat.material_code,
                "qty": quantity,
                "idem_key": f"wms-gr-{gr.id}",
            },
            idempotency_key=f"wms-gr-{gr.id}",
            dead_letter_role="MmComplianceRole",
        )
        return {
            "收货凭证编号": gr.id,
            "采购订单状态": _st_label(MmPurchaseOrder, po.status),
            "分仓当前在库数量": stk.on_hand_qty,
            "货到票未到暂估未清余额（元）": _fmt_amt(grir.open_balance),
        }

    @op(readonly=False, roles=("MmWarehouseRole", "admin"))
    def post_return_to_supplier(
        self,
        tx: TxContext,
        *,
        po_id: Annotated[
            Ref.where(MmPurchaseOrder, status__in=("PARTIALLY_RECEIVED", "FULLY_RECEIVED"), price_field=""),
            field(description="已收货采购订单"),
        ],
        quantity: Annotated[int, field(description="采购退货数量（正整数）")],
        accounting_period: Annotated[str, field(default="2026-12", description="退货记账期间")] = "2026-12",
        reason: Annotated[str, field(description="质量缺陷或退货原因")],
    ) -> dict[str, Any]:
        """执行采购退货冲减：同步扣减分仓库存并冲减 GR/IR 暂估，严守非负库存与未开票边界。"""
        po = tx.require(MmPurchaseOrder, po_id)
        if po.status not in ("PARTIALLY_RECEIVED", "FULLY_RECEIVED"):
            raise InvariantError("仅已收货且未关闭的采购订单允许执行退货", code="RETURN_PO_STAGE_INVALID")
        if quantity <= 0:
            raise InvariantError("退货数量必须为正整数", code="RETURN_QTY_INVALID")
        if not reason.strip():
            raise InvariantError("采购退货必须填写原因说明", code="RETURN_REASON_REQUIRED")
        net_received = po.received_qty - po.returned_qty
        unbilled_qty = net_received - po.invoiced_qty
        if quantity > unbilled_qty:
            raise InvariantError(
                f"退货数量 {quantity} 超过可冲减未开票净收货数量 {unbilled_qty}，严禁倒挂 GR/IR",
                code="RETURN_EXCEEDS_UNBILLED_GR",
            )
        mat = tx.require(MmMaterial, po.material_id)
        stocks = tx.query(MmWarehouseStock, warehouse_code=po.warehouse_code, material_id=mat.id)
        if not stocks or stocks[0].on_hand_qty < quantity:
            avail = stocks[0].on_hand_qty if stocks else 0
            raise InvariantError(
                f"分仓 {po.warehouse_code} 物料 {mat.material_code} 当前在库仅 {avail}，不足退货 {quantity}，严禁负库存",
                code="STOCK_INSUFFICIENT",
            )
        grirs = tx.query(MmGrIrLedger, po_id=po.id)
        if not grirs:
            raise InvariantError("未找到对应 GR/IR 暂估台账，无法冲减", code="GRIR_NOT_FOUND")
        grir = grirs[0]
        now = _as_utc(tx.now)
        ret_amount = _q2(po.unit_price * quantity)

        org = str(tx.actor.rls_tags.get("org_code") or DEFAULT_ORG_CODE)
        ret = MmGoodsReceipt(
            org_code=org,
            po_id=po.id,
            supplier_id=po.supplier_id,
            material_id=mat.id,
            warehouse_code=po.warehouse_code,
            movement_type="RETURN",
            quantity=quantity,
            unit_price=po.unit_price,
            amount=ret_amount,
            accounting_period=accounting_period.strip() or "2026-12",
            qc_passed=False,
            qc_certificate_no="",
            note=f"采购退货：{reason.strip()}",
            posted_at=now,
        )
        tx.add(ret)

        stk = stocks[0]
        old_qty = stk.on_hand_qty
        new_qty = old_qty - quantity
        if new_qty == 0:
            stk.on_hand_qty = 0
            stk.stock_value = _ZERO
        else:
            if stk.stock_value >= ret_amount:
                new_val = _q2(stk.stock_value - ret_amount)
            else:
                new_val = _q2(stk.stock_value * Decimal(new_qty) / Decimal(old_qty))
            stk.on_hand_qty = new_qty
            stk.stock_value = new_val
            stk.moving_avg_price = _q2(new_val / Decimal(new_qty))
        stk.updated_at = now

        grir.returned_qty += quantity
        grir.reversed_amount = _q2(grir.reversed_amount + ret_amount)
        grir.open_balance = _q2(grir.accrued_amount - grir.reversed_amount - grir.cleared_amount)
        if grir.open_balance == _ZERO and grir.cleared_qty == (grir.accrued_qty - grir.returned_qty):
            grir.status = "CLEARED"

        po.returned_qty += quantity
        new_net = po.received_qty - po.returned_qty
        if new_net == 0:
            po.status = "APPROVED"
        elif new_net < po.ordered_qty:
            po.status = "PARTIALLY_RECEIVED"

        tx.emit_service_call(
            FinanceGlApi,
            "reverse_gr_accrual",
            params={
                "return_id": ret.id,
                "po_id": po.id,
                "supplier_id": po.supplier_id,
                "amount": ret_amount,
                "idem_key": f"gl-ret-{ret.id}",
            },
            idempotency_key=f"gl-ret-{ret.id}",
            dead_letter_role="MmComplianceRole",
        )
        tx.emit_service_call(
            WmsWarehouseApi,
            "record_return",
            params={
                "movement_id": ret.id,
                "warehouse_code": po.warehouse_code,
                "material_code": mat.material_code,
                "qty": quantity,
                "idem_key": f"wms-ret-{ret.id}",
            },
            idempotency_key=f"wms-ret-{ret.id}",
            dead_letter_role="MmComplianceRole",
        )
        return {
            "退货凭证编号": ret.id,
            "采购订单状态": _st_label(MmPurchaseOrder, po.status),
            "分仓当前在库数量": stk.on_hand_qty,
            "货到票未到暂估未清余额（元）": _fmt_amt(grir.open_balance),
        }

    @op(readonly=False, roles=("MmWarehouseRole", "admin"))
    def post_stock_transfer(
        self,
        tx: TxContext,
        *,
        material_id: Annotated[Ref.where(MmMaterial, status="ACTIVE"), field(description="调拨物料")],
        from_warehouse: Annotated[str, field(description="调出分仓编码（如 W01）")],
        to_warehouse: Annotated[str, field(description="调入分仓编码（如 W02）")],
        quantity: Annotated[int, field(description="调拨数量（正整数）")],
    ) -> dict[str, Any]:
        """执行分仓库存调拨：严格校验调出仓充足余额并保持总库存与价值守恒。"""
        src = from_warehouse.strip().upper()
        dst = to_warehouse.strip().upper()
        if not src or not dst or src == dst:
            raise InvariantError("调出分仓与调入分仓必填且不得相同", code="TRANSFER_WAREHOUSE_INVALID")
        if quantity <= 0:
            raise InvariantError("调拨数量必须为正整数", code="TRANSFER_QTY_INVALID")
        mat = tx.require(MmMaterial, material_id)
        src_stocks = tx.query(MmWarehouseStock, warehouse_code=src, material_id=mat.id)
        if not src_stocks or src_stocks[0].on_hand_qty < quantity:
            avail = src_stocks[0].on_hand_qty if src_stocks else 0
            raise InvariantError(
                f"调出分仓 {src} 物料 {mat.material_code} 可用库存仅 {avail}，不足调拨 {quantity}，严禁负库存",
                code="STOCK_INSUFFICIENT",
            )
        src_stk = src_stocks[0]
        now = _as_utc(tx.now)
        if quantity == src_stk.on_hand_qty:
            move_val = src_stk.stock_value
        else:
            move_val = min(src_stk.stock_value, _q2(src_stk.moving_avg_price * quantity))

        src_stk.on_hand_qty -= quantity
        src_stk.stock_value = _ZERO if src_stk.on_hand_qty == 0 else _q2(src_stk.stock_value - move_val)
        if src_stk.on_hand_qty > 0:
            src_stk.moving_avg_price = _q2(src_stk.stock_value / Decimal(src_stk.on_hand_qty))
        src_stk.transfer_seq += 1
        src_stk.updated_at = now
        mv_id = f"TRF-{src_stk.id}-{src_stk.transfer_seq:04d}"

        dst_stocks = tx.query(MmWarehouseStock, warehouse_code=dst, material_id=mat.id)
        if dst_stocks:
            dst_stk = dst_stocks[0]
            dst_stk.on_hand_qty += quantity
            dst_stk.stock_value = _q2(dst_stk.stock_value + move_val)
            dst_stk.moving_avg_price = _q2(dst_stk.stock_value / Decimal(dst_stk.on_hand_qty))
            dst_stk.updated_at = now
        else:
            dst_stk = MmWarehouseStock(
                warehouse_code=dst,
                material_id=mat.id,
                material_code=mat.material_code,
                material_name=mat.name,
                on_hand_qty=quantity,
                moving_avg_price=_q2(move_val / Decimal(quantity)),
                stock_value=move_val,
                updated_at=now,
            )
            tx.add(dst_stk)

        tx.emit_service_call(
            WmsWarehouseApi,
            "record_transfer",
            params={
                "movement_id": mv_id,
                "from_warehouse": src,
                "to_warehouse": dst,
                "material_code": mat.material_code,
                "qty": quantity,
                "idem_key": f"wms-{mv_id}",
            },
            idempotency_key=f"wms-{mv_id}",
            dead_letter_role="MmComplianceRole",
        )
        return {
            "调拨流水编号": mv_id,
            "调出分仓剩余数量": src_stk.on_hand_qty,
            "调入分仓当前数量": dst_stk.on_hand_qty,
        }

    # ---------- 供应商发票三单校验（MIRO）与应付付款 ----------
    @op(readonly=False, roles=("MmApAccountantRole", "admin"))
    def verify_invoice(
        self,
        tx: TxContext,
        *,
        po_id: Annotated[
            Ref.where(MmPurchaseOrder, status__in=("PARTIALLY_RECEIVED", "FULLY_RECEIVED"), price_field=""),
            field(description="已收货采购订单"),
        ],
        invoice_no: Annotated[str, field(description="增值税专用发票号码（如 FP-202612-001）")],
        invoice_qty: Annotated[int, field(description="发票开票数量（正整数）")],
        invoice_unit_price: Annotated[Decimal, field(description="发票不含税单价（元）")],
        accounting_period: Annotated[str, field(default="2026-12", description="发票记账期间（如 2026-12）")] = "2026-12",
        director_actor_id: Annotated[
            str,
            field(
                default="",
                description="超容差特批指定采购总监（选填，仅限采购总监特批终端人员；留空派发至采购总监公共池）",
            ),
        ] = "",
    ) -> dict[str, Any]:
        """执行供应商发票三单校验：支持跨期分次清减，超数量红线硬拦截，超价格容差冻结并派发总监特批。"""
        po = tx.require(MmPurchaseOrder, po_id)
        if po.status not in ("PARTIALLY_RECEIVED", "FULLY_RECEIVED"):
            raise InvariantError("仅已收货且未关闭的采购订单可执行发票三单校验", code="IV_PO_STAGE_INVALID")
        sup = tx.require(MmSupplier, po.supplier_id)
        if sup.status != "ACTIVE":
            raise InvariantError("供应商已冻结或列入黑名单，严禁办理发票校验过账", code="SUPPLIER_FROZEN_OR_BLOCKED")
        assignee = _normalize_director_assignee(director_actor_id, tx.actor.actor_id)
        inv_code = invoice_no.strip().upper()
        if not inv_code:
            raise InvariantError("增值税专用发票号码不能为空", code="INVOICE_NO_REQUIRED")
        if any(
            row.status != "REJECTED"
            for row in tx.query(MmInvoiceVerification, supplier_id=sup.id, invoice_no=inv_code)
        ):
            raise InvariantError(f"发票号码「{inv_code}」已在本供应商下录入，严禁重复校验入账", code="DUPLICATE_INVOICE_NO")
        inv_price = _q2(invoice_unit_price)
        if invoice_qty <= 0 or inv_price <= _ZERO:
            raise InvariantError("发票数量与不含税单价必须大于零", code="IV_LINE_INVALID")

        net_received = po.received_qty - po.returned_qty
        remaining_unbilled = net_received - po.invoiced_qty
        if invoice_qty > remaining_unbilled:
            raise InvariantError(
                f"发票数量 {invoice_qty} 超过订单剩余未开票净收货数量 {remaining_unbilled}，严禁超量开票核销",
                code="INVOICE_QTY_EXCEEDS_NET_GR",
            )
        grirs = tx.query(MmGrIrLedger, po_id=po.id)
        if not grirs:
            raise InvariantError("订单尚无 MIGO 收货暂估台账，禁止发票校验", code="GRIR_NOT_FOUND")
        grir = grirs[0]
        pol = tx.require(MmPolicy, po.policy_id)

        inv_amount = _q2(inv_price * invoice_qty)
        po_expected = _q2(po.unit_price * invoice_qty)
        ppv = _q2(inv_amount - po_expected)
        variance_pct = _q2(abs(inv_price - po.unit_price) * _HUNDRED / po.unit_price)

        org = str(tx.actor.rls_tags.get("org_code") or DEFAULT_ORG_CODE)
        if variance_pct > pol.price_tolerance_pct:
            inv = MmInvoiceVerification(
                org_code=org,
                po_id=po.id,
                supplier_id=sup.id,
                invoice_no=inv_code,
                accounting_period=accounting_period.strip() or "2026-12",
                invoice_qty=invoice_qty,
                invoice_unit_price=inv_price,
                invoice_amount=inv_amount,
                po_expected_amount=po_expected,
                ppv_amount=ppv,
                variance_pct=variance_pct,
                block_reason=f"单价偏差 {variance_pct}% 超过政策容差上限 {pol.price_tolerance_pct}%，已整单冻结等待采购总监特批",
                status="BLOCKED_FOR_PAYMENT",
                posted_at=None,
            )
            tx.add(inv)
            wi = MmDirectorApprovalWorkItem(
                item_id=tx.generate_id(MmDirectorApprovalWorkItem),
                title=f"超容差发票特批·{inv.id}",
                amount_label=f"发票¥{inv_amount:,.2f}",
                approval_kind="INVOICE_TOLERANCE",
                po_id=po.id,
                invoice_id=inv.id,
                trigger_amount=inv_amount,
                from_role=tx.actor.role,
                reply_role="MmComplianceRole",
                to_target="DirectorApprovalTerminal",
                assignee_actor_id=assignee,
                operation="采购例外特批签审",
                summary=f"【超容差发票特批】{inv.id} · 偏差 {variance_pct}%（上限 {pol.price_tolerance_pct}%）· 差额 {ppv:,.2f} 元",
                payload={
                    "发票校验单号": inv.id,
                    "发票号码": inv.invoice_no,
                    "采购订单编号": po.id,
                    "发票金额（元）": _fmt_amt(inv_amount),
                    "价格差异PPV（元）": _fmt_amt(ppv),
                    "偏差幅度（%）": f"{variance_pct:.2f}",
                },
            )
            tx.add(wi)
            aud = _emit_audit_alert(
                tx,
                alert_type="INVOICE_BLOCKED",
                target_ref_id=inv.id,
                title=f"超容差发票冻结·{inv.id}",
                target_label=f"偏差{variance_pct}%",
                detail_note=f"发票 {inv.invoice_no}（{inv.id}）单价偏差 {variance_pct}% 超容差 {pol.price_tolerance_pct}%，已冻结并转总监特批",
                summary=f"【超容差发票冻结】{inv.id} · 偏差 {variance_pct}%",
                payload={"发票校验单号": inv.id, "采购订单编号": po.id, "价格差异PPV（元）": _fmt_amt(ppv)},
            )
            return {
                "发票校验单号": inv.id,
                "校验状态": _st_label(MmInvoiceVerification, inv.status),
                "单价偏差幅度（%）": f"{variance_pct:.2f}",
                "采购价格差异（元）": _fmt_amt(ppv),
                "总监特批工单号": wi.item_id,
                "内控预警工单号": aud.item_id,
            }

        inv = MmInvoiceVerification(
            org_code=org,
            po_id=po.id,
            supplier_id=sup.id,
            invoice_no=inv_code,
            accounting_period=accounting_period.strip() or "2026-12",
            invoice_qty=invoice_qty,
            invoice_unit_price=inv_price,
            invoice_amount=inv_amount,
            po_expected_amount=po_expected,
            ppv_amount=ppv,
            variance_pct=variance_pct,
            block_reason="容差内自动校验通过",
            status="POSTED",
            posted_at=_as_utc(tx.now),
        )
        tx.add(inv)
        ap, grir_cleared, po_fully_closed = _post_verified_invoice_accounting(tx, po=po, inv=inv, grir=grir)
        if po_fully_closed:
            po.status = "CLOSED"
            grir.status = "CLOSED"
        elif grir_cleared:
            grir.status = "CLEARED"
        else:
            grir.status = "OPEN"
        return {
            "发票校验单号": inv.id,
            "校验状态": _st_label(MmInvoiceVerification, inv.status),
            "应付分录编号": ap.id,
            "采购价格差异（元）": _fmt_amt(inv.ppv_amount),
            "货到票未到暂估未清余额（元）": _fmt_amt(grir.open_balance),
            "采购订单状态": _st_label(MmPurchaseOrder, po.status),
        }

    @op(readonly=False, roles=("MmProcurementManagerRole", "admin"))
    def close_purchase_order(
        self,
        tx: TxContext,
        *,
        po_id: Annotated[
            Ref.where(MmPurchaseOrder, status__in=("PARTIALLY_RECEIVED", "FULLY_RECEIVED"), price_field=""),
            field(description="已清账待关闭采购订单"),
        ],
        note: Annotated[str, field(default="净收货已全额开票清账，短交订单完结关闭", description="关单说明")] = "净收货已全额开票清账，短交订单完结关闭",
    ) -> dict[str, Any]:
        """关闭已清账采购订单：要求 GR/IR 暂估余额为零且无冻结待批发票。"""
        po = tx.require(MmPurchaseOrder, po_id)
        if po.status not in ("PARTIALLY_RECEIVED", "FULLY_RECEIVED"):
            raise InvariantError("仅部分收货或全部收货状态的订单可执行清账关闭", code="CLOSE_PO_STAGE_INVALID")
        grirs = tx.query(MmGrIrLedger, po_id=po.id)
        if not grirs or grirs[0].open_balance != _ZERO:
            raise InvariantError("尚有未清零的 GR/IR 暂估余额，禁止关闭采购订单", code="GRIR_NOT_CLEARED")
        if any(row.status == "BLOCKED_FOR_PAYMENT" for row in tx.query(MmInvoiceVerification, po_id=po.id)):
            raise InvariantError("存在冻结待批的超容差发票，禁止关闭采购订单", code="BLOCKED_INVOICE_EXISTS")
        grirs[0].status = "CLOSED"
        po.status = "CLOSED"
        po.director_approval_note = f"关单：{note.strip()}"
        return {
            "采购订单编号": po.id,
            "订单状态": _st_label(MmPurchaseOrder, po.status),
        }

    @op(readonly=False, roles=("MmComplianceRole", "admin"))
    def hold_payable(
        self,
        tx: TxContext,
        *,
        payable_id: Annotated[Ref.where(MmPayableLedger, status="OPEN"), field(description="待付款应付台账")],
        reason: Annotated[str, field(description="合规暂挂付款原因")],
    ) -> dict[str, Any]:
        """合规暂挂应付付款：暂挂期间阻断资金划付并抄送内控审计终端。"""
        ap = tx.require(MmPayableLedger, payable_id)
        if ap.status != "OPEN":
            raise InvariantError("仅待付款状态的应付分录可执行合规暂挂", code="PAYABLE_NOT_OPEN")
        if not reason.strip():
            raise InvariantError("暂挂应付付款必须填写核查原因", code="HOLD_REASON_REQUIRED")
        ap.status = "ON_HOLD"
        ap.hold_reason = reason.strip()
        aud = MmAuditAlertWorkItem(
            item_id=tx.generate_id(MmAuditAlertWorkItem),
            title=f"应付暂挂核查·{ap.id}",
            target_label=f"未付¥{ap.balance:,.2f}",
            alert_type="PAYABLE_HELD",
            target_ref_id=ap.id,
            detail_note=f"应付分录 {ap.id}（余额 {ap.balance:,.2f} 元）已合规暂挂：{ap.hold_reason}",
            from_role=tx.actor.role,
            reply_role="MmComplianceRole",
            to_target="AuditSupervisionTerminal",
            operation="内控合规预警备案",
            summary=f"【应付暂挂核查】{ap.id} · {ap.balance:,.2f} 元",
            payload={"应付分录编号": ap.id, "未付余额（元）": _fmt_amt(ap.balance), "暂挂原因": ap.hold_reason},
        )
        tx.add(aud)
        return {
            "应付分录编号": ap.id,
            "应付状态": _st_label(MmPayableLedger, ap.status),
            "内控预警工单号": aud.item_id,
        }

    @op(readonly=False, roles=("MmComplianceRole", "admin"))
    def release_payable_hold(
        self,
        tx: TxContext,
        *,
        payable_id: Annotated[Ref.where(MmPayableLedger, status="ON_HOLD"), field(description="合规暂挂中的应付台账")],
        note: Annotated[str, field(default="经合规核查无异常，解除付款暂挂", description="解挂说明")] = "经合规核查无异常，解除付款暂挂",
    ) -> dict[str, Any]:
        """解除应付付款暂挂：核查无异常后恢复为待付款状态。"""
        ap = tx.require(MmPayableLedger, payable_id)
        if ap.status != "ON_HOLD":
            raise InvariantError("仅合规暂挂状态的应付分录可解挂", code="PAYABLE_NOT_ON_HOLD")
        ap.status = "OPEN"
        ap.hold_reason = f"已解挂：{note.strip()}"
        return {
            "应付分录编号": ap.id,
            "应付状态": _st_label(MmPayableLedger, ap.status),
        }

    @op(readonly=False, roles=("MmApAccountantRole", "admin"))
    def pay_payable(
        self,
        tx: TxContext,
        *,
        payable_id: Annotated[Ref.where(MmPayableLedger, status="OPEN"), field(description="待付款应付台账")],
        pay_amount: Annotated[Decimal, field(description="本次付款金额（元，不得超过应付余额）")],
    ) -> dict[str, Any]:
        """执行应付账款付款：校验供应商未冻结与未暂挂，扣减余额并推送银企直连指令。"""
        ap = tx.require(MmPayableLedger, payable_id)
        if ap.status == "ON_HOLD":
            raise InvariantError("该应付账款已被合规暂挂，解除暂挂前严禁付款", code="PAYABLE_ON_HOLD")
        if ap.status != "OPEN":
            raise InvariantError("该应付账款已付讫，严禁重复付款", code="PAYABLE_ALREADY_PAID")
        sup = tx.require(MmSupplier, ap.supplier_id)
        if sup.status != "ACTIVE":
            raise InvariantError("供应商已冻结或列入黑名单，严禁对外付款", code="SUPPLIER_FROZEN_OR_BLOCKED")
        amt = _q2(pay_amount)
        if amt <= _ZERO or amt > ap.balance:
            raise InvariantError(f"付款金额必须在 0 与未付余额 {ap.balance} 元之间", code="PAY_AMOUNT_INVALID")
        ap.paid_amount = _q2(ap.paid_amount + amt)
        ap.balance = _q2(ap.payable_amount - ap.paid_amount)
        ap.payment_seq += 1
        ap.paid_at = _as_utc(tx.now)
        if ap.balance == _ZERO:
            ap.status = "PAID"
        idem_key = f"pay-{ap.id}-{ap.payment_seq:03d}"
        tx.emit_service_call(
            PaymentGatewayApi,
            "submit_payment",
            params={
                "payable_id": ap.id,
                "supplier_id": ap.supplier_id,
                "amount": amt,
                "idem_key": idem_key,
            },
            idempotency_key=idem_key,
            dead_letter_role="MmComplianceRole",
        )
        return {
            "应付分录编号": ap.id,
            "应付状态": _st_label(MmPayableLedger, ap.status),
            "累计已付金额（元）": _fmt_amt(ap.paid_amount),
            "当前应付余额（元）": _fmt_amt(ap.balance),
        }

    # ---------- 内部只读看板 ----------
    @op(
        readonly=True,
        roles=(
            "MmBuyerRole",
            "MmProcurementManagerRole",
            "MmWarehouseRole",
            "MmApAccountantRole",
            "MmComplianceRole",
            "admin",
        ),
    )
    def inspect_order_overview(
        self,
        ctx: ReadContext,
        *,
        po_id: Annotated[Ref.with_price(MmPurchaseOrder, ""), field(description="采购订单")],
    ) -> dict[str, Any]:
        """查询采购订单三单全景：汇总订单、收退货、GR/IR 暂估、发票校验与应付余额。"""
        po = ctx.get(MmPurchaseOrder, po_id)
        if po is None:
            raise InvariantError(f"未找到采购订单 {po_id}", code="PO_NOT_FOUND")
        sup = ctx.get(MmSupplier, po.supplier_id)
        grirs = ctx.query(MmGrIrLedger, po_id=po.id)
        invoices = ctx.query(MmInvoiceVerification, po_id=po.id)
        payables = ctx.query(MmPayableLedger, po_id=po.id)
        return {
            "采购订单编号": po.id,
            "供应商": sup.name if sup else po.supplier_id,
            "物料名称": po.material_name,
            "订单状态": _st_label(MmPurchaseOrder, po.status),
            "订购数量": po.ordered_qty,
            "净收货数量": po.received_qty - po.returned_qty,
            "已核销发票数量": po.invoiced_qty,
            "订单总金额（元）": _fmt_amt(po.total_amount),
            "货到票未到暂估未清余额（GR/IR）": _fmt_amt(grirs[0].open_balance) if grirs else "0.00",
            "发票校验单数": len(invoices),
            "冻结待批发票数": sum(1 for i in invoices if i.status == "BLOCKED_FOR_PAYMENT"),
            "应付入账总额（元）": _fmt_amt(sum((p.payable_amount for p in payables), _ZERO)),
            "应付未付余额（元）": _fmt_amt(sum((p.balance for p in payables), _ZERO)),
        }


# =====================================================================
# 9. 对外供应商对账公开查询台（public=True：严禁泄露脱敏银行账户与草稿）
# =====================================================================
@erp_mm.service
class MmSupplierPortalService(Service):
    """供应商公开对账查询台：向外部供应商提供已批准订单与已过账应付的只读对账视图。"""

    public: ClassVar[bool] = True

    @op(readonly=True)
    def list_supplier_orders(
        self,
        ctx: ReadContext,
        *,
        supplier_id: Annotated[str, field(description="供应商编号（如 SUP-001）")],
    ) -> list[dict[str, Any]]:
        """查询供应商已生效采购订单进度：仅公示已批准生效及执行中订单，严格隐藏草稿、待批、已否决与已撤销订单。"""
        rows: list[dict[str, Any]] = []
        for po in ctx.query(MmPurchaseOrder, supplier_id=supplier_id.strip()):
            if po.status not in _PUBLIC_EFFECTIVE_PO_STATUSES:
                continue
            rows.append(
                {
                    "采购订单编号": po.id,
                    "物料名称": po.material_name,
                    "订购数量": po.ordered_qty,
                    "净收货数量": po.received_qty - po.returned_qty,
                    "已核销发票数量": po.invoiced_qty,
                    "订单状态": _st_label(MmPurchaseOrder, po.status),
                }
            )
        return rows

    @op(readonly=True)
    def list_supplier_payables(
        self,
        ctx: ReadContext,
        *,
        supplier_id: Annotated[str, field(description="供应商编号（如 SUP-001）")],
    ) -> list[dict[str, Any]]:
        """查询供应商已入账应付对账单：仅返回公开金额与付款状态，零敏感账户泄露。"""
        return [
            {
                "应付分录编号": ap.id,
                "来源采购订单": ap.po_id,
                "入账应付金额": _fmt_amt(ap.payable_amount),
                "已付金额": _fmt_amt(ap.paid_amount),
                "未付余额": _fmt_amt(ap.balance),
                "状态": _st_label(MmPayableLedger, ap.status),
            }
            for ap in ctx.query(MmPayableLedger, supplier_id=supplier_id.strip())
        ]
