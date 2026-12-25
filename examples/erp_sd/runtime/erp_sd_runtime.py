"""企业销售分销、信用控制与发货开票（ERP SD）运行态装配（PSM 身体）。

严守 AI-FDE 架构红线：
1. 零领域层入侵：所有外部 WMS 出入库流水、电子发票税控单据、总账分录与防重幂等账本仅落盘至独立
   ``adapters.sqlite3``，绝不污染大脑库。
2. 零事务内 IO / 零轮询：WMS 拣配/发货/退货、税务蓝红发票与总账四时点过账均通过 Post-Commit 发件箱
   幂等落账；信控/总监审批终端与审计终端经 ``AgentAdapter`` 人工收件箱承接并配 Post-Commit 回执中继。
3. 波普尔双世界同态对账：导出 ``build_reconciliation_probe(rt)`` 独立回读 ``adapters.sqlite3``
   外部仓储、税控与总账合计数及物理写足迹 ``ΔS_ext``，与大脑台账做逐项守恒比对。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Mapping

from examples.erp_sd.domain import erp_sd_domain as dom
from openontology import Actor
from openontology.runtime import (
    AgentAdapter,
    AgentRequest,
    AgentResult,
    CallableSnapshotProbe,
    OntologyRuntime,
    RuntimeGateway,
    ServiceAdapter,
)

_ZERO = Decimal("0.00")
_TWO_DP = Decimal("0.01")
_SALES_ORG_RLS = {"sales_org": dom.DEFAULT_SALES_ORG}


def _q2(val: Any) -> Decimal:
    return Decimal(str(val or "0")).quantize(_TWO_DP, rounding=ROUND_HALF_UP)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# =====================================================================
# 1. 独立外部系统存储（模拟 WMS 仓储账本 / 税务电票平台账本 / 总账成本凭证库）
# =====================================================================
class ErpSdExternalLedgerStore:
    """持久化在独立 ``adapters.sqlite3`` 中的外部 WMS、税控发票与总账成本幂等账本。"""

    EXPECTED_TABLES: tuple[str, ...] = (
        "wms_pick_orders",
        "wms_goods_issues",
        "wms_return_receipts",
        "tax_blue_invoices",
        "tax_red_credit_memos",
        "gl_journal_entries",
    )

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with closing(self._connect()) as conn, conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS wms_pick_orders (
                    delivery_id TEXT PRIMARY KEY,
                    order_id TEXT NOT NULL,
                    sku_code TEXT NOT NULL,
                    planned_qty INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS wms_goods_issues (
                    idem_key TEXT PRIMARY KEY,
                    pgi_id TEXT NOT NULL UNIQUE,
                    delivery_id TEXT NOT NULL,
                    sku_code TEXT NOT NULL,
                    issued_qty INTEGER NOT NULL,
                    cogs_amount TEXT NOT NULL,
                    posted_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS wms_return_receipts (
                    idem_key TEXT PRIMARY KEY,
                    return_id TEXT NOT NULL UNIQUE,
                    delivery_id TEXT NOT NULL,
                    sku_code TEXT NOT NULL,
                    qualified_qty INTEGER NOT NULL,
                    scrap_qty INTEGER NOT NULL,
                    posted_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS tax_blue_invoices (
                    idem_key TEXT PRIMARY KEY,
                    invoice_id TEXT NOT NULL UNIQUE,
                    delivery_id TEXT NOT NULL,
                    customer_id TEXT NOT NULL,
                    qty INTEGER NOT NULL,
                    net_amount TEXT NOT NULL,
                    tax_amount TEXT NOT NULL,
                    gross_amount TEXT NOT NULL,
                    tax_serial TEXT NOT NULL,
                    issued_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS tax_red_credit_memos (
                    idem_key TEXT PRIMARY KEY,
                    credit_memo_id TEXT NOT NULL UNIQUE,
                    invoice_id TEXT NOT NULL,
                    customer_id TEXT NOT NULL,
                    qty INTEGER NOT NULL,
                    amount TEXT NOT NULL,
                    red_confirm_no TEXT NOT NULL,
                    issued_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS gl_journal_entries (
                    idem_key TEXT PRIMARY KEY,
                    entry_id TEXT NOT NULL,
                    entry_type TEXT NOT NULL,
                    customer_id TEXT NOT NULL,
                    debit_amount TEXT NOT NULL,
                    cogs_amount TEXT NOT NULL,
                    meta_json TEXT NOT NULL,
                    posted_at TEXT NOT NULL
                );
                """
            )

    # ---- WMS 仓储执行服务 ----
    def dispatch_pick(
        self,
        *,
        delivery_id: str,
        order_id: str,
        sku_code: str,
        planned_qty: int,
    ) -> dict[str, Any]:
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT status FROM wms_pick_orders WHERE delivery_id = ?",
                (delivery_id,),
            ).fetchone()
            if existing is not None:
                return {
                    "wms_task_no": f"WMS-PK-{delivery_id}",
                    "status": existing["status"],
                    "idempotent_hit": True,
                }
            conn.execute(
                """
                INSERT INTO wms_pick_orders (delivery_id, order_id, sku_code, planned_qty, status, updated_at)
                VALUES (?, ?, ?, ?, 'DISPATCHED', ?)
                """,
                (delivery_id, order_id, sku_code, int(planned_qty), now),
            )
        return {"wms_task_no": f"WMS-PK-{delivery_id}", "status": "DISPATCHED", "idempotent_hit": False}

    def post_goods_issue(
        self,
        *,
        pgi_id: str,
        delivery_id: str,
        sku_code: str,
        issued_qty: int,
        cogs_amount: Decimal,
        idem_key: str,
    ) -> dict[str, Any]:
        eff_key = idem_key or f"wms-pgi-{pgi_id}"
        cogs = _q2(cogs_amount)
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT pgi_id FROM wms_goods_issues WHERE idem_key = ?",
                (eff_key,),
            ).fetchone()
            if existing is not None:
                return {"wms_issue_no": f"WMS-GI-{pgi_id}", "status": "ISSUED", "idempotent_hit": True}
            conn.execute(
                """
                INSERT INTO wms_goods_issues (idem_key, pgi_id, delivery_id, sku_code, issued_qty, cogs_amount, posted_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (eff_key, pgi_id, delivery_id, sku_code, int(issued_qty), f"{cogs:.2f}", now),
            )
            conn.execute(
                "UPDATE wms_pick_orders SET status = 'ISSUED', updated_at = ? WHERE delivery_id = ?",
                (now, delivery_id),
            )
        return {"wms_issue_no": f"WMS-GI-{pgi_id}", "status": "ISSUED", "idempotent_hit": False}

    def restock_return(
        self,
        *,
        return_id: str,
        delivery_id: str,
        sku_code: str,
        qualified_qty: int,
        scrap_qty: int,
        idem_key: str,
    ) -> dict[str, Any]:
        eff_key = idem_key or f"wms-ret-{return_id}"
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT return_id FROM wms_return_receipts WHERE idem_key = ?",
                (eff_key,),
            ).fetchone()
            if existing is not None:
                return {"wms_return_no": f"WMS-RT-{return_id}", "status": "RESTOCKED", "idempotent_hit": True}
            conn.execute(
                """
                INSERT INTO wms_return_receipts (
                    idem_key, return_id, delivery_id, sku_code, qualified_qty, scrap_qty, posted_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (eff_key, return_id, delivery_id, sku_code, int(qualified_qty), int(scrap_qty), now),
            )
        return {"wms_return_no": f"WMS-RT-{return_id}", "status": "RESTOCKED", "idempotent_hit": False}

    # ---- 税务电子发票平台 ----
    def issue_blue_invoice(
        self,
        *,
        invoice_id: str,
        delivery_id: str,
        customer_id: str,
        qty: int,
        net_amount: Decimal,
        tax_amount: Decimal,
        gross_amount: Decimal,
        idem_key: str,
    ) -> dict[str, Any]:
        eff_key = idem_key or f"tax-inv-{invoice_id}"
        net = _q2(net_amount)
        tax = _q2(tax_amount)
        gross = _q2(gross_amount)
        serial = f"FP-BLUE-{invoice_id}"
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT tax_serial FROM tax_blue_invoices WHERE idem_key = ?",
                (eff_key,),
            ).fetchone()
            if existing is not None:
                return {"tax_serial": existing["tax_serial"], "status": "ISSUED", "idempotent_hit": True}
            conn.execute(
                """
                INSERT INTO tax_blue_invoices (
                    idem_key, invoice_id, delivery_id, customer_id, qty,
                    net_amount, tax_amount, gross_amount, tax_serial, issued_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (eff_key, invoice_id, delivery_id, customer_id, int(qty), f"{net:.2f}", f"{tax:.2f}", f"{gross:.2f}", serial, now),
            )
        return {"tax_serial": serial, "status": "ISSUED", "idempotent_hit": False}

    def issue_red_credit_memo(
        self,
        *,
        credit_memo_id: str,
        invoice_id: str,
        customer_id: str,
        qty: int,
        amount: Decimal,
        idem_key: str,
    ) -> dict[str, Any]:
        eff_key = idem_key or f"tax-cm-{credit_memo_id}"
        amt = _q2(amount)
        confirm_no = f"HZ-RED-{credit_memo_id}"
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT red_confirm_no FROM tax_red_credit_memos WHERE idem_key = ?",
                (eff_key,),
            ).fetchone()
            if existing is not None:
                return {"red_confirm_no": existing["red_confirm_no"], "status": "ISSUED", "idempotent_hit": True}
            conn.execute(
                """
                INSERT INTO tax_red_credit_memos (
                    idem_key, credit_memo_id, invoice_id, customer_id, qty, amount, red_confirm_no, issued_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (eff_key, credit_memo_id, invoice_id, customer_id, int(qty), f"{amt:.2f}", confirm_no, now),
            )
        return {"red_confirm_no": confirm_no, "status": "ISSUED", "idempotent_hit": False}

    # ---- 总账与成本过账服务 ----
    def _insert_gl(
        self,
        *,
        idem_key: str,
        entry_id: str,
        entry_type: str,
        customer_id: str,
        debit_amount: Decimal,
        cogs_amount: Decimal,
        meta: dict[str, Any],
    ) -> dict[str, Any]:
        deb = _q2(debit_amount)
        cogs = _q2(cogs_amount)
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT entry_id FROM gl_journal_entries WHERE idem_key = ?",
                (idem_key,),
            ).fetchone()
            if existing is not None:
                return {"gl_batch_no": f"GL-{entry_id}", "entry_type": entry_type, "idempotent_hit": True}
            conn.execute(
                """
                INSERT INTO gl_journal_entries (
                    idem_key, entry_id, entry_type, customer_id, debit_amount, cogs_amount, meta_json, posted_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    idem_key,
                    entry_id,
                    entry_type,
                    customer_id,
                    f"{deb:.2f}",
                    f"{cogs:.2f}",
                    json.dumps(meta, ensure_ascii=False, sort_keys=True, default=str),
                    now,
                ),
            )
        return {"gl_batch_no": f"GL-{entry_id}", "entry_type": entry_type, "idempotent_hit": False}

    def post_cogs_unbilled(
        self,
        *,
        pgi_id: str,
        customer_id: str,
        cogs_amount: Decimal,
        unbilled_revenue: Decimal,
        idem_key: str,
    ) -> dict[str, Any]:
        return self._insert_gl(
            idem_key=idem_key or f"gl-pgi-{pgi_id}",
            entry_id=pgi_id,
            entry_type="PGI_COGS",
            customer_id=customer_id,
            debit_amount=unbilled_revenue,
            cogs_amount=cogs_amount,
            meta={"pgi_id": pgi_id},
        )

    def post_revenue_receivable(
        self,
        *,
        invoice_id: str,
        customer_id: str,
        net_revenue: Decimal,
        output_tax: Decimal,
        gross_amount: Decimal,
        idem_key: str,
    ) -> dict[str, Any]:
        return self._insert_gl(
            idem_key=idem_key or f"gl-inv-{invoice_id}",
            entry_id=invoice_id,
            entry_type="BLUE_INVOICE",
            customer_id=customer_id,
            debit_amount=gross_amount,
            cogs_amount=_ZERO,
            meta={"net_revenue": str(_q2(net_revenue)), "output_tax": str(_q2(output_tax))},
        )

    def post_cash_clearing(
        self,
        *,
        clearing_id: str,
        receipt_no: str,
        customer_id: str,
        amount: Decimal,
        is_reversal: bool,
        idem_key: str,
    ) -> dict[str, Any]:
        return self._insert_gl(
            idem_key=idem_key or f"gl-clr-{clearing_id}",
            entry_id=clearing_id,
            entry_type="CASH_REVERSAL" if is_reversal else "CASH_CLEARING",
            customer_id=customer_id,
            debit_amount=amount,
            cogs_amount=_ZERO,
            meta={"receipt_no": receipt_no, "is_reversal": bool(is_reversal)},
        )

    def post_credit_memo(
        self,
        *,
        credit_memo_id: str,
        invoice_id: str,
        customer_id: str,
        amount: Decimal,
        ar_offset_amount: Decimal,
        refund_payable_amount: Decimal,
        cogs_reversal: Decimal,
        idem_key: str,
    ) -> dict[str, Any]:
        return self._insert_gl(
            idem_key=idem_key or f"gl-cm-{credit_memo_id}",
            entry_id=credit_memo_id,
            entry_type="RED_CREDIT_MEMO",
            customer_id=customer_id,
            debit_amount=amount,
            cogs_amount=cogs_reversal,
            meta={
                "invoice_id": invoice_id,
                "ar_offset_amount": f"{_q2(ar_offset_amount):.2f}",
                "refund_payable_amount": f"{_q2(refund_payable_amount):.2f}",
            },
        )

    def post_customer_refund(
        self,
        *,
        credit_memo_id: str,
        customer_id: str,
        refund_voucher_no: str,
        refund_amount: Decimal,
        idem_key: str,
    ) -> dict[str, Any]:
        return self._insert_gl(
            idem_key=idem_key or f"gl-rf-{credit_memo_id}-{refund_voucher_no}",
            entry_id=f"{credit_memo_id}-{refund_voucher_no}",
            entry_type="CUSTOMER_REFUND",
            customer_id=customer_id,
            debit_amount=refund_amount,
            cogs_amount=_ZERO,
            meta={"credit_memo_id": credit_memo_id, "refund_voucher_no": refund_voucher_no},
        )

    def post_pre_invoice_return(
        self,
        *,
        return_id: str,
        pgi_id: str,
        customer_id: str,
        unbilled_reversal: Decimal,
        cogs_reversal: Decimal,
        idem_key: str,
    ) -> dict[str, Any]:
        return self._insert_gl(
            idem_key=idem_key or f"gl-preret-{return_id}",
            entry_id=return_id,
            entry_type="PRE_INVOICE_RETURN",
            customer_id=customer_id,
            debit_amount=unbilled_reversal,
            cogs_amount=cogs_reversal,
            meta={"pgi_id": pgi_id},
        )

    def query_customer_cogs_summary(self, *, customer_id: str) -> dict[str, Any]:
        cid = str(customer_id or "").strip()
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT entry_type, cogs_amount FROM gl_journal_entries WHERE customer_id = ?",
                (cid,),
            ).fetchall()
        gross_cogs = _ZERO
        cm_rev = _ZERO
        pre_rev = _ZERO
        for r in rows:
            et = r["entry_type"]
            c = _q2(r["cogs_amount"])
            if et == "PGI_COGS":
                gross_cogs = _q2(gross_cogs + c)
            elif et == "RED_CREDIT_MEMO":
                cm_rev = _q2(cm_rev + c)
            elif et == "PRE_INVOICE_RETURN":
                pre_rev = _q2(pre_rev + c)
        net_cogs = _q2(gross_cogs - cm_rev - pre_rev)
        return {
            "客户编号": cid,
            "累计发货结转成本（元）": f"{gross_cogs:.2f}",
            "累计红字贷项回冲成本（元）": f"{cm_rev:.2f}",
            "累计未开票退货回冲成本（元）": f"{pre_rev:.2f}",
            "净主营业务成本（元）": f"{net_cogs:.2f}",
        }

    # ---- 双世界对账聚合与物理表指纹快照 ----
    def aggregate_snapshot(self) -> dict[str, Any]:
        with closing(self._connect()) as conn:
            gi_rows = conn.execute("SELECT issued_qty FROM wms_goods_issues").fetchall()
            ret_rows = conn.execute("SELECT qualified_qty FROM wms_return_receipts").fetchall()
            inv_rows = conn.execute("SELECT gross_amount FROM tax_blue_invoices").fetchall()
            cm_rows = conn.execute("SELECT amount FROM tax_red_credit_memos").fetchall()
            gl_rows = conn.execute("SELECT entry_type, debit_amount, cogs_amount, meta_json FROM gl_journal_entries").fetchall()

        wms_issued_qty = sum(int(r["issued_qty"]) for r in gi_rows)
        wms_ret_qual = sum(int(r["qualified_qty"]) for r in ret_rows)
        tax_blue_total = _q2(sum((Decimal(r["gross_amount"]) for r in inv_rows), _ZERO))
        tax_red_total = _q2(sum((Decimal(r["amount"]) for r in cm_rows), _ZERO))

        gl_pgi_unbilled = _ZERO
        gl_inv_billed = _ZERO
        gl_cash_cleared = _ZERO
        gl_cash_reversed = _ZERO
        gl_red_ar_offset = _ZERO
        gl_red_refund_payable = _ZERO
        gl_refund_paid = _ZERO
        gl_pre_ret_unbilled = _ZERO
        gl_cogs_net = _ZERO

        for r in gl_rows:
            et = r["entry_type"]
            deb = Decimal(r["debit_amount"])
            cogs = Decimal(r["cogs_amount"])
            if et == "PGI_COGS":
                gl_pgi_unbilled = _q2(gl_pgi_unbilled + deb)
                gl_cogs_net = _q2(gl_cogs_net + cogs)
            elif et == "BLUE_INVOICE":
                gl_inv_billed = _q2(gl_inv_billed + deb)
            elif et == "CASH_CLEARING":
                gl_cash_cleared = _q2(gl_cash_cleared + deb)
            elif et == "CASH_REVERSAL":
                gl_cash_reversed = _q2(gl_cash_reversed + deb)
            elif et == "RED_CREDIT_MEMO":
                meta = json.loads(r["meta_json"] or "{}")
                ar_off = _q2(meta["ar_offset_amount"]) if "ar_offset_amount" in meta else deb
                rf_pay = _q2(meta["refund_payable_amount"]) if "refund_payable_amount" in meta else _ZERO
                gl_red_ar_offset = _q2(gl_red_ar_offset + ar_off)
                gl_red_refund_payable = _q2(gl_red_refund_payable + rf_pay)
                gl_cogs_net = _q2(gl_cogs_net - cogs)
            elif et == "CUSTOMER_REFUND":
                gl_refund_paid = _q2(gl_refund_paid + deb)
            elif et == "PRE_INVOICE_RETURN":
                gl_pre_ret_unbilled = _q2(gl_pre_ret_unbilled + deb)
                gl_cogs_net = _q2(gl_cogs_net - cogs)

        gl_unbilled_net = _q2(gl_pgi_unbilled - gl_inv_billed - gl_pre_ret_unbilled)
        gl_billed_net = _q2(gl_inv_billed - gl_cash_cleared + gl_cash_reversed - gl_red_ar_offset)
        gl_refund_payable_net = _q2(gl_red_refund_payable - gl_refund_paid)

        return {
            "wms_pgi_count": len(gi_rows),
            "wms_issued_qty_total": wms_issued_qty,
            "wms_return_qualified_total": wms_ret_qual,
            "tax_blue_invoice_count": len(inv_rows),
            "tax_blue_invoice_total": f"{tax_blue_total:.2f}",
            "tax_red_credit_total": f"{tax_red_total:.2f}",
            "gl_cogs_net_total": f"{gl_cogs_net:.2f}",
            "gl_unbilled_exposure_total": f"{gl_unbilled_net:.2f}",
            "gl_billed_exposure_total": f"{gl_billed_net:.2f}",
            "gl_refund_payable_total": f"{gl_refund_payable_net:.2f}",
        }

    def physical_tables_snapshot(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        with closing(self._connect()) as conn:
            tables = [
                r["name"]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
                ).fetchall()
            ]
            for tbl in tables:
                rows = [dict(r) for r in conn.execute(f'SELECT * FROM "{tbl}"').fetchall()]
                digest = hashlib.sha256(
                    json.dumps(rows, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
                ).hexdigest()
                out[tbl] = {"row_count": len(rows), "digest": digest}
        return out


# =====================================================================
# 2. 波普尔双世界同态对账探针（大脑台账 vs 独立 WMS/税控/总账库 + ΔS_ext）
# =====================================================================
def build_reconciliation_probe(runtime: OntologyRuntime) -> CallableSnapshotProbe:
    """独立回读外部 WMS/税控/总账数据库，与大脑销售分销台账执行波普尔双世界同态对账。"""
    store: ErpSdExternalLedgerStore = getattr(runtime, "_ext_ledger_store")

    def _snapshot_m0() -> dict[str, Any]:
        return {"__aggregates__": store.aggregate_snapshot()}

    def _brain_aggregates(rt: OntologyRuntime) -> dict[str, Any]:
        admin_sdk = rt.osdk(Actor(actor_id="__reconcile__", role="admin", unmasked=True))
        pgis = admin_sdk.objects(dom.SdPgiVoucher).limit(5000).all()
        returns = admin_sdk.objects(dom.SdReturnOrder).limit(5000).all()
        invoices = admin_sdk.objects(dom.SdInvoice).limit(5000).all()
        credit_memos = admin_sdk.objects(dom.SdCreditMemo).limit(5000).all()
        customers = admin_sdk.objects(dom.SdCustomer).limit(5000).all()

        active_invoices = [
            inv for inv in invoices if inv.status in ("ISSUED", "PARTIAL_CREDITED", "PARTIAL_CLEARED", "CLEARED", "CLOSED")
        ]
        wms_issued_qty = sum(int(p.issued_qty) for p in pgis)
        wms_ret_qual = sum(int(r.qualified_qty) for r in returns if r.status in ("INSPECTED", "CREDITED"))
        tax_blue_total = _q2(sum((_q2(i.gross_amount) for i in active_invoices), _ZERO))
        tax_red_total = _q2(sum((_q2(cm.credit_amount) for cm in credit_memos), _ZERO))

        cogs_gross = _q2(sum((dom._unpack_cogs_secret(p.cogs_secret_envelope) for p in pgis), _ZERO))
        cogs_cm_rev = _q2(sum((dom._unpack_cogs_secret(cm.cogs_reversal_secret_envelope) for cm in credit_memos), _ZERO))
        cogs_pre_rev = _q2(sum((dom._unpack_cogs_secret(r.pre_invoice_cogs_secret_envelope) for r in returns), _ZERO))
        cogs_net = _q2(cogs_gross - cogs_cm_rev - cogs_pre_rev)

        unbilled_total = _q2(sum((_q2(c.unbilled_exposure) for c in customers), _ZERO))
        billed_total = _q2(sum((_q2(c.billed_exposure) for c in customers), _ZERO))
        refund_payable_total = _q2(sum((_q2(c.refund_payable_balance) for c in customers), _ZERO))

        return {
            "wms_pgi_count": len(pgis),
            "wms_issued_qty_total": wms_issued_qty,
            "wms_return_qualified_total": wms_ret_qual,
            "tax_blue_invoice_count": len(active_invoices),
            "tax_blue_invoice_total": f"{tax_blue_total:.2f}",
            "tax_red_credit_total": f"{tax_red_total:.2f}",
            "gl_cogs_net_total": f"{cogs_net:.2f}",
            "gl_unbilled_exposure_total": f"{unbilled_total:.2f}",
            "gl_billed_exposure_total": f"{billed_total:.2f}",
            "gl_refund_payable_total": f"{refund_payable_total:.2f}",
        }

    return CallableSnapshotProbe(
        snapshot_m0_fn=_snapshot_m0,
        brain_aggregates_fn=_brain_aggregates,
        physical_snapshot_fn=store.physical_tables_snapshot,
        expected_tables=ErpSdExternalLedgerStore.EXPECTED_TABLES,
    )


# =====================================================================
# 3. 外部客户零信任通知适配器、默认中文人员名录与公开查询网关
# =====================================================================
def _customer_counterparty_handler(req: AgentRequest) -> AgentResult:
    """零信任外部客户终端通知回执（严禁触碰任何内部本体状态）。"""
    return AgentResult(
        status="COMPLETED",
        summary=f"外部客户通知终端已签收：{req.summary}",
        payload={"acknowledged": True, "operation": req.operation},
    )


def register_default_actors(runtime: OntologyRuntime) -> None:
    """预置 ERP SD 全部内部岗位与外部审批/审计终端中文人员名录（带销售组织行级隔离标签）。"""
    admin = Actor(actor_id="system:bootstrap", role="admin")
    roster = [
        ("林晓梅", "human:steward_lin", "SdStewardRole", "role", _SALES_ORG_RLS),
        ("张敏", "human:sales_zhang", "SdSalesRepRole", "role", _SALES_ORG_RLS),
        ("赵鑫", "human:fulfill_zhao", "SdFulfillmentRole", "role", _SALES_ORG_RLS),
        ("何慧", "human:billing_he", "SdBillingClerkRole", "role", _SALES_ORG_RLS),
        ("陈立", "human:cash_chen", "SdCashApplierRole", "role", _SALES_ORG_RLS),
        ("周岚", "human:compliance_zhou", "SdComplianceRole", "role", _SALES_ORG_RLS),
        ("李涛", "organ:credit_li", "CreditApprovalTerminal", "organ", _SALES_ORG_RLS),
        ("王建国", "organ:director_wang", "CreditApprovalTerminal", "organ", _SALES_ORG_RLS),
        ("邱敏", "organ:auditor_qiu", "AuditTerminal", "organ", _SALES_ORG_RLS),
        ("孙明远", "organ:auditor_sun", "AuditTerminal", "organ", _SALES_ORG_RLS),
    ]
    for display_name, actor_id, target_name, target_kind, rls_tags in roster:
        if runtime.actors.get(actor_id) is None:
            runtime.actors.register(
                display_name=display_name,
                actor_id=actor_id,
                target_name=target_name,
                target_kind=target_kind,
                rls_tags=dict(rls_tags),
                by_actor=admin,
            )


def build_gateway(runtime: OntologyRuntime) -> RuntimeGateway:
    """构造面向外部客户采购与财务联系人的受控公开查询网关（严禁提权至 admin 或脱敏解除）。"""

    def _resolve_actor(ctx: Mapping[str, Any] | None) -> Actor:
        cid = str((ctx or {}).get("client_id") or "external:customer_portal_01").strip() or "external:customer_portal_01"
        return Actor(actor_id=cid, role="__public__", rls_tags={}, unmasked=False)

    return RuntimeGateway(runtime, resolve_actor=_resolve_actor)


# =====================================================================
# 4. 统一运行态装配工厂（零参离线隔离 / 持久化参数透传）
# =====================================================================
def build_runtime(
    brain_db_url: str = "sqlite:///:memory:",
    *,
    db_url: str | None = None,
    adapter_state_dir: str | Path | None = None,
    autonomous_roles: bool = False,
) -> OntologyRuntime:
    """装配 ERP SD 完整企业运行态（兼容零参调用及工作台持久化目录透传）。"""
    resolved_db = db_url or brain_db_url
    if adapter_state_dir is not None:
        state_path = Path(adapter_state_dir) / "adapters.sqlite3"
    elif resolved_db.startswith("sqlite:///") and ":memory:" not in resolved_db:
        state_path = Path(resolved_db.removeprefix("sqlite:///")).parent / "adapters.sqlite3"
    else:
        state_path = Path(tempfile.mkdtemp(prefix="oo_erp_sd_ext_")) / "adapters.sqlite3"

    store = ErpSdExternalLedgerStore(state_path)
    rt = OntologyRuntime(dom.erp_sd, db_url=resolved_db, auto_dispatch=True)
    setattr(rt, "_ext_ledger_store", store)

    # 1) 绑定全部 6 个内部岗位（默认人工工作台模式）
    internal_roles = (
        dom.SdStewardRole,
        dom.SdSalesRepRole,
        dom.SdFulfillmentRole,
        dom.SdBillingClerkRole,
        dom.SdCashApplierRole,
        dom.SdComplianceRole,
    )
    for role_cls in internal_roles:
        if autonomous_roles:
            rt.bind_role(role_cls)
        else:
            rt.bind_human_role(role_cls)

    # 2) 绑定全部 3 个外部确定性系统适配器（事务提交后发件箱幂等落账至独立 adapters.sqlite3）
    rt.bind(
        dom.WmsFulfillmentApi,
        ServiceAdapter(
            {
                "dispatch_pick": store.dispatch_pick,
                "post_goods_issue": store.post_goods_issue,
                "restock_return": store.restock_return,
            }
        ),
    )
    rt.bind(
        dom.TaxInvoiceApi,
        ServiceAdapter(
            {
                "issue_blue_invoice": store.issue_blue_invoice,
                "issue_red_credit_memo": store.issue_red_credit_memo,
            }
        ),
    )
    rt.bind(
        dom.GeneralLedgerApi,
        ServiceAdapter(
            {
                "post_cogs_unbilled": store.post_cogs_unbilled,
                "post_revenue_receivable": store.post_revenue_receivable,
                "post_cash_clearing": store.post_cash_clearing,
                "post_credit_memo": store.post_credit_memo,
                "post_customer_refund": store.post_customer_refund,
                "post_pre_invoice_return": store.post_pre_invoice_return,
                "query_customer_cogs_summary": store.query_customer_cogs_summary,
            }
        ),
    )

    # 3) 绑定全部 3 个外部协作者终端（两处人工收件箱卡片 + 一处零信任对手方）
    rt.bind(
        dom.CreditApprovalTerminal,
        AgentAdapter(handler=None, channel="a2a/credit-approval-terminal"),
    )
    rt.bind(
        dom.AuditTerminal,
        AgentAdapter(handler=None, channel="a2a/audit-terminal"),
    )
    rt.bind(
        dom.CustomerNoticeTerminal,
        AgentAdapter(handler=_customer_counterparty_handler, channel="a2a/customer-counterparty"),
    )

    # 4) Post-Commit 回执中继：外部审批终端与内控稽核终端办结待办后，自动经合规岗位核销生效
    def _relay_external_receipts(event: Any) -> None:
        act = str(getattr(event, "action", ""))
        if not (act.endswith(".complete") or act.endswith(".reject")):
            return
        comp_sdk = rt.osdk(Actor(actor_id="system:approval-relay", role="SdComplianceRole", rls_tags=_SALES_ORG_RLS))
        for diff in getattr(event, "diff", ()):
            if diff.after.get("status") not in ("COMPLETED", "REJECTED"):
                continue
            if diff.entity_type == "SdOrderApprovalWorkItem":
                comp_sdk.services.invoke(
                    dom.SdSalesService,
                    "apply_approval_receipt",
                    item_id=diff.entity_id,
                )
            elif diff.entity_type == "SdControlAlertWorkItem":
                comp_sdk.services.invoke(
                    dom.SdSalesService,
                    "acknowledge_control_alert_receipt",
                    item_id=diff.entity_id,
                )

    rt.on_commit(_relay_external_receipts)

    # 5) 预置中文操作人员名录
    register_default_actors(rt)
    return rt
