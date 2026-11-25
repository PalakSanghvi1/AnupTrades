from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from trader.brokers.base import BrokerError
from trader.config import load_config
from trader.data.company import CompanyDataError, CompanyFacts
from trader.data.screen import contract_problems, expiry_window, screen, universe_problem
from trader.models import Contract, Quote

NOW = datetime(2026, 11, 25, 15, tzinfo=UTC)
CONFIG = load_config()
LIMITS = CONFIG.risk.liquidity
D = Decimal


def quote(bid="1.90", ask="2.00"):
    return Quote(symbol="X", bid=D(bid), ask=D(ask), at=NOW)


def contract(**changes):
    base = dict(
        symbol="X", underlying="AAPL", type="call", strike=D(50), expiry=date(2026, 12, 18),
        quote=quote(), open_interest=500, volume=100, implied_volatility=None, delta=None,
    )  # fmt: skip
    return Contract(**{**base, **changes})


class FakeBroker:
    def __init__(self, volume=1_000_000, chain=None):
        self.volume, self.options, self.asked = volume, chain or [contract()], []

    def average_volume(self, symbol):
        self.asked.append(symbol)
        return self.volume

    def chain(self, symbol, first, last):
        self.window = (first, last)
        return self.options


class Companies:
    def __init__(self, earnings=date(2027, 1, 27), error=None):
        self.earnings, self.error, self.asked = earnings, error, []

    def facts(self, symbol):
        self.asked.append(symbol)
        if self.error:
            raise self.error
        return CompanyFacts(symbol=symbol, next_earnings=self.earnings, earnings_time="amc")


# --- the owner's list -------------------------------------------------------------------


@pytest.mark.parametrize("symbol", CONFIG.universe.tickers)
def test_listed_stocks_are_allowed(symbol):
    assert universe_problem(symbol, CONFIG.universe) is None


@pytest.mark.parametrize("symbol", ["KR", "ZTS", "WMT", "COST", "TGT", "SPY", "ZZZZ"])
def test_everything_else_is_not(symbol):
    assert "not on the owner's list" in universe_problem(symbol, CONFIG.universe)


def test_a_denied_stock_loses_even_if_listed():
    u = CONFIG.universe.model_copy(update={"deny_tickers": ["AAPL"]})
    assert universe_problem("AAPL", u) == "excluded by name in universe.yaml"
    assert "AAPL" not in u.tickers
    assert u.sector_of("AAPL") == "tech"


# --- liquidity --------------------------------------------------------------------------


def test_a_contract_exactly_at_the_limits_passes():
    at_limit = quote("1.90", "2.10")  # a 10% gap
    assert contract_problems(contract(quote=at_limit), LIMITS) == []


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"open_interest": 499}, "open interest"),
        ({"open_interest": None}, "open interest"),
        ({"volume": 99}, "volume"),
        ({"volume": None}, "volume"),
        ({"quote": quote("1.90", "2.11")}, "price gap"),
        ({"quote": None}, "price gap"),
        ({"quote": quote("0", "0.05")}, "price gap"),  # nobody is buying
        ({"quote": quote("2.00", "1.90")}, "price gap"),  # wrong way round
        ({"quote": quote("0", "0")}, "price gap"),
    ],
)
def test_a_contract_that_misses_a_limit(change, problem):
    assert contract_problems(contract(**change), LIMITS) == [problem]


def test_every_miss_is_listed():
    bad = contract(open_interest=0, volume=0, quote=None)
    assert contract_problems(bad, LIMITS) == ["open interest", "volume", "price gap"]


# --- the screen -------------------------------------------------------------------------


def run(broker, symbol="AAPL", companies=None):
    return screen([symbol], broker, companies or Companies(), CONFIG, NOW)[0]


def test_a_good_stock_passes():
    r = run(FakeBroker(chain=[contract(), contract(volume=0)]))
    assert r.problem is None
    assert (r.contracts, r.liquid_contracts) == (2, 1)
    assert (r.next_earnings, r.earnings_time) == (date(2027, 1, 27), "amc")


def test_it_only_looks_at_the_owners_expiry_range():
    b = FakeBroker()
    run(b)
    assert b.window == (date(2026, 12, 16), date(2027, 1, 9))
    assert expiry_window(CONFIG, date(2026, 11, 25)) == b.window


def test_the_expiry_range_follows_new_york_dates():
    b = FakeBroker()
    late = datetime(2026, 11, 26, 2, tzinfo=UTC)  # still the 25th in New York
    screen(["AAPL"], b, Companies(), CONFIG, late)
    assert b.window == (date(2026, 12, 16), date(2027, 1, 9))


def test_unlisted_stocks_are_never_looked_up():
    b, c = FakeBroker(), Companies()
    assert run(b, "KR", c).problem
    assert (b.asked, c.asked) == ([], [])


def test_earnings_are_asked_for_only_when_everything_else_passes():
    c = Companies()
    run(FakeBroker(chain=[contract(volume=0)]), companies=c)
    assert c.asked == []
    run(FakeBroker(), companies=c)
    assert c.asked == ["AAPL"]


def test_an_unknown_earnings_date_fails():
    r = run(FakeBroker(), companies=Companies(earnings=None))
    assert r.problem == "the next earnings date isn't known"


def test_a_thin_stock_fails():
    assert "too few shares" in run(FakeBroker(volume=999_999)).problem


def test_no_liquid_options_fails():
    assert "no option passes" in run(FakeBroker(chain=[contract(volume=0)])).problem


@pytest.mark.parametrize("error", [BrokerError("down"), CompanyDataError("down")])
def test_a_data_problem_fails_that_stock(error):
    class Broken(FakeBroker):
        def chain(self, *_):
            if isinstance(error, BrokerError):
                raise error
            return [contract()]

    assert run(Broken(), companies=Companies(error=error)).problem == "couldn't check: down"
