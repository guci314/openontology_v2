"""Tests for the generic M2 M0 4-Card browser workbench launcher (`openontology.mcp.workbench_harness`)."""

from __future__ import annotations

import json
import threading
import urllib.request
from pathlib import Path

import pytest

from openontology.mcp.workbench_harness import build_workbench_server

REPO_ROOT = Path(__file__).resolve().parents[1]
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _get(url: str) -> tuple[int, str]:
    with _NO_PROXY_OPENER.open(url, timeout=10) as resp:
        return resp.status, resp.read().decode("utf-8")


def _post_json(url: str, payload: dict) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with _NO_PROXY_OPENER.open(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def test_workbench_harness_auto_discovers_roles_mailbox_sandbox_and_serves_rpc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OO_JSHERP_MODE", "fake")
    rt_path = str(REPO_ROOT / "examples" / "erp_procurement" / "runtime" / "jsherp_runtime.py")
    httpd, srv, scenarios, db_path, sync_rep = build_workbench_server(
        rt_path,
        port=0,
        db_path=tmp_path / "wb_erp.sqlite3",
        run_sync=True,
    )
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        port = httpd.server_address[1]
        base = f"http://127.0.0.1:{port}"

        assert sync_rep is not None and sync_rep.get("skus_synced", 0) > 0
        assert db_path.exists()
        assert "role_BuyerRole" in scenarios
        assert "role_ProcurementAdminRole" in scenarios
        assert "mailbox_ApprovalMailboxOrgan" in scenarios
        assert any(k.startswith("sandbox_") for k in scenarios)
        # Registered human actor names from ActorDirectory appear on tab labels
        assert "林采购" in scenarios["role_BuyerRole"]["label"]
        assert "王总监" in scenarios["mailbox_ApprovalMailboxOrgan"]["label"]

        code_h, body_h = _get(f"{base}/health")
        assert code_h == 200 and json.loads(body_h)["ok"] is True

        code_i, body_i = _get(f"{base}/")
        assert code_i == 200 and "OpenOntology 业务工作台" in body_i and "林采购" in body_i

        code_a, body_a = _get(f"{base}/app.html")
        assert code_a == 200 and "OpenOntology M0" in body_a

        # Real JSON-RPC tools/call round-trip via /rpc
        sid = scenarios["role_BuyerRole"]["session_id"]
        rpc_resp = _post_json(
            f"{base}/rpc",
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "open_m0_workbench", "arguments": {"session_id": sid}},
            },
        )
        assert "result" in rpc_resp and not rpc_resp.get("error")
        structured = rpc_resp["result"]["structuredContent"]
        assert structured["ok"] is True
        assert structured["data"]["card"]["card_type"] == "role"
    finally:
        httpd.shutdown()
        httpd.server_close()
        srv.session_manager.close_all()


def test_workbench_harness_works_on_facility_with_public_portal_and_mailbox(tmp_path: Path) -> None:
    rt_path = str(REPO_ROOT / "examples" / "facility" / "runtime" / "facility_runtime.py")
    httpd, srv, scenarios, _db_path, _sync = build_workbench_server(
        rt_path,
        port=0,
        db_path=tmp_path / "wb_facility.sqlite3",
        run_sync=False,
    )
    try:
        assert any(k.startswith("role_") for k in scenarios)
        assert any(k.startswith("mailbox_") for k in scenarios)
        assert any(k.startswith("sandbox_") for k in scenarios)
    finally:
        httpd.server_close()
        srv.session_manager.close_all()
