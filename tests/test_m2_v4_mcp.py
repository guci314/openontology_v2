"""RFC-0002 (v4) MCP Triad tests (Builder MCP + FDE MCP + M0 MCP).

Verifies:
1. Builder MCP ``inspect_ontology`` & ``check_pim_gates`` expose clean v4 metadata
   (``services``, ``public_openapi``, ``public_agent_cards``) with zero Port/Query grime.
2. FDE MCP ``verify_wiring`` validates external dependencies + reports ``public_services`` / ``public_roles``.
3. M0 MCP ``get_role_handbook`` exposes ``readonly_internal_services`` & ``readonly_agents``.
4. M0 MCP ``call_readonly_service`` supports BOTH internal ``Service.@op(readonly=True)``
   (zero ledger writes, RLS enforced) AND external readonly ``AgentInterface`` skills.
5. M0 MCP ``invoke_action`` executes mutating ``Service.@op`` with ACID ledger tracking.
"""

from __future__ import annotations

from pathlib import Path

from openontology.mcp import create_builder_mcp_server, create_fde_mcp_server, create_m0_mcp_server


_V4_DOMAIN_SRC = '''from __future__ import annotations
from openontology import (
    AgentInterface, Entity, Ontology, ReadContext, Role, Service, ServiceInterface,
    TxContext, Value, action, field, op, skill, sop,
)

class BalanceView(Value):
    account_id: str
    balance: int

class AccountContract(ServiceInterface):
    @op(readonly=True)
    def get_balance(self, account_id: str) -> BalanceView: ...

    @op
    def credit(self, account_id: str, amount: int) -> BalanceView: ...

class ExternalAdvisor(AgentInterface):
    protocol = "a2a/v1"

    @skill(readonly=True)
    def advise(self) -> str:
        """Pure read-only policy advice."""

onto = Ontology("v4_mcp_bank")

@onto.entity
class Account(Entity):
    account_id: str = field(primary_key=True)
    org: str = field(rls_tag=True, index=True)
    balance: int = 0

    @action(roles=("AccountService", "Teller"))
    def add_funds(self, *, amount: int) -> None:
        self.balance += amount

@onto.service
class AccountService(Service, AccountContract):
    """Public deterministic AccountService implementing AccountContract."""

    @op(readonly=True)
    def get_balance(self, tx: ReadContext, account_id: str) -> BalanceView:
        acc = tx.require(Account, account_id)
        return BalanceView(account_id=acc.account_id, balance=acc.balance)

    @op(roles=("Teller",))
    def credit(self, tx: TxContext, account_id: str, amount: int) -> BalanceView:
        acc = tx.require(Account, account_id)
        acc.add_funds(amount=amount)
        return BalanceView(account_id=acc.account_id, balance=acc.balance)

@onto.role
class Teller(Role):
    public = True
    allowed_actions = (Account.add_funds, AccountService.credit)
    can_delegate_to = ("PolicyAdvisor",)

    @sop(trigger="customer inquiry")
    def assist(self) -> str:
        """Assist customer using AccountService and PolicyAdvisor."""

onto.use(ExternalAdvisor, trust="counterparty", alias="PolicyAdvisor")

@onto.action(roles=("admin",))
def seed_account(tx: TxContext, account_id: str, org: str, balance: int) -> None:
    tx.add(Account(account_id=account_id, org=org, balance=balance))
'''

_V4_RUNTIME_SRC = '''from __future__ import annotations
from pathlib import Path
from openontology import Actor
from openontology.runtime import CounterpartyAdapter, LLMClient, LLMResponse, OntologyRuntime, RoleRunner

import v4_domain as dom

class _NoopLLM(LLMClient):
    def complete(self, *, system_prompt, messages, tools):
        return LLMResponse(text="ok")

def build_runtime(*, db_url: str = "sqlite:///:memory:", adapter_state_dir: str | Path | None = None) -> OntologyRuntime:
    rt = OntologyRuntime(dom.onto, db_url=db_url, auto_dispatch=False)
    rt.bind("Teller", RoleRunner(_NoopLLM()))
    rt.bind(
        "PolicyAdvisor",
        CounterpartyAdapter(
            readonly_handler=lambda skill, **kw: f"Advice for {kw.get('topic', 'general')}: OK"
        ),
    )
    admin = rt.osdk(Actor(actor_id="seed", role="admin"))
    if admin.objects(dom.Account).get("ACC-1") is None:
        admin.actions.invoke(dom.seed_account, account_id="ACC-1", org="HQ", balance=100)
        admin.actions.invoke(dom.seed_account, account_id="ACC-2", org="BRANCH", balance=500)
    return rt
'''


def test_v4_builder_fde_and_m0_mcp_end_to_end(tmp_path: Path) -> None:
    dom_path = tmp_path / "v4_domain.py"
    rt_path = tmp_path / "v4_runtime.py"
    dom_path.write_text(_V4_DOMAIN_SRC, encoding="utf-8")
    rt_path.write_text(_V4_RUNTIME_SRC, encoding="utf-8")

    # 1. Builder MCP
    builder = create_builder_mcp_server()
    insp = builder.call_tool("inspect_ontology", {"module_path": str(dom_path)})
    assert insp["ok"] is True
    data = insp["data"]
    assert "provided_ports" not in data
    assert "required_ports" not in data
    assert "queries" not in data
    assert data["services"]["AccountService"]["public"] is True
    assert data["services"]["AccountService"]["implements"] == ["AccountContract"]
    assert data["roles"]["Teller"]["public"] is True
    assert "AccountService" in data["public_openapi"]
    assert "Teller" in data["public_agent_cards"]

    gates = builder.call_tool("check_pim_gates", {"module_path": str(dom_path)})
    assert gates["ok"] is True
    assert gates["data"]["passed"] is True

    # 2. FDE MCP
    fde = create_fde_mcp_server()
    wiring = fde.call_tool("verify_wiring", {"runtime_module": str(rt_path)})
    assert wiring["ok"] is True
    assert wiring["data"]["ok"] is True
    assert wiring["data"]["public_services"] == ["AccountService"]
    assert wiring["data"]["public_roles"] == ["Teller"]

    # 3. M0 MCP
    m0 = create_m0_mcp_server()
    try:
        sess = m0.call_tool(
            "open_session",
            {
                "runtime_module": str(rt_path),
                "role": "Teller",
                "rls_tags": {"org": "HQ"},
                "mode": "sandbox",
            },
        )
        assert sess["ok"] is True
        sid = sess["data"]["session_id"]

        handbook = m0.call_tool("get_role_handbook", {"session_id": sid})
        assert handbook["ok"] is True
        ro_internal = handbook["data"]["readonly_internal_services"]
        assert any(t["name"] == "AccountService.get_balance" for t in ro_internal)
        ro_agents = handbook["data"]["readonly_agents"]
        assert any(a["agent"] == "PolicyAdvisor" and a["skill"] == "advise" for a in ro_agents)

        ledger_before = m0.call_tool("world_ops", {"session_id": sid, "op": "ledger"})
        n_before = len(ledger_before["data"]["entries"])

        # Call internal readonly Service.@op via call_readonly_service -> ZERO ledger write + RLS enforced
        bal = m0.call_tool(
            "call_readonly_service",
            {
                "session_id": sid,
                "service": "AccountService",
                "operation": "get_balance",
                "params": {"account_id": "ACC-1"},
            },
        )
        assert bal["ok"] is True
        assert bal["data"]["result"] == {"account_id": "ACC-1", "balance": 100}

        # RLS blocks cross-org ACC-2
        bal_other = m0.call_tool(
            "call_readonly_service",
            {
                "session_id": sid,
                "service": "AccountService",
                "operation": "get_balance",
                "params": {"account_id": "ACC-2"},
            },
        )
        assert bal_other["ok"] is False

        # Call external readonly AgentInterface skill via call_readonly_service
        adv = m0.call_tool(
            "call_readonly_service",
            {
                "session_id": sid,
                "service": "PolicyAdvisor",
                "operation": "advise",
                "params": {"topic": "wire"},
            },
        )
        assert adv["ok"] is True
        assert "wire" in str(adv["data"]["result"])

        ledger_mid = m0.call_tool("world_ops", {"session_id": sid, "op": "ledger"})
        assert len(ledger_mid["data"]["entries"]) == n_before

        # Invoke mutating Service.@op via invoke_action -> commits + appends ledger
        cr = m0.call_tool(
            "invoke_action",
            {
                "session_id": sid,
                "action": "AccountService.credit",
                "params": {"account_id": "ACC-1", "amount": 25},
            },
        )
        assert cr["ok"] is True
        assert cr["data"]["result"]["status"] == "COMMITTED"
        assert cr["data"]["result"]["return_value"] == {"account_id": "ACC-1", "balance": 125}

        ledger_after = m0.call_tool("world_ops", {"session_id": sid, "op": "ledger"})
        assert len(ledger_after["data"]["entries"]) == n_before + 1
    finally:
        m0.session_manager.close_all()
