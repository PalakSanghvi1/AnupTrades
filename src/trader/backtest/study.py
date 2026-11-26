"""Stock-only studies: does a rule's pick beat random picks from the same list on the same days?

Decisions use the close of day d. Entries are at the open of d+1, exits at the open `hold`
days later. Nothing about d+1 is visible when deciding.
"""

import random
import statistics
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date

from trader.backtest.history import Store, View
from trader.backtest.rules import Rule

PEEK_CHECK_DAYS = 25

# A rule, or something that builds one from the prices it's given. Building it from a store with
# the future cut off is how the peeking check catches a rule that keeps its own copy of the data.
RuleOrMaker = Rule | Callable[[Store], Rule]


def maker(rule: RuleOrMaker) -> Callable[[Store], Rule]:
    if isinstance(rule, type) or not hasattr(rule, "pick"):
        return rule  # a class or function that builds the rule  # type: ignore[return-value]
    return lambda _store: rule  # type: ignore[return-value]


class Peeking(Exception):
    """The rule's picks change when the future is removed, so it is using the future."""


@dataclass(frozen=True)
class Settings:
    hold: int = 5
    picks: int = 5
    cost_pct: float = 0.05  # each way, as a percent of the price
    min_volume: float = 1_000_000
    seeds: int = 20


@dataclass
class Result:
    trades: list[float] = field(default_factory=list)  # percent, after costs
    control: list[list[float]] = field(default_factory=list)  # one list per seed
    spy: list[float] = field(default_factory=list)  # SPY over the same holding windows
    days: int = 0

    @property
    def mean(self) -> float:
        return statistics.fmean(self.trades) if self.trades else float("nan")

    @property
    def control_means(self) -> list[float]:
        return [statistics.fmean(c) for c in self.control if c]

    @property
    def control_mean(self) -> float:
        m = self.control_means
        return statistics.fmean(m) if m else float("nan")

    @property
    def edge(self) -> float:
        return self.mean - self.control_mean

    @property
    def beaten_share(self) -> float:
        """How many control runs the rule did better than."""
        m = self.control_means
        return sum(self.mean > x for x in m) / len(m) if m else float("nan")

    @property
    def spy_mean(self) -> float:
        return statistics.fmean(self.spy) if self.spy else float("nan")


def eligible(store: Store, view: View, symbols: Sequence[str], s: Settings) -> list[str]:
    out = []
    for sym in symbols:
        if store.bar(sym, view.today) is None:
            continue
        avg = view.average_volume(sym)
        if avg is not None and avg >= s.min_volume:
            out.append(sym)
    return out


def _round_trip(store: Store, sym: str, enter: date, leave: date, s: Settings) -> float | None:
    a, b = store.bar(sym, enter), store.bar(sym, leave)
    if a is None or b is None or a.open <= 0:
        return None
    cost = s.cost_pct / 100
    return ((b.open * (1 - cost)) / (a.open * (1 + cost)) - 1) * 100


def check_no_peeking(rule: RuleOrMaker, store: Store, days: Sequence[date],
                     symbols: Sequence[str], s: Settings) -> None:  # fmt: skip
    """Pick on sample days with the future removed. If anything changes, the rule peeks."""
    make = maker(rule)
    sample = random.Random(0).sample(list(days), min(PEEK_CHECK_DAYS, len(days)))  # noqa: S311
    for day in sample:
        cut_store = store.cut(day)
        full, cut = View(store, day), View(cut_store, day)
        names = eligible(store, full, symbols, s)
        with_future = make(store).pick(full, names, s.picks)
        without = make(cut_store).pick(cut, names, s.picks)
        if with_future != without:
            raise Peeking(f"the rule picks differently on {day} once the future is removed")


def run(rule: RuleOrMaker, store: Store, symbols: Sequence[str], first: date, last: date,
        s: Settings) -> Result:  # fmt: skip
    calendar = store.trading_days("SPY")
    window = [d for d in calendar if first <= d <= last]
    check_no_peeking(rule, store, window, symbols, s)
    rule = maker(rule)(store)
    rngs = [random.Random(seed) for seed in range(s.seeds)]  # noqa: S311
    result = Result(control=[[] for _ in rngs])
    for i, today in enumerate(calendar):
        if not first <= today <= last or i + 1 + s.hold >= len(calendar):
            continue
        enter, leave = calendar[i + 1], calendar[i + 1 + s.hold]
        if leave > last:
            continue
        view = View(store, today)
        names = eligible(store, view, symbols, s)
        chosen = rule.pick(view, names, s.picks)
        trades = [r for x in chosen if (r := _round_trip(store, x, enter, leave, s)) is not None]
        if not trades:
            continue
        result.days += 1
        result.trades += trades
        for rng, bucket in zip(rngs, result.control, strict=True):
            for x in rng.sample(names, min(len(trades), len(names))):
                r = _round_trip(store, x, enter, leave, s)
                if r is not None:
                    bucket.append(r)
        spy = _round_trip(store, "SPY", enter, leave, s)
        if spy is not None:
            result.spy.append(spy)
    return result
