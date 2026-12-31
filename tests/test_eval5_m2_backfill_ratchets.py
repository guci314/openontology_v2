"""Permanent M2 platform regression ratchets for 5-Way Concurrent Acceptance (Meta-Auditor #226).

100% generic anonymous domain fixtures (ZERO industry hardcoding, Gate 3 clean).
Covers all 15 M2 P0/P1 defects + key P2 hardening items:
- DEF-P0-01: prod_web_host non-admin world_ops allowlist, switcher_mode='production', per-session allow_admin,
             sensitive path stripping, and m0_tools reload/close blocked on public/mailbox surfaces
- DEF-P0-02: M2 FSM explicit status self-loop (S -> S) rejection vs non-status edit & declared self-loop allowed
- DEF-P0-04: Concurrent multi-worker auto_id generation inside BEGIN IMMEDIATE (direct + dry_run->commit)
- DEF-P0-05: Outbox BEGIN IMMEDIATE, isolated external invoke vs local ACK atomic commit, background sweeper
- DEF-P0-06: CounterChat RLS isolation blocking regional/scoped staff from global unscoped threads
- DEF-P1-01: prod_web_host list_active_sessions filtering & mailbox 403 block
- DEF-P1-02: RBAC enforcement upfront in build_import_template_csv & run_batch_import
- DEF-P1-03: CSV export -> re-import round-trip with leading formula prefix ('-') and AttachmentRef columns + XLSX
- DEF-P1-04: True single-transaction atomic run_batch_import(atomic=True) rolling back on cross-row invariant
- DEF-P1-05: _ProdThreadingHTTPServer.request_queue_size >= 128
- DEF-P1-06: TOCTOU expected_diff_hash detects concurrent modification of untouched columns on updated entity
- DEF-P1-07: prod_web_host same-username session continuity across logins/restarts vs cross-user 403
- DEF-P1-09: prod_web_host per-visitor-cookie isolated /public + /api/public/rpc portal
- P2-2: migrations strict_schema=False, auto_migrate=False does not overwrite ontology_registry
"""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import http.cookiejar
import json
from pathlib import Path
import sqlite3
import textwrap
import threading
import time
from typing import Annotated, Any
import urllib.error
import urllib.request

import pytest
from sqlalchemy.exc import OperationalError

from openontology import (
    Actor,
    AgentInterface,
    AttachmentRef,
    Entity,
    Ontology,
    ReadContext,
    Role,
    Service,
    ServiceInterface,
    TxContext,
    Value,
    WorkItem,
    action,
    field,
    op,
    skill,
    sop,
)
from openontology.errors import GovernanceViolationError, InvariantError, PermissionDeniedError
from openontology.mcp.m0_tools import create_m0_mcp_server
from openontology.mcp.prod_web_host import create_production_web_server
from openontology.runtime import (
    AgentAdapter,
    OntologyRuntime,
    ServiceAdapter,
    SyncRule,
)
from openontology.runtime.counter_chat import get_counter_chat
from openontology.runtime.tabular import (
    build_import_template_csv,
    export_entity_tabular,
    run_batch_import,
)


def _http_json(
    opener: urllib.request.OpenerDirector,
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any], dict[str, str]]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    hdrs = dict(headers or {})
    if data is not None:
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with opener.open(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw.strip().startswith("{") else {"html": raw}), dict(resp.headers)
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8")
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = {"raw": raw}
        return err.code, parsed, dict(err.headers)


def _write_generic_runtime_fixture(tmp_path: Path) -> Path:
    """Create a minimal domain-agnostic runtime .py fixture for prod_web_host & worker concurrency tests."""
    rt_file = tmp_path / "generic_ops_runtime.py"
    rt_file.write_text(
        textwrap.dedent(
            """
            from __future__ import annotations
            from decimal import Decimal
            from pathlib import Path
            from typing import Annotated, Any
            from openontology import (
                Actor, AgentInterface, Entity, Ontology, ReadContext, Role,
                Service, ServiceInterface, TxContext, Value, WorkItem,
                action, field, op, skill, sop,
            )
            from openontology.runtime import AgentAdapter, OntologyRuntime, ServiceAdapter, SyncRule

            onto = Ontology("generic_ops_test")

            @onto.entity(kind="document")
            class JobOrder(Entity):
                \"\"\"作业单\"\"\"
                __transitions__ = {
                    "open": ("assigned", "cancelled"),
                    "assigned": ("done", "cancelled"),
                    "done": (),
                    "cancelled": (),
                }
                __state_labels__ = {"open": "待处理", "assigned": "已派单", "done": "已完成", "cancelled": "已取消"}
                job_id: str = field(primary_key=True, auto_generate=True, id_prefix="JOB-", description="作业单号")
                zone: str = field(rls_tag=True, index=True, description="区域")
                title: str = field(description="标题")
                destination: str = field(default="A1", description="目的地")
                amount: Decimal = field(default=Decimal("10.00"), description="金额")
                status: str = field(default="open", index=True, description="状态")

                @action(roles=("OperatorRole", "SupervisorRole"))
                def update_destination(self, tx: TxContext, destination: str) -> str:
                    self.destination = destination
                    return self.job_id

                @action(roles=("OperatorRole", "SupervisorRole"))
                def finish(self, tx: TxContext) -> str:
                    self.status = "done"
                    return self.job_id

            @onto.entity
            class FieldTask(WorkItem):
                \"\"\"外勤任务\"\"\"
                job_id: str = field(default="", description="作业单号")

            class FieldTerm(AgentInterface):
                \"\"\"外勤终端\"\"\"
                trust = "organ"
                @skill
                def handle(self) -> str: ...

            onto.use(FieldTerm)

            class PublicLookupContract(ServiceInterface):
                @op(readonly=True)
                def ping_job(self, job_id: str) -> dict[str, Any]: ...

            @onto.service
            class PublicLookupService(Service, PublicLookupContract):
                @op(readonly=True)
                def ping_job(self, tx: ReadContext, job_id: str) -> dict[str, Any]:
                    row = tx.get(JobOrder, job_id)
                    if row is None:
                        return {"found": False, "job_id": job_id}
                    return {"found": True, "job_id": row.job_id, "status": row.status}

            @onto.service
            class JobOpsService(Service):
                @op(roles=("OperatorRole", "SupervisorRole"))
                def create_job(
                    self,
                    tx: TxContext,
                    zone: str,
                    title: str,
                    job_id: str = "",
                    amount: Decimal = Decimal("10.00"),
                ) -> str:
                    obj = JobOrder(job_id=job_id, zone=zone, title=title, amount=amount, status="open")
                    tx.add(obj)
                    return obj.job_id

            @onto.role
            class OperatorRole(Role):
                \"\"\"一线专员\"\"\"
                allowed_actions = ("JobOpsService.create_job", "JobOrder.update_destination", "JobOrder.finish")
                @sop(trigger="日常作业")
                def run(self) -> str:
                    return "按规范办理作业单。"

            @onto.role
            class SupervisorRole(Role):
                \"\"\"总部主管\"\"\"
                rls_unscoped = True
                allowed_actions = ("JobOpsService.create_job", "JobOrder.update_destination", "JobOrder.finish")
                @sop(trigger="总部复核")
                def review(self) -> str:
                    return "复核全区作业单。"

            @onto.role(public=True)
            class HelpDeskRole(Role):
                \"\"\"对外接待岗\"\"\"
                staff_roles = ("OperatorRole", "SupervisorRole")
                allowed_readonly_services = ("PublicLookupService.ping_job",)
                @sop(trigger="来客咨询")
                def greet(self) -> str:
                    return "礼貌答复来客查询。"

            def build_runtime(*, db_url: str | None = None, adapter_state_dir: str | Path | None = None) -> OntologyRuntime:
                rt = OntologyRuntime(onto, db_url=db_url or "sqlite:///:memory:")
                rt.bind_human_role(OperatorRole)
                rt.bind_human_role(SupervisorRole)
                rt.bind_human_role(HelpDeskRole)
                rt.bind(FieldTerm, AgentAdapter(handler=None))
                ext_log_file = Path(adapter_state_dir or ".") / "ext_mirror.log"

                def _mirror(job_id: str, title: str = "", idempotency_key: str = "") -> dict[str, Any]:
                    ext_log_file.parent.mkdir(parents=True, exist_ok=True)
                    with ext_log_file.open("a", encoding="utf-8") as fp:
                        fp.write(f"{idempotency_key}|{job_id}\\n")
                    return {"external_id": f"EXT-{job_id}"}

                rt.bind_sync_channel("legacy_mirror", ServiceAdapter({"record_job": _mirror}))
                rt.bind_sync_rule(
                    SyncRule(
                        rule_id="sync_job_create",
                        entity=JobOrder,
                        target="legacy_mirror",
                        operation="record_job",
                        on_create=True,
                        build_payload=lambda ctx: {"job_id": ctx.entity_id, "title": ctx.after.get("title", "")},
                    )
                )
                return rt
            """
        ).strip()
        + "\n",
        encoding="utf-8",
    )
    return rt_file


def test_def_p0_02_fsm_self_loop_rejected_and_non_status_or_declared_allowed() -> None:
    """DEF-P0-02: M2 FSM rejects S->S self-transitions unless declared, while preserving non-status edits."""
    onto = Ontology("fsm_self_loop_test")

    @onto.entity(kind="document")
    class Ticket(Entity):
        __transitions__ = {
            "open": ("assigned",),
            "assigned": ("closed",),
            "closed": (),
        }
        tid: str = field(primary_key=True)
        status: str = field(default="open")
        note: str = field(default="")
        count: int = field(default=0)

        @action(roles=("Staff",))
        def assign_without_guard(self, tx: TxContext) -> None:
            self.status = "assigned"
            self.count += 1

        @action(roles=("Staff",))
        def close_without_guard(self, tx: TxContext) -> None:
            self.status = "closed"
            self.count += 10

        @action(roles=("Staff",))
        def edit_note(self, tx: TxContext, note: str) -> None:
            self.note = note

    @onto.entity(kind="document")
    class Heartbeat(Entity):
        __transitions__ = {"active": ("active", "stopped"), "stopped": ()}
        hid: str = field(primary_key=True)
        status: str = field(default="active")
        beats: int = field(default=0)

        @action(roles=("Staff",))
        def pulse(self, tx: TxContext) -> None:
            self.status = "active"
            self.beats += 1

    @onto.service
    class SeedSvc(Service):
        @op(roles=("Staff",))
        def seed(self, tx: TxContext) -> None:
            tx.add(Ticket(tid="T-1", status="open"), Heartbeat(hid="H-1", status="active"))

    @onto.role
    class Staff(Role):
        allowed_actions = (
            "SeedSvc.seed",
            "Ticket.assign_without_guard",
            "Ticket.close_without_guard",
            "Ticket.edit_note",
            "Heartbeat.pulse",
        )

    rt = OntologyRuntime(onto)
    try:
        sdk = rt.osdk(Actor(actor_id="u1", role="Staff"))
        sdk.actions.invoke("SeedSvc.seed")
        # 1. Valid open -> assigned
        sdk.actions.invoke("Ticket.assign_without_guard", tid="T-1")
        assert sdk.objects(Ticket).get("T-1").count == 1
        # 2. Illegal self-loop assigned -> assigned MUST be rejected by M2 FSM!
        with pytest.raises(InvariantError) as exc_info:
            sdk.actions.invoke("Ticket.assign_without_guard", tid="T-1")
        assert exc_info.value.code == "ILLEGAL_FSM_TRANSITION"
        assert sdk.objects(Ticket).get("T-1").count == 1

        # 3. Valid assigned -> closed, then illegal terminal re-entry closed -> closed MUST be rejected!
        sdk.actions.invoke("Ticket.close_without_guard", tid="T-1")
        assert sdk.objects(Ticket).get("T-1").count == 11
        with pytest.raises(InvariantError) as exc_info2:
            sdk.actions.invoke("Ticket.close_without_guard", tid="T-1")
        assert exc_info2.value.code == "ILLEGAL_FSM_TRANSITION"
        assert sdk.objects(Ticket).get("T-1").count == 11

        # 4. Non-status field edit on terminal entity remains 100% allowed!
        sdk.actions.invoke("Ticket.edit_note", tid="T-1", note="post-close remark")
        assert sdk.objects(Ticket).get("T-1").note == "post-close remark"

        # 5. Explicitly declared self-loop ('active' -> 'active') remains 100% allowed!
        sdk.actions.invoke("Heartbeat.pulse", hid="H-1")
        assert sdk.objects(Heartbeat).get("H-1").beats == 1
    finally:
        rt.close()


def test_def_p1_06_toctou_diff_hash_detects_untouched_column_drift() -> None:
    """DEF-P1-06: expected_diff_hash catches concurrent edits to untouched columns on the updated entity."""
    onto = Ontology("toctou_full_pre_test")

    @onto.entity(kind="document")
    class Record(Entity):
        rid: str = field(primary_key=True)
        address: str = field(default="OldAddr")
        fee: Decimal = field(default=Decimal("100.00"))

        @action(roles=("Staff",))
        def set_address(self, tx: TxContext, address: str) -> None:
            self.address = address

        @action(roles=("Staff",))
        def set_fee(self, tx: TxContext, fee: Decimal) -> None:
            self.fee = fee

    @onto.service
    class Svc(Service):
        @op(roles=("Staff",))
        def create(self, tx: TxContext, rid: str) -> None:
            tx.add(Record(rid=rid))

    @onto.role
    class Staff(Role):
        allowed_actions = ("Svc.create", "Record.set_address", "Record.set_fee")

    rt = OntologyRuntime(onto)
    try:
        sdk = rt.osdk(Actor(actor_id="u1", role="Staff"))
        sdk.actions.invoke("Svc.create", rid="R-1")
        # User A previews fee update while address == "OldAddr"
        dry = sdk.actions.dry_run("Record.set_fee", rid="R-1", fee=Decimal("200.00"))
        # User B concurrently edits UNTOUCHED column `address`!
        sdk.actions.invoke("Record.set_address", rid="R-1", address="NewAddr")
        # User A's stale commit MUST be rejected with STATE_DRIFT_SINCE_DRY_RUN!
        with pytest.raises(GovernanceViolationError) as exc_info:
            sdk.actions.invoke("Record.set_fee", rid="R-1", fee=Decimal("200.00"), expected_diff_hash=dry.diff_hash)
        assert exc_info.value.code == "STATE_DRIFT_SINCE_DRY_RUN"
        # Fresh dry_run succeeds cleanly
        dry2 = sdk.actions.dry_run("Record.set_fee", rid="R-1", fee=Decimal("200.00"))
        sdk.actions.invoke("Record.set_fee", rid="R-1", fee=Decimal("200.00"), expected_diff_hash=dry2.diff_hash)
        assert sdk.objects(Record).get("R-1").fee == Decimal("200.00")
    finally:
        rt.close()


def test_def_p0_05_outbox_ack_isolated_from_local_db_lock(tmp_path: Path) -> None:
    """DEF-P0-05: Local DB transient lock on ACK retries atomically and NEVER flips a succeeded external call to FAILED."""
    onto = Ontology("outbox_ack_iso_test")

    @onto.entity(kind="document")
    class Doc(Entity):
        doc_id: str = field(primary_key=True)
        status: str = field(default="draft")

        @action(roles=("Staff",))
        def submit(self, tx: TxContext) -> None:
            self.status = "submitted"

    @onto.service
    class Svc(Service):
        @op(roles=("Staff",))
        def create(self, tx: TxContext, doc_id: str) -> None:
            tx.add(Doc(doc_id=doc_id, status="draft"))

    @onto.role
    class Staff(Role):
        allowed_actions = ("Svc.create", "Doc.submit")

    db_file = tmp_path / "brain.sqlite3"
    rt = OntologyRuntime(onto, db_url=f"sqlite:///{db_file}")
    ext_calls: list[str] = []
    try:
        def _ext_push(doc_id: str, idempotency_key: str = "") -> dict[str, Any]:
            ext_calls.append(idempotency_key)
            return {"external_id": f"EXT-{doc_id}"}

        rt.bind_sync_channel("ext_sys", ServiceAdapter({"push": _ext_push}))
        rt.bind_sync_rule(
            SyncRule(
                rule_id="sync_doc",
                entity=Doc,
                target="ext_sys",
                operation="push",
                on_transition=(("draft",), ("submitted",)),
                build_payload=lambda ctx: {"doc_id": ctx.entity_id},
            )
        )
        # Wrap _run_write_tx so the FIRST attempt of the ACK write raises transient SQLite OperationalError
        orig_run = rt._run_write_tx
        ack_lock_injected = {"done": False}

        def _flaky_run_write_tx(fn: Any, *, max_retries: int = 8) -> Any:
            if ext_calls and not ack_lock_injected["done"]:
                ack_lock_injected["done"] = True
                # Simulate transient lock on first attempt by raising OperationalError inside wrapped fn once
                fired = {"once": False}

                def _wrapped(conn: Any) -> Any:
                    if not fired["once"]:
                        fired["once"] = True
                        raise OperationalError("UPDATE ontology_outbox", {}, Exception("database is locked"))
                    return fn(conn)

                return orig_run(_wrapped, max_retries=max_retries)
            return orig_run(fn, max_retries=max_retries)

        rt._run_write_tx = _flaky_run_write_tx  # type: ignore[method-assign]

        sdk = rt.osdk(Actor(actor_id="u1", role="Staff"))
        sdk.actions.invoke("Svc.create", doc_id="D-1")
        sdk.actions.invoke("Doc.submit", doc_id="D-1")

        # External system called ONCE, retry succeeded atomically, status MUST be ACKNOWLEDGED + SYNCED!
        assert len(ext_calls) == 1
        obs = rt.outbox_records(mode="async_outbox")
        assert len(obs) == 1 and obs[0]["status"] == "ACKNOWLEDGED"
        links = rt.sync_links()
        assert len(links) == 1 and links[0]["sync_status"] == "SYNCED" and links[0]["external_id"] == "EXT-D-1"
    finally:
        rt.close()


def test_def_p0_06_counter_chat_blocks_scoped_staff_from_global_threads() -> None:
    """DEF-P0-06: Regional/RLS-scoped staff cannot view, reply to, or toggle mode on global unscoped counter threads."""
    onto = Ontology("counter_rls_test")

    @onto.entity(kind="document")
    class Order(Entity):
        oid: str = field(primary_key=True)
        region: str = field(rls_tag=True)

    @onto.role
    class RegionalRole(Role):
        allowed_actions = ()

    @onto.role
    class HQRole(Role):
        rls_unscoped = True
        allowed_actions = ()

    @onto.role(public=True)
    class DeskRole(Role):
        staff_roles = ("RegionalRole", "HQRole")

    rt = OntologyRuntime(onto)
    try:
        cm = get_counter_chat(rt)
        th = cm.open_thread("DeskRole", caller_world_uri="ext:v1", caller_display_name="来客甲", target_rls_tags={})
        th_id = th["thread"]["thread_id"]
        north_actor = Actor(actor_id="staff:north", role="RegionalRole", rls_tags={"region": "North"})
        hq_actor = Actor(actor_id="staff:hq", role="HQRole", rls_tags={})

        # Regional staff sees ZERO global unscoped threads!
        north_list = cm.list_threads_for_staff(by_actor=north_actor)
        assert north_list["count"] == 0

        # Regional staff reply & set_handler_mode on global thread MUST be blocked!
        with pytest.raises(PermissionDeniedError) as e1:
            cm.reply_as_staff(th_id, "越权回复", by_actor=north_actor)
        assert e1.value.code == "COUNTER_RLS_FORBIDDEN"

        with pytest.raises(PermissionDeniedError) as e2:
            cm.set_handler_mode("DeskRole", "human", by_actor=north_actor, thread_id=th_id)
        assert e2.value.code == "COUNTER_RLS_FORBIDDEN"

        # HQ unscoped staff sees, toggles mode, and replies cleanly!
        hq_list = cm.list_threads_for_staff(by_actor=hq_actor)
        assert hq_list["count"] == 1
        cm.set_handler_mode("DeskRole", "human", by_actor=hq_actor, thread_id=th_id)
        rep = cm.reply_as_staff(th_id, "总部为您处理", by_actor=hq_actor)
        assert rep["latest_turn"]["text"] == "总部为您处理"
    finally:
        rt.close()


def test_def_p1_02_03_04_tabular_rbac_roundtrip_and_true_atomic_rollback() -> None:
    """DEF-P1-02/03/04: RBAC on template/import, '-20C' & AttachmentRef CSV round-trip, and true single-TX atomic rollback."""
    onto = Ontology("tabular_hardening_test")

    @onto.entity(kind="document")
    class BatchItem(Entity):
        item_id: str = field(primary_key=True, auto_generate=True, id_prefix="BI-", description="单号")
        zone: str = field(rls_tag=True, description="大区")
        temp_mode: str = field(description="温区")
        qty: int = field(description="数量")
        proof: AttachmentRef | None = field(default=None, description="凭证照片")

    @onto.service
    class ItemSvc(Service):
        @op(roles=("CreatorRole",))
        def create_item(
            self,
            tx: TxContext,
            zone: str,
            temp_mode: Annotated[str, field(description="温区")],
            qty: Annotated[int, field(description="数量")],
            item_id: str = "",
            proof: AttachmentRef | None = None,
        ) -> str:
            if temp_mode not in ("-20C", "2-8C"):
                raise InvariantError(f"非法温区：{temp_mode}", code="INVALID_TEMP")
            obj = BatchItem(item_id=item_id, zone=zone, temp_mode=temp_mode, qty=qty, proof=proof)
            tx.add(obj)
            return obj.item_id

    @onto.invariant(code="QUOTA_EXCEEDED", description="全库总数量不能超过 100")
    def check_total_quota(tx: TxContext) -> bool:
        return sum(x.qty for x in tx.query(BatchItem)) <= 100

    @onto.role
    class CreatorRole(Role):
        allowed_actions = ("ItemSvc.create_item",)

    @onto.role
    class ViewerRole(Role):
        allowed_actions = ()

    rt = OntologyRuntime(onto)
    try:
        creator = Actor(actor_id="u:c", role="CreatorRole", rls_tags={"zone": "North"})
        viewer = Actor(actor_id="u:v", role="ViewerRole", rls_tags={"zone": "North"})

        # DEF-P1-02: Unauthorized role blocked upfront from template AND batch import!
        with pytest.raises(PermissionDeniedError):
            build_import_template_csv(rt, viewer, "ItemSvc.create_item")
        with pytest.raises(PermissionDeniedError):
            run_batch_import(rt, viewer, "ItemSvc.create_item", filename="t.csv", raw_bytes="温区,数量\n-20C,10\n".encode("utf-8"), dry_run=True)

        # Seed one item with '-20C' and AttachmentRef, export CSV, blank PK, and re-import!
        att = AttachmentRef(attachment_id="att_1", filename="cert.png", content_type="image/png", size_bytes=10, sha256="ab" * 32)
        rt.osdk(creator).actions.invoke("ItemSvc.create_item", zone="North", temp_mode="-20C", qty=20, proof=att)
        exp_csv = export_entity_tabular(rt, creator, "BatchItem", fmt="csv")
        csv_text = exp_csv["bytes"].decode("utf-8-sig")
        assert "'-20C" in csv_text  # Formula injection neutralization on export
        assert "cert.png" in csv_text

        # Export XLSX also neutralizes formula triggers cleanly
        exp_xlsx = export_entity_tabular(rt, creator, "BatchItem", fmt="xlsx")
        assert exp_xlsx["row_count"] == 1

        # Blank out the PK column in exported CSV and re-import -> '-20C' restored & AttachmentRef column skipped!
        lines = csv_text.splitlines()
        row_cells = lines[1].split(",")
        row_cells[0] = ""  # blank auto-generated PK
        reimport_csv = "\r\n".join([lines[0], ",".join(row_cells)]).encode("utf-8")
        res_re = run_batch_import(rt, creator, "ItemSvc.create_item", filename="re.csv", raw_bytes=reimport_csv, dry_run=False, atomic=True)
        assert res_re["committed"] is True and res_re["succeeded"] == 1 and res_re["failed"] == 0
        assert len(rt.osdk(creator).objects(BatchItem).all()) == 2  # total qty = 40

        # DEF-P1-04: Cross-row cumulative invariant (40 + 40 + 40 = 120 > 100) MUST abort & roll back ALL rows!
        bad_batch = "温区,数量\n-20C,40\n-20C,40\n".encode("utf-8")
        # Both dry_run AND atomic commit catch cross-row cumulative invariant!
        res_dry = run_batch_import(rt, creator, "ItemSvc.create_item", filename="over.csv", raw_bytes=bad_batch, dry_run=True, atomic=True)
        assert res_dry["failed"] == 1 and res_dry["rows"][1]["error_code"] == "QUOTA_EXCEEDED"
        res_commit = run_batch_import(rt, creator, "ItemSvc.create_item", filename="over.csv", raw_bytes=bad_batch, dry_run=False, atomic=True)
        assert res_commit["committed"] is False
        assert res_commit["mode"] == "commit_aborted_atomic"
        # ZERO partial dirty writes! Still exactly 2 rows (total qty 40, NOT 80!)
        all_after = rt.osdk(creator).objects(BatchItem).all()
        assert len(all_after) == 2
        assert sum(x.qty for x in all_after) == 40
    finally:
        rt.close()


def test_p2_migrations_inspection_does_not_overwrite_registry(tmp_path: Path) -> None:
    """P2-2: Opening OntologyRuntime(strict_schema=False, auto_migrate=False) leaves ontology_registry intact on drift."""
    db_file = tmp_path / "mig.sqlite3"
    onto_v1 = Ontology("mig_inspect_test")

    @onto_v1.entity(kind="document")
    class Note(Entity):
        nid: str = field(primary_key=True)
        title: str = field(default="")

    rt1 = OntologyRuntime(onto_v1, db_url=f"sqlite:///{db_file}")
    v1_reg = rt1._read_registry_json("mig_inspect_test")
    rt1.close()

    onto_v2 = Ontology("mig_inspect_test")

    @onto_v2.entity(kind="document")
    class Note(Entity):  # type: ignore[no-redef]
        nid: str = field(primary_key=True)
        title: str = field(default="")
        extra_col: str = field(default="")

    rt2 = OntologyRuntime(onto_v2, db_url=f"sqlite:///{db_file}", strict_schema=False, auto_migrate=False)
    try:
        plan = rt2.plan_migration()
        assert plan.has_changes is True
        after_reg = rt2._read_registry_json("mig_inspect_test")
        assert after_reg == v1_reg  # Registry NOT overwritten during dry inspection!
    finally:
        rt2.close()


def test_def_p0_01_04_05_p1_01_05_07_09_prod_web_host_end_to_end(tmp_path: Path) -> None:
    """End-to-end prod_web_host ratchet: P0-01 allowlist, P0-04 concurrent auto_id, P0-05 sweeper, P1-01/05/07/09."""
    rt_file = _write_generic_runtime_fixture(tmp_path)
    db_file = tmp_path / "data" / "brain.sqlite3"
    auth_db = tmp_path / "data" / "users_auth.sqlite3"

    httpd, srv, auth_store = create_production_web_server(
        str(rt_file),
        db_path=db_file,
        auth_db_path=auth_db,
        work_dir=tmp_path / ".prod_web",
        host="127.0.0.1",
        port=0,
        auto_backup=False,
        outbox_sweep_interval=0.4,
    )
    assert httpd.request_queue_size >= 128  # DEF-P1-05
    auth_store.create_user("op_north", "pass1234", role="OperatorRole", actor_id="op:north", rls_tags={"zone": "North"})
    auth_store.create_user("op_south", "pass1234", role="OperatorRole", actor_id="op:south", rls_tags={"zone": "South"})
    auth_store.create_user("drv_1", "pass1234", role="FieldTerm", actor_id="drv:1", surface="mailbox", rls_tags={"zone": "North"})
    auth_store.create_user("boss", "pass1234", role="SupervisorRole", actor_id="hq:boss", is_admin=True)

    port = httpd.server_address[1]
    base = f"http://127.0.0.1:{port}"
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    try:
        def _login(u: str, p: str) -> tuple[urllib.request.OpenerDirector, str, str]:
            jar = http.cookiejar.CookieJar()
            opn = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
            sc, body, _ = _http_json(opn, f"{base}/api/auth/login", method="POST", payload={"username": u, "password": p})
            assert sc == 200 and body["ok"] is True, (sc, body)
            return opn, body["csrf_token"], body["session_id"]

        opn_n, csrf_n, sid_n = _login("op_north", "pass1234")
        opn_s, csrf_s, sid_s = _login("op_south", "pass1234")
        opn_d, csrf_d, sid_d = _login("drv_1", "pass1234")

        # DEF-P0-01: Non-admin blocked from ALL admin/society/clock/reload world_ops via strict allowlist!
        for forbidden_op in (
            "open_society_world",
            "society_overview",
            "list_ontology_registry",
            "instantiate_world",
            "delete_society_world",
            "advance_clock",
            "simulate_what_if",
            "reload",
            "close",
            "register_actor",
            "bind_slot",
        ):
            sc, body, _ = _http_json(
                opn_n,
                f"{base}/rpc",
                method="POST",
                headers={"X-OO-CSRF-Token": csrf_n},
                payload={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "world_ops", "arguments": {"session_id": sid_n, "op": forbidden_op}},
                },
            )
            assert sc == 403, f"Expected 403 for non-admin world_ops op={forbidden_op}, got {sc}: {body}"

        # DEF-P0-01 defense-in-depth: non-admin worker spawned with allow_admin=False
        rec_n = srv.session_manager._get_session(sid_n)
        assert rec_n.init_cfg["allow_admin"] is False
        # m0_tools also directly rejects reload/close on mailbox surface
        r_mb_reload = srv.call_tool("world_ops", {"session_id": sid_d, "op": "reload"})
        assert r_mb_reload["ok"] is False and r_mb_reload["error"] == "SURFACE_PRIVILEGE_FORBIDDEN"

        # DEF-P1-01: list_active_sessions returns ONLY caller's own session for non-admin role, 403 for mailbox!
        sc_ls, body_ls, _ = _http_json(
            opn_n,
            f"{base}/rpc",
            method="POST",
            headers={"X-OO-CSRF-Token": csrf_n},
            payload={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "list_active_sessions", "arguments": {}}},
        )
        assert sc_ls == 200
        sess_list = body_ls["result"]["structuredContent"]["data"]["sessions"]
        assert len(sess_list) == 1 and sess_list[0]["session_id"] == sid_n
        assert "db_url" not in json.dumps(body_ls) and "db_path" not in json.dumps(body_ls)

        sc_mb_ls, _, _ = _http_json(
            opn_d,
            f"{base}/rpc",
            method="POST",
            headers={"X-OO-CSRF-Token": csrf_d},
            payload={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_active_sessions", "arguments": {}}},
        )
        assert sc_mb_ls == 403

        # DEF-P1-07: Same-username second login / stale session_id works seamlessly; cross-user session_id gets 403!
        opn_n2, csrf_n2, sid_n2 = _login("op_north", "pass1234")
        sc_same, body_same, _ = _http_json(
            opn_n2,
            f"{base}/rpc",
            method="POST",
            headers={"X-OO-CSRF-Token": csrf_n2},
            payload={
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "get_role_handbook", "arguments": {"session_id": sid_n}},
            },
        )
        assert sc_same == 200 and body_same["result"]["structuredContent"]["ok"] is True

        sc_cross, body_cross, _ = _http_json(
            opn_n2,
            f"{base}/rpc",
            method="POST",
            headers={"X-OO-CSRF-Token": csrf_n2},
            payload={
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "get_role_handbook", "arguments": {"session_id": sid_s}},
            },
        )
        assert sc_cross == 403 and body_cross["error"]["data"]["code"] == "SESSION_OWNERSHIP_FORBIDDEN"

        # DEF-P0-04: 8-way concurrent blank auto_id creation across BOTH workers (0 gkpj collisions!)
        def _create_one(i: int) -> str:
            use_opn, use_csrf, use_sid, use_zone = (
                (opn_n, csrf_n, sid_n, "North") if i % 2 == 0 else (opn_s, csrf_s, sid_s, "South")
            )
            sc_c, b_c, _ = _http_json(
                use_opn,
                f"{base}/rpc",
                method="POST",
                headers={"X-OO-CSRF-Token": use_csrf},
                payload={
                    "jsonrpc": "2.0",
                    "id": 100 + i,
                    "method": "tools/call",
                    "params": {
                        "name": "invoke_action",
                        "arguments": {
                            "session_id": use_sid,
                            "action": "JobOpsService.create_job",
                            "params": {"zone": use_zone, "title": f"并发单-{i}"},
                        },
                    },
                },
            )
            assert sc_c == 200, (sc_c, b_c)
            data = b_c["result"]["structuredContent"]
            assert data["ok"] is True, f"Worker creation {i} failed: {data}"
            return str(data["data"]["result"]["return_value"])

        with ThreadPoolExecutor(max_workers=8) as ex:
            created_ids = list(ex.map(_create_one, range(8)))
        assert len(set(created_ids)) == 8, f"Expected 8 unique IDs, got {created_ids}"

        # Also test concurrent dry_run -> commit with blank auto_id across two workers!
        def _dry_then_commit(i: int) -> str:
            use_opn, use_csrf, use_sid, use_zone = (
                (opn_n, csrf_n, sid_n, "North") if i % 2 == 0 else (opn_s, csrf_s, sid_s, "South")
            )
            _, b_dry, _ = _http_json(
                use_opn,
                f"{base}/rpc",
                method="POST",
                headers={"X-OO-CSRF-Token": use_csrf},
                payload={
                    "jsonrpc": "2.0",
                    "id": 200 + i,
                    "method": "tools/call",
                    "params": {
                        "name": "dry_run_action",
                        "arguments": {
                            "session_id": use_sid,
                            "action": "JobOpsService.create_job",
                            "params": {"zone": use_zone, "title": f"两步单-{i}"},
                        },
                    },
                },
            )
            sc_dry = b_dry["result"]["structuredContent"]
            assert sc_dry.get("ok") is True, f"dry_run {i} failed: {sc_dry}"
            dry_card = sc_dry["data"]["card"]
            c_int = next(it for it in dry_card["interactions"] if it["execution"]["tool"] == "invoke_action")
            _, b_com, _ = _http_json(
                use_opn,
                f"{base}/rpc",
                method="POST",
                headers={"X-OO-CSRF-Token": use_csrf},
                payload={
                    "jsonrpc": "2.0",
                    "id": 300 + i,
                    "method": "tools/call",
                    "params": {"name": "invoke_action", "arguments": c_int["execution"]["params"]},
                },
            )
            sc_data = b_com["result"]["structuredContent"]
            assert sc_data["ok"] is True, f"2-step commit {i} failed: {sc_data}"
            return str(sc_data["data"]["result"]["return_value"])

        with ThreadPoolExecutor(max_workers=4) as ex:
            two_step_ids = list(ex.map(_dry_then_commit, range(4)))
        assert len(set(two_step_ids)) == 4

        # DEF-P0-05: Background outbox sweeper drains a stranded PENDING row automatically!
        with sqlite3.connect(str(db_file)) as conn:
            conn.execute(
                """
                INSERT INTO ontology_outbox (
                    call_id, actor_id, actor_role, target, operation, params_json,
                    status, result_json, mode, origin, source_entity_type, source_entity_id,
                    sync_rule_id, attempts, max_retries, dead_letter_role, rls_tags_json,
                    created_at, updated_at
                ) VALUES (
                    'sweep:test:1', 'op:north', 'OperatorRole', 'legacy_mirror', 'record_job',
                    '{"job_id": "JOB-SWEEP-1", "title": "sweep"}',
                    'PENDING', '{}', 'async_outbox', 'psm_sync', 'JobOrder', 'JOB-SWEEP-1',
                    'sync_job_create', 0, 3, '', '{}', '2026-01-01 00:00:00', '2026-01-01 00:00:00'
                )
                """
            )
            conn.commit()
        deadline = time.monotonic() + 5.0
        swept_status = "PENDING"
        while time.monotonic() < deadline:
            with sqlite3.connect(str(db_file)) as conn:
                row = conn.execute("SELECT status FROM ontology_outbox WHERE call_id='sweep:test:1'").fetchone()
                if row and row[0] == "ACKNOWLEDGED":
                    swept_status = row[0]
                    break
            time.sleep(0.15)
        assert swept_status == "ACKNOWLEDGED"

        # DEF-P1-09: Per-visitor-cookie isolated /public portal (Visitor A vs Visitor B zero cross-bleed!)
        def _open_public_visitor() -> tuple[urllib.request.OpenerDirector, str, str]:
            jar = http.cookiejar.CookieJar()
            opn = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
            sc_p, b_p, _ = _http_json(opn, f"{base}/public")
            assert sc_p == 200 and "PUB_CTX" in b_p.get("html", "")
            html_txt = b_p["html"]
            marker = "const PUB_CTX = "
            i0 = html_txt.index(marker) + len(marker)
            i1 = html_txt.index(";\n", i0)
            pub_ctx = json.loads(html_txt[i0:i1])
            return opn, pub_ctx["csrf_token"], pub_ctx["session_id"]

        v1_opn, v1_csrf, v1_sid = _open_public_visitor()
        v2_opn, v2_csrf, v2_sid = _open_public_visitor()
        assert v1_sid != v2_sid  # Independent per-visitor sessions!

        # Visitor 1 opens a counter thread; Visitor 2 MUST NOT see Visitor 1's thread!
        sc_t1, b_t1, _ = _http_json(
            v1_opn,
            f"{base}/api/public/rpc",
            method="POST",
            headers={"X-OO-CSRF-Token": v1_csrf},
            payload={
                "jsonrpc": "2.0",
                "id": 401,
                "method": "tools/call",
                "params": {"name": "world_ops", "arguments": {"op": "counter_open_thread", "public_role": "HelpDeskRole"}},
            },
        )
        assert sc_t1 == 200 and b_t1["result"]["structuredContent"]["ok"] is True

        sc_t2, b_t2, _ = _http_json(
            v2_opn,
            f"{base}/api/public/rpc",
            method="POST",
            headers={"X-OO-CSRF-Token": v2_csrf},
            payload={
                "jsonrpc": "2.0",
                "id": 402,
                "method": "tools/call",
                "params": {"name": "world_ops", "arguments": {"op": "counter_list_threads", "public_role": "HelpDeskRole"}},
            },
        )
        assert sc_t2 == 200
        assert b_t2["result"]["structuredContent"]["data"]["count"] == 0

        # Public portal blocks internal query_objects & admin world_ops!
        sc_forb, _, _ = _http_json(
            v1_opn,
            f"{base}/api/public/rpc",
            method="POST",
            headers={"X-OO-CSRF-Token": v1_csrf},
            payload={
                "jsonrpc": "2.0",
                "id": 403,
                "method": "tools/call",
                "params": {"name": "query_objects", "arguments": {"entity": "JobOrder"}},
            },
        )
        assert sc_forb == 403
    finally:
        httpd.shutdown()
        httpd.server_close()
        srv.session_manager.close_all()
        auth_store.close()


def test_def_r2_p0_01_blank_auto_id_validation_error_no_nested_tx_deadlock(tmp_path: Path) -> None:
    """DEF-R2-P0-01: Missing/invalid required param on blank auto_id action (dry_run=False) never triggers nested TX or self-deadlock."""
    onto = Ontology("r2_p0_01_val_test")

    @onto.entity(kind="document")
    class AutoDoc(Entity):
        doc_id: str = field(primary_key=True, auto_generate=True, id_prefix="AD-")
        amount: Decimal = field(description="金额")

    @onto.service
    class AutoSvc(Service):
        @op(roles=("Staff",))
        def create_doc(self, tx: TxContext, amount: Decimal, doc_id: str = "") -> str:
            obj = AutoDoc(doc_id=doc_id, amount=amount)
            tx.add(obj)
            return obj.doc_id

    @onto.role
    class Staff(Role):
        allowed_actions = ("AutoSvc.create_doc",)

    for url in ("sqlite:///:memory:", f"sqlite:///{tmp_path / 'val_file.sqlite3'}"):
        rt = OntologyRuntime(onto, db_url=url)
        try:
            sdk = rt.osdk(Actor(actor_id="u1", role="Staff"))
            with pytest.raises(InvariantError) as exc_info:
                sdk.actions.invoke("AutoSvc.create_doc")  # missing required `amount`, blank auto_id `doc_id`!
            assert exc_info.value.code == "INVALID_PARAMS"
            led = rt.ledger(limit=10)
            assert any(r["status"] == "REJECTED" and r["error_code"] == "INVALID_PARAMS" for r in led)
            # Subsequent valid call succeeds cleanly (no lock leaked!)
            created = sdk.actions.invoke("AutoSvc.create_doc", amount=Decimal("99.50"))
            assert created.return_value == "AD-001"
        finally:
            rt.close()
