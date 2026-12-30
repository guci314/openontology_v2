"""Tests for Antigravity MCP Apps (SEP-1865) protocol support, M0 workbench UI, and plugin bundle."""

from __future__ import annotations

import ast
import json
import os
from pathlib import Path

import pytest

from openontology.mcp.m0_app import M0_APP_MIME_TYPE, M0_APP_URI
from openontology.mcp.m0_tools import create_m0_mcp_server
from openontology.runtime.brain_sim import resolve_simulation_model

REPO_ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR = REPO_ROOT / "plugins" / "antigravity-openontology"
RETAIL_RUNTIME = "examples._archive.retail_o2c.runtime.retail_runtime"


def test_m0_mcp_server_declares_resources_and_mcp_app_meta() -> None:
    srv = create_m0_mcp_server()
    try:
        init_resp = srv.handle_rpc(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}
        )
        assert init_resp is not None
        caps = init_resp["result"]["capabilities"]
        assert "tools" in caps
        assert "resources" in caps

        res_list = srv.handle_rpc({"jsonrpc": "2.0", "id": 2, "method": "resources/list", "params": {}})
        assert res_list is not None
        resources = res_list["result"]["resources"]
        assert any(r["uri"] == M0_APP_URI and r["mimeType"] == M0_APP_MIME_TYPE for r in resources)

        res_read = srv.handle_rpc(
            {"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": M0_APP_URI}}
        )
        assert res_read is not None
        contents = res_read["result"]["contents"]
        assert len(contents) == 1
        html = contents[0]["text"]
        assert contents[0]["mimeType"] == M0_APP_MIME_TYPE
        assert "<!doctype html>" in html.lower()
        assert "OpenOntology M0 Cards" in html
        assert len(html.encode("utf-8")) < 10 * 1024 * 1024

        tools_resp = srv.handle_rpc({"jsonrpc": "2.0", "id": 4, "method": "tools/list", "params": {}})
        assert tools_resp is not None
        by_name = {t["name"]: t for t in tools_resp["result"]["tools"]}

        # Card-emitting tools point at ui://openontology/m0-cards.html
        for tname in (
            "open_session",
            "get_role_handbook",
            "query_objects",
            "invoke_action",
            "dry_run_action",
            "work_items",
            "call_readonly_service",
        ):
            assert by_name[tname]["_meta"]["ui"]["resourceUri"] == M0_APP_URI

        # Workbench entrypoint declares aux_pane and global entrypoints and accepts empty {}
        wb_meta = by_name["open_m0_workbench"]["_meta"]
        assert wb_meta["ui"]["resourceUri"] == M0_APP_URI
        ep_types = {ep["type"] for ep in wb_meta["com.google.antigravity/ui"]["entrypoints"]}
        assert ep_types == {"aux_pane", "global"}

        # App-only session switcher is hidden from the model
        assert by_name["list_active_sessions"]["_meta"]["ui"]["visibility"] == ["app"]
    finally:
        srv.session_manager.close_all()  # type: ignore[attr-defined]


def test_m0_workbench_empty_launch_and_live_session_listing(tmp_path: Path) -> None:
    srv = create_m0_mcp_server()
    try:
        # Entrypoint launches call open_m0_workbench with {}
        empty_wb = srv.handle_rpc(
            {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "open_m0_workbench", "arguments": {}}}
        )
        assert empty_wb is not None
        assert empty_wb["result"]["isError"] is False
        sc = empty_wb["result"]["structuredContent"]
        assert sc["ok"] is True
        assert sc["data"]["sessions"] == []

        # Open a real Role session and verify workbench + list_active_sessions reflect it
        opened = srv.call_tool(
            "open_session",
            {
                "runtime_module": RETAIL_RUNTIME,
                "role": "RetailStoreManager",
                "rls_tags": {"org": "HQ"},
                "mode": "sandbox",
                "db_path": str(tmp_path / "brain.sqlite3"),
            },
        )
        assert opened["ok"] is True
        sid = opened["data"]["session_id"]

        listed = srv.call_tool("list_active_sessions", {})
        assert listed["ok"] is True
        assert len(listed["data"]["sessions"]) == 1
        assert listed["data"]["sessions"][0]["session_id"] == sid
        assert listed["data"]["sessions"][0]["role"] == "RetailStoreManager"
        assert listed["data"]["sessions"][0]["ontology"] == "retail_o2c"

        # MCP App tool content[0].text is slimmed (no redundant huge card), while structuredContent keeps full card
        hb_rpc = srv.handle_rpc(
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {"name": "get_role_handbook", "arguments": {"session_id": sid}},
            }
        )
        assert hb_rpc is not None
        assert hb_rpc["result"]["structuredContent"]["data"]["card"]["schema"] == "oo.card/v1"
        text_payload = json.loads(hb_rpc["result"]["content"][0]["text"])
        assert "card" not in text_payload["data"]
        assert text_payload["data"]["card_ui"]["rendered_by_mcp_app"] is True

        wb_live = srv.call_tool("open_m0_workbench", {})
        assert wb_live["ok"] is True
        assert wb_live["data"]["active_session_id"] == sid
        assert wb_live["data"]["card"]["schema"] == "oo.card/v1"
        assert wb_live["data"]["card"]["card_type"] == "role"
    finally:
        srv.session_manager.close_all()  # type: ignore[attr-defined]


def test_workitem_card_filters_non_target_actions_and_gates_sandbox_simulation(tmp_path: Path) -> None:
    facility_rt = "examples.facility.runtime.facility_runtime"
    srv = create_m0_mcp_server()
    try:
        # 1. Sandbox mode: DispatcherRole dispatches to FieldTechnicianOrgan
        sb = srv.call_tool(
            "open_session",
            {
                "runtime_module": facility_rt,
                "role": "DispatcherRole",
                "mode": "sandbox",
                "db_path": str(tmp_path / "sb.sqlite3"),
            },
        )
        assert sb["ok"] is True
        sid = sb["data"]["session_id"]

        # Role workbench shortcuts should NOT include raw WorkItem start/complete/reject/cancel
        wb_ops = {op["name"] for op in sb["data"]["card"]["payload"]["shortcuts"]["write_ops"]}
        assert "DispatchWorkOrder.start" not in wb_ops
        assert "DispatchWorkOrder.complete" not in wb_ops

        assert srv.call_tool(
            "invoke_action",
            {
                "session_id": sid,
                "action": "register_asset_unit",
                "params": {"unit_code": "A-101", "building": "A栋", "tenant_name": "星辰咖啡"},
            },
        )["ok"] is True
        assert srv.call_tool(
            "invoke_action",
            {
                "session_id": sid,
                "action": "create_repair_ticket",
                "params": {"ticket_id": "T-101", "unit_id": "A-101", "description": "空调漏水", "priority": "urgent"},
            },
        )["ok"] is True
        assert srv.call_tool(
            "invoke_action",
            {
                "session_id": sid,
                "action": "RepairTicket.dispatch",
                "params": {"ticket_id": "T-101", "technician_name": "张伟"},
            },
        )["ok"] is True

        # Querying DispatchWorkOrder detail card hides start/complete/reject for DispatcherRole (non-target)
        wi_q = srv.call_tool(
            "query_objects",
            {"session_id": sid, "entity": "DispatchWorkOrder", "where": {"item_id": "WI-T-101"}},
        )
        assert wi_q["ok"] is True
        wi_card = wi_q["data"]["card"]
        avail_names = {a["action"] for a in wi_card["payload"]["available_actions"]}
        assert "DispatchWorkOrder.start" not in avail_names
        assert "DispatchWorkOrder.complete" not in avail_names
        assert "DispatchWorkOrder.reject" not in avail_names
        assert "外勤维修工终端" in wi_card["payload"]["notice"]

        # Sandbox mode offers sandbox simulation interactions and executes them cleanly
        sim_ops = {i["execution"]["params"].get("op") for i in wi_card["interactions"] if i.get("execution")}
        assert "sandbox_simulate_start" in sim_ops
        assert "sandbox_simulate_complete" in sim_ops
        assert "sandbox_simulate_reject" in sim_ops

        sim_res = srv.call_tool(
            "work_items",
            {"session_id": sid, "op": "sandbox_simulate_start", "item_id": "WI-T-101"},
        )
        assert sim_res["ok"] is True
        assert sim_res["data"]["simulated_as"] == "FieldTechnicianOrgan"
        assert sim_res["data"]["card"]["payload"]["fsm"]["current"] == "IN_PROGRESS"

        # 2. Live mode: sandbox_simulate_* is strictly forbidden and hidden from card
        lv = srv.call_tool(
            "open_session",
            {
                "runtime_module": facility_rt,
                "role": "DispatcherRole",
                "mode": "live",
                "db_path": str(tmp_path / "live.sqlite3"),
            },
        )
        assert lv["ok"] is True
        live_sid = lv["data"]["session_id"]
        assert srv.call_tool(
            "invoke_action",
            {
                "session_id": live_sid,
                "action": "register_asset_unit",
                "params": {"unit_code": "B-202", "building": "B栋", "tenant_name": "蓝海书店"},
            },
        )["ok"] is True
        assert srv.call_tool(
            "invoke_action",
            {
                "session_id": live_sid,
                "action": "create_repair_ticket",
                "params": {"ticket_id": "T-202", "unit_id": "B-202", "description": "灯光故障", "priority": "normal"},
            },
        )["ok"] is True
        assert srv.call_tool(
            "invoke_action",
            {
                "session_id": live_sid,
                "action": "RepairTicket.dispatch",
                "params": {"ticket_id": "T-202", "technician_name": "李明"},
            },
        )["ok"] is True

        live_wi_q = srv.call_tool(
            "query_objects",
            {"session_id": live_sid, "entity": "DispatchWorkOrder", "where": {"item_id": "WI-T-202"}},
        )
        live_wi_card = live_wi_q["data"]["card"]
        live_avail = {a["action"] for a in live_wi_card["payload"]["available_actions"]}
        assert "DispatchWorkOrder.start" not in live_avail
        live_ops = {i["execution"]["params"].get("op") for i in live_wi_card["interactions"] if i.get("execution")}
        assert "sandbox_simulate_start" not in live_ops

        blocked = srv.call_tool(
            "work_items",
            {"session_id": live_sid, "op": "sandbox_simulate_start", "item_id": "WI-T-202"},
        )
        assert blocked["ok"] is False
        assert blocked["error"] == "SANDBOX_ONLY_OPERATION"
    finally:
        srv.session_manager.close_all()  # type: ignore[attr-defined]


def test_resolve_simulation_model_prefers_deepseek_when_key_present(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-deepseek-test")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-other")
    monkeypatch.delenv("OO_SIM_API_KEY", raising=False)
    monkeypatch.delenv("OO_SIM_BASE_URL", raising=False)
    monkeypatch.delenv("OO_SIM_MODEL", raising=False)
    monkeypatch.delenv("DEEPSEEK_BASE_URL", raising=False)
    monkeypatch.delenv("DEEPSEEK_MODEL", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))

    model = resolve_simulation_model()
    assert model.model == "deepseek-flash"
    assert "api.deepseek.com" in str(model._client.base_url)


def test_antigravity_plugin_bundle_manifest_and_skills() -> None:
    manifest = json.loads((PLUGIN_DIR / "plugin.json").read_text(encoding="utf-8"))
    assert manifest["name"] == "openontology"
    assert (PLUGIN_DIR / manifest["logo"]).is_file()

    mcp_cfg = json.loads((PLUGIN_DIR / "mcp_config.json").read_text(encoding="utf-8"))
    assert set(mcp_cfg["mcpServers"].keys()) == {"builder", "fde", "m0"}
    for key in ("builder", "fde", "m0"):
        assert mcp_cfg["mcpServers"][key]["args"] == ["-m", "openontology.mcp", key]

    for skill_name in ("oo-builder", "oo-fde", "oo-run", "oo-team", "oo-distill", "oo-m2"):
        skill_file = PLUGIN_DIR / "skills" / skill_name / "SKILL.md"
        assert skill_file.is_file(), f"Missing {skill_file}"
        text = skill_file.read_text(encoding="utf-8")
        assert f"name: {skill_name}" in text

    oo_m2_text = (PLUGIN_DIR / "skills" / "oo-m2" / "SKILL.md").read_text(encoding="utf-8")
    assert "test_architecture_boundaries.py" in oo_m2_text
    assert "m0_cards_app.html" in oo_m2_text and "dsh-openontology-m0" in oo_m2_text
    assert "严禁触碰" in oo_m2_text and "行业特判" in oo_m2_text

    oo_team_text = (PLUGIN_DIR / "skills" / "oo-team" / "SKILL.md").read_text(encoding="utf-8")
    assert "M2 平台工程师" in oo_team_text and "oo-m2" in oo_team_text
    assert "严禁" in oo_team_text and "混改 M2" in oo_team_text

    distill_wf = PLUGIN_DIR / "skills" / "oo-distill" / "scripts" / "distill_and_accept.py"
    assert distill_wf.is_file(), f"Missing workflow script {distill_wf}"
    wf_src = distill_wf.read_text(encoding="utf-8")
    # Verify valid Python syntax including top-level await used by run_workflow
    compile(wf_src, str(distill_wf), "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
    # Ratchet: with_budget must never receive a default-arg lambda (with_budget injects _BudgetScope into 1-arg callables)
    wf_tree = ast.parse(wf_src, type_comments=False)
    for node in ast.walk(wf_tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "with_budget":
            arg0 = node.args[0]
            assert not (isinstance(arg0, ast.Lambda) and len(arg0.args.args) > 0), (
                "with_budget callable must be 0-arg or explicitly accept scope, never default-arg lambda"
            )
    assert "SIGN_OFF" in wf_src and "PLATFORM_DEFECT_ESCALATION" in wf_src
    assert 'type_name="research"' in wf_src

    assert (PLUGIN_DIR / "rules" / "AGENTS.md").is_file()


def test_m2_ref_dropdown_options_choices_and_auto_id_without_modifying_m1(tmp_path: Path) -> None:
    facility_rt = "examples.facility.runtime.facility_runtime"
    srv = create_m0_mcp_server()
    try:
        sb = srv.call_tool(
            "open_session",
            {
                "runtime_module": facility_rt,
                "role": "DispatcherRole",
                "mode": "sandbox",
                "db_path": str(tmp_path / "sb.sqlite3"),
            },
        )
        assert sb["ok"] is True
        sid = sb["data"]["session_id"]

        # Register two AssetUnits
        assert srv.call_tool(
            "invoke_action",
            {
                "session_id": sid,
                "action": "register_asset_unit",
                "params": {"unit_code": "A-101", "building": "A栋", "tenant_name": "星辰咖啡"},
            },
        )["ok"] is True
        assert srv.call_tool(
            "invoke_action",
            {
                "session_id": sid,
                "action": "register_asset_unit",
                "params": {"unit_code": "B-202", "building": "B栋", "tenant_name": "蓝海书店"},
            },
        )["ok"] is True

        # Request editable form card for create_repair_ticket
        form_res = srv.call_tool(
            "dry_run_action",
            {"session_id": sid, "action": "create_repair_ticket", "params": {}, "form_only": True},
        )
        assert form_res["ok"] is True
        schema = form_res["data"]["input_schema"]
        props = schema["properties"]

        # M2 auto-inferred Ref dropdown options for unit_id
        assert props["unit_id"]["x-oo-ref-entity"] == "AssetUnit"
        opts = {o["value"]: o["label"] for o in props["unit_id"]["x-oo-options"]}
        assert "A-101" in opts and "星辰咖啡" in opts["A-101"]
        assert "B-202" in opts and "蓝海书店" in opts["B-202"]

        # M2 auto-inferred auto_id for ticket_id (optional in form!)
        assert props["ticket_id"]["x-oo-auto-generated"] is True
        assert "ticket_id" not in schema["required"]

        # M2 auto-inferred closed domain choices for priority
        assert props["priority"]["enum"] == ["low", "normal", "urgent"]

        # Dry-run WITHOUT ticket_id auto-generates T-001 and binds hashes consistently
        dry = srv.call_tool(
            "dry_run_action",
            {
                "session_id": sid,
                "action": "create_repair_ticket",
                "params": {"unit_id": "A-101", "description": "空调漏水", "priority": "urgent"},
            },
        )
        assert dry["ok"] is True
        dry_card = dry["data"]["card"]
        assert dry_card["payload"]["params"]["ticket_id"] == "T-001"
        commit_intent = next(i for i in dry_card["interactions"] if i["id"].startswith("commit_"))

        # Commit using exact dry_run params & double hashes succeeds cleanly
        committed = srv.call_tool("invoke_action", commit_intent["execution"]["params"])
        assert committed["ok"] is True
        assert committed["data"]["result"]["return_value"] == "T-001"

        # Second create WITHOUT ticket_id auto-generates T-002 (no collision)
        second = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid,
                "action": "create_repair_ticket",
                "params": {"unit_id": "B-202", "description": "灯管闪烁", "priority": "normal"},
            },
        )
        assert second["ok"] is True
        assert second["data"]["result"]["return_value"] == "T-002"
    finally:
        srv.session_manager.close_all()  # type: ignore[attr-defined]


def test_m2_explicit_field_auto_generate_primary_key_in_tx_add() -> None:
    from openontology import Actor, Entity, Ontology, TxContext, field
    from openontology.runtime import OntologyRuntime

    onto = Ontology("auto_id_demo")

    @onto.entity
    class Note(Entity):
        note_id: str = field(primary_key=True, auto_generate=True, id_prefix="NT")
        body: str

    @onto.action(roles=("admin",))
    def add_note(tx: TxContext, body: str) -> str:
        n = Note(note_id="", body=body)
        tx.add(n)
        return n.note_id

    rt = OntologyRuntime(onto)
    try:
        sdk = rt.osdk(Actor(actor_id="u1", role="admin"))
        r1 = sdk.actions.invoke("add_note", body="first")
        r2 = sdk.actions.invoke("add_note", body="second")
        assert r1.return_value == "NT-001"
        assert r2.return_value == "NT-002"
    finally:
        rt.close()


def test_m0_session_transparent_rehydration_across_server_restart(tmp_path: Path) -> None:
    store_file = tmp_path / "m0_sessions.json"
    facility_rt = "examples.facility.runtime.facility_runtime"

    # Server instance 1: open sandbox session, create data, then detach (simulating MCP server restart)
    srv1 = create_m0_mcp_server(session_store_path=store_file)
    opened = srv1.call_tool(
        "open_session",
        {
            "runtime_module": facility_rt,
            "role": "DispatcherRole",
            "mode": "sandbox",
            "db_path": str(tmp_path / "brain.sqlite3"),
        },
    )
    assert opened["ok"] is True
    sid = opened["data"]["session_id"]
    assert srv1.call_tool(
        "invoke_action",
        {
            "session_id": sid,
            "action": "register_asset_unit",
            "params": {"unit_code": "A-101", "building": "A栋", "tenant_name": "星辰咖啡"},
        },
    )["ok"] is True

    # Simulate MCP server restart (detach stops workers without deleting sandbox or store)
    srv1.session_manager.detach_all()  # type: ignore[attr-defined]

    # Server instance 2 (brand new process): clicking "返回工作台" with old session_id auto-rehydrates!
    srv2 = create_m0_mcp_server(session_store_path=store_file)
    try:
        listed = srv2.call_tool("list_active_sessions", {})
        assert listed["ok"] is True
        assert any(s["session_id"] == sid and s["ontology"] == "facility_repair" for s in listed["data"]["sessions"])

        hb = srv2.call_tool("get_role_handbook", {"session_id": sid})
        assert hb["ok"] is True
        assert hb["data"]["card"]["card_type"] == "role"

        # Persisted sandbox state survived restart!
        q = srv2.call_tool("query_objects", {"session_id": sid, "entity": "AssetUnit"})
        assert q["ok"] is True
        assert q["data"]["count"] == 1
        assert q["data"]["items"][0]["unit_code"] == "A-101"

        # Explicit close permanently removes session from store
        closed = srv2.call_tool("world_ops", {"session_id": sid, "op": "close"})
        assert closed["ok"] is True
        after = srv2.call_tool("get_role_handbook", {"session_id": sid})
        assert after["ok"] is False
        assert after["error"] == "SESSION_NOT_FOUND"
    finally:
        srv2.session_manager.close_all()  # type: ignore[attr-defined]


def test_r1_to_r10_general_m2_and_m0_card_enhancements(tmp_path: Path) -> None:
    """Ratchet GAN Round 1 Evaluator findings (R1-R10) as permanent M2+M0 regressions."""
    from examples._archive.retail_o2c.domain.retail_o2c_domain import retail

    # R1: M2 AST tracks `order = SalesOrder(...); tx.add(order)` & collapses ExportOrder PK inheritance
    hints = retail.infer_action_param_hints(retail.actions["create_order"])
    assert hints["order_id"]["auto_id"]["entity"] == "SalesOrder"
    assert "ref_entity" not in hints["order_id"]
    assert hints["customer_id"]["ref_entity"] == "CustomerProfile"
    assert "auto_id" not in hints["customer_id"]

    # R8: optional technical *_work_item_id marked advanced
    inv_hints = retail.infer_action_param_hints(retail.actions["issue_invoice"])
    assert inv_hints["sync_work_item_id"]["advanced"] is True
    assert inv_hints["crm_invoice_work_item_id"]["advanced"] is True

    # Live M0 verification on facility (R2 master-detail, R3 search/view_mode/facets, R4 ref_labels, R6/R7/R10)
    facility_rt = "examples.facility.runtime.facility_runtime"
    srv = create_m0_mcp_server(session_store_path=tmp_path / "r1_r10.json")
    try:
        sb = srv.call_tool(
            "open_session",
            {
                "runtime_module": facility_rt,
                "role": "DispatcherRole",
                "mode": "sandbox",
                "db_path": str(tmp_path / "fac.sqlite3"),
            },
        )
        assert sb["ok"] is True
        sid = sb["data"]["session_id"]

        assert srv.call_tool(
            "invoke_action",
            {
                "session_id": sid,
                "action": "register_asset_unit",
                "params": {"unit_code": "A-101", "building": "A栋", "tenant_name": "星辰咖啡"},
            },
        )["ok"] is True

        # R7: committed Service card attaches primary next-step link to the created RepairTicket
        created = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid,
                "action": "create_repair_ticket",
                "params": {"unit_id": "A-101", "description": "空调漏水", "priority": "urgent"},
            },
        )
        assert created["ok"] is True
        next_links = [
            i for i in created["data"]["card"]["interactions"]
            if i.get("execution", {}).get("tool") == "query_objects"
        ]
        assert next_links and next_links[0]["execution"]["params"]["entity"] == "RepairTicket"
        ticket_id = created["data"]["result"]["return_value"]

        # R1 friendly Chinese duplicate-key translation for raw SQLite IntegrityError
        from openontology.mcp._m0_worker import M0SessionWorker

        code, msg = M0SessionWorker._friendly_error(
            RuntimeError("(sqlite3.IntegrityError) UNIQUE constraint failed: sales_order.order_id")
        )
        assert code == "DUPLICATE_KEY"
        assert "已存在" in msg and "UNIQUE constraint" not in msg

        # Duplicate ticket_id is rejected cleanly without leaking SQLite stack traces
        dup = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid,
                "action": "create_repair_ticket",
                "params": {"ticket_id": ticket_id, "unit_id": "A-101", "description": "重复编号", "priority": "normal"},
            },
        )
        assert dup["ok"] is False
        dup_card = dup.get("card") or dup.get("data", {}).get("card")
        assert dup_card is not None
        assert "UNIQUE constraint" not in dup_card["payload"]["error"]["message"]

        # Dispatch ticket -> creates DispatchWorkOrder child
        dispatched = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid,
                "action": "RepairTicket.dispatch",
                "params": {"ticket_id": ticket_id, "technician_name": "王师傅"},
            },
        )
        assert dispatched["ok"] is True

        # R2: RepairTicket detail card automatically mounts reverse-Ref child table (DispatchWorkOrder)
        detail = srv.call_tool(
            "query_objects",
            {"session_id": sid, "entity": "RepairTicket", "where": {"ticket_id": ticket_id}},
        )
        assert detail["ok"] is True
        d_card = detail["data"]["card"]
        assert d_card["payload"]["view"] == "detail"
        rel = d_card["payload"].get("related_tables") or []
        assert any(t["entity_type"] == "DispatchWorkOrder" and t["count"] == 1 for t in rel)
        # R4: Ref field unit_id carries human-readable display_value
        unit_field = next(f for f in d_card["payload"]["fields"] if f["name"] == "unit_id")
        assert "星辰咖啡" in (unit_field.get("display_value") or "")

        # R3: view_mode='table' keeps table view even when count==1, includes filter_facets & ref_labels
        tbl = srv.call_tool(
            "query_objects",
            {"session_id": sid, "entity": "RepairTicket", "view_mode": "table"},
        )
        assert tbl["ok"] is True
        t_card = tbl["data"]["card"]
        assert t_card["payload"]["view"] == "table"
        assert "星辰咖啡" in t_card["payload"]["ref_labels"]["unit_id"]["A-101"]
        facet_fields = {f["field"] for f in t_card["payload"]["filter_facets"]}
        assert "status" in facet_fields and "priority" in facet_fields

        # R3: search works across resolved Ref display labels ("星辰咖啡")
        searched = srv.call_tool(
            "query_objects",
            {"session_id": sid, "entity": "RepairTicket", "search": "星辰咖啡", "view_mode": "table"},
        )
        assert searched["ok"] is True
        assert searched["data"]["count"] == 1
        assert searched["data"]["card"]["payload"]["view"] == "table"

        # R10: sandbox_simulate_complete returns clear Chinese next-step guidance
        wi_id = rel[0]["rows"][0]["item_id"]
        sim_done = srv.call_tool(
            "work_items",
            {"session_id": sid, "op": "sandbox_simulate_complete", "item_id": wi_id},
        )
        assert sim_done["ok"] is True
        assert "下一步" in (sim_done["data"]["card"]["payload"].get("notice") or "")
    finally:
        srv.session_manager.close_all()  # type: ignore[attr-defined]


def test_bidirectional_focus_sync_seq_and_get_workbench_focus(tmp_path: Path) -> None:
    """Verify server-side focus_seq tracking & app-only get_workbench_focus (Left -> Right sync)."""
    facility_rt = str(REPO_ROOT / "examples" / "facility" / "runtime" / "facility_runtime.py")
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "focus_sessions.json")
    try:
        tools_by_name = {t["name"]: t for t in srv.list_tools()}
        assert "get_workbench_focus" in tools_by_name
        assert tools_by_name["get_workbench_focus"]["_meta"]["ui"]["visibility"] == ["app"]

        opened = srv.call_tool(
            "open_session",
            {
                "runtime_module": facility_rt,
                "role": "DispatcherRole",
                "mode": "sandbox",
                "db_path": str(tmp_path / "focus_brain.sqlite3"),
            },
        )
        assert opened["ok"] is True
        sid = opened["data"]["session_id"]
        seq1 = opened["data"]["focus_seq"]
        assert seq1 >= 1

        # UI already holds seq1 -> get_workbench_focus returns unchanged=True
        same = srv.call_tool(
            "get_workbench_focus",
            {"session_id": sid, "since_seq": seq1, "current_card_id": opened["data"]["card"]["card_id"]},
        )
        assert same["ok"] is True
        assert same["data"]["unchanged"] is True

        # Left-side Agent creates an AssetUnit & queries it -> focus_seq advances!
        assert srv.call_tool(
            "invoke_action",
            {
                "session_id": sid,
                "action": "register_asset_unit",
                "params": {"unit_code": "B-202", "building": "B栋", "tenant_name": "清风书店"},
            },
        )["ok"] is True
        q = srv.call_tool("query_objects", {"session_id": sid, "entity": "AssetUnit", "where": {"unit_code": "B-202"}})
        assert q["ok"] is True
        seq2 = q["data"]["focus_seq"]
        assert seq2 > seq1
        q_card_id = q["data"]["card"]["card_id"]

        # Right-side UI polls with old seq1 -> receives new card immediately!
        updated = srv.call_tool(
            "get_workbench_focus",
            {"session_id": sid, "since_seq": seq1, "current_card_id": opened["data"]["card"]["card_id"]},
        )
        assert updated["ok"] is True
        assert updated["data"]["unchanged"] is False
        assert updated["data"]["focus_seq"] == seq2
        assert updated["data"]["card"]["card_id"] == q_card_id

        # Echo suppression: passing the already-rendered current_card_id returns unchanged=True
        echo = srv.call_tool(
            "get_workbench_focus",
            {"session_id": sid, "since_seq": 0, "current_card_id": q_card_id},
        )
        assert echo["ok"] is True
        assert echo["data"]["unchanged"] is True
    finally:
        srv.session_manager.close_all()  # type: ignore[attr-defined]


def test_cross_worker_live_clock_monotonic_sync_and_generic_timestamp_diff_hash(tmp_path: Path) -> None:
    """Ratchet: sibling live workers sharing one SQLite DB must sync wall-clock monotonically without breaking TOCTOU."""
    from datetime import datetime, timedelta, timezone
    from typing import ClassVar

    from openontology.dsl import Entity, EntityDiff, Ontology, WorkItem, compute_diff_hash, field
    from openontology.runtime.engine import OntologyRuntime

    onto = Ontology("clock_sync_demo", description="跨进程时钟同步测试")

    @onto.entity
    class CustomCase(Entity):
        __state_labels__: ClassVar[dict[str, str]] = {"OPEN": "自定义开启态", "DONE": "已完成"}
        case_id: str = field(primary_key=True)
        status: str = field(default="OPEN")

    @onto.entity
    class ReviewWorkItem(WorkItem):
        pass

    # 1. WorkItem base & subclasses inherit Chinese __state_labels__ and never collide with unrelated OPEN
    assert WorkItem.__oo_state_labels__["OPEN"] == "待处理"
    assert ReviewWorkItem.__oo_state_labels__["OPEN"] == "待处理"
    assert ReviewWorkItem.__oo_state_labels__["COMPLETED"] == "已完成"

    # 2. Cross-runtime shared SQLite watermark prevents worker A from travelling backwards behind worker B
    db_url = f"sqlite:///{tmp_path / 'shared_clock.sqlite3'}"
    t0 = datetime(2026, 6, 1, 10, 0, 0, tzinfo=timezone.utc)
    t1 = t0 + timedelta(minutes=5)
    t2 = t0 + timedelta(minutes=12)

    rt_a = OntologyRuntime(onto, db_url=db_url, auto_dispatch=False)
    rt_a.clock.now = t0
    rt_b = OntologyRuntime(onto, db_url=db_url, auto_dispatch=False)
    rt_b.clock.now = t1

    # Worker B advances and persists watermark to T2
    rt_b.clock.sync_wall_clock(now=t2, persist=True)
    assert rt_b.clock.now == t2

    # Worker A dry-run (persist=False) catches up to persisted T2 even if passed an older wall clock T1
    rt_a.clock.sync_wall_clock(now=t1, persist=False)
    assert rt_a.clock.now == t2

    # Worker A commit (persist=True) stays >= T2 and advances when wall clock moves to T2 + 10s
    t3 = t2 + timedelta(seconds=10)
    rt_a.clock.sync_wall_clock(now=t3, persist=True)
    assert rt_a.clock.now == t3

    # 3. Generic *_at ISO timestamps auto-stamped between dry_run and commit do not false-trip diff_hash
    d1 = [
        EntityDiff(
            entity_type="Payment",
            entity_id="P-1",
            op="UPDATE",
            before={"status": "PENDING", "disbursed_at": None},
            after={"status": "PAID", "disbursed_at": t2.isoformat()},
        )
    ]
    d2 = [
        EntityDiff(
            entity_type="Payment",
            entity_id="P-1",
            op="UPDATE",
            before={"status": "PENDING", "disbursed_at": None},
            after={"status": "PAID", "disbursed_at": t3.isoformat()},
        )
    ]
    assert compute_diff_hash(d1) == compute_diff_hash(d2)
    # Concurrent drift on before state MUST still flip the TOCTOU hash!
    d3 = [
        EntityDiff(
            entity_type="Payment",
            entity_id="P-1",
            op="UPDATE",
            before={"status": "CANCELLED", "disbursed_at": None},
            after={"status": "PAID", "disbursed_at": t3.isoformat()},
        )
    ]
    assert compute_diff_hash(d1) != compute_diff_hash(d3)


def test_cn_authorities_m0_platform_ratchets(tmp_path: Path) -> None:
    """Ratchet all shared M0 platform fixes surfaced by cn_aic_samr / cn_tax_authority / cn_clearing_settlement."""
    from openontology.mcp._m0_worker import M0SessionWorker
    from openontology.mcp.cards import _clean_actor_label

    # 1. _clean_actor_label strips agent_ext: cleanly
    assert _clean_actor_label("agent_ext:TaxpayerTerminal", "", {"TaxpayerTerminal": "纳税人终端"}) == "纳税人终端"

    # 2. _is_person_name_key never hijacks business text fields like enterprise_name / legal_rep_name
    assert M0SessionWorker._is_person_name_key("technician_name") is True
    assert M0SessionWorker._is_person_name_key("assignee_name") is True
    assert M0SessionWorker._is_person_name_key("enterprise_name") is False
    assert M0SessionWorker._is_person_name_key("legal_rep_name") is False
    assert M0SessionWorker._is_person_name_key("taxpayer_name") is False

    # 3. Human public portal hides B2B federation protocol providers (sspec.implements) when dedicated PublicPortal exists
    clearing_rt = str(REPO_ROOT / "examples" / "cn_clearing_settlement" / "runtime" / "cn_clearing_settlement_runtime.py")
    srv = create_m0_mcp_server()
    try:
        pub = srv.call_tool(
            "open_session",
            {"runtime_module": clearing_rt, "surface": "public", "db_path": str(tmp_path / "clr.sqlite3")},
        )
        assert pub["ok"] is True
        pub_card = pub["data"]["card"]["payload"]
        ro_svcs = {op["service"] for op in pub_card["shortcuts"]["readonly_ops"]}
        wr_names = {op["name"] for op in pub_card["shortcuts"]["write_ops"]}
        assert "PublicClearingPortal" in ro_svcs
        assert "StdClearingHouseService" not in ro_svcs
        assert not any(n.startswith("StdClearingHouseService.") for n in wr_names)
    finally:
        srv.session_manager.close_all()  # type: ignore[attr-defined]

    # 4. friendly_error never corrupts decimals/percents/single-letter grades when substituting state labels
    from openontology.mcp._m0_worker_helpers import friendly_error

    _, msg = friendly_error(
        ValueError("已开红票 0.00 元，税率 0%，不合法税率 0.17，禁止恢复 A/B 级（当前状态 SUSPENDED）"),
        state_labels={"0": "0%", "0.00": "0%", "A": "A级优秀", "B": "B级良好", "SUSPENDED": "已暂停"},
    )
    assert "0.00 元" in msg and "0%" in msg and "0%%" not in msg and "0.17" in msg and "A/B 级" in msg and "已暂停" in msg


def test_rls_labels_majority_vote_and_steady_states_excluded_from_pending_summary(tmp_path: Path) -> None:
    """Platform ratchets from erp_s4_unified R1 escalation:
    1. RLS tag labels use majority-vote over entity RLS field descriptions instead of leaking raw English keys
       when composed ontologies have minor description wording differences.
    2. Completed steady states (POSTED/CLEARED/MO_SETTLED) do not clutter Role pending_summary yellow alerts.
    """
    mod_file = tmp_path / "rls_steady_demo.py"
    mod_file.write_text(
        '''from __future__ import annotations
from typing import ClassVar
from openontology import Actor, Entity, Ontology, Role, Service, TxContext, field, op, sop
from openontology.runtime import OntologyRuntime

onto = Ontology("rls_steady_demo", description="多实体RLS中文标签与稳态待办测试")

@onto.entity(kind="document")
class VoucherA(Entity):
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "DRAFT": ("POSTED",),
        "POSTED": ("REVERSED",),
        "REVERSED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {"DRAFT": "草稿", "POSTED": "已过账", "REVERSED": "已冲销"}
    id: str = field(primary_key=True, auto_generate=True, id_prefix="VA-")
    ssc_group: str = field(default="SSC-HQ", rls_tag=True, description="所属共享财务中心")
    status: str = field(default="DRAFT")

@onto.entity(kind="document")
class VoucherB(Entity):
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "OPEN": ("CLEARED",),
        "CLEARED": ("CLOSED",),
        "CLOSED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {"OPEN": "待核销", "CLEARED": "已清账", "CLOSED": "已关单"}
    id: str = field(primary_key=True, auto_generate=True, id_prefix="VB-")
    ssc_group: str = field(default="SSC-HQ", rls_tag=True, description="所属共享财务中心")
    status: str = field(default="OPEN")

@onto.entity(kind="document")
class VoucherC(Entity):
    id: str = field(primary_key=True, auto_generate=True, id_prefix="VC-")
    ssc_group: str = field(default="SSC-HQ", rls_tag=True, description="共享中心")

@onto.service
class DemoSvc(Service):
    @op(readonly=False, roles=("AccountantRole", "admin"))
    def seed(self, tx: TxContext) -> dict:
        tx.add(VoucherA(id=tx.generate_id(VoucherA), ssc_group="SSC-HQ", status="POSTED"))
        tx.add(VoucherB(id=tx.generate_id(VoucherB), ssc_group="SSC-HQ", status="CLEARED"))
        tx.add(VoucherB(id=tx.generate_id(VoucherB), ssc_group="SSC-HQ", status="OPEN"))
        tx.add(VoucherC(id=tx.generate_id(VoucherC), ssc_group="SSC-HQ"))
        return {"ok": True}

@onto.role
class AccountantRole(Role):
    allowed_actions: ClassVar[tuple[str, ...]] = ("DemoSvc.seed",)
    @sop(trigger="财务经办操作指引")
    def guide(self) -> str:
        """核对过账凭证并及时处理待核销单据。"""
        return "处理财务单据"

def build_runtime(brain_db_url: str = "sqlite:///:memory:", *, db_url: str | None = None, **_kw):
    rt = OntologyRuntime(onto, db_url=db_url or brain_db_url, auto_dispatch=False)
    rt.bind_human_role(AccountantRole)
    rt.osdk(Actor(actor_id="seed", role="admin", unmasked=True)).services.invoke(DemoSvc, "seed")
    return rt
''',
        encoding="utf-8",
    )
    srv = create_m0_mcp_server(allow_admin=False, switcher_mode="directory")
    try:
        opened = srv.call_tool(
            "open_session",
            {
                "runtime_module": str(mod_file),
                "role": "AccountantRole",
                "actor_id": "human:acc_1",
                "rls_tags": {"ssc_group": "SSC-HQ"},
                "mode": "live",
                "db_path": str(tmp_path / "brain.sqlite3"),
            },
        )
        assert opened["ok"] is True, opened
        sid = opened["data"]["session_id"]
        hb = srv.call_tool("get_role_handbook", {"session_id": sid})
        assert hb["ok"] is True, hb
        card = hb["data"]["card"]
        assert card["actor"]["rls_labels"].get("ssc_group") == "所属共享财务中心"
        pending = card["payload"].get("pending_summary") or []
        statuses = {(p["entity"], p["status"]) for p in pending}
        assert ("VoucherB", "OPEN") in statuses
        assert ("VoucherA", "POSTED") not in statuses
        assert ("VoucherB", "CLEARED") not in statuses
    finally:
        srv.session_manager.close_all()


def test_r6_m2_reset_sandbox_live_guard_no_run_id_and_workbench_layout(tmp_path: Path) -> None:
    """Verify world_ops(op='reset_sandbox') sandbox-only reset, hidden run_id subtitle & workbench host layout."""
    from openontology.mcp.workbench_harness import WORKBENCH_HOST_HTML

    # Workbench host widens layout, collapses chat sync log by default, and clears stale messages on scenario switch
    assert "min(1680px, 98vw)" in WORKBENCH_HOST_HTML
    assert '<details class="chat-log"' in WORKBENCH_HOST_HTML
    assert "function resetChatLog()" in WORKBENCH_HOST_HTML

    facility_rt = str(REPO_ROOT / "examples" / "facility" / "runtime" / "facility_runtime.py")
    live_db = tmp_path / "fac_live.sqlite3"
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "r6_sessions.json")
    try:
        # 1. Open live session and seed 1 baseline unit
        live_res = srv.call_tool(
            "open_session",
            {
                "runtime_module": facility_rt,
                "role": "DispatcherRole",
                "mode": "live",
                "db_path": str(live_db),
            },
        )
        assert live_res["ok"] is True
        live_sid = live_res["data"]["session_id"]

        reg_live = srv.call_tool(
            "invoke_action",
            {
                "session_id": live_sid,
                "action": "register_asset_unit",
                "params": {"unit_code": "LIVE-01", "building": "主楼", "tenant_name": "正式租户"},
            },
        )
        assert reg_live["ok"] is True
        # Committed service card subtitle must NOT expose engineering run_xxx IDs to business users
        assert "流水号" not in (reg_live["data"]["card"].get("subtitle") or "")

        # Live session MUST reject reset_sandbox with RESET_SANDBOX_FORBIDDEN_IN_LIVE
        bad_reset = srv.call_tool("world_ops", {"session_id": live_sid, "op": "reset_sandbox"})
        assert bad_reset["ok"] is False
        assert bad_reset["error"] == "RESET_SANDBOX_FORBIDDEN_IN_LIVE"

        # 2. Open sandbox session + sibling mailbox sharing sandbox_dir
        sb_res = srv.call_tool(
            "open_session",
            {
                "runtime_module": facility_rt,
                "role": "DispatcherRole",
                "mode": "sandbox",
                "db_path": str(live_db),
            },
        )
        assert sb_res["ok"] is True
        sb_sid = sb_res["data"]["session_id"]

        mb_res = srv.call_tool(
            "open_session",
            {
                "runtime_module": facility_rt,
                "surface": "mailbox",
                "role": "FieldTechnicianOrgan",
                "actor_id": "organ:tech_wang",
                "mode": "sandbox",
                "db_path": str(live_db),
                "sandbox_peer_session_id": sb_sid,
            },
        )
        assert mb_res["ok"] is True
        mb_sid = mb_res["data"]["session_id"]

        # Mutate sandbox by adding a temporary sandbox-only unit
        reg_sb = srv.call_tool(
            "invoke_action",
            {
                "session_id": sb_sid,
                "action": "register_asset_unit",
                "params": {"unit_code": "SB-TEMP-99", "building": "演练楼", "tenant_name": "临时演练户"},
            },
        )
        assert reg_sb["ok"] is True
        q_before = srv.call_tool("query_objects", {"session_id": sb_sid, "entity": "AssetUnit", "view_mode": "table"})
        codes_before = {r["unit_code"] for r in q_before["data"]["items"]}
        assert {"LIVE-01", "SB-TEMP-99"}.issubset(codes_before)

        # 3. Reset sandbox -> reverts sandbox DB to clean live snapshot, keeps sibling mailbox alive, live untouched
        reset_res = srv.call_tool("world_ops", {"session_id": sb_sid, "op": "reset_sandbox", "ui_initiated": True})
        assert reset_res["ok"] is True, reset_res
        assert reset_res["data"]["reset"] is True
        assert reset_res["data"]["peers_reset"] == 2
        assert reset_res["data"]["card"]["card_type"] == "role"

        q_after = srv.call_tool("query_objects", {"session_id": sb_sid, "entity": "AssetUnit", "view_mode": "table"})
        codes_after = {r["unit_code"] for r in q_after["data"]["items"]}
        assert "LIVE-01" in codes_after
        assert "SB-TEMP-99" not in codes_after

        # Sibling sandbox mailbox still responds cleanly after shared sandbox reset
        mb_inbox = srv.call_tool("work_items", {"session_id": mb_sid, "op": "inbox"})
        assert mb_inbox["ok"] is True
    finally:
        srv.session_manager.close_all()


def test_r7_m2_ref_option_state_labels_master_pending_filter_and_standalone_debug_gate(tmp_path: Path) -> None:
    """Verify Ref dropdown options surface __state_labels__ unless ref_where locks status,
    master catalog operational states are excluded from pending_summary alerts, and standalone
    workbench hides chat-sync noise unless ?debug=1.
    """
    from openontology.mcp.workbench_harness import WORKBENCH_HOST_HTML

    assert "IS_DEBUG" in WORKBENCH_HOST_HTML
    assert 'hostCapabilities: IS_DEBUG ? { serverTools: {}, message: {} } : { serverTools: {} }' in WORKBENCH_HOST_HTML

    mod_file = tmp_path / "catalog_rt.py"
    mod_file.write_text(
        '''from __future__ import annotations
from decimal import Decimal
from typing import Annotated, ClassVar
from openontology import Actor, Entity, Ontology, Ref, Role, Service, TxContext, field, op, sop
from openontology.runtime import OntologyRuntime

onto = Ontology("catalog_p2_demo", description="商品与订单门店测试")

@onto.entity(kind="master")
class MenuSku(Entity):
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "ON_SALE": ("SOLD_OUT",),
        "SOLD_OUT": ("ON_SALE",),
    }
    __state_labels__: ClassVar[dict[str, str]] = {"ON_SALE": "在售", "SOLD_OUT": "暂售罄"}
    sku_id: str = field(primary_key=True)
    name: str = field(description="饮品名称")
    price: Decimal = field(default=Decimal("28.00"), description="单价")
    status: str = field(default="ON_SALE")

@onto.service
class MenuSvc(Service):
    @op(readonly=False, roles=("ClerkRole", "admin"))
    def toggle_sku(
        self,
        tx: TxContext,
        sku_id: Annotated[Ref[MenuSku], field(description="饮品")],
        sale_sku_id: Annotated[Ref.where(MenuSku, status="ON_SALE"), field(description="仅在售饮品")] | None = None,
    ) -> dict:
        s = tx.require(MenuSku, sku_id)
        s.status = "SOLD_OUT" if s.status == "ON_SALE" else "ON_SALE"
        return {"sku_id": s.sku_id, "status": s.status}

    @op(readonly=False, roles=("admin",))
    def seed(self, tx: TxContext) -> dict:
        tx.add(MenuSku(sku_id="MENU-001", name="桂花拿铁", price=Decimal("32.00"), status="ON_SALE"))
        tx.add(MenuSku(sku_id="MENU-002", name="生椰美式", price=Decimal("26.00"), status="SOLD_OUT"))
        return {"ok": True}

@onto.role
class ClerkRole(Role):
    allowed_actions: ClassVar[tuple[str, ...]] = ("MenuSvc.toggle_sku",)
    @sop(trigger="门市作业")
    def guide(self) -> str:
        """按需上下架饮品。"""
        return "按需操作"

def build_runtime(brain_db_url: str = "sqlite:///:memory:", *, db_url: str | None = None, **_kw):
    rt = OntologyRuntime(onto, db_url=db_url or brain_db_url, auto_dispatch=False)
    rt.bind_human_role(ClerkRole)
    rt.osdk(Actor(actor_id="seed", role="admin", unmasked=True)).services.invoke(MenuSvc, "seed")
    return rt
''',
        encoding="utf-8",
    )
    srv = create_m0_mcp_server(allow_admin=False)
    try:
        opened = srv.call_tool(
            "open_session",
            {
                "runtime_module": str(mod_file),
                "role": "ClerkRole",
                "mode": "live",
                "db_path": str(tmp_path / "cat.sqlite3"),
            },
        )
        assert opened["ok"] is True, opened
        sid = opened["data"]["session_id"]

        # Master-data MenuSku ON_SALE / SOLD_OUT must NOT pollute pending_summary alerts
        hb = srv.call_tool("get_role_handbook", {"session_id": sid})
        assert hb["ok"] is True
        pending = hb["data"]["card"]["payload"].get("pending_summary") or []
        assert not any(p["entity"] == "MenuSku" for p in pending), f"Unexpected master pending alert: {pending}"

        # Unfiltered Ref[MenuSku] surfaces [在售] & [暂售罄]; single-status Ref.where(status="ON_SALE") omits redundant tag
        form = srv.call_tool(
            "dry_run_action",
            {"session_id": sid, "action": "MenuSvc.toggle_sku", "params": {}, "form_only": True},
        )
        assert form["ok"] is True
        props = form["data"]["card"]["payload"]["input_schema"]["properties"]
        all_opts = {o["value"]: o["label"] for o in props["sku_id"]["x-oo-options"]}
        assert "[在售]" in all_opts["MENU-001"], all_opts
        assert "[暂售罄]" in all_opts["MENU-002"], all_opts
        sale_opts = {o["value"]: o["label"] for o in props["sale_sku_id"]["x-oo-options"]}
        assert list(sale_opts.keys()) == ["MENU-001"]
        assert "[在售]" not in sale_opts["MENU-001"], sale_opts
    finally:
        srv.session_manager.close_all()
