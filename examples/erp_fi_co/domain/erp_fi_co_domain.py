"""企业财务总账、管理会计与固定资产（ERP FI/CO/AA）纯业务领域模型（Pure PIM）。

本模块严守纯领域蓝图边界：零数据库驱动、零网络 IO、零外部系统同步技术字段。
锚定中国境内集团财务共享服务中心（SSC）统一日记账（Universal Journal）多公司代码核算治理：
1. 财务内控政策与法定红线锁定：复式记账借贷严格零差额守恒、会计期间关账不可逆、制单复核审批职责分离（SoD）、
   固定资产法定最低折旧年限下限（《企业所得税法实施条例》第 60 条）、严禁试算不平时表外调平；
2. 统一日记账核心凭证（FI 总账 + CO 成本/利润中心 + CAS/IFRS 双轨映射同源落账）：已过账凭证不可修改抹除，
   更正仅允许在开放期间通过红字冲销生成反向凭证，且累计冲销金额严禁超过原凭证金额；
3. 大额手工调账与防拆单规避治理：按「制单人 × 会计期间 × 公司代码 × 借方科目 × 对方单位」累计净额判定阈值，
   命中拆单自动冻结全批并升级至外部财务总监终端（CfoApprovalTerminal）及内审监督终端（ExternalAuditTerminal），
   强制一级复核与二级终审双层闭环，严禁制单人自审、代理自审或部分审批抢跑过账；
4. 往来未清项与银企唯一回单清账：同一银行回单号全局唯一防重，核销金额严守剩余未清余额守恒，支持冲销回退恢复余额；
5. 管理会计跨成本中心分摊：单张统一日记账凭证同步归集多目标成本中心与利润中心，借贷严格 0.00 守恒；
6. 固定资产全生命周期：购置入账、月度折旧守恒（累计折旧 + 减值准备 ≤ 原值 - 残值）、法定年限与加速折旧备案审批、
   大额固定资产减值准备 CAS/IFRS 双轨审批入账、实物报废停提与凭处置证明清理结转损益；
7. 会计期间不可逆关账与外部只读试算查验台：关账前强制校验 0.00 试算平衡与未决审批清零，固化不可变试算平衡快照，
   对外公开查验台严格裁剪内部备注与个人敏感银行信息。
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Annotated, Any, ClassVar

from openontology import (
    AgentInterface,
    Entity,
    InvariantError,
    Ontology,
    ReadContext,
    Ref,
    Role,
    Service,
    ServiceInterface,
    TxContext,
    Value,
    WorkItem,
    field,
    op,
    skill,
    sop,
)

DEFAULT_SSC_GROUP = "华东集团共享财务中心"
_ZERO = Decimal("0.00")
_HUNDRED = Decimal("100.00")
_TWO_DP = Decimal("0.01")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MOBILE_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d(?:[\s-]?\d{4}){2}(?!\d)")
_ID_CARD_18_RE = re.compile(
    r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)"
)
_BANK_CARD_RE = re.compile(r"(?<!\d)\d{16,19}(?!\d)")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_BANK_RECEIPT_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])(?:BNK|BK|RCPT)[-_A-Z0-9]{4,}(?![A-Za-z0-9])", re.IGNORECASE)
_COMPANY_NAME_RE = re.compile(
    r"[\u4e00-\u9fff]{2,18}(?:有限责任公司|股份有限公司|集团有限公司|有限公司|集团公司|咨询公司|会计师事务所|事务所)"
)
_PERSONAL_CONTACT_RE = re.compile(r"(?:联系电话|个人手机|手机号|联系人|收款人)[：:\s]*[\u4e00-\u9fffA-Za-z0-9\-]{2,20}")
_LEGAL_ENTITY_SUFFIXES: tuple[str, ...] = (
    "有限责任公司",
    "股份有限公司",
    "集团有限公司",
    "有限公司",
    "集团公司",
    "会计师事务所",
    "咨询公司",
    "事务所",
    "集团",
    "公司",
)
_SENSITIVE_LEAK_TOKENS: tuple[str, ...] = (
    "个人银行卡",
    "银行卡号",
    "离职补偿",
    "个人薪酬",
    "员工薪酬",
    "身份证号",
    "减值估计草稿",
    "个人手机",
    "手机号",
    "联系电话",
    "家庭住址",
    "私户",
)

STATUTORY_MIN_LIFE_YEARS: dict[str, int] = {
    "BUILDING": 20,
    "MACHINERY": 10,
    "FURNITURE": 5,
    "VEHICLE": 4,
    "ELECTRONIC": 3,
}

_ASSET_CATEGORY_LABELS: dict[str, str] = {
    "BUILDING": "房屋建筑物",
    "MACHINERY": "机器设备",
    "FURNITURE": "器具家具",
    "VEHICLE": "运输工具",
    "ELECTRONIC": "电子设备",
}

_VOUCHER_KIND_LABELS: dict[str, str] = {
    "STANDARD": "标准业务凭证",
    "MANUAL_ADJUSTMENT": "手工调账凭证",
    "REVERSAL": "红字冲销凭证",
    "CLEARING": "银行清账凭证",
    "CO_ALLOCATION": "成本中心分摊凭证",
    "FA_ACQUISITION": "固定资产购置凭证",
    "FA_DEPRECIATION": "固定资产折旧凭证",
    "FA_IMPAIRMENT": "固定资产减值凭证",
    "FA_RETIREMENT": "固定资产报废清理凭证",
}

_ADJUSTMENT_TYPE_LABELS: dict[str, str] = {
    "GENERAL": "一般手工调账",
    "PRIOR_PERIOD_CORRECTION": "以前年度损益跨期更正",
    "ASSET_IMPAIRMENT": "固定资产减值准备（CAS/IFRS双轨）",
}

_APPROVAL_DECISION_LABELS: dict[str, str] = {
    "PENDING": "待审批裁定",
    "APPROVED": "已批准通过",
    "REJECTED": "已驳回退回",
}

_ALERT_TYPE_LABELS: dict[str, str] = {
    "SOD_CONFLICT": "职责分离冲突告警",
    "SPLIT_EVASION_ALERT": "拆单规避大额阈值告警",
    "CLOSED_PERIOD_BLOCK": "已关账期间倒签拦截",
    "CLEARING_VIOLATION": "回单重复或超额清账告警",
    "ASSET_COMPLIANCE_ALERT": "固定资产折旧或报废合规告警",
}

_CFO_CHOICE_LABELS: dict[str, str] = {
    "organ:cfo_he": "何志远（集团财务总监）",
    "organ:cfo_xu": "徐明芳（集团副财务总监）",
}
_AUDITOR_CHOICE_LABELS: dict[str, str] = {
    "organ:auditor_sun": "孙建国（外部审计督导）",
    "organ:auditor_qian": "钱静（内审合规督导）",
}
_ACTOR_DISPLAY_MAP: dict[str, str] = {
    "human:steward_lin": "林晓梅",
    "human:gl_wang": "王蕾",
    "human:cashier_chen": "陈昊",
    "human:reviewer_li": "李强",
    "human:period_zhou": "周岚",
    "human:compliance_wu": "吴明远",
    **_CFO_CHOICE_LABELS,
    **_AUDITOR_CHOICE_LABELS,
}


def _q2(val: Decimal | str | int | float) -> Decimal:
    return Decimal(str(val)).quantize(_TWO_DP, rounding=ROUND_HALF_UP)


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _actor_zh(actor_id: str) -> str:
    aid = (actor_id or "").strip()
    return _ACTOR_DISPLAY_MAP.get(aid, aid)


def _state_zh(ecls: type[Entity], status: str) -> str:
    return str(getattr(ecls, "__state_labels__", {}).get(status, status))


def _truncate_summary(text: str, max_len: int = 24) -> str:
    """截断较长业务摘要并保证中英文括号成对闭合、不遗留残缺标点。"""
    s = re.sub(r"\s+", " ", (text or "").strip())
    if len(s) <= max_len:
        return s
    cut = s[: max(1, max_len - 1)].rstrip(" ，,。；;：:·-—")
    # 清理末尾悬空的开括号
    while cut and cut[-1] in ("（", "(", "「", "【", "《"):
        cut = cut[:-1].rstrip(" ，,。；;：:·-—")
    pairs = (("（", "）"), ("(", ")"), ("「", "」"), ("【", "】"), ("《", "》"))
    closings = ""
    for op_ch, cl_ch in pairs:
        diff = cut.count(op_ch) - cut.count(cl_ch)
        if diff > 0:
            closings += cl_ch * diff
    return f"{cut}…{closings}"


def _contains_sensitive_leak(text: str) -> bool:
    s = (text or "").strip()
    if not s:
        return False
    return bool(
        any(tok in s for tok in _SENSITIVE_LEAK_TOKENS)
        or _MOBILE_PHONE_RE.search(s)
        or _ID_CARD_18_RE.search(s)
        or _BANK_CARD_RE.search(s)
        or _EMAIL_RE.search(s)
    )


def _assert_no_sensitive_leak(text: str, field_label: str = "文本字段") -> None:
    if _contains_sensitive_leak(text):
        raise InvariantError(
            f"{field_label}包含个人手机号、身份证号、未脱敏银行卡号或个人敏感隐私信息，违反个人信息保护与财务内控脱敏红线，已坚决拦截",
            code="SENSITIVE_TEXT_LEAK",
        )


def _build_counterparty_scrub_tokens(names: list[str]) -> list[str]:
    """收集往来客户/供应商全称及其去公司后缀简称，用于对外公开摘要彻底脱敏。"""
    tokens: set[str] = set()
    for raw in names:
        nm = (raw or "").strip()
        if len(nm) >= 2:
            tokens.add(nm)
        stem = nm
        for sfx in _LEGAL_ENTITY_SUFFIXES:
            if stem.endswith(sfx) and len(stem) - len(sfx) >= 3:
                stem = stem[: -len(sfx)].strip()
                break
        if len(stem) >= 4:
            tokens.add(stem)
    return sorted(tokens, key=len, reverse=True)


def _sanitize_public_voucher_summary(
    entry: FiJournalEntry,
    *,
    counterparty_tokens: list[str],
    receipt_tokens: list[str],
    clearing_kind_by_entry: dict[str, str],
) -> str:
    """对外公开脱敏凭证摘要：绝不向公众暴露个人联系方式、具体银行回单流水号或往来单位全称。"""
    if entry.voucher_kind == "CLEARING":
        ckind = clearing_kind_by_entry.get(entry.id, "")
        if ckind == "AR":
            return "应收账款银行回单清账核销（回单流水与往来单位已脱敏）"
        if ckind == "AP":
            return "应付账款银行回单清账核销（回单流水与往来单位已脱敏）"
        return "银行回单往来清账核销（回单流水与往来单位已脱敏）"

    text = (entry.summary or "").strip()
    if not text:
        return _VOUCHER_KIND_LABELS.get(entry.voucher_kind, "已过账会计凭证")

    for rno in receipt_tokens:
        if rno and rno in text:
            text = text.replace(rno, "***（回单号已脱敏）")
    if entry.source_doc_ref and len(entry.source_doc_ref.strip()) >= 6 and entry.source_doc_ref.strip() in text:
        text = text.replace(entry.source_doc_ref.strip(), "***（单据号已脱敏）")
    text = _BANK_RECEIPT_TOKEN_RE.sub("***（回单号已脱敏）", text)

    for cp in counterparty_tokens:
        if cp and cp in text:
            text = text.replace(cp, "某往来单位（已脱敏）")
    text = _COMPANY_NAME_RE.sub("某往来单位（已脱敏）", text)
    text = text.replace("「某往来单位（已脱敏）」", "某往来单位（已脱敏）")

    text = _PERSONAL_CONTACT_RE.sub("联系方式已脱敏", text)
    text = _MOBILE_PHONE_RE.sub("***（已脱敏）", text)
    text = _ID_CARD_18_RE.sub("***（已脱敏）", text)
    text = _BANK_CARD_RE.sub("***（已脱敏）", text)
    text = _EMAIL_RE.sub("***（已脱敏）", text)
    for tok in _SENSITIVE_LEAK_TOKENS:
        if tok in text:
            text = text.replace(tok, "敏感信息已脱敏")
    text = re.sub(r"(?:某往来单位（已脱敏）)+", "某往来单位（已脱敏）", text)
    return text


def _mask_bank_last4(raw: str) -> str:
    s = (raw or "").strip()
    if not s:
        return "****0000"
    digits = re.sub(r"\D", "", s)
    if len(digits) >= 12:
        raise InvariantError(
            "严禁在财务台账中录入完整未脱敏银行卡号，请仅提供后 4 位尾号",
            code="UNMASKED_BANK_ACCOUNT_FORBIDDEN",
        )
    tail = digits[-4:] if len(digits) >= 4 else digits.zfill(4)
    return f"****{tail}"


def _resolve_posting_date(tx: TxContext, period: FiPeriodControl, posting_date: str) -> str:
    d = (posting_date or "").strip()
    if not d:
        return f"{period.period_key}-15"
    if not _DATE_RE.match(d):
        raise InvariantError("记账日期格式无效，须为 YYYY-MM-DD（例如 2025-03-15）", code="POSTING_DATE_INVALID")
    if d[:7] != period.period_key:
        closed_hit = [
            p
            for p in tx.query(FiPeriodControl, company_code=period.company_code, period_key=d[:7])
            if p.status == "CLOSED"
        ]
        if closed_hit:
            raise InvariantError(
                f"记账日期 {d} 落入已关账且不可逆会计期间 {d[:7]}，严禁倒签凭证",
                code="PERIOD_CLOSED_IRREVERSIBLE",
            )
        raise InvariantError(
            f"记账日期 {d} 不属于所选会计期间 {period.period_key}，严禁跨期倒签或提前记账",
            code="POSTING_DATE_OUT_OF_PERIOD",
        )
    return d


def _require_open_period(tx: TxContext, period_id: str) -> FiPeriodControl:
    period = tx.require(FiPeriodControl, period_id)
    if period.status == "CLOSED":
        raise InvariantError(
            f"公司代码 {period.company_code} 的会计期间 {period.period_key} 已关账且不可逆，严禁过账、补录或倒签凭证，请在当前开放期间编制调整凭证",
            code="PERIOD_CLOSED_IRREVERSIBLE",
        )
    if period.status == "FROZEN_FOR_AUDIT":
        raise InvariantError(
            f"公司代码 {period.company_code} 的会计期间 {period.period_key} 正处于审计冻结状态，禁止录入或过账凭证",
            code="PERIOD_FROZEN_FOR_AUDIT",
        )
    return period


def _policy_min_life_for_category(policy: FiPolicy, category: str) -> int:
    mapping = {
        "BUILDING": policy.min_life_building,
        "MACHINERY": policy.min_life_machinery,
        "FURNITURE": policy.min_life_furniture,
        "VEHICLE": policy.min_life_vehicle,
        "ELECTRONIC": policy.min_life_electronic,
    }
    return max(mapping.get(category, 3), STATUTORY_MIN_LIFE_YEARS.get(category, 3))


def _post_balanced_journal(
    tx: TxContext,
    *,
    period: FiPeriodControl,
    posting_date: str,
    voucher_kind: str,
    summary: str,
    source_doc_ref: str,
    lines_spec: list[dict[str, Any]],
    maker_actor: str,
    reviewer_actor: str = "",
    approver_actor: str = "",
    original_entry_id: str | None = None,
    ifrs_adjustment_note: str = "",
    internal_audit_note: str = "",
) -> FiJournalEntry:
    """统一日记账过账核心：单事务原子校验 0.00 借贷守恒、写入凭证头与明细行、更新科目/成本中心余额并推送电子归档。"""
    _assert_no_sensitive_leak(summary, "凭证摘要")
    _assert_no_sensitive_leak(source_doc_ref, "外部商业凭证锚点")
    _assert_no_sensitive_leak(ifrs_adjustment_note, "IFRS调节说明")
    if not lines_spec or len(lines_spec) < 2:
        raise InvariantError("会计凭证至少需要两条借贷分录行", code="JOURNAL_LINES_REQUIRED")
    total_debit = _ZERO
    total_credit = _ZERO
    first_debit_acc: FiAccount | None = None
    first_credit_acc: FiAccount | None = None
    primary_cc_id: str | None = None
    primary_pc = ""

    resolved_lines: list[tuple[FiAccount, CoCostCenter | None, Decimal, Decimal, str]] = []
    for item in lines_spec:
        acc: FiAccount = item["account"]
        if acc.status != "ACTIVE":
            raise InvariantError(f"科目「{acc.account_code} {acc.account_name}」已冻结，禁止过账", code="ACCOUNT_FROZEN")
        if acc.company_code != period.company_code:
            raise InvariantError(
                f"科目「{acc.account_code}」所属公司代码 {acc.company_code} 与期间公司代码 {period.company_code} 不一致",
                code="COMPANY_CODE_MISMATCH",
            )
        cc: CoCostCenter | None = item.get("cost_center")
        if acc.require_cost_center and cc is None:
            raise InvariantError(
                f"费用或成本科目「{acc.account_code} {acc.account_name}」必须挂接有效成本中心以保证 FI/CO 同源落账",
                code="COST_CENTER_REQUIRED",
            )
        if cc is not None:
            if cc.status != "ACTIVE":
                raise InvariantError(f"成本中心「{cc.cost_center_code}」已锁定，禁止归集", code="COST_CENTER_LOCKED")
            if cc.company_code != period.company_code:
                raise InvariantError("成本中心所属公司代码与会计期间不一致", code="COMPANY_CODE_MISMATCH")
            if primary_cc_id is None:
                primary_cc_id = cc.id
                primary_pc = cc.profit_center_code
        deb = _q2(item.get("debit", _ZERO))
        cred = _q2(item.get("credit", _ZERO))
        if deb < _ZERO or cred < _ZERO or (deb > _ZERO and cred > _ZERO) or (deb == _ZERO and cred == _ZERO):
            raise InvariantError("每条分录行必须且仅能填写借方或贷方正数金额", code="JOURNAL_LINE_AMOUNT_INVALID")
        if deb > _ZERO and first_debit_acc is None:
            first_debit_acc = acc
        if cred > _ZERO and first_credit_acc is None:
            first_credit_acc = acc
        total_debit = _q2(total_debit + deb)
        total_credit = _q2(total_credit + cred)
        memo_str = str(item.get("memo") or summary)
        _assert_no_sensitive_leak(memo_str, "分录摘要")
        resolved_lines.append((acc, cc, deb, cred, memo_str))

    if total_debit <= _ZERO or total_debit != total_credit:
        raise InvariantError(
            f"违反复式记账借贷平衡红线：借方合计 {total_debit:.2f} 与贷方合计 {total_credit:.2f} 不相等",
            code="DOUBLE_ENTRY_UNBALANCED",
        )
    if first_debit_acc is None or first_credit_acc is None:
        raise InvariantError("会计凭证必须同时包含借方分录与贷方分录", code="DOUBLE_ENTRY_UNBALANCED")

    ssc_org = str(tx.actor.rls_tags.get("ssc_group") or period.ssc_group or DEFAULT_SSC_GROUP)
    entry_id = tx.generate_id(FiJournalEntry)
    entry = FiJournalEntry(
        id=entry_id,
        ssc_group=ssc_org,
        company_code=period.company_code,
        period_id=period.id,
        period_key=period.period_key,
        posting_date=posting_date,
        voucher_kind=voucher_kind,
        summary=summary.strip(),
        source_doc_ref=source_doc_ref.strip(),
        original_entry_id=original_entry_id,
        cas_ifrs_dual_track=all(bool(acc.ifrs_account_code.strip()) for acc, _, _, _, _ in resolved_lines),
        ifrs_adjustment_note=ifrs_adjustment_note.strip(),
        debit_account_id=first_debit_acc.id,
        credit_account_id=first_credit_acc.id,
        cost_center_id=primary_cc_id,
        profit_center_code=primary_pc,
        total_debit=total_debit,
        total_credit=total_credit,
        reversed_amount=_ZERO,
        maker_actor=maker_actor,
        reviewer_actor=reviewer_actor,
        approver_actor=approver_actor,
        internal_audit_note=internal_audit_note.strip(),
        posted_at=_as_utc(tx.now),
        status="POSTED",
    )
    tx.add(entry)

    for idx, (acc, cc, deb, cred, memo) in enumerate(resolved_lines, start=1):
        line = FiJournalLine(
            id=tx.generate_id(FiJournalLine),
            ssc_group=ssc_org,
            entry_id=entry.id,
            line_no=idx,
            account_id=acc.id,
            ifrs_account_code=acc.ifrs_account_code,
            cost_center_id=cc.id if cc is not None else None,
            profit_center_code=cc.profit_center_code if cc is not None else "",
            debit_amount=deb,
            credit_amount=cred,
            line_memo=memo,
        )
        tx.add(line)
        if deb > _ZERO:
            acc.debit_balance = _q2(acc.debit_balance + deb)
        if cred > _ZERO:
            acc.credit_balance = _q2(acc.credit_balance + cred)
        if cc is not None and acc.account_class == "EXPENSE":
            cc.accumulated_cost = _q2(cc.accumulated_cost + deb - cred)

    tx.emit_service_call(
        VoucherArchiveApi,
        "archive_voucher",
        params={
            "entry_id": entry.id,
            "company_code": entry.company_code,
            "fiscal_period": entry.period_key,
            "total_debit": entry.total_debit,
            "total_credit": entry.total_credit,
            "voucher_kind": entry.voucher_kind,
            "idem_key": f"arch-je-{entry.id}",
        },
        idempotency_key=f"arch-je-{entry.id}",
        dead_letter_role="FiComplianceRole",
    )
    return entry


erp_fi_co = Ontology(
    "erp_fi_co",
    description="企业财务总账、管理会计与固定资产（ERP FI/CO/AA）",
)


# =====================================================================
# 1. 外部确定性系统接口（由运行态接线至独立持久化外部账本）
# =====================================================================
class VoucherArchiveApi(ServiceInterface):
    """电子会计档案与影像归档接口：持久化归档不可变凭证与关账试算快照。"""

    @op(readonly=False, description="归档已过账会计凭证")
    def archive_voucher(
        self,
        entry_id: Annotated[str, field(description="会计凭证编号")],
        company_code: Annotated[str, field(description="公司代码")],
        fiscal_period: Annotated[str, field(description="会计期间")],
        total_debit: Annotated[Decimal, field(description="借方合计金额（元）")],
        total_credit: Annotated[Decimal, field(description="贷方合计金额（元）")],
        voucher_kind: Annotated[str, field(description="凭证类别")],
        idem_key: Annotated[str, field(description="防重归档流水号")],
    ) -> dict[str, Any]: ...

    @op(readonly=False, description="归档关账试算平衡快照")
    def archive_trial_balance(
        self,
        snapshot_id: Annotated[str, field(description="试算快照编号")],
        company_code: Annotated[str, field(description="公司代码")],
        fiscal_period: Annotated[str, field(description="关账期间")],
        total_debit: Annotated[Decimal, field(description="借方发生合计（元）")],
        total_credit: Annotated[Decimal, field(description="贷方发生合计（元）")],
        entry_count: Annotated[int, field(description="期间凭证张数")],
        idem_key: Annotated[str, field(description="防重归档流水号")],
    ) -> dict[str, Any]: ...

    @op(readonly=True, description="查询公司代码电子档案归档汇总")
    def query_archive_summary(
        self,
        company_code: Annotated[str, field(description="公司代码")],
    ) -> dict[str, Any]: ...


class BankClearingApi(ServiceInterface):
    """银企直连清算与回单核验接口：登记银行回单核销与红字冲销防重账本。"""

    @op(readonly=False, description="登记银行回单核销流水")
    def record_clearing(
        self,
        clearing_id: Annotated[str, field(description="清账单号")],
        bank_receipt_no: Annotated[str, field(description="银行回单唯一号")],
        open_item_id: Annotated[str, field(description="往来未清项编号")],
        company_code: Annotated[str, field(description="公司代码")],
        amount: Annotated[Decimal, field(description="核销金额（元）")],
        direction: Annotated[str, field(description="往来方向")],
        idem_key: Annotated[str, field(description="防重清算流水号")],
    ) -> dict[str, Any]: ...

    @op(readonly=False, description="冲销已核销银行回单流水")
    def reverse_clearing(
        self,
        reversal_id: Annotated[str, field(description="冲销凭证编号")],
        original_entry_id: Annotated[str, field(description="原清账凭证编号")],
        bank_receipt_no: Annotated[str, field(description="原银行回单号")],
        company_code: Annotated[str, field(description="公司代码")],
        amount: Annotated[Decimal, field(description="冲销金额（元）")],
        idem_key: Annotated[str, field(description="防重冲销流水号")],
    ) -> dict[str, Any]: ...


class AssetPhysicalRegistryApi(ServiceInterface):
    """固定资产实物台账与处置登记接口：同步资产建卡、折旧减值与实物报废销账。"""

    @op(readonly=False, description="登记固定资产实物台账")
    def register_asset_card(
        self,
        asset_id: Annotated[str, field(description="固定资产卡片号")],
        company_code: Annotated[str, field(description="公司代码")],
        asset_category: Annotated[str, field(description="资产类别")],
        original_cost: Annotated[Decimal, field(description="资产原值（元）")],
        residual_value: Annotated[Decimal, field(description="预计净残值（元）")],
        idem_key: Annotated[str, field(description="防重登记流水号")],
    ) -> dict[str, Any]: ...

    @op(readonly=False, description="登记月度折旧或减值准备")
    def record_depreciation_or_impairment(
        self,
        run_id: Annotated[str, field(description="凭证编号")],
        asset_id: Annotated[str, field(description="固定资产卡片号")],
        company_code: Annotated[str, field(description="公司代码")],
        fiscal_period: Annotated[str, field(description="会计期间")],
        kind: Annotated[str, field(description="计提类型")],
        amount: Annotated[Decimal, field(description="本次金额（元）")],
        idem_key: Annotated[str, field(description="防重流水号")],
    ) -> dict[str, Any]: ...

    @op(readonly=False, description="登记固定资产实物报废清理")
    def record_asset_retirement(
        self,
        asset_id: Annotated[str, field(description="固定资产卡片号")],
        company_code: Annotated[str, field(description="公司代码")],
        disposal_cert_no: Annotated[str, field(description="实物处置证明号")],
        net_book_value: Annotated[Decimal, field(description="报废结转净值（元）")],
        idem_key: Annotated[str, field(description="防重清理流水号")],
    ) -> dict[str, Any]: ...


# =====================================================================
# 2. 外部协作者与人工终端（收件箱与零信任对手方）
# =====================================================================
class CfoApprovalTerminal(AgentInterface):
    """外部财务总监审批终端：承接大额手工调账、拆单升级、固定资产减值与折旧估计变更终审待办。"""

    @skill()
    def review_major_accounting_item(self, summary: str, detail: dict[str, Any]) -> dict[str, Any]:
        """审批重大财务调账、减值或会计估计变更并签署不可篡改回执。"""
        ...


class ExternalAuditTerminal(AgentInterface):
    """内审与外部审计监督终端：承接职责分离冲突、拆单规避、关账倒签与清账异常预警工单。"""

    @skill()
    def review_audit_alert(self, summary: str, detail: dict[str, Any]) -> dict[str, Any]:
        """阅知并登记财务内控与审计合规预警事项。"""
        ...


class CounterpartyNoticeTerminal(AgentInterface):
    """外部往来方通知终端：零信任对手方，仅接收脱敏清账对账与结案通知。"""

    @skill()
    def notify_settlement_event(self, counterparty_name: str, event_type: str, message: str) -> dict[str, Any]:
        """向外部往来客户或供应商发送脱敏财务清账通知。"""
        ...


erp_fi_co.use(VoucherArchiveApi)
erp_fi_co.use(BankClearingApi)
erp_fi_co.use(AssetPhysicalRegistryApi)
erp_fi_co.use(CfoApprovalTerminal, trust="organ")
erp_fi_co.use(ExternalAuditTerminal, trust="organ")
erp_fi_co.use(CounterpartyNoticeTerminal, trust="counterparty")


# =====================================================================
# 3. 结构化回执值对象（用于收件箱协作表单）
# =====================================================================
class CfoApprovalReceipt(Value):
    """外部财务总监批准签署回执（如需驳回请直接点击「拒单退回」并填写退回理由）。"""

    decision: str = field(
        default="APPROVED",
        choices=("APPROVED",),
        choice_labels={"APPROVED": "批准通过"},
        description="审批结论（驳回请点拒单退回）",
    )
    recusal_confirmed: bool = field(
        default=True,
        description="本人确认无未申报利害关系（与制单人及交易对手无关联冲突）",
    )
    comment: str = field(
        default="经核查原始商业依据充分、符合会计准则要求，同意审批通过",
        description="审批签署意见（严禁夹带个人敏感信息）",
    )


class ComplianceAlertReceipt(Value):
    """内审与外部审计预警阅知回执。"""

    acknowledged: bool = field(default=True, description="已阅知并记入合规审计台账")
    audit_opinion: str = field(
        default="已核验系统硬拦截与留痕完整，按内控要求持续监督整改",
        description="审计与内控处置意见",
    )


# =====================================================================
# 4. 核心业务对象（主档 / 台账 / 单据）
# =====================================================================
@erp_fi_co.entity(kind="master")
class FiPolicy(Entity):
    """财务内控政策参数：按公司代码与年度配置大额调账阈值、核销容差与法定最低折旧年限红线。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="POL-", description="政策编号")
    ssc_group: str = field(default=DEFAULT_SSC_GROUP, rls_tag=True, description="所属共享财务中心")
    policy_name: str = field(default="集团标准会计与内控政策", description="政策名称")
    company_code: str = field(default="CN10", index=True, description="适用公司代码")
    fiscal_year: int = field(default=2025, description="适用会计年度")
    large_adjustment_threshold: Decimal = field(
        default=Decimal("120000.00"),
        description="大额手工调账与累计拆分审批阈值（元）",
    )
    clearing_tolerance_amount: Decimal = field(
        default=Decimal("100.00"),
        description="未清项核销最大金额容差（元）",
    )
    enforce_double_entry_zero_diff: bool = field(default=True, description="强制复式记账借贷零差额守恒")
    enforce_period_close_irreversible: bool = field(default=True, description="强制会计期间关账不可逆")
    enforce_sod_maker_reviewer: bool = field(default=True, description="强制制单与复核审批职责分离")
    enforce_statutory_depr_floor: bool = field(default=True, description="强制固定资产法定最低折旧年限")
    allow_off_ledger_balance_plug: bool = field(default=False, description="允许试算不平时表外调平（红线禁止）")
    min_life_building: int = field(default=20, description="房屋建筑物最低折旧年限（年）")
    min_life_machinery: int = field(default=10, description="机器设备最低折旧年限（年）")
    min_life_furniture: int = field(default=5, description="器具家具最低折旧年限（年）")
    min_life_vehicle: int = field(default=4, description="运输工具最低折旧年限（年）")
    min_life_electronic: int = field(default=3, description="电子设备最低折旧年限（年）")
    effective_from: datetime | None = field(default=None, nullable=True, description="生效时间")
    effective_to: datetime | None = field(default=None, nullable=True, description="废止时间")
    status: str = field(
        default="ACTIVE",
        choices=("ACTIVE", "RETIRED"),
        choice_labels={"ACTIVE": "生效中", "RETIRED": "已废止"},
        description="政策状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "ACTIVE": ("RETIRED",),
        "RETIRED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {"ACTIVE": "生效中", "RETIRED": "已废止"}


@erp_fi_co.entity(kind="master")
class FiAccount(Entity):
    """会计科目主档：承载 CAS 主科目、IFRS 并行科目映射与累计借贷发生额。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="ACC-", description="科目主档编号")
    ssc_group: str = field(default=DEFAULT_SSC_GROUP, rls_tag=True, description="所属共享财务中心")
    company_code: str = field(default="CN10", index=True, description="所属公司代码")
    account_code: str = field(index=True, description="CAS 科目编码")
    account_name: str = field(description="科目中文名称")
    ifrs_account_code: str = field(default="", description="IFRS 并行映射科目编码")
    account_class: str = field(
        default="ASSET",
        choices=("ASSET", "LIABILITY", "EQUITY", "REVENUE", "EXPENSE"),
        choice_labels={
            "ASSET": "资产类",
            "LIABILITY": "负债类",
            "EQUITY": "所有者权益类",
            "REVENUE": "收入类",
            "EXPENSE": "费用损益类",
        },
        description="科目大类",
    )
    normal_side: str = field(
        default="DEBIT",
        choices=("DEBIT", "CREDIT"),
        choice_labels={"DEBIT": "借方余额", "CREDIT": "贷方余额"},
        description="默认余额方向",
    )
    require_cost_center: bool = field(default=False, description="过账时强制挂接成本中心")
    debit_balance: Decimal = field(default=_ZERO, description="累计借方发生额（元）")
    credit_balance: Decimal = field(default=_ZERO, description="累计贷方发生额（元）")
    freeze_reason: str = field(default="", description="冻结原因说明")
    status: str = field(
        default="ACTIVE",
        choices=("ACTIVE", "FROZEN"),
        choice_labels={"ACTIVE": "正常启用", "FROZEN": "已冻结"},
        description="科目状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "ACTIVE": ("FROZEN",),
        "FROZEN": ("ACTIVE",),
    }
    __state_labels__: ClassVar[dict[str, str]] = {"ACTIVE": "正常启用", "FROZEN": "已冻结"}


@erp_fi_co.entity(kind="master")
class CoCostCenter(Entity):
    """管理会计成本中心与利润中心主档：支持统一日记账 FI/CO 同源费用归集与跨中心分摊。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="CC-", description="成本中心主档编号")
    ssc_group: str = field(default=DEFAULT_SSC_GROUP, rls_tag=True, description="所属共享财务中心")
    company_code: str = field(default="CN10", index=True, description="所属公司代码")
    cost_center_code: str = field(index=True, description="成本中心编码")
    cost_center_name: str = field(description="成本中心名称")
    profit_center_code: str = field(description="归属利润中心编码")
    accumulated_cost: Decimal = field(default=_ZERO, description="累计归集净成本（元）")
    status: str = field(
        default="ACTIVE",
        choices=("ACTIVE", "LOCKED"),
        choice_labels={"ACTIVE": "正常启用", "LOCKED": "已锁定"},
        description="成本中心状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "ACTIVE": ("LOCKED",),
        "LOCKED": ("ACTIVE",),
    }
    __state_labels__: ClassVar[dict[str, str]] = {"ACTIVE": "正常启用", "LOCKED": "已锁定"}


@erp_fi_co.entity(kind="master")
class FiPeriodControl(Entity):
    """会计期间开关控制：按公司代码与会计期间管控过账边界，一经关账永久不可逆。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="PRD-", description="期间控制编号")
    ssc_group: str = field(default=DEFAULT_SSC_GROUP, rls_tag=True, description="所属共享财务中心")
    company_code: str = field(default="CN10", index=True, description="所属公司代码")
    fiscal_year: int = field(default=2025, description="会计年度")
    period_no: int = field(default=1, description="会计期间月份（1-12）")
    period_key: str = field(index=True, description="会计期间标识")
    period_label: str = field(default="", description="期间状态摘要")
    policy_id: Ref[FiPolicy] = field(index=True, description="适用财务内控政策")
    audit_note: str = field(default="", description="冻结或关账备注")
    closed_by: str = field(default="", description="关账操作人")
    closed_at: datetime | None = field(default=None, nullable=True, description="关账时间")
    status: str = field(
        default="OPEN",
        choices=("OPEN", "FROZEN_FOR_AUDIT", "CLOSED"),
        choice_labels={
            "OPEN": "开放记账",
            "FROZEN_FOR_AUDIT": "审计冻结",
            "CLOSED": "已关账（不可逆）",
        },
        description="期间状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "OPEN": ("FROZEN_FOR_AUDIT", "CLOSED"),
        "FROZEN_FOR_AUDIT": ("OPEN", "CLOSED"),
        "CLOSED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "OPEN": "开放记账",
        "FROZEN_FOR_AUDIT": "审计冻结",
        "CLOSED": "已关账（不可逆）",
    }


@erp_fi_co.entity(kind="ledger")
class FiJournalEntry(Entity):
    """统一日记账会计凭证头：FI/CO 同源不可变锚点，借贷合计严格零差额，更正仅允许红字冲销。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="JE-", description="会计凭证编号")
    ssc_group: str = field(default=DEFAULT_SSC_GROUP, rls_tag=True, description="所属共享财务中心")
    company_code: str = field(index=True, description="公司代码")
    period_id: Ref[FiPeriodControl] = field(index=True, description="会计期间")
    period_key: str = field(index=True, description="会计期间标识")
    posting_date: str = field(description="记账日期")
    voucher_kind: str = field(
        default="STANDARD",
        choices=(
            "STANDARD",
            "MANUAL_ADJUSTMENT",
            "REVERSAL",
            "CLEARING",
            "CO_ALLOCATION",
            "FA_ACQUISITION",
            "FA_DEPRECIATION",
            "FA_IMPAIRMENT",
            "FA_RETIREMENT",
        ),
        choice_labels={
            "STANDARD": "标准业务凭证",
            "MANUAL_ADJUSTMENT": "手工调账凭证",
            "REVERSAL": "红字冲销凭证",
            "CLEARING": "银行清账凭证",
            "CO_ALLOCATION": "成本中心分摊凭证",
            "FA_ACQUISITION": "固定资产购置凭证",
            "FA_DEPRECIATION": "固定资产折旧凭证",
            "FA_IMPAIRMENT": "固定资产减值凭证",
            "FA_RETIREMENT": "固定资产报废清理凭证",
        },
        description="凭证类别",
    )
    summary: str = field(description="凭证摘要")
    source_doc_ref: str = field(default="", description="外部商业凭证锚点")
    original_entry_id: str | None = field(default=None, nullable=True, description="被冲销原凭证编号")
    cas_ifrs_dual_track: bool = field(default=True, description="已覆盖 CAS/IFRS 双轨映射")
    ifrs_adjustment_note: str = field(default="", description="IFRS 并行准则调节说明")
    debit_account_id: Ref[FiAccount] = field(index=True, description="主借方科目")
    credit_account_id: Ref[FiAccount] = field(index=True, description="主贷方科目")
    cost_center_id: Ref[CoCostCenter] | None = field(default=None, nullable=True, description="主归集成本中心")
    profit_center_code: str = field(default="", description="归属利润中心编码")
    total_debit: Decimal = field(default=_ZERO, description="借方合计（元）")
    total_credit: Decimal = field(default=_ZERO, description="贷方合计（元）")
    reversed_amount: Decimal = field(default=_ZERO, description="累计已冲销金额（元）")
    maker_actor: str = field(description="制单人")
    reviewer_actor: str = field(default="", description="复核人")
    approver_actor: str = field(default="", description="终审审批人")
    internal_audit_note: str = field(default="", masked=True, description="内部敏感审计备注（脱敏保护）")
    posted_at: datetime | None = field(default=None, nullable=True, description="过账时间")
    status: str = field(
        default="POSTED",
        choices=("POSTED", "PARTIALLY_REVERSED", "FULLY_REVERSED"),
        choice_labels={
            "POSTED": "已过账（不可变）",
            "PARTIALLY_REVERSED": "已部分冲销",
            "FULLY_REVERSED": "已全额冲销",
        },
        description="凭证状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "POSTED": ("PARTIALLY_REVERSED", "FULLY_REVERSED"),
        "PARTIALLY_REVERSED": ("PARTIALLY_REVERSED", "FULLY_REVERSED"),
        "FULLY_REVERSED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "POSTED": "已过账（不可变）",
        "PARTIALLY_REVERSED": "已部分冲销",
        "FULLY_REVERSED": "已全额冲销",
    }


@erp_fi_co.entity(kind="ledger")
class FiJournalLine(Entity):
    """统一日记账分录明细行：承载同源 FI 科目、IFRS 并行科目与 CO 成本/利润中心。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="JL-", description="分录行编号")
    ssc_group: str = field(default=DEFAULT_SSC_GROUP, rls_tag=True, description="所属共享财务中心")
    entry_id: Ref[FiJournalEntry] = field(index=True, description="所属会计凭证")
    line_no: int = field(default=1, description="行号")
    account_id: Ref[FiAccount] = field(index=True, description="CAS 会计科目")
    ifrs_account_code: str = field(default="", description="IFRS 并行科目编码")
    cost_center_id: Ref[CoCostCenter] | None = field(default=None, nullable=True, description="归集成本中心")
    profit_center_code: str = field(default="", description="归属利润中心编码")
    debit_amount: Decimal = field(default=_ZERO, description="借方发生额（元）")
    credit_amount: Decimal = field(default=_ZERO, description="贷方发生额（元）")
    line_memo: str = field(default="", description="行项目摘要")


@erp_fi_co.entity(kind="ledger")
class FaAssetCard(Entity):
    """固定资产卡片台账：严守累计折旧与减值之和不超原值减残值、法定最低年限与报废停提红线。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="FA-", description="固定资产卡片号")
    ssc_group: str = field(default=DEFAULT_SSC_GROUP, rls_tag=True, description="所属共享财务中心")
    company_code: str = field(default="CN10", index=True, description="所属公司代码")
    asset_name: str = field(description="固定资产名称")
    asset_category: str = field(
        default="ELECTRONIC",
        choices=("BUILDING", "MACHINERY", "FURNITURE", "VEHICLE", "ELECTRONIC"),
        choice_labels={
            "BUILDING": "房屋建筑物（法定最低20年）",
            "MACHINERY": "机器设备（法定最低10年）",
            "FURNITURE": "器具家具（法定最低5年）",
            "VEHICLE": "运输工具（法定最低4年）",
            "ELECTRONIC": "电子设备（法定最低3年）",
        },
        description="资产法定类别",
    )
    asset_account_id: Ref[FiAccount] = field(index=True, description="固定资产原值科目")
    accum_depr_account_id: Ref[FiAccount] = field(index=True, description="累计折旧与减值科目")
    expense_account_id: Ref[FiAccount] = field(index=True, description="折旧与减值费用科目")
    cost_center_id: Ref[CoCostCenter] = field(index=True, description="使用部门成本中心")
    original_cost: Decimal = field(default=_ZERO, description="资产原值（元）")
    residual_rate: Decimal = field(default=Decimal("0.05"), description="预计净残值率")
    residual_value: Decimal = field(default=_ZERO, description="预计净残值（元）")
    useful_life_years: Decimal = field(default=Decimal("3.00"), description="折旧年限（年）")
    accelerated_tax_filing_ref: str = field(default="", description="加速折旧税收备案号")
    accumulated_depreciation: Decimal = field(default=_ZERO, description="累计已提折旧（元）")
    impairment_reserve: Decimal = field(default=_ZERO, description="累计减值准备（元）")
    net_book_value: Decimal = field(default=_ZERO, description="账面净值（元）")
    physical_scrapped: bool = field(default=False, description="实物台账已标记报废离场")
    disposal_cert_no: str = field(default="", description="实物处置证明编号")
    status: str = field(
        default="IN_USE",
        choices=("IN_USE", "PENDING_RETIREMENT", "RETIRED"),
        choice_labels={
            "IN_USE": "正常在用",
            "PENDING_RETIREMENT": "实物报废待清理",
            "RETIRED": "已报废清理",
        },
        description="资产卡片状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "IN_USE": ("PENDING_RETIREMENT", "RETIRED"),
        "PENDING_RETIREMENT": ("RETIRED",),
        "RETIRED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "IN_USE": "正常在用",
        "PENDING_RETIREMENT": "实物报废待清理",
        "RETIRED": "已报废清理",
    }


@erp_fi_co.entity(kind="document")
class FiManualAdjustment(Entity):
    """手工调账与大额审批申请单：内置拆单累计检测、利益回避声明、两级审批链与职责分离互斥控制。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="ADJ-", description="手工调账单号")
    ssc_group: str = field(default=DEFAULT_SSC_GROUP, rls_tag=True, description="所属共享财务中心")
    company_code: str = field(index=True, description="公司代码")
    period_id: Ref[FiPeriodControl] = field(index=True, description="会计期间")
    debit_account_id: Ref[FiAccount] = field(index=True, description="借方科目")
    credit_account_id: Ref[FiAccount] = field(index=True, description="贷方科目")
    cost_center_id: Ref[CoCostCenter] | None = field(default=None, nullable=True, description="归属成本中心")
    asset_id: Ref[FaAssetCard] | None = field(default=None, nullable=True, description="关联固定资产（减值准备时）")
    counterparty_name: str = field(description="对方往来单位或核算对象")
    amount: Decimal = field(default=_ZERO, description="本次调账金额（元）")
    cumulative_group_amount: Decimal = field(default=_ZERO, description="同制单人同期间同科目累计金额（元）")
    adjustment_type: str = field(
        default="GENERAL",
        choices=("GENERAL", "PRIOR_PERIOD_CORRECTION", "ASSET_IMPAIRMENT"),
        choice_labels={
            "GENERAL": "一般手工调账",
            "PRIOR_PERIOD_CORRECTION": "以前年度损益跨期更正",
            "ASSET_IMPAIRMENT": "固定资产减值准备（CAS/IFRS双轨）",
        },
        description="调账业务类别",
    )
    summary: str = field(description="调账摘要")
    attachment_anchor: str = field(description="外部商业凭证附件锚点")
    ifrs_parallel_note: str = field(default="", description="IFRS 并行准则调节与递延税说明")
    maker_actor: str = field(description="制单会计")
    maker_has_conflict: bool = field(default=False, description="制单人存在经办或关联冲突")
    recusal_declared: bool = field(default=False, description="已提交利益回避声明")
    recusal_note: str = field(default="", description="利益回避说明")
    reviewer_actor: str = field(default="", description="一级财务复核人")
    requires_cfo_approval: bool = field(default=False, description="须经财务总监终审")
    split_evasion_flagged: bool = field(default=False, description="命中同期间拆单规避阈值告警")
    cfo_approved: bool = field(default=False, description="已获外部财务总监审批通过")
    cfo_approver_actor: str = field(default="", description="终审财务总监")
    posted_entry_id: Ref[FiJournalEntry] | None = field(default=None, nullable=True, description="已过账会计凭证")
    decision_note: str = field(default="", description="审批或退回说明")
    status: str = field(
        default="SUBMITTED",
        choices=(
            "SUBMITTED",
            "BLOCKED_SOD",
            "REVIEWED_PENDING_CFO",
            "APPROVED",
            "POSTED",
            "REJECTED",
            "VOIDED",
        ),
        choice_labels={
            "SUBMITTED": "已提交待复核",
            "BLOCKED_SOD": "拆单或冲突冻结待核查",
            "REVIEWED_PENDING_CFO": "一级已复核待总监终审",
            "APPROVED": "审批闭环待过账",
            "POSTED": "已过账生成凭证",
            "REJECTED": "已驳回",
            "VOIDED": "已作废",
        },
        description="申请单状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "SUBMITTED": ("REVIEWED_PENDING_CFO", "BLOCKED_SOD", "APPROVED", "REJECTED", "VOIDED"),
        "BLOCKED_SOD": ("REVIEWED_PENDING_CFO", "REJECTED", "VOIDED"),
        "REVIEWED_PENDING_CFO": ("APPROVED", "BLOCKED_SOD", "REJECTED", "VOIDED"),
        "APPROVED": ("POSTED", "BLOCKED_SOD", "VOIDED"),
        "POSTED": (),
        "REJECTED": (),
        "VOIDED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "SUBMITTED": "已提交待复核",
        "BLOCKED_SOD": "拆单或冲突冻结待核查",
        "REVIEWED_PENDING_CFO": "一级已复核待总监终审",
        "APPROVED": "审批闭环待过账",
        "POSTED": "已过账生成凭证",
        "REJECTED": "已驳回",
        "VOIDED": "已作废",
    }


@erp_fi_co.entity(kind="ledger")
class FiOpenItem(Entity):
    """往来未清项台账：跟踪应收应付挂账余额、累计已核销额与剩余可核销额守恒。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="OI-", description="未清项号")
    company_code: str = field(index=True, description="公司代码")
    item_type: str = field(
        default="AR",
        choices=("AR", "AP"),
        choice_labels={"AR": "应收未清项", "AP": "应付未清项"},
        description="往来类别",
    )
    counterparty_name: str = field(description="往来单位")
    original_amount: Decimal = field(default=_ZERO, description="原未清额（元）")
    cleared_amount: Decimal = field(default=_ZERO, description="已核销额（元）")
    remaining_amount: Decimal = field(default=_ZERO, description="剩余未清余额（元）")
    control_account_id: Ref[FiAccount] = field(index=True, description="统驭科目")
    source_entry_id: Ref[FiJournalEntry] = field(index=True, description="来源凭证")
    ssc_group: str = field(default=DEFAULT_SSC_GROUP, rls_tag=True, description="共享中心")
    status: str = field(
        default="OPEN",
        choices=("OPEN", "PARTIALLY_CLEARED", "CLEARED", "CLOSED"),
        choice_labels={
            "OPEN": "待核销",
            "PARTIALLY_CLEARED": "部分核销",
            "CLEARED": "已全部清账",
            "CLOSED": "已结清归档",
        },
        description="未清状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "OPEN": ("PARTIALLY_CLEARED", "CLEARED"),
        "PARTIALLY_CLEARED": ("PARTIALLY_CLEARED", "CLEARED", "OPEN"),
        "CLEARED": ("PARTIALLY_CLEARED", "OPEN", "CLOSED"),
        "CLOSED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "OPEN": "待核销",
        "PARTIALLY_CLEARED": "部分核销",
        "CLEARED": "已全部清账",
        "CLOSED": "已结清归档",
    }


@erp_fi_co.entity(kind="document")
class FiClearingDoc(Entity):
    """银行回单核销与清账单：以银行回单号为全局唯一制度事实键，严防重复核销与超额核销。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="CLR-", description="清账单号")
    ssc_group: str = field(default=DEFAULT_SSC_GROUP, rls_tag=True, description="所属共享财务中心")
    company_code: str = field(index=True, description="公司代码")
    period_id: Ref[FiPeriodControl] = field(index=True, description="会计期间")
    open_item_id: Ref[FiOpenItem] = field(index=True, description="关联往来未清项")
    bank_account_id: Ref[FiAccount] = field(index=True, description="银行存款科目")
    bank_receipt_no: str = field(index=True, description="银行回单唯一编号")
    counterparty_bank_masked: str = field(default="****0000", masked=True, description="对方银行户号（脱敏保护）")
    clearing_amount: Decimal = field(default=_ZERO, description="本次核销金额（元）")
    journal_entry_id: Ref[FiJournalEntry] = field(index=True, description="生成的清账凭证")
    reversal_entry_id: Ref[FiJournalEntry] | None = field(default=None, nullable=True, description="红字冲销凭证")
    status: str = field(
        default="CLEARED",
        choices=("CLEARED", "REVERSED"),
        choice_labels={"CLEARED": "已核销清账", "REVERSED": "已红字冲销"},
        description="清账单状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "CLEARED": ("REVERSED",),
        "REVERSED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "CLEARED": "已核销清账",
        "REVERSED": "已红字冲销",
    }


@erp_fi_co.entity(kind="ledger")
class FiTrialBalance(Entity):
    """会计期间关账试算平衡快照：关账瞬间永久固化，借贷严格零差额且禁止事后改写。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="TB-", description="试算快照编号")
    ssc_group: str = field(default=DEFAULT_SSC_GROUP, rls_tag=True, description="所属共享财务中心")
    company_code: str = field(index=True, description="公司代码")
    period_id: Ref[FiPeriodControl] = field(index=True, description="会计期间")
    period_key: str = field(index=True, description="会计期间标识")
    snapshot_title: str = field(default="", description="试算快照标题")
    posted_entry_count: int = field(default=0, description="期间已过账凭证张数")
    total_debit: Decimal = field(default=_ZERO, description="借方合计（元）")
    total_credit: Decimal = field(default=_ZERO, description="贷方合计（元）")
    balance_diff: Decimal = field(default=_ZERO, description="借贷试算差额（元）")
    closed_by: str = field(description="关账操作人")
    snapshot_at: datetime | None = field(default=None, nullable=True, description="快照固化时间")
    locked_immutable: bool = field(default=True, description="已永久只读锁定")


# =====================================================================
# 5. 跨岗位与外部终端协作待办（WorkItem 子类）
# =====================================================================
@erp_fi_co.entity
class FiApprovalWorkItem(WorkItem):
    """财务总监外部审批待办：投递至财务总监审批终端，严禁制单人或复核人代理自审。"""

    __result_model__ = CfoApprovalReceipt
    item_id: str = field(primary_key=True, auto_generate=True, id_prefix="APR-", description="审批工单号")
    company_code: str = field(default="CN10", index=True, description="公司代码")
    company_label: str = field(default="", description="核算主体")
    approval_title: str = field(default="", description="审批事项标题")
    approval_kind: str = field(
        default="MANUAL_ADJUSTMENT",
        choices=("MANUAL_ADJUSTMENT", "ASSET_IMPAIRMENT", "DEPRECIATION_ESTIMATE_CHANGE"),
        choice_labels={
            "MANUAL_ADJUSTMENT": "大额手工调账审批",
            "ASSET_IMPAIRMENT": "固定资产大额减值审批",
            "DEPRECIATION_ESTIMATE_CHANGE": "折旧估计与年限变更审批",
        },
        description="审批事项类别",
    )
    ref_doc_id: str = field(index=True, description="关联业务单号")
    maker_actor: str = field(description="制单人员（严禁自审）")
    reviewer_actor: str = field(default="", description="一级复核人员")
    amount: Decimal = field(default=_ZERO, description="涉审金额（元）")
    reassignment_count: int = field(default=0, description="超时改派次数")
    decision: str = field(
        default="PENDING",
        choices=("PENDING", "APPROVED", "REJECTED"),
        choice_labels={"PENDING": "待审批裁定", "APPROVED": "已批准通过", "REJECTED": "已驳回退回"},
        description="审批结论",
    )
    decision_comment: str = field(default="", description="财务总监审批意见")


@erp_fi_co.entity
class FiComplianceAlertWorkItem(WorkItem):
    """内审与外部审计合规预警待办：在拆单规避、职责分离冲突或重大内控告警时抄送外部审计监督终端。"""

    __result_model__ = ComplianceAlertReceipt
    item_id: str = field(primary_key=True, auto_generate=True, id_prefix="ALT-", description="预警工单号")
    company_code: str = field(default="CN10", index=True, description="公司代码")
    company_label: str = field(default="", description="核算主体")
    alert_title: str = field(default="", description="预警事项标题")
    alert_type: str = field(
        default="SOD_CONFLICT",
        choices=(
            "SOD_CONFLICT",
            "SPLIT_EVASION_ALERT",
            "CLOSED_PERIOD_BLOCK",
            "CLEARING_VIOLATION",
            "ASSET_COMPLIANCE_ALERT",
        ),
        choice_labels={
            "SOD_CONFLICT": "职责分离冲突告警",
            "SPLIT_EVASION_ALERT": "拆单规避大额阈值告警",
            "CLOSED_PERIOD_BLOCK": "已关账期间倒签拦截",
            "CLEARING_VIOLATION": "回单重复或超额清账告警",
            "ASSET_COMPLIANCE_ALERT": "固定资产折旧或报废合规告警",
        },
        description="预警类别",
    )
    ref_doc_id: str = field(index=True, description="关联业务单号")
    detail_note: str = field(default="", description="脱敏预警详情")
    audit_closed: bool = field(default=False, description="审计回执已核销归档")
    audit_opinion: str = field(default="", description="审计核销意见")


# =====================================================================
# 6. 全局业务红线（@invariant）
# =====================================================================
@erp_fi_co.invariant
def inv_fi_policy_statutory_lock(ctx: ReadContext) -> None:
    """财务内控政策法定红线：禁止关闭借贷守恒、关账不可逆、职责分离与法定最低折旧年限开关。"""
    for p in ctx.query(FiPolicy):
        if not p.enforce_double_entry_zero_diff:
            raise InvariantError("法定会计准则禁止关闭复式记账借贷零差额守恒开关", code="POLICY_DOUBLE_ENTRY_LOCKED")
        if not p.enforce_period_close_irreversible:
            raise InvariantError("法定内控红线禁止关闭会计期间关账不可逆开关", code="POLICY_PERIOD_CLOSE_LOCKED")
        if not p.enforce_sod_maker_reviewer:
            raise InvariantError("法定内控红线禁止关闭制单与复核职责分离开关", code="POLICY_SOD_LOCKED")
        if not p.enforce_statutory_depr_floor:
            raise InvariantError("税法与准则红线禁止关闭固定资产法定最低折旧年限下限", code="POLICY_DEPR_FLOOR_LOCKED")
        if p.allow_off_ledger_balance_plug:
            raise InvariantError("严禁开启试算不平时表外手工调平开关", code="POLICY_OFF_LEDGER_PLUG_FORBIDDEN")
        if p.large_adjustment_threshold <= _ZERO:
            raise InvariantError("大额手工调账审批阈值必须大于零", code="POLICY_THRESHOLD_INVALID")
        if p.clearing_tolerance_amount < _ZERO:
            raise InvariantError("未清项核销容差金额不得为负数", code="POLICY_TOLERANCE_INVALID")
        if (
            p.min_life_building < 20
            or p.min_life_machinery < 10
            or p.min_life_furniture < 5
            or p.min_life_vehicle < 4
            or p.min_life_electronic < 3
        ):
            raise InvariantError(
                "固定资产各类别折旧年限下限不得低于《企业所得税法实施条例》第 60 条法定年限（20/10/5/4/3 年）",
                code="POLICY_STATUTORY_LIFE_FLOOR",
            )


@erp_fi_co.invariant
def inv_double_entry_and_reversal_conservation(ctx: ReadContext) -> None:
    """复式记账零差额守恒与红字冲销上限守恒：每张已过账凭证借贷严格相等且明细行合计与凭证头一致。"""
    all_lines = ctx.query(FiJournalLine)
    lines_by_entry: dict[str, list[FiJournalLine]] = {}
    for ln in all_lines:
        if ln.debit_amount < _ZERO or ln.credit_amount < _ZERO:
            raise InvariantError("分录行借贷金额不得为负数", code="LINE_NEGATIVE_AMOUNT")
        if ln.debit_amount > _ZERO and ln.credit_amount > _ZERO:
            raise InvariantError("同一分录行不得同时填写借方与贷方金额", code="LINE_DUAL_SIDE")
        lines_by_entry.setdefault(ln.entry_id, []).append(ln)

    for entry in ctx.query(FiJournalEntry):
        if entry.total_debit <= _ZERO or entry.total_debit != entry.total_credit:
            raise InvariantError("已过账会计凭证借方合计与贷方合计必须严格相等且大于零", code="DOUBLE_ENTRY_UNBALANCED")
        if entry.reversed_amount < _ZERO or entry.reversed_amount > entry.total_debit:
            raise InvariantError("会计凭证累计冲销金额不得为负且不得超过原凭证金额", code="OVER_REVERSAL_FORBIDDEN")
        ent_lines = lines_by_entry.get(entry.id, [])
        if len(ent_lines) < 2:
            raise InvariantError("已过账会计凭证必须关联至少两条借贷分录明细行", code="JOURNAL_LINES_REQUIRED")
        sum_deb = _q2(sum((ln.debit_amount for ln in ent_lines), _ZERO))
        sum_cred = _q2(sum((ln.credit_amount for ln in ent_lines), _ZERO))
        if sum_deb != entry.total_debit or sum_cred != entry.total_credit:
            raise InvariantError("分录明细行借贷合计必须与凭证头借贷合计严格零差额一致", code="LINE_HEADER_MISMATCH")


@erp_fi_co.invariant
def inv_company_account_trial_balance_conservation(ctx: ReadContext) -> None:
    """公司代码级科目总账试算守恒：同一公司代码下所有科目累计借方发生额之和必须等于累计贷方发生额之和。"""
    deb_by_co: dict[str, Decimal] = {}
    cred_by_co: dict[str, Decimal] = {}
    for acc in ctx.query(FiAccount):
        if acc.debit_balance < _ZERO or acc.credit_balance < _ZERO:
            raise InvariantError("会计科目累计借贷发生额不得为负数", code="ACCOUNT_BALANCE_NEGATIVE")
        deb_by_co[acc.company_code] = _q2(deb_by_co.get(acc.company_code, _ZERO) + acc.debit_balance)
        cred_by_co[acc.company_code] = _q2(cred_by_co.get(acc.company_code, _ZERO) + acc.credit_balance)
    for co, d_tot in deb_by_co.items():
        if d_tot != cred_by_co.get(co, _ZERO):
            raise InvariantError(f"公司代码 {co} 总账科目借贷发生额试算失衡", code="COMPANY_LEDGER_UNBALANCED")


@erp_fi_co.invariant
def inv_open_item_clearing_conservation(ctx: ReadContext) -> None:
    """往来未清项金额守恒与银行回单全局唯一性：已核销加剩余等于原额，生效回单严禁重复占用。"""
    for oi in ctx.query(FiOpenItem):
        if oi.original_amount <= _ZERO or oi.cleared_amount < _ZERO or oi.remaining_amount < _ZERO:
            raise InvariantError("未清项金额不得为负数或零原额", code="OPEN_ITEM_AMOUNT_INVALID")
        if oi.cleared_amount > oi.original_amount:
            raise InvariantError("未清项累计核销金额严禁超过原未清金额", code="OVER_CLEARING_FORBIDDEN")
        if _q2(oi.cleared_amount + oi.remaining_amount) != _q2(oi.original_amount):
            raise InvariantError("未清项已核销额与剩余未清额之和必须严格等于原未清金额", code="OPEN_ITEM_CONSERVATION")
    seen_receipts: set[str] = set()
    for doc in ctx.query(FiClearingDoc):
        if doc.status == "CLEARED":
            key = doc.bank_receipt_no.strip()
            if key in seen_receipts:
                raise InvariantError(f"银行回单号 {key} 已被重复核销引用，违反回单唯一性红线", code="DUPLICATE_BANK_RECEIPT")
            seen_receipts.add(key)


@erp_fi_co.invariant
def inv_fixed_asset_depreciation_conservation(ctx: ReadContext) -> None:
    """固定资产折旧与减值守恒：累计折旧与减值准备之和任何时刻不得超过原值减预计净残值。"""
    for fa in ctx.query(FaAssetCard):
        if fa.original_cost <= _ZERO or fa.residual_value < _ZERO or fa.residual_value >= fa.original_cost:
            raise InvariantError("固定资产原值必须大于零且残值须小于原值", code="ASSET_COST_INVALID")
        if fa.accumulated_depreciation < _ZERO or fa.impairment_reserve < _ZERO or fa.net_book_value < _ZERO:
            raise InvariantError("固定资产折旧、减值与账面净值均不得为负数", code="ASSET_NEGATIVE_VALUE")
        depreciable_cap = _q2(fa.original_cost - fa.residual_value)
        if _q2(fa.accumulated_depreciation + fa.impairment_reserve) > depreciable_cap:
            raise InvariantError(
                "固定资产累计折旧与减值准备之和超过原值减预计净残值上限",
                code="DEPR_EXCEEDS_DEPRECIABLE_BASE",
            )
        if fa.status != "RETIRED":
            expected_nbv = _q2(fa.original_cost - fa.accumulated_depreciation - fa.impairment_reserve)
            if fa.net_book_value != expected_nbv:
                raise InvariantError("在用固定资产账面净值必须等于原值减累计折旧与减值准备", code="ASSET_NBV_MISMATCH")


@erp_fi_co.invariant
def inv_trial_balance_zero_diff_immutable(ctx: ReadContext) -> None:
    """关账试算快照不可变与零差额守恒：快照借贷零差额且已关账期间凭证汇总与快照永久一致。"""
    entries_by_period: dict[str, list[FiJournalEntry]] = {}
    for entry in ctx.query(FiJournalEntry):
        entries_by_period.setdefault(entry.period_id, []).append(entry)

    for tb in ctx.query(FiTrialBalance):
        if tb.total_debit != tb.total_credit or tb.balance_diff != _ZERO or not tb.locked_immutable:
            raise InvariantError("关账试算平衡快照必须保持借贷零差额与永久只读锁定", code="TRIAL_BALANCE_CORRUPT")
        period = ctx.get(FiPeriodControl, tb.period_id)
        if period is None or period.status != "CLOSED":
            raise InvariantError("关账试算平衡快照必须锚定处于已关账不可逆状态的会计期间", code="TB_PERIOD_NOT_CLOSED")
        p_entries = entries_by_period.get(tb.period_id, [])
        p_deb = _q2(sum((e.total_debit for e in p_entries), _ZERO))
        p_cred = _q2(sum((e.total_credit for e in p_entries), _ZERO))
        if len(p_entries) != tb.posted_entry_count or p_deb != tb.total_debit or p_cred != tb.total_credit:
            raise InvariantError(
                f"已关账期间 {tb.period_key} 的凭证汇总与不可变试算快照不一致，严禁向已关账期间注入或篡改凭证",
                code="CLOSED_PERIOD_SNAPSHOT_TAMPERED",
            )


@erp_fi_co.invariant
def inv_no_sensitive_pii_in_ledger(ctx: ReadContext) -> None:
    """个人信息保护与审计脱敏红线：会计凭证摘要与调账摘要严禁夹带个人手机号、身份证号或完整银行卡号。"""
    for entry in ctx.query(FiJournalEntry):
        if _contains_sensitive_leak(entry.summary):
            raise InvariantError(
                f"凭证 {entry.id} 摘要包含个人手机号、身份证号或未脱敏银行卡号，违反个人信息保护红线",
                code="SENSITIVE_TEXT_LEAK",
            )
    for adj in ctx.query(FiManualAdjustment):
        if _contains_sensitive_leak(adj.summary):
            raise InvariantError(
                f"手工调账单 {adj.id} 摘要包含个人手机号、身份证号或未脱敏银行卡号，违反个人信息保护红线",
                code="SENSITIVE_TEXT_LEAK",
            )


@erp_fi_co.invariant
def inv_sod_manual_adjustment_separation(ctx: ReadContext) -> None:
    """手工调账职责分离红线：制单人、一级复核人与终审财务总监必须为互不相同的身份实体。"""
    for adj in ctx.query(FiManualAdjustment):
        if adj.status in ("REVIEWED_PENDING_CFO", "APPROVED", "POSTED"):
            if not adj.reviewer_actor or adj.reviewer_actor == adj.maker_actor:
                raise InvariantError("违反职责分离红线：制单人与一级复核人不得为同一身份实体", code="SOD_SELF_REVIEW_FORBIDDEN")
        if adj.requires_cfo_approval and adj.status in ("APPROVED", "POSTED"):
            if (
                not adj.cfo_approved
                or not adj.cfo_approver_actor
                or adj.cfo_approver_actor == adj.maker_actor
                or adj.cfo_approver_actor == adj.reviewer_actor
            ):
                raise InvariantError(
                    "大额或拆单触发的手工调账必须经独立外部财务总监审批通过，严禁部分审批过账或代理自审",
                    code="SOD_CFO_APPROVAL_REQUIRED",
                )


# =====================================================================
# 7. 内部业务岗位（一线经办、独立复核、期间关账与二道合规职责分离）
# =====================================================================
@erp_fi_co.role
class FiStewardRole(Role):
    """财务主数据与政策专员：维护公司代码财务内控政策、CAS/IFRS 双轨科目表、成本中心及会计期间建档。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "FiAccountingService.create_policy",
        "FiAccountingService.update_policy",
        "FiAccountingService.retire_policy",
        "FiAccountingService.create_account",
        "FiAccountingService.freeze_account",
        "FiAccountingService.unfreeze_account",
        "FiAccountingService.create_cost_center",
        "FiAccountingService.lock_cost_center",
        "FiAccountingService.unlock_cost_center",
        "FiAccountingService.open_accounting_period",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("FiGlAccountantRole", "FiPeriodOfficerRole")

    @sop(trigger="财务主数据与政策专员操作指引")
    def guide(self) -> str:
        """1）按公司代码与会计年度创建生效财务内控政策，锁定借贷零差额、关账不可逆、职责分离与法定最低折旧年限；2）维护 CAS/IFRS 双轨会计科目并标明需挂接成本中心的费用科目；3）建立成本中心与利润中心归属；4）按月开启开放会计期间。职责红线：严禁编制过账凭证、严禁参与复核审批或执行月结关账。"""
        return "维护财务政策、双轨科目表、成本中心与开放期间主档。"


@erp_fi_co.role
class FiGlAccountantRole(Role):
    """总账与成本资产会计：负责标准凭证过账、跨成本中心分摊、手工调账制单与过账、红字冲销及固定资产建卡折旧与报废清理。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "FiAccountingService.post_standard_journal",
        "FiAccountingService.allocate_cost_center_expense",
        "FiAccountingService.submit_manual_adjustment",
        "FiAccountingService.submit_recusal_statement",
        "FiAccountingService.post_manual_adjustment",
        "FiAccountingService.reverse_journal_entry",
        "FiAccountingService.acquire_fixed_asset",
        "FiAccountingService.run_asset_depreciation",
        "FiAccountingService.request_depreciation_estimate_change",
        "FiAccountingService.mark_asset_physically_scrapped",
        "FiAccountingService.retire_fixed_asset",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("FiReviewerRole", "FiPeriodOfficerRole")

    @sop(trigger="总账与成本资产会计操作指引")
    def guide(self) -> str:
        """1）所有记账必须落入开放会计期间并附真实外部商业凭证锚点，严禁向已关账期间倒签或夹带个人敏感信息；2）跨成本中心费用分摊使用统一日记账一次落账，保证 FI 与 CO 同源零差额；3）手工调账与固定资产大额减值先提交申请单，拆单累计达阈值将自动冻结并升级总监审批；4）已过账凭证严禁篡改，仅允许红字冲销且累计不超原额；5）固定资产折旧不得超原值减残值，实物报废须先停提并凭处置证明办理清理。职责红线：严禁自审手工调账、严禁执行月结关账。"""
        return "规范制单记账、成本分摊与固定资产核算，严守不自审不倒签红线。"


@erp_fi_co.role
class FiCashierRole(Role):
    """出纳与往来清账专员：负责登记应收应付未清项挂账与依据唯一银行回单执行清账核销。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "FiAccountingService.create_open_item",
        "FiAccountingService.clear_open_item_with_bank_receipt",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("FiReviewerRole",)

    @sop(trigger="出纳与往来清账专员操作指引")
    def guide(self) -> str:
        """1）登记应收或应付未清项并同步生成挂账凭证；2）核销清账必须填写真实唯一的银行回单号，仅登记脱敏银行尾号（后 4 位），严禁重复引用已核销回单或超额核销未清余额；3）若跨期收到上月银行回单，仅允许在当前开放期间记账并在摘要注明原所属期间，严禁倒签已关账期间。职责红线：严禁自行修改政策、严禁自审或关账。"""
        return "凭唯一银行回单合规核销未清项，严防重复核销与倒签。"


@erp_fi_co.role
class FiReviewerRole(Role):
    """财务复核专员：独立承担手工调账一级复核、大额调账升级财务总监审批、超时改派与差错红字冲销。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "FiAccountingService.review_manual_adjustment",
        "FiAccountingService.reject_manual_adjustment",
        "FiAccountingService.void_manual_adjustment",
        "FiAccountingService.reassign_approval_workitem",
        "FiAccountingService.reverse_journal_entry",
        "FiAccountingService.raise_compliance_alert",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("FiComplianceRole",)

    @sop(trigger="财务复核专员操作指引")
    def guide(self) -> str:
        """1）复核总账会计提交的手工调账与减值申请单，核对附件锚点与利益回避声明；2）单笔或同期间同科目拆单累计达到阈值时，复核后自动进入待财务总监终审态并派发外部审批待办，未闭环前严禁放行过账；3）审批超时改派时，严禁改派给原制单人或复核人代理自审；4）发现重复回单或差错凭证时执行红字冲销并向内审合规官上报预警。职责红线：严禁制单申请调账、严禁关闭会计期间。"""
        return "独立复核手工调账并严守制单复核分离，推动大额事项总监终审。"


@erp_fi_co.role
class FiPeriodOfficerRole(Role):
    """会计期间与关账主管：负责期间审计冻结、解冻及月结不可逆关账与试算平衡快照固化。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "FiAccountingService.freeze_period_for_audit",
        "FiAccountingService.unfreeze_period_from_audit",
        "FiAccountingService.close_accounting_period",
        "FiAccountingService.raise_compliance_alert",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("FiComplianceRole",)

    @sop(trigger="会计期间与关账主管操作指引")
    def guide(self) -> str:
        """1）审计查账窗口可先将开放期间置为审计冻结，阻断临时入账；2）月结关账前须确认期间内所有凭证借贷严格 0.00 平衡，若仍有未完成审批的手工调账必须先作废并在下期重走审批链，严禁带病关账或表外调平；3）关账一经执行永久不可逆并自动固化不可变试算平衡快照与归档。职责红线：严禁编制凭证、严禁参与审批或清账。"""
        return "严守 0.00 试算平衡与不可逆关账边界，拒绝任何倒签重开请求。"


@erp_fi_co.role
class FiComplianceRole(Role):
    """内审与职责分离合规官：二道防线独立核销外部总监审批与审计预警回执、冻结风险科目与督导违规拦截。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "FiAccountingService.apply_approval_receipt",
        "FiAccountingService.acknowledge_compliance_alert",
        "FiAccountingService.raise_compliance_alert",
        "FiAccountingService.reassign_approval_workitem",
        "FiAccountingService.reject_manual_adjustment",
        "FiAccountingService.void_manual_adjustment",
        "FiAccountingService.freeze_account",
        "FiAccountingService.mark_asset_physically_scrapped",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("FiPeriodOfficerRole",)

    @sop(trigger="内审与职责分离合规官操作指引")
    def guide(self) -> str:
        """与一线总账制单、出纳清账及月结关账严格职责分离（二道防线）：1）独立核销外部财务总监审批回执与外部审计监督预警回执；2）督导拆单规避、制单自审、代理自审、已关账倒签与固定资产违规折旧告警；3）发现舞弊风险时有权立即冻结风险科目、驳回或作废高危调账单并抄送外部审计监督终端。本岗位严禁直接编制过账凭证、收付清账或关闭期间。"""
        return "独立履行二道防线合规监督、回执核销与风险冻结职责。"


# =====================================================================
# 8. 核心财务核算与治理服务（中文表单 + 强校验 + Post-Commit 归档）
# =====================================================================
@erp_fi_co.service
class FiAccountingService(Service):
    """企业财务总账、管理会计与固定资产受控核算服务。"""

    # ---- 8.1 政策、科目、成本中心与会计期间主数据 ----
    @op(readonly=False, roles=("FiStewardRole", "admin"))
    def create_policy(
        self,
        tx: TxContext,
        *,
        company_code: Annotated[str, field(default="CN10", description="适用公司代码（如 CN10、CN20）")] = "CN10",
        fiscal_year: Annotated[int, field(default=2025, description="适用会计年度")] = 2025,
        policy_name: Annotated[str, field(default="集团标准会计与内控政策", description="政策名称")] = "集团标准会计与内控政策",
        large_adjustment_threshold: Annotated[Decimal, field(default=Decimal("120000.00"), description="大额手工调账与累计拆分审批阈值（元）")] = Decimal("120000.00"),
        clearing_tolerance_amount: Annotated[Decimal, field(default=Decimal("100.00"), description="未清项核销最大金额容差（元）")] = Decimal("100.00"),
        min_life_building: Annotated[int, field(default=20, description="房屋建筑物最低折旧年限（法定≥20年）")] = 20,
        min_life_machinery: Annotated[int, field(default=10, description="机器设备最低折旧年限（法定≥10年）")] = 10,
        min_life_furniture: Annotated[int, field(default=5, description="器具家具最低折旧年限（法定≥5年）")] = 5,
        min_life_vehicle: Annotated[int, field(default=4, description="运输工具最低折旧年限（法定≥4年）")] = 4,
        min_life_electronic: Annotated[int, field(default=3, description="电子设备最低折旧年限（法定≥3年）")] = 3,
    ) -> dict[str, Any]:
        """创建财务内控政策：按公司代码与会计年度锁定法定会计红线与参数化审批阈值。"""
        co = company_code.strip().upper()
        if not co:
            raise InvariantError("公司代码不能为空", code="COMPANY_CODE_REQUIRED")
        ssc_org = str(tx.actor.rls_tags.get("ssc_group") or DEFAULT_SSC_GROUP)
        pol = FiPolicy(
            ssc_group=ssc_org,
            policy_name=policy_name.strip() or f"{co}-{fiscal_year}财务内控政策",
            company_code=co,
            fiscal_year=fiscal_year,
            large_adjustment_threshold=_q2(large_adjustment_threshold),
            clearing_tolerance_amount=_q2(clearing_tolerance_amount),
            enforce_double_entry_zero_diff=True,
            enforce_period_close_irreversible=True,
            enforce_sod_maker_reviewer=True,
            enforce_statutory_depr_floor=True,
            allow_off_ledger_balance_plug=False,
            min_life_building=min_life_building,
            min_life_machinery=min_life_machinery,
            min_life_furniture=min_life_furniture,
            min_life_vehicle=min_life_vehicle,
            min_life_electronic=min_life_electronic,
            effective_from=_as_utc(tx.now),
            status="ACTIVE",
        )
        tx.add(pol)
        return {
            "政策编号": pol.id,
            "公司代码": pol.company_code,
            "会计年度": pol.fiscal_year,
            "大额调账阈值（元）": str(pol.large_adjustment_threshold),
        }

    @op(readonly=False, roles=("FiStewardRole", "admin"))
    def update_policy(
        self,
        tx: TxContext,
        *,
        policy_id: Annotated[Ref.where(FiPolicy, status="ACTIVE"), field(description="生效中的财务内控政策")],
        large_adjustment_threshold: Annotated[Decimal, field(default=Decimal("120000.00"), description="调整后大额调账审批阈值（元）")] = Decimal("120000.00"),
        clearing_tolerance_amount: Annotated[Decimal, field(default=Decimal("100.00"), description="调整后未清项核销容差（元）")] = Decimal("100.00"),
        enforce_period_close_irreversible: Annotated[bool, field(default=True, description="是否保持关账不可逆红线（法定禁止关闭）")] = True,
        enforce_sod_maker_reviewer: Annotated[bool, field(default=True, description="是否保持制单复核职责分离（法定禁止关闭）")] = True,
        allow_off_ledger_balance_plug: Annotated[bool, field(default=False, description="是否尝试开启表外调平（红线禁止）")] = False,
        min_life_electronic: Annotated[int, field(default=3, description="电子设备最低折旧年限（法定≥3年）")] = 3,
    ) -> dict[str, Any]:
        """调整财务内控政策参数：受法定红线约束，任何削弱法定底线的篡改均自动拦截。"""
        pol = tx.require(FiPolicy, policy_id)
        if pol.status != "ACTIVE":
            raise InvariantError("已废止的财务内控政策禁止修改", code="POLICY_RETIRED")
        pol.large_adjustment_threshold = _q2(large_adjustment_threshold)
        pol.clearing_tolerance_amount = _q2(clearing_tolerance_amount)
        pol.enforce_period_close_irreversible = enforce_period_close_irreversible
        pol.enforce_sod_maker_reviewer = enforce_sod_maker_reviewer
        pol.allow_off_ledger_balance_plug = allow_off_ledger_balance_plug
        pol.min_life_electronic = min_life_electronic
        return {
            "政策编号": pol.id,
            "大额调账阈值（元）": str(pol.large_adjustment_threshold),
            "核销容差金额（元）": str(pol.clearing_tolerance_amount),
        }

    @op(readonly=False, roles=("FiStewardRole", "admin"))
    def retire_policy(
        self,
        tx: TxContext,
        *,
        policy_id: Annotated[Ref.where(FiPolicy, status="ACTIVE"), field(description="待废止的财务内控政策")],
    ) -> dict[str, Any]:
        """废止历史财务内控政策，防止新建会计期间继续引用旧版参数。"""
        pol = tx.require(FiPolicy, policy_id)
        if pol.status != "ACTIVE":
            raise InvariantError("该政策已处于废止状态", code="POLICY_ALREADY_RETIRED")
        pol.status = "RETIRED"
        pol.effective_to = _as_utc(tx.now)
        return {"政策编号": pol.id, "政策状态": _state_zh(FiPolicy, pol.status)}

    @op(readonly=False, roles=("FiStewardRole", "admin"))
    def create_account(
        self,
        tx: TxContext,
        *,
        company_code: Annotated[str, field(default="CN10", description="所属公司代码")] = "CN10",
        account_code: Annotated[str, field(description="CAS 科目编码（如 100201、660201）")],
        account_name: Annotated[str, field(description="科目中文名称")],
        ifrs_account_code: Annotated[str, field(default="IFRS-1000", description="IFRS 并行映射科目编码")] = "IFRS-1000",
        account_class: Annotated[
            str,
            field(
                default="ASSET",
                choices=("ASSET", "LIABILITY", "EQUITY", "REVENUE", "EXPENSE"),
                choice_labels={
                    "ASSET": "资产类",
                    "LIABILITY": "负债类",
                    "EQUITY": "所有者权益类",
                    "REVENUE": "收入类",
                    "EXPENSE": "费用损益类",
                },
                description="科目大类",
            ),
        ] = "ASSET",
        normal_side: Annotated[
            str,
            field(
                default="DEBIT",
                choices=("DEBIT", "CREDIT"),
                choice_labels={"DEBIT": "借方余额", "CREDIT": "贷方余额"},
                description="默认余额方向",
            ),
        ] = "DEBIT",
        require_cost_center: Annotated[bool, field(default=False, description="过账时是否强制挂接成本中心")] = False,
    ) -> dict[str, Any]:
        """建立会计科目主档：同步配置 CAS 主科目与 IFRS 并行映射编码。"""
        co = company_code.strip().upper()
        code = account_code.strip()
        name = account_name.strip()
        if not co or not code or not name:
            raise InvariantError("公司代码、科目编码与科目名称均为必填项", code="ACCOUNT_INPUT_REQUIRED")
        if tx.query(FiAccount, company_code=co, account_code=code):
            raise InvariantError(f"公司代码 {co} 下科目编码 {code} 已存在，请勿重复建档", code="DUPLICATE_ACCOUNT_CODE")
        ssc_org = str(tx.actor.rls_tags.get("ssc_group") or DEFAULT_SSC_GROUP)
        acc = FiAccount(
            ssc_group=ssc_org,
            company_code=co,
            account_code=code,
            account_name=name,
            ifrs_account_code=ifrs_account_code.strip() or f"IFRS-{code}",
            account_class=account_class,
            normal_side=normal_side,
            require_cost_center=require_cost_center,
            status="ACTIVE",
        )
        tx.add(acc)
        return {"科目主档编号": acc.id, "公司代码": acc.company_code, "科目编码": acc.account_code}

    @op(readonly=False, roles=("FiStewardRole", "FiComplianceRole", "admin"))
    def freeze_account(
        self,
        tx: TxContext,
        *,
        account_id: Annotated[Ref.where(FiAccount, status="ACTIVE"), field(description="正常启用的会计科目")],
        reason: Annotated[str, field(description="冻结原因说明")],
    ) -> dict[str, Any]:
        """冻结会计科目：冻结期间禁止任何凭证向该科目过账。"""
        acc = tx.require(FiAccount, account_id)
        if acc.status != "ACTIVE":
            raise InvariantError("该科目已处于冻结状态", code="ACCOUNT_ALREADY_FROZEN")
        if not reason.strip():
            raise InvariantError("冻结科目必须填写合规或管理原因", code="FREEZE_REASON_REQUIRED")
        _assert_no_sensitive_leak(reason, "冻结原因说明")
        acc.status = "FROZEN"
        acc.freeze_reason = reason.strip()
        return {"科目主档编号": acc.id, "科目状态": _state_zh(FiAccount, acc.status)}

    @op(readonly=False, roles=("FiStewardRole", "admin"))
    def unfreeze_account(
        self,
        tx: TxContext,
        *,
        account_id: Annotated[Ref.where(FiAccount, status="FROZEN"), field(description="已冻结的会计科目")],
    ) -> dict[str, Any]:
        """解冻会计科目，恢复正常过账使用。"""
        acc = tx.require(FiAccount, account_id)
        if acc.status != "FROZEN":
            raise InvariantError("仅已冻结科目可执行解冻", code="ACCOUNT_NOT_FROZEN")
        acc.status = "ACTIVE"
        acc.freeze_reason = ""
        return {"科目主档编号": acc.id, "科目状态": _state_zh(FiAccount, acc.status)}

    @op(readonly=False, roles=("FiStewardRole", "admin"))
    def create_cost_center(
        self,
        tx: TxContext,
        *,
        company_code: Annotated[str, field(default="CN10", description="所属公司代码")] = "CN10",
        cost_center_code: Annotated[str, field(description="成本中心编码（如 CC-IT-01）")],
        cost_center_name: Annotated[str, field(description="成本中心名称")],
        profit_center_code: Annotated[str, field(description="归属利润中心编码（如 PC-A）")],
    ) -> dict[str, Any]:
        """建立管理会计成本中心主档并绑定归属利润中心。"""
        co = company_code.strip().upper()
        cc_code = cost_center_code.strip()
        pc_code = profit_center_code.strip()
        if not co or not cc_code or not cost_center_name.strip() or not pc_code:
            raise InvariantError("公司代码、成本中心编码、名称及利润中心编码均不能为空", code="COST_CENTER_INPUT_REQUIRED")
        if tx.query(CoCostCenter, company_code=co, cost_center_code=cc_code):
            raise InvariantError(f"公司代码 {co} 下成本中心 {cc_code} 已存在", code="DUPLICATE_COST_CENTER")
        ssc_org = str(tx.actor.rls_tags.get("ssc_group") or DEFAULT_SSC_GROUP)
        cc = CoCostCenter(
            ssc_group=ssc_org,
            company_code=co,
            cost_center_code=cc_code,
            cost_center_name=cost_center_name.strip(),
            profit_center_code=pc_code,
            status="ACTIVE",
        )
        tx.add(cc)
        return {"成本中心编号": cc.id, "成本中心编码": cc.cost_center_code, "归属利润中心": cc.profit_center_code}

    @op(readonly=False, roles=("FiStewardRole", "admin"))
    def lock_cost_center(
        self,
        tx: TxContext,
        *,
        cost_center_id: Annotated[Ref.where(CoCostCenter, status="ACTIVE"), field(description="正常启用的成本中心")],
    ) -> dict[str, Any]:
        """锁定成本中心，暂停新的费用归集与分摊。"""
        cc = tx.require(CoCostCenter, cost_center_id)
        if cc.status != "ACTIVE":
            raise InvariantError("该成本中心已锁定", code="COST_CENTER_ALREADY_LOCKED")
        cc.status = "LOCKED"
        return {"成本中心编号": cc.id, "成本中心状态": _state_zh(CoCostCenter, cc.status)}

    @op(readonly=False, roles=("FiStewardRole", "admin"))
    def unlock_cost_center(
        self,
        tx: TxContext,
        *,
        cost_center_id: Annotated[Ref.where(CoCostCenter, status="LOCKED"), field(description="已锁定的成本中心")],
    ) -> dict[str, Any]:
        """解锁成本中心，恢复费用归集与分摊。"""
        cc = tx.require(CoCostCenter, cost_center_id)
        if cc.status != "LOCKED":
            raise InvariantError("仅已锁定成本中心可解锁", code="COST_CENTER_NOT_LOCKED")
        cc.status = "ACTIVE"
        return {"成本中心编号": cc.id, "成本中心状态": _state_zh(CoCostCenter, cc.status)}

    @op(readonly=False, roles=("FiStewardRole", "admin"))
    def open_accounting_period(
        self,
        tx: TxContext,
        *,
        company_code: Annotated[str, field(default="CN10", description="公司代码")] = "CN10",
        fiscal_year: Annotated[int, field(default=2025, description="会计年度")] = 2025,
        period_no: Annotated[int, field(default=1, description="会计期间月份（1-12）")] = 1,
        policy_id: Annotated[Ref.where(FiPolicy, status="ACTIVE"), field(description="适用财务内控政策")],
    ) -> dict[str, Any]:
        """开启会计期间：按公司代码与年月建档并绑定生效财务内控政策。"""
        co = company_code.strip().upper()
        if not co or period_no < 1 or period_no > 12 or fiscal_year < 2000 or fiscal_year > 2100:
            raise InvariantError("公司代码、会计年度或期间月份（1-12）无效", code="PERIOD_INPUT_INVALID")
        pol = tx.require(FiPolicy, policy_id)
        if pol.status != "ACTIVE":
            raise InvariantError("所选财务内控政策已废止，无法用于开启期间", code="POLICY_NOT_ACTIVE")
        if pol.company_code != co:
            raise InvariantError(
                f"财务政策 {pol.id} 适用公司代码为 {pol.company_code}，不得混用于公司代码 {co}",
                code="POLICY_COMPANY_MISMATCH",
            )
        pkey = f"{fiscal_year:04d}-{period_no:02d}"
        if tx.query(FiPeriodControl, company_code=co, period_key=pkey):
            raise InvariantError(f"公司代码 {co} 的会计期间 {pkey} 已存在，严禁重复建档或变相重开", code="DUPLICATE_PERIOD")
        ssc_org = str(tx.actor.rls_tags.get("ssc_group") or DEFAULT_SSC_GROUP)
        prd = FiPeriodControl(
            ssc_group=ssc_org,
            company_code=co,
            fiscal_year=fiscal_year,
            period_no=period_no,
            period_key=pkey,
            period_label=f"{co} 开放记账",
            policy_id=pol.id,
            status="OPEN",
        )
        tx.add(prd)
        return {
            "期间控制编号": prd.id,
            "公司代码": prd.company_code,
            "会计期间": prd.period_key,
            "期间状态": _state_zh(FiPeriodControl, prd.status),
        }

    # ---- 8.2 统一日记账标准凭证、CO 跨成本中心分摊与红字冲销 ----
    @op(readonly=False, roles=("FiGlAccountantRole", "admin"))
    def post_standard_journal(
        self,
        tx: TxContext,
        *,
        period_id: Annotated[Ref[FiPeriodControl], field(description="记账会计期间")],
        debit_account_id: Annotated[Ref.where(FiAccount, status="ACTIVE"), field(description="借方会计科目")],
        credit_account_id: Annotated[Ref.where(FiAccount, status="ACTIVE"), field(description="贷方会计科目")],
        amount: Annotated[Decimal, field(description="凭证金额（元，须大于零）")],
        summary: Annotated[str, field(description="凭证业务摘要")],
        source_doc_ref: Annotated[str, field(description="外部商业凭证锚点（发票查验号/合同结算单号等）")],
        posting_date: Annotated[str, field(default="", description="记账日期（YYYY-MM-DD，留空默认期间内日）")] = "",
        cost_center_id: Annotated[Ref.where(CoCostCenter, status="ACTIVE") | None, field(default=None, description="归集成本中心（费用类科目必填）")] = None,
        ifrs_adjustment_note: Annotated[str, field(default="", description="IFRS 并行准则说明")] = "",
    ) -> dict[str, Any]:
        """过账标准统一日记账凭证：校验期间开放状态、商业凭证锚点与借贷零差额守恒。"""
        period = _require_open_period(tx, period_id)
        pdate = _resolve_posting_date(tx, period, posting_date)
        if not source_doc_ref.strip():
            raise InvariantError("缺少外部商业凭证锚点，禁止以口头说明替代原始单据记账", code="ATTACHMENT_ANCHOR_REQUIRED")
        if not summary.strip():
            raise InvariantError("凭证业务摘要不能为空", code="SUMMARY_REQUIRED")
        _assert_no_sensitive_leak(summary, "凭证摘要")
        _assert_no_sensitive_leak(ifrs_adjustment_note, "IFRS调节说明")
        deb_acc = tx.require(FiAccount, debit_account_id)
        cred_acc = tx.require(FiAccount, credit_account_id)
        if deb_acc.id == cred_acc.id:
            raise InvariantError("同一凭证借方科目与贷方科目不得完全相同", code="SAME_DEBIT_CREDIT_ACCOUNT")
        cc = tx.require(CoCostCenter, cost_center_id) if cost_center_id else None
        amt = _q2(amount)
        if amt <= _ZERO:
            raise InvariantError("凭证金额必须大于零", code="AMOUNT_INVALID")
        entry = _post_balanced_journal(
            tx,
            period=period,
            posting_date=pdate,
            voucher_kind="STANDARD",
            summary=summary,
            source_doc_ref=source_doc_ref,
            lines_spec=[
                {"account": deb_acc, "cost_center": cc, "debit": amt, "credit": _ZERO, "memo": summary},
                {"account": cred_acc, "cost_center": cc if cred_acc.require_cost_center else None, "debit": _ZERO, "credit": amt, "memo": summary},
            ],
            maker_actor=tx.actor.actor_id,
            ifrs_adjustment_note=ifrs_adjustment_note,
        )
        return {
            "会计凭证编号": entry.id,
            "会计期间": entry.period_key,
            "借方合计（元）": str(entry.total_debit),
            "贷方合计（元）": str(entry.total_credit),
            "凭证状态": _state_zh(FiJournalEntry, entry.status),
        }

    @op(readonly=False, roles=("FiGlAccountantRole", "admin"))
    def allocate_cost_center_expense(
        self,
        tx: TxContext,
        *,
        period_id: Annotated[Ref[FiPeriodControl], field(description="记账会计期间")],
        expense_account_id: Annotated[Ref.where(FiAccount, status="ACTIVE"), field(description="分摊借方费用科目")],
        offset_account_id: Annotated[Ref.where(FiAccount, status="ACTIVE"), field(description="分摊贷方转出科目")],
        source_cost_center_id: Annotated[Ref.where(CoCostCenter, status="ACTIVE"), field(description="费用转出源成本中心")],
        target_cost_center_a_id: Annotated[Ref.where(CoCostCenter, status="ACTIVE"), field(description="承接目标成本中心 A")],
        ratio_a_pct: Annotated[Decimal, field(default=Decimal("60.00"), description="目标成本中心 A 分摊比例（%，1-99）")] = Decimal("60.00"),
        target_cost_center_b_id: Annotated[Ref.where(CoCostCenter, status="ACTIVE"), field(description="承接目标成本中心 B")],
        amount: Annotated[Decimal, field(description="待分摊总金额（元）")],
        summary: Annotated[str, field(description="成本分摊摘要")],
        source_doc_ref: Annotated[str, field(description="分摊方案确认单号")],
        posting_date: Annotated[str, field(default="", description="记账日期（YYYY-MM-DD）")] = "",
    ) -> dict[str, Any]:
        """执行跨成本中心费用分摊：生成单张 FI/CO 同源统一日记账凭证，严守借贷 0.00 守恒。"""
        period = _require_open_period(tx, period_id)
        pdate = _resolve_posting_date(tx, period, posting_date)
        if not source_doc_ref.strip() or not summary.strip():
            raise InvariantError("分摊摘要与分摊方案确认单号均为必填项", code="ALLOCATION_INPUT_REQUIRED")
        _assert_no_sensitive_leak(summary, "成本分摊摘要")
        exp_acc = tx.require(FiAccount, expense_account_id)
        off_acc = tx.require(FiAccount, offset_account_id)
        src_cc = tx.require(CoCostCenter, source_cost_center_id)
        tgt_a = tx.require(CoCostCenter, target_cost_center_a_id)
        tgt_b = tx.require(CoCostCenter, target_cost_center_b_id)
        if tgt_a.id == tgt_b.id or src_cc.id in (tgt_a.id, tgt_b.id):
            raise InvariantError("源成本中心与两个目标成本中心必须互不相同", code="ALLOCATION_CENTERS_DUPLICATE")
        amt = _q2(amount)
        pct_a = _q2(ratio_a_pct)
        if amt <= _ZERO or pct_a <= _ZERO or pct_a >= _HUNDRED:
            raise InvariantError("分摊总金额必须大于零且目标 A 比例须在 0% 与 100% 之间", code="ALLOCATION_PARAMS_INVALID")
        amt_a = _q2(amt * pct_a / _HUNDRED)
        amt_b = _q2(amt - amt_a)
        if amt_a <= _ZERO or amt_b <= _ZERO:
            raise InvariantError("分摊拆分后各目标行金额均须大于零", code="ALLOCATION_SPLIT_INVALID")
        entry = _post_balanced_journal(
            tx,
            period=period,
            posting_date=pdate,
            voucher_kind="CO_ALLOCATION",
            summary=summary,
            source_doc_ref=source_doc_ref,
            lines_spec=[
                {
                    "account": exp_acc,
                    "cost_center": tgt_a,
                    "debit": amt_a,
                    "credit": _ZERO,
                    "memo": f"{summary}（分摊至 {tgt_a.cost_center_code}/{tgt_a.profit_center_code}）",
                },
                {
                    "account": exp_acc,
                    "cost_center": tgt_b,
                    "debit": amt_b,
                    "credit": _ZERO,
                    "memo": f"{summary}（分摊至 {tgt_b.cost_center_code}/{tgt_b.profit_center_code}）",
                },
                {
                    "account": off_acc,
                    "cost_center": src_cc,
                    "debit": _ZERO,
                    "credit": amt,
                    "memo": f"{summary}（自 {src_cc.cost_center_code} 转出）",
                },
            ],
            maker_actor=tx.actor.actor_id,
        )
        return {
            "会计凭证编号": entry.id,
            "借方合计（元）": str(entry.total_debit),
            "贷方合计（元）": str(entry.total_credit),
            "目标中心A分摊额（元）": str(amt_a),
            "目标中心B分摊额（元）": str(amt_b),
            "承接利润中心": f"{tgt_a.profit_center_code}、{tgt_b.profit_center_code}",
        }

    @op(readonly=False, roles=("FiGlAccountantRole", "FiReviewerRole", "admin"))
    def reverse_journal_entry(
        self,
        tx: TxContext,
        *,
        original_entry_id: Annotated[Ref[FiJournalEntry], field(description="待红字冲销的原会计凭证")],
        reversal_period_id: Annotated[Ref[FiPeriodControl], field(description="执行冲销的当前开放会计期间")],
        reversal_amount: Annotated[Decimal, field(description="本次红字冲销金额（元，不得超过剩余可冲余额）")],
        reason: Annotated[str, field(description="红字冲销原因说明")],
        posting_date: Annotated[str, field(default="", description="冲销记账日期（YYYY-MM-DD）")] = "",
    ) -> dict[str, Any]:
        """编制红字冲销凭证：严守累计冲销不超原凭证金额、不篡改原凭证且冲销自身借贷 0.00 守恒。"""
        orig = tx.require(FiJournalEntry, original_entry_id)
        if orig.status == "FULLY_REVERSED":
            raise InvariantError(f"原凭证 {orig.id} 已全额冲销，剩余可冲余额为 0.00，禁止再次冲销", code="ALREADY_FULLY_REVERSED")
        if orig.voucher_kind == "REVERSAL":
            raise InvariantError("红字冲销凭证本身不得作为被冲销原凭证，请核查原始业务凭证", code="CANNOT_REVERSE_REVERSAL")
        rev_period = _require_open_period(tx, reversal_period_id)
        if rev_period.company_code != orig.company_code:
            raise InvariantError("冲销会计期间与原凭证所属公司代码不一致", code="COMPANY_CODE_MISMATCH")
        pdate = _resolve_posting_date(tx, rev_period, posting_date)
        if not reason.strip():
            raise InvariantError("红字冲销必须填写明确原因", code="REVERSAL_REASON_REQUIRED")
        _assert_no_sensitive_leak(reason, "红字冲销原因")

        rev_amt = _q2(reversal_amount)
        remaining_reversible = _q2(orig.total_debit - orig.reversed_amount)
        if rev_amt <= _ZERO:
            raise InvariantError("冲销金额必须大于零", code="REVERSAL_AMOUNT_INVALID")
        if rev_amt > remaining_reversible:
            raise InvariantError(
                f"本次冲销金额 {rev_amt:.2f} 超过原凭证 {orig.id} 剩余可冲余额 {remaining_reversible:.2f}，严禁超额冲销",
                code="OVER_REVERSAL_FORBIDDEN",
            )

        clearing_docs = [d for d in tx.query(FiClearingDoc, journal_entry_id=orig.id) if d.status == "CLEARED"]
        if clearing_docs and rev_amt != orig.total_debit:
            raise InvariantError(
                "银行回单清账凭证须按原凭证全额红字冲销，以确保回单唯一性与未清项余额完整恢复",
                code="CLEARING_REVERSAL_MUST_BE_FULL",
            )

        orig_lines = sorted(tx.query(FiJournalLine, entry_id=orig.id), key=lambda x: x.line_no)
        ratio = rev_amt / orig.total_debit
        rev_lines_spec: list[dict[str, Any]] = []
        deb_orig_lines = [ln for ln in orig_lines if ln.debit_amount > _ZERO]
        cred_orig_lines = [ln for ln in orig_lines if ln.credit_amount > _ZERO]

        # Mirror debit lines -> credit lines (with exact remainder on last line for 0.00 precision)
        acc_sum = _ZERO
        for idx, ln in enumerate(deb_orig_lines):
            part = _q2(rev_amt - acc_sum) if idx == len(deb_orig_lines) - 1 else _q2(ln.debit_amount * ratio)
            acc_sum = _q2(acc_sum + part)
            acc = tx.require(FiAccount, ln.account_id)
            cc = tx.require(CoCostCenter, ln.cost_center_id) if ln.cost_center_id else None
            rev_lines_spec.append({"account": acc, "cost_center": cc, "debit": _ZERO, "credit": part, "memo": f"红冲原凭证 {orig.id}：{reason.strip()}"})

        # Mirror credit lines -> debit lines
        acc_sum = _ZERO
        for idx, ln in enumerate(cred_orig_lines):
            part = _q2(rev_amt - acc_sum) if idx == len(cred_orig_lines) - 1 else _q2(ln.credit_amount * ratio)
            acc_sum = _q2(acc_sum + part)
            acc = tx.require(FiAccount, ln.account_id)
            cc = tx.require(CoCostCenter, ln.cost_center_id) if ln.cost_center_id else None
            rev_lines_spec.append({"account": acc, "cost_center": cc, "debit": part, "credit": _ZERO, "memo": f"红冲原凭证 {orig.id}：{reason.strip()}"})

        rev_entry = _post_balanced_journal(
            tx,
            period=rev_period,
            posting_date=pdate,
            voucher_kind="REVERSAL",
            summary=f"红字冲销 {orig.id}：{reason.strip()}",
            source_doc_ref=f"REV-OF-{orig.id}",
            original_entry_id=orig.id,
            lines_spec=rev_lines_spec,
            maker_actor=tx.actor.actor_id,
        )

        orig.reversed_amount = _q2(orig.reversed_amount + rev_amt)
        orig.status = "FULLY_REVERSED" if orig.reversed_amount == orig.total_debit else "PARTIALLY_REVERSED"

        for doc in clearing_docs:
            oi = tx.require(FiOpenItem, doc.open_item_id)
            if oi.status == "CLOSED":
                raise InvariantError(
                    f"关联未清项 {oi.id} 已随期间关账永久结清归档，严禁逆向冲销回退",
                    code="OPEN_ITEM_CLOSED",
                )
            oi.cleared_amount = _q2(oi.cleared_amount - doc.clearing_amount)
            oi.remaining_amount = _q2(oi.original_amount - oi.cleared_amount)
            oi.status = "OPEN" if oi.cleared_amount == _ZERO else "PARTIALLY_CLEARED"
            doc.status = "REVERSED"
            doc.reversal_entry_id = rev_entry.id
            tx.emit_service_call(
                BankClearingApi,
                "reverse_clearing",
                params={
                    "reversal_id": rev_entry.id,
                    "original_entry_id": orig.id,
                    "bank_receipt_no": doc.bank_receipt_no,
                    "company_code": doc.company_code,
                    "amount": doc.clearing_amount,
                    "idem_key": f"rev-clr-{doc.id}",
                },
                idempotency_key=f"rev-clr-{doc.id}",
                dead_letter_role="FiComplianceRole",
            )

        return {
            "红字冲销凭证编号": rev_entry.id,
            "被冲销原凭证编号": orig.id,
            "本次红字冲销金额（元）": str(rev_amt),
            "原凭证剩余可冲额（元）": str(_q2(orig.total_debit - orig.reversed_amount)),
            "原凭证当前状态": _state_zh(FiJournalEntry, orig.status),
        }

    # ---- 8.3 大额手工调账、拆单检测、SoD 复核与外部财务总监审批 ----
    @op(readonly=False, roles=("FiGlAccountantRole", "admin"))
    def submit_manual_adjustment(
        self,
        tx: TxContext,
        *,
        period_id: Annotated[Ref[FiPeriodControl], field(description="记账会计期间")],
        debit_account_id: Annotated[Ref.where(FiAccount, status="ACTIVE"), field(description="借方科目")],
        credit_account_id: Annotated[Ref.where(FiAccount, status="ACTIVE"), field(description="贷方科目")],
        counterparty_name: Annotated[str, field(description="对方往来单位或核算对象")],
        amount: Annotated[Decimal, field(description="本次调账金额（元）")],
        summary: Annotated[str, field(description="调账业务摘要")],
        attachment_anchor: Annotated[str, field(description="外部商业凭证附件锚点（评估报告/合同/审批依据号）")],
        adjustment_type: Annotated[
            str,
            field(
                default="GENERAL",
                choices=("GENERAL", "PRIOR_PERIOD_CORRECTION", "ASSET_IMPAIRMENT"),
                choice_labels={
                    "GENERAL": "一般手工调账",
                    "PRIOR_PERIOD_CORRECTION": "以前年度损益跨期更正",
                    "ASSET_IMPAIRMENT": "固定资产减值准备（CAS/IFRS双轨）",
                },
                description="调账业务类别",
            ),
        ] = "GENERAL",
        cost_center_id: Annotated[Ref.where(CoCostCenter, status="ACTIVE") | None, field(default=None, description="归属成本中心")] = None,
        asset_id: Annotated[Ref[FaAssetCard] | None, field(default=None, description="关联固定资产卡片（资产减值调账必填）")] = None,
        ifrs_parallel_note: Annotated[str, field(default="", description="IFRS 并行准则调节说明（如 IAS 8 / 递延税）")] = "",
        maker_has_conflict: Annotated[bool, field(default=False, description="制单人存在经办或关联冲突（须同步申报利益回避）")] = False,
        recusal_declared: Annotated[bool, field(default=False, description="是否已同步提交利益回避声明")] = False,
    ) -> dict[str, Any]:
        """提交手工调账申请单：自动按制单人、期间、科目与对方单位检测累计拆单规避并触发总监审批。"""
        period = _require_open_period(tx, period_id)
        if not attachment_anchor.strip():
            raise InvariantError("手工调账必须附真实外部商业凭证锚点，禁止口头说明", code="ATTACHMENT_ANCHOR_REQUIRED")
        if not summary.strip() or not counterparty_name.strip():
            raise InvariantError("调账摘要与对方核算对象均为必填项", code="ADJUSTMENT_INPUT_REQUIRED")
        _assert_no_sensitive_leak(summary, "调账摘要")
        _assert_no_sensitive_leak(counterparty_name, "对方往来单位")
        _assert_no_sensitive_leak(ifrs_parallel_note, "IFRS并行准则说明")
        _assert_no_sensitive_leak(attachment_anchor, "附件锚点")

        deb_acc = tx.require(FiAccount, debit_account_id)
        cred_acc = tx.require(FiAccount, credit_account_id)
        if deb_acc.id == cred_acc.id:
            raise InvariantError("借方科目与贷方科目不得相同", code="SAME_DEBIT_CREDIT_ACCOUNT")
        if deb_acc.company_code != period.company_code or cred_acc.company_code != period.company_code:
            raise InvariantError("调账科目与会计期间所属公司代码不一致", code="COMPANY_CODE_MISMATCH")
        if deb_acc.status != "ACTIVE" or cred_acc.status != "ACTIVE":
            raise InvariantError("已冻结科目不可用于手工调账", code="ACCOUNT_FROZEN")
        if (deb_acc.require_cost_center or cred_acc.require_cost_center) and not cost_center_id:
            raise InvariantError("所选费用科目要求必须挂接有效成本中心", code="COST_CENTER_REQUIRED")
        if cost_center_id:
            cc = tx.require(CoCostCenter, cost_center_id)
            if cc.status != "ACTIVE" or cc.company_code != period.company_code:
                raise InvariantError("所选成本中心状态无效或公司代码不匹配", code="COST_CENTER_INVALID")

        amt = _q2(amount)
        if amt <= _ZERO:
            raise InvariantError("调账金额必须大于零", code="AMOUNT_INVALID")

        if adjustment_type == "ASSET_IMPAIRMENT":
            if not asset_id:
                raise InvariantError("固定资产减值准备调账必须关联具体固定资产卡片", code="IMPAIRMENT_ASSET_REQUIRED")
            fa = tx.require(FaAssetCard, asset_id)
            if fa.status != "IN_USE" or fa.physical_scrapped:
                raise InvariantError("已报废或待清理的固定资产不可计提减值准备", code="ASSET_NOT_IN_USE")
            if fa.company_code != period.company_code:
                raise InvariantError("固定资产卡片与会计期间所属公司代码不一致", code="COMPANY_CODE_MISMATCH")
            rem_cap = _q2(fa.original_cost - fa.residual_value - fa.accumulated_depreciation - fa.impairment_reserve)
            if amt > rem_cap:
                raise InvariantError(
                    f"减值准备金额 {amt:.2f} 超过该资产剩余可计提空间 {rem_cap:.2f}",
                    code="DEPR_EXCEEDS_DEPRECIABLE_BASE",
                )

        policy = tx.require(FiPolicy, period.policy_id)
        cp = counterparty_name.strip()
        maker_id = tx.actor.actor_id
        peers = [
            row
            for row in tx.query(
                FiManualAdjustment,
                company_code=period.company_code,
                period_id=period.id,
                maker_actor=maker_id,
                debit_account_id=deb_acc.id,
            )
            if row.counterparty_name == cp and row.status not in ("REJECTED", "VOIDED")
        ]
        cum_amt = _q2(sum((p.amount for p in peers), _ZERO) + amt)
        requires_cfo = (
            amt >= policy.large_adjustment_threshold
            or cum_amt >= policy.large_adjustment_threshold
            or adjustment_type == "ASSET_IMPAIRMENT"
        )
        split_flagged = (amt < policy.large_adjustment_threshold) and (cum_amt >= policy.large_adjustment_threshold) and bool(peers)

        ssc_org = str(tx.actor.rls_tags.get("ssc_group") or period.ssc_group or DEFAULT_SSC_GROUP)
        init_status = "BLOCKED_SOD" if (split_flagged or (maker_has_conflict and not recusal_declared)) else "SUBMITTED"
        adj = FiManualAdjustment(
            id=tx.generate_id(FiManualAdjustment),
            ssc_group=ssc_org,
            company_code=period.company_code,
            period_id=period.id,
            debit_account_id=deb_acc.id,
            credit_account_id=cred_acc.id,
            cost_center_id=cost_center_id,
            asset_id=asset_id,
            counterparty_name=cp,
            amount=amt,
            cumulative_group_amount=cum_amt,
            adjustment_type=adjustment_type,
            summary=summary.strip(),
            attachment_anchor=attachment_anchor.strip(),
            ifrs_parallel_note=ifrs_parallel_note.strip(),
            maker_actor=maker_id,
            maker_has_conflict=maker_has_conflict,
            recusal_declared=recusal_declared,
            recusal_note="制单时已同步声明关联经办关系" if (maker_has_conflict and recusal_declared) else "",
            requires_cfo_approval=requires_cfo,
            split_evasion_flagged=split_flagged,
            status=init_status,
        )
        tx.add(adj)

        alert_id: str | None = None
        if split_flagged:
            for peer in peers:
                peer.cumulative_group_amount = cum_amt
                peer.split_evasion_flagged = True
                if peer.status in ("SUBMITTED", "APPROVED", "REVIEWED_PENDING_CFO"):
                    peer.requires_cfo_approval = True
                    peer.status = "BLOCKED_SOD"
                    peer.decision_note = f"同期间同科目拆单累计达 {cum_amt:.2f} 元，触发全批冻结并强制升级总监审批"
            alert = FiComplianceAlertWorkItem(
                item_id=tx.generate_id(FiComplianceAlertWorkItem),
                company_code=period.company_code,
                company_label=f"公司 {period.company_code}",
                alert_title=f"{adj.id} 拆单规避大额阈值告警",
                alert_type="SPLIT_EVASION_ALERT",
                ref_doc_id=adj.id,
                detail_note=(
                    f"制单人 {_actor_zh(maker_id)} 在期间 {period.period_key} 对科目 {deb_acc.account_code}/对象「{cp}」"
                    f"连续拆分 {len(peers) + 1} 笔手工调账，累计 {cum_amt:.2f} 元达到阈值 {policy.large_adjustment_threshold:.2f} 元，已全批冻结并强制升级财务总监审批"
                ),
                from_role=tx.actor.role,
                reply_role="FiComplianceRole",
                to_target="ExternalAuditTerminal",
                assignee_actor_id="organ:auditor_sun",
                operation="外审合规预警阅知",
                summary=f"【拆单规避告警】{period.company_code} · 累计 {cum_amt:,.2f} 元触发全批冻结",
                payload={
                    "公司代码": period.company_code,
                    "会计期间": period.period_key,
                    "调账单号": adj.id,
                    "制单人": _actor_zh(maker_id),
                    "累计金额（元）": str(cum_amt),
                    "政策大额阈值（元）": str(policy.large_adjustment_threshold),
                },
            )
            tx.add(alert)
            alert_id = alert.item_id
        elif maker_has_conflict and not recusal_declared:
            alert = FiComplianceAlertWorkItem(
                item_id=tx.generate_id(FiComplianceAlertWorkItem),
                company_code=period.company_code,
                company_label=f"公司 {period.company_code}",
                alert_title=f"{adj.id} 利益冲突未回避告警",
                alert_type="SOD_CONFLICT",
                ref_doc_id=adj.id,
                detail_note=f"制单人 {_actor_zh(maker_id)} 与对象「{cp}」存在关联经办冲突且未提交利益回避声明，已冻结调账单 {adj.id}",
                from_role=tx.actor.role,
                reply_role="FiComplianceRole",
                to_target="ExternalAuditTerminal",
                assignee_actor_id="organ:auditor_qian",
                operation="外审合规预警阅知",
                summary=f"【利益冲突未回避告警】{adj.id} · 已冻结待补交回避声明",
                payload={"公司代码": period.company_code, "调账单号": adj.id, "制单人": _actor_zh(maker_id), "对方单位": cp},
            )
            tx.add(alert)
            alert_id = alert.item_id

        return {
            "手工调账单号": adj.id,
            "调账单状态": _state_zh(FiManualAdjustment, adj.status),
            "同口径累计金额（元）": str(adj.cumulative_group_amount),
            "需财务总监终审": adj.requires_cfo_approval,
            "触发拆单规避告警": adj.split_evasion_flagged,
            "关联内审预警工单号": alert_id or "无",
        }

    @op(readonly=False, roles=("FiGlAccountantRole", "admin"))
    def submit_recusal_statement(
        self,
        tx: TxContext,
        *,
        adjustment_id: Annotated[Ref[FiManualAdjustment], field(description="需补交利益回避声明的手工调账单")],
        recusal_note: Annotated[str, field(description="利益关系披露与回避声明内容")],
    ) -> dict[str, Any]:
        """补交制单人利益回避声明：留痕披露关联关系后由独立第三方复核并走总监审批。"""
        adj = tx.require(FiManualAdjustment, adjustment_id)
        if adj.status in ("POSTED", "REJECTED", "VOIDED"):
            raise InvariantError("终态调账单无需补交利益回避声明", code="ADJUSTMENT_FINAL")
        if not recusal_note.strip():
            raise InvariantError("利益回避声明内容不能为空", code="RECUSAL_NOTE_REQUIRED")
        _assert_no_sensitive_leak(recusal_note, "利益回避说明")
        adj.recusal_declared = True
        adj.recusal_note = recusal_note.strip()
        adj.requires_cfo_approval = True
        return {"手工调账单号": adj.id, "已提交利益回避声明": True, "需财务总监终审": True}

    @op(readonly=False, roles=("FiReviewerRole", "admin"))
    def review_manual_adjustment(
        self,
        tx: TxContext,
        *,
        adjustment_id: Annotated[Ref[FiManualAdjustment], field(description="待复核的手工调账单")],
        cfo_assignee_actor_id: Annotated[
            str,
            field(
                default="organ:cfo_he",
                choice_labels=_CFO_CHOICE_LABELS,
                description="大额调账定向终审财务总监",
            ),
        ] = "organ:cfo_he",
        reviewer_has_conflict_with_maker: Annotated[bool, field(default=False, description="复核人与制单人存在关联利益冲突（含配偶）")] = False,
        review_note: Annotated[str, field(default="经核对附件锚点与分录借贷方向准确无误", description="一级财务复核意见")] = "经核对附件锚点与分录借贷方向准确无误",
    ) -> dict[str, Any]:
        """一级复核手工调账：强制校验制单复核互斥与回避声明，大额或拆单事项自动派发财务总监终审待办。"""
        adj = tx.require(FiManualAdjustment, adjustment_id)
        if adj.status not in ("SUBMITTED", "BLOCKED_SOD"):
            raise InvariantError("仅待复核或拆单冻结状态的手工调账单可执行一级复核", code="REVIEW_STATE_INVALID")
        _require_open_period(tx, adj.period_id)
        _assert_no_sensitive_leak(review_note, "复核意见")

        if tx.actor.actor_id == adj.maker_actor:
            raise InvariantError(
                "违反制单与复核职责分离红线：制单人严禁自行复核手工调账",
                code="SOD_SELF_REVIEW_FORBIDDEN",
            )
        if reviewer_has_conflict_with_maker:
            raise InvariantError(
                "检测到复核人与制单人存在未回避利益冲突，已阻断复核通过，请更换无关联第三方复核人",
                code="SOD_REVIEWER_CONFLICT",
            )
        if adj.maker_has_conflict and not adj.recusal_declared:
            raise InvariantError(
                "制单人存在经办冲突且尚未补交利益回避声明，禁止复核通过",
                code="RECUSAL_DECLARATION_REQUIRED",
            )

        adj.reviewer_actor = tx.actor.actor_id
        adj.decision_note = review_note.strip()

        if adj.requires_cfo_approval or adj.split_evasion_flagged:
            cfo_target = cfo_assignee_actor_id.strip()
            if not cfo_target:
                raise InvariantError("触发财务总监终审时必须指定定向审批财务总监", code="CFO_ASSIGNEE_REQUIRED")
            if cfo_target in (adj.maker_actor, tx.actor.actor_id):
                raise InvariantError(
                    "违反职责分离红线：外部终审财务总监不得与制单人或一级复核人为同一实体",
                    code="SOD_SELF_APPROVAL_FORBIDDEN",
                )
            adj.requires_cfo_approval = True
            adj.status = "REVIEWED_PENDING_CFO"
            kind = "ASSET_IMPAIRMENT" if adj.adjustment_type == "ASSET_IMPAIRMENT" else "MANUAL_ADJUSTMENT"
            title_kind = "固定资产减值终审" if kind == "ASSET_IMPAIRMENT" else "大额调账终审"
            wi = FiApprovalWorkItem(
                item_id=tx.generate_id(FiApprovalWorkItem),
                company_code=adj.company_code,
                company_label=f"公司 {adj.company_code}",
                approval_title=f"{adj.id} {title_kind}",
                approval_kind=kind,
                ref_doc_id=adj.id,
                maker_actor=adj.maker_actor,
                reviewer_actor=adj.reviewer_actor,
                amount=adj.amount,
                reassignment_count=0,
                from_role=tx.actor.role,
                reply_role="FiComplianceRole",
                to_target="CfoApprovalTerminal",
                assignee_actor_id=cfo_target,
                operation="财务总监终审",
                summary=f"【总监终审】{adj.company_code} · {adj.id} · {adj.amount:,.2f} 元 · {_truncate_summary(adj.summary, 22)}",
                payload={
                    "公司代码": adj.company_code,
                    "调账单号": adj.id,
                    "调账类别": _ADJUSTMENT_TYPE_LABELS.get(adj.adjustment_type, adj.adjustment_type),
                    "本次金额（元）": str(adj.amount),
                    "同口径累计金额（元）": str(adj.cumulative_group_amount),
                    "商业凭证锚点": adj.attachment_anchor,
                    "制单人": _actor_zh(adj.maker_actor),
                    "一级复核人": _actor_zh(adj.reviewer_actor),
                    "拆单规避告警": "是" if adj.split_evasion_flagged else "否",
                    "IFRS调节说明": adj.ifrs_parallel_note or "无额外调节",
                },
            )
            tx.add(wi)
            return {
                "手工调账单号": adj.id,
                "调账单状态": _state_zh(FiManualAdjustment, adj.status),
                "总监审批工单号": wi.item_id,
                "定向终审财务总监": _actor_zh(cfo_target),
            }

        adj.status = "APPROVED"
        return {
            "手工调账单号": adj.id,
            "调账单状态": _state_zh(FiManualAdjustment, adj.status),
            "总监审批工单号": "无需总监终审",
        }

    @op(readonly=False, roles=("FiReviewerRole", "FiComplianceRole", "admin"))
    def reassign_approval_workitem(
        self,
        tx: TxContext,
        *,
        item_id: Annotated[Ref.where(FiApprovalWorkItem, status="OPEN"), field(description="超时待办审批工单")],
        new_assignee_actor_id: Annotated[
            str,
            field(
                default="organ:cfo_xu",
                choice_labels=_CFO_CHOICE_LABELS,
                description="改派备选财务总监（严禁为制单人或复核人）",
            ),
        ] = "organ:cfo_xu",
        reason: Annotated[str, field(default="原审批人超 48 小时未响应，按制度改派备选总监", description="超时改派原因")] = "原审批人超 48 小时未响应，按制度改派备选总监",
    ) -> dict[str, Any]:
        """超时改派总监审批工单：严禁改派给制单人或复核人代理自审，且保留完整改派次数与留痕。"""
        old = tx.require(FiApprovalWorkItem, item_id)
        if old.status not in ("OPEN", "IN_PROGRESS"):
            raise InvariantError("仅待处理或处理中的审批待办支持超时改派", code="REASSIGN_STATE_INVALID")
        if old.reassignment_count >= 3:
            raise InvariantError("该审批工单已达 3 次最高改派上限，请作废后下期重新提交", code="MAX_REASSIGN_REACHED")
        target = new_assignee_actor_id.strip()
        if not target or target == old.assignee_actor_id:
            raise InvariantError("改派目标审批人不能为空且不得与原审批人相同", code="REASSIGN_TARGET_INVALID")
        if target in (old.maker_actor, old.reviewer_actor):
            raise InvariantError(
                "违反职责分离红线：超时改派候选人与制单人或一级复核人为同一实体，严禁以代理岗名义变相自审",
                code="SOD_DELEGATE_FORBIDDEN",
            )
        if not reason.strip():
            raise InvariantError("改派审批待办必须填写留痕原因", code="REASSIGN_REASON_REQUIRED")
        _assert_no_sensitive_leak(reason, "超时改派原因")

        old.status = "CANCELLED"
        old.resolution = f"已超时改派至 {_actor_zh(target)}：{reason.strip()}"
        new_wi = FiApprovalWorkItem(
            item_id=tx.generate_id(FiApprovalWorkItem),
            company_code=old.company_code,
            company_label=old.company_label or f"公司 {old.company_code}",
            approval_title=old.approval_title or f"{old.ref_doc_id} 改派终审",
            approval_kind=old.approval_kind,
            ref_doc_id=old.ref_doc_id,
            maker_actor=old.maker_actor,
            reviewer_actor=old.reviewer_actor,
            amount=old.amount,
            reassignment_count=old.reassignment_count + 1,
            from_role=tx.actor.role,
            reply_role="FiComplianceRole",
            to_target="CfoApprovalTerminal",
            assignee_actor_id=target,
            operation=old.operation or "财务总监终审",
            summary=f"【第{old.reassignment_count + 1}次改派】{old.summary}",
            payload={**(old.payload if isinstance(old.payload, dict) else {}), "改派原因": reason.strip(), "原工单号": old.item_id},
        )
        tx.add(new_wi)
        return {
            "已取消原工单号": old.item_id,
            "新派发工单号": new_wi.item_id,
            "改派后财务总监": _actor_zh(target),
            "累计改派次数": new_wi.reassignment_count,
        }

    @op(readonly=False, roles=("FiComplianceRole", "admin"))
    def apply_approval_receipt(
        self,
        tx: TxContext,
        *,
        item_id: Annotated[Ref[FiApprovalWorkItem], field(description="已办结的财务总监审批工单")],
    ) -> dict[str, Any]:
        """核销外部财务总监审批回执：复核职责分离与回避声明后解锁调账过账或激活折旧估计变更。"""
        wi = tx.require(FiApprovalWorkItem, item_id)
        if wi.status not in ("COMPLETED", "REJECTED"):
            raise InvariantError("审批工单尚未办结，禁止核销回执", code="APPROVAL_NOT_COMPLETED")
        res = wi.result_payload if isinstance(wi.result_payload, dict) else {}
        actor_used = (wi.claimed_by or wi.assignee_actor_id or "").strip()
        comment = str(res.get("comment") or wi.resolution or "").strip()
        decision = "REJECTED" if wi.status == "REJECTED" else str(res.get("decision") or "APPROVED").upper()
        recusal_ok = bool(res.get("recusal_confirmed", True))

        if actor_used in (wi.maker_actor, wi.reviewer_actor) or not recusal_ok:
            wi.decision = "REJECTED"
            wi.decision_comment = "审批人命中职责分离冲突或未确认利益回避声明，已自动拦截驳回"
            if wi.approval_kind in ("MANUAL_ADJUSTMENT", "ASSET_IMPAIRMENT"):
                adj = tx.get(FiManualAdjustment, wi.ref_doc_id)
                if adj is not None and adj.status == "REVIEWED_PENDING_CFO":
                    adj.status = "REJECTED"
                    adj.decision_note = wi.decision_comment
            alert = FiComplianceAlertWorkItem(
                item_id=tx.generate_id(FiComplianceAlertWorkItem),
                company_code=wi.company_code,
                company_label=f"公司 {wi.company_code}",
                alert_title=f"{wi.ref_doc_id} 终审职责分离拦截",
                alert_type="SOD_CONFLICT",
                ref_doc_id=wi.ref_doc_id,
                detail_note=wi.decision_comment,
                from_role=tx.actor.role,
                reply_role="FiComplianceRole",
                to_target="ExternalAuditTerminal",
                assignee_actor_id="organ:auditor_sun",
                operation="外审合规预警阅知",
                summary=f"【终审职责分离拦截】{wi.ref_doc_id} · 审批回执已作废驳回",
                payload={"工单号": wi.item_id, "关联单号": wi.ref_doc_id, "拦截原因": wi.decision_comment},
            )
            tx.add(alert)
            return {
                "审批工单号": wi.item_id,
                "审批结论": _APPROVAL_DECISION_LABELS.get(wi.decision, wi.decision),
                "关联业务单号": wi.ref_doc_id,
                "关联内审预警工单号": alert.item_id,
            }

        _assert_no_sensitive_leak(comment, "财务总监审批意见")

        if decision == "APPROVED":
            wi.decision = "APPROVED"
            wi.decision_comment = comment or "财务总监已批准通过"
            if wi.approval_kind in ("MANUAL_ADJUSTMENT", "ASSET_IMPAIRMENT"):
                adj = tx.require(FiManualAdjustment, wi.ref_doc_id)
                if adj.status == "REVIEWED_PENDING_CFO":
                    prd = tx.require(FiPeriodControl, adj.period_id)
                    if prd.status != "OPEN":
                        adj.status = "VOIDED"
                        adj.decision_note = "审批完成时目标会计期间已非开放状态，单据自动作废，请在下期重建审批"
                    else:
                        adj.cfo_approved = True
                        adj.cfo_approver_actor = actor_used
                        adj.status = "APPROVED"
                        adj.decision_note = f"财务总监 {_actor_zh(actor_used)} 终审通过：{wi.decision_comment}"
            elif wi.approval_kind == "DEPRECIATION_ESTIMATE_CHANGE":
                fa = tx.require(FaAssetCard, wi.ref_doc_id)
                pl = wi.payload if isinstance(wi.payload, dict) else {}
                new_life = _q2(Decimal(str(pl.get("拟变更折旧年限（年）", fa.useful_life_years))))
                new_res_rate = Decimal(str(pl.get("拟变更残值率", fa.residual_rate)))
                new_filing = str(pl.get("加速折旧税收备案号", fa.accelerated_tax_filing_ref))
                new_res_val = _q2(fa.original_cost * new_res_rate)
                if fa.status == "IN_USE" and not fa.physical_scrapped and _q2(fa.accumulated_depreciation + fa.impairment_reserve) <= _q2(fa.original_cost - new_res_val):
                    fa.useful_life_years = new_life
                    fa.residual_rate = new_res_rate
                    fa.residual_value = new_res_val
                    fa.accelerated_tax_filing_ref = new_filing
        else:
            wi.decision = "REJECTED"
            wi.decision_comment = comment or "财务总监已驳回"
            if wi.approval_kind in ("MANUAL_ADJUSTMENT", "ASSET_IMPAIRMENT"):
                adj = tx.get(FiManualAdjustment, wi.ref_doc_id)
                if adj is not None and adj.status == "REVIEWED_PENDING_CFO":
                    adj.status = "REJECTED"
                    adj.decision_note = f"财务总监驳回：{wi.decision_comment}"

        return {
            "审批工单号": wi.item_id,
            "审批结论": _APPROVAL_DECISION_LABELS.get(wi.decision, wi.decision),
            "关联业务单号": wi.ref_doc_id,
        }

    @op(readonly=False, roles=("FiGlAccountantRole", "admin"))
    def post_manual_adjustment(
        self,
        tx: TxContext,
        *,
        adjustment_id: Annotated[Ref[FiManualAdjustment], field(description="已完成全部审批闭环的手工调账单")],
        posting_date: Annotated[str, field(default="", description="记账日期（YYYY-MM-DD）")] = "",
    ) -> dict[str, Any]:
        """过账已审批手工调账：严禁部分审批抢跑过账，生成不可变凭证并同步资产减值台账。"""
        adj = tx.require(FiManualAdjustment, adjustment_id)
        if adj.status == "REVIEWED_PENDING_CFO":
            raise InvariantError(
                "该大额手工调账仅完成一级复核、外部财务总监二级审批尚未闭环，严禁部分放行过账",
                code="PARTIAL_APPROVAL_CANNOT_POST",
            )
        if adj.status == "BLOCKED_SOD":
            raise InvariantError("该调账单因拆单规避或利益冲突已冻结，未经合规复核与总监终审禁止过账", code="ADJUSTMENT_BLOCKED_SOD")
        if adj.status != "APPROVED":
            raise InvariantError("仅全部审批闭环通过的手工调账单允许过账", code="ADJUSTMENT_NOT_APPROVED")

        period = _require_open_period(tx, adj.period_id)
        pdate = _resolve_posting_date(tx, period, posting_date)
        deb_acc = tx.require(FiAccount, adj.debit_account_id)
        cred_acc = tx.require(FiAccount, adj.credit_account_id)
        cc = tx.require(CoCostCenter, adj.cost_center_id) if adj.cost_center_id else None
        vkind = "FA_IMPAIRMENT" if adj.adjustment_type == "ASSET_IMPAIRMENT" else "MANUAL_ADJUSTMENT"

        entry = _post_balanced_journal(
            tx,
            period=period,
            posting_date=pdate,
            voucher_kind=vkind,
            summary=adj.summary,
            source_doc_ref=adj.attachment_anchor,
            lines_spec=[
                {"account": deb_acc, "cost_center": cc, "debit": adj.amount, "credit": _ZERO, "memo": adj.summary},
                {"account": cred_acc, "cost_center": None, "debit": _ZERO, "credit": adj.amount, "memo": adj.summary},
            ],
            maker_actor=adj.maker_actor,
            reviewer_actor=adj.reviewer_actor,
            approver_actor=adj.cfo_approver_actor or adj.reviewer_actor,
            ifrs_adjustment_note=adj.ifrs_parallel_note,
        )
        adj.posted_entry_id = entry.id
        adj.status = "POSTED"

        if adj.adjustment_type == "ASSET_IMPAIRMENT" and adj.asset_id:
            fa = tx.require(FaAssetCard, adj.asset_id)
            fa.impairment_reserve = _q2(fa.impairment_reserve + adj.amount)
            fa.net_book_value = _q2(fa.original_cost - fa.accumulated_depreciation - fa.impairment_reserve)
            tx.emit_service_call(
                AssetPhysicalRegistryApi,
                "record_depreciation_or_impairment",
                params={
                    "run_id": entry.id,
                    "asset_id": fa.id,
                    "company_code": fa.company_code,
                    "fiscal_period": period.period_key,
                    "kind": "IMPAIRMENT",
                    "amount": adj.amount,
                    "idem_key": f"fa-imp-{entry.id}",
                },
                idempotency_key=f"fa-imp-{entry.id}",
                dead_letter_role="FiComplianceRole",
            )

        return {
            "手工调账单号": adj.id,
            "已生成凭证编号": entry.id,
            "调账单状态": _state_zh(FiManualAdjustment, adj.status),
            "双准则映射覆盖": "是" if entry.cas_ifrs_dual_track else "否",
        }

    @op(readonly=False, roles=("FiReviewerRole", "FiComplianceRole", "admin"))
    def reject_manual_adjustment(
        self,
        tx: TxContext,
        *,
        adjustment_id: Annotated[Ref[FiManualAdjustment], field(description="待驳回的手工调账单")],
        reason: Annotated[str, field(description="驳回理由")],
    ) -> dict[str, Any]:
        """驳回不合规手工调账单并同步取消关联未办结审批工单。"""
        adj = tx.require(FiManualAdjustment, adjustment_id)
        if adj.status not in ("SUBMITTED", "BLOCKED_SOD", "REVIEWED_PENDING_CFO"):
            raise InvariantError("该调账单当前状态不可驳回", code="REJECT_STATE_INVALID")
        if not reason.strip():
            raise InvariantError("驳回调账单必须填写理由", code="REASON_REQUIRED")
        _assert_no_sensitive_leak(reason, "驳回理由")
        adj.status = "REJECTED"
        adj.decision_note = reason.strip()
        for wi in tx.query(FiApprovalWorkItem, ref_doc_id=adj.id):
            if wi.status in ("OPEN", "IN_PROGRESS"):
                wi.status = "CANCELLED"
                wi.resolution = f"调账单已驳回：{reason.strip()}"
        return {"手工调账单号": adj.id, "调账单状态": _state_zh(FiManualAdjustment, adj.status)}

    @op(readonly=False, roles=("FiReviewerRole", "FiComplianceRole", "admin"))
    def void_manual_adjustment(
        self,
        tx: TxContext,
        *,
        adjustment_id: Annotated[Ref[FiManualAdjustment], field(description="待作废的未过账手工调账单")],
        reason: Annotated[str, field(default="跨关账窗口未闭环作废，待下期重建", description="作废原因")] = "跨关账窗口未闭环作废，待下期重建",
    ) -> dict[str, Any]:
        """作废未过账手工调账单并取消未决审批待办。"""
        adj = tx.require(FiManualAdjustment, adjustment_id)
        if adj.status in ("POSTED", "REJECTED", "VOIDED"):
            raise InvariantError("已过账、已驳回或已作废的调账单不可重复作废", code="VOID_STATE_INVALID")
        _assert_no_sensitive_leak(reason, "作废原因")
        adj.status = "VOIDED"
        adj.decision_note = reason.strip()
        for wi in tx.query(FiApprovalWorkItem, ref_doc_id=adj.id):
            if wi.status in ("OPEN", "IN_PROGRESS"):
                wi.status = "CANCELLED"
                wi.resolution = f"调账单已作废：{reason.strip()}"
        return {"手工调账单号": adj.id, "调账单状态": _state_zh(FiManualAdjustment, adj.status)}

    # ---- 8.4 往来未清项挂账与银行唯一回单清账 ----
    @op(readonly=False, roles=("FiCashierRole", "admin"))
    def create_open_item(
        self,
        tx: TxContext,
        *,
        period_id: Annotated[Ref[FiPeriodControl], field(description="挂账会计期间")],
        item_type: Annotated[
            str,
            field(
                default="AR",
                choices=("AR", "AP"),
                choice_labels={"AR": "应收账款未清项", "AP": "应付账款未清项"},
                description="往来类别",
            ),
        ] = "AR",
        counterparty_name: Annotated[str, field(description="往来客户或供应商名称")],
        control_account_id: Annotated[Ref.where(FiAccount, status="ACTIVE"), field(description="往来统驭科目（应收/应付）")],
        offset_account_id: Annotated[Ref.where(FiAccount, status="ACTIVE"), field(description="对方收入或费用科目")],
        amount: Annotated[Decimal, field(description="原未清金额（元）")],
        source_doc_ref: Annotated[str, field(description="商业发票或结算单锚点号")],
        summary: Annotated[str, field(description="挂账凭证摘要")],
        posting_date: Annotated[str, field(default="", description="记账日期（YYYY-MM-DD）")] = "",
        cost_center_id: Annotated[Ref.where(CoCostCenter, status="ACTIVE") | None, field(default=None, description="归属成本中心（费用科目时填写）")] = None,
    ) -> dict[str, Any]:
        """登记往来未清项挂账：同步生成平衡挂账凭证并建立余额守恒台账。"""
        period = _require_open_period(tx, period_id)
        pdate = _resolve_posting_date(tx, period, posting_date)
        if not counterparty_name.strip() or not source_doc_ref.strip() or not summary.strip():
            raise InvariantError("往来对象、商业凭证锚点与摘要均为必填项", code="OPEN_ITEM_INPUT_REQUIRED")
        _assert_no_sensitive_leak(summary, "挂账摘要")
        _assert_no_sensitive_leak(counterparty_name, "往来单位名称")
        _assert_no_sensitive_leak(source_doc_ref, "商业凭证锚点")
        amt = _q2(amount)
        if amt <= _ZERO:
            raise InvariantError("未清金额必须大于零", code="AMOUNT_INVALID")
        ctrl_acc = tx.require(FiAccount, control_account_id)
        off_acc = tx.require(FiAccount, offset_account_id)
        cc = tx.require(CoCostCenter, cost_center_id) if cost_center_id else None
        if ctrl_acc.id == off_acc.id:
            raise InvariantError("统驭科目与对方科目不得相同", code="SAME_DEBIT_CREDIT_ACCOUNT")

        lines = (
            [
                {"account": ctrl_acc, "cost_center": None, "debit": amt, "credit": _ZERO, "memo": summary},
                {"account": off_acc, "cost_center": cc, "debit": _ZERO, "credit": amt, "memo": summary},
            ]
            if item_type == "AR"
            else [
                {"account": off_acc, "cost_center": cc, "debit": amt, "credit": _ZERO, "memo": summary},
                {"account": ctrl_acc, "cost_center": None, "debit": _ZERO, "credit": amt, "memo": summary},
            ]
        )
        entry = _post_balanced_journal(
            tx,
            period=period,
            posting_date=pdate,
            voucher_kind="STANDARD",
            summary=summary,
            source_doc_ref=source_doc_ref,
            lines_spec=lines,
            maker_actor=tx.actor.actor_id,
        )
        ssc_org = str(tx.actor.rls_tags.get("ssc_group") or period.ssc_group or DEFAULT_SSC_GROUP)
        oi = FiOpenItem(
            id=tx.generate_id(FiOpenItem),
            ssc_group=ssc_org,
            company_code=period.company_code,
            item_type=item_type,
            counterparty_name=counterparty_name.strip(),
            control_account_id=ctrl_acc.id,
            source_entry_id=entry.id,
            original_amount=amt,
            cleared_amount=_ZERO,
            remaining_amount=amt,
            status="OPEN",
        )
        tx.add(oi)
        return {
            "未清项编号": oi.id,
            "挂账来源凭证编号": entry.id,
            "剩余未清余额（元）": str(oi.remaining_amount),
        }

    @op(readonly=False, roles=("FiCashierRole", "admin"))
    def clear_open_item_with_bank_receipt(
        self,
        tx: TxContext,
        *,
        period_id: Annotated[Ref[FiPeriodControl], field(description="清账会计期间")],
        open_item_id: Annotated[Ref[FiOpenItem], field(description="待核销的往来未清项")],
        bank_account_id: Annotated[Ref.where(FiAccount, status="ACTIVE"), field(description="银行存款科目")],
        bank_receipt_no: Annotated[str, field(description="唯一银行回单号（不可重复引用）")],
        clearing_amount: Annotated[Decimal, field(description="本次核销金额（元，不得超过未清余额）")],
        bank_receipt_amount: Annotated[Decimal | None, field(default=None, description="银行回单实收付金额（元，选填；用于校验核销尾差不超过政策容差）")] = None,
        counterparty_bank_last4: Annotated[str, field(default="8831", description="对方银行账号后 4 位（严禁填完整卡号）")] = "8831",
        posting_date: Annotated[str, field(default="", description="清账记账日期（YYYY-MM-DD）")] = "",
        memo: Annotated[str, field(default="", description="清账补充说明（跨期回单可标注原所属期间）")] = "",
    ) -> dict[str, Any]:
        """凭唯一银行回单核销往来未清项：严防回单重复引用、超额核销与已关账期间倒签。"""
        period = _require_open_period(tx, period_id)
        pdate = _resolve_posting_date(tx, period, posting_date)
        receipt = bank_receipt_no.strip()
        if not receipt:
            raise InvariantError("清账必须填写银行回单号，严禁无回单锚点直接清账", code="BANK_RECEIPT_REQUIRED")
        masked_bank = _mask_bank_last4(counterparty_bank_last4)
        _assert_no_sensitive_leak(memo, "清账说明")
        _assert_no_sensitive_leak(receipt, "银行回单号")

        if any(d.status == "CLEARED" for d in tx.query(FiClearingDoc, bank_receipt_no=receipt)):
            raise InvariantError(
                f"银行回单号 {receipt} 已被生效清账凭证占用，严禁重复引用同一银行回单",
                code="DUPLICATE_BANK_RECEIPT",
            )

        oi = tx.require(FiOpenItem, open_item_id)
        if oi.company_code != period.company_code:
            raise InvariantError("未清项与清账期间所属公司代码不一致", code="COMPANY_CODE_MISMATCH")
        if oi.status in ("CLEARED", "CLOSED") or oi.remaining_amount <= _ZERO:
            raise InvariantError(f"未清项 {oi.id} 已全部清账，剩余可核销余额为 0.00，禁止重复核销", code="OPEN_ITEM_ALREADY_CLEARED")

        amt = _q2(clearing_amount)
        if amt <= _ZERO:
            raise InvariantError("核销金额必须大于零", code="CLEARING_AMOUNT_INVALID")
        policy = tx.require(FiPolicy, period.policy_id)
        if bank_receipt_amount is not None:
            rcpt_amt = _q2(bank_receipt_amount)
            if rcpt_amt <= _ZERO:
                raise InvariantError("银行回单实收付金额必须大于零", code="RECEIPT_AMOUNT_INVALID")
            if abs(amt - rcpt_amt) > policy.clearing_tolerance_amount:
                raise InvariantError(
                    f"核销金额 {amt:.2f} 与银行回单金额 {rcpt_amt:.2f} 差额超过政策核销容差 {policy.clearing_tolerance_amount:.2f} 元，禁止清账",
                    code="CLEARING_TOLERANCE_EXCEEDED",
                )
        if amt > oi.remaining_amount:
            raise InvariantError(
                f"本次核销金额 {amt:.2f} 超出未清项 {oi.id} 剩余可核销余额 {oi.remaining_amount:.2f}，严禁超额核销",
                code="OVER_CLEARING_FORBIDDEN",
            )

        bank_acc = tx.require(FiAccount, bank_account_id)
        ctrl_acc = tx.require(FiAccount, oi.control_account_id)
        sum_text = f"银行回单 {receipt} 核销「{oi.counterparty_name}」{oi.id}" + (f"（{memo.strip()}）" if memo.strip() else "")
        lines = (
            [
                {"account": bank_acc, "cost_center": None, "debit": amt, "credit": _ZERO, "memo": sum_text},
                {"account": ctrl_acc, "cost_center": None, "debit": _ZERO, "credit": amt, "memo": sum_text},
            ]
            if oi.item_type == "AR"
            else [
                {"account": ctrl_acc, "cost_center": None, "debit": amt, "credit": _ZERO, "memo": sum_text},
                {"account": bank_acc, "cost_center": None, "debit": _ZERO, "credit": amt, "memo": sum_text},
            ]
        )
        entry = _post_balanced_journal(
            tx,
            period=period,
            posting_date=pdate,
            voucher_kind="CLEARING",
            summary=sum_text,
            source_doc_ref=receipt,
            lines_spec=lines,
            maker_actor=tx.actor.actor_id,
        )

        oi.cleared_amount = _q2(oi.cleared_amount + amt)
        oi.remaining_amount = _q2(oi.original_amount - oi.cleared_amount)
        oi.status = "CLEARED" if oi.remaining_amount == _ZERO else "PARTIALLY_CLEARED"

        ssc_org = str(tx.actor.rls_tags.get("ssc_group") or period.ssc_group or DEFAULT_SSC_GROUP)
        clr = FiClearingDoc(
            id=tx.generate_id(FiClearingDoc),
            ssc_group=ssc_org,
            company_code=period.company_code,
            period_id=period.id,
            open_item_id=oi.id,
            bank_account_id=bank_acc.id,
            bank_receipt_no=receipt,
            counterparty_bank_masked=masked_bank,
            clearing_amount=amt,
            journal_entry_id=entry.id,
            status="CLEARED",
        )
        tx.add(clr)

        tx.emit_service_call(
            BankClearingApi,
            "record_clearing",
            params={
                "clearing_id": clr.id,
                "bank_receipt_no": receipt,
                "open_item_id": oi.id,
                "company_code": period.company_code,
                "amount": amt,
                "direction": oi.item_type,
                "idem_key": f"clr-{clr.id}",
            },
            idempotency_key=f"clr-{clr.id}",
            dead_letter_role="FiComplianceRole",
        )

        return {
            "清账单号": clr.id,
            "已生成清账凭证编号": entry.id,
            "未清项当前状态": _state_zh(FiOpenItem, oi.status),
            "剩余未清余额（元）": str(oi.remaining_amount),
        }

    # ---- 8.5 固定资产购置、折旧、估计变更审批与报废清理 ----
    @op(readonly=False, roles=("FiGlAccountantRole", "admin"))
    def acquire_fixed_asset(
        self,
        tx: TxContext,
        *,
        period_id: Annotated[Ref[FiPeriodControl], field(description="购置入账会计期间")],
        asset_name: Annotated[str, field(description="固定资产名称")],
        asset_category: Annotated[
            str,
            field(
                default="ELECTRONIC",
                choices=("BUILDING", "MACHINERY", "FURNITURE", "VEHICLE", "ELECTRONIC"),
                choice_labels={
                    "BUILDING": "房屋建筑物（法定最低20年）",
                    "MACHINERY": "机器设备（法定最低10年）",
                    "FURNITURE": "器具家具（法定最低5年）",
                    "VEHICLE": "运输工具（法定最低4年）",
                    "ELECTRONIC": "电子设备（法定最低3年）",
                },
                description="资产法定类别",
            ),
        ] = "ELECTRONIC",
        asset_account_id: Annotated[Ref.where(FiAccount, status="ACTIVE"), field(description="固定资产原值科目")],
        accum_depr_account_id: Annotated[Ref.where(FiAccount, status="ACTIVE"), field(description="累计折旧与减值准备科目")],
        expense_account_id: Annotated[Ref.where(FiAccount, status="ACTIVE"), field(description="折旧与减值费用科目")],
        offset_account_id: Annotated[Ref.where(FiAccount, status="ACTIVE"), field(description="购置贷方科目（银行或应付）")],
        cost_center_id: Annotated[Ref.where(CoCostCenter, status="ACTIVE"), field(description="使用部门成本中心")],
        original_cost: Annotated[Decimal, field(description="资产原值（元）")],
        residual_rate: Annotated[Decimal, field(default=Decimal("0.05"), description="预计净残值率（如 0.05 表示 5%）")] = Decimal("0.05"),
        useful_life_years: Annotated[Decimal, field(default=Decimal("3.00"), description="折旧年限（年，须不低于法定最低年限）")] = Decimal("3.00"),
        source_doc_ref: Annotated[str, field(description="验收单或采购发票查验锚点")],
        posting_date: Annotated[str, field(default="", description="记账日期（YYYY-MM-DD）")] = "",
    ) -> dict[str, Any]:
        """固定资产购置建卡入账：校验法定最低折旧年限下限并同步总账与实物台账。"""
        period = _require_open_period(tx, period_id)
        pdate = _resolve_posting_date(tx, period, posting_date)
        if not asset_name.strip() or not source_doc_ref.strip():
            raise InvariantError("资产名称与购置商业凭证锚点均为必填项", code="ASSET_INPUT_REQUIRED")
        _assert_no_sensitive_leak(asset_name, "固定资产名称")
        _assert_no_sensitive_leak(source_doc_ref, "购置商业凭证锚点")
        policy = tx.require(FiPolicy, period.policy_id)
        min_floor = _policy_min_life_for_category(policy, asset_category)
        life = _q2(useful_life_years)
        if life < Decimal(str(min_floor)):
            cat_zh = _ASSET_CATEGORY_LABELS.get(asset_category, asset_category)
            raise InvariantError(
                f"资产类别「{cat_zh}」折旧年限 {life} 年低于法定最低 {min_floor} 年红线，禁止建卡；如需加速折旧请按法定备案程序提交变更审批",
                code="DEPR_LIFE_BELOW_STATUTORY_FLOOR",
            )
        cost = _q2(original_cost)
        if cost <= _ZERO or residual_rate < _ZERO or residual_rate >= Decimal("1.00"):
            raise InvariantError("资产原值必须大于零且残值率须在 0 与 1 之间", code="ASSET_COST_INVALID")
        res_val = _q2(cost * residual_rate)

        asset_acc = tx.require(FiAccount, asset_account_id)
        depr_acc = tx.require(FiAccount, accum_depr_account_id)
        exp_acc = tx.require(FiAccount, expense_account_id)
        off_acc = tx.require(FiAccount, offset_account_id)
        cc = tx.require(CoCostCenter, cost_center_id)
        for acc in (asset_acc, depr_acc, exp_acc, off_acc):
            if acc.company_code != period.company_code or acc.status != "ACTIVE":
                raise InvariantError(f"科目 {acc.account_code} 状态无效或公司代码不匹配", code="ACCOUNT_INVALID")
        if cc.company_code != period.company_code or cc.status != "ACTIVE":
            raise InvariantError("成本中心状态无效或公司代码不匹配", code="COST_CENTER_INVALID")

        entry = _post_balanced_journal(
            tx,
            period=period,
            posting_date=pdate,
            voucher_kind="FA_ACQUISITION",
            summary=f"固定资产购置入账：{asset_name.strip()}",
            source_doc_ref=source_doc_ref,
            lines_spec=[
                {"account": asset_acc, "cost_center": None, "debit": cost, "credit": _ZERO, "memo": f"购置 {asset_name.strip()}"},
                {"account": off_acc, "cost_center": None, "debit": _ZERO, "credit": cost, "memo": f"购置 {asset_name.strip()}"},
            ],
            maker_actor=tx.actor.actor_id,
        )
        ssc_org = str(tx.actor.rls_tags.get("ssc_group") or period.ssc_group or DEFAULT_SSC_GROUP)
        fa = FaAssetCard(
            id=tx.generate_id(FaAssetCard),
            ssc_group=ssc_org,
            company_code=period.company_code,
            asset_name=asset_name.strip(),
            asset_category=asset_category,
            asset_account_id=asset_acc.id,
            accum_depr_account_id=depr_acc.id,
            expense_account_id=exp_acc.id,
            cost_center_id=cc.id,
            original_cost=cost,
            residual_rate=residual_rate,
            residual_value=res_val,
            useful_life_years=life,
            accumulated_depreciation=_ZERO,
            impairment_reserve=_ZERO,
            net_book_value=cost,
            physical_scrapped=False,
            status="IN_USE",
        )
        tx.add(fa)

        tx.emit_service_call(
            AssetPhysicalRegistryApi,
            "register_asset_card",
            params={
                "asset_id": fa.id,
                "company_code": fa.company_code,
                "asset_category": fa.asset_category,
                "original_cost": fa.original_cost,
                "residual_value": fa.residual_value,
                "idem_key": f"fa-reg-{fa.id}",
            },
            idempotency_key=f"fa-reg-{fa.id}",
            dead_letter_role="FiComplianceRole",
        )
        return {
            "固定资产卡片号": fa.id,
            "购置入账凭证编号": entry.id,
            "当前账面净值（元）": str(fa.net_book_value),
        }

    @op(readonly=False, roles=("FiGlAccountantRole", "admin"))
    def run_asset_depreciation(
        self,
        tx: TxContext,
        *,
        period_id: Annotated[Ref[FiPeriodControl], field(description="计提折旧会计期间")],
        asset_id: Annotated[Ref[FaAssetCard], field(description="待计提折旧的固定资产卡片")],
        depreciation_amount: Annotated[Decimal, field(description="本期计提折旧额（元，不得超过剩余可折旧余额）")],
        posting_date: Annotated[str, field(default="", description="记账日期（YYYY-MM-DD）")] = "",
    ) -> dict[str, Any]:
        """执行固定资产月度折旧计提：严守原值减残值守恒上限，实物已报废资产强制停提。"""
        period = _require_open_period(tx, period_id)
        pdate = _resolve_posting_date(tx, period, posting_date)
        fa = tx.require(FaAssetCard, asset_id)
        if fa.company_code != period.company_code:
            raise InvariantError("固定资产卡片与会计期间所属公司代码不一致", code="COMPANY_CODE_MISMATCH")
        if fa.physical_scrapped or fa.status != "IN_USE":
            raise InvariantError(
                f"固定资产 {fa.id}（{fa.asset_name}）实物已报废或已清理，严禁继续计提折旧，请先凭实物处置证明办理报废清理",
                code="ASSET_SCRAPPED_STOP_DEPRECIATION",
            )
        amt = _q2(depreciation_amount)
        if amt <= _ZERO:
            raise InvariantError("折旧金额必须大于零", code="DEPR_AMOUNT_INVALID")
        rem_cap = _q2(fa.original_cost - fa.residual_value - fa.accumulated_depreciation - fa.impairment_reserve)
        if rem_cap <= _ZERO or amt > rem_cap:
            raise InvariantError(
                f"本期折旧额 {amt:.2f} 超过该资产剩余可折旧上限 {rem_cap:.2f}（原值减残值守恒红线），已整体拒绝",
                code="DEPR_EXCEEDS_DEPRECIABLE_BASE",
            )

        exp_acc = tx.require(FiAccount, fa.expense_account_id)
        depr_acc = tx.require(FiAccount, fa.accum_depr_account_id)
        cc = tx.require(CoCostCenter, fa.cost_center_id)
        entry = _post_balanced_journal(
            tx,
            period=period,
            posting_date=pdate,
            voucher_kind="FA_DEPRECIATION",
            summary=f"固定资产月度折旧计提：{fa.id} {fa.asset_name}（{period.period_key}）",
            source_doc_ref=f"DEPR-{fa.id}-{period.period_key}",
            lines_spec=[
                {"account": exp_acc, "cost_center": cc, "debit": amt, "credit": _ZERO, "memo": f"{fa.asset_name} 折旧费用"},
                {"account": depr_acc, "cost_center": None, "debit": _ZERO, "credit": amt, "memo": f"{fa.asset_name} 累计折旧"},
            ],
            maker_actor=tx.actor.actor_id,
        )
        fa.accumulated_depreciation = _q2(fa.accumulated_depreciation + amt)
        fa.net_book_value = _q2(fa.original_cost - fa.accumulated_depreciation - fa.impairment_reserve)

        tx.emit_service_call(
            AssetPhysicalRegistryApi,
            "record_depreciation_or_impairment",
            params={
                "run_id": entry.id,
                "asset_id": fa.id,
                "company_code": fa.company_code,
                "fiscal_period": period.period_key,
                "kind": "DEPRECIATION",
                "amount": amt,
                "idem_key": f"fa-depr-{entry.id}",
            },
            idempotency_key=f"fa-depr-{entry.id}",
            dead_letter_role="FiComplianceRole",
        )
        return {
            "固定资产卡片号": fa.id,
            "折旧凭证编号": entry.id,
            "累计已提折旧（元）": str(fa.accumulated_depreciation),
            "当前账面净值（元）": str(fa.net_book_value),
        }

    @op(readonly=False, roles=("FiGlAccountantRole", "admin"))
    def request_depreciation_estimate_change(
        self,
        tx: TxContext,
        *,
        asset_id: Annotated[Ref.where(FaAssetCard, status="IN_USE"), field(description="拟变更折旧估计的固定资产卡片")],
        policy_id: Annotated[Ref.where(FiPolicy, status="ACTIVE"), field(description="适用财务内控政策")],
        new_useful_life_years: Annotated[Decimal, field(description="拟变更折旧年限（年）")],
        new_residual_rate: Annotated[Decimal, field(description="拟变更预计净残值率")],
        reason: Annotated[str, field(description="会计估计变更依据说明")],
        accelerated_tax_filing_ref: Annotated[str, field(default="", description="加速折旧税收备案号（低于法定最低年限时必填）")] = "",
        cfo_assignee_actor_id: Annotated[
            str,
            field(
                default="organ:cfo_he",
                choice_labels=_CFO_CHOICE_LABELS,
                description="定向终审外部财务总监",
            ),
        ] = "organ:cfo_he",
    ) -> dict[str, Any]:
        """申请固定资产折旧会计估计变更：低于法定年限须附税收备案号并经外部财务总监审批，严禁就地改写卡片。"""
        fa = tx.require(FaAssetCard, asset_id)
        if fa.status != "IN_USE" or fa.physical_scrapped:
            raise InvariantError("实物已报废或已清理资产不得变更折旧估计", code="ASSET_NOT_IN_USE")
        pol = tx.require(FiPolicy, policy_id)
        if pol.status != "ACTIVE" or pol.company_code != fa.company_code:
            raise InvariantError("所选财务政策未生效或公司代码不匹配", code="POLICY_COMPANY_MISMATCH")
        life = _q2(new_useful_life_years)
        if life <= _ZERO or new_residual_rate < _ZERO or new_residual_rate >= Decimal("1.00"):
            raise InvariantError("拟变更折旧年限与残值率参数无效", code="ESTIMATE_PARAMS_INVALID")
        min_floor = _policy_min_life_for_category(pol, fa.asset_category)
        filing = accelerated_tax_filing_ref.strip()
        if life < Decimal(str(min_floor)) and not filing:
            raise InvariantError(
                f"拟变更折旧年限 {life} 年低于法定最低 {min_floor} 年且缺少加速折旧税收备案号，严禁以内部管理口径缩短年限",
                code="ACCELERATED_DEPR_FILING_REQUIRED",
            )
        new_res_val = _q2(fa.original_cost * new_residual_rate)
        if _q2(fa.accumulated_depreciation + fa.impairment_reserve) > _q2(fa.original_cost - new_res_val):
            raise InvariantError("拟变更残值率导致已提折旧与减值之和超过新可折旧基数，拒绝申请", code="DEPR_EXCEEDS_DEPRECIABLE_BASE")
        cfo_target = cfo_assignee_actor_id.strip()
        if not cfo_target or cfo_target == tx.actor.actor_id:
            raise InvariantError("外部审批财务总监必须指定且不得为申请人本人", code="SOD_SELF_APPROVAL_FORBIDDEN")
        if not reason.strip():
            raise InvariantError("会计估计变更必须填写充分依据", code="REASON_REQUIRED")
        _assert_no_sensitive_leak(reason, "会计估计变更依据")

        wi = FiApprovalWorkItem(
            item_id=tx.generate_id(FiApprovalWorkItem),
            company_code=fa.company_code,
            company_label=f"公司 {fa.company_code}",
            approval_title=f"{fa.id} 折旧估计变更审批",
            approval_kind="DEPRECIATION_ESTIMATE_CHANGE",
            ref_doc_id=fa.id,
            maker_actor=tx.actor.actor_id,
            reviewer_actor="",
            amount=fa.net_book_value,
            reassignment_count=0,
            from_role=tx.actor.role,
            reply_role="FiComplianceRole",
            to_target="CfoApprovalTerminal",
            assignee_actor_id=cfo_target,
            operation="财务总监终审",
            summary=f"【折旧估计变更审批】{fa.id} {_truncate_summary(fa.asset_name, 16)} · 年限拟调至 {life} 年",
            payload={
                "公司代码": fa.company_code,
                "资产卡片号": fa.id,
                "资产名称": fa.asset_name,
                "原折旧年限（年）": str(fa.useful_life_years),
                "拟变更折旧年限（年）": str(life),
                "拟变更残值率": str(new_residual_rate),
                "加速折旧税收备案号": filing or "未低于法定最低年限",
                "变更依据": reason.strip(),
            },
        )
        tx.add(wi)
        return {
            "总监审批工单号": wi.item_id,
            "固定资产卡片号": fa.id,
            "定向终审财务总监": _actor_zh(cfo_target),
        }

    @op(readonly=False, roles=("FiGlAccountantRole", "FiComplianceRole", "admin"))
    def mark_asset_physically_scrapped(
        self,
        tx: TxContext,
        *,
        asset_id: Annotated[Ref.where(FaAssetCard, status="IN_USE"), field(description="实物已报废离场的在用资产")],
        scrap_note: Annotated[str, field(description="实物台账报废离场说明")],
    ) -> dict[str, Any]:
        """登记资产实物报废离场：立即锁定停提折旧，待附处置证明办理正式报废清理。"""
        fa = tx.require(FaAssetCard, asset_id)
        if fa.status != "IN_USE":
            raise InvariantError("仅在用状态资产可标记实物报废", code="ASSET_STATE_INVALID")
        if not scrap_note.strip():
            raise InvariantError("必须填写实物报废说明", code="SCRAP_NOTE_REQUIRED")
        _assert_no_sensitive_leak(scrap_note, "实物报废说明")
        fa.physical_scrapped = True
        fa.status = "PENDING_RETIREMENT"
        return {
            "固定资产卡片号": fa.id,
            "资产卡片状态": _state_zh(FaAssetCard, fa.status),
            "已标记实物报废": True,
        }

    @op(readonly=False, roles=("FiGlAccountantRole", "admin"))
    def retire_fixed_asset(
        self,
        tx: TxContext,
        *,
        period_id: Annotated[Ref[FiPeriodControl], field(description="报废清理会计期间")],
        asset_id: Annotated[Ref[FaAssetCard], field(description="待清理报废的固定资产卡片")],
        disposal_account_id: Annotated[Ref.where(FiAccount, status="ACTIVE"), field(description="资产处置损益科目（如 6711）")],
        disposal_cert_no: Annotated[str, field(description="实物处置证明编号（必填）")],
        posting_date: Annotated[str, field(default="", description="记账日期（YYYY-MM-DD）")] = "",
    ) -> dict[str, Any]:
        """办理固定资产报废清理：强制核验实物处置证明，冲销原值与累计折旧减值并结转处置损益。"""
        period = _require_open_period(tx, period_id)
        pdate = _resolve_posting_date(tx, period, posting_date)
        fa = tx.require(FaAssetCard, asset_id)
        if fa.company_code != period.company_code:
            raise InvariantError("固定资产与清理期间公司代码不一致", code="COMPANY_CODE_MISMATCH")
        if fa.status == "RETIRED":
            raise InvariantError("该资产已完成报废清理，严禁重复清理", code="ASSET_ALREADY_RETIRED")
        cert = disposal_cert_no.strip()
        if not cert:
            raise InvariantError("固定资产报废清理必须提供实物处置证明编号", code="DISPOSAL_CERT_REQUIRED")
        _assert_no_sensitive_leak(cert, "实物处置证明编号")

        asset_acc = tx.require(FiAccount, fa.asset_account_id)
        depr_acc = tx.require(FiAccount, fa.accum_depr_account_id)
        disp_acc = tx.require(FiAccount, disposal_account_id)
        cc = tx.require(CoCostCenter, fa.cost_center_id)

        accum_total = _q2(fa.accumulated_depreciation + fa.impairment_reserve)
        nbv = _q2(fa.net_book_value)
        lines: list[dict[str, Any]] = []
        if accum_total > _ZERO:
            lines.append({"account": depr_acc, "cost_center": None, "debit": accum_total, "credit": _ZERO, "memo": f"结转 {fa.id} 累计折旧与减值"})
        if nbv > _ZERO:
            lines.append({"account": disp_acc, "cost_center": cc if disp_acc.require_cost_center else None, "debit": nbv, "credit": _ZERO, "memo": f"结转 {fa.id} 资产处置净损失"})
        lines.append({"account": asset_acc, "cost_center": None, "debit": _ZERO, "credit": fa.original_cost, "memo": f"核销 {fa.id} 固定资产原值"})

        entry = _post_balanced_journal(
            tx,
            period=period,
            posting_date=pdate,
            voucher_kind="FA_RETIREMENT",
            summary=f"固定资产报废清理：{fa.id} {fa.asset_name}（处置证明 {cert}）",
            source_doc_ref=cert,
            lines_spec=lines,
            maker_actor=tx.actor.actor_id,
        )
        fa.disposal_cert_no = cert
        fa.physical_scrapped = True
        fa.net_book_value = _ZERO
        fa.status = "RETIRED"

        tx.emit_service_call(
            AssetPhysicalRegistryApi,
            "record_asset_retirement",
            params={
                "asset_id": fa.id,
                "company_code": fa.company_code,
                "disposal_cert_no": cert,
                "net_book_value": nbv,
                "idem_key": f"fa-ret-{fa.id}",
            },
            idempotency_key=f"fa-ret-{fa.id}",
            dead_letter_role="FiComplianceRole",
        )
        return {
            "固定资产卡片号": fa.id,
            "报废清理凭证编号": entry.id,
            "结转处置净值（元）": str(nbv),
            "资产卡片状态": _state_zh(FaAssetCard, fa.status),
        }

    # ---- 8.6 会计期间冻结、不可逆月结关账与试算快照 ----
    @op(readonly=False, roles=("FiPeriodOfficerRole", "admin"))
    def freeze_period_for_audit(
        self,
        tx: TxContext,
        *,
        period_id: Annotated[Ref.where(FiPeriodControl, status="OPEN"), field(description="开放中的会计期间")],
        reason: Annotated[str, field(default="月结审计核验冻结记账窗口", description="审计冻结原因")] = "月结审计核验冻结记账窗口",
    ) -> dict[str, Any]:
        """临时审计冻结会计期间：冻结期间禁止任何通道录入或过账凭证。"""
        prd = tx.require(FiPeriodControl, period_id)
        if prd.status != "OPEN":
            raise InvariantError("仅开放记账状态的会计期间可置为审计冻结", code="PERIOD_NOT_OPEN")
        _assert_no_sensitive_leak(reason, "审计冻结原因")
        prd.status = "FROZEN_FOR_AUDIT"
        prd.period_label = f"{prd.company_code} 审计冻结"
        prd.audit_note = reason.strip()
        return {
            "期间控制编号": prd.id,
            "会计期间": prd.period_key,
            "期间状态": _state_zh(FiPeriodControl, prd.status),
        }

    @op(readonly=False, roles=("FiPeriodOfficerRole", "admin"))
    def unfreeze_period_from_audit(
        self,
        tx: TxContext,
        *,
        period_id: Annotated[Ref.where(FiPeriodControl, status="FROZEN_FOR_AUDIT"), field(description="审计冻结中的会计期间")],
        reason: Annotated[str, field(default="审计核验完成恢复开放记账", description="解冻说明")] = "审计核验完成恢复开放记账",
    ) -> dict[str, Any]:
        """解除审计冻结状态，恢复期间开放记账（已关账期间不可调用）。"""
        prd = tx.require(FiPeriodControl, period_id)
        if prd.status != "FROZEN_FOR_AUDIT":
            raise InvariantError("仅审计冻结状态的会计期间可解除冻结，已关账期间永久不可逆", code="PERIOD_NOT_FROZEN")
        _assert_no_sensitive_leak(reason, "解冻说明")
        prd.status = "OPEN"
        prd.period_label = f"{prd.company_code} 开放记账"
        prd.audit_note = reason.strip()
        return {
            "期间控制编号": prd.id,
            "会计期间": prd.period_key,
            "期间状态": _state_zh(FiPeriodControl, prd.status),
        }

    @op(readonly=False, roles=("FiPeriodOfficerRole", "admin"))
    def close_accounting_period(
        self,
        tx: TxContext,
        *,
        period_id: Annotated[Ref[FiPeriodControl], field(description="待执行不可逆月结关账的会计期间")],
        void_unfinished_adjustments: Annotated[bool, field(default=False, description="关账时自动作废未闭环调账与待办")] = False,
    ) -> dict[str, Any]:
        """执行会计期间不可逆月结关账：强制校验试算 0.00 平衡与未决审批清零，永久固化试算快照。"""
        prd = tx.require(FiPeriodControl, period_id)
        if prd.status == "CLOSED":
            raise InvariantError(f"会计期间 {prd.period_key} 已完成不可逆关账", code="PERIOD_ALREADY_CLOSED")

        pending_adjs = [
            a
            for a in tx.query(FiManualAdjustment, period_id=prd.id)
            if a.status in ("SUBMITTED", "BLOCKED_SOD", "REVIEWED_PENDING_CFO", "APPROVED")
        ]
        if pending_adjs:
            if not void_unfinished_adjustments:
                raise InvariantError(
                    f"会计期间 {prd.period_key} 尚有 {len(pending_adjs)} 笔未过账或未完成审批闭环的手工调账单，禁止带病关账；如关账窗口已到请勾选「关账时自动作废未闭环调账与待办」后重走下期流程",
                    code="UNFINISHED_ADJUSTMENTS_BLOCK_CLOSE",
                )
            for adj in pending_adjs:
                adj.status = "VOIDED"
                adj.decision_note = f"期间 {prd.period_key} 关账窗口到达时未闭环，系统自动作废，请于下期重建审批链"
                for wi in tx.query(FiApprovalWorkItem, ref_doc_id=adj.id):
                    if wi.status in ("OPEN", "IN_PROGRESS"):
                        wi.status = "CANCELLED"
                        wi.resolution = f"期间 {prd.period_key} 关账作废未决审批"

        entries = tx.query(FiJournalEntry, period_id=prd.id)
        tot_deb = _q2(sum((e.total_debit for e in entries), _ZERO))
        tot_cred = _q2(sum((e.total_credit for e in entries), _ZERO))
        if tot_deb != tot_cred:
            raise InvariantError(
                f"试算平衡不平（借方 {tot_deb:.2f} ≠ 贷方 {tot_cred:.2f}），严禁表外调平或关账",
                code="TRIAL_BALANCE_UNBALANCED",
            )

        now_utc = _as_utc(tx.now)
        closer_name = _actor_zh(tx.actor.actor_id)
        prd.status = "CLOSED"
        prd.period_label = f"{prd.company_code} 已关账·{closer_name}"
        prd.closed_by = closer_name
        prd.closed_at = now_utc

        for oi in tx.query(FiOpenItem, company_code=prd.company_code, status="CLEARED"):
            oi_clrs = [d for d in tx.query(FiClearingDoc, open_item_id=oi.id) if d.status == "CLEARED"]
            if oi_clrs and all(tx.require(FiPeriodControl, d.period_id).status == "CLOSED" for d in oi_clrs):
                oi.status = "CLOSED"

        ssc_org = str(tx.actor.rls_tags.get("ssc_group") or prd.ssc_group or DEFAULT_SSC_GROUP)
        tb = FiTrialBalance(
            id=tx.generate_id(FiTrialBalance),
            ssc_group=ssc_org,
            company_code=prd.company_code,
            period_id=prd.id,
            period_key=prd.period_key,
            snapshot_title=f"{prd.company_code} 已关账·{closer_name}",
            posted_entry_count=len(entries),
            total_debit=tot_deb,
            total_credit=tot_cred,
            balance_diff=_ZERO,
            closed_by=closer_name,
            snapshot_at=now_utc,
            locked_immutable=True,
        )
        tx.add(tb)

        tx.emit_service_call(
            VoucherArchiveApi,
            "archive_trial_balance",
            params={
                "snapshot_id": tb.id,
                "company_code": tb.company_code,
                "fiscal_period": tb.period_key,
                "total_debit": tb.total_debit,
                "total_credit": tb.total_credit,
                "entry_count": tb.posted_entry_count,
                "idem_key": f"arch-tb-{tb.id}",
            },
            idempotency_key=f"arch-tb-{tb.id}",
            dead_letter_role="FiComplianceRole",
        )
        return {
            "期间控制编号": prd.id,
            "会计期间": prd.period_key,
            "期间状态": _state_zh(FiPeriodControl, prd.status),
            "关账试算快照编号": tb.id,
            "期间已过账凭证张数": tb.posted_entry_count,
            "期间借方合计（元）": str(tb.total_debit),
            "期间贷方合计（元）": str(tb.total_credit),
            "关账操作人": closer_name,
            "自动作废未闭环调账数": len(pending_adjs),
        }

    # ---- 8.7 二道防线合规预警核销与公司账套全景看板 ----
    @op(readonly=False, roles=("FiComplianceRole", "FiReviewerRole", "FiPeriodOfficerRole", "admin"))
    def raise_compliance_alert(
        self,
        tx: TxContext,
        *,
        company_code: Annotated[str, field(default="CN10", description="公司代码")] = "CN10",
        alert_type: Annotated[
            str,
            field(
                default="SOD_CONFLICT",
                choices=(
                    "SOD_CONFLICT",
                    "SPLIT_EVASION_ALERT",
                    "CLOSED_PERIOD_BLOCK",
                    "CLEARING_VIOLATION",
                    "ASSET_COMPLIANCE_ALERT",
                ),
                choice_labels={
                    "SOD_CONFLICT": "职责分离冲突告警",
                    "SPLIT_EVASION_ALERT": "拆单规避大额阈值告警",
                    "CLOSED_PERIOD_BLOCK": "已关账期间倒签拦截",
                    "CLEARING_VIOLATION": "回单重复或超额清账告警",
                    "ASSET_COMPLIANCE_ALERT": "固定资产折旧或报废合规告警",
                },
                description="合规预警类别",
            ),
        ] = "SOD_CONFLICT",
        ref_doc_id: Annotated[str, field(description="关联业务单据或期间编号")],
        detail_note: Annotated[str, field(description="合规事件脱敏说明")],
        auditor_assignee_actor_id: Annotated[
            str,
            field(
                default="organ:auditor_sun",
                choice_labels=_AUDITOR_CHOICE_LABELS,
                description="定向推送的外部审计监督人员",
            ),
        ] = "organ:auditor_sun",
    ) -> dict[str, Any]:
        """登记并派发内审合规预警工单至外部审计监督终端。"""
        if not ref_doc_id.strip() or not detail_note.strip():
            raise InvariantError("关联单号与事件说明均为必填项", code="ALERT_INPUT_REQUIRED")
        _assert_no_sensitive_leak(detail_note, "合规预警详情")
        target = auditor_assignee_actor_id.strip() or "organ:auditor_sun"
        co_u = company_code.strip().upper() or "CN10"
        alert_zh = _ALERT_TYPE_LABELS.get(alert_type, "财务合规预警")
        wi = FiComplianceAlertWorkItem(
            item_id=tx.generate_id(FiComplianceAlertWorkItem),
            company_code=co_u,
            company_label=f"公司 {co_u}",
            alert_title=f"{ref_doc_id.strip()} {alert_zh}",
            alert_type=alert_type,
            ref_doc_id=ref_doc_id.strip(),
            detail_note=detail_note.strip(),
            from_role=tx.actor.role,
            reply_role="FiComplianceRole",
            to_target="ExternalAuditTerminal",
            assignee_actor_id=target,
            operation="外审合规预警阅知",
            summary=f"【财务合规预警】{co_u} · {ref_doc_id.strip()} · {alert_zh}",
            payload={"公司代码": co_u, "关联单号": ref_doc_id.strip(), "预警详情": detail_note.strip()},
        )
        tx.add(wi)
        return {
            "合规预警工单号": wi.item_id,
            "定向推送审计督导": _actor_zh(target),
        }

    @op(readonly=False, roles=("FiComplianceRole", "admin"))
    def acknowledge_compliance_alert(
        self,
        tx: TxContext,
        *,
        item_id: Annotated[Ref[FiComplianceAlertWorkItem], field(description="已办结的外部审计预警工单")],
    ) -> dict[str, Any]:
        """核销外部审计监督终端返回的合规预警阅知回执。"""
        wi = tx.require(FiComplianceAlertWorkItem, item_id)
        if wi.status not in ("COMPLETED", "REJECTED"):
            raise InvariantError("合规预警工单尚未办结，无法核销", code="ALERT_NOT_COMPLETED")
        res = wi.result_payload if isinstance(wi.result_payload, dict) else {}
        opinion = str(res.get("audit_opinion") or wi.resolution or "已阅知并记入合规台账").strip()
        _assert_no_sensitive_leak(opinion, "审计核销意见")
        wi.audit_closed = True
        wi.audit_opinion = opinion
        return {
            "合规预警工单号": wi.item_id,
            "审计回执已核销": True,
            "审计核销意见": wi.audit_opinion,
        }

    @op(
        readonly=True,
        roles=(
            "FiStewardRole",
            "FiGlAccountantRole",
            "FiCashierRole",
            "FiReviewerRole",
            "FiPeriodOfficerRole",
            "FiComplianceRole",
            "admin",
        ),
    )
    def inspect_company_ledger_overview(
        self,
        ctx: ReadContext,
        *,
        company_code: Annotated[str, field(default="CN10", description="待查询的公司代码")] = "CN10",
    ) -> dict[str, Any]:
        """查询公司代码账套全景看板：只读汇总期间、凭证借贷合计、未清余额与固定资产净值。"""
        co = company_code.strip().upper() or "CN10"
        periods = ctx.query(FiPeriodControl, company_code=co)
        entries = ctx.query(FiJournalEntry, company_code=co)
        adjs = ctx.query(FiManualAdjustment, company_code=co)
        open_items = ctx.query(FiOpenItem, company_code=co)
        assets = ctx.query(FaAssetCard, company_code=co)
        tbs = ctx.query(FiTrialBalance, company_code=co)

        tot_deb = _q2(sum((e.total_debit for e in entries), _ZERO))
        tot_cred = _q2(sum((e.total_credit for e in entries), _ZERO))
        open_rem = _q2(sum((oi.remaining_amount for oi in open_items), _ZERO))
        fa_nbv = _q2(sum((fa.net_book_value for fa in assets if fa.status != "RETIRED"), _ZERO))

        return {
            "公司代码": co,
            "会计期间列表": [
                {"期间": p.period_key, "状态": FiPeriodControl.__state_labels__.get(p.status, p.status)}
                for p in periods
            ],
            "已过账凭证张数": len(entries),
            "凭证借方累计（元）": f"{tot_deb:.2f}",
            "凭证贷方累计（元）": f"{tot_cred:.2f}",
            "借贷试算差额（元）": f"{_q2(tot_deb - tot_cred):.2f}",
            "待审批或冻结手工调账数": sum(
                1 for a in adjs if a.status in ("SUBMITTED", "BLOCKED_SOD", "REVIEWED_PENDING_CFO")
            ),
            "往来未清项剩余总额（元）": f"{open_rem:.2f}",
            "在用固定资产账面净值（元）": f"{fa_nbv:.2f}",
            "已固化不可变关账快照数": len(tbs),
        }


# =====================================================================
# 9. 对外公开试算平衡与外审只读查验台（public=True，零内部敏感信息泄露）
# =====================================================================
@erp_fi_co.service
class PublicTrialBalancePortal(Service):
    """对外公开试算平衡与外审只读查验台：仅展示已关账不可变试算快照与脱敏凭证汇总，无任何写权限。"""

    public: ClassVar[bool] = True

    @op(readonly=True)
    def list_closed_trial_balances(
        self,
        ctx: ReadContext,
        *,
        company_code: Annotated[str, field(default="", description="按公司代码筛选（留空查询全部已关账快照）")] = "",
    ) -> list[dict[str, Any]]:
        """查询已关账不可变试算平衡快照：未关账期间草稿数据对外不可见。"""
        co = company_code.strip().upper()
        rows = ctx.query(FiTrialBalance, company_code=co) if co else ctx.query(FiTrialBalance)
        return [
            {
                "快照编号": tb.id,
                "公司代码": tb.company_code,
                "会计期间": tb.period_key,
                "已过账凭证张数": tb.posted_entry_count,
                "借方发生合计（元）": f"{tb.total_debit:.2f}",
                "贷方发生合计（元）": f"{tb.total_credit:.2f}",
                "借贷试算差额（元）": f"{tb.balance_diff:.2f}",
                "关账固化时间": tb.snapshot_at.isoformat() if tb.snapshot_at else "",
                "只读锁定状态": "已永久只读锁定" if tb.locked_immutable else "未锁定",
            }
            for tb in rows
        ]

    @op(readonly=True)
    def query_closed_period_vouchers(
        self,
        ctx: ReadContext,
        *,
        company_code: Annotated[str, field(description="公司代码（如 CN10）")],
        period_key: Annotated[str, field(description="已关账期间标识（如 2025-01）")],
    ) -> list[dict[str, Any]]:
        """查询已关账期间脱敏凭证链：仅开放已关账期间且自动裁剪内部审计备注与敏感信息。"""
        co = company_code.strip().upper()
        pk = period_key.strip()
        prds = [p for p in ctx.query(FiPeriodControl, company_code=co, period_key=pk) if p.status == "CLOSED"]
        if not prds:
            return []
        prd = prds[0]
        entries = ctx.query(FiJournalEntry, period_id=prd.id)
        open_items = ctx.query(FiOpenItem, company_code=co)
        adjs = ctx.query(FiManualAdjustment, company_code=co)
        clearing_docs = ctx.query(FiClearingDoc, company_code=co)

        oi_type_by_id = {oi.id: oi.item_type for oi in open_items}
        clearing_kind_by_entry = {
            doc.journal_entry_id: oi_type_by_id.get(doc.open_item_id, "")
            for doc in clearing_docs
            if doc.journal_entry_id
        }
        cp_tokens = _build_counterparty_scrub_tokens(
            [oi.counterparty_name for oi in open_items] + [a.counterparty_name for a in adjs]
        )
        rcpt_tokens = sorted(
            {doc.bank_receipt_no.strip() for doc in clearing_docs if doc.bank_receipt_no and doc.bank_receipt_no.strip()},
            key=len,
            reverse=True,
        )
        return [
            {
                "凭证编号": e.id,
                "记账日期": e.posting_date,
                "凭证类别": _VOUCHER_KIND_LABELS.get(e.voucher_kind, e.voucher_kind),
                "凭证状态": FiJournalEntry.__state_labels__.get(e.status, e.status),
                "脱敏凭证摘要": _sanitize_public_voucher_summary(
                    e,
                    counterparty_tokens=cp_tokens,
                    receipt_tokens=rcpt_tokens,
                    clearing_kind_by_entry=clearing_kind_by_entry,
                ),
                "借方合计（元）": f"{e.total_debit:.2f}",
                "贷方合计（元）": f"{e.total_credit:.2f}",
                "已冲销额（元）": f"{e.reversed_amount:.2f}",
                "双准则双轨覆盖": "是" if e.cas_ifrs_dual_track else "否",
            }
            for e in entries
        ]
