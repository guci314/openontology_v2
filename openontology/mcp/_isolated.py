"""Fresh-subprocess isolation runner for long-lived MCP servers.

Prevents stale ``sys.modules`` caches and global SQLAlchemy metadata accumulation
across edits in long-lived stdio MCP processes (``oo-builder`` and ``oo-fde``).
"""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel

from ..errors import OpenOntologyError

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_PROJECT_MARKERS = ("pyproject.toml", ".git", "setup.cfg", "pytest.ini")
_STANDARD_SUBDIRS = frozenset({"domain", "domains", "runtime", "tests", "examples", "src"})


def infer_project_root(target_path: Path) -> Path:
    """Infer the owning ontology/project root for a `.py` file or directory.

    Supports BOTH:
    * Parent-workspace multi-ontology layout (``<parent>/<ontology>/{domain,runtime,tests}/...``),
      even when ``<parent>`` itself has a ``.git`` or ``pyproject.toml``!
    * Framework/single-repo layouts (``<repo>/examples/scenarios/...``, ``<repo>/tests/...``).
    """
    resolved = target_path.resolve()
    start_dir = resolved if resolved.is_dir() else resolved.parent

    # 1. Standard ontology subdir takes priority over ancestor .git in a parent directory!
    #    E.g. <parent>/.git + <parent>/retail_o2c/domain/order.py -> <parent>/retail_o2c
    #    E.g. <repo>/examples/scenarios/rx.py -> <repo>
    for cur in (start_dir, *start_dir.parents):
        if cur.name in _STANDARD_SUBDIRS and cur.parent != cur:
            # Walk out of contiguous standard subdirs (if any) to the owning ontology root
            root = cur.parent
            while root.name in _STANDARD_SUBDIRS and root.parent != root:
                root = root.parent
            return root
        # Stop scanning upward once we hit a project marker directory
        if any((cur / marker).exists() for marker in _PROJECT_MARKERS):
            return cur

    return start_dir


def build_pythonpath(project_root: Path | None = None) -> str:
    """Compose PYTHONPATH with project_root first, then OpenOntology framework root, then existing."""
    parts: list[str] = []
    for candidate in (project_root, _REPO_ROOT):
        if candidate is not None:
            s = str(candidate.resolve())
            if s not in parts:
                parts.append(s)
    existing = os.environ.get("PYTHONPATH", "")
    if existing:
        for item in existing.split(os.pathsep):
            if item and item not in parts:
                parts.append(item)
    return os.pathsep.join(parts)


def _detect_target_project_root(kwargs: dict[str, Any]) -> Path | None:
    for key in ("module_path", "runtime_module", "test_path"):
        val = kwargs.get(key)
        if isinstance(val, str) and (val.endswith(".py") or os.sep in val or "/" in val):
            p = Path(val)
            if p.exists():
                return infer_project_root(p)
    return None


def _serialize_kwargs(kwargs: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in kwargs.items():
        if isinstance(v, BaseModel):
            out[k] = v.model_dump(mode="json")
        elif isinstance(v, list):
            out[k] = [x.model_dump(mode="json") if isinstance(x, BaseModel) else x for x in v]
        else:
            out[k] = v
    return out


def make_isolated_handler(
    module_name: str,
    func_name: str,
    params_model: type[BaseModel],
    *,
    timeout_seconds: int = 120,
) -> Callable[..., Any]:
    """Wrap an MCP tool handler so each invocation executes in a clean Python subprocess."""
    params_model_name = params_model.__name__

    def _runner(**kwargs: Any) -> Any:
        serialized = _serialize_kwargs(kwargs)
        envelope = {
            "module": module_name,
            "func": func_name,
            "params_model": params_model_name,
            "kwargs": serialized,
        }
        project_root = _detect_target_project_root(serialized)
        env = dict(os.environ)
        env["PYTHONPATH"] = build_pythonpath(project_root)
        run_cwd = str(project_root or _REPO_ROOT)

        proc = subprocess.run(
            [sys.executable, "-B", "-m", "openontology.mcp._isolated"],
            cwd=run_cwd,
            env=env,
            input=json.dumps(envelope, ensure_ascii=False, default=str),
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
        raw_out = proc.stdout.strip()
        if not raw_out:
            raise OpenOntologyError(
                f"Isolated tool {func_name} failed without output: {proc.stderr.strip()}",
                code="ISOLATED_EXEC_FAILED",
            )
        # Parse the last JSON line (protects against stray print() from user domain code)
        last_line = raw_out.splitlines()[-1]
        resp = json.loads(last_line)
        if not resp.get("ok"):
            raise OpenOntologyError(
                str(resp.get("message") or "Tool error"),
                code=str(resp.get("error") or "TOOL_ERROR"),
            )
        return resp["data"]

    return _runner


def _main() -> int:
    try:
        envelope = json.loads(sys.stdin.read())
        mod = importlib.import_module(envelope["module"])
        fn = getattr(mod, envelope["func"])
        pmodel = getattr(mod, envelope["params_model"])
        raw_kwargs: dict[str, Any] = envelope["kwargs"]

        # Ensure inferred project root and module parent are importable for external workspaces
        for key in ("module_path", "runtime_module", "test_path"):
            val = raw_kwargs.get(key)
            if isinstance(val, str) and (val.endswith(".py") or os.sep in val or "/" in val):
                p = Path(val).resolve()
                if p.exists():
                    proj_root = infer_project_root(p)
                    for candidate in (p.parent, proj_root):
                        cstr = str(candidate)
                        if cstr not in sys.path:
                            sys.path.insert(0, cstr)

        validated = pmodel.model_validate(raw_kwargs)
        clean_kwargs = {k: getattr(validated, k) for k in pmodel.model_fields}
        data = fn(**clean_kwargs)
        sys.stdout.write(json.dumps({"ok": True, "data": data}, ensure_ascii=False, default=str) + "\n")
        return 0
    except Exception as exc:
        err_code = getattr(exc, "code", type(exc).__name__)
        sys.stdout.write(
            json.dumps({"ok": False, "error": err_code, "message": str(exc)}, ensure_ascii=False) + "\n"
        )
        return 0


if __name__ == "__main__":
    raise SystemExit(_main())
