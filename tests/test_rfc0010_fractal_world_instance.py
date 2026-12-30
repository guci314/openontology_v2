"""Comprehensive Tests for RFC-0010 v2 Fractal WorldInstance, Authoritative CRL, 3-Way Settlement & Paired Sandbox."""

from __future__ import annotations

from decimal import Decimal
import json
from pathlib import Path
from typing import ClassVar

import pytest

from openontology import (
    Actor,
    Entity,
    EventContract,
    EventInterface,
    GovernanceViolationError,
    LOCAL_WORLD_NAMESPACE,
    Ontology,
    PermissionDeniedError,
    Role,
    Service,
    TxContext,
    WorldRef,
    field,
    make_local_world_uri,
    make_world_uri,
    op,
)
from openontology.mcp.m0_tools import create_m0_mcp_server
from openontology.runtime import (
    DefiniteRejectError,
    ObjectWorldInstance,
    OntologyRuntime,
    OntologyWorldInstance,
    SQLiteFederationRelay,
)


def _make_minimal_org_ontology(name: str, role_name: str) -> tuple[Ontology, type[Entity], type[Service], type[Role]]:
    onto = Ontology(name, description=f"Minimal test org {name}")

    @onto.entity(kind="document")
    class UnitDoc(Entity):
        doc_id: str = field(primary_key=True)
        note: str = field(default="")

    @onto.service
    class UnitService(Service):
        @op(roles=(role_name, "admin"))
        def write_note(self, tx: TxContext, doc_id: str, note: str) -> str:
            doc = tx.get(UnitDoc, doc_id)
            if doc is None:
                doc = UnitDoc(doc_id=doc_id, note=note)
                tx.add(doc)
            else:
                doc.note = note
            return doc.doc_id

    @onto.role
    class UnitRole(Role):
        allowed_actions: ClassVar[tuple[str, ...]] = ("UnitService.write_note",)

    UnitRole.__name__ = role_name
    onto.roles[role_name] = onto.roles.pop("UnitRole")
    return onto, UnitDoc, UnitService, UnitRole


def test_m2_v2_worldref_derivation_suspend_vs_revoke_and_non_transitive_grants() -> None:
    # 1. Canonical URI derivation & reserved _local namespace (P2)
    ref_onto = WorldRef(world_uri="world://demo_org/inst_99", display_name="Demo")
    assert ref_onto.ontology_name == "demo_org" and ref_onto.instance_id == "inst_99"
    ref_leaf = WorldRef.for_leaf("barista:01", display_name="本地咖啡师", kind="human")
    assert ref_leaf.world_uri.startswith(f"world://{LOCAL_WORLD_NAMESPACE}/")
    assert ref_leaf.ontology_name == "" and ref_leaf.instance_id == "human:barista:01"
    assert make_local_world_uri("x").startswith("world://_local/")

    # 2. Reserved ObjectWorldInstance facade works without touching WorldBinding policy slots (P1-3)
    pricing_obj = ObjectWorldInstance(
        object_id="pricing_v1",
        display_name="本地定价器",
        service_interfaces={"Pricing": {"calc": lambda x: int(x) * 2}},
        events=(EventInterface(name="PricingEvt", events=(EventContract(topic="pricing.v1"),)),),
    )
    assert pricing_obj.invoke_service("Pricing", "calc", {"x": 21}) == 42

    group_onto, _gdoc, _gsvc, _grole = _make_minimal_org_ontology("group_hq", "BranchRole")
    store_onto, _sdoc, ssvc, _srole = _make_minimal_org_ontology("branch_store", "OperatorRole")
    group_rt = OntologyRuntime(group_onto, world_uri="world://group_hq/hq_01")
    store_rt = OntologyRuntime(store_onto, world_uri="world://branch_store/store_01")
    try:
        worker_uri = make_world_uri("subject_pool", "W-01")
        # Pending -> blocked until accepted (P1-7)
        b_store = store_rt.world_bindings.bind(
            slot_kind="role",
            slot_name="OperatorRole",
            bound_world_uri=worker_uri,
            bound_display_name="张明",
            bound_kind="pooled_ontology",
            acceptance_mode="bilateral",
            actor_id="subject:W-01",
        )
        assert b_store.status == "pending"
        with pytest.raises(PermissionDeniedError) as exc_pend:
            store_rt.osdk(Actor(actor_id="subject:W-01", role="OperatorRole")).services.invoke(
                ssvc, "write_note", doc_id="D-1", note="before accept"
            )
        assert exc_pend.value.code == "ACTOR_DISABLED"

        # Accept -> active
        assert store_rt.world_bindings.accept(b_store.binding_id).status == "active"
        store_rt.osdk(Actor(actor_id="subject:W-01", role="OperatorRole")).services.invoke(
            ssvc, "write_note", doc_id="D-1", note="active ok"
        )

        # Suspend -> ACTOR_DISABLED, AND reversible via accept() (P0-5!)
        assert store_rt.world_bindings.suspend(b_store.binding_id, reason="休假暂停").status == "suspended"
        with pytest.raises(PermissionDeniedError) as exc_sus:
            store_rt.osdk(Actor(actor_id="subject:W-01", role="OperatorRole")).services.invoke(
                ssvc, "write_note", doc_id="D-2", note="while suspended"
            )
        assert exc_sus.value.code == "ACTOR_DISABLED"
        assert store_rt.world_bindings.accept(b_store.binding_id).status == "active"
        store_rt.osdk(Actor(actor_id="subject:W-01", role="OperatorRole")).services.invoke(
            ssvc, "write_note", doc_id="D-2", note="resumed ok"
        )

        # Strict Non-Transitive Capability Grant: Group -> Store -> Worker
        group_rt.world_bindings.bind(
            slot_kind="role",
            slot_name="BranchRole",
            bound_world_uri=store_rt.world_uri,
            bound_display_name="一号门店",
            bound_kind="ontology",
        )
        assert group_rt.world_bindings.is_active_role_grant(store_rt.world_uri, "BranchRole") is True
        assert store_rt.world_bindings.is_active_role_grant(worker_uri, "OperatorRole") is True
        assert group_rt.world_bindings.is_active_role_grant(worker_uri, "BranchRole") is False

        # Terminal revoke -> BINDING_REVOKED (with legacy_code=ACTOR_DISABLED) & irreversible!
        assert store_rt.world_bindings.revoke(b_store.binding_id, reason="正式解约").status == "revoked"
        with pytest.raises(PermissionDeniedError) as exc_rev:
            store_rt.osdk(Actor(actor_id="subject:W-01", role="OperatorRole")).services.invoke(
                ssvc, "write_note", doc_id="D-3", note="after revoke"
            )
        assert exc_rev.value.code == "BINDING_REVOKED"
        assert "ACTOR_DISABLED" in str(exc_rev.value)
        with pytest.raises(GovernanceViolationError):
            store_rt.world_bindings.accept(b_store.binding_id)

        owi = OntologyWorldInstance(store_rt)
        assert any(s.slot_kind == "role" and s.slot_name == "OperatorRole" and s.grants_internal_osdk for s in owi.describe_slots())
    finally:
        store_rt.close()
        group_rt.close()


def test_relay_crl_anti_forgery_three_way_settlement_and_quiesced_clone(tmp_path: Path) -> None:
    live_relay = SQLiteFederationRelay(tmp_path / "live" / "relay.sqlite3", shared_secret="hmac-test-key")
    host_u = "world://org_a/default"
    bound_u = "world://person_pool/P-1"
    evil_u = "world://evil_third_party/X"

    # 1. P0-4 Anti-Forgery: third-party world MUST NOT revoke another pair's binding in CRL!
    with pytest.raises(GovernanceViolationError) as exc_forgery:
        live_relay.revoke_in_crl(
            revoker_world_uri=evil_u,
            host_world_uri=host_u,
            bound_world_uri=bound_u,
            slot_name="StaffRole",
        )
    assert exc_forgery.value.code == "REVOCATION_UNAUTHORIZED"
    assert live_relay.is_revoked_in_crl(host_world_uri=host_u, bound_world_uri=bound_u, slot_name="StaffRole") is None

    # Legitimate bound world writes CRL -> synchronous lookup hits immediately (P0-1)
    live_relay.revoke_in_crl(
        revoker_world_uri=bound_u,
        host_world_uri=host_u,
        bound_world_uri=bound_u,
        slot_name="StaffRole",
        reason="voluntary_resign",
    )
    hit = live_relay.is_revoked_in_crl(host_world_uri=host_u, bound_world_uri=bound_u, slot_name="StaffRole")
    assert hit is not None and hit["revoked_by"] == bound_u

    # 2. P0-2 Strict 3-Way Settlement: unknown_outcome MUST FORBID compensation, retry recovers cleanly!
    calls = {"n": 0}

    def _flaky_timeout(payload: dict) -> dict:
        calls["n"] += 1
        if calls["n"] == 1:
            raise TimeoutError("simulated transient network timeout")
        return {"settled": payload["amount"]}

    m_unk, dup = live_relay.send_service_message(
        idempotency_key="IDEM-TIMEOUT-1",
        from_world_uri=host_u,
        to_world_uri=bound_u,
        interface_name="Payroll",
        operation="credit",
        payload={"amount": "100.00"},
        handler=_flaky_timeout,
    )
    assert dup is False and m_unk.status == "unknown_outcome"
    # Compensation on unknown_outcome MUST BE FORBIDDEN!
    with pytest.raises(GovernanceViolationError) as exc_comp:
        live_relay.mark_compensated(m_unk.message_id)
    assert exc_comp.value.code == "COMPENSATION_FORBIDDEN_ON_UNKNOWN_OUTCOME"

    # Retrying with the EXACT same idempotency_key recovers to delivered (and subsequent retry is cached!)
    m_ok, dup2 = live_relay.send_service_message(
        idempotency_key="IDEM-TIMEOUT-1",
        from_world_uri=host_u,
        to_world_uri=bound_u,
        interface_name="Payroll",
        operation="credit",
        payload={"amount": "100.00"},
        handler=_flaky_timeout,
    )
    assert dup2 is True and m_ok.status == "delivered" and m_ok.response == {"settled": "100.00"}
    assert calls["n"] == 2
    m_cached, dup3 = live_relay.send_service_message(
        idempotency_key="IDEM-TIMEOUT-1",
        from_world_uri=host_u,
        to_world_uri=bound_u,
        interface_name="Payroll",
        operation="credit",
        payload={"amount": "100.00"},
        handler=_flaky_timeout,
    )
    assert dup3 is True and m_cached.status == "delivered" and calls["n"] == 2

    # DefiniteRejectError marks definite_reject -> compensation IS permitted!
    def _reject(_payload: dict) -> dict:
        raise DefiniteRejectError("account archived", code="ACCOUNT_ARCHIVED")

    m_rej, _ = live_relay.send_service_message(
        idempotency_key="IDEM-REJECT-1",
        from_world_uri=host_u,
        to_world_uri=bound_u,
        interface_name="Payroll",
        operation="credit",
        payload={"amount": "50.00"},
        handler=_reject,
    )
    assert m_rej.status == "definite_reject"
    m_comp = live_relay.mark_compensated(m_rej.message_id, note="refunded")
    assert m_comp.status == "compensated"

    # 3. P0-3 Quiesced clone isolates sandbox relay from live relay
    live_relay.publish_event(topic="t1", publisher_world_uri=host_u, payload={"k": 1}, event_id="E-LIVE")
    sb_relay = live_relay.clone_to(tmp_path / "sandbox" / "relay.sqlite3")
    sb_relay.publish_event(topic="t1", publisher_world_uri=host_u, payload={"k": 2}, event_id="E-SB")
    assert len(sb_relay.poll_events(topic="t1", consumer_world_uri="c1")) == 2
    assert len(live_relay.poll_events(topic="t1", consumer_world_uri="c1")) == 1


def test_cross_world_workbench_full_v2_lifecycle_in_transit_crl_and_paired_sandbox(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End-to-end cross-process M0 MCP dual-world verification of all RFC-0010 v2 guarantees."""
    relay_db = tmp_path / "relay.sqlite3"
    np_db = tmp_path / "natural_persons.sqlite3"
    cafe_db = tmp_path / "mini_cafe.sqlite3"
    monkeypatch.setenv("OO_FEDERATION_RELAY_DB", str(relay_db))

    srv = create_m0_mcp_server(allow_admin=True, switcher_mode="directory")
    try:
        # 1. Open Natural Person world (Steward) & Mini Cafe world (default Barista) in separate M0 workers
        r_steward = srv.call_tool(
            "open_session",
            {
                "runtime_module": "openontology_stdlib.natural_person_runtime",
                "role": "PersonRegistrySteward",
                "actor_id": "human:registry_steward",
                "mode": "live",
                "db_path": str(np_db),
            },
        )
        assert r_steward["ok"] is True, r_steward
        sid_steward = r_steward["data"]["session_id"]

        r_cafe = srv.call_tool(
            "open_session",
            {
                "runtime_module": "examples.person_clockin_demo.runtime.clockin_demo_runtime",
                "role": "StoreManagerRole",
                "actor_id": "human:manager_default",
                "mode": "live",
                "db_path": str(cafe_db),
            },
        )
        assert r_cafe["ok"] is True, r_cafe
        sid_cafe = r_cafe["data"]["session_id"]

        # 2. Register Zhang San (200.00) & Li Si (500.00) via Natural Person workbench
        for pid, name, dep in (("P-ZHANG", "张三", "200.00"), ("P-LI", "李四", "500.00")):
            res = srv.call_tool(
                "invoke_action",
                {
                    "session_id": sid_steward,
                    "action": "NaturalPersonService.register_person",
                    "params": {"person_id": pid, "full_name": name, "skill_tier": "skilled", "initial_deposit": dep},
                },
            )
            assert res["ok"] is True, res

        # 2b. Ratchet (Biz-UAT P0-1): PersonRegistrySteward (rls_unscoped=True) MUST see P-ZHANG & P-LI in Switcher roster!
        st_dir = srv.call_tool("world_ops", {"session_id": sid_steward, "op": "identity_directory"})
        assert st_dir["ok"] is True, st_dir
        np_roles = (st_dir["data"].get("roster") or {}).get("internal_roles") or []
        np_role_entry = next((r for r in np_roles if r.get("role") == "NaturalPersonRole"), None)
        assert np_role_entry is not None
        roster_aids = {a["actor_id"] for a in np_role_entry.get("actors") or ()}
        assert {"person:P-ZHANG", "person:P-LI"}.issubset(roster_aids), roster_aids

        # 3. Verify public non-sensitive candidate search (ZERO deposit leakage & Chinese headers!)
        cand = srv.call_tool(
            "call_readonly_service",
            {
                "session_id": sid_cafe,
                "service": "WorkerDirectoryInterface",
                "operation": "list_available_workers",
                "params": {"query": "张"},
            },
        )
        assert cand["ok"] is True, cand
        dumped_cand = json.dumps(cand["data"], ensure_ascii=False)
        assert "P-ZHANG" in dumped_cand and "200.00" not in dumped_cand

        # 4. Open register (1000.00) + Hire handshake (PENDING -> ACTIVE) + Reject nonexistent person (P1-7)
        open_reg = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_cafe,
                "action": "CafeCounterService.open_register",
                "params": {"shop_name": "巷口极简咖啡店", "opening_cash": "1000.00"},
            },
        )
        assert open_reg["ok"] is True, open_reg
        reg_id = open_reg["data"]["result"]["return_value"]["收银台编号"]

        # Hiring non-existent P-NOPE -> definite_reject -> assignment transitions PENDING -> REJECTED!
        hire_nope = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_cafe,
                "action": "CafeCounterService.hire_federated_barista",
                "params": {"person_id": "P-NOPE", "barista_name": "不存在", "hourly_wage": "25.00"},
            },
        )
        assert hire_nope["ok"] is True
        asgn_nope = hire_nope["data"]["result"]["return_value"]["聘任单编号"]
        q_nope = srv.call_tool(
            "query_objects",
            {"session_id": sid_cafe, "entity": "BaristaAssignment", "where": {"assignment_id": asgn_nope}},
        )
        assert q_nope["data"]["items"][0]["status"] == "REJECTED"

        # Hiring Zhang San & Li Si -> remote acceptance receipt flips PENDING -> ACTIVE!
        hire_z = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_cafe,
                "action": "CafeCounterService.hire_federated_barista",
                "params": {"person_id": "P-ZHANG", "barista_name": "张三", "hourly_wage": "25.00"},
            },
        )
        assert hire_z["ok"] is True, hire_z
        asgn_z = hire_z["data"]["result"]["return_value"]["聘任单编号"]
        q_z_asgn = srv.call_tool(
            "query_objects",
            {"session_id": sid_cafe, "entity": "BaristaAssignment", "where": {"assignment_id": asgn_z}},
        )
        assert q_z_asgn["data"]["items"][0]["status"] == "ACTIVE"

        hire_l = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_cafe,
                "action": "CafeCounterService.hire_federated_barista",
                "params": {"person_id": "P-LI", "barista_name": "李四", "hourly_wage": "25.00"},
            },
        )
        assert hire_l["ok"] is True
        asgn_l = hire_l["data"]["result"]["return_value"]["聘任单编号"]

        # 5. Open Zhang San's Cafe Barista session FIRST -> Ratchet (P0-1): lazy cross-world linked_identities
        #    MUST discover Zhang San's personal world identity even BEFORE his personal session is opened!
        r_z_cafe = srv.call_tool(
            "open_session",
            {
                "runtime_module": "examples.person_clockin_demo.runtime.clockin_demo_runtime",
                "role": "BaristaRole",
                "actor_id": "person:P-ZHANG",
                "mode": "live",
                "db_path": str(cafe_db),
            },
        )
        assert r_z_cafe["ok"] is True, r_z_cafe
        sid_z_cafe = r_z_cafe["data"]["session_id"]

        z_cafe_dir = srv.call_tool("world_ops", {"session_id": sid_z_cafe, "op": "identity_directory"})
        assert z_cafe_dir["ok"] is True
        lazy_links = z_cafe_dir["data"]["linked_identities"]
        assert any(
            l.get("ontology") == "std_natural_person" and l.get("actor_id") == "person:P-ZHANG" and l.get("is_lazy") is True
            for l in lazy_links
        ), lazy_links

        # Now open Zhang San's personal world session & verify active cross-world linked identity + RLS
        r_z_np = srv.call_tool(
            "open_session",
            {
                "runtime_module": "openontology_stdlib.natural_person_runtime",
                "role": "NaturalPersonRole",
                "actor_id": "person:P-ZHANG",
                "mode": "live",
                "db_path": str(np_db),
            },
        )
        assert r_z_np["ok"] is True, r_z_np
        sid_z_np = r_z_np["data"]["session_id"]

        z_dir = srv.call_tool("world_ops", {"session_id": sid_z_np, "op": "identity_directory"})
        assert z_dir["ok"] is True
        assert any(s["session_id"] == sid_z_cafe for s in z_dir["data"]["linked_identities"])
        q_li = srv.call_tool(
            "query_objects",
            {"session_id": sid_z_np, "entity": "PersonBalanceSheet", "where": {"person_id": "P-LI"}},
        )
        assert q_li["ok"] is True and q_li["data"]["count"] == 0

        # Ratchet (DSH P0-1 & P1-1): list_bindings enforces RLS isolation for P-ZHANG & returns can_manage=False + Chinese slot_label
        z_binds = srv.call_tool("world_ops", {"session_id": sid_z_np, "op": "list_bindings", "include_disabled": True})
        assert z_binds["ok"] is True
        assert z_binds["data"]["can_manage"] is False
        assert not any("P-LI" in str(b.get("bound_world_uri", "")) or b.get("rls_tags", {}).get("person_id") == "P-LI" for b in z_binds["data"]["bindings"])
        cafe_binds = srv.call_tool("world_ops", {"session_id": sid_cafe, "op": "list_bindings"})
        assert cafe_binds["ok"] is True and cafe_binds["data"]["can_manage"] is False
        bind_dirs = {b.get("direction") for b in cafe_binds["data"]["bindings"]}
        assert {"inward", "requires"}.issubset(bind_dirs), cafe_binds["data"]["bindings"]
        assert all(b.get("direction") in ("inward", "requires") and b.get("slot_label") for b in cafe_binds["data"]["bindings"])

        # 6. Zhang San clocks in & brews oat latte (35.00) in Cafe under person:P-ZHANG -> Cafe cash 1035.00
        clock_in_res = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_z_cafe,
                "action": "CafeCounterService.clock_in",
                "params": {"register_id": reg_id, "assignment_id": asgn_z},
            },
        )
        assert clock_in_res["ok"] is True, clock_in_res
        ord_res = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_z_cafe,
                "action": "CafeCounterService.place_order",
                "params": {"register_id": reg_id, "customer_name": "王女士", "drink_name": "燕麦拿铁", "price": "35.00"},
            },
        )
        oid = ord_res["data"]["result"]["return_value"]["订单编号"]
        brew_res = srv.call_tool(
            "invoke_action",
            {"session_id": sid_z_cafe, "action": "CafeCounterService.brew_and_serve", "params": {"order_id": oid}},
        )
        assert brew_res["ok"] is True and brew_res["data"]["result"]["return_value"]["出杯咖啡师"] == "person:P-ZHANG"

        # 7. P0-2 In-Transit -> Settled Wage Remittance (135.00): 0.00 dual-world conservation!
        pay_z = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_cafe,
                "action": "CafeCounterService.remit_barista_wage",
                "params": {"register_id": reg_id, "assignment_id": asgn_z, "amount": "135.00"},
            },
        )
        assert pay_z["ok"] is True, pay_z
        rem_z_id = pay_z["data"]["result"]["return_value"]["发薪清算单号"]
        q_rem_z = srv.call_tool(
            "query_objects",
            {"session_id": sid_cafe, "entity": "WageRemittance", "where": {"remittance_id": rem_z_id}},
        )
        assert q_rem_z["data"]["items"][0]["status"] == "SETTLED"
        sum_cafe = srv.call_tool(
            "call_readonly_service",
            {"session_id": sid_cafe, "service": "CafeCounterService", "operation": "query_shop_summary", "params": {"register_id": reg_id}},
        )["data"]["result"]
        assert sum_cafe["当前现金余额（元）"] == "900.00"
        assert sum_cafe["累计已发工资（元）"] == "135.00"
        assert sum_cafe["在途待清算工资（元）"] == "0.00"

        z_bs = srv.call_tool(
            "query_objects",
            {"session_id": sid_z_np, "entity": "PersonBalanceSheet", "where": {"person_id": "P-ZHANG"}},
        )
        assert Decimal(str(z_bs["data"]["items"][0]["deposit_balance"])) == Decimal("335.00")

        # 8. P0-2 Definite-Reject Compensation + Ratchet (X-Ray P0 zero DEAD_LETTER):
        #    mark Li Si insolvent -> remit 100.00 -> REJECTED_REFUNDED, cash stays 900.00, ZERO DEAD_LETTER!
        assert srv.call_tool(
            "invoke_action",
            {"session_id": sid_steward, "action": "NaturalPerson.mark_insolvent", "params": {"person_id": "P-LI"}},
        )["ok"] is True
        pay_l = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_cafe,
                "action": "CafeCounterService.remit_barista_wage",
                "params": {"register_id": reg_id, "assignment_id": asgn_l, "amount": "100.00"},
            },
        )
        rem_l_id = pay_l["data"]["result"]["return_value"]["发薪清算单号"]
        q_rem_l = srv.call_tool(
            "query_objects",
            {"session_id": sid_cafe, "entity": "WageRemittance", "where": {"remittance_id": rem_l_id}},
        )
        assert q_rem_l["data"]["items"][0]["status"] == "REJECTED_REFUNDED"
        sum_cafe2 = srv.call_tool(
            "call_readonly_service",
            {"session_id": sid_cafe, "service": "CafeCounterService", "operation": "query_shop_summary", "params": {"register_id": reg_id}},
        )["data"]["result"]
        assert sum_cafe2["当前现金余额（元）"] == "900.00"
        assert sum_cafe2["在途待清算工资（元）"] == "0.00"
        # Ratchet (Meta-Auditor VETO #1): committed card & outbox result_json MUST carry exact non-empty refunded cash!
        pay_l_card = pay_l["data"]["card"]
        assert "对端拒收已处理" in pay_l_card["title"], pay_l_card["title"]
        ob_res_card = pay_l_card["payload"]["staged_outbox"][0]["outbox_result"]
        assert ob_res_card["outcome"] == "rejected_compensated"
        assert ob_res_card["details"]["退回后现金余额（元）"] == "900.00", ob_res_card

        # Ratchet (X-Ray P0): ZERO outbox DEAD_LETTER / FAILED rows, non-empty outbox result_json, & ZERO DLQ WorkItems!
        import sqlite3 as _sq
        with _sq.connect(str(cafe_db)) as _conn:
            dead_rows = _conn.execute(
                "SELECT call_id, status FROM ontology_outbox WHERE status IN ('DEAD_LETTER', 'FAILED')"
            ).fetchall()
            pay_l_ob = _conn.execute(
                "SELECT result_json FROM ontology_outbox WHERE call_id = ?",
                (f"PAY-{rem_l_id}",),
            ).fetchone()
        assert dead_rows == [], dead_rows
        assert pay_l_ob is not None and '"退回后现金余额（元）": "900.00"' in pay_l_ob[0], pay_l_ob
        wi_cafe = srv.call_tool("work_items", {"session_id": sid_cafe, "op": "inbox"})
        assert wi_cafe["ok"] is True
        dlq_items = [it for it in (wi_cafe["data"].get("items") or []) if str(it.get("item_id", "")).startswith("DLQ-")]
        assert dlq_items == [], dlq_items

        # Ratchet (Biz-UAT P0-2 & Meta-Auditor VETO #2): archiving P-LI auto-terminates link & records accurate non-resignation reason!
        assert srv.call_tool(
            "invoke_action",
            {"session_id": sid_steward, "action": "NaturalPerson.archive", "params": {"person_id": "P-LI"}},
        )["ok"] is True
        li_links = srv.call_tool(
            "query_objects",
            {"session_id": sid_steward, "entity": "PersonEmploymentLink", "where": {"person_id": "P-LI"}},
        )
        assert all(lk["status"] == "terminated" for lk in li_links["data"]["items"])
        # Trigger cafe sync & verify EMP for Li Si shows 注销归档/终止聘任 (NOT 主动辞职!)
        q_l_asgn = srv.call_tool(
            "query_objects",
            {"session_id": sid_cafe, "entity": "BaristaAssignment", "where": {"assignment_id": asgn_l}},
        )
        # Touch an actor read so _RelaySyncedActorDirectory syncs events
        srv.call_tool("world_ops", {"session_id": sid_cafe, "op": "list_bindings"})
        q_l_asgn = srv.call_tool(
            "query_objects",
            {"session_id": sid_cafe, "entity": "BaristaAssignment", "where": {"assignment_id": asgn_l}},
        )
        assert q_l_asgn["data"]["items"][0]["status"] == "REVOKED"
        assert "注销归档" in q_l_asgn["data"]["items"][0]["dismiss_reason"]
        assert "主动辞职" not in q_l_asgn["data"]["items"][0]["dismiss_reason"]

        # 9. P0-3 Single-World Sandbox Isolation: opening single-world sandbox MUST NOT touch live relay or live Zhang deposit!
        r_sb_single = srv.call_tool(
            "open_session",
            {
                "runtime_module": "examples.person_clockin_demo.runtime.clockin_demo_runtime",
                "role": "StoreManagerRole",
                "actor_id": "human:manager_default",
                "mode": "sandbox",
                "db_path": str(cafe_db),
            },
        )
        assert r_sb_single["ok"] is True
        sid_sb_single = r_sb_single["data"]["session_id"]
        assert srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_sb_single,
                "action": "CafeCounterService.remit_barista_wage",
                "params": {"register_id": reg_id, "assignment_id": asgn_z, "amount": "50.00"},
            },
        )["ok"] is True
        # Live Zhang deposit MUST remain strictly 335.00 (NOT 385.00!)
        z_bs_live = srv.call_tool(
            "query_objects",
            {"session_id": sid_z_np, "entity": "PersonBalanceSheet", "where": {"person_id": "P-ZHANG"}},
        )
        assert Decimal(str(z_bs_live["data"]["items"][0]["deposit_balance"])) == Decimal("335.00")

        # 10. P0-1 & P1-8 Unilateral Resignation -> Authoritative CRL -> ZERO-WINDOW BINDING_REVOKED (zero callback loop!)
        links_z = srv.call_tool(
            "query_objects",
            {"session_id": sid_z_np, "entity": "PersonEmploymentLink", "where": {"person_id": "P-ZHANG", "status": "active"}},
        )
        assert links_z["data"]["count"] == 1
        link_id = links_z["data"]["items"][0]["link_id"]
        assert links_z["data"]["items"][0]["binding_id"] == asgn_z

        resign = srv.call_tool(
            "invoke_action",
            {"session_id": sid_z_np, "action": "PersonEmploymentLink.resign", "params": {"link_id": link_id}},
        )
        assert resign["ok"] is True, resign

        # Immediately invoke on Zhang San's stale Cafe worker subprocess -> synchronous CRL check blocks with BINDING_REVOKED!
        ghost = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_z_cafe,
                "action": "CafeCounterService.place_order",
                "params": {"register_id": reg_id, "customer_name": "幽灵测试", "drink_name": "冰美式", "price": "22.00"},
            },
        )
        assert ghost["ok"] is False
        assert ghost["error"] == "BINDING_REVOKED"
        # Ratchet (Biz-UAT P1-2): user-facing error MUST be pure Chinese with ZERO English CRL protocol jargon!
        assert "已解除" in ghost.get("message", "") or "已立即失效" in ghost.get("message", "")
        assert "authoritative CRL" not in ghost.get("message", "")

        # Verify ZERO reverse callback loop back to std_natural_person (status remains 'resigned', NOT overwritten to 'laid_off'!)
        lk_after = srv.call_tool(
            "query_objects",
            {"session_id": sid_z_np, "entity": "PersonEmploymentLink", "where": {"link_id": link_id}},
        )
        assert lk_after["data"]["items"][0]["status"] == "resigned"

        # 10b. Ratchet (Meta-Auditor Clue #3): Rehire resigned Zhang San -> newer UTC binding supersedes historical CRL -> brew succeeds!
        rehire_z = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_cafe,
                "action": "CafeCounterService.hire_federated_barista",
                "params": {"person_id": "P-ZHANG", "barista_name": "张三", "hourly_wage": "28.00"},
            },
        )
        assert rehire_z["ok"] is True, rehire_z
        asgn_z2 = rehire_z["data"]["result"]["return_value"]["聘任单编号"]
        q_z2 = srv.call_tool(
            "query_objects",
            {"session_id": sid_cafe, "entity": "BaristaAssignment", "where": {"assignment_id": asgn_z2}},
        )
        assert q_z2["data"]["items"][0]["status"] == "ACTIVE"
        # Zhang San can immediately place & brew an order again on his Cafe workstation!
        re_ord = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_z_cafe,
                "action": "CafeCounterService.place_order",
                "params": {"register_id": reg_id, "customer_name": "复聘顾客", "drink_name": "美式", "price": "20.00"},
            },
        )
        assert re_ord["ok"] is True, re_ord
        # Dismiss Zhang San from Cafe side -> verifies dismiss_barista cleanly revokes both worlds!
        dism_z = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_cafe,
                "action": "CafeCounterService.dismiss_barista",
                "params": {"assignment_id": asgn_z2, "reason": "门店排班调整解聘"},
            },
        )
        assert dism_z["ok"] is True, dism_z
        ghost2 = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_z_cafe,
                "action": "CafeCounterService.place_order",
                "params": {"register_id": reg_id, "customer_name": "解聘拦截", "drink_name": "拿铁", "price": "28.00"},
            },
        )
        assert ghost2["ok"] is False and ghost2["error"] == "BINDING_REVOKED"

        # 11. P0-3 Paired Federated Sandbox: Cafe + NaturalPerson share a quiesced cloned sandbox relay; reset restores both!
        r_sb_np = srv.call_tool(
            "open_session",
            {
                "runtime_module": "openontology_stdlib.natural_person_runtime",
                "role": "PersonRegistrySteward",
                "actor_id": "human:registry_steward",
                "mode": "sandbox",
                "federated_sandbox": True,
                "db_path": str(np_db),
            },
        )
        assert r_sb_np["ok"] is True, r_sb_np
        sid_sb_np = r_sb_np["data"]["session_id"]

        r_sb_cafe = srv.call_tool(
            "open_session",
            {
                "runtime_module": "examples.person_clockin_demo.runtime.clockin_demo_runtime",
                "role": "StoreManagerRole",
                "actor_id": "human:manager_default",
                "mode": "sandbox",
                "federated_sandbox": True,
                "sandbox_peer_session_id": sid_sb_np,
                "db_path": str(cafe_db),
            },
        )
        assert r_sb_cafe["ok"] is True, r_sb_cafe
        sid_sb_cafe = r_sb_cafe["data"]["session_id"]

        # Register Wang Wu inside Paired Sandbox & hire + pay him inside Paired Sandbox -> sandbox deposit rises, LIVE untouched!
        assert srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_sb_np,
                "action": "NaturalPersonService.register_person",
                "params": {"person_id": "P-WANG", "full_name": "王五", "skill_tier": "skilled", "initial_deposit": "100.00"},
            },
        )["ok"] is True
        hire_w = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_sb_cafe,
                "action": "CafeCounterService.hire_federated_barista",
                "params": {"person_id": "P-WANG", "barista_name": "王五", "hourly_wage": "30.00"},
            },
        )
        assert hire_w["ok"] is True, hire_w
        asgn_w = hire_w["data"]["result"]["return_value"]["聘任单编号"]
        assert srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_sb_cafe,
                "action": "CafeCounterService.remit_barista_wage",
                "params": {"register_id": reg_id, "assignment_id": asgn_w, "amount": "60.00"},
            },
        )["ok"] is True
        sb_w_bs = srv.call_tool(
            "query_objects",
            {"session_id": sid_sb_np, "entity": "PersonBalanceSheet", "where": {"person_id": "P-WANG"}},
        )
        assert sb_w_bs["ok"] is True and Decimal(str(sb_w_bs["data"]["items"][0]["deposit_balance"])) == Decimal("160.00")

        # Live world MUST NOT contain P-WANG!
        live_w = srv.call_tool(
            "query_objects",
            {"session_id": sid_steward, "entity": "NaturalPerson", "where": {"person_id": "P-WANG"}},
        )
        assert live_w["ok"] is True and live_w["data"]["count"] == 0

        # Reset paired sandbox -> P-WANG vanishes from sandbox too!
        rst = srv.call_tool("world_ops", {"session_id": sid_sb_cafe, "op": "reset_sandbox"})
        assert rst["ok"] is True, rst
        sb_w_after = srv.call_tool(
            "query_objects",
            {"session_id": sid_sb_np, "entity": "NaturalPerson", "where": {"person_id": "P-WANG"}},
        )
        assert sb_w_after["ok"] is True and sb_w_after["data"]["count"] == 0
    finally:
        srv.session_manager.close_all()
