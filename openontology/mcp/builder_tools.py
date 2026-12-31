"""Layer 1 Headless Builder MCP — 5 deterministic, stateless tools for constructing PIM Brains.

Zero draft AST state synchronization bugs: Python PIM source code is always the single source of truth.
Tools:
1. ``list_ontologies``   -- Discover & summarize all ontologies under a parent directory
2. ``inspect_ontology``  -- 2x2 summary, OpenAPI 3.1, A2A Agent Cards, MCP Tools, Mermaid
3. ``check_pim_gates``   -- AST & subprocess Gate 1 (zero SQLAlchemy/IO), Gate 4 (trust), Gate 5 (anti-side-channel), FSM liveness
4. ``simulate_scenario`` -- In-memory OntologyRuntime sandbox replay + optional SAVEPOINT dry-run
5. ``run_domain_tests``  -- Execute deterministic pytest suite for the domain
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
import inspect
import json
import os
import subprocess
import sys
import textwrap
import types
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..dsl import Actor, Ontology, WorkItem
from ..runtime import (
    BrainScenario,
    BrainSimulator,
    OntologyRuntime,
    resolve_simulation_model,
)
from ..runtime.loader import load_fresh_runtime_module
from .protocol import MCPServer
from ._isolated import build_pythonpath, infer_project_root, make_isolated_handler

_FORBIDDEN_PIM_IMPORTS = frozenset(
    {
        "sqlalchemy",
        "sqlite3",
        "psycopg",
        "psycopg2",
        "pymysql",
        "asyncpg",
        "requests",
        "httpx",
        "urllib",
        "aiohttp",
        "socket",
        "subprocess",
        "os",
        "fastapi",
        "flask",
        "starlette",
    }
)
_FORBIDDEN_SUBPROCESS_MODULES = (
    "sqlalchemy",
    "openontology.runtime",
    "sqlite3",
    "psycopg",
    "psycopg2",
    "pymysql",
    "asyncpg",
    "requests",
    "httpx",
    "aiohttp",
    "urllib.request",
    "fastapi",
    "flask",
    "starlette",
)


def _resolve_module_and_path(module_or_path: str) -> tuple[Any, Path | None]:
    mod = load_fresh_runtime_module(module_or_path)
    mod_file = getattr(mod, "__file__", None)
    return mod, Path(mod_file).resolve() if mod_file else None


def _collect_ancestor_ids(onto: Ontology) -> set[int]:
    seen: set[int] = set()
    stack = list(onto.parents)
    while stack:
        cur = stack.pop()
        cid = id(cur)
        if cid not in seen:
            seen.add(cid)
            stack.extend(cur.parents)
    return seen


def _find_ontology(mod: Any, attr: str | None = None) -> Ontology:
    if attr:
        obj = getattr(mod, attr)
        if not isinstance(obj, Ontology):
            raise TypeError(f"Attribute {attr!r} is not an Ontology instance")
        return obj

    unique_by_id: dict[int, tuple[str, Ontology]] = {}
    for k, v in vars(mod).items():
        if isinstance(v, Ontology) and id(v) not in unique_by_id:
            unique_by_id[id(v)] = (k, v)

    if not unique_by_id:
        raise ValueError(f"No Ontology instance found in module {mod.__name__!r}")
    if len(unique_by_id) == 1:
        return next(iter(unique_by_id.values()))[1]

    # When a child domain imports its base Ontology (e.g. `from o2c_domain import o2c`) and defines
    # `retail = Ontology("retail_o2c", extends=(o2c,))`, resolve unambiguously to the unique leaf.
    ancestor_ids: set[int] = set()
    for _, onto in unique_by_id.values():
        ancestor_ids.update(_collect_ancestor_ids(onto))
    leaves = [(k, o) for oid, (k, o) in unique_by_id.items() if oid not in ancestor_ids]
    if len(leaves) == 1:
        return leaves[0][1]

    names = [k for k, _ in leaves] or [k for k, _ in unique_by_id.values()]
    raise ValueError(f"Multiple Ontology instances found {names}; specify attr='...'")


def _check_fsm_liveness(
    entity_name: str,
    transitions: dict[str, tuple[str, ...]],
    *,
    entity_kind: str | None = None,
) -> list[str]:
    issues: list[str] = []
    if not transitions:
        return issues
    states = set(transitions.keys())
    for src, dsts in transitions.items():
        for dst in dsts:
            if dst not in states:
                issues.append(f"{entity_name}: transition {src!r} -> {dst!r} targets undeclared state")
    terminals = {st for st, dsts in transitions.items() if not dsts}
    if not terminals:
        # Master-data entities legitimately support reversible operational lifecycles (e.g., active <-> suspended/inactive)
        if entity_kind == "master" and len(states) >= 2 and all(len(dsts) > 0 for dsts in transitions.values()):
            return issues
        issues.append(
            f"{entity_name}: FSM has no terminal state (pure cycle deadlock across {sorted(states)})"
        )
    else:
        can_finish = set(terminals)
        changed = True
        while changed:
            changed = False
            for st, dsts in transitions.items():
                if st not in can_finish and any(d in can_finish for d in dsts):
                    can_finish.add(st)
                    changed = True
        traps = sorted(states - can_finish)
        if traps:
            issues.append(f"{entity_name}: dead-end trap states with no path to terminal {traps}")
    return issues


def _collect_str_constants(node: ast.AST) -> set[str]:
    out: set[str] = set()
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        out.add(node.value)
    elif isinstance(node, ast.IfExp):
        out.update(_collect_str_constants(node.body))
        out.update(_collect_str_constants(node.orelse))
    return out


def _check_fsm_transition_implementations(onto: Any, entity_name: str, ecls: type[Any]) -> list[str]:
    """Ensure every declared FSM destination state has at least one @action (own or cross-entity) or Service.@op assigning it."""
    transitions = getattr(ecls, "__oo_transitions__", None) or {}
    if not transitions or entity_name in ("WorkItem", "WorkItemGroup"):
        return []
    status_field = getattr(ecls, "__oo_status_field__", "status")
    assigned_states: set[str] = set()
    dynamic_assign = False
    for aspec in onto.actions.values():
        is_cross_entity = aspec.entity_cls is not None and not issubclass(ecls, aspec.entity_cls)
        owner_cls = getattr(aspec, "service_cls", None) or aspec.entity_cls
        # Collect ASTs of the entrypoint plus any reachable private same-class helpers self._* / cls._*
        fn_queue: list[Any] = [aspec.fn]
        seen_fns: set[int] = set()
        parsed_trees: list[ast.AST] = []
        combined_src_parts: list[str] = []
        while fn_queue:
            cur_fn = fn_queue.pop(0)
            if cur_fn is None or id(cur_fn) in seen_fns:
                continue
            seen_fns.add(id(cur_fn))
            try:
                cur_src = textwrap.dedent(inspect.getsource(cur_fn))
                cur_tree = ast.parse(cur_src)
            except (OSError, TypeError, SyntaxError):
                if cur_fn is aspec.fn:
                    return []  # Cannot statically prove missing edge when source unavailable
                continue
            combined_src_parts.append(cur_src)
            parsed_trees.append(cur_tree)
            if owner_cls is not None:
                for node in ast.walk(cur_tree):
                    if (
                        isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Attribute)
                        and isinstance(node.func.value, ast.Name)
                        and node.func.value.id in ("self", "cls")
                        and node.func.attr.startswith("_")
                        and not node.func.attr.startswith("__")
                    ):
                        helper = getattr(owner_cls, node.func.attr, None)
                        if callable(helper) and id(helper) not in seen_fns:
                            fn_queue.append(helper)
        combined_src = "\n".join(combined_src_parts)
        if (aspec.entity_cls is None or is_cross_entity) and entity_name not in combined_src:
            continue
        for tree in parsed_trees:
            for node in ast.walk(tree):
                if isinstance(node, ast.Assign):
                    for tgt in node.targets:
                        if isinstance(tgt, ast.Attribute) and tgt.attr == status_field:
                            # On a cross-entity @action, skip `self.status = ...` (belongs to the other entity!)
                            if is_cross_entity and isinstance(tgt.value, ast.Name) and tgt.value.id == "self":
                                continue
                            consts = _collect_str_constants(node.value)
                            if consts:
                                assigned_states.update(consts)
                            else:
                                dynamic_assign = True
                elif (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "setattr"
                    and len(node.args) >= 3
                    and isinstance(node.args[1], ast.Constant)
                    and node.args[1].value == status_field
                ):
                    if is_cross_entity and isinstance(node.args[0], ast.Name) and node.args[0].id == "self":
                        continue
                    consts = _collect_str_constants(node.args[2])
                    if consts:
                        assigned_states.update(consts)
                    else:
                        dynamic_assign = True
    if dynamic_assign:
        return []
    incoming: dict[str, list[str]] = {}
    for src_st, dsts in transitions.items():
        for dst in dsts:
            incoming.setdefault(dst, []).append(src_st)
    issues: list[str] = []
    for dst, srcs in sorted(incoming.items()):
        if dst not in assigned_states:
            issues.append(
                f"{entity_name}: declared FSM target state {dst!r} (from {sorted(srcs)}) "
                f"has no @action or Service.@op mutating '.{status_field} = {dst!r}'"
            )
    return issues


# -- Tool Pydantic Input Schemas -------------------------------------------
class ListOntologiesParams(BaseModel):
    root_dir: str = Field(
        description="Absolute path to the parent workspace directory containing ontology subdirectories (e.g. '<cwd>')"
    )


class InspectOntologyParams(BaseModel):
    module_path: str = Field(description="Python module name (e.g. 'examples.o2c.domain.o2c_domain') or path to .py file")
    attr: str | None = Field(default=None, description="Optional attribute name of the Ontology instance")


class CheckPimGatesParams(BaseModel):
    module_path: str = Field(description="Python module name or path to .py file")
    attr: str | None = Field(default=None, description="Optional attribute name of the Ontology instance")
    check_subprocess_isolation: bool = Field(
        default=True,
        description="Verify in a clean subprocess that importing this PIM module never loads sqlalchemy or runtime",
    )


class ScenarioStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    actor_id: str = "sim:actor"
    role: str = "admin"
    rls_tags: dict[str, str] = Field(default_factory=dict)
    unmasked: bool = False
    action: str
    params: dict[str, Any] = Field(default_factory=dict)
    advance_clock_seconds: int = Field(
        default=0,
        ge=0,
        description="Optional virtual clock seconds to advance AFTER this step (triggers SLA/scheduled rules)",
    )
    expect_error_code: str | None = Field(
        default=None,
        description="Optional expected error_code for negative/rollback assertion (step passes iff this exact code is raised)",
    )


class SimulateScenarioParams(BaseModel):
    module_path: str = Field(description="Python module name or path to .py file")
    attr: str | None = None
    steps: list[ScenarioStep]
    dry_run_last: bool = Field(default=False, description="Run the final step as a SAVEPOINT dry_run")
    initial_clock: str | None = Field(
        default=None,
        description="Optional ISO-8601 UTC starting timestamp for the deterministic virtual clock",
    )
    advance_clock_seconds: int = Field(
        default=0,
        ge=0,
        description="Optional virtual clock seconds to advance after all steps complete",
    )


class RunDomainTestsParams(BaseModel):
    test_path: str = Field(description="Path to pytest file or directory")


class RunBrainSimulationParams(BaseModel):
    module_path: str = Field(description="Python module name or absolute path to PIM .py file (zero runtime/ required)")
    attr: str | None = Field(default=None, description="Optional attribute name of the Ontology instance")
    scenarios: list[BrainScenario] = Field(
        description="Enumerated simulation branches: natural-language prompt + external ServiceInterface/AgentInterface outcomes"
    )
    snapshot_db_path: str | None = Field(
        default=None,
        description="Optional live SQLite brain.sqlite3 path to clone via online sqlite3.backup() for runtime What-If simulation",
    )
    model: str | None = Field(default=None, description="Optional LLM model name (defaults to OO_SIM_MODEL / DEEPSEEK_MODEL / OPENAI_MODEL)")
    base_url: str | None = Field(default=None, description="Optional OpenAI-compatible base_url")
    api_key: str | None = Field(default=None, description="Optional API key (defaults to env vars / ~/.dsh/.env)")
    max_concurrency: int = Field(default=3, ge=1, le=8, description="Max scenarios to run concurrently")


_SKIP_DIR_NAMES = frozenset(
    {".git", ".hg", ".svn", ".venv", "venv", "__pycache__", ".pytest_cache", "node_modules", ".mypy_cache", ".ruff_cache"}
)


def _file_defines_ontology(py_file: Path) -> bool:
    """Fast static AST probe: returns True iff the file instantiates ``Ontology(...)``."""
    try:
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return False

    imports_ontology = False
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("openontology"):
            if any(alias.name in ("Ontology", "*") for alias in node.names):
                imports_ontology = True
        elif isinstance(node, ast.Import):
            if any(alias.name == "openontology" for alias in node.names):
                imports_ontology = True
    if not imports_ontology:
        return False

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            if (isinstance(fn, ast.Name) and fn.id == "Ontology") or (
                isinstance(fn, ast.Attribute) and fn.attr == "Ontology"
            ):
                return True
    return False


def _file_defines_build_runtime(py_file: Path) -> bool:
    """Fast static AST probe: returns True iff the file defines ``def build_runtime(...)``."""
    try:
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return False
    return any(isinstance(node, ast.FunctionDef) and node.name == "build_runtime" for node in tree.body)


def _scan_ontology_dir(onto_dir: Path) -> tuple[list[Path], list[Path], list[Path]]:
    """Find PIM domain files, Runtime assembly files, and test files inside one ontology folder."""
    domain_files: list[Path] = []
    runtime_files: list[Path] = []
    test_files: list[Path] = []

    def _is_candidate_py(p: Path) -> bool:
        return p.is_file() and p.suffix == ".py" and p.name != "__init__.py" and not p.name.startswith(".")

    def _is_test_py(p: Path) -> bool:
        return p.name.startswith("test_") or p.name.endswith("_test.py")

    # 1. Domain candidates: <onto>/domain/**/*.py and top-level <onto>/*.py
    domain_sub = onto_dir / "domain"
    if domain_sub.is_dir():
        for p in sorted(domain_sub.rglob("*.py")):
            if any(part in _SKIP_DIR_NAMES for part in p.relative_to(onto_dir).parts):
                continue
            if _is_candidate_py(p) and not _is_test_py(p) and _file_defines_ontology(p):
                domain_files.append(p.resolve())
    for p in sorted(onto_dir.glob("*.py")):
        if _is_candidate_py(p) and not _is_test_py(p) and not p.name.endswith("_runtime.py"):
            if _file_defines_ontology(p) and p.resolve() not in domain_files:
                domain_files.append(p.resolve())

    # 2. Runtime candidates: <onto>/runtime/**/*.py and top-level <onto>/*_runtime.py
    runtime_sub = onto_dir / "runtime"
    if runtime_sub.is_dir():
        for p in sorted(runtime_sub.rglob("*.py")):
            if any(part in _SKIP_DIR_NAMES for part in p.relative_to(onto_dir).parts):
                continue
            if _is_candidate_py(p) and not _is_test_py(p) and _file_defines_build_runtime(p):
                runtime_files.append(p.resolve())
    for p in sorted(onto_dir.glob("*_runtime.py")):
        if _is_candidate_py(p) and _file_defines_build_runtime(p) and p.resolve() not in runtime_files:
            runtime_files.append(p.resolve())

    # 3. Test files: <onto>/tests/**/test_*.py
    tests_sub = onto_dir / "tests"
    if tests_sub.is_dir():
        for p in sorted(tests_sub.rglob("*.py")):
            if any(part in _SKIP_DIR_NAMES for part in p.relative_to(onto_dir).parts):
                continue
            if _is_candidate_py(p) and _is_test_py(p):
                test_files.append(p.resolve())

    return domain_files, runtime_files, test_files


def list_ontologies(root_dir: str) -> dict[str, Any]:
    """Discover and summarize all ontologies inside a parent workspace directory."""
    root = Path(root_dir).resolve()
    if not root.exists() or not root.is_dir():
        raise FileNotFoundError(f"root_dir does not exist or is not a directory: {root}")

    candidate_dirs: list[Path] = []
    # Check if root itself holds a direct ontology (e.g. root/domain/*.py or root/*.py)
    root_domains, _, _ = _scan_ontology_dir(root)
    if root_domains:
        candidate_dirs.append(root)

    # Scan immediate subdirectories of root (standard parent-of-ontologies layout)
    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.name in _SKIP_DIR_NAMES or child.name.startswith("."):
            continue
        # Skip standard single-project package dirs when root itself was already detected
        if root in candidate_dirs and child.name in ("domain", "runtime", "tests", "openontology"):
            continue
        if child.name == "openontology":
            continue
        candidate_dirs.append(child)

    entries: list[dict[str, Any]] = []
    seen_domain_files: set[Path] = set()

    for onto_dir in candidate_dirs:
        domain_files, runtime_files, test_files = _scan_ontology_dir(onto_dir)
        if not domain_files:
            continue
        # Evict cached top-level 'domain'/'runtime' packages before switching sibling ontology folders
        for mod_k in [k for k in sys.modules if k in ("domain", "runtime") or k.startswith(("domain.", "runtime."))]:
            sys.modules.pop(mod_k, None)
        onto_dir_str = str(onto_dir)
        if onto_dir_str in sys.path:
            sys.path.remove(onto_dir_str)
        sys.path.insert(0, onto_dir_str)
        for dom_file in domain_files:
            if dom_file in seen_domain_files:
                continue
            seen_domain_files.add(dom_file)
            rel_slug = "." if onto_dir == root else onto_dir.name
            item: dict[str, Any] = {
                "slug": rel_slug,
                "ontology_dir": str(onto_dir),
                "domain_file": str(dom_file),
                "runtime_files": [str(p) for p in runtime_files],
                "test_files": [str(p) for p in test_files],
                "has_runtime": len(runtime_files) > 0,
            }
            try:
                mod, _ = _resolve_module_and_path(str(dom_file))
                onto = _find_ontology(mod)
                desc = onto.describe()
                item.update(
                    {
                        "name": desc["name"],
                        "entities": sorted(desc["entities"].keys()),
                        "services": sorted(desc.get("services", {}).keys()),
                        "public_services": sorted(
                            k for k, v in desc.get("services", {}).items() if v.get("public")
                        ),
                        "roles": sorted(desc["roles"].keys()),
                        "public_roles": sorted(
                            k for k, v in desc.get("roles", {}).items() if v.get("public")
                        ),
                        "service_interfaces": sorted(desc["service_interfaces"].keys()),
                        "agent_interfaces": sorted(desc["agent_interfaces"].keys()),
                        "invariants": sorted(desc["invariants"]),
                        "status": "ok",
                    }
                )
            except Exception as exc:
                item.update(
                    {
                        "name": dom_file.stem,
                        "status": "error",
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
            entries.append(item)

    return {
        "root_dir": str(root),
        "count": len(entries),
        "ontologies": entries,
    }


# -- Deterministic Tool Implementations ------------------------------------
def inspect_ontology(module_path: str, attr: str | None = None) -> dict[str, Any]:
    mod, _ = _resolve_module_and_path(module_path)
    onto = _find_ontology(mod, attr)
    summary = onto.describe()
    summary["mermaid"] = onto.to_mermaid()
    return summary


def check_pim_gates(
    module_path: str,
    attr: str | None = None,
    check_subprocess_isolation: bool = True,
) -> dict[str, Any]:
    violations: list[dict[str, str]] = []
    candidate = Path(module_path)
    source_path: Path | None = candidate.resolve() if (candidate.suffix == ".py" and candidate.exists()) else None

    if source_path is None:
        spec = importlib.util.find_spec(module_path)
        if spec and spec.origin and spec.origin.endswith(".py"):
            source_path = Path(spec.origin).resolve()

    # Gate 1A: Static AST import purity check (BEFORE importing; scans entire domain package for onto.module splits)
    def _scan_ast_purity(py_file: Path) -> None:
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
                if node.module.startswith("openontology.runtime"):
                    violations.append(
                        {"gate": "Gate1_PIM_Purity", "detail": f"{py_file.name}: Forbidden import from {node.module}"}
                    )
        bad_roots = sorted(imported & _FORBIDDEN_PIM_IMPORTS)
        if bad_roots:
            violations.append(
                {"gate": "Gate1_PIM_Purity", "detail": f"{py_file.name}: Forbidden IO/DB imports: {bad_roots}"}
            )

    if source_path is not None and source_path.exists():
        scanned_files: set[Path] = set()
        in_pkg = source_path.name == "__init__.py" or (source_path.parent / "__init__.py").is_file()

        def _scan_with_deps(py_file: Path) -> None:
            resolved = py_file.resolve()
            if resolved in scanned_files or not resolved.is_file():
                return
            scanned_files.add(resolved)
            _scan_ast_purity(resolved)
            if not in_pkg:
                return
            # Inside a package, follow relative/local imports (including test_*.py helper modules)
            try:
                tree = ast.parse(resolved.read_text(encoding="utf-8"))
            except (OSError, SyntaxError, UnicodeDecodeError):
                return
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.level and node.level >= 1:
                    base_dir = resolved.parent
                    for _ in range(node.level - 1):
                        base_dir = base_dir.parent
                    if node.module:
                        target_base = base_dir.joinpath(*node.module.split("."))
                        for cand in (target_base.with_suffix(".py"), target_base / "__init__.py"):
                            if cand.is_file():
                                _scan_with_deps(cand)
                    for alias in node.names:
                        if alias.name != "*":
                            cand_py = base_dir / f"{alias.name}.py"
                            if cand_py.is_file():
                                _scan_with_deps(cand_py)

        _scan_with_deps(source_path)
        # When domain is a package (contains __init__.py), recursively scan ALL package .py files regardless of folder name
        if in_pkg:
            parent_dir = source_path.parent
            for sib in sorted(parent_dir.rglob("*.py")):
                rel_parts = sib.relative_to(parent_dir).parts
                if any(part in _SKIP_DIR_NAMES or part == "tests" for part in rel_parts[:-1]):
                    continue
                _scan_with_deps(sib)

    # Gate 1B: Clean subprocess check ensuring sqlalchemy/runtime/DB/HTTP drivers never load transitively
    if check_subprocess_isolation and not violations and source_path is not None:
        project_root = infer_project_root(source_path)
        sub_env = dict(os.environ)
        sub_env["PYTHONPATH"] = build_pythonpath(project_root)
        check_code = (
            "import importlib, json, re, sys, types\n"
            "from pathlib import Path\n"
            f"src_path = Path({str(source_path)!r}).resolve()\n"
            "src_text = src_path.read_text(encoding='utf-8')\n"
            "pkg_parts = []\n"
            "cur = src_path.parent\n"
            "while (cur / '__init__.py').is_file():\n"
            "    pkg_parts.append(cur.name)\n"
            "    if cur.parent == cur:\n"
            "        break\n"
            "    cur = cur.parent\n"
            "pkg_parts.reverse()\n"
            "if str(cur) not in sys.path:\n"
            "    sys.path.insert(0, str(cur))\n"
            "try:\n"
            "    if pkg_parts and (src_path.name == '__init__.py' or re.search(r'^\\s*from\\s+\\.', src_text, re.M)):\n"
            "        dotted = '.'.join(pkg_parts) if src_path.name == '__init__.py' else '.'.join(pkg_parts + [src_path.stem])\n"
            "        importlib.import_module(dotted)\n"
            "    else:\n"
            "        mod = types.ModuleType('_pim_probe')\n"
            "        mod.__file__ = str(src_path)\n"
            "        sys.modules['_pim_probe'] = mod\n"
            "        exec(compile(src_text, str(src_path), 'exec'), mod.__dict__)\n"
            "except Exception as exc:\n"
            "    print('ERR_JSON:' + json.dumps({'type': type(exc).__name__, 'code': getattr(exc, 'code', ''), 'message': str(exc)}, ensure_ascii=False))\n"
            "    raise SystemExit(2)\n"
            f"forbidden = {_FORBIDDEN_SUBPROCESS_MODULES!r}\n"
            "leaks = [m for m in forbidden if m in sys.modules]\n"
            "print('LEAKS:' + ','.join(leaks))\n"
        )
        proc = subprocess.run(
            [sys.executable, "-B", "-c", check_code],
            cwd=str(project_root),
            env=sub_env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        if proc.returncode != 0:
            err_info: dict[str, str] | None = None
            for line in proc.stdout.splitlines():
                if line.startswith("ERR_JSON:"):
                    try:
                        err_info = json.loads(line[len("ERR_JSON:"):])
                    except Exception:
                        err_info = None
                    break
            if err_info is not None:
                etype = err_info.get("type", "")
                ecode = err_info.get("code", "")
                emsg = err_info.get("message", "")
                if etype == "SideChannelViolationError" or ecode == "MASKED_FIELD_INDEXED":
                    gate = "Gate5_AntiSideChannel"
                elif ecode in {
                    "PUBLIC_SERVICE_ENTITY_LEAK",
                    "INCOMPLETE_SERVICE_IMPLEMENTATION",
                    "CONTRACT_SIGNATURE_MISMATCH",
                    "INCOMPLETE_AGENT_IMPLEMENTATION",
                    "CONTRACT_IMPL_MUST_BE_PUBLIC",
                }:
                    gate = "Gate6_PublicBoundary"
                elif ecode == "INVALID_TRUST_BOUNDARY" or (
                    "trust" in emsg.lower() and ("organ" in emsg.lower() or "counterparty" in emsg.lower())
                ):
                    gate = "Gate4_TrustBoundary"
                else:
                    gate = "Gate1_Subprocess_Import"
                detail = f"[{ecode}] {emsg}" if ecode else f"{etype}: {emsg}"
                violations.append({"gate": gate, "detail": detail})
            else:
                violations.append({"gate": "Gate1_Subprocess_Import", "detail": proc.stderr.strip()})
        else:
            for line in proc.stdout.splitlines():
                if line.startswith("LEAKS:") and line != "LEAKS:":
                    violations.append(
                        {"gate": "Gate1_Runtime_Leak", "detail": f"Leaked modules into PIM import: {line[6:]}"}
                    )

    # Load Ontology for structural checks (FSM liveness, Gate 4 trust, Gate 5 anti-side-channel)
    if not violations:
        mod, _ = _resolve_module_and_path(module_path)
        onto = _find_ontology(mod, attr)
        warnings: list[dict[str, str]] = []
        for ename, ecls in onto.entities.items():
            for issue in _check_fsm_liveness(
                ename,
                ecls.__oo_transitions__,
                entity_kind=onto.resolve_entity_kind(ename),
            ):
                violations.append({"gate": "FSM_Liveness", "detail": issue})
            for issue in _check_fsm_transition_implementations(onto, ename, ecls):
                warnings.append({"gate": "FSM_Edge_Reachability", "detail": issue})
            overlap = sorted(ecls.__oo_masked__ & ecls.__oo_indexed__)
            if overlap:
                violations.append({"gate": "Gate5_AntiSideChannel", "detail": f"{ename} indexes masked {overlap}"})
        for aname, aspec in onto.agent_interfaces.items():
            if aspec.trust is not None and aspec.trust not in ("organ", "counterparty"):
                violations.append({"gate": "Gate4_TrustBoundary", "detail": f"{aname} invalid trust {aspec.trust!r}"})
        for sname, sspec in onto.services.items():
            if sspec.public and not sspec.operations:
                violations.append(
                    {"gate": "Gate6_PublicBoundary", "detail": f"Public Service {sname} exposes zero @op operations"}
                )

        # Gate 7: Governance Integrity (dangling Role.allowed_actions, Role.can_delegate_to, Action.roles advisory)
        valid_targets = set(onto.roles.keys()) | set(onto.agent_interfaces.keys()) | set(onto.service_interfaces.keys())
        valid_action_actors = valid_targets | {"admin", "__public__", "ClockDaemon", "system"}
        for rname, rspec in onto.roles.items():
            for act_ref in rspec.allowed_actions:
                if act_ref not in onto.actions:
                    violations.append(
                        {
                            "gate": "Gate7_Governance_Integrity",
                            "detail": f"Role {rname!r} allowed_actions references undeclared action {act_ref!r}",
                        }
                    )
            for tgt in rspec.can_delegate_to:
                if tgt not in valid_targets:
                    violations.append(
                        {
                            "gate": "Gate7_Governance_Integrity",
                            "detail": f"Role {rname!r} can_delegate_to references undeclared target {tgt!r}",
                        }
                    )
        # Static check: every concrete WorkItem subclass defined in this PIM module MUST be registered via @onto.entity
        for attr_name, obj in vars(mod).items():
            if (
                isinstance(obj, type)
                and issubclass(obj, WorkItem)
                and obj is not WorkItem
                and getattr(obj, "__oo_concrete__", False)
                and obj.__module__ == getattr(mod, "__name__", None)
                and obj.__name__ not in onto.entities
            ):
                violations.append(
                    {
                        "gate": "Gate7_Unregistered_WorkItem_Subclass",
                        "detail": (
                            f"WorkItem subclass {obj.__name__!r} is defined in {module_path!r} "
                            "but not registered with @ontology.entity"
                        ),
                    }
                )

        if onto.roles:
            # Gate 7 Hard Check: external AgentInterfaces (A2A/Mailbox terminals) MUST NEVER be listed
            # in internal non-WorkItem @action(roles=...). External ServiceInterface sync sources ARE allowed
            # as uplink actors (BidirectionalSyncAdapter invokes a governed @action via OSDK).
            ext_agent_names = set(onto.agent_interfaces.keys())
            for aname, aspec in onto.actions.items():
                is_wi_action = bool(
                    aspec.entity_cls is not None and issubclass(aspec.entity_cls, WorkItem)
                )
                if not is_wi_action and ext_agent_names:
                    leaked_ext = [r for r in aspec.roles if r in ext_agent_names]
                    if leaked_ext:
                        violations.append(
                            {
                                "gate": "Gate7_Governance_Integrity",
                                "detail": (
                                    f"Internal action {aname!r} grants role access to external ontology-unaware "
                                    f"AgentInterface(s) {leaked_ext}. Only internal Roles (or ServiceInterface sync adapters) "
                                    "may invoke domain @actions; external AgentInterfaces must operate strictly via WorkItem (Mailbox/A2A)."
                                ),
                            }
                        )
                undeclared = [r for r in aspec.roles if r not in valid_action_actors]
                if undeclared:
                    warnings.append(
                        {
                            "gate": "Gate7_Action_Role_Advisory",
                            "detail": f"Action {aname!r} references role(s) not declared as internal Role/Interface: {undeclared}",
                        }
                    )
                # Gate 7 A2A Purity Advisory: WorkItem is strictly for Role / AgentInterface (A2A Task);
                # symbolic async calls to ServiceInterface should use tx.emit_service_call() (ServiceOutbox).
                for wi_tgt, wi_op in onto._extract_workitem_dispatches(aspec.fn):
                    if wi_tgt in onto.service_interfaces:
                        warnings.append(
                            {
                                "gate": "Gate7_WorkItem_A2A_Purity",
                                "detail": (
                                    f"Action {aname!r} dispatches WorkItem to ServiceInterface {wi_tgt!r} "
                                    f"(op={wi_op!r}). Prefer tx.emit_service_call({wi_tgt}, ...) via ServiceOutbox "
                                    "for symbolic OpenAPI async calls; reserve WorkItem for Role/AgentInterface A2A Tasks."
                                ),
                            }
                        )

        # RFC-0004 Gate 3 Semantic PIM Purity Advisory: flag legacy external sync fields/actions leaked into PIM
        _sync_field_names = frozenset({"external_id", "external_doc_no", "sync_status", "sync_revision", "erp_sync_status"})
        _sync_action_prefixes = ("record_external_", "mark_external_", "upsert_", "sync_")
        for ename, ecls in onto.entities.items():
            if ename in ("WorkItem", "WorkItemGroup") or issubclass(ecls, WorkItem):
                continue
            polluted_fields = sorted(
                fname
                for fname in ecls.__oo_own_fields__
                if fname in _sync_field_names or fname.endswith("_sync_status")
            )
            if polluted_fields:
                warnings.append(
                    {
                        "gate": "Gate3_PIM_Sync_Pollution_Advisory",
                        "detail": (
                            f"实体 {ename!r} 包含疑似外部系统同步技术字段 {polluted_fields}。"
                            "遵循 PSM 透明原则（RFC-0004），建议将外部单号与同步状态移交 PSM runtime.bind_sync_rule 与 Crosswalk 托管。"
                        ),
                    }
                )
            # RFC-0004 Ledger Invariant Advisory: explicit kind='ledger' should be guarded by >=1 @invariant referencing it
            if onto.entity_kinds.get(ename) == "ledger":
                ledger_guarded = False
                for inv in onto.invariants.values():
                    try:
                        inv_src = textwrap.dedent(inspect.getsource(inv.fn))
                        inv_tree = ast.parse(inv_src)
                        ref_names = {
                            n.id for n in ast.walk(inv_tree) if isinstance(n, ast.Name)
                        } | {
                            n.attr for n in ast.walk(inv_tree) if isinstance(n, ast.Attribute)
                        }
                        if ename in ref_names:
                            ledger_guarded = True
                            break
                    except (OSError, TypeError, SyntaxError):
                        ledger_guarded = True
                        break
                if not ledger_guarded:
                    warnings.append(
                        {
                            "gate": "Gate_Ledger_Invariant_Advisory",
                            "detail": (
                                f"台账实体 {ename!r} (kind='ledger') 尚未被任何全局 @invariant 引用守护（如余额/库存非负红线），"
                                "建议补充针对该台账的业务红线守护数据一致性。"
                            ),
                        }
                    )
        # RFC-0004 §5.1.1 Two-layer stereotype satisfies validation
        from ..stereotypes import validate_satisfies_relations

        sat_viols, sat_warns = validate_satisfies_relations(onto)
        violations.extend(sat_viols)
        warnings.extend(sat_warns)

        # RFC-0004 FlowSpec Reference Advisory: catch typos in onto.flow(entities=..., work_items=..., roles=...)
        for fname, fspec in onto.flows.items():
            bad_ents = [e for e in fspec.entities if e not in onto.entities]
            if bad_ents:
                warnings.append(
                    {
                        "gate": "Gate_Flow_Reference_Advisory",
                        "detail": f"流程 {fname!r} 引用了未声明实体 {bad_ents}，请核对实体名称拼写。",
                    }
                )
            bad_wis = [w for w in fspec.work_items if w not in onto.entities]
            if bad_wis:
                warnings.append(
                    {
                        "gate": "Gate_Flow_Reference_Advisory",
                        "detail": f"流程 {fname!r} 引用了未声明待办实体 {bad_wis}。",
                    }
                )
            bad_roles = [r for r in fspec.roles if r not in valid_targets]
            if bad_roles:
                warnings.append(
                    {
                        "gate": "Gate_Flow_Reference_Advisory",
                        "detail": f"流程 {fname!r} 引用了未声明角色/外部接口 {bad_roles}。",
                    }
                )
        for aname, aspec in onto.actions.items():
            mname = (aspec.method_name or aname).lower()
            if (
                mname.startswith(("record_external_", "mark_external_"))
                or (mname.startswith(_sync_action_prefixes) and ("_from_external" in mname or "_from_erp" in mname))
            ):
                warnings.append(
                    {
                        "gate": "Gate3_PIM_Sync_Pollution_Advisory",
                        "detail": (
                            f"动作 {aname!r} 疑似遗留系统同步/回写技术动作。"
                            "建议在 PSM runtime/ 中改用 bind_sync_rule 自动回绑 Crosswalk，或让 BidirectionalSyncAdapter 复用纯业务新建/更新动作。"
                        ),
                    }
                )

        # Projection Fidelity Oracle A: no declared Role with active allowed_actions may become a dead-end island in Mermaid business_process
        try:
            mm_bp = str((onto.to_mermaid() or {}).get("business_process") or "")
            if mm_bp:
                edge_srcs: set[str] = set()
                for line in mm_bp.splitlines():
                    m_edge = re.match(r"^\s*([A-Za-z0-9_]+)\s+(?:-->|-\.->|==>)", line)
                    if m_edge:
                        edge_srcs.add(m_edge.group(1))
                wi_ent_names = {
                    en for en, ec in onto.entities.items() if en in ("WorkItem", "WorkItemGroup") or issubclass(ec, WorkItem)
                }
                for rname, rspec in onto.roles.items():
                    if not rspec.sops:
                        continue
                    has_non_wi_act = any(
                        (
                            an in onto.actions
                            and (
                                onto.actions[an].entity_cls is None
                                or onto.actions[an].entity_cls.__name__ not in wi_ent_names
                            )
                        )
                        for an in rspec.allowed_actions
                    )
                    sop_nid = onto._mm_id("BP_SOP", rname)
                    if has_non_wi_act and f"{sop_nid}[" in mm_bp and sop_nid not in edge_srcs:
                        violations.append(
                            {
                                "gate": "Gate_Mermaid_Topology",
                                "detail": (
                                    f"岗位 {rname!r} 在业务流程图（business_process）中为断头孤岛（指引节点 {sop_nid} 出度为 0）。"
                                    "请检查该岗位的 allowed_actions 是否与领域动作正确关联。"
                                ),
                            }
                        )
        except Exception:
            pass

        # Projection Fidelity Oracle B: Public Roles & Public Services with required Ref[T] should have a
        # per-target-entity public readonly lookup path so anonymous visitors aren't forced to guess opaque IDs.
        public_ro_reachable_entities: set[str] = set()
        for sspec in onto.public_services.values():
            for ospec in sspec.operations.values():
                if not (ospec.public and ospec.readonly):
                    continue
                try:
                    ro_src = textwrap.dedent(inspect.getsource(ospec.fn))
                    ro_tree = ast.parse(ro_src)
                    for n in ast.walk(ro_tree):
                        if isinstance(n, ast.Name) and n.id in onto.entities:
                            public_ro_reachable_entities.add(n.id)
                except (OSError, TypeError, SyntaxError):
                    pass
                # Also inspect return type fields for entity PKs
                ret_tp = getattr(ospec, "return_type", None)
                from typing import get_args as _ga, get_origin as _go
                orig = _go(ret_tp)
                if orig in (list, tuple, set):
                    args = _ga(ret_tp)
                    ret_tp = args[0] if args else None
                if isinstance(ret_tp, type) and issubclass(ret_tp, BaseModel):
                    ret_fnames = set(ret_tp.model_fields.keys())
                    for en, ec in onto.entities.items():
                        if ec.primary_key_name() in ret_fnames:
                            public_ro_reachable_entities.add(en)

        checked_public_write_actions: list[tuple[str, str]] = []
        for rname, rspec in sorted(onto.public_roles.items()):
            for aname in rspec.allowed_actions:
                checked_public_write_actions.append((f"公开岗位 {rname!r}", aname))
        for sname, sspec in sorted(onto.public_services.items()):
            for oname, ospec in sorted(sspec.operations.items()):
                if ospec.public and not ospec.readonly and not ospec.is_webhook:
                    checked_public_write_actions.append((f"公开服务 {sname!r}", ospec.full_name))

        seen_pub_ref_warn: set[tuple[str, str]] = set()
        for owner_desc, aname in checked_public_write_actions:
            aspec = onto.actions.get(aname)
            if aspec is None or aspec.params_model is None:
                continue
            missing_refs: list[str] = []
            for pname, finfo in aspec.params_model.model_fields.items():
                if not finfo.is_required():
                    continue
                for meta in getattr(finfo, "metadata", ()) or ():
                    tgt = getattr(meta, "target", None)
                    if tgt is not None:
                        tn = tgt.__name__ if isinstance(tgt, type) else str(tgt)
                        if tn in onto.entities and tn not in ("WorkItem", "WorkItemGroup") and tn not in public_ro_reachable_entities:
                            missing_refs.append(f"{pname} (Ref[{tn}])")
            if missing_refs and (owner_desc, aname) not in seen_pub_ref_warn:
                seen_pub_ref_warn.add((owner_desc, aname))
                warnings.append(
                    {
                        "gate": "Gate_Public_Ref_Reachability_Advisory",
                        "detail": (
                            f"{owner_desc} 的动作 {aname!r} 依赖必填外键 {', '.join(missing_refs)}，"
                            "但当前对外公开只读服务尚未覆盖对应目标实体的编号查询，外部访客可能无法在公开服务台直接获取合法编号。"
                            "建议补充对应的公开只读目录/核验接口，或在产品说明中明确由线下发号。"
                        ),
                    }
                )

    else:
        warnings = []

    return {
        "passed": len(violations) == 0,
        "module": module_path,
        "violations": violations,
        "warnings": warnings,
    }


def simulate_scenario(
    module_path: str,
    steps: list[ScenarioStep],
    attr: str | None = None,
    dry_run_last: bool = False,
    initial_clock: str | None = None,
    advance_clock_seconds: int = 0,
) -> dict[str, Any]:
    from datetime import datetime, timedelta, timezone

    mod, _ = _resolve_module_and_path(module_path)
    onto = _find_ontology(mod, attr)
    init_dt = None
    if initial_clock:
        init_dt = datetime.fromisoformat(str(initial_clock).replace("Z", "+00:00"))
        if init_dt.tzinfo is None:
            init_dt = init_dt.replace(tzinfo=timezone.utc)
    runtime = OntologyRuntime(onto, db_url="sqlite:///:memory:", auto_dispatch=False, start_time=init_dt)

    outcomes: list[dict[str, Any]] = []
    clock_fired: list[dict[str, Any]] = []
    try:
        for idx, step in enumerate(steps):
            is_dry = dry_run_last and (idx == len(steps) - 1)
            actor = Actor(
                actor_id=step.actor_id,
                role=step.role,
                rls_tags=step.rls_tags,
                unmasked=step.unmasked,
            )
            sdk = runtime.osdk(actor)
            try:
                res = sdk.actions.dry_run(step.action, **step.params) if is_dry else sdk.actions.invoke(step.action, **step.params)
                if step.expect_error_code:
                    outcomes.append(
                        {
                            "step": idx,
                            "actor_id": step.actor_id,
                            "role": step.role,
                            "ok": False,
                            "error_code": "EXPECTED_ERROR_NOT_RAISED",
                            "message": f"Expected error {step.expect_error_code!r} but action succeeded",
                            "result": res.model_dump(mode="json"),
                        }
                    )
                    break
                outcomes.append(
                    {
                        "step": idx,
                        "actor_id": step.actor_id,
                        "role": step.role,
                        "ok": True,
                        "result": res.model_dump(mode="json"),
                    }
                )
            except Exception as exc:
                err_code = str(getattr(exc, "code", type(exc).__name__))
                if step.expect_error_code and err_code == step.expect_error_code:
                    outcomes.append(
                        {
                            "step": idx,
                            "actor_id": step.actor_id,
                            "role": step.role,
                            "ok": True,
                            "expected_rejection": True,
                            "error_code": err_code,
                            "message": str(exc),
                        }
                    )
                else:
                    outcomes.append(
                        {
                            "step": idx,
                            "actor_id": step.actor_id,
                            "role": step.role,
                            "ok": False,
                            "error_code": err_code,
                            "message": str(exc),
                        }
                    )
                    break
            if step.advance_clock_seconds > 0:
                fired = runtime.clock.advance(timedelta(seconds=step.advance_clock_seconds))
                for r in fired:
                    entry = r.model_dump(mode="json")
                    if not entry.get("virtual_time"):
                        entry["virtual_time"] = runtime.clock.now.isoformat()
                    clock_fired.append(entry)

        all_ok = all(o["ok"] for o in outcomes)
        if all_ok and advance_clock_seconds > 0:
            fired = runtime.clock.advance(timedelta(seconds=advance_clock_seconds))
            for r in fired:
                entry = r.model_dump(mode="json")
                if not entry.get("virtual_time"):
                    entry["virtual_time"] = runtime.clock.now.isoformat()
                clock_fired.append(entry)

        return {
            "all_passed": all_ok,
            "steps": outcomes,
            "clock_now": runtime.clock.now.isoformat(),
            "clock_fired": clock_fired,
            "ledger_count": len(runtime.ledger(limit=200)),
        }
    finally:
        runtime.close()


def run_brain_simulation(
    module_path: str,
    scenarios: list[BrainScenario],
    attr: str | None = None,
    snapshot_db_path: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
    max_concurrency: int = 3,
) -> dict[str, Any]:
    """Run real OpenAI Agents SDK Role simulation over a pure PIM (or live SQLite snapshot) with enumerated external outcomes."""
    mod, _ = _resolve_module_and_path(module_path)
    onto = _find_ontology(mod, attr)
    resolved_model = resolve_simulation_model(model=model, api_key=api_key, base_url=base_url)
    sim = BrainSimulator(onto, model=resolved_model, snapshot_db_path=snapshot_db_path)
    return sim.run_matrix(scenarios, max_concurrency=max_concurrency)


def run_domain_tests(test_path: str) -> dict[str, Any]:
    path = Path(test_path).resolve()
    project_root = infer_project_root(path)
    sub_env = dict(os.environ)
    sub_env["PYTHONPATH"] = build_pythonpath(project_root)
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", str(path), "-q"],
        cwd=str(project_root),
        env=sub_env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    return {
        "passed": proc.returncode == 0,
        "returncode": proc.returncode,
        "stdout": proc.stdout.strip(),
        "stderr": proc.stderr.strip(),
    }


class ListStdlibPacksParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    layer: str | None = Field(default=None, description="Optional layer filter: 'L1' or 'L2'")
    tag: str | None = Field(default=None, description="Optional capability tag filter (e.g. 'o2c', 'p2p', 'inventory', 'dispatch', 'cn')")
    stability: str | None = Field(default=None, description="Optional stability filter: 'root', 'draft', or 'certified'")


def list_stdlib_packs(
    layer: str | None = None,
    tag: str | None = None,
    stability: str | None = None,
) -> dict[str, Any]:
    """List reusable OpenOntology Standard Library (``openontology_stdlib``) L1/L2 packs for ``extends`` reuse."""
    try:
        from openontology_stdlib.registry import default_stdlib_registry
    except Exception as exc:
        return {"available": False, "count": 0, "packs": [], "error": f"{type(exc).__name__}: {exc}"}

    reg = default_stdlib_registry()
    entries = reg.list_packs(
        layer=layer,  # type: ignore[arg-type]
        tag=tag,
        stability=stability,  # type: ignore[arg-type]
    )
    packs = [
        {
            "pack_id": e.pack_id,
            "layer": e.layer,
            "version": e.version,
            "stability": e.stability,
            "certificate_sha256": e.certificate_sha256,
            "depends_on": list(e.depends_on),
            "implements_protocols": list(e.implements_protocols),
            "uses_protocols": list(e.uses_protocols),
            "tags": list(e.tags),
            "entities": sorted(k for k in e.ontology.entities if k not in ("WorkItem", "WorkItemGroup")),
            "roles": sorted(e.ontology.roles.keys()),
            "description": e.description,
            "module_path": e.module_path,
        }
        for e in entries
    ]
    return {
        "available": True,
        "count": len(packs),
        "packs": packs,
        "usage_snippet": (
            "from openontology import Ontology\n"
            "from openontology_stdlib import compose_ontology\n"
            "_base = compose_ontology('my_biz_base', ('order_to_cash', 'inventory_ledger', 'cn_vat_invoicing'))\n"
            "onto = Ontology('my_biz', extends=(_base,), description='...')"
        ),
    }


def create_builder_mcp_server(*, isolated: bool = True) -> MCPServer:
    """Create the headless Builder MCP server (fresh-subprocess isolated by default)."""
    srv = MCPServer("openontology-builder-mcp")
    mod_name = __name__
    srv.register(
        "list_ontologies",
        description="Discover and summarize all ontologies inside a parent workspace directory (slug, entities, roles, interfaces, runtime status).",
        params_model=ListOntologiesParams,
        handler=make_isolated_handler(mod_name, "list_ontologies", ListOntologiesParams) if isolated else list_ontologies,
    )
    srv.register(
        "list_stdlib_packs",
        description=(
            "List reusable pure-PIM OpenOntology Standard Library (openontology_stdlib) L1 domain packs "
            "and L2 regulatory overlays with stability ('root'/'draft'/'certified'), protocols, and compose_ontology reuse snippets."
        ),
        params_model=ListStdlibPacksParams,
        handler=make_isolated_handler(mod_name, "list_stdlib_packs", ListStdlibPacksParams) if isolated else list_stdlib_packs,
    )
    srv.register(
        "inspect_ontology",
        description="Inspect a pure PIM Ontology module (2x2 matrix, OpenAPI 3.1, A2A Cards, MCP Tools, Mermaid).",
        params_model=InspectOntologyParams,
        handler=make_isolated_handler(mod_name, "inspect_ontology", InspectOntologyParams) if isolated else inspect_ontology,
    )
    srv.register(
        "check_pim_gates",
        description="Run deterministic PIM architectural gates (zero SQLAlchemy/IO, trust boundary, anti-side-channel, FSM liveness).",
        params_model=CheckPimGatesParams,
        handler=make_isolated_handler(mod_name, "check_pim_gates", CheckPimGatesParams) if isolated else check_pim_gates,
    )
    srv.register(
        "simulate_scenario",
        description="Execute a deterministic sequence of governed actions in an isolated in-memory Runtime sandbox.",
        params_model=SimulateScenarioParams,
        handler=make_isolated_handler(mod_name, "simulate_scenario", SimulateScenarioParams) if isolated else simulate_scenario,
    )
    srv.register(
        "run_brain_simulation",
        description=(
            "Run real OpenAI Agents SDK autonomous Role simulation on a pure PIM (zero runtime/ required), "
            "enumerating external ServiceInterface & AgentInterface outcomes (ok/accept/reject/error/timeout)."
        ),
        params_model=RunBrainSimulationParams,
        handler=make_isolated_handler(mod_name, "run_brain_simulation", RunBrainSimulationParams) if isolated else run_brain_simulation,
    )
    srv.register(
        "run_domain_tests",
        description="Run pytest on a domain test file or directory and return structured output.",
        params_model=RunDomainTestsParams,
        handler=run_domain_tests,
    )
    return srv
