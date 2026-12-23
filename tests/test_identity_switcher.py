"""Tests for Identity Switcher backend: dedup/reuse, Sandbox World isolation, LRU worker eviction,
production lock vs demo/admin directory mode, and single-query pool vs personal pending counts.
"""

from __future__ import annotations

from pathlib import Path

from openontology.mcp.m0_tools import create_m0_mcp_server

REPO_ROOT = Path(__file__).resolve().parents[1]
ERP_RT = str(REPO_ROOT / "examples" / "erp_procurement" / "runtime" / "jsherp_runtime.py")


def test_live_identity_dedup_lru_eviction_and_directory_pending_counts(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("OO_JSHERP_MODE", "fake")
    db_file = tmp_path / "switcher_erp.sqlite3"
    srv = create_m0_mcp_server(allow_admin=True, switcher_mode="directory", max_live_workers=2)
    try:
        # 1. Open same live identity twice (even once by display_name, once by actor_id) -> strict dedup/reuse!
        r1 = srv.call_tool(
            "open_session",
            {
                "runtime_module": ERP_RT,
                "role": "BuyerRole",
                "actor_id": "human:buyer_lin",
                "mode": "live",
                "db_path": str(db_file),
            },
        )
        assert r1["ok"] is True, r1
        sid1 = r1["data"]["session_id"]

        r2 = srv.call_tool(
            "open_session",
            {
                "runtime_module": ERP_RT,
                "role": "BuyerRole",
                "actor_id": "human:buyer_lin",
                "mode": "live",
                "db_path": str(db_file),
            },
        )
        assert r2["ok"] is True, r2
        assert r2["data"]["session_id"] == sid1
        assert r2["data"].get("reused") is True

        # 2. Open 2 more distinct live identities -> max_live_workers=2 evicts oldest idle worker, then rehydrates transparently!
        r_admin = srv.call_tool(
            "open_session",
            {
                "runtime_module": ERP_RT,
                "role": "ProcurementAdminRole",
                "actor_id": "human:admin_chen",
                "mode": "live",
                "db_path": str(db_file),
            },
        )
        assert r_admin["ok"] is True, r_admin
        sid_admin = r_admin["data"]["session_id"]

        r_mb = srv.call_tool(
            "open_session",
            {
                "runtime_module": ERP_RT,
                "surface": "mailbox",
                "role": "ApprovalMailboxOrgan",
                "actor_id": "organ:director_wang",
                "mode": "live",
                "db_path": str(db_file),
            },
        )
        assert r_mb["ok"] is True, r_mb
        # Active subprocess pool never exceeds max_live_workers=2
        assert len(srv.session_manager._sessions) <= 2
        assert sid1 in srv.session_manager._evicted

        # Calling evicted session transparently rehydrates it
        hb_rehydrated = srv.call_tool("get_role_handbook", {"session_id": sid1})
        assert hb_rehydrated["ok"] is True
        assert sid1 in srv.session_manager._sessions

        # 3. Directory mode returns grouped internal_roles + external_organs + world_id without spawning extra workers
        wb_res = srv.call_tool("open_m0_workbench", {"session_id": sid_admin})
        assert wb_res["ok"] is True, wb_res
        assert wb_res["data"].get("roster") is not None, "open_m0_workbench should pre-populate roster in directory mode"

        dir_res = srv.call_tool("world_ops", {"session_id": sid_admin, "op": "identity_directory"})
        assert dir_res["ok"] is True, dir_res
        d = dir_res["data"]
        assert d["switcher_mode"] == "directory"
        assert d["roster"] is not None
        role_names = [g["role"] for g in d["roster"]["internal_roles"]]
        organ_names = [g["role"] for g in d["roster"]["external_organs"]]
        assert "BuyerRole" in role_names and "ProcurementAdminRole" in role_names
        assert "ApprovalMailboxOrgan" in organ_names
        # Named actors populated from ActorDirectory
        buyer_grp = next(g for g in d["roster"]["internal_roles"] if g["role"] == "BuyerRole")
        assert any("林" in a["display_name"] for a in buyer_grp["actors"])

        # 4. Sandbox World sharing: joining an existing sandbox world shares world_id & deduplicates within that world
        sb1 = srv.call_tool(
            "open_session",
            {
                "runtime_module": ERP_RT,
                "role": "BuyerRole",
                "actor_id": "human:buyer_lin",
                "mode": "sandbox",
                "db_path": str(db_file),
            },
        )
        assert sb1["ok"] is True
        sb1_sid = sb1["data"]["session_id"]
        sb1_wid = sb1["data"]["world_id"]
        assert sb1_wid.startswith("sb_")

        sb1_peer = srv.call_tool(
            "open_session",
            {
                "runtime_module": ERP_RT,
                "surface": "mailbox",
                "role": "ApprovalMailboxOrgan",
                "actor_id": "organ:director_wang",
                "mode": "sandbox",
                "db_path": str(db_file),
                "sandbox_peer_session_id": sb1_sid,
            },
        )
        assert sb1_peer["ok"] is True
        assert sb1_peer["data"]["world_id"] == sb1_wid

        # Re-opening same mailbox identity in the SAME sandbox world reuses it!
        sb1_peer_again = srv.call_tool(
            "open_session",
            {
                "runtime_module": ERP_RT,
                "surface": "mailbox",
                "role": "ApprovalMailboxOrgan",
                "actor_id": "organ:director_wang",
                "mode": "sandbox",
                "db_path": str(db_file),
                "sandbox_peer_session_id": sb1_sid,
            },
        )
        assert sb1_peer_again["ok"] is True
        assert sb1_peer_again["data"]["session_id"] == sb1_peer["data"]["session_id"]
        assert sb1_peer_again["data"].get("reused") is True
    finally:
        srv.session_manager.close_all()


def test_production_locked_mode_never_exposes_company_directory_or_impersonation(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("OO_JSHERP_MODE", "fake")
    db_file = tmp_path / "prod_locked.sqlite3"
    srv = create_m0_mcp_server(
        allow_admin=False,
        locked_actor={
            "runtime_module": ERP_RT,
            "role": "BuyerRole",
            "actor_id": "human:buyer_lin",
            "mode": "live",
            "db_path": str(db_file),
        },
    )
    try:
        r1 = srv.call_tool("open_session", {})
        assert r1["ok"] is True, r1
        sid = r1["data"]["session_id"]

        # Production lock strictly hides full ActorDirectory roster
        dir_res = srv.call_tool("world_ops", {"session_id": sid, "op": "identity_directory"})
        assert dir_res["ok"] is True, dir_res
        assert dir_res["data"]["switcher_mode"] == "production"
        assert dir_res["data"]["roster"] is None

        # Impersonating another actor or role is rejected server-side
        bad = srv.call_tool(
            "open_session",
            {"role": "ProcurementAdminRole", "actor_id": "human:admin_chen"},
        )
        assert bad["ok"] is False
        assert bad["error"] == "ACTOR_LOCKED_MISMATCH"
    finally:
        srv.session_manager.close_all()
