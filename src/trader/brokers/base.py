"""What every broker adapter provides. Nothing outside brokers/ knows which broker it is.

Read-only for now. Orders come in Phase 3, through the executor only.
"""

from collections.abc import Sequence
from datetime import date
from typing import Protocol

from trader.models import Account, Clock, Contract, News, Position, Quote, Trade


class BrokerError(Exception):
    """The broker's answer is missing or can't be trusted. Take no trading action."""


class Broker(Protocol):
    def clock(self) -> Clock: ...

    def account(self) -> Account: ...

    def positions(self) -> list[Position]: ...

    def stock_quotes(self, symbols: Sequence[str]) -> dict[str, Quote]: ...

    def last_trades(self, symbols: Sequence[str]) -> dict[str, Trade]: ...

    def average_volume(self, symbol: str) -> int:
        """Average shares traded per day over recent completed sessions."""
        ...

    def chain(self, underlying: str, first: date, last: date) -> list[Contract]:
        """Every tradable option expiring from first to last, inclusive."""
        ...

    def news(self, symbol: str, limit: int) -> list[News]: ...
