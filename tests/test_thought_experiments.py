"""End-to-end verification of every thought experiment in OpenOntology v2:

1. Mounting an external HelloWorldService (ServiceInterface -> OpenAPI -> Post-Commit WorkItem push -> unpredictable count=42).
2. Zero-polling Inbox Auto-Push for CNS Role (SalesManager) -> OrganAdapter (FinanceHuman Feishu card).
3. Peripheral AgentInterface trust boundary: coding WorkBuddy (organ) vs SupplierCorp (counterparty) + Gate 4 check.
4. Zero-overlay heterogeneous bidirectional CRM sync (Crosswalk + LastSyncedShadow echo suppression + CAS conflict + Observe-Before-Retry).
5. Pure @readonly external service (LawRagService RAG) vs side-effect guard.
6. First-class Clock advancing statutory/payment deadlines automatically via OSDK.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Sequence

import pytest

from examples._archive.o2c.domain.o2c_domain import (
    CreditApprovalCard,
    CustomerProfile,
    FinanceHuman,
    LawCitation,
    LawRagService,
    LegacyCrmService,
    SalesManager,
    SalesOrder,
    SupplierCorp,
    create_order,
    o2c,
    send_work_item,
    sync_customer_from_crm,
)
from openontology import (
    Actor,
    AgentInterface,
    Entity,
    GovernanceViolationError,
    Ontology,
    ServiceInterface,
    TxContext,
    Value,
    WorkItem,
    action,
    field,
    skill,
)
from openontology.runtime import (
    BidirectionalSyncAdapter,
    CounterpartyAdapter,
    CounterpartyEnvelope,
    CounterpartyResponse,
    LLMResponse,
    OntologyRuntime,
    OrganAdapter,
    OrganArtifact,
    OrganCommand,
    ServiceAdapter,
    ToolCall,
)


# ---------------------------------------------------------------------------
# 1. Thought Experiment: Mounting an external HelloWorldService (RPC / side-effect)
# ---------------------------------------------------------------------------
def test_mount_external_hello_world_service_post_commit_push() -> None:
    hello_onto = Ontology("hello_world")

    class GreetResult(Value):
        greeting: str
        count: int

    @hello_onto.entity
    class GreetingRecord(Entity):
        rec_id: str = field(primary_key=True)
        target_name: str
        status: str = "pending"
        greeting_text: str = ""
        remote_count: int = 0

        @action(roles=("admin",))
        def record_remote_reply(self, *, greeting: str, count: int) -> None:
            self.greeting_text = greeting
            self.remote_count = count
            self.status = "greeted"

    @hello_onto.service_interface
    class HelloWorldService(ServiceInterface):
        """External RPC greeting microservice (cannot predict remote count=42 in advance!)."""

        def greet(self, name: str) -> GreetResult: ...

    @hello_onto.action(roles=("admin",))
    def request_greeting(tx: TxContext, rec_id: str, name: str) -> str:
        tx.add(GreetingRecord(rec_id=rec_id, target_name=name, status="pending"))
        tx.add(
            WorkItem(
                item_id=f"wi:{rec_id}",
                from_role="admin",
                to_target="HelloWorldService",
                operation="greet",
                summary=f"Greet {name}",
                payload={"name": name},
            )
        )
        return rec_id

    # Simulated external HTTP HelloWorldService with its own unpredictable server counter!
    external_state = {"counter": 41}

    def _remote_http_greet(*, name: str) -> dict[str, Any]:
        external_state["counter"] += 1
        return {"greeting": f"Hello, {name}!", "count": external_state["counter"]}

    def _write_back_to_brain(rt: OntologyRuntime, wi: dict[str, Any], result: GreetResult) -> None:
        rec_id = str(wi["item_id"]).removeprefix("wi:")
        sdk = rt.osdk(Actor(actor_id="adapter:hello", role="admin", unmasked=True))
        sdk.objects(GreetingRecord).get(rec_id).record_remote_reply(
            greeting=result.greeting,
            count=result.count,
        )

    runtime = OntologyRuntime(hello_onto)
    runtime.bind(
        HelloWorldService,
        ServiceAdapter({"greet": _remote_http_greet}, on_completed=_write_back_to_brain),
    )

    admin_sdk = runtime.osdk(Actor(actor_id="u:boss", role="admin", unmasked=True))

    # OpenAPI 3.1 auto-generated for HelloWorldService
    oa = admin_sdk.openapi()["HelloWorldService"]
    assert "/HelloWorldService/greet" in oa["paths"]
    assert oa["paths"]["/HelloWorldService/greet"]["post"]["x-readonly"] is False

    # Calling a side-effecting ServiceInterface via call_readonly_service is forbidden!
    with pytest.raises(GovernanceViolationError) as exc_ro:
        admin_sdk.call_readonly_service(HelloWorldService, "greet", name="Alice")
    assert exc_ro.value.code == "SIDE_EFFECT_REQUIRES_WORK_ITEM"

    # Triggering request_greeting commits Transaction 1 (local DB), then Post-Commit bus
    # automatically invokes HelloWorldService outside DB transaction and records count=42 in Transaction 2!
    admin_sdk.actions.invoke(request_greeting, rec_id="G-1", name="Alice")

    rec = admin_sdk.objects(GreetingRecord).get("G-1")
    assert rec is not None
    assert rec.status == "greeted"
    assert rec.greeting_text == "Hello, Alice!"
    assert rec.remote_count == 42

    wi = admin_sdk.work_items.get("wi:G-1")
    assert wi is not None
    assert wi.status == "COMPLETED"
    assert wi.result_payload == {"greeting": "Hello, Alice!", "count": 42}


# ---------------------------------------------------------------------------
# 2. Zero-Polling Role Inbox Auto-Push + Organ (Feishu Human) Closed Loop
# ---------------------------------------------------------------------------
class ScriptedSalesManagerLLM:
    def __init__(self) -> None:
        self.seen_system_prompts: list[str] = []
        self.seen_tool_names: list[list[str]] = []
        self._turn = 0

    def complete(
        self,
        *,
        system_prompt: str,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]],
    ) -> LLMResponse:
        self.seen_system_prompts.append(system_prompt)
        self.seen_tool_names.append([t["name"] for t in tools])
        self._turn += 1

        if self._turn == 1:
            return LLMResponse(
                text="Trying SalesOrder.confirm per SOP.",
                tool_calls=(ToolCall("SalesOrder.confirm", {"order_id": "SO-BIG"}),),
            )
        if self._turn == 2:
            last_msg = json.loads(messages[-1]["content"])
            assert last_msg["error"] == "CREDIT_LIMIT_EXCEEDED"
            return LLMResponse(
                text="Over credit limit; escalating CreditApprovalCard to FinanceHuman.",
                tool_calls=(
                    ToolCall(
                        "escalate_credit_approval",
                        {
                            "card_id": "CARD-FIN-1",
                            "order_id": "SO-BIG",
                            "summary": "Approve over-credit order SO-BIG (25,000 vs 10,000)",
                        },
                    ),
                    ToolCall(
                        "WorkItem.complete",
                        {"item_id": "WI-REVIEW-1", "resolution": "Escalated as CARD-FIN-1"},
                    ),
                ),
            )
        return LLMResponse(text="Done.")


def test_zero_polling_inbox_push_role_runner_and_human_organ() -> None:
    runtime = OntologyRuntime(o2c)
    llm = ScriptedSalesManagerLLM()
    runner = runtime.bind_role(SalesManager, llm, rls_tags={"org": "HQ"})
    feishu_human = OrganAdapter(executor=None, channel="feishu")
    runtime.bind(FinanceHuman, feishu_human)

    admin_sdk = runtime.osdk(Actor(actor_id="admin", role="admin", unmasked=True))
    rep_sdk = runtime.osdk(Actor(actor_id="u:rep", role="SalesRep", rls_tags={"org": "HQ"}))

    admin_sdk.actions.invoke(sync_customer_from_crm, customer_id="CUST-1", name="Acme", org="HQ", credit_limit=10000.0)
    rep_sdk.actions.invoke(create_order, order_id="SO-BIG", customer_id="CUST-1", amount_total=25000.0)

    # Sending a WorkItem to SalesManager AUTOMATICALLY wakes up SalesManager via Post-Commit push,
    # which in turn emits CreditApprovalCard that AUTOMATICALLY pushes into FinanceHuman's Feishu inbox!
    rep_sdk.actions.invoke(
        send_work_item,
        item_id="WI-REVIEW-1",
        to_target="SalesManager",
        summary="Review high-value order SO-BIG",
        payload={"order_id": "SO-BIG", "amount_total": 25000.0},
    )

    # Zero polling happened anywhere!
    assert len(runner.traces) == 1
    assert runner.traces[0].work_item_status == "COMPLETED"
    assert "CREDIT_LIMIT_EXCEEDED" in llm.seen_system_prompts[0]
    assert "complete_delivery" not in llm.seen_tool_names[0]

    # FinanceHuman Feishu OrganAdapter already received the card via push!
    assert len(feishu_human.pending_commands) == 1
    cmd = feishu_human.pending_commands[0]
    assert cmd.command_id == "CARD-FIN-1"
    assert cmd.skill == "approve_credit_exception"
    assert "_entity_type" not in cmd.context

    # Human clicks Approve in Feishu -> Adapter completes WorkItem via OSDK
    feishu_human.submit_async_result(
        runtime,
        command_id="CARD-FIN-1",
        responder_id="cfo_zhang",
        approved=True,
        summary="Approved on Q4 deposit",
        artifacts={"approved_limit": 25000.0},
    )
    closed_card = admin_sdk.objects(CreditApprovalCard).get("CARD-FIN-1")
    assert closed_card is not None
    assert closed_card.status == "COMPLETED"
    assert closed_card.requested_amount == 25000.0
    assert closed_card.result_payload == {"approved_limit": 25000.0}


# ---------------------------------------------------------------------------
# 3. Peripheral AgentInterface: Coding WorkBuddy (organ) vs SupplierCorp (counterparty)
# ---------------------------------------------------------------------------
def test_agent_interface_trust_boundary_workbuddy_organ_vs_supplier_counterparty() -> None:
    dev_onto = Ontology("dev_and_supply", extends=(o2c,))

    # Gate 4: AgentInterface without explicit trust='organ' | 'counterparty' is rejected at PIM compile time!
    with pytest.raises(ValueError, match="MUST explicitly declare trust"):
        @dev_onto.agent_interface
        class AmbiguousAgent(AgentInterface):
            pass

    @dev_onto.agent_interface
    class WorkBuddy(AgentInterface):
        """Controlled peripheral coding organ (100% oblivious to internal ontology)."""

        trust = "organ"
        protocol = "a2a/v1"

        @skill(input_modes=("text", "repo"), output_modes=("commit_sha", "test_report"))
        def implement_feature(self) -> str:
            """Implement requested feature in repo and return commit SHA + test results."""

    runtime = OntologyRuntime(dev_onto)

    # Gate 4: Cannot bind OrganAdapter to counterparty, or CounterpartyAdapter to organ!
    with pytest.raises(GovernanceViolationError) as exc_m1:
        runtime.bind(SupplierCorp, OrganAdapter())
    assert exc_m1.value.code == "TRUST_BOUNDARY_MISMATCH"

    with pytest.raises(GovernanceViolationError) as exc_m2:
        runtime.bind(WorkBuddy, CounterpartyAdapter())
    assert exc_m2.value.code == "TRUST_BOUNDARY_MISMATCH"

    # Bind WorkBuddy (organ: receives Command, never sees OSDK or ontology internals)
    def _workbuddy_code(cmd: OrganCommand) -> OrganArtifact:
        assert cmd.skill == "implement_feature"
        assert "repo" in cmd.context
        return OrganArtifact(
            ok=True,
            summary="Implemented feature and 12/12 tests passed",
            artifacts={"commit_sha": "a1b2c3d", "tests_passed": 12},
        )

    runtime.bind(WorkBuddy, OrganAdapter(executor=_workbuddy_code, channel="a2a"))

    # Bind SupplierCorp (counterparty: independent will — rejects lowball offer with counter-terms!)
    def _supplier_negotiate(env: CounterpartyEnvelope) -> CounterpartyResponse:
        # Private internal fields were automatically stripped before leaving trust boundary!
        assert "internal_max_budget" not in env.rea_payload
        assert env.protocol == "open-ontology-rea-waist/v1"
        return CounterpartyResponse(
            accepted=False,
            message="Unit price too low; counter-offer submitted",
            counter_terms={"unit_price": 120.0, "lead_time_days": 14},
        )

    runtime.bind(SupplierCorp, CounterpartyAdapter(negotiator=_supplier_negotiate))

    admin_sdk = runtime.osdk(Actor(actor_id="admin", role="admin", unmasked=True))

    # Dispatch coding task to WorkBuddy organ (auto-pushes Post-Commit!)
    admin_sdk.actions.invoke(
        send_work_item,
        item_id="WI-CODE-1",
        to_target="WorkBuddy",
        operation="implement_feature",
        summary="Add CSV export endpoint",
        payload={"repo": "git://repo/app", "branch": "feat/csv"},
    )
    wi_code = admin_sdk.work_items.get("WI-CODE-1")
    assert wi_code.status == "COMPLETED"
    assert wi_code.result_payload["commit_sha"] == "a1b2c3d"

    # Dispatch purchase proposal to external SupplierCorp counterparty (auto-pushes Post-Commit!)
    admin_sdk.actions.invoke(
        send_work_item,
        item_id="WI-RFQ-1",
        to_target="SupplierCorp",
        operation="negotiate_supply",
        summary="RFQ for 500 servo motors at $95/unit",
        payload={"sku": "SERVO-500", "qty": 500, "unit_price": 95.0, "internal_max_budget": 130.0},
    )
    wi_rfq = admin_sdk.work_items.get("WI-RFQ-1")
    assert wi_rfq.status == "REJECTED"
    assert wi_rfq.result_payload["counter_terms"]["unit_price"] == 120.0


# ---------------------------------------------------------------------------
# 4. Zero-Overlay Heterogeneous Bidirectional CRM Sync (Echo Suppression + CAS + Observe-Before-Retry)
# ---------------------------------------------------------------------------
def test_zero_overlay_bidirectional_crm_sync_echo_suppression_and_cas_conflict() -> None:
    # Legacy CRM with completely different field names & formats!
    crm_db: dict[str, dict[str, Any]] = {
        "42": {"acct_id": 42, "company_name": "Acme Ltd", "phone_num": "138-0000-1111", "tier_code": 2, "legacy_ui_color": "blue"},
    }
    tier_to_level = {1: "GOLD", 2: "SILVER", 3: "BRONZE"}
    level_to_tier = {v: k for k, v in tier_to_level.items()}

    def _ext_to_onto(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "name": row["company_name"],
            "phone": row["phone_num"].replace("-", ""),
            "level": tier_to_level[row["tier_code"]],
        }

    def _onto_to_ext(changes: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if "name" in changes:
            out["company_name"] = changes["name"]
        if "phone" in changes:
            p = changes["phone"]
            out["phone_num"] = f"{p[:3]}-{p[3:7]}-{p[7:]}" if len(p) == 11 else p
        if "level" in changes:
            out["tier_code"] = level_to_tier[changes["level"]]
        return out

    crm_actor = Actor(actor_id="adapter:crm", role="CrmSyncBot", rls_tags={"org": "HQ"}, unmasked=True)
    crm_adapter = BidirectionalSyncAdapter(
        service_name="LegacyCrmService",
        id_prefix="CUST-",
        ext_to_onto_transform=_ext_to_onto,
        onto_to_ext_transform=_onto_to_ext,
        read_external=lambda ext_id: crm_db.get(ext_id),
        write_external=lambda ext_id, patch: crm_db[ext_id].update(patch),
        uplink_action="sync_customer_from_crm",
        pk_param_name="customer_id",
        actor=crm_actor,
    )

    runtime = OntologyRuntime(o2c)
    runtime.bind(LegacyCrmService, crm_adapter)
    mgr_sdk = runtime.osdk(Actor(actor_id="u:mgr", role="SalesManager", rls_tags={"org": "HQ"}))

    # A. Uplink initial sync (CRM -> Brain via OSDK @action)
    rep1 = crm_adapter.sync_from_external(runtime, list(crm_db.values()), external_id_field="acct_id")
    assert rep1.pushed_to_brain == 1
    assert mgr_sdk.objects(CustomerProfile).get("CUST-42").phone == "13800001111"
    assert mgr_sdk.objects(CustomerProfile).get("CUST-42").level == "SILVER"

    # Brain sets brain-owned fields that DO NOT exist in legacy CRM
    mgr_sdk.actions.invoke(sync_customer_from_crm, customer_id="CUST-42", credit_limit=50000.0, ai_churn_risk=0.82)

    # B. CRM updates tier_code -> 1 (GOLD). Uplink pushes ONLY level='GOLD'; brain fields stay untouched!
    crm_db["42"]["tier_code"] = 1
    rep2 = crm_adapter.sync_from_external(runtime, list(crm_db.values()), external_id_field="acct_id")
    assert rep2.deltas == {"CUST-42": {"level": "GOLD"}}
    cust = mgr_sdk.objects(CustomerProfile).get("CUST-42")
    assert cust.level == "GOLD"
    assert cust.credit_limit == 50000.0
    assert cust.ai_churn_risk == 0.82

    # C. Downlink sync (Brain -> CRM via WorkItem Post-Commit push) + Echo Suppression!
    mgr_sdk.objects(CustomerProfile).get("CUST-42").update_phone(
        new_phone="13911112222",
        sync_work_item_id="WI-CRM-SYNC-1",
    )
    assert crm_db["42"]["phone_num"] == "139-1111-2222"
    assert runtime.osdk(crm_actor).work_items.get("WI-CRM-SYNC-1").status == "COMPLETED"

    # Next CRM poll echoes the same row back -> Echo Suppression skips it completely (no ping-pong loop!)
    rep_echo = crm_adapter.sync_from_external(runtime, list(crm_db.values()), external_id_field="acct_id")
    assert rep_echo.pushed_to_brain == 0
    assert rep_echo.skipped_echo_or_unchanged == 1

    # D. Concurrent split-brain conflict detected via CAS (never silently overwrites!)
    # Someone edits legacy CRM directly behind Brain's back:
    crm_db["42"]["phone_num"] = "139-9999-8888"
    # Brain attempts to update based on stale old value '13911112222':
    mgr_sdk.objects(CustomerProfile).get("CUST-42").update_phone(
        new_phone="13977776666",
        sync_work_item_id="WI-CRM-CONFLICT",
    )
    wi_conflict = runtime.osdk(crm_actor).work_items.get("WI-CRM-CONFLICT")
    assert wi_conflict.status == "REJECTED"
    assert wi_conflict.result_payload["error_code"] == "CAS_CONFLICT"
    # Legacy CRM value was NOT clobbered!
    assert crm_db["42"]["phone_num"] == "139-9999-8888"

    # E. Timeout Observe-Before-Retry inside adapter
    recon = crm_adapter.reconcile_after_timeout(
        "CUST-42",
        expected_before={"phone": "13911112222"},
        expected_after={"phone": "13999998888"},
    )
    assert recon.physical_already_matched is True
    assert recon.recommended_action == "CONFIRM_COMMITTED"


# ---------------------------------------------------------------------------
# 5. Pure @readonly External Service (LawRagService) & 6. First-Class Clock
# ---------------------------------------------------------------------------
def test_readonly_rag_service_and_first_class_clock_deadlines() -> None:
    t0 = datetime(2026, 1, 1, 9, 0, tzinfo=timezone.utc)
    runtime = OntologyRuntime(o2c, start_time=t0)

    # Bind pure read-only LawRagService (zero WorkItem ceremony!)
    def _search_policy(*, query: str) -> list[dict[str, str]]:
        return [{"clause_id": "ART-20", "excerpt": f"Statutory 20-day review limit matching: {query}"}]

    runtime.bind(LawRagService, ServiceAdapter({"search_policy": _search_policy}))

    admin_sdk = runtime.osdk(Actor(actor_id="admin", role="admin", unmasked=True))
    mgr_sdk = runtime.osdk(Actor(actor_id="u:mgr", role="SalesManager", rls_tags={"org": "HQ"}))

    # Direct read-only RAG query returns typed LawCitation objects without writing ledger/WorkItem
    before_ledger = len(mgr_sdk.ledger())
    citations = mgr_sdk.call_readonly_service(LawRagService, "search_policy", query="20-day deadline")
    assert len(citations) == 1
    assert isinstance(citations[0], LawCitation)
    assert citations[0].clause_id == "ART-20"
    assert len(mgr_sdk.ledger()) == before_ledger

    # Schedule a 20-day statutory deadline on Clock
    admin_sdk.actions.invoke(sync_customer_from_crm, customer_id="C1", name="Acme", org="HQ", credit_limit=10000.0)
    mgr_sdk.actions.invoke(create_order, order_id="SO-DL-1", customer_id="C1", amount_total=500.0)
    mgr_sdk.objects(SalesOrder).get("SO-DL-1").confirm()

    clock_actor = Actor(actor_id="system:clock", role="ClockDaemon", rls_tags={"org": "HQ"})
    runtime.clock.schedule_at(
        t0 + timedelta(days=20),
        actor=clock_actor,
        action=SalesOrder.mark_overdue,
        order_id="SO-DL-1",
        reason="20_day_deadline_exceeded",
    )

    # At day 19: still confirmed
    runtime.clock.advance_to(t0 + timedelta(days=19))
    assert mgr_sdk.objects(SalesOrder).get("SO-DL-1").status == "confirmed"

    # At day 20: Clock automatically invokes governed @action via OSDK!
    fired = runtime.clock.advance_to(t0 + timedelta(days=20))
    assert len(fired) == 1
    assert fired[0].status == "COMMITTED"
    order = mgr_sdk.objects(SalesOrder).get("SO-DL-1")
    assert order.status == "overdue"
    assert order.ai_risk_note == "20_day_deadline_exceeded"


# ---------------------------------------------------------------------------
# 7. AI-FDE Wiring Discovery & Static Pre-Flight Verification Gate
# ---------------------------------------------------------------------------
def test_ai_fde_unbound_targets_and_verify_wiring_gate() -> None:
    runtime = OntologyRuntime(o2c)

    # 1. Before wiring: unbound_targets() gives AI-FDE an exact checklist of missing body parts
    checklist = runtime.unbound_targets()
    assert set(checklist["roles"]) == {"SalesRep", "SalesManager"}
    assert set(checklist["service_interfaces"]) == {"LegacyCrmService", "LawRagService"}
    assert set(checklist["agent_interfaces"]) == {"FinanceHuman", "SupplierCorp"}

    with pytest.raises(GovernanceViolationError) as exc_fail:
        runtime.verify_wiring()
    assert exc_fail.value.code == "WIRING_VERIFICATION_FAILED"
    assert "Unbound ServiceInterfaces" in str(exc_fail.value)

    # 2. Binding a ServiceAdapter that forgets to implement a declared operation is caught!
    runtime.bind(LawRagService, ServiceAdapter({}))
    with pytest.raises(GovernanceViolationError) as exc_missing_op:
        runtime.verify_wiring(require_all_roles=False, require_all_agents=False, require_all_services=False)
    assert exc_missing_op.value.code == "WIRING_VERIFICATION_FAILED"
    assert "missing handler for operation 'search_policy'" in str(exc_missing_op.value)

    # 3. Complete valid wiring passes verify_wiring() cleanly
    dummy_llm = ScriptedSalesManagerLLM()
    runtime.bind_role("SalesRep", dummy_llm)
    runtime.bind_role(SalesManager, dummy_llm)
    runtime.bind(LawRagService, ServiceAdapter({"search_policy": lambda query: []}))
    runtime.bind(
        LegacyCrmService,
        ServiceAdapter({"patch_account": lambda customer_id, changes, expected_before: {}}),
    )
    runtime.bind(FinanceHuman, OrganAdapter(channel="feishu"))
    runtime.bind(SupplierCorp, CounterpartyAdapter())

    assert runtime.unbound_targets() == {"roles": [], "service_interfaces": [], "agent_interfaces": []}
    report = runtime.verify_wiring()
    assert report["ok"] is True
    assert set(report["bound_services"]) == {"LawRagService", "LegacyCrmService"}
    assert set(report["bound_agents"]) == {"FinanceHuman", "SupplierCorp"}
