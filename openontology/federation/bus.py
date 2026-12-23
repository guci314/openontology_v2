"""In-Process Zero-Trust Cross-Organization Federation Bus (RFC-0006).

Connects multiple autonomous ``OntologyRuntime`` nodes strictly through their
governed ``RuntimeGateway`` boundaries — NEVER reading private tables or invoking
private ``@action``s across organization boundaries.

Key capabilities:
* ``FederationTrustPolicy`` -- Server-side org authentication + HMAC-SHA256 webhook/call
  signature verification + timestamp anti-replay + least-privilege ``Actor`` derivation.
* ``FederationChaosPolicy`` -- Deterministic chaos & adversarial fault injection
  (duplicate deliveries, out-of-order callback buffering, transient failures, signature
  tampering, org spoofing).
* ``InProcessFederationBus`` -- Routes OpenAPI ``ServiceInterface`` calls, ``@webhook``
  callbacks, and A2A ``AgentInterface`` ``WorkItem`` negotiations across autonomous M0
  worlds while maintaining a unified causal trace log (``correlation_id``) and shared
  logical ``Clock`` progression.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Literal, Mapping

from pydantic import BaseModel, ConfigDict

from ..dsl import Actor, Value
from ..errors import GovernanceViolationError, NotFoundError
from ..primitives import ExternalIdentifier, ProtocolEnvelope
from ..runtime.adapters import ServiceAdapter
from ..runtime.clock import Clock
from ..runtime.engine import OntologyRuntime
from ..runtime.gateway import GatewayCallResult, RuntimeGateway
from ..runtime.security import json_safe
from .contracts import ProtocolPackSpec


def _canonical_json(payload: Mapping[str, Any]) -> str:
    return json.dumps(json_safe(dict(payload)), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sign_federation_payload(
    secret: str,
    *,
    timestamp: int,
    idempotency_key: str,
    payload: Mapping[str, Any],
) -> str:
    """Compute deterministic HMAC-SHA256 signature for cross-organization calls and webhooks."""
    msg = f"{timestamp}|{idempotency_key}|{_canonical_json(payload)}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()


@dataclass
class FederationTrustPolicy:
    """Zero-trust server-side authentication & least-privilege Actor mapping for one node."""

    org_actor_map: dict[str, Actor]
    shared_secrets: dict[str, str] = field(default_factory=dict)
    max_replay_skew_seconds: float = 300.0
    require_signature: bool = False

    def verify_and_resolve(
        self,
        request_context: Mapping[str, Any],
        *,
        now_epoch: float | None = None,
    ) -> Actor:
        """Authenticate caller organization & optional HMAC signature, then return mapped Actor."""
        org_id = str(request_context.get("org_id") or "").strip()
        if not org_id or org_id not in self.org_actor_map:
            raise GovernanceViolationError(
                f"Untrusted federation caller organization: {org_id!r}",
                code="FEDERATION_UNTRUSTED_ORG",
            )

        secret = self.shared_secrets.get(org_id)
        if self.require_signature or secret is not None:
            if not secret:
                raise GovernanceViolationError(
                    f"Missing shared secret configuration for caller organization {org_id!r}",
                    code="FEDERATION_SECRET_MISSING",
                )
            sig = str(request_context.get("signature") or "").strip()
            raw_ts = request_context.get("timestamp")
            idem = str(request_context.get("idempotency_key") or "").strip()
            signed_payload = request_context.get("signed_payload")
            if not sig or raw_ts is None or not idem or not isinstance(signed_payload, Mapping):
                raise GovernanceViolationError(
                    "Missing required federation signature headers (signature/timestamp/idempotency_key)",
                    code="FEDERATION_SIGNATURE_REQUIRED",
                )
            ts = int(raw_ts)
            ref_now = now_epoch if now_epoch is not None else datetime.now(timezone.utc).timestamp()
            if abs(ref_now - ts) > self.max_replay_skew_seconds:
                raise GovernanceViolationError(
                    f"Federation request timestamp outside anti-replay window ({abs(ref_now - ts):.1f}s > {self.max_replay_skew_seconds}s)",
                    code="FEDERATION_REPLAY_EXPIRED",
                )
            expected = sign_federation_payload(
                secret,
                timestamp=ts,
                idempotency_key=idem,
                payload=signed_payload,
            )
            if not hmac.compare_digest(sig, expected):
                raise GovernanceViolationError(
                    f"Invalid federation HMAC signature from caller {org_id!r}",
                    code="FEDERATION_INVALID_SIGNATURE",
                )

        return self.org_actor_map[org_id]


@dataclass
class FederationChaosPolicy:
    """Deterministic network/adversarial fault injection settings on ``InProcessFederationBus``."""

    duplicate_delivery_count: int = 0
    buffer_webhooks: bool = False
    fail_next_ops: dict[str, int] = field(default_factory=dict)
    tamper_next_signature: bool = False
    spoof_org_override: str | None = None
    timestamp_skew_override: int | None = None

    def consume_transient_failure(self, key: str) -> bool:
        rem = self.fail_next_ops.get(key, 0)
        if rem > 0:
            self.fail_next_ops[key] = rem - 1
            return True
        return False


class FederationTraceEvent(BaseModel):
    """Immutable causal audit event recorded by ``InProcessFederationBus``."""

    model_config = ConfigDict(frozen=True)

    seq: int
    timestamp: str
    correlation_id: str
    idempotency_key: str
    kind: Literal["SERVICE_CALL", "WEBHOOK", "A2A_DISPATCH", "A2A_RECEIPT", "CLOCK_TICK", "SECURITY_REJECT"]
    caller_org: str
    target_org: str
    target_name: str
    operation: str
    status: str
    http_status: int
    error_code: str | None = None
    error_message: str | None = None
    chaos_tags: tuple[str, ...] = ()


@dataclass
class _BufferedWebhook:
    caller_org: str
    target_org: str
    service_name: str
    webhook_name: str
    payload: dict[str, Any]
    idempotency_key: str
    correlation_id: str


@dataclass
class FederationNode:
    """An autonomous virtual enterprise node attached to an ``InProcessFederationBus``."""

    org_id: str
    runtime: OntologyRuntime
    gateway: RuntimeGateway
    clock: Clock
    trust_policy: FederationTrustPolicy
    protocols: tuple[ProtocolPackSpec, ...] = ()
    physics_observer: Callable[["FederationNode"], Any] | None = None
    utility_fn: Callable[["FederationNode"], Any] | None = None


class _BusA2AAdapter:
    """Outbound ``AgentInterface`` adapter routing A2A ``WorkItem``s through ``InProcessFederationBus``."""

    def __init__(
        self,
        bus: "InProcessFederationBus",
        *,
        caller_org: str,
        target_org: str,
        target_role: str,
        skill_map: Mapping[str, str] | None = None,
        on_result: Callable[[OntologyRuntime, dict[str, Any], GatewayCallResult], None] | None = None,
        actor_role: str | None = None,
    ) -> None:
        self._bus = bus
        self._caller_org = caller_org
        self._target_org = target_org
        self._target_role = target_role
        self._skill_map = dict(skill_map or {})
        self._on_result = on_result
        self._actor_role = actor_role

    def handle_work_item(self, runtime: OntologyRuntime, work_item: dict[str, Any]) -> GatewayCallResult:
        item_id = str(work_item["item_id"])
        op = str(work_item.get("operation") or "")
        skill = self._skill_map.get(op, op)
        payload = dict(work_item.get("payload") or {})
        corr = str(payload.get("correlation_id") or work_item.get("correlation_id") or f"corr_{item_id}")

        sdk = runtime.osdk(
            Actor(
                actor_id=f"adapter:a2a:{self._target_org}:{self._target_role}",
                role=self._actor_role or str(work_item.get("to_target") or self._target_role),
            )
        )
        if work_item.get("status") == "OPEN":
            sdk.work_items.start(item_id)

        gw_res = self._bus.dispatch_a2a(
            caller_org=self._caller_org,
            target_org=self._target_org,
            target_role=self._target_role,
            skill_or_sop=skill,
            payload={
                "summary": str(work_item.get("summary") or f"A2A {skill}"),
                "untrusted_inbound_data": f"<untrusted_inbound_data>{_canonical_json(payload)}</untrusted_inbound_data>",
                **payload,
            },
            correlation_id=corr,
        )
        if self._on_result is not None:
            self._on_result(runtime, work_item, gw_res)

        res_dict = gw_res.result if isinstance(gw_res.result, dict) else {"result": gw_res.result}
        if gw_res.status == "OK":
            sdk.work_items.complete(
                item_id,
                resolution=f"A2A {self._target_org}.{self._target_role}.{skill} completed",
                result_payload=json_safe(res_dict),
            )
        elif gw_res.status == "REJECTED":
            sdk.work_items.reject(
                item_id,
                reason=gw_res.error_message or f"A2A {self._target_org}.{self._target_role}.{skill} rejected",
                result_payload=json_safe(res_dict),
            )
        return gw_res


class InProcessFederationBus:
    """Zero-trust in-process federation bus interconnecting autonomous M0 ``OntologyRuntime``s."""

    def __init__(
        self,
        *,
        start_time: datetime | None = None,
        chaos: FederationChaosPolicy | None = None,
    ) -> None:
        self.now: datetime = start_time or datetime(2026, 1, 1, 9, 0, tzinfo=timezone.utc)
        self.chaos: FederationChaosPolicy = chaos or FederationChaosPolicy()
        self.nodes: dict[str, FederationNode] = {}
        self.traces: list[FederationTraceEvent] = []
        self._buffered_webhooks: list[_BufferedWebhook] = []
        self._seq: int = 0

    def register_node(
        self,
        org_id: str,
        runtime: OntologyRuntime,
        *,
        trust_policy: FederationTrustPolicy,
        clock: Clock | None = None,
        protocols: tuple[ProtocolPackSpec, ...] = (),
        physics_observer: Callable[[FederationNode], Any] | None = None,
        utility_fn: Callable[[FederationNode], Any] | None = None,
    ) -> FederationNode:
        """Register an autonomous M0 runtime with its own isolated ``RuntimeGateway`` and ``Clock``."""
        if org_id in self.nodes:
            raise ValueError(f"Duplicate federation node org_id: {org_id!r}")
        node_clock = clock or Clock(runtime, start_time=self.now)
        gateway = RuntimeGateway(
            runtime,
            resolve_actor=lambda ctx, tp=trust_policy: tp.verify_and_resolve(
                ctx, now_epoch=self.now.timestamp()
            ),
        )
        node = FederationNode(
            org_id=org_id,
            runtime=runtime,
            gateway=gateway,
            clock=node_clock,
            trust_policy=trust_policy,
            protocols=tuple(protocols),
            physics_observer=physics_observer,
            utility_fn=utility_fn,
        )
        self.nodes[org_id] = node
        return node

    def _require_node(self, org_id: str) -> FederationNode:
        node = self.nodes.get(org_id)
        if node is None:
            raise NotFoundError(f"Unknown federation node {org_id!r}", code="UNKNOWN_FEDERATION_NODE")
        return node

    def _record_trace(
        self,
        *,
        kind: Literal["SERVICE_CALL", "WEBHOOK", "A2A_DISPATCH", "A2A_RECEIPT", "CLOCK_TICK", "SECURITY_REJECT"],
        caller_org: str,
        target_org: str,
        target_name: str,
        operation: str,
        status: str,
        http_status: int,
        correlation_id: str,
        idempotency_key: str,
        error_code: str | None = None,
        error_message: str | None = None,
        chaos_tags: tuple[str, ...] = (),
    ) -> FederationTraceEvent:
        self._seq += 1
        evt = FederationTraceEvent(
            seq=self._seq,
            timestamp=self.now.isoformat(),
            correlation_id=correlation_id,
            idempotency_key=idempotency_key,
            kind=kind,
            caller_org=caller_org,
            target_org=target_org,
            target_name=target_name,
            operation=operation,
            status=status,
            http_status=http_status,
            error_code=error_code,
            error_message=error_message,
            chaos_tags=chaos_tags,
        )
        self.traces.append(evt)
        return evt

    def _build_request_context(
        self,
        *,
        caller_org: str,
        target_node: FederationNode,
        idempotency_key: str,
        correlation_id: str,
        payload: Mapping[str, Any],
    ) -> tuple[dict[str, Any], list[str]]:
        chaos_tags: list[str] = []
        effective_org = caller_org
        if self.chaos.spoof_org_override is not None:
            effective_org = self.chaos.spoof_org_override
            self.chaos.spoof_org_override = None
            chaos_tags.append("SPOOF_ORG")

        ts = int(self.now.timestamp())
        if self.chaos.timestamp_skew_override is not None:
            ts += self.chaos.timestamp_skew_override
            self.chaos.timestamp_skew_override = None
            chaos_tags.append("REPLAY_SKEW")

        ctx: dict[str, Any] = {
            "org_id": effective_org,
            "idempotency_key": idempotency_key,
            "correlation_id": correlation_id,
            "timestamp": ts,
            "signed_payload": dict(payload),
        }
        secret = target_node.trust_policy.shared_secrets.get(caller_org)
        if secret is not None:
            sig = sign_federation_payload(
                secret,
                timestamp=ts,
                idempotency_key=idempotency_key,
                payload=payload,
            )
            if self.chaos.tamper_next_signature:
                sig = "0" * len(sig)
                self.chaos.tamper_next_signature = False
                chaos_tags.append("TAMPER_SIG")
            ctx["signature"] = sig
        return ctx, chaos_tags

    def invoke_service(
        self,
        caller_org: str,
        target_org: str,
        service_name: str,
        operation: str,
        *,
        payload: Mapping[str, Any],
        protocol_id: str = "federation",
        protocol_version: str = "1.0.0",
        idempotency_key: str | None = None,
        correlation_id: str | None = None,
        commercial_ref: ExternalIdentifier | None = None,
        pass_envelope: bool = False,
    ) -> GatewayCallResult:
        """Invoke a target node's public ``Service`` operation strictly through ``RuntimeGateway``."""
        target_node = self._require_node(target_org)
        idem = idempotency_key or f"idem_{uuid.uuid4().hex[:12]}"
        corr = correlation_id or f"corr_{uuid.uuid4().hex[:12]}"
        call_payload = dict(payload)

        if pass_envelope and "envelope" not in call_payload:
            call_payload["envelope"] = ProtocolEnvelope(
                protocol_id=protocol_id,
                protocol_version=protocol_version,
                idempotency_key=idem,
                correlation_id=corr,
                sender_org=caller_org,
                issued_at=self.now,
                commercial_ref=commercial_ref,
            ).model_dump(mode="json")

        fail_key = f"{target_org}.{service_name}.{operation}"
        if self.chaos.consume_transient_failure(fail_key):
            self._record_trace(
                kind="SERVICE_CALL",
                caller_org=caller_org,
                target_org=target_org,
                target_name=service_name,
                operation=operation,
                status="TRANSIENT_FAILURE",
                http_status=503,
                correlation_id=corr,
                idempotency_key=idem,
                error_code="CHAOS_TRANSIENT_TIMEOUT",
                error_message="Injected transient federation network timeout",
                chaos_tags=("TRANSIENT_FAIL",),
            )
            raise TimeoutError(f"Injected federation timeout on {fail_key}")

        req_ctx, chaos_tags = self._build_request_context(
            caller_org=caller_org,
            target_node=target_node,
            idempotency_key=idem,
            correlation_id=corr,
            payload=call_payload,
        )

        attempts = 1 + max(0, int(self.chaos.duplicate_delivery_count))
        last_res: GatewayCallResult | None = None
        for idx in range(attempts):
            attempt_tags = tuple(chaos_tags + (["DUPLICATE_REPLAY"] if idx > 0 else []))
            try:
                res = target_node.gateway.invoke_service(
                    service_name,
                    operation,
                    request_context=req_ctx,
                    **call_payload,
                )
                last_res = res
                self._record_trace(
                    kind="SERVICE_CALL",
                    caller_org=caller_org,
                    target_org=target_org,
                    target_name=service_name,
                    operation=operation,
                    status=res.status,
                    http_status=res.http_status,
                    correlation_id=corr,
                    idempotency_key=idem,
                    chaos_tags=attempt_tags,
                )
            except GovernanceViolationError as exc:
                self._record_trace(
                    kind="SECURITY_REJECT",
                    caller_org=caller_org,
                    target_org=target_org,
                    target_name=service_name,
                    operation=operation,
                    status="REJECTED",
                    http_status=403,
                    correlation_id=corr,
                    idempotency_key=idem,
                    error_code=exc.code,
                    error_message=str(exc),
                    chaos_tags=attempt_tags,
                )
                raise
            except Exception as exc:
                self._record_trace(
                    kind="SERVICE_CALL",
                    caller_org=caller_org,
                    target_org=target_org,
                    target_name=service_name,
                    operation=operation,
                    status="ERROR",
                    http_status=422,
                    correlation_id=corr,
                    idempotency_key=idem,
                    error_code=getattr(exc, "code", type(exc).__name__),
                    error_message=str(exc),
                    chaos_tags=attempt_tags,
                )
                raise
        assert last_res is not None
        return last_res

    def deliver_webhook(
        self,
        caller_org: str,
        target_org: str,
        service_name: str,
        webhook_name: str,
        *,
        payload: Mapping[str, Any],
        idempotency_key: str | None = None,
        correlation_id: str | None = None,
        bypass_buffer: bool = False,
    ) -> GatewayCallResult | None:
        """Deliver an OpenAPI ``@webhook`` callback across organizations (supports out-of-order buffering)."""
        idem = idempotency_key or f"wh_{uuid.uuid4().hex[:12]}"
        corr = correlation_id or f"corr_{uuid.uuid4().hex[:12]}"
        if self.chaos.buffer_webhooks and not bypass_buffer:
            self._buffered_webhooks.append(
                _BufferedWebhook(
                    caller_org=caller_org,
                    target_org=target_org,
                    service_name=service_name,
                    webhook_name=webhook_name,
                    payload=dict(payload),
                    idempotency_key=idem,
                    correlation_id=corr,
                )
            )
            return None

        target_node = self._require_node(target_org)
        req_ctx, chaos_tags = self._build_request_context(
            caller_org=caller_org,
            target_node=target_node,
            idempotency_key=idem,
            correlation_id=corr,
            payload=payload,
        )
        attempts = 1 + max(0, int(self.chaos.duplicate_delivery_count))
        last_res: GatewayCallResult | None = None
        for idx in range(attempts):
            attempt_tags = tuple(chaos_tags + (["DUPLICATE_WEBHOOK"] if idx > 0 else []))
            try:
                res = target_node.gateway.deliver_webhook(
                    service_name,
                    webhook_name,
                    request_context=req_ctx,
                    idempotency_key=idem,
                    **dict(payload),
                )
                last_res = res
                self._record_trace(
                    kind="WEBHOOK",
                    caller_org=caller_org,
                    target_org=target_org,
                    target_name=service_name,
                    operation=webhook_name,
                    status=res.status,
                    http_status=res.http_status,
                    correlation_id=corr,
                    idempotency_key=idem,
                    chaos_tags=attempt_tags,
                )
            except GovernanceViolationError as exc:
                self._record_trace(
                    kind="SECURITY_REJECT",
                    caller_org=caller_org,
                    target_org=target_org,
                    target_name=service_name,
                    operation=webhook_name,
                    status="REJECTED",
                    http_status=403,
                    correlation_id=corr,
                    idempotency_key=idem,
                    error_code=exc.code,
                    error_message=str(exc),
                    chaos_tags=attempt_tags,
                )
                raise
            except Exception as exc:
                self._record_trace(
                    kind="WEBHOOK",
                    caller_org=caller_org,
                    target_org=target_org,
                    target_name=service_name,
                    operation=webhook_name,
                    status="ERROR",
                    http_status=422,
                    correlation_id=corr,
                    idempotency_key=idem,
                    error_code=getattr(exc, "code", type(exc).__name__),
                    error_message=str(exc),
                    chaos_tags=attempt_tags,
                )
                raise
        return last_res

    def flush_buffered_webhooks(self, *, reverse: bool = False) -> list[GatewayCallResult]:
        """Deliver buffered webhooks in FIFO or reversed (out-of-order chaos) order."""
        items = list(self._buffered_webhooks)
        self._buffered_webhooks.clear()
        if reverse:
            items.reverse()
        out: list[GatewayCallResult] = []
        for item in items:
            res = self.deliver_webhook(
                item.caller_org,
                item.target_org,
                item.service_name,
                item.webhook_name,
                payload=item.payload,
                idempotency_key=item.idempotency_key,
                correlation_id=item.correlation_id,
                bypass_buffer=True,
            )
            if res is not None:
                out.append(res)
        return out

    def dispatch_a2a(
        self,
        caller_org: str,
        target_org: str,
        target_role: str,
        skill_or_sop: str,
        *,
        payload: Mapping[str, Any],
        correlation_id: str | None = None,
        async_mode: bool = False,
    ) -> GatewayCallResult:
        """Dispatch an A2A skill/SOP negotiation strictly through the target node's public ``Role``."""
        target_node = self._require_node(target_org)
        idem = f"a2a_{uuid.uuid4().hex[:12]}"
        corr = correlation_id or f"corr_{uuid.uuid4().hex[:12]}"
        req_ctx, chaos_tags = self._build_request_context(
            caller_org=caller_org,
            target_node=target_node,
            idempotency_key=idem,
            correlation_id=corr,
            payload=payload,
        )
        try:
            res = target_node.gateway.invoke_agent(
                target_role,
                skill_or_sop,
                request_context=req_ctx,
                async_mode=async_mode,
                **dict(payload),
            )
            self._record_trace(
                kind="A2A_DISPATCH",
                caller_org=caller_org,
                target_org=target_org,
                target_name=target_role,
                operation=skill_or_sop,
                status=res.status,
                http_status=res.http_status,
                correlation_id=corr,
                idempotency_key=idem,
                chaos_tags=tuple(chaos_tags),
            )
            return res
        except GovernanceViolationError as exc:
            self._record_trace(
                kind="SECURITY_REJECT",
                caller_org=caller_org,
                target_org=target_org,
                target_name=target_role,
                operation=skill_or_sop,
                status="REJECTED",
                http_status=403,
                correlation_id=corr,
                idempotency_key=idem,
                error_code=exc.code,
                error_message=str(exc),
                chaos_tags=tuple(chaos_tags),
            )
            raise

    def make_service_adapter(
        self,
        *,
        caller_org: str,
        target_org: str,
        target_service: str,
        operations: tuple[str, ...],
        protocol_id: str = "federation",
        protocol_version: str = "1.0.0",
        on_completed: Callable[[OntologyRuntime, dict[str, Any], Any], None] | None = None,
        on_failed: Callable[[OntologyRuntime, dict[str, Any], Exception], None] | None = None,
        actor_role: str | None = None,
        pass_envelope: bool = False,
    ) -> ServiceAdapter:
        """Build a standard ``ServiceAdapter`` backed by ``InProcessFederationBus``."""
        impl_map: dict[str, Callable[..., Any]] = {}
        for op_name in operations:
            def _make_handler(opn: str) -> Callable[..., Any]:
                def _call(**kwargs: Any) -> Any:
                    idem = kwargs.pop("idempotency_key", None)
                    corr = kwargs.pop("correlation_id", None)
                    gw_res = self.invoke_service(
                        caller_org,
                        target_org,
                        target_service,
                        opn,
                        payload=kwargs,
                        protocol_id=protocol_id,
                        protocol_version=protocol_version,
                        idempotency_key=idem,
                        correlation_id=corr,
                        pass_envelope=pass_envelope,
                    )
                    val = gw_res.result
                    if isinstance(val, Value):
                        return val.model_dump(mode="json")
                    return val
                return _call

            impl_map[op_name] = _make_handler(op_name)

        return ServiceAdapter(
            impl_map,
            on_completed=on_completed,
            on_failed=on_failed,
            actor_role=actor_role,
        )

    def make_agent_adapter(
        self,
        *,
        caller_org: str,
        target_org: str,
        target_role: str,
        skill_map: Mapping[str, str] | None = None,
        on_result: Callable[[OntologyRuntime, dict[str, Any], GatewayCallResult], None] | None = None,
        actor_role: str | None = None,
    ) -> _BusA2AAdapter:
        """Build an A2A outbound adapter routing ``WorkItem``s to a peer's public ``Role``."""
        return _BusA2AAdapter(
            self,
            caller_org=caller_org,
            target_org=target_org,
            target_role=target_role,
            skill_map=skill_map,
            on_result=on_result,
            actor_role=actor_role,
        )

    def advance_all_clocks(
        self,
        delta: timedelta | None = None,
        *,
        days: float = 0,
        hours: float = 0,
        minutes: float = 0,
        seconds: float = 0,
    ) -> dict[str, list[Any]]:
        """Advance federation time and every registered node's ``Clock`` synchronously."""
        step = delta if delta is not None else timedelta(days=days, hours=hours, minutes=minutes, seconds=seconds)
        target_time = self.now + step
        self.now = target_time
        out: dict[str, list[Any]] = {}
        for org_id, node in self.nodes.items():
            out[org_id] = node.clock.advance_to(target_time)
            self._record_trace(
                kind="CLOCK_TICK",
                caller_org="__clock__",
                target_org=org_id,
                target_name="Clock",
                operation="advance_to",
                status="OK",
                http_status=200,
                correlation_id=f"clock_{self._seq + 1}",
                idempotency_key=f"clock_{org_id}_{target_time.isoformat()}",
            )
        return out

    def collect_outbox_failures(self) -> list[dict[str, Any]]:
        """Inspect every registered node's Outbox for failed or dead-letter entries."""
        failures: list[dict[str, Any]] = []
        for org_id, node in self.nodes.items():
            list_fn = getattr(node.runtime, "list_outbox", None)
            if not callable(list_fn):
                continue
            for row in list_fn():
                st = str(row.get("status") or "").upper()
                if st in ("FAILED", "DEAD_LETTER", "ERROR"):
                    failures.append({"org_id": org_id, **dict(row)})
        return failures


__all__ = [
    "FederationTrustPolicy",
    "FederationChaosPolicy",
    "FederationTraceEvent",
    "FederationNode",
    "InProcessFederationBus",
    "sign_federation_payload",
]
