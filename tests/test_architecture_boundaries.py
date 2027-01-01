"""OpenOntology v4 Architectural Boundary Gates (v1-grade Fitness Functions + Negative Self-Tests).

Enforces structural invariants continuously across the entire codebase:
- Gate 1: Auto-discovered M1 domain PIM purity & core DSL zero-DB/zero-IO import boundary (+ negative self-test)
- Gate 2: Strict Layer Dependency Matrix & Module DAG (zero reverse-layer or cross-package private imports + negative self-test)
- Gate 3: Dynamic M1 industry vocabulary reverse scan across openontology/ code AST (+ negative self-test)
- Gate 4: Retired concept & ERP vendor regression ban across openontology/ (+ negative self-test)
- Gate 5: Core package anti-bloat line-count ceilings (prevents god-file growth)
- Gate 6: Git hygiene gate (no .env secrets, CRM backups, sqlite3 files, or node_modules tracked)
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
PKG_ROOT = REPO_ROOT / "openontology"
EXAMPLES_ROOT = REPO_ROOT / "examples"


# ---------------------------------------------------------------------------
# Helpers (shared by positive gates and negative self-tests)
# ---------------------------------------------------------------------------
_FORBIDDEN_PIM_IMPORT_ROOTS = frozenset(
    {
        "sqlalchemy",
        "sqlite3",
        "psycopg",
        "psycopg2",
        "pymysql",
        "asyncpg",
        "requests",
        "httpx",
        "aiohttp",
        "urllib",
        "socket",
        "subprocess",
        "os",
        "fastapi",
        "flask",
        "starlette",
    }
)


def _scan_pim_imports(source: str) -> set[str]:
    tree = ast.parse(source)
    bad: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root in _FORBIDDEN_PIM_IMPORT_ROOTS or alias.name.startswith("openontology.runtime"):
                    bad.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".")[0]
            if root in _FORBIDDEN_PIM_IMPORT_ROOTS or node.module.startswith("openontology.runtime"):
                bad.add(node.module)
    return bad


def _layer_of(rel_path: Path) -> str:
    parts = rel_path.with_suffix("").parts
    if len(parts) == 2 and parts[1] == "errors":
        return "errors"
    if len(parts) == 2 and parts[1] in ("dsl", "dsl_introspect", "dsl_mermaid", "dsl_mermaid_views", "world", "memory", "__init__"):
        return "dsl"
    if len(parts) == 2 and parts[1] == "serve":
        return "serve"
    if len(parts) >= 3 and parts[1] == "runtime":
        return "runtime"
    if len(parts) >= 3 and parts[1] == "mcp":
        return "mcp"
    return "other"


_ALLOWED_LAYER_DEPS: dict[str, set[str]] = {
    "errors": {"errors"},
    "dsl": {"errors", "dsl"},
    "runtime": {"errors", "dsl", "runtime"},
    "serve": {"errors", "dsl", "runtime", "serve"},
    "mcp": {"errors", "dsl", "runtime", "mcp"},
}


def _scan_layer_violations(rel_path: Path, source: str) -> list[str]:
    src_layer = _layer_of(rel_path)
    allowed = _ALLOWED_LAYER_DEPS.get(src_layer)
    if allowed is None:
        return []
    pkg_parts = list(rel_path.with_suffix("").parts[:-1])
    tree = ast.parse(source)
    violations: list[str] = []
    for node in ast.walk(tree):
        targets: list[str] = []
        if isinstance(node, ast.Import):
            targets = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                base = pkg_parts[: len(pkg_parts) - (node.level - 1)]
                mod_tail = node.module.split(".") if node.module else []
                full = ".".join(base + mod_tail)
                targets = [full]
            elif node.module:
                targets = [node.module]
        for tgt in targets:
            if tgt.startswith(("examples.", "examples", "qa.", "qa")):
                if tgt == "examples" or tgt.startswith("examples.") or tgt == "qa" or tgt.startswith("qa."):
                    violations.append(f"{rel_path}: forbidden dependency on {tgt!r}")
                    continue
            if not tgt.startswith("openontology."):
                continue
            tparts = tgt.split(".")
            if len(tparts) < 2:
                continue
            sub = tparts[1]
            tgt_layer = sub if sub in ("errors", "dsl", "runtime", "mcp", "serve") else "other"
            if tgt_layer != "other" and tgt_layer not in allowed:
                violations.append(f"{rel_path} ({src_layer}) -> {tgt} ({tgt_layer})")
            # Forbid importing underscore-private modules across subpackage boundaries
            if tgt_layer != src_layer and any(p.startswith("_") and not p.startswith("__") for p in tparts[2:]):
                violations.append(f"{rel_path} ({src_layer}) imports private cross-layer module {tgt!r}")
    return violations


def _extract_code_string_and_name_tokens(source: str) -> set[str]:
    """Collect string literals and identifier names from Python code AST, excluding docstrings."""
    tree = ast.parse(source)
    docstring_ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if (
                node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)
            ):
                docstring_ids.add(id(node.body[0].value))

    tokens: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            tokens.add(node.id)
        elif isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            tokens.add(node.name)
        elif isinstance(node, ast.Attribute):
            tokens.add(node.attr)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstring_ids:
            tokens.add(node.value)
    return tokens


def _discover_m1_domain_files() -> list[Path]:
    return sorted(EXAMPLES_ROOT.rglob("domain/*.py"))


def _discover_m1_entity_names() -> set[str]:
    names: set[str] = set()
    for path in _discover_m1_domain_files():
        if path.name == "__init__.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                for base in node.bases:
                    bname = base.id if isinstance(base, ast.Name) else (base.attr if isinstance(base, ast.Attribute) else "")
                    if bname in ("Entity", "WorkItem"):
                        names.add(node.name)
    return names


# ---------------------------------------------------------------------------
# Gate 1: Auto-discovered M1 PIM Purity & Core DSL Import Whitelist
# ---------------------------------------------------------------------------
def test_gate1_auto_discovered_m1_and_dsl_pim_purity() -> None:
    domain_files = [p for p in _discover_m1_domain_files() if p.name != "__init__.py"]
    assert len(domain_files) >= 6, f"Expected >=6 auto-discovered M1 domain files, got {len(domain_files)}"

    targets = [
        PKG_ROOT / "dsl.py",
        PKG_ROOT / "dsl_introspect.py",
        PKG_ROOT / "dsl_mermaid.py",
        PKG_ROOT / "dsl_mermaid_views.py",
        PKG_ROOT / "world.py",
        PKG_ROOT / "memory.py",
        PKG_ROOT / "__init__.py",
        PKG_ROOT / "errors.py",
        *domain_files,
    ]
    violations: list[str] = []
    for path in targets:
        bad = _scan_pim_imports(path.read_text(encoding="utf-8"))
        if bad:
            violations.append(f"{path.relative_to(REPO_ROOT)}: {sorted(bad)}")
    assert not violations, f"Gate 1 PIM purity violations: {violations}"

    # Subprocess verification: importing openontology + all M1 domains loads ZERO sqlalchemy/runtime
    mod_imports = ", ".join(
        ".".join(p.relative_to(REPO_ROOT).with_suffix("").parts) for p in domain_files
    )
    proc = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            (
                f"import sys, openontology, {mod_imports}; "
                "assert 'sqlalchemy' not in sys.modules, 'sqlalchemy leaked into PIM'; "
                "assert 'openontology.runtime' not in sys.modules, 'runtime leaked into PIM'; "
                "print('GATE1_CLEAN')"
            ),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    assert "GATE1_CLEAN" in proc.stdout

    # Negative self-test: synthetic domain importing sqlalchemy or runtime MUST be caught
    assert "sqlalchemy" in _scan_pim_imports("import sqlalchemy\n")
    assert "openontology.runtime" in _scan_pim_imports("from openontology.runtime import OntologyRuntime\n")


# ---------------------------------------------------------------------------
# Gate 2: Package Layer Dependency Matrix & Zero Cross-Layer Private Imports
# ---------------------------------------------------------------------------
def test_gate2_package_layer_dependency_dag() -> None:
    violations: list[str] = []
    for py_file in sorted(PKG_ROOT.rglob("*.py")):
        if "__pycache__" in py_file.parts:
            continue
        rel = py_file.relative_to(REPO_ROOT)
        violations.extend(_scan_layer_violations(rel, py_file.read_text(encoding="utf-8")))
    assert not violations, "Gate 2 layer dependency violations:\n" + "\n".join(violations)

    # Negative self-test: reverse import serve -> mcp._m0_worker or runtime -> mcp MUST be caught
    assert _scan_layer_violations(Path("openontology/serve.py"), "from .mcp._m0_worker import _build_persistent_runtime\n")
    assert _scan_layer_violations(Path("openontology/runtime/engine.py"), "from openontology.mcp import m0_tools\n")
    assert _scan_layer_violations(Path("openontology/dsl.py"), "from .runtime.engine import OntologyRuntime\n")


# ---------------------------------------------------------------------------
# Gate 3: Dynamic M1 Industry Vocabulary Reverse Scan
# ---------------------------------------------------------------------------
def test_gate3_dynamic_m1_industry_vocabulary_reverse_scan() -> None:
    m1_entities = _discover_m1_entity_names()
    # Exclude overly generic single English words that are legitimate meta-terms
    generic_meta = {"Order", "Item", "Task", "Ticket", "Record", "Product", "Document", "Account", "Customer"}
    specific_m1_entities = {n for n in m1_entities if n not in generic_meta and len(n) >= 6}
    assert {"RepairTicket", "AssetUnit", "DispatchWorkOrder", "SalesOrder", "CustomerProfile"} <= specific_m1_entities

    hits: list[str] = []
    for py_file in sorted(PKG_ROOT.rglob("*.py")):
        if "__pycache__" in py_file.parts:
            continue
        tokens = _extract_code_string_and_name_tokens(py_file.read_text(encoding="utf-8"))
        leaked = sorted(tokens & specific_m1_entities)
        if leaked:
            hits.append(f"{py_file.relative_to(REPO_ROOT)}: {leaked}")
    assert not hits, "Gate 3 M1 industry entity leakage into M2 kernel:\n" + "\n".join(hits)

    # Also scan M0 MCP App UI source files (plugins/antigravity-openontology/ui/src/) for M1 entity leakage
    import re

    ui_src_root = REPO_ROOT / "plugins" / "antigravity-openontology" / "ui" / "src"
    if ui_src_root.is_dir():
        ui_hits: list[str] = []
        for js_file in sorted(ui_src_root.glob("*.js")):
            text = js_file.read_text(encoding="utf-8")
            js_tokens = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", text))
            leaked_ui = sorted(js_tokens & specific_m1_entities)
            if leaked_ui:
                ui_hits.append(f"{js_file.relative_to(REPO_ROOT)}: {leaked_ui}")
        assert not ui_hits, "Gate 3 M1 industry entity leakage into M0 UI src:\n" + "\n".join(ui_hits)

    # Negative self-test: a kernel module embedding an M1 entity name in a dict MUST be caught
    fake_tokens = _extract_code_string_and_name_tokens('LABELS = {"RepairTicket": "报修工单"}\n')
    assert "RepairTicket" in (fake_tokens & specific_m1_entities)


# ---------------------------------------------------------------------------
# Gate 4: Retired Concepts & ERP Vendor Regression Ban
# ---------------------------------------------------------------------------
def test_gate4_retired_concepts_and_vendor_ban() -> None:
    forbidden_tokens = (
        "ontology_overlay",
        "OverlayBuilder",
        "__owned__",
        "ingest_perception",
        "odoo",
        "salesforce",
        "erpnext",
    )
    hits: list[str] = []
    for py_file in sorted(PKG_ROOT.rglob("*.py")):
        if "__pycache__" in py_file.parts:
            continue
        code_tokens = {t.lower() for t in _extract_code_string_and_name_tokens(py_file.read_text(encoding="utf-8"))}
        for tok in forbidden_tokens:
            low = tok.lower()
            if any(low in ct for ct in code_tokens):
                hits.append(f"{py_file.relative_to(REPO_ROOT)}: {tok}")
    assert not hits, f"Gate 4 retired/vendor token regression: {hits}"

    # Negative self-test: code referencing a retired concept or vendor token MUST be caught
    fake_toks = {t.lower() for t in _extract_code_string_and_name_tokens('tbl = "ontology_overlay"\ndef ingest_perception(): pass\n')}
    assert any("ontology_overlay" in t for t in fake_toks)
    assert any("ingest_perception" in t for t in fake_toks)


# ---------------------------------------------------------------------------
# Gate 5: Core Package Anti-Bloat Line Ceilings
# ---------------------------------------------------------------------------
def test_gate5_core_anti_bloat_line_ceilings() -> None:
    ceilings = {
        PKG_ROOT / "dsl.py": 4200,
        PKG_ROOT / "runtime" / "engine.py": 2600,
        PKG_ROOT / "mcp" / "_m0_worker.py": 3100,
        REPO_ROOT / "plugins" / "antigravity-openontology" / "ui" / "src" / "renderer.js": 3300,
    }
    for path, limit in ceilings.items():
        lines = len(path.read_text(encoding="utf-8").splitlines())
        assert lines <= limit, f"{path.relative_to(REPO_ROOT)} exceeded anti-bloat ceiling: {lines} > {limit}"


# ---------------------------------------------------------------------------
# Gate 6: Git Hygiene — No Secrets, Backups, DBs, or node_modules Tracked
# ---------------------------------------------------------------------------
def test_gate6_git_hygiene_no_secrets_or_db_tracked() -> None:
    if not (REPO_ROOT / ".git").exists():
        pytest.skip("Not a git checkout")
    proc = subprocess.run(
        ["git", "ls-files"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    tracked = proc.stdout.splitlines()
    bad: list[str] = []
    for f in tracked:
        if (
            f == ".env"
            or f.startswith(".env.")
            or f.startswith(".openontology/")
            or f.endswith((".sqlite", ".sqlite3", ".db"))
            or "node_modules/" in f
            or ".egg-info/" in f
        ):
            bad.append(f)
    assert not bad, f"Gate 6 sensitive/generated files tracked in git: {bad}"
