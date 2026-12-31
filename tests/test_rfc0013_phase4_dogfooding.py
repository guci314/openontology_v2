"""End-to-end dogfooding verification for RFC-0013 (Phase 1 + Phase 2 + Phase 3 unified):
1. Five-Way Concurrent Black-Box Software Acceptance Committee:
   - WorkItemGroup ALL barrier + concurrent A2A fan-out (zero token in A2A payload)
   - 5 externally docked autonomous agents over live Streamable HTTP MCP & Thin REST
   - Physical RLS blind isolation between the 5 evaluators
   - Multimodal PNG screenshot upload + MetaAuditor inspect_attachment (ImagePart + zero base64 in ledger)
   - Hard @invariant blocking premature sign-off while P0/P1 defects remain open
   - Zero-window CRL revocation mid-campaign + Round 2 SIGN_OFF
2. Bank Credit Committee (3-of-5 QUORUM + OCR VisionPerceptionAdapter sidecar + auto-cancel):
   - Proves 100% domain-agnostic M2 generality across non-QA enterprise organizations.
"""

from __future__ import annotations

import base64
import json
import struct
import threading
import urllib.error
import urllib.request
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from openontology import (
    Actor,
    AttachmentRef,
    Entity,
    InvariantError,
    Ontology,
    ReadContext,
    Role,
    TxContext,
    WorkItem,
    WorkItemGroup,
    action,
    field,
)
from openontology.runtime import (
    A2ARolePushAdapter,
    AttachmentStore,
    LLMResponse,
    OntologyRuntime,
    RoleRunner,
    ToolCall,
)
from openontology.serve import create_http_gateway_server


def _png_bytes(r: int = 40, g: int = 120, b: int = 220) -> bytes:
    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    raw_rows = b"".join(b"\x00" + (bytes([r, g, b, 255]) * 6) for _ in range(6))
    ihdr = struct.pack(">IIBBBBB", 6, 6, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(raw_rows))
        + _chunk(b"IEND", b"")
    )


def _http_call(
    url: str,
    *,
    payload: dict[str, Any],
    token: str,
) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


# ---------------------------------------------------------------------------
# Scenario 1: 5-Way Parallel Acceptance Committee (Full RFC-0013 Dogfooding)
# ---------------------------------------------------------------------------
_QA_ONTO = Ontology("dogfood_five_way_qa_committee")


@_QA_ONTO.entity
class AcceptanceCampaign(Entity):
    __transitions__ = {
        "PROBING": ("VETO_BACKFILL", "SIGNED_OFF"),
        "VETO_BACKFILL": (),
        "SIGNED_OFF": (),
    }
    campaign_id: str = field(primary_key=True)
    group_id: str = field(default="")
    status: str = field(default="PROBING")
    verdict_summary: str = field(default="")

    @action(roles=("MetaAuditor",))
    def sign_off(self, *, summary: str = "SIGN_OFF") -> None:
        self.status = "SIGNED_OFF"
        self.verdict_summary = summary

    @action(roles=("MetaAuditor",))
    def veto_backfill(self, *, summary: str = "VETO_BACKFILL") -> None:
        self.status = "VETO_BACKFILL"
        self.verdict_summary = summary


@_QA_ONTO.entity
class DefectTicket(Entity):
    __transitions__ = {
        "OPEN": ("VERIFIED",),
        "VERIFIED": (),
    }
    defect_id: str = field(primary_key=True)
    campaign_id: str = field(default="")
    perspective: str = field(rls_tag=True, default="")
    severity: str = field(default="P1")
    title: str = field(default="")
    screenshot: AttachmentRef | None = field(default=None)
    status: str = field(default="OPEN")

    @action(roles=("Coordinator",))
    def mark_verified(self) -> None:
        self.status = "VERIFIED"


@_QA_ONTO.role
class Coordinator(Role):
    allowed_actions = ("launch_round", "DefectTicket.mark_verified")
    rls_unscoped = True


@_QA_ONTO.role
class PerspectiveEvaluator(Role):
    allowed_actions = ("log_defect", "WorkItem.start", "WorkItem.complete", "WorkItem.reject")


@_QA_ONTO.role
class MetaAuditor(Role):
    allowed_actions = ("AcceptanceCampaign.sign_off", "AcceptanceCampaign.veto_backfill")
    rls_unscoped = True


@_QA_ONTO.action(roles=("Coordinator",))
def launch_round(tx: TxContext, *, campaign_id: str, perspectives: list[str]) -> str:
    gid = f"GRP-{campaign_id}"
    deadline = tx.now + timedelta(minutes=30)
    tx.add(AcceptanceCampaign(campaign_id=campaign_id, group_id=gid, status="PROBING"))
    tx.add(
        WorkItemGroup(
            group_id=gid,
            reply_role="MetaAuditor",
            operation="audit_campaign",
            policy="ALL",
            require_all_completed=True,
            suppress_member_replies=True,
            total_items=len(perspectives),
            deadline_at=deadline,
        )
    )
    for p in perspectives:
        tx.add(
            WorkItem(
                item_id=f"WI-{campaign_id}-{p}",
                group_id=gid,
                from_role="Coordinator",
                reply_role="MetaAuditor",
                to_target="PerspectiveEvaluator",
                operation="blackbox_probe",
                summary=f"Run {p} black-box acceptance on {campaign_id}",
                payload={"campaign_id": campaign_id, "perspective": p},
                rls_scope={"perspective": p},
                deadline_at=deadline,
            )
        )
    return gid


@_QA_ONTO.action(roles=("PerspectiveEvaluator",))
def log_defect(
    tx: TxContext,
    *,
    defect_id: str,
    campaign_id: str,
    perspective: str,
    severity: str,
    title: str,
    screenshot: AttachmentRef | None = None,
) -> str:
    tx.add(
        DefectTicket(
            defect_id=defect_id,
            campaign_id=campaign_id,
            perspective=perspective,
            severity=severity,
            title=title,
            screenshot=screenshot,
            status="OPEN",
        )
    )
    return defect_id


@_QA_ONTO.invariant(code="SIGNOFF_REQUIRES_BARRIER_AND_ZERO_BLOCKERS")
def enforce_clean_signoff(tx: ReadContext) -> None:
    for camp in tx.query(AcceptanceCampaign, status="SIGNED_OFF"):
        grp = tx.get(WorkItemGroup, camp.group_id)
        if grp is None or grp.status != "SATISFIED":
            raise InvariantError("Barrier must be SATISFIED before SIGN_OFF", code="BARRIER_NOT_SATISFIED")
        open_blockers = [
            d
            for d in tx.query(DefectTicket, campaign_id=camp.campaign_id, status="OPEN")
            if d.severity in ("P0", "P1")
        ]
        if open_blockers:
            raise InvariantError(
                f"Cannot SIGN_OFF {camp.campaign_id} with open P0/P1 defects: {[d.defect_id for d in open_blockers]}",
                code="OPEN_BLOCKING_DEFECTS",
            )


def test_e2e_five_way_qa_committee_all_three_primitives(tmp_path: Path) -> None:
    t0 = datetime(2026, 6, 2, 9, 0, tzinfo=timezone.utc)
    db_file = tmp_path / "qa_committee.sqlite3"
    rt = OntologyRuntime(
        _QA_ONTO,
        db_url=f"sqlite:///{db_file}",
        start_time=t0,
        dispatch_mode="concurrent",
        max_dispatch_workers=6,
    )
    store = AttachmentStore(tmp_path / "qa_atts")
    rt.attach_attachment_store(store)

    perspectives = ["biz", "ux", "authz", "chaos", "arch"]
    leases: dict[str, Any] = {}
    bindings: dict[str, Any] = {}
    for p in perspectives:
        b = rt.world_bindings.bind(
            slot_kind="role",
            slot_name="PerspectiveEvaluator",
            bound_world_uri=f"world://agent/eval5-{p}",
            bound_display_name=f"Evaluator {p}",
            bound_kind="agent",
            rls_tags={"perspective": p},
        )
        bindings[p] = b
        leases[p] = rt.role_leases.issue(
            b.binding_id,
            ttl_seconds=1800,
            a2a_endpoint=f"https://eval5-{p}.example.com/a2a",
        )

    srv, _gw = create_http_gateway_server(rt, host="127.0.0.1", port=0)
    host, port = srv.server_address
    base_url = f"http://{host}:{port}"
    srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
    srv_thread.start()

    ux_png = _png_bytes(220, 40, 40)
    ux_attachment_id_holder: list[str] = []
    blind_isolation_checks: list[bool] = []
    a2a_leak_checks: list[bool] = []
    worker_errors: list[Exception] = []
    lock = threading.Lock()

    def _simulated_external_agent_a2a(url: str, body: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        # Verify Invariant R1: zero plaintext token in outbound A2A request!
        serialized = json.dumps(body) + json.dumps(headers)
        with lock:
            a2a_leak_checks.append(all(l.access_token not in serialized for l in leases.values()))

        wi = body["params"]["message"]["parts"][1]["data"]["work_item"]
        camp_id = wi["payload"]["campaign_id"]
        p = wi["payload"]["perspective"]
        tok = leases[p].access_token
        item_id = wi["item_id"]

        def _agent_sandbox_work() -> None:
            try:
                # 1. Authenticate over Streamable HTTP MCP (for ux/biz/authz) or Thin REST (for chaos/arch)
                st, open_res = _http_call(
                    f"{base_url}/mcp",
                    payload={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "work_items", "arguments": {"op": "open"}}},
                    token=tok,
                )
                assert st == 200
                visible_ids = [it["item_id"] for it in open_res["result"]["structuredContent"]["items"]]
                # Physical blind isolation: each external agent sees ONLY its own perspective's WorkItem!
                with lock:
                    blind_isolation_checks.append(visible_ids == [item_id])

                if p == "ux" and camp_id == "CAMP-R1":
                    # Upload PNG evidence over MCP + log P1 DefectTicket via dry_run -> invoke
                    st_u, up_res = _http_call(
                        f"{base_url}/mcp",
                        payload={
                            "jsonrpc": "2.0",
                            "id": 2,
                            "method": "tools/call",
                            "params": {
                                "name": "upload_attachment",
                                "arguments": {
                                    "filename": "ux_clip_r1.png",
                                    "content_base64": base64.b64encode(ux_png).decode("ascii"),
                                },
                            },
                        },
                        token=tok,
                    )
                    assert st_u == 200
                    att = up_res["result"]["structuredContent"]["attachment"]
                    with lock:
                        ux_attachment_id_holder.append(att["attachment_id"])

                    st_d, dr_res = _http_call(
                        f"{base_url}/mcp",
                        payload={
                            "jsonrpc": "2.0",
                            "id": 3,
                            "method": "tools/call",
                            "params": {
                                "name": "dry_run_action",
                                "arguments": {
                                    "action": "log_defect",
                                    "params": {
                                        "defect_id": "DEF-UX-R1",
                                        "campaign_id": camp_id,
                                        "perspective": "ux",
                                        "severity": "P1",
                                        "title": "Action column clipped at 1280px",
                                        "screenshot": att,
                                    },
                                },
                            },
                        },
                        token=tok,
                    )
                    assert st_d == 200
                    dhash = dr_res["result"]["structuredContent"]["diff_hash"]
                    st_i, inv_res = _http_call(
                        f"{base_url}/mcp",
                        payload={
                            "jsonrpc": "2.0",
                            "id": 4,
                            "method": "tools/call",
                            "params": {
                                "name": "invoke_action",
                                "arguments": {
                                    "action": "log_defect",
                                    "params": {
                                        "defect_id": "DEF-UX-R1",
                                        "campaign_id": camp_id,
                                        "perspective": "ux",
                                        "severity": "P1",
                                        "title": "Action column clipped at 1280px",
                                        "screenshot": att,
                                    },
                                    "expected_diff_hash": dhash,
                                },
                            },
                        },
                        token=tok,
                    )
                    assert st_i == 200 and inv_res["result"]["structuredContent"]["status"] == "COMMITTED"

                # Complete WorkItem (mix MCP and Thin REST across agents!)
                if p in ("chaos", "arch"):
                    st_c, comp_res = _http_call(
                        f"{base_url}/osdk/work_items",
                        payload={"op": "complete", "item_id": item_id, "resolution": f"{p} probed"},
                        token=tok,
                    )
                    assert st_c == 200 and comp_res["ok"] is True
                else:
                    st_c, comp_res = _http_call(
                        f"{base_url}/mcp",
                        payload={
                            "jsonrpc": "2.0",
                            "id": 5,
                            "method": "tools/call",
                            "params": {
                                "name": "work_items",
                                "arguments": {"op": "complete", "item_id": item_id, "resolution": f"{p} probed"},
                            },
                        },
                        token=tok,
                    )
                    assert st_c == 200 and comp_res["result"]["isError"] is False
            except Exception as exc:
                with lock:
                    worker_errors.append(exc)

        # Spawn autonomous external agent execution asynchronously (just like real A2A 202 submission)
        t = threading.Thread(target=_agent_sandbox_work, daemon=True)
        t.start()
        return {"jsonrpc": "2.0", "id": body["id"], "result": {"status": {"state": "submitted"}}}

    # Bind Vision-Capable MetaAuditor RoleRunner
    auditor_wakeups: list[str] = []
    auditor_saw_image: list[bool] = []
    auditor_blocked_premature_signoff: list[bool] = []

    class _FakeMetaAuditorLLM:
        def __init__(self) -> None:
            self.round_step = 0

        def complete(self, *, system_prompt: str, messages: Any, tools: Any) -> LLMResponse:
            first_msg = str(messages[0]["content"])
            is_r1 = "GRP-CAMP-R1" in first_msg
            if len(messages) == 1:
                auditor_wakeups.append("R1" if is_r1 else "R2")
                self.round_step = 0
            self.round_step += 1

            if is_r1:
                if self.round_step == 1 and ux_attachment_id_holder:
                    return LLMResponse(
                        text="",
                        tool_calls=(ToolCall(name="inspect_attachment", arguments={"attachment_id": ux_attachment_id_holder[0]}),),
                    )
                if self.round_step == 2:
                    # Confirm MetaAuditor received real multimodal image observation
                    has_img = any(
                        isinstance(m.get("content"), list)
                        and any(getattr(part, "mime_type", None) == "image/png" for part in m["content"])
                        for m in messages
                    )
                    auditor_saw_image.append(has_img)
                    # Attempt premature SIGN_OFF -> MUST be blocked by @invariant OPEN_BLOCKING_DEFECTS!
                    return LLMResponse(
                        text="",
                        tool_calls=(ToolCall(name="AcceptanceCampaign.sign_off", arguments={"campaign_id": "CAMP-R1"}),),
                    )
                if self.round_step == 3:
                    last_tool = json.loads(str(messages[-1]["content"]))
                    if last_tool.get("error") == "OPEN_BLOCKING_DEFECTS":
                        auditor_blocked_premature_signoff.append(True)
                    return LLMResponse(
                        text="",
                        tool_calls=(
                            ToolCall(
                                name="AcceptanceCampaign.veto_backfill",
                                arguments={"campaign_id": "CAMP-R1", "summary": "VETO: UX P1 screenshot verified"},
                            ),
                        ),
                    )
                return LLMResponse(text="Issued VETO_BACKFILL after visual inspection.")

            # Round 2: clean SIGN_OFF
            if self.round_step == 1:
                return LLMResponse(
                    text="",
                    tool_calls=(
                        ToolCall(
                            name="AcceptanceCampaign.sign_off",
                            arguments={"campaign_id": "CAMP-R2", "summary": "All 5 passed"},
                        ),
                    ),
                )
            return LLMResponse(text="SIGN_OFF complete.")

    rt.bind("PerspectiveEvaluator", A2ARolePushAdapter(transport=_simulated_external_agent_a2a, host_mcp_url=f"{base_url}/mcp"))
    rt.bind("MetaAuditor", RoleRunner(_FakeMetaAuditorLLM(), supports_vision=True))

    try:
        coord = rt.osdk(Actor(actor_id="human:coord", role="Coordinator"))
        auditor_sdk = rt.osdk(Actor(actor_id="human:aud", role="MetaAuditor"))

        # --- ROUND 1 ---
        coord.actions.invoke("launch_round", campaign_id="CAMP-R1", perspectives=perspectives)
        # Wait for all 5 external agent threads + barrier seal + MetaAuditor completion
        deadline_t = threading.Event()
        for _ in range(100):
            rt.wait_for_dispatches(timeout=2.0)
            camp_r1 = auditor_sdk.objects(AcceptanceCampaign).get("CAMP-R1")
            if camp_r1 is not None and camp_r1.status == "VETO_BACKFILL":
                break
            deadline_t.wait(0.05)

        assert not worker_errors, f"External agent errors: {worker_errors}"
        assert len(a2a_leak_checks) == 5 and all(a2a_leak_checks)
        assert len(blind_isolation_checks) == 5 and all(blind_isolation_checks)
        assert auditor_wakeups == ["R1"], f"Expected exactly 1 barrier wakeup in R1, got {auditor_wakeups}"
        assert auditor_saw_image == [True]
        assert auditor_blocked_premature_signoff == [True]

        camp_r1 = auditor_sdk.objects(AcceptanceCampaign).get("CAMP-R1")
        assert camp_r1 is not None and camp_r1.status == "VETO_BACKFILL"
        grp_r1 = auditor_sdk.objects(WorkItemGroup).get("GRP-CAMP-R1")
        assert grp_r1 is not None and grp_r1.status == "SATISFIED" and grp_r1.completed_count == 5

        # Zero base64 leaked into ledger; ledger carries binding_id + lease_id attribution
        b64_ux = base64.b64encode(ux_png).decode("ascii")
        ledger_rows = rt.ledger(limit=50, unmasked=True)
        assert b64_ux not in str(ledger_rows)
        def_entries = [r for r in ledger_rows if r["action_name"] == "log_defect" and r["status"] == "COMMITTED"]
        assert len(def_entries) == 1
        assert def_entries[0]["params"].get("_binding_id") == bindings["ux"].binding_id
        assert def_entries[0]["params"].get("_lease_id") == leases["ux"].lease_id

        # --- MID-FLIGHT OFFBOARDING & ROUND 2 SIGN_OFF ---
        old_ux_tok = leases["ux"].access_token
        rt.world_bindings.revoke(bindings["ux"].binding_id, reason="rotate ux agent")
        st_rev, rev_body = _http_call(f"{base_url}/osdk/query_objects", payload={"entity": "DefectTicket"}, token=old_ux_tok)
        assert st_rev == 403 and rev_body["error"] in ("BINDING_REVOKED", "ROLE_LEASE_REVOKED")

        # Bind replacement UX evaluator & launch Round 2
        b_ux2 = rt.world_bindings.bind(
            slot_kind="role",
            slot_name="PerspectiveEvaluator",
            bound_world_uri="world://agent/eval5-ux-v2",
            bound_display_name="Evaluator ux v2",
            bound_kind="agent",
            rls_tags={"perspective": "ux"},
        )
        bindings["ux"] = b_ux2
        leases["ux"] = rt.role_leases.issue(
            b_ux2.binding_id,
            ttl_seconds=1800,
            a2a_endpoint="https://eval5-ux-v2.example.com/a2a",
        )
        coord.actions.invoke("DefectTicket.mark_verified", defect_id="DEF-UX-R1")
        coord.actions.invoke("launch_round", campaign_id="CAMP-R2", perspectives=perspectives)

        for _ in range(100):
            rt.wait_for_dispatches(timeout=2.0)
            camp_r2 = auditor_sdk.objects(AcceptanceCampaign).get("CAMP-R2")
            if camp_r2 is not None and camp_r2.status == "SIGNED_OFF":
                break
            deadline_t.wait(0.05)

        assert not worker_errors
        assert auditor_wakeups == ["R1", "R2"]
        camp_r2 = auditor_sdk.objects(AcceptanceCampaign).get("CAMP-R2")
        assert camp_r2 is not None and camp_r2.status == "SIGNED_OFF"
    finally:
        srv.shutdown()
        srv.server_close()
        store.close()
        rt.close()


# ---------------------------------------------------------------------------
# Scenario 2: Commercial Bank Credit Committee (3-of-5 QUORUM + OCR Sidecar)
# ---------------------------------------------------------------------------
_CREDIT_ONTO = Ontology("dogfood_credit_committee")


@_CREDIT_ONTO.entity
class CreditCase(Entity):
    case_id: str = field(primary_key=True)
    group_id: str = field(default="")
    collateral_photo: AttachmentRef | None = field(default=None)
    status: str = field(default="UNDER_REVIEW")

    @action(roles=("CommitteeChair",))
    def disburse(self) -> None:
        self.status = "DISBURSED"


@_CREDIT_ONTO.role
class LoanOfficer(Role):
    allowed_actions = ("submit_loan",)
    rls_unscoped = True


@_CREDIT_ONTO.role
class RiskVoter(Role):
    allowed_actions = ("WorkItem.complete", "WorkItem.reject")


@_CREDIT_ONTO.role
class CommitteeChair(Role):
    allowed_actions = ("CreditCase.disburse",)
    rls_unscoped = True


@_CREDIT_ONTO.action(roles=("LoanOfficer",))
def submit_loan(tx: TxContext, *, case_id: str, voters: list[str], photo: AttachmentRef) -> str:
    gid = f"VOTE-{case_id}"
    tx.add(CreditCase(case_id=case_id, group_id=gid, collateral_photo=photo, status="UNDER_REVIEW"))
    tx.add(
        WorkItemGroup(
            group_id=gid,
            reply_role="CommitteeChair",
            operation="credit_decision",
            policy="QUORUM",
            quorum_count=3,
            fail_fast=True,
            cancel_remaining_on_seal=True,
            suppress_member_replies=True,
            total_items=len(voters),
        )
    )
    for v in voters:
        tx.add(
            WorkItem(
                item_id=f"BALLOT-{case_id}-{v}",
                group_id=gid,
                from_role="LoanOfficer",
                reply_role="CommitteeChair",
                to_target="RiskVoter",
                assignee_actor_id=v,
                operation="blind_vote",
                summary=f"Vote on {case_id}",
                payload={"case_id": case_id, "photo_id": photo.attachment_id},
            )
        )
    return gid


def test_e2e_credit_committee_quorum_with_ocr_sidecar(tmp_path: Path) -> None:
    rt = OntologyRuntime(_CREDIT_ONTO)
    store = AttachmentStore(tmp_path / "credit_atts")
    rt.attach_attachment_store(store)

    class _CollateralOCR:
        def perceive_image(self, *, mime_type: str, raw_bytes: bytes, filename: str, sha256: str, detail: str = "high") -> dict[str, Any]:
            return {"property_deed_verified": True, "appraised_cny": 5000000}

    rt.configure_multimodal(vision_adapter=_CollateralOCR())

    chair_events: list[dict[str, Any]] = []

    class _ChairHandler:
        def handle_barrier_sealed(self, runtime: OntologyRuntime, ev: dict[str, Any]) -> None:
            chair_events.append(ev)
            if ev["status"] == "SATISFIED":
                runtime.osdk(Actor(actor_id="human:chair", role="CommitteeChair")).actions.invoke(
                    "CreditCase.disburse", case_id="LOAN-88"
                )

    rt.bind("CommitteeChair", _ChairHandler())

    officer = rt.osdk(Actor(actor_id="human:lo1", role="LoanOfficer"))
    photo_ref = officer.upload_attachment(filename="collateral.png", raw_bytes=_png_bytes())
    voters = ["human:v1", "human:v2", "agent:risk_ai", "human:v4", "human:v5"]
    officer.actions.invoke("submit_loan", case_id="LOAN-88", voters=voters, photo=photo_ref)

    # 2 human voters approve + 1 text-only AI voter verifies collateral via OCR sidecar and approves -> 3-of-5 QUORUM!
    rt.osdk(Actor(actor_id="human:v1", role="RiskVoter")).work_items.complete("BALLOT-LOAN-88-human:v1", resolution="approve")
    rt.osdk(Actor(actor_id="human:v2", role="RiskVoter")).work_items.complete("BALLOT-LOAN-88-human:v2", resolution="approve")
    assert len(chair_events) == 0

    ai_voter_sdk = rt.osdk(Actor(actor_id="agent:risk_ai", role="RiskVoter"))
    obs = ai_voter_sdk.inspect_attachment(photo_ref.attachment_id, supports_vision=False)
    assert obs.perception_mode == "vision_sidecar" and "5000000" in obs.text_summary
    ai_voter_sdk.work_items.complete("BALLOT-LOAN-88-agent:risk_ai", resolution="OCR collateral verified")

    assert len(chair_events) == 1 and chair_events[0]["status"] == "SATISFIED"
    chair = rt.osdk(Actor(actor_id="human:chair", role="CommitteeChair"))
    grp = chair.objects(WorkItemGroup).get("VOTE-LOAN-88")
    assert grp is not None and grp.status == "SATISFIED" and grp.completed_count == 3 and grp.cancelled_count == 2
    case = chair.objects(CreditCase).get("LOAN-88")
    assert case is not None and case.status == "DISBURSED"
    store.close()
    rt.close()
