"""Tests for the generic M2 M0 4-Card browser workbench launcher (`openontology.mcp.workbench_harness`)."""

from __future__ import annotations

import json
import threading
import urllib.request
from pathlib import Path

import pytest

from openontology.mcp.workbench_harness import build_workbench_server

REPO_ROOT = Path(__file__).resolve().parents[1]
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _get(url: str) -> tuple[int, str]:
    with _NO_PROXY_OPENER.open(url, timeout=10) as resp:
        return resp.status, resp.read().decode("utf-8")


def _post_json(url: str, payload: dict, *, csrf_token: str = "") -> dict:
    headers = {"Content-Type": "application/json"}
    if csrf_token:
        headers["X-OO-CSRF-Token"] = csrf_token
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with _NO_PROXY_OPENER.open(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def test_workbench_harness_auto_discovers_roles_mailbox_sandbox_and_serves_rpc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OO_JSHERP_MODE", "fake")
    rt_path = str(REPO_ROOT / "examples" / "erp_procurement" / "runtime" / "jsherp_runtime.py")
    httpd, srv, scenarios, db_path, sync_rep = build_workbench_server(
        rt_path,
        port=0,
        db_path=tmp_path / "wb_erp.sqlite3",
        run_sync=True,
    )
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        port = httpd.server_address[1]
        base = f"http://127.0.0.1:{port}"

        assert sync_rep is not None and sync_rep.get("skus_synced", 0) > 0
        assert db_path.exists()
        assert "role_BuyerRole" in scenarios
        assert "role_ProcurementAdminRole" in scenarios
        assert "mailbox_ApprovalMailboxOrgan" in scenarios
        assert any(k.startswith("sandbox_") for k in scenarios)
        # Registered human actor names from ActorDirectory appear on tab labels
        assert "林采购" in scenarios["role_BuyerRole"]["label"]
        assert "王总监" in scenarios["mailbox_ApprovalMailboxOrgan"]["label"]

        code_h, body_h = _get(f"{base}/health")
        assert code_h == 200 and json.loads(body_h)["ok"] is True

        code_i, body_i = _get(f"{base}/")
        assert code_i == 200 and "业务工作台" in body_i and "林采购" in body_i and "hideSessionBar: false" in body_i

        code_a, body_a = _get(f"{base}/app.html")
        assert code_a == 200 and "OpenOntology M0" in body_a

        # Real JSON-RPC tools/call round-trip via /rpc (with per-instance CSRF token)
        sid = scenarios["role_BuyerRole"]["session_id"]
        rpc_resp = _post_json(
            f"{base}/rpc",
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "open_m0_workbench", "arguments": {"session_id": sid}},
            },
            csrf_token=getattr(httpd, "csrf_token", ""),
        )
        assert "result" in rpc_resp and not rpc_resp.get("error")
        structured = rpc_resp["result"]["structuredContent"]
        assert structured["ok"] is True
        assert structured["data"]["card"]["card_type"] == "role"
    finally:
        httpd.shutdown()
        httpd.server_close()
        srv.session_manager.close_all()


def test_workbench_harness_works_on_facility_with_public_portal_and_mailbox(tmp_path: Path) -> None:
    rt_path = str(REPO_ROOT / "examples" / "facility" / "runtime" / "facility_runtime.py")
    httpd, srv, scenarios, _db_path, _sync = build_workbench_server(
        rt_path,
        port=0,
        db_path=tmp_path / "wb_facility.sqlite3",
        run_sync=False,
    )
    try:
        assert any(k.startswith("role_") for k in scenarios)
        assert any(k.startswith("mailbox_") for k in scenarios)
        assert "sandbox_DispatcherRole" in scenarios
        assert "sandbox_mailbox_FieldTechnicianOrgan" in scenarios

        # Verify shared-DB sandbox rehearsal (dispatch in sandbox Role -> visible in sandbox Mailbox; live DB untouched!)
        sb_role_sid = scenarios["sandbox_DispatcherRole"]["session_id"]
        sb_mb_sid = scenarios["sandbox_mailbox_FieldTechnicianOrgan"]["session_id"]
        live_role_sid = scenarios["role_DispatcherRole"]["session_id"]

        # 1. Choice labels on form schema (Item 2: propagates Entity field choice_labels to x-oo-choice-labels)
        form_res = srv.call_tool(
            "dry_run_action",
            {"session_id": sb_role_sid, "action": "register_asset_unit", "params": {}, "form_only": True},
        )
        u_schema = form_res["data"]["card"]["payload"]["input_schema"]["properties"]["unit_type"]
        if u_schema.get("x-oo-choice-labels"):
            assert u_schema["x-oo-choice-labels"].get("shop") == "商铺"

        # 2. Register unit + create & dispatch ticket in sandbox Role -> sandbox Mailbox sees it!
        r_u = srv.call_tool("invoke_action", {"session_id": sb_role_sid, "action": "register_asset_unit", "params": {"unit_code": "A-101", "building": "A栋", "tenant_name": "星辰咖啡", "unit_type": "shop"}})
        assert r_u["ok"] is True, r_u
        r_t = srv.call_tool("invoke_action", {"session_id": sb_role_sid, "action": "create_repair_ticket", "params": {"ticket_id": "T-SB-1", "unit_id": "A-101", "description": "冷气不制冷", "priority": "urgent"}})
        assert r_t["ok"] is True, r_t
        r_d = srv.call_tool("invoke_action", {"session_id": sb_role_sid, "action": "RepairTicket.dispatch", "params": {"ticket_id": "T-SB-1", "technician_name": "刘师傅"}})
        assert r_d["ok"] is True, r_d

        mb_inbox = srv.call_tool("work_items", {"session_id": sb_mb_sid, "op": "inbox"})
        mb_items = mb_inbox["data"]["card"]["payload"]["inbox"]["items"]
        assert len(mb_items) == 1
        wi_1 = mb_items[0]["item_id"]

        # Live DB remains completely isolated (0 tickets in live session!)
        live_q = srv.call_tool("query_objects", {"session_id": live_role_sid, "entity": "RepairTicket", "where": {}})
        assert live_q["data"]["count"] == 0

        # 3. Reject WI-1 -> ticket detail shows REJECTED receipt; then dispatch/reassign newer WI-2 -> stale REJECTED banner clears!
        srv.call_tool("work_items", {"session_id": sb_mb_sid, "op": "reject", "item_id": wi_1, "reason": "缺少配件"})
        q_rej = srv.call_tool("query_objects", {"session_id": sb_role_sid, "entity": "RepairTicket", "where": {"ticket_id": "T-SB-1"}})
        detail_rej = q_rej["data"]["card"]["payload"]
        assert any(r["item_id"] == wi_1 and r["status"] == "REJECTED" for r in detail_rej.get("work_item_receipts", []))

        # Check reassign or direct re-dispatch (unclaimed rejection auto-reverts ticket to 'open')
        reassign_act = next((a for a in detail_rej.get("available_actions", []) if a["action"].endswith(".reassign")), None)
        if reassign_act is not None:
            assert "technician_name" not in (reassign_act.get("suggested_params") or {})
            assert reassign_act["input_schema"]["properties"]["technician_name"].get("x-oo-current-value") == "刘师傅"
            r_ra = srv.call_tool("invoke_action", {"session_id": sb_role_sid, "action": "RepairTicket.reassign", "params": {"ticket_id": "T-SB-1", "technician_name": "王师傅", "reason": "原师傅缺配件改派"}})
            assert r_ra["ok"] is True, r_ra
        else:
            cur_st = (detail_rej.get("fsm") or {}).get("current")
            if cur_st != "open":
                r_rt = srv.call_tool("invoke_action", {"session_id": sb_role_sid, "action": "RepairTicket.return_to_open", "params": {"ticket_id": "T-SB-1", "reason": "改派"}})
                assert r_rt["ok"] is True, r_rt
            r_d2 = srv.call_tool("invoke_action", {"session_id": sb_role_sid, "action": "RepairTicket.dispatch", "params": {"ticket_id": "T-SB-1", "technician_name": "王师傅"}})
            assert r_d2["ok"] is True, r_d2

        q_after = srv.call_tool("query_objects", {"session_id": sb_role_sid, "entity": "RepairTicket", "where": {"ticket_id": "T-SB-1"}})
        detail_after = q_after["data"]["card"]["payload"]
        assert not any(r["status"] == "REJECTED" for r in detail_after.get("work_item_receipts", []))
        # Verify reassign on dispatched ticket uses x-oo-current-value instead of prefilling old technician_name
        reassign_after = next((a for a in detail_after.get("available_actions", []) if a["action"].endswith(".reassign")), None)
        if reassign_after is not None:
            assert "technician_name" not in (reassign_after.get("suggested_params") or {})
            assert reassign_after["input_schema"]["properties"]["technician_name"].get("x-oo-current-value") == "王师傅"

        # 4. Complete WI-2 in sandbox Mailbox -> ticket enters resolved -> Role homepage pending_summary MUST include resolved (Item 1)!
        mb_inbox2 = srv.call_tool("work_items", {"session_id": sb_mb_sid, "op": "inbox"})
        wi_2 = mb_inbox2["data"]["card"]["payload"]["inbox"]["items"][0]["item_id"]
        r_st = srv.call_tool("work_items", {"session_id": sb_mb_sid, "op": "start", "item_id": wi_2})
        assert r_st["ok"] is True, r_st
        r_cp = srv.call_tool(
            "work_items",
            {
                "session_id": sb_mb_sid,
                "op": "complete",
                "item_id": wi_2,
                "resolution": "已加氟试机正常",
                "result_payload": {"technician_note": "已加氟试机正常"},
            },
        )
        assert r_cp["ok"] is True, r_cp

        hb = srv.call_tool("get_role_handbook", {"session_id": sb_role_sid})
        pending = hb["data"]["card"]["payload"].get("pending_summary") or []
        assert any(p.get("entity") == "RepairTicket" and p.get("status") == "resolved" and p.get("count", 0) >= 1 for p in pending), pending
    finally:
        httpd.server_close()
        srv.session_manager.close_all()


def test_infer_action_param_hints_propagates_entity_choice_labels() -> None:
    from openontology.dsl import Entity, Ontology, TxContext, field

    onto = Ontology("choice_lbl_demo", description="枚举中文标签测试")

    @onto.entity
    class Unit(Entity):
        """资产单元"""
        code: str = field(primary_key=True, description="编号")
        unit_type: str = field(
            default="shop",
            choices=("shop", "equipment"),
            choice_labels={"shop": "商铺", "equipment": "设备"},
            description="单元类型",
        )

    @onto.action(description="登记单元")
    def create_unit(tx: TxContext, code: str, unit_type: str = "shop") -> str:
        tx.add(Unit(code=code, unit_type=unit_type))
        return code

    hints = onto.infer_action_param_hints(onto.actions["create_unit"])
    assert hints["unit_type"]["choices"] == ["shop", "equipment"]
    assert hints["unit_type"]["choice_labels"] == {"shop": "商铺", "equipment": "设备"}


def test_society_only_harness_escapes_mailbox_without_breaking_card_seal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In --society-only mode, entering a sealed Organ Mailbox must NOT deadlock the operator:
    1) Outer topbar exposes '🌐 虚拟社会总控台' (IS_SOCIETY_ONLY=true);
    2) Reloading workbench while focused on mailbox still returns sealed mailbox card (society=None);
    3) Calling world_ops(op='society_overview') WITH the mailbox session_id is hard-blocked (SURFACE_PRIVILEGE_FORBIDDEN);
    4) Outer harness calling session-less world_ops(op='society_overview') succeeds cleanly and escapes back to society overview.
    """
    monkeypatch.delenv("OO_FEDERATION_RELAY_DB", raising=False)
    monkeypatch.delenv("OO_FEDERATION_RELAY_MODE", raising=False)
    rt_path = str((REPO_ROOT / "examples" / "facility" / "runtime" / "facility_runtime.py").resolve())
    httpd, srv, scenarios, _db_path, _sync = build_workbench_server(
        None,
        port=0,
        society_dir=tmp_path / "soc_only",
    )
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        port = httpd.server_address[1]
        base = f"http://127.0.0.1:{port}"
        tok = getattr(httpd, "csrf_token", "")
        assert scenarios == {}

        # 1. Outer host HTML exposes IS_SOCIETY_ONLY=true and dedicated topbar escape button
        code_i, body_i = _get(f"{base}/")
        assert code_i == 200
        assert "const IS_SOCIETY_ONLY = true;" in body_i
        assert "data-oo-harness-society-home" in body_i
        assert "🌐 虚拟社会总控台" in body_i

        # 2. Open an internal role + then switch into an Organ Mailbox (mimicking live demo flow)
        db_file = str((tmp_path / "soc_only" / "fac.sqlite3").resolve())
        r_role = _post_json(
            f"{base}/rpc",
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "open_session",
                    "arguments": {
                        "runtime_module": rt_path,
                        "db_path": db_file,
                        "surface": "role",
                        "role": "DispatcherRole",
                        "actor_id": "human:dispatcher_01",
                        "mode": "live",
                        "emit_cards": True,
                    },
                },
            },
            csrf_token=tok,
        )
        assert r_role["result"]["structuredContent"]["ok"] is True

        r_mb = _post_json(
            f"{base}/rpc",
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "open_session",
                    "arguments": {
                        "runtime_module": rt_path,
                        "db_path": db_file,
                        "surface": "mailbox",
                        "role": "FieldTechnicianOrgan",
                        "actor_id": "organ:field_tech_01",
                        "mode": "live",
                        "emit_cards": True,
                    },
                },
            },
            csrf_token=tok,
        )
        mb_sc = r_mb["result"]["structuredContent"]
        assert mb_sc["ok"] is True, mb_sc
        mb_sid = mb_sc["data"]["session_id"]

        # 3. F5 reload (open_m0_workbench with {}) preserves sealed mailbox card (society=None!)
        r_reload = _post_json(
            f"{base}/rpc",
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "open_m0_workbench", "arguments": {}}},
            csrf_token=tok,
        )
        reload_data = r_reload["result"]["structuredContent"]["data"]
        assert reload_data["active_session_id"] == mb_sid
        assert reload_data["card"]["card_type"] == "mailbox"
        assert reload_data.get("society") is None, "Sealed mailbox card MUST keep society=None"

        # 4. Defense-in-depth: mailbox session_id calling society_overview is strictly blocked
        r_esc = _post_json(
            f"{base}/rpc",
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "world_ops", "arguments": {"session_id": mb_sid, "op": "society_overview"}},
            },
            csrf_token=tok,
        )
        esc_sc = r_esc["result"]["structuredContent"]
        assert esc_sc["ok"] is False and esc_sc.get("error") == "SURFACE_PRIVILEGE_FORBIDDEN", esc_sc

        # 5. Outer --society-only topbar button calls session-less world_ops(op='society_overview') -> escapes cleanly!
        r_home = _post_json(
            f"{base}/rpc",
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "world_ops", "arguments": {"op": "society_overview"}},
            },
            csrf_token=tok,
        )
        home_sc = r_home["result"]["structuredContent"]
        assert home_sc["ok"] is True, home_sc
        assert "society" in home_sc["data"] and isinstance(home_sc["data"]["society"], dict)
        assert "card" not in home_sc["data"]
        assert len(home_sc["data"]["sessions"]) >= 2
    finally:
        httpd.shutdown()
        httpd.server_close()
        srv.session_manager.close_all()


def test_society_only_harness_lands_on_society_home_and_stamps_iframe_session_def010_def009(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DEF-010 & DEF-009 harness ratchet:
    1) On ui/notifications/initialized, IS_SOCIETY_ONLY=true MUST call loadSocietyHome() instead of loadScenario();
    2) Parent postMessage relay tracks activeFrameSessionId and stamps it on iframe-originated society/admin world_ops omitting session_id.
    """
    monkeypatch.delenv("OO_FEDERATION_RELAY_DB", raising=False)
    monkeypatch.delenv("OO_FEDERATION_RELAY_MODE", raising=False)
    httpd, srv, _scenarios, _db_path, _sync = build_workbench_server(
        None,
        port=0,
        society_dir=tmp_path / "soc_def010",
    )
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        port = httpd.server_address[1]
        base = f"http://127.0.0.1:{port}"
        code, body = _get(f"{base}/")
        assert code == 200
        assert "if (IS_SOCIETY_ONLY) {\n      await loadSocietyHome();\n    } else {\n      await loadScenario(currentScenarioKey);\n    }" in body
        assert "const SOCIETY_OR_ADMIN_OPS = new Set([" in body
        assert "toolArgs.session_id = activeFrameSessionId;" in body
        assert "activeFrameSessionId = \"\";" in body
    finally:
        httpd.shutdown()
        httpd.server_close()
        srv.session_manager.close_all()
