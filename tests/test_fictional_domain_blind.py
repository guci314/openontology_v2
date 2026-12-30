"""Architectural Gates (Zero-SQLAlchemy PIM, Zero-Vendor M2) & Fictional Domain Blind Test."""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path
from typing import Any, ClassVar, Sequence

from openontology import (
    Actor,
    Entity,
    InvariantError,
    Ontology,
    Ref,
    Role,
    TxContext,
    WorkItem,
    action,
    field,
    sop,
)
from openontology.runtime import LLMResponse, OntologyRuntime, ToolCall

ROOT = Path(__file__).resolve().parent.parent


def test_gate1_pim_dsl_and_m1_domain_zero_sqlalchemy_or_io_imports() -> None:
    """Gate 1: Both openontology/dsl.py (PIM) and M1 domains must have ZERO sqlalchemy/DB/IO imports."""
    forbidden_roots = {"sqlalchemy", "sqlite3", "psycopg", "requests", "httpx", "urllib", "os"}
    for target in (ROOT / "openontology" / "dsl.py", ROOT / "openontology" / "__init__.py", ROOT / "examples" / "_archive" / "o2c" / "domain" / "o2c_domain.py"):
        tree = ast.parse(target.read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        assert not (imported & forbidden_roots), f"Forbidden PIM imports in {target.name}: {imported & forbidden_roots}"

    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys, openontology, examples._archive.o2c.domain.o2c_domain; "
                "assert 'sqlalchemy' not in sys.modules, 'sqlalchemy leaked into PIM'; "
                "assert 'openontology.runtime' not in sys.modules, 'runtime leaked into PIM'; "
                "print('CLEAN_PIM')"
            ),
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    assert "CLEAN_PIM" in proc.stdout


def test_gate2_m2_kernel_zero_vendor_or_overlay_pollution() -> None:
    """Gate 2: M2 kernel contains zero ERP vendor identifiers and zero overlay tables."""
    forbidden_tokens = ("ontology_overlay", "OverlayBuilder", "__owned__", "odoo", "salesforce", "erpnext")
    for py_file in (ROOT / "openontology").rglob("*.py"):
        src = py_file.read_text(encoding="utf-8")
        for tok in forbidden_tokens:
            assert tok not in src, f"Forbidden token {tok!r} found in {py_file.relative_to(ROOT)}"


def test_fictional_domain_blind_m2_contract_with_auto_push_inbox() -> None:
    """Fictional domain (Starship / WarpCore / ChiefEngineer) runs end-to-end with zero polling."""
    fleet = Ontology("starfleet")

    @fleet.entity
    class Starship(Entity):
        ship_id: str = field(primary_key=True)
        name: str
        sector: str = "Alpha"

    @fleet.entity
    class WarpCore(Entity):
        __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
            "offline": ("online",),
            "online": ("overheated", "offline"),
            "overheated": ("offline",),
        }

        core_id: str = field(primary_key=True)
        ship_id: Ref[Starship]
        temperature: float = 20.0
        status: str = "offline"

        @action(roles=("ChiefEngineer",))
        def cool_down(self, *, delta: float) -> None:
            self.temperature = max(0.0, self.temperature - delta)
            if self.temperature <= 80.0 and self.status == "overheated":
                self.status = "offline"

    @fleet.entity
    class WarpRepairTask(WorkItem):
        core_id: Ref[WarpCore]

    @fleet.action(roles=("admin",))
    def commission_starship(tx: TxContext, ship_id: str, name: str, core_id: str) -> None:
        tx.add(Starship(ship_id=ship_id, name=name))
        tx.add(WarpCore(core_id=core_id, ship_id=ship_id, temperature=150.0, status="overheated"))

    @fleet.action(roles=("Captain", "admin"))
    def report_overheat(tx: TxContext, task_id: str, core_id: str) -> None:
        tx.add(
            WarpRepairTask(
                item_id=task_id,
                from_role="Captain",
                to_target="ChiefEngineer",
                summary=f"Cool {core_id} immediately",
                core_id=core_id,
                status="OPEN",
            )
        )

    @fleet.role
    class ChiefEngineer(Role):
        """Maintains starship warp core thermal stability."""

        allowed_actions = (WarpCore.cool_down, WorkItem.start, WorkItem.complete)

        @sop(trigger="WarpCore overheat alert")
        def emergency_cool(self) -> str:
            """Cool the overheated warp core below 80 degrees and close the repair task."""

    @fleet.invariant(code="CORE_TEMP_NON_NEGATIVE")
    def temp_non_negative(tx: TxContext) -> None:
        for core in tx.query(WarpCore):
            if core.temperature < 0:
                raise InvariantError("Negative temperature")

    runtime = OntologyRuntime(fleet)
    tables = runtime.list_tables()
    assert "starship" in tables
    assert "warp_core" in tables
    assert "warp_repair_task" in tables
    assert "sales_order" not in tables

    class _ScottyLLM:
        def __init__(self) -> None:
            self.called = 0

        def complete(
            self,
            *,
            system_prompt: str,
            messages: Sequence[dict[str, Any]],
            tools: Sequence[dict[str, Any]],
        ) -> LLMResponse:
            self.called += 1
            if self.called == 1:
                return LLMResponse(
                    tool_calls=(
                        ToolCall("WarpCore.cool_down", {"core_id": "WC-1", "delta": 90.0}),
                        ToolCall("WorkItem.complete", {"item_id": "TASK-1", "resolution": "Cooled to 60C"}),
                    )
                )
            return LLMResponse(text="Warp core stabilized.")

    # Bind ChiefEngineer Role once — no polling needed!
    runner = runtime.bind_role(ChiefEngineer, _ScottyLLM())
    admin_sdk = runtime.osdk(Actor(actor_id="starfleet:cmd", role="admin", unmasked=True))
    admin_sdk.actions.invoke(commission_starship, ship_id="NCC-1701", name="Enterprise", core_id="WC-1")

    # Committing WarpRepairTask automatically pushes to ChiefEngineer's inbox and triggers Scotty!
    admin_sdk.actions.invoke(report_overheat, task_id="TASK-1", core_id="WC-1")

    assert len(runner.traces) == 1
    assert runner.traces[0].work_item_status == "COMPLETED"
    core = admin_sdk.objects(WarpCore).get("WC-1")
    assert core is not None
    assert core.temperature == 60.0
    assert core.status == "offline"
