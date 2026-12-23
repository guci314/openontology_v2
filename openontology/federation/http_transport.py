"""Zero-Dependency Stdlib HTTP Federation Outbound Adapters (RFC-0006 Phase 2).

Pairs with ``openontology.serve.create_http_gateway_server(..., trust_policy=...)`` to let
autonomous M0 runtimes communicate across real network/process boundaries with:
* Remote OpenAPI 3.1 contract verification (``GET /openapi.json``)
* Remote A2A Agent Card discovery (``GET /.well-known/agent-card.json``)
* Constant-time HMAC-SHA256 request signing & anti-replay timestamps (``X-Federation-*``)
* Idempotency keys (``Idempotency-Key``) & causal correlation propagation (``X-Correlation-Id``)
* Prompt-injection perimeter wrapping (``<untrusted_inbound_data>``) on outbound A2A dispatches
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Callable, Mapping, Sequence

from ..dsl import Actor
from ..errors import GovernanceViolationError, InvariantError, NotFoundError, OpenOntologyError, PermissionDeniedError
from ..runtime.adapters import ServiceAdapter
from ..runtime.engine import OntologyRuntime
from ..runtime.security import json_safe
from .bus import _canonical_json, sign_federation_payload
from .contracts import ProtocolPackSpec


def _raise_remote_error(status: int, body: Mapping[str, Any]) -> None:
    code = str(body.get("error") or f"HTTP_{status}")
    msg = str(body.get("message") or f"Remote federation HTTP {status}")
    if status == 404:
        raise NotFoundError(msg, code=code)
    if status == 401 or (status == 403 and code.startswith(("FEDERATION_", "PUBLIC_BOUNDARY", "GATEWAY_"))):
        raise GovernanceViolationError(msg, code=code)
    if status == 403:
        raise PermissionDeniedError(msg, code=code)
    if status == 422:
        raise InvariantError(msg, code=code)
    raise OpenOntologyError(msg, code=code)


class HttpOpenApiServiceAdapter:
    """Zero-dependency HTTP client speaking OpenOntology OpenAPI 3.1 + HMAC federation headers."""

    def __init__(
        self,
        *,
        base_url: str,
        caller_org: str,
        service_name: str,
        shared_secret: str | None = None,
        bearer_token: str | None = None,
        timeout_seconds: float = 15.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.caller_org = caller_org
        self.service_name = service_name
        self.shared_secret = shared_secret
        self.bearer_token = bearer_token
        self.timeout_seconds = float(timeout_seconds)

    def _build_headers(
        self,
        *,
        signed_payload: Mapping[str, Any],
        idempotency_key: str,
        correlation_id: str,
        timestamp_override: int | None = None,
        signature_override: str | None = None,
        org_override: str | None = None,
    ) -> dict[str, str]:
        ts = int(timestamp_override if timestamp_override is not None else time.time())
        headers: dict[str, str] = {
            "Content-Type": "application/json; charset=utf-8",
            "X-Actor-Id": f"fed:{org_override or self.caller_org}",
            "X-Federation-Org": org_override or self.caller_org,
            "X-Federation-Timestamp": str(ts),
            "Idempotency-Key": idempotency_key,
            "X-Correlation-Id": correlation_id,
        }
        if self.bearer_token:
            headers["Authorization"] = f"Bearer {self.bearer_token}"
        if signature_override is not None:
            headers["X-Federation-Signature"] = signature_override
        elif self.shared_secret is not None:
            headers["X-Federation-Signature"] = sign_federation_payload(
                self.shared_secret,
                timestamp=ts,
                idempotency_key=idempotency_key,
                payload=signed_payload,
            )
        return headers

    def _do_request(self, req: urllib.request.Request) -> dict[str, Any]:
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            raw_err = exc.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw_err)
            except Exception:
                parsed = {"error": f"HTTP_{exc.code}", "message": raw_err or str(exc)}
            _raise_remote_error(exc.code, parsed)
            raise  # unreachable

    def fetch_openapi(self) -> dict[str, Any]:
        """Fetch the remote gateway's live OpenAPI 3.1 contract document."""
        req = urllib.request.Request(f"{self.base_url}/openapi.json", method="GET")
        return self._do_request(req)

    def verify_remote_contract(self, pack: ProtocolPackSpec) -> list[str]:
        """Verify that the remote HTTP endpoint exposes every required op & webhook in ``pack``."""
        doc = self.fetch_openapi()
        paths = doc.get("paths") if isinstance(doc, Mapping) else {}
        webhooks = doc.get("webhooks") if isinstance(doc, Mapping) else {}
        if not isinstance(paths, Mapping):
            return ["Remote /openapi.json missing 'paths' object"]
        if not isinstance(webhooks, Mapping):
            webhooks = {}
        violations: list[str] = []
        req_ops = pack.required_service_ops()
        for iface_name, ops in req_ops.items():
            for op_name, meta in ops.items():
                expected_path = f"/{self.service_name}/{op_name}"
                if meta["is_webhook"]:
                    wh_entry = webhooks.get(op_name) or webhooks.get(f"{self.service_name}.{op_name}") or paths.get(expected_path)
                    if wh_entry is None:
                        violations.append(
                            f"Remote gateway {self.base_url} missing webhook {op_name!r} required by {iface_name}"
                        )
                    continue
                if expected_path not in paths:
                    violations.append(
                        f"Remote gateway {self.base_url} missing {expected_path} required by {iface_name}"
                    )
                    continue
                path_item = paths[expected_path]
                expected_method = "get" if meta["readonly"] else "post"
                if isinstance(path_item, Mapping) and expected_method not in path_item:
                    violations.append(
                        f"Remote path {expected_path} missing HTTP {expected_method.upper()} method"
                    )
        return violations

    def invoke(
        self,
        operation: str,
        *,
        payload: Mapping[str, Any] | None = None,
        readonly: bool = False,
        idempotency_key: str | None = None,
        correlation_id: str | None = None,
        timestamp_override: int | None = None,
        signature_override: str | None = None,
        org_override: str | None = None,
    ) -> dict[str, Any]:
        """Invoke a remote public ``Service`` ``@op`` or ``@webhook`` over signed HTTP."""
        idem = idempotency_key or f"http_{uuid.uuid4().hex[:12]}"
        corr = correlation_id or f"corr_{uuid.uuid4().hex[:12]}"
        clean_payload = json_safe(dict(payload or {}))
        encoded_svc = urllib.parse.quote(self.service_name, safe="")
        encoded_op = urllib.parse.quote(operation, safe="")

        if readonly:
            # Query strings arrive as strings on the server; sign exact stringified map so HMAC matches 1:1
            str_params = {str(k): str(v) for k, v in clean_payload.items()}
            qs = urllib.parse.urlencode(str_params)
            url = f"{self.base_url}/{encoded_svc}/{encoded_op}" + (f"?{qs}" if qs else "")
            headers = self._build_headers(
                signed_payload=str_params,
                idempotency_key=idem,
                correlation_id=corr,
                timestamp_override=timestamp_override,
                signature_override=signature_override,
                org_override=org_override,
            )
            req = urllib.request.Request(url, headers=headers, method="GET")
            return self._do_request(req)

        url = f"{self.base_url}/{encoded_svc}/{encoded_op}"
        headers = self._build_headers(
            signed_payload=clean_payload,
            idempotency_key=idem,
            correlation_id=corr,
            timestamp_override=timestamp_override,
            signature_override=signature_override,
            org_override=org_override,
        )
        body_bytes = json.dumps(clean_payload, ensure_ascii=False, default=str).encode("utf-8")
        req = urllib.request.Request(url, data=body_bytes, headers=headers, method="POST")
        return self._do_request(req)

    def deliver_webhook(
        self,
        webhook_name: str,
        *,
        payload: Mapping[str, Any],
        idempotency_key: str | None = None,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        """Deliver a signed, idempotent OpenAPI ``@webhook`` callback over HTTP POST."""
        return self.invoke(
            webhook_name,
            payload=payload,
            readonly=False,
            idempotency_key=idempotency_key or f"wh_{uuid.uuid4().hex[:12]}",
            correlation_id=correlation_id,
        )

    def as_service_adapter(
        self,
        operations: Sequence[str],
        *,
        readonly_ops: Sequence[str] = (),
        on_completed: Callable[[OntologyRuntime, dict[str, Any], Any], None] | None = None,
        on_failed: Callable[[OntologyRuntime, dict[str, Any], Exception], None] | None = None,
        actor_role: str | None = None,
    ) -> ServiceAdapter:
        """Expose this HTTP client as a first-class OpenOntology ``ServiceAdapter``."""
        ro_set = set(readonly_ops)
        impl_map: dict[str, Callable[..., Any]] = {}
        for op_name in operations:
            def _make_fn(opn: str) -> Callable[..., Any]:
                def _call(**kwargs: Any) -> Any:
                    idem = kwargs.pop("idempotency_key", None)
                    corr = kwargs.pop("correlation_id", None)
                    resp = self.invoke(
                        opn,
                        payload=kwargs,
                        readonly=opn in ro_set,
                        idempotency_key=idem,
                        correlation_id=corr,
                    )
                    return resp.get("result")
                return _call

            impl_map[op_name] = _make_fn(op_name)
        return ServiceAdapter(
            impl_map,
            on_completed=on_completed,
            on_failed=on_failed,
            actor_role=actor_role,
        )


class HttpA2AAgentAdapter:
    """Zero-dependency HTTP A2A outbound adapter targeting a remote peer's public ``Role``."""

    def __init__(
        self,
        *,
        base_url: str,
        caller_org: str,
        target_role: str,
        shared_secret: str | None = None,
        bearer_token: str | None = None,
        skill_map: Mapping[str, str] | None = None,
        actor_role: str | None = None,
        timeout_seconds: float = 30.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.caller_org = caller_org
        self.target_role = target_role
        self.shared_secret = shared_secret
        self.bearer_token = bearer_token
        self.skill_map = dict(skill_map or {})
        self.actor_role = actor_role
        self.timeout_seconds = float(timeout_seconds)

    def fetch_agent_cards(self) -> Any:
        req = urllib.request.Request(f"{self.base_url}/.well-known/agent-card.json", method="GET")
        with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def dispatch(
        self,
        skill_or_sop: str,
        *,
        payload: Mapping[str, Any],
        summary: str = "",
        correlation_id: str | None = None,
        async_mode: bool = False,
    ) -> dict[str, Any]:
        idem = f"a2a_{uuid.uuid4().hex[:12]}"
        corr = correlation_id or f"corr_{uuid.uuid4().hex[:12]}"
        ts = int(time.time())
        body = json_safe(
            {
                "summary": summary or f"A2A {self.target_role}.{skill_or_sop}",
                "async_mode": async_mode,
                "untrusted_inbound_data": f"<untrusted_inbound_data>{_canonical_json(payload)}</untrusted_inbound_data>",
                **dict(payload),
            }
        )
        headers: dict[str, str] = {
            "Content-Type": "application/json; charset=utf-8",
            "X-Actor-Id": f"fed:{self.caller_org}",
            "X-Federation-Org": self.caller_org,
            "X-Federation-Timestamp": str(ts),
            "Idempotency-Key": idem,
            "X-Correlation-Id": corr,
        }
        if self.bearer_token:
            headers["Authorization"] = f"Bearer {self.bearer_token}"
        if self.shared_secret is not None:
            headers["X-Federation-Signature"] = sign_federation_payload(
                self.shared_secret,
                timestamp=ts,
                idempotency_key=idem,
                payload=body,
            )
        encoded_role = urllib.parse.quote(self.target_role, safe="")
        encoded_skill = urllib.parse.quote(skill_or_sop, safe="")
        url = f"{self.base_url}/agents/{encoded_role}/{encoded_skill}"
        req = urllib.request.Request(
            url,
            data=json.dumps(body, ensure_ascii=False, default=str).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw_err = exc.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw_err)
            except Exception:
                parsed = {"error": f"HTTP_{exc.code}", "message": raw_err or str(exc)}
            _raise_remote_error(exc.code, parsed)
            raise  # unreachable

    def handle_work_item(self, runtime: OntologyRuntime, work_item: dict[str, Any]) -> dict[str, Any]:
        """Push a local ``WorkItem`` over signed HTTP A2A and write the peer's receipt back via OSDK."""
        item_id = str(work_item["item_id"])
        op = str(work_item.get("operation") or "")
        skill = self.skill_map.get(op, op)
        payload = dict(work_item.get("payload") or {})
        sdk = runtime.osdk(
            Actor(
                actor_id=f"adapter:http_a2a:{self.target_role}",
                role=self.actor_role or str(work_item.get("to_target") or self.target_role),
            )
        )
        if work_item.get("status") == "OPEN":
            sdk.work_items.start(item_id)

        resp = self.dispatch(
            skill,
            payload=payload,
            summary=str(work_item.get("summary") or f"A2A {skill}"),
            correlation_id=str(payload.get("correlation_id") or f"corr_{item_id}"),
        )
        st = str(resp.get("status") or "")
        res_val = resp.get("result")
        res_dict = res_val if isinstance(res_val, dict) else {"result": res_val}
        if st == "OK":
            sdk.work_items.complete(
                item_id,
                resolution=f"HTTP A2A {self.target_role}.{skill} completed",
                result_payload=json_safe(res_dict),
            )
        elif st == "REJECTED":
            sdk.work_items.reject(
                item_id,
                reason=str(resp.get("error_message") or f"HTTP A2A {self.target_role}.{skill} rejected"),
                result_payload=json_safe(res_dict),
            )
        return resp


__all__ = [
    "HttpOpenApiServiceAdapter",
    "HttpA2AAgentAdapter",
]
