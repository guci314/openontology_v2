"""AI-FDE acceptance tests for the facility repair Runtime (``facility_runtime.py``).

The pure PIM brain (``examples/facility/domain/facility_domain.py``) is NEVER modified by this
suite: it is only imported and exercised through governed OSDK actions and the FDE MCP tools.

Covered end-to-end against the pure-repair Runtime:

1. Every declared PIM target is wired (DispatcherRole / FieldTechnicianOrgan, no
   ServiceInterface) and the domain stays pure PIM (no runtime / SQLAlchemy / sqlite3 imports).
2. DispatcherRole drives the whole ticket lifecycle through OSDK governed ``@action`` calls:
   register_asset_unit -> create_repair_ticket -> update_ticket -> dispatch (urgent) ->
   start_repair -> resolve -> close, with the DispatchWorkOrder mirroring the ticket status.
3. The ontology-unaware FieldTechnicianOrgan is bound to an OrganAdapter; it receives a plain
   work-order command (no internal ``_entity_type``), the urgent instruction carries ``【紧急】``,
   and the Post-Commit dispatch log only ever targets ``FieldTechnicianOrgan``.
4. Zero polling: the organ push is already recorded in ``dispatch_log`` when the dispatch action
   returns; no Clock deadline is needed.
5. return_to_open rolls a dispatched ticket back to open, cancels the active DispatchWorkOrder,
   and a subsequent dispatch without work_item_id auto-generates WI-{ticket_id}-2 while keeping
   historical orders coexisting cleanly.
6. cancel cancels an OPEN DispatchWorkOrder; guards surface the deterministic invariant codes.
7. The exact AI-FDE MCP acceptance tools pass in order on
   ``examples.facility.runtime.facility_runtime`` (list_unbound_targets -> verify_wiring ->
   verify_push_flow -> inspect_ledger). No sync adapter exists, so no sync probe applies.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any, Callable

import pytest

from examples.facility.domain.facility_domain import (
    AssetUnit,
    DispatchWorkOrder,
    RepairTicket,
)
from examples.facility.runtime.facility_runtime import build_runtime
from openontology import Actor, InvariantError, PermissionDeniedError
from openontology.mcp import fde_tools
from openontology.mcp.builder_tools import ScenarioStep
from openontology.runtime import OrganAdapter

RUNTIME_MODULE = "examples.facility.runtime.facility_runtime"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _dispatcher(runtime: Any):
    return runtime.osdk(Actor(actor_id="u:dispatcher", role="DispatcherRole", unmasked=True))


def _technician(runtime: Any):
    return runtime.osdk(Actor(actor_id="organ:tech", role="FieldTechnicianOrgan"))


def _system(runtime: Any):
    return runtime.osdk(Actor(actor_id="system:receipt-relay", role="system"))


def _seed(runtime: Any):
    """Register the AssetUnit and create one normal-priority ticket T-1."""
    dispatcher = _dispatcher(runtime)
    dispatcher.actions.invoke(
        "register_asset_unit",
        unit_code="A-101",
        building="Tower A",
        tenant_name="瑞幸咖啡",
        floor="1F",
        unit_type="shop",
    )
    dispatcher.actions.invoke(
        "create_repair_ticket",
        ticket_id="T-1",
        unit_id="A-101",
        description="后厨下水管渗漏",
        priority="normal",
    )
    return dispatcher


def _error_code(fn: Callable[[], Any]) -> str:
    with pytest.raises(InvariantError) as exc:
        fn()
    return exc.value.code


def _dispatch_targets(runtime: Any) -> list[str]:
    return [entry["to_target"] for entry in runtime.dispatch_log]


def _ledger_actions(runtime: Any, limit: int = 500) -> list[tuple[str, str]]:
    return [(entry["action_name"], entry["status"]) for entry in runtime.ledger(limit=limit)]


# ---------------------------------------------------------------------------
# 1. Wiring & pure-PIM boundary
# ---------------------------------------------------------------------------
def test_runtime_binds_every_target_and_domain_stays_pure_pim() -> None:
    runtime = build_runtime()
    try:
        assert runtime.unbound_targets() == {
            "roles": [],
            "service_interfaces": [],
            "agent_interfaces": [],
        }
        wiring = runtime.verify_wiring()
        assert wiring["ok"] is True
        assert wiring["bound_roles"] == ["DispatcherRole"]
        assert wiring["bound_services"] == []
        assert wiring["bound_agents"] == ["FieldTechnicianOrgan"]
        assert wiring["public_services"] == []
        assert wiring["public_roles"] == []

        organ = runtime.get_binding("FieldTechnicianOrgan")
        assert isinstance(organ, OrganAdapter)
        assert organ.trust == "organ"
        assert organ.channel == "a2a/mobile-terminal"
        assert organ.pending_commands == []
        assert runtime.get_binding("DispatcherRole") is not None
    finally:
        runtime.close()

    # The domain remains pure PIM: its *imports* contain no runtime/ORM/IO integration.
    import examples.facility.domain.facility_domain as domain_module

    domain_source = Path(domain_module.__file__).read_text(encoding="utf-8")
    imported: set[str] = set()
    for node in ast.walk(ast.parse(domain_source)):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    assert not any(name.startswith("openontology.runtime") for name in imported)
    assert not any(name.split(".")[0] == "sqlalchemy" for name in imported)
    assert "sqlite3" not in imported


# ---------------------------------------------------------------------------
# 2. Full lifecycle: ticket FSM <-> DispatchWorkOrder <-> OrganAdapter
# ---------------------------------------------------------------------------
def test_dispatcher_lifecycle_drives_ticket_and_dispatch_work_order_together() -> None:
    runtime = build_runtime()
    try:
        dispatcher = _seed(runtime)
        tech = _technician(runtime)
        system = _system(runtime)
        tech = _technician(runtime)

        # -- update priority + description (no WorkItem is emitted by update_ticket) --
        update = dispatcher.actions.invoke(
            "RepairTicket.update_ticket",
            ticket_id="T-1",
            priority="urgent",
            description="后厨下水管爆裂，积水蔓延",
        )
        assert update.status == "COMMITTED"
        assert runtime.dispatch_log == []
        ticket = dispatcher.objects(RepairTicket).get("T-1")
        assert ticket.priority == "urgent"
        assert ticket.description == "后厨下水管爆裂，积水蔓延"
        assert ticket.status == "open"

        # -- dispatch: ticket open -> dispatched and DispatchWorkOrder pushed Post-Commit --
        dispatch = dispatcher.actions.invoke(
            "RepairTicket.dispatch",
            ticket_id="T-1",
            technician_name="王师傅",
            work_item_id="WI-T-1",
        )
        assert dispatch.status == "COMMITTED"
        ticket = dispatcher.objects(RepairTicket).get("T-1")
        assert ticket.status == "dispatched"
        assert ticket.technician_name == "王师傅"

        order = dispatcher.work_items.get("WI-T-1")
        assert order is not None
        assert order.to_target == "FieldTechnicianOrgan"
        assert order.operation == "receive_dispatch"
        assert order.status == "OPEN"
        assert "【紧急】" in order.summary
        assert order.payload["ticket_id"] == "T-1"
        assert order.payload["priority"] == "urgent"
        dispatch_order = dispatcher.objects(DispatchWorkOrder).get("WI-T-1")
        assert dispatch_order is not None and dispatch_order.status == "OPEN"

        # Zero polling: the Post-Commit bus already pushed the order when dispatch returned.
        assert _dispatch_targets(runtime) == ["FieldTechnicianOrgan"]

        # The organ is an ontology-unaware async terminal: plain work-order fields only.
        organ = runtime.get_binding("FieldTechnicianOrgan")
        assert len(organ.pending_commands) == 1
        command = organ.pending_commands[0]
        assert command.command_id == "WI-T-1"
        assert command.organ_name == "FieldTechnicianOrgan"
        assert command.skill == "receive_dispatch"
        assert "【紧急】" in command.instruction
        assert command.context["ticket_id"] == "T-1"
        assert command.context["unit_code"] == "A-101"
        assert command.context["priority"] == "urgent"
        assert command.context["technician_name"] == "王师傅"
        assert "_entity_type" not in command.context
        assert not any(str(key).startswith("_") for key in command.context)

        # -- technician arrival via ontology-unaware A2A WorkItem -> Post-Commit auto-starts repair --
        tech.work_items.start("WI-T-1")
        order = dispatcher.work_items.get("WI-T-1")
        assert order.status == "IN_PROGRESS"
        ticket = dispatcher.objects(RepairTicket).get("T-1")
        assert ticket.status == "in_progress"
        # Advancing an existing order must not re-push the organ inbox (no polling, no dupes).
        assert _dispatch_targets(runtime) == ["FieldTechnicianOrgan"]
        assert len(organ.pending_commands) == 1

        # -- technician completion via structured A2A receipt -> runtime auto-relays resolve --
        tech.work_items.complete(
            "WI-T-1",
            resolution="维修完工：更换 PPR 三通接头，打压无渗漏",
            result_payload={"technician_note": "更换 PPR 三通接头，打压无渗漏", "parts_replaced": "PPR三通x1"},
        )
        assert any(
            r["item_id"] == "WI-T-1"
            and r["reply_role"] == "DispatcherRole"
            and r["delivered_to_runner"] is True
            for r in runtime.reply_log
        )
        ticket = dispatcher.objects(RepairTicket).get("T-1")
        assert ticket.status == "resolved"
        assert "打压无渗漏" in ticket.technician_note
        order = dispatcher.work_items.get("WI-T-1")
        assert order.status == "COMPLETED"
        assert "打压无渗漏" in order.resolution
        assert order.result_payload == {
            "technician_note": "更换 PPR 三通接头，打压无渗漏",
            "parts_replaced": "PPR三通x1",
        }

        # -- dispatcher closes the resolved ticket (terminal state) --
        close = dispatcher.actions.invoke("RepairTicket.close", ticket_id="T-1")
        assert close.status == "COMMITTED"
        ticket = dispatcher.objects(RepairTicket).get("T-1")
        assert ticket.status == "closed"
        # The async organ inbox is never auto-acknowledged (executor=None): exactly one command.
        assert len(organ.pending_commands) == 1
        assert _dispatch_targets(runtime) == ["FieldTechnicianOrgan"]

        # Every governed write is ledgered COMMITTED.
        actions = _ledger_actions(runtime)
        assert ("register_asset_unit", "COMMITTED") in actions
        assert ("create_repair_ticket", "COMMITTED") in actions
        assert ("RepairTicket.update_ticket", "COMMITTED") in actions
        assert ("RepairTicket.dispatch", "COMMITTED") in actions
        assert ("DispatchWorkOrder.start", "COMMITTED") in actions
        assert ("RepairTicket.start_repair", "COMMITTED") in actions
        assert ("DispatchWorkOrder.complete", "COMMITTED") in actions
        assert ("RepairTicket.resolve", "COMMITTED") in actions
        assert ("RepairTicket.close", "COMMITTED") in actions
        assert len(runtime.ledger(limit=50)) == 9
    finally:
        runtime.close()


# ---------------------------------------------------------------------------
# 3. Cancel path & normal-priority organ instruction
# ---------------------------------------------------------------------------
def test_cancel_cancels_open_dispatch_order_and_normal_priority_has_no_urgent_mark() -> None:
    runtime = build_runtime()
    try:
        dispatcher = _seed(runtime)
        tech = _technician(runtime)
        system = _system(runtime)
        dispatcher.actions.invoke(
            "RepairTicket.dispatch",
            ticket_id="T-1",
            technician_name="李师傅",
            work_item_id="WI-T-1",
        )

        organ = runtime.get_binding("FieldTechnicianOrgan")
        assert len(organ.pending_commands) == 1
        assert "【紧急】" not in organ.pending_commands[0].instruction

        cancel = dispatcher.actions.invoke(
            "RepairTicket.cancel",
            ticket_id="T-1",
            reason="租户自行处理，撤回报修",
        )
        assert cancel.status == "COMMITTED"
        ticket = dispatcher.objects(RepairTicket).get("T-1")
        assert ticket.status == "cancelled"
        assert ticket.cancel_reason == "租户自行处理，撤回报修"

        order = dispatcher.work_items.get("WI-T-1")
        assert order is not None
        assert order.status == "CANCELLED"
        assert "工单取消" in order.resolution
        assert _dispatch_targets(runtime) == ["FieldTechnicianOrgan"]
    finally:
        runtime.close()


# ---------------------------------------------------------------------------
# 3b. Return to open & re-dispatch (multiple coexisting DispatchWorkOrders)
# ---------------------------------------------------------------------------
def test_return_to_open_and_redispatch_preserves_order_history() -> None:
    runtime = build_runtime()
    try:
        dispatcher = _seed(runtime)
        tech = _technician(runtime)
        system = _system(runtime)
        tech = _technician(runtime)
        organ = runtime.get_binding("FieldTechnicianOrgan")

        # First dispatch omits work_item_id -> auto-generates WI-T-1.
        first_dispatch = dispatcher.actions.invoke(
            "RepairTicket.dispatch",
            ticket_id="T-1",
            technician_name="王师傅",
        )
        assert first_dispatch.status == "COMMITTED"
        assert first_dispatch.return_value == "WI-T-1"
        assert [c.command_id for c in organ.pending_commands] == ["WI-T-1"]

        # Return to open: clears technician_name, cancels WI-T-1, emits no new push.
        returned = dispatcher.actions.invoke(
            "RepairTicket.return_to_open",
            ticket_id="T-1",
            reason="原维修工临时有急单",
        )
        assert returned.status == "COMMITTED"
        ticket = dispatcher.objects(RepairTicket).get("T-1")
        assert ticket.status == "open"
        assert ticket.technician_name == ""

        first_order = dispatcher.objects(DispatchWorkOrder).get("WI-T-1")
        assert first_order is not None
        assert first_order.status == "CANCELLED"
        assert "原维修工临时有急单" in first_order.resolution
        assert _dispatch_targets(runtime) == ["FieldTechnicianOrgan"]

        # Second dispatch omits work_item_id -> auto-generates WI-T-1-2 and pushes Post-Commit.
        second_dispatch = dispatcher.actions.invoke(
            "RepairTicket.dispatch",
            ticket_id="T-1",
            technician_name="赵师傅",
        )
        assert second_dispatch.status == "COMMITTED"
        assert second_dispatch.return_value == "WI-T-1-2"
        assert [c.command_id for c in organ.pending_commands] == ["WI-T-1", "WI-T-1-2"]
        assert organ.pending_commands[1].context["technician_name"] == "赵师傅"
        assert _dispatch_targets(runtime) == ["FieldTechnicianOrgan", "FieldTechnicianOrgan"]

        # Advance the re-dispatched ticket; only WI-T-1-2 moves, WI-T-1 stays CANCELLED.
        tech.work_items.start("WI-T-1-2")
        assert dispatcher.objects(DispatchWorkOrder).get("WI-T-1").status == "CANCELLED"
        assert dispatcher.objects(DispatchWorkOrder).get("WI-T-1-2").status == "IN_PROGRESS"
        assert dispatcher.objects(RepairTicket).get("T-1").status == "in_progress"

        tech.work_items.complete(
            "WI-T-1-2",
            resolution="更换阀门完成",
            result_payload={"technician_note": "更换阀门完成", "parts_replaced": ""},
        )
        assert dispatcher.objects(DispatchWorkOrder).get("WI-T-1").status == "CANCELLED"
        second_order = dispatcher.objects(DispatchWorkOrder).get("WI-T-1-2")
        assert second_order.status == "COMPLETED"
        assert "更换阀门完成" in second_order.resolution
        assert dispatcher.objects(RepairTicket).get("T-1").status == "resolved"

        close = dispatcher.actions.invoke("RepairTicket.close", ticket_id="T-1")
        assert close.status == "COMMITTED"
        assert dispatcher.objects(RepairTicket).get("T-1").status == "closed"

        orders = dispatcher.objects(DispatchWorkOrder).filter(ticket_id="T-1")
        assert {o.item_id: o.status for o in orders} == {
            "WI-T-1": "CANCELLED",
            "WI-T-1-2": "COMPLETED",
        }
    finally:
        runtime.close()


# ---------------------------------------------------------------------------
# 4. Guards & deterministic error codes
# ---------------------------------------------------------------------------
def test_guards_reject_illegal_writes_with_deterministic_codes() -> None:
    runtime = build_runtime()
    try:
        dispatcher = _seed(runtime)
        tech = _technician(runtime)
        system = _system(runtime)

        # -- create_repair_ticket guards --
        assert _error_code(
            lambda: dispatcher.actions.invoke(
                "create_repair_ticket",
                ticket_id="T-BAD-PRIO",
                unit_id="A-101",
                description="bad priority",
                priority="high",
            )
        ) == "INVALID_TICKET_PRIORITY"
        assert _error_code(
            lambda: dispatcher.actions.invoke(
                "create_repair_ticket",
                ticket_id="T-BLANK",
                unit_id="A-101",
                description="   ",
            )
        ) == "TICKET_DESCRIPTION_REQUIRED"
        assert _error_code(
            lambda: dispatcher.actions.invoke(
                "create_repair_ticket",
                ticket_id="T-1",
                unit_id="A-101",
                description="duplicate ticket",
            )
        ) == "TICKET_ALREADY_EXISTS"
        assert _error_code(
            lambda: dispatcher.actions.invoke(
                "register_asset_unit",
                unit_code="A-101",
                building="Tower A",
                tenant_name="重复租户",
            )
        ) == "UNIT_ALREADY_EXISTS"

        # -- update_ticket guards --
        assert _error_code(
            lambda: dispatcher.actions.invoke(
                "RepairTicket.update_ticket", ticket_id="T-1", priority="high"
            )
        ) == "INVALID_TICKET_PRIORITY"
        assert _error_code(
            lambda: dispatcher.actions.invoke("RepairTicket.update_ticket", ticket_id="T-1")
        ) == "TICKET_UPDATE_EMPTY"

        # -- lifecycle ordering guards on the still-open ticket (system actor) --
        assert _error_code(
            lambda: system.actions.invoke(
                "RepairTicket.resolve", ticket_id="T-1", technician_note="x"
            )
        ) == "TICKET_NOT_IN_PROGRESS"
        assert _error_code(
            lambda: dispatcher.actions.invoke("RepairTicket.close", ticket_id="T-1")
        ) == "TICKET_NOT_RESOLVED"
        assert _error_code(
            lambda: system.actions.invoke(
                "RepairTicket.start_repair", ticket_id="T-1"
            )
        ) == "TICKET_NOT_DISPATCHED"
        assert _error_code(
            lambda: dispatcher.actions.invoke(
                "RepairTicket.return_to_open", ticket_id="T-1", reason="尚未派单"
            )
        ) == "TICKET_NOT_DISPATCHED"

        # -- dispatch guards --
        assert _error_code(
            lambda: dispatcher.actions.invoke(
                "RepairTicket.dispatch", ticket_id="T-1", technician_name="   "
            )
        ) == "TECHNICIAN_REQUIRED"

        dispatcher.actions.invoke(
            "RepairTicket.dispatch",
            ticket_id="T-1",
            technician_name="王师傅",
            work_item_id="WI-T-1",
        )
        # A dispatched ticket cannot be dispatched directly again (must return_to_open first).
        assert _error_code(
            lambda: dispatcher.actions.invoke(
                "RepairTicket.dispatch",
                ticket_id="T-1",
                technician_name="王师傅",
                work_item_id="WI-T-2",
            )
        ) == "TICKET_NOT_DISPATCHABLE"
        assert _error_code(
            lambda: dispatcher.actions.invoke(
                "RepairTicket.return_to_open", ticket_id="T-1", reason="   "
            )
        ) == "RETURN_REASON_REQUIRED"

        # A WorkItem id is globally unique: a second ticket may not reuse WI-T-1.
        dispatcher.actions.invoke(
            "create_repair_ticket",
            ticket_id="T-2",
            unit_id="A-101",
            description="第二张报修单",
        )
        assert _error_code(
            lambda: dispatcher.actions.invoke(
                "RepairTicket.dispatch",
                ticket_id="T-2",
                technician_name="李师傅",
                work_item_id="WI-T-1",
            )
        ) == "WORK_ITEM_ALREADY_EXISTS"

        # -- resolve / cancel guards after the ticket is dispatched --
        assert _error_code(
            lambda: dispatcher.actions.invoke(
                "RepairTicket.cancel", ticket_id="T-1", reason="   "
            )
        ) == "CANCELLATION_REASON_REQUIRED"

        # Without receipts, even the system actor cannot start or resolve.
        assert _error_code(
            lambda: system.actions.invoke("RepairTicket.start_repair", ticket_id="T-1")
        ) == "DISPATCH_START_RECEIPT_REQUIRED"
        assert _error_code(
            lambda: system.actions.invoke(
                "RepairTicket.resolve", ticket_id="T-1", technician_note="修好了"
            )
        ) == "DISPATCH_COMPLETION_RECEIPT_REQUIRED"

        tech.work_items.start("WI-T-1")
        assert dispatcher.objects(RepairTicket).get("T-1").status == "in_progress"
        assert _error_code(
            lambda: system.actions.invoke(
                "RepairTicket.resolve", ticket_id="T-1", technician_note="修好了"
            )
        ) == "DISPATCH_COMPLETION_RECEIPT_REQUIRED"

        # -- completion receipt auto-resolves; close then locks terminal state --
        tech.work_items.complete(
            "WI-T-1",
            resolution="修好了",
            result_payload={"technician_note": "修好了", "parts_replaced": ""},
        )
        assert dispatcher.objects(RepairTicket).get("T-1").status == "resolved"
        dispatcher.actions.invoke("RepairTicket.close", ticket_id="T-1")
        assert _error_code(
            lambda: dispatcher.actions.invoke(
                "RepairTicket.update_ticket", ticket_id="T-1", priority="low"
            )
        ) == "TICKET_NOT_UPDATABLE"
        assert _error_code(
            lambda: dispatcher.actions.invoke(
                "RepairTicket.cancel", ticket_id="T-1", reason="太晚了"
            )
        ) == "TICKET_NOT_CANCELLABLE"

        # Rejected writes never corrupt the governed world: T-2 is still open.
        t2 = dispatcher.objects(RepairTicket).get("T-2")
        assert t2 is not None and t2.status == "open"
        assert dispatcher.objects(AssetUnit).get("A-101") is not None
    finally:
        runtime.close()


# ---------------------------------------------------------------------------
# 4b. Role permission boundary & receipt relay idempotency
# ---------------------------------------------------------------------------
def test_receipt_relay_enforces_system_only_and_receipt_gates() -> None:
    runtime = build_runtime()
    try:
        dispatcher = _seed(runtime)
        tech = _technician(runtime)
        system = _system(runtime)

        dispatcher.actions.invoke(
            "RepairTicket.dispatch",
            ticket_id="T-1",
            technician_name="王师傅",
            work_item_id="WI-T-1",
        )

        # DispatcherRole cannot invoke start_repair, resolve, or WorkItem.start/complete.
        for action_name, params in (
            ("RepairTicket.start_repair", {"ticket_id": "T-1"}),
            ("RepairTicket.resolve", {"ticket_id": "T-1", "technician_note": "代填"}),
            ("WorkItem.start", {"item_id": "WI-T-1"}),
            ("WorkItem.complete", {"item_id": "WI-T-1", "resolution": "代完工"}),
        ):
            with pytest.raises(PermissionDeniedError) as exc:
                dispatcher.actions.invoke(action_name, **params)
            assert exc.value.code == "PERMISSION_DENIED"

        # Without a real DispatchWorkOrder receipt, even system cannot advance.
        assert _error_code(
            lambda: system.actions.invoke("RepairTicket.start_repair", ticket_id="T-1")
        ) == "DISPATCH_START_RECEIPT_REQUIRED"
        assert _error_code(
            lambda: system.actions.invoke(
                "RepairTicket.resolve", ticket_id="T-1", technician_note="无回执"
            )
        ) == "DISPATCH_COMPLETION_RECEIPT_REQUIRED"

        # WorkItem.start auto-advances dispatched -> in_progress via Post-Commit listener.
        tech.work_items.start("WI-T-1")
        assert dispatcher.objects(RepairTicket).get("T-1").status == "in_progress"
        handler = runtime.get_binding("DispatcherRole")
        in_progress_item = dispatcher.objects(DispatchWorkOrder).get("WI-T-1").to_dict()
        ledger_before = len(runtime.ledger(limit=50))
        # Re-delivering IN_PROGRESS reply is strictly idempotent (zero extra ledger commits).
        handler.handle_work_item_reply(runtime, in_progress_item)
        assert dispatcher.objects(RepairTicket).get("T-1").status == "in_progress"
        assert len(runtime.ledger(limit=50)) == ledger_before

        # Non-DispatchWorkOrder items are safely ignored by the relay.
        handler.handle_work_item_reply(
            runtime,
            {
                "_entity_type": "WorkItem",
                "item_id": "WI-OTHER",
                "reply_role": "DispatcherRole",
                "to_target": "FieldTechnicianOrgan",
                "status": "COMPLETED",
            },
        )
        assert dispatcher.objects(RepairTicket).get("T-1").status == "in_progress"

        # Technician completion receipt auto-resolves ticket; repeated replay is idempotent.
        tech.work_items.complete(
            "WI-T-1",
            resolution="更换密封圈完成",
            result_payload={"technician_note": "更换密封圈完成", "parts_replaced": "密封圈x1"},
        )
        assert dispatcher.objects(RepairTicket).get("T-1").status == "resolved"
        assert dispatcher.objects(RepairTicket).get("T-1").technician_note == "更换密封圈完成"
        completed_item = dispatcher.objects(DispatchWorkOrder).get("WI-T-1").to_dict()
        handler.handle_work_item_reply(runtime, completed_item)
        assert dispatcher.objects(RepairTicket).get("T-1").status == "resolved"

        # Dispatcher closes; replaying COMPLETED on a closed ticket stays idempotent.
        dispatcher.actions.invoke("RepairTicket.close", ticket_id="T-1")
        assert dispatcher.objects(RepairTicket).get("T-1").status == "closed"
        handler.handle_work_item_reply(runtime, completed_item)
        assert dispatcher.objects(RepairTicket).get("T-1").status == "closed"
    finally:
        runtime.close()


# ---------------------------------------------------------------------------
# 4c. Permanent regression tests: auto start_repair, post-start reject -> reassign,
#     and strict receipt replay idempotency
# ---------------------------------------------------------------------------
def test_technician_start_auto_advances_ticket_and_blocks_return_or_reassign() -> None:
    runtime = build_runtime()
    try:
        dispatcher = _seed(runtime)
        tech = _technician(runtime)

        dispatcher.actions.invoke(
            "RepairTicket.dispatch",
            ticket_id="T-1",
            technician_name="王师傅",
            work_item_id="WI-T-1",
        )
        assert dispatcher.objects(RepairTicket).get("T-1").status == "dispatched"

        # dry_run of WorkItem.start must never trigger Post-Commit start_repair.
        preview = tech.actions.dry_run("WorkItem.start", item_id="WI-T-1")
        assert preview.status == "DRY_RUN"
        assert dispatcher.objects(DispatchWorkOrder).get("WI-T-1").status == "OPEN"
        assert dispatcher.objects(RepairTicket).get("T-1").status == "dispatched"

        # Real WorkItem.start immediately advances RepairTicket to in_progress Post-Commit.
        tech.work_items.start("WI-T-1")
        assert dispatcher.objects(DispatchWorkOrder).get("WI-T-1").status == "IN_PROGRESS"
        assert dispatcher.objects(RepairTicket).get("T-1").status == "in_progress"

        # Dispatcher cannot return_to_open or reassign while technician is working; active
        # DispatchWorkOrder must stay IN_PROGRESS (never cancelled by mistake).
        assert _error_code(
            lambda: dispatcher.actions.invoke(
                "RepairTicket.return_to_open",
                ticket_id="T-1",
                reason="误操作退回待派",
            )
        ) == "TICKET_NOT_DISPATCHED"
        assert _error_code(
            lambda: dispatcher.actions.invoke(
                "RepairTicket.reassign",
                ticket_id="T-1",
                technician_name="赵师傅",
                reason="误操作改派",
            )
        ) == "TICKET_NOT_DISPATCHED"

        ticket = dispatcher.objects(RepairTicket).get("T-1")
        order = dispatcher.objects(DispatchWorkOrder).get("WI-T-1")
        assert ticket.status == "in_progress"
        assert ticket.technician_name == "王师傅"
        assert order.status == "IN_PROGRESS"
    finally:
        runtime.close()


def test_post_start_rejection_auto_reverts_then_one_step_reassign_closes_loop() -> None:
    runtime = build_runtime()
    try:
        dispatcher = _seed(runtime)
        tech = _technician(runtime)
        organ = runtime.get_binding("FieldTechnicianOrgan")

        first_dispatch = dispatcher.actions.invoke(
            "RepairTicket.dispatch",
            ticket_id="T-1",
            technician_name="王师傅",
        )
        assert first_dispatch.status == "COMMITTED"
        assert first_dispatch.return_value == "WI-T-1"
        assert [c.command_id for c in organ.pending_commands] == ["WI-T-1"]

        # 1) Technician starts -> ticket auto-advances to in_progress.
        tech.work_items.start("WI-T-1")
        assert dispatcher.objects(RepairTicket).get("T-1").status == "in_progress"

        # 2) Technician rejects after start -> auto-triggers RepairTicket.revert_after_rejection.
        tech.work_items.reject(
            "WI-T-1",
            reason="现场需专用高压阀门配件，申请退回改派",
        )
        assert any(
            r["item_id"] == "WI-T-1"
            and r["status"] == "REJECTED"
            and r["reply_role"] == "DispatcherRole"
            and r["delivered_to_runner"] is True
            for r in runtime.reply_log
        )
        first_order = dispatcher.objects(DispatchWorkOrder).get("WI-T-1")
        assert first_order is not None
        assert first_order.status == "REJECTED"
        assert "高压阀门配件" in first_order.resolution

        ticket = dispatcher.objects(RepairTicket).get("T-1")
        assert ticket.status == "open"
        assert ticket.technician_name == ""

        # 3) Dispatcher directly dispatches to new technician -> immediate Post-Commit organ push
        #    while historical REJECTED DispatchWorkOrder stays intact.
        redispatched = dispatcher.actions.invoke(
            "RepairTicket.dispatch",
            ticket_id="T-1",
            technician_name="赵师傅",
        )
        assert redispatched.status == "COMMITTED"
        assert redispatched.return_value == "WI-T-1-2"
        assert [c.command_id for c in organ.pending_commands] == ["WI-T-1", "WI-T-1-2"]
        assert organ.pending_commands[1].context["technician_name"] == "赵师傅"
        assert _dispatch_targets(runtime) == ["FieldTechnicianOrgan", "FieldTechnicianOrgan"]

        assert dispatcher.objects(DispatchWorkOrder).get("WI-T-1").status == "REJECTED"
        second_order = dispatcher.objects(DispatchWorkOrder).get("WI-T-1-2")
        assert second_order is not None
        assert second_order.status == "OPEN"
        assert second_order.technician_name == "赵师傅"

        ticket = dispatcher.objects(RepairTicket).get("T-1")
        assert ticket.status == "dispatched"
        assert ticket.technician_name == "赵师傅"

        # 4) New technician starts -> auto in_progress -> completes -> auto resolved -> close.
        tech.work_items.start("WI-T-1-2")
        assert dispatcher.objects(RepairTicket).get("T-1").status == "in_progress"
        assert dispatcher.objects(DispatchWorkOrder).get("WI-T-1-2").status == "IN_PROGRESS"

        tech.work_items.complete(
            "WI-T-1-2",
            resolution="更换高压阀门并试压通过",
            result_payload={"technician_note": "更换高压阀门并试压通过", "parts_replaced": "DN32高压阀x1"},
        )
        ticket = dispatcher.objects(RepairTicket).get("T-1")
        assert ticket.status == "resolved"
        assert ticket.technician_note == "更换高压阀门并试压通过"

        close = dispatcher.actions.invoke("RepairTicket.close", ticket_id="T-1")
        assert close.status == "COMMITTED"
        assert dispatcher.objects(RepairTicket).get("T-1").status == "closed"

        orders = dispatcher.objects(DispatchWorkOrder).filter(ticket_id="T-1")
        assert {o.item_id: o.status for o in orders} == {
            "WI-T-1": "REJECTED",
            "WI-T-1-2": "COMPLETED",
        }
        actions = _ledger_actions(runtime)
        assert ("RepairTicket.start_repair", "COMMITTED") in actions
        assert ("DispatchWorkOrder.reject", "COMMITTED") in actions
        assert ("RepairTicket.revert_after_rejection", "COMMITTED") in actions
        assert ("RepairTicket.dispatch", "COMMITTED") in actions
        assert ("RepairTicket.resolve", "COMMITTED") in actions
        assert ("RepairTicket.close", "COMMITTED") in actions
    finally:
        runtime.close()


def test_pre_start_rejection_auto_reverts_to_open_and_redispatch_closes_loop() -> None:
    runtime = build_runtime()
    try:
        dispatcher = _seed(runtime)
        tech = _technician(runtime)
        organ = runtime.get_binding("FieldTechnicianOrgan")

        first_dispatch = dispatcher.actions.invoke(
            "RepairTicket.dispatch",
            ticket_id="T-1",
            technician_name="王师傅",
        )
        assert first_dispatch.status == "COMMITTED"
        assert first_dispatch.return_value == "WI-T-1"
        assert dispatcher.objects(RepairTicket).get("T-1").status == "dispatched"

        # Technician rejects directly from OPEN without starting (no zombie dispatched ticket).
        tech.work_items.reject(
            "WI-T-1",
            reason="暂无特种作业证，无法接单",
        )
        assert any(
            r["item_id"] == "WI-T-1"
            and r["status"] == "REJECTED"
            and r["reply_role"] == "DispatcherRole"
            and r["delivered_to_runner"] is True
            for r in runtime.reply_log
        )
        first_order = dispatcher.objects(DispatchWorkOrder).get("WI-T-1")
        assert first_order is not None
        assert first_order.status == "REJECTED"
        assert "特种作业证" in first_order.resolution

        ticket = dispatcher.objects(RepairTicket).get("T-1")
        assert ticket.status == "open"
        assert ticket.technician_name == ""

        # Dispatcher directly re-dispatches to another technician and completes full lifecycle.
        second_dispatch = dispatcher.actions.invoke(
            "RepairTicket.dispatch",
            ticket_id="T-1",
            technician_name="陈师傅",
        )
        assert second_dispatch.status == "COMMITTED"
        assert second_dispatch.return_value == "WI-T-1-2"
        assert [c.command_id for c in organ.pending_commands] == ["WI-T-1", "WI-T-1-2"]
        assert organ.pending_commands[1].context["technician_name"] == "陈师傅"

        tech.work_items.start("WI-T-1-2")
        assert dispatcher.objects(RepairTicket).get("T-1").status == "in_progress"
        tech.work_items.complete(
            "WI-T-1-2",
            resolution="完成高压配电巡检与更换",
            result_payload={"technician_note": "完成高压配电巡检与更换", "parts_replaced": "熔断器x1"},
        )
        assert dispatcher.objects(RepairTicket).get("T-1").status == "resolved"
        dispatcher.actions.invoke("RepairTicket.close", ticket_id="T-1")

        final_ticket = dispatcher.objects(RepairTicket).get("T-1")
        assert final_ticket.status == "closed"
        assert final_ticket.technician_name == "陈师傅"
        orders = dispatcher.objects(DispatchWorkOrder).filter(ticket_id="T-1")
        assert {o.item_id: o.status for o in orders} == {
            "WI-T-1": "REJECTED",
            "WI-T-1-2": "COMPLETED",
        }
        actions = _ledger_actions(runtime)
        assert ("DispatchWorkOrder.reject", "COMMITTED") in actions
        assert ("RepairTicket.revert_after_rejection", "COMMITTED") in actions
    finally:
        runtime.close()


def test_public_equipment_registration_autofills_property_public_area_end_to_end() -> None:
    runtime = build_runtime()
    try:
        dispatcher = _dispatcher(runtime)
        tech = _technician(runtime)
        organ = runtime.get_binding("FieldTechnicianOrgan")

        # Registering public equipment omits tenant_name -> auto-filled as "物业公区".
        reg = dispatcher.actions.invoke(
            "register_asset_unit",
            unit_code="EQ-ELV-A1",
            building="Tower A",
            floor="1F",
            unit_type="equipment",
        )
        assert reg.status == "COMMITTED"
        unit = dispatcher.objects(AssetUnit).get("EQ-ELV-A1")
        assert unit is not None
        assert unit.unit_type == "equipment"
        assert unit.tenant_name == "物业公区"

        # Shop units still enforce TENANT_NAME_REQUIRED.
        assert _error_code(
            lambda: dispatcher.actions.invoke(
                "register_asset_unit",
                unit_code="SHOP-A2",
                building="Tower A",
                unit_type="shop",
            )
        ) == "TENANT_NAME_REQUIRED"

        # Full repair ticket flow against the public equipment unit.
        dispatcher.actions.invoke(
            "create_repair_ticket",
            ticket_id="T-EQ-1",
            unit_id="EQ-ELV-A1",
            description="客梯轿厢照明闪烁",
            priority="urgent",
        )
        wi_id = dispatcher.actions.invoke(
            "RepairTicket.dispatch",
            ticket_id="T-EQ-1",
            technician_name="刘师傅",
        ).return_value
        assert organ.pending_commands[-1].context["tenant_name"] == "物业公区"

        tech.work_items.start(wi_id)
        tech.work_items.complete(
            wi_id,
            resolution="更换轿厢LED驱动电源",
            result_payload={"technician_note": "更换轿厢LED驱动电源", "parts_replaced": "LED驱动x1"},
        )
        dispatcher.actions.invoke("RepairTicket.close", ticket_id="T-EQ-1")
        assert dispatcher.objects(RepairTicket).get("T-EQ-1").status == "closed"
    finally:
        runtime.close()


def test_receipt_replay_is_strictly_idempotent_for_all_statuses() -> None:
    runtime = build_runtime()
    try:
        dispatcher = _seed(runtime)
        tech = _technician(runtime)
        handler = runtime.get_binding("DispatcherRole")

        # Ticket T-1: dispatch -> start -> reject -> reassign -> start -> complete -> close
        dispatcher.actions.invoke(
            "RepairTicket.dispatch",
            ticket_id="T-1",
            technician_name="王师傅",
            work_item_id="WI-T-1",
        )
        tech.work_items.start("WI-T-1")
        assert dispatcher.objects(RepairTicket).get("T-1").status == "in_progress"
        in_progress_snapshot = dispatcher.objects(DispatchWorkOrder).get("WI-T-1").to_dict()

        # Replaying IN_PROGRESS while already in_progress -> zero new ledger entries.
        count = len(runtime.ledger(limit=100))
        handler.handle_work_item_reply(runtime, in_progress_snapshot)
        assert dispatcher.objects(RepairTicket).get("T-1").status == "in_progress"
        assert len(runtime.ledger(limit=100)) == count

        # Reject -> reverts to open & clears technician_name; replaying REJECTED/IN_PROGRESS on open is no-op.
        tech.work_items.reject("WI-T-1", reason="配件不足")
        t1 = dispatcher.objects(RepairTicket).get("T-1")
        assert t1.status == "open"
        assert t1.technician_name == ""
        rejected_snapshot = dispatcher.objects(DispatchWorkOrder).get("WI-T-1").to_dict()

        count = len(runtime.ledger(limit=100))
        handler.handle_work_item_reply(runtime, rejected_snapshot)
        handler.handle_work_item_reply(runtime, in_progress_snapshot)
        assert dispatcher.objects(RepairTicket).get("T-1").status == "open"
        assert len(runtime.ledger(limit=100)) == count

        # Re-dispatch to new tech; stale REJECTED replay must NOT revert while WI-T-1-2 is OPEN or IN_PROGRESS.
        dispatcher.actions.invoke(
            "RepairTicket.dispatch",
            ticket_id="T-1",
            technician_name="赵师傅",
            work_item_id="WI-T-1-2",
        )
        count = len(runtime.ledger(limit=100))
        handler.handle_work_item_reply(runtime, rejected_snapshot)
        assert dispatcher.objects(RepairTicket).get("T-1").status == "dispatched"
        assert dispatcher.objects(RepairTicket).get("T-1").technician_name == "赵师傅"
        assert len(runtime.ledger(limit=100)) == count

        tech.work_items.start("WI-T-1-2")
        in_progress_2 = dispatcher.objects(DispatchWorkOrder).get("WI-T-1-2").to_dict()
        count = len(runtime.ledger(limit=100))
        handler.handle_work_item_reply(runtime, rejected_snapshot)
        assert dispatcher.objects(RepairTicket).get("T-1").status == "in_progress"
        assert len(runtime.ledger(limit=100)) == count

        tech.work_items.complete(
            "WI-T-1-2",
            resolution="已修复",
            result_payload={"technician_note": "已修复", "parts_replaced": ""},
        )
        completed_2 = dispatcher.objects(DispatchWorkOrder).get("WI-T-1-2").to_dict()
        assert dispatcher.objects(RepairTicket).get("T-1").status == "resolved"

        count = len(runtime.ledger(limit=100))
        handler.handle_work_item_reply(runtime, completed_2)
        handler.handle_work_item_reply(runtime, in_progress_2)
        handler.handle_work_item_reply(runtime, rejected_snapshot)
        assert dispatcher.objects(RepairTicket).get("T-1").status == "resolved"
        assert len(runtime.ledger(limit=100)) == count

        dispatcher.actions.invoke("RepairTicket.close", ticket_id="T-1")
        assert dispatcher.objects(RepairTicket).get("T-1").status == "closed"

        count = len(runtime.ledger(limit=100))
        handler.handle_work_item_reply(runtime, completed_2)
        handler.handle_work_item_reply(runtime, in_progress_2)
        handler.handle_work_item_reply(runtime, rejected_snapshot)
        assert dispatcher.objects(RepairTicket).get("T-1").status == "closed"
        assert len(runtime.ledger(limit=100)) == count

        # Pre-start rejection (OPEN -> REJECTED) auto-reverts to open + clears technician_name; replay is idempotent.
        dispatcher.actions.invoke(
            "create_repair_ticket",
            ticket_id="T-2",
            unit_id="A-101",
            description="照明开关接触不良",
            priority="normal",
        )
        dispatcher.actions.invoke(
            "RepairTicket.dispatch",
            ticket_id="T-2",
            technician_name="李师傅",
            work_item_id="WI-T-2",
        )
        tech.work_items.reject("WI-T-2", reason="暂无电工证无法接单")
        t2 = dispatcher.objects(RepairTicket).get("T-2")
        assert t2.status == "open"
        assert t2.technician_name == ""
        assert dispatcher.objects(DispatchWorkOrder).get("WI-T-2").status == "REJECTED"

        t2_rejected_snapshot = dispatcher.objects(DispatchWorkOrder).get("WI-T-2").to_dict()
        count = len(runtime.ledger(limit=100))
        handler.handle_work_item_reply(runtime, t2_rejected_snapshot)
        assert dispatcher.objects(RepairTicket).get("T-2").status == "open"
        assert len(runtime.ledger(limit=100)) == count
    finally:
        runtime.close()


def test_technician_release_auto_reverts_ticket_for_first_dispatch_and_reassigned_order() -> None:
    runtime = build_runtime()
    try:
        dispatcher = _seed(runtime)
        tech = _technician(runtime)
        organ = runtime.get_binding("FieldTechnicianOrgan")

        # --- Path 1: First dispatch -> start -> dry_run release -> release -> reassign ---
        first = dispatcher.actions.invoke(
            "RepairTicket.dispatch",
            ticket_id="T-1",
            technician_name="王师傅",
        )
        assert first.status == "COMMITTED"
        assert first.return_value == "WI-T-1"
        assert [c.command_id for c in organ.pending_commands] == ["WI-T-1"]

        tech.work_items.start("WI-T-1")
        assert dispatcher.objects(DispatchWorkOrder).get("WI-T-1").status == "IN_PROGRESS"
        assert dispatcher.objects(RepairTicket).get("T-1").status == "in_progress"

        # dry_run of WorkItem.release must not trigger Post-Commit revert_after_release.
        preview = tech.actions.dry_run("WorkItem.release", item_id="WI-T-1")
        assert preview.status == "DRY_RUN"
        assert dispatcher.objects(DispatchWorkOrder).get("WI-T-1").status == "IN_PROGRESS"
        assert dispatcher.objects(RepairTicket).get("T-1").status == "in_progress"

        # Real release: WI-T-1 -> OPEN, RepairTicket immediately auto-reverts to dispatched.
        tech.work_items.release("WI-T-1")
        assert dispatcher.objects(DispatchWorkOrder).get("WI-T-1").status == "OPEN"
        assert dispatcher.objects(RepairTicket).get("T-1").status == "dispatched"
        # Releasing an existing order must not re-push the organ inbox.
        assert [c.command_id for c in organ.pending_commands] == ["WI-T-1"]

        # DispatcherRole cannot invoke system-only revert_after_release directly.
        with pytest.raises(PermissionDeniedError) as exc:
            dispatcher.actions.invoke("RepairTicket.revert_after_release", ticket_id="T-1")
        assert exc.value.code == "PERMISSION_DENIED"

        # Now dispatcher can one-step reassign to a new technician.
        reassigned = dispatcher.actions.invoke(
            "RepairTicket.reassign",
            ticket_id="T-1",
            technician_name="赵师傅",
            reason="原师傅释放回池，改派赵师傅",
        )
        assert reassigned.status == "COMMITTED"
        assert reassigned.return_value == "WI-T-1-2"
        assert dispatcher.objects(DispatchWorkOrder).get("WI-T-1").status == "CANCELLED"
        assert dispatcher.objects(DispatchWorkOrder).get("WI-T-1-2").status == "OPEN"
        assert [c.command_id for c in organ.pending_commands] == ["WI-T-1", "WI-T-1-2"]

        # --- Path 2: Reassigned order -> start -> release -> re-start -> complete -> close ---
        tech.work_items.start("WI-T-1-2")
        assert dispatcher.objects(RepairTicket).get("T-1").status == "in_progress"

        tech.work_items.release("WI-T-1-2")
        assert dispatcher.objects(DispatchWorkOrder).get("WI-T-1-2").status == "OPEN"
        assert dispatcher.objects(RepairTicket).get("T-1").status == "dispatched"
        assert [c.command_id for c in organ.pending_commands] == ["WI-T-1", "WI-T-1-2"]

        tech.work_items.start("WI-T-1-2")
        assert dispatcher.objects(DispatchWorkOrder).get("WI-T-1-2").status == "IN_PROGRESS"
        assert dispatcher.objects(RepairTicket).get("T-1").status == "in_progress"

        tech.work_items.complete(
            "WI-T-1-2",
            resolution="重新认领后完成管道维修",
            result_payload={"technician_note": "重新认领后完成管道维修", "parts_replaced": "密封垫x1"},
        )
        assert dispatcher.objects(RepairTicket).get("T-1").status == "resolved"
        assert dispatcher.objects(RepairTicket).get("T-1").technician_note == "重新认领后完成管道维修"

        close = dispatcher.actions.invoke("RepairTicket.close", ticket_id="T-1")
        assert close.status == "COMMITTED"
        assert dispatcher.objects(RepairTicket).get("T-1").status == "closed"

        # --- Path 3: Start -> release -> dispatcher return_to_open ---
        dispatcher.actions.invoke(
            "create_repair_ticket",
            ticket_id="T-2",
            unit_id="A-101",
            description="走廊感应灯不亮",
            priority="normal",
        )
        dispatcher.actions.invoke(
            "RepairTicket.dispatch",
            ticket_id="T-2",
            technician_name="李师傅",
            work_item_id="WI-T-2",
        )
        tech.work_items.start("WI-T-2")
        assert dispatcher.objects(RepairTicket).get("T-2").status == "in_progress"

        tech.work_items.release("WI-T-2")
        assert dispatcher.objects(DispatchWorkOrder).get("WI-T-2").status == "OPEN"
        assert dispatcher.objects(RepairTicket).get("T-2").status == "dispatched"

        returned = dispatcher.actions.invoke(
            "RepairTicket.return_to_open",
            ticket_id="T-2",
            reason="外勤释放后暂缓维修，退回待派",
        )
        assert returned.status == "COMMITTED"
        t2 = dispatcher.objects(RepairTicket).get("T-2")
        assert t2.status == "open"
        assert t2.technician_name == ""
        assert dispatcher.objects(DispatchWorkOrder).get("WI-T-2").status == "CANCELLED"

        actions = _ledger_actions(runtime)
        assert ("DispatchWorkOrder.release", "COMMITTED") in actions
        assert ("RepairTicket.revert_after_release", "COMMITTED") in actions
    finally:
        runtime.close()


def test_reassign_same_technician_is_rejected_without_side_effects() -> None:
    runtime = build_runtime()
    try:
        dispatcher = _seed(runtime)
        tech = _technician(runtime)
        organ = runtime.get_binding("FieldTechnicianOrgan")

        dispatcher.actions.invoke(
            "RepairTicket.dispatch",
            ticket_id="T-1",
            technician_name="王师傅",
            work_item_id="WI-T-1",
        )
        assert [c.command_id for c in organ.pending_commands] == ["WI-T-1"]
        assert _dispatch_targets(runtime) == ["FieldTechnicianOrgan"]

        # Reassigning to the same technician (exact or whitespace-padded) is rejected cleanly.
        for same_name in ("王师傅", "  王师傅  "):
            assert _error_code(
                lambda name=same_name: dispatcher.actions.invoke(
                    "RepairTicket.reassign",
                    ticket_id="T-1",
                    technician_name=name,
                    reason="误选同一位师傅",
                )
            ) == "REASSIGN_SAME_TECHNICIAN"

        # Original ticket, open DispatchWorkOrder, and OrganAdapter inbox remain untouched.
        ticket = dispatcher.objects(RepairTicket).get("T-1")
        assert ticket.status == "dispatched"
        assert ticket.technician_name == "王师傅"
        orders = dispatcher.objects(DispatchWorkOrder).filter(ticket_id="T-1")
        assert {o.item_id: o.status for o in orders} == {"WI-T-1": "OPEN"}
        assert [c.command_id for c in organ.pending_commands] == ["WI-T-1"]
        assert _dispatch_targets(runtime) == ["FieldTechnicianOrgan"]

        # Same guard still holds after start -> release -> dispatched.
        tech.work_items.start("WI-T-1")
        tech.work_items.release("WI-T-1")
        assert dispatcher.objects(RepairTicket).get("T-1").status == "dispatched"
        assert _error_code(
            lambda: dispatcher.actions.invoke(
                "RepairTicket.reassign",
                ticket_id="T-1",
                technician_name="王师傅",
                reason="释放后仍误选原师傅",
            )
        ) == "REASSIGN_SAME_TECHNICIAN"
        assert dispatcher.objects(DispatchWorkOrder).get("WI-T-1").status == "OPEN"
        assert [c.command_id for c in organ.pending_commands] == ["WI-T-1"]
    finally:
        runtime.close()


# ---------------------------------------------------------------------------
# 5. The AI-FDE MCP acceptance loop, in order (no sync adapter in this ontology)
# ---------------------------------------------------------------------------
def test_fde_mcp_acceptance_loop_in_order() -> None:
    # (1) list_unbound_targets: every declared target is bound.
    unbound = fde_tools.list_unbound_targets(RUNTIME_MODULE)
    assert unbound["ready"] is True
    assert unbound["unbound_count"] == 0
    assert unbound["unbound"] == {"roles": [], "service_interfaces": [], "agent_interfaces": []}

    # (2) verify_wiring: role + organ bound, no service interface, trust boundary intact.
    wiring = fde_tools.verify_wiring(RUNTIME_MODULE)
    assert wiring["ok"] is True
    assert wiring["bound_roles"] == ["DispatcherRole"]
    assert wiring["bound_services"] == []
    assert wiring["bound_agents"] == ["FieldTechnicianOrgan"]
    assert wiring["public_services"] == []
    assert wiring["public_roles"] == []
    assert wiring["m0_persistence_compatible"] is True
    assert wiring["adapter_state_dir_supported"] is True
    assert all(check["passed"] for check in wiring["checks"])
    # Optional adapter_state_dir parameter is accepted cleanly.
    rt_with_state_dir = build_runtime(adapter_state_dir=Path("/tmp/oo-facility-noop"))
    rt_with_state_dir.close()

    # (3) verify_push_flow: Post-Commit WorkItem auto-push, zero polling, organ-only targets.
    steps = [
        ScenarioStep(
            role="DispatcherRole",
            action="register_asset_unit",
            params={"unit_code": "A-101", "building": "Tower A", "tenant_name": "瑞幸咖啡"},
        ),
        ScenarioStep(
            role="DispatcherRole",
            action="create_repair_ticket",
            params={
                "ticket_id": "T-PUSH-1",
                "unit_id": "A-101",
                "description": "MCP push flow ticket",
                "priority": "normal",
            },
        ),
        ScenarioStep(
            role="DispatcherRole",
            action="RepairTicket.update_ticket",
            params={"ticket_id": "T-PUSH-1", "priority": "urgent"},
        ),
        ScenarioStep(
            role="DispatcherRole",
            action="RepairTicket.dispatch",
            params={
                "ticket_id": "T-PUSH-1",
                "technician_name": "王师傅",
                "work_item_id": "WI-PUSH-1",
            },
        ),
    ]
    push = fde_tools.verify_push_flow(RUNTIME_MODULE, steps=steps)
    assert push["all_steps_ok"] is True
    assert push["clock_fired"] == []
    targets = [entry["to_target"] for entry in push["dispatch_log"]]
    assert targets == ["FieldTechnicianOrgan"]
    assert all(target == "FieldTechnicianOrgan" for target in targets)
    # Zero polling: the organ push is recorded during the dispatch step itself.
    assert len(push["dispatch_log"]) == 1
    delivered = push["dispatched_work_items"]
    assert len(delivered) == 1
    assert delivered[0]["item_id"] == "WI-PUSH-1"
    assert delivered[0]["to_target"] == "FieldTechnicianOrgan"
    assert delivered[0]["operation"] == "receive_dispatch"
    assert delivered[0]["status"] == "OPEN"

    # (4) inspect_ledger: append-only governed audit trail, every step COMMITTED.
    ledger = fde_tools.inspect_ledger(
        RUNTIME_MODULE,
        steps=[
            ScenarioStep(
                role="DispatcherRole",
                action="register_asset_unit",
                params={"unit_code": "A-777", "building": "Tower C", "tenant_name": "测试租户"},
            ),
            ScenarioStep(
                role="DispatcherRole",
                action="create_repair_ticket",
                params={
                    "ticket_id": "T-LEDGER-1",
                    "unit_id": "A-777",
                    "description": "结单审计样例",
                },
            ),
        ],
        limit=50,
    )
    assert all(step["ok"] for step in ledger["step_outcomes"])
    assert ledger["count"] >= 2
    action_names = [entry["action_name"] for entry in ledger["entries"]]
    assert "register_asset_unit" in action_names
    assert "create_repair_ticket" in action_names
    assert all(entry["status"] == "COMMITTED" for entry in ledger["entries"])
