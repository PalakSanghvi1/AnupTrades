"""Runs a written-down option idea with the weekly option study (see weekly.py).

Like runner.py: only ideas registered here can run, each with its settings and pass mark fixed
in code, and the test goes into the log before any data is loaded.
"""

import math
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import date, datetime
from typing import Any

from trader.backtest import weekly
from trader.backtest.history import Store
from trader.backtest.log import OPTIONS_START, PERIODS, Planned, TestLog, TestRefused
from trader.backtest.runner import BENCHMARK, HistoryError, spread

GAPS = (3.0, 6.0)  # the price gap charged per round trip, in percent
JUDGED_GAP, HARSH_GAP = GAPS
MOST_LIKELY_BY_CHANCE = 0.05  # random picks may do as well at most this often
STUDY = weekly.Settings()  # one set of rows serves every idea

# Takes symbols, returns (adjusted daily prices, raw daily prices, option data).
WeeklyLoader = Callable[[Sequence[str]], tuple[Store, Store, weekly.WeeklyData]]


@dataclass(frozen=True)
class OptionIdea:
    id: str
    title: str
    rank: weekly.Ranker
    kinds: tuple[weekly.Kind, ...]
    holds: tuple[int, ...]
    baseline: bool = False  # a yardstick to record, not an idea to pass or fail


OPTION_IDEAS = {
    i.id: i
    for i in (
        OptionIdea(
            "H-008", "Recent losers bounce, traded with calls", weekly.biggest_fallers,
            ("call",), (5,),
        ),
        OptionIdea(
            "H-003", "Cheap options (realized above implied volatility)", weekly.cheapest_options,
            ("call",), (10,),
        ),
        OptionIdea(
            "D-002", "Random calls and puts (a baseline)", weekly.at_random,
            ("call", "put"), (5, 10), baseline=True,
        ),
    )
}  # fmt: skip


Results = dict[tuple[str, int, float], weekly.SimResult]  # by (kind, hold, gap)


@dataclass(frozen=True)
class OptionOutcome:
    test: int
    idea: OptionIdea
    period: str
    first: date
    last: date
    results: Results
    numbers: dict[str, Any]
    verdict: str


def window(store: Store, period: str) -> tuple[date, date]:
    """The period's days that have option prices and room for every exit inside the period."""
    days = store.trading_days(BENCHMARK) if BENCHMARK in store.symbols else []
    if not days:
        raise HistoryError(f"there are no {BENCHMARK} prices, so there's no calendar to test on")
    first, last = PERIODS[period]
    first, last = max(first, OPTIONS_START), last or days[-1]
    inside = [d for d in days if first <= d <= last]
    if not inside:
        raise HistoryError(f"there are no prices between {first} and {last}")
    return inside[0], inside[-1]


def mondays(store: Store, first: date, last: date, longest: int) -> list[date]:
    """Decision days whose planned exits all fall inside the period."""
    calendar = store.trading_days(BENCHMARK)
    index = {d: i for i, d in enumerate(calendar)}
    return [
        m for m in weekly.decision_days(calendar, first, last)
        if index[m] + 1 + longest < len(calendar) and calendar[index[m] + 1 + longest] <= last
    ]  # fmt: skip


def _r(x: float, places: int = 3) -> float | None:
    return None if math.isnan(x) else round(x, places)


def summary(r: weekly.SimResult) -> dict[str, Any]:
    low, high = spread(r.control_means) if r.control_means else (math.nan, math.nan)
    return {
        "trades": len(r.trades),
        "weeks": r.weeks,
        "mean_pct": _r(r.mean),
        "mean_usd": _r(r.mean_usd, 2),
        "random_mean_pct": _r(r.control_mean),
        "random_p5": _r(low),
        "random_p95": _r(high),
        "p_value": _r(r.p_value, 4),
        "win_share": _r(r.win_share),
        "late_share": _r(r.late_share),
    }


def option_verdict(idea: OptionIdea, results: Results) -> str:
    """Passes only with a profit at a 3% gap, random picks rarely as good, and no loss at 6%."""
    if idea.baseline:
        return "baseline recorded (nothing to pass or fail)"
    kind, hold = idea.kinds[0], idea.holds[0]
    judged, harsh = results[(kind, hold, JUDGED_GAP)], results[(kind, hold, HARSH_GAP)]
    if not judged.trades or not judged.control_means:
        return "fails: no trades to judge"
    reasons = []
    if not judged.mean > 0:
        reasons.append(f"it averaged {judged.mean:+.1f}% per trade at a 3% gap, not above zero")
    if not judged.p_value <= MOST_LIKELY_BY_CHANCE:
        reasons.append(
            f"random picks did as well {judged.p_value:.1%} of the time, more than the 5% allowed"
        )
    if not harsh.mean >= 0:
        reasons.append(f"it averaged {harsh.mean:+.1f}% per trade at a 6% gap, a loss")
    if reasons:
        return "fails: " + "; ".join(reasons)
    return (
        f"passes: {judged.mean:+.1f}% per trade at a 3% gap, random picks did as well "
        f"{judged.p_value:.1%} of the time, and {harsh.mean:+.1f}% at a 6% gap"
    )


def run_option_idea(idea_id: str, period: str, symbols: Sequence[str], load: WeeklyLoader,
                    log: TestLog, clock: Callable[[], datetime]) -> OptionOutcome:  # fmt: skip
    """Log the test, then load data and run it. A crash after logging still counts as a use."""
    idea = OPTION_IDEAS.get(idea_id)
    if idea is None:
        raise TestRefused(
            f"{idea_id} isn't an option idea; option ideas: {', '.join(OPTION_IDEAS)}"
        )
    candidates = [s for s in dict.fromkeys(symbols) if s != BENCHMARK]
    sims = {
        (k, h, g): weekly.SimSettings(hold=h, kind=k, gap_pct=g)
        for k in idea.kinds for h in idea.holds for g in GAPS
    }  # fmt: skip
    plan = Planned(
        idea.id,
        period,
        {
            "study": "weekly options",
            "ranking": idea.rank.__name__,
            "rows": asdict(STUDY),
            "sims": [asdict(s) for s in sims.values()],
            "pass": None if idea.baseline else {
                "mean_above_zero_at_gap": JUDGED_GAP,
                "p_value_at_most": MOST_LIKELY_BY_CHANCE,
                "no_loss_at_gap": HARSH_GAP,
            },
            "symbols": candidates,
            "benchmark": BENCHMARK,
        },
    )  # fmt: skip
    number = log.start(plan, clock())
    try:
        store, raw, data = load([*candidates, BENCHMARK])
        first, last = window(store, period)
        days = mondays(store, first, last, max(STUDY.holds))
        rows = weekly.build(store, raw, data, candidates, days, STUDY, end=last)
        weekly.check_no_peeking(rows, store, raw, data, candidates, STUDY)
        results = {key: weekly.simulate(rows, idea.rank, s) for key, s in sims.items()}
        said = option_verdict(idea, results)
        numbers = {
            "first": first,
            "last": last,
            "mondays": len(days),
            "rows": len(rows),
            "rows_without_entry": sum(r.entry is None for r in rows),
            "rows_without_exit": sum(None in r.exits.values() for r in rows),
            "split_weeks_left_out": weekly.split_weeks(store, raw, candidates, days, STUDY),
            "results": {f"{k} hold {h} gap {g:g}%": summary(r) for (k, h, g), r in results.items()},
            "verdict": said,
        }
    except Exception as e:
        log.finish(number, {"verdict": f"no result: {type(e).__name__}: {e}"}, clock())
        raise
    log.finish(number, numbers, clock())
    return OptionOutcome(number, idea, period, first, last, results, numbers, said)


# --- wording ----------------------------------------------------------------------------


def _pct(x: float | None) -> str:
    return "?" if x is None else f"{x:+.1f}%"


def explain(o: OptionOutcome) -> list[str]:
    """A plain-language summary for someone new to options."""
    n = o.numbers
    lines = [
        f"Test {o.test}: {o.idea.id} {o.idea.title}, {o.period} period ({o.first} to {o.last}).",
        f"{n['mondays']} weeks, {n['rows']:,} option candidates.",
    ]
    if n["split_weeks_left_out"]:
        lines.append(
            f"Left out {len(n['split_weeks_left_out'])} stock-week(s) where the stock split "
            "during the hold, because the option's price can't be followed across a split."
        )
    for label, s in n["results"].items():
        if not s["trades"]:
            lines.append(f"{label}: no trades.")
            continue
        lines.append(
            f"{label}: {s['trades']} trades, average {_pct(s['mean_pct'])} per trade "
            f"(${s['mean_usd']:+,.0f}); random picks averaged {_pct(s['random_mean_pct'])}, "
            f"middle 90% of random runs {_pct(s['random_p5'])} to {_pct(s['random_p95'])}; "
            f"random did as well {s['p_value']:.1%} of the time; "
            f"{s['win_share']:.0%} of trades made money."
        )
    lines += [
        f"Verdict: {o.verdict}.",
        "What this means:",
        "- Each trade is one option contract (100 shares), bought Tuesday morning at the "
        "average traded price and sold the same way after the holding days, with the price gap "
        "charged on top.",
        "- Random picks: the same number of options chosen by chance from the same Monday's "
        "list, 1,000 times. An idea counts only if random picks rarely do as well.",
        "- The 50 stocks were chosen in November 2026, so this says nothing about other stocks, "
        "and past results look better than they would have been at the time.",
        f"- Recorded as test {o.test} in kb/trading/test-log.jsonl.",
    ]
    return lines
