"""Zero-Config Virtual Society, Multi-Ontology Registry Instantiation & Multi-Instance Isolation Tests (RFC-0010 §4)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openontology.mcp.m0_tools import create_m0_mcp_server

REPO_ROOT = Path(__file__).resolve().parent.parent
CAFE_RUNTIME = str((REPO_ROOT / "examples" / "person_clockin_demo" / "runtime" / "clockin_demo_runtime.py").resolve())
NP_RUNTIME = "openontology_stdlib.natural_person_runtime"


def _assert_no_private_financial_fields(obj: object) -> None:
    dumped = json.dumps(obj, ensure_ascii=False)
    for forbidden in ("deposit_balance", "cash_balance", "net_worth", "equity_value", "debt_balance", "200.00", "300.00", "1000.00"):
        assert forbidden not in dumped, f"Sensitive financial token {forbidden!r} leaked into public society overview!"


def test_zero_config_cold_start_shared_relay_and_path_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Reproduces & ratchets all 6 real-world zero-config failures from session 96eb78af."""
    monkeypatch.delenv("OO_FEDERATION_RELAY_DB", raising=False)
    monkeypatch.delenv("OO_FEDERATION_RELAY_MODE", raising=False)
    monkeypatch.delenv("OO_SOCIETY_DIR", raising=False)

    srv = create_m0_mcp_server(
        allow_admin=True,
        session_store_path=tmp_path / "sessions.json",
        workspace_root=REPO_ROOT,
    )
    mgr = srv.session_manager  # type: ignore[attr-defined]
    try:
        # 1. Open Natural Person runtime with ZERO db_path & ZERO actor_id -> MUST NOT touch repo root data/!
        res_np = srv.call_tool(
            "open_session",
            {"runtime_module": NP_RUNTIME, "role": "PersonRegistrySteward", "mode": "live"},
        )
        assert res_np["ok"], res_np
        np_sid = res_np["data"]["session_id"]
        assert res_np["data"]["actor"]["actor_id"] == "human:registry_steward", "Must auto-bind sole default human actor"
        np_db_url = str(res_np["data"]["db_url"])
        assert str(tmp_path) in np_db_url, f"std_natural_person DB leaked outside society dir: {np_db_url}"
        assert str(REPO_ROOT / "data") not in np_db_url

        # Own-module entity ordering: NaturalPerson MUST appear before inherited AccountingEntity!
        shortcuts = res_np["data"]["card"]["payload"]["shortcuts"]["entities"]
        assert shortcuts.index("NaturalPerson") < shortcuts.index("AccountingEntity"), f"Bad entity order: {shortcuts}"

        # 2. Open Cafe runtime with isolated db_path & ZERO actor_id & ZERO OO_FEDERATION_RELAY_DB!
        cafe_db = tmp_path / "cafe_zero_cfg.sqlite3"
        res_cafe = srv.call_tool(
            "open_session",
            {"runtime_module": CAFE_RUNTIME, "role": "StoreManagerRole", "mode": "live", "db_path": str(cafe_db)},
        )
        assert res_cafe["ok"], res_cafe
        cafe_sid = res_cafe["data"]["session_id"]
        assert res_cafe["data"]["actor"]["actor_id"] == "human:manager_default", "Must auto-bind sole default human store manager"

        # 3. Register Zhang San in NP world -> Cafe discovers him ZERO-CONFIG via shared society relay!
        reg_p = srv.call_tool(
            "invoke_action",
            {
                "session_id": np_sid,
                "action": "NaturalPersonService.register_person",
                "params": {
                    "person_id": "P-ZHANG",
                    "full_name": "张三",
                    "skill_tier": "skilled",
                    "initial_deposit": "200.00",
                },
            },
        )
        assert reg_p["ok"], reg_p

        workers = srv.call_tool(
            "call_readonly_service",
            {
                "session_id": cafe_sid,
                "service": "WorkerDirectoryInterface",
                "operation": "list_available_workers",
                "params": {"query": "张三"},
            },
        )
        assert workers["ok"], workers
        w_list = workers["data"]["result"]
        assert len(w_list) == 1 and w_list[0]["自然人编号"] == "P-ZHANG", f"Zero-config relay discovery failed: {w_list}"

        # 4. Duplicate identical shop_name guard on open_register
        r1 = srv.call_tool(
            "invoke_action",
            {
                "session_id": cafe_sid,
                "action": "CafeCounterService.open_register",
                "params": {"shop_name": "巷口一号店", "opening_cash": "1000.00"},
            },
        )
        assert r1["ok"], r1
        r_dup = srv.call_tool(
            "invoke_action",
            {
                "session_id": cafe_sid,
                "action": "CafeCounterService.open_register",
                "params": {"shop_name": "巷口一号店", "opening_cash": "1000.00"},
            },
        )
        assert not r_dup["ok"] and r_dup.get("error") == "DUPLICATE_SHOP_REGISTER", r_dup

        # 5. Hire Zhang San -> auto-activates to ACTIVE across zero-config shared relay!
        hire = srv.call_tool(
            "invoke_action",
            {
                "session_id": cafe_sid,
                "action": "CafeCounterService.hire_federated_barista",
                "params": {"person_id": "P-ZHANG", "barista_name": "张三", "hourly_wage": "30.00"},
            },
        )
        assert hire["ok"], hire
        q_asgn = srv.call_tool(
            "query_objects",
            {"session_id": cafe_sid, "entity": "BaristaAssignment", "where": {"person_id": "P-ZHANG"}},
        )
        assert q_asgn["ok"] and q_asgn["data"]["items"][0]["status"] == "ACTIVE", q_asgn
    finally:
        mgr.close_all()


def test_ontology_registry_single_multi_instance_and_composed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Instantiate NP world + 2 independent Cafes + 1 multi-ontology composed enterprise from OntologyRegistry."""
    monkeypatch.delenv("OO_FEDERATION_RELAY_DB", raising=False)
    monkeypatch.delenv("OO_FEDERATION_RELAY_MODE", raising=False)

    srv = create_m0_mcp_server(
        allow_admin=True,
        society_dir=tmp_path / "society",
        workspace_root=REPO_ROOT,
    )
    mgr = srv.session_manager  # type: ignore[attr-defined]
    try:
        # 1. Empty Virtual Society cold-start workbench exposes society overview
        wb0 = srv.call_tool("open_m0_workbench", {})
        assert wb0["ok"], wb0
        assert wb0["data"]["sessions"] == []
        assert wb0["data"]["society"]["counts"]["enterprises"] == 0

        # 2. OntologyRegistry discovers both workspace and stdlib blueprints without leaking host paths
        reg_res = srv.call_tool("world_ops", {"op": "list_ontology_registry"})
        assert reg_res["ok"], reg_res
        by_id = {e["ontology_id"]: e for e in reg_res["data"]["entries"]}
        ids = set(by_id.keys())
        assert "stdlib:natural_person" in ids
        assert "workspace:person_clockin_demo" in ids
        assert "stdlib:order_to_cash" in ids
        assert "stdlib:inventory_ledger" in ids
        assert "workspace:hello_world" not in ids, "Zero-entity/zero-role stubs must be filtered out"
        assert by_id["stdlib:order_to_cash"]["category"] == "enterprise"
        assert by_id["stdlib:procure_to_pay"]["category"] == "enterprise"
        assert by_id["workspace:person_clockin_demo"]["category"] == "enterprise"
        assert by_id["stdlib:public_treasury"]["category"] == "institution"
        assert by_id["stdlib:clearing_bank"]["category"] == "institution"
        for entry in reg_res["data"]["entries"]:
            assert "module_path" not in entry and "runtime_module" not in entry

        # Error guards: empty selection & unknown ontology
        bad_empty = srv.call_tool("world_ops", {"op": "instantiate_world", "ontology_ids": []})
        assert not bad_empty["ok"] and bad_empty["error"] == "EMPTY_ONTOLOGY_SELECTION"
        bad_unknown = srv.call_tool("world_ops", {"op": "instantiate_world", "ontology_ids": ["stdlib:does_not_exist"]})
        assert not bad_unknown["ok"] and bad_unknown["error"] == "UNKNOWN_REGISTRY_ONTOLOGY"

        # 3. Instantiate Natural Person host FIRST, register Zhang San, and open his personal view BEFORE creating cafes
        # (Meta-Auditor R2 P1-2 Ratchet: opening pooled subject view MUST NOT spawn ghost default or hijack cafe SVC bindings!)
        w_np = srv.call_tool(
            "world_ops",
            {
                "op": "instantiate_world",
                "ontology_ids": ["stdlib:natural_person"],
                "instance_id": "citizens",
                "display_name": "默认自然人登记台",
                "category": "individual",
            },
        )
        assert w_np["ok"], w_np

        s_np = srv.call_tool("world_ops", {"op": "open_society_world", "instance_id": "citizens"})
        assert s_np["ok"], s_np
        np_sid = s_np["data"]["session_id"]
        assert srv.call_tool(
            "invoke_action",
            {
                "session_id": np_sid,
                "action": "NaturalPersonService.register_person",
                "params": {"person_id": "P-ZHANG", "full_name": "张三", "skill_tier": "skilled", "initial_deposit": "200.00"},
            },
        )["ok"]

        ov = srv.call_tool("world_ops", {"op": "society_overview"})
        assert ov["ok"], ov
        _assert_no_private_financial_fields(ov["data"]["society"])
        assert any(p["instance_id"] == "P-ZHANG" for p in ov["data"]["society"]["individuals"])

        s_zhang = srv.call_tool(
            "world_ops",
            {"op": "open_society_world", "world_uri": "world://std_natural_person/P-ZHANG"},
        )
        assert s_zhang["ok"], s_zhang
        zhang_sid = s_zhang["data"]["session_id"]
        assert s_zhang["data"]["actor"]["actor_id"] == "person:P-ZHANG"
        assert s_zhang["data"]["actor"]["rls_tags"] == {"person_id": "P-ZHANG"}
        assert s_zhang["data"]["world_id"] == "live:citizens", f"Pooled subject must share host world_id: {s_zhang['data']}"
        assert s_zhang["data"]["instance_label"] == "默认自然人登记台"

        # Direct SQLite check on relay_worlds: ZERO ghost world://std_natural_person/default row!
        relay_uris = {w["world_uri"] for w in mgr.society.relay.list_worlds()}
        assert "world://std_natural_person/default" not in relay_uris, f"Ghost default world spawned in relay: {relay_uris}"

        # Now instantiate 2 independent Cafes + 1 multi-ontology composed Enterprise AFTER personal view was opened
        w_ja = srv.call_tool(
            "world_ops",
            {
                "op": "instantiate_world",
                "ontology_ids": ["workspace:person_clockin_demo"],
                "instance_id": "jingan_cafe",
                "display_name": "静安店咖啡馆",
                "category": "enterprise",
            },
        )
        assert w_ja["ok"], w_ja
        # Duplicate instance_id rejected
        w_ja_dup = srv.call_tool(
            "world_ops",
            {
                "op": "instantiate_world",
                "ontology_ids": ["workspace:person_clockin_demo"],
                "instance_id": "jingan_cafe",
            },
        )
        assert not w_ja_dup["ok"] and w_ja_dup["error"] == "WORLD_INSTANCE_ALREADY_EXISTS"

        w_xh = srv.call_tool(
            "world_ops",
            {
                "op": "instantiate_world",
                "ontology_ids": ["workspace:person_clockin_demo"],
                "instance_id": "xuhui_cafe",
                "display_name": "徐汇店咖啡馆",
                "category": "enterprise",
            },
        )
        assert w_xh["ok"], w_xh

        w_comp = srv.call_tool(
            "world_ops",
            {
                "op": "instantiate_world",
                "ontology_ids": ["stdlib:order_to_cash", "stdlib:inventory_ledger"],
                "instance_id": "star_corp",
                "display_name": "星河综合商贸",
                "category": "enterprise",
            },
        )
        assert w_comp["ok"], w_comp
        assert len(w_comp["data"]["world"]["ontology_ids"]) == 2

        # Open multi-ontology composed enterprise & verify entities from BOTH blueprints exist + real write works
        s_comp = srv.call_tool("world_ops", {"op": "open_society_world", "instance_id": "star_corp"})
        assert s_comp["ok"], s_comp
        comp_entities = set(s_comp["data"]["card"]["payload"]["shortcuts"]["entities"])
        assert "O2CSalesOrder" in comp_entities and "SiteStockBalance" in comp_entities, f"Missing composed entities: {comp_entities}"

        # 5. Open BOTH independent cafes & verify SVC-WORKER-DIR binds to citizens (NOT ghost default!)
        s_ja = srv.call_tool("world_ops", {"op": "open_society_world", "instance_id": "jingan_cafe"})
        s_xh = srv.call_tool("world_ops", {"op": "open_society_world", "instance_id": "xuhui_cafe"})
        assert s_ja["ok"] and s_xh["ok"]
        ja_sid = s_ja["data"]["session_id"]
        xh_sid = s_xh["data"]["session_id"]
        assert ja_sid != xh_sid
        assert s_ja["data"]["world_id"] == "live:jingan_cafe"
        assert s_xh["data"]["world_id"] == "live:xuhui_cafe"
        ja_binds = srv.call_tool("world_ops", {"session_id": ja_sid, "op": "list_bindings"})
        svc_bind = next(b for b in ja_binds["data"]["bindings"] if b["slot_name"] == "WorkerDirectoryInterface")
        assert svc_bind["bound_world_uri"] == "world://std_natural_person/citizens", f"SVC binding hijacked: {svc_bind}"

        # Open independent registers in each cafe (isolated SQLite DBs!)
        r_ja = srv.call_tool(
            "invoke_action",
            {"session_id": ja_sid, "action": "CafeCounterService.open_register", "params": {"shop_name": "静安店", "opening_cash": "1000.00"}},
        )
        r_xh = srv.call_tool(
            "invoke_action",
            {"session_id": xh_sid, "action": "CafeCounterService.open_register", "params": {"shop_name": "徐汇店", "opening_cash": "800.00"}},
        )
        assert r_ja["ok"] and r_xh["ok"]
        ja_reg_id = r_ja["data"]["card"]["payload"]["return_value"]["收银台编号"]
        # Confirm DB isolation: Xuhui cafe sees ONLY its own register ("徐汇店")
        q_xh_regs = srv.call_tool("query_objects", {"session_id": xh_sid, "entity": "CafeRegister"})
        assert [x["shop_name"] for x in q_xh_regs["data"]["items"]] == ["徐汇店"]

        # Hire Zhang San in BOTH cafes
        h_ja = srv.call_tool(
            "invoke_action",
            {"session_id": ja_sid, "action": "CafeCounterService.hire_federated_barista", "params": {"person_id": "P-ZHANG", "barista_name": "张三", "hourly_wage": "30.00"}},
        )
        h_xh = srv.call_tool(
            "invoke_action",
            {"session_id": xh_sid, "action": "CafeCounterService.hire_federated_barista", "params": {"person_id": "P-ZHANG", "barista_name": "张三", "hourly_wage": "35.00"}},
        )
        assert h_ja["ok"] and h_xh["ok"]
        ja_asgn_id = h_ja["data"]["card"]["payload"]["return_value"]["聘任单编号"]
        xh_asgn_id = h_xh["data"]["card"]["payload"]["return_value"]["聘任单编号"]
        xh_reg_id = r_xh["data"]["card"]["payload"]["return_value"]["收银台编号"]

        # R1 P0 Ratchet: BOTH jingan_cafe & xuhui_cafe bindings MUST exist in Zhang San's personal world AND society overview!
        links_pre = srv.call_tool("query_objects", {"session_id": zhang_sid, "entity": "PersonEmploymentLink"})
        emp_orgs_pre = {str(lk["employer_org"]) for lk in links_pre["data"]["items"] if lk["status"] == "active"}
        assert {"mini_cafe/jingan_cafe", "mini_cafe/xuhui_cafe"} <= emp_orgs_pre, f"Missing sibling employment link: {emp_orgs_pre}"

        ov_both = srv.call_tool("world_ops", {"op": "society_overview"})
        assert ov_both["ok"]
        # R1 P1 Ratchet: ZERO ghost default natural-person registry spawned by cross-world delivery!
        assert [h["instance_id"] for h in ov_both["data"]["society"]["individual_hosts"]] == ["citizens"], (
            f"Ghost individual host spawned: {ov_both['data']['society']['individual_hosts']}"
        )
        active_role_binds = [
            b for b in ov_both["data"]["society"]["bindings"] if b["slot_kind"] == "role" and b["status"] == "active"
        ]
        assert len(active_role_binds) == 2, f"Expected 2 active cross-world role bindings, got: {active_role_binds}"

        # R1 P0 Ratchet: Pay PAY-001 from Jingan (+100) AND PAY-001 from Xuhui (+80) -> BOTH credit (200 -> 300 -> 380)!
        pay_ja = srv.call_tool(
            "invoke_action",
            {
                "session_id": ja_sid,
                "action": "CafeCounterService.remit_barista_wage",
                "params": {"register_id": ja_reg_id, "assignment_id": ja_asgn_id, "amount": "100.00"},
            },
        )
        pay_xh = srv.call_tool(
            "invoke_action",
            {
                "session_id": xh_sid,
                "action": "CafeCounterService.remit_barista_wage",
                "params": {"register_id": xh_reg_id, "assignment_id": xh_asgn_id, "amount": "80.00"},
            },
        )
        assert pay_ja["ok"] and pay_xh["ok"], (pay_ja, pay_xh)
        bs = srv.call_tool("query_objects", {"session_id": zhang_sid, "entity": "PersonBalanceSheet"})
        assert bs["data"]["items"][0]["deposit_balance"] == "380.00"

        # Verify society overview STILL leaks ZERO private financial numbers
        ov2 = srv.call_tool("world_ops", {"op": "society_overview"})
        _assert_no_private_financial_fields(ov2["data"]["society"])
        assert "380.00" not in json.dumps(ov2["data"]["society"], ensure_ascii=False)

        # 6. Open Zhang San's active Barista sessions in BOTH cafes BEFORE resignation
        s_zhang_ja = srv.call_tool(
            "world_ops",
            {"op": "open_society_world", "instance_id": "jingan_cafe", "role": "BaristaRole", "actor_id": "person:P-ZHANG"},
        )
        s_zhang_xh = srv.call_tool(
            "world_ops",
            {"op": "open_society_world", "instance_id": "xuhui_cafe", "role": "BaristaRole", "actor_id": "person:P-ZHANG"},
        )
        assert s_zhang_ja["ok"] and s_zhang_xh["ok"], (s_zhang_ja, s_zhang_xh)

        # Zhang San resigns ONLY from jingan_cafe -> jingan_cafe revokes him immediately, xuhui_cafe keeps him ACTIVE!
        links = srv.call_tool("query_objects", {"session_id": zhang_sid, "entity": "PersonEmploymentLink"})
        ja_link = next(lk for lk in links["data"]["items"] if "jingan_cafe" in str(lk["employer_org"]))
        resign = srv.call_tool(
            "invoke_action",
            {"session_id": zhang_sid, "action": "PersonEmploymentLink.resign", "params": {"link_id": ja_link["link_id"]}},
        )
        assert resign["ok"], resign

        # Meta-Auditor R2 P1-1 Ratchet: Jingan cafe MUST block Zhang San across WRITE, READ, SERVICE, WORKBENCH & REUSE!
        z_ja_sid = s_zhang_ja["data"]["session_id"]
        blocked_ja = srv.call_tool(
            "invoke_action",
            {
                "session_id": z_ja_sid,
                "action": "CafeCounterService.place_order",
                "params": {"register_id": ja_reg_id, "customer_name": "测试", "drink_name": "美式", "price": "22.00"},
            },
        )
        assert not blocked_ja["ok"] and blocked_ja["error"] in ("BINDING_REVOKED", "ACTOR_DISABLED"), blocked_ja

        blocked_read_reg = srv.call_tool("query_objects", {"session_id": z_ja_sid, "entity": "CafeRegister"})
        assert not blocked_read_reg["ok"] and blocked_read_reg["error"] in ("BINDING_REVOKED", "ACTOR_DISABLED"), blocked_read_reg

        blocked_read_pay = srv.call_tool("query_objects", {"session_id": z_ja_sid, "entity": "WageRemittance"})
        assert not blocked_read_pay["ok"] and blocked_read_pay["error"] in ("BINDING_REVOKED", "ACTOR_DISABLED"), blocked_read_pay

        blocked_ro_svc = srv.call_tool(
            "call_readonly_service",
            {
                "session_id": z_ja_sid,
                "service": "CafeCounterService",
                "operation": "query_shop_summary",
                "params": {"register_id": ja_reg_id},
            },
        )
        assert not blocked_ro_svc["ok"] and blocked_ro_svc["error"] in ("BINDING_REVOKED", "ACTOR_DISABLED"), blocked_ro_svc

        blocked_wb = srv.call_tool("open_m0_workbench", {"session_id": z_ja_sid})
        assert not blocked_wb["ok"] and blocked_wb["error"] in ("BINDING_REVOKED", "ACTOR_DISABLED"), blocked_wb

        blocked_reopen = srv.call_tool(
            "world_ops",
            {"op": "open_society_world", "instance_id": "jingan_cafe", "role": "BaristaRole", "actor_id": "person:P-ZHANG"},
        )
        assert not blocked_reopen["ok"] and blocked_reopen["error"] in ("BINDING_REVOKED", "ACTOR_DISABLED"), blocked_reopen

        allowed_xh = srv.call_tool(
            "invoke_action",
            {
                "session_id": s_zhang_xh["data"]["session_id"],
                "action": "CafeCounterService.place_order",
                "params": {"register_id": xh_reg_id, "customer_name": "徐汇老客", "drink_name": "拿铁", "price": "28.00"},
            },
        )
        assert allowed_xh["ok"], f"Resigning from Jingan cafe MUST NOT revoke Xuhui cafe: {allowed_xh}"

        # Society audit after Jingan resignation: 1 active (xuhui) + 1 revoked (jingan) + ZERO ghost default + Chinese CRL!
        ov_post = srv.call_tool("world_ops", {"op": "society_overview"})
        assert [h["instance_id"] for h in ov_post["data"]["society"]["individual_hosts"]] == ["citizens"]
        post_role_binds = [b for b in ov_post["data"]["society"]["bindings"] if b["slot_kind"] == "role"]
        assert sum(1 for b in post_role_binds if b["status"] == "active") == 1
        assert sum(1 for b in post_role_binds if b["status"] == "revoked") == 1
        final_relay_uris = {w["world_uri"] for w in mgr.society.relay.list_worlds()}
        assert "world://std_natural_person/default" not in final_relay_uris, f"Ghost default leaked: {final_relay_uris}"
        for rev in ov_post["data"]["society"]["revocations"]:
            assert "natural_person_" not in str(rev.get("reason") or ""), f"Raw English CRL reason leaked: {rev}"
    finally:
        mgr.close_all()


def test_pending_withdraw_and_production_lock_security(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify offline-peer pending withdrawal and production-mode society lockout."""
    monkeypatch.delenv("OO_FEDERATION_RELAY_DB", raising=False)
    monkeypatch.delenv("OO_FEDERATION_RELAY_MODE", raising=False)

    # 1. Offline-peer notice + withdraw_pending_assignment when NP world is NOT yet registered
    srv = create_m0_mcp_server(allow_admin=True, society_dir=tmp_path / "soc_offline", workspace_root=REPO_ROOT)
    mgr = srv.session_manager  # type: ignore[attr-defined]
    try:
        w_cafe = srv.call_tool(
            "world_ops",
            {"op": "instantiate_world", "ontology_ids": ["workspace:person_clockin_demo"], "instance_id": "solo_cafe"},
        )
        assert w_cafe["ok"]
        s_cafe = srv.call_tool("world_ops", {"op": "open_society_world", "instance_id": "solo_cafe"})
        sid = s_cafe["data"]["session_id"]

        h = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid,
                "action": "CafeCounterService.hire_federated_barista",
                "params": {"person_id": "P-OFFLINE", "barista_name": "离线员工", "hourly_wage": "25.00"},
            },
        )
        assert h["ok"], h
        asgn_id = h["data"]["card"]["payload"]["return_value"]["聘任单编号"]
        q = srv.call_tool("query_objects", {"session_id": sid, "entity": "BaristaAssignment", "where": {"assignment_id": asgn_id}})
        assert q["data"]["items"][0]["status"] == "PENDING"

        wd = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid,
                "action": "CafeCounterService.withdraw_pending_assignment",
                "params": {"assignment_id": asgn_id, "reason": "自然人世界尚未注册，先撤回"},
            },
        )
        assert wd["ok"], wd
        q2 = srv.call_tool("query_objects", {"session_id": sid, "entity": "BaristaAssignment", "where": {"assignment_id": asgn_id}})
        assert q2["data"]["items"][0]["status"] == "REVOKED"
    finally:
        mgr.close_all()

    # 2. Production locked mode MUST block ALL society ops & omit society from workbench payload
    prod_srv = create_m0_mcp_server(
        allow_admin=False,
        switcher_mode="production",
        society_dir=tmp_path / "soc_prod",
        workspace_root=REPO_ROOT,
    )
    prod_mgr = prod_srv.session_manager  # type: ignore[attr-defined]
    try:
        for op_name, extra in (
            ("society_overview", {}),
            ("list_ontology_registry", {}),
            ("instantiate_world", {"ontology_ids": ["stdlib:natural_person"]}),
            ("open_society_world", {"instance_id": "citizens"}),
        ):
            r = prod_srv.call_tool("world_ops", {"op": op_name, **extra})
            assert not r["ok"] and r["error"] == "SOCIETY_OPS_FORBIDDEN_IN_PRODUCTION", f"{op_name} leaked in production: {r}"
        wb = prod_srv.call_tool("open_m0_workbench", {})
        assert wb["ok"] and "society" not in wb["data"]
    finally:
        prod_mgr.close_all()


def test_infer_category_zero_text_heuristics_and_explicit_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """M2 _infer_category must never guess 'institution' from description substrings and must honor explicit category."""
    from openontology import Ontology
    from openontology.runtime.society import WorldSociety, _infer_category

    monkeypatch.delenv("OO_FEDERATION_RELAY_DB", raising=False)
    monkeypatch.delenv("OO_FEDERATION_RELAY_MODE", raising=False)

    # 1. Ordinary enterprise whose description mentions 清算/税务/财政/招投标/政府/仲裁 without explicit institution tag -> enterprise!
    onto_biz = Ontology(
        "biz_settlement_demo",
        description="门店收银与考勤系统：跨世界发薪清算、税务发票对账、财政补贴与招投标报价管理",
    )
    assert _infer_category(onto_biz, tags=("workspace", "biz_settlement_demo"), source="workspace") == "enterprise"

    # 2. Explicit institution tag OR stdlib L2 layer -> institution
    onto_inst = Ontology("plain_registry", description="普通登记服务")
    assert _infer_category(onto_inst, tags=("institution",), source="workspace") == "institution"
    assert _infer_category(onto_inst, tags=("l2",), source="stdlib") == "institution"

    # 3. Explicit enterprise tag takes precedence over institutional tags
    assert _infer_category(onto_inst, tags=("enterprise", "tax"), source="stdlib") == "enterprise"

    # 4. WorldSociety.instantiate_world strictly honors user-selected explicit category over registry default
    soc = WorldSociety(tmp_path / "soc_cat", workspace_root=REPO_ROOT)
    rec_as_inst = soc.instantiate_world(
        ontology_ids=["stdlib:order_to_cash"],
        instance_id="custom_inst",
        display_name="自定义监管机构实例",
        category="institution",
    )
    assert rec_as_inst.category == "institution"
    rec_as_ent = soc.instantiate_world(
        ontology_ids=["stdlib:clearing_bank"],
        instance_id="custom_ent",
        display_name="商业清算企业实例",
        category="enterprise",
    )
    assert rec_as_ent.category == "enterprise"
    ov = soc.overview(include_paths=False)
    assert any(w["instance_id"] == "custom_inst" for w in ov["institutions"])
    assert any(w["instance_id"] == "custom_ent" for w in ov["enterprises"])


def test_registry_discovers_composite_ontology_over_imported_parents(tmp_path: Path) -> None:
    """_extract_ontology_from_module MUST select the top-level composite Ontology over imported parent ontologies."""
    from openontology.runtime.society import OntologyRegistry

    base_dir = tmp_path / "alpha_base" / "domain"
    base_dir.mkdir(parents=True)
    (base_dir / "alpha_base_domain.py").write_text(
        '''from openontology.dsl import Entity, Ontology, Role, field

alpha_base = Ontology("alpha_base", description="基础子域")

@alpha_base.entity(kind="master")
class BaseAsset(Entity):
    asset_id: str = field(primary_key=True, description="资产编号")

@alpha_base.role
class BaseClerk(Role):
    entities = (BaseAsset,)
''',
        encoding="utf-8",
    )

    comp_dir = tmp_path / "omega_composite" / "domain"
    comp_dir.mkdir(parents=True)
    (comp_dir / "omega_composite_domain.py").write_text(
        f'''import importlib.util
from openontology.dsl import Entity, Ontology, Role, field

_spec = importlib.util.spec_from_file_location("_tmp_alpha_base", {str(base_dir / "alpha_base_domain.py")!r})
assert _spec and _spec.loader
_bmod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_bmod)
imported_parent = _bmod.alpha_base

omega_composite = Ontology("omega_composite", description="顶层复合本体", extends=(imported_parent,))

@omega_composite.entity(kind="document")
class CompositeCase(Entity):
    case_id: str = field(primary_key=True, description="案件编号")

@omega_composite.role
class CompositeController(Role):
    entities = (CompositeCase,)
''',
        encoding="utf-8",
    )

    reg = OntologyRegistry(tmp_path)
    entries = {e.ontology_id: e for e in reg.list_entries()}
    assert "workspace:alpha_base" in entries
    assert "workspace:omega_composite" in entries, f"Composite ontology swallowed by imported parent: {sorted(entries)}"
    assert entries["workspace:omega_composite"].name == "omega_composite"

    # Real workspace composite ontology erp_s4_unified must be discovered cleanly
    repo_entries = {e.ontology_id: e for e in OntologyRegistry(REPO_ROOT).list_entries()}
    assert "workspace:erp_s4_unified" in repo_entries, f"Missing workspace:erp_s4_unified: {sorted(repo_entries)}"


def test_delete_society_world_crl_revocation_handle_block_reinstantiate_and_security(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Full M2 Virtual Society world deletion ratchet:
    1) Deleting a world closes active M0 worker sessions, cleans society.json & worlds/<id>/, and removes relay_worlds;
    2) Cross-world bindings (including pooled logical subjects) are synchronously revoked into CRL (relay_revocations);
    3) Old federated handle in surviving host world is immediately blocked with BINDING_REVOKED (zero window);
    4) Deleted instance_id can be cleanly re-instantiated from scratch with empty ledger;
    5) Unknown instance_id -> SOCIETY_WORLD_NOT_FOUND; production mode & public surface are hard-blocked.
    """
    monkeypatch.delenv("OO_FEDERATION_RELAY_DB", raising=False)
    monkeypatch.delenv("OO_FEDERATION_RELAY_MODE", raising=False)
    monkeypatch.delenv("OO_SOCIETY_DIR", raising=False)

    soc_dir = tmp_path / "soc_del"
    srv = create_m0_mcp_server(allow_admin=True, society_dir=soc_dir, workspace_root=REPO_ROOT)
    mgr = srv.session_manager  # type: ignore[attr-defined]
    try:
        # Instantiate Natural Person host + Enterprise host
        w_np = srv.call_tool(
            "world_ops",
            {"op": "instantiate_world", "ontology_ids": ["stdlib:natural_person"], "instance_id": "citizens_del", "display_name": "市民池"},
        )
        assert w_np["ok"], w_np
        w_cafe = srv.call_tool(
            "world_ops",
            {"op": "instantiate_world", "ontology_ids": ["workspace:person_clockin_demo"], "instance_id": "cafe_host", "display_name": "星海门店"},
        )
        assert w_cafe["ok"], w_cafe

        s_np = srv.call_tool("world_ops", {"op": "open_society_world", "instance_id": "citizens_del"})
        assert s_np["ok"], s_np
        np_sid = s_np["data"]["session_id"]
        s_cafe = srv.call_tool("world_ops", {"op": "open_society_world", "instance_id": "cafe_host"})
        assert s_cafe["ok"], s_cafe
        cafe_sid = s_cafe["data"]["session_id"]

        # Register person P-DEL, open cafe register, hire P-DEL -> ACTIVE cross-world binding
        assert srv.call_tool(
            "invoke_action",
            {
                "session_id": np_sid,
                "action": "NaturalPersonService.register_person",
                "params": {"person_id": "P-DEL", "full_name": "待注销自然人", "skill_tier": "skilled", "initial_deposit": "300.00"},
            },
        )["ok"]
        reg_r = srv.call_tool(
            "invoke_action",
            {
                "session_id": cafe_sid,
                "action": "CafeCounterService.open_register",
                "params": {"shop_name": "星海门店", "opening_cash": "1000.00"},
            },
        )
        assert reg_r["ok"], reg_r
        reg_id = srv.call_tool("query_objects", {"session_id": cafe_sid, "entity": "CafeRegister"})["data"]["items"][0]["register_id"]
        hire = srv.call_tool(
            "invoke_action",
            {
                "session_id": cafe_sid,
                "action": "CafeCounterService.hire_federated_barista",
                "params": {"person_id": "P-DEL", "barista_name": "待注销自然人", "hourly_wage": "30.00"},
            },
        )
        assert hire["ok"], hire
        asgn_id = hire["data"]["card"]["payload"]["return_value"]["聘任单编号"]
        # Open a live federated worker session for P-DEL inside cafe_host BEFORE deleting citizens_del!
        fed_barista = srv.call_tool(
            "world_ops",
            {"op": "open_society_world", "instance_id": "cafe_host", "role": "BaristaRole", "actor_id": "person:P-DEL"},
        )
        assert fed_barista["ok"], fed_barista
        fed_sid = fed_barista["data"]["session_id"]

        # Verify P-DEL can clock in while binding is ACTIVE
        ci_ok = srv.call_tool(
            "invoke_action",
            {"session_id": fed_sid, "action": "CafeCounterService.clock_in", "params": {"register_id": reg_id, "assignment_id": asgn_id}},
        )
        assert ci_ok["ok"], ci_ok

        # Security check: public surface session MUST NOT be allowed to call delete_society_world
        pub_s = srv.call_tool("world_ops", {"op": "open_society_world", "instance_id": "cafe_host", "surface": "public"})
        assert pub_s["ok"], pub_s
        pub_del = srv.call_tool(
            "world_ops",
            {"session_id": pub_s["data"]["session_id"], "op": "delete_society_world", "instance_id": "citizens_del"},
        )
        assert not pub_del["ok"] and pub_del.get("error") == "SURFACE_PRIVILEGE_FORBIDDEN", pub_del

        # Delete citizens_del (which hosts pooled subject world://std_natural_person/P-DEL)
        assert (soc_dir / "worlds" / "citizens_del").is_dir()
        del_np = srv.call_tool(
            "world_ops",
            {"op": "delete_society_world", "instance_id": "citizens_del", "reason": "市民池整体注销"},
        )
        assert del_np["ok"], del_np
        d_info = del_np["data"]["deleted"]
        assert d_info["instance_id"] == "citizens_del"
        assert d_info["removed_dir"] is True
        assert d_info["revoked_count"] >= 1, f"Expected pooled cross-world bindings to be revoked: {d_info}"
        assert np_sid in del_np["data"]["closed_sessions"]
        assert not (soc_dir / "worlds" / "citizens_del").exists(), "World directory must be deleted from disk"
        mf = json.loads((soc_dir / "society.json").read_text(encoding="utf-8"))
        assert "citizens_del" not in mf.get("worlds", {})
        ov_after_np = del_np["data"]["society"]
        assert ov_after_np["counts"]["individual_hosts"] == 0
        assert ov_after_np["counts"]["individuals"] == 0
        assert ov_after_np["counts"]["active_bindings"] == 0
        assert len(ov_after_np["revocations"]) >= 1

        # Old federated handle in surviving cafe_host MUST IMMEDIATELY be blocked by authoritative CRL (BINDING_REVOKED)!
        ci_blocked = srv.call_tool(
            "invoke_action",
            {"session_id": fed_sid, "action": "CafeCounterService.clock_in", "params": {"register_id": reg_id, "assignment_id": asgn_id}},
        )
        assert not ci_blocked["ok"] and ci_blocked.get("error") == "BINDING_REVOKED", f"Stale handle escaped CRL: {ci_blocked}"

        # Now delete cafe_host while live sessions are open -> cleanly tears down sessions & allows fresh re-instantiation!
        del_cafe = srv.call_tool("world_ops", {"op": "delete_society_world", "instance_id": "cafe_host", "reason": "重置重建"})
        assert del_cafe["ok"], del_cafe
        assert cafe_sid in del_cafe["data"]["closed_sessions"]
        assert not (soc_dir / "worlds" / "cafe_host").exists()
        assert del_cafe["data"]["society"]["counts"]["enterprises"] == 0

        # Unknown instance_id returns SOCIETY_WORLD_NOT_FOUND
        del_missing = srv.call_tool("world_ops", {"op": "delete_society_world", "instance_id": "no_such_world"})
        assert not del_missing["ok"] and del_missing.get("error") == "SOCIETY_WORLD_NOT_FOUND", del_missing

        # Cleanly re-instantiate exact same instance_id `cafe_host` with brand-new empty ledger!
        re_cafe = srv.call_tool(
            "world_ops",
            {"op": "instantiate_world", "ontology_ids": ["workspace:person_clockin_demo"], "instance_id": "cafe_host", "display_name": "星海门店（重建）"},
        )
        assert re_cafe["ok"], re_cafe
        s_cafe2 = srv.call_tool("world_ops", {"op": "open_society_world", "instance_id": "cafe_host"})
        assert s_cafe2["ok"], s_cafe2
        regs = srv.call_tool("query_objects", {"session_id": s_cafe2["data"]["session_id"], "entity": "CafeRegister"})
        assert regs["ok"] and regs["data"]["items"] == [], "Re-instantiated world must start with empty ledger"
    finally:
        mgr.close_all()

    # Production mode hard-forbids delete_society_world
    prod_srv = create_m0_mcp_server(allow_admin=False, switcher_mode="production", society_dir=tmp_path / "soc_prod_del", workspace_root=REPO_ROOT)
    try:
        r_prod = prod_srv.call_tool("world_ops", {"op": "delete_society_world", "instance_id": "cafe_host"})
        assert not r_prod["ok"] and r_prod.get("error") == "SOCIETY_OPS_FORBIDDEN_IN_PRODUCTION", r_prod
    finally:
        prod_srv.session_manager.close_all()


def test_society_macro_kpis_and_sanitized_clearing_flows(tmp_path: Path) -> None:
    """Verify domain-agnostic society macro_kpis & sanitized relay clearing flows:
    - Aggregates ONLY from society.json + relay metadata (ZERO private world DB queries);
    - Sums positive scalar `amount` across delivered vs in-transit (pending + unknown_outcome) vs rejected/compensated;
    - Strips ALL arbitrary payload_json secrets (auth codes, memos, notes) from clearing_flows;
    - Maps Chinese display names from relay_worlds / bindings and toggles alert flags accurately.
    """
    from openontology.runtime.relay import DefiniteRejectError
    from openontology.runtime.society import WorldSociety
    from openontology.world import WorldBinding, WorldRef

    soc = WorldSociety(tmp_path / "soc_macro", workspace_root=REPO_ROOT)
    relay = soc.relay

    # Register 2 worlds in relay_worlds (no private DB files exist at all -> proves zero private DB peeking!)
    relay.register_world(
        WorldRef(world_uri="world://corp_demo/ent_alpha", display_name="星海实体企业", kind="ontology"),
        provides={"category": "enterprise", "instance_id": "ent_alpha"},
    )
    relay.register_world(
        WorldRef(world_uri="world://person_demo/p_01", display_name="陈明远", kind="ontology"),
        provides={"public_profile": {"person_id": "P-01", "full_name": "陈明远", "status": "active"}},
    )

    # 1 active binding + 1 pending binding + 1 revoked binding (CRL)
    relay.upsert_binding(
        WorldBinding(
            binding_id="B-ACT",
            host_world_uri="world://corp_demo/ent_alpha",
            slot_kind="role",
            slot_name="StaffRole",
            bound_world_uri="world://person_demo/p_01",
            bound_display_name="陈明远",
            status="active",
        )
    )
    relay.upsert_binding(
        WorldBinding(
            binding_id="B-PEND",
            host_world_uri="world://corp_demo/ent_alpha",
            slot_kind="service",
            slot_name="PeerSvc",
            bound_world_uri="world://peer_demo/p_02",
            bound_display_name="远端合作方",
            status="pending",
        )
    )

    # Empty clearing state check first
    ov0 = soc.overview(include_paths=False)
    assert ov0["clearing_summary"]["total_messages"] == 0
    assert ov0["clearing_flows"] == []
    assert [k["label"] for k in ov0["macro_kpis"]] == [
        "社会主体总数",
        "活跃跨世界绑定",
        "跨世界已清算总额",
        "在途清算金额",
    ]
    assert ov0["macro_kpis"][0]["formatted_value"] == "2 个"
    assert ov0["macro_kpis"][1]["formatted_value"] == "1 条" and ov0["macro_kpis"][1]["alert"] is True
    assert ov0["macro_kpis"][2]["formatted_value"] == "¥0.00"
    assert ov0["macro_kpis"][3]["formatted_value"] == "¥0.00" and ov0["macro_kpis"][3]["alert"] is False
    assert "清算零滞留" in ov0["macro_kpis"][3]["subtitle"]

    # Enqueue 5 heterogeneous cross-world relay messages (with sensitive secret fields that MUST be stripped!)
    # 1) Delivered push clearing payment (68.50: ent_alpha -> p_01)
    relay.send_service_message(
        idempotency_key="clr-1",
        from_world_uri="world://corp_demo/ent_alpha",
        to_world_uri="world://person_demo/p_01",
        interface_name="ClearingPort",
        operation="settle_transfer",
        payload={"amount": "68.50", "flow_direction": "push", "secret_auth_code": "AUTH-TOP-SECRET-999", "private_memo": "禁止泄露摘要"},
        handler=lambda p: {"ok": True},
    )
    # 1b) Delivered pull clearing debit (31.50: ent_alpha pulls from p_01 -> net money flow p_01 -> ent_alpha!)
    relay.send_service_message(
        idempotency_key="clr-1b",
        from_world_uri="world://corp_demo/ent_alpha",
        to_world_uri="world://person_demo/p_01",
        interface_name="ClearingPort",
        operation="pull_debit",
        payload={"amount": "31.50", "flow_direction": "pull", "debit_secret": "DEBIT-SECRET-888"},
        handler=lambda p: {"ok": True},
    )
    # 2) Delivered non-monetary coordination message (no amount)
    relay.send_service_message(
        idempotency_key="clr-2",
        from_world_uri="world://person_demo/p_01",
        to_world_uri="world://corp_demo/ent_alpha",
        interface_name="NoticePort",
        operation="ack_status",
        payload={"note": "ping_secret_token"},
        handler=lambda p: {"ok": True},
    )
    # 3) Pending in-transit clearing (120.00)
    relay.send_service_message(
        idempotency_key="clr-3",
        from_world_uri="world://person_demo/p_01",
        to_world_uri="world://corp_demo/ent_alpha",
        interface_name="ClearingPort",
        operation="settle_transfer",
        payload={"amount": "120.00", "auth_token": "SECRET-PENDING-TOKEN"},
    )
    # 4) Unknown-outcome in-transit clearing (30.00)
    def _boom(_p: dict) -> dict:
        raise TimeoutError("link timeout")

    relay.send_service_message(
        idempotency_key="clr-4",
        from_world_uri="world://corp_demo/ent_alpha",
        to_world_uri="world://person_demo/p_01",
        interface_name="ClearingPort",
        operation="settle_transfer",
        payload={"amount": "30.00", "pin_code": "SECRET-PIN-777"},
        handler=_boom,
    )
    # 5) Definite reject + compensated (50.00 — MUST NOT count in settled or in-transit!)
    def _reject(_p: dict) -> dict:
        raise DefiniteRejectError("quota exceeded")

    m_rej, _ = relay.send_service_message(
        idempotency_key="clr-5",
        from_world_uri="world://corp_demo/ent_alpha",
        to_world_uri="world://person_demo/p_01",
        interface_name="ClearingPort",
        operation="settle_transfer",
        payload={"amount": "50.00", "secret_note": "SECRET-REJ-NOTE"},
        handler=_reject,
    )
    relay.mark_compensated(m_rej.message_id, note="auto reversed")

    ov1 = soc.overview(include_paths=False)
    cs = ov1["clearing_summary"]
    assert cs["total_messages"] == 6
    assert cs["delivered_count"] == 3
    assert cs["in_transit_count"] == 2
    assert cs["rejected_count"] == 1
    assert cs["settled_clearing_count"] == 2
    assert cs["settled_clearing_volume"] == "100.00"
    assert cs["in_transit_clearing_volume"] == "150.00"

    kpis = {k["label"]: k for k in ov1["macro_kpis"]}
    assert kpis["跨世界已清算总额"]["formatted_value"] == "¥100.00"
    assert kpis["跨世界已清算总额"]["subtitle"] == "2 笔资金 · 共 3 笔已达"
    assert kpis["在途清算金额"]["formatted_value"] == "¥150.00"
    assert kpis["在途清算金额"]["alert"] is True
    assert "2 笔在途 · 1 笔拒收退回" in kpis["在途清算金额"]["subtitle"]

    # Sanitization ratchet: ZERO secret payload fields leaked anywhere in overview / clearing_flows!
    dumped = json.dumps(ov1, ensure_ascii=False)
    for secret in ("AUTH-TOP-SECRET-999", "DEBIT-SECRET-888", "禁止泄露摘要", "ping_secret_token", "SECRET-PENDING-TOKEN", "SECRET-PIN-777", "SECRET-REJ-NOTE"):
        assert secret not in dumped, f"Arbitrary relay payload field leaked into society overview: {secret!r}"

    flows = ov1["clearing_flows"]
    assert len(flows) == 6
    allowed_keys = {
        "message_id",
        "from_world_uri",
        "to_world_uri",
        "from_display_name",
        "to_display_name",
        "flow_direction",
        "payer_world_uri",
        "payee_world_uri",
        "payer_display_name",
        "payee_display_name",
        "interface_name",
        "operation",
        "flow_kind",
        "status",
        "amount",
        "created_at",
        "updated_at",
    }
    for f in flows:
        assert set(f.keys()) == allowed_keys
        assert f["from_display_name"] in ("星海实体企业", "陈明远")
        assert f["to_display_name"] in ("星海实体企业", "陈明远")
        assert f["flow_kind"] == ("clearing" if f["amount"] else "collaboration")
    assert any(f["flow_kind"] == "collaboration" and not f["amount"] for f in flows)
    assert any(f["flow_kind"] == "clearing" and f["amount"] for f in flows)
    # Pull clearing swaps payer/payee to to -> from while preserving original from/to
    pull_flow = next(f for f in flows if f["operation"] == "pull_debit")
    assert pull_flow["flow_direction"] == "pull"
    assert pull_flow["from_display_name"] == "星海实体企业" and pull_flow["to_display_name"] == "陈明远"
    assert pull_flow["payer_display_name"] == "陈明远" and pull_flow["payee_display_name"] == "星海实体企业"
    assert pull_flow["payer_world_uri"] == "world://person_demo/p_01" and pull_flow["payee_world_uri"] == "world://corp_demo/ent_alpha"
    # Push clearing keeps payer=from, payee=to
    push_flow = next(f for f in flows if f["amount"] == "68.50")
    assert push_flow["flow_direction"] == "push"
    assert push_flow["payer_display_name"] == "星海实体企业" and push_flow["payee_display_name"] == "陈明远"
    # Non-monetary message has empty amount and empty flow_direction
    non_money = next(f for f in flows if f["operation"] == "ack_status")
    assert non_money["amount"] == "" and non_money["flow_direction"] == ""


def test_society_overview_enriches_binding_and_revocation_labels(tmp_path: Path) -> None:
    """DEF-002 ratchet: bindings & CRL revocations carry resolved display names, slot labels, and registration flags."""
    from openontology.runtime.relay import SQLiteFederationRelay
    from openontology.runtime.society import WorldSociety, _short_label
    from openontology.world import WorldBinding, WorldRef

    assert _short_label("Internal reviewer: 复核专员（门诊）", "FallbackRole") == "复核专员"
    assert _short_label("店长：负责门店经营", "FallbackRole") == "店长"
    assert _short_label("PlainEnglishRole", "FallbackRole") == "PlainEnglishRole"

    soc = WorldSociety(tmp_path / "soc_labels")
    relay = SQLiteFederationRelay(soc.relay_path)
    relay.register_world(
        WorldRef(world_uri="world://org_demo/site_alpha", display_name="星河体验店", kind="ontology"),
        runtime_module="dummy",
        db_path=str(tmp_path / "a.sqlite3"),
        provides={
            "category": "enterprise",
            "instance_id": "site_alpha",
            "roles": ["DeskClerkRole"],
            "role_labels": {"DeskClerkRole": "前台接待岗"},
        },
    )
    relay.register_world(
        WorldRef(world_uri="world://person_demo/u_01", display_name="林晚", kind="pooled_ontology"),
        runtime_module="dummy",
        db_path=str(tmp_path / "p.sqlite3"),
        provides={"public_profile": {"person_id": "U-01", "full_name": "林晚", "status": "active"}},
    )
    relay.upsert_binding(
        WorldBinding(
            binding_id="BND-LBL-1",
            host_world_uri="world://org_demo/site_alpha",
            slot_kind="role",
            slot_name="DeskClerkRole",
            bound_world_uri="world://person_demo/u_01",
            bound_display_name="林晚",
            status="active",
        )
    )
    relay.revoke_in_crl(
        revoker_world_uri="world://org_demo/site_alpha",
        host_world_uri="world://org_demo/site_alpha",
        bound_world_uri="world://person_demo/u_01",
        slot_name="DeskClerkRole",
        binding_id="BND-LBL-1",
        reason="岗位调整",
    )
    ov = soc.overview(include_paths=False)
    assert len(ov["bindings"]) == 1
    b = ov["bindings"][0]
    assert b["host_display_name"] == "星河体验店"
    assert b["bound_display_name"] == "林晚"
    assert b["slot_label"] == "前台接待岗"
    assert b["host_registered"] is True and b["bound_registered"] is True

    assert len(ov["revocations"]) == 1
    rv = ov["revocations"][0]
    assert rv["host_display_name"] == "星河体验店"
    assert rv["bound_display_name"] == "林晚"
    assert rv["revoked_by_display_name"] == "星河体验店"
    assert rv["slot_label"] == "前台接待岗"
    # Relay-only enterprise world also retains Chinese role label instead of falling back to raw role name
    ent = next(e for e in ov["enterprises"] if e["instance_id"] == "site_alpha")
    assert ent["roles"] == [{"name": "DeskClerkRole", "label": "前台接待岗"}]


def test_clearing_flow_direction_inferred_from_response_and_op_def011(tmp_path: Path) -> None:
    """DEF-011 ratchet: pull-debit clearing flows missing payload flow_direction infer payer->payee cleanly without leaking response/payload secrets."""
    from openontology.runtime.society import WorldSociety
    from openontology.world import WorldRef

    soc = WorldSociety(tmp_path / "soc_def011", workspace_root=REPO_ROOT)
    relay = soc.relay
    relay.register_world(
        WorldRef(world_uri="world://corp_demo/shop_01", display_name="示例门店", kind="ontology"),
        provides={"category": "enterprise", "instance_id": "shop_01"},
    )
    relay.register_world(
        WorldRef(world_uri="world://person_demo/p_buyer", display_name="买家张三", kind="ontology"),
        provides={"public_profile": {"person_id": "P-BUYER", "full_name": "买家张三", "status": "active"}},
    )

    # 1) Legacy delivered pull-debit missing flow_direction in payload, carrying `debited` in response
    relay.send_service_message(
        idempotency_key="def011-debited-legacy",
        from_world_uri="world://corp_demo/shop_01",
        to_world_uri="world://person_demo/p_buyer",
        interface_name="WalletPort",
        operation="collect_customer_payment",
        payload={"amount": "68.00", "payment_auth_code": "SECRET-PAYAUTH-01"},
        handler=lambda _p: {"ok": True, "debited": "68.00", "deposit_balance": "232.00", "secret_bal_note": "PRIVATE-BAL"},
    )
    # 2) Pending pull-debit missing both flow_direction and response
    relay.send_service_message(
        idempotency_key="def011-collect-pending",
        from_world_uri="world://corp_demo/shop_01",
        to_world_uri="world://person_demo/p_buyer",
        interface_name="WalletPort",
        operation="collect_customer_payment",
        payload={"amount": "15.00"},
    )
    # 3) Legacy delivered payroll credit missing flow_direction in payload, carrying `credited` in response
    relay.send_service_message(
        idempotency_key="def011-credit-legacy",
        from_world_uri="world://corp_demo/shop_01",
        to_world_uri="world://person_demo/p_buyer",
        interface_name="WalletPort",
        operation="receive_payroll_credit",
        payload={"amount": "100.00"},
        handler=lambda _p: {"ok": True, "credited": "100.00"},
    )
    # 4) Explicit custom op with no debit/credit keyword but response `debited`
    relay.send_service_message(
        idempotency_key="def011-resp-only",
        from_world_uri="world://corp_demo/shop_01",
        to_world_uri="world://person_demo/p_buyer",
        interface_name="ClearingPort",
        operation="settle_order",
        payload={"amount": "22.50"},
        handler=lambda _p: {"ok": True, "debited": "22.50"},
    )

    ov = soc.overview(include_paths=False)
    dumped = json.dumps(ov, ensure_ascii=False)
    for secret in ("SECRET-PAYAUTH-01", "PRIVATE-BAL", "232.00"):
        assert secret not in dumped, f"Secret leaked into overview: {secret!r}"

    flows = {f["amount"]: f for f in ov["clearing_flows"]}
    assert flows["68.00"]["flow_direction"] == "pull"
    assert flows["68.00"]["payer_display_name"] == "买家张三"
    assert flows["68.00"]["payee_display_name"] == "示例门店"

    assert flows["15.00"]["flow_direction"] == "pull"
    assert flows["15.00"]["payer_display_name"] == "买家张三"
    assert flows["15.00"]["payee_display_name"] == "示例门店"

    assert flows["100.00"]["flow_direction"] == "push"
    assert flows["100.00"]["payer_display_name"] == "示例门店"
    assert flows["100.00"]["payee_display_name"] == "买家张三"

    assert flows["22.50"]["flow_direction"] == "pull"
    assert flows["22.50"]["payer_display_name"] == "买家张三"
    assert flows["22.50"]["payee_display_name"] == "示例门店"


def test_explicit_instance_id_rejects_traversal_and_special_chars_def008(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DEF-008 ratchet: explicit instance_id containing path traversal, spaces, or special chars MUST fail with INVALID_INSTANCE_ID instead of silent sanitization."""
    monkeypatch.delenv("OO_FEDERATION_RELAY_DB", raising=False)
    monkeypatch.delenv("OO_FEDERATION_RELAY_MODE", raising=False)
    soc_dir = tmp_path / "soc_id_val"
    srv = create_m0_mcp_server(allow_admin=True, society_dir=soc_dir, workspace_root=REPO_ROOT)
    try:
        for bad_id in ("../bad id!", "foo/bar", "bad id", "-lead", "_lead", "a.b", "<script>", "a" * 49):
            res = srv.call_tool(
                "world_ops",
                {
                    "op": "instantiate_world",
                    "ontology_ids": ["workspace:person_clockin_demo"],
                    "instance_id": bad_id,
                    "display_name": "非法编号测试",
                },
            )
            assert not res["ok"] and res.get("error") == "INVALID_INSTANCE_ID", (bad_id, res)
        assert not (soc_dir / "worlds" / "bad_id").exists()
        ov = srv.call_tool("world_ops", {"op": "society_overview"})
        assert ov["ok"] and ov["data"]["society"]["counts"]["enterprises"] == 0

        # Valid explicit ID (mixed case allowed, normalized to lowercase slug) and empty auto-generated ID both succeed
        ok_explicit = srv.call_tool(
            "world_ops",
            {
                "op": "instantiate_world",
                "ontology_ids": ["workspace:person_clockin_demo"],
                "instance_id": "Shop_01",
                "display_name": "合法编号门店",
            },
        )
        assert ok_explicit["ok"] and ok_explicit["data"]["world"]["instance_id"] == "shop_01", ok_explicit

        ok_auto = srv.call_tool(
            "world_ops",
            {
                "op": "instantiate_world",
                "ontology_ids": ["workspace:person_clockin_demo"],
                "instance_id": "",
                "display_name": "AutoGen Shop!",
            },
        )
        assert ok_auto["ok"] and ok_auto["data"]["world"]["instance_id"] == "autogen_shop", ok_auto
    finally:
        srv.session_manager.close_all()


def test_public_portal_isolation_and_fail_closed_session_guard_def009(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DEF-009 ratchet: open_society_world(surface='public') strips society/other sessions, blocks cross-world hops & counter_set_mode, and invalid session_id fails closed."""
    monkeypatch.delenv("OO_FEDERATION_RELAY_DB", raising=False)
    monkeypatch.delenv("OO_FEDERATION_RELAY_MODE", raising=False)
    soc_dir = tmp_path / "soc_def009"
    srv = create_m0_mcp_server(allow_admin=True, society_dir=soc_dir, workspace_root=REPO_ROOT)
    try:
        w1 = srv.call_tool(
            "world_ops",
            {"op": "instantiate_world", "ontology_ids": ["workspace:person_clockin_demo"], "instance_id": "shop_pub_1", "display_name": "公开隔离测试店"},
        )
        assert w1["ok"], w1
        staff = srv.call_tool("world_ops", {"op": "open_society_world", "instance_id": "shop_pub_1"})
        assert staff["ok"], staff
        staff_sid = staff["data"]["session_id"]

        pub = srv.call_tool("world_ops", {"op": "open_society_world", "instance_id": "shop_pub_1", "surface": "public"})
        assert pub["ok"], pub
        pub_sid = pub["data"]["session_id"]
        assert pub["data"]["society"] is None, "Public portal open response MUST NOT include society overview"
        assert [s["session_id"] for s in pub["data"]["sessions"]] == [pub_sid], "Public portal MUST NOT leak internal staff sessions"
        assert staff_sid != pub_sid

        # Public session blocked from hopping to another world even with surface='public', and from counter_set_mode
        for blocked_args, expected_code in (
            ({"session_id": pub_sid, "op": "society_overview"}, "SURFACE_PRIVILEGE_FORBIDDEN"),
            ({"session_id": pub_sid, "op": "open_society_world", "instance_id": "shop_pub_1", "surface": "public"}, "SURFACE_PRIVILEGE_FORBIDDEN"),
            ({"session_id": pub_sid, "op": "open_society_world", "instance_id": "shop_pub_1", "surface": "role"}, "SURFACE_PRIVILEGE_FORBIDDEN"),
            ({"session_id": pub_sid, "op": "delete_society_world", "instance_id": "shop_pub_1"}, "SURFACE_PRIVILEGE_FORBIDDEN"),
            ({"session_id": pub_sid, "op": "instantiate_world", "ontology_ids": ["workspace:person_clockin_demo"]}, "SURFACE_PRIVILEGE_FORBIDDEN"),
            ({"session_id": pub_sid, "op": "counter_set_mode", "public_role": "CounterDeskRole", "handler_mode": "human"}, "COUNTER_STAFF_FORBIDDEN"),
        ):
            r = srv.call_tool("world_ops", blocked_args)
            assert not r["ok"] and r.get("error") == expected_code, (blocked_args, r)

        # Invalid/unknown session_id fails closed with SURFACE_PRIVILEGE_FORBIDDEN (never defaults to role)
        for bad_op in ("society_overview", "list_ontology_registry", "instantiate_world", "open_society_world", "delete_society_world", "counter_set_mode"):
            r = srv.call_tool("world_ops", {"session_id": "m0_nonexistent_bad", "op": bad_op})
            assert not r["ok"] and r.get("error") == "SURFACE_PRIVILEGE_FORBIDDEN", (bad_op, r)
    finally:
        srv.session_manager.close_all()
