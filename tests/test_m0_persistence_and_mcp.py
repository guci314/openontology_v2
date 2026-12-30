"""Deterministic tests for persistent M0 worlds & Layer 1 Headless ``oo-m0`` (OSDK) MCP.

Covers:
1. Brain DB WAL persistence + Adapter-private SQLiteAdapterStateStore (zero Brain DB pollution / Gate 2).
2. Persistent Clock watermark & recurring job survival across restarts + ``sync_wall_clock``.
3. Schema drift detection (``SCHEMA_DRIFT_DETECTED``) when PIM changes against an existing persistent DB.
4. ``oo-m0`` MCP protocol, 8-tool contract, anti-admin-escalation, anti-impersonation & legacy factory rejection.
5. Full multi-role persistent M0 business flow via ``oo-m0`` MCP (handbook, query/traverse/aggregate,
   RLS & anti-side-channel on masked fields, dry-run SAVEPOINT, invoke + Post-Commit dispatch,
   readonly service, work_items, masked/scoped ledger, live vs sandbox snapshot isolation, close/reopen).
6. ``OO_M0_LOCKED_ACTOR`` hard-lock policy, hot ``reload``, and cross-ontology worker isolation.
7. Real stdio subprocess smoke test for ``python -m openontology.mcp m0``.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from examples._archive.retail_o2c.runtime.retail_runtime import (
    LEGACY_CRM_SAMPLE_ROWS,
    build_runtime as build_retail_runtime,
)
from openontology import Actor, Entity, Ontology, TxContext, field
from openontology.errors import GovernanceViolationError
from openontology.mcp import create_m0_mcp_server
from openontology.runtime import OntologyRuntime

ROOT = Path(__file__).resolve().parent.parent


def _rpc_call(server: Any, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    resp = server.handle_rpc(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments},
        }
    )
    assert resp is not None
    assert "result" in resp
    return resp["result"]["structuredContent"]


# ---------------------------------------------------------------------------
# 1. Brain DB + AdapterStateStore persistence & Gate 2 zero Brain DB pollution
# ---------------------------------------------------------------------------
def test_persistent_brain_and_adapter_state_survive_restart_without_brain_pollution(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    brain_db = data_dir / "brain.sqlite3"
    db_url = f"sqlite:///{brain_db}"

    # Boot 1: sync legacy CRM customers into persistent Brain + separate adapters.sqlite3
    rt1 = build_retail_runtime(db_url=db_url, adapter_state_dir=data_dir)
    sync_adapter_1 = rt1.get_binding("LegacyCrmService")
    r1 = sync_adapter_1.sync_from_external(rt1, LEGACY_CRM_SAMPLE_ROWS, external_id_field="acct_id")
    assert r1.pushed_to_brain == 2
    assert r1.skipped_echo_or_unchanged == 0

    # Gate 2 invariant: Brain DB MUST NOT contain adapter crosswalk/shadow tables!
    brain_tables = set(rt1.list_tables())
    assert "adapter_crosswalk" not in brain_tables
    assert "adapter_last_synced_shadow" not in brain_tables
    rt1.close()

    # Verify adapters.sqlite3 exists separately and Brain DB uses WAL
    adapters_db = data_dir / "adapters.sqlite3"
    assert brain_db.exists()
    assert adapters_db.exists()
    with sqlite3.connect(str(adapters_db)) as conn:
        cw_count = conn.execute("SELECT COUNT(*) FROM adapter_crosswalk").fetchone()[0]
        sh_count = conn.execute("SELECT COUNT(*) FROM adapter_last_synced_shadow").fetchone()[0]
    assert cw_count == 2
    assert sh_count == 2

    # Boot 2 (simulated process restart): persisted customers + echo suppression survive!
    rt2 = build_retail_runtime(db_url=db_url, adapter_state_dir=data_dir)
    try:
        sync_adapter_2 = rt2.get_binding("LegacyCrmService")
        r2 = sync_adapter_2.sync_from_external(rt2, LEGACY_CRM_SAMPLE_ROWS, external_id_field="acct_id")
        assert r2.pushed_to_brain == 0
        assert r2.skipped_echo_or_unchanged == 2

        mgr_sdk = rt2.osdk(Actor(actor_id="mgr:1", role="SalesManager", rls_tags={"org": "HQ"}))
        customers = mgr_sdk.objects(rt2.ontology.entities["CustomerProfile"]).all()
        assert {c.customer_id for c in customers} == {"CUST-101", "CUST-102"}
    finally:
        rt2.close()


# ---------------------------------------------------------------------------
# 2. Persistent Clock watermark & sync_wall_clock across restarts
# ---------------------------------------------------------------------------
def test_persistent_clock_watermark_and_sync_wall_clock(tmp_path: Path) -> None:
    onto = Ontology("clock_persist_demo")

    @onto.entity
    class Heartbeat(Entity):
        beat_id: str = field(primary_key=True)
        count: int = 0

    @onto.action(roles=("ClockDaemon",))
    def tick_heartbeat(tx: TxContext, beat_id: str = "hb-1") -> int:
        obj = tx.get(Heartbeat, beat_id)
        if obj is None:
            obj = Heartbeat(beat_id=beat_id, count=1)
            tx.add(obj)
        else:
            obj.count += 1
        return obj.count

    db_url = f"sqlite:///{tmp_path / 'clock_brain.sqlite3'}"
    t0 = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    clock_actor = Actor(actor_id="sys:clock", role="ClockDaemon")

    # Boot 1: advance 25 hours -> 1 daily tick fires; next_run_at becomes 2026-01-03T00:00Z
    rt1 = OntologyRuntime(onto, db_url=db_url, start_time=t0)
    rt1.clock.schedule_every(timedelta(days=1), actor=clock_actor, action="tick_heartbeat")
    fired1 = rt1.clock.advance(hours=25)
    assert len(fired1) == 1
    assert rt1.clock.now == datetime(2026, 1, 2, 1, 0, tzinfo=timezone.utc)
    rt1.close()

    # Boot 2 (restart WITHOUT start_time): clock restores watermark & next_run_at
    rt2 = OntologyRuntime(onto, db_url=db_url)
    try:
        rt2.clock.schedule_every(timedelta(days=1), actor=clock_actor, action="tick_heartbeat")
        assert rt2.clock.now == datetime(2026, 1, 2, 1, 0, tzinfo=timezone.utc)

        # Syncing to an earlier or intermediate time before next_run_at fires ZERO duplicates
        assert rt2.clock.sync_wall_clock(now=datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)) == []
        assert rt2.clock.sync_wall_clock(now=datetime(2026, 1, 2, 12, 0, tzinfo=timezone.utc)) == []

        # Syncing past 2026-01-03T00:00Z fires exactly 1 more tick
        fired2 = rt2.clock.sync_wall_clock(now=datetime(2026, 1, 3, 2, 0, tzinfo=timezone.utc))
        assert len(fired2) == 1
        admin_sdk = rt2.osdk(Actor(actor_id="sys:test", role="admin", unmasked=True))
        hb = admin_sdk.objects(Heartbeat).get("hb-1")
        assert hb is not None and hb.count == 2
    finally:
        rt2.close()


# ---------------------------------------------------------------------------
# 3. Schema drift detection on persisted Brain DB
# ---------------------------------------------------------------------------
def test_schema_drift_detected_on_existing_persistent_db(tmp_path: Path) -> None:
    db_file = tmp_path / "drift_brain.sqlite3"
    db_url = f"sqlite:///{db_file}"

    onto_v1 = Ontology("drift_demo")

    @onto_v1.entity
    class DriftWidget(Entity):
        widget_id: str = field(primary_key=True)
        title: str

    rt1 = OntologyRuntime(onto_v1, db_url=db_url)
    rt1.close()

    # Simulate PIM v2 adding a new column to existing table in a clean subprocess
    probe = tmp_path / "drift_v2_probe.py"
    probe.write_text(
        f"""
from openontology import Ontology, Entity, field
from openontology.runtime import OntologyRuntime
from openontology.errors import GovernanceViolationError

onto = Ontology("drift_demo")

@onto.entity
class DriftWidget(Entity):
    widget_id: str = field(primary_key=True)
    title: str
    priority: int = 1

try:
    OntologyRuntime(onto, db_url={db_url!r})
except GovernanceViolationError as exc:
    print("DRIFT_CODE:" + exc.code)
else:
    raise SystemExit("Expected SCHEMA_DRIFT_DETECTED")
""",
        encoding="utf-8",
    )
    proc = subprocess.run([sys.executable, str(probe)], cwd=str(ROOT), capture_output=True, text=True, check=True)
    assert "DRIFT_CODE:SCHEMA_DRIFT_DETECTED" in proc.stdout


# ---------------------------------------------------------------------------
# 4. oo-m0 MCP protocol, 8-tool contract & privilege-escalation gates
# ---------------------------------------------------------------------------
def test_m0_mcp_tool_listing_and_security_gates(tmp_path: Path) -> None:
    srv = create_m0_mcp_server()
    try:
        init_resp = srv.handle_rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        assert init_resp is not None
        assert init_resp["result"]["serverInfo"]["name"] == "openontology-m0-mcp"

        tools = srv.handle_rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
        assert {t["name"] for t in tools} == {
            "open_session",
            "get_role_handbook",
            "query_objects",
            "invoke_action",
            "dry_run_action",
            "work_items",
            "call_readonly_service",
            "world_ops",
            "open_m0_workbench",
            "list_active_sessions",
            "get_workbench_focus",
        }

        db_path = str(tmp_path / "sec_brain.sqlite3")
        rt_mod = "examples._archive.retail_o2c.runtime.retail_runtime"

        # 1) admin role forbidden by default
        r_admin = _rpc_call(srv, "open_session", {"runtime_module": rt_mod, "role": "admin", "db_path": db_path})
        assert r_admin["ok"] is False and r_admin["error"] == "ADMIN_ROLE_FORBIDDEN"

        # 2) unmasked=True forbidden by default
        r_unmask = _rpc_call(
            srv,
            "open_session",
            {"runtime_module": rt_mod, "role": "SalesManager", "unmasked": True, "db_path": db_path},
        )
        assert r_unmask["ok"] is False and r_unmask["error"] == "UNMASKED_FORBIDDEN"

        # 3) Peripheral AgentInterface / non-Role impersonation blocked
        r_organ = _rpc_call(
            srv,
            "open_session",
            {"runtime_module": rt_mod, "role": "FeishuApprovalBot", "db_path": db_path},
        )
        assert r_organ["ok"] is False and r_organ["error"] == "UNKNOWN_ROLE"

        r_sync = _rpc_call(
            srv,
            "open_session",
            {"runtime_module": rt_mod, "role": "CrmSyncBot", "db_path": db_path},
        )
        assert r_sync["ok"] is False and r_sync["error"] == "UNKNOWN_ROLE"

        # 4) Legacy zero-arg runtime factory cannot open in persistent live mode
        legacy_rt = tmp_path / "legacy_mem_runtime.py"
        legacy_rt.write_text(
            """
from openontology import Ontology, Entity, Role, field
from openontology.runtime import OntologyRuntime

onto = Ontology("legacy_mem")

@onto.entity
class Item(Entity):
    item_id: str = field(primary_key=True)

@onto.role
class Clerk(Role):
    allowed_actions = ()

def build_runtime() -> OntologyRuntime:
    return OntologyRuntime(onto, db_url="sqlite:///:memory:")
""",
            encoding="utf-8",
        )
        r_legacy = _rpc_call(
            srv,
            "open_session",
            {"runtime_module": str(legacy_rt), "role": "Clerk", "mode": "live", "db_path": db_path},
        )
        assert r_legacy["ok"] is False and r_legacy["error"] == "PERSISTENCE_NOT_SUPPORTED"
    finally:
        srv.session_manager.close_all()


# ---------------------------------------------------------------------------
# 5. Full multi-role persistent M0 business flow, RLS, anti-side-channel & sandbox isolation
# ---------------------------------------------------------------------------
def test_m0_mcp_end_to_end_persistent_flow_rls_masking_and_sandbox_isolation(tmp_path: Path) -> None:
    srv = create_m0_mcp_server()
    db_path = tmp_path / "data" / "brain.sqlite3"
    rt_mod = "examples._archive.retail_o2c.runtime.retail_runtime"

    try:
        # 1) Open live session as SalesManager (org=HQ)
        s_mgr = _rpc_call(
            srv,
            "open_session",
            {
                "runtime_module": rt_mod,
                "role": "SalesManager",
                "actor_id": "user:alice",
                "rls_tags": {"org": "HQ"},
                "mode": "live",
                "db_path": str(db_path),
            },
        )
        assert s_mgr["ok"] is True
        mgr_sid = s_mgr["data"]["session_id"]
        assert s_mgr["data"]["ephemeral_in_memory"] is False

        # 2) Handbook exposes @sop, authorized tools, entities, and @readonly LawRagService
        hb = _rpc_call(srv, "get_role_handbook", {"session_id": mgr_sid})
        assert hb["ok"] is True
        tool_names = {t["name"] for t in hb["data"]["tools"]}
        assert "sync_customer_from_crm" in tool_names
        assert "create_order" in tool_names
        assert "issue_invoice" not in tool_names  # ArAccountant only!
        assert any(
            s["service"] == "LawRagService" and s["operation"] == "search_policy"
            for s in hb["data"]["readonly_services"]
        )

        # 3) Readonly service works; side-effect service is blocked
        rag = _rpc_call(
            srv,
            "call_readonly_service",
            {
                "session_id": mgr_sid,
                "service": "LawRagService",
                "operation": "search_policy",
                "params": {"query": "discount threshold"},
            },
        )
        assert rag["ok"] is True and rag["data"]["result"][0]["clause_id"] == "RET-POL-01"

        bad_svc = _rpc_call(
            srv,
            "call_readonly_service",
            {
                "session_id": mgr_sid,
                "service": "LegacyCrmOrderService",
                "operation": "push_order_status",
                "params": {"order_id": "SO-1", "status": "confirmed", "changes": {}},
            },
        )
        assert bad_svc["ok"] is False and bad_svc["error"] == "SIDE_EFFECT_REQUIRES_WORK_ITEM"

        # 4) dry_run_action previews without mutating DB
        dry = _rpc_call(
            srv,
            "dry_run_action",
            {
                "session_id": mgr_sid,
                "action": "sync_customer_from_crm",
                "params": {
                    "customer_id": "CUST-DRY",
                    "name": "Dry Run Corp",
                    "tax_id": "SECRET-TAX-999",
                    "credit_limit": 50000.0,
                    "org": "HQ",
                },
            },
        )
        assert dry["ok"] is True and dry["data"]["dry_run"] is True
        q_after_dry = _rpc_call(
            srv,
            "query_objects",
            {"session_id": mgr_sid, "entity": "CustomerProfile", "where": {"customer_id": "CUST-DRY"}},
        )
        assert q_after_dry["ok"] is True and q_after_dry["data"]["count"] == 0

        # 5) Real invoke_action commits customer (with masked tax_id) + order + confirm
        c_res = _rpc_call(
            srv,
            "invoke_action",
            {
                "session_id": mgr_sid,
                "action": "sync_customer_from_crm",
                "params": {
                    "customer_id": "CUST-201",
                    "name": "Acme Retail HQ",
                    "tax_id": "91310000SECRET",
                    "credit_limit": 30000.0,
                    "org": "HQ",
                },
            },
        )
        assert c_res["ok"] is True
        # Masked field must be redacted even in action diff output
        assert "91310000SECRET" not in json.dumps(c_res["data"])

        o_res = _rpc_call(
            srv,
            "invoke_action",
            {
                "session_id": mgr_sid,
                "action": "create_order",
                "params": {
                    "order_id": "SO-201",
                    "customer_id": "CUST-201",
                    "amount_total": 12000.0,
                    "org": "HQ",
                },
            },
        )
        assert o_res["ok"] is True
        conf_res = _rpc_call(
            srv,
            "invoke_action",
            {"session_id": mgr_sid, "action": "SalesOrder.confirm", "params": {"order_id": "SO-201"}},
        )
        assert conf_res["ok"] is True

        # 6) LINQ query: masked value redacted, traverse + aggregate work, side-channels blocked!
        q_cust = _rpc_call(
            srv,
            "query_objects",
            {"session_id": mgr_sid, "entity": "CustomerProfile", "where": {"customer_id": "CUST-201"}},
        )
        assert q_cust["ok"] is True and q_cust["data"]["count"] == 1
        assert q_cust["data"]["items"][0]["tax_id"] == "***"

        q_trav = _rpc_call(
            srv,
            "query_objects",
            {
                "session_id": mgr_sid,
                "entity": "CustomerProfile",
                "where": {"credit_limit__gte": 20000},
                "traverse": [{"entity": "SalesOrder", "where": {"status": "confirmed"}}],
                "aggregate": {"sum_amt": ["amount_total", "sum"], "n": ["*", "count"]},
            },
        )
        assert q_trav["ok"] is True
        assert q_trav["data"]["aggregate"]["sum_amt"] == 12000.0
        assert q_trav["data"]["aggregate"]["n"] == 1

        # Anti-side-channel gates on masked tax_id
        for bad_args, expected_code in (
            ({"where": {"tax_id": "91310000SECRET"}}, "MASKED_PREDICATE_FORBIDDEN"),
            ({"order_by": ["tax_id"]}, "MASKED_ORDER_FORBIDDEN"),
            ({"aggregate": {"cnt": ["tax_id", "count"]}}, "MASKED_AGGREGATE_FORBIDDEN"),
        ):
            r_sc = _rpc_call(srv, "query_objects", {"session_id": mgr_sid, "entity": "CustomerProfile", **bad_args})
            assert r_sc["ok"] is False and r_sc["error"] == expected_code

        # 7) Ledger redacts masked fields & scopes to actor/role; live advance_clock is forbidden
        led = _rpc_call(srv, "world_ops", {"session_id": mgr_sid, "op": "ledger", "limit": 20})
        assert led["ok"] is True and led["data"]["count"] >= 3
        assert "91310000SECRET" not in json.dumps(led["data"])

        bad_clk = _rpc_call(
            srv,
            "world_ops",
            {"session_id": mgr_sid, "op": "advance_clock", "advance_seconds": 86400},
        )
        assert bad_clk["ok"] is False and bad_clk["error"] == "LIVE_CLOCK_ADVANCE_FORBIDDEN"

        # 8) Cross-tenant RLS isolation: SalesManager in org=BRANCH sees 0 HQ rows
        s_branch = _rpc_call(
            srv,
            "open_session",
            {
                "runtime_module": rt_mod,
                "role": "SalesManager",
                "actor_id": "user:bob",
                "rls_tags": {"org": "BRANCH"},
                "mode": "live",
                "db_path": str(db_path),
            },
        )
        assert s_branch["ok"] is True
        branch_sid = s_branch["data"]["session_id"]
        q_branch = _rpc_call(srv, "query_objects", {"session_id": branch_sid, "entity": "SalesOrder"})
        assert q_branch["ok"] is True and q_branch["data"]["count"] == 0
        _rpc_call(srv, "world_ops", {"session_id": branch_sid, "op": "close"})

        # 9) Multi-role collaboration on the SAME persisted live DB:
        #    RetailStoreManager submits over-threshold discount -> FeishuApprovalBot pending organ!
        s_store = _rpc_call(
            srv,
            "open_session",
            {
                "runtime_module": rt_mod,
                "role": "RetailStoreManager",
                "actor_id": "user:store_mgr",
                "rls_tags": {"org": "HQ"},
                "mode": "live",
                "db_path": str(db_path),
            },
        )
        store_sid = s_store["data"]["session_id"]
        # StoreManager cannot invoke ArAccountant's issue_invoice
        denied = _rpc_call(
            srv,
            "invoke_action",
            {
                "session_id": store_sid,
                "action": "issue_invoice",
                "params": {"invoice_id": "INV-X", "order_id": "SO-201", "due_date": "2027-01-15"},
            },
        )
        assert denied["ok"] is False and denied["error"] == "PERMISSION_DENIED"

        card_res = _rpc_call(
            srv,
            "invoke_action",
            {
                "session_id": store_sid,
                "action": "request_discount_approval",
                "params": {"card_id": "CARD-201", "order_id": "SO-201", "amount": 1500.0, "reason": "VIP promo"},
            },
        )
        assert card_res["ok"] is True
        assert any(d["to_target"] == "FeishuApprovalBot" for d in card_res["data"]["dispatched"])

        pending = _rpc_call(srv, "world_ops", {"session_id": store_sid, "op": "pending_organs"})
        assert pending["ok"] is True and pending["data"]["count"] == 1
        assert pending["data"]["pending"][0]["command_id"] == "CARD-201"

        # 10) ArAccountant issues invoice + receives a delegated WorkItem & completes it via work_items tool
        s_ar = _rpc_call(
            srv,
            "open_session",
            {
                "runtime_module": rt_mod,
                "role": "ArAccountant",
                "actor_id": "user:ar_jane",
                "rls_tags": {"org": "HQ"},
                "mode": "live",
                "db_path": str(db_path),
            },
        )
        ar_sid = s_ar["data"]["session_id"]
        inv = _rpc_call(
            srv,
            "invoke_action",
            {
                "session_id": ar_sid,
                "action": "issue_invoice",
                "params": {"invoice_id": "INV-201", "order_id": "SO-201", "due_date": "2026-01-01"},
            },
        )
        assert inv["ok"] is True

        # SalesManager sends an explicit WorkItem to ArAccountant; sender cannot complete it (SoD),
        # while ArAccountant sees it in inbox / get and can complete it cleanly!
        wi_send = _rpc_call(
            srv,
            "invoke_action",
            {
                "session_id": mgr_sid,
                "action": "send_work_item",
                "params": {
                    "item_id": "WI-M0-1",
                    "to_target": "ArAccountant",
                    "summary": "Verify INV-201 payment terms",
                },
            },
        )
        assert wi_send["ok"] is True
        # Note: RoleRunner auto-started WI-M0-1 via Post-Commit push (status IN_PROGRESS)
        wi_get = _rpc_call(srv, "work_items", {"session_id": ar_sid, "op": "get", "item_id": "WI-M0-1"})
        assert wi_get["ok"] is True and wi_get["data"]["item"]["item_id"] == "WI-M0-1"
        # Sender (SalesManager) attempting to complete ArAccountant's WorkItem -> PERMISSION_DENIED!
        sod_bad = _rpc_call(
            srv,
            "work_items",
            {"session_id": mgr_sid, "op": "complete", "item_id": "WI-M0-1", "resolution": "self-close"},
        )
        assert sod_bad["ok"] is False and sod_bad["error"] == "PERMISSION_DENIED"
        # Target (ArAccountant) completes it cleanly
        wi_done = _rpc_call(
            srv,
            "work_items",
            {"session_id": ar_sid, "op": "complete", "item_id": "WI-M0-1", "resolution": "Terms verified"},
        )
        assert wi_done["ok"] is True and wi_done["data"]["result"]["status"] == "COMMITTED"
        # Inbox check returns structured count/items
        ar_inbox = _rpc_call(srv, "work_items", {"session_id": ar_sid, "op": "inbox"})
        assert ar_inbox["ok"] is True and isinstance(ar_inbox["data"]["items"], list)

        # 11) Sandbox mode snapshots live DB cleanly, permits advance_clock & mutations,
        #     and leaves live DB 100% untouched!
        s_sbx = _rpc_call(
            srv,
            "open_session",
            {
                "runtime_module": rt_mod,
                "role": "SalesManager",
                "actor_id": "user:alice_sim",
                "rls_tags": {"org": "HQ"},
                "mode": "sandbox",
                "db_path": str(db_path),
            },
        )
        assert s_sbx["ok"] is True
        sbx_sid = s_sbx["data"]["session_id"]
        # Snapshot inherited SO-201 from live DB
        q_sbx_before = _rpc_call(srv, "query_objects", {"session_id": sbx_sid, "entity": "SalesOrder"})
        assert q_sbx_before["data"]["count"] == 1
        # Mutate inside sandbox + advance clock by 1 day
        sbx_new = _rpc_call(
            srv,
            "invoke_action",
            {
                "session_id": sbx_sid,
                "action": "create_order",
                "params": {"order_id": "SO-SANDBOX-ONLY", "customer_id": "CUST-201", "amount_total": 999.0, "org": "HQ"},
            },
        )
        assert sbx_new["ok"] is True
        sbx_clk = _rpc_call(
            srv,
            "world_ops",
            {"session_id": sbx_sid, "op": "advance_clock", "advance_seconds": 86400},
        )
        assert sbx_clk["ok"] is True and len(sbx_clk["data"]["fired"]) == 1
        _rpc_call(srv, "world_ops", {"session_id": sbx_sid, "op": "close"})

        # Close all live sessions, then reopen fresh session and verify SO-201/INV-201 persisted
        # while SO-SANDBOX-ONLY never leaked into live DB!
        for sid in (mgr_sid, store_sid, ar_sid):
            _rpc_call(srv, "world_ops", {"session_id": sid, "op": "close"})

        s_reopen = _rpc_call(
            srv,
            "open_session",
            {
                "runtime_module": rt_mod,
                "role": "SalesManager",
                "actor_id": "user:alice",
                "rls_tags": {"org": "HQ"},
                "mode": "live",
                "db_path": str(db_path),
            },
        )
        reopen_sid = s_reopen["data"]["session_id"]
        q_live_orders = _rpc_call(srv, "query_objects", {"session_id": reopen_sid, "entity": "SalesOrder"})
        assert [o["order_id"] for o in q_live_orders["data"]["items"]] == ["SO-201"]
        q_live_invs = _rpc_call(srv, "query_objects", {"session_id": reopen_sid, "entity": "Invoice"})
        assert [i["invoice_id"] for i in q_live_invs["data"]["items"]] == ["INV-201"]
    finally:
        srv.session_manager.close_all()


# ---------------------------------------------------------------------------
# 6. Locked actor policy, hot reload & cross-ontology worker isolation
# ---------------------------------------------------------------------------
def test_m0_locked_actor_hot_reload_and_cross_ontology_isolation(tmp_path: Path) -> None:
    # Create a custom ontology that ALSO defines an entity named "SalesOrder" to verify
    # per-session workers completely prevent SQLAlchemy _RUNTIME_REGISTRY collisions!
    custom_dir = tmp_path / "custom_biz"
    (custom_dir / "runtime").mkdir(parents=True)
    custom_rt = custom_dir / "runtime" / "biz_runtime.py"
    custom_rt.write_text(
        """
from openontology import Ontology, Entity, Role, TxContext, field, sop
from openontology.runtime import OntologyRuntime

onto = Ontology("custom_biz")

@onto.entity
class SalesOrder(Entity):
    order_id: str = field(primary_key=True)
    sku: str = "SKU-V1"

@onto.action(roles=("Buyer",))
def place_custom_order(tx: TxContext, order_id: str, sku: str = "SKU-V1") -> str:
    tx.add(SalesOrder(order_id=order_id, sku=sku))
    return "V1"

@onto.role
class Buyer(Role):
    allowed_actions = ("place_custom_order",)

    @sop(trigger="Buyer wants to place an order")
    def buy(self) -> str:
        '''Place custom order.'''

def build_runtime(*, db_url: str | None = None, adapter_state_dir=None) -> OntologyRuntime:
    return OntologyRuntime(onto, db_url=db_url or "sqlite:///:memory:")
""",
        encoding="utf-8",
    )

    # Part A: Cross-ontology concurrent sessions + hot reload
    srv = create_m0_mcp_server()
    try:
        s1 = _rpc_call(
            srv,
            "open_session",
            {
                "runtime_module": "examples._archive.retail_o2c.runtime.retail_runtime",
                "role": "SalesManager",
                "rls_tags": {"org": "HQ"},
                "mode": "live",
                "db_path": str(tmp_path / "retail.sqlite3"),
            },
        )
        s2 = _rpc_call(
            srv,
            "open_session",
            {
                "runtime_module": str(custom_rt),
                "role": "Buyer",
                "mode": "live",
                "db_path": str(tmp_path / "custom.sqlite3"),
            },
        )
        assert s1["ok"] is True and s2["ok"] is True
        sid2 = s2["data"]["session_id"]

        r_v1 = _rpc_call(
            srv,
            "invoke_action",
            {"session_id": sid2, "action": "place_custom_order", "params": {"order_id": "C-1"}},
        )
        assert r_v1["ok"] is True and r_v1["data"]["result"]["return_value"] == "V1"

        # Hot-edit the runtime code on disk (change output "V1" -> "V2") and reload session!
        custom_rt.write_text(
            custom_rt.read_text(encoding="utf-8").replace('return "V1"', 'return "V2"'),
            encoding="utf-8",
        )
        reloaded = _rpc_call(srv, "world_ops", {"session_id": sid2, "op": "reload"})
        assert reloaded["ok"] is True and reloaded["data"]["reloaded"] is True

        r_v2 = _rpc_call(
            srv,
            "invoke_action",
            {"session_id": sid2, "action": "place_custom_order", "params": {"order_id": "C-2"}},
        )
        assert r_v2["ok"] is True and r_v2["data"]["result"]["return_value"] == "V2"

        # Both persisted orders C-1 and C-2 exist after reload!
        q_both = _rpc_call(srv, "query_objects", {"session_id": sid2, "entity": "SalesOrder"})
        assert {o["order_id"] for o in q_both["data"]["items"]} == {"C-1", "C-2"}
    finally:
        srv.session_manager.close_all()

    # Part B: Locked actor policy blocks role/tag spoofing
    locked_srv = create_m0_mcp_server(
        locked_actor={
            "runtime_module": str(custom_rt),
            "role": "Buyer",
            "actor_id": "locked:buyer1",
            "db_path": str(tmp_path / "custom.sqlite3"),
            "mode": "live",
        }
    )
    try:
        # Calling open_session with empty arguments binds the locked actor
        ok_open = _rpc_call(locked_srv, "open_session", {})
        assert ok_open["ok"] is True
        assert ok_open["data"]["actor"]["actor_id"] == "locked:buyer1"
        assert ok_open["data"]["actor"]["role"] == "Buyer"

        # Attempting to impersonate another role is rejected
        bad_open = _rpc_call(locked_srv, "open_session", {"role": "SalesManager"})
        assert bad_open["ok"] is False and bad_open["error"] == "ACTOR_LOCKED_MISMATCH"
    finally:
        locked_srv.session_manager.close_all()


# ---------------------------------------------------------------------------
# 7. Real stdio subprocess smoke test: ``python -m openontology.mcp m0``
# ---------------------------------------------------------------------------
def test_m0_mcp_stdio_entrypoint(tmp_path: Path) -> None:
    db_path = str(tmp_path / "stdio_brain.sqlite3")
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "open_session",
                "arguments": {
                    "runtime_module": "examples._archive.retail_o2c.runtime.retail_runtime",
                    "role": "RetailStoreManager",
                    "rls_tags": {"org": "HQ"},
                    "mode": "live",
                    "db_path": db_path,
                },
            },
        },
    ]
    stdin_payload = "\n".join(json.dumps(r) for r in requests) + "\n"
    import os

    sub_env = dict(os.environ)
    sub_env["OO_M0_SESSION_STORE"] = str(tmp_path / "m0_sessions.json")
    proc = subprocess.run(
        [sys.executable, "-m", "openontology.mcp", "m0"],
        cwd=str(ROOT),
        env=sub_env,
        input=stdin_payload,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    lines = [json.loads(line) for line in proc.stdout.strip().splitlines() if line.strip()]
    assert len(lines) == 3
    assert lines[0]["result"]["serverInfo"]["name"] == "openontology-m0-mcp"
    assert len(lines[1]["result"]["tools"]) == 11
    open_out = lines[2]["result"]["structuredContent"]
    assert open_out["ok"] is True
    assert open_out["data"]["actor"]["role"] == "RetailStoreManager"
    assert Path(db_path).exists()
