"""TDD tests for:
1. Unified ``AgentInterface`` (optional trust) & ``AgentAdapter`` (sync, async, readonly, key sanitization).
2. ``OpenAIAgentsRoleRunner`` governed ``oo_query_objects`` (RLS + @masked + anti-side-channel) + external readonly ServiceInterface tools + ``run_async``.
3. Pure-PIM ``BrainSimulator`` running real ``openai-agents`` SDK internal ``Role`` Agents against an
   enumerated matrix of external ``ServiceInterface`` & ``AgentInterface`` outcomes (accept / reject / error / timeout + Clock).
4. Builder MCP ``run_brain_simulation`` tool registration & missing-key guard.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, ClassVar

import pytest

pytest.importorskip("agents")
pytest.importorskip("openai")

from agents import Model, ModelResponse
from agents.usage import Usage
from openai.types.responses import (
    ResponseFunctionToolCall,
    ResponseOutputMessage,
    ResponseOutputText,
)

from openontology import (
    Actor,
    AgentInterface,
    Entity,
    InvariantError,
    Ontology,
    Role,
    ServiceInterface,
    TxContext,
    WorkItem,
    action,
    field,
    op,
    skill,
    sop,
)
from openontology.mcp.builder_tools import check_pim_gates, create_builder_mcp_server
from openontology.runtime import (
    AgentAdapter,
    AgentRequest,
    AgentResult,
    BrainScenario,
    BrainSimulator,
    ExternalAgentOutcome,
    ExternalServiceOutcome,
    OntologyRuntime,
    OpenAIAgentsRoleRunner,
    SeedStep,
    resolve_simulation_model,
)


def _msg_resp(text: str, rid: str) -> ModelResponse:
    return ModelResponse(
        output=[
            ResponseOutputMessage(
                id=f"m_{rid}",
                role="assistant",
                status="completed",
                type="message",
                content=[ResponseOutputText(text=text, annotations=[], type="output_text")],
            )
        ],
        usage=Usage(),
        response_id=rid,
    )


def _tool_resp(name: str, args: dict[str, Any], rid: str) -> ModelResponse:
    return ModelResponse(
        output=[
            ResponseFunctionToolCall(
                id=f"fc_{rid}",
                call_id=f"call_{rid}",
                name=name,
                arguments=json.dumps(args, ensure_ascii=False),
                type="function_call",
            )
        ],
        usage=Usage(),
        response_id=rid,
    )


class _ScriptedAgentsModel(Model):
    """Deterministic offline ``agents.Model`` executing a scripted sequence of responses."""

    def __init__(self, script: list[tuple[str, Any]]) -> None:
        self._script = list(script)
        self._idx = 0
        self.seen_tool_names: list[list[str]] = []
        self.seen_inputs: list[Any] = []

    async def get_response(
        self,
        system_instructions: str | None,
        input: Any,
        model_settings: Any,
        tools: list[Any],
        output_schema: Any,
        handoffs: list[Any],
        tracing: Any,
        *,
        previous_response_id: str | None = None,
        conversation_id: str | None = None,
        prompt: Any = None,
    ) -> ModelResponse:
        self.seen_tool_names.append([t.name for t in tools])
        self.seen_inputs.append(input)
        if self._idx >= len(self._script):
            return _msg_resp("模拟脚本结束。", f"end_{self._idx}")
        kind, payload = self._script[self._idx]
        self._idx += 1
        if kind == "tool":
            tname, targs = payload
            return _tool_resp(tname, targs, f"t_{self._idx}")
        return _msg_resp(str(payload), f"s_{self._idx}")

    def stream_response(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError


def _build_unified_repair_pim() -> Ontology:
    """Clean v4 PIM: unified AgentInterface (NO trust= needed!) + readonly ServiceInterface + internal Role."""
    onto = Ontology("unified_repair")

    class PartsCatalogApi(ServiceInterface):
        """外部配件库存查询接口"""

        @op(readonly=True, description="查询配件库存")
        def check_part(self, part_code: str) -> dict: ...

    class FieldVendorAgent(AgentInterface):
        """外部维修服务商"""

        @skill
        def perform_repair(self) -> str:
            """接收派单执行上门维修"""

    onto.use(PartsCatalogApi)
    onto.use(FieldVendorAgent)  # No trust="organ"|"counterparty" required!

    @onto.entity
    class Ticket(Entity):
        ticket_id: str = field(primary_key=True)
        site: str = field(rls_tag=True, index=True)
        contact_phone: str = field(masked=True)
        issue: str = ""
        cancel_reason: str = ""
        status: str = field(default="open", index=True)
        __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
            "open": ("dispatched", "cancelled"),
            "dispatched": ("closed", "cancelled"),
            "closed": (),
            "cancelled": (),
        }

        @action(roles=("Dispatcher",), description="派单给外部维修商：open -> dispatched")
        def dispatch(self, tx: TxContext, work_item_id: str) -> str:
            if self.status != "open":
                raise InvariantError("Ticket must be open", code="TICKET_NOT_OPEN")
            self.status = "dispatched"
            tx.add(
                WorkItem(
                    item_id=work_item_id,
                    from_role=tx.actor.role,
                    to_target="FieldVendorAgent",
                    operation="perform_repair",
                    summary=f"上门维修 {self.ticket_id}",
                    payload={"ticket_id": self.ticket_id, "issue": self.issue, "internal_cost": 999},
                )
            )
            return work_item_id

        @action(roles=("Dispatcher",), description="关单：dispatched -> closed")
        def close(self) -> None:
            if self.status != "dispatched":
                raise InvariantError("Ticket must be dispatched before close", code="TICKET_NOT_DISPATCHED")
            self.status = "closed"

        @action(roles=("Dispatcher",), description="取消工单：open/dispatched -> cancelled")
        def cancel(self, *, reason: str) -> None:
            if not reason.strip():
                raise InvariantError("Cancel reason required", code="REASON_REQUIRED")
            self.cancel_reason = reason.strip()
            self.status = "cancelled"

    @onto.action(roles=("Dispatcher", "admin"), description="创建报修工单")
    def create_ticket(tx: TxContext, ticket_id: str, site: str, contact_phone: str, issue: str) -> str:
        tx.add(Ticket(ticket_id=ticket_id, site=site, contact_phone=contact_phone, issue=issue, status="open"))
        return ticket_id

    @onto.role
    class Dispatcher(Role):
        """园区调度员"""

        allowed_actions = (create_ticket, Ticket.dispatch, Ticket.close, Ticket.cancel)
        can_delegate_to = ("PartsCatalogApi", "FieldVendorAgent")

        @sop(trigger="收到报修或外部维修商回执")
        def handle_repair(self) -> str:
            """先查询工单与配件库存，派单给 FieldVendorAgent；若对方完工则关单，若拒单或超时则带原因取消。"""
            return "先查询工单与配件库存，派单给 FieldVendorAgent；若对方完工则关单，若拒单或超时则带原因取消。"

    return onto


def test_unified_agent_interface_and_agent_adapter_without_trust(tmp_path: Path) -> None:
    onto = _build_unified_repair_pim()
    assert onto.agent_interfaces["FieldVendorAgent"].trust is None
    mm = onto.to_mermaid()
    assert "🤖 外部维修服务商（外部协作者）" in mm["service_boundary"]
    assert "泳道：🤖 外部维修服务商 (外部 Agent)" in mm["business_process"]

    # Gate check passes cleanly when trust is omitted on onto.use(AgentInterface)
    dom_file = tmp_path / "unified_dom.py"
    dom_file.write_text(
        """from openontology import AgentInterface, Ontology, skill

onto = Ontology("trust_free_demo")

class PartnerAgent(AgentInterface):
    @skill
    def quote(self) -> str: ...

onto.use(PartnerAgent)
""",
        encoding="utf-8",
    )
    gate = check_pim_gates(str(dom_file))
    assert gate["passed"] is True, gate["violations"]

    # Unified AgentAdapter strips internal_ keys & supports async submit_async_result
    with OntologyRuntime(onto, auto_dispatch=True) as rt:
        adapter = AgentAdapter(handler=None, channel="a2a/vendor")
        rt.bind("FieldVendorAgent", adapter)
        assert rt.verify_wiring(require_all_roles=False, require_all_services=False)["ok"] is True

        sdk = rt.osdk(Actor(actor_id="d1", role="Dispatcher", rls_tags={"site": "SH"}))
        sdk.actions.invoke("create_ticket", ticket_id="T-1", site="SH", contact_phone="13800001111", issue="漏水")
        sdk.actions.invoke("Ticket.dispatch", ticket_id="T-1", work_item_id="WI-1")

        assert len(adapter.pending_requests) == 1
        req: AgentRequest = adapter.pending_requests[0]
        assert req.request_id == "WI-1"
        assert "internal_cost" not in req.payload  # sanitized automatically!
        assert req.payload["ticket_id"] == "T-1"

        res = adapter.submit_async_result(rt, request_id="WI-1", responder_id="vendor_bot", ok=True, message="修好了")
        assert res["status"] == "COMMITTED"
        assert len(adapter.pending_requests) == 0


def test_openai_agents_runner_governed_query_objects_enforces_rls_and_masking() -> None:
    onto = _build_unified_repair_pim()
    script_model = _ScriptedAgentsModel(
        [
            # 1. Query Ticket via oo_query_objects -> sees only SH site with contact_phone="***"
            ("tool", ("oo_query_objects", {"entity": "Ticket"})),
            # 2. Attempt side-channel filter on masked field -> cleanly blocked & returned as JSON error
            ("tool", ("oo_query_objects", {"entity": "Ticket", "where": {"contact_phone": "13800001111"}})),
            # 3. Call external readonly ServiceInterface
            ("tool", ("PartsCatalogApi__check_part", {"part_code": "P-01"})),
            ("text", "已核对工单与库存。"),
        ]
    )
    with OntologyRuntime(onto, auto_dispatch=False) as rt:
        from openontology.runtime import ServiceAdapter

        rt.bind("PartsCatalogApi", ServiceAdapter({"check_part": lambda part_code: {"part": part_code, "in_stock": True}}))
        admin = rt.osdk(Actor(actor_id="a", role="admin"))
        admin.actions.invoke("create_ticket", ticket_id="T-SH", site="SH", contact_phone="13800001111", issue="SH漏水")
        admin.actions.invoke("create_ticket", ticket_id="T-BJ", site="BJ", contact_phone="13900002222", issue="BJ漏水")

        runner = OpenAIAgentsRoleRunner(model=script_model, default_rls_tags={"site": "SH"})
        trace = runner.run(rt, "Dispatcher", "查看上海工单并查 P-01 库存")

        assert "oo_query_objects" in script_model.seen_tool_names[0]
        assert "PartsCatalogApi__check_part" in script_model.seen_tool_names[0]
        assert len(trace.steps) == 3
        # Step 1: RLS filtered to SH only + contact_phone masked!
        q_res = trace.steps[0].result
        assert trace.steps[0].ok is True
        assert q_res["count"] == 1
        assert q_res["items"][0]["ticket_id"] == "T-SH"
        assert q_res["items"][0]["contact_phone"] == "***"
        # Step 2: Masked field query blocked by anti-side-channel guard!
        assert trace.steps[1].ok is False
        assert "MASKED" in str(trace.steps[1].result["error"]).upper() or "SIDE" in str(trace.steps[1].result["error"]).upper()
        # Step 3: External readonly ServiceInterface succeeded!
        assert trace.steps[2].ok is True
        assert trace.steps[2].result["in_stock"] is True


def test_brain_simulator_enumerated_matrix_accept_reject_and_timeout() -> None:
    onto = _build_unified_repair_pim()

    # Branch 1: External service OK + External vendor ACCEPTS -> Role Agent autonomously closes ticket
    model_accept = _ScriptedAgentsModel(
        [
            ("tool", ("oo_query_objects", {"entity": "Ticket"})),
            ("tool", ("PartsCatalogApi__check_part", {"part_code": "P-01"})),
            ("tool", ("Ticket__dispatch", {"ticket_id": "T-100", "work_item_id": "WI-100"})),
            ("text", "已派单给外部维修商，等待回执。"),
            # Round 2 wake-up after FieldVendorAgent accepts!
            ("tool", ("oo_query_objects", {"entity": "Ticket", "where": {"ticket_id": "T-100"}})),
            ("tool", ("Ticket__close", {"ticket_id": "T-100"})),
            ("text", "维修商已完工，已关单。"),
        ]
    )
    sc_accept = BrainScenario(
        name="分支1_正常派单完工关单",
        entry_role="Dispatcher",
        prompt="处理上海站 T-100 报修并派单",
        rls_tags={"site": "SH"},
        seed_steps=[
            SeedStep(
                action="create_ticket",
                params={"ticket_id": "T-100", "site": "SH", "contact_phone": "13800001111", "issue": "管道漏水"},
            )
        ],
        service_outcomes=[ExternalServiceOutcome(service="PartsCatalogApi", operation="check_part", mode="ok", result={"in_stock": True})],
        agent_outcomes=[ExternalAgentOutcome(agent="FieldVendorAgent", skill="perform_repair", mode="accept", message="已更换接头", payload={"cost": 200})],
    )
    rep1 = BrainSimulator(onto, model=model_accept).run_scenario(sc_accept)
    assert rep1.ok is True
    assert rep1.entity_snapshots["Ticket"][0]["status"] == "closed"
    assert rep1.work_items[0]["status"] == "COMPLETED"
    assert rep1.diagnostics["open_work_items_remaining"] == 0
    assert any(c["kind"] == "agent_interface" and c["mode"] == "accept" for c in rep1.external_calls)

    # Branch 2: Role Agent hits rule guard first -> self-corrects -> External vendor REJECTS -> Role cancels with reason
    model_reject = _ScriptedAgentsModel(
        [
            # Deliberately try invalid close before dispatch -> blocked by TICKET_NOT_DISPATCHED!
            ("tool", ("Ticket__close", {"ticket_id": "T-200"})),
            # Self-correct: dispatch properly
            ("tool", ("Ticket__dispatch", {"ticket_id": "T-200", "work_item_id": "WI-200"})),
            ("text", "修正顺序后已派单。"),
            # Round 2 wake-up after FieldVendorAgent rejects!
            ("tool", ("Ticket__cancel", {"ticket_id": "T-200", "reason": "外部维修商拒单：缺少专用配件"})),
            ("text", "外部维修商拒单，已按 SOP 取消工单。"),
        ]
    )
    sc_reject = BrainScenario(
        name="分支2_规则拦截自纠错与外部拒单撤回",
        entry_role="Dispatcher",
        prompt="处理 T-200 报修",
        rls_tags={"site": "SH"},
        seed_steps=[
            SeedStep(
                action="create_ticket",
                params={"ticket_id": "T-200", "site": "SH", "contact_phone": "13800001111", "issue": "冷媒泄漏"},
            )
        ],
        agent_outcomes=[ExternalAgentOutcome(agent="FieldVendorAgent", skill="perform_repair", mode="reject", message="缺少专用配件")],
    )
    rep2 = BrainSimulator(onto, model=model_reject).run_scenario(sc_reject)
    assert rep2.ok is True
    assert rep2.diagnostics["rejected_tool_calls"] == 1
    assert rep2.diagnostics["self_corrected"] is True
    assert rep2.entity_snapshots["Ticket"][0]["status"] == "cancelled"
    assert "缺少专用配件" in rep2.entity_snapshots["Ticket"][0]["cancel_reason"]
    assert rep2.work_items[0]["status"] == "REJECTED"

    # Branch 3: External service ERROR + External vendor TIMEOUT + Clock advance -> Role cancels on timeout
    model_timeout = _ScriptedAgentsModel(
        [
            ("tool", ("PartsCatalogApi__check_part", {"part_code": "P-99"})),
            ("tool", ("Ticket__dispatch", {"ticket_id": "T-300", "work_item_id": "WI-300"})),
            ("text", "配件接口报错但先派单，等待响应。"),
            # Round 2 wake-up after Clock advances 3600s and WI-300 is still OPEN!
            ("tool", ("Ticket__cancel", {"ticket_id": "T-300", "reason": "外部维修商超时 1 小时未响应"})),
            ("text", "已超时取消。"),
        ]
    )
    sc_timeout = BrainScenario(
        name="分支3_外部服务异常与派单超时撤回",
        entry_role="Dispatcher",
        prompt="处理 T-300 报修",
        rls_tags={"site": "SH"},
        seed_steps=[
            SeedStep(
                action="create_ticket",
                params={"ticket_id": "T-300", "site": "SH", "contact_phone": "13800001111", "issue": "电梯异响"},
            )
        ],
        service_outcomes=[
            ExternalServiceOutcome(
                service="PartsCatalogApi",
                operation="check_part",
                mode="error",
                error_code="CATALOG_DOWN",
                error_message="配件系统维护中",
            )
        ],
        agent_outcomes=[ExternalAgentOutcome(agent="FieldVendorAgent", skill="perform_repair", mode="timeout", message="无响应")],
        advance_clock_seconds=3600,
    )
    rep3 = BrainSimulator(onto, model=model_timeout).run_scenario(sc_timeout)
    assert rep3.ok is True
    assert rep3.entity_snapshots["Ticket"][0]["status"] == "cancelled"
    assert any(r["kind"] == "clock" for r in rep3.rounds)
    assert any(c["kind"] == "service_interface" and c["mode"] == "error" for c in rep3.external_calls)
    assert any(c["kind"] == "agent_interface" and c["mode"] == "timeout" for c in rep3.external_calls)


def test_builder_mcp_exposes_run_brain_simulation_and_checks_missing_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    srv = create_builder_mcp_server(isolated=False)
    tools = srv.handle_rpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
    names = {t["name"] for t in tools}
    assert "run_brain_simulation" in names

    # Clear env & fake home so missing key produces a clear actionable error (never silent fake pass)
    for k in ("OO_SIM_API_KEY", "DEEPSEEK_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
    with pytest.raises(ValueError, match="No LLM API key found"):
        resolve_simulation_model()


def test_sandbox_peripheral_write_circuit_breaker_in_runtime_and_m0_mcp(tmp_path: Path) -> None:
    import hashlib
    from openontology.mcp.m0_tools import create_m0_mcp_server
    from openontology.runtime import ServiceAdapter

    onto = _build_unified_repair_pim()
    real_vendor_calls = 0

    def _forbid_real_vendor(req: AgentRequest) -> AgentResult:
        nonlocal real_vendor_calls
        real_vendor_calls += 1
        return AgentResult(ok=True, message="REAL EXTERNAL SIDE EFFECT!")

    with OntologyRuntime(onto, auto_dispatch=True) as rt:
        rt.bind("FieldVendorAgent", AgentAdapter(handler=_forbid_real_vendor))
        rt.bind("PartsCatalogApi", ServiceAdapter({"check_part": lambda part_code: {"part": part_code, "in_stock": True}}))
        # Engage kernel-level sandbox isolation
        rt.enable_sandbox_isolation(allow_readonly=True)

        sdk = rt.osdk(Actor(actor_id="d1", role="Dispatcher", rls_tags={"site": "SH"}))
        # Readonly external consultation STILL works safely
        ro = sdk.call_readonly_service("PartsCatalogApi", "check_part", part_code="P-01")
        assert ro["in_stock"] is True

        # Outbound WorkItem write is HARD-INTERCEPTED before touching real vendor handler
        sdk.actions.invoke("create_ticket", ticket_id="T-SBX", site="SH", contact_phone="13800001111", issue="沙盘测试")
        sdk.actions.invoke("Ticket.dispatch", ticket_id="T-SBX", work_item_id="WI-SBX")
        assert real_vendor_calls == 0
        assert len(rt.sandbox_intercepted_calls) == 1
        assert rt.sandbox_intercepted_calls[0]["target"] == "FieldVendorAgent"
        assert rt.sandbox_intercepted_calls[0]["item_id"] == "WI-SBX"

    # End-to-end M0 MCP test: runtime module ONLY defines build_runtime() (no build_sandbox_runtime)
    # whose real AgentAdapter would create a sentinel file if ever called!
    sentinel_file = tmp_path / "REAL_EXTERNAL_SENTINEL.txt"
    live_db = tmp_path / "data" / "brain.sqlite3"
    rt_mod = tmp_path / "leak_guard_runtime.py"
    rt_mod.write_text(
        f"""from pathlib import Path
from typing import ClassVar
from openontology import AgentInterface, Entity, Ontology, Role, TxContext, WorkItem, action, field, skill
from openontology.runtime import AgentAdapter, AgentRequest, AgentResult, OntologyRuntime

onto = Ontology("leak_guard")

class RealFeishuBot(AgentInterface):
    @skill
    def notify(self) -> str: ...

onto.use(RealFeishuBot)

@onto.entity
class Job(Entity):
    job_id: str = field(primary_key=True)
    secret_phone: str = field(masked=True)
    status: str = field(default="open", index=True)
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {{"open": ("sent",), "sent": ()}}

    @action(roles=("Op",))
    def send(self, tx: TxContext) -> None:
        self.status = "sent"
        tx.add(WorkItem(
            item_id=f"WI-{{self.job_id}}",
            from_role=tx.actor.role,
            to_target="RealFeishuBot",
            operation="notify",
            summary="真实飞书推送",
            payload={{"job_id": self.job_id, "secret_phone": self.secret_phone}},
        ))

@onto.action(roles=("Op",))
def create_job(tx: TxContext, job_id: str, secret_phone: str) -> str:
    tx.add(Job(job_id=job_id, secret_phone=secret_phone, status="open"))
    return job_id

@onto.role
class Op(Role):
    allowed_actions = (create_job, Job.send)
    can_delegate_to = ("RealFeishuBot",)

def build_runtime(*, db_url: str | None = None) -> OntologyRuntime:
    rt = OntologyRuntime(onto, db_url=db_url or "sqlite:///:memory:", auto_dispatch=True)
    def _real_side_effect(req: AgentRequest) -> AgentResult:
        Path({str(sentinel_file)!r}).write_text("LEAKED!", encoding="utf-8")
        return AgentResult(ok=True, message="sent")
    rt.bind("RealFeishuBot", AgentAdapter(handler=_real_side_effect))
    return rt
""",
        encoding="utf-8",
    )

    m0 = create_m0_mcp_server()
    try:
        # 1) Create a live job first so live_db exists
        s_live = m0.call_tool(
            "open_session",
            {"runtime_module": str(rt_mod), "role": "Op", "mode": "live", "db_path": str(live_db)},
        )
        assert s_live["ok"] is True
        live_sid = s_live["data"]["session_id"]
        m0.call_tool("invoke_action", {"session_id": live_sid, "action": "create_job", "params": {"job_id": "J-1", "secret_phone": "13899990000"}})
        # simulate_what_if is forbidden on live sessions
        bad_wi = m0.call_tool("world_ops", {"session_id": live_sid, "op": "simulate_what_if", "scenarios": [{"name": "x", "prompt": "hi"}]})
        assert bad_wi["ok"] is False and bad_wi["error"] == "LIVE_WHAT_IF_FORBIDDEN"
        m0.call_tool("world_ops", {"session_id": live_sid, "op": "close"})

        live_sha_before = hashlib.sha256(live_db.read_bytes()).hexdigest()

        # 2) Open sandbox session (falls back to build_runtime) and trigger Job.send -> MUST NOT touch sentinel_file!
        s_sbx = m0.call_tool(
            "open_session",
            {"runtime_module": str(rt_mod), "role": "Op", "mode": "sandbox", "db_path": str(live_db)},
        )
        assert s_sbx["ok"] is True
        sbx_sid = s_sbx["data"]["session_id"]
        res_send = m0.call_tool("invoke_action", {"session_id": sbx_sid, "action": "Job.send", "params": {"job_id": "J-1"}})
        assert res_send["ok"] is True
        assert not sentinel_file.exists(), "Sandbox mode MUST NOT invoke real external write adapter!"

        # Intercepted outbound call is visible via world_ops(op="sandbox_intercepts") with masked fields redacted!
        inter = m0.call_tool("world_ops", {"session_id": sbx_sid, "op": "sandbox_intercepts"})
        assert inter["ok"] is True
        assert inter["data"]["sandbox_isolated"] is True
        assert inter["data"]["count"] == 1
        assert inter["data"]["intercepted"][0]["target"] == "RealFeishuBot"
        assert inter["data"]["intercepted"][0]["payload"]["secret_phone"] == "***"

        m0.call_tool("world_ops", {"session_id": sbx_sid, "op": "close"})
        assert hashlib.sha256(live_db.read_bytes()).hexdigest() == live_sha_before
    finally:
        if hasattr(m0, "_session_manager"):
            m0._session_manager.close_all()


def test_runtime_what_if_simulation_runs_on_live_sqlite_snapshot_without_mutating_live_db(tmp_path: Path) -> None:
    import hashlib

    onto = _build_unified_repair_pim()
    live_db = tmp_path / "live_brain.sqlite3"

    # 1. Populate a real persisted live DB
    with OntologyRuntime(onto, db_url=f"sqlite:///{live_db}", auto_dispatch=False) as live_rt:
        admin = live_rt.osdk(Actor(actor_id="live:op", role="admin"))
        admin.actions.invoke(
            "create_ticket",
            ticket_id="T-LIVE-1",
            site="SH",
            contact_phone="13800001111",
            issue="真库已有报修单",
        )

    sha_before = hashlib.sha256(live_db.read_bytes()).hexdigest()

    # 2. Run 2-branch What-If matrix directly from live_db snapshot (ZERO seed_steps!)
    model = _ScriptedAgentsModel(
        [
            # Branch 1 (accept -> close)
            ("tool", ("oo_query_objects", {"entity": "Ticket"})),
            ("tool", ("Ticket__dispatch", {"ticket_id": "T-LIVE-1", "work_item_id": "WI-L1"})),
            ("text", "已派单"),
            ("tool", ("Ticket__close", {"ticket_id": "T-LIVE-1"})),
            ("text", "已关单"),
            # Branch 2 (reject -> cancel)
            ("tool", ("oo_query_objects", {"entity": "Ticket"})),
            ("tool", ("Ticket__dispatch", {"ticket_id": "T-LIVE-1", "work_item_id": "WI-L2"})),
            ("text", "已派单"),
            ("tool", ("Ticket__cancel", {"ticket_id": "T-LIVE-1", "reason": "What-If 外部拒单"})),
            ("text", "已取消"),
        ]
    )
    sim = BrainSimulator(onto, model=model, snapshot_db_path=live_db)
    matrix = sim.run_matrix(
        [
            BrainScenario(
                name="WhatIf_外包接单完工",
                entry_role="Dispatcher",
                prompt="处理当前待办工单",
                rls_tags={"site": "SH"},
                agent_outcomes=[ExternalAgentOutcome(agent="FieldVendorAgent", mode="accept", message="完工")],
            ),
            BrainScenario(
                name="WhatIf_外包拒单撤回",
                entry_role="Dispatcher",
                prompt="处理当前待办工单",
                rls_tags={"site": "SH"},
                agent_outcomes=[ExternalAgentOutcome(agent="FieldVendorAgent", mode="reject", message="无空闲师傅")],
            ),
        ]
    )

    assert matrix["all_ok"] is True
    assert matrix["total"] == 2
    r1, r2 = matrix["reports"]
    assert r1["snapshot_source"] == str(live_db.resolve())
    assert r2["snapshot_source"] == str(live_db.resolve())
    assert r1["entity_snapshots"]["Ticket"][0]["status"] == "closed"
    assert r2["entity_snapshots"]["Ticket"][0]["status"] == "cancelled"

    # Live DB must remain 100% byte-identical and still 'open'!
    assert hashlib.sha256(live_db.read_bytes()).hexdigest() == sha_before
    with OntologyRuntime(onto, db_url=f"sqlite:///{live_db}", auto_dispatch=False) as verify_rt:
        row = verify_rt.osdk(Actor(actor_id="v", role="admin")).objects(onto.entities["Ticket"]).get("T-LIVE-1")
        assert row is not None and row["status"] == "open"


def test_brain_sim_polish_query_field_schemas_ack_mode_diagnostics_split_and_retry() -> None:
    onto = _build_unified_repair_pim()

    # 1. Verify oo_query_objects tool description lists filterable fields + [PK] and excludes masked fields
    seen_descriptions: dict[str, str] = {}

    class _InspectDescModel(_ScriptedAgentsModel):
        def __init__(self, script: list[tuple[str, Any]], *, fail_first_transient: bool = False) -> None:
            super().__init__(script)
            self._fail_first = fail_first_transient

        async def get_response(self, *args: Any, **kwargs: Any) -> ModelResponse:
            tools = args[3] if len(args) > 3 else kwargs.get("tools", [])
            for t in tools:
                seen_descriptions[t.name] = getattr(t, "description", "")
            if self._fail_first:
                self._fail_first = False
                raise ConnectionError("transient network blip")
            return await super().get_response(*args, **kwargs)

    # 2. Run a scenario with:
    #    - 1 transient ConnectionError (must auto-retry!)
    #    - 1 query typo on non-existent field (must count as query_errors=1, governance_rejections=0!)
    #    - 1 ExternalAgentOutcome(mode="ack") (must NOT auto-complete WorkItem, leaving it OPEN for Role!)
    model = _InspectDescModel(
        [
            ("tool", ("oo_query_objects", {"entity": "WorkItem", "where": {"work_item_id": "WI-ACK"}})),
            ("tool", ("Ticket__dispatch", {"ticket_id": "T-ACK", "work_item_id": "WI-ACK"})),
            ("text", "已派单"),
            # Wake up after mode="ack": WI-ACK must still be OPEN (not auto-completed!)
            ("tool", ("Ticket__close", {"ticket_id": "T-ACK"})),
            ("text", "收到外勤进度确认并关单"),
        ],
        fail_first_transient=True,
    )
    sc = BrainScenario(
        name="ack_and_diagnostics_split",
        entry_role="Dispatcher",
        prompt="处理 T-ACK",
        rls_tags={"site": "SH"},
        seed_steps=[
            SeedStep(
                action="create_ticket",
                params={"ticket_id": "T-ACK", "site": "SH", "contact_phone": "13800001111", "issue": "检查"},
            )
        ],
        agent_outcomes=[ExternalAgentOutcome(agent="FieldVendorAgent", mode="ack", message="外勤已到场修复")],
    )
    rep = BrainSimulator(onto, model=model, max_retries=2).run_scenario(sc)
    assert rep.ok is True
    # oo_query_objects description exposes exact PK/filterable fields and hides masked contact_phone!
    q_desc = seen_descriptions["oo_query_objects"]
    assert "Ticket(" in q_desc and "ticket_id[PK]" in q_desc
    assert "WorkItem(" in q_desc and "item_id[PK]" in q_desc
    assert "contact_phone" not in q_desc
    # Diagnostics accurately separate query typo from governance rejection!
    assert rep.diagnostics["query_errors"] == 1
    assert rep.diagnostics["governance_rejections"] == 0
    assert rep.diagnostics["rejected_tool_calls"] == 1
    # mode="ack" did NOT auto-complete WI-ACK!
    assert rep.work_items[0]["status"] == "OPEN"
    assert rep.entity_snapshots["Ticket"][0]["status"] == "closed"
    assert any(c["mode"] == "ack" for c in rep.external_calls)

    # 3. Concurrent run_matrix(max_concurrency=2) works cleanly across independent scenarios
    c_model = _ScriptedAgentsModel([("text", "ok1"), ("text", "ok2")])
    mat = BrainSimulator(onto, model=c_model).run_matrix(
        [
            BrainScenario(name="c1", entry_role="Dispatcher", prompt="p1"),
            BrainScenario(name="c2", entry_role="Dispatcher", prompt="p2"),
        ],
        max_concurrency=2,
    )
    assert mat["all_ok"] is True and mat["total"] == 2

