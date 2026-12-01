"""The weekly option study (see kb/trading/hypotheses.md).

Each Monday every eligible stock's option is looked up once: what was known at Monday's close
(the candidate), and what buying it on Tuesday and selling it later would have returned. Ideas
then rank the candidates, and 1,000 random rankings of the same candidates are the yardstick.
Rules only ever see the candidate, never the outcome.
"""

import math
import random
import statistics
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, time, timedelta
from itertools import pairwise
from typing import Literal, Protocol

from trader.backtest.history import Store, View
from trader.backtest.options_sim import Listed

SHARES = 100
ENTRY_WINDOW = (time(10, 0), time(10, 30))
CLOSE_WINDOW = (time(15, 30), time(16, 0))
RATE = 0.04  # for implied volatility; dividends are ignored

CLOSE = time(16, 0)
NEAREST = 3  # strikes tried per stock and kind, nearest first, for one with enough volume

Kind = Literal["call", "put"]
Exit = tuple[float | None, date, bool]  # price (None if unknown), day, late


@dataclass(frozen=True)
class Minute:
    t: time  # start of the minute, New York time
    vwap: float
    volume: float


class WeeklyData(Protocol):
    def contracts(self, underlying: str, first: date, last: date) -> list[Listed]: ...

    def option_volume(self, symbols: Sequence[str], day: date) -> Mapping[str, float]: ...

    def option_minutes(self, symbols: Sequence[str], day: date) -> Mapping[str, list[Minute]]: ...

    def stock_minutes(self, symbols: Sequence[str], day: date) -> Mapping[str, list[Minute]]: ...


@dataclass(frozen=True)
class Settings:
    holds: tuple[int, ...] = (5, 10)
    kinds: tuple[Kind, ...] = ("call", "put")
    dte: tuple[int, int] = (21, 45)
    close_before_expiry_days: int = 1
    min_option_volume: float = 100
    min_stock_volume: float = 1_000_000
    with_implied_vol: bool = True


@dataclass(frozen=True)
class Candidate:
    """Everything a rule may use. All of it was known at Monday's close."""

    symbol: str
    kind: Kind
    ret5: float | None  # the stock's move over the last 5 trading days, as a fraction
    realized_vol: float | None  # 21 trading days, yearly
    implied_vol: float | None  # yearly, from Monday's last half hour


@dataclass(frozen=True)
class Row:
    monday: date
    candidate: Candidate
    contract: str
    expiry: date
    entry_day: date
    entry: float | None  # per share, before the price gap; None if it never traded that day
    # hold -> price per share; 0.0 if it never traded again before expiry, None if the
    # period ended first (then the row can't be traded)
    exits: Mapping[int, float | None]
    exit_days: Mapping[int, date]
    late: Mapping[int, bool]  # the exit came after the planned day


def window_price(bars: Sequence[Minute], window: tuple[time, time],
                 later: bool = True) -> float | None:  # fmt: skip
    """The average traded price in the window, or (if `later`) the first trade after it that
    day, before the 4 PM close. An order left working would fill there."""
    start, end = window
    inside = [b for b in bars if start <= b.t < end and b.volume > 0]
    if inside:
        return sum(b.vwap * b.volume for b in inside) / sum(b.volume for b in inside)
    if not later:
        return None
    after = sorted((b for b in bars if end <= b.t < CLOSE and b.volume > 0), key=lambda b: b.t)
    return after[0].vwap if after else None


def _bs(spot: float, strike: float, years: float, vol: float, kind: Kind) -> float:
    n = lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2)))  # noqa: E731
    v = vol * math.sqrt(years)
    d1 = (math.log(spot / strike) + (RATE + vol * vol / 2) * years) / v
    d2 = d1 - v
    disc = math.exp(-RATE * years)
    if kind == "call":
        return spot * n(d1) - strike * disc * n(d2)
    return strike * disc * n(-d2) - spot * n(-d1)


def implied_vol(price: float, spot: float, strike: float, years: float, kind: Kind) -> float | None:
    """Black-Scholes implied volatility, or None if the price can't be explained."""
    if price <= 0 or spot <= 0 or strike <= 0 or years <= 0:
        return None
    low, high = 0.01, 5.0
    if not _bs(spot, strike, years, low, kind) <= price <= _bs(spot, strike, years, high, kind):
        return None
    for _ in range(80):
        mid = (low + high) / 2
        low, high = (mid, high) if _bs(spot, strike, years, mid, kind) < price else (low, mid)
    return (low + high) / 2


def decision_days(calendar: Sequence[date], first: date, last: date) -> list[date]:
    """The first trading day of each week."""
    out, seen = [], set()
    for d in calendar:
        week = d.isocalendar()[:2]
        if first <= d <= last and week not in seen:
            out.append(d)
        seen.add(week)
    return out


def _features(store: Store, symbol: str, monday: date) -> tuple[float | None, float | None]:
    closes = View(store, monday).closes(symbol, 22)
    ret5 = closes[-1] / closes[-6] - 1 if len(closes) >= 6 and closes[-6] > 0 else None
    if len(closes) < 22 or min(closes) <= 0:
        return ret5, None
    logs = [math.log(b / a) for a, b in pairwise(closes)]
    return ret5, statistics.stdev(logs) * math.sqrt(252)


SPLIT_CHANGE = 0.2  # a change this big in raw-to-adjusted price means a split


def _splits_during(store: Store, raw: Store, symbol: str, first: date, last: date) -> bool:
    """Whether the stock splits between two days. Splits are announced weeks ahead."""
    a, b = store.bar(symbol, first), store.bar(symbol, last)
    ra, rb = raw.bar(symbol, first), raw.bar(symbol, last)
    if not (a and b and ra and rb) or a.close <= 0 or b.close <= 0:
        return False  # a missing price isn't known on Monday, so it can't be used to leave out
    before, after = ra.close / a.close, rb.close / b.close
    return abs(after / before - 1) > SPLIT_CHANGE


def split_weeks(store: Store, raw: Store, symbols: Sequence[str], mondays: Iterable[date],
                s: Settings) -> list[str]:  # fmt: skip
    """'SYMBOL monday' for each stock-week left out because the stock split during the hold."""
    calendar = store.trading_days("SPY")
    index = {d: i for i, d in enumerate(calendar)}
    out = []
    for monday in mondays:
        end = index[monday] + 1 + max(s.holds)
        if end >= len(calendar):
            continue
        for sym in symbols:
            bars = [x.bar(sym, d) for x in (store, raw) for d in (monday, calendar[end])]
            if all(bars) and _splits_during(store, raw, sym, monday, calendar[end]):
                out.append(f"{sym} {monday}")
    return out


Known = tuple[str, Candidate, Listed]


def candidates(store: Store, raw: Store, data: WeeklyData, symbols: Sequence[str],
               monday: date, entry_day: date, s: Settings) -> list[Known]:  # fmt: skip
    """What was known at Monday's close: (contract, candidate, listing) for each liquid option.

    Reads stock prices up to Monday and option data for Monday only, so it can be rerun on
    prices with the future cut off to prove nothing later leaks in.
    """
    # Shares as traded that day: adjusted volume grows after a later split.
    view = View(raw, monday)
    names = [
        sym for sym in symbols
        if raw.bar(sym, monday) and (view.average_volume(sym) or 0) >= s.min_stock_volume
    ]  # fmt: skip
    # The contract list includes strikes added after Monday. Those had no volume on Monday,
    # so trying the nearest few and taking the first that traded enough skips them.
    nearby: dict[tuple[str, Kind], list[Listed]] = {}
    for sym in names:
        spot = raw.bar(sym, monday).close  # type: ignore[union-attr]
        listed = data.contracts(
            sym, entry_day + timedelta(days=s.dte[0]), entry_day + timedelta(days=s.dte[1])
        )
        for kind in s.kinds:
            mine = [c for c in listed if c.type == kind]
            if not mine:
                continue
            expiry = min(c.expiry for c in mine)
            nearby[(sym, kind)] = sorted(
                (c for c in mine if c.expiry == expiry),
                key=lambda c: (abs(c.strike - spot), c.strike),
            )[:NEAREST]
    if not nearby:
        return []
    volume = data.option_volume([c.symbol for near in nearby.values() for c in near], monday)
    picked: dict[str, tuple[str, Kind, Listed]] = {}
    for (sym, kind), near in nearby.items():
        best = next((c for c in near if volume.get(c.symbol, 0) >= s.min_option_volume), None)
        if best is not None:
            picked[best.symbol] = (sym, kind, best)
    liquid = list(picked)
    monday_bars = data.option_minutes(liquid, monday) if s.with_implied_vol and liquid else {}
    stock_bars = data.stock_minutes(names, monday) if s.with_implied_vol and liquid else {}
    out = []
    for contract in liquid:
        sym, kind, listed = picked[contract]
        ret5, realized = _features(store, sym, monday)
        iv = None
        if s.with_implied_vol:
            option = window_price(monday_bars.get(contract, []), CLOSE_WINDOW, later=False)
            spot = window_price(stock_bars.get(sym, []), CLOSE_WINDOW, later=False)
            years = (listed.expiry - monday).days / 365
            if option and spot:
                iv = implied_vol(option, spot, listed.strike, years, kind)
        out.append((contract, Candidate(sym, kind, ret5, realized, iv), listed))
    return out


def build(store: Store, raw: Store, data: WeeklyData, symbols: Sequence[str],
          mondays: Iterable[date], s: Settings, end: date | None = None) -> list[Row]:  # fmt: skip
    """One row per stock, kind and Monday. `store` is adjusted; `raw` is as traded that day.

    Exits never use a price after `end` (default: the last day there are prices for).
    """
    every_day = store.trading_days("SPY")
    calendar = [d for d in every_day if end is None or d <= end]
    index = {d: i for i, d in enumerate(calendar)}
    longest = max(s.holds)
    rows: list[Row] = []
    for monday in mondays:
        i = index[monday]
        if i + 1 + longest >= len(calendar):
            continue
        entry_day = calendar[i + 1]
        known = candidates(store, raw, data, symbols, monday, entry_day, s)
        # A split during the hold renames the option, so its price can't be followed.
        known = [
            k for k in known
            if not _splits_during(store, raw, k[1].symbol, monday, calendar[i + 1 + longest])
        ]  # fmt: skip
        if not known:
            continue
        liquid = [k[0] for k in known]
        picked = {k[0]: (k[1].symbol, k[1].kind, k[2]) for k in known}
        entry_bars = data.option_minutes(liquid, entry_day)
        planned = {h: calendar[i + 1 + h] for h in s.holds}
        exits = _exits(data, calendar, every_day, index, liquid, picked, planned, s)
        for contract, candidate, listed in known:
            rows.append(
                Row(
                    monday=monday,
                    candidate=candidate,
                    contract=contract,
                    expiry=listed.expiry,
                    entry_day=entry_day,
                    entry=window_price(entry_bars.get(contract, []), ENTRY_WINDOW),
                    exits={h: exits[h][contract][0] for h in s.holds},
                    exit_days={h: exits[h][contract][1] for h in s.holds},
                    late={h: exits[h][contract][2] for h in s.holds},
                )
            )
    return rows


def check_no_peeking(rows: Sequence[Row], store: Store, raw: Store, data: WeeklyData,
                     symbols: Sequence[str], s: Settings, sample: int = 12) -> None:  # fmt: skip
    """Rebuild some Mondays' candidates with every later price removed. A change is a leak."""
    mondays = sorted({r.monday for r in rows})
    for monday in random.Random(0).sample(mondays, min(sample, len(mondays))):  # noqa: S311
        entry_day = next(r.entry_day for r in rows if r.monday == monday)
        cut = candidates(store.cut(monday), raw.cut(monday), data, symbols, monday, entry_day, s)
        before = {(r.contract, r.candidate) for r in rows if r.monday == monday}
        if not before <= {(c, cand) for c, cand, _ in cut}:
            raise LookAheadError(
                f"the candidates for {monday} change once later prices are removed"
            )


class LookAheadError(Exception):
    """Something after Monday's close leaked into what a rule sees."""


def _cut_short(day: date, last_needed: date, calendar: Sequence[date],
               every_day: Sequence[date]) -> bool:  # fmt: skip
    """Whether the period ended on `day` while the option could still have traded."""
    if day != calendar[-1]:
        return False
    if every_day[-1] < last_needed:
        return True  # prices stop before the last useful day, so nobody can tell
    return any(day < d <= last_needed for d in every_day)


def _exits(data: WeeklyData, calendar: Sequence[date], every_day: Sequence[date],
           index: Mapping[date, int], contracts: Sequence[str],
           picked: Mapping[str, tuple[str, Kind, Listed]], planned: Mapping[int, date],
           s: Settings) -> dict[int, dict[str, Exit]]:  # fmt: skip
    """For each hold: (price, day, late). Walks forward if nothing trades; worthless if nothing
    trades before expiry; unknown (None) if the calendar ends first."""
    out: dict[int, dict[str, Exit]] = {}
    gap = timedelta(days=s.close_before_expiry_days)
    last_needed = {c: picked[c][2].expiry - gap for c in contracts}
    latest = {c: max(d for d in calendar if d <= last_needed[c]) for c in contracts}
    for hold, day in planned.items():
        found: dict[str, Exit] = {}
        waiting = {c: min(day, latest[c]) for c in contracts}
        while waiting:
            first_day = min(waiting.values())
            todo = [c for c, d in waiting.items() if d == first_day]
            bars = data.option_minutes(todo, first_day)
            for c in todo:
                price = window_price(bars.get(c, []), ENTRY_WINDOW)
                if price is not None:
                    found[c] = (price, first_day, first_day > min(day, latest[c]))
                    del waiting[c]
                elif first_day >= latest[c]:
                    # Never traded again before expiry: worthless. Or the period ended first.
                    unknown = _cut_short(first_day, last_needed[c], calendar, every_day)
                    found[c] = (None if unknown else 0.0, first_day, True)
                    del waiting[c]
                else:
                    waiting[c] = calendar[index[first_day] + 1]
        out[hold] = found
    return out


# --- testing ideas on the rows ----------------------------------------------------------

Ranker = Callable[[list[Candidate]], list[Candidate]]


@dataclass(frozen=True)
class SimSettings:
    hold: int
    kind: Kind = "call"
    gap_pct: float = 3.0
    max_loss_usd: float = 400
    max_open: int = 5
    entries_per_day: int = 3
    runs: int = 1000


@dataclass(frozen=True)
class Trade:
    row: Row
    paid: float  # per share, with half the gap
    got: float  # per share, less half the gap
    late: bool = False  # sold later than planned because nothing traded

    @property
    def pct(self) -> float:
        return (self.got / self.paid - 1) * 100

    @property
    def usd(self) -> float:
        return (self.got - self.paid) * SHARES


@dataclass
class SimResult:
    trades: list[Trade] = field(default_factory=list)
    control_means: list[float] = field(default_factory=list)  # one per random run
    weeks: int = 0

    @property
    def mean(self) -> float:
        return statistics.fmean(t.pct for t in self.trades) if self.trades else float("nan")

    @property
    def mean_usd(self) -> float:
        return statistics.fmean(t.usd for t in self.trades) if self.trades else float("nan")

    @property
    def control_mean(self) -> float:
        m = [x for x in self.control_means if not math.isnan(x)]
        return statistics.fmean(m) if m else float("nan")

    @property
    def p_value(self) -> float:
        """How often random picks did at least as well, counting this run as one of them."""
        m = self.control_means
        if not m or math.isnan(self.mean):
            return float("nan")
        return (1 + sum(x >= self.mean for x in m)) / (len(m) + 1)

    @property
    def win_share(self) -> float:
        return (
            sum(t.pct > 0 for t in self.trades) / len(self.trades) if self.trades else float("nan")
        )

    @property
    def late_share(self) -> float:
        n = len(self.trades)
        return sum(t.late for t in self.trades) / n if n else 0


def _fill(rows: Sequence[Row], s: SimSettings, held: list[Trade],
          limit: int | None) -> tuple[list[Trade], int]:  # fmt: skip
    """Take rows in order while the owner's limits allow. Returns the scored trades and how many
    slots were used: a trade whose exit is unknown still takes its slot, as it would have on
    Tuesday, but isn't scored."""
    if not rows:
        return [], 0
    entry_day = rows[0].entry_day
    open_now = [t for t in held if t.row.entry_day <= entry_day < t.row.exit_days[s.hold]]
    room = min(s.entries_per_day, s.max_open - len(open_now))
    if limit is not None:
        room = min(room, limit)
    taken: list[Trade] = []
    used = 0
    busy = {t.row.candidate.symbol for t in open_now}
    gap = s.gap_pct / 200
    for r in rows:
        if used >= room:
            break
        if r.entry is None or r.candidate.symbol in busy:
            continue
        paid = r.entry * (1 + gap)
        if paid * SHARES > s.max_loss_usd:
            continue
        got = r.exits[s.hold]
        trade = Trade(r, paid, (got or 0.0) * (1 - gap), r.late[s.hold])
        held.append(trade)
        if got is not None:
            taken.append(trade)
        used += 1
        busy.add(r.candidate.symbol)
    return taken, used


def simulate(rows: Sequence[Row], rank: Ranker, s: SimSettings, seed: int = 0) -> SimResult:
    by_week: dict[date, list[Row]] = {}
    for r in rows:
        if r.candidate.kind == s.kind:
            by_week.setdefault(r.monday, []).append(r)
    result = SimResult()
    held: list[Trade] = []
    counts: dict[date, int] = {}
    # Random runs choose among the candidates the rule ranked, so leaving some out (say, for
    # having no implied volatility) doesn't change the yardstick.
    pools: dict[date, list[Row]] = {}
    for monday in sorted(by_week):
        week = by_week[monday]
        lookup = {(r.candidate.symbol, r.candidate.kind): r for r in week}
        # The rule sees candidates only, never prices or outcomes.
        order = rank([r.candidate for r in week])
        ranked = [lookup[(c.symbol, c.kind)] for c in order if (c.symbol, c.kind) in lookup]
        pools[monday] = ranked
        taken, used = _fill(ranked, s, held, None)
        result.trades += taken
        counts[monday] = used
        result.weeks += bool(taken)
    rng = random.Random(seed)  # noqa: S311  # not for security
    for _ in range(s.runs):
        mine: list[Trade] = []
        book: list[Trade] = []
        for monday in sorted(by_week):
            week = list(pools[monday])
            rng.shuffle(week)
            mine += _fill(week, s, book, counts.get(monday, 0))[0]
        result.control_means.append(statistics.fmean(t.pct for t in mine) if mine else float("nan"))
    return result


# --- the rankings -----------------------------------------------------------------------


def biggest_fallers(candidates: list[Candidate]) -> list[Candidate]:
    """H-008: the stocks that fell most over 5 days come first."""
    usable = [c for c in candidates if c.ret5 is not None]
    return sorted(usable, key=lambda c: (c.ret5, c.symbol))  # type: ignore[arg-type,return-value]


def cheapest_options(candidates: list[Candidate]) -> list[Candidate]:
    """H-003: the highest realized-to-implied volatility comes first."""
    usable = [c for c in candidates if c.realized_vol and c.implied_vol]
    return sorted(usable, key=lambda c: (-c.realized_vol / c.implied_vol, c.symbol))  # type: ignore[operator]


def at_random(candidates: list[Candidate]) -> list[Candidate]:
    """D-002: a fixed scramble, so the run is repeatable."""
    import hashlib

    return sorted(
        candidates, key=lambda c: hashlib.sha256(f"{c.symbol}{c.kind}{c.ret5}".encode()).hexdigest()
    )
