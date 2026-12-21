"""TDD tests for OpenAI Agents SDK RoleRunner (``OpenAIAgentsRoleRunner``) and ``OpenAICompatibleLLMClient``.

Verifies against the REAL installed ``openai-agents`` SDK (``agents.Agent``, ``agents.Runner``,
``agents.FunctionTool``) using a deterministic offline ``agents.Model`` fake:
1. Only OSDK-governed ontology tools are injected into ``agents.Agent.tools`` (zero FS/shell tools).
2. Read-only mode (``run_readonly``) injects ONLY readonly ``Service.@op(readonly=True)`` tools
   and executes with ZERO ledger writes.
3. Post-Commit ``WorkItem`` auto-push triggers ``OpenAIAgentsRoleRunner.handle_work_item`` ->
   invokes governed ``Service.@op`` + ``WorkItem.complete`` via real ``FunctionTool``s.
4. Works seamlessly behind ``RuntimeGateway.invoke_agent(...)`` (including sync 200 OK & readonly consultation).
5. ``OpenAICompatibleLLMClient`` adapts OpenAI-compatible Chat Completions (OpenAI / DeepSeek) cleanly.
"""

from __future__ import annotations

import json
import re
from types import SimpleNamespace
from typing import Any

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
    Ontology,
    ReadContext,
    Role,
    Service,
    ServiceInterface,
    TxContext,
    Value,
    WorkItem,
    action,
    field,
    op,
    skill,
    sop,
)
from openontology.runtime import (
    OntologyRuntime,
    OpenAIAgentsRoleRunner,
    OpenAICompatibleLLMClient,
    RoleRunner,
    RuntimeGateway,
)


class StockView(Value):
    sku: str
    available: int


class InventoryContract(ServiceInterface):
    @op(readonly=True)
    def check_stock(self, sku: str) -> StockView: ...

    @op
    def reserve_stock(self, sku: str, qty: int) -> StockView: ...


class DeskContract(AgentInterface):
    protocol = "a2a/v1"

    @skill(readonly=True)
    def consult_stock(self) -> str:
        """Read-only stock consultation."""

    @skill
    def reserve_for_buyer(self) -> str:
        """Reserve stock and complete buyer request."""


class _OfflineAgentsModel(Model):
    """Deterministic ``agents.Model`` driving real ``agents.Runner.run_sync`` offline."""

    def __init__(self, mode: str) -> None:
        self.mode = mode
        self.seen_tool_names: list[list[str]] = []
        self._turn = 0

    async def get_response(
        self,
        system_instructions: str | None,
        input: Any,
        model_settings: Any,
        tools: list[Any],
        output_schema: Any,
        handoffs: list[Any],
        tracing: Any,
        **kwargs: Any,
    ) -> ModelResponse:
        self.seen_tool_names.append([t.name for t in tools])
        self._turn += 1

        if self.mode == "readonly":
            if self._turn == 1:
                return ModelResponse(
                    output=[
                        ResponseFunctionToolCall(
                            id="fc_1",
                            call_id="call_1",
                            name="WarehouseService__check_stock",
                            arguments=json.dumps({"sku": "SKU-1"}),
                            type="function_call",
                        )
                    ],
                    usage=Usage(),
                    response_id="resp_1",
                )
            return ModelResponse(
                output=[
                    ResponseOutputMessage(
                        id="msg_1",
                        role="assistant",
                        status="completed",
                        type="message",
                        content=[ResponseOutputText(text="SKU-1 has 40 units in stock.", annotations=[], type="output_text")],
                    )
                ],
                usage=Usage(),
                response_id="resp_2",
            )

        # mode == "reserve_and_complete"
        if self._turn == 1:
            return ModelResponse(
                output=[
                    ResponseFunctionToolCall(
                        id="fc_r1",
                        call_id="call_r1",
                        name="WarehouseService__reserve_stock",
                        arguments=json.dumps({"sku": "SKU-1", "qty": 5}),
                        type="function_call",
                    )
                ],
                usage=Usage(),
                response_id="resp_r1",
            )
        if self._turn == 2:
            raw_text = str(input)
            m = re.search(r"WorkItem\s+([^\s:]+(?::[^\s:]+)*):", raw_text)
            iid = m.group(1) if m else ""
            return ModelResponse(
                output=[
                    ResponseFunctionToolCall(
                        id="fc_r2",
                        call_id="call_r2",
                        name="WorkItem__complete",
                        arguments=json.dumps({"item_id": iid, "resolution": "Reserved 5 units of SKU-1"}),
                        type="function_call",
                    )
                ],
                usage=Usage(),
                response_id="resp_r2",
            )
        return ModelResponse(
            output=[
                ResponseOutputMessage(
                    id="msg_r3",
                    role="assistant",
                    status="completed",
                    type="message",
                    content=[ResponseOutputText(text="Reservation completed.", annotations=[], type="output_text")],
                )
            ],
            usage=Usage(),
            response_id="resp_r3",
        )

    def stream_response(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError


def _build_demo_ontology() -> tuple[Ontology, dict[str, Any]]:
    onto = Ontology("openai_agents_sdk_demo")

    @onto.entity
    class SkuStock(Entity):
        sku: str = field(primary_key=True)
        tenant_id: str = field(rls_tag=True, index=True)
        available: int = 0

        @action(roles=("WarehouseService", "SalesDesk"))
        def deduct(self, *, qty: int) -> None:
            self.available -= qty

    @onto.service
    class WarehouseService(Service, InventoryContract):
        @op(readonly=True)
        def check_stock(self, tx: ReadContext, sku: str) -> StockView:
            s = tx.require(SkuStock, sku)
            return StockView(sku=s.sku, available=s.available)

        @op(roles=("SalesDesk",))
        def reserve_stock(self, tx: TxContext, sku: str, qty: int) -> StockView:
            s = tx.require(SkuStock, sku)
            s.deduct(qty=qty)
            return StockView(sku=s.sku, available=s.available)

    @onto.role
    class SalesDesk(Role, DeskContract):
        allowed_actions = (WarehouseService.reserve_stock, WorkItem.start, WorkItem.complete)

        @sop(implements="consult_stock")
        def answer_stock(self) -> str:
            """Check stock via WarehouseService.check_stock."""

        @sop(implements="reserve_for_buyer")
        def do_reserve(self) -> str:
            """Reserve stock via WarehouseService.reserve_stock and complete WorkItem."""

    @onto.action(roles=("admin",))
    def seed(tx: TxContext) -> None:
        tx.add(SkuStock(sku="SKU-1", tenant_id="T1", available=40))

    return onto, {"SkuStock": SkuStock, "WarehouseService": WarehouseService, "SalesDesk": SalesDesk, "seed": seed}


def test_openai_agents_role_runner_ontology_only_tools_and_gateway_integration() -> None:
    onto, refs = _build_demo_ontology()
    ro_model = _OfflineAgentsModel("readonly")
    wr_model = _OfflineAgentsModel("reserve_and_complete")

    with OntologyRuntime(onto) as rt:
        rt.osdk(Actor(actor_id="a", role="admin")).actions.invoke(refs["seed"])
        ledger_before = len(rt.ledger(limit=100))

        # 1. Readonly consultation behind RuntimeGateway -> ONLY readonly ontology tools exposed, 0 ledger writes
        rt.bind("SalesDesk", OpenAIAgentsRoleRunner(model=ro_model))
        gw = RuntimeGateway(
            rt,
            resolve_actor=lambda ctx: Actor(
                actor_id=str(ctx["client_id"]),
                role="ExternalBuyer",
                rls_tags={"tenant_id": str(ctx["tenant_id"])},
            ),
        )
        ro_res = gw.invoke_agent(
            refs["SalesDesk"],
            "consult_stock",
            request_context={"client_id": "c1", "tenant_id": "T1"},
            sku="SKU-1",
        )
        assert ro_res.status == "OK" and ro_res.http_status == 200
        assert "40 units" in str(ro_res.result)
        assert ro_model.seen_tool_names[0] == ["WarehouseService__check_stock"]
        assert len(rt.ledger(limit=100)) == ledger_before

        # 2. Mutating skill behind RuntimeGateway -> real agents.Runner invokes Service.@op + WorkItem.complete
        rt.bind("SalesDesk", OpenAIAgentsRoleRunner(model=wr_model))
        wr_res = gw.invoke_agent(
            refs["SalesDesk"],
            "reserve_for_buyer",
            request_context={"client_id": "c1", "tenant_id": "T1"},
            sync_timeout_seconds=5.0,
            sku="SKU-1",
            qty=5,
        )
        assert wr_res.status == "OK" and wr_res.http_status == 200
        assert "Reserved 5 units" in str(wr_res.result)
        # Only ontology tools exist on the OpenAI Agent — no shell/file/os tools
        assert set(wr_model.seen_tool_names[0]) == {
            "oo_query_objects",
            "SkuStock__deduct",
            "WarehouseService__check_stock",
            "WarehouseService__reserve_stock",
            "WorkItem__start",
            "WorkItem__release",
            "WorkItem__complete",
            "WorkItem__reject",
            "WorkItem__cancel",
        }
        # Stock updated atomically inside ontology
        admin = rt.osdk(Actor(actor_id="a", role="admin"))
        assert admin.objects(refs["SkuStock"]).get("SKU-1")["available"] == 35


def test_openai_compatible_llm_client_adapter_maps_tool_calls() -> None:
    """Verify OpenAICompatibleLLMClient bridges OpenAI/DeepSeek Chat Completions to RoleRunner."""
    captured: list[dict[str, Any]] = []

    class _FakeCompletions:
        def create(self, **kwargs: Any) -> Any:
            captured.append(kwargs)
            if len(captured) == 1:
                tc = SimpleNamespace(
                    id="tc_1",
                    function=SimpleNamespace(
                        name="WarehouseService__check_stock",
                        arguments=json.dumps({"sku": "SKU-1"}),
                    ),
                )
                msg = SimpleNamespace(content="", tool_calls=[tc])
            else:
                msg = SimpleNamespace(content="Verified 40 units available.", tool_calls=[])
            return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

    fake_openai = SimpleNamespace(chat=SimpleNamespace(completions=_FakeCompletions()))
    client = OpenAICompatibleLLMClient(model="deepseek-chat", client=fake_openai)

    onto, refs = _build_demo_ontology()
    with OntologyRuntime(onto) as rt:
        rt.osdk(Actor(actor_id="a", role="admin")).actions.invoke(refs["seed"])
        runner = RoleRunner(client)
        trace = runner.run_readonly(rt, "SalesDesk", "Check SKU-1", rls_tags={"tenant_id": "T1"})
        assert "40 units" in trace.final_text
        assert len(trace.steps) == 1
        assert trace.steps[0].tool_name == "WarehouseService.check_stock"
        assert trace.steps[0].ok is True
        assert captured[0]["model"] == "deepseek-chat"


def test_bind_role_defaults_to_openai_agents_sdk_with_lazy_model_and_offline_fallback() -> None:
    onto, refs = _build_demo_ontology()
    with OntologyRuntime(onto) as rt:
        # 1. Zero-arg bind_role defaults to official OpenAIAgentsRoleRunner (lazy model resolution — safe offline)
        default_runner = rt.bind_role(refs["SalesDesk"])
        assert isinstance(default_runner, OpenAIAgentsRoleRunner)
        assert default_runner.model is None

        # 2. Explicit model= binds OpenAIAgentsRoleRunner and executes via official agents.Runner
        ro_model = _OfflineAgentsModel("readonly")
        sdk_runner = rt.bind_role(refs["SalesDesk"], model=ro_model)
        assert isinstance(sdk_runner, OpenAIAgentsRoleRunner)

        rt.osdk(Actor(actor_id="a", role="admin")).actions.invoke(refs["seed"])
        trace = sdk_runner.run_readonly(rt, "SalesDesk", "Check SKU-1", rls_tags={"tenant_id": "T1"})
        assert "40 units" in trace.final_text

        # 3. Passing an offline LLMClient with .complete(...) remains backward-compatible with RoleRunner
        class _DummyLLM:
            def complete(self, **kwargs: Any) -> Any:
                return SimpleNamespace(content="ok", tool_calls=())

        mock_runner = rt.bind_role(refs["SalesDesk"], _DummyLLM())
        assert isinstance(mock_runner, RoleRunner)
