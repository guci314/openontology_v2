"""Facility repair Runtime assembly (PSM body for the pure-PIM ``facility_domain`` brain).

This module is the AI-FDE deliverable for the commercial-park repair scenario. It provides the
zero-argument factory ``build_runtime() -> OntologyRuntime`` used by the ``oo-fde`` MCP
verification loop, and wires the pure PIM brain to the field-technician organ **without touching
a single line of** ``examples/facility/domain/facility_domain.py``.

Wiring map
----------
* CNS Connectionist ``DispatcherRole``       -> ``RoleRunner`` (deterministic offline LLM;
  OSDK-only actor, no direct field access).
* Peripheral Connectionist ``FieldTechnicianOrgan`` -> ``OrganAdapter(trust="organ")`` bound to
  the async ``a2a/mobile-terminal`` channel. ``executor=None`` means the organ is a human/async
  terminal: dispatched ``DispatchWorkOrder`` items wait in ``pending_commands`` until the
  technician acknowledges (``start_repair`` / ``resolve`` are invoked through a governed
  ``FieldTechnicianOrgan`` actor).
* Peripheral Symbolic: the ontology declares **no** ServiceInterface, so nothing is bound in
  that quadrant; this Runtime owns no external database and no crosswalk tables.

Architectural red lines honoured here
------------------------------------
* **ZERO in-transaction external IO**: brain actions only write the brain DB. The
  ``DispatchWorkOrder`` is delivered to the organ **Post-Commit** by the Runtime's WorkItem bus;
  nothing is written inside the database transaction.
* **ZERO polling**: no loop and no timer thread. The Post-Commit WorkItem bus pushes committed
  open WorkItems immediately when the action returns; the synchronous dispatch flow needs no
  Clock deadline.
* **ZERO overlay**: no hidden external mirror tables exist; the brain tables are the single
  source of truth.
* Gate 4 — strict trust boundary: ``FieldTechnicianOrgan`` (``trust="organ"``) is bound to an
  ``OrganAdapter``; no internal ontology schema leaks to the terminal (the organ context carries
  only plain work-order fields, never ``_entity_type``).
"""

from __future__ import annotations

from typing import Any, Sequence

from examples.facility.domain.facility_domain import (
    DispatcherRole,
    FieldTechnicianOrgan,
    facility,
)
from openontology.runtime import LLMResponse, OntologyRuntime, OrganAdapter


# ---------------------------------------------------------------------------
# Deterministic offline Role LLM (RoleRunner never performs IO itself)
# ---------------------------------------------------------------------------
class _DeterministicDispatcherLLM:
    """Deterministic ``LLMClient`` stub for the DispatcherRole inbox (zero external model)."""

    def __init__(self, role_name: str = "DispatcherRole") -> None:
        self.role_name = role_name

    def complete(
        self,
        *,
        system_prompt: str,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]],
    ) -> LLMResponse:
        return LLMResponse(
            text=f"[deterministic stub] {self.role_name}: governed inbox item reviewed; no tool call."
        )


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------
def build_runtime(
    *,
    brain_db_url: str = "sqlite:///:memory:",
) -> OntologyRuntime:
    """Assemble the complete facility Runtime (zero-arg factory for AI-FDE MCP verification).

    The zero-argument call keeps an isolated in-memory brain so repeated factory calls are
    side-effect free. Passing ``brain_db_url`` (e.g. a persistent ``sqlite:///.../brain.sqlite3``)
    lets ``/oo-run`` / ``oo-m0`` operate on the same governed world.
    """
    runtime = OntologyRuntime(facility, db_url=brain_db_url, auto_dispatch=True)

    # 1) Internal CNS Role -> RoleRunner (actor-scoped OSDK only).
    runtime.bind_role(DispatcherRole, _DeterministicDispatcherLLM(), rls_tags={})

    # 2) Controlled external organ (ontology-unaware async mobile terminal).
    runtime.bind(
        FieldTechnicianOrgan,
        OrganAdapter(executor=None, channel="a2a/mobile-terminal"),
    )

    return runtime
