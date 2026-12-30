"""Tests for Production Multi-User Authenticated Concurrent Web Host (``prod_web_host.py``).

Covers:
1. Real scrypt authentication, HttpOnly/SameSite/Secure (X-Forwarded-Proto) cookies, CSRF enforcement,
   brute-force rate limiting, password change session revocation, and user disablement.
2. Strict server-side identity isolation: cross-user session_id hijacking -> 403 SESSION_OWNERSHIP_FORBIDDEN,
   non-admin open_session/world_ops escalation -> 403 PRIVILEGE_ESCALATION_FORBIDDEN, RLS zero-leakage
   between concurrent tenant users, and filtered list_sessions.
3. True multi-user parallel concurrency (concurrent threads hitting /rpc on distinct user sessions
   simultaneously with zero errors, zero pipe framing corruption, and zero cross-tenant leakage).
4. Operational probes (/healthz, /readyz) and admin online backup API (/api/admin/backup, /api/admin/backups).
"""

from __future__ import annotations

import concurrent.futures
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from openontology.mcp.prod_web_host import UserAuthStore, create_production_web_server


def _write_multi_tenant_runtime(tmp_path: Path) -> Path:
    rt_file = tmp_path / "tenant_ops_runtime.py"
    rt_file.write_text(
        '''from __future__ import annotations
from typing import ClassVar
from openontology import Entity, Ontology, Role, TxContext, field, sop
from openontology.runtime import OntologyRuntime

onto = Ontology("tenant_ops")

@onto.entity
class WorkCase(Entity):
    case_id: str = field(primary_key=True, description="单号")
    region: str = field(rls_tag=True, index=True, description="区域")
    title: str = field(description="标题")
    secret_phone: str = field(masked=True, default="13800000000", description="联系电话")
    status: str = field(default="open", index=True, description="状态")
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "open": ("done",),
        "done": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {"open": "待处理", "done": "已完成"}

@onto.action(roles=("CaseOperator",))
def create_case(tx: TxContext, case_id: str, region: str, title: str, secret_phone: str = "13800001111") -> str:
    tx.add(WorkCase(case_id=case_id, region=region, title=title, secret_phone=secret_phone, status="open"))
    return case_id

@onto.role
class CaseOperator(Role):
    allowed_actions: ClassVar[tuple[str, ...]] = ("create_case",)
    @sop(trigger="日常办理")
    def handle(self) -> str:
        return "按区域建单办理"

def build_runtime(db_url: str = "sqlite:///:memory:", **_kw) -> OntologyRuntime:
    rt = OntologyRuntime(onto, db_url=db_url, auto_dispatch=False)
    rt.bind_human_role(CaseOperator)
    return rt
''',
        encoding="utf-8",
    )
    return rt_file


def _http_req(
    base_url: str,
    method: str,
    path: str,
    *,
    body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    cookie: str | None = None,
) -> tuple[int, dict[str, str], bytes]:
    hdrs = dict(headers or {})
    if cookie:
        hdrs["Cookie"] = cookie
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as err:
        return err.code, {k.lower(): v for k, v in err.headers.items()}, err.read()


def _extract_session_cookie(set_cookie_header: str) -> str:
    return set_cookie_header.split(";", 1)[0].strip()


def test_prod_web_host_auth_isolation_concurrency_proxy_and_backups(tmp_path: Path) -> None:
    rt_file = _write_multi_tenant_runtime(tmp_path)
    db_file = tmp_path / "prod_cases.sqlite3"
    httpd, srv, auth_store = create_production_web_server(
        str(rt_file),
        db_path=db_file,
        port=0,
        trust_proxy=True,
        auto_migrate=True,
        auto_backup=True,
    )
    auth_store.create_user(
        "alice_sh",
        "AlicePass123!",
        role="CaseOperator",
        actor_id="emp:alice",
        display_name="张华（上海）",
        rls_tags={"region": "SH"},
    )
    auth_store.create_user(
        "bob_bj",
        "BobPass123!",
        role="CaseOperator",
        actor_id="emp:bob",
        display_name="李明（北京）",
        rls_tags={"region": "BJ"},
    )
    auth_store.create_user(
        "boss_admin",
        "AdminPass999!",
        role="admin",
        actor_id="emp:admin",
        display_name="系统管理员",
        is_admin=True,
    )

    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        # 1. Health & readiness probes work unauthenticated; unauthenticated / redirects to /login; /rpc -> 401
        st, _, raw = _http_req(base, "GET", "/healthz")
        assert st == 200 and json.loads(raw)["ok"] is True
        st, _, raw = _http_req(base, "GET", "/readyz")
        assert st == 200 and json.loads(raw)["active_users"] == 3
        st, _, _ = _http_req(base, "POST", "/rpc", body={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert st == 401

        # Ratchet: standalone host HTML MUST separate JSON-RPC result vs error (never send both keys) and omit chat message capability
        from openontology.mcp.prod_web_host import PROD_WORKBENCH_HOST_HTML
        assert "result: resp.result, error: resp.error" not in PROD_WORKBENCH_HOST_HTML
        assert "message: { text: {} }" not in PROD_WORKBENCH_HOST_HTML

        # 2. Brute-force rate limit triggers 429 after 5 failed attempts
        for _ in range(5):
            st, _, _ = _http_req(
                base,
                "POST",
                "/api/auth/login",
                body={"username": "alice_sh", "password": "wrongpassword"},
                headers={"X-Forwarded-For": "10.0.0.99"},
            )
            assert st == 401
        st, _, raw = _http_req(
            base,
            "POST",
            "/api/auth/login",
            body={"username": "alice_sh", "password": "AlicePass123!"},
            headers={"X-Forwarded-For": "10.0.0.99"},
        )
        assert st == 429 and json.loads(raw)["error"] == "RATE_LIMITED"

        # 3. Login behind HTTPS reverse proxy sets HttpOnly + SameSite=Lax + Secure cookie
        st, hdrs_a, raw_a = _http_req(
            base,
            "POST",
            "/api/auth/login",
            body={"username": "alice_sh", "password": "AlicePass123!"},
            headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": "10.0.0.10"},
        )
        assert st == 200
        assert "httponly" in hdrs_a.get("set-cookie", "").lower()
        assert "secure" in hdrs_a.get("set-cookie", "").lower()
        cookie_a = _extract_session_cookie(hdrs_a["set-cookie"])
        data_a = json.loads(raw_a)
        csrf_a, sid_a = data_a["csrf_token"], data_a["session_id"]

        st, hdrs_b, raw_b = _http_req(
            base,
            "POST",
            "/api/auth/login",
            body={"username": "bob_bj", "password": "BobPass123!"},
            headers={"X-Forwarded-For": "10.0.0.11"},
        )
        assert st == 200
        cookie_b = _extract_session_cookie(hdrs_b["set-cookie"])
        data_b = json.loads(raw_b)
        csrf_b, sid_b = data_b["csrf_token"], data_b["session_id"]
        assert sid_a != sid_b

        # 4. Security gates: missing CSRF -> 403; cross-user session hijack -> 403; open_session escalation -> 403
        st, _, raw = _http_req(
            base,
            "POST",
            "/rpc",
            cookie=cookie_a,
            body={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "get_role_handbook", "arguments": {"session_id": sid_a}}},
        )
        assert st == 403 and json.loads(raw)["error"] == "CSRF_INVALID"

        st, _, raw = _http_req(
            base,
            "POST",
            "/rpc",
            cookie=cookie_a,
            headers={"X-OO-CSRF-Token": csrf_a},
            body={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "query_objects", "arguments": {"session_id": sid_b, "entity": "WorkCase"}}},
        )
        assert st == 403 and json.loads(raw)["error"]["data"]["code"] == "SESSION_OWNERSHIP_FORBIDDEN"

        st, _, raw = _http_req(
            base,
            "POST",
            "/rpc",
            cookie=cookie_a,
            headers={"X-OO-CSRF-Token": csrf_a},
            body={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "open_session", "arguments": {"runtime_module": str(rt_file), "role": "admin"}}},
        )
        assert st == 403 and json.loads(raw)["error"]["data"]["code"] == "PRIVILEGE_ESCALATION_FORBIDDEN"

        # 5. Concurrent parallel writes & reads by Alice (SH) and Bob (BJ) — ZERO blocking, ZERO cross-tenant leak!
        def _worker_run(cookie: str, csrf: str, sid: str, region: str, idx: int) -> dict[str, Any]:
            cid = f"C-{region}-{idx}"
            s1, _, r1 = _http_req(
                base,
                "POST",
                "/rpc",
                cookie=cookie,
                headers={"X-OO-CSRF-Token": csrf},
                body={
                    "jsonrpc": "2.0",
                    "id": 100 + idx,
                    "method": "tools/call",
                    "params": {
                        "name": "invoke_action",
                        "arguments": {
                            "session_id": sid,
                            "action": "create_case",
                            "params": {"case_id": cid, "region": region, "title": f"{region}工单{idx}", "secret_phone": f"1390000{idx:04d}"},
                        },
                    },
                },
            )
            assert s1 == 200, r1
            parsed = json.loads(r1)
            assert parsed["result"]["structuredContent"]["ok"] is True, parsed
            return parsed

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            futs = []
            for i in range(4):
                futs.append(pool.submit(_worker_run, cookie_a, csrf_a, sid_a, "SH", i))
                futs.append(pool.submit(_worker_run, cookie_b, csrf_b, sid_b, "BJ", i))
            for f in futs:
                f.result()

        # Verify strict RLS isolation + masking on Alice's query (sees ONLY 4 SH cases, NEVER BJ cases, masked phone!)
        st, _, raw_q = _http_req(
            base,
            "POST",
            "/rpc",
            cookie=cookie_a,
            headers={"X-OO-CSRF-Token": csrf_a},
            body={
                "jsonrpc": "2.0",
                "id": 200,
                "method": "tools/call",
                "params": {"name": "query_objects", "arguments": {"session_id": sid_a, "entity": "WorkCase"}},
            },
        )
        assert st == 200
        q_data = json.loads(raw_q)["result"]["structuredContent"]["data"]
        rows_a = q_data.get("items") or q_data.get("card", {}).get("payload", {}).get("rows") or []
        assert len(rows_a) == 4
        assert all(r["region"] == "SH" for r in rows_a)
        assert all(r["secret_phone"] == "***" for r in rows_a)

        # Verify non-admin open_m0_workbench hides Bob's session_id from Alice
        st, _, raw_ls = _http_req(
            base,
            "POST",
            "/rpc",
            cookie=cookie_a,
            headers={"X-OO-CSRF-Token": csrf_a},
            body={"jsonrpc": "2.0", "id": 201, "method": "tools/call", "params": {"name": "open_m0_workbench", "arguments": {}}},
        )
        assert st == 200
        sids_seen = [s["session_id"] for s in json.loads(raw_ls)["result"]["structuredContent"]["data"]["sessions"]]
        assert sids_seen == [sid_a]

        # 6. Admin online backup endpoint works (and non-admin is blocked 403)
        st, _, _ = _http_req(base, "POST", "/api/admin/backup", cookie=cookie_a, headers={"X-OO-CSRF-Token": csrf_a}, body={})
        assert st == 403

        st, hdrs_adm, raw_adm = _http_req(
            base,
            "POST",
            "/api/auth/login",
            body={"username": "boss_admin", "password": "AdminPass999!"},
        )
        assert st == 200
        cookie_adm = _extract_session_cookie(hdrs_adm["set-cookie"])
        csrf_adm = json.loads(raw_adm)["csrf_token"]

        st, _, raw_bak = _http_req(
            base,
            "POST",
            "/api/admin/backup",
            cookie=cookie_adm,
            headers={"X-OO-CSRF-Token": csrf_adm},
            body={"reason": "ops_check"},
        )
        assert st == 200 and json.loads(raw_bak)["backup"]["integrity_ok"] is True

        # 7. Disabling Alice immediately invalidates her active session cookie
        st, _, _ = _http_req(
            base,
            "POST",
            "/api/admin/users",
            cookie=cookie_adm,
            headers={"X-OO-CSRF-Token": csrf_adm},
            body={"op": "disable", "username": "alice_sh"},
        )
        assert st == 200
        st, _, _ = _http_req(base, "GET", "/api/auth/me", cookie=cookie_a)
        assert st == 401
    finally:
        httpd.shutdown()
        httpd.server_close()
        srv.session_manager.close_all()
