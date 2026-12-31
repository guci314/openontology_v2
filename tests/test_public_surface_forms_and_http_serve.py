"""Permanent TDD tests for:
1. oo-m0 `surface="public"` guest mode (pure public Service ontology with ZERO internal Roles).
2. Editable Service form cards (`form_only=True` -> `phase="form"` + `input_schema` on all Service cards).
3. Zero-dependency stdlib HTTP Gateway (`openontology.serve.create_http_gateway_server`).
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

from openontology import Actor, Entity, Ontology, ReadContext, Service, ServiceInterface, TxContext, Value, field, op
from openontology.mcp import create_m0_mcp_server
from openontology.mcp.cards import CardEnvelope
from openontology.runtime import OntologyRuntime
from openontology.serve import create_http_gateway_server


_PUBLIC_ONLY_DOMAIN_SRC = '''from __future__ import annotations
from openontology import Entity, Ontology, ReadContext, Service, ServiceInterface, TxContext, Value, field, op

class GreetingOut(Value):
    message: str
    caller: str

class PublicGreetContract(ServiceInterface):
    @op(readonly=True)
    def greet(self, name: str) -> GreetingOut: ...

    @op
    def record_ping(self, tag: str) -> str: ...

onto = Ontology("public_only_hello")

@onto.entity
class SecretLedger(Entity):
    rec_id: str = field(primary_key=True)
    secret_note: str = field(default="TOP-SECRET", masked=True)

@onto.service
class GreetingService(Service, PublicGreetContract):
    @op(readonly=True, description="向外部访客返回问候语")
    def greet(self, tx: ReadContext, name: str) -> GreetingOut:
        return GreetingOut(message=f"Hello, {name}!", caller=tx.actor.actor_id)

    @op(roles=(), description="记录公开访客打招呼标签")
    def record_ping(self, tx: TxContext, tag: str) -> str:
        tx.add(SecretLedger(rec_id=f"PING-{tag}", secret_note="INTERNAL"))
        return f"pong:{tag}"

@onto.service
class PrivateAdminService(Service):
    """Private internal service (public=False) — must NEVER be reachable via surface='public'."""
    @op(readonly=True)
    def peek_secret(self, tx: ReadContext) -> int:
        return len(tx.query(SecretLedger))
'''

_PUBLIC_ONLY_RUNTIME_SRC = '''from __future__ import annotations
from pathlib import Path
from openontology.runtime import OntologyRuntime
import pub_domain as dom

def build_runtime(*, db_url: str | None = None, adapter_state_dir: str | Path | None = None) -> OntologyRuntime:
    del adapter_state_dir
    return OntologyRuntime(dom.onto, db_url=db_url or "sqlite:///:memory:", auto_dispatch=False)
'''


def test_oo_m0_public_surface_and_editable_form_cards_without_fake_internal_role(tmp_path: Path) -> None:
    dom_path = tmp_path / "pub_domain.py"
    rt_path = tmp_path / "pub_runtime.py"
    dom_path.write_text(_PUBLIC_ONLY_DOMAIN_SRC, encoding="utf-8")
    rt_path.write_text(_PUBLIC_ONLY_RUNTIME_SRC, encoding="utf-8")

    m0 = create_m0_mcp_server()
    try:
        # 1. Pure public-Service ontology (ZERO internal Roles!) opens cleanly via surface="public"
        s = m0.call_tool(
            "open_session",
            {
                "runtime_module": str(rt_path),
                "surface": "public",
                "actor_id": "ext:alice",
                "mode": "sandbox",
            },
        )
        assert s["ok"] is True, s
        sid = s["data"]["session_id"]
        assert s["data"]["surface"] == "public"
        assert s["data"]["actor"]["role"] == "__public__"
        assert s["data"]["actor"]["unmasked"] is False

        # Role card exposes ONLY public services (zero internal entities, zero internal jargon, zero PrivateAdminService)
        wb_card = CardEnvelope.model_validate(s["data"]["card"])
        assert wb_card.card_type == "role"
        assert "公开服务台" in wb_card.title
        assert "RuntimeGateway" not in wb_card.payload["role"]["description"]
        assert wb_card.payload["role"]["can_delegate_to"] == []
        assert wb_card.payload["shortcuts"]["entities"] == []
        ro_names = [f"{op['service']}.{op['operation']}" for op in wb_card.payload["shortcuts"]["readonly_ops"]]
        assert ro_names == ["GreetingService.greet"]
        w_names = [op["name"] for op in wb_card.payload["shortcuts"]["write_ops"]]
        assert w_names == ["GreetingService.record_ping"]

        # 2. Encapsulation Gate 6: direct Entity query & WorkItem inbox & private Service are blocked!
        q_ent = m0.call_tool("query_objects", {"session_id": sid, "entity": "SecretLedger"})
        assert q_ent["ok"] is False and q_ent["error"] == "PUBLIC_SURFACE_ENTITY_FORBIDDEN"

        q_wi = m0.call_tool("work_items", {"session_id": sid, "op": "inbox"})
        assert q_wi["ok"] is False and q_wi["error"] == "PUBLIC_SURFACE_WORKITEM_FORBIDDEN"

        q_priv = m0.call_tool(
            "call_readonly_service",
            {"session_id": sid, "service": "PrivateAdminService", "operation": "peek_secret", "params": {}},
        )
        assert q_priv["ok"] is False and q_priv["error"] == "PUBLIC_BOUNDARY_REQUIRED"

        # 3. form_only=True emits editable phase="form" card with input_schema & prefilled params!
        form_res = m0.call_tool(
            "call_readonly_service",
            {
                "session_id": sid,
                "service": "GreetingService",
                "operation": "greet",
                "params": {"name": "World"},
                "form_only": True,
            },
        )
        assert form_res["ok"] is True
        form_card = CardEnvelope.model_validate(form_res["data"]["card"])
        assert form_card.card_type == "service"
        assert form_card.payload["phase"] == "form"
        assert form_card.payload["params"] == {"name": "World"}
        assert "name" in form_card.payload["input_schema"]["properties"]

        # 4. Readonly execution via RuntimeGateway returns readonly_result card WITH input_schema for re-editing!
        ro_res = m0.call_tool(
            "call_readonly_service",
            {
                "session_id": sid,
                "service": "GreetingService",
                "operation": "greet",
                "params": {"name": "Alice"},
            },
        )
        assert ro_res["ok"] is True
        assert ro_res["data"]["result"] == {"message": "Hello, Alice!", "caller": "ext:alice"}
        ro_card = CardEnvelope.model_validate(ro_res["data"]["card"])
        assert ro_card.payload["phase"] == "readonly_result"
        assert "name" in ro_card.payload["input_schema"]["properties"]

        # 5. Mutating public Service op supports form_only=True, dry_run_action, and invoke_action!
        w_form = m0.call_tool(
            "dry_run_action",
            {"session_id": sid, "action": "GreetingService.record_ping", "params": {"tag": "v1"}, "form_only": True},
        )
        assert w_form["ok"] is True
        assert w_form["data"]["card"]["payload"]["phase"] == "form"
        assert "tag" in w_form["data"]["card"]["payload"]["input_schema"]["properties"]

        dry = m0.call_tool(
            "dry_run_action",
            {"session_id": sid, "action": "GreetingService.record_ping", "params": {"tag": "v1"}},
        )
        assert dry["ok"] is True
        dry_card = CardEnvelope.model_validate(dry["data"]["card"])
        assert dry_card.payload["phase"] == "dry_run_preview"
        assert "tag" in dry_card.payload["input_schema"]["properties"]
    finally:
        m0.session_manager.close_all()  # type: ignore[attr-defined]


def test_stdlib_http_gateway_server_exposes_public_services_and_blocks_private() -> None:
    onto = Ontology("http_gw_test")

    class GreetResp(Value):
        greeting: str
        actor_id: str

    class GreetApi(ServiceInterface):
        @op(readonly=True)
        def greet(self, name: str) -> GreetResp: ...

        @op
        def echo_write(self, tag: str) -> str: ...

    @onto.service
    class GreetService(Service, GreetApi):
        @op(readonly=True)
        def greet(self, tx: ReadContext, name: str) -> GreetResp:
            return GreetResp(greeting=f"Hello, {name}!", actor_id=tx.actor.actor_id)

        @op(roles=())
        def echo_write(self, tx: TxContext, tag: str) -> str:
            return f"written:{tag}:{tx.actor.actor_id}"

    @onto.service
    class HiddenService(Service):
        @op(readonly=True)
        def secret(self, tx: ReadContext) -> str:
            return "secret"

    rt = OntologyRuntime(onto, db_url="sqlite:///:memory:", auto_dispatch=False)
    server, _ = create_http_gateway_server(rt, host="127.0.0.1", port=0)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{port}"
    try:
        # 1. GET /health
        with urllib.request.urlopen(f"{base}/health") as r:
            health = json.loads(r.read().decode("utf-8"))
        assert health["ok"] is True
        assert health["public_services"] == ["GreetService"]

        # 2. GET /openapi.json (valid OpenAPI 3.1: GET uses query parameters, NOT requestBody!)
        with urllib.request.urlopen(f"{base}/openapi.json") as r:
            openapi = json.loads(r.read().decode("utf-8"))
        assert "/GreetService/greet" in openapi["paths"]
        assert "/HiddenService/secret" not in openapi["paths"]
        greet_get = openapi["paths"]["/GreetService/greet"]["get"]
        assert "requestBody" not in greet_get
        assert any(p["name"] == "name" and p["in"] == "query" and p["required"] is True for p in greet_get["parameters"])
        echo_post = openapi["paths"]["/GreetService/echo_write"]["post"]
        assert "requestBody" in echo_post

        # 3. GET /GreetService/greet?name=Alice with X-Actor-Id header + request_id traceability
        req = urllib.request.Request(f"{base}/GreetService/greet?name=Alice", headers={"X-Actor-Id": "partner:alice"})
        with urllib.request.urlopen(req) as r:
            body = json.loads(r.read().decode("utf-8"))
        assert body["ok"] is True
        assert body["request_id"].startswith("req_")
        assert body["result"] == {"greeting": "Hello, Alice!", "actor_id": "partner:alice"}

        # 4. POST /GreetService/echo_write with JSON body
        post_req = urllib.request.Request(
            f"{base}/GreetService/echo_write",
            data=json.dumps({"tag": "t99"}).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Actor-Id": "partner:bob"},
            method="POST",
        )
        with urllib.request.urlopen(post_req) as r:
            post_body = json.loads(r.read().decode("utf-8"))
        assert post_body["ok"] is True
        assert post_body["result"] == "written:t99:partner:bob"

        # 5. GET on mutating op -> 405
        try:
            urllib.request.urlopen(f"{base}/GreetService/echo_write?tag=x")
            assert False, "Expected 405"
        except urllib.error.HTTPError as e:
            assert e.code == 405

        # 6. Private service blocked with 403 PUBLIC_BOUNDARY_REQUIRED
        try:
            urllib.request.urlopen(f"{base}/HiddenService/secret")
            assert False, "Expected 403"
        except urllib.error.HTTPError as e:
            assert e.code == 403
            err_body = json.loads(e.read().decode("utf-8"))
            assert err_body["error"] == "PUBLIC_BOUNDARY_REQUIRED"
    finally:
        server.shutdown()
        server.server_close()
        rt.close()


def test_public_surface_keeps_human_service_interface_alongside_public_role_while_hiding_b2b_protocol(tmp_path: Path) -> None:
    """Ratchet for Swarm #196 M2 Bug 8:
    A public Service implementing a domain-declared ServiceInterface (e.g. customer tracking) MUST remain
    visible on surface='public' even when @onto.role(public=True) is also declared, while standard B2B
    federation protocols from openontology.protocols remain hidden on the human public portal.
    """
    rt_file = tmp_path / "pub_iface_and_role_runtime.py"
    rt_file.write_text(
        '''from __future__ import annotations
from decimal import Decimal
from typing import ClassVar
from openontology import Entity, Ontology, ReadContext, Role, Service, ServiceInterface, TxContext, Value, field, op, sop
from openontology.protocols import AttestationRegistryProtocol, AttestationStandingDTO
from openontology.runtime import OntologyRuntime

onto = Ontology("pub_iface_portal")

@onto.entity
class Parcel(Entity):
    """运单"""
    parcel_id: str = field(primary_key=True, description="运单号")
    status: str = field(default="in_transit", description="状态")

class TrackingSummary(Value):
    parcel_id: str
    status: str

class PublicTrackingApi(ServiceInterface):
    """对外自助查单服务"""
    @op(readonly=True)
    def track_parcel(self, parcel_id: str) -> TrackingSummary: ...

@onto.service
class PublicTrackingService(Service, PublicTrackingApi):
    """自助查单"""
    @op(readonly=True)
    def track_parcel(self, tx: ReadContext, parcel_id: str) -> TrackingSummary:
        p = tx.get(Parcel, parcel_id)
        return TrackingSummary(parcel_id=parcel_id, status=p.status if p else "not_found")

@onto.service
class B2BRegistryService(Service, AttestationRegistryProtocol):
    """B2B 联邦资质查验通道"""
    @op(readonly=True)
    def verify_standing(self, tx: ReadContext, subject_ref: str) -> AttestationStandingDTO:
        return AttestationStandingDTO(
            subject_ref=subject_ref,
            standing="good_standing",
            active=True,
            issuer_org="reg:main",
        )

@onto.role(public=True)
class CustomerDeskRole(Role):
    """对外客服柜台"""
    allowed_actions: ClassVar[tuple[str, ...]] = ()
    @sop(trigger="客户咨询")
    def greet(self) -> str:
        return "礼貌答复客户查单进度"

def build_runtime(db_url: str = "sqlite:///:memory:", **_kw) -> OntologyRuntime:
    rt = OntologyRuntime(onto, db_url=db_url, auto_dispatch=False)
    rt.bind_human_role(CustomerDeskRole)
    return rt
''',
        encoding="utf-8",
    )

    m0 = create_m0_mcp_server()
    try:
        opened = m0.call_tool(
            "open_session",
            {"runtime_module": str(rt_file), "surface": "public", "mode": "sandbox"},
        )
        assert opened["ok"] is True, opened
        payload = opened["data"]["card"]["payload"]
        shortcuts = payload.get("shortcuts") or {}
        ro_ops = shortcuts.get("readonly_ops") or []
        ro_names = {(x["service"], x["operation"]) for x in ro_ops}
        # Domain-declared human-facing ServiceInterface stays visible!
        assert ("PublicTrackingService", "track_parcel") in ro_names, shortcuts
        # B2B federation protocol from openontology.protocols stays hidden on human portal!
        assert ("B2BRegistryService", "verify_standing") not in ro_names
    finally:
        m0.session_manager.close_all()
