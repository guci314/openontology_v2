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
import inspect
import json
import os
import sys
import textwrap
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
    enforce_runtime_caller_access,
    get_counter_chat,
    resolve_simulation_model,
)
from ..runtime.loader import build_persistent_runtime as _build_persistent_runtime
from ..runtime.security import (
    RESERVED_SYSTEM_ROLES,
    collect_masked_fields,
    json_safe as _json_safe,
    redact_masked_data,
    restore_masked_placeholders,
    sanitize_error_message,
)
from ._identity_roster import build_identity_roster, select_ref_option_price
from ._m0_worker_helpers import (
    _CREATION_METHOD_PREFIXES,
    _DESTRUCTIVE_METHOD_PREFIXES,
    _REASSIGN_METHOD_PREFIXES,
    available_entity_actions as _available_entity_actions_helper,
    enrich_action_schema as _enrich_action_schema_helper,
    extract_return_field_labels as _extract_return_field_labels,
    find_linked_actors as _find_linked_actors,
    format_object_label as _format_object_label_helper,
    format_staged_outbox as _format_staged_outbox_helper,
    friendly_error as _friendly_error_helper,
    handle_actor_ops as _handle_actor_ops,
    handle_binding_ops as _handle_binding_ops,
    handle_counter_ops as _handle_counter_ops,
    infer_action_target_states as _infer_action_target_states,
    infer_allowed_guard_states as _infer_allowed_guard_states,
    is_creation_method as _is_creation_method,
    is_destructive_method as _is_destructive_method,
    managed_public_roles_for_actor as _managed_public_roles_for_actor,
    order_role_entities as _order_role_entities,
    query_ref_options as _query_ref_options_helper,
    redact_masked as _redact_masked,
    resolve_sole_default_human_actor as _resolve_sole_default_human_actor,
    resolve_workitem_payload_field_labels as _resolve_wi_payload_labels,
)
from ._workbench_dashboard import (
    build_role_dashboard as _build_role_dashboard,
    classify_action_style as _classify_action_style,
    compute_row_actions_for_entity as _compute_row_actions_for_entity,
    skill_operation_labels as _skill_operation_labels,
)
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


class M0SessionWorker:
    """Executes Actor-bound OSDK operations against a single loaded ``OntologyRuntime``."""

    def __init__(self, init_cfg: Mapping[str, Any]) -> None:
        self.mode: str = str(init_cfg["mode"])
        self.world_id: str = str(init_cfg.get("world_id") or ("live" if self.mode == "live" else "sandbox"))
        self.session_id: str = str(init_cfg.get("session_id") or "m0_session")
        self.emit_cards: bool = bool(init_cfg.get("emit_cards", True))
        self.allow_admin: bool = bool(init_cfg.get("allow_admin", False))
        self.surface: str = str(init_cfg.get("surface") or "role")
        self._world_display_name: str = str(init_cfg.get("display_name") or "").strip()
        self._sandbox_intercepts_file: Path | None = None
        self._synced_intercept_count: int = 0
        self.runtime, self.resolved_factory, self.ephemeral_in_memory = _build_persistent_runtime(
            str(init_cfg["runtime_module"]),
            factory=init_cfg.get("factory"),
            mode=self.mode,
            db_url=init_cfg.get("db_url"),
            adapter_state_dir=init_cfg.get("adapter_state_dir"),
            instance_id=str(init_cfg.get("instance_id") or "") or None,
            display_name=self._world_display_name or None,
            world_uri=str(init_cfg.get("world_uri") or "") or None,
        )
        # Kernel-level safety net: in sandbox mode, hard-circuit-break ALL external peripheral write adapters
        # even if the runtime module did not define a custom build_sandbox_runtime().
        if self.mode == "sandbox":
            self.runtime.enable_sandbox_isolation(
                allow_readonly=True,
                allow_federated_relay=bool(init_cfg.get("sandbox_relay_db")),
            )
            sb_dir = str(init_cfg.get("adapter_state_dir") or "").strip()
            if sb_dir:
                p_sb = Path(sb_dir)
                if p_sb.is_dir():
                    self._sandbox_intercepts_file = p_sb / "sandbox_intercepts.jsonl"
                    self._load_sandbox_intercepts()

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
        raw_init_rls = {str(k): str(v) for k, v in dict(init_cfg.get("rls_tags") or {}).items()}
        if any(str(v).strip() == "*" for v in raw_init_rls.values()):
            if self.surface in ("public", "mailbox") or not self.allow_admin or raw_role != "admin":
                self.runtime.close()
                raise PermissionDeniedError(
                    "Wildcard rls_tags='*' is forbidden for non-admin sessions",
                    code="WILDCARD_RLS_FORBIDDEN",
                )
        declared_rls_keys = sorted(
            {
                str(col)
                for ecls in self.runtime.ontology.entities.values()
                for col in getattr(ecls, "__oo_rls__", ())
            }
        )
        if raw_init_rls and declared_rls_keys:
            unknown_rls = [k for k in raw_init_rls if k not in declared_rls_keys]
            if unknown_rls:
                self.runtime.close()
                raise GovernanceViolationError(
                    f"数据范围字段名 {unknown_rls} 未在本业务蓝图中声明；有效的数据范围字段为：{declared_rls_keys}。"
                    "如已知实名员工姓名，请直接传入 actor_id（系统将自动绑定该员工对应的数据范围）。",
                    code="UNKNOWN_RLS_TAG_KEY",
                )

        self.gateway: RuntimeGateway | None = None
        self.actor_display_name: str = ""
        self.actor_type: str = "human"
        self._public_role_filter: str = ""
        self._registered_actors_hint: list[dict[str, str]] = []
        self._preview_param_store: dict[str, dict[str, Any]] = {}
        if self.surface == "public":
            if not self.runtime.ontology.public_services and not self.runtime.ontology.public_roles:
                self.runtime.close()
                raise GovernanceViolationError(
                    f"Ontology {self.runtime.ontology.name!r} exposes no public Service or public Role for surface='public'",
                    code="NO_PUBLIC_SURFACE",
                )
            if raw_role and raw_role != "__public__":
                if raw_role not in self.runtime.ontology.public_roles:
                    self.runtime.close()
                    raise GovernanceViolationError(
                        f"Role {raw_role!r} is not a declared public Role in ontology {self.runtime.ontology.name!r}. "
                        f"Available public roles: {sorted(self.runtime.ontology.public_roles.keys())}.",
                        code="PUBLIC_BOUNDARY_REQUIRED",
                    )
                self._public_role_filter = raw_role
            role = "__public__"
            actor_id = str(init_cfg.get("actor_id") or "ext:guest")
            rls_tags = {str(k): str(v) for k, v in dict(init_cfg.get("rls_tags") or {}).items()}
            if self._public_role_filter:
                pr_spec = self.runtime.ontology.public_roles[self._public_role_filter]
                self.actor_display_name = self._display_label_from_doc(pr_spec.description, self._public_role_filter)
            else:
                self.actor_display_name = "公众访客"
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
                self.actor_display_name = self._display_label_from_doc(aspec.description, target_name)
            self.actor = Actor(actor_id=actor_id, role=target_name, rls_tags=rls_tags, unmasked=False)
            self.sdk = self.runtime.osdk(self.actor)
        else:
            role = raw_role
            if role in RESERVED_SYSTEM_ROLES and (role != "admin" or not self.allow_admin):
                self.runtime.close()
                raise PermissionDeniedError(
                    f"Reserved system role {role!r} is forbidden in oo-m0 unless role='admin' with --allow-admin",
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
            if matched is None:
                matched = _resolve_sole_default_human_actor(self.runtime, role, raw_aid, rls_tags)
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
                self.actor_type = str(getattr(matched, "actor_type", "human") or "human")
                self.actor_external_identity = str(getattr(matched, "external_identity", "") or "")
            else:
                self.actor_external_identity = ""
                actor_id = raw_aid or f"m0:{role}"
                if role != "admin" and role in self.runtime.ontology.roles:
                    self.actor_display_name = self._display_label_from_doc(self.runtime.ontology.roles[role].description, role)
                if role != "admin":
                    try:
                        existing = self.runtime.actors.list(
                            target_name=role,
                            target_kind="role",
                            include_disabled=False,
                        )
                        if existing and (
                            not raw_aid
                            or (
                                rls_tags
                                and not any(
                                    all(a.rls_tags.get(rk) == rv for rk, rv in rls_tags.items())
                                    for a in existing
                                )
                            )
                        ):
                            self._registered_actors_hint = [
                                {
                                    "actor_id": a.actor_id,
                                    "display_name": a.display_name,
                                    "actor_type": a.actor_type,
                                }
                                for a in existing
                            ]
                    except Exception:
                        self._registered_actors_hint = []
            self.actor = Actor(actor_id=actor_id, role=role, rls_tags=rls_tags, unmasked=unmasked)
            self.sdk = self.runtime.osdk(self.actor)

        self._all_masked: set[str] = set()
        for ecls in self.runtime.ontology.entities.values():
            self._all_masked.update(ecls.__oo_masked__)

    def _card_actor(self) -> CardActor:
        rls_labels: dict[str, str] = {}
        if self.actor.rls_tags:
            flat_fl = self._all_flat_field_labels()
            for k in self.actor.rls_tags:
                if k in flat_fl and flat_fl[k]:
                    rls_labels[k] = flat_fl[k]
                    continue
                # Majority vote over entities declaring k as an RLS tag (fallback: any field named k),
                # so minor Chinese description wording differences across composed ontologies never leak raw English keys.
                counts: dict[str, int] = {}
                for pass_rls_only in (True, False):
                    for ecls in self.runtime.ontology.entities.values():
                        if pass_rls_only and k not in getattr(ecls, "__oo_rls__", ()):
                            continue
                        fmeta = getattr(ecls, "__oo_fields__", {}).get(k)
                        if fmeta is None:
                            continue
                        desc = str(getattr(fmeta, "description", "") or "").strip()
                        if desc and desc != k:
                            counts[desc] = counts.get(desc, 0) + 1
                    if counts:
                        break
                if counts:
                    rls_labels[k] = max(counts.items(), key=lambda kv: kv[1])[0]
        return CardActor(
            actor_id=self.actor.actor_id,
            role=self.actor.role,
            display_name=self.actor_display_name,
            actor_type="agent" if self.actor_type == "agent" else "human",
            rls_tags=dict(self.actor.rls_tags),
            rls_labels=rls_labels,
        )

    def _actor_labels_map(self) -> dict[str, str]:
        out: dict[str, str] = {}
        try:
            out = {a.actor_id: a.display_name for a in self.runtime.actors.list(include_disabled=True, by_actor=self.actor)}
        except Exception:
            pass
        for rn, rs in self.runtime.ontology.roles.items():
            lbl = self._display_label_from_doc(rs.description, rn)
            out.setdefault(f"human:{rn.lower()}_01", lbl)
            out.setdefault(f"m0:{rn}", lbl)
        for an, asp in self.runtime.ontology.agent_interfaces.items():
            lbl = self._display_label_from_doc(asp.description, an)
            out.setdefault(f"organ:{an.lower()}_01", lbl)
            out.setdefault(f"mailbox:{an}", lbl)
            out.setdefault(f"agent_ext:{an}", lbl)
        if self.actor_display_name:
            out.setdefault(self.actor.actor_id, self.actor_display_name)
        return out

    def _role_labels_map(self) -> dict[str, str]:
        out: dict[str, str] = {"admin": "系统管理员", "__public__": "公开服务台"}
        for rname, rspec in self.runtime.ontology.roles.items():
            out[rname] = self._display_label_from_doc(rspec.description, rname)
        for aname, aspec in self.runtime.ontology.agent_interfaces.items():
            out[aname] = self._display_label_from_doc(aspec.description, aname)
        return out

    def _all_state_labels_map(self) -> dict[str, str]:
        out: dict[str, str] = dict(getattr(WorkItem, "__oo_state_labels__", {}) or {})
        for ecls in self.runtime.ontology.entities.values():
            for st, lbl in getattr(ecls, "__oo_state_labels__", {}).items():
                if st not in out and lbl:
                    out[str(st)] = str(lbl)
        return out

    def _state_labels_by_entity_map(self) -> dict[str, dict[str, str]]:
        return {
            en: {str(k): str(v) for k, v in getattr(ec, "__oo_state_labels__", {}).items() if v}
            for en, ec in self.runtime.ontology.entities.items()
            if getattr(ec, "__oo_state_labels__", None)
        }

    def _choice_labels_by_entity_map(self) -> dict[str, dict[str, dict[str, str]]]:
        out: dict[str, dict[str, dict[str, str]]] = {}
        op_labels = _skill_operation_labels(self.runtime.ontology)
        for en, ec in self.runtime.ontology.entities.items():
            fmap = {fn: dict(fm.choice_labels) for fn, fm in ec.__oo_fields__.items() if getattr(fm, "choice_labels", None)}
            if op_labels and issubclass(ec, WorkItem):
                fmap.setdefault("operation", {}).update(op_labels)
            if fmap:
                out[en] = fmap
        return out

    def _all_flat_choice_labels(self) -> dict[str, dict[str, str]]:
        by_field: dict[str, dict[str, str]] = {}
        st_lbls = self._all_state_labels_map()
        if st_lbls:
            by_field["status"] = dict(st_lbls)
        for ec in self.runtime.ontology.entities.values():
            for fn, fm in ec.__oo_fields__.items():
                cl = getattr(fm, "choice_labels", None)
                if cl:
                    merged = by_field.setdefault(fn, {})
                    for k, v in cl.items():
                        merged.setdefault(str(k), str(v))
        # Standard horizontal protocol universal fallbacks (currency & attestation standing)
        for k, v in (("CNY", "人民币"), ("USD", "美元"), ("EUR", "欧元"), ("HKD", "港币")):
            by_field.setdefault("currency", {}).setdefault(k, v)
        for k, v in (
            ("good_standing", "正常存续"), ("under_audit", "稽查观察中"), ("abnormal", "经营异常"),
            ("sanctioned", "失信惩戒中"), ("blacklisted", "严重违法失信"), ("revoked", "已吊销"),
            ("deregistered", "已注销"), ("cancelled", "已注销"), ("unregistered", "未登记"),
        ):
            by_field.setdefault("standing", {}).setdefault(k, v)
        return by_field

    def _all_flat_field_labels(self) -> dict[str, str]:
        by_key: dict[str, set[str]] = {}
        first_seen: dict[str, str] = {}
        for fld_map in self._all_field_labels_map().values():
            for k, v in fld_map.items():
                if v and v != k:
                    by_key.setdefault(k, set()).add(v)
                    first_seen.setdefault(k, v)
        flat: dict[str, str] = {}
        for k, vals in by_key.items():
            # Avoid letting one entity's specific label (e.g. LabFacility.name="分部名称") hijack
            # other entities' same-named fields (Instrument.name / ClientOrg.name)!
            if len(vals) == 1:
                flat[k] = first_seen[k]
            elif k in self._COMMON_FIELD_ZH:
                flat[k] = self._COMMON_FIELD_ZH[k]
        return flat

    def _action_return_field_labels(self, aspec: Any) -> dict[str, str]:
        lbls = self._all_flat_field_labels()
        if aspec is not None:
            ret_tp = getattr(aspec, "return_type", None)
            if ret_tp is None and aspec.service_cls is not None and aspec.method_name:
                sspec = self.runtime.ontology.services.get(aspec.service_cls.__name__)
                ospec = sspec.operations.get(aspec.method_name) if sspec else None
                ret_tp = ospec.return_type if ospec else None
            lbls.update(_extract_return_field_labels(ret_tp))
        return lbls

    def _action_requires_confirm(self, aspec: Any, ecls: type[Any] | None = None) -> bool:
        if aspec is None:
            return False
        if bool(getattr(aspec, "requires_confirm", False)) or _is_destructive_method(aspec.method_name):
            return True
        if self.runtime.ontology._extract_service_outbox_dispatches(aspec.fn):
            return True
        target_cls = ecls or aspec.entity_cls
        if target_cls is not None and getattr(target_cls, "__oo_transitions__", None):
            transitions = target_cls.__oo_transitions__
            target_states = _infer_action_target_states(aspec.fn, target_cls.__oo_status_field__)
            if target_states:
                # Terminal transitions OR any document approval/state-advancing mutation require preview confirmation
                if any(st in transitions and len(transitions[st]) == 0 for st in target_states):
                    return True
                ent_kind = self.runtime.ontology.resolve_entity_kind(target_cls.__name__)
                if ent_kind == "document" and not issubclass(target_cls, WorkItem):
                    return True
        return False

    def _load_sandbox_intercepts(self) -> None:
        if self._sandbox_intercepts_file is None or not self._sandbox_intercepts_file.is_file():
            return
        try:
            loaded: list[dict[str, Any]] = []
            for raw_ln in self._sandbox_intercepts_file.read_text(encoding="utf-8").splitlines():
                raw_ln = raw_ln.strip()
                if not raw_ln:
                    continue
                obj = json.loads(raw_ln)
                if isinstance(obj, dict):
                    loaded.append(obj)
            if loaded:
                self.runtime.sandbox_intercepted_calls[:] = loaded
                self._synced_intercept_count = len(loaded)
        except Exception:
            pass

    def _sync_sandbox_intercepts(self) -> None:
        if self._sandbox_intercepts_file is None:
            return
        cur = self.runtime.sandbox_intercepted_calls
        if len(cur) > self._synced_intercept_count:
            new_items = cur[self._synced_intercept_count:]
            try:
                by_ent, all_masked = collect_masked_fields(self.runtime.ontology)
                sens_vals = self.runtime._collect_stored_masked_values()
                with self._sandbox_intercepts_file.open("a", encoding="utf-8") as fh:
                    for it in new_items:
                        safe_it = redact_masked_data(
                            _json_safe(it),
                            masked_keys=all_masked,
                            by_entity=by_ent,
                            sensitive_values=sens_vals,
                            match_sensitive_tokens=True,
                        )
                        fh.write(json.dumps(safe_it, ensure_ascii=False, default=str) + "\n")
                try:
                    os.chmod(self._sandbox_intercepts_file, 0o600)
                except OSError:
                    pass
                self._synced_intercept_count = len(cur)
            except OSError:
                pass

    def _format_staged_outbox(self, staged: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        return _format_staged_outbox_helper(
            self.runtime.ontology,
            staged,
            self._all_flat_field_labels(),
            self._display_label_from_doc,
            runtime=self.runtime,
        )

    def _ontology_display_label(self) -> str:
        raw = str(self.runtime.ontology.name or "").strip()
        desc = str(getattr(self.runtime.ontology, "description", "") or "").strip()
        if desc and any("\u4e00" <= ch <= "\u9fff" for ch in desc):
            return self._display_label_from_doc(desc, raw)
        return raw

    _PERSON_ASSIGNEE_NAME_KEYS = frozenset({
        "assignee_name", "handler_name", "operator_name", "technician_name", "worker_name",
        "reviewer_name", "dispatcher_name", "inspector_name", "auditor_name",
        "specialist_name", "doctor_name", "engineer_name", "officer_name", "executor_name",
    })

    @classmethod
    def _is_person_name_key(cls, key: str) -> bool:
        return str(key or "").strip().lower() in cls._PERSON_ASSIGNEE_NAME_KEYS

    def _actor_name_to_id_map(self) -> dict[str, str]:
        try:
            return {
                a.display_name: a.actor_id
                for a in self.runtime.actors.list(include_disabled=True, by_actor=self.actor)
                if a.display_name
            }
        except Exception:
            return {}

    def _infer_workitem_assignee_id(self, wi_obj_or_dict: Any, name_to_id: Mapping[str, str] | None = None) -> str:
        if isinstance(wi_obj_or_dict, Mapping):
            explicit = str(wi_obj_or_dict.get("assignee_actor_id") or "").strip()
            if explicit:
                return explicit
            payload_obj = wi_obj_or_dict.get("payload") if isinstance(wi_obj_or_dict.get("payload"), Mapping) else {}
            lookup = name_to_id if name_to_id is not None else self._actor_name_to_id_map()
            for container in (wi_obj_or_dict, payload_obj):
                for k, v in container.items():
                    if self._is_person_name_key(str(k)):
                        cand = str(v or "").strip()
                        if cand and cand in lookup:
                            return lookup[cand]
            return ""
        explicit = str(getattr(wi_obj_or_dict, "assignee_actor_id", "") or "").strip()
        if explicit:
            return explicit
        payload_obj = getattr(wi_obj_or_dict, "payload", None)
        payload_map = payload_obj if isinstance(payload_obj, Mapping) else {}
        lookup = name_to_id if name_to_id is not None else self._actor_name_to_id_map()
        for k in list(getattr(type(wi_obj_or_dict), "__oo_fields__", {}).keys()):
            if self._is_person_name_key(k):
                cand = str(getattr(wi_obj_or_dict, k, "") or "").strip()
                if cand and cand in lookup:
                    return lookup[cand]
        for k, v in payload_map.items():
            if self._is_person_name_key(str(k)):
                cand = str(v or "").strip()
                if cand and cand in lookup:
                    return lookup[cand]
        return ""

    def _active_actor_workloads(self) -> dict[str, int]:
        """Count active (OPEN/IN_PROGRESS) WorkItems visible to self.actor."""
        counts: dict[str, int] = {}
        try:
            name_to_id = self._actor_name_to_id_map()
            with self.runtime._session_factory() as session:
                rows = session.query(WorkItem).filter(WorkItem.status.in_(("OPEN", "IN_PROGRESS"))).all()
                for wi in rows:
                    if not self.runtime._rls_allows(self.actor, wi):
                        continue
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

    def _sync_live_clock(self, *, persist: bool) -> None:
        """Align live worker clock with wall-clock and cross-process persisted watermark (sandbox untouched)."""
        if self.mode == "live":
            self.runtime.clock.sync_wall_clock(persist=persist)

    def _card_clock_now(self) -> str:
        """Return live wall-clock time (never behind entity created_at) or deterministic sandbox clock."""
        if self.mode == "live":
            now = max(self.runtime.clock.now, datetime.now(timezone.utc))
            return now.isoformat()
        return self.runtime.clock.now.isoformat()

    def _enrich_readonly_schema(self, raw_schema: Mapping[str, Any] | None) -> dict[str, Any]:
        """Enrich readonly query parameter schemas with unambiguous entity choices & Chinese choice_labels."""
        schema: dict[str, Any] = json.loads(json.dumps(raw_schema or {}))
        props = schema.get("properties")
        if not isinstance(props, dict):
            return schema
        # Collect unambiguous choices / choice_labels by field name across ontology entities
        choice_by_field: dict[str, list[tuple[tuple[Any, ...], dict[str, str]]]] = {}
        for ecls in self.runtime.ontology.entities.values():
            for fname, fmeta in ecls.__oo_fields__.items():
                if fmeta.choices and not fmeta.masked:
                    choice_by_field.setdefault(fname, []).append(
                        (tuple(fmeta.choices), dict(getattr(fmeta, "choice_labels", None) or {}))
                    )
        for pname, prop in props.items():
            if not isinstance(prop, dict) or "enum" in prop:
                continue
            cands = choice_by_field.get(pname)
            if cands and len({c[0] for c in cands}) == 1:
                ch_vals, ch_lbls = cands[0]
                if not prop.get("default") == "":
                    prop["enum"] = list(ch_vals)
                else:
                    # Allow empty string ("全部") alongside valid enum choices for optional search filters
                    prop["enum"] = ["", *ch_vals]
                    ch_lbls = {"": "全部", **ch_lbls}
                if ch_lbls:
                    prop["x-oo-choice-labels"] = ch_lbls
        return schema

    def _public_surface_ops(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        write_ops: list[dict[str, Any]] = []
        readonly_ops: list[dict[str, Any]] = []
        seen_write: set[str] = set()
        # When an ontology declares a dedicated human-facing public portal/role alongside B2B
        # machine-to-machine federation protocol providers (sspec.implements), hide federation
        # protocol ops from the anonymous human web portal (they remain 100% live on Gateway/Bus).
        has_human_public_surface = bool(self.runtime.ontology.public_roles) or any(
            (not sspec.implements)
            and any(op.public and not op.is_webhook and not getattr(op, "ui_hidden", False) for op in sspec.operations.values())
            for sspec in self.runtime.ontology.public_services.values()
        )
        for sname, sspec in sorted(self.runtime.ontology.public_services.items()):
            if has_human_public_surface and sspec.implements:
                continue
            for oname, ospec in sorted(sspec.operations.items()):
                if not ospec.public or ospec.is_webhook or getattr(ospec, "ui_hidden", False):
                    continue
                if ospec.readonly:
                    if ospec.roles and not self.runtime.ontology.is_service_op_allowed(self.actor.role, sspec, ospec):
                        continue
                    readonly_ops.append(
                        {
                            "service": sname,
                            "operation": oname,
                            "kind": "public_service",
                            "description": ospec.description,
                            "input_schema": self._enrich_readonly_schema(ospec.input_schema()),
                        }
                    )
                else:
                    aspec = self.runtime.ontology.actions.get(ospec.full_name)
                    if aspec is not None and self.runtime.ontology.is_role_allowed(self.actor.role, aspec):
                        seen_write.add(ospec.full_name)
                        write_ops.append(
                            {
                                "name": ospec.full_name,
                                "kind": "service_op",
                                "description": ospec.description,
                                "input_schema": self._enrich_action_schema(ospec.input_schema(), aspec),
                            }
                        )
        # RFC-0012 Decision 1: surface='public' exposes symbolic public Service ops ONLY;
        # public Role (Provides: AgentInterface) is served exclusively via conversational counter_chat!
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
        all_fmap = self._all_field_labels_map()
        flat_labels: dict[str, str] = {}
        for fld_map in all_fmap.values():
            for k, v in fld_map.items():
                if k not in flat_labels and v != k:
                    flat_labels[k] = v
        pk_to_ent = self._domain_pk_to_entity()
        for wi in active_items:
            rschema = self._work_item_result_schema(wi)
            if rschema:
                wi["_result_schema"] = rschema
                wi["_result_field_labels"] = self._work_item_result_field_labels(wi)
            wi["_payload_field_labels"] = _resolve_wi_payload_labels(
                wi.get("payload") if isinstance(wi.get("payload"), Mapping) else None,
                flat_labels=flat_labels,
                all_field_labels_map=all_fmap,
                pk_to_entity=pk_to_ent,
            )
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
            h["_payload_field_labels"] = _resolve_wi_payload_labels(
                h.get("payload") if isinstance(h.get("payload"), Mapping) else None,
                flat_labels=flat_labels,
                all_field_labels_map=all_fmap,
                pk_to_entity=pk_to_ent,
            )
        history_items.sort(key=lambda w: str(w.get("created_at") or ""), reverse=True)
        disp = self._display_label_from_doc(aspec.description if aspec else "", target_name)
        target_info = {
            "name": target_name,
            "display_name": disp,
            "description": aspec.description if aspec else target_name,
            "trust": aspec.trust if aspec else "organ",
            "protocol": aspec.protocol if aspec else "a2a/v1",
        }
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
            pub_sops: list[dict[str, str]] = []
            pub_desc_parts: list[str] = []
            pub_roles_meta: list[dict[str, str]] = []
            chat_mgr = get_counter_chat(self.runtime)
            for rname, rspec in sorted(self.runtime.ontology.public_roles.items()):
                if self._public_role_filter and rname != self._public_role_filter:
                    continue
                pub_roles_meta.append(
                    {
                        "name": rname,
                        "label": self._display_label_from_doc(rspec.description, rname),
                        "description": rspec.description or rname,
                        "handler_mode": chat_mgr.get_handler_mode(rname, self.actor.rls_tags),
                    }
                )
                if rspec.description:
                    pub_desc_parts.append(rspec.description)
                for s in rspec.sops:
                    pub_sops.append(
                        {
                            "name": s.name,
                            "trigger": s.trigger or "",
                            "instructions": s.instructions or "",
                        }
                    )
            portal_title = (
                self.actor_display_name
                if self._public_role_filter
                else "公开服务台"
            )
            role_info = {
                "name": portal_title,
                "description": "；".join(pub_desc_parts)
                if pub_desc_parts
                else "对外开放服务入口：可直接通过自助服务表单提交，或联系柜台开启对话。",
                "public": True,
                "world_uri": self.runtime.world_uri,
                "world_display_name": self._world_display_name or self._ontology_display_label(),
                "public_roles": pub_roles_meta,
                "can_delegate_to": [],
                "sops": pub_sops,
            }
            card = build_role_card(
                ontology=self.runtime.ontology.name,
                ontology_label=self._ontology_display_label(),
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
            card["title"] = f"{self._world_display_name or self._ontology_display_label()} · {portal_title}"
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
                    if op_s is not None and (
                        op_s.ui_hidden
                        or (
                            op_s.public
                            and self.actor.role != "admin"
                            and (role_spec is None or aspec.name not in role_spec.allowed_actions)
                        )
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
            req_conf = self._action_requires_confirm(aspec)
            write_ops.append(
                {
                    "name": tool["name"],
                    "kind": kind,
                    "description": tool["description"],
                    "requires_confirm": req_conf,
                    "style": _classify_action_style(self.runtime.ontology, aspec),
                    "input_schema": in_schema,
                }
            )

        readonly_ops: list[dict[str, Any]] = []
        scoped_ext_targets = {
            t for r in self.runtime.ontology.roles.values() for t in r.can_delegate_to
        }
        for sname, sspec in sorted(self.runtime.ontology.services.items()):
            svc_lbl = self._display_label_from_doc(sspec.description, sname)
            for oname, ospec in sorted(sspec.operations.items()):
                if not ospec.readonly or getattr(ospec, "ui_hidden", False) or getattr(ospec, "kpi", False):
                    continue
                if not self.runtime.ontology.is_service_op_allowed(self.actor.role, sspec, ospec, role_spec=role_spec):
                    continue
                readonly_ops.append(
                    {
                        "service": sname,
                        "service_label": svc_lbl,
                        "operation": oname,
                        "display_label": self._display_label_from_doc(ospec.description, f"{svc_lbl}·{oname}"),
                        "kind": "internal_service",
                        "description": ospec.description,
                        "input_schema": self._enrich_readonly_schema(ospec.input_schema()),
                    }
                )
        for sname, sspec in sorted(self.runtime.ontology.service_interfaces.items()):
            if (
                self.actor.role != "admin"
                and sname in scoped_ext_targets
                and (role_spec is None or sname not in role_spec.can_delegate_to)
            ):
                continue
            svc_lbl = self._display_label_from_doc(sspec.description, sname)
            for oname, ospec in sorted(sspec.operations.items()):
                if ospec.readonly:
                    readonly_ops.append(
                        {
                            "service": sname,
                            "service_label": svc_lbl,
                            "operation": oname,
                            "display_label": self._display_label_from_doc(ospec.description, f"{svc_lbl}·{oname}"),
                            "kind": "external_service",
                            "description": ospec.description,
                            "input_schema": self._enrich_readonly_schema(ospec.input_schema()),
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
            "world_uri": self.runtime.world_uri,
            "managed_public_roles": _managed_public_roles_for_actor(self.runtime, self.actor),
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
        has_wi_sub = any(n != "WorkItem" and issubclass(c, WorkItem) for n, c in self.runtime.ontology.entities.items())
        for ename, ecls in sorted(self.runtime.ontology.entities.items()):
            if ename == "WorkItem" and has_wi_sub:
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
                st_lbl_map = getattr(ecls, "__oo_state_labels__", {}) or {}
                _steady_non_pending = frozenset(
                    {
                        "active",
                        "normal",
                        "enabled",
                        "effective",
                        "approved",
                        "published",
                        "good_standing",
                        "posted",
                        "cleared",
                        "settled",
                        "issued",
                        "released",
                        "fully_received",
                        "pgi_posted",
                        "bom_active",
                        "mat_active",
                        "mo_settled",
                        "cst_posted",
                        "lot_released",
                        "signed",
                        "paid",
                        "completed",
                        "fulfilled",
                        "delivered",
                        "available",
                    }
                )
                _actionable_pending_tokens = frozenset(
                    {
                        "open",
                        "pending",
                        "draft",
                        "in_progress",
                        "submitted",
                        "waiting",
                        "review",
                        "pending_approval",
                        "pending_review",
                        "dispatched",
                        "assigned",
                        "new",
                        "unpaid",
                        "requested",
                        "created",
                        "queued",
                        "preparing",
                    }
                )
                entity_kind = self.runtime.ontology.resolve_entity_kind(ename)
                cand_states = [
                    s
                    for s in transitions
                    if transitions.get(s) and str(s).lower() not in _steady_non_pending
                ]
                if entity_kind == "master":
                    # Master-data catalog records should not flood pending alerts with normal operational states
                    cand_states = [
                        s
                        for s in cand_states
                        if str(s).lower() in _actionable_pending_tokens
                        or str(st_lbl_map.get(s) or "").startswith(("待", "未", "草稿", "审核", "审批"))
                    ]
                picked = [s for s in init_states if s in cand_states] + [s for s in cand_states if s not in init_states]
                for wf_st in picked:
                    try:
                        p_res = self.sdk.objects(ecls).where(**{st_field: wf_st}).aggregate(c=("*", "count"))
                        p_cnt = int(p_res.get("c") or 0)
                    except Exception:
                        p_cnt = 0
                    if p_cnt > 0:
                        st_lbl_zh = str(st_lbl_map.get(wf_st) or "")
                        st_low = str(wf_st).lower()
                        is_actionable_pending = bool(
                            st_low in _actionable_pending_tokens
                            or st_lbl_zh.startswith(("待", "未", "草稿", "审核", "审批", "处理中", "已派", "已提", "已受", "异常", "挂起"))
                        )
                        pending_summary.append(
                            {
                                "entity": ename,
                                "entity_label": entity_labels_map.get(ename) or ename,
                                "status_field": st_field,
                                "status": wf_st,
                                "status_label": st_lbl_zh,
                                "count": p_cnt,
                                "is_pending": is_actionable_pending,
                            }
                        )

        flat_field_labels = self._all_flat_field_labels()

        role_entities = _order_role_entities(
            self.runtime.ontology,
            role_spec,
            [n for n in sorted(self.runtime.ontology.entities) if not (n == "WorkItem" and has_wi_sub)],
        )
        entity_kinds_map = {
            n: k
            for n in role_entities
            if (k := self.runtime.ontology.resolve_entity_kind(n)) is not None
        }
        entity_modules_map = {
            n: self.runtime.ontology.entity_modules[n]
            for n in role_entities
            if n in self.runtime.ontology.entity_modules
        }
        module_labels_map = {mname: mspec.label for mname, mspec in self.runtime.ontology.modules.items()}
        dashboard_payload = _build_role_dashboard(
            self,
            role_spec,
            write_ops=write_ops,
            readonly_ops=readonly_ops,
            role_entities=role_entities,
            entity_labels=entity_labels_map,
            entity_counts=entity_counts,
            entity_kinds=entity_kinds_map,
            inbox_items=active_items,
            reply_items=_json_safe(reply_items[:20]),
        )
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
            entities=role_entities,
            entity_labels=entity_labels_map,
            dashboard=dashboard_payload,
            entity_counts=entity_counts,
            entity_kinds=entity_kinds_map,
            entity_modules=entity_modules_map,
            module_labels=module_labels_map,
            pending_summary=pending_summary,
            role_display_name=role_disp,
            actor_labels=self._actor_labels_map(),
            role_labels=self._role_labels_map(),
            field_labels=flat_field_labels,
        )

    # Universal domain-agnostic metadata field & enum labels only (vertical business labels belong in M1!)
    _COMMON_FIELD_ZH: dict[str, str] = {
        "org": "所属组织",
        "item_id": "任务编号",
        "status": "状态",
        "priority": "优先级",
        "name": "名称",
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
    }

    def _entity_field_specs(self, ecls: type[Any]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for fname, fmeta in ecls.__oo_fields__.items():
            spec: dict[str, Any] = {
                "type": str(fmeta.base_type.__name__ if isinstance(fmeta.base_type, type) else fmeta.base_type),
                "nullable": fmeta.nullable,
                "masked": fname in ecls.__oo_masked__,
                "rls": fname in ecls.__oo_rls__,
                "ref_target": fmeta.ref_target.__name__ if isinstance(fmeta.ref_target, type) else fmeta.ref_target,
                "description": fmeta.description or self._COMMON_FIELD_ZH.get(fname, ""),
            }
            if getattr(fmeta, "choice_labels", None):
                spec["choice_labels"] = dict(fmeta.choice_labels)
            out[fname] = spec
        return out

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
        return ecls.__name__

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
        op_labels = _skill_operation_labels(self.runtime.ontology)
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
                op_key = str(entry.get("operation") or "")
                if op_key and op_key in op_labels:
                    entry["operation_label"] = op_labels[op_key]
                enriched.append(entry)
        return enriched

    def _format_object_label(self, ecls: type[Any], row: Mapping[str, Any]) -> str:
        return _format_object_label_helper(ecls, row, self._COMMON_ENUM_ZH)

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
                        **({"choice_labels": dict(cm.choice_labels)} if getattr(cm, "choice_labels", None) else {}),
                    }
                    for cf, cm in child_cls.__oo_fields__.items()
                    if cf != fname and cf not in skip_cols and cf not in wi_plumbing
                ]
                # Keep status right after PK in child tables too
                st_idx = next((i for i, c in enumerate(child_cols) if c["name"] == "status"), None)
                if st_idx is not None and st_idx > 1:
                    child_cols.insert(1, child_cols.pop(st_idx))
                safe_rows = [
                    dict(r) if self.actor.unmasked else {k: ("***" if k in child_masked else v) for k, v in r.items()}
                    for r in raw_rows
                ]
                child_ref_labels = self._resolve_ref_labels_for_rows(child_cls, safe_rows)
                if is_wi_child:
                    act_lbls = self._actor_labels_map()
                    if act_lbls:
                        child_ref_labels["claimed_by"] = act_lbls
                    if any(isinstance(r.get("result_payload"), Mapping) and r.get("result_payload") for r in raw_rows):
                        child_cols.append({"name": "_receipt_summary", "label": "回执详情", "type": "str", "masked": False, "ref_target": None})
                        for sr, rr in zip(safe_rows, raw_rows):
                            rp = rr.get("result_payload")
                            if isinstance(rp, Mapping) and rp:
                                rf_labels = self._work_item_result_field_labels(rr)
                                sr["_receipt_summary"] = " · ".join(
                                    f"{rf_labels.get(k, k)}：{'是' if v is True else '否' if v is False else v}"
                                    for k, v in rp.items() if v not in (None, "", {}, [])
                                )
                            else:
                                sr["_receipt_summary"] = ""
                    # Put subclass business fields BEFORE verbose base WorkItem summary so key columns stay visible in 1440px viewports
                    base_wi_fields = set(WorkItem.__oo_fields__.keys())
                    pk_cname = child_cls.primary_key_name()
                    def _wi_col_rank(col: Mapping[str, Any]) -> tuple[int, int]:
                        cn = str(col["name"])
                        if cn == pk_cname:
                            return (0, 0)
                        if cn == "status":
                            return (1, 0)
                        if cn not in base_wi_fields and cn != "_receipt_summary":
                            return (2, 0)
                        if cn == "claimed_by":
                            return (3, 0)
                        if cn == "resolution":
                            return (4, 0)
                        if cn == "_receipt_summary":
                            return (5, 0)
                        if cn == "summary":
                            return (7, 0)
                        return (6, 0)
                    child_cols.sort(key=_wi_col_rank)
                tables.append({
                    "entity_type": child_name, "label": self._entity_display_label(child_cls),
                    "ref_field": fname, "ref_field_label": str(fmeta.description or "").strip() or fname,
                    "primary_key_field": child_cls.primary_key_name(),
                    "columns": child_cols, "rows": safe_rows, "count": len(safe_rows),
                    "ref_labels": child_ref_labels, "state_labels": dict(getattr(child_cls, "__oo_state_labels__", {}) or {}),
                })
        # Disambiguate tab labels when the same child entity has multiple Ref fields pointing here
        ent_tab_counts: dict[str, int] = {}
        for t in tables:
            ent_tab_counts[t["entity_type"]] = ent_tab_counts.get(t["entity_type"], 0) + 1
        for t in tables:
            if ent_tab_counts.get(t["entity_type"], 0) > 1:
                flbl = str(t.get("ref_field_label") or t.get("ref_field") or "").strip()
                if flbl:
                    t["label"] = f"{t['label']}（{flbl}）"
        tables.sort(key=lambda t: (0 if t["count"] > 0 else 1, t["entity_type"], t["ref_field"]))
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

        import re
        def _wi_sort_key(row: Mapping[str, Any]) -> tuple[str, tuple[tuple[int, Any], ...]]:
            ts = str(row.get("updated_at") or row.get("created_at") or "")
            return (ts, tuple((1, int(t)) if t.isdigit() else (0, t) for t in re.split(r"(\d+)", str(row.get("item_id") or ""))))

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
                latest_by_tgt: dict[str, dict[str, Any]] = {}
                for proxy in proxies:
                    row = _json_safe(proxy.to_dict())
                    to_tgt = str(row.get("to_target") or "")
                    prev = latest_by_tgt.get(to_tgt)
                    if prev is None or _wi_sort_key(row) > _wi_sort_key(prev):
                        latest_by_tgt[to_tgt] = row
                for row in latest_by_tgt.values():
                    iid, st = str(row.get("item_id") or ""), str(row.get("status") or "")
                    if not iid or iid in seen_ids or st not in ("COMPLETED", "REJECTED"):
                        continue
                    rp = row.get("result_payload") if isinstance(row.get("result_payload"), Mapping) else {}
                    res_text = str(row.get("resolution") or "").strip()
                    if not rp and not res_text:
                        continue
                    seen_ids.add(iid)
                    rf_labels = self._work_item_result_field_labels(row)
                    fields_out = [{"key": str(rk), "label": str(rf_labels.get(str(rk)) or flat_fld_labels.get(str(rk)) or rk), "value": rv} for rk, rv in rp.items() if rv not in (None, "", {}, [])]
                    claimed, to_tgt = str(row.get("claimed_by") or ""), str(row.get("to_target") or "")
                    receipts.append({"item_id": iid, "status": st, "to_target": to_tgt, "to_target_label": str(role_lbls.get(to_tgt) or to_tgt), "claimed_by": claimed, "claimed_by_label": str(act_lbls.get(claimed) or ""), "resolution": res_text, "fields": fields_out, "raw_result_payload": dict(rp), "created_at": str(row.get("created_at") or ""), "updated_at": str(row.get("updated_at") or "")})
        receipts.sort(key=_wi_sort_key, reverse=True)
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
    def _friendly_error(
        exc: Exception,
        field_labels: Mapping[str, str] | None = None,
        state_labels: Mapping[str, str] | None = None,
        entity_labels: Mapping[str, str] | None = None,
        *,
        is_public: bool = False,
    ) -> tuple[str, str]:
        return _friendly_error_helper(
            exc,
            field_labels=field_labels,
            state_labels=state_labels,
            entity_labels=entity_labels,
            is_public=is_public,
        )

    def _query_ref_options(
        self, entity_name: str, limit: int = 100, *, ref_where: Mapping[str, Any] | None = None,
        price_field: str | None = None, action_context: str = "",
    ) -> list[dict[str, Any]]:
        return _query_ref_options_helper(
            self,
            entity_name,
            limit=limit,
            ref_where=ref_where,
            price_field=price_field,
            action_context=action_context,
        )

    def _enrich_action_schema(self, raw_schema: Mapping[str, Any] | None, aspec: Any) -> dict[str, Any]:
        return _enrich_action_schema_helper(self, raw_schema, aspec)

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
        related_tables: Sequence[Mapping[str, Any]] = (),
    ) -> list[dict[str, Any]]:
        return _available_entity_actions_helper(
            self,
            ecls,
            pk_val,
            item=item,
            work_item_receipts=work_item_receipts,
            related_tables=related_tables,
        )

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

        to_target_disp = self._role_labels_map().get(to_target, to_target)
        notice = (
            f"当前协作待办已指派给「{to_target_disp}」处理，本岗位无权直接开工、完成或驳回；"
            "请返回关联业务单据操作，或等待对方回传。"
        )
        if self.mode == "sandbox" and to_target in self.runtime.ontology.agent_interfaces and item_id:
            notice += "（当前为沙盘模式，可使用下方「沙盘模拟外部回执」演练对方反馈。）"
            if status == "OPEN":
                extras.append(
                    CardActionIntent(
                        id=f"sim_start_{item_id}",
                        label=f"🧪 沙盘模拟「{to_target_disp}」接单开工",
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
                    label=f"🧪 沙盘模拟「{to_target}」回传完成回执",
                    style="primary",
                    execution=CardExecution(
                        tool="work_items",
                        params={
                            "session_id": self.session_id,
                            "op": "sandbox_simulate_complete",
                            "item_id": item_id,
                        },
                    ),
                    fallback_prompt=f"在沙盘模式下模拟 {to_target} 回传完成回执 {item_id}",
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
                    "actor_type": "human",
                    "role": self.actor.role,
                    "rls_tags": dict(self.actor.rls_tags),
                    "unmasked": False,
                },
                "role_summary": {
                    "name": "__public__",
                    "description": "External public surface via RuntimeGateway",
                    "allowed_actions": sorted(op["name"] for op in write_ops),
                    "readonly_services": [f"{op['service']}.{op['operation']}" for op in readonly_ops],
                    "public_services": sorted(
                        sname
                        for sname, sspec in self.runtime.ontology.public_services.items()
                        if any(ospec.public and not ospec.is_webhook for ospec in sspec.operations.values())
                    ),
                    "public_roles": sorted(self.runtime.ontology.public_roles.keys()),
                    "sop_names": [],
                },
                "open_work_items_count": 0,
                "clock_now": self._card_clock_now(),
            }
            if self.emit_cards:
                out_pub["card"] = self._build_role_workbench_card()
            return out_pub

        role_spec = self.runtime.ontology.roles.get(self.actor.role)
        inbox = self.sdk.work_items.open(
            to_target=None if self.actor.role == "admin" else self.actor.role
        )
        out: dict[str, Any] = {
            "ontology_name": self.runtime.ontology.name,
            "ontology_label": self._ontology_display_label(),
            "instance_label": self._world_display_name,
            "world_uri": self.runtime.world_uri,
            "factory": self.resolved_factory,
            "mode": self.mode,
            "db_url": self.runtime.db_url,
            "ephemeral_in_memory": self.ephemeral_in_memory,
            "actor": {
                "actor_id": self.actor.actor_id,
                "display_name": self.actor_display_name,
                "actor_type": "agent" if self.actor_type == "agent" else "human",
                "external_identity": getattr(self, "actor_external_identity", ""),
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
        if self._registered_actors_hint:
            out["registered_actors_hint"] = list(self._registered_actors_hint)
        if self.emit_cards:
            out["card"] = self._build_role_workbench_card()
        return out

    def get_role_handbook(self) -> dict[str, Any]:
        if self.surface != "public":
            enforce_runtime_caller_access(self.runtime, self.actor)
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
        scoped_ext = {t for r in self.runtime.ontology.roles.values() for t in r.can_delegate_to}
        for sname, sspec in sorted(self.runtime.ontology.service_interfaces.items()):
            if (
                self.actor.role != "admin"
                and sname in scoped_ext
                and (role_spec is None or sname not in role_spec.can_delegate_to)
            ):
                continue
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
        if self._registered_actors_hint:
            out["registered_actors_hint"] = list(self._registered_actors_hint)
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
                rel_tables = self._build_related_tables(actual_cls, items[0].get(pk_field))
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
                        actual_cls, items[0].get(pk_field), items[0],
                        work_item_receipts=wi_receipts, related_tables=rel_tables,
                    ),
                    ref_pk_map=self._ref_pk_map(),
                    ref_labels=detail_ref_labels,
                    related_tables=rel_tables,
                    work_item_receipts=wi_receipts,
                    notice=wi_notice,
                    extra_interactions=wi_extras,
                    entity_label=self._entity_display_label(actual_cls),
                    entity_labels=self._entity_labels_map(),
                    state_labels=getattr(actual_cls, "__oo_state_labels__", None),
                    role_labels=self._role_labels_map(),
                    actor_labels=self._actor_labels_map(),
                    unmasked=self.actor.unmasked,
                )
            else:
                tbl_specs = self._entity_field_specs(target_cls)
                if issubclass(target_cls, WorkItem):
                    wi_hide = {"reply_role", "operation", "from_role", "to_target", "assignee_actor_id", "payload", "result_payload", "rls_scope"}
                    tbl_specs = {k: v for k, v in tbl_specs.items() if k not in wi_hide}
                tbl_row_acts: dict[str, list[dict[str, Any]]] = {}
                tbl_create_acts: list[dict[str, Any]] = []
                if not issubclass(target_cls, WorkItem):
                    tbl_row_acts, tbl_create_acts, _ = _compute_row_actions_for_entity(self, target_cls, items)
                out_q["card"] = build_entity_table_card(
                    ontology=self.runtime.ontology.name,
                    ontology_label=self._ontology_display_label(),
                    session_id=self.session_id,
                    mode="sandbox" if self.mode == "sandbox" else "live",
                    clock_now=self._card_clock_now(),
                    actor=self._card_actor(),
                    entity_type=target_name,
                    primary_key_field=target_cls.primary_key_name(),
                    field_specs=tbl_specs,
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
                    actor_labels=self._actor_labels_map(),
                    unmasked=self.actor.unmasked,
                    row_actions=tbl_row_acts,
                    create_actions=tbl_create_acts,
                )
        return out_q

    def _svc_card_base(self, *, unmasked: bool | None = None) -> dict[str, Any]:
        return {
            "ontology": self.runtime.ontology.name,
            "ontology_label": self._ontology_display_label(),
            "session_id": self.session_id,
            "mode": "sandbox" if self.mode == "sandbox" else "live",
            "clock_now": self._card_clock_now(),
            "actor": self._card_actor(),
            "masked_fields": self._all_masked,
            "unmasked": self.actor.unmasked if unmasked is None else unmasked,
            "role_labels": self._role_labels_map(),
            "actor_labels": self._actor_labels_map(),
            "state_labels": self._all_state_labels_map(),
            "return_choice_labels": self._all_flat_choice_labels(),
        }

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
        st_lbls = {k: v for c in self.runtime.ontology.entities.values() for k, v in (getattr(c, "__oo_state_labels__", None) or {}).items()}
        err_code, err_msg = self._friendly_error(
            exc,
            field_labels=self._all_flat_field_labels(),
            state_labels=st_lbls,
            entity_labels=self._entity_labels_map(),
            is_public=(self.surface == "public"),
        )
        return build_service_card(
            **self._svc_card_base(),
            phase="rejected",
            target_name=action_name,
            target_kind=t_kind,
            readonly=False,
            description=aspec.description if aspec else action_name,
            params=action_params,
            run_id=getattr(exc, "run_id", None),
            error={"code": err_code, "message": err_msg},
            input_schema=self._enrich_action_schema(aspec.json_schema(), aspec) if aspec is not None else None,
            requires_confirm=self._action_requires_confirm(aspec),
        )

    def _assert_public_action_allowed(self, action_name: str) -> tuple[str, str, str]:
        if self.surface == "mailbox":
            raise PermissionDeniedError(
                "Mailbox surface is ontology-unaware and cannot invoke domain @actions; use work_items only",
                code="MAILBOX_SURFACE_ONTOLOGY_FORBIDDEN",
            )
        if self.surface != "public":
            aspec_int = self.runtime.ontology.actions.get(action_name)
            if aspec_int is not None and aspec_int.service_cls is not None and self.actor.role != "admin":
                svc_int = self.runtime.ontology.services.get(aspec_int.service_cls.__name__)
                op_int = svc_int.operations.get(aspec_int.method_name or "") if svc_int else None
                if op_int is not None and op_int.is_webhook:
                    raise PermissionDeniedError(
                        "系统回调接口仅限外部通道验签推送，禁止在岗位工作台直接触发",
                        code="WEBHOOK_DIRECT_INVOKE_FORBIDDEN",
                    )
            return ("internal", self.actor.role, action_name)
        aspec = self.runtime.ontology.actions.get(action_name)
        if aspec is None:
            raise GovernanceViolationError(
                f"Action {action_name!r} is not a public Service @op or public Role action and cannot be invoked on surface='public'",
                code="PUBLIC_BOUNDARY_REQUIRED",
            )
        if aspec.service_cls is not None:
            svc_spec = self.runtime.ontology.services.get(aspec.service_cls.__name__)
            op_spec = svc_spec.operations.get(aspec.method_name or "") if svc_spec else None
            if svc_spec is not None and svc_spec.public and op_spec is not None and op_spec.public:
                if op_spec.is_webhook:
                    raise GovernanceViolationError(
                        "系统回调接口仅限外部通道验签推送，禁止在对外公开服务台直接触发",
                        code="WEBHOOK_PUBLIC_SURFACE_FORBIDDEN",
                    )
                if self.runtime.ontology.is_role_allowed(self.actor.role, aspec):
                    return ("service", aspec.service_cls.__name__, aspec.method_name or "")
        raise GovernanceViolationError(
            f"Action {action_name!r} is not a public Service @op; external visitors must use public Services or converse with a public Role counter",
            code="PUBLIC_BOUNDARY_REQUIRED",
        )

    def invoke_action(self, params: Mapping[str, Any]) -> dict[str, Any]:
        action_name = str(params["action"])
        action_params = dict(params.get("params") or {})
        expected_hash = params.get("expected_params_hash")
        expected_diff_hash = params.get("expected_diff_hash")
        if expected_hash and str(expected_hash) in self._preview_param_store:
            stored_params = self._preview_param_store[str(expected_hash)]
            action_params = restore_masked_placeholders(action_params, stored_params)
        raw_user_params = dict(action_params)
        if not expected_hash:
            action_params = self._fill_auto_id_params(action_name, action_params)
        try:
            pub_kind, pub_target, pub_op = self._assert_public_action_allowed(action_name)
            if expected_hash:
                actual_hash = compute_params_hash(action_name, action_params)
                if str(expected_hash) != actual_hash:
                    raise GovernanceViolationError(
                        f"Action params hash mismatch for {action_name!r}: expected {expected_hash!r}, got {actual_hash!r}",
                        code="PARAMS_HASH_MISMATCH",
                    )
            before_n = len(self.runtime.dispatch_log)
            self._sync_live_clock(persist=True)
            if self.surface == "public" and pub_kind == "service" and self.gateway is not None:
                op_spec_pub = self.runtime.ontology.services[pub_target].operations[pub_op]
                if op_spec_pub.is_webhook:
                    gw_res = self.gateway.deliver_webhook(
                        pub_target,
                        pub_op,
                        idempotency_key=params.get("idempotency_key"),
                        **action_params,
                    )
                else:
                    gw_res = self.gateway.invoke_service(
                        pub_target,
                        pub_op,
                        expected_diff_hash=str(expected_diff_hash) if expected_diff_hash else None,
                        **action_params,
                    )
                res_run_id = gw_res.run_id
                res_diff_hash = None
                res_staged_outbox: list[dict[str, Any]] = []
                result_dict: dict[str, Any] = {
                    "action": action_name,
                    "run_id": res_run_id,
                    "return_value": _json_safe(gw_res.result),
                    "diff": [],
                    "diff_hash": None,
                    "staged_outbox": [],
                }
            else:
                res = self.sdk.actions.invoke(
                    action_name,
                    expected_diff_hash=str(expected_diff_hash) if expected_diff_hash else None,
                    **action_params,
                )
                res_run_id = res.run_id
                res_diff_hash = res.diff_hash
                res_staged_outbox = list(res.staged_outbox or ())
                result_dict = res.model_dump(mode="json")
        except Exception as exc:
            if self.emit_cards:
                setattr(exc, "_oo_card", self._build_rejected_service_card(action_name, raw_user_params, exc))
            raise
        if expected_hash:
            self._preview_param_store.pop(str(expected_hash), None)
        dispatched = list(self.runtime.dispatch_log[before_n:])
        if not self.actor.unmasked:
            result_dict = _redact_masked(result_dict, self._all_masked)
        enriched_dispatched = self._enrich_post_commit_dispatches(dispatched, result_dict.get("diff") or ())
        formatted_outbox = self._format_staged_outbox(res_staged_outbox)
        out: dict[str, Any] = {
            "result": result_dict,
            "dispatched": enriched_dispatched or dispatched,
            "staged_outbox": formatted_outbox,
        }
        if self.emit_cards:
            aspec = self.runtime.ontology.actions.get(action_name)
            t_kind: Literal["service_op", "entity_action", "external_readonly"] = (
                "service_op" if (aspec is not None and aspec.service_cls is not None) else "entity_action"
            )
            out["card"] = build_service_card(
                **self._svc_card_base(),
                phase="committed",
                target_name=action_name,
                target_kind=t_kind,
                readonly=False,
                description=aspec.description if aspec else action_name,
                params=action_params,
                return_value=result_dict.get("return_value"),
                return_field_labels=self._action_return_field_labels(aspec),
                run_id=res_run_id,
                raw_diffs=result_dict.get("diff") or (),
                dispatched=enriched_dispatched or dispatched,
                input_schema=self._enrich_action_schema(aspec.json_schema(), aspec) if aspec is not None else None,
                ref_pk_map=self._ref_pk_map(),
                work_item_types=self._work_item_types(),
                entity_labels=self._entity_labels_map(),
                field_labels=self._all_field_labels_map(),
                diff_hash=res_diff_hash,
                staged_outbox=formatted_outbox,
                requires_confirm=self._action_requires_confirm(aspec),
                action_style=_classify_action_style(self.runtime.ontology, aspec),
                state_labels_by_entity=self._state_labels_by_entity_map(),
                choice_labels_by_entity=self._choice_labels_by_entity_map(),
            )
        return out

    def dry_run_action(self, params: Mapping[str, Any]) -> dict[str, Any]:
        action_name = str(params["action"])
        action_params = dict(params.get("params") or {})
        form_only = bool(params.get("form_only", False))
        aspec = self.runtime.ontology.actions.get(action_name)
        in_schema = self._enrich_action_schema(aspec.json_schema(), aspec) if aspec is not None else None
        req_confirm = self._action_requires_confirm(aspec)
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
                    **self._svc_card_base(),
                    phase="form",
                    target_name=action_name,
                    target_kind=t_kind,
                    readonly=False,
                    description=aspec.description,
                    params=action_params,
                    input_schema=in_schema,
                    requires_confirm=req_confirm,
                    action_style=_classify_action_style(self.runtime.ontology, aspec),
                )
            return out_form
        raw_user_params = dict(action_params)
        action_params = self._fill_auto_id_params(action_name, action_params)
        try:
            self._assert_public_action_allowed(action_name)
            self._sync_live_clock(persist=False)
            res = self.sdk.actions.dry_run(action_name, **action_params)
        except Exception as exc:
            if self.emit_cards:
                setattr(exc, "_oo_card", self._build_rejected_service_card(action_name, raw_user_params, exc))
            raise
        p_hash = compute_params_hash(action_name, action_params)
        self._preview_param_store[p_hash] = dict(action_params)
        if len(self._preview_param_store) > 64:
            self._preview_param_store.pop(next(iter(self._preview_param_store)))
        result_dict = res.model_dump(mode="json")
        if not self.actor.unmasked:
            result_dict = _redact_masked(result_dict, self._all_masked)
        formatted_outbox = self._format_staged_outbox(res.staged_outbox or ())
        out: dict[str, Any] = {"dry_run": True, "result": result_dict, "staged_outbox": formatted_outbox}
        if self.emit_cards:
            out["card"] = build_service_card(
                **self._svc_card_base(),
                phase="dry_run_preview",
                target_name=action_name,
                target_kind=t_kind,
                readonly=False,
                description=aspec.description if aspec else action_name,
                params=action_params,
                return_value=result_dict.get("return_value"),
                return_field_labels=self._action_return_field_labels(aspec),
                run_id=result_dict.get("run_id"),
                raw_diffs=result_dict.get("diff") or (),
                input_schema=in_schema,
                entity_labels=self._entity_labels_map(),
                field_labels=self._all_field_labels_map(),
                diff_hash=res.diff_hash,
                staged_outbox=formatted_outbox,
                requires_confirm=req_confirm,
                action_style=_classify_action_style(self.runtime.ontology, aspec),
                state_labels_by_entity=self._state_labels_by_entity_map(),
                choice_labels_by_entity=self._choice_labels_by_entity_map(),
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
                    state_labels=getattr(actual_cls, "__oo_state_labels__", None),
                    role_labels=self._role_labels_map(),
                    actor_labels=self._actor_labels_map(),
                    ontology_label=self._ontology_display_label(),
                    unmasked=self.actor.unmasked,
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
                sim_resolution = str(params.get("resolution") or "沙盘模拟外部回执完成")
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
                        "sandbox_simulate_complete": "回传完成回执",
                        "sandbox_simulate_reject": "拒单",
                    }[op]
                    sim_hint = (
                        f"🧪 已在沙盘中模拟外部协作者「{to_target}」{sim_verb}。"
                        "下一步：请点击下方「查看关联…」按钮返回原业务单据，核对并推进后续状态。"
                    )
                    combined_notice = f"{sim_hint} {wi_notice}".strip() if wi_notice else sim_hint
                    out_sim["card"] = build_entity_detail_card(
                        ontology=self.runtime.ontology.name,
                        ontology_label=self._ontology_display_label(),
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
                        state_labels=getattr(actual_cls, "__oo_state_labels__", None),
                        role_labels=self._role_labels_map(),
                        unmasked=self.actor.unmasked,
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
        if op in ("start", "release", "complete", "reject", "cancel"):
            self._sync_live_clock(persist=True)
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

        def _enrich_ro_schema(raw_s: Mapping[str, Any] | None) -> dict[str, Any] | None:
            if not isinstance(raw_s, Mapping):
                return None
            sc = self._enrich_readonly_schema(raw_s)
            props = sc.get("properties")
            if isinstance(props, dict):
                flat_lbls = self._all_flat_field_labels()
                pk_to_ent = {ec.primary_key_name(): en for en, ec in self.runtime.ontology.entities.items() if en != "WorkItem"}
                for pk, prop in props.items():
                    if not isinstance(prop, dict):
                        continue
                    if not prop.get("description") and pk in flat_lbls:
                        prop["description"] = flat_lbls[pk]
                    if self.surface != "public" and "x-oo-options" not in prop:
                        ref_e = prop.get("x-oo-ref-entity") or pk_to_ent.get(pk)
                        if ref_e:
                            prop["x-oo-ref-entity"] = str(ref_e)
                            prop["x-oo-options"] = self._query_ref_options(str(ref_e), ref_where=prop.get("x-oo-ref-where"), price_field="", action_context=f"{service}.{operation}")
            return sc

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
            in_schema = _enrich_ro_schema(op_spec.input_schema())
            ret_field_labels = {**self._all_flat_field_labels(), **_extract_return_field_labels(op_spec.return_type)}
        elif service in self.runtime.ontology.services:
            svc_spec = self.runtime.ontology.services[service]
            op_spec = svc_spec.operations.get(operation)
            if op_spec is None or not op_spec.readonly:
                raise ValueError(
                    f"Internal Service {service}.{operation} is not a readonly @op; use invoke_action instead"
                )
            desc = op_spec.description
            t_kind = "service_op"
            in_schema = _enrich_ro_schema(op_spec.input_schema())
            ret_field_labels = {**self._all_flat_field_labels(), **_extract_return_field_labels(op_spec.return_type)}
        else:
            if service in self.runtime.ontology.service_interfaces:
                op_s = self.runtime.ontology.service_interfaces[service].operations.get(operation)
                if op_s is not None:
                    desc = op_s.description
                    in_schema = _enrich_ro_schema(op_s.input_model.model_json_schema())
                    ret_field_labels = {
                        **self._all_flat_field_labels(),
                        **_extract_return_field_labels(
                            getattr(op_s, "output_type", None)
                            or getattr(op_s, "return_type", None)
                            or getattr(op_s, "output_model", None)
                        ),
                    }

        if form_only:
            resp_f: dict[str, Any] = {"form": True, "service": service, "operation": operation, "input_schema": in_schema}
            if self.emit_cards:
                resp_f["card"] = build_service_card(
                    **self._svc_card_base(unmasked=(False if self.surface == "public" else self.actor.unmasked)),
                    phase="form",
                    target_name=f"{service}.{operation}",
                    target_kind=t_kind,
                    readonly=True,
                    description=desc,
                    params=svc_params,
                    input_schema=in_schema,
                )
            return resp_f

        if self.surface == "public":
            assert self.gateway is not None
            out = self.gateway.invoke_service(service, operation, **svc_params).result
        elif service in self.runtime.ontology.services:
            out = self.sdk.services.invoke(service, operation, **svc_params)
        else:
            out = self.sdk.call_readonly(service, operation, **svc_params)
        safe_out = _json_safe(out)
        if not self.actor.unmasked:
            safe_out = _redact_masked(safe_out, self._all_masked)
        resp: dict[str, Any] = {"service": service, "operation": operation, "result": safe_out}
        if self.emit_cards:
            resp["card"] = build_service_card(
                **self._svc_card_base(),
                phase="readonly_result",
                target_name=f"{service}.{operation}",
                target_kind=t_kind,
                readonly=True,
                description=desc,
                params=svc_params,
                return_value=safe_out,
                return_field_labels=ret_field_labels,
                input_schema=in_schema,
            )
        return resp

    def world_ops(self, params: Mapping[str, Any]) -> dict[str, Any]:
        op = str(params["op"])
        if op in ("counter_open_thread", "counter_send_message", "counter_list_threads", "counter_reply", "counter_set_mode"):
            return _handle_counter_ops(self, op, params)
        if self.surface in ("public", "mailbox"):
            raise PermissionDeniedError(
                f"world_ops op={op!r} is forbidden on surface={self.surface!r}",
                code="MAILBOX_SURFACE_ONTOLOGY_FORBIDDEN" if self.surface == "mailbox" else "PERMISSION_DENIED",
            )
        if op == "ledger":
            limit = int(params.get("limit") or 50)
            filtered = self.sdk.ledger(limit=limit)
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

        if op in ("list_bindings", "bind_slot", "accept_binding", "suspend_binding", "revoke_binding"):
            return _handle_binding_ops(self.runtime, self.actor, op, params)

        if op in ("list_actors", "register_actor", "update_actor", "disable_actor", "enable_actor"):
            return _handle_actor_ops(self.runtime, self.actor, op, params)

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
            self._sync_sandbox_intercepts()
            self._load_sandbox_intercepts()
            items = _json_safe(self.runtime.sandbox_intercepts(actor=self.actor))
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
            return sim.run_matrix(parsed_scenarios, viewer_actor=self.actor)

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
            elif cmd == "find_linked_actors":
                data = _find_linked_actors(worker.runtime, str(args.get("external_identity") or ""))
            elif cmd == "check_access":
                if worker.surface != "public":
                    enforce_runtime_caller_access(worker.runtime, worker.actor)
                data = {"ok": True}
            elif cmd == "identity_roster":
                viewer_role = str(args.get("viewer_role") or worker.actor.role)
                viewer_aid = str(args.get("viewer_actor_id") or worker.actor.actor_id)
                viewer_rls = (
                    {str(k): str(v) for k, v in dict(args.get("viewer_rls_tags") or {}).items()}
                    if "viewer_rls_tags" in args
                    else dict(worker.actor.rls_tags)
                )
                viewer_actor = Actor(
                    actor_id=viewer_aid,
                    role=viewer_role,
                    rls_tags=viewer_rls,
                    unmasked=False,
                )
                data = build_identity_roster(
                    worker.runtime,
                    ontology_label=worker._ontology_display_label(),
                    mode=worker.mode,
                    world_id=str(args.get("world_id") or worker.world_id),
                    viewer_actor=viewer_actor,
                    allow_admin=bool(args.get("allow_admin", worker.allow_admin)),
                )
            else:
                raise ValueError(f"Unknown worker command {cmd!r}")

            worker._sync_sandbox_intercepts()
            _emit({"ok": True, "data": data})
        except Exception as exc:
            err_code = getattr(exc, "code", type(exc).__name__)
            err_msg = sanitize_error_message(str(exc)) if (worker is None or not worker.actor.unmasked) else str(exc)
            card = getattr(exc, "_oo_card", None)
            if card is None and worker is not None:
                try:
                    f_code, f_msg = worker._friendly_error(
                        exc,
                        field_labels=worker._all_flat_field_labels(),
                        state_labels=worker._all_state_labels_map(),
                        entity_labels=worker._entity_labels_map(),
                        is_public=(worker.surface == "public"),
                    )
                    if f_msg:
                        err_msg = sanitize_error_message(f_msg) if not worker.actor.unmasked else f_msg
                        if f_code and not getattr(exc, "code", None):
                            err_code = f_code
                except Exception:
                    pass
            err_payload: dict[str, Any] = {"ok": False, "error": err_code, "message": err_msg}
            if card is not None:
                err_payload["card"] = card
                c_msg = ((card.get("payload") or {}).get("error") or {}).get("message")
                if c_msg:
                    err_payload["message"] = str(c_msg)
            _emit(err_payload)
            if worker is None:
                return 0
    if worker is not None:
        worker.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
