"""Isolated persistent session worker for Layer 1 ``oo-m0`` (OSDK) MCP.

Each open M0 session runs inside its own lightweight worker subprocess so:
* Multiple ontologies never collide on SQLAlchemy's process-global ``_RUNTIME_REGISTRY``.
* Editing ``domain/`` or ``runtime/`` code can be picked up cleanly via ``reload`` without
  losing persisted M0 state in ``brain.sqlite3`` / ``adapters.sqlite3``.
* Stray ``print()`` calls in user adapters are redirected to stderr so the JSON protocol pipe
  remains strictly clean.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import json
import sys
import textwrap
import types
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, Mapping, Sequence, get_args, get_origin

from pydantic import BaseModel

from ..dsl import Actor, WorkItem, Value
from ..errors import GovernanceViolationError, NotFoundError, OpenOntologyError, PermissionDeniedError
from ..runtime import (
    AgentAdapter,
    BrainScenario,
    BrainSimulator,
    OntologyRuntime,
    OrganAdapter,
    RuntimeGateway,
    SandboxAdapterGuard,
    resolve_simulation_model,
)
from .builder_tools import _resolve_module_and_path
from .cards import (
    CardActionIntent,
    CardActor,
    CardExecution,
    build_entity_aggregate_card,
    build_entity_detail_card,
    build_entity_table_card,
    build_mailbox_card,
    build_role_card,
    build_service_card,
    compute_params_hash,
)
from ._isolated import infer_project_root


def _infer_allowed_guard_states(
    fn: Any,
    status_field: str,
    *,
    target_var: str | None = None,
    entity_name: str | None = None,
) -> set[str] | None:
    """Statically detect guard clauses like ``if self.status != 'draft': raise ...`` on the TARGET entity only.

    For Entity ``@action``s, pass ``target_var='self'`` so checks on unrelated linked entities
    (e.g. ``if inv.status != 'paid': raise ...`` inside ``CreditAdjustment.approve``) NEVER hide the action!
    For Service ``@op``s, pass ``entity_name`` to bind only variables loaded via ``tx.require(EntityName, ...)``.
    """
    try:
        src = textwrap.dedent(inspect.getsource(fn))
        tree = ast.parse(src)
    except Exception:
        return None
    fn_globals = getattr(fn, "__globals__", {}) or {}
    allowed_vars: set[str] | None = None
    if target_var:
        allowed_vars = {target_var}
    elif entity_name:
        matched_vars: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                call = node.value
                if (
                    isinstance(call.func, ast.Attribute)
                    and call.func.attr in ("require", "get")
                    and call.args
                    and isinstance(call.args[0], ast.Name)
                    and call.args[0].id == entity_name
                ):
                    for t in node.targets:
                        if isinstance(t, ast.Name):
                            matched_vars.add(t.id)
        if not matched_vars:
            return None
        allowed_vars = matched_vars

    allowed: set[str] | None = None
    for node in ast.walk(tree):
        if not (isinstance(node, ast.If) and isinstance(node.test, ast.Compare)):
            continue
        if not any(isinstance(st, ast.Raise) for st in node.body):
            continue
        if len(node.test.ops) != 1 or len(node.test.comparators) != 1:
            continue
        left = node.test.left
        if not (isinstance(left, ast.Attribute) and left.attr == status_field):
            continue
        if allowed_vars is not None:
            if not (isinstance(left.value, ast.Name) and left.value.id in allowed_vars):
                continue
        op_node = node.test.ops[0]
        comp = node.test.comparators[0]
        vals: set[str] = set()
        if isinstance(op_node, ast.NotEq) and isinstance(comp, ast.Constant) and isinstance(comp.value, str):
            vals.add(comp.value)
        elif isinstance(op_node, ast.NotIn):
            if isinstance(comp, (ast.Tuple, ast.List, ast.Set)):
                for elt in comp.elts:
                    if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                        vals.add(elt.value)
            elif isinstance(comp, ast.Name) and comp.id in fn_globals:
                gv = fn_globals[comp.id]
                if isinstance(gv, (tuple, list, set, frozenset)):
                    vals.update(str(x) for x in gv if isinstance(x, str))
        if vals:
            allowed = vals if allowed is None else (allowed & vals)
    return allowed


def _infer_action_target_states(fn: Any, status_field: str) -> set[str] | None:
    """Statically infer literal target states assigned to ``self.<status_field>``.

    Returns a non-empty set of string literals only when every assignment to
    ``self.<status_field>`` in ``fn`` is a constant string; otherwise returns ``None``
    so non-transitioning or dynamic actions are conservatively kept available.
    """
    try:
        src = textwrap.dedent(inspect.getsource(fn))
        tree = ast.parse(src)
    except Exception:
        return None
    targets: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if (
                    isinstance(t, ast.Attribute)
                    and isinstance(t.value, ast.Name)
                    and t.value.id == "self"
                    and t.attr == status_field
                ):
                    if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                        targets.add(node.value.value)
                    else:
                        return None
    return targets or None


_DESTRUCTIVE_METHOD_PREFIXES = ("cancel", "delete", "reject", "void", "revoke", "abort", "terminate")
_CREATION_METHOD_PREFIXES = ("create", "submit", "new", "register", "open", "init", "seed")


def _is_destructive_method(method_name: str | None) -> bool:
    if not method_name:
        return False
    low = method_name.lower()
    return any(low == p or low.startswith(f"{p}_") for p in _DESTRUCTIVE_METHOD_PREFIXES)


def _is_creation_method(method_name: str | None) -> bool:
    if not method_name:
        return False
    low = method_name.lower()
    return any(low == p or low.startswith(f"{p}_") for p in _CREATION_METHOD_PREFIXES)


def _json_safe(val: Any) -> Any:
    if isinstance(val, (Value, BaseModel)):
        return val.model_dump(mode="json")
    if isinstance(val, Decimal):
        return float(val)
    if isinstance(val, dict):
        return {str(k): _json_safe(v) for k, v in val.items()}
    if isinstance(val, (list, tuple, set)):
        return [_json_safe(v) for v in val]
    return val


def _extract_return_field_labels(return_type: Any) -> dict[str, str]:
    """Extract Chinese field descriptions from a Value / list[Value] return type annotation."""
    tp = return_type
    if tp is None or tp is Any:
        return {}
    origin = get_origin(tp)
    if origin in (list, tuple, set, Sequence):
        args = get_args(tp)
        tp = args[0] if args else None
    if isinstance(tp, type) and issubclass(tp, BaseModel):
        labels: dict[str, str] = {}
        for fname, finfo in tp.model_fields.items():
            desc = (finfo.description or finfo.title or "").strip()
            if desc:
                labels[fname] = desc
        return labels
    return {}


def _redact_masked(obj: Any, masked_keys: set[str]) -> Any:
    """Recursively redact any masked field keys inside ledger params/diffs."""
    if not masked_keys:
        return obj
    if isinstance(obj, dict):
        return {
            k: ("***" if str(k) in masked_keys else _redact_masked(v, masked_keys))
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [_redact_masked(item, masked_keys) for item in obj]
    return obj


def _load_fresh_runtime_module(runtime_module: str) -> Any:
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
    mod, _ = _resolve_module_and_path(runtime_module)
    return mod


def _build_persistent_runtime(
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
    mod = _load_fresh_runtime_module(runtime_module)

    # In sandbox mode, prefer build_sandbox_runtime if no explicit factory was specified.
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


class M0SessionWorker:
    """Executes Actor-bound OSDK operations against a single loaded ``OntologyRuntime``."""

    def __init__(self, init_cfg: Mapping[str, Any]) -> None:
        self.mode: str = str(init_cfg["mode"])
        self.session_id: str = str(init_cfg.get("session_id") or "m0_session")
        self.emit_cards: bool = bool(init_cfg.get("emit_cards", True))
        self.allow_admin: bool = bool(init_cfg.get("allow_admin", False))
        self.surface: str = str(init_cfg.get("surface") or "role")
        self.runtime, self.resolved_factory, self.ephemeral_in_memory = _build_persistent_runtime(
            str(init_cfg["runtime_module"]),
            factory=init_cfg.get("factory"),
            mode=self.mode,
            db_url=init_cfg.get("db_url"),
            adapter_state_dir=init_cfg.get("adapter_state_dir"),
        )
        # Kernel-level safety net: in sandbox mode, hard-circuit-break ALL external peripheral write adapters
        # even if the runtime module did not define a custom build_sandbox_runtime().
        if self.mode == "sandbox":
            self.runtime.enable_sandbox_isolation(allow_readonly=True)

        raw_role = str(init_cfg.get("role") or "")
        if raw_role == "__public__":
            self.surface = "public"
        unmasked = bool(init_cfg.get("unmasked", False))
        if unmasked and (self.surface in ("public", "mailbox") or not self.allow_admin):
            self.runtime.close()
            raise PermissionDeniedError(
                "unmasked=True is forbidden in oo-m0 unless started with --allow-admin",
                code="UNMASKED_FORBIDDEN",
            )

        self.gateway: RuntimeGateway | None = None
        self.actor_display_name: str = ""
        if self.surface == "public":
            if not self.runtime.ontology.public_services and not self.runtime.ontology.public_roles:
                self.runtime.close()
                raise GovernanceViolationError(
                    f"Ontology {self.runtime.ontology.name!r} exposes no public Service or public Role for surface='public'",
                    code="NO_PUBLIC_SURFACE",
                )
            role = "__public__"
            actor_id = str(init_cfg.get("actor_id") or "ext:guest")
            rls_tags = {str(k): str(v) for k, v in dict(init_cfg.get("rls_tags") or {}).items()}
            self.actor = Actor(actor_id=actor_id, role=role, rls_tags=rls_tags, unmasked=False)
            self.sdk = self.runtime.osdk(self.actor)
            self.gateway = RuntimeGateway(self.runtime, resolve_actor=lambda _ctx: self.actor)
        elif self.surface == "mailbox":
            target_name = raw_role
            aspec = self.runtime.ontology.agent_interfaces.get(target_name)
            if aspec is None:
                available_agents = sorted(self.runtime.ontology.agent_interfaces.keys())
                self.runtime.close()
                raise NotFoundError(
                    f"AgentInterface {target_name!r} is not declared in ontology {self.runtime.ontology.name!r}. "
                    f"Available external agent interfaces: {available_agents}.",
                    code="UNKNOWN_AGENT_INTERFACE",
                )
            if self.mode == "live" and aspec.trust != "organ":
                self.runtime.close()
                raise PermissionDeniedError(
                    f"Mailbox surface in 'live' mode is only allowed for trust='organ' terminals "
                    f"({target_name!r} has trust={aspec.trust!r}); use mode='sandbox' to simulate external counterparties.",
                    code="MAILBOX_COUNTERPARTY_SANDBOX_ONLY",
                )
            raw_aid = str(init_cfg.get("actor_id") or "").strip()
            rls_tags = {str(k): str(v) for k, v in dict(init_cfg.get("rls_tags") or {}).items()}
            matched = self.runtime.resolve_actor(raw_aid, target_name=target_name, target_kind="organ")
            if matched is not None:
                for rk, rv in matched.rls_tags.items():
                    if rk in rls_tags and rls_tags[rk] != rv:
                        self.runtime.close()
                        raise PermissionDeniedError(
                            f"Actor {matched.display_name!r} ({matched.actor_id}) is bound to {rk}={rv!r}, not {rls_tags[rk]!r}",
                            code="ACTOR_RLS_MISMATCH",
                        )
                rls_tags = {**rls_tags, **matched.rls_tags}
                actor_id = matched.actor_id
                self.actor_display_name = matched.display_name
            else:
                actor_id = raw_aid or f"mailbox:{target_name}"
            self.actor = Actor(actor_id=actor_id, role=target_name, rls_tags=rls_tags, unmasked=False)
            self.sdk = self.runtime.osdk(self.actor)
        else:
            role = raw_role
            if role == "admin" and not self.allow_admin:
                self.runtime.close()
                raise PermissionDeniedError(
                    "Role 'admin' is forbidden in oo-m0 unless started with --allow-admin",
                    code="ADMIN_ROLE_FORBIDDEN",
                )
            if role != "admin" and role not in self.runtime.ontology.roles:
                available = sorted(self.runtime.ontology.roles.keys())
                self.runtime.close()
                if role in self.runtime.ontology.agent_interfaces:
                    raise NotFoundError(
                        f"{role!r} is an external AgentInterface (not an internal Role). "
                        f"Open it as an ontology-unaware Mailbox card with surface='mailbox', role={role!r}, actor_id='...'.",
                        code="UNKNOWN_ROLE",
                    )
                raise NotFoundError(
                    f"Role {role!r} is not a declared internal Role in ontology {self.runtime.ontology.name!r}. "
                    f"Available roles: {available}. "
                    "Tip: if this ontology exposes public Services/Roles without internal Roles, open with surface='public'.",
                    code="UNKNOWN_ROLE",
                )

            raw_aid = str(init_cfg.get("actor_id") or "").strip()
            rls_tags = {str(k): str(v) for k, v in dict(init_cfg.get("rls_tags") or {}).items()}
            matched = (
                self.runtime.resolve_actor(raw_aid, target_name=role, target_kind="role")
                if role != "admin"
                else None
            )
            if matched is not None:
                for rk, rv in matched.rls_tags.items():
                    if rk in rls_tags and rls_tags[rk] != rv:
                        self.runtime.close()
                        raise PermissionDeniedError(
                            f"Actor {matched.display_name!r} ({matched.actor_id}) is bound to {rk}={rv!r}, not {rls_tags[rk]!r}",
                            code="ACTOR_RLS_MISMATCH",
                        )
                rls_tags = {**rls_tags, **matched.rls_tags}
                actor_id = matched.actor_id
                self.actor_display_name = matched.display_name
            else:
                actor_id = raw_aid or f"m0:{role}"
            self.actor = Actor(actor_id=actor_id, role=role, rls_tags=rls_tags, unmasked=unmasked)
            self.sdk = self.runtime.osdk(self.actor)

        self._all_masked: set[str] = set()
        for ecls in self.runtime.ontology.entities.values():
            self._all_masked.update(ecls.__oo_masked__)

    def _card_actor(self) -> CardActor:
        return CardActor(
            actor_id=self.actor.actor_id,
            role=self.actor.role,
            display_name=self.actor_display_name,
            rls_tags=dict(self.actor.rls_tags),
        )

    def _actor_labels_map(self) -> dict[str, str]:
        try:
            return {a.actor_id: a.display_name for a in self.runtime.actors.list(include_disabled=True)}
        except Exception:
            return {}

    def _role_labels_map(self) -> dict[str, str]:
        out: dict[str, str] = {"admin": "系统管理员", "__public__": "公开服务台"}
        for rname, rspec in self.runtime.ontology.roles.items():
            out[rname] = self._display_label_from_doc(rspec.description, rname)
        for aname, aspec in self.runtime.ontology.agent_interfaces.items():
            out[aname] = self._display_label_from_doc(aspec.description, aname)
        return out

    def _ontology_display_label(self) -> str:
        raw = str(self.runtime.ontology.name or "").strip()
        desc = str(getattr(self.runtime.ontology, "description", "") or "").strip()
        if desc and any("\u4e00" <= ch <= "\u9fff" for ch in desc):
            return self._display_label_from_doc(desc, raw)
        _KNOWN_ONTOLOGY_ZH = {
            "facility_repair": "园区设施报修",
            "retail_o2c": "零售订单到回款",
            "mfg_procurement": "制造采购协同",
            "medical_consumables": "医疗耗材管理",
            "saas_billing": "SaaS 订阅计费",
            "cross_border_supply": "跨境供应链",
        }
        return _KNOWN_ONTOLOGY_ZH.get(raw, raw)

    _PERSON_NAME_KEYS = (
        "technician_name",
        "assignee_name",
        "operator_name",
        "handler_name",
        "worker_name",
        "engineer_name",
        "staff_name",
    )

    def _actor_name_to_id_map(self) -> dict[str, str]:
        try:
            return {a.display_name: a.actor_id for a in self.runtime.actors.list(include_disabled=True) if a.display_name}
        except Exception:
            return {}

    def _infer_workitem_assignee_id(self, wi_obj_or_dict: Any, name_to_id: Mapping[str, str] | None = None) -> str:
        if isinstance(wi_obj_or_dict, Mapping):
            explicit = str(wi_obj_or_dict.get("assignee_actor_id") or "").strip()
            if explicit:
                return explicit
            payload_obj = wi_obj_or_dict.get("payload") if isinstance(wi_obj_or_dict.get("payload"), Mapping) else {}
            for k in self._PERSON_NAME_KEYS:
                cand = str(wi_obj_or_dict.get(k) or payload_obj.get(k) or "").strip()
                if cand:
                    lookup = name_to_id if name_to_id is not None else self._actor_name_to_id_map()
                    if cand in lookup:
                        return lookup[cand]
            return ""
        explicit = str(getattr(wi_obj_or_dict, "assignee_actor_id", "") or "").strip()
        if explicit:
            return explicit
        payload_obj = getattr(wi_obj_or_dict, "payload", None)
        payload_map = payload_obj if isinstance(payload_obj, Mapping) else {}
        lookup = name_to_id if name_to_id is not None else self._actor_name_to_id_map()
        for k in self._PERSON_NAME_KEYS:
            cand = str(getattr(wi_obj_or_dict, k, "") or payload_map.get(k) or "").strip()
            if cand and cand in lookup:
                return lookup[cand]
        return ""

    def _active_actor_workloads(self) -> dict[str, int]:
        """Count active (OPEN/IN_PROGRESS) WorkItems currently assigned to or claimed by each actor."""
        counts: dict[str, int] = {}
        try:
            name_to_id = self._actor_name_to_id_map()
            with self.runtime._session_factory() as session:
                rows = session.query(WorkItem).filter(WorkItem.status.in_(("OPEN", "IN_PROGRESS"))).all()
                for wi in rows:
                    who = str(getattr(wi, "claimed_by", "") or "").strip() or self._infer_workitem_assignee_id(wi, name_to_id)
                    if who:
                        counts[who] = counts.get(who, 0) + 1
        except Exception:
            pass
        return counts

    def _work_item_result_field_labels(self, wi_dict: Mapping[str, Any]) -> dict[str, str]:
        rschema = self._work_item_result_schema(wi_dict)
        labels: dict[str, str] = {}
        if isinstance(rschema, Mapping) and isinstance(rschema.get("properties"), Mapping):
            for rk, rprop in rschema["properties"].items():
                if isinstance(rprop, Mapping):
                    desc = str(rprop.get("description") or rprop.get("title") or "").strip()
                    if desc:
                        labels[str(rk)] = desc
        return labels

    def _card_clock_now(self) -> str:
        """Return live wall-clock time (never behind entity created_at) or deterministic sandbox clock."""
        if self.mode == "live":
            now = max(self.runtime.clock.now, datetime.now(timezone.utc))
            return now.isoformat()
        return self.runtime.clock.now.isoformat()

    def _public_surface_ops(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        write_ops: list[dict[str, Any]] = []
        readonly_ops: list[dict[str, Any]] = []
        for sname, sspec in sorted(self.runtime.ontology.public_services.items()):
            for oname, ospec in sorted(sspec.operations.items()):
                if not ospec.public:
                    continue
                if ospec.readonly:
                    readonly_ops.append(
                        {
                            "service": sname,
                            "operation": oname,
                            "kind": "public_service",
                            "description": ospec.description,
                            "input_schema": ospec.input_schema(),
                        }
                    )
                else:
                    aspec = self.runtime.ontology.actions.get(ospec.full_name)
                    if aspec is not None and self.runtime.ontology.is_role_allowed(self.actor.role, aspec):
                        write_ops.append(
                            {
                                "name": ospec.full_name,
                                "kind": "service_op",
                                "description": ospec.description,
                                "input_schema": ospec.input_schema(),
                            }
                        )
        return write_ops, readonly_ops

    def _display_label_from_doc(self, desc: str | None, fallback: str) -> str:
        raw = str(desc or "").strip()
        if raw and any("\u4e00" <= ch <= "\u9fff" for ch in raw):
            head = raw.splitlines()[0].strip()
            for sep in ("：", ":", "。", "；", ";", "（", "("):
                if sep in head:
                    head = head.split(sep, 1)[0].strip()
            if head and len(head) <= 20:
                return head
            if head:
                return head[:19] + "…"
        return fallback

    def _work_item_result_schema(self, wi_dict: Mapping[str, Any]) -> dict[str, Any] | None:
        actual_cls = self.runtime.ontology.entities.get(str(wi_dict.get("_entity_type") or ""), WorkItem)
        if issubclass(actual_cls, WorkItem):
            return actual_cls.result_schema()
        return None

    def _build_mailbox_workbench_card(self) -> dict[str, Any]:
        target_name = self.actor.role
        aspec = self.runtime.ontology.agent_interfaces.get(target_name)
        active_items = [wi.to_dict() for wi in self.sdk.work_items.active(to_target=target_name)]
        my_aid = self.actor.actor_id
        name_to_id = self._actor_name_to_id_map()
        for wi in active_items:
            rschema = self._work_item_result_schema(wi)
            if rschema:
                wi["_result_schema"] = rschema
                wi["_result_field_labels"] = self._work_item_result_field_labels(wi)
            claimed = str(wi.get("claimed_by") or "")
            assignee = self._infer_workitem_assignee_id(wi, name_to_id)
            if assignee and not wi.get("assignee_actor_id"):
                wi["assignee_actor_id"] = assignee
            if claimed == my_aid or (not claimed and assignee == my_aid):
                bucket = "mine"
            elif not claimed and not assignee:
                bucket = "pool"
            else:
                bucket = "others"
            wi["_bucket"] = bucket
            payload_obj = wi.get("payload") if isinstance(wi.get("payload"), Mapping) else {}
            prio = str(payload_obj.get("priority") or wi.get("priority") or "").lower()
            wi["_urgent"] = prio in ("urgent", "high") or "紧急" in str(wi.get("summary") or "")

        _bucket_rank = {"mine": 0, "pool": 1, "others": 2}
        active_items.sort(
            key=lambda w: (
                _bucket_rank.get(str(w.get("_bucket") or "pool"), 1),
                0 if w.get("status") == "IN_PROGRESS" else 1,
                0 if w.get("_urgent") else 1,
                str(w.get("created_at") or ""),
            )
        )
        history_items = [wi.to_dict() for wi in self.sdk.work_items.completed(to_target=target_name, only_mine=True)]
        for h in history_items:
            h["_result_field_labels"] = self._work_item_result_field_labels(h)
        history_items.sort(key=lambda w: str(w.get("created_at") or ""), reverse=True)
        disp = self._display_label_from_doc(aspec.description if aspec else "", target_name)
        target_info = {
            "name": target_name,
            "display_name": disp,
            "description": aspec.description if aspec else target_name,
            "trust": aspec.trust if aspec else "organ",
            "protocol": aspec.protocol if aspec else "a2a/v1",
        }
        # Flat Chinese field labels across payload keys (never exposing internal Entity schemas)
        flat_labels: dict[str, str] = {}
        for fld_map in self._all_field_labels_map().values():
            for k, v in fld_map.items():
                if k not in flat_labels and v != k:
                    flat_labels[k] = v
        return build_mailbox_card(
            ontology=self.runtime.ontology.name,
            ontology_label=self._ontology_display_label(),
            session_id=self.session_id,
            mode="sandbox" if self.mode == "sandbox" else "live",
            clock_now=self._card_clock_now(),
            actor=self._card_actor(),
            target_info=target_info,
            inbox_items=_json_safe(active_items),
            history_items=_json_safe(history_items),
            field_labels=flat_labels,
            actor_labels=self._actor_labels_map(),
            role_labels=self._role_labels_map(),
        )

    def _build_role_workbench_card(self) -> dict[str, Any]:
        if self.surface == "mailbox":
            return self._build_mailbox_workbench_card()
        if self.surface == "public":
            write_ops, readonly_ops = self._public_surface_ops()
            role_info = {
                "name": "公开服务台",
                "description": "对外开放服务入口：可直接在下方填写参数发起查询或提交请求。",
                "public": True,
                "can_delegate_to": [],
                "sops": [],
            }
            card = build_role_card(
                ontology=self.runtime.ontology.name,
                session_id=self.session_id,
                mode="sandbox" if self.mode == "sandbox" else "live",
                clock_now=self._card_clock_now(),
                actor=self._card_actor(),
                role_info=role_info,
                inbox_items=[],
                in_progress_count=0,
                write_ops=write_ops,
                readonly_ops=readonly_ops,
                entities=[],
            )
            card["title"] = f"{self.runtime.ontology.name} · 公开服务台"
            return card

        role_spec = self.runtime.ontology.roles.get(self.actor.role)
        target_filter = None if self.actor.role == "admin" else self.actor.role
        active_items = [wi.to_dict() for wi in self.sdk.work_items.active(to_target=target_filter)]
        active_items.sort(key=lambda w: (0 if w.get("status") == "OPEN" else 1, str(w.get("created_at") or "")))
        in_prog_count = sum(1 for w in active_items if w.get("status") == "IN_PROGRESS")
        for wi in active_items:
            rschema = self._work_item_result_schema(wi)
            if rschema:
                wi["_result_schema"] = rschema
            links = self._work_item_payload_link_intents(wi)
            if links:
                wi["_extra_actions"] = [lnk.model_dump(mode="json") for lnk in links]

        reply_items_raw = [wi.to_dict() for wi in self.sdk.work_items.replies()]
        reply_items_raw.sort(key=lambda w: str(w.get("created_at") or ""), reverse=True)
        pk_to_entity = self._domain_pk_to_entity()
        reply_items: list[dict[str, Any]] = []
        for rwi in reply_items_raw:
            # Automatically archive replies whose linked domain entity already reached a terminal FSM state (e.g. closed/cancelled)
            payload_obj = rwi.get("payload") if isinstance(rwi.get("payload"), Mapping) else {}
            parent_terminal = False
            for pk_k, pk_v in payload_obj.items():
                if pk_k in pk_to_entity and pk_v not in (None, ""):
                    ent_cls = self.runtime.ontology.entities.get(pk_to_entity[pk_k])
                    if ent_cls is not None and ent_cls.__oo_transitions__:
                        try:
                            parent_obj = self.sdk.objects(ent_cls).get(pk_v)
                            if parent_obj is not None:
                                st_field = ent_cls.__oo_status_field__
                                cur_st = str(parent_obj.to_dict().get(st_field) or "")
                                if cur_st in ent_cls.__oo_transitions__ and len(ent_cls.__oo_transitions__[cur_st]) == 0:
                                    parent_terminal = True
                                    break
                        except Exception:
                            pass
            if parent_terminal:
                continue
            rwi["_result_field_labels"] = self._work_item_result_field_labels(rwi)
            links = self._work_item_payload_link_intents(rwi)
            if links:
                rwi["_extra_actions"] = [lnk.model_dump(mode="json") for lnk in links]
            reply_items.append(rwi)

        write_ops: list[dict[str, Any]] = []
        scheduled_names = set(self.runtime.ontology.schedules.keys())
        for tool in self.sdk.tools():
            aspec = self.runtime.ontology.actions.get(tool["name"])
            if aspec is not None:
                # Hide system ClockDaemon scheduled scans from human Role workbench shortcuts
                if aspec.name in scheduled_names or (aspec.roles and set(aspec.roles) <= {"ClockDaemon"}):
                    continue
                # Hide entity-instance @actions from top-level Role workbench (they live contextually on Entity detail cards)
                if aspec.entity_cls is not None:
                    continue
                # Hide external-portal public Service.@ops from internal Role workbench unless explicitly granted
                if aspec.service_cls is not None:
                    svc_s = self.runtime.ontology.services.get(aspec.service_cls.__name__)
                    op_s = svc_s.operations.get(aspec.method_name or "") if svc_s else None
                    if (
                        op_s is not None
                        and op_s.public
                        and self.actor.role != "admin"
                        and (role_spec is None or aspec.name not in role_spec.allowed_actions)
                    ):
                        continue
                # Hide state-guarded non-creation Service.@ops targeting an existing entity PK
                # (e.g. draft-only line-item edits — they appear contextually on Entity detail cards when in legal state)
                if aspec.service_cls is not None and not _is_creation_method(aspec.method_name):
                    req_fields = {
                        k for k, f in aspec.params_model.model_fields.items() if f.is_required()
                    }
                    matched_pks = req_fields & set(pk_to_entity.keys())
                    if matched_pks:
                        first_ent_name = pk_to_entity[next(iter(matched_pks))]
                        first_ent = self.runtime.ontology.entities.get(first_ent_name)
                        st_field = first_ent.__oo_status_field__ if first_ent is not None else "status"
                        if _infer_allowed_guard_states(aspec.fn, st_field, entity_name=first_ent_name) is not None:
                            continue
            kind = "service_op" if (aspec is not None and aspec.service_cls is not None) else "entity_action"
            in_schema = self._enrich_action_schema(tool["inputSchema"], aspec) if aspec is not None else tool["inputSchema"]
            write_ops.append(
                {
                    "name": tool["name"],
                    "kind": kind,
                    "description": tool["description"],
                    "input_schema": in_schema,
                }
            )

        readonly_ops: list[dict[str, Any]] = []
        for sname, sspec in sorted(self.runtime.ontology.services.items()):
            for oname, ospec in sorted(sspec.operations.items()):
                if ospec.readonly:
                    readonly_ops.append(
                        {
                            "service": sname,
                            "operation": oname,
                            "kind": "internal_service",
                            "description": ospec.description,
                            "input_schema": ospec.input_schema(),
                        }
                    )
        for sname, sspec in sorted(self.runtime.ontology.service_interfaces.items()):
            for oname, ospec in sorted(sspec.operations.items()):
                if ospec.readonly:
                    readonly_ops.append(
                        {
                            "service": sname,
                            "operation": oname,
                            "kind": "external_service",
                            "description": ospec.description,
                            "input_schema": ospec.input_schema(),
                        }
                    )

        role_disp = (
            "系统管理员"
            if self.actor.role == "admin"
            else self._display_label_from_doc(role_spec.description if role_spec else "", self.actor.role)
        )
        role_info = {
            "name": self.actor.role,
            "display_name": role_disp,
            "description": role_spec.description if role_spec else "System administrator",
            "public": bool(role_spec.public) if role_spec else False,
            "can_delegate_to": list(role_spec.can_delegate_to) if role_spec else [],
            "sops": [
                {"name": s.name, "trigger": s.trigger, "instructions": s.instructions}
                for s in (role_spec.sops if role_spec else ())
            ],
        }
        # Compute live entity counts & actionable initial-state pending queues (generic across all ontologies)
        entity_labels_map = self._entity_labels_map()
        entity_counts: dict[str, int] = {}
        pending_summary: list[dict[str, Any]] = []
        for ename, ecls in sorted(self.runtime.ontology.entities.items()):
            if ename == "WorkItem":
                continue
            try:
                cnt_res = self.sdk.objects(ecls).aggregate(total=("*", "count"))
                total_c = int(cnt_res.get("total") or 0)
            except Exception:
                total_c = 0
            entity_counts[ename] = total_c
            if ecls.__oo_transitions__ and not issubclass(ecls, WorkItem) and total_c > 0:
                transitions = ecls.__oo_transitions__
                all_targets = {dst for dsts in transitions.values() for dst in dsts}
                init_states = [st for st in transitions if st not in all_targets and len(transitions[st]) > 0]
                if not init_states:
                    init_states = [next(iter(transitions))]
                st_field = ecls.__oo_status_field__
                for init_st in init_states[:1]:
                    try:
                        p_res = self.sdk.objects(ecls).where(**{st_field: init_st}).aggregate(c=("*", "count"))
                        p_cnt = int(p_res.get("c") or 0)
                    except Exception:
                        p_cnt = 0
                    if p_cnt > 0:
                        pending_summary.append(
                            {
                                "entity": ename,
                                "entity_label": entity_labels_map.get(ename) or ename,
                                "status_field": st_field,
                                "status": init_st,
                                "count": p_cnt,
                            }
                        )

        flat_field_labels: dict[str, str] = {}
        for fld_map in self._all_field_labels_map().values():
            for k, v in fld_map.items():
                if k not in flat_field_labels and v != k:
                    flat_field_labels[k] = v

        return build_role_card(
            ontology=self.runtime.ontology.name,
            ontology_label=self._ontology_display_label(),
            session_id=self.session_id,
            mode="sandbox" if self.mode == "sandbox" else "live",
            clock_now=self._card_clock_now(),
            actor=self._card_actor(),
            role_info=role_info,
            inbox_items=_json_safe(active_items),
            in_progress_count=in_prog_count,
            reply_items=_json_safe(reply_items[:20]),
            write_ops=write_ops,
            readonly_ops=readonly_ops,
            entities=sorted(self.runtime.ontology.entities.keys()),
            entity_labels=entity_labels_map,
            entity_counts=entity_counts,
            pending_summary=pending_summary,
            role_display_name=role_disp,
            actor_labels=self._actor_labels_map(),
            role_labels=self._role_labels_map(),
            field_labels=flat_field_labels,
        )

    _COMMON_ENTITY_ZH: dict[str, str] = {
        "SalesOrder": "销售订单",
        "CustomerProfile": "客户档案",
        "Delivery": "发货单",
        "Invoice": "发票",
        "Payment": "收款单",
        "PaymentAllocation": "回款核销",
        "SalesReturn": "退货单",
        "RetailStore": "门店",
        "CreditApprovalCard": "授信审批单",
        "RetailApprovalCard": "零售审批单",
        "Product": "商品",
        "ExportOrder": "出口订单",
        "OnlineOrder": "线上订单",
        "AssetUnit": "商铺与设备单元",
        "RepairTicket": "报修工单",
        "DispatchWorkOrder": "外勤派单任务",
        "WorkItem": "协作待办",
    }

    _COMMON_FIELD_ZH: dict[str, str] = {
        "order_id": "订单编号",
        "customer_id": "客户",
        "org": "所属组织",
        "amount_total": "订单总额",
        "paid_amount": "已收金额",
        "amount": "金额",
        "price": "金额",
        "ai_risk_note": "风控备注",
        "arrival_note": "到场说明",
        "technician_note": "维修说明",
        "parts_replaced": "更换配件",
        "technician_name": "指派维修工",
        "delivery_id": "发货单号",
        "invoice_id": "发票编号",
        "payment_id": "收款单号",
        "return_id": "退货单号",
        "allocation_id": "核销单号",
        "store_id": "门店编号",
        "unit_code": "单元编号",
        "unit_id": "所属单元",
        "ticket_id": "工单编号",
        "item_id": "任务编号",
        "status": "状态",
        "priority": "优先级",
        "channel": "渠道",
        "level": "客户等级",
        "tax_id": "税号",
        "phone": "联系电话",
        "name": "名称",
        "credit_limit": "信用额度",
        "ai_churn_risk": "流失风险",
        "region": "区域",
        "due_date": "到期日",
        "due_days": "账期天数",
        "created_at": "创建时间",
        "updated_at": "更新时间",
        "reason": "原因说明",
        "resolution": "处理结论",
        "description": "说明",
        "summary": "任务摘要",
        "claimed_by": "经办人",
        "assignee_actor_id": "指定经办人",
    }

    _COMMON_ENUM_ZH: dict[str, str] = {
        "urgent": "紧急",
        "normal": "普通",
        "low": "低",
        "high": "高",
        "shop": "商铺",
        "equipment": "设备",
        "bank_transfer": "银行转账",
        "wire": "电汇",
        "alipay": "支付宝",
        "wechat": "微信支付",
        "card": "刷卡",
        "cash": "现金",
        "direct": "直营",
        "franchise": "加盟",
        "online": "线上",
        "VIP": "VIP大客户",
        "GOLD": "金牌客户",
        "STANDARD": "标准客户",
        "HQ": "总部",
    }

    def _entity_field_specs(self, ecls: type[Any]) -> dict[str, dict[str, Any]]:
        return {
            fname: {
                "type": str(fmeta.base_type.__name__ if isinstance(fmeta.base_type, type) else fmeta.base_type),
                "nullable": fmeta.nullable,
                "masked": fname in ecls.__oo_masked__,
                "rls": fname in ecls.__oo_rls__,
                "ref_target": fmeta.ref_target.__name__ if isinstance(fmeta.ref_target, type) else fmeta.ref_target,
                "description": fmeta.description or self._COMMON_FIELD_ZH.get(fname, ""),
            }
            for fname, fmeta in ecls.__oo_fields__.items()
        }

    def _ref_pk_map(self) -> dict[str, str]:
        return {ename: ecls.primary_key_name() for ename, ecls in self.runtime.ontology.entities.items()}

    def _work_item_types(self) -> set[str]:
        return {
            ename
            for ename, ecls in self.runtime.ontology.entities.items()
            if issubclass(ecls, WorkItem)
        }

    def _entity_display_label(self, ecls: type[Any]) -> str:
        if ecls is WorkItem:
            return "协作待办"
        doc = (inspect.getdoc(ecls) or "").strip()
        if doc and any("\u4e00" <= ch <= "\u9fff" for ch in doc):
            head = doc.splitlines()[0].strip()
            for sep in ("：", ":", "。", "；", ";", "（", "("):
                if sep in head:
                    head = head.split(sep, 1)[0].strip()
            if head and len(head) <= 20:
                return head
            if head:
                return head[:19] + "…"
        return self._COMMON_ENTITY_ZH.get(ecls.__name__, ecls.__name__)

    def _entity_labels_map(self) -> dict[str, str]:
        return {
            ename: self._entity_display_label(ecls)
            for ename, ecls in self.runtime.ontology.entities.items()
        }

    def _all_field_labels_map(self) -> dict[str, dict[str, str]]:
        out: dict[str, dict[str, str]] = {}
        for ename, ecls in self.runtime.ontology.entities.items():
            out[ename] = {
                fname: (str(fmeta.description or "").strip() or self._COMMON_FIELD_ZH.get(fname, fname))
                for fname, fmeta in ecls.__oo_fields__.items()
            }
        return out

    def _enrich_post_commit_dispatches(
        self,
        dispatched: Sequence[Mapping[str, Any]],
        raw_diffs: Sequence[Mapping[str, Any]],
    ) -> list[dict[str, Any]]:
        """Query live post-commit status of dispatched/created WorkItems so committed cards show real outcomes."""
        wi_types = self._work_item_types()
        ordered_ids: list[str] = []
        by_id: dict[str, dict[str, Any]] = {}
        for d in dispatched:
            iid = str(d.get("item_id") or "")
            if iid:
                ordered_ids.append(iid)
                by_id[iid] = dict(d)
        for diff in raw_diffs:
            if str(diff.get("op") or "") == "CREATE" and str(diff.get("entity_type") or "") in wi_types:
                iid = str(diff.get("entity_id") or "")
                if iid and iid not in by_id:
                    after = dict(diff.get("after") or {})
                    ordered_ids.append(iid)
                    by_id[iid] = {
                        "item_id": iid,
                        "to_target": str(after.get("to_target") or ""),
                        "operation": str(after.get("operation") or ""),
                        "status": str(after.get("status") or "OPEN"),
                    }
        if not ordered_ids:
            return []
        enriched: list[dict[str, Any]] = []
        with self.runtime._session_factory() as session:
            for iid in ordered_ids:
                entry = dict(by_id[iid])
                wi = session.get(WorkItem, iid)
                if wi is not None:
                    entry["work_item_status"] = str(getattr(wi, "status", "") or "")
                    entry["to_target"] = str(getattr(wi, "to_target", "") or entry.get("to_target") or "")
                    entry["operation"] = str(getattr(wi, "operation", "") or entry.get("operation") or "")
                    entry["summary"] = str(getattr(wi, "summary", "") or "")
                    res_text = str(getattr(wi, "resolution", "") or "")
                    if res_text:
                        entry["resolution"] = res_text
                enriched.append(entry)
        return enriched

    def _format_object_label(self, ecls: type[Any], row: Mapping[str, Any]) -> str:
        pk_name = ecls.primary_key_name()
        pk_str = str(row.get(pk_name) or "")
        masked = ecls.__oo_masked__
        rls_cols = ecls.__oo_rls__
        skip_names = {
            pk_name,
            "status",
            "rls_scope",
            "org",
            "created_at",
            "updated_at",
            "payload",
            "result_payload",
            "description",
            "reason",
            "cancel_reason",
            "resolution",
        }
        _NAME_HINTS = ("name", "title", "label", "company", "department", "plan_name", "item_name", "material_name")
        _NOISY_LABEL_SUFFIXES = ("_note", "_notes", "_reason", "_remark", "_remarks", "_comment")

        def _is_preferred_name(fn: str) -> bool:
            fl = fn.lower()
            return any(tok in fl for tok in _NAME_HINTS)

        ordered_fields = sorted(
            ecls.__oo_fields__.items(),
            key=lambda kv: (0 if _is_preferred_name(kv[0]) else 1),
        )
        parts: list[str] = []
        for fname, fmeta in ordered_fields:
            if (
                fname in skip_names
                or fname in masked
                or fname in rls_cols
                or fmeta.ref_target
                or fname.lower().endswith(_NOISY_LABEL_SUFFIXES)
            ):
                continue
            val = row.get(fname)
            if val is None or val == "" or isinstance(val, (dict, list, bool, int, float, Decimal)):
                continue
            sval = str(val).strip()
            if not sval or sval == pk_str:
                continue
            sval = self._COMMON_ENUM_ZH.get(sval, self._COMMON_ENUM_ZH.get(sval.lower(), sval))
            if sval in parts:
                continue
            parts.append(sval[:24])
            if len(parts) >= 2:
                break
        if parts and pk_str:
            return f"{' · '.join(parts)} ({pk_str})"
        return pk_str

    def _resolve_ref_labels_for_rows(
        self,
        ecls: type[Any],
        rows: list[dict[str, Any]],
    ) -> dict[str, dict[str, str]]:
        """Batch-resolve human-readable labels for non-masked Ref[T] fields under current Actor RLS."""
        if self.surface == "public" or not rows:
            return {}
        masked = ecls.__oo_masked__
        out: dict[str, dict[str, str]] = {}
        for fname, fmeta in ecls.__oo_fields__.items():
            if fname in masked or not fmeta.ref_target:
                continue
            target_name = fmeta.ref_target.__name__ if isinstance(fmeta.ref_target, type) else str(fmeta.ref_target)
            target_cls = self.runtime.ontology.entities.get(target_name)
            if target_cls is None:
                continue
            fk_vals = sorted(
                {str(r.get(fname)) for r in rows if r.get(fname) is not None and str(r.get(fname)).strip() != ""}
            )
            if not fk_vals:
                continue
            target_pk = target_cls.primary_key_name()
            try:
                proxies = (
                    self.sdk.objects(target_cls)
                    .where(**{f"{target_pk}__in": fk_vals})
                    .limit(len(fk_vals) + 20)
                    .all()
                )
            except Exception:
                continue
            mapping: dict[str, str] = {}
            for proxy in proxies:
                trow = proxy.to_dict()
                pk_v = trow.get(target_pk)
                if pk_v is not None:
                    mapping[str(pk_v)] = self._format_object_label(target_cls, trow)
            if mapping:
                out[fname] = mapping
        return out

    def _build_related_tables(self, actual_cls: type[Any], pk_val: Any) -> list[dict[str, Any]]:
        """Discover reverse Ref[T] child entities for ``actual_cls`` and query them under RLS."""
        if self.surface == "public" or pk_val is None or str(pk_val) == "":
            return []
        target_names = {
            cls.__name__
            for cls in actual_cls.__mro__
            if isinstance(cls, type) and cls.__name__ in self.runtime.ontology.entities and cls.__name__ != "WorkItem"
        }
        if not target_names:
            return []

        tables: list[dict[str, Any]] = []
        skip_cols = {"rls_scope", "payload", "result_payload", "_entity_type"}
        for child_name, child_cls in sorted(self.runtime.ontology.entities.items()):
            if child_name == "WorkItem":
                continue
            for fname, fmeta in child_cls.__oo_fields__.items():
                ref_t = fmeta.ref_target.__name__ if isinstance(fmeta.ref_target, type) else fmeta.ref_target
                if not ref_t or str(ref_t) not in target_names:
                    continue
                # Avoid duplicate polymorphic subclass tabs (e.g., ExportOrder inheriting SalesOrder.customer_id)
                inherited_same = False
                for base in child_cls.__mro__[1:]:
                    if (
                        isinstance(base, type)
                        and base.__name__ in self.runtime.ontology.entities
                        and base.__name__ != "WorkItem"
                    ):
                        bmeta = base.__oo_fields__.get(fname)
                        if bmeta is not None:
                            b_ref = bmeta.ref_target.__name__ if isinstance(bmeta.ref_target, type) else bmeta.ref_target
                            if str(b_ref) == str(ref_t):
                                inherited_same = True
                                break
                if inherited_same:
                    continue

                try:
                    proxies = self.sdk.objects(child_cls).where(**{fname: pk_val}).limit(20).all()
                except Exception:
                    continue
                raw_rows = _json_safe([p.to_dict() for p in proxies])
                child_masked = child_cls.__oo_masked__
                is_wi_child = issubclass(child_cls, WorkItem)
                wi_plumbing = (
                    {"reply_role", "operation", "from_role", "to_target", "assignee_actor_id", "created_at"}
                    if is_wi_child
                    else set()
                )
                child_cols = [
                    {
                        "name": cf,
                        "label": str(cm.description or "").strip() or self._COMMON_FIELD_ZH.get(cf, cf),
                        "type": str(cm.base_type.__name__ if isinstance(cm.base_type, type) else cm.base_type),
                        "masked": cf in child_masked,
                        "ref_target": cm.ref_target.__name__ if isinstance(cm.ref_target, type) else cm.ref_target,
                    }
                    for cf, cm in child_cls.__oo_fields__.items()
                    if cf != fname and cf not in skip_cols and cf not in wi_plumbing
                ]
                # Drop duplicate claimed_by if WorkItem already has technician_name with same display value
                if is_wi_child and any(c["name"] == "technician_name" for c in child_cols):
                    child_cols = [c for c in child_cols if c["name"] != "claimed_by"]
                # Keep status right after PK in child tables too
                st_idx = next((i for i, c in enumerate(child_cols) if c["name"] == "status"), None)
                if st_idx is not None and st_idx > 1:
                    child_cols.insert(1, child_cols.pop(st_idx))
                safe_rows = [
                    {k: ("***" if k in child_masked else v) for k, v in r.items()}
                    for r in raw_rows
                ]
                child_ref_labels = self._resolve_ref_labels_for_rows(child_cls, safe_rows)
                if is_wi_child:
                    act_lbls = self._actor_labels_map()
                    if act_lbls:
                        child_ref_labels["claimed_by"] = act_lbls
                    has_any_receipt = any(
                        isinstance(r.get("result_payload"), Mapping) and len(r.get("result_payload") or {}) > 0
                        for r in raw_rows
                    )
                    if has_any_receipt:
                        child_cols.append(
                            {
                                "name": "_receipt_summary",
                                "label": "回执详情",
                                "type": "str",
                                "masked": False,
                                "ref_target": None,
                            }
                        )
                        for sr, rr in zip(safe_rows, raw_rows):
                            rp = rr.get("result_payload")
                            if isinstance(rp, Mapping) and rp:
                                rf_labels = self._work_item_result_field_labels(rr)
                                parts = [
                                    f"{rf_labels.get(k, k)}：{v}"
                                    for k, v in rp.items()
                                    if v not in (None, "", {}, [])
                                ]
                                sr["_receipt_summary"] = " · ".join(parts)
                            else:
                                sr["_receipt_summary"] = ""
                tables.append(
                    {
                        "entity_type": child_name,
                        "label": self._entity_display_label(child_cls),
                        "ref_field": fname,
                        "primary_key_field": child_cls.primary_key_name(),
                        "columns": child_cols,
                        "rows": safe_rows,
                        "count": len(safe_rows),
                        "ref_labels": child_ref_labels,
                    }
                )
        tables.sort(key=lambda t: (0 if t["count"] > 0 else 1, t["entity_type"]))
        return tables

    def _collect_work_item_receipts(self, actual_cls: type[Any], pk_val: Any) -> list[dict[str, Any]]:
        """Collect completed/rejected child WorkItem receipts linked to this Entity (for top callout & smart form prefill)."""
        if self.surface == "public" or issubclass(actual_cls, WorkItem) or pk_val is None or str(pk_val) == "":
            return []
        target_names = {
            cls.__name__
            for cls in actual_cls.__mro__
            if isinstance(cls, type) and cls.__name__ in self.runtime.ontology.entities and cls.__name__ != "WorkItem"
        }
        if not target_names:
            return []
        act_lbls = self._actor_labels_map()
        role_lbls = self._role_labels_map()
        flat_fld_labels: dict[str, str] = {}
        for fld_map in self._all_field_labels_map().values():
            for k, v in fld_map.items():
                if k not in flat_fld_labels and v != k:
                    flat_fld_labels[k] = v

        receipts: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for child_name, child_cls in sorted(self.runtime.ontology.entities.items()):
            if child_name == "WorkItem" or not issubclass(child_cls, WorkItem):
                continue
            for fname, fmeta in child_cls.__oo_fields__.items():
                ref_t = fmeta.ref_target.__name__ if isinstance(fmeta.ref_target, type) else fmeta.ref_target
                if not ref_t or str(ref_t) not in target_names:
                    continue
                try:
                    proxies = self.sdk.objects(child_cls).where(**{fname: pk_val}).limit(20).all()
                except Exception:
                    continue
                for proxy in proxies:
                    row = _json_safe(proxy.to_dict())
                    iid = str(row.get("item_id") or "")
                    st = str(row.get("status") or "")
                    if not iid or iid in seen_ids or st not in ("COMPLETED", "REJECTED"):
                        continue
                    rp = row.get("result_payload") if isinstance(row.get("result_payload"), Mapping) else {}
                    res_text = str(row.get("resolution") or "").strip()
                    if not rp and not res_text:
                        continue
                    seen_ids.add(iid)
                    rf_labels = self._work_item_result_field_labels(row)
                    fields_out: list[dict[str, Any]] = []
                    for rk, rv in rp.items():
                        if rv in (None, "", {}, []):
                            continue
                        fields_out.append(
                            {
                                "key": str(rk),
                                "label": str(rf_labels.get(str(rk)) or flat_fld_labels.get(str(rk)) or rk),
                                "value": rv,
                            }
                        )
                    claimed = str(row.get("claimed_by") or "")
                    to_tgt = str(row.get("to_target") or "")
                    receipts.append(
                        {
                            "item_id": iid,
                            "status": st,
                            "to_target": to_tgt,
                            "to_target_label": str(role_lbls.get(to_tgt) or to_tgt),
                            "claimed_by": claimed,
                            "claimed_by_label": str(act_lbls.get(claimed) or row.get("technician_name") or ""),
                            "resolution": res_text,
                            "fields": fields_out,
                            "raw_result_payload": dict(rp),
                            "created_at": str(row.get("created_at") or ""),
                        }
                    )
        receipts.sort(key=lambda r: r.get("created_at") or "", reverse=True)
        return receipts

    def _entity_filter_facets(self, ecls: type[Any]) -> list[dict[str, Any]]:
        """Build quick-filter facet descriptors (status transitions & closed-domain choices) for table cards."""
        facets: list[dict[str, Any]] = []
        seen_fields: set[str] = set()
        masked = ecls.__oo_masked__
        if ecls.__oo_transitions__:
            st_field = ecls.__oo_status_field__
            if st_field not in masked:
                fmeta = ecls.__oo_fields__.get(st_field)
                facets.append(
                    {
                        "field": st_field,
                        "label": (fmeta.description if fmeta and fmeta.description else "状态"),
                        "values": list(ecls.__oo_transitions__.keys()),
                    }
                )
                seen_fields.add(st_field)
        inv_choices = self.runtime.ontology._infer_invariant_choices()
        for fname, fmeta in ecls.__oo_fields__.items():
            if fname in seen_fields or fname in masked:
                continue
            vals = list(fmeta.choices) if fmeta.choices else list(inv_choices.get(fname, ()))
            if vals and len(vals) <= 8:
                facets.append(
                    {
                        "field": fname,
                        "label": (fmeta.description if fmeta.description else fname),
                        "values": vals,
                    }
                )
                seen_fields.add(fname)
        return facets

    def _domain_pk_to_entity(self) -> dict[str, str]:
        """Map unambiguous non-WorkItem primary key field names to their root domain Entity name."""
        pk_candidates: dict[str, set[str]] = {}
        for ename, ecls in self.runtime.ontology.entities.items():
            if issubclass(ecls, WorkItem):
                continue
            pk_name = ecls.primary_key_name()
            root = ecls
            for base in ecls.__mro__[1:]:
                if (
                    isinstance(base, type)
                    and base.__name__ in self.runtime.ontology.entities
                    and not issubclass(base, WorkItem)
                    and base.primary_key_name() == pk_name
                ):
                    root = base
            pk_candidates.setdefault(pk_name, set()).add(root.__name__)
        return {pk: next(iter(names)) for pk, names in pk_candidates.items() if len(names) == 1}

    def _work_item_payload_link_intents(
        self,
        item: Mapping[str, Any],
        *,
        exclude_keys: set[str] | None = None,
    ) -> list[CardActionIntent]:
        """Detect referenced domain entities inside ``WorkItem.payload`` and emit 1-click jump buttons."""
        payload = item.get("payload")
        if not isinstance(payload, Mapping) or not payload:
            return []
        pk_to_entity = self._domain_pk_to_entity()
        excluded = exclude_keys or set()
        intents: list[CardActionIntent] = []
        seen: set[tuple[str, str]] = set()
        for k, v in payload.items():
            if k in excluded or k not in pk_to_entity:
                continue
            if v is None or not isinstance(v, (str, int)) or str(v).strip() == "":
                continue
            ent_name = pk_to_entity[k]
            sval = str(v).strip()
            if (ent_name, sval) in seen:
                continue
            seen.add((ent_name, sval))
            ent_cls = self.runtime.ontology.entities.get(ent_name)
            ent_label = self._entity_display_label(ent_cls) if ent_cls is not None else ent_name
            intents.append(
                CardActionIntent(
                    id=f"jump_payload_{ent_name}_{sval}",
                    label=f"查看关联 {ent_label} ({sval})",
                    style="secondary",
                    execution=CardExecution(
                        tool="query_objects",
                        params={"session_id": self.session_id, "entity": ent_name, "where": {k: sval}},
                    ),
                    fallback_prompt=f"查看关联 {ent_name} ({sval}) 详情",
                )
            )
        return intents

    @staticmethod
    def _friendly_error(exc: Exception, field_labels: Mapping[str, str] | None = None) -> tuple[str, str]:
        import re

        raw_code = str(getattr(exc, "code", type(exc).__name__))
        raw_msg = str(exc)
        low = raw_msg.lower()
        if "unique constraint failed" in low or "integrityerror" in low:
            return (
                "DUPLICATE_KEY",
                "编号或唯一字段已存在，无法重复创建（请更换编号，或留空由系统自动生成）。",
            )
        if "not null constraint failed" in low:
            return ("MISSING_REQUIRED_FIELD", "缺少必填字段，请补全后重试。")

        flat_fld_labels = dict(field_labels or {})

        _val_zh = {
            "shop": "商铺",
            "equipment": "设备",
            "low": "低",
            "normal": "普通",
            "urgent": "紧急",
            "high": "高",
            "open": "待处理",
            "dispatched": "已派单",
            "in_progress": "处理中",
            "resolved": "已完工",
            "closed": "已关单",
            "cancelled": "已取消",
            "draft": "草稿",
            "confirmed": "已确认",
        }
        m_inv = re.search(r"Invalid\s+([a-zA-Z0-9_]+)\s+['\"]([^'\"]*)['\"];\s*expected one of\s*\(([^)]+)\)", raw_msg)
        if m_inv:
            fname, bad_val, opts_raw = m_inv.group(1), m_inv.group(2), m_inv.group(3)
            flbl = flat_fld_labels.get(fname, fname)
            opts = [o.strip().strip("'\"") for o in opts_raw.split(",") if o.strip()]
            opts_zh = " / ".join(_val_zh.get(o, o) for o in opts)
            return raw_code, f"「{flbl}」填写了不支持的值「{bad_val}」，请从有效选项中选择：{opts_zh}。"

        m_req = re.search(r"requires a non-empty\s+([a-zA-Z0-9_]+)", raw_msg)
        if m_req:
            fname = m_req.group(1)
            flbl = flat_fld_labels.get(fname, fname)
            return raw_code, f"请填写必填项「{flbl}」后再提交。"

        m_blank = re.search(r"([a-zA-Z0-9_]+)\s+must not be blank", raw_msg)
        if m_blank:
            fname = m_blank.group(1)
            flbl = flat_fld_labels.get(fname, fname)
            return raw_code, f"「{flbl}」不能为空，请补充填写后再提交。"

        return raw_code, raw_msg

    def _query_ref_options(self, entity_name: str, limit: int = 100) -> list[dict[str, str]]:
        """Query RLS-governed, masked-safe dropdown options for a Ref[TargetEntity] parameter."""
        if self.surface == "public":
            return []
        ecls = self.runtime.ontology.entities.get(entity_name)
        if ecls is None:
            return []
        pk_name = ecls.primary_key_name()
        masked = ecls.__oo_masked__
        try:
            proxies = self.sdk.objects(ecls).limit(limit).all()
        except Exception:
            return []
        options: list[dict[str, str]] = []
        for proxy in proxies:
            row = proxy.to_dict()
            pk_val = row.get(pk_name)
            if pk_val is None:
                continue
            pk_str = str(pk_val)
            friendly = self._format_object_label(ecls, row)
            options.append({"value": pk_str, "label": friendly})
        return options

    def _enrich_action_schema(self, raw_schema: Mapping[str, Any] | None, aspec: Any) -> dict[str, Any]:
        """Enrich an action JSON Schema with M2 Ref dropdown options, choices, auto-ID, and Chinese labels."""
        schema: dict[str, Any] = json.loads(json.dumps(raw_schema or {}))
        if aspec is None:
            return schema
        props = schema.get("properties")
        if not isinstance(props, dict):
            return schema
        req_list = list(schema.get("required") or [])
        hints = self.runtime.ontology.infer_action_param_hints(aspec)
        for pname, h in hints.items():
            prop = props.get(pname)
            if not isinstance(prop, dict):
                continue
            if h.get("description") and not prop.get("description"):
                prop["description"] = str(h["description"])
            if h.get("choices") and "enum" not in prop:
                prop["enum"] = list(h["choices"])
            if h.get("auto_id"):
                prop["x-oo-auto-generated"] = True
                prop["x-oo-auto-prefix"] = str(h["auto_id"].get("prefix") or "")
                if pname in req_list:
                    req_list.remove(pname)
            ref_ent = h.get("ref_entity")
            if ref_ent and self.surface != "public":
                prop["x-oo-ref-entity"] = str(ref_ent)
                prop["x-oo-options"] = self._query_ref_options(str(ref_ent))
            if h.get("advanced"):
                prop["x-oo-advanced"] = True

        # Enrich personnel / assignee parameters from Runtime ActorDirectory (dropdown options)
        if self.surface == "role":
            dispatched_targets = [
                tgt
                for tgt, _ in self.runtime.ontology._extract_workitem_dispatches(aspec.fn)
                if tgt in self.runtime.ontology.roles or tgt in self.runtime.ontology.agent_interfaces
            ]
            for pname, prop in props.items():
                if not isinstance(prop, dict) or "x-oo-options" in prop or "enum" in prop:
                    continue
                low = pname.lower()
                is_actor_id_param = low == "assignee_actor_id" or low.endswith("_actor_id")
                is_person_name_param = low in (
                    "technician_name",
                    "assignee_name",
                    "operator_name",
                    "handler_name",
                    "worker_name",
                    "engineer_name",
                    "staff_name",
                )
                if not (is_actor_id_param or (is_person_name_param and dispatched_targets)):
                    continue
                cand_actors = []
                if dispatched_targets:
                    for tgt in dispatched_targets:
                        cand_actors.extend(self.runtime.actors.list(target_name=tgt))
                if not cand_actors and is_actor_id_param:
                    cand_actors = self.runtime.actors.list()
                if cand_actors:
                    workloads = self._active_actor_workloads()
                    prop["x-oo-ref-entity"] = "__actor__"

                    def _fmt_actor_opt(a: Any) -> str:
                        cnt = workloads.get(a.actor_id, 0)
                        return f"{a.display_name}（当前在办 {cnt} 单）" if cnt > 0 else f"{a.display_name}（空闲）"

                    if is_actor_id_param:
                        prop["x-oo-options"] = [
                            {"value": a.actor_id, "label": _fmt_actor_opt(a)}
                            for a in cand_actors
                        ]
                    else:
                        prop["x-oo-options"] = [
                            {"value": a.display_name, "label": _fmt_actor_opt(a)}
                            for a in cand_actors
                        ]
        if "required" in schema:
            schema["required"] = req_list
        return schema

    def _fill_auto_id_params(self, action_name: str, action_params: dict[str, Any]) -> dict[str, Any]:
        """Auto-generate omitted/blank creation primary keys declared or inferred by M2."""
        aspec = self.runtime.ontology.actions.get(action_name)
        if aspec is None:
            return action_params
        hints = self.runtime.ontology.infer_action_param_hints(aspec)
        filled = dict(action_params)
        for pname, h in hints.items():
            auto_info = h.get("auto_id")
            if not auto_info:
                continue
            raw_val = filled.get(pname)
            if raw_val is None or (isinstance(raw_val, str) and not raw_val.strip()):
                ecls = self.runtime.ontology.entities.get(str(auto_info["entity"]))
                if ecls is not None:
                    filled[pname] = self.runtime.generate_next_id(ecls, prefix=str(auto_info.get("prefix") or ""))
        return filled

    def _available_entity_actions(
        self,
        ecls: type[Any],
        pk_val: Any,
        item: Mapping[str, Any] | None = None,
        work_item_receipts: Sequence[Mapping[str, Any]] = (),
    ) -> list[dict[str, Any]]:
        pk_name = ecls.primary_key_name()
        role_spec = self.runtime.ontology.roles.get(self.actor.role)
        transitions = ecls.__oo_transitions__
        status_field = ecls.__oo_status_field__
        cur_status = str(item.get(status_field) or "") if item is not None else ""
        legal_next = set(transitions.get(cur_status, ())) if (transitions and cur_status) else None
        is_terminal = bool(transitions and cur_status and not legal_next)
        is_work_item = issubclass(ecls, WorkItem)
        wi_to_target = str(item.get("to_target") or "") if (is_work_item and item is not None) else ""
        wi_from_role = str(item.get("from_role") or "") if (is_work_item and item is not None) else ""
        wi_assignee = str(item.get("assignee_actor_id") or "") if (is_work_item and item is not None) else ""
        wi_claimed_by = str(item.get("claimed_by") or "") if (is_work_item and item is not None) else ""
        out: list[dict[str, Any]] = []
        seen_names: set[str] = set()
        target_mro_names = {
            cls.__name__
            for cls in ecls.__mro__
            if isinstance(cls, type) and cls.__name__ in self.runtime.ontology.entities
        }
        for aspec in self.runtime.ontology.actions.values():
            if not self.runtime.ontology.is_role_allowed(self.actor.role, aspec, role_spec=role_spec):
                continue
            prefill_map: dict[str, Any] = {pk_name: pk_val}
            if aspec.entity_cls is ecls:
                if is_work_item and self.actor.role != "admin":
                    if aspec.method_name in ("start", "release", "complete", "reject") and wi_to_target and self.actor.role != wi_to_target:
                        continue
                    if aspec.method_name in ("start", "release", "complete", "reject") and wi_assignee and self.actor.actor_id != wi_assignee:
                        continue
                    if (
                        aspec.method_name in ("release", "complete", "reject")
                        and cur_status == "IN_PROGRESS"
                        and wi_claimed_by
                        and self.actor.actor_id != wi_claimed_by
                    ):
                        continue
                    if aspec.method_name == "cancel" and self.actor.role not in (wi_from_role, wi_to_target):
                        continue
                if legal_next is not None:
                    target_states = _infer_action_target_states(aspec.fn, status_field)
                    if target_states is not None and not (target_states & legal_next):
                        continue
                if cur_status:
                    guarded_states = _infer_allowed_guard_states(aspec.fn, status_field, target_var="self")
                    if guarded_states is not None and cur_status not in guarded_states:
                        continue
            elif aspec.entity_cls is None and not is_terminal:
                if aspec.service_cls is not None:
                    svc_s = self.runtime.ontology.services.get(aspec.service_cls.__name__)
                    op_s = svc_s.operations.get(aspec.method_name or "") if svc_s else None
                    if (
                        op_s is not None
                        and op_s.public
                        and self.actor.role != "admin"
                        and (role_spec is None or aspec.name not in role_spec.allowed_actions)
                    ):
                        continue
                if _is_creation_method(aspec.method_name or aspec.name):
                    # Surface child-creation Service.@op on parent Entity detail cards when an input param references Ref[ThisEntity]
                    # (never surface an op that creates ThisEntity itself!)
                    if is_work_item:
                        continue
                    hints = self.runtime.ontology.infer_action_param_hints(aspec)
                    if any(
                        str((h.get("auto_id") or {}).get("entity") or "") in target_mro_names
                        for h in hints.values()
                    ):
                        continue
                    sem = self.runtime.ontology._extract_action_semantics(
                        aspec, {k: v for k, v in self.runtime.ontology.entities.items() if k != "WorkItem"}
                    )
                    if any(c_ent in target_mro_names for c_ent, _ in sem.get("creates", ())):
                        continue
                    matched_ref_param = next(
                        (
                            pname
                            for pname, h in hints.items()
                            if str(h.get("ref_entity") or "") in target_mro_names
                        ),
                        None,
                    )
                    if not matched_ref_param:
                        continue
                    prefill_map = {matched_ref_param: pk_val}
                    for rls_k in ecls.__oo_rls__:
                        if rls_k in aspec.params_model.model_fields and item is not None and item.get(rls_k) is not None:
                            prefill_map[rls_k] = item.get(rls_k)
                else:
                    if pk_name not in aspec.params_model.model_fields:
                        continue
                    if cur_status:
                        guarded_states = _infer_allowed_guard_states(
                            aspec.fn, status_field, entity_name=ecls.__name__
                        )
                        if guarded_states is not None and cur_status not in guarded_states:
                            continue
            else:
                continue
            if aspec.name in seen_names:
                continue
            seen_names.add(aspec.name)
            destructive = _is_destructive_method(aspec.method_name)
            desc = aspec.description
            if is_work_item and aspec.method_name in ("start", "release", "complete", "reject", "cancel"):
                _wi_descs = {
                    "start": "开始处理待办",
                    "release": "释放待办",
                    "complete": "标记待办完成",
                    "reject": "驳回待办",
                    "cancel": "取消待办",
                }
                if not desc or not any("\u4e00" <= ch <= "\u9fff" for ch in desc):
                    desc = _wi_descs[aspec.method_name]
            enriched_schema = self._enrich_action_schema(aspec.json_schema(), aspec)
            suggested_params: dict[str, Any] = {}
            latest_ok_receipt = next((r for r in work_item_receipts if r.get("status") == "COMPLETED"), None)
            if latest_ok_receipt and aspec.entity_cls is ecls:
                raw_rp = latest_ok_receipt.get("raw_result_payload") or {}
                r_fields = latest_ok_receipt.get("fields") or []
                schema_props = (enriched_schema or {}).get("properties") or {}
                for pname in schema_props:
                    if pname in prefill_map:
                        continue
                    if pname in raw_rp and raw_rp[pname] not in (None, ""):
                        val_str = str(raw_rp[pname]).strip()
                        # If the receipt also carries extra non-empty fields not present as separate params, append cleanly
                        extra_parts = [
                            f"{rf['label']}：{rf['value']}"
                            for rf in r_fields
                            if rf["key"] != pname and rf["key"] not in schema_props and rf["value"] not in (None, "")
                        ]
                        if extra_parts and isinstance(raw_rp[pname], str):
                            val_str = f"{val_str}（{'；'.join(extra_parts)}）"
                        suggested_params[pname] = val_str
            action_entry: dict[str, Any] = {
                "action": aspec.name,
                "description": desc,
                "style": "danger" if destructive else "primary",
                "requires_confirm": destructive,
                "prefill": prefill_map,
                "input_schema": enriched_schema,
            }
            if suggested_params:
                action_entry["suggested_params"] = suggested_params
            out.append(action_entry)
        return out

    def _work_item_card_extras(
        self,
        ecls: type[Any],
        item: Mapping[str, Any] | None,
    ) -> tuple[str | None, list[CardActionIntent]]:
        if not issubclass(ecls, WorkItem) or item is None:
            return None, []
        # Always provide 1-click deep-links for domain entities referenced inside WorkItem.payload
        direct_ref_fields = {
            fname
            for fname, fmeta in ecls.__oo_fields__.items()
            if fmeta.ref_target and item.get(fname) not in (None, "")
        }
        extras: list[CardActionIntent] = self._work_item_payload_link_intents(item, exclude_keys=direct_ref_fields)

        to_target = str(item.get("to_target") or "")
        status = str(item.get("status") or "")
        item_id = str(item.get("item_id") or "")
        if self.actor.role == "admin" or not to_target or self.actor.role == to_target:
            return None, extras
        if status not in ("OPEN", "IN_PROGRESS"):
            return None, extras

        notice = (
            f"当前协作待办已指派给「{to_target}」处理，本岗位无权直接开工、完成或驳回；"
            "请返回关联业务单据操作，或等待对方回传。"
        )
        if self.mode == "sandbox" and to_target in self.runtime.ontology.agent_interfaces and item_id:
            notice += "（当前为沙盘模式，可使用下方「沙盘模拟外部回执」演练对方反馈。）"
            if status == "OPEN":
                extras.append(
                    CardActionIntent(
                        id=f"sim_start_{item_id}",
                        label=f"🧪 沙盘模拟「{to_target}」接单开工",
                        style="secondary",
                        execution=CardExecution(
                            tool="work_items",
                            params={
                                "session_id": self.session_id,
                                "op": "sandbox_simulate_start",
                                "item_id": item_id,
                            },
                        ),
                        fallback_prompt=f"在沙盘模式下模拟 {to_target} 接单开工 {item_id}",
                    )
                )
            extras.append(
                CardActionIntent(
                    id=f"sim_complete_{item_id}",
                    label=f"🧪 沙盘模拟「{to_target}」回传完工",
                    style="primary",
                    execution=CardExecution(
                        tool="work_items",
                        params={
                            "session_id": self.session_id,
                            "op": "sandbox_simulate_complete",
                            "item_id": item_id,
                        },
                    ),
                    fallback_prompt=f"在沙盘模式下模拟 {to_target} 回传完工 {item_id}",
                    requires_confirm=True,
                )
            )
            extras.append(
                CardActionIntent(
                    id=f"sim_reject_{item_id}",
                    label=f"🧪 沙盘模拟「{to_target}」拒单",
                    style="danger",
                    execution=CardExecution(
                        tool="work_items",
                        params={
                            "session_id": self.session_id,
                            "op": "sandbox_simulate_reject",
                            "item_id": item_id,
                        },
                    ),
                    fallback_prompt=f"在沙盘模式下模拟 {to_target} 拒单 {item_id}",
                    requires_confirm=True,
                )
            )
        return notice, extras

    def summary(self) -> dict[str, Any]:
        if self.surface == "public":
            write_ops, readonly_ops = self._public_surface_ops()
            out_pub: dict[str, Any] = {
                "ontology_name": self.runtime.ontology.name,
                "ontology_label": self._ontology_display_label(),
                "factory": self.resolved_factory,
                "mode": self.mode,
                "surface": "public",
                "db_url": self.runtime.db_url,
                "ephemeral_in_memory": self.ephemeral_in_memory,
                "actor": {
                    "actor_id": self.actor.actor_id,
                    "display_name": self.actor_display_name,
                    "role": self.actor.role,
                    "rls_tags": dict(self.actor.rls_tags),
                    "unmasked": False,
                },
                "role_summary": {
                    "name": "__public__",
                    "description": "External public surface via RuntimeGateway",
                    "allowed_actions": sorted(op["name"] for op in write_ops),
                    "readonly_services": [f"{op['service']}.{op['operation']}" for op in readonly_ops],
                    "public_services": sorted(self.runtime.ontology.public_services.keys()),
                    "public_roles": sorted(self.runtime.ontology.public_roles.keys()),
                    "sop_names": [],
                },
                "open_work_items_count": 0,
                "clock_now": self._card_clock_now(),
            }
            if self.emit_cards:
                out_pub["card"] = self._build_role_workbench_card()
            return out_pub

        if self.surface == "mailbox":
            aspec = self.runtime.ontology.agent_interfaces.get(self.actor.role)
            inbox = self.sdk.work_items.open(to_target=self.actor.role)
            out_mb: dict[str, Any] = {
                "ontology_name": self.runtime.ontology.name,
                "ontology_label": self._ontology_display_label(),
                "surface": "mailbox",
                "ontology_aware": False,
                "factory": self.resolved_factory,
                "mode": self.mode,
                "db_url": self.runtime.db_url,
                "ephemeral_in_memory": self.ephemeral_in_memory,
                "actor": {
                    "actor_id": self.actor.actor_id,
                    "display_name": self.actor_display_name,
                    "role": self.actor.role,
                    "rls_tags": dict(self.actor.rls_tags),
                    "unmasked": False,
                },
                "target_summary": {
                    "name": self.actor.role,
                    "display_name": self._display_label_from_doc(aspec.description if aspec else "", self.actor.role),
                    "description": aspec.description if aspec else self.actor.role,
                    "trust": aspec.trust if aspec else "organ",
                },
                "open_work_items_count": len(inbox),
                "clock_now": self._card_clock_now(),
            }
            if self.emit_cards:
                out_mb["card"] = self._build_mailbox_workbench_card()
            return out_mb

        role_spec = self.runtime.ontology.roles.get(self.actor.role)
        inbox = self.sdk.work_items.open(
            to_target=None if self.actor.role == "admin" else self.actor.role
        )
        out: dict[str, Any] = {
            "ontology_name": self.runtime.ontology.name,
            "factory": self.resolved_factory,
            "mode": self.mode,
            "db_url": self.runtime.db_url,
            "ephemeral_in_memory": self.ephemeral_in_memory,
            "actor": {
                "actor_id": self.actor.actor_id,
                "display_name": self.actor_display_name,
                "role": self.actor.role,
                "rls_tags": dict(self.actor.rls_tags),
                "unmasked": self.actor.unmasked,
            },
            "role_summary": {
                "name": self.actor.role,
                "description": role_spec.description if role_spec else "System administrator",
                "allowed_actions": sorted(t["name"] for t in self.sdk.tools()),
                "sop_names": [s.name for s in role_spec.sops] if role_spec else [],
            },
            "open_work_items_count": len(inbox),
            "clock_now": self.runtime.clock.now.isoformat(),
        }
        if self.emit_cards:
            out["card"] = self._build_role_workbench_card()
        return out

    def get_role_handbook(self) -> dict[str, Any]:
        if self.surface == "mailbox":
            aspec = self.runtime.ontology.agent_interfaces.get(self.actor.role)
            out_mb: dict[str, Any] = {
                "ontology_name": self.runtime.ontology.name,
                "ontology_label": self._ontology_display_label(),
                "surface": "mailbox",
                "ontology_aware": False,
                "actor": {
                    "actor_id": self.actor.actor_id,
                    "role": self.actor.role,
                    "rls_tags": dict(self.actor.rls_tags),
                },
                "target": {
                    "name": self.actor.role,
                    "display_name": self._display_label_from_doc(aspec.description if aspec else "", self.actor.role),
                    "description": aspec.description if aspec else self.actor.role,
                    "trust": aspec.trust if aspec else "organ",
                },
                "tools": [],
                "entities": {},
                "readonly_services": [],
                "readonly_agents": [],
            }
            if self.emit_cards:
                out_mb["card"] = self._build_mailbox_workbench_card()
            return out_mb
        if self.surface == "public":
            write_ops, readonly_ops = self._public_surface_ops()
            out_pub: dict[str, Any] = {
                "ontology_name": self.runtime.ontology.name,
                "surface": "public",
                "actor": {
                    "actor_id": self.actor.actor_id,
                    "role": self.actor.role,
                    "rls_tags": dict(self.actor.rls_tags),
                },
                "role": {
                    "name": "__public__",
                    "description": "External public surface via RuntimeGateway (internal Entities encapsulated)",
                    "can_delegate_to": sorted(self.runtime.ontology.public_roles.keys()),
                    "sops": [],
                },
                "tools": [
                    {"name": op["name"], "description": op["description"], "inputSchema": op["input_schema"]}
                    for op in write_ops
                ],
                "readonly_internal_services": readonly_ops,
                "entities": {},
                "readonly_services": [],
                "readonly_agents": [],
            }
            if self.emit_cards:
                out_pub["card"] = self._build_role_workbench_card()
            return out_pub

        if self.surface == "mailbox":
            aspec = self.runtime.ontology.agent_interfaces.get(self.actor.role)
            inbox = self.sdk.work_items.open(to_target=self.actor.role)
            out_mb: dict[str, Any] = {
                "ontology_name": self.runtime.ontology.name,
                "ontology_label": self._ontology_display_label(),
                "surface": "mailbox",
                "ontology_aware": False,
                "factory": self.resolved_factory,
                "mode": self.mode,
                "db_url": self.runtime.db_url,
                "ephemeral_in_memory": self.ephemeral_in_memory,
                "actor": {
                    "actor_id": self.actor.actor_id,
                    "display_name": self.actor_display_name,
                    "role": self.actor.role,
                    "rls_tags": dict(self.actor.rls_tags),
                    "unmasked": False,
                },
                "target_summary": {
                    "name": self.actor.role,
                    "display_name": self._display_label_from_doc(aspec.description if aspec else "", self.actor.role),
                    "description": aspec.description if aspec else self.actor.role,
                    "trust": aspec.trust if aspec else "organ",
                },
                "open_work_items_count": len(inbox),
                "clock_now": self._card_clock_now(),
            }
            if self.emit_cards:
                out_mb["card"] = self._build_mailbox_workbench_card()
            return out_mb

        role_spec = self.runtime.ontology.roles.get(self.actor.role)
        entities_view: dict[str, Any] = {}
        for ename, ecls in sorted(self.runtime.ontology.entities.items()):
            entities_view[ename] = {
                "primary_key": ecls.primary_key_name(),
                "fields": {
                    fname: {
                        "type": str(fmeta.base_type.__name__ if isinstance(fmeta.base_type, type) else fmeta.base_type),
                        "nullable": fmeta.nullable,
                        "masked": fname in ecls.__oo_masked__,
                        "rls": fname in ecls.__oo_rls__,
                        "ref_target": fmeta.ref_target.__name__ if isinstance(fmeta.ref_target, type) else fmeta.ref_target,
                    }
                    for fname, fmeta in ecls.__oo_fields__.items()
                },
                "transitions": {k: list(v) for k, v in ecls.__oo_transitions__.items()},
            }

        readonly_services: list[dict[str, Any]] = []
        for sname, sspec in sorted(self.runtime.ontology.service_interfaces.items()):
            for op_name, op_spec in sorted(sspec.operations.items()):
                if op_spec.readonly:
                    readonly_services.append(
                        {
                            "service": sname,
                            "operation": op_name,
                            "description": op_spec.description,
                            "input_schema": op_spec.input_model.model_json_schema(),
                        }
                    )

        readonly_agents: list[dict[str, Any]] = []
        for aname, aspec in sorted(self.runtime.ontology.agent_interfaces.items()):
            for sk in aspec.skills:
                if sk.readonly:
                    readonly_agents.append(
                        {
                            "agent": aname,
                            "skill": sk.name,
                            "trust": aspec.trust,
                            "description": sk.description,
                        }
                    )

        out: dict[str, Any] = {
            "ontology_name": self.runtime.ontology.name,
            "actor": {
                "actor_id": self.actor.actor_id,
                "role": self.actor.role,
                "rls_tags": dict(self.actor.rls_tags),
            },
            "role": {
                "name": self.actor.role,
                "description": role_spec.description if role_spec else "System administrator",
                "can_delegate_to": list(role_spec.can_delegate_to) if role_spec else [],
                "sops": [
                    {"name": s.name, "trigger": s.trigger, "instructions": s.instructions}
                    for s in (role_spec.sops if role_spec else ())
                ],
            },
            "tools": self.sdk.tools(),
            "readonly_internal_services": self.sdk.services.list_readonly(),
            "entities": entities_view,
            "readonly_services": readonly_services,
            "readonly_agents": readonly_agents,
        }
        if self.emit_cards:
            out["card"] = self._build_role_workbench_card()
        return out

    def query_objects(self, params: Mapping[str, Any]) -> dict[str, Any]:
        if self.surface == "mailbox":
            raise PermissionDeniedError(
                "Mailbox surface is ontology-unaware and cannot query internal Entities; use work_items only",
                code="MAILBOX_SURFACE_ONTOLOGY_FORBIDDEN",
            )
        if self.surface == "public":
            raise PermissionDeniedError(
                "Direct Entity queries are forbidden on surface='public'; invoke a public Service instead",
                code="PUBLIC_SURFACE_ENTITY_FORBIDDEN",
            )
        raw_entity = params.get("entity")
        if not raw_entity:
            raise ValueError("query_objects requires 'entity'")
        entity_name = str(raw_entity)
        ecls = self.runtime.ontology.entities.get(entity_name)
        if ecls is None:
            raise NotFoundError(
                f"Unknown entity {entity_name!r}; available: {sorted(self.runtime.ontology.entities)}",
                code="UNKNOWN_ENTITY",
            )

        q = self.sdk.objects(ecls)
        where = dict(params.get("where") or {})
        if where:
            q = q.where(**where)

        target_name = entity_name
        for hop in params.get("traverse") or []:
            hop_entity = str(hop["entity"])
            hop_cls = self.runtime.ontology.entities.get(hop_entity)
            if hop_cls is None:
                raise NotFoundError(f"Unknown traverse target entity {hop_entity!r}", code="UNKNOWN_ENTITY")
            q = q.traverse(hop_cls, via=hop.get("via"))
            hop_where = dict(hop.get("where") or {})
            if hop_where:
                q = q.where(**hop_where)
            target_name = hop_entity

        aggregate = params.get("aggregate")
        target_cls = self.runtime.ontology.entities[target_name]
        if aggregate:
            specs: dict[str, tuple[str, str]] = {}
            for out_key, spec in dict(aggregate).items():
                if not isinstance(spec, (list, tuple)) or len(spec) != 2:
                    raise ValueError(
                        f"Aggregate spec for {out_key!r} must be [field_or_star, op], got {spec!r}"
                    )
                specs[str(out_key)] = (str(spec[0]), str(spec[1]))
            agg_result = _json_safe(q.aggregate(**specs))
            out_agg: dict[str, Any] = {"entity": target_name, "aggregate": agg_result}
            if self.emit_cards:
                out_agg["card"] = build_entity_aggregate_card(
                    ontology=self.runtime.ontology.name,
                    session_id=self.session_id,
                    mode="sandbox" if self.mode == "sandbox" else "live",
                    clock_now=self._card_clock_now(),
                    actor=self._card_actor(),
                    entity_type=target_name,
                    applied_filters=where,
                    aggregate_specs=specs,
                    aggregate_result=agg_result,
                    entity_label=self._entity_display_label(target_cls),
                )
            return out_agg

        order_by = list(params.get("order_by") or [])
        if order_by:
            q = q.order_by(*order_by)
        offset = int(params.get("offset") or 0)
        limit = int(params.get("limit") or 50)
        search = str(params.get("search") or "").strip()
        view_mode = str(params.get("view_mode") or "auto")

        total_count: int | None = None
        has_more = False
        ref_labels: dict[str, dict[str, str]] = {}

        if search:
            # Anti-side-channel: search ONLY across non-masked fields + resolved Ref display labels
            raw_pool = _json_safe([proxy.to_dict() for proxy in q.limit(500).all()])
            pool_ref_labels = self._resolve_ref_labels_for_rows(target_cls, raw_pool)
            masked_set = target_cls.__oo_masked__
            needle = search.lower()
            matched: list[dict[str, Any]] = []
            for row in raw_pool:
                hit = False
                for k, v in row.items():
                    if k in masked_set or k in ("_entity_type", "rls_scope"):
                        continue
                    if v is not None and needle in str(v).lower():
                        hit = True
                        break
                    if k in pool_ref_labels and v is not None:
                        disp = pool_ref_labels[k].get(str(v))
                        if disp and needle in disp.lower():
                            hit = True
                            break
                if hit:
                    matched.append(row)
            total_count = len(matched)
            items = matched[offset : offset + limit]
            has_more = (offset + limit) < total_count
            ref_labels = self._resolve_ref_labels_for_rows(target_cls, items)
        else:
            if offset > 0:
                q = q.offset(offset)
            fetched = _json_safe([proxy.to_dict() for proxy in q.limit(limit + 1).all()])
            has_more = len(fetched) > limit
            items = fetched[:limit]
            ref_labels = self._resolve_ref_labels_for_rows(target_cls, items)

        out_q: dict[str, Any] = {"entity": target_name, "count": len(items), "items": items}
        if total_count is not None:
            out_q["total_count"] = total_count
        if self.emit_cards:
            show_detail = (
                len(items) == 1
                and view_mode != "table"
                and not search
                and not order_by
                and offset == 0
            )
            if show_detail:
                actual_cls = self.runtime.ontology.entities.get(str(items[0].get("_entity_type") or ""), target_cls)
                pk_field = actual_cls.primary_key_name()
                wi_notice, wi_extras = self._work_item_card_extras(actual_cls, items[0])
                detail_ref_labels = (
                    ref_labels
                    if actual_cls is target_cls
                    else self._resolve_ref_labels_for_rows(actual_cls, items)
                )
                wi_receipts = self._collect_work_item_receipts(actual_cls, items[0].get(pk_field))
                out_q["card"] = build_entity_detail_card(
                    ontology=self.runtime.ontology.name,
                    ontology_label=self._ontology_display_label(),
                    session_id=self.session_id,
                    mode="sandbox" if self.mode == "sandbox" else "live",
                    clock_now=self._card_clock_now(),
                    actor=self._card_actor(),
                    entity_type=actual_cls.__name__,
                    primary_key_field=pk_field,
                    item=items[0],
                    field_specs=self._entity_field_specs(actual_cls),
                    transitions=actual_cls.__oo_transitions__,
                    status_field=actual_cls.__oo_status_field__,
                    available_actions=self._available_entity_actions(
                        actual_cls,
                        items[0].get(pk_field),
                        items[0],
                        work_item_receipts=wi_receipts,
                    ),
                    ref_pk_map=self._ref_pk_map(),
                    ref_labels=detail_ref_labels,
                    related_tables=self._build_related_tables(actual_cls, items[0].get(pk_field)),
                    work_item_receipts=wi_receipts,
                    notice=wi_notice,
                    extra_interactions=wi_extras,
                    entity_label=self._entity_display_label(actual_cls),
                    entity_labels=self._entity_labels_map(),
                    state_labels=getattr(actual_cls, "__oo_state_labels__", None),
                    role_labels=self._role_labels_map(),
                )
            else:
                out_q["card"] = build_entity_table_card(
                    ontology=self.runtime.ontology.name,
                    ontology_label=self._ontology_display_label(),
                    session_id=self.session_id,
                    mode="sandbox" if self.mode == "sandbox" else "live",
                    clock_now=self._card_clock_now(),
                    actor=self._card_actor(),
                    entity_type=target_name,
                    primary_key_field=target_cls.primary_key_name(),
                    field_specs=self._entity_field_specs(target_cls),
                    rows=items,
                    applied_filters=where,
                    limit=limit,
                    offset=offset,
                    ref_labels=ref_labels,
                    filter_facets=self._entity_filter_facets(target_cls),
                    search=search,
                    order_by=order_by,
                    total_count=total_count,
                    has_more=has_more,
                    entity_label=self._entity_display_label(target_cls),
                    state_labels=getattr(target_cls, "__oo_state_labels__", None),
                    role_labels=self._role_labels_map(),
                )
        return out_q

    def _build_rejected_service_card(
        self,
        action_name: str,
        action_params: Mapping[str, Any],
        exc: Exception,
    ) -> dict[str, Any]:
        aspec = self.runtime.ontology.actions.get(action_name)
        t_kind: Literal["service_op", "entity_action", "external_readonly"] = (
            "service_op" if (aspec is not None and aspec.service_cls is not None) else "entity_action"
        )
        flat_lbls: dict[str, str] = {}
        for fld_map in self._all_field_labels_map().values():
            for k, v in fld_map.items():
                if k not in flat_lbls and v != k:
                    flat_lbls[k] = v
        err_code, err_msg = self._friendly_error(exc, field_labels=flat_lbls)
        return build_service_card(
            ontology=self.runtime.ontology.name,
            session_id=self.session_id,
            mode="sandbox" if self.mode == "sandbox" else "live",
            clock_now=self._card_clock_now(),
            actor=self._card_actor(),
            phase="rejected",
            target_name=action_name,
            target_kind=t_kind,
            readonly=False,
            description=aspec.description if aspec else action_name,
            params=action_params,
            run_id=getattr(exc, "run_id", None),
            error={"code": err_code, "message": err_msg},
            input_schema=self._enrich_action_schema(aspec.json_schema(), aspec) if aspec is not None else None,
            masked_fields=self._all_masked,
            unmasked=self.actor.unmasked,
            role_labels=self._role_labels_map(),
            ontology_label=self._ontology_display_label(),
        )

    def _assert_public_action_allowed(self, action_name: str) -> None:
        if self.surface == "mailbox":
            raise PermissionDeniedError(
                "Mailbox surface is ontology-unaware and cannot invoke domain @actions; use work_items only",
                code="MAILBOX_SURFACE_ONTOLOGY_FORBIDDEN",
            )
        if self.surface != "public":
            return
        aspec = self.runtime.ontology.actions.get(action_name)
        if aspec is None or aspec.service_cls is None:
            raise GovernanceViolationError(
                f"Action {action_name!r} is not a public Service @op and cannot be invoked on surface='public'",
                code="PUBLIC_BOUNDARY_REQUIRED",
            )
        svc_spec = self.runtime.ontology.services.get(aspec.service_cls.__name__)
        op_spec = svc_spec.operations.get(aspec.method_name or "") if svc_spec else None
        if svc_spec is None or not svc_spec.public or op_spec is None or not op_spec.public:
            raise GovernanceViolationError(
                f"Service operation {action_name!r} is private and cannot be invoked on surface='public'",
                code="PUBLIC_BOUNDARY_REQUIRED",
            )

    def invoke_action(self, params: Mapping[str, Any]) -> dict[str, Any]:
        action_name = str(params["action"])
        action_params = dict(params.get("params") or {})
        expected_hash = params.get("expected_params_hash")
        expected_diff_hash = params.get("expected_diff_hash")
        if not expected_hash:
            action_params = self._fill_auto_id_params(action_name, action_params)
        try:
            self._assert_public_action_allowed(action_name)
            if expected_hash:
                actual_hash = compute_params_hash(action_name, action_params)
                if str(expected_hash) != actual_hash:
                    raise GovernanceViolationError(
                        f"Action params hash mismatch for {action_name!r}: expected {expected_hash!r}, got {actual_hash!r}",
                        code="PARAMS_HASH_MISMATCH",
                    )
            before_n = len(self.runtime.dispatch_log)
            res = self.sdk.actions.invoke(
                action_name,
                expected_diff_hash=str(expected_diff_hash) if expected_diff_hash else None,
                **action_params,
            )
        except Exception as exc:
            if self.emit_cards:
                setattr(exc, "_oo_card", self._build_rejected_service_card(action_name, action_params, exc))
            raise
        dispatched = list(self.runtime.dispatch_log[before_n:])
        result_dict = res.model_dump(mode="json")
        if not self.actor.unmasked:
            result_dict = _redact_masked(result_dict, self._all_masked)
        enriched_dispatched = self._enrich_post_commit_dispatches(dispatched, result_dict.get("diff") or ())
        out: dict[str, Any] = {"result": result_dict, "dispatched": enriched_dispatched or dispatched}
        if self.emit_cards:
            aspec = self.runtime.ontology.actions.get(action_name)
            t_kind: Literal["service_op", "entity_action", "external_readonly"] = (
                "service_op" if (aspec is not None and aspec.service_cls is not None) else "entity_action"
            )
            out["card"] = build_service_card(
                ontology=self.runtime.ontology.name,
                session_id=self.session_id,
                mode="sandbox" if self.mode == "sandbox" else "live",
                clock_now=self._card_clock_now(),
                actor=self._card_actor(),
                phase="committed",
                target_name=action_name,
                target_kind=t_kind,
                readonly=False,
                description=aspec.description if aspec else action_name,
                params=action_params,
                return_value=result_dict.get("return_value"),
                run_id=result_dict.get("run_id"),
                raw_diffs=result_dict.get("diff") or (),
                dispatched=enriched_dispatched or dispatched,
                input_schema=self._enrich_action_schema(aspec.json_schema(), aspec) if aspec is not None else None,
                masked_fields=self._all_masked,
                unmasked=self.actor.unmasked,
                ref_pk_map=self._ref_pk_map(),
                work_item_types=self._work_item_types(),
                entity_labels=self._entity_labels_map(),
                field_labels=self._all_field_labels_map(),
                role_labels=self._role_labels_map(),
                ontology_label=self._ontology_display_label(),
            )
        return out

    def dry_run_action(self, params: Mapping[str, Any]) -> dict[str, Any]:
        action_name = str(params["action"])
        action_params = dict(params.get("params") or {})
        form_only = bool(params.get("form_only", False))
        aspec = self.runtime.ontology.actions.get(action_name)
        in_schema = self._enrich_action_schema(aspec.json_schema(), aspec) if aspec is not None else None
        t_kind: Literal["service_op", "entity_action", "external_readonly"] = (
            "service_op" if (aspec is not None and aspec.service_cls is not None) else "entity_action"
        )
        if form_only:
            self._assert_public_action_allowed(action_name)
            if aspec is None:
                raise NotFoundError(f"Unknown action {action_name!r}", code="ACTION_NOT_FOUND")
            out_form: dict[str, Any] = {"form": True, "action": action_name, "input_schema": in_schema}
            if self.emit_cards:
                out_form["card"] = build_service_card(
                    ontology=self.runtime.ontology.name,
                    session_id=self.session_id,
                    mode="sandbox" if self.mode == "sandbox" else "live",
                    clock_now=self._card_clock_now(),
                    actor=self._card_actor(),
                    phase="form",
                    target_name=action_name,
                    target_kind=t_kind,
                    readonly=False,
                    description=aspec.description,
                    params=action_params,
                    input_schema=in_schema,
                    masked_fields=self._all_masked,
                    unmasked=self.actor.unmasked,
                    role_labels=self._role_labels_map(),
                    ontology_label=self._ontology_display_label(),
                )
            return out_form
        action_params = self._fill_auto_id_params(action_name, action_params)
        try:
            self._assert_public_action_allowed(action_name)
            res = self.sdk.actions.dry_run(action_name, **action_params)
        except Exception as exc:
            if self.emit_cards:
                setattr(exc, "_oo_card", self._build_rejected_service_card(action_name, action_params, exc))
            raise
        result_dict = res.model_dump(mode="json")
        if not self.actor.unmasked:
            result_dict = _redact_masked(result_dict, self._all_masked)
        out: dict[str, Any] = {"dry_run": True, "result": result_dict}
        if self.emit_cards:
            out["card"] = build_service_card(
                ontology=self.runtime.ontology.name,
                session_id=self.session_id,
                mode="sandbox" if self.mode == "sandbox" else "live",
                clock_now=self._card_clock_now(),
                actor=self._card_actor(),
                phase="dry_run_preview",
                target_name=action_name,
                target_kind=t_kind,
                readonly=False,
                description=aspec.description if aspec else action_name,
                params=action_params,
                return_value=result_dict.get("return_value"),
                run_id=result_dict.get("run_id"),
                raw_diffs=result_dict.get("diff") or (),
                input_schema=in_schema,
                masked_fields=self._all_masked,
                unmasked=self.actor.unmasked,
                entity_labels=self._entity_labels_map(),
                field_labels=self._all_field_labels_map(),
                role_labels=self._role_labels_map(),
                ontology_label=self._ontology_display_label(),
            )
        return out

    def work_items(self, params: Mapping[str, Any]) -> dict[str, Any]:
        if self.surface == "public":
            raise PermissionDeniedError(
                "Internal WorkItem inbox is forbidden on surface='public'",
                code="PUBLIC_SURFACE_WORKITEM_FORBIDDEN",
            )
        op = str(params["op"])
        if op == "inbox":
            if self.surface == "mailbox":
                to_target = self.actor.role
                items = _json_safe([wi.to_dict() for wi in self.sdk.work_items.active(to_target=to_target)])
                history = _json_safe([wi.to_dict() for wi in self.sdk.work_items.completed(to_target=to_target, only_mine=True)])
                out_mb_ib: dict[str, Any] = {"count": len(items), "items": items, "history": history}
                if self.emit_cards:
                    out_mb_ib["card"] = self._build_mailbox_workbench_card()
                return out_mb_ib
            to_target = params.get("to_target")
            if to_target is None and self.actor.role != "admin":
                to_target = self.actor.role
            items = _json_safe([wi.to_dict() for wi in self.sdk.work_items.open(to_target=to_target)])
            out_ib: dict[str, Any] = {"count": len(items), "items": items}
            if self.emit_cards:
                out_ib["card"] = self._build_role_workbench_card()
            return out_ib

        item_id = params.get("item_id")
        if not item_id:
            raise ValueError(f"work_items op={op!r} requires 'item_id'")
        item_id = str(item_id)

        if op == "get":
            wi = self.sdk.work_items.get(item_id)
            wi_dict = _json_safe(wi.to_dict()) if wi is not None else None
            if self.surface == "mailbox":
                if wi_dict is not None and str(wi_dict.get("to_target") or "") != self.actor.role:
                    raise PermissionDeniedError(
                        f"WorkItem {item_id!r} does not belong to Mailbox target {self.actor.role!r}",
                        code="PERMISSION_DENIED",
                    )
                out_mb_g: dict[str, Any] = {"item": wi_dict}
                if self.emit_cards:
                    out_mb_g["card"] = self._build_mailbox_workbench_card()
                return out_mb_g
            out_g: dict[str, Any] = {"item": wi_dict}
            if self.emit_cards and wi_dict is not None:
                actual_cls = self.runtime.ontology.entities.get(str(wi_dict.get("_entity_type") or ""), WorkItem)
                pk_field = actual_cls.primary_key_name()
                wi_notice, wi_extras = self._work_item_card_extras(actual_cls, wi_dict)
                out_g["card"] = build_entity_detail_card(
                    ontology=self.runtime.ontology.name,
                    session_id=self.session_id,
                    mode="sandbox" if self.mode == "sandbox" else "live",
                    clock_now=self._card_clock_now(),
                    actor=self._card_actor(),
                    entity_type=actual_cls.__name__,
                    primary_key_field=pk_field,
                    item=wi_dict,
                    field_specs=self._entity_field_specs(actual_cls),
                    transitions=actual_cls.__oo_transitions__,
                    status_field=actual_cls.__oo_status_field__,
                    available_actions=self._available_entity_actions(actual_cls, wi_dict.get(pk_field), wi_dict),
                    ref_pk_map=self._ref_pk_map(),
                    ref_labels=self._resolve_ref_labels_for_rows(actual_cls, [wi_dict]),
                    related_tables=self._build_related_tables(actual_cls, wi_dict.get(pk_field)),
                    notice=wi_notice,
                    extra_interactions=wi_extras,
                    entity_label=self._entity_display_label(actual_cls),
                    entity_labels=self._entity_labels_map(),
                )
            return out_g
        if op in ("sandbox_simulate_start", "sandbox_simulate_complete", "sandbox_simulate_reject"):
            if self.mode != "sandbox":
                raise PermissionDeniedError(
                    "沙盘模拟外部协作者回执仅允许在 sandbox 沙盘模式下使用，正式库严格禁止。",
                    code="SANDBOX_ONLY_OPERATION",
                )
            wi = self.sdk.work_items.get(item_id)
            if wi is None:
                raise NotFoundError(f"WorkItem {item_id!r} not found", code="WORK_ITEM_NOT_FOUND")
            wi_dict_pre = _json_safe(wi.to_dict())
            to_target = str(wi_dict_pre.get("to_target") or "")
            if to_target not in self.runtime.ontology.agent_interfaces:
                raise PermissionDeniedError(
                    f"仅允许在沙盘中模拟外部协作者（AgentInterface）回执，目标 {to_target!r} 不是外部协作者。",
                    code="NOT_EXTERNAL_AGENT_TARGET",
                )
            sim_sdk = self.runtime.osdk(
                Actor(
                    actor_id=f"sandbox_sim:{to_target}",
                    role=to_target,
                    rls_tags=dict(self.actor.rls_tags),
                    unmasked=False,
                )
            )
            if op == "sandbox_simulate_start":
                res = sim_sdk.work_items.start(item_id)
            elif op == "sandbox_simulate_complete":
                sim_resolution = str(params.get("resolution") or "沙盘模拟外勤完工回传")
                sim_payload = params.get("result_payload")
                if sim_payload is None:
                    rschema = self._work_item_result_schema(wi_dict_pre)
                    if rschema and isinstance(rschema.get("properties"), dict):
                        auto_rp: dict[str, Any] = {}
                        req_keys = set(rschema.get("required") or [])
                        for rk, rprop in rschema["properties"].items():
                            if rk in req_keys:
                                rtype = rprop.get("type") if isinstance(rprop, dict) else "string"
                                if rtype == "boolean":
                                    auto_rp[rk] = True
                                elif rtype in ("integer", "number"):
                                    auto_rp[rk] = 1
                                else:
                                    auto_rp[rk] = sim_resolution
                        sim_payload = auto_rp
                res = sim_sdk.work_items.complete(
                    item_id,
                    resolution=sim_resolution,
                    result_payload=sim_payload,
                )
            else:
                res = sim_sdk.work_items.reject(
                    item_id,
                    reason=str(params.get("reason") or "沙盘模拟外部拒单"),
                    result_payload=params.get("result_payload"),
                )
            out_sim: dict[str, Any] = {
                "simulated_as": to_target,
                "result": res.model_dump(mode="json"),
            }
            if self.emit_cards:
                wi_after = self.sdk.work_items.get(item_id)
                if wi_after is not None:
                    wi_after_dict = _json_safe(wi_after.to_dict())
                    actual_cls = self.runtime.ontology.entities.get(
                        str(wi_after_dict.get("_entity_type") or ""), WorkItem
                    )
                    pk_field = actual_cls.primary_key_name()
                    wi_notice, wi_extras = self._work_item_card_extras(actual_cls, wi_after_dict)
                    sim_verb = {
                        "sandbox_simulate_start": "接单开工",
                        "sandbox_simulate_complete": "回传完工",
                        "sandbox_simulate_reject": "拒单",
                    }[op]
                    sim_hint = (
                        f"🧪 已在沙盘中模拟外部协作者「{to_target}」{sim_verb}。"
                        "下一步：请点击下方「查看关联…」按钮返回原业务单据，核对并推进后续状态（如开工/完工/关单）。"
                    )
                    combined_notice = f"{sim_hint} {wi_notice}".strip() if wi_notice else sim_hint
                    out_sim["card"] = build_entity_detail_card(
                        ontology=self.runtime.ontology.name,
                        session_id=self.session_id,
                        mode="sandbox",
                        clock_now=self._card_clock_now(),
                        actor=self._card_actor(),
                        entity_type=actual_cls.__name__,
                        primary_key_field=pk_field,
                        item=wi_after_dict,
                        field_specs=self._entity_field_specs(actual_cls),
                        transitions=actual_cls.__oo_transitions__,
                        status_field=actual_cls.__oo_status_field__,
                        available_actions=self._available_entity_actions(
                            actual_cls, wi_after_dict.get(pk_field), wi_after_dict
                        ),
                        ref_pk_map=self._ref_pk_map(),
                        ref_labels=self._resolve_ref_labels_for_rows(actual_cls, [wi_after_dict]),
                        related_tables=self._build_related_tables(actual_cls, wi_after_dict.get(pk_field)),
                        notice=combined_notice,
                        extra_interactions=wi_extras,
                        entity_label=self._entity_display_label(actual_cls),
                        entity_labels=self._entity_labels_map(),
                    )
            return out_sim
        if self.surface == "mailbox":
            if op == "cancel":
                raise PermissionDeniedError(
                    "Mailbox surface cannot cancel WorkItems; use 'reject' to return a task to the sender",
                    code="MAILBOX_SURFACE_ONTOLOGY_FORBIDDEN",
                )
            wi_chk = self.sdk.work_items.get(item_id)
            if wi_chk is not None and str(wi_chk.get("to_target") or "") != self.actor.role:
                raise PermissionDeniedError(
                    f"WorkItem {item_id!r} does not belong to Mailbox target {self.actor.role!r}",
                    code="PERMISSION_DENIED",
                )
        if op == "start":
            res = self.sdk.work_items.start(item_id)
            out_s: dict[str, Any] = {"result": res.model_dump(mode="json")}
            if self.emit_cards:
                out_s["card"] = self._build_role_workbench_card()
            return out_s
        if op == "release":
            res = self.sdk.work_items.release(item_id)
            out_rel: dict[str, Any] = {"result": res.model_dump(mode="json")}
            if self.emit_cards:
                out_rel["card"] = self._build_role_workbench_card()
            return out_rel
        if op == "complete":
            res = self.sdk.work_items.complete(
                item_id,
                resolution=str(params.get("resolution") or ""),
                result_payload=params.get("result_payload"),
            )
            out_c: dict[str, Any] = {"result": res.model_dump(mode="json")}
            if self.emit_cards:
                out_c["card"] = self._build_role_workbench_card()
            return out_c
        if op == "reject":
            res = self.sdk.work_items.reject(
                item_id,
                reason=str(params.get("reason") or ""),
                result_payload=params.get("result_payload"),
            )
            out_r: dict[str, Any] = {"result": res.model_dump(mode="json")}
            if self.emit_cards:
                out_r["card"] = self._build_role_workbench_card()
            return out_r
        if op == "cancel":
            res = self.sdk.work_items.cancel(item_id, reason=str(params.get("reason") or ""))
            out_x: dict[str, Any] = {"result": res.model_dump(mode="json")}
            if self.emit_cards:
                out_x["card"] = self._build_role_workbench_card()
            return out_x
        raise ValueError(f"Unsupported work_items op {op!r}")

    def call_readonly_service(self, params: Mapping[str, Any]) -> dict[str, Any]:
        if self.surface == "mailbox":
            raise PermissionDeniedError(
                "Mailbox surface is ontology-unaware and cannot call ontology services; use work_items only",
                code="MAILBOX_SURFACE_ONTOLOGY_FORBIDDEN",
            )
        service = str(params["service"])
        operation = str(params["operation"])
        svc_params = dict(params.get("params") or {})
        form_only = bool(params.get("form_only", False))
        desc = f"{service}.{operation}"
        t_kind: Literal["service_op", "external_readonly"] = "external_readonly"
        in_schema: dict[str, Any] | None = None
        ret_field_labels: dict[str, str] = {}

        if self.surface == "public":
            svc_spec = self.runtime.ontology.services.get(service)
            if svc_spec is None:
                raise NotFoundError(f"Unknown public Service {service!r}", code="UNKNOWN_SERVICE")
            if not svc_spec.public:
                raise GovernanceViolationError(
                    f"Service {service!r} is private (public=False) and cannot be invoked on surface='public'",
                    code="PUBLIC_BOUNDARY_REQUIRED",
                )
            op_spec = svc_spec.operations.get(operation)
            if op_spec is None or not op_spec.public:
                raise GovernanceViolationError(
                    f"Public Service operation {service}.{operation} is private and cannot be invoked on surface='public'",
                    code="PUBLIC_BOUNDARY_REQUIRED",
                )
            if not op_spec.readonly:
                raise ValueError(
                    f"Public Service {service}.{operation} is not a readonly @op; use invoke_action instead"
                )
            desc = op_spec.description
            t_kind = "service_op"
            in_schema = op_spec.input_schema()
            ret_field_labels = _extract_return_field_labels(op_spec.return_type)
            if form_only:
                resp_f: dict[str, Any] = {"form": True, "service": service, "operation": operation, "input_schema": in_schema}
                if self.emit_cards:
                    resp_f["card"] = build_service_card(
                        ontology=self.runtime.ontology.name,
                        session_id=self.session_id,
                        mode="sandbox" if self.mode == "sandbox" else "live",
                        clock_now=self._card_clock_now(),
                        actor=self._card_actor(),
                        phase="form",
                        target_name=f"{service}.{operation}",
                        target_kind=t_kind,
                        readonly=True,
                        description=desc,
                        params=svc_params,
                        input_schema=in_schema,
                        masked_fields=self._all_masked,
                        unmasked=False,
                    )
                return resp_f
            assert self.gateway is not None
            gw_res = self.gateway.invoke_service(service, operation, **svc_params)
            out = gw_res.result
        elif service in self.runtime.ontology.services:
            svc_spec = self.runtime.ontology.services[service]
            op_spec = svc_spec.operations.get(operation)
            if op_spec is None or not op_spec.readonly:
                raise ValueError(
                    f"Internal Service {service}.{operation} is not a readonly @op; use invoke_action instead"
                )
            desc = op_spec.description
            t_kind = "service_op"
            in_schema = op_spec.input_schema()
            ret_field_labels = _extract_return_field_labels(op_spec.return_type)
            if form_only:
                resp_f = {"form": True, "service": service, "operation": operation, "input_schema": in_schema}
                if self.emit_cards:
                    resp_f["card"] = build_service_card(
                        ontology=self.runtime.ontology.name,
                        session_id=self.session_id,
                        mode="sandbox" if self.mode == "sandbox" else "live",
                        clock_now=self._card_clock_now(),
                        actor=self._card_actor(),
                        phase="form",
                        target_name=f"{service}.{operation}",
                        target_kind=t_kind,
                        readonly=True,
                        description=desc,
                        params=svc_params,
                        input_schema=in_schema,
                        masked_fields=self._all_masked,
                        unmasked=self.actor.unmasked,
                    )
                return resp_f
            out = self.sdk.services.invoke(service, operation, **svc_params)
        else:
            if service in self.runtime.ontology.service_interfaces:
                op_s = self.runtime.ontology.service_interfaces[service].operations.get(operation)
                if op_s is not None:
                    desc = op_s.description
                    in_schema = op_s.input_model.model_json_schema()
            if form_only:
                resp_f = {"form": True, "service": service, "operation": operation, "input_schema": in_schema}
                if self.emit_cards:
                    resp_f["card"] = build_service_card(
                        ontology=self.runtime.ontology.name,
                        session_id=self.session_id,
                        mode="sandbox" if self.mode == "sandbox" else "live",
                        clock_now=self._card_clock_now(),
                        actor=self._card_actor(),
                        phase="form",
                        target_name=f"{service}.{operation}",
                        target_kind=t_kind,
                        readonly=True,
                        description=desc,
                        params=svc_params,
                        input_schema=in_schema,
                        masked_fields=self._all_masked,
                        unmasked=self.actor.unmasked,
                    )
                return resp_f
            out = self.sdk.call_readonly(service, operation, **svc_params)
        safe_out = _json_safe(out)
        resp: dict[str, Any] = {"service": service, "operation": operation, "result": safe_out}
        if self.emit_cards:
            resp["card"] = build_service_card(
                ontology=self.runtime.ontology.name,
                session_id=self.session_id,
                mode="sandbox" if self.mode == "sandbox" else "live",
                clock_now=self._card_clock_now(),
                actor=self._card_actor(),
                phase="readonly_result",
                target_name=f"{service}.{operation}",
                target_kind=t_kind,
                readonly=True,
                description=desc,
                params=svc_params,
                return_value=safe_out,
                return_field_labels=ret_field_labels,
                input_schema=in_schema,
                masked_fields=self._all_masked,
                unmasked=self.actor.unmasked,
            )
        return resp

    def world_ops(self, params: Mapping[str, Any]) -> dict[str, Any]:
        op = str(params["op"])
        if op == "ledger":
            limit = int(params.get("limit") or 50)
            # Fetch a slightly wider window when filtering by role/actor so limit stays meaningful.
            raw_entries = self.sdk.ledger(limit=min(limit * 4, 500) if self.actor.role != "admin" else limit)
            filtered: list[dict[str, Any]] = []
            for entry in raw_entries:
                if self.actor.role != "admin":
                    same_actor_or_role = (
                        entry.get("actor_id") == self.actor.actor_id
                        or entry.get("actor_role") == self.actor.role
                    )
                    if not same_actor_or_role:
                        continue
                    entry_rls = {str(k): str(v) for k, v in dict(entry.get("actor_rls_tags") or {}).items()}
                    if entry_rls != dict(self.actor.rls_tags):
                        continue
                clean_entry = dict(entry)
                if not self.actor.unmasked:
                    clean_entry["params"] = _redact_masked(clean_entry.get("params"), self._all_masked)
                    clean_entry["diff"] = _redact_masked(clean_entry.get("diff"), self._all_masked)
                filtered.append(clean_entry)
                if len(filtered) >= limit:
                    break
            return {"count": len(filtered), "entries": _json_safe(filtered)}

        if op == "clock_status":
            return self.runtime.clock.status()

        if op == "sync_wall_clock":
            fired = self.runtime.clock.sync_wall_clock()
            return {
                "clock_now": self.runtime.clock.now.isoformat(),
                "fired": [r.model_dump(mode="json") for r in fired],
            }

        if op == "advance_clock":
            if self.mode != "sandbox" and not self.allow_admin:
                raise PermissionDeniedError(
                    "Manual advance_clock is forbidden in live mode; use sync_wall_clock instead",
                    code="LIVE_CLOCK_ADVANCE_FORBIDDEN",
                )
            seconds = int(params.get("advance_seconds") or 0)
            fired = self.runtime.clock.advance(timedelta(seconds=seconds)) if seconds > 0 else []
            return {
                "clock_now": self.runtime.clock.now.isoformat(),
                "fired": [r.model_dump(mode="json") for r in fired],
            }

        if op in ("list_actors", "register_actor", "update_actor", "disable_actor", "enable_actor"):
            if self.surface == "mailbox":
                raise PermissionDeniedError(
                    "Mailbox surface is ontology-unaware and cannot manage Runtime ActorDirectory",
                    code="MAILBOX_SURFACE_ONTOLOGY_FORBIDDEN",
                )
            if self.surface == "public":
                raise PermissionDeniedError(
                    "Public surface cannot access internal Runtime ActorDirectory",
                    code="PERMISSION_DENIED",
                )
            if op == "list_actors":
                t_name = params.get("target_name")
                t_kind = params.get("target_kind")
                inc_dis = bool(params.get("include_disabled", False))
                recs = self.runtime.actors.list(
                    target_name=str(t_name) if t_name else None,
                    target_kind=t_kind,  # type: ignore[arg-type]
                    include_disabled=inc_dis,
                )
                return {
                    "count": len(recs),
                    "actors": [r.model_dump(mode="json") for r in recs],
                }
            if op == "register_actor":
                d_name = str(params.get("display_name") or "").strip()
                t_name = str(params.get("target_name") or "").strip()
                if not d_name or not t_name:
                    raise ValueError("world_ops op='register_actor' requires 'display_name' and 'target_name'")
                rec = self.runtime.actors.register(
                    display_name=d_name,
                    target_name=t_name,
                    actor_id=str(params["actor_id"]) if params.get("actor_id") else None,
                    actor_type="agent" if str(params.get("actor_type") or "human") == "agent" else "human",
                    target_kind=params.get("target_kind"),  # type: ignore[arg-type]
                    rls_tags=dict(params.get("rls_tags") or {}),
                    external_identity=str(params.get("external_identity") or ""),
                    by_actor=self.actor,
                )
                return {"actor": rec.model_dump(mode="json")}
            aid = str(params.get("actor_id") or "").strip()
            if not aid:
                raise ValueError(f"world_ops op={op!r} requires 'actor_id'")
            if op == "update_actor":
                rec = self.runtime.actors.update(
                    aid,
                    display_name=params.get("display_name"),
                    rls_tags=params.get("rls_tags"),
                    external_identity=params.get("external_identity"),
                    status=params.get("status"),  # type: ignore[arg-type]
                    by_actor=self.actor,
                )
            elif op == "disable_actor":
                rec = self.runtime.actors.disable(aid, by_actor=self.actor)
            else:
                rec = self.runtime.actors.enable(aid, by_actor=self.actor)
            return {"actor": rec.model_dump(mode="json")}

        if op == "pending_organs":
            pending: list[dict[str, Any]] = []
            for target_name, handler in sorted(self.runtime._bindings.items()):
                inner = handler.inner if isinstance(handler, SandboxAdapterGuard) else handler
                if isinstance(inner, OrganAdapter):
                    for cmd in inner.pending_commands:
                        # Enforce RLS visibility: only expose commands whose WorkItem is visible to this Actor
                        if self.actor.role != "admin" and self.sdk.work_items.get(cmd.command_id) is None:
                            continue
                        ctx = cmd.context if self.actor.unmasked else _redact_masked(cmd.context, self._all_masked)
                        pending.append(
                            {
                                "organ": target_name,
                                "channel": inner.channel,
                                "command_id": cmd.command_id,
                                "skill": cmd.skill,
                                "instruction": cmd.instruction,
                                "context": _json_safe(ctx),
                            }
                        )
                elif isinstance(inner, AgentAdapter):
                    for req in inner.pending_requests:
                        if self.actor.role != "admin" and self.sdk.work_items.get(req.request_id) is None:
                            continue
                        ctx = req.payload if self.actor.unmasked else _redact_masked(req.payload, self._all_masked)
                        pending.append(
                            {
                                "organ": target_name,
                                "channel": inner.channel,
                                "command_id": req.request_id,
                                "skill": req.skill,
                                "instruction": req.instruction,
                                "context": _json_safe(ctx),
                            }
                        )
            return {"count": len(pending), "pending": pending}

        if op == "sandbox_intercepts":
            items: list[dict[str, Any]] = []
            for rec in self.runtime.sandbox_intercepted_calls:
                item_id = rec.get("item_id")
                if item_id and self.actor.role != "admin" and self.sdk.work_items.get(str(item_id)) is None:
                    continue
                safe_rec = dict(rec)
                if not self.actor.unmasked:
                    safe_rec["payload"] = _redact_masked(safe_rec.get("payload"), self._all_masked)
                items.append(_json_safe(safe_rec))
            return {
                "sandbox_isolated": self.runtime._sandbox_isolated,
                "count": len(items),
                "intercepted": items,
            }

        if op == "simulate_what_if":
            if self.mode != "sandbox" and not self.allow_admin:
                raise PermissionDeniedError(
                    "simulate_what_if is only permitted in sandbox mode; open a sandbox session first",
                    code="LIVE_WHAT_IF_FORBIDDEN",
                )
            raw_scenarios = params.get("scenarios") or []
            if not raw_scenarios:
                raise ValueError("simulate_what_if requires at least one scenario in 'scenarios'")
            parsed_scenarios = [BrainScenario.model_validate(sc) for sc in raw_scenarios]
            snap_path: str | None = None
            if self.runtime._is_file_sqlite:
                from sqlalchemy.engine.url import make_url

                snap_path = make_url(self.runtime.db_url).database
            resolved_model = resolve_simulation_model(
                model=params.get("model"),
                api_key=params.get("api_key"),
                base_url=params.get("base_url"),
            )
            sim = BrainSimulator(self.runtime.ontology, model=resolved_model, snapshot_db_path=snap_path)
            return sim.run_matrix(parsed_scenarios)

        raise ValueError(f"Unsupported worker world_ops op {op!r}")

    def close(self) -> None:
        self.runtime.close()


def _main() -> int:
    proto_out = sys.stdout
    # Shield the JSON-line IPC channel from any accidental print() inside user code
    sys.stdout = sys.stderr

    def _emit(payload: dict[str, Any]) -> None:
        proto_out.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")
        proto_out.flush()

    worker: M0SessionWorker | None = None
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            cmd = str(req.get("cmd") or "")
            args = req.get("args") or {}

            if cmd == "init":
                worker = M0SessionWorker(args)
                _emit({"ok": True, "data": worker.summary()})
                continue

            if cmd == "shutdown":
                if worker is not None:
                    worker.close()
                _emit({"ok": True, "data": {"closed": True}})
                return 0

            if worker is None:
                raise GovernanceViolationError("M0 worker not initialized", code="WORKER_NOT_INITIALIZED")

            if cmd == "get_role_handbook":
                data = worker.get_role_handbook()
            elif cmd == "query_objects":
                data = worker.query_objects(args)
            elif cmd == "invoke_action":
                data = worker.invoke_action(args)
            elif cmd == "dry_run_action":
                data = worker.dry_run_action(args)
            elif cmd == "work_items":
                data = worker.work_items(args)
            elif cmd == "call_readonly_service":
                data = worker.call_readonly_service(args)
            elif cmd == "world_ops":
                data = worker.world_ops(args)
            else:
                raise ValueError(f"Unknown worker command {cmd!r}")

            _emit({"ok": True, "data": data})
        except Exception as exc:
            err_code = getattr(exc, "code", type(exc).__name__)
            err_payload: dict[str, Any] = {"ok": False, "error": err_code, "message": str(exc)}
            card = getattr(exc, "_oo_card", None)
            if card is not None:
                err_payload["card"] = card
            _emit(err_payload)
            if worker is None:
                # Init failed: exit cleanly after reporting the error
                return 0
    if worker is not None:
        worker.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
