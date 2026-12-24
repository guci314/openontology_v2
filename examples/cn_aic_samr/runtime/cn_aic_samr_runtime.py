"""中国市场监督管理与工商登记运行态装配（对接电子证照、公示平台、非税对账与外部终端）。

严守前线部署架构边界：
1. 零领域层入侵：电子证照流水、公示系统快照与非税罚款核销回执全部持久化于独立 ``adapters.sqlite3``。
2. 零事务内 IO / 零轮询：证照签发、信用公示与非税核销均经 Post-Commit 事务发件箱幂等外发，
   法定代表人实名核验待办由 ``LegalRepTerminal`` 实名收件箱签报后经 Post-Commit 中继自动核销。
3. 波普尔双世界同态对账：导出 ``build_reconciliation_probe(rt)`` 独立回读 ``adapters.sqlite3``
   外部总账与物理写足迹，与大脑主档、档案台账和罚款核销台账逐项校验。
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

from examples.cn_aic_samr.domain import cn_aic_samr_domain as dom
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


def _q2(val: Any) -> Decimal:
    return Decimal(str(val or "0")).quantize(_TWO_DP, rounding=ROUND_HALF_UP)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# =====================================================================
# 1. 独立外部系统持久化账本（电子营业执照 / 国家企业信用公示 / 非税对账）
# =====================================================================
class SamrExternalLedgerStore:
    """持久化在独立 ``adapters.sqlite3`` 中的电子营业执照、公示平台与非税收入对账账本。"""

    EXPECTED_TABLES: tuple[str, ...] = (
        "electronic_licenses",
        "public_credit_notices",
        "nontax_reconciliations",
        "nontax_payment_vouchers",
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
                CREATE TABLE IF NOT EXISTS electronic_licenses (
                    idem_key TEXT PRIMARY KEY,
                    subject_id TEXT NOT NULL,
                    uscc TEXT NOT NULL,
                    enterprise_name TEXT NOT NULL,
                    legal_rep_name TEXT NOT NULL,
                    registered_capital TEXT NOT NULL,
                    license_action TEXT NOT NULL,
                    decision_no TEXT NOT NULL,
                    license_serial TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS public_credit_notices (
                    idem_key TEXT PRIMARY KEY,
                    subject_id TEXT NOT NULL,
                    uscc TEXT NOT NULL,
                    notice_type TEXT NOT NULL,
                    enterprise_name TEXT NOT NULL,
                    status_summary TEXT NOT NULL,
                    amount TEXT NOT NULL,
                    decision_no TEXT NOT NULL,
                    notice_serial TEXT NOT NULL,
                    published_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS nontax_reconciliations (
                    idem_key TEXT PRIMARY KEY,
                    penalty_id TEXT NOT NULL,
                    decision_no TEXT NOT NULL,
                    payment_code TEXT NOT NULL,
                    entry_kind TEXT NOT NULL,
                    amount TEXT NOT NULL,
                    nontax_serial TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS nontax_payment_vouchers (
                    payment_code TEXT PRIMARY KEY,
                    decision_no TEXT NOT NULL,
                    paid_amount TEXT NOT NULL,
                    voucher_status TEXT NOT NULL,
                    bank_channel TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'SEED'
                );
                """
            )
            # 兼容已有旧表（补充 source 字段）
            cols = {
                r["name"]
                for r in conn.execute("PRAGMA table_info(nontax_payment_vouchers)").fetchall()
            }
            if "source" not in cols:
                conn.execute("ALTER TABLE nontax_payment_vouchers ADD COLUMN source TEXT NOT NULL DEFAULT 'SYNCED'")

    def register_nontax_voucher(
        self,
        *,
        decision_no: str,
        payment_code: str,
        paid_amount: Decimal | str,
        voucher_status: str = "已缴讫",
        bank_channel: str = "财政非税国库直连渠道",
        source: str = "SEED",
    ) -> None:
        amt = _q2(paid_amount)
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO nontax_payment_vouchers (
                    payment_code, decision_no, paid_amount, voucher_status, bank_channel, source
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (payment_code.strip().upper(), decision_no.strip(), f"{amt:.2f}", voucher_status, bank_channel, source),
            )

    def register_payment_voucher(
        self,
        *,
        voucher_id: str,
        decision_no: str,
        payment_code: str,
        paid_amount: Decimal | str,
        voucher_status: str,
        bank_channel: str,
        idem_key: str,
    ) -> dict[str, Any]:
        amt = _q2(paid_amount)
        pcode = payment_code.strip().upper()
        dec = decision_no.strip()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT voucher_status, source FROM nontax_payment_vouchers WHERE payment_code = ?",
                (pcode,),
            ).fetchone()
            if existing is not None and existing["source"] == "SYNCED" and existing["voucher_status"] == voucher_status:
                return {
                    "voucher_id": voucher_id,
                    "payment_code": pcode,
                    "voucher_status": voucher_status,
                    "idempotent_hit": True,
                }
            conn.execute(
                """
                INSERT OR REPLACE INTO nontax_payment_vouchers (
                    payment_code, decision_no, paid_amount, voucher_status, bank_channel, source
                ) VALUES (?, ?, ?, ?, ?, 'SYNCED')
                """,
                (pcode, dec, f"{amt:.2f}", voucher_status, bank_channel),
            )
        return {
            "voucher_id": voucher_id,
            "payment_code": pcode,
            "voucher_status": voucher_status,
            "idem_key": idem_key,
            "idempotent_hit": False,
        }

    def issue_or_update_license(
        self,
        *,
        subject_id: str,
        uscc: str,
        enterprise_name: str,
        legal_rep_name: str,
        registered_capital: Decimal | str,
        license_action: str,
        decision_no: str,
        idem_key: str,
    ) -> dict[str, Any]:
        cap = _q2(registered_capital)
        eff_key = idem_key or f"LIC-{subject_id}-{license_action}-{decision_no}"
        serial = f"ELIC-{uscc[-6:]}-{hashlib.sha256(eff_key.encode('utf-8')).hexdigest()[:8].upper()}"
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT license_serial, license_action FROM electronic_licenses WHERE idem_key = ?",
                (eff_key,),
            ).fetchone()
            if existing is not None:
                return {
                    "license_serial": existing["license_serial"],
                    "license_action": existing["license_action"],
                    "idempotent_hit": True,
                }
            conn.execute(
                """
                INSERT INTO electronic_licenses (
                    idem_key, subject_id, uscc, enterprise_name, legal_rep_name,
                    registered_capital, license_action, decision_no, license_serial, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    eff_key,
                    subject_id,
                    uscc,
                    enterprise_name,
                    legal_rep_name,
                    f"{cap:.2f}",
                    license_action,
                    decision_no,
                    serial,
                    now,
                ),
            )
        return {"license_serial": serial, "license_action": license_action, "idempotent_hit": False}

    def publish_credit_notice(
        self,
        *,
        subject_id: str,
        uscc: str,
        notice_type: str,
        enterprise_name: str,
        status_summary: str,
        amount: Decimal | str,
        decision_no: str,
        idem_key: str,
    ) -> dict[str, Any]:
        amt = _q2(amount)
        eff_key = idem_key or f"PUB-{subject_id}-{notice_type}-{decision_no}"
        serial = f"GSXT-{hashlib.sha256(eff_key.encode('utf-8')).hexdigest()[:10].upper()}"
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT notice_serial FROM public_credit_notices WHERE idem_key = ?",
                (eff_key,),
            ).fetchone()
            if existing is not None:
                return {
                    "notice_serial": existing["notice_serial"],
                    "status": "PUBLISHED",
                    "idempotent_hit": True,
                }
            conn.execute(
                """
                INSERT INTO public_credit_notices (
                    idem_key, subject_id, uscc, notice_type, enterprise_name,
                    status_summary, amount, decision_no, notice_serial, published_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    eff_key,
                    subject_id,
                    uscc,
                    notice_type,
                    enterprise_name,
                    status_summary,
                    f"{amt:.2f}",
                    decision_no,
                    serial,
                    now,
                ),
            )
        return {"notice_serial": serial, "status": "PUBLISHED", "idempotent_hit": False}

    def query_payment_voucher(self, *, decision_no: str, payment_code: str) -> dict[str, Any]:
        pcode = payment_code.strip().upper()
        dec = decision_no.strip()
        with closing(self._connect()) as conn:
            row = conn.execute(
                """
                SELECT decision_no, payment_code, paid_amount, voucher_status, bank_channel
                FROM nontax_payment_vouchers
                WHERE payment_code = ?
                """,
                (pcode,),
            ).fetchone()
        if row is None:
            return {
                "decision_no": dec,
                "payment_code": pcode,
                "matched": False,
                "paid_amount": "0.00",
                "voucher_status": "未查询到非税缴款凭证",
                "bank_channel": "",
            }
        if row["decision_no"] != dec:
            return {
                "decision_no": dec,
                "payment_code": pcode,
                "matched": False,
                "paid_amount": "0.00",
                "voucher_status": "决定号与缴款码不匹配",
                "bank_channel": row["bank_channel"],
            }
        is_settled = row["voucher_status"] == "已缴讫"
        return {
            "decision_no": dec,
            "payment_code": pcode,
            "matched": is_settled,
            "paid_amount": row["paid_amount"],
            "voucher_status": row["voucher_status"],
            "bank_channel": row["bank_channel"],
        }

    def record_fine_reconciliation(
        self,
        *,
        penalty_id: str,
        decision_no: str,
        payment_code: str,
        entry_kind: str,
        amount: Decimal | str,
        idem_key: str,
    ) -> dict[str, Any]:
        amt = _q2(amount)
        eff_key = idem_key or f"FIN-{entry_kind}-{penalty_id}-{payment_code}"
        serial = f"NTX-REC-{hashlib.sha256(eff_key.encode('utf-8')).hexdigest()[:10].upper()}"
        now = _now_iso()
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT nontax_serial, entry_kind FROM nontax_reconciliations WHERE idem_key = ?",
                (eff_key,),
            ).fetchone()
            if existing is not None:
                return {
                    "nontax_serial": existing["nontax_serial"],
                    "entry_kind": existing["entry_kind"],
                    "idempotent_hit": True,
                }
            conn.execute(
                """
                INSERT INTO nontax_reconciliations (
                    idem_key, penalty_id, decision_no, payment_code, entry_kind,
                    amount, nontax_serial, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (eff_key, penalty_id, decision_no, payment_code.strip().upper(), entry_kind, f"{amt:.2f}", serial, now),
            )
        return {"nontax_serial": serial, "entry_kind": entry_kind, "idempotent_hit": False}

    def aggregate_snapshot(self) -> dict[str, Any]:
        with closing(self._connect()) as conn:
            lic_rows = conn.execute("SELECT subject_id, license_action FROM electronic_licenses").fetchall()
            notice_count = conn.execute("SELECT COUNT(*) AS c FROM public_credit_notices").fetchone()["c"]
            settle_rows = conn.execute(
                "SELECT amount FROM nontax_reconciliations WHERE entry_kind IN ('SETTLE', '非税实缴核销')"
            ).fetchall()
            refund_rows = conn.execute(
                "SELECT amount FROM nontax_reconciliations WHERE entry_kind IN ('REFUND', '超缴差额退付')"
            ).fetchall()
            synced_vouchers = conn.execute(
                "SELECT voucher_status FROM nontax_payment_vouchers WHERE source = 'SYNCED'"
            ).fetchall()

        issued_subjs = {
            r["subject_id"] for r in lic_rows if r["license_action"] in ("ISSUE", "签发电子营业执照")
        }
        dereg_subjs = {
            r["subject_id"] for r in lic_rows if r["license_action"] in ("DEREGISTER", "注销电子营业执照")
        }
        revoked_subjs = {
            r["subject_id"] for r in lic_rows if r["license_action"] in ("REVOKE", "吊销营业执照")
        }
        settled_total = _q2(sum((_q2(r["amount"]) for r in settle_rows), _ZERO))
        refund_total = _q2(sum((_q2(r["amount"]) for r in refund_rows), _ZERO))

        return {
            "issued_enterprise_count": len(issued_subjs),
            "deregistered_enterprise_count": len(dereg_subjs),
            "revoked_enterprise_count": len(revoked_subjs),
            "license_event_count": len(lic_rows),
            "credit_notice_count": int(notice_count),
            "synced_nontax_voucher_count": len(synced_vouchers),
            "synced_nontax_confirmed_count": sum(1 for r in synced_vouchers if r["voucher_status"] == "已缴讫"),
            "fine_settlement_count": len(settle_rows),
            "fine_settled_total": f"{settled_total:.2f}",
            "fine_refund_count": len(refund_rows),
            "fine_refund_total": f"{refund_total:.2f}",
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
# 2. 波普尔双世界同态对账探针（大脑总账 vs 独立电子证照/公示/非税库）
# =====================================================================
def build_reconciliation_probe(runtime: OntologyRuntime) -> CallableSnapshotProbe:
    """独立回读外部电子证照、公示与非税对账数据库，与大脑执行双世界同态对账。"""
    store: SamrExternalLedgerStore = getattr(runtime, "_samr_store")

    def _snapshot_m0() -> dict[str, Any]:
        return {"__aggregates__": store.aggregate_snapshot()}

    def _brain_aggregates(rt: OntologyRuntime) -> dict[str, Any]:
        admin_sdk = rt.osdk(Actor(actor_id="__reconcile__", role="admin", unmasked=True))
        enterprises = admin_sdk.objects(dom.EnterpriseSubject).limit(5000).all()
        archives = admin_sdk.objects(dom.RegistrationArchive).limit(5000).all()
        reports = admin_sdk.objects(dom.AnnualReport).limit(5000).all()
        abnormals = admin_sdk.objects(dom.AbnormalDirectoryRecord).limit(5000).all()
        blacklists = admin_sdk.objects(dom.BlacklistRecord).limit(5000).all()
        penalties = admin_sdk.objects(dom.AdministrativePenalty).limit(5000).all()
        vouchers = admin_sdk.objects(dom.NonTaxPaymentVoucher).limit(5000).all()
        fine_entries = admin_sdk.objects(dom.FineSettlementLedger).limit(5000).all()

        lic_events = [
            a
            for a in archives
            if a.event_type
            in ("ESTABLISH", "CHANGE_LEGAL_REP", "CHANGE_CAPITAL", "REVOKE_CHANGE", "DEREGISTER", "REVOKE_LICENSE")
        ]
        credit_notices = (
            len(lic_events)
            + len(reports)
            + len(abnormals)
            + sum(1 for a in abnormals if a.status == "REMOVED")
            + sum(1 for p in penalties if p.decided_at is not None)
            + sum(1 for b in blacklists if b.listed_at is not None)
            + sum(1 for b in blacklists if b.repaired_at is not None)
        )
        settle_entries = [e for e in fine_entries if e.entry_kind == "SETTLE"]
        refund_entries = [e for e in fine_entries if e.entry_kind == "REFUND"]
        settled_total = _q2(sum((_q2(e.amount) for e in settle_entries), _ZERO))
        refund_total = _q2(sum((_q2(e.amount) for e in refund_entries), _ZERO))

        return {
            "issued_enterprise_count": len(enterprises),
            "deregistered_enterprise_count": sum(1 for e in enterprises if e.status == "DEREGISTERED"),
            "revoked_enterprise_count": sum(1 for e in enterprises if e.status == "REVOKED"),
            "license_event_count": len(lic_events),
            "credit_notice_count": credit_notices,
            "synced_nontax_voucher_count": len(vouchers),
            "synced_nontax_confirmed_count": sum(1 for v in vouchers if v.status in ("PAID_CONFIRMED", "RECONCILED")),
            "fine_settlement_count": len(settle_entries),
            "fine_settled_total": f"{settled_total:.2f}",
            "fine_refund_count": len(refund_entries),
            "fine_refund_total": f"{refund_total:.2f}",
        }

    return CallableSnapshotProbe(
        snapshot_m0_fn=_snapshot_m0,
        brain_aggregates_fn=_brain_aggregates,
        physical_snapshot_fn=store.physical_tables_snapshot,
        expected_tables=SamrExternalLedgerStore.EXPECTED_TABLES,
    )


# =====================================================================
# 3. 外部经办人零信任通知处理器与默认中文实名人员名录
# =====================================================================
def _applicant_counterparty_handler(req: AgentRequest) -> AgentResult:
    """零信任企业经办人终端通知回执（严禁触碰任何内部登记监管本体状态）。"""
    return AgentResult(
        status="COMPLETED",
        summary=f"企业经办人终端已签收通知：{req.summary}",
        payload={"acknowledged": True, "operation": req.operation},
    )


def register_default_actors(runtime: OntologyRuntime) -> None:
    """预置中国市场监管全部内部岗位与法定代表人实名终端真实中文人员名录。"""
    admin = Actor(actor_id="system:bootstrap", role="admin")
    roster: tuple[tuple[str, str, str, str], ...] = (
        ("林晓慧", "human:intake_lin", "RegistrationIntakeRole", "role"),
        ("许文静", "human:intake_xu", "RegistrationIntakeRole", "role"),
        ("周志远", "human:approval_zhou", "RegistrationApprovalRole", "role"),
        ("顾明诚", "human:approval_gu", "RegistrationApprovalRole", "role"),
        ("吴建华", "human:credit_wu", "CreditSupervisionRole", "role"),
        ("方思敏", "human:credit_fang", "CreditSupervisionRole", "role"),
        ("郑国强", "human:enforce_zheng", "EnforcementOfficerRole", "role"),
        ("马海涛", "human:enforce_ma", "EnforcementOfficerRole", "role"),
        ("钱淑芬", "human:finance_qian", "FineSettlementRole", "role"),
        ("孙丽华", "human:finance_sun", "FineSettlementRole", "role"),
        ("沈正平", "human:legal_shen", "LegalSupervisionRole", "role"),
        ("韩明远", "human:legal_han", "LegalSupervisionRole", "role"),
        ("陈宏伟", "organ:legal_rep_chen", "LegalRepTerminal", "organ"),
        ("林嘉豪", "organ:legal_rep_lin", "LegalRepTerminal", "organ"),
        ("赵明月", "organ:legal_rep_zhao", "LegalRepTerminal", "organ"),
    )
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
    """构造面向社会公众与跨组织调用方的受控零信任公开网关（严禁提权或解除脱敏）。"""

    def _resolve_actor(ctx: Mapping[str, Any] | None) -> Actor:
        cid = str((ctx or {}).get("client_id") or "external:public_querier").strip() or "external:public_querier"
        return Actor(actor_id=cid, role="__public__", rls_tags={}, unmasked=False)

    return RuntimeGateway(runtime, resolve_actor=_resolve_actor)


# =====================================================================
# 4. 统一企业运行态装配工厂（支持零参调用与工作台持久化目录透传）
# =====================================================================
def build_runtime(
    brain_db_url: str = "sqlite:///:memory:",
    *,
    db_url: str | None = None,
    adapter_state_dir: str | Path | None = None,
    autonomous_roles: bool = False,
) -> OntologyRuntime:
    """装配中国市场监督管理与工商登记完整企业运行态。"""
    resolved_db = db_url or brain_db_url
    if adapter_state_dir is not None:
        state_path = Path(adapter_state_dir) / "adapters.sqlite3"
    elif resolved_db.startswith("sqlite:///") and ":memory:" not in resolved_db:
        state_path = Path(resolved_db.removeprefix("sqlite:///")).parent / "adapters.sqlite3"
    else:
        state_path = Path(tempfile.mkdtemp(prefix="oo_cn_aic_samr_ext_")) / "adapters.sqlite3"

    store = SamrExternalLedgerStore(state_path)
    rt = OntologyRuntime(dom.cn_aic_samr, db_url=resolved_db, auto_dispatch=True)
    setattr(rt, "_samr_store", store)

    # 1) 绑定全部 6 个内部治理岗位（默认人工工作台模式）
    internal_roles = (
        dom.RegistrationIntakeRole,
        dom.RegistrationApprovalRole,
        dom.CreditSupervisionRole,
        dom.EnforcementOfficerRole,
        dom.FineSettlementRole,
        dom.LegalSupervisionRole,
    )
    for role_cls in internal_roles:
        if autonomous_roles:
            rt.bind_role(role_cls)
        else:
            rt.bind_human_role(role_cls)

    # 2) 绑定全部 2 个外部确定性系统接口
    rt.bind(
        dom.ElectronicLicenseApi,
        ServiceAdapter(
            {
                "issue_or_update_license": store.issue_or_update_license,
                "publish_credit_notice": store.publish_credit_notice,
            }
        ),
    )
    rt.bind(
        dom.NonTaxPaymentApi,
        ServiceAdapter(
            {
                "query_payment_voucher": store.query_payment_voucher,
                "register_payment_voucher": store.register_payment_voucher,
                "record_fine_reconciliation": store.record_fine_reconciliation,
            }
        ),
    )

    # 3) 绑定全部 2 个外部协作者终端（实名机构收件箱 + 零信任对手方）
    rt.bind(
        dom.LegalRepTerminal,
        AgentAdapter(handler=None, channel="a2a/legal-rep-terminal"),
    )
    rt.bind(
        dom.EnterpriseApplicantTerminal,
        AgentAdapter(handler=_applicant_counterparty_handler, channel="a2a/applicant-counterparty"),
    )

    # 4) Post-Commit 回执中继：
    #    - 法定代表人本人终端办结实名核验后，自动回写登记申请核验结论；
    #    - 二道防线法制审核监督岗在待办直接办结/驳回「法制审核监督待办」或驳回「信用修复复核待办」时，
    #      以原实际经办人身份严格联动对应处罚/黑名单正式业务服务（完整保留职责分离与外部公示对账）。
    def _relay_work_item_receipts(event: Any) -> None:
        act = str(getattr(event, "action", ""))
        if not (act.endswith(".complete") or act.endswith(".reject")):
            return
        intake_sdk = rt.osdk(Actor(actor_id="system:identity-relay", role="RegistrationIntakeRole"))
        for diff in getattr(event, "diff", ()):
            after = diff.after if isinstance(diff.after, Mapping) else {}
            wi_status = str(after.get("status") or "")
            if wi_status not in ("COMPLETED", "REJECTED"):
                continue

            if diff.entity_type == "SamrIdentityVerifyWorkItem":
                intake_sdk.services.invoke(
                    dom.SamrRegistryService,
                    "apply_identity_verify_receipt",
                    item_id=diff.entity_id,
                )
                continue

            if diff.entity_type == "SamrLegalReviewWorkItem":
                admin_read = rt.osdk(Actor(actor_id="system:legal-relay-reader", role="admin"))
                wi = admin_read.objects(dom.SamrLegalReviewWorkItem).get(diff.entity_id)
                if wi is None:
                    continue
                review_kind = str(wi.review_kind or "")
                target_ref_id = str(wi.target_ref_id or "").strip()
                if not target_ref_id:
                    continue
                claimed_by = str(wi.claimed_by or "").strip() or "system:legal-relay"
                relay_role = (
                    "admin"
                    if claimed_by.startswith("admin:") or claimed_by == "system:bootstrap"
                    else "LegalSupervisionRole"
                )
                legal_sdk = rt.osdk(Actor(actor_id=claimed_by, role=relay_role))
                rp = wi.result_payload if isinstance(wi.result_payload, Mapping) else {}
                resolution = str(wi.resolution or "").strip()
                note = str(rp.get("review_note") or resolution or "").strip()
                is_rejected = (wi_status == "REJECTED") or (rp.get("approved") is False)

                if review_kind == "PENALTY":
                    pen = legal_sdk.objects(dom.AdministrativePenalty).get(target_ref_id)
                    if pen is None or pen.status != "PENDING_LEGAL_REVIEW":
                        continue
                    if is_rejected:
                        legal_sdk.services.invoke(
                            dom.SamrRegistryService,
                            "revoke_administrative_penalty",
                            penalty_id=target_ref_id,
                            reason=note or "法制审核监督待办驳回，不予批准下达",
                        )
                    else:
                        legal_sdk.services.invoke(
                            dom.SamrRegistryService,
                            "approve_administrative_penalty",
                            penalty_id=target_ref_id,
                            review_note=note or "经法制审核程序合法、裁量适当，准予下达处罚决定",
                        )
                elif review_kind == "BLACKLIST":
                    blk = legal_sdk.objects(dom.BlacklistRecord).get(target_ref_id)
                    if blk is None or blk.status != "PENDING_LEGAL_REVIEW":
                        continue
                    if is_rejected:
                        legal_sdk.services.invoke(
                            dom.SamrRegistryService,
                            "reject_blacklist_listing",
                            blacklist_id=target_ref_id,
                            reason=note or "法制审核监督待办驳回，不予列入严重违法失信名单",
                        )
                    else:
                        legal_sdk.services.invoke(
                            dom.SamrRegistryService,
                            "approve_blacklist_listing",
                            blacklist_id=target_ref_id,
                            review_note=note or "经法制审核符合严重违法失信列入条件，准予列入并公示",
                        )
                continue

            if diff.entity_type == "SamrCreditRepairWorkItem":
                admin_read = rt.osdk(Actor(actor_id="system:legal-relay-reader", role="admin"))
                wi = admin_read.objects(dom.SamrCreditRepairWorkItem).get(diff.entity_id)
                if wi is None:
                    continue
                blk_id = str(wi.blacklist_id or "").strip()
                if not blk_id:
                    continue
                rp = wi.result_payload if isinstance(wi.result_payload, Mapping) else {}
                is_rejected = (wi_status == "REJECTED") or (rp.get("approved") is False)
                if not is_rejected:
                    continue
                claimed_by = str(wi.claimed_by or "").strip() or "system:legal-relay"
                relay_role = (
                    "admin"
                    if claimed_by.startswith("admin:") or claimed_by == "system:bootstrap"
                    else "LegalSupervisionRole"
                )
                legal_sdk = rt.osdk(Actor(actor_id=claimed_by, role=relay_role))
                blk = legal_sdk.objects(dom.BlacklistRecord).get(blk_id)
                if blk is None or blk.status != "REPAIR_PENDING":
                    continue
                resolution = str(wi.resolution or "").strip()
                note = str(rp.get("review_note") or resolution or "").strip()
                legal_sdk.services.invoke(
                    dom.SamrRegistryService,
                    "reject_credit_repair",
                    blacklist_id=blk_id,
                    reason=note or "法制复核驳回信用修复申请，维持严重违法失信名单",
                )

    rt.on_commit(_relay_work_item_receipts)

    # 5) 预置全部中文实名人员名录并挂载公开查询网关
    register_default_actors(rt)
    setattr(rt, "gateway", build_gateway(rt))
    return rt
