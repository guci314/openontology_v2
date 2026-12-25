"""企业生产计划、多层 BOM 与质量管理（ERP PP/QM）运行态装配（PSM 身体）。

严守 AI-FDE 架构红线：
1. 零领域层入侵：外部 WMS 领料/入库/报废隔离账本、LIMS 实验室委托台账与总账标准成本/红字冲销凭证库
   全部持久化于独立 ``adapters.sqlite3``，绝不污染纯领域大脑库。
2. 零事务内 IO / 零轮询：WMS、LIMS 与总账过账均经 Post-Commit 事务发件箱幂等落账；
   独立质检官与外部实验室报告签署人经实名隔离 ``AgentAdapter`` 人工收件箱承接并配置 Post-Commit 回执中继。
3. 波普尔双世界同态对账：导出 ``build_reconciliation_probe(rt)`` 独立回读 ``adapters.sqlite3``
   外部总账与物理写足迹 ``ΔS_ext``，与大脑领料、成品入库、报废隔离、实验室委托与成本结算台账逐项守恒比对。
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

from examples.erp_pp_qm.domain import erp_pp_qm_domain as dom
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
_PLANT_RLS = {"plant_code": dom.DEFAULT_PLANT_CODE}


def _q2(val: Any) -> Decimal:
    return Decimal(str(val or "0")).quantize(_TWO_DP, rounding=ROUND_HALF_UP)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# =====================================================================
# 1. 独立外部系统存储（WMS 仓储库 / LIMS 实验室委托库 / 总账成本凭证库）
# =====================================================================
class PpQmExternalLedgerStore:
    """持久化在独立 ``adapters.sqlite3`` 中的外部 WMS、LIMS 与总账幂等账本。"""

    EXPECTED_TABLES: tuple[str, ...] = (
        "wms_material_issues",
        "wms_finished_receipts",
        "wms_scrap_quarantines",
        "lims_lab_orders",
        "gl_cost_vouchers",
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
                CREATE TABLE IF NOT EXISTS wms_material_issues (
                    idem_key TEXT PRIMARY KEY,
                    issue_id TEXT NOT NULL UNIQUE,
                    order_id TEXT NOT NULL,
                    material_code TEXT NOT NULL,
                    qty TEXT NOT NULL,
                    material_cost TEXT NOT NULL,
                    posted_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS wms_finished_receipts (
                    idem_key TEXT PRIMARY KEY,
                    receipt_id TEXT NOT NULL UNIQUE,
                    order_id TEXT NOT NULL,
                    lot_id TEXT NOT NULL,
                    material_code TEXT NOT NULL,
                    batch_no TEXT NOT NULL,
                    qty TEXT NOT NULL,
                    standard_cost TEXT NOT NULL,
                    receipt_type TEXT NOT NULL,
                    restriction_note TEXT NOT NULL,
                    posted_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS wms_scrap_quarantines (
                    idem_key TEXT PRIMARY KEY,
                    scrap_id TEXT NOT NULL UNIQUE,
                    order_id TEXT NOT NULL,
                    lot_id TEXT NOT NULL,
                    material_code TEXT NOT NULL,
                    batch_no TEXT NOT NULL,
                    scrap_qty TEXT NOT NULL,
                    scrap_loss TEXT NOT NULL,
                    quarantine_zone TEXT NOT NULL,
                    posted_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS lims_lab_orders (
                    lab_order_id TEXT PRIMARY KEY,
                    idem_key TEXT NOT NULL UNIQUE,
                    lot_id TEXT NOT NULL,
                    batch_no TEXT NOT NULL,
                    material_code TEXT NOT NULL,
                    lab_name TEXT NOT NULL,
                    test_items TEXT NOT NULL,
                    resend_count INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL,
                    cancel_reason TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS gl_cost_vouchers (
                    idem_key TEXT PRIMARY KEY,
                    voucher_id TEXT NOT NULL UNIQUE,
                    voucher_type TEXT NOT NULL,
                    orig_settlement_id TEXT NOT NULL DEFAULT '',
                    order_id TEXT NOT NULL,
                    accounting_period TEXT NOT NULL,
                    input_total_cost TEXT NOT NULL,
                    finished_std_cost TEXT NOT NULL,
                    scrap_loss TEXT NOT NULL,
                    total_variance TEXT NOT NULL,
                    reversal_amount TEXT NOT NULL,
                    status TEXT NOT NULL,
                    meta_json TEXT NOT NULL,
                    posted_at TEXT NOT NULL
                );
                """
            )

    # ---- WMS 仓储执行适配器 ----
    def issue_material(
        self,
        *,
        issue_id: str,
        order_id: str,
        material_code: str,
        qty: Decimal,
        material_cost: Decimal,
        idem_key: str,
    ) -> dict[str, Any]:
        eff_key = idem_key or f"wms-mi-{issue_id}"
        q = _q2(qty)
        cost = _q2(material_cost)
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT issue_id FROM wms_material_issues WHERE idem_key = ?", (eff_key,)
            ).fetchone()
            if existing is not None:
                return {"wms_issue_no": f"WMS-MI-{issue_id}", "status": "ISSUED", "idempotent_hit": True}
            conn.execute(
                """
                INSERT INTO wms_material_issues (idem_key, issue_id, order_id, material_code, qty, material_cost, posted_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (eff_key, issue_id, order_id, material_code, f"{q:.2f}", f"{cost:.2f}", now),
            )
        return {"wms_issue_no": f"WMS-MI-{issue_id}", "status": "ISSUED", "idempotent_hit": False}

    def receive_finished_goods(
        self,
        *,
        receipt_id: str,
        order_id: str,
        lot_id: str,
        material_code: str,
        batch_no: str,
        qty: Decimal,
        standard_cost: Decimal,
        receipt_type: str,
        restriction_note: str,
        idem_key: str,
    ) -> dict[str, Any]:
        eff_key = idem_key or f"wms-fgr-{receipt_id}"
        q = _q2(qty)
        sc = _q2(standard_cost)
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT receipt_id FROM wms_finished_receipts WHERE idem_key = ?", (eff_key,)
            ).fetchone()
            if existing is not None:
                return {"wms_receipt_no": f"WMS-FGR-{receipt_id}", "status": "RECEIVED", "idempotent_hit": True}
            conn.execute(
                """
                INSERT INTO wms_finished_receipts (
                    idem_key, receipt_id, order_id, lot_id, material_code, batch_no,
                    qty, standard_cost, receipt_type, restriction_note, posted_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    eff_key,
                    receipt_id,
                    order_id,
                    lot_id,
                    material_code,
                    batch_no,
                    f"{q:.2f}",
                    f"{sc:.2f}",
                    receipt_type,
                    restriction_note or "",
                    now,
                ),
            )
        return {"wms_receipt_no": f"WMS-FGR-{receipt_id}", "status": "RECEIVED", "idempotent_hit": False}

    def quarantine_scrap(
        self,
        *,
        scrap_id: str,
        order_id: str,
        lot_id: str,
        material_code: str,
        batch_no: str,
        scrap_qty: Decimal,
        scrap_loss: Decimal,
        quarantine_zone: str,
        idem_key: str,
    ) -> dict[str, Any]:
        eff_key = idem_key or f"wms-scr-{scrap_id}"
        sq = _q2(scrap_qty)
        sl = _q2(scrap_loss)
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT scrap_id FROM wms_scrap_quarantines WHERE idem_key = ?", (eff_key,)
            ).fetchone()
            if existing is not None:
                return {"wms_quarantine_no": f"WMS-SCR-{scrap_id}", "status": "QUARANTINED", "idempotent_hit": True}
            conn.execute(
                """
                INSERT INTO wms_scrap_quarantines (
                    idem_key, scrap_id, order_id, lot_id, material_code, batch_no,
                    scrap_qty, scrap_loss, quarantine_zone, posted_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (eff_key, scrap_id, order_id, lot_id, material_code, batch_no, f"{sq:.2f}", f"{sl:.2f}", quarantine_zone, now),
            )
        return {"wms_quarantine_no": f"WMS-SCR-{scrap_id}", "status": "QUARANTINED", "idempotent_hit": False}

    # ---- LIMS 外部实验室适配器 ----
    def submit_lab_order(
        self,
        *,
        lab_order_id: str,
        lot_id: str,
        batch_no: str,
        material_code: str,
        lab_name: str,
        test_items: str,
        idem_key: str,
    ) -> dict[str, Any]:
        eff_key = idem_key or f"lims-{lab_order_id}"
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT lab_order_id, resend_count, status FROM lims_lab_orders WHERE lab_order_id = ? OR idem_key = ?",
                (lab_order_id, eff_key),
            ).fetchone()
            if existing is not None:
                new_cnt = int(existing["resend_count"]) + 1
                conn.execute(
                    "UPDATE lims_lab_orders SET resend_count = ?, updated_at = ? WHERE lab_order_id = ?",
                    (new_cnt, now, existing["lab_order_id"]),
                )
                return {
                    "lims_ticket_no": f"LIMS-{existing['lab_order_id']}",
                    "status": existing["status"],
                    "resend_count": new_cnt,
                    "idempotent_hit": True,
                }
            conn.execute(
                """
                INSERT INTO lims_lab_orders (
                    lab_order_id, idem_key, lot_id, batch_no, material_code,
                    lab_name, test_items, resend_count, status, cancel_reason, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, 'DISPATCHED', '', ?)
                """,
                (lab_order_id, eff_key, lot_id, batch_no, material_code, lab_name, test_items, now),
            )
        return {"lims_ticket_no": f"LIMS-{lab_order_id}", "status": "DISPATCHED", "resend_count": 0, "idempotent_hit": False}

    def cancel_lab_order(
        self,
        *,
        lab_order_id: str,
        lot_id: str,
        reason: str,
        idem_key: str,
    ) -> dict[str, Any]:
        eff_key = idem_key or f"lims-cancel-{lab_order_id}"
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT lab_order_id, status FROM lims_lab_orders WHERE lab_order_id = ?", (lab_order_id,)
            ).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO lims_lab_orders (
                        lab_order_id, idem_key, lot_id, batch_no, material_code,
                        lab_name, test_items, resend_count, status, cancel_reason, updated_at
                    ) VALUES (?, ?, ?, '', '', 'UNKNOWN', '', 0, 'CANCELLED', ?, ?)
                    """,
                    (lab_order_id, eff_key, lot_id, reason or "", now),
                )
                return {"lims_ticket_no": f"LIMS-{lab_order_id}", "status": "CANCELLED", "idempotent_hit": False}
            if existing["status"] == "CANCELLED":
                return {"lims_ticket_no": f"LIMS-{lab_order_id}", "status": "CANCELLED", "idempotent_hit": True}
            conn.execute(
                "UPDATE lims_lab_orders SET status = 'CANCELLED', cancel_reason = ?, updated_at = ? WHERE lab_order_id = ?",
                (reason or "", now, lab_order_id),
            )
        return {"lims_ticket_no": f"LIMS-{lab_order_id}", "status": "CANCELLED", "idempotent_hit": False}

    # ---- 总账会计过账适配器 ----
    def post_cost_settlement(
        self,
        *,
        settlement_id: str,
        order_id: str,
        accounting_period: str,
        material_cost: Decimal,
        labor_cost: Decimal,
        overhead_cost: Decimal,
        finished_std_cost: Decimal,
        scrap_loss: Decimal,
        total_variance: Decimal,
        idem_key: str,
    ) -> dict[str, Any]:
        eff_key = idem_key or f"gl-settle-{settlement_id}"
        mat_c = _q2(material_cost)
        lab_c = _q2(labor_cost)
        ovh_c = _q2(overhead_cost)
        input_total = _q2(mat_c + lab_c + ovh_c)
        fg_c = _q2(finished_std_cost)
        scr_c = _q2(scrap_loss)
        var_c = _q2(total_variance)
        now = _now_iso()
        meta = {
            "material_cost": f"{mat_c:.2f}",
            "labor_cost": f"{lab_c:.2f}",
            "overhead_cost": f"{ovh_c:.2f}",
        }
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT voucher_id FROM gl_cost_vouchers WHERE idem_key = ?", (eff_key,)
            ).fetchone()
            if existing is not None:
                return {"gl_doc_no": f"GL-{settlement_id}", "status": "POSTED", "idempotent_hit": True}
            conn.execute(
                """
                INSERT INTO gl_cost_vouchers (
                    idem_key, voucher_id, voucher_type, orig_settlement_id, order_id,
                    accounting_period, input_total_cost, finished_std_cost, scrap_loss,
                    total_variance, reversal_amount, status, meta_json, posted_at
                ) VALUES (?, ?, 'SETTLEMENT', '', ?, ?, ?, ?, ?, ?, '0.00', 'POSTED', ?, ?)
                """,
                (
                    eff_key,
                    settlement_id,
                    order_id,
                    accounting_period,
                    f"{input_total:.2f}",
                    f"{fg_c:.2f}",
                    f"{scr_c:.2f}",
                    f"{var_c:.2f}",
                    json.dumps(meta, ensure_ascii=False, sort_keys=True),
                    now,
                ),
            )
        return {"gl_doc_no": f"GL-{settlement_id}", "status": "POSTED", "idempotent_hit": False}

    def post_red_reversal(
        self,
        *,
        reversal_id: str,
        orig_settlement_id: str,
        order_id: str,
        accounting_period: str,
        reversal_amount: Decimal,
        reason: str,
        idem_key: str,
    ) -> dict[str, Any]:
        eff_key = idem_key or f"gl-rev-{reversal_id}"
        rev_amt = _q2(reversal_amount)
        now = _now_iso()
        meta = {"orig_settlement_id": orig_settlement_id, "reason": reason or ""}
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT voucher_id FROM gl_cost_vouchers WHERE idem_key = ?", (eff_key,)
            ).fetchone()
            if existing is not None:
                return {"gl_doc_no": f"GL-REV-{reversal_id}", "status": "POSTED", "idempotent_hit": True}
            conn.execute(
                "UPDATE gl_cost_vouchers SET status = 'REVERSED' WHERE voucher_id = ? AND voucher_type = 'SETTLEMENT'",
                (orig_settlement_id,),
            )
            conn.execute(
                """
                INSERT INTO gl_cost_vouchers (
                    idem_key, voucher_id, voucher_type, orig_settlement_id, order_id,
                    accounting_period, input_total_cost, finished_std_cost, scrap_loss,
                    total_variance, reversal_amount, status, meta_json, posted_at
                ) VALUES (?, ?, 'RED_REVERSAL', ?, ?, ?, '0.00', '0.00', '0.00', '0.00', ?, 'POSTED', ?, ?)
                """,
                (
                    eff_key,
                    reversal_id,
                    orig_settlement_id,
                    order_id,
                    accounting_period,
                    f"{rev_amt:.2f}",
                    json.dumps(meta, ensure_ascii=False, sort_keys=True),
                    now,
                ),
            )
        return {"gl_doc_no": f"GL-REV-{reversal_id}", "status": "POSTED", "idempotent_hit": False}

    # ---- 双世界对账聚合快照与 ΔS_ext 物理表指纹 ----
    def aggregate_snapshot(self) -> dict[str, Any]:
        with closing(self._connect()) as conn:
            mi_rows = conn.execute("SELECT material_cost FROM wms_material_issues").fetchall()
            fgr_rows = conn.execute("SELECT qty, standard_cost FROM wms_finished_receipts").fetchall()
            scr_rows = conn.execute("SELECT scrap_qty, scrap_loss FROM wms_scrap_quarantines").fetchall()
            lab_rows = conn.execute("SELECT status FROM lims_lab_orders").fetchall()
            gl_rows = conn.execute(
                "SELECT voucher_type, input_total_cost, reversal_amount, status FROM gl_cost_vouchers"
            ).fetchall()

        mi_cost_total = _q2(sum((Decimal(r["material_cost"]) for r in mi_rows), _ZERO))
        fgr_qty_total = _q2(sum((Decimal(r["qty"]) for r in fgr_rows), _ZERO))
        fgr_cost_total = _q2(sum((Decimal(r["standard_cost"]) for r in fgr_rows), _ZERO))
        scr_qty_total = _q2(sum((Decimal(r["scrap_qty"]) for r in scr_rows), _ZERO))
        scr_loss_total = _q2(sum((Decimal(r["scrap_loss"]) for r in scr_rows), _ZERO))
        lab_cancelled = sum(1 for r in lab_rows if r["status"] == "CANCELLED")
        gl_settle_rows = [r for r in gl_rows if r["voucher_type"] == "SETTLEMENT"]
        gl_rev_rows = [r for r in gl_rows if r["voucher_type"] == "RED_REVERSAL"]
        gl_active_input = _q2(
            sum((Decimal(r["input_total_cost"]) for r in gl_settle_rows if r["status"] == "POSTED"), _ZERO)
        )
        gl_rev_total = _q2(sum((Decimal(r["reversal_amount"]) for r in gl_rev_rows), _ZERO))

        return {
            "wms_material_issue_count": len(mi_rows),
            "wms_material_issue_cost_total": f"{mi_cost_total:.2f}",
            "wms_finished_receipt_count": len(fgr_rows),
            "wms_finished_receipt_qty_total": f"{fgr_qty_total:.2f}",
            "wms_finished_receipt_std_cost_total": f"{fgr_cost_total:.2f}",
            "wms_scrap_quarantine_count": len(scr_rows),
            "wms_scrap_qty_total": f"{scr_qty_total:.2f}",
            "wms_scrap_loss_total": f"{scr_loss_total:.2f}",
            "lims_lab_order_count": len(lab_rows),
            "lims_lab_order_cancelled_count": lab_cancelled,
            "gl_settlement_count": len(gl_settle_rows),
            "gl_reversal_count": len(gl_rev_rows),
            "gl_active_settlement_input_total": f"{gl_active_input:.2f}",
            "gl_reversal_amount_total": f"{gl_rev_total:.2f}",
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
# 2. 波普尔双世界同态对账探针（大脑台账 vs 独立 WMS/LIMS/总账库 + ΔS_ext）
# =====================================================================
def build_reconciliation_probe(runtime: OntologyRuntime) -> CallableSnapshotProbe:
    """独立回读外部 adapters.sqlite3 并与大脑台账执行双世界同态对账及物理写足迹校验。"""
    store: PpQmExternalLedgerStore = getattr(runtime, "_pp_qm_store")

    def _snapshot_m0() -> dict[str, Any]:
        return {"__aggregates__": store.aggregate_snapshot()}

    def _brain_aggregates(rt: OntologyRuntime) -> dict[str, Any]:
        admin_sdk = rt.osdk(Actor(actor_id="__reconcile__", role="admin", unmasked=True))
        issues = admin_sdk.objects(dom.PpMaterialIssue).limit(5000).all()
        receipts = admin_sdk.objects(dom.PpGoodsReceipt).limit(5000).all()
        scraps = admin_sdk.objects(dom.PpScrapLoss).limit(5000).all()
        lab_orders = admin_sdk.objects(dom.QmLabOrder).limit(5000).all()
        settlements = admin_sdk.objects(dom.PpCostSettlement).limit(5000).all()

        mi_cost_total = _q2(sum((_q2(x.material_cost) for x in issues), _ZERO))
        fgr_qty_total = _q2(sum((_q2(x.received_qty) for x in receipts), _ZERO))
        fgr_cost_total = _q2(sum((_q2(x.standard_cost_amount) for x in receipts), _ZERO))
        scr_qty_total = _q2(sum((_q2(x.scrap_qty) for x in scraps), _ZERO))
        scr_loss_total = _q2(sum((_q2(x.scrap_loss_amount) for x in scraps), _ZERO))
        lab_cancelled = sum(1 for x in lab_orders if x.status == "LAB_CANCELLED")
        gl_settles = [x for x in settlements if x.voucher_type == "VOUCHER_SETTLEMENT"]
        gl_revs = [x for x in settlements if x.voucher_type == "VOUCHER_RED_REVERSAL"]
        gl_active_input = _q2(
            sum(
                (_q2(x.direct_material_cost + x.direct_labor_cost + x.manufacturing_overhead) for x in gl_settles if x.status == "CST_POSTED"),
                _ZERO,
            )
        )
        gl_rev_total = _q2(
            sum(
                (_q2(abs(x.direct_material_cost + x.direct_labor_cost + x.manufacturing_overhead)) for x in gl_revs),
                _ZERO,
            )
        )

        return {
            "wms_material_issue_count": len(issues),
            "wms_material_issue_cost_total": f"{mi_cost_total:.2f}",
            "wms_finished_receipt_count": len(receipts),
            "wms_finished_receipt_qty_total": f"{fgr_qty_total:.2f}",
            "wms_finished_receipt_std_cost_total": f"{fgr_cost_total:.2f}",
            "wms_scrap_quarantine_count": len(scraps),
            "wms_scrap_qty_total": f"{scr_qty_total:.2f}",
            "wms_scrap_loss_total": f"{scr_loss_total:.2f}",
            "lims_lab_order_count": len(lab_orders),
            "lims_lab_order_cancelled_count": lab_cancelled,
            "gl_settlement_count": len(gl_settles),
            "gl_reversal_count": len(gl_revs),
            "gl_active_settlement_input_total": f"{gl_active_input:.2f}",
            "gl_reversal_amount_total": f"{gl_rev_total:.2f}",
        }

    return CallableSnapshotProbe(
        snapshot_m0_fn=_snapshot_m0,
        brain_aggregates_fn=_brain_aggregates,
        physical_snapshot_fn=store.physical_tables_snapshot,
        expected_tables=PpQmExternalLedgerStore.EXPECTED_TABLES,
    )


# =====================================================================
# 3. 零信任对手方回执处理器、默认中文人员名录与公开溯源网关
# =====================================================================
def _customer_quality_counterparty_handler(req: AgentRequest) -> AgentResult:
    """外部客户与监管质量通告零信任回执（严禁触碰任何内部本体状态）。"""
    return AgentResult(
        status="COMPLETED",
        summary=f"外部质量通告终端已接收通知：{req.summary}",
        payload={"acknowledged": True, "operation": req.operation},
    )


def register_default_actors(runtime: OntologyRuntime) -> None:
    """预置七个内部岗位与两处实名隔离外部终端的真实中文操作人员名录（带工厂行级隔离标签）。"""
    admin = Actor(actor_id="system:bootstrap", role="admin")
    roster = [
        ("周明德", "human:masterdata_zhou", "MasterDataAdminRole", "role", _PLANT_RLS),
        ("陈志强", "human:planner_chen", "PlannerRole", "role", _PLANT_RLS),
        ("赵建军", "human:shopfloor_zhao", "ShopfloorSupervisorRole", "role", _PLANT_RLS),
        ("孙丽华", "human:qc_coord_sun", "QualityCoordinatorRole", "role", _PLANT_RLS),
        ("王海峰", "human:warehouse_wang", "WarehouseSupervisorRole", "role", _PLANT_RLS),
        ("李秀英", "human:cost_li", "CostAccountantRole", "role", _PLANT_RLS),
        ("吴雅琴", "human:compliance_wu", "ComplianceQualityRole", "role", _PLANT_RLS),
        ("林致远", "organ:inspector_lin", "IndependentInspectorTerminal", "organ", _PLANT_RLS),
        ("徐明哲", "organ:inspector_xu", "IndependentInspectorTerminal", "organ", _PLANT_RLS),
        ("宋知行", "organ:lab_song", "LabSignerTerminal", "organ", _PLANT_RLS),
        ("何婉清", "organ:lab_he", "LabSignerTerminal", "organ", _PLANT_RLS),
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
    """构造面向外部客户与监管方的受控公开批次质量溯源查询网关（严禁提权至 admin 或解除脱敏）。"""

    def _resolve_actor(ctx: Mapping[str, Any] | None) -> Actor:
        cid = str((ctx or {}).get("client_id") or "external:quality_visitor_01").strip() or "external:quality_visitor_01"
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
    """装配 ERP PP/QM 完整企业运行态（兼容零参调用及持久化目录透传）。"""
    resolved_db = db_url or brain_db_url
    if adapter_state_dir is not None:
        state_path = Path(adapter_state_dir) / "adapters.sqlite3"
    elif resolved_db.startswith("sqlite:///") and ":memory:" not in resolved_db:
        state_path = Path(resolved_db.removeprefix("sqlite:///")).parent / "adapters.sqlite3"
    else:
        state_path = Path(tempfile.mkdtemp(prefix="oo_erp_pp_qm_ext_")) / "adapters.sqlite3"

    store = PpQmExternalLedgerStore(state_path)
    rt = OntologyRuntime(dom.erp_pp_qm, db_url=resolved_db, auto_dispatch=True)
    setattr(rt, "_pp_qm_store", store)

    # 1) 绑定 7 个内部岗位（默认人工工作台模式）
    internal_roles = (
        dom.MasterDataAdminRole,
        dom.PlannerRole,
        dom.ShopfloorSupervisorRole,
        dom.QualityCoordinatorRole,
        dom.WarehouseSupervisorRole,
        dom.CostAccountantRole,
        dom.ComplianceQualityRole,
    )
    for role_cls in internal_roles:
        if autonomous_roles:
            rt.bind_role(role_cls)
        else:
            rt.bind_human_role(role_cls)

    # 2) 绑定 3 个外部确定性系统适配器（事务提交后经发件箱异步幂等落账至独立外部库）
    rt.bind(
        dom.PpWmsWarehouseApi,
        ServiceAdapter(
            {
                "issue_material": store.issue_material,
                "receive_finished_goods": store.receive_finished_goods,
                "quarantine_scrap": store.quarantine_scrap,
            }
        ),
    )
    rt.bind(
        dom.LimsLabApi,
        ServiceAdapter(
            {
                "submit_lab_order": store.submit_lab_order,
                "cancel_lab_order": store.cancel_lab_order,
            }
        ),
    )
    rt.bind(
        dom.GlPostingApi,
        ServiceAdapter(
            {
                "post_cost_settlement": store.post_cost_settlement,
                "post_red_reversal": store.post_red_reversal,
            }
        ),
    )

    # 3) 绑定 3 个外部协作者终端（两处实名隔离人工收件箱 + 一处零信任对手方）
    rt.bind(
        dom.IndependentInspectorTerminal,
        AgentAdapter(handler=None, channel="a2a/independent-inspector-terminal"),
    )
    rt.bind(
        dom.LabSignerTerminal,
        AgentAdapter(handler=None, channel="a2a/lab-signer-terminal"),
    )
    rt.bind(
        dom.CustomerQualityPortalAgent,
        AgentAdapter(handler=_customer_quality_counterparty_handler, channel="a2a/customer-quality-counterparty"),
    )

    # 4) Post-Commit 回执中继：独立质检官与实验室签署人办结实名待办后自动经合规官核销落账
    def _relay_external_quality_receipts(event: Any) -> None:
        act = str(getattr(event, "action", ""))
        if not (act.endswith(".complete") or act.endswith(".reject")):
            return
        comp_sdk = rt.osdk(Actor(actor_id="system:qm-receipt-relay", role="ComplianceQualityRole", rls_tags=_PLANT_RLS))
        for diff in getattr(event, "diff", ()):
            status_after = diff.after.get("status")
            if status_after not in ("COMPLETED", "REJECTED"):
                continue
            if diff.entity_type == "QmInspectionWorkItem":
                comp_sdk.services.invoke(
                    dom.PpQmService,
                    "apply_inspection_verdict",
                    item_id=diff.entity_id,
                )
            elif diff.entity_type == "QmLabSignWorkItem":
                comp_sdk.services.invoke(
                    dom.PpQmService,
                    "apply_lab_report_receipt",
                    item_id=diff.entity_id,
                )

    rt.on_commit(_relay_external_quality_receipts)

    # 5) 预置中文操作人员名录
    register_default_actors(rt)
    return rt
