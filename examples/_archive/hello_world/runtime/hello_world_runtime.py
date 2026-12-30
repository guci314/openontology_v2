"""Hello World Runtime assembly (PSM body for the pure-PIM outward-contract ``hello_world`` brain).

Brain (read-only, never touched here):
``examples/_archive/hello_world/domain/hello_world_domain.py`` — declares the shared
``HelloGatewayService`` contract and the public ``HelloService(Service,
HelloGatewayService)`` that implements it.  The ontology declares NO internal
Roles and NO SOPs (the former ``HelloOperator`` operator Role and its
``@sop perform_greeting`` have been removed): an outward-provided, read-only
capability needs no internal Role.  External consumers (people/systems outside
the ontology) call the public service inbound through
``RuntimeGateway.invoke_service``; the M0 console opens a ``surface="public"``
guest session (role ``__public__``) and calls the same read-only op through
``call_readonly_service`` (a ``service`` card with ``phase="readonly_result"``).

Wired 2 x 2 matrix:

* CNS Symbolic        ``HelloService`` -> public Service executed by
  ``OntologyRuntime``; the ``@readonly`` op runs on ``ReadContext`` and writes
  zero ledger entries (no adapter binding is needed).
* CNS Connectionist   none — the ontology declares no internal Role, so nothing
  is bound to a ``RoleRunner`` and no operator LLM stub exists.
* Peripheral Symbolic ``HelloGatewayService`` -> shared contract *provided* by
  ``HelloService`` and exported via ``export_public_openapi()``; it is NOT an
  outbound dependency, so nothing is bound in the runtime.
* Peripheral Connectionist -> none (no AgentInterface).

``build_gateway(runtime)`` is the inbound entry for external people: it maps the
request context (``client_id``) to a non-admin, unmasked external Actor
(``ExternalConsumer``) and never lets an inbound caller pick an internal Role.
Nothing here performs network IO or touches the Clock.  ``build_runtime()`` /
``build_sandbox_runtime()`` keep the standard AI-FDE signatures (``db_url`` /
``adapter_state_dir``); ``adapter_state_dir`` is accepted for compatibility but
unused (no bidirectional sync adapter exists in this ontology, so no adapter
state store is ever created).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from examples._archive.hello_world.domain.hello_world_domain import hello_world
from openontology import Actor
from openontology.runtime import OntologyRuntime, RuntimeGateway

#: Role tag carried by inbound external consumers (never ``admin``, never unmasked).
EXTERNAL_CONSUMER_ROLE = "ExternalConsumer"


# ---------------------------------------------------------------------------
# Inbound entry: external people/systems -> RuntimeGateway (public Service only)
# ---------------------------------------------------------------------------
def build_gateway(runtime: OntologyRuntime) -> RuntimeGateway:
    """Build the inbound gateway that exposes only the public ``HelloService``."""

    def _resolve_actor(request_context: Mapping[str, Any] | None) -> Actor:
        ctx = dict(request_context or {})
        client_id = str(ctx.get("client_id") or "").strip() or "external:anonymous"
        return Actor(actor_id=client_id, role=EXTERNAL_CONSUMER_ROLE)

    return RuntimeGateway(runtime, resolve_actor=_resolve_actor)


# ---------------------------------------------------------------------------
# Runtime assembly (outward contract only; the ontology declares no Roles)
# ---------------------------------------------------------------------------
def assemble_runtime(
    *,
    db_url: str | None = None,
    adapter_state_dir: str | Path | None = None,
) -> OntologyRuntime:
    """Assemble the brain; no Role is declared and no adapter needs to be bound."""
    del adapter_state_dir  # no BidirectionalSyncAdapter / Crosswalk state to persist
    return OntologyRuntime(hello_world, db_url=db_url or "sqlite:///:memory:")


def build_runtime(
    *,
    db_url: str | None = None,
    adapter_state_dir: str | Path | None = None,
) -> OntologyRuntime:
    """Zero-arg AI-FDE factory supporting optional persistent ``db_url`` for ``oo-m0``."""
    return assemble_runtime(db_url=db_url, adapter_state_dir=adapter_state_dir)


def build_sandbox_runtime(
    *,
    db_url: str | None = None,
    adapter_state_dir: str | Path | None = None,
) -> OntologyRuntime:
    """MCP sandbox-entry alias (``oo-m0`` prefers this name in ``mode="sandbox"``)."""
    return assemble_runtime(db_url=db_url, adapter_state_dir=adapter_state_dir)


__all__ = [
    "EXTERNAL_CONSUMER_ROLE",
    "assemble_runtime",
    "build_gateway",
    "build_runtime",
    "build_sandbox_runtime",
]
