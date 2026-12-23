"""Alpaca paper account, read-only. Always the paper endpoint; there is no live switch."""

from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal
from zoneinfo import ZoneInfo

import requests
from alpaca.common.exceptions import APIError
from alpaca.data.enums import Adjustment, CorporateActionsType, DataFeed, OptionsFeed
from alpaca.data.historical import (
    NewsClient,
    OptionHistoricalDataClient,
    StockHistoricalDataClient,
)
from alpaca.data.historical.corporate_actions import CorporateActionsClient
from alpaca.data.requests import (
    CorporateActionsRequest,
    NewsRequest,
    OptionBarsRequest,
    OptionChainRequest,
    StockBarsRequest,
    StockLatestQuoteRequest,
    StockLatestTradeRequest,
)
from alpaca.data.timeframe import TimeFrame
from alpaca.trading.client import TradingClient
from alpaca.trading.enums import AssetStatus
from alpaca.trading.requests import GetCalendarRequest, GetOptionContractsRequest
from requests.adapters import HTTPAdapter

from trader.brokers.base import BrokerError
from trader.credentials import AlpacaPaperKeys
from trader.models import Account, Clock, Contract, News, Position, Quote, Trade

NEW_YORK = ZoneInfo("America/New_York")
TIMEOUT_SECONDS = 20
SESSIONS = 20  # for average volume
MIN_SESSIONS = 10
BATCH = 100  # option symbols per request
MAX_PAGES = 50
# Alpaca looks dividends up by the day they're paid. That was at most 50 days after the
# ex-dividend date for the owner's 50 stocks (checked 2026-12-23), so ask well past it.
PAID_LATER = timedelta(days=120)
# The free plan's full-market data is delayed 15 minutes.
DATA_DELAY = timedelta(minutes=16)


class _TimeoutAdapter(HTTPAdapter):
    """The Alpaca library sets no timeout, so a stuck request would hang a run forever."""

    def send(self, request: Any, **kwargs: Any) -> requests.Response:  # type: ignore[override]
        kwargs["timeout"] = kwargs.get("timeout") or TIMEOUT_SECONDS
        return super().send(request, **kwargs)


def _money(value: Any) -> Decimal:
    return Decimal(str(value))


def _maybe_int(value: Any) -> int | None:
    return None if value is None else int(float(value))


def _maybe_decimal(value: Any) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def _batches(items: Sequence[str]) -> Iterator[Sequence[str]]:
    for i in range(0, len(items), BATCH):
        yield items[i : i + BATCH]


class AlpacaPaper:
    """Reads an Alpaca paper account and market data."""

    def __init__(
        self,
        trading: Any,
        stocks: Any,
        options: Any,
        news: Any,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        actions: Any = None,
    ) -> None:
        self._trading, self._stocks, self._options, self._news = trading, stocks, options, news
        self._actions = actions
        self._now = now

    @classmethod
    def connect(cls, keys: AlpacaPaperKeys) -> "AlpacaPaper":
        pair = (keys.key_id.get_secret_value(), keys.secret_key.get_secret_value())
        clients = (
            TradingClient(*pair, paper=True),
            StockHistoricalDataClient(*pair),
            OptionHistoricalDataClient(*pair),
            NewsClient(*pair),
        )
        actions = CorporateActionsClient(*pair)
        for client in (*clients, actions):
            client._session.mount("https://", _TimeoutAdapter())
        return cls(*clients, actions=actions)

    def _ask[T](self, what: str, call: Callable[[], T]) -> T:
        """Run one request, turning any failure into a BrokerError with no key in it."""
        try:
            return call()
        except APIError as e:
            raise BrokerError(f"Alpaca refused {what} (HTTP {e.status_code})") from None
        except requests.RequestException as e:
            raise BrokerError(f"couldn't reach Alpaca for {what} ({type(e).__name__})") from None
        except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError) as e:
            # pydantic's ValidationError is a ValueError; a bad Decimal is an ArithmeticError.
            raise BrokerError(
                f"Alpaca's answer for {what} didn't make sense ({type(e).__name__})"
            ) from None

    def clock(self) -> Clock:
        def read() -> Clock:
            c = self._trading.get_clock()
            return Clock(
                at=c.timestamp, is_open=c.is_open, next_open=c.next_open, next_close=c.next_close
            )

        return self._ask("the market clock", read)

    def account(self) -> Account:
        def read() -> tuple[str, Account]:
            a = self._trading.get_account()
            blocked = (a.trading_blocked, a.account_blocked, a.trade_suspended_by_user)
            # Anything but an explicit "not blocked" counts as blocked.
            can_trade = str(getattr(a.status, "value", a.status)) == "ACTIVE" and all(
                b is False for b in blocked
            )
            return a.account_number, Account(
                kind="paper",
                equity=_money(a.equity),
                cash=_money(a.cash),
                options_buying_power=_money(a.options_buying_power),
                options_level=int(a.options_trading_level),
                can_trade=can_trade,
                previous_close=None if a.last_equity is None else _money(a.last_equity),
            )

        number, account = self._ask("the account", read)
        if not str(number).startswith("PA"):
            raise BrokerError("this doesn't look like an Alpaca paper account, so it won't be used")
        return account

    def positions(self) -> list[Position]:
        def read() -> list[Position]:
            return [self._position(p) for p in self._trading.get_all_positions()]

        return self._ask("positions", read)

    @staticmethod
    def _position(p: Any) -> Position:
        kinds: dict[str, Literal["option", "stock"]] = {"us_option": "option", "us_equity": "stock"}
        asset = kinds[str(getattr(p.asset_class, "value", p.asset_class))]
        qty = Decimal(str(p.qty))
        if qty != int(qty):
            raise ValueError("fractional position")
        short = str(getattr(p.side, "value", p.side)) == "short"
        return Position(
            symbol=p.symbol,
            # Option symbols end in 15 characters of date, type and strike.
            underlying=p.symbol[:-15] if asset == "option" else p.symbol,
            asset=asset,
            qty=-abs(int(qty)) if short else int(qty),
            avg_price=_money(p.avg_entry_price),
        )

    def stock_quotes(self, symbols: Sequence[str]) -> dict[str, Quote]:
        def read() -> dict[str, Quote]:
            request = StockLatestQuoteRequest(symbol_or_symbols=list(symbols), feed=DataFeed.IEX)
            answer = self._stocks.get_stock_latest_quote(request)
            return {s: self._quote(s, q) for s, q in answer.items()}

        quotes = self._ask("stock quotes", read)
        missing = set(symbols) - set(quotes)
        if missing:
            raise BrokerError(f"no quote for {', '.join(sorted(missing))}")
        return quotes

    def last_trades(self, symbols: Sequence[str]) -> dict[str, Trade]:
        def read() -> dict[str, Trade]:
            request = StockLatestTradeRequest(symbol_or_symbols=list(symbols), feed=DataFeed.IEX)
            answer = self._stocks.get_stock_latest_trade(request)
            return {
                s: Trade(symbol=s, price=_money(t.price), at=t.timestamp) for s, t in answer.items()
            }

        trades = self._ask("last trades", read)
        missing = set(symbols) - set(trades)
        if missing:
            raise BrokerError(f"no trade for {', '.join(sorted(missing))}")
        return trades

    @staticmethod
    def _quote(symbol: str, q: Any) -> Quote:
        return Quote(
            symbol=symbol, bid=_money(q.bid_price), ask=_money(q.ask_price), at=q.timestamp
        )

    def _sessions(self, symbol: str) -> list[tuple[date, int]]:
        """(date, shares traded) for recent completed sessions, oldest first."""
        is_open = self.clock().is_open

        def read() -> list[tuple[date, int]]:
            now = self._now()
            request = StockBarsRequest(
                symbol_or_symbols=symbol,
                timeframe=TimeFrame.Day,
                start=now - timedelta(days=45),
                end=now - DATA_DELAY,
                feed=DataFeed.SIP,
                adjustment=Adjustment.SPLIT,
            )
            today = now.astimezone(NEW_YORK).date()
            bars = self._stocks.get_stock_bars(request).data.get(symbol, [])
            days = [(b.timestamp.astimezone(NEW_YORK).date(), int(b.volume)) for b in bars]
            return sorted(d for d in days if not (is_open and d[0] == today))

        sessions = self._ask(f"{symbol} daily volume", read)
        if len(sessions) < MIN_SESSIONS:
            raise BrokerError(f"only {len(sessions)} days of volume for {symbol}")
        return sessions[-SESSIONS:]

    def average_volume(self, symbol: str) -> int:
        sessions = self._sessions(symbol)
        return sum(v for _, v in sessions) // len(sessions)

    def chain(self, underlying: str, first: date, last: date) -> list[Contract]:
        listed = self._ask(
            f"{underlying} options", lambda: self._listed_contracts(underlying, first, last)
        )
        if not listed:
            return []
        snapshots = self._ask(
            f"{underlying} option quotes",
            lambda: self._options.get_option_chain(
                OptionChainRequest(
                    underlying_symbol=underlying,
                    feed=OptionsFeed.INDICATIVE,
                    expiration_date_gte=first,
                    expiration_date_lte=last,
                )
            ),
        )
        last_session = self._sessions(underlying)[-1][0]
        volumes = self._ask(
            f"{underlying} option volume",
            lambda: self._option_volumes([c.symbol for c in listed], last_session),
        )
        return self._ask(
            f"{underlying} options",
            lambda: [self._contract(c, snapshots.get(c.symbol), volumes) for c in listed],
        )

    def _listed_contracts(self, underlying: str, first: date, last: date) -> list[Any]:
        found: list[Any] = []
        token = None
        for _ in range(MAX_PAGES):
            page = self._trading.get_option_contracts(
                GetOptionContractsRequest(
                    underlying_symbols=[underlying],
                    status=AssetStatus.ACTIVE,
                    expiration_date_gte=first,
                    expiration_date_lte=last,
                    limit=1000,
                    page_token=token,
                )
            )
            found += [
                c
                for c in page.option_contracts or []
                # Skip odd contracts left over from splits and mergers.
                if c.tradable and c.root_symbol == underlying and str(c.size) == "100"
            ]
            token = page.next_page_token
            if not token:
                return found
        raise ValueError("too many pages of contracts")

    def _option_volumes(self, symbols: Sequence[str], day: date) -> dict[str, int]:
        volumes = dict.fromkeys(symbols, 0)  # no bar means it didn't trade that day
        start = datetime(day.year, day.month, day.day, tzinfo=NEW_YORK)
        for batch in _batches(symbols):
            request = OptionBarsRequest(
                symbol_or_symbols=list(batch),
                timeframe=TimeFrame.Day,
                start=start,
                end=min(start + timedelta(days=1), self._now() - DATA_DELAY),
            )
            for symbol, bars in self._options.get_option_bars(request).data.items():
                for bar in bars:
                    if bar.timestamp.astimezone(NEW_YORK).date() == day:
                        volumes[symbol] = int(bar.volume)
        return volumes

    def _contract(self, c: Any, snap: Any, volumes: dict[str, int]) -> Contract:
        quote = getattr(snap, "latest_quote", None)
        greeks = getattr(snap, "greeks", None)
        return Contract(
            symbol=c.symbol,
            underlying=c.underlying_symbol,
            type=str(getattr(c.type, "value", c.type)),
            strike=_money(c.strike_price),
            expiry=c.expiration_date,
            quote=self._quote(c.symbol, quote) if quote else None,
            open_interest=_maybe_int(c.open_interest),
            volume=volumes[c.symbol],
            implied_volatility=_maybe_decimal(getattr(snap, "implied_volatility", None)),
            delta=_maybe_decimal(getattr(greeks, "delta", None)),
        )

    def trading_days(self, first: date, last: date) -> list[date]:
        def read() -> list[date]:
            days = self._trading.get_calendar(GetCalendarRequest(start=first, end=last))
            return sorted(d.date for d in days)

        return self._ask("the trading calendar", read)

    def ex_dividends(self, symbol: str, first: date, last: date) -> list[date]:
        def read() -> list[date]:
            answer = self._actions.get_corporate_actions(
                CorporateActionsRequest(
                    symbols=[symbol], types=[CorporateActionsType.CASH_DIVIDEND],
                    start=first, end=last + PAID_LATER,
                )
            )  # fmt: skip
            rows = answer.data.get("cash_dividends", [])
            if any(x.symbol != symbol or not isinstance(x.ex_date, date) for x in rows):
                raise ValueError("a dividend for another stock, or with no date")
            return sorted({x.ex_date for x in rows if first <= x.ex_date <= last})

        return self._ask(f"{symbol}'s dividends", read)

    def equity_closes(self, first: date, last: date) -> dict[date, Decimal]:
        def read() -> dict[date, Decimal]:
            span = max(1, (self._now().date() - first).days // 30 + 1)
            answer = self._trading.get(
                "/account/portfolio/history", {"period": f"{span}M", "timeframe": "1D"}
            )
            out = {}
            for stamp, value in zip(answer["timestamp"], answer["equity"], strict=True):
                day = datetime.fromtimestamp(stamp, tz=NEW_YORK).date()
                # Days before the account existed show as zero or nothing.
                if value and first <= day <= last:
                    out[day] = _money(value)
            return out

        return self._ask("the account's daily closes", read)

    def news(self, symbol: str, limit: int) -> list[News]:
        def read() -> list[News]:
            answer = self._news.get_news(NewsRequest(symbols=symbol, limit=limit))
            return [
                News(
                    at=n.created_at,
                    headline=n.headline,
                    source=n.source,
                    url=n.url or "",
                    symbols=list(n.symbols),
                )
                for n in answer.data.get("news", [])
            ]

        return self._ask(f"{symbol} news", read)
