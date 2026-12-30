"""Deterministic Layer 1 MCP tests for Builder MCP (5 tools) & AI-FDE MCP (5 tools)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from openontology.mcp import create_builder_mcp_server, create_fde_mcp_server

ROOT = Path(__file__).resolve().parent.parent


def _rpc_call(server, tool_name: str, arguments: dict) -> dict:
    resp = server.handle_rpc(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments},
        }
    )
    assert resp is not None
    assert "result" in resp
    return resp["result"]["structuredContent"]


def test_mcp_jsonrpc_protocol_and_tool_listing() -> None:
    builder = create_builder_mcp_server()
    fde = create_fde_mcp_server()

    init_resp = builder.handle_rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init_resp["result"]["serverInfo"]["name"] == "openontology-builder-mcp"

    b_tools = builder.handle_rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
    assert {t["name"] for t in b_tools} == {
        "list_ontologies",
        "list_stdlib_packs",
        "inspect_ontology",
        "check_pim_gates",
        "simulate_scenario",
        "run_brain_simulation",
        "run_domain_tests",
    }

    stdlib_res = _rpc_call(builder, "list_stdlib_packs", {"layer": "L1"})
    assert stdlib_res["ok"] is True
    stdlib_data = stdlib_res["data"]
    assert stdlib_data["available"] is True
    assert stdlib_data["count"] >= 11
    assert "compose_ontology" in stdlib_data["usage_snippet"]

    f_tools = fde.handle_rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})["result"]["tools"]
    assert {t["name"] for t in f_tools} == {
        "list_unbound_targets",
        "verify_wiring",
        "verify_sync_adapter",
        "verify_push_flow",
        "inspect_ledger",
        "inspect_sync_links",
        "verify_differential_falsification",
    }

    err_resp = builder.handle_rpc({"jsonrpc": "2.0", "id": 4, "method": "unknown/method"})
    assert err_resp["error"]["code"] == -32601


def test_builder_mcp_happy_path_and_gate_falsification(tmp_path: Path) -> None:
    srv = create_builder_mcp_server()

    # 1. inspect_ontology on pure PIM O2C domain (including deterministic Mermaid projections)
    insp = _rpc_call(srv, "inspect_ontology", {"module_path": "examples._archive.o2c.domain.o2c_domain"})
    assert insp["ok"] is True
    assert "SalesOrder" in insp["data"]["entities"]
    assert "SalesManager" in insp["data"]["roles"]
    assert "LegacyCrmService" in insp["data"]["service_interfaces"]
    assert "FinanceHuman" in insp["data"]["agent_interfaces"]
    mermaid = insp["data"]["mermaid"]
    assert "flowchart LR" in mermaid["overview"]
    assert "E_SalesOrder" in mermaid["overview"] and "R_SalesManager" in mermaid["overview"]
    assert "S_LegacyCrmService" in mermaid["overview"] and "A_FinanceHuman" in mermaid["overview"]
    assert "SalesOrder <|-- ExportOrder" in mermaid["class_diagram"]
    assert "stateDiagram-v2" in mermaid["state_diagrams"]["SalesOrder"]
    assert "[*] --> draft" in mermaid["state_diagrams"]["SalesOrder"]
    assert "delivered --> [*]" in mermaid["state_diagrams"]["SalesOrder"]

    # 2. check_pim_gates passes cleanly on examples._archive.o2c.domain.o2c_domain (including clean subprocess check)
    gate_ok = _rpc_call(srv, "check_pim_gates", {"module_path": "examples._archive.o2c.domain.o2c_domain"})
    assert gate_ok["ok"] is True
    assert gate_ok["data"]["passed"] is True
    assert gate_ok["data"]["violations"] == []

    # 3. Falsification: dirty PIM file importing sqlalchemy is caught immediately!
    dirty_pim = tmp_path / "dirty_domain.py"
    dirty_pim.write_text(
        "import sqlalchemy\nfrom openontology import Ontology\nonto = Ontology('dirty')\n",
        encoding="utf-8",
    )
    gate_bad_imp = _rpc_call(srv, "check_pim_gates", {"module_path": str(dirty_pim)})
    assert gate_bad_imp["ok"] is True
    assert gate_bad_imp["data"]["passed"] is False
    assert any(v["gate"] == "Gate1_PIM_Purity" for v in gate_bad_imp["data"]["violations"])

    # 4. Falsification: dead-end FSM trap state is caught immediately!
    trap_pim = tmp_path / "trap_fsm.py"
    trap_pim.write_text(
        """
from openontology import Ontology, Entity, field
onto = Ontology("trap")
@onto.entity
class StuckDoc(Entity):
    doc_id: str = field(primary_key=True)
    status: str = "draft"
    __transitions__ = {
        "draft": ("done", "limbo"),
        "limbo": ("limbo",),
        "done": (),
    }
""",
        encoding="utf-8",
    )
    gate_trap = _rpc_call(
        srv,
        "check_pim_gates",
        {"module_path": str(trap_pim), "check_subprocess_isolation": False},
    )
    assert gate_trap["data"]["passed"] is False
    assert any(v["gate"] == "FSM_Liveness" and "limbo" in v["detail"] for v in gate_trap["data"]["violations"])

    # 5. simulate_scenario with dry_run_last=True
    sim = _rpc_call(
        srv,
        "simulate_scenario",
        {
            "module_path": "examples._archive.o2c.domain.o2c_domain",
            "dry_run_last": True,
            "steps": [
                {
                    "role": "admin",
                    "action": "sync_customer_from_crm",
                    "params": {"customer_id": "C1", "name": "Acme", "org": "HQ", "credit_limit": 5000.0},
                },
                {
                    "role": "SalesRep",
                    "rls_tags": {"org": "HQ"},
                    "action": "create_order",
                    "params": {"order_id": "SO-1", "customer_id": "C1", "amount_total": 1200.0},
                },
                {
                    "role": "SalesRep",
                    "rls_tags": {"org": "HQ"},
                    "action": "SalesOrder.confirm",
                    "params": {"order_id": "SO-1"},
                },
            ],
        },
    )
    assert sim["ok"] is True
    assert sim["data"]["all_passed"] is True
    assert sim["data"]["steps"][-1]["result"]["status"] == "DRY_RUN"
    assert sim["data"]["steps"][-1]["result"]["diff"][0]["after"]["status"] == "confirmed"

    # 6. run_domain_tests executes real pytest deterministically
    test_res = _rpc_call(
        srv,
        "run_domain_tests",
        {"test_path": str(ROOT / "tests" / "test_osdk_object_set_query.py")},
    )
    assert test_res["ok"] is True
    assert test_res["data"]["passed"] is True


def test_fde_mcp_full_verification_and_missing_binding_detection(tmp_path: Path) -> None:
    srv = create_fde_mcp_server()

    # 1. list_unbound_targets & verify_wiring pass on complete examples._archive.o2c.runtime.acme_runtime
    unbound = _rpc_call(srv, "list_unbound_targets", {"runtime_module": "examples._archive.o2c.runtime.acme_runtime"})
    assert unbound["ok"] is True
    assert unbound["data"]["ready"] is True
    assert unbound["data"]["unbound_count"] == 0

    wiring = _rpc_call(srv, "verify_wiring", {"runtime_module": "examples._archive.o2c.runtime.acme_runtime"})
    assert wiring["ok"] is True
    assert wiring["data"]["ok"] is True

    # 2. Falsification: half-wired runtime module is caught by FDE MCP!
    half_rt = tmp_path / "half_runtime.py"
    half_rt.write_text(
        """
from examples._archive.o2c.domain.o2c_domain import o2c
from openontology.runtime import OntologyRuntime
def build_runtime():
    return OntologyRuntime(o2c)
""",
        encoding="utf-8",
    )
    half_unbound = _rpc_call(srv, "list_unbound_targets", {"runtime_module": str(half_rt)})
    assert half_unbound["data"]["ready"] is False
    assert "LegacyCrmService" in half_unbound["data"]["unbound"]["service_interfaces"]

    half_verify = _rpc_call(srv, "verify_wiring", {"runtime_module": str(half_rt)})
    assert half_verify["ok"] is False
    assert half_verify["error"] == "WIRING_VERIFICATION_FAILED"

    # 3. verify_sync_adapter proves heterogeneous field mapping + echo suppression idempotence
    sync_check = _rpc_call(
        srv,
        "verify_sync_adapter",
        {
            "runtime_module": "examples._archive.o2c.runtime.acme_runtime",
            "service_name": "LegacyCrmService",
            "external_id_field": "acct_id",
            "sample_rows": [
                {"acct_id": 101, "company_name": "Acme A", "phone_num": "138-1111-2222", "tier_code": 1},
                {"acct_id": 102, "company_name": "Acme B", "phone_num": "139-3333-4444", "tier_code": 2},
            ],
        },
    )
    assert sync_check["ok"] is True
    assert sync_check["data"]["passed"] is True
    assert sync_check["data"]["idempotent_echo_suppression_ok"] is True
    assert sync_check["data"]["deltas"]["CUST-101"]["level"] == "GOLD"

    # 4. verify_push_flow proves Post-Commit auto-push (zero polling!) for both Role and Counterparty
    push_check = _rpc_call(
        srv,
        "verify_push_flow",
        {
            "runtime_module": "examples._archive.o2c.runtime.acme_runtime",
            "steps": [
                {
                    "role": "admin",
                    "action": "sync_customer_from_crm",
                    "params": {"customer_id": "C1", "name": "Acme", "org": "HQ", "credit_limit": 10000.0},
                },
                {
                    "role": "SalesRep",
                    "rls_tags": {"org": "HQ"},
                    "action": "create_order",
                    "params": {"order_id": "SO-1", "customer_id": "C1", "amount_total": 1000.0},
                },
                {
                    "role": "SalesRep",
                    "rls_tags": {"org": "HQ"},
                    "action": "send_work_item",
                    "params": {
                        "item_id": "WI-AUTO-1",
                        "to_target": "SalesManager",
                        "summary": "Review SO-1",
                        "payload": {"order_id": "SO-1"},
                    },
                },
                {
                    "role": "SalesManager",
                    "rls_tags": {"org": "HQ"},
                    "action": "send_work_item",
                    "params": {
                        "item_id": "WI-SUP-1",
                        "to_target": "SupplierCorp",
                        "operation": "negotiate_supply",
                        "summary": "Order parts",
                        "payload": {"qty": 10},
                    },
                },
            ],
        },
    )
    assert push_check["ok"] is True
    assert push_check["data"]["all_steps_ok"] is True
    dispatched_targets = [d["to_target"] for d in push_check["data"]["dispatch_log"]]
    assert dispatched_targets == ["SalesManager", "SupplierCorp"]

    # 5. inspect_ledger reads append-only ledger cleanly
    led = _rpc_call(
        srv,
        "inspect_ledger",
        {
            "runtime_module": "examples._archive.o2c.runtime.acme_runtime",
            "steps": [
                {
                    "role": "admin",
                    "action": "sync_customer_from_crm",
                    "params": {"customer_id": "C9", "name": "N", "org": "HQ"},
                }
            ],
        },
    )
    assert led["ok"] is True
    assert led["data"]["count"] >= 1


def test_mcp_stdio_transport_subprocess() -> None:
    """Verify real stdio JSON-RPC 2.0 transport via ``python3 -m openontology.mcp builder``."""
    req_lines = (
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        + "\n"
        + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        + "\n"
    )
    proc = subprocess.run(
        [sys.executable, "-m", "openontology.mcp", "builder"],
        cwd=str(ROOT),
        input=req_lines,
        capture_output=True,
        text=True,
        check=True,
    )
    responses = [json.loads(line) for line in proc.stdout.strip().splitlines()]
    assert len(responses) == 2
    assert responses[0]["result"]["serverInfo"]["name"] == "openontology-builder-mcp"
    assert len(responses[1]["result"]["tools"]) == 7


def test_regression_bug1_repeated_simulate_no_duplicate_index_in_both_modes(tmp_path: Path) -> None:
    """Regression for Bug #1: repeated simulate_scenario calls on a reloaded .py file
    must NEVER fail with 'sqlite3.OperationalError: index ... already exists'."""
    dom = tmp_path / "reloadable_store.py"
    dom.write_text(
        """
from openontology import Ontology, Entity, TxContext, field

onto = Ontology("reloadable")

@onto.entity
class HotStore(Entity):
    store_id: str = field(primary_key=True)
    code: str = field(default="", index=True)

@onto.action(roles=("admin",))
def open_store(tx: TxContext, store_id: str, code: str) -> str:
    tx.add(HotStore(store_id=store_id, code=code))
    return store_id
""",
        encoding="utf-8",
    )
    steps = [{"role": "admin", "action": "open_store", "params": {"store_id": "S1", "code": "A1"}}]

    # Verify BOTH in-process (orm_compiler fix) AND isolated subprocess mode across 3 reloads
    for isolated in (False, True):
        srv = create_builder_mcp_server(isolated=isolated)
        for i in range(3):
            res = _rpc_call(srv, "simulate_scenario", {"module_path": str(dom), "steps": steps})
            assert res["ok"] is True, f"isolated={isolated} iter={i} failed: {res}"
            assert res["data"]["all_passed"] is True


def test_regression_bug2_long_lived_fde_mcp_sees_new_pim_exports_without_stale_cache(tmp_path: Path) -> None:
    """Regression for Bug #2: editing a PIM module to add a new ServiceInterface must be
    immediately visible to an already-running long-lived FDE MCP server (zero ImportError)."""
    dom = tmp_path / "evolving_dom.py"
    rt = tmp_path / "evolving_rt.py"

    # Version 1: only ServiceA exists
    dom.write_text(
        """
from openontology import Ontology, ServiceInterface

onto = Ontology("evolving")

@onto.service_interface
class ServiceA(ServiceInterface):
    def ping(self) -> dict: ...
""",
        encoding="utf-8",
    )
    rt.write_text(
        """
from evolving_dom import onto, ServiceA
from openontology.runtime import OntologyRuntime, ServiceAdapter

def build_runtime():
    r = OntologyRuntime(onto)
    r.bind(ServiceA, ServiceAdapter({"ping": lambda: {"ok": True}}))
    return r
""",
        encoding="utf-8",
    )

    fde = create_fde_mcp_server(isolated=True)
    r1 = _rpc_call(fde, "verify_wiring", {"runtime_module": str(rt)})
    assert r1["ok"] is True
    assert r1["data"]["bound_services"] == ["ServiceA"]

    # Version 2: Builder adds ServiceB to evolving_dom.py, AI-FDE wires it in evolving_rt.py
    dom.write_text(
        """
from openontology import Ontology, ServiceInterface

onto = Ontology("evolving")

@onto.service_interface
class ServiceA(ServiceInterface):
    def ping(self) -> dict: ...

@onto.service_interface
class ServiceB(ServiceInterface):
    def push_invoice(self, invoice_id: str) -> dict: ...
""",
        encoding="utf-8",
    )
    rt.write_text(
        """
from evolving_dom import onto, ServiceA, ServiceB
from openontology.runtime import OntologyRuntime, ServiceAdapter

def build_runtime():
    r = OntologyRuntime(onto)
    r.bind(ServiceA, ServiceAdapter({"ping": lambda: {"ok": True}}))
    r.bind(ServiceB, ServiceAdapter({"push_invoice": lambda invoice_id: {"id": invoice_id}}))
    return r
""",
        encoding="utf-8",
    )

    # Same long-lived FDE MCP instance immediately picks up ServiceB with zero stale cache ImportError!
    r2 = _rpc_call(fde, "verify_wiring", {"runtime_module": str(rt)})
    assert r2["ok"] is True, f"Stale cache failure: {r2}"
    assert r2["data"]["bound_services"] == ["ServiceA", "ServiceB"]


def test_external_independent_workspace_domain_runtime_tests_via_isolated_mcp(tmp_path: Path) -> None:
    """Plan A: an independent business workspace outside openontology_v2 with standard
    domain/ + runtime/ + tests/ layout works cleanly through isolated Builder & FDE MCP servers."""
    project = tmp_path / "acme_independent_biz"
    (project / "domain").mkdir(parents=True)
    (project / "runtime").mkdir(parents=True)
    (project / "tests").mkdir(parents=True)
    (project / "domain" / "__init__.py").write_text("", encoding="utf-8")
    (project / "runtime" / "__init__.py").write_text("", encoding="utf-8")

    dom_file = project / "domain" / "quote_domain.py"
    dom_file.write_text(
        """
from openontology import AgentInterface, Entity, Ontology, TxContext, WorkItem, action, field, skill

onto = Ontology("acme_quote")

@onto.entity
class Quote(Entity):
    quote_id: str = field(primary_key=True)
    amount: float = 0.0
    status: str = "draft"
    __transitions__ = {
        "draft": ("sent",),
        "sent": ("accepted",),
        "accepted": (),
    }

    @action(roles=("Sales", "admin"))
    def send(self, tx: TxContext) -> None:
        self.status = "sent"
        tx.add(
            WorkItem(
                item_id=f"WI-{self.quote_id}",
                from_role=tx.actor.role,
                to_target="ApproverOrgan",
                operation="approve_quote",
                summary=f"Approve quote {self.quote_id}",
                payload={"quote_id": self.quote_id, "amount": self.amount},
            )
        )

@onto.action(roles=("Sales", "admin"))
def create_quote(tx: TxContext, quote_id: str, amount: float) -> str:
    tx.add(Quote(quote_id=quote_id, amount=amount))
    return quote_id

@onto.agent_interface
class ApproverOrgan(AgentInterface):
    trust = "organ"
    protocol = "a2a/internal"

    @skill
    def approve_quote(self, quote_id: str, amount: float) -> dict: ...
""",
        encoding="utf-8",
    )

    rt_file = project / "runtime" / "acme_runtime.py"
    rt_file.write_text(
        """
from domain.quote_domain import ApproverOrgan, onto
from openontology.runtime import OntologyRuntime, OrganAdapter, OrganArtifact

def build_runtime() -> OntologyRuntime:
    rt = OntologyRuntime(onto)
    rt.bind(ApproverOrgan, OrganAdapter(executor=lambda cmd: OrganArtifact(True, "approved", {"ok": True})))
    return rt
""",
        encoding="utf-8",
    )

    test_file = project / "tests" / "test_quote.py"
    test_file.write_text(
        """
from domain.quote_domain import Quote
from runtime.acme_runtime import build_runtime
from openontology import Actor

def test_quote_flow():
    rt = build_runtime()
    sdk = rt.osdk(Actor(actor_id="s1", role="Sales"))
    sdk.actions.invoke("create_quote", quote_id="Q-1", amount=1200.0)
    sdk.actions.invoke("Quote.send", quote_id="Q-1")
    assert sdk.objects(Quote).get("Q-1").status == "sent"
""",
        encoding="utf-8",
    )

    builder = create_builder_mcp_server(isolated=True)
    gates = _rpc_call(builder, "check_pim_gates", {"module_path": str(dom_file)})
    assert gates["ok"] is True and gates["data"]["passed"] is True, gates

    insp = _rpc_call(builder, "inspect_ontology", {"module_path": str(dom_file)})
    assert insp["ok"] is True and insp["data"]["name"] == "acme_quote"

    sim = _rpc_call(
        builder,
        "simulate_scenario",
        {
            "module_path": str(dom_file),
            "steps": [
                {"role": "Sales", "action": "create_quote", "params": {"quote_id": "Q-1", "amount": 500.0}},
                {"role": "Sales", "action": "Quote.send", "params": {"quote_id": "Q-1"}},
            ],
        },
    )
    assert sim["ok"] is True and sim["data"]["all_passed"] is True, sim

    tests_res = _rpc_call(builder, "run_domain_tests", {"test_path": str(test_file)})
    assert tests_res["ok"] is True and tests_res["data"]["passed"] is True, tests_res

    fde = create_fde_mcp_server(isolated=True)
    unb = _rpc_call(fde, "list_unbound_targets", {"runtime_module": str(rt_file)})
    assert unb["ok"] is True and unb["data"]["ready"] is True, unb

    wir = _rpc_call(fde, "verify_wiring", {"runtime_module": str(rt_file)})
    assert wir["ok"] is True and wir["data"]["bound_agents"] == ["ApproverOrgan"], wir

    push = _rpc_call(
        fde,
        "verify_push_flow",
        {
            "runtime_module": str(rt_file),
            "steps": [
                {"role": "Sales", "action": "create_quote", "params": {"quote_id": "Q-2", "amount": 800.0}},
                {"role": "Sales", "action": "Quote.send", "params": {"quote_id": "Q-2"}},
            ],
        },
    )
    assert push["ok"] is True and push["data"]["all_steps_ok"] is True, push
    assert [d["to_target"] for d in push["data"]["dispatch_log"]] == ["ApproverOrgan"]


def test_parent_directory_multi_ontology_discovery_and_sibling_isolation(tmp_path: Path) -> None:
    """When <cwd> is a parent directory containing multiple sibling ontology folders (even with
    a .git folder at the parent level!), list_ontologies discovers all of them without colliding
    on sibling `domain` packages, and Builder/FDE MCP resolve each child ontology cleanly."""
    parent = tmp_path / "company_ontologies"
    parent.mkdir()
    (parent / ".git").mkdir()  # Parent-level .git MUST NOT break child domain/ imports!

    # Child 1: alpha_crm (with domain/common.py, domain/crm.py, runtime/alpha_runtime.py, tests/)
    alpha = parent / "alpha_crm"
    for sub in ("domain", "runtime", "tests"):
        (alpha / sub).mkdir(parents=True)
    (alpha / "domain" / "__init__.py").write_text("", encoding="utf-8")
    (alpha / "runtime" / "__init__.py").write_text("", encoding="utf-8")
    (alpha / "domain" / "common.py").write_text("PREFIX = 'CRM'\n", encoding="utf-8")
    (alpha / "domain" / "crm_domain.py").write_text(
        """
from domain.common import PREFIX
from openontology import Entity, Ontology, ServiceInterface, field

onto = Ontology("alpha_crm")

@onto.entity
class Lead(Entity):
    lead_id: str = field(primary_key=True)
    tag: str = PREFIX

@onto.service_interface
class CrmApi(ServiceInterface):
    def sync(self, lead_id: str) -> dict: ...
""",
        encoding="utf-8",
    )
    (alpha / "runtime" / "alpha_runtime.py").write_text(
        """
from domain.crm_domain import CrmApi, onto
from openontology.runtime import OntologyRuntime, ServiceAdapter

def build_runtime() -> OntologyRuntime:
    rt = OntologyRuntime(onto)
    rt.bind(CrmApi, ServiceAdapter({"sync": lambda lead_id: {"synced": lead_id}}))
    return rt
""",
        encoding="utf-8",
    )
    (alpha / "tests" / "test_alpha.py").write_text(
        """
from runtime.alpha_runtime import build_runtime

def test_alpha_wired():
    assert build_runtime().verify_wiring()["ok"] is True
""",
        encoding="utf-8",
    )

    # Child 2: beta_hr (with its OWN conflicting domain/common.py and NO runtime yet)
    beta = parent / "beta_hr"
    (beta / "domain").mkdir(parents=True)
    (beta / "domain" / "__init__.py").write_text("", encoding="utf-8")
    (beta / "domain" / "common.py").write_text("HR_LEVEL = 'L5'\n", encoding="utf-8")
    (beta / "domain" / "hr_domain.py").write_text(
        """
from domain.common import HR_LEVEL
from openontology import Entity, Ontology, field

onto = Ontology("beta_hr")

@onto.entity
class Candidate(Entity):
    candidate_id: str = field(primary_key=True)
    level: str = HR_LEVEL
""",
        encoding="utf-8",
    )

    builder = create_builder_mcp_server(isolated=True)
    listed = _rpc_call(builder, "list_ontologies", {"root_dir": str(parent)})
    assert listed["ok"] is True, listed
    data = listed["data"]
    assert data["count"] == 2
    by_slug = {o["slug"]: o for o in data["ontologies"]}
    assert set(by_slug.keys()) == {"alpha_crm", "beta_hr"}

    assert by_slug["alpha_crm"]["name"] == "alpha_crm"
    assert by_slug["alpha_crm"]["status"] == "ok"
    assert by_slug["alpha_crm"]["has_runtime"] is True
    assert "Lead" in by_slug["alpha_crm"]["entities"]
    assert by_slug["alpha_crm"]["service_interfaces"] == ["CrmApi"]

    assert by_slug["beta_hr"]["name"] == "beta_hr"
    assert by_slug["beta_hr"]["status"] == "ok"
    assert by_slug["beta_hr"]["has_runtime"] is False
    assert "Candidate" in by_slug["beta_hr"]["entities"]

    # Verify FDE MCP & Builder test runner resolve child ontology root despite parent/.git
    fde = create_fde_mcp_server(isolated=True)
    wir = _rpc_call(fde, "verify_wiring", {"runtime_module": str(alpha / "runtime" / "alpha_runtime.py")})
    assert wir["ok"] is True and wir["data"]["bound_services"] == ["CrmApi"], wir

    t_res = _rpc_call(builder, "run_domain_tests", {"test_path": str(alpha / "tests" / "test_alpha.py")})
    assert t_res["ok"] is True and t_res["data"]["passed"] is True, t_res
