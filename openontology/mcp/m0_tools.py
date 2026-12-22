"""Layer 1 Headless M0 (OSDK) MCP — 8 deterministic tools for operating a persistent M0 world.

Strict architectural boundaries enforced here:
* Zero source-code editing or bypass backdoors — every read/write passes strictly through
  Actor-bound ``OSDK`` inside an isolated per-session persistent worker subprocess.
* Privilege escalation blocked by default: ``role='admin'`` and ``unmasked=True`` are rejected
  unless the server starts with ``--allow-admin``.
* Optional hard-lock mode via ``OO_M0_LOCKED_ACTOR`` JSON environment variable pins
  ``runtime_module``, ``db_path``, ``actor_id``, ``role``, and ``rls_tags`` for single-role windows.
* ``sandbox`` mode snapshots existing live ``brain.sqlite3`` / ``adapters.sqlite3`` via SQLite's
  online backup API into an ephemeral temp directory so live data is never mutated.

Tools:
1. ``open_session``          -- Open a persistent live or sandbox M0 session bound to a Role Actor
2. ``get_role_handbook``     -- Retrieve this Role's @sop, allowed action schemas, entities & readonly services
3. ``query_objects``         -- LINQ-style OSDK ObjectSet query (push-down RLS + anti-side-channel)
4. ``invoke_action``         -- Execute a governed @action + Post-Commit auto-push
5. ``dry_run_action``        -- SAVEPOINT dry-run preview with zero side effects
6. ``work_items``            -- Inspect inbox and transition WorkItems under separation of duties
7. ``call_readonly_service`` -- Query pure @readonly external ServiceInterfaces (RAG / FX)
8. ``world_ops``             -- Read masked/scoped ledger, inspect/sync/advance clock, pending organs, reload/close
"""

from __future__ import annotations

import atexit
from collections import deque
import importlib.util
import json
import os
import selectors
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Mapping

from pydantic import BaseModel, Field

from ..errors import GovernanceViolationError, NotFoundError, OpenOntologyError, PermissionDeniedError
from ._isolated import build_pythonpath, infer_project_root
from .m0_app import (
    APP_ONLY_META,
    INLINE_UI_META,
    M0_APP_MIME_TYPE,
    M0_APP_URI,
    RESOURCE_UI_META,
    WORKBENCH_UI_META,
    load_m0_app_html,
)
from .protocol import MCPServer

LOCKED_ACTOR_ENV = "OO_M0_LOCKED_ACTOR"
SESSION_STORE_ENV = "OO_M0_SESSION_STORE"
DEFAULT_SESSION_STORE = Path.home() / ".openontology" / "m0_sessions.json"
_MAX_PERSISTED_SESSIONS = 30


def _sqlite_online_copy(src: Path, dst: Path) -> None:
    """Safely snapshot a (possibly WAL-mode) SQLite database using sqlite3.backup."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    src_conn = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=5.0)
    try:
        dst_conn = sqlite3.connect(str(dst), timeout=5.0)
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
    finally:
        src_conn.close()


def _resolve_runtime_source_path(runtime_module: str) -> Path | None:
    candidate = Path(runtime_module)
    if candidate.suffix == ".py" and candidate.exists():
        return candidate.resolve()
    try:
        spec = importlib.util.find_spec(runtime_module)
        if spec and spec.origin and spec.origin.endswith(".py"):
            return Path(spec.origin).resolve()
    except (ModuleNotFoundError, ValueError):
        return None
    return None


def _default_data_dir(runtime_module: str) -> Path:
    src = _resolve_runtime_source_path(runtime_module)
    if src is not None:
        # Handle both <parent>/<slug>/runtime/app_runtime.py and <repo>/examples/<slug>/runtime/app_runtime.py
        if src.parent.name == "runtime":
            return src.parent.parent / "data"
        return infer_project_root(src) / "data"
    return Path.cwd() / "data"


# -- Pydantic Tool Schemas -------------------------------------------------
class OpenSessionParams(BaseModel):
    runtime_module: str | None = Field(
        default=None,
        description="Absolute path to runtime .py file or Python module name (optional if OO_M0_LOCKED_ACTOR is set)",
    )
    role: str | None = Field(
        default=None,
        description="Declared internal Role name (surface='role') or external AgentInterface name (surface='mailbox'); optional if surface='public'",
    )
    surface: Literal["role", "public", "mailbox"] = Field(
        default="role",
        description="'role' binds an internal Role; 'mailbox' opens an ontology-unaware A2A Task Mailbox for an AgentInterface(organ) (or counterparty in sandbox); 'public' opens external RuntimeGateway surface",
    )
    actor_id: str | None = Field(
        default=None,
        description="Audit identity for this Actor (defaults to 'm0:<role>')",
    )
    rls_tags: dict[str, str] = Field(
        default_factory=dict,
        description="Row-Level Security tags scoped to this Actor (e.g. {'org': 'HQ'})",
    )
    mode: Literal["live", "sandbox"] = Field(
        default="live",
        description="'live' operates on persisted brain.sqlite3; 'sandbox' snapshots into an isolated temp copy",
    )
    db_path: str | None = Field(
        default=None,
        description="Optional explicit path to brain.sqlite3 (defaults to <ontology_dir>/data/brain.sqlite3)",
    )
    factory: str | None = Field(
        default=None,
        description="Optional factory function name (defaults to build_runtime; sandbox prefers build_sandbox_runtime if present)",
    )
    unmasked: bool = Field(
        default=False,
        description="Forbidden unless server starts with --allow-admin",
    )
    emit_cards: bool = Field(
        default=True,
        description="Attach deterministic RFC-0003 oo.card/v1 JSON cards to tool responses (set False for AI-only headless consumers)",
    )
    sandbox_peer_session_id: str | None = Field(
        default=None,
        description="Optional existing sandbox session_id whose isolated sandbox DB this sandbox session should share (for end-to-end Role + Mailbox rehearsal without touching live DB)",
    )


class SessionOnlyParams(BaseModel):
    session_id: str = Field(description="Active M0 session_id returned by open_session")


class TraverseStep(BaseModel):
    entity: str = Field(description="Target entity class name to traverse to via Ref[T]")
    where: dict[str, Any] = Field(default_factory=dict, description="Optional field__op predicates on traversed entity")
    via: str | None = Field(default=None, description="Optional Ref field name when multiple refs connect two entities")


class QueryObjectsParams(BaseModel):
    session_id: str = Field(description="Active M0 session_id")
    entity: str = Field(description="Starting Entity class name (for ObjectSet LINQ query)")
    where: dict[str, Any] = Field(
        default_factory=dict,
        description="Declarative predicates using field__op (eq/ne/gt/gte/lt/lte/in/not_in/contains/startswith/endswith/is_null)",
    )
    traverse: list[TraverseStep] = Field(default_factory=list, description="Zero or more Ref[T] traversal hops")
    order_by: list[str] = Field(default_factory=list, description="Ordering fields, prefix '-' for descending")
    limit: int = Field(default=50, ge=1, le=500)
    offset: int = Field(default=0, ge=0)
    search: str | None = Field(
        default=None,
        description="Optional case-insensitive keyword filter across non-masked fields and resolved Ref labels",
    )
    view_mode: Literal["auto", "table"] = Field(
        default="auto",
        description="'auto' opens detail card when count==1; 'table' always keeps table view",
    )
    aggregate: dict[str, list[str]] | None = Field(
        default=None,
        description="Optional aggregations as {output_name: [field_or_star, sum|avg|min|max|count]}",
    )


class ActionCallParams(BaseModel):
    session_id: str = Field(description="Active M0 session_id")
    action: str = Field(description="Governed action name (e.g. 'create_order', 'SalesOrder.confirm', or 'WarehouseService.ship_order')")
    params: dict[str, Any] = Field(default_factory=dict, description="Named arguments for the action")
    expected_params_hash: str | None = Field(
        default=None,
        description="Optional SHA-256 params_hash from dry_run_action card to guarantee zero-tamper commit",
    )
    expected_diff_hash: str | None = Field(
        default=None,
        description="Optional SHA-256 diff_hash from dry_run_action card to abort if concurrent state drifted (TOCTOU guard)",
    )
    form_only: bool = Field(
        default=False,
        description="On dry_run_action: when True, emit an editable oo.card/v1 parameter form card (phase='form') without executing",
    )


class WorkItemsParams(BaseModel):
    session_id: str = Field(description="Active M0 session_id")
    op: Literal[
        "inbox",
        "get",
        "start",
        "release",
        "complete",
        "reject",
        "cancel",
        "sandbox_simulate_start",
        "sandbox_simulate_complete",
        "sandbox_simulate_reject",
    ]
    item_id: str | None = Field(default=None, description="WorkItem ID (required for get/start/complete/reject/cancel)")
    to_target: str | None = Field(default=None, description="Optional target filter for op='inbox' (defaults to Actor role)")
    resolution: str = Field(default="", description="Resolution summary for op='complete'")
    reason: str = Field(default="", description="Reason for op='reject' or op='cancel'")
    result_payload: dict[str, Any] | None = Field(default=None, description="Optional structured payload for complete/reject")


class CallReadonlyServiceParams(BaseModel):
    session_id: str = Field(description="Active M0 session_id")
    service: str = Field(description="Registered internal Service or external ServiceInterface/AgentInterface name")
    operation: str = Field(description="Pure readonly @op or @skill name")
    params: dict[str, Any] = Field(default_factory=dict, description="Operation or skill arguments")
    form_only: bool = Field(
        default=False,
        description="When True, emit an editable oo.card/v1 parameter form card (phase='form') without invoking the service",
    )


class WorldOpsParams(BaseModel):
    session_id: str = Field(description="Active M0 session_id")
    op: Literal[
        "ledger",
        "clock_status",
        "sync_wall_clock",
        "advance_clock",
        "pending_organs",
        "sandbox_intercepts",
        "simulate_what_if",
        "list_actors",
        "register_actor",
        "update_actor",
        "disable_actor",
        "enable_actor",
        "identity_directory",
        "reload",
        "close",
    ]
    limit: int = Field(default=50, ge=1, le=500, description="Max ledger entries for op='ledger'")
    advance_seconds: int = Field(default=0, ge=0, description="Seconds to advance for op='advance_clock' (sandbox only)")
    scenarios: list[dict[str, Any]] | None = Field(
        default=None,
        description="BrainScenario list for op='simulate_what_if' (sandbox only)",
    )
    model: str | None = Field(default=None, description="Optional LLM model for op='simulate_what_if'")
    base_url: str | None = Field(default=None, description="Optional OpenAI-compatible base_url for op='simulate_what_if'")
    api_key: str | None = Field(default=None, description="Optional API key for op='simulate_what_if'")
    actor_id: str | None = Field(default=None, description="Actor ID for register_actor/update_actor/disable_actor/enable_actor")
    display_name: str | None = Field(default=None, description="Human-readable actor name (e.g. '刘德华') for register_actor/update_actor")
    target_name: str | None = Field(default=None, description="Target Role or Organ AgentInterface name for register_actor/list_actors")
    target_kind: Literal["role", "organ"] | None = Field(default=None, description="Optional target kind ('role' or 'organ')")
    actor_type: Literal["human", "agent"] = Field(default="human", description="Actor type ('human' or 'agent') for register_actor")
    rls_tags: dict[str, str] | None = Field(default=None, description="Optional RLS tags bound to this Actor")
    external_identity: str | None = Field(default=None, description="Optional external IAM/Feishu identity ID")
    status: Literal["active", "disabled"] | None = Field(default=None, description="Optional status for update_actor")
    include_disabled: bool = Field(default=False, description="Include disabled actors in op='list_actors'")


class WorkbenchParams(BaseModel):
    session_id: str | None = Field(
        default=None,
        description="Optional active M0 session_id to focus (defaults to the most recent active session when omitted)",
    )


class WorkbenchFocusParams(BaseModel):
    session_id: str | None = Field(
        default=None,
        description="Optional active M0 session_id to check focus updates for (defaults to most recently focused session)",
    )
    since_seq: int = Field(
        default=0,
        ge=0,
        description="Last focus_seq already rendered by the UI workbench",
    )
    current_card_id: str = Field(
        default="",
        description="card_id currently rendered by the UI workbench (prevents echo on UI-initiated calls)",
    )


class EmptyParams(BaseModel):
    """Empty parameter schema for zero-arg app-only MCP tools."""


# -- Session Worker Supervisor ---------------------------------------------
@dataclass
class _SessionRecord:
    session_id: str
    init_cfg: dict[str, Any]
    project_root: Path | None
    sandbox_dir: Path | None
    proc: subprocess.Popen[bytes]
    read_buf: bytearray = field(default_factory=bytearray)
    ontology: str = ""
    ontology_label: str = ""
    display_name: str = ""
    role_label: str = ""
    last_card: dict[str, Any] | None = None
    focus_seq: int = 0
    focus_card_id: str = ""
    world_id: str = "live"
    owns_sandbox_dir: bool = False
    last_used_at: float = field(default_factory=time.time)


def load_locked_actor_from_env() -> dict[str, Any] | None:
    raw = os.environ.get(LOCKED_ACTOR_ENV, "").strip()
    if not raw:
        return None
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError(f"{LOCKED_ACTOR_ENV} must be a JSON object")
    return parsed


class M0SessionManager:
    """Supervises isolated per-session persistent worker subprocesses."""

    def __init__(
        self,
        *,
        allow_admin: bool = False,
        locked_actor: Mapping[str, Any] | None = None,
        timeout_seconds: float = 120.0,
        session_store_path: Path | str | None = None,
        switcher_mode: str | None = None,
        max_live_workers: int | None = None,
    ) -> None:
        self.allow_admin = allow_admin
        self.locked_actor = dict(locked_actor) if locked_actor is not None else load_locked_actor_from_env()
        self.timeout_seconds = float(timeout_seconds)
        env_sw = (switcher_mode or os.environ.get("OO_M0_SWITCHER_MODE", "")).strip().lower()
        if self.locked_actor is not None or env_sw == "production":
            self.switcher_mode: str = "production"
        else:
            self.switcher_mode = "directory"
        raw_max_w = max_live_workers if max_live_workers is not None else int(os.environ.get("OO_M0_MAX_WORKERS", "8") or "8")
        self._max_live_workers: int = max(2, int(raw_max_w))
        env_store = os.environ.get(SESSION_STORE_ENV, "").strip()
        if session_store_path is not None:
            self._store_path: Path | None = Path(session_store_path).expanduser()
        elif env_store:
            self._store_path = Path(env_store).expanduser()
        else:
            self._store_path = None
        self._sessions: dict[str, _SessionRecord] = {}
        self._evicted: dict[str, dict[str, Any]] = {}
        self._focus_seq: int = 0
        self._last_focused_session_id: str | None = None
        if self._store_path is not None:
            atexit.register(self.detach_all)
        else:
            atexit.register(self.close_all)

    def _load_persisted_store(self) -> dict[str, dict[str, Any]]:
        if self._store_path is None or not self._store_path.is_file():
            return {}
        try:
            raw = json.loads(self._store_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return {str(k): dict(v) for k, v in raw.items() if isinstance(v, dict)}
        except Exception:
            return {}
        return {}

    def _write_persisted_store(self, data: Mapping[str, dict[str, Any]]) -> None:
        if self._store_path is None:
            return
        try:
            self._store_path.parent.mkdir(parents=True, exist_ok=True)
            ordered = sorted(
                data.items(),
                key=lambda kv: float(kv[1].get("updated_at") or 0.0),
                reverse=True,
            )[:_MAX_PERSISTED_SESSIONS]
            trimmed = dict(ordered)
            tmp = self._store_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(trimmed, ensure_ascii=False, indent=2), encoding="utf-8")
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, self._store_path)
        except OSError:
            pass

    @staticmethod
    def _session_dedup_key(cfg: Mapping[str, Any]) -> tuple[str, str, str, str, str, str]:
        return (
            str(cfg.get("runtime_module") or ""),
            str(cfg.get("surface") or "role"),
            str(cfg.get("role") or ""),
            str(cfg.get("actor_id") or ""),
            str(cfg.get("mode") or "live"),
            str(cfg.get("db_url") or "") if cfg.get("mode") == "live" else "",
        )

    def _persist_session(self, rec: _SessionRecord) -> None:
        if self._store_path is None:
            return
        store = self._load_persisted_store()
        # Deduplicate live sessions for the exact same (runtime, surface, role, actor_id, db) so stale pills never pile up
        if rec.init_cfg.get("mode") == "live":
            my_key = self._session_dedup_key(rec.init_cfg)
            for old_sid in list(store.keys()):
                if old_sid == rec.session_id:
                    continue
                old_cfg = store[old_sid].get("init_cfg")
                if isinstance(old_cfg, dict) and self._session_dedup_key(old_cfg) == my_key:
                    store.pop(old_sid, None)
        store[rec.session_id] = {
            "session_id": rec.session_id,
            "init_cfg": dict(rec.init_cfg),
            "project_root": str(rec.project_root) if rec.project_root is not None else None,
            "sandbox_dir": str(rec.sandbox_dir) if rec.sandbox_dir is not None else None,
            "ontology": rec.ontology,
            "ontology_label": rec.ontology_label,
            "display_name": rec.display_name,
            "role_label": rec.role_label,
            "updated_at": time.time(),
        }
        self._write_persisted_store(store)

    def _unpersist_session(self, session_id: str) -> dict[str, Any] | None:
        if self._store_path is None:
            return None
        store = self._load_persisted_store()
        removed = store.pop(session_id, None)
        if removed is not None:
            self._write_persisted_store(store)
        return removed

    def _persisted_entry_allowed(self, entry: Mapping[str, Any]) -> bool:
        init_cfg = entry.get("init_cfg")
        if not isinstance(init_cfg, dict):
            return False
        if init_cfg.get("role") == "admin" and not self.allow_admin:
            return False
        if init_cfg.get("unmasked") and not self.allow_admin:
            return False
        if self.locked_actor is not None:
            for k in ("runtime_module", "role", "actor_id", "mode", "surface", "factory"):
                if k in self.locked_actor and init_cfg.get(k) != self.locked_actor[k]:
                    return False
            if "rls_tags" in self.locked_actor:
                expected_rls = {str(k): str(v) for k, v in dict(self.locked_actor["rls_tags"] or {}).items()}
                actual_rls = {str(k): str(v) for k, v in dict(init_cfg.get("rls_tags") or {}).items()}
                if actual_rls != expected_rls:
                    return False
            if "db_path" in self.locked_actor and self.locked_actor["db_path"]:
                expected_db = f"sqlite:///{Path(str(self.locked_actor['db_path'])).expanduser().resolve()}"
                if str(init_cfg.get("db_url") or "") != expected_db:
                    return False
        if init_cfg.get("mode") == "sandbox":
            sb_raw = entry.get("sandbox_dir")
            if not sb_raw or not Path(str(sb_raw)).exists():
                return False
        else:
            db_url = str(init_cfg.get("db_url") or "")
            if db_url.startswith("sqlite:///") and ":memory:" not in db_url:
                db_file = Path(db_url[len("sqlite:///"):])
                if not db_file.exists():
                    return False
        return True

    def _rehydrate_session(self, session_id: str) -> _SessionRecord | None:
        if self._store_path is None:
            return None
        store = self._load_persisted_store()
        entry = store.get(session_id)
        if entry is None:
            return None
        if not self._persisted_entry_allowed(entry):
            if entry.get("init_cfg", {}).get("mode") == "sandbox":
                sb_raw = entry.get("sandbox_dir")
                if not sb_raw or not Path(str(sb_raw)).exists():
                    self._unpersist_session(session_id)
            return None
        init_cfg = dict(entry["init_cfg"])
        init_cfg["allow_admin"] = self.allow_admin
        project_root = Path(str(entry["project_root"])) if entry.get("project_root") else None
        sandbox_dir = Path(str(entry["sandbox_dir"])) if entry.get("sandbox_dir") else None
        try:
            proc, read_buf, summary = self._spawn_worker(init_cfg, project_root)
        except Exception:
            return None
        card = summary.get("card") if isinstance(summary, dict) else None
        actor_meta = summary.get("actor") if isinstance(summary, dict) and isinstance(summary.get("actor"), dict) else {}
        if actor_meta.get("actor_id"):
            init_cfg["actor_id"] = str(actor_meta["actor_id"])
        disp_name = str(actor_meta.get("display_name") or entry.get("display_name") or "")
        role_lbl = str(
            (card.get("payload", {}).get("role", {}).get("display_name") if isinstance(card, dict) else "")
            or (card.get("payload", {}).get("target", {}).get("display_name") if isinstance(card, dict) else "")
            or entry.get("role_label")
            or ""
        )
        ontology_name = str(
            summary.get("ontology")
            or summary.get("ontology_name")
            or entry.get("ontology")
            or (card.get("ontology") if isinstance(card, dict) else "")
            or ""
        )
        ontology_lbl = str(
            summary.get("ontology_label")
            or (card.get("payload", {}).get("ontology_label") if isinstance(card, dict) else "")
            or entry.get("ontology_label")
            or ""
        )
        rec = _SessionRecord(
            session_id=session_id,
            init_cfg=init_cfg,
            project_root=project_root,
            sandbox_dir=sandbox_dir,
            proc=proc,
            read_buf=read_buf,
            ontology=ontology_name,
            ontology_label=ontology_lbl,
            display_name=disp_name,
            role_label=role_lbl,
            last_card=card if isinstance(card, dict) else None,
        )
        self._sessions[session_id] = rec
        self._persist_session(rec)
        return rec

    def _apply_lock_policy(self, params: OpenSessionParams) -> dict[str, Any]:
        if self.locked_actor is None:
            if not params.runtime_module:
                raise ValueError("open_session requires 'runtime_module'")
            if params.surface == "mailbox":
                eff_surface = "mailbox"
            elif params.surface == "public" or params.role == "__public__":
                eff_surface = "public"
            else:
                eff_surface = "role"
            if eff_surface in ("role", "mailbox") and not params.role:
                raise ValueError(
                    "open_session requires 'role' (internal Role for surface='role', AgentInterface name for surface='mailbox')"
                )
            eff_role = "__public__" if eff_surface == "public" else str(params.role)
            default_actor = (
                "ext:guest"
                if eff_surface == "public"
                else (f"mailbox:{eff_role}" if eff_surface == "mailbox" else f"m0:{eff_role}")
            )
            return {
                "runtime_module": params.runtime_module,
                "role": eff_role,
                "surface": eff_surface,
                "actor_id": params.actor_id or default_actor,
                "rls_tags": dict(params.rls_tags),
                "mode": params.mode,
                "db_path": params.db_path,
                "factory": params.factory,
                "unmasked": params.unmasked,
            }

        locked = self.locked_actor
        l_mod = locked.get("runtime_module")
        l_role = locked.get("role")
        l_actor_id = locked.get("actor_id") or (f"m0:{l_role}" if l_role else None)
        l_rls = {str(k): str(v) for k, v in dict(locked.get("rls_tags") or {}).items()}
        l_mode = str(locked.get("mode") or "live")
        l_db = locked.get("db_path")
        l_factory = locked.get("factory")
        l_unmasked = bool(locked.get("unmasked", False))

        if params.runtime_module is not None and l_mod is not None and params.runtime_module != l_mod:
            raise PermissionDeniedError(
                f"runtime_module is locked to {l_mod!r}", code="ACTOR_LOCKED_MISMATCH"
            )
        if params.role is not None and l_role is not None and params.role != l_role:
            raise PermissionDeniedError(
                f"role is locked to {l_role!r}; cannot switch to {params.role!r}",
                code="ACTOR_LOCKED_MISMATCH",
            )
        if params.actor_id is not None and l_actor_id is not None and params.actor_id != l_actor_id:
            raise PermissionDeniedError(
                f"actor_id is locked to {l_actor_id!r}", code="ACTOR_LOCKED_MISMATCH"
            )
        if params.rls_tags and params.rls_tags != l_rls:
            raise PermissionDeniedError(
                f"rls_tags are locked to {l_rls!r}", code="ACTOR_LOCKED_MISMATCH"
            )
        if params.db_path is not None and l_db is not None and str(Path(params.db_path).resolve()) != str(Path(l_db).resolve()):
            raise PermissionDeniedError("db_path is locked by OO_M0_LOCKED_ACTOR", code="ACTOR_LOCKED_MISMATCH")
        if params.unmasked and not l_unmasked:
            raise PermissionDeniedError("unmasked=True is forbidden by locked actor policy", code="ACTOR_LOCKED_MISMATCH")

        resolved_mod = l_mod or params.runtime_module
        resolved_role = l_role or params.role
        if not resolved_mod or not resolved_role:
            raise ValueError("Locked actor configuration must supply runtime_module and role")

        return {
            "runtime_module": str(resolved_mod),
            "role": str(resolved_role),
            "surface": str(locked.get("surface") or ("public" if str(resolved_role) == "__public__" else params.surface)),
            "actor_id": str(l_actor_id or f"m0:{resolved_role}"),
            "rls_tags": l_rls,
            "mode": l_mode if "mode" in locked else params.mode,
            "db_path": l_db or params.db_path,
            "factory": l_factory or params.factory,
            "unmasked": l_unmasked,
        }

    def _spawn_worker(
        self,
        init_cfg: dict[str, Any],
        project_root: Path | None,
    ) -> tuple[subprocess.Popen[bytes], bytearray, dict[str, Any]]:
        env = dict(os.environ)
        env["PYTHONPATH"] = build_pythonpath(project_root)
        run_cwd = str(project_root or Path(__file__).resolve().parent.parent.parent)

        proc = subprocess.Popen(
            [sys.executable, "-B", "-m", "openontology.mcp._m0_worker"],
            cwd=run_cwd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
        )
        # Continuously drain stderr in a daemon thread so worker print/warnings can never fill the OS pipe and deadlock
        stderr_ring: deque[str] = deque(maxlen=200)
        setattr(proc, "_oo_stderr_ring", stderr_ring)
        if proc.stderr is not None:
            def _drain_stderr(stream: Any, ring: deque[str]) -> None:
                try:
                    for raw_line in iter(stream.readline, b""):
                        ring.append(raw_line.decode("utf-8", errors="replace").rstrip("\r\n"))
                except Exception:
                    pass
            threading.Thread(target=_drain_stderr, args=(proc.stderr, stderr_ring), daemon=True).start()
        read_buf = bytearray()
        try:
            summary = self._rpc(proc, read_buf, "init", init_cfg)
        except Exception:
            self._terminate_proc(proc)
            raise
        return proc, read_buf, summary

    def _read_line_with_timeout(
        self,
        proc: subprocess.Popen[bytes],
        read_buf: bytearray,
        *,
        cmd: str,
    ) -> str:
        assert proc.stdout is not None
        fd = proc.stdout.fileno()
        deadline = time.monotonic() + self.timeout_seconds
        sel = selectors.DefaultSelector()
        sel.register(fd, selectors.EVENT_READ)
        try:
            while True:
                nl = read_buf.find(b"\n")
                if nl != -1:
                    raw_line = bytes(read_buf[:nl])
                    del read_buf[: nl + 1]
                    return raw_line.decode("utf-8")

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._terminate_proc(proc)
                    raise OpenOntologyError(
                        f"M0 worker timed out after {self.timeout_seconds:g}s while handling {cmd!r}",
                        code="M0_WORKER_TIMEOUT",
                    )

                events = sel.select(timeout=remaining)
                if not events:
                    self._terminate_proc(proc)
                    raise OpenOntologyError(
                        f"M0 worker timed out after {self.timeout_seconds:g}s while handling {cmd!r}",
                        code="M0_WORKER_TIMEOUT",
                    )
                chunk = os.read(fd, 65536)
                if not chunk:
                    ring = getattr(proc, "_oo_stderr_ring", None)
                    stderr_tail = "\n".join(ring).strip() if ring else ""
                    raise OpenOntologyError(
                        f"M0 worker closed stdout while handling {cmd!r}: {stderr_tail}",
                        code="M0_WORKER_DEAD",
                    )
                read_buf.extend(chunk)
        finally:
            sel.close()

    def _rpc(
        self,
        proc: subprocess.Popen[bytes],
        read_buf: bytearray,
        cmd: str,
        args: Mapping[str, Any],
    ) -> dict[str, Any]:
        if proc.poll() is not None or proc.stdin is None or proc.stdout is None:
            ring = getattr(proc, "_oo_stderr_ring", None)
            stderr_tail = "\n".join(ring).strip() if ring else ""
            raise OpenOntologyError(
                f"M0 worker process terminated unexpectedly: {stderr_tail}",
                code="M0_WORKER_DEAD",
            )
        payload = (json.dumps({"cmd": cmd, "args": dict(args)}, ensure_ascii=False, default=str) + "\n").encode(
            "utf-8"
        )
        proc.stdin.write(payload)
        proc.stdin.flush()

        line = self._read_line_with_timeout(proc, read_buf, cmd=cmd)
        resp = json.loads(line)
        if not resp.get("ok"):
            code = str(resp.get("error") or "M0_ERROR")
            msg = str(resp.get("message") or "M0 worker error")
            err: OpenOntologyError
            if code in ("PERMISSION_DENIED", "ADMIN_ROLE_FORBIDDEN", "UNMASKED_FORBIDDEN", "LIVE_CLOCK_ADVANCE_FORBIDDEN", "ACTOR_LOCKED_MISMATCH", "RLS_WRITE_FORBIDDEN", "PUBLIC_SURFACE_ENTITY_FORBIDDEN", "PUBLIC_SURFACE_WORKITEM_FORBIDDEN", "MAILBOX_SURFACE_ONTOLOGY_FORBIDDEN", "MAILBOX_COUNTERPARTY_SANDBOX_ONLY", "WORK_ITEM_ASSIGNED_TO_OTHER", "WORK_ITEM_CLAIMED_BY_OTHER", "ACTOR_DISABLED", "ACTOR_ROLE_MISMATCH", "ACTOR_NOT_REGISTERED", "ACTOR_RLS_MISMATCH"):
                err = PermissionDeniedError(msg, code=code)
            elif code in ("NOT_FOUND", "UNKNOWN_ROLE", "UNKNOWN_ENTITY", "UNKNOWN_SERVICE", "UNKNOWN_OPERATION", "UNBOUND_SERVICE", "UNKNOWN_AGENT_INTERFACE", "UNKNOWN_ACTOR_TARGET", "ACTOR_NOT_FOUND"):
                err = NotFoundError(msg, code=code)
            elif code in ("GOVERNANCE_VIOLATION", "SCHEMA_DRIFT_DETECTED", "PERSISTENCE_NOT_SUPPORTED", "PARAMS_HASH_MISMATCH", "STATE_DRIFT_SINCE_DRY_RUN", "PUBLIC_BOUNDARY_REQUIRED", "NO_PUBLIC_SURFACE", "ACTOR_ALREADY_EXISTS", "AMBIGUOUS_ACTOR_NAME", "ACTOR_TARGET_KIND_MISMATCH", "ACTOR_COUNTERPARTY_FORBIDDEN"):
                err = GovernanceViolationError(msg, code=code)
            else:
                err = OpenOntologyError(msg, code=code)
            if resp.get("card") is not None:
                setattr(err, "_oo_card", resp["card"])
            raise err
        return dict(resp["data"])

    @staticmethod
    def _terminate_proc(proc: subprocess.Popen[bytes]) -> None:
        try:
            if proc.poll() is None:
                if proc.stdin is not None:
                    try:
                        proc.stdin.write((json.dumps({"cmd": "shutdown", "args": {}}) + "\n").encode("utf-8"))
                        proc.stdin.flush()
                    except OSError:
                        pass
                try:
                    proc.wait(timeout=1.5)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        proc.wait(timeout=1.5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=1.0)
        finally:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass

    def _get_session(self, session_id: str) -> _SessionRecord:
        rec = self._sessions.get(session_id)
        if rec is None and session_id in self._evicted:
            ev = self._evicted.pop(session_id)
            proc, read_buf, summary = self._spawn_worker(ev["init_cfg"], ev.get("project_root"))
            card = summary.get("card") if isinstance(summary, dict) else None
            rec = _SessionRecord(
                session_id=session_id,
                init_cfg=dict(ev["init_cfg"]),
                project_root=ev.get("project_root"),
                sandbox_dir=ev.get("sandbox_dir"),
                proc=proc,
                read_buf=read_buf,
                ontology=str(ev.get("ontology") or ""),
                ontology_label=str(ev.get("ontology_label") or ""),
                display_name=str(ev.get("display_name") or ""),
                role_label=str(ev.get("role_label") or ""),
                last_card=card if isinstance(card, dict) else ev.get("last_card"),
                world_id=str(ev.get("world_id") or "live"),
                owns_sandbox_dir=bool(ev.get("owns_sandbox_dir", False)),
            )
            self._sessions[session_id] = rec
            self._evict_lru_workers(keep_sid=session_id)
        if rec is None:
            rec = self._rehydrate_session(session_id)
        if rec is None:
            raise NotFoundError(f"Unknown or closed M0 session_id {session_id!r}", code="SESSION_NOT_FOUND")
        if rec.proc.poll() is not None:
            # Worker exited unexpectedly; transparently respawn with the same config
            new_proc, new_buf, _ = self._spawn_worker(rec.init_cfg, rec.project_root)
            rec.proc = new_proc
            rec.read_buf = new_buf
        rec.last_used_at = time.time()
        return rec

    def _evict_lru_workers(self, *, keep_sid: str) -> None:
        """Keep at most ``_max_live_workers`` active worker subprocesses; idle workers rehydrate lazily."""
        while len(self._sessions) > self._max_live_workers:
            candidates = [
                r
                for sid, r in self._sessions.items()
                if sid != keep_sid and ":memory:" not in str(r.init_cfg.get("db_url") or "")
            ]
            if not candidates:
                break
            victim = min(candidates, key=lambda r: r.last_used_at)
            self._sessions.pop(victim.session_id, None)
            self._terminate_proc(victim.proc)
            self._evicted[victim.session_id] = {
                "session_id": victim.session_id,
                "init_cfg": dict(victim.init_cfg),
                "project_root": victim.project_root,
                "sandbox_dir": victim.sandbox_dir,
                "ontology": victim.ontology,
                "ontology_label": victim.ontology_label,
                "display_name": victim.display_name,
                "role_label": victim.role_label,
                "last_card": victim.last_card,
                "world_id": victim.world_id,
                "owns_sandbox_dir": victim.owns_sandbox_dir,
            }

    def _find_reusable_session(
        self,
        *,
        runtime_module: str,
        world_id: str,
        surface: str,
        role: str,
        actor_id: str,
        db_url: str,
        rls_tags: Mapping[str, str],
    ) -> _SessionRecord | None:
        rls_norm = dict(rls_tags)
        want_aid = str(actor_id or "").strip()
        for sid, rec in list(self._sessions.items()):
            cfg = rec.init_cfg
            if (
                str(cfg.get("runtime_module") or "") == runtime_module
                and rec.world_id == world_id
                and str(cfg.get("surface") or "role") == surface
                and str(cfg.get("role") or "") == role
                and str(cfg.get("db_url") or "") == db_url
                and dict(cfg.get("rls_tags") or {}) == rls_norm
                and (str(cfg.get("actor_id") or "") == want_aid or (rec.display_name and rec.display_name == want_aid))
            ):
                return self._get_session(sid)
        for sid, ev in list(self._evicted.items()):
            cfg = ev.get("init_cfg") or {}
            if (
                str(cfg.get("runtime_module") or "") == runtime_module
                and str(ev.get("world_id") or "live") == world_id
                and str(cfg.get("surface") or "role") == surface
                and str(cfg.get("role") or "") == role
                and str(cfg.get("db_url") or "") == db_url
                and dict(cfg.get("rls_tags") or {}) == rls_norm
                and (str(cfg.get("actor_id") or "") == want_aid or (ev.get("display_name") and ev.get("display_name") == want_aid))
            ):
                return self._get_session(sid)
        return None

    def open_session(self, params: OpenSessionParams) -> dict[str, Any]:
        resolved = self._apply_lock_policy(params)

        # Fail fast on privilege escalation before spawning any worker
        if resolved["role"] == "admin" and not self.allow_admin:
            raise PermissionDeniedError(
                "Role 'admin' is forbidden in oo-m0 unless started with --allow-admin",
                code="ADMIN_ROLE_FORBIDDEN",
            )
        if resolved["unmasked"] and not self.allow_admin:
            raise PermissionDeniedError(
                "unmasked=True is forbidden in oo-m0 unless started with --allow-admin",
                code="UNMASKED_FORBIDDEN",
            )

        rt_module = resolved["runtime_module"]
        mode = resolved["mode"]
        src_path = _resolve_runtime_source_path(rt_module)
        project_root = infer_project_root(src_path) if src_path is not None else None

        if resolved["db_path"]:
            live_db_path = Path(resolved["db_path"]).expanduser().resolve()
            live_adapter_dir = live_db_path.parent
        else:
            live_adapter_dir = _default_data_dir(rt_module).resolve()
            live_db_path = live_adapter_dir / "brain.sqlite3"

        sandbox_dir: Path | None = None
        owns_sandbox_dir = False
        world_id = "live"
        if mode == "sandbox":
            peer_rec: _SessionRecord | None = None
            if params.sandbox_peer_session_id:
                try:
                    cand = self._get_session(params.sandbox_peer_session_id)
                    if cand.init_cfg.get("mode") == "sandbox" and cand.sandbox_dir is not None:
                        peer_rec = cand
                except Exception:
                    peer_rec = None
            if peer_rec is not None and peer_rec.sandbox_dir is not None and peer_rec.sandbox_dir.exists():
                sandbox_dir = peer_rec.sandbox_dir
                owns_sandbox_dir = False
                world_id = peer_rec.world_id
                target_db = sandbox_dir / "brain.sqlite3"
                effective_db_url = f"sqlite:///{target_db}"
                effective_adapter_dir = str(sandbox_dir)
            else:
                sandbox_dir = Path(tempfile.mkdtemp(prefix="oo_m0_sandbox_"))
                owns_sandbox_dir = True
                world_id = f"sb_{uuid.uuid4().hex[:6]}"
                target_db = sandbox_dir / "brain.sqlite3"
                if live_db_path.exists():
                    _sqlite_online_copy(live_db_path, target_db)
                live_adapters_db = live_adapter_dir / "adapters.sqlite3"
                if live_adapters_db.exists():
                    _sqlite_online_copy(live_adapters_db, sandbox_dir / "adapters.sqlite3")
                effective_db_url = f"sqlite:///{target_db}"
                effective_adapter_dir = str(sandbox_dir)
        else:
            live_db_path.parent.mkdir(parents=True, exist_ok=True)
            effective_db_url = f"sqlite:///{live_db_path}"
            effective_adapter_dir = str(live_adapter_dir)

        # Deduplicate & reuse existing session for the exact same (runtime, world, surface, role, actor)
        if mode == "live" or (mode == "sandbox" and not owns_sandbox_dir):
            existing = self._find_reusable_session(
                runtime_module=rt_module,
                world_id=world_id,
                surface=resolved.get("surface", "role"),
                role=resolved["role"],
                actor_id=resolved["actor_id"],
                db_url=effective_db_url,
                rls_tags=resolved["rls_tags"],
            )
            if existing is not None:
                try:
                    fresh = self.call(existing.session_id, "get_role_handbook", {})
                    card = fresh.get("card") if isinstance(fresh, dict) else existing.last_card
                except Exception:
                    card = existing.last_card
                out: dict[str, Any] = {
                    "session_id": existing.session_id,
                    "reused": True,
                    "world_id": existing.world_id,
                    "focus_seq": existing.focus_seq,
                    "ontology": existing.ontology,
                    "ontology_label": existing.ontology_label,
                    "mode": mode,
                    "actor": {
                        "actor_id": existing.init_cfg.get("actor_id", ""),
                        "role": existing.init_cfg.get("role", ""),
                        "display_name": existing.display_name,
                        "rls_tags": dict(existing.init_cfg.get("rls_tags") or {}),
                    },
                }
                if card is not None:
                    out["card"] = card
                return out

        session_id = f"m0_{uuid.uuid4().hex[:12]}"
        init_cfg = {
            "session_id": session_id,
            "runtime_module": rt_module,
            "factory": resolved["factory"],
            "mode": mode,
            "world_id": world_id,
            "db_url": effective_db_url,
            "db_path": str(live_db_path) if mode == "live" else "",
            "adapter_state_dir": effective_adapter_dir,
            "role": resolved["role"],
            "surface": resolved.get("surface", "role"),
            "actor_id": resolved["actor_id"],
            "rls_tags": resolved["rls_tags"],
            "unmasked": resolved["unmasked"],
            "allow_admin": self.allow_admin,
            "emit_cards": params.emit_cards,
        }

        try:
            proc, read_buf, summary = self._spawn_worker(init_cfg, project_root)
        except Exception:
            if owns_sandbox_dir and sandbox_dir is not None and sandbox_dir.exists():
                shutil.rmtree(sandbox_dir, ignore_errors=True)
            raise

        card = summary.get("card") if isinstance(summary, dict) else None
        actor_meta = summary.get("actor") if isinstance(summary, dict) and isinstance(summary.get("actor"), dict) else {}
        if actor_meta.get("actor_id"):
            init_cfg["actor_id"] = str(actor_meta["actor_id"])
        disp_name = str(actor_meta.get("display_name") or "")
        role_lbl = str(
            (card.get("payload", {}).get("role", {}).get("display_name") if isinstance(card, dict) else "")
            or (card.get("payload", {}).get("target", {}).get("display_name") if isinstance(card, dict) else "")
            or ""
        )
        ontology_name = str(
            summary.get("ontology")
            or summary.get("ontology_name")
            or (card.get("ontology") if isinstance(card, dict) else "")
            or ""
        )
        ontology_lbl = str(
            summary.get("ontology_label")
            or (card.get("payload", {}).get("ontology_label") if isinstance(card, dict) else "")
            or ""
        )
        self._focus_seq += 1
        rec = _SessionRecord(
            session_id=session_id,
            init_cfg=init_cfg,
            project_root=project_root,
            sandbox_dir=sandbox_dir,
            proc=proc,
            read_buf=read_buf,
            ontology=ontology_name,
            ontology_label=ontology_lbl,
            display_name=disp_name,
            role_label=role_lbl,
            last_card=card if isinstance(card, dict) else None,
            focus_seq=self._focus_seq,
            focus_card_id=str(card.get("card_id") or "") if isinstance(card, dict) else "",
            world_id=world_id,
            owns_sandbox_dir=owns_sandbox_dir,
        )
        # If worker resolved an alias (e.g. display_name -> canonical actor_id) matching an already-open live/shared session, retire duplicate cleanly
        if mode == "live" or (mode == "sandbox" and not owns_sandbox_dir):
            dup_sid = next(
                (
                    s
                    for s, r in self._sessions.items()
                    if r.world_id == world_id
                    and r.init_cfg.get("runtime_module") == rt_module
                    and r.init_cfg.get("surface") == init_cfg["surface"]
                    and r.init_cfg.get("role") == init_cfg["role"]
                    and r.init_cfg.get("actor_id") == init_cfg["actor_id"]
                    and r.init_cfg.get("db_url") == effective_db_url
                    and dict(r.init_cfg.get("rls_tags") or {}) == dict(init_cfg.get("rls_tags") or {})
                ),
                None,
            )
            if dup_sid is not None:
                old_rec = self._sessions.pop(dup_sid)
                self._terminate_proc(old_rec.proc)
                self._unpersist_session(dup_sid)
        self._sessions[session_id] = rec
        self._last_focused_session_id = session_id
        self._persist_session(rec)
        self._evict_lru_workers(keep_sid=session_id)
        return {"session_id": session_id, "world_id": world_id, "focus_seq": rec.focus_seq, **summary}

    def list_sessions(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        seen_sids: set[str] = set()
        seen_identities: set[tuple[str, str, str, str, str]] = set()

        def _append_entry(
            sid: str,
            onto: str,
            onto_lbl: str,
            cfg: Mapping[str, Any],
            disp: str,
            rlbl: str,
            wid: str,
        ) -> None:
            if sid in seen_sids:
                return
            mode_val = str(cfg.get("mode") or "live")
            eff_wid = wid or str(cfg.get("world_id") or ("live" if mode_val == "live" else f"sb_{sid[-6:]}"))
            ident_key = (
                onto or str(cfg.get("runtime_module") or ""),
                eff_wid,
                str(cfg.get("surface") or "role"),
                str(cfg.get("role") or ""),
                str(cfg.get("actor_id") or ""),
            )
            if ident_key in seen_identities:
                return
            seen_sids.add(sid)
            seen_identities.add(ident_key)
            out.append(
                {
                    "session_id": sid,
                    "ontology": onto,
                    "ontology_label": onto_lbl,
                    "role": cfg.get("role", ""),
                    "role_label": rlbl,
                    "surface": cfg.get("surface", "role"),
                    "actor_id": cfg.get("actor_id", ""),
                    "display_name": disp,
                    "rls_tags": dict(cfg.get("rls_tags") or {}),
                    "mode": mode_val,
                    "world_id": eff_wid,
                    "runtime_module": str(cfg.get("runtime_module") or ""),
                    "db_path": str(cfg.get("db_path") or ""),
                }
            )

        for rec in self._sessions.values():
            _append_entry(rec.session_id, rec.ontology, rec.ontology_label, rec.init_cfg, rec.display_name, rec.role_label, rec.world_id)
        for sid, ev in self._evicted.items():
            _append_entry(sid, str(ev.get("ontology") or ""), str(ev.get("ontology_label") or ""), ev.get("init_cfg") or {}, str(ev.get("display_name") or ""), str(ev.get("role_label") or ""), str(ev.get("world_id") or "live"))
        if self._store_path is not None:
            store = self._load_persisted_store()
            for sid, entry in store.items():
                if not self._persisted_entry_allowed(entry):
                    continue
                cfg = entry.get("init_cfg") or {}
                _append_entry(sid, str(entry.get("ontology") or ""), str(entry.get("ontology_label") or ""), cfg, str(entry.get("display_name") or ""), str(entry.get("role_label") or ""), str(cfg.get("world_id") or ""))
        return out

    def get_identity_directory(self, session_id: str | None = None) -> dict[str, Any]:
        """Return switcher policy, deduplicated sessions/worlds, and (in directory mode) lightweight ActorDirectory roster."""
        sessions = self.list_sessions()
        active_sid = session_id or self._last_focused_session_id or (sessions[0]["session_id"] if sessions else None)
        active_meta = next((s for s in sessions if s["session_id"] == active_sid), sessions[0] if sessions else None)
        roster: dict[str, Any] | None = None
        if self.switcher_mode == "directory" and active_meta is not None:
            try:
                rec = self._get_session(active_meta["session_id"])
                roster = self._rpc(
                    rec.proc,
                    rec.read_buf,
                    "identity_roster",
                    {
                        "runtime_module": str(rec.init_cfg.get("runtime_module") or ""),
                        "db_path": str(rec.init_cfg.get("db_path") or ""),
                    },
                )
            except Exception:
                roster = None
        return {
            "switcher_mode": self.switcher_mode,
            "active_session_id": active_meta["session_id"] if active_meta else None,
            "sessions": sessions,
            "roster": roster,
        }

    def _record_focus(self, rec: _SessionRecord, card: dict[str, Any]) -> int:
        self._focus_seq += 1
        rec.last_card = card
        rec.focus_seq = self._focus_seq
        rec.focus_card_id = str(card.get("card_id") or "")
        self._last_focused_session_id = rec.session_id
        return rec.focus_seq

    def call(self, session_id: str, cmd: str, args: Mapping[str, Any]) -> dict[str, Any]:
        rec = self._get_session(session_id)
        try:
            result = self._rpc(rec.proc, rec.read_buf, cmd, args)
        except OpenOntologyError as exc:
            err_card = getattr(exc, "_oo_card", None)
            if isinstance(err_card, dict):
                seq = self._record_focus(rec, err_card)
                setattr(exc, "_oo_focus_seq", seq)
            raise
        if isinstance(result, dict) and isinstance(result.get("card"), dict):
            result["focus_seq"] = self._record_focus(rec, result["card"])
        return result

    def reload_session(self, session_id: str) -> dict[str, Any]:
        rec = self._get_session(session_id)
        self._terminate_proc(rec.proc)
        new_proc, new_buf, summary = self._spawn_worker(rec.init_cfg, rec.project_root)
        rec.proc = new_proc
        rec.read_buf = new_buf
        rec.ontology = str(
            summary.get("ontology")
            or summary.get("ontology_name")
            or (summary.get("card", {}).get("ontology") if isinstance(summary.get("card"), dict) else "")
            or rec.ontology
        )
        if isinstance(summary.get("card"), dict):
            self._record_focus(rec, summary["card"])
        self._persist_session(rec)
        return {"session_id": session_id, "reloaded": True, "focus_seq": rec.focus_seq, **summary}

    def close_session(self, session_id: str) -> dict[str, Any]:
        rec = self._sessions.pop(session_id, None)
        ev = self._evicted.pop(session_id, None)
        persisted = self._unpersist_session(session_id)
        if rec is None and ev is None and persisted is None:
            raise NotFoundError(f"Unknown or already closed M0 session_id {session_id!r}", code="SESSION_NOT_FOUND")
        if rec is not None:
            self._terminate_proc(rec.proc)
            shared_elsewhere = rec.sandbox_dir is not None and any(
                r.sandbox_dir == rec.sandbox_dir for r in self._sessions.values()
            )
            if rec.owns_sandbox_dir and not shared_elsewhere and rec.sandbox_dir is not None and rec.sandbox_dir.exists():
                shutil.rmtree(rec.sandbox_dir, ignore_errors=True)
        elif ev is not None and ev.get("owns_sandbox_dir") and ev.get("sandbox_dir"):
            sb = Path(str(ev["sandbox_dir"]))
            if sb.exists() and not any(r.sandbox_dir == sb for r in self._sessions.values()):
                shutil.rmtree(sb, ignore_errors=True)
        elif persisted is not None and persisted.get("sandbox_dir"):
            sb = Path(str(persisted["sandbox_dir"]))
            if sb.exists():
                shutil.rmtree(sb, ignore_errors=True)
        return {"session_id": session_id, "closed": True}

    def detach_all(self) -> None:
        """Stop worker subprocesses on server exit WITHOUT deleting persisted session records or sandbox dirs."""
        for sid in list(self._sessions.keys()):
            rec = self._sessions.pop(sid, None)
            if rec is not None:
                try:
                    self._terminate_proc(rec.proc)
                except Exception:
                    pass

    def close_all(self) -> None:
        for sid in list(self._sessions.keys()) + list(self._evicted.keys()):
            try:
                self.close_session(sid)
            except Exception:
                pass


def create_m0_mcp_server(
    *,
    allow_admin: bool = False,
    locked_actor: Mapping[str, Any] | None = None,
    timeout_seconds: float = 120.0,
    session_store_path: Path | str | None = None,
    switcher_mode: str | None = None,
    max_live_workers: int | None = None,
) -> MCPServer:
    """Create the headless M0 (OSDK) MCP server with per-session worker isolation & MCP Apps UI."""
    mgr = M0SessionManager(
        allow_admin=allow_admin,
        locked_actor=locked_actor,
        timeout_seconds=timeout_seconds,
        session_store_path=session_store_path,
        switcher_mode=switcher_mode,
        max_live_workers=max_live_workers,
    )
    srv = MCPServer("openontology-m0-mcp")
    # Attach manager reference for explicit deterministic cleanup in tests
    srv.session_manager = mgr  # type: ignore[attr-defined]

    def _open_session(**kwargs: Any) -> dict[str, Any]:
        return mgr.open_session(OpenSessionParams.model_validate(kwargs))

    def _get_role_handbook(session_id: str) -> dict[str, Any]:
        return mgr.call(session_id, "get_role_handbook", {})

    def _query_objects(**kwargs: Any) -> dict[str, Any]:
        sid = str(kwargs.pop("session_id"))
        if "traverse" in kwargs and kwargs["traverse"]:
            kwargs["traverse"] = [
                t.model_dump(mode="json") if isinstance(t, BaseModel) else t for t in kwargs["traverse"]
            ]
        return mgr.call(sid, "query_objects", kwargs)

    def _invoke_action(
        session_id: str,
        action: str,
        params: dict[str, Any],
        expected_params_hash: str | None = None,
        expected_diff_hash: str | None = None,
        form_only: bool = False,
    ) -> dict[str, Any]:
        del form_only
        payload: dict[str, Any] = {"action": action, "params": params}
        if expected_params_hash is not None:
            payload["expected_params_hash"] = expected_params_hash
        if expected_diff_hash is not None:
            payload["expected_diff_hash"] = expected_diff_hash
        return mgr.call(session_id, "invoke_action", payload)

    def _dry_run_action(
        session_id: str,
        action: str,
        params: dict[str, Any],
        expected_params_hash: str | None = None,
        expected_diff_hash: str | None = None,
        form_only: bool = False,
    ) -> dict[str, Any]:
        del expected_params_hash, expected_diff_hash
        return mgr.call(session_id, "dry_run_action", {"action": action, "params": params, "form_only": form_only})

    def _work_items(**kwargs: Any) -> dict[str, Any]:
        sid = str(kwargs.pop("session_id"))
        return mgr.call(sid, "work_items", kwargs)

    def _call_readonly_service(
        session_id: str,
        service: str,
        operation: str,
        params: dict[str, Any],
        form_only: bool = False,
    ) -> dict[str, Any]:
        return mgr.call(
            session_id,
            "call_readonly_service",
            {"service": service, "operation": operation, "params": params, "form_only": form_only},
        )

    def _world_ops(
        session_id: str,
        op: str,
        limit: int = 50,
        advance_seconds: int = 0,
        scenarios: list[dict[str, Any]] | None = None,
        model: str | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        actor_id: str | None = None,
        display_name: str | None = None,
        target_name: str | None = None,
        target_kind: str | None = None,
        actor_type: str = "human",
        rls_tags: dict[str, str] | None = None,
        external_identity: str | None = None,
        status: str | None = None,
        include_disabled: bool = False,
    ) -> dict[str, Any]:
        if op == "reload":
            return mgr.reload_session(session_id)
        if op == "close":
            return mgr.close_session(session_id)
        if op == "identity_directory":
            return mgr.get_identity_directory(session_id)
        payload: dict[str, Any] = {
            "op": op,
            "limit": limit,
            "advance_seconds": advance_seconds,
            "actor_type": actor_type,
            "include_disabled": include_disabled,
        }
        for k, v in (
            ("scenarios", scenarios),
            ("model", model),
            ("base_url", base_url),
            ("api_key", api_key),
            ("actor_id", actor_id),
            ("display_name", display_name),
            ("target_name", target_name),
            ("target_kind", target_kind),
            ("rls_tags", rls_tags),
            ("external_identity", external_identity),
            ("status", status),
        ):
            if v is not None:
                payload[k] = v
        return mgr.call(session_id, "world_ops", payload)

    def _open_m0_workbench(session_id: str | None = None) -> dict[str, Any]:
        sessions = mgr.list_sessions()
        if not sessions:
            return {
                "sessions": [],
                "active_session_id": None,
                "message": "No active M0 sessions yet. Open a session via open_session first.",
            }
        target_sid = session_id or mgr._last_focused_session_id or sessions[-1]["session_id"]
        if not any(s["session_id"] == target_sid for s in sessions):
            target_sid = sessions[-1]["session_id"]
        rec = mgr._get_session(target_sid)
        card = rec.last_card
        if card is None or card.get("card_type") in ("role", "mailbox"):
            try:
                is_mb = rec.init_cfg.get("surface") == "mailbox" or (isinstance(card, dict) and card.get("card_type") == "mailbox")
                hb = mgr.call(target_sid, "work_items", {"op": "inbox"}) if is_mb else mgr.call(target_sid, "get_role_handbook", {})
                fresh = hb.get("card") if isinstance(hb, dict) else None
                if fresh is not None:
                    card = fresh
            except Exception:
                pass
        out: dict[str, Any] = {
            "sessions": sessions,
            "active_session_id": target_sid,
            "focus_seq": rec.focus_seq,
            "switcher_mode": mgr.switcher_mode,
        }
        if card is not None:
            out["card"] = card
        return out

    def _get_workbench_focus(
        session_id: str | None = None,
        since_seq: int = 0,
        current_card_id: str = "",
    ) -> dict[str, Any]:
        sessions = mgr.list_sessions()
        if not sessions:
            return {"unchanged": True, "focus_seq": 0, "active_session_id": None, "sessions": []}
        # Always check if the globally most recently focused session advanced past since_seq
        # (e.g., left-side Agent opened or acted on a brand-new session while right pane showed an older one).
        latest_sid = mgr._last_focused_session_id
        latest_rec = mgr._sessions.get(latest_sid) if latest_sid else None
        if latest_rec is not None and latest_rec.focus_seq > since_seq and latest_rec.last_card is not None:
            target_sid = latest_rec.session_id
            rec = latest_rec
        else:
            target_sid = session_id or latest_sid or sessions[-1]["session_id"]
            if not any(s["session_id"] == target_sid for s in sessions):
                target_sid = sessions[-1]["session_id"]
            rec = mgr._get_session(target_sid)
        card = rec.last_card
        card_id = str(card.get("card_id") or "") if isinstance(card, dict) else ""
        if rec.focus_seq <= since_seq or (current_card_id and card_id == current_card_id) or card is None:
            return {
                "unchanged": True,
                "focus_seq": rec.focus_seq,
                "active_session_id": target_sid,
                "sessions": sessions,
            }
        return {
            "unchanged": False,
            "focus_seq": rec.focus_seq,
            "active_session_id": target_sid,
            "sessions": sessions,
            "card": card,
        }

    def _list_active_sessions() -> dict[str, Any]:
        return {"sessions": mgr.list_sessions(), "switcher_mode": mgr.switcher_mode}

    srv.register_resource(
        M0_APP_URI,
        name="OpenOntology M0 Cards",
        description="Interactive Entity, Service, and Role cards for OpenOntology M0 (SEP-1865 MCP App).",
        mime_type=M0_APP_MIME_TYPE,
        handler=load_m0_app_html,
        meta=RESOURCE_UI_META,
    )

    srv.register(
        "open_session",
        title="Open M0 Session",
        description="Open a persistent live or sandbox M0 session bound strictly to a declared business Role Actor.",
        params_model=OpenSessionParams,
        handler=_open_session,
        meta=INLINE_UI_META,
    )
    srv.register(
        "get_role_handbook",
        title="Role Workbench",
        description="Get the current Role's @sop instructions, authorized @action schemas, entity metadata, and @readonly services.",
        params_model=SessionOnlyParams,
        handler=_get_role_handbook,
        meta=INLINE_UI_META,
    )
    srv.register(
        "query_objects",
        title="Query Entities",
        description="Run LINQ-style OSDK ObjectSet queries (where/traverse/order_by/aggregate) with push-down RLS and anti-side-channel protection.",
        params_model=QueryObjectsParams,
        handler=_query_objects,
        meta=INLINE_UI_META,
    )
    srv.register(
        "invoke_action",
        title="Invoke Action",
        description="Invoke a governed @action through Actor-bound OSDK (transaction, FSM, @invariant, ledger, Post-Commit push).",
        params_model=ActionCallParams,
        handler=_invoke_action,
        meta=INLINE_UI_META,
    )
    srv.register(
        "dry_run_action",
        title="Dry-Run Preview",
        description="Preview a governed @action inside a DB SAVEPOINT with rollback (zero side effects, zero external push).",
        params_model=ActionCallParams,
        handler=_dry_run_action,
        meta=INLINE_UI_META,
    )
    srv.register(
        "work_items",
        title="WorkItem Inbox",
        description="Read inbox WorkItems or start/complete/reject/cancel them under separation-of-duties governance.",
        params_model=WorkItemsParams,
        handler=_work_items,
        meta=INLINE_UI_META,
    )
    srv.register(
        "call_readonly_service",
        title="Readonly Service",
        description="Query a pure @readonly external ServiceInterface (e.g., RAG policy search or live FX lookup).",
        params_model=CallReadonlyServiceParams,
        handler=_call_readonly_service,
        meta=INLINE_UI_META,
    )
    srv.register(
        "world_ops",
        title="World Operations",
        description="Inspect scoped/masked ledger, check or sync/advance Clock, view visible pending organs, reload code, or close session.",
        params_model=WorldOpsParams,
        handler=_world_ops,
    )
    srv.register(
        "open_m0_workbench",
        title="OpenOntology M0",
        description="Open the persistent OpenOntology M0 interactive workbench showing active sessions and Entity/Service/Role cards.",
        params_model=WorkbenchParams,
        handler=_open_m0_workbench,
        meta=WORKBENCH_UI_META,
    )
    srv.register(
        "list_active_sessions",
        title="List Active M0 Sessions",
        description="Return currently open M0 sessions for the MCP App UI switcher.",
        params_model=EmptyParams,
        handler=_list_active_sessions,
        meta=APP_ONLY_META,
    )
    srv.register(
        "get_workbench_focus",
        title="Get Workbench Focus Update",
        description="App-only lightweight focus sync check returning the latest card when focus_seq advances.",
        params_model=WorkbenchFocusParams,
        handler=_get_workbench_focus,
        meta=APP_ONLY_META,
    )
    return srv
