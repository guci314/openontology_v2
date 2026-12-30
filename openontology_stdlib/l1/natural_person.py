"""OpenOntology Standard Library — L1 Sovereign Natural Person Pack (``natural_person``).

Pure PIM (ZERO SQLAlchemy / ZERO Runtime coupling) implementing RFC-0008 §2:
* ``NaturalPerson``         -- Sovereign individual party (``archetype="party"``, strict per-person RLS)
* ``PersonBalanceSheet``    -- Double-entry personal balance sheet (deposits, equities, bonds, loans, net worth)
* ``PersonEquityPosition``  -- Per-issuer stock holdings (1:1 conserved against issuer equity register)
* ``PersonEmploymentLink``  -- Cross-world employment binding to an employer World-Model Instance & Role
* ``PersonPeriodLedger``    -- Per-period income, consumption, leisure, and realized utility audit ledger

Every personal entity carries ``person_id = field(..., rls_tag=True)`` so hundreds of
autonomous individuals can run inside a single physical multi-tenant pool while maintaining
airtight zero-leak privacy isolation.
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Annotated, ClassVar

from openontology import (
    Entity,
    InvariantError,
    Ontology,
    PersonObjectiveSpec,
    ReadContext,
    Ref,
    Role,
    Service,
    SurvivalFloorSpec,
    TxContext,
    action,
    field,
    objective,
    op,
    sop,
)
from .party_catalog import party_catalog


def _q2(val: Decimal | int | float) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _q4(val: Decimal | int | float) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


natural_person = Ontology(
    "std_natural_person",
    description="标准自然人世界模型（Natural Person）：个人复式资产负债表、存款持股借贷、跨世界企业上岗与有限理性效用闭环",
    extends=(party_catalog,),
)

mod_np = natural_person.module(
    "natural_person",
    label="自然人个人资产与上岗",
    description="自然人独立主权档案、复式资产负债表、股票持仓、企业上岗聘任关系与分期消费效用台账",
)


def _equity_pos_key(person_id: str, issuer_org: str) -> str:
    return f"{person_id}::{issuer_org}"


def _employment_link_key(person_id: str, employer_org: str, bound_role: str) -> str:
    return f"{person_id}::{employer_org}::{bound_role}"


def _recompute_balance_sheet(tx: TxContext, bs: "PersonBalanceSheet") -> None:
    positions = tx.query(PersonEquityPosition, person_id=bs.person_id)
    eq_val = sum((_q2(Decimal(p.shares_bps) * p.last_market_price) for p in positions), Decimal("0.00"))
    bs.equity_market_value = _q2(eq_val)
    bs.net_worth = _q2(bs.deposit_balance + bs.equity_market_value + bs.bond_holding_value - bs.loan_principal)


@mod_np.entity(kind="master", archetype="party")
class NaturalPerson(Entity):
    """自然人主权档案：承载技能禀赋、生存底线、有限理性效用参数与私有宏观预期。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "active": ("insolvent", "archived"),
        "insolvent": ("active", "archived"),
        "archived": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "active": "正常存续",
        "insolvent": "个人资不抵债",
        "archived": "已注销",
    }

    person_id: str = field(primary_key=True, rls_tag=True, description="自然人唯一编号")
    full_name: str = field(description="自然人姓名")
    skill_tier: str = field(
        default="general",
        choices=("general", "skilled", "engineer", "executive"),
        choice_labels={"general": "普工", "skilled": "技工", "engineer": "工程师", "executive": "高管"},
        index=True,
        description="技能等级",
    )
    survival_floor: Decimal = field(default=Decimal("1.00"), description="单期刚性生存最低消费实物量")
    crra_gamma: Decimal = field(default=Decimal("1.50"), description="相对风险厌恶/边际效用递减曲率")
    leisure_weight: Decimal = field(default=Decimal("0.65"), description="闲暇偏好权重")
    wealth_weight: Decimal = field(default=Decimal("0.35"), description="预防性净财富权重")
    loss_aversion: Decimal = field(default=Decimal("2.00"), description="前景理论损失厌恶系数")
    max_hours_per_period: Decimal = field(default=Decimal("160.00"), description="单期最大可用工时")
    inflation_expectation: Decimal = field(default=Decimal("0.0000"), description="私有主观通胀预期")
    status: str = field(default="active", index=True, description="自然人存续状态")

    @action(roles=("NaturalPersonRole", "PersonRegistrySteward", "admin"), description="更新自然人私有通胀预期")
    def update_inflation_expectation(self, inflation_expectation: Decimal) -> None:
        self.inflation_expectation = _q4(inflation_expectation)

    @action(roles=("PersonRegistrySteward", "admin"), description="标记自然人进入个人资不抵债状态")
    def mark_insolvent(self) -> None:
        if self.status != "active":
            raise InvariantError(f"自然人 {self.person_id} 当前非存续状态", code="PERSON_NOT_ACTIVE")
        self.status = "insolvent"

    @action(roles=("PersonRegistrySteward", "admin"), description="恢复自然人正常存续状态")
    def rehabilitate(self) -> None:
        if self.status != "insolvent":
            raise InvariantError(f"自然人 {self.person_id} 当前非资不抵债状态", code="PERSON_NOT_INSOLVENT")
        self.status = "active"

    @action(roles=("PersonRegistrySteward", "admin"), description="注销归档自然人档案")
    def archive(self) -> None:
        if self.status == "archived":
            raise InvariantError(f"自然人 {self.person_id} 已注销归档", code="PERSON_ALREADY_ARCHIVED")
        self.status = "archived"


@mod_np.entity(kind="ledger")
class PersonBalanceSheet(Entity):
    """自然人复式资产负债表：严格守恒 net_worth = 存款 + 持股市值 + 国债 - 贷款负债。"""

    person_id: str = field(primary_key=True, rls_tag=True, description="自然人编号")
    full_name: str = field(default="", description="自然人姓名")
    deposit_balance: Decimal = field(default=Decimal("0.00"), description="银行存款余额（元）")
    equity_market_value: Decimal = field(default=Decimal("0.00"), description="股票持仓市值（元）")
    bond_holding_value: Decimal = field(default=Decimal("0.00"), description="国债持仓面值（元）")
    loan_principal: Decimal = field(default=Decimal("0.00"), description="贷款本金负债（元）")
    net_worth: Decimal = field(default=Decimal("0.00"), description="个人净资产（元）")
    cumulative_utility: Decimal = field(default=Decimal("0.0000"), description="累计实现效用")


@mod_np.entity(kind="ledger")
class PersonEquityPosition(Entity):
    """自然人单企业股票持仓台账：记录持股万分比（bps）、持仓均价与最新市价。"""

    position_key: str = field(primary_key=True, description="持仓主键（person_id::issuer_org）")
    person_id: str = field(index=True, rls_tag=True, description="自然人唯一编号")
    issuer_org: str = field(index=True, description="发行企业编号")
    shares_bps: int = field(default=0, description="持有股份（万分比 bps，0~10000）")
    avg_cost_price: Decimal = field(default=Decimal("0.00"), description="每股万分位持仓均价")
    last_market_price: Decimal = field(default=Decimal("0.00"), description="最新市场成交单价")


@mod_np.entity(kind="document")
class PersonEmploymentLink(Entity):
    """自然人跨世界企业上岗关系单：将自然人绑定至雇主世界模型实例的具体岗位。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "active": ("laid_off", "resigned", "terminated"),
        "laid_off": (),
        "resigned": (),
        "terminated": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "active": "在岗履职",
        "laid_off": "已被裁员/停岗",
        "resigned": "已主动离职",
        "terminated": "已结束聘任",
    }

    link_id: str = field(primary_key=True, description="上岗关系编号")
    binding_id: str = field(default="", index=True, description="雇主侧槽位绑定编号")
    person_id: str = field(index=True, rls_tag=True, description="自然人唯一编号")
    employer_org: str = field(index=True, description="雇主企业编号")
    bound_role: str = field(index=True, description="上岗业务岗位名称")
    wage_rate: Decimal = field(description="约定小时工资率")
    contracted_hours: Decimal = field(default=Decimal("80.00"), description="单期约定工时")
    status: str = field(default="active", index=True, description="上岗状态")

    @action(roles=("NaturalPersonRole", "admin"), description="自然人主动辞职离岗")
    def resign(self) -> None:
        if self.status != "active":
            raise InvariantError(f"上岗关系 {self.link_id} 非在岗状态，无法辞职", code="EMPLOYMENT_NOT_ACTIVE")
        self.status = "resigned"

    @action(roles=("PersonRegistrySteward", "admin"), description="雇主裁员或破产停岗")
    def lay_off(self) -> None:
        if self.status != "active":
            raise InvariantError(f"上岗关系 {self.link_id} 非在岗状态，无法停岗", code="EMPLOYMENT_NOT_ACTIVE")
        self.status = "laid_off"

    @action(roles=("PersonRegistrySteward", "admin"), description="协议或解约结束聘任关系（中性终态）")
    def terminate(self) -> None:
        if self.status != "active":
            raise InvariantError(f"上岗关系 {self.link_id} 非在岗状态，无法结束聘任", code="EMPLOYMENT_NOT_ACTIVE")
        self.status = "terminated"


@mod_np.entity(kind="document")
class PersonPaymentAuth(Entity):
    """个人钱包消费付款授权码：由自然人本人签发限额凭证，授权外部商户经跨世界中继实时扣款消费，可随时撤销。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "ACTIVE": ("EXHAUSTED", "REVOKED"),
        "EXHAUSTED": (),
        "REVOKED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "ACTIVE": "有效可用",
        "EXHAUSTED": "额度已用完",
        "REVOKED": "已主动撤销",
    }

    auth_code: str = field(primary_key=True, auto_generate=True, id_prefix="PAYAUTH-", description="付款授权码")
    person_id: str = field(index=True, rls_tag=True, description="授权自然人编号")
    merchant_hint: str = field(default="", description="预期商户备注（可选）")
    authorized_amount: Decimal = field(description="授权最高额度（元）")
    spent_amount: Decimal = field(default=Decimal("0.00"), description="累计已扣减金额（元）")
    status: str = field(
        default="ACTIVE",
        choices=("ACTIVE", "EXHAUSTED", "REVOKED"),
        choice_labels={"ACTIVE": "有效可用", "EXHAUSTED": "额度已用完", "REVOKED": "已主动撤销"},
        index=True,
        description="授权码状态",
    )

    @action(roles=("NaturalPersonRole", "PersonRegistrySteward", "admin"), description="撤销付款码：立即作废该消费付款授权码，防止继续扣款。")
    def revoke(self) -> None:
        if self.status != "ACTIVE":
            raise InvariantError(f"付款授权码 {self.auth_code} 当前非有效可用状态，无需撤销", code="PAYMENT_AUTH_NOT_ACTIVE")
        self.status = "REVOKED"


@mod_np.entity(kind="ledger")
class PersonPeriodLedger(Entity):
    """自然人分期收支、劳动与效用结算台账。"""

    record_id: str = field(primary_key=True, description="分期记录编号（person_id::P{period}）")
    person_id: str = field(index=True, rls_tag=True, description="自然人唯一编号")
    period: int = field(index=True, description="仿真周期号")
    labor_hours: Decimal = field(default=Decimal("0.00"), description="本期实际工时")
    leisure_hours: Decimal = field(default=Decimal("0.00"), description="本期闲暇工时")
    wage_income: Decimal = field(default=Decimal("0.00"), description="本期实收工资")
    dividend_income: Decimal = field(default=Decimal("0.00"), description="本期实收股息")
    welfare_income: Decimal = field(default=Decimal("0.00"), description="本期实收福利转移支付")
    tax_paid: Decimal = field(default=Decimal("0.00"), description="本期实缴个税")
    consumption_qty: Decimal = field(default=Decimal("0.00"), description="本期消费实物量")
    consumption_spend: Decimal = field(default=Decimal("0.00"), description="本期消费支出")
    realized_utility: Decimal = field(default=Decimal("0.0000"), description="本期实现效用")
    survival_breached: bool = field(default=False, description="是否跌破生存底线")


def build_natural_person_objective(person: NaturalPerson) -> PersonObjectiveSpec:
    """Compile a ``NaturalPerson`` record into its pure-PIM ``PersonObjectiveSpec``."""
    return PersonObjectiveSpec(
        objective_id=f"life:{person.person_id}",
        survival_floor=SurvivalFloorSpec(min_consumption_qty=person.survival_floor),
        crra_gamma=person.crra_gamma,
        leisure_weight=person.leisure_weight,
        wealth_weight=person.wealth_weight,
        loss_aversion_lambda=person.loss_aversion,
        max_hours_per_period=person.max_hours_per_period,
    )


@natural_person.invariant(
    code="PERSON_BALANCE_SHEET_CONSERVATION",
    description="自然人复式资产负债表恒等式与非负现金红线（net_worth == deposit + equity + bond - loan）",
)
def check_person_balance_sheet_conservation(tx: ReadContext) -> None:
    for bs in tx.query(PersonBalanceSheet):
        if bs.deposit_balance < Decimal("0.00"):
            raise InvariantError(
                f"自然人 {bs.person_id} 存款余额 {bs.deposit_balance} 不得为负",
                code="PERSON_NEGATIVE_DEPOSIT",
            )
        if bs.loan_principal < Decimal("0.00") or bs.bond_holding_value < Decimal("0.00"):
            raise InvariantError(
                f"自然人 {bs.person_id} 贷款本金或国债面值不得为负",
                code="PERSON_NEGATIVE_POSITION",
            )
        expected_nw = _q2(bs.deposit_balance + bs.equity_market_value + bs.bond_holding_value - bs.loan_principal)
        if bs.net_worth != expected_nw:
            raise InvariantError(
                f"自然人 {bs.person_id} 资产负债表失衡：net_worth={bs.net_worth} != 期望 {expected_nw}",
                code="PERSON_BALANCE_SHEET_CONSERVATION",
            )


@natural_person.invariant(
    code="PERSON_EQUITY_BOUNDS",
    description="自然人单企业持股万分比必须在 [0, 10000] 区间内且单价非负",
)
def check_person_equity_bounds(tx: ReadContext) -> None:
    for pos in tx.query(PersonEquityPosition):
        if pos.shares_bps < 0 or pos.shares_bps > 10000:
            raise InvariantError(
                f"自然人 {pos.person_id} 持有 {pos.issuer_org} 股份 {pos.shares_bps} bps 越界",
                code="PERSON_EQUITY_BOUNDS",
            )
        if pos.avg_cost_price < Decimal("0.00") or pos.last_market_price < Decimal("0.00"):
            raise InvariantError(
                f"自然人 {pos.person_id} 股票持仓价格不得为负",
                code="PERSON_EQUITY_NEGATIVE_PRICE",
            )


@natural_person.invariant(
    code="PERSON_PAYMENT_AUTH_CONSERVATION",
    description="个人付款授权码红线：授权额度必须大于零，且已用金额非负且不得超过授权额度",
)
def check_person_payment_auth_conservation(tx: ReadContext) -> None:
    for auth in tx.query(PersonPaymentAuth):
        if _q2(auth.authorized_amount) <= Decimal("0.00"):
            raise InvariantError(
                f"付款授权码 {auth.auth_code} 授权额度必须大于零",
                code="INVALID_PAYMENT_AUTH_LIMIT",
            )
        if _q2(auth.spent_amount) < Decimal("0.00") or _q2(auth.spent_amount) > _q2(auth.authorized_amount):
            raise InvariantError(
                f"付款授权码 {auth.auth_code} 已扣金额 {auth.spent_amount} 越界（授权上限 {auth.authorized_amount}）",
                code="PAYMENT_AUTH_LIMIT_EXCEEDED",
            )


@natural_person.invariant(
    code="PERSON_PERIOD_LEDGER_NON_NEGATIVE",
    description="自然人分期工时、消费与收支台账核心流量不得为负",
)
def check_person_period_ledger_non_negative(tx: ReadContext) -> None:
    for rec in tx.query(PersonPeriodLedger):
        if (
            rec.labor_hours < Decimal("0")
            or rec.leisure_hours < Decimal("0")
            or rec.consumption_qty < Decimal("0")
            or rec.consumption_spend < Decimal("0")
        ):
            raise InvariantError(
                f"自然人分期台账 {rec.record_id} 存在非法负值流量",
                code="PERSON_PERIOD_LEDGER_NON_NEGATIVE",
            )


@mod_np.service
class NaturalPersonService(Service):
    """自然人资产负债、持股交易、跨世界企业上岗与分期效用结算核心服务。"""

    @op(roles=("PersonRegistrySteward", "admin"), description="登记新自然人并初始化个人复式资产负债表")
    def register_person(
        self,
        tx: TxContext,
        person_id: Annotated[str, field(description="自然人编号")],
        full_name: Annotated[str, field(description="自然人姓名")],
        skill_tier: Annotated[
            str,
            field(
                default="general",
                choices=("general", "skilled", "engineer", "executive"),
                choice_labels={"general": "普工", "skilled": "技工", "engineer": "工程师", "executive": "高管"},
                description="技能等级",
            ),
        ] = "general",
        initial_deposit: Annotated[Decimal, field(default=Decimal("0.00"), description="期初存款（元）")] = Decimal("0.00"),
        survival_floor: Annotated[Decimal, field(default=Decimal("1.00"), description="单期最低生存消费量")] = Decimal("1.00"),
        crra_gamma: Annotated[Decimal, field(default=Decimal("1.50"), description="风险厌恶系数")] = Decimal("1.50"),
        leisure_weight: Annotated[Decimal, field(default=Decimal("0.65"), description="闲暇偏好权重")] = Decimal("0.65"),
        wealth_weight: Annotated[Decimal, field(default=Decimal("0.35"), description="财富偏好权重")] = Decimal("0.35"),
        loss_aversion: Annotated[Decimal, field(default=Decimal("2.00"), description="损失厌恶系数")] = Decimal("2.00"),
        max_hours_per_period: Annotated[Decimal, field(default=Decimal("160.00"), description="单期最大可用工时")] = Decimal("160.00"),
    ) -> str:
        if tx.get(NaturalPerson, person_id) is not None:
            raise InvariantError(f"自然人 {person_id} 已登记", code="PERSON_ALREADY_EXISTS")
        dep = _q2(initial_deposit)
        if dep < Decimal("0.00"):
            raise InvariantError("初始存款不得为负", code="PERSON_NEGATIVE_DEPOSIT")
        tx.add(
            NaturalPerson(
                person_id=person_id,
                full_name=full_name,
                skill_tier=skill_tier,
                survival_floor=_q2(survival_floor),
                crra_gamma=_q2(crra_gamma),
                leisure_weight=_q2(leisure_weight),
                wealth_weight=_q2(wealth_weight),
                loss_aversion=_q2(loss_aversion),
                max_hours_per_period=_q2(max_hours_per_period),
                status="active",
            )
        )
        tx.add(
            PersonBalanceSheet(
                person_id=person_id,
                full_name=full_name,
                deposit_balance=dep,
                equity_market_value=Decimal("0.00"),
                bond_holding_value=Decimal("0.00"),
                loan_principal=Decimal("0.00"),
                net_worth=dep,
                cumulative_utility=Decimal("0.0000"),
            )
        )
        return person_id

    @op(roles=("NaturalPersonRole", "PersonRegistrySteward", "admin"), description="登记工资、股息或福利存款入账")
    def credit_income(
        self,
        tx: TxContext,
        person_id: Annotated[Ref[NaturalPerson], field(description="自然人")],
        amount: Annotated[Decimal, field(description="入账金额（元）")],
        income_kind: Annotated[
            str,
            field(
                default="wage",
                choices=("wage", "dividend", "welfare", "interest", "other"),
                choice_labels={"wage": "工资收入", "dividend": "股息分红", "welfare": "福利补贴", "interest": "利息收入", "other": "其他收入"},
                description="收入类型",
            ),
        ] = "wage",
    ) -> Decimal:
        amt = _q2(amount)
        if amt <= Decimal("0.00"):
            raise InvariantError("入账金额必须为正", code="NON_POSITIVE_AMOUNT")
        if income_kind not in ("wage", "dividend", "welfare", "interest", "other"):
            raise InvariantError(f"未知收入类型 {income_kind!r}", code="UNKNOWN_INCOME_KIND")
        bs = tx.require(PersonBalanceSheet, person_id)
        bs.deposit_balance = _q2(bs.deposit_balance + amt)
        _recompute_balance_sheet(tx, bs)
        return bs.deposit_balance

    @op(roles=("NaturalPersonRole", "PersonRegistrySteward", "admin"), description="支付个人消费或缴纳税款")
    def debit_expense(
        self,
        tx: TxContext,
        person_id: Annotated[Ref[NaturalPerson], field(description="自然人")],
        amount: Annotated[Decimal, field(description="支出金额（元）")],
    ) -> Decimal:
        amt = _q2(amount)
        if amt <= Decimal("0.00"):
            raise InvariantError("扣款金额必须为正", code="NON_POSITIVE_AMOUNT")
        bs = tx.require(PersonBalanceSheet, person_id)
        if bs.deposit_balance < amt:
            raise InvariantError(
                f"自然人 {person_id} 存款余额 {bs.deposit_balance} 不足支付 {amt}",
                code="INSUFFICIENT_PERSON_DEPOSIT",
            )
        bs.deposit_balance = _q2(bs.deposit_balance - amt)
        _recompute_balance_sheet(tx, bs)
        return bs.deposit_balance

    @op(roles=("NaturalPersonRole", "PersonRegistrySteward", "admin"), description="买入企业股票并原子扣减个人存款")
    def buy_equity(
        self,
        tx: TxContext,
        person_id: Ref[NaturalPerson],
        issuer_org: str,
        shares_bps: int,
        unit_price: Decimal,
    ) -> str:
        if shares_bps <= 0 or shares_bps > 10000:
            raise InvariantError("买入股份必须位于 1~10000 bps", code="INVALID_SHARE_QTY")
        px = _q2(unit_price)
        if px <= Decimal("0.00"):
            raise InvariantError("股票成交单价必须为正", code="INVALID_SHARE_PRICE")
        cost = _q2(Decimal(shares_bps) * px)
        bs = tx.require(PersonBalanceSheet, person_id)
        if bs.deposit_balance < cost:
            raise InvariantError(
                f"自然人 {person_id} 存款 {bs.deposit_balance} 不足认购/买入股票总价 {cost}",
                code="INSUFFICIENT_PERSON_DEPOSIT",
            )
        bs.deposit_balance = _q2(bs.deposit_balance - cost)
        pkey = _equity_pos_key(person_id, issuer_org)
        pos = tx.get(PersonEquityPosition, pkey)
        if pos is None:
            tx.add(
                PersonEquityPosition(
                    position_key=pkey,
                    person_id=person_id,
                    issuer_org=issuer_org,
                    shares_bps=shares_bps,
                    avg_cost_price=px,
                    last_market_price=px,
                )
            )
        else:
            new_shares = pos.shares_bps + shares_bps
            total_cost = _q2(Decimal(pos.shares_bps) * pos.avg_cost_price + cost)
            pos.shares_bps = new_shares
            pos.avg_cost_price = _q2(total_cost / Decimal(new_shares))
            pos.last_market_price = px
        _recompute_balance_sheet(tx, bs)
        return pkey

    @op(roles=("NaturalPersonRole", "PersonRegistrySteward", "admin"), description="卖出企业股票并原子增加个人存款")
    def sell_equity(
        self,
        tx: TxContext,
        person_id: Ref[NaturalPerson],
        issuer_org: str,
        shares_bps: int,
        unit_price: Decimal,
    ) -> Decimal:
        if shares_bps <= 0:
            raise InvariantError("卖出股份必须大于 0", code="INVALID_SHARE_QTY")
        px = _q2(unit_price)
        if px < Decimal("0.00"):
            raise InvariantError("卖出单价不得为负", code="INVALID_SHARE_PRICE")
        pkey = _equity_pos_key(person_id, issuer_org)
        pos = tx.require(PersonEquityPosition, pkey)
        if pos.shares_bps < shares_bps:
            raise InvariantError(
                f"自然人 {person_id} 持有 {issuer_org} 股份 {pos.shares_bps} bps 不足卖出 {shares_bps} bps",
                code="INSUFFICIENT_SHARES",
            )
        proceeds = _q2(Decimal(shares_bps) * px)
        pos.shares_bps -= shares_bps
        pos.last_market_price = px
        bs = tx.require(PersonBalanceSheet, person_id)
        bs.deposit_balance = _q2(bs.deposit_balance + proceeds)
        _recompute_balance_sheet(tx, bs)
        return proceeds

    @op(roles=("PersonRegistrySteward", "admin"), description="按交易所最新市价重估自然人持股市值（破产清零传 0）")
    def mark_equity_to_market(
        self,
        tx: TxContext,
        person_id: Ref[NaturalPerson],
        issuer_org: str,
        market_price: Decimal,
        wipe_shares: bool = False,
    ) -> Decimal:
        px = _q2(market_price)
        if px < Decimal("0.00"):
            raise InvariantError("市价不得为负", code="INVALID_SHARE_PRICE")
        pkey = _equity_pos_key(person_id, issuer_org)
        pos = tx.get(PersonEquityPosition, pkey)
        bs = tx.require(PersonBalanceSheet, person_id)
        if pos is not None:
            pos.last_market_price = px
            if wipe_shares:
                pos.shares_bps = 0
                pos.last_market_price = Decimal("0.00")
        _recompute_balance_sheet(tx, bs)
        return bs.net_worth

    @op(roles=("NaturalPersonRole", "PersonRegistrySteward", "admin"), description="向银行借款（存款与贷款负债同步增加，净资产守恒）")
    def borrow_loan(
        self,
        tx: TxContext,
        person_id: Ref[NaturalPerson],
        principal: Decimal,
    ) -> Decimal:
        amt = _q2(principal)
        if amt <= Decimal("0.00"):
            raise InvariantError("借款本金必须为正", code="NON_POSITIVE_AMOUNT")
        bs = tx.require(PersonBalanceSheet, person_id)
        bs.deposit_balance = _q2(bs.deposit_balance + amt)
        bs.loan_principal = _q2(bs.loan_principal + amt)
        _recompute_balance_sheet(tx, bs)
        return bs.loan_principal

    @op(roles=("NaturalPersonRole", "PersonRegistrySteward", "admin"), description="偿还银行贷款本金与利息")
    def repay_loan(
        self,
        tx: TxContext,
        person_id: Ref[NaturalPerson],
        principal: Decimal,
        interest: Decimal = Decimal("0.00"),
    ) -> Decimal:
        p_amt = _q2(principal)
        i_amt = _q2(interest)
        if p_amt < Decimal("0.00") or i_amt < Decimal("0.00") or (p_amt + i_amt) <= Decimal("0.00"):
            raise InvariantError("还款金额非法", code="NON_POSITIVE_AMOUNT")
        bs = tx.require(PersonBalanceSheet, person_id)
        if bs.loan_principal < p_amt:
            raise InvariantError("偿还本金超出剩余贷款负债", code="OVER_REPAYMENT")
        total = _q2(p_amt + i_amt)
        if bs.deposit_balance < total:
            raise InvariantError(
                f"自然人 {person_id} 存款 {bs.deposit_balance} 不足偿还本息 {total}",
                code="INSUFFICIENT_PERSON_DEPOSIT",
            )
        bs.deposit_balance = _q2(bs.deposit_balance - total)
        bs.loan_principal = _q2(bs.loan_principal - p_amt)
        _recompute_balance_sheet(tx, bs)
        return bs.loan_principal

    @op(roles=("PersonRegistrySteward", "admin"), description="建立自然人到雇主企业世界模型实例的上岗绑定关系")
    def bind_employment(
        self,
        tx: TxContext,
        person_id: Ref[NaturalPerson],
        employer_org: str,
        bound_role: str,
        wage_rate: Decimal,
        contracted_hours: Decimal = Decimal("80.00"),
        binding_id: str = "",
    ) -> str:
        person = tx.require(NaturalPerson, person_id)
        if person.status == "archived":
            raise InvariantError(f"自然人 {person_id} 已注销，不可上岗", code="PERSON_ARCHIVED")
        lid = _employment_link_key(person_id, employer_org, bound_role)
        existing = tx.get(PersonEmploymentLink, lid)
        if existing is not None and existing.status == "active":
            existing.wage_rate = _q2(wage_rate)
            existing.contracted_hours = _q2(contracted_hours)
            if binding_id:
                existing.binding_id = str(binding_id)
            return lid
        # If previously laid_off/resigned/terminated, allocate versioned rehire link id
        if existing is not None:
            seq = len(tx.query(PersonEmploymentLink, person_id=person_id)) + 1
            lid = f"{lid}::{seq}"
        tx.add(
            PersonEmploymentLink(
                link_id=lid,
                binding_id=str(binding_id or ""),
                person_id=person_id,
                employer_org=employer_org,
                bound_role=bound_role,
                wage_rate=_q2(wage_rate),
                contracted_hours=_q2(contracted_hours),
                status="active",
            )
        )
        return lid

    @op(roles=("NaturalPersonRole", "PersonRegistrySteward", "admin"), description="登记自然人当期收支、劳动与效用核算")
    def settle_period_utility(
        self,
        tx: TxContext,
        person_id: Ref[NaturalPerson],
        period: int,
        labor_hours: Decimal,
        consumption_qty: Decimal,
        consumption_spend: Decimal,
        price_level: Decimal = Decimal("1.00"),
        wage_income: Decimal = Decimal("0.00"),
        dividend_income: Decimal = Decimal("0.00"),
        welfare_income: Decimal = Decimal("0.00"),
        tax_paid: Decimal = Decimal("0.00"),
        delta_real_wealth: Decimal = Decimal("0.00"),
        perceived_unemployment_rate: Decimal = Decimal("0.00"),
    ) -> str:
        person = tx.require(NaturalPerson, person_id)
        bs = tx.require(PersonBalanceSheet, person_id)
        obj = build_natural_person_objective(person)
        px = max(Decimal("0.01"), Decimal(str(price_level)))
        real_nw = _q2(bs.net_worth / px)
        ev = obj.evaluate(
            consumption_qty=consumption_qty,
            labor_hours=labor_hours,
            real_net_worth=real_nw,
            delta_real_wealth=delta_real_wealth,
            expected_inflation=person.inflation_expectation,
            perceived_unemployment_rate=perceived_unemployment_rate,
            bankrupt=(person.status == "insolvent"),
        )
        leisure = max(Decimal("0.00"), _q2(person.max_hours_per_period - Decimal(str(labor_hours))))
        rid = f"{person_id}::P{period}"
        if tx.get(PersonPeriodLedger, rid) is not None:
            raise InvariantError(f"自然人 {person_id} 第 {period} 期效用台账已结算", code="PERIOD_ALREADY_SETTLED")
        tx.add(
            PersonPeriodLedger(
                record_id=rid,
                person_id=person_id,
                period=period,
                labor_hours=_q2(labor_hours),
                leisure_hours=leisure,
                wage_income=_q2(wage_income),
                dividend_income=_q2(dividend_income),
                welfare_income=_q2(welfare_income),
                tax_paid=_q2(tax_paid),
                consumption_qty=_q2(consumption_qty),
                consumption_spend=_q2(consumption_spend),
                realized_utility=ev.total_utility,
                survival_breached=ev.survival_breached,
            )
        )
        bs.cumulative_utility = _q4(bs.cumulative_utility + ev.total_utility)
        return rid

    @op(roles=("NaturalPersonRole", "PersonRegistrySteward", "admin"), description="签发消费付款码：生成限额授权码供外部商户经跨世界中继安全扣款")
    def issue_payment_auth(
        self,
        tx: TxContext,
        authorized_amount: Annotated[Decimal, field(default=Decimal("100.00"), description="授权最高额度（元，须大于零）")] = Decimal("100.00"),
        merchant_hint: Annotated[str, field(default="", description="适用商户备注（可选，如 巷口极简咖啡店）")] = "",
        person_id: Annotated[str, field(default="", description="自然人编号（本人操作可留空自动识别）")] = "",
    ) -> dict[str, str]:
        actor_pid = tx.actor.actor_id[len("person:") :].strip() if tx.actor.actor_id.startswith("person:") else ""
        req_pid = str(person_id or "").strip()
        if actor_pid:
            if req_pid and req_pid != actor_pid:
                raise InvariantError("自然人只能为本人签发消费付款授权码，严禁代他人签发", code="FORBIDDEN_OTHER_PERSON_AUTH")
            eff_pid = actor_pid
        else:
            eff_pid = req_pid
        if not eff_pid:
            raise InvariantError("请提供自然人编号", code="PERSON_ID_REQUIRED")
        person = tx.require(NaturalPerson, eff_pid)
        if person.status != "active":
            raise InvariantError(f"自然人 {eff_pid} 当前非正常存续状态，禁止签发付款授权码", code="PERSON_NOT_ACTIVE")
        limit_amt = _q2(authorized_amount)
        if limit_amt <= Decimal("0.00"):
            raise InvariantError("付款授权额度必须大于零", code="INVALID_PAYMENT_AUTH_LIMIT")
        code = tx.generate_id(PersonPaymentAuth)
        tx.add(
            PersonPaymentAuth(
                auth_code=code,
                person_id=eff_pid,
                merchant_hint=str(merchant_hint or "").strip(),
                authorized_amount=limit_amt,
                spent_amount=Decimal("0.00"),
                status="ACTIVE",
            )
        )
        return {
            "付款授权码": code,
            "自然人编号": eff_pid,
            "授权额度（元）": f"{limit_amt:.2f}",
            "状态": "有效可用",
        }

    @op(roles=("admin",), description="按有效付款授权码原子核销并扣减自然人个人存款（由跨世界中继验权后调用）")
    def consume_payment_auth(
        self,
        tx: TxContext,
        person_id: Annotated[str, field(description="付款自然人编号")],
        payment_auth_code: Annotated[str, field(description="个人消费付款授权码")],
        amount: Annotated[Decimal, field(description="本次实付扣款金额（元）")],
    ) -> dict[str, str]:
        pid = str(person_id or "").strip()
        code = str(payment_auth_code or "").strip()
        amt = _q2(amount)
        if amt <= Decimal("0.00"):
            raise InvariantError("扣款金额必须大于零", code="NON_POSITIVE_AMOUNT")
        person = tx.get(NaturalPerson, pid)
        if person is None or person.status != "active":
            raise InvariantError(f"自然人 {pid} 不存在或非正常存续状态", code="PERSON_NOT_ACTIVE")
        auth = tx.get(PersonPaymentAuth, code)
        if auth is None or auth.person_id != pid:
            raise InvariantError(f"付款授权码「{code}」不存在或与自然人 {pid} 不匹配", code="PAYMENT_AUTH_INVALID")
        if auth.status != "ACTIVE":
            raise InvariantError(f"付款授权码「{code}」已失效或已撤销，拒绝扣款", code="PAYMENT_AUTH_REVOKED")
        remaining = _q2(auth.authorized_amount - auth.spent_amount)
        if amt > remaining:
            raise InvariantError(
                f"付款授权码「{code}」剩余可用额度 {remaining:.2f} 元不足支付 {amt:.2f} 元",
                code="PAYMENT_AUTH_LIMIT_EXCEEDED",
            )
        bs = tx.require(PersonBalanceSheet, pid)
        if _q2(bs.deposit_balance) < amt:
            raise InvariantError(
                f"自然人 {pid} 存款余额 {bs.deposit_balance:.2f} 元不足支付 {amt:.2f} 元",
                code="INSUFFICIENT_PERSON_DEPOSIT",
            )
        bs.deposit_balance = _q2(bs.deposit_balance - amt)
        _recompute_balance_sheet(tx, bs)
        auth.spent_amount = _q2(auth.spent_amount + amt)
        if auth.spent_amount >= auth.authorized_amount:
            auth.status = "EXHAUSTED"
        return {
            "付款授权码": auth.auth_code,
            "自然人编号": pid,
            "实扣金额（元）": f"{amt:.2f}",
            "扣后存款余额（元）": f"{bs.deposit_balance:.2f}",
            "扣后净资产（元）": f"{bs.net_worth:.2f}",
            "授权码剩余额度（元）": f"{_q2(auth.authorized_amount - auth.spent_amount):.2f}",
        }

    @op(
        readonly=True,
        kpi=True,
        kpi_unit="元",
        kpi_entity=PersonBalanceSheet,
        roles=("NaturalPersonRole",),
    )
    def kpi_person_deposit(self, ctx: ReadContext) -> Decimal:
        """个人存款余额：本人银行活期存款实时余额。"""
        return sum((_q2(bs.deposit_balance) for bs in ctx.query(PersonBalanceSheet)), Decimal("0.00"))

    @op(
        readonly=True,
        kpi=True,
        kpi_unit="元",
        kpi_entity=PersonBalanceSheet,
        roles=("NaturalPersonRole",),
    )
    def kpi_person_net_worth(self, ctx: ReadContext) -> Decimal:
        """个人净资产：存款加持股与国债市值扣除贷款负债后的净值。"""
        return sum((_q2(bs.net_worth) for bs in ctx.query(PersonBalanceSheet)), Decimal("0.00"))

    @op(
        readonly=True,
        kpi=True,
        kpi_unit="家",
        kpi_entity=PersonEmploymentLink,
        roles=("NaturalPersonRole",),
    )
    def kpi_active_employments(self, ctx: ReadContext) -> int:
        """在岗雇主数：当前处于在岗履职状态的跨世界聘任关系数。"""
        return sum(1 for _ in ctx.query(PersonEmploymentLink, status="active"))

    @op(
        readonly=True,
        kpi=True,
        kpi_unit="个",
        kpi_entity=PersonPaymentAuth,
        roles=("NaturalPersonRole",),
    )
    def kpi_active_payment_auths(self, ctx: ReadContext) -> int:
        """有效付款码：本人当前仍有效可用的消费付款授权码数量。"""
        return sum(1 for _ in ctx.query(PersonPaymentAuth, status="ACTIVE"))

    @op(
        readonly=True,
        kpi=True,
        kpi_unit="人",
        kpi_entity=NaturalPerson,
        roles=("PersonRegistrySteward",),
    )
    def kpi_registered_persons(self, ctx: ReadContext) -> int:
        """登记自然人数：当前正常存续的自然人主权档案总数。"""
        return sum(1 for _ in ctx.query(NaturalPerson, status="active"))

    @op(
        readonly=True,
        kpi=True,
        kpi_unit="条",
        kpi_entity=PersonEmploymentLink,
        roles=("PersonRegistrySteward",),
    )
    def kpi_society_active_employments(self, ctx: ReadContext) -> int:
        """全社会在岗聘任：当前跨世界处于在岗履职状态的聘任关系总数。"""
        return sum(1 for _ in ctx.query(PersonEmploymentLink, status="active"))

    @op(
        readonly=True,
        roles=("PersonalReceptionRole", "NaturalPersonRole", "PersonRegistrySteward", "admin"),
        description="查询本自然人对外可公开的身份名片与在职岗位（严格不包含存款、持股或借贷隐私）",
    )
    def get_public_profile(self, ctx: ReadContext) -> dict[str, object]:
        persons = ctx.query(NaturalPerson)
        if not persons:
            return {"status": "not_found"}
        if len(persons) > 1 and not ctx.actor.rls_tags:
            return {"status": "ambiguous_scope"}
        p = persons[0]
        links = ctx.query(PersonEmploymentLink, person_id=p.person_id, status="active")
        return {
            "person_id": str(p.person_id),
            "full_name": str(p.full_name),
            "skill_tier": str(p.skill_tier),
            "status": str(p.status),
            "active_employers": [
                {"employer_org": str(lk.employer_org), "bound_role": str(lk.bound_role)}
                for lk in links
            ],
        }


@mod_np.role(public=True, label="个人私聊与洽谈")
class PersonalReceptionRole(Role):
    """自然人对外私聊、朋友交流与聘任洽谈窗口（严格处于自然人自身上下文，严禁泄露存款、持股与借贷隐私，亦无法触达任何雇主企业后台）。"""

    allowed_actions = ()
    allowed_readonly_services = ("NaturalPersonService.get_public_profile",)
    staff_roles = ("NaturalPersonRole",)

    @sop(trigger="收到朋友私聊、合作询问或企业聘任洽谈消息时")
    def handle_personal_message(self) -> str:
        """1. 你正以该自然人本人的个人身份（自然人上下文）与对方私聊，严禁代表任何雇主企业办理业务或承诺企业事项；
        2. 每次涉及自我介绍、姓名、技能等级、当前是否在职或在哪家单位工作时，必须先重新调用 get_public_profile 查询实时对外公开名片，严禁沿用先前历史对话中的旧在职状态；若当前无在职雇主，如实说明目前已离职/待业；
        3. 严格保护个人财务隐私：任何情况下均不得透露或编造个人存款余额、股票持仓、借贷负债、净资产或工资数额；
        4. 语气自然礼貌；若对方询问某企业的具体柜台业务，明确提示对方前往该企业的对外柜台办理。"""


@mod_np.role(label="自然人自主岗")
class NaturalPersonRole(Role):
    """自然人自主管理个人存款、持股、消费、借贷、辞职与效用核算的受控岗位。"""

    allowed_actions = (
        NaturalPerson.update_inflation_expectation,
        PersonEmploymentLink.resign,
        PersonPaymentAuth.revoke,
        NaturalPersonService.issue_payment_auth,
        NaturalPersonService.credit_income,
        NaturalPersonService.debit_expense,
        NaturalPersonService.buy_equity,
        NaturalPersonService.sell_equity,
        NaturalPersonService.borrow_loan,
        NaturalPersonService.repay_loan,
        NaturalPersonService.settle_period_utility,
    )

    @sop(trigger="每期个人资产配置、消费决策与企业上岗权衡")
    def manage_personal_life(self) -> str:
        """1. 优先保障当期生存底线消费与到期贷款还本付息；
        2. 依据个人风险厌恶、边际效用递减与通胀/失业预期权衡消费、存款与股票配置；
        3. 若在雇主企业上岗，须同时严格遵守雇主岗位 @sop 并在不满意时决定继续在岗或主动辞职。"""

    @objective(
        goal="跨期效用最大化（保障刚性生存底线，权衡实物消费、闲暇与实际净财富并规避资产回撤与破产）",
        metric="cumulative_utility",
        mode="utility",
    )
    def personal_life_objective(self) -> str:
        """意志律目标函数：在个人存款与在岗工时约束内最大化 U(消费, 闲暇, 实际净财富) - 损失厌恶惩罚 - 生存/破产惩罚；
        低净值时消费边际效用最高，高净值或通缩/失业危机时预防性现金储蓄与闲暇偏好显著抬升。"""


@mod_np.role(label="人口与主权档案管理员")
class PersonRegistrySteward(Role):
    """负责自然人登记开户、雇主上岗绑定/裁员停岗及交易所收盘市价重估。"""

    rls_unscoped = True
    allowed_actions = (
        NaturalPerson.update_inflation_expectation,
        NaturalPerson.mark_insolvent,
        NaturalPerson.rehabilitate,
        NaturalPerson.archive,
        PersonEmploymentLink.lay_off,
        PersonEmploymentLink.terminate,
        PersonPaymentAuth.revoke,
        NaturalPersonService.register_person,
        NaturalPersonService.issue_payment_auth,
        NaturalPersonService.credit_income,
        NaturalPersonService.debit_expense,
        NaturalPersonService.buy_equity,
        NaturalPersonService.sell_equity,
        NaturalPersonService.mark_equity_to_market,
        NaturalPersonService.borrow_loan,
        NaturalPersonService.repay_loan,
        NaturalPersonService.bind_employment,
        NaturalPersonService.settle_period_utility,
    )

    @sop(trigger="自然人开户、雇佣关系变更与收盘估值重算")
    def administer_registry(self) -> str:
        """核验自然人唯一身份并维护个人复式资产负债表与跨世界企业上岗生命周期。"""


__all__ = [
    "natural_person",
    "NaturalPerson",
    "PersonBalanceSheet",
    "PersonEquityPosition",
    "PersonEmploymentLink",
    "PersonPaymentAuth",
    "PersonPeriodLedger",
    "NaturalPersonService",
    "NaturalPersonRole",
    "PersonalReceptionRole",
    "PersonRegistrySteward",
    "build_natural_person_objective",
]
