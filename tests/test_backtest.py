"""The history tester, on made-up prices where the right answer is known."""

import json
import math
import random
from datetime import UTC, date, datetime, timedelta

import pytest

from trader.backtest import options_sim, study
from trader.backtest.history import Bar, LookAhead, Store, View
from trader.backtest.log import Planned, TestLog, TestRefused
from trader.backtest.options_sim import Listed, OptionBar
from trader.backtest.rules import RecentLosers, Useless

SYMBOLS = [f"S{i:02d}" for i in range(30)]
START = date(2020, 1, 1)


def weekdays(n):
    days, d = [], START
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d += timedelta(days=1)
    return days


DAYS = weekdays(600)


def walk(seed, bounce=0.0):
    """A random walk. With `bounce`, a big 5-day fall is partly undone over the next 5 days."""
    rng = random.Random(seed)
    price, closes, out = 100.0, [], []
    for i, d in enumerate(DAYS):
        move = rng.gauss(0, 0.02)
        if bounce and i >= 5 and closes[-1] / closes[-5] - 1 < -0.04:
            move += bounce
        opening = price * math.exp(rng.gauss(0, 0.002))
        price = opening * math.exp(move)
        closes.append(price)
        out.append(Bar(d, opening, max(opening, price), min(opening, price), price, 2_000_000))
    return out


def store(bounce=0.0):
    bars = {s: walk(i, bounce) for i, s in enumerate(SYMBOLS)}
    bars["SPY"] = walk(999)
    return Store(bars)


SETTINGS = study.Settings(seeds=10, cost_pct=0.0)


# --- seeing only the past ---------------------------------------------------------------


def test_the_view_hides_the_future():
    s = store()
    v = View(s, DAYS[100])
    assert v.closes("S00", 5)[-1] == s.bar("S00", DAYS[100]).close
    assert len(v.bars("S00", 10_000)) == 101
    with pytest.raises(LookAhead):
        v.close_on("S00", DAYS[101])


class PeekingRule:
    """Cheats by reaching past the view to tomorrow's price."""

    name, direction = "cheat", "up"

    def __init__(self, data):
        self.data = data

    def pick(self, view, eligible, n):
        tomorrow = view.today + timedelta(days=1)
        while tomorrow.weekday() >= 5:
            tomorrow += timedelta(days=1)

        def gain(sym):
            bar = self.data.bar(sym, tomorrow)
            return bar.close if bar else 0

        return sorted(eligible, key=gain, reverse=True)[:n]


def test_a_rule_that_peeks_is_caught_before_it_runs():
    s = store()
    with pytest.raises(study.Peeking):
        study.run(PeekingRule, s, SYMBOLS, DAYS[30], DAYS[500], SETTINGS)


def test_honest_rules_pass_the_peeking_check():
    s = store()
    for rule in (RecentLosers(), Useless()):
        study.check_no_peeking(rule, s, DAYS[30:500], SYMBOLS, SETTINGS)


def test_entries_use_the_next_days_open_not_todays_close():
    s = store()
    r = study.run(
        Useless(), s, ["S00"], DAYS[50], DAYS[56], study.Settings(picks=1, seeds=1, cost_pct=0)
    )  # trades must exit inside the window, so only DAYS[50] trades
    enter, leave = DAYS[51], DAYS[56]
    expected = (s.bar("S00", leave).open / s.bar("S00", enter).open - 1) * 100
    assert r.trades == [pytest.approx(expected)]


def test_costs_are_charged_both_ways():
    s = store()
    free = study.run(
        Useless(), s, ["S00"], DAYS[50], DAYS[56], study.Settings(picks=1, seeds=1, cost_pct=0)
    )
    paid = study.run(
        Useless(), s, ["S00"], DAYS[50], DAYS[56], study.Settings(picks=1, seeds=1, cost_pct=0.5)
    )
    assert paid.trades[0] < free.trades[0] - 0.9


def test_nothing_after_the_last_day_is_used():
    s = store()
    r = study.run(Useless(), s, SYMBOLS, DAYS[30], DAYS[60], SETTINGS)
    assert r.days == 60 - 30 + 1 - 6  # the last trades must also exit by the last day


def test_thin_stocks_are_left_out():
    s = store()
    thin = {
        "S00": [Bar(b.day, b.open, b.high, b.low, b.close, 10) for b in walk(0)],
        "SPY": walk(999),
    }
    r = study.run(Useless(), Store(thin), ["S00"], DAYS[30], DAYS[200], SETTINGS)
    assert r.trades == []
    assert s.symbols  # the normal store still has them


# --- getting the right answer -----------------------------------------------------------


def test_a_useless_rule_shows_no_edge():
    r = study.run(Useless(), store(), SYMBOLS, DAYS[30], DAYS[580], SETTINGS)
    assert len(r.trades) > 2000
    assert abs(r.edge) < 0.25
    assert 0.05 < r.beaten_share < 0.95


def test_recent_losers_show_no_edge_when_there_is_none():
    r = study.run(RecentLosers(), store(), SYMBOLS, DAYS[30], DAYS[580], SETTINGS)
    assert abs(r.edge) < 0.4


def test_a_real_bounce_is_found():
    r = study.run(RecentLosers(), store(bounce=0.01), SYMBOLS, DAYS[30], DAYS[580], SETTINGS)
    assert r.edge > 0.3  # the planted bounce stops once the price recovers
    assert r.beaten_share == 1


def test_the_control_uses_the_same_days_and_counts():
    r = study.run(RecentLosers(), store(), SYMBOLS, DAYS[30], DAYS[200], SETTINGS)
    assert all(len(c) == len(r.trades) for c in r.control)
    assert len(r.spy) == r.days


# --- options ----------------------------------------------------------------------------


class FakeOptions:
    """Calls whose price moves with the stock, minus a little decay each day."""

    def __init__(self, s, volume=500, price_scale=0.02):
        self.s, self.volume, self.scale = s, volume, price_scale
        self.asked = 0

    def contracts(self, underlying, first, last):
        expiry = first + timedelta(days=(4 - first.weekday()) % 7)  # a Friday
        bar = self.s.upto(underlying, first - timedelta(days=21))[-1]
        strikes = [round(bar.close) + k for k in (-2, -1, 0, 1, 2)]
        return [Listed(f"{underlying}-{expiry}-{k}", "call", k, expiry) for k in strikes] + [
            Listed(f"{underlying}-{expiry}-{k}P", "put", k, expiry) for k in strikes
        ]

    def daily(self, symbol, first, last):
        self.asked += 1
        underlying = symbol.split("-")[0]
        out = {}
        for b in self.s.upto(underlying, last):
            if b.day >= first:
                value = max(b.close * self.scale + (b.close - 100) * 0.5, 0.05)
                out[b.day] = OptionBar(b.day, value, self.volume)
        return out


OPT = options_sim.Settings(seeds=3, gap_pct=0.0, max_loss_usd=1_000_000)


def test_option_runs_respect_the_position_limits():
    s = store()
    r = options_sim.run(Useless(), s, FakeOptions(s), SYMBOLS, DAYS[40], DAYS[300], OPT)
    assert r.trades
    for day in DAYS[40:300]:
        assert sum(t.entered <= day < t.left for t in r.trades) <= OPT.max_open
        assert sum(t.entered == day for t in r.trades) <= OPT.entries_per_day
    assert all(
        len({t.underlying for t in r.trades if t.entered <= d < t.left})
        == sum(t.entered <= d < t.left for t in r.trades)
        for d in DAYS[40:300]
    )


def test_option_trades_stop_on_time_and_before_expiry():
    s = store()
    r = options_sim.run(Useless(), s, FakeOptions(s), SYMBOLS, DAYS[40], DAYS[300], OPT)
    for t in r.trades:
        assert (t.left - t.entered).days <= 8
        assert t.left < date.fromisoformat(t.symbol.split("-", 1)[1][:10])


def test_the_limit_per_trade_applies():
    s = store()
    tight = options_sim.Settings(seeds=1, gap_pct=0, max_loss_usd=50)
    r = options_sim.run(
        Useless(), s, FakeOptions(s, price_scale=0.02), SYMBOLS, DAYS[40], DAYS[100], tight
    )
    assert all(t.paid * 100 <= 50 for t in r.trades)
    assert r.skipped.get("costs more than the limit per trade")


def test_options_that_barely_trade_are_skipped():
    s = store()
    r = options_sim.run(Useless(), s, FakeOptions(s, volume=99), SYMBOLS, DAYS[40], DAYS[100], OPT)
    assert r.trades == []
    assert r.skipped["option didn't trade enough on entry day"]


def test_the_gap_is_charged_on_options():
    s = store()
    free = options_sim.run(Useless(), s, FakeOptions(s), SYMBOLS, DAYS[40], DAYS[200], OPT)
    gap = options_sim.Settings(seeds=3, gap_pct=6.0, max_loss_usd=1_000_000)
    paid = options_sim.run(Useless(), s, FakeOptions(s), SYMBOLS, DAYS[40], DAYS[200], gap)
    assert paid.mean < free.mean - 5


def test_option_runs_also_refuse_peeking_rules():
    s = store()
    with pytest.raises(study.Peeking):
        options_sim.run(PeekingRule, s, FakeOptions(s), SYMBOLS, DAYS[40], DAYS[200], OPT)


# --- the log ----------------------------------------------------------------------------


@pytest.fixture
def log(tmp_path):
    ideas = tmp_path / "hypotheses.md"
    ideas.write_text("## H-001 Recent losers bounce\n## D-001 Useless rule\n")
    return TestLog(tmp_path / "kb" / "trading" / "test-log.jsonl", ideas)


NOW = datetime(2026, 11, 25, tzinfo=UTC)


def test_a_test_is_written_down_before_it_runs(log):
    n = log.start(Planned("H-001", "explore", {"hold": 5}), NOW)
    (entry,) = log.entries()
    assert (entry["event"], entry["test"], entry["idea"]) == ("started", n, "H-001")
    log.finish(n, {"edge": -0.1}, NOW)
    assert [e["event"] for e in log.entries()] == ["started", "finished"]


def test_exploring_can_be_repeated(log):
    for _ in range(3):
        log.start(Planned("H-001", "explore", {}), NOW)
    assert len(log.entries()) == 3


@pytest.mark.parametrize("period", ["check", "final"])
def test_the_check_and_final_periods_are_used_once(log, period):
    log.start(Planned("H-001", period, {}), NOW)
    with pytest.raises(TestRefused, match="already used"):
        log.start(Planned("H-001", period, {"different": "settings"}), NOW)


def test_a_failed_run_still_counts_as_used(log):
    log.start(Planned("H-001", "final", {}), NOW)  # never finished
    with pytest.raises(TestRefused):
        log.start(Planned("H-001", "final", {}), NOW)


@pytest.mark.parametrize(("idea", "period"), [("H-099", "explore"), ("H-001", "whenever")])
def test_unwritten_ideas_and_unknown_periods_are_refused(log, idea, period):
    with pytest.raises(TestRefused):
        log.start(Planned(idea, period, {}), NOW)
    assert log.entries() == []


def test_the_log_is_plain_lines_of_json(log):
    log.start(Planned("D-001", "explore", {"x": 1}), NOW)
    line = log._path.read_text().splitlines()[0]
    assert json.loads(line)["settings"] == {"x": 1}
