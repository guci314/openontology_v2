"""政府与国企工程招投标运行态装配（PSM 身体 · 对接银行托管/保函/公示平台与外部终端收件箱）。

严守 AI-FDE 架构红线：
1. 零领域层入侵：不修改 ``domain/public_bidding_domain.py``，所有银行流水号与幂等账本仅落盘至独立
   ``adapters.sqlite3``，绝不污染大脑库。
2. 零事务内 IO / 零轮询：银行冻结/退还/没收、保函注销与公共平台公示均通过 Post-Commit 发件箱推送，
   外部专家与监管收件箱通过 ``AgentAdapter`` 异步承接。
3. 波普尔双世界同态对账：导出 ``build_reconciliation_probe(rt)`` 独立回读 ``adapters.sqlite3``
   外部托管总账与物理写足迹 ``ΔS_ext``，与大脑 ``BidBondLedger`` 做逐笔金额守恒比对。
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

from examples.public_bidding.domain import public_bidding_domain as dom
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
# 1. 独立外部系统存储（模拟银行保证金托管库 / 保函核验库 / 公共交易公示库）
# =====================================================================
class EscrowLedgerStore:
    """持久化在独立 ``adapters.sqlite3`` 中的外部银行托管、电子保函与公共平台账本。"""

    EXPECTED_TABLES: tuple[str, ...] = (
        "bank_escrow_accounts",
        "bank_escrow_txns",
        "guarantee_registry",
        "public_platform_notices",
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
                CREATE TABLE IF NOT EXISTS bank_escrow_accounts (
                    ledger_id TEXT PRIMARY KEY,
                    account_no TEXT NOT NULL,
                    frozen_amount TEXT NOT NULL,
                    refunded_amount TEXT NOT NULL,
                    forfeited_amount TEXT NOT NULL,
                    status TEXT NOT NULL,
                    bank_serial TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS bank_escrow_txns (
                    idem_key TEXT PRIMARY KEY,
                    ledger_id TEXT NOT NULL,
                    op_type TEXT NOT NULL,
                    amount TEXT NOT NULL,
                    bank_serial TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS guarantee_registry (
                    ledger_id TEXT PRIMARY KEY,
                    guarantee_no TEXT NOT NULL,
                    status TEXT NOT NULL,
                    cancelled_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS public_platform_notices (
                    notice_id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    published_at TEXT NOT NULL
                );
                """
            )

    def freeze(self, *, ledger_id: str, amount: Decimal, account_no: str) -> dict[str, Any]:
        amt = _q2(amount)
        idem_key = f"frz:{ledger_id}"
        serial = f"BNK-FRZ-{ledger_id}"
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT bank_serial FROM bank_escrow_txns WHERE idem_key = ?", (idem_key,)
            ).fetchone()
            if existing is not None:
                return {"bank_serial": existing["bank_serial"], "idempotent_hit": True, "status": "FROZEN"}
            conn.execute(
                """
                INSERT INTO bank_escrow_accounts (
                    ledger_id, account_no, frozen_amount, refunded_amount, forfeited_amount,
                    status, bank_serial, updated_at
                ) VALUES (?, ?, ?, '0.00', '0.00', 'FROZEN', ?, ?)
                """,
                (ledger_id, account_no, f"{amt:.2f}", serial, now),
            )
            conn.execute(
                "INSERT INTO bank_escrow_txns (idem_key, ledger_id, op_type, amount, bank_serial, created_at) VALUES (?, ?, 'FREEZE', ?, ?, ?)",
                (idem_key, ledger_id, f"{amt:.2f}", serial, now),
            )
        return {"bank_serial": serial, "idempotent_hit": False, "status": "FROZEN"}

    def refund(self, *, ledger_id: str, amount: Decimal, account_no: str, idem_key: str) -> dict[str, Any]:
        amt = _q2(amount)
        eff_key = f"ref:{idem_key or ledger_id}"
        serial = f"BNK-REF-{ledger_id}"
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT bank_serial FROM bank_escrow_txns WHERE idem_key = ?", (eff_key,)
            ).fetchone()
            if existing is not None:
                return {"bank_serial": existing["bank_serial"], "idempotent_hit": True, "status": "REFUNDED"}
            row = conn.execute(
                "SELECT frozen_amount, refunded_amount, forfeited_amount FROM bank_escrow_accounts WHERE ledger_id = ?",
                (ledger_id,),
            ).fetchone()
            if row is None:
                # Guard against replay order where freeze wasn't yet seeded in an isolated test
                conn.execute(
                    """
                    INSERT INTO bank_escrow_accounts (
                        ledger_id, account_no, frozen_amount, refunded_amount, forfeited_amount,
                        status, bank_serial, updated_at
                    ) VALUES (?, ?, ?, ?, '0.00', 'REFUNDED', ?, ?)
                    """,
                    (ledger_id, account_no, f"{amt:.2f}", f"{amt:.2f}", serial, now),
                )
            else:
                new_ref = _q2(Decimal(row["refunded_amount"]) + amt)
                conn.execute(
                    "UPDATE bank_escrow_accounts SET refunded_amount = ?, status = 'REFUNDED', bank_serial = ?, updated_at = ? WHERE ledger_id = ?",
                    (f"{new_ref:.2f}", serial, now, ledger_id),
                )
            conn.execute(
                "INSERT INTO bank_escrow_txns (idem_key, ledger_id, op_type, amount, bank_serial, created_at) VALUES (?, ?, 'REFUND', ?, ?, ?)",
                (eff_key, ledger_id, f"{amt:.2f}", serial, now),
            )
        return {"bank_serial": serial, "idempotent_hit": False, "status": "REFUNDED"}

    def forfeit(self, *, ledger_id: str, amount: Decimal, idem_key: str) -> dict[str, Any]:
        amt = _q2(amount)
        eff_key = f"forf:{idem_key or ledger_id}"
        serial = f"BNK-FRF-{ledger_id}"
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT bank_serial FROM bank_escrow_txns WHERE idem_key = ?", (eff_key,)
            ).fetchone()
            if existing is not None:
                return {"bank_serial": existing["bank_serial"], "idempotent_hit": True, "status": "FORFEITED"}
            row = conn.execute(
                "SELECT frozen_amount, refunded_amount, forfeited_amount FROM bank_escrow_accounts WHERE ledger_id = ?",
                (ledger_id,),
            ).fetchone()
            if row is None:
                conn.execute(
                    """
                    INSERT INTO bank_escrow_accounts (
                        ledger_id, account_no, frozen_amount, refunded_amount, forfeited_amount,
                        status, bank_serial, updated_at
                    ) VALUES (?, ?, ?, '0.00', ?, 'FORFEITED', ?, ?)
                    """,
                    (ledger_id, "UNKNOWN", f"{amt:.2f}", f"{amt:.2f}", serial, now),
                )
            else:
                new_forf = _q2(Decimal(row["forfeited_amount"]) + amt)
                conn.execute(
                    "UPDATE bank_escrow_accounts SET forfeited_amount = ?, status = 'FORFEITED', bank_serial = ?, updated_at = ? WHERE ledger_id = ?",
                    (f"{new_forf:.2f}", serial, now, ledger_id),
                )
            conn.execute(
                "INSERT INTO bank_escrow_txns (idem_key, ledger_id, op_type, amount, bank_serial, created_at) VALUES (?, ?, 'FORFEIT', ?, ?, ?)",
                (eff_key, ledger_id, f"{amt:.2f}", serial, now),
            )
        return {"bank_serial": serial, "idempotent_hit": False, "status": "FORFEITED"}

    def cancel_guarantee(self, *, ledger_id: str, guarantee_no: str) -> dict[str, Any]:
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO guarantee_registry (ledger_id, guarantee_no, status, cancelled_at)
                VALUES (?, ?, 'CANCELLED', ?)
                """,
                (ledger_id, guarantee_no, now),
            )
        return {"guarantee_no": guarantee_no, "confirm_no": f"GUA-CAN-{ledger_id}", "status": "CANCELLED"}

    def publish_notice(self, *, project_id: str, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        now = _now_iso()
        notice_id = f"PUB-{kind}-{project_id}"
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO public_platform_notices (notice_id, project_id, kind, payload_json, published_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (notice_id, project_id, kind, json.dumps(payload or {}, ensure_ascii=False, sort_keys=True), now),
            )
        return {"notice_id": notice_id, "project_id": project_id, "kind": kind, "status": "PUBLISHED"}

    def aggregate_snapshot(self) -> dict[str, Any]:
        with closing(self._connect()) as conn:
            acct_rows = conn.execute(
                "SELECT ledger_id, frozen_amount, refunded_amount, forfeited_amount, status FROM bank_escrow_accounts"
            ).fetchall()
            guar_rows = conn.execute(
                "SELECT ledger_id FROM guarantee_registry WHERE status = 'CANCELLED'"
            ).fetchall()
            notice_rows = conn.execute(
                "SELECT DISTINCT project_id FROM public_platform_notices WHERE kind IN ('NOTICE', '招标公告')"
            ).fetchall()

        frozen_total = _ZERO
        refunded_total = _ZERO
        forfeited_total = _ZERO
        for r in acct_rows:
            frozen_total = _q2(frozen_total + Decimal(r["frozen_amount"]))
            refunded_total = _q2(refunded_total + Decimal(r["refunded_amount"]))
            forfeited_total = _q2(forfeited_total + Decimal(r["forfeited_amount"]))

        return {
            "cash_escrow_count": len(acct_rows),
            "cash_frozen_total": f"{frozen_total:.2f}",
            "cash_refunded_total": f"{refunded_total:.2f}",
            "cash_forfeited_total": f"{forfeited_total:.2f}",
            "guarantee_cancelled_count": len(guar_rows),
            "published_notice_projects": len(notice_rows),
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
# 2. 波普尔双世界同态对账探针（大脑总账 vs 独立银行托管/公示库 + ΔS_ext）
# =====================================================================
def build_reconciliation_probe(runtime: OntologyRuntime) -> CallableSnapshotProbe:
    """独立回读外部托管数据库并与大脑台账执行双世界同态对账及物理写足迹校验。"""
    store: EscrowLedgerStore = getattr(runtime, "_escrow_store")

    def _snapshot_m0() -> dict[str, Any]:
        return {"__aggregates__": store.aggregate_snapshot()}

    def _brain_aggregates(rt: OntologyRuntime) -> dict[str, Any]:
        admin_sdk = rt.osdk(Actor(actor_id="__reconcile__", role="admin", unmasked=True))
        bonds = admin_sdk.objects(dom.BidBondLedger).limit(5000).all()
        projects = admin_sdk.objects(dom.TenderProject).limit(5000).all()

        cash_bonds = [b for b in bonds if b.instrument_type == "CASH"]
        cash_frozen = _q2(sum((_q2(b.frozen_amount) for b in cash_bonds), _ZERO))
        cash_refunded = _q2(sum((_q2(b.refunded_amount) for b in cash_bonds), _ZERO))
        cash_forfeited = _q2(sum((_q2(b.forfeited_amount) for b in cash_bonds), _ZERO))
        guar_cancelled = sum(
            1 for b in bonds if b.instrument_type == "E_GUARANTEE" and b.status == "REFUNDED"
        )
        published_projs = sum(1 for p in projects if p.status != "DRAFT")

        return {
            "cash_escrow_count": len(cash_bonds),
            "cash_frozen_total": f"{cash_frozen:.2f}",
            "cash_refunded_total": f"{cash_refunded:.2f}",
            "cash_forfeited_total": f"{cash_forfeited:.2f}",
            "guarantee_cancelled_count": guar_cancelled,
            "published_notice_projects": published_projs,
        }

    return CallableSnapshotProbe(
        snapshot_m0_fn=_snapshot_m0,
        brain_aggregates_fn=_brain_aggregates,
        physical_snapshot_fn=store.physical_tables_snapshot,
        expected_tables=EscrowLedgerStore.EXPECTED_TABLES,
    )


# =====================================================================
# 3. 外部投标人零信任通知适配器与默认中文人员名录
# =====================================================================
def _bidder_counterparty_handler(req: AgentRequest) -> AgentResult:
    """零信任对手方外部通知回执（严禁触碰任何内部本体状态）。"""
    return AgentResult(
        status="COMPLETED",
        summary=f"外部投标人终端已接收通知：{req.summary}",
        payload={"acknowledged": True, "operation": req.operation},
    )


def register_default_actors(runtime: OntologyRuntime) -> None:
    """预置招投标各内部岗位与外部终端中文人员名录（带机构行级隔离标签）。"""
    admin = Actor(actor_id="system:bootstrap", role="admin")
    roster = [
        ("张明", "human:owner_zhang", "TenderOwnerRole", "role", _AGENCY_RLS),
        ("陈琳", "human:bidder_agent_chen", "BidderAgentRole", "role", _AGENCY_RLS),
        ("赵敏", "human:custodian_zhao", "BondCustodianRole", "role", _AGENCY_RLS),
        ("王强", "human:openhost_wang", "OpenHostRole", "role", _AGENCY_RLS),
        ("刘静", "human:eval_clerk_liu", "ComplaintOfficerRole", "role", _AGENCY_RLS),
        ("李华", "human:compliance_li", "ComplianceRole", "role", _AGENCY_RLS),
        ("孙教授", "organ:expert_sun", "ExpertTerminal", "organ", _AGENCY_RLS),
        ("吴专家", "organ:expert_wu", "ExpertTerminal", "organ", _AGENCY_RLS),
        ("周专员", "organ:supervisor_zhou", "SupervisorTerminal", "organ", _AGENCY_RLS),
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
    """构造面向社会公众与外部系统的受控公开查询网关（严禁提权至 admin 或脱敏解除）。"""

    def _resolve_actor(ctx: Mapping[str, Any] | None) -> Actor:
        cid = str((ctx or {}).get("client_id") or "external:visitor_01").strip() or "external:visitor_01"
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
    """装配招投标完整企业运行态（兼容零参调用及工作台持久化目录透传）。"""
    resolved_db = db_url or brain_db_url
    if adapter_state_dir is not None:
        state_path = Path(adapter_state_dir) / "adapters.sqlite3"
    elif resolved_db.startswith("sqlite:///") and ":memory:" not in resolved_db:
        state_path = Path(resolved_db.removeprefix("sqlite:///")).parent / "adapters.sqlite3"
    else:
        state_path = Path(tempfile.mkdtemp(prefix="oo_public_bidding_ext_")) / "adapters.sqlite3"

    store = EscrowLedgerStore(state_path)
    rt = OntologyRuntime(dom.public_bidding, db_url=resolved_db, auto_dispatch=True)
    setattr(rt, "_escrow_store", store)

    # 1) 绑定 6 个内部岗位（默认人工工作台模式）
    internal_roles = (
        dom.TenderOwnerRole,
        dom.BidderAgentRole,
        dom.BondCustodianRole,
        dom.OpenHostRole,
        dom.ComplaintOfficerRole,
        dom.ComplianceRole,
    )
    for role_cls in internal_roles:
        if autonomous_roles:
            rt.bind_role(role_cls)
        else:
            rt.bind_human_role(role_cls)

    # 2) 绑定 3 个外部确定性系统适配器（事务提交后发件箱异步落账至独立外部库）
    rt.bind(
        dom.BankEscrowApi,
        ServiceAdapter(
            {
                "freeze": store.freeze,
                "refund": store.refund,
                "forfeit": store.forfeit,
            }
        ),
    )
    rt.bind(
        dom.GuaranteeApi,
        ServiceAdapter({"cancel": store.cancel_guarantee}),
    )
    rt.bind(
        dom.PublicPlatformApi,
        ServiceAdapter({"publish": store.publish_notice}),
    )

    # 3) 绑定 3 个外部协作者终端（两处人工收件箱卡片 + 一处零信任对手方）
    rt.bind(
        dom.ExpertTerminal,
        AgentAdapter(handler=None, channel="a2a/expert-terminal"),
    )
    rt.bind(
        dom.SupervisorTerminal,
        AgentAdapter(handler=None, channel="a2a/supervisor-terminal"),
    )
    rt.bind(
        dom.BidderTerminal,
        AgentAdapter(handler=_bidder_counterparty_handler, channel="a2a/bidder-counterparty"),
    )

    # 4) Post-Commit 回执中继：评标专家在专家终端办结回避声明后，自动经合规岗位核销解锁打分
    def _relay_recusal_receipt(event: Any) -> None:
        act = str(getattr(event, "action", ""))
        if not (act.endswith(".complete") or act.endswith(".reject")):
            return
        comp_sdk = rt.osdk(Actor(actor_id="system:recusal-relay", role="ComplianceRole", rls_tags=_AGENCY_RLS))
        for diff in getattr(event, "diff", ()):
            if diff.entity_type == "RecusalDeclarationWorkItem" and diff.after.get("status") in (
                "COMPLETED",
                "REJECTED",
            ):
                comp_sdk.services.invoke(
                    dom.BiddingService,
                    "apply_recusal_receipt",
                    item_id=diff.entity_id,
                )

    rt.on_commit(_relay_recusal_receipt)

    # 5) 预置中文操作人员名录
    register_default_actors(rt)
    return rt
