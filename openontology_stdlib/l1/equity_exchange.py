"""OpenOntology Standard Library — L1 Equity Exchange & Call Auction Pack (``equity_exchange``).

Pure PIM (ZERO SQLAlchemy / ZERO Runtime coupling) implementing RFC-0008 §3.2:
* ``ListedIssuer``        -- Registered corporate equity issuer (``10,000 bps`` conserved float)
* ``ShareholderHolding``  -- Per-holder stock ledger strictly summing to ``10,000 bps`` for every listed issuer
* ``CallAuctionClearance``-- Per-period cleared call auction audit document
* ``clear_call_auction``  -- Pure deterministic maximum-volume call auction matching algorithm
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import ClassVar, Sequence

from openontology import (
    Entity,
    InvariantError,
    Ontology,
    ReadContext,
    Ref,
    Role,
    Service,
    TxContext,
    field,
    op,
    sop,
)
from .party_catalog import party_catalog


def _q2(val: Decimal | int | float) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


equity_exchange = Ontology(
    "std_equity_exchange",
    description="标准股票发行与集合竞价交易所（Equity Exchange）：10000 bps 股权守恒、集合竞价撮合与破产退市清零",
    extends=(party_catalog,),
)

mod_eq = equity_exchange.module(
    "equity_exchange",
    label="股票发行与交易撮合",
    description="上市公司股权登记、集合竞价成交过户、分红基准份额与破产退市权益清零",
)


def _holding_key(issuer_org: str, holder_id: str) -> str:
    return f"{issuer_org}::{holder_id}"


@dataclass(frozen=True)
class EquityOrderInput:
    """One limit buy or sell order submitted into a periodic call auction."""

    order_id: str
    holder_id: str
    holder_kind: str  # "person" | "treasury" | "firm"
    side: str  # "buy" | "sell"
    limit_price: Decimal
    shares_bps: int


@dataclass(frozen=True)
class EquityFill:
    """Matched trade fill emitted by ``clear_call_auction``."""

    buyer_id: str
    buyer_kind: str
    seller_id: str
    shares_bps: int
    clearing_price: Decimal


def clear_call_auction(
    orders: Sequence[EquityOrderInput],
    *,
    reference_price: Decimal,
) -> tuple[Decimal, list[EquityFill]]:
    """Pure deterministic single-price maximum-volume call auction matcher."""
    buys = sorted(
        [o for o in orders if o.side == "buy" and o.shares_bps > 0 and o.limit_price > Decimal("0")],
        key=lambda o: (-o.limit_price, o.order_id),
    )
    sells = sorted(
        [o for o in orders if o.side == "sell" and o.shares_bps > 0 and o.limit_price > Decimal("0")],
        key=lambda o: (o.limit_price, o.order_id),
    )
    ref = _q2(max(Decimal("0.01"), reference_price))
    if not buys or not sells:
        return ref, []

    # Candidate clearing prices are all distinct limit prices present in the book
    cand_prices = sorted({o.limit_price for o in buys} | {o.limit_price for o in sells})
    best_vol = 0
    best_price = ref
    for px in cand_prices:
        b_vol = sum(o.shares_bps for o in buys if o.limit_price >= px)
        s_vol = sum(o.shares_bps for o in sells if o.limit_price <= px)
        matched = min(b_vol, s_vol)
        if matched > best_vol or (matched == best_vol and matched > 0 and abs(px - ref) < abs(best_price - ref)):
            best_vol = matched
            best_price = _q2(px)

    if best_vol <= 0:
        return ref, []

    fills: list[EquityFill] = []
    b_rem = [o.shares_bps for o in buys if o.limit_price >= best_price]
    b_elig = [o for o in buys if o.limit_price >= best_price]
    s_rem = [o.shares_bps for o in sells if o.limit_price <= best_price]
    s_elig = [o for o in sells if o.limit_price <= best_price]

    bi = 0
    si = 0
    while bi < len(b_elig) and si < len(s_elig):
        if b_elig[bi].holder_id == s_elig[si].holder_id:
            # Skip wash-trading self-cross
            if b_rem[bi] <= s_rem[si]:
                bi += 1
            else:
                si += 1
            continue
        qty = min(b_rem[bi], s_rem[si])
        if qty > 0:
            fills.append(
                EquityFill(
                    buyer_id=b_elig[bi].holder_id,
                    buyer_kind=b_elig[bi].holder_kind,
                    seller_id=s_elig[si].holder_id,
                    shares_bps=qty,
                    clearing_price=best_price,
                )
            )
            b_rem[bi] -= qty
            s_rem[si] -= qty
        if b_rem[bi] == 0:
            bi += 1
        if si < len(s_elig) and s_rem[si] == 0:
            si += 1
    return best_price, fills


@mod_eq.entity(kind="master", archetype="party")
class ListedIssuer(Entity):
    """上市发行企业档案：追踪总股本（10000 bps）、最新成交市价、每股净资产与退市状态。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "listed": ("delisted",),
        "delisted": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "listed": "正常挂牌",
        "delisted": "破产退市清零",
    }

    issuer_org: str = field(primary_key=True, description="发行企业编号")
    sector: str = field(index=True, description="所属行业")
    ownership_kind: str = field(
        default="private",
        choices=("private", "soe", "mixed"),
        choice_labels={"private": "民营", "soe": "国有", "mixed": "混合所有制"},
        description="所有制类型",
    )
    total_shares_bps: int = field(default=10000, description="发行总股本（恒定 10000 bps）")
    last_price: Decimal = field(default=Decimal("1.00"), description="最新集合竞价单价（每 bps）")
    book_value: Decimal = field(default=Decimal("10000.00"), description="账面净资产")
    last_earnings: Decimal = field(default=Decimal("0.00"), description="上期净利润")
    status: str = field(default="listed", index=True, description="挂牌状态")


@mod_eq.entity(kind="ledger")
class ShareholderHolding(Entity):
    """股东持股登记台账：任一在市发行人全部股东份额之和恒等于 10000 bps。"""

    holding_key: str = field(primary_key=True, description="持股主键（issuer_org::holder_id）")
    issuer_org: Ref[ListedIssuer] = field(index=True, description="发行企业编号")
    holder_id: str = field(index=True, description="股东编号")
    holder_kind: str = field(
        default="person",
        choices=("person", "treasury", "firm"),
        choice_labels={"person": "自然人股东", "treasury": "国有出资人", "firm": "法人股东"},
        description="股东类型",
    )
    shares_bps: int = field(default=0, description="持股份额（bps）")


@mod_eq.entity(kind="document")
class CallAuctionClearance(Entity):
    """集合竞价成交清算凭证：记录每期出清价与成交万分比股数。"""

    clearance_id: str = field(primary_key=True, description="清算凭证编号")
    issuer_org: Ref[ListedIssuer] = field(index=True, description="发行企业")
    period: int = field(index=True, description="交易周期")
    clearing_price: Decimal = field(description="集合竞价出清价")
    cleared_shares_bps: int = field(description="成交总股数（bps）")


@equity_exchange.invariant(
    code="EQUITY_SHARES_CONSERVATION",
    description="任意正常挂牌发行人全体股东持股之和严格等于 10000 bps 且份额非负",
)
def check_equity_shares_conservation(tx: ReadContext) -> None:
    holdings = tx.query(ShareholderHolding)
    sums: dict[str, int] = {}
    for h in holdings:
        if h.shares_bps < 0 or h.shares_bps > 10000:
            raise InvariantError(f"持股记录 {h.holding_key} 份额 {h.shares_bps} 越界", code="EQUITY_HOLDING_BOUNDS")
        sums[h.issuer_org] = sums.get(h.issuer_org, 0) + h.shares_bps

    for iss in tx.query(ListedIssuer):
        tot = sums.get(iss.issuer_org, 0)
        if iss.status == "listed" and tot != 10000:
            raise InvariantError(
                f"挂牌企业 {iss.issuer_org} 全体股东持股之和为 {tot} bps != 10000 bps",
                code="EQUITY_SHARES_CONSERVATION",
            )
        if iss.status == "delisted" and tot != 0:
            raise InvariantError(
                f"退市企业 {iss.issuer_org} 残余未清零股权 {tot} bps",
                code="DELISTED_EQUITY_NOT_WIPED",
            )


@mod_eq.service
class EquityExchangeService(Service):
    """股票挂牌登记、集合竞价过户清算与破产退市清零服务。"""

    @op(roles=("ExchangeOperator", "admin"), description="挂牌新上市企业并由初始发起股东认购全部 10000 bps 股本")
    def list_issuer(
        self,
        tx: TxContext,
        issuer_org: str,
        sector: str,
        ownership_kind: str,
        initial_price: Decimal,
        book_value: Decimal,
        founding_holder_id: str,
        founding_holder_kind: str = "treasury",
    ) -> str:
        if tx.get(ListedIssuer, issuer_org) is not None:
            raise InvariantError(f"发行企业 {issuer_org} 已挂牌", code="ISSUER_ALREADY_LISTED")
        px = _q2(initial_price)
        if px <= Decimal("0.00"):
            raise InvariantError("初始发行价必须为正", code="INVALID_SHARE_PRICE")
        tx.add(
            ListedIssuer(
                issuer_org=issuer_org,
                sector=sector,
                ownership_kind=ownership_kind,
                total_shares_bps=10000,
                last_price=px,
                book_value=_q2(book_value),
                last_earnings=Decimal("0.00"),
                status="listed",
            )
        )
        tx.add(
            ShareholderHolding(
                holding_key=_holding_key(issuer_org, founding_holder_id),
                issuer_org=issuer_org,
                holder_id=founding_holder_id,
                holder_kind=founding_holder_kind,
                shares_bps=10000,
            )
        )
        return issuer_org

    @op(roles=("ExchangeOperator", "admin"), description="执行单笔过户并更新市场最新成交价（零股本增减，严格守恒 10000 bps）")
    def transfer_shares(
        self,
        tx: TxContext,
        issuer_org: Ref[ListedIssuer],
        seller_id: str,
        buyer_id: str,
        buyer_kind: str,
        shares_bps: int,
        clearing_price: Decimal,
    ) -> int:
        if shares_bps <= 0 or shares_bps > 10000:
            raise InvariantError("过户股数须在 1~10000 bps", code="INVALID_SHARE_QTY")
        iss = tx.require(ListedIssuer, issuer_org)
        if iss.status != "listed":
            raise InvariantError(f"企业 {issuer_org} 已退市，禁止过户", code="ISSUER_DELISTED")
        s_key = _holding_key(issuer_org, seller_id)
        s_hold = tx.require(ShareholderHolding, s_key)
        if s_hold.shares_bps < shares_bps:
            raise InvariantError(f"卖方 {seller_id} 持股 {s_hold.shares_bps} 不足过户 {shares_bps}", code="INSUFFICIENT_SHARES")
        s_hold.shares_bps -= shares_bps
        b_key = _holding_key(issuer_org, buyer_id)
        b_hold = tx.get(ShareholderHolding, b_key)
        if b_hold is None:
            tx.add(
                ShareholderHolding(
                    holding_key=b_key,
                    issuer_org=issuer_org,
                    holder_id=buyer_id,
                    holder_kind=buyer_kind,
                    shares_bps=shares_bps,
                )
            )
        else:
            b_hold.shares_bps += shares_bps
        iss.last_price = _q2(clearing_price)
        return shares_bps

    @op(roles=("ExchangeOperator", "admin"), description="登记当期集合竞价收盘价与企业财报指标")
    def record_auction_clearance(
        self,
        tx: TxContext,
        clearance_id: str,
        issuer_org: Ref[ListedIssuer],
        period: int,
        clearing_price: Decimal,
        cleared_shares_bps: int,
        book_value: Decimal | None = None,
        last_earnings: Decimal | None = None,
    ) -> str:
        iss = tx.require(ListedIssuer, issuer_org)
        if iss.status != "listed":
            raise InvariantError(f"企业 {issuer_org} 已退市", code="ISSUER_DELISTED")
        iss.last_price = _q2(clearing_price)
        if book_value is not None:
            iss.book_value = _q2(book_value)
        if last_earnings is not None:
            iss.last_earnings = _q2(last_earnings)
        tx.add(
            CallAuctionClearance(
                clearance_id=clearance_id,
                issuer_org=issuer_org,
                period=period,
                clearing_price=_q2(clearing_price),
                cleared_shares_bps=max(0, int(cleared_shares_bps)),
            )
        )
        return clearance_id

    @op(roles=("ExchangeOperator", "admin"), description="企业破产清算退市并将全体股东持股清零")
    def delist_bankrupt_issuer(
        self,
        tx: TxContext,
        issuer_org: Ref[ListedIssuer],
    ) -> str:
        iss = tx.require(ListedIssuer, issuer_org)
        if iss.status != "listed":
            raise InvariantError(f"企业 {issuer_org} 已退市", code="ISSUER_ALREADY_DELISTED")
        iss.status = "delisted"
        iss.last_price = Decimal("0.00")
        iss.book_value = Decimal("0.00")
        for h in tx.query(ShareholderHolding, issuer_org=issuer_org):
            h.shares_bps = 0
        return issuer_org


@mod_eq.role(label="证券交易所清算官岗")
class ExchangeOperator(Role):
    """负责企业股权挂牌、集合竞价撮合过户、财报披露更新及破产清零退市。"""

    allowed_actions = (
        EquityExchangeService.list_issuer,
        EquityExchangeService.transfer_shares,
        EquityExchangeService.record_auction_clearance,
        EquityExchangeService.delist_bankrupt_issuer,
    )

    @sop(trigger="每期股票集合竞价清算与破产退市执行")
    def operate_exchange(self) -> str:
        """严守 10000 bps 股权守恒红线完成竞价过户，企业破产时依法清零普通股权益。"""


__all__ = [
    "equity_exchange",
    "EquityOrderInput",
    "EquityFill",
    "clear_call_auction",
    "ListedIssuer",
    "ShareholderHolding",
    "CallAuctionClearance",
    "EquityExchangeService",
    "ExchangeOperator",
]
