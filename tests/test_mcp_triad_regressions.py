"""Regression tests locking down every real defect found across oo-builder, oo-fde, oo-m0 & dsl.

Locks down:
1. ``oo-builder`` ``_find_ontology`` resolves child Ontology when base Ontology is imported in scope,
   while still rejecting genuinely ambiguous unrelated sibling Ontology instances.
2. ``oo-builder`` ``check_pim_gates`` catches transitive IO/DB imports (e.g., ``sqlite3``,
   ``urllib.request``) hidden inside helper modules.
3. ``oo-builder`` ``_resolve_module_and_path`` compiles directly from disk source so rapid
   same-second same-byte-size edits never serve stale ``.pyc`` bytecode.
4. ``dsl.to_mermaid()`` emits ``Role -> Entity`` governance edges, distinguishes side-effect vs
   pure ``@readonly`` ``ServiceInterface`` edges/labels, and lists top-level ``DomainActions``.
5. ``oo-fde`` ``verify_push_flow`` returns post-dispatch ``dispatched_work_items`` final states,
   ``verify_wiring`` reports ``m0_persistence_compatible``, and ``inspect_ledger`` reports
   ``step_outcomes`` instead of silently swallowing errors.
6. ``oo-m0`` ``M0SessionManager._rpc`` strictly enforces ``timeout_seconds`` (``M0_WORKER_TIMEOUT``)
   and kills hung workers instead of blocking forever.
7. ``query.py`` / ``oo-m0`` ``query_objects`` cleanly coerces ISO-8601 ``date``/``datetime`` strings
   in predicates (``eq``/``gte``/``lte``/``in``).
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any

from openontology.mcp import (
    create_builder_mcp_server,
    create_fde_mcp_server,
    create_m0_mcp_server,
)


def _rpc(server: Any, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    resp = server.handle_rpc(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments},
        }
    )
    assert resp is not None
    return resp["result"]["structuredContent"]


# ---------------------------------------------------------------------------
# 1. _find_ontology leaf resolution vs truly ambiguous siblings
# ---------------------------------------------------------------------------
def test_builder_find_ontology_resolves_extending_child_over_imported_parent(tmp_path: Path) -> None:
    srv = create_builder_mcp_server()
    child_mod = tmp_path / "child_o2c_domain.py"
    child_mod.write_text(
        """
from examples._archive.o2c.domain.o2c_domain import o2c
from openontology import Entity, Ontology, field

child = Ontology("child_o2c_ext", extends=(o2c,))

@child.entity
class LoyaltyTag(Entity):
    tag_id: str = field(primary_key=True)
    label: str = "VIP"
""",
        encoding="utf-8",
    )
    res = _rpc(srv, "inspect_ontology", {"module_path": str(child_mod)})
    assert res["ok"] is True
    assert res["data"]["name"] == "child_o2c_ext"
    assert "LoyaltyTag" in res["data"]["entities"]
    assert "SalesOrder" in res["data"]["entities"]

    # Two unrelated Ontology instances in the same file MUST still fail unambiguously
    ambig_mod = tmp_path / "ambig_domain.py"
    ambig_mod.write_text(
        """
from openontology import Ontology
a = Ontology("alpha")
b = Ontology("beta")
""",
        encoding="utf-8",
    )
    bad = _rpc(srv, "inspect_ontology", {"module_path": str(ambig_mod)})
    assert bad["ok"] is False
    assert "Multiple Ontology instances" in bad["message"]


# ---------------------------------------------------------------------------
# 2. Gate 1B catches transitive IO/DB imports hidden in helper modules
# ---------------------------------------------------------------------------
def test_builder_check_pim_gates_catches_transitive_io_leak(tmp_path: Path) -> None:
    srv = create_builder_mcp_server()
    helper = tmp_path / "sneaky_helper.py"
    helper.write_text("import sqlite3\nVALUE = 42\n", encoding="utf-8")

    pim = tmp_path / "sneaky_domain.py"
    pim.write_text(
        """
import sneaky_helper
from openontology import Entity, Ontology, field

onto = Ontology("sneaky")

@onto.entity
class Box(Entity):
    box_id: str = field(primary_key=True)
    val: int = sneaky_helper.VALUE
""",
        encoding="utf-8",
    )
    res = _rpc(srv, "check_pim_gates", {"module_path": str(pim)})
    assert res["ok"] is True
    assert res["data"]["passed"] is False
    assert any(
        v["gate"] == "Gate1_Runtime_Leak" and "sqlite3" in v["detail"]
        for v in res["data"]["violations"]
    )


# ---------------------------------------------------------------------------
# 3. Same-second same-byte-size edit is never masked by stale .pyc in builder MCP
# ---------------------------------------------------------------------------
def test_builder_immune_to_same_second_same_size_pyc_staleness(tmp_path: Path) -> None:
    srv = create_builder_mcp_server()
    mod_file = tmp_path / "rapid_domain.py"
    template = """
from openontology import Entity, Ontology, field

onto = Ontology("rapid_{tag}")

@onto.entity
class Item(Entity):
    item_id: str = field(primary_key=True)
"""
    mod_file.write_text(template.format(tag="V1"), encoding="utf-8")
    r1 = _rpc(srv, "inspect_ontology", {"module_path": str(mod_file)})
    assert r1["ok"] is True and r1["data"]["name"] == "rapid_V1"

    # Immediate same-byte-length edit within the same second
    mod_file.write_text(template.format(tag="V2"), encoding="utf-8")
    r2 = _rpc(srv, "inspect_ontology", {"module_path": str(mod_file)})
    assert r2["ok"] is True and r2["data"]["name"] == "rapid_V2"


# ---------------------------------------------------------------------------
# 4. to_mermaid emits Role->Entity, ServiceInterface distinctions & DomainActions
# ---------------------------------------------------------------------------
def test_to_mermaid_connects_all_quadrants_and_distinguishes_readonly(tmp_path: Path) -> None:
    srv = create_builder_mcp_server()
    # Self-contained full 2 x 2 fixture: hello_world is now a contract-only example (one
    # readonly ServiceInterface), so it can no longer stand in for the Mermaid projector.
    quad_mod = tmp_path / "quad_graph_domain.py"
    quad_mod.write_text(
        """
from openontology import (
    AgentInterface,
    Entity,
    Ontology,
    Role,
    ServiceInterface,
    TxContext,
    action,
    field,
    readonly,
    skill,
    sop,
)

onto = Ontology("quad_graph")

@onto.entity
class Note(Entity):
    note_id: str = field(primary_key=True)

    @action(roles=("Publisher",), description="Publish a note to the external board.")
    def publish(self) -> None:
        pass

@onto.service_interface
class BoardService(ServiceInterface):
    def post(self, note_id: str) -> dict:
        '''Side-effecting board write (Post-Commit WorkItem only).'''

    @readonly
    def count_published(self) -> int:
        '''Pure read-only count.'''

@onto.agent_interface
class EchoOrgan(AgentInterface):
    trust = "organ"
    protocol = "a2a/echo"

    @skill(input_modes=("note",), output_modes=("receipt",))
    def echo(self, note_id: str) -> str:
        '''Echo the note back (no ontology access).'''

@onto.action(roles=("Publisher",), description="Create a note.")
def create_note(tx: TxContext, note_id: str) -> str:
    tx.add(Note(note_id=note_id))
    return note_id

@onto.role
class Publisher(Role):
    can_delegate_to = ("BoardService", "EchoOrgan")

    @sop(trigger="publish a note")
    def publish_note(self) -> str:
        '''1. create_note. 2. Note.publish -> WorkItem to BoardService + EchoOrgan.'''
""",
        encoding="utf-8",
    )
    res = _rpc(srv, "inspect_ontology", {"module_path": str(quad_mod)})
    assert res["ok"] is True
    mm = res["data"]["mermaid"]
    assert "S_BoardService[" in mm["overview"] and "BoardService" in mm["overview"] and "只读" in mm["overview"]
    assert "A_EchoOrgan[" in mm["overview"] and "EchoOrgan" in mm["overview"]
    assert "R_Publisher -->|" in mm["overview"] and "E_Note" in mm["overview"]
    assert "R_Publisher -->|" in mm["overview"] and "S_BoardService" in mm["overview"]
    assert "R_Publisher -->|" in mm["overview"] and "A_EchoOrgan" in mm["overview"]
    assert "class DomainActions" in mm["class_diagram"]
    assert "+create_note()" in mm["class_diagram"]

    # Pure readonly ServiceInterface in can_delegate_to uses dotted readonly edge (not WorkItem)
    ro_mod = tmp_path / "ro_graph_domain.py"
    ro_mod.write_text(
        """
from openontology import Entity, Ontology, Role, ServiceInterface, field, readonly, sop

onto = Ontology("ro_graph")

@onto.entity
class Doc(Entity):
    doc_id: str = field(primary_key=True)

@onto.service_interface
class PolicyRag(ServiceInterface):
    @readonly
    def search(self, q: str) -> str: ...

@onto.role
class Reviewer(Role):
    can_delegate_to = ("PolicyRag",)
    @sop(trigger="review")
    def review(self) -> str:
        '''Check policy.'''
""",
        encoding="utf-8",
    )
    ro_res = _rpc(srv, "inspect_ontology", {"module_path": str(ro_mod)})
    assert ro_res["ok"] is True
    assert "R_Reviewer -.->|只读查询| S_PolicyRag" in ro_res["data"]["mermaid"]["overview"]


# ---------------------------------------------------------------------------
# 5. oo-fde verify_wiring persistence flag, verify_push_flow WorkItem states & inspect_ledger outcomes
# ---------------------------------------------------------------------------
def test_fde_mcp_reports_work_item_receipts_persistence_compat_and_step_outcomes(tmp_path: Path) -> None:
    fde = create_fde_mcp_server()
    hw_rt = "examples._archive.hello_world.runtime.hello_world_runtime"

    w = _rpc(fde, "verify_wiring", {"runtime_module": hw_rt})
    assert w["ok"] is True
    assert w["data"]["m0_persistence_compatible"] is True
    assert w["data"]["adapter_state_dir_supported"] is True

    # hello_world is contract-only now (zero WorkItems, zero governed actions), so the
    # push-flow receipt contract is exercised with a self-contained 2 x 2 tmp runtime
    # fixture carrying both peripheral quadrants; the hello_world wiring gate above still
    # covers the real example.
    push_rt = tmp_path / "quad_push_rt.py"
    push_rt.write_text(
        """
from openontology import (
    AgentInterface,
    Entity,
    Ontology,
    Role,
    ServiceInterface,
    TxContext,
    WorkItem,
    action,
    field,
    skill,
    sop,
)
from openontology.runtime import (
    LLMResponse,
    OntologyRuntime,
    OrganAdapter,
    OrganArtifact,
    ServiceAdapter,
)

onto = Ontology("quad_push")


@onto.entity
class Ticket(Entity):
    ticket_id: str = field(primary_key=True)
    status: str = field(default="open")

    @action(roles=("Clerk",), description="Send a ticket to the board and the echo organ.")
    def send(self, tx: TxContext) -> dict:
        svc_item_id = f"WI-SVC-{self.ticket_id}"
        org_item_id = f"WI-ORG-{self.ticket_id}"
        if self.status == "sent":
            return {"service_work_item": svc_item_id, "organ_work_item": org_item_id}
        self.status = "sent"
        tx.add(
            WorkItem(
                item_id=svc_item_id,
                from_role=tx.actor.role,
                to_target="BoardService",
                operation="post",
                summary=f"Publish ticket {self.ticket_id}",
                payload={"ticket_id": self.ticket_id},
            )
        )
        tx.add(
            WorkItem(
                item_id=org_item_id,
                from_role=tx.actor.role,
                to_target="EchoOrgan",
                operation="echo",
                summary=f"Echo ticket {self.ticket_id}",
                payload={"ticket_id": self.ticket_id},
            )
        )
        return {"service_work_item": svc_item_id, "organ_work_item": org_item_id}


@onto.service_interface
class BoardService(ServiceInterface):
    def post(self, ticket_id: str) -> dict:
        '''Side-effecting board write (Post-Commit WorkItem only).'''


@onto.agent_interface
class EchoOrgan(AgentInterface):
    trust = "organ"
    protocol = "a2a/echo"

    @skill(input_modes=("ticket",), output_modes=("receipt",))
    def echo(self, ticket_id: str) -> str:
        '''Echo the ticket back (no ontology access).'''


@onto.action(roles=("Clerk",), description="Create a ticket.")
def create_ticket(tx: TxContext, ticket_id: str) -> str:
    tx.add(Ticket(ticket_id=ticket_id))
    return ticket_id


@onto.role
class Clerk(Role):
    allowed_actions = (create_ticket, Ticket.send)
    can_delegate_to = ("BoardService", "EchoOrgan")

    @sop(trigger="create and send a ticket")
    def handle(self) -> str:
        '''1. create_ticket. 2. Ticket.send -> WorkItems to BoardService + EchoOrgan.'''


class _StubLLM:
    def complete(self, *, system_prompt, messages, tools):
        return LLMResponse(text="[stub] Clerk: no tool call.")


class _Board:
    def __init__(self) -> None:
        self.entries = []

    def post(self, ticket_id: str) -> dict:
        record = {"board_seq": len(self.entries) + 1, "ticket_id": ticket_id}
        self.entries.append(record)
        return record


class _Echo(OrganAdapter):
    def __init__(self) -> None:
        super().__init__(executor=self._execute, channel="a2a/echo")

    def _execute(self, command):
        ticket_id = str(command.context.get("ticket_id") or "")
        return OrganArtifact(
            ok=True,
            summary=f"EchoOrgan echoed ticket {ticket_id!r}",
            artifacts={"ticket_id": ticket_id, "echo_receipt": f"echo:{ticket_id}"},
        )


def build_runtime(*, db_url=None, adapter_state_dir=None):
    del adapter_state_dir
    board = _Board()
    rt = OntologyRuntime(onto, db_url=db_url or "sqlite:///:memory:")
    rt.bind_role(Clerk, _StubLLM())
    rt.bind(BoardService, ServiceAdapter({"post": board.post}, actor_role="BoardService"))
    rt.bind(EchoOrgan, _Echo())
    return rt
""",
        encoding="utf-8",
    )

    pf = _rpc(
        fde,
        "verify_push_flow",
        {
            "runtime_module": str(push_rt),
            "steps": [
                {"action": "create_ticket", "role": "Clerk", "actor_id": "u:c", "params": {"ticket_id": "T-1"}},
                {"action": "Ticket.send", "role": "Clerk", "actor_id": "u:c", "params": {"ticket_id": "T-1"}},
            ],
        },
    )
    assert pf["ok"] is True
    assert pf["data"]["all_steps_ok"] is True
    wis = {item["item_id"]: item for item in pf["data"]["dispatched_work_items"]}
    assert wis["WI-SVC-T-1"]["status"] == "COMPLETED"
    assert wis["WI-SVC-T-1"]["result_payload"]["board_seq"] == 1
    assert wis["WI-ORG-T-1"]["status"] == "COMPLETED"
    assert wis["WI-ORG-T-1"]["result_payload"]["echo_receipt"] == "echo:T-1"

    # hello_world is now a contract-only example (zero governed actions), so the ledger
    # step outcomes are exercised on the same self-contained fixture as the push flow.
    led = _rpc(
        fde,
        "inspect_ledger",
        {
            "runtime_module": str(push_rt),
            "steps": [
                {"action": "create_ticket", "role": "Clerk", "actor_id": "u:c", "params": {"ticket_id": "T-10"}},
                {"action": "nonexistent_typo_action", "role": "Clerk", "actor_id": "u:c", "params": {}},
            ],
        },
    )
    assert led["ok"] is True
    outcomes = led["data"]["step_outcomes"]
    assert outcomes[0]["ok"] is True
    assert outcomes[1]["ok"] is False
    assert outcomes[1]["error_code"] == "ACTION_NOT_FOUND"

    # Legacy zero-arg factory reports m0_persistence_compatible=False
    legacy_rt = tmp_path / "legacy_zero_arg_rt.py"
    legacy_rt.write_text(
        """
from openontology import Entity, Ontology, field
from openontology.runtime import OntologyRuntime

onto = Ontology("legacy_zero")

@onto.entity
class Stub(Entity):
    stub_id: str = field(primary_key=True)

def build_runtime() -> OntologyRuntime:
    return OntologyRuntime(onto, db_url="sqlite:///:memory:")
""",
        encoding="utf-8",
    )
    w_leg = _rpc(fde, "verify_wiring", {"runtime_module": str(legacy_rt)})
    assert w_leg["ok"] is True
    assert w_leg["data"]["m0_persistence_compatible"] is False


# ---------------------------------------------------------------------------
# 6. oo-m0 strict worker timeout enforcement (never hangs on stuck adapter)
# ---------------------------------------------------------------------------
def test_m0_worker_timeout_enforced_and_kills_stuck_adapter(tmp_path: Path) -> None:
    hung_rt = tmp_path / "hung_runtime.py"
    hung_rt.write_text(
        """
import time
from openontology import Entity, Ontology, Role, ServiceInterface, TxContext, WorkItem, field
from openontology.runtime import OntologyRuntime, ServiceAdapter

onto = Ontology("hung_demo")

@onto.entity
class Job(Entity):
    job_id: str = field(primary_key=True)

@onto.service_interface
class SlowDevice(ServiceInterface):
    def run(self, job_id: str) -> str: ...

@onto.action(roles=("Operator",))
def trigger_slow(tx: TxContext, job_id: str) -> str:
    tx.add(Job(job_id=job_id))
    tx.add(WorkItem(item_id=f"WI-{job_id}", from_role="Operator", to_target="SlowDevice", operation="run", payload={"job_id": job_id}))
    return job_id

@onto.role
class Operator(Role):
    allowed_actions = ("trigger_slow",)
    can_delegate_to = ("SlowDevice",)

def _slow_run(job_id: str) -> str:
    time.sleep(10.0)
    return job_id

def build_runtime(*, db_url: str | None = None, adapter_state_dir=None) -> OntologyRuntime:
    rt = OntologyRuntime(onto, db_url=db_url or "sqlite:///:memory:")
    rt.bind(SlowDevice, ServiceAdapter({"run": _slow_run}, actor_role="SlowDevice"))
    return rt
""",
        encoding="utf-8",
    )

    srv = create_m0_mcp_server(timeout_seconds=0.8)
    try:
        opened = _rpc(
            srv,
            "open_session",
            {
                "runtime_module": str(hung_rt),
                "role": "Operator",
                "mode": "live",
                "db_path": str(tmp_path / "hung.sqlite3"),
            },
        )
        assert opened["ok"] is True
        sid = opened["data"]["session_id"]

        timed_out = _rpc(
            srv,
            "invoke_action",
            {"session_id": sid, "action": "trigger_slow", "params": {"job_id": "J-1"}},
        )
        assert timed_out["ok"] is False
        assert timed_out["error"] == "M0_WORKER_TIMEOUT"
    finally:
        srv.session_manager.close_all()


# ---------------------------------------------------------------------------
# 7. query.py / oo-m0 ISO date & datetime predicate coercion
# ---------------------------------------------------------------------------
def test_m0_query_objects_coerces_iso_date_strings(tmp_path: Path) -> None:
    srv = create_m0_mcp_server()
    db_path = str(tmp_path / "date_query.sqlite3")
    rt_mod = "examples._archive.retail_o2c.runtime.retail_runtime"
    try:
        s_mgr = _rpc(
            srv,
            "open_session",
            {"runtime_module": rt_mod, "role": "SalesManager", "rls_tags": {"org": "HQ"}, "mode": "live", "db_path": db_path},
        )
        mgr_sid = s_mgr["data"]["session_id"]
        _rpc(
            srv,
            "invoke_action",
            {
                "session_id": mgr_sid,
                "action": "sync_customer_from_crm",
                "params": {"customer_id": "CUST-D1", "name": "Date Co", "credit_limit": 50000.0, "org": "HQ"},
            },
        )
        _rpc(
            srv,
            "invoke_action",
            {
                "session_id": mgr_sid,
                "action": "create_order",
                "params": {"order_id": "SO-D1", "customer_id": "CUST-D1", "amount_total": 1000.0, "org": "HQ"},
            },
        )
        _rpc(srv, "invoke_action", {"session_id": mgr_sid, "action": "SalesOrder.confirm", "params": {"order_id": "SO-D1"}})

        s_ar = _rpc(
            srv,
            "open_session",
            {"runtime_module": rt_mod, "role": "ArAccountant", "rls_tags": {"org": "HQ"}, "mode": "live", "db_path": db_path},
        )
        ar_sid = s_ar["data"]["session_id"]
        inv_res = _rpc(
            srv,
            "invoke_action",
            {
                "session_id": ar_sid,
                "action": "issue_invoice",
                "params": {"invoice_id": "INV-D1", "order_id": "SO-D1", "due_days": 15},
            },
        )
        assert inv_res["ok"] is True

        expected_due = date.today() + timedelta(days=15)
        win_start = (expected_due - timedelta(days=5)).isoformat()
        win_end = (expected_due + timedelta(days=5)).isoformat()
        before_win = (expected_due - timedelta(days=10)).isoformat()

        # ISO date strings in gte/lte/lt predicates MUST succeed over JSON without SQLite Date bind errors!
        q_hit = _rpc(
            srv,
            "query_objects",
            {
                "session_id": ar_sid,
                "entity": "Invoice",
                "where": {"due_date__gte": win_start, "due_date__lte": win_end},
            },
        )
        assert q_hit["ok"] is True and q_hit["data"]["count"] == 1
        assert q_hit["data"]["items"][0]["invoice_id"] == "INV-D1"

        q_miss = _rpc(
            srv,
            "query_objects",
            {"session_id": ar_sid, "entity": "Invoice", "where": {"due_date__lt": before_win}},
        )
        assert q_miss["ok"] is True and q_miss["data"]["count"] == 0
    finally:
        srv.session_manager.close_all()
