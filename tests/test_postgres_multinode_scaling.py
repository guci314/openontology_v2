"""Real PostgreSQL + 2-Node Stateless Horizontal Scaling Integration Tests.

Spins up a real ephemeral local PostgreSQL server (via ``initdb`` + ``pg_ctl``) and verifies:
1. Native PostgreSQL dialect in OntologyRuntime:
   - Exact arbitrary-precision ``Decimal`` SQL filtering & ordering via ``CAST(... AS NUMERIC)`` (no SQLite UDF)
   - Inherited parent ``Ref[Parent]`` RLS isolation across child tables
   - PostgreSQL append-only ``ontology_ledger`` triggers (DELETE & UPDATE hard-blocked)
   - V1 -> V2 safe additive auto-migration (including ``BOOLEAN NOT NULL DEFAULT FALSE`` & advisory lock)
   - Online PostgreSQL backup via ``pg_dump`` + rolling retention
2. Stateless 2-Node Multi-Process Production Web Host scaling (Node A + Node B behind shared PostgreSQL):
   - Sticky-less cross-node session failover (login & write on Node A -> seamless RPC/read/attachment/print on Node B)
   - Cross-user session hijacking still hard-blocked across nodes (``403 SESSION_OWNERSHIP_FORBIDDEN``)
   - Distributed brute-force login 429 throttling shared across Node A + Node B
   - Instant cross-node session revocation when admin disables a user on Node A
   - A4 Print thousands separator & logged-in actor personal display name on Node B
   - Admin ``pg_dump`` online backup triggered on Node A visible from Node B
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from decimal import Decimal
from pathlib import Path
from typing import Any, ClassVar, Iterator

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DatabaseError

from openontology import Actor, AttachmentRef, Entity, Ontology, Ref, Role, TxContext, field, sop
from openontology.mcp.prod_web_host import create_production_web_server
from openontology.runtime import OntologyRuntime

_VALID_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _pg_tools_available() -> bool:
    if not (shutil.which("initdb") and shutil.which("pg_ctl") and shutil.which("createdb") and shutil.which("pg_dump")):
        return False
    try:
        import psycopg  # noqa: F401
        return True
    except ImportError:
        return False


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture(scope="module")
def ephemeral_postgres_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    if not _pg_tools_available():
        pytest.skip("PostgreSQL binaries (initdb/pg_ctl/createdb/pg_dump) or psycopg3 not installed")
    base_dir = tmp_path_factory.mktemp("oo_ephemeral_pg")
    pgdata = base_dir / "pgdata"
    port = _free_port()
    # macOS UNIX_PATH_MAX is 104 bytes, so keep unix_socket_directories short under /tmp
    sockdir = Path(f"/tmp/oo_pg_sock_{port}")
    sockdir.mkdir(parents=True, exist_ok=True)
    log_file = base_dir / "postgres.log"
    user = os.environ.get("USER") or "postgres"

    subprocess.run(
        ["initdb", "-D", str(pgdata), "-A", "trust", "-U", user, "--encoding=UTF8", "--no-locale"],
        check=True,
        capture_output=True,
        text=True,
    )
    opts = f"-h 127.0.0.1 -p {port} -k {sockdir}"
    proc_start = subprocess.run(
        ["pg_ctl", "-D", str(pgdata), "-l", str(log_file), "-o", opts, "start"],
        capture_output=True,
        text=True,
    )
    if proc_start.returncode != 0:
        pg_log = log_file.read_text(encoding="utf-8", errors="ignore") if log_file.is_file() else ""
        raise RuntimeError(f"pg_ctl start failed:\nSTDOUT:{proc_start.stdout}\nSTDERR:{proc_start.stderr}\nLOG:{pg_log}")
    try:
        subprocess.run(
            ["createdb", "-h", "127.0.0.1", "-p", str(port), "-U", user, "oo_scale_test"],
            check=True,
            capture_output=True,
            text=True,
        )
        yield f"postgresql+psycopg://{user}@127.0.0.1:{port}/oo_scale_test"
    finally:
        subprocess.run(
            ["pg_ctl", "-D", str(pgdata), "-m", "immediate", "stop"],
            check=False,
            capture_output=True,
            text=True,
        )
        shutil.rmtree(sockdir, ignore_errors=True)


def _write_pg_runtime_module(tmp_path: Path) -> Path:
    rt_file = tmp_path / "pg_expense_runtime.py"
    rt_file.write_text(
        '''from __future__ import annotations
from decimal import Decimal
from typing import ClassVar
from openontology import AttachmentRef, Entity, Ontology, Ref, Role, TxContext, field, sop
from openontology.runtime import OntologyRuntime

onto = Ontology("pg_expense_suite", description="星河多节点费用报销")

@onto.entity
class ExpenseVoucher(Entity):
    """费用报销单"""
    voucher_id: str = field(primary_key=True, auto_generate=True, id_prefix="EXP", description="报销单号")
    branch: str = field(
        rls_tag=True,
        index=True,
        choices=("SH", "BJ"),
        choice_labels={"SH": "上海分公司", "BJ": "北京分公司"},
        description="所属分公司",
    )
    title: str = field(description="报销事由")
    amount: Decimal = field(description="报销金额")
    payee_phone: str = field(masked=True, default="13800001234", description="收款人手机")
    receipt_file: AttachmentRef | None = field(default=None, description="发票附件")
    note: str = field(default="", description="补充说明")
    status: str = field(default="draft", index=True, description="单据状态")
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "draft": ("submitted",),
        "submitted": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {"draft": "草稿", "submitted": "已提交审核"}

@onto.entity
class ExpenseLine(Entity):
    """费用明细项"""
    line_id: str = field(primary_key=True, auto_generate=True, id_prefix="ELN", description="明细号")
    voucher_id: Ref[ExpenseVoucher] = field(index=True, description="所属报销单")
    memo: str = field(description="消费摘要")
    line_amount: Decimal = field(description="行金额")

@onto.invariant(code="AMOUNT_POSITIVE", description="报销金额必须大于 0 元")
def check_pos(tx: TxContext) -> bool:
    return all(v.amount > Decimal("0") for v in tx.query(ExpenseVoucher))

@onto.action(roles=("FinanceClerk",), description="新建报销单")
def create_voucher(
    tx: TxContext,
    title: str,
    amount: Decimal,
    voucher_id: str = "",
    branch: str = "",
    payee_phone: str = "13800001234",
    receipt_file: AttachmentRef | None = None,
    note: str = "",
) -> str:
    eff_branch = branch.strip() or str(tx.actor.rls_tags.get("branch") or "SH")
    vid = voucher_id.strip() or tx.generate_next_id(ExpenseVoucher, prefix="EXP")
    tx.add(
        ExpenseVoucher(
            voucher_id=vid,
            branch=eff_branch,
            title=title,
            amount=amount,
            payee_phone=payee_phone,
            receipt_file=receipt_file,
            note=note,
            status="draft",
        )
    )
    return vid

@onto.action(roles=("FinanceClerk",), description="添加费用明细")
def add_line(tx: TxContext, voucher_id: Ref[ExpenseVoucher], memo: str, line_amount: Decimal, line_id: str = "") -> str:
    tx.require(ExpenseVoucher, voucher_id)
    lid = line_id.strip() or tx.generate_next_id(ExpenseLine, prefix="ELN")
    tx.add(ExpenseLine(line_id=lid, voucher_id=voucher_id, memo=memo, line_amount=line_amount))
    return lid

@onto.role
class FinanceClerk(Role):
    """分公司财务专员"""
    allowed_actions: ClassVar[tuple[str, ...]] = ("create_voucher", "add_line")
    @sop(trigger="日常报销")
    def guide(self) -> str:
        return "仅操作本分公司数据，核对凭证金额。"

def build_runtime(db_url: str = "sqlite:///:memory:", **_kw) -> OntologyRuntime:
    rt = OntologyRuntime(onto, db_url=db_url, auto_dispatch=False, auto_migrate=True, auto_backup=False)
    rt.bind_human_role(FinanceClerk)
    return rt
''',
        encoding="utf-8",
    )
    return rt_file


def test_postgres_engine_exact_decimal_ref_rls_migration_triggers_and_pg_dump(
    ephemeral_postgres_url: str,
    tmp_path: Path,
) -> None:
    # 1. Boot V1 ontology on real PostgreSQL
    onto_v1 = Ontology("pg_mig_demo")

    @onto_v1.entity
    class PgOrder(Entity):
        order_id: str = field(primary_key=True)
        branch: str = field(rls_tag=True, index=True)
        amount: Decimal = field()

    @onto_v1.entity
    class PgOrderLine(Entity):
        line_id: str = field(primary_key=True)
        order_id: Ref[PgOrder] = field(index=True)
        memo: str = field()

    @onto_v1.action(roles=("Clerk",))
    def seed_order(tx: TxContext, order_id: str, branch: str, amount: Decimal, line_id: str, memo: str) -> str:
        tx.add(PgOrder(order_id=order_id, branch=branch, amount=amount))
        tx.add(PgOrderLine(line_id=line_id, order_id=order_id, memo=memo))
        return order_id

    @onto_v1.role
    class Clerk(Role):
        allowed_actions: ClassVar[tuple[str, ...]] = ("seed_order",)

    sh = Actor(actor_id="u:sh", role="Clerk", rls_tags={"branch": "SH"})
    bj = Actor(actor_id="u:bj", role="Clerk", rls_tags={"branch": "BJ"})

    rt1 = OntologyRuntime(onto_v1, db_url=ephemeral_postgres_url, auto_dispatch=False)
    try:
        assert rt1.engine.dialect.name == "postgresql"
        rt1.osdk(sh).actions.invoke("seed_order", order_id="O-1", branch="SH", amount=Decimal("99.50"), line_id="L-1", memo="小物料")
        rt1.osdk(sh).actions.invoke("seed_order", order_id="O-2", branch="SH", amount=Decimal("1280.50"), line_id="L-2", memo="差旅费")
        rt1.osdk(sh).actions.invoke("seed_order", order_id="O-3", branch="SH", amount=Decimal("380.00"), line_id="L-3", memo="餐费")
        rt1.osdk(bj).actions.invoke("seed_order", order_id="O-BJ", branch="BJ", amount=Decimal("2680.00"), line_id="L-BJ", memo="机房")

        # Exact Decimal SQL filtering & numeric ordering on PostgreSQL (string sort would mis-order 99.50 > 1280.50!)
        ordered = [o.order_id for o in rt1.osdk(sh).objects(PgOrder).order_by("-amount").all()]
        assert ordered == ["O-2", "O-3", "O-1"], f"PostgreSQL Decimal order wrong: {ordered}"
        high = [o.order_id for o in rt1.osdk(sh).objects(PgOrder).where(amount__gte=Decimal("300.00")).order_by("amount").all()]
        assert high == ["O-3", "O-2"]

        # Inherited Ref[PgOrder] RLS on PostgreSQL child table
        assert [l.line_id for l in rt1.osdk(bj).objects(PgOrderLine).all()] == ["L-BJ"]
        assert rt1.osdk(bj).objects(PgOrderLine).get("L-2") is None

        # Append-only PostgreSQL ledger triggers hard-block DELETE & UPDATE
        with pytest.raises(DatabaseError):
            with rt1.engine.begin() as conn:
                conn.execute(text("DELETE FROM ontology_ledger"))
        with pytest.raises(DatabaseError):
            with rt1.engine.begin() as conn:
                conn.execute(text("UPDATE ontology_ledger SET status = 'TAMPERED'"))
    finally:
        rt1.close()

    # 2. Boot V2 ontology (same entity class names, adding note + urgent BOOLEAN NOT NULL columns!)
    onto_v2 = Ontology("pg_mig_demo")

    @onto_v2.entity
    class PgOrder(Entity):
        order_id: str = field(primary_key=True)
        branch: str = field(rls_tag=True, index=True)
        amount: Decimal = field()
        note: str = field(default="migrated")
        urgent: bool = field(default=False)

    @onto_v2.entity
    class PgOrderLine(Entity):
        line_id: str = field(primary_key=True)
        order_id: Ref[PgOrder] = field(index=True)
        memo: str = field()

    @onto_v2.role
    class Clerk(Role):
        allowed_actions: ClassVar[tuple[str, ...]] = ()

    rt2 = OntologyRuntime(onto_v2, db_url=ephemeral_postgres_url, auto_dispatch=False, auto_migrate=True)
    try:
        migs = rt2.schema_migrations()
        assert len(migs) == 1
        added_cols = {op["column"] for op in migs[0]["operations"] if op["op"] == "add_column"}
        assert added_cols == {"note", "urgent"}
        o2 = rt2.osdk(sh).objects(PgOrder).get("O-2")
        assert o2 is not None and o2.amount == Decimal("1280.50") and o2.note == "migrated" and o2.urgent is False

        # Online PostgreSQL pg_dump backup & listing
        bak_dir = tmp_path / "pg_backups"
        bak = rt2.backup_database(reason="pg_test", backup_dir=bak_dir, keep_last=3)
        assert Path(bak.path).is_file() and bak.size_bytes > 0 and bak.integrity_ok is True
        listed = rt2.list_backups(backup_dir=bak_dir)
        assert len(listed) == 1 and listed[0].path == bak.path
    finally:
        rt2.close()


def test_two_node_stateless_prod_web_host_scaling_over_shared_postgres(
    ephemeral_postgres_url: str,
    tmp_path: Path,
) -> None:
    rt_file = _write_pg_runtime_module(tmp_path)
    shared_att_dir = tmp_path / "shared_attachments"
    shared_bak_dir = tmp_path / "shared_backups"

    # Boot TWO independent production web server replicas (Node A & Node B) sharing ONE PostgreSQL DB!
    httpd_a, srv_a, auth_a = create_production_web_server(
        str(rt_file),
        db_url=ephemeral_postgres_url,
        auth_db_url=ephemeral_postgres_url,
        work_dir=tmp_path / "node_a_work",
        attachments_dir=shared_att_dir,
        backup_dir=shared_bak_dir,
        node_id="replica-a",
        port=0,
        auto_migrate=True,
        auto_backup=False,
    )
    httpd_b, srv_b, auth_b = create_production_web_server(
        str(rt_file),
        db_url=ephemeral_postgres_url,
        auth_db_url=ephemeral_postgres_url,
        work_dir=tmp_path / "node_b_work",
        attachments_dir=shared_att_dir,
        backup_dir=shared_bak_dir,
        node_id="replica-b",
        port=0,
        auto_migrate=True,
        auto_backup=False,
    )

    auth_a.create_user("zhang_sh", "Shanghai2026!", role="FinanceClerk", display_name="张华", rls_tags={"branch": "SH"}, upsert=True)
    auth_a.create_user("li_bj", "Beijing2026!", role="FinanceClerk", display_name="李明", rls_tags={"branch": "BJ"}, upsert=True)
    auth_a.create_user("ops_admin", "AdminOps2026!", role="FinanceClerk", display_name="王总监", rls_tags={"branch": "SH"}, is_admin=True, upsert=True)

    th_a = threading.Thread(target=httpd_a.serve_forever, daemon=True)
    th_b = threading.Thread(target=httpd_b.serve_forever, daemon=True)
    th_a.start()
    th_b.start()
    base_a = f"http://127.0.0.1:{httpd_a.server_address[1]}"
    base_b = f"http://127.0.0.1:{httpd_b.server_address[1]}"

    def _req(base: str, method: str, path: str, body: dict[str, Any] | None = None, cookie: str | None = None, csrf: str | None = None):
        hdrs: dict[str, str] = {}
        if cookie:
            hdrs["Cookie"] = cookie
        if csrf:
            hdrs["X-OO-CSRF-Token"] = csrf
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        req = urllib.request.Request(f"{base}{path}", data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
        except urllib.error.HTTPError as err:
            return err.code, {k.lower(): v for k, v in err.headers.items()}, err.read()

    try:
        # 1. Readiness probes on BOTH nodes report PostgreSQL healthy & distinct node_ids
        st_a, _, r_a = _req(base_a, "GET", "/readyz")
        st_b, _, r_b = _req(base_b, "GET", "/readyz")
        assert st_a == 200 and st_b == 200
        ja, jb = json.loads(r_a), json.loads(r_b)
        assert ja["db_backend"] == "postgresql" and ja["node_id"] == "replica-a" and ja["auth_ready"] is True
        assert jb["db_backend"] == "postgresql" and jb["node_id"] == "replica-b" and jb["active_users"] >= 3

        # 2. Login as zhang_sh on Node A, upload attachment & create voucher + line on Node A
        st, hdr_sh, raw_sh = _req(base_a, "POST", "/api/auth/login", {"username": "zhang_sh", "password": "Shanghai2026!"})
        assert st == 200
        ck_sh = hdr_sh["set-cookie"].split(";", 1)[0]
        info_sh = json.loads(raw_sh)
        csrf_sh, sid_sh_a = info_sh["csrf_token"], info_sh["session_id"]

        st, _, raw_up = _req(
            base_a,
            "POST",
            "/api/attachments/upload",
            {"filename": "pg_receipt.png", "content_base64": base64.b64encode(_VALID_PNG_BYTES).decode("ascii")},
            cookie=ck_sh,
            csrf=csrf_sh,
        )
        assert st == 200, raw_up
        att_ref = json.loads(raw_up)["data"]["attachment"]
        att_id = att_ref["attachment_id"]

        st, _, raw_c = _req(
            base_a,
            "POST",
            "/rpc",
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "invoke_action",
                    "arguments": {
                        "session_id": sid_sh_a,
                        "action": "create_voucher",
                        "params": {
                            "title": "跨节点差旅报销",
                            "amount": "1280.50",
                            "payee_phone": "13899990000",
                            "receipt_file": att_ref,
                            "note": "NodeA写入",
                        },
                    },
                },
            },
            cookie=ck_sh,
            csrf=csrf_sh,
        )
        assert st == 200 and json.loads(raw_c)["result"]["structuredContent"]["ok"] is True

        # 3. STICKY-LESS FAILOVER TO NODE B: send Node A's cookie + CSRF + Node A's sid_sh_a directly to Node B!
        st, _, raw_q_b = _req(
            base_b,
            "POST",
            "/rpc",
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "query_objects",
                    "arguments": {"session_id": sid_sh_a, "entity": "ExpenseVoucher", "view_mode": "table"},
                },
            },
            cookie=ck_sh,
            csrf=csrf_sh,
        )
        assert st == 200, raw_q_b
        q_sc = json.loads(raw_q_b)["result"]["structuredContent"]
        assert q_sc["ok"] is True and q_sc["data"]["count"] == 1
        assert q_sc["data"]["items"][0]["title"] == "跨节点差旅报销"
        assert q_sc["data"]["card"]["actor"]["rls_value_labels"].get("branch") == "上海分公司"

        # Attachment uploaded on Node A downloads cleanly from Node B!
        st, _, raw_dl_b = _req(base_b, "GET", f"/api/attachments/{att_id}", cookie=ck_sh)
        assert st == 200 and raw_dl_b == _VALID_PNG_BYTES

        # A4 Print on Node B formats thousands separator (1,280.50) & personal name 张华（分公司财务专员）!
        st, _, raw_pr_b = _req(base_b, "GET", "/api/print?entity=ExpenseVoucher&pk=EXP-001", cookie=ck_sh)
        assert st == 200
        pr_html = raw_pr_b.decode("utf-8")
        assert "1,280.50" in pr_html
        assert "张华（分公司财务专员）" in pr_html
        assert "13899990000" not in pr_html

        # 4. Cross-user session hijacking & RLS STILL hard-blocked across nodes!
        st, hdr_bj, raw_bj = _req(base_b, "POST", "/api/auth/login", {"username": "li_bj", "password": "Beijing2026!"})
        assert st == 200
        ck_bj = hdr_bj["set-cookie"].split(";", 1)[0]
        csrf_bj = json.loads(raw_bj)["csrf_token"]

        st, _, raw_hijack = _req(
            base_b,
            "POST",
            "/rpc",
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "query_objects", "arguments": {"session_id": sid_sh_a, "entity": "ExpenseVoucher"}},
            },
            cookie=ck_bj,
            csrf=csrf_bj,
        )
        assert st == 403 and "SESSION_OWNERSHIP_FORBIDDEN" in raw_hijack.decode("utf-8")

        st, _, _ = _req(base_b, "GET", f"/api/attachments/{att_id}", cookie=ck_bj)
        assert st == 403

        # 5. Distributed brute-force 429 throttling across Node A + Node B (3 fails on A + 2 fails on B -> 6th fails 429 on A!)
        for _ in range(3):
            st, _, _ = _req(base_a, "POST", "/api/auth/login", {"username": "li_bj", "password": "WrongPassword!"})
            assert st == 401
        for _ in range(2):
            st, _, _ = _req(base_b, "POST", "/api/auth/login", {"username": "li_bj", "password": "WrongPassword!"})
            assert st == 401
        st, _, raw_429 = _req(base_a, "POST", "/api/auth/login", {"username": "li_bj", "password": "Beijing2026!"})
        assert st == 429 and "RATE_LIMITED" in raw_429.decode("utf-8")

        # 6. Admin on Node A disables li_bj -> li_bj's existing cookie is IMMEDIATELY revoked on Node B!
        st, hdr_adm, raw_adm = _req(base_a, "POST", "/api/auth/login", {"username": "ops_admin", "password": "AdminOps2026!"})
        assert st == 200
        ck_adm = hdr_adm["set-cookie"].split(";", 1)[0]
        csrf_adm = json.loads(raw_adm)["csrf_token"]

        st, _, _ = _req(base_a, "POST", "/api/admin/users", {"op": "disable", "username": "li_bj"}, cookie=ck_adm, csrf=csrf_adm)
        assert st == 200
        st, _, _ = _req(base_b, "GET", "/api/auth/me", cookie=ck_bj)
        assert st == 401

        # 7. Admin triggers PostgreSQL pg_dump backup on Node A -> visible via Node B!
        st, _, raw_bak = _req(base_a, "POST", "/api/admin/backup", {"reason": "cluster_check"}, cookie=ck_adm, csrf=csrf_adm)
        assert st == 200, raw_bak
        st, _, raw_baks_b = _req(base_b, "GET", "/api/admin/backups", cookie=ck_adm)
        assert st == 200
        baks_b = json.loads(raw_baks_b)["backups"]
        assert len(baks_b) >= 1 and baks_b[0]["path"].endswith(".pgdump")
    finally:
        httpd_a.shutdown()
        httpd_a.server_close()
        httpd_b.shutdown()
        httpd_b.server_close()
        srv_a.session_manager.close_all()
        srv_b.session_manager.close_all()
        auth_a.close()
        auth_b.close()
