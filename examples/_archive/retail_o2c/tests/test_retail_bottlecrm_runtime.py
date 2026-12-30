"""Deterministic tests for the REAL BottleCRM SQLite runtime integration (task-4).

Safety contract: this module only ever READS the real BottleCRM database
(``/Users/guci/work/open-ontology/vendor_crm/bottlecrm.sqlite3``, sha256 baseline
``4a6c51da…9ccc8130``). Every physical CRM write exercised below happens on a throw-away copy
(``tmp_path`` copy or the ``build_sandbox_runtime()`` temp copy), and the real DB sha256 is asserted
unchanged before/after.

Covered:
1. ``build_runtime(db_path=None)`` env/path resolution + loud failure on a missing/invalid DB.
2. ``build_sandbox_runtime()`` copies the real DB and never touches the real file.
3. Customer master: real ``accounts`` uplink -> brain; brain phone update -> real SQLite UPDATE on
   the copy (+ Django datetime ``updated_at``), echo suppression, CAS conflict protection.
4. Order status write-back: ``push_order_status`` upserts the real ``orders`` table on the copy
   (``(org_id, order_number)`` upsert, account/amount/status/date mapping) with read-back.
5. Full AI-FDE acceptance loop through the very same deterministic functions behind the 5 FDE MCP
   tools, using ``factory="build_sandbox_runtime"``.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

from examples._archive.o2c.domain.o2c_domain import CustomerProfile, SalesOrder
from examples._archive.retail_o2c.runtime.feishu_organ import FeishuOpenApiOrganAdapter
from examples._archive.retail_o2c.runtime.retail_bottlecrm_runtime import (
    BOTTLECRM_DB_ENV,
    DEFAULT_BOTTLECRM_DB,
    BottleCrmDriver,
    _account_ext_to_onto,
    _account_onto_to_ext,
    _copy_db_for_sandbox,
    build_runtime,
    build_sandbox_runtime,
    read_real_accounts,
    resolve_bottlecrm_db,
)
from examples._archive.retail_o2c.runtime.retail_runtime import FeishuOrganAdapter
from openontology import Actor
from openontology.mcp import fde_tools
from openontology.mcp.builder_tools import ScenarioStep

REAL_DB = Path(os.environ.get(BOTTLECRM_DB_ENV, DEFAULT_BOTTLECRM_DB))
REAL_DB_SHA256_BASELINE = "4a6c51da5e14079a598b3565b06eff886e8073d6ba9c545d867ee1619ccc8130"

pytestmark = pytest.mark.skipif(
    not REAL_DB.is_file(), reason=f"real BottleCRM SQLite DB not found at {REAL_DB}"
)

_ADMIN = Actor(actor_id="admin", role="admin", unmasked=True)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sdk(runtime: object, role: str) -> object:
    return runtime.osdk(Actor(actor_id=f"u:{role.lower()}", role=role, rls_tags={"org": "HQ"}))


def _adapter_sdk(runtime: object, role: str) -> object:
    return runtime.osdk(
        Actor(actor_id=f"adapter:{role}", role=role, rls_tags={"org": "HQ"}, unmasked=True)
    )


def _copy_real_db(target_dir: Path) -> Path:
    destination = target_dir / "bottlecrm.sqlite3"
    shutil.copyfile(REAL_DB, destination)
    return destination


def _sqlite_rows(path: Path, sql: str, params: tuple = ()) -> list[tuple]:
    con = sqlite3.connect(str(path))
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def _sqlite_execute(path: Path, sql: str, params: tuple = ()) -> None:
    con = sqlite3.connect(str(path))
    try:
        with con:
            con.execute(sql, params)
    finally:
        con.close()


def _legacy_order_op_spec():  # noqa: ANN202 - helper for capability probe
    from examples._archive.retail_o2c.domain.retail_o2c_domain import retail

    return retail.service_interfaces["LegacyCrmOrderService"].operations["push_order_status"]


# ---------------------------------------------------------------------------
# 1. Factory resolution & loud failures
# ---------------------------------------------------------------------------
def test_build_runtime_resolves_real_db_and_fails_loudly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert resolve_bottlecrm_db() == REAL_DB.resolve()

    missing = tmp_path / "nope.sqlite3"
    with pytest.raises(FileNotFoundError, match=BOTTLECRM_DB_ENV):
        build_runtime(db_path=missing)

    garbage = tmp_path / "garbage.sqlite3"
    garbage.write_bytes(b"this is not a sqlite database")
    with pytest.raises(ValueError):
        resolve_bottlecrm_db(garbage)

    # $BOTTLECRM_DB override must win, including for the zero-arg factory.
    copy = _copy_real_db(tmp_path)
    monkeypatch.setenv(BOTTLECRM_DB_ENV, str(copy))
    assert resolve_bottlecrm_db() == copy.resolve()
    runtime = build_runtime()
    assert runtime.bottlecrm_db_path == str(copy.resolve())
    assert runtime.unbound_targets() == {"roles": [], "service_interfaces": [], "agent_interfaces": []}


def test_sandbox_factory_copies_db_and_leaves_real_untouched() -> None:
    before = _sha256(REAL_DB)
    runtime = build_sandbox_runtime()
    sandbox = Path(runtime.bottlecrm_sandbox_db_path)

    assert sandbox.is_file()
    assert sandbox != REAL_DB
    assert sandbox.stat().st_size == REAL_DB.stat().st_size
    assert _sha256(REAL_DB) == before

    # A write through the sandbox runtime must never reach the real DB.
    sandbox_driver = BottleCrmDriver(sandbox)
    account = sandbox_driver.list_accounts(limit=1)[0]
    sandbox_driver.write_account(account["id"], {"phone": "13800000000"})
    assert sandbox_driver.read_account(account["id"])["phone"] == "13800000000"
    assert _sha256(REAL_DB) == before


# ---------------------------------------------------------------------------
# 2. Customer master: real accounts uplink/downlink on a real-schema copy
# ---------------------------------------------------------------------------
def test_customer_master_uplink_downlink_echo_and_cas_on_sqlite_copy(tmp_path: Path) -> None:
    before_real = _sha256(REAL_DB)
    copy = _copy_real_db(tmp_path)
    runtime = build_runtime(db_path=copy)
    adapter = runtime.get_binding("LegacyCrmService")
    manager = _sdk(runtime, "SalesManager")

    real_rows = read_real_accounts()
    assert len(real_rows) == 3  # verified fact: 3 real accounts in BottleCRM
    for row in real_rows:
        assert row["phone"] in (None, "")

    # A. Uplink: real accounts -> brain CustomerProfile through the governed @action (read-only DB).
    report = adapter.sync_from_external(runtime, real_rows, external_id_field="id")
    assert report.pushed_to_brain == len(real_rows)
    first = real_rows[0]
    onto_id = f"CUST-{first['id']}"
    customer = manager.objects(CustomerProfile).get(onto_id)
    assert customer is not None
    assert customer.name == first["name"]
    assert customer.phone == ""  # real CRM phone is NULL -> empty string
    assert customer.org == "HQ"
    assert customer.credit_limit == 0.0  # brain-owned field never sourced from legacy CRM

    # B. Downlink: brain phone update -> REAL SQLite UPDATE on the copy (Post-Commit WorkItem).
    manager.objects(CustomerProfile).get(onto_id).update_phone(
        new_phone="13800001111", sync_work_item_id="WI-BC-PHONE-1"
    )
    phone, updated_at = _sqlite_rows(copy, "SELECT phone, updated_at FROM accounts WHERE id = ?", (first["id"],))[0]
    assert phone == "13800001111"
    datetime.strptime(updated_at, "%Y-%m-%d %H:%M:%S.%f")  # Django datetime format
    sync_wi = _adapter_sdk(runtime, "CrmSyncBot").work_items.get("WI-BC-PHONE-1")
    assert sync_wi is not None and sync_wi.status == "COMPLETED"

    # C. Echo suppression: re-reading the same real accounts (now carrying our own write) is skipped.
    echo_rows = read_real_accounts(db_path=copy)
    echo = adapter.sync_from_external(runtime, echo_rows, external_id_field="id")
    assert echo.pushed_to_brain == 0
    assert echo.skipped_echo_or_unchanged == len(echo_rows)

    # D. CAS: somebody edits BottleCRM behind the brain's back -> conflict, CRM value preserved.
    _sqlite_execute(copy, "UPDATE accounts SET phone = ? WHERE id = ?", ("13999998888", first["id"]))
    manager.objects(CustomerProfile).get(onto_id).update_phone(
        new_phone="13977776666", sync_work_item_id="WI-BC-CONFLICT"
    )
    conflict_wi = _adapter_sdk(runtime, "CrmSyncBot").work_items.get("WI-BC-CONFLICT")
    assert conflict_wi is not None
    assert conflict_wi.status == "REJECTED"
    assert conflict_wi.result_payload["error_code"] == "CAS_CONFLICT"
    assert _sqlite_rows(copy, "SELECT phone FROM accounts WHERE id = ?", (first["id"],))[0][0] == "13999998888"

    # E. Field boundary: brain-owned fields (level/credit_limit) never leave the brain.
    assert _account_onto_to_ext({"phone": "13800001111", "level": "GOLD", "credit_limit": 99999}) == {
        "phone": "13800001111"
    }
    assert set(_account_ext_to_onto(first)) == {"name", "phone", "org"}
    BottleCrmDriver(copy).write_account(first["id"], {"level": "GOLD"})  # no shared field -> no-op
    assert _sha256(REAL_DB) == before_real


# ---------------------------------------------------------------------------
# 3. Legacy order write-back: real `orders` upsert on a real-schema copy
# ---------------------------------------------------------------------------
def test_order_status_writeback_upserts_real_orders_table(tmp_path: Path) -> None:
    params = _legacy_order_op_spec().input_model.model_fields
    assert "customer_id" in params and "amount_total" in params, "task-3 PIM params must be present"

    copy = _copy_real_db(tmp_path)
    runtime = build_runtime(db_path=copy)
    adapter = runtime.get_binding("LegacyCrmService")
    real_rows = read_real_accounts()
    adapter.sync_from_external(runtime, real_rows, external_id_field="id")
    account = real_rows[0]
    customer_id = f"CUST-{account['id']}"

    _ADMIN_SDK = runtime.osdk(_ADMIN)
    manager = _sdk(runtime, "RetailStoreManager")
    accountant = _sdk(runtime, "ArAccountant")
    _ADMIN_SDK.actions.invoke(
        "sync_customer_from_crm", customer_id=customer_id, name=account["name"], org="HQ", credit_limit=5000.0
    )
    manager.actions.invoke("create_order", order_id="SO-BC-1", customer_id=customer_id, amount_total=888.0)
    manager.actions.invoke("SalesOrder.confirm", order_id="SO-BC-1")
    accountant.actions.invoke("issue_invoice", invoice_id="INV-BC-1", order_id="SO-BC-1", sync_work_item_id="WI-BC-ORDER-1")

    order_row = _sqlite_rows(
        copy,
        "SELECT id, order_number, status, currency, total_amount, account_id, org_id, activated_date "
        "FROM orders WHERE order_number = ?",
        ("SO-BC-1",),
    )
    assert len(order_row) == 1
    row_id, order_number, status, currency, total_amount, account_id, org_id, activated_date = order_row[0]
    assert order_number == "SO-BC-1"
    assert status == "ACTIVATED"  # confirmed -> ACTIVATED
    assert currency == "CNY"
    assert float(total_amount) == 888.0
    assert account_id == account["id"]
    assert org_id == account["org_id"]
    assert activated_date == datetime.now().date().isoformat()
    assert len(row_id) == 32  # uuid4().hex

    sync_wi = _adapter_sdk(runtime, "LegacyCrmOrderService").work_items.get("WI-BC-ORDER-1")
    assert sync_wi is not None and sync_wi.status == "COMPLETED"

    # Idempotent upsert by (org_id, order_number): repeated pushes never duplicate rows.
    driver = BottleCrmDriver(copy)
    driver.upsert_order(order_id="SO-BC-1", status="confirmed", changes={"invoice_id": "INV-BC-1"},
                        customer_id=customer_id, amount_total=888.0)
    assert len(_sqlite_rows(copy, "SELECT id FROM orders WHERE order_number = ?", ("SO-BC-1",))) == 1

    # delivered -> COMPLETED + shipped_date
    delivered = driver.upsert_order(order_id="SO-BC-1", status="delivered", changes={"delivery_id": "DLV-BC-1"},
                                    customer_id=customer_id, amount_total=888.0)
    assert delivered["status"] == "COMPLETED"
    assert delivered["shipped_date"] is not None

    # cancelled -> CANCELLED
    cancelled = driver.upsert_order(order_id="SO-BC-1", status="cancelled", changes={},
                                    customer_id=customer_id, amount_total=888.0)
    assert cancelled["status"] == "CANCELLED"

    # Unknown account must be rejected loudly instead of writing a dangling order.
    from openontology.errors import SettlementError

    with pytest.raises(SettlementError) as exc_info:
        driver.upsert_order(order_id="SO-BC-404", status="confirmed", changes={},
                            customer_id="CUST-does-not-exist", amount_total=1.0)
    assert exc_info.value.code == "ACCOUNT_NOT_FOUND_IN_CRM"


# ---------------------------------------------------------------------------
# 4. Full AI-FDE acceptance loop through the deterministic FDE tool functions
# ---------------------------------------------------------------------------
def _acceptance_steps(account: dict) -> list[ScenarioStep]:
    customer_id = f"CUST-{account['id']}"
    return [
        ScenarioStep(
            role="admin",
            unmasked=True,
            action="sync_customer_from_crm",
            params={"customer_id": customer_id, "name": account["name"], "org": "HQ", "credit_limit": 5000.0},
        ),
        ScenarioStep(
            role="RetailStoreManager",
            rls_tags={"org": "HQ"},
            action="create_order",
            params={"order_id": "SO-BC-1", "customer_id": customer_id, "amount_total": 888.0, "org": "HQ"},
        ),
        ScenarioStep(
            role="RetailStoreManager",
            rls_tags={"org": "HQ"},
            action="request_discount_approval",
            params={"card_id": "CARD-BC-1", "order_id": "SO-BC-1", "amount": 600.0, "summary": "大额折扣审批"},
        ),
        ScenarioStep(
            role="RetailStoreManager",
            rls_tags={"org": "HQ"},
            action="SalesOrder.confirm",
            params={"order_id": "SO-BC-1"},
        ),
        ScenarioStep(
            role="ArAccountant",
            rls_tags={"org": "HQ"},
            action="issue_invoice",
            params={
                "invoice_id": "INV-BC-1",
                "order_id": "SO-BC-1",
                "sync_work_item_id": "WI-BC-ORDER-1",
                "crm_invoice_work_item_id": "WI-BC-INVOICE-1",
            },
        ),
        ScenarioStep(
            role="ArAccountant",
            rls_tags={"org": "HQ"},
            action="register_payment",
            params={"payment_id": "PAY-BC-1", "customer_id": customer_id, "amount": 888.0},
        ),
        ScenarioStep(
            role="ArAccountant",
            rls_tags={"org": "HQ"},
            action="allocate_payment",
            params={"allocation_id": "ALLOC-BC-1", "payment_id": "PAY-BC-1", "invoice_id": "INV-BC-1", "amount": 888.0},
        ),
        ScenarioStep(
            role="ArAccountant",
            rls_tags={"org": "HQ"},
            action="Payment.clear",
            params={"payment_id": "PAY-BC-1"},
        ),
    ]


def test_fde_tools_acceptance_with_build_sandbox_runtime() -> None:
    module = "examples._archive.retail_o2c.runtime.retail_bottlecrm_runtime"
    factory = "build_sandbox_runtime"
    real_before = _sha256(REAL_DB)
    real_rows = read_real_accounts()

    unbound = fde_tools.list_unbound_targets(module, factory=factory)
    assert unbound["ready"] is True and unbound["unbound_count"] == 0

    wiring = fde_tools.verify_wiring(module, factory=factory)
    assert wiring["ok"] is True
    assert wiring["bound_services"] == [
        "LawRagService",
        "LegacyCrmInvoiceService",
        "LegacyCrmOrderService",
        "LegacyCrmService",
    ]

    sync = fde_tools.verify_sync_adapter(module, "LegacyCrmService", real_rows, "id", factory=factory)
    assert sync["passed"] is True
    assert sync["initial_pushed"] == len(real_rows)
    assert sync["replay_pushed"] == 0
    assert sync["idempotent_echo_suppression_ok"] is True

    steps = _acceptance_steps(real_rows[0])
    flow = fde_tools.verify_push_flow(module, steps, advance_clock_seconds=86_400, factory=factory)
    assert flow["all_steps_ok"] is True, [step for step in flow["steps"] if not step["ok"]]
    dispatched = {entry["to_target"] for entry in flow["dispatch_log"]}
    assert {"FeishuApprovalBot", "LegacyCrmInvoiceService", "LegacyCrmOrderService"} <= dispatched
    assert flow["clock_fired"] and flow["clock_fired"][0]["status"] == "COMMITTED"

    ledger = fde_tools.inspect_ledger(module, steps, limit=50, factory=factory)
    assert ledger["count"] >= 1
    assert {entry["status"] for entry in ledger["entries"]} <= {"COMMITTED", "REJECTED"}

    # Contract: verification never writes the real enterprise DB.
    assert _sha256(REAL_DB) == real_before


def test_invoice_and_payment_writeback_on_real_sqlite_copy(tmp_path: Path) -> None:
    copy = _copy_real_db(tmp_path)
    runtime = build_runtime(db_path=copy)
    adapter = runtime.get_binding("LegacyCrmService")
    real_rows = read_real_accounts()
    adapter.sync_from_external(runtime, real_rows, external_id_field="id")
    account = real_rows[0]
    customer_id = f"CUST-{account['id']}"
    admin = runtime.osdk(_ADMIN)
    manager = _sdk(runtime, "RetailStoreManager")
    accountant = _sdk(runtime, "ArAccountant")

    admin.actions.invoke(
        "sync_customer_from_crm", customer_id=customer_id, name=account["name"], org="HQ", credit_limit=5000.0
    )
    manager.actions.invoke("create_order", order_id="SO-BC-INV-1", customer_id=customer_id, amount_total=888.0)
    manager.actions.invoke("SalesOrder.confirm", order_id="SO-BC-INV-1")
    accountant.actions.invoke(
        "issue_invoice",
        invoice_id="INV-BC-WB-1",
        order_id="SO-BC-INV-1",
        crm_invoice_work_item_id="WI-BC-INVOICE-1",
    )

    invoice_rows = _sqlite_rows(
        copy,
        "SELECT id, invoice_number, total_amount, amount_paid, amount_due, status, client_name, "
        "account_id, org_id, currency, payment_terms, public_token FROM invoice WHERE invoice_number = ?",
        ("INV-BC-WB-1",),
    )
    assert len(invoice_rows) == 1
    crm_invoice_id, number, total, paid, due, status, client_name, account_id, org_id, currency, terms, token = invoice_rows[0]
    assert number == "INV-BC-WB-1"
    assert float(total) == 888.0 and float(paid) == 0.0 and float(due) == 888.0
    assert status == "Sent" and currency == "CNY" and terms == "DUE_ON_RECEIPT"
    assert client_name == account["name"] and account_id == account["id"] and org_id == account["org_id"]
    assert len(crm_invoice_id) == 32 and len(token) == 32
    invoice_wi = _adapter_sdk(runtime, "LegacyCrmInvoiceService").work_items.get("WI-BC-INVOICE-1")
    assert invoice_wi is not None and invoice_wi.status == "COMPLETED"

    # Payment write-back: idempotent insert + invoice recomputation (Paid).
    accountant.actions.invoke("register_payment", payment_id="PAY-BC-WB-1", customer_id=customer_id, amount=888.0)
    accountant.actions.invoke(
        "allocate_payment",
        allocation_id="ALLOC-BC-WB-1",
        payment_id="PAY-BC-WB-1",
        invoice_id="INV-BC-WB-1",
        amount=888.0,
        crm_payment_work_item_id="WI-BC-PAYMENT-1",
    )
    payment_rows = _sqlite_rows(
        copy,
        "SELECT amount, payment_method, reference_number, invoice_id, org_id FROM payment WHERE reference_number = ?",
        ("PAY-BC-WB-1:ALLOC-BC-WB-1",),
    )
    assert len(payment_rows) == 1
    amount, method, reference, payment_invoice_id, payment_org = payment_rows[0]
    assert float(amount) == 888.0 and method == "BANK_TRANSFER"
    assert payment_invoice_id == crm_invoice_id and payment_org == account["org_id"]
    _id, _n, _t, paid, due, status, *_rest = _sqlite_rows(
        copy,
        "SELECT id, invoice_number, total_amount, amount_paid, amount_due, status, paid_at FROM invoice "
        "WHERE invoice_number = ?",
        ("INV-BC-WB-1",),
    )[0] + (None,)
    assert float(paid) == 888.0 and float(due) == 0.0 and status == "Paid"

    # Replaying the same payment WorkItem (real Post-Commit push) is idempotent: no duplicate row.
    sales_manager = runtime.osdk(Actor(actor_id="u:sm", role="SalesManager", rls_tags={"org": "HQ"}))
    sales_manager.actions.invoke(
        "send_work_item",
        item_id="WI-BC-PAYMENT-1-REPLAY",
        to_target="LegacyCrmInvoiceService",
        operation="push_payment",
        summary="replay payment write-back",
        payload={
            "payment_id": "PAY-BC-WB-1",
            "invoice_id": "INV-BC-WB-1",
            "customer_id": customer_id,
            "amount": 888.0,
            "allocation_id": "ALLOC-BC-WB-1",
            "channel": "BANK",
            "payment_date": "2026-01-01",
        },
    )
    assert admin.work_items.get("WI-BC-PAYMENT-1-REPLAY").status == "COMPLETED"
    assert len(_sqlite_rows(copy, "SELECT id FROM payment WHERE reference_number = ?", ("PAY-BC-WB-1:ALLOC-BC-WB-1",))) == 1

    # Partial payment -> Partially_Paid on a second order.
    manager.actions.invoke("create_order", order_id="SO-BC-INV-2", customer_id=customer_id, amount_total=500.0)
    manager.actions.invoke("SalesOrder.confirm", order_id="SO-BC-INV-2")
    accountant.actions.invoke(
        "issue_invoice", invoice_id="INV-BC-WB-2", order_id="SO-BC-INV-2", crm_invoice_work_item_id="WI-BC-INVOICE-2"
    )
    accountant.actions.invoke("register_payment", payment_id="PAY-BC-WB-2", customer_id=customer_id, amount=200.0)
    accountant.actions.invoke(
        "allocate_payment",
        allocation_id="ALLOC-BC-WB-2",
        payment_id="PAY-BC-WB-2",
        invoice_id="INV-BC-WB-2",
        amount=200.0,
        crm_payment_work_item_id="WI-BC-PAYMENT-2",
    )
    _id2, _n2, _t2, paid2, due2, status2 = _sqlite_rows(
        copy, "SELECT id, invoice_number, total_amount, amount_paid, amount_due, status FROM invoice WHERE invoice_number = ?",
        ("INV-BC-WB-2",),
    )[0][:6]
    assert float(paid2) == 200.0 and float(due2) == 300.0 and status2 == "Partially_Paid"


def test_runtime_organ_selection_real_vs_sandbox_deterministic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil

    from examples._archive.retail_o2c.runtime import retail_bottlecrm_runtime as bc

    copy = tmp_path / "bottlecrm.sqlite3"
    shutil.copyfile(REAL_DB, copy)

    monkeypatch.setenv("FEISHU_APP_ID", "cli_env_app")
    monkeypatch.setenv("FEISHU_APP_SECRET", "cli_env_secret")
    real = bc.build_runtime(db_path=copy)
    assert isinstance(real.get_binding("FeishuApprovalBot"), FeishuOpenApiOrganAdapter)

    # Sandbox/e2e verification must ALWAYS use the deterministic organ, even with credentials set.
    sandbox = bc.build_sandbox_runtime()
    assert isinstance(sandbox.get_binding("FeishuApprovalBot"), FeishuOrganAdapter)
    assert not isinstance(sandbox.get_binding("FeishuApprovalBot"), FeishuOpenApiOrganAdapter)

    monkeypatch.delenv("FEISHU_APP_ID", raising=False)
    monkeypatch.delenv("FEISHU_APP_SECRET", raising=False)
    fallback = bc.build_runtime(db_path=copy)
    assert isinstance(fallback.get_binding("FeishuApprovalBot"), FeishuOrganAdapter)
    assert not isinstance(fallback.get_binding("FeishuApprovalBot"), FeishuOpenApiOrganAdapter)


def test_real_db_sha256_stable_across_whole_suite() -> None:
    """Explicit zero-write proof for the real BottleCRM DB (strict baseline on the vendored DB)."""
    using_vendored_db = REAL_DB.resolve() == Path(DEFAULT_BOTTLECRM_DB).resolve()
    before = _sha256(REAL_DB)
    if using_vendored_db:
        # Strict regression guard for this repo's vendored sample DB: it must still match the
        # task baseline hash BEFORE anything else runs.
        assert before == REAL_DB_SHA256_BASELINE, (
            "vendored BottleCRM DB drifted from the task baseline hash: "
            f"expected={REAL_DB_SHA256_BASELINE}, actual={before}"
        )
    # If $BOTTLECRM_DB points at a custom deployment DB, the exact baseline hash no longer applies;
    # the zero-write contract (hash identical before/after) is still enforced unconditionally below.

    # Exercise every real-DB-touching path once more through the sandbox factory.
    runtime = build_sandbox_runtime()
    sandbox = Path(runtime.bottlecrm_sandbox_db_path)
    _sqlite_execute(sandbox, "UPDATE accounts SET phone = ? WHERE id = ?", ("13700000000", "irrelevant"))
    assert _sha256(REAL_DB) == before

    if using_vendored_db:
        assert _sqlite_rows(REAL_DB, "SELECT COUNT(*) FROM orders")[0][0] == 0  # real orders untouched

    # Re-copy helper also only reads the real DB.
    tmpdir, destination = _copy_db_for_sandbox(REAL_DB)
    try:
        assert destination.is_file()
        assert _sha256(destination) == before
        assert _sha256(REAL_DB) == before
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
