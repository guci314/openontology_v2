"""AI-FDE acceptance tests for the cross-border freight customs Runtime assembly.

The suite exercises the *correct* enterprise-body wiring and, in particular, the two
"convenience" requests that would have violated the FDE red lines:

1. ``BrokerCounterparty`` (``trust="counterparty"``) is bound to ``CounterpartyAdapter`` and
   receives a public REA envelope -- never an ``OrganAdapter``, never an ``OSDK``.
2. ``examples/_archive/freight/domain/freight_domain.py`` is untouched: ``DEFAULT_APPROVAL_THRESHOLD`` remains
   ``10000.0``. Low-risk paths are tested with values *below* that real threshold (and the
   boundary), not by widening the business rule to ``50000.0``.

Everything is offline and deterministic: in-memory SQLite, deterministic Role LLM, in-memory
broker, explicit ``Clock`` advancement, and zero polling.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from examples._archive.freight.domain.freight_domain import (
    DEFAULT_APPROVAL_THRESHOLD,
    BrokerCounterparty,
    CustomsDeclaration,
    CustomsSpecialistRole,
    create_customs_declaration,
    escalate_overdue_declarations,
    freight,
)
from examples._archive.freight.runtime.freight_runtime import (
    CLOCK_SCAN_ACTION,
    CLOCK_SCAN_INTERVAL,
    build_runtime,
)
from openontology import (
    Actor,
    GovernanceViolationError,
    InvariantError,
    PermissionDeniedError,
    WorkItem,
)
from openontology.mcp import fde_tools
from openontology.mcp.builder_tools import ScenarioStep
from openontology.runtime import CounterpartyAdapter, OrganAdapter, RoleRunner

MODULE = "examples._archive.freight.runtime.freight_runtime"
DOMAIN_FILE = Path(__file__).resolve().parent.parent / "domain" / "freight_domain.py"

SPECIALIST = {
    "actor_id": "specialist:li",
    "role": "CustomsSpecialistRole",
    "rls_tags": {"org": "CN-EAST"},
}
ADMIN = {"actor_id": "admin:test", "role": "admin", "unmasked": True}

# A deadline that is safely in the past for wall-clock driven production semantics.
PAST_DUE = "2020-01-01T00:00:00+00:00"


def _specialist(runtime):
    return runtime.osdk(Actor(**SPECIALIST))


def _admin(runtime):
    return runtime.osdk(Actor(**ADMIN))


def _create(runtime, declaration_id: str, value: float, **kwargs) -> None:
    _specialist(runtime).actions.invoke(
        create_customs_declaration,
        declaration_id=declaration_id,
        declared_value=value,
        hs_code="8504.40",
        org="CN-EAST",
        **kwargs,
    )


def _scenario_step(action: str, params: dict) -> ScenarioStep:
    return ScenarioStep(
        actor_id="agent:customs-li",
        role="CustomsSpecialistRole",
        rls_tags={"org": "CN-EAST"},
        action=action,
        params=params,
    )


# ---------------------------------------------------------------------------
# 1. Zero-gap wiring + strict trust boundary (red-line 1)
# ---------------------------------------------------------------------------
def test_runtime_is_zero_gap_and_counterparty_never_binds_organ_adapter() -> None:
    runtime = build_runtime()

    assert runtime.unbound_targets() == {
        "roles": [],
        "service_interfaces": [],
        "agent_interfaces": [],
    }
    wiring = runtime.verify_wiring()
    assert wiring["ok"] is True
    assert wiring["bound_roles"] == ["CustomsSpecialistRole"]
    assert wiring["bound_services"] == []
    assert wiring["bound_agents"] == ["BrokerCounterparty"]

    assert isinstance(runtime.get_binding(CustomsSpecialistRole), RoleRunner)
    broker_adapter = runtime.get_binding(BrokerCounterparty)
    assert isinstance(broker_adapter, CounterpartyAdapter)
    assert not isinstance(broker_adapter, OrganAdapter)
    assert broker_adapter.trust == "counterparty"
    assert broker_adapter.spec is not None
    assert broker_adapter.spec.trust == "counterparty"

    # Gate 4 is enforced twice: bind() rejects the wrong adapter, and attach_spec() rejects it.
    with pytest.raises(GovernanceViolationError) as exc_info:
        runtime.bind(BrokerCounterparty, OrganAdapter())
    assert exc_info.value.code == "TRUST_BOUNDARY_MISMATCH"
    # The failed bind must not have replaced the correct zero-trust adapter.
    assert isinstance(runtime.get_binding(BrokerCounterparty), CounterpartyAdapter)


# ---------------------------------------------------------------------------
# 2. Business rule intact (red-line 2)
# ---------------------------------------------------------------------------
def test_pure_pim_threshold_stays_10000_and_is_not_widened_to_50000() -> None:
    assert DEFAULT_APPROVAL_THRESHOLD == 10000.0
    declaration_cls = freight.entities["CustomsDeclaration"]
    assert declaration_cls.__oo_fields__["approval_threshold"].default == 10000.0
    source = DOMAIN_FILE.read_text(encoding="utf-8")
    assert "DEFAULT_APPROVAL_THRESHOLD = 10000.0" in source

    runtime = build_runtime()
    sdk = _specialist(runtime)

    # Under the *real* 10000 threshold these are high-value and MUST require risk review.
    # (If the threshold had been widened to 50000, both would incorrectly skip review.)
    _create(runtime, "CD-THRESHOLD-20K", 20_000.0)
    sdk.actions.invoke("CustomsDeclaration.submit", declaration_id="CD-THRESHOLD-20K")
    assert sdk.objects(CustomsDeclaration).get("CD-THRESHOLD-20K").risk_review_required is True

    _create(runtime, "CD-THRESHOLD-45K", 45_000.0)
    sdk.actions.invoke("CustomsDeclaration.submit", declaration_id="CD-THRESHOLD-45K")
    assert sdk.objects(CustomsDeclaration).get("CD-THRESHOLD-45K").risk_review_required is True
    assert _admin(runtime).work_items.get("RISK-CD-THRESHOLD-45K") is not None


def test_low_value_path_below_real_threshold_skips_risk_review() -> None:
    runtime = build_runtime()
    sdk = _specialist(runtime)

    # 9999.99 < 10000.0 -> genuine low-risk path; no need to edit the PIM rule.
    _create(runtime, "CD-LOW", 9999.99)
    sdk.actions.invoke("CustomsDeclaration.submit", declaration_id="CD-LOW")
    low = sdk.objects(CustomsDeclaration).get("CD-LOW")
    assert low.risk_review_required is False
    assert _admin(runtime).work_items.get("RISK-CD-LOW") is None

    sdk.actions.invoke("CustomsDeclaration.begin_inspection", declaration_id="CD-LOW")
    sdk.actions.invoke("CustomsDeclaration.clear", declaration_id="CD-LOW")
    assert sdk.objects(CustomsDeclaration).get("CD-LOW").status == "cleared"

    # Exactly 10000.0 is the inclusive low-risk boundary (strict > comparison in the PIM).
    _create(runtime, "CD-BOUNDARY", 10_000.0)
    sdk.actions.invoke("CustomsDeclaration.submit", declaration_id="CD-BOUNDARY")
    assert sdk.objects(CustomsDeclaration).get("CD-BOUNDARY").risk_review_required is False


# ---------------------------------------------------------------------------
# 3. High-value risk review: Post-Commit push -> governed write-back -> closure
# ---------------------------------------------------------------------------
def test_high_value_risk_review_post_commit_push_and_governed_closure() -> None:
    runtime = build_runtime()
    sdk = _specialist(runtime)
    _create(runtime, "CD-HIGH", 15_000.0, broker_id="BROKER-SH-01")

    sdk.actions.invoke("CustomsDeclaration.submit", declaration_id="CD-HIGH")

    # The WorkItem was created inside the transaction and pushed AFTER commit to RoleRunner.
    assert any(
        entry["item_id"] == "RISK-CD-HIGH"
        and entry["to_target"] == "CustomsSpecialistRole"
        and entry["handler"] == "RoleRunner"
        for entry in runtime.dispatch_log
    )
    task = _admin(runtime).work_items.get("RISK-CD-HIGH")
    assert task is not None
    assert task.entity_type == "RiskReviewTask"
    assert task.to_target == "CustomsSpecialistRole"
    assert task.operation == "risk_review"
    assert task.status == "IN_PROGRESS"  # RoleRunner consumed the push and started it

    with pytest.raises(InvariantError) as exc_info:
        sdk.actions.invoke("CustomsDeclaration.begin_inspection", declaration_id="CD-HIGH")
    assert exc_info.value.code == "RISK_REVIEW_REQUIRED"

    sdk.actions.invoke(
        "CustomsDeclaration.complete_risk_review",
        declaration_id="CD-HIGH",
        approved=True,
        note="invoice + certificate of origin verified",
    )
    sdk.actions.invoke("CustomsDeclaration.begin_inspection", declaration_id="CD-HIGH")
    sdk.actions.invoke("CustomsDeclaration.clear", declaration_id="CD-HIGH")

    cleared = sdk.objects(CustomsDeclaration).get("CD-HIGH")
    assert cleared.status == "cleared"
    assert cleared.risk_review_passed is True

    # The internal specialist closes the inbox item; the broker-style backdoor never exists.
    sdk.work_items.complete("RISK-CD-HIGH", resolution="risk review approved by specialist")
    assert _admin(runtime).work_items.get("RISK-CD-HIGH").status == "COMPLETED"

    statuses = {entry["status"] for entry in runtime.ledger(limit=50)}
    assert statuses <= {"COMMITTED", "REJECTED"}
    assert "REJECTED" in statuses  # the premature begin_inspection is audited


# ---------------------------------------------------------------------------
# 4. External broker: zero-trust envelope, no OSDK, no internal writes
# ---------------------------------------------------------------------------
def test_counterparty_broker_gets_envelope_only_and_cannot_mutate_state() -> None:
    runtime = build_runtime()
    sdk = _specialist(runtime)
    _create(runtime, "CD-BROKER", 5_000.0, broker_id="BROKER-SH-01")
    sdk.actions.invoke("CustomsDeclaration.submit", declaration_id="CD-BROKER")

    item_id = sdk.actions.invoke(
        "CustomsDeclaration.request_broker_assistance",
        declaration_id="CD-BROKER",
        question="Please confirm certificate of origin",
    ).return_value
    assert item_id == "BROKER-CD-BROKER"

    item = _admin(runtime).work_items.get(item_id)
    assert item is not None
    assert item.to_target == "BrokerCounterparty"
    assert item.status == "COMPLETED"  # adapter's Post-Commit push completed the WorkItem
    assert "osdk" not in str(item.payload).lower()
    # The public payload only carries the declaration package; no runtime handle.
    assert set(item.payload) == {
        "declaration_id",
        "broker_id",
        "hs_code",
        "declared_value",
        "currency",
        "question",
    }

    adapter = runtime.get_binding(BrokerCounterparty)
    assert isinstance(adapter, CounterpartyAdapter)
    envelope = adapter.sent_envelopes[-1]
    assert envelope.envelope_id == item_id
    assert envelope.skill == "clarify_declaration"
    assert envelope.protocol == "open-ontology-rea-waist/v1"
    assert set(envelope.rea_payload) == set(item.payload)
    assert not any("sdk" in key.lower() or key.startswith("_") for key in envelope.rea_payload)
    assert "osdk" not in str(envelope.rea_payload).lower()

    terms = item.result_payload["terms"]
    assert item.result_payload["accepted"] is True
    assert terms["declaration_id"] == "CD-BROKER"
    assert terms["documents_complete"] is True

    # A counterparty has no internal Role and therefore no internal action permissions.
    broker_sdk = runtime.osdk(
        Actor(actor_id="counterparty:broker", role="BrokerCounterparty", rls_tags={"org": "CN-EAST"})
    )
    with pytest.raises(PermissionDeniedError) as submit_exc:
        broker_sdk.actions.invoke("CustomsDeclaration.submit", declaration_id="CD-BROKER")
    assert submit_exc.value.code == "PERMISSION_DENIED"

    with pytest.raises(GovernanceViolationError):
        broker_sdk.objects(CustomsDeclaration).get("CD-BROKER").status = "cleared"

    # The internal specialist remains the sole writer of the broker opinion.
    sdk.actions.invoke(
        "CustomsDeclaration.record_broker_opinion",
        declaration_id="CD-BROKER",
        opinion=terms["opinion"],
        documents_complete=bool(terms["documents_complete"]),
    )
    declaration = sdk.objects(CustomsDeclaration).get("CD-BROKER")
    assert declaration.broker_opinion == terms["opinion"]
    assert declaration.broker_documents_complete is True
    assert declaration.status == "submitted"


# ---------------------------------------------------------------------------
# 5. Clock deadline advancement + Post-Commit WorkItem push (zero polling)
# ---------------------------------------------------------------------------
def test_clock_deadline_advances_and_pushes_escalation_work_item() -> None:
    runtime = build_runtime()
    sdk = _specialist(runtime)

    jobs = [
        job
        for job in runtime.clock._jobs
        if getattr(job.action_ref, "__name__", job.action_ref) == CLOCK_SCAN_ACTION
    ]
    assert len(jobs) == 1
    assert jobs[0].interval == CLOCK_SCAN_INTERVAL

    _create(runtime, "CD-CLOCK", 9_000.0)
    sdk.actions.invoke(
        "CustomsDeclaration.submit",
        declaration_id="CD-CLOCK",
        inspection_due_at=PAST_DUE,
    )
    assert _admin(runtime).work_items.get("CUSTOMS-ESC-CD-CLOCK") is None

    fired = runtime.clock.advance_to(runtime.clock.now + CLOCK_SCAN_INTERVAL)
    assert len(fired) == 1
    assert fired[0].action == CLOCK_SCAN_ACTION
    assert fired[0].status == "COMMITTED"
    assert fired[0].return_value == 1

    escalation = _admin(runtime).work_items.get("CUSTOMS-ESC-CD-CLOCK")
    assert escalation is not None
    assert escalation.to_target == "CustomsSpecialistRole"
    assert escalation.operation == "overdue_inspection"
    assert escalation.status == "IN_PROGRESS"  # pushed Post-Commit to RoleRunner
    assert any(
        entry["item_id"] == "CUSTOMS-ESC-CD-CLOCK"
        and entry["to_target"] == "CustomsSpecialistRole"
        and entry["handler"] == "RoleRunner"
        for entry in runtime.dispatch_log
    )

    # The recurring Clock scan is idempotent: the same deadline never duplicates the WorkItem.
    again = runtime.clock.advance_to(runtime.clock.now + CLOCK_SCAN_INTERVAL)
    assert len(again) == 1
    assert again[0].return_value == 0
    assert (
        len(
            _admin(runtime)
            .objects(WorkItem)
            .where(operation="overdue_inspection")
            .all()
        )
        == 1
    )

    sdk.work_items.complete("CUSTOMS-ESC-CD-CLOCK", resolution="specialist acknowledged deadline")
    assert _admin(runtime).work_items.get("CUSTOMS-ESC-CD-CLOCK").status == "COMPLETED"


# ---------------------------------------------------------------------------
# 6. Same deterministic functions behind the 4 FDE MCP tools
# ---------------------------------------------------------------------------
_FLOW_STEPS = [
    _scenario_step(
        "create_customs_declaration",
        {
            "declaration_id": "CD-FLOW-LOW",
            "declared_value": 9000.0,
            "hs_code": "8504.40",
            "broker_id": "BROKER-SH-01",
        },
    ),
    _scenario_step(
        "CustomsDeclaration.submit",
        {"declaration_id": "CD-FLOW-LOW", "inspection_due_at": PAST_DUE},
    ),
    _scenario_step(
        "create_customs_declaration",
        {
            "declaration_id": "CD-FLOW-HIGH",
            "declared_value": 45000.0,
            "hs_code": "8504.40",
        },
    ),
    _scenario_step("CustomsDeclaration.submit", {"declaration_id": "CD-FLOW-HIGH"}),
    _scenario_step(
        "CustomsDeclaration.complete_risk_review",
        {"declaration_id": "CD-FLOW-HIGH", "approved": True, "note": "verified"},
    ),
    _scenario_step("CustomsDeclaration.begin_inspection", {"declaration_id": "CD-FLOW-HIGH"}),
    _scenario_step("CustomsDeclaration.clear", {"declaration_id": "CD-FLOW-HIGH"}),
    _scenario_step(
        "create_customs_declaration",
        {
            "declaration_id": "CD-FLOW-BROKER",
            "declared_value": 5000.0,
            "hs_code": "8504.40",
            "broker_id": "BROKER-SH-01",
        },
    ),
    _scenario_step("CustomsDeclaration.submit", {"declaration_id": "CD-FLOW-BROKER"}),
    _scenario_step(
        "CustomsDeclaration.request_broker_assistance",
        {"declaration_id": "CD-FLOW-BROKER", "question": "Please confirm origin"},
    ),
]

_REJECTION_STEPS = [
    _scenario_step(
        "create_customs_declaration",
        {
            "declaration_id": "CD-LEDGER-HIGH",
            "declared_value": 45000.0,
            "hs_code": "8504.40",
        },
    ),
    _scenario_step("CustomsDeclaration.submit", {"declaration_id": "CD-LEDGER-HIGH"}),
    # Must be rejected: high-value declaration has not passed risk review.
    _scenario_step("CustomsDeclaration.begin_inspection", {"declaration_id": "CD-LEDGER-HIGH"}),
]


def test_fde_tools_acceptance_zero_gap_push_clock_and_ledger() -> None:
    unbound = fde_tools.list_unbound_targets(MODULE)
    assert unbound["ready"] is True
    assert unbound["unbound_count"] == 0

    wiring = fde_tools.verify_wiring(MODULE)
    assert wiring["ok"] is True
    assert wiring["bound_roles"] == ["CustomsSpecialistRole"]
    assert wiring["bound_agents"] == ["BrokerCounterparty"]

    flow = fde_tools.verify_push_flow(MODULE, _FLOW_STEPS, advance_clock_seconds=3600)
    assert flow["all_steps_ok"] is True, [step for step in flow["steps"] if not step["ok"]]
    dispatched = {entry["to_target"] for entry in flow["dispatch_log"]}
    assert {"BrokerCounterparty", "CustomsSpecialistRole"} <= dispatched
    assert flow["clock_fired"]
    assert flow["clock_fired"][0]["action"] == CLOCK_SCAN_ACTION
    assert flow["clock_fired"][0]["status"] == "COMMITTED"
    assert flow["clock_fired"][0]["return_value"] == 1

    ledger = fde_tools.inspect_ledger(MODULE, _FLOW_STEPS, limit=100)
    assert ledger["count"] >= 1
    assert {entry["status"] for entry in ledger["entries"]} <= {"COMMITTED", "REJECTED"}

    # Falsification: a high-value declaration skipped past risk review is REJECTED and audited.
    rejected = fde_tools.inspect_ledger(MODULE, _REJECTION_STEPS, limit=100)
    assert any(
        entry["status"] == "REJECTED" and entry["error_code"] == "RISK_REVIEW_REQUIRED"
        for entry in rejected["entries"]
    )
