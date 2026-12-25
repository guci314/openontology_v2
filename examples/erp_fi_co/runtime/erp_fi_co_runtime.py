"""企业财务总账、管理会计与固定资产（ERP FI/CO/AA）运行态装配（PSM 身体）。

严守 AI-FDE 架构红线：
1. 零领域层入侵：所有外部电子会计档案归档号、银企清算流水与固定资产实物台账及防重幂等账本仅落盘至独立
   ``adapters.sqlite3``，绝不污染大脑库。
2. 零事务内 IO / 零轮询：凭证与试算快照归档、银行回单核销与冲销、固定资产实物台账同步均通过 Post-Commit 发件箱
   幂等落账；外部财务总监审批终端与外审合规监督终端经 ``AgentAdapter`` 人工收件箱承接并配 Post-Commit 回执中继。
3. 波普尔双世界同态对账：导出 ``build_reconciliation_probe(rt)`` 独立回读 ``adapters.sqlite3``
   外部电子档案、银企清算与实物台账合计数及物理写足迹 ``ΔS_ext``，与大脑台账做逐项守恒比对。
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

from examples.erp_fi_co.domain import erp_fi_co_domain as dom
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
_SSC_RLS = {"ssc_group": dom.DEFAULT_SSC_GROUP}


def _q2(val: Any) -> Decimal:
    return Decimal(str(val or "0")).quantize(_TWO_DP, rounding=ROUND_HALF_UP)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# =====================================================================
# 1. 独立外部系统存储（模拟电子会计档案库 / 银企清算回单库 / 固定资产实物台账库）
# =====================================================================
class ErpFiCoExternalLedgerStore:
    """持久化在独立 ``adapters.sqlite3`` 中的电子会计档案、银企清算与固定资产实物幂等账本。"""

    EXPECTED_TABLES: tuple[str, ...] = (
        "archived_vouchers",
        "archived_trial_balances",
        "bank_clearing_ledger",
        "asset_physical_registry",
        "asset_lifecycle_events",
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
                CREATE TABLE IF NOT EXISTS archived_vouchers (
                    idem_key TEXT PRIMARY KEY,
                    entry_id TEXT NOT NULL UNIQUE,
                    company_code TEXT NOT NULL,
                    fiscal_period TEXT NOT NULL,
                    total_debit TEXT NOT NULL,
                    total_credit TEXT NOT NULL,
                    voucher_kind TEXT NOT NULL,
                    archive_no TEXT NOT NULL,
                    archived_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS archived_trial_balances (
                    idem_key TEXT PRIMARY KEY,
                    snapshot_id TEXT NOT NULL UNIQUE,
                    company_code TEXT NOT NULL,
                    fiscal_period TEXT NOT NULL,
                    total_debit TEXT NOT NULL,
                    total_credit TEXT NOT NULL,
                    entry_count INTEGER NOT NULL,
                    archive_no TEXT NOT NULL,
                    archived_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS bank_clearing_ledger (
                    idem_key TEXT PRIMARY KEY,
                    doc_id TEXT NOT NULL,
                    bank_receipt_no TEXT NOT NULL,
                    open_item_id TEXT NOT NULL,
                    company_code TEXT NOT NULL,
                    op_type TEXT NOT NULL,
                    amount TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    recorded_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS asset_physical_registry (
                    idem_key TEXT PRIMARY KEY,
                    asset_id TEXT NOT NULL UNIQUE,
                    company_code TEXT NOT NULL,
                    asset_category TEXT NOT NULL,
                    original_cost TEXT NOT NULL,
                    residual_value TEXT NOT NULL,
                    status TEXT NOT NULL,
                    disposal_cert_no TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS asset_lifecycle_events (
                    idem_key TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    asset_id TEXT NOT NULL,
                    company_code TEXT NOT NULL,
                    fiscal_period TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    amount TEXT NOT NULL,
                    recorded_at TEXT NOT NULL
                );
                """
            )

    # ---- 电子会计档案归档服务 ----
    def archive_voucher(
        self,
        *,
        entry_id: str,
        company_code: str,
        fiscal_period: str,
        total_debit: Decimal,
        total_credit: Decimal,
        voucher_kind: str,
        idem_key: str,
    ) -> dict[str, Any]:
        eff_key = idem_key or f"arch-je-{entry_id}"
        deb = _q2(total_debit)
        cred = _q2(total_credit)
        archive_no = f"ARC-JE-{entry_id}"
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT archive_no FROM archived_vouchers WHERE idem_key = ?", (eff_key,)
            ).fetchone()
            if existing is not None:
                return {"archive_no": existing["archive_no"], "idempotent_hit": True, "status": "ARCHIVED"}
            conn.execute(
                """
                INSERT INTO archived_vouchers (
                    idem_key, entry_id, company_code, fiscal_period,
                    total_debit, total_credit, voucher_kind, archive_no, archived_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (eff_key, entry_id, company_code, fiscal_period, f"{deb:.2f}", f"{cred:.2f}", voucher_kind, archive_no, now),
            )
        return {"archive_no": archive_no, "idempotent_hit": False, "status": "ARCHIVED"}

    def archive_trial_balance(
        self,
        *,
        snapshot_id: str,
        company_code: str,
        fiscal_period: str,
        total_debit: Decimal,
        total_credit: Decimal,
        entry_count: int,
        idem_key: str,
    ) -> dict[str, Any]:
        eff_key = idem_key or f"arch-tb-{snapshot_id}"
        deb = _q2(total_debit)
        cred = _q2(total_credit)
        archive_no = f"ARC-TB-{snapshot_id}"
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT archive_no FROM archived_trial_balances WHERE idem_key = ?", (eff_key,)
            ).fetchone()
            if existing is not None:
                return {"archive_no": existing["archive_no"], "idempotent_hit": True, "status": "ARCHIVED"}
            conn.execute(
                """
                INSERT INTO archived_trial_balances (
                    idem_key, snapshot_id, company_code, fiscal_period,
                    total_debit, total_credit, entry_count, archive_no, archived_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (eff_key, snapshot_id, company_code, fiscal_period, f"{deb:.2f}", f"{cred:.2f}", int(entry_count), archive_no, now),
            )
        return {"archive_no": archive_no, "idempotent_hit": False, "status": "ARCHIVED"}

    def query_archive_summary(self, *, company_code: str) -> dict[str, Any]:
        co = str(company_code or "").strip().upper()
        with closing(self._connect()) as conn:
            v_rows = conn.execute(
                "SELECT total_debit, total_credit FROM archived_vouchers WHERE company_code = ?",
                (co,),
            ).fetchall()
            tb_rows = conn.execute(
                "SELECT fiscal_period, total_debit, total_credit FROM archived_trial_balances WHERE company_code = ?",
                (co,),
            ).fetchall()
        v_deb = _q2(sum((Decimal(r["total_debit"]) for r in v_rows), _ZERO))
        v_cred = _q2(sum((Decimal(r["total_credit"]) for r in v_rows), _ZERO))
        return {
            "公司代码": co,
            "已归档凭证张数": len(v_rows),
            "归档凭证借方合计（元）": f"{v_deb:.2f}",
            "归档凭证贷方合计（元）": f"{v_cred:.2f}",
            "已归档关账试算快照数": len(tb_rows),
        }

    # ---- 银企直连清算与回单防重账本 ----
    def record_clearing(
        self,
        *,
        clearing_id: str,
        bank_receipt_no: str,
        open_item_id: str,
        company_code: str,
        amount: Decimal,
        direction: str,
        idem_key: str,
    ) -> dict[str, Any]:
        eff_key = idem_key or f"clr-{clearing_id}"
        amt = _q2(amount)
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT doc_id FROM bank_clearing_ledger WHERE idem_key = ?", (eff_key,)
            ).fetchone()
            if existing is not None:
                return {"clearing_id": existing["doc_id"], "idempotent_hit": True, "status": "CLEARED"}
            conn.execute(
                """
                INSERT INTO bank_clearing_ledger (
                    idem_key, doc_id, bank_receipt_no, open_item_id,
                    company_code, op_type, amount, direction, recorded_at
                ) VALUES (?, ?, ?, ?, ?, 'CLEAR', ?, ?, ?)
                """,
                (eff_key, clearing_id, bank_receipt_no, open_item_id, company_code, f"{amt:.2f}", direction, now),
            )
        return {"clearing_id": clearing_id, "idempotent_hit": False, "status": "CLEARED"}

    def reverse_clearing(
        self,
        *,
        reversal_id: str,
        original_entry_id: str,
        bank_receipt_no: str,
        company_code: str,
        amount: Decimal,
        idem_key: str,
    ) -> dict[str, Any]:
        eff_key = idem_key or f"rev-clr-{reversal_id}"
        amt = _q2(amount)
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT doc_id FROM bank_clearing_ledger WHERE idem_key = ?", (eff_key,)
            ).fetchone()
            if existing is not None:
                return {"reversal_id": existing["doc_id"], "idempotent_hit": True, "status": "REVERSED"}
            conn.execute(
                """
                INSERT INTO bank_clearing_ledger (
                    idem_key, doc_id, bank_receipt_no, open_item_id,
                    company_code, op_type, amount, direction, recorded_at
                ) VALUES (?, ?, ?, ?, ?, 'REVERSE', ?, 'REV', ?)
                """,
                (eff_key, reversal_id, bank_receipt_no, original_entry_id, company_code, f"{amt:.2f}", now),
            )
        return {"reversal_id": reversal_id, "idempotent_hit": False, "status": "REVERSED"}

    # ---- 固定资产实物台账服务 ----
    def register_asset_card(
        self,
        *,
        asset_id: str,
        company_code: str,
        asset_category: str,
        original_cost: Decimal,
        residual_value: Decimal,
        idem_key: str,
    ) -> dict[str, Any]:
        eff_key = idem_key or f"fa-reg-{asset_id}"
        cost = _q2(original_cost)
        res = _q2(residual_value)
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT asset_id FROM asset_physical_registry WHERE idem_key = ?", (eff_key,)
            ).fetchone()
            if existing is not None:
                return {"asset_id": existing["asset_id"], "idempotent_hit": True, "status": "IN_USE"}
            conn.execute(
                """
                INSERT INTO asset_physical_registry (
                    idem_key, asset_id, company_code, asset_category,
                    original_cost, residual_value, status, disposal_cert_no, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'IN_USE', '', ?)
                """,
                (eff_key, asset_id, company_code, asset_category, f"{cost:.2f}", f"{res:.2f}", now),
            )
        return {"asset_id": asset_id, "idempotent_hit": False, "status": "IN_USE"}

    def record_depreciation_or_impairment(
        self,
        *,
        run_id: str,
        asset_id: str,
        company_code: str,
        fiscal_period: str,
        kind: str,
        amount: Decimal,
        idem_key: str,
    ) -> dict[str, Any]:
        eff_key = idem_key or f"fa-evt-{run_id}"
        amt = _q2(amount)
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT run_id FROM asset_lifecycle_events WHERE idem_key = ?", (eff_key,)
            ).fetchone()
            if existing is not None:
                return {"run_id": existing["run_id"], "idempotent_hit": True, "status": "RECORDED"}
            conn.execute(
                """
                INSERT INTO asset_lifecycle_events (
                    idem_key, run_id, asset_id, company_code, fiscal_period, kind, amount, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (eff_key, run_id, asset_id, company_code, fiscal_period, kind, f"{amt:.2f}", now),
            )
        return {"run_id": run_id, "idempotent_hit": False, "status": "RECORDED"}

    def record_asset_retirement(
        self,
        *,
        asset_id: str,
        company_code: str,
        disposal_cert_no: str,
        net_book_value: Decimal,
        idem_key: str,
    ) -> dict[str, Any]:
        eff_key = idem_key or f"fa-ret-{asset_id}"
        nbv = _q2(net_book_value)
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT run_id FROM asset_lifecycle_events WHERE idem_key = ?", (eff_key,)
            ).fetchone()
            if existing is not None:
                return {"asset_id": asset_id, "idempotent_hit": True, "status": "RETIRED"}
            conn.execute(
                """
                UPDATE asset_physical_registry
                SET status = 'RETIRED', disposal_cert_no = ?, updated_at = ?
                WHERE asset_id = ?
                """,
                (disposal_cert_no, now, asset_id),
            )
            conn.execute(
                """
                INSERT INTO asset_lifecycle_events (
                    idem_key, run_id, asset_id, company_code, fiscal_period, kind, amount, recorded_at
                ) VALUES (?, ?, ?, ?, 'RETIRED', 'RETIREMENT', ?, ?)
                """,
                (eff_key, disposal_cert_no, asset_id, company_code, f"{nbv:.2f}", now),
            )
        return {"asset_id": asset_id, "disposal_cert_no": disposal_cert_no, "idempotent_hit": False, "status": "RETIRED"}

    # ---- 双世界同态对账聚合与物理表指纹快照 ----
    def aggregate_snapshot(self) -> dict[str, Any]:
        with closing(self._connect()) as conn:
            v_rows = conn.execute("SELECT total_debit, total_credit FROM archived_vouchers").fetchall()
            tb_rows = conn.execute("SELECT total_debit FROM archived_trial_balances").fetchall()
            clr_rows = conn.execute("SELECT op_type, amount FROM bank_clearing_ledger").fetchall()
            fa_rows = conn.execute("SELECT status FROM asset_physical_registry").fetchall()
            evt_rows = conn.execute("SELECT kind, amount FROM asset_lifecycle_events").fetchall()

        v_deb = _q2(sum((Decimal(r["total_debit"]) for r in v_rows), _ZERO))
        v_cred = _q2(sum((Decimal(r["total_credit"]) for r in v_rows), _ZERO))
        tb_deb = _q2(sum((Decimal(r["total_debit"]) for r in tb_rows), _ZERO))

        clr_active_cnt = 0
        clr_net_total = _ZERO
        for r in clr_rows:
            if r["op_type"] == "CLEAR":
                clr_active_cnt += 1
                clr_net_total = _q2(clr_net_total + Decimal(r["amount"]))
            elif r["op_type"] == "REVERSE":
                clr_active_cnt -= 1
                clr_net_total = _q2(clr_net_total - Decimal(r["amount"]))

        fa_depr = _q2(sum((Decimal(r["amount"]) for r in evt_rows if r["kind"] == "DEPRECIATION"), _ZERO))
        fa_imp = _q2(sum((Decimal(r["amount"]) for r in evt_rows if r["kind"] == "IMPAIRMENT"), _ZERO))
        fa_retired = sum(1 for r in fa_rows if r["status"] == "RETIRED")

        return {
            "archived_voucher_count": len(v_rows),
            "archived_voucher_debit_total": f"{v_deb:.2f}",
            "archived_voucher_credit_total": f"{v_cred:.2f}",
            "archived_trial_balance_count": len(tb_rows),
            "archived_tb_debit_total": f"{tb_deb:.2f}",
            "bank_clearing_active_count": clr_active_cnt,
            "bank_clearing_net_total": f"{clr_net_total:.2f}",
            "physical_asset_count": len(fa_rows),
            "physical_asset_depr_total": f"{fa_depr:.2f}",
            "physical_asset_impairment_total": f"{fa_imp:.2f}",
            "physical_asset_retired_count": fa_retired,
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
# 2. 波普尔双世界同态对账探针（大脑账套 vs 独立档案/清算/实物库 + ΔS_ext）
# =====================================================================
def build_reconciliation_probe(runtime: OntologyRuntime) -> CallableSnapshotProbe:
    """独立回读外部电子档案、银企清算与资产实物台账库，与大脑账套执行波普尔双世界同态对账。"""
    store: ErpFiCoExternalLedgerStore = getattr(runtime, "_ext_ledger_store")

    def _snapshot_m0() -> dict[str, Any]:
        return {"__aggregates__": store.aggregate_snapshot()}

    def _brain_aggregates(rt: OntologyRuntime) -> dict[str, Any]:
        admin_sdk = rt.osdk(Actor(actor_id="__reconcile__", role="admin", unmasked=True))
        entries = admin_sdk.objects(dom.FiJournalEntry).limit(5000).all()
        tbs = admin_sdk.objects(dom.FiTrialBalance).limit(5000).all()
        clrs = admin_sdk.objects(dom.FiClearingDoc).limit(5000).all()
        assets = admin_sdk.objects(dom.FaAssetCard).limit(5000).all()

        v_deb = _q2(sum((_q2(e.total_debit) for e in entries), _ZERO))
        v_cred = _q2(sum((_q2(e.total_credit) for e in entries), _ZERO))
        tb_deb = _q2(sum((_q2(tb.total_debit) for tb in tbs), _ZERO))
        active_clrs = [c for c in clrs if c.status == "CLEARED"]
        clr_net = _q2(sum((_q2(c.clearing_amount) for c in active_clrs), _ZERO))
        fa_depr = _q2(sum((_q2(fa.accumulated_depreciation) for fa in assets), _ZERO))
        fa_imp = _q2(sum((_q2(fa.impairment_reserve) for fa in assets), _ZERO))
        fa_retired = sum(1 for fa in assets if fa.status == "RETIRED")

        return {
            "archived_voucher_count": len(entries),
            "archived_voucher_debit_total": f"{v_deb:.2f}",
            "archived_voucher_credit_total": f"{v_cred:.2f}",
            "archived_trial_balance_count": len(tbs),
            "archived_tb_debit_total": f"{tb_deb:.2f}",
            "bank_clearing_active_count": len(active_clrs),
            "bank_clearing_net_total": f"{clr_net:.2f}",
            "physical_asset_count": len(assets),
            "physical_asset_depr_total": f"{fa_depr:.2f}",
            "physical_asset_impairment_total": f"{fa_imp:.2f}",
            "physical_asset_retired_count": fa_retired,
        }

    return CallableSnapshotProbe(
        snapshot_m0_fn=_snapshot_m0,
        brain_aggregates_fn=_brain_aggregates,
        physical_snapshot_fn=store.physical_tables_snapshot,
        expected_tables=ErpFiCoExternalLedgerStore.EXPECTED_TABLES,
    )


# =====================================================================
# 3. 外部往来方零信任通知适配器、默认中文人员名录与公开查验网关
# =====================================================================
def _counterparty_notice_handler(req: AgentRequest) -> AgentResult:
    """零信任外部往来方通知回执（严禁触碰任何内部财务账套状态）。"""
    return AgentResult(
        status="COMPLETED",
        summary=f"外部往来方通知终端已签收：{req.summary}",
        payload={"acknowledged": True, "operation": req.operation},
    )


def register_default_actors(runtime: OntologyRuntime) -> None:
    """预置 ERP FI/CO/AA 全部内部岗位与外部审批/审计终端中文人员名录（带共享中心行级隔离标签）。"""
    admin = Actor(actor_id="system:bootstrap", role="admin")
    roster = [
        ("林晓梅", "human:steward_lin", "FiStewardRole", "role", _SSC_RLS),
        ("王蕾", "human:gl_wang", "FiGlAccountantRole", "role", _SSC_RLS),
        ("陈昊", "human:cashier_chen", "FiCashierRole", "role", _SSC_RLS),
        ("李强", "human:reviewer_li", "FiReviewerRole", "role", _SSC_RLS),
        ("周岚", "human:period_zhou", "FiPeriodOfficerRole", "role", _SSC_RLS),
        ("吴明远", "human:compliance_wu", "FiComplianceRole", "role", _SSC_RLS),
        ("何志远", "organ:cfo_he", "CfoApprovalTerminal", "organ", _SSC_RLS),
        ("徐明芳", "organ:cfo_xu", "CfoApprovalTerminal", "organ", _SSC_RLS),
        ("孙建国", "organ:auditor_sun", "ExternalAuditTerminal", "organ", _SSC_RLS),
        ("钱静", "organ:auditor_qian", "ExternalAuditTerminal", "organ", _SSC_RLS),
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
    """构造面向外部审计师与投资人的受控公开试算平衡只读网关（严禁提权至 admin 或脱敏解除）。"""

    def _resolve_actor(ctx: Mapping[str, Any] | None) -> Actor:
        cid = str((ctx or {}).get("client_id") or "external:auditor_portal_01").strip() or "external:auditor_portal_01"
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
    """装配 ERP FI/CO/AA 完整企业运行态（兼容零参调用及工作台持久化目录透传）。"""
    resolved_db = db_url or brain_db_url
    if adapter_state_dir is not None:
        state_path = Path(adapter_state_dir) / "adapters.sqlite3"
    elif resolved_db.startswith("sqlite:///") and ":memory:" not in resolved_db:
        state_path = Path(resolved_db.removeprefix("sqlite:///")).parent / "adapters.sqlite3"
    else:
        state_path = Path(tempfile.mkdtemp(prefix="oo_erp_fi_co_ext_")) / "adapters.sqlite3"

    store = ErpFiCoExternalLedgerStore(state_path)
    rt = OntologyRuntime(dom.erp_fi_co, db_url=resolved_db, auto_dispatch=True)
    setattr(rt, "_ext_ledger_store", store)

    # 1) 绑定全部 6 个内部岗位（默认人工工作台模式）
    internal_roles = (
        dom.FiStewardRole,
        dom.FiGlAccountantRole,
        dom.FiCashierRole,
        dom.FiReviewerRole,
        dom.FiPeriodOfficerRole,
        dom.FiComplianceRole,
    )
    for role_cls in internal_roles:
        if autonomous_roles:
            rt.bind_role(role_cls)
        else:
            rt.bind_human_role(role_cls)

    # 2) 绑定全部 3 个外部确定性系统适配器（事务提交后发件箱幂等落账至独立 adapters.sqlite3）
    rt.bind(
        dom.VoucherArchiveApi,
        ServiceAdapter(
            {
                "archive_voucher": store.archive_voucher,
                "archive_trial_balance": store.archive_trial_balance,
                "query_archive_summary": store.query_archive_summary,
            }
        ),
    )
    rt.bind(
        dom.BankClearingApi,
        ServiceAdapter(
            {
                "record_clearing": store.record_clearing,
                "reverse_clearing": store.reverse_clearing,
            }
        ),
    )
    rt.bind(
        dom.AssetPhysicalRegistryApi,
        ServiceAdapter(
            {
                "register_asset_card": store.register_asset_card,
                "record_depreciation_or_impairment": store.record_depreciation_or_impairment,
                "record_asset_retirement": store.record_asset_retirement,
            }
        ),
    )

    # 3) 绑定全部 3 个外部协作者终端（两处人工收件箱卡片 + 一处零信任对手方）
    rt.bind(
        dom.CfoApprovalTerminal,
        AgentAdapter(handler=None, channel="a2a/cfo-approval-terminal"),
    )
    rt.bind(
        dom.ExternalAuditTerminal,
        AgentAdapter(handler=None, channel="a2a/external-audit-terminal"),
    )
    rt.bind(
        dom.CounterpartyNoticeTerminal,
        AgentAdapter(handler=_counterparty_notice_handler, channel="a2a/counterparty-notice"),
    )

    # 4) Post-Commit 回执中继：外部财务总监审批与外部审计监督办结待办后，自动经合规官核销生效
    def _relay_external_receipts(event: Any) -> None:
        act = str(getattr(event, "action", ""))
        if not (act.endswith(".complete") or act.endswith(".reject")):
            return
        comp_sdk = rt.osdk(Actor(actor_id="system:compliance-relay", role="FiComplianceRole", rls_tags=_SSC_RLS))
        for diff in getattr(event, "diff", ()):
            if diff.after.get("status") not in ("COMPLETED", "REJECTED"):
                continue
            if diff.entity_type == "FiApprovalWorkItem":
                comp_sdk.services.invoke(
                    dom.FiAccountingService,
                    "apply_approval_receipt",
                    item_id=diff.entity_id,
                )
            elif diff.entity_type == "FiComplianceAlertWorkItem":
                comp_sdk.services.invoke(
                    dom.FiAccountingService,
                    "acknowledge_compliance_alert",
                    item_id=diff.entity_id,
                )

    rt.on_commit(_relay_external_receipts)

    # 5) 预置中文操作人员名录
    register_default_actors(rt)
    return rt
