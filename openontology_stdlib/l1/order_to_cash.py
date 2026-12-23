"""OpenOntology Standard Library — L1 Order-to-Cash Pack (``order_to_cash``).

Extends ``party_catalog`` monotonically. Jurisdiction-agnostic O2C standard ontology:
* ``O2CSalesOrder`` + ``O2CSalesLine``  -- Sales order with header-line sum invariant & floor-price special approval
* ``O2CReceivableInvoice``              -- Accounts-receivable invoice (extensible by L2 VAT & e-Archive overlays!)
* ``O2CCashReceipt``                    -- Customer cash receipt settling invoices and crediting ``CashAccount``
* ``StdO2CExchangeService``             -- Cooperative public ``ExchangeCounterpartyProtocol`` provider
* ``O2CNegotiationDesk``                -- Cooperative public ``ExchangeNegotiationAgent`` A2A desk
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
    webhook,
)
from openontology.patterns import bind_header_lines_invariant
from openontology.protocols import (
    ClearingHouseProtocol,
    ExchangeCommitmentDTO,
    ExchangeCounterpartyProtocol,
    ExchangeNegotiationAgent,
    ExchangeQuoteDTO,
)
from .party_catalog import BusinessParty, CashAccount, CatalogItem, StorageSite, party_catalog


def _q2(val: Decimal) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class O2CSalesLineInput(Value):
    """销售订单明细输入项"""

    sku_code: str
    qty: Decimal
    unit_price: Decimal


class O2CApproverOrgan(AgentInterface):
    """销售破价特批外部主管终端"""

    @skill
    def review_sales_special_price(self) -> str: ...


order_to_cash = Ontology(
    "std_order_to_cash",
    description="标准销售到回款（O2C）：客户订单、破价特批、应收开票、收款核销及跨企业交易协作",
    extends=(party_catalog,),
)
order_to_cash.use(O2CApproverOrgan, trust="organ")
order_to_cash.use(ClearingHouseProtocol)

mod_o2c = order_to_cash.module(
    "o2c",
    label="销售与回款 O2C",
    description="销售订单审批履约、应收发票管理与客户收款核销闭环",
)


@mod_o2c.entity
class O2CApprovalWorkItem(WorkItem):
    """销售破价特批待办：当订单存在低于商品最低售价明细时自动派发主管审批。"""

    order_id: str = field(index=True, description="销售订单号")


@mod_o2c.entity(kind="document")
class O2CSalesOrder(Entity):
    """标准销售订单：含草稿、破价待批、已确认、已履约、已关单与已作废完整状态机。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "draft": ("pending_approval", "confirmed", "cancelled"),
        "pending_approval": ("confirmed", "draft", "cancelled"),
        "confirmed": ("fulfilled", "draft", "cancelled"),
        "fulfilled": ("closed",),
        "closed": (),
        "cancelled": (),
    }

    order_id: str = field(primary_key=True, description="销售订单号")
    customer_id: Ref[BusinessParty] = field(index=True, description="客户主体")
    site_id: Ref[StorageSite] = field(index=True, description="发货仓库")
    currency: str = field(default="CNY", description="结算币种")
    total_amount: Decimal = field(default=Decimal("0.00"), description="订单总金额")
    needs_special_approval: bool = field(default=False, description="是否触发破价特批")
    remark: str = field(default="", description="订单备注")
    status: str = field(default="draft", index=True, description="订单状态")

    @action(roles=("SalesOperator", "admin"), description="提交销售订单：达标直审生效，破价自动送特批")
    def submit(self, tx: TxContext, actor: Actor) -> str:
        if self.status != "draft":
            raise InvariantError(f"销售订单 {self.order_id} 仅草稿可提交", code="SO_NOT_DRAFT")
        cust = tx.require(BusinessParty, self.customer_id)
        if cust.status != "active" or cust.party_role not in ("customer", "both"):
            raise InvariantError(f"客户 {cust.name} 当前不可下单", code="CUSTOMER_UNAVAILABLE")
        lines = tx.query(O2CSalesLine, order_id=self.order_id)
        if not lines:
            raise InvariantError("销售订单缺少商品明细，无法提交", code="SO_EMPTY_LINES")
        below_floor = False
        for ln in lines:
            item = tx.require(CatalogItem, ln.sku_code)
            if item.status != "active":
                raise InvariantError(f"商品 {item.sku_code} 已停用", code="SKU_INACTIVE")
            if _q2(ln.unit_price) < _q2(item.min_sale_price):
                below_floor = True
        self.needs_special_approval = below_floor
        if below_floor:
            self.status = "pending_approval"
            wid = f"WI-O2C-{self.order_id}"
            tx.add(
                O2CApprovalWorkItem(
                    item_id=wid,
                    order_id=self.order_id,
                    from_role=actor.role,
                    reply_role="SalesOperator",
                    to_target="O2CApproverOrgan",
                    operation="review_sales_special_price",
                    summary=f"【销售破价特批】{self.order_id} · 金额 {self.total_amount} {self.currency}",
                    payload={"order_id": self.order_id, "total_amount": str(self.total_amount)},
                )
            )
            return wid
        self.status = "confirmed"
        return self.order_id

    @action(roles=("SalesOperator", "admin"), description="核销销售特批回执并确认订单")
    def approve_special_price(self, approved: bool = True, comment: str = "") -> None:
        if self.status != "pending_approval":
            raise InvariantError(f"销售订单 {self.order_id} 不处于待特批状态", code="SO_NOT_PENDING")
        self.status = "confirmed" if approved else "draft"
        if comment:
            self.remark = f"{self.remark} [特批:{comment}]".strip()

    @action(roles=("SalesOperator", "admin"), description="确认销售订单完成发货履约")
    def mark_fulfilled(self) -> None:
        if self.status != "confirmed":
            raise InvariantError(f"销售订单 {self.order_id} 仅已确认状态可标记履约", code="SO_NOT_CONFIRMED")
        self.status = "fulfilled"

    @action(roles=("SalesOperator", "admin"), description="销售订单完工关单")
    def close(self) -> None:
        if self.status != "fulfilled":
            raise InvariantError(f"销售订单 {self.order_id} 仅已履约状态可关单", code="SO_NOT_FULFILLED")
        self.status = "closed"

    @action(roles=("SalesOperator", "admin"), description="反审核销售订单退回草稿")
    def unaudit(self, tx: TxContext) -> None:
        if self.status != "confirmed":
            raise InvariantError(f"销售订单 {self.order_id} 仅已确认且未开票状态可反审", code="SO_CANNOT_UNAUDIT")
        invs = [i for i in tx.query(O2CReceivableInvoice, order_id=self.order_id) if i.status != "voided"]
        if invs:
            raise InvariantError("该销售订单已存在有效应收发票，禁止反审", code="SO_HAS_ACTIVE_INVOICE")
        self.status = "draft"

    @action(roles=("SalesOperator", "admin"), description="作废销售订单")
    def cancel(self, tx: TxContext, reason: str = "") -> None:
        if self.status not in ("draft", "pending_approval", "confirmed"):
            raise InvariantError(f"销售订单 {self.order_id} 当前状态 {self.status} 不可作废", code="SO_CANNOT_CANCEL")
        invs = [i for i in tx.query(O2CReceivableInvoice, order_id=self.order_id) if i.status != "voided"]
        if invs:
            raise InvariantError("该销售订单已存在有效应收发票，禁止作废", code="SO_HAS_ACTIVE_INVOICE")
        self.status = "cancelled"
        if reason:
            self.remark = f"{self.remark} [作废:{reason}]".strip()


@mod_o2c.entity(kind="document")
class O2CSalesLine(Entity):
    """销售订单商品明细行"""

    line_id: str = field(primary_key=True, description="明细行号")
    order_id: Ref[O2CSalesOrder] = field(index=True, description="所属销售订单")
    sku_code: Ref[CatalogItem] = field(index=True, description="商品编码")
    qty: Decimal = field(description="销售数量")
    unit_price: Decimal = field(description="成交单价")
    line_amount: Decimal = field(description="行金额小计")


@mod_o2c.entity(kind="document")
class O2CReceivableInvoice(Entity):
    """标准应收发票：支持 L2 税务与电子会计归档伴生覆层无缝挂载。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "draft": ("issued", "voided"),
        "issued": ("settled", "voided"),
        "settled": (),
        "voided": (),
    }

    invoice_id: str = field(primary_key=True, description="发票编号")
    order_id: Ref[O2CSalesOrder] = field(index=True, description="关联销售订单")
    customer_id: Ref[BusinessParty] = field(index=True, description="开票客户")
    currency: str = field(default="CNY", description="币种")
    amount: Decimal = field(description="开票金额")
    paid_amount: Decimal = field(default=Decimal("0.00"), description="已核销金额")
    status: str = field(default="draft", index=True, description="发票状态")

    @action(roles=("ReceivablesAccountant", "admin"), description="正式签发应收发票")
    def issue(self) -> None:
        if self.status != "draft":
            raise InvariantError(f"发票 {self.invoice_id} 仅草稿状态可签发", code="INV_NOT_DRAFT")
        self.status = "issued"

    @action(roles=("ReceivablesAccountant", "admin"), description="作废未收款应收发票")
    def void(self, reason: str = "") -> None:
        if self.paid_amount > Decimal("0.00"):
            raise InvariantError(f"发票 {self.invoice_id} 已有收款核销 ({self.paid_amount})，禁止直接作废", code="INV_HAS_RECEIPT")
        self.status = "voided"


@mod_o2c.entity(kind="document")
class O2CCashReceipt(Entity):
    """标准客户收款核销单：过账后增加资金账户余额并核销对应应收发票。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "draft": ("posted", "cancelled"),
        "posted": ("reversed",),
        "reversed": (),
        "cancelled": (),
    }

    receipt_id: str = field(primary_key=True, description="收款单号")
    invoice_id: Ref[O2CReceivableInvoice] = field(index=True, description="核销应收发票")
    account_id: Ref[CashAccount] = field(index=True, description="收款资金账户")
    amount: Decimal = field(description="本次收款金额")
    status: str = field(default="draft", index=True, description="收款状态")

    @action(roles=("ReceivablesAccountant", "admin"), description="过账客户收款并核销应收发票")
    def post(self, tx: TxContext) -> None:
        if self.status != "draft":
            raise InvariantError(f"收款单 {self.receipt_id} 仅草稿可过账", code="RCPT_NOT_DRAFT")
        inv = tx.require(O2CReceivableInvoice, self.invoice_id)
        if inv.status != "issued":
            raise InvariantError(f"仅已签发发票可收款核销，当前状态={inv.status}", code="INV_NOT_ISSUED")
        acct = tx.require(CashAccount, self.account_id)
        if acct.status != "active":
            raise InvariantError(f"资金账户 {acct.account_id} 已冻结", code="ACCOUNT_FROZEN")
        inv.paid_amount = _q2(inv.paid_amount + self.amount)
        if inv.paid_amount == _q2(inv.amount):
            inv.status = "settled"
        acct.balance = _q2(acct.balance + self.amount)
        self.status = "posted"

    @action(roles=("ReceivablesAccountant", "admin"), description="红字冲销客户收款单")
    def reverse(self, tx: TxContext) -> None:
        if self.status != "posted":
            raise InvariantError(f"收款单 {self.receipt_id} 仅已过账状态可冲销", code="RCPT_NOT_POSTED")
        inv = tx.require(O2CReceivableInvoice, self.invoice_id)
        acct = tx.require(CashAccount, self.account_id)
        inv.paid_amount = _q2(inv.paid_amount - self.amount)
        if inv.status == "settled" and inv.paid_amount < _q2(inv.amount):
            inv.status = "issued"
        acct.balance = _q2(acct.balance - self.amount)
        self.status = "reversed"

    @action(roles=("ReceivablesAccountant", "admin"), description="作废草稿收款单")
    def cancel(self) -> None:
        if self.status != "draft":
            raise InvariantError("仅草稿收款单可作废", code="RCPT_NOT_DRAFT")
        self.status = "cancelled"


bind_header_lines_invariant(
    order_to_cash,
    header=O2CSalesOrder,
    header_amount_field="total_amount",
    line=O2CSalesLine,
    fk_field="order_id",
    line_amount_field="line_amount",
    active_states=("draft", "pending_approval", "confirmed", "fulfilled", "closed"),
    name="std_o2c_order_header_lines_match",
)


@mod_o2c.invariant(code="STD_O2C_INVOICE_BOUNDS", description="应收发票核销额不得为负且不得超过开票总额")
def inv_o2c_invoice_bounds(ctx: ReadContext) -> None:
    for inv in ctx.query(O2CReceivableInvoice):
        if inv.amount <= Decimal("0.00"):
            raise InvariantError(f"发票 {inv.invoice_id} 金额必须大于零", code="INVALID_INVOICE_AMOUNT")
        if inv.paid_amount < Decimal("0.00") or inv.paid_amount > inv.amount:
            raise InvariantError(
                f"发票 {inv.invoice_id} 已收核销额 ({inv.paid_amount}) 越界 (总额 {inv.amount})",
                code="INVOICE_OVER_SETTLED",
            )


@mod_o2c.service
class O2CSalesService(Service):
    """销售与应收核心业务服务"""

    @op(roles=("SalesOperator", "admin"), description="创建标准销售订单草稿")
    def create_sales_order(
        self,
        tx: TxContext,
        order_id: str,
        customer_id: Ref[BusinessParty],
        site_id: Ref[StorageSite],
        lines: list[O2CSalesLineInput],
        currency: str = "CNY",
        remark: str = "",
    ) -> str:
        if not lines:
            raise InvariantError("销售订单至少需要一条商品明细", code="SO_EMPTY_LINES")
        tx.require(BusinessParty, customer_id)
        tx.require(StorageSite, site_id)
        total = Decimal("0.00")
        tx.add(
            O2CSalesOrder(
                order_id=order_id,
                customer_id=customer_id,
                site_id=site_id,
                currency=currency.upper(),
                total_amount=Decimal("0.00"),
                remark=remark,
                status="draft",
            )
        )
        for idx, ln in enumerate(lines, start=1):
            tx.require(CatalogItem, ln.sku_code)
            if ln.qty <= Decimal("0") or ln.unit_price <= Decimal("0"):
                raise InvariantError("明细数量与单价必须大于零", code="INVALID_LINE_VALUE")
            amt = _q2(ln.qty * ln.unit_price)
            total = _q2(total + amt)
            tx.add(
                O2CSalesLine(
                    line_id=f"{order_id}-L{idx}",
                    order_id=order_id,
                    sku_code=ln.sku_code,
                    qty=ln.qty,
                    unit_price=_q2(ln.unit_price),
                    line_amount=amt,
                )
            )
        order = tx.require(O2CSalesOrder, order_id)
        order.total_amount = total
        return order_id

    @op(roles=("ReceivablesAccountant", "admin"), description="按已确认销售订单开立应收发票草稿")
    def create_invoice(
        self,
        tx: TxContext,
        invoice_id: str,
        order_id: Ref[O2CSalesOrder],
        amount: Decimal | None = None,
    ) -> str:
        order = tx.require(O2CSalesOrder, order_id)
        if order.status not in ("confirmed", "fulfilled", "closed"):
            raise InvariantError(f"销售订单 {order_id} 尚未确认，不可开票", code="SO_NOT_CONFIRMED")
        inv_amt = _q2(amount if amount is not None else order.total_amount)
        tx.add(
            O2CReceivableInvoice(
                invoice_id=invoice_id,
                order_id=order_id,
                customer_id=order.customer_id,
                currency=order.currency,
                amount=inv_amt,
                paid_amount=Decimal("0.00"),
                status="draft",
            )
        )
        return invoice_id

    @op(roles=("ReceivablesAccountant", "admin"), description="创建客户收款核销单草稿")
    def create_receipt(
        self,
        tx: TxContext,
        receipt_id: str,
        invoice_id: Ref[O2CReceivableInvoice],
        account_id: Ref[CashAccount],
        amount: Decimal,
    ) -> str:
        tx.require(O2CReceivableInvoice, invoice_id)
        tx.require(CashAccount, account_id)
        if amount <= Decimal("0.00"):
            raise InvariantError("收款金额必须大于零", code="INVALID_RECEIPT_AMOUNT")
        tx.add(
            O2CCashReceipt(
                receipt_id=receipt_id,
                invoice_id=invoice_id,
                account_id=account_id,
                amount=_q2(amount),
                status="draft",
            )
        )
        return receipt_id


@mod_o2c.service
class StdO2CExchangeService(Service, ExchangeCounterpartyProtocol):
    """标准跨企业交易协同公开服务（实现 proto-exchange@1.0.0，供外部买方 P2P 直接对接）。"""

    @op(description="响应外部买方询价并返回标准报价单")
    def submit_quote(
        self,
        tx: TxContext,
        rfq_ref: str,
        buyer_org: str,
        asset_ref: str,
        qty: Decimal,
        unit_price: Decimal,
        currency: str = "CNY",
    ) -> ExchangeQuoteDTO:
        item = tx.require(CatalogItem, asset_ref)
        eff_price = _q2(unit_price if unit_price > Decimal("0") else item.list_price)
        return ExchangeQuoteDTO(
            quote_ref=f"QT-{rfq_ref}-{asset_ref}",
            rfq_ref=rfq_ref,
            supplier_org="seller",
            asset_ref=asset_ref,
            qty=qty,
            unit_price=eff_price,
            total_amount=_q2(eff_price * qty),
            currency=currency.upper(),
        )

    @op(description="接收外部买方授标承诺并生成已确认销售订单")
    def award_commitment(
        self,
        tx: TxContext,
        commitment_ref: str,
        rfq_ref: str,
        buyer_org: str,
        asset_ref: str,
        qty: Decimal,
        awarded_amount: Decimal,
        currency: str = "CNY",
    ) -> ExchangeCommitmentDTO:
        existing = tx.get(O2CSalesOrder, commitment_ref)
        if existing is not None:
            return ExchangeCommitmentDTO(
                commitment_ref=existing.order_id,
                rfq_ref=rfq_ref,
                buyer_org=buyer_org,
                seller_org="seller",
                asset_ref=asset_ref,
                qty=qty,
                awarded_amount=existing.total_amount,
                currency=existing.currency,
                status=existing.status,
            )
        item = tx.require(CatalogItem, asset_ref)
        if qty <= Decimal("0") or awarded_amount <= Decimal("0"):
            raise InvariantError("授标数量与金额必须大于零", code="INVALID_AWARD_TERMS")
        # Ensure partner & default site exist for clean cross-org cooperation
        party = tx.get(BusinessParty, buyer_org)
        if party is None:
            tx.add(BusinessParty(party_id=buyer_org, name=buyer_org, party_role="customer", status="active"))
        sites = tx.query(StorageSite, status="active")
        if not sites:
            tx.add(StorageSite(site_id="SITE-DEFAULT", name="默认发货仓", org="HQ", status="active"))
            site_id = "SITE-DEFAULT"
        else:
            site_id = sites[0].site_id
        amt = _q2(awarded_amount)
        unit_p = _q2(amt / qty)
        tx.add(
            O2CSalesOrder(
                order_id=commitment_ref,
                customer_id=buyer_org,
                site_id=site_id,
                currency=currency.upper(),
                total_amount=amt,
                remark=f"跨企授标:{rfq_ref}",
                status="confirmed",
            )
        )
        tx.add(
            O2CSalesLine(
                line_id=f"{commitment_ref}-L1",
                order_id=commitment_ref,
                sku_code=item.sku_code,
                qty=qty,
                unit_price=unit_p,
                line_amount=amt,
            )
        )
        return ExchangeCommitmentDTO(
            commitment_ref=commitment_ref,
            rfq_ref=rfq_ref,
            buyer_org=buyer_org,
            seller_org="seller",
            asset_ref=asset_ref,
            qty=qty,
            awarded_amount=amt,
            currency=currency.upper(),
            status="confirmed",
        )

    @op(description="取消尚未发货履约的跨企业承诺订单")
    def cancel_commitment(self, tx: TxContext, commitment_ref: str, reason: str = "") -> ExchangeCommitmentDTO:
        order = tx.require(O2CSalesOrder, commitment_ref)
        if order.status in ("fulfilled", "closed"):
            raise InvariantError("订单已完成发货履约，禁止单边取消", code="COMMITMENT_CANCEL_LOCKED")
        order.status = "cancelled"
        lines = tx.query(O2CSalesLine, order_id=commitment_ref)
        sku = lines[0].sku_code if lines else ""
        qty = lines[0].qty if lines else Decimal("0")
        return ExchangeCommitmentDTO(
            commitment_ref=order.order_id,
            rfq_ref="",
            buyer_org=order.customer_id,
            seller_org="seller",
            asset_ref=sku,
            qty=qty,
            awarded_amount=order.total_amount,
            currency=order.currency,
            status=order.status,
        )

    @op(readonly=True, description="查询跨企业承诺订单当前状态")
    def get_commitment(self, tx: ReadContext, commitment_ref: str) -> ExchangeCommitmentDTO:
        order = tx.require(O2CSalesOrder, commitment_ref)
        lines = tx.query(O2CSalesLine, order_id=commitment_ref)
        sku = lines[0].sku_code if lines else ""
        qty = lines[0].qty if lines else Decimal("0")
        return ExchangeCommitmentDTO(
            commitment_ref=order.order_id,
            rfq_ref="",
            buyer_org=order.customer_id,
            seller_org="seller",
            asset_ref=sku,
            qty=qty,
            awarded_amount=order.total_amount,
            currency=order.currency,
            status=order.status,
        )

    @webhook(description="接收物流交割回调并推进销售订单至已履约")
    def on_fulfillment_notice(
        self,
        tx: TxContext,
        commitment_ref: str,
        handoff_ref: str,
        delivered_qty: Decimal,
        damaged_qty: Decimal = Decimal("0"),
    ) -> ExchangeCommitmentDTO:
        order = tx.require(O2CSalesOrder, commitment_ref)
        if order.status == "confirmed":
            order.status = "fulfilled"
        lines = tx.query(O2CSalesLine, order_id=commitment_ref)
        sku = lines[0].sku_code if lines else ""
        qty = lines[0].qty if lines else delivered_qty
        return ExchangeCommitmentDTO(
            commitment_ref=order.order_id,
            rfq_ref="",
            buyer_org=order.customer_id,
            seller_org="seller",
            asset_ref=sku,
            qty=qty,
            awarded_amount=order.total_amount,
            currency=order.currency,
            status=order.status,
        )


@mod_o2c.role
class SalesOperator(Role):
    """销售专员：负责销售开单、提交特批、履约跟踪与完工关单。"""

    allowed_actions = (
        O2CSalesService.create_sales_order,
        O2CSalesOrder.submit,
        O2CSalesOrder.approve_special_price,
        O2CSalesOrder.mark_fulfilled,
        O2CSalesOrder.close,
        O2CSalesOrder.unaudit,
        O2CSalesOrder.cancel,
    )
    can_delegate_to = ("O2CApproverOrgan",)

    @sop(trigger="收到客户采购需求或破价审批回执")
    def handle_sales_cycle(self) -> str:
        """先校验客户与商品启用状态再建单提交；破价待主管特批后推进履约与关单。"""
        return "校验客户与售价红线后提交订单，特批通过后推进履约关单。"


@mod_o2c.role
class ReceivablesAccountant(Role):
    """应收会计：负责应收开票、收款过账核销与异常冲销。"""

    allowed_actions = (
        O2CSalesService.create_invoice,
        O2CReceivableInvoice.issue,
        O2CReceivableInvoice.void,
        O2CSalesService.create_receipt,
        O2CCashReceipt.post,
        O2CCashReceipt.reverse,
        O2CCashReceipt.cancel,
    )

    @sop(trigger="已确认销售订单需开票或收到客户回款")
    def settle_receivables(self) -> str:
        """开票签发并核对收款账户后过账核销，确保发票核销额不超过开票总额。"""
        return "开票签发并按实收金额过账核销应收发票。"


@mod_o2c.role
class O2CNegotiationDesk(Role, ExchangeNegotiationAgent):
    """公开商务协商窗口（实现 proto-exchange@1.0.0 A2A 技能）。"""

    public = True
    allowed_actions = ()

    @sop(trigger="收到外部合作方发起的商务条款协商请求")
    def negotiate_terms(self) -> str:
        """对照商品底价与履约交期规则，与合作方达成明确可执行的书面协商条款。"""
        return "核对底价与交期后答复合作方协商请求。"


order_to_cash.flow(
    "o2c_flow",
    title="销售订单、开票与收款核销主流程",
    description="销售下单、破价审批、履约关单、开立应收发票与客户收款核销全闭环",
    entities=(O2CSalesOrder, O2CReceivableInvoice, O2CCashReceipt),
    work_items=(O2CApprovalWorkItem,),
    roles=(SalesOperator, ReceivablesAccountant),
)

__all__ = [
    "order_to_cash",
    "O2CSalesLineInput",
    "O2CApproverOrgan",
    "O2CApprovalWorkItem",
    "O2CSalesOrder",
    "O2CSalesLine",
    "O2CReceivableInvoice",
    "O2CCashReceipt",
    "O2CSalesService",
    "StdO2CExchangeService",
    "SalesOperator",
    "ReceivablesAccountant",
    "O2CNegotiationDesk",
]
