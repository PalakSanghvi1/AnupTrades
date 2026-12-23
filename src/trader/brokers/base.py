"""What every broker adapter provides. Nothing outside brokers/ knows which broker it is.

`Broker` can only read. `TradingBroker` can also place orders, and only the executor gets one.
"""

from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Protocol

from trader.models import (
    Account,
    BrokerOrder,
    Clock,
    Contract,
    Event,
    News,
    OrderTicket,
    Position,
    Quote,
    StockTicket,
    Trade,
)


class BrokerError(Exception):
    """The broker's answer is missing or can't be trusted. Take no trading action."""


class OrderRejected(BrokerError):
    """The broker plainly refused an order, so it isn't waiting to fill."""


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

    def trading_days(self, first: date, last: date) -> list[date]: ...

    def ex_dividends(self, symbol: str, first: date, last: date) -> list[date]:
        """Days the stock starts trading without its next cash dividend, announced ones too."""
        ...

    def equity_closes(self, first: date, last: date) -> dict[date, Decimal]:
        """The account's equity at each day's close, as the broker recorded it."""
        ...


class TradingBroker(Broker, Protocol):
    def submit(self, ticket: OrderTicket) -> BrokerOrder: ...

    def submit_stock(self, ticket: StockTicket) -> BrokerOrder:
        """Close stock with a limit order: day only, regular hours only."""
        ...

    def find_order(self, client_order_id: str) -> BrokerOrder | None:
        """The order sent with this id, or None if the broker says there isn't one."""
        ...

    def cancel(self, broker_order_id: str) -> None: ...

    def open_orders(self) -> list[BrokerOrder]:
        """Every order at the broker that could still fill, whoever sent it."""
        ...

    def activities(self, since: date) -> list[Event]:
        """Assignments, exercises, expirations and the stock trades they cause."""
        ...
