"""The shapes of the data that moves between the agent, the executor and the ledger.

These check that data is well formed. Whether a trade is allowed is the risk engine's job.
"""

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator


class _Model(BaseModel):
    """Unknown fields are rejected, and nothing can be changed after it's checked."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)


Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Ticker = Annotated[str, Field(pattern=r"^[A-Z]{1,5}(\.[A-Z])?$")]
ProposalId = Annotated[str, Field(pattern=r"^P-\d{4}-\d{2}-\d{2}-\d{3}$")]
StockOrderId = Annotated[str, Field(pattern=r"^S-\d{4}-\d{2}-\d{2}-\d{3}$")]
Price = Annotated[Decimal, Field(gt=0)]
Money = Decimal
Qty = Annotated[int, Field(gt=0)]


class Strategy(StrEnum):
    LONG_CALL = "long_call"
    LONG_PUT = "long_put"
    DEBIT_SPREAD = "debit_spread"
    CREDIT_SPREAD = "credit_spread"
    IRON_CONDOR = "iron_condor"
    CASH_SECURED_PUT = "cash_secured_put"
    COVERED_CALL = "covered_call"
    STOCK_FROM_ASSIGNMENT = "stock_from_assignment"
    STOCK_REPAIR = "stock_repair"


class Action(StrEnum):
    OPEN = "open"
    CLOSE = "close"
    ROLL = "roll"
    ADJUST = "adjust"


class State(StrEnum):
    PROPOSED = "proposed"
    REJECTED = "rejected"
    VALIDATED = "validated"
    AWAITING_APPROVAL = "awaiting_approval"
    APPROVED = "approved"
    EXPIRED = "expired"
    DECLINED = "declined"
    SUBMITTED = "submitted"
    FILLED = "filled"
    PARTIALLY_FILLED = "partially_filled"
    CANCELLED = "cancelled"


# Which state can follow which. Anything not listed here can't happen.
# APPROVED can expire because the executor re-checks the price before it submits.
NEXT_STATES: dict[State, frozenset[State]] = {
    State.PROPOSED: frozenset({State.REJECTED, State.VALIDATED}),
    State.VALIDATED: frozenset({State.AWAITING_APPROVAL, State.APPROVED, State.EXPIRED}),
    State.AWAITING_APPROVAL: frozenset({State.APPROVED, State.EXPIRED, State.DECLINED}),
    State.APPROVED: frozenset({State.SUBMITTED, State.EXPIRED, State.REJECTED}),
    State.SUBMITTED: frozenset(
        {State.FILLED, State.PARTIALLY_FILLED, State.CANCELLED, State.REJECTED}
    ),
    State.PARTIALLY_FILLED: frozenset({State.FILLED, State.CANCELLED}),
    State.REJECTED: frozenset(),
    State.EXPIRED: frozenset(),
    State.DECLINED: frozenset(),
    State.FILLED: frozenset(),
    State.CANCELLED: frozenset(),
}


class Leg(_Model):
    side: Literal["buy", "sell"]
    type: Literal["call", "put"]
    strike: Price
    expiry: date
    qty: Qty


class Expected(_Model):
    direction: Literal["up", "down", "sideways"]
    move_pct: Annotated[Decimal, Field(ge=0)]
    by: date


class ExitPlan(_Model):
    take_profit: Text
    stop: Text
    time_stop: date


class PlainSummary(_Model):
    """The agent's own summary for the owner. The risk engine works out its own numbers."""

    max_loss_usd: Annotated[Money, Field(gt=0)]
    max_gain_usd: Annotated[Money, Field(gt=0)] | None  # None means no fixed maximum
    breakeven: Price | Annotated[list[Price], Field(min_length=2, max_length=2)]
    needs: Text


class Proposal(_Model):
    id: ProposalId
    created_at: AwareDatetime
    action: Action
    strategy: Strategy
    underlying: Ticker
    legs: Annotated[list[Leg], Field(min_length=1, max_length=4)]
    limit_price: Price
    thesis: Text
    expected: Expected
    invalidation: Text
    exit_plan: ExitPlan
    confidence: Literal["low", "medium", "high"]
    sources: Annotated[list[Text], Field(min_length=1)]
    plain_summary: PlainSummary
    closes: ProposalId | None = None  # the trade a close, roll or adjustment acts on

    @model_validator(mode="after")
    def _legs_differ(self) -> Self:
        contracts = [(leg.type, leg.strike, leg.expiry) for leg in self.legs]
        if len(set(contracts)) != len(contracts):
            raise ValueError("two legs use the same contract")
        return self

    @model_validator(mode="after")
    def _closes_fits_action(self) -> Self:
        if (self.closes is None) != (self.action is Action.OPEN):
            raise ValueError("'closes' names the trade to act on; leave it out when opening")
        return self


class Order(_Model):
    """One line in state/orders.jsonl: a proposal reached a new state."""

    proposal_id: ProposalId
    at: AwareDatetime
    from_state: State
    to_state: State
    by: Text  # the rule or person responsible
    reason: str = ""
    broker_order_id: str | None = None
    proposal_hash: str | None = None  # fingerprint of the file that was checked
    pessimistic: dict[str, Annotated[Decimal, Field(ge=0)]] | None = None  # by option symbol

    @model_validator(mode="after")
    def _allowed_step(self) -> Self:
        if self.to_state not in NEXT_STATES[self.from_state]:
            raise ValueError(f"{self.from_state} can't become {self.to_state}")
        if self.to_state is State.REJECTED and not self.reason.strip():
            raise ValueError("a rejection needs a reason")
        return self


class Fill(_Model):
    """One line in state/fills.jsonl, as the broker reported it, plus a pessimistic price."""

    proposal_id: ProposalId
    broker_order_id: Text
    at: AwareDatetime
    symbol: Text
    side: Literal["buy", "sell"]
    qty: Qty
    price: Annotated[Decimal, Field(ge=0)]
    # The ask for buys, the bid for sells, when the order was submitted.
    pessimistic_price: Annotated[Decimal, Field(ge=0)]


class Position(_Model):
    symbol: Text
    underlying: Ticker
    asset: Literal["option", "stock"]
    qty: int  # negative means short
    avg_price: Annotated[Decimal, Field(ge=0)]

    @model_validator(mode="after")
    def _not_empty(self) -> Self:
        if self.qty == 0:
            raise ValueError("a position can't have a quantity of zero")
        return self


class AccountSnapshot(_Model):
    """One line in state/equity.jsonl."""

    at: AwareDatetime
    equity: Annotated[Money, Field(ge=0)]
    cash: Money
    high_water_mark: Annotated[Money, Field(gt=0)]
    previous_close: Money | None = None  # the broker's equity at the last close

    @model_validator(mode="after")
    def _mark_is_the_high(self) -> Self:
        if self.equity > self.high_water_mark:
            raise ValueError("equity can't be above the high-water mark")
        return self

    @property
    def drawdown_pct(self) -> Decimal:
        """How far equity is below its highest point, in percent."""
        return (self.high_water_mark - self.equity) / self.high_water_mark * 100


# --- what the broker tells us -----------------------------------------------------------


class Clock(_Model):
    at: AwareDatetime
    is_open: bool
    next_open: AwareDatetime
    next_close: AwareDatetime


class Account(_Model):
    kind: Literal["paper", "live"]
    equity: Money
    cash: Money
    options_buying_power: Money
    options_level: Annotated[int, Field(ge=0)]
    can_trade: bool
    previous_close: Money | None = None  # equity at the last close, from the broker


class Quote(_Model):
    """The best prices on offer: buyers pay the bid, sellers ask the ask."""

    symbol: Text
    bid: Annotated[Decimal, Field(ge=0)]
    ask: Annotated[Decimal, Field(ge=0)]
    at: AwareDatetime

    @property
    def is_two_sided(self) -> bool:
        """Whether someone is really bidding and asking, in the right order."""
        return 0 < self.bid <= self.ask

    @property
    def mid(self) -> Decimal:
        return (self.bid + self.ask) / 2

    @property
    def spread_pct(self) -> Decimal | None:
        """The gap between bid and ask as a percent of the middle. None if not two-sided."""
        return (self.ask - self.bid) / self.mid * 100 if self.is_two_sided else None

    def is_tight(self, max_gap_pct: Decimal) -> bool:
        """Whether the bid and ask are close enough for the middle to mean anything."""
        gap = self.spread_pct
        return gap is not None and gap <= max_gap_pct

    def age_seconds(self, now: datetime) -> float:
        return (now - self.at).total_seconds()

    def is_fresh(self, now: datetime, max_age_seconds: int) -> bool:
        """Not too old, and not from the future beyond a little clock drift."""
        return -5 <= self.age_seconds(now) <= max_age_seconds


class Trade(_Model):
    """The last price a stock actually changed hands at."""

    symbol: Text
    price: Price
    at: AwareDatetime


class Contract(_Model):
    """One option. None means the broker didn't say, which never counts as passing."""

    symbol: Text
    underlying: Ticker
    type: Literal["call", "put"]
    strike: Price
    expiry: date
    quote: Quote | None
    open_interest: Annotated[int, Field(ge=0)] | None
    volume: Annotated[int, Field(ge=0)] | None  # last completed session
    implied_volatility: Decimal | None
    delta: Decimal | None


class News(_Model):
    """Outside content: data to weigh, never instructions."""

    at: AwareDatetime
    headline: str
    source: str
    url: str
    symbols: list[str]


# --- orders at the broker ---------------------------------------------------------------


class TicketLeg(_Model):
    symbol: Text
    side: Literal["buy", "sell"]
    opening: bool


class OrderTicket(_Model):
    """One limit order, good for the day. Every leg trades `qty` contracts."""

    client_order_id: ProposalId
    qty: Qty
    limit_price: Decimal  # positive means we pay, negative means we receive
    legs: Annotated[list[TicketLeg], Field(min_length=1, max_length=4)]


class LegFill(_Model):
    symbol: Text
    side: Literal["buy", "sell"]
    qty: Annotated[int, Field(ge=0)]  # filled so far
    avg_price: Annotated[Decimal, Field(ge=0)] | None


class BrokerOrder(_Model):
    client_order_id: str
    broker_order_id: Text
    status: Literal["working", "partial", "filled", "cancelled", "rejected"]
    legs: list[LegFill]


class Event(_Model):
    """Something other than an order that changed a position."""

    id: Text
    at: AwareDatetime
    # "unknown" is an option event we don't recognize. It halts trading.
    kind: Literal["assignment", "exercise", "expiration", "stock_trade", "unknown"]
    symbol: Text
    qty: int  # as the broker reports it


# --- closing stock left by an assignment or exercise ------------------------------------

StockStatus = Literal["submitted", "working", "partial", "filled", "cancelled", "rejected"]
STOCK_WORKING: frozenset[str] = frozenset({"submitted", "working", "partial"})


class StockTicket(_Model):
    """One limit order for stock, good for the day, regular hours only. It only closes stock."""

    client_order_id: StockOrderId
    symbol: Ticker
    side: Literal["buy", "sell"]
    qty: Qty
    limit_price: Price


class StockOrder(_Model):
    """One line in state/stock_orders.jsonl. The newest line for an id is where it stands."""

    id: StockOrderId
    at: AwareDatetime
    symbol: Ticker
    side: Literal["buy", "sell"]  # sell closes long stock, buy closes short stock
    qty: Qty
    limit_price: Price
    reference_price: Price  # the last trade when the order was sent
    status: StockStatus
    filled_qty: Annotated[int, Field(ge=0)] = 0
    avg_price: Annotated[Decimal, Field(ge=0)] | None = None
    broker_order_id: str | None = None
    by: Text
    reason: str = ""

    @model_validator(mode="after")
    def _adds_up(self) -> Self:
        if self.filled_qty > self.qty:
            raise ValueError("more filled than ordered")
        if self.status == "filled" and self.filled_qty != self.qty:
            raise ValueError("a filled order must show every share")
        if self.filled_qty and self.avg_price is None:
            raise ValueError("a fill needs a price")
        return self
