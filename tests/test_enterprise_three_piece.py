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

def build_runtime(db_url: str = "sqlite:///:memory:", **_kw) -> OntologyRuntime:
    rt = OntologyRuntime(onto, db_url=db_url, auto_dispatch=False)
    rt.bind_human_role(FinanceClerk)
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
