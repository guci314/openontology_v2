"""TDD contract & adversarial security tests for RFC-0013 Phase 3:
Autonomous External WorldInstance Role Docking via:
- Binding-bound, CRL-checked short-lived RoleLease (ontology_role_leases, hash-only storage)
- Standard Streamable HTTP MCP (POST /mcp) + Thin REST OSDK (POST /osdk/<tool>) over Bearer Access Token
- Standard A2A tasks/send downlink push (ZERO plaintext token in A2A payload/prompt)
- Zero-window CRL/binding revocation, lease TTL expiry, RLS & tool allowlist enforcement,
  SSRF guard, sandbox fuse inheritance, and ledger audit attribution.
"""

from __future__ import annotations

import base64
import json
import struct
import threading
import urllib.error
import urllib.request
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from openontology import (
    Actor,
    AttachmentRef,
    Entity,
    GovernanceViolationError,
    Ontology,
    PermissionDeniedError,
    Role,
    TxContext,
    WorkItem,
    action,
    field,
)
from openontology.runtime import OntologyRuntime
from openontology.runtime.attachments import AttachmentStore
from openontology.runtime.role_leases import A2ARolePushAdapter
from openontology.serve import create_http_gateway_server


def _make_png() -> bytes:
    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    raw_rows = b"".join(b"\x00" + (b"\x10\x90\x40\xff" * 4) for _ in range(4))
    ihdr = struct.pack(">IIBBBBB", 4, 4, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(raw_rows))
        + _chunk(b"IEND", b"")
    )


def _build_docking_ontology() -> tuple[Ontology, type[Entity]]:
    onto = Ontology("rfc0013_docking_test")

    @onto.entity
    class AuditNote(Entity):
        note_id: str = field(primary_key=True)
        partition: str = field(rls_tag=True, default="ux")
        body: str = field(default="")
        evidence: AttachmentRef | None = field(default=None)

    @onto.role
    class Coordinator(Role):
        allowed_actions = ("dispatch_task",)
        rls_unscoped = True

    @onto.role
    class Specialist(Role):
        """独立核验专家"""
        allowed_actions = ("record_note", "WorkItem.start", "WorkItem.complete", "WorkItem.reject")

    @onto.action(roles=("Coordinator",))
    def dispatch_task(tx: TxContext, *, item_id: str, partition: str, summary: str) -> str:
        tx.add(
            WorkItem(
                item_id=item_id,
                from_role="Coordinator",
                reply_role="Coordinator",
                to_target="Specialist",
                operation="verify",
                summary=summary,
                payload={"partition": partition},
                rls_scope={"partition": partition},
            )
        )
        return item_id

    @onto.action(roles=("Specialist",))
    def record_note(
        tx: TxContext,
        *,
        note_id: str,
        partition: str,
        body: str,
        evidence: AttachmentRef | None = None,
    ) -> str:
        tx.add(AuditNote(note_id=note_id, partition=partition, body=body, evidence=evidence))
        return note_id

    return onto, AuditNote


_DOCK_ONTO, AuditNote = _build_docking_ontology()


def _http_json(
    url: str,
    *,
    method: str = "POST",
    payload: dict[str, Any] | None = None,
    token: str | None = None,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8")
        return err.code, json.loads(raw)


def _start_server(rt: OntologyRuntime) -> tuple[Any, str]:
    srv, _gw = create_http_gateway_server(rt, host="127.0.0.1", port=0)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    host, port = srv.server_address
    return srv, f"http://{host}:{port}"


def test_external_agent_docks_via_streamable_http_mcp_and_rest_with_crl_zero_window(tmp_path: Path) -> None:
    t0 = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    rt = OntologyRuntime(_DOCK_ONTO, start_time=t0)
    store = AttachmentStore(tmp_path / "dock_atts")
    rt.attach_attachment_store(store)

    # Seed two RLS partitions to verify strict tenant isolation
    coord = rt.osdk(Actor(actor_id="human:coord", role="Coordinator"))
    coord.actions.invoke("dispatch_task", item_id="WI-UX-1", partition="ux", summary="Verify UX layout")
    coord.actions.invoke("dispatch_task", item_id="WI-BIZ-1", partition="biz", summary="Verify Biz rules")

    # Bind external autonomous UX Agent into Inward Role Slot "Specialist"
    binding = rt.world_bindings.bind(
        slot_kind="role",
        slot_name="Specialist",
        bound_world_uri="world://agent/eval5-ux",
        bound_display_name="UX Evaluator Agent",
        bound_kind="agent",
        rls_tags={"partition": "ux"},
    )
    issued = rt.role_leases.issue(binding.binding_id, ttl_seconds=600)
    token = issued.access_token
    assert token.startswith("oo_rl_")

    # Security check: plaintext token MUST NEVER be persisted in ontology_role_leases table
    with rt.engine.connect() as conn:
        rows = conn.execute(select(rt._role_leases_tbl)).mappings().all()
    assert len(rows) == 1
    assert token not in str(dict(rows[0]))

    srv, base_url = _start_server(rt)
    try:
        # 1. MCP Streamable HTTP: initialize & tools/list
        st, init_res = _http_json(
            f"{base_url}/mcp",
            payload={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
            token=token,
        )
        assert st == 200 and init_res["result"]["serverInfo"]["name"] == "openontology-inward-osdk"

        st, list_res = _http_json(
            f"{base_url}/mcp",
            payload={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            token=token,
        )
        assert st == 200
        tool_names = {t["name"] for t in list_res["result"]["tools"]}
        assert {"get_role_handbook", "query_objects", "dry_run_action", "invoke_action", "work_items", "upload_attachment", "inspect_attachment"}.issubset(tool_names)
        assert "world_ops" not in tool_names

        # 2. MCP tools/call: work_items open (RLS isolates strictly to partition='ux' -> sees ONLY WI-UX-1!)
        st, wi_res = _http_json(
            f"{base_url}/mcp",
            payload={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "work_items", "arguments": {"op": "open"}}},
            token=token,
        )
        assert st == 200
        wi_data = wi_res["result"]["structuredContent"]
        assert [it["item_id"] for it in wi_data["items"]] == ["WI-UX-1"]

        # 3. MCP tools/call: upload_attachment + dry_run_action + invoke_action
        png_b64 = base64.b64encode(_make_png()).decode("ascii")
        st, up_res = _http_json(
            f"{base_url}/mcp",
            payload={
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "upload_attachment", "arguments": {"filename": "clip_check.png", "content_base64": png_b64}},
            },
            token=token,
        )
        assert st == 200
        att_ref = up_res["result"]["structuredContent"]["attachment"]

        st, dr_res = _http_json(
            f"{base_url}/mcp",
            payload={
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "dry_run_action",
                    "arguments": {
                        "action": "record_note",
                        "params": {"note_id": "N-UX-1", "partition": "ux", "body": "0px clip verified", "evidence": att_ref},
                    },
                },
            },
            token=token,
        )
        assert st == 200
        diff_hash = dr_res["result"]["structuredContent"]["diff_hash"]
        assert diff_hash

        st, inv_res = _http_json(
            f"{base_url}/mcp",
            payload={
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "invoke_action",
                    "arguments": {
                        "action": "record_note",
                        "params": {"note_id": "N-UX-1", "partition": "ux", "body": "0px clip verified", "evidence": att_ref},
                        "expected_diff_hash": diff_hash,
                    },
                },
            },
            token=token,
        )
        assert st == 200
        assert inv_res["result"]["structuredContent"]["status"] == "COMMITTED"

        # 4. Thin REST API with the EXACT SAME Bearer token
        st, hb_res = _http_json(f"{base_url}/osdk/handbook", method="GET", token=token)
        assert st == 200 and hb_res["ok"] is True and hb_res["role"] == "Specialist"

        st, q_res = _http_json(
            f"{base_url}/osdk/query_objects",
            payload={"entity": "AuditNote"},
            token=token,
        )
        assert st == 200 and len(q_res["rows"]) == 1 and q_res["rows"][0]["note_id"] == "N-UX-1"

        # 5. Forbidden tool (world_ops) MUST fail closed with 403 LEASE_TOOL_FORBIDDEN
        st, forb_res = _http_json(f"{base_url}/osdk/world_ops", payload={"op": "list_worlds"}, token=token)
        assert st == 403 and forb_res["error"] == "LEASE_TOOL_FORBIDDEN"

        # 6. Complete WorkItem via REST & verify ledger audit attribution (binding_id + lease_id)
        st, comp_res = _http_json(
            f"{base_url}/osdk/work_items",
            payload={"op": "complete", "item_id": "WI-UX-1", "resolution": "all green"},
            token=token,
        )
        assert st == 200 and comp_res["ok"] is True

        ledger = rt.ledger(limit=20, unmasked=True)
        note_entries = [row for row in ledger if row["action_name"] == "record_note" and row["status"] == "COMMITTED"]
        assert len(note_entries) == 1
        assert note_entries[0]["params"].get("_binding_id") == binding.binding_id
        assert note_entries[0]["params"].get("_lease_id") == issued.lease_id

        # 7. Zero-window CRL / WorldBinding revocation -> NEXT MILLISECOND request is rejected 403 BINDING_REVOKED!
        rt.world_bindings.revoke(binding.binding_id, reason="agent offboarded")
        st, rev_mcp = _http_json(
            f"{base_url}/mcp",
            payload={"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "query_objects", "arguments": {"entity": "AuditNote"}}},
            token=token,
        )
        assert st == 403 and rev_mcp["error"] in ("BINDING_REVOKED", "ROLE_LEASE_REVOKED")

        st, rev_rest = _http_json(f"{base_url}/osdk/query_objects", payload={"entity": "AuditNote"}, token=token)
        assert st == 403 and rev_rest["error"] in ("BINDING_REVOKED", "ROLE_LEASE_REVOKED")
    finally:
        srv.shutdown()
        srv.server_close()
        store.close()
        rt.close()


def test_role_lease_expiry_ssrf_guard_and_a2a_downlink_push_zero_token_leakage() -> None:
    t0 = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    rt = OntologyRuntime(_DOCK_ONTO, start_time=t0)
    binding = rt.world_bindings.bind(
        slot_kind="role",
        slot_name="Specialist",
        bound_world_uri="world://agent/eval5-chaos",
        bound_display_name="Chaos Agent",
        bound_kind="agent",
        rls_tags={"partition": "chaos"},
    )

    # 1. SSRF & query-token guard on a2a_endpoint
    with pytest.raises(GovernanceViolationError) as ssrf_exc:
        rt.role_leases.issue(binding.binding_id, a2a_endpoint="http://169.254.169.254/latest/meta-data")
    assert ssrf_exc.value.code == "UNSAFE_A2A_ENDPOINT"

    with pytest.raises(GovernanceViolationError) as qtok_exc:
        rt.role_leases.issue(binding.binding_id, a2a_endpoint="https://agent.example.com/a2a?token=secret")
    assert qtok_exc.value.code == "UNSAFE_A2A_ENDPOINT"

    # 2. Issue valid lease with A2A endpoint + attach A2ARolePushAdapter
    issued = rt.role_leases.issue(
        binding.binding_id,
        ttl_seconds=120,
        a2a_endpoint="https://chaos-agent.example.com/a2a",
    )
    sent_requests: list[tuple[str, dict[str, Any], dict[str, str]]] = []

    def _fake_a2a_transport(url: str, body: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        sent_requests.append((url, body, headers))
        return {"jsonrpc": "2.0", "id": body["id"], "result": {"status": {"state": "submitted"}}}

    rt.bind("Specialist", A2ARolePushAdapter(transport=_fake_a2a_transport, host_mcp_url="https://host.example.com/mcp"))

    # Dispatch WorkItem -> standard A2A tasks/send emitted with ZERO plaintext access_token!
    coord = rt.osdk(Actor(actor_id="human:coord", role="Coordinator"))
    coord.actions.invoke("dispatch_task", item_id="WI-CH-1", partition="chaos", summary="Run 20-thread race probe")

    assert len(sent_requests) == 1
    url, body, headers = sent_requests[0]
    assert url == "https://chaos-agent.example.com/a2a"
    assert body["jsonrpc"] == "2.0"
    assert body["method"] == "tasks/send"
    assert body["params"]["id"] == "WI-CH-1"
    assert body["params"]["metadata"]["openontology"]["binding_id"] == binding.binding_id
    assert body["params"]["metadata"]["openontology"]["osdk_mcp_url"] == "https://host.example.com/mcp"
    # Invariant R1: plaintext access token MUST NEVER appear in A2A payload or headers
    assert issued.access_token not in json.dumps(body)
    assert issued.access_token not in json.dumps(headers)

    # 3. Invariant R4: Sandbox fuse blocks outbound A2A push in sandbox mode!
    rt.enable_sandbox_isolation()
    coord.actions.invoke("dispatch_task", item_id="WI-CH-2", partition="chaos", summary="Sandbox probe")
    assert len(sent_requests) == 1  # NOT sent to external production agent!
    intercepts = rt.sandbox_intercepts()
    assert any(it.get("target") == "Specialist" and it.get("operation") == "a2a:tasks/send" for it in intercepts)

    # 4. Lease TTL expiry enforced deterministically via runtime.clock
    assert rt.role_leases.authenticate(issued.access_token).lease_id == issued.lease_id
    rt.clock.advance(seconds=121)
    with pytest.raises(PermissionDeniedError) as exp_exc:
        rt.role_leases.authenticate(issued.access_token)
    assert exp_exc.value.code == "ROLE_LEASE_EXPIRED"
    rt.close()


def test_world_ops_bind_external_agent_lease_ssrf_revocation_list_and_work_item_group_label(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify M2 generic world_ops bind_external_agent_lease, SSRF loopback gate, revocation,
    zero plaintext token leakage in list_bindings, and WorkItemGroup Chinese label ('汇合栅栏').
    """
    from openontology.mcp.m0_tools import create_m0_mcp_server

    rt_file = tmp_path / "ext_agent_m0_rt.py"
    rt_file.write_text(
        '''from __future__ import annotations
from openontology import Actor, Entity, Ontology, Role, TxContext, WorkItem, WorkItemGroup, field
from openontology.runtime import OntologyRuntime

onto = Ontology("m2_ext_agent_lease_test")

@onto.entity(kind="document")
class ReviewDoc(Entity):
    """评审文档"""
    doc_id: str = field(primary_key=True, description="文档编号")
    slot: str = field(rls_tag=True, default="ux", description="槽位")
    title: str = field(default="", description="标题")

@onto.role
class SpecialistRole(Role):
    """独立评测岗位"""
    allowed_actions = ("WorkItem.start", "WorkItem.complete", "WorkItemGroup.cancel")

@onto.role(public=True)
class PublicReceptionDesk(Role):
    """对外公开接待柜台"""
    allowed_actions = ()

def build_runtime(*, db_url: str | None = None, **kwargs):
    rt = OntologyRuntime(onto, db_url=db_url or "sqlite:///:memory:")
    rt.bind_human_role(SpecialistRole)
    rt.bind_human_role(PublicReceptionDesk)
    return rt
''',
        encoding="utf-8",
    )

    db_file = tmp_path / "ext_lease.sqlite3"
    monkeypatch.delenv("OO_ALLOW_LOOPBACK_A2A", raising=False)
    monkeypatch.delenv("OO_HOST_MCP_URL", raising=False)

    m0 = create_m0_mcp_server(allow_admin=True)
    try:
        r_adm = m0.call_tool(
            "open_session",
            {
                "runtime_module": str(rt_file),
                "role": "admin",
                "actor_id": "admin:root",
                "actor_display_name": "系统管理员",
                "mode": "live",
                "db_path": str(db_file),
            },
        )
        assert r_adm["ok"] is True, r_adm
        s_adm = r_adm["data"]["session_id"]

        r_spec = m0.call_tool(
            "open_session",
            {
                "runtime_module": str(rt_file),
                "role": "SpecialistRole",
                "actor_id": "spec:1",
                "actor_display_name": "评测员甲",
                "rls_tags": {"slot": "ux"},
                "mode": "live",
                "db_path": str(db_file),
            },
        )
        assert r_spec["ok"] is True, r_spec
        s_spec = r_spec["data"]["session_id"]

        # 1. Built-in WorkItemGroup Chinese label MUST be "汇合栅栏" in handbook shortcuts.entity_labels
        hb_spec = m0.call_tool("get_role_handbook", {"session_id": s_spec})
        assert hb_spec["ok"] is True, hb_spec
        ent_labels = (hb_spec["data"]["card"]["payload"].get("shortcuts") or {}).get("entity_labels") or {}
        assert ent_labels.get("WorkItemGroup") == "汇合栅栏", ent_labels

        # 2. Non-admin caller MUST be blocked from bind_external_agent_lease & sees can_manage=False
        lb_spec = m0.call_tool("world_ops", {"session_id": s_spec, "op": "list_bindings"})
        assert lb_spec["ok"] is True and lb_spec["data"]["can_manage"] is False
        denied = m0.call_tool(
            "world_ops",
            {
                "session_id": s_spec,
                "op": "bind_external_agent_lease",
                "role_name": "SpecialistRole",
                "display_name": "越权智能体",
            },
        )
        assert denied["ok"] is False and denied["error"] == "IAM_ADMIN_REQUIRED"

        # 3. Default OO_ALLOW_LOOPBACK_A2A unset -> loopback A2A URL MUST be blocked with ZERO orphan binding!
        lb_default = m0.call_tool("world_ops", {"session_id": s_adm, "op": "list_bindings"})
        assert lb_default["ok"] is True
        assert lb_default["data"]["can_manage"] is True
        assert lb_default["data"]["allow_loopback_a2a"] is False
        avail_names = [r["name"] for r in lb_default["data"]["available_roles"]]
        assert "SpecialistRole" in avail_names
        assert "PublicReceptionDesk" not in avail_names  # public Role excluded!
        spec_entry = next(r for r in lb_default["data"]["available_roles"] if r["name"] == "SpecialistRole")
        assert spec_entry["label"] == "独立评测岗位"

        blocked_loop = m0.call_tool(
            "world_ops",
            {
                "session_id": s_adm,
                "op": "bind_external_agent_lease",
                "role_name": "SpecialistRole",
                "display_name": "本机未授权桥接",
                "a2a_endpoint": "http://127.0.0.1:18890/a2a",
            },
        )
        assert blocked_loop["ok"] is False and blocked_loop["error"] == "UNSAFE_A2A_ENDPOINT"
        # Confirm ZERO orphan binding created when SSRF guard rejects!
        lb_after_reject = m0.call_tool("world_ops", {"session_id": s_adm, "op": "list_bindings", "include_disabled": True})
        assert not any(b.get("bound_display_name") == "本机未授权桥接" for b in lb_after_reject["data"]["bindings"])

        # Reject public role binding
        blocked_pub = m0.call_tool(
            "world_ops",
            {
                "session_id": s_adm,
                "op": "bind_external_agent_lease",
                "role_name": "PublicReceptionDesk",
                "display_name": "非法柜台代理",
            },
        )
        assert blocked_pub["ok"] is False and blocked_pub["error"] == "INVALID_INTERNAL_ROLE"

        # 4. Explicit OO_ALLOW_LOOPBACK_A2A=1 + OO_HOST_MCP_URL -> bind & issue one-time plaintext token!
        monkeypatch.setenv("OO_ALLOW_LOOPBACK_A2A", "1")
        monkeypatch.setenv("OO_HOST_MCP_URL", "http://127.0.0.1:8765/mcp")

        issued = m0.call_tool(
            "world_ops",
            {
                "session_id": s_adm,
                "op": "bind_external_agent_lease",
                "role_name": "SpecialistRole",
                "display_name": "Antigravity 体验评委",
                "rls_tags": {"slot": "ux"},
                "a2a_endpoint": "http://127.0.0.1:18890/a2a",
                "ttl_seconds": 1800,
            },
        )
        assert issued["ok"] is True, issued
        idata = issued["data"]
        token = idata["access_token"]
        assert token.startswith("oo_rl_")
        assert idata["binding_id"] and idata["lease_id"] and idata["actor_id"]
        assert idata["role_name"] == "SpecialistRole"
        assert idata["rls_tags"] == {"slot": "ux"}
        assert idata["a2a_endpoint"] == "http://127.0.0.1:18890/a2a"
        assert idata["osdk_mcp_url"] == "http://127.0.0.1:8765/mcp"
        assert idata["osdk_base_url"] == "http://127.0.0.1:8765"
        assert idata["expires_at"]

        # 5. list_bindings exposes non-sensitive a2a_endpoint & active_lease_count, ZERO plaintext token/hash!
        lb_after = m0.call_tool("world_ops", {"session_id": s_adm, "op": "list_bindings"})
        assert lb_after["ok"] is True
        assert lb_after["data"]["allow_loopback_a2a"] is True
        lb_json = json.dumps(lb_after["data"], ensure_ascii=False)
        assert token not in lb_json
        assert "token_hash" not in lb_json
        assert "access_token" not in lb_json
        row = next(b for b in lb_after["data"]["bindings"] if b["binding_id"] == idata["binding_id"])
        assert row["a2a_endpoint"] == "http://127.0.0.1:18890/a2a"
        assert row["active_lease_count"] == 1

        # 6. Verify live token authenticates against the persisted SQLite DB, then revoke_binding invalidates it immediately!
        import importlib.util

        spec_mod = importlib.util.spec_from_file_location("ext_agent_m0_rt_check", str(rt_file))
        assert spec_mod and spec_mod.loader
        mod = importlib.util.module_from_spec(spec_mod)
        spec_mod.loader.exec_module(mod)
        rt_check = mod.build_runtime(db_url=f"sqlite:///{db_file}")
        try:
            auth_ok = rt_check.role_leases.authenticate(token)
            assert auth_ok.lease_id == idata["lease_id"]
            assert auth_ok.actor.role == "SpecialistRole"
            assert auth_ok.actor.rls_tags == {"slot": "ux"}

            rev = m0.call_tool(
                "world_ops",
                {
                    "session_id": s_adm,
                    "op": "revoke_binding",
                    "binding_id": idata["binding_id"],
                    "reason": "验收完成收权",
                },
            )
            assert rev["ok"] is True, rev

            with pytest.raises(PermissionDeniedError) as rev_exc:
                rt_check.role_leases.authenticate(token)
            assert rev_exc.value.code in ("ROLE_LEASE_REVOKED", "BINDING_REVOKED")
        finally:
            rt_check.close()

        lb_revoked = m0.call_tool("world_ops", {"session_id": s_adm, "op": "list_bindings", "include_disabled": True})
        rev_row = next(b for b in lb_revoked["data"]["bindings"] if b["binding_id"] == idata["binding_id"])
        assert rev_row["status"] == "revoked"
        assert rev_row["active_lease_count"] == 0

        # 7. Admin switch entry: visible ONLY when allow_admin=True & directory mode (NEVER in allow_admin=False or production!)
        dir_ok = m0.call_tool("world_ops", {"session_id": s_spec, "op": "identity_directory"})
        assert dir_ok["ok"] is True
        assert dir_ok["data"]["allow_admin_switch"] is True
        assert dir_ok["data"]["admin_identity"]["role"] == "admin"
        assert dir_ok["data"]["admin_identity"]["actor_id"] == "admin:workbench"
        assert lb_spec["data"]["can_switch_admin"] is True
        assert lb_after["data"]["can_switch_admin"] is False  # already admin

        # Switching via peer_session_id from non-admin session to role='admin' renders clean handbook card & unlocks can_manage=True
        r_sw = m0.call_tool(
            "open_session",
            {
                "peer_session_id": s_spec,
                "role": "admin",
                "actor_id": "admin:workbench",
                "actor_display_name": "系统管理员（槽位与租约管理）",
                "mode": "live",
            },
        )
        assert r_sw["ok"] is True, r_sw
        s_sw = r_sw["data"]["session_id"]
        assert r_sw["data"]["card"]["card_type"] == "role"
        lb_sw = m0.call_tool("world_ops", {"session_id": s_sw, "op": "list_bindings"})
        assert lb_sw["ok"] is True and lb_sw["data"]["can_manage"] is True
        m0.call_tool("world_ops", {"session_id": s_sw, "op": "close"})
    finally:
        for sid in (locals().get("s_adm"), locals().get("s_spec")):
            if sid:
                try:
                    m0.call_tool("world_ops", {"session_id": sid, "op": "close"})
                except Exception:
                    pass

    # Verify allow_admin=False strictly hides admin switch entry
    m0_no_adm = create_m0_mcp_server(allow_admin=False)
    s_no_adm = None
    try:
        r_na = m0_no_adm.call_tool(
            "open_session",
            {
                "runtime_module": str(rt_file),
                "role": "SpecialistRole",
                "actor_id": "spec:na",
                "rls_tags": {"slot": "ux"},
                "mode": "live",
                "db_path": str(db_file),
            },
        )
        assert r_na["ok"] is True
        s_no_adm = r_na["data"]["session_id"]
        dir_na = m0_no_adm.call_tool("world_ops", {"session_id": s_no_adm, "op": "identity_directory"})
        assert dir_na["ok"] is True and dir_na["data"]["allow_admin_switch"] is False and dir_na["data"]["admin_identity"] is None
        lb_na = m0_no_adm.call_tool("world_ops", {"session_id": s_no_adm, "op": "list_bindings"})
        assert lb_na["ok"] is True and lb_na["data"]["can_manage"] is False and lb_na["data"]["can_switch_admin"] is False
    finally:
        if s_no_adm:
            m0_no_adm.call_tool("world_ops", {"session_id": s_no_adm, "op": "close"})

    # Verify switcher_mode='production' strictly hides admin switch entry even when allow_admin=True
    m0_prod = create_m0_mcp_server(allow_admin=True, switcher_mode="production")
    s_prod = None
    try:
        r_pr = m0_prod.call_tool(
            "open_session",
            {
                "runtime_module": str(rt_file),
                "role": "SpecialistRole",
                "actor_id": "spec:pr",
                "rls_tags": {"slot": "ux"},
                "mode": "live",
                "db_path": str(db_file),
            },
        )
        assert r_pr["ok"] is True
        s_prod = r_pr["data"]["session_id"]
        dir_pr = m0_prod.call_tool("world_ops", {"session_id": s_prod, "op": "identity_directory"})
        assert dir_pr["ok"] is True and dir_pr["data"]["allow_admin_switch"] is False and dir_pr["data"]["admin_identity"] is None
        lb_pr = m0_prod.call_tool("world_ops", {"session_id": s_prod, "op": "list_bindings"})
        assert lb_pr["ok"] is True and lb_pr["data"]["can_manage"] is False and lb_pr["data"]["can_switch_admin"] is False
    finally:
        if s_prod:
            m0_prod.call_tool("world_ops", {"session_id": s_prod, "op": "close"})
