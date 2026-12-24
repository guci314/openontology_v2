"""OpenOntology Standard Library — L1 Regulatory Audit & Attestation Registry Pack (``regulatory_audit``).

Extends ``party_catalog`` monotonically and implements ``AttestationRegistryProtocol``
(``proto-attestation@1.0.0``). Completes full L1 provider coverage across ALL 6 standard
horizontal protocols in ``openontology.protocols`` and powers de-godified compliance
enforcement in Virtual Society v2 (RFC-0007):
* ``EntityStandingRecord``        -- Public market standing (``good_standing | under_audit | sanctioned | revoked``)
* ``PenaltyAssessmentLedger``     -- Cumulative audit detection, fine assessment & recovery ledger
* ``ComplianceAuditCase``         -- Governed tax/compliance audit case transitioning to ``cleared | sanctioned | enforced | defaulted``
* ``StdAttestationRegistryService`` -- Standard ``AttestationRegistryProtocol`` provider
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import ClassVar

from openontology import (
    Entity,
    InvariantError,
    Ontology,
    ReadContext,
    Ref,
    Role,
    Service,
    TxContext,
    action,
    field,
    op,
    sop,
)
from openontology.protocols import (
    AttestationRegistryProtocol,
    AttestationStandingDTO,
    ClearingHouseProtocol,
    PublicFiscalProtocol,
)
from .party_catalog import party_catalog


def _q2(val: Decimal) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


regulatory_audit = Ontology(
    "std_regulatory_audit",
    description="标准合规稽核与信用认证（Regulatory Audit）：市场主体信用名录、抽查稽核罚没与标准信用核验协议",
    extends=(party_catalog,),
)
regulatory_audit.use(ClearingHouseProtocol)
regulatory_audit.use(PublicFiscalProtocol)

mod_audit = regulatory_audit.module(
    "regulatory_audit",
    label="合规稽核与信用认证",
    description="市场主体执业信用登记、税务与合约合规抽查、失信惩戒与强制追缴入库闭环",
)


@mod_audit.entity(kind="master", archetype="party")
class EntityStandingRecord(Entity):
    """市场主体执业信用档案：支撑跨组织交易前的标准信用状态核验（proto-attestation）。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "good_standing": ("under_audit", "sanctioned", "revoked"),
        "under_audit": ("good_standing", "sanctioned", "revoked"),
        "sanctioned": ("good_standing", "revoked"),
        "revoked": (),
    }

    subject_ref: str = field(primary_key=True, description="市场主体编号")
    entity_name: str = field(description="市场主体名称")
    issuer_org: str = field(default="regulatory_auditor", description="信用认证签发机构")
    evasion_strike_count: int = field(default=0, description="累计查实违规次数")
    outstanding_penalty_balance: Decimal = field(default=Decimal("0.00"), description="待清偿补税与罚款余额")
    last_note: str = field(default="", description="最新监管记录说明")
    status: str = field(default="good_standing", index=True, description="信用执业状态")

    @action(roles=("ComplianceAuditor", "admin"), description="将市场主体置入专项稽核观察状态")
    def mark_under_audit(self, note: str = "") -> None:
        if self.status != "good_standing":
            raise InvariantError(f"主体 {self.subject_ref} 当前非良好信用状态，无法发起常规稽核", code="STANDING_NOT_GOOD")
        if note:
            self.last_note = note
        self.status = "under_audit"

    @action(roles=("ComplianceAuditor", "admin"), description="对违法主体实施失信惩戒（限制跨组织交易资格）")
    def impose_sanction(self, reason: str) -> None:
        if self.status not in ("good_standing", "under_audit"):
            raise InvariantError(f"主体 {self.subject_ref} 当前状态不可追加惩戒", code="STANDING_CANNOT_SANCTION")
        if not reason.strip():
            raise InvariantError("实施失信惩戒必须写明监管依据", code="MISSING_SANCTION_REASON")
        self.last_note = reason.strip()
        self.status = "sanctioned"

    @action(roles=("ComplianceAuditor", "admin"), description="确认罚没清偿完毕后恢复主体良好执业信用")
    def restore_standing(self, note: str = "") -> None:
        if self.status not in ("under_audit", "sanctioned"):
            raise InvariantError(f"主体 {self.subject_ref} 无需恢复信用状态", code="STANDING_CANNOT_RESTORE")
        if self.outstanding_penalty_balance > Decimal("0.00"):
            raise InvariantError(
                f"主体 {self.subject_ref} 仍有未清偿罚没余额 ({self.outstanding_penalty_balance})，禁止恢复信用",
                code="UNPAID_PENALTY_BLOCKS_RESTORE",
            )
        self.last_note = note or "罚没清偿完毕，恢复正常执业信用"
        self.status = "good_standing"

    @action(roles=("ComplianceAuditor", "admin"), description="永久吊销严重失信主体市场准入资格")
    def revoke_license(self, reason: str) -> None:
        if self.status == "revoked":
            raise InvariantError(f"主体 {self.subject_ref} 执照已吊销", code="ALREADY_REVOKED")
        if not reason.strip():
            raise InvariantError("吊销执业资格必须注明原因", code="MISSING_REVOKE_REASON")
        self.last_note = reason.strip()
        self.status = "revoked"


@mod_audit.entity(kind="ledger")
class PenaltyAssessmentLedger(Entity):
    """合规稽核与罚没监管总账：追踪全社会查实逃漏税额、行政罚款及实际追缴入库总额。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "active": ("closed",),
        "closed": (),
    }

    ledger_id: str = field(primary_key=True, description="罚没总账编号")
    jurisdiction: str = field(default="DEFAULT", index=True, description="监管法域编码")
    total_evaded_detected: Decimal = field(default=Decimal("0.00"), description="累计查实逃漏义务额")
    total_fines_assessed: Decimal = field(default=Decimal("0.00"), description="累计裁定行政罚款")
    total_collected: Decimal = field(default=Decimal("0.00"), description="累计执行追缴入库额")
    status: str = field(default="active", index=True, description="总账状态")

    @action(roles=("ComplianceAuditor", "admin"), description="年度结转关闭罚没监管总账")
    def close_ledger(self) -> None:
        if self.status != "active":
            raise InvariantError(f"罚没总账 {self.ledger_id} 已关闭", code="LEDGER_ALREADY_CLOSED")
        self.status = "closed"


@mod_audit.entity(kind="document")
class ComplianceAuditCase(Entity):
    """专项合规稽核案件：比对核定义务与主体自报金额，驱动失信惩戒与强制扣划追缴。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "open": ("cleared", "sanctioned"),
        "sanctioned": ("enforced", "defaulted"),
        "cleared": (),
        "enforced": (),
        "defaulted": (),
    }

    case_id: str = field(primary_key=True, description="稽核案件编号")
    ledger_id: Ref[PenaltyAssessmentLedger] = field(index=True, description="归属罚没总账")
    subject_ref: Ref[EntityStandingRecord] = field(index=True, description="被稽核市场主体")
    period: str = field(index=True, description="稽核会计期")
    verified_obligation: Decimal = field(description="稽核核定应缴总额")
    declared_amount: Decimal = field(description="主体自报已缴金额")
    evaded_amount: Decimal = field(default=Decimal("0.00"), description="查实逃漏税差额")
    penalty_multiplier: Decimal = field(default=Decimal("2.00"), description="法定行政罚款倍数")
    fine_amount: Decimal = field(default=Decimal("0.00"), description="裁定行政罚款额")
    total_due: Decimal = field(default=Decimal("0.00"), description="应补缴及罚款合计")
    collected_amount: Decimal = field(default=Decimal("0.00"), description="实际强制追缴金额")
    finding_note: str = field(default="", description="稽核结论说明")
    status: str = field(default="open", index=True, description="案件状态")

    @action(roles=("ComplianceAuditor", "admin"), description="核验申报无误并结案放行")
    def conclude_clean(self, tx: TxContext, note: str = "") -> None:
        if self.status != "open":
            raise InvariantError(f"稽核案件 {self.case_id} 非在查状态", code="AUDIT_CASE_NOT_OPEN")
        if self.declared_amount < self.verified_obligation:
            raise InvariantError(
                f"稽核案件 {self.case_id} 存在少报差额 ({self.verified_obligation - self.declared_amount})，禁止无罪放行",
                code="CANNOT_CLEAR_EVASION",
            )
        standing = tx.require(EntityStandingRecord, self.subject_ref)
        if standing.status == "under_audit" and standing.outstanding_penalty_balance == Decimal("0.00"):
            standing.status = "good_standing"
            standing.last_note = note or f"会计期 {self.period} 稽核通过"
        self.finding_note = note or "申报足额合规，稽核结案"
        self.status = "cleared"

    @action(roles=("ComplianceAuditor", "admin"), description="查实少报逃税并下达行政罚单与失信惩戒")
    def confirm_evasion_and_sanction(self, tx: TxContext, note: str = "") -> None:
        if self.status != "open":
            raise InvariantError(f"稽核案件 {self.case_id} 非在查状态", code="AUDIT_CASE_NOT_OPEN")
        if self.verified_obligation <= self.declared_amount:
            raise InvariantError(
                f"稽核案件 {self.case_id} 未发现逃漏差额，禁止滥用惩戒",
                code="NO_EVASION_TO_SANCTION",
            )
        ledger = tx.require(PenaltyAssessmentLedger, self.ledger_id)
        if ledger.status != "active":
            raise InvariantError(f"罚没总账 {ledger.ledger_id} 已关闭", code="PENALTY_LEDGER_CLOSED")
        standing = tx.require(EntityStandingRecord, self.subject_ref)
        evaded = _q2(self.verified_obligation - self.declared_amount)
        fine = _q2(evaded * self.penalty_multiplier)
        due = _q2(evaded + fine)
        self.evaded_amount = evaded
        self.fine_amount = fine
        self.total_due = due
        self.finding_note = note or f"查实逃漏义务 {evaded}，裁定罚款 {fine}，合计追缴 {due}"
        ledger.total_evaded_detected = _q2(ledger.total_evaded_detected + evaded)
        ledger.total_fines_assessed = _q2(ledger.total_fines_assessed + fine)
        standing.evasion_strike_count = standing.evasion_strike_count + 1
        standing.outstanding_penalty_balance = _q2(standing.outstanding_penalty_balance + due)
        if standing.status != "revoked":
            standing.status = "sanctioned"
        standing.last_note = self.finding_note
        self.status = "sanctioned"

    @action(roles=("ComplianceAuditor", "admin"), description="登记强制扣划或主动补缴入库结果并更新主体信用")
    def record_enforcement_collection(
        self,
        tx: TxContext,
        collected_amount: Decimal,
        note: str = "",
    ) -> None:
        if self.status != "sanctioned":
            raise InvariantError(f"稽核案件 {self.case_id} 仅已裁定惩戒状态可登记追缴结果", code="AUDIT_CASE_NOT_SANCTIONED")
        amt = _q2(collected_amount)
        if amt < Decimal("0.00") or amt > self.total_due:
            raise InvariantError(
                f"追缴金额 ({amt}) 越界，必须在 [0, {self.total_due}] 之间",
                code="INVALID_COLLECTION_AMOUNT",
            )
        ledger = tx.require(PenaltyAssessmentLedger, self.ledger_id)
        standing = tx.require(EntityStandingRecord, self.subject_ref)
        self.collected_amount = amt
        ledger.total_collected = _q2(ledger.total_collected + amt)
        standing.outstanding_penalty_balance = _q2(max(Decimal("0.00"), standing.outstanding_penalty_balance - amt))
        if amt == self.total_due:
            self.status = "enforced"
            if standing.outstanding_penalty_balance == Decimal("0.00") and standing.status == "sanctioned":
                standing.status = "good_standing"
                standing.last_note = note or f"案件 {self.case_id} 罚没已全额清偿，恢复执业信用"
        else:
            self.status = "defaulted"
            standing.last_note = note or f"案件 {self.case_id} 强制执行未足额清偿 ({amt}/{self.total_due})，维持失信状态"


@mod_audit.invariant(
    code="STD_REGULATORY_STANDING_INTEGRITY",
    description="主体信用记录违规次数与待清偿余额不得为负，存在未清偿罚没的主体严禁处于良好信用状态",
)
def inv_standing_integrity(ctx: ReadContext) -> None:
    for rec in ctx.query(EntityStandingRecord):
        if rec.evasion_strike_count < 0 or rec.outstanding_penalty_balance < Decimal("0.00"):
            raise InvariantError(f"主体信用档案 {rec.subject_ref} 计数或余额不可为负", code="STANDING_NEGATIVE_FIELD")
        if rec.status == "good_standing" and rec.outstanding_penalty_balance > Decimal("0.00"):
            raise InvariantError(
                f"主体 {rec.subject_ref} 尚欠罚没余额 ({rec.outstanding_penalty_balance})，不得处于良好信用状态",
                code="GOOD_STANDING_WITH_UNPAID_PENALTY",
            )


@mod_audit.invariant(
    code="STD_PENALTY_LEDGER_CONSERVATION",
    description="罚没监管总账累计项非负且追缴总额不得超过查实逃漏与罚款总和，案件核算严格平账",
)
def inv_penalty_ledger_conservation(ctx: ReadContext) -> None:
    for led in ctx.query(PenaltyAssessmentLedger):
        if (
            led.total_evaded_detected < Decimal("0.00")
            or led.total_fines_assessed < Decimal("0.00")
            or led.total_collected < Decimal("0.00")
        ):
            raise InvariantError(f"罚没总账 {led.ledger_id} 存在负值项", code="PENALTY_LEDGER_NEGATIVE")
        max_collectible = _q2(led.total_evaded_detected + led.total_fines_assessed)
        if _q2(led.total_collected) > max_collectible:
            raise InvariantError(
                f"罚没总账 {led.ledger_id} 实收额 ({led.total_collected}) 超出应收上限 ({max_collectible})",
                code="PENALTY_OVER_COLLECTED",
            )
    for c in ctx.query(ComplianceAuditCase):
        if (
            c.verified_obligation < Decimal("0.00")
            or c.declared_amount < Decimal("0.00")
            or c.penalty_multiplier < Decimal("0.00")
        ):
            raise InvariantError(f"稽核案件 {c.case_id} 金额或罚款倍数不可为负", code="AUDIT_CASE_NEGATIVE_PARAM")
        if c.status in ("sanctioned", "enforced", "defaulted"):
            if _q2(c.evaded_amount + c.fine_amount) != _q2(c.total_due):
                raise InvariantError(f"稽核案件 {c.case_id} 逃漏额加罚款与应收合计不平", code="AUDIT_CASE_SUM_MISMATCH")
            if c.collected_amount < Decimal("0.00") or c.collected_amount > c.total_due:
                raise InvariantError(f"稽核案件 {c.case_id} 追缴金额越界", code="AUDIT_CASE_COLLECT_OUT_OF_RANGE")


@mod_audit.service
class RegulatoryAuditService(Service):
    """合规稽核与市场信用治理服务"""

    @op(roles=("ComplianceAuditor", "admin"), description="开设合规稽核罚没监管总账")
    def open_penalty_ledger(self, tx: TxContext, ledger_id: str, jurisdiction: str = "DEFAULT") -> str:
        tx.add(PenaltyAssessmentLedger(ledger_id=ledger_id, jurisdiction=jurisdiction, status="active"))
        return ledger_id

    @op(roles=("ComplianceAuditor", "admin"), description="登记新入网市场主体良好信用档案")
    def register_standing(
        self,
        tx: TxContext,
        subject_ref: str,
        entity_name: str,
        issuer_org: str = "regulatory_auditor",
    ) -> str:
        tx.add(
            EntityStandingRecord(
                subject_ref=subject_ref,
                entity_name=entity_name,
                issuer_org=issuer_org,
                status="good_standing",
            )
        )
        return subject_ref

    @op(roles=("ComplianceAuditor", "admin"), description="对指定市场主体立案发起合规稽核")
    def open_audit_case(
        self,
        tx: TxContext,
        case_id: str,
        ledger_id: Ref[PenaltyAssessmentLedger],
        subject_ref: Ref[EntityStandingRecord],
        period: str,
        verified_obligation: Decimal,
        declared_amount: Decimal,
        penalty_multiplier: Decimal = Decimal("2.00"),
    ) -> str:
        tx.require(PenaltyAssessmentLedger, ledger_id)
        standing = tx.require(EntityStandingRecord, subject_ref)
        if standing.status == "good_standing":
            standing.status = "under_audit"
        tx.add(
            ComplianceAuditCase(
                case_id=case_id,
                ledger_id=ledger_id,
                subject_ref=subject_ref,
                period=period,
                verified_obligation=_q2(verified_obligation),
                declared_amount=_q2(declared_amount),
                penalty_multiplier=Decimal(str(penalty_multiplier)),
                status="open",
            )
        )
        return case_id


@mod_audit.service
class StdAttestationRegistryService(Service, AttestationRegistryProtocol):
    """标准跨组织执业信用与惩戒名单核验公开服务（实现 proto-attestation@1.0.0）。"""

    @op(readonly=True, description="核验市场主体当前信用执业与惩戒状态")
    def verify_standing(self, tx: ReadContext, subject_ref: str) -> AttestationStandingDTO:
        rec = tx.get(EntityStandingRecord, subject_ref)
        if rec is None:
            return AttestationStandingDTO(
                subject_ref=subject_ref,
                standing="unregistered",
                active=False,
                issuer_org="regulatory_auditor",
                details={"registered": False},
            )
        return AttestationStandingDTO(
            subject_ref=rec.subject_ref,
            standing=rec.status,
            active=rec.status in ("good_standing", "under_audit"),
            issuer_org=rec.issuer_org,
            details={
                "entity_name": rec.entity_name,
                "evasion_strike_count": rec.evasion_strike_count,
                "outstanding_penalty_balance": str(rec.outstanding_penalty_balance),
            },
        )


@mod_audit.role
class ComplianceAuditor(Role):
    """合规稽核专员：负责市场主体信用名录管理、税务合规抽查、失信惩戒及协同清算银行强制追缴。"""

    allowed_actions = (
        RegulatoryAuditService.open_penalty_ledger,
        PenaltyAssessmentLedger.close_ledger,
        RegulatoryAuditService.register_standing,
        EntityStandingRecord.mark_under_audit,
        EntityStandingRecord.impose_sanction,
        EntityStandingRecord.restore_standing,
        EntityStandingRecord.revoke_license,
        RegulatoryAuditService.open_audit_case,
        ComplianceAuditCase.conclude_clean,
        ComplianceAuditCase.confirm_evasion_and_sanction,
        ComplianceAuditCase.record_enforcement_collection,
    )
    can_delegate_to = ("ClearingHouseProtocol", "PublicFiscalProtocol")

    @sop(trigger="按社会宪章抽查概率开展会计期税务与合规稽核，或处理失信主体信用修复")
    def execute_compliance_audit(self) -> str:
        """立案比对核定税基与企业自报额：合规者放行，逃漏者列入信用惩戒并联动清算机构强制追缴入库。"""
        return "比对核定义务与企业申报：合规放行，逃漏惩戒并执行强制追缴。"


regulatory_audit.flow(
    "audit_flow",
    title="市场合规稽核与信用惩戒主流程",
    description="主体信用建档、定期抽查立案、逃税查实惩戒与强制追缴入库及信用修复闭环",
    entities=(EntityStandingRecord, ComplianceAuditCase, PenaltyAssessmentLedger),
    roles=(ComplianceAuditor,),
)

__all__ = [
    "regulatory_audit",
    "EntityStandingRecord",
    "PenaltyAssessmentLedger",
    "ComplianceAuditCase",
    "RegulatoryAuditService",
    "StdAttestationRegistryService",
    "ComplianceAuditor",
]
