"""Hello World Runtime package (PSM body layer).

Exposes the AI-FDE factories used by ``oo-fde`` / ``oo-m0`` MCP tooling and by
``hello_world/tests/test_hello_world_runtime.py``.  This ontology is an
outward-contract example: the single public ``HelloService`` is implemented in
the PIM and consumed by external people through ``RuntimeGateway`` (built by
``build_gateway``); no peripheral adapter needs to be bound.  The ontology
declares no internal Roles (the former ``HelloOperator`` operator Role was
removed), so ``oo-m0`` reaches the public surface with ``surface="public"``
(guest actor role ``__public__``) and calls ``HelloService.greet`` via
``call_readonly_service`` (a ``service`` card).

For a real network entry point, ``hello_world_http`` wraps the same gateway in a
minimal stdlib HTTP server (AI-FDE transport layer, not part of the PIM):

    PYTHONPATH=. python -m examples._archive.hello_world.runtime.hello_world_http --port 8080
    curl 'http://127.0.0.1:8080/HelloService/greet?name=World'
"""

from .hello_world_runtime import (
    EXTERNAL_CONSUMER_ROLE,
    assemble_runtime,
    build_gateway,
    build_runtime,
    build_sandbox_runtime,
)

__all__ = [
    "EXTERNAL_CONSUMER_ROLE",
    "assemble_runtime",
    "build_gateway",
    "build_runtime",
    "build_sandbox_runtime",
]
