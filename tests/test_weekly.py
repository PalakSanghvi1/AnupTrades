"""The weekly option study, on made-up data where the right answers are known."""

import math
import random
from dataclasses import fields, replace
from datetime import UTC, date, datetime, time, timedelta
from types import SimpleNamespace

import pytest

from trader import cli
from trader.backtest import option_runner, weekly
from trader.backtest.history import Bar, Store
from trader.backtest.log import OPTIONS_START, TestLog, TestRefused
from trader.backtest.options_sim import Listed
from trader.backtest.runner import HistoryError
from trader.backtest.weekly import Candidate, Minute

SYMBOLS = [f"S{i:02d}" for i in range(10)]


def weekdays(first=date(2024, 1, 1), n=200):
    out, d = [], first
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


DAYS = weekdays()


def walk(seed):
    rng = random.Random(seed)
    price, out = 50.0, []
    for d in DAYS:
        opening = price * math.exp(rng.gauss(0, 0.002))
        price = opening * math.exp(rng.gauss(0, 0.02))
        out.append(Bar(d, opening, max(opening, price), min(opening, price), price, 3_000_000))
    return out


STORE = Store({**{s: walk(i) for i, s in enumerate(SYMBOLS)}, "SPY": walk(99)})


def noisy(sym, kind, day):
    """A price that wanders, the same every time for the same option and day."""
    return 2.0 * random.Random(f"{sym}{kind}{day}").uniform(0.5, 1.5)


class FakeData:
    """Each stock has one call and one put a month. Options trade at a price set by `value`."""

    def __init__(self, store=STORE, volume=500, value=None, gaps=()):
        self.store, self.volume, self.gaps = store, volume, set(gaps)
        self.value = value or noisy
        self.asked = []

    def contracts(self, underlying, first, last):
        expiry = first + timedelta(days=7)
        out = []
        for k in (40, 45, 50, 55, 60):
            out.append(Listed(f"{underlying}|call|{k}|{expiry}", "call", float(k), expiry))
            out.append(Listed(f"{underlying}|put|{k}|{expiry}", "put", float(k), expiry))
        return out

    def option_volume(self, symbols, day):
        return dict.fromkeys(symbols, self.volume)

    def option_minutes(self, symbols, day):
        self.asked.append(day)
        out = {}
        for c in symbols:
            sym, kind, *_ = c.split("|")
            if (c, day) in self.gaps or day in self.gaps:
                out[c] = []
                continue
            price = self.value(sym, kind, day)
            out[c] = [Minute(time(10, m), price, 10) for m in range(0, 30)]
            out[c] += [Minute(time(15, 30 + m), price, 10) for m in range(30)]
        return out

    def stock_minutes(self, symbols, day):
        return {s: [Minute(time(15, 45), self.store.bar(s, day).close, 100)] for s in symbols}


SETTINGS = weekly.Settings(holds=(5, 10), kinds=("call", "put"))


def build(data=None, s=SETTINGS, store=STORE):
    mondays = weekly.decision_days(store.trading_days("SPY"), DAYS[30], DAYS[150])
    return weekly.build(store, store, data or FakeData(), SYMBOLS, mondays, s)


# --- prices and dates -------------------------------------------------------------------


def test_window_price_is_volume_weighted():
    bars = [
        Minute(time(10, 0), 1.0, 10),
        Minute(time(10, 10), 2.0, 30),
        Minute(time(11, 0), 9.0, 99),
    ]
    assert weekly.window_price(bars, weekly.ENTRY_WINDOW) == pytest.approx(1.75)


def test_window_price_falls_back_to_the_next_trade_that_day():
    bars = [
        Minute(time(9, 45), 5.0, 10),
        Minute(time(11, 0), 3.0, 10),
        Minute(time(12, 0), 4.0, 10),
    ]
    assert weekly.window_price(bars, weekly.ENTRY_WINDOW) == 3.0
    assert weekly.window_price([Minute(time(9, 45), 5.0, 10)], weekly.ENTRY_WINDOW) is None


@pytest.mark.parametrize("kind", ["call", "put"])
def test_implied_vol_recovers_the_volatility(kind):
    price = weekly._bs(100, 105, 30 / 365, 0.35, kind)
    assert weekly.implied_vol(price, 100, 105, 30 / 365, kind) == pytest.approx(0.35, abs=1e-6)


@pytest.mark.parametrize(
    "args", [(0.0, 100, 100, 0.1), (200.0, 100, 100, 0.1), (1.0, 100, 100, 0.0)]
)
def test_impossible_prices_have_no_implied_vol(args):
    assert weekly.implied_vol(*args, "call") is None


def test_decision_days_are_the_first_trading_day_of_each_week():
    days = [
        date(2024, 1, 2),
        date(2024, 1, 3),
        date(2024, 1, 9),
        date(2024, 1, 16),
        date(2024, 1, 17),
    ]
    assert weekly.decision_days(days, days[0], days[-1]) == [
        date(2024, 1, 2),
        date(2024, 1, 9),
        date(2024, 1, 16),
    ]


# --- building rows ----------------------------------------------------------------------


def test_rows_use_the_option_nearest_mondays_close_and_enter_tuesday():
    rows = build()
    assert rows
    for r in rows:
        close = STORE.bar(r.candidate.symbol, r.monday).close
        strike = float(r.contract.split("|")[2])
        assert abs(strike - close) <= 2.5 or strike in (40.0, 60.0)
        assert r.entry_day > r.monday
        assert r.exit_days[5] > r.entry_day


def test_a_rule_sees_nothing_from_after_monday():
    assert {f.name for f in fields(Candidate)} == {
        "symbol",
        "kind",
        "ret5",
        "realized_vol",
        "implied_vol",
    }


def test_candidates_dont_change_when_the_future_changes():
    """Rebuild with every price after each Monday scrambled: the candidates must be the same."""
    rows = build(s=weekly.Settings(holds=(5,), kinds=("call",)))
    for monday in sorted({r.monday for r in rows})[:5]:
        rng = random.Random(1)
        changed = Store({
            s: [b if b.day <= monday else Bar(b.day, b.open * rng.uniform(0.5, 2), b.high * 3, b.low / 3,
                                             b.close * rng.uniform(0.5, 2), b.volume) for b in STORE.upto(s, DAYS[-1])]
            for s in [*SYMBOLS, "SPY"]
        })  # fmt: skip
        again = weekly.build(
            changed,
            changed,
            FakeData(changed),
            SYMBOLS,
            [monday],
            weekly.Settings(holds=(5,), kinds=("call",)),
        )
        assert [r.candidate for r in again] == [r.candidate for r in rows if r.monday == monday]


def test_features_are_right():
    rows = build(s=weekly.Settings(holds=(5,), kinds=("call",)))
    r = rows[0]
    closes = [b.close for b in STORE.upto(r.candidate.symbol, r.monday)]
    assert r.candidate.ret5 == pytest.approx(closes[-1] / closes[-6] - 1)
    assert r.candidate.realized_vol > 0
    assert r.candidate.implied_vol is not None


def test_illiquid_options_are_left_out():
    assert build(FakeData(volume=99)) == []


def test_a_missing_exit_walks_forward_and_is_marked_late():
    rows = build(s=weekly.Settings(holds=(5,), kinds=("call",)))
    planned = rows[0].exit_days[5]
    data = FakeData(gaps={planned})
    again = [
        r
        for r in build(data, weekly.Settings(holds=(5,), kinds=("call",)))
        if r.monday == rows[0].monday
    ]
    assert all(r.exit_days[5] > planned and r.late[5] for r in again)


def test_an_option_that_never_trades_again_is_worthless():
    def value(sym, kind, day):
        return 2.0

    rows = build(s=weekly.Settings(holds=(5,), kinds=("call",)))
    after = {d for d in DAYS if d > rows[0].entry_day}
    data = FakeData(value=value, gaps=after)
    again = [
        r
        for r in build(data, weekly.Settings(holds=(5,), kinds=("call",)))
        if r.monday == rows[0].monday
    ]
    assert again and all(r.exits[5] == 0.0 for r in again)


def test_exits_never_go_past_the_day_before_expiry():
    for r in build():
        assert r.exit_days[10] <= r.expiry - timedelta(days=1)


# --- simulating -------------------------------------------------------------------------


def priced(winners):
    """Calls on `winners` double between entry and exit; the rest lose half."""

    def value(sym, kind, day):
        start = DAYS[0]
        week = (day - start).days // 7
        return 2.0 * (1.5 if sym in winners else 0.75) ** (week % 3)

    return value


def test_a_rule_that_knows_nothing_lands_among_random_runs():
    rows = build(s=weekly.Settings(holds=(5,), kinds=("call",)))
    r = weekly.simulate(rows, weekly.at_random, weekly.SimSettings(hold=5, gap_pct=0, runs=300))
    assert 0.05 < r.p_value < 0.95


def test_a_rule_that_picks_real_winners_is_found():
    rows = build(
        FakeData(value=priced({"S01", "S02", "S03"})), weekly.Settings(holds=(5,), kinds=("call",))
    )

    def picks_winners(cands):
        return sorted(cands, key=lambda c: (c.symbol not in {"S01", "S02", "S03"}, c.symbol))

    r = weekly.simulate(rows, picks_winners, weekly.SimSettings(hold=5, gap_pct=0, runs=300))
    assert r.mean > r.control_mean
    assert r.p_value < 0.01


def test_the_owners_limits_apply():
    rows = build(s=weekly.Settings(holds=(10,), kinds=("call",)))
    r = weekly.simulate(
        rows, weekly.biggest_fallers, weekly.SimSettings(hold=10, gap_pct=0, runs=5)
    )
    for day in DAYS:
        open_now = [t for t in r.trades if t.row.entry_day <= day < t.row.exit_days[10]]
        assert len(open_now) <= 5
        assert len({t.row.candidate.symbol for t in open_now}) == len(open_now)
        assert sum(t.row.entry_day == day for t in r.trades) <= 3


def test_the_price_limit_applies_with_the_gap():
    rows = build(FakeData(value=lambda s, k, d: 3.95), weekly.Settings(holds=(5,), kinds=("call",)))
    assert weekly.simulate(
        rows, weekly.at_random, weekly.SimSettings(hold=5, gap_pct=0, runs=1)
    ).trades
    assert not weekly.simulate(
        rows, weekly.at_random, weekly.SimSettings(hold=5, gap_pct=3, runs=1)
    ).trades


def test_the_gap_costs_money():
    rows = build(s=weekly.Settings(holds=(5,), kinds=("call",)))
    free = weekly.simulate(rows, weekly.at_random, weekly.SimSettings(hold=5, gap_pct=0, runs=1))
    paid = weekly.simulate(rows, weekly.at_random, weekly.SimSettings(hold=5, gap_pct=6, runs=1))
    assert paid.mean == pytest.approx((1 - 0.03) / (1 + 0.03) * (free.mean + 100) - 100)


def test_random_runs_match_the_rules_counts():
    rows = build(s=weekly.Settings(holds=(5,), kinds=("call",)))
    r = weekly.simulate(
        rows, weekly.biggest_fallers, weekly.SimSettings(hold=5, gap_pct=0, runs=20)
    )
    assert len(r.control_means) == 20


def test_rankings():
    a = Candidate("A", "call", -0.05, 0.4, 0.2)
    b = Candidate("B", "call", 0.02, 0.3, 0.3)
    c = Candidate("C", "call", None, None, None)
    assert weekly.biggest_fallers([b, c, a]) == [a, b]
    assert weekly.cheapest_options([b, c, a]) == [a, b]


def test_the_runtime_peeking_check_passes_honest_rows_and_catches_a_leak():
    s = weekly.Settings(holds=(5,), kinds=("call",))
    rows = build(s=s)
    weekly.check_no_peeking(rows, STORE, STORE, FakeData(), SYMBOLS, s)
    fake = weekly.Candidate(rows[0].candidate.symbol, "call", 0.99, None, None)
    leaked = [replace(rows[0], candidate=fake), *rows[1:]]
    with pytest.raises(weekly.LookAheadError):
        weekly.check_no_peeking(leaked, STORE, STORE, FakeData(), SYMBOLS, s, sample=100)


def test_a_split_during_the_hold_leaves_the_stock_out():
    s = weekly.Settings(holds=(5,), kinds=("call",))
    monday = weekly.decision_days(DAYS, DAYS[40], DAYS[60])[0]
    raw = Store({
        sym: [Bar(b.day, b.open, b.high, b.low, b.close * (10 if sym == "S01" and b.day <= monday else 1), b.volume)
              for b in STORE.upto(sym, DAYS[-1])]
        for sym in [*SYMBOLS, "SPY"]
    })  # fmt: skip
    rows = weekly.build(STORE, raw, FakeData(), SYMBOLS, [monday], s)
    assert rows and "S01" not in {r.candidate.symbol for r in rows}


# --- running a written-down option idea -------------------------------------------------

NOW = datetime(2026, 12, 1, tzinfo=UTC)


@pytest.fixture
def log(tmp_path):
    ideas = tmp_path / "hypotheses.md"
    ideas.write_text("## H-008 Calls\n## H-003 Cheap\n## D-002 Random\n## H-001 Stocks\n")
    return TestLog(tmp_path / "kb" / "trading" / "test-log.jsonl", ideas)


class Loader:
    def __init__(self, log):
        self.log, self.seen = log, []

    def __call__(self, symbols):
        self.seen.append([e["event"] for e in self.log.entries()])
        return STORE, STORE, FakeData()


def run_option(log, idea="H-008", period="explore", load=None):
    return option_runner.run_option_idea(
        idea, period, [*SYMBOLS, "SPY"], load or Loader(log), log, lambda: NOW
    )


def test_an_option_test_is_logged_before_any_data_is_loaded(log):
    load = Loader(log)
    out = run_option(log, load=load)
    assert load.seen == [["started"]]
    started, finished = log.entries()
    assert started["settings"]["ranking"] == "biggest_fallers"
    assert started["settings"]["pass"]["p_value_at_most"] == 0.05
    assert "SPY" not in started["settings"]["symbols"]
    assert finished["result"]["verdict"] == out.verdict
    assert set(out.results) == {("call", 5, 3.0), ("call", 5, 6.0)}


def test_the_explore_period_starts_with_option_prices_and_keeps_exits_inside(log):
    out = run_option(log)
    assert out.first >= OPTIONS_START
    calendar = STORE.trading_days("SPY")
    for r in out.results[("call", 5, 3.0)].trades:
        assert r.row.monday >= OPTIONS_START
        assert calendar[calendar.index(r.row.entry_day) + 10] <= out.last


def test_a_failed_option_test_still_uses_its_period(log):
    with pytest.raises(HistoryError):
        run_option(log, period="check")  # the made-up prices end long before it
    assert "no result" in log.entries()[-1]["result"]["verdict"]
    with pytest.raises(TestRefused, match="already used"):
        run_option(log, period="check")


def test_the_baseline_runs_calls_and_puts_at_both_holds_and_gaps(log):
    out = run_option(log, idea="D-002")
    assert len(out.results) == 8
    assert out.verdict.startswith("baseline")


def test_only_registered_option_ideas_run(log):
    with pytest.raises(TestRefused):
        run_option(log, idea="H-001")
    assert log.entries() == []


def stub(mean, p, trades=10):
    return SimpleNamespace(mean=mean, p_value=p, trades=[0] * trades, control_means=[0.0])


@pytest.mark.parametrize(
    ("at3", "p", "at6", "passes"),
    [
        (5.0, 0.01, 1.0, True),
        (5.0, 0.01, 0.0, True),
        (0.0, 0.01, 1.0, False),  # no profit at 3%
        (5.0, 0.06, 1.0, False),  # random did as well too often
        (5.0, 0.01, -0.1, False),  # a loss at 6%
    ],
)
def test_the_option_pass_mark(at3, p, at6, passes):
    idea = option_runner.OPTION_IDEAS["H-008"]
    said = option_runner.option_verdict(
        idea, {("call", 5, 3.0): stub(at3, p), ("call", 5, 6.0): stub(at6, p)}
    )
    assert said.startswith("passes") is passes


def test_no_trades_fails(log):
    idea = option_runner.OPTION_IDEAS["H-003"]
    empty = stub(float("nan"), float("nan"), trades=0)
    said = option_runner.option_verdict(idea, {("call", 10, 3.0): empty, ("call", 10, 6.0): empty})
    assert said == "fails: no trades to judge"


def test_the_cli_sends_option_ideas_to_the_option_study(log, monkeypatch, capsys):
    monkeypatch.setattr(cli, "weekly_source", lambda: Loader(log))
    monkeypatch.setattr(cli, "history_log", lambda: log)
    monkeypatch.setattr(cli, "history_source", lambda: pytest.fail("used the stock study"))
    assert cli.main(["backtest", "h-008", "--period", "explore"]) == cli.EXIT_OK
    assert "option candidates" in capsys.readouterr().out


def test_late_share_counts_the_simulated_hold():
    rows = build(data=FakeData(gaps={DAYS[60]}))
    r = weekly.simulate(rows, weekly.at_random, weekly.SimSettings(hold=10, runs=1))
    assert r.late_share == sum(t.row.late[10] for t in r.trades) / len(r.trades)


# --- points from the review -------------------------------------------------------------


def test_a_strike_with_no_volume_on_monday_gives_way_to_the_next_nearest():
    class Unlisted(FakeData):
        def option_volume(self, symbols, day):
            # The strike nearest the price didn't exist yet on Monday.
            near = {}
            for c in symbols:
                sym, kind, *_ = c.split("|")
                near.setdefault((sym, kind), []).append(c)
            out = dict.fromkeys(symbols, 500)
            for (sym, _kind), listed in near.items():
                spot = STORE.bar(sym, day).close
                nearest = min(listed, key=lambda c: (abs(float(c.split("|")[2]) - spot), c))
                out[nearest] = 0
            return out

    s = weekly.Settings(holds=(5,), kinds=("call",))
    plain, shifted = build(s=s), build(Unlisted(), s=s)
    assert len(plain) == len(shifted)
    assert all(a.contract != b.contract for a, b in zip(plain, shifted, strict=True))


def test_implied_vol_uses_only_mondays_last_half_hour():
    late = [Minute(time(16, 0), 9.9, 10)]
    assert weekly.window_price(late, weekly.CLOSE_WINDOW, later=False) is None
    assert weekly.window_price(late, weekly.ENTRY_WINDOW) is None  # after the close


def test_a_missing_price_later_doesnt_remove_a_stock_on_monday():
    s = weekly.Settings(holds=(5,), kinds=("call",))
    monday = weekly.decision_days(DAYS, DAYS[40], DAYS[60])[0]
    tenth = DAYS[DAYS.index(monday) + 11]
    holed = Store({
        sym: [b for b in STORE.upto(sym, DAYS[-1]) if not (sym == "S01" and b.day == tenth)]
        for sym in [*SYMBOLS, "SPY"]
    })  # fmt: skip
    rows = weekly.build(holed, holed, FakeData(), SYMBOLS, [monday], s)
    assert "S01" in {r.candidate.symbol for r in rows}


def test_exits_stop_at_the_end_of_the_period():
    s = weekly.Settings(holds=(5,), kinds=("call",))
    monday = weekly.decision_days(DAYS, DAYS[40], DAYS[60])[0]
    planned = DAYS[DAYS.index(monday) + 6]
    rows = weekly.build(STORE, STORE, FakeData(gaps={planned}), SYMBOLS, [monday], s, end=planned)
    assert rows and all(r.exits[5] is None for r in rows)
    r = weekly.simulate(rows, weekly.at_random, weekly.SimSettings(hold=5, runs=1))
    assert r.trades == []


def test_random_runs_choose_only_among_what_the_rule_ranked():
    rows = build(s=weekly.Settings(holds=(5,), kinds=("call",)))

    def only_one(candidates):
        return sorted(candidates, key=lambda c: c.symbol)[:1]

    r = weekly.simulate(rows, only_one, weekly.SimSettings(hold=5, runs=20))
    assert r.trades and all(m == pytest.approx(r.mean) for m in r.control_means)


def test_a_trade_with_an_unknown_exit_still_takes_its_slot():
    rows = build(s=weekly.Settings(holds=(5,), kinds=("call",)))
    monday = rows[0].monday
    first = min((r for r in rows if r.monday == monday), key=lambda r: r.candidate.symbol)
    rows = [replace(r, exits={5: None}) if r is first else r for r in rows]

    def by_name(candidates):
        return sorted(candidates, key=lambda c: c.symbol)

    r = weekly.simulate(rows, by_name, weekly.SimSettings(hold=5, entries_per_day=1, runs=1))
    assert monday not in {t.row.monday for t in r.trades}  # the runner-up wasn't bought


@pytest.mark.parametrize("holiday", [True, False])
def test_a_period_ending_just_before_a_holiday_still_knows_a_worthless_option(holiday):
    s = weekly.Settings(holds=(5,), kinds=("call",))
    monday = weekly.decision_days(DAYS, DAYS[40], DAYS[60])[0]
    entry = DAYS[DAYS.index(monday) + 1]
    last_needed = entry + timedelta(days=27)  # the made-up options expire 28 days after entry
    end = max(d for d in DAYS if d <= last_needed - timedelta(days=4))
    store = Store({
        sym: [b for b in STORE.upto(sym, DAYS[-1])
              if not (holiday and sym == "SPY" and end < b.day <= last_needed)]
        for sym in [*SYMBOLS, "SPY"]
    })  # fmt: skip
    after = {d for d in DAYS if d > entry}
    rows = weekly.build(store, store, FakeData(gaps=after), SYMBOLS, [monday], s, end=end)
    assert rows and all(r.exits[5] == (0.0 if holiday else None) for r in rows)
