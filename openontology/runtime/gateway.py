"""RuntimeGateway — Layer B Inbound Facade for Public Services & Public Roles (RFC-0002).

Strict separation of concerns:
* M2 PIM declares WHAT is externally visible (``public = True`` / ``implements`` on ``Service`` & ``Role``).
* RuntimeGateway handles HOW external requests enter:
  - Enforces Gate 6: only ``public=True`` Services and Roles may be invoked.
  - Enforces least-privilege inbound identity (forbids ``role='admin'`` and ``unmasked=True``).
  - Maps external request context (JWT/mTLS/headers) to ``Actor`` + ``rls_tags``.
  - Manages operational timeout budgets and Sync-to-Async ``202 PENDING`` degradation.
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any, Callable, Literal, Mapping

from pydantic import BaseModel, ConfigDict

from ..dsl import Actor, Role, Service, WorkItem
from ..errors import GovernanceViolationError, NotFoundError
from .engine import OntologyRuntime
from .security import RESERVED_SYSTEM_ROLES, json_safe as _json_safe


class GatewayCallResult(BaseModel):
    """Structured outcome of invoking an exposed public ``Service`` or ``Role`` via ``RuntimeGateway``."""

    model_config = ConfigDict(frozen=True)

    target: str
    operation: str
    status: Literal["OK", "ACCEPTED", "PENDING", "REJECTED"]
    http_status: int
    result: Any = None
    item_id: str | None = None
    run_id: str | None = None
    degraded_from_sync: bool = False
    error_code: str | None = None
    error_message: str | None = None


class RuntimeGateway:
    """Governed inbound gateway exposing an ontology's ``public`` Services and Roles."""

    def __init__(
        self,
        runtime: OntologyRuntime,
        *,
        resolve_actor: Callable[[Mapping[str, Any]], Actor],
        sync_agent_timeout_seconds: float | None = 30.0,
    ) -> None:
        self.runtime = runtime
        self._resolve_actor = resolve_actor
        self.sync_agent_timeout_seconds = sync_agent_timeout_seconds

    def _resolve_safe_actor(self, request_context: Mapping[str, Any] | None) -> Actor:
        actor = self._resolve_actor(dict(request_context or {}))
        if not isinstance(actor, Actor):
            raise GovernanceViolationError(
                f"RuntimeGateway resolve_actor must return Actor, got {type(actor).__name__}",
                code="GATEWAY_UNSAFE_ACTOR",
            )
        if not actor.role.strip() or actor.role in RESERVED_SYSTEM_ROLES or actor.unmasked:
            raise GovernanceViolationError(
                f"RuntimeGateway forbids reserved/empty/unmasked inbound Actor (got role={actor.role!r}, unmasked={actor.unmasked})",
                code="GATEWAY_UNSAFE_ACTOR",
            )
        if any(str(v).strip() == "*" for v in actor.rls_tags.values()):
            raise GovernanceViolationError(
                "RuntimeGateway forbids wildcard '*' RLS tags on inbound Actors",
                code="GATEWAY_UNSAFE_ACTOR",
            )
        return actor

    def invoke_service(
        self,
        service_ref: type[Service] | str,
        operation: str,
        *,
        request_context: Mapping[str, Any] | None = None,
        expected_diff_hash: str | None = None,
        **params: Any,
    ) -> GatewayCallResult:
        """Invoke a ``public=True`` Service operation under Gateway governance (Gate 6)."""
        actor = self._resolve_safe_actor(request_context)
        sname = service_ref.__name__ if isinstance(service_ref, type) else str(service_ref)
        svc_spec = self.runtime.ontology.services.get(sname)
        if svc_spec is None:
            raise NotFoundError(f"Unknown Service {sname!r}", code="UNKNOWN_SERVICE")
        if not svc_spec.public:
            raise GovernanceViolationError(
                f"Service {sname!r} is private (public=False) and cannot be invoked via RuntimeGateway",
                code="PUBLIC_BOUNDARY_REQUIRED",
            )
        op_spec = svc_spec.operations.get(operation)
        if op_spec is None:
            raise NotFoundError(f"Unknown operation {sname}.{operation}", code="UNKNOWN_OPERATION")
        if not op_spec.public:
            raise GovernanceViolationError(
                f"Operation {sname}.{operation} is private (not declared on a public ServiceInterface) "
                "and cannot be invoked via RuntimeGateway",
                code="PUBLIC_BOUNDARY_REQUIRED",
            )

        if op_spec.readonly:
            out = self.runtime.execute_service(actor, sname, operation, **params)
            return GatewayCallResult(
                target=sname,
                operation=operation,
                status="OK",
                http_status=200,
                result=out,
            )

        act_res = self.runtime.execute(
            actor,
            op_spec.full_name,
            expected_diff_hash=expected_diff_hash,
            **params,
        )
        return GatewayCallResult(
            target=sname,
            operation=operation,
            status="OK",
            http_status=200,
            result=act_res.return_value,
            run_id=act_res.run_id,
        )

    def deliver_webhook(
        self,
        service_ref: type[Service] | str,
        webhook_name: str,
        *,
        request_context: Mapping[str, Any] | None = None,
        idempotency_key: str | None = None,
        **payload: Any,
    ) -> GatewayCallResult:
        """Deliver an OpenAPI 3.1 ``@webhook`` callback into a ``public=True`` Service with idempotency."""
        actor = self._resolve_safe_actor(request_context)
        sname = service_ref.__name__ if isinstance(service_ref, type) else str(service_ref)
        svc_spec = self.runtime.ontology.services.get(sname)
        if svc_spec is None:
            raise NotFoundError(f"Unknown Service {sname!r}", code="UNKNOWN_SERVICE")
        if not svc_spec.public:
            raise GovernanceViolationError(
                f"Service {sname!r} is private (public=False) and cannot receive webhooks",
                code="PUBLIC_BOUNDARY_REQUIRED",
            )
        op_spec = svc_spec.operations.get(webhook_name)
        if op_spec is None or not op_spec.is_webhook:
            raise NotFoundError(f"Unknown webhook {sname}.{webhook_name}", code="UNKNOWN_WEBHOOK")
        res_val, run_id, _ = self.runtime._deliver_webhook(
            actor,
            sname,
            webhook_name,
            idempotency_key=idempotency_key,
            params=payload,
        )
        return GatewayCallResult(
            target=sname,
            operation=webhook_name,
            status="OK",
            http_status=200,
            result=res_val,
            run_id=run_id,
        )

    def invoke_agent(
        self,
        role_ref: type[Role] | str,
        skill_or_sop: str,
        *,
        request_context: Mapping[str, Any] | None = None,
        async_mode: bool = False,
        sync_timeout_seconds: float | None = None,
        **payload: Any,
    ) -> GatewayCallResult:
        """Invoke a ``public=True`` Role skill/SOP under Gateway governance (Gate 6)."""
        actor = self._resolve_safe_actor(request_context)
        rname = role_ref.__name__ if isinstance(role_ref, type) else str(role_ref)
        role_spec = self.runtime.ontology.roles.get(rname)
        if role_spec is None:
            raise NotFoundError(f"Unknown Role {rname!r}", code="UNKNOWN_ROLE")
        if not role_spec.public:
            raise GovernanceViolationError(
                f"Role {rname!r} is private (public=False) and cannot be invoked via RuntimeGateway",
                code="PUBLIC_BOUNDARY_REQUIRED",
            )

        # Match skill on implemented AgentInterface(s) or SOP on Role
        contract_skill_map = {sk.name: sk for sk in role_spec.contract_skills}
        sop_names = {s.name for s in role_spec.sops}
        sk_spec = contract_skill_map.get(skill_or_sop)
        if sk_spec is None and skill_or_sop not in sop_names:
            raise NotFoundError(f"Unknown skill/SOP {rname}.{skill_or_sop}", code="UNKNOWN_OPERATION")

        if sk_spec is not None and sk_spec.readonly:
            runner = self.runtime.get_binding(rname)
            if runner is None or not hasattr(runner, "run_readonly"):
                raise NotFoundError(f"Public Role {rname!r} has no bound RoleRunner", code="UNBOUND_ROLE")
            prompt = (
                f"Read-only consultation for {rname}.{skill_or_sop}:\n"
                f"{json.dumps(_json_safe(payload), ensure_ascii=False, indent=2)}"
            )
            trace = runner.run_readonly(
                self.runtime,
                rname,
                prompt,
                actor_id=f"inbound:ro:{rname}:{actor.actor_id}",
                rls_tags=dict(actor.rls_tags),
            )
            return GatewayCallResult(
                target=rname,
                operation=skill_or_sop,
                status="OK",
                http_status=200,
                result=trace.final_text,
            )

        summary = str(payload.get("summary") or payload.get("proposal") or f"Inbound {rname}.{skill_or_sop}")
        if async_mode:
            snap = self.runtime._create_inbound_work_item(
                actor=actor,
                target_role=rname,
                operation=skill_or_sop,
                summary=summary,
                payload=dict(payload),
                rls_tags=dict(actor.rls_tags),
                auto_push=True,
            )
            return GatewayCallResult(
                target=rname,
                operation=skill_or_sop,
                status="ACCEPTED",
                http_status=202,
                item_id=str(snap["item_id"]),
            )

        # Synchronous attempt with operational Sync-to-Async degradation
        snap = self.runtime._create_inbound_work_item(
            actor=actor,
            target_role=rname,
            operation=skill_or_sop,
            summary=summary,
            payload=dict(payload),
            rls_tags=dict(actor.rls_tags),
            auto_push=False,
        )
        item_id = str(snap["item_id"])
        budget = sync_timeout_seconds if sync_timeout_seconds is not None else self.sync_agent_timeout_seconds
        timed_out = False
        if self.runtime.auto_dispatch:
            if budget is not None and budget > 0:
                done_evt = threading.Event()
                push_err: list[BaseException] = []

                def _bg_push() -> None:
                    try:
                        self.runtime._push_work_item(snap)
                    except BaseException as exc:  # pragma: no cover - defensive
                        push_err.append(exc)
                    finally:
                        done_evt.set()

                worker_t = threading.Thread(target=_bg_push, daemon=True)
                worker_t.start()
                finished = done_evt.wait(timeout=budget)
                if not finished:
                    timed_out = True
                elif push_err:
                    raise push_err[0]
            else:
                self.runtime._push_work_item(snap)

        if timed_out:
            return GatewayCallResult(
                target=rname,
                operation=skill_or_sop,
                status="PENDING",
                http_status=202,
                item_id=item_id,
                degraded_from_sync=True,
            )

        with self.runtime._session_factory() as session:
            wi_after = session.get(WorkItem, item_id)
            wi_status = wi_after.status if wi_after is not None else "OPEN"
            wi_res = wi_after.resolution if wi_after is not None else ""
            wi_payload = dict(wi_after.result_payload or {}) if wi_after is not None else {}

        if wi_status == "COMPLETED":
            return GatewayCallResult(
                target=rname,
                operation=skill_or_sop,
                status="OK",
                http_status=200,
                item_id=item_id,
                result=wi_res or wi_payload,
                degraded_from_sync=False,
            )
        if wi_status in ("REJECTED", "CANCELLED"):
            return GatewayCallResult(
                target=rname,
                operation=skill_or_sop,
                status="REJECTED",
                http_status=200,
                item_id=item_id,
                result=wi_res or wi_payload,
                error_message=wi_res,
                degraded_from_sync=False,
            )
        if wi_status in ("OPEN", "IN_PROGRESS"):
            return GatewayCallResult(
                target=rname,
                operation=skill_or_sop,
                status="PENDING",
                http_status=202,
                item_id=item_id,
                degraded_from_sync=True,
            )
        return GatewayCallResult(
            target=rname,
            operation=skill_or_sop,
            status="PENDING",
            http_status=202,
            item_id=item_id,
            degraded_from_sync=True,
        )
