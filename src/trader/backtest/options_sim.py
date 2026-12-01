"""Option trades on past prices, with the same limits the risk engine uses.

Past bid and ask prices aren't available, so each option is priced at its day's average traded
price, and a price gap is charged on the way in and out. Run it again with double the gap.
"""

import random
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Literal, Protocol

from trader.backtest.history import Store, View
from trader.backtest.study import RuleOrMaker, check_no_peeking, eligible, maker
from trader.backtest.study import Settings as StockSettings

SHARES = 100


@dataclass(frozen=True)
class OptionBar:
    day: date
    vwap: float  # the day's average traded price
    volume: float


@dataclass(frozen=True)
class Listed:
    symbol: str
    type: Literal["call", "put"]
    strike: float
    expiry: date


class OptionHistory(Protocol):
    def contracts(self, underlying: str, first: date, last: date) -> list[Listed]: ...

    def daily(self, symbol: str, first: date, last: date) -> Mapping[date, OptionBar]: ...


@dataclass(frozen=True)
class Settings:
    hold: int = 5  # trading days; the time stop
    gap_pct: float = 3.0  # the whole gap between bid and ask, as a percent of the price
    dte: tuple[int, int] = (21, 45)
    close_before_expiry_days: int = 1
    max_loss_usd: float = 400
    max_open: int = 5
    entries_per_day: int = 3
    min_option_volume: float = 100
    min_stock_volume: float = 1_000_000
    candidates: int = 5
    seeds: int = 5


@dataclass(frozen=True)
class Trade:
    underlying: str
    symbol: str
    entered: date
    left: date
    paid: float  # per share, including half the gap
    got: float  # per share, after half the gap
    stale_exit: bool

    @property
    def pct(self) -> float:
        return (self.got / self.paid - 1) * 100

    @property
    def usd(self) -> float:
        return (self.got - self.paid) * SHARES


@dataclass
class Result:
    trades: list[Trade] = field(default_factory=list)
    control: list[list[Trade]] = field(default_factory=list)
    skipped: dict[str, int] = field(default_factory=dict)

    @staticmethod
    def _mean(trades: Sequence[Trade]) -> float:
        return statistics.fmean(t.pct for t in trades) if trades else float("nan")

    @property
    def mean(self) -> float:
        return self._mean(self.trades)

    @property
    def control_mean(self) -> float:
        means = [self._mean(c) for c in self.control if c]
        return statistics.fmean(means) if means else float("nan")

    @property
    def edge(self) -> float:
        return self.mean - self.control_mean

    @property
    def mean_usd(self) -> float:
        return statistics.fmean(t.usd for t in self.trades) if self.trades else float("nan")

    @property
    def control_means(self) -> list[float]:
        return [self._mean(c) for c in self.control if c]

    @property
    def beaten_share(self) -> float:
        m = self.control_means
        return sum(self.mean > x for x in m) / len(m) if m else float("nan")

    @property
    def stale_exits(self) -> int:
        return sum(t.stale_exit for t in self.trades)


class _Book:
    """One run's open trades, so the position limits apply."""

    def __init__(self) -> None:
        self.trades: list[Trade] = []

    def open_on(self, day: date) -> int:
        return sum(t.entered <= day < t.left for t in self.trades)


def _choose(history: OptionHistory, raw: Store, underlying: str, kind: str, enter: date,
            s: Settings) -> Listed | None:  # fmt: skip
    """The option nearest the stock's opening price, at the first expiry in range.

    `raw` holds prices as they were that day. Adjusted prices are rescaled for later splits and
    dividends, and would pick the wrong strike.
    """
    stock = raw.bar(underlying, enter)
    if stock is None:
        return None
    first, last = enter + timedelta(days=s.dte[0]), enter + timedelta(days=s.dte[1])
    listed = [c for c in history.contracts(underlying, first, last) if c.type == kind]
    if not listed:
        return None
    expiry = min(c.expiry for c in listed)
    same = [c for c in listed if c.expiry == expiry]
    return min(same, key=lambda c: (abs(c.strike - stock.open), c.strike))


def _trade(history: OptionHistory, raw: Store, calendar: Sequence[date], i: int,
           underlying: str, kind: str, s: Settings,
           skipped: dict[str, int]) -> Trade | None:  # fmt: skip
    def skip(why: str) -> None:
        skipped[why] = skipped.get(why, 0) + 1

    enter = calendar[i + 1]
    contract = _choose(history, raw, underlying, kind, enter, s)
    if contract is None:
        skip("no option in range")
        return None
    latest = contract.expiry - timedelta(days=s.close_before_expiry_days)
    leave_i = min(i + 1 + s.hold, max(j for j, d in enumerate(calendar) if d <= latest))
    leave = calendar[leave_i]
    bars = history.daily(contract.symbol, enter, leave)
    first = bars.get(enter)
    if first is None or first.volume < s.min_option_volume or first.vwap <= 0:
        skip("option didn't trade enough on entry day")
        return None
    paid = first.vwap * (1 + s.gap_pct / 200)
    if paid * SHARES > s.max_loss_usd:
        skip("costs more than the limit per trade")
        return None
    later = [b for d, b in sorted(bars.items()) if enter < d <= leave]
    if not later:
        skip("no price to exit at")
        return None
    last_bar = later[-1]
    return Trade(
        underlying,
        contract.symbol,
        enter,
        leave,
        paid,
        last_bar.vwap * (1 - s.gap_pct / 200),
        stale_exit=last_bar.day != leave,
    )


def run(rule: RuleOrMaker, store: Store, history: OptionHistory, symbols: Sequence[str],
        first: date, last: date, s: Settings, raw: Store | None = None) -> Result:  # fmt: skip
    """`store` (adjusted) drives the picks; `raw` (as traded that day) chooses strikes."""
    raw = raw or store
    calendar = store.trading_days("SPY")
    window = [d for d in calendar if first <= d <= last]
    stock_settings = StockSettings(picks=s.candidates, min_volume=s.min_stock_volume)
    check_no_peeking(rule, store, window, symbols, stock_settings)
    rule = maker(rule)(store)
    kind = "call" if rule.direction == "up" else "put"
    result = Result(control=[[] for _ in range(s.seeds)])
    books = [_Book() for _ in range(s.seeds + 1)]
    rngs = [random.Random(seed) for seed in range(s.seeds)]  # noqa: S311
    for i, today in enumerate(calendar):
        if not first <= today <= last or i + 1 + s.hold >= len(calendar):
            continue
        if calendar[i + 1 + s.hold] > last:
            continue
        view = View(store, today)
        names = eligible(store, view, symbols, stock_settings)
        picked = rule.pick(view, names, s.candidates)
        made = _fill(history, raw, calendar, i, picked, kind, s, books[0], result.skipped)
        result.trades += made
        for rng, book, bucket in zip(rngs, books[1:], result.control, strict=True):
            randomly = rng.sample(names, min(len(names), s.candidates))
            bucket += _fill(history, raw, calendar, i, randomly, kind, s, book, {}, len(made))
    return result


def _fill(history: OptionHistory, raw: Store, calendar: Sequence[date], i: int,
          names: Sequence[str], kind: str, s: Settings, book: _Book, skipped: dict[str, int],
          limit: int | None = None) -> list[Trade]:  # fmt: skip
    """Enter as many as the limits allow, in order."""
    enter = calendar[i + 1]
    room = min(s.entries_per_day, s.max_open - book.open_on(enter))
    if limit is not None:
        room = min(room, limit)
    made: list[Trade] = []
    held = {t.underlying for t in book.trades if t.entered <= enter < t.left}
    for name in names:
        if len(made) >= room:
            break
        if name in held:
            continue
        t = _trade(history, raw, calendar, i, name, kind, s, skipped)
        if t is not None:
            made.append(t)
            book.trades.append(t)
            held.add(name)
    return made
