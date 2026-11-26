"""Running a written-down idea: logged first, used once where it must be, judged by fixed rules."""

import math
import random
from datetime import UTC, date, datetime, timedelta

import pytest

from trader import cli
from trader.backtest import runner
from trader.backtest.history import Bar, Store
from trader.backtest.log import TestLog, TestRefused
from trader.backtest.study import Result

NOW = datetime(2026, 11, 25, tzinfo=UTC)
SYMBOLS = [f"S{i:02d}" for i in range(12)]
FIRST_DAY, LAST_DAY = date(2025, 6, 2), date(2026, 11, 20)  # covers the check and final periods


def weekdays(first=FIRST_DAY, last=LAST_DAY):
    out, d = [], first
    while d <= last:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


DAYS = weekdays()


def walk(seed, days=DAYS):
    rng = random.Random(seed)
    price, out = 100.0, []
    for d in days:
        opening = price * math.exp(rng.gauss(0, 0.002))
        price = opening * math.exp(rng.gauss(0, 0.02))
        out.append(Bar(d, opening, max(opening, price), min(opening, price), price, 2_000_000))
    return out


def make_store(symbols, skip=()):
    return Store({s: walk(i) for i, s in enumerate(symbols) if s not in skip})


class Loader:
    """Hands out a made-up store and remembers what the log said when it was called."""

    def __init__(self, log, store_for=make_store):
        self.log, self.store_for, self.calls, self.seen = log, store_for, 0, []

    def __call__(self, symbols):
        self.calls += 1
        self.seen.append([e["event"] for e in self.log.entries()])
        return self.store_for(symbols)


@pytest.fixture
def log(tmp_path):
    ideas = tmp_path / "hypotheses.md"
    ideas.write_text(
        "## H-001 Recent losers bounce\n## H-002 Not runnable yet\n## D-001 Useless rule\n"
    )
    return TestLog(tmp_path / "kb" / "trading" / "test-log.jsonl", ideas)


def run(log, idea="H-001", period="final", load=None):
    load = load or Loader(log)
    return runner.run_idea(idea, period, SYMBOLS, load, log, lambda: NOW)


# --- the log comes first ----------------------------------------------------------------


def test_the_test_is_logged_before_any_prices_are_loaded(log):
    load = Loader(log)
    run(log, load=load)
    assert load.seen == [["started"]]
    assert [e["event"] for e in log.entries()] == ["started", "finished"]


def test_a_crash_after_logging_still_counts_as_a_use(log):
    def broken(symbols):
        raise RuntimeError("network down")

    with pytest.raises(RuntimeError):
        run(log, period="final", load=broken)
    started, finished = log.entries()
    assert started["event"] == "started"
    assert "network down" in finished["result"]["verdict"]
    assert "edge" not in finished["result"]
    with pytest.raises(TestRefused, match="already used"):
        run(log, period="final")


@pytest.mark.parametrize("period", ["check", "final"])
def test_check_and_final_run_once(log, period):
    run(log, period=period)
    again = Loader(log)
    with pytest.raises(TestRefused, match="already used"):
        run(log, period=period, load=again)
    assert again.calls == 0


def test_exploring_can_be_repeated(log):
    for _ in range(2):
        run(log, period="explore")
    assert [e["test"] for e in log.entries() if e["event"] == "started"] == [1, 2]


def test_only_registered_ideas_run(log):
    load = Loader(log)
    with pytest.raises(TestRefused, match="can't be run yet"):
        run(log, idea="H-002", load=load)
    assert load.calls == 0
    assert log.entries() == []


def test_the_settings_are_logged_with_the_start(log):
    run(log, idea="H-001")
    settings = log.entries()[0]["settings"]
    assert settings["hold"] == 5 and settings["picks"] == 5 and settings["seeds"] == 100
    assert settings["cost_pct"] == 0.05 and settings["hurdle"] == 0.9
    assert settings["symbols"] == SYMBOLS
    assert settings["benchmark"] == "SPY"


def test_the_benchmark_is_never_a_pick(log, monkeypatch):
    """Found 2026-11-25: SPY was a candidate in tests 1 and 2. It isn't on the owner's list."""
    seen = []
    real = runner.study.run

    def spy(rule, store, symbols, *a, **k):
        seen.append(list(symbols))
        return real(rule, store, symbols, *a, **k)

    monkeypatch.setattr(runner.study, "run", spy)
    runner.run_idea("H-001", "final", [*SYMBOLS, "SPY"], Loader(log), log, lambda: NOW)
    assert seen and all("SPY" not in s for s in seen)


# --- what gets recorded -----------------------------------------------------------------


def test_an_open_ended_period_ends_on_the_latest_data_day(log):
    o = run(log, period="final")
    assert (o.first, o.last) == (date(2026, 7, 1), LAST_DAY)
    assert o.result.trades


def test_a_closed_period_keeps_its_own_end(log):
    o = run(log, period="check")
    assert (o.first, o.last) == (date(2025, 10, 1), date(2026, 6, 30))


def test_the_finished_entry_has_the_numbers(log):
    o = run(log, period="check")
    result = log.entries()[1]["result"]
    for key in (
        "trades", "days", "mean", "control_mean", "edge", "control_p5", "control_p95",
        "beaten_share", "spy_mean", "hurdle", "verdict",
    ):  # fmt: skip
        assert key in result
    assert result["trades"] == len(o.result.trades)
    assert result["edge"] == round(o.result.edge, 3)
    assert result["control_p5"] <= result["control_mean"] <= result["control_p95"]
    assert result["verdict"].startswith(("passes", "fails"))


def test_no_benchmark_prices_is_a_data_error(log):
    load = Loader(log, lambda symbols: make_store(symbols, skip={"SPY"}))
    with pytest.raises(runner.HistoryError, match="SPY"):
        run(log, load=load)
    assert log.entries()[0]["event"] == "started"


def test_symbols_without_full_prices_are_reported(log):
    def store_for(symbols):
        bars = {s: walk(i) for i, s in enumerate(symbols)}
        bars["S03"] = [b for b in bars["S03"] if b.day >= date(2026, 9, 1)]
        del bars["S04"]
        return Store(bars)

    o = run(log, period="final", load=Loader(log, store_for))
    assert o.data_gaps == {"S03": "starts 2026-09-01", "S04": "no prices in this period"}
    assert "S03" in log.entries()[1]["result"]["data_gaps"]


def test_the_spread_is_the_5th_to_95th_percentile():
    assert runner.spread([float(x) for x in range(21)]) == (1.0, 19.0)


# --- verdicts ---------------------------------------------------------------------------


def result(mean, controls):
    """A result whose rule averaged `mean` and whose random runs averaged each of `controls`."""
    return Result(trades=[mean] if mean is not None else [], control=[[c] for c in controls])


H001, D001 = runner.IDEAS["H-001"], runner.IDEAS["D-001"]


@pytest.mark.parametrize(
    ("mean", "controls", "start", "words"),
    [
        (1.0, [0.0] * 20, "passes", "beat 20 of 20"),
        (1.0, [0.0] * 19 + [2.0], "passes", "beat 19 of 20"),  # edge 0.9, the bare minimum
        (0.5, [0.0] * 20, "fails", "below the 0.90 hurdle"),
        (2.0, [0.0] * 17 + [3.0] * 3, "fails", "beat 17 of 20 random runs and needed 19"),
        (0.1, [0.0] * 17 + [3.0] * 3, "fails", "hurdle; it beat 17 of 20"),
        (None, [], "fails", "no trades"),
    ],
)
def test_h001_passes_only_with_the_hurdle_and_nearly_every_run_beaten(mean, controls, start, words):
    said = runner.verdict(H001, result(mean, controls))
    assert said.startswith(start)
    assert words in said


CONTROLS = [x / 100 for x in range(100)]  # spread from 0.00 to 0.99, averaging 0.495


@pytest.mark.parametrize(
    ("scrambles", "fair"),
    [
        ([0.40, 0.45, 0.50, 0.55, 0.60] * 6, True),  # centred, inside the middle 90%
        ([0.30, 0.50, 0.70] * 10, True),
        ([0.80, 0.82, 0.84, 0.86, 0.88] * 6, False),  # all lean one way
        ([0.0, 0.99] * 15, False),  # centred, but too many at the edges
        ([0.5], False),  # one scramble can't show a spread
    ],
)
def test_d001_scrambles_must_look_like_chance(scrambles, fair):
    said = runner.verdict(D001, result(0.5, CONTROLS), scrambles)
    assert said.startswith("tester looks fair" if fair else "TESTER PROBLEM")


def test_d001_needs_trades():
    assert runner.verdict(D001, result(None, []), [0.1, 0.2]).startswith("TESTER PROBLEM")


def test_d001_runs_its_scrambles_and_logs_them(log):
    o = run(log, idea="D-001", period="final")
    assert len(o.numbers["scramble_means"]) == runner.SCRAMBLES
    assert o.numbers["scramble_means"][0] == o.numbers["mean"]


# --- the command ------------------------------------------------------------------------


@pytest.fixture
def command(monkeypatch, log):
    load = Loader(log)
    monkeypatch.setattr(cli, "history_source", lambda: load)
    monkeypatch.setattr(cli, "history_log", lambda: log)
    monkeypatch.setattr(cli, "now", lambda: NOW)
    return load


def test_the_command_explains_the_result(command, capsys):
    assert cli.main(["backtest", "h-001", "--period", "final"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "Test 1: H-001 Recent losers bounce, final period (2026-07-01 to 2026-11-20)" in out
    for words in (
        "Picks averaged", "per 5 days after costs; random picks averaged", "needed +0.90",
        "random runs. SPY averaged", "Verdict: ", "chosen in November 2026",
        "test 1 in kb/trading/test-log.jsonl",
    ):  # fmt: skip
        assert words in out
    assert set(command.seen[0]) == {"started"}


def test_the_tester_check_has_no_hurdle(command, capsys):
    assert cli.main(["backtest", "D-001", "--period", "explore"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "needed" not in out.split("What this means")[0]
    assert "Verdict: tester looks fair" in out or "Verdict: TESTER PROBLEM" in out


def test_a_second_check_is_refused(command, capsys):
    assert cli.main(["backtest", "H-001", "--period", "check"]) == cli.EXIT_OK
    capsys.readouterr()
    assert cli.main(["backtest", "H-001", "--period", "check"]) == cli.EXIT_REFUSED
    assert "already used the check period" in capsys.readouterr().err
    assert command.calls == 1


def test_an_idea_that_cannot_run_is_refused(command, capsys):
    assert cli.main(["backtest", "H-002", "--period", "explore"]) == cli.EXIT_REFUSED
    assert "can't be run yet" in capsys.readouterr().err


def test_a_download_problem_is_a_data_error(monkeypatch, log, capsys):
    def broken(symbols):
        raise runner.HistoryError("couldn't get past prices: timed out")

    monkeypatch.setattr(cli, "history_source", lambda: broken)
    monkeypatch.setattr(cli, "history_log", lambda: log)
    assert cli.main(["backtest", "H-001", "--period", "explore"]) == cli.EXIT_BROKER
    err = capsys.readouterr().err
    assert "DATA ERROR" in err and "timed out" in err
    assert log.entries()[0]["event"] == "started"


@pytest.mark.parametrize(
    "argv",
    [
        ["backtest", "H-001"],
        ["backtest", "H-001", "--period", "someday"],
        ["backtest", "../H-001", "--period", "explore"],
        ["backtest", "--period", "explore"],
    ],
)
def test_bad_backtest_input_is_an_error(argv, command):
    with pytest.raises(SystemExit) as e:
        cli.main(argv)
    assert e.value.code != 0
    assert command.calls == 0
