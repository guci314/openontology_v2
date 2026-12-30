"""Retail Order-to-Cash (O2C) domain — pure PIM monotonic extension of the O2C base ontology.

Strict 2 x 2 neuro-symbolic matrix (ZERO SQLAlchemy, ZERO IO, ZERO overlay/Automation):

* CNS Symbolic — ``Entity``:
    ``RetailStore``          retail channel/store master data (row-level ``org`` isolation)
    ``Invoice``              accounts-receivable invoice (issued -> settled | voided)
    ``Payment``              customer cash receipt (received -> allocated -> cleared, *-> bounced)
    ``PaymentAllocation``    governed netting line linking a Payment to an Invoice
    ``SalesReturn``          return request (requested -> approved | rejected; approved -> credited | closed)
    ``RetailApprovalCard``   ``WorkItem`` M1 specialization: the explicit Feishu-approval
                             collaboration card (discount / refund / credit_override)
* CNS Connectionist — ``Role``: ``ArAccountant`` (@sop), ``RetailStoreManager`` (@sop)
* Peripheral Symbolic — ``ServiceInterface``: ``LegacyCrmOrderService`` (OpenAPI 3.1 order sync contract)
* Peripheral Connectionist — ``AgentInterface``: ``FeishuApprovalBot`` (``trust="organ"``, human/feishu)

Base reuse is strictly monotonic: ``retail = Ontology("retail_o2c", description="零售订单到回款", extends=(o2c_domain.o2c,))``
inherits ``CustomerProfile`` / ``SalesOrder`` / ``Delivery`` / ``LegacyCrmService`` /
``LawRagService`` / ``SalesRep`` / ``SalesManager`` / ``sync_customer_from_crm`` /
``CustomerProfile.update_phone`` without touching a single base file. ``Ontology.extend`` uses
``setdefault`` semantics, so no base name is ever redefined here — only new entities/roles/
interfaces are added (retail customer context references ``Ref[CustomerProfile]`` instead of
subclassing it, so the base CRM sync action keeps creating base rows that carry all fields).

Key governed dynamics (all writes go through Builder MCP + OSDK ``@action``, never raw CRUD):

1. **Invoice -> Payment -> Allocation -> Settlement**: ``issue_invoice`` only bills a
   confirmed/delivered order and stamps ``due_date``; ``allocate_payment`` validates
   ``amount > 0``, never exceeds the Payment's unallocated balance nor the Invoice's unpaid
   balance, and atomically flips ``Invoice.settled`` / ``Payment.allocated`` on full allocation;
   ``Payment.clear`` requires a fully allocated payment.
2. **Approval is an M1 entity, not an Automation**: ``RetailApprovalCard(WorkItem)`` is pushed
   Post-Commit to ``FeishuApprovalBot`` (``trust="organ"``). Its ``apply_approval_decision``
   action is the *only* governed write-back entry point (raises the customer credit limit,
   applies a large discount, or approves the pending return). Double decisions on an already
   closed card are rejected by the action guard (``APPROVAL_CARD_ALREADY_CLOSED``) and illegal
   re-decisions of a rejected card by the M2 FSM gate (``ILLEGAL_FSM_TRANSITION``) — never
   silently accepted, never double-applied.
3. **Time-driven receivables**: ``scan_overdue_invoices`` is the canonical ``ClockDaemon``
   entry point (also callable by ``ArAccountant``); it emits idempotent dunning ``WorkItem``s to
   the ArAccountant role — zero polling, the Clock simply calls this governed action.
4. **Legacy CRM write-back stays peripheral**: ``LegacyCrmOrderService`` exposes exactly one
   side-effecting operation ``push_order_status``; ``LegacyCrmInvoiceService`` exposes two more
   (``push_invoice`` / ``push_payment``) for the real CRM invoice & payment tables.
   ``issue_invoice`` / ``register_payment`` / ``allocate_payment`` only *enqueue* the intent
   inside their transaction, and the bound adapter performs the physical write after COMMIT
   (zero in-tx network IO, Gate 3).

Builder MCP usage note: this module imports the base *module* (``from examples._archive.o2c.domain import o2c_domain``)
instead of its ``o2c`` instance, so exactly one ``Ontology`` object (``retail``) lives in this
module's namespace. If a caller ever mixes multiple ontologies into one module, pass ``attr="retail"``.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import ClassVar

from openontology import (
    AgentInterface,
    Entity,
    InvariantError,
    Ontology,
    Ref,
    Role,
    ServiceInterface,
    TxContext,
    WorkItem,
    action,
    field,
    skill,
    sop,
)

# NOTE: import the base module object (not ``o2c``) — keeps this namespace with exactly one
# Ontology instance so Builder MCP ``_find_ontology`` can resolve ``retail`` unambiguously.
from examples._archive.o2c.domain import o2c_domain
from examples._archive.o2c.domain.o2c_domain import CustomerProfile, SalesOrder, create_order

retail = Ontology("retail_o2c", description="零售订单到回款", extends=(o2c_domain.o2c,))

# Feishu approval policy thresholds (CNY). A manager may act directly at or below them;
# above them an explicit RetailApprovalCard + Feishu human decision is mandatory.
DISCOUNT_APPROVAL_THRESHOLD = 500.0
RETURN_APPROVAL_THRESHOLD = 500.0

APPROVAL_TYPES = ("discount", "refund", "credit_override")
_APPROVAL_TARGET = "FeishuApprovalBot"
_CRM_TARGET = "LegacyCrmOrderService"
_CRM_INVOICE_TARGET = "LegacyCrmInvoiceService"
_EPS = 1e-6


# =====================================================================
# Quadrant 1 (CNS · Symbolic): Retail O2C Entities
# =====================================================================
@retail.entity
class RetailStore(Entity):
    """Retail store / channel master data (org-scoped row-level isolation)."""

    store_id: str = field(primary_key=True)
    name: str
    org: str = field(default="HQ", index=True, rls_tag=True)
    channel: str = "OFFLINE"
    region: str = ""


@retail.entity
class Invoice(Entity):
    """Accounts-receivable invoice issued against a confirmed/delivered sales order."""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "issued": ("settled", "voided"),
        "settled": (),
        "voided": (),
    }

    invoice_id: str = field(primary_key=True)
    order_id: Ref[SalesOrder]
    amount: float = 0.0
    paid_amount: float = 0.0
    due_date: date = field(default_factory=lambda: date.today() + timedelta(days=30))
    status: str = field(default="issued", index=True)

    @action(roles=("ArAccountant",), description="作废尚未收到任何核销款的发票。")
    def void(self, *, reason: str = "") -> None:
        if self.paid_amount > _EPS:
            raise InvariantError(
                f"Invoice {self.invoice_id} already has allocated {self.paid_amount}; void is forbidden",
                code="INVOICE_HAS_ALLOCATION",
            )
        self.status = "voided"


@retail.entity
class Payment(Entity):
    """Customer cash receipt (accounts-receivable collection)."""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "received": ("allocated", "bounced"),
        "allocated": ("cleared", "bounced"),
        "cleared": (),
        "bounced": (),
    }

    payment_id: str = field(primary_key=True)
    customer_id: Ref[CustomerProfile]
    amount: float = 0.0
    allocated_amount: float = 0.0
    channel: str = "BANK"
    status: str = field(default="received", index=True)

    @action(roles=("ArAccountant",), description="确认回款清算完成（要求该笔回款已全额核销）。")
    def clear(self) -> None:
        if self.status != "allocated":
            raise InvariantError(
                f"Payment {self.payment_id} must be allocated before clearing (now {self.status!r})",
                code="PAYMENT_NOT_ALLOCATED",
            )
        if self.allocated_amount + _EPS < self.amount:
            raise InvariantError(
                f"Payment {self.payment_id} not fully allocated "
                f"({self.allocated_amount}/{self.amount}); clearing is forbidden",
                code="PAYMENT_NOT_FULLY_ALLOCATED",
            )
        self.status = "cleared"

    @action(roles=("ArAccountant",), description="登记回款退回（仅未核销的到账回款可退回）。")
    def bounce(self, *, reason: str = "") -> None:
        if self.allocated_amount > _EPS:
            raise InvariantError(
                f"Payment {self.payment_id} already allocated {self.allocated_amount}; "
                "reverse allocations before bouncing",
                code="PAYMENT_HAS_ALLOCATION",
            )
        self.status = "bounced"


@retail.entity
class PaymentAllocation(Entity):
    """Governed netting line: one Payment amount applied to one Invoice (append-only fact)."""

    allocation_id: str = field(primary_key=True)
    payment_id: Ref[Payment]
    invoice_id: Ref[Invoice]
    amount: float = 0.0


@retail.entity
class SalesReturn(Entity):
    """Retail return request; large amounts require a prior Feishu approval card."""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "requested": ("approved", "rejected"),
        "approved": ("credited", "closed"),
        "rejected": (),
        "credited": (),
        "closed": (),
    }

    return_id: str = field(primary_key=True)
    order_id: Ref[SalesOrder]
    amount: float = 0.0
    reason: str = ""
    status: str = field(default="requested", index=True)

    @action(roles=("RetailStoreManager",), description="审批通过退货（超阈值退货必须已有批准的飞书审批卡）。")
    def approve(self, tx: TxContext, *, note: str = "") -> None:
        if self.amount > RETURN_APPROVAL_THRESHOLD and not _approved_refund_cards(tx, self.return_id):
            raise InvariantError(
                f"Return {self.return_id} amount {self.amount} exceeds "
                f"{RETURN_APPROVAL_THRESHOLD}; an approved RetailApprovalCard is required",
                code="RETURN_APPROVAL_REQUIRED",
            )
        self.status = "approved"

    @action(roles=("RetailStoreManager", "ArAccountant"), description="驳回退货申请。")
    def reject(self, *, reason: str = "") -> None:
        self.status = "rejected"

    @action(roles=("ArAccountant",), description="退款已入账：退货单转已退款。")
    def mark_credited(self) -> None:
        self.status = "credited"

    @action(roles=("ArAccountant",), description="无需实际退款，直接结案。")
    def close(self) -> None:
        self.status = "closed"


@retail.entity
class RetailApprovalCard(WorkItem):
    """M1 explicit approval collaboration card pushed to the Feishu approval organ.

    ``WorkItem`` is the only cross-boundary neural signal; this M1 subclass carries the retail
    approval context. ``apply_approval_decision`` is the sole governed write-back entry point:
    the business object (order amount / customer credit limit / pending return) is mutated
    *inside* this @action and then the card itself becomes COMPLETED / REJECTED, so a Feishu
    decision can never bypass the ledger, the ``@invariant`` axioms or the FSM gate.

    Note on the ``WorkItem`` target guard: because ``to_target="FeishuApprovalBot"``, only the
    approval organ or the issuing role (``from_role``) may invoke this action — both are listed
    in ``roles`` below so the Feishu human channel and the requesting store manager can report
    the same decision through the exact same governed write path.
    """

    approval_type: str = "discount"
    order_id: Ref[SalesOrder]
    return_id: Ref[SalesReturn] = field(default="", nullable=True)
    amount: float = 0.0
    decision: str = ""
    comment: str = ""

    @action(
        roles=("FeishuApprovalBot", "RetailStoreManager"),
        description="依据飞书人工审批结论回写业务对象的唯一受控裁决入口（审批器官与发起门店店长均可调用）。",
    )
    def apply_approval_decision(self, tx: TxContext, *, decision: str, comment: str = "") -> str:
        if decision not in ("approved", "rejected"):
            raise InvariantError(
                f"Invalid approval decision {decision!r}; expected 'approved' | 'rejected'",
                code="INVALID_APPROVAL_DECISION",
            )
        if self.approval_type not in APPROVAL_TYPES:
            raise InvariantError(
                f"Unknown approval_type {self.approval_type!r}; expected one of {APPROVAL_TYPES}",
                code="UNKNOWN_APPROVAL_TYPE",
            )
        if self.status in ("COMPLETED", "CANCELLED"):
            raise InvariantError(
                f"Approval card {self.item_id} is already {self.status}; re-deciding is forbidden",
                code="APPROVAL_CARD_ALREADY_CLOSED",
            )
        self.decision = decision
        self.comment = comment
        if decision == "rejected":
            self.status = "REJECTED"
            return "rejected"

        order = tx.require(SalesOrder, self.order_id)
        if self.approval_type == "discount":
            if order.status not in ("draft", "confirmed"):
                raise InvariantError(
                    f"Order {order.order_id} in status {order.status!r} cannot take a discount",
                    code="DISCOUNT_ORDER_STATE_FORBIDDEN",
                )
            if order.amount_total - self.amount <= _EPS:
                raise InvariantError(
                    f"Discount {self.amount} would zero out order {order.order_id}",
                    code="DISCOUNT_EXCEEDS_ORDER_AMOUNT",
                )
            order.amount_total = round(order.amount_total - self.amount, 2)
        elif self.approval_type == "credit_override":
            if order.status != "draft":
                raise InvariantError(
                    f"Order {order.order_id} in status {order.status!r} no longer needs a credit override",
                    code="CREDIT_OVERRIDE_ORDER_NOT_DRAFT",
                )
            customer = tx.follow(order, "customer_id")
            if self.amount > customer.credit_limit:
                customer.credit_limit = self.amount
            order.status = "confirmed"
        else:  # refund
            if not self.return_id:
                raise InvariantError(
                    f"Refund approval card {self.item_id} has no linked return",
                    code="REFUND_RETURN_MISSING",
                )
            ret = tx.require(SalesReturn, self.return_id)
            if ret.status != "requested":
                raise InvariantError(
                    f"Return {ret.return_id} in status {ret.status!r} is not pending approval",
                    code="RETURN_NOT_PENDING",
                )
            ret.status = "approved"

        # NOTE: an already COMPLETED/CANCELLED card is rejected above (never double-apply a
        # discount / credit override); deciding an already REJECTED card is deliberately left
        # to the M2 FSM gate, which raises ILLEGAL_FSM_TRANSITION and rolls the whole diff back.
        self.status = "COMPLETED"
        return "approved"


def _approved_refund_cards(tx: TxContext, return_id: str) -> list[RetailApprovalCard]:
    """Return Feishu approval cards that approved the given return (read-only helper)."""
    return [
        card
        for card in tx.query(RetailApprovalCard)
        if card.approval_type == "refund"
        and card.return_id == return_id
        and card.status == "COMPLETED"
        and card.decision == "approved"
    ]


def _enqueue_order_status_sync(
    tx: TxContext,
    *,
    work_item_id: str,
    order: SalesOrder,
    changes: dict,
) -> None:
    """Enqueue (never perform!) a legacy-CRM order write-back intent inside the transaction.

    ``customer_id`` / ``amount_total`` travel with the envelope so the peripheral
    ``LegacyCrmOrderService`` adapter can resolve the real CRM account and order total
    (e.g. BottleCRM ``orders.account_id`` / ``orders.total_amount``) without ever reading
    the brain's internal entities. This is envelope metadata only — no business semantics
    are changed here.
    """
    tx.add(
        WorkItem(
            item_id=work_item_id,
            from_role=tx.actor.role,
            to_target=_CRM_TARGET,
            operation="push_order_status",
            summary=f"回写老 CRM 订单 {order.order_id} 状态 {order.status}",
            payload={
                "order_id": order.order_id,
                "customer_id": order.customer_id,
                "amount_total": order.amount_total,
                "status": order.status,
                "changes": dict(changes),
            },
        )
    )


def _order_currency(order: SalesOrder) -> str:
    """Resolve the order currency from the base ``Money`` value (fallback ``CNY``)."""
    price = getattr(order, "price", None)
    currency = getattr(price, "currency", "") if price is not None else ""
    return str(currency or "CNY")


def _enqueue_invoice_push(
    tx: TxContext,
    *,
    work_item_id: str,
    invoice_id: str,
    order: SalesOrder,
    amount: float,
    due_date: str,
) -> None:
    """Enqueue (never perform!) a legacy-CRM invoice write-back intent inside the transaction."""
    tx.add(
        WorkItem(
            item_id=work_item_id,
            from_role=tx.actor.role,
            to_target=_CRM_INVOICE_TARGET,
            operation="push_invoice",
            summary=f"回写老 CRM 发票 {invoice_id} / 订单 {order.order_id}",
            payload={
                "invoice_id": invoice_id,
                "order_id": order.order_id,
                "customer_id": order.customer_id,
                "amount": amount,
                "paid_amount": 0.0,
                "status": "issued",
                "due_date": due_date,
                "currency": _order_currency(order),
            },
        )
    )


def _enqueue_payment_push(
    tx: TxContext,
    *,
    work_item_id: str,
    allocation_id: str,
    payment: Payment,
    invoice: Invoice,
    order: SalesOrder,
    amount: float,
) -> None:
    """Enqueue (never perform!) a legacy-CRM payment write-back intent inside the transaction."""
    tx.add(
        WorkItem(
            item_id=work_item_id,
            from_role=tx.actor.role,
            to_target=_CRM_INVOICE_TARGET,
            operation="push_payment",
            summary=f"回写老 CRM 回款 {payment.payment_id} / 发票 {invoice.invoice_id}",
            payload={
                "payment_id": payment.payment_id,
                "invoice_id": invoice.invoice_id,
                "customer_id": order.customer_id,
                "amount": amount,
                "allocation_id": allocation_id,
                "channel": payment.channel,
                "payment_date": date.today().isoformat(),
            },
        )
    )


# =====================================================================
# Governed cross-entity @actions (sole write gateway)
# =====================================================================
@retail.action(roles=("RetailStoreManager",), description="登记零售门店主数据。")
def open_retail_store(
    tx: TxContext,
    store_id: str,
    name: str,
    org: str = "HQ",
    channel: str = "OFFLINE",
    region: str = "",
) -> str:
    if tx.get(RetailStore, store_id) is not None:
        raise InvariantError(f"Store {store_id} already exists", code="STORE_ALREADY_EXISTS")
    tx.add(RetailStore(store_id=store_id, name=name, org=org, channel=channel, region=region))
    return store_id


@retail.action(roles=("ArAccountant",), description="为已确认/已交付订单开具应收发票（一单一票）并投递 CRM 回写意图。")
def issue_invoice(
    tx: TxContext,
    invoice_id: str,
    order_id: str,
    amount: float = 0.0,
    due_days: int = 30,
    sync_work_item_id: str = "",
    crm_invoice_work_item_id: str = "",
) -> str:
    order = tx.require(SalesOrder, order_id)
    if order.status not in ("confirmed", "delivered"):
        raise InvariantError(
            f"Order {order_id} in status {order.status!r} is not billable yet",
            code="ORDER_NOT_BILLABLE",
        )
    active = [inv for inv in tx.query(Invoice, order_id=order_id) if inv.status != "voided"]
    if active:
        raise InvariantError(
            f"Order {order_id} already has live invoice {active[0].invoice_id}",
            code="ORDER_ALREADY_INVOICED",
        )
    if due_days < 0:
        raise InvariantError("due_days must be >= 0", code="INVOICE_DUE_DAYS_NEGATIVE")
    billed = order.amount_total if amount <= 0 else round(amount, 2)
    if billed <= 0:
        raise InvariantError("Invoice amount must be > 0", code="INVOICE_AMOUNT_POSITIVE")
    if billed > order.amount_total + _EPS:
        raise InvariantError(
            f"Invoice amount {billed} exceeds order amount {order.amount_total}",
            code="INVOICE_EXCEEDS_ORDER_AMOUNT",
        )
    tx.add(
        Invoice(
            invoice_id=invoice_id,
            order_id=order_id,
            amount=billed,
            due_date=date.today() + timedelta(days=due_days),
            status="issued",
        )
    )
    if sync_work_item_id:
        _enqueue_order_status_sync(
            tx,
            work_item_id=sync_work_item_id,
            order=order,
            changes={"invoice_id": invoice_id, "invoice_status": "issued"},
        )
    if crm_invoice_work_item_id:
        _enqueue_invoice_push(
            tx,
            work_item_id=crm_invoice_work_item_id,
            invoice_id=invoice_id,
            order=order,
            amount=billed,
            due_date=(date.today() + timedelta(days=due_days)).isoformat(),
        )
    return invoice_id


@retail.action(roles=("ArAccountant",), description="登记客户回款到账（received），可选投递 CRM 回写意图。")
def register_payment(
    tx: TxContext,
    payment_id: str,
    customer_id: str,
    amount: float,
    channel: str = "BANK",
    order_id: str = "",
    sync_work_item_id: str = "",
) -> str:
    tx.require(CustomerProfile, customer_id)
    if amount <= 0:
        raise InvariantError("Payment amount must be > 0", code="PAYMENT_AMOUNT_POSITIVE")
    tx.add(
        Payment(
            payment_id=payment_id,
            customer_id=customer_id,
            amount=amount,
            channel=channel,
            status="received",
        )
    )
    if sync_work_item_id:
        if not order_id:
            raise InvariantError(
                "order_id is required when a CRM sync WorkItem is requested",
                code="CRM_SYNC_ORDER_REQUIRED",
            )
        order = tx.require(SalesOrder, order_id)
        _enqueue_order_status_sync(
            tx,
            work_item_id=sync_work_item_id,
            order=order,
            changes={"payment_id": payment_id, "payment_status": "received", "amount": amount},
        )
    return payment_id


@retail.action(roles=("ArAccountant",), description="核销回款：把回款分摊到发票，全额时自动结清/标记已分摊并投递 CRM 回写。")
def allocate_payment(
    tx: TxContext,
    allocation_id: str,
    payment_id: str,
    invoice_id: str,
    amount: float,
    sync_work_item_id: str = "",
    crm_payment_work_item_id: str = "",
) -> str:
    payment = tx.require(Payment, payment_id)
    invoice = tx.require(Invoice, invoice_id)
    if amount <= 0:
        raise InvariantError("Allocation amount must be > 0", code="ALLOCATION_AMOUNT_POSITIVE")
    if payment.status not in ("received", "allocated"):
        raise InvariantError(
            f"Payment {payment_id} in status {payment.status!r} cannot be allocated",
            code="PAYMENT_NOT_ALLOCATABLE",
        )
    if invoice.status != "issued":
        raise InvariantError(
            f"Invoice {invoice_id} in status {invoice.status!r} is not open for allocation",
            code="INVOICE_NOT_OPEN",
        )
    order = tx.follow(invoice, "order_id")
    if order.customer_id != payment.customer_id:
        raise InvariantError(
            f"Payment customer {payment.customer_id} differs from invoice order customer {order.customer_id}",
            code="ALLOCATION_CUSTOMER_MISMATCH",
        )
    payment_remaining = round(payment.amount - payment.allocated_amount, 2)
    invoice_remaining = round(invoice.amount - invoice.paid_amount, 2)
    if amount > payment_remaining + _EPS:
        raise InvariantError(
            f"Allocation {amount} exceeds payment remaining balance {payment_remaining}",
            code="ALLOCATION_EXCEEDS_PAYMENT_BALANCE",
        )
    if amount > invoice_remaining + _EPS:
        raise InvariantError(
            f"Allocation {amount} exceeds invoice open balance {invoice_remaining}",
            code="ALLOCATION_EXCEEDS_INVOICE_BALANCE",
        )

    tx.add(
        PaymentAllocation(
            allocation_id=allocation_id,
            payment_id=payment_id,
            invoice_id=invoice_id,
            amount=amount,
        )
    )
    payment.allocated_amount = round(payment.allocated_amount + amount, 2)
    invoice.paid_amount = round(invoice.paid_amount + amount, 2)
    just_settled = invoice.status != "settled" and invoice.paid_amount + _EPS >= invoice.amount
    if invoice.paid_amount + _EPS >= invoice.amount:
        invoice.status = "settled"
    if payment.allocated_amount + _EPS >= payment.amount:
        payment.status = "allocated"
    if sync_work_item_id:
        if not just_settled:
            raise InvariantError(
                "CRM sync is only emitted when this allocation fully settles the invoice",
                code="CRM_SYNC_REQUIRES_SETTLEMENT",
            )
        _enqueue_order_status_sync(
            tx,
            work_item_id=sync_work_item_id,
            order=order,
            changes={"invoice_id": invoice_id, "invoice_status": "settled"},
        )
    if crm_payment_work_item_id:
        _enqueue_payment_push(
            tx,
            work_item_id=crm_payment_work_item_id,
            allocation_id=allocation_id,
            payment=payment,
            invoice=invoice,
            order=order,
            amount=amount,
        )
    return allocation_id


@retail.action(roles=("RetailStoreManager",), description="店长可直接批准的授权内折扣（≤ 阈值）。")
def apply_discount(tx: TxContext, order_id: str, amount: float) -> str:
    order = tx.require(SalesOrder, order_id)
    if amount <= 0:
        raise InvariantError("Discount amount must be > 0", code="DISCOUNT_AMOUNT_POSITIVE")
    if amount > DISCOUNT_APPROVAL_THRESHOLD + _EPS:
        raise InvariantError(
            f"Discount {amount} exceeds manager authority {DISCOUNT_APPROVAL_THRESHOLD}; "
            "request a Feishu approval card instead",
            code="DISCOUNT_REQUIRES_APPROVAL",
        )
    if order.status not in ("draft", "confirmed"):
        raise InvariantError(
            f"Order {order_id} in status {order.status!r} cannot take a discount",
            code="DISCOUNT_ORDER_STATE_FORBIDDEN",
        )
    if order.amount_total - amount <= _EPS:
        raise InvariantError(
            f"Discount {amount} would zero out order {order_id}",
            code="DISCOUNT_EXCEEDS_ORDER_AMOUNT",
        )
    order.amount_total = round(order.amount_total - amount, 2)
    return order_id


@retail.action(roles=("RetailStoreManager",), description="客户发起退货申请。")
def create_return(tx: TxContext, return_id: str, order_id: str, amount: float, reason: str = "") -> str:
    order = tx.require(SalesOrder, order_id)
    if amount <= 0:
        raise InvariantError("Return amount must be > 0", code="RETURN_AMOUNT_POSITIVE")
    if amount > order.amount_total + _EPS:
        raise InvariantError(
            f"Return amount {amount} exceeds order amount {order.amount_total}",
            code="RETURN_EXCEEDS_ORDER_AMOUNT",
        )
    tx.add(
        SalesReturn(
            return_id=return_id,
            order_id=order_id,
            amount=round(amount, 2),
            reason=reason,
            status="requested",
        )
    )
    return return_id


@retail.action(
    roles=("ClockDaemon", "ArAccountant"),
    description="Clock 驱动的应收逾期扫描：为逾期未收发票幂等投递催收 WorkItem 给应收会计。",
)
def scan_overdue_invoices(tx: TxContext, as_of: date | None = None, item_prefix: str = "DUN") -> int:
    today = as_of or date.today()
    # Idempotent across scan periods: never spam a second dunning todo while one is still open.
    open_dunning = {
        str(item.payload.get("invoice_id") or "")
        for item in tx.query(WorkItem, to_target="ArAccountant")
        if item.operation == "dunning" and item.status in ("OPEN", "IN_PROGRESS")
    }
    created = 0
    for invoice in tx.query(Invoice):
        if invoice.status != "issued":
            continue
        if invoice.paid_amount + _EPS >= invoice.amount:
            continue
        if invoice.due_date >= today:
            continue
        if invoice.invoice_id in open_dunning:
            continue
        item_id = f"{item_prefix}-{invoice.invoice_id}-{today.isoformat()}"
        if tx.get(WorkItem, item_id) is not None:
            continue
        tx.add(
            WorkItem(
                item_id=item_id,
                from_role=tx.actor.role,
                to_target="ArAccountant",
                operation="dunning",
                summary=(
                    f"应收逾期催收：发票 {invoice.invoice_id} 未收金额 "
                    f"{round(invoice.amount - invoice.paid_amount, 2)}"
                ),
                payload={
                    "invoice_id": invoice.invoice_id,
                    "order_id": invoice.order_id,
                    "due_date": invoice.due_date.isoformat(),
                    "open_amount": round(invoice.amount - invoice.paid_amount, 2),
                },
            )
        )
        created += 1
    return created


# --- Feishu approval collaboration: request cards (Post-Commit auto push) ----
@retail.action(roles=("RetailStoreManager",), description="为超额折扣发起飞书审批卡（Post-Commit 自动推送）。")
def request_discount_approval(
    tx: TxContext,
    card_id: str,
    order_id: str,
    amount: float,
    summary: str = "",
) -> str:
    order = tx.require(SalesOrder, order_id)
    if amount <= DISCOUNT_APPROVAL_THRESHOLD + _EPS:
        raise InvariantError(
            f"Discount {amount} is within manager authority; use apply_discount directly",
            code="DISCOUNT_WITHIN_DIRECT_AUTHORITY",
        )
    if order.amount_total - amount <= _EPS:
        raise InvariantError(
            f"Discount {amount} would zero out order {order_id}",
            code="DISCOUNT_EXCEEDS_ORDER_AMOUNT",
        )
    tx.add(
        RetailApprovalCard(
            item_id=card_id,
            from_role=tx.actor.role,
            to_target=_APPROVAL_TARGET,
            operation="review_retail_approval",
            summary=summary or f"超额折扣审批 {amount:.2f} / 订单 {order_id}",
            payload={"approval_type": "discount", "order_id": order_id, "amount": round(amount, 2)},
            approval_type="discount",
            order_id=order_id,
            amount=round(amount, 2),
        )
    )
    return card_id


@retail.action(roles=("RetailStoreManager",), description="为超授信订单发起飞书信用额度审批卡。")
def request_credit_override_approval(
    tx: TxContext,
    card_id: str,
    order_id: str,
    summary: str = "",
) -> str:
    order = tx.require(SalesOrder, order_id)
    if order.status != "draft":
        raise InvariantError(
            f"Order {order_id} in status {order.status!r} does not need a credit override",
            code="CREDIT_OVERRIDE_ORDER_NOT_DRAFT",
        )
    tx.add(
        RetailApprovalCard(
            item_id=card_id,
            from_role=tx.actor.role,
            to_target=_APPROVAL_TARGET,
            operation="review_retail_approval",
            summary=summary or f"信用超额审批 / 订单 {order_id} / 金额 {order.amount_total:.2f}",
            payload={
                "approval_type": "credit_override",
                "order_id": order_id,
                "amount": round(order.amount_total, 2),
            },
            approval_type="credit_override",
            order_id=order_id,
            amount=round(order.amount_total, 2),
        )
    )
    return card_id


@retail.action(roles=("RetailStoreManager",), description="为超额退货发起飞书审批卡。")
def request_refund_approval(
    tx: TxContext,
    card_id: str,
    return_id: str,
    summary: str = "",
) -> str:
    ret = tx.require(SalesReturn, return_id)
    if ret.amount <= RETURN_APPROVAL_THRESHOLD + _EPS:
        raise InvariantError(
            f"Return {return_id} amount {ret.amount} is within manager authority; approve it directly",
            code="RETURN_WITHIN_DIRECT_AUTHORITY",
        )
    if ret.status != "requested":
        raise InvariantError(
            f"Return {return_id} in status {ret.status!r} is not pending approval",
            code="RETURN_NOT_PENDING",
        )
    tx.add(
        RetailApprovalCard(
            item_id=card_id,
            from_role=tx.actor.role,
            to_target=_APPROVAL_TARGET,
            operation="review_retail_approval",
            summary=summary or f"超额退货审批 {ret.amount:.2f} / 退货单 {return_id}",
            payload={"approval_type": "refund", "return_id": return_id, "amount": round(ret.amount, 2)},
            approval_type="refund",
            order_id=ret.order_id,
            return_id=return_id,
            amount=round(ret.amount, 2),
        )
    )
    return card_id


# =====================================================================
# Quadrant 2 (CNS · Connectionist): Internal Roles (ontology-aware, OSDK only)
# =====================================================================
@retail.role
class ArAccountant(Role):
    """应收会计：开票、登记回款、核销、清算、退款、逾期催收（经 OSDK，不碰物理世界）。"""

    allowed_actions = (
        issue_invoice,
        register_payment,
        allocate_payment,
        Invoice.void,
        Payment.clear,
        Payment.bounce,
        SalesReturn.mark_credited,
        SalesReturn.close,
        SalesReturn.reject,
        scan_overdue_invoices,
        WorkItem.start,
        WorkItem.complete,
    )

    @sop(trigger="收到开票 / 回款登记 / 账期催收待办或回款退回通知")
    def reconcile_receivables(self) -> str:
        """1. 对已确认订单调用 issue_invoice 开票（可带 due_days 与 CRM 回写 WorkItem）。
        2. 回款到账调用 register_payment 登记，再用 allocate_payment 逐笔核销到发票。
        3. 核销完成后调用 Payment.clear 清算；仅当回款被银行退回且未核销时才 Payment.bounce。
        4. 逾期催收：ClockDaemon 会周期调用 scan_overdue_invoices 生成催收 WorkItem；
           应收会计在收件箱看到 dunning 待办后跟催并在办结时 WorkItem.complete 留痕。
        """


@retail.role
class RetailStoreManager(Role):
    """门店店长：下单确认、授权内折扣、退货申请与超阈值飞书审批（审批卡由 FeishuApprovalBot 裁决）。"""

    allowed_actions = (
        open_retail_store,
        create_order,
        "SalesOrder.confirm",
        "SalesOrder.cancel",
        apply_discount,
        create_return,
        SalesReturn.approve,
        SalesReturn.reject,
        request_discount_approval,
        request_credit_override_approval,
        request_refund_approval,
        RetailApprovalCard.apply_approval_decision,
        WorkItem.start,
        WorkItem.complete,
        WorkItem.cancel,
    )
    can_delegate_to = ("FeishuApprovalBot",)

    @sop(trigger="门店订单确认 / 折扣申请 / 退货申请 / 信用超额审批待办")
    def manage_store_orders(self) -> str:
        """1. 用 create_order 建单、SalesOrder.confirm 确认（超授信会被 CREDIT_LIMIT_EXCEEDED 拦截）。
        2. 超授信订单调用 request_credit_override_approval 发飞书审批卡，不得自行强推。
        3. ≤ DISCOUNT_APPROVAL_THRESHOLD 的折扣直接 apply_discount；超出则 request_discount_approval。
        4. 退货用 create_return，≤ RETURN_APPROVAL_THRESHOLD 可直接 SalesReturn.approve，
           超出先 request_refund_approval；飞书人工在审批卡上裁决后，由 FeishuApprovalBot
           或本岗位经 OSDK 调用 RetailApprovalCard.apply_approval_decision 受控回写业务对象
           （严禁自审自批，也不得绕过该动作直接改订单/退货状态）。
        """


# =====================================================================
# Quadrant 3 (Peripheral · Symbolic): ServiceInterfaces (OpenAPI 3.1)
# =====================================================================
@retail.service_interface
class LegacyCrmOrderService(ServiceInterface):
    """老 CRM 订单同步契约（确定性 OpenAPI 3.1 边界，对内部本体论完全无知）。"""

    def push_order_status(
        self,
        order_id: str,
        status: str,
        changes: dict,
        customer_id: str = "",
        amount_total: float = 0.0,
    ) -> dict:
        """【有副作用】把订单状态/开票/回款结果回写老 CRM。
        该 op 绝不能在 DB 事务内调用，只能由 ``LegacyCrmOrderService`` WorkItem 在
        本地事务 COMMIT 之后经适配器 push 触发（Gate 3：零事务内网络 IO）。

        ``customer_id`` / ``amount_total`` 由适配器解析后用于匹配真实 CRM 订单
        （如 BottleCRM ``orders.account_id`` / ``orders.total_amount``）；二者均带
        默认值，仅作外周定位元数据，不改变本域任何业务语义。
        """


@retail.service_interface
class LegacyCrmInvoiceService(ServiceInterface):
    """老 CRM 发票/回款同步契约（确定性 OpenAPI 3.1 边界，对内部本体论完全无知）。"""

    def push_invoice(
        self,
        invoice_id: str,
        order_id: str,
        customer_id: str,
        amount: float,
        paid_amount: float,
        status: str,
        due_date: str = "",
        currency: str = "CNY",
    ) -> dict:
        """【有副作用】把大脑发票落库到老 CRM 的 invoice 表（BottleCRM ``invoices``）。
        该 op 绝不能在 DB 事务内调用，只能由 ``LegacyCrmInvoiceService`` WorkItem 在本地事务
        COMMIT 之后经适配器 push 触发（Gate 3：零事务内网络 IO）。
        ``due_date`` 为 ISO 日期串、``currency`` 缺省 CNY，均为外周落库元数据，不改本域语义。
        """

    def push_payment(
        self,
        payment_id: str,
        invoice_id: str,
        customer_id: str,
        amount: float,
        allocation_id: str = "",
        channel: str = "BANK",
        payment_date: str = "",
    ) -> dict:
        """【有副作用】把核销后的回款落库到老 CRM 的 payment 表（BottleCRM ``payments``）。
        只能由 ``LegacyCrmInvoiceService`` WorkItem 在 COMMIT 之后经适配器 push 触发，
        严禁在 DB 事务内调用；``amount`` 为本次核销金额、``payment_date`` 为 ISO 日期串。
        """


# =====================================================================
# Quadrant 4 (Peripheral · Connectionist): AgentInterfaces (A2A Card)
# =====================================================================
@retail.agent_interface
class FeishuApprovalBot(AgentInterface):
    """飞书审批机器人（自家受控器官）：把审批卡推送给飞书人工审批，并交回结论。"""

    trust = "organ"
    protocol = "human/feishu"

    @skill(input_modes=("approval_card",), output_modes=("decision", "comment"))
    def review_retail_approval(self) -> str:
        """审阅折扣/退货/信用超额审批卡并给出 approved/rejected 与意见；
        结论必须经 RetailApprovalCard.apply_approval_decision 受控动作回写业务对象
        （飞书人工审批后由飞书审批器官或发起门店店长经 OSDK 调用）。"""


# =====================================================================
# Global @invariants (M2 axioms, enforced on every governed write)
# =====================================================================
@retail.invariant(code="ALLOCATION_OVERALLOCATION_FORBIDDEN")
def check_allocation_balances(tx: TxContext) -> None:
    """Allocation sums can never exceed the payment amount or the invoice amount."""
    payment_totals: dict[str, float] = {}
    invoice_totals: dict[str, float] = {}
    for allocation in tx.query(PaymentAllocation):
        payment_totals[allocation.payment_id] = payment_totals.get(allocation.payment_id, 0.0) + allocation.amount
        invoice_totals[allocation.invoice_id] = invoice_totals.get(allocation.invoice_id, 0.0) + allocation.amount

    for payment in tx.query(Payment):
        allocated = payment_totals.get(payment.payment_id, 0.0)
        if allocated > payment.amount + _EPS:
            raise InvariantError(
                f"Payment {payment.payment_id} overallocated: {allocated} > {payment.amount}",
                code="PAYMENT_OVERALLOCATED",
            )
        if abs(payment.allocated_amount - allocated) > _EPS:
            raise InvariantError(
                f"Payment {payment.payment_id} allocated_amount drift: "
                f"field={payment.allocated_amount} ledger={allocated}",
                code="PAYMENT_ALLOCATION_DRIFT",
            )

    for invoice in tx.query(Invoice):
        collected = invoice_totals.get(invoice.invoice_id, 0.0)
        if collected > invoice.amount + _EPS:
            raise InvariantError(
                f"Invoice {invoice.invoice_id} overcollected: {collected} > {invoice.amount}",
                code="INVOICE_OVERCOLLECTED",
            )
        if abs(invoice.paid_amount - collected) > _EPS:
            raise InvariantError(
                f"Invoice {invoice.invoice_id} paid_amount drift: field={invoice.paid_amount} ledger={collected}",
                code="INVOICE_PAYMENT_DRIFT",
            )
        if invoice.status == "settled" and collected + _EPS < invoice.amount:
            raise InvariantError(
                f"Invoice {invoice.invoice_id} marked settled but only {collected}/{invoice.amount} collected",
                code="SETTLED_INVOICE_UNDERCOLLECTED",
            )
