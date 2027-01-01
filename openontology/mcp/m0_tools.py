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
import re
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

from ..dsl import Actor
from ..errors import GovernanceViolationError, NotFoundError, OpenOntologyError, PermissionDeniedError
from ..runtime.security import rls_scope_matches
from ..runtime.society import WorldSociety, resolve_default_society_dir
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


def _default_data_dir(runtime_module: str, *, society: WorldSociety | None = None) -> Path:
    src = _resolve_runtime_source_path(runtime_module)
    if src is not None:
        # Handle both <parent>/<slug>/runtime/app_runtime.py and <repo>/examples/<slug>/runtime/app_runtime.py
        if src.parent.name == "runtime":
            return src.parent.parent / "data"
        if society is not None:
            return society.worlds_dir / src.stem
        return infer_project_root(src) / "data"
    if society is not None:
        return society.worlds_dir / "default"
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
    actor_display_name: str | None = Field(
        default=None,
        description="Optional human-readable display name for the logged-in actor (e.g., from auth store)",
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
    db_url: str | None = Field(
        default=None,
        description="Optional full SQLAlchemy database URL (e.g. 'postgresql+psycopg://user:pass@host:5432/db' or 'sqlite:///...')",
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
        description="Optional existing sandbox session_id whose isolated sandbox DB this sandbox session should share (for end-to-end Role + Mailbox or Paired Federated Sandbox rehearsal without touching live DB)",
    )
    federated_sandbox: bool = Field(
        default=False,
        description="When True in sandbox mode, clone workspace federation relay into isolated sandbox directory (and allow cross-ontology sandbox_peer_session_id pairing)",
    )
    peer_session_id: str | None = Field(
        default=None,
        description="Optional existing session_id to inherit runtime_module/db_path from without exposing host paths",
    )
    instance_id: str | None = Field(
        default=None,
        description="Optional WorldInstance instance_id inside the Virtual Society (e.g. 'jingan_cafe')",
    )
    display_name: str | None = Field(
        default=None,
        description="Optional human-readable WorldInstance display name shown in the workbench",
    )
    world_uri: str | None = Field(
        default=None,
        description="Optional canonical WorldInstance URI (world://<ontology>/<instance_id>)",
    )
    ui_initiated: bool = Field(
        default=False,
        description="Internal UI origin flag (prevents cross-tab focus hijacking)",
    )


class SessionOnlyParams(BaseModel):
    session_id: str = Field(description="Active M0 session_id returned by open_session")
    ui_initiated: bool = Field(default=False, description="Internal UI origin flag")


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
    ui_initiated: bool = Field(default=False, description="Internal UI origin flag")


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
    ui_initiated: bool = Field(default=False, description="Internal UI origin flag")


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
    ui_initiated: bool = Field(default=False, description="Internal UI origin flag")


class CallReadonlyServiceParams(BaseModel):
    session_id: str = Field(description="Active M0 session_id")
    service: str = Field(description="Registered internal Service or external ServiceInterface/AgentInterface name")
    operation: str = Field(description="Pure readonly @op or @skill name")
    params: dict[str, Any] = Field(default_factory=dict, description="Operation or skill arguments")
    form_only: bool = Field(
        default=False,
        description="When True, emit an editable oo.card/v1 parameter form card (phase='form') without invoking the service",
    )
    ui_initiated: bool = Field(default=False, description="Internal UI origin flag")


class WorldOpsParams(BaseModel):
    session_id: str = Field(
        default="",
        description="Active M0 session_id (optional for Virtual Society ops: society_overview/list_ontology_registry/instantiate_world/open_society_world)",
    )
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
        "list_bindings",
        "bind_slot",
        "bind_external_agent_lease",
        "accept_binding",
        "suspend_binding",
        "revoke_binding",
        "identity_directory",
        "society_overview",
        "list_ontology_registry",
        "instantiate_world",
        "open_society_world",
        "delete_society_world",
        "counter_open_thread",
        "counter_send_message",
        "counter_list_threads",
        "counter_reply",
        "counter_set_mode",
        "export_tabular",
        "import_tabular",
        "import_template",
        "upload_attachment",
        "get_attachment",
        "render_print_doc",
        "list_memory_docs",
        "read_memory_doc",
        "search_episode_cases",
        "read_episode_case",
        "reset_sandbox",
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
    actor_id: str | None = Field(default=None, description="Actor ID for register_actor/update_actor/disable_actor/enable_actor/open_society_world")
    display_name: str | None = Field(default=None, description="Human-readable actor or world instance name")
    target_name: str | None = Field(default=None, description="Target Role or Organ AgentInterface name for register_actor/list_actors")
    target_kind: Literal["role", "organ"] | None = Field(default=None, description="Optional target kind ('role' or 'organ')")
    actor_type: Literal["human", "agent"] = Field(default="human", description="Actor type ('human' or 'agent') for register_actor")
    rls_tags: dict[str, str] | None = Field(default=None, description="Optional RLS tags bound to this Actor")
    external_identity: str | None = Field(default=None, description="Optional external IAM/Feishu identity ID")
    status: Literal["active", "disabled"] | None = Field(default=None, description="Optional status for update_actor")
    include_disabled: bool = Field(default=False, description="Include disabled actors in op='list_actors'")
    world_id: str | None = Field(default=None, description="Optional target world_id for op='identity_directory'")
    binding_id: str | None = Field(default=None, description="WorldBinding ID for accept_binding/suspend_binding/revoke_binding")
    bound_world_uri: str | None = Field(default=None, description="Target WorldInstance URI for op='bind_slot'")
    slot_kind: Literal["role", "organ", "agent", "service", "event"] | None = Field(default=None, description="Slot kind for list_bindings/bind_slot")
    slot_name: str | None = Field(default=None, description="Slot name for list_bindings/bind_slot")
    role_name: str | None = Field(default=None, description="Target internal Role name for op='bind_external_agent_lease'")
    a2a_endpoint: str | None = Field(default=None, description="Optional outbound A2A callback URL for op='bind_external_agent_lease'")
    ttl_seconds: int | None = Field(default=None, ge=1, le=86400, description="Lease TTL seconds for op='bind_external_agent_lease' (default 3600, max 86400)")
    bound_kind: Literal["ontology", "pooled_ontology", "object", "agent", "human", "remote"] | None = Field(default=None, description="Bound WorldInstance kind for op='bind_slot'")
    acceptance_mode: Literal["direct", "bilateral"] | None = Field(default=None, description="Binding acceptance mode for op='bind_slot'")
    reason: str | None = Field(default=None, description="Optional reason for suspend_binding/revoke_binding")
    ontology_ids: list[str] | None = Field(default=None, description="Selected OntologyRegistry IDs (1 or N) for op='instantiate_world'")
    instance_id: str | None = Field(default=None, description="Target WorldInstance instance_id for instantiate_world/open_society_world")
    world_uri: str | None = Field(default=None, description="Target WorldInstance URI for op='open_society_world'")
    category: Literal["individual", "enterprise", "institution", "general"] | None = Field(default=None, description="Subject category filter or tag for registry/instantiation")
    query: str | None = Field(default=None, description="Optional search query for op='list_ontology_registry'")
    role: str | None = Field(default=None, description="Optional target Role name for op='open_society_world'")
    surface: Literal["role", "public"] | None = Field(default=None, description="Optional target surface ('role' or 'public') for op='open_society_world'")
    public_role: str | None = Field(default=None, description="Target public Role name (AgentInterface) for counter_* ops")
    thread_id: str | None = Field(default=None, description="Target CounterThread ID for counter_send_message/counter_reply/counter_list_threads")
    message: str | None = Field(default=None, description="Natural-language message body for counter_send_message/counter_reply")
    caller_world_uri: str | None = Field(default=None, description="Caller WorldInstance URI for counter_open_thread/counter_send_message/counter_list_threads")
    caller_display_name: str | None = Field(default=None, description="Caller display name for counter_open_thread")
    handler_mode: Literal["ai", "human"] | None = Field(default=None, description="Counter handler mode ('ai' or 'human') for counter_set_mode")
    entity: str | None = Field(default=None, description="Target Entity name for export_tabular / render_print_doc")
    format: Literal["csv", "xlsx"] | None = Field(default=None, description="Export file format ('csv' or 'xlsx') for export_tabular")
    where: dict[str, Any] | None = Field(default=None, description="Optional equality filter dict for export_tabular")
    action: str | None = Field(default=None, description="Target creation action name for import_tabular")
    filename: str | None = Field(default=None, description="Uploaded file name for import_tabular / upload_attachment")
    content_base64: str | None = Field(default=None, description="Base64-encoded file payload for import_tabular / upload_attachment")
    content_type: str | None = Field(default=None, description="Optional declared MIME type for upload_attachment")
    dry_run: bool = Field(default=True, description="Dry-run preview flag for import_tabular (True = validate only, False = commit)")
    atomic: bool = Field(default=True, description="All-or-nothing commit guard for import_tabular")
    column_map: dict[str, str] | None = Field(default=None, description="Optional header-to-parameter mapping for import_tabular")
    attachment_id: str | None = Field(default=None, description="Target Attachment ID for get_attachment")
    pk: Any | None = Field(default=None, description="Target Entity primary key value for render_print_doc")
    doc_id_or_slug: str | None = Field(default=None, description="Target KnowledgeDoc ID or slug for op='read_memory_doc'")
    doc_kind: str | None = Field(default=None, description="Optional KnowledgeDoc kind filter for op='list_memory_docs'")
    case_id: str | None = Field(default=None, description="Target EpisodeCase ID for op='read_episode_case'")
    outcome_kind: str | None = Field(default=None, description="Optional outcome_kind filter for op='search_episode_cases'")
    anchor_entity: str | None = Field(default=None, description="Optional anchor_entity filter for op='search_episode_cases'")
    tag: str | None = Field(default=None, description="Optional tag filter for op='search_episode_cases'")
    include_drafts: bool = Field(default=False, description="Include visible drafts for memory list/search ops")
    include_superseded: bool = Field(default=False, description="Include superseded docs for op='list_memory_docs'")
    offset: int = Field(default=0, ge=0, description="Character offset for paginated op='read_memory_doc'")
    ui_initiated: bool = Field(default=False, description="Internal UI origin flag")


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
def _extract_role_dashboard_meta(card: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(card, Mapping) or card.get("card_type") != "role":
        return None
    p = card.get("payload")
    if not isinstance(p, Mapping) or not isinstance(p.get("dashboard"), Mapping):
        return None
    role_obj = p.get("role") if isinstance(p.get("role"), Mapping) else {}
    return {
        "dashboard": dict(p["dashboard"]),
        "sops": list(role_obj.get("sops") or []),
        "managed_public_roles": list(role_obj.get("managed_public_roles") or []),
        "institutional_memory": dict(role_obj["institutional_memory"])
        if isinstance(role_obj.get("institutional_memory"), Mapping)
        else None,
    }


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
    last_role_meta: dict[str, Any] | None = None
    focus_seq: int = 0
    focus_card_id: str = ""
    world_id: str = "live"
    owns_sandbox_dir: bool = False
    last_used_at: float = field(default_factory=time.time)
    io_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)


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
        society_dir: Path | str | None = None,
        workspace_root: Path | str | None = None,
        switcher_mode: str | None = None,
        max_live_workers: int | None = None,
        worker_env: Mapping[str, str] | None = None,
        allow_multi_user_sessions: bool = False,
    ) -> None:
        self.allow_admin = allow_admin
        self.allow_multi_user_sessions = bool(allow_multi_user_sessions)
        self.locked_actor = dict(locked_actor) if locked_actor is not None else load_locked_actor_from_env()
        self.timeout_seconds = float(timeout_seconds)
        self._worker_env: dict[str, str] = {str(k): str(v) for k, v in (worker_env or {}).items()}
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
        self.society = WorldSociety(
            resolve_default_society_dir(
                society_dir=society_dir,
                session_store_path=self._store_path,
                workspace_root=workspace_root,
            ),
            workspace_root=workspace_root,
        )
        self._mgr_lock = threading.RLock()
        self._sessions: dict[str, _SessionRecord] = {}
        self._evicted: dict[str, dict[str, Any]] = {}
        self._production_bound_lock: dict[str, Any] | None = None
        self._focus_seq: int = 0
        self._last_focused_session_id: str | None = None
        self._last_agent_focus_sid: str | None = None
        self._last_agent_focus_seq: int = 0
        self._last_ui_focus_sid: str | None = None
        self._last_ui_focus_seq: int = 0
        self._counter_workers: dict[str, tuple[subprocess.Popen[bytes], bytearray]] = {}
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
    def _norm_rls_key(rls: Mapping[str, Any] | None) -> str:
        clean = {str(k): str(v) for k, v in dict(rls or {}).items() if v is not None and str(v) != ""}
        return json.dumps(clean, ensure_ascii=False, sort_keys=True)

    @classmethod
    def _session_dedup_key(cls, cfg: Mapping[str, Any]) -> tuple[str, str, str, str, str, str, str, str]:
        return (
            str(cfg.get("runtime_module") or ""),
            str(cfg.get("world_id") or ("live" if cfg.get("mode", "live") == "live" else "")),
            str(cfg.get("surface") or "role"),
            str(cfg.get("role") or ""),
            str(cfg.get("actor_id") or ""),
            str(cfg.get("mode") or "live"),
            str(cfg.get("db_url") or ""),
            cls._norm_rls_key(cfg.get("rls_tags")),
        )

    def _persist_session(self, rec: _SessionRecord) -> None:
        if self._store_path is None:
            return
        with self._mgr_lock:
            store = self._load_persisted_store()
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
                "world_id": rec.world_id,
                "owns_sandbox_dir": bool(rec.owns_sandbox_dir),
                "focus_seq": int(rec.focus_seq),
                "focus_card_id": str(rec.focus_card_id or ""),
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
        with self._mgr_lock:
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
        effective_lock = self.locked_actor or self._production_bound_lock
        if effective_lock is not None:
            for k in ("runtime_module", "role", "actor_id", "mode", "surface", "factory"):
                if k in effective_lock and init_cfg.get(k) != effective_lock[k]:
                    return False
            if "rls_tags" in effective_lock:
                expected_rls = {str(k): str(v) for k, v in dict(effective_lock["rls_tags"] or {}).items()}
                actual_rls = {str(k): str(v) for k, v in dict(init_cfg.get("rls_tags") or {}).items()}
                if actual_rls != expected_rls:
                    return False
            if "db_path" in effective_lock and effective_lock["db_path"]:
                expected_db = f"sqlite:///{Path(str(effective_lock['db_path'])).expanduser().resolve()}"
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
        eff_world_id = str(
            entry.get("world_id")
            or init_cfg.get("world_id")
            or ("live" if init_cfg.get("mode", "live") == "live" else f"sb_{session_id[-6:]}")
        )
        init_cfg["world_id"] = eff_world_id
        owns_sb = bool(entry.get("owns_sandbox_dir", init_cfg.get("mode") == "sandbox"))
        init_role_meta = _extract_role_dashboard_meta(card) if isinstance(card, dict) else None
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
            last_role_meta=init_role_meta,
            focus_seq=int(entry.get("focus_seq") or 0),
            focus_card_id=str(entry.get("focus_card_id") or ""),
            world_id=eff_world_id,
            owns_sandbox_dir=owns_sb,
        )
        self._sessions[session_id] = rec
        self._persist_session(rec)
        return rec

    def _apply_lock_policy(self, params: OpenSessionParams) -> dict[str, Any]:
        effective_lock = self.locked_actor if self.locked_actor is not None else self._production_bound_lock
        if effective_lock is None:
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
                "db_url": params.db_url,
                "factory": params.factory,
                "unmasked": params.unmasked,
            }

        locked = effective_lock
        l_mod = locked.get("runtime_module")
        l_role = locked.get("role")
        l_actor_id = locked.get("actor_id") or (f"m0:{l_role}" if l_role else None)
        l_rls = {str(k): str(v) for k, v in dict(locked.get("rls_tags") or {}).items()}
        l_mode = str(locked.get("mode") or "live")
        l_surface = str(locked.get("surface") or ("public" if str(l_role or "") == "__public__" else "role"))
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
        if params.surface != l_surface:
            raise PermissionDeniedError(
                f"surface is locked to {l_surface!r}; cannot switch to {params.surface!r}",
                code="ACTOR_LOCKED_MISMATCH",
            )
        if params.mode != l_mode:
            raise PermissionDeniedError(
                f"mode is locked to {l_mode!r}; cannot switch to {params.mode!r}",
                code="ACTOR_LOCKED_MISMATCH",
            )
        if params.rls_tags and params.rls_tags != l_rls:
            raise PermissionDeniedError(
                f"rls_tags are locked to {l_rls!r}", code="ACTOR_LOCKED_MISMATCH"
            )
        if params.db_path is not None and l_db is not None and str(Path(params.db_path).resolve()) != str(Path(l_db).resolve()):
            raise PermissionDeniedError("db_path is locked by production actor policy", code="ACTOR_LOCKED_MISMATCH")
        if params.unmasked and not l_unmasked:
            raise PermissionDeniedError("unmasked=True is forbidden by locked actor policy", code="ACTOR_LOCKED_MISMATCH")
        if params.sandbox_peer_session_id and l_mode != "sandbox":
            raise PermissionDeniedError(
                "sandbox_peer_session_id is forbidden when actor is locked to live mode",
                code="ACTOR_LOCKED_MISMATCH",
            )

        resolved_mod = l_mod or params.runtime_module
        resolved_role = l_role or params.role
        if not resolved_mod or not resolved_role:
            raise ValueError("Locked actor configuration must supply runtime_module and role")

        return {
            "runtime_module": str(resolved_mod),
            "role": str(resolved_role),
            "surface": l_surface,
            "actor_id": str(l_actor_id or f"m0:{resolved_role}"),
            "rls_tags": l_rls,
            "mode": l_mode,
            "db_path": l_db or params.db_path,
            "db_url": locked.get("db_url") or params.db_url,
            "factory": l_factory or params.factory,
            "unmasked": l_unmasked,
        }

    def _spawn_worker(
        self,
        init_cfg: dict[str, Any],
        project_root: Path | None,
    ) -> tuple[subprocess.Popen[bytes], bytearray, dict[str, Any]]:
        env = dict(os.environ)
        if self._worker_env:
            env.update(self._worker_env)
        env["PYTHONPATH"] = build_pythonpath(project_root)
        if init_cfg.get("sandbox_relay_db"):
            env["OO_FEDERATION_RELAY_DB"] = str(init_cfg["sandbox_relay_db"])
            env["OO_FEDERATION_RELAY_MODE"] = "paired_sandbox"
        elif init_cfg.get("mode") == "sandbox":
            # Single-world sandbox MUST NEVER read, write, or consume live federation relay (RFC-0010 v2 P0-3)
            env.pop("OO_FEDERATION_RELAY_DB", None)
            env["OO_FEDERATION_RELAY_MODE"] = "sandbox_intercept"
        else:
            # Zero-config Virtual Society shared relay for all live worlds (respects explicit env override if set)
            env.setdefault("OO_FEDERATION_RELAY_DB", str(self.society.relay_path))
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
            if code in ("PERMISSION_DENIED", "ADMIN_ROLE_FORBIDDEN", "UNMASKED_FORBIDDEN", "LIVE_CLOCK_ADVANCE_FORBIDDEN", "ACTOR_LOCKED_MISMATCH", "RLS_WRITE_FORBIDDEN", "WILDCARD_RLS_FORBIDDEN", "WEBHOOK_DIRECT_INVOKE_FORBIDDEN", "PUBLIC_SURFACE_ENTITY_FORBIDDEN", "PUBLIC_SURFACE_WORKITEM_FORBIDDEN", "MAILBOX_SURFACE_ONTOLOGY_FORBIDDEN", "MAILBOX_COUNTERPARTY_SANDBOX_ONLY", "WORK_ITEM_ASSIGNED_TO_OTHER", "WORK_ITEM_CLAIMED_BY_OTHER", "ACTOR_DISABLED", "ACTOR_ROLE_MISMATCH", "ACTOR_NOT_REGISTERED", "ACTOR_RLS_MISMATCH", "BINDING_REVOKED", "IAM_ADMIN_REQUIRED", "REVOCATION_UNAUTHORIZED", "COUNTER_STAFF_FORBIDDEN", "COUNTER_RLS_FORBIDDEN", "COUNTER_CALLER_MISMATCH"):
                err = PermissionDeniedError(msg, code=code)
            elif code in ("NOT_FOUND", "UNKNOWN_ROLE", "UNKNOWN_ENTITY", "UNKNOWN_SERVICE", "UNKNOWN_OPERATION", "UNBOUND_SERVICE", "UNKNOWN_AGENT_INTERFACE", "UNKNOWN_ACTOR_TARGET", "ACTOR_NOT_FOUND", "COUNTER_THREAD_NOT_FOUND", "UNKNOWN_PUBLIC_ROLE"):
                err = NotFoundError(msg, code=code)
            elif code in ("GOVERNANCE_VIOLATION", "SCHEMA_DRIFT_DETECTED", "PERSISTENCE_NOT_SUPPORTED", "PARAMS_HASH_MISMATCH", "STATE_DRIFT_SINCE_DRY_RUN", "PUBLIC_BOUNDARY_REQUIRED", "WEBHOOK_PUBLIC_SURFACE_FORBIDDEN", "UNKNOWN_RLS_TAG_KEY", "NO_PUBLIC_SURFACE", "ACTOR_ALREADY_EXISTS", "AMBIGUOUS_ACTOR_NAME", "ACTOR_TARGET_KIND_MISMATCH", "ACTOR_COUNTERPARTY_FORBIDDEN", "EMPTY_COUNTER_MESSAGE", "COUNTER_THREAD_CLOSED", "INVALID_HANDLER_MODE"):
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
                focus_seq=int(ev.get("focus_seq") or 0),
                focus_card_id=str(ev.get("focus_card_id") or ""),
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
                "focus_seq": int(victim.focus_seq),
                "focus_card_id": str(victim.focus_card_id or ""),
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

    def open_session(
        self,
        params: OpenSessionParams,
        *,
        worker_allow_admin: bool | None = None,
    ) -> dict[str, Any]:
        # Allow lazy identity activation from UI directory without exposing host paths on the wire
        if not params.runtime_module:
            ref_sid = params.peer_session_id or params.sandbox_peer_session_id
            if ref_sid:
                ref_rec = self._get_session(ref_sid)
                ref_surface = str(ref_rec.init_cfg.get("surface") or "role")
                if ref_surface == "public":
                    raise PermissionDeniedError(
                        "无法从对外公开服务台会话继承内部岗位运行态配置，请先在任意内部岗位或外部终端页签切换身份",
                        code="PEER_SESSION_FORBIDDEN",
                    )
                params = params.model_copy(
                    update={
                        "runtime_module": str(ref_rec.init_cfg.get("runtime_module") or ""),
                        "db_path": params.db_path or (str(ref_rec.init_cfg.get("db_path") or "") or None),
                        "db_url": params.db_url or (str(ref_rec.init_cfg.get("db_url") or "") or None),
                        "factory": params.factory or ref_rec.init_cfg.get("factory"),
                        "instance_id": params.instance_id or (str(ref_rec.init_cfg.get("instance_id") or "") or None),
                        "display_name": params.display_name or (str(ref_rec.init_cfg.get("display_name") or "") or None),
                        "world_uri": params.world_uri or (str(ref_rec.init_cfg.get("world_uri") or "") or None),
                    }
                )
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

        explicit_db_url = str(resolved.get("db_url") or "").strip()
        is_remote_db_url = bool(explicit_db_url and "://" in explicit_db_url and not explicit_db_url.startswith("sqlite:"))
        if is_remote_db_url:
            live_adapter_dir = _default_data_dir(rt_module, society=self.society).resolve()
            live_adapter_dir.mkdir(parents=True, exist_ok=True)
            live_db_path = live_adapter_dir / "brain.sqlite3"
        elif explicit_db_url.startswith("sqlite:///"):
            live_db_path = Path(explicit_db_url[len("sqlite:///") :]).expanduser().resolve()
            live_adapter_dir = live_db_path.parent
        elif resolved["db_path"]:
            live_db_path = Path(resolved["db_path"]).expanduser().resolve()
            live_adapter_dir = live_db_path.parent
        else:
            live_adapter_dir = _default_data_dir(rt_module, society=self.society).resolve()
            live_db_path = live_adapter_dir / "brain.sqlite3"

        sandbox_dir: Path | None = None
        owns_sandbox_dir = False
        world_id = f"live:{params.instance_id}" if (mode == "live" and params.instance_id and params.instance_id != "default") else "live"
        if mode == "sandbox":
            if is_remote_db_url:
                raise GovernanceViolationError(
                    "Sandbox mode currently requires a local SQLite database; use a dedicated clone DB URL for PostgreSQL testing.",
                    code="SANDBOX_REQUIRES_SQLITE",
                )
            peer_rec: _SessionRecord | None = None
            if params.sandbox_peer_session_id:
                try:
                    cand = self._get_session(params.sandbox_peer_session_id)
                except NotFoundError as exc:
                    raise NotFoundError(
                        f"sandbox_peer_session_id {params.sandbox_peer_session_id!r} not found",
                        code="SANDBOX_PEER_NOT_FOUND",
                    ) from exc
                if cand.init_cfg.get("mode") != "sandbox" or cand.sandbox_dir is None or not cand.sandbox_dir.exists():
                    raise GovernanceViolationError(
                        f"sandbox_peer_session_id {params.sandbox_peer_session_id!r} is not an active sandbox session",
                        code="INVALID_SANDBOX_PEER",
                    )
                same_rt_peer = str(cand.init_cfg.get("runtime_module") or "") == rt_module
                if not same_rt_peer and not params.federated_sandbox:
                    raise PermissionDeniedError(
                        "sandbox_peer_session_id belongs to a different runtime_module",
                        code="SANDBOX_PEER_MISMATCH",
                    )
                cand_rls = {str(k): str(v) for k, v in dict(cand.init_cfg.get("rls_tags") or {}).items() if v}
                req_rls = {str(k): str(v) for k, v in dict(resolved.get("rls_tags") or {}).items() if v}
                is_admin_req = self.allow_admin and resolved["role"] == "admin"
                if (
                    same_rt_peer
                    and not is_admin_req
                    and resolved.get("surface", "role") == "role"
                    and cand_rls
                    and req_rls != cand_rls
                ):
                    raise PermissionDeniedError(
                        "Cannot join sandbox peer belonging to a different tenant rls_tags scope",
                        code="SANDBOX_PEER_TENANT_MISMATCH",
                    )
                peer_rec = cand
            sandbox_relay_db = ""
            sandbox_source_relay = ""
            live_relay_env = os.environ.get("OO_FEDERATION_RELAY_DB", "").strip()
            if live_relay_env and Path(live_relay_env).expanduser().exists():
                sandbox_source_relay = str(Path(live_relay_env).expanduser().resolve())
            elif (live_adapter_dir / "relay.sqlite3").exists():
                sandbox_source_relay = str((live_adapter_dir / "relay.sqlite3").resolve())
            elif self.society.relay_path.exists():
                sandbox_source_relay = str(self.society.relay_path.resolve())

            if peer_rec is not None and peer_rec.sandbox_dir is not None and peer_rec.sandbox_dir.exists():
                sandbox_dir = peer_rec.sandbox_dir
                owns_sandbox_dir = False
                world_id = peer_rec.world_id
                if str(peer_rec.init_cfg.get("runtime_module") or "") == rt_module:
                    target_db = Path(str(peer_rec.init_cfg.get("sandbox_target_db") or (sandbox_dir / "brain.sqlite3")))
                else:
                    slug = re.sub(r"[^a-zA-Z0-9_]+", "_", Path(rt_module).stem or rt_module).strip("_") or "peer"
                    target_db = sandbox_dir / f"brain_{slug}.sqlite3"
                    if live_db_path.exists() and not target_db.exists():
                        _sqlite_online_copy(live_db_path, target_db)
                if params.federated_sandbox or peer_rec.init_cfg.get("sandbox_relay_db"):
                    sb_rel = sandbox_dir / "relay.sqlite3"
                    if not sb_rel.exists() and sandbox_source_relay:
                        from ..runtime.relay import SQLiteFederationRelay
                        SQLiteFederationRelay(sandbox_source_relay).clone_to(sb_rel)
                    sandbox_relay_db = str(sb_rel)
                effective_db_url = f"sqlite:///{target_db}"
                effective_adapter_dir = str(sandbox_dir)
            else:
                sandbox_dir = Path(tempfile.mkdtemp(prefix="oo_m0_sandbox_"))
                owns_sandbox_dir = True
                world_id = f"sb_{uuid.uuid4().hex[:6]}"
                target_db = sandbox_dir / "brain.sqlite3"
                if params.federated_sandbox and sandbox_source_relay:
                    from ..runtime.relay import SQLiteFederationRelay
                    sb_rel = sandbox_dir / "relay.sqlite3"
                    extra_pairs: list[tuple[Path, Path]] = []
                    if live_db_path.exists():
                        extra_pairs.append((live_db_path, target_db))
                    if (live_adapter_dir / "adapters.sqlite3").exists():
                        extra_pairs.append((live_adapter_dir / "adapters.sqlite3", sandbox_dir / "adapters.sqlite3"))
                    SQLiteFederationRelay(sandbox_source_relay).clone_to(sb_rel, extra_sqlite_pairs=extra_pairs)
                    sandbox_relay_db = str(sb_rel)
                else:
                    if live_db_path.exists():
                        _sqlite_online_copy(live_db_path, target_db)
                    live_adapters_db = live_adapter_dir / "adapters.sqlite3"
                    if live_adapters_db.exists():
                        _sqlite_online_copy(live_adapters_db, sandbox_dir / "adapters.sqlite3")
                    if params.federated_sandbox:
                        sandbox_relay_db = str(sandbox_dir / "relay.sqlite3")
                effective_db_url = f"sqlite:///{target_db}"
                effective_adapter_dir = str(sandbox_dir)
        else:
            sandbox_relay_db = ""
            sandbox_source_relay = ""
            target_db = live_db_path
            if is_remote_db_url:
                effective_db_url = explicit_db_url
            else:
                live_db_path.parent.mkdir(parents=True, exist_ok=True)
                effective_db_url = f"sqlite:///{live_db_path}"
            effective_adapter_dir = str(live_adapter_dir)

        # Deduplicate & reuse existing session for the exact same (runtime, world, surface, role, actor, rls)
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
                    fresh = self.call(existing.session_id, "get_role_handbook", {}, ui_initiated=params.ui_initiated)
                    card = fresh.get("card") if isinstance(fresh, dict) else existing.last_card
                except PermissionDeniedError:
                    try:
                        self.close_session(existing.session_id)
                    except Exception:
                        pass
                    raise
                except Exception:
                    card = existing.last_card
                    self._focus_seq += 1
                    existing.focus_seq = self._focus_seq
                    self._last_focused_session_id = existing.session_id
                    if params.ui_initiated:
                        self._last_ui_focus_sid = existing.session_id
                        self._last_ui_focus_seq = existing.focus_seq
                    else:
                        self._last_agent_focus_sid = existing.session_id
                        self._last_agent_focus_seq = existing.focus_seq
                out: dict[str, Any] = {
                    "session_id": existing.session_id,
                    "reused": True,
                    "world_id": existing.world_id,
                    "focus_seq": existing.focus_seq,
                    "switcher_mode": self.switcher_mode,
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
        eff_worker_allow_admin = (
            self.allow_admin if worker_allow_admin is None else bool(self.allow_admin and worker_allow_admin)
        )
        init_cfg = {
            "session_id": session_id,
            "runtime_module": rt_module,
            "factory": resolved["factory"],
            "mode": mode,
            "world_id": world_id,
            "db_url": effective_db_url,
            "db_path": "" if (mode != "live" or is_remote_db_url) else str(live_db_path),
            "sandbox_source_db": str(live_db_path) if mode == "sandbox" else "",
            "sandbox_target_db": str(target_db) if mode == "sandbox" else "",
            "sandbox_source_adapter_dir": str(live_adapter_dir) if mode == "sandbox" else "",
            "sandbox_relay_db": sandbox_relay_db if mode == "sandbox" else "",
            "sandbox_source_relay": sandbox_source_relay if mode == "sandbox" else "",
            "adapter_state_dir": effective_adapter_dir,
            "role": resolved["role"],
            "surface": resolved.get("surface", "role"),
            "actor_id": resolved["actor_id"],
            "rls_tags": resolved["rls_tags"],
            "unmasked": resolved["unmasked"],
            "allow_admin": eff_worker_allow_admin,
            "emit_cards": params.emit_cards,
        }
        if params.instance_id:
            init_cfg["instance_id"] = str(params.instance_id)
        if params.display_name:
            init_cfg["display_name"] = str(params.display_name)
        if params.actor_display_name:
            init_cfg["actor_display_name"] = str(params.actor_display_name)
        if params.world_uri:
            init_cfg["world_uri"] = str(params.world_uri)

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
        if actor_meta.get("actor_type"):
            init_cfg["actor_type"] = "agent" if str(actor_meta["actor_type"]) == "agent" else "human"
        if actor_meta.get("external_identity"):
            init_cfg["external_identity"] = str(actor_meta["external_identity"])
        if isinstance(actor_meta.get("rls_tags"), dict):
            init_cfg["rls_tags"] = {str(k): str(v) for k, v in actor_meta["rls_tags"].items() if v is not None and str(v) != ""}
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
            last_role_meta=_extract_role_dashboard_meta(card) if isinstance(card, dict) else None,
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
        if params.ui_initiated:
            self._last_ui_focus_sid = session_id
            self._last_ui_focus_seq = rec.focus_seq
        else:
            self._last_agent_focus_sid = session_id
            self._last_agent_focus_seq = rec.focus_seq
        # Hard-bind first session in single-user production mode even when OO_M0_LOCKED_ACTOR was not explicitly configured
        if (
            self.switcher_mode == "production"
            and not self.allow_multi_user_sessions
            and self.locked_actor is None
            and self._production_bound_lock is None
        ):
            self._production_bound_lock = {
                "runtime_module": rt_module,
                "role": init_cfg["role"],
                "actor_id": init_cfg["actor_id"],
                "surface": init_cfg["surface"],
                "mode": init_cfg["mode"],
                "rls_tags": dict(init_cfg.get("rls_tags") or {}),
                "db_path": str(live_db_path) if mode == "live" else None,
                "factory": resolved["factory"],
                "unmasked": bool(init_cfg.get("unmasked", False)),
            }
        if summary.get("world_uri") and not init_cfg.get("world_uri"):
            init_cfg["world_uri"] = str(summary["world_uri"])
        if mode == "live" and self.switcher_mode != "production" and self.locked_actor is None:
            try:
                self.society.register_observed_world(
                    world_uri=str(init_cfg.get("world_uri") or ""),
                    ontology_name=ontology_name,
                    display_name=str(init_cfg.get("display_name") or ontology_lbl or ontology_name),
                    runtime_module=rt_module,
                    db_path=str(live_db_path),
                    default_role=str(init_cfg.get("role") or ""),
                    default_actor_id=str(init_cfg.get("actor_id") or ""),
                )
            except Exception:
                pass
        self._persist_session(rec)
        self._evict_lru_workers(keep_sid=session_id)
        return {
            "session_id": session_id,
            "world_id": world_id,
            "focus_seq": rec.focus_seq,
            "switcher_mode": self.switcher_mode,
            **summary,
        }

    def list_sessions(self, *, include_host_paths: bool = False) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        seen_sids: set[str] = set()
        seen_identities: set[tuple[str, str, str, str, str, str, str]] = set()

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
            rls_dict = {str(k): str(v) for k, v in dict(cfg.get("rls_tags") or {}).items() if v is not None and str(v) != ""}
            ident_key = (
                onto or str(cfg.get("runtime_module") or ""),
                eff_wid,
                str(cfg.get("surface") or "role"),
                str(cfg.get("role") or ""),
                str(cfg.get("actor_id") or ""),
                str(cfg.get("db_url") or ""),
                self._norm_rls_key(rls_dict),
            )
            if ident_key in seen_identities:
                return
            seen_sids.add(sid)
            seen_identities.add(ident_key)
            entry: dict[str, Any] = {
                "session_id": sid,
                "ontology": onto,
                "ontology_label": onto_lbl,
                "role": cfg.get("role", ""),
                "role_label": rlbl,
                "surface": cfg.get("surface", "role"),
                "actor_id": cfg.get("actor_id", ""),
                "actor_type": str(cfg.get("actor_type") or "human"),
                "external_identity": str(cfg.get("external_identity") or ""),
                "display_name": disp,
                "rls_tags": rls_dict,
                "mode": mode_val,
                "world_id": eff_wid,
                "world_uri": str(cfg.get("world_uri") or ""),
                "instance_id": str(cfg.get("instance_id") or ""),
                "instance_label": str(cfg.get("display_name") or ""),
            }
            if include_host_paths:
                entry["runtime_module"] = str(cfg.get("runtime_module") or "")
                entry["db_path"] = str(cfg.get("db_path") or "")
            out.append(entry)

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
                _append_entry(sid, str(entry.get("ontology") or ""), str(entry.get("ontology_label") or ""), cfg, str(entry.get("display_name") or ""), str(entry.get("role_label") or ""), str(entry.get("world_id") or cfg.get("world_id") or ""))
        return out

    def get_identity_directory(self, session_id: str | None = None, *, world_id: str | None = None) -> dict[str, Any]:
        """Return switcher policy, tenant-scoped sessions/worlds, and (in directory mode) lightweight ActorDirectory roster."""
        all_sessions = self.list_sessions(include_host_paths=True)
        active_sid = session_id or self._last_focused_session_id or (all_sessions[0]["session_id"] if all_sessions else None)
        if not active_sid:
            return {
                "switcher_mode": self.switcher_mode,
                "active_session_id": None,
                "sessions": [],
                "roster": None,
            }
        caller_rec = self._get_session(active_sid)
        caller_cfg = caller_rec.init_cfg
        caller_surface = str(caller_cfg.get("surface") or "role")
        if caller_surface != "role":
            raise PermissionDeniedError(
                f"identity_directory is only permitted for internal role sessions (forbidden for surface={caller_surface!r})",
                code="IDENTITY_DIRECTORY_FORBIDDEN",
            )
        caller_role = str(caller_cfg.get("role") or "")
        caller_aid = str(caller_cfg.get("actor_id") or "")
        caller_rls = {str(k): str(v) for k, v in dict(caller_cfg.get("rls_tags") or {}).items() if v is not None and str(v) != ""}
        caller_rt_mod = str(caller_cfg.get("runtime_module") or "")
        caller_db_path = str(caller_cfg.get("db_path") or "")
        caller_ext_id = str(caller_cfg.get("external_identity") or "")
        is_admin = bool(self.allow_admin and caller_role == "admin")
        caller_actor = Actor(actor_id=caller_aid, role=caller_role, rls_tags=caller_rls, unmasked=False)

        def _strip_paths(sess: Mapping[str, Any]) -> dict[str, Any]:
            d = dict(sess)
            d.pop("runtime_module", None)
            d.pop("db_path", None)
            return d

        # Strict production lock: expose ONLY caller's own session, zero directory enumeration
        if self.switcher_mode == "production" or self.locked_actor is not None or self._production_bound_lock is not None:
            own_sessions = [_strip_paths(s) for s in all_sessions if s["session_id"] == active_sid]
            return {
                "switcher_mode": "production",
                "active_session_id": active_sid,
                "sessions": own_sessions,
                "linked_identities": [],
                "roster": None,
                "allow_admin_switch": False,
                "admin_identity": None,
            }

        visible_raw: list[dict[str, Any]] = []
        for s in all_sessions:
            if is_admin:
                visible_raw.append(s)
                continue
            same_rt = bool(caller_rt_mod and str(s.get("runtime_module") or "") == caller_rt_mod)
            s_db = str(s.get("db_path") or "")
            same_world_mod = same_rt and (not caller_db_path or not s_db or s_db == caller_db_path)
            s_rls = {str(k): str(v) for k, v in dict(s.get("rls_tags") or {}).items() if v is not None and str(v) != ""}
            s_ext = str(s.get("external_identity") or "")
            if same_world_mod:
                # Within the same ontology/world, enforce strict multi-tenant RLS isolation
                if s_rls and not rls_scope_matches(caller_actor, s_rls):
                    continue
                visible_raw.append(s)
            else:
                # Cross-world fractal visibility in directory mode:
                # 1. Always expose sessions in peer worlds bound to the EXACT same sovereign external_identity
                # 2. If caller has no tenant RLS lock (e.g. manager/steward), expose peer world sessions without tenant lock
                if caller_ext_id and s_ext and s_ext == caller_ext_id:
                    visible_raw.append(s)
                elif not caller_rls and not s_rls:
                    visible_raw.append(s)

        linked_identities = [
            _strip_paths(s)
            for s in visible_raw
            if caller_ext_id
            and str(s.get("external_identity") or "") == caller_ext_id
            and s["session_id"] != active_sid
        ]
        # Lazy cross-world discovery: surface active actors bound to the EXACT same external_identity
        # in peer worlds mounted in this workbench even before a session has been opened for them!
        if caller_ext_id and self.switcher_mode == "directory":
            existing_link_keys = {
                (str(s.get("ontology") or ""), str(s.get("role") or ""), str(s.get("actor_id") or ""))
                for s in visible_raw
                if str(s.get("external_identity") or "") == caller_ext_id
            }
            seen_peer_worlds: set[tuple[str, str, str]] = set()
            caller_mode = str(caller_rec.init_cfg.get("mode") or "live")
            for p_rec in list(self._sessions.values()):
                if p_rec.session_id == active_sid:
                    continue
                p_mode = str(p_rec.init_cfg.get("mode") or "live")
                if p_mode != caller_mode:
                    continue
                p_rt = str(p_rec.init_cfg.get("runtime_module") or "")
                p_db = str(p_rec.init_cfg.get("db_url") or "")
                if p_rt == caller_rt_mod and p_db == str(caller_rec.init_cfg.get("db_url") or ""):
                    continue
                wkey = (p_rt, p_db, p_rec.world_id)
                if wkey in seen_peer_worlds:
                    continue
                seen_peer_worlds.add(wkey)
                try:
                    res_m = self._rpc(p_rec.proc, p_rec.read_buf, "find_linked_actors", {"external_identity": caller_ext_id})
                    matches = res_m.get("items") or []
                except Exception:
                    matches = []
                for m in matches or ():
                    lk = (str(m.get("ontology") or ""), str(m.get("role") or ""), str(m.get("actor_id") or ""))
                    if lk in existing_link_keys:
                        continue
                    existing_link_keys.add(lk)
                    linked_identities.append(
                        {
                            "session_id": "",
                            "peer_session_id": p_rec.session_id,
                            "is_lazy": True,
                            "ontology": m.get("ontology") or p_rec.ontology,
                            "ontology_label": m.get("ontology_label") or p_rec.ontology_label,
                            "mode": p_mode,
                            "world_id": p_rec.world_id,
                            "surface": m.get("surface") or "role",
                            "role": m.get("role") or "",
                            "role_label": m.get("role_label") or "",
                            "actor_id": m.get("actor_id") or "",
                            "display_name": m.get("display_name") or "",
                            "actor_type": m.get("actor_type") or "human",
                            "external_identity": caller_ext_id,
                            "is_federated": True,
                            "rls_tags": dict(m.get("rls_tags") or {}),
                        }
                    )

        # Pick target worker session for roster query (supports switching world dropdown to fetch target world's roster)
        roster_rec = caller_rec
        if world_id and world_id != caller_rec.world_id:
            target_meta = next(
                (s for s in visible_raw if s.get("world_id") == world_id and s.get("surface") == "role"),
                None,
            ) or next((s for s in visible_raw if s.get("world_id") == world_id), None)
            if target_meta is not None:
                try:
                    roster_rec = self._get_session(target_meta["session_id"])
                except Exception:
                    roster_rec = caller_rec

        roster: dict[str, Any] | None = None
        try:
            roster = self._rpc(
                roster_rec.proc,
                roster_rec.read_buf,
                "identity_roster",
                {
                    "world_id": roster_rec.world_id,
                    "viewer_actor_id": caller_aid,
                    "viewer_role": caller_role,
                    "viewer_rls_tags": caller_rls,
                    "allow_admin": is_admin,
                },
            )
        except Exception:
            roster = None

        allow_admin_switch = bool(
            self.allow_admin
            and self.switcher_mode != "production"
            and self.locked_actor is None
            and self._production_bound_lock is None
        )
        admin_identity = (
            {
                "role": "admin",
                "role_label": "系统管理员",
                "actor_id": "admin:workbench",
                "display_name": "系统管理员（槽位与租约管理）",
                "surface": "role",
                "actor_type": "human",
                "rls_tags": {},
            }
            if allow_admin_switch
            else None
        )

        return {
            "switcher_mode": self.switcher_mode,
            "active_session_id": active_sid,
            "sessions": [_strip_paths(s) for s in visible_raw],
            "linked_identities": linked_identities,
            "roster": roster,
            "allow_admin_switch": allow_admin_switch,
            "admin_identity": admin_identity,
        }

    def _record_focus(self, rec: _SessionRecord, card: dict[str, Any], *, from_ui: bool = False) -> int:
        self._focus_seq += 1
        rec.last_card = card
        rm = _extract_role_dashboard_meta(card)
        if rm is not None:
            rec.last_role_meta = rm
        rec.focus_seq = self._focus_seq
        rec.focus_card_id = str(card.get("card_id") or "")
        self._last_focused_session_id = rec.session_id
        if from_ui:
            self._last_ui_focus_sid = rec.session_id
            self._last_ui_focus_seq = rec.focus_seq
        else:
            self._last_agent_focus_sid = rec.session_id
            self._last_agent_focus_seq = rec.focus_seq
        return rec.focus_seq

    def call(
        self,
        session_id: str,
        cmd: str,
        args: Mapping[str, Any],
        *,
        ui_initiated: bool = False,
    ) -> dict[str, Any]:
        with self._mgr_lock:
            rec = self._get_session(session_id)
        with rec.io_lock:
            try:
                result = self._rpc(rec.proc, rec.read_buf, cmd, args)
            except OpenOntologyError as exc:
                err_card = getattr(exc, "_oo_card", None)
                if isinstance(err_card, dict):
                    with self._mgr_lock:
                        seq = self._record_focus(rec, err_card, from_ui=ui_initiated)
                    setattr(exc, "_oo_focus_seq", seq)
                raise
            if isinstance(result, dict) and isinstance(result.get("card"), dict):
                with self._mgr_lock:
                    result["focus_seq"] = self._record_focus(rec, result["card"], from_ui=ui_initiated)
                if (
                    cmd in ("invoke_action", "work_items")
                    and rec.init_cfg.get("surface", "role") == "role"
                    and result["card"].get("card_type") != "role"
                ):
                    try:
                        hb = self._rpc(rec.proc, rec.read_buf, "get_role_handbook", {})
                        rm = _extract_role_dashboard_meta(hb.get("card") if isinstance(hb, dict) else None)
                        if rm is not None:
                            rec.last_role_meta = rm
                            result["role_dashboard_meta"] = rm
                    except Exception:
                        pass
                elif (
                    cmd == "query_objects"
                    and rec.last_role_meta is not None
                    and result["card"].get("card_type") != "role"
                ):
                    result["role_dashboard_meta"] = rec.last_role_meta
            elif (
                isinstance(result, dict)
                and cmd == "world_ops"
                and args.get("op") == "import_tabular"
                and result.get("committed")
                and rec.init_cfg.get("surface", "role") == "role"
            ):
                try:
                    hb = self._rpc(rec.proc, rec.read_buf, "get_role_handbook", {})
                    rm = _extract_role_dashboard_meta(hb.get("card") if isinstance(hb, dict) else None)
                    if rm is not None:
                        rec.last_role_meta = rm
                        result["role_dashboard_meta"] = rm
                except Exception:
                    pass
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
            self._record_focus(rec, summary["card"], from_ui=False)
        self._persist_session(rec)
        return {"session_id": session_id, "reloaded": True, "focus_seq": rec.focus_seq, **summary}

    def reset_sandbox_session(self, session_id: str, *, ui_initiated: bool = False) -> dict[str, Any]:
        """Reset a sandbox world's SQLite snapshot back to the clean live baseline (sandbox-only)."""
        rec = self._get_session(session_id)
        if rec.init_cfg.get("mode") != "sandbox" or rec.sandbox_dir is None:
            raise GovernanceViolationError(
                "仅沙盘演练模式支持一键重置，正式库数据受保护禁止重置",
                code="RESET_SANDBOX_FORBIDDEN_IN_LIVE",
            )
        sb_dir = rec.sandbox_dir.resolve()
        # Find all live sessions sharing this sandbox_dir (e.g. Role sandbox + Mailbox sandbox peers)
        peer_recs = [
            r for r in self._sessions.values()
            if r.sandbox_dir is not None and r.sandbox_dir.resolve() == sb_dir
        ]
        if rec not in peer_recs:
            peer_recs.append(rec)

        # Terminate all workers attached to this sandbox_dir to release SQLite locks cleanly
        for r in peer_recs:
            self._terminate_proc(r.proc)

        # Wipe dirty sandbox DB files (including multi-world paired DBs & relay) and re-snapshot cleanly under quiesce lock
        sb_dir.mkdir(parents=True, exist_ok=True)
        for pattern in ("brain*.sqlite3*", "adapters.sqlite3*", "relay.sqlite3*"):
            for fp in sb_dir.glob(pattern):
                try:
                    fp.unlink()
                except OSError:
                    pass

        copied_targets: set[Path] = set()
        relay_src = next((str(r.init_cfg.get("sandbox_source_relay") or "") for r in peer_recs if r.init_cfg.get("sandbox_source_relay")), "")
        extra_pairs: list[tuple[Path, Path]] = []
        for r in peer_recs:
            s_db = str(r.init_cfg.get("sandbox_source_db") or "")
            t_db = Path(str(r.init_cfg.get("sandbox_target_db") or (sb_dir / "brain.sqlite3"))).resolve()
            if not s_db:
                rt_mod = str(r.init_cfg.get("runtime_module") or "")
                if rt_mod:
                    s_db = str(_default_data_dir(rt_mod, society=self.society).resolve() / "brain.sqlite3")
            if s_db and Path(s_db).exists() and t_db not in copied_targets:
                copied_targets.add(t_db)
                extra_pairs.append((Path(s_db), t_db))
            s_ad_dir = str(r.init_cfg.get("sandbox_source_adapter_dir") or "")
            if s_ad_dir:
                ad_src = Path(s_ad_dir) / "adapters.sqlite3"
                ad_dst = (sb_dir / "adapters.sqlite3").resolve()
                if ad_src.exists() and ad_dst not in copied_targets:
                    copied_targets.add(ad_dst)
                    extra_pairs.append((ad_src, ad_dst))
        if relay_src and Path(relay_src).exists():
            from ..runtime.relay import SQLiteFederationRelay
            SQLiteFederationRelay(relay_src).clone_to(sb_dir / "relay.sqlite3", extra_sqlite_pairs=extra_pairs)
        else:
            for sp, dp in extra_pairs:
                _sqlite_online_copy(sp, dp)

        # Respawn calling session first (so seed/bootstrap runs once), then respawn sibling peers
        ordered_peers = [rec] + [r for r in peer_recs if r.session_id != rec.session_id]
        caller_summary: dict[str, Any] = {}
        for r in ordered_peers:
            new_proc, new_buf, summary = self._spawn_worker(r.init_cfg, r.project_root)
            r.proc = new_proc
            r.read_buf = new_buf
            if isinstance(summary.get("card"), dict):
                self._record_focus(r, summary["card"], from_ui=ui_initiated if r.session_id == rec.session_id else True)
            self._persist_session(r)
            if r.session_id == rec.session_id:
                caller_summary = summary

        # Refresh caller home card cleanly
        card = caller_summary.get("card") if isinstance(caller_summary, dict) else rec.last_card
        try:
            is_mb = rec.init_cfg.get("surface") == "mailbox"
            fresh = (
                self.call(session_id, "work_items", {"op": "inbox"}, ui_initiated=ui_initiated)
                if is_mb
                else self.call(session_id, "get_role_handbook", {}, ui_initiated=ui_initiated)
            )
            if isinstance(fresh, dict) and isinstance(fresh.get("card"), dict):
                card = fresh["card"]
        except Exception:
            pass

        out: dict[str, Any] = {
            "session_id": session_id,
            "reset": True,
            "mode": "sandbox",
            "world_id": rec.world_id,
            "peers_reset": len(ordered_peers),
            "focus_seq": rec.focus_seq,
            "sessions": self.list_sessions(),
        }
        if isinstance(card, dict):
            out["card"] = card
        return out

    def _sandbox_dir_in_use(self, sb_path: Path) -> bool:
        target = sb_path.resolve()
        for r in self._sessions.values():
            if r.sandbox_dir is not None and r.sandbox_dir.resolve() == target:
                return True
        for ev in self._evicted.values():
            raw = ev.get("sandbox_dir")
            if raw and Path(str(raw)).resolve() == target:
                return True
        if self._store_path is not None:
            for entry in self._load_persisted_store().values():
                raw = entry.get("sandbox_dir")
                if raw and Path(str(raw)).resolve() == target:
                    return True
        return False

    def _require_society_allowed(self) -> None:
        if self.switcher_mode == "production" or self.locked_actor is not None or self._production_bound_lock is not None:
            raise PermissionDeniedError(
                "生产锁定模式下禁止访问虚拟社会管理或实例化新世界",
                code="SOCIETY_OPS_FORBIDDEN_IN_PRODUCTION",
            )

    def society_overview(self) -> dict[str, Any]:
        self._require_society_allowed()
        return {
            "society": self.society.overview(include_paths=False),
            "sessions": self.list_sessions(),
            "switcher_mode": self.switcher_mode,
        }

    def list_ontology_registry(self, *, query: str = "", category: str | None = None) -> dict[str, Any]:
        self._require_society_allowed()
        entries = self.society.registry().list_entries(query=query, category=category)
        items = []
        for e in entries:
            d = e.model_dump(mode="json")
            d.pop("module_path", None)
            d.pop("runtime_module", None)
            items.append(d)
        return {"count": len(items), "entries": items}

    def instantiate_world(
        self,
        *,
        ontology_ids: list[str],
        instance_id: str = "",
        display_name: str = "",
        category: str = "",
    ) -> dict[str, Any]:
        self._require_society_allowed()
        rec = self.society.instantiate_world(
            ontology_ids=ontology_ids,
            instance_id=instance_id,
            display_name=display_name,
            category=category,
        )
        world_pub = rec.model_dump(mode="json")
        world_pub.pop("runtime_module", None)
        world_pub.pop("db_path", None)
        return {
            "world": world_pub,
            "society": self.society.overview(include_paths=False),
            "sessions": self.list_sessions(),
        }

    def delete_society_world(
        self,
        *,
        instance_id: str,
        reason: str = "",
    ) -> dict[str, Any]:
        """Close all live sessions/workers attached to ``instance_id`` and permanently delete the society world."""
        self._require_society_allowed()
        clean_id = str(instance_id or "").strip()
        if not clean_id:
            raise NotFoundError("instance_id 不能为空", code="SOCIETY_WORLD_NOT_FOUND")
        rec = self.society.get_world(clean_id)
        if rec is None:
            raise NotFoundError(
                f"虚拟社会中不存在编号为 {clean_id!r} 的世界实例",
                code="SOCIETY_WORLD_NOT_FOUND",
            )
        target_db = ""
        if rec.db_path and ":memory:" not in rec.db_path:
            raw_db = rec.db_path[len("sqlite:///") :] if rec.db_path.startswith("sqlite:///") else rec.db_path
            try:
                target_db = str(Path(raw_db).expanduser().resolve())
            except Exception:
                target_db = raw_db
        target_world_dir = (self.society.worlds_dir / rec.instance_id).resolve()

        def _path_matches_target(raw_p: str) -> bool:
            if not raw_p or ":memory:" in raw_p:
                return False
            c_p = raw_p[len("sqlite:///") :] if raw_p.startswith("sqlite:///") else raw_p
            try:
                resolved = Path(c_p).expanduser().resolve()
            except Exception:
                return bool(target_db and c_p == target_db)
            if target_db and str(resolved) == target_db:
                return True
            try:
                return resolved.is_relative_to(target_world_dir)
            except Exception:
                return False

        # 1. Close every active M0 worker session bound to this world before touching disk
        closed_sessions: list[str] = []
        for sid, srec in list(self._sessions.items()):
            cfg = srec.init_cfg
            if (
                str(cfg.get("instance_id") or "") == rec.instance_id
                or str(cfg.get("world_uri") or "") == rec.world_uri
                or srec.world_id == f"live:{rec.instance_id}"
                or _path_matches_target(str(cfg.get("db_path") or ""))
                or _path_matches_target(str(cfg.get("db_url") or ""))
            ):
                self.close_session(sid)
                closed_sessions.append(sid)

        # 2. Terminate any counter-chat public workers pointing at this world's DB
        for wkey in list(self._counter_workers.keys()):
            db_part = wkey.split("::", 1)[1] if "::" in wkey else ""
            if _path_matches_target(db_part):
                pair = self._counter_workers.pop(wkey, None)
                if pair is not None:
                    self._terminate_proc(pair[0])

        # 3. Perform zero-gap CRL revocation + relay_worlds cleanup + safe directory deletion
        deleted = self.society.delete_world(
            rec.instance_id,
            reason=str(reason or "").strip() or "主动注销世界实例",
        )
        return {
            "deleted": deleted,
            "closed_sessions": closed_sessions,
            "society": self.society.overview(include_paths=False),
            "sessions": self.list_sessions(),
        }

    def _resolve_society_target(
        self,
        *,
        instance_id: str = "",
        world_uri: str = "",
    ) -> dict[str, Any]:
        eff_inst_id = str(instance_id or "").strip()
        eff_uri = str(world_uri or "").strip()
        rec = self.society.get_world(eff_inst_id) if eff_inst_id else None
        if rec is None and eff_uri:
            ov_paths = self.society.overview(include_paths=True)
            for w in ov_paths.get("enterprises", []) + ov_paths.get("institutions", []) + ov_paths.get("individual_hosts", []):
                if w.get("world_uri") == eff_uri and w.get("instance_id"):
                    rec = self.society.get_world(str(w["instance_id"]))
                    break

        if rec is not None:
            return {
                "runtime_module": rec.runtime_module,
                "db_path": rec.db_path,
                "host_instance_id": rec.instance_id,
                "host_world_uri": rec.world_uri,
                "host_display_name": rec.display_name,
                "target_world_uri": rec.world_uri,
                "target_display_name": rec.display_name,
                "target_subject_id": "",
                "default_role": rec.default_role,
                "default_actor_id": rec.default_actor_id,
                "public_roles": list(rec.public_roles),
                "is_pooled_subject": False,
            }

        rw = next(
            (w for w in self.society.relay.list_worlds() if eff_uri and w.get("world_uri") == eff_uri),
            None,
        )
        if rw is None:
            raise NotFoundError(
                f"虚拟社会中未找到世界实例（instance_id={instance_id!r}, world_uri={world_uri!r}）",
                code="SOCIETY_WORLD_NOT_FOUND",
            )
        rt_mod = str(rw.get("runtime_module") or "")
        raw_db = str(rw.get("db_path") or "")
        db_p = raw_db[len("sqlite:///") :] if raw_db.startswith("sqlite:///") else raw_db
        prov = rw.get("provides") if isinstance(rw.get("provides"), dict) else {}
        is_pooled_subject = isinstance(prov.get("public_profile"), dict)
        host_uri = str(rw.get("world_uri") or "")
        host_inst_id = str(rw.get("instance_id") or "")
        host_disp = str(rw.get("display_name") or host_inst_id)
        target_subj = ""
        if is_pooled_subject:
            target_subj = str(rw.get("instance_id") or "")
            host_rec = None
            if db_p and ":memory:" not in db_p:
                canon_db = str(Path(db_p).expanduser().resolve())
                mf_worlds = self.society._load_manifest().get("worlds") or {}
                for raw_w in mf_worlds.values():
                    if isinstance(raw_w, dict) and raw_w.get("db_path"):
                        try:
                            if str(Path(str(raw_w["db_path"])).expanduser().resolve()) == canon_db:
                                host_rec = self.society.get_world(str(raw_w["instance_id"]))
                                break
                        except Exception:
                            pass
            if host_rec is not None:
                host_uri = host_rec.world_uri
                host_inst_id = host_rec.instance_id
                host_disp = host_rec.display_name
            else:
                host_uri = ""
                host_inst_id = ""
                host_disp = ""
        def_role = ""
        if prov.get("subject_role"):
            def_role = str(prov["subject_role"])
        elif isinstance(prov.get("roles"), list) and prov["roles"]:
            def_role = str(prov["roles"][0])
        return {
            "runtime_module": rt_mod,
            "db_path": db_p,
            "host_instance_id": host_inst_id,
            "host_world_uri": host_uri,
            "host_display_name": host_disp,
            "target_world_uri": str(rw.get("world_uri") or ""),
            "target_display_name": str(rw.get("display_name") or host_disp or rw.get("world_uri") or ""),
            "target_subject_id": target_subj,
            "default_role": def_role,
            "default_actor_id": str(prov.get("subject_actor_id") or ""),
            "public_roles": [p for p in (prov.get("public_roles") or ()) if isinstance(p, dict) and p.get("name")],
            "is_pooled_subject": is_pooled_subject,
        }

    def open_society_world(
        self,
        *,
        instance_id: str = "",
        world_uri: str = "",
        role: str | None = None,
        actor_id: str | None = None,
        surface: Literal["role", "public"] | None = None,
        ui_initiated: bool = False,
    ) -> dict[str, Any]:
        self._require_society_allowed()
        target = self._resolve_society_target(instance_id=instance_id, world_uri=world_uri)
        rt_mod = str(target["runtime_module"] or "")
        if not rt_mod:
            raise GovernanceViolationError("该世界实例未关联可执行运行态模块", code="SOCIETY_WORLD_NO_RUNTIME")
        db_p = str(target["db_path"] or "")
        if surface == "public":
            eff_surface: Literal["role", "public", "mailbox"] = "public"
            eff_role = str(role or "").strip() or None
            eff_actor = str(actor_id or "").strip() or None
        else:
            eff_role = str(role or "").strip() or str(target["default_role"] or "")
            eff_actor = str(actor_id or "").strip() or None
            if not eff_actor and target["default_actor_id"] and eff_role == target["default_role"]:
                eff_actor = str(target["default_actor_id"])
            eff_surface = "role" if eff_role else "public"
        opened = self.open_session(
            OpenSessionParams(
                runtime_module=rt_mod,
                db_path=db_p or None,
                role=eff_role or None,
                surface=eff_surface,
                actor_id=eff_actor,
                mode="live",
                instance_id=str(target["host_instance_id"] or "") or None,
                display_name=str(target["host_display_name"] or "") or None,
                world_uri=str(target["host_world_uri"] or "") or None,
                emit_cards=True,
                ui_initiated=ui_initiated,
            )
        )
        if eff_surface == "public":
            opened["sessions"] = [s for s in self.list_sessions() if s.get("session_id") == opened.get("session_id")]
            opened["society"] = None
        else:
            opened["sessions"] = self.list_sessions()
            opened["society"] = self.society.overview(include_paths=False)
        return opened

    def handle_society_counter_op(
        self,
        *,
        op: str,
        instance_id: str = "",
        world_uri: str = "",
        public_role: str | None = None,
        thread_id: str | None = None,
        message: str | None = None,
        caller_world_uri: str | None = None,
        caller_display_name: str | None = None,
    ) -> dict[str, Any]:
        """Route a Virtual-Society counter/private chat call to an isolated public-surface worker (zero session tab clutter)."""
        self._require_society_allowed()
        if op not in ("counter_open_thread", "counter_send_message", "counter_list_threads"):
            raise PermissionDeniedError(
                f"虚拟社会外部访客入口禁止执行柜台内部操作 {op!r}",
                code="COUNTER_STAFF_FORBIDDEN",
            )
        target = self._resolve_society_target(instance_id=instance_id, world_uri=world_uri)
        rt_mod = str(target["runtime_module"] or "")
        if not rt_mod:
            raise GovernanceViolationError("该世界实例未关联可执行运行态模块", code="SOCIETY_WORLD_NO_RUNTIME")
        db_p = str(target["db_path"] or "")
        canon_db = str(Path(db_p).expanduser().resolve()) if (db_p and ":memory:" not in db_p) else db_p
        wkey = f"{rt_mod}::{canon_db}"
        pair = self._counter_workers.get(wkey)
        if pair is None or pair[0].poll() is not None:
            if pair is not None:
                self._terminate_proc(pair[0])
            src_path = _resolve_runtime_source_path(rt_mod)
            proj_root = infer_project_root(src_path) if src_path is not None else None
            adapter_dir = str(Path(canon_db).parent) if (canon_db and ":memory:" not in canon_db) else ""
            init_cfg: dict[str, Any] = {
                "session_id": f"counter_{uuid.uuid4().hex[:8]}",
                "runtime_module": rt_mod,
                "surface": "public",
                "role": "__public__",
                "actor_id": "ext:society_visitor",
                "rls_tags": {},
                "mode": "live",
                "world_id": f"live:{target['host_instance_id']}" if target["host_instance_id"] else "live",
                "db_url": f"sqlite:///{canon_db}" if (canon_db and not canon_db.startswith("sqlite:")) else (canon_db or "sqlite:///:memory:"),
                "db_path": canon_db,
                "adapter_state_dir": adapter_dir,
                "instance_id": str(target["host_instance_id"] or ""),
                "display_name": str(target["host_display_name"] or ""),
                "world_uri": str(target["host_world_uri"] or ""),
                "emit_cards": False,
                "allow_admin": False,
            }
            proc, read_buf, _summary = self._spawn_worker(init_cfg, proj_root)
            self._counter_workers[wkey] = (proc, read_buf)
            pair = (proc, read_buf)
        payload: dict[str, Any] = {
            "op": op,
            "target_world_uri": str(target["target_world_uri"] or ""),
            "target_display_name": str(target["target_display_name"] or ""),
            "target_subject_id": str(target["target_subject_id"] or ""),
        }
        for k, v in (
            ("public_role", public_role),
            ("thread_id", thread_id),
            ("message", message),
            ("caller_world_uri", caller_world_uri),
            ("caller_display_name", caller_display_name),
        ):
            if v is not None:
                payload[k] = v
        return self._rpc(pair[0], pair[1], "world_ops", payload)

    def handle_society_counter_set_mode(
        self,
        *,
        instance_id: str = "",
        world_uri: str = "",
        public_role: str | None = None,
        thread_id: str | None = None,
        handler_mode: str | None = None,
    ) -> dict[str, Any]:
        """Switch a target world's counter handler_mode (ai <-> human) from the Virtual Society Console.

        Strictly blocked in production/locked mode (`_require_society_allowed`) and never exposed to
        public/mailbox session callers.
        """
        self._require_society_allowed()
        target = self._resolve_society_target(instance_id=instance_id, world_uri=world_uri)
        rt_mod = str(target["runtime_module"] or "")
        if not rt_mod:
            raise GovernanceViolationError("该世界实例未关联可执行运行态模块", code="SOCIETY_WORLD_NO_RUNTIME")
        db_p = str(target["db_path"] or "")
        canon_db = str(Path(db_p).expanduser().resolve()) if (db_p and ":memory:" not in db_p) else db_p
        wkey = f"{rt_mod}::{canon_db}"
        pair = self._counter_workers.get(wkey)
        if pair is None or pair[0].poll() is not None:
            if pair is not None:
                self._terminate_proc(pair[0])
            src_path = _resolve_runtime_source_path(rt_mod)
            proj_root = infer_project_root(src_path) if src_path is not None else None
            adapter_dir = str(Path(canon_db).parent) if (canon_db and ":memory:" not in canon_db) else ""
            init_cfg: dict[str, Any] = {
                "session_id": f"counter_{uuid.uuid4().hex[:8]}",
                "runtime_module": rt_mod,
                "surface": "public",
                "role": "__public__",
                "actor_id": "ext:society_visitor",
                "rls_tags": {},
                "mode": "live",
                "world_id": f"live:{target['host_instance_id']}" if target["host_instance_id"] else "live",
                "db_url": f"sqlite:///{canon_db}" if (canon_db and not canon_db.startswith("sqlite:")) else (canon_db or "sqlite:///:memory:"),
                "db_path": canon_db,
                "adapter_state_dir": adapter_dir,
                "instance_id": str(target["host_instance_id"] or ""),
                "display_name": str(target["host_display_name"] or ""),
                "world_uri": str(target["host_world_uri"] or ""),
                "emit_cards": False,
                "allow_admin": False,
            }
            proc, read_buf, _summary = self._spawn_worker(init_cfg, proj_root)
            self._counter_workers[wkey] = (proc, read_buf)
            pair = (proc, read_buf)
        payload: dict[str, Any] = {
            "op": "counter_set_mode",
            "target_world_uri": str(target["target_world_uri"] or ""),
            "target_display_name": str(target["target_display_name"] or ""),
            "target_subject_id": str(target["target_subject_id"] or ""),
            "_society_console_admin": True,
        }
        if public_role is not None:
            payload["public_role"] = public_role
        if thread_id is not None:
            payload["thread_id"] = thread_id
        if handler_mode is not None:
            payload["handler_mode"] = handler_mode
        return self._rpc(pair[0], pair[1], "world_ops", payload)

    def dispatch_pending_outbox(self, *, limit: int = 200) -> list[dict[str, Any]]:
        """Sweep pending/failed/expired-lease outbox rows using an active live worker (non-blocking)."""
        with self._mgr_lock:
            candidates = [
                r
                for r in self._sessions.values()
                if r.init_cfg.get("mode", "live") == "live" and r.proc.poll() is None
            ]
        for rec in candidates:
            if not rec.io_lock.acquire(blocking=False):
                continue
            try:
                res = self._rpc(rec.proc, rec.read_buf, "dispatch_pending_outbox", {"limit": int(limit)})
                return list(res.get("dispatched") or [])
            except Exception:
                return []
            finally:
                rec.io_lock.release()
        return []

    def close_session(self, session_id: str) -> dict[str, Any]:
        rec = self._sessions.pop(session_id, None)
        ev = self._evicted.pop(session_id, None)
        persisted = self._unpersist_session(session_id)
        if rec is None and ev is None and persisted is None:
            raise NotFoundError(f"Unknown or already closed M0 session_id {session_id!r}", code="SESSION_NOT_FOUND")
        sb_candidate: Path | None = None
        if rec is not None:
            self._terminate_proc(rec.proc)
            sb_candidate = rec.sandbox_dir
        elif ev is not None and ev.get("sandbox_dir"):
            sb_candidate = Path(str(ev["sandbox_dir"]))
        elif persisted is not None and persisted.get("sandbox_dir"):
            sb_candidate = Path(str(persisted["sandbox_dir"]))
        if sb_candidate is not None and sb_candidate.exists() and not self._sandbox_dir_in_use(sb_candidate):
            shutil.rmtree(sb_candidate, ignore_errors=True)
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
        for wkey in list(self._counter_workers.keys()):
            pair = self._counter_workers.pop(wkey, None)
            if pair is not None:
                try:
                    self._terminate_proc(pair[0])
                except Exception:
                    pass

    def close_all(self) -> None:
        for sid in list(self._sessions.keys()) + list(self._evicted.keys()):
            try:
                self.close_session(sid)
            except Exception:
                pass
        for wkey in list(self._counter_workers.keys()):
            pair = self._counter_workers.pop(wkey, None)
            if pair is not None:
                try:
                    self._terminate_proc(pair[0])
                except Exception:
                    pass


def create_m0_mcp_server(
    *,
    allow_admin: bool = False,
    locked_actor: Mapping[str, Any] | None = None,
    timeout_seconds: float = 120.0,
    session_store_path: Path | str | None = None,
    society_dir: Path | str | None = None,
    workspace_root: Path | str | None = None,
    switcher_mode: str | None = None,
    max_live_workers: int | None = None,
    worker_env: Mapping[str, str] | None = None,
    allow_multi_user_sessions: bool = False,
) -> MCPServer:
    """Create the headless M0 (OSDK) MCP server with per-session worker isolation & MCP Apps UI."""
    mgr = M0SessionManager(
        allow_admin=allow_admin,
        locked_actor=locked_actor,
        timeout_seconds=timeout_seconds,
        session_store_path=session_store_path,
        society_dir=society_dir,
        workspace_root=workspace_root,
        switcher_mode=switcher_mode,
        max_live_workers=max_live_workers,
        worker_env=worker_env,
        allow_multi_user_sessions=allow_multi_user_sessions,
    )
    srv = MCPServer("openontology-m0-mcp")
    # Attach manager reference for explicit deterministic cleanup in tests
    srv.session_manager = mgr  # type: ignore[attr-defined]

    def _open_session(**kwargs: Any) -> dict[str, Any]:
        return mgr.open_session(OpenSessionParams.model_validate(kwargs))

    def _get_role_handbook(session_id: str, ui_initiated: bool = False) -> dict[str, Any]:
        return mgr.call(session_id, "get_role_handbook", {}, ui_initiated=ui_initiated)

    def _query_objects(**kwargs: Any) -> dict[str, Any]:
        sid = str(kwargs.pop("session_id"))
        ui_flag = bool(kwargs.pop("ui_initiated", False))
        if "traverse" in kwargs and kwargs["traverse"]:
            kwargs["traverse"] = [
                t.model_dump(mode="json") if isinstance(t, BaseModel) else t for t in kwargs["traverse"]
            ]
        return mgr.call(sid, "query_objects", kwargs, ui_initiated=ui_flag)

    def _invoke_action(
        session_id: str,
        action: str,
        params: dict[str, Any],
        expected_params_hash: str | None = None,
        expected_diff_hash: str | None = None,
        form_only: bool = False,
        ui_initiated: bool = False,
    ) -> dict[str, Any]:
        del form_only
        payload: dict[str, Any] = {"action": action, "params": params}
        if expected_params_hash is not None:
            payload["expected_params_hash"] = expected_params_hash
        if expected_diff_hash is not None:
            payload["expected_diff_hash"] = expected_diff_hash
        return mgr.call(session_id, "invoke_action", payload, ui_initiated=ui_initiated)

    def _dry_run_action(
        session_id: str,
        action: str,
        params: dict[str, Any],
        expected_params_hash: str | None = None,
        expected_diff_hash: str | None = None,
        form_only: bool = False,
        ui_initiated: bool = False,
    ) -> dict[str, Any]:
        del expected_params_hash, expected_diff_hash
        return mgr.call(
            session_id,
            "dry_run_action",
            {"action": action, "params": params, "form_only": form_only},
            ui_initiated=ui_initiated,
        )

    def _work_items(**kwargs: Any) -> dict[str, Any]:
        sid = str(kwargs.pop("session_id"))
        ui_flag = bool(kwargs.pop("ui_initiated", False))
        return mgr.call(sid, "work_items", kwargs, ui_initiated=ui_flag)

    def _call_readonly_service(
        session_id: str,
        service: str,
        operation: str,
        params: dict[str, Any],
        form_only: bool = False,
        ui_initiated: bool = False,
    ) -> dict[str, Any]:
        return mgr.call(
            session_id,
            "call_readonly_service",
            {"service": service, "operation": operation, "params": params, "form_only": form_only},
            ui_initiated=ui_initiated,
        )

    def _world_ops(
        session_id: str = "",
        op: str = "ledger",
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
        world_id: str | None = None,
        binding_id: str | None = None,
        bound_world_uri: str | None = None,
        slot_kind: str | None = None,
        slot_name: str | None = None,
        role_name: str | None = None,
        a2a_endpoint: str | None = None,
        ttl_seconds: int | None = None,
        bound_kind: str | None = None,
        acceptance_mode: str | None = None,
        reason: str | None = None,
        ontology_ids: list[str] | None = None,
        instance_id: str | None = None,
        world_uri: str | None = None,
        category: str | None = None,
        query: str | None = None,
        role: str | None = None,
        surface: str | None = None,
        public_role: str | None = None,
        thread_id: str | None = None,
        message: str | None = None,
        caller_world_uri: str | None = None,
        caller_display_name: str | None = None,
        handler_mode: str | None = None,
        entity: str | None = None,
        format: str | None = None,
        where: dict[str, Any] | None = None,
        action: str | None = None,
        filename: str | None = None,
        content_base64: str | None = None,
        content_type: str | None = None,
        dry_run: bool = True,
        atomic: bool = True,
        column_map: dict[str, str] | None = None,
        attachment_id: str | None = None,
        pk: Any | None = None,
        doc_id_or_slug: str | None = None,
        doc_kind: str | None = None,
        case_id: str | None = None,
        outcome_kind: str | None = None,
        anchor_entity: str | None = None,
        tag: str | None = None,
        include_drafts: bool = False,
        include_superseded: bool = False,
        offset: int = 0,
        ui_initiated: bool = False,
    ) -> dict[str, Any]:
        if op in ("society_overview", "list_ontology_registry", "instantiate_world", "open_society_world", "delete_society_world"):
            if mgr.switcher_mode == "production" or mgr.locked_actor is not None or mgr._production_bound_lock is not None:
                raise PermissionDeniedError(
                    f"world_ops op={op!r} is forbidden in production/locked mode",
                    code="SOCIETY_OPS_FORBIDDEN_IN_PRODUCTION",
                )
            if session_id:
                try:
                    _caller_surf = str(mgr._get_session(session_id).init_cfg.get("surface") or "role")
                except Exception as exc:
                    raise PermissionDeniedError(
                        f"world_ops op={op!r} denied for invalid or inaccessible session_id",
                        code="SURFACE_PRIVILEGE_FORBIDDEN",
                    ) from exc
                if _caller_surf in ("public", "mailbox"):
                    raise PermissionDeniedError(
                        f"world_ops op={op!r} is forbidden from surface={_caller_surf!r}",
                        code="SURFACE_PRIVILEGE_FORBIDDEN",
                    )
        if op == "counter_set_mode" and session_id:
            try:
                _cs_surf = str(mgr._get_session(session_id).init_cfg.get("surface") or "role")
            except Exception as exc:
                raise PermissionDeniedError(
                    f"world_ops op={op!r} denied for invalid or inaccessible session_id",
                    code="SURFACE_PRIVILEGE_FORBIDDEN",
                ) from exc
            if _cs_surf in ("public", "mailbox"):
                raise PermissionDeniedError(
                    f"world_ops op={op!r} is forbidden from surface={_cs_surf!r}",
                    code="COUNTER_STAFF_FORBIDDEN",
                )
        if op == "society_overview":
            return mgr.society_overview()
        if op == "list_ontology_registry":
            return mgr.list_ontology_registry(query=str(query or ""), category=category)
        if op == "instantiate_world":
            return mgr.instantiate_world(
                ontology_ids=list(ontology_ids or ()),
                instance_id=str(instance_id or ""),
                display_name=str(display_name or ""),
                category=str(category or ""),
            )
        if op == "delete_society_world":
            return mgr.delete_society_world(
                instance_id=str(instance_id or ""),
                reason=str(reason or ""),
            )
        if op == "open_society_world":
            return mgr.open_society_world(
                instance_id=str(instance_id or ""),
                world_uri=str(world_uri or ""),
                role=role,
                actor_id=actor_id,
                surface=surface if surface in ("role", "public") else None,  # type: ignore[arg-type]
                ui_initiated=ui_initiated,
            )
        if op in ("counter_open_thread", "counter_send_message", "counter_list_threads") and (world_uri or instance_id):
            return mgr.handle_society_counter_op(
                op=op,
                instance_id=str(instance_id or ""),
                world_uri=str(world_uri or ""),
                public_role=public_role,
                thread_id=thread_id,
                message=message,
                caller_world_uri=caller_world_uri,
                caller_display_name=caller_display_name,
            )
        if op == "counter_set_mode" and not session_id and (world_uri or instance_id):
            return mgr.handle_society_counter_set_mode(
                instance_id=str(instance_id or ""),
                world_uri=str(world_uri or ""),
                public_role=public_role,
                thread_id=thread_id,
                handler_mode=handler_mode,
            )
        if not session_id:
            raise ValueError(f"world_ops op={op!r} requires 'session_id'")
        if op == "reset_sandbox":
            return mgr.reset_sandbox_session(session_id, ui_initiated=ui_initiated)
        if op in ("reload", "close"):
            try:
                _caller_rec = mgr._get_session(session_id)
                _caller_surf = str(_caller_rec.init_cfg.get("surface") or "role")
            except Exception:
                _caller_surf = "role"
            if _caller_surf in ("public", "mailbox"):
                raise PermissionDeniedError(
                    f"world_ops op={op!r} is forbidden from surface={_caller_surf!r}",
                    code="SURFACE_PRIVILEGE_FORBIDDEN",
                )
        if op == "reload":
            return mgr.reload_session(session_id)
        if op == "close":
            return mgr.close_session(session_id)
        if op == "identity_directory":
            return mgr.get_identity_directory(session_id, world_id=world_id)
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
            ("binding_id", binding_id),
            ("bound_world_uri", bound_world_uri),
            ("slot_kind", slot_kind),
            ("slot_name", slot_name),
            ("role_name", role_name),
            ("a2a_endpoint", a2a_endpoint),
            ("ttl_seconds", ttl_seconds),
            ("bound_kind", bound_kind),
            ("acceptance_mode", acceptance_mode),
            ("reason", reason),
            ("public_role", public_role),
            ("thread_id", thread_id),
            ("message", message),
            ("caller_world_uri", caller_world_uri),
            ("caller_display_name", caller_display_name),
            ("handler_mode", handler_mode),
            ("entity", entity),
            ("format", format),
            ("where", where),
            ("action", action),
            ("filename", filename),
            ("content_base64", content_base64),
            ("content_type", content_type),
            ("column_map", column_map),
            ("attachment_id", attachment_id),
            ("pk", pk),
            ("query", query),
            ("doc_id_or_slug", doc_id_or_slug),
            ("doc_kind", doc_kind),
            ("case_id", case_id),
            ("outcome_kind", outcome_kind),
            ("anchor_entity", anchor_entity),
            ("tag", tag),
        ):
            if v is not None:
                payload[k] = v
        if op in ("list_memory_docs", "read_memory_doc", "search_episode_cases", "read_episode_case"):
            payload["include_drafts"] = bool(include_drafts)
            payload["include_superseded"] = bool(include_superseded)
            payload["offset"] = int(offset or 0)
        if op == "import_tabular":
            payload["dry_run"] = bool(dry_run)
            payload["atomic"] = bool(atomic)
        if op in ("list_bindings", "bind_slot", "bind_external_agent_lease", "accept_binding", "suspend_binding", "revoke_binding"):
            if mgr.switcher_mode == "production" or mgr.locked_actor is not None:
                payload["production_locked"] = True
        if op in ("list_bindings", "bind_external_agent_lease"):
            payload["_host_allow_loopback_a2a"] = (
                str(os.environ.get("OO_ALLOW_LOOPBACK_A2A") or "").strip().lower() in ("1", "true", "yes")
            )
            payload["_host_mcp_url"] = str(os.environ.get("OO_HOST_MCP_URL") or "").strip()
            payload["_host_allow_admin_switch"] = bool(
                mgr.allow_admin
                and mgr.switcher_mode != "production"
                and mgr.locked_actor is None
                and mgr._production_bound_lock is None
            )
        return mgr.call(session_id, "world_ops", payload, ui_initiated=ui_initiated)

    def _open_m0_workbench(session_id: str | None = None) -> dict[str, Any]:
        sessions = mgr.list_sessions()
        allow_society = mgr.switcher_mode != "production" and mgr.locked_actor is None and mgr._production_bound_lock is None
        society_data = mgr.society.overview(include_paths=False) if allow_society else None
        if not sessions:
            out_empty: dict[str, Any] = {
                "sessions": [],
                "active_session_id": None,
                "switcher_mode": mgr.switcher_mode,
                "message": "当前虚拟社会尚无已打开的工作台会话，可直接进入已有世界或从本体论注册表实例化新世界。",
            }
            if society_data is not None:
                out_empty["society"] = society_data
            return out_empty
        target_sid = session_id or mgr._last_focused_session_id or sessions[-1]["session_id"]
        if not any(s["session_id"] == target_sid for s in sessions):
            target_sid = sessions[-1]["session_id"]
        rec = mgr._get_session(target_sid)
        card = rec.last_card
        if card is None or card.get("card_type") in ("role", "mailbox"):
            try:
                is_mb = rec.init_cfg.get("surface") == "mailbox" or (isinstance(card, dict) and card.get("card_type") == "mailbox")
                hb = (
                    mgr.call(target_sid, "work_items", {"op": "inbox"}, ui_initiated=True)
                    if is_mb
                    else mgr.call(target_sid, "get_role_handbook", {}, ui_initiated=True)
                )
                fresh = hb.get("card") if isinstance(hb, dict) else None
                if fresh is not None:
                    card = fresh
            except PermissionDeniedError:
                try:
                    mgr.close_session(target_sid)
                except Exception:
                    pass
                raise
            except Exception:
                pass
        elif rec.init_cfg.get("surface", "role") != "public":
            try:
                mgr._rpc(rec.proc, rec.read_buf, "check_access", {})
            except PermissionDeniedError:
                try:
                    mgr.close_session(target_sid)
                except Exception:
                    pass
                raise
            except Exception:
                pass
            # Re-query live entity detail/table cards & role sidebar counts so switching back after peer updates never shows stale cache
            if isinstance(card, dict) and card.get("card_type") == "entity":
                cp = card.get("payload") if isinstance(card.get("payload"), Mapping) else {}
                et = str(cp.get("entity_type") or "")
                view = str(cp.get("view") or "")
                try:
                    q_args: dict[str, Any] | None = None
                    if et and view == "detail" and cp.get("primary_key_field") and cp.get("primary_key") is not None:
                        q_args = {"entity": et, "where": {str(cp["primary_key_field"]): cp["primary_key"]}, "limit": 1}
                    elif et and view == "table":
                        q_args = {
                            "entity": et,
                            "where": dict(cp.get("applied_filters") or {}),
                            "limit": int(cp.get("limit") or 20),
                            "view_mode": "table",
                        }
                    if q_args is not None:
                        q_res = mgr.call(target_sid, "query_objects", q_args, ui_initiated=True)
                        if isinstance(q_res, dict) and isinstance(q_res.get("card"), dict):
                            card = q_res["card"]
                    hb_meta = mgr._rpc(rec.proc, rec.read_buf, "get_role_handbook", {})
                    rm_fresh = _extract_role_dashboard_meta(hb_meta.get("card") if isinstance(hb_meta, dict) else None)
                    if rm_fresh is not None:
                        rec.last_role_meta = rm_fresh
                except Exception:
                    pass
        out: dict[str, Any] = {
            "sessions": sessions,
            "active_session_id": target_sid,
            "focus_seq": rec.focus_seq,
            "switcher_mode": mgr.switcher_mode,
        }
        if society_data is not None and rec.init_cfg.get("surface", "role") == "role":
            out["society"] = society_data
        elif rec.init_cfg.get("surface", "role") in ("public", "mailbox"):
            out["society"] = None
        if mgr.switcher_mode == "directory" and rec.init_cfg.get("surface", "role") == "role":
            try:
                dir_info = mgr.get_identity_directory(target_sid)
                if dir_info.get("roster") is not None:
                    out["roster"] = dir_info["roster"]
                if dir_info.get("linked_identities") is not None:
                    out["linked_identities"] = dir_info["linked_identities"]
            except Exception:
                pass
        if card is not None:
            out["card"] = card
            if rec.last_role_meta and isinstance(card, dict) and card.get("card_type") != "role":
                out["role_dashboard_meta"] = rec.last_role_meta
        return out

    def _get_workbench_focus(
        session_id: str | None = None,
        since_seq: int = 0,
        current_card_id: str = "",
    ) -> dict[str, Any]:
        sessions = mgr.list_sessions()
        if not sessions:
            return {
                "unchanged": True,
                "focus_seq": 0,
                "active_session_id": None,
                "switcher_mode": mgr.switcher_mode,
                "sessions": [],
            }
        is_ui_poll = bool(since_seq > 0 or current_card_id)
        switched_from: str | None = None
        if is_ui_poll:
            # Incremental UI polling: only cross-session switch when the left-side AGENT pushed
            # a newer focus update (UI-initiated identity switches in another browser tab MUST NOT hijack this tab!).
            agent_sid = mgr._last_agent_focus_sid
            agent_rec = mgr._sessions.get(agent_sid) if agent_sid else None
            if (
                agent_rec is not None
                and mgr._last_agent_focus_seq > since_seq
                and agent_rec.focus_seq > since_seq
                and agent_rec.last_card is not None
            ):
                target_sid = agent_rec.session_id
                rec = agent_rec
            else:
                target_sid = session_id or mgr._last_focused_session_id or sessions[-1]["session_id"]
                if not any(s["session_id"] == target_sid for s in sessions):
                    target_sid = sessions[-1]["session_id"]
                rec = mgr._get_session(target_sid)
        else:
            # Snapshot inspection (typically left-side assistant checking what the user is currently viewing):
            # 1) Never let a stale _last_agent_focus_sid override a newer UI-focused session.
            # 2) If caller passed an older session_id after the user manually switched identity in the right workbench
            #    within the same runtime & tenant scope (and not production-locked), surface the active UI focus!
            target_sid = session_id or mgr._last_focused_session_id or sessions[-1]["session_id"]
            if not any(s["session_id"] == target_sid for s in sessions):
                target_sid = sessions[-1]["session_id"]
            rec = mgr._get_session(target_sid)
            ui_sid = mgr._last_ui_focus_sid
            if (
                session_id
                and ui_sid
                and ui_sid != target_sid
                and mgr._last_ui_focus_seq > mgr._last_agent_focus_seq
                and mgr.switcher_mode != "production"
                and mgr.locked_actor is None
                and mgr._production_bound_lock is None
                and any(s["session_id"] == ui_sid for s in sessions)
            ):
                try:
                    ui_rec = mgr._get_session(ui_sid)
                except Exception:
                    ui_rec = None
                if ui_rec is not None and ui_rec.last_card is not None:
                    req_cfg = rec.init_cfg
                    ui_cfg = ui_rec.init_cfg
                    req_surface = str(req_cfg.get("surface") or "role")
                    req_role = str(req_cfg.get("role") or "")
                    req_aid = str(req_cfg.get("actor_id") or "")
                    req_rls = {str(k): str(v) for k, v in dict(req_cfg.get("rls_tags") or {}).items() if v is not None and str(v) != ""}
                    ui_rls = {str(k): str(v) for k, v in dict(ui_cfg.get("rls_tags") or {}).items() if v is not None and str(v) != ""}
                    same_rt = str(req_cfg.get("runtime_module") or "") == str(ui_cfg.get("runtime_module") or "")
                    is_admin_caller = bool(mgr.allow_admin and req_role == "admin")
                    req_actor = Actor(actor_id=req_aid, role=req_role, rls_tags=req_rls, unmasked=False)
                    tenant_ok = is_admin_caller or not ui_rls or rls_scope_matches(req_actor, ui_rls)
                    if req_surface == "role" and same_rt and tenant_ok:
                        switched_from = target_sid
                        target_sid = ui_rec.session_id
                        rec = ui_rec
        card = rec.last_card
        card_id = str(card.get("card_id") or "") if isinstance(card, dict) else ""
        if rec.focus_seq <= since_seq or (current_card_id and card_id == current_card_id) or card is None:
            return {
                "unchanged": True,
                "focus_seq": rec.focus_seq,
                "active_session_id": target_sid,
                "switcher_mode": mgr.switcher_mode,
                "sessions": sessions,
            }
        out: dict[str, Any] = {
            "unchanged": False,
            "focus_seq": rec.focus_seq,
            "active_session_id": target_sid,
            "switcher_mode": mgr.switcher_mode,
            "sessions": sessions,
            "card": card,
            **(
                {"role_dashboard_meta": rec.last_role_meta}
                if (rec.last_role_meta and isinstance(card, dict) and card.get("card_type") != "role")
                else {}
            ),
        }
        if switched_from:
            who = rec.display_name or rec.role_label or str(rec.init_cfg.get("role") or "")
            card_title = str(card.get("title") or "")
            out["switched_from_session_id"] = switched_from
            out["notice"] = (
                f"用户在右侧工作台已手动切换至新身份「{who}」（session_id={target_sid}），"
                f"当前正在查看「{card_title}」。请直接基于该最新焦点和 active_session_id 作答，"
                f"切勿使用旧 session_id({switched_from}) 查询或覆盖右侧界面。"
            )
        return out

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
