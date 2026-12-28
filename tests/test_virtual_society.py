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
            {"runtime_module": CAFE_RUNTIME, "role": "BaristaRole", "mode": "live", "db_path": str(cafe_db)},
        )
        assert res_cafe["ok"], res_cafe
        cafe_sid = res_cafe["data"]["session_id"]
        assert res_cafe["data"]["actor"]["actor_id"] == "human:barista_default", "Must auto-bind sole default human barista"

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
        if "workspace:cn_tax_authority" in by_id:
            assert by_id["workspace:cn_tax_authority"]["category"] == "institution"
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
