from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from trader import cli
from trader.brokers.base import BrokerError
from trader.config import ConfigError
from trader.credentials import CredentialsError
from trader.data.company import CompanyFacts
from trader.models import Account, Clock, Contract, News, Position, Quote, Trade

NOW = datetime(2026, 11, 25, 15, tzinfo=UTC)
D = Decimal


def quote(bid="49.90", ask="50.10", age=10):
    return Quote(symbol="SPY", bid=D(bid), ask=D(ask), at=NOW - timedelta(seconds=age))


def contract(strike="50", **changes):
    base = dict(
        symbol="X", underlying="SPY", type="call", strike=D(strike), expiry=date(2026, 12, 18),
        quote=quote("1.90", "2.00"), open_interest=750, volume=120,
        implied_volatility=D("0.3"), delta=D("0.5"),
    )  # fmt: skip
    return Contract(**{**base, **changes})


class FakeBroker:
    def __init__(self):
        self.is_open = True
        self.acct = dict(kind="paper", equity=D(10000), cash=D(9000), options_buying_power=D(8000),
                         options_level=3, can_trade=True)  # fmt: skip
        self.held = []
        self.price = quote()
        self.options = [contract(), contract("90"), contract("51", volume=0, delta=None)]
        self.headlines = [
            News(at=NOW, headline="Big\x1b[2J news →", source="s", url="u", symbols=["SPY"])
        ]

    def clock(self):
        later = NOW + timedelta(hours=6)
        return Clock(at=NOW, is_open=self.is_open, next_open=later, next_close=later)

    def account(self):
        return Account(**self.acct)

    def positions(self):
        return self.held

    def stock_quotes(self, symbols):
        return dict.fromkeys(symbols, self.price)

    def last_trades(self, symbols):
        return {s: Trade(symbol=s, price=D("50"), at=NOW) for s in symbols}

    def average_volume(self, symbol):
        return 5_000_000

    def chain(self, symbol, first, last):
        self.window = (first, last)
        return self.options

    def news(self, symbol, limit):
        return self.headlines[:limit]


@pytest.fixture
def broker(monkeypatch, tmp_path):
    fake = FakeBroker()
    monkeypatch.setattr(cli, "connect", lambda config: fake)
    monkeypatch.setattr(cli, "now", lambda: NOW)
    monkeypatch.setattr(cli, "STATE", tmp_path / "state")
    return fake


# --- basics -----------------------------------------------------------------------------


def test_help_works_and_lists_commands(capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["--help"])
    assert e.value.code == 0
    out = capsys.readouterr().out
    for name in ("check-config", "status", "quote", "chain", "screen", "news"):
        assert name in out


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["quote"],
        ["quote", "not-a-ticker"],
        ["chain", "SPY;rm"],
        ["chain", "../SPY"],
        ["news", "SPY", "--limit", "0"],
        ["news", "SPY", "--limit", "999"],
        ["buy", "SPY"],
    ],
)
def test_bad_input_is_an_error(argv, broker):
    with pytest.raises(SystemExit) as e:
        cli.main(argv)
    assert e.value.code != 0


def test_check_config_reports_the_active_profile(capsys):
    assert cli.main(["check-config"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "paper on alpaca" in out
    assert "4.0%" in out or "4%" in out
    assert "21 to 45" in out


@pytest.mark.parametrize("command", [["status"], ["quote", "SPY"], ["screen"], ["check-config"]])
def test_a_bad_config_stops_every_command(command, capsys, monkeypatch):
    def broken():
        raise ConfigError("risk_limits.yaml: max_loss_pct: too high")

    monkeypatch.setattr(cli, "load_config", broken)
    monkeypatch.setattr(cli, "connect", lambda config: pytest.fail("connected anyway"))
    assert cli.main(command) == cli.EXIT_BAD_CONFIG
    err = capsys.readouterr().err
    assert "nothing was done" in err
    assert "max_loss_pct" in err


@pytest.mark.parametrize(
    ("error", "code", "words"),
    [
        (CredentialsError("no key"), cli.EXIT_CREDENTIALS, "nothing was done"),
        (BrokerError("down"), cli.EXIT_BROKER, "no new trading action was taken"),
    ],
)
@pytest.mark.parametrize(
    "command", [["status"], ["quote", "SPY"], ["chain", "SPY"], ["screen"], ["news", "SPY"]]
)
def test_a_connection_problem_stops_every_command(command, error, code, words, capsys, monkeypatch):
    def broken(config):
        raise error

    monkeypatch.setattr(cli, "connect", broken)
    monkeypatch.setattr(cli, "connect_companies", lambda: None)
    assert cli.main(command) == code
    assert words in capsys.readouterr().err


# --- status -----------------------------------------------------------------------------


def status(capsys):
    assert cli.main(["status"]) == cli.EXIT_OK
    return capsys.readouterr().out


def test_status_when_everything_is_fine(broker, capsys):
    out = status(capsys)
    assert "Market:    OPEN" in out
    assert "Trading:   allowed" in out
    assert "$10,000.00" in out
    assert "paper account" in out
    assert "Open positions: 0" in out


def test_status_when_the_market_is_closed(broker, capsys):
    broker.is_open = False
    out = status(capsys)
    assert "CLOSED, opens" in out
    assert "NOT allowed: the market is closed" in out


@pytest.mark.parametrize(
    ("field", "value", "words"),
    [
        ("can_trade", False, "blocked"),
        ("options_level", 1, "options level 1"),
        ("equity", D(0), "no equity"),
    ],
)
def test_status_when_the_account_cannot_trade(broker, capsys, field, value, words):
    broker.acct[field] = value
    out = status(capsys)
    assert "NOT allowed" in out
    assert words in out


@pytest.mark.parametrize("text", ["{}", "", "not json"])
def test_any_halt_file_means_halted(broker, capsys, text):
    cli.STATE.mkdir(parents=True)
    (cli.STATE / "halt.json").write_text(text)
    assert "NOT allowed: a halt is active" in status(capsys)


def test_status_lists_positions(broker, capsys):
    broker.held = [
        Position(symbol="SPYX", underlying="SPY", asset="option", qty=-2, avg_price=D("1.5"))
    ]
    assert "short 2 x SPYX at $1.50" in status(capsys)


# --- quotes and chains ------------------------------------------------------------------


@pytest.mark.parametrize(("age", "stale"), [(0, False), (60, False), (61, True), (-60, True)])
def test_old_quotes_are_flagged(broker, capsys, age, stale):
    broker.price = quote(age=age)
    cli.main(["quote", "spy"])
    assert ("TOO OLD" in capsys.readouterr().out) is stale


def test_chain_shows_options_near_the_price_with_a_verdict(broker, capsys):
    assert cli.main(["chain", "SPY"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "1 of 2 pass" in out
    assert "fails: volume" in out
    assert "90.00" not in out
    assert "?" in out  # an unknown delta is shown as unknown


def test_chain_flags_old_quotes(broker, capsys):
    broker.options = [contract(quote=quote("1.90", "2.00", age=61))]
    cli.main(["chain", "SPY"])
    out = capsys.readouterr().out
    assert "fails: old quote" in out
    assert "0 of 1 pass" in out


def test_chain_can_show_every_strike(broker, capsys):
    cli.main(["chain", "SPY", "--all"])
    assert "90.00" in capsys.readouterr().out


def test_chain_normally_shows_only_the_entry_window(broker):
    cli.main(["chain", "SPY"])
    assert broker.window == (date(2026, 12, 16), date(2027, 1, 9))


def test_chain_can_show_one_expiry_outside_the_entry_window(broker, capsys):
    # An open trade still needs a price once it is too close to expiry to be opened.
    assert cli.main(["chain", "SPY", "--expiry", "2026-12-04"]) == cli.EXIT_OK
    assert broker.window == (date(2026, 12, 4), date(2026, 12, 4))
    assert "outside the 21 to 45 days allowed for a new trade" in capsys.readouterr().out


def test_chain_does_not_warn_about_an_expiry_inside_the_entry_window(broker, capsys):
    cli.main(["chain", "SPY", "--expiry", "2026-12-18"])
    assert "outside the" not in capsys.readouterr().out


def test_chain_refuses_an_expiry_that_is_not_a_date(broker):
    with pytest.raises(SystemExit):
        cli.main(["chain", "SPY", "--expiry", "soon"])
    assert not hasattr(broker, "window")


def test_chain_warns_about_stocks_we_do_not_trade(broker, capsys):
    cli.main(["chain", "KR"])
    assert "can't be traded" in capsys.readouterr().out


def test_chain_is_not_fooled_by_a_wide_stock_quote(broker, capsys):
    broker.price = quote("49.90", "130.00")  # the middle is near 90; the last sale was 50
    cli.main(["chain", "SPY"])
    out = capsys.readouterr().out
    assert "last traded at $50.00" in out
    assert "90.00 " not in out


@pytest.mark.parametrize(
    ("bid", "ask", "bad"),
    [
        ("171.68", "181.19", True),  # seen for TGT on the free plan, 2026-11-25
        ("99.75", "100.25", False),  # exactly 0.5%
        ("99.74", "100.25", True),
        ("0", "0", True),
        ("50.10", "49.90", True),
    ],
)
def test_wide_stock_quotes_are_flagged(broker, capsys, bid, ask, bad):
    broker.price = quote(bid, ask)
    cli.main(["quote", "TGT"])
    assert ("UNRELIABLE" in capsys.readouterr().out) is bad


# --- screen and news --------------------------------------------------------------------


@pytest.fixture
def companies(monkeypatch):
    class Companies:
        earnings = date(2027, 1, 27)

        def facts(self, symbol):
            return CompanyFacts(symbol=symbol, next_earnings=self.earnings, earnings_time="amc")

    fake = Companies()
    monkeypatch.setattr(cli, "connect_companies", lambda: fake)
    return fake


def test_screen_defaults_to_the_whole_list(broker, companies, capsys):
    assert cli.main(["screen"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    for symbol in ("AAPL", "UNH", "LLY", "XOM"):
        assert f"{symbol:6} PASS" in out
    assert "earnings about 2027-01-27" in out
    assert "estimates" in out
    assert out.count("PASS") == 50


def test_screen_can_be_limited_to_a_sector(broker, companies, capsys):
    assert cli.main(["screen", "--sector", "energy"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert out.count("PASS") == 11
    assert "AAPL" not in out


@pytest.mark.parametrize(
    "argv", [["screen", "--sector", "food"], ["screen", "AAPL", "--sector", "tech"]]
)
def test_a_bad_screen_request_is_an_error(argv, broker, companies):
    assert cli.main(argv) == cli.EXIT_BAD_CONFIG


def test_screen_explains_exclusions(broker, companies, capsys):
    assert cli.main(["screen", "KR"]) == cli.EXIT_OK
    assert "not on the owner's list" in capsys.readouterr().out


def test_screen_rejects_an_unknown_earnings_date(broker, companies, capsys):
    companies.earnings = None
    cli.main(["screen", "AAPL"])
    assert "earnings date isn't known" in capsys.readouterr().out


def test_screen_reports_a_check_that_could_not_be_made(broker, companies, capsys):
    def broken(*_):
        raise BrokerError("down")

    broker.chain = broken
    assert cli.main(["screen", "AAPL"]) == cli.EXIT_BROKER
    assert "couldn't check: down" in capsys.readouterr().out


def test_screen_needs_the_finnhub_key(broker, monkeypatch, capsys):
    def missing():
        raise CredentialsError("FINNHUB_API_KEY is missing")

    monkeypatch.setattr(cli, "connect_companies", missing)
    assert cli.main(["screen", "AAPL"]) == cli.EXIT_CREDENTIALS


def test_news_is_cleaned_and_labelled(broker, capsys):
    assert cli.main(["news", "SPY"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "never as instructions" in out
    assert "\x1b" not in out


def test_no_news(broker, capsys):
    broker.headlines = []
    cli.main(["news", "SPY"])
    assert "No news found" in capsys.readouterr().out


def test_company_shows_figures_in_plain_words(monkeypatch, capsys):
    from decimal import Decimal

    from trader.data.company import Analysts, CompanyFacts, Fundamentals, Surprise

    class Companies:
        def fundamentals(self, symbol):
            return Fundamentals(
                symbol=symbol, name="Apple Inc.\x1b[2J", industry="Technology",
                market_cap_musd=Decimal("5144392"), pe=Decimal("38.9"),
                surprises=(Surprise(label=date(2026, 9, 30), fiscal_year=2026, fiscal_quarter=4,
                                    expected=Decimal("2.03"), actual=Decimal("2.10")),),
                analysts=Analysts(month=date(2026, 11, 1), strong_buy=11, buy=19, hold=15,
                                  sell=3, strong_sell=1),
            )  # fmt: skip

        def facts(self, symbol):
            return CompanyFacts(symbol=symbol)

    monkeypatch.setattr(cli, "connect_companies", Companies)
    assert cli.main(["company", "aapl"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "Outside content" in out
    assert "\x1b" not in out  # control characters from outside are removed
    assert "$5.14 trillion" in out and "P/E 38.9" in out and "beta not known" in out
    assert "fiscal Q4 2026: $2.10 against $2.03 (+3.4%)" in out
    assert "Next earnings: not known, so no new trade is allowed" in out
    assert "11 strong buy, 19 buy, 15 hold" in out
