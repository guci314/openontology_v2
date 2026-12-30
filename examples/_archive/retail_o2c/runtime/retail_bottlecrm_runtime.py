"""Retail O2C Runtime with a REAL BottleCRM SQLite body (zero-intrusion FDE integration).

This is the "真接老 CRM" upgrade of :mod:`examples._archive.retail_o2c.runtime.retail_runtime`: instead of the in-memory
``_LegacyCrmMirror`` stand-ins, the two legacy-CRM ServiceInterfaces are wired to Acme's real
BottleCRM SQLite database (Django schema; read-only for reads, single-write drivers for writes):

* ``LegacyCrmService``      -> ``BidirectionalSyncAdapter`` over the real ``accounts`` table
  (Crosswalk ``CUST-<id>`` / LastSyncedShadow echo suppression / CAS conflict detection / read-back)
* ``LegacyCrmOrderService`` -> ``ServiceAdapter`` over the real ``orders`` table
  (``push_order_status`` upsert by ``(org_id, order_number)`` + independent read-back verification)

Everything else (4 Roles / LawRagService / Feishu organ / counterparty / Clock) is assembled exactly
like :func:`examples._archive.retail_o2c.runtime.retail_runtime.build_runtime`, so the brain stays 100% pure PIM and untouched:

* zero source/schema change to the legacy CRM (Gate 2 / zero-intrusion "寄生" principle);
* ZERO in-transaction network IO: physical CRM writes only happen Post-Commit from WorkItem pushes;
* ZERO polling: Post-Commit WorkItem auto-push + first-class ``Clock`` only;
* reads use a ``mode=ro`` SQLite URI, so a read can never accidentally mutate BottleCRM.

Factory contract (used by the AI-FDE MCP verification loop):
* ``build_runtime(db_path=None)`` — production assembly; connects the REAL BottleCRM DB
  (``$BOTTLECRM_DB`` wins, default = the vendored real DB) and fails loudly if it is missing.
* ``build_sandbox_runtime()``   — copies the real DB into a throw-away temp dir and assembles the
  Runtime against that copy. **All AI-FDE MCP verification / tests must use this factory**, so the
  real enterprise DB is never written (its sha256 is asserted stable by the test-suite).

Production deployment note: the hard-coded ``DEFAULT_BOTTLECRM_DB`` above is only a convenience for
this repository's vendored sample DB. A real deployment MUST point at its own database via
``export BOTTLECRM_DB=/path/to/bottlecrm.sqlite3`` (preferred) or an explicit ``build_runtime(db_path=...)``
argument — never rely on the macOS demo path shipped with this example.
"""

from __future__ import annotations

import atexit
import json
import os
import shutil
import sqlite3
import tempfile
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from examples._archive.o2c.domain.o2c_domain import (
    FinanceHuman,
    LawRagService,
    LegacyCrmService,
    SupplierCorp,
)
from examples._archive.retail_o2c.runtime.feishu_organ import build_deterministic_feishu_adapter, build_feishu_adapter
from examples._archive.retail_o2c.domain.retail_o2c_domain import (
    FeishuApprovalBot,
    LegacyCrmInvoiceService,
    LegacyCrmOrderService,
    retail,
)
from examples._archive.retail_o2c.runtime.retail_runtime import (
    CLOCK_SCAN_ACTION,
    _DeterministicRoleLLM,
)
from openontology import Actor
from openontology.errors import GovernanceViolationError, SettlementError
from openontology.runtime import (
    BidirectionalSyncAdapter,
    CounterpartyAdapter,
    CounterpartyResponse,
    OntologyRuntime,
    OrganAdapter,
    SQLiteAdapterStateStore,
    ServiceAdapter,
)

# ---------------------------------------------------------------------------
# Real legacy system location (verified facts; never modified by this module)
# ---------------------------------------------------------------------------
DEFAULT_BOTTLECRM_DB = "/Users/guci/work/open-ontology/vendor_crm/bottlecrm.sqlite3"
BOTTLECRM_DB_ENV = "BOTTLECRM_DB"

_ORG = "HQ"  # single-tenant demo mapping; multi-tenant extension point = map row["org_id"] -> org tag
_CUSTOMER_ID_PREFIX = "CUST-"
# Django (SQLite backend) stores datetimes as naive UTC "YYYY-MM-DD HH:MM:SS.ffffff" strings.
_DJANGO_DT_FMT = "%Y-%m-%d %H:%M:%S.%f"
_ACCOUNT_SHARED_FIELDS = ("name", "phone")  # ONLY the shared customer master may cross the boundary
_ORDER_STATUS_MAP: dict[str, str] = {
    "draft": "DRAFT",
    "confirmed": "ACTIVATED",
    "delivered": "COMPLETED",
    "overdue": "ACTIVATED",
    "cancelled": "CANCELLED",
}
# Brain payment channel -> BottleCRM ``payment.payment_method`` enum.
_PAYMENT_METHOD_MAP: dict[str, str] = {
    "BANK": "BANK_TRANSFER",
    "CASH": "CASH",
    "CREDIT_CARD": "CREDIT_CARD",
}
_DEFAULT_PAYMENT_METHOD = "OTHER"
_REQUIRED_TABLES = ("accounts", "orders")


def _django_now() -> str:
    return datetime.now(timezone.utc).strftime(_DJANGO_DT_FMT)


def _today() -> str:
    return date.today().isoformat()


def resolve_bottlecrm_db(db_path: str | Path | None = None) -> Path:
    """Resolve the real BottleCRM SQLite file: explicit path > ``$BOTTLECRM_DB`` > vendored default."""
    raw = db_path or os.environ.get(BOTTLECRM_DB_ENV) or DEFAULT_BOTTLECRM_DB
    path = Path(raw).expanduser()
    if not path.is_file():
        raise FileNotFoundError(
            f"BottleCRM SQLite database not found: {path}. "
            f"Set ${BOTTLECRM_DB_ENV} or pass db_path=... explicitly."
        )
    resolved = path.resolve()
    # Fail loudly on a wrong file early (clear operational error instead of a cryptic SQL one).
    try:
        with sqlite3.connect(f"{resolved.as_uri()}?mode=ro", uri=True) as con:
            names = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    except sqlite3.DatabaseError as exc:  # garbage / encrypted / truncated file
        raise ValueError(f"{resolved} is not a readable BottleCRM SQLite database: {exc}") from exc
    missing = [table for table in _REQUIRED_TABLES if table not in names]
    if missing:
        raise ValueError(f"{resolved} is not a BottleCRM database: missing tables {missing}")
    return resolved


# ---------------------------------------------------------------------------
# Zero-intrusion SQLite drivers (read-only reads + single writes + read-back)
# ---------------------------------------------------------------------------
class BottleCrmDriver:
    """Real BottleCRM access layer owned by the peripheral adapters (never by the brain).

    * every read opens a ``mode=ro`` URI connection — a read can never mutate the legacy CRM;
    * every write is a single short ``UPDATE``/``INSERT`` executed *after* the local DB COMMIT
      (Post-Commit WorkItem push), followed by an independent read-back verification;
    * nothing about the old system's source code or schema is touched.
    """

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path).resolve()
        self._read_uri = f"{self.db_path.as_uri()}?mode=ro"

    # -- read-only primitives ------------------------------------------------
    def _read_rows(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        con = sqlite3.connect(self._read_uri, uri=True)
        con.row_factory = sqlite3.Row
        try:
            return [dict(row) for row in con.execute(sql, tuple(params))]
        finally:
            con.close()

    def _write(self, apply: Callable[[sqlite3.Connection], None]) -> None:
        con = sqlite3.connect(str(self.db_path))
        try:
            with con:  # single short transaction, committed immediately
                apply(con)
        finally:
            con.close()

    # -- accounts (customer master) -----------------------------------------
    def list_accounts(self, *, limit: int | None = None) -> list[dict[str, Any]]:
        rows = self._read_rows(
            "SELECT id, name, phone, org_id, industry, annual_revenue, email, updated_at "
            "FROM accounts WHERE is_active = 1 ORDER BY id"
        )
        return rows[:limit] if limit is not None else rows

    def read_account(self, account_id: str) -> dict[str, Any] | None:
        rows = self._read_rows(
            "SELECT id, name, phone, org_id, industry, annual_revenue, email, updated_at "
            "FROM accounts WHERE id = ?",
            (str(account_id),),
        )
        return rows[0] if rows else None

    def write_account(self, account_id: str, patch: Mapping[str, Any]) -> None:
        """Single UPDATE on ``accounts`` restricted to the shared master fields + ``updated_at``."""
        update = {key: patch[key] for key in _ACCOUNT_SHARED_FIELDS if key in patch}
        if not update:
            return  # nothing shared to write: never leak brain-owned fields (level/credit_limit) out
        if "name" in update and not str(update["name"]).strip():
            raise SettlementError("accounts.name must not be blank", code="ACCOUNT_NAME_REQUIRED")

        assignments = ", ".join(f"{column} = ?" for column in update)
        params: list[Any] = [*update.values(), _django_now(), str(account_id)]

        def _apply(con: sqlite3.Connection) -> None:
            cursor = con.execute(f"UPDATE accounts SET {assignments}, updated_at = ? WHERE id = ?", params)
            if cursor.rowcount == 0:
                raise SettlementError(
                    f"BottleCRM account {account_id!r} disappeared before write", code="ACCOUNT_NOT_FOUND"
                )

        self._write(_apply)

        observed = self.read_account(account_id)
        if observed is None:
            raise SettlementError(f"read-back missing account {account_id!r}", code="READBACK_MISSING")
        for column, expected in update.items():
            if (observed.get(column) or "") != (expected or ""):
                raise SettlementError(
                    f"read-back mismatch on accounts.{column} ({account_id}): "
                    f"expected={expected!r}, observed={observed.get(column)!r}",
                    code="READBACK_MISMATCH",
                )

    # -- orders (order-status write-back mirror) ----------------------------
    def read_order(self, *, org_id: str, order_number: str) -> dict[str, Any] | None:
        rows = self._read_rows(
            "SELECT id, order_number, status, currency, subtotal, total_amount, account_id, org_id, "
            "order_date, activated_date, shipped_date, description, updated_at "
            "FROM orders WHERE org_id = ? AND order_number = ? LIMIT 1",
            (str(org_id), str(order_number)),
        )
        return rows[0] if rows else None

    def upsert_order(
        self,
        *,
        order_id: str,
        status: str,
        changes: Mapping[str, Any],
        customer_id: str = "",
        amount_total: float = 0.0,
    ) -> dict[str, Any]:
        """Post-Commit upsert of a brain order status onto the real BottleCRM ``orders`` table.

        ``order_number`` is the brain ``order_id``; the row is upserted by ``(org_id, order_number)``.
        The legacy ``account_id`` is resolved from the brain customer id (``CUST-<account id>``).
        """
        crm_status = _ORDER_STATUS_MAP.get(str(status))
        if crm_status is None:
            raise SettlementError(f"unknown brain order status {status!r}", code="UNKNOWN_ORDER_STATUS")

        account_id = str(customer_id)
        if account_id.startswith(_CUSTOMER_ID_PREFIX):
            account_id = account_id[len(_CUSTOMER_ID_PREFIX):]
        if not account_id:
            raise SettlementError(
                f"push_order_status for order {order_id!r} needs customer_id to resolve the CRM account",
                code="ORDER_ACCOUNT_MISSING",
            )
        account = self.read_account(account_id)
        if account is None:
            raise SettlementError(
                f"BottleCRM account {account_id!r} not found for order {order_id!r}",
                code="ACCOUNT_NOT_FOUND_IN_CRM",
            )

        org_id = str(account["org_id"])
        amount = float(amount_total or 0.0)
        now = _django_now()
        description = json.dumps(dict(changes), ensure_ascii=False, sort_keys=True)
        activated_date = _today() if crm_status in ("ACTIVATED", "COMPLETED") else None
        shipped_date = _today() if crm_status == "COMPLETED" else None
        existing = self.read_order(org_id=org_id, order_number=str(order_id))

        if existing is not None:
            def _apply_update(con: sqlite3.Connection) -> None:
                con.execute(
                    "UPDATE orders SET status = ?, currency = ?, subtotal = ?, discount_amount = 0, "
                    "tax_amount = 0, total_amount = ?, description = ?, updated_at = ?, "
                    "activated_date = COALESCE(activated_date, ?), "
                    "shipped_date = COALESCE(shipped_date, ?) WHERE id = ?",
                    (
                        crm_status,
                        "CNY",
                        amount,
                        amount,
                        description,
                        now,
                        activated_date,
                        shipped_date,
                        existing["id"],
                    ),
                )

            self._write(_apply_update)
        else:
            def _apply_insert(con: sqlite3.Connection) -> None:
                con.execute(
                    "INSERT INTO orders ("
                    "id, name, order_number, status, currency, subtotal, discount_amount, tax_amount, "
                    "total_amount, order_date, activated_date, shipped_date, "
                    "billing_address_line, billing_city, billing_state, billing_postcode, billing_country, "
                    "shipping_address_line, shipping_city, shipping_state, shipping_postcode, "
                    "shipping_country, description, account_id, org_id, created_at, updated_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        uuid.uuid4().hex,
                        f"Retail O2C {order_id}",
                        str(order_id),
                        crm_status,
                        "CNY",
                        amount,
                        0,
                        0,
                        amount,
                        _today(),
                        activated_date,
                        shipped_date,
                        "", "", "", "", "",
                        "", "", "", "", "",
                        description,
                        account_id,
                        org_id,
                        now,
                        now,
                    ),
                )

            self._write(_apply_insert)

        # Independent read-back verification (homomorphic settlement: never trust our own write).
        observed = self.read_order(org_id=org_id, order_number=str(order_id))
        if observed is None:
            raise SettlementError(f"read-back missing order {order_id!r}", code="READBACK_MISSING")
        for column, expected in (
            ("status", crm_status),
            ("account_id", account_id),
            ("currency", "CNY"),
        ):
            if observed.get(column) != expected:
                raise SettlementError(
                    f"read-back mismatch on orders.{column} ({order_id}): "
                    f"expected={expected!r}, observed={observed.get(column)!r}",
                    code="READBACK_MISMATCH",
                )
        if abs(float(observed.get("total_amount") or 0.0) - amount) > 1e-6:
            raise SettlementError(
                f"read-back mismatch on orders.total_amount ({order_id}): "
                f"expected={amount!r}, observed={observed.get('total_amount')!r}",
                code="READBACK_MISMATCH",
            )
        return observed

    # -- invoices / payments (receivables write-back mirror) ----------------
    @staticmethod
    def _account_id_from_customer(customer_id: str) -> str:
        account_id = str(customer_id or "")
        if account_id.startswith(_CUSTOMER_ID_PREFIX):
            account_id = account_id[len(_CUSTOMER_ID_PREFIX):]
        return account_id

    @staticmethod
    def _invoice_status(total: float, paid: float) -> str:
        """BottleCRM invoice status mapping: paid<=0 -> Sent, paid>=total -> Paid, else Partially_Paid."""
        if paid <= 0:
            return "Sent"
        if paid + 1e-6 >= total:
            return "Paid"
        return "Partially_Paid"

    def read_invoice(self, *, org_id: str, invoice_number: str) -> dict[str, Any] | None:
        rows = self._read_rows(
            "SELECT id, invoice_number, total_amount, amount_paid, amount_due, status, currency, "
            "due_date, paid_at, account_id, org_id, updated_at "
            "FROM invoice WHERE org_id = ? AND invoice_number = ? LIMIT 1",
            (str(org_id), str(invoice_number)),
        )
        return rows[0] if rows else None

    def read_payment(self, *, invoice_id: str, reference_number: str) -> dict[str, Any] | None:
        rows = self._read_rows(
            "SELECT id, invoice_id, amount, payment_date, payment_method, reference_number, org_id, updated_at "
            "FROM payment WHERE invoice_id = ? AND reference_number = ? LIMIT 1",
            (str(invoice_id), str(reference_number)),
        )
        return rows[0] if rows else None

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
        """Upsert a brain invoice onto the real BottleCRM ``invoice`` table (idempotent by number)."""
        account_id = self._account_id_from_customer(customer_id)
        if not account_id:
            raise SettlementError(
                f"push_invoice for invoice {invoice_id!r} needs customer_id to resolve the CRM account",
                code="ORDER_ACCOUNT_MISSING",
            )
        account = self.read_account(account_id)
        if account is None:
            raise SettlementError(
                f"BottleCRM account {account_id!r} not found for invoice {invoice_id!r}",
                code="ACCOUNT_NOT_FOUND_IN_CRM",
            )
        org_id = str(account["org_id"])
        total = float(amount or 0.0)
        paid = float(paid_amount or 0.0)
        crm_status = self._invoice_status(total, paid)
        now = _django_now()
        values: dict[str, Any] = {
            "invoice_title": f"Retail O2C {invoice_id}",
            "invoice_number": str(invoice_id),
            "total_amount": total,
            "currency": str(currency or "CNY"),
            "amount_due": round(total - paid, 2),
            "amount_paid": round(paid, 2),
            "is_email_sent": 0,
            "status": crm_status,
            "details": "",
            "due_date": due_date or None,
            "org_id": org_id,
            "account_id": account_id,
            "billing_address_line": "",
            "billing_city": "",
            "billing_country": "",
            "billing_postcode": "",
            "billing_state": "",
            "client_address_line": "",
            "client_city": "",
            "client_country": "",
            "client_email": str(account.get("email") or ""),
            "client_name": str(account.get("name") or ""),
            "client_phone": str(account.get("phone") or ""),
            "client_postcode": "",
            "client_state": "",
            "discount_amount": 0,
            "discount_type": "FIXED",
            "discount_value": 0,
            "notes": "",
            "payment_terms": "DUE_ON_RECEIPT",
            "public_link_enabled": 0,
            "public_token": uuid.uuid4().hex,
            "reminder_count": 0,
            "reminder_days_after": 0,
            "reminder_days_before": 0,
            "reminder_enabled": 0,
            "reminder_frequency": "DAILY",
            "shipping_amount": 0,
            "subtotal": total,
            "tax_amount": 0,
            "tax_rate": 0,
            "terms": "",
            "custom_fields": "{}",
            "issue_date": _today(),
            "paid_at": now if crm_status == "Paid" else None,
            "updated_at": now,
        }
        existing = self.read_invoice(org_id=org_id, invoice_number=str(invoice_id))

        def _apply(con: sqlite3.Connection) -> None:
            if existing is not None:
                assignments = ", ".join(f"{column} = ?" for column in values)
                con.execute(
                    f"UPDATE invoice SET {assignments} WHERE id = ?",
                    [*values.values(), existing["id"]],
                )
            else:
                insert_values = {**values, "id": uuid.uuid4().hex, "created_at": now}
                columns = ", ".join(insert_values)
                placeholders = ", ".join("?" for _ in insert_values)
                con.execute(
                    f"INSERT INTO invoice ({columns}) VALUES ({placeholders})",
                    list(insert_values.values()),
                )

        self._write(_apply)
        observed = self.read_invoice(org_id=org_id, invoice_number=str(invoice_id))
        if observed is None:
            raise SettlementError(f"read-back missing invoice {invoice_id!r}", code="READBACK_MISSING")
        expected_paid = round(paid, 2) if existing is None else round(
            float(observed["amount_paid"]), 2
        )
        if observed.get("status") != crm_status:
            raise SettlementError(
                f"read-back mismatch on invoice {invoice_id}.status: expected={crm_status!r}, "
                f"observed={observed.get('status')!r}",
                code="READBACK_MISMATCH",
            )
        if abs(float(observed.get("amount_paid") or 0.0) - expected_paid) > 1e-6:
            raise SettlementError(
                f"read-back mismatch on invoice {invoice_id}.amount_paid",
                code="READBACK_MISMATCH",
            )
        if abs(float(observed.get("amount_due") or 0.0) - round(total - float(observed["amount_paid"] or 0.0), 2)) > 1e-6:
            raise SettlementError(
                f"read-back mismatch on invoice {invoice_id}.amount_due", code="READBACK_MISMATCH"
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
        account_id = self._account_id_from_customer(customer_id)
        account = self.read_account(account_id) if account_id else None
        if account is None:
            raise SettlementError(
                f"BottleCRM account {account_id!r} not found for payment {payment_id!r}",
                code="ACCOUNT_NOT_FOUND_IN_CRM",
            )
        org_id = str(account["org_id"])
        invoice = self.read_invoice(org_id=org_id, invoice_number=str(invoice_id))
        if invoice is None:
            raise SettlementError(
                f"BottleCRM invoice {invoice_id!r} not found for payment {payment_id!r}",
                code="INVOICE_NOT_FOUND_IN_CRM",
            )
        crm_invoice_id = str(invoice["id"])
        reference = f"{payment_id}:{allocation_id}"
        payment_amount = float(amount or 0.0)
        payment_method = _PAYMENT_METHOD_MAP.get(str(channel).upper(), _DEFAULT_PAYMENT_METHOD)
        now = _django_now()
        existing_payment = self.read_payment(invoice_id=crm_invoice_id, reference_number=reference)

        if existing_payment is None:
            def _insert_payment(con: sqlite3.Connection) -> None:
                con.execute(
                    "INSERT INTO payment (id, amount, payment_date, payment_method, reference_number, notes, "
                    "invoice_id, org_id, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        uuid.uuid4().hex,
                        payment_amount,
                        payment_date or _today(),
                        payment_method,
                        reference,
                        f"synced allocation {allocation_id}",
                        crm_invoice_id,
                        org_id,
                        now,
                        now,
                    ),
                )

            self._write(_insert_payment)

        # Recompute the CRM invoice from the payment rows (single source of truth) + read-back.
        rows = self._read_rows("SELECT amount FROM payment WHERE invoice_id = ?", (crm_invoice_id,))
        paid = round(sum(float(row["amount"] or 0.0) for row in rows), 2)
        total = float(invoice["total_amount"] or 0.0)
        crm_status = self._invoice_status(total, paid)
        paid_at = now if crm_status == "Paid" else None

        def _update_invoice(con: sqlite3.Connection) -> None:
            con.execute(
                "UPDATE invoice SET amount_paid = ?, amount_due = ?, status = ?, updated_at = ?, "
                "paid_at = COALESCE(paid_at, ?) WHERE id = ?",
                (paid, round(total - paid, 2), crm_status, now, paid_at, crm_invoice_id),
            )

        self._write(_update_invoice)

        observed_payment = self.read_payment(invoice_id=crm_invoice_id, reference_number=reference)
        observed_invoice = self.read_invoice(org_id=org_id, invoice_number=str(invoice_id))
        if observed_payment is None or observed_invoice is None:
            raise SettlementError(f"read-back missing payment/invoice for {reference}", code="READBACK_MISSING")
        for column, expected in (
            ("amount", payment_amount),
            ("reference_number", reference),
        ):
            if column == "amount":
                if abs(float(observed_payment.get("amount") or 0.0) - expected) > 1e-6:
                    raise SettlementError(
                        f"read-back mismatch on payment {reference}.amount", code="READBACK_MISMATCH"
                    )
            elif observed_payment.get(column) != expected:
                raise SettlementError(
                    f"read-back mismatch on payment {reference}.{column}", code="READBACK_MISMATCH"
                )
        if abs(float(observed_invoice.get("amount_paid") or 0.0) - paid) > 1e-6:
            raise SettlementError(
                f"read-back mismatch on invoice {invoice_id}.amount_paid", code="READBACK_MISMATCH"
            )
        if abs(float(observed_invoice.get("amount_due") or 0.0) - round(total - paid, 2)) > 1e-6:
            raise SettlementError(
                f"read-back mismatch on invoice {invoice_id}.amount_due", code="READBACK_MISMATCH"
            )
        if observed_invoice.get("status") != crm_status:
            raise SettlementError(
                f"read-back mismatch on invoice {invoice_id}.status", code="READBACK_MISMATCH"
            )
        return {"payment": observed_payment, "invoice": observed_invoice}


# ---------------------------------------------------------------------------
# Heterogeneous field codecs: legacy ``accounts`` <-> brain ``CustomerProfile``
# ---------------------------------------------------------------------------
def _account_ext_to_onto(row: Mapping[str, Any]) -> dict[str, Any]:
    """External account row -> brain customer fields (brain-owned fields never sourced from CRM)."""
    # Single-tenant demo: the org tag is pinned to "HQ". Multi-tenant extension point: map
    # ``row["org_id"]`` through a tenant table instead of the constant below.
    return {
        "name": row["name"],
        "phone": str(row.get("phone") or ""),
        "org": _ORG,
    }


def _account_onto_to_ext(changes: Mapping[str, Any]) -> dict[str, Any]:
    """Brain field changes -> legacy CRM ``accounts`` patch (shared master fields only!)."""
    out: dict[str, Any] = {}
    if "name" in changes:
        out["name"] = changes["name"]
    if "phone" in changes:
        out["phone"] = changes["phone"]
    return out


# ---------------------------------------------------------------------------
# Runtime assembly
# ---------------------------------------------------------------------------
def _bind_common_body(runtime: OntologyRuntime, *, feishu_adapter: OrganAdapter) -> None:
    """Bind every NON-CRM target exactly like examples._archive.retail_o2c.runtime.retail_runtime (4 roles / RAG / agents / Clock)."""
    for role_name in ("SalesRep", "SalesManager", "ArAccountant", "RetailStoreManager"):
        runtime.bind_role(retail.roles[role_name].cls, _DeterministicRoleLLM(role_name), rls_tags={"org": _ORG})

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

    # One adapter INSTANCE per organ (binding attaches the compiled AgentInterfaceSpec in place).
    # FeishuApprovalBot gets the real Open Platform organ when credentials exist (see factory below);
    # sandbox/e2e verification always injects the deterministic organ (zero real network).
    runtime.bind(FinanceHuman, OrganAdapter(executor=None, channel="feishu"))
    runtime.bind(FeishuApprovalBot, feishu_adapter)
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

    scan_spec = retail.actions.get(CLOCK_SCAN_ACTION)
    if scan_spec is None or "ClockDaemon" not in tuple(getattr(scan_spec, "roles", ()) or ()):
        raise GovernanceViolationError(
            f"Pure PIM domain must expose ClockDaemon-invocable action {CLOCK_SCAN_ACTION!r}",
            code="CLOCK_SCAN_ACTION_MISSING",
        )
    runtime.clock.schedule_every(
        timedelta(days=1),
        actor=Actor(actor_id="system:clock", role="ClockDaemon", rls_tags={"org": _ORG}),
        action=CLOCK_SCAN_ACTION,
    )


def assemble_runtime(
    driver: BottleCrmDriver,
    *,
    feishu_adapter: OrganAdapter | None = None,
    db_url: str | None = None,
    adapter_state_dir: str | Path | None = None,
) -> OntologyRuntime:
    """Assemble the retail Runtime against an explicit BottleCRM driver.

    ``feishu_adapter`` is resolved from the environment only when not injected: real Feishu Open
    Platform organ when ``$FEISHU_APP_ID`` / ``$FEISHU_APP_SECRET`` are set, otherwise the
    deterministic organ. ``build_sandbox_runtime()`` always injects the deterministic one so that
    FDE verification never performs a real network request.
    """
    runtime = OntologyRuntime(retail, db_url=db_url or "sqlite:///:memory:")
    sync_store = (
        SQLiteAdapterStateStore(Path(adapter_state_dir) / "adapters.sqlite3")
        if adapter_state_dir is not None
        else None
    )

    # 1) Real legacy CRM customer master <-> brain (zero overlay, Crosswalk + shadow + CAS).
    runtime.bind(
        LegacyCrmService,
        BidirectionalSyncAdapter(
            service_name="LegacyCrmService",
            id_prefix=_CUSTOMER_ID_PREFIX,
            ext_to_onto_transform=_account_ext_to_onto,
            onto_to_ext_transform=_account_onto_to_ext,
            read_external=driver.read_account,
            write_external=driver.write_account,
            uplink_action="sync_customer_from_crm",
            pk_param_name="customer_id",
            actor=Actor(actor_id="adapter:bottlecrm", role="CrmSyncBot", rls_tags={"org": _ORG}, unmasked=True),
            state_store=sync_store,
        ),
    )

    # 3) Real legacy CRM orders write-back (Post-Commit WorkItem only; single write + read-back).
    #    NOTE (kernel semantics): actor_role MUST equal the WorkItem ``to_target`` because the
    #    M2 target guard checks actor.role ∈ {to_target, from_role} ("admin" bypasses).
    runtime.bind(
        LegacyCrmOrderService,
        ServiceAdapter({"push_order_status": driver.upsert_order}, actor_role="LegacyCrmOrderService"),
    )

    # 4) Real legacy CRM invoice/payment write-back (same governed WorkItem contract).
    runtime.bind(
        LegacyCrmInvoiceService,
        ServiceAdapter(
            {"push_invoice": driver.push_invoice, "push_payment": driver.push_payment},
            actor_role="LegacyCrmInvoiceService",
        ),
    )

    # 5) Roles / RAG / Feishu organ / counterparty / Clock — identical to the in-memory assembly.
    resolved_feishu = feishu_adapter if feishu_adapter is not None else build_feishu_adapter()
    _bind_common_body(runtime, feishu_adapter=resolved_feishu)
    return runtime


def build_runtime(
    db_path: str | Path | None = None,
    *,
    db_url: str | None = None,
    adapter_state_dir: str | Path | None = None,
) -> OntologyRuntime:
    """Production factory: assemble the Runtime against the REAL BottleCRM SQLite database.

    ``$BOTTLECRM_DB`` takes precedence over the vendored default path; a missing/invalid DB raises
    ``FileNotFoundError`` / ``ValueError`` with an actionable message (never a silent fallback).
    """
    driver = BottleCrmDriver(resolve_bottlecrm_db(db_path))
    runtime = assemble_runtime(driver, db_url=db_url, adapter_state_dir=adapter_state_dir)
    runtime.bottlecrm_db_path = str(driver.db_path)  # operational introspection only
    return runtime


def _copy_db_for_sandbox(source: Path) -> tuple[Path, Path]:
    """Copy the real BottleCRM SQLite file (and any sidecars) into a throw-away temp directory."""
    tmpdir = Path(tempfile.mkdtemp(prefix="bottlecrm_sandbox_"))
    destination = tmpdir / source.name
    shutil.copyfile(source, destination)
    for suffix in ("-wal", "-shm"):
        sidecar = source.with_name(source.name + suffix)
        if sidecar.exists():
            shutil.copyfile(sidecar, destination.with_name(destination.name + suffix))
    return tmpdir, destination


def build_sandbox_runtime(
    *,
    db_url: str | None = None,
    adapter_state_dir: str | Path | None = None,
) -> OntologyRuntime:
    """AI-FDE verification factory: assemble against a throw-away COPY of the real BottleCRM DB.

    The real enterprise DB is only ever read (to make the copy); every physical write performed by
    MCP verification / tests lands in the temp copy, never in BottleCRM itself.
    """
    source = resolve_bottlecrm_db()
    tmpdir, destination = _copy_db_for_sandbox(source)
    atexit.register(shutil.rmtree, str(tmpdir), ignore_errors=True)
    runtime = assemble_runtime(
        BottleCrmDriver(destination),
        feishu_adapter=build_deterministic_feishu_adapter(),
        db_url=db_url,
        adapter_state_dir=adapter_state_dir,
    )
    runtime.bottlecrm_db_path = str(destination)
    runtime.bottlecrm_sandbox_db_path = str(destination)  # evidence/introspection only
    return runtime


def read_real_accounts(db_path: str | Path | None = None, *, limit: int | None = None) -> list[dict[str, Any]]:
    """Read-only helper returning real ``accounts`` rows (for FDE sample_rows & deterministic tests)."""
    return BottleCrmDriver(resolve_bottlecrm_db(db_path)).list_accounts(limit=limit)
