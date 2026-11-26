"""Runs a written-down idea on past prices. The test goes into the log before anything is loaded.

Only ideas registered here can run, each with its settings and pass mark fixed in code, so a
result can't be bought by changing them after a look.
"""

import math
import statistics
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from typing import Any

from trader.backtest import study
from trader.backtest.history import Store
from trader.backtest.log import PERIODS, Planned, TestLog, TestRefused
from trader.backtest.rules import RecentLosers, Rule, Useless
from trader.config import PROJECT_ROOT

LOG_PATH = PROJECT_ROOT / "kb" / "trading" / "test-log.jsonl"
HYPOTHESES = PROJECT_ROOT / "kb" / "trading" / "hypotheses.md"
BENCHMARK = "SPY"

PASS_SHARE = 0.95  # an idea must beat at least this share of the random runs
# The tester check runs the useless rule this many ways. Their average must be within this
# many standard errors of random picks, and only a few may fall outside the random runs'
# middle 90% (about 10% would by chance).
SCRAMBLES = 30
FAIR_ERRORS = 3
MOST_OUTSIDE = 0.25
GAP_DAYS = 7  # prices that start or stop this many days inside the period are reported

# Takes symbols, returns their daily prices.
Loader = Callable[[Sequence[str]], Store]


class HistoryError(Exception):
    """The past prices can't support this test."""


@dataclass(frozen=True)
class Idea:
    id: str
    title: str
    rule: Rule
    settings: study.Settings
    hurdle: float | None  # points per holding period over the control; None for a tester check
    scrambles: int = 0  # for a tester check: how many ways to run it

    @property
    def checks_tester(self) -> bool:
        return self.hurdle is None


# 100 random runs, so beating 95% of them is a real bar and their spread is well measured.
STOCK_STUDY = study.Settings(hold=5, picks=5, cost_pct=0.05, seeds=100)

IDEAS = {
    i.id: i
    for i in (
        # 0.9 points per 5 days is what one call needs to break even at a 2% price gap.
        Idea("H-001", "Recent losers bounce", RecentLosers(), STOCK_STUDY, hurdle=0.9),
        Idea(
            "D-001",
            "Useless rule (a check of the tester)",
            Useless(),
            STOCK_STUDY,
            hurdle=None,
            scrambles=SCRAMBLES,
        ),
    )
}


@dataclass(frozen=True)
class Outcome:
    test: int
    idea: Idea
    period: str
    first: date
    last: date
    result: study.Result
    numbers: dict[str, Any]  # what went into the log
    verdict: str
    data_gaps: dict[str, str]  # symbol -> what's missing within the period


def _r(x: float, places: int = 3) -> float | None:
    return None if math.isnan(x) else round(x, places)


def spread(means: Sequence[float]) -> tuple[float, float]:
    """The 5th and 95th percentile of the random runs' averages."""
    if len(means) < 2:
        return (means[0], means[0]) if means else (math.nan, math.nan)
    cuts = statistics.quantiles(means, n=20, method="inclusive")
    return cuts[0], cuts[-1]


def beaten(result: study.Result) -> tuple[int, int]:
    """How many random runs the rule beat, out of how many."""
    m = result.control_means
    return sum(result.mean > x for x in m), len(m)


def _tester_verdict(result: study.Result, scrambles: Sequence[float]) -> str:
    """Fair if the useless rule, run many ways, looks like random picks."""
    if not result.trades or len(result.control_means) < 2 or len(scrambles) < 2:
        return "TESTER PROBLEM: not enough trades or runs to compare"
    low, high = spread(result.control_means)
    average = statistics.fmean(scrambles)
    error = statistics.stdev(scrambles) / math.sqrt(len(scrambles))
    outside = sum(not low <= m <= high for m in scrambles)
    gap = average - result.control_mean
    summary = (
        f"{len(scrambles)} scrambles of the useless rule averaged {average:+.3f}% against random "
        f"picks' {result.control_mean:+.3f}% (a gap of {gap:+.3f}, chance allows about "
        f"{FAIR_ERRORS * error:.3f}); {outside} of {len(scrambles)} fell outside the random runs' "
        f"middle 90%"
    )
    if abs(gap) <= FAIR_ERRORS * error and outside <= MOST_OUTSIDE * len(scrambles):
        return f"tester looks fair: {summary}"
    return f"TESTER PROBLEM: {summary}"


def verdict(idea: Idea, result: study.Result, scrambles: Sequence[float] = ()) -> str:
    """One line. An idea passes only if it clears the hurdle and beats nearly every random run."""
    hurdle = idea.hurdle
    if hurdle is None:
        return _tester_verdict(result, scrambles)
    won, runs = beaten(result)
    if not result.trades or not runs:
        return "fails: no trades to judge"
    edge = result.edge
    reasons = []
    if not edge >= hurdle:
        reasons.append(f"the difference {edge:+.2f} points is below the {hurdle:.2f} hurdle")
    if not result.beaten_share >= PASS_SHARE:
        needed = math.ceil(PASS_SHARE * runs)
        reasons.append(f"it beat {won} of {runs} random runs and needed {needed}")
    if reasons:
        return "fails: " + "; ".join(reasons)
    return (
        f"passes: the difference {edge:+.2f} points meets the {hurdle:.2f} hurdle "
        f"and it beat {won} of {runs} random runs"
    )


def gaps(store: Store, symbols: Sequence[str], first: date, last: date) -> dict[str, str]:
    """Symbols whose prices don't cover the whole period."""
    out = {}
    have = set(store.symbols)
    for s in symbols:
        days = [d for d in store.trading_days(s) if first <= d <= last] if s in have else []
        if not days:
            out[s] = "no prices in this period"
            continue
        notes = []
        if days[0] > first + timedelta(days=GAP_DAYS):
            notes.append(f"starts {days[0]}")
        if days[-1] < last - timedelta(days=GAP_DAYS):
            notes.append(f"stops {days[-1]}")
        if notes:
            out[s] = ", ".join(notes)
    return out


def _window(store: Store, period: str) -> tuple[date, date]:
    if BENCHMARK not in store.symbols or not store.trading_days(BENCHMARK):
        raise HistoryError(f"there are no {BENCHMARK} prices, so there's no calendar to test on")
    first, last = PERIODS[period]
    end = last or store.trading_days(BENCHMARK)[-1]
    if not [d for d in store.trading_days(BENCHMARK) if first <= d <= end]:
        raise HistoryError(f"there are no prices between {first} and {end}")
    return first, end


def run_idea(idea_id: str, period: str, symbols: Sequence[str], load: Loader, log: TestLog,
             clock: Callable[[], datetime]) -> Outcome:  # fmt: skip
    """Log the test, then load prices and run it. A crash after logging still counts as a use."""
    idea = IDEAS.get(idea_id)
    if idea is None:
        raise TestRefused(f"{idea_id} can't be run yet; runnable ideas: {', '.join(IDEAS)}")
    # Picks come only from the owner's list. The benchmark is loaded for the calendar and the
    # comparison, and is never a pick.
    candidates = [s for s in dict.fromkeys(symbols) if s != BENCHMARK]
    plan = Planned(
        idea.id,
        period,
        {
            "rule": idea.rule.name,
            **asdict(idea.settings),
            "hurdle": idea.hurdle,
            "scrambles": idea.scrambles,
            "symbols": candidates,
            "benchmark": BENCHMARK,
        },
    )
    number = log.start(plan, clock())
    try:
        store = load([*candidates, BENCHMARK])
        first, last = _window(store, period)
        result = study.run(idea.rule, store, candidates, first, last, idea.settings)
        scrambles = [result.mean] + [
            study.run(
                Useless(salt=f"scramble-{k}"), store, candidates, first, last,
                study.Settings(**{**asdict(idea.settings), "seeds": 0}),
            ).mean
            for k in range(1, idea.scrambles)
        ]  # fmt: skip
        low, high = spread(result.control_means)
        found = gaps(store, [*candidates, BENCHMARK], first, last)
        said = verdict(idea, result, scrambles)
        numbers = {
            "first": first,
            "last": last,
            "trades": len(result.trades),
            "days": result.days,
            "mean": _r(result.mean),
            "control_mean": _r(result.control_mean),
            "edge": _r(result.edge),
            "control_p5": _r(low),
            "control_p95": _r(high),
            "beaten_share": _r(result.beaten_share),
            "spy_mean": _r(result.spy_mean),
            "hurdle": idea.hurdle,
            "scramble_means": [_r(m) for m in scrambles] if idea.scrambles else None,
            "data_gaps": found,
            "verdict": said,
        }
    except Exception as e:
        log.finish(number, {"verdict": f"no result: {type(e).__name__}: {e}"}, clock())
        raise
    log.finish(number, numbers, clock())
    return Outcome(number, idea, period, first, last, result, numbers, said, found)


# --- wording ----------------------------------------------------------------------------


def _pct(x: float | None) -> str:
    return "?" if x is None else f"{x:+.2f}%"


def explain(o: Outcome) -> list[str]:
    """A plain-language summary for someone new to this."""
    n, hold = o.numbers, o.idea.settings.hold
    won, runs = beaten(o.result)
    lines = [
        f"Test {o.test}: {o.idea.id} {o.idea.title}, {o.period} period ({o.first} to {o.last}).",
        f"{n['trades']:,} trades on {n['days']:,} days.",
    ]
    if not n["trades"]:
        lines.append("There were no trades, so there's nothing to compare.")
    else:
        edge = "?" if n["edge"] is None else f"{n['edge']:+.2f}"
        line = (
            f"Picks averaged {_pct(n['mean'])} per {hold} days after costs; random picks averaged "
            f"{_pct(n['control_mean'])}; difference {edge} points"
        )
        if o.idea.hurdle is not None:
            line += f"; needed {o.idea.hurdle:+.2f}"
        lines.append(
            f"{line}. Beat {won} of {runs} random runs. SPY averaged {_pct(n['spy_mean'])}."
        )
        lines.append(
            f"The middle 90% of random runs averaged between {_pct(n['control_p5'])} and "
            f"{_pct(n['control_p95'])}."
        )
    lines.append(f"Verdict: {o.verdict}.")
    if o.data_gaps:
        lines.append(f"Prices don't cover the whole period for {len(o.data_gaps)} symbol(s):")
        lines += [f"  {s}: {why}" for s, why in sorted(o.data_gaps.items())]
    lines += [
        "What this means:",
        f"- Random picks: the same number of stocks, chosen by chance from the same list on the "
        f"same days, held the same {hold} days with the same costs. An idea only counts if it "
        "beats them clearly.",
    ]
    if o.idea.checks_tester:
        lines.append(
            "- This rule can't know anything, so it should land among the random runs. If it "
            "doesn't, the tester itself is wrong and no other result can be trusted."
        )
    else:
        lines.append(
            f"- Needed: the extra return over random picks that a single option trade must earn "
            f"to pay for its price gap. Passing also needs beating at least {PASS_SHARE:.0%} of "
            "the random runs."
        )
    lines += [
        "- SPY: simply holding the S&P 500 fund over the same days, for comparison.",
        "- The stock list was chosen in November 2026, so past results look better than they "
        "would have been: companies that later did badly never made the list.",
        f"- Recorded as test {o.test} in kb/trading/test-log.jsonl.",
    ]
    return lines
