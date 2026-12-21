"""Minimal "Hello World" ontology — pure PIM, outward-provided contract example.

ZERO SQLAlchemy / DB driver / HTTP / filesystem IO imports.
ZERO overlay / Automation concepts.

The ontology exposes ONE public deterministic capability to external consumers.
It declares NO Roles and NO SOPs:

Matrix layout (outward-provided contract)
-----------------------------------------
* Peripheral Symbolic — shared contract: ``HelloGatewayService(ServiceInterface)``
    OpenAPI 3.1 contract with a single pure ``@readonly`` operation
    ``greet(name: str) -> str``.  The contract class is direction-agnostic and is
    NOT registered as an outbound dependency (no ``onto.use`` / no
    ``@service_interface``): it is provided by the ontology, not required from it.
* CNS Symbolic — ``Service``: ``HelloService(Service, HelloGatewayService)``
    ``public = True`` by implementing the contract; projects to
    ``export_public_openapi()`` and is callable by external consumers through
    ``RuntimeGateway.invoke_service`` (see ``runtime/hello_world_runtime.py``).
* CNS Connectionist — ``Role``: none.
    The former internal M0 operator Role (``HelloOperator``) and its
    ``@sop perform_greeting`` have been removed.  Public-surface callers invoke
    ``HelloService.greet`` directly (``oo-m0`` supports ``surface="public"``);
    no Role is needed for an outward-provided, read-only capability.
* CNS Symbolic — ``Entity``: none (only the framework built-in ``WorkItem``).
* Peripheral Connectionist — ``AgentInterface``: none.

External people call the public ``HelloService`` through ``RuntimeGateway`` / the
HTTP thin wrapper in ``runtime/hello_world_http.py``.  There are no Roles, no
SOPs, no governed actions and no invariants.
"""

from __future__ import annotations

from openontology import Ontology, Service, ServiceInterface, readonly

hello_world = Ontology("hello_world")


# =====================================================================
# Shared weak-coupling contract (direction-agnostic; OpenAPI 3.1)
# =====================================================================
class HelloGatewayService(ServiceInterface):
    """Deterministic greeting-gateway contract (read-only)."""

    @readonly
    def greet(self, name: str) -> str:
        """Return a greeting for ``name``; pure read-only query with no side effects."""
        ...


# =====================================================================
# Public Service implementing the contract -> provided to external consumers
# =====================================================================
@hello_world.service
class HelloService(Service, HelloGatewayService):
    """Public symbolic service that provides the ``HelloGatewayService`` contract."""

    @readonly
    def greet(self, name: str) -> str:
        """Return a greeting for ``name``; pure read-only query with no side effects."""
        return f"Hello, {name}!"
