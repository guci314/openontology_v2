"""OpenOntology Standard Library — L1 Workforce & Payroll Pack (``workforce_payroll``).

Extends ``party_catalog`` monotonically. Enterprise-side labor hiring, verified
timesheet approval, and payroll disbursement back to the household sector:
* ``EmploymentContract`` -- Active worker contract with governed hourly wage
* ``PayrollTimesheet``   -- Work-hour verification & wage payment debiting ``CashAccount``
* Uses ``LaborSupplyProtocol`` + ``ClearingHouseProtocol`` for cross-sector wage circulation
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
from openontology.protocols import ClearingHouseProtocol, LaborSupplyProtocol
from .party_catalog import BusinessParty, CashAccount, party_catalog


def _q2(val: Decimal) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


workforce_payroll = Ontology(
    "std_workforce_payroll",
    description="标准雇佣与薪酬发放（Workforce Payroll）：劳动合同、工时验收与工资结算发薪闭环",
    extends=(party_catalog,),
)
workforce_payroll.use(LaborSupplyProtocol)
workforce_payroll.use(ClearingHouseProtocol)

mod_payroll = workforce_payroll.module(
    "workforce_payroll",
    label="用工与薪酬发放",
    description="企业雇佣合同管理、工时确认与工资发薪回流居民部门闭环",
)


@mod_payroll.entity(kind="master", archetype="policy")
class EmploymentContract(Entity):
    """标准用工合同：约定劳动者主体、工种技能与法定小时工资率。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "active": ("suspended", "terminated"),
        "suspended": ("active", "terminated"),
        "terminated": (),
    }

    contract_id: str = field(primary_key=True, description="雇佣合同号")
    worker_party_id: Ref[BusinessParty] = field(index=True, description="劳动者或居民部门主体")
    skill_code: str = field(index=True, description="工种技能编码")
    hourly_wage: Decimal = field(description="小时工资率")
    currency: str = field(default="CNY", description="发薪币种")
    status: str = field(default="active", index=True, description="合同状态")

    @action(roles=("PayrollOfficer", "admin"), description="暂停用工合同")
    def suspend(self) -> None:
        if self.status != "active":
            raise InvariantError(f"合同 {self.contract_id} 非启用状态", code="CONTRACT_NOT_ACTIVE")
        self.status = "suspended"

    @action(roles=("PayrollOfficer", "admin"), description="恢复用工合同")
    def reactivate(self) -> None:
        if self.status != "suspended":
            raise InvariantError(f"合同 {self.contract_id} 非暂停状态", code="CONTRACT_NOT_SUSPENDED")
        self.status = "active"

    @action(roles=("PayrollOfficer", "admin"), description="终止用工合同")
    def terminate(self) -> None:
        self.status = "terminated"


@mod_payroll.entity(kind="document")
class PayrollTimesheet(Entity):
    """标准工时与发薪结算单：工时验收后通过资金账户发放工资。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "draft": ("approved", "cancelled"),
        "approved": ("paid", "cancelled"),
        "paid": (),
        "cancelled": (),
    }

    timesheet_id: str = field(primary_key=True, description="工时结算单号")
    contract_id: Ref[EmploymentContract] = field(index=True, description="关联用工合同")
    period: str = field(index=True, description="结算会计期")
    hours_worked: Decimal = field(description="核定工时")
    gross_wage: Decimal = field(description="应发工资总额")
    account_id: Ref[CashAccount] = field(index=True, description="发薪资金账户")
    status: str = field(default="draft", index=True, description="结算状态")

    @action(roles=("PayrollOfficer", "admin"), description="审核确认工时与应发工资")
    def approve(self, tx: TxContext) -> None:
        if self.status != "draft":
            raise InvariantError(f"工时单 {self.timesheet_id} 仅草稿可审核", code="TIMESHEET_NOT_DRAFT")
        contract = tx.require(EmploymentContract, self.contract_id)
        if contract.status != "active":
            raise InvariantError(f"合同 {contract.contract_id} 未启用，禁止审核发薪", code="CONTRACT_INACTIVE")
        self.status = "approved"

    @action(roles=("PayrollOfficer", "admin"), description="发放工资并扣减企业发薪账户")
    def pay(self, tx: TxContext) -> None:
        if self.status != "approved":
            raise InvariantError(f"工时单 {self.timesheet_id} 仅已审核状态可发薪", code="TIMESHEET_NOT_APPROVED")
        acct = tx.require(CashAccount, self.account_id)
        if acct.status != "active":
            raise InvariantError(f"发薪账户 {acct.account_id} 已冻结", code="ACCOUNT_FROZEN")
        acct.balance = _q2(acct.balance - self.gross_wage)
        self.status = "paid"

    @action(roles=("PayrollOfficer", "admin"), description="作废未发薪工时结算单")
    def cancel(self) -> None:
        if self.status not in ("draft", "approved"):
            raise InvariantError(f"工时单 {self.timesheet_id} 已发薪不可作废", code="TIMESHEET_CANNOT_CANCEL")
        self.status = "cancelled"


@mod_payroll.invariant(
    code="STD_PAYROLL_WAGE_INTEGRITY",
    description="小时工资与工时必须大于零，且应发工资必须等于工时乘以合同小时工资率",
)
def inv_payroll_wage_integrity(ctx: ReadContext) -> None:
    contracts = {c.contract_id: c for c in ctx.query(EmploymentContract)}
    for c in contracts.values():
        if c.hourly_wage <= Decimal("0.00"):
            raise InvariantError(f"合同 {c.contract_id} 小时工资必须大于零", code="INVALID_HOURLY_WAGE")
    for ts in ctx.query(PayrollTimesheet):
        if ts.hours_worked <= Decimal("0"):
            raise InvariantError(f"工时单 {ts.timesheet_id} 工时必须大于零", code="INVALID_HOURS_WORKED")
        c = contracts.get(ts.contract_id)
        if c is not None:
            expected = _q2(ts.hours_worked * c.hourly_wage)
            if _q2(ts.gross_wage) != expected:
                raise InvariantError(
                    f"工时单 {ts.timesheet_id} 工资 ({ts.gross_wage}) 与 合同单价×工时 ({expected}) 不符",
                    code="WAGE_FORMULA_MISMATCH",
                )


@mod_payroll.service
class WorkforcePayrollService(Service):
    """用工与薪酬治理服务"""

    @op(roles=("PayrollOfficer", "admin"), description="签订标准用工合同")
    def hire_worker(
        self,
        tx: TxContext,
        contract_id: str,
        worker_party_id: Ref[BusinessParty],
        skill_code: str,
        hourly_wage: Decimal,
        currency: str = "CNY",
    ) -> str:
        tx.require(BusinessParty, worker_party_id)
        if hourly_wage <= Decimal("0.00"):
            raise InvariantError("小时工资率必须大于零", code="INVALID_HOURLY_WAGE")
        tx.add(
            EmploymentContract(
                contract_id=contract_id,
                worker_party_id=worker_party_id,
                skill_code=skill_code,
                hourly_wage=_q2(hourly_wage),
                currency=currency.upper(),
                status="active",
            )
        )
        return contract_id

    @op(roles=("PayrollOfficer", "admin"), description="按用工合同登记工时与应发工资单")
    def log_timesheet(
        self,
        tx: TxContext,
        timesheet_id: str,
        contract_id: Ref[EmploymentContract],
        period: str,
        hours_worked: Decimal,
        account_id: Ref[CashAccount],
    ) -> str:
        contract = tx.require(EmploymentContract, contract_id)
        tx.require(CashAccount, account_id)
        if hours_worked <= Decimal("0"):
            raise InvariantError("核定工时必须大于零", code="INVALID_HOURS_WORKED")
        gross = _q2(hours_worked * contract.hourly_wage)
        tx.add(
            PayrollTimesheet(
                timesheet_id=timesheet_id,
                contract_id=contract_id,
                period=period,
                hours_worked=hours_worked,
                gross_wage=gross,
                account_id=account_id,
                status="draft",
            )
        )
        return timesheet_id


@mod_payroll.role
class PayrollOfficer(Role):
    """薪酬专员：负责用工签约、工时核验与薪资发放。"""

    allowed_actions = (
        WorkforcePayrollService.hire_worker,
        EmploymentContract.suspend,
        EmploymentContract.reactivate,
        EmploymentContract.terminate,
        WorkforcePayrollService.log_timesheet,
        PayrollTimesheet.approve,
        PayrollTimesheet.pay,
        PayrollTimesheet.cancel,
    )
    can_delegate_to = ("LaborSupplyProtocol", "ClearingHouseProtocol")

    @sop(trigger="生产或服务周期完成需向劳动者验收工时并结算薪资")
    def disburse_payroll(self) -> str:
        """核对有效用工合同与工时后审批发薪，确保薪资按实足额回流居民部门。"""
        return "核对用工合同与工时后审核发薪并同步清分。"


workforce_payroll.flow(
    "payroll_flow",
    title="用工签约与薪酬发放主流程",
    description="劳动合同登记、工时核算审核与薪资扣款发放闭环",
    entities=(EmploymentContract, PayrollTimesheet),
    roles=(PayrollOfficer,),
)

__all__ = [
    "workforce_payroll",
    "EmploymentContract",
    "PayrollTimesheet",
    "WorkforcePayrollService",
    "PayrollOfficer",
]
