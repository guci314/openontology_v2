"""Deterministic Round 1 M2 Hardening Regression Suite (Tracks 1-4).

Locks every P0/P1 security, transactional reliability, simulation, modeling, and M0 UX
invariant permanently in TDD using strictly domain-agnostic synthetic ontologies.
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from openontology import (
    Actor,
    AgentInterface,
    Entity,
    Ontology,
    ReadContext,
    Ref,
    Role,
    Service,
    ServiceInterface,
    TxContext,
    Value,
    WorkItem,
    action,
    field,
    op,
    readonly,
    skill,
    sop,
    webhook,
)
from openontology.errors import (
    GovernanceViolationError,
    InvariantError,
    PermissionDeniedError,
    SideChannelViolationError,
)
from openontology.mcp.builder_tools import create_builder_mcp_server
from openontology.mcp.fde_tools import create_fde_mcp_server
from openontology.mcp.m0_tools import create_m0_mcp_server
from openontology.runtime import (
    BidirectionalSyncAdapter,
    OntologyRuntime,
    RuntimeGateway,
    SQLiteAdapterStateStore,
    ServiceAdapter,
)
from openontology.serve import create_http_gateway_server


# ---------------------------------------------------------------------------
# Track 1: Zero-Trust Security, read_sql, RLS, RBAC, Masked Full-Chain
# ---------------------------------------------------------------------------
def test_track1_read_sql_rls_masking_and_work_item_aggregate_isolation() -> None:
    onto = Ontology("sec_rls_demo")

    @onto.entity
    class VaultRecord(Entity):
        rec_id: str = field(primary_key=True)
        tenant_id: str = field(rls_tag=True, index=True)
        label: str = ""
        secret_key: str = field(default="", masked=True)
        amount: Decimal = Decimal("0.00")

        @action(roles=("Operator",))
        def update_secret(self, *, new_secret: str) -> None:
            self.secret_key = new_secret

    @onto.service
    class AuditQueryService(Service):
        @op(readonly=True, roles=("Auditor",))
        def count_records(self, tx: ReadContext) -> int:
            return len(tx.query(VaultRecord))

        @op(readonly=True)
        def get_secret_blob(self, tx: ReadContext, rec_id: str) -> dict[str, Any]:
            r = tx.require(VaultRecord, rec_id)
            return {"rec_id": r.rec_id, "secret_key": r.secret_key}

    @onto.role
    class Operator(Role):
        allowed_actions = (VaultRecord.update_secret,)

        @sop(trigger="operate")
        def operate(self) -> str:
            """Operate records."""

    @onto.role
    class Auditor(Role):
        @sop(trigger="audit")
        def audit(self) -> str:
            """Audit records."""

    @onto.action(roles=("admin",))
    def seed_rec(
        tx: TxContext,
        rec_id: str,
        tenant_id: str,
        label: str,
        secret_key: str,
        amount: Decimal,
    ) -> None:
        tx.add(
            VaultRecord(
                rec_id=rec_id,
                tenant_id=tenant_id,
                label=label,
                secret_key=secret_key,
                amount=amount,
            )
        )
        tx.add(
            WorkItem(
                item_id=f"WI-{rec_id}",
                from_role="Operator",
                to_target="Auditor",
                summary=f"Review {rec_id}",
                rls_scope={"tenant_id": tenant_id},
            )
        )

    @onto.action(roles=("Operator",))
    def tamper_cross_tenant_delete(tx: TxContext, rec_id: str) -> None:
        rec = tx.get(VaultRecord, rec_id)
        if rec is not None:
            tx.delete(rec)

    @onto.action(roles=("Operator",))
    def tamper_cross_tenant_create(tx: TxContext, rec_id: str, tenant_id: str) -> None:
        tx.add(VaultRecord(rec_id=rec_id, tenant_id=tenant_id, label="evil", secret_key="S"))

    with OntologyRuntime(onto) as rt:
        admin = rt.osdk(Actor(actor_id="adm:1", role="admin", unmasked=True))
        admin.actions.invoke("seed_rec", rec_id="R-1", tenant_id="T1", label="Alpha", secret_key="SEC-ALPHA-999", amount=Decimal("10.50"))
        admin.actions.invoke("seed_rec", rec_id="R-2", tenant_id="T2", label="Beta", secret_key="SEC-BETA-888", amount=Decimal("20.50"))

        op_t1 = Actor(actor_id="u:t1", role="Operator", rls_tags={"tenant_id": "T1"})
        sdk_t1 = rt.osdk(op_t1)

        # 1. read_sql enforces RLS across FROM, main.t, [t], comma-join, subquery, CTE, and UNION
        for sql in (
            "SELECT rec_id, label FROM vault_record",
            "SELECT rec_id FROM main.vault_record",
            "SELECT rec_id FROM [vault_record]",
            "SELECT a.rec_id FROM vault_record a, vault_record b WHERE a.rec_id = b.rec_id",
            "SELECT rec_id FROM (SELECT rec_id, tenant_id FROM vault_record)",
            "WITH cte AS (SELECT rec_id FROM vault_record) SELECT rec_id FROM cte",
            "SELECT rec_id FROM vault_record UNION SELECT rec_id FROM vault_record",
        ):
            rows = rt.read_sql(op_t1, sql)
            assert [r["rec_id"] for r in rows] == ["R-1"], f"RLS bypass on SQL: {sql} -> {rows}"

        # 2. read_sql blocks SQL comments, work_items, system tables, masked columns in WHERE/ORDER BY/aliases
        for bad_sql in (
            "SELECT rec_id FROM vault_record -- bypass",
            "SELECT rec_id FROM vault_record /* bypass */",
            "SELECT item_id FROM work_items",
            "SELECT run_id FROM ontology_ledger",
            "SELECT rec_id FROM vault_record WHERE secret_key = 'SEC-ALPHA-999'",
            "SELECT rec_id FROM vault_record ORDER BY secret_key",
            "SELECT rec_id, secret_key AS sk FROM vault_record ORDER BY sk",
            "SELECT rec_id FROM vault_record; SELECT 1",
        ):
            with pytest.raises((PermissionDeniedError, GovernanceViolationError, SideChannelViolationError)):
                rt.read_sql(op_t1, bad_sql)

        # 3. read_sql blocks aliasing masked columns and redacts direct SELECT of masked columns
        with pytest.raises(SideChannelViolationError):
            rt.read_sql(op_t1, "SELECT rec_id, secret_key AS alias_s FROM vault_record")
        sel_rows = rt.read_sql(op_t1, "SELECT rec_id, secret_key FROM vault_record")
        assert sel_rows == [{"rec_id": "R-1", "secret_key": "***"}]

        # 4. WorkItem.aggregate respects JSON rls_scope
        agg_t1 = sdk_t1.objects(WorkItem).aggregate(total=("*", "count"))
        assert agg_t1["total"] == 1

        # 5. Readonly Service RBAC & masked output redaction
        with pytest.raises(PermissionDeniedError):
            sdk_t1.services.invoke("AuditQueryService", "count_records")
        aud_t1 = rt.osdk(Actor(actor_id="aud:1", role="Auditor", rls_tags={"tenant_id": "T1"}))
        assert aud_t1.services.invoke("AuditQueryService", "count_records") == 1
        blob = sdk_t1.services.invoke("AuditQueryService", "get_secret_blob", rec_id="R-1")
        assert blob["secret_key"] == "***"

        # 6. Cross-tenant create / delete tamper blocked inside @action
        with pytest.raises(PermissionDeniedError):
            sdk_t1.actions.invoke("tamper_cross_tenant_create", rec_id="R-EVIL", tenant_id="T2")
        # Out-of-scope get returns None so delete cannot touch T2
        sdk_t1.actions.invoke("tamper_cross_tenant_delete", rec_id="R-2")
        assert admin.objects(VaultRecord).get("R-2") is not None

        # 7. Ledger RLS + masked param/diff redaction
        sdk_t1.actions.invoke("VaultRecord.update_secret", rec_id="R-1", new_secret="NEW-TOP-SECRET-777")
        t2_sdk = rt.osdk(Actor(actor_id="u:t2", role="Operator", rls_tags={"tenant_id": "T2"}))
        assert t2_sdk.ledger(limit=50) == []
        t1_ledger = sdk_t1.ledger(limit=50)
        assert len(t1_ledger) >= 1
        serialized_ledger = json.dumps(t1_ledger, ensure_ascii=False)
        assert "NEW-TOP-SECRET-777" not in serialized_ledger
        assert "SEC-ALPHA-999" not in serialized_ledger


def test_track1_reserved_roles_actor_directory_rls_and_require_registered_actors() -> None:
    onto = Ontology("iam_guard_demo")

    @onto.entity
    class NoteItem(Entity):
        note_id: str = field(primary_key=True)
        org: str = field(rls_tag=True)
        body: str = ""

    @onto.role
    class Clerk(Role):
        @sop(trigger="work")
        def work(self) -> str:
            """Work."""

    @onto.action(roles=("Clerk",))
    def create_note(tx: TxContext, note_id: str, org: str, body: str) -> None:
        tx.add(NoteItem(note_id=note_id, org=org, body=body))

    with OntologyRuntime(onto) as rt:
        rt.require_registered_actors = True
        admin = Actor(actor_id="adm:root", role="admin", unmasked=True)
        # Reserved system roles cannot be registered in ActorDirectory
        for bad_role in ("admin", "system", "ClockDaemon"):
            with pytest.raises((PermissionDeniedError, GovernanceViolationError, ValueError)):
                rt.actors.register(
                    display_name="Bad",
                    target_name=bad_role,
                    actor_id=f"bad:{bad_role}",
                    by_actor=admin,
                )

        # RuntimeGateway blocks reserved system roles including ClockDaemon
        for bad_role in ("admin", "system", "ClockDaemon"):
            gw = RuntimeGateway(rt, resolve_actor=lambda _c, r=bad_role: Actor(actor_id="ext:1", role=r))
            with pytest.raises((PermissionDeniedError, GovernanceViolationError)):
                gw._resolve_safe_actor({})

        # Unregistered actor is blocked when require_registered_actors=True
        unreg_actor = Actor(actor_id="human:ghost", role="Clerk", rls_tags={"org": "ORG-A"})
        with pytest.raises(PermissionDeniedError):
            rt.osdk(unreg_actor).actions.invoke("create_note", note_id="N-1", org="ORG-A", body="hi")

        # Registered actors work and ActorDirectory.list(by_actor=...) enforces RLS
        rt.actors.register(
            display_name="Alice",
            target_name="Clerk",
            actor_id="human:alice",
            rls_tags={"org": "ORG-A"},
            by_actor=admin,
        )
        rt.actors.register(
            display_name="Bob",
            target_name="Clerk",
            actor_id="human:bob",
            rls_tags={"org": "ORG-B"},
            by_actor=admin,
        )
        alice = Actor(actor_id="human:alice", role="Clerk", rls_tags={"org": "ORG-A"})
        rt.osdk(alice).actions.invoke("create_note", note_id="N-1", org="ORG-A", body="ok")
        visible_to_alice = rt.actors.list(by_actor=alice)
        assert [a.actor_id for a in visible_to_alice] == ["human:alice"]


# ---------------------------------------------------------------------------
# Track 2: Decimal, list[Value], Same-TX generate_id, Webhook, Outbox, Sync, HTTP
# ---------------------------------------------------------------------------
def test_track2_decimal_value_list_same_tx_id_and_diff_hash_toctou(tmp_path: Path) -> None:
    onto = Ontology("data_precision_demo")

    class EntryLine(Value):
        code: str = field(description="编码")
        amount: Decimal = field(description="金额")

    @onto.entity
    class LedgerDoc(Entity):
        doc_id: str = field(primary_key=True)
        total: Decimal = Decimal("0.00")
        secret_pin: str = field(default="", masked=True)
        lines: list[EntryLine] = field(default_factory=list)

        @action(roles=("Accountant",))
        def change_pin(self, *, pin: str) -> None:
            self.secret_pin = pin

    @onto.role
    class Accountant(Role):
        allowed_actions = (LedgerDoc.change_pin,)

        @sop(trigger="post")
        def post(self) -> str:
            """Post."""

    @onto.action(roles=("Accountant",))
    def create_batch(tx: TxContext, amounts: list[Decimal]) -> list[str]:
        ids: list[str] = []
        for idx, amt in enumerate(amounts):
            did = tx.generate_id(LedgerDoc, prefix="DOC-")
            tx.add(
                LedgerDoc(
                    doc_id=did,
                    total=amt,
                    secret_pin=f"PIN-{idx}",
                    lines=[EntryLine(code=f"L{idx}", amount=amt)],
                )
            )
            ids.append(did)
        return ids

    db_url = f"sqlite:///{tmp_path / 'prec.sqlite3'}"
    with OntologyRuntime(onto, db_url=db_url) as rt:
        acc = rt.osdk(Actor(actor_id="acc:1", role="Accountant"))
        res = acc.actions.invoke(
            "create_batch",
            amounts=[Decimal("-5.25"), Decimal("9.50"), Decimal("100.00"), Decimal("9999999999999999.05")],
        )
        assert res.return_value == ["DOC-001", "DOC-002", "DOC-003", "DOC-004"]

        # Exact DB comparison & ordering (never lexicographical string sort!)
        gt_10 = acc.objects(LedgerDoc).where(total__gt=Decimal("10.00")).order_by("total").all()
        assert [d.doc_id for d in gt_10] == ["DOC-003", "DOC-004"]
        ordered_all = acc.objects(LedgerDoc).order_by("total").all()
        assert [d.doc_id for d in ordered_all] == ["DOC-001", "DOC-002", "DOC-003", "DOC-004"]

        # Exact Python Decimal aggregate sum
        agg = acc.objects(LedgerDoc).aggregate(s=("total", "sum"), mn=("total", "min"), mx=("total", "max"))
        assert agg["s"] == Decimal("10000000000000103.30")
        assert agg["mn"] == Decimal("-5.25")
        assert agg["mx"] == Decimal("9999999999999999.05")

        # list[Value] round-trip preserves EntryLine + Decimal via ObjectProxy
        doc4 = acc.objects(LedgerDoc).get("DOC-004")
        assert doc4 is not None
        assert isinstance(doc4.lines[0], EntryLine)
        assert doc4.lines[0].amount == Decimal("9999999999999999.05")

        # ActionResult.diff_hash catches TOCTOU tampering even on masked fields
        dry = acc.actions.dry_run("LedgerDoc.change_pin", doc_id="DOC-001", pin="PIN-FINAL")
        assert dry.diff_hash is not None
        acc.actions.invoke("LedgerDoc.change_pin", doc_id="DOC-001", pin="PIN-INTERFERED")
        with pytest.raises(GovernanceViolationError) as exc_toctou:
            acc.actions.invoke(
                "LedgerDoc.change_pin",
                doc_id="DOC-001",
                pin="PIN-FINAL",
                expected_diff_hash=dry.diff_hash,
            )
        assert exc_toctou.value.code == "STATE_DRIFT_SINCE_DRY_RUN"


class _HookMeta(Value):
    trace_id: str


class _HookEvent(Value):
    meta: _HookMeta
    ref_id: str
    amount: Decimal


def test_track2_webhook_http_cors_outbox_requeue_and_sync_adapter(tmp_path: Path) -> None:
    onto = Ontology("integ_demo")

    HookMeta = _HookMeta
    HookEvent = _HookEvent

    @onto.entity
    class PayoutOrder(Entity):
        order_id: str = field(primary_key=True)
        org: str = field(rls_tag=True)
        amount: Decimal = Decimal("0.00")
        payee_iban: str = field(default="", masked=True)
        updated_on: date = date(2026, 1, 1)
        status: str = "pending"
        __transitions__ = {"pending": ["sent", "settled"], "sent": ["settled"], "settled": []}
        __state_labels__ = {"pending": "待处理", "sent": "已发送", "settled": "已结清"}

    @onto.service_interface
    class BankGateway(ServiceInterface):
        """外部网关"""

        def send_wire(self, order_id: str, amount: Decimal, payee_iban: str) -> dict[str, Any]:
            """发起指令"""

    @onto.service_interface
    class PartnerHub(ServiceInterface):
        """主数据同步接口"""

        def push_partner(self, order_id: str, amount: Decimal) -> dict[str, Any]:
            """回写主数据"""

    @onto.service_interface
    class HookContract(ServiceInterface):
        @webhook(idempotency_field="event.meta.trace_id")
        def on_receipt(self, event: HookEvent) -> dict[str, Any]:
            """Receive external webhook."""

    @onto.service
    class HookService(Service, HookContract):
        @webhook(idempotency_field="event.meta.trace_id")
        def on_receipt(self, tx: TxContext, event: HookEvent) -> dict[str, Any]:
            doc = tx.require(PayoutOrder, event.ref_id)
            doc.status = "settled"
            return {"ref_id": doc.order_id, "status": doc.status}

    @onto.role
    class Treasurer(Role):
        can_delegate_to = (BankGateway, PartnerHub)

        @sop(trigger="pay")
        def pay(self) -> str:
            """Pay."""

    @onto.action(roles=("Treasurer", "PartnerHub"))
    def upsert_order(
        tx: TxContext,
        order_id: str,
        org: str,
        amount: Decimal,
        payee_iban: str,
        updated_on: date = date(2026, 1, 1),
    ) -> None:
        if amount <= Decimal("0"):
            raise InvariantError("amount must be positive", code="INVALID_AMOUNT")
        existing = tx.get(PayoutOrder, order_id)
        if existing is None:
            tx.add(
                PayoutOrder(
                    order_id=order_id,
                    org=org,
                    amount=amount,
                    payee_iban=payee_iban,
                    updated_on=updated_on,
                )
            )
        else:
            existing.amount = amount
            existing.payee_iban = payee_iban
            existing.updated_on = updated_on

    @onto.action(roles=("Treasurer",), requires_confirm=True)
    def dispatch_payout(tx: TxContext, order_id: str) -> None:
        doc = tx.require(PayoutOrder, order_id)
        doc.status = "sent"
        tx.emit_service_call(
            BankGateway,
            "send_wire",
            params={
                "order_id": doc.order_id,
                "amount": doc.amount,
                "payee_iban": doc.payee_iban,
            },
            idempotency_key=f"WIRE-{doc.order_id}",
            rls_scope={"org": doc.org},
        )

    db_url = f"sqlite:///{tmp_path / 'integ.sqlite3'}"
    calls: list[dict[str, Any]] = []
    fail_mode = {"fail": True}

    def _wire_handler(order_id: str, amount: Decimal, payee_iban: str) -> dict[str, Any]:
        calls.append({"order_id": order_id, "amount": amount, "payee_iban": payee_iban})
        if fail_mode["fail"]:
            raise RuntimeError(f"gateway rejected iban={payee_iban}")
        return {"ok": True}

    with OntologyRuntime(onto, db_url=db_url, auto_dispatch=True) as rt:
        rt.bind("BankGateway", ServiceAdapter({"send_wire": _wire_handler}))
        tr = Actor(actor_id="tr:1", role="Treasurer", rls_tags={"org": "ORG-1"})
        tr_sdk = rt.osdk(tr)
        tr_sdk.actions.invoke("upsert_order", order_id="ORD-1", org="ORG-1", amount=Decimal("88.80"), payee_iban="IBAN-SECRET-001")

        # 1. Dry-run stages outbox preview without executing handler
        dry = tr_sdk.actions.dry_run("dispatch_payout", order_id="ORD-1")
        assert len(dry.staged_outbox) == 1
        assert dry.staged_outbox[0]["params"]["payee_iban"] == "***"
        assert len(calls) == 0

        # 2. Commit fails into DEAD_LETTER -> DLQ WorkItem & outbox_records must redact secret & enforce RLS
        tr_sdk.actions.invoke("dispatch_payout", order_id="ORD-1")
        for _ in range(3):
            rt.dispatch_pending_outbox()
        recs_org1 = rt.outbox_records(actor=tr)
        assert len(recs_org1) == 1
        assert recs_org1[0]["status"] == "DEAD_LETTER"
        assert "IBAN-SECRET-001" not in json.dumps(recs_org1, ensure_ascii=False)
        tr_org2 = Actor(actor_id="tr:2", role="Treasurer", rls_tags={"org": "ORG-2"})
        assert rt.outbox_records(actor=tr_org2) == []

        # 3. requeue_outbox recovers DEAD_LETTER after transient failure resolves
        fail_mode["fail"] = False
        req_res = rt.requeue_outbox(recs_org1[0]["call_id"], actor=tr, dispatch=True)
        assert req_res["status"] == "ACKNOWLEDGED"
        assert isinstance(calls[-1]["amount"], Decimal)

        # 4. BidirectionalSyncAdapter: failed row does NOT pollute crosswalk; shadow hashes masked & normalizes Decimal/date
        store = SQLiteAdapterStateStore(tmp_path / "adapters.sqlite3")
        ext_db: dict[str, dict[str, Any]] = {}
        sync = BidirectionalSyncAdapter(
            service_name="PartnerHub",
            uplink_action="upsert_order",
            pk_param_name="order_id",
            id_prefix="",
            actor=Actor(actor_id="sync:hub", role="PartnerHub", rls_tags={"org": "ORG-1"}),
            ext_to_onto_transform=lambda r: {
                "org": r["org"],
                "amount": Decimal(str(r["amt"])),
                "payee_iban": r["iban"],
                "updated_on": date.fromisoformat(r["dt"]),
            },
            onto_to_ext_transform=lambda d: dict(d),
            read_external=lambda k: ext_db.get(k),
            write_external=lambda k, p: ext_db.setdefault(k, {}).update(p),
            state_store=store,
        )
        rep1 = sync.sync_from_external(
            rt,
            [
                {"ext_id": "EXT-OK", "org": "ORG-1", "amt": "120.50", "iban": "IBAN-SYNC-999", "dt": "2026-05-01"},
                {"ext_id": "EXT-BAD", "org": "ORG-1", "amt": "-5.00", "iban": "IBAN-DIRTY-666", "dt": "2026-05-01"},
            ],
            external_id_field="ext_id",
        )
        assert rep1.pushed_to_brain == 1
        assert rep1.dead_lettered == 1
        assert sync.crosswalk.to_ontology_id("EXT-BAD") is None
        assert "IBAN-DIRTY-666" not in json.dumps(rep1.failed_rows, ensure_ascii=False)
        # Shadow must hash masked field and survive restart with zero echo
        shadows = store.load_shadows("PartnerHub")
        assert shadows["EXT-OK"]["payee_iban"].startswith("sha256:")
        assert "IBAN-SYNC-999" not in json.dumps(shadows, ensure_ascii=False)
        rep2 = sync.sync_from_external(
            rt,
            [{"ext_id": "EXT-OK", "org": "ORG-1", "amt": "120.50", "iban": "IBAN-SYNC-999", "dt": "2026-05-01"}],
            external_id_field="ext_id",
        )
        assert rep2.pushed_to_brain == 0 and rep2.skipped_echo_or_unchanged == 1

        # 5. HTTP serve: @webhook routing + idempotency + OPTIONS CORS + 413 body limit
        srv, _gw = create_http_gateway_server(
            rt,
            host="127.0.0.1",
            port=0,
            resolve_actor=lambda _c: Actor(actor_id="ext:gw", role="ExternalCaller", rls_tags={"org": "ORG-1"}),
            max_body_bytes=4096,
        )
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            # OPTIONS CORS allows Authorization & Idempotency-Key
            opt_req = urllib.request.Request(f"http://127.0.0.1:{port}/HookService/on_receipt", method="OPTIONS")
            with urllib.request.urlopen(opt_req) as resp:
                allow_hdrs = resp.headers.get("Access-Control-Allow-Headers", "")
                assert "Authorization" in allow_hdrs and "Idempotency-Key" in allow_hdrs

            # Duplicate webhook delivery with nested dot-path key executes idempotently
            body = json.dumps({"event": {"meta": {"trace_id": "TRC-1"}, "ref_id": "ORD-1", "amount": "88.80"}}).encode("utf-8")
            for _ in range(2):
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/HookService/on_receipt",
                    data=body,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                    assert resp.status == 200 and payload["result"]["status"] == "settled"

            # Oversized body rejected with 413
            big_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/HookService/on_receipt",
                data=b"x" * 5000,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with pytest.raises(urllib.error.HTTPError) as exc_413:
                urllib.request.urlopen(big_req)
            assert exc_413.value.code == 413
        finally:
            srv.shutdown()
            srv.server_close()


# ---------------------------------------------------------------------------
# Track 3 & 4: WorkItem Claim Lock, Mermaid, Builder Gate 7, M0 Masked Confirm Loop
# ---------------------------------------------------------------------------
def test_track3_work_item_claim_lock_chinese_receipt_and_mermaid_projection() -> None:
    onto = Ontology("collab_demo", description="协作流程系统")

    class ReviewReceipt(Value):
        approved: bool = field(description="是否同意")
        comment: str = field(description="审核意见")

    @onto.entity
    class ReviewTask(WorkItem):
        """复核待办"""

        __result_model__ = ReviewReceipt

    @onto.entity
    class RequestDoc(Entity):
        """申请单"""

        req_id: str = field(primary_key=True)
        status: str = "draft"
        __transitions__ = {"draft": ["closed"], "closed": []}
        __state_labels__ = {"draft": "起草中", "closed": "已办结"}

        @action(roles=("Approver",), description="办结申请单")
        def finish(self) -> None:
            self.status = "closed"

    @onto.role
    class Approver(Role):
        """审批专员"""

        allowed_actions = (RequestDoc.finish,)

        @sop(trigger="review")
        def do_review(self) -> str:
            """审批。"""

    @onto.action(roles=("admin",))
    def seed_wi(tx: TxContext) -> None:
        tx.add(ReviewTask(item_id="WI-LOCK-1", from_role="admin", to_target="Approver", summary="Check"))

    with OntologyRuntime(onto) as rt:
        rt.osdk(Actor(actor_id="adm", role="admin")).actions.invoke("seed_wi")
        a1 = rt.osdk(Actor(actor_id="human:a1", role="Approver"))
        a2 = rt.osdk(Actor(actor_id="human:a2", role="Approver"))

        a1.work_items.start("WI-LOCK-1")
        # Idempotent re-start by same actor succeeds
        a1.work_items.start("WI-LOCK-1")
        # Another actor attempting start gets WORK_ITEM_CLAIMED_BY_OTHER
        with pytest.raises(PermissionDeniedError) as exc_claim:
            a2.work_items.start("WI-LOCK-1")
        assert exc_claim.value.code == "WORK_ITEM_CLAIMED_BY_OTHER"

        # Invalid receipt payload yields concise Chinese error with ZERO Pydantic URLs
        with pytest.raises(InvariantError) as exc_rec:
            a1.work_items.complete("WI-LOCK-1", result_payload={})
        assert exc_rec.value.code == "INVALID_WORK_ITEM_RESULT"
        assert "https://errors.pydantic.dev" not in str(exc_rec.value)
        assert "是否同意" in str(exc_rec.value)

    # Mermaid includes subGraphTitleMargin, __state_labels__, and WorkItem __result_model__
    mm = onto.to_mermaid()
    assert "subGraphTitleMargin" in mm["overview"]
    assert 'state "起草中" as draft' in mm["state_diagrams"]["RequestDoc"]
    assert 'state "已办结" as closed' in mm["state_diagrams"]["RequestDoc"]
    assert "ReviewReceipt" in mm["domain_model"] or "是否同意" in mm["domain_model"]


def test_track4_m0_masked_form_confirm_closed_loop_and_surface_hardening(tmp_path: Path) -> None:
    dom_src = """
from openontology import Entity, Ontology, Role, ServiceInterface, TxContext, action, field, sop

onto = Ontology("m0_hardening_demo", description="通用治理演示")

@onto.service_interface
class SyncSource(ServiceInterface):
    '''外部同步源'''
    def push(self, rec_id: str) -> dict:
        '''推送'''

@onto.entity
class SecretProfile(Entity):
    '''保密档案'''
    rec_id: str = field(primary_key=True, description="档案号")
    org: str = field(rls_tag=True, description="所属组织")
    secret_code: str = field(default="", masked=True, description="保密口令")
    status: str = field(default="draft", description="状态")
    __transitions__ = {"draft": ["archived"], "archived": []}
    __state_labels__ = {"draft": "草稿态", "archived": "已归档"}

    @action(roles=("Manager",), description="归档档案")
    def archive(self) -> None:
        self.status = "archived"

@onto.role
class Manager(Role):
    '''业务主管'''
    allowed_actions = (SecretProfile.archive,)
    @sop(trigger="manage")
    def manage(self) -> str:
        '''管理档案。'''

@onto.action(roles=("Manager", "SyncSource"), description="登记保密档案")
def register_profile(tx: TxContext, rec_id: str, org: str, secret_code: str) -> None:
    tx.add(SecretProfile(rec_id=rec_id, org=org, secret_code=secret_code))
"""
    rt_src = """
from pathlib import Path
from openontology.runtime import OntologyRuntime
from m0_dom import onto

def build_runtime(db_url: str | None = None, adapter_state_dir: str | Path | None = None) -> OntologyRuntime:
    return OntologyRuntime(onto, db_url=db_url or "sqlite:///:memory:")
"""
    (tmp_path / "m0_dom.py").write_text(dom_src, encoding="utf-8")
    rt_path = tmp_path / "m0_rt.py"
    rt_path.write_text(rt_src, encoding="utf-8")
    db_path = tmp_path / "brain.sqlite3"

    # Builder Gate 7 allows ServiceInterface ("SyncSource") in @action(roles=...)
    builder = create_builder_mcp_server()
    val = builder.call_tool("check_pim_gates", {"module_path": str(tmp_path / "m0_dom.py")})
    assert val["ok"] is True and val["data"]["passed"] is True, val

    m0 = create_m0_mcp_server(allow_admin=True)
    # Non-admin wildcard rls_tags="*" is rejected
    bad_wild = m0.call_tool(
        "open_session",
        {
            "runtime_module": str(rt_path),
            "role": "Manager",
            "actor_id": "human:m1",
            "rls_tags": {"org": "*"},
            "mode": "live",
            "db_path": str(db_path),
        },
    )
    assert bad_wild["ok"] is False and bad_wild["error"] == "WILDCARD_RLS_FORBIDDEN"

    # Reserved role ClockDaemon is rejected even with allow_admin=True
    bad_clk = m0.call_tool(
        "open_session",
        {
            "runtime_module": str(rt_path),
            "role": "ClockDaemon",
            "mode": "live",
            "db_path": str(db_path),
        },
    )
    assert bad_clk["ok"] is False and bad_clk["error"] == "ADMIN_ROLE_FORBIDDEN"

    # Normal Manager session: masked dry_run -> confirm closed loop works without PARAMS_HASH_MISMATCH!
    s_mgr = m0.call_tool(
        "open_session",
        {
            "runtime_module": str(rt_path),
            "role": "Manager",
            "actor_id": "human:mgr1",
            "rls_tags": {"org": "ORG-A"},
            "mode": "live",
            "db_path": str(db_path),
        },
    )
    assert s_mgr["ok"] is True, s_mgr
    sid = s_mgr["data"]["session_id"]

    try:
        dry = m0.call_tool(
            "dry_run_action",
            {
                "session_id": sid,
                "action": "register_profile",
                "params": {"rec_id": "P-1", "org": "ORG-A", "secret_code": "MY-REAL-SECRET-42"},
            },
        )
        assert dry["ok"] is True, dry
        card = dry["data"]["card"]
        assert card["payload"]["params"]["secret_code"] == "***"
        commit_intent = next(i for i in card["interactions"] if i["id"].startswith("commit_"))
        assert commit_intent["execution"]["params"]["params"]["secret_code"] == "***"

        # Submit the exact card commit payload (containing "***") -> must restore real secret & commit cleanly!
        committed = m0.call_tool("invoke_action", commit_intent["execution"]["params"])
        assert committed["ok"] is True, committed

        # Manager sees "***" on query, AND terminal action archive has requires_confirm=True
        q_mgr = m0.call_tool("query_objects", {"session_id": sid, "entity": "SecretProfile", "where": {"rec_id": "P-1"}})
        assert q_mgr["ok"] is True and q_mgr["data"]["items"][0]["secret_code"] == "***"
        ent_card = q_mgr["data"]["card"]
        assert "草稿态" in ent_card["subtitle"]
        archive_act = next(a for a in ent_card["payload"]["available_actions"] if a["action"] == "SecretProfile.archive")
        assert archive_act["requires_confirm"] is True

        # Admin with unmasked=True verifies the REAL secret was persisted (NOT "***")!
        s_adm = m0.call_tool(
            "open_session",
            {
                "runtime_module": str(rt_path),
                "role": "admin",
                "unmasked": True,
                "mode": "live",
                "db_path": str(db_path),
            },
        )
        assert s_adm["ok"] is True, s_adm
        adm_sid = s_adm["data"]["session_id"]
        try:
            q_adm = m0.call_tool("query_objects", {"session_id": adm_sid, "entity": "SecretProfile", "where": {"rec_id": "P-1"}})
            assert q_adm["ok"] is True
            assert q_adm["data"]["items"][0]["secret_code"] == "MY-REAL-SECRET-42"
            sec_field = next(f for f in q_adm["data"]["card"]["payload"]["fields"] if f["name"] == "secret_code")
            assert sec_field["value"] == "MY-REAL-SECRET-42"
        finally:
            m0.call_tool("world_ops", {"session_id": adm_sid, "op": "close"})
    finally:
        m0.call_tool("world_ops", {"session_id": sid, "op": "close"})


def test_round3_read_sql_3way_bypasses_pragma_invoke_external_rls_and_real_timeout() -> None:
    import time

    onto = Ontology("r3_security_demo")

    @onto.entity
    class PartnerRec(Entity):
        pid: str = field(primary_key=True)
        corp: str = field(rls_tag=True)
        secret_acct: str = field(default="", masked=True)
        label: str = ""

    @onto.entity
    class ClaimRec(Entity):
        cid: str = field(primary_key=True)
        corp: str = field(rls_tag=True)
        note: str = ""

    @onto.service_interface
    class ExtPay(ServiceInterface):
        def transfer(self, secret_acct: str) -> dict[str, Any]:
            """Transfer."""

    class PublicConsult(AgentInterface):
        @skill
        def slow_op(self, text: str) -> str:
            """Slow skill."""

    @onto.role
    class SlowDesk(Role, PublicConsult):
        can_delegate_to = (ExtPay,)

        @sop(implements="slow_op")
        def handle_slow(self) -> str:
            """Handle slow op."""

    @onto.action(roles=("admin",))
    def seed(tx: TxContext) -> None:
        tx.add(PartnerRec(pid="P-SH", corp="SH", secret_acct="SECRET-SH-111", label="SH"))
        tx.add(PartnerRec(pid="P-BJ", corp="BJ", secret_acct="SECRET-BJ-999", label="BJ"))
        tx.add(ClaimRec(cid="C-SH", corp="SH", note="ok"))
        tx.add(ClaimRec(cid="C-BJ", corp="BJ", note="other"))

    class _SlowRunner:
        def handle_work_item(self, runtime: OntologyRuntime, wi: dict[str, Any]) -> None:
            time.sleep(1.5)

    with OntologyRuntime(onto) as rt:
        rt.osdk(Actor(actor_id="adm", role="admin")).actions.invoke("seed")
        rt.bind("SlowDesk", _SlowRunner())
        rt.bind(
            "ExtPay",
            ServiceAdapter({"transfer": lambda secret_acct: (_ for _ in ()).throw(RuntimeError(f"failed for {secret_acct}"))}),
        )

        sh = Actor(actor_id="u:sh", role="SlowDesk", rls_tags={"corp": "SH"})
        bj = Actor(actor_id="u:bj", role="SlowDesk", rls_tags={"corp": "BJ"})

        # 1. ON + comma-join RLS bypass blocked
        rows_on_comma = rt.read_sql(
            sh,
            "SELECT claim_rec.cid, claim_rec.corp FROM partner_rec JOIN partner_rec p2 ON partner_rec.pid = p2.pid, claim_rec",
        )
        assert rows_on_comma and all(r["corp"] == "SH" for r in rows_on_comma)

        # 2. Parenthesized table ref `FROM (claim_rec)` RLS bypass blocked
        rows_paren = rt.read_sql(sh, "SELECT cid, corp FROM (claim_rec)")
        assert [r["cid"] for r in rows_paren] == ["C-SH"]

        # 3. CTE column rename & UNION ALL SELECT * cannot extract masked plaintext
        rows_cte = rt.read_sql(
            sh,
            "WITH c(a, b, secret, d, e) AS (SELECT * FROM partner_rec) SELECT a, secret FROM c",
        )
        assert rows_cte == [{"a": "P-SH", "secret": "***"}]
        assert "SECRET-SH-111" not in json.dumps(rows_cte)
        rows_union = rt.read_sql(
            sh,
            "SELECT 'X' a, 'SH' b, 'DUMMY' secret, 'L' d, 'E' e UNION ALL SELECT * FROM partner_rec",
        )
        assert "SECRET-SH-111" not in json.dumps(rows_union)
        assert "SECRET-BJ-999" not in json.dumps(rows_union)

        # 4. pragma_* table-valued functions blocked for non-admin
        for psql in (
            "SELECT * FROM pragma_table_info('partner_rec')",
            "SELECT * FROM pragma_table_list",
            "SELECT * FROM pragma_database_list",
        ):
            with pytest.raises(PermissionDeniedError):
                rt.read_sql(sh, psql)

        # 5. invoke_external writes rls_tags_json and sanitizes sensitive error messages
        ext_res = rt.osdk(sh).invoke_external("ExtPay", "transfer", secret_acct="SECRET-SH-111")
        assert ext_res.status == "REJECTED"
        assert "SECRET-SH-111" not in str(ext_res.error_message or "")
        assert len(rt.outbox_records(mode="sync", actor=sh)) == 1
        assert rt.outbox_records(mode="sync", actor=bj) == []

        # 6. RuntimeGateway.invoke_agent real bounded timeout returns 202 PENDING without blocking full 1.5s
        gw = RuntimeGateway(rt, resolve_actor=lambda _c: Actor(actor_id="ext:1", role="ExternalCaller", rls_tags={"corp": "SH"}))
        t0 = time.monotonic()
        res_to = gw.invoke_agent("SlowDesk", "slow_op", sync_timeout_seconds=0.1, text="hello")
        elapsed = time.monotonic() - t0
        assert res_to.status == "PENDING" and res_to.http_status == 202 and res_to.degraded_from_sync is True
        assert elapsed < 0.8, f"Expected real bounded timeout < 0.8s, took {elapsed:.2f}s"

    # 7. Single-tenant (no RLS tags on ontology) non-admin can view own ledger entries
    st_onto = Ontology("single_tenant_demo")

    @st_onto.entity
    class SimpleDoc(Entity):
        doc_id: str = field(primary_key=True)
        val: int = 0

    @st_onto.role
    class Worker(Role):
        @sop(trigger="go")
        def go(self) -> str:
            """Go."""

    @st_onto.action(roles=("Worker",))
    def make_doc(tx: TxContext, doc_id: str) -> None:
        tx.add(SimpleDoc(doc_id=doc_id, val=1))

    with OntologyRuntime(st_onto) as rt_st:
        w = rt_st.osdk(Actor(actor_id="w:1", role="Worker"))
        w.actions.invoke("make_doc", doc_id="D-1")
        entries = w.ledger(limit=10)
        assert len(entries) == 1 and entries[0]["action_name"] == "make_doc"
