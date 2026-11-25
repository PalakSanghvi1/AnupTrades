import pytest

from trader import cli
from trader.config import ConfigError


def test_help_works_and_lists_commands(capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["--help"])
    assert e.value.code == 0
    assert "check-config" in capsys.readouterr().out


def test_no_command_is_an_error():
    with pytest.raises(SystemExit) as e:
        cli.main([])
    assert e.value.code != 0


def test_check_config_reports_the_active_profile(capsys):
    assert cli.main(["check-config"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "paper on alpaca" in out
    assert "2.0%" in out or "2%" in out
    assert "21 to 45" in out


def test_a_bad_config_stops_every_command(capsys, monkeypatch):
    def broken():
        raise ConfigError("risk_limits.yaml: max_loss_pct: too high")

    monkeypatch.setattr(cli, "load_config", broken)
    assert cli.main(["check-config"]) == cli.EXIT_BAD_CONFIG
    err = capsys.readouterr().err
    assert "nothing was done" in err
    assert "max_loss_pct" in err
