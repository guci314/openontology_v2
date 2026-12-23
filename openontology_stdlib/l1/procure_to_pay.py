"""OpenOntology Standard Library — L1 Procure-to-Pay Pack (``procure_to_pay``).

Extends ``party_catalog`` monotonically and symmetrically mirrors ``order_to_cash``:
* ``P2PPurchaseOrder`` + ``P2PPurchaseLine`` -- Purchase order with threshold approval & header-line invariant
* ``P2PGoodsReceipt``                        -- Inbound goods inspection & acceptance
* ``P2PPaymentVoucher``                      -- Supplier payment debiting ``CashAccount`` & updating PO paid total
* Outbound ``onto.use(ExchangeCounterpartyProtocol)`` + ``onto.use(ClearingHouseProtocol)``
  so any enterprise using ``procure_to_pay`` cooperates seamlessly with peers running ``order_to_cash``!
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import ClassVar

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
    TxContext,
    Value,
    WorkItem,
    action,
    field,
    op,
    skill,
    sop,
)
from openontology.patterns import bind_header_lines_invariant
from openontology.protocols import (
    ClearingHouseProtocol,
    ExchangeCounterpartyProtocol,
    ExchangeNegotiationAgent,
)
from .party_catalog import BusinessParty, CashAccount, CatalogItem, StorageSite, party_catalog

P2P_APPROVAL_THRESHOLD = Decimal("5000.00")


def _q2(val: Decimal) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class P2PPurchaseLineInput(Value):
    """采购订单明细输入项"""

    sku_code: str
    qty: Decimal
    unit_price: Decimal


class P2PApproverOrgan(AgentInterface):
    """大额采购外部审批主管终端"""

    @skill
    def review_large_purchase(self) -> str: ...


procure_to_pay = Ontology(
    "std_procure_to_pay",
    description="标准采购到付款（P2P）：采购下单、大额审批、到货验收、供应商付款核销及跨企业采购协同",
    extends=(party_catalog,),
)
procure_to_pay.use(P2PApproverOrgan, trust="organ")
procure_to_pay.use(ExchangeCounterpartyProtocol)
procure_to_pay.use(ExchangeNegotiationAgent, trust="counterparty")
procure_to_pay.use(ClearingHouseProtocol)

mod_p2p = procure_to_pay.module(
    "p2p",
    label="采购与付款 P2P",
    description="采购订单审批、到货验收与供应商应付付款核销闭环",
)


@mod_p2p.entity
class P2PApprovalWorkItem(WorkItem):
    """大额采购审批待办：采购订单达到审批门槛时自动派发主管审批。"""

    po_id: str = field(index=True, description="采购订单号")


@mod_p2p.entity(kind="document")
class P2PPurchaseOrder(Entity):
    """标准采购订单：含小额直审、大额送批、收货验收、结清关单与反审作废完整状态机。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "draft": ("pending_approval", "approved", "cancelled"),
        "pending_approval": ("approved", "draft", "cancelled"),
        "approved": ("received", "draft", "cancelled"),
        "received": ("closed",),
        "closed": (),
        "cancelled": (),
    }

    po_id: str = field(primary_key=True, description="采购订单号")
    supplier_id: Ref[BusinessParty] = field(index=True, description="供应商主体")
    site_id: Ref[StorageSite] = field(index=True, description="收货仓库")
    currency: str = field(default="CNY", description="结算币种")
    total_amount: Decimal = field(default=Decimal("0.00"), description="采购总金额")
    paid_amount: Decimal = field(default=Decimal("0.00"), description="已付金额")
    remark: str = field(default="", description="采购备注")
    status: str = field(default="draft", index=True, description="订单状态")

    @action(roles=("ProcurementOperator", "admin"), description="提交采购订单：低于门槛直审，大额自动送批")
    def submit(self, tx: TxContext, actor: Actor) -> str:
        if self.status != "draft":
            raise InvariantError(f"采购订单 {self.po_id} 仅草稿可提交", code="PO_NOT_DRAFT")
        sup = tx.require(BusinessParty, self.supplier_id)
        if sup.status != "active" or sup.party_role not in ("supplier", "both"):
            raise InvariantError(f"供应商 {sup.name} 当前不可采购", code="SUPPLIER_UNAVAILABLE")
        lines = tx.query(P2PPurchaseLine, po_id=self.po_id)
        if not lines:
            raise InvariantError("采购订单缺少商品明细，无法提交", code="PO_EMPTY_LINES")
        for ln in lines:
            item = tx.require(CatalogItem, ln.sku_code)
            if item.status != "active":
                raise InvariantError(f"商品 {item.sku_code} 已停用", code="SKU_INACTIVE")
        if _q2(self.total_amount) >= P2P_APPROVAL_THRESHOLD:
            self.status = "pending_approval"
            wid = f"WI-P2P-{self.po_id}"
            tx.add(
                P2PApprovalWorkItem(
                    item_id=wid,
                    po_id=self.po_id,
                    from_role=actor.role,
                    reply_role="ProcurementOperator",
                    to_target="P2PApproverOrgan",
                    operation="review_large_purchase",
                    summary=f"【大额采购审批】{self.po_id} · 金额 {self.total_amount} {self.currency}",
                    payload={"po_id": self.po_id, "total_amount": str(self.total_amount)},
                )
            )
            return wid
        self.status = "approved"
        return self.po_id

    @action(roles=("ProcurementOperator", "admin"), description="核销大额采购审批回执并生效")
    def approve_large_purchase(self, approved: bool = True, comment: str = "") -> None:
        if self.status != "pending_approval":
            raise InvariantError(f"采购订单 {self.po_id} 不处于待审批状态", code="PO_NOT_PENDING")
        self.status = "approved" if approved else "draft"
        if comment:
            self.remark = f"{self.remark} [审批:{comment}]".strip()

    @action(roles=("ProcurementOperator", "admin"), description="采购订单验收结清关单")
    def close(self) -> None:
        if self.status != "received":
            raise InvariantError(f"采购订单 {self.po_id} 仅已验收状态可关单", code="PO_NOT_RECEIVED")
        self.status = "closed"

    @action(roles=("ProcurementOperator", "admin"), description="反审核采购订单退回草稿")
    def unaudit(self, tx: TxContext) -> None:
        if self.status != "approved":
            raise InvariantError(f"采购订单 {self.po_id} 仅已核准且未收货付款状态可反审", code="PO_CANNOT_UNAUDIT")
        if self.paid_amount > Decimal("0.00"):
            raise InvariantError("采购订单已有付款记录，禁止反审", code="PO_HAS_PAYMENT")
        grs = [g for g in tx.query(P2PGoodsReceipt, po_id=self.po_id) if g.status == "accepted"]
        if grs:
            raise InvariantError("采购订单已有有效收货单，禁止反审", code="PO_HAS_RECEIPT")
        self.status = "draft"

    @action(roles=("ProcurementOperator", "admin"), description="作废采购订单")
    def cancel(self, tx: TxContext, reason: str = "") -> None:
        if self.status not in ("draft", "pending_approval", "approved"):
            raise InvariantError(f"采购订单 {self.po_id} 当前状态不可作废", code="PO_CANNOT_CANCEL")
        if self.paid_amount > Decimal("0.00"):
            raise InvariantError("采购订单已有付款，禁止作废", code="PO_HAS_PAYMENT")
        self.status = "cancelled"
        if reason:
            self.remark = f"{self.remark} [作废:{reason}]".strip()


@mod_p2p.entity(kind="document")
class P2PPurchaseLine(Entity):
    """采购订单商品明细行"""

    line_id: str = field(primary_key=True, description="明细行号")
    po_id: Ref[P2PPurchaseOrder] = field(index=True, description="所属采购订单")
    sku_code: Ref[CatalogItem] = field(index=True, description="商品编码")
    qty: Decimal = field(description="采购数量")
    unit_price: Decimal = field(description="采购单价")
    line_amount: Decimal = field(description="行金额小计")


@mod_p2p.entity(kind="document")
class P2PGoodsReceipt(Entity):
    """标准采购到货验收单：验收通过后推进采购订单至已收货状态。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "draft": ("accepted", "cancelled"),
        "accepted": ("reversed",),
        "reversed": (),
        "cancelled": (),
    }

    gr_id: str = field(primary_key=True, description="收货验收单号")
    po_id: Ref[P2PPurchaseOrder] = field(index=True, description="关联采购订单")
    accepted_qty: Decimal = field(description="验收合格数量")
    damaged_qty: Decimal = field(default=Decimal("0"), description="到货破损数量")
    status: str = field(default="draft", index=True, description="验收状态")

    @action(roles=("ProcurementOperator", "admin"), description="确认到货验收合格")
    def accept(self, tx: TxContext) -> None:
        if self.status != "draft":
            raise InvariantError(f"收货单 {self.gr_id} 仅草稿可验收", code="GR_NOT_DRAFT")
        po = tx.require(P2PPurchaseOrder, self.po_id)
        if po.status != "approved":
            raise InvariantError(f"采购订单 {po.po_id} 未处于已核准状态，不可验收", code="PO_NOT_APPROVED")
        po.status = "received"
        self.status = "accepted"

    @action(roles=("ProcurementOperator", "admin"), description="红字冲销到货验收单")
    def reverse(self, tx: TxContext) -> None:
        if self.status != "accepted":
            raise InvariantError("仅已验收单据可冲销", code="GR_NOT_ACCEPTED")
        po = tx.require(P2PPurchaseOrder, self.po_id)
        if po.status == "closed":
            raise InvariantError("已关单采购订单禁止冲销验收单", code="PO_ALREADY_CLOSED")
        self.status = "reversed"

    @action(roles=("ProcurementOperator", "admin"), description="作废草稿验收单")
    def cancel(self) -> None:
        if self.status != "draft":
            raise InvariantError("仅草稿验收单可作废", code="GR_NOT_DRAFT")
        self.status = "cancelled"


@mod_p2p.entity(kind="document")
class P2PPaymentVoucher(Entity):
    """标准供应商付款核销单：付款过账后扣减资金账户并更新采购订单已付额。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "draft": ("paid", "cancelled"),
        "paid": ("reversed",),
        "reversed": (),
        "cancelled": (),
    }

    voucher_id: str = field(primary_key=True, description="付款单号")
    po_id: Ref[P2PPurchaseOrder] = field(index=True, description="核销采购订单")
    account_id: Ref[CashAccount] = field(index=True, description="付款资金账户")
    amount: Decimal = field(description="本次付款金额")
    status: str = field(default="draft", index=True, description="付款状态")

    @action(roles=("PayablesAccountant", "admin"), description="过账供应商付款并核销应付")
    def pay(self, tx: TxContext) -> None:
        if self.status != "draft":
            raise InvariantError(f"付款单 {self.voucher_id} 仅草稿可付款", code="PAY_NOT_DRAFT")
        po = tx.require(P2PPurchaseOrder, self.po_id)
        if po.status not in ("approved", "received", "closed"):
            raise InvariantError(f"采购订单 {po.po_id} 尚未核准，禁止付款", code="PO_NOT_PAYABLE")
        acct = tx.require(CashAccount, self.account_id)
        if acct.status != "active":
            raise InvariantError(f"资金账户 {acct.account_id} 已冻结", code="ACCOUNT_FROZEN")
        acct.balance = _q2(acct.balance - self.amount)
        po.paid_amount = _q2(po.paid_amount + self.amount)
        self.status = "paid"

    @action(roles=("PayablesAccountant", "admin"), description="冲销供应商付款单并退回账户余额")
    def reverse(self, tx: TxContext) -> None:
        if self.status != "paid":
            raise InvariantError("仅已付款单据可冲销", code="PAY_NOT_PAID")
        po = tx.require(P2PPurchaseOrder, self.po_id)
        acct = tx.require(CashAccount, self.account_id)
        acct.balance = _q2(acct.balance + self.amount)
        po.paid_amount = _q2(po.paid_amount - self.amount)
        self.status = "reversed"

    @action(roles=("PayablesAccountant", "admin"), description="作废草稿付款单")
    def cancel(self) -> None:
        if self.status != "draft":
            raise InvariantError("仅草稿付款单可作废", code="PAY_NOT_DRAFT")
        self.status = "cancelled"


bind_header_lines_invariant(
    procure_to_pay,
    header=P2PPurchaseOrder,
    header_amount_field="total_amount",
    line=P2PPurchaseLine,
    fk_field="po_id",
    line_amount_field="line_amount",
    active_states=("draft", "pending_approval", "approved", "received", "closed"),
    name="std_p2p_po_header_lines_match",
)


@mod_p2p.invariant(code="STD_P2P_PAYMENT_BOUNDS", description="采购订单已付金额不得为负且不得超过订单总额")
def inv_p2p_payment_bounds(ctx: ReadContext) -> None:
    for po in ctx.query(P2PPurchaseOrder):
        if po.paid_amount < Decimal("0.00") or po.paid_amount > po.total_amount:
            raise InvariantError(
                f"采购订单 {po.po_id} 已付金额 ({po.paid_amount}) 越界 (总额 {po.total_amount})",
                code="PO_OVER_PAID",
            )


@mod_p2p.service
class P2PProcurementService(Service):
    """采购与应付核心业务服务"""

    @op(roles=("ProcurementOperator", "admin"), description="创建标准采购订单草稿")
    def create_purchase_order(
        self,
        tx: TxContext,
        po_id: str,
        supplier_id: Ref[BusinessParty],
        site_id: Ref[StorageSite],
        lines: list[P2PPurchaseLineInput],
        currency: str = "CNY",
        remark: str = "",
    ) -> str:
        if not lines:
            raise InvariantError("采购订单至少需要一条商品明细", code="PO_EMPTY_LINES")
        tx.require(BusinessParty, supplier_id)
        tx.require(StorageSite, site_id)
        total = Decimal("0.00")
        tx.add(
            P2PPurchaseOrder(
                po_id=po_id,
                supplier_id=supplier_id,
                site_id=site_id,
                currency=currency.upper(),
                total_amount=Decimal("0.00"),
                paid_amount=Decimal("0.00"),
                remark=remark,
                status="draft",
            )
        )
        for idx, ln in enumerate(lines, start=1):
            tx.require(CatalogItem, ln.sku_code)
            if ln.qty <= Decimal("0") or ln.unit_price <= Decimal("0"):
                raise InvariantError("采购明细数量与单价必须大于零", code="INVALID_LINE_VALUE")
            amt = _q2(ln.qty * ln.unit_price)
            total = _q2(total + amt)
            tx.add(
                P2PPurchaseLine(
                    line_id=f"{po_id}-L{idx}",
                    po_id=po_id,
                    sku_code=ln.sku_code,
                    qty=ln.qty,
                    unit_price=_q2(ln.unit_price),
                    line_amount=amt,
                )
            )
        po = tx.require(P2PPurchaseOrder, po_id)
        po.total_amount = total
        return po_id

    @op(roles=("ProcurementOperator", "admin"), description="创建采购到货验收单草稿")
    def create_goods_receipt(
        self,
        tx: TxContext,
        gr_id: str,
        po_id: Ref[P2PPurchaseOrder],
        accepted_qty: Decimal,
        damaged_qty: Decimal = Decimal("0"),
    ) -> str:
        tx.require(P2PPurchaseOrder, po_id)
        if accepted_qty < Decimal("0") or damaged_qty < Decimal("0") or (accepted_qty + damaged_qty) <= Decimal("0"):
            raise InvariantError("到货验收数量不合法", code="INVALID_GR_QTY")
        tx.add(
            P2PGoodsReceipt(
                gr_id=gr_id,
                po_id=po_id,
                accepted_qty=accepted_qty,
                damaged_qty=damaged_qty,
                status="draft",
            )
        )
        return gr_id

    @op(roles=("PayablesAccountant", "admin"), description="创建供应商付款单草稿")
    def create_payment_voucher(
        self,
        tx: TxContext,
        voucher_id: str,
        po_id: Ref[P2PPurchaseOrder],
        account_id: Ref[CashAccount],
        amount: Decimal,
    ) -> str:
        tx.require(P2PPurchaseOrder, po_id)
        tx.require(CashAccount, account_id)
        if amount <= Decimal("0.00"):
            raise InvariantError("付款金额必须大于零", code="INVALID_PAYMENT_AMOUNT")
        tx.add(
            P2PPaymentVoucher(
                voucher_id=voucher_id,
                po_id=po_id,
                account_id=account_id,
                amount=_q2(amount),
                status="draft",
            )
        )
        return voucher_id


@mod_p2p.role
class ProcurementOperator(Role):
    """采购专员：负责采购下单、大额审批跟踪、到货验收与完工关单。"""

    allowed_actions = (
        P2PProcurementService.create_purchase_order,
        P2PPurchaseOrder.submit,
        P2PPurchaseOrder.approve_large_purchase,
        P2PPurchaseOrder.close,
        P2PPurchaseOrder.unaudit,
        P2PPurchaseOrder.cancel,
        P2PProcurementService.create_goods_receipt,
        P2PGoodsReceipt.accept,
        P2PGoodsReceipt.reverse,
        P2PGoodsReceipt.cancel,
    )
    can_delegate_to = ("P2PApproverOrgan", "ExchangeCounterpartyProtocol", "ExchangeNegotiationAgent")

    @sop(trigger="收到补货采购需求或大额审批回执")
    def handle_procurement_cycle(self) -> str:
        """核验供应商与商品状态后下达采购单，大额待审批后组织到货验收并关单。"""
        return "核验供应商资质后建单审批，到货验收合格后推进关单。"


@mod_p2p.role
class PayablesAccountant(Role):
    """应付会计：负责供应商付款单过账核销与异常冲销。"""

    allowed_actions = (
        P2PProcurementService.create_payment_voucher,
        P2PPaymentVoucher.pay,
        P2PPaymentVoucher.reverse,
        P2PPaymentVoucher.cancel,
    )
    can_delegate_to = ("ClearingHouseProtocol",)

    @sop(trigger="采购订单核准或到货验收后需向供应商付款")
    def settle_payables(self) -> str:
        """核对采购总额与已付余额后执行付款过账，严防超付或资金账户透支。"""
        return "核对采购总额与资金余额后执行供应商付款核销。"


procure_to_pay.flow(
    "p2p_flow",
    title="采购订单、到货验收与付款核销主流程",
    description="采购下单、大额审批、到货验收、供应商付款核销与关单全闭环",
    entities=(P2PPurchaseOrder, P2PGoodsReceipt, P2PPaymentVoucher),
    work_items=(P2PApprovalWorkItem,),
    roles=(ProcurementOperator, PayablesAccountant),
)

__all__ = [
    "procure_to_pay",
    "P2P_APPROVAL_THRESHOLD",
    "P2PPurchaseLineInput",
    "P2PApproverOrgan",
    "P2PApprovalWorkItem",
    "P2PPurchaseOrder",
    "P2PPurchaseLine",
    "P2PGoodsReceipt",
    "P2PPaymentVoucher",
    "P2PProcurementService",
    "ProcurementOperator",
    "PayablesAccountant",
]
