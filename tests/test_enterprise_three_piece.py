"""Tests for Enterprise 3-Piece Essentials:
1. OSDK-validated CSV & Excel (.xlsx) Export + Two-Phase Atomic Batch Import
2. Pure-PIM AttachmentRef + Hardened Content-Addressed AttachmentStore (magic-byte XSS block & RLS isolation)
3. Zero-XSS A4 Printable Document HTML Generator
4. End-to-end verification through MCP world_ops and Production Multi-User Web Host HTTP endpoints.
"""

from __future__ import annotations

import base64
import io
import json
import threading
import urllib.error
import urllib.request
import zipfile
from decimal import Decimal
from pathlib import Path
from typing import Any, ClassVar

import pytest

from openontology import Actor, AttachmentRef, Entity, Ontology, Role, TxContext, field, sop
from openontology.errors import GovernanceViolationError, PermissionDeniedError
from openontology.mcp.m0_tools import create_m0_mcp_server
from openontology.mcp.prod_web_host import create_production_web_server
from openontology.runtime import (
    AttachmentStore,
    OntologyRuntime,
    export_entity_tabular,
    parse_tabular_bytes,
    render_entity_print_html,
    run_batch_import,
)

# Minimal valid 1x1 PNG header + bytes
_VALID_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)
_VALID_PDF_BYTES = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"


def _write_enterprise_runtime(tmp_path: Path) -> Path:
    rt_file = tmp_path / "ent_suite_runtime.py"
    rt_file.write_text(
        '''from __future__ import annotations
from decimal import Decimal
from typing import ClassVar
from openontology import AttachmentRef, Entity, Ontology, Ref, Role, TxContext, field, sop
from openontology.runtime import OntologyRuntime

onto = Ontology("ent_suite")

@onto.entity
class ExpenseVoucher(Entity):
    """费用报销单"""
    voucher_id: str = field(primary_key=True, auto_generate=True, id_prefix="EXP", description="报销单号")
    branch: str = field(rls_tag=True, index=True, description="分支机构")
    title: str = field(description="报销事由")
    amount: Decimal = field(description="报销金额")
    payee_phone: str = field(masked=True, default="13800001234", description="收款人手机")
    receipt_file: AttachmentRef | None = field(default=None, description="发票附件")
    status: str = field(default="draft", index=True, description="单据状态")
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "draft": ("approved",),
        "approved": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {"draft": "草稿", "approved": "已审批"}

@onto.entity
class ExpenseLine(Entity):
    """报销明细"""
    line_id: str = field(primary_key=True, description="明细号")
    voucher_id: Ref[ExpenseVoucher] = field(index=True, description="关联报销单")
    memo: str = field(description="费用说明")
    line_amount: Decimal = field(description="行金额")

@onto.invariant(code="AMOUNT_POSITIVE", description="报销金额必须大于 0")
def check_amount(tx: TxContext) -> bool:
    return all(v.amount > Decimal("0") for v in tx.query(ExpenseVoucher))

@onto.action(roles=("FinanceClerk",))
def create_voucher(
    tx: TxContext,
    voucher_id: str,
    branch: str,
    title: str,
    amount: Decimal,
    payee_phone: str = "13800009999",
    receipt_file: AttachmentRef | None = None,
) -> str:
    tx.add(
        ExpenseVoucher(
            voucher_id=voucher_id,
            branch=branch,
            title=title,
            amount=amount,
            payee_phone=payee_phone,
            receipt_file=receipt_file,
            status="draft",
        )
    )
    return voucher_id

@onto.action(roles=("FinanceClerk",))
def add_line(tx: TxContext, line_id: str, voucher_id: Ref[ExpenseVoucher], memo: str, line_amount: Decimal) -> str:
    tx.add(ExpenseLine(line_id=line_id, voucher_id=voucher_id, memo=memo, line_amount=line_amount))
    return line_id

@onto.role
class FinanceClerk(Role):
    """财务专员"""
    allowed_actions: ClassVar[tuple[str, ...]] = ("create_voucher", "add_line")
    @sop(trigger="报销管理")
    def work(self) -> str:
        return "审核并登记本分支机构报销单"

@onto.role
class HQDirector(Role):
    """总部财务总监"""
    rls_unscoped: ClassVar[bool] = True
    allowed_actions: ClassVar[tuple[str, ...]] = ("create_voucher", "add_line")
    @sop(trigger="跨区统筹")
    def work(self) -> str:
        return "跨分支机构审阅全部报销单据与发票附件"

def build_runtime(db_url: str = "sqlite:///:memory:", **_kw) -> OntologyRuntime:
    rt = OntologyRuntime(onto, db_url=db_url, auto_dispatch=False)
    rt.bind_human_role(FinanceClerk)
    rt.bind_human_role(HQDirector)
    return rt
''',
        encoding="utf-8",
    )
    return rt_file


def test_tabular_export_rls_masking_formula_guard_and_two_phase_xlsx_import(tmp_path: Path) -> None:
    onto = Ontology("tab_demo")

    @onto.entity
    class LedgerVoucher(Entity):
        """业务凭证"""
        vid: str = field(primary_key=True, description="凭证号")
        region: str = field(rls_tag=True, index=True, description="大区")
        summary: str = field(description="摘要")
        amount: Decimal = field(description="金额")
        secret_bank: str = field(masked=True, default="622200001111", description="银行卡号")
        status: str = field(default="open", description="状态")
        __state_labels__: ClassVar[dict[str, str]] = {"open": "待审核"}

    @onto.invariant(code="AMT_POSITIVE")
    def pos_amt(tx: TxContext) -> bool:
        return all(v.amount > Decimal("0") for v in tx.query(LedgerVoucher))

    @onto.action(roles=("Clerk",))
    def create_voucher(tx: TxContext, vid: str, region: str, summary: str, amount: Decimal) -> str:
        tx.add(LedgerVoucher(vid=vid, region=region, summary=summary, amount=amount))
        return vid

    @onto.role
    class Clerk(Role):
        allowed_actions: ClassVar[tuple[str, ...]] = ("create_voucher",)

    rt = OntologyRuntime(onto, db_url=f"sqlite:///{tmp_path / 'tab.sqlite3'}")
    try:
        sh_actor = Actor(actor_id="u:sh", role="Clerk", rls_tags={"region": "SH"})
        bj_actor = Actor(actor_id="u:bj", role="Clerk", rls_tags={"region": "BJ"})
        rt.execute(sh_actor, "create_voucher", vid="V-1", region="SH", summary="=CMD|' /C calc'!A0", amount=Decimal("100.00"))
        rt.execute(bj_actor, "create_voucher", vid="V-2", region="BJ", summary="北京机票", amount=Decimal("880.00"))

        # 1. CSV Export enforces RLS (only SH row), masks secret_bank as ***, neutralizes Excel formula injection
        csv_exp = export_entity_tabular(rt, sh_actor, "LedgerVoucher", fmt="csv")
        assert csv_exp["row_count"] == 1
        csv_text = csv_exp["bytes"].decode("utf-8-sig")
        assert "V-1" in csv_text
        assert "V-2" not in csv_text
        assert "622200001111" not in csv_text
        assert "***" in csv_text
        assert "'=CMD" in csv_text  # Formula injection neutralized!

        # 2. XLSX Export roundtrips cleanly through our pure-Python OOXML parser
        xlsx_exp = export_entity_tabular(rt, sh_actor, "LedgerVoucher", fmt="xlsx")
        assert xlsx_exp["row_count"] == 1
        headers, parsed_rows = parse_tabular_bytes(xlsx_exp["filename"], xlsx_exp["bytes"])
        assert "凭证号" in headers and "摘要" in headers
        assert len(parsed_rows) == 1 and parsed_rows[0]["凭证号"] == "V-1"

        # 3. Two-phase CSV batch import using Chinese column headers:
        #    Case A: One bad row (amount <= 0) fails dry-run AND aborts atomic commit with ZERO DB writes!
        bad_csv = "凭证号,摘要,金额\r\nV-10,上海文具,50.00\r\nV-11,非法负金额,-10.00\r\n".encode("utf-8-sig")
        prev = run_batch_import(rt, sh_actor, "create_voucher", filename="bad.csv", raw_bytes=bad_csv, dry_run=True)
        assert prev["total"] == 2 and prev["succeeded"] == 1 and prev["failed"] == 1 and prev["committed"] is False
        assert rt.osdk(sh_actor).objects(LedgerVoucher).get("V-10") is None

        aborted = run_batch_import(rt, sh_actor, "create_voucher", filename="bad.csv", raw_bytes=bad_csv, dry_run=False, atomic=True)
        assert aborted["committed"] is False and aborted["mode"] == "commit_aborted_atomic"
        assert rt.osdk(sh_actor).objects(LedgerVoucher).get("V-10") is None

        #    Case B: Clean batch commits atomically and automatically binds actor's RLS region="SH"
        good_csv = "凭证号,摘要,金额\r\nV-20,上海交通费,88.50\r\nV-21,上海餐费,120.00\r\n".encode("utf-8-sig")
        ok_res = run_batch_import(rt, sh_actor, "create_voucher", filename="good.csv", raw_bytes=good_csv, dry_run=False, atomic=True)
        assert ok_res["committed"] is True and ok_res["succeeded"] == 2 and ok_res["failed"] == 0
        v20 = rt.osdk(sh_actor).objects(LedgerVoucher).get("V-20")
        assert v20 is not None and v20.region == "SH" and v20.amount == Decimal("88.50")
    finally:
        rt.close()


def test_attachment_store_magic_byte_xss_guard_and_rls_isolation(tmp_path: Path) -> None:
    store = AttachmentStore(tmp_path / "att_store", max_bytes=1024 * 1024)
    sh_actor = Actor(actor_id="u:sh", role="Clerk", rls_tags={"branch": "SH"})
    bj_actor = Actor(actor_id="u:bj", role="Clerk", rls_tags={"branch": "BJ"})
    adm = Actor(actor_id="u:adm", role="admin")

    # Reject disguised HTML / SVG XSS & executables even when claiming image/png
    with pytest.raises(GovernanceViolationError) as e1:
        store.save(actor=sh_actor, world_uri="world://w/1", filename="evil.png", raw_bytes=b"<svg onload=alert(1)></svg>", declared_content_type="image/png")
    assert e1.value.code == "UNSUPPORTED_ATTACHMENT_TYPE"

    with pytest.raises(GovernanceViolationError) as e2:
        store.save(actor=sh_actor, world_uri="world://w/1", filename="payload.pdf", raw_bytes=b"MZ\x90\x00binary", declared_content_type="application/pdf")
    assert e2.value.code == "UNSUPPORTED_ATTACHMENT_TYPE"

    # Valid PNG & PDF save cleanly, strip path traversal in filename
    rec_png = store.save(actor=sh_actor, world_uri="world://w/1", filename="../../receipt.png", raw_bytes=_VALID_PNG_BYTES)
    assert rec_png.filename == "receipt.png"
    assert rec_png.content_type == "image/png"
    assert rec_png.to_ref().attachment_id == rec_png.attachment_id

    rec_pdf = store.save(actor=sh_actor, world_uri="world://w/1", filename="invoice.pdf", raw_bytes=_VALID_PDF_BYTES)
    assert rec_pdf.content_type == "application/pdf"

    # Same-branch actor & admin can download; cross-branch actor is HARD BLOCKED
    loaded, data = store.load(rec_pdf.attachment_id, actor=sh_actor, world_uri="world://w/1")
    assert loaded.filename == "invoice.pdf" and data == _VALID_PDF_BYTES
    _, data_adm = store.load(rec_pdf.attachment_id, actor=adm, world_uri="world://w/1")
    assert data_adm == _VALID_PDF_BYTES

    with pytest.raises(PermissionDeniedError) as e_rls:
        store.load(rec_pdf.attachment_id, actor=bj_actor, world_uri="world://w/1")
    assert e_rls.value.code == "RLS_READ_FORBIDDEN"


def test_enterprise_three_piece_end_to_end_via_mcp_and_prod_web_host(tmp_path: Path) -> None:
    rt_file = _write_enterprise_runtime(tmp_path)
    db_file = tmp_path / "ent_prod.sqlite3"
    httpd, srv, auth_store = create_production_web_server(
        str(rt_file),
        db_path=db_file,
        port=0,
        auto_migrate=True,
        auto_backup=False,
    )
    auth_store.create_user("sh_fin", "Pass1234!", role="FinanceClerk", actor_id="fin:sh", display_name="王会计", rls_tags={"branch": "SH"})
    auth_store.create_user("bj_fin", "Pass1234!", role="FinanceClerk", actor_id="fin:bj", display_name="赵会计", rls_tags={"branch": "BJ"})

    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"

    def _req(method: str, path: str, body: dict[str, Any] | None = None, cookie: str | None = None, csrf: str | None = None):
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
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
        except urllib.error.HTTPError as err:
            return err.code, {k.lower(): v for k, v in err.headers.items()}, err.read()

    try:
        st, hdr_sh, raw_sh = _req("POST", "/api/auth/login", {"username": "sh_fin", "password": "Pass1234!"})
        assert st == 200
        ck_sh = hdr_sh["set-cookie"].split(";", 1)[0]
        info_sh = json.loads(raw_sh)
        csrf_sh, sid_sh = info_sh["csrf_token"], info_sh["session_id"]

        st, hdr_bj, raw_bj = _req("POST", "/api/auth/login", {"username": "bj_fin", "password": "Pass1234!"})
        assert st == 200
        ck_bj = hdr_bj["set-cookie"].split(";", 1)[0]

        # 1. Upload PDF attachment via authenticated HTTP endpoint
        st, _, raw_up = _req(
            "POST",
            "/api/attachments/upload",
            {"filename": "差旅发票.pdf", "content_base64": base64.b64encode(_VALID_PDF_BYTES).decode("ascii")},
            cookie=ck_sh,
            csrf=csrf_sh,
        )
        assert st == 200, raw_up
        att_ref = json.loads(raw_up)["data"]["attachment"]
        att_id = att_ref["attachment_id"]

        # SH downloads cleanly with CSP sandbox header; BJ gets 403 RLS_READ_FORBIDDEN
        st, hdr_dl, raw_dl = _req("GET", f"/api/attachments/{att_id}", cookie=ck_sh)
        assert st == 200 and raw_dl == _VALID_PDF_BYTES
        assert "default-src 'none'" in hdr_dl.get("content-security-policy", "")
        st, _, _ = _req("GET", f"/api/attachments/{att_id}", cookie=ck_bj)
        assert st == 403

        # 2. Create voucher with AttachmentRef + child line item via /rpc (includes XSS string in title to test print escaping!)
        st, _, raw_c = _req(
            "POST",
            "/rpc",
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "invoke_action",
                    "arguments": {
                        "session_id": sid_sh,
                        "action": "create_voucher",
                        "params": {
                            "voucher_id": "EXP-001",
                            "branch": "SH",
                            "title": "客户拜访<script>alert(1)</script>",
                            "amount": "350.00",
                            "payee_phone": "13912345678",
                            "receipt_file": att_ref,
                        },
                    },
                },
            },
            cookie=ck_sh,
            csrf=csrf_sh,
        )
        assert st == 200 and json.loads(raw_c)["result"]["structuredContent"]["ok"] is True

        st, _, raw_l = _req(
            "POST",
            "/rpc",
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "invoke_action",
                    "arguments": {
                        "session_id": sid_sh,
                        "action": "add_line",
                        "params": {"line_id": "LN-1", "voucher_id": "EXP-001", "memo": "高铁票", "line_amount": "350.00"},
                    },
                },
            },
            cookie=ck_sh,
            csrf=csrf_sh,
        )
        assert st == 200 and json.loads(raw_l)["result"]["structuredContent"]["ok"] is True

        # 3. Export Excel (.xlsx) & CSV via authenticated HTTP endpoint
        #    Ratchet P1-3: AttachmentRef formats cleanly as filename (no raw JSON), numeric Decimal writes numeric cell <v>
        st, hdr_ex, raw_xlsx = _req("GET", "/api/export?entity=ExpenseVoucher&format=xlsx", cookie=ck_sh)
        assert st == 200
        assert "spreadsheetml" in hdr_ex.get("content-type", "")
        _, x_rows = parse_tabular_bytes("export.xlsx", raw_xlsx)
        assert len(x_rows) == 1 and x_rows[0]["报销单号"] == "EXP-001" and x_rows[0]["收款人手机"] == "***"
        with zipfile.ZipFile(io.BytesIO(raw_xlsx), "r") as zf:
            sh_xml = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
            assert "差旅发票.pdf" in sh_xml
            assert '"attachment_id"' not in sh_xml
            assert "<v>350.00</v>" in sh_xml

        st, _, raw_csv = _req("GET", "/api/export?entity=ExpenseVoucher&format=csv", cookie=ck_sh)
        assert st == 200
        csv_txt = raw_csv.decode("utf-8-sig")
        assert "差旅发票.pdf" in csv_txt
        assert '"attachment_id"' not in csv_txt

        # 4. Render A4 printable document via authenticated HTTP endpoint (XSS escaped, masked ***, child line included!)
        #    Ratchet P1-2b: local timestamp (no raw ' UTC') + iframe auto-hide toolbar script
        st, _, raw_pr = _req("GET", "/api/print?entity=ExpenseVoucher&pk=EXP-001", cookie=ck_sh)
        assert st == 200
        html_txt = raw_pr.decode("utf-8")
        assert "EXP-001" in html_txt
        assert "高铁票" in html_txt
        assert "差旅发票.pdf" in html_txt
        assert "13912345678" not in html_txt
        assert "<script>alert(1)</script>" not in html_txt
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_txt
        assert " UTC<" not in html_txt
        assert "window.self !== window.top" in html_txt

        # Cross-branch BJ user cannot print SH voucher OR read/export SH child line items (Ratchet P0-2)!
        st, _, _ = _req("GET", "/api/print?entity=ExpenseVoucher&pk=EXP-001", cookie=ck_bj)
        assert st == 404
        st, _, _ = _req("GET", "/api/print?entity=ExpenseLine&pk=LN-1", cookie=ck_bj)
        assert st == 404
        st, _, raw_bj_lines = _req("GET", "/api/export?entity=ExpenseLine&format=csv", cookie=ck_bj)
        assert st == 200
        _, bj_line_rows = parse_tabular_bytes("bj_lines.csv", raw_bj_lines)
        assert bj_line_rows == [], f"Cross-tenant child line leak detected: {bj_line_rows}"

        # 5. Ratchet P0-1 & P1-1: multi-row auto-ID CSV batch import commits sequentially without ID collision,
        #    and invariant errors surface Chinese business descriptions instead of raw English code!
        bad_csv = "\ufefftitle,amount,payee_phone\n正常单,100.00,13800001111\n负额单,-50,13800002222\n".encode("utf-8")
        st, _, raw_bad = _req(
            "POST",
            "/rpc",
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "world_ops",
                    "arguments": {
                        "session_id": sid_sh,
                        "op": "import_tabular",
                        "action": "create_voucher",
                        "filename": "bad.csv",
                        "content_base64": base64.b64encode(bad_csv).decode("ascii"),
                        "dry_run": True,
                        "atomic": True,
                    },
                },
            },
            cookie=ck_sh,
            csrf=csrf_sh,
        )
        assert st == 200
        bad_rep = json.loads(raw_bad)["result"]["structuredContent"]["data"]
        assert bad_rep["failed"] == 1
        bad_err = bad_rep["rows"][1]["error_message"]
        assert "报销金额必须大于 0" in bad_err and "Invariant '" not in bad_err

        good_csv = "\ufefftitle,amount,payee_phone\n上海午餐,180.00,13811110000\n虹桥高铁,553.00,13822220000\n".encode("utf-8")
        for step_id, is_dry in ((4, True), (5, False)):
            st, _, raw_good = _req(
                "POST",
                "/rpc",
                {
                    "jsonrpc": "2.0",
                    "id": step_id,
                    "method": "tools/call",
                    "params": {
                        "name": "world_ops",
                        "arguments": {
                            "session_id": sid_sh,
                            "op": "import_tabular",
                            "action": "create_voucher",
                            "filename": "good.csv",
                            "content_base64": base64.b64encode(good_csv).decode("ascii"),
                            "dry_run": is_dry,
                            "atomic": True,
                        },
                    },
                },
                cookie=ck_sh,
                csrf=csrf_sh,
            )
            assert st == 200
            rep = json.loads(raw_good)["result"]["structuredContent"]["data"]
            assert rep["total"] == 2 and rep["succeeded"] == 2 and rep["failed"] == 0, rep
            if not is_dry:
                assert rep["committed"] is True
                ids = [r["params"]["voucher_id"] for r in rep["rows"]]
                assert len(set(ids)) == 2, f"Auto-ID collision in multi-row batch import: {ids}"
    finally:
        httpd.shutdown()
        httpd.server_close()
        srv.session_manager.close_all()


def test_attachment_store_allows_rls_unscoped_hq_role_while_blocking_other_branches(tmp_path: Path) -> None:
    """Ratchet for Swarm #188 M2 Bug 3: rls_unscoped=True HQ roles must read regional attachments."""
    # 1. Direct AttachmentStore unit check
    store = AttachmentStore(tmp_path / "att_store")
    sh_actor = Actor(actor_id="u:sh", role="FinanceClerk", rls_tags={"branch": "SH"})
    bj_actor = Actor(actor_id="u:bj", role="FinanceClerk", rls_tags={"branch": "BJ"})
    hq_actor = Actor(actor_id="u:hq", role="HQDirector", rls_tags={})
    rec = store.save(actor=sh_actor, world_uri="world://ent/live", filename="invoice.png", raw_bytes=_VALID_PNG_BYTES)

    with pytest.raises(PermissionDeniedError):
        store.load(rec.attachment_id, actor=bj_actor, world_uri="world://ent/live", rls_unscoped=False)
    loaded_rec, loaded_bytes = store.load(
        rec.attachment_id, actor=hq_actor, world_uri="world://ent/live", rls_unscoped=True
    )
    assert loaded_rec.attachment_id == rec.attachment_id
    assert loaded_bytes == _VALID_PNG_BYTES

    # 2. End-to-end Production Web Host + MCP world_ops(op="get_attachment") check
    rt_file = _write_enterprise_runtime(tmp_path)
    httpd, srv, auth_store = create_production_web_server(
        str(rt_file),
        db_path=tmp_path / "hq_prod.sqlite3",
        port=0,
        auto_migrate=True,
        auto_backup=False,
    )
    auth_store.create_user(
        "sh_clerk",
        "Password123!",
        role="FinanceClerk",
        actor_id="fin:sh",
        display_name="上海财务",
        rls_tags={"branch": "SH"},
    )
    auth_store.create_user(
        "bj_clerk",
        "Password123!",
        role="FinanceClerk",
        actor_id="fin:bj",
        display_name="北京财务",
        rls_tags={"branch": "BJ"},
    )
    auth_store.create_user(
        "hq_director",
        "Password123!",
        role="HQDirector",
        actor_id="hq:dir",
        display_name="总部总监",
        rls_tags={},
    )
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    base_url = f"http://127.0.0.1:{httpd.server_address[1]}"

    def _req(
        method: str,
        path: str,
        body: Any = None,
        *,
        cookie: str = "",
        csrf: str = "",
    ) -> tuple[int, dict[str, str], bytes]:
        headers: dict[str, str] = {}
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if cookie:
            headers["Cookie"] = cookie
        if csrf:
            headers["X-OO-CSRF-Token"] = csrf
        req = urllib.request.Request(base_url + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
        except urllib.error.HTTPError as err:
            return err.code, {k.lower(): v for k, v in err.headers.items()}, err.read()

    def _login(u: str) -> tuple[str, str]:
        st, hdrs, raw = _req("POST", "/api/auth/login", {"username": u, "password": "Password123!"})
        assert st == 200, raw
        ck = hdrs["set-cookie"].split(";", 1)[0]
        return ck, json.loads(raw)["csrf_token"]

    try:
        ck_sh, csrf_sh = _login("sh_clerk")
        ck_bj, _ = _login("bj_clerk")
        ck_hq, _ = _login("hq_director")

        st, _, raw_up = _req(
            "POST",
            "/api/attachments/upload",
            {
                "filename": "sh_receipt.pdf",
                "content_base64": base64.b64encode(_VALID_PDF_BYTES).decode("ascii"),
            },
            cookie=ck_sh,
            csrf=csrf_sh,
        )
        assert st == 200, raw_up
        att_id = json.loads(raw_up)["data"]["attachment"]["attachment_id"]

        # BJ branch user still blocked with 403
        st_bj, _, _ = _req("GET", f"/api/attachments/{att_id}", cookie=ck_bj)
        assert st_bj == 403

        # HQ Director (rls_unscoped=True) reads SH attachment cleanly with 200 OK
        st_hq, hdrs_hq, raw_hq = _req("GET", f"/api/attachments/{att_id}", cookie=ck_hq)
        assert st_hq == 200, raw_hq
        assert raw_hq == _VALID_PDF_BYTES
        assert hdrs_hq.get("content-type") == "application/pdf"
    finally:
        httpd.shutdown()
        httpd.server_close()
        srv.session_manager.close_all()


def test_workitem_attachment_result_schema_receipt_summary_and_print_actor_labels(tmp_path: Path) -> None:
    """Ratchet for Swarm #196 M2 Bugs 6, 7 & 9:
    1. WorkItem.result_schema() marks AttachmentRef | None with x-oo-attachment=True & format='oo-attachment'.
    2. Related-table _receipt_summary & A4 Print Doc format AttachmentRef as '📎 filename' (zero raw JSON/sha256)
       and resolve claimed_by via actor_labels instead of leaking raw actor_id.
    3. auto_generate=True creation dry_run -> invoke_action(expected_params_hash, expected_diff_hash) commits cleanly.
    """
    rt_file = tmp_path / "wi_att_print_runtime.py"
    rt_file.write_text(
        '''from __future__ import annotations
from typing import ClassVar
from pydantic import Field as PydanticField
from openontology import AgentInterface, AttachmentRef, Entity, Ontology, Ref, Role, TxContext, Value, WorkItem, action, field, sop
from openontology.runtime import OntologyRuntime, OrganAdapter

onto = Ontology("wi_att_print")

class DriverReceipt(Value):
    plate_no: str = PydanticField(description="车牌号")
    tracker_no: str = PydanticField(default="", description="温控记录仪编号")
    photo: AttachmentRef | None = PydanticField(default=None, description="发车合规照片")
    driver_note: str = PydanticField(default="", description="司机说明")

class FieldTerminal(AgentInterface):
    """外勤终端"""
    trust: ClassVar[str] = "organ"

onto.use(FieldTerminal)

@onto.entity
class Shipment(Entity):
    """发运单"""
    ship_id: str = field(primary_key=True, auto_generate=True, id_prefix="SHP", description="单号")
    contact_phone: str = field(masked=True, default="13900001234", description="联系人手机")
    tracker_no: str = field(default="", description="温控记录仪编号")
    status: str = field(default="open", description="状态")
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {"open": ("dispatched",), "dispatched": ("closed",), "closed": ()}
    __state_labels__: ClassVar[dict[str, str]] = {"open": "待派发", "dispatched": "已派发", "closed": "已签收"}

    @action(roles=("Dispatcher",))
    def sign_off(self, qa_note: str, tracker_no: str = "", photo: AttachmentRef | None = None) -> None:
        """质检签收"""
        if self.status != "dispatched":
            raise ValueError("仅已派发可签收")
        if tracker_no:
            self.tracker_no = tracker_no
        self.status = "closed"

@onto.entity
class DriverTask(WorkItem):
    """外勤派单任务"""
    __result_model__: ClassVar[type[Value]] = DriverReceipt
    ship_id: Ref[Shipment] = field(description="关联发运单")

@onto.action(roles=("Dispatcher",))
def create_shipment(tx: TxContext, contact_phone: str = "13900008888", ship_id: str = "") -> str:
    """新建发运单"""
    sid = ship_id.strip() or tx.generate_id(Shipment)
    tx.add(Shipment(ship_id=sid, contact_phone=contact_phone, status="open"))
    return sid

@onto.action(roles=("Dispatcher",))
def dispatch_shipment(tx: TxContext, ship_id: Ref[Shipment]) -> str:
    """派发外勤"""
    s = tx.require(Shipment, ship_id)
    s.status = "dispatched"
    wid = tx.generate_id(DriverTask)
    tx.add(
        DriverTask(
            item_id=wid,
            ship_id=ship_id,
            to_target="FieldTerminal",
            from_role="Dispatcher",
            summary="请发车并上传照片",
        )
    )
    return wid

@onto.role
class Dispatcher(Role):
    """调度员"""
    allowed_actions: ClassVar[tuple[str, ...]] = ("create_shipment", "dispatch_shipment", "Shipment.sign_off")
    can_delegate_to: ClassVar[tuple[str, ...]] = ("FieldTerminal",)
    @sop(trigger="日常调度")
    def work(self) -> str:
        return "建单并派发外勤"

def build_runtime(db_url: str = "sqlite:///:memory:", **_kw) -> OntologyRuntime:
    rt = OntologyRuntime(onto, db_url=db_url, auto_dispatch=False)
    rt.bind_human_role(Dispatcher)
    rt.bind(FieldTerminal, OrganAdapter())
    if rt.actors.get("disp:zm") is None:
        rt.actors.register(actor_id="disp:zm", display_name="周明", target_name="Dispatcher")
    if rt.actors.get("drv:hd_wang") is None:
        rt.actors.register(actor_id="drv:hd_wang", display_name="王师傅", target_name="FieldTerminal")
    return rt
''',
        encoding="utf-8",
    )

    m0 = create_m0_mcp_server()
    db_file = tmp_path / "wi_att_print.sqlite3"
    try:
        # 1. Open Dispatcher & FieldTerminal sessions
        r_disp = m0.call_tool(
            "open_session",
            {
                "runtime_module": str(rt_file),
                "role": "Dispatcher",
                "actor_id": "disp:zm",
                "actor_display_name": "周明",
                "mode": "live",
                "db_path": str(db_file),
            },
        )
        assert r_disp["ok"] is True, r_disp
        s_disp = r_disp["data"]["session_id"]
        r_drv = m0.call_tool(
            "open_session",
            {
                "runtime_module": str(rt_file),
                "role": "FieldTerminal",
                "surface": "mailbox",
                "actor_id": "drv:hd_wang",
                "actor_display_name": "王师傅",
                "mode": "live",
                "db_path": str(db_file),
            },
        )
        assert r_drv["ok"] is True, r_drv
        s_drv = r_drv["data"]["session_id"]

        # Bug 9 check: auto_generate=True + masked field dry_run -> commit(expected_params_hash, expected_diff_hash)
        dry = m0.call_tool(
            "dry_run_action",
            {"session_id": s_disp, "action": "create_shipment", "params": {"contact_phone": "13899997777"}},
        )
        assert dry["ok"] is True, dry
        commit_intent = next(
            it for it in dry["data"]["card"]["interactions"] if it["execution"]["tool"] == "invoke_action"
        )
        committed = m0.call_tool("invoke_action", commit_intent["execution"]["params"])
        assert committed["ok"] is True, committed
        ship_id = committed["data"]["result"]["return_value"]
        assert ship_id == "SHP-001"

        # Dispatch to FieldTerminal
        disp_res = m0.call_tool("invoke_action", {"session_id": s_disp, "action": "dispatch_shipment", "params": {"ship_id": ship_id}})
        assert disp_res["ok"] is True, disp_res
        wi_id = disp_res["data"]["result"]["return_value"]

        # Bug 6 backend check: inbox card result_schema carries x-oo-attachment & format='oo-attachment'
        inbox = m0.call_tool("work_items", {"session_id": s_drv, "op": "inbox"})
        assert inbox["ok"] is True
        wi_item = inbox["data"]["card"]["payload"]["inbox"]["items"][0]
        photo_schema = wi_item["result_schema"]["properties"]["photo"]
        assert photo_schema.get("x-oo-attachment") is True
        assert photo_schema.get("format") == "oo-attachment"

        # Driver uploads PNG attachment via mailbox surface & completes task with AttachmentRef
        up = m0.call_tool(
            "world_ops",
            {
                "session_id": s_drv,
                "op": "upload_attachment",
                "filename": "driver_box.png",
                "content_base64": base64.b64encode(_VALID_PNG_BYTES).decode("ascii"),
            },
        )
        assert up["ok"] is True, up
        att_ref = up["data"]["attachment"]
        assert m0.call_tool("work_items", {"session_id": s_drv, "op": "start", "item_id": wi_id})["ok"] is True
        comp = m0.call_tool(
            "work_items",
            {
                "session_id": s_drv,
                "op": "complete",
                "item_id": wi_id,
                "result_payload": {
                    "plate_no": "沪A88888",
                    "tracker_no": "LOG-2026-8801",
                    "photo": att_ref,
                    "driver_note": "已装箱预冷",
                },
            },
        )
        assert comp["ok"] is True, comp

        # Bug 7 & Bug 13 backend check:
        # 1) Detail card related_tables._receipt_summary & A4 Print Doc show '📎 driver_box.png' & '王师傅'
        # 2) Downstream Shipment.sign_off suggested_params prefills clean scalar 'LOG-2026-8801' and intact
        #    AttachmentRef dict — NEVER concatenating unrelated receipt fields or raw dict/sha256 strings!
        det = m0.call_tool("query_objects", {"session_id": s_disp, "entity": "Shipment", "pk": ship_id})
        assert det["ok"] is True
        avail_acts = det["data"]["card"]["payload"]["available_actions"]
        sign_off_act = next(a for a in avail_acts if a["action"] == "Shipment.sign_off")
        sugg = sign_off_act.get("suggested_params") or {}
        assert sugg.get("tracker_no") == "LOG-2026-8801", f"Polluted suggested_params: {sugg}"
        assert isinstance(sugg.get("photo"), dict) and sugg["photo"].get("attachment_id") == att_ref["attachment_id"], sugg
        assert "sha256" not in str(sugg.get("tracker_no") or "")
        assert "沪A88888" not in str(sugg.get("tracker_no") or "")
        rel_tables = det["data"]["card"]["payload"]["related_tables"]
        wi_tbl = next(t for t in rel_tables if t["entity_type"] == "DriverTask")
        rec_sum = wi_tbl["rows"][0]["_receipt_summary"]
        assert "📎 driver_box.png" in rec_sum
        assert "sha256" not in rec_sum and "attachment_id" not in rec_sum

        pr = m0.call_tool("world_ops", {"session_id": s_disp, "op": "render_print_doc", "entity": "Shipment", "pk": ship_id})
        assert pr["ok"] is True
        html_doc = pr["data"]["html"]
        assert "📎 driver_box.png" in html_doc
        assert "sha256" not in html_doc and "attachment_id" not in html_doc
        assert "王师傅" in html_doc
        assert "drv:hd_wang" not in html_doc
    finally:
        m0.session_manager.close_all()


def test_batch_import_same_fk_multi_row_auto_id_roundtrip_headers_zh_errors_and_template(tmp_path: Path) -> None:
    """Ratchet for Swarm #200 M2 Bugs 9 & 10:
    1. Leading Ref[Client] foreign key (client_code) MUST NOT be mistaken for the creation primary key;
       importing multiple rows for the SAME client_code with blank auto_id generates sequential IDs cleanly.
    2. Re-importing exported Chinese column headers (from target Entity field descriptions) and display-labeled
       Ref cells like '上海医药 (CLI-01)' works seamlessly.
    3. ValidationError produces pure Chinese messages with ZERO Pydantic class names or errors.pydantic.dev URLs.
    4. build_import_template_csv & world_ops(op='import_template') emit clean Chinese CSV headers.
    """
    from openontology.runtime import build_import_template_csv

    onto = Ontology("fk_batch_ratchet")

    @onto.entity(kind="master")
    class PartnerClient(Entity):
        """往来客户"""
        client_code: str = field(primary_key=True, description="客户编号")
        region: str = field(rls_tag=True, description="大区")
        name: str = field(description="客户名称")

    @onto.entity
    class DeliveryOrder(Entity):
        """配送运单"""
        order_id: str = field(primary_key=True, auto_generate=True, id_prefix="ORD", description="运单号")
        region: str = field(rls_tag=True, description="大区")
        client_code: Ref[PartnerClient] = field(description="委托医药客户")
        freight_fee: Decimal = field(description="协议运费(元)")
        proof_file: AttachmentRef | None = field(default=None, description="合规附件")

    @onto.invariant(code="FEE_POS", description="协议运费必须大于 0")
    def fee_pos(tx: TxContext) -> bool:
        return all(o.freight_fee > Decimal("0") for o in tx.query(DeliveryOrder))

    @onto.action(roles=("Dispatcher",))
    def register_client(tx: TxContext, client_code: str, region: str, name: str) -> str:
        tx.add(PartnerClient(client_code=client_code, region=region, name=name))
        return client_code

    @onto.action(roles=("Dispatcher",))
    def create_order(
        tx: TxContext,
        region: str,
        client_code: Ref[PartnerClient],
        freight_fee: Decimal,
        order_id: str = "",
        proof_file: AttachmentRef | None = None,
    ) -> str:
        oid = order_id.strip() or tx.generate_id(DeliveryOrder)
        tx.add(
            DeliveryOrder(
                order_id=oid,
                region=region,
                client_code=client_code,
                freight_fee=freight_fee,
                proof_file=proof_file,
            )
        )
        return oid

    @onto.role
    class Dispatcher(Role):
        allowed_actions: ClassVar[tuple[str, ...]] = ("register_client", "create_order")

    rt = OntologyRuntime(onto, db_url=f"sqlite:///{tmp_path / 'fk_batch.sqlite3'}")
    try:
        east = Actor(actor_id="u:e1", role="Dispatcher", rls_tags={"region": "EAST"})
        rt.execute(east, "register_client", client_code="CLI-01", region="EAST", name="上海康宁医药")

        # 1. Template download skips locked RLS 'region' & AttachmentRef 'proof_file', uses Entity Chinese headers
        tpl = build_import_template_csv(rt, east, "create_order")
        tpl_text = tpl["bytes"].decode("utf-8-sig")
        assert "委托医药客户" in tpl_text
        assert "协议运费(元)" in tpl_text
        assert "运单号" in tpl_text
        assert "合规附件" not in tpl_text
        assert "大区" not in tpl_text

        # 2. Multi-row import for SAME client_code with blank auto_id + exported Chinese header '委托医药客户'
        #    and display-labeled Ref cell '上海康宁医药 (CLI-01)'
        good_csv = (
            "运单号,委托医药客户,协议运费(元)\r\n"
            ",CLI-01,1200.50\r\n"
            ",上海康宁医药 (CLI-01),880.00\r\n"
        ).encode("utf-8-sig")
        dry = run_batch_import(rt, east, "create_order", filename="orders.csv", raw_bytes=good_csv, dry_run=True)
        assert dry["total"] == 2 and dry["succeeded"] == 2 and dry["failed"] == 0, dry
        committed = run_batch_import(rt, east, "create_order", filename="orders.csv", raw_bytes=good_csv, dry_run=False, atomic=True)
        assert committed["committed"] is True and committed["succeeded"] == 2, committed
        ids = [r["params"]["order_id"] for r in committed["rows"]]
        assert ids == ["ORD-001", "ORD-002"], ids

        # 3. Missing required column & invalid numeric value -> pure Chinese errors (ZERO Pydantic English/URL!)
        bad_csv = (
            "运单号,委托医药客户,协议运费(元)\r\n"
            ",,500.00\r\n"
            ",CLI-01,not_a_number\r\n"
        ).encode("utf-8-sig")
        bad_rep = run_batch_import(rt, east, "create_order", filename="bad.csv", raw_bytes=bad_csv, dry_run=True)
        assert bad_rep["failed"] == 2
        e0 = bad_rep["rows"][0]["error_message"]
        e1 = bad_rep["rows"][1]["error_message"]
        assert "委托医药客户" in e0 and "缺少必填项" in e0
        assert "协议运费(元)" in e1 and "数值格式无效" in e1
        for err_txt in (e0, e1):
            assert "pydantic" not in err_txt.lower()
            assert "validation error" not in err_txt.lower()
            assert "http" not in err_txt.lower()
    finally:
        rt.close()
