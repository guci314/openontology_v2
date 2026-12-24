"""OpenOntology Standard Library — L1 Endogenous Credit Banking & Central Bank Pack (``credit_banking``).

Pure PIM (ZERO SQLAlchemy / ZERO Runtime coupling) implementing RFC-0008 §3.1:
* ``CentralBankBalanceSheet`` -- Base money (M0), policy rate, CAR/RRR floors, sovereign bonds, CB lending.
* ``CommercialBankLedger``    -- Strict double-entry commercial bank balance sheet where
  **loans create deposits (M2 expands)** and **principal repayments destroy deposits (M2 contracts)**,
  while loan defaults erode bank equity and naturally trigger CAR-constrained credit crunches.
* ``CustomerDepositAccount``  -- Per-owner deposit balances strictly conserved 1:1 against
  ``CommercialBankLedger.customer_deposits`` (zero penny leakage mathematically guaranteed!).
* ``BankLoanContract``        -- Governed loan lifecycle (``active -> repaid | defaulted``).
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
from .party_catalog import party_catalog


def _q2(val: Decimal | int | float) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _q4(val: Decimal | int | float) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


credit_banking = Ontology(
    "std_credit_banking",
    description="标准双层银行与内生货币创造（Central Bank + Commercial Bank）：贷款创造存款 M2、资本充足率约束、坏账核销与央行 QE",
    extends=(party_catalog,),
)

mod_cb = credit_banking.module(
    "credit_banking",
    label="双层银行与内生货币",
    description="央行基础货币与利率政策、商业银行复式资产负债表、贷款派生 M2 与违约核销闭环",
)


@mod_cb.entity(kind="ledger")
class CentralBankBalanceSheet(Entity):
    """中央银行复式资产负债表：sovereign_bonds_held + cb_lending_to_banks == base_money_supply + cb_equity。"""

    cb_id: str = field(primary_key=True, description="央行编号")
    policy_rate: Decimal = field(default=Decimal("0.0300"), description="基准政策利率")
    min_car_ratio: Decimal = field(default=Decimal("0.0800"), description="最低资本充足率 CAR 红线")
    min_reserve_ratio: Decimal = field(default=Decimal("0.1000"), description="法定存款准备金率 RRR")
    sovereign_bonds_held: Decimal = field(default=Decimal("0.00"), description="央行持有国债资产")
    cb_lending_to_banks: Decimal = field(default=Decimal("0.00"), description="央行对商业银行再贷款资产")
    base_money_supply: Decimal = field(default=Decimal("0.00"), description="基础货币 M0（商行准备金负债）")
    cb_equity: Decimal = field(default=Decimal("0.00"), description="央行自有资本金")


@mod_cb.entity(kind="ledger")
class CommercialBankLedger(Entity):
    """商业银行复式资产负债表：reserves + loans_outstanding + sovereign_bonds == customer_deposits + cb_borrowing + bank_equity。"""

    bank_id: str = field(primary_key=True, description="商业银行编号")
    cb_id: Ref[CentralBankBalanceSheet] = field(index=True, description="所属中央银行")
    reserves: Decimal = field(default=Decimal("0.00"), description="央行存款准备金资产")
    loans_outstanding: Decimal = field(default=Decimal("0.00"), description="各项贷款余额资产")
    sovereign_bonds: Decimal = field(default=Decimal("0.00"), description="持有主权国债资产")
    customer_deposits: Decimal = field(default=Decimal("0.00"), description="全社会客户存款负债（广义货币 M2）")
    cb_borrowing: Decimal = field(default=Decimal("0.00"), description="向央行再贷款负债")
    bank_equity: Decimal = field(default=Decimal("0.00"), description="商业银行所有者权益")
    cumulative_npl_writeoffs: Decimal = field(default=Decimal("0.00"), description="累计核销不良贷款总额")


@mod_cb.entity(kind="ledger")
class CustomerDepositAccount(Entity):
    """全社会客户存款明细户：全体余额之和严格等于商业银行 customer_deposits（广义货币 M2）。"""

    account_id: str = field(primary_key=True, description="存款账号")
    bank_id: Ref[CommercialBankLedger] = field(index=True, description="开户商业银行")
    owner_id: str = field(index=True, description="户主编号")
    owner_kind: str = field(
        default="person",
        choices=("person", "firm", "treasury", "exchange"),
        choice_labels={"person": "自然人", "firm": "企业", "treasury": "财政部", "exchange": "交易所"},
        index=True,
        description="户主类型",
    )
    balance: Decimal = field(default=Decimal("0.00"), description="活期存款余额")


@mod_cb.entity(kind="document")
class BankLoanContract(Entity):
    """商业银行信贷合同单：追踪放贷派生 M2、本息偿还回笼 M2 及违约坏账核销全生命周期。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "active": ("repaid", "defaulted"),
        "repaid": (),
        "defaulted": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "active": "正常存续",
        "repaid": "已还清",
        "defaulted": "已违约核销",
    }

    loan_id: str = field(primary_key=True, description="贷款合同编号")
    bank_id: Ref[CommercialBankLedger] = field(index=True, description="放贷商业银行")
    borrower_account_id: Ref[CustomerDepositAccount] = field(index=True, description="借款人存款账号")
    borrower_id: str = field(index=True, description="借款人编号")
    borrower_kind: str = field(
        default="firm",
        choices=("person", "firm"),
        choice_labels={"person": "自然人", "firm": "企业"},
        description="借款人类型",
    )
    principal_original: Decimal = field(description="初始贷款本金")
    principal_remaining: Decimal = field(description="剩余未还本金")
    interest_rate: Decimal = field(description="每期贷款利率")
    maturity_period: int = field(description="到期仿真周期")
    status: str = field(default="active", index=True, description="合同状态")


@credit_banking.invariant(
    code="CENTRAL_BANK_DOUBLE_ENTRY",
    description="央行复式资产负债表恒等式（国债 + 再贷款 == 基础货币 M0 + 央行权益）",
)
def check_central_bank_balance_sheet(tx: ReadContext) -> None:
    for cb in tx.query(CentralBankBalanceSheet):
        if cb.base_money_supply < Decimal("0.00") or cb.sovereign_bonds_held < Decimal("0.00") or cb.cb_lending_to_banks < Decimal("0.00"):
            raise InvariantError(f"央行 {cb.cb_id} 存在非法负资产/负基础货币", code="CENTRAL_BANK_NEGATIVE")
        assets = _q2(cb.sovereign_bonds_held + cb.cb_lending_to_banks)
        liab_eq = _q2(cb.base_money_supply + cb.cb_equity)
        if assets != liab_eq:
            raise InvariantError(
                f"央行 {cb.cb_id} 资产负债失衡：资产 {assets} != 负债权益 {liab_eq}",
                code="CENTRAL_BANK_DOUBLE_ENTRY",
            )


@credit_banking.invariant(
    code="COMMERCIAL_BANK_DOUBLE_ENTRY_AND_M2_CONSERVATION",
    description="商业银行资产负债恒等且全社会存款明细之和严格等于商业银行 M2 负债",
)
def check_commercial_bank_and_m2_conservation(tx: ReadContext) -> None:
    banks = tx.query(CommercialBankLedger)
    accts = tx.query(CustomerDepositAccount)
    by_bank: dict[str, Decimal] = {}
    for a in accts:
        if a.balance < Decimal("0.00"):
            raise InvariantError(f"客户存款账户 {a.account_id} 余额 {a.balance} 不得为负", code="NEGATIVE_DEPOSIT")
        by_bank[a.bank_id] = _q2(by_bank.get(a.bank_id, Decimal("0.00")) + a.balance)

    for b in banks:
        if (
            b.reserves < Decimal("0.00")
            or b.loans_outstanding < Decimal("0.00")
            or b.sovereign_bonds < Decimal("0.00")
            or b.customer_deposits < Decimal("0.00")
            or b.cb_borrowing < Decimal("0.00")
        ):
            raise InvariantError(f"商业银行 {b.bank_id} 存在非法负项余额", code="BANK_NEGATIVE_ENTRY")
        assets = _q2(b.reserves + b.loans_outstanding + b.sovereign_bonds)
        liab_eq = _q2(b.customer_deposits + b.cb_borrowing + b.bank_equity)
        if assets != liab_eq:
            raise InvariantError(
                f"商业银行 {b.bank_id} 复式账本失衡：资产 {assets} != 负债权益 {liab_eq}",
                code="COMMERCIAL_BANK_DOUBLE_ENTRY",
            )
        acct_sum = by_bank.get(b.bank_id, Decimal("0.00"))
        if acct_sum != b.customer_deposits:
            raise InvariantError(
                f"商业银行 {b.bank_id} 存款总账 {b.customer_deposits} != 客户明细之和 {acct_sum}（M2 守恒破坏）",
                code="M2_DEPOSIT_CONSERVATION",
            )


@mod_cb.service
class CreditBankingService(Service):
    """央行货币政策与商业银行信贷造币、划转、还贷回笼与坏账核销服务。"""

    @op(roles=("CentralBankGovernor", "admin"), description="初始化央行与商业银行双层复式账本")
    def bootstrap_banking_system(
        self,
        tx: TxContext,
        cb_id: str = "CB-1",
        bank_id: str = "BANK-1",
        initial_reserves: Decimal = Decimal("50000.00"),
        initial_bank_bonds: Decimal = Decimal("20000.00"),
        policy_rate: Decimal = Decimal("0.0300"),
        min_car_ratio: Decimal = Decimal("0.0800"),
        min_reserve_ratio: Decimal = Decimal("0.1000"),
    ) -> str:
        res = _q2(initial_reserves)
        bnd = _q2(initial_bank_bonds)
        if res <= Decimal("0.00") or bnd < Decimal("0.00"):
            raise InvariantError("初始准备金必须为正且国债非负", code="INVALID_BOOTSTRAP")
        tx.add(
            CentralBankBalanceSheet(
                cb_id=cb_id,
                policy_rate=_q4(policy_rate),
                min_car_ratio=_q4(min_car_ratio),
                min_reserve_ratio=_q4(min_reserve_ratio),
                sovereign_bonds_held=res,
                cb_lending_to_banks=Decimal("0.00"),
                base_money_supply=res,
                cb_equity=Decimal("0.00"),
            )
        )
        tx.add(
            CommercialBankLedger(
                bank_id=bank_id,
                cb_id=cb_id,
                reserves=res,
                loans_outstanding=Decimal("0.00"),
                sovereign_bonds=bnd,
                customer_deposits=Decimal("0.00"),
                cb_borrowing=Decimal("0.00"),
                bank_equity=_q2(res + bnd),
                cumulative_npl_writeoffs=Decimal("0.00"),
            )
        )
        return bank_id

    @op(roles=("CentralBankGovernor", "admin"), description="调整央行基准政策利率、资本充足率或准备金率")
    def set_monetary_policy(
        self,
        tx: TxContext,
        cb_id: Ref[CentralBankBalanceSheet],
        policy_rate: Decimal | None = None,
        min_car_ratio: Decimal | None = None,
        min_reserve_ratio: Decimal | None = None,
    ) -> Decimal:
        cb = tx.require(CentralBankBalanceSheet, cb_id)
        if policy_rate is not None:
            r = _q4(policy_rate)
            if r < Decimal("0.0000") or r > Decimal("0.5000"):
                raise InvariantError("政策利率须在 [0, 0.50] 区间", code="INVALID_POLICY_RATE")
            cb.policy_rate = r
        if min_car_ratio is not None:
            cb.min_car_ratio = _q4(min_car_ratio)
        if min_reserve_ratio is not None:
            cb.min_reserve_ratio = _q4(min_reserve_ratio)
        return cb.policy_rate

    @op(roles=("CommercialBankOfficer", "admin"), description="开立客户存款户（由银行初始注资/原始存款转入，严格守恒）")
    def open_deposit_account(
        self,
        tx: TxContext,
        bank_id: Ref[CommercialBankLedger],
        account_id: str,
        owner_id: str,
        owner_kind: str = "person",
        initial_deposit: Decimal = Decimal("0.00"),
    ) -> str:
        if tx.get(CustomerDepositAccount, account_id) is not None:
            raise InvariantError(f"存款账号 {account_id} 已存在", code="DEPOSIT_ACCOUNT_EXISTS")
        dep = _q2(initial_deposit)
        if dep < Decimal("0.00"):
            raise InvariantError("开户初始存款不得为负", code="NEGATIVE_DEPOSIT")
        bank = tx.require(CommercialBankLedger, bank_id)
        if dep > Decimal("0.00"):
            # Initial monetary endowment converts bank reserves/equity symmetrically: bank_equity -= dep, customer_deposits += dep
            # Or when bank already backed by central bank reserves, bank_equity shrinks only if unbacked;
            # here initial endowment comes with matching sovereign/reserve backing (reserves += dep, cb M0 += dep) so bank equity stays intact!
            cb = tx.require(CentralBankBalanceSheet, bank.cb_id)
            cb.sovereign_bonds_held = _q2(cb.sovereign_bonds_held + dep)
            cb.base_money_supply = _q2(cb.base_money_supply + dep)
            bank.reserves = _q2(bank.reserves + dep)
            bank.customer_deposits = _q2(bank.customer_deposits + dep)
        tx.add(
            CustomerDepositAccount(
                account_id=account_id,
                bank_id=bank_id,
                owner_id=owner_id,
                owner_kind=owner_kind,
                balance=dep,
            )
        )
        return account_id

    @op(roles=("CommercialBankOfficer", "admin"), description="零和原子划转客户存款（提升货币流通速度 V，保持 M2 严格不变）")
    def transfer_deposit(
        self,
        tx: TxContext,
        from_account_id: Ref[CustomerDepositAccount],
        to_account_id: Ref[CustomerDepositAccount],
        amount: Decimal,
    ) -> Decimal:
        amt = _q2(amount)
        if amt <= Decimal("0.00"):
            raise InvariantError("划转金额必须为正", code="NON_POSITIVE_AMOUNT")
        if from_account_id == to_account_id:
            return amt
        src = tx.require(CustomerDepositAccount, from_account_id)
        dst = tx.require(CustomerDepositAccount, to_account_id)
        if src.balance < amt:
            raise InvariantError(
                f"账户 {from_account_id} 余额 {src.balance} 不足划转 {amt}",
                code="INSUFFICIENT_DEPOSIT_BALANCE",
            )
        src.balance = _q2(src.balance - amt)
        dst.balance = _q2(dst.balance + amt)
        return amt

    @op(roles=("CommercialBankOfficer", "admin"), description="商业银行发放贷款（内生创造广义货币 M2：资产端+贷款，负债端+存款）")
    def issue_loan(
        self,
        tx: TxContext,
        bank_id: Ref[CommercialBankLedger],
        loan_id: str,
        borrower_account_id: Ref[CustomerDepositAccount],
        borrower_id: str,
        borrower_kind: str,
        principal: Decimal,
        interest_rate: Decimal,
        maturity_period: int,
    ) -> str:
        amt = _q2(principal)
        if amt <= Decimal("0.00"):
            raise InvariantError("放贷本金必须为正", code="NON_POSITIVE_AMOUNT")
        if tx.get(BankLoanContract, loan_id) is not None:
            raise InvariantError(f"贷款合同 {loan_id} 已存在", code="LOAN_ALREADY_EXISTS")
        bank = tx.require(CommercialBankLedger, bank_id)
        cb = tx.require(CentralBankBalanceSheet, bank.cb_id)
        acct = tx.require(CustomerDepositAccount, borrower_account_id)

        new_loans = _q2(bank.loans_outstanding + amt)
        new_deposits = _q2(bank.customer_deposits + amt)
        if bank.bank_equity <= Decimal("0.00") or (bank.bank_equity / new_loans) < cb.min_car_ratio:
            raise InvariantError(
                f"商业银行 {bank_id} 资本充足率不足 CAR 红线 ({cb.min_car_ratio})，触发信贷紧缩拒贷",
                code="BANK_CAR_INSUFFICIENT",
            )
        if new_deposits > Decimal("0.00") and (bank.reserves / new_deposits) < cb.min_reserve_ratio:
            raise InvariantError(
                f"商业银行 {bank_id} 准备金率不足法定红线 ({cb.min_reserve_ratio})，拒贷",
                code="BANK_RESERVE_INSUFFICIENT",
            )

        # Endogenous money creation: Loans create Deposits!
        bank.loans_outstanding = new_loans
        bank.customer_deposits = new_deposits
        acct.balance = _q2(acct.balance + amt)
        tx.add(
            BankLoanContract(
                loan_id=loan_id,
                bank_id=bank_id,
                borrower_account_id=borrower_account_id,
                borrower_id=borrower_id,
                borrower_kind=borrower_kind,
                principal_original=amt,
                principal_remaining=amt,
                interest_rate=_q4(interest_rate),
                maturity_period=maturity_period,
                status="active",
            )
        )
        return loan_id

    @op(roles=("CommercialBankOfficer", "admin"), description="借款人还本付息（还本消灭广义货币 M2，利息计入银行利润权益）")
    def repay_loan(
        self,
        tx: TxContext,
        loan_id: Ref[BankLoanContract],
        principal_payment: Decimal,
        interest_payment: Decimal = Decimal("0.00"),
    ) -> Decimal:
        p_amt = _q2(principal_payment)
        i_amt = _q2(interest_payment)
        if p_amt < Decimal("0.00") or i_amt < Decimal("0.00") or (p_amt + i_amt) <= Decimal("0.00"):
            raise InvariantError("还款金额非法", code="NON_POSITIVE_AMOUNT")
        loan = tx.require(BankLoanContract, loan_id)
        if loan.status != "active":
            raise InvariantError(f"贷款 {loan_id} 非存续状态", code="LOAN_NOT_ACTIVE")
        if p_amt > loan.principal_remaining:
            raise InvariantError("还本金额超出剩余未还本金", code="OVER_REPAYMENT")
        acct = tx.require(CustomerDepositAccount, loan.borrower_account_id)
        total = _q2(p_amt + i_amt)
        if acct.balance < total:
            raise InvariantError(f"借款人账户 {acct.account_id} 余额不足还本付息 {total}", code="INSUFFICIENT_DEPOSIT_BALANCE")
        bank = tx.require(CommercialBankLedger, loan.bank_id)

        acct.balance = _q2(acct.balance - total)
        bank.customer_deposits = _q2(bank.customer_deposits - total)
        bank.loans_outstanding = _q2(bank.loans_outstanding - p_amt)
        bank.bank_equity = _q2(bank.bank_equity + i_amt)
        loan.principal_remaining = _q2(loan.principal_remaining - p_amt)
        if loan.principal_remaining == Decimal("0.00"):
            loan.status = "repaid"
        return loan.principal_remaining

    @op(roles=("CommercialBankOfficer", "admin"), description="贷款违约坏账核销（直接冲减银行所有者权益，压低 CAR）")
    def write_off_default(
        self,
        tx: TxContext,
        loan_id: Ref[BankLoanContract],
    ) -> Decimal:
        loan = tx.require(BankLoanContract, loan_id)
        if loan.status != "active":
            raise InvariantError(f"贷款 {loan_id} 非存续状态，无法核销", code="LOAN_NOT_ACTIVE")
        loss = loan.principal_remaining
        bank = tx.require(CommercialBankLedger, loan.bank_id)
        bank.loans_outstanding = _q2(bank.loans_outstanding - loss)
        bank.bank_equity = _q2(bank.bank_equity - loss)
        bank.cumulative_npl_writeoffs = _q2(bank.cumulative_npl_writeoffs + loss)
        loan.principal_remaining = Decimal("0.00")
        loan.status = "defaulted"
        return loss

    @op(roles=("CommercialBankOfficer", "admin"), description="商业银行认购财政新发国债（银行资产+国债，财政存款+B，派生广义货币）")
    def bank_purchase_new_sovereign_bond(
        self,
        tx: TxContext,
        bank_id: Ref[CommercialBankLedger],
        treasury_account_id: Ref[CustomerDepositAccount],
        amount: Decimal,
    ) -> Decimal:
        amt = _q2(amount)
        if amt <= Decimal("0.00"):
            raise InvariantError("国债认购额必须为正", code="NON_POSITIVE_AMOUNT")
        bank = tx.require(CommercialBankLedger, bank_id)
        treasury_acct = tx.require(CustomerDepositAccount, treasury_account_id)
        bank.sovereign_bonds = _q2(bank.sovereign_bonds + amt)
        bank.customer_deposits = _q2(bank.customer_deposits + amt)
        treasury_acct.balance = _q2(treasury_acct.balance + amt)
        return amt

    @op(roles=("CentralBankGovernor", "admin"), description="央行量化宽松（QE）：增发基础货币购入商业银行持有国债以补充准备金")
    def central_bank_qe_buy_bond(
        self,
        tx: TxContext,
        cb_id: Ref[CentralBankBalanceSheet],
        bank_id: Ref[CommercialBankLedger],
        amount: Decimal,
    ) -> Decimal:
        amt = _q2(amount)
        if amt <= Decimal("0.00"):
            raise InvariantError("QE 购债金额必须为正", code="NON_POSITIVE_AMOUNT")
        cb = tx.require(CentralBankBalanceSheet, cb_id)
        bank = tx.require(CommercialBankLedger, bank_id)
        if bank.sovereign_bonds < amt:
            raise InvariantError(f"商业银行持有国债 {bank.sovereign_bonds} 不足 QE 买入额 {amt}", code="INSUFFICIENT_BANK_BONDS")
        cb.sovereign_bonds_held = _q2(cb.sovereign_bonds_held + amt)
        cb.base_money_supply = _q2(cb.base_money_supply + amt)
        bank.sovereign_bonds = _q2(bank.sovereign_bonds - amt)
        bank.reserves = _q2(bank.reserves + amt)
        return amt

    @op(roles=("CentralBankGovernor", "admin"), description="央行向商业银行发放再贷款（最后贷款人注入准备金）")
    def central_bank_lend_to_bank(
        self,
        tx: TxContext,
        cb_id: Ref[CentralBankBalanceSheet],
        bank_id: Ref[CommercialBankLedger],
        amount: Decimal,
    ) -> Decimal:
        amt = _q2(amount)
        if amt <= Decimal("0.00"):
            raise InvariantError("再贷款金额必须为正", code="NON_POSITIVE_AMOUNT")
        cb = tx.require(CentralBankBalanceSheet, cb_id)
        bank = tx.require(CommercialBankLedger, bank_id)
        cb.cb_lending_to_banks = _q2(cb.cb_lending_to_banks + amt)
        cb.base_money_supply = _q2(cb.base_money_supply + amt)
        bank.reserves = _q2(bank.reserves + amt)
        bank.cb_borrowing = _q2(bank.cb_borrowing + amt)
        return amt

    @op(roles=("CommercialBankOfficer", "admin"), description="商业银行向自然人股东或财政分红（权益转为客户存款，保持资产负债恒等）")
    def distribute_bank_dividend(
        self,
        tx: TxContext,
        bank_id: Ref[CommercialBankLedger],
        recipient_account_id: Ref[CustomerDepositAccount],
        amount: Decimal,
    ) -> Decimal:
        amt = _q2(amount)
        if amt <= Decimal("0.00"):
            raise InvariantError("分红金额必须为正", code="NON_POSITIVE_AMOUNT")
        bank = tx.require(CommercialBankLedger, bank_id)
        cb = tx.require(CentralBankBalanceSheet, bank.cb_id)
        new_eq = _q2(bank.bank_equity - amt)
        if bank.loans_outstanding > Decimal("0.00") and (new_eq / bank.loans_outstanding) < cb.min_car_ratio:
            raise InvariantError("分红后银行资本充足率跌破 CAR 红线，禁止分红", code="BANK_CAR_INSUFFICIENT")
        if new_eq < Decimal("0.00"):
            raise InvariantError("银行权益不足分红", code="INSUFFICIENT_BANK_EQUITY")
        acct = tx.require(CustomerDepositAccount, recipient_account_id)
        bank.bank_equity = new_eq
        bank.customer_deposits = _q2(bank.customer_deposits + amt)
        acct.balance = _q2(acct.balance + amt)
        return amt


@mod_cb.role(label="央行行长岗")
class CentralBankGovernor(Role):
    """负责调控政策利率、资本充足率/准备金红线，并在危机时通过 QE 或再贷款履行最后贷款人职责。"""

    allowed_actions = (
        CreditBankingService.bootstrap_banking_system,
        CreditBankingService.set_monetary_policy,
        CreditBankingService.central_bank_qe_buy_bond,
        CreditBankingService.central_bank_lend_to_bank,
    )

    @sop(trigger="每期货币政策评审与流动性危机处置")
    def conduct_monetary_policy(self) -> str:
        """依据 CPI 通胀偏离与产出/失业缺口调整基准利率，在银行准备金紧张时实施 QE 或再贷款。"""


@mod_cb.role(label="商业银行信贷官岗")
class CommercialBankOfficer(Role):
    """负责开户、资金清算划转、审贷放款（创造 M2）、还本付息核销及坏账处置。"""

    allowed_actions = (
        CreditBankingService.open_deposit_account,
        CreditBankingService.transfer_deposit,
        CreditBankingService.issue_loan,
        CreditBankingService.repay_loan,
        CreditBankingService.write_off_default,
        CreditBankingService.bank_purchase_new_sovereign_bond,
        CreditBankingService.distribute_bank_dividend,
    )

    @sop(trigger="日常放贷审批、存款划转、违约核销与国债认购")
    def operate_commercial_bank(self) -> str:
        """严格守住 CAR 与准备金红线开展审慎放贷，违约时及时核销坏账并保护储户资金安全。"""


__all__ = [
    "credit_banking",
    "CentralBankBalanceSheet",
    "CommercialBankLedger",
    "CustomerDepositAccount",
    "BankLoanContract",
    "CreditBankingService",
    "CentralBankGovernor",
    "CommercialBankOfficer",
]
