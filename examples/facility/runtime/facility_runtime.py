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

from pathlib import Path
from typing import Any, Sequence

from examples.facility.domain.facility_domain import (
    DispatchWorkOrder,
    DispatcherRole,
    FieldTechnicianOrgan,
    RepairTicket,
    facility,
)
from openontology import ActionResult, Actor
from openontology.runtime import LLMResponse, OntologyRuntime, OrganAdapter, RoleRunner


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
# Receipt-relay RoleRunner (Post-Commit, idempotent, zero external IO)
# ---------------------------------------------------------------------------
_RECEIPT_RELAY_ACTOR = Actor(actor_id="system:receipt-relay", role="system")


class _DispatcherRoleRunner(RoleRunner):
    """Wraps ``DispatcherRole``'s offline stub runner with deterministic receipt relaying.

    When ``FieldTechnicianOrgan`` returns a ``DispatchWorkOrder`` receipt with
    ``status == "COMPLETED"``, ``"REJECTED"``, or ``"IN_PROGRESS"``, this handler
    relays the state transition through the governed ``system`` actor
    (``RepairTicket.resolve`` / ``RepairTicket.revert_after_rejection`` /
    ``RepairTicket.start_repair``). Already-advanced, pending, or terminal tickets
    and non-``DispatchWorkOrder`` items are handled idempotently.
    """

    def handle_work_item_reply(self, runtime: OntologyRuntime, work_item: dict[str, Any]) -> Any:
        entity_type = str(work_item.get("_entity_type") or "")
        to_target = str(work_item.get("to_target") or "")
        status = str(work_item.get("status") or "").strip().upper()

        if (
            entity_type == "DispatchWorkOrder"
            and to_target == "FieldTechnicianOrgan"
            and status in ("IN_PROGRESS", "REJECTED", "COMPLETED")
        ):
            payload = work_item.get("payload")
            ticket_id = str(
                work_item.get("ticket_id")
                or (payload.get("ticket_id") if isinstance(payload, dict) else "")
                or ""
            ).strip()
            if ticket_id:
                system_sdk = runtime.osdk(_RECEIPT_RELAY_ACTOR)
                ticket = system_sdk.objects(RepairTicket).get(ticket_id)
                if ticket is not None:
                    if status == "IN_PROGRESS" and ticket.status == "dispatched":
                        system_sdk.actions.invoke(
                            "RepairTicket.start_repair",
                            ticket_id=ticket_id,
                        )
                    elif status == "REJECTED" and ticket.status in ("dispatched", "in_progress"):
                        orders = system_sdk.objects(DispatchWorkOrder).filter(ticket_id=ticket_id)
                        has_active = any(
                            str(getattr(item, "status", "") or "").strip().upper()
                            in ("OPEN", "IN_PROGRESS")
                            for item in orders
                        )
                        if not has_active:
                            system_sdk.actions.invoke(
                                "RepairTicket.revert_after_rejection",
                                ticket_id=ticket_id,
                                reason=str(work_item.get("resolution") or ""),
                            )
                    elif status == "COMPLETED" and ticket.status in ("dispatched", "in_progress"):
                        system_sdk.actions.invoke(
                            "RepairTicket.resolve",
                            ticket_id=ticket_id,
                        )

        return super().handle_work_item_reply(runtime, work_item)


def _relay_work_order_lifecycle_on_commit(runtime: OntologyRuntime, result: ActionResult) -> None:
    """Post-Commit listener syncing ``DispatchWorkOrder`` start/release transitions to ``RepairTicket``.

    * ``non-IN_PROGRESS -> IN_PROGRESS`` (``WorkItem.start``): auto-advances a ``dispatched``
      ticket via ``RepairTicket.start_repair``.
    * ``IN_PROGRESS -> OPEN`` (``WorkItem.release``): auto-reverts an ``in_progress`` ticket
      via ``RepairTicket.revert_after_release`` when no ``IN_PROGRESS`` order remains.

    Runs strictly Post-Commit (zero in-tx IO, zero polling, no effect on ``dry_run``)
    and stays idempotent when the ticket is already in the target or terminal state.
    """
    if result.status != "COMMITTED":
        return

    system_sdk = None
    for diff in result.diff:
        if diff.entity_type != "DispatchWorkOrder":
            continue
        after = diff.after if isinstance(diff.after, dict) else {}
        before = diff.before if isinstance(diff.before, dict) else {}
        before_status = str(before.get("status") or "").strip().upper()
        after_status = str(after.get("status") or "").strip().upper()

        is_started = after_status == "IN_PROGRESS" and before_status != "IN_PROGRESS"
        is_released = before_status == "IN_PROGRESS" and after_status == "OPEN"
        if not is_started and not is_released:
            continue

        if system_sdk is None:
            system_sdk = runtime.osdk(_RECEIPT_RELAY_ACTOR)

        to_target = str(after.get("to_target") or "").strip()
        payload = after.get("payload")
        ticket_id = str(
            after.get("ticket_id")
            or (payload.get("ticket_id") if isinstance(payload, dict) else "")
            or ""
        ).strip()

        # UPDATE diffs only include mutated columns, so look up unchanged fields on the
        # committed DispatchWorkOrder when omitted from diff.after.
        if not to_target or not ticket_id:
            order = system_sdk.objects(DispatchWorkOrder).get(diff.entity_id)
            if order is None:
                continue
            if not to_target:
                to_target = str(getattr(order, "to_target", "") or "").strip()
            if not ticket_id:
                order_payload = getattr(order, "payload", None)
                ticket_id = str(
                    getattr(order, "ticket_id", "")
                    or (order_payload.get("ticket_id") if isinstance(order_payload, dict) else "")
                    or ""
                ).strip()

        if to_target != "FieldTechnicianOrgan" or not ticket_id:
            continue

        ticket = system_sdk.objects(RepairTicket).get(ticket_id)
        if ticket is None:
            continue

        if is_started and ticket.status == "dispatched":
            system_sdk.actions.invoke(
                "RepairTicket.start_repair",
                ticket_id=ticket_id,
            )
        elif is_released and ticket.status == "in_progress":
            orders = system_sdk.objects(DispatchWorkOrder).filter(ticket_id=ticket_id)
            has_in_progress = any(
                str(getattr(item, "status", "") or "").strip().upper() == "IN_PROGRESS"
                for item in orders
            )
            if not has_in_progress:
                system_sdk.actions.invoke(
                    "RepairTicket.revert_after_release",
                    ticket_id=ticket_id,
                )


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------
def build_runtime(
    *,
    brain_db_url: str = "sqlite:///:memory:",
    adapter_state_dir: str | Path | None = None,
) -> OntologyRuntime:
    """Assemble the complete facility Runtime (zero-arg factory for AI-FDE MCP verification).

    The zero-argument call keeps an isolated in-memory brain so repeated factory calls are
    side-effect free. Passing ``brain_db_url`` (e.g. a persistent ``sqlite:///.../brain.sqlite3``)
    lets ``/oo-run`` / ``oo-m0`` operate on the same governed world. ``adapter_state_dir`` is
    accepted for runtime-factory compatibility (no stateful external adapter is attached here).
    """
    _ = adapter_state_dir
    runtime = OntologyRuntime(facility, db_url=brain_db_url, auto_dispatch=True)

    # 1) Internal CNS Role -> receipt-relaying RoleRunner (actor-scoped OSDK only).
    runtime.bind_role(
        DispatcherRole,
        _DispatcherRoleRunner(_DeterministicDispatcherLLM(), default_rls_tags={}),
    )

    # 2) Controlled external organ (ontology-unaware async mobile terminal).
    runtime.bind(
        FieldTechnicianOrgan,
        OrganAdapter(executor=None, channel="a2a/mobile-terminal"),
    )

    # 3) Post-Commit listener: sync DispatchWorkOrder start/release -> RepairTicket transitions.
    runtime.on_commit(lambda result: _relay_work_order_lifecycle_on_commit(runtime, result))

    return runtime
