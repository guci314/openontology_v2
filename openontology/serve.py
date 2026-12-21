"""Zero-dependency stdlib HTTP thin wrapper over ``RuntimeGateway`` (RFC-0002).

Launch any ontology's public Services (OpenAPI 3.1) and public Roles (A2A Agent Cards)
with a single command::

    python -m openontology.serve path/to/app_runtime.py --host 127.0.0.1 --port 8080

Routes exposed strictly through ``RuntimeGateway`` (Gate 6 — zero private Entity/Service access):
* ``GET  /health``                         -- Health & exposed public surface summary
* ``GET  /openapi.json``                   -- Deterministic OpenAPI 3.1 contract for public Services
* ``GET  /.well-known/agent-card.json``    -- Deterministic A2A Agent Cards for public Roles
* ``GET  /<ServiceName>/<op_name>?...``    -- Invoke a public ``@op(readonly=True)`` Service op
* ``POST /<ServiceName>/<op_name>``        -- Invoke any public Service ``@op`` with JSON body
* ``POST /agents/<RoleName>/<skill_or_op>``-- Invoke a public ``Role`` (supports 202 async degradation)

Caller identity (never ``admin``, never ``unmasked``, never client-asserted RLS):
* ``X-Actor-Id`` -> ``Actor.actor_id`` (defaults to ``"ext:anonymous"``)
* RLS tags MUST be derived server-side by a custom authenticated ``resolve_actor``
  callback (e.g. JWT / mTLS claims). Client ``X-RLS-*`` headers are NEVER trusted.
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import parse_qs, unquote, urlparse

from .dsl import Actor
from .errors import GovernanceViolationError, InvariantError, NotFoundError, OpenOntologyError, PermissionDeniedError
from .runtime import OntologyRuntime, RuntimeGateway
from .runtime.loader import build_persistent_runtime as _build_persistent_runtime
from .runtime.security import sanitize_error_message

_DEFAULT_MAX_BODY_BYTES = 2 * 1024 * 1024  # 2 MiB


def default_http_actor_resolver(request_context: Mapping[str, Any]) -> Actor:
    """Default least-privilege inbound Actor resolver (never trusts client-asserted RLS tags)."""
    actor_id = str(request_context.get("actor_id") or "").strip() or "ext:anonymous"
    return Actor(actor_id=actor_id, role="ExternalConsumer", rls_tags={}, unmasked=False)


def _extract_request_context(headers: Any) -> dict[str, Any]:
    actor_id = (headers.get("X-Actor-Id") or headers.get("X-Client-Id") or "").strip()
    raw_headers = {str(k).lower(): str(v).strip() for k, v in headers.items()}
    return {
        "actor_id": actor_id or "ext:anonymous",
        "headers": raw_headers,
    }


def _http_status_for_error(exc: Exception) -> int:
    if isinstance(exc, NotFoundError):
        return 404
    if isinstance(exc, PermissionDeniedError):
        return 403
    if isinstance(exc, GovernanceViolationError):
        if exc.code == "PAYLOAD_TOO_LARGE":
            return 413
        return 403 if exc.code in ("PUBLIC_BOUNDARY_REQUIRED", "GATEWAY_UNSAFE_ACTOR") else 400
    if isinstance(exc, InvariantError):
        return 422
    if isinstance(exc, (ValueError, json.JSONDecodeError)):
        return 400
    return 500


def _safe_http_error(exc: Exception) -> tuple[int, dict[str, Any]]:
    status = _http_status_for_error(exc)
    if status >= 500 and not isinstance(exc, OpenOntologyError):
        return status, {
            "ok": False,
            "error": "INTERNAL_SERVER_ERROR",
            "message": "Internal server error",
        }
    return status, {
        "ok": False,
        "error": getattr(exc, "code", type(exc).__name__),
        "message": sanitize_error_message(str(exc)),
    }


def create_http_gateway_server(
    runtime: OntologyRuntime,
    *,
    host: str = "127.0.0.1",
    port: int = 8080,
    resolve_actor: Callable[[Mapping[str, Any]], Actor] | None = None,
    sync_agent_timeout_seconds: float | None = 30.0,
    require_auth_header: bool = False,
    bearer_token: str | None = None,
    max_body_bytes: int = _DEFAULT_MAX_BODY_BYTES,
) -> tuple[ThreadingHTTPServer, RuntimeGateway]:
    """Create a stdlib ``ThreadingHTTPServer`` backed strictly by ``RuntimeGateway``."""
    gateway = RuntimeGateway(
        runtime,
        resolve_actor=resolve_actor or default_http_actor_resolver,
        sync_agent_timeout_seconds=sync_agent_timeout_seconds,
    )

    class _GatewayHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            sys.stderr.write(f"[openontology.serve] {self.address_string()} - {format % args}\n")

        def _send_json(self, status: int, payload: Any, *, request_id: str | None = None) -> None:
            rid = request_id or f"req_{uuid.uuid4().hex[:12]}"
            if isinstance(payload, dict) and "request_id" not in payload and "openapi" not in payload:
                payload = {**payload, "request_id": rid}
            body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Request-Id", rid)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header(
                "Access-Control-Allow-Headers",
                "Content-Type, Authorization, X-Actor-Id, X-Client-Id, Idempotency-Key",
            )
            self.end_headers()
            self.wfile.write(body)

        def _check_auth(self) -> bool:
            if bearer_token is not None:
                auth_hdr = (self.headers.get("Authorization") or "").strip()
                expected = f"Bearer {bearer_token}"
                if not hmac.compare_digest(auth_hdr, expected):
                    self._send_json(
                        401,
                        {"ok": False, "error": "UNAUTHORIZED", "message": "Invalid or missing Bearer token"},
                    )
                    return False
                return True
            if not require_auth_header:
                return True
            has_id = bool(
                (self.headers.get("X-Actor-Id") or self.headers.get("X-Client-Id") or self.headers.get("Authorization") or "").strip()
            )
            if not has_id:
                self._send_json(
                    401,
                    {"ok": False, "error": "UNAUTHORIZED", "message": "Missing required X-Actor-Id or Authorization header"},
                )
                return False
            return True

        def _read_json_body(self) -> dict[str, Any]:
            raw_len = int(self.headers.get("Content-Length") or "0")
            if raw_len <= 0:
                return {}
            if max_body_bytes > 0 and raw_len > max_body_bytes:
                raise GovernanceViolationError(
                    f"Request body exceeds maximum allowed size ({max_body_bytes} bytes)",
                    code="PAYLOAD_TOO_LARGE",
                )
            raw = self.rfile.read(raw_len).decode("utf-8")
            if not raw.strip():
                return {}
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise ValueError("Request JSON body must be an object")
            return parsed

        def do_OPTIONS(self) -> None:  # noqa: N802
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header(
                "Access-Control-Allow-Headers",
                "Content-Type, Authorization, X-Actor-Id, X-Client-Id, Idempotency-Key",
            )
            self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            try:
                if path == "/health":
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "ontology": runtime.ontology.name,
                            "public_services": sorted(runtime.ontology.public_services.keys()),
                            "public_roles": sorted(runtime.ontology.public_roles.keys()),
                        },
                    )
                    return
                if path == "/openapi.json":
                    per_service = runtime.ontology.export_public_openapi()
                    merged_paths: dict[str, Any] = {}
                    for doc in per_service.values():
                        if isinstance(doc, Mapping) and isinstance(doc.get("paths"), Mapping):
                            merged_paths.update(doc["paths"])
                    self._send_json(
                        200,
                        {
                            "openapi": "3.1.0",
                            "info": {"title": runtime.ontology.name, "version": "1.0.0"},
                            "paths": merged_paths,
                        },
                    )
                    return
                if path == "/.well-known/agent-card.json":
                    self._send_json(200, runtime.ontology.export_public_agent_cards())
                    return

                parts = [unquote(p) for p in path.lstrip("/").split("/") if p]
                if len(parts) == 2:
                    if not self._check_auth():
                        return
                    sname, op_name = parts
                    svc = runtime.ontology.services.get(sname)
                    if svc is not None and svc.public:
                        op_spec = svc.operations.get(op_name)
                        if op_spec is not None and not op_spec.readonly:
                            self._send_json(
                                405,
                                {
                                    "ok": False,
                                    "error": "METHOD_NOT_ALLOWED",
                                    "message": f"Mutating op {sname}.{op_name} requires HTTP POST",
                                },
                            )
                            return
                    q_params = {k: (v[0] if len(v) == 1 else v) for k, v in parse_qs(parsed.query).items()}
                    res = gateway.invoke_service(
                        sname,
                        op_name,
                        request_context=_extract_request_context(self.headers),
                        **q_params,
                    )
                    self._send_json(res.http_status, {"ok": res.status == "OK", **res.model_dump(mode="json")})
                    return

                self._send_json(404, {"ok": False, "error": "NOT_FOUND", "message": f"Unknown path {path!r}"})
            except Exception as exc:
                st, err_body = _safe_http_error(exc)
                self._send_json(st, err_body)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            parts = [unquote(p) for p in path.lstrip("/").split("/") if p]
            try:
                if not self._check_auth():
                    return
                body = self._read_json_body()
                req_ctx = _extract_request_context(self.headers)
                if len(parts) == 3 and parts[0] == "agents":
                    role_name, skill_or_op = parts[1], parts[2]
                    async_mode = bool(body.pop("async_mode", False))
                    summary = str(body.pop("summary", "") or f"Inbound {role_name}.{skill_or_op}")
                    res = gateway.invoke_agent(
                        role_name,
                        skill_or_op,
                        request_context=req_ctx,
                        async_mode=async_mode,
                        summary=summary,
                        payload=body,
                    )
                    self._send_json(res.http_status, {"ok": res.status in ("OK", "ACCEPTED", "PENDING"), **res.model_dump(mode="json")})
                    return

                if len(parts) == 2:
                    sname, op_name = parts
                    safe_body = {k: v for k, v in body.items() if k != "request_context"}
                    svc = runtime.ontology.services.get(sname)
                    op_spec = svc.operations.get(op_name) if svc is not None else None
                    if op_spec is not None and op_spec.is_webhook:
                        hdr_idem = (
                            self.headers.get("Idempotency-Key")
                            or self.headers.get("X-Idempotency-Key")
                            or ""
                        ).strip() or None
                        res = gateway.deliver_webhook(
                            sname,
                            op_name,
                            request_context=req_ctx,
                            idempotency_key=hdr_idem,
                            **safe_body,
                        )
                    else:
                        res = gateway.invoke_service(sname, op_name, request_context=req_ctx, **safe_body)
                    self._send_json(res.http_status, {"ok": res.status == "OK", **res.model_dump(mode="json")})
                    return

                self._send_json(404, {"ok": False, "error": "NOT_FOUND", "message": f"Unknown path {path!r}"})
            except Exception as exc:
                st, err_body = _safe_http_error(exc)
                self._send_json(st, err_body)

    server = ThreadingHTTPServer((host, int(port)), _GatewayHandler)
    return server, gateway


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m openontology.serve",
        description="Serve an OpenOntology v4 RuntimeGateway over stdlib HTTP (OpenAPI 3.1 + A2A Agent Cards).",
    )
    parser.add_argument("runtime_module", help="Path to runtime .py file or Python module name")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8080, help="Bind port (default: 8080)")
    parser.add_argument("--factory", default=None, help="Runtime factory function name (default: build_runtime)")
    parser.add_argument("--db-path", default=None, help="Optional SQLite DB file path for persistent mode")
    parser.add_argument("--require-auth", action="store_true", help="Reject requests missing X-Actor-Id/Authorization with 401")
    parser.add_argument(
        "--bearer-token",
        default=None,
        help="Optional static Bearer token (falls back to OO_BEARER_TOKEN env var when set)",
    )
    args = parser.parse_args(argv)

    db_url = f"sqlite:///{Path(args.db_path).expanduser().resolve()}" if args.db_path else None
    adapter_dir = str(Path(args.db_path).expanduser().resolve().parent) if args.db_path else None
    mode = "live" if db_url else "sandbox"
    rt, _, _ = _build_persistent_runtime(
        args.runtime_module,
        factory=args.factory,
        mode=mode,
        db_url=db_url,
        adapter_state_dir=adapter_dir,
    )
    eff_bearer = args.bearer_token or os.environ.get("OO_BEARER_TOKEN") or None
    server, _ = create_http_gateway_server(
        rt,
        host=args.host,
        port=args.port,
        require_auth_header=bool(args.require_auth),
        bearer_token=eff_bearer,
    )
    bind_host, bind_port = server.server_address
    sys.stderr.write(
        f"[openontology.serve] Serving {rt.ontology.name!r} on http://{bind_host}:{bind_port} "
        f"(public_services={sorted(rt.ontology.public_services)}, public_roles={sorted(rt.ontology.public_roles)})\n"
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        rt.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
