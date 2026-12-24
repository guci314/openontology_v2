"""中国税务征管与数电票机构运行态装配（PSM 身体 · 清算划缴、工商核验、双世界对账与回执中继）。

严守 AI-FDE 架构红线：
1. 零领域层入侵：外部清算银行划缴流水、担保托管单与工商企业存续名录全部持久化于独立 ``adapters.sqlite3``。
2. 零事务内 IO / 零轮询：税款清分入库、稽查强制划缴与退税拨付均经 Post-Commit ServiceOutbox 异步幂等外发
   ``ClearingHouseProtocol.transfer_direct``；满期档案鉴定待办经 ``AgentAdapter`` 投递并由 Post-Commit 中继自动核销。
3. 波普尔双世界同态对账：导出 ``build_reconciliation_probe(rt)`` 独立回读 ``adapters.sqlite3`` 外部总账与物理写足迹
   ``ΔS_ext``，与大脑税单、稽查强制划缴与退税拨付总账逐项对账。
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

from examples.cn_tax_authority.domain import cn_tax_authority_domain as dom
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
    CallableSnapshotProbe,
    OntologyRuntime,
    RuntimeGateway,
    ServiceAdapter,
)

_ZERO = Decimal("0.00")
_TWO_DP = Decimal("0.01")
_BUREAU_RLS = {"tax_bureau_org": dom.DEFAULT_TAX_BUREAU_ORG}


def _q2(val: Any) -> Decimal:
    return Decimal(str(val or "0")).quantize(_TWO_DP, rounding=ROUND_HALF_UP)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _transfer_category(transfer_ref: str) -> str:
    ref = str(transfer_ref or "").upper()
    if ref.startswith("TAX-CLR-"):
        return "TAX_COLLECTION"
    if ref.startswith("AUD-LEVY-") or ref.startswith("AUD-PAY-"):
        return "AUDIT_LEVY"
    if ref.startswith("DISB-CLR-"):
        return "FISCAL_DISBURSEMENT"
    return "GENERAL"


_STANDING_ZH_MAP: dict[str, str] = {
    "good_standing": "正常存续",
    "active": "正常存续",
    "revoked": "已吊销",
    "suspended": "暂停营业",
    "unregistered": "未查得工商登记",
}
_ISSUER_ORG_ZH_MAP: dict[str, str] = {
    "cn_aic_samr": "国家市场监督管理总局",
    "samr": "国家市场监督管理总局",
}
_TREASURY_ORG_ALIASES: frozenset[str] = frozenset(
    {
        "cn_tax_authority",
        dom.DEFAULT_TAX_BUREAU_ORG,
        dom.TAX_AUTHORITY_ORG_ID,
    }
)


def _canonical_clearing_org(org_id: str) -> str:
    raw = str(org_id or "").strip()
    if raw in _TREASURY_ORG_ALIASES:
        return dom.TAX_AUTHORITY_ORG_ID
    return raw


def _format_attestation_note(details: Mapping[str, Any] | None, *, active: bool) -> str:
    if details:
        parts: list[str] = []
        for k, v in details.items():
            if v is None or v == "":
                continue
            v_str = "是" if v is True else ("否" if v is False else str(v))
            parts.append(f"{k}：{v_str}")
        if parts:
            return "；".join(parts)
    return "企业工商登记状态正常存续" if active else "未在市场监管工商名录查得该主体的有效登记记录"


# =====================================================================
# 1. 独立外部系统持久化账本（adapters.sqlite3：清算网络 + 工商存续核验）
# =====================================================================
class TaxExternalAdapterStore:
    """持久化在独立 ``adapters.sqlite3`` 中的清算银行划缴账本与工商企业存续登记名录。"""

    EXPECTED_TABLES: tuple[str, ...] = ("clearing_transfers",)

    _SEED_ATTESTATIONS: tuple[tuple[str, str, int, str, str], ...] = (
        (
            "91110105MA00A1B23X",
            "正常存续",
            1,
            "国家市场监督管理总局",
            json.dumps({"企业名称": "华夏精密制造有限公司", "登记状态": "存续（在营、开业、在册）"}, ensure_ascii=False),
        ),
        (
            "ent_huaxia_mfg",
            "正常存续",
            1,
            "国家市场监督管理总局",
            json.dumps({"企业名称": "华夏精密制造有限公司", "统一社会信用代码": "91110105MA00A1B23X"}, ensure_ascii=False),
        ),
        (
            "91310115MA1K3P987G",
            "正常存续",
            1,
            "国家市场监督管理总局",
            json.dumps({"企业名称": "东海智能装备股份有限公司", "登记状态": "存续（在营、开业、在册）"}, ensure_ascii=False),
        ),
        (
            "ent_donghai_tech",
            "正常存续",
            1,
            "国家市场监督管理总局",
            json.dumps({"企业名称": "东海智能装备股份有限公司", "统一社会信用代码": "91310115MA1K3P987G"}, ensure_ascii=False),
        ),
        (
            "91440300MA5SHELL99",
            "已吊销",
            0,
            "国家市场监督管理总局",
            json.dumps({"企业名称": "已吊销空壳贸易有限公司", "登记状态": "吊销，未注销"}, ensure_ascii=False),
        ),
    )

    _SEED_ACCOUNTS: tuple[tuple[str, str, str, str, str], ...] = (
        (f"{dom.TAX_AUTHORITY_ORG_ID}::CNY", dom.TAX_AUTHORITY_ORG_ID, "CNY", "50000000.00", "0.00"),
        ("ent_huaxia_mfg::CNY", "ent_huaxia_mfg", "CNY", "10000000.00", "0.00"),
        ("ent_donghai_tech::CNY", "ent_donghai_tech", "CNY", "10000000.00", "0.00"),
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
                CREATE TABLE IF NOT EXISTS clearing_accounts (
                    account_key TEXT PRIMARY KEY,
                    org_id TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    available_balance TEXT NOT NULL,
                    escrow_locked_balance TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS clearing_escrows (
                    escrow_ref TEXT PRIMARY KEY,
                    commitment_ref TEXT NOT NULL,
                    payer_org TEXT NOT NULL,
                    payee_org TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    locked_amount TEXT NOT NULL,
                    released_amount TEXT NOT NULL,
                    refunded_amount TEXT NOT NULL,
                    status TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS clearing_transfers (
                    transfer_ref TEXT PRIMARY KEY,
                    commitment_ref TEXT NOT NULL,
                    from_org TEXT NOT NULL,
                    to_org TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    amount TEXT NOT NULL,
                    category TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS attestation_records (
                    subject_ref TEXT PRIMARY KEY,
                    standing TEXT NOT NULL,
                    active INTEGER NOT NULL,
                    issuer_org TEXT NOT NULL,
                    details_json TEXT NOT NULL
                );
                """
            )
            conn.executemany(
                """
                INSERT OR IGNORE INTO clearing_accounts (
                    account_key, org_id, currency, available_balance, escrow_locked_balance
                ) VALUES (?, ?, ?, ?, ?)
                """,
                self._SEED_ACCOUNTS,
            )
            conn.executemany(
                """
                INSERT OR IGNORE INTO attestation_records (
                    subject_ref, standing, active, issuer_org, details_json
                ) VALUES (?, ?, ?, ?, ?)
                """,
                self._SEED_ATTESTATIONS,
            )

    def _ensure_account(self, conn: sqlite3.Connection, org_id: str, currency: str) -> sqlite3.Row:
        ccy = currency.strip().upper() or "CNY"
        canon_org = _canonical_clearing_org(org_id)
        key = f"{canon_org}::{ccy}"
        row = conn.execute("SELECT * FROM clearing_accounts WHERE account_key = ?", (key,)).fetchone()
        if row is not None:
            return row
        conn.execute(
            """
            INSERT INTO clearing_accounts (account_key, org_id, currency, available_balance, escrow_locked_balance)
            VALUES (?, ?, ?, '10000000.00', '0.00')
            """,
            (key, canon_org, ccy),
        )
        return conn.execute("SELECT * FROM clearing_accounts WHERE account_key = ?", (key,)).fetchone()

    # ---------- ClearingHouseProtocol 持久化幂等实现 ----------
    def lock_escrow(
        self,
        *,
        escrow_ref: str,
        commitment_ref: str,
        payer_org: str,
        payee_org: str,
        amount: Decimal | str,
        currency: str = "CNY",
    ) -> EscrowLockDTO:
        ccy = currency.strip().upper() or "CNY"
        amt = _q2(amount)
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute("SELECT * FROM clearing_escrows WHERE escrow_ref = ?", (escrow_ref,)).fetchone()
            if existing is not None:
                return EscrowLockDTO(
                    escrow_ref=existing["escrow_ref"],
                    commitment_ref=existing["commitment_ref"],
                    payer_org=existing["payer_org"],
                    payee_org=existing["payee_org"],
                    locked_amount=_q2(existing["locked_amount"]),
                    released_amount=_q2(existing["released_amount"]),
                    refunded_amount=_q2(existing["refunded_amount"]),
                    currency=existing["currency"],
                    status=existing["status"],
                )
            payer = self._ensure_account(conn, payer_org, ccy)
            self._ensure_account(conn, payee_org, ccy)
            new_avail = _q2(max(_ZERO, _q2(payer["available_balance"]) - amt))
            new_locked = _q2(_q2(payer["escrow_locked_balance"]) + amt)
            conn.execute(
                "UPDATE clearing_accounts SET available_balance = ?, escrow_locked_balance = ? WHERE account_key = ?",
                (f"{new_avail:.2f}", f"{new_locked:.2f}", payer["account_key"]),
            )
            conn.execute(
                """
                INSERT INTO clearing_escrows (
                    escrow_ref, commitment_ref, payer_org, payee_org, currency,
                    locked_amount, released_amount, refunded_amount, status, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, '0.00', '0.00', 'locked', ?)
                """,
                (escrow_ref, commitment_ref, payer_org, payee_org, ccy, f"{amt:.2f}", now),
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
        claim_amount: Decimal | str,
        delivery_proof_ref: str = "",
    ) -> EscrowLockDTO:
        claim = _q2(claim_amount)
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            row = conn.execute("SELECT * FROM clearing_escrows WHERE escrow_ref = ?", (escrow_ref,)).fetchone()
            if row is None:
                raise ValueError(f"未找到担保托管单 {escrow_ref}")
            if row["status"] != "locked":
                return EscrowLockDTO(
                    escrow_ref=row["escrow_ref"],
                    commitment_ref=row["commitment_ref"],
                    payer_org=row["payer_org"],
                    payee_org=row["payee_org"],
                    locked_amount=_q2(row["locked_amount"]),
                    released_amount=_q2(row["released_amount"]),
                    refunded_amount=_q2(row["refunded_amount"]),
                    currency=row["currency"],
                    status=row["status"],
                )
            locked = _q2(row["locked_amount"])
            refund = _q2(max(_ZERO, locked - claim))
            payer = self._ensure_account(conn, row["payer_org"], row["currency"])
            payee = self._ensure_account(conn, row["payee_org"], row["currency"])
            conn.execute(
                "UPDATE clearing_accounts SET available_balance = ?, escrow_locked_balance = ? WHERE account_key = ?",
                (
                    f"{_q2(_q2(payer['available_balance']) + refund):.2f}",
                    f"{_q2(max(_ZERO, _q2(payer['escrow_locked_balance']) - locked)):.2f}",
                    payer["account_key"],
                ),
            )
            conn.execute(
                "UPDATE clearing_accounts SET available_balance = ? WHERE account_key = ?",
                (f"{_q2(_q2(payee['available_balance']) + claim):.2f}", payee["account_key"]),
            )
            conn.execute(
                """
                UPDATE clearing_escrows
                SET released_amount = ?, refunded_amount = ?, status = 'settled', updated_at = ?
                WHERE escrow_ref = ?
                """,
                (f"{claim:.2f}", f"{refund:.2f}", now, escrow_ref),
            )
        return EscrowLockDTO(
            escrow_ref=escrow_ref,
            commitment_ref=row["commitment_ref"],
            payer_org=row["payer_org"],
            payee_org=row["payee_org"],
            locked_amount=locked,
            released_amount=claim,
            refunded_amount=refund,
            currency=row["currency"],
            status="settled",
        )

    def refund_escrow(
        self,
        *,
        escrow_ref: str,
        refund_amount: Decimal | str,
        reason: str = "",
    ) -> EscrowLockDTO:
        ref_amt = _q2(refund_amount)
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            row = conn.execute("SELECT * FROM clearing_escrows WHERE escrow_ref = ?", (escrow_ref,)).fetchone()
            if row is None:
                raise ValueError(f"未找到担保托管单 {escrow_ref}")
            if row["status"] != "locked":
                return EscrowLockDTO(
                    escrow_ref=row["escrow_ref"],
                    commitment_ref=row["commitment_ref"],
                    payer_org=row["payer_org"],
                    payee_org=row["payee_org"],
                    locked_amount=_q2(row["locked_amount"]),
                    released_amount=_q2(row["released_amount"]),
                    refunded_amount=_q2(row["refunded_amount"]),
                    currency=row["currency"],
                    status=row["status"],
                )
            locked = _q2(row["locked_amount"])
            keep = _q2(max(_ZERO, locked - ref_amt))
            payer = self._ensure_account(conn, row["payer_org"], row["currency"])
            payee = self._ensure_account(conn, row["payee_org"], row["currency"])
            conn.execute(
                "UPDATE clearing_accounts SET available_balance = ?, escrow_locked_balance = ? WHERE account_key = ?",
                (
                    f"{_q2(_q2(payer['available_balance']) + ref_amt):.2f}",
                    f"{_q2(max(_ZERO, _q2(payer['escrow_locked_balance']) - locked)):.2f}",
                    payer["account_key"],
                ),
            )
            if keep > _ZERO:
                conn.execute(
                    "UPDATE clearing_accounts SET available_balance = ? WHERE account_key = ?",
                    (f"{_q2(_q2(payee['available_balance']) + keep):.2f}", payee["account_key"]),
                )
            conn.execute(
                """
                UPDATE clearing_escrows
                SET released_amount = ?, refunded_amount = ?, status = 'refunded', updated_at = ?
                WHERE escrow_ref = ?
                """,
                (f"{keep:.2f}", f"{ref_amt:.2f}", now, escrow_ref),
            )
        return EscrowLockDTO(
            escrow_ref=escrow_ref,
            commitment_ref=row["commitment_ref"],
            payer_org=row["payer_org"],
            payee_org=row["payee_org"],
            locked_amount=locked,
            released_amount=keep,
            refunded_amount=ref_amt,
            currency=row["currency"],
            status="refunded",
        )

    def transfer_direct(
        self,
        *,
        transfer_ref: str,
        commitment_ref: str,
        from_org: str,
        to_org: str,
        amount: Decimal | str,
        currency: str = "CNY",
    ) -> ClearingTransferDTO:
        ccy = currency.strip().upper() or "CNY"
        amt = _q2(amount)
        now = _now_iso()
        category = _transfer_category(transfer_ref)
        from_canon = _canonical_clearing_org(from_org)
        to_canon = _canonical_clearing_org(to_org)
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT * FROM clearing_transfers WHERE transfer_ref = ?",
                (transfer_ref,),
            ).fetchone()
            if existing is not None:
                return ClearingTransferDTO(
                    transfer_ref=existing["transfer_ref"],
                    commitment_ref=existing["commitment_ref"],
                    from_org=existing["from_org"],
                    to_org=existing["to_org"],
                    amount=_q2(existing["amount"]),
                    currency=existing["currency"],
                    status=existing["status"],
                )
            payer = self._ensure_account(conn, from_canon, ccy)
            payee = self._ensure_account(conn, to_canon, ccy)
            payer_bal = _q2(max(_ZERO, _q2(payer["available_balance"]) - amt))
            payee_bal = _q2(_q2(payee["available_balance"]) + amt)
            conn.execute(
                "UPDATE clearing_accounts SET available_balance = ? WHERE account_key = ?",
                (f"{payer_bal:.2f}", payer["account_key"]),
            )
            conn.execute(
                "UPDATE clearing_accounts SET available_balance = ? WHERE account_key = ?",
                (f"{payee_bal:.2f}", payee["account_key"]),
            )
            conn.execute(
                """
                INSERT INTO clearing_transfers (
                    transfer_ref, commitment_ref, from_org, to_org, currency,
                    amount, category, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'settled', ?)
                """,
                (transfer_ref, commitment_ref, from_canon, to_canon, ccy, f"{amt:.2f}", category, now),
            )
        return ClearingTransferDTO(
            transfer_ref=transfer_ref,
            commitment_ref=commitment_ref,
            from_org=from_canon,
            to_org=to_canon,
            amount=amt,
            currency=ccy,
            status="settled",
        )

    def get_balance(self, *, org_id: str, currency: str = "CNY") -> Decimal:
        ccy = currency.strip().upper() or "CNY"
        with closing(self._connect()) as conn, conn:
            row = self._ensure_account(conn, org_id, ccy)
            return _q2(row["available_balance"])

    # ---------- AttestationRegistryProtocol 持久化实现 ----------
    def verify_standing(self, *, subject_ref: str) -> dom.TaxAttestationStandingDTO:
        ref = subject_ref.strip()
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM attestation_records WHERE subject_ref = ? OR UPPER(subject_ref) = UPPER(?)",
                (ref, ref),
            ).fetchone()
        if row is None:
            return dom.TaxAttestationStandingDTO(
                subject_ref=ref,
                standing="未查得工商登记",
                active=False,
                issuer_org="国家市场监督管理总局",
                verification_note="未在市场监管工商名录查得该主体的有效登记记录",
                details={},
            )
        raw_details = json.loads(row["details_json"]) if row["details_json"] else {}
        raw_standing = str(row["standing"] or "").strip()
        raw_issuer = str(row["issuer_org"] or "").strip()
        is_active = bool(row["active"])
        standing_zh = _STANDING_ZH_MAP.get(raw_standing.lower(), raw_standing or ("正常存续" if is_active else "异常"))
        issuer_zh = _ISSUER_ORG_ZH_MAP.get(raw_issuer.lower(), raw_issuer or "国家市场监督管理总局")
        return dom.TaxAttestationStandingDTO(
            subject_ref=row["subject_ref"],
            standing=standing_zh,
            active=is_active,
            issuer_org=issuer_zh,
            verification_note=_format_attestation_note(raw_details, active=is_active),
            details={},
        )

    def register_attestation_record(
        self,
        *,
        subject_ref: str,
        standing: str = "正常存续",
        active: bool = True,
        issuer_org: str = "国家市场监督管理总局",
        details: Mapping[str, Any] | None = None,
    ) -> None:
        standing_norm = _STANDING_ZH_MAP.get(standing.strip().lower(), standing.strip())
        issuer_norm = _ISSUER_ORG_ZH_MAP.get(issuer_org.strip().lower(), issuer_org.strip())
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO attestation_records (subject_ref, standing, active, issuer_org, details_json)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(subject_ref) DO UPDATE SET
                    standing = excluded.standing,
                    active = excluded.active,
                    issuer_org = excluded.issuer_org,
                    details_json = excluded.details_json
                """,
                (
                    subject_ref.strip(),
                    standing_norm,
                    1 if active else 0,
                    issuer_norm,
                    json.dumps(dict(details or {}), ensure_ascii=False),
                ),
            )

    # ---------- 波普尔双世界对账快照与 ΔS_ext 物理指纹 ----------
    def aggregate_snapshot(self) -> dict[str, Any]:
        with closing(self._connect()) as conn:
            tax_rows = conn.execute(
                "SELECT amount FROM clearing_transfers WHERE category = 'TAX_COLLECTION' AND status = 'settled'"
            ).fetchall()
            levy_rows = conn.execute(
                "SELECT amount FROM clearing_transfers WHERE category = 'AUDIT_LEVY' AND status = 'settled'"
            ).fetchall()
            disb_rows = conn.execute(
                "SELECT amount FROM clearing_transfers WHERE category = 'FISCAL_DISBURSEMENT' AND status = 'settled'"
            ).fetchall()

        tax_total = _q2(sum((_q2(r["amount"]) for r in tax_rows), _ZERO))
        levy_total = _q2(sum((_q2(r["amount"]) for r in levy_rows), _ZERO))
        disb_total = _q2(sum((_q2(r["amount"]) for r in disb_rows), _ZERO))
        return {
            "collected_tax_count": len(tax_rows),
            "collected_tax_total": f"{tax_total:.2f}",
            "audit_levy_count": len(levy_rows),
            "audit_levy_total": f"{levy_total:.2f}",
            "disbursed_count": len(disb_rows),
            "disbursed_total": f"{disb_total:.2f}",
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
# 2. 波普尔双世界同态对账探针（大脑账本 vs 独立清算外部账本 + ΔS_ext）
# =====================================================================
def build_reconciliation_probe(runtime: OntologyRuntime) -> CallableSnapshotProbe:
    """独立回读外部清算数据库，与大脑税单、稽查强制划缴与退税拨付总账执行同态对账。"""
    store: TaxExternalAdapterStore = getattr(runtime, "_tax_external_store")

    def _snapshot_m0() -> dict[str, Any]:
        return {"__aggregates__": store.aggregate_snapshot()}

    def _brain_aggregates(rt: OntologyRuntime) -> dict[str, Any]:
        admin_sdk = rt.osdk(Actor(actor_id="__reconcile__", role="admin", unmasked=True))
        receipts = admin_sdk.objects(dom.TaxRemittanceReceipt).limit(5000).all()
        audits = admin_sdk.objects(dom.TaxAuditCase).limit(5000).all()
        disbs = admin_sdk.objects(dom.FiscalDisbursementOrder).limit(5000).all()

        collected_tax = [r for r in receipts if r.status == "COLLECTED" and _q2(r.tax_amount) > _ZERO]
        tax_total = _q2(sum((_q2(r.tax_amount) for r in collected_tax), _ZERO))

        levy_count = sum(int(c.enforced_levy_count or 0) + int(c.voluntary_payment_count or 0) for c in audits)
        levy_total = _q2(sum((_q2(c.collected_amount) for c in audits), _ZERO))

        disbursed_orders = [d for d in disbs if d.status == "DISBURSED"]
        disb_total = _q2(sum((_q2(d.amount) for d in disbursed_orders), _ZERO))

        return {
            "collected_tax_count": len(collected_tax),
            "collected_tax_total": f"{tax_total:.2f}",
            "audit_levy_count": levy_count,
            "audit_levy_total": f"{levy_total:.2f}",
            "disbursed_count": len(disbursed_orders),
            "disbursed_total": f"{disb_total:.2f}",
        }

    return CallableSnapshotProbe(
        snapshot_m0_fn=_snapshot_m0,
        brain_aggregates_fn=_brain_aggregates,
        physical_snapshot_fn=store.physical_tables_snapshot,
        expected_tables=TaxExternalAdapterStore.EXPECTED_TABLES,
    )


# =====================================================================
# 3. 默认中文人员名录（内部岗位 + 外部实名终端收件箱）
# =====================================================================
def register_default_actors(runtime: OntologyRuntime) -> None:
    """预置税务机关全部内部岗位、特邀鉴定专家及外部纳税人办税与文书签收终端真实中文人员名录（零英文字母显示名）。"""
    admin = Actor(actor_id="system:bootstrap", role="admin")
    roster = [
        ("赵卫东", "human:tax_registry_zhao", "TaxRegistryRole", "role", _BUREAU_RLS),
        ("钱思敏", "human:tax_invoice_qian", "InvoiceCreditRole", "role", _BUREAU_RLS),
        ("孙志刚", "human:tax_filing_sun", "TaxFilingRole", "role", _BUREAU_RLS),
        ("李秀兰", "human:tax_archive_li", "ArchiveAdminRole", "role", _BUREAU_RLS),
        ("吴铁军", "human:tax_audit_wu", "TaxAuditRole", "role", _BUREAU_RLS),
        ("郑清风", "human:tax_legal_zheng", "TaxLegalReviewRole", "role", _BUREAU_RLS),
        ("陈明远", "organ:tax_advisor_chen", "TaxLegalAdvisorTerminal", "organ", _BUREAU_RLS),
        ("周雅琴", "organ:tax_advisor_zhou", "TaxLegalAdvisorTerminal", "organ", _BUREAU_RLS),
        ("刘建华", "organ:tax_advisor_liu", "TaxLegalAdvisorTerminal", "organ", _BUREAU_RLS),
        ("陈海涛", "organ:taxpayer_clerk_chen", "TaxpayerTerminal", "organ", _BUREAU_RLS),
        ("林晓雯", "organ:taxpayer_clerk_lin", "TaxpayerTerminal", "organ", _BUREAU_RLS),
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
    """构造面向社会公众与受票方的受控对外公开查验网关（严禁提权至 admin 或解除脱敏）。"""

    def _resolve_actor(ctx: Mapping[str, Any] | None) -> Actor:
        cid = str((ctx or {}).get("client_id") or "external:public_verifier").strip() or "external:public_verifier"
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
    """装配中国税务征管与数电票机构完整企业运行态（兼容零参调用与工作台持久化目录透传）。"""
    resolved_db = db_url or brain_db_url
    if adapter_state_dir is not None:
        state_path = Path(adapter_state_dir) / "adapters.sqlite3"
    elif resolved_db.startswith("sqlite:///") and ":memory:" not in resolved_db:
        state_path = Path(resolved_db.removeprefix("sqlite:///")).parent / "adapters.sqlite3"
    else:
        state_path = Path(tempfile.mkdtemp(prefix="oo_cn_tax_ext_")) / "adapters.sqlite3"

    store = TaxExternalAdapterStore(state_path)
    rt = OntologyRuntime(dom.cn_tax_authority, db_url=resolved_db, auto_dispatch=True)
    setattr(rt, "_tax_external_store", store)

    # 1) 绑定全部 6 个内部业务岗位（默认人工工作台模式）
    internal_roles = (
        dom.TaxRegistryRole,
        dom.InvoiceCreditRole,
        dom.TaxFilingRole,
        dom.ArchiveAdminRole,
        dom.TaxAuditRole,
        dom.TaxLegalReviewRole,
    )
    for role_cls in internal_roles:
        if autonomous_roles:
            rt.bind_role(role_cls)
        else:
            rt.bind_human_role(role_cls)

    # 2) 绑定全部外部标准水平协议接口（ClearingHouseProtocol + AttestationRegistryProtocol）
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
    rt.bind(
        AttestationRegistryProtocol,
        ServiceAdapter({"verify_standing": store.verify_standing}),
    )

    # 3) 绑定全部 2 个外部协作者终端（实名特邀专家收件箱 + 外部纳税人办税与文书签收收件箱）
    rt.bind(
        dom.TaxLegalAdvisorTerminal,
        AgentAdapter(handler=None, channel="a2a/tax-legal-advisor"),
    )
    rt.bind(
        dom.TaxpayerTerminal,
        AgentAdapter(handler=None, channel="a2a/taxpayer-terminal"),
    )

    # 4) Post-Commit 回执中继：
    #    - 特邀专家驳回/不同意满期档案销毁时自动将档案退回「在库保管中」；
    #      专家同意销毁放行属于高敏法定追责节点，严禁系统自动代批，必须由二道防线法制复核岗实名人工核销！
    #    - 外部纳税人办税与文书签收终端签收或拒签退回稽查文书送达待办后，自动联动更新稽查案件文书送达状态！
    def _relay_work_item_receipts(event: Any) -> None:
        act = str(getattr(event, "action", ""))
        if not (act.endswith(".complete") or act.endswith(".reject")):
            return
        legal_sdk = rt.osdk(
            Actor(actor_id="system:archive-appraisal-relay", role="TaxLegalReviewRole", rls_tags=_BUREAU_RLS)
        )
        audit_sdk = rt.osdk(
            Actor(actor_id="system:audit-notice-relay", role="TaxAuditRole", rls_tags=_BUREAU_RLS)
        )
        for diff in getattr(event, "diff", ()):
            st = diff.after.get("status")
            if diff.entity_type == "TaxArchiveAppraisalWorkItem":
                res = diff.after.get("result_payload") if isinstance(diff.after.get("result_payload"), dict) else {}
                is_approved = st == "COMPLETED" and bool(res.get("approved", False)) and bool(
                    res.get("retention_verified", False)
                )
                if st in ("COMPLETED", "REJECTED") and not is_approved:
                    legal_sdk.services.invoke(
                        dom.TaxGovernanceService,
                        "apply_archive_appraisal_receipt",
                        item_id=diff.entity_id,
                    )
            elif diff.entity_type == "TaxAuditNoticeWorkItem":
                if st in ("COMPLETED", "REJECTED"):
                    audit_sdk.services.invoke(
                        dom.TaxGovernanceService,
                        "apply_audit_notice_receipt",
                        item_id=diff.entity_id,
                    )

    rt.on_commit(_relay_work_item_receipts)

    # 5) 预置真实中文操作人员名录
    register_default_actors(rt)
    return rt


__all__ = [
    "TaxExternalAdapterStore",
    "build_reconciliation_probe",
    "register_default_actors",
    "build_gateway",
    "build_runtime",
]
