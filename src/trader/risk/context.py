"""Everything the rules look at, gathered once so they all judge the same moment."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from trader.config import Config
from trader.data.company import CompanyFacts
from trader.models import Account, Clock, Contract, Leg, Strategy

NEW_YORK = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class OpenTrade:
    """A trade we hold, or an order that may still fill."""

    id: str
    strategy: Strategy
    underlying: str
    legs: Sequence[Leg]  # as opened, with the quantity still open
    opened_at: datetime
    max_loss: Decimal  # dollars still at risk; Infinity if a sold option is uncovered
    is_credit: bool
    counts_as_position: bool = True  # False for the unfilled rest of a part-filled order


@dataclass(frozen=True)
class Context:
    config: Config
    now: datetime
    clock: Clock
    account: Account
    halt: str | None
    halt_kinds: frozenset[str]
    contracts: Sequence[Contract]  # for the proposal's underlying
    average_volume: int | None
    earnings: CompanyFacts | None
    trading_days: Sequence[date]  # from today forward
    open_trades: Sequence[OpenTrade]
    working_trades: Sequence[OpenTrade]
    stock_value: Mapping[str, Decimal]  # dollars of stock held, by ticker
    entries_today: int
    closing: Mapping[str, int]  # trade id -> contracts other closes are already handling
    day_start_equity: Decimal | None
    week_start_equity: Decimal | None
    high_water_mark: Decimal | None
    # The stock's ex-dividend dates, past year and announced ones ahead. Empty means it paid
    # none; None means not known. Only looked up when a call is sold.
    ex_dividends: Sequence[date] | None = None

    @property
    def today(self) -> date:
        return self.now.astimezone(NEW_YORK).date()

    def find(self, leg: Leg) -> Contract | None:
        for c in self.contracts:
            if (c.type, c.strike, c.expiry) == (leg.type, leg.strike, leg.expiry):
                return c
        return None
