"""Wiring & falsification tests for the outward-contract Hello World Runtime body layer.

The PIM provides the single public ``HelloService`` (OpenAPI 3.1, ``@readonly greet(name)
-> str``) implementing the shared ``HelloGatewayService`` contract.  It declares NO internal
Roles and NO SOPs (the former ``HelloOperator`` operator Role has been removed).  External
consumers (people/systems outside the ontology) call the public service inbound through
``RuntimeGateway``; the M0 console uses the gateway-backed ``surface="public"`` guest
session.  The runtime binds no Roles and no peripheral adapters, keeps the read-only call
free of ledger writes and enqueues/dispatches zero ``WorkItems``.
"""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[4]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest

from examples._archive.hello_world.domain.hello_world_domain import (
    HelloGatewayService,
    HelloService,
)
from examples._archive.hello_world.runtime.hello_world_runtime import (
    EXTERNAL_CONSUMER_ROLE,
    build_gateway,
    build_runtime,
    build_sandbox_runtime,
)
from openontology import Actor, GovernanceViolationError, InvariantError, NotFoundError, WorkItem
from openontology.runtime import OntologyRuntime, RuntimeGateway


class _NoopLLM:
    """Falsification stub: must never be used, because no Role may be bound any more."""

    def complete(self, *, system_prompt, messages, tools):  # pragma: no cover - must not run
        raise AssertionError("no LLM call is expected: hello_world declares no internal Role")


def _work_item_count(runtime: OntologyRuntime) -> int:
    sdk = runtime.osdk(Actor(actor_id="audit:admin", role="admin"))
    return len(sdk.objects(WorkItem).all())


def test_zero_arg_runtime_is_in_memory_and_exposes_public_service() -> None:
    runtime = build_runtime()
    try:
        assert runtime.db_url == "sqlite:///:memory:"
        assert runtime.unbound_targets() == {
            "roles": [],
            "service_interfaces": [],
            "agent_interfaces": [],
        }
        wired = runtime.verify_wiring()
        assert wired["ok"] is True
        # The ontology declares no internal Roles (HelloOperator removed), so nothing is
        # bound as a role; no peripheral adapters to bind; only the public Service is exposed.
        assert wired["bound_roles"] == []
        assert wired["bound_services"] == []
        assert wired["bound_agents"] == []
        assert wired["public_services"] == ["HelloService"]
        assert wired["public_roles"] == []
        assert runtime.ontology.roles == {}
        assert runtime.ontology.public_roles == {}
        assert runtime.get_binding(HelloService) is None
        assert runtime.get_binding(HelloGatewayService) is None
        assert runtime.dispatch_log == []
    finally:
        runtime.close()


def test_removed_operator_role_is_no_longer_bindable() -> None:
    runtime = build_runtime()
    try:
        # The former internal operator Role is gone: binding it must fail closed with an
        # unknown target, and no role binding exists for any name.
        with pytest.raises(NotFoundError) as exc:
            runtime.bind_role("HelloOperator", _NoopLLM())
        assert exc.value.code == "UNKNOWN_BIND_TARGET"
        assert runtime.unbound_targets()["roles"] == []
        assert runtime.verify_wiring()["bound_roles"] == []
        assert runtime.dispatch_log == []
    finally:
        runtime.close()


def test_external_consumer_calls_public_greet_through_gateway_with_zero_ledger() -> None:
    runtime = build_runtime()
    try:
        gw = build_gateway(runtime)

        res = gw.invoke_service(
            HelloService,
            "greet",
            request_context={"client_id": "partner:alice"},
            name="World",
        )
        assert res.status == "OK"
        assert res.http_status == 200
        assert res.target == "HelloService"
        assert res.operation == "greet"
        assert res.result == "Hello, World!"

        # String target works too; a missing client_id falls back to an anonymous external actor.
        assert gw.invoke_service("HelloService", "greet", request_context={}, name="Ada").result == "Hello, Ada!"
        assert gw.invoke_service(HelloService, "greet", name="NoCtx").result == "Hello, NoCtx!"

        # Pure readonly inbound query: zero ledger writes, zero WorkItems, zero dispatch.
        assert runtime.ledger(limit=30) == []
        assert _work_item_count(runtime) == 0
        assert runtime.dispatch_log == []
    finally:
        runtime.close()


def test_gateway_maps_external_callers_to_a_safe_non_admin_actor() -> None:
    runtime = build_runtime()
    try:
        assert EXTERNAL_CONSUMER_ROLE == "ExternalConsumer"
        # The provided gateway is safe: an external caller cannot become admin/unmasked.
        gw = build_gateway(runtime)
        assert gw.invoke_service(
            HelloService, "greet", request_context={"client_id": "partner:bob"}, name="Bob"
        ).result == "Hello, Bob!"

        # Falsification: an admin or unmasked inbound actor is rejected by the Gateway itself.
        unsafe_admin = RuntimeGateway(
            runtime,
            resolve_actor=lambda ctx: Actor(actor_id="root", role="admin"),
        )
        with pytest.raises(GovernanceViolationError) as admin_exc:
            unsafe_admin.invoke_service(HelloService, "greet", name="World")
        assert admin_exc.value.code == "GATEWAY_UNSAFE_ACTOR"

        unsafe_unmasked = RuntimeGateway(
            runtime,
            resolve_actor=lambda ctx: Actor(
                actor_id="u:unmasked", role=EXTERNAL_CONSUMER_ROLE, unmasked=True
            ),
        )
        with pytest.raises(GovernanceViolationError) as unmasked_exc:
            unsafe_unmasked.invoke_service(HelloService, "greet", name="World")
        assert unmasked_exc.value.code == "GATEWAY_UNSAFE_ACTOR"

        assert runtime.ledger(limit=30) == []
        assert _work_item_count(runtime) == 0
    finally:
        runtime.close()


def test_contract_is_provided_not_an_outbound_dependency_at_runtime() -> None:
    runtime = build_runtime()
    try:
        # The old outbound-dependency call path does not exist for a provided contract.
        internal = runtime.osdk(Actor(actor_id="u:internal", role="admin"))
        with pytest.raises(NotFoundError) as exc:
            internal.call_readonly_service(HelloGatewayService, "greet", name="World")
        assert exc.value.code == "UNKNOWN_SERVICE"
        assert runtime.get_binding(HelloGatewayService) is None
    finally:
        runtime.close()


def test_gateway_rejects_unknown_targets_and_invalid_input() -> None:
    runtime = build_runtime()
    try:
        gw = build_gateway(runtime)
        ctx = {"client_id": "partner:carol"}

        with pytest.raises(NotFoundError) as svc_exc:
            gw.invoke_service("MissingService", "greet", request_context=ctx)
        assert svc_exc.value.code == "UNKNOWN_SERVICE"

        with pytest.raises(NotFoundError) as op_exc:
            gw.invoke_service(HelloService, "missing", request_context=ctx)
        assert op_exc.value.code == "UNKNOWN_OPERATION"

        # Compiled public input schema requires a string ``name``.
        with pytest.raises(InvariantError) as missing_exc:
            gw.invoke_service(HelloService, "greet", request_context=ctx)
        assert missing_exc.value.code == "INVALID_PARAMS"
        with pytest.raises(InvariantError) as type_exc:
            gw.invoke_service(HelloService, "greet", request_context=ctx, name=123)
        assert type_exc.value.code == "INVALID_PARAMS"

        assert runtime.ledger(limit=30) == []
        assert _work_item_count(runtime) == 0
    finally:
        runtime.close()


def test_persistent_build_runtime_accepts_db_url_and_adapter_state_dir(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    db_url = f"sqlite:///{data_dir / 'brain.sqlite3'}"

    runtime = build_runtime(db_url=db_url, adapter_state_dir=data_dir)
    try:
        assert runtime.verify_wiring()["ok"] is True
        assert build_gateway(runtime).invoke_service(
            HelloService, "greet", request_context={"client_id": "partner:persisted"}, name="Persisted"
        ).result == "Hello, Persisted!"
    finally:
        runtime.close()

    assert (data_dir / "brain.sqlite3").exists()
    # Contract-only: no bidirectional sync state store is ever created.
    assert not (data_dir / "adapters.sqlite3").exists()

    reopened = build_runtime(db_url=db_url, adapter_state_dir=data_dir)
    try:
        assert reopened.verify_wiring()["ok"] is True
        assert build_gateway(reopened).invoke_service(
            HelloService, "greet", request_context={"client_id": "partner:persisted"}, name="Reopened"
        ).result == "Hello, Reopened!"
        assert reopened.ledger(limit=30) == []
        assert reopened.dispatch_log == []
    finally:
        reopened.close()


def test_build_sandbox_runtime_alias_is_offline_and_wired() -> None:
    runtime = build_sandbox_runtime()
    try:
        assert runtime.verify_wiring()["ok"] is True
        assert build_gateway(runtime).invoke_service(
            HelloService, "greet", request_context={"client_id": "partner:sandbox"}, name="Sandbox"
        ).result == "Hello, Sandbox!"
        assert runtime.ledger(limit=30) == []
        assert runtime.dispatch_log == []
    finally:
        runtime.close()
