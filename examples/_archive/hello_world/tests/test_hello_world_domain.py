"""Deterministic domain tests for the outward-contract-only Hello World pure-PIM ontology.

This revision asserts a deliberately *small* matrix: ONE public Service, ``HelloService``,
which provides the shared ``HelloGatewayService`` contract (OpenAPI 3.1,
``@readonly greet(name: str) -> str``) to external consumers.  The ontology declares NO
Roles and NO SOPs (the former ``HelloOperator`` operator Role has been removed), no internal
entities (only the framework built-in ``WorkItem``), no governed actions beyond the built-in
WorkItem lifecycle, no invariants and no outbound dependency contracts.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[4]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from examples._archive.hello_world.domain import hello_world_domain as domain_module
from examples._archive.hello_world.domain.hello_world_domain import (
    HelloGatewayService,
    HelloService,
    hello_world,
)
from openontology import Role


def test_outward_contract_shape_and_deterministic_mermaid() -> None:
    # CNS Symbolic: no domain Entity besides framework WorkItem, no invariants.
    assert set(hello_world.entities) == {"WorkItem"}
    assert hello_world.invariants == {}

    # CNS Connectionist: the ontology declares NO Roles and NO SOPs at all.
    assert hello_world.roles == {}
    assert hello_world.public_roles == {}

    # Only the built-in WorkItem lifecycle actions exist; the ontology adds none.
    assert set(hello_world.actions) == {
        "WorkItem.start",
        "WorkItem.release",
        "WorkItem.complete",
        "WorkItem.reject",
        "WorkItem.cancel",
    }

    # The provided contract is NOT an outbound dependency: no service_interfaces, no Agents.
    assert hello_world.service_interfaces == {}
    assert hello_world.agent_interfaces == {}

    # The whole domain model is the single public Service implementing the shared contract.
    assert set(hello_world.services) == {"HelloService"}
    svc = hello_world.services["HelloService"]
    assert svc.public is True
    assert svc.implements == ("HelloGatewayService",)
    assert issubclass(HelloService, HelloGatewayService)

    # Gate 6: contract realization is complete and read-only/params aligned.
    contract = HelloGatewayService.compile_spec()
    assert set(contract.operations) == set(svc.operations) == {"greet"}
    c_op = contract.operations["greet"]
    s_op = svc.operations["greet"]
    assert c_op.readonly is True
    assert s_op.readonly is True
    assert set(c_op.input_model.model_fields) == {"name"}
    assert set(s_op.params_model.model_fields) == {"name"}
    assert s_op.return_type is str

    # Deterministic Mermaid: one public Service only; no Role, Entity, Agent or dependency.
    mm = hello_world.to_mermaid()
    assert "flowchart LR" in mm["overview"]
    assert 'subgraph SRVS["业务服务"]' in mm["overview"]
    assert "SV_HelloService[" in mm["overview"] and "HelloService" in mm["overview"] and "公开服务" in mm["overview"]
    assert mm["class_diagram"] == (
        "classDiagram\n"
        "    class HelloService {\n"
        "        <<public Service>>\n"
        "        +greet() [readonly]\n"
        "    }"
    )
    assert mm["state_diagrams"] == {}


def test_no_roles_or_sops_are_declared() -> None:
    # The former HelloOperator Role / perform_greeting SOP is gone from the domain module.
    assert not hasattr(domain_module, "HelloOperator")
    role_subclasses = [
        name
        for name, obj in vars(domain_module).items()
        if isinstance(obj, type) and issubclass(obj, Role) and obj is not Role
    ]
    assert role_subclasses == []
    assert hello_world.roles == {}
    assert hello_world.public_roles == {}
    # No role cards / role SOP surface is produced.
    assert hello_world.export_openapi() == {}


def test_public_greet_returns_greeting_for_name() -> None:
    # The public read-only behaviour is unchanged after removing the operator Role.
    assert HelloService().greet("Ada") == "Hello, Ada!"
    assert HelloService().greet("World") == "Hello, World!"


def test_public_openapi_31_exports_hello_service_readonly_greet() -> None:
    provided = hello_world.export_public_openapi()
    assert set(provided) == {"HelloService"}
    doc = provided["HelloService"]
    assert doc["openapi"] == "3.1.0"
    assert doc["info"]["title"] == "HelloService"
    assert set(doc["paths"]) == {"/HelloService/greet"}

    path = doc["paths"]["/HelloService/greet"]
    assert set(path) == {"get"}  # @readonly ops project to GET, never POST
    op = path["get"]
    assert op["operationId"] == "HelloService.greet"
    assert op["x-readonly"] is True

    # Request: one required string query parameter ``name`` (OpenAPI 3.1 compliant GET; never requestBody).
    assert "requestBody" not in op
    params = op["parameters"]
    assert len(params) == 1
    assert params[0]["name"] == "name"
    assert params[0]["in"] == "query"
    assert params[0]["required"] is True
    assert params[0]["schema"]["type"] == "string"

    # Response: a plain string (Gate 6: no internal Entity/Ref leaks into the public contract).
    response_schema = op["responses"]["200"]["content"]["application/json"]["schema"]
    assert response_schema == {"type": "string"}
    assert "WorkItem" not in json.dumps(doc)


def test_contract_is_provided_not_an_outbound_dependency() -> None:
    # Dependency projection is empty: the ontology provides the contract, it does not require it.
    assert "HelloGatewayService" not in hello_world.service_interfaces
    assert hello_world.export_openapi() == {}
    assert hello_world.public_roles == {}
    # The shared contract is direction-agnostic and still declares the readonly operation.
    contract = HelloGatewayService.compile_spec()
    assert contract.name == "HelloGatewayService"
    assert contract.operations["greet"].readonly is True
