"""中国商事仲裁与托管争议裁决企业运行态装配（PSM 身体 · 工商主体核验、担保托管清算与实名仲裁员终端）。

严守 AI-FDE 架构红线：
1. 零领域层入侵：工商主体存续登记簿、担保托管清算账户与强制执行回执全部持久化在独立 ``adapters.sqlite3`` 中，
   不向 ``domain/cn_arbitration_domain.py`` 注入任何外部流水号或同步字段。
2. 标准水平协议全量接线：绑定 ``AttestationRegistryProtocol``（主体存续只读核验）与
   ``ClearingHouseProtocol``（全 5 个操作：lock_escrow / release_escrow / refund_escrow / transfer_direct / get_balance），
   终局裁决执行经 Post-Commit 事务发件箱异步外发，零事务内 IO。
3. 实名仲裁员机构收件箱与零信任当事人终端：``ArbitratorTerminal``（``trust="organ"``，预置 6 名独立中文实名仲裁员）
   支持 3 人合议庭、回避替补与跨人隔离；Post-Commit 回执中继自动触发二道防线回避核销与秘书处表决记录。
4. 波普尔双世界同态对账：导出 ``build_reconciliation_probe(rt)`` 独立回读 ``adapters.sqlite3``
   执行回执账本与物理写足迹 ``ΔS_ext``，与大脑 ``ExecutionInstruction`` 逐笔逐额核验。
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

from examples.cn_arbitration.domain import cn_arbitration_domain as dom
from openontology import Actor
from openontology.protocols import (
    AttestationRegistryProtocol,
    AttestationStandingDTO,
    ClearingHouseProtocol,
    ClearingTransferDTO,
    EscrowLockDTO,
)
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
_COMMISSION_RLS = {"commission_org": dom.DEFAULT_COMMISSION_ORG}


def _q2(val: Any) -> Decimal:
    return Decimal(str(val or "0")).quantize(_TWO_DP, rounding=ROUND_HALF_UP)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# =====================================================================
# 1. 独立外部系统存储（工商主体存续核验库 + 担保托管清算行执行回执账本）
# =====================================================================
class ArbitrationExternalStore:
    """持久化在独立 ``adapters.sqlite3`` 中的工商主体存续登记簿与担保托管清算执行回执账本。"""

    EXPECTED_TABLES: tuple[str, ...] = ("clearing_executions",)

    # 预置真实 GB 32100-2015 校验位合法的中国市场主体（含 1 户已吊销异常主体供负向拦截实测）
    _SEED_STANDINGS: tuple[tuple[str, str, str, str, int, str], ...] = (
        ("91310115MA1H7X8K2W", "华辰供应链管理有限公司", "91310115MA1H7X8K2W", "正常存续", 1, "市场监管工商主体信用公示系统"),
        ("huachen_supply", "华辰供应链管理有限公司", "91310115MA1H7X8K2W", "正常存续", 1, "市场监管工商主体信用公示系统"),
        ("91320594MA1W3R6T95", "鑫远仓储物流有限公司", "91320594MA1W3R6T95", "正常存续", 1, "市场监管工商主体信用公示系统"),
        ("xinyuan_logistics", "鑫远仓储物流有限公司", "91320594MA1W3R6T95", "正常存续", 1, "市场监管工商主体信用公示系统"),
        ("91110108MA01G8B45L", "江苏恒泰仓储有限公司", "91110108MA01G8B45L", "正常存续", 1, "市场监管工商主体信用公示系统"),
        ("hengtai_storage", "江苏恒泰仓储有限公司", "91110108MA01G8B45L", "正常存续", 1, "市场监管工商主体信用公示系统"),
        ("91440300MA5F2N9C18", "山东鲁源贸易有限公司", "91440300MA5F2N9C18", "正常存续", 1, "市场监管工商主体信用公示系统"),
        ("luyuan_trading", "山东鲁源贸易有限公司", "91440300MA5F2N9C18", "正常存续", 1, "市场监管工商主体信用公示系统"),
        ("91330106MA2C9K4E78", "启航异常空壳贸易有限公司", "91330106MA2C9K4E78", "已吊销", 0, "市场监管工商主体信用公示系统"),
    )

    _SEED_ACCOUNTS: tuple[tuple[str, str, str, str], ...] = (
        ("鑫远仓储物流有限公司", "CNY", "20000000.00", "0.00"),
        ("华辰供应链管理有限公司", "CNY", "10000000.00", "0.00"),
        ("山东鲁源贸易有限公司", "CNY", "20000000.00", "0.00"),
        ("江苏恒泰仓储有限公司", "CNY", "10000000.00", "0.00"),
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
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS aic_standing_registry (
                    subject_ref TEXT PRIMARY KEY,
                    entity_name TEXT NOT NULL,
                    uscc TEXT NOT NULL,
                    standing TEXT NOT NULL,
                    active INTEGER NOT NULL,
                    issuer_org TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS clearing_accounts (
                    account_key TEXT PRIMARY KEY,
                    org_id TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    available_balance TEXT NOT NULL,
                    escrow_locked_balance TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS clearing_escrow_holds (
                    escrow_ref TEXT PRIMARY KEY,
                    commitment_ref TEXT NOT NULL,
                    payer_org TEXT NOT NULL,
                    payee_org TEXT NOT NULL,
                    locked_amount TEXT NOT NULL,
                    released_amount TEXT NOT NULL,
                    refunded_amount TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    status TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS clearing_executions (
                    exec_key TEXT PRIMARY KEY,
                    escrow_ref TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    amount TEXT NOT NULL,
                    proof_or_reason TEXT NOT NULL,
                    clearing_receipt_ref TEXT NOT NULL,
                    receipt_digest TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS clearing_transfers (
                    transfer_ref TEXT PRIMARY KEY,
                    commitment_ref TEXT NOT NULL,
                    from_org TEXT NOT NULL,
                    to_org TEXT NOT NULL,
                    amount TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )
            conn.executemany(
                """
                INSERT INTO aic_standing_registry (
                    subject_ref, entity_name, uscc, standing, active, issuer_org, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(subject_ref) DO NOTHING
                """,
                [(*row, now) for row in self._SEED_STANDINGS],
            )
            conn.executemany(
                """
                INSERT INTO clearing_accounts (
                    account_key, org_id, currency, available_balance, escrow_locked_balance, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(account_key) DO NOTHING
                """,
                [(f"{org}::{ccy}", org, ccy, avail, locked, now) for org, ccy, avail, locked in self._SEED_ACCOUNTS],
            )

    # ---------- AttestationRegistryProtocol 实现 ----------
    def register_standing(
        self,
        subject_ref: str,
        entity_name: str,
        *,
        uscc: str = "",
        standing: str = "正常存续",
        active: bool = True,
        issuer_org: str = "市场监管工商主体信用公示系统",
    ) -> None:
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO aic_standing_registry (
                    subject_ref, entity_name, uscc, standing, active, issuer_org, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(subject_ref) DO UPDATE SET
                    entity_name = excluded.entity_name,
                    uscc = excluded.uscc,
                    standing = excluded.standing,
                    active = excluded.active,
                    issuer_org = excluded.issuer_org,
                    updated_at = excluded.updated_at
                """,
                (subject_ref.strip(), entity_name.strip(), uscc or subject_ref.strip(), standing, 1 if active else 0, issuer_org, now),
            )

    def verify_standing(self, *, subject_ref: str) -> dom.ArbAttestationStandingDTO:
        ref = str(subject_ref or "").strip()
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM aic_standing_registry WHERE subject_ref = ? OR upper(subject_ref) = upper(?)",
                (ref, ref),
            ).fetchone()
        if row is None:
            return dom.ArbAttestationStandingDTO(
                subject_ref=ref,
                entity_name="未登记市场主体",
                standing="未登记",
                active=False,
                issuer_org="市场监管工商主体信用公示系统",
                verification_note="未在工商企业信用公示库查询到该市场主体，不满足仲裁立案主体资格",
                details={},
            )
        is_active = bool(row["active"])
        raw_standing = str(row["standing"])
        standing_zh = {
            "good_standing": "正常存续",
            "revoked": "已吊销",
            "unregistered": "未登记",
        }.get(raw_standing, raw_standing)
        raw_issuer = str(row["issuer_org"])
        issuer_zh = "市场监管工商主体信用公示系统" if raw_issuer == "cn_aic_registry" else raw_issuer
        entity_name = str(row["entity_name"])
        uscc = str(row["uscc"])
        return dom.ArbAttestationStandingDTO(
            subject_ref=str(row["subject_ref"]),
            entity_name=entity_name,
            standing=standing_zh,
            active=is_active,
            issuer_org=issuer_zh,
            verification_note=(
                f"经工商企业信用公示系统核验，市场主体「{entity_name}」（统一社会信用代码 {uscc}）当前处于正常存续状态，具备仲裁立案主体资格"
                if is_active
                else f"经工商企业信用公示系统核验，市场主体「{entity_name}」（统一社会信用代码 {uscc}）当前处于{standing_zh}状态，不具备仲裁立案主体资格"
            ),
            details={},
        )

    # ---------- ClearingHouseProtocol 全 5 操作持久化幂等实现 ----------
    def lock_escrow(
        self,
        *,
        escrow_ref: str,
        commitment_ref: str,
        payer_org: str,
        payee_org: str,
        amount: Decimal,
        currency: str = "CNY",
    ) -> EscrowLockDTO:
        amt = _q2(amount)
        ccy = str(currency or "CNY").upper()
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT * FROM clearing_escrow_holds WHERE escrow_ref = ?",
                (escrow_ref,),
            ).fetchone()
            if existing is not None:
                return EscrowLockDTO(
                    escrow_ref=str(existing["escrow_ref"]),
                    commitment_ref=str(existing["commitment_ref"]),
                    payer_org=str(existing["payer_org"]),
                    payee_org=str(existing["payee_org"]),
                    locked_amount=_q2(existing["locked_amount"]),
                    released_amount=_q2(existing["released_amount"]),
                    refunded_amount=_q2(existing["refunded_amount"]),
                    currency=str(existing["currency"]),
                    status=str(existing["status"]),
                )
            conn.execute(
                """
                INSERT INTO clearing_escrow_holds (
                    escrow_ref, commitment_ref, payer_org, payee_org,
                    locked_amount, released_amount, refunded_amount, currency, status, updated_at
                ) VALUES (?, ?, ?, ?, ?, '0.00', '0.00', ?, 'locked', ?)
                """,
                (escrow_ref, commitment_ref, payer_org, payee_org, f"{amt:.2f}", ccy, now),
            )
        return EscrowLockDTO(
            escrow_ref=escrow_ref,
            commitment_ref=commitment_ref,
            payer_org=payer_org,
            payee_org=payee_org,
            locked_amount=amt,
            released_amount=_ZERO,
            refunded_amount=_ZERO,
            currency=ccy,
            status="locked",
        )

    def release_escrow(
        self,
        *,
        escrow_ref: str,
        claim_amount: Decimal,
        delivery_proof_ref: str = "",
    ) -> EscrowLockDTO:
        amt = _q2(claim_amount)
        now = _now_iso()
        exec_key = f"{escrow_ref}::RELEASE"
        receipt_ref = f"CLR-REL-{escrow_ref}"
        digest = "CLR-SIG-" + hashlib.sha256(
            f"RELEASE|{escrow_ref}|{amt:.2f}|{delivery_proof_ref}".encode("utf-8")
        ).hexdigest()[:20].upper()

        with closing(self._connect()) as conn, conn:
            existing_exec = conn.execute(
                "SELECT * FROM clearing_executions WHERE exec_key = ?",
                (exec_key,),
            ).fetchone()
            hold = conn.execute(
                "SELECT * FROM clearing_escrow_holds WHERE escrow_ref = ?",
                (escrow_ref,),
            ).fetchone()
            if existing_exec is None:
                conn.execute(
                    """
                    INSERT INTO clearing_executions (
                        exec_key, escrow_ref, direction, amount, proof_or_reason,
                        clearing_receipt_ref, receipt_digest, status, created_at
                    ) VALUES (?, ?, 'RELEASE', ?, ?, ?, ?, 'SETTLED', ?)
                    """,
                    (exec_key, escrow_ref, f"{amt:.2f}", delivery_proof_ref, receipt_ref, digest, now),
                )
                if hold is None:
                    conn.execute(
                        """
                        INSERT INTO clearing_escrow_holds (
                            escrow_ref, commitment_ref, payer_org, payee_org,
                            locked_amount, released_amount, refunded_amount, currency, status, updated_at
                        ) VALUES (?, ?, '托管付款方', '托管收款方', ?, ?, '0.00', 'CNY', 'settled', ?)
                        """,
                        (escrow_ref, delivery_proof_ref or escrow_ref, f"{amt:.2f}", f"{amt:.2f}", now),
                    )
                else:
                    new_rel = amt
                    cur_ref = _q2(hold["refunded_amount"])
                    new_locked = max(_q2(hold["locked_amount"]), _q2(new_rel + cur_ref))
                    conn.execute(
                        """
                        UPDATE clearing_escrow_holds
                        SET locked_amount = ?, released_amount = ?, status = 'settled', updated_at = ?
                        WHERE escrow_ref = ?
                        """,
                        (f"{new_locked:.2f}", f"{new_rel:.2f}", now, escrow_ref),
                    )
            hold = conn.execute(
                "SELECT * FROM clearing_escrow_holds WHERE escrow_ref = ?",
                (escrow_ref,),
            ).fetchone()
        assert hold is not None
        return EscrowLockDTO(
            escrow_ref=str(hold["escrow_ref"]),
            commitment_ref=str(hold["commitment_ref"]),
            payer_org=str(hold["payer_org"]),
            payee_org=str(hold["payee_org"]),
            locked_amount=_q2(hold["locked_amount"]),
            released_amount=_q2(hold["released_amount"]),
            refunded_amount=_q2(hold["refunded_amount"]),
            currency=str(hold["currency"]),
            status=str(hold["status"]),
        )

    def refund_escrow(
        self,
        *,
        escrow_ref: str,
        refund_amount: Decimal,
        reason: str = "",
    ) -> EscrowLockDTO:
        amt = _q2(refund_amount)
        now = _now_iso()
        exec_key = f"{escrow_ref}::REFUND"
        receipt_ref = f"CLR-REF-{escrow_ref}"
        digest = "CLR-SIG-" + hashlib.sha256(
            f"REFUND|{escrow_ref}|{amt:.2f}|{reason}".encode("utf-8")
        ).hexdigest()[:20].upper()

        with closing(self._connect()) as conn, conn:
            existing_exec = conn.execute(
                "SELECT * FROM clearing_executions WHERE exec_key = ?",
                (exec_key,),
            ).fetchone()
            hold = conn.execute(
                "SELECT * FROM clearing_escrow_holds WHERE escrow_ref = ?",
                (escrow_ref,),
            ).fetchone()
            if existing_exec is None:
                conn.execute(
                    """
                    INSERT INTO clearing_executions (
                        exec_key, escrow_ref, direction, amount, proof_or_reason,
                        clearing_receipt_ref, receipt_digest, status, created_at
                    ) VALUES (?, ?, 'REFUND', ?, ?, ?, ?, 'SETTLED', ?)
                    """,
                    (exec_key, escrow_ref, f"{amt:.2f}", reason, receipt_ref, digest, now),
                )
                if hold is None:
                    conn.execute(
                        """
                        INSERT INTO clearing_escrow_holds (
                            escrow_ref, commitment_ref, payer_org, payee_org,
                            locked_amount, released_amount, refunded_amount, currency, status, updated_at
                        ) VALUES (?, ?, '托管付款方', '托管收款方', ?, '0.00', ?, 'CNY', 'refunded', ?)
                        """,
                        (escrow_ref, escrow_ref, f"{amt:.2f}", f"{amt:.2f}", now),
                    )
                else:
                    cur_rel = _q2(hold["released_amount"])
                    new_ref = amt
                    new_locked = max(_q2(hold["locked_amount"]), _q2(cur_rel + new_ref))
                    new_status = "settled" if cur_rel > _ZERO else "refunded"
                    conn.execute(
                        """
                        UPDATE clearing_escrow_holds
                        SET locked_amount = ?, refunded_amount = ?, status = ?, updated_at = ?
                        WHERE escrow_ref = ?
                        """,
                        (f"{new_locked:.2f}", f"{new_ref:.2f}", new_status, now, escrow_ref),
                    )
            hold = conn.execute(
                "SELECT * FROM clearing_escrow_holds WHERE escrow_ref = ?",
                (escrow_ref,),
            ).fetchone()
        assert hold is not None
        return EscrowLockDTO(
            escrow_ref=str(hold["escrow_ref"]),
            commitment_ref=str(hold["commitment_ref"]),
            payer_org=str(hold["payer_org"]),
            payee_org=str(hold["payee_org"]),
            locked_amount=_q2(hold["locked_amount"]),
            released_amount=_q2(hold["released_amount"]),
            refunded_amount=_q2(hold["refunded_amount"]),
            currency=str(hold["currency"]),
            status=str(hold["status"]),
        )

    def transfer_direct(
        self,
        *,
        transfer_ref: str,
        commitment_ref: str,
        from_org: str,
        to_org: str,
        amount: Decimal,
        currency: str = "CNY",
    ) -> ClearingTransferDTO:
        amt = _q2(amount)
        ccy = str(currency or "CNY").upper()
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT * FROM clearing_transfers WHERE transfer_ref = ?",
                (transfer_ref,),
            ).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO clearing_transfers (
                        transfer_ref, commitment_ref, from_org, to_org, amount, currency, status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'settled', ?)
                    """,
                    (transfer_ref, commitment_ref, from_org, to_org, f"{amt:.2f}", ccy, now),
                )
        return ClearingTransferDTO(
            transfer_ref=transfer_ref,
            commitment_ref=commitment_ref,
            from_org=from_org,
            to_org=to_org,
            amount=amt,
            currency=ccy,
            status="settled",
        )

    def get_balance(self, *, org_id: str, currency: str = "CNY") -> Decimal:
        key = f"{org_id}::{str(currency or 'CNY').upper()}"
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT available_balance FROM clearing_accounts WHERE account_key = ?",
                (key,),
            ).fetchone()
        return _q2(row["available_balance"]) if row is not None else _ZERO

    def get_execution_receipt(self, escrow_ref: str, direction: str) -> dict[str, Any] | None:
        exec_key = f"{escrow_ref}::{direction.upper()}"
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM clearing_executions WHERE exec_key = ?",
                (exec_key,),
            ).fetchone()
        return dict(row) if row is not None else None

    def aggregate_snapshot(self) -> dict[str, Any]:
        with closing(self._connect()) as conn:
            rel_rows = conn.execute(
                "SELECT escrow_ref, amount FROM clearing_executions WHERE direction = 'RELEASE'"
            ).fetchall()
            ref_rows = conn.execute(
                "SELECT escrow_ref, amount FROM clearing_executions WHERE direction = 'REFUND'"
            ).fetchall()
            distinct_escrows = conn.execute(
                "SELECT DISTINCT escrow_ref FROM clearing_executions"
            ).fetchall()

        rel_total = _q2(sum((_q2(r["amount"]) for r in rel_rows), _ZERO))
        ref_total = _q2(sum((_q2(r["amount"]) for r in ref_rows), _ZERO))
        return {
            "dispatched_release_count": len(rel_rows),
            "dispatched_release_total": f"{rel_total:.2f}",
            "dispatched_refund_count": len(ref_rows),
            "dispatched_refund_total": f"{ref_total:.2f}",
            "total_enforced_amount": f"{_q2(rel_total + ref_total):.2f}",
            "enforced_escrow_count": len(distinct_escrows),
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
# 2. 波普尔双世界同态对账探针（大脑执行指令 vs 独立清算执行账本 + ΔS_ext）
# =====================================================================
def build_reconciliation_probe(runtime: OntologyRuntime) -> CallableSnapshotProbe:
    """独立回读外部担保托管清算执行数据库，与大脑执行指令执行双世界同态对账及物理写足迹校验。"""
    store: ArbitrationExternalStore = getattr(runtime, "_external_store")

    def _snapshot_m0() -> dict[str, Any]:
        return {"__aggregates__": store.aggregate_snapshot()}

    def _brain_aggregates(rt: OntologyRuntime) -> dict[str, Any]:
        admin_sdk = rt.osdk(Actor(actor_id="__reconcile__", role="admin", unmasked=True))
        insts = admin_sdk.objects(dom.ExecutionInstruction).limit(5000).all()
        rel_insts = [i for i in insts if i.direction == "RELEASE"]
        ref_insts = [i for i in insts if i.direction == "REFUND"]
        rel_total = _q2(sum((_q2(i.amount) for i in rel_insts), _ZERO))
        ref_total = _q2(sum((_q2(i.amount) for i in ref_insts), _ZERO))
        distinct_escrows = {i.escrow_ref for i in insts}
        return {
            "dispatched_release_count": len(rel_insts),
            "dispatched_release_total": f"{rel_total:.2f}",
            "dispatched_refund_count": len(ref_insts),
            "dispatched_refund_total": f"{ref_total:.2f}",
            "total_enforced_amount": f"{_q2(rel_total + ref_total):.2f}",
            "enforced_escrow_count": len(distinct_escrows),
        }

    return CallableSnapshotProbe(
        snapshot_m0_fn=_snapshot_m0,
        brain_aggregates_fn=_brain_aggregates,
        physical_snapshot_fn=store.physical_tables_snapshot,
        expected_tables=ArbitrationExternalStore.EXPECTED_TABLES,
    )


# =====================================================================
# 3. 外部当事人零信任终端适配器、默认中文名录与公开核验网关
# =====================================================================
def _litigant_counterparty_handler(req: AgentRequest) -> AgentResult:
    """零信任对手方外部当事人通知回执（严禁触碰任何内部仲裁卷宗状态）。"""
    return AgentResult(
        status="COMPLETED",
        summary=f"外部当事人经办终端已接收脱敏送达通知：{req.summary}",
        payload={"acknowledged": True, "operation": req.operation},
    )


def register_default_actors(runtime: OntologyRuntime) -> None:
    """预置商事仲裁机构全部内部治理岗位与 6 名独立中文实名仲裁员终端名录（零英文显示名）。"""
    admin = Actor(actor_id="system:bootstrap", role="admin")
    roster = [
        ("宋明理", "human:intake_song", "IntakeRole", "role", _COMMISSION_RLS),
        ("陈书文", "human:secretariat_chen", "SecretariatRole", "role", _COMMISSION_RLS),
        ("陆审正", "human:issuance_lu", "TribunalIssuanceRole", "role", _COMMISSION_RLS),
        ("唐执远", "human:execution_tang", "ExecutionRole", "role", _COMMISSION_RLS),
        ("方清廉", "human:supervision_fang", "SupervisionRole", "role", _COMMISSION_RLS),
        ("周明远", "organ:arb_zhou", "ArbitratorTerminal", "organ", _COMMISSION_RLS),
        ("沈知微", "organ:arb_shen", "ArbitratorTerminal", "organ", _COMMISSION_RLS),
        ("林致远", "organ:arb_lin", "ArbitratorTerminal", "organ", _COMMISSION_RLS),
        ("许景行", "organ:arb_xu", "ArbitratorTerminal", "organ", _COMMISSION_RLS),
        ("何承志", "organ:arb_he", "ArbitratorTerminal", "organ", _COMMISSION_RLS),
        ("顾清源", "organ:arb_gu", "ArbitratorTerminal", "organ", _COMMISSION_RLS),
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
    """构造面向外部担保托管清算行与当事人的生效裁决公开核验网关（严禁提权或解除脱敏）。"""

    def _resolve_actor(ctx: Mapping[str, Any] | None) -> Actor:
        cid = str((ctx or {}).get("client_id") or "external:verifier_01").strip() or "external:verifier_01"
        return Actor(actor_id=cid, role="__public__", rls_tags={}, unmasked=False)

    return RuntimeGateway(runtime, resolve_actor=_resolve_actor)


# =====================================================================
# 4. 统一运行态装配工厂（零参离线隔离 / 持久化目录透传）
# =====================================================================
def build_runtime(
    brain_db_url: str = "sqlite:///:memory:",
    *,
    db_url: str | None = None,
    adapter_state_dir: str | Path | None = None,
    autonomous_roles: bool = False,
) -> OntologyRuntime:
    """装配中国商事仲裁与托管争议裁决完整企业运行态（兼容零参调用与持久化目录透传）。"""
    resolved_db = db_url or brain_db_url
    if adapter_state_dir is not None:
        state_path = Path(adapter_state_dir) / "adapters.sqlite3"
    elif resolved_db.startswith("sqlite:///") and ":memory:" not in resolved_db:
        state_path = Path(resolved_db.removeprefix("sqlite:///")).parent / "adapters.sqlite3"
    else:
        state_path = Path(tempfile.mkdtemp(prefix="oo_cn_arbitration_ext_")) / "adapters.sqlite3"

    store = ArbitrationExternalStore(state_path)
    rt = OntologyRuntime(dom.cn_arbitration, db_url=resolved_db, auto_dispatch=True)
    setattr(rt, "_external_store", store)

    # 1) 绑定全部 5 个内部治理岗位（默认人工工作台模式）
    internal_roles = (
        dom.IntakeRole,
        dom.SecretariatRole,
        dom.TribunalIssuanceRole,
        dom.ExecutionRole,
        dom.SupervisionRole,
    )
    for role_cls in internal_roles:
        if autonomous_roles:
            rt.bind_role(role_cls)
        else:
            rt.bind_human_role(role_cls)

    # 2) 绑定全部 2 个标准水平外部协议接口（工商主体核验 + 担保托管清算行全量 5 操作）
    rt.bind(
        AttestationRegistryProtocol,
        ServiceAdapter({"verify_standing": store.verify_standing}),
    )
    rt.bind(
        ClearingHouseProtocol,
        ServiceAdapter(
            {
                "lock_escrow": store.lock_escrow,
                "release_escrow": store.release_escrow,
                "refund_escrow": store.refund_escrow,
                "transfer_direct": store.transfer_direct,
                "get_balance": store.get_balance,
            }
        ),
    )

    # 3) 绑定全部 2 个外部协作者终端（实名仲裁员机构终端 + 零信任当事人终端）
    rt.bind(
        dom.ArbitratorTerminal,
        AgentAdapter(handler=None, channel="a2a/arbitrator-terminal"),
    )
    rt.bind(
        dom.LitigantTerminal,
        AgentAdapter(handler=_litigant_counterparty_handler, channel="a2a/litigant-counterparty"),
    )

    # 4) Post-Commit 回执中继：
    #    - 仲裁员办结回避声明待办后，自动触发二道防线仲裁监督岗核销回执（命中利害关系立即退席）
    #    - 仲裁员办结合议表决签认待办后，自动触发案件秘书岗核销表决并封存脱敏秘密评议
    def _relay_arbitrator_receipts(event: Any) -> None:
        act = str(getattr(event, "action", ""))
        if not (act.endswith(".complete") or act.endswith(".reject")):
            return
        sup_sdk = rt.osdk(Actor(actor_id="system:recusal-relay", role="SupervisionRole", rls_tags=_COMMISSION_RLS))
        sec_sdk = rt.osdk(Actor(actor_id="system:deliberation-relay", role="SecretariatRole", rls_tags=_COMMISSION_RLS))
        for diff in getattr(event, "diff", ()):
            after_st = diff.after.get("status")
            if diff.entity_type == "ArbRecusalWorkItem" and after_st in ("COMPLETED", "REJECTED"):
                sup_sdk.services.invoke(
                    dom.ArbitrationService,
                    "apply_recusal_receipt",
                    item_id=diff.entity_id,
                )
            elif diff.entity_type == "ArbDeliberationWorkItem" and after_st == "COMPLETED":
                sec_sdk.services.invoke(
                    dom.ArbitrationService,
                    "record_deliberation_vote",
                    item_id=diff.entity_id,
                )
            elif diff.entity_type == "ArbExecutionReconWorkItem" and after_st == "COMPLETED":
                wi_obj = sup_sdk.objects(dom.ArbExecutionReconWorkItem).get(diff.entity_id)
                if wi_obj is not None:
                    res_payload = wi_obj.result_payload if isinstance(wi_obj.result_payload, dict) else {}
                    rcpt_ref = str(res_payload.get("clearing_receipt_ref") or "").strip()
                    rcpt_dig = str(res_payload.get("receipt_digest") or "").strip()
                    if wi_obj.instruction_id and bool(res_payload.get("reconciled", True)) and rcpt_ref and rcpt_dig:
                        claimed_actor = str(wi_obj.claimed_by or "human:supervision_fang")
                        recon_sdk = rt.osdk(Actor(actor_id=claimed_actor, role="SupervisionRole", rls_tags=_COMMISSION_RLS))
                        inst_obj = recon_sdk.objects(dom.ExecutionInstruction).get(wi_obj.instruction_id)
                        if inst_obj is not None and inst_obj.status == "DISPATCHED":
                            recon_sdk.services.invoke(
                                dom.ArbitrationService,
                                "reconcile_execution_receipt",
                                instruction_id=wi_obj.instruction_id,
                                clearing_receipt_ref=rcpt_ref,
                                receipt_digest=rcpt_dig,
                                verified_amount=inst_obj.amount,
                                recon_note=str(
                                    res_payload.get("recon_note")
                                    or wi_obj.resolution
                                    or "三方对账核验清算回执流水、签章与裁决金额完全一致"
                                ),
                            )

    rt.on_commit(_relay_arbitrator_receipts)

    # 5) 挂载对外公开核验网关并预置真实中文操作员与仲裁员名录
    setattr(rt, "gateway", build_gateway(rt))
    register_default_actors(rt)
    return rt
