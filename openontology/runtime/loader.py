"""Runtime module loader shared by ``openontology.serve`` and ``openontology.mcp``.

Lives in Layer B (``openontology.runtime``) so neither HTTP serving nor MCP tooling
creates a reverse dependency on private MCP worker modules.
"""

from __future__ import annotations

import importlib
import inspect
import sys
import types
from pathlib import Path
from typing import Any

from ..errors import GovernanceViolationError
from .engine import OntologyRuntime


def infer_project_root(path: Path) -> Path:
    """Walk upward from a runtime/domain file to find the owning project root."""
    cur = path.resolve()
    if cur.is_file():
        cur = cur.parent
    for cand in (cur, *cur.parents):
        if (cand / "pyproject.toml").is_file() or (cand / ".git").exists():
            return cand
        if (cand / "openontology").is_dir() and (cand / "openontology" / "__init__.py").is_file():
            return cand
    return cur


def load_fresh_runtime_module(runtime_module: str) -> Any:
    """Load runtime module strictly from current on-disk source (immune to same-second .pyc staleness)."""
    candidate = Path(runtime_module)
    if candidate.suffix == ".py" and candidate.exists():
        abs_p = candidate.resolve()
        proj_root = infer_project_root(abs_p)
        for d in (abs_p.parent, proj_root):
            ds = str(d)
            if ds not in sys.path:
                sys.path.insert(0, ds)
        mod_name = f"_oo_m0_rt_{abs(hash(str(abs_p)))}"
        mod = types.ModuleType(mod_name)
        mod.__file__ = str(abs_p)
        mod.__package__ = ""
        sys.modules[mod_name] = mod
        code = compile(abs_p.read_text(encoding="utf-8"), str(abs_p), "exec")
        exec(code, mod.__dict__)
        return mod

    importlib.invalidate_caches()
    return importlib.import_module(runtime_module)


def build_persistent_runtime(
    runtime_module: str,
    *,
    factory: str | None,
    mode: str,
    db_url: str | None,
    adapter_state_dir: str | None,
) -> tuple[OntologyRuntime, str, bool]:
    """Load ``runtime_module`` and instantiate an ``OntologyRuntime``.

    Returns ``(runtime, resolved_factory_name, ephemeral_in_memory)``.
    """
    mod = load_fresh_runtime_module(runtime_module)

    resolved_factory = factory
    if resolved_factory is None:
        if mode == "sandbox" and callable(getattr(mod, "build_sandbox_runtime", None)):
            resolved_factory = "build_sandbox_runtime"
        else:
            resolved_factory = "build_runtime"

    fn = getattr(mod, resolved_factory, None)
    if not callable(fn):
        raise ValueError(
            f"Module {runtime_module!r} does not define callable factory {resolved_factory!r}"
        )

    sig = inspect.signature(fn)
    has_var_kw = any(param.kind == inspect.Parameter.VAR_KEYWORD for param in sig.parameters.values())
    call_kwargs: dict[str, Any] = {}
    supports_db_url = False

    if db_url is not None:
        if "db_url" in sig.parameters or has_var_kw:
            call_kwargs["db_url"] = db_url
            supports_db_url = True
        elif "brain_db_url" in sig.parameters:
            call_kwargs["brain_db_url"] = db_url
            supports_db_url = True

    if adapter_state_dir is not None and ("adapter_state_dir" in sig.parameters or has_var_kw):
        call_kwargs["adapter_state_dir"] = adapter_state_dir

    if mode == "live" and db_url is not None and not supports_db_url:
        raise GovernanceViolationError(
            f"Factory {resolved_factory!r} in {runtime_module!r} does not accept 'db_url' "
            "and cannot be opened in persistent 'live' mode. Add optional "
            "`db_url: str | None = None, adapter_state_dir: str | Path | None = None` "
            "parameters to build_runtime().",
            code="PERSISTENCE_NOT_SUPPORTED",
        )

    rt = fn(**call_kwargs)
    if not isinstance(rt, OntologyRuntime):
        raise TypeError(f"{resolved_factory}() did not return an OntologyRuntime instance")

    ephemeral = ":memory:" in rt.db_url or "mode=memory" in rt.db_url
    if mode == "live" and ephemeral:
        rt.close()
        raise GovernanceViolationError(
            f"Factory {resolved_factory!r} returned an in-memory runtime ({rt.db_url!r}) "
            "despite requesting persistent 'live' mode.",
            code="PERSISTENCE_NOT_SUPPORTED",
        )

    return rt, resolved_factory, ephemeral
