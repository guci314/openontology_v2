"""HTTP thin-wrapper tests (AI-FDE transport layer) for hello_world.

These tests exercise the real network boundary: a stdlib ``HelloHTTPServer`` bound to
127.0.0.1 on an ephemeral port, called through ``urllib`` as an external person would.
The wrapper must only expose the public ``HelloService`` (via ``RuntimeGateway``), map
``X-Client-Id`` to the gateway's external caller context, and leave zero ledger /
WorkItem traces for the read-only ``greet`` operation.
"""

from __future__ import annotations

import json
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[4]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest

from examples._archive.hello_world.runtime.hello_world_http import make_http_server
from examples._archive.hello_world.runtime.hello_world_runtime import build_runtime
from openontology import Actor, WorkItem
from openontology.runtime import OntologyRuntime

# Bypass any environment HTTP proxy: the test talks to 127.0.0.1 only.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


@pytest.fixture()
def live_server():
    runtime = build_runtime()
    server = make_http_server(runtime, host="127.0.0.1", port=0)
    thread = threading.Thread(
        target=server.serve_forever,
        kwargs={"poll_interval": 0.05},
        daemon=True,
    )
    thread.start()
    try:
        yield server, runtime
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        runtime.close()


def _call(
    server,
    method: str,
    path: str,
    *,
    json_body=None,
    raw_body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict]:
    hdrs = dict(headers or {})
    data = raw_body
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
    if data is not None:
        hdrs.setdefault("Content-Type", "application/json")
    url = f"http://127.0.0.1:{server.server_address[1]}{path}"
    request = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with _OPENER.open(request, timeout=5) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def _assert_no_side_effects(runtime: OntologyRuntime) -> None:
    assert runtime.ledger(limit=30) == []
    assert runtime.dispatch_log == []
    sdk = runtime.osdk(Actor(actor_id="audit:admin", role="admin"))
    assert sdk.objects(WorkItem).all() == []


def test_external_curl_style_get_greets_and_leaves_zero_trace(live_server) -> None:
    server, runtime = live_server

    status, payload = _call(
        server,
        "GET",
        "/HelloService/greet?name=World",
        headers={"X-Client-Id": "partner:alice"},
    )
    assert status == 200
    assert payload == {"ok": True, "result": "Hello, World!"}

    # Unicode name is URL-decoded and round-tripped through JSON.
    status, payload = _call(
        server,
        "GET",
        "/HelloService/greet?name=" + urllib.parse.quote("你好"),
    )
    assert status == 200
    assert payload == {"ok": True, "result": "Hello, 你好!"}

    _assert_no_side_effects(runtime)


def test_external_post_json_greets_and_anonymous_is_safe(live_server) -> None:
    server, runtime = live_server

    status, payload = _call(
        server,
        "POST",
        "/HelloService/greet",
        json_body={"name": "Ada"},
        headers={"X-Client-Id": "partner:ada"},
    )
    assert status == 200
    assert payload == {"ok": True, "result": "Hello, Ada!"}

    # No X-Client-Id: the gateway falls back to external:anonymous (still not admin/unmasked).
    status, payload = _call(server, "POST", "/HelloService/greet", json_body={"name": "Anonymous"})
    assert status == 200
    assert payload == {"ok": True, "result": "Hello, Anonymous!"}

    _assert_no_side_effects(runtime)


def test_route_and_input_errors_are_mapped_to_http_status(live_server) -> None:
    server, runtime = live_server
    ctx = {"X-Client-Id": "partner:error-case"}

    # Missing required ``name`` -> gateway params validation.
    status, payload = _call(server, "GET", "/HelloService/greet", headers=ctx)
    assert status == 400
    assert payload["ok"] is False and payload["error_code"] == "INVALID_PARAMS"

    # Wrong JSON type for ``name``.
    status, payload = _call(server, "POST", "/HelloService/greet", json_body={"name": 123}, headers=ctx)
    assert status == 400
    assert payload["error_code"] == "INVALID_PARAMS"

    # Unknown operation / service.
    status, payload = _call(server, "GET", "/HelloService/nope?name=World", headers=ctx)
    assert status == 404
    assert payload["error_code"] == "UNKNOWN_OPERATION"
    status, payload = _call(server, "GET", "/MissingService/greet?name=World", headers=ctx)
    assert status == 404
    assert payload["error_code"] == "UNKNOWN_SERVICE"

    # Malformed JSON body / non-object JSON body.
    status, payload = _call(server, "POST", "/HelloService/greet", raw_body=b"{not json", headers=ctx)
    assert status == 400
    assert payload["error_code"] == "INVALID_JSON"
    status, payload = _call(server, "POST", "/HelloService/greet", raw_body=b"[1, 2]", headers=ctx)
    assert status == 400
    assert payload["error_code"] == "INVALID_JSON"

    # Method and malformed route.
    status, payload = _call(server, "DELETE", "/HelloService/greet?name=World", headers=ctx)
    assert status == 405
    assert payload["error_code"] == "METHOD_NOT_ALLOWED"
    for bad_path in ("/", "/HelloService", "/HelloService/greet/extra"):
        status, payload = _call(server, "GET", bad_path, headers=ctx)
        assert status == 404
        assert payload["error_code"] == "NOT_FOUND"

    _assert_no_side_effects(runtime)


def test_role_headers_cannot_escalate_the_external_actor(live_server) -> None:
    server, runtime = live_server
    # The wrapper must never derive role/unmasked from request headers.  If it did,
    # role=admin would be rejected by RuntimeGateway with GATEWAY_UNSAFE_ACTOR (403).
    spoof_headers = {
        "X-Client-Id": "root",
        "X-Role": "admin",
        "X-Unmasked": "true",
        "Role": "admin",
        "X-Actor-Role": "admin",
    }
    status, payload = _call(server, "GET", "/HelloService/greet?name=Spoof", headers=spoof_headers)
    assert status == 200
    assert payload == {"ok": True, "result": "Hello, Spoof!"}
    _assert_no_side_effects(runtime)
