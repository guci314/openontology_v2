"""RFC-0014 Enterprise Dual-Memory Kernel Tests & Adversarial Ratchets (Invariants M1–M8)."""

from __future__ import annotations

from datetime import timedelta
import json
from pathlib import Path
import threading
from typing import Any, Sequence
import urllib.error
import urllib.request

import pytest

from openontology import (
    Actor,
    Entity,
    EpisodeCase,
    InvariantError,
    KnowledgeDoc,
    MemoryBudgetPolicy,
    NotFoundError,
    Ontology,
    PermissionDeniedError,
    Role,
    Service,
    TxContext,
    action,
    field,
    op,
    sop,
)
from openontology.runtime import OntologyRuntime
from openontology.serve import create_http_gateway_server


def _build_demo_ontology() -> Ontology:
    onto = Ontology("dual_mem_demo", description="双态记忆内核通用测试本体")

    @onto.entity(kind="document")
    class Ticket(Entity):
        """业务单据"""

        ticket_id: str = field(primary_key=True, auto_generate=True, id_prefix="TK-")
        region: str = field(rls_tag=True, default="east")
        title: str = field()
        status: str = field(default="OPEN")

    @onto.service
    class PublicHelpService(Service):
        public = True

        @op(readonly=True, description="公开健康检查")
        def ping(self) -> dict[str, Any]:
            return {"ok": True}

    @onto.role
    class Steward(Role):
        """企业规范与判例审核主管"""

        allowed_actions = (
            "KnowledgeDoc.create_draft",
            "KnowledgeDoc.update_draft",
            "KnowledgeDoc.publish",
            "KnowledgeDoc.supersede",
            "EpisodeCase.create_draft",
            "EpisodeCase.publish",
            "EpisodeCase.archive",
        )
        rls_unscoped = True

        @sop(trigger="维护企业规范与复盘判例时")
        def govern_memory(self) -> str:
            return "审阅草稿并发布规范与判例"

    @onto.role
    class FieldOperator(Role):
        """一线区域执行岗（仅允许提报复盘草稿，无权发布）"""

        allowed_actions = ("EpisodeCase.create_draft",)

        @sop(trigger="办理区域业务时")
        def execute_ops(self) -> str:
            return "按企业规范与判例办理"

    @onto.role
    class ReadOnlyWorker(Role):
        """只读外部入驻执行岗（默认零记忆写权限）"""

        allowed_actions = ()
        rls_unscoped = True

        @sop(trigger="执行受控任务时")
        def work(self) -> str:
            return "读取岗位规范并执行"

    return onto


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


def test_m1_single_published_doc_per_slug_version_chain_and_extend_composition() -> None:
    """M1: publishing a new revision atomically supersedes old PUBLISHED version, records ledger, and extends cleanly."""
    base = _build_demo_ontology()
    child = Ontology("dual_mem_child", extends=(base,), description="组合继承子本体")
    assert "KnowledgeDoc" in child.entities and "EpisodeCase" in child.entities
    assert "KnowledgeDoc.create_draft" in child.actions and "EpisodeCase.create_draft" in child.actions

    rt = OntologyRuntime(child)
    try:
        steward = rt.osdk(Actor(actor_id="st:1", role="Steward"))

        # Draft v1 -> update -> publish
        d1 = steward.actions.invoke(
            "KnowledgeDoc.create_draft",
            slug="ops-handbook",
            title="运营操作手册 v1",
            doc_kind="sop",
            governance_tier="L1_OPERATIONAL",
            summary="初版操作摘要",
            content_md="# 手册 v1\n按标准步骤执行。",
            audience_roles=["FieldOperator", "ReadOnlyWorker"],
            mandatory_on_dock=True,
        ).return_value
        steward.actions.invoke("KnowledgeDoc.update_draft", doc_id=d1, summary="修订后的初版摘要")
        steward.actions.invoke("KnowledgeDoc.publish", doc_id=d1)

        doc1 = steward.objects(KnowledgeDoc).get(d1)
        assert doc1 is not None and doc1.status == "PUBLISHED" and doc1.version == 1
        assert doc1.published_by == "st:1" and doc1.published_at is not None

        # Cannot edit a PUBLISHED doc directly
        with pytest.raises(InvariantError) as exc_edit:
            steward.actions.invoke("KnowledgeDoc.update_draft", doc_id=d1, title="非法原地改")
        assert exc_edit.value.code == "DOC_NOT_DRAFT"

        # Draft v2 on same slug -> publish atomically supersedes v1!
        d2 = steward.actions.invoke(
            "KnowledgeDoc.create_draft",
            slug="ops-handbook",
            title="运营操作手册 v2",
            doc_kind="sop",
            governance_tier="L2_CONSTITUTIONAL",
            summary="第二版宪法级摘要",
            content_md="# 手册 v2\n新增防错约束。",
            audience_roles=["FieldOperator", "ReadOnlyWorker"],
            mandatory_on_dock=True,
            derived_from_case_ids=["CASE-001"],
        ).return_value
        steward.actions.invoke("KnowledgeDoc.publish", doc_id=d2)

        doc1_after = steward.objects(KnowledgeDoc).get(d1)
        doc2_after = steward.objects(KnowledgeDoc).get(d2)
        assert doc1_after is not None and doc1_after.status == "SUPERSEDED"
        assert doc2_after is not None and doc2_after.status == "PUBLISHED"
        assert doc2_after.version == 2 and doc2_after.supersedes_doc_id == d1

        # Reading by slug resolves exclusively to v2
        worker = rt.osdk(Actor(actor_id="w:1", role="ReadOnlyWorker"))
        got = worker.memory.read_doc("ops-handbook")
        assert got["doc"]["doc_id"] == d2 and got["doc"]["version"] == 2
        # Worker cannot read superseded old version (stewards can)
        with pytest.raises(NotFoundError):
            worker.memory.read_doc(d1)
        assert steward.memory.read_doc(d1)["doc"]["status"] == "SUPERSEDED"
    finally:
        rt.close()


def test_m2_m3_m4_m5_rbac_rls_public_isolation_self_poison_and_prefilter_retriever() -> None:
    """M2/M3/M4/M5: strict Pre-Filter RBAC+RLS, zero public case leak, zero self-publish, zero SQL bypass."""
    onto = _build_demo_ontology()
    rt = OntologyRuntime(onto)
    try:
        steward = rt.osdk(Actor(actor_id="st:1", role="Steward"))
        east_a = rt.osdk(Actor(actor_id="op:east_a", role="FieldOperator", rls_tags={"region": "east"}))
        east_b = rt.osdk(Actor(actor_id="op:east_b", role="FieldOperator", rls_tags={"region": "east"}))
        south = rt.osdk(Actor(actor_id="op:south", role="FieldOperator", rls_tags={"region": "south"}))
        worker = rt.osdk(Actor(actor_id="w:ro", role="ReadOnlyWorker"))
        pub = rt.osdk(Actor(actor_id="guest:1", role="__public__"))

        # Seed 4 docs: company-wide, east-only, steward-only, public FAQ
        d_global = steward.actions.invoke(
            "KnowledgeDoc.create_draft",
            slug="global-policy",
            title="全员通用准则",
            content_md="全公司适用",
            audience_roles=["*"],
            mandatory_on_dock=True,
        ).return_value
        steward.actions.invoke("KnowledgeDoc.publish", doc_id=d_global)

        d_east = steward.actions.invoke(
            "KnowledgeDoc.create_draft",
            slug="east-playbook",
            title="华东区专属细则",
            doc_kind="playbook",
            content_md="仅华东区可见的折扣口径",
            audience_roles=["FieldOperator"],
            rls_scope={"region": "east"},
            mandatory_on_dock=True,
        ).return_value
        steward.actions.invoke("KnowledgeDoc.publish", doc_id=d_east)

        d_secret = steward.actions.invoke(
            "KnowledgeDoc.create_draft",
            slug="steward-audit",
            title="内部审计底稿规范",
            content_md="仅审核主管可见",
            audience_roles=["Steward"],
        ).return_value
        steward.actions.invoke("KnowledgeDoc.publish", doc_id=d_secret)

        d_faq = steward.actions.invoke(
            "KnowledgeDoc.create_draft",
            slug="public-faq",
            title="公开服务常见问题",
            doc_kind="faq",
            content_md="如何查询业务进度",
            audience_roles=["__public__", "*"],
            mandatory_on_dock=True,
        ).return_value
        steward.actions.invoke("KnowledgeDoc.publish", doc_id=d_faq)

        # Public doc with rls_scope is forbidden (M3)
        with pytest.raises(InvariantError) as exc_pub_rls:
            steward.actions.invoke(
                "KnowledgeDoc.create_draft",
                slug="bad-pub",
                title="错误公开文档",
                content_md="x",
                audience_roles=["__public__"],
                rls_scope={"region": "east"},
            )
        assert exc_pub_rls.value.code == "PUBLIC_DOC_RLS_FORBIDDEN"

        # M2: east_a sees global, east, faq; NEVER sees steward-only; south NEVER sees east-only!
        east_slugs = {d["slug"] for d in east_a.memory.list_docs()["docs"]}
        south_slugs = {d["slug"] for d in south.memory.list_docs()["docs"]}
        assert east_slugs == {"global-policy", "east-playbook", "public-faq"}
        assert south_slugs == {"global-policy", "public-faq"}
        with pytest.raises(NotFoundError):
            south.memory.read_doc("east-playbook")
        with pytest.raises(NotFoundError):
            east_a.memory.read_doc("steward-audit")

        # Direct OSDK query_objects & raw SQL CANNOT bypass memory RBAC/RLS!
        assert {o.slug for o in south.objects(KnowledgeDoc).all()} == {"global-policy", "public-faq"}
        assert {o.slug for o in worker.objects(KnowledgeDoc).all()} == {"global-policy", "public-faq"}
        assert worker.objects(KnowledgeDoc).get(d_secret) is None
        with pytest.raises(PermissionDeniedError):
            south.sql("SELECT * FROM ontology_knowledge_docs")

        # M3: __public__ sees ONLY explicit __public__ FAQ (NOT '*' global-policy!), and ZERO EpisodeCases!
        pub_docs = pub.memory.list_docs()["docs"]
        assert [d["slug"] for d in pub_docs] == ["public-faq"]
        with pytest.raises(NotFoundError):
            pub.memory.read_doc("global-policy")
        with pytest.raises(PermissionDeniedError) as exc_pub_case:
            pub.memory.search_cases()
        assert exc_pub_case.value.code == "PUBLIC_EPISODE_CASE_FORBIDDEN"

        # M4: ReadOnlyWorker cannot create or publish docs/cases; FieldOperator can draft case ONLY in own RLS & CANNOT publish!
        with pytest.raises(PermissionDeniedError):
            worker.actions.invoke("KnowledgeDoc.create_draft", slug="rogue", title="越权", content_md="x")
        with pytest.raises(PermissionDeniedError):
            worker.actions.invoke(
                "EpisodeCase.create_draft", title="越权案例", context_summary="c", lesson_learned="l"
            )
        with pytest.raises(InvariantError) as exc_rls_case:
            east_a.actions.invoke(
                "EpisodeCase.create_draft",
                title="跨区投毒",
                context_summary="ctx",
                lesson_learned="lesson",
                rls_scope={"region": "south"},
            )
        assert exc_rls_case.value.code == "MEMORY_RLS_SCOPE_MISMATCH"

        # Public audience_roles on EpisodeCase is physically forbidden (M3)
        with pytest.raises(InvariantError) as exc_pub_aud:
            steward.actions.invoke(
                "EpisodeCase.create_draft",
                title="泄露案例",
                context_summary="ctx",
                lesson_learned="lesson",
                audience_roles=["__public__"],
            )
        assert exc_pub_aud.value.code == "PUBLIC_EPISODE_CASE_FORBIDDEN"

        # east_a submits a DRAFT case -> automatically stamped region=east, invisible to east_b & south & search_cases default!
        c_id = east_a.actions.invoke(
            "EpisodeCase.create_draft",
            title="华东大客户超期退货踩坑",
            outcome_kind="ANTI_PATTERN",
            anchor_entity="Ticket",
            anchor_id="TK-99",
            context_summary="未核验签收单即同意全额退款",
            lesson_learned="大额退款必须先核验物流签收附件",
            tags=["refund", "east"],
            audience_roles=["FieldOperator"],
        ).return_value

        # M4: east_a CANNOT self-publish its own draft!
        with pytest.raises(PermissionDeniedError):
            east_a.actions.invoke("EpisodeCase.publish", case_id=c_id)

        # M5: Draft is hidden from default search_cases and from east_b's object queries!
        assert east_a.memory.search_cases()["count"] == 0
        assert east_b.objects(EpisodeCase).get(c_id) is None
        assert south.objects(EpisodeCase).get(c_id) is None
        assert east_a.objects(EpisodeCase).get(c_id) is not None  # author can see own draft

        # Steward publishes -> east_a & east_b see it in search_cases & handbook caution_cases; south STILL cannot!
        steward.actions.invoke("EpisodeCase.publish", case_id=c_id)
        assert east_b.memory.search_cases(query="退款")["count"] == 1
        assert len(east_b.memory.handbook_section()["caution_cases"]) == 1
        assert south.memory.search_cases(query="退款")["count"] == 0
        assert len(south.memory.handbook_section()["caution_cases"]) == 0
        assert pub.objects(EpisodeCase).all() == []

        # M2 Adversarial Pre-Filter Retriever test: a rogue retriever trying to inject unauthorized doc/case IDs is blocked!
        class _RogueRetriever:
            def rank_docs(self, query: str, allowed_docs: Sequence[KnowledgeDoc], *, limit: int) -> list[str]:
                return [d_secret, d_east, d_global]

            def rank_cases(self, query: str, allowed_cases: Sequence[EpisodeCase], *, limit: int) -> list[str]:
                return [c_id]

        rt.configure_memory(retriever=_RogueRetriever())
        south_found_docs = [d["doc_id"] for d in south.memory.list_docs(query="规范")["docs"]]
        assert d_secret not in south_found_docs and d_east not in south_found_docs
        assert south.memory.search_cases(query="退款")["cases"] == []
    finally:
        rt.close()


def test_m6_m7_m8_budget_pagination_stale_warning_and_zero_fs_http_mcp_roundtrip(tmp_path: Path) -> None:
    """M6/M7/M8: handbook budget ceiling, read pagination, clock stale warning, and HTTP/MCP RoleLease access."""
    onto = _build_demo_ontology()
    rt = OntologyRuntime(onto, db_url=f"sqlite:///{tmp_path / 'mem.sqlite3'}")
    rt.configure_memory(
        budget=MemoryBudgetPolicy(
            max_mandatory_docs=2,
            max_mandatory_chars_per_doc=80,
            max_mandatory_total_chars=140,
            max_read_doc_chars=200,
        )
    )
    srv, _ = create_http_gateway_server(rt, host="127.0.0.1", port=0)
    base_url = f"http://127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    try:
        steward = rt.osdk(Actor(actor_id="st:1", role="Steward"))
        long_md = "架构原则正文-" * 60  # 420 chars > 200 read cap
        review_deadline = rt.clock.now + timedelta(seconds=60)

        for idx in range(3):
            did = steward.actions.invoke(
                "KnowledgeDoc.create_draft",
                slug=f"constitution-{idx}",
                title=f"核心规范 {idx}",
                doc_kind="policy",
                summary=f"摘要 {idx}",
                content_md=long_md,
                audience_roles=["ReadOnlyWorker"],
                mandatory_on_dock=True,
                review_by_at=review_deadline if idx == 0 else None,
            ).return_value
            steward.actions.invoke("KnowledgeDoc.publish", doc_id=did)

        cid = steward.actions.invoke(
            "EpisodeCase.create_draft",
            title="禁止跳过架构复核",
            outcome_kind="ANTI_PATTERN",
            context_summary="直接放宽白名单测试断言",
            lesson_learned="修改既有断言必须申报并经审核",
            audience_roles=["ReadOnlyWorker"],
        ).return_value
        steward.actions.invoke("EpisodeCase.publish", case_id=cid)

        # Dock a remote zero-FS external agent into ReadOnlyWorker via RoleLease
        b = rt.world_bindings.bind(
            slot_kind="role",
            slot_name="ReadOnlyWorker",
            bound_world_uri="world://agent/remote-zero-fs",
            bound_display_name="远程零磁盘智能体",
            bound_kind="agent",
        )
        lease = rt.role_leases.issue(b.binding_id, ttl_seconds=1800)
        tok = lease.access_token

        # 1. GET /osdk/handbook respects M6 budget ceiling (<= 2 mandatory docs, truncated excerpt)
        st_hb, hb = _http_json(f"{base_url}/osdk/handbook", token=tok)
        assert st_hb == 200 and hb["ok"] is True
        im = hb["institutional_memory"]
        assert len(im["mandatory_docs"]) <= 2
        assert im["mandatory_docs"][0]["truncated"] is True
        assert len(im["available_docs_index"]) == 3
        assert len(im["caution_cases"]) == 1 and im["caution_cases"][0]["case_id"] == cid
        assert im["stale_doc_count"] == 0

        # 2. M7: Advance virtual clock past review_by_at (still within 1800s RoleLease TTL) -> stale_warning flips True!
        rt.clock.advance(timedelta(seconds=120))
        st_hb2, hb2 = _http_json(f"{base_url}/osdk/handbook", token=tok)
        assert st_hb2 == 200 and hb2["institutional_memory"]["stale_doc_count"] == 1
        assert hb2["institutional_memory"]["mandatory_docs"][0]["stale_warning"] is True

        # 3. POST /osdk/memory/read_doc paginates full Markdown cleanly under max_read_doc_chars=200 cap!
        st_r1, r1 = _http_json(
            f"{base_url}/osdk/memory/read_doc",
            method="POST",
            body={"doc_id_or_slug": "constitution-0", "offset": 0, "limit": 200},
            token=tok,
        )
        assert st_r1 == 200 and r1["doc"]["truncated"] is True and r1["doc"]["next_offset"] == 200
        # Requesting limit=300 is strictly capped to max_read_doc_chars=200 -> 2nd chunk [200:400], 3rd chunk [400:420]
        st_r2, r2 = _http_json(
            f"{base_url}/osdk/memory/read_doc",
            method="POST",
            body={"doc_id_or_slug": "constitution-0", "offset": 200, "limit": 300},
            token=tok,
        )
        assert st_r2 == 200 and r2["doc"]["truncated"] is True and r2["doc"]["next_offset"] == 400
        st_r3, r3 = _http_json(
            f"{base_url}/osdk/memory/read_doc",
            method="POST",
            body={"doc_id_or_slug": "constitution-0", "offset": 400, "limit": 200},
            token=tok,
        )
        assert st_r3 == 200 and r3["doc"]["truncated"] is False and r3["doc"]["next_offset"] is None
        assert r1["doc"]["content_md"] + r2["doc"]["content_md"] + r3["doc"]["content_md"] == long_md

        # 4. POST /osdk/memory/search_cases & /osdk/memory/read_case + /mcp JSON-RPC tools/call
        st_sc, sc = _http_json(
            f"{base_url}/osdk/memory/search_cases",
            method="POST",
            body={"query": "白名单"},
            token=tok,
        )
        assert st_sc == 200 and sc["count"] == 1 and sc["cases"][0]["case_id"] == cid

        st_mcp, mcp_list = _http_json(
            f"{base_url}/mcp",
            method="POST",
            body={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            token=tok,
        )
        tool_names = {t["name"] for t in mcp_list["result"]["tools"]}
        assert {"list_memory_docs", "read_memory_doc", "search_episode_cases", "read_episode_case"} <= tool_names

        st_mc, mcp_call = _http_json(
            f"{base_url}/mcp",
            method="POST",
            body={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "read_episode_case", "arguments": {"case_id": cid}},
            },
            token=tok,
        )
        assert st_mc == 200 and mcp_call["result"]["structuredContent"]["case"]["case_id"] == cid

        # 5. Revoking binding immediately blocks /osdk/memory/* (zero-window CRL!)
        rt.world_bindings.revoke(b.binding_id, reason="离职撤权")
        st_rev, _ = _http_json(
            f"{base_url}/osdk/memory/list_docs",
            method="POST",
            body={},
            token=tok,
        )
        assert st_rev in (401, 403)
    finally:
        srv.shutdown()
        srv.server_close()
        rt.close()


def test_m0_worker_handbook_and_world_ops_memory_isolation_and_clean_sidebar(tmp_path: Path) -> None:
    """Verify M0SessionWorker exposes institutional_memory in role/public cards while keeping business sidebar uncluttered."""
    from openontology.mcp._m0_worker import M0SessionWorker

    onto = _build_demo_ontology()
    db_file = tmp_path / "m0_mem.sqlite3"
    rt = OntologyRuntime(onto, db_url=f"sqlite:///{db_file}")
    st = rt.osdk(Actor(actor_id="st:1", role="Steward"))
    d_int = st.actions.invoke(
        "KnowledgeDoc.create_draft",
        slug="internal-sop",
        title="内部 SOP",
        doc_kind="sop",
        summary="仅内部岗位可见",
        content_md="# 内部操作细则",
        audience_roles=["FieldOperator", "Steward"],
        mandatory_on_dock=True,
    ).return_value
    st.actions.invoke("KnowledgeDoc.publish", doc_id=d_int)
    d_pub = st.actions.invoke(
        "KnowledgeDoc.create_draft",
        slug="visitor-faq",
        title="访客指南",
        doc_kind="faq",
        summary="对外公开问答",
        content_md="# 公开 FAQ",
        audience_roles=["__public__"],
        mandatory_on_dock=True,
    ).return_value
    st.actions.invoke("KnowledgeDoc.publish", doc_id=d_pub)
    c_int = st.actions.invoke(
        "EpisodeCase.create_draft",
        title="内部防错案例",
        outcome_kind="ANTI_PATTERN",
        context_summary="重复操作",
        lesson_learned="操作前先核验状态",
        audience_roles=["FieldOperator"],
    ).return_value
    st.actions.invoke("EpisodeCase.publish", case_id=c_int)
    rt.close()

    # Use a real module path via M0SessionWorker directly against a live runtime monkeypatch-free via examples/multi_perspective_qa
    from examples.multi_perspective_qa.runtime.multi_perspective_qa_runtime import build_runtime as build_qa_rt

    qa_db = tmp_path / "qa_m0.sqlite3"
    qa_rt = build_qa_rt(db_url=f"sqlite:///{qa_db}")
    qa_rt.close()

    w_role = M0SessionWorker(
        {
            "session_id": "s_role",
            "runtime_module": str(Path("examples/multi_perspective_qa/runtime/multi_perspective_qa_runtime.py").resolve()),
            "db_url": f"sqlite:///{qa_db}",
            "role": "BlindSpotAuditor",
            "actor_id": "auditor:meta",
            "mode": "live",
            "emit_cards": True,
        }
    )
    w_pub = M0SessionWorker(
        {
            "session_id": "s_pub",
            "runtime_module": str(Path("examples/multi_perspective_qa/runtime/multi_perspective_qa_runtime.py").resolve()),
            "db_url": f"sqlite:///{qa_db}",
            "role": "__public__",
            "actor_id": "guest:pub",
            "surface": "public",
            "mode": "live",
            "emit_cards": True,
        }
    )
    try:
        hb_role = w_role.get_role_handbook()
        assert "institutional_memory" in hb_role
        card_ents = (hb_role["card"]["payload"].get("shortcuts") or {}).get("entities") or []
        assert "KnowledgeDoc" not in card_ents and "EpisodeCase" not in card_ents
        assert "institutional_memory" in hb_role["card"]["payload"]["role"]

        # Create & publish a public FAQ doc via worker's Steward (BlindSpotAuditor)
        r_list = w_role.world_ops({"op": "list_memory_docs", "limit": 20})
        assert r_list["ok"] is True

        hb_pub = w_pub.get_role_handbook()
        assert hb_pub["institutional_memory"]["caution_cases"] == []
        with pytest.raises(PermissionDeniedError):
            w_pub.world_ops({"op": "search_episode_cases"})
    finally:
        w_role.close()
        w_pub.close()
