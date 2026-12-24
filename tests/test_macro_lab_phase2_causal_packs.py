"""Phase 2 Verification Suite for RFC-0008: Endogenous Credit M2, Equity Exchange, Capital Formation & Public Goods Fiscal."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from openontology import Actor, InvariantError
from openontology.mcp.builder_tools import check_pim_gates
from openontology.runtime import OntologyRuntime
from openontology_stdlib.l1.capital_formation import FixedCapacityAsset, capital_formation
from openontology_stdlib.l1.credit_banking import (
    BankLoanContract,
    CentralBankBalanceSheet,
    CommercialBankLedger,
    CustomerDepositAccount,
    credit_banking,
)
from openontology_stdlib.l1.equity_exchange import (
    EquityOrderInput,
    ListedIssuer,
    ShareholderHolding,
    clear_call_auction,
    equity_exchange,
)
from openontology_stdlib.l1.public_goods_fiscal import (
    PublicCapitalLedger,
    SovereignBondIssue,
    public_goods_fiscal,
)


def test_phase2_four_macro_packs_pass_strict_pim_gates_zero_warnings() -> None:
    l1_dir = Path(__file__).resolve().parent.parent / "openontology_stdlib" / "l1"
    for fname in ("credit_banking.py", "equity_exchange.py", "capital_formation.py", "public_goods_fiscal.py"):
        res = check_pim_gates(str(l1_dir / fname), check_subprocess_isolation=True)
        assert res["passed"] is True, f"{fname} failed PIM gates: {res}"
        assert not res.get("violations"), f"{fname} violations: {res['violations']}"
        assert not res.get("warnings"), f"{fname} warnings: {res['warnings']}"


def test_credit_banking_endogenous_m2_creation_destruction_npl_crunch_and_qe() -> None:
    rt = OntologyRuntime(credit_banking, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        gov = rt.osdk(Actor(actor_id="gov", role="CentralBankGovernor", unmasked=True))
        banker = rt.osdk(Actor(actor_id="banker", role="CommercialBankOfficer", unmasked=True))

        gov.actions.invoke(
            "CreditBankingService.bootstrap_banking_system",
            cb_id="CB-1",
            bank_id="BANK-1",
            initial_reserves=Decimal("1000.00"),
            initial_bank_bonds=Decimal("500.00"),
            policy_rate=Decimal("0.0300"),
            min_car_ratio=Decimal("0.1000"),
            min_reserve_ratio=Decimal("0.1000"),
        )
        banker.actions.invoke("CreditBankingService.open_deposit_account", bank_id="BANK-1", account_id="acct:firm_a", owner_id="firm_a", owner_kind="firm", initial_deposit=Decimal("200.00"))
        banker.actions.invoke("CreditBankingService.open_deposit_account", bank_id="BANK-1", account_id="acct:p1", owner_id="P-1", owner_kind="person", initial_deposit=Decimal("300.00"))

        # Initial M2 = 500
        b0 = banker.objects(CommercialBankLedger).get("BANK-1")
        assert b0.customer_deposits == Decimal("500.00")

        # 1. Loans create deposits: issuing 5000 loan expands M2 from 500 -> 5500!
        banker.actions.invoke(
            "CreditBankingService.issue_loan",
            bank_id="BANK-1",
            loan_id="LN-1",
            borrower_account_id="acct:firm_a",
            borrower_id="firm_a",
            borrower_kind="firm",
            principal=Decimal("5000.00"),
            interest_rate=Decimal("0.0500"),
            maturity_period=5,
        )
        b1 = banker.objects(CommercialBankLedger).get("BANK-1")
        assert b1.customer_deposits == Decimal("5500.00")
        assert b1.loans_outstanding == Decimal("5000.00")
        assert banker.objects(CustomerDepositAccount).get("acct:firm_a").balance == Decimal("5200.00")

        # 2. Repaying 1000 principal + 50 interest destroys 1050 M2 and raises bank_equity by +50!
        banker.actions.invoke("CreditBankingService.repay_loan", loan_id="LN-1", principal_payment=Decimal("1000.00"), interest_payment=Decimal("50.00"))
        b2 = banker.objects(CommercialBankLedger).get("BANK-1")
        assert b2.customer_deposits == Decimal("4450.00")
        assert b2.loans_outstanding == Decimal("4000.00")
        assert b2.bank_equity == Decimal("1550.00")

        # 3. Default write-off of remaining 4000 eats bank_equity (1550 -> -2450) -> CAR drops -> credit crunch blocks new loans!
        banker.actions.invoke("CreditBankingService.write_off_default", loan_id="LN-1")
        b3 = banker.objects(CommercialBankLedger).get("BANK-1")
        assert b3.loans_outstanding == Decimal("0.00")
        assert b3.bank_equity == Decimal("-2450.00")
        assert b3.cumulative_npl_writeoffs == Decimal("4000.00")
        assert banker.objects(BankLoanContract).get("LN-1").status == "defaulted"

        with pytest.raises(InvariantError) as exc_car:
            banker.actions.invoke(
                "CreditBankingService.issue_loan",
                bank_id="BANK-1",
                loan_id="LN-2",
                borrower_account_id="acct:p1",
                borrower_id="P-1",
                borrower_kind="person",
                principal=Decimal("100.00"),
                interest_rate=Decimal("0.0500"),
                maturity_period=6,
            )
        assert exc_car.value.code == "BANK_CAR_INSUFFICIENT"

        # 4. Central Bank QE buys 300 sovereign bonds from bank -> raises bank reserves & CB base money symmetrically
        cb_before = gov.objects(CentralBankBalanceSheet).get("CB-1")
        gov.actions.invoke("CreditBankingService.central_bank_qe_buy_bond", cb_id="CB-1", bank_id="BANK-1", amount=Decimal("300.00"))
        cb_after = gov.objects(CentralBankBalanceSheet).get("CB-1")
        b4 = banker.objects(CommercialBankLedger).get("BANK-1")
        assert cb_after.base_money_supply == cb_before.base_money_supply + Decimal("300.00")
        assert b4.reserves == b3.reserves + Decimal("300.00")
        assert b4.sovereign_bonds == Decimal("200.00")
    finally:
        rt.close()


def test_equity_exchange_call_auction_conservation_and_bankruptcy_wipeout() -> None:
    px, fills = clear_call_auction(
        [
            EquityOrderInput("B1", "P-1", "person", "buy", Decimal("12.00"), 300),
            EquityOrderInput("B2", "P-2", "person", "buy", Decimal("10.00"), 400),
            EquityOrderInput("S1", "P-3", "person", "sell", Decimal("9.50"), 250),
            EquityOrderInput("S2", "P-4", "person", "sell", Decimal("10.00"), 300),
        ],
        reference_price=Decimal("10.00"),
    )
    assert px == Decimal("10.00")
    assert sum(f.shares_bps for f in fills) == 550

    rt = OntologyRuntime(equity_exchange, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        ex = rt.osdk(Actor(actor_id="ex", role="ExchangeOperator", unmasked=True))
        ex.actions.invoke(
            "EquityExchangeService.list_issuer",
            issuer_org="acme_mfg",
            sector="manufacturing",
            ownership_kind="private",
            initial_price=Decimal("10.00"),
            book_value=Decimal("100000.00"),
            founding_holder_id="P-0",
            founding_holder_kind="person",
        )
        ex.actions.invoke(
            "EquityExchangeService.transfer_shares",
            issuer_org="acme_mfg",
            seller_id="P-0",
            buyer_id="P-1",
            buyer_kind="person",
            shares_bps=2500,
            clearing_price=Decimal("11.50"),
        )
        assert ex.objects(ShareholderHolding).get("acme_mfg::P-0").shares_bps == 7500
        assert ex.objects(ShareholderHolding).get("acme_mfg::P-1").shares_bps == 2500

        # Bankruptcy delisting wipes shares to 0 cleanly
        ex.actions.invoke("EquityExchangeService.delist_bankrupt_issuer", issuer_org="acme_mfg")
        assert ex.objects(ListedIssuer).get("acme_mfg").status == "delisted"
        assert ex.objects(ShareholderHolding).get("acme_mfg::P-1").shares_bps == 0
    finally:
        rt.close()


def test_capital_formation_and_public_goods_tfp_and_bond_conservation() -> None:
    rt_cap = OntologyRuntime(capital_formation, db_url="sqlite:///:memory:", auto_dispatch=False)
    rt_fis = OntologyRuntime(public_goods_fiscal, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        adm = rt_cap.osdk(Actor(actor_id="adm", role="admin", unmasked=True))
        adm.actions.invoke("CatalogAdminService.register_item", sku_code="GOOD-1", name="消费品", unit="件")
        mgr = rt_cap.osdk(Actor(actor_id="mgr", role="CapitalAssetManager", unmasked=True))
        mgr.actions.invoke(
            "CapitalFormationService.commission_asset",
            asset_id="PLANT-1",
            owner_org="mfg_1",
            sector="downstream",
            output_sku="GOOD-1",
            capacity_units=Decimal("100.00"),
            book_value=Decimal("1000.00"),
            depreciation_rate=Decimal("0.1000"),
            agency_efficiency_factor=Decimal("0.8500"),
        )
        mgr.actions.invoke("CapitalFormationService.invest_capacity", capex_id="CX-1", asset_id="PLANT-1", period=1, invested_amount=Decimal("500.00"), added_capacity_units=Decimal("50.00"), financed_by_debt=True)
        assert mgr.objects(FixedCapacityAsset).get("PLANT-1").capacity_units == Decimal("150.00")
        mgr.actions.invoke("CapitalFormationService.depreciate_asset", asset_id="PLANT-1")
        assert mgr.objects(FixedCapacityAsset).get("PLANT-1").capacity_units == Decimal("135.00")

        fm = rt_fis.osdk(Actor(actor_id="fm", role="FiscalMinister", unmasked=True))
        fm.actions.invoke("PublicGoodsFiscalService.initialize_fiscal_authority", jurisdiction_id="STATE-1", initial_public_capital=Decimal("1000.00"), baseline_capital=Decimal("1000.00"), tfp_elasticity=Decimal("0.2000"))
        tfp0 = fm.objects(PublicCapitalLedger).get("STATE-1").current_tfp_multiplier
        fm.actions.invoke("PublicGoodsFiscalService.invest_public_goods", jurisdiction_id="STATE-1", investment_amount=Decimal("500.00"))
        tfp1 = fm.objects(PublicCapitalLedger).get("STATE-1").current_tfp_multiplier
        assert tfp1 > tfp0

        fm.actions.invoke("PublicGoodsFiscalService.issue_sovereign_bond", bond_id="BOND-1", jurisdiction_id="STATE-1", holder_id="BANK-1", period_issued=1, face_value=Decimal("800.00"))
        assert fm.objects(PublicCapitalLedger).get("STATE-1").sovereign_debt_outstanding == Decimal("800.00")
        fm.actions.invoke("PublicGoodsFiscalService.redeem_sovereign_bond", bond_id="BOND-1")
        assert fm.objects(PublicCapitalLedger).get("STATE-1").sovereign_debt_outstanding == Decimal("0.00")
        assert fm.objects(SovereignBondIssue).get("BOND-1").status == "redeemed"
    finally:
        rt_cap.close()
        rt_fis.close()
