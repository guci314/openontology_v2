"""企业物料管理、采购与三单校验（ERP MM）运行态装配（PSM 身体）。

严守 AI-FDE 架构红线：
1. 零领域层入侵：外部财务凭证号、WMS 流水号、银行支付流水与幂等日志仅落盘至独立
   ``adapters.sqlite3``，绝不污染大脑库。
2. 零事务内 IO / 零轮询：财务总账 GR/IR 暂估与清减、WMS 分仓库存变动及银企直连付款
   均经 Post-Commit 发件箱异步落账；采购总监特批终端与内控审计监管终端通过
   ``AgentAdapter(handler=None)`` 承接人工签批，并在回执办结后经 Post-Commit 中继自动核销。
3. 波普尔双世界同态对账：导出 ``build_reconciliation_probe(rt)`` 独立回读 ``adapters.sqlite3``
   与大脑 ``MmGrIrLedger`` / ``MmWarehouseStock`` / ``MmInvoiceVerification`` / ``MmPayableLedger``
   执行全量金额、数量守恒比对及物理写足迹 ``ΔS_ext`` 校验。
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

from sqlalchemy import event as sa_event, select

from examples.erp_mm.domain import erp_mm_domain as dom
from openontology import Actor, InvariantError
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
_ORG_RLS = {"org_code": dom.DEFAULT_ORG_CODE}


def _q2(val: Any) -> Decimal:
    return Decimal(str(val or "0")).quantize(_TWO_DP, rounding=ROUND_HALF_UP)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# =====================================================================
# 1. 独立外部系统存储（财务总账 GR/IR & AP / WMS 实物库存 / 银企直连支付）
# =====================================================================
class ErpExternalLedgerStore:
    """持久化在独立 ``adapters.sqlite3`` 中的外部财务总账、WMS 仓储与银企直连账本。"""

    EXPECTED_TABLES: tuple[str, ...] = (
        "gl_gr_ir_accounts",
        "gl_journal_txns",
        "gl_payable_vouchers",
        "wms_warehouse_stocks",
        "wms_movement_txns",
        "bank_payment_orders",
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
                CREATE TABLE IF NOT EXISTS gl_gr_ir_accounts (
                    po_id TEXT PRIMARY KEY,
                    supplier_id TEXT NOT NULL,
                    accrued_amount TEXT NOT NULL,
                    reversed_amount TEXT NOT NULL,
                    cleared_amount TEXT NOT NULL,
                    open_balance TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS gl_journal_txns (
                    idem_key TEXT PRIMARY KEY,
                    po_id TEXT NOT NULL,
                    ref_doc_id TEXT NOT NULL,
                    op_type TEXT NOT NULL,
                    amount TEXT NOT NULL,
                    voucher_no TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS gl_payable_vouchers (
                    invoice_id TEXT PRIMARY KEY,
                    po_id TEXT NOT NULL,
                    supplier_id TEXT NOT NULL,
                    gr_ir_cleared_amount TEXT NOT NULL,
                    ppv_amount TEXT NOT NULL,
                    payable_amount TEXT NOT NULL,
                    voucher_no TEXT NOT NULL,
                    posted_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS wms_warehouse_stocks (
                    warehouse_code TEXT NOT NULL,
                    material_code TEXT NOT NULL,
                    on_hand_qty INTEGER NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (warehouse_code, material_code)
                );
                CREATE TABLE IF NOT EXISTS wms_movement_txns (
                    idem_key TEXT PRIMARY KEY,
                    movement_id TEXT NOT NULL,
                    op_type TEXT NOT NULL,
                    warehouse_code TEXT NOT NULL,
                    to_warehouse TEXT NOT NULL,
                    material_code TEXT NOT NULL,
                    qty INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS bank_payment_orders (
                    idem_key TEXT PRIMARY KEY,
                    payable_id TEXT NOT NULL,
                    supplier_id TEXT NOT NULL,
                    amount TEXT NOT NULL,
                    bank_serial TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    # ---------- FinanceGlApi 幂等落账 ----------
    def post_gr_accrual(
        self,
        *,
        gr_id: str,
        po_id: str,
        supplier_id: str,
        amount: Decimal,
        idem_key: str,
    ) -> dict[str, Any]:
        amt = _q2(amount)
        eff_key = idem_key or f"gl-gr-{gr_id}"
        voucher_no = f"GL-GR-{gr_id}"
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT voucher_no FROM gl_journal_txns WHERE idem_key = ?", (eff_key,)
            ).fetchone()
            if existing is not None:
                return {"voucher_no": existing["voucher_no"], "idempotent_hit": True, "status": "POSTED"}
            row = conn.execute(
                "SELECT accrued_amount, reversed_amount, cleared_amount FROM gl_gr_ir_accounts WHERE po_id = ?",
                (po_id,),
            ).fetchone()
            if row is None:
                accrued = amt
                reversed_amt = _ZERO
                cleared_amt = _ZERO
            else:
                accrued = _q2(Decimal(row["accrued_amount"]) + amt)
                reversed_amt = _q2(row["reversed_amount"])
                cleared_amt = _q2(row["cleared_amount"])
            open_bal = _q2(accrued - reversed_amt - cleared_amt)
            conn.execute(
                """
                INSERT OR REPLACE INTO gl_gr_ir_accounts (
                    po_id, supplier_id, accrued_amount, reversed_amount, cleared_amount, open_balance, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    po_id,
                    supplier_id,
                    f"{accrued:.2f}",
                    f"{reversed_amt:.2f}",
                    f"{cleared_amt:.2f}",
                    f"{open_bal:.2f}",
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO gl_journal_txns (idem_key, po_id, ref_doc_id, op_type, amount, voucher_no, created_at)
                VALUES (?, ?, ?, 'GR_ACCRUAL', ?, ?, ?)
                """,
                (eff_key, po_id, gr_id, f"{amt:.2f}", voucher_no, now),
            )
        return {"voucher_no": voucher_no, "idempotent_hit": False, "status": "POSTED"}

    def reverse_gr_accrual(
        self,
        *,
        return_id: str,
        po_id: str,
        supplier_id: str,
        amount: Decimal,
        idem_key: str,
    ) -> dict[str, Any]:
        amt = _q2(amount)
        eff_key = idem_key or f"gl-ret-{return_id}"
        voucher_no = f"GL-RET-{return_id}"
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT voucher_no FROM gl_journal_txns WHERE idem_key = ?", (eff_key,)
            ).fetchone()
            if existing is not None:
                return {"voucher_no": existing["voucher_no"], "idempotent_hit": True, "status": "POSTED"}
            row = conn.execute(
                "SELECT accrued_amount, reversed_amount, cleared_amount FROM gl_gr_ir_accounts WHERE po_id = ?",
                (po_id,),
            ).fetchone()
            if row is None:
                accrued = amt
                reversed_amt = amt
                cleared_amt = _ZERO
            else:
                accrued = _q2(row["accrued_amount"])
                reversed_amt = _q2(Decimal(row["reversed_amount"]) + amt)
                cleared_amt = _q2(row["cleared_amount"])
            open_bal = _q2(accrued - reversed_amt - cleared_amt)
            conn.execute(
                """
                INSERT OR REPLACE INTO gl_gr_ir_accounts (
                    po_id, supplier_id, accrued_amount, reversed_amount, cleared_amount, open_balance, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    po_id,
                    supplier_id,
                    f"{accrued:.2f}",
                    f"{reversed_amt:.2f}",
                    f"{cleared_amt:.2f}",
                    f"{open_bal:.2f}",
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO gl_journal_txns (idem_key, po_id, ref_doc_id, op_type, amount, voucher_no, created_at)
                VALUES (?, ?, ?, 'GR_RETURN_REVERSAL', ?, ?, ?)
                """,
                (eff_key, po_id, return_id, f"{amt:.2f}", voucher_no, now),
            )
        return {"voucher_no": voucher_no, "idempotent_hit": False, "status": "POSTED"}

    def post_invoice_clearing(
        self,
        *,
        invoice_id: str,
        po_id: str,
        supplier_id: str,
        gr_ir_cleared_amount: Decimal,
        ppv_amount: Decimal,
        payable_amount: Decimal,
        idem_key: str,
    ) -> dict[str, Any]:
        clr = _q2(gr_ir_cleared_amount)
        ppv = _q2(ppv_amount)
        pay = _q2(payable_amount)
        eff_key = idem_key or f"gl-iv-{invoice_id}"
        voucher_no = f"GL-IV-{invoice_id}"
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT voucher_no FROM gl_journal_txns WHERE idem_key = ?", (eff_key,)
            ).fetchone()
            if existing is not None:
                return {"voucher_no": existing["voucher_no"], "idempotent_hit": True, "status": "POSTED"}
            row = conn.execute(
                "SELECT accrued_amount, reversed_amount, cleared_amount FROM gl_gr_ir_accounts WHERE po_id = ?",
                (po_id,),
            ).fetchone()
            if row is None:
                accrued = clr
                reversed_amt = _ZERO
                cleared_amt = clr
            else:
                accrued = _q2(row["accrued_amount"])
                reversed_amt = _q2(row["reversed_amount"])
                cleared_amt = _q2(Decimal(row["cleared_amount"]) + clr)
            open_bal = _q2(accrued - reversed_amt - cleared_amt)
            conn.execute(
                """
                INSERT OR REPLACE INTO gl_gr_ir_accounts (
                    po_id, supplier_id, accrued_amount, reversed_amount, cleared_amount, open_balance, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    po_id,
                    supplier_id,
                    f"{accrued:.2f}",
                    f"{reversed_amt:.2f}",
                    f"{cleared_amt:.2f}",
                    f"{open_bal:.2f}",
                    now,
                ),
            )
            conn.execute(
                """
                INSERT OR REPLACE INTO gl_payable_vouchers (
                    invoice_id, po_id, supplier_id, gr_ir_cleared_amount, ppv_amount, payable_amount, voucher_no, posted_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (invoice_id, po_id, supplier_id, f"{clr:.2f}", f"{ppv:.2f}", f"{pay:.2f}", voucher_no, now),
            )
            conn.execute(
                """
                INSERT INTO gl_journal_txns (idem_key, po_id, ref_doc_id, op_type, amount, voucher_no, created_at)
                VALUES (?, ?, ?, 'INVOICE_CLEARING', ?, ?, ?)
                """,
                (eff_key, po_id, invoice_id, f"{pay:.2f}", voucher_no, now),
            )
        return {"voucher_no": voucher_no, "idempotent_hit": False, "status": "POSTED"}

    # ---------- WmsWarehouseApi 幂等落账 ----------
    def record_receipt(
        self,
        *,
        movement_id: str,
        warehouse_code: str,
        material_code: str,
        qty: int,
        idem_key: str,
    ) -> dict[str, Any]:
        eff_key = idem_key or f"wms-gr-{movement_id}"
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT movement_id FROM wms_movement_txns WHERE idem_key = ?", (eff_key,)
            ).fetchone()
            if existing is not None:
                return {"wms_doc_no": f"WMS-{movement_id}", "idempotent_hit": True, "status": "SYNCED"}
            row = conn.execute(
                "SELECT on_hand_qty FROM wms_warehouse_stocks WHERE warehouse_code = ? AND material_code = ?",
                (warehouse_code, material_code),
            ).fetchone()
            new_qty = int(row["on_hand_qty"]) + int(qty) if row is not None else int(qty)
            conn.execute(
                """
                INSERT OR REPLACE INTO wms_warehouse_stocks (warehouse_code, material_code, on_hand_qty, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (warehouse_code, material_code, new_qty, now),
            )
            conn.execute(
                """
                INSERT INTO wms_movement_txns (
                    idem_key, movement_id, op_type, warehouse_code, to_warehouse, material_code, qty, created_at
                ) VALUES (?, ?, 'RECEIPT', ?, '', ?, ?, ?)
                """,
                (eff_key, movement_id, warehouse_code, material_code, int(qty), now),
            )
        return {"wms_doc_no": f"WMS-{movement_id}", "on_hand_qty": new_qty, "idempotent_hit": False, "status": "SYNCED"}

    def record_return(
        self,
        *,
        movement_id: str,
        warehouse_code: str,
        material_code: str,
        qty: int,
        idem_key: str,
    ) -> dict[str, Any]:
        eff_key = idem_key or f"wms-ret-{movement_id}"
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT movement_id FROM wms_movement_txns WHERE idem_key = ?", (eff_key,)
            ).fetchone()
            if existing is not None:
                return {"wms_doc_no": f"WMS-{movement_id}", "idempotent_hit": True, "status": "SYNCED"}
            row = conn.execute(
                "SELECT on_hand_qty FROM wms_warehouse_stocks WHERE warehouse_code = ? AND material_code = ?",
                (warehouse_code, material_code),
            ).fetchone()
            cur_qty = int(row["on_hand_qty"]) if row is not None else int(qty)
            new_qty = cur_qty - int(qty)
            conn.execute(
                """
                INSERT OR REPLACE INTO wms_warehouse_stocks (warehouse_code, material_code, on_hand_qty, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (warehouse_code, material_code, new_qty, now),
            )
            conn.execute(
                """
                INSERT INTO wms_movement_txns (
                    idem_key, movement_id, op_type, warehouse_code, to_warehouse, material_code, qty, created_at
                ) VALUES (?, ?, 'RETURN', ?, '', ?, ?, ?)
                """,
                (eff_key, movement_id, warehouse_code, material_code, int(qty), now),
            )
        return {"wms_doc_no": f"WMS-{movement_id}", "on_hand_qty": new_qty, "idempotent_hit": False, "status": "SYNCED"}

    def record_transfer(
        self,
        *,
        movement_id: str,
        from_warehouse: str,
        to_warehouse: str,
        material_code: str,
        qty: int,
        idem_key: str,
    ) -> dict[str, Any]:
        eff_key = idem_key or f"wms-{movement_id}"
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT movement_id FROM wms_movement_txns WHERE idem_key = ?", (eff_key,)
            ).fetchone()
            if existing is not None:
                return {"wms_doc_no": f"WMS-{movement_id}", "idempotent_hit": True, "status": "SYNCED"}
            src_row = conn.execute(
                "SELECT on_hand_qty FROM wms_warehouse_stocks WHERE warehouse_code = ? AND material_code = ?",
                (from_warehouse, material_code),
            ).fetchone()
            dst_row = conn.execute(
                "SELECT on_hand_qty FROM wms_warehouse_stocks WHERE warehouse_code = ? AND material_code = ?",
                (to_warehouse, material_code),
            ).fetchone()
            src_new = (int(src_row["on_hand_qty"]) if src_row is not None else int(qty)) - int(qty)
            dst_new = (int(dst_row["on_hand_qty"]) if dst_row is not None else 0) + int(qty)
            conn.execute(
                """
                INSERT OR REPLACE INTO wms_warehouse_stocks (warehouse_code, material_code, on_hand_qty, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (from_warehouse, material_code, src_new, now),
            )
            conn.execute(
                """
                INSERT OR REPLACE INTO wms_warehouse_stocks (warehouse_code, material_code, on_hand_qty, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (to_warehouse, material_code, dst_new, now),
            )
            conn.execute(
                """
                INSERT INTO wms_movement_txns (
                    idem_key, movement_id, op_type, warehouse_code, to_warehouse, material_code, qty, created_at
                ) VALUES (?, ?, 'TRANSFER', ?, ?, ?, ?, ?)
                """,
                (eff_key, movement_id, from_warehouse, to_warehouse, material_code, int(qty), now),
            )
        return {
            "wms_doc_no": f"WMS-{movement_id}",
            "from_on_hand_qty": src_new,
            "to_on_hand_qty": dst_new,
            "idempotent_hit": False,
            "status": "SYNCED",
        }

    # ---------- PaymentGatewayApi 幂等落账 ----------
    def submit_payment(
        self,
        *,
        payable_id: str,
        supplier_id: str,
        amount: Decimal,
        idem_key: str,
    ) -> dict[str, Any]:
        amt = _q2(amount)
        eff_key = idem_key or f"pay-{payable_id}"
        bank_serial = f"BNK-{eff_key}"
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT bank_serial FROM bank_payment_orders WHERE idem_key = ?", (eff_key,)
            ).fetchone()
            if existing is not None:
                return {"bank_serial": existing["bank_serial"], "idempotent_hit": True, "status": "PAID"}
            conn.execute(
                """
                INSERT INTO bank_payment_orders (idem_key, payable_id, supplier_id, amount, bank_serial, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (eff_key, payable_id, supplier_id, f"{amt:.2f}", bank_serial, now),
            )
        return {"bank_serial": bank_serial, "idempotent_hit": False, "status": "PAID"}

    # ---------- 双世界总账快照与物理表指纹 ----------
    def aggregate_snapshot(self) -> dict[str, Any]:
        with closing(self._connect()) as conn:
            grir_rows = conn.execute(
                "SELECT accrued_amount, reversed_amount, cleared_amount, open_balance FROM gl_gr_ir_accounts"
            ).fetchall()
            ap_rows = conn.execute(
                "SELECT ppv_amount, payable_amount FROM gl_payable_vouchers"
            ).fetchall()
            pay_rows = conn.execute("SELECT amount FROM bank_payment_orders").fetchall()
            wms_rows = conn.execute("SELECT on_hand_qty FROM wms_warehouse_stocks").fetchall()

        accrued_total = _q2(sum((Decimal(r["accrued_amount"]) for r in grir_rows), _ZERO))
        reversed_total = _q2(sum((Decimal(r["reversed_amount"]) for r in grir_rows), _ZERO))
        cleared_total = _q2(sum((Decimal(r["cleared_amount"]) for r in grir_rows), _ZERO))
        open_total = _q2(sum((Decimal(r["open_balance"]) for r in grir_rows), _ZERO))
        ppv_total = _q2(sum((Decimal(r["ppv_amount"]) for r in ap_rows), _ZERO))
        payable_total = _q2(sum((Decimal(r["payable_amount"]) for r in ap_rows), _ZERO))
        paid_total = _q2(sum((Decimal(r["amount"]) for r in pay_rows), _ZERO))
        wms_qty_total = sum(int(r["on_hand_qty"]) for r in wms_rows)

        return {
            "gl_gr_ir_accrued_total": f"{accrued_total:.2f}",
            "gl_gr_ir_reversed_total": f"{reversed_total:.2f}",
            "gl_gr_ir_cleared_total": f"{cleared_total:.2f}",
            "gl_gr_ir_open_balance": f"{open_total:.2f}",
            "gl_ppv_total": f"{ppv_total:.2f}",
            "gl_payable_voucher_count": len(ap_rows),
            "gl_payable_total": f"{payable_total:.2f}",
            "bank_paid_total": f"{paid_total:.2f}",
            "wms_stock_qty_total": wms_qty_total,
            "wms_active_bin_count": len(wms_rows),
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
# 2. 波普尔双世界同态对账探针（大脑账套 vs 独立 GL/WMS/银行库 + ΔS_ext）
# =====================================================================
def build_reconciliation_probe(runtime: OntologyRuntime) -> CallableSnapshotProbe:
    """独立回读外部总账/WMS/银企库并与大脑台账执行双世界同态对账与物理写足迹校验。"""
    store: ErpExternalLedgerStore = getattr(runtime, "_erp_ext_store")

    def _snapshot_m0() -> dict[str, Any]:
        return {"__aggregates__": store.aggregate_snapshot()}

    def _brain_aggregates(rt: OntologyRuntime) -> dict[str, Any]:
        admin_sdk = rt.osdk(Actor(actor_id="__reconcile__", role="admin", unmasked=True))
        grirs = admin_sdk.objects(dom.MmGrIrLedger).limit(5000).all()
        invoices = admin_sdk.objects(dom.MmInvoiceVerification).limit(5000).all()
        payables = admin_sdk.objects(dom.MmPayableLedger).limit(5000).all()
        stocks = admin_sdk.objects(dom.MmWarehouseStock).limit(5000).all()

        accrued_total = _q2(sum((_q2(g.accrued_amount) for g in grirs), _ZERO))
        reversed_total = _q2(sum((_q2(g.reversed_amount) for g in grirs), _ZERO))
        cleared_total = _q2(sum((_q2(g.cleared_amount) for g in grirs), _ZERO))
        open_total = _q2(sum((_q2(g.open_balance) for g in grirs), _ZERO))
        ppv_total = _q2(sum((_q2(i.ppv_amount) for i in invoices if i.status == "POSTED"), _ZERO))
        payable_total = _q2(sum((_q2(p.payable_amount) for p in payables), _ZERO))
        paid_total = _q2(sum((_q2(p.paid_amount) for p in payables), _ZERO))
        wms_qty_total = sum(int(s.on_hand_qty) for s in stocks)

        return {
            "gl_gr_ir_accrued_total": f"{accrued_total:.2f}",
            "gl_gr_ir_reversed_total": f"{reversed_total:.2f}",
            "gl_gr_ir_cleared_total": f"{cleared_total:.2f}",
            "gl_gr_ir_open_balance": f"{open_total:.2f}",
            "gl_ppv_total": f"{ppv_total:.2f}",
            "gl_payable_voucher_count": len(payables),
            "gl_payable_total": f"{payable_total:.2f}",
            "bank_paid_total": f"{paid_total:.2f}",
            "wms_stock_qty_total": wms_qty_total,
            "wms_active_bin_count": len(stocks),
        }

    return CallableSnapshotProbe(
        snapshot_m0_fn=_snapshot_m0,
        brain_aggregates_fn=_brain_aggregates,
        physical_snapshot_fn=store.physical_tables_snapshot,
        expected_tables=ErpExternalLedgerStore.EXPECTED_TABLES,
    )


# =====================================================================
# 3. 外部供应商零信任对手方处理器与默认中文人员名录
# =====================================================================
def _supplier_counterparty_handler(req: AgentRequest) -> AgentResult:
    """零信任外部供应商终端通知回执（严禁触碰任何内部核心账套）。"""
    return AgentResult(
        status="COMPLETED",
        summary=f"外部供应商协同终端已接收通知：{req.summary}",
        payload={"acknowledged": True, "operation": req.operation},
    )


def register_default_actors(runtime: OntologyRuntime) -> None:
    """预置 ERP MM 各内部岗位与外部审批/审计终端中文人员名录（含组织行级隔离标签）。"""
    admin = Actor(actor_id="system:bootstrap", role="admin")
    roster = [
        ("陈明", "human:buyer_chen", "MmBuyerRole", "role", _ORG_RLS),
        ("王芳", "human:manager_wang", "MmProcurementManagerRole", "role", _ORG_RLS),
        ("赵刚", "human:warehouse_zhao", "MmWarehouseRole", "role", _ORG_RLS),
        ("李敏", "human:ap_li", "MmApAccountantRole", "role", _ORG_RLS),
        ("孙洁", "human:compliance_sun", "MmComplianceRole", "role", _ORG_RLS),
        ("周志远", "organ:director_zhou", "DirectorApprovalTerminal", "organ", _ORG_RLS),
        ("林海峰", "organ:director_lin", "DirectorApprovalTerminal", "organ", _ORG_RLS),
        ("许建国", "organ:auditor_xu", "AuditSupervisionTerminal", "organ", _ORG_RLS),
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
    """构造面向外部供应商的受控只读公开查询网关（严禁提权至 admin 或解除脱敏）。"""

    def _resolve_actor(ctx: Mapping[str, Any] | None) -> Actor:
        cid = str((ctx or {}).get("client_id") or "external:supplier_visitor").strip() or "external:supplier_visitor"
        return Actor(actor_id=cid, role="__public__", rls_tags={}, unmasked=False)

    return RuntimeGateway(runtime, resolve_actor=_resolve_actor)


# =====================================================================
# 4. 统一运行态装配工厂（兼容零参离线隔离与持久化工作台目录透传）
# =====================================================================
def build_runtime(
    brain_db_url: str = "sqlite:///:memory:",
    *,
    db_url: str | None = None,
    adapter_state_dir: str | Path | None = None,
    autonomous_roles: bool = False,
) -> OntologyRuntime:
    """装配 ERP MM 完整企业运行态（兼容零参调用及工作台持久化目录透传）。"""
    resolved_db = db_url or brain_db_url
    if adapter_state_dir is not None:
        state_path = Path(adapter_state_dir) / "adapters.sqlite3"
    elif resolved_db.startswith("sqlite:///") and ":memory:" not in resolved_db:
        state_path = Path(resolved_db.removeprefix("sqlite:///")).parent / "adapters.sqlite3"
    else:
        state_path = Path(tempfile.mkdtemp(prefix="oo_erp_mm_ext_")) / "adapters.sqlite3"

    store = ErpExternalLedgerStore(state_path)
    rt = OntologyRuntime(dom.erp_mm, db_url=resolved_db, auto_dispatch=True)
    setattr(rt, "_erp_ext_store", store)

    # 1) 绑定 5 个内部岗位（4 个一线经办 + 1 个独立二道防线合规岗）
    internal_roles = (
        dom.MmBuyerRole,
        dom.MmProcurementManagerRole,
        dom.MmWarehouseRole,
        dom.MmApAccountantRole,
        dom.MmComplianceRole,
    )
    for role_cls in internal_roles:
        if autonomous_roles:
            rt.bind_role(role_cls)
        else:
            rt.bind_human_role(role_cls)

    # 2) 绑定 3 个外部确定性系统适配器（事务提交后发件箱幂等落账至 adapters.sqlite3）
    rt.bind(
        dom.FinanceGlApi,
        ServiceAdapter(
            {
                "post_gr_accrual": store.post_gr_accrual,
                "reverse_gr_accrual": store.reverse_gr_accrual,
                "post_invoice_clearing": store.post_invoice_clearing,
            }
        ),
    )
    rt.bind(
        dom.WmsWarehouseApi,
        ServiceAdapter(
            {
                "record_receipt": store.record_receipt,
                "record_return": store.record_return,
                "record_transfer": store.record_transfer,
            }
        ),
    )
    rt.bind(
        dom.PaymentGatewayApi,
        ServiceAdapter({"submit_payment": store.submit_payment}),
    )

    # 3) 绑定 3 个外部协作者终端（两处人工收件箱卡片 + 一处零信任供应商对手方）
    rt.bind(
        dom.DirectorApprovalTerminal,
        AgentAdapter(handler=None, channel="a2a/director-approval-terminal"),
    )
    rt.bind(
        dom.AuditSupervisionTerminal,
        AgentAdapter(handler=None, channel="a2a/audit-supervision-terminal"),
    )
    rt.bind(
        dom.SupplierPortalTerminal,
        AgentAdapter(handler=_supplier_counterparty_handler, channel="a2a/supplier-portal-counterparty"),
    )

    # 4) 事务内总监特批白名单强校验（防越界派发给审计监管员或非采购总监终端人员导致工单黑洞死锁）
    def _guard_director_workitem_assignee(session: Any, _flush_context: Any, _instances: Any) -> None:
        conn = session.connection()
        has_registered_directors: bool | None = None
        for obj in list(session.new) + list(session.dirty):
            if not isinstance(obj, dom.MmDirectorApprovalWorkItem):
                continue
            assignee = str(getattr(obj, "assignee_actor_id", "") or "").strip()
            if not assignee:
                continue
            if has_registered_directors is None:
                has_registered_directors = (
                    conn.execute(
                        select(rt._actors_tbl.c.actor_id)
                        .where(rt._actors_tbl.c.target_name == "DirectorApprovalTerminal")
                        .limit(1)
                    ).first()
                    is not None
                )
            if not has_registered_directors:
                continue
            row = conn.execute(
                select(rt._actors_tbl.c.target_name, rt._actors_tbl.c.status)
                .where(rt._actors_tbl.c.actor_id == assignee)
            ).mappings().first()
            if row is None or str(row["target_name"]) != "DirectorApprovalTerminal" or str(row["status"]) != "active":
                raise InvariantError(
                    f"指定特批人「{assignee}」不在「采购总监特批终端」在职名单中，严禁跨终端派发特批工单",
                    code="INVALID_DIRECTOR_ASSIGNEE",
                )

    sa_event.listen(rt._session_factory, "before_flush", _guard_director_workitem_assignee)

    # 5) Post-Commit 回执中继：采购总监在审批终端办结特批工单后，自动经二道防线合规岗核销放行/驳回
    def _relay_director_approval(event: Any) -> None:
        act = str(getattr(event, "action", ""))
        if not (act.endswith(".complete") or act.endswith(".reject")):
            return
        comp_sdk = rt.osdk(
            Actor(actor_id="system:director-approval-relay", role="MmComplianceRole", rls_tags=_ORG_RLS)
        )
        for diff in getattr(event, "diff", ()):
            if diff.entity_type == "MmDirectorApprovalWorkItem" and diff.after.get("status") in (
                "COMPLETED",
                "REJECTED",
            ):
                if not diff.after.get("applied"):
                    comp_sdk.services.invoke(
                        dom.MmProcurementService,
                        "apply_director_approval_receipt",
                        item_id=diff.entity_id,
                    )

    rt.on_commit(_relay_director_approval)

    # 5) 预置中文人员名录
    register_default_actors(rt)
    return rt
