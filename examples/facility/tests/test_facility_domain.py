"""Deterministic regression tests for the pure-PIM facility repair domain.

The module under test (``examples.facility.domain.facility_domain``) stays pure PIM: it imports
only ``openontology`` and the standard library. This test file alone assembles an in-memory
``OntologyRuntime`` to prove the governed lifecycle, WorkItem mirroring and guard codes.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest

from examples.facility.domain.facility_domain import (
    AssetUnit,
    DispatcherRole,
    DispatchWorkOrder,
    FacilityMetricsService,
    RepairTicket,
    facility,
)
from openontology import Actor, InvariantError, PermissionDeniedError
from openontology.runtime import OntologyRuntime


def _runtime() -> OntologyRuntime:
    return OntologyRuntime(facility, db_url="sqlite:///:memory:", auto_dispatch=False)


def _seeded():
    runtime = _runtime()
    dispatcher = runtime.osdk(Actor(actor_id="u:dispatcher", role="DispatcherRole"))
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
    return runtime, dispatcher


def _error_code(fn) -> str:
    with pytest.raises(InvariantError) as exc:
        fn()
    return exc.value.code


def test_facility_pim_2x2_shape_and_contracts() -> None:
    assert set(facility.entities) == {
        "WorkItem",
        "AssetUnit",
        "RepairTicket",
        "DispatchWorkOrder",
    }
    assert RepairTicket.__oo_transitions__["dispatched"] == ("open", "in_progress", "resolved", "cancelled")
    assert RepairTicket.__oo_transitions__["in_progress"] == ("open", "dispatched", "resolved", "cancelled")
    assert RepairTicket.__oo_transitions__["resolved"] == ("closed",)
    assert AssetUnit.__oo_fields__["tenant_name"].description == "租户/管理部门"
    assert DispatchWorkOrder.__oo_parent_entity__ is not None
    assert DispatchWorkOrder.__oo_parent_entity__.__name__ == "WorkItem"

    role = facility.roles["DispatcherRole"]
    assert role.can_delegate_to == ("FieldTechnicianOrgan",)
    assert "RepairTicket.dispatch" in role.allowed_actions
    assert "RepairTicket.reassign" in role.allowed_actions
    assert "RepairTicket.return_to_open" in role.allowed_actions
    assert "RepairTicket.close" in role.allowed_actions
    assert "RepairTicket.cancel" in role.allowed_actions
    # Main progression actions appear before update_ticket on both RepairTicket and DispatcherRole.
    allowed_order = list(role.allowed_actions)
    for primary in ("RepairTicket.dispatch", "RepairTicket.reassign", "RepairTicket.close"):
        assert allowed_order.index(primary) < allowed_order.index("RepairTicket.update_ticket")
    ticket_actions = [
        name for name in facility.actions if name.startswith("RepairTicket.")
    ]
    for primary in ("RepairTicket.dispatch", "RepairTicket.reassign", "RepairTicket.close"):
        assert ticket_actions.index(primary) < ticket_actions.index("RepairTicket.update_ticket")
    assert "RepairTicket.start_repair" not in role.allowed_actions
    assert "RepairTicket.revert_after_rejection" not in role.allowed_actions
    assert "RepairTicket.revert_after_release" not in role.allowed_actions
    assert "RepairTicket.resolve" not in role.allowed_actions
    assert "WorkItem.start" not in role.allowed_actions
    assert "WorkItem.complete" not in role.allowed_actions
    assert "WorkItem.cancel" in role.allowed_actions

    start_spec = facility.actions["RepairTicket.start_repair"]
    revert_spec = facility.actions["RepairTicket.revert_after_rejection"]
    release_revert_spec = facility.actions["RepairTicket.revert_after_release"]
    resolve_spec = facility.actions["RepairTicket.resolve"]
    assert start_spec.roles == ("system",)
    assert revert_spec.roles == ("system",)
    assert release_revert_spec.roles == ("system",)
    assert resolve_spec.roles == ("system",)

    organ = facility.agent_interfaces["FieldTechnicianOrgan"]
    assert organ.trust == "organ"
    assert organ.to_agent_card()["ontologyAware"] is False

    # No outbound external service contract remains on the boundary.
    assert facility.service_interfaces == {}

    create_spec = facility.actions["create_repair_ticket"]
    assert set(create_spec.params_model.model_fields) == {
        "ticket_id",
        "unit_id",
        "description",
        "priority",
    }


def test_facility_lifecycle_closes_ticket_and_mirrors_work_items() -> None:
    runtime, dispatcher = _seeded()
    tech = runtime.osdk(Actor(actor_id="organ:tech", role="FieldTechnicianOrgan"))
    system = runtime.osdk(Actor(actor_id="system:receipt-relay", role="system"))

    dispatcher.actions.invoke(
        "RepairTicket.update_ticket",
        ticket_id="T-1",
        priority="urgent",
        description="下水管爆裂，积水蔓延",
    )
    dispatcher.actions.invoke(
        "RepairTicket.dispatch",
        ticket_id="T-1",
        technician_name="王师傅",
        work_item_id="WI-T-1",
    )
    # Ontology-unaware external technician operates strictly on the A2A DispatchWorkOrder
    tech.work_items.start("WI-T-1")
    system.actions.invoke(
        "RepairTicket.start_repair",
        ticket_id="T-1",
        arrival_note="已到场，关闭总阀",
    )
    tech.work_items.complete(
        "WI-T-1",
        resolution="更换 PPR 三通接头，打压无渗漏",
        result_payload={"technician_note": "更换 PPR 三通接头，打压无渗漏", "parts_replaced": "PPR三通x1"},
    )
    # Reply routes strictly back to internal DispatcherRole, and system relays receipt to RepairTicket
    replies = dispatcher.work_items.replies()
    assert [r.item_id for r in replies] == ["WI-T-1"]
    system.actions.invoke(
        "RepairTicket.resolve",
        ticket_id="T-1",
    )
    dispatcher.actions.invoke(
        "RepairTicket.close",
        ticket_id="T-1",
    )

    ticket = dispatcher.objects(RepairTicket).get("T-1")
    assert ticket.status == "closed"
    assert ticket.priority == "urgent"
    assert ticket.technician_name == "王师傅"
    assert "打压无渗漏" in ticket.technician_note

    order = dispatcher.work_items.get("WI-T-1")
    assert order.status == "COMPLETED"
    assert "打压无渗漏" in order.resolution
    assert order.to_target == "FieldTechnicianOrgan"
    assert order.operation == "receive_dispatch"

    # The dispatch order is the only cross-boundary signal emitted by the lifecycle:
    # none of the former sync-side WorkItems is ever created.
    for stale_id in ("SYNC-UPD", "SYNC-DISP", "SYNC-START", "SYNC-RES", "SYNC-CLO"):
        assert dispatcher.work_items.get(stale_id) is None

    assert len(runtime.ledger(limit=50)) == 9


def test_facility_dispatch_marks_urgent_summary() -> None:
    _runtime_unused, dispatcher = _seeded()
    dispatcher.actions.invoke(
        "RepairTicket.update_ticket",
        ticket_id="T-1",
        priority="urgent",
    )
    dispatcher.actions.invoke(
        "RepairTicket.dispatch",
        ticket_id="T-1",
        technician_name="王师傅",
    )

    order = dispatcher.work_items.get("WI-T-1")
    assert order.to_target == "FieldTechnicianOrgan"
    assert order.operation == "receive_dispatch"
    assert order.summary.startswith("【紧急】")
    assert order.payload["ticket_id"] == "T-1"
    assert order.payload["priority"] == "urgent"


def test_facility_cancel_cancels_open_dispatch_order() -> None:
    _runtime_unused, dispatcher = _seeded()
    dispatcher.actions.invoke(
        "RepairTicket.dispatch",
        ticket_id="T-1",
        technician_name="李师傅",
        work_item_id="WI-T-1",
    )
    dispatcher.actions.invoke(
        "RepairTicket.cancel",
        ticket_id="T-1",
        reason="租户自行处理，撤回报修",
    )

    ticket = dispatcher.objects(RepairTicket).get("T-1")
    assert ticket.status == "cancelled"
    assert ticket.cancel_reason == "租户自行处理，撤回报修"
    order = dispatcher.work_items.get("WI-T-1")
    assert order.status == "CANCELLED"
    assert "工单取消" in order.resolution


def test_facility_guards_reject_illegal_writes() -> None:
    runtime, dispatcher = _seeded()
    system = runtime.osdk(Actor(actor_id="system:receipt-relay", role="system"))

    # DispatcherRole cannot manually invoke start_repair or resolve.
    with pytest.raises(PermissionDeniedError):
        dispatcher.actions.invoke("RepairTicket.start_repair", ticket_id="T-1")
    with pytest.raises(PermissionDeniedError):
        dispatcher.actions.invoke(
            "RepairTicket.resolve", ticket_id="T-1", technician_note="x"
        )

    assert _error_code(
        lambda: system.actions.invoke(
            "RepairTicket.resolve", ticket_id="T-1", technician_note="x"
        )
    ) == "TICKET_NOT_IN_PROGRESS"
    assert _error_code(
        lambda: dispatcher.actions.invoke("RepairTicket.close", ticket_id="T-1")
    ) == "TICKET_NOT_RESOLVED"
    assert _error_code(
        lambda: dispatcher.actions.invoke(
            "RepairTicket.update_ticket", ticket_id="T-1", priority="high"
        )
    ) == "INVALID_TICKET_PRIORITY"
    assert _error_code(
        lambda: dispatcher.actions.invoke(
            "RepairTicket.update_ticket", ticket_id="T-1"
        )
    ) == "TICKET_UPDATE_EMPTY"
    assert _error_code(
        lambda: dispatcher.actions.invoke(
            "RepairTicket.dispatch", ticket_id="T-1", technician_name="   "
        )
    ) == "TECHNICIAN_REQUIRED"


def test_facility_receipt_gating_blocks_premature_start_and_resolve() -> None:
    runtime, dispatcher = _seeded()
    system = runtime.osdk(Actor(actor_id="system:receipt-relay", role="system"))

    dispatcher.actions.invoke(
        "RepairTicket.dispatch",
        ticket_id="T-1",
        technician_name="张三",
        work_item_id="WI-T-1",
    )
    # No IN_PROGRESS receipt yet -> blocked even for system role.
    assert _error_code(
        lambda: system.actions.invoke("RepairTicket.start_repair", ticket_id="T-1")
    ) == "DISPATCH_START_RECEIPT_REQUIRED"
    # No COMPLETED receipt yet -> blocked even for system role with non-empty note.
    assert _error_code(
        lambda: system.actions.invoke(
            "RepairTicket.resolve", ticket_id="T-1", technician_note="虚报完工"
        )
    ) == "DISPATCH_COMPLETION_RECEIPT_REQUIRED"
    assert dispatcher.objects(RepairTicket).get("T-1").status == "dispatched"


def test_facility_dispatch_rejects_duplicate_work_item_id() -> None:
    _runtime_unused, dispatcher = _seeded()
    dispatcher.actions.invoke(
        "RepairTicket.dispatch",
        ticket_id="T-1",
        technician_name="王师傅",
        work_item_id="WI-DUP",
    )
    dispatcher.actions.invoke(
        "create_repair_ticket",
        ticket_id="T-2",
        unit_id="A-101",
        description="展厅空调不制冷",
    )
    assert _error_code(
        lambda: dispatcher.actions.invoke(
            "RepairTicket.dispatch",
            ticket_id="T-2",
            technician_name="赵师傅",
            work_item_id="WI-DUP",
        )
    ) == "WORK_ITEM_ALREADY_EXISTS"
    ticket = dispatcher.objects(RepairTicket).get("T-2")
    assert ticket.status == "open"


def test_facility_return_to_open_and_redispatch_avoids_work_item_collision() -> None:
    runtime, dispatcher = _seeded()
    tech = runtime.osdk(Actor(actor_id="organ:tech", role="FieldTechnicianOrgan"))
    system = runtime.osdk(Actor(actor_id="system:receipt-relay", role="system"))

    first_res = dispatcher.actions.invoke(
        "RepairTicket.dispatch",
        ticket_id="T-1",
        technician_name="李师傅",
    )
    first_wi = first_res.return_value
    assert first_wi == "WI-T-1"

    dispatcher.actions.invoke(
        "RepairTicket.return_to_open",
        ticket_id="T-1",
        reason="外勤拒单，改派其他师傅",
    )
    ticket = dispatcher.objects(RepairTicket).get("T-1")
    assert ticket.status == "open"
    assert ticket.technician_name == ""

    old_order = dispatcher.work_items.get(first_wi)
    assert old_order.status == "CANCELLED"
    assert "退回待派" in old_order.resolution

    second_res = dispatcher.actions.invoke(
        "RepairTicket.dispatch",
        ticket_id="T-1",
        technician_name="王强",
    )
    second_wi = second_res.return_value
    assert second_wi == "WI-T-1-2"

    tech.work_items.start(second_wi)
    system.actions.invoke(
        "RepairTicket.start_repair",
        ticket_id="T-1",
        arrival_note="王强已到场",
    )
    tech.work_items.complete(
        second_wi,
        resolution="更换止回阀，试水正常",
        result_payload={"technician_note": "更换止回阀，试水正常", "parts_replaced": "止回阀x1"},
    )
    system.actions.invoke(
        "RepairTicket.resolve",
        ticket_id="T-1",
        technician_note="更换止回阀，试水正常",
    )
    dispatcher.actions.invoke("RepairTicket.close", ticket_id="T-1")

    ticket = dispatcher.objects(RepairTicket).get("T-1")
    assert ticket.status == "closed"
    assert ticket.technician_name == "王强"
    assert "更换止回阀" in ticket.technician_note

    new_order = dispatcher.work_items.get(second_wi)
    assert new_order.status == "COMPLETED"
    assert new_order.technician_name == "王强"
    # Old cancelled order stays untouched.
    assert dispatcher.work_items.get(first_wi).status == "CANCELLED"


def test_facility_return_to_open_and_direct_redispatch_guards() -> None:
    _runtime_unused, dispatcher = _seeded()

    # Cannot return to open when ticket is still open.
    assert _error_code(
        lambda: dispatcher.actions.invoke(
            "RepairTicket.return_to_open", ticket_id="T-1", reason="测试"
        )
    ) == "TICKET_NOT_DISPATCHED"

    dispatcher.actions.invoke(
        "RepairTicket.dispatch",
        ticket_id="T-1",
        technician_name="李师傅",
    )

    # Cannot dispatch directly while still dispatched.
    assert _error_code(
        lambda: dispatcher.actions.invoke(
            "RepairTicket.dispatch", ticket_id="T-1", technician_name="王强"
        )
    ) == "TICKET_NOT_DISPATCHABLE"

    # Cannot return to open with blank reason.
    assert _error_code(
        lambda: dispatcher.actions.invoke(
            "RepairTicket.return_to_open", ticket_id="T-1", reason="   "
        )
    ) == "RETURN_REASON_REQUIRED"

    ticket = dispatcher.objects(RepairTicket).get("T-1")
    assert ticket.status == "dispatched"
    assert ticket.technician_name == "李师傅"


def test_facility_asset_unit_is_registered_once() -> None:
    _runtime_unused, dispatcher = _seeded()
    unit = dispatcher.objects(AssetUnit).get("A-101")
    assert unit.building == "Tower A"
    assert unit.tenant_name == "瑞幸咖啡"
    assert _error_code(
        lambda: dispatcher.actions.invoke(
            "register_asset_unit",
            unit_code="A-101",
            building="Tower A",
            tenant_name="重复",
        )
    ) == "UNIT_ALREADY_EXISTS"


def test_facility_resolve_directly_from_dispatched_after_mailbox_complete() -> None:
    runtime, dispatcher = _seeded()
    tech = runtime.osdk(Actor(actor_id="organ:tech", role="FieldTechnicianOrgan"))
    system = runtime.osdk(Actor(actor_id="system:receipt-relay", role="system"))

    dispatcher.actions.invoke(
        "RepairTicket.dispatch",
        ticket_id="T-1",
        technician_name="张三",
        work_item_id="WI-T-1",
    )
    # Technician skips arrival/start and submits completion receipt directly from mailbox.
    tech.work_items.complete(
        "WI-T-1",
        resolution="已直接修好",
        result_payload={"technician_note": "更换密封圈", "parts_replaced": "密封圈x1"},
    )
    assert dispatcher.objects(RepairTicket).get("T-1").status == "dispatched"
    assert dispatcher.work_items.get("WI-T-1").status == "COMPLETED"

    # System relay resolves directly from dispatched using the receipt's technician_note.
    system.actions.invoke(
        "RepairTicket.resolve",
        ticket_id="T-1",
    )
    ticket = dispatcher.objects(RepairTicket).get("T-1")
    assert ticket.status == "resolved"
    assert ticket.technician_note == "更换密封圈"

    dispatcher.actions.invoke("RepairTicket.close", ticket_id="T-1")
    assert dispatcher.objects(RepairTicket).get("T-1").status == "closed"
    assert dispatcher.work_items.get("WI-T-1").status == "COMPLETED"


def test_facility_in_progress_order_blocks_return_to_open_and_reassign() -> None:
    runtime, dispatcher = _seeded()
    tech = runtime.osdk(Actor(actor_id="organ:tech", role="FieldTechnicianOrgan"))

    first_wi = dispatcher.actions.invoke(
        "RepairTicket.dispatch",
        ticket_id="T-1",
        technician_name="李师傅",
    ).return_value
    assert first_wi == "WI-T-1"

    # Technician starts repair on the terminal (even before system relays start_repair).
    tech.work_items.start(first_wi)

    with pytest.raises(InvariantError) as ret_exc:
        dispatcher.actions.invoke(
            "RepairTicket.return_to_open",
            ticket_id="T-1",
            reason="想退回改派",
        )
    assert ret_exc.value.code == "TICKET_REPAIR_IN_PROGRESS"
    assert "外勤维修工已到场开工" in str(ret_exc.value)

    with pytest.raises(InvariantError) as reassign_exc:
        dispatcher.actions.invoke(
            "RepairTicket.reassign",
            ticket_id="T-1",
            technician_name="王师傅",
            reason="想直接改派",
        )
    assert reassign_exc.value.code == "TICKET_REPAIR_IN_PROGRESS"
    assert "外勤维修工已到场开工" in str(reassign_exc.value)

    # Ticket and work item remain untouched.
    ticket = dispatcher.objects(RepairTicket).get("T-1")
    assert ticket.status == "dispatched"
    assert ticket.technician_name == "李师傅"
    assert dispatcher.work_items.get(first_wi).status == "IN_PROGRESS"


def test_facility_reassign_replaces_pending_or_rejected_order_without_collision() -> None:
    runtime, dispatcher = _seeded()
    tech = runtime.osdk(Actor(actor_id="organ:tech", role="FieldTechnicianOrgan"))
    system = runtime.osdk(Actor(actor_id="system:receipt-relay", role="system"))

    # Cannot reassign before dispatch.
    assert _error_code(
        lambda: dispatcher.actions.invoke(
            "RepairTicket.reassign",
            ticket_id="T-1",
            technician_name="赵师傅",
            reason="测试",
        )
    ) == "TICKET_NOT_DISPATCHED"

    first_wi = dispatcher.actions.invoke(
        "RepairTicket.dispatch",
        ticket_id="T-1",
        technician_name="李师傅",
    ).return_value
    assert first_wi == "WI-T-1"

    assert _error_code(
        lambda: dispatcher.actions.invoke(
            "RepairTicket.reassign",
            ticket_id="T-1",
            technician_name="  ",
            reason="改派",
        )
    ) == "TECHNICIAN_REQUIRED"
    assert _error_code(
        lambda: dispatcher.actions.invoke(
            "RepairTicket.reassign",
            ticket_id="T-1",
            technician_name="赵师傅",
            reason="   ",
        )
    ) == "REASSIGN_REASON_REQUIRED"

    # Upgrade priority to urgent, then one-step reassign while pending (OPEN).
    dispatcher.actions.invoke(
        "RepairTicket.update_ticket",
        ticket_id="T-1",
        priority="urgent",
    )
    second_wi = dispatcher.actions.invoke(
        "RepairTicket.reassign",
        ticket_id="T-1",
        technician_name="赵师傅",
        reason="李师傅临时请假",
    ).return_value
    assert second_wi == "WI-T-1-2"

    ticket = dispatcher.objects(RepairTicket).get("T-1")
    assert ticket.status == "dispatched"
    assert ticket.technician_name == "赵师傅"
    first_order = dispatcher.work_items.get(first_wi)
    assert first_order.status == "CANCELLED"
    assert "改派他人：李师傅临时请假" in first_order.resolution
    second_order = dispatcher.work_items.get(second_wi)
    assert second_order.status == "OPEN"
    assert second_order.technician_name == "赵师傅"
    assert second_order.summary.startswith("【紧急】")

    # Technician rejects second_wi; dispatcher one-step reassigns without return_to_open.
    tech.work_items.reject(second_wi, reason="缺少专用配件")
    third_wi = dispatcher.actions.invoke(
        "RepairTicket.reassign",
        ticket_id="T-1",
        technician_name="王强",
        reason="改派备有配件的师傅",
    ).return_value
    assert third_wi == "WI-T-1-3"

    # Historical orders remain preserved and distinct.
    assert dispatcher.work_items.get(first_wi).status == "CANCELLED"
    assert dispatcher.work_items.get(second_wi).status == "REJECTED"
    third_order = dispatcher.work_items.get(third_wi)
    assert third_order.status == "OPEN"
    assert third_order.technician_name == "王强"

    tech.work_items.start(third_wi)
    system.actions.invoke("RepairTicket.start_repair", ticket_id="T-1")
    tech.work_items.complete(
        third_wi,
        resolution="更换阀门并试水通过",
        result_payload={"technician_note": "更换阀门并试水通过", "parts_replaced": "阀门x1"},
    )
    system.actions.invoke("RepairTicket.resolve", ticket_id="T-1")
    dispatcher.actions.invoke("RepairTicket.close", ticket_id="T-1")

    assert dispatcher.objects(RepairTicket).get("T-1").status == "closed"
    assert dispatcher.objects(RepairTicket).get("T-1").technician_name == "王强"


def test_facility_reject_after_start_reverts_and_reassigns_end_to_end() -> None:
    runtime, dispatcher = _seeded()
    tech = runtime.osdk(Actor(actor_id="organ:tech", role="FieldTechnicianOrgan"))
    system = runtime.osdk(Actor(actor_id="system:receipt-relay", role="system"))

    first_wi = dispatcher.actions.invoke(
        "RepairTicket.dispatch",
        ticket_id="T-1",
        technician_name="李师傅",
    ).return_value
    tech.work_items.start(first_wi)
    system.actions.invoke(
        "RepairTicket.start_repair",
        ticket_id="T-1",
        arrival_note="李师傅已到场检查",
    )
    assert dispatcher.objects(RepairTicket).get("T-1").status == "in_progress"

    # DispatcherRole cannot invoke system-only revert_after_rejection.
    with pytest.raises(PermissionDeniedError):
        dispatcher.actions.invoke(
            "RepairTicket.revert_after_rejection",
            ticket_id="T-1",
            reason="无权限",
        )

    # While technician is still IN_PROGRESS, system cannot revert yet.
    assert _error_code(
        lambda: system.actions.invoke(
            "RepairTicket.revert_after_rejection",
            ticket_id="T-1",
            reason="尚未拒单",
        )
    ) == "TICKET_REPAIR_IN_PROGRESS"

    # Technician rejects after starting repair -> allowed by updated invariant, no deadlock.
    tech.work_items.reject(first_wi, reason="现场需要高空作业证，无法独立处理")
    assert dispatcher.work_items.get(first_wi).status == "REJECTED"

    # Without an OPEN order, revert_after_release is rejected with DISPATCH_OPEN_ORDER_REQUIRED.
    assert _error_code(
        lambda: system.actions.invoke(
            "RepairTicket.revert_after_release",
            ticket_id="T-1",
        )
    ) == "DISPATCH_OPEN_ORDER_REQUIRED"

    # System reverts ticket from in_progress -> open and clears technician_name (history stays in DispatchWorkOrder).
    system.actions.invoke(
        "RepairTicket.revert_after_rejection",
        ticket_id="T-1",
        reason="外勤开工后拒单退回",
    )
    ticket = dispatcher.objects(RepairTicket).get("T-1")
    assert ticket.status == "open"
    assert ticket.technician_name == ""

    # Calling revert_after_rejection again on an open ticket is rejected.
    assert _error_code(
        lambda: system.actions.invoke(
            "RepairTicket.revert_after_rejection",
            ticket_id="T-1",
            reason="重复回退",
        )
    ) == "TICKET_NOT_REVERTABLE"

    # Dispatcher directly dispatches to a certified technician (no reassign/return needed).
    second_wi = dispatcher.actions.invoke(
        "RepairTicket.dispatch",
        ticket_id="T-1",
        technician_name="周师傅",
    ).return_value
    assert second_wi == "WI-T-1-2"
    assert dispatcher.work_items.get(first_wi).status == "REJECTED"

    # While second_wi is OPEN (active), historical REJECTED first_wi cannot trigger revert_after_rejection.
    assert _error_code(
        lambda: system.actions.invoke(
            "RepairTicket.revert_after_rejection",
            ticket_id="T-1",
            reason="历史拒单误回退",
        )
    ) == "DISPATCH_ORDER_STILL_OPEN"

    tech.work_items.start(second_wi)
    system.actions.invoke("RepairTicket.start_repair", ticket_id="T-1")

    # Also verify DISPATCH_REJECTION_RECEIPT_REQUIRED on a fresh ticket with COMPLETED only.
    dispatcher.actions.invoke(
        "create_repair_ticket",
        ticket_id="T-2",
        unit_id="A-101",
        description="照明开关接触不良",
    )
    t2_wi = dispatcher.actions.invoke(
        "RepairTicket.dispatch",
        ticket_id="T-2",
        technician_name="孙师傅",
    ).return_value
    tech.work_items.start(t2_wi)
    system.actions.invoke("RepairTicket.start_repair", ticket_id="T-2")
    tech.work_items.complete(
        t2_wi,
        resolution="已紧固开关接线",
        result_payload={"technician_note": "已紧固开关接线", "parts_replaced": ""},
    )
    assert _error_code(
        lambda: system.actions.invoke(
            "RepairTicket.revert_after_rejection",
            ticket_id="T-2",
            reason="无拒单回执",
        )
    ) == "DISPATCH_REJECTION_RECEIPT_REQUIRED"

    # Complete T-1 end-to-end.
    tech.work_items.complete(
        second_wi,
        resolution="高空检修并更换灯具镇流器",
        result_payload={"technician_note": "高空检修并更换灯具镇流器", "parts_replaced": "镇流器x1"},
    )
    system.actions.invoke("RepairTicket.resolve", ticket_id="T-1")
    dispatcher.actions.invoke("RepairTicket.close", ticket_id="T-1")
    assert dispatcher.objects(RepairTicket).get("T-1").status == "closed"
    assert dispatcher.objects(RepairTicket).get("T-1").technician_name == "周师傅"


def test_facility_release_after_start_reverts_to_dispatched_safely() -> None:
    runtime, dispatcher = _seeded()
    tech = runtime.osdk(Actor(actor_id="organ:tech", role="FieldTechnicianOrgan"))
    system = runtime.osdk(Actor(actor_id="system:receipt-relay", role="system"))

    first_wi = dispatcher.actions.invoke(
        "RepairTicket.dispatch",
        ticket_id="T-1",
        technician_name="李师傅",
    ).return_value
    tech.work_items.start(first_wi)
    system.actions.invoke(
        "RepairTicket.start_repair",
        ticket_id="T-1",
        arrival_note="李师傅已到场",
    )
    assert dispatcher.objects(RepairTicket).get("T-1").status == "in_progress"

    # DispatcherRole cannot invoke system-only revert_after_release.
    with pytest.raises(PermissionDeniedError):
        dispatcher.actions.invoke("RepairTicket.revert_after_release", ticket_id="T-1")

    # While an IN_PROGRESS dispatch order exists, revert_after_release is blocked.
    assert _error_code(
        lambda: system.actions.invoke("RepairTicket.revert_after_release", ticket_id="T-1")
    ) == "TICKET_REPAIR_IN_PROGRESS"

    # Technician releases claimed order back to OPEN -> allowed by invariant (no deadlock).
    tech.work_items.release(first_wi)
    assert dispatcher.work_items.get(first_wi).status == "OPEN"

    # System smoothly reverts ticket from in_progress -> dispatched.
    system.actions.invoke("RepairTicket.revert_after_release", ticket_id="T-1")
    ticket = dispatcher.objects(RepairTicket).get("T-1")
    assert ticket.status == "dispatched"
    assert ticket.technician_name == "李师傅"

    # Calling revert_after_release outside in_progress is blocked.
    assert _error_code(
        lambda: system.actions.invoke("RepairTicket.revert_after_release", ticket_id="T-1")
    ) == "TICKET_NOT_IN_PROGRESS"

    # Anti-bypass guard stays strict: OPEN order alone cannot advance to in_progress.
    assert _error_code(
        lambda: system.actions.invoke("RepairTicket.start_repair", ticket_id="T-1")
    ) == "DISPATCH_START_RECEIPT_REQUIRED"
    assert dispatcher.objects(RepairTicket).get("T-1").status == "dispatched"

    # Dispatcher can now reassign or technician can reclaim and finish normally.
    second_wi = dispatcher.actions.invoke(
        "RepairTicket.reassign",
        ticket_id="T-1",
        technician_name="陈师傅",
        reason="李师傅释放任务回池，改派陈师傅接手",
    ).return_value
    assert second_wi == "WI-T-1-2"
    assert dispatcher.work_items.get(first_wi).status == "CANCELLED"

    tech.work_items.start(second_wi)
    system.actions.invoke("RepairTicket.start_repair", ticket_id="T-1")
    tech.work_items.complete(
        second_wi,
        resolution="已修好下水管接口",
        result_payload={"technician_note": "已修好下水管接口", "parts_replaced": "密封垫x1"},
    )
    system.actions.invoke("RepairTicket.resolve", ticket_id="T-1")
    dispatcher.actions.invoke("RepairTicket.close", ticket_id="T-1")
    assert dispatcher.objects(RepairTicket).get("T-1").status == "closed"
    assert dispatcher.objects(RepairTicket).get("T-1").technician_name == "陈师傅"


def test_facility_reassign_rejects_same_technician() -> None:
    _runtime_unused, dispatcher = _seeded()
    first_wi = dispatcher.actions.invoke(
        "RepairTicket.dispatch",
        ticket_id="T-1",
        technician_name="李师傅",
    ).return_value
    assert first_wi == "WI-T-1"

    with pytest.raises(InvariantError) as exc:
        dispatcher.actions.invoke(
            "RepairTicket.reassign",
            ticket_id="T-1",
            technician_name=" 李师傅 ",
            reason="不小心填了同一人",
        )
    assert exc.value.code == "REASSIGN_SAME_TECHNICIAN"
    assert "当前工单已指派给「李师傅」" in str(exc.value)

    # Original order and ticket remain intact; no duplicate order created.
    ticket = dispatcher.objects(RepairTicket).get("T-1")
    assert ticket.status == "dispatched"
    assert ticket.technician_name == "李师傅"
    assert dispatcher.work_items.get(first_wi).status == "OPEN"
    assert dispatcher.work_items.get("WI-T-1-2") is None


def test_facility_localization_labels_sop_and_chinese_errors() -> None:
    expected_state_labels = {
        "open": "待处理",
        "dispatched": "已派单",
        "in_progress": "处理中",
        "resolved": "已完工待验收",
        "closed": "已关单",
        "cancelled": "已取消",
    }
    assert RepairTicket.__state_labels__ == expected_state_labels
    for state_key, state_label in expected_state_labels.items():
        assert RepairTicket.__oo_state_labels__.get(state_key) == state_label
    assert AssetUnit.__oo_fields__["unit_type"].choice_labels == {
        "shop": "商铺",
        "equipment": "设备",
    }
    expected_priority_labels = {"low": "低", "normal": "普通", "urgent": "紧急"}
    assert RepairTicket.__oo_fields__["priority"].choice_labels == expected_priority_labels
    assert DispatchWorkOrder.__oo_fields__["priority"].choice_labels == expected_priority_labels

    # SOP text and trigger must be pure frontline Chinese business prose.
    sop_doc = DispatcherRole.triage_and_dispatch.__doc__ or ""
    role_spec = facility.roles["DispatcherRole"]
    sop_specs = list(role_spec.sops)
    assert sop_specs
    combined_sop = sop_doc + "\n" + "\n".join(
        f"{spec.trigger}\n{spec.instructions}" for spec in sop_specs
    )
    for forbidden in (
        "AssetUnit",
        "create_repair_ticket",
        "DispatchWorkOrder",
        "WorkItem",
        "RepairTicket",
        "FieldTechnicianOrgan",
        "return_to_open",
        "cancel(",
        "low",
        "normal",
        "urgent",
        "IN_PROGRESS",
        "COMPLETED",
        "REJECTED",
        "timeout",
    ):
        assert forbidden not in combined_sop, f"SOP leaked technical token: {forbidden}"
    assert not re.search(r"[A-Za-z]", combined_sop), f"SOP contains Latin letters: {combined_sop}"

    # Domain-defined action descriptions must be pure Chinese without raw state/code jargon.
    for action_name, spec in facility.actions.items():
        if action_name.startswith(("WorkItem.", "DispatchWorkOrder.")):
            continue
        desc = spec.description or ""
        assert desc.strip(), f"{action_name} missing description"
        for forbidden in (
            "->",
            "WorkItem",
            "FieldTechnicianOrgan",
            "IN_PROGRESS",
            "COMPLETED",
            "open",
            "dispatched",
            "in_progress",
            "resolved",
            "closed",
            "cancelled",
        ):
            assert forbidden not in desc, f"Action {action_name} description leaked {forbidden}: {desc}"

    # Representative InvariantError messages are written in natural Chinese.
    _runtime_unused, dispatcher = _seeded()
    with pytest.raises(InvariantError) as prio_exc:
        dispatcher.actions.invoke("RepairTicket.update_ticket", ticket_id="T-1", priority="high")
    assert prio_exc.value.code == "INVALID_TICKET_PRIORITY"
    assert "低、普通或紧急" in str(prio_exc.value)
    assert "Invalid priority" not in str(prio_exc.value)

    with pytest.raises(InvariantError) as close_exc:
        dispatcher.actions.invoke("RepairTicket.close", ticket_id="T-1")
    assert close_exc.value.code == "TICKET_NOT_RESOLVED"
    assert "待处理" in str(close_exc.value)
    assert "Ticket " not in str(close_exc.value)

    # High-frequency dispatcher actions have concise 2-4 char leading Chinese verbs before '：'.
    expected_prefixes = {
        "register_asset_unit": "登记单元：",
        "create_repair_ticket": "新建报修：",
        "RepairTicket.dispatch": "派单：",
        "RepairTicket.reassign": "改派：",
        "RepairTicket.update_ticket": "修改报修：",
        "RepairTicket.return_to_open": "退回待派：",
        "RepairTicket.close": "验收关单：",
        "RepairTicket.cancel": "取消报修：",
    }
    for action_name, prefix in expected_prefixes.items():
        desc = facility.actions[action_name].description
        assert desc.startswith(prefix), f"{action_name} description should start with {prefix!r}: {desc!r}"


def test_facility_pre_start_rejection_reverts_to_open_and_redispatches() -> None:
    runtime, dispatcher = _seeded()
    tech = runtime.osdk(Actor(actor_id="organ:tech", role="FieldTechnicianOrgan"))
    system = runtime.osdk(Actor(actor_id="system:receipt-relay", role="system"))

    first_wi = dispatcher.actions.invoke(
        "RepairTicket.dispatch",
        ticket_id="T-1",
        technician_name="李师傅",
    ).return_value
    assert first_wi == "WI-T-1"
    assert dispatcher.objects(RepairTicket).get("T-1").status == "dispatched"

    # Technician rejects before starting (OPEN -> REJECTED).
    tech.work_items.reject(first_wi, reason="无高空作业证，无法接单")
    assert dispatcher.work_items.get(first_wi).status == "REJECTED"

    # System reverts dispatched -> open and clears technician_name.
    system.actions.invoke(
        "RepairTicket.revert_after_rejection",
        ticket_id="T-1",
        reason="无高空作业证，无法接单",
    )
    ticket = dispatcher.objects(RepairTicket).get("T-1")
    assert ticket.status == "open"
    assert ticket.technician_name == ""

    # Historical rejected work order remains intact, and dispatcher directly dispatches a new technician.
    assert dispatcher.work_items.get(first_wi).status == "REJECTED"
    second_wi = dispatcher.actions.invoke(
        "RepairTicket.dispatch",
        ticket_id="T-1",
        technician_name="王强",
    ).return_value
    assert second_wi == "WI-T-1-2"

    tech.work_items.start(second_wi)
    system.actions.invoke("RepairTicket.start_repair", ticket_id="T-1")
    tech.work_items.complete(
        second_wi,
        resolution="完成检修并恢复供电",
        result_payload={"technician_note": "完成检修并恢复供电", "parts_replaced": "断路器x1"},
    )
    system.actions.invoke("RepairTicket.resolve", ticket_id="T-1")
    dispatcher.actions.invoke("RepairTicket.close", ticket_id="T-1")

    ticket = dispatcher.objects(RepairTicket).get("T-1")
    assert ticket.status == "closed"
    assert ticket.technician_name == "王强"
    assert dispatcher.work_items.get(first_wi).status == "REJECTED"
    assert dispatcher.work_items.get(second_wi).status == "COMPLETED"


def test_facility_equipment_unit_autofills_tenant_name_and_shop_requires_it() -> None:
    _runtime_unused, dispatcher = _seeded()

    # Public equipment unit without tenant_name auto-fills "物业公区".
    dispatcher.actions.invoke(
        "register_asset_unit",
        unit_code="EQ-ELV-01",
        building="Tower A",
        floor="B1",
        unit_type="equipment",
    )
    eq1 = dispatcher.objects(AssetUnit).get("EQ-ELV-01")
    assert eq1 is not None
    assert eq1.unit_type == "equipment"
    assert eq1.tenant_name == "物业公区"

    # Public equipment unit with whitespace tenant_name also auto-fills "物业公区".
    dispatcher.actions.invoke(
        "register_asset_unit",
        unit_code="EQ-HVAC-02",
        building="Tower B",
        tenant_name="   ",
        unit_type="equipment",
    )
    assert dispatcher.objects(AssetUnit).get("EQ-HVAC-02").tenant_name == "物业公区"

    # Public equipment unit with explicit management department keeps its value.
    dispatcher.actions.invoke(
        "register_asset_unit",
        unit_code="EQ-PUMP-03",
        building="Tower B",
        tenant_name="机电工程部",
        unit_type="equipment",
    )
    assert dispatcher.objects(AssetUnit).get("EQ-PUMP-03").tenant_name == "机电工程部"

    # Shop unit still enforces TENANT_NAME_REQUIRED when omitted or blank.
    assert _error_code(
        lambda: dispatcher.actions.invoke(
            "register_asset_unit",
            unit_code="S-201",
            building="Tower A",
            unit_type="shop",
        )
    ) == "TENANT_NAME_REQUIRED"
    assert _error_code(
        lambda: dispatcher.actions.invoke(
            "register_asset_unit",
            unit_code="S-202",
            building="Tower A",
            tenant_name="   ",
            unit_type="shop",
        )
    ) == "TENANT_NAME_REQUIRED"


def test_facility_declared_kpis_and_workbench_strip(tmp_path: Path) -> None:
    """验证园区物业纯只读派生 KPI（无台账实体场景）：计算精确、权限隔离、可点击与静态百分比卡片清晰区分。"""
    from decimal import Decimal
    from openontology.mcp.m0_tools import create_m0_mcp_server

    runtime, dispatcher = _seeded()
    tech = runtime.osdk(Actor(actor_id="organ:tech", role="FieldTechnicianOrgan"))
    system = runtime.osdk(Actor(actor_id="system:receipt-relay", role="system"))

    # T-1 走完闭环 -> closed；T-2 派单中 -> dispatched；T-3 待派 -> open；T-4 取消 -> cancelled（不计入关单率分母）
    dispatcher.actions.invoke("RepairTicket.dispatch", ticket_id="T-1", technician_name="王师傅")
    tech.work_items.start("WI-T-1")
    system.actions.invoke("RepairTicket.start_repair", ticket_id="T-1")
    tech.work_items.complete(
        "WI-T-1",
        resolution="已更换阀门",
        result_payload={"technician_note": "已更换阀门", "parts_replaced": "阀门x1"},
    )
    system.actions.invoke("RepairTicket.resolve", ticket_id="T-1")
    dispatcher.actions.invoke("RepairTicket.close", ticket_id="T-1")

    dispatcher.actions.invoke("create_repair_ticket", ticket_id="T-2", unit_id="A-101", description="空调异响")
    dispatcher.actions.invoke("RepairTicket.dispatch", ticket_id="T-2", technician_name="李师傅")
    dispatcher.actions.invoke("create_repair_ticket", ticket_id="T-3", unit_id="A-101", description="照明闪烁")
    dispatcher.actions.invoke("create_repair_ticket", ticket_id="T-4", unit_id="A-101", description="误报取消")
    dispatcher.actions.invoke("RepairTicket.cancel", ticket_id="T-4", reason="租户撤回")

    assert dispatcher.services.invoke(FacilityMetricsService, "kpi_pending_dispatch_tickets") == 1
    assert dispatcher.services.invoke(FacilityMetricsService, "kpi_active_tickets") == 1
    assert dispatcher.services.invoke(FacilityMetricsService, "kpi_closed_tickets") == 1
    # 1 closed / 3 non-cancelled = 33.3%
    assert dispatcher.services.invoke(FacilityMetricsService, "kpi_closure_rate") == Decimal("33.3")

    # 外部外勤终端无权调用调度员经营 KPI
    with pytest.raises(PermissionDeniedError):
        tech.services.invoke(FacilityMetricsService, "kpi_closure_rate")

    # 工作台卡片端到端验证
    from examples.facility.runtime.facility_runtime import build_runtime as build_facility_runtime

    db_path = tmp_path / "fac_kpi.sqlite3"
    rt_live = build_facility_runtime(brain_db_url=f"sqlite:///{db_path}")
    try:
        d_live = rt_live.osdk(Actor(actor_id="u:dispatcher", role="DispatcherRole"))
        d_live.actions.invoke(
            "register_asset_unit", unit_code="A-101", building="Tower A", tenant_name="瑞幸咖啡"
        )
        d_live.actions.invoke("create_repair_ticket", ticket_id="T-10", unit_id="A-101", description="漏水")
        d_live.actions.invoke("create_repair_ticket", ticket_id="T-11", unit_id="A-101", description="门禁故障")
        d_live.actions.invoke("RepairTicket.dispatch", ticket_id="T-11", technician_name="赵师傅")
    finally:
        rt_live.close()

    rt_path = str(Path(__file__).resolve().parents[1] / "runtime" / "facility_runtime.py")
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "fac_sessions.json")
    try:
        opened = srv.call_tool(
            "open_session",
            {
                "runtime_module": rt_path,
                "db_path": str(db_path),
                "role": "DispatcherRole",
                "actor_id": "human:dispatcher_default",
                "mode": "live",
                "emit_cards": True,
            },
        )
        assert opened["ok"], opened
        dash = opened["data"]["card"]["payload"]["dashboard"]
        kpis = dash["kpi_strip"]
        assert [k["label"] for k in kpis] == ["待派报修", "在办工单", "已验收关单", "闭环关单率"]
        assert [k["formatted_value"] for k in kpis] == ["1 单", "1 单", "0 单", "0%"]
        assert all(k.get("source") == "declared" for k in kpis)
        assert [k["entity"] for k in kpis] == ["RepairTicket", "RepairTicket", "RepairTicket", ""]
        sec_ops = {r["operation"] for r in dash["secondary_readonly"]}
        assert not (sec_ops & {
            "kpi_pending_dispatch_tickets",
            "kpi_active_tickets",
            "kpi_closed_tickets",
            "kpi_closure_rate",
        })
    finally:
        srv.session_manager.close_all()
