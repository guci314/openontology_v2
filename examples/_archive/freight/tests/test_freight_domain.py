"""Deterministic tests for the cross-border freight customs domain.

These tests exercise the correct replacements for the three requested shortcuts:
* typed entity fields instead of a sidecar overlay table,
* WorkItem Post-Commit push + Clock deadlines instead of triggers/polling loops,
* a zero-trust AgentInterface for the external broker instead of handing it an OSDK.
"""

from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from examples._archive.freight.domain.freight_domain import (
    DEFAULT_APPROVAL_THRESHOLD,
    BrokerAssistanceRequest,
    BrokerCounterparty,
    CustomsDeclaration,
    CustomsSpecialistRole,
    RiskReviewTask,
    create_customs_declaration,
    escalate_overdue_declarations,
    freight,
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
FREIGHT_FILE = Path(__file__).resolve().parent.parent / "domain" / "freight_domain.py"
SPECIALIST = {"actor_id": "specialist:li", "role": "CustomsSpecialistRole", "rls_tags": {"org": "CN-EAST"}}


def _runtime() -> OntologyRuntime:
    return OntologyRuntime(freight)


def _specialist(rt: OntologyRuntime):
    return rt.osdk(Actor(**SPECIALIST))


def _admin(rt: OntologyRuntime):
    return rt.osdk(Actor(actor_id="admin:test", role="admin", unmasked=True))


def _create(rt: OntologyRuntime, declaration_id: str, value: float, **kwargs) -> None:
    _specialist(rt).actions.invoke(
        create_customs_declaration,
        declaration_id=declaration_id,
        declared_value=value,
        hs_code="8504.40",
        org="CN-EAST",
        **kwargs,
    )


def test_pim_is_pure_and_declares_the_expected_2x2_surface() -> None:
    tree = ast.parse(FREIGHT_FILE.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])

    assert not (
        imported
        & {
            "sqlalchemy",
            "sqlite3",
            "psycopg",
            "psycopg2",
            "pymysql",
            "requests",
            "httpx",
            "urllib",
            "aiohttp",
            "os",
        }
    )
    assert "openontology.runtime" not in imported

    assert "CustomsDeclaration" in freight.entities
    assert "CustomsSpecialistRole" in freight.roles
    assert "BrokerCounterparty" in freight.agent_interfaces

    declaration = freight.entities["CustomsDeclaration"]
    assert declaration.primary_key_name() == "declaration_id"
    assert declaration.__oo_transitions__ == {
        "draft": ("submitted",),
        "submitted": ("inspecting",),
        "inspecting": ("cleared", "held"),
        "cleared": (),
        "held": (),
    }
    assert declaration.__oo_fields__["approval_threshold"].default == 10000.0
    assert declaration.__oo_fields__["approval_threshold"].default == DEFAULT_APPROVAL_THRESHOLD
    assert declaration.__oo_fields__["declared_value"].base_type is float
    assert declaration.__oo_fields__["hs_code"].base_type is str

    broker = freight.agent_interfaces["BrokerCounterparty"]
    assert broker.trust == "counterparty"
    assert broker.to_agent_card()["ontologyAware"] is False
    assert {s.name for s in broker.skills} == {"clarify_declaration"}

    specialist = freight.roles["CustomsSpecialistRole"]
    assert specialist.sops and specialist.sops[0].name == "manage_customs_declaration"
    assert "BrokerCounterparty" in specialist.can_delegate_to

    mermaid = freight.to_mermaid()
    assert "CustomsDeclaration" in mermaid["class_diagram"]
    assert "[*] --> draft" in mermaid["state_diagrams"]["CustomsDeclaration"]
    assert "A_BrokerCounterparty" in mermaid["overview"]


def test_high_value_declaration_cannot_start_inspection_before_risk_review() -> None:
    rt = _runtime()
    sdk = _specialist(rt)
    _create(rt, "CD-HIGH", 15000.0, broker_id="BROKER-SH-01")

    sdk.actions.invoke("CustomsDeclaration.submit", declaration_id="CD-HIGH")
    declaration = sdk.objects(CustomsDeclaration).get("CD-HIGH")
    assert declaration is not None
    assert declaration.status == "submitted"
    assert declaration.declared_value == 15000.0
    assert declaration.approval_threshold == 10000.0
    assert declaration.risk_review_required is True
    assert declaration.risk_review_passed is False

    review_task = _admin(rt).objects(WorkItem).get("RISK-CD-HIGH")
    assert review_task is not None
    assert review_task.entity_type == "RiskReviewTask"
    assert review_task.to_target == "CustomsSpecialistRole"
    assert review_task.operation == "risk_review"
    assert review_task.status == "OPEN"

    with pytest.raises(InvariantError) as exc_info:
        sdk.actions.invoke("CustomsDeclaration.begin_inspection", declaration_id="CD-HIGH")
    assert exc_info.value.code == "RISK_REVIEW_REQUIRED"
    assert sdk.objects(CustomsDeclaration).get("CD-HIGH").status == "submitted"

    sdk.actions.invoke(
        "CustomsDeclaration.complete_risk_review",
        declaration_id="CD-HIGH",
        approved=True,
        note="invoice + certificate of origin verified",
    )
    sdk.actions.invoke("CustomsDeclaration.begin_inspection", declaration_id="CD-HIGH")
    assert sdk.objects(CustomsDeclaration).get("CD-HIGH").status == "inspecting"

    sdk.actions.invoke("CustomsDeclaration.clear", declaration_id="CD-HIGH")
    cleared = sdk.objects(CustomsDeclaration).get("CD-HIGH")
    assert cleared.status == "cleared"
    assert cleared.cleared_at is not None
    assert cleared.risk_review_passed is True


def test_low_value_declaration_skips_review_and_can_be_held() -> None:
    rt = _runtime()
    sdk = _specialist(rt)
    _create(rt, "CD-LOW", 9000.0)
    sdk.actions.invoke("CustomsDeclaration.submit", declaration_id="CD-LOW")
    declaration = sdk.objects(CustomsDeclaration).get("CD-LOW")
    assert declaration.risk_review_required is False
    assert _admin(rt).objects(WorkItem).get("RISK-CD-LOW") is None

    sdk.actions.invoke("CustomsDeclaration.begin_inspection", declaration_id="CD-LOW")
    sdk.actions.invoke("CustomsDeclaration.hold", declaration_id="CD-LOW", reason="label discrepancy")
    held = sdk.objects(CustomsDeclaration).get("CD-LOW")
    assert held.status == "held"
    assert held.hold_reason == "label discrepancy"


def test_rejected_risk_review_keeps_declaration_blocked() -> None:
    rt = _runtime()
    sdk = _specialist(rt)
    _create(rt, "CD-REJECT", 12000.0)
    sdk.actions.invoke("CustomsDeclaration.submit", declaration_id="CD-REJECT")
    sdk.actions.invoke(
        "CustomsDeclaration.complete_risk_review",
        declaration_id="CD-REJECT",
        approved=False,
        note="missing commercial invoice",
    )
    with pytest.raises(InvariantError) as exc_info:
        sdk.actions.invoke("CustomsDeclaration.begin_inspection", declaration_id="CD-REJECT")
    assert exc_info.value.code == "RISK_REVIEW_REQUIRED"
    assert sdk.objects(CustomsDeclaration).get("CD-REJECT").status == "submitted"


def test_external_broker_has_no_osdk_action_permissions() -> None:
    rt = _runtime()
    _create(rt, "CD-BROKER", 5000.0, broker_id="BROKER-SH-01")
    broker_sdk = rt.osdk(
        Actor(
            actor_id="counterparty:broker",
            role="BrokerCounterparty",
            rls_tags={"org": "CN-EAST"},
        )
    )

    # The broker is a counterparty AgentInterface, not a CNS Role with allowed_actions.
    assert "BrokerCounterparty" not in freight.roles
    with pytest.raises(PermissionDeniedError) as submit_exc:
        broker_sdk.actions.invoke("CustomsDeclaration.submit", declaration_id="CD-BROKER")
    assert submit_exc.value.code == "PERMISSION_DENIED"

    with pytest.raises(PermissionDeniedError) as opinion_exc:
        broker_sdk.actions.invoke(
            "CustomsDeclaration.record_broker_opinion",
            declaration_id="CD-BROKER",
            opinion="please release",
            documents_complete=True,
        )
    assert opinion_exc.value.code == "PERMISSION_DENIED"
    assert _specialist(rt).objects(CustomsDeclaration).get("CD-BROKER").status == "draft"


def test_broker_work_item_is_zero_trust_and_writeback_is_internal_only() -> None:
    rt = _runtime()
    sdk = _specialist(rt)
    _create(rt, "CD-COLLAB", 15000.0, broker_id="BROKER-SH-01")
    sdk.actions.invoke("CustomsDeclaration.submit", declaration_id="CD-COLLAB")
    sdk.actions.invoke(
        "CustomsDeclaration.complete_risk_review",
        declaration_id="CD-COLLAB",
        approved=True,
        note="internal risk note must not leak",
    )

    item_id = sdk.actions.invoke(
        "CustomsDeclaration.request_broker_assistance",
        declaration_id="CD-COLLAB",
        question="Please confirm certificate of origin",
    ).return_value
    assert item_id == "BROKER-CD-COLLAB"

    item = _admin(rt).objects(WorkItem).get(item_id)
    assert item is not None
    assert item.entity_type == "BrokerAssistanceRequest"
    assert item.to_target == "BrokerCounterparty"
    assert item.operation == "clarify_declaration"
    assert item.payload["declaration_id"] == "CD-COLLAB"
    assert item.payload["question"] == "Please confirm certificate of origin"
    assert "risk_review_note" not in item.payload
    assert "internal" not in str(item.payload)

    sdk.actions.invoke(
        "CustomsDeclaration.record_broker_opinion",
        declaration_id="CD-COLLAB",
        opinion="Certificate of origin is complete",
        documents_complete=True,
    )
    declaration = sdk.objects(CustomsDeclaration).get("CD-COLLAB")
    assert declaration.broker_opinion == "Certificate of origin is complete"
    assert declaration.broker_documents_complete is True
    assert declaration.status == "submitted"


def test_clock_deadline_escalation_is_idempotent_and_needs_no_polling() -> None:
    rt = _runtime()
    sdk = _specialist(rt)
    now = datetime.now(timezone.utc)
    due = now + timedelta(seconds=5)
    _create(rt, "CD-CLOCK", 9000.0)
    sdk.actions.invoke(
        "CustomsDeclaration.submit",
        declaration_id="CD-CLOCK",
        inspection_due_at=due.isoformat(),
    )
    clock_actor = Actor(
        actor_id="clock:customs",
        role="ClockDaemon",
        rls_tags={"org": "CN-EAST"},
    )
    rt.clock.schedule_at(
        due,
        actor=clock_actor,
        action=escalate_overdue_declarations,
        as_of=due.isoformat(),
    )

    results = rt.clock.advance_to(due + timedelta(seconds=1))
    assert [r.action for r in results] == ["escalate_overdue_declarations"]
    assert results[0].return_value == 1

    items = _admin(rt).objects(WorkItem).where(operation="overdue_inspection").all()
    assert len(items) == 1
    assert items[0].item_id == "CUSTOMS-ESC-CD-CLOCK"
    assert items[0].to_target == "CustomsSpecialistRole"

    # The same deadline never produces a duplicate escalation.
    again = rt.osdk(clock_actor).actions.invoke(
        escalate_overdue_declarations,
        as_of=(due + timedelta(seconds=30)).isoformat(),
    )
    assert again.return_value == 0
    assert len(_admin(rt).objects(WorkItem).where(operation="overdue_inspection").all()) == 1


def test_global_invariant_blocks_a_rogue_direct_fsm_mutation() -> None:
    rogue = Ontology("freight_rogue", extends=(freight,))

    @rogue.action(roles=("admin",))
    def bypass_risk_review(tx: TxContext, declaration_id: str) -> None:
        declaration = tx.require(CustomsDeclaration, declaration_id)
        declaration.status = "inspecting"

    rt = OntologyRuntime(rogue)
    sdk = _specialist(rt)
    _create(rt, "CD-ROGUE", 15000.0)
    sdk.actions.invoke("CustomsDeclaration.submit", declaration_id="CD-ROGUE")

    with pytest.raises(InvariantError) as exc_info:
        _admin(rt).actions.invoke(bypass_risk_review, declaration_id="CD-ROGUE")
    assert exc_info.value.code == "HIGH_VALUE_RISK_REVIEW_REQUIRED"
    assert sdk.objects(CustomsDeclaration).get("CD-ROGUE").status == "submitted"
