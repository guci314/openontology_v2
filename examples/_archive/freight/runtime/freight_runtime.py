"""Cross-border freight customs Runtime assembly (PSM body for the pure-PIM freight brain).

This is the AI-FDE deliverable for ``examples/_archive/freight/domain/freight_domain.py``. It provides the
zero-argument factory ``build_runtime() -> OntologyRuntime`` used by the AI-FDE MCP tools and
wires the pure PIM brain to a concrete enterprise body **without editing the brain**.

Hard FDE red lines honoured here
--------------------------------
* The PIM business rules (including ``DEFAULT_APPROVAL_THRESHOLD = 10000.0``) are read-only.
  The low-risk test path is reached with a declaration value below 10000.0; the threshold is
  never widened to make a test convenient.
* ``BrokerCounterparty`` declares ``trust="counterparty"``. It therefore binds ONLY to
  ``CounterpartyAdapter`` (never ``OrganAdapter``). The adapter hands the broker an
  ontology-oblivious ``CounterpartyEnvelope`` containing a public REA payload; it never hands
  the broker an ``OSDK``, a runtime handle, internal entities or internal actions.
* Downlink (Brain -> broker) is a Post-Commit ``WorkItem`` push. There is zero network IO inside
  the DB transaction and zero polling.
* Clock-driven deadline work uses the first-class ``runtime.clock`` to invoke the governed
  ``escalate_overdue_declarations`` action. The generated escalation ``WorkItem`` is itself
  Post-Commit pushed to the internal specialist Role.
* Heterogeneous external systems are not patched into brain tables (zero overlay). This scenario
  has no legacy bidirectional sync service, so no overlay/crosswalk is needed or created.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, Sequence

from examples._archive.freight.domain.freight_domain import (
    BrokerCounterparty,
    CustomsSpecialistRole,
    escalate_overdue_declarations,
    freight,
)
from openontology import Actor
from openontology.errors import GovernanceViolationError
from openontology.runtime import (
    CounterpartyAdapter,
    CounterpartyEnvelope,
    CounterpartyResponse,
    LLMResponse,
    OntologyRuntime,
)

# The runtime always operates within the customs org used by the domain fixture.
_ORG = "CN-EAST"

# The pure PIM ClockDaemon entry point declared in ``freight_domain.py``.
CLOCK_SCAN_ACTION = "escalate_overdue_declarations"
CLOCK_SCAN_INTERVAL = timedelta(hours=1)


class _DeterministicCustomsLLM:
    """Offline deterministic LLM stub for the internal specialist RoleRunner.

    It deliberately returns no tool calls: the role runner may *read* the pushed WorkItem and
    start it, but business decisions (risk review, inspection, clearance) remain explicit,
    auditable governed actions that tests invoke through OSDK. No hidden side effects.
    """

    def complete(
        self,
        *,
        system_prompt: str,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]],
    ) -> LLMResponse:
        return LLMResponse(
            text=(
                "[deterministic stub] CustomsSpecialistRole received the Post-Commit "
                "WorkItem and left the business decision to a governed @action."
            )
        )


class BrokerReplyNegotiator:
    """In-memory stand-in for the external broker's own A2A agent.

    The *only* thing it receives is a :class:`CounterpartyEnvelope` built by
    ``CounterpartyAdapter`` from the public WorkItem payload. It has no ``runtime``, no
    ``OSDK``, no DB session and no internal action references, so it physically cannot mutate
    a ``CustomsDeclaration``. Its reply is advisory ``counter_terms`` only; the internal
    specialist writes the opinion back through ``record_broker_opinion``.
    """

    def __call__(self, envelope: CounterpartyEnvelope) -> CounterpartyResponse:
        payload = envelope.rea_payload
        declaration_id = str(payload.get("declaration_id", ""))
        question = str(payload.get("question", "")).strip()
        opinion = (
            f"Broker reviewed {declaration_id or 'the declaration'}: "
            "certificate of origin and commercial invoice are complete."
        )
        if question:
            opinion = f"{opinion} Re: {question}"
        return CounterpartyResponse(
            accepted=True,
            message=f"Broker replied to zero-trust REA envelope {envelope.envelope_id}",
            counter_terms={
                "declaration_id": declaration_id,
                "opinion": opinion,
                "documents_complete": True,
            },
        )


def _wire_clock(runtime: OntologyRuntime) -> None:
    """Schedule the statutory deadline scan on the first-class Clock (zero polling).

    No ``as_of`` is pinned at assembly time: production runs use the wall-clock instant at
    which the JVM/process actually fires. Deterministic tests may still drive the same governed
    action with an explicit ``as_of`` through OSDK.
    """
    spec = freight.actions.get(CLOCK_SCAN_ACTION)
    if spec is None or "ClockDaemon" not in tuple(getattr(spec, "roles", ()) or ()):
        raise GovernanceViolationError(
            f"Pure PIM domain must expose ClockDaemon-invocable action {CLOCK_SCAN_ACTION!r} "
            "for the customs deadline scan",
            code="CLOCK_SCAN_ACTION_MISSING",
        )
    runtime.clock.schedule_every(
        CLOCK_SCAN_INTERVAL,
        actor=Actor(actor_id="system:clock", role="ClockDaemon", rls_tags={"org": _ORG}),
        action=escalate_overdue_declarations,
    )


def build_runtime(
    *,
    counterparty: CounterpartyAdapter | None = None,
) -> OntologyRuntime:
    """Assemble the complete freight customs Runtime.

    ``counterparty`` is an optional test seam only; calling ``build_runtime()`` with no
    arguments is the supported production/factory entry point and creates a fresh deterministic
    broker adapter.
    """
    runtime = OntologyRuntime(freight, db_url="sqlite:///:memory:")

    # 1) Internal CNS Role -> RoleRunner. Actor-scoped OSDK only; org RLS tags applied.
    runtime.bind_role(
        CustomsSpecialistRole,
        _DeterministicCustomsLLM(),
        rls_tags={"org": _ORG},
    )

    # 2) External counterparty -> zero-trust CounterpartyAdapter. ``bind`` re-checks the trust
    #    boundary against the compiled AgentInterface spec; OrganAdapter would be rejected.
    runtime.bind(
        BrokerCounterparty,
        counterparty or CounterpartyAdapter(negotiator=BrokerReplyNegotiator()),
    )

    # 3) First-class Clock: recurring deadline scan; escalation WorkItems are Post-Commit pushed.
    _wire_clock(runtime)

    return runtime
