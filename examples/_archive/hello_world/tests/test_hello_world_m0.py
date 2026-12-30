"""M0 console tests for hello_world: the ontology has no internal Roles any more, so the
public surface is opened through ``oo-m0`` in ``surface="public"`` guest mode and calls
``HelloService.greet``, receiving a deterministic ``service`` card.  Opening a session as
a named internal Role (including the removed ``HelloOperator``) must be rejected.

Runs the real Layer 1 ``oo-m0`` server in ``sandbox`` mode (isolated temp snapshot) so the
live ``data/`` directory is never touched.
"""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[4]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest

from examples._archive.hello_world.runtime.hello_world_runtime import EXTERNAL_CONSUMER_ROLE
from openontology.mcp import create_m0_mcp_server
from openontology.mcp.cards import CardEnvelope

_RUNTIME = _ROOT / "examples" / "_archive" / "hello_world" / "runtime" / "hello_world_runtime.py"


def test_m0_public_surface_gets_service_card_for_hello_service_greet() -> None:
    m0 = create_m0_mcp_server()
    opened = m0.call_tool(
        "open_session",
        {
            "runtime_module": str(_RUNTIME),
            "surface": "public",
            "actor_id": "ext:alice",
            "mode": "sandbox",
            "emit_cards": True,
        },
    )
    assert opened["ok"] is True, opened
    session_id = opened["data"]["session_id"]
    try:
        # 1. Public guest session: role __public__ (never admin, never unmasked, zero SOPs).
        assert opened["data"]["surface"] == "public"
        assert opened["data"]["actor"]["role"] == "__public__"
        assert opened["data"]["actor"]["role"] != EXTERNAL_CONSUMER_ROLE
        assert opened["data"]["actor"]["unmasked"] is False
        assert opened["data"]["role_summary"]["sop_names"] == []
        assert opened["data"]["role_summary"]["public_services"] == ["HelloService"]
        assert opened["data"]["role_summary"]["public_roles"] == []

        # 2. Public service-desk card lists HelloService.greet as the only readonly op and
        # exposes zero internal entities / zero internal SOPs.
        role_card = CardEnvelope.model_validate(opened["data"]["card"])
        assert role_card.card_type == "role"
        assert role_card.ontology == "hello_world"
        assert role_card.mode == "sandbox"
        assert role_card.actor.role == "__public__"
        assert role_card.payload["role"]["name"] == "公开服务台"
        assert role_card.payload["role"]["sops"] == []
        assert role_card.payload["role"]["can_delegate_to"] == []
        assert role_card.payload["shortcuts"]["entities"] == []
        assert [
            (op["service"], op["operation"], op["kind"])
            for op in role_card.payload["shortcuts"]["readonly_ops"]
        ] == [("HelloService", "greet", "public_service")]

        # 3. Public-surface handbook exposes the readonly public service.
        handbook = m0.call_tool("get_role_handbook", {"session_id": session_id})
        assert handbook["ok"] is True, handbook
        assert handbook["data"]["surface"] == "public"
        assert handbook["data"]["role"]["name"] == "__public__"
        assert handbook["data"]["role"]["sops"] == []
        assert [
            (tool["service"], tool["operation"], tool["kind"])
            for tool in handbook["data"]["readonly_internal_services"]
        ] == [("HelloService", "greet", "public_service")]

        # 4. call_readonly_service -> deterministic service card (phase='readonly_result').
        called = m0.call_tool(
            "call_readonly_service",
            {
                "session_id": session_id,
                "service": "HelloService",
                "operation": "greet",
                "params": {"name": "World"},
            },
        )
        assert called["ok"] is True, called
        assert called["data"]["result"] == "Hello, World!"
        service_card = CardEnvelope.model_validate(called["data"]["card"])
        assert service_card.card_type == "service"
        assert service_card.ontology == "hello_world"
        assert service_card.mode == "sandbox"
        assert service_card.actor.role == "__public__"
        assert service_card.title == "只读查询 · HelloService.greet"
        assert service_card.payload["phase"] == "readonly_result"
        assert service_card.payload["target"] == {
            "name": "HelloService.greet",
            "kind": "service_op",
            "readonly": True,
            "description": "Return a greeting for ``name``; pure read-only query with no side effects.",
        }
        assert service_card.payload["params"] == {"name": "World"}
        assert service_card.payload["return_value"] == "Hello, World!"
        assert service_card.payload["diffs"] == []

        # 5. Public surface cannot query internal audit ledger via world_ops (zero-trust surface isolation).
        ledger = m0.call_tool("world_ops", {"session_id": session_id, "op": "ledger"})
        assert ledger["ok"] is False and ledger["error"] == "PERMISSION_DENIED", ledger
    finally:
        closed = m0.call_tool("world_ops", {"session_id": session_id, "op": "close"})
        assert closed["ok"] is True, closed


@pytest.mark.parametrize("named_role", ["HelloOperator", "Greeter"])
def test_m0_rejects_named_internal_role_sessions(named_role: str) -> None:
    # The domain declares no Roles at all; named-role sessions must fail closed.
    m0 = create_m0_mcp_server()
    opened = m0.call_tool(
        "open_session",
        {
            "runtime_module": str(_RUNTIME),
            "role": named_role,
            "mode": "sandbox",
            "emit_cards": False,
        },
    )
    assert opened["ok"] is False
    assert opened["error"] == "UNKNOWN_ROLE"
