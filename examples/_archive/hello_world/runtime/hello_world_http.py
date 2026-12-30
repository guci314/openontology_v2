"""Minimal HTTP thin wrapper around the Hello World RuntimeGateway (AI-FDE layer).

This module only adapts HTTP to the in-process ``RuntimeGateway``: it parses the
route/params, forwards the ``X-Client-Id`` header as the gateway's
``request_context`` (the gateway fixes the actor role to the non-admin, unmasked
``ExternalConsumer``) and encodes the gateway result as JSON.  All domain
behaviour stays in the pure PIM (``domain/hello_world_domain.py``); every public
boundary / ``public=True`` check stays in ``RuntimeGateway``.

Routes (any public=True Service is reachable; anything else is rejected by the
gateway):
    GET  /<PublicService>/<operation>?name=World
    POST /<PublicService>/<operation>   (JSON object body)

Run from the repository root:
    PYTHONPATH=. python -m examples._archive.hello_world.runtime.hello_world_http --port 8080

As an external caller:
    curl 'http://127.0.0.1:8080/HelloService/greet?name=World'
    curl -X POST 'http://127.0.0.1:8080/HelloService/greet' \\
         -H 'Content-Type: application/json' \\
         -H 'X-Client-Id: partner:alice' \\
         -d '{"name": "World"}'

Success payload: ``{"ok": true, "result": ...}`` (HTTP 200).
Error payload:   ``{"ok": false, "error_code": ..., "message": ...}``.

Deployment notes (this is a demo gateway, not production auth):
* ``X-Client-Id`` is an unauthenticated demo identity; replace it with real
  authentication/authorisation inside ``resolve_actor`` before exposing this
  beyond localhost.
* The server is single-threaded on purpose so the default in-memory SQLite
  runtime stays on one thread; for real traffic use a file-backed ``--db-url``
  and a threaded/ASGI server wrapping the same ``RuntimeGateway``.
"""

from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

from examples._archive.hello_world.runtime.hello_world_runtime import build_gateway, build_runtime
from openontology import (
    GovernanceViolationError,
    InvariantError,
    NotFoundError,
    PermissionDeniedError,
)
from openontology.runtime import OntologyRuntime, RuntimeGateway

#: Hard cap on a POST JSON body (1 MiB) so a single request cannot exhaust memory.
MAX_BODY_BYTES = 1 << 20


class _BadRequest(Exception):
    """Internal control-flow error carrying the HTTP status and error payload."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _parse_route(raw_target: str) -> tuple[list[str], dict[str, list[str]]]:
    split = urlsplit(raw_target)
    parts = [part for part in split.path.rstrip("/").split("/") if part]
    return parts, parse_qs(split.query, keep_blank_values=True)


class HelloHTTPRequestHandler(BaseHTTPRequestHandler):
    """Adapt GET/POST requests to ``RuntimeGateway.invoke_service`` and reply with JSON."""

    server: "HelloHTTPServer"
    server_version = "HelloWorldHTTP/1.0"

    # -- HTTP verbs ---------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802 (stdlib BaseHTTPRequestHandler naming)
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def do_PATCH(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def do_DELETE(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
        # Keep the demo quiet unless an operator wires a real logger.
        return

    # -- Dispatch -----------------------------------------------------------
    def _dispatch(self, method: str) -> None:
        parts, query = _parse_route(self.path)
        if len(parts) != 2:
            self._send_json(
                404,
                {
                    "ok": False,
                    "error_code": "NOT_FOUND",
                    "message": "Route must be /<PublicService>/<operation>",
                },
            )
            return
        service_name, operation = parts
        client_id = (self.headers.get("X-Client-Id") or "").strip()
        request_context = {"client_id": client_id} if client_id else {}

        if method == "GET":
            params: dict[str, Any] = {k: v[-1] for k, v in query.items()}
        else:
            try:
                params = self._read_json_object()
            except _BadRequest as exc:
                self._send_json(
                    exc.status,
                    {"ok": False, "error_code": exc.code, "message": exc.message},
                )
                return

        try:
            call = self.server.gateway.invoke_service(
                service_name,
                operation,
                request_context=request_context,
                **params,
            )
        except NotFoundError as exc:
            self._send_json(404, {"ok": False, "error_code": exc.code, "message": str(exc)})
        except (GovernanceViolationError, PermissionDeniedError) as exc:
            self._send_json(403, {"ok": False, "error_code": exc.code, "message": str(exc)})
        except InvariantError as exc:
            status = 400 if exc.code == "INVALID_PARAMS" else 409
            self._send_json(status, {"ok": False, "error_code": exc.code, "message": str(exc)})
        except Exception as exc:  # pragma: no cover - defensive last resort
            self._send_json(
                500,
                {"ok": False, "error_code": "INTERNAL_ERROR", "message": type(exc).__name__},
            )
        else:
            self._send_json(200, {"ok": True, "result": call.result})

    # -- Request parsing ----------------------------------------------------
    def _read_json_object(self) -> dict[str, Any]:
        raw_length = self.headers.get("Content-Length")
        try:
            length = int(raw_length) if raw_length is not None else 0
        except ValueError as exc:
            raise _BadRequest(400, "INVALID_CONTENT_LENGTH", "Content-Length must be an integer") from exc
        if length < 0:
            raise _BadRequest(400, "INVALID_CONTENT_LENGTH", "Content-Length must be non-negative")
        if length > MAX_BODY_BYTES:
            raise _BadRequest(413, "PAYLOAD_TOO_LARGE", f"Body exceeds {MAX_BODY_BYTES} bytes")

        body = self.rfile.read(length) if length else b""
        if not body.strip():
            return {}
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise _BadRequest(400, "INVALID_JSON", "Request body must be a JSON object") from exc
        if not isinstance(payload, dict):
            raise _BadRequest(400, "INVALID_JSON", "Request body must be a JSON object")
        return payload

    # -- Responses ----------------------------------------------------------
    def _method_not_allowed(self) -> None:
        self._send_json(
            405,
            {
                "ok": False,
                "error_code": "METHOD_NOT_ALLOWED",
                "message": "Use GET or POST",
            },
            extra_headers={"Allow": "GET, POST"},
        )

    def _send_json(
        self,
        status: int,
        payload: dict[str, Any],
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)


class HelloHTTPServer(HTTPServer):
    """Single-threaded HTTP server carrying its gateway and runtime."""

    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        gateway: RuntimeGateway,
        runtime: OntologyRuntime,
        *,
        owns_runtime: bool,
    ) -> None:
        self.gateway = gateway
        self.runtime = runtime
        self._owns_runtime = owns_runtime
        super().__init__(server_address, HelloHTTPRequestHandler)

    def server_close(self) -> None:
        try:
            super().server_close()
        finally:
            if self._owns_runtime:
                self._owns_runtime = False
                self.runtime.close()


def make_http_server(
    runtime: OntologyRuntime | None = None,
    *,
    host: str = "127.0.0.1",
    port: int = 8080,
) -> HelloHTTPServer:
    """Build the inbound HTTP server.

    If ``runtime`` is omitted a zero-arg ``build_runtime()`` brain is created and
    closed together with the server; a caller-supplied runtime stays owned by the caller.
    """
    owns_runtime = runtime is None
    rt = runtime if runtime is not None else build_runtime()
    server = HelloHTTPServer(
        (host, port),
        build_gateway(rt),
        rt,
        owns_runtime=owns_runtime,
    )
    return server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Minimal HTTP thin wrapper for the hello_world RuntimeGateway",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument(
        "--db-url",
        default=None,
        help="Optional SQLite db_url passed to build_runtime (default: in-memory)",
    )
    args = parser.parse_args(argv)

    runtime = build_runtime(db_url=args.db_url)
    server = make_http_server(runtime, host=args.host, port=args.port)
    bound_host, bound_port = server.server_address[:2]
    print(f"hello_world HTTP gateway listening on http://{bound_host}:{bound_port}", flush=True)
    print(f"  curl 'http://{bound_host}:{bound_port}/HelloService/greet?name=World'", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        runtime.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
