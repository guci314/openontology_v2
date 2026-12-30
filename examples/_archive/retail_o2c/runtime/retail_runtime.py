"""Retail O2C Runtime assembly (PSM body for the pure-PIM ``examples._archive.retail_o2c.domain.retail_o2c_domain`` brain).

This module is the AI-FDE deliverable: it provides ``build_runtime() -> OntologyRuntime`` and
wires the pure M1 domain ontology to Acme's concrete enterprise body, WITHOUT touching a single
byte of the brain (``examples/_archive/retail_o2c/domain/retail_o2c_domain.py`` / ``examples/_archive/o2c/domain/o2c_domain.py`` are read-only).
It inherits the whole ``std_o2c`` matrix through ``Ontology(extends=(o2c,))`` and adds only the
peripheral body layer:

* Internal CNS Roles          -> ``RoleRunner`` (SalesRep / SalesManager / ArAccountant / RetailStoreManager)
* LegacyCrmService           -> ``BidirectionalSyncAdapter`` (Crosswalk + LastSyncedShadow + CAS)
* LegacyCrmOrderService      -> ``ServiceAdapter`` (_LegacyCrmOrderMirror: single write + read-back)
* LawRagService              -> ``ServiceAdapter`` (pure ``@readonly`` RAG query, zero WorkItem)
* FinanceHuman (organ)       -> ``OrganAdapter(channel="feishu")``  (async human approval card)
* FeishuApprovalBot (organ)  -> ``FeishuOrganAdapter``              (human decision -> governed @action)
* SupplierCorp (counterparty)-> ``CounterpartyAdapter``             (zero-trust REA envelope)
* Clock                      -> recurring ``ClockDaemon`` AR-aging scan (``scan_overdue_invoices``)

Hard architectural red lines honoured here (see architecture.md §5):
* Gate 3 — ZERO network IO inside a DB transaction: every external write is triggered by a
  Post-Commit ``WorkItem`` push; this module only supplies adapters, never in-tx IO.
* ZERO polling: no loop, no timer thread — Post-Commit Inbox auto-push + ``runtime.clock`` only.
* ZERO overlay / heterogeneous ETL patching of the brain tables: the legacy-CRM sync state
  (crosswalk + last-synced shadow) lives exclusively inside the adapter.
* Gate 4 — strict trust boundary: ``organ`` AgentInterfaces only ever bind ``OrganAdapter``,
  ``counterparty`` only ever binds ``CounterpartyAdapter`` (the runtime enforces this twice).
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any, Mapping, Sequence

from examples._archive.o2c.domain.o2c_domain import (
    FinanceHuman,
    LawRagService,
    LegacyCrmService,
    SalesManager,
    SalesRep,
    SupplierCorp,
)
from examples._archive.retail_o2c.domain.retail_o2c_domain import (
    FeishuApprovalBot,
    LegacyCrmInvoiceService,
    LegacyCrmOrderService,
    retail,
)
from openontology import Actor
from openontology.errors import GovernanceViolationError, SettlementError
from openontology.runtime import (
    AdapterStateStore,
    BidirectionalSyncAdapter,
    CounterpartyAdapter,
    CounterpartyResponse,
    LLMResponse,
    OntologyRuntime,
    OrganAdapter,
    SQLiteAdapterStateStore,
    ServiceAdapter,
)

# ---------------------------------------------------------------------------
# Deterministic fake external systems (in-memory stand-ins for the deploy-time
# HTTP/DB drivers; all network drivers stay behind the exact same adapter seam).
# ---------------------------------------------------------------------------
LEGACY_CRM_SAMPLE_ROWS: list[dict[str, Any]] = [
    {
        "acct_id": 101,
        "company_name": "Acme Retail A",
        "phone_num": "138-1111-2222",
        "tier_code": 1,
        "initial_credit": 20000.0,
    },
    {
        "acct_id": 102,
        "company_name": "Acme Retail B",
        "phone_num": "139-3333-4444",
        "tier_code": 2,
    },
]

LEGACY_CRM_ORDER_SAMPLE_ROWS: list[dict[str, Any]] = [
    {"order_id": "SO-1", "status": "confirmed"},
]

# Legacy CRM heterogeneous codecs (field names + value domains are totally different!)
_TIER_TO_LEVEL: dict[int, str] = {1: "GOLD", 2: "SILVER", 3: "BRONZE"}
_LEVEL_TO_TIER: dict[str, int] = {v: k for k, v in _TIER_TO_LEVEL.items()}
_ORG = "HQ"

# The pure PIM ``ClockDaemon`` entry point (declared in examples/_archive/retail_o2c/domain/retail_o2c_domain.py).
CLOCK_SCAN_ACTION = "scan_overdue_invoices"


class _LegacyCrmMirror:
    """In-memory stand-in for the legacy CRM ``account`` table (adapter-private state)."""

    def __init__(self, rows: Sequence[Mapping[str, Any]] = ()) -> None:
        self.rows: dict[str, dict[str, Any]] = {str(row["acct_id"]): dict(row) for row in rows}

    def read(self, ext_id: str) -> dict[str, Any] | None:
        row = self.rows.get(str(ext_id))
        return dict(row) if row is not None else None

    def write(self, ext_id: str, patch: Mapping[str, Any]) -> None:
        self.rows.setdefault(str(ext_id), {"acct_id": ext_id}).update(dict(patch))


class _LegacyCrmOrderMirror:
    """In-memory stand-in for the legacy CRM ``order`` table owned by ``LegacyCrmOrderService``.

    The physical write is executed *after* the local DB COMMIT (Post-Commit WorkItem push) and is
    immediately verified by an independent read-back; any divergence is surfaced as a
    ``SettlementError`` so the dispatching ``WorkItem`` is REJECTED instead of silently lost.
    """

    def __init__(self, rows: Sequence[Mapping[str, Any]] = ()) -> None:
        self.rows: dict[str, dict[str, Any]] = {str(row["order_id"]): dict(row) for row in rows}

    def read(self, order_id: str) -> dict[str, Any] | None:
        row = self.rows.get(str(order_id))
        return dict(row) if row is not None else None

    def push_order_status(
        self,
        *,
        order_id: str,
        status: str,
        changes: Mapping[str, Any],
        customer_id: str = "",
        amount_total: float = 0.0,
    ) -> dict[str, Any]:
        """Single-write external driver + independent read-back verification (homomorphic).

        ``customer_id`` / ``amount_total`` are the PIM-side locator metadata that the real BottleCRM
        driver (:mod:`examples._archive.retail_o2c.runtime.retail_bottlecrm_runtime`) needs to resolve ``orders.account_id`` and
        ``orders.total_amount``. The in-memory mirror keeps the same signature (with the same
        defaults) because ``ServiceAdapter`` forwards every validated op input field, including the
        two defaulted ones; ignoring them here keeps the fake driver behaviour unchanged.
        """
        row = self.rows.setdefault(str(order_id), {"order_id": str(order_id)})
        row.update(dict(changes))
        row["status"] = status

        observed = self.read(str(order_id)) or {}
        for field_name, expected in {**dict(changes), "status": status}.items():
            if observed.get(field_name) != expected:
                raise SettlementError(
                    f"read-back mismatch on legacy CRM order {order_id}.{field_name}: "
                    f"expected={expected!r}, observed={observed.get(field_name)!r}",
                    code="READBACK_MISMATCH",
                )
        return observed


class _LegacyCrmInvoiceMirror:
    """In-memory stand-in for the legacy CRM ``invoice`` / ``payment`` tables (offline runtime).

    Mirrors the real BottleCRM driver semantics exactly so the same ServiceInterface contract can be
    verified offline: idempotent invoice upsert by ``invoice_number``; idempotent payment insert by
    ``reference_number = f"{payment_id}:{allocation_id}"``; invoice ``amount_paid`` / ``amount_due`` /
    ``status`` recomputed from the payment rows, followed by read-back verification.
    """

    def __init__(self) -> None:
        self.invoices: dict[str, dict[str, Any]] = {}
        self.payments: dict[str, dict[str, Any]] = {}

    @staticmethod
    def _status(total: float, paid: float) -> str:
        if paid <= 0:
            return "Sent"
        if paid + 1e-6 >= total:
            return "Paid"
        return "Partially_Paid"

    def read_invoice(self, invoice_id: str) -> dict[str, Any] | None:
        row = self.invoices.get(str(invoice_id))
        return dict(row) if row is not None else None

    def _recompute(self, invoice_id: str) -> dict[str, Any]:
        invoice = self.invoices[str(invoice_id)]
        paid = sum(
            float(payment["amount"])
            for payment in self.payments.values()
            if payment["invoice_id"] == str(invoice_id)
        )
        total = float(invoice["amount"])
        invoice.update(
            amount_paid=round(paid, 2),
            amount_due=round(total - paid, 2),
            status=self._status(total, paid),
        )
        return dict(invoice)

    def push_invoice(
        self,
        *,
        invoice_id: str,
        order_id: str,
        customer_id: str,
        amount: float,
        paid_amount: float,
        status: str,
        due_date: str = "",
        currency: str = "CNY",
    ) -> dict[str, Any]:
        """Upsert the legacy CRM invoice row and verify the amounts read back consistently."""
        invoice = self.invoices.setdefault(str(invoice_id), {"invoice_id": str(invoice_id)})
        invoice.update(
            order_id=str(order_id),
            customer_id=str(customer_id),
            amount=float(amount),
            due_date=due_date,
            currency=currency,
            status=self._status(float(amount), float(paid_amount or 0.0)),
        )
        observed = self._recompute(str(invoice_id))
        if abs(float(observed["amount_paid"]) - float(paid_amount or 0.0)) > 1e-6:
            raise SettlementError(
                f"read-back mismatch on invoice {invoice_id}.amount_paid", code="READBACK_MISMATCH"
            )
        return observed

    def push_payment(
        self,
        *,
        payment_id: str,
        invoice_id: str,
        customer_id: str,
        amount: float,
        allocation_id: str = "",
        channel: str = "BANK",
        payment_date: str = "",
    ) -> dict[str, Any]:
        """Idempotent payment insert + invoice amount/status recomputation + read-back verification."""
        if str(invoice_id) not in self.invoices:
            raise SettlementError(
                f"legacy CRM invoice {invoice_id!r} not found for payment {payment_id!r}",
                code="INVOICE_NOT_FOUND_IN_CRM",
            )
        reference = f"{payment_id}:{allocation_id}"
        if reference not in self.payments:
            self.payments[reference] = {
                "payment_id": str(payment_id),
                "invoice_id": str(invoice_id),
                "amount": float(amount),
                "channel": channel,
                "payment_date": payment_date,
                "reference_number": reference,
            }
        observed_invoice = self._recompute(str(invoice_id))
        total = float(observed_invoice["amount"])
        paid = float(observed_invoice["amount_paid"])
        if observed_invoice["status"] != self._status(total, paid):
            raise SettlementError(
                f"read-back mismatch on invoice {invoice_id}.status", code="READBACK_MISMATCH"
            )
        payment = dict(self.payments[reference])
        if abs(float(payment["amount"]) - float(amount)) > 1e-6:
            raise SettlementError(
                f"read-back mismatch on payment {reference}.amount", code="READBACK_MISMATCH"
            )
        return {"payment": payment, "invoice": observed_invoice}


def _customer_ext_to_onto(row: Mapping[str, Any]) -> dict[str, Any]:
    """Legacy CRM row -> brain CustomerProfile fields (heterogeneous codec, brain fields excluded)."""
    mapped: dict[str, Any] = {
        "name": row["company_name"],
        "phone": str(row.get("phone_num", "")).replace("-", ""),
        "level": _TIER_TO_LEVEL.get(int(row.get("tier_code", 2)), "SILVER"),
        "org": _ORG,
    }
    if "initial_credit" in row:
        mapped["credit_limit"] = float(row["initial_credit"])
    return mapped


def _customer_onto_to_ext(changes: Mapping[str, Any]) -> dict[str, Any]:
    """Brain field changes -> legacy CRM column patch (only the shared customer master fields)."""
    out: dict[str, Any] = {}
    if "name" in changes:
        out["company_name"] = changes["name"]
    if "phone" in changes:
        out["phone_num"] = changes["phone"]
    if "level" in changes:
        out["tier_code"] = _LEVEL_TO_TIER.get(changes["level"], 2)
    return out


def _make_customer_sync_adapter(
    crm: _LegacyCrmMirror,
    *,
    state_store: AdapterStateStore | None = None,
) -> BidirectionalSyncAdapter:
    """Zero-overlay bidirectional sync for the legacy CRM customer master (customer_id contract)."""
    return BidirectionalSyncAdapter(
        service_name="LegacyCrmService",
        id_prefix="CUST-",  # Crosswalk: CRM acct_id "101" <-> brain CustomerProfile "CUST-101"
        ext_to_onto_transform=_customer_ext_to_onto,
        onto_to_ext_transform=_customer_onto_to_ext,
        read_external=crm.read,
        write_external=crm.write,
        # Uplink always goes through the governed @action (OSDK only, never raw entity writes).
        uplink_action="sync_customer_from_crm",
        pk_param_name="customer_id",
        actor=Actor(actor_id="adapter:retail_crm", role="CrmSyncBot", rls_tags={"org": _ORG}, unmasked=True),
        state_store=state_store,
    )


class FeishuOrganAdapter(OrganAdapter):
    """Controlled Feishu approval organ (``trust="organ"``) with a governed decision callback.

    Two working modes of :class:`OrganAdapter` are both supported:

    1. Async human card (this class, ``executor=None``): a Post-Commit ``WorkItem`` push lands in
       ``pending_commands`` and the card stays OPEN until a human clicks Approve/Reject in Feishu;
    2. Deterministic organ execution (``executor=...``, used by other organs): the callback returns
       an ``OrganArtifact`` and the WorkItem is closed immediately.

    ``submit_decision`` simulates the Feishu webhook fired by the human click. It NEVER mutates
    business objects directly: the conclusion is written back only through the governed
    ``RetailApprovalCard.apply_approval_decision`` @action via an Actor-scoped OSDK, so the M2 FSM
    gate, invariants and the immutable ledger all stay in force ("器官交产物经 OSDK 结单").
    """

    def __init__(self) -> None:
        super().__init__(executor=None, channel="feishu")

    def submit_decision(
        self,
        runtime: OntologyRuntime,
        *,
        card_id: str,
        decision: str,
        comment: str = "",
        responder_id: str = "feishu:approver",
    ) -> dict[str, Any]:
        """Feishu human click callback -> governed approval write-back (approved | rejected)."""
        sdk = runtime.osdk(
            Actor(
                actor_id=f"human:{responder_id}",
                role="FeishuApprovalBot",
                # Organ actor only sees its own tenant slice; the card's business refs carry org RLS.
                rls_tags={"org": _ORG},
            )
        )
        result = sdk.actions.invoke(
            "RetailApprovalCard.apply_approval_decision",
            item_id=card_id,
            decision=decision,
            comment=comment,
        )
        self.pending_commands = [cmd for cmd in self.pending_commands if cmd.command_id != card_id]
        return result.model_dump(mode="json")


class _DeterministicRoleLLM:
    """Deterministic ``LLMClient`` for ``RoleRunner`` (no tool calls, never raises).

    Role inboxes are woken up exclusively by the Post-Commit push bus; this stub keeps every
    push flow deterministic for verification. A production deployment replaces it with the real
    model-driven runner — the wiring contract stays identical.
    """

    def __init__(self, role_name: str) -> None:
        self.role_name = role_name

    def complete(
        self,
        *,
        system_prompt: str,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]],
    ) -> LLMResponse:
        return LLMResponse(text=f"[deterministic stub] {self.role_name}: inbox item reviewed, no tool call.")


def build_runtime(
    *,
    crm_mirror: _LegacyCrmMirror | None = None,
    order_mirror: _LegacyCrmOrderMirror | None = None,
    invoice_mirror: _LegacyCrmInvoiceMirror | None = None,
    db_url: str | None = None,
    adapter_state_dir: str | Path | None = None,
) -> OntologyRuntime:
    """Assemble the complete retail Runtime (zero-arg factory used by AI-FDE MCP verification).

    Optional keyword arguments support both deterministic test injection and persistent M0
    execution (``db_url="sqlite:///.../data/brain.sqlite3"`` + ``adapter_state_dir=...``).
    Calling ``build_runtime()`` with no arguments preserves the pure in-memory baseline.
    """
    runtime = OntologyRuntime(retail, db_url=db_url or "sqlite:///:memory:")
    crm = crm_mirror or _LegacyCrmMirror(LEGACY_CRM_SAMPLE_ROWS)
    orders = order_mirror or _LegacyCrmOrderMirror(LEGACY_CRM_ORDER_SAMPLE_ROWS)
    invoices = invoice_mirror or _LegacyCrmInvoiceMirror()
    sync_store = (
        SQLiteAdapterStateStore(Path(adapter_state_dir) / "adapters.sqlite3")
        if adapter_state_dir is not None
        else None
    )

    # 1) Internal CNS Roles -> RoleRunner: actor-scoped OSDK only, org RLS tags applied.
    for role_name in ("SalesRep", "SalesManager", "ArAccountant", "RetailStoreManager"):
        runtime.bind_role(retail.roles[role_name].cls, _DeterministicRoleLLM(role_name), rls_tags={"org": _ORG})

    # 2) Legacy CRM customer master <-> brain: zero overlay, crosswalk + echo suppression + CAS.
    runtime.bind(LegacyCrmService, _make_customer_sync_adapter(crm, state_store=sync_store))

    # 3) Legacy CRM order mirror: side-effect op only ever runs Post-Commit from a WorkItem.
    #    NOTE (kernel semantics, not a hack): the WorkItem Post-Commit bus and the M2 target guard
    #    require an adapter actor whose role equals the WorkItem ``to_target`` (or its from_role;
    #    "admin" bypasses). Hence actor_role MUST be the ServiceInterface name "LegacyCrmOrderService"
    #    — any other role would make WorkItem.start raise PERMISSION_DENIED inside the push.
    runtime.bind(
        LegacyCrmOrderService,
        ServiceAdapter(
            {"push_order_status": orders.push_order_status},
            actor_role="LegacyCrmOrderService",
        ),
    )

    # 3b) Legacy CRM invoice/payment mirror (same governed contract as the real BottleCRM driver).
    #     Same kernel semantics as above: actor_role == WorkItem to_target ("LegacyCrmInvoiceService").
    runtime.bind(
        LegacyCrmInvoiceService,
        ServiceAdapter(
            {"push_invoice": invoices.push_invoice, "push_payment": invoices.push_payment},
            actor_role="LegacyCrmInvoiceService",
        ),
    )

    # 4) Pure @readonly external service: direct zero-side-effect call via sdk.call_readonly_service.
    runtime.bind(
        LawRagService,
        ServiceAdapter(
            {
                "search_policy": lambda query: [
                    {"clause_id": "RET-POL-01", "excerpt": f"Retail O2C policy match: {query}"}
                ]
            }
        ),
    )

    # 5) Peripheral AgentInterfaces. One adapter INSTANCE per target: binding attaches the compiled
    #    AgentInterfaceSpec to the instance, so a shared instance would overwrite the organ identity
    #    (and make submit_async_result resolve the wrong organ). Trust boundary is enforced by bind().
    runtime.bind(FinanceHuman, OrganAdapter(executor=None, channel="feishu"))
    runtime.bind(FeishuApprovalBot, FeishuOrganAdapter())
    runtime.bind(
        SupplierCorp,
        CounterpartyAdapter(
            negotiator=lambda envelope: CounterpartyResponse(
                accepted=True,
                message=f"Supplier accepted zero-trust REA envelope {envelope.envelope_id}",
                counter_terms={},
            )
        ),
    )

    # 6) First-class Clock: statutory AR-aging scan, fully governed through OSDK (zero polling).
    scan_spec = retail.actions.get(CLOCK_SCAN_ACTION)
    if scan_spec is None or "ClockDaemon" not in tuple(getattr(scan_spec, "roles", ()) or ()):
        raise GovernanceViolationError(
            f"Pure PIM domain must expose ClockDaemon-invocable action {CLOCK_SCAN_ACTION!r} "
            "for the AR-aging Clock job",
            code="CLOCK_SCAN_ACTION_MISSING",
        )
    runtime.clock.schedule_every(
        timedelta(days=1),
        actor=Actor(actor_id="system:clock", role="ClockDaemon", rls_tags={"org": _ORG}),
        action=CLOCK_SCAN_ACTION,
    )

    return runtime
