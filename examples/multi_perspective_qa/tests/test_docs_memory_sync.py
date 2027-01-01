"""验证 docs/ 整理规范、零死链门禁与 docs/ → multi_perspective_qa 长期记忆幂等接入。"""

from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import threading
from typing import Any
import urllib.error
import urllib.request

import pytest

from examples.multi_perspective_qa.runtime.docs_memory_sync import (
    DEFAULT_REPO_DOCS_DIR,
    MANIFEST_FILENAME,
    sync_docs_directory_to_memory,
)
from examples.multi_perspective_qa.runtime.multi_perspective_qa_runtime import build_runtime
from openontology import Actor, KnowledgeDoc, NotFoundError
from openontology.serve import create_http_gateway_server

REPO_ROOT = DEFAULT_REPO_DOCS_DIR.parent
_LINK_RE = re.compile(r"(!?\[[^\]]*\]\()([^)\s]+)(\))")


def _http_json(
    url: str,
    *,
    method: str = "GET",
    body: dict[str, Any] | None = None,
    token: str = "",
) -> tuple[int, dict[str, Any]]:
    headers: dict[str, str] = {}
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        return err.code, json.loads(raw) if raw.strip().startswith("{") else {"raw": raw}


def test_docs_taxonomy_manifest_integrity_and_zero_broken_links() -> None:
    """结构棘轮：docs/ 根目录精简、manifest 全命中、排除 archive 与未落地 Draft RFC，且活跃文档零死链。"""
    manifest_path = DEFAULT_REPO_DOCS_DIR / MANIFEST_FILENAME
    assert manifest_path.is_file()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    docs = manifest["documents"]
    assert len(docs) >= 18

    # Root docs/ only keeps canonical entrypoints + README + manifest (no stray loose RFCs or v2 notes)
    root_md = sorted(p.name for p in DEFAULT_REPO_DOCS_DIR.glob("*.md"))
    assert root_md == ["README.md", "agent_engineering_manual.md", "architecture.md", "user_manual.md"]

    seen_slugs: set[str] = set()
    for entry in docs:
        slug = entry["slug"]
        rel = entry["path"]
        assert slug not in seen_slugs, f"Duplicate slug in manifest: {slug}"
        seen_slugs.add(slug)
        assert not rel.startswith("archive/"), f"Archive doc MUST NOT be in active memory manifest: {rel}"
        assert "rfc_0011" not in rel, "Unimplemented Draft RFC-0011 must not enter active memory"
        assert (DEFAULT_REPO_DOCS_DIR / rel).is_file(), f"Missing manifest file: {rel}"

    # Zero broken relative links across active docs/ and root architecture.md
    active_mds = [REPO_ROOT / "architecture.md"] + sorted(
        p for p in DEFAULT_REPO_DOCS_DIR.rglob("*.md") if "archive" not in p.parts
    )
    broken: list[tuple[str, str]] = []
    for md in active_mds:
        text = md.read_text(encoding="utf-8")
        for m in _LINK_RE.finditer(text):
            raw = m.group(2)
            if raw.startswith(("http://", "https://", "mailto:", "#")):
                continue
            tgt = raw.split("#", 1)[0]
            p = Path(tgt[len("file://") :]) if tgt.startswith("file://") else (md.parent / tgt).resolve()
            if not p.exists():
                broken.append((md.relative_to(REPO_ROOT).as_posix(), raw))
    assert not broken, f"Broken Markdown links detected: {broken}"


def test_docs_sync_idempotency_version_evolution_and_zero_fs_agent_access(tmp_path: Path) -> None:
    """验证 docs/ 自动同步入 multi_perspective_qa 长期记忆、幂等无抖动、改动升级版本及零磁盘 Agent 远端读取。"""
    db_path = tmp_path / "qa_docs_mem.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_path}")
    srv, _ = create_http_gateway_server(rt, host="127.0.0.1", port=0)
    base_url = f"http://127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    try:
        # 1. Second sync is 100% idempotent (0 created, 0 updated, all unchanged)
        rep2 = sync_docs_directory_to_memory(rt, docs_dir=DEFAULT_REPO_DOCS_DIR)
        assert rep2["ok"] is True and rep2["created"] == 0 and rep2["updated"] == 0 and rep2["unchanged"] == rep2["total"]

        # 2. Remote zero-FS PlatformFixEngineer Agent reads real docs/architecture.md & RFC-0014 purely via HTTP OSDK!
        b = rt.world_bindings.bind(
            slot_kind="role",
            slot_name="PlatformFixEngineer",
            bound_world_uri="world://agent/zero-fs-m2-fixer",
            bound_display_name="零磁盘 M2 修复工程师",
            bound_kind="agent",
        )
        tok = rt.role_leases.issue(b.binding_id, ttl_seconds=1800).access_token

        st_hb, hb = _http_json(f"{base_url}/osdk/handbook", token=tok)
        assert st_hb == 200
        im = hb["institutional_memory"]
        mandatory_slugs = {d["slug"] for d in im["mandatory_docs"]}
        assert {"arch-constitution", "m2-qa-dual-session-playbook", "m2-remediation-playbook"} <= mandatory_slugs
        assert len(im["available_docs_index"]) >= 18

        st_arch, arch_body = _http_json(
            f"{base_url}/osdk/memory/read_doc",
            method="POST",
            body={"doc_id_or_slug": "arch-constitution"},
            token=tok,
        )
        assert st_arch == 200
        assert "OpenOntology v4 总体架构文档" in arch_body["doc"]["content_md"]
        assert "七条架构宪法" in arch_body["doc"]["content_md"]

        st_rfc14, rfc14_body = _http_json(
            f"{base_url}/osdk/memory/read_doc",
            method="POST",
            body={"doc_id_or_slug": "rfc-0014-enterprise-dual-memory"},
            token=tok,
        )
        assert st_rfc14 == 200 and "企业的本质是员工不需要记忆力" in rfc14_body["doc"]["content_md"]

        # Archive & unimplemented Draft RFC-0011 are NOT in active memory
        st_miss, _ = _http_json(
            f"{base_url}/osdk/memory/read_doc",
            method="POST",
            body={"doc_id_or_slug": "rfc-0011-unified-contract-fn"},
            token=tok,
        )
        assert st_miss == 404

        # 3. Public visitor sees ONLY user-manual (zero internal RFCs/architecture/playbooks)
        pub = rt.osdk(Actor(actor_id="guest:1", role="__public__"))
        pub_slugs = [d["slug"] for d in pub.memory.list_docs()["docs"]]
        assert pub_slugs == ["user-manual"]
        with pytest.raises(NotFoundError):
            pub.memory.read_doc("arch-constitution")

        # 4. Modifying a doc in a staged docs copy & re-syncing atomically publishes a new version and supersedes old!
        staged_docs = tmp_path / "staged_docs"
        shutil.copytree(DEFAULT_REPO_DOCS_DIR, staged_docs)
        arch_copy = staged_docs / "architecture.md"
        arch_copy.write_text(arch_copy.read_text(encoding="utf-8") + "\n<!-- sync-evolution-marker -->\n", encoding="utf-8")
        aud = rt.osdk(Actor(actor_id="auditor:meta", role="BlindSpotAuditor"))
        before_doc = aud.memory.read_doc("arch-constitution")["doc"]

        rep3 = sync_docs_directory_to_memory(rt, docs_dir=staged_docs)
        assert rep3["ok"] is True and rep3["updated"] == 1 and rep3["created"] == 0
        after_doc = aud.memory.read_doc("arch-constitution")["doc"]
        assert after_doc["version"] == before_doc["version"] + 1
        assert after_doc["supersedes_doc_id"] == before_doc["doc_id"]
        assert "sync-evolution-marker" in after_doc["content_md"]
        prev_record = aud.objects(KnowledgeDoc).get(before_doc["doc_id"])
        assert prev_record is not None and prev_record.status == "SUPERSEDED"
    finally:
        srv.shutdown()
        srv.server_close()
        rt.close()
