"""中国对公清算与担保托管银行运行态装配（PSM 身体 · 对接工商信用核验、人行大额清算通道、司法文书核验与外部终端）。

严守 AI-FDE 架构红线：
1. 零领域层入侵：外部工商信用名录、人行大额清算回执、开销户备案、司法文书核验库与反洗钱监管报告
   全部持久化在独立 ``adapters.sqlite3`` 中，严禁向领域模型注入同步状态字段。
2. 零事务内 IO / 零轮询：所有外发人行清算、备案、协执回执与反洗钱上报均走 Post-Commit 事务发件箱异步投递；
   司法与税务执行官送达回执待办经 ``AgentAdapter`` 定向派发并由 Post-Commit 回执中继自动归档确认。
3. 波普尔双世界同态对账：导出 ``build_reconciliation_probe(rt)`` 独立回读 ``adapters.sqlite3`` 外部总账
   与物理写足迹 ``ΔS_ext``，与大脑总账逐项核验。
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

from examples.cn_clearing_settlement.domain import cn_clearing_settlement_domain as dom
from openontology import Actor
from openontology.protocols import AttestationRegistryProtocol, AttestationStandingDTO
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


def _q2(val: Any) -> Decimal:
    return Decimal(str(val or "0")).quantize(_TWO_DP, rounding=ROUND_HALF_UP)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _make_uscc(prefix17: str) -> str:
    return f"{prefix17}{dom.compute_uscc_check_digit(prefix17)}"


# 预置真实合法 GB 32100-2015 18 位统一社会信用代码（含正常存续、核查中、已吊销与失信黑名单）
SEED_USCC_HUADONG = _make_uscc("91310115MA1K4X2Y3")
SEED_USCC_JIANGNAN = _make_uscc("91320500MA1MB8C92")
SEED_USCC_SHENCHENG = _make_uscc("91310104MA1FR6Q51")
SEED_USCC_HUATAI = _make_uscc("91310115MA1K38901")
SEED_USCC_KUNLUN = _make_uscc("91110108MA0192837")
SEED_USCC_COURT = _make_uscc("11110105000088123")
SEED_USCC_PUDONG_COURT = _make_uscc("11310115000088234")
SEED_USCC_TAX = _make_uscc("11310000000099112")
SEED_USCC_UNDER_AUDIT = _make_uscc("91310112MA1G6T7U8")
SEED_USCC_REVOKED = _make_uscc("91440300MA5D7K8L1")
SEED_USCC_SANCTIONED = _make_uscc("91330100MA2E9N4P6")


_STANDING_ZH_LABELS: dict[str, str] = {
    "good_standing": "存续正常",
    "under_audit": "核查中（暂停开户）",
    "revoked": "已吊销或注销",
    "sanctioned": "失信惩戒黑名单",
    "unregistered": "未登记主体",
}


def _norm_order_no(raw: str) -> str:
    """统一全角/中文括号与空格，避免标点差异导致合法总对总文书号漏匹配。"""
    s = str(raw or "").strip()
    for src, dst in (("（", "("), ("）", ")"), ("〔", "("), ("〕", ")"), ("【", "("), ("】", ")"), (" ", "")):
        s = s.replace(src, dst)
    return s


# =====================================================================
# 1. 独立外部系统持久化存储（工商核验 / 人行清算与报备 / 司法文书核验）
# =====================================================================
class ClearingExternalGatewayStore:
    """持久化在独立 ``adapters.sqlite3`` 中的外部工商核验、人行清算通道与司法文书核验库。"""

    EXPECTED_TABLES: tuple[str, ...] = (
        "pboc_clearing_instructions",
        "pboc_account_filings",
        "pboc_enforcement_receipts",
        "aml_regulatory_reports",
        "pboc_transfer_reversals",
    )

    # (uscc, org_id, entity_name, standing, active, issuer_org)
    _SEED_ENTERPRISES: tuple[tuple[str, str, str, str, int, str], ...] = (
        (SEED_USCC_HUADONG, "huadong_mfg", "华东智能制造股份有限公司", "good_standing", 1, "国家市场监管信用登记中心"),
        (SEED_USCC_JIANGNAN, "jiangnan_equip", "江南精密装备有限公司", "good_standing", 1, "国家市场监管信用登记中心"),
        (SEED_USCC_SHENCHENG, "shencheng_rail", "申城轨道建设集团有限公司", "good_standing", 1, "国家市场监管信用登记中心"),
        (SEED_USCC_HUATAI, "huatai_mfg", "上海华泰精密制造有限公司", "good_standing", 1, "国家市场监管信用登记中心"),
        (SEED_USCC_KUNLUN, "kunlun_equip", "北京昆仑智能装备股份有限公司", "good_standing", 1, "国家市场监管信用登记中心"),
        (SEED_USCC_COURT, "bj_chaoyang_court", "北京市朝阳区人民法院执行案款专户", "good_standing", 1, "国家市场监管信用登记中心"),
        (SEED_USCC_PUDONG_COURT, "sh_pudong_court", "上海市浦东新区人民法院执行案款专户", "good_standing", 1, "国家市场监管信用登记中心"),
        (SEED_USCC_TAX, "sh_tax_bureau", "国家税务总局上海市税务局待解税款户", "good_standing", 1, "国家市场监管信用登记中心"),
        (SEED_USCC_UNDER_AUDIT, "audit_supply_ent", "某核查观察期供应链有限公司", "under_audit", 0, "国家市场监管信用登记中心"),
        (SEED_USCC_REVOKED, "revoked_shell_ent", "某已吊销空壳贸易有限公司", "revoked", 0, "国家市场监管信用登记中心"),
        (SEED_USCC_SANCTIONED, "sanctioned_ent", "某严重失信惩戒实业有限公司", "sanctioned", 0, "国家市场监管信用登记中心"),
    )

    _SEED_JUDICIAL_ORDERS: tuple[tuple[str, str, int, int, str, str], ...] = (
        ("(2026)京0105执1234号", "北京市朝阳区人民法院", 1, 0, "5000000.00", "最高法总对总协执系统核验真实未执行"),
        ("(2026)沪0115执字第04127号", "上海市浦东新区人民法院", 1, 0, "6000000.00", "最高法总对总协执系统核验真实未执行"),
        ("(2026)沪0115执裁第618号", "上海市浦东新区人民法院", 1, 0, "4000000.00", "最高法总对总协执系统核验真实未执行"),
        ("TAX-2026-0417-0001", "国家税务总局上海市税务局", 1, 0, "2000000.00", "金税协执通道核验真实未执行"),
        ("沪税稽协冻〔2026〕第088号", "国家税务总局上海市浦东新区税务局稽查局", 1, 0, "3000000.00", "金税协执通道核验真实未执行"),
        ("(2026)沪仲裁字第209号", "上海国际经济贸易仲裁委员会", 1, 0, "2500000.00", "生效仲裁裁决总对总核验真实未执行"),
        ("(2026)苏05执恢12号", "苏州市中级人民法院", 0, 1, "1500000.00", "疑似伪造或已历史执行完毕文书"),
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
                CREATE TABLE IF NOT EXISTS uscc_standing_registry (
                    subject_ref TEXT PRIMARY KEY,
                    entity_name TEXT NOT NULL,
                    standing TEXT NOT NULL,
                    active INTEGER NOT NULL,
                    issuer_org TEXT NOT NULL,
                    uscc TEXT NOT NULL DEFAULT '',
                    org_id TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS judicial_order_registry (
                    order_no TEXT PRIMARY KEY,
                    issuing_authority TEXT NOT NULL,
                    is_authentic INTEGER NOT NULL,
                    already_executed INTEGER NOT NULL,
                    authorized_amount TEXT NOT NULL,
                    remarks TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pboc_clearing_instructions (
                    idem_key TEXT PRIMARY KEY,
                    transfer_ref TEXT NOT NULL,
                    payer_account_id TEXT NOT NULL,
                    payee_account_id TEXT NOT NULL,
                    amount TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    purpose TEXT NOT NULL,
                    pboc_receipt_no TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pboc_transfer_reversals (
                    idem_key TEXT PRIMARY KEY,
                    transfer_ref TEXT NOT NULL,
                    reversal_ref TEXT NOT NULL,
                    amount TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    pboc_receipt_no TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pboc_account_filings (
                    idem_key TEXT PRIMARY KEY,
                    account_id TEXT NOT NULL,
                    org_uscc TEXT NOT NULL,
                    org_name TEXT NOT NULL,
                    account_type TEXT NOT NULL,
                    filing_kind TEXT NOT NULL,
                    filing_receipt_no TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pboc_enforcement_receipts (
                    idem_key TEXT PRIMARY KEY,
                    order_no TEXT NOT NULL,
                    target_account_id TEXT NOT NULL,
                    recipient_account_id TEXT NOT NULL,
                    amount TEXT NOT NULL,
                    action_kind TEXT NOT NULL,
                    pboc_receipt_no TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS aml_regulatory_reports (
                    idem_key TEXT PRIMARY KEY,
                    transfer_ref TEXT NOT NULL,
                    payer_org TEXT NOT NULL,
                    amount TEXT NOT NULL,
                    risk_level TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    report_serial TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )
            existing_cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(uscc_standing_registry)").fetchall()
            }
            if "uscc" not in existing_cols:
                conn.execute("ALTER TABLE uscc_standing_registry ADD COLUMN uscc TEXT NOT NULL DEFAULT ''")
            if "org_id" not in existing_cols:
                conn.execute("ALTER TABLE uscc_standing_registry ADD COLUMN org_id TEXT NOT NULL DEFAULT ''")

            seed_rows: list[tuple[str, str, str, int, str, str, str]] = []
            for u_code, o_id, e_name, st_val, act_flag, iss_org in self._SEED_ENTERPRISES:
                seed_rows.append((u_code, e_name, st_val, act_flag, iss_org, u_code, o_id))
                if o_id:
                    seed_rows.append((o_id, e_name, st_val, act_flag, iss_org, u_code, o_id))
            conn.executemany(
                """
                INSERT OR IGNORE INTO uscc_standing_registry (
                    subject_ref, entity_name, standing, active, issuer_org, uscc, org_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                seed_rows,
            )
            conn.executemany(
                """
                INSERT OR IGNORE INTO judicial_order_registry (
                    order_no, issuing_authority, is_authentic, already_executed, authorized_amount, remarks
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                self._SEED_JUDICIAL_ORDERS,
            )

    # ---------- 辅助写入方法（供测试/运维扩展外部库） ----------
    def upsert_standing(
        self,
        *,
        subject_ref: str,
        entity_name: str,
        standing: str = "good_standing",
        active: bool = True,
        issuer_org: str = "国家市场监管信用登记中心",
        uscc: str = "",
        org_id: str = "",
    ) -> None:
        sref = subject_ref.strip()
        eff_uscc = uscc.strip().upper() or (sref.upper() if dom.validate_cn_uscc(sref) else "")
        eff_org = org_id.strip() or ("" if dom.validate_cn_uscc(sref) else sref)
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO uscc_standing_registry (
                    subject_ref, entity_name, standing, active, issuer_org, uscc, org_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(subject_ref) DO UPDATE SET
                    entity_name = excluded.entity_name,
                    standing = excluded.standing,
                    active = excluded.active,
                    issuer_org = excluded.issuer_org,
                    uscc = excluded.uscc,
                    org_id = excluded.org_id
                """,
                (sref, entity_name.strip(), standing, 1 if active else 0, issuer_org, eff_uscc, eff_org),
            )

    def upsert_judicial_order(
        self,
        *,
        order_no: str,
        issuing_authority: str,
        is_authentic: bool = True,
        already_executed: bool = False,
        authorized_amount: Decimal | str = Decimal("1000000.00"),
        remarks: str = "总对总司法协执核验通过",
    ) -> None:
        amt = _q2(authorized_amount)
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO judicial_order_registry (
                    order_no, issuing_authority, is_authentic, already_executed, authorized_amount, remarks
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(order_no) DO UPDATE SET
                    issuing_authority = excluded.issuing_authority,
                    is_authentic = excluded.is_authentic,
                    already_executed = excluded.already_executed,
                    authorized_amount = excluded.authorized_amount,
                    remarks = excluded.remarks
                """,
                (
                    order_no.strip(),
                    issuing_authority.strip(),
                    1 if is_authentic else 0,
                    1 if already_executed else 0,
                    f"{amt:.2f}",
                    remarks,
                ),
            )

    # ---------- 1. AttestationRegistryProtocol.verify_standing & 工商登记名录查询 ----------
    def verify_standing(self, *, subject_ref: str) -> dom.ClearingAttestationStandingDTO:
        key = str(subject_ref or "").strip()
        with closing(self._connect()) as conn:
            row = conn.execute(
                """
                SELECT subject_ref, entity_name, standing, active, issuer_org, uscc, org_id
                FROM uscc_standing_registry WHERE subject_ref = ?
                """,
                (key,),
            ).fetchone()
            if row is None:
                row = conn.execute(
                    """
                    SELECT subject_ref, entity_name, standing, active, issuer_org, uscc, org_id
                    FROM uscc_standing_registry WHERE UPPER(subject_ref) = ? OR UPPER(uscc) = ?
                    """,
                    (key.upper(), key.upper()),
                ).fetchone()
        if row is None:
            return dom.ClearingAttestationStandingDTO(
                subject_ref=key,
                standing="unregistered",
                active=False,
                issuer_org="国家市场监管信用登记中心",
                details={
                    "已登记": False,
                    "工商信用存续状态": "未登记主体",
                    "核验防伪摘要": "",
                    "核验结论": "未在工商信用名录检索到该主体，严禁开立对公结算账户；可先调用「查询工商信用登记名录」核对登记主体",
                },
            )
        st_code = str(row["standing"])
        st_zh = _STANDING_ZH_LABELS.get(st_code, "异常状态")
        is_good = bool(row["active"]) and st_code == "good_standing"
        eff_uscc = str(row["uscc"] or "").strip().upper()
        if not eff_uscc and dom.validate_cn_uscc(str(row["subject_ref"])):
            eff_uscc = str(row["subject_ref"]).strip().upper()
        digest = dom.compute_standing_verify_digest(eff_uscc) if (is_good and eff_uscc and dom.validate_cn_uscc(eff_uscc)) else ""
        return dom.ClearingAttestationStandingDTO(
            subject_ref=str(row["subject_ref"]),
            standing=st_code,
            active=is_good,
            issuer_org=str(row["issuer_org"]),
            details={
                "企业法定全称": str(row["entity_name"]),
                "18位统一社会信用代码": eff_uscc,
                "企业机构标识": str(row["org_id"] or ""),
                "工商信用存续状态": st_zh,
                "已登记": True,
                "核验防伪摘要": digest,
                "核验结论": "存续正常，准予凭本核验防伪摘要办理开户" if is_good else f"该主体状态为「{st_zh}」，严禁开立对公结算账户",
            },
        )

    def list_registered_enterprises(self, *, keyword: str = "") -> list[dom.RegisteredEnterpriseSummary]:
        kw = str(keyword or "").strip().lower()
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT subject_ref, entity_name, standing, active, issuer_org, uscc, org_id
                FROM uscc_standing_registry
                ORDER BY active DESC, subject_ref ASC
                """
            ).fetchall()
        seen: set[str] = set()
        out: list[dom.RegisteredEnterpriseSummary] = []
        for row in rows:
            u_code = str(row["uscc"] or "").strip().upper()
            if not u_code:
                cand = str(row["subject_ref"] or "").strip().upper()
                if dom.validate_cn_uscc(cand):
                    u_code = cand
            dedup_key = u_code or str(row["subject_ref"])
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
            e_name = str(row["entity_name"])
            o_id = str(row["org_id"] or "")
            if kw and kw not in e_name.lower() and kw not in u_code.lower() and kw not in o_id.lower():
                continue
            st_code = str(row["standing"])
            is_good = bool(row["active"]) and st_code == "good_standing"
            out.append(
                dom.RegisteredEnterpriseSummary(
                    uscc=u_code or str(row["subject_ref"]),
                    org_id=o_id,
                    entity_name=e_name,
                    standing_label=_STANDING_ZH_LABELS.get(st_code, "异常状态"),
                    can_open_account=is_good,
                    issuer_org=str(row["issuer_org"]),
                )
            )
        return out

    # ---------- 2. JudicialOrderVerifyApi.list_pending_enforcement_orders & verify_enforcement_order ----------
    def list_pending_enforcement_orders(
        self, *, issuing_authority: str = ""
    ) -> list[dom.PendingEnforcementOrderSummary]:
        kw = str(issuing_authority or "").strip().lower()
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT order_no, issuing_authority, authorized_amount, remarks
                FROM judicial_order_registry
                WHERE is_authentic = 1 AND already_executed = 0
                ORDER BY order_no ASC
                """
            ).fetchall()
        out: list[dom.PendingEnforcementOrderSummary] = []
        for r in rows:
            auth = str(r["issuing_authority"])
            if kw and kw not in auth.lower() and kw not in str(r["order_no"]).lower():
                continue
            out.append(
                dom.PendingEnforcementOrderSummary(
                    order_no=str(r["order_no"]),
                    issuing_authority=auth,
                    authorized_amount=_q2(r["authorized_amount"]),
                    channel_status="总对总待核验可执行",
                    remarks=str(r["remarks"]),
                )
            )
        return out

    def verify_enforcement_order(
        self,
        *,
        enforcement_doc_no: str = "",
        issuing_authority: str = "",
        order_no: str = "",
    ) -> dom.EnforcementOrderVerifyResult:
        ono = str(enforcement_doc_no or order_no or "").strip()
        auth = str(issuing_authority or "").strip()
        norm_ono = _norm_order_no(ono)
        with closing(self._connect()) as conn:
            row = conn.execute(
                """
                SELECT order_no, issuing_authority, is_authentic, already_executed, authorized_amount, remarks
                FROM judicial_order_registry
                WHERE order_no = ?
                """,
                (ono,),
            ).fetchone()
            if row is None and norm_ono:
                for cand in conn.execute(
                    """
                    SELECT order_no, issuing_authority, is_authentic, already_executed, authorized_amount, remarks
                    FROM judicial_order_registry
                    """
                ).fetchall():
                    if _norm_order_no(str(cand["order_no"])) == norm_ono:
                        row = cand
                        break
        if row is None:
            return dom.EnforcementOrderVerifyResult(
                order_no=ono,
                issuing_authority=auth,
                is_authentic=False,
                already_executed=False,
                authorized_amount=_ZERO,
                verify_digest="",
                remarks="未在司法或税务总对总核验库查到该执行文书号，禁止执行；请先调用「查询总对总待核验协助执行文书清单」核对已送达总对总通道的合法执行文书号",
            )
        db_order_no = str(row["order_no"])
        db_auth = str(row["issuing_authority"])
        auth_match = (not auth) or (db_auth == auth)
        is_auth = bool(row["is_authentic"]) and auth_match
        already_exec = bool(row["already_executed"])
        digest = ""
        if is_auth and not already_exec:
            raw_hash = hashlib.sha256(f"{db_order_no}|{db_auth}|{row['authorized_amount']}".encode("utf-8")).hexdigest()[:16]
            digest = f"VERIFIED:{raw_hash}"
        if not auth_match:
            remark_text = f"该文书号登记的签发机关为「{db_auth}」，与录入机关「{auth}」不一致，核验未通过，禁止执行"
        elif already_exec:
            remark_text = "该执行文书号已在总对总系统登记执行完毕，严禁重复执行"
        else:
            remark_text = str(row["remarks"])
        return dom.EnforcementOrderVerifyResult(
            order_no=db_order_no,
            issuing_authority=db_auth,
            is_authentic=is_auth,
            already_executed=already_exec,
            authorized_amount=_q2(row["authorized_amount"]),
            verify_digest=digest,
            remarks=remark_text,
        )

    # ---------- 3. PbocClearingGatewayApi 全部幂等写入 ----------
    def submit_clearing_instruction(
        self,
        *,
        transfer_ref: str,
        payer_account_id: str,
        payee_account_id: str,
        amount: Decimal | str,
        currency: str,
        purpose: str,
        idem_key: str,
    ) -> dict[str, Any]:
        amt = _q2(amount)
        eff_key = idem_key or f"TRF-{transfer_ref}"
        receipt_no = f"PBOC-HVPS-{hashlib.sha256(eff_key.encode('utf-8')).hexdigest()[:10].upper()}"
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            ex = conn.execute(
                "SELECT pboc_receipt_no, status FROM pboc_clearing_instructions WHERE idem_key = ?",
                (eff_key,),
            ).fetchone()
            if ex is not None:
                return {"pboc_receipt_no": ex["pboc_receipt_no"], "status": ex["status"], "idempotent_hit": True}
            conn.execute(
                """
                INSERT INTO pboc_clearing_instructions (
                    idem_key, transfer_ref, payer_account_id, payee_account_id,
                    amount, currency, purpose, pboc_receipt_no, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'SETTLED', ?)
                """,
                (eff_key, transfer_ref, payer_account_id, payee_account_id, f"{amt:.2f}", currency, purpose, receipt_no, now),
            )
        return {"pboc_receipt_no": receipt_no, "status": "SETTLED", "idempotent_hit": False}

    def record_transfer_reversal(
        self,
        *,
        transfer_ref: str,
        reversal_ref: str,
        amount: Decimal | str,
        reason: str,
        idem_key: str,
    ) -> dict[str, Any]:
        amt = _q2(amount)
        eff_key = idem_key or f"REV-{transfer_ref}"
        receipt_no = f"PBOC-REV-{hashlib.sha256(eff_key.encode('utf-8')).hexdigest()[:10].upper()}"
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            ex = conn.execute(
                "SELECT pboc_receipt_no FROM pboc_transfer_reversals WHERE idem_key = ?",
                (eff_key,),
            ).fetchone()
            if ex is not None:
                return {"pboc_receipt_no": ex["pboc_receipt_no"], "status": "REVERSED", "idempotent_hit": True}
            conn.execute(
                """
                INSERT INTO pboc_transfer_reversals (
                    idem_key, transfer_ref, reversal_ref, amount, reason, pboc_receipt_no, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (eff_key, transfer_ref, reversal_ref, f"{amt:.2f}", reason, receipt_no, now),
            )
        return {"pboc_receipt_no": receipt_no, "status": "REVERSED", "idempotent_hit": False}

    def report_account_filing(
        self,
        *,
        account_id: str,
        org_uscc: str,
        org_name: str,
        account_type: str,
        filing_kind: str,
        idem_key: str,
    ) -> dict[str, Any]:
        norm_kind = {"开户报备": "OPEN", "销户报备": "CLOSE"}.get(filing_kind.strip(), filing_kind.strip().upper())
        eff_key = idem_key or f"FILING-{norm_kind}-{account_id}"
        receipt_no = f"PBOC-ACC-{norm_kind}-{account_id}"
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            ex = conn.execute(
                "SELECT filing_receipt_no FROM pboc_account_filings WHERE idem_key = ?",
                (eff_key,),
            ).fetchone()
            if ex is not None:
                return {"filing_receipt_no": ex["filing_receipt_no"], "status": "FILED", "idempotent_hit": True}
            conn.execute(
                """
                INSERT INTO pboc_account_filings (
                    idem_key, account_id, org_uscc, org_name, account_type, filing_kind, filing_receipt_no, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (eff_key, account_id, org_uscc, org_name, account_type, norm_kind, receipt_no, now),
            )
        return {"filing_receipt_no": receipt_no, "status": "FILED", "idempotent_hit": False}

    def record_enforcement_receipt(
        self,
        *,
        order_no: str,
        target_account_id: str,
        recipient_account_id: str,
        amount: Decimal | str,
        action_kind: str,
        idem_key: str,
    ) -> dict[str, Any]:
        amt = _q2(amount)
        eff_key = idem_key or f"ENF-{order_no}"
        receipt_no = f"PBOC-ENF-{hashlib.sha256(eff_key.encode('utf-8')).hexdigest()[:10].upper()}"
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            ex = conn.execute(
                "SELECT pboc_receipt_no FROM pboc_enforcement_receipts WHERE idem_key = ?",
                (eff_key,),
            ).fetchone()
            if ex is not None:
                return {"pboc_receipt_no": ex["pboc_receipt_no"], "status": "RECORDED", "idempotent_hit": True}
            conn.execute(
                """
                INSERT INTO pboc_enforcement_receipts (
                    idem_key, order_no, target_account_id, recipient_account_id,
                    amount, action_kind, pboc_receipt_no, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (eff_key, order_no, target_account_id, recipient_account_id, f"{amt:.2f}", action_kind, receipt_no, now),
            )
            conn.execute(
                "UPDATE judicial_order_registry SET already_executed = 1 WHERE order_no = ?",
                (order_no,),
            )
        return {"pboc_receipt_no": receipt_no, "status": "RECORDED", "idempotent_hit": False}

    def report_aml_suspicious(
        self,
        *,
        transfer_ref: str,
        payer_org: str,
        amount: Decimal | str,
        risk_level: str,
        reason: str,
        idem_key: str,
    ) -> dict[str, Any]:
        amt = _q2(amount)
        eff_key = idem_key or f"AML-{transfer_ref}"
        serial = f"CAMLMAC-{hashlib.sha256(eff_key.encode('utf-8')).hexdigest()[:10].upper()}"
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            ex = conn.execute(
                "SELECT report_serial FROM aml_regulatory_reports WHERE idem_key = ?",
                (eff_key,),
            ).fetchone()
            if ex is not None:
                return {"report_serial": ex["report_serial"], "status": "REPORTED", "idempotent_hit": True}
            conn.execute(
                """
                INSERT INTO aml_regulatory_reports (
                    idem_key, transfer_ref, payer_org, amount, risk_level, reason, report_serial, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (eff_key, transfer_ref, payer_org, f"{amt:.2f}", risk_level, reason, serial, now),
            )
        return {"report_serial": serial, "status": "REPORTED", "idempotent_hit": False}

    # ---------- 4. 独立外部账本聚合快照与物理写足迹 ----------
    def aggregate_snapshot(self) -> dict[str, Any]:
        with closing(self._connect()) as conn:
            clr_rows = conn.execute("SELECT amount FROM pboc_clearing_instructions").fetchall()
            rev_rows = conn.execute("SELECT amount FROM pboc_transfer_reversals").fetchall()
            open_rows = conn.execute(
                "SELECT account_id FROM pboc_account_filings WHERE filing_kind = 'OPEN'"
            ).fetchall()
            close_rows = conn.execute(
                "SELECT account_id FROM pboc_account_filings WHERE filing_kind = 'CLOSE'"
            ).fetchall()
            enf_rows = conn.execute("SELECT amount FROM pboc_enforcement_receipts").fetchall()
            aml_rows = conn.execute("SELECT transfer_ref FROM aml_regulatory_reports").fetchall()

        clr_total = _q2(sum((_q2(r["amount"]) for r in clr_rows), _ZERO))
        rev_total = _q2(sum((_q2(r["amount"]) for r in rev_rows), _ZERO))
        enf_total = _q2(sum((_q2(r["amount"]) for r in enf_rows), _ZERO))
        return {
            "pboc_clearing_count": len(clr_rows),
            "pboc_clearing_total": f"{clr_total:.2f}",
            "reversal_count": len(rev_rows),
            "reversed_total": f"{rev_total:.2f}",
            "open_account_filing_count": len(open_rows),
            "closed_account_filing_count": len(close_rows),
            "enforcement_debit_count": len(enf_rows),
            "enforcement_debit_total": f"{enf_total:.2f}",
            "aml_suspicious_report_count": len(aml_rows),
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
# 2. 波普尔双世界同态对账探针（大脑总账 vs 独立外部清算/报备/协执账本）
# =====================================================================
def build_reconciliation_probe(runtime: OntologyRuntime) -> CallableSnapshotProbe:
    """独立回读外部 adapters.sqlite3 账本，与大脑总账执行双世界同态对账及物理写足迹核验。"""
    store: ClearingExternalGatewayStore = getattr(runtime, "_clearing_store")

    def _snapshot_m0() -> dict[str, Any]:
        return {"__aggregates__": store.aggregate_snapshot()}

    def _brain_aggregates(rt: OntologyRuntime) -> dict[str, Any]:
        admin_sdk = rt.osdk(Actor(actor_id="__reconcile__", role="admin", unmasked=True))
        accounts = admin_sdk.objects(dom.ClearingAccount).limit(5000).all()
        transfers = admin_sdk.objects(dom.ClearingTransferOrder).limit(5000).all()
        journals = admin_sdk.objects(dom.ClearingJournalEntry).limit(5000).all()
        orders = admin_sdk.objects(dom.JudicialEnforcementOrder).limit(5000).all()

        settled_or_rev = [t for t in transfers if t.status in ("SETTLED", "REVERSED")]
        reversed_trs = [t for t in transfers if t.status == "REVERSED"]
        escrow_releases = [j for j in journals if j.entry_kind == "ESCROW_RELEASE"]
        executed_orders = [o for o in orders if o.status == "EXECUTED"]
        aml_blocked = [t for t in transfers if t.status == "AML_BLOCKED"]

        clr_total = _q2(
            sum((_q2(t.amount) for t in settled_or_rev), _ZERO)
            + sum((_q2(j.debit_amount) for j in escrow_releases), _ZERO)
        )
        rev_total = _q2(sum((_q2(t.amount) for t in reversed_trs), _ZERO))
        enf_total = _q2(
            sum(
                (_q2(o.unfrozen_amount) if o.order_kind == "RULING_REFUND" else _q2(o.debited_amount))
                for o in executed_orders
            )
            if executed_orders
            else _ZERO
        )

        return {
            "pboc_clearing_count": len(settled_or_rev) + len(escrow_releases),
            "pboc_clearing_total": f"{clr_total:.2f}",
            "reversal_count": len(reversed_trs),
            "reversed_total": f"{rev_total:.2f}",
            "open_account_filing_count": len(accounts),
            "closed_account_filing_count": sum(1 for a in accounts if a.status == "CLOSED"),
            "enforcement_debit_count": len(executed_orders),
            "enforcement_debit_total": f"{enf_total:.2f}",
            "aml_suspicious_report_count": len(aml_blocked),
        }

    return CallableSnapshotProbe(
        snapshot_m0_fn=_snapshot_m0,
        brain_aggregates_fn=_brain_aggregates,
        physical_snapshot_fn=store.physical_tables_snapshot,
        expected_tables=ClearingExternalGatewayStore.EXPECTED_TABLES,
    )


# =====================================================================
# 3. 零信任对手方处理器、默认中文人员名录与公开门户网关
# =====================================================================
def _corporate_client_counterparty_handler(req: AgentRequest) -> AgentResult:
    """企业客户终端零信任通知回执（物理隔离银行内部总账）。"""
    return AgentResult(
        status="COMPLETED",
        summary=f"企业客户财务终端已签收回执通知：{req.summary}",
        payload={"acknowledged": True, "operation": req.operation},
    )


def register_default_actors(runtime: OntologyRuntime) -> None:
    """预置全部 5 个内部岗位与司法税务执行官终端真实中文人员名录（零英文字母显示名）。"""
    admin = Actor(actor_id="system:bootstrap", role="admin")
    roster: list[tuple[str, str, str, str]] = [
        ("周慧敏", "human:onboarding_zhou", "AccountOnboardingRole", "role"),
        ("陆明远", "human:onboarding_lu", "AccountOnboardingRole", "role"),
        ("陈志远", "human:operator_chen", "ClearingEscrowOperatorRole", "role"),
        ("许佳宁", "human:operator_xu", "ClearingEscrowOperatorRole", "role"),
        ("王建军", "human:reviewer_wang", "ClearingReviewReversalRole", "role"),
        ("赵文静", "human:reviewer_zhao", "ClearingReviewReversalRole", "role"),
        ("刘国强", "human:judicial_liu", "JudicialEnforcementRole", "role"),
        ("郑晓峰", "human:judicial_zheng", "JudicialEnforcementRole", "role"),
        ("林清雅", "human:aml_lin", "AmlComplianceRole", "role"),
        ("何志明", "human:aml_he", "AmlComplianceRole", "role"),
        ("张法官", "organ:officer_zhang", "EnforcementOfficerTerminal", "organ"),
        ("孙法官", "organ:officer_sun", "EnforcementOfficerTerminal", "organ"),
        ("吴税官", "organ:officer_wu", "EnforcementOfficerTerminal", "organ"),
    ]
    for display_name, actor_id, target_name, target_kind in roster:
        if runtime.actors.get(actor_id) is None:
            runtime.actors.register(
                display_name=display_name,
                actor_id=actor_id,
                target_name=target_name,
                target_kind=target_kind,
                rls_tags={},
                by_actor=admin,
            )


def build_gateway(runtime: OntologyRuntime) -> RuntimeGateway:
    """构造面向外部社会与企业客户的受控公开门户网关（严禁提权或解除脱敏）。"""

    def _resolve_actor(ctx: Mapping[str, Any] | None) -> Actor:
        cid = str((ctx or {}).get("client_id") or "external:client_01").strip() or "external:client_01"
        return Actor(actor_id=cid, role="__public__", rls_tags={}, unmasked=False)

    return RuntimeGateway(runtime, resolve_actor=_resolve_actor)


# =====================================================================
# 4. 统一运行态装配工厂（兼容零参调用与工作台持久化目录透传）
# =====================================================================
def build_runtime(
    brain_db_url: str = "sqlite:///:memory:",
    *,
    db_url: str | None = None,
    adapter_state_dir: str | Path | None = None,
    autonomous_roles: bool = False,
) -> OntologyRuntime:
    """装配中国对公清算与担保托管银行完整企业运行态。"""
    resolved_db = db_url or brain_db_url
    if adapter_state_dir is not None:
        state_path = Path(adapter_state_dir) / "adapters.sqlite3"
    elif resolved_db.startswith("sqlite:///") and ":memory:" not in resolved_db:
        state_path = Path(resolved_db.removeprefix("sqlite:///")).parent / "adapters.sqlite3"
    else:
        state_path = Path(tempfile.mkdtemp(prefix="oo_cn_clearing_ext_")) / "adapters.sqlite3"

    store = ClearingExternalGatewayStore(state_path)
    rt = OntologyRuntime(dom.cn_clearing_settlement, db_url=resolved_db, auto_dispatch=True)
    setattr(rt, "_clearing_store", store)

    # 1) 绑定全部 5 个内部岗位（默认人工工作台模式）
    internal_roles = (
        dom.AccountOnboardingRole,
        dom.ClearingEscrowOperatorRole,
        dom.ClearingReviewReversalRole,
        dom.JudicialEnforcementRole,
        dom.AmlComplianceRole,
    )
    for role_cls in internal_roles:
        if autonomous_roles:
            rt.bind_role(role_cls)
        else:
            rt.bind_human_role(role_cls)

    # 2) 绑定全部 4 个外部确定性系统接口（含跨机构标准信用核验协议与工商/总对总名录查询）
    rt.bind(
        AttestationRegistryProtocol,
        ServiceAdapter({"verify_standing": store.verify_standing}),
    )
    rt.bind(
        dom.BusinessRegistryDirectoryApi,
        ServiceAdapter({"list_registered_enterprises": store.list_registered_enterprises}),
    )
    rt.bind(
        dom.JudicialOrderVerifyApi,
        ServiceAdapter(
            {
                "list_pending_enforcement_orders": store.list_pending_enforcement_orders,
                "verify_enforcement_order": store.verify_enforcement_order,
            }
        ),
    )
    rt.bind(
        dom.PbocClearingGatewayApi,
        ServiceAdapter(
            {
                "submit_clearing_instruction": store.submit_clearing_instruction,
                "record_transfer_reversal": store.record_transfer_reversal,
                "report_account_filing": store.report_account_filing,
                "record_enforcement_receipt": store.record_enforcement_receipt,
                "report_aml_suspicious": store.report_aml_suspicious,
            }
        ),
    )

    # 3) 绑定全部 2 个外部协作者终端（实名执行官收件箱 + 零信任企业客户端）
    rt.bind(
        dom.EnforcementOfficerTerminal,
        AgentAdapter(handler=None, channel="a2a/enforcement-officer-terminal"),
    )
    rt.bind(
        dom.CorporateClientTerminal,
        AgentAdapter(handler=_corporate_client_counterparty_handler, channel="a2a/corporate-client-counterparty"),
    )

    # 4) Post-Commit 回执中继：执行官在实名终端办结送达回执待办后，自动归档协执确认状态
    def _relay_enforcement_ack(event: Any) -> None:
        act = str(getattr(event, "action", ""))
        if not act.endswith(".complete"):
            return
        jud_sdk = rt.osdk(Actor(actor_id="system:enforcement-relay", role="JudicialEnforcementRole"))
        for diff in getattr(event, "diff", ()):
            if diff.entity_type == "ClearingEnforcementNoticeWorkItem" and diff.after.get("status") == "COMPLETED":
                jud_sdk.services.invoke(
                    dom.ClearingOperationsService,
                    "record_enforcement_ack",
                    item_id=diff.entity_id,
                )

    rt.on_commit(_relay_enforcement_ack)

    # 5) 挂载受控公开门户网关并预置真实中文操作人员名录
    rt.gateway = build_gateway(rt)
    register_default_actors(rt)
    return rt
