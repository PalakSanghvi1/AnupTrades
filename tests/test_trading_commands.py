"""The commands that write state, end to end, against the pretend broker."""

import pytest
from test_execution import START, Companies, Rig

from trader import cli, trading_commands
from trader.brokers.base import BrokerError
from trader.execution import halts
from trader.ledger.lock import state_lock
from trader.models import State

PID = "P-2026-11-30-001"


@pytest.fixture
def rig(tmp_path, monkeypatch):
    r = Rig(tmp_path / "state")
    monkeypatch.setattr(cli, "STATE", r.state)
    monkeypatch.setattr(cli, "connect_companies", Companies)
    monkeypatch.setattr(trading_commands, "connect_trading", lambda config: r.broker)
    monkeypatch.setattr(trading_commands.time, "sleep", lambda s: None)
    for name in (*halts.AGENT_MARKERS, "TRADER_ROLE"):
        monkeypatch.delenv(name, raising=False)

    class Frozen(trading_commands.Executor):
        def __init__(self, *a, **k):
            super().__init__(*a, **{**k, "now": lambda: r.broker.now, "polls": 2})

    monkeypatch.setattr(trading_commands, "Executor", Frozen)
    return r


def run(*argv):
    return cli.main(list(argv))


def test_propose_then_execute(rig, capsys):
    rig.write()
    assert run("propose", PID) == 0
    out = capsys.readouterr().out
    assert "Most you can lose: $200.00" in out
    assert "no fixed maximum" in out
    assert "$52.00" in out
    assert rig.broker.sent == []
    assert run("execute") == 0
    assert f"{PID}: filled" in capsys.readouterr().out
    assert len(rig.broker.sent) == 1


def test_propose_accepts_the_file_path(rig):
    rig.write()
    assert run("propose", f"state/proposals/{PID}.json") == 0


def test_a_rejection_lists_every_reason(rig, capsys):
    rig.write(limit_price=5.0)
    assert run("propose", PID) == trading_commands.EXIT_REJECTED
    out = capsys.readouterr().out
    assert "REJECTED" in out
    assert "the limit per trade is $400.00" in out
    assert "[summary_matches]" in out


def test_nothing_ready(rig, capsys):
    assert run("execute") == 0
    assert "Nothing was ready" in capsys.readouterr().out


def test_reconcile(rig, capsys):
    assert run("reconcile") == 0
    assert "match the broker" in capsys.readouterr().out
    rig.broker.held = {"AAPL": 100}
    assert run("reconcile") == trading_commands.EXIT_HALTED
    out = capsys.readouterr().out
    assert "MISMATCH: AAPL: we expect 0, the broker has 100" in out
    assert "HALTED" in out


def test_halt_and_resume(rig, capsys):
    rig.write()
    run("propose", PID)
    assert run("halt", "just", "testing") == 0
    assert run("execute") == trading_commands.EXIT_HALTED
    assert rig.broker.sent == []
    assert run("resume") == 0
    assert "just testing" in capsys.readouterr().out
    assert run("resume") == 0
    assert "Nothing was halted" in capsys.readouterr().out


def test_halt_works_with_no_broker_and_no_keys(rig, monkeypatch, capsys):
    def broken(config):
        raise BrokerError("down")

    monkeypatch.setattr(trading_commands, "connect_trading", broken)
    assert run("halt", "stop") == cli.EXIT_BROKER
    assert rig.halts.active() == "stop"


def test_halt_works_while_another_run_holds_the_lock(rig):
    with state_lock(rig.state):
        assert run("halt", "stop") == cli.EXIT_STATE
    assert rig.halts.active() == "stop"


def test_an_agent_cannot_resume(rig, monkeypatch, capsys):
    run("halt", "stop")
    monkeypatch.setenv("CLAUDECODE", "1")
    assert run("resume", "--reset-high") == cli.EXIT_REFUSED
    assert "only the owner" in capsys.readouterr().err
    assert rig.halts.active() == "stop"
    assert rig.ledger.snapshots() == []  # and the high-water mark wasn't touched


def test_resetting_the_high(rig):
    rig.ledger.add_snapshot(START, rig.broker.equity + 2000, 0 * rig.broker.equity)
    run("reconcile")
    assert "below its high" in rig.halts.active()
    assert run("resume", "--reset-high") == 0
    assert run("reconcile") == 0  # doesn't halt again


def test_without_the_reset_the_drawdown_halts_again(rig):
    rig.ledger.add_snapshot(START, rig.broker.equity + 2000, 0 * rig.broker.equity)
    run("reconcile")
    run("resume")
    assert run("reconcile") == trading_commands.EXIT_HALTED


def test_approvals_say_who_recorded_them(monkeypatch):
    assert trading_commands.who({}) == "owner"
    assert trading_commands.who({"CLAUDECODE": "1"}) == "owner, recorded by the agent"


@pytest.mark.parametrize("command", ["approve", "decline"])
def test_deciding_on_something_not_waiting_is_refused(rig, command, capsys):
    rig.write()
    run("propose", PID)
    assert run(command, PID) == cli.EXIT_REFUSED
    assert "isn't waiting" in capsys.readouterr().err


@pytest.mark.parametrize("bad", ["nonsense", "../../config/settings.yaml", "P-1"])
def test_a_bad_id_is_refused(rig, bad):
    assert run("propose", bad) == cli.EXIT_REFUSED


def test_a_missing_proposal_is_an_error(rig):
    assert run("propose", "P-2026-11-30-009") == cli.EXIT_STATE


def test_a_damaged_record_stops_every_command(rig, capsys):
    rig.state.mkdir(parents=True, exist_ok=True)
    (rig.state / "orders.jsonl").write_text("broken\n")
    rig.write()
    for argv in (["propose", PID], ["execute"], ["reconcile"], ["proposals"]):
        assert run(*argv) == cli.EXIT_STATE
    assert rig.broker.sent == []


def test_a_second_run_refuses_to_start(rig):
    rig.write()
    with state_lock(rig.state):
        for argv in (["propose", PID], ["execute"], ["reconcile"], ["resume"]):
            assert run(*argv) == cli.EXIT_STATE
    assert rig.broker.sent == []


def test_listing_proposals(rig, capsys):
    run("proposals")
    assert "No proposals are waiting" in capsys.readouterr().out
    rig.write()
    run("proposals")
    assert "written, not checked yet" in capsys.readouterr().out
    run("propose", PID)
    run("proposals")
    assert f"{PID}: validated" in capsys.readouterr().out
    run("execute")
    capsys.readouterr()
    run("proposals")
    assert "No proposals" in capsys.readouterr().out
    run("proposals", "--all")
    assert f"{PID}: filled" in capsys.readouterr().out


@pytest.mark.parametrize("change", [{"mode": "shadow"}, {"broker": "schwab"}])
def test_orders_are_only_possible_on_alpaca_paper(change):
    from trader.config import load_config

    config = load_config()
    settings = config.settings.model_copy(update=change)
    with pytest.raises(BrokerError):
        trading_commands.connect_trading(config.model_copy(update={"settings": settings}))


def test_the_order_adapter_is_created_in_one_place_only():
    from trader.config import PROJECT_ROOT

    users = [
        p.name
        for p in (PROJECT_ROOT / "src").rglob("*.py")
        if "AlpacaPaperTrading" in p.read_text(encoding="utf-8")
    ]
    assert sorted(users) == ["alpaca_orders.py", "trading_commands.py"]


def test_state_names_are_final():
    assert State.FILLED in trading_commands.FINISHED
    assert State.SUBMITTED not in trading_commands.FINISHED
