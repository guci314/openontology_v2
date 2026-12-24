"""OpenOntology Standard Library — L1 Hire-to-Retire & Dynamic Org Authority Pack (``org_authority``).

Extends ``party_catalog`` monotonically (diamond-safe) and brings v1 ``std_h2r``
enterprise organization & anti-zombie-approver governance into v2 pure PIM:
* ``OrgDepartment``        -- Acyclic department hierarchy tree (DAG) scoped per ``AccountingEntity``
* ``JobPosition``          -- Governed job position binding standard role & approval ceiling
* ``EmployeeRecord``       -- Employee onboarding / active / suspended / offboarded lifecycle
* ``AuthorityMandate``     -- Dynamic authority delegation with SoD no-self-grant, ceiling guard,
  and atomic same-transaction revocation upon employee offboarding (zero ghost approvers!)
* ``AuthorityAuditLedger`` -- Cumulative mandate & offboarding governance audit ledger
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Any, ClassVar

from openontology import (
    Actor,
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
from .party_catalog import AccountingEntity, party_catalog


def _q2(val: Decimal) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


org_authority = Ontology(
    "std_org_authority",
    description="标准组织人事与动态授权治理（H2R）：无环部门树、岗位审批限额、员工入转调离与离职自动收权防幽灵审批",
    extends=(party_catalog,),
)

mod_h2r = org_authority.module(
    "org_authority",
    label="组织人事与动态授权 H2R",
    description="部门组织架构无环治理、岗位定编审批上限、员工生命周期与动态授权委派防越权/防幽灵权限闭环",
)


@mod_h2r.entity(kind="master", archetype="party")
class OrgDepartment(Entity):
    """标准企业部门组织节点：支持多级上下级归属并受 DAG 无环与同法人硬红线保护。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "active": ("archived",),
        "archived": (),
    }

    department_id: str = field(primary_key=True, description="部门编号")
    entity_id: Ref[AccountingEntity] = field(index=True, description="归属法人核算主体")
    name: str = field(description="部门名称")
    parent_department_id: str = field(default="", index=True, description="上级部门编号（根部门为空）")
    scope_tag: str = field(default="", description="行级权限范围标签")
    status: str = field(default="active", index=True, description="部门状态")

    @action(roles=("OrgHrAdmin", "admin"), description="调整部门上级归属节点（严禁指向自身、后代或跨法人部门）")
    def reparent(self, tx: TxContext, new_parent_id: str = "") -> None:
        if self.status != "active":
            raise InvariantError(f"部门 {self.department_id} 已归档，不可调整架构", code="DEPARTMENT_ARCHIVED")
        pid = new_parent_id.strip()
        if not pid:
            self.parent_department_id = ""
            return
        if pid == self.department_id:
            raise InvariantError(f"部门 {self.department_id} 禁止指向自身作为上级部门", code="DEPARTMENT_CYCLE_DETECTED")
        parent = tx.require(OrgDepartment, pid)
        if parent.status != "active":
            raise InvariantError(f"目标上级部门 {parent.department_id} 已归档", code="DEPARTMENT_ARCHIVED")
        if parent.entity_id != self.entity_id:
            raise InvariantError(
                f"部门 {self.department_id} 与目标上级 {parent.department_id} 分属不同法人主体",
                code="CROSS_ENTITY_DEPARTMENT_FORBIDDEN",
            )
        seen: set[str] = {self.department_id}
        cur_id = parent.department_id
        while cur_id:
            if cur_id in seen:
                raise InvariantError(
                    f"调整部门 {self.department_id} 上级至 {parent.department_id} 将造成循环嵌套",
                    code="DEPARTMENT_CYCLE_DETECTED",
                )
            seen.add(cur_id)
            cur = tx.get(OrgDepartment, cur_id)
            cur_id = cur.parent_department_id if cur is not None else ""
        self.parent_department_id = parent.department_id

    @action(roles=("OrgHrAdmin", "admin"), description="归档停用无在职员工的部门节点")
    def archive(self, tx: TxContext) -> None:
        if self.status != "active":
            raise InvariantError(f"部门 {self.department_id} 已归档", code="DEPARTMENT_ARCHIVED")
        active_emps = [e for e in tx.query(EmployeeRecord, department_id=self.department_id) if e.status == "active"]
        if active_emps:
            raise InvariantError(f"部门 {self.department_id} 仍有 {len(active_emps)} 名在职员工，禁止归档", code="DEPARTMENT_HAS_ACTIVE_EMPLOYEES")
        self.status = "archived"


@mod_h2r.entity(kind="master", archetype="spec")
class JobPosition(Entity):
    """标准岗位定编档案：绑定归属部门、系统业务角色与审批金额上限。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "active": ("archived",),
        "archived": (),
    }

    position_id: str = field(primary_key=True, description="岗位编号")
    department_id: Ref[OrgDepartment] = field(index=True, description="所属部门")
    title: str = field(description="岗位名称")
    role_name: str = field(index=True, description="映射业务岗位角色")
    approval_ceiling: Decimal = field(default=Decimal("0.00"), description="岗位审批金额上限")
    status: str = field(default="active", index=True, description="岗位状态")

    @action(roles=("OrgHrAdmin", "admin"), description="调整岗位审批金额上限")
    def update_ceiling(self, approval_ceiling: Decimal) -> None:
        if self.status != "active":
            raise InvariantError(f"岗位 {self.position_id} 已归档", code="POSITION_ARCHIVED")
        if approval_ceiling < Decimal("0.00"):
            raise InvariantError("岗位审批上限不可为负", code="NEGATIVE_APPROVAL_CEILING")
        self.approval_ceiling = _q2(approval_ceiling)

    @action(roles=("OrgHrAdmin", "admin"), description="归档停用岗位定编")
    def archive(self) -> None:
        if self.status != "active":
            raise InvariantError(f"岗位 {self.position_id} 已归档", code="POSITION_ARCHIVED")
        self.status = "archived"


@mod_h2r.entity(kind="master", archetype="party")
class EmployeeRecord(Entity):
    """标准员工主数据档案：覆盖入职、转正调岗、停职与离职同事务自动收权闭环。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "onboarding": ("active", "offboarded"),
        "active": ("suspended", "offboarded"),
        "suspended": ("active", "offboarded"),
        "offboarded": (),
    }

    employee_id: str = field(primary_key=True, description="员工工号")
    department_id: Ref[OrgDepartment] = field(index=True, description="所属部门")
    position_id: Ref[JobPosition] = field(index=True, description="所属岗位")
    full_name: str = field(description="员工姓名")
    actor_id: str = field(index=True, description="系统执行身份标识")
    status: str = field(default="onboarding", index=True, description="在职状态")

    @action(roles=("OrgHrAdmin", "admin"), description="员工转正或调岗（禁对离职员工调岗，须校验部门与岗位匹配激活）")
    def assign_position(
        self,
        tx: TxContext,
        department_id: Ref[OrgDepartment],
        position_id: Ref[JobPosition],
        activate: bool = True,
    ) -> None:
        if self.status == "offboarded":
            raise InvariantError(f"员工 {self.employee_id} 已离职，禁止调岗或重新激活", code="EMPLOYEE_OFFBOARDED")
        dept = tx.require(OrgDepartment, department_id)
        if dept.status != "active":
            raise InvariantError(f"目标部门 {dept.department_id} 非启用状态", code="DEPARTMENT_NOT_ACTIVE")
        pos = tx.require(JobPosition, position_id)
        if pos.status != "active":
            raise InvariantError(f"目标岗位 {pos.position_id} 非启用状态", code="POSITION_NOT_ACTIVE")
        if pos.department_id != department_id:
            raise InvariantError(
                f"岗位 {pos.position_id} 归属部门 {pos.department_id} 与目标部门 {department_id} 不匹配",
                code="POSITION_DEPARTMENT_MISMATCH",
            )
        self.department_id = department_id
        self.position_id = position_id
        if activate and self.status == "onboarding":
            self.status = "active"

    @action(roles=("OrgHrAdmin", "admin"), description="暂停员工在岗履职状态")
    def suspend(self) -> None:
        if self.status != "active":
            raise InvariantError(f"员工 {self.employee_id} 仅在职状态可停职", code="EMPLOYEE_NOT_ACTIVE")
        self.status = "suspended"

    @action(roles=("OrgHrAdmin", "admin"), description="恢复停职员工在岗履职状态")
    def reactivate(self) -> None:
        if self.status != "suspended":
            raise InvariantError(f"员工 {self.employee_id} 仅停职状态可复职", code="EMPLOYEE_NOT_SUSPENDED")
        self.status = "active"

    @action(roles=("OrgHrAdmin", "admin"), description="办理员工离职并同事务自动吊销其全部发出及获授的活跃权限委派")
    def offboard(self, tx: TxContext, reason: str = "") -> int:
        if self.status == "offboarded":
            raise InvariantError(f"员工 {self.employee_id} 已离职", code="EMPLOYEE_ALREADY_OFFBOARDED")
        revoked_count = 0
        for m in tx.query(AuthorityMandate):
            if m.status == "active" and (m.grantor_id == self.employee_id or m.grantee_id == self.employee_id):
                m.status = "revoked"
                revoked_count += 1
        for led in tx.query(AuthorityAuditLedger, status="active"):
            led.total_mandates_revoked = led.total_mandates_revoked + revoked_count
            led.total_offboardings = led.total_offboardings + 1
            break
        self.status = "offboarded"
        return revoked_count


@mod_h2r.entity(kind="document")
class AuthorityMandate(Entity):
    """标准动态权限委派凭证：严守职责分离禁自授权、禁越权委派及员工离职自动失效。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "active": ("revoked", "expired"),
        "revoked": (),
        "expired": (),
    }

    mandate_id: str = field(primary_key=True, description="授权凭证编号")
    grantor_id: Ref[EmployeeRecord] = field(index=True, description="授权人员工号")
    grantee_id: Ref[EmployeeRecord] = field(index=True, description="被授权人员工号")
    role_name: str = field(index=True, description="委派角色名称")
    ceiling_amount: Decimal = field(description="委派审批额度上限")
    scope_tag: str = field(default="", description="委派数据范围标签")
    status: str = field(default="active", index=True, description="授权状态")

    @action(roles=("OrgHrAdmin", "admin"), description="主动吊销动态权限委派")
    def revoke(self, tx: TxContext) -> None:
        if self.status != "active":
            raise InvariantError(f"授权凭证 {self.mandate_id} 非活跃状态", code="MANDATE_NOT_ACTIVE")
        self.status = "revoked"
        for led in tx.query(AuthorityAuditLedger, status="active"):
            led.total_mandates_revoked = led.total_mandates_revoked + 1
            break

    @action(roles=("OrgHrAdmin", "admin"), description="标记动态权限委派自然到期")
    def expire(self) -> None:
        if self.status != "active":
            raise InvariantError(f"授权凭证 {self.mandate_id} 非活跃状态", code="MANDATE_NOT_ACTIVE")
        self.status = "expired"


@mod_h2r.entity(kind="ledger")
class AuthorityAuditLedger(Entity):
    """组织人事与授权审计总账：累计追踪动态授权发放、离职/主动回收次数与离职人数。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "active": ("closed",),
        "closed": (),
    }

    ledger_id: str = field(primary_key=True, description="授权审计台账编号")
    entity_id: Ref[AccountingEntity] = field(index=True, description="归属法人核算主体")
    total_mandates_granted: int = field(default=0, description="累计发放授权数")
    total_mandates_revoked: int = field(default=0, description="累计回收吊销授权数")
    total_offboardings: int = field(default=0, description="累计办理离职人数")
    status: str = field(default="active", index=True, description="台账状态")

    @action(roles=("OrgHrAdmin", "admin"), description="年度归档关闭授权审计台账")
    def close_ledger(self) -> None:
        if self.status != "active":
            raise InvariantError(f"授权审计台账 {self.ledger_id} 已关闭", code="LEDGER_ALREADY_CLOSED")
        self.status = "closed"


@mod_h2r.invariant(
    code="STD_H2R_DEPARTMENT_DAG_ACYCLIC",
    description="部门组织架构必须为无环有向树（DAG），且上下级部门归属同一法人主体",
)
def inv_department_dag_acyclic(ctx: ReadContext) -> None:
    depts = {d.department_id: d for d in ctx.query(OrgDepartment)}
    for did, dept in depts.items():
        if dept.parent_department_id:
            parent = depts.get(dept.parent_department_id)
            if parent is not None and parent.entity_id != dept.entity_id:
                raise InvariantError(
                    f"部门 {did} 与上级部门 {parent.department_id} 跨法人主体归属",
                    code="CROSS_ENTITY_DEPARTMENT_FORBIDDEN",
                )
        seen: set[str] = set()
        cur_id = did
        while cur_id:
            if cur_id in seen:
                raise InvariantError(f"部门组织树在 {cur_id} 处存在循环引用", code="DEPARTMENT_CYCLE_DETECTED")
            seen.add(cur_id)
            cur = depts.get(cur_id)
            cur_id = cur.parent_department_id if cur is not None else ""


@mod_h2r.invariant(
    code="STD_H2R_MANDATE_SOD_AND_LIVENESS",
    description="动态授权严禁自授权、额度须为正、岗位上限非负，且已离职员工名下严禁残留任何活跃授权",
)
def inv_mandate_sod_and_liveness(ctx: ReadContext) -> None:
    for pos in ctx.query(JobPosition):
        if pos.approval_ceiling < Decimal("0.00"):
            raise InvariantError(f"岗位 {pos.position_id} 审批上限不可为负", code="NEGATIVE_APPROVAL_CEILING")
    emps = {e.employee_id: e for e in ctx.query(EmployeeRecord)}
    for m in ctx.query(AuthorityMandate):
        if m.grantor_id == m.grantee_id:
            raise InvariantError(
                f"授权凭证 {m.mandate_id} 违反职责分离（SoD）：授权人与被授权人不得为同一人",
                code="MANDATE_SELF_GRANT_FORBIDDEN",
            )
        if m.ceiling_amount <= Decimal("0.00"):
            raise InvariantError(f"授权凭证 {m.mandate_id} 委派额度必须大于零", code="NON_POSITIVE_MANDATE_CEILING")
        if m.status == "active":
            grantor = emps.get(m.grantor_id)
            grantee = emps.get(m.grantee_id)
            if grantor is not None and grantor.status == "offboarded":
                raise InvariantError(
                    f"授权凭证 {m.mandate_id} 原授权人 {grantor.employee_id} 已离职，严禁保留活跃授权",
                    code="OFFBOARDED_ACTIVE_MANDATE_FORBIDDEN",
                )
            if grantee is not None and grantee.status == "offboarded":
                raise InvariantError(
                    f"授权凭证 {m.mandate_id} 被授权人 {grantee.employee_id} 已离职，严禁保留活跃授权",
                    code="OFFBOARDED_ACTIVE_MANDATE_FORBIDDEN",
                )


@mod_h2r.invariant(
    code="STD_H2R_AUTHORITY_LEDGER_INTEGRITY",
    description="授权审计台账累计项非负，且累计回收授权数不得超过累计发放授权数",
)
def inv_authority_ledger_integrity(ctx: ReadContext) -> None:
    for led in ctx.query(AuthorityAuditLedger):
        if led.total_mandates_granted < 0 or led.total_mandates_revoked < 0 or led.total_offboardings < 0:
            raise InvariantError(f"授权审计台账 {led.ledger_id} 计数不可为负", code="AUTHORITY_LEDGER_NEGATIVE")
        if led.total_mandates_revoked > led.total_mandates_granted:
            raise InvariantError(
                f"授权审计台账 {led.ledger_id} 回收数 ({led.total_mandates_revoked}) 超过发放数 ({led.total_mandates_granted})",
                code="AUTHORITY_LEDGER_OVER_REVOKED",
            )


@mod_h2r.service
class OrgAuthorityService(Service):
    """组织架构、岗位定编、员工入职与动态权限治理服务"""

    @op(roles=("OrgHrAdmin", "admin"), description="开设法人组织授权审计总账")
    def open_audit_ledger(self, tx: TxContext, ledger_id: str, entity_id: Ref[AccountingEntity]) -> str:
        tx.require(AccountingEntity, entity_id)
        tx.add(AuthorityAuditLedger(ledger_id=ledger_id, entity_id=entity_id, status="active"))
        return ledger_id

    @op(roles=("OrgHrAdmin", "admin"), description="创建企业部门组织节点")
    def create_department(
        self,
        tx: TxContext,
        department_id: str,
        entity_id: Ref[AccountingEntity],
        name: str,
        parent_department_id: str = "",
        scope_tag: str = "",
    ) -> str:
        tx.require(AccountingEntity, entity_id)
        pid = parent_department_id.strip()
        if pid:
            parent = tx.require(OrgDepartment, pid)
            if parent.status != "active":
                raise InvariantError(f"上级部门 {pid} 非启用状态", code="DEPARTMENT_ARCHIVED")
            if parent.entity_id != entity_id:
                raise InvariantError("上下级部门必须归属同一法人核算主体", code="CROSS_ENTITY_DEPARTMENT_FORBIDDEN")
        tx.add(
            OrgDepartment(
                department_id=department_id,
                entity_id=entity_id,
                name=name,
                parent_department_id=pid,
                scope_tag=scope_tag,
                status="active",
            )
        )
        return department_id

    @op(roles=("OrgHrAdmin", "admin"), description="设立部门岗位定编与审批限额")
    def create_job_position(
        self,
        tx: TxContext,
        position_id: str,
        department_id: Ref[OrgDepartment],
        title: str,
        role_name: str,
        approval_ceiling: Decimal = Decimal("0.00"),
    ) -> str:
        dept = tx.require(OrgDepartment, department_id)
        if dept.status != "active":
            raise InvariantError(f"部门 {department_id} 非启用状态", code="DEPARTMENT_ARCHIVED")
        tx.add(
            JobPosition(
                position_id=position_id,
                department_id=department_id,
                title=title,
                role_name=role_name.strip(),
                approval_ceiling=_q2(approval_ceiling),
                status="active",
            )
        )
        return position_id

    @op(roles=("OrgHrAdmin", "admin"), description="办理新员工入职建档")
    def onboard_employee(
        self,
        tx: TxContext,
        employee_id: str,
        department_id: Ref[OrgDepartment],
        position_id: Ref[JobPosition],
        full_name: str,
        actor_id: str,
        activate: bool = True,
    ) -> str:
        dept = tx.require(OrgDepartment, department_id)
        pos = tx.require(JobPosition, position_id)
        if dept.status != "active" or pos.status != "active":
            raise InvariantError("入职目标部门与岗位均须处于启用状态", code="DEPT_OR_POS_INACTIVE")
        if pos.department_id != department_id:
            raise InvariantError("目标岗位与目标部门不匹配", code="POSITION_DEPARTMENT_MISMATCH")
        tx.add(
            EmployeeRecord(
                employee_id=employee_id,
                department_id=department_id,
                position_id=position_id,
                full_name=full_name,
                actor_id=actor_id.strip(),
                status="active" if activate else "onboarding",
            )
        )
        return employee_id

    @op(roles=("OrgHrAdmin", "admin"), description="授予动态权限委派（强守双边在职、禁自授权与上限防越权）")
    def grant_authority_mandate(
        self,
        tx: TxContext,
        actor: Actor,
        mandate_id: str,
        grantor_id: Ref[EmployeeRecord],
        grantee_id: Ref[EmployeeRecord],
        role_name: str,
        ceiling_amount: Decimal,
        scope_tag: str = "",
    ) -> str:
        grantor = tx.require(EmployeeRecord, grantor_id)
        grantee = tx.require(EmployeeRecord, grantee_id)
        if grantor.employee_id == grantee.employee_id or (grantor.actor_id and grantor.actor_id == grantee.actor_id):
            raise InvariantError("职责分离（SoD）：禁止员工向自己授予权限委派", code="MANDATE_SELF_GRANT_FORBIDDEN")
        if grantor.status != "active" or grantee.status != "active":
            raise InvariantError("授权人与被授权人均须处于在职状态", code="EMPLOYEE_NOT_ACTIVE")
        grantor_pos = tx.require(JobPosition, grantor.position_id)
        if grantor_pos.status != "active":
            raise InvariantError("授权人所属岗位已停用", code="POSITION_ARCHIVED")
        ceil = _q2(ceiling_amount)
        if ceil <= Decimal("0.00"):
            raise InvariantError("委派审批额度必须大于零", code="NON_POSITIVE_MANDATE_CEILING")
        if actor.role != "admin" and ceil > grantor_pos.approval_ceiling:
            raise InvariantError(
                f"委派额度 ({ceil}) 超出授权人岗位上限 ({grantor_pos.approval_ceiling})，严禁越权委派",
                code="MANDATE_EXCEEDS_GRANTOR_CEILING",
            )
        tx.add(
            AuthorityMandate(
                mandate_id=mandate_id,
                grantor_id=grantor_id,
                grantee_id=grantee_id,
                role_name=role_name.strip(),
                ceiling_amount=ceil,
                scope_tag=scope_tag,
                status="active",
            )
        )
        for led in tx.query(AuthorityAuditLedger, status="active"):
            led.total_mandates_granted = led.total_mandates_granted + 1
            break
        return mandate_id

    @op(readonly=True, roles=("OrgHrAdmin", "admin"), description="只读解析员工部门归属链与当前有效审批权限上限（自动剔除离职与失效委派）")
    def resolve_employee_authority(self, tx: ReadContext, employee_id: str) -> dict[str, Any]:
        emp = tx.require(EmployeeRecord, employee_id)
        pos = tx.require(JobPosition, emp.position_id)
        dept = tx.require(OrgDepartment, emp.department_id)
        chain: list[str] = []
        seen: set[str] = set()
        cur: OrgDepartment | None = dept
        while cur is not None and cur.department_id not in seen:
            chain.append(cur.department_id)
            seen.add(cur.department_id)
            cur = tx.get(OrgDepartment, cur.parent_department_id) if cur.parent_department_id else None

        active_mandates: list[dict[str, Any]] = []
        effective: dict[str, str] = {}
        if emp.status == "active" and pos.status == "active" and dept.status == "active":
            ceil_map: dict[str, Decimal] = {pos.role_name: pos.approval_ceiling}
            for m in tx.query(AuthorityMandate, grantee_id=emp.employee_id):
                if m.status != "active":
                    continue
                grantor = tx.get(EmployeeRecord, m.grantor_id)
                if grantor is None or grantor.status != "active":
                    continue
                active_mandates.append(
                    {
                        "mandate_id": m.mandate_id,
                        "grantor_id": m.grantor_id,
                        "role_name": m.role_name,
                        "ceiling_amount": str(m.ceiling_amount),
                        "scope_tag": m.scope_tag,
                    }
                )
                prev = ceil_map.get(m.role_name, Decimal("0.00"))
                ceil_map[m.role_name] = max(prev, m.ceiling_amount)
            effective = {k: str(v) for k, v in ceil_map.items()}
        return {
            "employee_id": emp.employee_id,
            "actor_id": emp.actor_id,
            "status": emp.status,
            "department_ancestry": chain,
            "base_role": pos.role_name,
            "base_ceiling": str(pos.approval_ceiling),
            "active_mandates": active_mandates,
            "effective_ceilings_by_role": effective,
        }


@mod_h2r.role
class OrgHrAdmin(Role):
    """组织人事与权限治理专员：维护部门无环树、岗位定编上限、员工入转调离及动态授权委派。"""

    allowed_actions = (
        OrgAuthorityService.open_audit_ledger,
        AuthorityAuditLedger.close_ledger,
        OrgAuthorityService.create_department,
        OrgDepartment.reparent,
        OrgDepartment.archive,
        OrgAuthorityService.create_job_position,
        JobPosition.update_ceiling,
        JobPosition.archive,
        OrgAuthorityService.onboard_employee,
        EmployeeRecord.assign_position,
        EmployeeRecord.suspend,
        EmployeeRecord.reactivate,
        EmployeeRecord.offboard,
        OrgAuthorityService.grant_authority_mandate,
        AuthorityMandate.revoke,
        AuthorityMandate.expire,
    )

    @sop(trigger="办理组织架构调整、岗位定编变更、员工入转调离或临时权限委派")
    def manage_org_authority(self) -> str:
        """校验部门树无环、岗位审批上限与职责分离后执行组织授权；员工离职时同事务自动收回全部活跃授权。"""
        return "校验组织无环与职责分离后维护人事与授权，离职时同事务清空活跃委派。"


org_authority.flow(
    "h2r_flow",
    title="组织架构、员工入转调离与动态授权主流程",
    description="部门建树与调整、岗位定编限额、员工入职调岗、动态授权委派及离职自动收权闭环",
    entities=(OrgDepartment, JobPosition, EmployeeRecord, AuthorityMandate, AuthorityAuditLedger),
    roles=(OrgHrAdmin,),
)

__all__ = [
    "org_authority",
    "OrgDepartment",
    "JobPosition",
    "EmployeeRecord",
    "AuthorityMandate",
    "AuthorityAuditLedger",
    "OrgAuthorityService",
    "OrgHrAdmin",
]
