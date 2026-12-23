"""Deterministic unit tests for M1.5 pure-Python composable pattern library."""

from __future__ import annotations

import subprocess
import sys
from decimal import Decimal
from typing import ClassVar

import pytest

from openontology import Actor, Entity, Ontology, Ref, TxContext, action, field
from openontology.errors import InvariantError
from openontology.patterns import (
    bind_header_lines_invariant,
    bind_non_negative_ledger_invariant,
    bind_policy_effective_window_invariant,
    bind_recusal_invariant,
    bind_sod_invariant,
)
from openontology.runtime.engine import OntologyRuntime


def test_m15_patterns_zero_runtime_or_sqlalchemy_import() -> None:
    """Gate 1 purity: importing openontology.patterns must never load sqlalchemy or runtime."""
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys, openontology.patterns; "
                "bad = [m for m in sys.modules if m.startswith(('sqlalchemy', 'openontology.runtime'))]; "
                "assert not bad, f'Leaked runtime imports: {bad}'"
            ),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_m15_combinators_enforce_all_five_invariants() -> None:
    onto = Ontology("m15_test_onto")

    @onto.entity(kind="document")
    class Order(Entity):
        __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
            "draft": ("approved",),
            "approved": (),
        }
        order_id: str = field(primary_key=True)
        total_amount: Decimal = Decimal("0.00")
        created_by: str = ""
        approved_by: str = ""
        status: str = "draft"

        @action(roles=("admin",))
        def approve(self, tx: TxContext, *, approver: str) -> None:
            self.approved_by = approver
            self.status = "approved"

    @onto.entity(kind="document")
    class OrderLine(Entity):
        line_id: str = field(primary_key=True)
        order_id: Ref[Order]
        subtotal: Decimal = Decimal("0.00")

    @onto.entity(kind="ledger")
    class BondLedger(Entity):
        ledger_id: str = field(primary_key=True)
        available: Decimal = Decimal("0.00")
        locked: Decimal = Decimal("0.00")
        total: Decimal = Decimal("0.00")

        @action(roles=("admin",))
        def adjust(self, tx: TxContext, *, available: Decimal, locked: Decimal) -> None:
            self.available = available
            self.locked = locked

    @onto.entity(kind="document")
    class EvalScore(Entity):
        score_id: str = field(primary_key=True)
        expert_id: str = ""
        related_actors: str = ""
        status: str = "submitted"

    @onto.entity(kind="master")
    class RulePolicy(Entity):
        policy_id: str = field(primary_key=True)
        scope: str = "global"
        status: str = "draft"

    @onto.action(roles=("admin",))
    def seed_order(tx: TxContext, order_id: str, total: Decimal, line_amt: Decimal, creator: str) -> None:
        tx.add(Order(order_id=order_id, total_amount=total, created_by=creator, status="draft"))
        tx.add(OrderLine(line_id=f"{order_id}-L1", order_id=order_id, subtotal=line_amt))

    @onto.action(roles=("admin",))
    def seed_ledger(tx: TxContext, ledger_id: str, total: Decimal) -> None:
        tx.add(BondLedger(ledger_id=ledger_id, available=total, locked=Decimal("0.00"), total=total))

    @onto.action(roles=("admin",))
    def add_score(tx: TxContext, score_id: str, expert_id: str, related: str) -> None:
        tx.add(EvalScore(score_id=score_id, expert_id=expert_id, related_actors=related, status="submitted"))

    @onto.action(roles=("admin",))
    def add_policy(tx: TxContext, policy_id: str, scope: str, status: str) -> None:
        tx.add(RulePolicy(policy_id=policy_id, scope=scope, status=status))

    bind_header_lines_invariant(
        onto,
        header=Order,
        header_amount_field="total_amount",
        line=OrderLine,
        fk_field="order_id",
        line_amount_field="subtotal",
        active_states=("approved",),
    )
    bind_sod_invariant(
        onto,
        entity=Order,
        actor_fields=("created_by", "approved_by"),
        enforced_states=("approved",),
    )
    bind_non_negative_ledger_invariant(
        onto,
        ledger=BondLedger,
        balance_fields=("available", "locked"),
        max_field_pairs=(("locked", "total"),),
    )
    bind_recusal_invariant(
        onto,
        decision_entity=EvalScore,
        actor_field="expert_id",
        excluded_actors_field="related_actors",
        enforced_states=("submitted",),
    )
    bind_policy_effective_window_invariant(
        onto,
        policy_entity=RulePolicy,
        scope_field="scope",
        effective_status="effective",
        max_active_per_scope=1,
    )

    rt = OntologyRuntime(onto, db_url="sqlite:///:memory:", auto_dispatch=False)
    sdk = rt.osdk(Actor(actor_id="admin:1", role="admin", unmasked=True))

    # 1. Header-lines mismatch blocked on approval
    sdk.actions.invoke("seed_order", order_id="O1", total=Decimal("100.00"), line_amt=Decimal("80.00"), creator="u1")
    with pytest.raises(InvariantError) as ei:
        sdk.actions.invoke("Order.approve", order_id="O1", approver="u2")
    assert ei.value.code == "M15_HEADER_LINES_MISMATCH"

    # 2. SoD violation blocked when creator == approver
    sdk.actions.invoke("seed_order", order_id="O2", total=Decimal("100.00"), line_amt=Decimal("100.00"), creator="u1")
    with pytest.raises(InvariantError) as ei2:
        sdk.actions.invoke("Order.approve", order_id="O2", approver="u1")
    assert ei2.value.code == "M15_SOD_VIOLATION"
    # Distinct approver passes cleanly
    sdk.actions.invoke("Order.approve", order_id="O2", approver="u2")

    # 3. REA ledger non-negative & cap enforcement
    sdk.actions.invoke("seed_ledger", ledger_id="L1", total=Decimal("500.00"))
    with pytest.raises(InvariantError) as ei3:
        sdk.actions.invoke("BondLedger.adjust", ledger_id="L1", available=Decimal("-1.00"), locked=Decimal("0.00"))
    assert ei3.value.code == "M15_LEDGER_NEGATIVE_BALANCE"
    with pytest.raises(InvariantError) as ei4:
        sdk.actions.invoke("BondLedger.adjust", ledger_id="L1", available=Decimal("0.00"), locked=Decimal("600.00"))
    assert ei4.value.code == "M15_LEDGER_CAP_EXCEEDED"

    # 4. Conflict-of-interest recusal enforcement
    with pytest.raises(InvariantError) as ei5:
        sdk.actions.invoke("add_score", score_id="S1", expert_id="exp_7", related="exp_2, exp_7")
    assert ei5.value.code == "M15_RECUSAL_VIOLATION"
    sdk.actions.invoke("add_score", score_id="S2", expert_id="exp_9", related="exp_2, exp_7")

    # 5. Policy unique effective version per scope
    sdk.actions.invoke("add_policy", policy_id="P1", scope="CN", status="effective")
    with pytest.raises(InvariantError) as ei6:
        sdk.actions.invoke("add_policy", policy_id="P2", scope="CN", status="effective")
    assert ei6.value.code == "M15_POLICY_OVERLAP"
    sdk.actions.invoke("add_policy", policy_id="P3", scope="EU", status="effective")
