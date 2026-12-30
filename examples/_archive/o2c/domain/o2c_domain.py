"""Reference O2C domain ontology in OpenOntology v2 Pure PIM DSL (2 x 2 Matrix).

ZERO SQLAlchemy imports, ZERO IO, ZERO ingest_perception backdoors.
Demonstrates:
* CNS Symbolic: Entity (CustomerProfile, SalesOrder, ExportOrder, Delivery, CreditApprovalCard)
* CNS Connectionist: Role (SalesRep, SalesManager with natural-language @sop)
* Peripheral Symbolic: ServiceInterface (LegacyCrmService, LawRagService @readonly)
* Peripheral Connectionist: AgentInterface (FinanceHuman[organ], SupplierCorp[counterparty])
"""

from __future__ import annotations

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
    Value,
    WorkItem,
    action,
    field,
    readonly,
    skill,
    sop,
)

o2c = Ontology("std_o2c")


class Money(Value):
    amount: float
    currency: str = "CNY"


class LawCitation(Value):
    clause_id: str
    excerpt: str


# =====================================================================
# Quadrant 1 (CNS · Symbolic): Entities
# =====================================================================
@o2c.entity
class CustomerProfile(Entity):
    customer_id: str = field(primary_key=True)
    name: str
    org: str = field(default="HQ", index=True, rls_tag=True)
    phone: str = ""
    level: str = "SILVER"
    tax_id: str = field(default="", masked=True)
    # Brain-owned analytical/financial fields (do NOT exist in legacy CRM!)
    credit_limit: float = 0.0
    ai_churn_risk: float = 0.0

    @action(roles=("SalesManager", "CrmSyncBot"), description="Update customer phone and emit CRM sync WorkItem.")
    def update_phone(self, tx: TxContext, *, new_phone: str, sync_work_item_id: str = "") -> None:
        old_phone = self.phone
        self.phone = new_phone
        if sync_work_item_id:
            tx.add(
                WorkItem(
                    item_id=sync_work_item_id,
                    from_role=tx.actor.role,
                    to_target="LegacyCrmService",
                    operation="patch_account",
                    summary=f"Sync customer {self.customer_id} phone to legacy CRM",
                    payload={
                        "customer_id": self.customer_id,
                        "expected_before": {"phone": old_phone},
                        "changes": {"phone": new_phone},
                    },
                )
            )


@o2c.entity
class SalesOrder(Entity):
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "draft": ("confirmed", "cancelled"),
        "confirmed": ("delivered", "overdue", "cancelled"),
        "overdue": ("delivered", "cancelled"),
        "delivered": (),
        "cancelled": (),
    }

    order_id: str = field(primary_key=True)
    customer_id: Ref[CustomerProfile]
    org: str = field(default="HQ", index=True, rls_tag=True)
    amount_total: float = 0.0
    price: Money | None = None
    status: str = field(default="draft", index=True)
    ai_risk_note: str = ""

    @property
    def is_open(self) -> bool:
        return self.status in ("draft", "confirmed", "overdue")

    @action(roles=("SalesRep", "SalesManager"), description="Confirm a draft sales order.")
    def confirm(self, tx: TxContext, *, note: str = "") -> str:
        if self.amount_total <= 0:
            raise InvariantError("amount_total must be > 0", code="NON_POSITIVE_AMOUNT")
        customer = tx.follow(self, "customer_id")
        if self.amount_total > customer.credit_limit:  # type: ignore[attr-defined]
            raise InvariantError(
                f"Order {self.order_id} ({self.amount_total}) exceeds credit limit ({customer.credit_limit})",  # type: ignore[attr-defined]
                code="CREDIT_LIMIT_EXCEEDED",
            )
        self.status = "confirmed"
        if note:
            self.ai_risk_note = note
        return f"confirmed:{self.order_id}"

    @action(roles=("SalesRep", "SalesManager"), description="Cancel an order.")
    def cancel(self, *, reason: str = "") -> None:
        self.status = "cancelled"
        if reason:
            self.ai_risk_note = f"cancelled: {reason}"

    @action(roles=("ClockDaemon", "SalesManager"), description="Mark a confirmed order overdue when deadline expires.")
    def mark_overdue(self, *, reason: str = "statutory_deadline_expired") -> None:
        if self.status == "confirmed":
            self.status = "overdue"
            self.ai_risk_note = reason


@o2c.entity
class ExportOrder(SalesOrder):
    """Native Python subclass with Joined-Table polymorphism & method override."""

    customs_code: str = ""

    @action(roles=("SalesManager",), description="Confirm an export order with customs check.")
    def confirm(self, tx: TxContext, *, note: str = "") -> str:
        if not self.customs_code:
            raise InvariantError("ExportOrder requires customs_code", code="MISSING_CUSTOMS_CODE")
        return super().confirm(tx, note=note)


@o2c.entity
class Delivery(Entity):
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "pending": ("done", "cancelled"),
        "done": (),
        "cancelled": (),
    }

    delivery_id: str = field(primary_key=True)
    order_id: Ref[SalesOrder]
    org: str = field(default="HQ", index=True, rls_tag=True)
    status: str = "pending"


@o2c.entity
class CreditApprovalCard(WorkItem):
    """M1 specialization of M2 WorkItem carrying order & credit context."""

    order_id: Ref[SalesOrder]
    requested_amount: float = 0.0


# --- Governed cross-entity @actions (sole write gateway, including CRM sync) ---
@o2c.action(roles=("CrmSyncBot", "SalesManager"), description="Create or partially sync customer fields from CRM.")
def sync_customer_from_crm(
    tx: TxContext,
    customer_id: str,
    name: str | None = None,
    org: str | None = None,
    phone: str | None = None,
    level: str | None = None,
    tax_id: str | None = None,
    credit_limit: float | None = None,
    ai_churn_risk: float | None = None,
) -> str:
    existing = tx.get(CustomerProfile, customer_id)
    if existing is None:
        tx.add(
            CustomerProfile(
                customer_id=customer_id,
                name=name or customer_id,
                org=org or "HQ",
                phone=phone or "",
                level=level or "SILVER",
                tax_id=tax_id or "",
                credit_limit=0.0 if credit_limit is None else credit_limit,
                ai_churn_risk=0.0 if ai_churn_risk is None else ai_churn_risk,
            )
        )
        return customer_id

    if name is not None:
        existing.name = name
    if org is not None:
        existing.org = org
    if phone is not None:
        existing.phone = phone
    if level is not None:
        existing.level = level
    if tax_id is not None:
        existing.tax_id = tax_id
    if credit_limit is not None:
        existing.credit_limit = credit_limit
    if ai_churn_risk is not None:
        existing.ai_churn_risk = ai_churn_risk
    return customer_id


@o2c.action(roles=("SalesRep", "SalesManager"), description="Create a new draft sales order.")
def create_order(
    tx: TxContext,
    order_id: str,
    customer_id: str,
    amount_total: float,
    org: str = "HQ",
    customs_code: str = "",
) -> str:
    tx.require(CustomerProfile, customer_id)
    if customs_code:
        order: SalesOrder = ExportOrder(
            order_id=order_id,
            customer_id=customer_id,
            org=org,
            amount_total=amount_total,
            price=Money(amount=amount_total, currency="USD"),
            customs_code=customs_code,
        )
    else:
        order = SalesOrder(
            order_id=order_id,
            customer_id=customer_id,
            org=org,
            amount_total=amount_total,
            price=Money(amount=amount_total, currency="CNY"),
        )
    tx.add(order)
    return order_id


@o2c.action(roles=("WarehouseOps", "SalesManager"), description="Register a pending delivery for an order.")
def create_delivery(tx: TxContext, delivery_id: str, order_id: str, org: str = "HQ") -> str:
    tx.require(SalesOrder, order_id)
    tx.add(Delivery(delivery_id=delivery_id, order_id=order_id, org=org, status="pending"))
    return delivery_id


@o2c.action(roles=("WarehouseOps",), description="Complete delivery and mark linked order delivered.")
def complete_delivery(tx: TxContext, delivery_id: str) -> None:
    dlv = tx.require(Delivery, delivery_id)
    order = tx.require(SalesOrder, dlv.order_id)
    if order.status not in ("confirmed", "overdue"):
        raise InvariantError("Order must be confirmed before delivery", code="ORDER_NOT_CONFIRMED")
    dlv.status = "done"
    order.status = "delivered"


@o2c.action(roles=("SalesRep", "SalesManager"), description="Dispatch a WorkItem to any Role or peripheral interface.")
def send_work_item(
    tx: TxContext,
    item_id: str,
    to_target: str,
    summary: str,
    operation: str = "",
    payload: dict | None = None,
) -> str:
    tx.add(
        WorkItem(
            item_id=item_id,
            from_role=tx.actor.role,
            to_target=to_target,
            operation=operation,
            summary=summary,
            payload=dict(payload or {}),
            status="OPEN",
        )
    )
    return item_id


@o2c.action(
    roles=("SalesManager",),
    description="Escalate an over-credit order by issuing a CreditApprovalCard to FinanceHuman.",
)
def escalate_credit_approval(tx: TxContext, card_id: str, order_id: str, summary: str) -> str:
    order = tx.require(SalesOrder, order_id)
    card = CreditApprovalCard(
        item_id=card_id,
        from_role="SalesManager",
        to_target="FinanceHuman",
        operation="approve_credit_exception",
        summary=summary,
        payload={"order_id": order.order_id, "amount": order.amount_total},
        order_id=order.order_id,
        requested_amount=order.amount_total,
    )
    tx.add(card)
    return card_id


# =====================================================================
# Quadrant 2 (CNS · Connectionist): Internal Roles (ontology-aware)
# =====================================================================
@o2c.role
class SalesRep(Role):
    """Front-line sales representative handling draft order intake."""

    allowed_actions = (create_order, SalesOrder.confirm, SalesOrder.cancel, send_work_item)


@o2c.role
class SalesManager(Role):
    """Internal CNS sales manager reviewing orders and escalating credit exceptions via OSDK."""

    allowed_actions = (
        SalesOrder.confirm,
        ExportOrder.confirm,
        escalate_credit_approval,
        send_work_item,
        WorkItem.start,
        WorkItem.complete,
    )
    can_delegate_to = ("FinanceHuman", "SupplierCorp")

    @sop(trigger="Incoming order review WorkItem in SalesManager inbox")
    def review_order(self) -> str:
        """
        1. Attempt to confirm the order using SalesOrder.confirm.
        2. If confirmation fails due to CREDIT_LIMIT_EXCEEDED, do NOT force approval;
           call escalate_credit_approval to issue a CreditApprovalCard to FinanceHuman.
        3. Complete the original WorkItem with a concise resolution summary.
        """


# =====================================================================
# Quadrant 3 (Peripheral · Symbolic): ServiceInterfaces (OpenAPI 3.1)
# =====================================================================
@o2c.service_interface
class LegacyCrmService(ServiceInterface):
    """External legacy CRM service contract (bidirectional heterogeneous sync)."""

    def patch_account(self, customer_id: str, changes: dict, expected_before: dict) -> dict: ...


@o2c.service_interface
class LawRagService(ServiceInterface):
    """Read-only unstructured policy & statutory regulation retrieval service (RAG)."""

    @readonly
    def search_policy(self, query: str) -> list[LawCitation]: ...


# =====================================================================
# Quadrant 4 (Peripheral · Connectionist): AgentInterfaces (A2A Cards)
# =====================================================================
@o2c.agent_interface
class FinanceHuman(AgentInterface):
    """Internal human finance director approving credit exceptions via Feishu (organ)."""

    trust = "organ"
    protocol = "human/feishu"

    @skill(input_modes=("approval_card",), output_modes=("decision", "comment"))
    def approve_credit_exception(self) -> str:
        """Review credit exception approval card and decide approve or reject."""


@o2c.agent_interface
class SupplierCorp(AgentInterface):
    """Independent external supplier company (counterparty; zero-trust REA waist)."""

    trust = "counterparty"
    protocol = "open-ontology-rea-waist/v1"

    @skill(input_modes=("rea_offer",), output_modes=("rea_acceptance", "rea_rejection"))
    def negotiate_supply(self) -> str:
        """Receive a standard purchase proposal and independently accept, reject, or counter."""


# =====================================================================
# Global @invariant (never bypassable even when subclass overrides methods)
# =====================================================================
@o2c.invariant(code="ORDER_AMOUNT_NON_NEGATIVE")
def check_order_amount_non_negative(tx: TxContext) -> None:
    for order in tx.query(SalesOrder):
        if order.amount_total < 0:
            raise InvariantError(
                f"Order {order.order_id} has negative amount {order.amount_total}",
                code="ORDER_AMOUNT_NON_NEGATIVE",
            )
