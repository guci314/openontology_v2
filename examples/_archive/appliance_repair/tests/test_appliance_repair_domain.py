"""Deterministic regression tests for the appliance after-sales repair domain (pure PIM).

The suite proves, in order of the architecture gates:

* the 2 x 2 matrix surface (Entity / Role / ServiceInterface / AgentInterface + ``WorkItem``) is
  complete, channel-agnostic and pure (Gate 1 AST import purity, Gate 2 fictional-domain friendly);
* the ``organ`` / ``counterparty`` trust split is real: peripheral agents receive WorkItems but can
  never drive an internal ``@action`` (Gate 4);
* every governed invariant of the narrowed "dispatch -> completion" blueprint actually rejects the
  bad path: customer-time confirmation, dispatch-order acceptance, dispatch-order ``done``,
  ServiceVisit conclusion + warranty flag consistency, single active dispatch order, FSM legality.

The runtime is used only as a deterministic in-memory sandbox (``OntologyRuntime``); the PIM file
itself never imports it.
"""

from __future__ import annotations

import ast
from datetime import date, timedelta
from pathlib import Path

import pytest

from examples._archive.appliance_repair.domain.appliance_repair_domain import (
    ACTIVE_DISPATCH_STATUSES,
    DEFAULT_ORG,
    ApplianceUnit,
    CallCenterAgent,
    CustomerContact,
    FeishuRepairBot,
    FieldEngineer,
    LegacyRepairSystemService,
    RepairDispatchOrder,
    RepairTicket,
    ServiceManager,
    ServiceVisit,
    appliance_repair,
)
from openontology import (
    Actor,
    InvariantError,
    Ontology,
    PermissionDeniedError,
    TxContext,
    WorkItem,
    action,
)
from openontology.runtime import OntologyRuntime

ROOT = Path(__file__).resolve().parents[4]
DOMAIN_FILE = Path(__file__).resolve().parent.parent / "domain" / "appliance_repair_domain.py"
RUNTIME_MODULES = ("openontology.runtime", "sqlalchemy", "sqlite3", "requests", "httpx", "urllib")
ORG_TAG = {"org": DEFAULT_ORG}


# ---------------------------------------------------------------------------
# Harness helpers
# ---------------------------------------------------------------------------
def _runtime(ontology: Ontology = appliance_repair) -> OntologyRuntime:
    return OntologyRuntime(ontology)


def _sdk(rt: OntologyRuntime, role: str):
    return rt.osdk(Actor(actor_id=f"sim:{role}", role=role, rls_tags=dict(ORG_TAG)))


def _admin(rt: OntologyRuntime):
    return rt.osdk(Actor(actor_id="admin:test", role="admin", unmasked=True))


def _register_and_report(
    rt: OntologyRuntime,
    *,
    unit_id: str = "U-1",
    ticket_id: str = "T-1",
    serial_no: str = "SN-0001",
    customer_id: str = "C-1",
    warranty_days_ago: int = 30,
    warranty_months: int = 12,
    symptom: str = "制冷失效",
    priority: str = "normal",
) -> None:
    cc = _sdk(rt, "CallCenterAgent")
    purchased = date.today() - timedelta(days=warranty_days_ago)
    cc.actions.invoke(
        "register_appliance",
        unit_id=unit_id,
        serial_no=serial_no,
        model_code="MDL-900",
        customer_id=customer_id,
        purchase_date=purchased.isoformat(),
        warranty_months=warranty_months,
    )
    cc.actions.invoke(
        "report_repair",
        ticket_id=ticket_id,
        unit_id=unit_id,
        symptom=symptom,
        priority=priority,
    )


def _schedule_and_confirm(rt: OntologyRuntime, *, ticket_id: str = "T-1") -> None:
    cc = _sdk(rt, "CallCenterAgent")
    cc.actions.invoke(
        "RepairTicket.schedule", ticket_id=ticket_id, appointment_window="T+1 09:00-12:00"
    )
    cc.actions.invoke(
        "RepairTicket.record_customer_time_response", ticket_id=ticket_id, accepted=True, note="客户确认"
    )


def _dispatch(rt: OntologyRuntime, *, ticket_id: str = "T-1", engineer_id: str = "E-7") -> str:
    cc = _sdk(rt, "CallCenterAgent")
    return cc.actions.invoke(
        "RepairTicket.dispatch", ticket_id=ticket_id, engineer_id=engineer_id
    ).return_value


def _to_repairing(
    rt: OntologyRuntime,
    *,
    ticket_id: str = "T-1",
    order_id: str = "DO-T-1",
    visit_id: str = "VISIT-T-1",
    diagnosis: str = "启动电容击穿",
) -> None:
    fe = _sdk(rt, "FieldEngineer")
    fe.actions.invoke("RepairDispatchOrder.accept_dispatch", item_id=order_id)
    fe.actions.invoke("RepairDispatchOrder.arrive_on_site", item_id=order_id)
    fe.actions.invoke("RepairTicket.start_diagnosis", ticket_id=ticket_id)
    fe.actions.invoke("ServiceVisit.record_diagnosis", visit_id=visit_id, diagnosis=diagnosis)
    fe.actions.invoke("RepairTicket.begin_repair", ticket_id=ticket_id)


def _to_completed(
    rt: OntologyRuntime,
    *,
    ticket_id: str = "T-1",
    order_id: str = "DO-T-1",
    visit_id: str = "VISIT-T-1",
    repair_findings: str = "更换启动电容并做制冷测试",
    duration_minutes: int = 90,
) -> None:
    fe = _sdk(rt, "FieldEngineer")
    fe.actions.invoke(
        "ServiceVisit.complete_visit",
        visit_id=visit_id,
        repair_findings=repair_findings,
        duration_minutes=duration_minutes,
        warranty_claim=True,
    )
    fe.actions.invoke("RepairDispatchOrder.mark_done", item_id=order_id)
    fe.actions.invoke("RepairTicket.complete_repair", ticket_id=ticket_id)


# ---------------------------------------------------------------------------
# 1. 2 x 2 surface + PIM purity (Gate 1 / Gate 2 / Gate 4 static shape)
# ---------------------------------------------------------------------------
def test_pim_is_pure_and_declares_the_full_2x2_surface() -> None:
    source = DOMAIN_FILE.read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
            assert not node.module.startswith("openontology.runtime"), "PIM must not import the Runtime"
    assert not (imported & {"sqlalchemy", "sqlite3", "psycopg", "psycopg2", "pymysql",
                            "requests", "httpx", "urllib", "aiohttp", "os"})
    assert "openontology.runtime" not in imported

    # Quadrant 1 — Entity four-pack, RepairDispatchOrder is an M1 WorkItem specialization.
    assert "WorkItem" in appliance_repair.entities
    for entity_name in ("ApplianceUnit", "RepairTicket", "ServiceVisit", "RepairDispatchOrder"):
        assert entity_name in appliance_repair.entities
    assert RepairDispatchOrder.__oo_parent_entity__ is WorkItem
    assert RepairTicket.primary_key_name() == "ticket_id"
    assert ServiceVisit.primary_key_name() == "visit_id"
    assert RepairDispatchOrder.primary_key_name() == "item_id"

    # Quadrant 2 — Role (@sop), internal and ontology-aware.
    for role_name in ("CallCenterAgent", "FieldEngineer", "ServiceManager"):
        assert role_name in appliance_repair.roles
        assert appliance_repair.roles[role_name].sops, f"{role_name} must carry a @sop"
    assert "CustomerContact" in appliance_repair.roles["CallCenterAgent"].can_delegate_to
    assert "FeishuRepairBot" in appliance_repair.roles["CallCenterAgent"].can_delegate_to

    # Quadrant 3 — ServiceInterface exports OpenAPI 3.1 with exactly one side-effecting op.
    openapi = LegacyRepairSystemService.compile_spec().to_openapi()
    assert openapi["openapi"] == "3.1.0"
    assert set(openapi["paths"]) == {
        "/LegacyRepairSystemService/push_ticket_status",
        "/LegacyRepairSystemService/get_unit_service_history",
    }
    assert openapi["paths"]["/LegacyRepairSystemService/push_ticket_status"]["post"]["x-readonly"] is False
    assert openapi["paths"]["/LegacyRepairSystemService/get_unit_service_history"]["get"]["x-readonly"] is True

    # Quadrant 4 — AgentInterface with an explicit organ / counterparty trust split.
    assert FeishuRepairBot.compile_spec().trust == "organ"
    assert CustomerContact.compile_spec().trust == "counterparty"
    for agent_name in ("FeishuRepairBot", "CustomerContact"):
        card = appliance_repair.agent_interfaces[agent_name].to_agent_card()
        assert card["ontologyAware"] is False
        assert card["skills"], f"{agent_name} must declare at least one @skill"
    assert {s.name for s in CustomerContact.compile_spec().skills} == {
        "confirm_visit_time",
        "confirm_completion",
    }

    # Explicit FSM tables (the M2 gate source of truth).
    assert RepairTicket.__oo_transitions__ == {
        "reported": ("scheduled", "cancelled"),
        "scheduled": ("dispatched", "cancelled"),
        "dispatched": ("diagnosing", "cancelled"),
        "diagnosing": ("repairing", "rejected", "cancelled"),
        "repairing": ("completed", "cancelled"),
        "completed": (),
        "rejected": (),
        "cancelled": (),
    }
    assert ServiceVisit.__oo_transitions__ == {
        "pending": ("checked_in", "cancelled"),
        "checked_in": ("diagnosed", "cancelled"),
        "diagnosed": ("completed", "cancelled"),
        "completed": (),
        "cancelled": (),
    }
    assert RepairDispatchOrder.__oo_transitions__ == {
        "dispatched": ("accepted", "cancelled"),
        "accepted": ("arrived", "cancelled"),
        "arrived": ("done", "cancelled"),
        "done": (),
        "cancelled": (),
    }

    # Global invariants are registered with stable codes.
    codes = {spec.code for spec in appliance_repair.invariants.values()}
    assert {
        "DISPATCHED_TICKET_NEEDS_DISPATCH_ORDER",
        "SINGLE_ACTIVE_DISPATCH_ORDER",
        "WARRANTY_FLAG_CONSISTENCY",
    } <= codes

    # Channel-agnostic naming: no vendor / manufacturer name is hard-coded.
    for vendor in ("Midea", "Haier", "Gree", "Siemens", "Bosch", "Samsung", "LG"):
        assert vendor not in source

    mermaid = appliance_repair.to_mermaid()
    assert "A_CustomerContact" in mermaid["overview"]
    assert "A_FeishuRepairBot" in mermaid["overview"]
    assert "S_LegacyRepairSystemService" in mermaid["overview"]
    assert "WorkItem <|-- RepairDispatchOrder" in mermaid["class_diagram"]
    assert "[*] --> reported" in mermaid["state_diagrams"]["RepairTicket"]
    assert "[*] --> pending" in mermaid["state_diagrams"]["ServiceVisit"]
    assert "[*] --> dispatched" in mermaid["state_diagrams"]["RepairDispatchOrder"]


# ---------------------------------------------------------------------------
# 2. Main chain: reported -> scheduled -> dispatched -> diagnosing -> repairing -> completed
# ---------------------------------------------------------------------------
def test_main_chain_reported_to_completed() -> None:
    rt = _runtime()
    fe = _sdk(rt, "FieldEngineer")
    admin = _admin(rt)

    _register_and_report(rt)
    unit = admin.objects(ApplianceUnit).get("U-1")
    assert unit is not None
    assert date.fromisoformat(unit.warranty_expiry) >= date.today()

    ticket = fe.objects(RepairTicket).get("T-1")
    assert ticket.status == "reported"
    assert ticket.warranty_covered is True
    assert ticket.customer_id == "C-1"

    _schedule_and_confirm(rt)
    assert fe.objects(RepairTicket).get("T-1").status == "scheduled"
    assert fe.objects(RepairTicket).get("T-1").customer_time_confirmed is True
    customer_card = admin.objects(WorkItem).get("CONTACT-TIME-T-1")
    assert customer_card is not None
    assert customer_card.to_target == "CustomerContact"
    assert customer_card.operation == "confirm_visit_time"
    assert customer_card.status == "OPEN"

    order_id = _dispatch(rt)
    assert order_id == "DO-T-1"
    ticket = fe.objects(RepairTicket).get("T-1")
    assert ticket.status == "dispatched"
    assert ticket.engineer_id == "E-7"
    assert ticket.active_dispatch_order_id == "DO-T-1"

    dispatch_order = admin.objects(WorkItem).get("DO-T-1")
    assert dispatch_order is not None
    assert dispatch_order.entity_type == "RepairDispatchOrder"
    assert dispatch_order.to_target == "FieldEngineer"
    assert dispatch_order.operation == "accept_dispatch"
    assert dispatch_order.status == "dispatched"
    assert dispatch_order.priority == "normal"

    visit = fe.objects(ServiceVisit).get("VISIT-T-1")
    assert visit.status == "pending"
    assert visit.dispatch_order_id == "DO-T-1"
    assert visit.engineer_id == "E-7"

    _to_repairing(rt)
    ticket = fe.objects(RepairTicket).get("T-1")
    assert ticket.status == "repairing"
    assert fe.objects(RepairDispatchOrder).get("DO-T-1").status == "arrived"
    visit = fe.objects(ServiceVisit).get("VISIT-T-1")
    assert visit.status == "diagnosed"
    assert visit.diagnosis_findings == "启动电容击穿"
    assert visit.check_in_at is not None

    _to_completed(rt)
    ticket = fe.objects(RepairTicket).get("T-1")
    assert ticket.status == "completed"
    assert ticket.completed_at is not None
    assert fe.objects(RepairDispatchOrder).get("DO-T-1").status == "done"
    visit = fe.objects(ServiceVisit).get("VISIT-T-1")
    assert visit.status == "completed"
    assert visit.repair_findings == "更换启动电容并做制冷测试"
    assert visit.duration_minutes == 90
    assert visit.warranty_claim is True

    # Completion fans out the nervous signal: customer acceptance card + organ notice.
    assert admin.objects(WorkItem).get("CONTACT-ACCEPT-T-1").to_target == "CustomerContact"
    assert admin.objects(WorkItem).get("FEISHU-DONE-T-1").to_target == "FeishuRepairBot"
    assert admin.objects(WorkItem).get("FEISHU-DISPATCH-DO-T-1").operation == "push_dispatch_card"

    # Acceptance confirmation closes the loop; a dispute escalates to the service manager.
    cc = _sdk(rt, "CallCenterAgent")
    cc.actions.invoke(
        "RepairTicket.record_completion_acceptance", ticket_id="T-1", accepted=True, note="客户验收通过"
    )
    assert fe.objects(RepairTicket).get("T-1").completion_accepted is True
    cc.actions.invoke(
        "RepairTicket.record_completion_acceptance", ticket_id="T-1", accepted=False, note="客户投诉异响"
    )
    dispute = admin.objects(WorkItem).get("ARBITRATE-T-1")
    assert dispute is not None
    assert dispute.to_target == "ServiceManager"
    assert dispute.operation == "arbitrate_completion_dispute"
    assert dispute.status == "OPEN"


# ---------------------------------------------------------------------------
# 3. Invariant 1: customer time must be confirmed and the dispatch order accepted
# ---------------------------------------------------------------------------
def test_dispatch_requires_customer_time_confirmation() -> None:
    rt = _runtime()
    _register_and_report(rt)
    cc = _sdk(rt, "CallCenterAgent")
    cc.actions.invoke("RepairTicket.schedule", ticket_id="T-1", appointment_window="T+1 09:00-12:00")

    with pytest.raises(InvariantError) as exc_info:
        cc.actions.invoke("RepairTicket.dispatch", ticket_id="T-1", engineer_id="E-7")
    assert exc_info.value.code == "CUSTOMER_TIME_NOT_CONFIRMED"
    assert _sdk(rt, "FieldEngineer").objects(RepairTicket).get("T-1").status == "scheduled"


def test_dispatch_order_must_be_accepted_and_checked_in_before_diagnosis() -> None:
    rt = _runtime()
    fe = _sdk(rt, "FieldEngineer")
    _register_and_report(rt)
    _schedule_and_confirm(rt)
    _dispatch(rt)

    # Invariant 1 (未 accepted 不得前进到诊断).
    with pytest.raises(InvariantError) as exc_info:
        fe.actions.invoke("RepairTicket.start_diagnosis", ticket_id="T-1")
    assert exc_info.value.code == "DISPATCH_NOT_ACCEPTED"

    fe.actions.invoke("RepairDispatchOrder.accept_dispatch", item_id="DO-T-1")
    # Accepted but not yet on site => the service visit is not checked in.
    with pytest.raises(InvariantError) as exc_info:
        fe.actions.invoke("RepairTicket.start_diagnosis", ticket_id="T-1")
    assert exc_info.value.code == "VISIT_NOT_CHECKED_IN"
    assert fe.objects(RepairTicket).get("T-1").status == "dispatched"

    fe.actions.invoke("RepairDispatchOrder.arrive_on_site", item_id="DO-T-1")
    fe.actions.invoke("RepairTicket.start_diagnosis", ticket_id="T-1")
    assert fe.objects(RepairTicket).get("T-1").status == "diagnosing"


# ---------------------------------------------------------------------------
# 4. Invariant 2: the dispatch order must be done before completion
# ---------------------------------------------------------------------------
def test_dispatch_order_must_be_done_before_completion() -> None:
    rt = _runtime()
    fe = _sdk(rt, "FieldEngineer")
    _register_and_report(rt)
    _schedule_and_confirm(rt)
    _dispatch(rt)
    _to_repairing(rt)

    with pytest.raises(InvariantError) as exc_info:
        fe.actions.invoke("RepairTicket.complete_repair", ticket_id="T-1")
    assert exc_info.value.code == "DISPATCH_NOT_DONE"
    assert fe.objects(RepairTicket).get("T-1").status == "repairing"

    fe.actions.invoke(
        "ServiceVisit.complete_visit",
        visit_id="VISIT-T-1",
        repair_findings="更换启动电容",
        duration_minutes=75,
        warranty_claim=True,
    )
    with pytest.raises(InvariantError) as exc_info:
        fe.actions.invoke("RepairTicket.complete_repair", ticket_id="T-1")
    assert exc_info.value.code == "DISPATCH_NOT_DONE"

    fe.actions.invoke("RepairDispatchOrder.mark_done", item_id="DO-T-1")
    fe.actions.invoke("RepairTicket.complete_repair", ticket_id="T-1")
    assert fe.objects(RepairTicket).get("T-1").status == "completed"


# ---------------------------------------------------------------------------
# 5. Invariant 3: ServiceVisit conclusion + warranty flag consistency
# ---------------------------------------------------------------------------
def test_completion_requires_visit_conclusion_and_matching_warranty_flag() -> None:
    rt = _runtime()
    fe = _sdk(rt, "FieldEngineer")
    _register_and_report(rt)
    _schedule_and_confirm(rt)
    _dispatch(rt)
    _to_repairing(rt)

    with pytest.raises(InvariantError) as exc_info:
        fe.actions.invoke(
            "ServiceVisit.complete_visit",
            visit_id="VISIT-T-1",
            repair_findings="   ",
            duration_minutes=60,
            warranty_claim=True,
        )
    assert exc_info.value.code == "VISIT_CONCLUSION_MISSING"

    with pytest.raises(InvariantError) as exc_info:
        fe.actions.invoke(
            "ServiceVisit.complete_visit",
            visit_id="VISIT-T-1",
            repair_findings="更换启动电容",
            duration_minutes=-5,
            warranty_claim=True,
        )
    assert exc_info.value.code == "VISIT_DURATION_NEGATIVE"

    # The ticket was created inside the warranty window: claiming no warranty is refused.
    with pytest.raises(InvariantError) as exc_info:
        fe.actions.invoke(
            "ServiceVisit.complete_visit",
            visit_id="VISIT-T-1",
            repair_findings="更换启动电容",
            duration_minutes=60,
            warranty_claim=False,
        )
    assert exc_info.value.code == "WARRANTY_FLAG_MISMATCH"
    assert fe.objects(ServiceVisit).get("VISIT-T-1").status == "diagnosed"


def test_out_of_order_visit_writes_are_rejected() -> None:
    rt = _runtime()
    fe = _sdk(rt, "FieldEngineer")
    _register_and_report(rt)
    _schedule_and_confirm(rt)
    _dispatch(rt)
    fe.actions.invoke("RepairDispatchOrder.accept_dispatch", item_id="DO-T-1")
    fe.actions.invoke("RepairDispatchOrder.arrive_on_site", item_id="DO-T-1")

    # A diagnosis conclusion cannot be recorded before the ticket itself entered diagnosis.
    with pytest.raises(InvariantError) as exc_info:
        fe.actions.invoke("ServiceVisit.record_diagnosis", visit_id="VISIT-T-1", diagnosis="压缩机故障")
    assert exc_info.value.code == "TICKET_NOT_DIAGNOSING"

    # A visit cannot be completed before the ticket entered repair.
    fe.actions.invoke("RepairTicket.start_diagnosis", ticket_id="T-1")
    fe.actions.invoke("ServiceVisit.record_diagnosis", visit_id="VISIT-T-1", diagnosis="压缩机故障")
    with pytest.raises(InvariantError) as exc_info:
        fe.actions.invoke(
            "ServiceVisit.complete_visit",
            visit_id="VISIT-T-1",
            repair_findings="更换压缩机",
            duration_minutes=120,
            warranty_claim=True,
        )
    assert exc_info.value.code == "TICKET_NOT_REPAIRING"


# ---------------------------------------------------------------------------
# 6. Invariant 4: illegal FSM transitions raise ILLEGAL_FSM_TRANSITION
# ---------------------------------------------------------------------------
def test_illegal_fsm_transitions_are_rejected_by_the_runtime_gate() -> None:
    rt = _runtime()
    fe = _sdk(rt, "FieldEngineer")
    cc = _sdk(rt, "CallCenterAgent")
    _register_and_report(rt)
    _schedule_and_confirm(rt)
    _dispatch(rt)

    # RepairDispatchOrder: dispatched -> accepted -> arrived ; arrived -> accepted is illegal.
    fe.actions.invoke("RepairDispatchOrder.accept_dispatch", item_id="DO-T-1")
    fe.actions.invoke("RepairDispatchOrder.arrive_on_site", item_id="DO-T-1")
    with pytest.raises(InvariantError) as exc_info:
        fe.actions.invoke("RepairDispatchOrder.accept_dispatch", item_id="DO-T-1")
    assert exc_info.value.code == "ILLEGAL_FSM_TRANSITION"
    assert fe.objects(RepairDispatchOrder).get("DO-T-1").status == "arrived"

    # RepairTicket: completed is terminal -- a cancel afterwards is an illegal transition.
    fe.actions.invoke("RepairTicket.start_diagnosis", ticket_id="T-1")
    fe.actions.invoke("ServiceVisit.record_diagnosis", visit_id="VISIT-T-1", diagnosis="电容失效")
    fe.actions.invoke("RepairTicket.begin_repair", ticket_id="T-1")
    _to_completed(rt)
    with pytest.raises(InvariantError) as exc_info:
        cc.actions.invoke("RepairTicket.cancel", ticket_id="T-1", reason="客户撤单")
    assert exc_info.value.code == "ILLEGAL_FSM_TRANSITION"
    assert fe.objects(RepairTicket).get("T-1").status == "completed"


# ---------------------------------------------------------------------------
# 7. Invariant 5: duplicate active dispatch orders are rejected
# ---------------------------------------------------------------------------
def test_duplicate_active_dispatch_is_rejected_and_reassignment_needs_decline() -> None:
    rt = _runtime()
    sm = _sdk(rt, "ServiceManager")
    fe = _sdk(rt, "FieldEngineer")
    _register_and_report(rt)
    _schedule_and_confirm(rt)
    _dispatch(rt, engineer_id="E-7")

    with pytest.raises(InvariantError) as exc_info:
        sm.actions.invoke("RepairTicket.reassign_engineer", ticket_id="T-1", engineer_id="E-9")
    assert exc_info.value.code == "DUPLICATE_ACTIVE_DISPATCH_ORDER"
    active = [
        order
        for order in _admin(rt).objects(RepairDispatchOrder).all()
        if order.status in ACTIVE_DISPATCH_STATUSES
    ]
    assert [order.item_id for order in active] == ["DO-T-1"]

    # The engineer declines, the ticket waits in ``dispatched``, arbitration can re-dispatch once.
    fe.actions.invoke("RepairDispatchOrder.decline_dispatch", item_id="DO-T-1", reason="排班冲突")
    assert fe.objects(RepairDispatchOrder).get("DO-T-1").status == "cancelled"
    assert fe.objects(RepairTicket).get("T-1").status == "dispatched"
    assert fe.objects(RepairTicket).get("T-1").active_dispatch_order_id == ""

    new_order_id = sm.actions.invoke(
        "RepairTicket.reassign_engineer",
        ticket_id="T-1",
        engineer_id="E-9",
        slot="T+2 14:00-18:00",
        reason="工程师拒单改派",
    ).return_value
    assert new_order_id == "DO-T-1-REASSIGN"
    ticket = fe.objects(RepairTicket).get("T-1")
    assert ticket.engineer_id == "E-9"
    assert ticket.active_dispatch_order_id == "DO-T-1-REASSIGN"
    # The single ServiceVisit is reused (still pending): no duplicate on-site record.
    visits = _admin(rt).objects(ServiceVisit).all()
    assert [visit.visit_id for visit in visits] == ["VISIT-T-1"]
    assert visits[0].engineer_id == "E-9"
    assert visits[0].status == "pending"


# ---------------------------------------------------------------------------
# 8. Global invariants backstop rogue @actions (no bypass of 1 / 5)
# ---------------------------------------------------------------------------
def _rogue_ontology() -> tuple[Ontology, list]:
    rogue = Ontology("appliance_repair_rogue", extends=(appliance_repair,))

    @rogue.action(roles=("admin",))
    def force_dispatched_without_order(tx: TxContext, ticket_id: str) -> None:
        ticket = tx.require(RepairTicket, ticket_id)
        ticket.status = "dispatched"  # FSM allows scheduled -> dispatched, the invariant does not

    @rogue.action(roles=("admin",))
    def add_second_active_dispatch_order(tx: TxContext, ticket_id: str) -> None:
        ticket = tx.require(RepairTicket, ticket_id)
        tx.add(
            RepairDispatchOrder(
                item_id=f"DO-ROGUE-{ticket.ticket_id}",
                from_role="admin",
                to_target="FieldEngineer",
                operation="accept_dispatch",
                summary="rogue duplicate dispatch",
                status="dispatched",
                ticket_id=ticket.ticket_id,
                engineer_id="E-ROGUE",
                appointment_slot="T+9",
                priority="normal",
                org=ticket.org,
            )
        )

    return rogue, [force_dispatched_without_order, add_second_active_dispatch_order]


def test_rogue_action_cannot_fake_dispatched_without_a_dispatch_order() -> None:
    rogue, (force_dispatched, _) = _rogue_ontology()
    rt = _runtime(rogue)
    _register_and_report(rt)
    _schedule_and_confirm(rt)

    with pytest.raises(InvariantError) as exc_info:
        _admin(rt).actions.invoke(force_dispatched, ticket_id="T-1")
    assert exc_info.value.code == "DISPATCHED_TICKET_NEEDS_DISPATCH_ORDER"
    assert _sdk(rt, "CallCenterAgent").objects(RepairTicket).get("T-1").status == "scheduled"


def test_rogue_action_cannot_create_a_second_active_dispatch_order() -> None:
    rogue, (_, add_second_order) = _rogue_ontology()
    rt = _runtime(rogue)
    _register_and_report(rt)
    _schedule_and_confirm(rt)
    _dispatch(rt)

    with pytest.raises(InvariantError) as exc_info:
        _admin(rt).actions.invoke(add_second_order, ticket_id="T-1")
    assert exc_info.value.code == "SINGLE_ACTIVE_DISPATCH_ORDER"
    assert _admin(rt).objects(RepairDispatchOrder).get("DO-ROGUE-T-1") is None


# ---------------------------------------------------------------------------
# 9. Trust boundary: peripheral interfaces get WorkItems, never an OSDK write path
# ---------------------------------------------------------------------------
def test_peripheral_interfaces_are_not_internal_roles_and_cannot_write() -> None:
    rt = _runtime()
    assert "CustomerContact" not in appliance_repair.roles
    assert "FeishuRepairBot" not in appliance_repair.roles

    _register_and_report(rt)
    _schedule_and_confirm(rt)
    _dispatch(rt)

    counterparty = rt.osdk(
        Actor(actor_id="counterparty:customer", role="CustomerContact", rls_tags=dict(ORG_TAG))
    )
    with pytest.raises(PermissionDeniedError) as exc_info:
        counterparty.actions.invoke("RepairTicket.start_diagnosis", ticket_id="T-1")
    assert exc_info.value.code == "PERMISSION_DENIED"

    organ = rt.osdk(Actor(actor_id="organ:feishu", role="FeishuRepairBot", rls_tags=dict(ORG_TAG)))
    with pytest.raises(PermissionDeniedError) as exc_info:
        organ.actions.invoke("RepairDispatchOrder.accept_dispatch", item_id="DO-T-1")
    assert exc_info.value.code == "PERMISSION_DENIED"

    # The organ *may* close its own notification card: a WorkItem is a signal, not an OSDK grant.
    organ.actions.invoke(
        "WorkItem.complete", item_id="FEISHU-DISPATCH-DO-T-1", resolution="飞书卡片已送达工程师"
    )
    assert _admin(rt).objects(WorkItem).get("FEISHU-DISPATCH-DO-T-1").status == "COMPLETED"
    assert _sdk(rt, "FieldEngineer").objects(RepairTicket).get("T-1").status == "dispatched"


# ---------------------------------------------------------------------------
# 10. Cancellation / rejection cascades + legacy write-back intents
# ---------------------------------------------------------------------------
def test_reject_repair_cancels_live_dispatch_order_and_visit() -> None:
    rt = _runtime()
    fe = _sdk(rt, "FieldEngineer")
    cc = _sdk(rt, "CallCenterAgent")
    _register_and_report(rt)
    _schedule_and_confirm(rt)
    _dispatch(rt)
    fe.actions.invoke("RepairDispatchOrder.accept_dispatch", item_id="DO-T-1")
    fe.actions.invoke("RepairDispatchOrder.arrive_on_site", item_id="DO-T-1")
    fe.actions.invoke("RepairTicket.start_diagnosis", ticket_id="T-1")
    fe.actions.invoke("ServiceVisit.record_diagnosis", visit_id="VISIT-T-1", diagnosis="主板击穿，维修成本高")

    cc.actions.invoke("RepairTicket.reject_repair", ticket_id="T-1", reason="客户放弃维修")
    ticket = fe.objects(RepairTicket).get("T-1")
    assert ticket.status == "rejected"
    assert ticket.reject_reason == "客户放弃维修"
    assert fe.objects(RepairDispatchOrder).get("DO-T-1").status == "cancelled"
    assert fe.objects(ServiceVisit).get("VISIT-T-1").status == "cancelled"


def test_legacy_repair_system_push_is_an_outbox_intent_only() -> None:
    rt = _runtime()
    admin = _admin(rt)
    _register_and_report(rt)
    _schedule_and_confirm(rt)

    cc = _sdk(rt, "CallCenterAgent")
    cc.actions.invoke(
        "RepairTicket.dispatch",
        ticket_id="T-1",
        engineer_id="E-7",
        legacy_sync_work_item_id="LEGACY-T-1-DISPATCHED",
    )
    intent = admin.objects(WorkItem).get("LEGACY-T-1-DISPATCHED")
    assert intent is not None
    assert intent.to_target == "LegacyRepairSystemService"
    assert intent.operation == "push_ticket_status"
    assert intent.status == "OPEN"
    assert intent.payload["ticket_id"] == "T-1"
    assert intent.payload["status"] == "dispatched"
    assert intent.from_role == "CallCenterAgent"

    _to_repairing(rt)
    fe = _sdk(rt, "FieldEngineer")
    fe.actions.invoke(
        "ServiceVisit.complete_visit",
        visit_id="VISIT-T-1",
        repair_findings="更换启动电容",
        duration_minutes=80,
        warranty_claim=True,
    )
    fe.actions.invoke("RepairDispatchOrder.mark_done", item_id="DO-T-1")
    fe.actions.invoke(
        "RepairTicket.complete_repair",
        ticket_id="T-1",
        summary="已修复",
        legacy_sync_work_item_id="LEGACY-T-1-DONE",
    )
    done_intent = admin.objects(WorkItem).get("LEGACY-T-1-DONE")
    assert done_intent.payload["status"] == "completed"
    # Zero in-transaction IO: the PIM module only enqueued intents, the adapter performs the push.
    intents = admin.objects(WorkItem).where(
        to_target="LegacyRepairSystemService", operation="push_ticket_status"
    ).all()
    assert len(intents) == 2
    assert {item.payload["status"] for item in intents} == {"dispatched", "completed"}
    assert {item.status for item in intents} == {"OPEN"}
