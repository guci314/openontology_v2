"""Runtime module loader shared by ``openontology.serve`` and ``openontology.mcp``.

Lives in Layer B (``openontology.runtime``) so neither HTTP serving nor MCP tooling
creates a reverse dependency on private MCP worker modules.
"""

from __future__ import annotations

import importlib
import importlib.abc
import importlib.machinery
import importlib.util
import inspect
import re
import sys
import types
from pathlib import Path
from typing import Any

from ..errors import GovernanceViolationError
from .engine import OntologyRuntime

_RELATIVE_IMPORT_RE = re.compile(r"^\s*from\s+\.", re.MULTILINE)


class _FreshSourceLoader(importlib.machinery.SourceFileLoader):
    """SourceFileLoader that always compiles directly from disk (immune to .pyc staleness)."""

    def get_code(self, fullname: str) -> Any:
        source = self.get_source(fullname)
        if source is None:
            return None
        return compile(source, self.path, "exec", dont_inherit=True)


class _FreshPackageFinder(importlib.abc.MetaPathFinder):
    """Temporary meta_path finder ensuring a package subtree loads freshly from disk."""

    def __init__(self, target_prefix: str, root_dir: Path) -> None:
        self._prefix = target_prefix
        self._root = root_dir

    def find_spec(self, fullname: str, path: Any, target: Any = None) -> Any:
        if fullname != self._prefix and not fullname.startswith(self._prefix + "."):
            return None
        base = self._root.joinpath(*fullname.split("."))
        init_py = base / "__init__.py"
        if init_py.is_file():
            loader = _FreshSourceLoader(fullname, str(init_py))
            return importlib.util.spec_from_file_location(
                fullname,
                str(init_py),
                loader=loader,
                submodule_search_locations=[str(base)],
            )
        mod_py = base.with_suffix(".py")
        if mod_py.is_file():
            loader = _FreshSourceLoader(fullname, str(mod_py))
            return importlib.util.spec_from_file_location(fullname, str(mod_py), loader=loader)
        return None


def _detect_package_chain(abs_p: Path) -> tuple[list[str], Path]:
    """Walk upward from ``abs_p.parent`` while directories contain ``__init__.py``."""
    parts: list[str] = []
    cur = abs_p.parent
    while (cur / "__init__.py").is_file():
        parts.append(cur.name)
        if cur.parent == cur:
            break
        cur = cur.parent
    parts.reverse()
    return parts, cur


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
    """Load runtime or multi-file domain module strictly from current on-disk source."""
    candidate = Path(runtime_module)
    if candidate.suffix == ".py" and candidate.exists():
        abs_p = candidate.resolve()
        proj_root = infer_project_root(abs_p)
        pkg_parts, import_root = _detect_package_chain(abs_p)
        # Never push a leaf submodule directory onto sys.path[0] (prevents shadowing stdlib modules like types.py/email.py).
        for d in (import_root, proj_root):
            ds = str(d)
            if ds not in sys.path:
                sys.path.append(ds)
        if not pkg_parts and str(abs_p.parent) not in sys.path:
            sys.path.append(str(abs_p.parent))

        src = abs_p.read_text(encoding="utf-8")
        is_pkg_entry = abs_p.name == "__init__.py"
        has_rel_import = bool(pkg_parts) and bool(_RELATIVE_IMPORT_RE.search(src))

        # Purge sibling domain package caches under the same project package so runtime hot-reload sees edited domain/*.py
        # Never split-purge core framework ``openontology`` or installed ``openontology_stdlib`` packages.
        _PROTECTED_PREFIXES = ("openontology", "openontology_stdlib")
        def _is_protected(pkg: str) -> bool:
            return any(pkg == p or pkg.startswith(p + ".") for p in _PROTECTED_PREFIXES)

        purge_prefixes: list[str] = []
        if pkg_parts:
            parent_pkg = ".".join(pkg_parts)
            if not _is_protected(parent_pkg):
                purge_prefixes.append(parent_pkg)
            if len(pkg_parts) >= 2 and pkg_parts[-1] == "runtime":
                sib_domain = ".".join((*pkg_parts[:-1], "domain"))
                if not _is_protected(sib_domain):
                    purge_prefixes.append(sib_domain)
        elif abs_p.parent.name == "runtime" and (abs_p.parent.parent / "domain" / "__init__.py").is_file():
            sib_root_parts, sib_import_root = _detect_package_chain(abs_p.parent.parent / "domain" / "__init__.py")
            if sib_root_parts:
                sib_dom_pkg = ".".join(sib_root_parts)
                if not _is_protected(sib_dom_pkg):
                    purge_prefixes.append(sib_dom_pkg)
                    if str(sib_import_root) not in sys.path:
                        sys.path.append(str(sib_import_root))

        for pfx in purge_prefixes:
            for key in list(sys.modules):
                if key == pfx or key.startswith(pfx + "."):
                    sys.modules.pop(key, None)

        if pkg_parts and (is_pkg_entry or has_rel_import):
            parent_pkg = ".".join(pkg_parts)
            dotted_name = parent_pkg if is_pkg_entry else f"{parent_pkg}.{abs_p.stem}"
            importlib.invalidate_caches()
            finders = [_FreshPackageFinder(pfx, import_root) for pfx in purge_prefixes]
            for f in reversed(finders):
                sys.meta_path.insert(0, f)
            try:
                return importlib.import_module(dotted_name)
            finally:
                for f in finders:
                    if f in sys.meta_path:
                        sys.meta_path.remove(f)

        importlib.invalidate_caches()
        finders = [_FreshPackageFinder(pfx, import_root) for pfx in purge_prefixes]
        for f in reversed(finders):
            sys.meta_path.insert(0, f)
        try:
            mod_name = f"_oo_m0_rt_{abs(hash(str(abs_p)))}"
            mod = types.ModuleType(mod_name)
            mod.__file__ = str(abs_p)
            mod.__package__ = ""
            sys.modules[mod_name] = mod
            code = compile(src, str(abs_p), "exec")
            exec(code, mod.__dict__)
            return mod
        finally:
            for f in finders:
                if f in sys.meta_path:
                    sys.meta_path.remove(f)

    importlib.invalidate_caches()
    return importlib.import_module(runtime_module)


def build_persistent_runtime(
    runtime_module: str,
    *,
    factory: str | None,
    mode: str,
    db_url: str | None,
    adapter_state_dir: str | None,
    instance_id: str | None = None,
    display_name: str | None = None,
    world_uri: str | None = None,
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
    if instance_id and ("instance_id" in sig.parameters or has_var_kw):
        call_kwargs["instance_id"] = instance_id
    if display_name and ("display_name" in sig.parameters or has_var_kw):
        call_kwargs["display_name"] = display_name
    if world_uri and ("world_uri" in sig.parameters or has_var_kw):
        call_kwargs["world_uri"] = world_uri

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
