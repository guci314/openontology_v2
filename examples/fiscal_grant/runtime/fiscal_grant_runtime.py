"""政府财政专项资金运行态装配（PSM 身体 · 对接国库集中支付、专家库、门户公示与外部终端）。

严守 AI-FDE 架构红线：
1. 零领域层入侵：不向 ``domain/fiscal_grant_domain.py`` 注入任何外部流水号或同步字段，
   国库支付流水、退缴回单、专家库名册与政府门户公示全部持久化在独立 ``adapters.sqlite3`` 中。
2. 零事务内 IO / 零轮询：国库拨付、违规追缴入库与政府门户公示均经 Post-Commit 事务发件箱异步外发，
   专家实名回避待办经 ``AgentAdapter`` 异步投递并由 Post-Commit 回执中继自动核销。
3. 波普尔双世界同态对账：导出 ``build_reconciliation_probe(rt)`` 独立回读 ``adapters.sqlite3``
   外部总账与物理写足迹 ``ΔS_ext``，与大脑 ``TenderProject / PaymentInstruction / BudgetLedger`` 逐项核验。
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

from examples.fiscal_grant.domain import fiscal_grant_domain as dom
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
_AGENCY_RLS = {"agency_org": dom.DEFAULT_AGENCY_ORG}


def _q2(val: Any) -> Decimal:
    return Decimal(str(val or "0")).quantize(_TWO_DP, rounding=ROUND_HALF_UP)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# =====================================================================
# 1. 独立外部系统存储（国库集中支付账本 / 专家库名册 / 政府门户公示库）
# =====================================================================
class TreasuryLedgerStore:
    """持久化在独立 ``adapters.sqlite3`` 中的外部国库支付、退缴回单、专家库与公示平台账本。"""

    EXPECTED_TABLES: tuple[str, ...] = (
        "treasury_payments",
        "treasury_recoveries",
        "gov_portal_notices",
    )

    _SEED_EXPERTS: tuple[tuple[str, str, str, str], ...] = (
        ("EXP-001", "孙教授", "财政资金评审", "organ:expert_sun"),
        ("EXP-002", "吴专家", "财政资金评审", "organ:expert_wu"),
        ("EXP-003", "张高工", "财政资金评审", "organ:expert_zhang"),
        ("EXP-004", "陈高工", "财政资金评审", "organ:expert_chen"),
        ("EXP-005", "林教授", "财政资金评审", "organ:expert_lin"),
        ("EXP-006", "何研究员", "智能制造专项", "organ:expert_he"),
        ("EXP-007", "高教授", "环保与节能专项", "organ:expert_gao"),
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
                CREATE TABLE IF NOT EXISTS treasury_payments (
                    idem_key TEXT PRIMARY KEY,
                    payment_id TEXT NOT NULL,
                    proj_id TEXT NOT NULL,
                    payee TEXT NOT NULL,
                    payee_account TEXT NOT NULL,
                    amount TEXT NOT NULL,
                    batch_no TEXT NOT NULL,
                    treasury_serial TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS treasury_recoveries (
                    idem_key TEXT PRIMARY KEY,
                    case_id TEXT NOT NULL,
                    proj_id TEXT NOT NULL,
                    decision_no TEXT NOT NULL,
                    bank_receipt_no TEXT NOT NULL,
                    amount TEXT NOT NULL,
                    treasury_serial TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS gov_portal_notices (
                    notice_id TEXT PRIMARY KEY,
                    proj_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    title TEXT NOT NULL,
                    applicant_org TEXT NOT NULL,
                    amount TEXT NOT NULL,
                    published_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS expert_pool_roster (
                    expert_code TEXT PRIMARY KEY,
                    expert_name TEXT NOT NULL,
                    specialty TEXT NOT NULL,
                    expert_actor_id TEXT NOT NULL DEFAULT '',
                    active INTEGER NOT NULL DEFAULT 1
                );
                """
            )
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(expert_pool_roster)").fetchall()}
            if "expert_actor_id" not in cols:
                conn.execute("ALTER TABLE expert_pool_roster ADD COLUMN expert_actor_id TEXT NOT NULL DEFAULT ''")
            conn.executemany(
                """
                INSERT INTO expert_pool_roster (expert_code, expert_name, specialty, expert_actor_id, active)
                VALUES (?, ?, ?, ?, 1)
                ON CONFLICT(expert_code) DO UPDATE SET
                    expert_name = excluded.expert_name,
                    specialty = excluded.specialty,
                    expert_actor_id = excluded.expert_actor_id
                """,
                self._SEED_EXPERTS,
            )

    def send_payment(
        self,
        *,
        payment_id: str,
        proj_id: str,
        payee: str,
        payee_account: str,
        amount: Decimal | str,
        batch_no: str,
        idem_key: str,
    ) -> dict[str, Any]:
        amt = _q2(amount)
        eff_key = idem_key or f"PAY-{payment_id}"
        serial = f"TRS-PAY-{payment_id}"
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT treasury_serial, status FROM treasury_payments WHERE idem_key = ?",
                (eff_key,),
            ).fetchone()
            if existing is not None:
                return {
                    "treasury_serial": existing["treasury_serial"],
                    "status": existing["status"],
                    "idempotent_hit": True,
                }
            conn.execute(
                """
                INSERT INTO treasury_payments (
                    idem_key, payment_id, proj_id, payee, payee_account, amount,
                    batch_no, treasury_serial, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'SETTLED', ?)
                """,
                (eff_key, payment_id, proj_id, payee, payee_account, f"{amt:.2f}", batch_no, serial, now),
            )
        return {"treasury_serial": serial, "status": "SETTLED", "idempotent_hit": False}

    def record_recovery(
        self,
        *,
        case_id: str,
        proj_id: str,
        decision_no: str,
        bank_receipt_no: str,
        amount: Decimal | str,
        idem_key: str,
    ) -> dict[str, Any]:
        amt = _q2(amount)
        eff_key = idem_key or f"RCV-{case_id}-{bank_receipt_no}"
        serial = f"TRS-RCV-{case_id}-{bank_receipt_no}"
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT treasury_serial FROM treasury_recoveries WHERE idem_key = ?",
                (eff_key,),
            ).fetchone()
            if existing is not None:
                return {
                    "treasury_serial": existing["treasury_serial"],
                    "status": "RECOVERED",
                    "idempotent_hit": True,
                }
            conn.execute(
                """
                INSERT INTO treasury_recoveries (
                    idem_key, case_id, proj_id, decision_no, bank_receipt_no,
                    amount, treasury_serial, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (eff_key, case_id, proj_id, decision_no, bank_receipt_no, f"{amt:.2f}", serial, now),
            )
        return {"treasury_serial": serial, "status": "RECOVERED", "idempotent_hit": False}

    def draw_experts(self, *, specialty: str, count: int) -> dict[str, Any]:
        req_count = max(0, int(count))
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT expert_code, expert_name, specialty, expert_actor_id
                FROM expert_pool_roster
                WHERE active = 1 AND specialty = ?
                ORDER BY expert_code
                LIMIT ?
                """,
                (specialty, req_count),
            ).fetchall()
            if len(rows) < req_count:
                seen = {r["expert_code"] for r in rows}
                extra = conn.execute(
                    """
                    SELECT expert_code, expert_name, specialty, expert_actor_id
                    FROM expert_pool_roster
                    WHERE active = 1
                    ORDER BY expert_code
                    """
                ).fetchall()
                rows = list(rows) + [r for r in extra if r["expert_code"] not in seen][: req_count - len(rows)]
        return {
            "specialty": specialty,
            "requested_count": req_count,
            "experts": [
                {
                    "expert_code": r["expert_code"],
                    "expert_name": r["expert_name"],
                    "specialty": r["specialty"],
                    "expert_actor_id": r["expert_actor_id"],
                }
                for r in rows
            ],
        }

    def publish_notice(
        self,
        *,
        proj_id: str,
        kind: str,
        title: str,
        applicant_org: str,
        amount: Decimal | str,
    ) -> dict[str, Any]:
        amt = _q2(amount)
        now = _now_iso()
        if kind in ("批复公示", "结项公示"):
            notice_id = f"GOV-{kind}-{proj_id}"
        else:
            digest = hashlib.sha256(f"{proj_id}|{kind}|{title}|{applicant_org}|{amt:.2f}".encode("utf-8")).hexdigest()[:8]
            notice_id = f"GOV-{kind}-{proj_id}-{digest}"
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO gov_portal_notices (
                    notice_id, proj_id, kind, title, applicant_org, amount, published_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (notice_id, proj_id, kind, title, applicant_org, f"{amt:.2f}", now),
            )
        return {"notice_id": notice_id, "proj_id": proj_id, "kind": kind, "status": "PUBLISHED"}

    def aggregate_snapshot(self) -> dict[str, Any]:
        with closing(self._connect()) as conn:
            pay_rows = conn.execute("SELECT amount FROM treasury_payments").fetchall()
            rcv_rows = conn.execute("SELECT amount FROM treasury_recoveries").fetchall()
            pub_rows = conn.execute(
                "SELECT DISTINCT proj_id FROM gov_portal_notices WHERE kind = '批复公示'"
            ).fetchall()
            close_rows = conn.execute(
                "SELECT DISTINCT proj_id FROM gov_portal_notices WHERE kind = '结项公示'"
            ).fetchall()

        gross_paid = _q2(sum((_q2(r["amount"]) for r in pay_rows), _ZERO))
        recovered = _q2(sum((_q2(r["amount"]) for r in rcv_rows), _ZERO))
        net_paid = _q2(gross_paid - recovered)
        return {
            "confirmed_payment_count": len(pay_rows),
            "gross_paid_total": f"{gross_paid:.2f}",
            "recovery_count": len(rcv_rows),
            "recovered_total": f"{recovered:.2f}",
            "net_paid_total": f"{net_paid:.2f}",
            "published_notice_projects": len(pub_rows),
            "closed_notice_projects": len(close_rows),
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
# 2. 波普尔双世界同态对账探针（大脑总账 vs 独立国库/门户账本 + ΔS_ext）
# =====================================================================
def build_reconciliation_probe(runtime: OntologyRuntime) -> CallableSnapshotProbe:
    """独立回读外部国库与公示数据库，与大脑账本执行双世界同态对账及物理写足迹校验。"""
    store: TreasuryLedgerStore = getattr(runtime, "_treasury_store")

    def _snapshot_m0() -> dict[str, Any]:
        return {"__aggregates__": store.aggregate_snapshot()}

    def _brain_aggregates(rt: OntologyRuntime) -> dict[str, Any]:
        admin_sdk = rt.osdk(Actor(actor_id="__reconcile__", role="admin", unmasked=True))
        projects = admin_sdk.objects(dom.TenderProject).limit(5000).all()
        payments = admin_sdk.objects(dom.PaymentInstruction).limit(5000).all()
        ledgers = admin_sdk.objects(dom.BudgetLedger).limit(5000).all()

        confirmed_pays = [pi for pi in payments if pi.status == "CONFIRMED"]
        gross_paid = _q2(sum((_q2(pi.amount) for pi in confirmed_pays), _ZERO))
        recover_ledgers = [lg for lg in ledgers if lg.entry_type == "RECOVER"]
        recovered = _q2(sum((_q2(lg.amount) for lg in recover_ledgers), _ZERO))
        net_paid = _q2(sum((_q2(p.paid_amount) for p in projects), _ZERO))
        published_projs = sum(1 for p in projects if p.published_at is not None)
        closed_projs = sum(1 for p in projects if p.status == "CLOSED")

        return {
            "confirmed_payment_count": len(confirmed_pays),
            "gross_paid_total": f"{gross_paid:.2f}",
            "recovery_count": len(recover_ledgers),
            "recovered_total": f"{recovered:.2f}",
            "net_paid_total": f"{net_paid:.2f}",
            "published_notice_projects": published_projs,
            "closed_notice_projects": closed_projs,
        }

    return CallableSnapshotProbe(
        snapshot_m0_fn=_snapshot_m0,
        brain_aggregates_fn=_brain_aggregates,
        physical_snapshot_fn=store.physical_tables_snapshot,
        expected_tables=TreasuryLedgerStore.EXPECTED_TABLES,
    )


# =====================================================================
# 3. 外部申报单位零信任通知适配器与默认中文人员名录
# =====================================================================
def _applicant_counterparty_handler(req: AgentRequest) -> AgentResult:
    """零信任对手方外部通知回执（严禁触碰任何内部财政本体状态）。"""
    return AgentResult(
        status="COMPLETED",
        summary=f"外部申报单位终端已接收通知：{req.summary}",
        payload={"acknowledged": True, "operation": req.operation},
    )


def register_default_actors(runtime: OntologyRuntime) -> None:
    """预置财政专项资金全部内部岗位与评审专家终端真实中文人员名录（带机构 RLS 标签）。"""
    admin = Actor(actor_id="system:bootstrap", role="admin")
    roster = [
        ("赵建国", "human:policy_zhao", "PolicyAdminRole", "role", _AGENCY_RLS),
        ("钱晓梅", "human:acceptance_qian", "AcceptanceRole", "role", _AGENCY_RLS),
        ("陈志强", "human:organizer_chen", "ReviewOrganizerRole", "role", _AGENCY_RLS),
        ("周明华", "human:approval_zhou", "ApprovalRole", "role", _AGENCY_RLS),
        ("李芳", "human:maker_li", "TreasuryMakerRole", "role", _AGENCY_RLS),
        ("王刚", "human:reviewer_wang", "TreasuryReviewerRole", "role", _AGENCY_RLS),
        ("刘敏", "human:perf_liu", "PerformanceRole", "role", _AGENCY_RLS),
        ("郑勇", "human:recovery_zheng", "RecoveryRole", "role", _AGENCY_RLS),
        ("林清", "human:compliance_lin", "ComplianceRole", "role", _AGENCY_RLS),
        ("孙教授", "organ:expert_sun", "ExpertTerminal", "organ", _AGENCY_RLS),
        ("吴专家", "organ:expert_wu", "ExpertTerminal", "organ", _AGENCY_RLS),
        ("张高工", "organ:expert_zhang", "ExpertTerminal", "organ", _AGENCY_RLS),
        ("陈高工", "organ:expert_chen", "ExpertTerminal", "organ", _AGENCY_RLS),
        ("林教授", "organ:expert_lin", "ExpertTerminal", "organ", _AGENCY_RLS),
        ("何研究员", "organ:expert_he", "ExpertTerminal", "organ", _AGENCY_RLS),
        ("高教授", "organ:expert_gao", "ExpertTerminal", "organ", _AGENCY_RLS),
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
    """构造面向社会公众与申报单位的受控公开公示查询网关（严禁提权至 admin 或解除脱敏）。"""

    def _resolve_actor(ctx: Mapping[str, Any] | None) -> Actor:
        cid = str((ctx or {}).get("client_id") or "external:citizen_01").strip() or "external:citizen_01"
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
    """装配政府财政专项资金完整企业运行态（兼容零参调用与工作台持久化目录透传）。"""
    resolved_db = db_url or brain_db_url
    if adapter_state_dir is not None:
        state_path = Path(adapter_state_dir) / "adapters.sqlite3"
    elif resolved_db.startswith("sqlite:///") and ":memory:" not in resolved_db:
        state_path = Path(resolved_db.removeprefix("sqlite:///")).parent / "adapters.sqlite3"
    else:
        state_path = Path(tempfile.mkdtemp(prefix="oo_fiscal_grant_ext_")) / "adapters.sqlite3"

    store = TreasuryLedgerStore(state_path)
    rt = OntologyRuntime(dom.fiscal_grant, db_url=resolved_db, auto_dispatch=True)
    setattr(rt, "_treasury_store", store)

    # 1) 绑定全部 9 个内部业务岗位（默认人工工作台模式）
    internal_roles = (
        dom.PolicyAdminRole,
        dom.AcceptanceRole,
        dom.ReviewOrganizerRole,
        dom.ApprovalRole,
        dom.TreasuryMakerRole,
        dom.TreasuryReviewerRole,
        dom.PerformanceRole,
        dom.RecoveryRole,
        dom.ComplianceRole,
    )
    for role_cls in internal_roles:
        if autonomous_roles:
            rt.bind_role(role_cls)
        else:
            rt.bind_human_role(role_cls)

    # 2) 绑定全部 3 个外部确定性系统接口
    rt.bind(
        dom.TreasuryPaymentApi,
        ServiceAdapter(
            {
                "send_payment": store.send_payment,
                "record_recovery": store.record_recovery,
            }
        ),
    )
    rt.bind(
        dom.ExpertPoolApi,
        ServiceAdapter({"draw_experts": store.draw_experts}),
    )
    rt.bind(
        dom.GovPortalApi,
        ServiceAdapter({"publish_notice": store.publish_notice}),
    )

    # 3) 绑定全部 2 个外部协作者终端（实名机构收件箱 + 零信任对手方）
    rt.bind(
        dom.ExpertTerminal,
        AgentAdapter(handler=None, channel="a2a/expert-terminal"),
    )
    rt.bind(
        dom.ApplicantTerminal,
        AgentAdapter(handler=_applicant_counterparty_handler, channel="a2a/applicant-counterparty"),
    )

    # 4) Post-Commit 回执中继：评审专家在专家终端办结回避声明后，自动由二道防线合规岗核销回执
    def _relay_recusal_receipt(event: Any) -> None:
        act = str(getattr(event, "action", ""))
        if not (act.endswith(".complete") or act.endswith(".reject")):
            return
        comp_sdk = rt.osdk(Actor(actor_id="system:recusal-relay", role="ComplianceRole", rls_tags=_AGENCY_RLS))
        for diff in getattr(event, "diff", ()):
            if diff.entity_type == "ExpertRecusalWorkItem" and diff.after.get("status") in (
                "COMPLETED",
                "REJECTED",
            ):
                comp_sdk.services.invoke(
                    dom.GrantService,
                    "apply_recusal_receipt",
                    item_id=diff.entity_id,
                )

    rt.on_commit(_relay_recusal_receipt)

    # 5) 预置真实中文操作人员名录
    register_default_actors(rt)
    return rt
